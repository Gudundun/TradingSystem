"""Synthetic company-action facts and the coverage proofs that bound their use."""

from datetime import date, datetime
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from trading_system.de.contracts import FrozenModel
from trading_system.de.market_contracts import aware
from trading_system.de.verified_contracts import ExactRef

SyntheticID = Annotated[str, Field(pattern=r"^SYNTHETIC:[A-Za-z0-9_.:/-]+$", max_length=200)]


class SyntheticSource(FrozenModel):
    provider: Literal["SYNTHETIC"]
    source_version: str = Field(min_length=1, max_length=100)
    locator: SyntheticID
    raw_key: str = Field(pattern=r"^sha256/[0-9a-f]{2}/[0-9a-f]{64}$")
    available_at: datetime

    _aware = field_validator("available_at")(aware)


class CorporateActionFact(FrozenModel):
    contract_version: Literal["de.corporate-action@1"]
    ref: ExactRef
    previous: ExactRef | None
    instrument_ref: ExactRef
    calendar_ref: ExactRef
    action: Literal["CASH_DIVIDEND", "BONUS_SHARES", "STOCK_SPLIT"]
    effective_session: date
    source: SyntheticSource


class CoverageReceipt(FrozenModel):
    contract_version: Literal["de.corporate-action-coverage@1"]
    ref: ExactRef
    previous: ExactRef | None
    instrument_ref: ExactRef
    calendar_ref: ExactRef
    first_session: date
    last_session: date
    event_refs: tuple[ExactRef, ...]
    source: SyntheticSource

    @model_validator(mode="after")
    def scope(self) -> Self:
        if self.last_session < self.first_session:
            raise ValueError("Invalid coverage interval")
        if len(self.event_refs) != len({r.object_id for r in self.event_refs}):
            raise ValueError("Duplicate event identity in coverage receipt")
        return self


CorporateActionRecord = Annotated[
    CorporateActionFact | CoverageReceipt, Field(discriminator="contract_version")
]
