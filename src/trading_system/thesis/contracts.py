"""T09 read-only input diagnostics; no Thesis or Valuation authority contract."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


class AssessmentRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    object_id: str = Field(min_length=1, max_length=200)
    version: Literal["1"]


class AssessmentReader(Protocol):
    def thesis_assessment(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
