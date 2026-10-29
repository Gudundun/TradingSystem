"""T07 public, versioned TEST contracts; no real investor mandate is implied."""

from datetime import datetime
from typing import Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from trading_system.kernel.primitives import Ref

FAMILY: Final = "InvestmentScopePolicy"
METHOD = "investment-scope@1"
DEFINITION = "t07.investment-scope@1"
OPERATION = "governance.scope-check@1"


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ScopeParameters(FrozenModel):
    provenance: Literal["SYNTHETIC_TEST"]
    allowed: tuple[Ref[object], ...]
    denied: tuple[Ref[object], ...]
    unlisted_behavior: Literal["DENY", "INDETERMINATE"]

    @model_validator(mode="after")
    def unambiguous(self) -> ScopeParameters:
        for ref in (*self.allowed, *self.denied):
            exact(ref.object_id)
            exact(ref.version)
        if (
            len(set(self.allowed)) != len(self.allowed)
            or len(set(self.denied)) != len(self.denied)
            or set(self.allowed) & set(self.denied)
        ):
            raise ValueError("Duplicate or conflicting synthetic scope members")
        return self


class ScopeInput(FrozenModel):
    provenance: Literal["SYNTHETIC_TEST"]
    subject_ref: Ref[object] | None
    as_of: datetime
    evaluation_type: Literal["DECISION_PREFLIGHT"]

    @model_validator(mode="after")
    def exact_subject(self) -> ScopeInput:
        if self.subject_ref is not None:
            exact(self.subject_ref.object_id)
            exact(self.subject_ref.version)
        return self

    @field_validator("as_of")
    @classmethod
    def aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timezone-aware as_of required")
        return value


class ScopeDecision(FrozenModel):
    outcome: Literal["PASS", "FAIL", "INDETERMINATE"]
    rule_outcome: Literal["PASS", "VIOLATED", "INDETERMINATE"]
    reason: Literal[
        "EXPLICIT_ALLOW", "EXPLICIT_DENY", "UNLISTED_DENY", "UNLISTED", "MISSING_SUBJECT"
    ]
    enforcement: Literal["HARD_CONSTRAINT"] = "HARD_CONSTRAINT"


class ScopeEvaluator(Protocol):
    def __call__(self, parameters: ScopeParameters, context: ScopeInput) -> ScopeDecision: ...


class PolicyCheckResult(FrozenModel):
    evaluation_ref: Ref[object]
    policy_version_ref: Ref[object]
    policy_snapshot_ref: Ref[object]
    evaluation_context_ref: Ref[object]
    input_hash: str
    parameter_hash: str
    method: str
    decision: ScopeDecision
    workflow_run_id: str
    request_id: str
    evaluated_at: datetime


class ActiveHead(FrozenModel):
    family: Literal[
        "InvestmentScopePolicy", "PortfolioConstraintPolicy", "ApprovalPolicy", "ExecutionPolicy"
    ]
    generation: int
    policy_snapshot_ref: Ref[object] | None
    event_id: str | None


def exact(value: str) -> str:
    if (
        not value
        or len(value) > 200
        or value.strip() != value
        or value.lower() in {"latest", "current"}
    ):
        raise ValueError("Exact nonempty identity/version required")
    return value
