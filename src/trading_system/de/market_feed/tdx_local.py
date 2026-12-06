"""Read-only Tongdaxin (TDX) local history adapter.

The adapter never writes, repairs, or creates files inside the TDX installation
directory. Daily prices are stored as integers scaled by ``tdx_price_divisor``
(100 for equities/indices, 1000 for ETFs); ``amount`` is a lossy float32 field
and is therefore flagged as degraded precision.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    AdapterFetchError,
    FeedDailyBar,
    FeedIntradayBar,
    InstrumentType,
    ProviderId,
    SymbolInfo,
    parse_symbol,
)

_DAILY_RECORD = struct.Struct("<IIIIIfII")
_INTRADAY_RECORD = struct.Struct("<HHfffffII")
_MAX_RAW_BYTES = 2 * 1024 * 1024
_EXCHANGES = ("sh", "sz", "bj")


def _default_clock() -> datetime:
    return datetime.now(SHANGHAI_TZ)


class TdxLocalAdapter:
    """Strictly read-only access to a local TDX ``vipdoc`` tree."""

    provider: ProviderId = "tdx_local"

    def __init__(self, tdx_dir: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        if any(p.is_symlink() or p.is_junction() for p in (tdx_dir, *tdx_dir.parents)):
            raise ValueError("TDX directory path cannot traverse links")
        self.tdx_dir = tdx_dir.resolve()
        self._clock = clock or _default_clock

    def _daily_path(self, info: SymbolInfo) -> Path:
        return (
            self.tdx_dir / "vipdoc" / info.exchange.lower() / "lday" / f"{info.prefixed_code}.day"
        )

    def _intraday_path(self, info: SymbolInfo) -> Path:
        return (
            self.tdx_dir / "vipdoc" / info.exchange.lower() / "fzline" / f"{info.prefixed_code}.lc5"
        )

    def _read(self, path: Path) -> bytes:
        for candidate in (path, *path.parents):
            if candidate.is_symlink() or candidate.is_junction():
                raise AdapterFetchError(
                    "tdx_local", "PARSE_ERROR", f"Refusing symlink/junction TDX path: {candidate}"
                )
            if candidate == self.tdx_dir:
                break
        if not path.is_file():
            raise AdapterFetchError("tdx_local", "NOT_FOUND", f"Missing TDX file: {path}")
        return path.read_bytes()

    @staticmethod
    def _trade_date(day_int: int) -> date:
        try:
            return date(day_int // 10000, day_int // 100 % 100, day_int % 100)
        except ValueError as exc:
            raise AdapterFetchError(
                "tdx_local", "PARSE_ERROR", f"Invalid TDX date code {day_int}"
            ) from exc

    def fetch_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedDailyBar, ...], bytes]:
        info = parse_symbol(symbol, instrument_type=instrument_type)
        path = self._daily_path(info)
        raw = self._read(path)
        if not raw or len(raw) % _DAILY_RECORD.size:
            raise AdapterFetchError(
                "tdx_local",
                "PARSE_ERROR",
                f"TDX .day length {len(raw)} is not a non-zero multiple of {_DAILY_RECORD.size}",
            )
        fetched_at = self._clock()
        divisor = Decimal(info.tdx_price_divisor)
        bars: list[FeedDailyBar] = []
        matched_raw: list[bytes] = []
        for offset in range(0, len(raw), _DAILY_RECORD.size):
            values = _DAILY_RECORD.unpack_from(raw, offset)
            day_int = int(values[0])
            open_i = int(values[1])
            high_i = int(values[2])
            low_i = int(values[3])
            close_i = int(values[4])
            amount_f = float(values[5])
            volume = int(values[6])
            if not any((open_i, high_i, low_i, close_i)):
                continue
            if min(open_i, high_i, low_i, close_i) < 0:
                raise AdapterFetchError("tdx_local", "PARSE_ERROR", "Negative TDX price field")
            trade_date = self._trade_date(day_int)
            if not start_date <= trade_date <= end_date:
                continue
            if not math.isfinite(amount_f):
                raise AdapterFetchError(
                    "tdx_local", "PARSE_ERROR", f"Non-finite TDX amount on {trade_date}"
                )
            amount = Decimal(f"{amount_f:.2f}") if amount_f >= 0 else None
            try:
                bar = FeedDailyBar(
                    symbol=info.canonical,
                    exchange=info.exchange,
                    instrument_type=info.instrument_type,
                    trade_date=trade_date,
                    market_at=datetime(
                        trade_date.year,
                        trade_date.month,
                        trade_date.day,
                        15,
                        0,
                        tzinfo=SHANGHAI_TZ,
                    ),
                    status="TRADED",
                    price_basis="UNADJUSTED",
                    open=Decimal(open_i) / divisor,
                    high=Decimal(high_i) / divisor,
                    low=Decimal(low_i) / divisor,
                    close=Decimal(close_i) / divisor,
                    volume=Decimal(volume),
                    amount=amount,
                    provider=self.provider,
                    source_locator=str(path),
                    fetched_at=fetched_at,
                    quality_flag="DEGRADED_AMOUNT_PRECISION",
                    quality_note=(
                        "TDX .day stores amount as float32 and volume may differ by +-1 share"
                    ),
                )
            except ValueError as exc:
                raise AdapterFetchError(
                    "tdx_local", "PARSE_ERROR", f"Malformed TDX daily bar on {trade_date}"
                ) from exc
            bars.append(bar)
            matched_raw.append(raw[offset : offset + _DAILY_RECORD.size])
        raw_bytes = raw if len(raw) <= _MAX_RAW_BYTES else b"".join(matched_raw)
        return tuple(bars), raw_bytes

    def fetch_5m_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedIntradayBar, ...], bytes]:
        info = parse_symbol(symbol, instrument_type=instrument_type)
        path = self._intraday_path(info)
        raw = self._read(path)
        if not raw or len(raw) % _INTRADAY_RECORD.size:
            raise AdapterFetchError(
                "tdx_local",
                "PARSE_ERROR",
                f"TDX .lc5 length {len(raw)} is not a non-zero multiple of {_INTRADAY_RECORD.size}",
            )
        fetched_at = self._clock()
        places = 3 if info.instrument_type == "ETF" else 4
        bars: list[FeedIntradayBar] = []
        matched_raw: list[bytes] = []
        for offset in range(0, len(raw), _INTRADAY_RECORD.size):
            values = _INTRADAY_RECORD.unpack_from(raw, offset)
            raw_date = int(values[0])
            minutes = int(values[1])
            open_f = float(values[2])
            high_f = float(values[3])
            low_f = float(values[4])
            close_f = float(values[5])
            amount_f = float(values[6])
            volume = int(values[7])
            year = raw_date // 2048 + 2004
            month = raw_date % 2048 // 100
            day = raw_date % 2048 % 100
            hour = minutes // 60
            minute = minutes % 60
            try:
                bar_end_at = datetime(year, month, day, hour, minute, tzinfo=SHANGHAI_TZ)
            except ValueError as exc:
                raise AdapterFetchError(
                    "tdx_local", "PARSE_ERROR", f"Invalid TDX .lc5 timestamp {raw_date}/{minutes}"
                ) from exc
            trade_date = bar_end_at.date()
            if not start_date <= trade_date <= end_date:
                continue
            if not all(math.isfinite(v) for v in (open_f, high_f, low_f, close_f, amount_f)):
                raise AdapterFetchError("tdx_local", "PARSE_ERROR", "Non-finite TDX .lc5 value")
            if min(open_f, high_f, low_f, close_f) <= 0:
                raise AdapterFetchError("tdx_local", "PARSE_ERROR", "Non-positive TDX .lc5 price")
            amount = Decimal(f"{amount_f:.2f}") if amount_f >= 0 else None
            try:
                bar = FeedIntradayBar(
                    symbol=info.canonical,
                    exchange=info.exchange,
                    instrument_type=info.instrument_type,
                    trade_date=trade_date,
                    bar_end_at=bar_end_at,
                    open=Decimal(f"{open_f:.{places}f}"),
                    high=Decimal(f"{high_f:.{places}f}"),
                    low=Decimal(f"{low_f:.{places}f}"),
                    close=Decimal(f"{close_f:.{places}f}"),
                    volume=Decimal(volume),
                    amount=amount,
                    provider=self.provider,
                    source_locator=str(path),
                    fetched_at=fetched_at,
                )
            except ValueError as exc:
                raise AdapterFetchError(
                    "tdx_local", "PARSE_ERROR", f"Malformed TDX .lc5 bar at {bar_end_at}"
                ) from exc
            bars.append(bar)
            matched_raw.append(raw[offset : offset + _INTRADAY_RECORD.size])
        raw_bytes = raw if len(raw) <= _MAX_RAW_BYTES else b"".join(matched_raw)
        return tuple(bars), raw_bytes

    def list_available_symbols(self) -> tuple[str, ...]:
        """Scan ``lday`` directories read-only and return canonical symbol names."""
        found: list[str] = []
        for exchange in _EXCHANGES:
            directory = self.tdx_dir / "vipdoc" / exchange / "lday"
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.day")):
                stem = path.stem.lower()
                if len(stem) != 8 or not stem.startswith(exchange) or not stem[2:].isdigit():
                    continue
                found.append(f"{stem[2:]}.{exchange.upper()}")
        return tuple(found)
