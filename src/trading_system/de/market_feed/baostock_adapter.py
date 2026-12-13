"""Pure-standard-library Baostock (00.9.40) wire-protocol adapter.

No third-party Baostock SDK is imported. Each public fetch opens its own TCP
session, logs in anonymously, paginates the requested query, logs out, and
closes the socket. Transport failures are retried a bounded number of times.
"""

from __future__ import annotations

import json
import socket
import zlib
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    AdapterFetchError,
    BarStatus,
    FeedAdjustFactor,
    FeedCalendarDay,
    FeedDailyBar,
    FeedIntradayBar,
    FeedTradingCalendar,
    InstrumentType,
    ProviderId,
    QualityFlag,
    parse_symbol,
)

_COMPRESSED_TYPES = frozenset({"96", "99", "9B", "9D"})
_END_MARKER = b"<![CDATA[]]>\n"
_MAX_FRAME_BYTES = 64 * 1024 * 1024
_RETRYABLE = frozenset({"NETWORK", "TIMEOUT"})
_DAILY_FIELDS = "date,open,high,low,close,preclose,volume,amount,turn,tradestatus,isST"
_INTRADAY_FIELDS = "date,time,open,high,low,close,volume,amount"
_FACTOR_FIELDS = "code,dividOperateDate,foreAdjustFactor,backAdjustFactor,adjustFactor"

SocketFactory = Callable[[tuple[str, int], float], socket.socket]


def _default_clock() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def _decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise AdapterFetchError(
            "baostock", "PARSE_ERROR", f"Invalid decimal value {text!r}"
        ) from exc
    if not value.is_finite():
        raise AdapterFetchError("baostock", "PARSE_ERROR", f"Non-finite value {text!r}")
    return value


def _decimal_or_none(text: str) -> Decimal | None:
    return None if text == "" else _decimal(text)


def _is_st(text: str) -> bool | None:
    if text == "1":
        return True
    if text == "0":
        return False
    return None


