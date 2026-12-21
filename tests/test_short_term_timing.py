from __future__ import annotations

import copy
import json
import math
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.short_term import (
    AUTHORITY,
    DISCLAIMER_CN,
    INVESTMENT_VALUE,
    LIVE_EXECUTION_BLOCKED,
    PARAM_STATUS,
    STATUS,
    ChanAnalyzer,
    DailySentimentInput,
    ShortTermBar,
    analyze_chan_structure,
    calc_atr,
    calc_bias,
    calc_boll,
    calc_kdj,
    calc_macd,
    calc_obv,
    calc_rsi,
    calc_vol_ratio,
    compute_indicator_series,
    evaluate_sentiment_cycle,
    evaluate_stock_timing,
    is_one_word_limit_lock,
    load_runtime_rules,
    load_short_term_rules,
    parse_bars,
    scan_timing_signals,
    tdx_cross,
    tdx_ema,
    tdx_hhv,
    tdx_llv,
    tdx_ma,
    tdx_ref,
    tdx_sma,
    tdx_std,
    validate_short_term_rules,
)


def _dates(count: int) -> list[str]:
    start = date(2025, 1, 1)
    return [(start + timedelta(days=offset)).isoformat() for offset in range(count)]


def _bar(
    trade_date: str,
    open_price: float,
    high: float,
    low: float,
    close: float,
    volume: float = 1000.0,
) -> ShortTermBar:
    return ShortTermBar(
        trade_date=trade_date,
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=volume,
    )


def _bars_from_closes(
    closes: Sequence[float],
    *,
    volumes: Sequence[float] | None = None,
    opens: Sequence[float] | None = None,
    highs: Sequence[float] | None = None,
    lows: Sequence[float] | None = None,
    band: float = 0.2,
) -> list[ShortTermBar]:
    dates = _dates(len(closes))
    volume_values = list(volumes) if volumes is not None else [1000.0] * len(closes)
    result: list[ShortTermBar] = []
    for index, close in enumerate(closes):
        open_price = (
            opens[index] if opens is not None else (closes[index - 1] if index > 0 else close)
        )
        high = highs[index] if highs is not None else max(open_price, close) + band
        low = lows[index] if lows is not None else min(open_price, close) - band
        result.append(
            _bar(
                dates[index],
                open_price,
                high,
                low,
                close,
                volume_values[index],
            )
        )
    return result


def _signal_ids(bars: Sequence[ShortTermBar]) -> set[str]:
    return {str(item["signal_id"]) for item in scan_timing_signals(bars)}


def _chan_bars(
    targets: Sequence[float],
    *,
    steps: int | Sequence[int] = 8,
    warm: int = 30,
    initial: float = 10.0,
) -> list[ShortTermBar]:
    closes = [initial] * warm
    step_counts = [steps] * len(targets) if isinstance(steps, int) else list(steps)
    assert len(step_counts) == len(targets)
    for target, step_count in zip(targets, step_counts, strict=True):
        start = closes[-1]
        for offset in range(1, step_count + 1):
            closes.append(start + (target - start) * offset / step_count)
    dates = _dates(len(closes))
    return [
        _bar(dates[index], close - 0.02, close + 0.1, close - 0.1, close)
        for index, close in enumerate(closes)
    ]


def _mirror_bars(bars: Sequence[ShortTermBar], pivot: float = 25.0) -> list[ShortTermBar]:
    return [
        ShortTermBar(
            trade_date=bar.trade_date,
            open=pivot - bar.open,
            high=pivot - bar.low,
            low=pivot - bar.high,
            close=pivot - bar.close,
            volume=bar.volume,
        )
        for bar in bars
    ]


def _segmented_bars(
    start: float, segments: Sequence[tuple[float, int]], band: float = 0.1
) -> list[ShortTermBar]:
    closes = [start]
    for target, count in segments:
        segment_start = closes[-1]
        for offset in range(1, count + 1):
            closes.append(segment_start + (target - segment_start) * offset / count)
    dates = _dates(len(closes))
    return [
        _bar(dates[index], close - 0.02, close + band, close - band, close)
        for index, close in enumerate(closes)
    ]


def _b1_b2_scenario() -> list[ShortTermBar]:
    targets = [
        12,
        9,
        11.8,
        9.2,
        11.5,
        7,
        10.5,
        7.5,
        12,
        10,
        11.5,
        9.8,
        10.8,
        10.2,
        11.5,
        11.0,
    ]
    steps = [7, 8, 8, 8, 8, 8, 8, 12, 8, 8, 8, 5, 8, 8, 8, 5]
    return _chan_bars(targets, steps=steps)


def _b3_scenario() -> list[ShortTermBar]:
    targets = [
        12,
        9,
        11.8,
        9.2,
        11.5,
        7,
        10.5,
        7.5,
        12,
        10,
        11.6,
        10.3,
        13.5,
        12,
        13,
        12.8,
    ]
    steps = [7, 8, 8, 8, 8, 8, 8, 12, 8, 8, 8, 8, 8, 8, 8, 5]
    return _chan_bars(targets, steps=steps)


