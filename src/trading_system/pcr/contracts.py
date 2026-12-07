"""TEST-only PC&R commands and read-only Owner ports; no approval or execution."""

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from trading_system.portfolio.contracts import PortfolioStateRef, StateRef
from trading_system.thesis.contracts import AssessmentRef
from trading_system.workflow.contracts import WorkflowConflict

DEFINITION = "pcr.construct@1"
OPERATION = "pcr.construct"
METHOD = "pcr.single-buy-genesis@1"


class PlanSuperseded(WorkflowConflict):
    """The exact historical Plan is valid history but is no longer the current head."""

    def __init__(self, message: str, current_plan_ref: dict[str, str]) -> None:
        super().__init__(message)
        self.current_plan_ref = current_plan_ref


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ExpectedBaseVersion(FrozenModel):
    """Both the confirmed State and PC&R's previous Plan version form the business base."""

    portfolio_state_version: int = Field(ge=0)
    plan_version: int = Field(ge=0)


class ConstructionDeclaration(FrozenModel):
    kind: Literal["SYNTHETIC_OPERATOR_ASSERTION"]
    actor: str = Field(min_length=1)
    input_acceptance: Literal["SYNTHETIC_ENGINEERING_ONLY"]
    operational_exposure: Literal["NONE_CONFIRMED", "UNKNOWN"]

    @field_validator("actor")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if value != value.strip() or not value:
            raise ValueError("Explicit operator required")
        return value


class ConstructionCommand(FrozenModel):
    contract_version: Literal["pcr.construct@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    plan_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    candidate_ref: AssessmentRef  # exact T10 ProposalRef containing its one Candidate
    market_ref: AssessmentRef
    state_ref: StateRef
    policy_snapshot_ref: AssessmentRef
    expected_base_version: ExpectedBaseVersion
    declaration: ConstructionDeclaration
    method: Literal["pcr.single-buy-genesis@1"]
    as_of: datetime

    @field_validator("as_of")
    @classmethod
    def aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("Timezone-aware construction cutoff required")
        return value


class CandidateReader(Protocol):
    def read_candidate(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]: ...


class MarketReader(Protocol):
    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class HistoricalStateReader(Protocol):
    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class StateReader(HistoricalStateReader, Protocol):
    def fence(self, transaction: object, ref: dict[str, Any]) -> None: ...
    def assert_current(self, transaction: object, ref: dict[str, Any]) -> None: ...
    def assert_planning_current(self, transaction: object, ref: dict[str, Any]) -> None: ...
    def approval_path(self, transaction: object, ref: dict[str, Any]) -> str | None: ...


class ConstraintPolicyHistoryReader(Protocol):
    def read_portfolio(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]: ...


class ConstraintPolicyReader(ConstraintPolicyHistoryReader, Protocol):
    def freeze_portfolio(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class ReplanningCommand(ConstructionCommand):
    """Explicit opt-in; original ConstructionCommand stays closed."""

    contract_version: Literal["pcr.construct@2"]  # type: ignore[assignment]
    method: Literal["pcr.single-buy-replanning@2"]  # type: ignore[assignment]
    state_ref: PortfolioStateRef  # type: ignore[assignment]
    planning_snapshot_ref: AssessmentRef
    execution_policy_ref: AssessmentRef
