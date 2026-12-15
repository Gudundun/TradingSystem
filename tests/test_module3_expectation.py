"""Offline acceptance tests for the module 3A expectation/valuation port."""

from __future__ import annotations

import json
import statistics
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from trading_system.research_audit.expectation_engine import (
    ActualEPS,
    ActualMetric,
    DcfInputs,
    EventStudyConfig,
    ForecastVintage,
    FrozenForecast,
    Idea005Config,
    InputContractError,
    QuarterlyEPS,
    assert_no_single_market_expectation,
    balanced_accuracy,
    brier_score,
    build_expectation_gap,
    compare_frozen_forecast,
    compare_independent_interval,
    consensus_snapshot,
    dcf_applicability,
    dedupe_frozen_forecasts,
    eps_surprise_cons,
    equity_value_per_share,
    event_study,
    forecast_error_metrics,
    forecast_revision,
    implied_discount_rate,
    implied_growth,
    implied_risk_premium,
    k_from_capm,
    k_from_rf_plus_premium,
    map_disclosure_to_event_day,
    pit_usability,
    reverse_dcf_scenarios,
    sensitivity_grid,
    sue_seasonal,
    validate_expectation_gap,
)
from trading_system.research_audit.expectation_workbench import (
    CALIBRATION,
    DEFAULT_CONFIG_PATH,
    WorkbenchConfig,
    assert_price_basis,
    attach_expectation_overlay,
    branch_a_external_consensus,
    build_stock_report,
    build_workbench,
    derive_quarterly_series,
    event_study_car,
    hfq_gap_guard,
    load_config,
    load_expectation_config,
    pb_roe_analysis,
    reconstruct_ttm,
    render_workbench_html,
    reverse_two_stage_grid,
    solve_implied_growth,
    sue_series,
    two_stage_value_per_share,
)

CUTOFF = datetime(2024, 4, 1, 10, 0)
CURRENCY = "CNY"
BASIS = "DILUTED"
WORKBENCH_CUTOFF = datetime(2026, 12, 15)


def dt(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute)


def vintage(
    analyst: str | None,
    eps: float,
    issued: datetime,
    *,
    fy: int = 2024,
    period: str = "FY",
    currency: str = CURRENCY,
    basis: str = BASIS,
    period_basis: str = "FY",
    precision: str = "DATETIME",
    source: str | None = None,
) -> ForecastVintage:
    return ForecastVintage(
        analyst_id=analyst,
        source_id=source or f"SRC-{analyst or 'X'}-{issued.isoformat()}",
        target_fiscal_year=fy,
        target_period=period,
        currency=currency,
        eps_basis=basis,
        eps=eps,
        issued_at=issued,
        issued_precision=precision,
        period_basis=period_basis,
    )


def actual_eps(
    value: float,
    published: datetime,
    *,
    fy: int = 2024,
    currency: str = CURRENCY,
    basis: str = BASIS,
) -> ActualEPS:
    return ActualEPS(
        fiscal_year=fy,
        period="FY",
        currency=currency,
        eps_basis=basis,
        value=value,
        published_at=published,
    )


def dcf_positive() -> DcfInputs:
    return DcfInputs(
        entity_kind="STOCK",
        fcfe=(100.0, 110.0),
        diluted_shares=10.0,
        price=151.94805194805195,
        currency="CNY",
        as_of=date(2024, 4, 1),
    )


def dcf_mixed_sign() -> DcfInputs:
    return DcfInputs(
        entity_kind="STOCK",
        fcfe=(100.0, -50.0),
        diluted_shares=1.0,
        price=10.0,
        currency="CNY",
        as_of=date(2024, 4, 1),
    )


def test_no_prior_consensus_is_not_testable_and_never_zero() -> None:
    vintages = [vintage("A", 1.0, dt(2024, 5, 1))]
    consensus = consensus_snapshot(
        vintages,
        target_fiscal_year=2023,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    assert consensus.status == "NOT_TESTABLE"
    assert consensus.median is None
    result = eps_surprise_cons(
        actual_eps(1.2, dt(2024, 4, 30), fy=2023),
        consensus,
        cutoff=dt(2024, 5, 2),
    )
    assert result.status == "NOT_TESTABLE"
    assert result.standardized_surprise is None
    assert result.raw_eps_diff is None
    assert result.standardized_surprise != 0


def test_empty_vintage_list_is_not_testable() -> None:
    consensus = consensus_snapshot(
        [],
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    assert consensus.status == "NOT_TESTABLE"
    assert consensus.reason == "NO_VINTAGE"


def test_consensus_uses_latest_pre_cutoff_vintage_per_analyst() -> None:
    vintages = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("A", 1.2, dt(2024, 3, 10)),
        vintage("B", 1.1, dt(2024, 2, 10)),
        vintage("C", 1.3, dt(2024, 2, 20)),
        vintage("D", 9.0, dt(2024, 5, 1)),
    ]
    consensus = consensus_snapshot(
        vintages,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    assert consensus.status == "COMPUTED"
    assert consensus.n_raw == 4
    assert consensus.n_unique == 3
    assert consensus.n_future_excluded == 1
    assert consensus.median == pytest.approx(1.2)
    member_a = next(item for item in consensus.members if item["analyst_id"] == "A")
    assert member_a["eps"] == pytest.approx(1.2)


def test_eps_surprise_hand_calculation() -> None:
    vintages = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 1.1, dt(2024, 1, 11)),
        vintage("C", 1.2, dt(2024, 1, 12)),
    ]
    consensus = consensus_snapshot(
        vintages,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    result = eps_surprise_cons(
        actual_eps(1.2, dt(2024, 3, 30)),
        consensus,
        cutoff=CUTOFF,
    )
    assert result.status == "COMPUTED"
    assert result.median_forecast == pytest.approx(1.1)
    assert result.dispersion == pytest.approx(0.1)
    assert result.raw_eps_diff == pytest.approx(0.1)
    assert result.standardized_surprise == pytest.approx(1.0)
    assert result.sign == "POSITIVE"


def test_insufficient_sample_keeps_raw_eps_diff() -> None:
    vintages = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 1.1, dt(2024, 1, 11)),
    ]
    consensus = consensus_snapshot(
        vintages,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    result = eps_surprise_cons(
        actual_eps(1.2, dt(2024, 3, 30)),
        consensus,
        cutoff=CUTOFF,
    )
    assert result.status == "UNKNOWN"
    assert result.reason == "INSUFFICIENT_SAMPLE"
    assert result.standardized_surprise is None
    assert result.raw_eps_diff == pytest.approx(0.15)


def test_zero_dispersion_is_undefined_but_keeps_raw_diff() -> None:
    vintages = [
        vintage("A", 1.1, dt(2024, 1, 10)),
        vintage("B", 1.1, dt(2024, 1, 11)),
        vintage("C", 1.1, dt(2024, 1, 12)),
    ]
    consensus = consensus_snapshot(
        vintages,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    result = eps_surprise_cons(
        actual_eps(1.2, dt(2024, 3, 30)),
        consensus,
        cutoff=CUTOFF,
    )
    assert result.status == "UNDEFINED"
    assert result.reason == "ZERO_DISPERSION"
    assert result.standardized_surprise is None
    assert result.raw_eps_diff == pytest.approx(0.1)


def test_currency_mismatch_is_refused() -> None:
    vintages = [
        vintage("A", 1.0, dt(2024, 1, 10), currency="USD"),
        vintage("B", 1.1, dt(2024, 1, 11), currency="USD"),
        vintage("C", 1.2, dt(2024, 1, 12), currency="USD"),
    ]
    with pytest.raises(InputContractError, match="currency mismatch"):
        consensus_snapshot(
            vintages,
            target_fiscal_year=2024,
            target_period="FY",
            currency=CURRENCY,
            eps_basis=BASIS,
            cutoff=CUTOFF,
        )


def test_eps_basis_mismatch_is_refused() -> None:
    vintages = [
        vintage("A", 1.0, dt(2024, 1, 10), basis="BASIC"),
        vintage("B", 1.1, dt(2024, 1, 11), basis="BASIC"),
        vintage("C", 1.2, dt(2024, 1, 12), basis="BASIC"),
    ]
    with pytest.raises(InputContractError, match="EPS basis mismatch"):
        consensus_snapshot(
            vintages,
            target_fiscal_year=2024,
            target_period="FY",
            currency=CURRENCY,
            eps_basis=BASIS,
            cutoff=CUTOFF,
        )


def test_actual_and_consensus_basis_mismatch_is_refused() -> None:
    vintages = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 1.1, dt(2024, 1, 11)),
        vintage("C", 1.2, dt(2024, 1, 12)),
    ]
    consensus = consensus_snapshot(
        vintages,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    with pytest.raises(InputContractError, match="currency mismatch"):
        eps_surprise_cons(
            actual_eps(1.2, dt(2024, 3, 30), currency="USD"),
            consensus,
            cutoff=CUTOFF,
        )
    with pytest.raises(InputContractError, match="EPS basis mismatch"):
        eps_surprise_cons(
            actual_eps(1.2, dt(2024, 3, 30), basis="BASIC"),
            consensus,
            cutoff=CUTOFF,
        )


def test_fiscal_year_mismatch_is_refused() -> None:
    consensus = consensus_snapshot(
        [vintage("A", 1.0, dt(2024, 1, 10))],
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    with pytest.raises(InputContractError, match="fiscal year mismatch"):
        eps_surprise_cons(
            actual_eps(1.2, dt(2024, 3, 30), fy=2023),
            consensus,
            cutoff=CUTOFF,
        )


def test_actual_published_after_cutoff_is_pit_blocked() -> None:
    vintages = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 1.1, dt(2024, 1, 11)),
        vintage("C", 1.2, dt(2024, 1, 12)),
    ]
    consensus = consensus_snapshot(
        vintages,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    result = eps_surprise_cons(
        actual_eps(1.2, dt(2024, 4, 2)),
        consensus,
        cutoff=CUTOFF,
    )
    assert result.status == "PIT_BLOCKED"
    assert result.standardized_surprise is None
    assert result.raw_eps_diff is None


def test_date_precision_on_cutoff_day_is_pit_blocked() -> None:
    vintages = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 1.1, dt(2024, 4, 1), precision="DATE"),
    ]
    consensus = consensus_snapshot(
        vintages,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    assert consensus.n_same_day_pit_blocked == 1
    assert consensus.n_unique == 1
    assert consensus.status == "UNKNOWN"

    only_same_day = consensus_snapshot(
        [vintage("B", 1.1, dt(2024, 4, 1), precision="DATE")],
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    assert only_same_day.status == "NOT_TESTABLE"
    assert only_same_day.reason == "ONLY_SAME_DAY_DATE_PRECISION"


def test_pit_usability_boundaries() -> None:
    assert pit_usability(dt(2024, 3, 31), "DATETIME", CUTOFF) == (True, None)
    assert pit_usability(dt(2024, 4, 1, 11, 0), "DATETIME", CUTOFF) == (
        False,
        "AFTER_CUTOFF",
    )
    assert pit_usability(date(2024, 3, 31), "DATE", CUTOFF) == (True, None)
    assert pit_usability(date(2024, 4, 1), "DATE", CUTOFF) == (
        False,
        "SAME_DAY_DATE_PRECISION",
    )


def test_revision_decomposition_matched_and_entrant() -> None:
    prev = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 2.0, dt(2024, 1, 10)),
    ]
    curr = [
        vintage("A", 1.2, dt(2024, 3, 10)),
        vintage("B", 2.0, dt(2024, 3, 10)),
        vintage("C", 3.0, dt(2024, 3, 10)),
    ]
    result = forecast_revision(
        prev,
        curr,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        prev_cutoff=dt(2024, 2, 1),
        curr_cutoff=dt(2024, 4, 1),
    )
    assert result.status == "COMPUTED"
    assert result.prev_mean == pytest.approx(1.5)
    assert result.curr_mean == pytest.approx(2.0666666667)
    assert result.matched_n == 2
    assert result.matched_revision_mean == pytest.approx(0.1)
    assert result.matched_contribution == pytest.approx((2 / 3) * 0.1)
    assert result.entrant_n == 1
    assert result.entrant_contribution == pytest.approx(0.5)
    assert result.exit_n == 0
    assert result.composition_contribution == pytest.approx(0.5)
    assert result.total_change is not None
    assert result.matched_contribution is not None
    assert result.composition_contribution is not None
    assert result.total_change == pytest.approx(
        result.matched_contribution + result.composition_contribution
    )
    assert result.decomposition_residual == pytest.approx(0.0, abs=1e-12)
    assert result.composition_share == pytest.approx(0.5 / (0.5 + (2 / 3) * 0.1))


