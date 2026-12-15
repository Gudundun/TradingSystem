"""Unit tests for the Module 1 market engine, dashboard and providers.

These tests exercise hand-calculated boundary vectors, three-valued logic,
no-lookahead behaviour, the bottom-layer state machine, and the candidate
output protocol. They are fully offline: all data is in-memory or under
``tmp_path`` and network calls are exercised only through injected fakes.
"""

from __future__ import annotations

import json
import math
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.market_radar import market_dashboard as dash
from trading_system.market_radar import market_engine as eng
from trading_system.market_radar import providers as tencent
from trading_system.market_radar.market_dashboard import load_market_config

START = date(2020, 1, 1)
CONFIG = load_market_config("v1_default")
CONFIG_V11 = load_market_config("v1_1_tuned")


def day(i: int) -> date:
    return START + timedelta(days=i)


def make_series(
    closes: Sequence[float],
    *,
    amounts: Sequence[float] | None = None,
    pre_closes: Sequence[float] | None = None,
    statuses: Sequence[str] | None = None,
) -> eng.PriceSeries:
    bars: list[eng.DailyBar] = []
    for i, close in enumerate(closes):
        status: str = "TRADED" if statuses is None else statuses[i]
        amount = 100.0 if amounts is None else amounts[i]
        pre_close: float | None = None if pre_closes is None else pre_closes[i]
        bars.append(
            eng.DailyBar(
                trade_date=day(i),
                close=close,
                amount=amount,
                status=status,
                pre_close=pre_close,
            )
        )
    return eng.PriceSeries(tuple(bars))


def base_config(**overrides: Any) -> eng.Idea007Config:
    values: dict[str, Any] = dict(
        theta_dd=0.08,
        theta_r5=0.03,
        theta_r20=0.0,
        theta_b=0.5,
        theta_db=0.0,
        theta_v=1.0,
        theta_pb=0.03,
        delta_low=0.0,
        k_pivot=2,
        k_confirm=2,
        min_coverage=0.5,
    )
    values.update(overrides)
    return eng.Idea007Config(**values)


def breadth_context(
    calendar: Sequence[date],
    stock_closes: Mapping[str, Sequence[float]],
    *,
    pre_closes: Mapping[str, Sequence[float]] | None = None,
    statuses: Mapping[str, Mapping[int, str]] | None = None,
    missing_at: Mapping[str, set[int]] | None = None,
) -> eng.BreadthContext:
    """Build a BreadthContext from per-stock close lists.

    ``missing_at`` maps symbol -> set of indices with no bar at all.
    """
    calendar = tuple(calendar)
    stock_bars: dict[str, dict[date, eng.DailyBar]] = {}
    eligibility: dict[str, eng.Eligibility] = {}
    for symbol, closes in stock_closes.items():
        bars: dict[date, eng.DailyBar] = {}
        skip = (missing_at or {}).get(symbol, set())
        for i, close in enumerate(closes):
            if i in skip:
                continue
            status = "TRADED" if statuses is None else statuses.get(symbol, {}).get(i, "TRADED")
            pre = None
            if pre_closes and symbol in pre_closes:
                pre = pre_closes[symbol][i]
            elif i > 0:
                pre = closes[i - 1]
            bars[calendar[i]] = eng.DailyBar(
                trade_date=calendar[i],
                close=close,
                amount=100.0,
                status=status,
                pre_close=pre,
            )
        stock_bars[symbol] = bars
        eligibility[symbol] = eng.Eligibility(first_listed=calendar[0])
    return eng.BreadthContext(calendar=calendar, stock_bars=stock_bars, eligibility=eligibility)


# ---------------------------------------------------------------------------
# Three-valued logic
# ---------------------------------------------------------------------------
def test_unknown_is_never_converted_to_false() -> None:
    assert eng.tri_and(eng.tri_true(), eng.tri_unknown("missing")).value is eng.Tri.UNKNOWN
    assert eng.tri_and(eng.tri_false("no"), eng.tri_unknown("missing")).value is eng.Tri.FALSE
    assert eng.tri_or(eng.tri_true(), eng.tri_unknown("missing")).value is eng.Tri.TRUE
    assert eng.tri_or(eng.tri_false("no"), eng.tri_unknown("missing")).value is eng.Tri.UNKNOWN
    assert eng.tri_not(eng.tri_unknown("missing")).value is eng.Tri.UNKNOWN
    assert eng.tri_not(eng.tri_false("no")).value is eng.Tri.TRUE


# ---------------------------------------------------------------------------
# P0 hand-calculated boundary vectors
# ---------------------------------------------------------------------------
def test_vector1_relative_return_is_not_percentage_point_subtraction() -> None:
    ret_a = eng.Metric("RET_A", 0.10, "COMPUTED")
    ret_b = eng.Metric("RET_B", 0.05, "COMPUTED")
    metric = eng.relative_return(ret_a, ret_b)
    assert metric.status == "COMPUTED"
    assert metric.value == pytest.approx(1.10 / 1.05 - 1.0, abs=1e-12)
    assert metric.value != pytest.approx(0.05, abs=1e-6)

    zero_denominator = eng.relative_return(
        eng.Metric("RET_A", 0.10, "COMPUTED"),
        eng.Metric("RET_B", -1.0, "COMPUTED"),
    )
    assert zero_denominator.status == "UNDEFINED"
    assert zero_denominator.value is None


def test_vector2_breadth_denominators_and_suspension() -> None:
    calendar = [day(i) for i in range(25)]
    closes = {symbol: [100.0] * 25 for symbol in ("s1", "s2", "s3", "s4", "s5", "s6")}
    closes["s1"][-1] = 101.0
    closes["s2"][-1] = 99.0
    closes["s3"][-1] = 100.0
    closes["s4"][-1] = 102.0
    # s5 is explicitly suspended at t; s6 has no bar at t at all.
    statuses = {"s5": {24: "SUSPENDED"}}
    ctx = breadth_context(
        calendar,
        closes,
        pre_closes={s: [100.0] * 25 for s in closes},
        statuses=statuses,
        missing_at={"s6": {24}},
    )
    config = base_config(min_coverage=0.6)
    snap = eng.compute_breadth(ctx, calendar[-1], config)

    assert snap.n_listed == 6
    assert snap.n_traded == 4
    assert snap.n_suspended == 1
    assert snap.n_no_data == 1
    assert snap.n_valid_return == 4
    assert snap.n_return_eligible == 5  # known suspension leaves the denominator
    assert snap.coverage_return == pytest.approx(4 / 5)
    assert snap.adv_share.status == "COMPUTED"
    assert snap.adv_share.value == pytest.approx(2 / 4)  # up, down, flat, up
    assert snap.adv_share.detail is not None
    assert snap.adv_share.detail["flat"] == 1  # suspension is not a flat day
    assert snap.down_breadth.value == pytest.approx(1 / 4)
    assert snap.n_valid_ma20 == 4
    assert snap.n_ma20_eligible == 5
    assert snap.coverage_ma20 == pytest.approx(4 / 5)
    assert snap.above_ma20.value == pytest.approx(2 / 4)

    strict = eng.compute_breadth(ctx, calendar[-1], base_config(min_coverage=0.9))
    assert strict.adv_share.status == "UNKNOWN"
    assert strict.adv_share.value is None
    assert strict.coverage_return == pytest.approx(4 / 5)


def test_vector2_zero_valid_returns_is_undefined_not_zero() -> None:
    calendar = [day(i) for i in range(25)]
    closes = {"s1": [100.0] * 25, "s2": [100.0] * 25}
    ctx = breadth_context(
        calendar,
        closes,
        statuses={"s1": {24: "SUSPENDED"}, "s2": {24: "SUSPENDED"}},
        missing_at={"s1": set(), "s2": set()},
    )
    snap = eng.compute_breadth(ctx, calendar[-1], base_config())
    assert snap.n_return_eligible == 0
    assert snap.adv_share.status == "UNDEFINED"
    assert snap.adv_share.value is None


