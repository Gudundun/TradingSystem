"""T22 formal Main operation; local artifact keys alone have no publication authority."""

from typing import Any, Literal, Self

from pydantic import Field, model_validator

from trading_system.learning.contracts import EvaluationHorizon, Record, ReviewCommand
from trading_system.thesis.contracts import AssessmentRef

DEFINITION = "learning.operation@1"
OPERATION = "learning.operation"
MIGRATION = "0024_t22_learning_candidate"


class OperationCommand(Record):
    contract_version: Literal["learning.operation@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    operation_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    kind: Literal["DECLARE", "REVIEW", "PROPOSE"]
    horizon: EvaluationHorizon | None
    horizon_ref: AssessmentRef | None
    predecessor_ref: AssessmentRef | None
    review: ReviewCommand | None
    source_review_ref: AssessmentRef | None
    change_kind: Literal["REMOVE", "MERGE", "SIMPLIFY", "REVERT", "INVESTIGATE"] | None
    reason: str | None = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def closed(self) -> Self:
        supplied = {
            name
            for name in (
                "horizon",
                "horizon_ref",
                "predecessor_ref",
                "review",
                "source_review_ref",
                "change_kind",
                "reason",
            )
            if self.__dict__[name] is not None
        }
        expected = {
            "DECLARE": {"horizon"},
            "REVIEW": {"horizon_ref", "review"},
            "PROPOSE": {"source_review_ref", "change_kind", "reason"},
        }[self.kind]
        if self.kind == "DECLARE" and self.horizon is not None and self.horizon.version > 1:
            expected = expected | {"predecessor_ref"}
        if supplied != expected:
            raise ValueError("Exact fields for the selected Learning operation required")
        for ref in (self.horizon_ref, self.predecessor_ref, self.source_review_ref):
            if ref is not None and ref.version != "1":
                raise ValueError("Exact Learning result version 1 required")
        if self.reason is not None and not self.reason.strip():
            raise ValueError("Explicit change reason required")
        return self


def parse(value: dict[str, Any]) -> OperationCommand:
    import json

    return OperationCommand.model_validate_json(json.dumps(value))
