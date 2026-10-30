"""Explicit TEST accounting commands; legacy Genesis contracts remain closed."""

from typing import Literal

from pydantic import Field

from trading_system.portfolio.contracts import StrictRecord
from trading_system.thesis.contracts import AssessmentRef

DEFINITION = "portfolio.accounting@1"
OPERATION = "portfolio.accounting"
ACCOUNTING_POLICY = "portfolio.synthetic-moving-average@1"
SETTLEMENT_POLICY = "portfolio.synthetic-t-plus-one@1"


class PortfolioStateRef(StrictRecord):
    object_id: str = Field(min_length=1, max_length=200)
    version: int = Field(ge=0)


class AccountingCommand(StrictRecord):
    contract_version: Literal["portfolio.accounting@1"]
    applicability: Literal["SYNTHETIC_TEST_ONLY"]
    command_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    kind: Literal["OPEN", "BOOK_FILL", "CORRECT"]
    portfolio_run_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    approval_path: Literal["HUMAN", "AUTO"]
    accounting_policy: Literal["portfolio.synthetic-moving-average@1"]
    settlement_policy: Literal["portfolio.synthetic-t-plus-one@1"]
    expected_version: int = Field(ge=-1)
    fill_ref: AssessmentRef | None
    target_event_id: str | None = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=1000)
