"""Offline acceptance tests for the IDEA-008 M2C relative strength port.

Ported from IDEA-008 ``test_idea008_relative_strength.py`` (12 pure-engine
tests verbatim, plus engine-level replacements for the three runner/HTML tests
whose runner script is not part of the backend PR).  Extra coverage:

* LF-normalised config hash ``2a47364b172e`` and governance flags
* red line #9: cold pseudo-resilience vs defensive-no-elasticity vs missing amount
* red line #10: 40-50 neutral band is not dual weak; stocks reject non-HFQ bars
* zero unsourced actor phrases in package source and outputs
* read-only 1-line summary inside the isolated supply/demand card and the hard
  isolation assertion that the main judge, seven redlines, S1-S6 and stops are
  100% identical with and without the relative-strength payload
"""

from __future__ import annotations

import copy
import datetime
import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from tests.test_module3_discipline_gate import (
    GOOD_MARKET,
    _base_plan,
    _build_d5,
    _build_d6,
    _build_d7,
    _build_v4,
)
from trading_system import supply_demand
from trading_system.research_audit import discipline_gate as gate
from trading_system.research_audit import wyckoff_adapter as wa
from trading_system.research_audit.wyckoff_adapter import (
    RELATIVE_STRENGTH_UNKNOWN_LINE_CN,
    build_wyckoff_supply_card,
    normalize_relative_strength_summary,
    resolve_relative_strength_summary,
    resolve_wyckoff_supply,
)
from trading_system.supply_demand import (
    BANNED_ACTOR_PHRASES,
    DIM_KEYS,
    analyze_relative_strength,
    classify_stage,
    combine_sector_and_stock_rs,
    compute_composite,
    is_low_activity_stock,
    lf_sha256_bytes,
    lf_sha256_short,
    load_relative_strength_config,
    rank_peer_group,
    validate_price_basis,
    validate_relative_strength_config,
)
from trading_system.supply_demand import relative_strength as rs_engine

PACKAGE_DIR = Path(supply_demand.__file__).resolve().parent
CONFIG_PATH = PACKAGE_DIR / "configs" / "v1_relative_strength_rules.json"
REDLINE_IDS = [
    "NO_ST",
    "NO_MID_DOWNTREND_CATCH",
    "NO_FULL_POSITION",
    "NO_CHASE_ACCELERATION",
    "DISCIPLINE_PLAN_REQUIRED",
    "NO_LEVERAGE_BORROWED_MONEY",
    "NO_RUMOR_WITHOUT_CHART",
]
S1_S6_IDS = (
    "S1_VOLUME_BREAK_TREND_MA20",
    "S2_HARD_STOP_BREACHED",
    "S3_TOP_PATTERN",
    "S4_TRAILING_OR_TARGET",
    "S5_LOGIC_FUNDAMENTAL_BREAK",
    "S6_FIVE_DIM_GE3_DOWN",
)


# ---------------------------------------------------------------------------
# Synthetic data helpers
# ---------------------------------------------------------------------------


def _weekday_dates(n: int, start: datetime.date = datetime.date(2025, 1, 1)) -> list[str]:
    out: list[str] = []
    day = start
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += datetime.timedelta(days=1)
    return out


def _interp(points: list[tuple[int, float]], n: int) -> list[float]:
    out: list[float] = []
    for i in range(n):
        value = points[-1][1]
        for (i0, v0), (i1, v1) in zip(points, points[1:], strict=False):
            if i0 <= i <= i1:
                value = v0 + (v1 - v0) * (i - i0) / (i1 - i0)
                break
        out.append(value)
    return out


