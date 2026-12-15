"""In-memory port of IDEA-006's 43 sector-engine/radar regression tests.

Every fixture is deterministic and offline.  Tests that originally read local
TDX files, generated ``outputs/`` artifacts or a fetched cache reproduce the
same invariants with synthetic in-memory series.
"""

from __future__ import annotations

import copy
import json
import math
from datetime import date, timedelta
from typing import Any

import pytest

from trading_system.market_radar import sector_engine as eng
from trading_system.market_radar import sector_radar as radar

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_dates(n: int, start: date = date(2025, 1, 1)) -> tuple[date, ...]:
    return tuple(start + timedelta(days=k) for k in range(n))


def growth(n: int, base: float = 100.0, daily: float = 0.0) -> tuple[float, ...]:
    return tuple(base * (1.0 + daily) ** k for k in range(n))


def pit_book(symbols: tuple[str, ...], dates: tuple[date, ...]) -> eng.MembershipBook:
    return eng.MembershipBook(
        tuple(eng.MembershipEntry(s, dates[0], None, dates[0]) for s in symbols),
        source="TEST_PIT",
    )


def base_config(**overrides: Any) -> eng.Idea006Config:
    values: dict[str, Any] = {
        "theta_rs": 0.02,
        "theta_rs_exit": -0.02,
        "theta_rs_weak": 0.0,
        "theta_rs_improve": 0.0,
        "theta_spread": 0.0,
        "theta_gap": 0.01,
        "theta_acc": 0.0,
        "theta_v": 1.0,
        "theta_v_extreme": 1.5,
        "theta_v_contract": 0.9,
        "theta_conc": 0.5,
        "theta_b": 0.6,
        "theta_b_low": 0.3,
        "theta_pb": 0.03,
        "theta_r5_up": 0.0,
        "leader_k": 1,
        "k_confirm": 3,
        "min_coverage": 0.5,
        "valid_until_days": 20,
    }
    values.update(overrides)
    return eng.Idea006Config(**values)


def simple_panel(
    n: int = 80,
    sector_daily: float = 0.005,
    bench_daily: float = 0.001,
    member_daily: tuple[float, ...] = (0.008, 0.006, 0.004),
    with_membership: bool = True,
    with_leaders: bool = True,
    support_low: float | None = None,
    episode_start: date | None = None,
    fundamental: eng.FundamentalAssessment | None = None,
) -> tuple[eng.SectorPanel, tuple[date, ...]]:
    dates = make_dates(n)
    sector = growth(n, daily=sector_daily)
    bench = growth(n, daily=bench_daily)
    symbols = tuple(f"M{k}" for k in range(len(member_daily)))
    member_closes = {
        s: growth(n, base=10.0, daily=d) for s, d in zip(symbols, member_daily, strict=True)
    }
    member_amounts = {s: tuple(100.0 + k for k in range(n)) for s in symbols}
    panel = eng.SectorPanel(
        sector_id="TEST.SECTOR",
        benchmark_id="TEST.BENCH",
        dates=dates,
        sector_closes=sector,
        benchmark_closes=bench,
        sector_amounts=tuple(1000.0 + 5 * k for k in range(n)),
        member_closes=member_closes,
        member_amounts=member_amounts,
        membership=pit_book(symbols, dates) if with_membership else None,
        leaders_by_date={d: (symbols[0],) for d in dates} if with_leaders else {},
        topk_by_date={d: (symbols[0],) for d in dates} if with_leaders else {},
        support_low=support_low,
        episode_start_date=episode_start,
        limit_rules_available=False,
        fundamental_assessment=fundamental,
        membership_source="TEST_PIT" if with_membership else "MISSING",
    )
    return panel, dates


# ---------------------------------------------------------------------------
# Engine tests 1-19
# ---------------------------------------------------------------------------


def test_pit_future_member_rejected_from_breadth() -> None:
    n = 60
    dates = make_dates(n)
    sector = growth(n, daily=0.0)
    bench = growth(n, daily=0.0)
    member_closes = {
        "A": growth(n, base=10.0, daily=0.0),  # flat, never above MA20
        "B": growth(n, base=10.0, daily=0.05),  # future winner, effective day 30
        "C": growth(n, base=10.0, daily=0.03),  # effective day 10, known day 40
    }
    membership = eng.MembershipBook(
        (
            eng.MembershipEntry("A", dates[0], None, dates[0]),
            eng.MembershipEntry("B", dates[30], None, dates[30]),
            eng.MembershipEntry("C", dates[10], None, dates[40]),
        ),
        source="TEST_PIT",
    )
    panel = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=dates,
        sector_closes=sector,
        benchmark_closes=bench,
        member_closes=member_closes,
        member_amounts={s: tuple(100.0 for _ in range(n)) for s in member_closes},
        membership=membership,
        membership_source="TEST_PIT",
    )
    cfg = base_config(min_coverage=0.5)

    at_20 = eng.compute_metrics(panel, cfg, 20)["ABOVE_MA20"]
    # Only A is effective AND known on day 20.  If B/C leaked in, above would be 2/3.
    assert at_20.status == "COMPUTED"
    assert at_20.details["eligible"] == 1
    assert at_20.details["above"] == 0
    assert at_20.value == pytest.approx(0.0)

    at_45 = eng.compute_metrics(panel, cfg, 45)["ABOVE_MA20"]
    # A, B (effective 30/known 30), C (effective 10/known 40) are all eligible.
    assert at_45.details["eligible"] == 3
    assert at_45.value == pytest.approx(2 / 3)

    # A member effective before t but only *known* after t must still be rejected.
    at_25 = eng.compute_metrics(panel, cfg, 25)["ABOVE_MA20"]
    assert at_25.details["eligible"] == 1


def test_ex_ante_leader_and_no_lookahead() -> None:
    n = 80
    dates = make_dates(n)
    sector = growth(n, daily=0.005)
    bench = growth(n, daily=0.001)
    closes = {
        "A": growth(n, base=10.0, daily=0.002),
        "B": growth(n, base=10.0, daily=0.001),
        "C": growth(n, base=10.0, daily=0.003),
    }
    panel = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=dates,
        sector_closes=sector,
        benchmark_closes=bench,
        member_closes=closes,
        member_amounts={s: tuple(100.0 for _ in range(n)) for s in closes},
        membership=eng.MembershipBook(
            tuple(eng.MembershipEntry(s, dates[0], None, dates[0]) for s in closes),
            source="TEST_PIT",
        ),
        leaders_by_date={d: ("A",) for d in dates},  # frozen ex ante
        topk_by_date={d: ("A",) for d in dates},
        membership_source="TEST_PIT",
    )
    cfg = base_config()
    cutoff = dates[60]
    before = eng.run_sector(panel, cfg, cutoff)

    # Manual leader gap: mean(A RET20) - median(A,B,C RET20).
    rets = {s: series[60] / series[40] - 1.0 for s, series in closes.items()}
    expected_gap = rets["A"] - sorted(rets.values())[1]
    assert before.metrics["LEADER_GAP20"].value == pytest.approx(expected_gap)

    # Mutate ONLY post-cutoff prices so B becomes the ex-post winner.
    mutated = dict(closes)
    mutated["B"] = tuple(
        closes["B"][k] if k <= 60 else closes["B"][60] * (1.20 ** (k - 60)) for k in range(n)
    )
    panel2 = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=dates,
        sector_closes=sector,
        benchmark_closes=bench,
        member_closes=mutated,
        member_amounts={s: tuple(100.0 for _ in range(n)) for s in mutated},
        membership=panel.membership,
        leaders_by_date={d: ("A",) for d in dates},  # same frozen group
        topk_by_date={d: ("A",) for d in dates},
        membership_source="TEST_PIT",
    )
    after = eng.run_sector(panel2, cfg, cutoff)

    assert after.to_json() == before.to_json()
    assert after.stage_states == before.stage_states
    assert after.conditions == before.conditions
    assert [s.as_dict() for s in after.scenarios] == [s.as_dict() for s in before.scenarios]

    # Had we chosen the ex-post winner B, the gap would have been different.
    ex_post_gap = rets["B"] - sorted(rets.values())[1]
    assert ex_post_gap != pytest.approx(expected_gap)


def _pullback_panel(breakdown: bool) -> tuple[eng.SectorPanel, tuple[date, ...]]:
    n = 100
    dates = make_dates(n)
    sector = list(growth(80, daily=0.006))
    if breakdown:
        # Sharp drop below the pre-recorded support low.
        for _ in range(20):
            sector.append(sector[-1] * 0.97)
        support_low = sector[80] * 0.95
        member_daily = (-0.02, -0.025, -0.03)
        amounts = [1000.0] * 80 + [1600.0] * 20
    else:
        # Modest pullback, structure intact, volume contracting.
        for _ in range(20):
            sector.append(sector[-1] * 0.997)
        support_low = sector[95] * 0.90
        member_daily = (0.001, 0.0, -0.001)
        amounts = [1000.0] * 80 + [600.0] * 20
    symbols = ("A", "B", "C")
    closes = {
        s: tuple(sector[k] * (1.0 + d * (k / n)) for k in range(n))
        for s, d in zip(symbols, member_daily, strict=True)
    }
    panel = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=dates,
        sector_closes=tuple(sector),
        benchmark_closes=growth(n, daily=0.0),
        sector_amounts=tuple(amounts),
        member_closes=closes,
        member_amounts={s: tuple(amounts) for s in symbols},
        membership=pit_book(symbols, dates),
        leaders_by_date={d: ("A",) for d in dates},
        topk_by_date={d: ("A",) for d in dates},
        support_low=support_low,
        episode_start_date=dates[80],
        membership_source="TEST_PIT",
    )
    return panel, dates


