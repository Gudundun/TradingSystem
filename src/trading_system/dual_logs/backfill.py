"""Strict forward-only 20/60 trading-day outcome backfill & judge adjudication.

Reads previously frozen Store A time capsules and watched-not-bought records,
looks up realized bars strictly AFTER ``decision_date``, computes forward
returns / benchmark excess / max drawdown / max runup, adjudicates directional
judge accuracy (especially on ``CONFLICT_WAIT`` disputes), and appends new
records to ``outcomes_backfill.jsonl`` without ever modifying prior capsules.
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, Final
from zoneinfo import ZoneInfo

from trading_system.dual_logs.models import OutcomeBackfillEntry
from trading_system.dual_logs.storage import DualLogStore

DEFAULT_HORIZONS: Final[tuple[int, ...]] = (20, 60)
SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")

BarLoader = Callable[[str], Sequence[Mapping[str, Any]]]


def _now_iso() -> str:
    return datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")


def _extract_sorted_closes(
    bars: Sequence[Mapping[str, Any]],
) -> tuple[list[str], list[float]]:
    pairs: list[tuple[str, float]] = []
    for bar in bars:
        date_raw = str(bar.get("date") or bar.get("trade_date") or "").strip()[:10]
        close_raw = bar.get("close")
        if not date_raw or not isinstance(close_raw, int | float):
            continue
        close_val = float(close_raw)
        if close_val > 0:
            pairs.append((date_raw, close_val))
    pairs.sort(key=lambda item: item[0])
    return [p[0] for p in pairs], [p[1] for p in pairs]


def _forward_window_metrics(
    dates: list[str],
    closes: list[float],
    decision_date: str,
    horizon_days: int,
) -> dict[str, Any] | None:
    """Compute strictly causal forward return, drawdown & runup over ``horizon_days``."""

    if not dates or horizon_days <= 0:
        return None
    # Anchor on the last trading bar on or before decision_date (no lookahead).
    idx = bisect.bisect_right(dates, decision_date) - 1
    if idx < 0:
        return None
    end_idx = idx + horizon_days
    if end_idx >= len(dates):
        return None

    entry_close = closes[idx]
    end_close = closes[end_idx]
    window = closes[idx : end_idx + 1]
    peak = entry_close
    max_dd = 0.0
    max_runup = 0.0
    for price in window[1:]:
        if price > peak:
            peak = price
        dd = (price / peak - 1.0) * 100.0
        if dd < max_dd:
            max_dd = dd
        runup = (price / entry_close - 1.0) * 100.0
        if runup > max_runup:
            max_runup = runup

    return {
        "entry_date": dates[idx],
        "end_date": dates[end_idx],
        "entry_close": entry_close,
        "end_close": end_close,
        "return_pct": (end_close / entry_close - 1.0) * 100.0,
        "max_drawdown_pct": max_dd,
        "max_runup_pct": max_runup,
    }


def adjudicate_judges_for_outcome(
    *,
    module_vectors: Sequence[Mapping[str, Any]],
    realized_return_pct: float,
    excess_return_pct: float | None,
    conflict_status: str,
    neutral_band_pct: float = 2.0,
) -> dict[str, Any]:
    """Post-mortem directional adjudication of each judge vector on realized returns."""

    metric = excess_return_pct if excess_return_pct is not None else realized_return_pct
    if metric >= neutral_band_pct:
        actual_dir = "UP"
    elif metric <= -neutral_band_pct:
        actual_dir = "DOWN"
    else:
        actual_dir = "FLAT"

    correct_judges: list[str] = []
    wrong_judges: list[str] = []
    abstained_judges: list[str] = []
    details: list[dict[str, Any]] = []

    for vec in module_vectors:
        mod_id = str(vec.get("module_id") or "unknown")
        coverage = float(vec.get("coverage") or 0.0)
        score = float(vec.get("score") or 0.0)
        gate_raw = vec.get("gate")
        gate = int(gate_raw) if isinstance(gate_raw, int | float) else 1

        if coverage <= 0.05:
            abstained_judges.append(mod_id)
            verdict = "ABSTAINED_NO_DATA"
        elif gate == 0:
            if actual_dir == "DOWN":
                correct_judges.append(mod_id)
                verdict = "VETO_SAVED_LOSS"
            elif actual_dir == "UP":
                wrong_judges.append(mod_id)
                verdict = "VETO_MISSED_UPSIDE"
            else:
                verdict = "VETO_NEUTRAL"
        elif abs(score) < 0.15 or actual_dir == "FLAT":
            verdict = "NEUTRAL"
        elif (score > 0 and actual_dir == "UP") or (score < 0 and actual_dir == "DOWN"):
            correct_judges.append(mod_id)
            verdict = "DIRECTION_CORRECT"
        else:
            wrong_judges.append(mod_id)
            verdict = "DIRECTION_WRONG"

        details.append(
            {
                "module_id": mod_id,
                "gate": gate,
                "score": round(score, 4),
                "coverage": round(coverage, 4),
                "verdict": verdict,
            }
        )

    return {
        "actual_direction": actual_dir,
        "metric_used": "excess_return_pct" if excess_return_pct is not None else "return_pct",
        "metric_value_pct": round(metric, 4),
        "conflict_case": conflict_status == "CONFLICT_WAIT",
        "correct_judges": correct_judges,
        "wrong_judges": wrong_judges,
        "abstained_judges": abstained_judges,
        "judge_details": details,
    }


def _collect_backfill_targets(
    store: DualLogStore,
) -> list[dict[str, Any]]:
    """Collect deduplicated candidate targets from frozen capsules & watched ledger."""

    targets: list[dict[str, Any]] = []
    for capsule in store.read_capsules():
        cap_id = str(capsule.get("capsule_id") or "")
        trade_date = str(capsule.get("trade_date") or "")[:10]
        if not cap_id or not trade_date:
            continue
        vectors_by_symbol: dict[str, tuple[str, list[Mapping[str, Any]]]] = {}
        for agg in capsule.get("judge_aggregations") or ():
            if not isinstance(agg, Mapping):
                continue
            sym = str(agg.get("symbol") or "").strip()
            if not sym:
                continue
            c_status = str(agg.get("conflict_status") or "UNKNOWN")
            raw_vecs = agg.get("module_vectors")
            vecs = (
                [v for v in raw_vecs if isinstance(v, Mapping)]
                if isinstance(raw_vecs, list)
                else []
            )
            vectors_by_symbol[sym] = (c_status, vecs)

        seen_syms: set[str] = set()
        for act in capsule.get("decision_actions") or ():
            if not isinstance(act, Mapping):
                continue
            sym = str(act.get("symbol") or "").strip()
            if not sym or sym in seen_syms:
                continue
            seen_syms.add(sym)
            c_status, vecs = vectors_by_symbol.get(
                sym, (str(act.get("conflict_status") or "UNKNOWN"), [])
            )
            targets.append(
                {
                    "capsule_id": cap_id,
                    "trade_date": trade_date,
                    "symbol": sym,
                    "name": str(act.get("name") or sym),
                    "action": str(act.get("action") or "NO_ACTION"),
                    "conflict_status": c_status,
                    "module_vectors": vecs,
                }
            )

        for sym, (c_status, vecs) in vectors_by_symbol.items():
            if sym in seen_syms:
                continue
            seen_syms.add(sym)
            targets.append(
                {
                    "capsule_id": cap_id,
                    "trade_date": trade_date,
                    "symbol": sym,
                    "name": sym,
                    "action": "EVALUATED_SNAPSHOT",
                    "conflict_status": c_status,
                    "module_vectors": vecs,
                }
            )

    for watched in store.read_watched():
        rec_id = str(watched.get("record_id") or "")
        trade_date = str(watched.get("trade_date") or "")[:10]
        sym = str(watched.get("symbol") or "").strip()
        if not rec_id or not trade_date or not sym:
            continue
        judge_summary = watched.get("judge_summary")
        watched_vecs: list[Mapping[str, Any]] = []
        c_status = "UNKNOWN"
        if isinstance(judge_summary, Mapping):
            c_status = str(judge_summary.get("conflict_status") or "UNKNOWN")
            raw_vecs = judge_summary.get("module_vectors")
            if isinstance(raw_vecs, list):
                watched_vecs = [v for v in raw_vecs if isinstance(v, Mapping)]
        targets.append(
            {
                "capsule_id": rec_id,
                "trade_date": trade_date,
                "symbol": sym,
                "name": str(watched.get("name") or sym),
                "action": str(watched.get("action") or "WATCHED_NOT_BOUGHT"),
                "conflict_status": c_status,
                "module_vectors": watched_vecs,
            }
        )
    return targets


def run_outcome_backfill(
    store: DualLogStore,
    bar_loader: BarLoader,
    *,
    benchmark_symbol: str = "000300.SH",
    horizons: Sequence[int] = DEFAULT_HORIZONS,
) -> dict[str, Any]:
    """Scan frozen Store A records and append newly matured 20/60d outcomes."""

    existing_keys: set[tuple[str, str, int]] = set()
    for row in store.read_outcomes():
        existing_keys.add(
            (
                str(row.get("capsule_id") or ""),
                str(row.get("symbol") or ""),
                int(row.get("horizon_days") or 0),
            )
        )

    bench_dates, bench_closes = _extract_sorted_closes(bar_loader(benchmark_symbol))
    bars_cache: dict[str, tuple[list[str], list[float]]] = {}
    targets = _collect_backfill_targets(store)

    appended: list[dict[str, Any]] = []
    skipped_already_done = 0
    skipped_not_matured = 0
    skipped_missing_bars = 0

    for target in targets:
        sym = str(target["symbol"])
        if sym not in bars_cache:
            bars_cache[sym] = _extract_sorted_closes(bar_loader(sym))
        dates, closes = bars_cache[sym]
        if not dates:
            skipped_missing_bars += 1
            continue

        for horizon in horizons:
            key = (str(target["capsule_id"]), sym, int(horizon))
            if key in existing_keys:
                skipped_already_done += 1
                continue
            win = _forward_window_metrics(dates, closes, str(target["trade_date"]), int(horizon))
            if win is None:
                skipped_not_matured += 1
                continue

            bench_win = _forward_window_metrics(
                bench_dates, bench_closes, str(target["trade_date"]), int(horizon)
            )
            bench_ret = float(bench_win["return_pct"]) if bench_win is not None else None
            excess_ret = float(win["return_pct"]) - bench_ret if bench_ret is not None else None
            adjudication = adjudicate_judges_for_outcome(
                module_vectors=target["module_vectors"],
                realized_return_pct=float(win["return_pct"]),
                excess_return_pct=excess_ret,
                conflict_status=str(target["conflict_status"]),
            )
            entry = OutcomeBackfillEntry(
                backfill_id=f"bf_{target['capsule_id']}_{sym}_{horizon}d",
                capsule_id=str(target["capsule_id"]),
                symbol=sym,
                name=str(target["name"]),
                action=str(target["action"]),
                decision_date=str(target["trade_date"]),
                horizon_days=int(horizon),
                evaluated_end_date=str(win["end_date"]),
                backfilled_at=_now_iso(),
                entry_close=float(win["entry_close"]),
                end_close=float(win["end_close"]),
                forward_return_pct=float(win["return_pct"]),
                benchmark_return_pct=bench_ret,
                excess_return_pct=excess_ret,
                max_drawdown_pct=float(win["max_drawdown_pct"]),
                max_runup_pct=float(win["max_runup_pct"]),
                conflict_status=str(target["conflict_status"]),
                judge_adjudication=adjudication,
            )
            store.append_outcome_backfill(entry)
            existing_keys.add(key)
            appended.append(entry.to_dict())

    return {
        "ok": True,
        "appended_count": len(appended),
        "skipped_already_done": skipped_already_done,
        "skipped_not_matured": skipped_not_matured,
        "skipped_missing_bars": skipped_missing_bars,
        "appended_sample": appended[:10],
    }
