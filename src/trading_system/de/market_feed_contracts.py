"""Free A-share market feed contracts owned by D&E.

Preserves all existing T05 SYNTHETIC contracts untouched while providing
multi-symbol A-share equity/ETF/index contracts, explicit units, exact Decimal
precision, source provenance, reconciliation conflict isolation, and a 5-minute
intraday extension seam.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal, Protocol, Self
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator

from trading_system.de.contracts import FrozenModel
from trading_system.de.market_contracts import DailyBar, Session, TradingCalendar, aware

MARKET_FEED_CONTRACT_VERSION: Literal["de.market-feed@1"] = "de.market-feed@1"
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

ExchangeCode = Literal["SH", "SZ", "BJ"]
InstrumentType = Literal["STOCK", "ETF", "INDEX"]
PriceBasis = Literal["UNADJUSTED", "ADJUSTED_DERIVED"]
BarStatus = Literal["TRADED", "SUSPENDED", "NO_DATA"]
ProviderId = Literal[
    "tdx_local",
    "baostock",
    "akshare_sina",
    "tencent_quote",
    "tencent_kline",
    "szse_calendar",
    "quantsonar_candidate",
]
QualityFlag = Literal[
    "VERIFIED",
    "SINGLE_SOURCE",
    "SUSPENDED",
    "NO_DATA",
    "CONFLICT_ISOLATED",
    "DEGRADED_AMOUNT_PRECISION",
    "STALE",
]
ConflictSeverity = Literal["WARNING", "CONFLICT"]

_CANONICAL_RE = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$")
_PREFIXED_RE = re.compile(r"^(SH|SZ|BJ)\.?(\d{6})$")
_PLAIN_RE = re.compile(r"^(\d{6})$")


class SymbolInfo(FrozenModel):
    """Canonicalized A-share security identifier with exchange and unit rules."""

    canonical: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    code: str = Field(pattern=r"^\d{6}$")
    exchange: ExchangeCode
    instrument_type: InstrumentType
    tdx_price_divisor: Literal[100, 1000]

    @property
    def baostock_code(self) -> str:
        return f"{self.exchange.lower()}.{self.code}"

    @property
    def prefixed_code(self) -> str:
        return f"{self.exchange.lower()}{self.code}"

    @property
    def venue(self) -> str:
        return {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}[self.exchange]


def classify_instrument(
    code: str, exchange: ExchangeCode
) -> tuple[InstrumentType, Literal[100, 1000]]:
    """Classify A-share security type and Tongdaxin .day integer price divisor.

    Verified empirically on D:\\new_tdx\\vipdoc:
    - Equities (60/68 on SH; 00/30 on SZ; 43/83/87/92 on BJ) and indices use /100.
    - Exchange-traded funds (51/56/58 on SH; 15/16 on SZ) store 3-decimal prices as /1000.
    """
    if exchange == "SH":
        if code.startswith(("51", "56", "58")):
            return "ETF", 1000
        if code.startswith("000"):
            return "INDEX", 100
        return "STOCK", 100
    if exchange == "SZ":
        if code.startswith(("15", "16")):
            return "ETF", 1000
        if code.startswith("399"):
            return "INDEX", 100
        return "STOCK", 100
    if code.startswith("899"):
        return "INDEX", 100
    return "STOCK", 100


def parse_symbol(raw: str, *, instrument_type: InstrumentType | None = None) -> SymbolInfo:
    """Parse canonical ('002594.SZ'), prefixed ('sz002594', 'sz.002594'), or 6-digit codes."""
    cleaned = raw.strip().upper()
    code: str
    exchange: ExchangeCode
    if match := _CANONICAL_RE.fullmatch(cleaned):
        code = match.group(1)
        exchange = match.group(2)  # type: ignore[assignment]
    elif match := _PREFIXED_RE.fullmatch(cleaned):
        exchange = match.group(1)  # type: ignore[assignment]
        code = match.group(2)
    elif match := _PLAIN_RE.fullmatch(cleaned):
        code = match.group(1)
        if code.startswith(("4", "8", "92")):
            exchange = "BJ"
        elif code.startswith(("6", "5", "9")):
            exchange = "SH"
        elif code.startswith(("0", "1", "2", "3")):
            exchange = "SZ"
        else:
            raise ValueError(f"Cannot infer A-share exchange for code {raw!r}")
    else:
        raise ValueError(f"Invalid A-share symbol format: {raw!r}")

    inferred_type, divisor = classify_instrument(code, exchange)
    resolved_type = instrument_type if instrument_type is not None else inferred_type
    resolved_divisor: Literal[100, 1000] = 1000 if resolved_type == "ETF" else 100
    if instrument_type is None:
        resolved_divisor = divisor
    return SymbolInfo(
        canonical=f"{code}.{exchange}",
        code=code,
        exchange=exchange,
        instrument_type=resolved_type,
        tdx_price_divisor=resolved_divisor,
    )


def _exact_decimal(value: object) -> object:
    if isinstance(value, (float, bool)):
        raise ValueError("Supply exact Decimal/string/int values, never binary floats")
    return value


class FeedDailyBar(FrozenModel):
    """Normalized A-share daily bar with explicit units, provenance, and quality mark."""

    contract_version: Literal["de.market-feed.daily-bar@1"] = "de.market-feed.daily-bar@1"
    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    exchange: ExchangeCode
    instrument_type: InstrumentType
    trade_date: date
    market_at: datetime
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    status: BarStatus
    status_reason: str | None = None
    is_st: bool | None = None
    price_basis: PriceBasis = "UNADJUSTED"
    currency: Literal["CNY"] = "CNY"
    price_unit: Literal["CNY_PER_SHARE"] = "CNY_PER_SHARE"
    volume_unit: Literal["SHARE"] = "SHARE"
    amount_unit: Literal["CNY"] = "CNY"
    open: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    high: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    low: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    close: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    pre_close: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    volume: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    amount: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    turnover_pct: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    provider: ProviderId
    source_locator: str = Field(min_length=1, max_length=500)
    fetched_at: datetime
    raw_cas_key: str | None = Field(default=None, pattern=r"^sha256/[0-9a-f]{2}/[0-9a-f]{64}$")
    quality_flag: QualityFlag = "SINGLE_SOURCE"
    quality_note: str | None = None

    _aware_market = field_validator("market_at")(aware)
    _aware_fetched = field_validator("fetched_at")(aware)

    @field_validator(
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "volume",
        "amount",
        "turnover_pct",
        mode="before",
    )
    @classmethod
    def check_decimal(cls, value: object) -> object:
        return _exact_decimal(value)

    @model_validator(mode="after")
    def validate_semantics(self) -> Self:
        info = parse_symbol(self.symbol, instrument_type=self.instrument_type)
        if info.exchange != self.exchange:
            raise ValueError("Symbol suffix and exchange mismatch")
        if self.market_at.astimezone(SHANGHAI_TZ).date() != self.trade_date:
            raise ValueError("market_at and trade_date mismatch in Asia/Shanghai")
        ohlcv = (self.open, self.high, self.low, self.close, self.volume)
        if self.status == "TRADED":
            if any(v is None for v in ohlcv):
                raise ValueError("TRADED bar requires complete OHLCV")
            assert (
                self.open is not None
                and self.high is not None
                and self.low is not None
                and self.close is not None
            )
            if not (
                self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high
            ):
                raise ValueError("OHLC ordering invalid")
        else:
            if any(v is not None for v in (*ohlcv, self.amount)):
                raise ValueError("SUSPENDED/NO_DATA bars must keep OHLCV and amount null")
            if self.status == "SUSPENDED" and not self.status_reason:
                raise ValueError("SUSPENDED bar requires status_reason")
        return self

    def to_t05_daily_bar_if_supported(self) -> DailyBar:
        """Convert to T05 DailyBar when symbol matches T05's pinned 002594.SZ contract."""
        if self.symbol != "002594.SZ":
            raise ValueError(
                f"T05 DailyBar is currently pinned to 002594.SZ; cannot project {self.symbol}"
            )
        if self.price_basis != "UNADJUSTED":
            raise ValueError("T05 projection requires UNADJUSTED raw bar")
        if self.quality_flag == "CONFLICT_ISOLATED":
            raise ValueError("Cannot project a CONFLICT_ISOLATED bar to T05 DailyBar")
        return DailyBar(
            kind="DAILY_BAR",
            symbol="002594.SZ",
            trade_date=self.trade_date,
            market_at=self.market_at,
            timezone="Asia/Shanghai",
            status=self.status,
            status_reason=self.status_reason,
            price_basis="UNADJUSTED",
            derived_from=None,
            method_version=None,
            currency="CNY",
            price_unit="CNY_PER_SHARE",
            volume_unit="SHARE",
            amount_unit="CNY",
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            amount=self.amount,
        )