def test_load_short_term_rules_has_governance_and_required_sections() -> None:
    rules = load_short_term_rules()
    assert rules["schema"] == "ts.short_term_rules@1.0"
    assert rules["status"] == "PROPOSED"
    assert rules["authority"] is False
    assert rules["investment_value"] == "UNKNOWN"
    assert rules["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert rules["live_execution_blocked"] is True
    assert set(rules["sentiment_rules"]["metric_weights"]) == {
        "seal_rate",
        "broken_rate",
        "limit_ratio",
        "max_streak",
        "prev_limit_up_avg_return_pct",
    }
    assert set(rules["chan_params"]) >= {
        "min_bi_bars",
        "strict_bi",
        "divergence_area_ratio",
    }
    assert rules["tdx_indicator_params"]["macd_fast"] == 12
    assert rules["tdx_indicator_params"]["limit_lock_eps"] == 1e-6


def test_load_short_term_rules_rejects_tampered_json_file(tmp_path: Path) -> None:
    rules = copy.deepcopy(load_short_term_rules())
    rules["status"] = "APPROVED"
    bad_path = tmp_path / "bad_short_term_rules.json"
    bad_path.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="status"):
        load_short_term_rules(bad_path)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("schema", "ts.short_term_rules@9.9"),
        ("status", "APPROVED"),
        ("authority", True),
        ("investment_value", "POSITIVE"),
        ("param_status", "CALIBRATED"),
        ("live_execution_blocked", False),
    ],
)
def test_validate_rules_rejects_governance_tampering(field: str, bad_value: object) -> None:
    rules = copy.deepcopy(load_short_term_rules())
    rules[field] = bad_value
    with pytest.raises(ValueError):
        validate_short_term_rules(rules)


