"""Anti-lookahead T -> T+1 shadow broker simulator and append-only ledger helpers.

Orders created on trade date T are never matched on T: settlement only happens
on a later trading day using that day's real OHLC bar.  All money is virtual;
no broker connection or real order path exists in this module.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

from trading_system.shadow_lab.etf_universe import (
    _as_mapping,
    _to_float,
    governance_from_rules,
    load_shadow_lab_rules,
    normalize_date_iso,
)

ACTIVE_ORDER_STATUSES = frozenset({"PENDING", "DEFERRED_SUSPENDED", "DEFERRED_LIMIT_DOWN"})
LOT_SIZE = 100


def _price_precision(instrument_type: str) -> int:
    return 3 if instrument_type.upper() == "ETF" else 2


def _round_price(price: float, instrument_type: str) -> float:
    return round(price, _price_precision(instrument_type))


def _commission(
    amount: float,
    risk: Mapping[str, Any],
    instrument_type: str = "STOCK",
) -> float:
    if instrument_type.upper() == "ETF":
        rate = _to_float(risk.get("etf_commission_rate"), 0.0001)
        minimum = _to_float(risk.get("etf_min_commission_yuan"), 0.0)
        return round(max(minimum, amount * rate), 2)
    rate = _to_float(risk.get("commission_rate"), 0.00025)
    minimum = _to_float(risk.get("min_commission_yuan"), 5.0)
    return round(max(minimum, amount * rate), 2)


def _stamp_duty(
    amount: float,
    instrument_type: str,
    side: str,
    risk: Mapping[str, Any],
) -> float:
    if side != "SELL":
        return 0.0
    if instrument_type.upper() == "ETF":
        return 0.0
    rate = _to_float(risk.get("stamp_duty_sell_stock"), 0.0005)
    return round(amount * rate, 2)


def _limit_thresholds(risk: Mapping[str, Any]) -> tuple[float, float]:
    main = _to_float(risk.get("limit_up_pct_main"), 9.7)
    gem = _to_float(risk.get("limit_up_pct_gem"), 19.7)
    return main, gem


def _is_one_word_limit_up(bar: Mapping[str, Any], code: str, risk: Mapping[str, Any]) -> bool:
    open_p = _to_float(bar.get("open"))
    high_p = _to_float(bar.get("high"))
    low_p = _to_float(bar.get("low"))
    close_p = _to_float(bar.get("close"))
    if open_p <= 0 or not (
        abs(open_p - high_p) < 1e-9 and abs(open_p - low_p) < 1e-9 and abs(open_p - close_p) < 1e-9
    ):
        return False
    prev_close = _to_float(bar.get("prev_close"))
    if prev_close <= 0:
        return False
    pct = (close_p / prev_close - 1.0) * 100.0
    main, gem = _limit_thresholds(risk)
    threshold = gem if code[:2] in {"30", "68"} else main
    return pct >= threshold


def _is_one_word_limit_down(bar: Mapping[str, Any], code: str, risk: Mapping[str, Any]) -> bool:
    open_p = _to_float(bar.get("open"))
    high_p = _to_float(bar.get("high"))
    low_p = _to_float(bar.get("low"))
    close_p = _to_float(bar.get("close"))
    if open_p <= 0 or not (
        abs(open_p - high_p) < 1e-9 and abs(open_p - low_p) < 1e-9 and abs(open_p - close_p) < 1e-9
    ):
        return False
    prev_close = _to_float(bar.get("prev_close"))
    if prev_close <= 0:
        return False
    pct = (prev_close - close_p) / prev_close * 100.0
    main, gem = _limit_thresholds(risk)
    threshold = gem if code[:2] in {"30", "68"} else main
    return pct >= threshold


def create_initial_strategy_state(
    strategy_id: str,
    *,
    rules: Mapping[str, Any] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Create a fresh virtual 1,000,000 CNY state with empty ledger structure."""
    cfg = load_shadow_lab_rules(rules)
    risk = _as_mapping(cfg.get("risk"))
    initial_cash = _to_float(risk.get("initial_cash"), 1_000_000.0)
    return {
        "schema": "ts.shadow_lab_state@1.0",
        "strategy_id": strategy_id,
        "created_at": created_at or datetime.now(UTC).isoformat(),
        "governance": governance_from_rules(cfg),
        "cash": initial_cash,
        "initial_cash": initial_cash,
        "positions": {},
        "pending_orders": [],
        "trades": [],
        "equity_curve": [],
        "decision_log": [],
        "corporate_actions_applied": [],
        "corporate_actions_log": [],
        "last_run_date": None,
        "peak_equity": initial_cash,
        "max_drawdown_pct": 0.0,
        "order_seq": 0,
    }