class FeedAdjustFactor(FrozenModel):
    """Append-only corporate action / adjustment factor record."""

    contract_version: Literal["de.market-feed.adjust-factor@1"] = "de.market-feed.adjust-factor@1"
    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    ex_dividend_date: date
    fore_adjust_factor: Decimal = Field(gt=0, allow_inf_nan=False)
    back_adjust_factor: Decimal = Field(gt=0, allow_inf_nan=False)
    adjust_factor: Decimal = Field(gt=0, allow_inf_nan=False)
    provider: ProviderId
    source_locator: str = Field(min_length=1, max_length=500)
    fetched_at: datetime
    raw_cas_key: str | None = Field(default=None, pattern=r"^sha256/[0-9a-f]{2}/[0-9a-f]{64}$")

    _aware_fetched = field_validator("fetched_at")(aware)

    @field_validator("fore_adjust_factor", "back_adjust_factor", "adjust_factor", mode="before")
    @classmethod
    def check_decimal(cls, value: object) -> object:
        return _exact_decimal(value)


class FeedQuoteSnapshot(FrozenModel):
    """Near-realtime intraday snapshot (e.g., Tencent qt.gtimg.cn)."""

    contract_version: Literal["de.market-feed.quote-snapshot@1"] = "de.market-feed.quote-snapshot@1"
    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    name: str = Field(min_length=1)
    last_price: Decimal = Field(ge=0, allow_inf_nan=False)
    pre_close: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    open: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    high: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    low: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    volume: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    amount: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    bid1_price: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    ask1_price: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    currency: Literal["CNY"] = "CNY"
    volume_unit: Literal["SHARE"] = "SHARE"
    amount_unit: Literal["CNY"] = "CNY"
    quote_at: datetime
    fetched_at: datetime
    provider: ProviderId
    source_locator: str = Field(min_length=1, max_length=500)
    raw_cas_key: str | None = Field(default=None, pattern=r"^sha256/[0-9a-f]{2}/[0-9a-f]{64}$")

    _aware_quote = field_validator("quote_at")(aware)
    _aware_fetched = field_validator("fetched_at")(aware)

    @field_validator(
        "last_price",
        "pre_close",
        "open",
        "high",
        "low",
        "volume",
        "amount",
        "bid1_price",
        "ask1_price",
        mode="before",
    )
    @classmethod
    def check_decimal(cls, value: object) -> object:
        return _exact_decimal(value)