def test_runtime_overrides_cannot_tamper_with_governance() -> None:
    tampered = {
        "status": "APPROVED",
        "authority": True,
        "investment_value": "POSITIVE",
        "param_status": "CALIBRATED",
        "live_execution_blocked": False,
    }
    with pytest.raises(ValueError, match="cannot override governance"):
        load_runtime_rules(tampered)
    valid = load_runtime_rules(load_short_term_rules())
    assert valid["status"] == "PROPOSED"
    assert valid["authority"] is False
    assert valid["investment_value"] == "UNKNOWN"
    assert valid["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert valid["live_execution_blocked"] is True


def test_runtime_overrides_accept_allowlisted_parameters_and_reject_unknown() -> None:
    runtime = load_runtime_rules({"signal_params": {"swing_window": 4}})
    assert runtime["signal_params"]["swing_window"] == 4
    with pytest.raises(ValueError):
        load_runtime_rules({"signal_params": {"made_up": 1}})
    with pytest.raises(ValueError):
        load_runtime_rules({"status": {"nested": True}})


def test_tdx_ref_ma_hhv_llv_and_population_std() -> None:
    assert tdx_ref([1.0, 2.0, 3.0], 1) == [None, 1.0, 2.0]
    assert tdx_ref([1.0, None, 3.0], 1) == [None, 1.0, None]
    assert tdx_ma([1.0, 2.0, 3.0, 4.0], 2) == [None, 1.5, 2.5, 3.5]
    assert tdx_hhv([1.0, 3.0, 2.0], 2) == [None, 3.0, 3.0]
    assert tdx_llv([1.0, 3.0, 2.0], 2) == [None, 1.0, 2.0]
    std = tdx_std([1.0, 2.0, 3.0], 3)
    assert std[0] is None
    assert std[2] == pytest.approx(math.sqrt(2.0 / 3.0))


def test_tdx_ema_matches_recursive_definition() -> None:
    values = tdx_ema([10.0, 20.0, 30.0], 3)
    assert values == pytest.approx([10.0, 15.0, 22.5])
    with_nan_gap = tdx_ema([10.0, None, 30.0], 3)
    assert with_nan_gap == pytest.approx([10.0, None, 20.0])


def test_tdx_sma_matches_recursive_weighted_definition() -> None:
    values = tdx_sma([10.0, 20.0, 30.0], 3, 1)
    expected = [10.0, 40.0 / 3.0, (30.0 + 2.0 * (40.0 / 3.0)) / 3.0]
    assert values == pytest.approx(expected)
    with pytest.raises(ValueError):
        tdx_sma([1.0], 3, 4)


def test_tdx_cross_requires_prior_below_and_current_above() -> None:
    result = tdx_cross(
        [1.0, 2.0, 1.0, 3.0, None, 4.0],
        [2.0, 1.0, 2.0, 2.0, 1.0, 5.0],
    )
    assert result == [False, True, False, True, False, False]
    with pytest.raises(ValueError):
        tdx_cross([1.0], [1.0, 2.0])


def test_tdx_ref_rejects_negative_lookahead() -> None:
    with pytest.raises(ValueError):
        tdx_ref([1.0, 2.0], -1)


def test_calc_macd_exact_small_sample() -> None:
    dif, dea, hist = calc_macd([10.0, 11.0, 12.0], fast=2, slow=3, signal=2)
    assert dif == pytest.approx([0.0, 1.0 / 6.0, 11.0 / 36.0])
    assert dea == pytest.approx([0.0, 1.0 / 9.0, 13.0 / 54.0])
    assert hist == pytest.approx([0.0, 1.0 / 9.0, 7.0 / 54.0])


def test_calc_kdj_exact_small_sample() -> None:
    k_values, d_values, j_values = calc_kdj(
        [10.0, 11.0, 12.0, 13.0],
        [8.0, 9.0, 10.0, 11.0],
        [9.0, 10.0, 11.0, 12.0],
        n=3,
        m1=3,
        m2=3,
    )
    assert k_values == [None, None, pytest.approx(75.0), pytest.approx(75.0)]
    assert d_values == [None, None, pytest.approx(75.0), pytest.approx(75.0)]
    assert j_values == [None, None, pytest.approx(75.0), pytest.approx(75.0)]


def test_calc_rsi_exact_small_sample() -> None:
    result = calc_rsi([10.0, 11.0, 10.0, 12.0], n=2)
    assert result[0] is None
    assert result[1:] == pytest.approx([100.0, 50.0, 250.0 / 3.0])
    flat = calc_rsi([10.0, 10.0, 10.0], n=2)
    assert flat == [None, None, None]


def test_calc_boll_exact_small_sample_and_bandwidth_fraction() -> None:
    upper, mid, lower, bandwidth = calc_boll([1.0, 2.0, 3.0, 4.0], n=3, k=2.0)
    std = math.sqrt(2.0 / 3.0)
    assert upper[:2] == [None, None]
    assert mid[:2] == [None, None]
    assert lower[:2] == [None, None]
    assert upper[2] == pytest.approx(2.0 + 2.0 * std)
    assert mid[2] == pytest.approx(2.0)
    assert lower[2] == pytest.approx(2.0 - 2.0 * std)
    assert bandwidth[2] == pytest.approx((4.0 * std) / 2.0)
    assert bandwidth[3] == pytest.approx((4.0 * std) / 3.0)


def test_calc_bias_exact_small_sample() -> None:
    result = calc_bias([10.0, 12.0, 11.0], n=2)
    assert result[0] is None
    assert result[1] == pytest.approx(100.0 / 11.0)
    assert result[2] == pytest.approx(-50.0 / 11.5)


def test_calc_atr_includes_gaps_and_uses_tdx_ma() -> None:
    highs = [11.0, 12.0, 13.0, 22.0]
    lows = [9.0, 10.0, 11.0, 12.0]
    closes = [10.0, 11.0, 12.0, 21.0]
    result = calc_atr(highs, lows, closes, n=2)
    assert result[:2] == [None, None]
    # TR at index 3 = max(10, |12-22|=10, |12-12|=0) = 10; prior TR = 2.
    assert result[2:] == pytest.approx([2.0, 6.0])


def test_calc_obv_tracks_direction_and_ignores_flat_close() -> None:
    result = calc_obv(
        [10.0, 11.0, 10.0, 10.0, 12.0],
        [100.0, 200.0, 300.0, 400.0, 500.0],
    )
    assert result == [0.0, 200.0, -100.0, -100.0, 400.0]


def test_calc_vol_ratio_uses_previous_n_bars_only() -> None:
    volumes = [10.0, 20.0, 30.0, 40.0, 50.0, 300.0]
    result = calc_vol_ratio(volumes, n=5)
    assert result[:5] == [None, None, None, None, None]
    assert result[5] == pytest.approx(300.0 / 30.0)
    changed = volumes.copy()
    changed[5] = 900.0
    assert calc_vol_ratio(changed, 5)[5] == pytest.approx(900.0 / 30.0)


def test_parse_bars_accepts_time_or_trade_date_and_amount() -> None:
    parsed = parse_bars(
        [
            {
                "time": "2025-01-02",
                "open": 10,
                "high": 11,
                "low": 9,
                "close": 10.5,
                "volume": 100,
                "amount": 1050,
            },
            {
                "trade_date": "2025-01-03",
                "open": 10.5,
                "high": 11.5,
                "low": 10,
                "close": 11,
                "volume": 120,
            },
        ]
    )
    assert parsed[0].trade_date == "2025-01-02"
    assert parsed[0].amount == 1050.0
    assert parsed[1].amount is None


def test_parse_bars_rejects_invalid_ohlc() -> None:
    with pytest.raises(ValueError):
        parse_bars(
            [
                {
                    "trade_date": "2025-01-02",
                    "open": 10,
                    "high": 9,
                    "low": 8,
                    "close": 9,
                    "volume": 1,
                }
            ]
        )


def test_compute_indicator_series_is_aligned_and_causal() -> None:
    closes = [10.0 + index * 0.1 + (index % 3) * 0.05 for index in range(70)]
    bars = _bars_from_closes(closes)
    payload = compute_indicator_series(bars)
    series = payload["series"]
    assert len(payload["trade_dates"]) == 70
    assert all(len(values) == 70 for values in series.values())
    latest = payload["latest"]
    assert latest["trade_date"] == bars[-1].trade_date
    assert latest["ma20"] == pytest.approx(series["ma20"][-1])
    assert latest["macd"]["hist"] == pytest.approx(series["macd_hist"][-1])
    prefix = compute_indicator_series(bars[:61])
    prefix_latest = prefix["latest"]
    assert prefix_latest["rsi6"] == pytest.approx(series["rsi6"][60])
    assert prefix_latest["boll"]["bandwidth_pct"] == pytest.approx(series["boll_bandwidth_pct"][60])


def test_one_word_limit_lock_detection() -> None:
    locked = _bar("2025-01-02", 11.0, 11.0, 11.0, 11.0, 2.0)
    normal = _bar("2025-01-02", 10.9, 11.2, 10.8, 11.0, 2000.0)
    assert is_one_word_limit_lock(locked, 1e-6) is True
    assert is_one_word_limit_lock(normal, 1e-6) is False


def test_scan_timing_signals_empty_input() -> None:
    assert scan_timing_signals([]) == []


def test_scan_timing_signals_are_strictly_prefix_invariant() -> None:
    closes = [10.0 + math.sin(index / 3.0) * 0.8 + index * 0.015 for index in range(80)]
    volumes = [1000.0 + (index % 7) * 250.0 for index in range(80)]
    bars = _bars_from_closes(closes, volumes=volumes, band=0.3)
    full = scan_timing_signals(bars)
    for end in (15, 30, 45, 60, 79):
        prefix_bars = bars[: end + 1]
        prefix_dates = {bar.trade_date for bar in prefix_bars}
        prefix = scan_timing_signals(prefix_bars)
        expected = [item for item in full if item["trade_date"] in prefix_dates]
        assert prefix == expected


def test_limit_lock_emits_warning_and_blocks_shrink_pullback() -> None:
    closes = [10.0 + index * 0.2 for index in range(30)]
    base = _bars_from_closes(closes, band=0.1)
    normal_pullback = _bar(
        "2025-01-31",
        14.9,
        15.2,
        14.8,
        15.0,
        10.0,
    )
    locked_pullback = _bar(
        "2025-01-31",
        15.0,
        15.0,
        15.0,
        15.0,
        10.0,
    )
    normal_ids = _signal_ids([*base, normal_pullback])
    assert "SHRINK_PULLBACK_SUPPORT" in normal_ids
    lock_signals = scan_timing_signals([*base, locked_pullback])
    lock_ids = {str(item["signal_id"]) for item in lock_signals}
    assert "SHRINK_PULLBACK_SUPPORT" not in lock_ids
    assert "LIMIT_LOCK_DISTORTED" in lock_ids
    warning = next(item for item in lock_signals if item["signal_id"] == "LIMIT_LOCK_DISTORTED")
    assert warning["limit_lock_distorted"] is True


def test_boll_squeeze_breakout_up_triggers() -> None:
    flat = [10.0 + (0.015 if index % 2 else -0.015) for index in range(32)]
    closes = [*flat, 10.5]
    volumes = [1000.0] * 32 + [3000.0]
    bars = _bars_from_closes(closes, volumes=volumes, band=0.03)
    signals = scan_timing_signals(bars)
    assert any(item["signal_id"] == "BOLL_SQUEEZE_BREAKOUT_UP" for item in signals)


def test_boll_squeeze_breakdown_triggers() -> None:
    flat = [10.0 + (0.015 if index % 2 else -0.015) for index in range(32)]
    closes = [*flat, 9.5]
    volumes = [1000.0] * 32 + [3000.0]
    bars = _bars_from_closes(closes, volumes=volumes, band=0.03)
    signals = scan_timing_signals(bars)
    assert any(item["signal_id"] == "BOLL_SQUEEZE_BREAKDOWN" for item in signals)


def test_high_volume_stagnation_triggers() -> None:
    closes = [10.0 + index * 0.1 for index in range(26)]
    volumes = [1000.0] * 26 + [2500.0]
    dates = _dates(27)
    bars = _bars_from_closes(closes, volumes=volumes[:26], band=0.15)
    bars.append(
        _bar(
            dates[-1],
            12.7,
            13.25,
            12.55,
            12.65,
            volumes[-1],
        )
    )
    signals = scan_timing_signals(bars)
    assert any(item["signal_id"] == "HIGH_VOL_STAGNATION" for item in signals)


def test_oversold_rsi_rebound_triggers() -> None:
    closes = [20.0 - index * 0.5 for index in range(20)]
    closes.append(closes[-1] + 0.4)
    bars = _bars_from_closes(closes)
    signals = scan_timing_signals(bars)
    assert any(item["signal_id"] == "OVERSOLD_RSI_REBOUND" for item in signals)


def test_overbought_bias_crossing_triggers() -> None:
    closes = [10.0] * 24 + [11.0]
    bars = _bars_from_closes(closes, band=0.05)
    signals = scan_timing_signals(bars)
    assert any(item["signal_id"] == "OVERBOUGHT_BIAS_WARN" for item in signals)


def test_fvg_gap_support_triggers_after_retest() -> None:
    closes = [10.0] * 20 + [10.8, 10.9, 10.85, 10.7]
    dates = _dates(len(closes))
    bars: list[ShortTermBar] = []
    for index, close in enumerate(closes[:20]):
        bars.append(_bar(dates[index], close, close + 0.1, close - 0.1, close))
    bars.append(_bar(dates[20], 10.6, 10.9, 10.5, 10.8))
    bars.append(_bar(dates[21], 10.75, 10.95, 10.7, 10.9))
    bars.append(_bar(dates[22], 10.8, 10.9, 10.65, 10.85))
    bars.append(_bar(dates[23], 10.6, 10.78, 10.45, 10.7))
    signals = scan_timing_signals(bars)
    gap_signals = [item for item in signals if item["signal_id"] == "FVG_GAP_SUPPORT"]
    assert len(gap_signals) == 1


def test_macd_bull_divergence_triggers_on_confirmed_second_low() -> None:
    bars = _segmented_bars(
        20.0,
        [(12.0, 10), (15.0, 6), (11.7, 12), (13.0, 6), (12.0, 4)],
    )
    signals = scan_timing_signals(bars)
    divergence = [item for item in signals if item["signal_id"] == "MACD_BULL_DIVERGENCE"]
    assert len(divergence) == 1
    assert divergence[0]["direction"] == "BULL"
    assert "收敛" in divergence[0]["evidence_cn"]
    event_index = next(
        index for index, bar in enumerate(bars) if bar.trade_date == divergence[0]["trade_date"]
    )
    before_confirmation = scan_timing_signals(bars[:event_index])
    assert not any(item["signal_id"] == "MACD_BULL_DIVERGENCE" for item in before_confirmation)


def test_macd_bear_divergence_triggers_on_mirrored_second_high() -> None:
    leveraged = _segmented_bars(
        20.0,
        [(12.0, 10), (15.0, 6), (11.7, 12), (13.0, 6), (12.0, 4)],
    )
    signals = scan_timing_signals(_mirror_bars(leveraged, pivot=40.0))
    divergence = [item for item in signals if item["signal_id"] == "MACD_BEAR_DIVERGENCE"]
    assert len(divergence) == 1
    assert divergence[0]["direction"] == "BEAR"


def test_signal_payload_is_json_serializable_and_has_required_fields() -> None:
    closes = [10.0] * 24 + [11.0]
    signals = scan_timing_signals(_bars_from_closes(closes, band=0.05))
    assert signals
    required = {
        "signal_id",
        "signal_cn",
        "direction",
        "category",
        "trade_date",
        "ref_price",
        "evidence_cn",
    }
    for item in signals:
        assert required <= set(item)
        assert item["direction"] in {"BULL", "BEAR", "NEUTRAL"}
    json.dumps(signals, ensure_ascii=False, allow_nan=False)


def test_chan_inclusion_merge_follows_prior_direction() -> None:
    dates = _dates(3)
    down = ChanAnalyzer()
    down.feed_bar(_bar(dates[0], 11, 12, 10, 11))
    down.feed_bar(_bar(dates[1], 10, 11, 9, 10))
    down.feed_bar(_bar(dates[2], 10, 10.5, 9.5, 10))
    assert len(down.merged_bars) == 2
    assert down.merged_bars[-1].high == pytest.approx(10.5)
    assert down.merged_bars[-1].low == pytest.approx(9.0)
    assert down.merged_bars[-1].end_date == dates[2]

    up = ChanAnalyzer()
    up.feed_bar(_bar(dates[0], 11, 12, 10, 11))
    up.feed_bar(_bar(dates[1], 12, 13, 11, 12))
    up.feed_bar(_bar(dates[2], 12, 12.5, 11.5, 12))
    assert len(up.merged_bars) == 2
    assert up.merged_bars[-1].high == pytest.approx(13.0)
    assert up.merged_bars[-1].low == pytest.approx(11.5)


def test_chan_fractal_is_confirmed_only_when_right_bar_closes() -> None:
    dates = _dates(3)
    analyzer = ChanAnalyzer()
    analyzer.feed_bar(_bar(dates[0], 9, 10, 8, 9))
    analyzer.feed_bar(_bar(dates[1], 11, 12, 10, 11))
    assert analyzer.fractals == []
    analyzer.feed_bar(_bar(dates[2], 10, 11, 9, 10))
    assert len(analyzer.fractals) == 1
    fractal = analyzer.fractals[0]
    assert fractal.kind == "TOP"
    assert fractal.price == pytest.approx(12.0)
    assert fractal.fractal_date == dates[1]
    assert fractal.confirm_date == dates[2]


def test_chan_bi_distinguishes_confirmed_and_extending_strokes() -> None:
    analyzer = ChanAnalyzer()
    for bar in _b1_b2_scenario():
        analyzer.feed_bar(bar)
    assert len(analyzer.bis) >= 3
    assert all(bi.is_sure for bi in analyzer.bis[:-1])
    assert analyzer.bis[-1].is_sure is False
    snapshot = analyzer.snapshot()
    assert snapshot["bis"][-1]["line_style"] == "dashed"
    assert snapshot["bis"][-2]["line_style"] == "solid"


def test_chan_incremental_and_batch_results_match_at_every_checkpoint() -> None:
    bars = _b1_b2_scenario()
    checkpoints = {20, 40, 70, 100, len(bars) - 1}
    analyzer = ChanAnalyzer()
    snapshots: dict[int, dict[str, Any]] = {}
    for index, bar in enumerate(bars):
        analyzer.feed_bar(bar)
        if index in checkpoints:
            snapshots[index] = analyzer.snapshot()
    for index in checkpoints:
        batch = analyze_chan_structure(bars[: index + 1])
        assert snapshots[index] == batch


def test_chan_confirmed_bi_and_bsp_history_never_repaints() -> None:
    bars = _b1_b2_scenario()
    analyzer = ChanAnalyzer()
    previous_sure_bis: list[dict[str, Any]] = []
    previous_sure_bsps: list[dict[str, Any]] = []
    for index, bar in enumerate(bars):
        analyzer.feed_bar(bar)
        if index < 30 or index % 7:
            continue
        snapshot = analyzer.snapshot()
        sure_bis = [item for item in snapshot["bis"] if item["is_sure"]]
        sure_bsps = [item for item in snapshot["bsps"] if item["is_sure"]]
        assert sure_bis[: len(previous_sure_bis)] == previous_sure_bis
        assert sure_bsps[: len(previous_sure_bsps)] == previous_sure_bsps
        previous_sure_bis = sure_bis
        previous_sure_bsps = sure_bsps
    assert previous_sure_bsps


def test_chan_zhongshu_is_exact_overlap_of_consecutive_sure_bis() -> None:
    analyzer = ChanAnalyzer()
    for bar in _b1_b2_scenario():
        analyzer.feed_bar(bar)
    sure_centers = [center for center in analyzer.zhongshus if center.is_sure]
    assert sure_centers
    for center in sure_centers:
        members = analyzer.bis[center.start_bi_index : center.end_bi_index + 1]
        assert len(members) >= 3
        assert all(item.is_sure for item in members)
        initial_members = members[:3]
        assert center.zd == pytest.approx(max(item.low for item in initial_members))
        assert center.zg == pytest.approx(min(item.high for item in initial_members))
        assert center.gg == pytest.approx(max(item.high for item in members))
        assert center.dd == pytest.approx(min(item.low for item in members))
        assert center.zd < center.zg
        assert center.start_date == members[0].start_date
        assert center.end_date == members[-1].end_date


def test_chan_b1_and_b2_chain_confirms_with_required_fields() -> None:
    snapshot = analyze_chan_structure(_b1_b2_scenario())
    sure_bsps = [item for item in snapshot["bsps"] if item["is_sure"]]
    by_type = {item["bsp_type"]: item for item in sure_bsps}
    assert {"B1", "B2"} <= set(by_type)
    for item in sure_bsps:
        assert item["confirm_date"]
        assert item["price"] > 0
        assert len(item["zhongshu_range"]) == 2
        assert item["zhongshu_range"][0] < item["zhongshu_range"][1]
        assert "背驰" in item["explanation_cn"] or "回踩" in item["explanation_cn"]
    assert by_type["B2"]["price"] > by_type["B1"]["price"]


def test_chan_s1_and_s2_chain_is_mirror_of_buy_points() -> None:
    snapshot = analyze_chan_structure(_mirror_bars(_b1_b2_scenario()))
    sure_types = {item["bsp_type"] for item in snapshot["bsps"] if item["is_sure"]}
    assert {"S1", "S2"} <= sure_types
    s2 = next(item for item in snapshot["bsps"] if item["is_sure"] and item["bsp_type"] == "S2")
    assert s2["direction"] == "BEAR"


def test_chan_b3_and_s3_retest_confirms() -> None:
    buy_snapshot = analyze_chan_structure(_b3_scenario())
    buy_b3 = [item for item in buy_snapshot["bsps"] if item["is_sure"] and item["bsp_type"] == "B3"]
    assert buy_b3
    sell_snapshot = analyze_chan_structure(_mirror_bars(_b3_scenario()))
    sell_s3 = [
        item for item in sell_snapshot["bsps"] if item["is_sure"] and item["bsp_type"] == "S3"
    ]
    assert sell_s3
    assert sell_s3[0]["direction"] == "BEAR"


def test_chan_snapshot_is_json_serializable_and_governed() -> None:
    snapshot = analyze_chan_structure(_b1_b2_scenario())
    assert snapshot["status"] == "PROPOSED"
    assert snapshot["authority"] is False
    assert snapshot["investment_value"] == "UNKNOWN"
    assert snapshot["live_execution_blocked"] is True
    json.dumps(snapshot, ensure_ascii=False, allow_nan=False)


def test_sentiment_freeze_stage() -> None:
    result = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                trade_date="2025-01-02",
                limit_up_count=10,
                limit_down_count=40,
                broken_count=30,
                max_streak=1,
                prev_limit_up_avg_return_pct=-4.0,
            )
        ]
    )
    assert result["stage"] == "FREEZE"
    assert result["stage_cn"] == "冰点"
    assert 0.0 <= result["temperature_score"] <= 25.0