def test_vector3_amount_relative_window_and_current_day_exclusion() -> None:
    amounts = [10.0] * 20 + [15.0] * 5
    closes = [100.0] * 25
    series = make_series(closes, amounts=amounts)
    metric = eng.amount_rel_5_20(series, day(24))
    assert metric.status == "COMPUTED"
    assert metric.value == pytest.approx(1.5)
    assert metric.detail is not None
    assert metric.detail["base_mean"] == pytest.approx(10.0)
    assert metric.detail["recent_mean"] == pytest.approx(15.0)

    # Changing the current day must not move the base-window mean.
    amounts2 = list(amounts)
    amounts2[24] = 1000.0
    metric2 = eng.amount_rel_5_20(make_series(closes, amounts=amounts2), day(24))
    assert metric2.detail is not None
    assert metric2.detail["base_mean"] == pytest.approx(10.0)
    assert metric2.detail["recent_mean"] == pytest.approx((4 * 15.0 + 1000.0) / 5)
    assert metric2.value != pytest.approx(1.5)

    zero_base = eng.amount_rel_5_20(make_series(closes, amounts=[0.0] * 25), day(24))
    assert zero_base.status == "UNDEFINED"
    assert zero_base.value is None


def test_vector7_future_label_uses_future_not_past_ret20() -> None:
    closes = [100.0 + 0.5 * i for i in range(21)]
    closes += [110.0 - 1.1 * k for k in range(1, 21)]  # ends at 88.0
    series = make_series(closes)
    t = day(20)

    past = eng.ret_w(series, t, 20)
    assert past.value == pytest.approx(0.10)

    label = eng.future_label(series, t, 20, theta_ret=0.0, theta_loss=0.1)
    assert label.status == "OK"
    assert label.r_h == pytest.approx(-0.20)
    assert label.r_h != pytest.approx(past.value)
    assert label.y_h == 0

    # Changing the entire past before t must not change the future label.
    past_changed = [50.0] * 20 + closes[20:]
    label2 = eng.future_label(make_series(past_changed), t, 20, theta_ret=0.0, theta_loss=0.1)
    assert label2.r_h == pytest.approx(-0.20)
    assert label2.y_h == 0

    censored = eng.future_label(series, day(30), 20, theta_ret=0.0, theta_loss=0.1)
    assert censored.status == "RIGHT_CENSORED"
    assert censored.y_h is None

    missing_path = make_series(closes, statuses=["TRADED"] * 30 + ["SUSPENDED"] + ["TRADED"] * 10)
    missing = eng.future_label(missing_path, t, 20, theta_ret=0.0, theta_loss=0.1)
    assert missing.status == "RESULT_MISSING"
    assert missing.y_h is None


# ---------------------------------------------------------------------------
# Pivot confirmation
# ---------------------------------------------------------------------------
def test_pivot_confirmation_delay_and_tie_goes_to_earliest() -> None:
    closes = [100.0] * 8 + [90.0] + [100.0] * 7
    series = make_series(closes)
    assert eng._pivot_value(series, 8, 2, "LOW") == pytest.approx(90.0)

    days = eng.run_bottom_layer(series, base_config(k_pivot=2, k_confirm=2))
    assert days[9].pivot_low is None  # right side not yet complete at i=9
    assert days[10].pivot_low is not None
    assert days[10].pivot_low.candidate_date == day(8)
    assert days[10].pivot_low.confirmed_at == day(10)
    assert days[10].pivot_low.confirmed_index == 10

    tied = [100.0] * 8 + [90.0, 90.0] + [100.0] * 7
    tied_series = make_series(tied)
    assert eng._pivot_value(tied_series, 8, 2, "LOW") == pytest.approx(90.0)
    assert eng._pivot_value(tied_series, 9, 2, "LOW") is None


# ---------------------------------------------------------------------------
# Synthetic bottom-layer scenario
# ---------------------------------------------------------------------------
def v_shaped_market() -> tuple[list[float], list[float]]:
    closes: list[float] = []
    amounts: list[float] = []
    for i in range(110):
        if i <= 59:
            close = 100.0
        elif i <= 75:
            close = 100.0 - (i - 59) * 1.25
        elif i <= 85:
            close = 80.0 + (i - 75)
        elif i <= 89:
            close = 90.0
        elif i == 90:
            close = 87.0
        elif i <= 100:
            close = 87.0 + (i - 90) * 0.35
        else:
            close = 70.0
        closes.append(close)
        if i <= 84:
            amounts.append(100.0)
        elif i <= 89:
            amounts.append(200.0)
        elif i == 90:
            amounts.append(100.0)
        elif i <= 100:
            amounts.append(150.0)
        else:
            amounts.append(100.0)
    return closes, amounts


def v_breadth_context(calendar: Sequence[date]) -> eng.BreadthContext:
    # Four steadily rising stocks: ABOVE_MA20 = 1.0 and BREADTH_CHANGE_5 = 0.
    stock_closes = {f"s{k}": [100.0 + 0.1 * i for i in range(len(calendar))] for k in range(4)}
    return breadth_context(calendar, stock_closes)


def test_state_machine_episode_retest_confirmation_and_delay() -> None:
    closes, amounts = v_shaped_market()
    series = make_series(closes, amounts=amounts)
    calendar = [bar.trade_date for bar in series.bars]
    config = base_config(theta_v=5.0, k_pivot=3, k_confirm=2)
    days = eng.run_bottom_layer(series, config, breadth_ctx=v_breadth_context(calendar))

    active_indices = [i for i, d in enumerate(days) if d.episode_active]
    assert active_indices and active_indices[0] == 79
    assert days[79].anchor_low == pytest.approx(80.0)
    # anchor is immutable for the life of the episode
    assert all(d.anchor_low == pytest.approx(80.0) for d in days if d.episode_active)

    # L1 appears before any retest confirmation.
    assert any(d.l1.value is eng.Tri.TRUE for d in days[79:90])

    confirmed = [i for i, d in enumerate(days) if d.retest_status == "CONFIRMED"]
    assert confirmed
    first_confirmed = confirmed[0]
    assert days[first_confirmed].retest_confirmed_at == day(first_confirmed)
    assert days[first_confirmed].retest_min_date is not None
    confirmed_at = days[first_confirmed].retest_confirmed_at
    min_date = days[first_confirmed].retest_min_date
    assert confirmed_at is not None and min_date is not None
    assert confirmed_at > min_date
    assert days[first_confirmed].retest_min_close == pytest.approx(87.0)

    l2_candidates = [i for i, d in enumerate(days) if d.l2.value is eng.Tri.TRUE]
    l2_confirmed = [i for i, d in enumerate(days) if d.confirmed_state == "L2"]
    assert l2_candidates and l2_confirmed
    assert l2_confirmed[0] > l2_candidates[0]  # k_confirm delay
    assert days[l2_confirmed[0]].confirmed_state_at == day(l2_confirmed[0])
    assert days[l2_confirmed[0]].confirmed_at["L2"] == day(l2_confirmed[0])

    # Candidate and confirmed state are separate fields.
    assert days[l2_candidates[0]].state_candidate == "L2"
    assert days[l2_candidates[0]].confirmed_state != "L2"


def test_anchor_break_invalidates_hold_immediately() -> None:
    closes, amounts = v_shaped_market()
    series = make_series(closes, amounts=amounts)
    calendar = [bar.trade_date for bar in series.bars]
    days = eng.run_bottom_layer(
        series,
        base_config(theta_v=5.0, k_pivot=3, k_confirm=2),
        breadth_ctx=v_breadth_context(calendar),
    )
    assert days[100].episode_active
    assert days[101].anchor_held.value is eng.Tri.FALSE
    assert days[101].confirmed_state != "L2"  # immediate downgrade, no k_confirm wait


def test_missing_breadth_keeps_l2_unknown_not_false() -> None:
    closes, amounts = v_shaped_market()
    series = make_series(closes, amounts=amounts)
    days = eng.run_bottom_layer(series, base_config(theta_v=5.0, k_pivot=3, k_confirm=2))
    confirmed = [i for i, d in enumerate(days) if d.retest_status == "CONFIRMED"]
    assert confirmed
    first = confirmed[0]
    assert days[first].l2.value is eng.Tri.UNKNOWN
    assert any(d.l1.value is eng.Tri.TRUE for d in days)