class FeedCalendarDay(FrozenModel):
    """Explicit exchange calendar status for one date (no weekday inference)."""

    day: date
    status: Literal["OPEN", "CLOSED"]
    provider: ProviderId
    source_locator: str = Field(min_length=1, max_length=500)
    fetched_at: datetime
    raw_cas_key: str | None = Field(default=None, pattern=r"^sha256/[0-9a-f]{2}/[0-9a-f]{64}$")

    _aware_fetched = field_validator("fetched_at")(aware)


class FeedTradingCalendar(FrozenModel):
    """Contiguous explicit A-share trading calendar convertible to T05 TradingCalendar."""

    venue: Literal["SSE", "SZSE", "CN_A"] = "CN_A"
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    start: date
    end: date
    days: tuple[FeedCalendarDay, ...] = Field(min_length=1, max_length=3700)

    @model_validator(mode="after")
    def complete_coverage(self) -> Self:
        span = (self.end - self.start).days
        expected = tuple(self.start + timedelta(days=i) for i in range(span + 1))
        actual = tuple(item.day for item in self.days)
        if not 0 <= span < 3700 or actual != expected:
            raise ValueError("Calendar requires contiguous ordered day-by-day coverage")
        return self

    def open_days(self, start: date | None = None, end: date | None = None) -> tuple[date, ...]:
        lo = self.start if start is None else max(self.start, start)
        hi = self.end if end is None else min(self.end, end)
        return tuple(d.day for d in self.days if lo <= d.day <= hi and d.status == "OPEN")

    def to_t05_calendar(self, venue: str = "SZSE") -> TradingCalendar:
        return TradingCalendar(
            kind="CALENDAR",
            venue=venue,
            timezone="Asia/Shanghai",
            start=self.start,
            end=self.end,
            sessions=tuple(Session(day=d.day, status=d.status) for d in self.days),
        )