def _next_order_id(state: dict[str, Any]) -> str:
    state["order_seq"] = int(state.get("order_seq", 0)) + 1
    return f"ORD-{int(state['order_seq']):06d}"


def create_order(
    state: dict[str, Any],
    *,
    side: str,
    code: str,
    name: str,
    instrument_type: str,
    quantity: int,
    created_date: str,
    limit_price: float | None = None,
    stop_price: float | None = None,
    reason: str = "",
    category: str = "",
    mainline: str = "",
    score: float | None = None,
) -> dict[str, Any]:
    """Append one pending T+1 order (created on ``created_date``, settled later)."""
    if side not in {"BUY", "SELL"}:
        raise ValueError(f"unsupported order side {side!r}")
    if quantity <= 0:
        raise ValueError("quantity must be a positive integer")
    if side == "BUY" and quantity % LOT_SIZE != 0:
        raise ValueError("buy quantity must be a positive multiple of 100")
    order: dict[str, Any] = {
        "order_id": _next_order_id(state),
        "side": side,
        "code": code,
        "name": name,
        "instrument_type": instrument_type.upper(),
        "quantity": int(quantity),
        "limit_price": limit_price,
        "stop_price": stop_price,
        "created_date": normalize_date_iso(created_date),
        "status": "PENDING",
        "reason": reason,
        "category": category,
        "mainline": mainline,
        "score": score,
        "fill_price": None,
        "fill_quantity": None,
        "settled_date": None,
        "last_attempt_date": None,
        "note": "",
    }
    cast_pending = state["pending_orders"]
    cast_pending.append(order)
    return order


def _receipt(
    order: Mapping[str, Any],
    status: str,
    message: str,
    *,
    filled_price: float | None = None,
    quantity: int = 0,
    commission: float = 0.0,
    stamp_duty: float = 0.0,
    amount: float = 0.0,
    realized_pnl: float | None = None,
) -> dict[str, Any]:
    return {
        "order_id": order.get("order_id"),
        "code": order.get("code"),
        "name": order.get("name"),
        "side": order.get("side"),
        "status": status,
        "filled_price": filled_price,
        "quantity": quantity,
        "commission": commission,
        "stamp_duty": stamp_duty,
        "amount": round(amount, 2),
        "realized_pnl": realized_pnl,
        "message": message,
    }


