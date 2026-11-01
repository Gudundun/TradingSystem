"""Separate HUMAN waiting lifecycle; legacy ApprovalCommand is unchanged."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.thesis.contracts import VersionRef


class WaitCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    contract_version: Literal["approval.human-wait@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    wait_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    path: Literal["HUMAN"]
    approval_contract_version: Literal["approval.decide@1", "approval.decide@2"]
    plan_ref: VersionRef
    action_ref: VersionRef
    state_ref: PortfolioStateRef
    policy_snapshot_ref: VersionRef
    display_ref: VersionRef


class WaitDisposition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    wait_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    disposition: Literal["APPROVE", "REJECT", "DEFER", "REQUEST_REEVALUATION"]


class WaitCancel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    wait_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    cancellation_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    reason: str = Field(min_length=1, max_length=1000)
