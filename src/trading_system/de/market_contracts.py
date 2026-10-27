"""T05 supplier-independent D&E values. No real exchange defaults or IO."""

import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Protocol, Self
from zoneinfo import ZoneInfo

from pydantic import Field, TypeAdapter, field_validator, model_validator

from trading_system.de.contracts import FrozenModel, SourceUsage
from trading_system.de.verified_contracts import ExactRef

DEFINITION = "t05.market-reference@1"
OPERATION = "de.market-reference@1"


def aware(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("Timezone-aware time required")
    return value


class Instrument(FrozenModel):
    kind: Literal["INSTRUMENT"]
    symbol: Literal["002594.SZ"]
    name: str = Field(min_length=1)
    venue: str = Field(min_length=1)
    currency: Literal["CNY"]
    timezone: Literal["Asia/Shanghai"]
    rule_ref: ExactRef


class TradingRuleProfile(FrozenModel):
    kind: Literal["RULE"]
    venue: str = Field(min_length=1)
    price_tick: Decimal = Field(gt=0, allow_inf_nan=False)
    buy_lot_shares: int = Field(gt=0, strict=True)
    settlement: str = Field(min_length=1)
    # Unknown limits stay null. This object supplies facts, not order validation.
    daily_limit_fraction: Decimal | None = Field(ge=0, le=1, allow_inf_nan=False)


class Session(FrozenModel):
    day: date
    status: Literal["OPEN", "CLOSED"]


class TradingCalendar(FrozenModel):
    kind: Literal["CALENDAR"]
    venue: str = Field(min_length=1)
    timezone: Literal["Asia/Shanghai"]
    start: date
    end: date
    sessions: tuple[Session, ...] = Field(min_length=1, max_length=3700)

    @model_validator(mode="after")
    def complete_coverage(self) -> Self:
        days = tuple(s.day for s in self.sessions)
        if not 0 <= (self.end - self.start).days < 3700 or days != tuple(
            self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)
        ):
            raise ValueError("Calendar requires explicit ordered coverage; no weekday inference")
        return self

    def session(self, day: date) -> Session:
        if not self.start <= day <= self.end:
            raise ValueError("Calendar coverage unknown")
        return self.sessions[(day - self.start).days]


class DailyBar(FrozenModel):
    kind: Literal["DAILY_BAR"]
    symbol: Literal["002594.SZ"]
    trade_date: date
    market_at: datetime
    timezone: Literal["Asia/Shanghai"]
    status: Literal["TRADED", "SUSPENDED", "NO_DATA"]
    status_reason: str | None = None
    price_basis: Literal["UNADJUSTED", "ADJUSTED_DERIVED"]
    derived_from: ExactRef | None
    method_version: str | None
    currency: Literal["CNY"]
    price_unit: Literal["CNY_PER_SHARE"]
    volume_unit: Literal["SHARE"]
    amount_unit: Literal["CNY"]
    open: Decimal | None = Field(gt=0, allow_inf_nan=False)
    high: Decimal | None = Field(gt=0, allow_inf_nan=False)
    low: Decimal | None = Field(gt=0, allow_inf_nan=False)
    close: Decimal | None = Field(gt=0, allow_inf_nan=False)
    volume: Decimal | None = Field(ge=0, allow_inf_nan=False)
    amount: Decimal | None = Field(ge=0, allow_inf_nan=False)

    _aware = field_validator("market_at")(aware)

    @field_validator("open", "high", "low", "close", "volume", "amount", mode="before")
    @classmethod
    def exact_decimal(cls, value: object) -> object:
        if isinstance(value, (float, bool)):
            raise ValueError("Supply exact Decimal/string values, never binary floats")
        return value

    @model_validator(mode="after")
    def semantics(self) -> Self:
        if self.market_at.astimezone(ZoneInfo(self.timezone)).date() != self.trade_date:
            raise ValueError("Market time and exchange trade date mismatch")
        numbers = (self.open, self.high, self.low, self.close, self.volume, self.amount)
        if self.status == "TRADED":
            if any(n is None for n in numbers[:-1]):
                raise ValueError("Traded bar requires complete values")
            assert self.open is not None and self.high is not None and self.low is not None
            assert self.close is not None
            if (
                not self.low
                <= min(self.open, self.close)
                <= max(self.open, self.close)
                <= self.high
            ):
                raise ValueError("OHLC ordering invalid")
        elif any(n is not None for n in numbers):
            raise ValueError("Missing/suspended quotes must remain null")
        if self.status == "SUSPENDED" and not self.status_reason:
            raise ValueError("Suspension requires an explicit source reason")
        if self.price_basis == "UNADJUSTED":
            if self.derived_from is not None or self.method_version is not None:
                raise ValueError("Actual prices cannot claim an adjustment method")
        elif self.derived_from is None or not self.method_version:
            raise ValueError("Adjusted analysis requires exact input and method")
        return self


