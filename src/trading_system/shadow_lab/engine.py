"""Daily orchestrator and offline historical replay for the shadow lab.

The daily flow is strictly causal: settle yesterday's T+1 orders at today's
real open, inspect existing positions, evaluate every scanned candidate, plan
tomorrow's orders (never forced: ``NO_ACTION`` is a first-class outcome), mark
to market at today's close, and append a complete decision log record.
"""

from __future__ import annotations

import bisect
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from trading_system.de.market_feed_contracts import ExchangeCode, classify_instrument
from trading_system.mainline_radar.tdx_blocks import parse_infoharbor_block_dat
from trading_system.shadow_lab.broker_sim import (
    ACTIVE_ORDER_STATUSES,
    LOT_SIZE,
    apply_corporate_actions_for_date,
    create_initial_strategy_state,
    create_order,
    mark_to_market,
    settle_pending_orders_for_date,
)
from trading_system.shadow_lab.etf_universe import (
    _as_list,
    _as_mapping,
    _to_float,
    compute_bar_metrics,
    etf_item_from_metrics,
    finalize_etf_universe,
    governance_from_rules,
    load_shadow_lab_rules,
    match_etfs_for_theme,
    normalize_date_iso,
    read_day_bars_pit,
    resolve_tnf_names,
)
from trading_system.shadow_lab.strategies import (
    STRAT_HYBRID_RIGHT_SIDE,
    _is_defensive_context,
    evaluate_candidates,
    evaluate_position_exits,
    get_strategy_spec,
)

DEFAULT_STRATEGY_IDS = (
    "STRAT_MAINLINE_ETF",
    "STRAT_HYBRID_RIGHT_SIDE",
)


def _order_brief(order: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "order_id": order.get("order_id"),
        "side": order.get("side"),
        "code": order.get("code"),
        "name": order.get("name"),
        "instrument_type": order.get("instrument_type"),
        "quantity": order.get("quantity"),
        "limit_price": order.get("limit_price"),
        "stop_price": order.get("stop_price"),
        "created_date": order.get("created_date"),
        "status": order.get("status"),
        "reason": order.get("reason"),
    }


def _portfolio_equity(state: Mapping[str, Any]) -> float:
    equity = _to_float(state.get("cash"))
    positions = _as_mapping(state.get("positions"))
    for position_raw in positions.values():
        position = _as_mapping(position_raw)
        fallback = _to_float(position.get("entry_price")) * int(
            _to_float(position.get("quantity"), 0.0)
        )
        equity += _to_float(position.get("market_value"), fallback)
    return equity


def _market_gate(market_context: Mapping[str, Any]) -> dict[str, Any]:
    red_lights = int(_to_float(market_context.get("red_lights"), 0.0))
    tradability = str(market_context.get("tradability", "NORMAL")).upper()
    blocked_reasons: list[str] = []
    if tradability == "HALT":
        blocked_reasons.append("市场停摆/不可交易（tradability=HALT）")
    if red_lights >= 3:
        blocked_reasons.append(f"大盘风险红灯 {red_lights} 盏，触发极端风险闸门")
    if market_context.get("no_new_positions") is True:
        blocked_reasons.append("大盘环境标记禁止新开仓（no_new_positions）")
    if market_context.get("gate_blocked") is True:
        blocked_reasons.append("大盘环境标记触发闸门拦截（gate_blocked）")
    allow = not blocked_reasons
    return {
        "allow_new_positions": allow,
        "reason": "；".join(blocked_reasons) if blocked_reasons else "市场闸门放行",
    }