def test_revision_decomposition_with_exit() -> None:
    prev = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 2.0, dt(2024, 1, 10)),
        vintage("C", 4.0, dt(2024, 1, 10)),
    ]
    curr = [
        vintage("A", 1.5, dt(2024, 3, 10)),
        vintage("B", 2.0, dt(2024, 3, 10)),
        vintage("D", 3.0, dt(2024, 3, 10)),
    ]
    result = forecast_revision(
        prev,
        curr,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        prev_cutoff=dt(2024, 2, 1),
        curr_cutoff=dt(2024, 4, 1),
    )
    assert result.status == "COMPUTED"
    assert result.matched_revision_mean == pytest.approx(0.25)
    assert result.exit_n == 1
    assert result.exit_contribution == pytest.approx((1 / 3) * ((1.0 + 2.0 + 4.0) / 3 - 4.0))
    assert result.decomposition_residual == pytest.approx(0.0, abs=1e-12)


def test_revision_composition_only_when_new_analyst_arrives() -> None:
    prev = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 1.0, dt(2024, 1, 10)),
    ]
    curr = [
        vintage("A", 1.0, dt(2024, 3, 10)),
        vintage("B", 1.0, dt(2024, 3, 10)),
        vintage("C", 3.0, dt(2024, 3, 10)),
    ]
    result = forecast_revision(
        prev,
        curr,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        prev_cutoff=dt(2024, 2, 1),
        curr_cutoff=dt(2024, 4, 1),
    )
    assert result.matched_revision_mean == pytest.approx(0.0)
    assert result.matched_contribution == pytest.approx(0.0)
    assert result.composition_contribution == pytest.approx(result.total_change)
    assert result.composition_share == pytest.approx(1.0)


def test_revision_requires_analyst_identity() -> None:
    prev = [vintage(None, 1.0, dt(2024, 1, 10), source="R1")]
    curr = [vintage(None, 1.2, dt(2024, 3, 10), source="R1")]
    result = forecast_revision(
        prev,
        curr,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        prev_cutoff=dt(2024, 2, 1),
        curr_cutoff=dt(2024, 4, 1),
    )
    assert result.status == "UNKNOWN"
    assert result.reason == "ANALYST_IDENTITY_MISSING"
    assert result.matched_n == 0


def test_revision_cutoff_order_is_refused() -> None:
    with pytest.raises(InputContractError, match="curr_cutoff must be after prev_cutoff"):
        forecast_revision(
            [vintage("A", 1.0, dt(2024, 1, 10))],
            [vintage("A", 1.2, dt(2024, 3, 10))],
            target_fiscal_year=2024,
            target_period="FY",
            currency=CURRENCY,
            eps_basis=BASIS,
            prev_cutoff=dt(2024, 4, 1),
            curr_cutoff=dt(2024, 4, 1),
        )


def _sue_series(*, published: datetime | None = None) -> list[QuarterlyEPS]:
    stamp = published or dt(2023, 4, 30)
    values = {
        (2021, 1): 1.0,
        (2021, 2): 1.0,
        (2021, 3): 1.0,
        (2021, 4): 1.0,
        (2022, 1): 1.1,
        (2022, 2): 1.2,
        (2022, 3): 1.3,
        (2022, 4): 1.4,
        (2023, 1): 1.9,
    }
    return [
        QuarterlyEPS(
            fiscal_year=fy,
            fiscal_quarter=quarter,
            value=value,
            published_at=stamp,
            currency="CNY",
        )
        for (fy, quarter), value in sorted(values.items())
    ]


def test_sue_seasonal_hand_calculation() -> None:
    result = sue_seasonal(
        _sue_series(),
        current_fiscal_year=2023,
        current_fiscal_quarter=1,
        cutoff=dt(2023, 5, 1),
    )
    diffs = [0.1, 0.2, 0.3, 0.4]
    expected_std = statistics.stdev(diffs)
    assert result.status == "COMPUTED"
    assert result.current_diff == pytest.approx(0.8)
    assert result.historical_std == pytest.approx(expected_std)
    assert result.value == pytest.approx(0.8 / expected_std)
    assert result.metric_id == "SUE_SEASONAL"
    assert result.is_consensus_sue is False


def test_sue_insufficient_history_is_unknown() -> None:
    series = [
        point
        for point in _sue_series()
        if not (point.fiscal_year == 2021 and point.fiscal_quarter in (1, 2))
    ]
    result = sue_seasonal(
        series,
        current_fiscal_year=2023,
        current_fiscal_quarter=1,
        cutoff=dt(2023, 5, 1),
    )
    assert result.status == "UNKNOWN"
    assert result.reason == "INSUFFICIENT_HISTORY"
    assert result.value is None


def test_sue_refuses_cumulative_eps() -> None:
    series = _sue_series()
    series[0] = QuarterlyEPS(
        fiscal_year=2021,
        fiscal_quarter=1,
        value=1.0,
        published_at=dt(2023, 4, 30),
        currency="CNY",
        is_single_quarter=False,
    )
    with pytest.raises(InputContractError, match="single-quarter"):
        sue_seasonal(
            series,
            current_fiscal_year=2023,
            current_fiscal_quarter=1,
            cutoff=dt(2023, 5, 1),
        )


