"""ADR-008 Gate-5 Multi-Track Parallel Shadow Arena (Champion + Benchmark + Challengers).

Runs 5 isolated virtual shadow tracks side-by-side on identical PIT market data
and identical T+1 / fee / slippage broker simulation:
1. ``CHAMPION_HYBRID``           (current production Champion baseline)
2. ``BENCHMARK_HS300_EW``        (low-turnover broad-index/dividend ETF benchmark)
3. ``CHALLENGER_REGIME_DEFENSIVE`` (regime-aware defensive weight reduction)
4. ``CHALLENGER_SLOW_TREND``     (mid/long-horizon trend + tight single-name cap)
5. ``CHALLENGER_CONFLICT_FILTER`` (ADR-008 disagreement/overheat filter)

Strict governance invariants:
- ``real_money=False``, ``authority=False``, ``live_execution_blocked=True``,
  ``broker_connected=False``.
- Completely isolated from ``HUMAN_MANUAL`` and existing ``shadow_lab_state.json``.
- Never auto-promotes any challenger into production; outputs Gate-5 promotion
  readiness evidence requiring explicit human sign-off.
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from trading_system.shadow_lab.broker_sim import create_initial_strategy_state
from trading_system.shadow_lab.engine import run_shadow_lab_day
from trading_system.shadow_lab.etf_universe import (
    _as_list,
    _as_mapping,
    _to_float,
    load_shadow_lab_rules,
    normalize_date_iso,
)

ARENA_CONFIG_PATH: Final[Path] = (
    Path(__file__).resolve().parent / "configs" / "v1_arena_tracks.json"
)
ARENA_STATE_SCHEMA: Final[str] = "ts.shadow_lab.arena_state@1.0"
ARENA_GOVERNANCE_FLAGS: Final[dict[str, Any]] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "mode": "SHADOW_MULTI_TRACK_ARENA",
    "broker_connected": False,
    "real_money": False,
    "live_execution_blocked": True,
    "human_signoff_required": True,
}

TrackRole = Literal["CHAMPION", "BENCHMARK", "CHALLENGER"]


@dataclass(frozen=True)
class ArenaTrackSpec:
    track_id: str
    role: TrackRole
    base_strategy_id: str
    display_name: str
    description: str
    enabled: bool
    risk_overrides: Mapping[str, Any]
    strategy_overrides: Mapping[str, Any]
    arena_behavior: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "track_id": self.track_id,
            "role": self.role,
            "base_strategy_id": self.base_strategy_id,
            "display_name": self.display_name,
            "description": self.description,
            "enabled": self.enabled,
            "risk_overrides": dict(self.risk_overrides),
            "strategy_overrides": dict(self.strategy_overrides),
            "arena_behavior": dict(self.arena_behavior),
        }


def load_arena_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or ARENA_CONFIG_PATH
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError(f"Invalid arena config JSON at {path}")
    return parsed


def list_arena_tracks(config: Mapping[str, Any] | None = None) -> tuple[ArenaTrackSpec, ...]:
    cfg = config if config is not None else load_arena_config()
    specs: list[ArenaTrackSpec] = []
    for raw in _as_list(cfg.get("tracks")):
        item = _as_mapping(raw)
        tid = str(item.get("track_id") or "").strip()
        if not tid:
            continue
        role_raw = str(item.get("role") or "CHALLENGER").upper()
        role: TrackRole = (
            role_raw if role_raw in {"CHAMPION", "BENCHMARK", "CHALLENGER"} else "CHALLENGER"  # type: ignore[assignment]
        )
        specs.append(
            ArenaTrackSpec(
                track_id=tid,
                role=role,
                base_strategy_id=str(item.get("base_strategy_id") or "STRAT_HYBRID_RIGHT_SIDE"),
                display_name=str(item.get("display_name") or tid),
                description=str(item.get("description") or ""),
                enabled=bool(item.get("enabled", True)),
                risk_overrides=dict(_as_mapping(item.get("risk_overrides"))),
                strategy_overrides=dict(_as_mapping(item.get("strategy_overrides"))),
                arena_behavior=dict(_as_mapping(item.get("arena_behavior"))),
            )
        )
    return tuple(specs)


def _merge_rules_for_track(
    base_rules: Mapping[str, Any],
    spec: ArenaTrackSpec,
) -> dict[str, Any]:
    merged = copy.deepcopy(dict(base_rules))
    risk = dict(_as_mapping(merged.get("risk")))
    risk.update(dict(spec.risk_overrides))
    merged["risk"] = risk

    strategies = dict(_as_mapping(merged.get("strategies")))
    base_params = dict(_as_mapping(strategies.get(spec.base_strategy_id)))
    base_params.update(dict(spec.strategy_overrides))
    strategies[spec.base_strategy_id] = base_params
    merged["strategies"] = strategies
    return merged


def _classify_simple_regime(market_context: Mapping[str, Any]) -> str:
    tradability = str(market_context.get("tradability") or "").upper()
    red_lights = int(_to_float(market_context.get("red_lights"), 0.0))
    green_lights = int(_to_float(market_context.get("green_lights"), 0.0))
    if tradability in {"DEFENSIVE", "CASH_FIRST", "HALT"} or red_lights >= 2:
        return "DEFENSIVE"
    if tradability in {"ACTIVE", "OFFENSIVE"} or (green_lights >= 2 and red_lights == 0):
        return "OFFENSIVE"
    return "CONSOLIDATION"


def _filter_inputs_for_track(
    spec: ArenaTrackSpec,
    *,
    market_context: Mapping[str, Any],
    etf_universe_items: Sequence[Mapping[str, Any]],
    stock_candidates: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Apply transparent, white-box track pre-filters without mutating shared inputs."""

    behavior = spec.arena_behavior
    ctx = dict(market_context)
    regime = _classify_simple_regime(ctx)

    # Benchmark track: passive broad-index / dividend ETF universe only
    if behavior.get("benchmark_passive_etf_only"):
        preferred = {
            str(code).upper() for code in _as_list(behavior.get("benchmark_preferred_codes"))
        }
        etfs = [
            dict(item)
            for item in etf_universe_items
            if str(item.get("code") or "").upper() in preferred
            or str(item.get("category") or "").upper() == "BROAD_INDEX"
        ]
        # Prefer explicit benchmark ETFs first
        etfs.sort(
            key=lambda x: (
                0 if str(x.get("code") or "").upper() in preferred else 1,
                -_to_float(x.get("avg20_amount")),
            )
        )
        return etfs[:5], [], ctx

    etfs_out = [dict(item) for item in etf_universe_items]
    stocks_out = [dict(item) for item in stock_candidates]

    # Regime defensive challenger: suppress momentum-chasing in DEFENSIVE regime
    if behavior.get("defensive_blocks_momentum_chase") and regime == "DEFENSIVE":
        stocks_out = []
        etfs_out = [
            item
            for item in etfs_out
            if str(item.get("category") or "").upper() in {"COMMODITY", "BROAD_INDEX"}
            and _to_float(item.get("dist_ma20_pct"), 0.0) <= 5.0
        ]

    # Slow trend / mainline-required challengers: drop non-mainline stocks
    if behavior.get("require_mainline_for_stock"):
        stocks_out = [
            item
            for item in stocks_out
            if str(item.get("mainline") or "").strip()
            or str(item.get("cohort_role") or "").upper() in {"LEADER", "CO_LEADER"}
        ]

    # Conflict filter challenger: filter out overheated or short-vs-midterm divergent items
    if behavior.get("conflict_filter_enabled"):

        def _is_aligned(item: Mapping[str, Any]) -> bool:
            if str(item.get("conflict_status") or "").upper() == "CONFLICT_WAIT":
                return False
            dist = _to_float(item.get("dist_ma20_pct"), 0.0)
            ret_5d = item.get("ret_5d")
            vol_ratio = item.get("vol_ratio_5_20")
            if dist > 8.5:
                return False
            # High-volume negative short-term momentum divergence
            if (
                isinstance(ret_5d, int | float)
                and float(ret_5d) < -1.5
                and isinstance(vol_ratio, int | float)
                and float(vol_ratio) >= 1.5
            ):
                return False
            return True

        etfs_out = [item for item in etfs_out if _is_aligned(item)]
        stocks_out = [item for item in stocks_out if _is_aligned(item)]

    return etfs_out, stocks_out, ctx