def test_sentiment_repair_stage() -> None:
    result = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                trade_date="2025-01-02",
                limit_up_count=30,
                limit_down_count=15,
                broken_count=30,
                max_streak=3,
                prev_limit_up_avg_return_pct=-0.5,
            )
        ]
    )
    assert result["stage"] == "REPAIR"
    assert 25.0 <= result["temperature_score"] < 45.0


def test_sentiment_ferment_stage() -> None:
    result = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                trade_date="2025-01-02",
                limit_up_count=60,
                limit_down_count=8,
                broken_count=32,
                max_streak=5,
                prev_limit_up_avg_return_pct=2.0,
            )
        ]
    )
    assert result["stage"] == "FERMENT"
    assert 45.0 <= result["temperature_score"] < 72.0


def test_sentiment_climax_stage() -> None:
    result = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                trade_date="2025-01-02",
                limit_up_count=90,
                limit_down_count=2,
                broken_count=5,
                max_streak=7,
                prev_limit_up_avg_return_pct=5.0,
            )
        ]
    )
    assert result["stage"] == "CLIMAX"
    assert result["temperature_score"] >= 72.0


def test_sentiment_ebb_transition_detects_temperature_drop() -> None:
    previous = DailySentimentInput(
        trade_date="2025-01-02",
        limit_up_count=90,
        limit_down_count=2,
        broken_count=5,
        max_streak=7,
        prev_limit_up_avg_return_pct=5.0,
    )
    current = DailySentimentInput(
        trade_date="2025-01-03",
        limit_up_count=40,
        limit_down_count=15,
        broken_count=45,
        max_streak=4,
        prev_limit_up_avg_return_pct=-1.0,
    )
    result = evaluate_sentiment_cycle([previous, current])
    assert result["history"][0]["stage"] == "CLIMAX"
    assert result["stage"] == "EBB"
    assert result["stage_cn"] == "分歧退潮"