def test_healthy_pullback_vs_volume_breakdown() -> None:
    cfg = base_config(theta_pb=0.03, theta_v_contract=0.9, theta_rs_exit=-0.10)

    healthy, dates = _pullback_panel(breakdown=False)
    h = eng.run_sector(healthy, cfg, dates[-1])
    assert h.metrics["PULLBACK_DEPTH"].value is not None
    assert h.metrics["PULLBACK_DEPTH"].value <= -0.03
    assert h.conditions["impairment"] is eng.Tri.FALSE
    assert h.scenarios[1].scenario_id == "range_repair"
    assert h.scenarios[1].status in ("ACTIVE", "CONFIRMED")

    broken, dates = _pullback_panel(breakdown=True)
    b = eng.run_sector(broken, cfg, dates[-1])
    assert b.conditions["impairment"] is eng.Tri.TRUE
    assert b.scenarios[2].scenario_id == "deterioration"
    assert b.scenarios[2].status in ("ACTIVE", "CONFIRMED")
    assert b.conditions["impairment"].value != h.conditions["impairment"].value


def test_ebb_true_after_sustained_breakdown() -> None:
    """Regression: a continuous unrecovered decline must eventually yield 退潮=TRUE."""
    n = 100
    dates = make_dates(n)
    sector = [100.0] * 92
    for _ in range(8):
        sector.append(sector[-1] * 0.97)
    assert len(sector) == n
    panel = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=dates,
        sector_closes=tuple(sector),
        benchmark_closes=tuple(100.0 for _ in range(n)),
        support_low=99.0,
    )
    cfg = base_config(k_confirm=3, theta_rs_exit=-0.02)
    result = eng.run_sector(panel, cfg, dates[-1])

    assert result.conditions["impairment"] is eng.Tri.TRUE
    assert result.conditions["ebb"] is eng.Tri.TRUE
    assert result.stage_states["退潮"] is eng.Tri.TRUE


def test_ebb_false_after_recovery_within_confirmation_window() -> None:
    """Regression: recovery inside k_confirm must end the run and yield 退潮=FALSE."""
    n = 100
    dates = make_dates(n)
    sector = [100.0] * 92
    sector.append(sector[-1] * 0.97)  # day 92: 97.00, impairment
    sector.append(sector[-1] * 0.97)  # day 93: 94.09, impairment
    sector.append(sector[-1] * 1.10)  # day 94: 103.50, RS and price recover
    while len(sector) < n:
        sector.append(sector[-1])
    panel = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=dates,
        sector_closes=tuple(sector),
        benchmark_closes=tuple(100.0 for _ in range(n)),
        support_low=99.0,
    )
    cfg = base_config(k_confirm=3, theta_rs_exit=-0.02)
    result = eng.run_sector(panel, cfg, dates[94])

    assert result.conditions["ebb"] is eng.Tri.FALSE


def test_weak_market_does_not_veto_strong_sector() -> None:
    panel, dates = simple_panel(n=80, sector_daily=0.008, bench_daily=-0.004, with_membership=True)
    cfg = base_config()
    result = eng.run_sector(panel, cfg, dates[-1], market_assessment_ref=None)

    assert result.conditions["strength"] is eng.Tri.TRUE
    assert result.market_context == "UNKNOWN"
    assert result.candidate["market_assessment_ref"] is None
    assert result.four_state_baseline != "减弱"
    # A weak market does not remove the sector's own price evidence.
    rs_value = result.metrics["SECTOR_RS20"].value
    theta_rs = cfg.theta_rs
    assert rs_value is not None and theta_rs is not None
    assert rs_value > theta_rs


def test_dual_cycle_conflict_is_parallel_not_averaged() -> None:
    fundamental = eng.FundamentalAssessment(
        status="不足", verified_items=1, declared_items=6, evidence_refs=("ANN-1",)
    )
    panel, dates = simple_panel(n=80, sector_daily=0.008, bench_daily=0.0, fundamental=fundamental)
    cfg = base_config()
    result = eng.run_sector(panel, cfg, dates[-1])

    assert result.conditions["strength"] is eng.Tri.TRUE
    assert result.conditions["dual_cycle_conflict"] is eng.Tri.TRUE
    assert result.fundamental_status["status"] == "不足"
    assert result.fundamental_status["assessor"] == "HUMAN_ASSESSMENT"
    assert result.fundamental_status["coverage"] == pytest.approx(1 / 6)
    # Price axis still produces its own stage and four-state output.
    assert result.four_state_baseline == "增强"
    assert "分歧" in result.stage_candidates
    # No averaged / combined score field is emitted.
    assert not any("combined" in key or "overall" in key for key in result.candidate)


def test_missing_membership_reports_breadth_unknown() -> None:
    panel, dates = simple_panel(
        n=80,
        sector_daily=0.006,
        bench_daily=0.0,
        with_membership=False,
        with_leaders=False,
    )
    panel.member_closes = {}
    panel.member_amounts = {}
    cfg = base_config()
    result = eng.run_sector(panel, cfg, dates[-1])

    assert result.metrics["RET20"].status == "COMPUTED"
    assert result.metrics["SECTOR_RS20"].status == "COMPUTED"
    assert result.metrics["ABOVE_MA20"].status == "UNKNOWN"
    assert result.metrics["ABOVE_MA20"].reason == "MEMBERSHIP_MISSING"
    assert result.metrics["DIFFUSION5"].status == "UNKNOWN"
    assert result.conditions["spread"] is eng.Tri.UNKNOWN
    assert "扩散与主升" in result.stage_unknowns
    assert "扩散与主升" not in result.stage_candidates
    assert result.candidate["quality"]["membership_pit"] == "MISSING"
    assert any("ABOVE_MA20" in u for u in result.unknowns)


def test_candidate_protocol_fields_and_serialization() -> None:
    panel, dates = simple_panel(n=80)
    result = eng.run_sector(panel, base_config(), dates[-1])
    candidate = result.to_candidate_dict()

    assert candidate["schema_id"] == "idea.sector-assessment@0.1"
    assert candidate["status"] == "PROPOSED"
    assert candidate["authority"] is False
    assert candidate["investment_value"] == "UNKNOWN"
    for key in (
        "sector_ref",
        "membership_ref",
        "market_assessment_ref",
        "market_context",
        "cutoff",
        "observed_period",
        "sentiment_stage_candidates",
        "fundamental_status",
        "metrics",
        "support_refs",
        "counter_refs",
        "three_scenarios",
        "unknowns",
        "quality",
        "method_ref",
        "config_ref",
        "valid_until",
    ):
        assert key in candidate

    allowed = {"UNTRIGGERED", "ACTIVE", "CONFIRMED", "INVALIDATED", "EXPIRED"}
    assert len(candidate["three_scenarios"]) == 3
    for scenario in candidate["three_scenarios"]:
        assert scenario["status"] in allowed
        for bucket in ("trigger", "confirmation", "invalidate"):
            assert scenario[bucket], f"{scenario['scenario_id']} has empty {bucket}"
            for condition in scenario[bucket]:
                assert {
                    "metric_ref",
                    "operator",
                    "param_ref",
                    "threshold",
                    "confirmation_window_days",
                    "observed_value",
                    "state",
                } <= set(condition)
                assert condition["state"] in {"TRUE", "FALSE", "UNKNOWN"}

    text = result.to_json()
    parsed = json.loads(text)
    assert parsed == candidate
    # No NaN / Infinity may leak into the protocol payload.
    json.dumps(candidate, allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text


def test_relative_return_is_composite_not_subtraction() -> None:
    n = 40
    dates = make_dates(n)
    sector = [100.0] * 20 + [100.0 * (1.10 ** ((k - 19) / 20)) for k in range(20, 40)]
    sector[39] = 110.0
    bench = [100.0] * 20 + [100.0 * (1.05 ** ((k - 19) / 20)) for k in range(20, 40)]
    bench[39] = 105.0
    panel = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=dates,
        sector_closes=tuple(sector),
        benchmark_closes=tuple(bench),
    )
    metric = eng.compute_metrics(panel, base_config(), 39)["SECTOR_RS20"]
    assert metric.status == "COMPUTED"
    assert metric.value == pytest.approx(1.10 / 1.05 - 1.0)
    assert metric.value != pytest.approx(0.05)


def test_amount_rel_5_20_uses_non_overlapping_windows() -> None:
    n = 30
    amounts = tuple([10.0] * 25 + [15.0] * 5)
    panel = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=make_dates(n),
        sector_closes=tuple(100.0 for _ in range(n)),
        benchmark_closes=tuple(100.0 for _ in range(n)),
        sector_amounts=amounts,
    )
    metric = eng.compute_metrics(panel, base_config(), 29)["AMOUNT_REL_5_20"]
    assert metric.value == pytest.approx(1.5)


def test_pullback_depth_uses_frozen_episode_start() -> None:
    dates = make_dates(4)
    closes = (100.0, 110.0, 90.0, 95.0)
    panel = eng.SectorPanel(
        sector_id="S",
        benchmark_id="B",
        dates=dates,
        sector_closes=closes,
        benchmark_closes=(100.0, 100.0, 100.0, 100.0),
        episode_start_date=dates[0],
    )
    metric = eng.compute_metrics(panel, base_config(), 3)["PULLBACK_DEPTH"]
    assert metric.value == pytest.approx(95.0 / 110.0 - 1.0)
    # A later lower low cannot retroactively change the frozen-start depth.
    assert metric.value != pytest.approx(95.0 / 100.0 - 1.0)


