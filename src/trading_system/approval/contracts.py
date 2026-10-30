"""Read-only Owner port for approval inputs; no synthetic permission defaults."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_system.portfolio.contracts import PortfolioStateRef, StateRef
from trading_system.thesis.contracts import VersionRef

DEFINITION = "approval.decide@1"
OPERATION = "approval.decide"


class ApprovalCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    contract_version: Literal["approval.decide@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    decision_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    path: Literal["HUMAN", "AUTO"]
    plan_ref: VersionRef
    action_ref: VersionRef
    state_ref: StateRef
    policy_snapshot_ref: VersionRef
    display_ref: VersionRef | None
    disposition: Literal["APPROVE", "REJECT", "DEFER", "REQUEST_REEVALUATION"] | None

    @model_validator(mode="after")
    def independent_paths(self) -> ApprovalCommand:
        if self.path == "HUMAN":
            if self.display_ref is None or self.disposition is None:
                raise ValueError("HUMAN requires actual display and explicit disposition")
        elif self.display_ref is not None or self.disposition is not None:
            raise ValueError("AUTO is an independent policy evaluation, never a human choice")
        return self


class PlanReader(Protocol):
    def fence(
        self, transaction: object, ref: dict[str, Any], *, plan_ref: dict[str, Any] | None = None
    ) -> None: ...

    def approval_input(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]: ...


class ApprovalPolicyReader(Protocol):
    def read_approval(
        self,
        transaction: object,
        ref: dict[str, Any],
        *,
        historical: bool = False,
        admission: bool = False,
    ) -> dict[str, Any]: ...


class CalendarReader(Protocol):
    def read_calendar(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class ReplanningApprovalCommand(ApprovalCommand):
    contract_version: Literal["approval.decide@2"]  # type: ignore[assignment]
    state_ref: PortfolioStateRef  # type: ignore[assignment]