def test_expanding_retest_volume_makes_l2_false() -> None:
    closes, _ = v_shaped_market()
    amounts = [100.0] * 85 + [100.0] * 5 + [1000.0] * 11 + [100.0] * 9
    assert len(amounts) == len(closes)
    series = make_series(closes, amounts=amounts)
    calendar = [bar.trade_date for bar in series.bars]
    days = eng.run_bottom_layer(
        series,
        base_config(theta_v=5.0, k_pivot=3, k_confirm=2),
        breadth_ctx=v_breadth_context(calendar),
    )
    confirmed = [i for i, d in enumerate(days) if d.retest_status == "CONFIRMED"]
    assert confirmed
    first = confirmed[0]
    assert days[first].retest_volume_shrinking.value is eng.Tri.FALSE
    assert days[first].l2.value is eng.Tri.FALSE


# ---------------------------------------------------------------------------
# No-lookahead
# ---------------------------------------------------------------------------
def _synthetic_series(n: int = 200) -> eng.PriceSeries:
    closes = [100.0 + 10.0 * math.sin(i / 7.0) + 0.05 * i for i in range(n)]
    amounts = [100.0 + (i % 5) * 10.0 for i in range(n)]
    return make_series(closes, amounts=amounts)


def _assert_days_equal(
    left: Sequence[eng.LayerDay], right: Sequence[eng.LayerDay], upto: int
) -> None:
    for i in range(upto + 1):
        assert left[i].to_dict() == right[i].to_dict(), f"day {i} differs"


def test_no_lookahead_truncation_and_future_mutation() -> None:
    series = _synthetic_series(200)
    config = base_config(k_pivot=3, k_confirm=2)
    full = eng.run_bottom_layer(series, config)

    truncated = eng.run_bottom_layer(eng.PriceSeries(series.bars[:151]), config)
    _assert_days_equal(full, truncated, 150)

    mutated_bars: list[eng.DailyBar] = []
    for i, bar in enumerate(series.bars):
        if i <= 150:
            mutated_bars.append(bar)
        else:
            assert bar.close is not None
            mutated_bars.append(
                eng.DailyBar(
                    trade_date=bar.trade_date,
                    close=bar.close * 3.0,
                    amount=(bar.amount or 0.0) * 5.0,
                    status=bar.status,
                    pre_close=bar.pre_close,
                )
            )
    mutated = eng.run_bottom_layer(eng.PriceSeries(tuple(mutated_bars)), config)
    _assert_days_equal(full, mutated, 150)


def test_no_lookahead_breadth_ignores_future_stock_bars() -> None:
    series = _synthetic_series(80)
    calendar = [bar.trade_date for bar in series.bars]
    stock_closes = {f"s{k}": [100.0 + 0.2 * i + k for i in range(80)] for k in range(5)}
    ctx = breadth_context(calendar, stock_closes)

    t = day(40)
    original = eng.compute_breadth(ctx, t, base_config())

    mutated_stock_bars: dict[str, dict[date, eng.DailyBar]] = {}
    for symbol, bars in ctx.stock_bars.items():
        mutated_stock_bars[symbol] = {
            d: (
                bar
                if d <= t
                else eng.DailyBar(
                    trade_date=bar.trade_date,
                    close=(bar.close or 0.0) * 10.0,
                    amount=(bar.amount or 0.0) * 10.0,
                    status=bar.status,
                    pre_close=bar.pre_close,
                )
            )
            for d, bar in bars.items()
        }
    mutated_ctx = eng.BreadthContext(
        calendar=ctx.calendar,
        stock_bars=mutated_stock_bars,
        eligibility=ctx.eligibility,
    )
    assert eng.compute_breadth(mutated_ctx, t, base_config()).to_dict() == original.to_dict()

    full = eng.run_bottom_layer(series, base_config(k_pivot=3), breadth_ctx=ctx)
    truncated = eng.run_bottom_layer(
        eng.PriceSeries(series.bars[:41]), base_config(k_pivot=3), breadth_ctx=ctx
    )
    _assert_days_equal(full, truncated, 40)


# ---------------------------------------------------------------------------
# Style branch isolation and candidate protocol
# ---------------------------------------------------------------------------
def _rising_market(n: int = 40) -> tuple[eng.PriceSeries, eng.BreadthContext]:
    closes = [100.0 + 0.5 * i for i in range(n)]
    series = make_series(closes)
    calendar = [bar.trade_date for bar in series.bars]
    stock_closes = {f"s{k}": [100.0 + 0.2 * i for i in range(n)] for k in range(4)}
    return series, breadth_context(calendar, stock_closes)


def test_missing_style_only_marks_style_unknown() -> None:
    series, ctx = _rising_market()
    assessment = eng.build_market_assessment(
        series=series,
        as_of=series.bars[-1].trade_date,
        config=base_config(),
        breadth_ctx=ctx,
        entity_refs=["TEST-INDEX"],
    )
    assert assessment["structure_axes"]["TREND"]["value"] == "TRUE"
    assert assessment["structure_axes"]["BREADTH"]["value"] == "TRUE"
    assert assessment["structure_axes"]["STYLE_RS20"]["status"] == "UNKNOWN"
    assert "style" in assessment["structure_axes"]["STYLE_RS20"]["reason"].lower()


def test_style_relative_strength_when_series_present() -> None:
    series, ctx = _rising_market()
    growth = make_series([100.0 + 1.0 * i for i in range(40)])
    value = make_series([100.0 + 0.5 * i for i in range(40)])
    assessment = eng.build_market_assessment(
        series=series,
        as_of=series.bars[-1].trade_date,
        config=base_config(),
        breadth_ctx=ctx,
        style_series={"growth": growth, "value": value},
        style_pair=("growth", "value"),
    )
    style = assessment["structure_axes"]["STYLE_RS20"]
    assert style["status"] == "COMPUTED"
    expected = (1.0 + (139.0 / 119.0 - 1.0)) / (1.0 + (119.5 / 109.5 - 1.0)) - 1.0
    assert style["value"] == pytest.approx(expected, abs=1e-12)


def test_candidate_protocol_fields_and_json_serialisable() -> None:
    series, ctx = _rising_market()
    assessment = eng.build_market_assessment(
        series=series,
        as_of=series.bars[-1].trade_date,
        config=base_config(),
        breadth_ctx=ctx,
        entity_refs=["TEST-INDEX"],
        input_refs=[{"path": "synthetic.csv", "sha256": "EXAMPLE_ONLY"}],
    )
    assert assessment["schema_id"] == "idea.market-assessment@0.1"
    assert assessment["status"] == "PROPOSED"
    assert assessment["authority"] is False
    assert assessment["investment_value"] == "UNKNOWN"
    assert assessment["param_status"] == "V1_1_CANDIDATE_UNCALIBRATED"
    assert assessment["owner"] == "RESEARCH_CANDIDATE"
    for key in (
        "risk_axes",
        "structure_axes",
        "bottom_layer_candidates",
        "confirmed_at",
        "coverage",
        "support_refs",
        "counter_refs",
        "unknowns",
        "metric_refs",
        "method_ref",
        "config_ref",
        "valid_until",
    ):
        assert key in assessment
    assert assessment["config"]["calibration_status"] == "UNCALIBRATED"
    json.dumps(assessment, ensure_ascii=False)


def test_assessment_cutoff_ignores_appended_future_bars() -> None:
    series, ctx = _rising_market()
    as_of = day(39)
    first = eng.build_market_assessment(
        series=series, as_of=as_of, config=base_config(), breadth_ctx=ctx
    )

    future_bars = list(series.bars)
    for i in range(40, 61):
        future_bars.append(
            eng.DailyBar(
                trade_date=day(i),
                close=50.0,
                amount=5000.0,
                status="TRADED",
                pre_close=50.0,
            )
        )
    second = eng.build_market_assessment(
        series=eng.PriceSeries(tuple(future_bars)),
        as_of=as_of,
        config=base_config(),
        breadth_ctx=ctx,
    )
    assert first == second