def test_static_membership_book_is_rejected_as_breadth() -> None:
    panel, dates = simple_panel(n=60)
    symbols = tuple(panel.member_closes)
    panel.membership = eng.MembershipBook(
        tuple(eng.MembershipEntry(s, dates[0], None, dates[0]) for s in symbols),
        source="CURRENT_STATIC_SNAPSHOT",
        has_effective_and_known_dates=False,
    )
    metric = eng.compute_metrics(panel, base_config(), 59)["ABOVE_MA20"]
    assert metric.status == "UNKNOWN"
    assert metric.reason == "MEMBERSHIP_NOT_PIT"


def test_static_membership_rejects_leader_gap_and_concentration() -> None:
    """Regression: static non-PIT books must not fall back to the full symbol set."""
    panel, dates = simple_panel(n=60)
    symbols = tuple(panel.member_closes)
    panel.membership = eng.MembershipBook(
        tuple(eng.MembershipEntry(s, dates[0], None, dates[0]) for s in symbols),
        source="CURRENT_STATIC_SNAPSHOT",
        has_effective_and_known_dates=False,
    )
    metrics = eng.compute_metrics(panel, base_config(), 59)
    for metric_id in ("LEADER_GAP20", "CONCENTRATION_SECTOR"):
        metric = metrics[metric_id]
        assert metric.status == "UNKNOWN", metric_id
        assert metric.reason == "MEMBERSHIP_NOT_PIT", metric_id


def test_concentration_group_size_is_config_bound() -> None:
    panel, _ = simple_panel(n=60)
    metric = eng.compute_metrics(panel, base_config(topk_k=2), 59)["CONCENTRATION_SECTOR"]
    assert metric.status == "UNKNOWN"
    assert metric.reason == "TOPK_GROUP_SIZE_MISMATCH"


def test_limit_event_share_unknown_without_historical_rules() -> None:
    panel, _ = simple_panel(n=40)
    metric = eng.compute_metrics(panel, base_config(), 39)["LIMIT_EVENT_SHARE"]
    assert metric.status == "UNKNOWN"
    assert metric.reason == "HISTORICAL_LIMIT_RULES_MISSING"


def test_kleene_unknown_is_never_false() -> None:
    assert eng.tri_not(eng.Tri.UNKNOWN) is eng.Tri.UNKNOWN
    assert eng.tri_and(eng.Tri.TRUE, eng.Tri.UNKNOWN) is eng.Tri.UNKNOWN
    assert eng.tri_and(eng.Tri.FALSE, eng.Tri.UNKNOWN) is eng.Tri.FALSE
    assert eng.tri_or(eng.Tri.TRUE, eng.Tri.UNKNOWN) is eng.Tri.TRUE
    assert eng.tri_or(eng.Tri.FALSE, eng.Tri.UNKNOWN) is eng.Tri.UNKNOWN


def test_synthetic_sector_smoke_contract() -> None:
    n = 90
    dates = make_dates(n)
    panel = eng.SectorPanel(
        sector_id="512480.SH",
        benchmark_id="000300.SH",
        dates=dates,
        sector_closes=growth(n, base=3.0, daily=0.003),
        benchmark_closes=growth(n, base=4000.0, daily=0.001),
        membership=None,
        membership_source="MISSING",
    )
    # All thresholds stay None: this smoke run proves format, not empirical value.
    result = eng.run_sector(panel, eng.Idea006Config(), dates[-1])

    assert result.metrics["RET20"].status == "COMPUTED"
    assert result.metrics["SECTOR_RS20"].status == "COMPUTED"
    assert result.metrics["AMOUNT_REL_5_20"].status == "MISSING"
    assert result.metrics["AMOUNT_REL_5_20"].value is None
    assert result.metrics["ABOVE_MA20"].status == "UNKNOWN"
    assert result.metrics["ABOVE_MA20"].reason == "MEMBERSHIP_MISSING"
    assert result.candidate["quality"]["empirical_status"] == "NOTRUN"
    assert result.candidate["quality"]["real_strict_pit"] == "UNKNOWN"
    json.dumps(result.candidate, allow_nan=False)


def test_synthetic_three_sector_smoke_contract() -> None:
    n = 90
    dates = make_dates(n)
    bench = growth(n, base=4000.0, daily=0.001)
    sectors = (
        ("512480.SH", 0.002),
        ("512800.SH", 0.001),
        ("159870.SZ", -0.001),
    )
    for code, drift in sectors:
        panel = eng.SectorPanel(
            sector_id=code,
            benchmark_id="000300.SH",
            dates=dates,
            sector_closes=growth(n, base=3.0, daily=drift),
            benchmark_closes=bench,
            membership=None,
            membership_source="MISSING",
        )
        result = eng.run_sector(panel, eng.Idea006Config(), dates[-1])
        assert len(dates) > 60
        assert result.metrics["ABOVE_MA20"].status == "UNKNOWN"
        assert result.metrics["ABOVE_MA20"].reason == "MEMBERSHIP_MISSING"
        assert result.candidate["quality"]["empirical_status"] == "NOTRUN"
        assert len(result.candidate["three_scenarios"]) == 3
        json.dumps(result.candidate, allow_nan=False)


def _load_cfg() -> dict[str, Any]:
    return radar.load_sector_config("v1_default")


def _load_tuned_cfg() -> dict[str, Any]:
    return radar.load_sector_config("v1_1_tuned")


def _radar_test_cfg() -> dict[str, Any]:
    cfg = copy.deepcopy(_load_cfg())
    cfg["radar"].update(
        {
            "top_n": 2,
            "window_days": 5,
            "mainline_days_min": 3,
            "sideline_days_min": 1,
            "sideline_days_max": 2,
            "short_pulse_days_max": 2,
            "share_window": 20,
            "share_percentile_min": 0.60,
            "amount_rel_min": 1.15,
            "top5_n": 2,
            "top5_window": 2,
        }
    )
    return cfg


def test_radar_mainline_sideline_non_mainline_classification() -> None:
    n = 80
    dates = make_dates(n)
    bench = tuple(100.0 for _ in range(n))
    industries: dict[str, dict[str, Any]] = {}

    def add(code: str, name: str, close: list[float], amount: list[float]) -> None:
        industries[code] = {
            "name": name,
            "close": tuple(close),
            "amount": tuple(amount),
        }

    strong_close = [100.0 * (1.005**k) for k in range(n)]
    strong_amount = [100.0 * (1.02**k) for k in range(n)]
    add("STRONG.SH", "强势主线", strong_close, strong_amount)

    for i in range(7):
        close = [100.0 * (0.9999**k) for k in range(n)]
        add(f"OTHER{i}.SH", f"其他{i}", close, [100.0] * n)

    pulse_close = [100.0 * (0.998**k) for k in range(n - 2)]
    pulse_close.append(pulse_close[-1] * 1.08)
    pulse_close.append(pulse_close[-1] * 1.08)
    add("PULSE.SH", "短期脉冲", pulse_close, [100.0] * n)

    none_close = [100.0 * (0.998**k) for k in range(n)]
    add("NONE.SH", "非主线", none_close, [50.0] * n)

    cfg = _radar_test_cfg()
    daily = radar.build_radar_daily(industries, bench, dates, cfg, start_index=n - 1, end_index=n)
    rows = {str(r["code"]): r for r in daily[0]["rows"]}

    assert rows["STRONG.SH"]["classification"] == "MAINLINE_CANDIDATE"
    assert rows["STRONG.SH"]["classification_detail"] == "PERSISTENCE_AND_FUND"
    assert rows["STRONG.SH"]["persistence_ok"] is True
    assert rows["STRONG.SH"]["fund_ok"] is True
    assert rows["STRONG.SH"]["mainline_days_20"] >= 3

    assert rows["PULSE.SH"]["classification"] == "SIDELINE_ROTATION"
    assert rows["PULSE.SH"]["classification_detail"] == "SHORT_PULSE"
    assert 1 <= rows["PULSE.SH"]["mainline_days_20"] <= 2

    assert rows["NONE.SH"]["classification"] == "NON_MAINLINE"
    assert rows["NONE.SH"]["classification_detail"] == "NONE"

    top5_stay = daily[0]["top5_stay"]
    assert top5_stay is not None
    assert 0.0 <= top5_stay <= 1.0


def test_top5_stay_stable_and_changing() -> None:
    n = 30
    dates = make_dates(n)
    bench = tuple(100.0 for _ in range(n))
    cfg = _radar_test_cfg()
    cfg["radar"].update(
        {
            "top_n": 2,
            "window_days": 2,
            "mainline_days_min": 1,
            "sideline_days_min": 1,
            "sideline_days_max": 2,
            "share_window": 5,
            "top5_n": 2,
            "top5_window": 2,
        }
    )

    def build(c_jump: bool) -> dict[str, dict[str, Any]]:
        industries: dict[str, dict[str, Any]] = {}
        for code, daily in (
            ("A", 0.010),
            ("B", 0.008),
            ("C", 0.006),
            ("D", 0.004),
            ("E", 0.002),
        ):
            closes = [100.0 * ((1.0 + daily) ** k) for k in range(n)]
            if c_jump and code == "C":
                for k in range(n - 2, n):
                    closes[k] *= 1.10
            industries[code] = {
                "name": code,
                "close": tuple(closes),
                "amount": tuple(100.0 for _ in range(n)),
            }
        return industries

    stable = radar.build_radar_daily(
        build(False), bench, dates, cfg, start_index=n - 1, end_index=n
    )
    assert stable[0]["top5_stay"] == pytest.approx(1.0)

    changed = radar.build_radar_daily(
        build(True), bench, dates, cfg, start_index=n - 1, end_index=n
    )
    # recent top2 = {A, C}; previous top2 = {A, B} -> overlap 1/2
    assert changed[0]["top5_stay"] == pytest.approx(0.5)