def _make_bars(
    dates: list[str],
    closes: list[float],
    *,
    amount: float | None = 2e8,
    high_mode: str = "pad",
    one_word_last: bool = False,
    price_basis: str | None = "HFQ",
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    for i, (date, close) in enumerate(zip(dates, closes, strict=True)):
        if one_word_last and i == len(closes) - 1:
            high = low = close
        elif high_mode == "close":
            high = close
            low = close * 0.98
        else:
            high = close * 1.01
            low = close * 0.99
        bar: dict[str, Any] = {
            "date": date,
            "open": close,
            "high": high,
            "low": low,
            "close": close,
            "volume": 1e6,
            "amount": amount,
        }
        if price_basis is not None:
            bar["price_basis"] = price_basis
        bars.append(bar)
    return bars


def _strong_pair(
    amount: float | None = 2e8,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Target outperforms benchmark across all four dimensions."""

    n = 160
    dates = _weekday_dates(n)
    bench_closes = _interp([(0, 100), (59, 110), (99, 88), (139, 99), (159, 97)], n)
    target_closes = _interp([(0, 100), (59, 115), (99, 104), (139, 120), (159, 121.5)], n)
    target = _make_bars(dates, target_closes, amount=amount, price_basis="HFQ")
    bench = _make_bars(dates, bench_closes, amount=amount, price_basis="UNADJUSTED")
    return target, bench, dates


def _extended_pair() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    n = 175
    dates = _weekday_dates(n)
    bench_closes = _interp([(0, 100), (59, 110), (99, 88), (139, 99), (159, 97), (174, 96)], n)
    target_closes = _interp(
        [(0, 100), (59, 115), (99, 104), (139, 120), (159, 121.5), (174, 150)],
        n,
    )
    return (
        _make_bars(dates, target_closes, price_basis="HFQ"),
        _make_bars(dates, bench_closes, price_basis="UNADJUSTED"),
        dates,
    )


def _laggard_pair() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    n = 160
    dates = _weekday_dates(n)
    bench_closes = _interp([(0, 100), (59, 110), (99, 88), (139, 99), (159, 97)], n)
    target_closes = _interp([(0, 100), (59, 95), (99, 70), (139, 72), (159, 70)], n)
    return (
        _make_bars(dates, target_closes, price_basis="HFQ"),
        _make_bars(dates, bench_closes, price_basis="UNADJUSTED"),
        dates,
    )


def _one_word_pair(
    one_word_last: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Only the final day can produce an RS early new high."""

    n = 140
    dates = _weekday_dates(n)
    bench_closes = _interp([(0, 100), (120, 100), (139, 93)], n)
    target_closes = _interp(
        [(0, 100), (70, 100), (90, 120), (100, 100), (138, 100), (139, 112)],
        n,
    )
    target = _make_bars(
        dates,
        target_closes,
        high_mode="close",
        one_word_last=one_word_last,
        price_basis="HFQ",
    )
    bench = _make_bars(dates, bench_closes, high_mode="close", price_basis="UNADJUSTED")
    return target, bench, dates


def _defensive_pair() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    n = 160
    dates = _weekday_dates(n)
    bench_closes = _interp([(0, 100), (59, 120), (99, 84), (139, 100), (159, 98)], n)
    target_closes = _interp([(0, 100), (59, 100), (99, 92), (139, 92), (159, 84)], n)
    return (
        _make_bars(dates, target_closes, price_basis="HFQ"),
        _make_bars(dates, bench_closes, price_basis="UNADJUSTED"),
        dates,
    )


def _mock_result(score: float, stage: str = "RS_NEUTRAL") -> dict[str, Any]:
    return {"composite_score": score, "rs_stage": stage}


@pytest.fixture(scope="module")
def config() -> dict[str, Any]:
    return load_relative_strength_config(CONFIG_PATH)


# ---------------------------------------------------------------------------
# 1. Config & composition
# ---------------------------------------------------------------------------


def test_config_metadata_weights_and_thresholds(config: dict[str, Any]) -> None:
    for key, expected in {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
    }.items():
        assert config[key] == expected
    weights = config["dimension_weights"]
    assert weights == {
        "dim1_downside_resilience": 0.15,
        "dim2_lead_speed": 0.25,
        "dim3_upside_elasticity": 0.30,
        "dim4_rs_structure": 0.30,
    }
    assert sum(weights.values()) == pytest.approx(1.0)
    assert config["dim_pass_threshold"] == 60.0
    expected_multipliers = {"4": 1.12, "3": 1.05, "2": 0.95, "1": 0.80, "0": 0.70}
    for level, multiplier in expected_multipliers.items():
        assert config["resonance_confidence"][level]["multiplier"] == multiplier
    guard = config["guardrails"]
    assert guard["min_avg20_amount_cny"] == 100000000
    assert guard["early_leader_max_bias_ma20"] == 0.12
    assert guard["rs_early_price_gap_from_high_min"] == -0.15
    assert guard["rs_early_price_gap_from_high_max"] == 0.0
    for code in (
        "LOW_ACTIVITY_PSEUDO_RESILIENCE",
        "DEFENSIVE_NO_ELASTICITY",
        "RS_EARLY_LEADER",
        "RS_EXTENDED_LEADER",
        "RS_LEFT_SIDE_RESILIENT",
        "RS_NEUTRAL",
        "RS_LAGGARD",
    ):
        assert code in config["stage_labels"]
    assert config["stage_labels"]["LOW_ACTIVITY_PSEUDO_RESILIENCE"] == "冷门伪抗跌"
    assert config["stage_labels"]["DEFENSIVE_NO_ELASTICITY"] == "仅抗跌缺弹性·偏防守"
    assert config["dual_layer_weak_threshold"] == 40.0
    for code in (
        "DUAL_STRONG_RESONANCE",
        "INDEPENDENT_STRONG_IN_WEAK_SECTOR",
        "LAGGARD_IN_STRONG_SECTOR",
        "DUAL_WEAK",
        "NEUTRAL",
    ):
        assert code in config["dual_layer_labels"]
    assert config["data_policy"]["stock_returns_require_hfq"] is True
    assert config["data_policy"]["index_series_direct_read"] is True


def test_config_lf_normalized_hash_2a47364b172e(config: dict[str, Any]) -> None:
    configs_dir = PACKAGE_DIR / "configs"
    assert lf_sha256_short(configs_dir / "v1_relative_strength_rules.json") == "2a47364b172e"
    raw = (configs_dir / "v1_relative_strength_rules.json").read_bytes()
    lf = raw.replace(b"\r\n", b"\n")
    crlf = lf.replace(b"\n", b"\r\n")
    assert lf_sha256_bytes(crlf) == lf_sha256_bytes(lf)
    assert b"\r\n" not in lf
    assert config["schema"] == "idea008.relative-strength-rules@0.1"
    assert rs_engine.DEFAULT_CONFIG_PATH == CONFIG_PATH


def test_four_dimension_composition(config: dict[str, Any]) -> None:
    target, bench, _ = _strong_pair()
    result = analyze_relative_strength(
        target, bench, config=config, symbol="TEST", name="强于基准样本"
    )
    assert result["insufficient_data"] is False
    assert result["price_basis"] == "HFQ"
    assert set(result["dimensions"]) == set(DIM_KEYS)
    for key in DIM_KEYS:
        dim = result["dimensions"][key]
        assert 0.0 <= dim["score"] <= 100.0
        assert dim["weight"] == config["dimension_weights"][key]
    expected_base = round(
        sum(
            config["dimension_weights"][key] * result["dimensions"][key]["score"]
            for key in DIM_KEYS
        ),
        2,
    )
    assert result["weighted_base_score"] == pytest.approx(expected_base, abs=0.02)
    satisfied = sum(1 for key in DIM_KEYS if result["dimensions"][key]["pass"])
    assert result["satisfied_dims_count"] == satisfied
    resonance = config["resonance_confidence"][str(satisfied)]
    assert result["resonance"]["multiplier"] == resonance["multiplier"]
    assert result["resonance"]["confidence_code"] == resonance["confidence_code"]
    expected_composite = min(
        100.0, round(result["weighted_base_score"] * resonance["multiplier"], 2)
    )
    assert result["composite_score"] == pytest.approx(expected_composite, abs=0.02)
    assert result["rs_stage"] in config["stage_labels"]
    assert result["rs_stage_cn"] == config["stage_labels"][result["rs_stage"]]
    assert len(result["rs_series_tail"]) == 120
    assert {"date", "target_nav", "benchmark_nav", "rs_line", "rs_ma20"} <= set(
        result["rs_series_tail"][0]
    )
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["live_execution_blocked"] is True
    assert result["broker_connected"] is False
    assert result["governance"]["broker_connected"] is False


def test_time_progressive_weights_configurable(config: dict[str, Any]) -> None:
    target, bench, _ = _strong_pair()
    default_result = analyze_relative_strength(target, bench, config=config)
    custom = copy.deepcopy(config)
    custom["dimension_weights"] = {
        "dim1_downside_resilience": 0.10,
        "dim2_lead_speed": 0.20,
        "dim3_upside_elasticity": 0.30,
        "dim4_rs_structure": 0.40,
    }
    custom_result = analyze_relative_strength(target, bench, config=custom)
    expected_custom = round(
        sum(
            custom["dimension_weights"][key] * custom_result["dimensions"][key]["score"]
            for key in DIM_KEYS
        ),
        2,
    )
    assert custom_result["weighted_base_score"] == pytest.approx(expected_custom, abs=0.02)
    # Dimension scores themselves do not depend on the weights.
    for key in DIM_KEYS:
        assert (
            custom_result["dimensions"][key]["score"] == default_result["dimensions"][key]["score"]
        )
    assert custom_result["weighted_base_score"] != default_result["weighted_base_score"]

    invalid = copy.deepcopy(config)
    invalid["dimension_weights"]["dim1_downside_resilience"] = 0.50
    with pytest.raises(ValueError):
        validate_relative_strength_config(invalid)


# ---------------------------------------------------------------------------
# 2. Resonance confidence
# ---------------------------------------------------------------------------


def test_resonance_confidence_4_of_4_vs_1_of_4(config: dict[str, Any]) -> None:
    high = compute_composite(
        {
            "dim1_downside_resilience": 80.0,
            "dim2_lead_speed": 80.0,
            "dim3_upside_elasticity": 80.0,
            "dim4_rs_structure": 80.0,
        },
        config,
    )
    assert high["satisfied_dims_count"] == 4
    assert high["resonance"]["multiplier"] == 1.12
    assert high["resonance"]["confidence_code"] == "RESONANCE_4_OF_4"
    assert high["weighted_base_score"] == pytest.approx(80.0)
    assert high["composite_score"] == pytest.approx(89.6)
    assert high["composite_score"] > high["weighted_base_score"]

    low = compute_composite(
        {
            "dim1_downside_resilience": 80.0,
            "dim2_lead_speed": 30.0,
            "dim3_upside_elasticity": 30.0,
            "dim4_rs_structure": 30.0,
        },
        config,
    )
    assert low["satisfied_dims_count"] == 1
    assert low["resonance"]["multiplier"] == 0.80
    assert low["resonance"]["confidence_code"] == "SINGLE_DIM_ONLY"
    assert low["weighted_base_score"] == pytest.approx(37.5)
    assert low["composite_score"] == pytest.approx(30.0)
    assert low["composite_score"] < low["weighted_base_score"]

    zero = compute_composite({key: 20.0 for key in DIM_KEYS}, config)
    assert zero["satisfied_dims_count"] == 0
    assert zero["resonance"]["confidence_code"] == "NO_RS_EDGE"
    assert zero["resonance"]["multiplier"] == 0.70

    three = compute_composite(
        {
            "dim1_downside_resilience": 70.0,
            "dim2_lead_speed": 70.0,
            "dim3_upside_elasticity": 70.0,
            "dim4_rs_structure": 40.0,
        },
        config,
    )
    assert three["resonance"]["confidence_code"] == "RESONANCE_3_OF_4"
    assert three["resonance"]["multiplier"] == 1.05

    two = compute_composite(
        {
            "dim1_downside_resilience": 70.0,
            "dim2_lead_speed": 70.0,
            "dim3_upside_elasticity": 40.0,
            "dim4_rs_structure": 40.0,
        },
        config,
    )
    assert two["resonance"]["confidence_code"] == "RESONANCE_2_OF_4"
    assert two["resonance"]["multiplier"] == 0.95


# ---------------------------------------------------------------------------
# 3. Strict causality
# ---------------------------------------------------------------------------


def test_strict_causality_prefix_invariance(config: dict[str, Any]) -> None:
    target, bench, dates = _strong_pair()
    for k in (40, 60, 80, 100, 120, 140, len(dates) - 1):
        full_at_k = analyze_relative_strength(target, bench, as_of=dates[k], config=config)
        prefix = analyze_relative_strength(target[: k + 1], bench[: k + 1], config=config)
        assert full_at_k == prefix, f"prefix mismatch at {dates[k]}"
        assert full_at_k["as_of"] == dates[k]
        assert full_at_k["aligned_end"] == dates[k]

    # Changing future bars beyond as_of must not change the result at as_of.
    as_of = dates[100]
    baseline = analyze_relative_strength(target, bench, as_of=as_of, config=config)
    altered_target = copy.deepcopy(target)
    altered_bench = copy.deepcopy(bench)
    for i in range(101, len(dates)):
        altered_target[i]["close"] *= 3.0
        altered_target[i]["high"] *= 3.0
        altered_target[i]["low"] *= 3.0
        altered_bench[i]["close"] *= 0.3
        altered_bench[i]["high"] *= 0.3
        altered_bench[i]["low"] *= 0.3
    altered = analyze_relative_strength(altered_target, altered_bench, as_of=as_of, config=config)
    assert altered == baseline


# ---------------------------------------------------------------------------
# 4. Cold pseudo-resilience guardrail (red line #9)
# ---------------------------------------------------------------------------


def test_cold_pseudo_resilience_guardrail(config: dict[str, Any]) -> None:
    target_low, bench_low, _ = _strong_pair(amount=5e7)
    low_result = analyze_relative_strength(target_low, bench_low, config=config)
    assert low_result["amount_status"] == "COMPUTED"
    assert low_result["avg20_amount_cny"] == pytest.approx(5e7)
    assert low_result["low_activity_flag"] is True
    assert low_result["rs_stage"] == "LOW_ACTIVITY_PSEUDO_RESILIENCE"
    assert low_result["rs_stage_cn"] == "冷门伪抗跌"

    target_none, bench_none, _ = _strong_pair(amount=None)
    none_result = analyze_relative_strength(target_none, bench_none, config=config)
    assert none_result["amount_status"] == "AMOUNT_NOT_PROVIDED"
    assert none_result["avg20_amount_cny"] is None
    assert none_result["low_activity_flag"] is False
    assert none_result["rs_stage"] != "LOW_ACTIVITY_PSEUDO_RESILIENCE"

    # Boundary: exactly 1e8 is not below the threshold.
    target_edge, bench_edge, _ = _strong_pair(amount=1e8)
    edge_result = analyze_relative_strength(target_edge, bench_edge, config=config)
    assert edge_result["low_activity_flag"] is False

    # Low-activity guardrail only fires on actual turnover data below 1e8.
    assert is_low_activity_stock(
        is_sector=False,
        avg20_amount_cny=5e7,
        dim1_pass=True,
        satisfied_dims_count=1,
        dim3_score=20.0,
        config=config,
    )
    # High turnover (or amount unknown) single-dim resilience is NOT cold.
    assert not is_low_activity_stock(
        is_sector=False,
        avg20_amount_cny=2e8,
        dim1_pass=True,
        satisfied_dims_count=1,
        dim3_score=20.0,
        config=config,
    )
    assert not is_low_activity_stock(
        is_sector=False,
        avg20_amount_cny=None,
        dim1_pass=True,
        satisfied_dims_count=1,
        dim3_score=20.0,
        config=config,
    )
    assert not is_low_activity_stock(
        is_sector=False,
        avg20_amount_cny=2e8,
        dim1_pass=True,
        satisfied_dims_count=2,
        dim3_score=20.0,
        config=config,
    )
    assert not is_low_activity_stock(
        is_sector=True,
        avg20_amount_cny=5e7,
        dim1_pass=True,
        satisfied_dims_count=1,
        dim3_score=20.0,
        config=config,
    )


def test_defensive_no_elasticity_stage(config: dict[str, Any]) -> None:
    target, bench, dates = _defensive_pair()
    target_closes = [float(bar["close"]) for bar in target]
    bench_closes = [float(bar["close"]) for bar in bench]
    # High-turnover large cap: defends on dim1 only, weak upside elasticity.
    for amount in (2e8, None):
        result = analyze_relative_strength(
            _make_bars(dates, target_closes, amount=amount, price_basis="HFQ"),
            _make_bars(dates, bench_closes, amount=amount, price_basis="UNADJUSTED"),
            config=config,
            symbol="DEF",
            name="高成交抗跌样本",
        )
        assert result["rs_stage"] == "DEFENSIVE_NO_ELASTICITY"
        assert result["rs_stage_cn"] == "仅抗跌缺弹性·偏防守"
        assert result["low_activity_flag"] is False
        assert result["satisfied_dims_count"] == 1
        assert result["dimensions"]["dim1_downside_resilience"]["pass"] is True
        assert result["dimensions"]["dim3_upside_elasticity"]["score"] < 35.0

    # Same weak-elasticity shape but truly cold turnover -> cold label wins.
    cold = analyze_relative_strength(
        _make_bars(dates, target_closes, amount=5e7, price_basis="HFQ"),
        _make_bars(dates, bench_closes, amount=5e7, price_basis="UNADJUSTED"),
        config=config,
        symbol="COLD",
        name="低成交样本",
    )
    assert cold["rs_stage"] == "LOW_ACTIVITY_PSEUDO_RESILIENCE"
    assert cold["rs_stage_cn"] == "冷门伪抗跌"
    assert cold["low_activity_flag"] is True

    defensive_scores = {
        "dim1_downside_resilience": 80.0,
        "dim2_lead_speed": 45.0,
        "dim3_upside_elasticity": 30.0,
        "dim4_rs_structure": 45.0,
    }
    assert (
        classify_stage(
            dim_scores=defensive_scores,
            satisfied_dims_count=1,
            weighted_base_score=40.0,
            above_ma20=True,
            bias_ma20=0.02,
            early_high_recent=False,
            is_sector=False,
            low_activity=False,
            config=config,
        )
        == "DEFENSIVE_NO_ELASTICITY"
    )
    # Sectors keep the existing bucket logic.
    assert (
        classify_stage(
            dim_scores=defensive_scores,
            satisfied_dims_count=1,
            weighted_base_score=40.0,
            above_ma20=True,
            bias_ma20=0.02,
            early_high_recent=False,
            is_sector=True,
            low_activity=False,
            config=config,
        )
        != "DEFENSIVE_NO_ELASTICITY"
    )
    # Dim3 at 35 is no longer "weak elasticity".
    assert (
        classify_stage(
            dim_scores={**defensive_scores, "dim3_upside_elasticity": 35.0},
            satisfied_dims_count=1,
            weighted_base_score=41.0,
            above_ma20=True,
            bias_ma20=0.02,
            early_high_recent=False,
            is_sector=False,
            low_activity=False,
            config=config,
        )
        != "DEFENSIVE_NO_ELASTICITY"
    )


def test_redline9_cold_vs_defensive_vs_amount_missing(
    config: dict[str, Any],
) -> None:
    target, bench, _ = _defensive_pair()
    defensive_high = analyze_relative_strength(
        _make_bars(
            _weekday_dates(160),
            [float(b["close"]) for b in target],
            amount=2e8,
            price_basis="HFQ",
        ),
        _make_bars(
            _weekday_dates(160),
            [float(b["close"]) for b in bench],
            amount=2e8,
            price_basis="UNADJUSTED",
        ),
        config=config,
    )
    assert defensive_high["rs_stage"] == "DEFENSIVE_NO_ELASTICITY"
    assert defensive_high["amount_status"] == "COMPUTED"
    assert defensive_high["low_activity_flag"] is False

    defensive_unknown = analyze_relative_strength(
        _make_bars(
            _weekday_dates(160),
            [float(b["close"]) for b in target],
            amount=None,
            price_basis="HFQ",
        ),
        _make_bars(
            _weekday_dates(160),
            [float(b["close"]) for b in bench],
            amount=None,
            price_basis="UNADJUSTED",
        ),
        config=config,
    )
    assert defensive_unknown["amount_status"] == "AMOUNT_NOT_PROVIDED"
    assert defensive_unknown["avg20_amount_cny"] is None
    assert defensive_unknown["low_activity_flag"] is False
    assert defensive_unknown["rs_stage"] == "DEFENSIVE_NO_ELASTICITY"

    cold = analyze_relative_strength(
        _make_bars(
            _weekday_dates(160),
            [float(b["close"]) for b in target],
            amount=5e7,
            price_basis="HFQ",
        ),
        _make_bars(
            _weekday_dates(160),
            [float(b["close"]) for b in bench],
            amount=5e7,
            price_basis="UNADJUSTED",
        ),
        config=config,
    )
    assert cold["low_activity_flag"] is True
    assert cold["rs_stage"] == "LOW_ACTIVITY_PSEUDO_RESILIENCE"
    assert cold["rs_stage_cn"] == "冷门伪抗跌"


# ---------------------------------------------------------------------------
# 5. One-word board isolation
# ---------------------------------------------------------------------------


def test_one_word_board_isolation(config: dict[str, Any]) -> None:
    normal_target, normal_bench, dates = _one_word_pair(one_word_last=False)
    normal = analyze_relative_strength(normal_target, normal_bench, config=config)
    assert normal["one_word_days_count"] == 0
    assert normal["rs_metrics"]["rs_new_high_60d"] is True
    assert normal["rs_metrics"]["rs_early_new_high_today"] is True
    assert normal["rs_metrics"]["first_rs_early_high_date"] == dates[-1]
    assert normal["rs_metrics"]["rs_early_recent"] is True

    one_word_target, one_word_bench, _ = _one_word_pair(one_word_last=True)
    isolated = analyze_relative_strength(one_word_target, one_word_bench, config=config)
    assert isolated["one_word_days_count"] == 1
    assert isolated["rs_metrics"]["rs_new_high_60d"] is True
    assert isolated["rs_metrics"]["rs_early_new_high_today"] is False
    assert isolated["rs_metrics"]["first_rs_early_high_date"] is None
    assert isolated["rs_metrics"]["rs_early_recent"] is False


# ---------------------------------------------------------------------------
# 6. Stage buckets
# ---------------------------------------------------------------------------


def test_early_vs_extended_leader_buckets(config: dict[str, Any]) -> None:
    target, bench, _ = _strong_pair()
    early = analyze_relative_strength(target, bench, config=config)
    assert early["above_ma20"] is True
    assert early["bias_ma20"] < 0.12
    assert early["satisfied_dims_count"] >= 3
    assert early["rs_stage"] == "RS_EARLY_LEADER"
    assert early["rs_stage_cn"] == "早鸟领涨·重点关注"

    ext_target, ext_bench, _ = _extended_pair()
    extended = analyze_relative_strength(ext_target, ext_bench, config=config)
    assert extended["bias_ma20"] >= 0.12
    assert extended["satisfied_dims_count"] >= 3
    assert extended["rs_stage"] == "RS_EXTENDED_LEADER"
    assert extended["rs_stage_cn"] == "主升透支·严禁追高"

    lag_target, lag_bench, _ = _laggard_pair()
    laggard = analyze_relative_strength(lag_target, lag_bench, config=config)
    assert laggard["rs_stage"] == "RS_LAGGARD"
    assert laggard["rs_stage_cn"] == "弱于基准"

    strong_scores = {
        "dim1_downside_resilience": 70.0,
        "dim2_lead_speed": 70.0,
        "dim3_upside_elasticity": 70.0,
        "dim4_rs_structure": 50.0,
    }
    # Bias boundary: 0.12 is already extended, below 0.12 is early.
    assert (
        classify_stage(
            dim_scores=strong_scores,
            satisfied_dims_count=3,
            weighted_base_score=70.0,
            above_ma20=True,
            bias_ma20=0.119,
            early_high_recent=False,
            is_sector=False,
            low_activity=False,
            config=config,
        )
        == "RS_EARLY_LEADER"
    )
    assert (
        classify_stage(
            dim_scores=strong_scores,
            satisfied_dims_count=3,
            weighted_base_score=70.0,
            above_ma20=True,
            bias_ma20=0.12,
            early_high_recent=False,
            is_sector=False,
            low_activity=False,
            config=config,
        )
        == "RS_EXTENDED_LEADER"
    )
    # 2/4 dims + recent early high is enough for early leader.
    two_scores = {
        "dim1_downside_resilience": 70.0,
        "dim2_lead_speed": 70.0,
        "dim3_upside_elasticity": 50.0,
        "dim4_rs_structure": 50.0,
    }
    assert (
        classify_stage(
            dim_scores=two_scores,
            satisfied_dims_count=2,
            weighted_base_score=60.0,
            above_ma20=True,
            bias_ma20=0.05,
            early_high_recent=True,
            is_sector=False,
            low_activity=False,
            config=config,
        )
        == "RS_EARLY_LEADER"
    )
    assert (
        classify_stage(
            dim_scores=two_scores,
            satisfied_dims_count=2,
            weighted_base_score=60.0,
            above_ma20=True,
            bias_ma20=0.05,
            early_high_recent=False,
            is_sector=False,
            low_activity=False,
            config=config,
        )
        == "RS_NEUTRAL"
    )
    # Below MA20 with dim1 or dim2 passing -> left-side resilient.
    assert (
        classify_stage(
            dim_scores={
                "dim1_downside_resilience": 70.0,
                "dim2_lead_speed": 40.0,
                "dim3_upside_elasticity": 40.0,
                "dim4_rs_structure": 40.0,
            },
            satisfied_dims_count=1,
            weighted_base_score=45.0,
            above_ma20=False,
            bias_ma20=-0.02,
            early_high_recent=False,
            is_sector=False,
            low_activity=False,
            config=config,
        )
        == "RS_LEFT_SIDE_RESILIENT"
    )


# ---------------------------------------------------------------------------
# 7. Peer ranking
# ---------------------------------------------------------------------------


def test_rank_peer_group_percentiles() -> None:
    ranked = rank_peer_group(
        [
            {"symbol": "A", "composite_score": 50.0},
            {"symbol": "B", "composite_score": 90.0},
            {"symbol": "C", "composite_score": 30.0},
            {"symbol": "D", "composite_score": 70.0},
        ]
    )
    by_symbol = {row["symbol"]: row for row in ranked}
    assert by_symbol["B"]["peer_rank"] == 1
    assert by_symbol["B"]["peer_percentile"] == 100.0
    assert by_symbol["D"]["peer_rank"] == 2
    assert by_symbol["A"]["peer_rank"] == 3
    assert by_symbol["C"]["peer_rank"] == 4
    assert by_symbol["C"]["peer_percentile"] == 0.0
    assert [row["symbol"] for row in ranked] == ["B", "D", "A", "C"]

    ties = rank_peer_group(
        [
            {"symbol": "X", "composite_score": 80.0},
            {"symbol": "Y", "composite_score": 80.0},
            {"symbol": "Z", "composite_score": 60.0},
        ]
    )
    by_symbol = {row["symbol"]: row for row in ties}
    assert by_symbol["X"]["peer_rank"] == 1
    assert by_symbol["Y"]["peer_rank"] == 1
    assert by_symbol["Z"]["peer_rank"] == 3
    assert by_symbol["X"]["peer_percentile"] == by_symbol["Y"]["peer_percentile"]


# ---------------------------------------------------------------------------
# 8. Dual-layer combination (red line #10)
# ---------------------------------------------------------------------------


def test_combine_sector_and_stock_rs_labels(config: dict[str, Any]) -> None:
    cases = [
        (
            _mock_result(80.0, "RS_EARLY_LEADER"),
            _mock_result(75.0, "RS_EARLY_LEADER"),
            _mock_result(70.0, "RS_EARLY_LEADER"),
            "DUAL_STRONG_RESONANCE",
        ),
        (
            _mock_result(70.0, "RS_EARLY_LEADER"),
            _mock_result(55.0, "RS_NEUTRAL"),
            _mock_result(40.0, "RS_LAGGARD"),
            "INDEPENDENT_STRONG_IN_WEAK_SECTOR",
        ),
        (
            _mock_result(45.0, "RS_LAGGARD"),
            _mock_result(40.0, "RS_LAGGARD"),
            _mock_result(70.0, "RS_EARLY_LEADER"),
            "LAGGARD_IN_STRONG_SECTOR",
        ),
        (
            _mock_result(40.0, "RS_LAGGARD"),
            _mock_result(40.0, "RS_LAGGARD"),
            _mock_result(40.0, "RS_LAGGARD"),
            "DUAL_WEAK",
        ),
        (
            _mock_result(55.0, "RS_NEUTRAL"),
            _mock_result(55.0, "RS_NEUTRAL"),
            _mock_result(55.0, "RS_NEUTRAL"),
            "NEUTRAL",
        ),
    ]
    for stock_market, stock_sector, sector_market, expected in cases:
        combo = combine_sector_and_stock_rs(stock_market, stock_sector, sector_market, config)
        assert combo["label"] == expected
        assert combo["label_cn"] == config["dual_layer_labels"][expected]
        assert combo["rationale_cn"]


def test_combine_neutral_band_40_to_50_not_dual_weak(
    config: dict[str, Any],
) -> None:
    # Stock 43.50, sector 40.64, stock-vs-sector 60.14, all neutral.
    combo = combine_sector_and_stock_rs(
        _mock_result(43.50, "RS_NEUTRAL"),
        _mock_result(60.14, "RS_NEUTRAL"),
        _mock_result(40.64, "RS_NEUTRAL"),
        config,
    )
    assert combo["label"] == "NEUTRAL"
    assert combo["label_cn"] == "中性观察"
    assert combo["flags"]["sector_weak"] is False
    assert combo["flags"]["stock_vs_market_weak"] is False

    # Just inside the 40-50 band on both layers -> still neutral.
    combo_mid = combine_sector_and_stock_rs(
        _mock_result(49.9, "RS_NEUTRAL"),
        _mock_result(49.9, "RS_NEUTRAL"),
        _mock_result(40.0, "RS_NEUTRAL"),
        config,
    )
    assert combo_mid["label"] == "NEUTRAL"

    # Below 40 on both layers -> dual weak.
    combo_low = combine_sector_and_stock_rs(
        _mock_result(39.9, "RS_NEUTRAL"),
        _mock_result(55.0, "RS_NEUTRAL"),
        _mock_result(39.9, "RS_NEUTRAL"),
        config,
    )
    assert combo_low["label"] == "DUAL_WEAK"
    assert combo_low["label_cn"] == "板块与个股双弱"

    # RS_LAGGARD stage stays weak regardless of score band.
    combo_stage = combine_sector_and_stock_rs(
        _mock_result(45.0, "RS_LAGGARD"),
        _mock_result(40.0, "RS_LAGGARD"),
        _mock_result(70.0, "RS_EARLY_LEADER"),
        config,
    )
    assert combo_stage["label"] == "LAGGARD_IN_STRONG_SECTOR"

    # DEFENSIVE_NO_ELASTICITY cannot count as a strong layer.
    combo_def = combine_sector_and_stock_rs(
        _mock_result(62.0, "DEFENSIVE_NO_ELASTICITY"),
        _mock_result(55.0, "RS_NEUTRAL"),
        _mock_result(40.64, "RS_NEUTRAL"),
        config,
    )
    assert combo_def["flags"]["stock_vs_market_strong"] is False
    assert combo_def["label"] == "NEUTRAL"

    # Threshold is read from config (externally adjustable).
    custom = copy.deepcopy(config)
    custom["dual_layer_weak_threshold"] = 35.0
    combo_custom = combine_sector_and_stock_rs(
        _mock_result(37.0, "RS_NEUTRAL"),
        _mock_result(55.0, "RS_NEUTRAL"),
        _mock_result(37.0, "RS_NEUTRAL"),
        custom,
    )
    assert combo_custom["flags"]["sector_weak"] is False
    assert combo_custom["label"] != "DUAL_WEAK"


def test_redline10_stock_rejects_non_hfq_and_sector_accepts_index(
    config: dict[str, Any],
) -> None:
    target, bench, dates = _strong_pair()
    target_closes = [float(b["close"]) for b in target]
    bench_closes = [float(b["close"]) for b in bench]

    # Stock with no basis marker is rejected (fail closed).
    with pytest.raises(ValueError, match="STOCK_HFQ_PRICE_BASIS_MISSING"):
        analyze_relative_strength(
            _make_bars(dates, target_closes, price_basis=None),
            _make_bars(dates, bench_closes, price_basis="UNADJUSTED"),
            config=config,
        )
    # Stock with unadjusted / forward-adjusted markers is rejected.
    for bad in ("UNADJUSTED", "RAW", "QFQ", "DAY", "不复权", "前复权"):
        with pytest.raises(ValueError, match="STOCK_HFQ_PRICE_BASIS_REQUIRED"):
            analyze_relative_strength(
                _make_bars(dates, target_closes, price_basis=bad),
                _make_bars(dates, bench_closes, price_basis="UNADJUSTED"),
                config=config,
            )
    # Explicit price_basis argument overrides bar metadata.
    with pytest.raises(ValueError, match="STOCK_HFQ_PRICE_BASIS_REQUIRED"):
        analyze_relative_strength(
            target,
            bench,
            config=config,
            price_basis="RAW",
        )
    # HFQ stock bars succeed; benchmark index daily bars are accepted.
    ok = analyze_relative_strength(target, bench, config=config, price_basis="HFQ")
    assert ok["price_basis"] == "HFQ"
    assert ok["insufficient_data"] is False

    # Sector index daily lines are accepted without HFQ.
    sector = analyze_relative_strength(
        _make_bars(dates, target_closes, price_basis="UNADJUSTED"),
        _make_bars(dates, bench_closes, price_basis="UNADJUSTED"),
        config=config,
        is_sector=True,
        symbol="880703",
        name="人形机器人",
    )
    assert sector["price_basis"] == "SECTOR_INDEX_DIRECT"
    assert sector["is_sector"] is True
    assert sector["insufficient_data"] is False

    assert (
        validate_price_basis(
            _make_bars(dates, target_closes, price_basis="HFQ"),
            is_sector=False,
            config=config,
        )
        == "HFQ"
    )
    assert (
        validate_price_basis(
            _make_bars(dates, target_closes, price_basis=None),
            is_sector=True,
            config=config,
        )
        == "SECTOR_INDEX_DIRECT"
    )
    assert config["dual_layer_weak_threshold"] == 40.0


# ---------------------------------------------------------------------------
# 9-11. Offline / deterministic / zero-banned-word engine contracts
# (runner CLI and HTML report live outside the backend PR-B3-3 scope)
# ---------------------------------------------------------------------------


def test_offline_zero_network_reproducible(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
) -> None:
    def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network call attempted in offline engine")

    monkeypatch.setattr(urllib.request, "urlopen", _forbidden)
    target, bench, dates = _strong_pair()
    first = analyze_relative_strength(target, bench, config=config, symbol="002472.SZ", name="样本")
    second = analyze_relative_strength(
        copy.deepcopy(target),
        copy.deepcopy(bench),
        config=config,
        symbol="002472.SZ",
        name="样本",
    )
    assert json.dumps(first, sort_keys=True, ensure_ascii=False) == json.dumps(
        second, sort_keys=True, ensure_ascii=False
    )
    truncated = analyze_relative_strength(
        target, bench, as_of=dates[120], config=config, symbol="002472.SZ"
    )
    assert truncated["as_of"] == dates[120]
    assert truncated["bars_aligned"] == 121
    ranked_a = rank_peer_group(
        [{"symbol": "002472.SZ", "composite_score": first["composite_score"]}]
    )
    ranked_b = rank_peer_group(
        [{"symbol": "002472.SZ", "composite_score": second["composite_score"]}]
    )
    assert ranked_a == ranked_b

    source = Path(rs_engine.__file__).read_text(encoding="utf-8")
    for token in ("urllib", "requests", "socket", "sqlite3", "http://", "https://"):
        assert token not in source, token


def test_outputs_chinese_labels_zero_external_links_and_banned_phrases(
    config: dict[str, Any],
) -> None:
    target, bench, _ = _strong_pair()
    result = analyze_relative_strength(
        target, bench, config=config, symbol="002472.SZ", name="样本"
    )
    assert result["rs_stage_cn"] in config["stage_labels"].values()
    assert result["resonance"]["confidence_cn"]
    for label in (
        *config["stage_labels"].values(),
        *config["dual_layer_labels"].values(),
    ):
        assert any("\u4e00" <= ch <= "\u9fff" for ch in str(label))
    combo = combine_sector_and_stock_rs(
        _mock_result(80.0, "RS_EARLY_LEADER"),
        _mock_result(75.0, "RS_EARLY_LEADER"),
        _mock_result(70.0, "RS_EARLY_LEADER"),
        config,
    )
    assert combo["label_cn"] == "强板块里的强龙头·双强共振"
    blob = json.dumps({"result": result, "combo": combo}, ensure_ascii=False)
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in blob, phrase
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["live_execution_blocked"] is True
    assert result["broker_connected"] is False


def test_public_api_offline_zero_network_and_default_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network call attempted in offline API")

    monkeypatch.setattr(urllib.request, "urlopen", _forbidden)
    cfg = load_relative_strength_config()
    assert cfg["status"] == "PROPOSED"
    assert rs_engine.DEFAULT_CONFIG_PATH == CONFIG_PATH
    target, bench, _ = _strong_pair()
    first = analyze_relative_strength(target, bench, symbol="600309.SH")
    second = analyze_relative_strength(target, bench, symbol="600309.SH")
    assert first == second
    assert first["price_basis"] == "HFQ"
    assert first["composite_score"] > 0.0
    assert first["governance"]["status"] == "PROPOSED"


def test_zero_banned_actor_phrases_in_relative_strength_source_and_outputs(
    config: dict[str, Any],
) -> None:
    source_files = [
        p for p in PACKAGE_DIR.rglob("*") if p.is_file() and p.suffix in {".py", ".json"}
    ]
    assert source_files
    for path in source_files:
        text = path.read_text(encoding="utf-8")
        for phrase in BANNED_ACTOR_PHRASES:
            assert phrase not in text, f"{phrase} leaked in {path.name}"

    target, bench, _ = _strong_pair()
    result = analyze_relative_strength(target, bench, config=config)
    blob = json.dumps(result, ensure_ascii=False)
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in blob, phrase


# ---------------------------------------------------------------------------
# 12. Read-only 1-line relative strength summary in the isolated card
# ---------------------------------------------------------------------------


def _rs_payload() -> dict[str, Any]:
    return {
        "schema": "idea008.relative-strength-rules@0.1",
        "as_of_date": "2026-12-23",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "live_execution_blocked": True,
        "user_targets": [
            {
                "symbol": "600309.SH",
                "name": "万华化学",
                "market_only": {
                    "composite_score": 84.54,
                    "satisfied_dims_count": 3,
                    "rs_stage": "RS_EARLY_LEADER",
                    "rs_stage_cn": "早鸟领涨·重点关注",
                    "resonance": {"confidence_cn": "三维度共振（较高置信）"},
                    "rs_metrics": {"first_rs_early_high_date": "2026-10-22"},
                },
                "primary_dual_layer": {
                    "label": "DUAL_STRONG_RESONANCE",
                    "label_cn": "强板块里的强龙头·双强共振",
                },
                "sector_layers": [
                    {
                        "sector_name": "机械设备",
                        "sector_vs_market": {"composite_score": 70.0},
                        "stock_vs_sector": {
                            "composite_score": 93.75,
                            "satisfied_dims_count": 3,
                            "rs_stage_cn": "早鸟领涨·重点关注",
                            "rs_metrics": {"first_rs_early_high_date": "2026-10-22"},
                        },
                    }
                ],
            },
            {
                "symbol": "159792.SZ",
                "name": "港股通互联网基金（富国）",
                "market_only": {
                    "composite_score": 40.81,
                    "satisfied_dims_count": 1,
                    "rs_stage": "RS_NEUTRAL",
                    "rs_stage_cn": "相对均衡",
                    "resonance": {"confidence_cn": "单维孤证（低置信）"},
                    "rs_metrics": {},
                },
                "primary_dual_layer": {},
                "sector_layers": [],
            },
        ],
    }


def _mini_wyckoff_entry(
    symbol: str,
    *,
    state: str = "EQUILIBRIUM",
    hard_dir: str = "NEUTRAL",
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "asset_kind": "STOCK",
        "hard_supply": {"direction": hard_dir, "deadband_brief_cn": "硬供需摘要"},
        "analysis": {
            "latest": {
                "as_of": "2026-12-22",
                "wyckoff_state": state,
                "position": {"position": 1, "label": "位置 1"},
                "side_code": "TREND_CONTINUATION",
                "side_label": "TREND_CONTINUATION",
                "vpa": {"code": "X", "label": "测试量价", "bar_direction": "UP"},
                "vap": {"disclaimer": wa.VAP_DISCLAIMER},
                "risk": {},
                "events_today": [],
                "sot": {},
                "retrace_50": {},
                "spring": {},
                "crisis": {},
            }
        },
    }


def test_relative_strength_summary_resolver_and_card_mounting() -> None:
    missing = resolve_relative_strength_summary(None, "600309.SH")
    assert missing["status"] == "UNKNOWN"
    assert missing["line_cn"] == RELATIVE_STRENGTH_UNKNOWN_LINE_CN
    assert missing["line_cn"] == "相对强弱：未知（待同步或非覆盖标的）"
    assert missing["market_score"] is None
    assert missing["sector_highlights"] == []
    assert missing["authority"] is False
    assert missing["broker_connected"] is False

    empty = resolve_relative_strength_summary({"user_targets": []}, "600309.SH")
    assert empty["status"] == "UNKNOWN"
    assert empty["reason"] == "IDEA008_RELATIVE_STRENGTH_SYMBOL_NOT_COVERED"
    assert empty["line_cn"] == RELATIVE_STRENGTH_UNKNOWN_LINE_CN

    payload = _rs_payload()
    summary = resolve_relative_strength_summary(payload, "600309.SH")
    assert summary["status"] == "LOADED"
    assert summary["market_score"] == pytest.approx(84.54)
    assert summary["market_dims"] == 3
    assert summary["dual_layer_label"] == "DUAL_STRONG_RESONANCE"
    assert summary["dual_layer_label_cn"] == "强板块里的强龙头·双强共振"
    assert summary["sector_highlights"][0]["sector_name"] == "机械设备"
    assert summary["sector_highlights"][0]["stock_vs_sector_score"] == pytest.approx(93.75)
    assert summary["first_rs_early_high_date"] == "2026-10-22"
    expected_one_line = (
        "早鸟领涨·重点关注（强板块里的强龙头·双强共振）｜"
        "对全A 84.54（3/4） · 对机械设备 93.75（3/4）｜首次提前新高 2026-10-22"
    )
    assert summary["one_line_cn"] == expected_one_line
    assert summary["line_cn"] == f"相对强弱：{expected_one_line}"
    assert "\n" not in summary["line_cn"]

    market_only = resolve_relative_strength_summary(payload, "159792.SZ")
    assert market_only["status"] == "LOADED"
    assert market_only["dual_layer_label"] is None
    assert market_only["dual_layer_label_cn"] == "仅市场对照"
    assert market_only["one_line_cn"] == "相对均衡（仅市场对照）｜对全A 40.81（1/4）"

    not_covered = resolve_relative_strength_summary(payload, "002472.SZ")
    assert not_covered["status"] == "UNKNOWN"
    assert not_covered["line_cn"] == RELATIVE_STRENGTH_UNKNOWN_LINE_CN

    assert normalize_relative_strength_summary(None)["line_cn"] == (
        RELATIVE_STRENGTH_UNKNOWN_LINE_CN
    )

    ws = resolve_wyckoff_supply({"user_symbols": [_mini_wyckoff_entry("600309.SH")]}, "600309.SH")
    card_default = build_wyckoff_supply_card(
        ws,
        trend_direction="UP",
        main_judge_note="主裁判持仓结论：健康持有；本卡不改变主裁判结论",
    )
    assert card_default["relative_strength_summary"]["status"] == "UNKNOWN"
    assert card_default["relative_strength_summary"]["line_cn"] == RELATIVE_STRENGTH_UNKNOWN_LINE_CN
    card_with_rs = build_wyckoff_supply_card(
        ws,
        trend_direction="UP",
        main_judge_note="主裁判持仓结论：健康持有；本卡不改变主裁判结论",
        relative_strength_summary=summary,
    )
    assert card_with_rs["relative_strength_summary"]["status"] == "LOADED"
    assert card_with_rs["relative_strength_summary"]["line_cn"] == summary["line_cn"]
    assert card_with_rs["dim4_direction"] == ws["direction"]
    assert card_with_rs["dim4_direction_cn"] == ws["direction_cn"]
    assert card_with_rs["boundary_note_cn"] == wa.WYCKOFF_CARD_BOUNDARY_CN
    assert card_with_rs["relative_strength_summary"]["authority"] is False
    assert card_with_rs["relative_strength_summary"]["broker_connected"] is False
    assert card_with_rs["relative_strength_summary"]["live_execution_blocked"] is True


# ---------------------------------------------------------------------------
# 13. Discipline gate isolation: main judge / S1-S6 100% zero change
# ---------------------------------------------------------------------------


def _s6(obj: dict[str, Any]) -> dict[str, Any]:
    return next(t for t in obj["triggers"] if t["id"] == "S6_FIVE_DIM_GE3_DOWN")


def _by_code(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(item["code"]): item for item in items}


def _assert_main_judge_identical(before_h: dict[str, Any], after_h: dict[str, Any]) -> None:
    for key in (
        "verdict",
        "triggered_ids",
        "suggested_trailing_stop_hfq",
        "suggested_trailing_stop_raw_ref",
        "locked_stop_price_hfq",
        "locked_stop_price_raw_ref",
        "stop_distance_pct",
        "raw_close",
        "hfq_close",
        "five_dim_observation",
    ):
        assert after_h[key] == before_h[key], key
    b_trig = {t["id"]: t for t in before_h["triggers"]}
    a_trig = {t["id"]: t for t in after_h["triggers"]}
    assert set(a_trig) == set(b_trig)
    for tid in S1_S6_IDS:
        assert tid in b_trig and tid in a_trig
        for key in ("name", "triggered", "severity", "detail"):
            assert a_trig[tid][key] == b_trig[tid][key], (tid, key)
        if tid == "S6_FIVE_DIM_GE3_DOWN":
            for key in (
                "five_dim_status",
                "five_dim_status_cn",
                "dimensions",
                "up_count",
                "down_count",
                "unknown_count",
                "dim4_name",
                "dim4_direction",
                "wyckoff_status",
                "trigger_down_count",
            ):
                assert a_trig[tid][key] == b_trig[tid][key], (tid, key)
    assert (
        before_h["wyckoff_supply_card"]["dim4_direction"]
        == (after_h["wyckoff_supply_card"]["dim4_direction"])
    )
    assert before_h["vap_support_reference"] == after_h["vap_support_reference"]
    assert before_h["risk_ruler_reference"] == after_h["risk_ruler_reference"]


def test_discipline_gate_relative_strength_summary_isolation() -> None:
    rules = gate.load_discipline_rules()
    ledger = gate.load_sample_holdings_ledger()
    v4 = _build_v4()
    d7 = _build_d7()
    d6 = _build_d6()
    d5 = _build_d5()
    market = gate.build_market_context(d7)
    sector = gate.build_sector_context(d6)
    rs_payload = _rs_payload()
    m25 = {
        "user_symbols": [
            _mini_wyckoff_entry("600309.SH", state="EQUILIBRIUM", hard_dir="NEUTRAL"),
            _mini_wyckoff_entry("002371.SZ", state="DEMAND_DOMINANT", hard_dir="DEMAND"),
            _mini_wyckoff_entry("601138.SH", state="SUPPLY_PRESSURE", hard_dir="SUPPLY"),
            _mini_wyckoff_entry("601818.SH", state="DISTRIBUTION_WATCH", hard_dir="SUPPLY"),
        ]
    }

    before = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
    )
    with_rs = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
        relative_strength_payload=rs_payload,
    )
    with_m25 = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
        wyckoff_m25_payload=m25,
    )
    with_both = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
        wyckoff_m25_payload=m25,
        relative_strength_payload=rs_payload,
    )

    # Holdings: main judge, S1-S6 and stops are 100% identical.
    before_h = _by_code(before["holdings_audit"]["holdings"])
    rs_h = _by_code(with_rs["holdings_audit"]["holdings"])
    m25_h = _by_code(with_m25["holdings_audit"]["holdings"])
    both_h = _by_code(with_both["holdings_audit"]["holdings"])
    assert set(before_h) == set(rs_h) == set(m25_h) == set(both_h)
    for code in before_h:
        _assert_main_judge_identical(before_h[code], rs_h[code])
        _assert_main_judge_identical(m25_h[code], both_h[code])
        # The summary only lives inside the isolated card.
        assert (
            before_h[code]["wyckoff_supply_card"]["relative_strength_summary"]["status"]
            == "UNKNOWN"
        )
        assert (
            before_h[code]["wyckoff_supply_card"]["relative_strength_summary"]["line_cn"]
            == RELATIVE_STRENGTH_UNKNOWN_LINE_CN
        )
        assert (
            rs_h[code]["wyckoff_supply_card"]["dim4_direction"]
            == (before_h[code]["wyckoff_supply_card"]["dim4_direction"])
        )
        assert (
            both_h[code]["wyckoff_supply_card"]["dim4_direction"]
            == (m25_h[code]["wyckoff_supply_card"]["dim4_direction"])
        )
    assert (
        rs_h["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]["status"] == "LOADED"
    )
    assert (
        "双强共振"
        in (rs_h["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]["line_cn"])
    )
    for code in ("002371.SZ", "601138.SH", "601818.SH"):
        summary = rs_h[code]["wyckoff_supply_card"]["relative_strength_summary"]
        assert summary["status"] == "UNKNOWN"
        assert summary["line_cn"] == RELATIVE_STRENGTH_UNKNOWN_LINE_CN
    assert (
        "双强共振"
        in (both_h["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]["line_cn"])
    )

    # 34-stock precheck: summary, redlines, stop plans and verdicts identical.
    before_pre = before["pre_trade_precheck"]
    rs_pre = with_rs["pre_trade_precheck"]
    both_pre = with_both["pre_trade_precheck"]
    m25_pre = with_m25["pre_trade_precheck"]
    assert rs_pre["summary"] == before_pre["summary"]
    assert both_pre["summary"] == m25_pre["summary"]
    before_rows = _by_code(before_pre["stocks"])
    rs_rows = _by_code(rs_pre["stocks"])
    both_rows = _by_code(both_pre["stocks"])
    m25_rows = _by_code(m25_pre["stocks"])
    assert set(before_rows) == set(rs_rows) == set(both_rows) == set(m25_rows)
    for code, br in before_rows.items():
        ar = rs_rows[code]
        assert [r["id"] for r in ar["redline_results"]] == REDLINE_IDS
        assert [r["id"] for r in br["redline_results"]] == REDLINE_IDS
        for key in (
            "precheck_verdict",
            "plan_verdict_default",
            "blocked_redlines",
            "redline_passed",
            "redline_results",
            "stop_plan",
            "vap_support_reference",
            "risk_ruler_reference",
        ):
            assert ar[key] == br[key], (code, key)
        assert (
            ar["wyckoff_supply_card"]["dim4_direction"]
            == (br["wyckoff_supply_card"]["dim4_direction"])
        )
        assert (
            both_rows[code]["wyckoff_supply_card"]["dim4_direction"]
            == (m25_rows[code]["wyckoff_supply_card"]["dim4_direction"])
        )
        for key in ("precheck_verdict", "plan_verdict_default", "redline_results", "stop_plan"):
            assert both_rows[code][key] == m25_rows[code][key], (code, key)
    assert (
        rs_rows["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]["status"]
        == "LOADED"
    )
    assert (
        rs_rows["002371.SZ"]["wyckoff_supply_card"]["relative_strength_summary"]["status"]
        == "UNKNOWN"
    )

    # Detailed pre-trade plan: main judge fields identical.
    stock_600309 = gate.normalize_stock(v4["stocks"]["600309.SH"])
    plan_before = gate.evaluate_pre_trade_plan(_base_plan(), rules, stock_600309, GOOD_MARKET, None)
    plan_rs = gate.evaluate_pre_trade_plan(
        _base_plan(),
        rules,
        stock_600309,
        GOOD_MARKET,
        None,
        relative_strength_payload=rs_payload,
    )
    for key in (
        "verdict",
        "redlines",
        "reasons",
        "stop_plan",
        "take_profit",
        "checklist_8",
        "macro_position_cap",
        "fear_bias_check",
        "warnings",
    ):
        assert plan_rs[key] == plan_before[key], key
    assert plan_before["wyckoff_supply_card"]["dim4_direction"] == "UNKNOWN"
    assert plan_rs["wyckoff_supply_card"]["dim4_direction"] == "UNKNOWN"
    assert plan_before["wyckoff_supply_card"]["relative_strength_summary"]["status"] == "UNKNOWN"
    assert plan_rs["wyckoff_supply_card"]["relative_strength_summary"]["status"] == "LOADED"

    # Missing stock record still degrades cleanly and keeps verdict.
    missing_before = gate.evaluate_pre_trade_plan(
        _base_plan(code="999999.SH"), rules, None, GOOD_MARKET, None
    )
    missing_rs = gate.evaluate_pre_trade_plan(
        _base_plan(code="999999.SH"),
        rules,
        None,
        GOOD_MARKET,
        None,
        relative_strength_payload=rs_payload,
    )
    assert missing_rs["verdict"] == missing_before["verdict"]
    assert missing_rs["redlines"] == missing_before["redlines"]
    assert missing_rs["wyckoff_supply_card"]["relative_strength_summary"]["status"] == "UNKNOWN"
    assert (
        missing_rs["wyckoff_supply_card"]["relative_strength_summary"]["line_cn"]
        == RELATIVE_STRENGTH_UNKNOWN_LINE_CN
    )

    # Batch precheck with by_symbol entry mapping matches payload mode.
    batch_before = gate.batch_preline_34(v4, rules, market, sector, None)
    batch_payload = gate.batch_preline_34(
        v4,
        rules,
        market,
        sector,
        None,
        relative_strength_payload=rs_payload,
    )
    batch_by_symbol = gate.batch_preline_34(
        v4,
        rules,
        market,
        sector,
        None,
        relative_strength_by_symbol={"600309.SH": rs_payload["user_targets"][0]},
    )
    batch_prebuilt = gate.batch_preline_34(
        v4,
        rules,
        market,
        sector,
        None,
        relative_strength_by_symbol={
            "600309.SH": resolve_relative_strength_summary(rs_payload, "600309.SH")
        },
    )
    assert batch_payload["summary"] == batch_before["summary"]
    assert batch_by_symbol["summary"] == batch_before["summary"]
    assert batch_prebuilt["summary"] == batch_before["summary"]
    payload_rows = _by_code(batch_payload["stocks"])
    symbol_rows = _by_code(batch_by_symbol["stocks"])
    prebuilt_rows = _by_code(batch_prebuilt["stocks"])
    assert (
        payload_rows["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]
        == symbol_rows["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]
    )
    assert (
        payload_rows["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]
        == prebuilt_rows["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]
    )
    for code, br in _by_code(batch_before["stocks"]).items():
        assert payload_rows[code]["precheck_verdict"] == br["precheck_verdict"]
        assert payload_rows[code]["redline_results"] == br["redline_results"]
        assert payload_rows[code]["stop_plan"] == br["stop_plan"]

    # audit_holdings_post_close direct call with relative_strength_by_symbol.
    holdings_before = gate.audit_holdings_post_close(ledger, v4, rules, market, sector)
    holdings_rs = gate.audit_holdings_post_close(
        ledger,
        v4,
        rules,
        market,
        sector,
        relative_strength_by_symbol={
            "600309.SH": resolve_relative_strength_summary(rs_payload, "600309.SH")
        },
    )
    hb = _by_code(holdings_before["holdings"])
    hr = _by_code(holdings_rs["holdings"])
    for code in hb:
        _assert_main_judge_identical(hb[code], hr[code])
    assert hr["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"]["status"] == "LOADED"
    assert (
        hr["002371.SZ"]["wyckoff_supply_card"]["relative_strength_summary"]["status"] == "UNKNOWN"
    )

    # Governance flags stay intact on every card summary.
    for summary in (
        hr["600309.SH"]["wyckoff_supply_card"]["relative_strength_summary"],
        hr["002371.SZ"]["wyckoff_supply_card"]["relative_strength_summary"],
    ):
        assert summary["authority"] is False
        assert summary["investment_value"] == "UNKNOWN"
        assert summary["live_execution_blocked"] is True
        assert summary["broker_connected"] is False
        assert summary["governance"]["status"] == "PROPOSED"

    # Zero banned phrases across the whole workbench blob.
    blob = json.dumps(with_both, ensure_ascii=False)
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in blob, phrase


def test_public_exports_include_relative_strength() -> None:
    from trading_system import research_audit

    for name in (
        "RELATIVE_STRENGTH_UNKNOWN_LINE_CN",
        "normalize_relative_strength_summary",
        "resolve_relative_strength_summary",
    ):
        assert hasattr(research_audit, name), name
    for name in (
        "DEFAULT_RELATIVE_STRENGTH_RULES_PATH",
        "analyze_relative_strength",
        "classify_stage",
        "combine_sector_and_stock_rs",
        "compute_composite",
        "is_low_activity_stock",
        "load_relative_strength_config",
        "rank_peer_group",
        "validate_price_basis",
        "validate_relative_strength_config",
    ):
        assert hasattr(supply_demand, name), name
    assert wa.build_wyckoff_supply_card is not None