def test_sue_zero_std_is_undefined() -> None:
    values = {
        (2021, 1): 1.0,
        (2021, 2): 1.0,
        (2021, 3): 1.0,
        (2021, 4): 1.0,
        (2022, 1): 1.1,
        (2022, 2): 1.1,
        (2022, 3): 1.1,
        (2022, 4): 1.1,
        (2023, 1): 1.2,
    }
    series = [
        QuarterlyEPS(
            fiscal_year=fy,
            fiscal_quarter=quarter,
            value=value,
            published_at=dt(2023, 4, 30),
            currency="CNY",
        )
        for (fy, quarter), value in sorted(values.items())
    ]
    result = sue_seasonal(
        series,
        current_fiscal_year=2023,
        current_fiscal_quarter=1,
        cutoff=dt(2023, 5, 1),
    )
    assert result.status == "UNDEFINED"
    assert result.reason == "ZERO_HISTORICAL_STD"
    assert result.value is None


def test_sue_current_quarter_after_cutoff_is_pit_blocked() -> None:
    result = sue_seasonal(
        _sue_series(published=dt(2023, 5, 2)),
        current_fiscal_year=2023,
        current_fiscal_quarter=1,
        cutoff=dt(2023, 5, 1),
    )
    assert result.status == "PIT_BLOCKED"


def frozen(
    *,
    forecast_id: str = "F1",
    identity: str = "SELF_FORECAST",
    value: float | None = 1.1,
    low: float | None = None,
    high: float | None = None,
    frozen_at: datetime | None = None,
    precision: str = "DATETIME",
    metric: str = "EPS",
    basis: str = BASIS,
    independent_source_id: str | None = None,
    copied_from: str | None = None,
    fingerprint: str | None = None,
) -> FrozenForecast:
    stamp = frozen_at or dt(2024, 1, 15)
    return FrozenForecast(
        forecast_id=forecast_id,
        identity=identity,
        target_fiscal_year=2024,
        target_period="FY",
        metric=metric,
        currency=CURRENCY,
        basis=basis,
        point_value=value,
        low_value=low,
        high_value=high,
        frozen_at=stamp,
        frozen_precision=precision,
        source_ref=f"ref:{forecast_id}",
        independent_source_id=independent_source_id,
        copied_from=copied_from,
        content_fingerprint=fingerprint,
    )


def actual_metric(
    value: float = 1.2,
    *,
    metric: str = "EPS",
    basis: str = BASIS,
    published: datetime | None = None,
) -> ActualMetric:
    stamp = published or dt(2024, 3, 30)
    return ActualMetric(
        fiscal_year=2024,
        period="FY",
        metric=metric,
        currency=CURRENCY,
        basis=basis,
        value=value,
        published_at=stamp,
    )


def test_self_forecast_before_cutoff_compares_to_actual() -> None:
    result = compare_frozen_forecast(
        frozen(value=1.1),
        actual_metric(1.2),
        cutoff=CUTOFF,
    )
    assert result.status == "COMPUTED"
    assert result.identity == "SELF_FORECAST"
    assert result.signed_error == pytest.approx(-0.1)
    assert result.absolute_error == pytest.approx(0.1)
    assert result.is_independent is True


def test_self_forecast_after_cutoff_is_pit_blocked() -> None:
    result = compare_frozen_forecast(
        frozen(frozen_at=dt(2024, 4, 2)),
        actual_metric(1.2),
        cutoff=CUTOFF,
    )
    assert result.status == "PIT_BLOCKED"
    assert result.signed_error is None


def test_date_precision_frozen_on_cutoff_day_is_pit_blocked() -> None:
    result = compare_frozen_forecast(
        frozen(frozen_at=dt(2024, 4, 1), precision="DATE"),
        actual_metric(1.2),
        cutoff=CUTOFF,
    )
    assert result.status == "PIT_BLOCKED"
    assert result.reason == "SAME_DAY_DATE_PRECISION"


def test_company_guidance_range_positions() -> None:
    below = compare_frozen_forecast(
        frozen(
            forecast_id="G1",
            identity="COMPANY_GUIDANCE",
            value=None,
            low=1.3,
            high=1.4,
        ),
        actual_metric(1.2),
        cutoff=CUTOFF,
    )
    inside = compare_frozen_forecast(
        frozen(
            forecast_id="G2",
            identity="COMPANY_GUIDANCE",
            value=None,
            low=1.1,
            high=1.3,
        ),
        actual_metric(1.2),
        cutoff=CUTOFF,
    )
    above = compare_frozen_forecast(
        frozen(
            forecast_id="G3",
            identity="COMPANY_GUIDANCE",
            value=None,
            low=1.0,
            high=1.15,
        ),
        actual_metric(1.2),
        cutoff=CUTOFF,
    )
    assert below.range_position == "BELOW_RANGE"
    assert below.distance_to_range == pytest.approx(0.1)
    assert inside.range_position == "IN_RANGE"
    assert inside.distance_to_range == pytest.approx(0.0)
    assert above.range_position == "ABOVE_RANGE"
    assert above.distance_to_range == pytest.approx(0.05)
    assert above.identity == "COMPANY_GUIDANCE"
    assert above.consensus_midpoint_used is True


def test_guidance_copies_do_not_inflate_independent_sample() -> None:
    forecasts = [
        frozen(
            forecast_id="G1",
            identity="COMPANY_GUIDANCE",
            value=None,
            low=1.0,
            high=1.2,
            independent_source_id="GUID-1",
        ),
        frozen(
            forecast_id="G2",
            identity="COMPANY_GUIDANCE",
            value=None,
            low=1.0,
            high=1.2,
            independent_source_id="GUID-1",
        ),
        frozen(
            forecast_id="G3",
            identity="COMPANY_GUIDANCE",
            value=None,
            low=1.1,
            high=1.3,
            independent_source_id="GUID-2",
        ),
    ]
    result = dedupe_frozen_forecasts(forecasts)
    assert result.n_raw == 3
    assert result.n_independent == 2
    group = next(item for item in result.groups if item["group_key"] == "SOURCE:GUID-1")
    assert group["n_members"] == 2
    assert group["duplicate_members"] == 1


def test_copied_forecast_is_not_independent() -> None:
    result = compare_frozen_forecast(
        frozen(forecast_id="G2", identity="COMPANY_GUIDANCE", copied_from="G1"),
        actual_metric(1.2),
        cutoff=CUTOFF,
    )
    assert result.is_independent is False


def test_frozen_forecast_metric_mismatch_is_refused() -> None:
    with pytest.raises(InputContractError, match="metric mismatch"):
        compare_frozen_forecast(
            frozen(metric="NET_PROFIT"),
            actual_metric(1.2, metric="EPS"),
            cutoff=CUTOFF,
        )


def test_frozen_forecast_basis_mismatch_is_refused() -> None:
    with pytest.raises(InputContractError, match="basis mismatch"):
        compare_frozen_forecast(
            frozen(basis="BASIC"),
            actual_metric(1.2, basis=BASIS),
            cutoff=CUTOFF,
        )


def test_frozen_forecast_identity_must_not_be_analyst() -> None:
    with pytest.raises(InputContractError, match="SELF_FORECAST or COMPANY_GUIDANCE"):
        frozen(identity="ANALYST")


def test_dcf_hand_calculation() -> None:
    point = equity_value_per_share(
        dcf_positive(),
        terminal_growth=0.03,
        discount_rate=0.1,
    )
    assert point.status == "COMPUTED"
    assert point.value_per_share == pytest.approx(151.948051948, rel=1e-9)
    assert point.pv_explicit == pytest.approx(181.818181818, rel=1e-9)
    assert point.pv_terminal == pytest.approx(1337.66233766, rel=1e-9)


def test_dcf_growth_not_less_than_discount_rate_is_undefined() -> None:
    point = equity_value_per_share(
        dcf_positive(),
        terminal_growth=0.1,
        discount_rate=0.1,
    )
    assert point.status == "UNDEFINED"
    assert point.reason == "TERMINAL_GROWTH_NOT_LESS_THAN_DISCOUNT_RATE"
    assert point.value_per_share is None


def test_dcf_non_positive_discount_rate_is_undefined() -> None:
    point = equity_value_per_share(
        dcf_positive(),
        terminal_growth=0.03,
        discount_rate=0.0,
    )
    assert point.status == "UNDEFINED"
    assert point.reason == "DISCOUNT_RATE_NOT_POSITIVE"


def test_dcf_growth_at_or_below_negative_one_is_undefined() -> None:
    point = equity_value_per_share(
        dcf_positive(),
        terminal_growth=-1.0,
        discount_rate=0.1,
    )
    assert point.status == "UNDEFINED"
    assert point.reason == "GROWTH_RATE_NOT_ABOVE_NEGATIVE_ONE"
    result = implied_growth(
        dcf_positive(),
        discount_rate=0.1,
        g_min=-1.5,
        g_max=0.05,
    )
    assert result.status == "UNDEFINED"
    assert result.reason == "GROWTH_BOUND_NOT_ABOVE_NEGATIVE_ONE"


def test_dcf_etf_is_not_applicable() -> None:
    inputs = DcfInputs(
        entity_kind="ETF",
        fcfe=(100.0,),
        diluted_shares=10.0,
        price=10.0,
        currency="CNY",
        as_of=date(2024, 4, 1),
    )
    applicable, reason = dcf_applicability(inputs)
    assert applicable is False
    assert reason == "ETF_COMPANY_DCF_NOT_APPLICABLE"
    point = equity_value_per_share(
        inputs,
        terminal_growth=0.03,
        discount_rate=0.1,
    )
    assert point.status == "NOT_APPLICABLE"
    assert point.value_per_share is None


