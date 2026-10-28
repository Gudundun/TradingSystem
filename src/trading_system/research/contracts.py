"""T08 bounded Research contracts. Candidates never carry factual authority."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

DEFINITION = "t08.research-assessment@1"
OPERATION = "research.assess@1"
METHOD = "exact-financial-projection@1"
CURRENCY_METHOD = "exact-financial-currency-projection@2"
PROMPT = "research-candidates@1"


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class EvidenceRef(FrozenModel):
    object_id: str = Field(min_length=1, max_length=200)
    version: str = Field(pattern=r"^[1-9][0-9]*$")


class Candidate(FrozenModel):
    evidence_ref: EvidenceRef
    field: str
    # current / prior / yoy for amounts, value for scalar source statements.
    slot: Literal["current", "prior", "yoy", "value"]
    value: str | bool


class Proposal(FrozenModel):
    schema_version: Literal["research.proposal@1"]
    claims: list[Candidate] = Field(max_length=100)
    # These are questions, never formal assertions or automatically dispatched work.
    missing_facts: list[str] = Field(max_length=20)
    missing_explanations: list[str] = Field(max_length=20)


class AssessmentCommand(FrozenModel):
    model_request_id: str = Field(min_length=1, max_length=200)


class ContextReader(Protocol):
    def research_context(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class PolicyReader(Protocol):
    def research_policy(
        self, transaction: object, evaluation_id: str, *, historical: bool = False
    ) -> dict[str, Any]: ...


class ModelReader(Protocol):
    def research_output(self, transaction: object, request_id: str) -> dict[str, Any]: ...
