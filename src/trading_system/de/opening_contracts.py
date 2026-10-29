"""T14 synthetic 09:30 target-opening observation values. No clock, IO, or Fill authority.

This is a pure value contract. It does not replace Owner CAS byte, permission or
system-availability checks; the D&E Owner still persists and revalidates the
source, and the Execution Owner still decides price ticks from the exact Rule.
The fixed 09:30 moment is an explicit user-selected synthetic scenario, not a
claim about the real official calendar.
"""

from datetime import date, datetime, time
from decimal import Decimal
from typing import Literal, Self
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator

from trading_system.de.contracts import FrozenModel
from trading_system.de.market_contracts import Provenance, aware
from trading_system.de.verified_contracts import ExactRef

OPENING_TIME = time(9, 30)


class OpeningObservation(FrozenModel):
    contract_version: Literal["de.opening-observation@1"]
    identity: str = Field(pattern=r"^SYNTHETIC:[A-Za-z0-9_.:/-]+$", max_length=200)
    fixture: Literal[True]
    instrument_ref: ExactRef
    rule_ref: ExactRef
    calendar_ref: ExactRef
    symbol: Literal["002594.SZ"]
    trade_date: date
    market_at: datetime
    timezone: Literal["Asia/Shanghai"]
    currency: Literal["CNY"]
    price_unit: Literal["CNY_PER_SHARE"]
    price_basis: Literal["UNADJUSTED"]
    status: Literal["TRADED", "SUSPENDED", "NO_DATA"]
    price: Decimal | None = Field(gt=0, allow_inf_nan=False)
    status_reason: str | None
    # processing_use is fixed to LOCAL_MARKET_NORMALIZE by Provenance.
    provenance: Provenance

    _aware = field_validator("market_at")(aware)

    @field_validator("price", mode="before")
    @classmethod
    def exact_decimal(cls, value: object) -> object:
        if isinstance(value, (float, bool)):
            raise ValueError("Supply exact Decimal/string values, never binary floats")
        return value

    @model_validator(mode="after")
    def semantics(self) -> Self:
        local = self.market_at.astimezone(ZoneInfo(self.timezone))
        if local.date() != self.trade_date:
            raise ValueError("Opening market time and trade date mismatch")
        if local.time() != OPENING_TIME:
            raise ValueError("Synthetic target opening must be 09:30:00 Shanghai")
        if self.status == "TRADED":
            if self.price is None or self.status_reason is not None:
                raise ValueError("Traded opening requires a price and no blocking reason")
        else:
            if self.price is not None:
                raise ValueError("Missing/suspended opening must not carry a price")
            if self.status_reason is None or not self.status_reason.strip():
                raise ValueError("Missing/suspended opening requires an explicit reason")
        provenance = self.provenance
        if provenance.usage.basis_kind != "SYNTHETIC_FIXTURE":
            raise ValueError("Synthetic opening evidence only; real usage not adopted")
        if provenance.published_precision != "SECOND" or provenance.published_at is None:
            raise ValueError("Second-precision publication required; unknown time stays unknown")
        published = datetime.fromisoformat(provenance.published_at)
        if published.utcoffset() is None:
            raise ValueError("Published time must be timezone-aware")
        available = provenance.available_at
        if available is None or not provenance.availability_basis_key:
            raise ValueError("Exact availability evidence required; unknown time stays unknown")
        if not self.market_at <= published <= available <= provenance.first_observed_at:
            raise ValueError("Opening/publication/availability/observation order invalid")
        return self
