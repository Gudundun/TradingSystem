"""T10 decision-to-PC&R handoff contract; no PortfolioPlan, authority or execution."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from trading_system.thesis.contracts import VersionRef


class PortfolioCandidateHandoff(BaseModel):
    """Frozen candidate semantics only; PC&R owns every plan and economic target."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    contract_version: Literal["decision.candidate@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    instrument: str
    direction: Literal["BUY", "SELL", "HOLD"]
    thesis_ref: VersionRef
    valuation_refs: list[VersionRef]
    conviction: Literal["LOW", "MEDIUM", "HIGH"]
    confidence: Literal["LOW", "MEDIUM", "HIGH"]
    expires_at: datetime
    key_unknowns: list[str]
    invalidation_conditions: list[str] = Field(min_length=1)
    rationale: str
    portfolio_context_ref: VersionRef
    policy_context_ref: VersionRef

    @field_validator("instrument", "rationale")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Explicit nonblank text required")
        return value

    @field_validator("key_unknowns", "invalidation_conditions")
    @classmethod
    def nonblank_members(cls, value: list[str]) -> list[str]:
        if any(not member.strip() for member in value):
            raise ValueError("Explicit nonblank list members required")
        return value

    @field_validator("valuation_refs")
    @classmethod
    def unique_refs(cls, value: list[VersionRef]) -> list[VersionRef]:
        keys = [(ref.object_id, ref.version) for ref in value]
        if len(keys) != len(set(keys)):
            raise ValueError("Duplicate valuation references are not allowed")
        return value

    @field_validator("expires_at")
    @classmethod
    def aware_expiry(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timezone-aware expires_at required")
        return value