class BaostockAdapter:
    """Minimal Baostock client covering daily, 5m, factors, and the calendar."""

    provider: ProviderId = "baostock"
    HOST = "public-api.baostock.com"
    PORT = 10030
    VERSION = "00.9.40"
    SPLIT = "\x01"
    PAGE_SIZE = 2000

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        socket_factory: SocketFactory | None = None,
        timeout: float = 12.0,
        max_retries: int = 2,
    ) -> None:
        self._clock = clock or _default_clock
        self._connect: SocketFactory = socket_factory or (
            lambda address, timeout: socket.create_connection(address, timeout)
        )
        self._timeout = timeout
        self._max_retries = max_retries

    def _now_stamp(self) -> str:
        return self._clock().strftime("%Y%m%d%H%M%S")

    def _frame(self, msg_type: str, body: str) -> bytes:
        payload = body.encode("utf-8")
        header = f"{self.VERSION}{self.SPLIT}{msg_type}{self.SPLIT}{len(payload):010d}"
        crc = zlib.crc32((header + body).encode("utf-8"))
        return f"{header}{body}{self.SPLIT}{crc}\n".encode()

    def _open(self) -> socket.socket:
        try:
            return self._connect((self.HOST, self.PORT), self._timeout)
        except TimeoutError as exc:
            raise AdapterFetchError("baostock", "TIMEOUT", "Baostock connect timed out") from exc
        except OSError as exc:
            raise AdapterFetchError("baostock", "NETWORK", str(exc)) from exc

    def _recv_frame(self, sock: socket.socket) -> bytes:
        buffer = bytearray()
        while not buffer.endswith(_END_MARKER):
            try:
                chunk = sock.recv(8192)
            except TimeoutError as exc:
                raise AdapterFetchError("baostock", "TIMEOUT", "Baostock recv timed out") from exc
            except OSError as exc:
                raise AdapterFetchError("baostock", "NETWORK", str(exc)) from exc
            if not chunk:
                raise AdapterFetchError(
                    "baostock", "NETWORK", "Baostock server closed connection (EOF)"
                )
            buffer.extend(chunk)
            if len(buffer) > _MAX_FRAME_BYTES:
                raise AdapterFetchError(
                    "baostock", "PROTOCOL_ERROR", "Baostock frame exceeded safety cap"
                )
        return bytes(buffer)

    def _send(self, sock: socket.socket, msg_type: str, body: str) -> list[str]:
        try:
            sock.sendall(self._frame(msg_type, body))
        except TimeoutError as exc:
            raise AdapterFetchError("baostock", "TIMEOUT", "Baostock send timed out") from exc
        except OSError as exc:
            raise AdapterFetchError("baostock", "NETWORK", str(exc)) from exc
        return self._parse(self._recv_frame(sock))

    @staticmethod
    def _parse(buffer: bytes) -> list[str]:
        if len(buffer) < 21:
            raise AdapterFetchError("baostock", "PROTOCOL_ERROR", "Short Baostock response")
        try:
            head = buffer[:21].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AdapterFetchError(
                "baostock", "PARSE_ERROR", "Undecodable Baostock header"
            ) from exc
        head_fields = head.split("\x01")
        if len(head_fields) < 3:
            raise AdapterFetchError("baostock", "PROTOCOL_ERROR", "Malformed Baostock header")
        try:
            if head_fields[1] in _COMPRESSED_TYPES:
                inner_length = int(head_fields[2])
                text = zlib.decompress(buffer[21 : 21 + inner_length]).decode("utf-8")
            else:
                text = buffer[21:].decode("utf-8")
        except (ValueError, UnicodeDecodeError, zlib.error) as exc:
            raise AdapterFetchError(
                "baostock", "PARSE_ERROR", "Malformed Baostock response body"
            ) from exc
        text = text.rstrip("\n").removesuffix("<![CDATA[]]>")
        fields = text.split("\x01")
        if len(fields) < 2:
            raise AdapterFetchError("baostock", "PROTOCOL_ERROR", "Missing Baostock status fields")
        if fields[0] != "0":
            raise AdapterFetchError(
                "baostock", "PROTOCOL_ERROR", f"Baostock error {fields[0]}: {fields[1]}"
            )
        return fields

    def _collect(
        self,
        sock: socket.socket,
        msg_type: str,
        body_for_page: Callable[[int], str],
        *,
        fields_index: int = 8,
    ) -> tuple[list[list[str]], list[str]]:
        records: list[list[str]] = []
        columns: list[str] = []
        page = 1
        while True:
            rows = self._send(sock, msg_type, body_for_page(page))
            if len(rows) < 7:
                raise AdapterFetchError(
                    "baostock", "PROTOCOL_ERROR", "Baostock payload missing record JSON"
                )
            raw_record_text = rows[6].strip()
            page_records = [] if not raw_record_text else self._records(self._json(raw_record_text))
            if len(rows) > fields_index and rows[fields_index]:
                columns = [col.strip() for col in rows[fields_index].split(",")]
            records.extend(page_records)
            if len(page_records) != self.PAGE_SIZE:
                break
            page += 1
            if page > 10000:
                raise AdapterFetchError(
                    "baostock", "PROTOCOL_ERROR", "Baostock pagination did not terminate"
                )
        return records, columns

    @staticmethod
    def _json(text: str) -> object:
        try:
            return json.loads(text)
        except ValueError as exc:
            raise AdapterFetchError(
                "baostock", "PARSE_ERROR", "Invalid record JSON in Baostock response"
            ) from exc

    @staticmethod
    def _records(payload: object) -> list[list[str]]:
        if payload is None:
            return []
        if not isinstance(payload, dict):
            raise AdapterFetchError("baostock", "PARSE_ERROR", "Record JSON is not an object")
        raw_records = payload.get("record")
        if raw_records is None:
            return []
        if not isinstance(raw_records, list):
            raise AdapterFetchError("baostock", "PARSE_ERROR", "Record JSON has no row list")
        rows: list[list[str]] = []
        for item in raw_records:
            if not isinstance(item, list):
                raise AdapterFetchError("baostock", "PARSE_ERROR", "Record row is not a list")
            rows.append([str(cell) for cell in item])
        return rows

    def _logout(self, sock: socket.socket) -> None:
        try:
            self._send(sock, "02", f"logout\x01anonymous\x01{self._now_stamp()}")
        except AdapterFetchError:
            return

    def _query(
        self,
        msg_type: str,
        body_for_page: Callable[[int], str],
        *,
        fields_index: int = 8,
    ) -> tuple[list[list[str]], list[str]]:
        last_error: AdapterFetchError | None = None
        for attempt in range(self._max_retries + 1):
            sock: socket.socket | None = None
            try:
                sock = self._open()
                self._send(sock, "00", "login\x01anonymous\x01123456\x010")
                records, columns = self._collect(
                    sock, msg_type, body_for_page, fields_index=fields_index
                )
                self._logout(sock)
                return records, columns
            except AdapterFetchError as exc:
                if exc.category not in _RETRYABLE or attempt >= self._max_retries:
                    raise
                last_error = exc
            finally:
                if sock is not None:
                    sock.close()
        if last_error is None:
            raise AdapterFetchError("baostock", "NETWORK", "Baostock request failed")
        raise last_error

    @staticmethod
    def _rows(columns: list[str], fallback: str, raw: list[str]) -> dict[str, str]:
        names = columns or fallback.split(",")
        return dict(zip(names, raw, strict=False))

    @staticmethod
    def _raw(records: list[list[str]]) -> bytes:
        return json.dumps({"record": records}, separators=(",", ":")).encode("utf-8")

    def fetch_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedDailyBar, ...], bytes]:
        info = parse_symbol(symbol, instrument_type=instrument_type)
        start_text = start_date.isoformat()
        end_text = end_date.isoformat()

        def body(page: int) -> str:
            return (
                f"query_history_k_data_plus\x01anonymous\x01{page}\x01{self.PAGE_SIZE}"
                f"\x01{info.baostock_code}\x01{_DAILY_FIELDS}\x01{start_text}\x01{end_text}"
                f"\x01d\x013"
            )

        records, columns = self._query("95", body)
        fetched_at = self._clock()
        bars: list[FeedDailyBar] = []
        for raw in records:
            values = self._rows(columns, _DAILY_FIELDS, raw)
            day_text = values.get("date", "")
            if not day_text:
                raise AdapterFetchError("baostock", "PARSE_ERROR", "Daily row has no date")
            try:
                trade_date = date.fromisoformat(day_text)
            except ValueError as exc:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Invalid trade date {day_text!r}"
                ) from exc
            suspended = values.get("tradestatus", "") == "0"
            status: BarStatus = "SUSPENDED" if suspended else "TRADED"
            if suspended:
                open_value = high_value = low_value = close_value = None
                volume = amount = None
                turnover = None
                quality: QualityFlag = "SUSPENDED"
                reason: str | None = "baostock tradestatus=0"
            else:
                open_value = _decimal_or_none(values.get("open", ""))
                high_value = _decimal_or_none(values.get("high", ""))
                low_value = _decimal_or_none(values.get("low", ""))
                close_value = _decimal_or_none(values.get("close", ""))
                volume = _decimal_or_none(values.get("volume", ""))
                amount = _decimal_or_none(values.get("amount", ""))
                turnover = _decimal_or_none(values.get("turn", ""))
                quality = "SINGLE_SOURCE"
                reason = None
                if any(v is None for v in (open_value, high_value, low_value, close_value, volume)):
                    raise AdapterFetchError(
                        "baostock",
                        "PARSE_ERROR",
                        f"Traded row {day_text} is missing OHLCV",
                    )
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
                    status=status,
                    status_reason=reason,
                    is_st=_is_st(values.get("isST", "")),
                    price_basis="UNADJUSTED",
                    open=open_value,
                    high=high_value,
                    low=low_value,
                    close=close_value,
                    pre_close=_decimal_or_none(values.get("preclose", "")),
                    volume=volume,
                    amount=amount,
                    turnover_pct=turnover,
                    provider=self.provider,
                    source_locator=f"baostock:history:{info.baostock_code}:{start_text}:{end_text}",
                    fetched_at=fetched_at,
                    quality_flag=quality,
                )
            except ValueError as exc:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Malformed Baostock bar on {trade_date}"
                ) from exc
            bars.append(bar)
        if not bars:
            raise AdapterFetchError(
                "baostock",
                "EMPTY_DATA",
                f"Baostock returned no daily bars for {info.canonical} in {start_text}..{end_text}",
            )
        return tuple(bars), self._raw(records)

    def fetch_adjust_factors(
        self, symbol: str, start_date: date, end_date: date
    ) -> tuple[tuple[FeedAdjustFactor, ...], bytes]:
        info = parse_symbol(symbol)
        start_text = start_date.isoformat()
        end_text = end_date.isoformat()

        def body(page: int) -> str:
            return (
                f"query_adjust_factor\x01anonymous\x01{page}\x01{self.PAGE_SIZE}"
                f"\x01{info.baostock_code}\x01{start_text}\x01{end_text}"
            )

        records, columns = self._query("15", body, fields_index=10)
        fetched_at = self._clock()
        factors: list[FeedAdjustFactor] = []
        for raw in records:
            values = self._rows(columns, _FACTOR_FIELDS, raw)
            day_text = values.get("dividOperateDate", "")
            if not day_text:
                continue
            try:
                ex_date = date.fromisoformat(day_text)
            except ValueError as exc:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Invalid dividend date {day_text!r}"
                ) from exc
            fore = _decimal_or_none(values.get("foreAdjustFactor", ""))
            back = _decimal_or_none(values.get("backAdjustFactor", ""))
            adjust = _decimal_or_none(values.get("adjustFactor", ""))
            if fore is None or back is None or adjust is None:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Missing adjustment factor on {day_text}"
                )
            if min(fore, back, adjust) <= 0:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Non-positive adjustment factor on {day_text}"
                )
            factors.append(
                FeedAdjustFactor(
                    symbol=info.canonical,
                    ex_dividend_date=ex_date,
                    fore_adjust_factor=fore,
                    back_adjust_factor=back,
                    adjust_factor=adjust,
                    provider=self.provider,
                    source_locator=(
                        f"baostock:adjust-factor:{info.baostock_code}:{start_text}:{end_text}"
                    ),
                    fetched_at=fetched_at,
                )
            )
        return tuple(factors), self._raw(records)

    def fetch_calendar(self, start_date: date, end_date: date) -> tuple[FeedTradingCalendar, bytes]:
        start_text = start_date.isoformat()
        end_text = end_date.isoformat()

        def body(page: int) -> str:
            return (
                f"query_trade_dates\x01anonymous\x01{page}\x01{self.PAGE_SIZE}"
                f"\x01{start_text}\x01{end_text}"
            )

        records, _ = self._query("33", body)
        fetched_at = self._clock()
        status_by_day: dict[date, Literal["OPEN", "CLOSED"]] = {}
        for raw in records:
            if len(raw) < 2:
                raise AdapterFetchError("baostock", "PARSE_ERROR", "Trade-date row too short")
            try:
                day = date.fromisoformat(raw[0])
            except ValueError as exc:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Invalid calendar date {raw[0]!r}"
                ) from exc
            if raw[1] == "1":
                status_by_day[day] = "OPEN"
            elif raw[1] == "0":
                status_by_day[day] = "CLOSED"
            else:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Invalid is_trading_day flag {raw[1]!r}"
                )
        days: list[FeedCalendarDay] = []
        cursor = start_date
        while cursor <= end_date:
            status = status_by_day.get(cursor)
            if status is None:
                raise AdapterFetchError(
                    "baostock", "EMPTY_DATA", f"Missing calendar coverage for {cursor.isoformat()}"
                )
            days.append(
                FeedCalendarDay(
                    day=cursor,
                    status=status,
                    provider=self.provider,
                    source_locator=f"baostock:trade-dates:{start_text}:{end_text}",
                    fetched_at=fetched_at,
                )
            )
            cursor = date.fromordinal(cursor.toordinal() + 1)
        calendar = FeedTradingCalendar(
            venue="CN_A", start=start_date, end=end_date, days=tuple(days)
        )
        return calendar, self._raw(records)

    def fetch_5m_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedIntradayBar, ...], bytes]:
        info = parse_symbol(symbol, instrument_type=instrument_type)
        start_text = start_date.isoformat()
        end_text = end_date.isoformat()

        def body(page: int) -> str:
            return (
                f"query_history_k_data_plus\x01anonymous\x01{page}\x01{self.PAGE_SIZE}"
                f"\x01{info.baostock_code}\x01{_INTRADAY_FIELDS}\x01{start_text}\x01{end_text}"
                f"\x015\x013"
            )

        records, columns = self._query("95", body)
        fetched_at = self._clock()
        bars: list[FeedIntradayBar] = []
        for raw in records:
            values = self._rows(columns, _INTRADAY_FIELDS, raw)
            time_text = values.get("time", "")
            if len(time_text) < 14:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Invalid intraday timestamp {time_text!r}"
                )
            try:
                bar_end_at = datetime.strptime(time_text[:14], "%Y%m%d%H%M%S").replace(
                    tzinfo=SHANGHAI_TZ
                )
            except ValueError as exc:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Invalid intraday timestamp {time_text!r}"
                ) from exc
            trade_date = bar_end_at.date()
            if not start_date <= trade_date <= end_date:
                continue
            open_value = _decimal_or_none(values.get("open", ""))
            high_value = _decimal_or_none(values.get("high", ""))
            low_value = _decimal_or_none(values.get("low", ""))
            close_value = _decimal_or_none(values.get("close", ""))
            volume = _decimal_or_none(values.get("volume", ""))
            if any(v is None for v in (open_value, high_value, low_value, close_value, volume)):
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Intraday row {time_text} is missing OHLCV"
                )
            assert (
                open_value is not None
                and high_value is not None
                and low_value is not None
                and close_value is not None
                and volume is not None
            )
            try:
                bar = FeedIntradayBar(
                    symbol=info.canonical,
                    exchange=info.exchange,
                    instrument_type=info.instrument_type,
                    trade_date=trade_date,
                    bar_end_at=bar_end_at,
                    open=open_value,
                    high=high_value,
                    low=low_value,
                    close=close_value,
                    volume=volume,
                    amount=_decimal_or_none(values.get("amount", "")),
                    provider=self.provider,
                    source_locator=(
                        f"baostock:history-5m:{info.baostock_code}:{start_text}:{end_text}"
                    ),
                    fetched_at=fetched_at,
                )
            except ValueError as exc:
                raise AdapterFetchError(
                    "baostock", "PARSE_ERROR", f"Malformed Baostock 5m bar at {time_text}"
                ) from exc
            bars.append(bar)
        if not bars:
            raise AdapterFetchError(
                "baostock",
                "EMPTY_DATA",
                f"Baostock returned no 5m bars for {info.canonical} in {start_text}..{end_text}",
            )
        return tuple(bars), self._raw(records)