def _plan_buys(
    state: dict[str, Any],
    evaluations: Sequence[Mapping[str, Any]],
    market_context: Mapping[str, Any],
    risk: Mapping[str, Any],
    today: str,
) -> list[dict[str, Any]]:
    created: list[dict[str, Any]] = []
    max_positions = int(_to_float(risk.get("max_positions"), 5.0))
    single_stock_cap = _to_float(risk.get("max_single_stock_weight"), 0.15)
    single_etf_cap = _to_float(risk.get("max_single_etf_weight"), 0.25)
    buy_buffer_pct = _to_float(risk.get("buy_limit_buffer_pct"), 0.03)
    defensive = _is_defensive_context(market_context)
    macro_cap = _to_float(market_context.get("macro_cap"), 1.0)
    defensive_cap = _to_float(risk.get("defensive_cap"), 0.30)
    cap_total = min(macro_cap, defensive_cap) if defensive else min(1.0, max(0.0, macro_cap))
    equity = _portfolio_equity(state)
    if equity <= 0 or cap_total <= 0:
        return created
    positions = _as_mapping(state.get("positions"))
    pending_buys = [
        order
        for order in state["pending_orders"]
        if order.get("status") in ACTIVE_ORDER_STATUSES and order.get("side") == "BUY"
    ]
    reserved_cash = sum(
        int(_to_float(order.get("quantity"), 0.0))
        * _to_float(order.get("limit_price"), _to_float(order.get("reference_price"), 0.0))
        * 1.001
        + 5.0
        for order in pending_buys
    )
    position_value = 0.0
    for position_raw in positions.values():
        position = _as_mapping(position_raw)
        fallback = _to_float(position.get("entry_price")) * int(
            _to_float(position.get("quantity"), 0.0)
        )
        position_value += _to_float(position.get("market_value"), fallback)
    pending_value = sum(
        int(_to_float(order.get("quantity"), 0.0))
        * _to_float(order.get("limit_price"), _to_float(order.get("reference_price"), 0.0))
        for order in pending_buys
    )
    exposure_value = position_value + pending_value
    occupied_codes = set(str(code) for code in positions)
    occupied_codes.update(str(order.get("code")) for order in pending_buys)
    slots = max_positions - len(occupied_codes)
    if slots <= 0:
        return created
    strategy_id = str(state.get("strategy_id", ""))
    eligible = [
        evaluation
        for evaluation in evaluations
        if evaluation.get("verdict") == "BUY_CANDIDATE"
        and str(evaluation.get("code", "")) not in occupied_codes
    ]
    if strategy_id == STRAT_HYBRID_RIGHT_SIDE:
        eligible.sort(
            key=lambda item: (
                0 if str(item.get("instrument_type", "")).upper() == "STOCK" else 1,
                -_to_float(item.get("score")),
                str(item.get("code", "")),
            )
        )
    else:
        eligible.sort(key=lambda item: (-_to_float(item.get("score")), str(item.get("code", ""))))
    for evaluation in eligible:
        if slots <= 0:
            break
        code = str(evaluation.get("code", ""))
        price = _to_float(evaluation.get("close"))
        if price <= 0:
            continue
        instrument_type = str(evaluation.get("instrument_type", "ETF")).upper()
        single_cap = single_stock_cap if instrument_type == "STOCK" else single_etf_cap
        current_exposure_weight = exposure_value / equity
        remaining_total = cap_total - current_exposure_weight
        if remaining_total <= 0.005:
            break
        weight = min(single_cap, remaining_total)
        target_value = equity * weight
        available_cash = _to_float(state.get("cash")) - reserved_cash
        spendable = min(target_value, available_cash * 0.995)
        quantity = int(spendable // (price * LOT_SIZE)) * LOT_SIZE
        if quantity < LOT_SIZE:
            continue
        precision = 3 if instrument_type == "ETF" else 2
        limit_price = round(price * (1.0 + buy_buffer_pct), precision)
        stop_price = _to_float(
            evaluation.get("proposed_stop_price"), round(price * 0.93, precision)
        )
        signals = [str(signal) for signal in _as_list(evaluation.get("technical_signals"))]
        score = _to_float(evaluation.get("score"))
        reason = f"策略评分 {score:.1f}；" + "；".join(signals[:4])
        order = create_order(
            state,
            side="BUY",
            code=code,
            name=str(evaluation.get("name", code)),
            instrument_type=instrument_type,
            quantity=quantity,
            created_date=today,
            limit_price=limit_price,
            stop_price=stop_price,
            reason=reason,
            category=str(evaluation.get("category", evaluation.get("category_cn", ""))),
            mainline=str(evaluation.get("mainline", "")),
            score=score,
        )
        order["reference_price"] = price
        order["planned_weight"] = round(weight, 4)
        created.append(_order_brief(order))
        reserved_cash += quantity * limit_price * 1.001 + 5.0
        exposure_value += quantity * price
        occupied_codes.add(code)
        slots -= 1
    return created


def run_shadow_lab_day(
    state: dict[str, Any],
    *,
    trade_date: str,
    market_context: Mapping[str, Any],
    mainlines: Sequence[Mapping[str, Any]],
    news_items: Sequence[Mapping[str, Any]],
    etf_universe_items: Sequence[Mapping[str, Any]],
    stock_candidates: Sequence[Mapping[str, Any]],
    bars_today: Mapping[str, Mapping[str, Any]],
    benchmark_close: float | None = None,
    rules: Mapping[str, Any] | None = None,
    force: bool = False,
    corporate_actions_today: Mapping[str, Sequence[Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one complete shadow-lab trading day (idempotent per ``trade_date``)."""
    today = normalize_date_iso(trade_date)
    if state.get("last_run_date") == today and not force:
        return state, {
            "trade_date": today,
            "skipped": True,
            "reason": "ALREADY_RUN_FOR_DATE",
            "corporate_actions": [],
        }
    cfg = load_shadow_lab_rules(rules)
    risk = _as_mapping(cfg.get("risk"))
    strategy_id = str(state.get("strategy_id", ""))
    get_strategy_spec(strategy_id)

    # (0) Settle ex-rights/ex-dividend corporate actions for positions held before today.
    corporate_actions_applied: list[dict[str, Any]] = []
    if corporate_actions_today:
        corporate_actions_applied = apply_corporate_actions_for_date(
            state, today, corporate_actions_today, cfg
        )

    # (1) Settle yesterday's T+1 orders using today's real bars.
    settlements = settle_pending_orders_for_date(state, today, bars_today, cfg)

    # (2) Inspect every open position; flagged sells become tomorrow's orders.
    exit_checks = evaluate_position_exits(
        trade_date=today,
        positions=state["positions"],
        bars_today=bars_today,
        market_context=market_context,
        mainlines=mainlines,
        rules=cfg,
    )
    sell_orders_created: list[dict[str, Any]] = []
    active_sell_codes = {
        str(order.get("code"))
        for order in state["pending_orders"]
        if order.get("status") in ACTIVE_ORDER_STATUSES and order.get("side") == "SELL"
    }
    for check in exit_checks:
        if check.get("action") != "SELL" or bool(check.get("t_plus_1_locked")):
            continue
        code = str(check.get("code", ""))
        if code in active_sell_codes:
            continue
        position = state["positions"].get(code)
        if position is None:
            continue
        position_qty = int(_to_float(position.get("quantity"), 0.0))
        if position_qty <= 0:
            continue
        # Exit decisions liquidate the whole position; odd lots created by
        # bonus shares / splits are sold in one go (buys stay 100-share lots).
        quantity = position_qty
        order = create_order(
            state,
            side="SELL",
            code=code,
            name=str(check.get("name", code)),
            instrument_type=str(check.get("instrument_type", "STOCK")),
            quantity=quantity,
            created_date=today,
            limit_price=None,
            stop_price=_to_float(position.get("stop_price")),
            reason="；".join(str(reason) for reason in _as_list(check.get("reasons"))),
            category=str(position.get("category", "")),
            mainline=str(position.get("mainline", "")),
        )
        sell_orders_created.append(_order_brief(order))
        active_sell_codes.add(code)

    # (3) Market gate + transparent evaluation of every scanned candidate.
    gate = _market_gate(market_context)
    evaluations = evaluate_candidates(
        strategy_id=strategy_id,
        trade_date=today,
        market_context=market_context,
        mainlines=mainlines,
        news_items=news_items,
        etf_universe_items=etf_universe_items,
        stock_candidates=stock_candidates,
        positions=state["positions"],
        rules=cfg,
    )
    candidate_count = len(evaluations)
    buy_candidate_count = sum(1 for item in evaluations if item.get("verdict") == "BUY_CANDIDATE")

    # (4) Position sizing and buy order planning (NO_ACTION is never forced).
    buy_orders_created: list[dict[str, Any]] = []
    if gate["allow_new_positions"]:
        buy_orders_created = _plan_buys(state, evaluations, market_context, risk, today)

    # (5) Mark to market at today's close.
    mark_to_market(state, today, bars_today, benchmark_close=benchmark_close)

    # (6) Append the complete decision log record.
    no_action_reason: str | None = None
    if buy_orders_created and sell_orders_created:
        action_summary = "REBALANCE_PLANNED"
    elif buy_orders_created:
        action_summary = "BUY_PLANNED"
    elif sell_orders_created:
        action_summary = "SELL_PLANNED"
    else:
        action_summary = "NO_ACTION"
        if not gate["allow_new_positions"]:
            no_action_reason = str(gate["reason"])
        elif buy_candidate_count == 0:
            no_action_reason = "全市场候选均未通过策略过滤，保持观望"
        else:
            no_action_reason = "存在合格候选但受持仓上限/仓位或现金约束无法下单，保持观望"
    latest_equity = (
        _to_float(state["equity_curve"][-1].get("equity"))
        if state["equity_curve"]
        else _portfolio_equity(state)
    )
    log_entry: dict[str, Any] = {
        "date": today,
        "strategy_id": strategy_id,
        "market_context": dict(market_context),
        "gate": gate,
        "corporate_actions": corporate_actions_applied,
        "settlements": settlements,
        "exit_checks": exit_checks,
        "candidate_evaluations": evaluations,
        "orders_created": sell_orders_created + buy_orders_created,
        "sell_orders_created": sell_orders_created,
        "buy_orders_created": buy_orders_created,
        "action_summary": action_summary,
        "no_action_reason": no_action_reason,
        "equity": latest_equity,
        "cash": state["cash"],
        "position_count": len(state["positions"]),
        "pending_order_count": sum(
            1 for order in state["pending_orders"] if order.get("status") in ACTIVE_ORDER_STATUSES
        ),
    }
    state["decision_log"].append(log_entry)
    state["last_run_date"] = today
    summary = {
        "trade_date": today,
        "skipped": False,
        "action_summary": action_summary,
        "no_action_reason": no_action_reason,
        "gate": gate,
        "corporate_actions": corporate_actions_applied,
        "settled_order_count": len(settlements),
        "filled_order_count": sum(
            1 for receipt in settlements if str(receipt.get("status", "")).startswith("FILLED")
        ),
        "sell_orders_created": sell_orders_created,
        "buy_orders_created": buy_orders_created,
        "candidate_count": candidate_count,
        "buy_candidate_count": buy_candidate_count,
        "equity": latest_equity,
        "decision_log_index": len(state["decision_log"]) - 1,
    }
    return state, summary


# ---------------------------------------------------------------------------
# Offline historical replay
# ---------------------------------------------------------------------------


def _load_etf_symbols(tdx_dir: Path, names: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    symbols: dict[str, dict[str, Any]] = {}
    sh_dir = Path(tdx_dir) / "vipdoc" / "sh" / "lday"
    sz_dir = Path(tdx_dir) / "vipdoc" / "sz" / "lday"
    file_specs: list[tuple[Path, str, str]] = []
    if sh_dir.is_dir():
        for path in sorted(sh_dir.glob("sh5[168]*.day")):
            stem = path.stem
            code, exchange = stem[2:8], "SH"
            if len(code) == 6 and code.isdigit():
                file_specs.append((path, code, exchange))
    if sz_dir.is_dir():
        for path in sorted(sz_dir.glob("sz159*.day")):
            stem = path.stem
            code, exchange = stem[2:8], "SZ"
            if len(code) == 6 and code.isdigit():
                file_specs.append((path, code, exchange))
    for path, code, exchange in file_specs:
        instrument_type, divisor = classify_instrument(code, cast(ExchangeCode, exchange))
        if instrument_type != "ETF":
            continue
        bars = read_day_bars_pit(path, divisor=divisor, as_of_date=None, limit=None)
        if not bars:
            continue
        canonical = f"{code}.{exchange}"
        symbols[canonical] = {
            "code": canonical,
            "name": names.get(canonical, f"ETF{code}"),
            "bars": bars,
            "dates": [str(bar["trade_date"]) for bar in bars],
        }
    return symbols


def _load_stock_symbols(
    tdx_dir: Path,
    names: Mapping[str, str],
    *,
    max_stock_files: int,
) -> dict[str, dict[str, Any]]:
    candidates: list[tuple[int, str, Path, str, str]] = []
    dirs_and_patterns = (
        (Path(tdx_dir) / "vipdoc" / "sh" / "lday", ("sh60*.day", "sh68*.day")),
        (
            Path(tdx_dir) / "vipdoc" / "sz" / "lday",
            ("sz00*.day", "sz30*.day"),
        ),
    )
    for sub_dir, patterns in dirs_and_patterns:
        if not sub_dir.is_dir():
            continue
        for pattern in patterns:
            for path in sorted(sub_dir.glob(pattern)):
                stem = path.stem
                code, exchange = stem[2:8], stem[:2].upper()
                if len(code) != 6 or not code.isdigit():
                    continue
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if size < 32:
                    continue
                candidates.append((size, f"{code}.{exchange}", path, code, exchange))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    symbols: dict[str, dict[str, Any]] = {}
    for _size, canonical, path, code, exchange in candidates[: max(0, max_stock_files)]:
        name = names.get(canonical, f"股票{code}")
        if "ST" in name.upper():
            continue
        instrument_type, divisor = classify_instrument(code, cast(ExchangeCode, exchange))
        if instrument_type != "STOCK":
            continue
        bars = read_day_bars_pit(path, divisor=divisor, as_of_date=None, limit=None)
        if not bars:
            continue
        symbols[canonical] = {
            "code": canonical,
            "name": name,
            "bars": bars,
            "dates": [str(bar["trade_date"]) for bar in bars],
        }
    return symbols


def _slice_upto(symbol: Mapping[str, Any], as_of: str, *, keep: int = 90) -> list[dict[str, Any]]:
    dates: list[str] = symbol["dates"]
    index = bisect.bisect_right(dates, as_of)
    if index <= 0:
        return []
    start = max(0, index - keep)
    bars: list[dict[str, Any]] = symbol["bars"]
    return bars[start:index]


def _bar_snapshot(metrics: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "open": metrics.get("open"),
        "high": metrics.get("high"),
        "low": metrics.get("low"),
        "close": metrics.get("close"),
        "prev_close": metrics.get("prev_close"),
        "volume": metrics.get("volume"),
        "amount": metrics.get("avg20_amount"),
        "pct_1d": metrics.get("pct_1d"),
        "ma5": metrics.get("ma5"),
        "ma10": metrics.get("ma10"),
        "ma20": metrics.get("ma20"),
        "ma60": metrics.get("ma60"),
        "vol_ratio_5_20": metrics.get("vol_ratio_5_20"),
    }


def _macd_bullish(closes: Sequence[float]) -> bool:
    if len(closes) < 30:
        return False
    ema_fast = closes[0]
    ema_slow = closes[0]
    difs: list[float] = []
    for value in closes[1:]:
        ema_fast = ema_fast + (value - ema_fast) * 2.0 / 13.0
        ema_slow = ema_slow + (value - ema_slow) * 2.0 / 27.0
        difs.append(ema_fast - ema_slow)
    if len(difs) < 2:
        return False
    return difs[-1] > 0 and difs[-1] >= difs[-2]


def _chan_bullish(
    bars: Sequence[Mapping[str, Any]],
    *,
    ma5: float | None,
    ma20: float | None,
    close: float,
) -> bool:
    if len(bars) < 10 or ma5 is None or ma20 is None or close < ma20:
        return False
    lows = [_to_float(bar.get("low"), close) for bar in bars]
    recent_low = min(lows[-5:])
    prior_low = min(lows[-10:-5])
    return recent_low > prior_low and ma5 >= ma20


def _context_from_index_metrics(metrics: Mapping[str, Any]) -> dict[str, Any]:
    close = _to_float(metrics.get("close"))
    ma5_raw = metrics.get("ma5")
    ma20_raw = metrics.get("ma20")
    ma5 = _to_float(ma5_raw) if ma5_raw is not None else None
    ma20 = _to_float(ma20_raw) if ma20_raw is not None else None
    pct_1d = _to_float(metrics.get("pct_1d"))
    ret_5d = _to_float(metrics.get("ret_5d"), 0.0)
    ret_20d = _to_float(metrics.get("ret_20d"), 0.0)
    red_lights = 0
    below_ma20 = ma20 is not None and close < ma20
    weak_short = ma5 is not None and ma20 is not None and ma5 < ma20
    if below_ma20:
        red_lights += 1
    if weak_short:
        red_lights += 1
    if pct_1d < -1.5:
        red_lights += 1
    if ret_5d < -3.0:
        red_lights += 1
    if below_ma20 and weak_short:
        sentiment = "EBB"
    elif ret_5d > 7.0:
        sentiment = "CLIMAX"
    elif ma5 is not None and ma20 is not None and close > ma20 and ma5 > ma20 and ret_20d > 3.0:
        sentiment = "MAIN_UP"
    elif pct_1d > 0.5 and ma5 is not None and close >= ma5:
        sentiment = "REPAIR"
    else:
        sentiment = "FERMENT"
    tradability = "DEFENSIVE" if red_lights >= 2 else "NORMAL"
    macro_cap = 0.4 if tradability == "DEFENSIVE" else (0.7 if red_lights >= 1 else 1.0)
    return {
        "source": "tdx_index_sh000001",
        "index_close": round(close, 2),
        "index_ma5": round(ma5, 4) if ma5 is not None else None,
        "index_ma20": round(ma20, 4) if ma20 is not None else None,
        "index_pct_1d": round(pct_1d, 4),
        "index_ret_5d": round(ret_5d, 4),
        "index_ret_20d": round(ret_20d, 4),
        "red_lights": red_lights,
        "sentiment": sentiment,
        "tradability": tradability,
        "macro_cap": macro_cap,
    }


def _neutral_context() -> dict[str, Any]:
    return {
        "source": "NONE",
        "index_close": None,
        "index_ma5": None,
        "index_ma20": None,
        "index_pct_1d": 0.0,
        "index_ret_5d": 0.0,
        "index_ret_20d": 0.0,
        "red_lights": 0,
        "sentiment": "FERMENT",
        "tradability": "NORMAL",
        "macro_cap": 1.0,
    }


def _load_mainline_blocks(tdx_dir: Path, cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    block_path = Path(tdx_dir) / "T0002" / "hq_cache" / "infoharbor_block.dat"
    if not block_path.exists():
        return []
    try:
        blocks = parse_infoharbor_block_dat(block_path)
    except OSError, ValueError:
        return []
    concept_keys = [str(key) for key in _as_mapping(cfg.get("concept_to_etf_keywords"))]
    selected: list[dict[str, Any]] = []
    for block in blocks:
        if block.prefix.upper() != "GN":
            continue
        if not any(concept in block.name or block.name in concept for concept in concept_keys):
            continue
        members = set(block.member_codes)
        if members:
            selected.append({"name": block.name, "members": members})
    selected.sort(key=lambda item: (-len(item["members"]), str(item["name"])))
    return selected[:40]


def _stage_from_heat(heat: float) -> str:
    if heat >= 5.0:
        return "MAIN_UP"
    if heat >= 1.0:
        return "FERMENT"
    if heat >= -1.0:
        return "REPAIR"
    return "RETREAT"


def _cohort_from_momentum(ret_20d: float | None) -> str:
    momentum = _to_float(ret_20d, 0.0)
    if momentum >= 15.0:
        return "LEADER"
    if momentum >= 8.0:
        return "CO_LEADER"
    if momentum >= 2.0:
        return "TREND_MID_ARMY"
    return "FOLLOWER"


def _strategy_stats(
    state: Mapping[str, Any], summaries: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    trades = [item for item in state.get("trades", []) if isinstance(item, Mapping)]
    buys = [trade for trade in trades if trade.get("side") == "BUY"]
    sells = [trade for trade in trades if trade.get("side") == "SELL"]
    wins = sum(1 for trade in sells if trade.get("outcome") == "WIN")
    losses = sum(1 for trade in sells if trade.get("outcome") == "LOSS")
    flats = sum(1 for trade in sells if trade.get("outcome") == "FLAT")
    closed = wins + losses + flats
    initial_cash = _to_float(state.get("initial_cash"), 1_000_000.0)
    curve = [point for point in state.get("equity_curve", []) if isinstance(point, Mapping)]
    final_equity = _to_float(curve[-1].get("equity")) if curve else initial_cash
    return {
        "trade_count": len(trades),
        "buy_trade_count": len(buys),
        "sell_trade_count": len(sells),
        "closed_trade_count": closed,
        "win_count": wins,
        "loss_count": losses,
        "flat_count": flats,
        "win_rate": round(wins / closed, 4) if closed else None,
        "final_equity": final_equity,
        "total_return_pct": round((final_equity / initial_cash - 1.0) * 100.0, 4)
        if initial_cash > 0
        else 0.0,
        "max_drawdown_pct": _to_float(state.get("max_drawdown_pct"), 0.0),
        "decision_log_days": len(state.get("decision_log", [])),
        "no_action_days": sum(
            1 for summary in summaries if summary.get("action_summary") == "NO_ACTION"
        ),
        "days_with_orders": sum(
            1 for summary in summaries if summary.get("action_summary") != "NO_ACTION"
        ),
        "days_skipped": sum(1 for summary in summaries if summary.get("skipped")),
    }


def replay_shadow_lab_from_tdx(
    *,
    tdx_dir: Path,
    start_date: str,
    end_date: str,
    strategy_ids: Sequence[str] | None = None,
    fallback_hq_cache_dir: Path | None = None,
    rules: Mapping[str, Any] | None = None,
    max_stock_files: int = 300,
    max_stock_candidates: int = 30,
) -> dict[str, Any]:
    """Offline day-by-day PIT replay of the shadow lab from local TDX files."""
    cfg = load_shadow_lab_rules(rules)
    risk = _as_mapping(cfg.get("risk"))
    min_etf_amount = _to_float(risk.get("min_etf_avg20_amount"), 50_000_000.0)
    start_iso = normalize_date_iso(start_date)
    end_iso = normalize_date_iso(end_date)
    if end_iso < start_iso:
        raise ValueError("end_date must be >= start_date")
    selected_ids = tuple(strategy_ids) if strategy_ids is not None else DEFAULT_STRATEGY_IDS
    for strategy_id in selected_ids:
        get_strategy_spec(strategy_id)
    names = resolve_tnf_names(tdx_dir, fallback_hq_cache_dir)
    etf_symbols = _load_etf_symbols(tdx_dir, names)
    stock_symbols = _load_stock_symbols(tdx_dir, names, max_stock_files=max_stock_files)
    index_path = Path(tdx_dir) / "vipdoc" / "sh" / "lday" / "sh000001.day"
    index_symbol: dict[str, Any] | None = None
    if index_path.exists():
        index_bars = read_day_bars_pit(index_path, divisor=100, as_of_date=None, limit=None)
        if index_bars:
            index_symbol = {
                "code": "000001.SH",
                "name": "上证指数",
                "bars": index_bars,
                "dates": [str(bar["trade_date"]) for bar in index_bars],
            }
    if index_symbol is not None:
        trading_dates = [day for day in index_symbol["dates"] if start_iso <= day <= end_iso]
    else:
        date_pool: set[str] = set()
        for symbol in (*etf_symbols.values(), *stock_symbols.values()):
            date_pool.update(day for day in symbol["dates"] if start_iso <= day <= end_iso)
        trading_dates = sorted(date_pool)
    blocks = _load_mainline_blocks(tdx_dir, cfg)
    states: dict[str, dict[str, Any]] = {
        strategy_id: create_initial_strategy_state(
            strategy_id, rules=cfg, created_at="shadow-lab-replay"
        )
        for strategy_id in selected_ids
    }
    daily_summaries: dict[str, list[dict[str, Any]]] = {sid: [] for sid in selected_ids}
    concept_map = _as_mapping(cfg.get("concept_to_etf_keywords"))
    stock_codes_by_block = {str(block["name"]): block["members"] for block in blocks}
    for day in trading_dates:
        metrics_by_code: dict[str, dict[str, Any]] = {}
        bars_today: dict[str, dict[str, Any]] = {}
        etf_items_all: list[dict[str, Any]] = []
        stock_metrics: list[tuple[str, str, dict[str, Any], list[dict[str, Any]]]] = []
        for canonical, symbol in etf_symbols.items():
            slice_bars = _slice_upto(symbol, day)
            if not slice_bars or str(slice_bars[-1]["trade_date"]) != day:
                continue
            metrics = compute_bar_metrics(slice_bars)
            metrics_by_code[canonical] = metrics
            bars_today[canonical] = _bar_snapshot(metrics)
            if len(slice_bars) >= 20:
                etf_items_all.append(
                    etf_item_from_metrics(canonical, str(symbol["name"]), metrics, rules=cfg)
                )
        for canonical, symbol in stock_symbols.items():
            slice_bars = _slice_upto(symbol, day)
            if not slice_bars or str(slice_bars[-1]["trade_date"]) != day:
                continue
            metrics = compute_bar_metrics(slice_bars)
            metrics_by_code[canonical] = metrics
            bars_today[canonical] = _bar_snapshot(metrics)
            if len(slice_bars) >= 20:
                stock_metrics.append((canonical, str(symbol["name"]), metrics, slice_bars))
        liquid_etfs = [
            item for item in etf_items_all if _to_float(item.get("avg20_amount")) >= min_etf_amount
        ]
        universe_items = finalize_etf_universe(
            liquid_etfs,
            as_of_date=day,
            min_avg20_amount=min_etf_amount,
            rules=cfg,
            category=None,
            query=None,
            limit=None,
            total_scanned=len(etf_symbols),
        )["items"]
        mainlines: list[dict[str, Any]] = []
        for block_name, member_codes in stock_codes_by_block.items():
            member_metrics = [
                metrics_by_code[code] for code in member_codes if code in metrics_by_code
            ]
            if len(member_metrics) < 2:
                continue
            heat = sum(_to_float(item.get("ret_5d"), 0.0) for item in member_metrics) / len(
                member_metrics
            )
            mainlines.append(
                {
                    "name": block_name,
                    "heat": round(heat, 2),
                    "stage": _stage_from_heat(heat),
                    "member_count": len(member_metrics),
                }
            )
        if not mainlines and universe_items:
            for concept in concept_map:
                matched = match_etfs_for_theme(str(concept), universe_items, rules=cfg, top_n=5)
                if not matched:
                    continue
                heat = sum(_to_float(item.get("ret_5d"), 0.0) for item in matched) / len(matched)
                mainlines.append(
                    {
                        "name": str(concept),
                        "heat": round(heat, 2),
                        "stage": _stage_from_heat(heat),
                        "member_count": len(matched),
                    }
                )
        mainlines.sort(key=lambda item: (-_to_float(item.get("heat")), str(item.get("name", ""))))
        mainlines = mainlines[:8]
        blocked_names = [str(mainline.get("name", "")) for mainline in mainlines]
        stock_to_mainline: dict[str, str] = {}
        for block_name in blocked_names:
            for member_code in stock_codes_by_block.get(block_name, set()):
                stock_to_mainline.setdefault(str(member_code), block_name)
        ranked_stocks = sorted(
            stock_metrics,
            key=lambda entry: (
                -_to_float(entry[2].get("avg20_amount")),
                str(entry[0]),
            ),
        )
        stock_candidates: list[dict[str, Any]] = []
        for canonical, name, metrics, slice_bars in ranked_stocks[:max_stock_candidates]:
            pct_1d = _to_float(metrics.get("pct_1d"))
            close = _to_float(metrics.get("close"))
            ma5_raw = metrics.get("ma5")
            ma20_raw = metrics.get("ma20")
            ma5 = _to_float(ma5_raw) if ma5_raw is not None else None
            ma20 = _to_float(ma20_raw) if ma20_raw is not None else None
            vol_ratio_raw = metrics.get("vol_ratio_5_20")
            vol_ratio = _to_float(vol_ratio_raw) if vol_ratio_raw is not None else None
            breakout = bool(
                _to_float(metrics.get("recent_20d_high")) > 0
                and close >= _to_float(metrics.get("recent_20d_high")) * 0.999
                and vol_ratio is not None
                and vol_ratio >= 1.5
            )
            pullback_healthy = bool(
                vol_ratio is not None
                and vol_ratio < 0.9
                and bool(metrics.get("above_ma20"))
                and metrics.get("dist_ma20_pct") is not None
                and -2.0 <= _to_float(metrics.get("dist_ma20_pct")) <= 3.0
            )
            closes = [_to_float(bar.get("close")) for bar in slice_bars]
            stock_candidates.append(
                {
                    "code": canonical,
                    "name": name,
                    "instrument_type": "STOCK",
                    "close": metrics.get("close"),
                    "pct_1d": metrics.get("pct_1d"),
                    "ret_5d": metrics.get("ret_5d"),
                    "ret_20d": metrics.get("ret_20d"),
                    "avg20_amount": metrics.get("avg20_amount"),
                    "ma5": metrics.get("ma5"),
                    "ma10": metrics.get("ma10"),
                    "ma20": metrics.get("ma20"),
                    "ma60": metrics.get("ma60"),
                    "above_ma20": metrics.get("above_ma20"),
                    "dist_ma20_pct": metrics.get("dist_ma20_pct"),
                    "recent_10d_low": metrics.get("recent_10d_low"),
                    "recent_20d_high": metrics.get("recent_20d_high"),
                    "vol_ratio_5_20": metrics.get("vol_ratio_5_20"),
                    "trend_score": metrics.get("trend_score"),
                    "cohort_role": _cohort_from_momentum(metrics.get("ret_20d")),
                    "mainline": stock_to_mainline.get(canonical, ""),
                    "is_st": "ST" in name.upper(),
                    "limit_up_locked": pct_1d >= (19.5 if canonical[:2] in {"30", "68"} else 9.5),
                    "breakout": breakout,
                    "pullback_healthy": pullback_healthy,
                    "macd_bullish": _macd_bullish(closes),
                    "chan_bullish": _chan_bullish(slice_bars, ma5=ma5, ma20=ma20, close=close),
                }
            )
        if index_symbol is not None:
            index_slice = _slice_upto(index_symbol, day)
            if index_slice and str(index_slice[-1]["trade_date"]) == day:
                index_metrics = compute_bar_metrics(index_slice)
                market_context = _context_from_index_metrics(index_metrics)
                benchmark_close: float | None = _to_float(index_metrics.get("close"))
            else:
                market_context = _neutral_context()
                benchmark_close = None
        else:
            market_context = _neutral_context()
            benchmark_close = None
        for strategy_id in selected_ids:
            state = states[strategy_id]
            new_state, summary = run_shadow_lab_day(
                state,
                trade_date=day,
                market_context=market_context,
                mainlines=mainlines,
                news_items=[],
                etf_universe_items=universe_items,
                stock_candidates=stock_candidates,
                bars_today=bars_today,
                benchmark_close=benchmark_close,
                rules=cfg,
            )
            states[strategy_id] = new_state
            daily_summaries[strategy_id].append(summary)
    strategy_results: dict[str, Any] = {}
    all_trades: list[Mapping[str, Any]] = []
    has_no_action_day = False
    decision_log_days_match = True
    for strategy_id in selected_ids:
        state = states[strategy_id]
        summaries = daily_summaries[strategy_id]
        trades = [item for item in state["trades"] if isinstance(item, Mapping)]
        all_trades.extend(trades)
        if any(summary.get("action_summary") == "NO_ACTION" for summary in summaries):
            has_no_action_day = True
        if len(state["decision_log"]) != len(summaries):
            decision_log_days_match = False
        strategy_results[strategy_id] = {
            "summary": _strategy_stats(state, summaries),
            "state": state,
            "daily_summaries": summaries,
        }
    has_buy = any(trade.get("side") == "BUY" for trade in all_trades)
    has_sell = any(trade.get("side") == "SELL" for trade in all_trades)
    verification = {
        "lookahead_guard": "STRICT_PIT_AS_OF_CUTOFF",
        "trading_days_replayed": len(trading_dates),
        "has_buy": has_buy,
        "has_sell": has_sell,
        "has_no_action_day": has_no_action_day,
        "decision_log_days_match": decision_log_days_match,
        "total_trades": len(all_trades),
        "end_to_end_ok": bool(has_buy and has_sell and decision_log_days_match),
    }
    return {
        "schema": "ts.shadow_lab_replay@1.0",
        "governance": governance_from_rules(cfg),
        "start_date": start_iso,
        "end_date": end_iso,
        "trading_days": len(trading_dates),
        "symbol_stats": {
            "etf_symbols": len(etf_symbols),
            "stock_pool": len(stock_symbols),
            "mainline_blocks": len(blocks),
        },
        "strategies": strategy_results,
        "verification": verification,
    }