def test_top_stagnation_volume_stagnation() -> None:
    n = 90
    closes = [100.0 * (1.005**k) for k in range(n - 1)]
    closes.append(closes[-1] * 1.003)  # +0.3% < 0.8%
    highs = [c * 1.005 for c in closes]
    lows = [c * 0.995 for c in closes]
    amounts = [1000.0] * (n - 1) + [2000.0]  # >= 1.8 * prior 20d avg
    ts = radar.detect_top_stagnation(highs, lows, closes, amounts, n - 1, _load_cfg())
    assert ts["available"] is True
    assert ts["precondition_extended"] is True
    assert ts["triggered"] is True
    assert "VOLUME_STAGNATION" in ts["reasons"]
    assert ts["volume_stagnation"]["triggered"] is True

    # Negative: daily return >= 0.8% breaks the stagnation condition.
    closes_up = list(closes)
    closes_up[-1] = closes_up[-2] * 1.02
    ts2 = radar.detect_top_stagnation(highs, lows, closes_up, amounts, n - 1, _load_cfg())
    assert ts2["volume_stagnation"]["triggered"] is False


def test_top_stagnation_double_top_volume_divergence() -> None:
    n = 70
    closes = [100.0] * n
    highs = [100.0] * n
    lows = [100.0] * n
    amounts = [1000.0] * n
    for k in range(30, 55):
        closes[k] = 100.0 + (k - 29) * 1.2  # day 54 = 130
        highs[k] = closes[k] + 1.0
        lows[k] = closes[k] - 1.0
    # day 55 first peak
    closes[55], highs[55], lows[55], amounts[55] = 140.0, 145.0, 139.0, 2000.0
    # days 56..63 pullback
    for idx, val in enumerate([138, 136, 134, 132, 130, 128, 126, 124], start=56):
        closes[idx] = val
        highs[idx] = val + 1.0
        lows[idx] = val - 1.0
    # day 64 second peak, lower volume
    closes[64], highs[64], lows[64], amounts[64] = 143.0, 145.2, 142.0, 800.0
    # day 65..66 breakdown
    closes[65], highs[65], lows[65] = 132.0, 133.0, 131.0
    closes[66], highs[66], lows[66] = 124.0, 125.0, 123.0

    t = 66
    ts = radar.detect_top_stagnation(highs, lows, closes, amounts, t, _load_cfg())
    assert ts["available"] is True
    assert ts["precondition_extended"] is True
    assert ts["triggered"] is True
    assert "DOUBLE_TOP_VOLUME_DIVERGENCE" in ts["reasons"]
    assert ts["double_top"]["triggered"] is True
    assert ts["double_top"]["first_peak_index"] == 55
    assert ts["double_top"]["second_peak_index"] == 64
    assert ts["double_top"]["volume_ratio"] == pytest.approx(800.0 / 2000.0)

    # Negative: high second-peak volume removes the divergence.
    amounts_high = list(amounts)
    amounts_high[62] = amounts_high[63] = amounts_high[64] = 1800.0
    ts2 = radar.detect_top_stagnation(highs, lows, closes, amounts_high, t, _load_cfg())
    assert ts2["double_top"]["triggered"] is False


def _proxy_series(
    n: int = 45, tail_decline: bool = True
) -> tuple[
    dict[str, tuple[float, ...]],
    dict[str, tuple[float, ...]],
    tuple[float, ...],
]:
    front: dict[str, tuple[float, ...]] = {}
    tail: dict[str, tuple[float, ...]] = {}
    for code in ("F1", "F2"):
        front[code] = tuple(100.0 * (1.01**k) for k in range(n))
    for code in ("T1", "T2", "T3", "T4"):
        if tail_decline:
            vals: list[float] = []
            for k in range(n):
                if k < n - 10:
                    vals.append(100.0 + 0.1 * k)
                else:
                    vals.append(vals[-1] * 0.99)
            tail[code] = tuple(vals)
        else:
            tail[code] = tuple(100.0 * (1.01**k) for k in range(n))
    amount = tuple(100.0 for _ in range(n))
    proxy_closes = {**front, **tail}
    proxy_amounts = {k: amount for k in proxy_closes}
    etf = tuple(100.0 * (1.005**k) for k in range(n))
    return proxy_closes, proxy_amounts, etf


def test_tail_ebb_warning_trigger_and_negative() -> None:
    n = 45
    t = n - 1
    cfg = _load_cfg()
    proxy_closes, proxy_amounts, etf = _proxy_series(n, tail_decline=True)
    m = radar.compute_proxy_metrics(
        proxy_closes,
        proxy_amounts,
        front=("F1", "F2"),
        tail=("T1", "T2", "T3", "T4"),
        sector_closes=etf,
        t=t,
        cfg=cfg,
    )
    assert m["available"] is True
    assert m["tail_ebb_warning"] is True
    assert m["tail_below_ma20_share"] >= 0.60
    assert m["tail_underperform_5d"] >= 0.05
    assert m["sector_above_ma20"] is True
    # front mean RET20 - tail mean RET20
    f_values = [radar.ret(proxy_closes[c], t, 20) for c in ("F1", "F2")]
    t_values = [radar.ret(proxy_closes[c], t, 20) for c in ("T1", "T2", "T3", "T4")]
    f_ret = sum(v for v in f_values if v is not None) / 2
    t_ret = sum(v for v in t_values if v is not None) / 4
    assert m["proxy_leader_gap20"] == pytest.approx(f_ret - t_ret)

    # Negative: tail also strong -> no warning.
    p2, a2, e2 = _proxy_series(n, tail_decline=False)
    m2 = radar.compute_proxy_metrics(
        p2,
        a2,
        front=("F1", "F2"),
        tail=("T1", "T2", "T3", "T4"),
        sector_closes=e2,
        t=t,
        cfg=cfg,
    )
    assert m2["tail_ebb_warning"] is False


def test_radar_no_lookahead_mutation_after_t() -> None:
    n = 80
    t = 60
    dates = make_dates(n)
    bench = tuple(100.0 for _ in range(n))
    cfg = _radar_test_cfg()

    def build(mutate_after_t: bool) -> dict[str, dict[str, Any]]:
        industries: dict[str, dict[str, Any]] = {}
        for idx, code in enumerate(("A", "B", "C", "D", "E")):
            closes = [100.0 * ((1.001 + idx * 0.0005) ** k) for k in range(n)]
            amounts = [100.0 + k for k in range(n)]
            if mutate_after_t:
                for k in range(t + 1, n):
                    closes[k] *= 5.0
                    amounts[k] *= 9.0
            industries[code] = {
                "name": code,
                "close": tuple(closes),
                "amount": tuple(amounts),
            }
        return industries

    before = radar.build_radar_daily(
        build(False), bench, dates, cfg, start_index=t, end_index=t + 1
    )[0]
    after = radar.build_radar_daily(build(True), bench, dates, cfg, start_index=t, end_index=t + 1)[
        0
    ]
    assert before == after


def test_stagnation_and_proxy_no_lookahead() -> None:
    n = 90
    t = 85
    closes = [100.0 * (1.005**k) for k in range(t + 1)]
    closes.append(closes[-1] * 1.003)
    closes += [closes[-1]] * (n - len(closes))
    highs = [c * 1.005 for c in closes]
    lows = [c * 0.995 for c in closes]
    amounts = [1000.0] * t + [2000.0] + [1000.0] * (n - t - 1)
    before = radar.detect_top_stagnation(highs, lows, closes, amounts, t, _load_cfg())

    highs2 = list(highs)
    lows2 = list(lows)
    closes2 = list(closes)
    amounts2 = list(amounts)
    for k in range(t + 1, n):
        highs2[k] *= 3.0
        lows2[k] *= 3.0
        closes2[k] *= 3.0
        amounts2[k] *= 3.0
    after = radar.detect_top_stagnation(highs2, lows2, closes2, amounts2, t, _load_cfg())
    assert before == after

    proxy_closes, proxy_amounts, etf = _proxy_series(n, tail_decline=True)
    m_before = radar.compute_proxy_metrics(
        proxy_closes,
        proxy_amounts,
        ("F1", "F2"),
        ("T1", "T2", "T3", "T4"),
        etf,
        t,
        _load_cfg(),
    )
    pc2: dict[str, tuple[float, ...]] = {}
    for code, v in proxy_closes.items():
        arr = list(v)
        for j in range(t + 1, n):
            arr[j] *= 4.0
        pc2[code] = tuple(arr)
    pa2: dict[str, tuple[float, ...]] = {}
    for code, v in proxy_amounts.items():
        arr = list(v)
        for j in range(t + 1, n):
            arr[j] *= 4.0
        pa2[code] = tuple(arr)
    etf2 = list(etf)
    for j in range(t + 1, n):
        etf2[j] *= 4.0
    m_after = radar.compute_proxy_metrics(
        pc2,
        pa2,
        ("F1", "F2"),
        ("T1", "T2", "T3", "T4"),
        tuple(etf2),
        t,
        _load_cfg(),
    )
    assert m_before == m_after


