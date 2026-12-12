"""Portfolio-owned, closed Genesis contracts. State version zero is an integer."""

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from trading_system.portfolio.planning_contracts import PlanningReader as PlanningReader
from trading_system.portfolio.planning_contracts import (
    PlanningSnapshotReader as PlanningSnapshotReader,
)

OPERATION = "portfolio.genesis"
DEFINITION = "portfolio.genesis@1"
CONTRACT = "portfolio.genesis@1"
REDUCER = "portfolio.genesis.reducer@1"


class MonitoringStateReader(Protocol):
    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
    def fence(self, transaction: object, ref: dict[str, Any]) -> None: ...
    def assert_planning_current(self, transaction: object, ref: dict[str, Any]) -> None: ...


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class GenesisCommand(StrictRecord):
    contract_version: Literal["portfolio.genesis@1"]
    portfolio_run_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    environment: Literal["DEV", "TEST"]
    portfolio_mode: Literal["SHADOW"]


class StateRef(StrictRecord):
    object_id: str = Field(min_length=1)
    version: Literal[0]

    @field_validator("version", mode="before")
    @classmethod
    def exact_zero(cls, value: object) -> object:
        if type(value) is not int or value != 0:
            raise ValueError("State V0 requires integer zero")
        return value


class GenesisFact(StrictRecord):
    contract_version: Literal["portfolio.genesis@1"]
    ledger_event_id: str
    portfolio_run_id: str
    environment: Literal["DEV", "TEST"]
    portfolio_mode: Literal["SHADOW"]
    owner: Literal["PORTFOLIO"]
    source: Literal["OWNER_GENESIS"]
    event_type: Literal["OPENING_CASH"]
    sequence: Literal[0]
    currency: Literal["CNY"]
    cash_delta: Literal["1000000.00"]
    workflow_run_id: str
    request_id: str
    attempt_id: str
    recorded_at: datetime

    @field_validator("recorded_at")
    @classmethod
    def aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Ledger time must be timezone aware")
        return value


class PortfolioStateV0(StrictRecord):
    contract_version: Literal["portfolio.state@1"]
    state_ref: StateRef
    portfolio_run_id: str
    environment: Literal["DEV", "TEST"]
    portfolio_mode: Literal["SHADOW"]
    owner: Literal["PORTFOLIO"]
    source: Literal["LEDGER_PROJECTION"]
    reducer_version: Literal["portfolio.genesis.reducer@1"]
    ledger_event_ids: tuple[str, ...]
    currency: Literal["CNY"]
    confirmed_cash: Literal["1000000.00"]
    positions: tuple[()]
    as_of: datetime


class PortfolioStateRef(StrictRecord):
    """Opt-in exact accounting reference; original StateRef remains integer zero."""

    object_id: str = Field(min_length=1, max_length=200)
    version: int = Field(ge=0)