def test_sentiment_unknown_for_empty_missing_or_all_zero_data() -> None:
    empty = evaluate_sentiment_cycle([])
    assert empty["stage"] == "UNKNOWN"
    all_zero = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                trade_date="2025-01-02",
                limit_up_count=0,
                limit_down_count=0,
                broken_count=0,
                max_streak=0,
                prev_limit_up_avg_return_pct=0.0,
            )
        ]
    )
    assert all_zero["stage"] == "UNKNOWN"
    assert all_zero["metrics"]["seal_rate"] is None
    partial = evaluate_sentiment_cycle([DailySentimentInput(limit_up_count=10)])
    assert partial["stage"] == "UNKNOWN"
    assert partial["temperature_score"] is None
    missing_height = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                limit_up_count=50,
                limit_down_count=5,
                broken_count=10,
                prev_limit_up_avg_return_pct=2.0,
            )
        ]
    )
    assert missing_height["stage"] == "UNKNOWN"


def test_sentiment_optional_premium_missing_is_not_fabricated() -> None:
    result = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                trade_date="2025-01-02",
                limit_up_count=50,
                limit_down_count=10,
                broken_count=30,
                max_streak=4,
            )
        ]
    )
    assert result["stage"] == "FERMENT"
    assert "prev_limit_up_avg_return_pct" in result["missing_metrics"]
    assert result["metrics"]["metric_status"]["prev_limit_up_avg_return_pct"] == "UNKNOWN"
    assert result["temperature_coverage"] == pytest.approx(0.75)