def _fill_buy(
    state: dict[str, Any],
    order: dict[str, Any],
    trade_date: str,
    bar: Mapping[str, Any],
    cfg: Mapping[str, Any],
) -> dict[str, Any]:
    risk = _as_mapping(cfg.get("risk"))
    code = str(order["code"])
    instrument_type = str(order["instrument_type"]).upper()
    open_p = _to_float(bar.get("open"))
    low_p = _to_float(bar.get("low"), open_p)
    limit_raw = order.get("limit_price")
    limit_price = _to_float(limit_raw) if limit_raw is not None else None
    if limit_price is not None and open_p > limit_price and low_p > limit_price:
        message = (
            f"买单高开跳空（开盘 {open_p:.3f} > 限价 {limit_price:.3f} 且未回落），放弃追高撤单"
        )
        return _receipt(order, "UNFILLED_GAP_UP", message)
    base_price = open_p
    if limit_price is not None and open_p > limit_price >= low_p:
        base_price = limit_price
    slippage = _to_float(risk.get("slippage_bps"), 10.0) / 10_000.0
    fill_raw = base_price * (1.0 + slippage)
    if limit_price is not None:
        fill_raw = min(fill_raw, limit_price)
    fill_price = _round_price(fill_raw, instrument_type)
    if fill_price <= 0:
        return _receipt(order, "UNFILLED_NO_PRICE", "买单成交价异常，撤单")
    requested = int(order["quantity"])
    cash = _to_float(state.get("cash"))
    quantity = requested
    commission = _commission(fill_price * quantity, risk, instrument_type)
    while quantity >= LOT_SIZE and fill_price * quantity + commission > cash:
        quantity -= LOT_SIZE
        commission = _commission(fill_price * quantity, risk, instrument_type)
    if quantity < LOT_SIZE:
        message = f"可用现金 {cash:.2f} 不足以买入 100 股，买单作废"
        return _receipt(order, "UNFILLED_INSUFFICIENT_CASH", message)
    amount = fill_price * quantity
    commission = _commission(amount, risk, instrument_type)
    total_cost = amount + commission
    state["cash"] = round(cash - total_cost, 2)
    positions: dict[str, dict[str, Any]] = state["positions"]
    stop_price = order.get("stop_price")
    existing = positions.get(code)
    if existing is None:
        entry_stop = _to_float(
            stop_price, round(fill_price * 0.93, _price_precision(instrument_type))
        )
        positions[code] = {
            "code": code,
            "name": order.get("name", code),
            "instrument_type": instrument_type,
            "category": order.get("category", ""),
            "mainline": order.get("mainline", ""),
            "entry_reason": str(order.get("reason") or ""),
            "entry_date": trade_date,
            "entry_price": fill_price,
            "entry_fee": commission,
            "quantity": quantity,
            "stop_price": entry_stop,
            "peak_price": fill_price,
            "last_price": fill_price,
            "market_value": round(fill_price * quantity, 2),
            "unrealized_pnl": 0.0,
            "unrealized_pnl_pct": 0.0,
            "order_id": order.get("order_id"),
        }
    else:
        old_qty = int(existing.get("quantity", 0))
        old_cost = _to_float(existing.get("entry_price")) * old_qty
        new_qty = old_qty + quantity
        existing["entry_price"] = _round_price((old_cost + amount) / new_qty, instrument_type)
        existing["entry_fee"] = round(_to_float(existing.get("entry_fee")) + commission, 2)
        existing["quantity"] = new_qty
        existing["last_price"] = fill_price
        existing["market_value"] = round(fill_price * new_qty, 2)
        existing["peak_price"] = max(_to_float(existing.get("peak_price"), fill_price), fill_price)
        if stop_price is not None:
            existing["stop_price"] = _to_float(stop_price)
        if not str(existing.get("entry_reason") or "").strip() and order.get("reason"):
            existing["entry_reason"] = str(order.get("reason"))
    order_status = "FILLED" if quantity == requested else "FILLED_PARTIAL"
    message = (
        f"买入成交 {code} {order.get('name', '')} {quantity}股 @ {fill_price:.3f}，"
        f"佣金 {commission:.2f} 元"
    )
    if quantity != requested:
        message += f"（现金约束部分成交，原委托 {requested} 股）"
    trade = {
        "trade_date": trade_date,
        "order_id": order.get("order_id"),
        "code": code,
        "name": order.get("name", code),
        "instrument_type": instrument_type,
        "side": "BUY",
        "quantity": quantity,
        "price": fill_price,
        "amount": round(amount, 2),
        "commission": commission,
        "stamp_duty": 0.0,
        "total_fee": commission,
        "cash_after": state["cash"],
        "reason": order.get("reason", ""),
        "realized_pnl": None,
        "realized_pnl_pct": None,
        "holding_days": None,
        "outcome": None,
    }
    state["trades"].append(trade)
    return _receipt(
        order,
        order_status,
        message,
        filled_price=fill_price,
        quantity=quantity,
        commission=commission,
        stamp_duty=0.0,
        amount=amount,
    )