# ---------------------------------------------------------------------------
# Misc guards
# ---------------------------------------------------------------------------
def test_config_rejects_invalid_parameters() -> None:
    with pytest.raises(ValueError):
        base_config(k_pivot=0)
    with pytest.raises(ValueError):
        base_config(theta_b=1.5)
    with pytest.raises(ValueError):
        base_config(min_coverage=-0.1)
    with pytest.raises(ValueError):
        base_config(theta_dd=0.0)


def test_future_label_missing_t() -> None:
    series = make_series([100.0] * 30)
    label = eng.future_label(series, day(999), 20, 0.0, 0.1)
    assert label.status == "RESULT_MISSING"
    assert label.y_h is None


def test_price_series_rejects_unsorted_or_duplicate_dates() -> None:
    bar1 = eng.DailyBar(trade_date=day(1), close=100.0)
    bar0 = eng.DailyBar(trade_date=day(0), close=100.0)
    with pytest.raises(ValueError):
        eng.PriceSeries((bar1, bar0))
    with pytest.raises(ValueError):
        eng.PriceSeries((bar0, bar0))


def test_ma20_does_not_compress_suspension() -> None:
    closes = [100.0] * 25
    statuses = ["TRADED"] * 25
    statuses[20] = "SUSPENDED"
    series = make_series(closes, statuses=statuses)
    metric = eng.ma_gap_w(series, day(24), 20)
    # The 20-day window ending at t contains the suspended day 20.
    assert metric.status == "MISSING"
    assert metric.reason is not None and "suspension" in metric.reason.lower()


def test_retest_volume_empty_sets_are_unknown() -> None:
    closes = [100.0, 101.0, 100.0, 99.0, 100.0]
    amounts = [100.0] * 5
    series = make_series(closes, amounts=amounts)
    # Empty up-day set: episode and retest start on the same day.
    same_day = eng.retest_volume_shrinking(series, 2, 2, 4)
    assert same_day.value is eng.Tri.UNKNOWN
    assert same_day.reason is not None and "empty" in same_day.reason

    # Empty down-day set: every observed day is flat or up.
    rising = make_series([100.0, 101.0, 102.0, 103.0, 104.0], amounts=amounts)
    no_down = eng.retest_volume_shrinking(rising, 1, 1, 4)
    assert no_down.value is eng.Tri.UNKNOWN
    assert no_down.reason is not None and "empty" in no_down.reason


def test_breadth_change_5_uses_t_and_t_minus_5() -> None:
    n = 30
    calendar = [day(i) for i in range(n)]
    t = calendar[-1]
    t5 = calendar[-6]
    # s1/s2 are below their MA20 at t-5 and above it at t; s3/s4 stay above.
    s1 = [100.0] * 25 + [90.0] + [95.0, 100.0, 105.0, 110.0]
    s2 = [100.0] * 25 + [90.0] + [95.0, 100.0, 105.0, 110.0]
    s3 = [100.0 + 0.5 * i for i in range(n)]
    s4 = [100.0 + 0.5 * i for i in range(n)]
    ctx = breadth_context(calendar, {"s1": s1, "s2": s2, "s3": s3, "s4": s4})
    config = base_config(min_coverage=0.5)
    snap_t5 = eng.compute_breadth(ctx, t5, config)
    snap_t = eng.compute_breadth(ctx, t, config)
    assert snap_t5.above_ma20.value == pytest.approx(0.5)
    assert snap_t.above_ma20.value == pytest.approx(1.0)

    days = eng.run_bottom_layer(make_series([100.0] * n), config, breadth_ctx=ctx)
    change_metric = days[-1].risk_axes["BREADTH_CHANGE_5"]
    assert change_metric.status == "COMPUTED"
    assert change_metric.value == pytest.approx(0.5)
    assert days[-1].breadth.value is eng.Tri.TRUE


# ---------------------------------------------------------------------------
# Milestone 1.5 regressions: episode lifecycle, frozen retest volume,
# suspension-resume pre_close guard
# ---------------------------------------------------------------------------
def drawdown_clear_market() -> tuple[list[float], list[float]]:
    """Rebound clears DD60, then a retest still completes L2."""
    closes: list[float] = []
    amounts: list[float] = []
    for i in range(110):
        if i <= 59:
            close = 100.0
        elif i <= 75:
            close = 100.0 - (i - 59) * 1.25
        elif i <= 90:
            close = 80.0 + (i - 75) * (16.0 / 15.0)
        elif i == 91:
            close = 92.0
        elif i <= 93:
            close = 92.0 + (i - 91) * 1.0
        else:
            close = 94.0 + (i - 93) * 0.2
        closes.append(close)
        if 76 <= i <= 90:
            amounts.append(200.0)
        elif i == 91:
            amounts.append(100.0)
        else:
            amounts.append(150.0)
    return closes, amounts


def test_episode_survives_drawdown_clear_and_reaches_l2() -> None:
    closes, amounts = drawdown_clear_market()
    series = make_series(closes, amounts=amounts)
    calendar = [bar.trade_date for bar in series.bars]
    days = eng.run_bottom_layer(
        series,
        base_config(theta_v=5.0, k_pivot=3, k_confirm=2),
        breadth_ctx=v_breadth_context(calendar),
    )
    # DD60 has cleared (close 96 vs 60-day peak 100) but the episode is alive.
    assert days[90].drawdown.value is eng.Tri.FALSE
    assert days[90].episode_active is True
    # The retest confirms while DD60 is already above the drawdown threshold.
    assert days[93].retest_status == "CONFIRMED"
    assert days[93].drawdown.value is eng.Tri.FALSE
    assert any(day.confirmed_state == "L2" for day in days)


def anchor_break_then_second_episode_market() -> tuple[list[float], list[float]]:
    base_closes, base_amounts = v_shaped_market()
    closes = list(base_closes[:101])
    amounts = list(base_amounts[:101])
    for _ in range(101, 111):
        closes.append(70.0)
        amounts.append(100.0)
    for _ in range(111, 121):
        closes.append(65.0)
        amounts.append(100.0)
    for i in range(121, 131):
        closes.append(65.0 + (i - 120) * 1.0)
        amounts.append(100.0)
    return closes, amounts


def test_anchor_break_closes_episode_and_new_episode_id() -> None:
    closes, amounts = anchor_break_then_second_episode_market()
    series = make_series(closes, amounts=amounts)
    calendar = [bar.trade_date for bar in series.bars]
    days = eng.run_bottom_layer(
        series,
        base_config(theta_v=5.0, k_pivot=3, k_confirm=2),
        breadth_ctx=v_breadth_context(calendar),
    )
    assert days[93].confirmed_state == "L2"  # meaningful prior confirmation
    assert days[101].episode_closed_today is True
    assert days[101].episode_close_reason == "ANCHOR_BROKEN"
    assert days[101].confirmed_state is None
    assert days[101].l1.value is eng.Tri.FALSE
    assert days[101].l2.value is eng.Tri.FALSE

    later = [day for day in days[102:] if day.episode_active]
    assert later
    assert later[0].episode_id == 2
    assert later[0].anchor_low == pytest.approx(65.0)


def test_retest_volume_window_is_frozen_after_confirmation() -> None:
    closes, amounts = v_shaped_market()
    closes = list(closes)
    amounts = list(amounts)
    # A very large down-day amount after confirmation must not rewrite the
    # already-confirmed shrinking verdict.
    closes[94] = 87.0
    amounts[94] = 10000.0
    series = make_series(closes, amounts=amounts)
    calendar = [bar.trade_date for bar in series.bars]
    days = eng.run_bottom_layer(
        series,
        base_config(theta_v=5.0, k_pivot=3, k_confirm=2),
        breadth_ctx=v_breadth_context(calendar),
    )
    assert days[92].retest_status == "CONFIRMED"
    assert days[92].retest_volume_shrinking.value is eng.Tri.TRUE
    assert days[94].retest_volume_shrinking.to_dict() == days[92].retest_volume_shrinking.to_dict()
    assert days[94].retest_volume_end_date == day(92)


