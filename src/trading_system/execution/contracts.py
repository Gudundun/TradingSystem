"""Only a rejection assessment is authorized in this T14 stage."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from trading_system.portfolio.contracts import PortfolioStateRef, StateRef
from trading_system.thesis.contracts import VersionRef

DEFINITION = "execution.assess-rejection@1"
OPERATION = "execution.assess-rejection"


class ExpectedAuthorization(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    plan_ref: VersionRef
    action_ref: VersionRef
    state_ref: StateRef
    policy_snapshot_ref: VersionRef
    mode: dict[str, str]


class AssessmentCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    contract_version: Literal["execution.assess-rejection@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    execution_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    decision_ref: VersionRef
    authorization_ref: VersionRef
    expected: ExpectedAuthorization
    execution_policy_ref: VersionRef
    market_snapshot_ref: VersionRef


class AuthorizationReader(Protocol):
    def fence(
        self,
        transaction: object,
        ref: dict[str, Any],
        *,
        decision_ref: dict[str, Any] | None = None,
    ) -> None: ...

    def operational_grants(self, transaction: object, identity: str) -> list[dict[str, Any]]: ...

    def read_in(self, c: Any, identity: str) -> dict[str, Any]: ...

    def authorize(
        self, transaction: object, identity: str, expected: dict[str, Any]
    ) -> dict[str, Any]: ...


class MarketReader(Protocol):
    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class ExecutionPolicyReader(Protocol):
    def read_execution(
        self,
        transaction: object,
        ref: dict[str, Any],
        *,
        historical: bool = False,
        admission: bool = False,
    ) -> dict[str, Any]: ...


class ReevaluationSource(Protocol):
    def reevaluation_source(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class FillFactReader(Protocol):
    """Exact published Fill/cost read only; no Execution write authority."""

    def read_fill(
        self, transaction: object, ref: dict[str, Any], *, portfolio_run_id: str | None = None
    ) -> dict[str, Any]: ...


class ReplanningExpectedAuthorization(ExpectedAuthorization):
    state_ref: PortfolioStateRef  # type: ignore[assignment]