def test_sentiment_real_promotion_rates_from_two_day_code_sets() -> None:
    day_one = DailySentimentInput(
        trade_date="2025-01-02",
        limit_up_count=5,
        limit_down_count=1,
        broken_count=1,
        max_streak=2,
        limit_up_codes={1: {"A", "B", "C"}, 2: {"D", "E"}},
    )
    day_two = DailySentimentInput(
        trade_date="2025-01-03",
        limit_up_count=3,
        limit_down_count=1,
        broken_count=1,
        max_streak=3,
        limit_up_codes={2: {"A", "D"}, 3: {"E"}},
    )
    result = evaluate_sentiment_cycle([day_one, day_two])
    promotion = result["metrics"]["promotion"]
    assert promotion["status"] == "AVAILABLE"
    assert promotion["one_to_two_pct"] == pytest.approx(100.0 / 3.0)
    assert promotion["two_to_three_pct"] == pytest.approx(50.0)
    assert promotion["one_to_two_promoted_count"] == 1
    assert promotion["two_to_three_promoted_count"] == 1


def test_sentiment_promotion_is_unknown_without_code_history() -> None:
    result = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                trade_date="2025-01-02",
                limit_up_count=30,
                limit_down_count=5,
                broken_count=5,
                max_streak=4,
            ),
            DailySentimentInput(
                trade_date="2025-01-03",
                limit_up_count=35,
                limit_down_count=5,
                broken_count=6,
                max_streak=5,
            ),
        ]
    )
    promotion = result["metrics"]["promotion"]
    assert promotion["status"] == "UNKNOWN"
    assert promotion["one_to_two_pct"] is None
    assert promotion["two_to_three_pct"] is None
    assert promotion["status_by_metric"] == {
        "one_to_two": "UNKNOWN",
        "two_to_three": "UNKNOWN",
    }