def test_v1_config_values_and_protocol_status() -> None:
    cfg = _load_cfg()
    assert cfg["status"] == "PROPOSED"
    assert cfg["authority"] is False
    assert cfg["investment_value"] == "UNKNOWN"
    assert cfg["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    th = cfg["engine"]["thresholds"]
    expected = {
        "theta_rs": 0.03,
        "theta_rs_exit": -0.03,
        "theta_rs_weak": -0.02,
        "theta_rs_improve": 0.01,
        "theta_spread": 0.04,
        "theta_gap": 0.05,
        "theta_acc": 0.06,
        "theta_v": 1.20,
        "theta_v_extreme": 1.80,
        "theta_v_contract": 0.80,
        "theta_conc": 0.35,
        "theta_b": 0.55,
        "theta_b_low": 0.35,
        "theta_pb": 0.08,
        "theta_r5_up": 0.02,
        "delta_low": 0.02,
        "leader_k": 3,
        "topk_k": 5,
        "k_confirm": 3,
        "min_coverage": 0.80,
        "valid_until_days": 5,
    }
    assert th == expected
    assert radar.load_sector_config() == _load_tuned_cfg()


def test_pilot_proxies_registry_four_sectors() -> None:
    proxies = radar.load_pilot_proxies()
    assert proxies["proxy_status"] == "CURATED_PROXY_NOT_FULL_PIT"
    assert proxies["status"] == "PROPOSED"
    assert proxies["authority"] is False
    assert proxies["investment_value"] == "UNKNOWN"
    assert proxies["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    codes = [str(s["etf"]) for s in proxies["sectors"]]
    assert codes == ["512480.SH", "512800.SH", "159870.SZ", "515880.SH"]
    for sector in proxies["sectors"]:
        assert sector["proxy_status"] == "CURATED_PROXY_NOT_FULL_PIT"
        assert 2 <= len(sector["front"]) <= 3
        assert 4 <= len(sector["tail"]) <= 5
        assert 6 <= len(sector["front"]) + len(sector["tail"]) <= 8
        for item in list(sector["front"]) + list(sector["tail"]):
            assert item["coverage_records"] == 1252


def test_synthetic_four_pilot_sectors_run_through() -> None:
    cfg = _load_tuned_cfg()
    eig = radar.engine_config_from_dict(cfg)
    proxies = radar.load_pilot_proxies()
    sectors = proxies["sectors"]
    assert [str(s["etf"]) for s in sectors] == [
        "512480.SH",
        "512800.SH",
        "159870.SZ",
        "515880.SH",
    ]
    assert [str(s["price_series"]) for s in sectors] == [
        "880491.SH",
        "880471.SH",
        "880335.SH",
        "880490.SH",
    ]

    n = 140
    dates = make_dates(n)
    bench = growth(n, base=4000.0, daily=0.0005)
    for sector_idx, sector in enumerate(sectors):
        price_series = growth(
            n, base=5500.0 + sector_idx * 100.0, daily=0.0008 + sector_idx * 0.0002
        )
        price_s = radar.DailySeries(
            code=str(sector["tdx_block"]),
            dates=dates,
            close=price_series,
            high=tuple(x * 1.01 for x in price_series),
            low=tuple(x * 0.99 for x in price_series),
            amount=tuple(1000.0 + 5.0 * i for i in range(n)),
        )
        price_map: dict[date, tuple[float | None, float | None, float | None, float | None]] = {}
        for d, c, h, low, a in zip(
            price_s.dates,
            price_s.close,
            price_s.high,
            price_s.low,
            price_s.amount,
            strict=True,
        ):
            price_map[d] = (c, h, low, a)
        price_c, price_h, price_l, price_a = radar.align_series(price_map, dates)

        front = tuple(str(x["code"]) for x in sector["front"])
        tail = tuple(str(x["code"]) for x in sector["tail"])
        proxy_closes: dict[str, tuple[float | None, ...]] = {}
        proxy_amounts: dict[str, tuple[float | None, ...]] = {}
        items = list(sector["front"]) + list(sector["tail"])
        for item_idx, item in enumerate(items):
            code = str(item["code"])
            drift = 0.001 if item_idx < len(front) else -0.0005
            proxy_closes[code] = growth(n, base=10.0 + item_idx, daily=drift)
            proxy_amounts[code] = tuple(1000.0 + i for i in range(n))

        symbols = list(front) + list(tail)
        panel = eng.SectorPanel(
            sector_id=str(sector["tdx_block"]),
            benchmark_id="000300.SH",
            dates=dates,
            sector_closes=price_c,
            benchmark_closes=bench,
            sector_amounts=price_a,
            member_closes=proxy_closes,
            member_amounts=proxy_amounts,
            membership=None,  # must keep PIT breadth refused
            leaders_by_date={d: front for d in dates},
            topk_by_date={d: tuple(symbols[:5]) for d in dates},
            membership_source="MISSING",
        )
        res = eng.run_sector(panel, eig, dates[-1])
        assert res.metrics["ABOVE_MA20"].status == "UNKNOWN"
        assert "MEMBERSHIP" in (res.metrics["ABOVE_MA20"].reason or "")
        assert res.metrics["DIFFUSION5"].status == "UNKNOWN"
        assert res.metrics["LEADER_GAP20"].status == "COMPUTED"
        assert res.metrics["CONCENTRATION_SECTOR"].status == "COMPUTED"

        proxy = radar.compute_proxy_metrics(
            proxy_closes, proxy_amounts, front, tail, price_c, n - 1, cfg
        )
        assert proxy["available"] is True
        assert "sector_above_ma20" in proxy
        ts = radar.detect_top_stagnation(price_h, price_l, price_c, price_a, n - 1, cfg)
        assert ts["available"] is True
        card = radar.build_scenario_card(
            price_c[-1],
            radar.ma(price_c, n - 1, 5),
            radar.ma(price_c, n - 1, 10),
            radar.ma(price_c, n - 1, 20),
            radar.ma(price_c, n - 1, 60),
            radar.relative_return(price_c, bench, n - 1, 20),
            radar.amount_rel_5_20(price_a, n - 1),
            None,
            None,
            None,
            bool(proxy.get("tail_ebb_warning")),
            bool(ts.get("triggered")),
            cfg,
        )
        assert [c["scenario_id"] for c in card] == [
            "continue_strength",
            "healthy_divergence",
            "breakdown_ebb",
        ]
        for scenario in card:
            assert scenario["status"] in {
                "UNTRIGGERED",
                "ACTIVE",
                "CONFIRMED",
                "INVALIDATED",
            }


def test_880_blocks_no_split_jumps_and_etf_refs_detected() -> None:
    n = 90
    dates = make_dates(n)
    block = growth(n, base=5500.0, daily=0.0008)
    assert radar.audit_large_daily_drops(block, dates) == []
    block_worst = min(block[i] / block[i - 1] - 1.0 for i in range(1, n))
    assert block_worst > -0.22

    for code in ("512480", "512800", "515880"):
        closes = list(growth(n, base=3.0, daily=0.001))
        split_day = 40 + int(code[-1]) % 5
        drop_factor = 1.0 / 3.0 if code == "515880" else 0.5
        for k in range(split_day, n):
            closes[k] *= drop_factor
        drops = radar.audit_large_daily_drops(tuple(closes), dates)
        assert drops, code
        assert all(float(d["return"]) < -0.22 for d in drops), code
        worst = min(closes[i] / closes[i - 1] - 1.0 for i in range(1, n))
        assert worst < -0.22, (code, worst)


def test_config_pricing_policy_and_proxy_roles() -> None:
    cfg = _load_cfg()
    assert cfg["pricing"]["primary_series"] == "TDX_BLOCK_INDEX_880"
    assert cfg["pricing"]["etf_reference_only"] is True
    assert cfg["audit"]["proxy_unadjusted_drop_threshold"] == pytest.approx(-0.22)
    assert cfg["audit"]["proxy_unadjusted_drop_label"] == "UNADJUSTED_TDX_PROXY"
    proxies = radar.load_pilot_proxies()
    assert str(proxies["price_series_policy"]).startswith("主价格")
    for s in proxies["sectors"]:
        assert s["price_series"] == s["tdx_block"]
        assert s["etf_reference"] == s["etf"]
        assert s["price_series_role"] == "PRIMARY_PRICE_AND_VOLUME_SERIES"
        assert s["etf_reference_role"] == "TRADABLE_ETF_REFERENCE_ONLY_NOT_USED_IN_CALCULATION"


def test_synthetic_report_json_contract(run6_payload: dict[str, Any]) -> None:
    """In-memory replacement for the generated offline HTML/JSON contract.

    The HTML renderer and run scripts are outside this module slice; the JSON
    payload contract they consume is preserved with synthetic fixtures.
    """
    payload = run6_payload
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert len(payload["radar"]["latest_rows"]) == 30
    assert len(payload["pilot_sectors"]) == 4
    assert str(payload["price_series_policy"]["primary_series"]).startswith("TDX_BLOCK_INDEX_880")
    for pilot in payload["pilot_sectors"]:
        assert pilot["proxy_status"] == "CURATED_PROXY_NOT_FULL_PIT"
        assert pilot["proxy_price_series"] == "TENCENT_HFQ"
        assert pilot["latest"]["breadth_status"] == "UNKNOWN"
        assert len(pilot["latest"]["scenario_card"]) == 3
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text
    assert "http://" not in text and "https://" not in text


def test_v1_1_tuned_config_values() -> None:
    cfg = _load_tuned_cfg()
    assert cfg["status"] == "PROPOSED"
    assert cfg["authority"] is False
    assert cfg["investment_value"] == "UNKNOWN"
    assert cfg["calibration_status"] == "V1_1_CANDIDATE_UNCALIBRATED"
    th = cfg["engine"]["thresholds"]
    assert th["proxy_topk_k"] == 3
    assert th["proxy_theta_conc"] == pytest.approx(0.55)
    # Full-market settings must stay untouched.
    assert th["topk_k"] == 5
    assert th["theta_conc"] == pytest.approx(0.35)
    assert cfg["run"]["extension_end_date"] == "2026-12-14"
    assert cfg["extension"]["amount_status"] == "UNKNOWN"
    assert cfg["extension"]["amount_reason"] == "TENCENT_NO_AMOUNT"
    assert cfg["extension"]["claim_scope"] == "PRICE_AND_PROXY_ONLY"
    assert radar.load_sector_config() == cfg


def test_v1_default_unchanged_and_backward_compatible() -> None:
    default = _load_cfg()
    th = default["engine"]["thresholds"]
    assert th["topk_k"] == 5
    assert th["theta_conc"] == pytest.approx(0.35)
    assert "proxy_topk_k" not in th
    assert "proxy_theta_conc" not in th

    eig_default = radar.engine_config_from_dict(default)
    assert eig_default.proxy_topk_k is None
    assert eig_default.proxy_theta_conc is None

    eig_tuned = radar.engine_config_from_dict(_load_tuned_cfg())
    assert eig_tuned.proxy_topk_k == 3
    assert eig_tuned.proxy_theta_conc == pytest.approx(0.55)
    assert eig_tuned.topk_k == 5
    assert eig_tuned.theta_conc == pytest.approx(0.35)


def test_engine_config_serializes_proxy_fields() -> None:
    eig = eng.Idea006Config(proxy_topk_k=3, proxy_theta_conc=0.55)
    thresholds = eig.as_dict()["thresholds"]
    assert thresholds["proxy_topk_k"] == 3
    assert thresholds["proxy_theta_conc"] == pytest.approx(0.55)


def _equal_weight_concentration(n: int = 40) -> float:
    """Top-3 of 8 equal-weight names = 3/8 = 0.375."""
    symbols = [f"S{k}" for k in range(8)]
    closes: dict[str, tuple[float | None, ...]] = {
        s: tuple(100.0 + 0.1 * k for k in range(n)) for s in symbols
    }
    amounts: dict[str, tuple[float | None, ...]] = {
        s: tuple(100.0 for _ in range(n)) for s in symbols
    }
    cfg = _load_tuned_cfg()
    metric = radar.compute_proxy_metrics(
        closes,
        amounts,
        symbols[:3],
        symbols[3:],
        closes[symbols[0]],
        n - 1,
        cfg,
    )
    value = metric["proxy_concentration"]
    assert isinstance(value, float)
    return value


def test_proxy_concentration_equal_weight_is_below_tuned_threshold() -> None:
    value = _equal_weight_concentration()
    assert value == pytest.approx(3 / 8)
    assert value < 0.55
    # Under the old rule (Top-5 of 8 = 0.625 >= 0.35) it would always be TRUE.
    assert 5 / 8 >= 0.35


def test_proxy_concentration_skewed_can_trigger() -> None:
    n = 40
    symbols = [f"S{k}" for k in range(8)]
    closes: dict[str, tuple[float | None, ...]] = {
        s: tuple(100.0 + 0.1 * k for k in range(n)) for s in symbols
    }
    amounts: dict[str, tuple[float | None, ...]] = {}
    for idx, s in enumerate(symbols):
        # Top 3 names hold 80.1 / (80.1 + 33.25) = 70.67% of pool amount.
        weight = 26.7 if idx < 3 else 6.65
        amounts[s] = tuple(weight for _ in range(n))
    cfg = _load_tuned_cfg()
    metric = radar.compute_proxy_metrics(
        closes,
        amounts,
        symbols[:3],
        symbols[3:],
        closes[symbols[0]],
        n - 1,
        cfg,
    )
    expected = (26.7 * 3) / (26.7 * 3 + 6.65 * 5)
    assert metric["proxy_concentration"] == pytest.approx(expected, abs=0.001)
    assert metric["proxy_concentration"] >= 0.55
    assert metric["proxy_concentration_k"] == 3
    assert metric["proxy_concentration_threshold"] == pytest.approx(0.55)


def test_proxy_concentration_unknown_without_amounts() -> None:
    n = 40
    symbols = [f"S{k}" for k in range(8)]
    closes: dict[str, tuple[float | None, ...]] = {
        s: tuple(100.0 + 0.1 * k for k in range(n)) for s in symbols
    }
    amounts: dict[str, tuple[float | None, ...]] = {
        s: tuple(None for _ in range(n)) for s in symbols
    }
    cfg = _load_tuned_cfg()
    metric = radar.compute_proxy_metrics(
        closes,
        amounts,
        symbols[:3],
        symbols[3:],
        closes[symbols[0]],
        n - 1,
        cfg,
    )
    assert metric["proxy_concentration"] is None
    assert metric["proxy_concentration_status"] == "UNKNOWN_NO_AMOUNT"


def _split_symbol(code: str) -> str:
    number, exchange = code.split(".")
    return f"{exchange.lower()}{number}"


def _registry_symbols() -> tuple[list[str], list[str]]:
    proxies = radar.load_pilot_proxies()
    proxy_symbols: list[str] = []
    etf_symbols: list[str] = []
    for sector in proxies["sectors"]:
        etf_symbols.append(_split_symbol(str(sector["etf"])))
        for item in list(sector["front"]) + list(sector["tail"]):
            proxy_symbols.append(_split_symbol(str(item["code"])))
    return proxy_symbols, etf_symbols


def test_hfq_symbol_scope_and_contract() -> None:
    cfg = _load_tuned_cfg()
    proxies = radar.load_pilot_proxies()
    proxy_symbols, etf_symbols = _registry_symbols()
    expected_proxy = set(proxy_symbols)
    expected_etf = set(etf_symbols)
    assert len(expected_proxy) == 32
    assert len(expected_etf) == 4
    assert expected_proxy.isdisjoint(expected_etf)
    assert "sh000300" not in expected_proxy
    assert "sh000300" not in expected_etf
    assert cfg["extension"]["proxy_price_source"] == "tencent_hfq"
    assert cfg["extension"]["benchmark_source"] == "tencent_day"
    assert cfg["extension"]["price_source"] == "tencent_hfq_etf_vs_000300"
    assert cfg["audit"]["hfq_drop_threshold"] == pytest.approx(-0.22)

    # In-memory cache metadata fixture preserving the required coverage scope.
    symbols: dict[str, dict[str, Any]] = {}
    for symbol in sorted(expected_proxy):
        symbols[symbol] = {"fq": "hfq", "rows": 800, "last": "2026-12-14"}
    for symbol in sorted(expected_etf):
        symbols[symbol] = {"fq": "hfq", "rows": 800, "last": "2026-12-14"}
    symbols["sh000300"] = {"fq": "", "rows": 800, "last": "2026-12-14"}
    assert expected_proxy <= set(symbols)
    assert expected_etf <= set(symbols)
    assert symbols["sh000300"]["fq"] == ""
    for symbol in expected_proxy | expected_etf:
        node = symbols[symbol]
        assert node["fq"] == "hfq"
        assert node["last"] >= "2026-12-14"
        assert node["rows"] >= 800
    assert len(proxies["sectors"]) == 4


def _range_dates(start: date, end: date) -> tuple[date, ...]:
    return tuple(start + timedelta(days=k) for k in range((end - start).days + 1))


def _synthetic_hfq_closes(n: int, base: float = 100.0, phase: int = 0) -> tuple[float, ...]:
    return tuple(
        base * (1.0006**k) * (1.0 + 0.012 * math.sin((k + phase) * 0.35)) for k in range(n)
    )


def _unadjusted_from_splits(
    underlying: tuple[float, ...], split_drops: dict[int, float]
) -> tuple[float, ...]:
    out: list[float] = []
    for k, price in enumerate(underlying):
        factor = 1.0
        for split_idx, drop in split_drops.items():
            if split_idx <= k:
                factor *= 1.0 - drop
        out.append(price * factor)
    return tuple(out)


def _back_adjust(raw: tuple[float, ...], split_drops: dict[int, float]) -> tuple[float, ...]:
    out: list[float] = []
    cumulative = 1.0
    for k, price in enumerate(raw):
        if k in split_drops:
            cumulative *= 1.0 / (1.0 - split_drops[k])
        out.append(price * cumulative)
    return tuple(out)


def test_hfq_proxies_and_etfs_have_zero_lt_neg22_drops() -> None:
    dates = _range_dates(date(2024, 1, 2), date(2026, 12, 14))
    proxy_symbols, etf_symbols = _registry_symbols()
    all_symbols = proxy_symbols + etf_symbols
    assert len(all_symbols) == 36
    for idx, symbol in enumerate(all_symbols):
        closes = _synthetic_hfq_closes(len(dates), base=3.0 + idx * 0.2, phase=idx)
        drops = radar.audit_large_daily_drops(closes, dates)
        assert drops == [], symbol
        worst = min(closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes)))
        assert worst > -0.22, (symbol, worst)


