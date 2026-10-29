"""T12-B PortfolioConstraintPolicy: pure, explicit synthetic constraint checks.

Every fraction and amount below is an arbitrary synthetic test vector. None of
these values is an adopted investment limit, risk appetite or cash policy, and
no case here approves a target. Cases only observe the public
``evaluate_constraints`` result or the contract-level rejection.
"""

from decimal import Decimal, getcontext
from typing import Any

import pytest
from pydantic import ValidationError

from trading_system.governance.portfolio_policy import (
    FAMILY,
    METHOD,
    ConstraintDecision,
    ConstraintTarget,
    PortfolioConstraintParameters,
    evaluate_constraints,
)

FRACTIONS = (
    "max_instrument_fraction",
    "max_risk_asset_fraction",
    "min_cash_fraction",
)
AMOUNTS = ("equity", "target_notional", "remaining_cash")
DECLARATION = "SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY"


def parameters(**overrides: object) -> PortfolioConstraintParameters:
    """Explicit per-call synthetic fractions; nothing is defaulted by production code."""
    values: dict[str, object] = {
        "provenance": "SYNTHETIC_TEST",
        "operator": "SYNTHETIC-TEST-OPERATOR",
        "declaration": DECLARATION,
        "max_instrument_fraction": Decimal("0.10"),
        "max_risk_asset_fraction": Decimal("0.60"),
        "min_cash_fraction": Decimal("0.30"),
    }
    values.update(overrides)
    return PortfolioConstraintParameters.model_validate(values)


def target(
    *,
    equity: str | Decimal = "1000000",
    target_notional: str | Decimal | None = "100000",
    remaining_cash: str | Decimal | None = "900000",
) -> ConstraintTarget:
    return ConstraintTarget.model_validate(
        {
            "equity": equity,
            "target_notional": target_notional,
            "remaining_cash": remaining_cash,
        }
    )


def errors_of(exc_info: pytest.ExceptionInfo[ValidationError]) -> list[Any]:
    return [(error["loc"], error["type"]) for error in exc_info.value.errors()]


def test_family_and_method_are_fixed() -> None:
    assert FAMILY == "PortfolioConstraintPolicy"
    assert METHOD == "portfolio-constraint@1"
    decision = evaluate_constraints(parameters(), target())
    assert decision.method == METHOD == "portfolio-constraint@1"


def test_all_parameter_and_target_fields_are_required() -> None:
    # No production default number, operator or declaration may exist.
    assert all(field.is_required() for field in PortfolioConstraintParameters.model_fields.values())
    assert all(field.is_required() for field in ConstraintTarget.model_fields.values())
    with pytest.raises(ValidationError) as caught:
        PortfolioConstraintParameters.model_validate({})
    assert {(loc, kind) for loc, kind in errors_of(caught)} == {
        (("provenance",), "missing"),
        (("operator",), "missing"),
        (("declaration",), "missing"),
        (("max_instrument_fraction",), "missing"),
        (("max_risk_asset_fraction",), "missing"),
        (("min_cash_fraction",), "missing"),
    }
    with pytest.raises(ValidationError) as caught:
        ConstraintTarget.model_validate({"equity": "1000000"})
    assert {(loc, kind) for loc, kind in errors_of(caught)} == {
        (("target_notional",), "missing"),
        (("remaining_cash",), "missing"),
    }


def test_enums_are_exact() -> None:
    for field, value in (
        ("provenance", "PRODUCTION"),
        ("declaration", "REAL_INVESTMENT_POLICY"),
    ):
        with pytest.raises(ValidationError) as caught:
            parameters(**{field: value})
        assert errors_of(caught) == [((field,), "literal_error")]