def test_dcf_financial_firm_is_not_applicable() -> None:
    inputs = DcfInputs(
        entity_kind="FINANCIAL",
        fcfe=(100.0,),
        diluted_shares=10.0,
        price=10.0,
        currency="CNY",
        as_of=date(2024, 4, 1),
    )
    point = equity_value_per_share(
        inputs,
        terminal_growth=0.03,
        discount_rate=0.1,
    )
    assert point.status == "NOT_APPLICABLE"
    assert point.reason == "FINANCIAL_FIRM_FCFE_NOT_APPLICABLE"


def test_dcf_negative_fcfe_is_flagged_but_computed() -> None:
    point = equity_value_per_share(
        dcf_mixed_sign(),
        terminal_growth=0.0,
        discount_rate=0.6,
    )
    assert point.status == "COMPUTED"
    assert point.negative_fcfe is True
    assert "NEGATIVE_FCFE" in point.flags


def test_implied_growth_unique_root_is_conditional_not_market_expectation() -> None:
    inputs = dcf_positive()
    result = implied_growth(
        inputs,
        discount_rate=0.1,
        g_min=-0.05,
        g_max=0.09,
    )
    assert result.status == "SOLVED_CONDITIONAL"
    assert result.value == pytest.approx(0.03, abs=1e-6)
    assert result.conditional_on["discount_rate"] == pytest.approx(0.1)
    assert result.as_dict()["unique_market_expectation"] is None
    assert "not a unique market expectation" in result.as_dict()["note"]


def test_implied_growth_no_solution() -> None:
    inputs = DcfInputs(
        entity_kind="STOCK",
        fcfe=(100.0, 110.0),
        diluted_shares=10.0,
        price=10000.0,
        currency="CNY",
        as_of=date(2024, 4, 1),
    )
    result = implied_growth(
        inputs,
        discount_rate=0.1,
        g_min=-0.05,
        g_max=0.09,
    )
    assert result.status == "NO_SOLUTION"
    assert result.value is None


def test_implied_growth_bound_above_discount_rate_is_undefined() -> None:
    result = implied_growth(
        dcf_positive(),
        discount_rate=0.1,
        g_min=0.0,
        g_max=0.2,
    )
    assert result.status == "UNDEFINED"
    assert result.reason == "GROWTH_BOUND_NOT_BELOW_DISCOUNT_RATE"


def test_implied_growth_flat_when_terminal_fcfe_is_zero() -> None:
    inputs = DcfInputs(
        entity_kind="STOCK",
        fcfe=(100.0, 0.0),
        diluted_shares=1.0,
        price=90.909090909,
        currency="CNY",
        as_of=date(2024, 4, 1),
    )
    result = implied_growth(
        inputs,
        discount_rate=0.1,
        g_min=0.0,
        g_max=0.09,
    )
    assert result.status == "UNDEFINED"
    assert result.reason == "FLAT_IN_GROWTH_ALL_G"


def test_implied_discount_rate_multiple_roots_is_not_a_unique_value() -> None:
    result = implied_discount_rate(
        dcf_mixed_sign(),
        terminal_growth=0.0,
        k_min=0.05,
        k_max=10.0,
    )
    assert result.status == "MULTIPLE_SOLUTIONS"
    assert len(result.roots) >= 2
    assert result.value is None
    assert result.as_dict()["unique_market_expectation"] is None


def test_implied_discount_rate_unique_root() -> None:
    result = implied_discount_rate(
        dcf_positive(),
        terminal_growth=0.03,
        k_min=0.05,
        k_max=0.5,
    )
    assert result.status == "SOLVED_CONDITIONAL"
    assert result.value == pytest.approx(0.1, abs=1e-6)


def test_risk_premium_translation() -> None:
    inputs = DcfInputs(
        entity_kind="STOCK",
        fcfe=(100.0, 110.0),
        diluted_shares=10.0,
        price=151.948051948,
        currency="CNY",
        as_of=date(2024, 4, 1),
        risk_free_rate=0.03,
        beta=1.2,
        equity_risk_premium=0.06,
    )
    translated = implied_risk_premium(inputs, 0.1)
    assert translated["status"] == "COMPUTED"
    assert translated["risk_premium"] == pytest.approx(0.07)
    assert translated["implied_equity_risk_premium"] == pytest.approx(0.07 / 1.2)
    assert k_from_capm(0.03, 1.2, 0.06) == pytest.approx(0.102)
    assert k_from_rf_plus_premium(0.03, 0.07) == pytest.approx(0.1)


def _mixed_sign_k_grid() -> list[float]:
    return [
        0.05,
        0.1,
        0.2,
        0.3,
        0.4,
        0.45,
        0.5,
        0.52,
        0.54,
        0.55,
        0.56,
        0.57,
        0.58,
        0.585,
        0.59,
        0.592,
        0.594,
        0.596,
        0.598,
        0.6,
        0.602,
        0.605,
        0.61,
        0.62,
        0.65,
        0.7,
        0.8,
        1.0,
        1.5,
        2.0,
        3.0,
        4.0,
        5.0,
        6.0,
        7.0,
        8.0,
        8.5,
        9.0,
        10.0,
    ]


def test_sensitivity_grid_detects_multiple_regions() -> None:
    grid = sensitivity_grid(
        dcf_mixed_sign(),
        g_values=[0.0, 0.005, 0.01],
        k_values=_mixed_sign_k_grid(),
        rel_tol=0.05,
    )
    assert grid.status == "MULTIPLE_REGIONS"
    assert len(grid.components) >= 2
    assert grid.implied_g_range is not None
    assert grid.as_dict()["unique_implied_growth"] is None
    assert grid.as_dict()["unique_market_expectation"] is None


def test_sensitivity_grid_no_solution() -> None:
    inputs = DcfInputs(
        entity_kind="STOCK",
        fcfe=(100.0, 110.0),
        diluted_shares=10.0,
        price=1_000_000.0,
        currency="CNY",
        as_of=date(2024, 4, 1),
    )
    grid = sensitivity_grid(
        inputs,
        g_values=[0.0, 0.03, 0.05],
        k_values=[0.08, 0.1, 0.12],
    )
    assert grid.status == "NO_SOLUTION"
    assert grid.implied_g_range is None


def test_sensitivity_grid_unique_region_and_interval_comparison() -> None:
    grid = sensitivity_grid(
        dcf_positive(),
        g_values=[0.02, 0.03, 0.04],
        k_values=[0.09, 0.1, 0.11],
        rel_tol=0.01,
    )
    assert grid.status == "UNIQUE_REGION"
    overlap = compare_independent_interval(
        grid,
        independent_low=0.025,
        independent_high=0.035,
    )
    assert overlap.status == "OVERLAPPING_INCONCLUSIVE"
    assert overlap.overlap is True
    divergent = compare_independent_interval(
        grid,
        independent_low=0.06,
        independent_high=0.07,
    )
    assert divergent.status == "DIVERGENT_NOT_MISPRICING_PROOF"
    assert divergent.overlap is False


def test_reverse_dcf_scenarios_always_returns_two_dimensional_set() -> None:
    inputs = DcfInputs(
        entity_kind="STOCK",
        fcfe=(100.0, 110.0),
        diluted_shares=10.0,
        price=151.94805194805195,
        currency="CNY",
        as_of=date(2024, 4, 1),
        discount_rate=0.1,
        terminal_growth=0.03,
    )
    result = reverse_dcf_scenarios(
        inputs,
        g_values=[0.02, 0.03, 0.04],
        k_values=[0.09, 0.1, 0.11],
        independent_growth_interval=(0.025, 0.035),
        rel_tol=0.01,
    )
    assert result["feasible_set"]["status"] == "UNIQUE_REGION"
    assert result["conditional_implied_growth"]["status"] == "SOLVED_CONDITIONAL"
    assert result["independent_interval_comparison"]["status"] == "OVERLAPPING_INCONCLUSIVE"
    assert result["unique_market_expectation"] is None
    assert result["feasible_set"]["unique_implied_growth"] is None


def test_sensitivity_grid_etf_is_not_applicable() -> None:
    inputs = DcfInputs(
        entity_kind="ETF",
        fcfe=(100.0,),
        diluted_shares=10.0,
        price=10.0,
        currency="CNY",
        as_of=date(2024, 4, 1),
    )
    grid = sensitivity_grid(
        inputs,
        g_values=[0.0, 0.03],
        k_values=[0.08, 0.1],
    )
    assert grid.status == "NOT_APPLICABLE"
    comparison = compare_independent_interval(
        grid,
        independent_low=0.0,
        independent_high=0.05,
    )
    assert comparison.status == "NOT_APPLICABLE"


def _weekdays(start: date, count: int) -> list[date]:
    days: list[date] = []
    current = start
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


def _event_series() -> tuple[dict[date, float], dict[date, float], date]:
    days = _weekdays(date(2024, 1, 1), 220)
    event_day = days[150]
    market: dict[date, float] = {}
    stock: dict[date, float] = {}
    for index, day in enumerate(days):
        market_ret = 0.001 + 0.002 * ((index % 5) - 2)
        market[day] = market_ret
        abnormal = 0.01 if day == event_day else 0.0
        stock[day] = 0.0005 + 1.2 * market_ret + abnormal
    return stock, market, event_day


