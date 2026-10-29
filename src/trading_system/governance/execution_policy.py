"""Explicit scenario parameters; no real fees, tax rates or production defaults."""

from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

METHOD = "execution.synthetic-rejection@1"


class ExecutionParameters(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    provenance: Literal["SYNTHETIC_TEST"]
    declaration: Literal["EXPLICIT_TEST_VECTOR_NOT_PRODUCTION_POLICY"]
    scenario_version: str = Field(
        pattern=r"^SYNTHETIC:[A-Za-z0-9_:./-]+@[1-9][0-9]*$", max_length=200
    )
    execution_model: Literal["execution.next-trading-day-open@1"]
    cost_model: Literal["execution.proportional-cost@1"]
    slippage_model: Literal["ZERO_V1"]
    currency: Literal["CNY"]
    price_unit: Literal["CNY_PER_SHARE"]
    rate_unit: Literal["FRACTION_OF_NOTIONAL"]
    age_unit: Literal["SECOND"]
    movement_unit: Literal["ABSOLUTE_FRACTION_OF_PLAN_PRICE"]
    fee_rate: Decimal = Field(ge=0, le=1, allow_inf_nan=False)
    tax_rate: Decimal = Field(ge=0, le=1, allow_inf_nan=False)
    max_data_age_seconds: Decimal = Field(ge=0, allow_inf_nan=False)
    max_price_movement_fraction: Decimal = Field(ge=0, le=1, allow_inf_nan=False)

    @field_validator(
        "fee_rate",
        "tax_rate",
        "max_data_age_seconds",
        "max_price_movement_fraction",
        mode="before",
    )
    @classmethod
    def exact_numbers(cls, value: object) -> object:
        if not isinstance(value, (str, Decimal)):
            raise ValueError("Explicit decimal text or Decimal required; no floats/bools/defaults")
        try:
            parsed = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("Valid explicit decimal text required") from exc
        if not parsed.is_finite() or len(parsed.as_tuple().digits) > 36:
            raise ValueError("Finite TEST decimal with at most 36 digits required")
        if abs(int(parsed.as_tuple().exponent)) > 18:
            raise ValueError("TEST decimal scale must be within 18 places")
        return parsed
