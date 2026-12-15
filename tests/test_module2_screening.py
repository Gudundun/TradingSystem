"""Offline tests for the mainline Module 2 screening and financial engine.

This suite ports all 117 IDEA-001 Milestone 2.5 tests into the mainline package
import path.  Every fixture is constructed in memory from packaged configs and
synthetic data; no external research directory or local output file is read.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trading_system.screening import stock_selector as sel
from trading_system.screening.financial_engine import (
    COMPUTED,
    CONFLICT,
    FAILED,
    HARD_FAIL,
    MISSING,
    NOT_APPLICABLE,
    NOT_DISCLOSED,
    PASSED,
    UNDEFINED,
    UNSUPPORTED,
    CandidateProtocolError,
    EvaluationRecord,
    FinancialCell,
    MethodRun,
    NormalizedValue,
    build_financial_extraction_candidate,
    check_balance_identity,
    compute_yoy,
    cumulative_to_single_quarter,
    evaluate_method,
    evaluate_methods,
    load_accounting_checks_config,
    normalize_cell,
    normalized_eps,
    parse_disclosed_cell,
    quarter_index,
    validate_candidate_payload,
    verify_provenance,
)

D = Decimal


# --------------------------------------------------------------------------- #
# Engine test helpers
# --------------------------------------------------------------------------- #
def make_cell(
    *,
    field_id: str = "revenue",
    raw: str = "100.00",
    unit: str = "元",
    period: str = "2026Q1",
    scope: str = "CONSOLIDATED",
    restatement_version: str = "v1",
    disclosed_at: str = "2026-04-29",
    page: int | None = 1,
    locator: str = "p1:table1:row3",
    unit_verified: bool = True,
) -> FinancialCell:
    return parse_disclosed_cell(
        field_id=field_id,
        raw_text=raw,
        unit=unit,
        period=period,
        scope=scope,
        restatement_version=restatement_version,
        disclosed_at=disclosed_at,
        page=page,
        locator=locator,
        unit_verified=unit_verified,
    )


def make_norm(**kwargs: Any) -> NormalizedValue:
    return normalize_cell(make_cell(**kwargs))


def rec(
    record_id: str,
    value: str | None,
    *,
    field_id: str = "revenue",
    dimension: str = "MONEY",
    period: str = "2026Q1",
    scope: str = "CONSOLIDATED",
    restatement_version: str = "v1",
    page: int | None = 1,
    locator: str = "p1:r3",
    unit_verified: bool = True,
    raw_text: str = "100.00",
) -> EvaluationRecord:
    return EvaluationRecord(
        record_id=record_id,
        field_id=field_id,
        value=None if value is None else D(value),
        dimension=dimension,
        period=period,
        scope=scope,
        restatement_version=restatement_version,
        page=page,
        locator=locator,
        unit_verified=unit_verified,
        raw_text=raw_text,
    )


def _period(
    report_date: str,
    notice_date: str,
    revenue: str,
    profit: str,
    eps: str = "1.00",
    cash: str = "1.00",
) -> dict[str, Any]:
    return {
        "report_date": report_date,
        "notice_date": notice_date,
        "revenue": Decimal(revenue),
        "net_profit_adjusted": Decimal(profit),
        "eps_basic": Decimal(eps),
        "cash_per_share": Decimal(cash),
    }


# --------------------------------------------------------------------------- #
# 1. Missing markers and unit scaling
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("token", ["", "-", "--", "—", "——", "–", "－", "−"])
def test_blank_and_dash_never_become_zero(token: str) -> None:
    cell = make_cell(raw=token)
    assert cell.status == MISSING
    assert cell.value is None
    assert cell.reasons == ("BLANK_OR_DASH",)
    normalized = normalize_cell(cell)
    assert normalized.status == MISSING
    assert normalized.value is None


def test_explicit_not_disclosed() -> None:
    cell = make_cell(raw="未披露")
    assert cell.status == NOT_DISCLOSED
    assert cell.value is None
    assert normalize_cell(cell).value is None


def test_explicit_not_applicable() -> None:
    cell = make_cell(raw="不适用")
    assert cell.status == NOT_APPLICABLE
    assert cell.value is None


def test_real_zero_is_kept_as_zero() -> None:
    normalized = make_norm(raw="0")
    assert normalized.status == COMPUTED
    assert normalized.value == D(0)


@pytest.mark.parametrize(
    ("raw", "unit", "expected"),
    [
        ("123.45", "元", D("123.45")),
        ("123.45", "万元", D("1234500")),
        ("1.23", "亿元", D("123000000")),
        ("2.5", "万股", D("25000")),
        ("1.75", "元/股", D("1.75")),
        ("3.10", "CNY/share", D("3.10")),
        ("1.00", "美元", D("1.00")),
    ],
)
def test_unit_scale_normalization(raw: str, unit: str, expected: Decimal) -> None:
    normalized = make_norm(raw=raw, unit=unit)
    assert normalized.status == COMPUTED
    assert normalized.value == expected


def test_thousands_separator_and_parentheses_negative() -> None:
    assert make_norm(raw="1,234.50", unit="万元").value == D("12345000")
    assert make_norm(raw="(1,234.50)", unit="元").value == D("-1234.50")


def test_unknown_unit_is_unsupported() -> None:
    cell = make_cell(unit="亿港元")
    assert cell.status == UNSUPPORTED
    assert cell.reasons == ("UNKNOWN_UNIT",)
    assert normalize_cell(cell).value is None


def test_percent_with_money_unit_fails() -> None:
    cell = make_cell(raw="25.00%", unit="元")
    assert cell.status == FAILED
    assert cell.reasons == ("PERCENT_UNIT_MISMATCH",)


def test_percent_unit_scales_to_fraction() -> None:
    normalized = make_norm(raw="25.00", unit="%")
    assert normalized.value == D("0.25")


def test_invalid_period_and_scope_are_rejected() -> None:
    assert make_cell(period="2026-Q1").reasons == ("INVALID_PERIOD_FORMAT",)
    assert make_cell(period="2026Q5").reasons == ("INVALID_PERIOD_FORMAT",)
    assert make_cell(scope="COMBINED").reasons == ("INVALID_SCOPE",)


# --------------------------------------------------------------------------- #
# 2. Traceability gate
# --------------------------------------------------------------------------- #
def test_unit_not_verified_blocks_formal_value() -> None:
    normalized = make_norm(unit_verified=False)
    assert normalized.status == UNSUPPORTED
    assert normalized.reasons == ("UNIT_UNVERIFIED",)
    assert normalized.value is None


def test_missing_page_blocks_formal_value() -> None:
    normalized = make_norm(page=None)
    assert normalized.status == UNSUPPORTED
    assert normalized.reasons == ("PAGE_MISSING",)
    assert normalized.value is None


def test_missing_locator_blocks_formal_value() -> None:
    normalized = make_norm(locator="   ")
    assert normalized.reasons == ("LOCATOR_MISSING",)
    assert normalized.value is None


def test_missing_disclosed_at_blocks_formal_value() -> None:
    normalized = make_norm(disclosed_at="")
    assert normalized.reasons == ("DISCLOSED_AT_MISSING",)
    assert normalized.value is None


def test_traceability_can_be_relaxed_only_explicitly() -> None:
    normalized = normalize_cell(make_cell(page=None), require_traceability=False)
    assert normalized.status == COMPUTED
    assert normalized.value == D("100.00")


# --------------------------------------------------------------------------- #
# 3. Provenance / fabricated page hard fail
# --------------------------------------------------------------------------- #
PAGES = [
    "资产负债表\n货币资金 100.00 80.00\n营业收入 120.00 100.00",
    "利润表\n营业收入 120.00 100.00",
]


def test_provenance_pass() -> None:
    cell = make_cell(raw="100.00", page=1)
    assert verify_provenance(cell, PAGES).status == "PASS"


def test_fabricated_page_number_is_hard_fail() -> None:
    cell = make_cell(raw="100.00", page=9)
    result = verify_provenance(cell, PAGES)
    assert result.status == HARD_FAIL
    assert result.reasons == ("PAGE_OUT_OF_RANGE",)


def test_raw_text_not_on_claimed_page_is_hard_fail() -> None:
    cell = make_cell(raw="999.99", page=1)
    result = verify_provenance(cell, PAGES)
    assert result.status == HARD_FAIL
    assert result.reasons == ("RAW_TEXT_NOT_ON_PAGE",)


def test_empty_raw_text_is_hard_fail() -> None:
    cell = replace(make_cell(raw="100.00", page=1), raw_text="")
    result = verify_provenance(cell, PAGES)
    assert result.status == HARD_FAIL
    assert result.reasons == ("EMPTY_RAW_TEXT",)


def test_provenance_accepts_normalized_value() -> None:
    normalized = make_norm(raw="120.00", page=1)
    assert verify_provenance(normalized, PAGES).status == "PASS"


# --------------------------------------------------------------------------- #
# 4. YoY guards
# --------------------------------------------------------------------------- #
def test_yoy_normal() -> None:
    result = compute_yoy(
        make_norm(raw="120.00", period="2026Q1"),
        make_norm(raw="100.00", period="2025Q1"),
    )
    assert result.status == COMPUTED
    assert result.value == D("0.2")
    assert result.flags == ()


def test_yoy_zero_base_is_undefined() -> None:
    result = compute_yoy(
        make_norm(raw="120.00", period="2026Q1"),
        make_norm(raw="0", period="2025Q1"),
    )
    assert result.status == UNDEFINED
    assert result.value is None
    assert result.reasons == ("ZERO_BASE",)


def test_yoy_negative_base_is_computed_and_flagged() -> None:
    result = compute_yoy(
        make_norm(raw="-50.00", period="2026Q1"),
        make_norm(raw="-100.00", period="2025Q1"),
    )
    assert result.status == COMPUTED
    assert result.value == D("0.5")
    assert result.flags == ("NEGATIVE_BASE",)


def test_yoy_wrong_lag_is_unsupported() -> None:
    result = compute_yoy(
        make_norm(raw="120.00", period="2026Q2"),
        make_norm(raw="100.00", period="2025Q1"),
    )
    assert result.status == UNSUPPORTED
    assert result.reasons == ("PERIOD_LAG_NOT_FOUR_QUARTERS",)


def test_yoy_cross_scope_is_conflict() -> None:
    result = compute_yoy(
        make_norm(raw="120.00", period="2026Q1", scope="CONSOLIDATED"),
        make_norm(raw="100.00", period="2025Q1", scope="PARENT"),
    )
    assert result.status == CONFLICT
    assert "SCOPE_MISMATCH" in result.reasons


def test_yoy_cross_restatement_is_conflict() -> None:
    result = compute_yoy(
        make_norm(raw="120.00", period="2026Q1", restatement_version="v2"),
        make_norm(raw="100.00", period="2025Q1", restatement_version="v1"),
    )
    assert result.status == CONFLICT
    assert "RESTATEMENT_VERSION_MISMATCH" in result.reasons


def test_yoy_cross_currency_is_conflict() -> None:
    result = compute_yoy(
        make_norm(raw="120.00", unit="美元", period="2026Q1"),
        make_norm(raw="100.00", unit="元", period="2025Q1"),
    )
    assert result.status == CONFLICT
    assert "CURRENCY_MISMATCH" in result.reasons


def test_yoy_dimension_mixing_is_unsupported() -> None:
    result = compute_yoy(
        make_norm(raw="120.00", unit="万股", period="2026Q1"),
        make_norm(raw="100.00", unit="元", period="2025Q1"),
    )
    assert result.status == UNSUPPORTED
    assert "DIMENSION_MISMATCH" in result.reasons


def test_yoy_missing_base_propagates_missing() -> None:
    result = compute_yoy(
        make_norm(raw="120.00", period="2026Q1"),
        make_norm(raw="-", period="2025Q1"),
    )
    assert result.status == MISSING
    assert result.value is None


# --------------------------------------------------------------------------- #
# 5. Cumulative-to-single-quarter guards
# --------------------------------------------------------------------------- #
def test_single_quarter_normal() -> None:
    result = cumulative_to_single_quarter(
        make_norm(raw="300.00", period="2026Q2"),
        make_norm(raw="100.00", period="2026Q1"),
    )
    assert result.status == COMPUTED
    assert result.value == D("200.00")


def test_single_quarter_q1_equals_cumulative() -> None:
    result = cumulative_to_single_quarter(make_norm(raw="100.00", period="2026Q1"))
    assert result.status == COMPUTED
    assert result.value == D("100.00")
    assert result.flags == ("Q1_SINGLE_EQUALS_CUMULATIVE",)


def test_single_quarter_cross_restatement_is_conflict() -> None:
    result = cumulative_to_single_quarter(
        make_norm(raw="300.00", period="2026Q2", restatement_version="v2"),
        make_norm(raw="100.00", period="2026Q1", restatement_version="v1"),
    )
    assert result.status == CONFLICT
    assert "RESTATEMENT_VERSION_MISMATCH" in result.reasons


def test_single_quarter_cross_scope_is_conflict() -> None:
    result = cumulative_to_single_quarter(
        make_norm(raw="300.00", period="2026Q2", scope="CONSOLIDATED"),
        make_norm(raw="100.00", period="2026Q1", scope="PARENT"),
    )
    assert result.status == CONFLICT
    assert "SCOPE_MISMATCH" in result.reasons


def test_single_quarter_cross_currency_is_conflict() -> None:
    result = cumulative_to_single_quarter(
        make_norm(raw="300.00", unit="美元", period="2026Q2"),
        make_norm(raw="100.00", unit="元", period="2026Q1"),
    )
    assert result.status == CONFLICT
    assert "CURRENCY_MISMATCH" in result.reasons


def test_single_quarter_cross_fiscal_year_is_conflict() -> None:
    result = cumulative_to_single_quarter(
        make_norm(raw="300.00", period="2027Q2"),
        make_norm(raw="100.00", period="2026Q1"),
    )
    assert result.status == CONFLICT
    assert result.reasons == ("FISCAL_YEAR_MISMATCH",)


def test_single_quarter_non_consecutive_is_unsupported() -> None:
    result = cumulative_to_single_quarter(
        make_norm(raw="300.00", period="2026Q3"),
        make_norm(raw="100.00", period="2026Q1"),
    )
    assert result.status == UNSUPPORTED
    assert result.reasons == ("QUARTERS_NOT_CONSECUTIVE",)


def test_single_quarter_missing_prior() -> None:
    result = cumulative_to_single_quarter(make_norm(raw="300.00", period="2026Q2"))
    assert result.status == MISSING
    assert result.reasons == ("PRIOR_QUARTER_MISSING",)


def test_single_quarter_dimension_mixing_is_unsupported() -> None:
    result = cumulative_to_single_quarter(
        make_norm(raw="300.00", unit="万股", period="2026Q2"),
        make_norm(raw="100.00", unit="元", period="2026Q1"),
    )
    assert result.status == UNSUPPORTED
    assert "DIMENSION_MISMATCH" in result.reasons


def test_single_quarter_allows_different_disclosed_units_after_normalization() -> None:
    result = cumulative_to_single_quarter(
        make_norm(raw="3.00", unit="亿元", period="2026Q2"),
        make_norm(raw="10000.00", unit="万元", period="2026Q1"),
    )
    assert result.status == COMPUTED
    assert result.value == D("200000000.00")


def test_quarter_index_helper() -> None:
    assert quarter_index("2026Q1") == 2026 * 4
    assert quarter_index("2026Q4") == 2026 * 4 + 3
    with pytest.raises(ValueError):
        quarter_index("2026-Q1")


# --------------------------------------------------------------------------- #
# 6. Balance-sheet identity and tolerance
# --------------------------------------------------------------------------- #
def _bs(
    raw_assets: str,
    raw_liab: str,
    raw_equity: str,
    *,
    unit: str = "亿元",
) -> tuple[NormalizedValue, NormalizedValue, NormalizedValue]:
    return (
        make_norm(field_id="total_assets", raw=raw_assets, unit=unit),
        make_norm(field_id="total_liabilities", raw=raw_liab, unit=unit),
        make_norm(field_id="total_equity", raw=raw_equity, unit=unit),
    )


def test_balance_identity_exact_pass() -> None:
    result = check_balance_identity(*_bs("100.00", "60.00", "40.00"))
    assert result.status == PASSED
    assert result.residual == D("0")
    assert result.tolerance == D("1500000.0")


def test_balance_residual_within_rounding_tolerance() -> None:
    result = check_balance_identity(*_bs("100.01", "60.00", "40.00"))
    assert result.status == PASSED
    assert result.residual == D("1000000.00")
    assert result.residual is not None and result.tolerance is not None
    assert abs(result.residual) <= result.tolerance


def test_balance_residual_outside_rounding_tolerance() -> None:
    result = check_balance_identity(*_bs("100.02", "60.00", "40.00"))
    assert result.status == FAILED
    assert result.residual == D("2000000.00")
    assert result.residual is not None and result.tolerance is not None
    assert abs(result.residual) > result.tolerance


def test_balance_tolerance_scales_with_disclosed_unit_precision() -> None:
    coarse = check_balance_identity(*_bs("100", "60", "40"))
    fine = check_balance_identity(*_bs("100.0000", "60.0000", "40.0000"))
    assert coarse.tolerance == D("150000000")
    assert fine.tolerance == D("15000")


@pytest.mark.parametrize("kind", ["INCOME_STATEMENT", "CASH_FLOW_STATEMENT"])
def test_non_balance_sheet_is_not_forced_into_identity(kind: str) -> None:
    result = check_balance_identity(*_bs("100.00", "60.00", "40.00"), statement_kind=kind)
    assert result.status == NOT_APPLICABLE
    assert result.residual is None


def test_balance_unknown_statement_kind_is_unsupported() -> None:
    result = check_balance_identity(*_bs("100.00", "60.00", "40.00"), statement_kind="EQUITY")
    assert result.status == UNSUPPORTED


def test_balance_non_cny_is_unsupported() -> None:
    result = check_balance_identity(*_bs("100.00", "60.00", "40.00", unit="亿美元"))
    assert result.status == UNSUPPORTED
    assert result.reasons == ("NON_CNY_CURRENCY",)


def test_balance_cross_period_is_conflict() -> None:
    assets = make_norm(field_id="total_assets", raw="100.00", unit="亿元", period="2026Q1")
    liabilities = make_norm(field_id="total_liabilities", raw="60.00", unit="亿元", period="2026Q2")
    equity = make_norm(field_id="total_equity", raw="40.00", unit="亿元", period="2026Q1")
    result = check_balance_identity(assets, liabilities, equity)
    assert result.status == CONFLICT
    assert result.reasons == ("PERIOD_MISMATCH",)


def test_balance_cross_scope_is_conflict() -> None:
    assets = make_norm(field_id="total_assets", raw="100.00", unit="亿元", scope="CONSOLIDATED")
    liabilities = make_norm(field_id="total_liabilities", raw="60.00", unit="亿元", scope="PARENT")
    equity = make_norm(field_id="total_equity", raw="40.00", unit="亿元", scope="CONSOLIDATED")
    result = check_balance_identity(assets, liabilities, equity)
    assert result.status == CONFLICT
    assert result.reasons == ("SCOPE_MISMATCH",)


def test_balance_missing_component_propagates() -> None:
    assets = make_norm(field_id="total_assets", raw="-", unit="亿元")
    result = check_balance_identity(
        assets,
        make_norm(field_id="total_liabilities", raw="60.00", unit="亿元"),
        make_norm(field_id="total_equity", raw="40.00", unit="亿元"),
    )
    assert result.status == MISSING
    assert result.residual is None


# --------------------------------------------------------------------------- #
# 7. Offline three-method evaluator
# --------------------------------------------------------------------------- #
def _gold_two() -> list[EvaluationRecord]:
    return [
        rec("revenue:2026Q1", "100.00", raw_text="100.00"),
        rec("net_profit:2026Q1", "20.00", field_id="net_profit", raw_text="20.00"),
    ]


def test_evaluate_method_hand_computed_metrics() -> None:
    gold = _gold_two()
    run = MethodRun(
        method="C_STRUCTURED_RULES",
        records=(
            rec("revenue:2026Q1", "100.00", raw_text="100.00"),
            rec("net_profit:2026Q1", "25.00", field_id="net_profit", raw_text="25.00"),
        ),
        input_tokens=100,
        output_tokens=50,
        ocr_extract_tokens=0,
        retry_tokens=0,
    )
    metrics = evaluate_method(gold, run)
    assert metrics["precision"] == D("0.5")
    assert metrics["recall"] == D("0.5")
    assert metrics["exact_accuracy"] == D("0.5")
    assert metrics["omission_rate"] == D("0.5")
    assert metrics["traceability_rate"] == D("1")
    assert metrics["token_total"] == 150


def test_exact_accuracy_is_stricter_than_recall() -> None:
    gold = _gold_two()
    run = MethodRun(
        method="B_FIXED_SPEC_PDF",
        records=(
            # correct value but wrong page -> value recall 1, exact 0
            rec("revenue:2026Q1", "100.00", page=2, raw_text="100.00"),
            rec("net_profit:2026Q1", "20.00", field_id="net_profit", page=2, raw_text="20.00"),
        ),
    )
    metrics = evaluate_method(gold, run)
    assert metrics["recall"] == D("1")
    assert metrics["exact_accuracy"] == D("0")


def test_traceability_rate_penalizes_missing_locator() -> None:
    gold = _gold_two()
    run = MethodRun(
        method="A_DIRECT_PDF",
        records=(
            rec("revenue:2026Q1", "100.00", locator=""),
            rec("net_profit:2026Q1", "20.00", field_id="net_profit"),
        ),
    )
    metrics = evaluate_method(gold, run)
    assert metrics["traceability_rate"] == D("0.5")


def test_duplicate_predictions_penalize_precision_and_exactness() -> None:
    gold = [rec("revenue:2026Q1", "100.00")]
    run = MethodRun(
        method="A_DIRECT_PDF",
        records=(
            rec("revenue:2026Q1", "100.00"),
            rec("revenue:2026Q1", "100.00"),
        ),
    )
    metrics = evaluate_method(gold, run)
    assert metrics["precision"] == D("0.5")
    assert metrics["recall"] == D("1")
    assert metrics["exact_accuracy"] == D("0")
    assert metrics["counts"]["duplicate_prediction_ids"] == 1


def test_duplicate_gold_is_rejected() -> None:
    gold = [rec("revenue:2026Q1", "100.00"), rec("revenue:2026Q1", "100.00")]
    with pytest.raises(ValueError):
        evaluate_method(gold, MethodRun(method="X", records=()))


def test_token_total_unknown_when_any_component_missing() -> None:
    gold = _gold_two()
    run = MethodRun(
        method="A_DIRECT_PDF",
        records=(rec("revenue:2026Q1", "100.00"),),
        input_tokens=100,
        output_tokens=None,
        ocr_extract_tokens=0,
        retry_tokens=0,
    )
    metrics = evaluate_method(gold, run)
    assert metrics["token_total"] == "UNKNOWN"


def test_savings_rate_hand_computed() -> None:
    gold = _gold_two()
    run_a = MethodRun(
        method="A_DIRECT_PDF",
        records=(rec("revenue:2026Q1", "100.00"),),
        input_tokens=800,
        output_tokens=200,
        ocr_extract_tokens=0,
        retry_tokens=0,
    )
    run_c = MethodRun(
        method="C_STRUCTURED_RULES",
        records=(rec("revenue:2026Q1", "100.00"),),
        input_tokens=250,
        output_tokens=100,
        ocr_extract_tokens=50,
        retry_tokens=0,
    )
    result = evaluate_methods(gold, [run_a, run_c])
    assert result["status"] == "EVALUATED"
    assert D(result["savings_rate"]) == D("0.6")
    assert result["methods"]["A_DIRECT_PDF"]["token_total"] == 1000
    assert result["methods"]["C_STRUCTURED_RULES"]["token_total"] == 400


def test_savings_rate_undefined_when_reference_zero() -> None:
    gold = _gold_two()
    run_a = MethodRun(
        method="A_DIRECT_PDF",
        records=(),
        input_tokens=0,
        output_tokens=0,
        ocr_extract_tokens=0,
        retry_tokens=0,
    )
    run_c = MethodRun(
        method="C_STRUCTURED_RULES",
        records=(),
        input_tokens=0,
        output_tokens=0,
        ocr_extract_tokens=0,
        retry_tokens=0,
    )
    result = evaluate_methods(gold, [run_a, run_c])
    assert result["savings_rate"] == "UNDEFINED"


def test_savings_rate_undefined_when_telemetry_unknown() -> None:
    gold = _gold_two()
    run_a = MethodRun(
        method="A_DIRECT_PDF",
        records=(),
        input_tokens=None,
        output_tokens=None,
        ocr_extract_tokens=0,
        retry_tokens=0,
    )
    run_c = MethodRun(
        method="C_STRUCTURED_RULES",
        records=(),
        input_tokens=10,
        output_tokens=10,
        ocr_extract_tokens=0,
        retry_tokens=0,
    )
    result = evaluate_methods(gold, [run_a, run_c])
    assert result["savings_rate"] == "UNDEFINED"


def test_etf_three_statement_comparison_is_not_applicable() -> None:
    result = evaluate_methods([], [], instrument_kind="ETF")
    assert result["status"] == NOT_APPLICABLE
    assert result["reason"] == "ETF_NOT_CORPORATE_THREE_STATEMENTS"
    assert result["savings_rate"] == "UNDEFINED"


def test_unknown_instrument_kind_is_unsupported() -> None:
    result = evaluate_methods([], [], instrument_kind="INDEX")
    assert result["status"] == UNSUPPORTED


def test_zero_predictions_yield_undefined_precision_and_traceability() -> None:
    metrics = evaluate_method([], MethodRun(method="X", records=()))
    assert metrics["precision"] == "UNDEFINED"
    assert metrics["recall"] == "UNDEFINED"
    assert metrics["traceability_rate"] == "UNDEFINED"


# --------------------------------------------------------------------------- #
# 8. Candidate output protocol
# --------------------------------------------------------------------------- #
def _candidate() -> dict[str, Any]:
    cells = [
        make_cell(field_id="revenue", raw="100.00", unit="万元"),
        make_cell(field_id="total_assets", raw="100.00", unit="亿元"),
        make_cell(field_id="missing_field", raw="-", unit="元"),
    ]
    normalized = [normalize_cell(cell) for cell in cells]
    return build_financial_extraction_candidate(
        bundle_id="IDEA001-SYNTHETIC-001",
        entity_refs=[{"kind": "STOCK", "id": "002594.SZ", "version": "test"}],
        cutoff="2026-04-30T00:00:00+08:00",
        observed_period="2026Q1",
        cells=cells,
        normalized=normalized,
        checks=[{"metric": "FIN_BALANCE_RESIDUAL", "status": "PASSED"}],
        generated_at="2026-12-14T10:00:00+08:00",
        unknowns=["synthetic test payload"],
    )


def test_candidate_protocol_flags_are_forced() -> None:
    payload = _candidate()
    assert payload["schema_id"] == "idea.financial-extraction@0.1"
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["owner"] == "RESEARCH_CANDIDATE"
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["payload"]["units"]


def test_candidate_contains_raw_normalized_units_period_locator_checks() -> None:
    body = _candidate()["payload"]
    assert {"raw", "normalized", "units", "period", "locator", "checks"} <= set(body)
    assert body["period"] == "2026Q1"
    assert body["locator"] == ["p1:p1:table1:row3"]


def test_candidate_refuses_formal_value_without_page() -> None:
    cell = make_cell(field_id="revenue")
    normalized = normalize_cell(cell)
    forged = replace(normalized, page=None, value=D("100.00"), status=COMPUTED)
    with pytest.raises(CandidateProtocolError, match="PAGE_MISSING"):
        build_financial_extraction_candidate(
            bundle_id="X",
            entity_refs=[],
            cutoff="2026-04-30",
            observed_period="2026Q1",
            cells=[cell],
            normalized=[forged],
        )


def test_candidate_refuses_normalized_without_matching_raw_cell() -> None:
    cell = make_cell(field_id="revenue")
    orphan = replace(
        normalize_cell(cell),
        field_id="net_profit",
        value=D("1"),
        status=COMPUTED,
    )
    with pytest.raises(CandidateProtocolError, match="without matching raw cell"):
        build_financial_extraction_candidate(
            bundle_id="X",
            entity_refs=[],
            cutoff="2026-04-30",
            observed_period="2026Q1",
            cells=[cell],
            normalized=[orphan],
        )


def test_validate_rejects_tampered_authority() -> None:
    payload = _candidate()
    payload["authority"] = True
    with pytest.raises(CandidateProtocolError, match="authority must be false"):
        validate_candidate_payload(payload)


def test_validate_rejects_tampered_status_and_investment_value() -> None:
    payload = _candidate()
    payload["status"] = "ADOPTED"
    payload["investment_value"] = "POSITIVE"
    with pytest.raises(CandidateProtocolError) as excinfo:
        validate_candidate_payload(payload)
    message = str(excinfo.value)
    assert "status must be PROPOSED" in message
    assert "investment_value must be UNKNOWN" in message


def test_validate_rejects_unverified_raw_cell_behind_formal_value() -> None:
    payload = _candidate()
    payload["payload"]["raw"][0]["unit_verified"] = False
    with pytest.raises(CandidateProtocolError, match="without verified provenance"):
        validate_candidate_payload(payload)


def test_candidate_value_serialization_is_exact_decimal_string() -> None:
    body = _candidate()["payload"]
    revenue = next(item for item in body["normalized"] if item["field_id"] == "revenue")
    assert revenue["value"] == "1000000.00"
    assert revenue["dimension"] == "MONEY"
    assert revenue["currency"] == "CNY"


def test_candidate_missing_cell_remains_null_not_zero() -> None:
    body = _candidate()["payload"]
    missing = next(item for item in body["normalized"] if item["field_id"] == "missing_field")
    assert missing["value"] is None
    assert missing["status"] == MISSING


# --------------------------------------------------------------------------- #
# Selector synthetic fixtures (pure in-memory, no external paths)
# --------------------------------------------------------------------------- #
def _price_days(
    start: date,
    count: int,
    base: Decimal,
) -> dict[str, dict[str, Any]]:
    days: dict[str, dict[str, Any]] = {}
    current = start
    value = base
    while len(days) < count:
        if current.weekday() < 5:
            days[current.isoformat()] = {
                "open": str(value),
                "close": str(value),
                "high": str(value),
                "low": str(value),
                "volume": "1000",
                "amount": None,
            }
            value += Decimal("0.10")
        current += timedelta(days=1)
    return days


def _period_row(
    report_date: str,
    notice_date: str,
    revenue: str,
    profit_adjusted: str,
    *,
    profit_parent: str | None = None,
    eps_basic: str = "1.00",
    cash_per_share: str = "1.20",
    revenue_yoy: str = "10.00",
    profit_yoy: str = "10.00",
    roe: str = "12.00",
    gross_margin: str = "30.00",
    debt_ratio: str = "50.00",
    report_type: str = "季报",
) -> dict[str, Any]:
    return {
        "report_date": report_date,
        "report_type": report_type,
        "notice_date": notice_date,
        "notice_precision": "DATE",
        "security_name": "",
        "revenue": revenue,
        "net_profit_parent": profit_parent if profit_parent is not None else profit_adjusted,
        "net_profit_adjusted": profit_adjusted,
        "eps_basic": eps_basic,
        "bps": "10.00",
        "roe_weighted": roe,
        "gross_margin": gross_margin,
        "debt_ratio": debt_ratio,
        "cash_per_share": cash_per_share,
        "revenue_yoy": revenue_yoy,
        "net_profit_yoy": profit_yoy,
        "net_profit_adjusted_yoy": profit_yoy,
    }


def _generic_periods(
    *,
    revenue_yoy: str,
    profit_yoy: str,
    roe: str,
    gross_margin: str,
    debt_ratio: str,
    eps_basic: str = "1.00",
    cash_per_share: str = "1.20",
) -> list[dict[str, Any]]:
    rows = [
        ("2025-03-31", "2025-04-29", "1000", "100"),
        ("2025-06-30", "2025-08-29", "2300", "230"),
        ("2025-09-30", "2025-10-30", "3800", "380"),
        ("2026-03-31", "2026-04-29", "1500", "150"),
        ("2026-06-30", "2026-08-29", "3300", "330"),
        ("2026-09-30", "2026-10-30", "5400", "540"),
    ]
    return [
        _period_row(
            report_date,
            notice_date,
            revenue,
            profit,
            eps_basic=eps_basic,
            cash_per_share=cash_per_share,
            revenue_yoy=revenue_yoy,
            profit_yoy=profit_yoy,
            roe=roe,
            gross_margin=gross_margin,
            debt_ratio=debt_ratio,
        )
        for report_date, notice_date, revenue, profit in rows
    ]


def _byd_periods() -> list[dict[str, Any]]:
    return [
        _period_row(
            "2025-03-31",
            "2025-04-30",
            "100000000000.00",
            "3000000000.00",
            eps_basic="0.10",
        ),
        _period_row(
            "2025-06-30",
            "2025-08-29",
            "200000000000.00",
            "8000000000.00",
            eps_basic="0.27",
        ),
        _period_row(
            "2025-09-30",
            "2025-10-31",
            "300000000000.00",
            "12000000000.00",
            eps_basic="0.41",
        ),
        _period_row(
            "2026-03-31",
            "2026-04-29",
            "150225314000.00",
            "4147574000.00",
            profit_parent="4084551000.00",
            eps_basic="0.4480",
            cash_per_share="5.97",
            revenue_yoy="0.67",
            profit_yoy="2.51",
            roe="8.72",
            gross_margin="18.52",
            debt_ratio="70.62",
        ),
        _period_row(
            "2026-06-30",
            "2026-08-29",
            "350000000000.00",
            "13000000000.00",
            profit_parent="13600000000.00",
            eps_basic="1.40",
        ),
        _period_row(
            "2026-09-30",
            "2026-10-30",
            "566303672000.00",
            "21003793000.00",
            profit_parent="22344978000.00",
            eps_basic="2.45",
            cash_per_share="5.97",
            revenue_yoy="0.67",
            profit_yoy="2.51",
            roe="8.72",
            gross_margin="18.52",
            debt_ratio="70.62",
        ),
        _period_row(
            "2026-12-31",
            "2027-03-01",
            "700000000000.00",
            "28000000000.00",
            eps_basic="3.10",
        ),
    ]


def _byd_qt_array() -> list[Any]:
    qt: list[Any] = [""] * 47
    qt[1] = "比亚迪"
    qt[2] = "002594"
    qt[3] = "76.43"
    qt[4] = "77.15"
    qt[5] = "76.80"
    qt[32] = "-0.93"
    qt[33] = "77.29"
    qt[34] = "76.08"
    qt[38] = "0.52"
    qt[39] = "22.03"
    qt[44] = "2665.17"
    qt[45] = "6968.27"
    qt[46] = "2.80"
    return qt


def _make_price(base: Decimal, *, qt_parsed: dict[str, Any] | None = None) -> dict[str, Any]:
    days = _price_days(date(2026, 9, 1), 70, base)
    price: dict[str, Any] = {
        "symbol": "",
        "code": "",
        "fq": "hfq",
        "source": "SYNTHETIC_TENCENT_HFQ",
        "retrieved_at": "2026-12-14T09:00:00+08:00",
        "first": min(days),
        "last": max(days),
        "rows": len(days),
        "days": days,
        "amount_status": "UNKNOWN_TENCENT_NO_AMOUNT",
    }
    price["gap_scan"] = sel.scan_hfq_gaps(price)
    if qt_parsed is not None:
        price["qt_parsed"] = qt_parsed
    return price


def _make_f10(periods: list[dict[str, Any]], *, source: str) -> dict[str, Any]:
    return {
        "source": source,
        "source_url": "SYNTHETIC_IN_MEMORY_FIXTURE",
        "retrieved_at": "2026-12-14T09:00:00+08:00",
        "row_count": len(periods),
        "periods": periods,
    }


def _make_stock(
    *,
    code: str,
    name: str,
    industry: str,
    evidence_level: str,
    f10: dict[str, Any],
    base_price: Decimal,
    qt_parsed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "name": name,
        "industry": industry,
        "evidence_level": evidence_level,
        "f10": f10,
        "price": _make_price(base_price, qt_parsed=qt_parsed),
    }


@pytest.fixture(scope="module")
def config() -> sel.FilterConfig:
    return sel.load_stock_filter_config()


@pytest.fixture(scope="module")
def pilot_data() -> dict[str, Any]:
    byd_f10 = _make_f10(_byd_periods(), source="SYNTHETIC_EM_F10_BYD")
    byd_quote = sel.parse_qt(_byd_qt_array(), code="002594.SZ")
    stocks: dict[str, Any] = {
        "002594.SZ": _make_stock(
            code="002594.SZ",
            name="比亚迪",
            industry="汽车",
            evidence_level="OFFICIAL_PDF_TRACED_AND_EM_F10_VERIFIED",
            f10=byd_f10,
            base_price=Decimal("76.43"),
            qt_parsed=byd_quote,
        ),
        "002371.SZ": _make_stock(
            code="002371.SZ",
            name="北方华创",
            industry="半导体",
            evidence_level="EM_F10_PUBLIC_API_PIT_NOTICE_DATE",
            f10=_make_f10(
                _generic_periods(
                    revenue_yoy="15.26",
                    profit_yoy="4.28",
                    roe="13.43",
                    gross_margin="40.00",
                    debt_ratio="50.41",
                    cash_per_share="1.03",
                ),
                source="SYNTHETIC_EM_F10",
            ),
            base_price=Decimal("533.38"),
        ),
        "600036.SH": _make_stock(
            code="600036.SH",
            name="招商银行",
            industry="银行",
            evidence_level="EM_F10_PUBLIC_API_PIT_NOTICE_DATE",
            f10=_make_f10(
                _generic_periods(
                    revenue_yoy="5.34",
                    profit_yoy="2.34",
                    roe="10.12",
                    gross_margin="30.00",
                    debt_ratio="90.00",
                    cash_per_share="0.20",
                ),
                source="SYNTHETIC_EM_F10",
            ),
            base_price=Decimal("42.63"),
        ),
        "002463.SZ": _make_stock(
            code="002463.SZ",
            name="沪电股份",
            industry="通信",
            evidence_level="EM_F10_PUBLIC_API_PIT_NOTICE_DATE",
            f10=_make_f10(
                _generic_periods(
                    revenue_yoy="71.88",
                    profit_yoy="104.53",
                    roe="31.24",
                    gross_margin="40.90",
                    debt_ratio="52.50",
                    cash_per_share="0.48",
                ),
                source="SYNTHETIC_EM_F10",
            ),
            base_price=Decimal("77.72"),
        ),
        "002048.SZ": _make_stock(
            code="002048.SZ",
            name="宁波华翔",
            industry="汽车",
            evidence_level="EM_F10_PUBLIC_API_PIT_NOTICE_DATE",
            f10=_make_f10(
                _generic_periods(
                    revenue_yoy="-20.76",
                    profit_yoy="-29.66",
                    roe="8.05",
                    gross_margin="20.00",
                    debt_ratio="48.02",
                    cash_per_share="0.92",
                ),
                source="SYNTHETIC_EM_F10",
            ),
            base_price=Decimal("19.58"),
        ),
    }
    benchmark_days = _price_days(date(2026, 9, 1), 70, Decimal("4000"))
    benchmark_price: dict[str, Any] = {
        "symbol": "sh000300",
        "code": "000300.SH",
        "fq": "none",
        "source": "SYNTHETIC_TENCENT_HFQ",
        "retrieved_at": "2026-12-14T09:00:00+08:00",
        "first": min(benchmark_days),
        "last": max(benchmark_days),
        "rows": len(benchmark_days),
        "days": benchmark_days,
        "amount_status": "UNKNOWN_TENCENT_NO_AMOUNT",
    }
    benchmark_price["gap_scan"] = sel.scan_hfq_gaps(benchmark_price)
    stocks["000300.SH"] = {
        "code": "000300.SH",
        "name": "沪深300",
        "industry": "指数",
        "evidence_level": "IDEA006_CACHE_PRICE_ONLY",
        "f10": None,
        "price": benchmark_price,
    }
    return {
        "schema": "idea001.pilot-data-cache@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "calibration_status": "V1_CANDIDATE_UNCALIBRATED",
        "generated_at": "2026-12-15T09:30:00+08:00",
        "cache_status": "REFRESH_FAILED_KEPT_VALID_CACHE",
        "refresh_error": "RuntimeError: Request failed after 3 attempts: HTTP Error 501",
        "sources": {
            "financials": "SYNTHETIC_EM_F10",
            "prices": "SYNTHETIC_TENCENT_HFQ",
        },
        "amount_policy": "amount 字段一律 null；合成夹具不伪造成交额。",
        "byd_pdf_parity": sel.assert_byd_pdf_parity(byd_f10),
        "stocks": stocks,
    }


@pytest.fixture(scope="module")
def module1() -> dict[str, Any]:
    sector_proxies: dict[str, list[tuple[str, str]]] = {
        "半导体": [
            ("002371.SZ", "北方华创"),
            ("603501.SH", "韦尔股份"),
            ("688256.SH", "寒武纪"),
            ("603986.SH", "兆易创新"),
            ("688008.SH", "澜起科技"),
            ("002156.SZ", "通富微电"),
            ("300661.SZ", "圣邦股份"),
            ("603893.SH", "瑞芯微"),
        ],
        "银行": [
            ("600036.SH", "招商银行"),
            ("601398.SH", "工商银行"),
            ("601288.SH", "农业银行"),
            ("601166.SH", "兴业银行"),
            ("600000.SH", "浦发银行"),
            ("600016.SH", "民生银行"),
            ("601818.SH", "光大银行"),
            ("600015.SH", "华夏银行"),
        ],
        "化工": [
            ("600309.SH", "万华化学"),
            ("600426.SH", "华鲁恒升"),
            ("600486.SH", "扬农化工"),
            ("600346.SH", "恒力石化"),
            ("002493.SZ", "荣盛石化"),
            ("601233.SH", "桐昆股份"),
            ("002648.SZ", "卫星化学"),
            ("600989.SH", "宝丰能源"),
        ],
        "通信": [
            ("300308.SZ", "中际旭创"),
            ("601138.SH", "工业富联"),
            ("300502.SZ", "新易盛"),
            ("002463.SZ", "沪电股份"),
            ("300394.SZ", "天孚通信"),
            ("000063.SZ", "中兴通讯"),
            ("002281.SZ", "光迅科技"),
            ("600498.SH", "烽火通信"),
        ],
    }
    proxies_sectors: list[dict[str, Any]] = []
    pilot_sectors: list[dict[str, Any]] = []
    for industry, items in sector_proxies.items():
        members = [{"code": code, "name": name} for code, name in items]
        proxies_sectors.append({"industry": industry, "front": members[:2], "tail": members[2:]})
        pilot_sectors.append(
            {
                "industry": industry,
                "theme": industry,
                "etf": "",
                "etf_name": "",
                "tdx_block": "",
            }
        )
    benchmark_days = _price_days(date(2026, 9, 1), 70, Decimal("4000"))
    return {
        "radar": {
            "pilot_sectors": pilot_sectors,
            "latest_2026_12_14": {"date": "2026-12-14"},
        },
        "cache": {
            "symbols": {
                "sh000300": {
                    "days": benchmark_days,
                    "fetched_at": "2026-12-14T09:00:00+08:00",
                    "first": min(benchmark_days),
                    "last": max(benchmark_days),
                    "rows": len(benchmark_days),
                }
            }
        },
        "proxies": {"sectors": proxies_sectors},
    }


@pytest.fixture(scope="module")
def report(
    config: sel.FilterConfig,
    pilot_data: dict[str, Any],
    module1: dict[str, Any],
) -> dict[str, Any]:
    return sel.build_report(config=config, pilot_data=pilot_data, module1=module1)


@pytest.fixture(scope="module")
def workbench_html(report: dict[str, Any]) -> str:
    return sel.render_workbench_html(report, spark_days={})


# --------------------------------------------------------------------------- #
# Selector tests
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# 1. Config contract
# --------------------------------------------------------------------------- #
def test_config_is_v1_uncalibrated_and_proposed(config: sel.FilterConfig) -> None:
    assert config.raw["schema"] == sel.CONFIG_SCHEMA
    assert config.raw["calibration_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert config.raw["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert config.raw["status"] == "PROPOSED"
    assert config.raw["authority"] is False
    assert config.raw["investment_value"] == "UNKNOWN"
    accounting = load_accounting_checks_config()
    assert accounting.raw["status"] == "PROPOSED"
    assert accounting.raw["authority"] is False
    assert accounting.raw["investment_value"] == "UNKNOWN"
    assert accounting.calibration_status == "V1_CANDIDATE_UNCALIBRATED"
    assert "BALANCE_IDENTITY" in accounting.checks


def test_config_has_bank_exempt_and_thresholds(config: sel.FilterConfig) -> None:
    assert "银行" in config.bank_industries
    assert config.quality["debt_ratio_max"] == 0.70
    assert config.risk["debt_ratio_risk_flag_above"] == 0.85
    assert config.price["hfq_split_gap_threshold"] == -0.22
    assert config.raw["bank_exempt_metrics"]


def test_config_rejects_wrong_schema(tmp_path: Path) -> None:
    bad = json.loads(sel.DEFAULT_STOCK_FILTER_CONFIG_PATH.read_text(encoding="utf-8"))
    bad["schema"] = "wrong"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError):
        sel.load_config(path)


def test_config_rejects_missing_calibration(tmp_path: Path) -> None:
    bad = json.loads(sel.DEFAULT_STOCK_FILTER_CONFIG_PATH.read_text(encoding="utf-8"))
    bad["calibration_status"] = "CALIBRATED"
    path = tmp_path / "bad2.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError):
        sel.load_config(path)


# --------------------------------------------------------------------------- #
# 2. PIT filtering
# --------------------------------------------------------------------------- #
def test_pit_excludes_rows_after_cutoff() -> None:
    periods = [
        _period("2026-09-30", "2026-10-30", "100", "10"),
        _period("2026-12-31", "2027-03-01", "200", "20"),
    ]
    kept = sel.pit_filter(periods, "2026-12-15")
    assert [p["report_date"] for p in kept] == ["2026-09-30"]


def test_pit_excludes_same_day_notice_date() -> None:
    periods = [_period("2026-09-30", "2026-12-15", "100", "10")]
    assert sel.pit_filter(periods, "2026-12-15") == []


def test_pit_keeps_day_before_cutoff() -> None:
    periods = [_period("2026-09-30", "2026-12-14", "100", "10")]
    assert len(sel.pit_filter(periods, "2026-12-15")) == 1


def test_pit_drops_rows_without_notice_date() -> None:
    periods = [_period("2026-09-30", "", "100", "10")]
    assert sel.pit_filter(periods, "2026-12-15") == []


# --------------------------------------------------------------------------- #
# 3. Single-quarter guards
# --------------------------------------------------------------------------- #
def test_single_quarter_normal_chain() -> None:
    periods = [
        _period("2026-03-31", "2026-04-29", "100", "10"),
        _period("2026-06-30", "2026-08-29", "300", "30"),
        _period("2026-09-30", "2026-10-30", "600", "60"),
    ]
    result = sel.single_quarter(periods, "revenue")["by_period"]
    assert Decimal(result["2026Q1"]["value"]) == Decimal("100")
    assert Decimal(result["2026Q2"]["value"]) == Decimal("200")
    assert Decimal(result["2026Q3"]["value"]) == Decimal("300")


def test_single_quarter_missing_period_is_refused() -> None:
    periods = [
        _period("2026-03-31", "2026-04-29", "100", "10"),
        _period("2026-09-30", "2026-10-30", "600", "60"),
    ]
    result = sel.single_quarter(periods, "revenue")["by_period"]
    assert result["2026Q3"]["status"] == "UNSUPPORTED"
    assert result["2026Q3"]["reasons"] == ["QUARTERS_NOT_CONSECUTIVE"]


def test_single_quarter_q4_uses_fy_minus_9m() -> None:
    periods = [
        _period("2026-09-30", "2026-10-30", "600", "60"),
        _period("2026-12-31", "2027-03-28", "800", "80"),
    ]
    result = sel.single_quarter(periods, "revenue")["by_period"]
    assert Decimal(result["2026Q4"]["value"]) == Decimal("200")


def test_single_quarter_yoy_zero_base_is_undefined() -> None:
    periods = [
        _period("2025-06-30", "2025-08-30", "0", "0"),
        _period("2025-09-30", "2025-10-31", "0", "0"),
        _period("2026-06-30", "2026-08-29", "100", "10"),
        _period("2026-09-30", "2026-10-30", "300", "30"),
    ]
    # 2025Q3 single quarter = 0 - 0 = 0, so the YoY base is zero.
    result = sel.single_quarter_yoy(periods, "revenue", "2026Q3")
    assert result["status"] == "UNDEFINED"
    assert result["reasons"] == ["ZERO_BASE"]


# --------------------------------------------------------------------------- #
# 4. Bank exemption (the 600036 guard)
# --------------------------------------------------------------------------- #
def test_bank_is_not_flagged_for_90pct_debt_ratio(
    config: sel.FilterConfig,
    pilot_data: dict[str, Any],
) -> None:
    stock = pilot_data["stocks"]["600036.SH"]
    bench = pilot_data["stocks"]["000300.SH"]["price"]
    card = sel.build_health_card(stock, config, benchmark_price=bench)
    assert card["bank_exempt"] is True
    assert card["metrics"]["debt_ratio_pct"] == {"status": sel.BANK_EXEMPT, "value": None}
    assert card["metrics"]["gross_margin_pct"] == {"status": sel.BANK_EXEMPT, "value": None}
    assert card["metrics"]["earnings_cash_quality"]["status"] == sel.BANK_EXEMPT
    assert not any(flag["code"] == "DEBT_RATIO_HIGH" for flag in card["flags"])


def test_non_bank_with_same_debt_ratio_would_flag(config: sel.FilterConfig) -> None:
    synthetic = {
        "code": "999999.SZ",
        "name": "合成制造",
        "industry": "汽车",
        "evidence_level": sel.FUNDAMENTAL_PENDING,
        "f10": {
            "periods": [
                {
                    "report_date": "2026-09-30",
                    "notice_date": "2026-10-30",
                    "report_type": "三季报",
                    "revenue": Decimal("100"),
                    "net_profit_adjusted": Decimal("10"),
                    "eps_basic": Decimal("1"),
                    "cash_per_share": Decimal("1"),
                    "revenue_yoy": Decimal("0"),
                    "net_profit_adjusted_yoy": Decimal("0"),
                    "roe_weighted": Decimal("10"),
                    "gross_margin": Decimal("20"),
                    "debt_ratio": Decimal("90"),
                }
            ]
        },
        "price": {"days": {}, "amount_status": "UNKNOWN"},
    }
    card = sel.build_health_card(synthetic, config, benchmark_price=None)
    assert any(flag["code"] == "DEBT_RATIO_HIGH" for flag in card["flags"])
    assert card["status"] == sel.RISK_FLAG


# --------------------------------------------------------------------------- #
# 5. BYD PDF vs F10 zero residual and EPS split normalization
# --------------------------------------------------------------------------- #
def test_byd_pdf_parity_has_zero_residual(pilot_data: dict[str, Any]) -> None:
    parity = pilot_data["byd_pdf_parity"]
    assert parity["status"] == "PASSED"
    assert len(parity["checks"]) == 6
    for check in parity["checks"]:
        assert Decimal(check["residual"]) == 0
        assert Decimal(check["em_value"]) == Decimal(check["pdf_value"])

    parent_profit = NormalizedValue(
        field_id="net_profit_parent",
        raw_text="4084551000.00",
        value=Decimal("4084551000.00"),
        dimension="MONEY",
        currency="CNY",
        unit="元",
        scale=Decimal(1),
        period="2026Q1",
        scope="CONSOLIDATED",
        restatement_version="v1",
        disclosed_at="2026-04-29",
        page=2,
        locator="BYD_PDF:p2",
        status=COMPUTED,
        reasons=(),
        rounding_increment=None,
        unit_verified=True,
    )
    current_shares = NormalizedValue(
        field_id="shares_total",
        raw_text="9117197565",
        value=Decimal("9117197565"),
        dimension="SHARES",
        currency=None,
        unit="股",
        scale=Decimal(1),
        period="2026Q4",
        scope="CONSOLIDATED",
        restatement_version="v1",
        disclosed_at="2026-12-14",
        page=2,
        locator="BYD_QUOTE:p2",
        status=COMPUTED,
        reasons=(),
        rounding_increment=None,
        unit_verified=True,
    )
    eps = normalized_eps(parent_profit, current_shares)
    assert eps.status == COMPUTED
    assert eps.value is not None
    assert eps.value.quantize(Decimal("0.0001")) == Decimal("0.4480")
    assert eps.flags == ("CURRENT_SHARES_BASIS",)

    broken = deepcopy(pilot_data["stocks"]["002594.SZ"]["f10"])
    broken["periods"][3]["revenue"] = "150225314001.00"
    with pytest.raises(AssertionError, match="mismatch"):
        sel.assert_byd_pdf_parity(broken)


def test_byd_evidence_level_is_official_pdf(
    config: sel.FilterConfig,
    pilot_data: dict[str, Any],
) -> None:
    stock = pilot_data["stocks"]["002594.SZ"]
    bench = pilot_data["stocks"]["000300.SH"]["price"]
    card = sel.build_health_card(stock, config, benchmark_price=bench)
    assert card["evidence_level"] == "OFFICIAL_PDF_TRACED_AND_EM_F10_VERIFIED"
    assert card["evidence_refs"][0]["evidence_level"] == "OFFICIAL_PDF_TRACED_AND_EM_F10_VERIFIED"
    assert card["evidence_refs"][0]["disclosed_at"]


# --------------------------------------------------------------------------- #
# 6. HFQ split-gap detection
# --------------------------------------------------------------------------- #
def test_hfq_gap_detector_flags_fake_split() -> None:
    series = {
        "days": {
            "2026-01-05": {"close": 100.0},
            "2026-01-06": {"close": 70.0},  # -30%: below the -22% threshold
        }
    }
    scan = sel.scan_hfq_gaps(series, threshold=-0.22)
    assert scan["gap_count"] == 1
    assert scan["status"] == "PRICE_SERIES_SUSPECT"


def test_all_pilot_hfq_series_have_zero_fake_gaps(pilot_data: dict[str, Any]) -> None:
    for code, stock in pilot_data["stocks"].items():
        scan = stock["price"]["gap_scan"]
        assert scan["gap_count"] == 0, f"{code} has fake gap {scan['gaps']}"
        assert scan["status"] == "PASSED"


def test_price_metrics_never_fabricates_short_window() -> None:
    days = {f"2026-01-{i:02d}": {"close": 10 + i} for i in range(1, 11)}
    metrics = sel.price_metrics({"days": days}, None, windows=(20, 60))
    assert metrics["ma"]["ma20"]["status"] == "MISSING"
    assert metrics["ma"]["ma60"]["status"] == "MISSING"


def test_price_metrics_amount_is_unknown_not_zero(pilot_data: dict[str, Any]) -> None:
    for stock in pilot_data["stocks"].values():
        assert stock["price"]["amount_status"] == "UNKNOWN_TENCENT_NO_AMOUNT"
        for row in stock["price"]["days"].values():
            assert row["amount"] is None


def test_qt_parsing_recovers_byd_share_count(pilot_data: dict[str, Any]) -> None:
    quote = pilot_data["stocks"]["002594.SZ"]["price"]["qt_parsed"]
    assert quote["status"] == "PARSED"
    implied = Decimal(quote["total_market_cap_yi"]) * Decimal("100000000") / Decimal(quote["price"])
    disclosed = Decimal("9117197565")
    assert abs(implied - disclosed) / disclosed < Decimal("0.001")


def test_qt_mapping_rejects_invalid_array() -> None:
    assert sel.parse_qt(None, code="002594.SZ")["status"] == "UNAVAILABLE"
    assert sel.parse_qt(["51", "x"], code="002594.SZ")["status"] == "UNAVAILABLE"


def test_cache_records_refresh_failure_honestly(pilot_data: dict[str, Any]) -> None:
    assert pilot_data["cache_status"] == "REFRESH_FAILED_KEPT_VALID_CACHE"
    assert pilot_data["refresh_error"]
    assert pilot_data["cache_status"] != "FETCHED"


# --------------------------------------------------------------------------- #
# 7. Module-1 funnel honesty
# --------------------------------------------------------------------------- #
def test_unfetched_proxies_are_fundamental_pending(report: dict[str, Any]) -> None:
    funnel = report["sector_funnel"]
    assert funnel is not None
    rows = [row for sector in funnel["sectors"] for row in sector["rows"]]
    pending = [row for row in rows if row["fundamental_status"] == sel.FUNDAMENTAL_PENDING]
    assert pending, "expected at least one unfetched proxy"
    for row in pending:
        assert row["revenue_yoy"] is None
        assert row["net_profit_adjusted_yoy"] is None
        assert row["financial_evidence"] == sel.FUNDAMENTAL_PENDING


def test_funnel_contains_all_32_proxies_and_5_pilots(report: dict[str, Any]) -> None:
    funnel = report["sector_funnel"]
    totals = funnel["totals"]
    assert totals["sector_proxy_rows"] == 32
    assert totals["pilot_rows"] == 5
    assert totals["unique_codes"] == 34  # 32 proxies + 2 pilots outside the 4 sectors
    assert totals["fundamental_pending"] == 29


def test_funnel_does_not_invent_financials_for_chem_sector(report: dict[str, Any]) -> None:
    chem = next(s for s in report["sector_funnel"]["sectors"] if s["industry"] == "化工")
    for row in chem["rows"]:
        assert row["fundamental_status"] == sel.FUNDAMENTAL_PENDING
        assert row["revenue_yoy"] is None


# --------------------------------------------------------------------------- #
# 8. Report contract
# --------------------------------------------------------------------------- #
def test_report_flags_are_forced(report: dict[str, Any]) -> None:
    assert report["schema"] == sel.REPORT_SCHEMA
    assert report["status"] == "PROPOSED"
    assert report["authority"] is False
    assert report["investment_value"] == "UNKNOWN"
    assert report["calibration_status"] == "V1_CANDIDATE_UNCALIBRATED"


def test_all_five_pilots_have_health_cards(report: dict[str, Any]) -> None:
    assert set(report["health_cards"]) == {
        "002594.SZ",
        "002371.SZ",
        "600036.SH",
        "002463.SZ",
        "002048.SZ",
    }
    for card in report["health_cards"].values():
        assert card["status"] in {
            sel.CANDIDATE_PASS,
            sel.WATCH_NEEDS_CHECK,
            sel.RISK_FLAG,
        }
        assert card["evidence_refs"]


def test_every_formal_metric_has_a_disclosed_at(report: dict[str, Any]) -> None:
    for code, card in report["health_cards"].items():
        period_refs = [r for r in card["evidence_refs"] if r["kind"] == "FINANCIAL_PERIOD"]
        assert period_refs, code
        assert period_refs[0]["disclosed_at"]


# --------------------------------------------------------------------------- #
# 9. HTML contract (in-memory render, no external files)
# --------------------------------------------------------------------------- #
def test_html_has_no_external_assets(workbench_html: str) -> None:
    assert "http://" not in workbench_html
    assert "https://" not in workbench_html
    assert "<link" not in workbench_html
    assert "<img" not in workbench_html
    assert "@import" not in workbench_html
    assert workbench_html.count("<script") == 1


def test_html_contains_pilot_cards_and_funnel(workbench_html: str) -> None:
    for name in ("比亚迪", "北方华创", "招商银行", "沪电股份", "宁波华翔"):
        assert name in workbench_html
    assert "模块 1 板块联动候选漏斗" in workbench_html
    assert "FUNDAMENTAL_PENDING" not in workbench_html or "待补财报" in workbench_html
    assert workbench_html.count("<svg") >= 5


def test_html_declares_proposed_status(workbench_html: str) -> None:
    assert "status=PROPOSED" in workbench_html
    assert "authority=False" in workbench_html
    assert "investment_value=UNKNOWN" in workbench_html