def test_event_study_hand_calculation() -> None:
    stock, market, event_day = _event_series()
    result = event_study(
        stock,
        market,
        event_day,
        config=EventStudyConfig(
            estimation_start=-60,
            estimation_end=-11,
            event_start=-1,
            event_end=1,
            min_estimation_obs=30,
        ),
    )
    assert result.status == "COMPUTED"
    assert result.alpha == pytest.approx(0.0005, abs=1e-9)
    assert result.beta == pytest.approx(1.2, abs=1e-9)
    assert result.car == pytest.approx(0.01, abs=1e-9)
    assert result.n_event == 3


def test_event_study_rejects_overlapping_windows() -> None:
    with pytest.raises(InputContractError, match="estimation window must end before"):
        EventStudyConfig(
            estimation_start=-60,
            estimation_end=-1,
            event_start=-1,
            event_end=1,
        )


def test_event_study_insufficient_estimation_data_is_unknown() -> None:
    days = _weekdays(date(2024, 1, 1), 20)
    event_day = days[-1]
    stock = {day: 0.001 for day in days}
    market = {day: 0.001 + 0.001 * (index % 3) for index, day in enumerate(days)}
    result = event_study(
        stock,
        market,
        event_day,
        config=EventStudyConfig(
            estimation_start=-10,
            estimation_end=-2,
            event_start=-1,
            event_end=1,
            min_estimation_obs=10,
        ),
    )
    assert result.status == "UNKNOWN"
    assert result.reason == "INSUFFICIENT_ESTIMATION_OBSERVATIONS"


def test_event_study_right_censored_window() -> None:
    days = _weekdays(date(2024, 1, 1), 200)
    event_day = days[-2]
    market = {day: 0.001 + 0.001 * (index % 4) for index, day in enumerate(days)}
    stock = {day: 0.0005 + 1.1 * market[day] for day in days}
    result = event_study(
        stock,
        market,
        event_day,
        config=EventStudyConfig(
            estimation_start=-40,
            estimation_end=-5,
            event_start=0,
            event_end=5,
            min_estimation_obs=20,
        ),
    )
    assert result.status == "RIGHT_CENSORED"
    assert result.n_event == 2
    assert result.car is not None


def test_disclosure_mapping_after_close_and_date_precision() -> None:
    days = [date(2024, 1, 8), date(2024, 1, 9), date(2024, 1, 10)]
    same_day = map_disclosure_to_event_day(
        dt(2024, 1, 9, 10, 0),
        "DATETIME",
        days,
    )
    after_close = map_disclosure_to_event_day(
        dt(2024, 1, 9, 16, 0),
        "DATETIME",
        days,
    )
    date_only = map_disclosure_to_event_day(date(2024, 1, 9), "DATE", days)
    assert same_day.status == "SAME_DAY"
    assert same_day.event_day == date(2024, 1, 9)
    assert after_close.status == "NEXT_DAY_AFTER_CLOSE"
    assert after_close.event_day == date(2024, 1, 10)
    assert date_only.status == "DATE_CONSERVATIVE_NEXT_DAY"
    assert date_only.event_day == date(2024, 1, 10)


def test_forecast_error_metrics_normal() -> None:
    metrics = forecast_error_metrics([1.0, 2.0], [1.1, 1.9])
    assert metrics["n"] == 2
    assert metrics["mae"] == pytest.approx(0.1)
    assert metrics["signed_bias"] == pytest.approx(0.0)
    assert metrics["rmse"] == pytest.approx(0.1)
    assert metrics["mape"] == pytest.approx(0.075)
    assert metrics["mape_status"] == "COMPUTED"


def test_forecast_error_metrics_disables_mape_near_zero_eps() -> None:
    metrics = forecast_error_metrics([0.005, 1.0], [0.01, 1.0])
    assert metrics["mae"] == pytest.approx(0.0025)
    assert metrics["signed_bias"] == pytest.approx(0.0025)
    assert metrics["mape"] is None
    assert metrics["mape_status"] == "UNDEFINED_NEAR_ZERO_OR_NEGATIVE"


def test_forecast_error_metrics_disables_mape_for_negative_eps() -> None:
    metrics = forecast_error_metrics([-1.0, 2.0], [-0.9, 2.0])
    assert metrics["mape"] is None
    assert metrics["mape_status"] == "UNDEFINED_NEAR_ZERO_OR_NEGATIVE"


def test_balanced_accuracy_and_brier() -> None:
    accuracy = balanced_accuracy([1, 0, 1, 0], [1, 0, 0, 0])
    assert accuracy["balanced_accuracy"] == pytest.approx((1.0 + 2 / 3) / 2)
    brier = brier_score([0.9, 0.1], [1, 0])
    assert brier["brier"] == pytest.approx(0.01)


def _protocol_payload() -> dict[str, Any]:
    grid = sensitivity_grid(
        dcf_mixed_sign(),
        g_values=[0.0, 0.005, 0.01],
        k_values=_mixed_sign_k_grid(),
        rel_tol=0.05,
    )
    surprise = eps_surprise_cons(
        actual_eps(1.2, dt(2024, 3, 30)),
        consensus_snapshot(
            [
                vintage("A", 1.0, dt(2024, 1, 10)),
                vintage("B", 1.1, dt(2024, 1, 11)),
                vintage("C", 1.2, dt(2024, 1, 12)),
            ],
            target_fiscal_year=2024,
            target_period="FY",
            currency=CURRENCY,
            eps_basis=BASIS,
            cutoff=CUTOFF,
        ),
        cutoff=CUTOFF,
    )
    comparison = compare_frozen_forecast(
        frozen(value=1.1),
        actual_metric(1.2),
        cutoff=CUTOFF,
    )
    return build_expectation_gap(
        bundle_id="TEST-IDEA005-001",
        entity_refs=[{"kind": "STOCK", "id": "600519.SH", "version": "test"}],
        cutoff=CUTOFF,
        branches={
            "consensus": surprise.as_dict(),
            "self_forecast": comparison.as_dict(),
            "company_guidance": {
                "status": "NOT_APPLICABLE",
                "value": None,
                "reason": "NO_GUIDANCE",
            },
            "implied_valuation": grid.as_dict(),
        },
        unknowns=["合成测试，不是真实市场结论"],
    )


