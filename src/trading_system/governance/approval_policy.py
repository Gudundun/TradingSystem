"""Adopted T13 synthetic permissions. No real mandate or numeric AUTO thresholds."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_system.portfolio.contracts import StateRef
from trading_system.thesis.contracts import VersionRef

FAMILY = "ApprovalPolicy"
METHOD = "approval.synthetic-exact@1"


class AutoBinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    plan_ref: VersionRef
    action_ref: VersionRef
    state_ref: StateRef


class ApprovalParameters(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    provenance: Literal["SYNTHETIC_TEST"]
    declaration: Literal["ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY"]
    local_principal: str = Field(pattern=r"^(windows-sid:S-1-\d+(-\d+)+|posix-uid:\d+)$")
    auto_allowlist: tuple[AutoBinding, ...]

    @model_validator(mode="after")
    def unique(self) -> ApprovalParameters:
        values = [item.model_dump_json() for item in self.auto_allowlist]
        if len(set(values)) != len(values):
            raise ValueError("Duplicate exact AUTO binding")
        return self