def create_initial_arena_state(
    *,
    initial_cash: float = 1_000_000.0,
    config: Mapping[str, Any] | None = None,
    base_rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a fresh isolated multi-track arena state (virtual money only)."""

    arena_cfg = config if config is not None else load_arena_config()
    rules = load_shadow_lab_rules(base_rules)
    tracks = list_arena_tracks(arena_cfg)
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")

    track_states: dict[str, Any] = {}
    for spec in tracks:
        merged_rules = _merge_rules_for_track(rules, spec)
        merged_rules["risk"]["initial_cash"] = float(initial_cash)
        ledger = create_initial_strategy_state(
            spec.base_strategy_id,
            rules=merged_rules,
        )
        ledger["arena_track_id"] = spec.track_id
        ledger["arena_role"] = spec.role
        track_states[spec.track_id] = {
            "spec": spec.to_dict(),
            "ledger": ledger,
            "regimes_observed": [],
        }

    return {
        "schema": ARENA_STATE_SCHEMA,
        **ARENA_GOVERNANCE_FLAGS,
        "created_at": now_iso,
        "updated_at": now_iso,
        "last_run_date": None,
        "promotion_gate": dict(_as_mapping(arena_cfg.get("promotion_gate"))),
        "tracks": track_states,
    }


def run_arena_day(
    arena_state: dict[str, Any],
    *,
    trade_date: str,
    market_context: Mapping[str, Any],
    mainlines: Sequence[Mapping[str, Any]],
    news_items: Sequence[Mapping[str, Any]],
    etf_universe_items: Sequence[Mapping[str, Any]],
    stock_candidates: Sequence[Mapping[str, Any]],
    bars_today: Mapping[str, Mapping[str, Any]],
    benchmark_close: float | None = None,
    base_rules: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
    force: bool = False,
    corporate_actions_today: Mapping[str, Sequence[Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Advance every enabled arena track by one PIT trading day (idempotent per date)."""

    today = normalize_date_iso(trade_date)
    arena_cfg = config if config is not None else load_arena_config()
    rules = load_shadow_lab_rules(base_rules)
    specs = {spec.track_id: spec for spec in list_arena_tracks(arena_cfg)}
    regime = _classify_simple_regime(market_context)

    tracks_map = arena_state.setdefault("tracks", {})
    track_results: list[dict[str, Any]] = []

    for tid, spec in specs.items():
        if not spec.enabled:
            continue
        if tid not in tracks_map:
            merged_init = _merge_rules_for_track(rules, spec)
            ledger_init = create_initial_strategy_state(
                spec.base_strategy_id,
                rules=merged_init,
            )
            ledger_init["arena_track_id"] = tid
            ledger_init["arena_role"] = spec.role
            tracks_map[tid] = {
                "spec": spec.to_dict(),
                "ledger": ledger_init,
                "regimes_observed": [],
            }

        entry = tracks_map[tid]
        ledger = entry["ledger"]
        merged_rules = _merge_rules_for_track(rules, spec)
        etfs_f, stocks_f, ctx_f = _filter_inputs_for_track(
            spec,
            market_context=market_context,
            etf_universe_items=etf_universe_items,
            stock_candidates=stock_candidates,
        )
        updated_ledger, day_summary = run_shadow_lab_day(
            ledger,
            trade_date=today,
            market_context=ctx_f,
            mainlines=mainlines,
            news_items=news_items,
            etf_universe_items=etfs_f,
            stock_candidates=stocks_f,
            bars_today=bars_today,
            benchmark_close=benchmark_close,
            rules=merged_rules,
            force=force,
            corporate_actions_today=corporate_actions_today,
        )
        entry["ledger"] = updated_ledger
        regimes_obs = list(entry.get("regimes_observed") or [])
        if regime not in regimes_obs:
            regimes_obs.append(regime)
        entry["regimes_observed"] = regimes_obs
        track_results.append(
            {
                "track_id": tid,
                "role": spec.role,
                "display_name": spec.display_name,
                **day_summary,
            }
        )

    arena_state["last_run_date"] = today
    arena_state["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    standings = evaluate_arena_standings(arena_state)

    summary = {
        **ARENA_GOVERNANCE_FLAGS,
        "ok": True,
        "trade_date": today,
        "regime": regime,
        "track_count": len(track_results),
        "track_results": track_results,
        "leaderboard": standings["leaderboard"],
    }
    return arena_state, summary


def _compute_track_metrics(ledger: Mapping[str, Any]) -> dict[str, Any]:
    """Compute ADR-008 Scorecard C metrics (net return, MaxDD, Calmar, Sortino, Utility J)."""

    initial_cash = max(1.0, _to_float(ledger.get("initial_cash"), 1_000_000.0))
    curve = [c for c in _as_list(ledger.get("equity_curve")) if isinstance(c, Mapping)]
    trades = [t for t in _as_list(ledger.get("trades")) if isinstance(t, Mapping)]

    trading_days = len(curve)
    if not curve:
        return {
            "trading_days": 0,
            "latest_equity": initial_cash,
            "total_return_pct": 0.0,
            "benchmark_return_pct": None,
            "excess_return_pct": None,
            "max_drawdown_pct": 0.0,
            "calmar_net": 0.0,
            "sortino_net": 0.0,
            "turnover_ratio": 0.0,
            "closed_trades": 0,
            "utility_j": 0.0,
            "position_count": len(_as_mapping(ledger.get("positions"))),
        }

    equities = [_to_float(pt.get("equity"), initial_cash) for pt in curve]
    latest_equity = equities[-1]
    total_return = latest_equity / initial_cash - 1.0

    # Benchmark return over same window if recorded
    bench_vals = [
        _to_float(pt.get("benchmark_close"))
        for pt in curve
        if isinstance(pt.get("benchmark_close"), int | float) and float(pt["benchmark_close"]) > 0
    ]
    bench_ret: float | None = None
    excess_ret: float | None = None
    if len(bench_vals) >= 2:
        bench_ret = bench_vals[-1] / bench_vals[0] - 1.0
        excess_ret = total_return - bench_ret

    # Max drawdown (positive magnitude, e.g. 0.08 = 8%)
    peak = initial_cash
    max_dd = 0.0
    daily_rets: list[float] = []
    prev_eq = initial_cash
    for eq in equities:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = max(0.0, 1.0 - eq / peak)
            if dd > max_dd:
                max_dd = dd
        if prev_eq > 0:
            daily_rets.append(eq / prev_eq - 1.0)
        prev_eq = eq

    # Annualized return & Sortino / Calmar (guard short windows cleanly)
    years = max(trading_days / 242.0, 1.0 / 242.0)
    ann_ret = (1.0 + total_return) ** (1.0 / years) - 1.0 if total_return > -0.99 else -1.0
    # Cap short-window annualized distortion so early noise cannot fake huge Calmar
    if trading_days < 20:
        ann_ret = total_return

    calmar = ann_ret / max(max_dd, 0.05)

    neg_rets = [r for r in daily_rets if r < 0.0]
    if neg_rets:
        downside_dev = math.sqrt(sum(r * r for r in neg_rets) / len(daily_rets)) * math.sqrt(242.0)
    else:
        downside_dev = 0.0
    sortino = ann_ret / max(downside_dev, 0.05)

    # Turnover & closed sell trade count
    traded_notional = sum(
        abs(_to_float(t.get("price")) * _to_float(t.get("quantity"))) for t in trades
    )
    turnover_ratio = traded_notional / initial_cash
    closed_trades = sum(1 for t in trades if str(t.get("side") or "").upper() == "SELL")

    # ADR-008 Scorecard C utility J(Theta) = Calmar + 0.5*Sortino - dd_penalty - turnover_penalty
    dd_excess = max(0.0, max_dd - 0.15)
    utility_j = calmar + 0.5 * sortino - 25.0 * (dd_excess**2) - 0.05 * turnover_ratio

    return {
        "trading_days": trading_days,
        "latest_equity": round(latest_equity, 2),
        "total_return_pct": round(total_return * 100.0, 3),
        "benchmark_return_pct": round(bench_ret * 100.0, 3) if bench_ret is not None else None,
        "excess_return_pct": round(excess_ret * 100.0, 3) if excess_ret is not None else None,
        "max_drawdown_pct": round(max_dd * 100.0, 3),
        "calmar_net": round(calmar, 4),
        "sortino_net": round(sortino, 4),
        "turnover_ratio": round(turnover_ratio, 3),
        "closed_trades": closed_trades,
        "utility_j": round(utility_j, 4),
        "position_count": len(_as_mapping(ledger.get("positions"))),
    }


def evaluate_arena_standings(arena_state: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate all arena tracks against ADR-008 Gate-5 promotion criteria."""

    gate_cfg = _as_mapping(arena_state.get("promotion_gate"))
    min_days = int(_to_float(gate_cfg.get("min_trading_days"), 60.0))
    min_closed = int(_to_float(gate_cfg.get("min_closed_trades"), 15.0))
    min_regimes = int(_to_float(gate_cfg.get("min_regimes_observed"), 2.0))
    min_margin = _to_float(gate_cfg.get("min_utility_margin_over_champion"), 0.15)
    max_dd_worse = _to_float(gate_cfg.get("max_drawdown_deterioration_pct"), 1.5)

    tracks_map = _as_mapping(arena_state.get("tracks"))
    rows: list[dict[str, Any]] = []
    champion_metrics: dict[str, Any] | None = None

    for tid, raw_entry in tracks_map.items():
        entry = _as_mapping(raw_entry)
        spec = _as_mapping(entry.get("spec"))
        ledger = _as_mapping(entry.get("ledger"))
        metrics = _compute_track_metrics(ledger)
        regimes_obs = [str(r) for r in _as_list(entry.get("regimes_observed"))]
        role = str(spec.get("role") or "CHALLENGER")
        if role == "CHAMPION":
            champion_metrics = metrics
        rows.append(
            {
                "track_id": str(tid),
                "role": role,
                "display_name": str(spec.get("display_name") or tid),
                "description": str(spec.get("description") or ""),
                "regimes_observed": regimes_obs,
                "metrics": metrics,
            }
        )

    champ_j = float(champion_metrics["utility_j"]) if champion_metrics else 0.0
    champ_dd = float(champion_metrics["max_drawdown_pct"]) if champion_metrics else 0.0

    for row in rows:
        role = row["role"]
        m = row["metrics"]
        regimes_cnt = len(row["regimes_observed"])
        blockers: list[str] = []

        if role == "CHAMPION":
            gate_status = "CURRENT_CHAMPION"
            note_cn = "现役卫冕基准轨道，保持现行规则供所有实验组对照。"
        elif role == "BENCHMARK":
            gate_status = "PASSIVE_BENCHMARK"
            note_cn = "低换手宽基/红利被动基准线，不参与晋升替换。"
        else:
            if m["trading_days"] < min_days:
                blockers.append(f"样本交易日不足（{m['trading_days']}/{min_days} 天）")
            if m["closed_trades"] < min_closed:
                blockers.append(f"完整闭环交易不足（{m['closed_trades']}/{min_closed} 笔）")
            if regimes_cnt < min_regimes:
                blockers.append(f"经历市场世道不足（{regimes_cnt}/{min_regimes} 种）")
            if m["utility_j"] < champ_j + min_margin:
                need_j = champ_j + min_margin
                blockers.append(
                    f"扣费效用未显著领先主冠军（{m['utility_j']:.3f} vs 需 >= {need_j:.3f}）"
                )
            if m["max_drawdown_pct"] > champ_dd + max_dd_worse:
                blockers.append(
                    f"最大回撤恶化超限（{m['max_drawdown_pct']:.2f}% vs 主冠军 {champ_dd:.2f}%）"
                )

            if blockers:
                gate_status = (
                    "ACCUMULATING_SAMPLES"
                    if (
                        m["trading_days"] < min_days
                        or m["closed_trades"] < min_closed
                        or regimes_cnt < min_regimes
                    )
                    else "BELOW_CHAMPION"
                )
                note_cn = "暂不可申请换版：" + "；".join(blockers)
            else:
                gate_status = "READY_FOR_HUMAN_REVIEW"
                note_cn = "已通过门 5 全部统计门槛，可生成对照证据单供本人终审签字（不自动切换）。"

        row["promotion_gate"] = {
            "status": gate_status,
            "human_signoff_required": True,
            "auto_promote_blocked": True,
            "days_progress_pct": round(min(100.0, m["trading_days"] / max(1, min_days) * 100.0), 1),
            "blockers": blockers,
            "note_cn": note_cn,
        }

    # Sort by role anchor or utility_j descending
    rows.sort(
        key=lambda item: (
            -float(item["metrics"]["utility_j"]),
            -float(item["metrics"]["total_return_pct"]),
            item["track_id"],
        )
    )
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank

    return {
        **ARENA_GOVERNANCE_FLAGS,
        "last_run_date": arena_state.get("last_run_date"),
        "promotion_gate_rules": {
            "min_trading_days": min_days,
            "min_closed_trades": min_closed,
            "min_regimes_observed": min_regimes,
            "min_utility_margin_over_champion": min_margin,
            "max_drawdown_deterioration_pct": max_dd_worse,
            "human_signoff_required": True,
        },
        "leaderboard": rows,
    }