MarketValue = Annotated[
    Instrument | TradingRuleProfile | TradingCalendar | DailyBar, Field(discriminator="kind")
]


class Provenance(FrozenModel):
    provider: str = Field(min_length=1)
    source_version: str = Field(min_length=1)
    source_locator: str = Field(min_length=1)
    raw_key: str
    # Preserve unknown/DATE/SECOND source precision without inventing a midnight.
    published_at: str | None
    published_precision: Literal["UNKNOWN", "DATE", "SECOND"]
    published_date_timezone: Literal["Asia/Shanghai"] | None = None
    published_date_timezone_basis_key: str | None = None
    available_at: datetime | None
    availability_basis_key: str | None
    first_observed_at: datetime
    usage: SourceUsage
    processing_use: Literal["LOCAL_MARKET_NORMALIZE"]
    usage_basis_key: str

    _aware = field_validator("first_observed_at")(aware)

    @model_validator(mode="after")
    def times(self) -> Self:
        if (self.published_date_timezone is None) != (
            self.published_date_timezone_basis_key is None
        ):
            raise ValueError("Publication date timezone requires explicit evidence")
        if self.published_precision != "DATE" and self.published_date_timezone is not None:
            raise ValueError("Date timezone applies only to date-precision publication")
        if self.available_at is not None:
            aware(self.available_at)
        if (self.available_at is None) != (self.availability_basis_key is None):
            raise ValueError("Availability needs evidence or remains unknown")
        if self.published_precision == "UNKNOWN":
            if self.published_at is not None:
                raise ValueError("Unknown publication is null")
        elif self.published_precision == "DATE":
            if self.published_at is None or date.fromisoformat(self.published_at).isoformat() != (
                self.published_at
            ):
                raise ValueError("Preserve date-only precision")
        else:
            if self.published_at is None or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})",
                self.published_at,
            ):
                raise ValueError("Missing publication")
            aware(datetime.fromisoformat(self.published_at))
        return self


class MarketRecord(FrozenModel):
    contract_version: Literal["de.market-record@1"]
    identity: str = Field(pattern=r"^SYNTHETIC:[A-Za-z0-9_.:/-]+$", max_length=200)
    fixture: Literal[True]
    valid_from: date
    valid_to: date | None
    provenance: Provenance
    data: MarketValue

    @model_validator(mode="after")
    def scope(self) -> Self:
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("Invalid validity range")
        if self.provenance.usage.basis_kind != "SYNTHETIC_FIXTURE":
            raise ValueError("Real adapter/usage selection pending; cannot promote fixture")
        return self


class TradingCalendarPort(Protocol):
    def session(self, day: date) -> Session: ...


class DailyMarketDataPort(Protocol):
    def daily(self, symbol: str, day: date) -> MarketRecord: ...


class Ingest(FrozenModel):
    action: Literal["ingest"]
    record_key: str
    expected_previous: ExactRef | None


class FreezeMarket(FrozenModel):
    action: Literal["freeze"]
    instrument_ref: ExactRef
    rule_ref: ExactRef
    calendar_ref: ExactRef
    bar_ref: ExactRef
    trade_date: date
    requested_as_of: datetime
    cutoff_at: datetime
    pit_mode: Literal["SYSTEM_AVAILABLE", "MARKET_AVAILABLE"]
    purpose: Literal["TRADING_ACCOUNTING", "ANALYSIS"]

    _aware = field_validator("requested_as_of", "cutoff_at")(aware)

    @model_validator(mode="after")
    def boundary(self) -> Self:
        if self.cutoff_at > self.requested_as_of:
            raise ValueError("Cutoff cannot exceed as-of")
        return self


Command = Annotated[Ingest | FreezeMarket, Field(discriminator="action")]
COMMAND = TypeAdapter(Command)


def parse_command(value: object) -> Ingest | FreezeMarket:
    return COMMAND.validate_python(value)