class FeedIntradayBar(FrozenModel):
    """Reserved 5-minute K-line extension contract (Phase 1 extension seam)."""

    contract_version: Literal["de.market-feed.intraday-bar@1"] = "de.market-feed.intraday-bar@1"
    bar_minutes: Literal[5] = 5
    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    exchange: ExchangeCode
    instrument_type: InstrumentType
    trade_date: date
    bar_end_at: datetime
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    price_basis: PriceBasis = "UNADJUSTED"
    currency: Literal["CNY"] = "CNY"
    price_unit: Literal["CNY_PER_SHARE"] = "CNY_PER_SHARE"
    volume_unit: Literal["SHARE"] = "SHARE"
    amount_unit: Literal["CNY"] = "CNY"
    open: Decimal = Field(gt=0, allow_inf_nan=False)
    high: Decimal = Field(gt=0, allow_inf_nan=False)
    low: Decimal = Field(gt=0, allow_inf_nan=False)
    close: Decimal = Field(gt=0, allow_inf_nan=False)
    volume: Decimal = Field(ge=0, allow_inf_nan=False)
    amount: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    provider: ProviderId
    source_locator: str = Field(min_length=1, max_length=500)
    fetched_at: datetime
    raw_cas_key: str | None = Field(default=None, pattern=r"^sha256/[0-9a-f]{2}/[0-9a-f]{64}$")

    _aware_end = field_validator("bar_end_at")(aware)
    _aware_fetched = field_validator("fetched_at")(aware)

    @field_validator("open", "high", "low", "close", "volume", "amount", mode="before")
    @classmethod
    def check_decimal(cls, value: object) -> object:
        return _exact_decimal(value)

    @model_validator(mode="after")
    def validate_ohlc(self) -> Self:
        if self.bar_end_at.astimezone(SHANGHAI_TZ).date() != self.trade_date:
            raise ValueError("bar_end_at and trade_date mismatch")
        if not (self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high):
            raise ValueError("Intraday OHLC ordering invalid")
        return self


class ReconciliationConflict(FrozenModel):
    """Isolated cross-source conflict or malformed-bar quarantine record."""

    contract_version: Literal["de.market-feed.conflict@1"] = "de.market-feed.conflict@1"
    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    trade_date: date
    field_name: str = Field(min_length=1, max_length=64)
    primary_provider: ProviderId
    primary_value: str | None
    secondary_provider: ProviderId | None = None
    secondary_value: str | None = None
    tolerance: str = Field(min_length=1, max_length=64)
    severity: ConflictSeverity
    reason: str = Field(min_length=1, max_length=400)
    detected_at: datetime
    raw_cas_keys: tuple[str, ...] = ()

    _aware_detected = field_validator("detected_at")(aware)


class ReconciliationOutcome(FrozenModel):
    """Deterministic result of validating and cross-checking bars for one symbol."""

    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    accepted_bars: tuple[FeedDailyBar, ...]
    isolated_bars: tuple[FeedDailyBar, ...]
    conflicts: tuple[ReconciliationConflict, ...]
    compared_days: int = Field(ge=0)
    verified_days: int = Field(ge=0)