def _resume_context(calendar: Sequence[date], *, explicit_pre_close: bool) -> eng.BreadthContext:
    stock_bars: dict[str, dict[date, eng.DailyBar]] = {}
    eligibility: dict[str, eng.Eligibility] = {}
    for symbol, last_close in (("s1", 101.0), ("s3", 99.0)):
        bars: dict[date, eng.DailyBar] = {}
        for i in range(25):
            close = last_close if i == 24 else 100.0
            bars[calendar[i]] = eng.DailyBar(calendar[i], close, 100.0, "TRADED", None)
        stock_bars[symbol] = bars
        eligibility[symbol] = eng.Eligibility(calendar[0])

    bars = {}
    for i in range(23):
        bars[calendar[i]] = eng.DailyBar(calendar[i], 200.0, 100.0, "TRADED", None)
    bars[calendar[23]] = eng.DailyBar(calendar[23], None, 100.0, "SUSPENDED", None)
    bars[calendar[24]] = eng.DailyBar(
        calendar[24],
        100.0,
        100.0,
        "TRADED",
        100.0 if explicit_pre_close else None,
    )
    stock_bars["s2"] = bars
    eligibility["s2"] = eng.Eligibility(calendar[0])
    return eng.BreadthContext(tuple(calendar), stock_bars, eligibility)


def test_suspension_resume_without_pre_close_is_excluded() -> None:
    calendar = [day(i) for i in range(25)]
    t = calendar[-1]
    config = base_config(min_coverage=0.5)

    guarded = eng.compute_breadth(_resume_context(calendar, explicit_pre_close=False), t, config)
    assert guarded.n_resume_without_pre_close == 1
    assert guarded.n_valid_return == 2
    assert guarded.n_return_eligible == 3
    assert guarded.coverage_return == pytest.approx(2 / 3)
    assert guarded.down_breadth.value == pytest.approx(1 / 2)  # no fake -50%

    assumed = eng.compute_breadth(
        _resume_context(calendar, explicit_pre_close=False),
        t,
        config,
        assume_adjusted_series=True,
    )
    assert assumed.n_resume_without_pre_close == 0
    assert assumed.n_valid_return == 3
    assert assumed.down_breadth.value == pytest.approx(2 / 3)

    explicit = eng.compute_breadth(_resume_context(calendar, explicit_pre_close=True), t, config)
    assert explicit.n_resume_without_pre_close == 0
    assert explicit.n_valid_return == 3
    assert explicit.adv_share.detail is not None
    assert explicit.adv_share.detail["flat"] == 1


def test_pre_peak_recovery_closes_episode() -> None:
    closes: list[float] = []
    for i in range(101):
        if i <= 59:
            close = 100.0
        elif i <= 75:
            close = 100.0 - (i - 59) * 1.25
        else:
            close = 80.0 + (i - 75) * 1.0
        closes.append(close)
    series = make_series(closes, amounts=[100.0] * 101)
    days = eng.run_bottom_layer(series, base_config(theta_v=5.0, k_pivot=3, k_confirm=2))
    assert days[95].episode_active is True
    assert days[95].episode_closed_today is True
    assert days[95].episode_close_reason == "PRE_PEAK_RECOVERED"
    assert days[96].episode_active is False


# ---------------------------------------------------------------------------
# Dashboard and provider tests
# ---------------------------------------------------------------------------


def make_dash_series(
    code: str,
    closes: Sequence[float],
    amounts: Sequence[float] | None = None,
    start: date = date(2024, 1, 1),
) -> dash.Series:
    bars: list[dash.BarRow] = []
    for i, close in enumerate(closes):
        amount = None if amounts is None else amounts[i]
        bars.append(dash.BarRow(start + timedelta(days=i), close, amount))
    return dash.Series(code, bars)


def flat_series(
    code: str,
    n: int,
    close: float = 100.0,
    amount: float = 100.0,
    start: date = date(2024, 1, 1),
) -> dash.Series:
    return make_dash_series(code, [close] * n, [amount] * n, start)


def test_volume_light_thresholds() -> None:
    base = [100.0] * 25
    green = make_dash_series("A", [1.0] * 30, base[:25] + [120.0] * 5)
    price = flat_series("P", 30, close=100.0)
    result = dash.evaluate_volume_light(green, price, green.dates[-1], CONFIG)
    assert result["light"] == "GREEN"
    assert result["amount_rel"] == pytest.approx(1.2)

    yellow = make_dash_series("A", [1.0] * 30, base[:25] + [100.0] * 5)
    assert dash.evaluate_volume_light(yellow, price, yellow.dates[-1], CONFIG)["light"] == "YELLOW"

    red = make_dash_series("A", [1.0] * 30, base[:25] + [50.0] * 5)
    assert dash.evaluate_volume_light(red, price, red.dates[-1], CONFIG)["light"] == "RED"


def test_volume_light_ground_and_climax_flags() -> None:
    # 125 days: the first five days are huge, the rest are low; the 120-day
    # lookback includes the decayed peak.
    amounts = [1000.0] * 4 + [100.0] * 121
    series = make_dash_series("A", [1.0] * 125, amounts)
    price = flat_series("P", 125, close=100.0)
    result = dash.evaluate_volume_light(series, price, series.dates[-1], CONFIG)
    assert result["ground_volume"] is True

    # Climax: current amount >= 1.8 x MA20 amount and price return < 0.5%.
    amounts2 = [100.0] * 24 + [200.0]
    price2 = make_dash_series("P", [100.0] * 24 + [100.4], [100.0] * 25)
    series2 = make_dash_series("A", [1.0] * 25, amounts2)
    result2 = dash.evaluate_volume_light(series2, price2, series2.dates[-1], CONFIG)
    assert result2["climax_stagnation"] is True


def _industry_panel(
    top_at_t: set[int], top_at_prev: set[int], n_days: int = 15
) -> tuple[dict[str, dash.Series], date, date]:
    start = date(2024, 1, 1)
    industries: dict[str, dash.Series] = {}
    for idx in range(30):
        code = f"881{idx:03d}"
        closes: list[float] = [100.0] * n_days
        for i in range(5, 10):
            closes[i] = 105.0 if idx in top_at_prev else 100.0
        for i in range(10, n_days):
            if idx in top_at_t:
                closes[i] = 110.0 if idx in top_at_prev else 110.0
            elif idx in top_at_prev:
                closes[i] = 105.0
            else:
                closes[i] = 100.0
        industries[code] = make_dash_series(code, closes, [100.0] * n_days, start)
    return industries, start + timedelta(days=14), start + timedelta(days=9)


def test_leadership_light_green_and_red() -> None:
    industries, t, prev_t = _industry_panel(set(range(5)), set(range(5)))
    green = dash.evaluate_leadership_light(industries, t, prev_t, CONFIG)
    assert green["light"] == "GREEN"
    assert green["top5_stay"] == pytest.approx(1.0)
    assert green["top5_spread"] >= 0.03

    industries2, t2, prev_t2 = _industry_panel(set(range(5, 10)), set(range(5)))
    red = dash.evaluate_leadership_light(industries2, t2, prev_t2, CONFIG)
    assert red["light"] == "RED"
    assert red["top5_stay"] == pytest.approx(0.0)


def test_profit_light_nuclear_button_and_labels() -> None:
    green = dash.evaluate_profit_light(
        {"above_ma20": 0.60, "next_day_premium": 0.0, "median_return": 0.0, "decline_ratio": 0.4},
        CONFIG,
    )
    assert green["light"] == "GREEN"
    assert green["nuclear_button_risk"] is False
    assert green["survivorship_label"] == "TDX_SURVIVOR_SNAPSHOT_2021_2026"

    nuclear = dash.evaluate_profit_light(
        {"above_ma20": 0.60, "next_day_premium": -0.02, "median_return": 0.0, "decline_ratio": 0.4},
        CONFIG,
    )
    assert nuclear["light"] == "RED"
    assert nuclear["nuclear_button_risk"] is True

    weak = dash.evaluate_profit_light({"above_ma20": 0.30}, CONFIG)
    assert weak["light"] == "RED"
    mid = dash.evaluate_profit_light({"above_ma20": 0.45}, CONFIG)
    assert mid["light"] == "YELLOW"
    missing = dash.evaluate_profit_light(None, CONFIG)
    assert missing["light"] == "UNKNOWN"


