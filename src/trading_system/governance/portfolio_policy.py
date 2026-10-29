"""T12-B PortfolioConstraintPolicy: pure constraint closure over explicit synthetic inputs.

``evaluate_constraints`` is a pure function of the two frozen values it receives.
It reads no database, file, clock, network or global decimal state, and it never
sorts inputs, sizes quantities, builds a Plan, approves, trades or emits IO.

The module supplies no thresholds, no default numbers and no demonstration
factory: every fraction, amount and operator must be passed explicitly by the
caller. ``provenance``/``declaration`` mark the only supported use, arbitrary
synthetic test vectors. Nothing here is an investment policy, and the check is
limited to one given candidate target under a single Genesis state; it must not
be used for existing holdings, multiple candidates, unknown operation exposure
or a real mandate.
"""

from decimal import Decimal, localcontext
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

FAMILY: Final = "PortfolioConstraintPolicy"
METHOD: Final[Literal["portfolio-constraint@1"]] = "portfolio-constraint@1"


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _reject_inexact_number(value: object) -> object:
    """Only exact Decimal objects or numeric strings may reach Decimal parsing."""
    if isinstance(value, (bool, int, float)):
        raise ValueError("Supply an exact Decimal or numeric string, never float/bool/int")
    return value


class PortfolioConstraintParameters(FrozenModel):
    provenance: Literal["SYNTHETIC_TEST"]
    operator: str
    declaration: Literal["SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY"]
    max_instrument_fraction: Decimal = Field(ge=Decimal(0), le=Decimal(1), allow_inf_nan=False)
    max_risk_asset_fraction: Decimal = Field(ge=Decimal(0), le=Decimal(1), allow_inf_nan=False)
    min_cash_fraction: Decimal = Field(ge=Decimal(0), le=Decimal(1), allow_inf_nan=False)

    @field_validator("operator", mode="before")
    @classmethod
    def exact_operator(cls, value: object) -> object:
        if isinstance(value, str) and (not value.strip() or value != value.strip()):
            raise ValueError("Operator must be nonblank without surrounding whitespace")
        return value

    @field_validator(
        "max_instrument_fraction",
        "max_risk_asset_fraction",
        "min_cash_fraction",
        mode="before",
    )
    @classmethod
    def exact_fraction(cls, value: object) -> object:
        return _reject_inexact_number(value)


class ConstraintTarget(FrozenModel):
    equity: Decimal = Field(gt=Decimal(0), allow_inf_nan=False)
    target_notional: Decimal | None = Field(ge=Decimal(0), allow_inf_nan=False)
    remaining_cash: Decimal | None = Field(ge=Decimal(0), allow_inf_nan=False)

    @field_validator("equity", "target_notional", "remaining_cash", mode="before")
    @classmethod
    def exact_amount(cls, value: object) -> object:
        if value is None:
            return None
        return _reject_inexact_number(value)


class ConstraintDecision(FrozenModel):
    outcome: Literal["PASS", "FAIL", "INDETERMINATE"]
    violations: tuple[str, ...]
    method: Literal["portfolio-constraint@1"] = "portfolio-constraint@1"


def _exact_product(value: Decimal, fraction: Decimal) -> Decimal:
    """Multiply by a fraction with a local precision large enough for no rounding.

    Division is never used, so an equality boundary (amount == equity * fraction)
    stays exact. ``localcontext`` only affects this multiplication copy; the
    process-wide decimal context is untouched.
    """
    digits = len(value.as_tuple().digits) + len(fraction.as_tuple().digits)
    with localcontext() as context:
        context.prec = max(28, digits)
        return value * fraction


def _exponent(value: Decimal) -> int:
    """Return the integer exponent of an already validated finite Decimal."""
    exponent = value.as_tuple().exponent
    assert isinstance(exponent, int)
    return exponent


def _exact_sum(left: Decimal, right: Decimal) -> Decimal:
    """Add two amounts without leaving rounding to the process-wide context."""
    span = max(left.adjusted(), right.adjusted()) - min(_exponent(left), _exponent(right)) + 2
    with localcontext() as context:
        context.prec = max(28, span)
        return left + right


def evaluate_constraints(
    parameters: PortfolioConstraintParameters, target: ConstraintTarget
) -> ConstraintDecision:
    """Check one explicitly given candidate target; never choose it or approve it.

    Both models are rebuilt through ``model_validate(model_dump())`` first, so a
    model bypassed with ``model_construct``/``model_copy`` cannot smuggle an
    invalid value past validation. A missing target amount is genuine unknown,
    not zero. Checks run in a fixed order with strict comparisons: equality
    passes, and every crossed strict bound is reported in that order.
    """
    exact_parameters = PortfolioConstraintParameters.model_validate(parameters.model_dump())
    exact_target = ConstraintTarget.model_validate(target.model_dump())

    if exact_target.target_notional is None or exact_target.remaining_cash is None:
        return ConstraintDecision(outcome="INDETERMINATE", violations=("UNKNOWN_TARGET",))

    notional = exact_target.target_notional
    remaining = exact_target.remaining_cash
    equity = exact_target.equity

    violations: list[str] = []
    if notional > _exact_product(equity, exact_parameters.max_instrument_fraction):
        violations.append("INSTRUMENT_LIMIT")
    if notional > _exact_product(equity, exact_parameters.max_risk_asset_fraction):
        violations.append("RISK_ASSET_LIMIT")
    if remaining < _exact_product(equity, exact_parameters.min_cash_fraction):
        violations.append("CASH_FLOOR")
    if _exact_sum(notional, remaining) != equity:
        violations.append("CAPITAL_MISMATCH")

    return ConstraintDecision(
        outcome="FAIL" if violations else "PASS",
        violations=tuple(violations),
    )
