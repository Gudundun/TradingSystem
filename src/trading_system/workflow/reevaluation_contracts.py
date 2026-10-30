"""T15 pure TEST-only Reevaluation: a stale Fill fact returns to explicit new inputs.

This module holds no storage, threshold, permission or execution entry point. It
only freezes the replacement command and checks a caller-supplied source dict
that the main Owner must itself have verified against the owning modules.
"""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_system.decision.contracts import DecisionCommand
from trading_system.pcr.contracts import ConstructionCommand, ReplanningCommand
from trading_system.thesis.contracts import VersionRef

DEFINITION = "main.reevaluation@1"
OPERATION = "main.reevaluation"
STALE_REASON = "STALE_REQUIRES_REEVALUATION"
FILL_RESULT_CONTRACT = "execution.fill-result@1"
SOURCE_KEYS = frozenset({"execution", "authorization", "old_decision_id"})


class ReevaluationCommand(BaseModel):
    """Exact new Decision, with Construction only for an explicit proposal."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    contract_version: Literal["main.reevaluation@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    reevaluation_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    execution_ref: VersionRef
    decision: DecisionCommand
    construction: ConstructionCommand | None

    @model_validator(mode="after")
    def exact_new_chain(self) -> Self:
        if self.execution_ref.version != "1":
            raise ValueError("Reevaluation consumes exact Fill result version 1")
        if self.decision.outcome == "NO_ACTION":
            if self.construction is not None:
                raise ValueError("NO_ACTION must not carry a construction request")
            return self
        candidate = self.decision.candidate
        if candidate is None or self.construction is None:
            raise ValueError("Reevaluation requires an explicit PROPOSAL candidate")
        if candidate.direction != "BUY":
            raise ValueError("Only the closed Genesis BUY closure is supported")
        if self.construction.candidate_ref.model_dump() != {
            "object_id": self.decision.decision_id + ":proposal",
            "version": "1",
        }:
            raise ValueError("Construction must consume exactly the new proposal")
        return self


def validate_replacement(command: ReevaluationCommand, source: dict[str, Any]) -> None:
    """Refuse anything but a pure stale rejection of the exact original binding.

    ``source`` is ``{"execution": Owner-verified Fill result, "authorization":
    original Envelope}`` plus an optional ``old_decision_id`` naming the Plan's
    candidate Decision. Unknown source keys, guessed identities and partial
    stale reasons are refused; no historical object is modified.
    """
    if not isinstance(source, dict) or set(source) - SOURCE_KEYS:
        raise ValueError("Exact execution/authorization source required")
    execution = source.get("execution")
    authorization = source.get("authorization")
    if not isinstance(execution, dict) or not isinstance(authorization, dict):
        raise ValueError("Exact execution/authorization source required")
    _pure_stale_rejection(execution, command)
    _original_binding(authorization, command)
    old_decision_id = source.get("old_decision_id")
    if old_decision_id is not None:
        if not isinstance(old_decision_id, str) or not old_decision_id.strip():
            raise ValueError("Exact old candidate Decision identity required when supplied")
        if command.decision.decision_id == old_decision_id:
            raise ValueError("Reevaluation must create a new Decision identity")


def _pure_stale_rejection(execution: dict[str, Any], command: ReevaluationCommand) -> None:
    reasons = execution.get("reasons")
    if (
        execution.get("owner") != "execution"
        or execution.get("contract_version") != FILL_RESULT_CONTRACT
        or execution.get("applicability") != "SYNTHETIC_TEST_ONLY"
        or execution.get("outcome") != "REJECTED"
        or execution.get("execution_success") is not False
        or type(execution.get("fill_count")) is not int
        or execution.get("fill_count") != 0
        or execution.get("fill") is not None
        or execution.get("authorization_consumed") is not False
    ):
        raise ValueError("Exact rejected Fill fact with zero Fill/consumption required")
    if (
        not isinstance(reasons, list)
        or not reasons
        or any(not isinstance(reason, str) for reason in reasons)
        or set(reasons) != {STALE_REASON}
    ):
        raise ValueError("Only a pure stale rejection may return to reevaluation")
    if execution.get("execution_ref") != command.execution_ref.model_dump():
        raise ValueError("Reevaluation must cite exactly the verified Fill result")


def _original_binding(authorization: dict[str, Any], command: ReevaluationCommand) -> None:
    mode = authorization.get("mode")
    if not isinstance(mode, dict):
        raise ValueError("Exact TEST SHADOW authorization mode required")
    if mode.get("environment") != "TEST" or mode.get("portfolio_mode") != "SHADOW":
        raise ValueError("Only TEST SHADOW authorization may be reevaluated")
    # The current Envelope carries environment/portfolio_mode/approval_path only;
    # an explicit execution_mode, when present, still may not widen the mode.
    if "execution_mode" in mode and mode["execution_mode"] != "SHADOW":
        raise ValueError("Only SHADOW execution authorization may be reevaluated")
    plan_ref = VersionRef.model_validate(authorization.get("plan_ref"))
    VersionRef.model_validate(authorization.get("action_ref"))
    scope = authorization.get("action_scope")
    if not isinstance(scope, dict):
        raise ValueError("Exact original action scope required")
    if command.construction is None:
        # Main verifies the new NO_ACTION Thesis subject through Decision's Owner
        # port. No Plan/State/economic target is constructed by this outcome.
        return
    if command.construction.plan_id == plan_ref.object_id:
        raise ValueError("Reevaluation must construct a new Plan identity")
    if authorization.get("state_ref") != command.construction.state_ref.model_dump():
        raise ValueError("Reevaluation must keep the exact original PortfolioState")
    candidate = command.decision.candidate
    if candidate is None:
        raise ValueError("Reevaluation requires an explicit PROPOSAL candidate")
    if (scope.get("instrument"), scope.get("direction")) != (
        candidate.instrument,
        candidate.direction,
    ):
        raise ValueError("Reevaluation must keep the original instrument and BUY direction")


class ReplanningReevaluationCommand(ReevaluationCommand):
    """Opt-in reference compatibility; still requires a real original stale fact."""

    contract_version: Literal["main.reevaluation@2"]  # type: ignore[assignment]
    construction: ReplanningCommand | None