def test_tradability_aggregation() -> None:
    assert (
        dash.aggregate_tradability(
            {"volume": "GREEN", "leadership": "GREEN", "profit": "YELLOW"}, False, CONFIG
        )["rating"]
        == "ACTIVE"
    )
    assert (
        dash.aggregate_tradability(
            {"volume": "RED", "leadership": "RED", "profit": "YELLOW"}, False, CONFIG
        )["rating"]
        == "DEFENSIVE"
    )
    assert (
        dash.aggregate_tradability(
            {"volume": "GREEN", "leadership": "GREEN", "profit": "RED"}, True, CONFIG
        )["rating"]
        == "DEFENSIVE"
    )
    assert (
        dash.aggregate_tradability(
            {"volume": "GREEN", "leadership": "YELLOW", "profit": "RED"}, False, CONFIG
        )["rating"]
        == "NEUTRAL"
    )
    assert (
        dash.aggregate_tradability(
            {"volume": "UNKNOWN", "leadership": "GREEN", "profit": "GREEN"}, False, CONFIG
        )["rating"]
        == "NEUTRAL"
    )


def test_breakdown_alert_recovered() -> None:
    closes = [100.0] * 25 + [97.0, 98.0, 101.0, 102.0] + [102.0] * 6
    amounts = [100.0] * 25 + [150.0, 100.0, 120.0, 100.0] + [100.0] * 6
    series = make_dash_series("000300.SH", closes, amounts)
    states = dash.breakdown_states(series, CONFIG)
    alert_day = series.dates[25]
    assert states[alert_day]["state"] == "ALERT"
    assert states[alert_day]["alert_date"] == alert_day.isoformat()
    recovery_day = series.dates[28]
    assert states[recovery_day]["state"] == "RECOVERED"
    assert states[recovery_day]["recovery_date"] == recovery_day.isoformat()
    assert states[recovery_day]["alert_date"] == alert_day.isoformat()


def test_breakdown_alert_confirmed() -> None:
    closes = [100.0] * 25 + [97.0] * 10
    amounts = [100.0] * 25 + [150.0] + [100.0] * 9
    series = make_dash_series("000300.SH", closes, amounts)
    states = dash.breakdown_states(series, CONFIG)
    alert_day = series.dates[25]
    confirmed_day = series.dates[30]
    assert states[alert_day]["state"] == "ALERT"
    assert states[confirmed_day]["state"] == "CONFIRMED"
    assert states[confirmed_day]["confirmed_date"] == confirmed_day.isoformat()


def test_style_and_finance_siphon() -> None:
    targets = {
        "000300.SH": 110.0,
        "000852.SH": 105.0,
        "000905.SH": 107.0,
        "399006.SZ": 120.0,
        "880491.SH": 115.0,
        "880471.SH": 104.0,
        "000015.SH": 103.0,
        "880472.SH": 101.0,
    }
    series: dict[str, dash.Series] = {}
    for code, target in targets.items():
        closes = [100.0] * 24 + [target]
        series[code] = make_dash_series(code, closes, [100.0] * 25)
    t = date(2024, 1, 25)
    result = dash.evaluate_style(series, t, 0.90, 0.65, CONFIG)
    assert result["size_rs20"] == pytest.approx(1.10 / 1.05 - 1.0)
    assert result["size_bias"] == "LARGE"
    assert result["growth_vs_defensive"] == pytest.approx(1.175 / 1.035 - 1.0)
    assert result["style_bias"] == "GROWTH"
    assert result["finance_siphon_warning"] is True
    assert result["conditions"]["amount_rel"] == 0.90

    no_siphon_amount = dash.evaluate_style(series, t, 1.00, 0.65, CONFIG)
    assert no_siphon_amount["finance_siphon_warning"] is False
    no_siphon_breadth = dash.evaluate_style(series, t, 0.90, 0.40, CONFIG)
    assert no_siphon_breadth["finance_siphon_warning"] is False