def test_sentiment_accepts_mapping_input_and_marks_zero_limit_down() -> None:
    snapshot: dict[str, Any] = {
        "date": "2025-01-02",
        "limit_up_count": 80,
        "limit_down_count": 0,
        "broken_count": 10,
        "max_streak": 6,
        "streak_breakdown": {"1": 50, "2": 20, "3": 10},
        "prev_limit_up_avg_return_pct": 3.0,
    }
    result = evaluate_sentiment_cycle([snapshot])
    assert result["metrics"]["streak_breakdown"]["1"] == 50
    assert result["metrics"]["limit_up_down_ratio"] is None
    assert result["metrics"]["metric_status"]["limit_ratio"] == "AVAILABLE_ZERO_DENOMINATOR"
    assert result["stage"] in {"FERMENT", "CLIMAX"}
    json.dumps(result, ensure_ascii=False, allow_nan=False)


def test_sentiment_guidance_and_governance_are_fixed() -> None:
    result = evaluate_sentiment_cycle(
        [
            DailySentimentInput(
                trade_date="2025-01-02",
                limit_up_count=30,
                limit_down_count=15,
                broken_count=20,
                max_streak=3,
                prev_limit_up_avg_return_pct=-0.5,
            )
        ],
        config={"status": "PROPOSED", "authority": False},
    )
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["live_execution_blocked"] is True
    assert "中线" in result["timing_guidance_cn"]
    assert "不作为独立交易指令" in result["timing_guidance_cn"]


