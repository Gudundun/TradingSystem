"""Versioned single-BYD review protocol and read-only Owner boundary."""

from datetime import datetime
from typing import Any, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.thesis.contracts import AssessmentRef


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class EvaluationHorizon(Record):
    contract_version: Literal["learning.horizon@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    protocol_version: Literal["learning.single-buy-mark-to-market@1"]
    horizon_id: str = Field(min_length=1, max_length=200)
    version: int = Field(ge=1)
    supersedes_key: str | None
    original_plan_ref: AssessmentRef
    initial_state_ref: PortfolioStateRef
    baseline_at: datetime
    start_at: datetime
    end_at: datetime
    benchmark: Literal["BYD_UNADJUSTED_BUY_HOLD_GROSS@1"]
    baseline_kinds: tuple[Literal["NO_ACTION_HOLD", "ORIGINAL_PLAN", "SIMPLE_MARKET"], ...]
    dataset_role: Literal["DISCOVERY", "VALIDATION", "HOLDOUT", "SHADOW"]
    dataset_ref: AssessmentRef
    experiment_ref: AssessmentRef

    @field_validator("baseline_at", "start_at", "end_at")
    @classmethod
    def aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("Timezone-aware horizon required")
        return value

    @model_validator(mode="after")
    def closed(self) -> Self:
        if self.end_at <= self.start_at or self.baseline_at > self.start_at:
            raise ValueError("Positive observation horizon required")
        if self.baseline_kinds != ("NO_ACTION_HOLD", "ORIGINAL_PLAN", "SIMPLE_MARKET"):
            raise ValueError("All three predeclared baselines in canonical order required")
        if (self.version == 1) != (self.supersedes_key is None):
            raise ValueError("A revised horizon must reference its immutable predecessor")
        return self


class ReviewCommand(Record):
    contract_version: Literal["learning.review@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    horizon_key: str = Field(pattern=r"^sha256/[0-9a-f]{2}/[0-9a-f]{64}$")
    decision_ref: AssessmentRef
    plan_ref: AssessmentRef | None
    fill_ref: AssessmentRef | None
    accounting_ref: AssessmentRef | None
    end_market_ref: AssessmentRef

    @model_validator(mode="after")
    def one_effect(self) -> Self:
        if len({self.plan_ref is None, self.fill_ref is None, self.accounting_ref is None}) != 1:
            raise ValueError("Supply the complete Plan/Fill/booking chain or none")
        return self


class ReviewFacts(Protocol):
    """Verified historical reads; exceptions propagate, never become zero."""

    def plan(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
    def state(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
    def decision(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
    def research_chain(self, transaction: object, decision: dict[str, Any]) -> dict[str, Any]: ...
    def fill(self, transaction: object, ref: dict[str, Any], run: str) -> dict[str, Any]: ...
    def booking(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
    def market(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