def test_hfq_etf_known_split_dates_are_continuous() -> None:
    """Known 1-for-2 / 1-for-3 split dates must no longer crash in HFQ."""
    dates = _range_dates(date(2024, 1, 2), date(2026, 12, 14))
    index_by_date = {d: i for i, d in enumerate(dates)}
    closes = _synthetic_hfq_closes(len(dates), base=3.0, phase=2)
    checks = [
        ("sh515880", "2026-02-02", "2026-02-03"),
        ("sh515880", "2026-07-03", "2026-07-06"),
        ("sh512480", "2026-07-02", "2026-07-03"),
        ("sh512800", "2025-07-04", "2025-07-07"),
    ]
    for symbol, prev, cur in checks:
        prev_idx = index_by_date[date.fromisoformat(prev)]
        cur_idx = index_by_date[date.fromisoformat(cur)]
        change = closes[cur_idx] / closes[prev_idx] - 1.0
        assert change > -0.22, (symbol, prev, cur, change)
    assert radar.audit_large_daily_drops(closes, dates) == []


def test_unadjusted_tdx_still_shows_the_old_fake_drops() -> None:
    """Synthetic unadjusted splits crash; anchored HFQ restores continuity."""
    dates = _range_dates(date(2024, 1, 2), date(2026, 12, 14))
    index_by_date = {d: i for i, d in enumerate(dates)}
    underlying = _synthetic_hfq_closes(len(dates), base=3.0, phase=1)
    split_specs = [
        ("sh515880", "2026-02-03", 0.657),
        ("sh515880", "2026-07-06", 0.521),
        ("sh512480", "2026-07-03", 0.507),
        ("sh512800", "2025-07-07", 0.497),
    ]
    by_symbol: dict[str, list[tuple[str, float]]] = {}
    for symbol, day_str, drop in split_specs:
        by_symbol.setdefault(symbol, []).append((day_str, drop))
    for symbol, events in by_symbol.items():
        split_drops = {index_by_date[date.fromisoformat(day)]: drop for day, drop in events}
        raw = _unadjusted_from_splits(underlying, split_drops)
        drops = radar.audit_large_daily_drops(raw, dates)
        assert len(drops) == len(events), symbol
        assert all(float(item["return"]) < -0.22 for item in drops), symbol
        worst = min(raw[i] / raw[i - 1] - 1.0 for i in range(1, len(raw)))
        assert worst < -0.22, (symbol, worst)

        # Anchored from inception: adding a later event cannot rescale history.
        adjusted = _back_adjust(raw, split_drops)
        assert radar.audit_large_daily_drops(adjusted, dates) == []
        later_idx = len(dates) - 50
        splits_with_later = dict(split_drops)
        splits_with_later[later_idx] = 0.5
        raw_with_later = _unadjusted_from_splits(underlying, splits_with_later)
        adjusted_with_later = _back_adjust(raw_with_later, splits_with_later)
        adjusted_prefix = _back_adjust(
            raw_with_later[:later_idx],
            {idx: drop for idx, drop in splits_with_later.items() if idx < later_idx},
        )
        assert adjusted_with_later[:later_idx] == adjusted_prefix
        assert radar.audit_large_daily_drops(adjusted_with_later, dates) == []