def test_extra_fields_are_forbidden_everywhere() -> None:
    with pytest.raises(ValidationError) as caught:
        parameters(unexpected=Decimal("1"))
    assert errors_of(caught) == [(("unexpected",), "extra_forbidden")]
    with pytest.raises(ValidationError) as caught:
        ConstraintTarget.model_validate(
            {"equity": "1", "target_notional": "0", "remaining_cash": "1", "extra": "x"}
        )
    assert errors_of(caught) == [(("extra",), "extra_forbidden")]
    with pytest.raises(ValidationError) as caught:
        ConstraintDecision.model_validate({"outcome": "PASS", "violations": (), "extra": True})
    assert errors_of(caught) == [(("extra",), "extra_forbidden")]


def test_models_are_frozen() -> None:
    params = parameters()
    with pytest.raises(ValidationError):
        params.__setattr__("operator", "MUTATED")
    with pytest.raises(ValidationError):
        target().__setattr__("equity", Decimal("1"))


@pytest.mark.parametrize("operator", ["", "   ", "\t\n", " OP", "OP ", " OP "])
def test_blank_or_untrimmed_operator_is_rejected(operator: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parameters(operator=operator)
    assert errors_of(caught) == [(("operator",), "value_error")]


def test_operator_is_kept_verbatim() -> None:
    params = parameters(operator="SYNTHETIC OPERATOR/1")
    assert params.operator == "SYNTHETIC OPERATOR/1"


@pytest.mark.parametrize("field", FRACTIONS)
@pytest.mark.parametrize("inexact", [0, 1, 0.5, True, False])
def test_fractions_reject_int_float_and_bool(field: str, inexact: object) -> None:
    with pytest.raises(ValidationError) as caught:
        parameters(**{field: inexact})
    assert errors_of(caught) == [((field,), "value_error")]


@pytest.mark.parametrize("field", FRACTIONS)
@pytest.mark.parametrize("nonfinite", ["NaN", "Infinity", "-Infinity", Decimal("NaN")])
def test_fractions_reject_nonfinite(field: str, nonfinite: object) -> None:
    with pytest.raises(ValidationError) as caught:
        parameters(**{field: nonfinite})
    assert errors_of(caught) == [((field,), "finite_number")]


@pytest.mark.parametrize("field", FRACTIONS)
@pytest.mark.parametrize(
    ("value", "kind"), [("-0.01", "greater_than_equal"), ("1.01", "less_than_equal")]
)
def test_fraction_range_is_closed_unit_interval(field: str, value: str, kind: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parameters(**{field: value})
    assert errors_of(caught) == [((field,), kind)]


def test_zero_and_one_fraction_bounds_are_valid() -> None:
    zero = parameters(
        max_instrument_fraction="0", max_risk_asset_fraction="0", min_cash_fraction="0"
    )
    assert zero.max_instrument_fraction == Decimal(0)
    one = parameters(
        max_instrument_fraction="1", max_risk_asset_fraction="1", min_cash_fraction="1"
    )
    assert one.min_cash_fraction == Decimal(1)


def test_string_and_decimal_inputs_are_both_exact() -> None:
    from_string = parameters(max_instrument_fraction="0.123456789012345678901234567890")
    from_decimal = parameters(max_instrument_fraction=Decimal("0.123456789012345678901234567890"))
    assert from_string == from_decimal
    assert str(from_string.max_instrument_fraction) == "0.123456789012345678901234567890"


def test_instrument_limit_may_exceed_risk_limit_without_invented_conflict() -> None:
    # The stricter bound closes the target; the looser one is not a conflict.
    params = parameters(max_instrument_fraction="0.60", max_risk_asset_fraction="0.20")
    decision = evaluate_constraints(
        params, target(target_notional="300000", remaining_cash="700000")
    )
    assert decision.outcome == "FAIL"
    assert decision.violations == ("RISK_ASSET_LIMIT",)


@pytest.mark.parametrize("field", AMOUNTS)
@pytest.mark.parametrize("inexact", [1, 0, 1.0, True, False])
def test_amounts_reject_int_float_and_bool(field: str, inexact: object) -> None:
    values: dict[str, object] = {
        "equity": "1000000",
        "target_notional": "100000",
        "remaining_cash": "900000",
    }
    values[field] = inexact
    with pytest.raises(ValidationError) as caught:
        ConstraintTarget.model_validate(values)
    assert errors_of(caught) == [((field,), "value_error")]


@pytest.mark.parametrize("field", AMOUNTS)
@pytest.mark.parametrize("nonfinite", ["NaN", "Infinity", "-Infinity"])
def test_amounts_reject_nonfinite(field: str, nonfinite: str) -> None:
    values: dict[str, object] = {
        "equity": "1000000",
        "target_notional": "100000",
        "remaining_cash": "900000",
    }
    values[field] = nonfinite
    with pytest.raises(ValidationError) as caught:
        ConstraintTarget.model_validate(values)
    assert errors_of(caught) == [((field,), "finite_number")]


@pytest.mark.parametrize(("equity", "kind"), [("0", "greater_than"), ("-1", "greater_than")])
def test_equity_must_be_positive(equity: str, kind: str) -> None:
    with pytest.raises(ValidationError) as caught:
        target(equity=equity)
    assert errors_of(caught) == [(("equity",), kind)]


@pytest.mark.parametrize("field", ["target_notional", "remaining_cash"])
def test_target_amounts_cannot_be_negative(field: str) -> None:
    values: dict[str, object] = {
        "equity": "1000000",
        "target_notional": "100000",
        "remaining_cash": "900000",
    }
    values[field] = "-1"
    with pytest.raises(ValidationError) as caught:
        ConstraintTarget.model_validate(values)
    assert errors_of(caught) == [((field,), "greater_than_equal")]


@pytest.mark.parametrize("field", ["target_notional", "remaining_cash"])
def test_none_target_amount_is_unknown_not_zero(field: str) -> None:
    values: dict[str, object] = {
        "equity": "1000000",
        "target_notional": "100000",
        "remaining_cash": "900000",
    }
    values[field] = None
    decision = evaluate_constraints(parameters(), ConstraintTarget.model_validate(values))
    assert decision.outcome == "INDETERMINATE"
    assert decision.violations == ("UNKNOWN_TARGET",)


def test_both_none_target_amounts_are_unknown() -> None:
    decision = evaluate_constraints(parameters(), target(target_notional=None, remaining_cash=None))
    assert (decision.outcome, decision.violations) == ("INDETERMINATE", ("UNKNOWN_TARGET",))


def test_unknown_target_wins_over_would_be_violations() -> None:
    # Fractions that would fail if the missing amount were guessed as zero.
    params = parameters(max_instrument_fraction="0", max_risk_asset_fraction="0")
    decision = evaluate_constraints(params, target(target_notional=None, remaining_cash=None))
    assert (decision.outcome, decision.violations) == ("INDETERMINATE", ("UNKNOWN_TARGET",))


def test_each_violation_reported_individually() -> None:
    instrument = evaluate_constraints(
        parameters(
            max_instrument_fraction="0.05", max_risk_asset_fraction="0.9", min_cash_fraction="0.1"
        ),
        target(),
    )
    assert (instrument.outcome, instrument.violations) == ("FAIL", ("INSTRUMENT_LIMIT",))
    risk = evaluate_constraints(
        parameters(
            max_instrument_fraction="0.9", max_risk_asset_fraction="0.05", min_cash_fraction="0.1"
        ),
        target(),
    )
    assert (risk.outcome, risk.violations) == ("FAIL", ("RISK_ASSET_LIMIT",))
    cash = evaluate_constraints(
        parameters(
            max_instrument_fraction="0.9", max_risk_asset_fraction="0.9", min_cash_fraction="0.95"
        ),
        target(),
    )
    assert (cash.outcome, cash.violations) == ("FAIL", ("CASH_FLOOR",))
    capital = evaluate_constraints(
        parameters(
            max_instrument_fraction="0.9", max_risk_asset_fraction="0.9", min_cash_fraction="0"
        ),
        target(remaining_cash="800000"),
    )
    assert (capital.outcome, capital.violations) == ("FAIL", ("CAPITAL_MISMATCH",))


def test_all_violations_keep_fixed_order() -> None:
    params = parameters(
        max_instrument_fraction="0.01", max_risk_asset_fraction="0.02", min_cash_fraction="0.90"
    )
    decision = evaluate_constraints(
        params, target(target_notional="500000", remaining_cash="100000")
    )
    assert decision.outcome == "FAIL"
    assert decision.violations == (
        "INSTRUMENT_LIMIT",
        "RISK_ASSET_LIMIT",
        "CASH_FLOOR",
        "CAPITAL_MISMATCH",
    )


def test_strict_boundaries_pass_on_equality() -> None:
    assert (
        evaluate_constraints(
            parameters(
                max_instrument_fraction="0.10",
                max_risk_asset_fraction="0.90",
                min_cash_fraction="0",
            ),
            target(target_notional="100000", remaining_cash="900000"),
        ).violations
        == ()
    )
    assert (
        evaluate_constraints(
            parameters(
                max_instrument_fraction="0.90",
                max_risk_asset_fraction="0.10",
                min_cash_fraction="0",
            ),
            target(target_notional="100000", remaining_cash="900000"),
        ).violations
        == ()
    )
    assert (
        evaluate_constraints(
            parameters(
                max_instrument_fraction="0.90",
                max_risk_asset_fraction="0.90",
                min_cash_fraction="0.90",
            ),
            target(target_notional="100000", remaining_cash="900000"),
        ).violations
        == ()
    )
    assert (
        evaluate_constraints(
            parameters(
                max_instrument_fraction="1", max_risk_asset_fraction="1", min_cash_fraction="0"
            ),
            target(equity="1", target_notional="1", remaining_cash="0"),
        ).outcome
        == "PASS"
    )


def test_zero_limits_and_zero_notional_are_effective_without_false_violation() -> None:
    zero_limits = evaluate_constraints(
        parameters(max_instrument_fraction="0", max_risk_asset_fraction="0", min_cash_fraction="1"),
        target(equity="1000000", target_notional="0", remaining_cash="1000000"),
    )
    assert (zero_limits.outcome, zero_limits.violations) == ("PASS", ())
    positive = evaluate_constraints(
        parameters(max_instrument_fraction="0", max_risk_asset_fraction="0", min_cash_fraction="0"),
        target(equity="1000000", target_notional="1", remaining_cash="999999"),
    )
    assert positive.violations == ("INSTRUMENT_LIMIT", "RISK_ASSET_LIMIT")


def test_capital_identity_is_exact_decimal_not_float() -> None:
    decision = evaluate_constraints(
        parameters(max_instrument_fraction="1", max_risk_asset_fraction="1", min_cash_fraction="0"),
        target(equity="0.3", target_notional="0.1", remaining_cash="0.2"),
    )
    assert (decision.outcome, decision.violations) == ("PASS", ())


def test_comparison_uses_exact_product_without_division_rounding() -> None:
    # equity * fraction is exactly 40 nines; a rounded product would become 1 and
    # hide the instrument breach for a notional of exactly 1.
    long_fraction = "0.3333333333333333333333333333333333333333"
    params = parameters(
        max_instrument_fraction=long_fraction, max_risk_asset_fraction="1", min_cash_fraction="0"
    )
    boundary = evaluate_constraints(
        params,
        target(
            equity="3",
            target_notional="0.9999999999999999999999999999999999999999",
            remaining_cash="2.0000000000000000000000000000000000000001",
        ),
    )
    assert (boundary.outcome, boundary.violations) == ("PASS", ())
    breached = evaluate_constraints(
        params, target(equity="3", target_notional="1", remaining_cash="2")
    )
    assert (breached.outcome, breached.violations) == ("FAIL", ("INSTRUMENT_LIMIT",))


def test_tampered_parameters_are_revalidated() -> None:
    legit = parameters()
    whitespace = PortfolioConstraintParameters.model_construct(
        **{**legit.model_dump(), "operator": " OP"}
    )
    with pytest.raises(ValidationError) as caught:
        evaluate_constraints(whitespace, target())
    assert errors_of(caught) == [(("operator",), "value_error")]

    wrong_declaration = legit.model_copy(update={"declaration": "REAL_POLICY"})
    with pytest.raises(ValidationError) as caught:
        evaluate_constraints(wrong_declaration, target())
    assert errors_of(caught) == [(("declaration",), "literal_error")]

    nonfinite = legit.model_copy(update={"max_risk_asset_fraction": Decimal("NaN")})
    with pytest.raises(ValidationError) as caught:
        evaluate_constraints(nonfinite, target())
    assert errors_of(caught) == [(("max_risk_asset_fraction",), "finite_number")]


def test_tampered_target_is_revalidated() -> None:
    legit = target()
    zero_equity = legit.model_copy(update={"equity": Decimal("0")})
    with pytest.raises(ValidationError) as caught:
        evaluate_constraints(parameters(), zero_equity)
    assert errors_of(caught) == [(("equity",), "greater_than")]

    negative = legit.model_copy(update={"remaining_cash": Decimal("-1")})
    with pytest.raises(ValidationError) as caught:
        evaluate_constraints(parameters(), negative)
    assert errors_of(caught) == [(("remaining_cash",), "greater_than_equal")]

    nonfinite = legit.model_copy(update={"target_notional": Decimal("Infinity")})
    with pytest.raises(ValidationError) as caught:
        evaluate_constraints(parameters(), nonfinite)
    assert errors_of(caught) == [(("target_notional",), "finite_number")]


def test_revalidated_constructed_unknown_target_stays_unknown() -> None:
    constructed = ConstraintTarget.model_construct(
        equity=Decimal("1000000"), target_notional=None, remaining_cash=Decimal("1000000")
    )
    decision = evaluate_constraints(parameters(), constructed)
    assert (decision.outcome, decision.violations) == ("INDETERMINATE", ("UNKNOWN_TARGET",))


def test_inputs_are_not_mutated_and_results_are_deterministic() -> None:
    params = parameters(
        max_instrument_fraction="0.10", max_risk_asset_fraction="0.20", min_cash_fraction="0.90"
    )
    subject = target(target_notional="500000", remaining_cash="100000")
    params_before = params.model_dump()
    target_before = subject.model_dump()
    first = evaluate_constraints(params, subject)
    second = evaluate_constraints(params, subject)
    assert first == second
    assert first.violations == (
        "INSTRUMENT_LIMIT",
        "RISK_ASSET_LIMIT",
        "CASH_FLOOR",
        "CAPITAL_MISMATCH",
    )
    assert params.model_dump() == params_before
    assert subject.model_dump() == target_before


def test_global_decimal_context_is_untouched() -> None:
    context = getcontext()
    before = (context.prec, context.rounding, context.Emax, context.Emin, context.flags.copy())
    evaluate_constraints(
        parameters(max_instrument_fraction="0.33", min_cash_fraction="0.33"),
        target(
            equity="123456789012345678901234567890",
            target_notional="1",
            remaining_cash="123456789012345678901234567889",
        ),
    )
    after = (context.prec, context.rounding, context.Emax, context.Emin, context.flags.copy())
    assert after == before


def test_decision_contract_is_fixed() -> None:
    assert set(ConstraintDecision.model_fields) == {"outcome", "violations", "method"}
    assert ConstraintDecision.model_fields["outcome"].is_required()
    assert ConstraintDecision.model_fields["violations"].is_required()
    with pytest.raises(ValidationError) as caught:
        ConstraintDecision(outcome="UNKNOWN", violations=())
    assert errors_of(caught) == [(("outcome",), "literal_error")]
    with pytest.raises(ValidationError) as caught:
        ConstraintDecision(outcome="PASS", violations=(), method="portfolio-constraint@2")
    assert errors_of(caught) == [(("method",), "literal_error")]
    decision = evaluate_constraints(parameters(), target())
    assert isinstance(decision.violations, tuple)
