"""TEST declarations are distinct from upstream validity and real investment policy."""

from datetime import datetime
from typing import Any, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from trading_system.decision.candidate import PortfolioCandidateHandoff as PortfolioCandidateHandoff
from trading_system.thesis.contracts import AssessmentRef, VersionRef
from trading_system.workflow.application import LocalCapability

DEFINITION = "t10.decision@1"
OPERATION = "decision.evaluate@1"


class DecisionReader(Protocol):
    def read(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]: ...


class ReevaluationDecisionReader(DecisionReader, Protocol):
    def reevaluation_subject(
        self, transaction: object, command: dict[str, Any], *, historical: bool = False
    ) -> str: ...


class MonitoredDecisionOwner(ReevaluationDecisionReader, LocalCapability, Protocol):
    def freeze_monitoring(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]: ...


class PortfolioTestContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    context_ref: VersionRef
    kind: Literal["SYNTHETIC_NON_PORTFOLIO_STATE"]
    description: str = Field(min_length=1, max_length=2000)

    @field_validator("description")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Explicit TEST context description required")
        return value


class DecisionDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    kind: Literal["SYNTHETIC_OPERATOR_ASSERTION"]
    actor: str = Field(min_length=1, max_length=200)
    readiness: Literal["READY", "UNKNOWN", "BLOCKED"]
    support: list[str] = Field(min_length=1, max_length=100)
    counter_evidence: list[str] = Field(max_length=100)
    challenge_checked: bool
    basis_refs: list[VersionRef] = Field(min_length=1, max_length=100)
    business_reason: str = Field(min_length=1, max_length=2000)

    @field_validator("actor", "business_reason")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Explicit actor and business reason required")
        return value

    @field_validator("support", "counter_evidence")
    @classmethod
    def nonblank_members(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("Blank business statements refused")
        return value


class DecisionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    provenance: Literal["SYNTHETIC_TEST"]
    decision_id: str = Field(min_length=1, max_length=200)
    thesis_ref: AssessmentRef
    valuation_branch_ref: AssessmentRef | None
    policy_context_ref: AssessmentRef
    portfolio_context: PortfolioTestContext
    declaration: DecisionDeclaration
    outcome: Literal["NO_ACTION", "PROPOSAL"]
    expires_at: datetime
    candidate: PortfolioCandidateHandoff | None

    @model_validator(mode="after")
    def shape(self) -> Self:
        if not self.decision_id.strip() or self.expires_at.utcoffset() is None:
            raise ValueError("Explicit identity and aware expiry required")
        if (self.outcome == "PROPOSAL") != (self.candidate is not None):
            raise ValueError("Only PROPOSAL carries a candidate")
        return self