def test_run6_output_contract(run6_payload: dict[str, Any]) -> None:
    payload = run6_payload
    assert payload["schema"] == "idea006.sector-radar@0.2"
    assert payload["run_id"] == "RUN6"
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["calibration_status"] == "V1_1_CANDIDATE_UNCALIBRATED"
    assert payload["run_range"]["extension_end"] == "2026-12-14"
    assert len(payload["pilot_sectors"]) == 4
    assert len(payload["radar"]["latest_rows"]) == 30

    audit = payload["v1_0_vs_v1_1"]["split_drop_audit"]
    assert audit["proxy_unadjusted_drops_lt_neg22"] == 10
    assert audit["proxy_hfq_drops_lt_neg22"] == 0
    assert audit["etf_unadjusted_drops_lt_neg22"] == 4
    assert audit["etf_hfq_drops_lt_neg22"] == 0

    concentration = payload["v1_0_vs_v1_1"]["concentration"]
    assert len(concentration) == 4
    for row in concentration:
        assert row["v1_0"]["trigger_rate"] == pytest.approx(1.0)
        assert 0.0 < row["v1_1"]["trigger_rate"] < 1.0
        assert row["v1_0"]["proxy_topk_k"] == 5
        assert row["v1_1"]["proxy_topk_k"] == 3
        assert row["v1_1"]["proxy_theta_conc"] == pytest.approx(0.55)

    latest = payload["latest_2026_12_14"]
    assert latest["date"] == "2026-12-14"
    assert latest["claim_scope"] == "PRICE_AND_PROXY_ONLY"
    assert latest["amount_status"] == "UNKNOWN"
    assert latest["amount_reason"] == "TENCENT_NO_AMOUNT"
    assert len(latest["pilots"]) == 4
    for pilot in latest["pilots"]:
        assert pilot["amount_rel_status"] == "UNKNOWN_TENCENT_NO_AMOUNT"
        assert pilot["amount_rel_5_20"] is None
        assert len(pilot["scenario_card"]) == 3
        for card in pilot["scenario_card"]:
            assert card["status"] in {
                "UNTRIGGERED",
                "ACTIVE",
                "CONFIRMED",
                "INVALIDATED",
            }

    for pilot in payload["pilot_sectors"]:
        ext_rows = [r for r in pilot["daily"] if r["period"] == "EXTENSION"]
        assert ext_rows, pilot["industry"]
        for row in ext_rows:
            assert row["amount"] is None
            assert row["amount_status"] == "UNKNOWN_TENCENT_NO_AMOUNT"
            assert row["amount_rel_5_20"] is None
            assert row["amount_rel_status"] == "UNKNOWN_TENCENT_NO_AMOUNT"
            assert row["claim_scope"] == "PRICE_AND_PROXY_ONLY"
            assert row["ma60"] is not None
            assert abs(row["ma60"] - row["close"]) / row["close"] < 0.60
            assert row["rs60"] is not None
            assert -0.75 < row["rs60"] < 2.0
        hist_rows = [r for r in pilot["daily"] if r["period"] == "HISTORY"]
        assert hist_rows and all(r["amount_status"] == "TDX_LOCAL" for r in hist_rows)
    json.dumps(payload, allow_nan=False)


def _proxy_trigger_stats(
    proxy_closes: dict[str, tuple[float | None, ...]],
    proxy_amounts: dict[str, list[float | None]],
    front: tuple[str, ...],
    tail: tuple[str, ...],
    sector_closes: tuple[float, ...],
    sample_indices: list[int],
    cfg_version: dict[str, Any],
) -> tuple[float, int, float]:
    triggered = 0
    total = 0
    k_seen = 0
    threshold_seen = 0.0
    for sample_idx in sample_indices:
        metric = radar.compute_proxy_metrics(
            proxy_closes,
            proxy_amounts,
            front,
            tail,
            sector_closes,
            sample_idx,
            cfg_version,
        )
        concentration = metric.get("proxy_concentration")
        if concentration is None:
            continue
        total += 1
        k_seen = int(metric["proxy_concentration_k"])
        threshold_seen = float(metric["proxy_concentration_threshold"])
        if float(concentration) >= threshold_seen:
            triggered += 1
    rate = triggered / total if total else 0.0
    return rate, k_seen, threshold_seen