def _fill_sell(
    state: dict[str, Any],
    order: dict[str, Any],
    trade_date: str,
    bar: Mapping[str, Any],
    cfg: Mapping[str, Any],
) -> dict[str, Any]:
    risk = _as_mapping(cfg.get("risk"))
    code = str(order["code"])
    instrument_type = str(order["instrument_type"]).upper()
    positions: dict[str, dict[str, Any]] = state["positions"]
    position = positions.get(code)
    if position is None:
        return _receipt(order, "REJECTED_NO_POSITION", f"卖出失败：未持有 {code}，订单作废")
    entry_date = str(position.get("entry_date", ""))
    if entry_date >= trade_date:
        return _receipt(
            order,
            "BLOCKED_T_PLUS_1",
            f"卖出被拦截：{code} 为 {entry_date} 买入，T+1 规则不允许当日卖出",
        )
    open_p = _to_float(bar.get("open"))
    high_p = _to_float(bar.get("high"), open_p)
    limit_raw = order.get("limit_price")
    limit_price = _to_float(limit_raw) if limit_raw is not None else None
    base_price = open_p
    if limit_price is not None and open_p < limit_price <= high_p:
        base_price = limit_price
    slippage = _to_float(risk.get("slippage_bps"), 10.0) / 10_000.0
    fill_price = _round_price(base_price * (1.0 - slippage), instrument_type)
    if fill_price <= 0:
        return _receipt(order, "UNFILLED_NO_PRICE", "卖单成交价异常，撤单")
    position_qty = int(position.get("quantity", 0))
    requested = int(order["quantity"])
    if requested >= position_qty:
        # Full-liquidation sells may include odd lots (e.g. 130 or 1,050 shares
        # created by bonus shares / splits) and clear them in one go.
        quantity = position_qty
    else:
        quantity = (min(requested, position_qty) // LOT_SIZE) * LOT_SIZE
        if quantity < LOT_SIZE:
            return _receipt(order, "REJECTED_NO_POSITION", f"卖出失败：{code} 持仓不足 100 股")
    if quantity <= 0:
        return _receipt(order, "REJECTED_NO_POSITION", f"卖出失败：{code} 无可卖持仓")
    amount = fill_price * quantity
    commission = _commission(amount, risk, instrument_type)
    stamp_duty = _stamp_duty(amount, instrument_type, "SELL", risk)
    net_proceeds = amount - commission - stamp_duty
    entry_price = _to_float(position.get("entry_price"))
    total_entry_fee = _to_float(position.get("entry_fee"))
    allocated_entry_fee = total_entry_fee * (quantity / position_qty) if position_qty > 0 else 0.0
    cost_basis = entry_price * quantity + allocated_entry_fee
    realized_pnl = net_proceeds - cost_basis
    realized_pnl_pct = (realized_pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0
    try:
        holding_days = (date.fromisoformat(trade_date) - date.fromisoformat(entry_date)).days
    except ValueError:
        holding_days = 0
    if abs(realized_pnl) < 0.01:
        outcome = "FLAT"
    elif realized_pnl > 0:
        outcome = "WIN"
    else:
        outcome = "LOSS"
    cash = _to_float(state.get("cash")) + net_proceeds
    state["cash"] = round(cash, 2)
    if quantity >= position_qty:
        positions.pop(code, None)
    else:
        remainder = position_qty - quantity
        position["quantity"] = remainder
        position["entry_fee"] = round(total_entry_fee - allocated_entry_fee, 2)
        position["market_value"] = round(fill_price * remainder, 2)
    message = (
        f"卖出成交 {code} {order.get('name', '')} {quantity}股 @ {fill_price:.3f}，"
        f"佣金 {commission:.2f} 元、印花税 {stamp_duty:.2f} 元，"
        f"实现盈亏 {realized_pnl:+.2f} 元（{realized_pnl_pct:+.2f}%，持有 {holding_days} 天）"
    )
    trade = {
        "trade_date": trade_date,
        "order_id": order.get("order_id"),
        "code": code,
        "name": order.get("name", code),
        "instrument_type": instrument_type,
        "side": "SELL",
        "quantity": quantity,
        "price": fill_price,
        "amount": round(amount, 2),
        "commission": commission,
        "stamp_duty": stamp_duty,
        "total_fee": round(commission + stamp_duty, 2),
        "cash_after": state["cash"],
        "reason": order.get("reason", ""),
        "realized_pnl": round(realized_pnl, 2),
        "realized_pnl_pct": round(realized_pnl_pct, 4),
        "holding_days": holding_days,
        "outcome": outcome,
    }
    state["trades"].append(trade)
    return _receipt(
        order,
        "FILLED",
        message,
        filled_price=fill_price,
        quantity=quantity,
        commission=commission,
        stamp_duty=stamp_duty,
        amount=amount,
        realized_pnl=round(realized_pnl, 2),
    )


def settle_pending_orders_for_date(
    state: dict[str, Any],
    trade_date: str,
    bars_today: Mapping[str, Mapping[str, Any]],
    rules: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Settle only orders created on an earlier date (strict T -> T+1, no lookahead)."""
    cfg = load_shadow_lab_rules(rules)
    risk = _as_mapping(cfg.get("risk"))
    today = normalize_date_iso(trade_date)
    receipts: list[dict[str, Any]] = []
    for order in state["pending_orders"]:
        if order.get("status") not in ACTIVE_ORDER_STATUSES:
            continue
        created_date = str(order.get("created_date", ""))
        if created_date >= today:
            continue
        code = str(order.get("code", ""))
        side = str(order.get("side", "")).upper()
        bar = _as_mapping(bars_today.get(code))
        order["last_attempt_date"] = today
        if not bar:
            order["status"] = "DEFERRED_SUSPENDED"
            order["note"] = "当日无行情（停牌/缺数据），委托顺延至下一交易日"
            receipts.append(_receipt(order, "DEFERRED_SUSPENDED", str(order["note"])))
            continue
        if side == "BUY" and _is_one_word_limit_up(bar, code, risk):
            order["status"] = "UNFILLED_LIMIT_UP"
            order["settled_date"] = today
            order["note"] = "一字涨停无法买入，委托撤单"
            receipts.append(_receipt(order, "UNFILLED_LIMIT_UP", str(order["note"])))
            continue
        if side == "SELL" and _is_one_word_limit_down(bar, code, risk):
            order["status"] = "DEFERRED_LIMIT_DOWN"
            order["note"] = "一字跌停无法卖出，委托顺延至下一交易日"
            receipts.append(_receipt(order, "DEFERRED_LIMIT_DOWN", str(order["note"])))
            continue
        if side == "BUY":
            receipt = _fill_buy(state, order, today, bar, cfg)
        else:
            receipt = _fill_sell(state, order, today, bar, cfg)
        status = str(receipt["status"])
        order["status"] = status
        order["note"] = receipt["message"]
        order["fill_price"] = receipt["filled_price"]
        order["fill_quantity"] = receipt["quantity"]
        if status.startswith("FILLED"):
            order["settled_date"] = today
        elif status.startswith(("UNFILLED", "REJECTED", "BLOCKED")):
            order["settled_date"] = today
        receipts.append(receipt)
    return receipts


def mark_to_market(
    state: dict[str, Any],
    trade_date: str,
    bars_today: Mapping[str, Mapping[str, Any]],
    benchmark_close: float | None = None,
) -> dict[str, Any]:
    """Mark positions to the day's close and append an idempotent equity curve point."""
    today = normalize_date_iso(trade_date)
    market_value = 0.0
    for code, position in state["positions"].items():
        bar = _as_mapping(bars_today.get(code))
        if bar:
            last_price = _to_float(bar.get("close"), _to_float(position.get("last_price")))
            high_price = _to_float(bar.get("high"), last_price)
        else:
            last_price = _to_float(
                position.get("last_price"), _to_float(position.get("entry_price"))
            )
            high_price = last_price
        entry_price = _to_float(position.get("entry_price"))
        quantity = int(position.get("quantity", 0))
        market_value += last_price * quantity
        position["last_price"] = round(last_price, 4)
        position["market_value"] = round(last_price * quantity, 2)
        position["unrealized_pnl"] = round((last_price - entry_price) * quantity, 2)
        position["unrealized_pnl_pct"] = (
            round((last_price / entry_price - 1.0) * 100.0, 4) if entry_price > 0 else 0.0
        )
        peak_price = _to_float(position.get("peak_price"), entry_price)
        position["peak_price"] = round(max(peak_price, last_price, high_price), 4)
    cash = round(_to_float(state.get("cash")), 2)
    equity = round(cash + market_value, 2)
    peak_equity = max(_to_float(state.get("peak_equity"), equity), equity)
    state["peak_equity"] = round(peak_equity, 2)
    drawdown_pct = ((equity / peak_equity - 1.0) * 100.0) if peak_equity > 0 else 0.0
    drawdown_pct = round(min(0.0, drawdown_pct), 4)
    state["max_drawdown_pct"] = round(
        min(_to_float(state.get("max_drawdown_pct"), 0.0), drawdown_pct), 4
    )
    point: dict[str, Any] = {
        "date": today,
        "equity": equity,
        "cash": cash,
        "market_value": round(market_value, 2),
        "position_count": len(state["positions"]),
        "benchmark_close": round(benchmark_close, 4) if benchmark_close is not None else None,
        "drawdown_pct": drawdown_pct,
    }
    curve: list[dict[str, Any]] = state["equity_curve"]
    replaced = False
    for index, existing in enumerate(curve):
        if existing.get("date") == today:
            curve[index] = point
            replaced = True
            break
    if not replaced:
        curve.append(point)
        curve.sort(key=lambda item: str(item.get("date", "")))
    state["last_marked_date"] = today
    return state


def _action_field(action: Any, name: str, default: float = 0.0) -> float:
    if isinstance(action, Mapping):
        raw = action.get(name, default)
    else:
        raw = getattr(action, name, default)
    return _to_float(raw, default)


def _action_category(action: Any) -> int:
    if isinstance(action, Mapping):
        raw = action.get("category", 0)
    else:
        raw = getattr(action, "category", 0)
    try:
        return int(raw)
    except TypeError, ValueError:
        return 0


def _action_ex_date(action: Any) -> str:
    if isinstance(action, Mapping):
        raw = action.get("ex_date")
        if raw is None:
            raw = action.get("ex_dividend_date")
    else:
        raw = getattr(action, "ex_date", None)
    if raw is None:
        return ""
    try:
        return normalize_date_iso(str(raw)[:10])
    except ValueError:
        return ""


def _adjust_price_for_action(
    price: float,
    *,
    cash_per_share: float,
    share_multiplier: float,
    instrument_type: str,
) -> float:
    tick = 10.0 ** (-_price_precision(instrument_type))
    adjusted = (price - cash_per_share) / share_multiplier
    return max(tick, _round_price(adjusted, instrument_type))


def apply_corporate_actions_for_date(
    state: dict[str, Any],
    trade_date: str,
    corporate_actions_today: Mapping[str, Sequence[Any]] | None,
    rules: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Settle ex-dividend / bonus-share / split events for positions held before today.

    Idempotent: processed ``code|date|category`` keys are recorded in
    ``state["corporate_actions_applied"]`` so repeated calls (including engine
    ``force=True`` reruns) never double-credit cash dividends or double-split
    shares.  Only positions with ``entry_date < trade_date`` (and active orders
    created before ``trade_date``) are touched, so a buy filled on the ex-date
    receives no entitlement.

    * Category 1 cash dividend: credits ``quantity * cash_per_share`` to cash
      and ``position["dividends_received"]`` and lowers entry/stop/peak/last
      prices by ``cash_per_share`` (floored at one tick) so the ex-date does
      not show a fake loss or trigger a false stop.
    * Category 1 bonus/transfer shares and category 11 splits: scales quantity
      by ``share_multiplier`` and divides prices by the same multiplier so cost
      basis and stop distance stay unchanged.
    * Pre-ex-date active orders: re-price ``limit_price`` / ``stop_price`` with
      ``(p - cash_per_share) / share_multiplier`` and scale active SELL order
      quantities for split/bonus shares.
    """
    del rules  # settlement math needs no risk config; kept for API symmetry
    if not corporate_actions_today:
        return []
    today = normalize_date_iso(trade_date)
    applied_raw: list[Any] = state.setdefault("corporate_actions_applied", [])
    applied_set = {str(item) for item in applied_raw}
    log_raw: list[Any] = state.setdefault("corporate_actions_log", [])
    positions: dict[str, dict[str, Any]] = state["positions"]
    pending_orders: list[dict[str, Any]] = state["pending_orders"]
    results: list[dict[str, Any]] = []

    for code in sorted(corporate_actions_today):
        actions = corporate_actions_today.get(code) or ()
        position = positions.get(code)
        entry_date = str(position.get("entry_date", "")) if position is not None else ""
        eligible_position = position is not None and bool(entry_date) and entry_date < today
        old_orders = [
            order
            for order in pending_orders
            if str(order.get("code", "")) == code
            and order.get("status") in ACTIVE_ORDER_STATUSES
            and str(order.get("created_date", "")) < today
        ]
        if not eligible_position and not old_orders:
            continue
        for action in actions:
            category = _action_category(action)
            if category not in (1, 11):
                continue
            ex_date = _action_ex_date(action)
            if ex_date and ex_date != today:
                continue
            event_key = f"{code}|{today}|{category}"
            if event_key in applied_set:
                continue
            cash_per_share = (
                round(_action_field(action, "cash_dividend_per_10") / 10.0, 6)
                if category == 1
                else 0.0
            )
            if cash_per_share < 0.0:
                cash_per_share = 0.0
            bonus_per_10 = _action_field(action, "bonus_per_10") if category == 1 else 0.0
            if bonus_per_10 < 0.0:
                bonus_per_10 = 0.0
            split_ratio = _action_field(action, "split_ratio")
            share_multiplier = (1.0 + bonus_per_10 / 10.0) * (
                split_ratio if split_ratio > 0.0 else 1.0
            )
            if share_multiplier <= 0.0:
                continue
            if cash_per_share <= 0.0 and abs(share_multiplier - 1.0) <= 1e-9:
                continue

            prices_before: dict[str, float] = {}
            cash_credit = 0.0
            qty_before = 0
            qty_after = 0
            if eligible_position:
                assert position is not None
                instrument_type = str(position.get("instrument_type", "STOCK")).upper()
                qty_before = int(_to_float(position.get("quantity"), 0.0))
                for field_name in ("entry_price", "stop_price", "peak_price", "last_price"):
                    raw_value = position.get(field_name)
                    if raw_value is None:
                        continue
                    old_price = _to_float(raw_value)
                    prices_before[field_name] = old_price
                    position[field_name] = _adjust_price_for_action(
                        old_price,
                        cash_per_share=cash_per_share,
                        share_multiplier=share_multiplier,
                        instrument_type=instrument_type,
                    )
                if cash_per_share > 0.0 and qty_before > 0:
                    cash_credit = round(qty_before * cash_per_share, 2)
                    if cash_credit:
                        state["cash"] = round(_to_float(state.get("cash")) + cash_credit, 2)
                        position["dividends_received"] = round(
                            _to_float(position.get("dividends_received"), 0.0) + cash_credit,
                            2,
                        )
                if abs(share_multiplier - 1.0) > 1e-9:
                    qty_after = max(1, int(round(qty_before * share_multiplier)))
                    position["quantity"] = qty_after
                else:
                    qty_after = qty_before
                last_price = _to_float(
                    position.get("last_price"), _to_float(position.get("entry_price"))
                )
                entry_price = _to_float(position.get("entry_price"))
                position["market_value"] = round(last_price * qty_after, 2)
                position["unrealized_pnl"] = round((last_price - entry_price) * qty_after, 2)
                position["unrealized_pnl_pct"] = (
                    round((last_price / entry_price - 1.0) * 100.0, 4) if entry_price > 0 else 0.0
                )
            position_qty_after = (
                int(_to_float(position.get("quantity"), 0.0)) if position is not None else 0
            )
            order_changes: list[dict[str, Any]] = []
            for order in old_orders:
                order_type = str(order.get("instrument_type", "STOCK")).upper()
                change: dict[str, Any] = {
                    "order_id": order.get("order_id"),
                    "side": order.get("side"),
                }
                changed = False
                if order.get("limit_price") is not None:
                    before_limit = _to_float(order["limit_price"])
                    after_limit = _adjust_price_for_action(
                        before_limit,
                        cash_per_share=cash_per_share,
                        share_multiplier=share_multiplier,
                        instrument_type=order_type,
                    )
                    order["limit_price"] = after_limit
                    change["limit_price_before"] = before_limit
                    change["limit_price_after"] = after_limit
                    changed = True
                if order.get("stop_price") is not None:
                    before_stop = _to_float(order["stop_price"])
                    after_stop = _adjust_price_for_action(
                        before_stop,
                        cash_per_share=cash_per_share,
                        share_multiplier=share_multiplier,
                        instrument_type=order_type,
                    )
                    order["stop_price"] = after_stop
                    change["stop_price_before"] = before_stop
                    change["stop_price_after"] = after_stop
                    changed = True
                if (
                    str(order.get("side", "")).upper() == "SELL"
                    and abs(share_multiplier - 1.0) > 1e-9
                ):
                    before_qty = int(_to_float(order.get("quantity"), 0.0))
                    scaled_qty = max(1, int(round(before_qty * share_multiplier)))
                    after_qty = (
                        min(scaled_qty, position_qty_after)
                        if position_qty_after > 0
                        else scaled_qty
                    )
                    order["quantity"] = after_qty
                    change["quantity_before"] = before_qty
                    change["quantity_after"] = after_qty
                    changed = True
                if changed:
                    order_changes.append(change)

            applied_set.add(event_key)
            applied_raw.append(event_key)
            note_parts: list[str] = []
            if cash_per_share > 0.0:
                note_parts.append(
                    f"每10股派现 {cash_per_share * 10.0:.4f} 元，现金入账 {cash_credit:.2f} 元"
                )
            if abs(share_multiplier - 1.0) > 1e-9:
                note_parts.append(
                    f"送转/拆股倍数 {share_multiplier:.4f}，持仓 {qty_before} → {qty_after} 股"
                )
            if order_changes:
                note_parts.append(f"同步调整除权前活跃委托 {len(order_changes)} 笔")
            log_entry: dict[str, Any] = {
                "trade_date": today,
                "code": code,
                "category": category,
                "event_key": event_key,
                "cash_per_share": cash_per_share,
                "bonus_per_share": round(bonus_per_10 / 10.0, 6),
                "split_ratio": split_ratio,
                "share_multiplier": round(share_multiplier, 8),
                "quantity_before": qty_before,
                "quantity_after": qty_after,
                "cash_credit": cash_credit,
                "dividends_received": (
                    round(_to_float(position.get("dividends_received"), 0.0), 2)
                    if position is not None and eligible_position
                    else 0.0
                ),
                "prices_before": prices_before,
                "position_after": (
                    {
                        "entry_price": position.get("entry_price"),
                        "stop_price": position.get("stop_price"),
                        "peak_price": position.get("peak_price"),
                        "last_price": position.get("last_price"),
                        "quantity": position.get("quantity"),
                        "market_value": position.get("market_value"),
                    }
                    if position is not None and eligible_position
                    else {}
                ),
                "orders_adjusted": order_changes,
                "note": (
                    f"除权除息结算 {code}（类别 {category}）："
                    + "；".join(note_parts or ["无可执行变动"])
                ),
            }
            log_raw.append(log_entry)
            results.append(log_entry)
    return results