class SyncWatermark(FrozenModel):
    """Per-symbol sync progress and missing-day diagnostic."""

    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    latest_trade_date: date | None
    expected_latest_trade_date: date | None
    missing_open_days: tuple[date, ...] = ()
    last_provider: ProviderId | None = None
    last_synced_at: datetime | None = None

    _aware_synced = field_validator("last_synced_at")(lambda v: None if v is None else aware(v))


class SyncRunReport(FrozenModel):
    """Structured receipt for bootstrap, incremental sync, or multi-day catch-up."""

    run_id: str = Field(min_length=1)
    mode: Literal["BOOTSTRAP", "INCREMENTAL", "CATCH_UP"]
    started_at: datetime
    completed_at: datetime
    symbols_requested: tuple[str, ...]
    symbols_succeeded: tuple[str, ...]
    symbols_failed: dict[str, str]
    missing_days_detected: dict[str, tuple[date, ...]]
    bars_inserted: int = Field(ge=0)
    bars_deduplicated: int = Field(ge=0)
    bars_revised: int = Field(ge=0)
    conflicts_recorded: int = Field(ge=0)
    factors_inserted: int = Field(ge=0)
    fallback_events: tuple[str, ...] = ()
    resumed_from_checkpoint: bool = False

    _aware_start = field_validator("started_at")(aware)
    _aware_end = field_validator("completed_at")(aware)


class AdapterFetchError(RuntimeError):
    """Typed recoverable/non-recoverable adapter failure with category."""

    def __init__(
        self,
        provider: ProviderId,
        category: Literal[
            "NETWORK",
            "TIMEOUT",
            "RATE_LIMIT",
            "EMPTY_DATA",
            "PARSE_ERROR",
            "PROTOCOL_ERROR",
            "NOT_FOUND",
        ],
        message: str,
    ) -> None:
        super().__init__(f"[{provider}:{category}] {message}")
        self.provider = provider
        self.category = category


class DailyBarAdapter(Protocol):
    provider: ProviderId

    def fetch_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedDailyBar, ...], bytes]: ...


class AdjustFactorAdapter(Protocol):
    provider: ProviderId

    def fetch_adjust_factors(
        self, symbol: str, start_date: date, end_date: date
    ) -> tuple[tuple[FeedAdjustFactor, ...], bytes]: ...


class QuoteSnapshotAdapter(Protocol):
    provider: ProviderId

    def fetch_snapshots(
        self, symbols: Sequence[str]
    ) -> tuple[tuple[FeedQuoteSnapshot, ...], bytes]: ...


class TradingCalendarAdapter(Protocol):
    provider: ProviderId

    def fetch_calendar(
        self, start_date: date, end_date: date
    ) -> tuple[FeedTradingCalendar, bytes]: ...


class IntradayBarAdapter(Protocol):
    """Reserved 5-minute K-line adapter protocol."""

    provider: ProviderId

    def fetch_5m_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedIntradayBar, ...], bytes]: ...


class MarketFeedQueryPort(Protocol):
    """Unified read-only market query port for Research and downstream consumers."""

    def query_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        as_of_fetched_at: datetime | None = None,
        include_isolated: bool = False,
    ) -> tuple[FeedDailyBar, ...]: ...

    def query_adjust_factors(
        self,
        symbol: str,
        start_date: date | None = None,
        end_date: date | None = None,
        *,
        as_of_fetched_at: datetime | None = None,
    ) -> tuple[FeedAdjustFactor, ...]: ...

    def query_calendar(self, start_date: date, end_date: date) -> FeedTradingCalendar: ...

    def query_missing_open_days(
        self, symbol: str, start_date: date, end_date: date
    ) -> tuple[date, ...]: ...

    def query_latest_snapshot(self, symbol: str) -> FeedQuoteSnapshot | None: ...

    def query_conflicts(
        self,
        symbol: str | None = None,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        severity: ConflictSeverity | None = None,
        limit: int | None = 100,
    ) -> tuple[ReconciliationConflict, ...]: ...
