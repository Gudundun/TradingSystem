"""ADR-008 Stage 3 strict-PIT historical panel examiner for price/volume engines.

Evaluates the 3 pure-price/volume core modules (``relative_strength``,
``wyckoff_m25``, ``multi_timeframe``) strictly causally: at every evaluation
cutoff date ``t``, each engine receives ONLY bars with ``date <= t`` (physical
prefix slice, zero lookahead) and is scored against realized HFQ forward
excess returns over ``[t, t + H]``.

Read-only diagnostic instrument: never mutates any module parameters or rules,
never calls LLMs (0 tokens), and enforces all permanent governance flags.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from trading_system.research_audit import multi_timeframe as mtf
from trading_system.signal_contracts import (
    GOVERNANCE_FLAGS,
    MarketRegime,
    ModuleScorecard,
    ModuleSignalVector,
    SignalObservation,
    SystemAblationReport,
    adapt_multi_timeframe,
    evaluate_module_scorecard,
    evaluate_system_ablation,
)
from trading_system.supply_demand import relative_strength as rs
from trading_system.supply_demand import wyckoff_m25 as wm25
from trading_system.supply_demand.wyckoff_base import WyckoffBar

PANEL_EXAM_SCHEMA = "ts.research_audit.price_volume_panel_exam@1.0"


@dataclass(frozen=True)
class PriceVolumePanelExamReport:
    """Complete read-only historical exam across pure price/volume engines."""

    symbols_tested: tuple[str, ...]
    eval_dates: tuple[str, ...]
    horizon_days: int
    step_days: int
    scorecards: dict[str, ModuleScorecard]
    ablation: SystemAblationReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PANEL_EXAM_SCHEMA,
            **GOVERNANCE_FLAGS,
            "symbols_tested": list(self.symbols_tested),
            "eval_dates_count": len(self.eval_dates),
            "eval_date_start": self.eval_dates[0] if self.eval_dates else None,
            "eval_date_end": self.eval_dates[-1] if self.eval_dates else None,
            "horizon_days": self.horizon_days,
            "step_days": self.step_days,
            "scorecards": {k: v.to_dict() for k, v in self.scorecards.items()},
            "ablation": self.ablation.to_dict(),
        }


def _classify_benchmark_regime(bench_closes: Sequence[float], idx: int) -> MarketRegime:
    """Strictly causal market regime tag using benchmark close vs MA20/MA60."""

    if idx < 59:
        return MarketRegime.UNKNOWN
    cur = bench_closes[idx]
    ma20 = sum(bench_closes[idx - 19 : idx + 1]) / 20.0
    ma60 = sum(bench_closes[idx - 59 : idx + 1]) / 60.0
    if cur > ma20 > ma60:
        return MarketRegime.OFFENSIVE
    if cur < ma20 < ma60:
        return MarketRegime.DEFENSIVE
    return MarketRegime.CONSOLIDATION


def _forward_max_drawdown(closes: Sequence[float], start_idx: int, end_idx: int) -> float | None:
    if start_idx < 0 or end_idx >= len(closes) or end_idx <= start_idx:
        return None
    peak = closes[start_idx]
    if peak <= 0:
        return None
    worst_dd = 0.0
    for k in range(start_idx + 1, end_idx + 1):
        c = closes[k]
        if c > peak:
            peak = c
        elif peak > 0:
            dd = (c / peak) - 1.0
            if dd < worst_dd:
                worst_dd = dd
    return round(worst_dd, 6)


def _to_wyckoff_bars(bars: Sequence[Mapping[str, Any]]) -> list[WyckoffBar]:
    out: list[WyckoffBar] = []
    for row in bars:
        dt = date.fromisoformat(str(row["date"])[:10])
        out.append(
            WyckoffBar(
                trade_date=dt,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row.get("volume") or 0.0),
                amount=float(row.get("amount") or 0.0),
                price_basis=str(row.get("price_basis") or "HFQ"),
            )
        )
    return out


def run_price_volume_panel_exam(
    hfq_bars_by_symbol: Mapping[str, Sequence[Mapping[str, Any]]],
    benchmark_bars: Sequence[Mapping[str, Any]],
    *,
    horizon_days: int = 20,
    step_days: int = 20,
    min_warmup_bars: int = 120,
    max_lookback_bars: int = 260,
    base_weights: Mapping[str, float] | None = None,
) -> PriceVolumePanelExamReport:
    """Execute a strict-PIT causal rolling exam across 3 pure price/volume engines.

    Strict anti-lookahead guarantee:
    - At every evaluation date ``t``, each engine receives ONLY the sliced
      prefix ``bars[:t_idx + 1]`` (capped to ``max_lookback_bars``).
    - Forward outcomes use strictly future bars ``t_idx + horizon_days`` and
      are never passed into any engine.
    """

    bench_sorted = sorted(benchmark_bars, key=lambda r: str(r["date"])[:10])
    bench_dates = [str(r["date"])[:10] for r in bench_sorted]
    bench_closes = [float(r["close"]) for r in bench_sorted]
    bench_idx_map = {dt: i for i, dt in enumerate(bench_dates)}

    # Build normalized benchmark bar dicts with RAW_INDEX basis for RS
    bench_rs_all: list[dict[str, Any]] = [
        {
            "date": str(r["date"])[:10],
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": float(r.get("volume") or 0.0),
            "amount": float(r.get("amount") or 0.0),
            "price_basis": str(r.get("price_basis") or "RAW_INDEX"),
        }
        for r in bench_sorted
    ]

    # Pick common stepped evaluation dates from benchmark calendar
    if len(bench_dates) <= min_warmup_bars + horizon_days:
        empty_ablation = evaluate_system_ablation([], horizon_days=horizon_days)
        return PriceVolumePanelExamReport(
            symbols_tested=tuple(sorted(hfq_bars_by_symbol.keys())),
            eval_dates=(),
            horizon_days=horizon_days,
            step_days=step_days,
            scorecards={},
            ablation=empty_ablation,
        )

    eval_bench_indices = list(
        range(min_warmup_bars, len(bench_dates) - horizon_days, max(1, step_days))
    )
    eval_date_set = {bench_dates[i] for i in eval_bench_indices}
    eval_dates_used: set[str] = set()

    observations: list[SignalObservation] = []
    symbols_sorted = tuple(sorted(hfq_bars_by_symbol.keys()))

    for sym in symbols_sorted:
        raw_bars = sorted(hfq_bars_by_symbol[sym], key=lambda r: str(r["date"])[:10])
        if len(raw_bars) <= min_warmup_bars + horizon_days:
            continue
        sym_dates = [str(r["date"])[:10] for r in raw_bars]
        sym_closes = [float(r["close"]) for r in raw_bars]
        sym_rs_all: list[dict[str, Any]] = [
            {
                "date": str(r["date"])[:10],
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r.get("volume") or 0.0),
                "amount": float(r.get("amount") or 0.0),
                "price_basis": str(r.get("price_basis") or "HFQ"),
            }
            for r in raw_bars
        ]
        wyckoff_all = _to_wyckoff_bars(sym_rs_all)
        mtf_norm_all = mtf.normalize_daily_bars(sym_rs_all)

        for idx, dt_str in enumerate(sym_dates):
            if dt_str not in eval_date_set:
                continue
            if idx < min_warmup_bars or idx + horizon_days >= len(sym_dates):
                continue
            b_idx = bench_idx_map.get(dt_str)
            if b_idx is None or b_idx + horizon_days >= len(bench_closes):
                continue

            cur_close = sym_closes[idx]
            fut_close = sym_closes[idx + horizon_days]
            b_cur = bench_closes[b_idx]
            b_fut = bench_closes[b_idx + horizon_days]
            if cur_close <= 0 or b_cur <= 0:
                continue

            fwd_ret = (fut_close / cur_close) - 1.0
            bench_ret = (b_fut / b_cur) - 1.0
            fwd_excess = fwd_ret - bench_ret
            fwd_dd = _forward_max_drawdown(sym_closes, idx, idx + horizon_days)
            regime = _classify_benchmark_regime(bench_closes, b_idx)
            eval_dates_used.add(dt_str)

            # Strictly causal prefix slices (physical impossibility of future leak)
            s_start = max(0, idx + 1 - max_lookback_bars)
            b_start = max(0, b_idx + 1 - max_lookback_bars)
            prefix_rs = sym_rs_all[s_start : idx + 1]
            prefix_bench = bench_rs_all[b_start : b_idx + 1]
            prefix_wyckoff = wyckoff_all[s_start : idx + 1]
            prefix_mtf = mtf_norm_all[s_start : idx + 1]

            # 1) Relative Strength
            rs_out = rs.analyze_relative_strength(
                prefix_rs,
                prefix_bench,
                as_of=dt_str,
                symbol=sym,
                name=sym,
                price_basis="HFQ",
            )
            v_rs = ModuleSignalVector.from_dict(rs_out["signal_vector"])

            # 2) Wyckoff M2.5
            w_out = wm25.analyze_m25(
                prefix_wyckoff,
                symbol=sym,
                name=sym,
                as_of=date.fromisoformat(dt_str),
            )
            v_w = ModuleSignalVector.from_dict(w_out["signal_vector"])

            # 3) Multi-Timeframe (weekly trend perspective)
            mtf_out = mtf.evaluate_timeframe_stance(
                prefix_mtf,
                profile="TREND_WEEKLY",
                as_of=dt_str,
            )
            v_mtf = adapt_multi_timeframe(mtf_out, symbol=sym, regime=regime)

            for vec in (v_rs, v_w, v_mtf):
                observations.append(
                    SignalObservation(
                        vector=vec,
                        forward_return_20d=round(fwd_ret, 6) if horizon_days == 20 else None,
                        forward_excess_20d=round(fwd_excess, 6) if horizon_days == 20 else None,
                        forward_return_60d=round(fwd_ret, 6) if horizon_days == 60 else None,
                        forward_excess_60d=round(fwd_excess, 6) if horizon_days == 60 else None,
                        forward_max_drawdown_20d=fwd_dd,
                        benchmark_return_20d=round(bench_ret, 6),
                        regime=regime,
                    )
                )

    module_ids = ("relative_strength", "wyckoff_m25", "multi_timeframe")
    scorecards = {
        mod_id: evaluate_module_scorecard(
            mod_id,
            observations,
            horizon_days=horizon_days,
        )
        for mod_id in module_ids
    }
    ablation = evaluate_system_ablation(
        observations,
        base_weights=base_weights
        or {
            "relative_strength": 0.40,
            "wyckoff_m25": 0.35,
            "multi_timeframe": 0.25,
        },
        horizon_days=horizon_days,
    )
    return PriceVolumePanelExamReport(
        symbols_tested=symbols_sorted,
        eval_dates=tuple(sorted(eval_dates_used)),
        horizon_days=horizon_days,
        step_days=step_days,
        scorecards=scorecards,
        ablation=ablation,
    )