def test_sentiment_rejects_governance_override() -> None:
    with pytest.raises(ValueError, match="cannot override governance"):
        evaluate_sentiment_cycle([], config={"live_execution_blocked": False})


def test_evaluate_stock_timing_end_to_end_contract() -> None:
    bars = _b1_b2_scenario()
    result = evaluate_stock_timing("600519.SH", bars, sentiment_stage="repair")
    assert result["schema"] == "ts.short_term_timing@1.0"
    assert result["code"] == "600519.SH"
    assert result["trade_date"] == bars[-1].trade_date
    assert result["sentiment_stage"] == "REPAIR"
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert result["live_execution_blocked"] is True
    assert result["governance"]["disclaimer_cn"] == DISCLAIMER_CN
    assert result["indicator_cards"]
    assert result["chan"]["overlay"]["prices"]
    assert result["chan"]["overlay"]["bi_lines"]
    assert result["chan"]["overlay"]["zhongshu_boxes"]
    assert DISCLAIMER_CN in result["timing_guidance_cn"]


def test_evaluate_stock_timing_is_json_serializable() -> None:
    result = evaluate_stock_timing("000001.SZ", _b3_scenario(), sentiment_stage="FERMENT")
    payload = json.dumps(result, ensure_ascii=False, allow_nan=False)
    decoded = json.loads(payload)
    assert decoded["governance"]["live_execution_blocked"] is True


def test_evaluate_stock_timing_keeps_only_recent_twenty_day_signals() -> None:
    closes = [10.0] * 24 + [11.0] + [10.5] * 25 + [10.5] * 24 + [11.7]
    bars = _bars_from_closes(closes, band=0.05)
    result = evaluate_stock_timing("000002.SZ", bars, sentiment_stage="UNKNOWN")
    recent_dates = {bar.trade_date for bar in bars[-20:]}
    assert result["signals"]
    assert all(item["trade_date"] in recent_dates for item in result["signals"])


def test_evaluate_stock_timing_tampered_config_fails_closed() -> None:
    with pytest.raises(ValueError, match="cannot override governance"):
        evaluate_stock_timing(
            "600000.SH",
            _b1_b2_scenario(),
            config={"authority": True, "status": "APPROVED"},
        )


def test_evaluate_stock_timing_validates_inputs_and_stage() -> None:
    bars = _b1_b2_scenario()
    with pytest.raises(ValueError):
        evaluate_stock_timing("600000.SH", [])
    with pytest.raises(ValueError):
        evaluate_stock_timing("", bars)
    with pytest.raises(ValueError):
        evaluate_stock_timing("600000.SH", bars, sentiment_stage="BOOM")


def test_evaluate_stock_timing_overlay_coordinates_are_chart_ready() -> None:
    result = evaluate_stock_timing("300750.SZ", _b1_b2_scenario(), sentiment_stage="EBB")
    overlay = result["chan"]["overlay"]
    for line in overlay["bi_lines"]:
        assert len(line["points"]) == 2
        assert line["line_style"] in {"solid", "dashed"}
        assert all("x" in point and "y" in point for point in line["points"])
    for box in overlay["zhongshu_boxes"]:
        assert box["x0"] <= box["x1"]
        assert box["y0"] < box["y1"]
    for point in overlay["bsp_points"]:
        assert point["marker_style"] in {"confirmed", "provisional"}
        assert point["bsp_type"] in {"B1", "S1", "B2", "S2", "B3", "S3"}


def test_evaluate_stock_timing_declares_mid_term_candidate_boundary() -> None:
    result = evaluate_stock_timing("601318.SH", _chan_bars([12, 9, 11.5]), sentiment_stage=None)
    assert result["sentiment_stage"] == "UNKNOWN"
    assert "已有中线候选股" in result["timing_guidance_cn"]
    assert "不作为独立交易指令" in result["timing_guidance_cn"]
    assert result["investment_value"] == "UNKNOWN"
    assert result["authority"] is False
    assert result["live_execution_blocked"] is True
    assert AUTHORITY is False
    assert STATUS == "PROPOSED"
    assert INVESTMENT_VALUE == "UNKNOWN"
    assert PARAM_STATUS == "V1_CANDIDATE_UNCALIBRATED"
    assert LIVE_EXECUTION_BLOCKED is True