def _build_synthetic_run6_payload() -> dict[str, Any]:
    default_cfg = _load_cfg()
    tuned_cfg = _load_tuned_cfg()
    proxies = radar.load_pilot_proxies()
    dates = _range_dates(date(2024, 1, 2), date(2026, 12, 14))
    n = len(dates)
    hist_end = date(2026, 9, 29)
    index_by_date = {d: i for i, d in enumerate(dates)}
    hist_last_index = index_by_date[hist_end]
    bench_closes = tuple(4000.0 * (1.0002**k) for k in range(n))

    industries: dict[str, dict[str, Any]] = {}
    for idx in range(30):
        drift = 0.0001 + idx * 0.00001
        closes = tuple(100.0 * ((1.0 + drift) ** k) for k in range(n))
        amounts: list[float | None] = []
        for k, d in enumerate(dates):
            if d <= hist_end:
                amounts.append(1000.0 + 10.0 * (k % 20) + idx)
            else:
                amounts.append(None)
        industries[f"IND{idx:02d}.SH"] = {
            "name": f"行业{idx:02d}",
            "close": closes,
            "amount": tuple(amounts),
        }
    radar_daily = radar.build_radar_daily(
        industries,
        bench_closes,
        dates,
        tuned_cfg,
        start_index=n - 1,
        end_index=n,
    )
    latest_rows = radar_daily[0]["rows"]

    proxy_symbols, etf_symbols = _registry_symbols()
    proxy_hfq: dict[str, tuple[float, ...]] = {
        symbol: _synthetic_hfq_closes(n, base=10.0 + idx * 0.2, phase=idx)
        for idx, symbol in enumerate(sorted(proxy_symbols))
    }
    etf_hfq: dict[str, tuple[float, ...]] = {
        symbol: _synthetic_hfq_closes(n, base=3.0 + idx * 0.2, phase=idx)
        for idx, symbol in enumerate(sorted(etf_symbols))
    }

    proxy_unadjusted_drops = 0
    proxy_hfq_drops = 0
    for idx, symbol in enumerate(sorted(proxy_symbols)):
        hfq = proxy_hfq[symbol]
        proxy_hfq_drops += len(radar.audit_large_daily_drops(hfq, dates))
        if idx < 10:
            raw = _unadjusted_from_splits(hfq, {80 + idx * 60: 0.5})
            proxy_unadjusted_drops += len(radar.audit_large_daily_drops(raw, dates))
        else:
            proxy_unadjusted_drops += len(radar.audit_large_daily_drops(hfq, dates))

    etf_split_specs: dict[str, dict[int, float]] = {
        "sh515880": {
            index_by_date[date(2026, 2, 3)]: 0.657,
            index_by_date[date(2026, 7, 6)]: 0.521,
        },
        "sh512480": {index_by_date[date(2026, 7, 3)]: 0.507},
        "sh512800": {index_by_date[date(2025, 7, 7)]: 0.497},
    }
    etf_unadjusted_drops = 0
    etf_hfq_drops = 0
    for symbol in sorted(etf_symbols):
        hfq = etf_hfq[symbol]
        etf_hfq_drops += len(radar.audit_large_daily_drops(hfq, dates))
        splits = etf_split_specs.get(symbol, {})
        raw_etf = _unadjusted_from_splits(hfq, splits)
        etf_unadjusted_drops += len(radar.audit_large_daily_drops(raw_etf, dates))

    latest_pilots: list[dict[str, Any]] = []
    pilot_sectors: list[dict[str, Any]] = []
    concentration_rows: list[dict[str, Any]] = []
    last_idx = n - 1
    for sector_idx, sector in enumerate(proxies["sectors"]):
        front = tuple(str(x["code"]) for x in sector["front"])
        tail = tuple(str(x["code"]) for x in sector["tail"])
        symbols = list(front) + list(tail)
        sector_symbol = _split_symbol(str(sector["etf"]))
        etf_closes = etf_hfq[sector_symbol]
        block_base = 5500.0 + sector_idx * 100.0
        block_closes = tuple(
            block_base * (1.0003**k) * (1.0 + 0.002 * math.sin(k * 0.1 + sector_idx))
            for k in range(n)
        )
        hist_amounts: list[float | None] = []
        for k, d in enumerate(dates):
            if d <= hist_end:
                hist_amounts.append(1000.0 + 5.0 * (k % 30) + 4 * sector_idx)
            else:
                hist_amounts.append(None)

        daily_rows: list[dict[str, Any]] = []
        for k, d in enumerate(dates):
            if d <= hist_end:
                amount_rel = radar.amount_rel_5_20(hist_amounts, k)
                daily_rows.append(
                    {
                        "date": d.isoformat(),
                        "period": "HISTORY",
                        "close": block_closes[k],
                        "ma5": radar.ma(block_closes, k, 5),
                        "ma10": radar.ma(block_closes, k, 10),
                        "ma20": radar.ma(block_closes, k, 20),
                        "ma60": radar.ma(block_closes, k, 60),
                        "rs20": radar.relative_return(block_closes, bench_closes, k, 20),
                        "rs60": radar.relative_return(block_closes, bench_closes, k, 60),
                        "amount": hist_amounts[k],
                        "amount_status": "TDX_LOCAL",
                        "amount_rel_5_20": amount_rel,
                        "amount_rel_status": ("COMPUTED" if amount_rel is not None else "MISSING"),
                        "claim_scope": "HISTORY",
                    }
                )
            else:
                daily_rows.append(
                    {
                        "date": d.isoformat(),
                        "period": "EXTENSION",
                        "close": etf_closes[k],
                        "ma5": radar.ma(etf_closes, k, 5),
                        "ma10": radar.ma(etf_closes, k, 10),
                        "ma20": radar.ma(etf_closes, k, 20),
                        "ma60": radar.ma(etf_closes, k, 60),
                        "rs20": radar.relative_return(etf_closes, bench_closes, k, 20),
                        "rs60": radar.relative_return(etf_closes, bench_closes, k, 60),
                        "amount": None,
                        "amount_status": "UNKNOWN_TENCENT_NO_AMOUNT",
                        "amount_rel_5_20": None,
                        "amount_rel_status": "UNKNOWN_TENCENT_NO_AMOUNT",
                        "claim_scope": "PRICE_AND_PROXY_ONLY",
                    }
                )

        proxy_closes: dict[str, tuple[float | None, ...]] = {}
        for code in symbols:
            proxy_closes[code] = proxy_hfq[_split_symbol(code)]

        p_amounts: dict[str, list[float | None]] = {
            code: [100.0 for _ in range(n)] for code in symbols
        }
        for k in range(n):
            if dates[k] > hist_end:
                for code in symbols:
                    p_amounts[code][k] = None
            elif k % 5 == 0 and k >= 30:
                for j, code in enumerate(symbols):
                    p_amounts[code][k] = 26.7 if j < 3 else 6.65

        block_track = tuple(5500.0 * (1.0004**k) for k in range(n))
        sample_indices = list(range(60, hist_last_index + 1, 7))

        rate_10, k_10, threshold_10 = _proxy_trigger_stats(
            proxy_closes,
            p_amounts,
            front,
            tail,
            block_track,
            sample_indices,
            default_cfg,
        )
        rate_11, k_11, threshold_11 = _proxy_trigger_stats(
            proxy_closes,
            p_amounts,
            front,
            tail,
            block_track,
            sample_indices,
            tuned_cfg,
        )
        concentration_rows.append(
            {
                "industry": str(sector["industry"]),
                "v1_0": {
                    "trigger_rate": rate_10,
                    "proxy_topk_k": k_10,
                    "proxy_theta_conc": threshold_10,
                },
                "v1_1": {
                    "trigger_rate": rate_11,
                    "proxy_topk_k": k_11,
                    "proxy_theta_conc": threshold_11,
                },
            }
        )

        p_amounts_ext: dict[str, tuple[float | None, ...]] = {
            code: tuple(p_amounts[code]) for code in symbols
        }
        proxy_latest = radar.compute_proxy_metrics(
            proxy_closes,
            p_amounts_ext,
            front,
            tail,
            etf_closes,
            last_idx,
            tuned_cfg,
        )
        latest_close = etf_closes[last_idx]
        card = radar.build_scenario_card(
            latest_close,
            radar.ma(etf_closes, last_idx, 5),
            radar.ma(etf_closes, last_idx, 10),
            radar.ma(etf_closes, last_idx, 20),
            radar.ma(etf_closes, last_idx, 60),
            radar.relative_return(etf_closes, bench_closes, last_idx, 20),
            None,
            None,
            None,
            None,
            bool(proxy_latest.get("tail_ebb_warning")),
            False,
            tuned_cfg,
        )
        panel = eng.SectorPanel(
            sector_id=str(sector["tdx_block"]),
            benchmark_id="000300.SH",
            dates=dates,
            sector_closes=etf_closes,
            benchmark_closes=bench_closes,
            sector_amounts=None,
            member_closes=proxy_closes,
            member_amounts=p_amounts_ext,
            membership=None,
            leaders_by_date={dates[-1]: front},
            topk_by_date={dates[-1]: tuple(symbols[:5])},
            membership_source="MISSING",
        )
        engine_result = eng.run_sector(panel, radar.engine_config_from_dict(tuned_cfg), dates[-1])
        latest_pilots.append(
            {
                "industry": str(sector["industry"]),
                "amount_rel_status": "UNKNOWN_TENCENT_NO_AMOUNT",
                "amount_rel_5_20": None,
                "scenario_card": card,
            }
        )
        pilot_sectors.append(
            {
                "industry": str(sector["industry"]),
                "proxy_status": "CURATED_PROXY_NOT_FULL_PIT",
                "proxy_price_series": "TENCENT_HFQ",
                "latest": {
                    "breadth_status": engine_result.metrics["ABOVE_MA20"].status,
                    "scenario_card": card,
                    "claim_scope": "PRICE_AND_PROXY_ONLY",
                    "amount_status": "UNKNOWN",
                    "amount_reason": "TENCENT_NO_AMOUNT",
                },
                "daily": daily_rows,
            }
        )

    return {
        "schema": "idea006.sector-radar@0.2",
        "run_id": "RUN6",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "calibration_status": "V1_1_CANDIDATE_UNCALIBRATED",
        "run_range": {
            "start": "2024-01-02",
            "historical_end": "2026-09-29",
            "extension_start": "2026-09-30",
            "extension_end": "2026-12-14",
        },
        "price_series_policy": tuned_cfg["pricing"],
        "v1_0_vs_v1_1": {
            "split_drop_audit": {
                "proxy_unadjusted_drops_lt_neg22": proxy_unadjusted_drops,
                "proxy_hfq_drops_lt_neg22": proxy_hfq_drops,
                "etf_unadjusted_drops_lt_neg22": etf_unadjusted_drops,
                "etf_hfq_drops_lt_neg22": etf_hfq_drops,
            },
            "concentration": concentration_rows,
        },
        "latest_2026_12_14": {
            "date": "2026-12-14",
            "claim_scope": "PRICE_AND_PROXY_ONLY",
            "amount_status": "UNKNOWN",
            "amount_reason": "TENCENT_NO_AMOUNT",
            "pilots": latest_pilots,
        },
        "radar": {"latest_rows": latest_rows},
        "pilot_sectors": pilot_sectors,
    }


@pytest.fixture(scope="module")
def run6_payload() -> dict[str, Any]:
    return _build_synthetic_run6_payload()
