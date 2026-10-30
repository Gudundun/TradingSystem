"""Exact opt-in target-opening Fill request; no caller timestamps or price overrides."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from trading_system.execution.contracts import (
    ExpectedAuthorization,
    ReplanningExpectedAuthorization,
)
from trading_system.thesis.contracts import VersionRef

DEFINITION = "execution.target-opening-fill@1"
OPERATION = "execution.target-opening-fill"


class FillCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    contract_version: Literal["execution.target-opening-fill@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    execution_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    decision_ref: VersionRef
    authorization_ref: VersionRef
    expected: ExpectedAuthorization
    execution_policy_ref: VersionRef
    opening_ref: VersionRef


class OpeningReader(Protocol):
    def read_opening(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class ReplanningFillCommand(FillCommand):
    contract_version: Literal["execution.target-opening-fill@2"]  # type: ignore[assignment]
    expected: ReplanningExpectedAuthorization
