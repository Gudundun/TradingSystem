"""Explicit opt-in TEST target-opening authorization; legacy @1 remains unchanged."""

from typing import Literal

from trading_system.governance.approval_policy import ApprovalParameters, AutoBinding
from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.thesis.contracts import VersionRef

TARGET_METHOD = "approval.synthetic-target-opening@2"


class TargetApprovalParameters(ApprovalParameters):
    authorization_model: Literal["approval.target-opening-authorization@2"]
    calendar_ref: VersionRef
    timezone: Literal["Asia/Shanghai"]
    opening_time: Literal["09:30:00"]
    exclusive_cutoff_time: Literal["09:35:00"]


REPLANNING_METHOD = "approval.synthetic-replanning-opening@3"


class ReplanningAutoBinding(AutoBinding):
    state_ref: PortfolioStateRef  # type: ignore[assignment]


class ReplanningApprovalParameters(TargetApprovalParameters):
    authorization_model: Literal["approval.replanning-opening-authorization@3"]  # type: ignore[assignment]
    auto_allowlist: tuple[ReplanningAutoBinding, ...]
