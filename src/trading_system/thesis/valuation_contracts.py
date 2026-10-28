"""The specifically adopted T09 SYNTHETIC demonstration; no method registry."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_system.thesis.contracts import AssessmentRef, VersionRef

METHOD_REF = {"object_id": "synthetic-net-profit-product", "version": "1"}
PARAMETER_REF = {"object_id": "synthetic-dimensionless-multiple-10", "version": "1"}
SCENARIO_REF = {"object_id": "TEST_BASE", "version": "1"}
EXEC_DEFINITION = "t09.valuation-execute@1"
EXEC_OPERATION = "valuation.execute@1"
BRANCH_DEFINITION = "t09.valuation-finalize@1"
BRANCH_OPERATION = "valuation.finalize@1"


class BNEAssertion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    assertion_ref: AssessmentRef
    kind: Literal["SYNTHETIC_OPERATOR_ASSERTION"]
    statement: Literal["本测试案例在指定Method/Scenario下业务上不可估值"]
    actor: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)
    assessment_ref: AssessmentRef
    evidence_refs: list[VersionRef] = Field(min_length=1, max_length=100)
    method_ref: VersionRef
    scenario_ref: VersionRef

    @model_validator(mode="after")
    def exact_scope(self) -> Self:
        if (
            not self.actor.strip()
            or not self.reason.strip()
            or self.method_ref.model_dump() != METHOD_REF
            or self.scenario_ref.model_dump() != SCENARIO_REF
        ):
            raise ValueError("Explicit TEST actor/reason and adopted method/scenario required")
        return self


class ValuationCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    provenance: Literal["SYNTHETIC_TEST"]
    thesis_ref: AssessmentRef
    requirement_ref: AssessmentRef
    profit_ref: VersionRef
    bne_assertion: BNEAssertion | None


class FinalizeCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    execution_ref: AssessmentRef