def test_candidate_protocol_required_fields_and_validation() -> None:
    payload = _protocol_payload()
    assert payload["schema_id"] == "idea.expectation-gap@0.1"
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["formal_proof"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["calibration_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert payload["branches"]["event_study"]["status"] == "NOTRUN"
    assert payload["consensus"]["status"] == "COMPUTED"
    assert payload["implied_branches"]["status"] == "MULTIPLE_REGIONS"
    assert payload["sensitivity"]["status"] == "MULTIPLE_REGIONS"
    assert payload["vintage_refs"] == []
    assert validate_expectation_gap(payload) == []
    json.dumps(payload)
    assert_no_single_market_expectation(payload)


def test_candidate_multiple_regions_has_no_unique_market_expectation() -> None:
    payload = _protocol_payload()
    implied = payload["branches"]["implied_valuation"]
    assert implied["status"] == "MULTIPLE_REGIONS"
    assert implied["unique_implied_growth"] is None
    assert implied["unique_market_expectation"] is None
    assert any("多个不相连" in item for item in payload["unknowns"])


def test_candidate_rejects_a_single_market_expectation() -> None:
    payload = _protocol_payload()
    payload["market_expectation"] = 0.03
    assert validate_expectation_gap(payload) != []
    with pytest.raises(InputContractError):
        assert_no_single_market_expectation(payload)


def test_candidate_rejects_unique_growth_under_multiple_regions() -> None:
    payload = _protocol_payload()
    payload["branches"]["implied_valuation"]["unique_implied_growth"] = 0.03
    assert validate_expectation_gap(payload) != []


def test_candidate_rejects_value_on_unknown_branch() -> None:
    payload = _protocol_payload()
    payload["branches"]["company_guidance"] = {
        "status": "UNKNOWN",
        "value": 0.0,
        "reason": "X",
    }
    assert validate_expectation_gap(payload) != []


def test_candidate_rejects_zero_surprise_on_not_testable_branch() -> None:
    payload = _protocol_payload()
    payload["branches"]["consensus"] = {
        "status": "NOT_TESTABLE",
        "standardized_surprise": 0.0,
        "raw_eps_diff": None,
        "reason": "NO_PRIOR_CONSENSUS",
    }
    assert validate_expectation_gap(payload) != []


def test_candidate_allows_raw_eps_diff_on_unknown_consensus() -> None:
    payload = _protocol_payload()
    payload["branches"]["consensus"] = {
        "status": "UNKNOWN",
        "standardized_surprise": None,
        "raw_eps_diff": 0.1,
        "reason": "INSUFFICIENT_SAMPLE",
    }
    assert validate_expectation_gap(payload) == []


def test_future_vintage_does_not_change_earlier_consensus() -> None:
    base = [
        vintage("A", 1.0, dt(2024, 1, 10)),
        vintage("B", 1.1, dt(2024, 1, 11)),
        vintage("C", 1.2, dt(2024, 1, 12)),
    ]
    before = consensus_snapshot(
        base,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    after = consensus_snapshot(
        base + [vintage("D", 9.9, dt(2024, 4, 2))],
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    assert before.median == after.median
    assert after.n_future_excluded == 1


def test_future_revision_does_not_change_current_snapshot() -> None:
    prev = [vintage("A", 1.0, dt(2024, 1, 10))]
    curr = [vintage("A", 1.2, dt(2024, 3, 10))]
    first = forecast_revision(
        prev,
        curr,
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        prev_cutoff=dt(2024, 2, 1),
        curr_cutoff=dt(2024, 4, 1),
    )
    second = forecast_revision(
        prev,
        curr + [vintage("A", 9.0, dt(2024, 4, 2))],
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        prev_cutoff=dt(2024, 2, 1),
        curr_cutoff=dt(2024, 4, 1),
    )
    assert first.curr_mean == second.curr_mean
    assert first.matched_revision_mean == second.matched_revision_mean


def test_all_result_objects_are_json_serializable() -> None:
    consensus = consensus_snapshot(
        [
            vintage("A", 1.0, dt(2024, 1, 10)),
            vintage("B", 1.1, dt(2024, 1, 11)),
            vintage("C", 1.2, dt(2024, 1, 12)),
        ],
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        cutoff=CUTOFF,
    )
    surprise = eps_surprise_cons(
        actual_eps(1.2, dt(2024, 3, 30)),
        consensus,
        cutoff=CUTOFF,
    )
    revision = forecast_revision(
        [vintage("A", 1.0, dt(2024, 1, 10))],
        [vintage("A", 1.2, dt(2024, 3, 10))],
        target_fiscal_year=2024,
        target_period="FY",
        currency=CURRENCY,
        eps_basis=BASIS,
        prev_cutoff=dt(2024, 2, 1),
        curr_cutoff=dt(2024, 4, 1),
    )
    grid = sensitivity_grid(
        dcf_mixed_sign(),
        g_values=[0.0, 0.005, 0.01],
        k_values=_mixed_sign_k_grid(),
        rel_tol=0.05,
    )
    for payload in (
        consensus.as_dict(),
        surprise.as_dict(),
        revision.as_dict(),
        grid.as_dict(),
    ):
        json.dumps(payload)


def test_config_rejects_unsupported_dispersion() -> None:
    with pytest.raises(InputContractError, match="SAMPLE_STD"):
        Idea005Config(dispersion_method="IQR")


def make_config() -> WorkbenchConfig:
    return load_expectation_config()


def synthetic_financials() -> list[dict[str, Any]]:
    """Four years of cumulative reports with a clean share-split-free base."""

    rows: list[dict[str, Any]] = []
    profits = {
        (2022, 1): 100.0,
        (2022, 2): 210.0,
        (2022, 3): 330.0,
        (2022, 4): 460.0,
        (2023, 1): 120.0,
        (2023, 2): 250.0,
        (2023, 3): 390.0,
        (2023, 4): 540.0,
        (2024, 1): 150.0,
        (2024, 2): 310.0,
        (2024, 3): 480.0,
        (2024, 4): 660.0,
        (2025, 1): 180.0,
        (2025, 2): 380.0,
        (2025, 3): 600.0,
        (2025, 4): 820.0,
    }
    types = {1: "一季报", 2: "中报", 3: "三季报", 4: "年报"}
    notices = {
        (2022, 1): "2022-04-28",
        (2022, 2): "2022-08-28",
        (2022, 3): "2022-10-28",
        (2022, 4): "2023-03-28",
        (2023, 1): "2023-04-28",
        (2023, 2): "2023-08-28",
        (2023, 3): "2023-10-28",
        (2023, 4): "2024-03-28",
        (2024, 1): "2024-04-28",
        (2024, 2): "2024-08-28",
        (2024, 3): "2024-10-28",
        (2024, 4): "2025-03-28",
        (2025, 1): "2025-04-28",
        (2025, 2): "2025-08-28",
        (2025, 3): "2025-10-28",
        (2025, 4): "2026-03-28",
    }
    for (year, quarter), profit in sorted(profits.items()):
        month_day = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}[quarter]
        rows.append(
            {
                "report_date": f"{year}-{month_day}",
                "report_type": types[quarter],
                "notice_date": notices[(year, quarter)],
                "parent_net_profit": profit,
                "eps_basic": profit / 100.0,
                "bps": 10.0 + year - 2022,
                "roe_weighted": 10.0,
            }
        )
    return rows


def synthetic_bars(
    days: int = 30,
    start: str = "2024-01-02",
    step: float = 0.002,
) -> list[dict[str, Any]]:
    current = date.fromisoformat(start)
    bars: list[dict[str, Any]] = []
    price = 10.0
    for _ in range(days):
        bars.append(
            {
                "date": current.isoformat(),
                "close": price,
                "open": price,
                "high": price,
                "low": price,
                "volume": 1000.0,
            }
        )
        price *= 1.0 + step
        current += timedelta(days=1)
    return bars


def synthetic_entry(kind: str = "STOCK") -> dict[str, Any]:
    return {
        "symbol": "000001.SZ" if kind == "FINANCIAL" else "000002.SZ",
        "name": "测试股",
        "kind": kind,
        "sector": "测试",
        "snapshot": {
            "price_unadjusted": 82.0,
            "price_basis": "UNADJUSTED",
            "pe_ttm": 10.0,
            "pb": 82.0 / 13.0,
            "total_mcap_yi": 100.0,
            "total_shares": 100.0,
        },
        "financials": synthetic_financials(),
        "hfq_bars": synthetic_bars(),
        "index_bars": synthetic_bars(step=0.001),
    }


def synthetic_cache() -> dict[str, Any]:
    symbols = (
        "002594.SZ",
        "002371.SZ",
        "002463.SZ",
        "002048.SZ",
        "600036.SH",
    )
    pilot_stocks: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        kind = "FINANCIAL" if symbol == "600036.SH" else "STOCK"
        entry = synthetic_entry(kind)
        entry["symbol"] = symbol
        pilot_stocks[symbol] = entry
    return {
        "generated_at_local": "2026-12-15T00:00:00",
        "index": {"symbol": "000300.SH", "bars": synthetic_bars(step=0.001)},
        "pilot_stocks": pilot_stocks,
    }


def test_config_is_proposed_and_uncalibrated() -> None:
    payload = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["formal_proof"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["calibration_status"] == CALIBRATION


def test_load_config_reads_cutoff() -> None:
    config = make_config()
    assert config.cutoff == WORKBENCH_CUTOFF
    assert config.years == 5
    assert DEFAULT_CONFIG_PATH.is_file()
    assert DEFAULT_CONFIG_PATH.parent.name == "configs"
    assert DEFAULT_CONFIG_PATH.parents[1].name == "research_audit"
    assert load_config(DEFAULT_CONFIG_PATH).cutoff == WORKBENCH_CUTOFF


def test_branch_a_is_always_not_testable() -> None:
    branch = branch_a_external_consensus()
    assert branch["status"] == "NOT_TESTABLE"
    assert branch["reason"] == "NO_FREE_HISTORICAL_CONSENSUS"
    assert branch["value"] is None
    assert branch["standardized_surprise"] is None
    assert branch["raw_eps_diff"] is None


def test_every_real_report_branch_a_not_testable() -> None:
    payload = build_workbench(synthetic_cache(), make_config())
    for symbol, report in payload["stocks"].items():
        if "error" in report:
            continue
        assert report["branch_a"]["status"] == "NOT_TESTABLE", symbol
        assert report["branch_a"]["value"] is None


def test_hfq_price_is_rejected_for_valuation_multiple() -> None:
    with pytest.raises(InputContractError, match="UNADJUSTED"):
        assert_price_basis("HFQ", "MULTIPLE")
    with pytest.raises(InputContractError, match="UNADJUSTED"):
        assert_price_basis("HFQ", "MARKET_CAP")


def test_unadjusted_price_is_rejected_for_return() -> None:
    with pytest.raises(InputContractError, match="HFQ"):
        assert_price_basis("UNADJUSTED", "RETURN")


def test_correct_basis_passes() -> None:
    assert_price_basis("UNADJUSTED", "MULTIPLE")
    assert_price_basis("HFQ", "CAR")


def test_stock_report_never_mixes_bases() -> None:
    report = build_stock_report(synthetic_entry(), make_config())
    assert report["multiples"]["price_basis"] == "UNADJUSTED"
    assert report["multiples"]["pe_ttm_model"] == pytest.approx(
        report["multiples"]["price_unadjusted"] / report["multiples"]["eps_ttm_current_basis"]
    )


def test_financial_stock_triggers_dcf_not_applicable_and_pb_roe() -> None:
    report = build_stock_report(synthetic_entry("FINANCIAL"), make_config())
    branch_c = report["branch_c"]
    assert branch_c["guard"] == "DCF_NOT_APPLICABLE_FINANCIAL"
    assert branch_c["dcf_status"] == "NOT_APPLICABLE"
    assert branch_c["dcf_reason"] == "FINANCIAL_FIRM_FCFE_NOT_APPLICABLE"
    assert branch_c["model"] == "PB_ROE_REVERSE"
    assert "analysis" in branch_c
    assert report["valuation_premises"]["model"] == "PB_ROE_REVERSE"


def test_real_cmb_triggers_financial_guard() -> None:
    """Offline synthetic replacement for the former real-pilot cache check."""

    cache = synthetic_cache()
    report = build_stock_report(
        {
            **cache["pilot_stocks"]["600036.SH"],
            "index_bars": cache["index"]["bars"],
        },
        make_config(),
    )
    assert report["branch_c"]["guard"] == "DCF_NOT_APPLICABLE_FINANCIAL"
    assert report["branch_c"]["analysis"]["current_pb"] == pytest.approx(82.0 / 13.0)
    assert report["branch_c"]["analysis"]["implied_roe_range"] is not None


def test_pb_roe_formula_round_trip() -> None:
    result = pb_roe_analysis(
        0.9,
        0.10,
        k_grid=[0.09],
        g_grid=[0.03],
        roe_band=(0.03, 0.25),
        primary={"k": 0.09, "g": 0.03},
        rel_tol=0.02,
    )
    assert result["cells"][0]["implied_roe"] == pytest.approx(0.9 * (0.09 - 0.03) + 0.03)
    assert result["neutral"]["implied_roe"] == pytest.approx(0.084)


def test_pb_roe_rejects_non_positive_pb() -> None:
    with pytest.raises(InputContractError):
        pb_roe_analysis(
            0.0,
            0.1,
            k_grid=[0.09],
            g_grid=[0.03],
            roe_band=(0.03, 0.25),
            primary={"k": 0.09, "g": 0.03},
            rel_tol=0.02,
        )


def test_two_stage_hand_calculation() -> None:
    value = two_stage_value_per_share(10.0, 0.1, 0.09, 0.03, 1.0, 2)
    pv = 10.0 * 1.1 / 1.09 + 10.0 * 1.1**2 / 1.09**2
    terminal = 10.0 * 1.1**2 * 1.03 / (0.09 - 0.03) / 1.09**2
    assert value == pytest.approx(pv + terminal)


def test_two_stage_rejects_terminal_growth_at_or_above_k() -> None:
    assert two_stage_value_per_share(10.0, 0.1, 0.09, 0.09, 1.0, 5) is None
    assert two_stage_value_per_share(10.0, 0.1, 0.09, 0.10, 1.0, 5) is None


def test_two_stage_allows_g5_above_k() -> None:
    value = two_stage_value_per_share(10.0, 0.40, 0.09, 0.03, 1.0, 5)
    assert value is not None
    assert value > 10.0


def test_two_stage_non_positive_eps_is_none() -> None:
    assert two_stage_value_per_share(-1.0, 0.1, 0.09, 0.03, 1.0, 5) is None


def test_solve_implied_growth_round_trip() -> None:
    target_price = two_stage_value_per_share(10.0, 0.15, 0.09, 0.03, 0.9, 5)
    assert target_price is not None
    result = solve_implied_growth(
        10.0,
        target_price,
        k=0.09,
        g_term=0.03,
        conversion=0.9,
        years=5,
        g_min=-0.1,
        g_max=0.9,
    )
    assert result["status"] == "SOLVED_CONDITIONAL"
    assert result["implied_g5"] == pytest.approx(0.15, abs=1e-4)


def test_solve_implied_growth_rejects_k_not_above_g_term() -> None:
    result = solve_implied_growth(
        10.0,
        100.0,
        k=0.03,
        g_term=0.03,
        conversion=0.9,
        years=5,
        g_min=-0.1,
        g_max=0.5,
    )
    assert result["status"] == "UNDEFINED"
    assert result["reason"] == "K_NOT_ABOVE_G_TERM"


def test_solve_implied_growth_no_solution_outside_range() -> None:
    result = solve_implied_growth(
        10.0,
        1_000_000.0,
        k=0.09,
        g_term=0.03,
        conversion=0.9,
        years=5,
        g_min=-0.1,
        g_max=0.5,
    )
    assert result["status"] == "NO_SOLUTION"


def test_reverse_grid_returns_monotone_band() -> None:
    eps0 = 3.0
    price = two_stage_value_per_share(eps0, 0.12, 0.09, 0.03, 0.9, 5)
    assert price is not None
    grid = reverse_two_stage_grid(
        eps0,
        price,
        k_grid=[0.06, 0.07, 0.08, 0.09, 0.10, 0.11],
        g5_grid=[-0.1 + 0.0125 * i for i in range(60)],
        g_term=0.03,
        conversion=0.9,
        years=5,
        rel_tol=0.02,
    )
    assert grid["status"] == "FEASIBLE_BAND"
    assert grid["monotone"] is True
    assert grid["implied_g5_range"][0] <= 0.12 <= grid["implied_g5_range"][1]
    for point in grid["band"]:
        assert abs(point["value"] / price - 1.0) <= 0.02


def test_reverse_grid_no_solution_for_absurd_price() -> None:
    grid = reverse_two_stage_grid(
        3.0,
        1e9,
        k_grid=[0.08, 0.09, 0.10],
        g5_grid=[-0.1 + 0.0125 * i for i in range(60)],
        g_term=0.03,
        conversion=0.9,
        years=5,
        rel_tol=0.02,
    )
    assert grid["status"] == "NO_SOLUTION"


def test_reverse_grid_non_positive_eps_not_applicable() -> None:
    grid = reverse_two_stage_grid(
        -1.0,
        10.0,
        k_grid=[0.09],
        g5_grid=[0.0, 0.1],
        g_term=0.03,
        conversion=0.9,
        years=5,
        rel_tol=0.02,
    )
    assert grid["status"] == "NOT_APPLICABLE"


def test_reverse_grid_rejects_non_positive_price() -> None:
    with pytest.raises(InputContractError):
        reverse_two_stage_grid(
            3.0,
            0.0,
            k_grid=[0.09],
            g5_grid=[0.0, 0.1],
            g_term=0.03,
            conversion=0.9,
            years=5,
            rel_tol=0.02,
        )


def test_reconstruct_ttm_uses_prior_year() -> None:
    rows = [
        row
        for row in synthetic_financials()
        if row["report_type"] != "年报" or row["report_date"] < "2025-12-31"
    ]
    ttm = reconstruct_ttm(rows)
    assert ttm is not None
    assert ttm["ttm_net_profit"] == pytest.approx(780.0)
    assert ttm["latest_period"] == "2025Q3"


def test_reconstruct_ttm_annual_is_direct() -> None:
    ttm = reconstruct_ttm(synthetic_financials())
    assert ttm is not None
    assert ttm["ttm_net_profit"] == pytest.approx(820.0)
    assert ttm["latest_period"] == "2025Q4"


def test_reconstruct_ttm_fiscal_year_is_direct() -> None:
    rows = [row for row in synthetic_financials() if row["report_type"] == "年报"]
    ttm = reconstruct_ttm(rows)
    assert ttm is not None
    assert ttm["ttm_net_profit"] == pytest.approx(820.0)
    assert ttm["latest_period"] == "2025Q4"


def test_derive_quarterly_refuses_missing_previous_period() -> None:
    rows = [row for row in synthetic_financials() if row["report_date"] != "2025-06-30"]
    series = derive_quarterly_series(rows, 100.0)
    q3 = next(item for item in series if item["period"] == "2025Q3")
    assert q3["status"] == "REFUSED_MISSING_PREVIOUS_PERIOD"
    assert q3["single_quarter_np"] is None


def test_derive_quarterly_single_quarter_values() -> None:
    series = derive_quarterly_series(synthetic_financials(), 100.0)
    q2 = next(item for item in series if item["period"] == "2025Q2")
    assert q2["single_quarter_np"] == pytest.approx(200.0)
    assert q2["eps_current_basis"] == pytest.approx(2.0)


def test_sue_uses_seasonal_difference() -> None:
    config = make_config()
    series = derive_quarterly_series(synthetic_financials(), 100.0)
    result = sue_series(series, config)
    assert result["metric_id"] == "SUE_SEASONAL"
    assert result["is_consensus_sue"] is False
    latest = result["latest"]
    assert latest["status"] == "COMPUTED"
    assert latest["diff"] == pytest.approx(0.4)
    assert latest["eps"] == pytest.approx(2.2)
    assert latest["eps_year_ago"] == pytest.approx(1.8)


def test_sue_workbench_insufficient_history_is_unknown() -> None:
    config = make_config()
    short = [row for row in synthetic_financials() if row["report_date"] >= "2024-01-01"]
    series = derive_quarterly_series(short, 100.0)
    result = sue_series(series, config)
    statuses = {item["status"] for item in result["series"]}
    assert "UNKNOWN" in statuses


def test_event_study_maps_date_precision_to_next_trading_day() -> None:
    config = make_config()
    stock = synthetic_bars(days=40)
    index = synthetic_bars(days=40, step=0.0)
    result = event_study_car(["2024-01-10"], stock, index, config)
    event = result["events"][0]
    assert event["event_day"] > "2024-01-10"
    assert event["status"] in {"COMPUTED", "PARTIAL", "RIGHT_CENSORED"}


def test_event_study_pit_excludes_post_cutoff_notice() -> None:
    config = make_config()
    stock = synthetic_bars(days=40)
    index = synthetic_bars(days=40, step=0.0)
    result = event_study_car(
        ["2026-12-16"],
        stock,
        index,
        config,
        cutoff=WORKBENCH_CUTOFF,
    )
    assert result["events"] == []
    assert result["summary"]["n_computed"] == 0


def test_event_study_excludes_future_notice_on_cutoff_date() -> None:
    config = make_config()
    stock = synthetic_bars(days=40)
    index = synthetic_bars(days=40, step=0.0)
    result = event_study_car(
        ["2026-12-15"],
        stock,
        index,
        config,
        cutoff=WORKBENCH_CUTOFF,
    )
    assert result["events"] == []


def test_derive_quarterly_respects_pit_cutoff() -> None:
    rows = synthetic_financials()
    series = derive_quarterly_series(
        rows,
        100.0,
        cutoff=datetime(2025, 9, 1),
    )
    periods = {item["period"] for item in series}
    assert "2025Q3" not in periods


def test_hfq_gap_guard_detects_implausible_drop() -> None:
    bars = [
        {"date": "2024-01-02", "close": 100.0},
        {"date": "2024-01-03", "close": 70.0},
        {"date": "2024-01-04", "close": 71.0},
    ]
    gaps = hfq_gap_guard(bars)
    assert len(gaps) == 1
    assert gaps[0]["return"] == pytest.approx(-0.30)


def test_hfq_gap_guard_ignores_normal_moves() -> None:
    bars = [
        {"date": "2024-01-02", "close": 100.0},
        {"date": "2024-01-03", "close": 90.0},
        {"date": "2024-01-04", "close": 95.0},
    ]
    assert hfq_gap_guard(bars) == []


def test_real_pilot_hfq_has_no_implausible_gaps() -> None:
    """Offline synthetic replacement for the former real-pilot cache check."""

    cache = synthetic_cache()
    for symbol, entry in cache["pilot_stocks"].items():
        gaps = hfq_gap_guard(entry["hfq_bars"])
        assert gaps == [], f"{symbol} has implausible HFQ gaps: {gaps}"
        assert len(gaps) == 0


def test_real_pilot_reconstructed_pe_matches_snapshot() -> None:
    """Offline synthetic replacement for the former real-pilot cache check."""

    cache = synthetic_cache()
    for symbol, entry in cache["pilot_stocks"].items():
        snapshot = entry["snapshot"]
        ttm = reconstruct_ttm(entry["financials"])
        if not ttm:
            continue
        eps = ttm["ttm_net_profit"] / snapshot["total_shares"]
        model_pe = snapshot["price_unadjusted"] / eps
        assert model_pe == pytest.approx(snapshot["pe_ttm"], rel=0.01), symbol


def test_full_workbench_contract_fields() -> None:
    cache = synthetic_cache()
    payload = build_workbench(cache, make_config())
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["formal_proof"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["calibration_status"] == CALIBRATION
    assert payload["n_stocks"] == 5
    for symbol, report in payload["stocks"].items():
        assert report["status"] == "PROPOSED", symbol
        assert report["authority"] is False
        assert report["formal_proof"] is False
        assert report["investment_value"] == "UNKNOWN"
        assert report["calibration_status"] == CALIBRATION


def test_full_workbench_has_valuation_premises_for_all() -> None:
    cache = synthetic_cache()
    payload = build_workbench(cache, make_config())
    for symbol, report in payload["stocks"].items():
        if "error" in report:
            continue
        premises = report["valuation_premises"]
        assert "falsifiers" in premises, symbol
        assert premises["falsifiers"]


def test_full_workbench_non_financial_use_two_stage() -> None:
    cache = synthetic_cache()
    payload = build_workbench(cache, make_config())
    for symbol in ("002594.SZ", "002371.SZ", "002463.SZ", "002048.SZ"):
        report = payload["stocks"][symbol]
        assert report["branch_c"]["model"] == "TWO_STAGE_EPS_FCFE"
        assert report["branch_c"]["status"] in {
            "FEASIBLE_BAND",
            "PARTIAL_BAND",
            "NO_SOLUTION",
        }


def test_full_workbench_overlap_uses_band_not_neutral_point() -> None:
    cache = synthetic_cache()
    payload = build_workbench(cache, make_config())
    for symbol in ("002594.SZ", "002371.SZ", "002463.SZ", "002048.SZ"):
        branch_c = payload["stocks"][symbol]["branch_c"]
        band = branch_c["implied_g5_range"]
        independent = branch_c["independent_growth_interval"]
        if band is not None and independent is not None:
            expected_overlap = not (independent[1] < band[0] or independent[0] > band[1])
            if expected_overlap:
                assert branch_c["overlap_status"] == "OVERLAPPING_INCONCLUSIVE", symbol
        conditional = branch_c.get("conditional_comparison")
        if conditional:
            assert conditional["stance"] in {
                "BELOW_HISTORICAL_BAND",
                "ABOVE_HISTORICAL_BAND",
                "WITHIN_HISTORICAL_BAND",
            }
            assert "not a mispricing" in conditional["note"].lower()


def test_full_workbench_conditional_comparison_never_a_verdict() -> None:
    cache = synthetic_cache()
    payload = build_workbench(cache, make_config())
    for symbol, report in payload["stocks"].items():
        if "error" in report or report["kind"] == "FINANCIAL":
            continue
        premises = report["valuation_premises"]
        assert "overlap_status" in premises, symbol
        serialized = json.dumps(premises, ensure_ascii=False)
        assert "unique_market_expectation" not in serialized
        assert "MISPRICED" not in serialized


def test_full_workbench_multiple_solutions_never_emit_single_value() -> None:
    cache = synthetic_cache()
    payload = build_workbench(cache, make_config())
    for symbol, report in payload["stocks"].items():
        branch_c = report.get("branch_c", {})
        assert "unique_market_expectation" not in branch_c, symbol
        assert "unique_implied_growth" not in branch_c, symbol


def test_html_has_no_external_resources() -> None:
    content = render_workbench_html(build_workbench(synthetic_cache(), make_config()))
    assert "http://" not in content
    assert "https://" not in content
    assert "<script src=" not in content
    assert "<link " not in content
    assert "@import" not in content
    assert "cdn." not in content.lower()


def test_html_contains_required_sections() -> None:
    content = render_workbench_html(build_workbench(synthetic_cache(), make_config()))
    for token in (
        "Branch A",
        "Branch B",
        "Branch C",
        "renderBand",
        "renderScenarioTable",
        'id="payload"',
    ):
        assert token in content, token


def test_html_payload_is_valid_json_with_five_stocks() -> None:
    content = render_workbench_html(build_workbench(synthetic_cache(), make_config()))
    start = content.index('<script id="payload" type="application/json">')
    prefix = '<script id="payload" type="application/json">'
    body = content[start + len(prefix) :].split("</script>", 1)[0]
    payload = json.loads(body)
    assert set(payload["stocks"]) == {
        "002594.SZ",
        "002371.SZ",
        "600036.SH",
        "002463.SZ",
        "002048.SZ",
    }


def test_html_has_balanced_svg_tags() -> None:
    content = render_workbench_html(build_workbench(synthetic_cache(), make_config()))
    assert content.count("<svg") == content.count("</svg>")
    assert content.count("<svg") == 5


def test_attach_expectation_overlay_preserves_base_fields() -> None:
    report = build_stock_report(synthetic_entry(), make_config())
    base: dict[str, Any] = {
        "schema_version": "t19.valuation@1",
        "valuation_zone": "FAIR",
        "data_caveats": ["existing"],
    }
    original = dict(base)
    merged = attach_expectation_overlay(
        base,
        reverse_valuation=report["branch_c"],
        earnings_surprise=report["branch_b"],
        valuation_premises=report["valuation_premises"],
    )
    assert base == original
    assert merged["schema_version"] == "t19.valuation@1"
    assert merged["valuation_zone"] == "FAIR"
    assert merged["data_caveats"] == ["existing"]
    assert set(merged) == {
        "schema_version",
        "valuation_zone",
        "data_caveats",
        "reverse_valuation",
        "earnings_surprise",
        "valuation_premises",
    }
    assert merged["reverse_valuation"]["model"] == "TWO_STAGE_EPS_FCFE"
    assert merged["earnings_surprise"]["sue"]["metric_id"] == "SUE_SEASONAL"
    assert "falsifiers" in merged["valuation_premises"]


def test_attach_expectation_overlay_rejects_base_collision() -> None:
    with pytest.raises(InputContractError, match="already contains overlay fields"):
        attach_expectation_overlay(
            {"reverse_valuation": {"existing": True}},
            reverse_valuation={},
            earnings_surprise={},
            valuation_premises={},
        )


def test_attach_expectation_overlay_rejects_non_mapping() -> None:
    with pytest.raises(InputContractError, match="base_valuation"):
        attach_expectation_overlay(
            [],  # type: ignore[arg-type]
            reverse_valuation={},
            earnings_surprise={},
            valuation_premises={},
        )
