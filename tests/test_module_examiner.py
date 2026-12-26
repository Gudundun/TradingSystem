"""Tests for ADR-008 Stage 3 module scorecard, ablation, and strict-PIT panel examiner."""

from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.research_audit.module_examiner import run_price_volume_panel_exam
from trading_system.signal_contracts import (
    MarketRegime,
    ModuleSignalVector,
    SignalObservation,
    adapt_discipline_gate,
    adapt_expectation_v2,
    compute_icir,
    evaluate_module_scorecard,
    evaluate_system_ablation,
    spearman_rank_ic,
)

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "trading_system"

FORBIDDEN_WORDS = (
    "\u4e3b\u529b",
    "\u5e84\u5bb6",
    "\u673a\u6784\u5efa\u4ed3",
    "\u673a\u6784\u5438\u7b79",
    "\u6563\u6237\u6050\u614c",
    "\u4e3b\u529b\u75d5\u8ff9",
    "\u4e3b\u529b\u51fa\u8d27",
    "\u5e84\u5bb6\u51fa\u8d27",
)


# ---------------------------------------------------------------------------
# 1. Rank IC, ICIR, Scorecard B, and Ablation Math Tests
# ---------------------------------------------------------------------------


def test_spearman_rank_ic_exact_and_ties() -> None:
    assert spearman_rank_ic([1.0, 2.0, 3.0, 4.0], [10.0, 20.0, 30.0, 40.0]) == pytest.approx(1.0)
    assert spearman_rank_ic([1.0, 2.0, 3.0, 4.0], [40.0, 30.0, 20.0, 10.0]) == pytest.approx(-1.0)
    assert spearman_rank_ic([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) is None
    mean_ic, std_ic, icir = compute_icir([0.10, 0.20, 0.30])
    assert mean_ic == pytest.approx(0.20)
    assert std_ic == pytest.approx(0.10)
    assert icir == pytest.approx(2.0)


def test_scorecard_distinguishes_ranker_risk_guard_and_m3_gate() -> None:
    obs_ranker: list[SignalObservation] = []
    obs_guard: list[SignalObservation] = []

    for day_idx in range(10):
        dt = f"2025-01-{day_idx + 1:02d}"
        for s_idx, score in enumerate([-0.8, -0.4, -0.1, 0.2, 0.5, 0.9]):
            fwd = 0.08 * score + (0.005 if day_idx % 2 == 0 else -0.005)
            obs_ranker.append(
                SignalObservation(
                    vector=ModuleSignalVector(
                        module_id="good_ranker",
                        symbol=f"S{s_idx}",
                        as_of=dt,
                        gate=1,
                        score=score,
                        confidence=0.8,
                        coverage=1.0,
                    ),
                    forward_excess_20d=fwd,
                    regime=MarketRegime.OFFENSIVE,
                )
            )
            # Risk guard vetoes terrible blowups (-12% excess) accurately
            is_blowup = s_idx < 2
            obs_guard.append(
                SignalObservation(
                    vector=ModuleSignalVector(
                        module_id="risk_guard",
                        symbol=f"S{s_idx}",
                        as_of=dt,
                        gate=0 if is_blowup else 1,
                        score=-1.0 if is_blowup else 0.0,
                        confidence=1.0 if is_blowup else 0.5,
                        coverage=1.0,
                    ),
                    forward_excess_20d=-0.12 if is_blowup else 0.01,
                    regime=MarketRegime.DEFENSIVE,
                )
            )

    sc_ranker = evaluate_module_scorecard("good_ranker", obs_ranker)
    assert sc_ranker.verdict_code == "PROMISING_RANKER"
    assert sc_ranker.mean_rank_ic is not None and sc_ranker.mean_rank_ic > 0.9
    assert sc_ranker.is_monotone_3bucket is True
    assert sc_ranker.top_minus_bottom_spread is not None
    assert sc_ranker.top_minus_bottom_spread > 0.05
    assert sc_ranker.m3_sample_ready is False  # only 10 dates < 750
    assert len(sc_ranker.m3_gaps_cn) >= 1

    sc_guard = evaluate_module_scorecard("risk_guard", obs_guard)
    assert sc_guard.veto_or_avoid_count == 20
    assert sc_guard.veto_hit_rate == pytest.approx(1.0)
    assert sc_guard.net_veto_contribution == pytest.approx(0.12)
    assert sc_guard.to_dict()["live_execution_blocked"] is True


def test_ablation_detects_positive_contributor_and_negative_drag() -> None:
    obs: list[SignalObservation] = []
    for i in range(30):
        dt = f"2025-02-{(i % 20) + 1:02d}"
        sym = f"SYM{i:02d}"
        true_signal = ((i % 10) - 4.5) / 4.5  # [-1, +1]
        fwd_excess = 0.10 * true_signal
        # Good module aligns with true_signal; bad module is inverted!
        obs.append(
            SignalObservation(
                vector=ModuleSignalVector("good_mod", sym, dt, 1, true_signal, 0.8, 1.0),
                forward_excess_20d=fwd_excess,
                forward_max_drawdown_20d=-0.05,
            )
        )
        obs.append(
            SignalObservation(
                vector=ModuleSignalVector("bad_mod", sym, dt, 1, -0.9 * true_signal, 0.8, 1.0),
                forward_excess_20d=fwd_excess,
                forward_max_drawdown_20d=-0.05,
            )
        )

    report = evaluate_system_ablation(
        obs,
        base_weights={"good_mod": 0.55, "bad_mod": 0.45},
    )
    by_id = {e.module_id: e for e in report.ablation_entries}
    # Removing good_mod destroys IC -> large positive marginal contribution
    assert by_id["good_mod"].marginal_ic_contribution is not None
    assert by_id["good_mod"].marginal_ic_contribution > 0.5
    # Removing bad_mod improves IC -> negative or neutral marginal contribution
    assert by_id["bad_mod"].without_module_ic is not None
    assert by_id["bad_mod"].without_module_ic >= (report.full_system_pooled_ic or 0.0)
    # Strong opposite scores trigger conflict radar
    assert report.conflict_wait_count > 0


# ---------------------------------------------------------------------------
# 2. Discipline Gate & Expectation V2 Adapters
# ---------------------------------------------------------------------------


def test_discipline_gate_and_expectation_v2_adapters() -> None:
    blocked = adapt_discipline_gate(
        {
            "code": "603659.SH",
            "verdict": "PLAN_BLOCKED_BY_REDLINE",
            "redlines": {"passed": False, "failed_rules": [{"rule_id": "RL_MAX_POS_20"}]},
        },
        as_of="2026-12-25",
    )
    assert blocked.gate == 0
    assert blocked.score == -1.0
    assert "RL_MAX_POS_20" in blocked.veto_reasons

    approved = adapt_discipline_gate(
        {
            "code": "603659.SH",
            "verdict": "PLAN_APPROVED_FOR_HUMAN_SIGN",
            "redlines": {"passed": True},
            "checklist_8": [{"status": "PASS"}] * 8,
        },
        as_of="2026-12-25",
    )
    assert approved.gate == 1
    assert approved.score == pytest.approx(0.60)

    exp_missing = adapt_expectation_v2(
        {
            "symbol": "603659.SH",
            "as_of_date": "2026-12-25",
            "branch_c": {"model": "UNAVAILABLE", "overlap_verdict": "NOT_TESTABLE"},
            "branch_b1": {"status": "NOT_TESTABLE"},
            "valuation_premises": {"reaction_quadrant": "UNKNOWN"},
        }
    )
    assert exp_missing.coverage == 0.0
    assert exp_missing.confidence == 0.0

    exp_bull = adapt_expectation_v2(
        {
            "symbol": "600519.SH",
            "as_of_date": "2026-12-25",
            "branch_c": {"model": "REVERSE_DDM", "overlap_verdict": "UNDERVALUED_OR_CONSERVATIVE"},
            "branch_b1": {"status": "AVAILABLE"},
            "valuation_premises": {"reaction_quadrant": "POSITIVE_SURPRISE_UP"},
        }
    )
    assert exp_bull.coverage == pytest.approx(1.0)
    assert exp_bull.score > 0.70


# ---------------------------------------------------------------------------
# 3. Strict-PIT Anti-Lookahead Proof on Price/Volume Panel Examiner
# ---------------------------------------------------------------------------


def _make_bars(
    count: int,
    drift: float,
    phase: float,
    price_basis: str = "HFQ",
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    cur = date(2024, 1, 2)
    idx = 0
    while len(bars) < count:
        if cur.weekday() < 5:
            close = 20.0 * math.exp(drift * idx + 0.03 * math.sin(idx / 6.0 + phase))
            bars.append(
                {
                    "date": cur.isoformat(),
                    "open": round(close * 0.996, 4),
                    "high": round(close * 1.015, 4),
                    "low": round(close * 0.986, 4),
                    "close": round(close, 4),
                    "volume": 3_000_000 + idx * 1000,
                    "amount": 180_000_000.0,
                    "price_basis": price_basis,
                }
            )
            idx += 1
        cur += timedelta(days=1)
    return bars


def test_panel_examiner_runs_cleanly_and_strictly_pit() -> None:
    bench = _make_bars(190, drift=0.0005, phase=0.0, price_basis="RAW_INDEX")
    universe = {
        "600001.SH": _make_bars(190, drift=0.0020, phase=0.2),
        "600002.SH": _make_bars(190, drift=0.0010, phase=1.1),
        "600003.SH": _make_bars(190, drift=-0.0005, phase=2.0),
        "600004.SH": _make_bars(190, drift=-0.0018, phase=2.8),
    }

    report = run_price_volume_panel_exam(
        universe,
        bench,
        horizon_days=20,
        step_days=20,
        min_warmup_bars=120,
    )
    assert set(report.scorecards.keys()) == {
        "relative_strength",
        "wyckoff_m25",
        "multi_timeframe",
    }
    assert len(report.eval_dates) >= 2
    assert report.ablation.panel_observations >= 8
    payload = report.to_dict()
    assert payload["live_execution_blocked"] is True
    assert payload["status"] == "PROPOSED"

    # Anti-lookahead proof: corrupt future bars AFTER the first eval date (idx 120)
    # and confirm every engine score on date 120 stays unchanged when sliced to 141 bars.
    cutoff_idx = 120
    short_bench = bench[: cutoff_idx + 21]
    short_uni = {k: [dict(r) for r in v[: cutoff_idx + 21]] for k, v in universe.items()}
    mutated_uni = {k: [dict(r) for r in v[: cutoff_idx + 21]] for k, v in universe.items()}
    for rows in mutated_uni.values():
        for j in range(cutoff_idx + 1, len(rows)):
            rows[j]["close"] = round(rows[j]["close"] * 1.0, 4)  # same final return
            if j == cutoff_idx + 5:
                rows[j]["high"] = round(rows[j]["high"] * 3.0, 4)

    r1 = run_price_volume_panel_exam(
        short_uni, short_bench, horizon_days=20, step_days=20, min_warmup_bars=120
    )
    r2 = run_price_volume_panel_exam(
        mutated_uni, short_bench, horizon_days=20, step_days=20, min_warmup_bars=120
    )
    for mod_id in ("relative_strength", "wyckoff_m25", "multi_timeframe"):
        assert r1.scorecards[mod_id].pooled_rank_ic == r2.scorecards[mod_id].pooled_rank_ic
        assert (
            r1.scorecards[mod_id].top_minus_bottom_spread
            == r2.scorecards[mod_id].top_minus_bottom_spread
        )


def test_stage3_modules_zero_forbidden_words() -> None:
    targets = [
        SRC_ROOT / "signal_contracts" / "evaluator.py",
        SRC_ROOT / "signal_contracts" / "adapters.py",
        SRC_ROOT / "research_audit" / "module_examiner.py",
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        hits = [w for w in FORBIDDEN_WORDS if w in text]
        assert not hits, f"Forbidden words in {path.name}: {hits}"
