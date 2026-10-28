"""T09 read-only input diagnostics; no Thesis or Valuation authority contract."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFINITION = "t09.thesis-record@1"
OPERATION = "thesis.record@1"


class VersionRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    object_id: str = Field(min_length=1, max_length=200)
    version: str = Field(pattern=r"^[1-9][0-9]*$")


class AssessmentRef(VersionRef):
    version: Literal["1"]


class AssessmentReader(Protocol):
    def thesis_assessment(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class ThesisCommand(BaseModel):
    """Explicit synthetic declarations, not automated investment conclusions."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    provenance: Literal["SYNTHETIC_TEST"]
    thesis_id: str = Field(min_length=1, max_length=200)
    assessment_ref: AssessmentRef
    actor: str = Field(min_length=1, max_length=200)
    hypothesis: str = Field(min_length=1, max_length=2000)
    requirement: Literal["REQUIRED", "NOT_REQUIRED", "UNKNOWN_REQUIREMENT"]
    requirement_reason: str = Field(min_length=1, max_length=2000)
    basis_refs: list[VersionRef] = Field(min_length=1, max_length=100)

    @field_validator("thesis_id", "actor", "hypothesis", "requirement_reason")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Explicit nonblank declaration required")
        return value


class PolicyReader(Protocol):
    def research_policy(
        self, transaction: object, evaluation_id: str, *, historical: bool = False
    ) -> dict[str, Any]: ...