def _weekday_dates(start: date, end: date) -> list[date]:
    out: list[date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def test_weekly_aggregation_is_no_lookahead() -> None:
    dates = _weekday_dates(date(2024, 1, 1), date(2024, 1, 26))
    closes: list[float] = []
    for day in dates:
        if day <= date(2024, 1, 5):
            closes.append(100.0)
        elif day <= date(2024, 1, 12):
            closes.append(200.0)
        elif day <= date(2024, 1, 19):
            closes.append(300.0)
        else:
            closes.append(400.0)
    series = dash.Series(
        "000300.SH",
        [dash.BarRow(d, c, 100.0) for d, c in zip(dates, closes, strict=True)],
    )

    mid_week1 = dash.weekly_state(series, date(2024, 1, 3), CONFIG, calendar=dates)
    assert mid_week1["completed_week_date"] is None
    assert mid_week1["weekly_close"] is None

    mid_week2 = dash.weekly_state(series, date(2024, 1, 10), CONFIG, calendar=dates)
    assert mid_week2["completed_week_date"] == "2024-01-05"
    assert mid_week2["weekly_close"] == pytest.approx(100.0)

    end_week2 = dash.weekly_state(series, date(2024, 1, 12), CONFIG, calendar=dates)
    assert end_week2["completed_week_date"] == "2024-01-12"
    assert end_week2["weekly_close"] == pytest.approx(200.0)

    # Tamper all future closes after Jan 10; the mid-week state must not move.
    tampered = [
        c if day <= date(2024, 1, 10) else 999.0 for day, c in zip(dates, closes, strict=True)
    ]
    tampered_series = dash.Series(
        "000300.SH",
        [dash.BarRow(d, c, 100.0) for d, c in zip(dates, tampered, strict=True)],
    )
    again = dash.weekly_state(tampered_series, date(2024, 1, 10), CONFIG, calendar=dates)
    assert again == mid_week2


def _synthetic_panel(
    n: int = 260,
) -> tuple[list[date], dict[str, dash.Series], dict[str, dash.Series], dash.Series]:
    start = date(2024, 1, 1)
    dates = [start + timedelta(days=i) for i in range(n)]

    def closes(seed: int) -> list[float]:
        return [100.0 + 5.0 * math.sin((i + seed) / 10.0) + 0.02 * i for i in range(n)]

    amounts = [100.0 + (i % 7) * 5.0 for i in range(n)]
    codes = [
        "000001.SH",
        "000300.SH",
        "000905.SH",
        "000852.SH",
        "399001.SZ",
        "399006.SZ",
        "880491.SH",
        "880471.SH",
        "000015.SH",
        "880472.SH",
    ]
    series: dict[str, dash.Series] = {
        code: make_dash_series(code, closes(idx), amounts, start) for idx, code in enumerate(codes)
    }
    industries: dict[str, dash.Series] = {
        f"881{idx:03d}": make_dash_series(f"881{idx:03d}", closes(idx + 3), amounts, start)
        for idx in range(30)
    }
    sh_amounts = series["000001.SH"].amounts
    sz_amounts = series["399001.SZ"].amounts
    market_amount = dash.Series(
        "MARKET_AMOUNT",
        [
            dash.BarRow(
                dates[i],
                1.0,
                (sh_amounts[i] or 0.0) + (sz_amounts[i] or 0.0),
            )
            for i in range(n)
        ],
    )
    return dates, series, industries, market_amount


def test_compute_day_ignores_future_mutation() -> None:
    dates, series, industries, market_amount = _synthetic_panel()
    t = dates[150]
    breadth_day = {
        "universe_count": 1000,
        "valid_return_count": 900,
        "valid_ma20_count": 850,
        "up_count": 450,
        "down_count": 400,
        "above_ma20_count": 425,
        "above_ma20": 0.5,
        "next_day_premium": 0.0,
        "median_return": 0.0,
        "decline_ratio": 0.5,
    }
    breakdown = {
        code: dash.breakdown_states(series[code], CONFIG)
        for code in CONFIG["data"]["chart_indices"]
    }
    first = dash.compute_day(
        t,
        series=series,
        industries=industries,
        market_amount=market_amount,
        breadth_day=breadth_day,
        config=CONFIG,
        calendar=dates,
        breakdown_by_code=breakdown,
    )

    mutated_series: dict[str, dash.Series] = {}
    for code, s in series.items():
        bars = [
            dash.BarRow(
                bar.trade_date,
                bar.close if bar.trade_date <= t else (bar.close or 0) * 3.0,
                bar.amount if bar.trade_date <= t else (bar.amount or 0) * 5.0,
            )
            for bar in s.bars
        ]
        mutated_series[code] = dash.Series(code, bars)
    mutated_industries: dict[str, dash.Series] = {}
    for code, s in industries.items():
        bars = [
            dash.BarRow(
                bar.trade_date,
                bar.close if bar.trade_date <= t else (bar.close or 0) * 3.0,
                bar.amount if bar.trade_date <= t else (bar.amount or 0) * 5.0,
            )
            for bar in s.bars
        ]
        mutated_industries[code] = dash.Series(code, bars)
    mutated_amount = dash.Series(
        "MARKET_AMOUNT",
        [
            dash.BarRow(
                bar.trade_date,
                bar.close if bar.trade_date <= t else (bar.close or 0) * 3.0,
                bar.amount if bar.trade_date <= t else (bar.amount or 0) * 5.0,
            )
            for bar in market_amount.bars
        ],
    )
    mutated_breakdown = {
        code: dash.breakdown_states(mutated_series[code], CONFIG)
        for code in CONFIG["data"]["chart_indices"]
    }
    second = dash.compute_day(
        t,
        series=mutated_series,
        industries=mutated_industries,
        market_amount=mutated_amount,
        breadth_day=breadth_day,
        config=CONFIG,
        calendar=dates,
        breakdown_by_code=mutated_breakdown,
    )
    assert first == second


def test_breadth_snapshot_bridge_and_label() -> None:
    engine_config = eng.Idea007Config(**CONFIG["bottom_engine"])
    breadth_day = {
        "universe_count": 1000,
        "valid_return_count": 900,
        "valid_ma20_count": 850,
        "up_count": 450,
        "down_count": 400,
        "above_ma20_count": 500,
    }
    snap = dash.build_breadth_snapshot(date(2024, 1, 2), breadth_day, engine_config)
    assert snap.status == "OK"
    assert snap.above_ma20.value == pytest.approx(500 / 850)
    assert snap.adv_share.value == pytest.approx(450 / 900)
    assert snap.down_breadth.value == pytest.approx(400 / 900)
    assert snap.above_ma20.detail is not None
    assert snap.above_ma20.detail["survivorship"] == "TDX_SURVIVOR_SNAPSHOT_2021_2026"

    low = dict(breadth_day)
    low["valid_ma20_count"] = 700
    low_snap = dash.build_breadth_snapshot(date(2024, 1, 2), low, engine_config)
    assert low_snap.above_ma20.status == "UNKNOWN"
    assert low_snap.above_ma20.value is None
    assert low_snap.status == "PARTIAL"

    missing = dash.unknown_breadth_snapshot(date(2024, 1, 2))
    assert missing.status == "UNKNOWN"


def test_engine_breadth_provider_integration() -> None:
    closes = [100.0 + 0.2 * i for i in range(80)]
    bars = tuple(
        eng.DailyBar(trade_date=date(2024, 1, 1) + timedelta(days=i), close=c, amount=100.0)
        for i, c in enumerate(closes)
    )
    price_series = eng.PriceSeries(bars)
    calendar = tuple(bar.trade_date for bar in bars)
    calendar_ctx = eng.BreadthContext(calendar=calendar, stock_bars={}, eligibility={})
    engine_config = eng.Idea007Config(**CONFIG["bottom_engine"])
    prev5 = calendar[-6]

    def provider(t: date) -> eng.BreadthSnapshot:
        above = 0.3 if t == prev5 else 0.6
        return eng.BreadthSnapshot(
            as_of=t,
            status="OK",
            n_listed=100,
            n_traded=100,
            n_suspended=0,
            n_no_data=0,
            n_valid_return=100,
            n_return_eligible=100,
            n_valid_ma20=100,
            n_ma20_eligible=100,
            coverage_return=1.0,
            coverage_ma20=1.0,
            adv_share=eng.Metric("ADV_SHARE", 0.5, "COMPUTED", coverage=1.0),
            above_ma20=eng.Metric("ABOVE_MA20", above, "COMPUTED", coverage=1.0),
            down_breadth=eng.Metric("DOWN_BREADTH", 0.5, "COMPUTED", coverage=1.0),
        )

    days = eng.run_bottom_layer(
        price_series,
        engine_config,
        breadth_ctx=calendar_ctx,
        breadth_provider=provider,
    )
    assert days[-1].breadth.value is eng.Tri.TRUE
    assert days[-1].breadth_snapshot is not None
    assert days[-1].breadth_snapshot.above_ma20.value == pytest.approx(0.6)


def test_config_uses_split_free_style_proxies() -> None:
    data = CONFIG["data"]
    assert "style_etfs" not in data
    for code in ("399006.SZ", "880491.SH", "880471.SH", "000015.SH", "880472.SH"):
        assert code in data["style_indices"]
    for code in ("512480.SH", "512800.SH", "510880.SH", "512880.SH"):
        assert code not in data["style_indices"]
        assert code not in CONFIG["style"]["growth"]
        assert code not in CONFIG["style"]["defensive"]
        assert code not in CONFIG["style"]["finance"]
    assert CONFIG["style"]["growth"] == ["399006.SZ", "880491.SH"]
    assert CONFIG["style"]["defensive"] == ["880471.SH", "000015.SH"]
    assert CONFIG["style"]["finance"] == ["880471.SH", "880472.SH"]
    assert "style_proxy_note" in data


# ---------------------------------------------------------------------------
# Run 7: V1.1 tuned config, per-symbol theta_dd, Tencent cache, overlap
# ---------------------------------------------------------------------------
def test_v11_config_keeps_v10_untouched() -> None:
    v10 = load_market_config("v1_default")
    assert v10["volume_light"]["ground_volume_ratio"] == 0.35
    assert "bottom_theta_dd_by_symbol" not in v10["bottom_engine"]
    assert CONFIG_V11["volume_light"]["ground_volume_peak_ratio"] == 0.48
    assert CONFIG_V11["bottom_engine"]["bottom_theta_dd"] == 0.12
    assert CONFIG_V11["bottom_engine"]["bottom_theta_dd_by_symbol"] == {
        "000001.SH": 0.08,
        "000300.SH": 0.08,
        "399006.SZ": 0.12,
    }
    assert CONFIG_V11["param_status"] == "V1_1_CANDIDATE_UNCALIBRATED"
    assert CONFIG_V11["labels"]["param_status"] == "V1_1_CANDIDATE_UNCALIBRATED"
    assert load_market_config() == CONFIG_V11
    assert v10["status"] == "PROPOSED"
    assert v10["authority"] is False
    assert v10["investment_value"] == "UNKNOWN"
    assert CONFIG_V11["status"] == "PROPOSED"
    assert CONFIG_V11["authority"] is False
    assert CONFIG_V11["investment_value"] == "UNKNOWN"
    assert dash.PARAM_STATUS == "V1_1_CANDIDATE_UNCALIBRATED"


def test_per_symbol_theta_dd_engine_support() -> None:
    cfg = eng.Idea007Config(
        theta_dd=0.12,
        theta_r5=0.03,
        theta_r20=0.05,
        theta_b=0.40,
        theta_db=0.08,
        theta_v=1.15,
        theta_pb=0.05,
        delta_low=0.02,
        k_pivot=3,
        k_confirm=2,
        min_coverage=0.80,
        theta_dd_by_symbol={"000300.SH": 0.08},
    )
    assert cfg.theta_dd_for("000300.SH") == 0.08
    assert cfg.theta_dd_for("399006.SZ") == 0.12
    assert cfg.theta_dd_for(None) == 0.12
    assert cfg.to_dict()["theta_dd_by_symbol"] == {"000300.SH": 0.08}

    # Backward compatibility: no per-symbol map behaves exactly as before.
    legacy = eng.Idea007Config(
        theta_dd=0.12,
        theta_r5=0.03,
        theta_r20=0.05,
        theta_b=0.40,
        theta_db=0.08,
        theta_v=1.15,
        theta_pb=0.05,
        delta_low=0.02,
        k_pivot=3,
        k_confirm=2,
        min_coverage=0.80,
    )
    assert legacy.theta_dd_for("000300.SH") == 0.12
    assert legacy.to_dict()["theta_dd_by_symbol"] is None


def test_per_symbol_theta_dd_changes_episode_detection() -> None:
    # A ~9% drawdown then a strong rebound: with theta 0.08 it starts an
    # episode, with theta 0.12 it does not.  RET5 must clear theta_r5=0.03.
    # 60d at 100, then 10d at 85 (-15% from peak), then 10d at 91.5.
    # At the bounce, DD60 = -8.5% (<= -0.08, avoiding float edge cases) and
    # RET5 = +7.6% (>= 0.03), so theta 0.08 starts an episode while 0.12 not.
    closes = [100.0] * 60 + [85.0] * 10 + [91.5] * 10
    bars = tuple(
        eng.DailyBar(date(2024, 1, 1) + timedelta(days=i), c, 100.0) for i, c in enumerate(closes)
    )
    per_symbol = eng.PriceSeries(bars, code="000300.SH")
    base: dict[str, Any] = dict(
        theta_r5=0.03,
        theta_r20=0.05,
        theta_b=0.40,
        theta_db=0.08,
        theta_v=1.15,
        theta_pb=0.05,
        delta_low=0.02,
        k_pivot=3,
        k_confirm=2,
        min_coverage=0.80,
    )
    loose = eng.Idea007Config(theta_dd=0.12, theta_dd_by_symbol={"000300.SH": 0.08}, **base)
    strict = eng.Idea007Config(theta_dd=0.12, **base)
    loose_days = eng.run_bottom_layer(per_symbol, loose)
    strict_days = eng.run_bottom_layer(per_symbol, strict)
    assert any(d.episode_active for d in loose_days)
    assert not any(d.episode_active for d in strict_days)


def test_tencent_rows_never_fabricate_amount() -> None:
    rows = tencent._to_rows(
        [
            ["2026-09-30", "4356.8", "4357.62", "4368.61", "4341.88", "162949626.000"],
            ["2026-10-09", "4400.0", "4410.0", "4420.0", "4390.0", "1000000.000"],
        ]
    )
    assert len(rows) == 2
    assert all(row["amount"] is None for row in rows)
    assert all(row["amount_status"] == "UNKNOWN_TENCENT_NO_AMOUNT" for row in rows)
    assert tencent.AMOUNT_STATUS_UNKNOWN == "UNKNOWN_TENCENT_NO_AMOUNT"
    assert rows[0]["close"] == pytest.approx(4357.62)
    assert rows[0]["volume_lots"] == pytest.approx(162949626.0)
    series = tencent.to_series({"canonical": "000300.SH", "symbol": "sh000300", "rows": rows})
    assert all(bar.amount is None for bar in series.bars)


def test_tencent_cache_reuse_and_refresh(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache.json"
    payload = {
        "schema": tencent.CACHE_SCHEMA,
        "items": {
            "sh000300": {
                "symbol": "sh000300",
                "canonical": "000300.SH",
                "fq": "none",
                "rows": [{"trade_date": "2026-12-14", "close": 4000.0}],
            }
        },
    }
    cache_path.write_text(json.dumps(payload), encoding="utf-8")
    assert tencent.cache_is_valid(
        json.loads(cache_path.read_text(encoding="utf-8")),
        ["sh000300"],
        "2026-12-14",
    )
    assert not tencent.cache_is_valid(
        json.loads(cache_path.read_text(encoding="utf-8")),
        ["sh000300"],
        "2026-12-15",
    )


def test_tencent_overlap_check_tolerance() -> None:
    cache = {
        "items": {
            "sh000300": {"rows": [{"trade_date": "2026-09-29", "close": 4345.21}]},
            "sh000001": {"rows": [{"trade_date": "2026-09-29", "close": 3830.50}]},
        }
    }
    result = tencent.overlap_check(
        {"000300.SH": 4345.21, "000001.SH": 3830.45},
        cache,
        {"sh000300": "000300.SH", "sh000001": "000001.SH"},
    )
    assert result["all_ok"] is True
    assert result["items"]["000300.SH"]["abs_diff"] == pytest.approx(0.0)
    assert result["items"]["000001.SH"]["abs_diff"] == pytest.approx(0.05)
    # 0.05 is not < 0.05, but relative difference is tiny -> still passes.
    assert result["items"]["000001.SH"]["ok"] is True

    failing = tencent.overlap_check(
        {"000001.SH": 3000.0},
        cache,
        {"sh000001": "000001.SH"},
    )
    assert failing["all_ok"] is False


def test_v11_ground_volume_tuned_key_used() -> None:
    # 125 days: huge first 4 days, then low; with 0.48 the light triggers.
    amounts = [1000.0] * 4 + [100.0] * 121
    series = make_dash_series("A", [1.0] * 125, amounts)
    price = flat_series("P", 125, close=100.0)
    result = dash.evaluate_volume_light(series, price, series.dates[-1], CONFIG_V11)
    assert result["ground_volume"] is True
    # The untouched V1.0 config must still use 0.35.
    legacy = dash.evaluate_volume_light(series, price, series.dates[-1], CONFIG)
    assert legacy["ground_volume"] is True  # 5-day mean is 100 vs peak 1000


# ---------------------------------------------------------------------------
# Module 1 red-line guards: offline transport, protocols, split-like jumps
# ---------------------------------------------------------------------------
def test_provider_protocols_host_redirect_and_offline_transport() -> None:
    seen: list[str] = []

    def fake_transport(request: urllib.request.Request, timeout: float) -> bytes:
        seen.append(request.full_url)
        assert timeout == 7.0
        assert request.get_header("User-agent") == tencent.USER_AGENT
        payload = {
            "code": 0,
            "data": {"sh000300": {"day": [["2026-12-14", "1", "2", "3", "0.5", "10"]]}},
        }
        return json.dumps(payload).encode("utf-8")

    payload = tencent._request(
        "sh000300,day,2026-12-01,2026-12-15,640,",
        timeout=7.0,
        transport=fake_transport,
    )
    assert seen and seen[0].startswith("https://ifzq.gtimg.cn/appstock/app/fqkline/get?param=")
    assert payload["code"] == 0
    redirected = tencent._NoRedirectHandler().redirect_request(
        None, None, 302, "Found", {}, "https://example.invalid"
    )
    assert redirected is None

    class FakeIndexProvider:
        def index_series(
            self, code: str, *, start: date | None = None, end: date | None = None
        ) -> dash.Series:
            del code, start, end
            return dash.Series("000300.SH", [])

    class FakeSectorProvider:
        def sector_series(
            self, code: str, *, start: date | None = None, end: date | None = None
        ) -> dash.Series:
            del code, start, end
            return dash.Series("881001", [])

    class FakeBreadthProvider:
        def breadth_at(self, t: date) -> eng.BreadthSnapshot:
            return dash.unknown_breadth_snapshot(t)

    assert isinstance(FakeIndexProvider(), tencent.MarketIndexProvider)
    assert isinstance(FakeSectorProvider(), tencent.SectorSeriesProvider)
    assert isinstance(FakeBreadthProvider(), tencent.MarketBreadthProvider)

    with pytest.raises(ValueError):
        load_market_config("unknown")  # type: ignore[arg-type]


def test_split_like_jump_guard_flags_unadjusted_drop() -> None:
    start = date(2026, 1, 1)
    unadjusted = dash.Series(
        "512480.SH",
        [
            dash.BarRow(start, 4.0, 100.0),
            dash.BarRow(start + timedelta(days=1), 2.0, 100.0),
            dash.BarRow(start + timedelta(days=2), 3.0, 100.0),
        ],
    )
    jumps = tencent.find_suspicious_unadjusted_jumps(unadjusted)
    assert len(jumps) == 1
    assert jumps[0][0] == start + timedelta(days=1)
    assert jumps[0][1] == pytest.approx(-0.5)

    adjusted = dash.Series(
        "512480.SH",
        [dash.BarRow(start + timedelta(days=i), 4.0 + 0.1 * i, 100.0) for i in range(3)],
    )
    assert tencent.find_suspicious_unadjusted_jumps(adjusted) == []
