"""Offline unit tests for the free A-share market feed adapters.

Every transport is injected: a fake TCP server for Baostock and callable HTTP
fakes for Sina, Tencent, and SZSE. Nothing here performs real network access or
writes outside ``tmp_path``.
"""

from __future__ import annotations

import email.message
import json
import socket
import struct
import threading
import urllib.error
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from trading_system.de.market_feed.baostock_adapter import BaostockAdapter
from trading_system.de.market_feed.calendar_adapter import OfficialCalendarAdapter
from trading_system.de.market_feed.quantsonar_candidate import (
    QUANTSONAR_CANDIDATE,
    QuantSonarCandidateAdapter,
)
from trading_system.de.market_feed.sina_adapter import SinaDailyAdapter
from trading_system.de.market_feed.tdx_local import TdxLocalAdapter
from trading_system.de.market_feed.tencent_adapter import (
    TencentDailyAdapter,
    TencentQuoteAdapter,
)
from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    AdapterFetchError,
    FeedCalendarDay,
    FeedTradingCalendar,
)

HttpGet = Callable[[str, dict[str, str], float], bytes]

START = date(2024, 1, 2)
END = date(2024, 1, 5)
FETCHED = datetime(2024, 1, 6, 9, 0, tzinfo=SHANGHAI_TZ)


def fixed_clock() -> datetime:
    return FETCHED


# ---------------------------------------------------------------------------
# Shared HTTP fakes
# ---------------------------------------------------------------------------


def http_bytes(payload: bytes, seen: list[str] | None = None) -> HttpGet:
    def get(url: str, headers: dict[str, str], timeout: float) -> bytes:
        del headers, timeout
        if seen is not None:
            seen.append(url)
        return payload

    return get


def http_by_url(mapping: Mapping[str, bytes], error: Exception | None = None) -> HttpGet:
    def get(url: str, headers: dict[str, str], timeout: float) -> bytes:
        del headers, timeout
        for needle, payload in mapping.items():
            if needle in url:
                return payload
        if error is not None:
            raise error
        raise AssertionError(f"Unexpected URL: {url}")

    return get


def http_error(code: int, reason: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://example.test", code, reason, email.message.Message(), None
    )


def http_raises(error: Exception) -> HttpGet:
    def get(url: str, headers: dict[str, str], timeout: float) -> bytes:
        del url, headers, timeout
        raise error

    return get


def forbidden_get(url: str, headers: dict[str, str], timeout: float) -> bytes:
    raise AssertionError(f"Unexpected HTTP call: {url}")


# ---------------------------------------------------------------------------
# TDX local
# ---------------------------------------------------------------------------


def write_day(path: Path, rows: Sequence[tuple[int, int, int, int, int, float, int]]) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = b"".join(struct.pack("<IIIIIfII", *row, 0) for row in rows)
    path.write_bytes(payload)
    return payload


def write_lc5(
    path: Path, rows: Sequence[tuple[int, int, float, float, float, float, float, int]]
) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = b"".join(struct.pack("<HHfffffII", *row, 0) for row in rows)
    path.write_bytes(payload)
    return payload


def lc5_date(year: int, month: int, day: int) -> int:
    return (year - 2004) * 2048 + month * 100 + day


def test_tdx_stock_daily_uses_cent_divisor_and_flags_float32_amount(tmp_path: Path) -> None:
    path = tmp_path / "vipdoc" / "sh" / "lday" / "sh600000.day"
    raw = write_day(
        path,
        [
            (20240102, 1234, 1300, 1200, 1250, 12345678.0, 100000),
            (20240103, 1250, 1260, 1240, 1255, 0.0, 90000),
        ],
    )
    adapter = TdxLocalAdapter(tmp_path, clock=fixed_clock)
    bars, cas = adapter.fetch_daily_bars("600000.SH", START, date(2024, 1, 3))

    assert cas == raw
    assert len(bars) == 2
    first = bars[0]
    assert first.provider == "tdx_local"
    assert first.symbol == "600000.SH"
    assert first.open == Decimal("12.34")
    assert first.high == Decimal("13.00")
    assert first.low == Decimal("12.00")
    assert first.close == Decimal("12.50")
    assert first.volume == Decimal(100000)
    assert first.amount == Decimal("12345678.00")
    assert first.quality_flag == "DEGRADED_AMOUNT_PRECISION"
    assert first.quality_note is not None and "float32" in first.quality_note
    assert first.market_at == datetime(2024, 1, 2, 15, 0, tzinfo=SHANGHAI_TZ)


def test_tdx_etf_daily_uses_thousand_divisor(tmp_path: Path) -> None:
    path = tmp_path / "vipdoc" / "sh" / "lday" / "sh510300.day"
    write_day(path, [(20240102, 3666, 3700, 3650, 3680, 500000.0, 200000)])
    adapter = TdxLocalAdapter(tmp_path, clock=fixed_clock)
    bars, _ = adapter.fetch_daily_bars("510300.SH", START, END)

    assert len(bars) == 1
    assert bars[0].instrument_type == "ETF"
    assert bars[0].open == Decimal("3.666")
    assert bars[0].close == Decimal("3.68")


def test_tdx_beijing_exchange_path_and_symbol(tmp_path: Path) -> None:
    path = tmp_path / "vipdoc" / "bj" / "lday" / "bj430047.day"
    write_day(path, [(20240102, 1050, 1080, 1040, 1070, 1000.0, 3000)])
    adapter = TdxLocalAdapter(tmp_path, clock=fixed_clock)
    bars, _ = adapter.fetch_daily_bars("430047.BJ", START, END)

    assert len(bars) == 1
    assert bars[0].exchange == "BJ"
    assert bars[0].symbol == "430047.BJ"
    assert bars[0].open == Decimal("10.50")


def test_tdx_five_minute_lc5_parsing(tmp_path: Path) -> None:
    stock = tmp_path / "vipdoc" / "sh" / "fzline" / "sh600000.lc5"
    write_lc5(
        stock, [(lc5_date(2024, 1, 2), 9 * 60 + 35, 12.34, 12.40, 12.30, 12.36, 98765.0, 5000)]
    )
    etf = tmp_path / "vipdoc" / "sz" / "fzline" / "sz159915.lc5"
    write_lc5(etf, [(lc5_date(2024, 1, 2), 9 * 60 + 40, 2.345, 2.350, 2.340, 2.348, 1000.0, 700)])
    adapter = TdxLocalAdapter(tmp_path, clock=fixed_clock)

    stock_bars, _ = adapter.fetch_5m_bars("600000.SH", START, END)
    assert len(stock_bars) == 1
    bar = stock_bars[0]
    assert bar.bar_end_at == datetime(2024, 1, 2, 9, 35, tzinfo=SHANGHAI_TZ)
    assert bar.open == Decimal("12.3400")
    assert bar.volume == Decimal(5000)
    assert bar.amount == Decimal("98765.00")

    etf_bars, _ = adapter.fetch_5m_bars("159915.SZ", START, END)
    assert etf_bars[0].open == Decimal("2.345")
    assert etf_bars[0].instrument_type == "ETF"


def test_tdx_is_strictly_read_only(tmp_path: Path) -> None:
    daily = tmp_path / "vipdoc" / "sh" / "lday" / "sh600000.day"
    write_day(daily, [(20240102, 1234, 1300, 1200, 1250, 1000.0, 100000)])
    intraday = tmp_path / "vipdoc" / "sh" / "fzline" / "sh600000.lc5"
    write_lc5(intraday, [(lc5_date(2024, 1, 2), 9 * 60 + 35, 12.3, 12.4, 12.2, 12.35, 10.0, 100)])
    before = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    adapter = TdxLocalAdapter(tmp_path, clock=fixed_clock)
    adapter.fetch_daily_bars("600000.SH", START, END)
    adapter.fetch_5m_bars("600000.SH", START, END)
    assert adapter.list_available_symbols() == ("600000.SH",)
    after = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in tmp_path.rglob("*")
        if path.is_file()
    }

    assert after == before


def test_tdx_list_available_symbols_scans_all_exchanges(tmp_path: Path) -> None:
    for exchange, code in (("sh", "600000"), ("sz", "000001"), ("bj", "430047")):
        write_day(
            tmp_path / "vipdoc" / exchange / "lday" / f"{exchange}{code}.day",
            [(20240102, 100, 110, 90, 105, 1.0, 1)],
        )
    junk = tmp_path / "vipdoc" / "sh" / "lday" / "not-a-symbol.day"
    junk.write_bytes(b"junk")
    adapter = TdxLocalAdapter(tmp_path)

    assert adapter.list_available_symbols() == ("600000.SH", "000001.SZ", "430047.BJ")


def test_tdx_corrupt_and_missing_files_raise_typed_errors(tmp_path: Path) -> None:
    corrupt = tmp_path / "vipdoc" / "sh" / "lday" / "sh600000.day"
    corrupt.parent.mkdir(parents=True)
    corrupt.write_bytes(b"x" * 33)
    adapter = TdxLocalAdapter(tmp_path, clock=fixed_clock)

    with pytest.raises(AdapterFetchError) as corrupt_error:
        adapter.fetch_daily_bars("600000.SH", START, END)
    assert corrupt_error.value.category == "PARSE_ERROR"

    empty = tmp_path / "vipdoc" / "sz" / "lday" / "sz000001.day"
    empty.parent.mkdir(parents=True)
    empty.write_bytes(b"")
    with pytest.raises(AdapterFetchError) as empty_error:
        adapter.fetch_daily_bars("000001.SZ", START, END)
    assert empty_error.value.category == "PARSE_ERROR"

    with pytest.raises(AdapterFetchError) as missing_error:
        adapter.fetch_daily_bars("510300.SH", START, END)
    assert missing_error.value.category == "NOT_FOUND"


# ---------------------------------------------------------------------------
# Baostock fake TCP server
# ---------------------------------------------------------------------------

BAOSTOCK_VERSION = "00.9.40"
DAILY_FIELDS = "date,open,high,low,close,preclose,volume,amount,turn,tradestatus,isST"
FACTOR_FIELDS = "code,dividOperateDate,foreAdjustFactor,backAdjustFactor,adjustFactor"
CALENDAR_FIELDS = "calendar_date,is_trading_day"
CDATA_END = b"<![CDATA[]]>\n"


@dataclass
class BaostockState:
    daily: list[list[str]] = field(default_factory=list)
    intraday: list[list[str]] = field(default_factory=list)
    factors: list[list[str]] = field(default_factory=list)
    calendar: list[list[str]] = field(default_factory=list)
    compressed: bool = False
    fail_first: bool = False


def daily_row(day: date, price: str = "10.00") -> list[str]:
    return [day.isoformat(), price, price, price, price, price, "100", "1000", "", "1", "0"]


class FakeBaostockServer:
    """Single-threaded fake speaking enough of the 00.9.40 wire format."""

    def __init__(self, state: BaostockState) -> None:
        self.state = state
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = int(self._listener.getsockname()[1])
        self.connections = 0
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> FakeBaostockServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._listener.close()
        self._thread.join(timeout=5)

    def _serve(self) -> None:
        while True:
            try:
                connection, _address = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            with connection:
                self._handle(connection)

    def _handle(self, connection: socket.socket) -> None:
        if self.state.fail_first and self.connections == 1:
            connection.recv(8192)
            connection.sendall(b"partial")
            try:
                connection.shutdown(socket.SHUT_WR)
            except OSError:
                return
            return
        buffer = b""
        while True:
            try:
                chunk = connection.recv(8192)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while b"\n" in buffer:
                frame, buffer = buffer.split(b"\n", 1)
                reply = self._respond(frame)
                if reply is None:
                    return
                try:
                    connection.sendall(reply)
                except OSError:
                    return

    def _respond(self, frame: bytes) -> bytes | None:
        if len(frame) < 23:
            return None
        header = frame[:21].decode("ascii", errors="replace")
        head = header.split("\x01")
        msg_type = head[1] if len(head) > 1 else "00"
        body, _separator, _crc = frame[21:].rpartition(b"\x01")
        tokens = body.decode("utf-8").split("\x01")
        name = tokens[0]
        if msg_type in {"00", "02"}:
            return self._frame(msg_type, "0\x01success")
        if name == "query_history_k_data_plus":
            records = self.state.intraday if tokens[8] == "5" else self.state.daily
            fields = tokens[5]
        elif name == "query_adjust_factor":
            records = self.state.factors
            fields = FACTOR_FIELDS
        elif name == "query_trade_dates":
            records = self.state.calendar
            fields = CALENDAR_FIELDS
        else:
            return None
        page = int(tokens[2])
        start = (page - 1) * 2000
        page_records = records[start : start + 2000]
        if name == "query_adjust_factor":
            payload = "" if not page_records else json.dumps({"record": page_records})
            reply_body = "\x01".join(
                [
                    "0",
                    "success",
                    name,
                    "anonymous",
                    str(page),
                    "2000",
                    payload,
                    tokens[4],
                    tokens[5],
                    tokens[6],
                    fields,
                ]
            )
        else:
            payload = json.dumps({"record": page_records})
            reply_body = "\x01".join(["0", "success", "", "", "", "", payload, "", fields])
        reply_type = "96" if self.state.compressed else msg_type
        return self._frame(reply_type, reply_body)

    def _frame(self, msg_type: str, body: str) -> bytes:
        raw = body.encode("utf-8")
        if self.state.compressed and msg_type in {"96", "99", "9B", "9D"}:
            raw = zlib.compress(raw)
        header = f"{BAOSTOCK_VERSION}\x01{msg_type}\x01{len(raw):010d}".encode()
        crc = zlib.crc32((header.decode("ascii") + body).encode("utf-8"))
        return header + raw + b"\x01" + str(crc).encode() + CDATA_END


def baostock_for(server: FakeBaostockServer, *, retries: int = 2) -> BaostockAdapter:
    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        del address
        return socket.create_connection(("127.0.0.1", server.port), timeout)

    return BaostockAdapter(
        clock=fixed_clock, socket_factory=connect, timeout=5.0, max_retries=retries
    )


def test_baostock_daily_parses_flags_and_suspension() -> None:
    state = BaostockState(
        daily=[
            [
                "2024-01-02",
                "10.00",
                "10.50",
                "9.90",
                "10.20",
                "10.00",
                "100000",
                "1020000",
                "1.23",
                "1",
                "0",
            ],
            ["2024-01-03", "", "", "", "", "10.20", "", "", "", "0", "1"],
        ]
    )
    with FakeBaostockServer(state) as server:
        adapter = baostock_for(server)
        bars, raw = adapter.fetch_daily_bars("600000.SH", START, END)

    assert b"record" in raw
    assert len(bars) == 2
    traded, suspended = bars
    assert traded.status == "TRADED"
    assert traded.open == Decimal("10.00")
    assert traded.pre_close == Decimal("10.00")
    assert traded.volume == Decimal(100000)
    assert traded.amount == Decimal(1020000)
    assert traded.turnover_pct == Decimal("1.23")
    assert traded.is_st is False
    assert traded.provider == "baostock"
    assert suspended.status == "SUSPENDED"
    assert suspended.status_reason == "baostock tradestatus=0"
    assert suspended.open is None and suspended.volume is None and suspended.amount is None
    assert suspended.quality_flag == "SUSPENDED"
    assert suspended.is_st is True


def test_baostock_handles_compressed_responses() -> None:
    state = BaostockState(daily=[daily_row(date(2024, 1, 2))], compressed=True)
    with FakeBaostockServer(state) as server:
        adapter = baostock_for(server)
        bars, _ = adapter.fetch_daily_bars("600000.SH", START, END)

    assert len(bars) == 1
    assert bars[0].close == Decimal("10.00")


def test_baostock_paginates_until_short_page() -> None:
    days = [date(2020, 1, 1) + timedelta(days=index) for index in range(2001)]
    state = BaostockState(daily=[daily_row(day) for day in days])
    with FakeBaostockServer(state) as server:
        adapter = baostock_for(server)
        bars, _ = adapter.fetch_daily_bars("600000.SH", days[0], days[-1])

    assert len(bars) == 2001
    assert bars[0].trade_date == days[0]
    assert bars[-1].trade_date == days[-1]
    assert server.connections >= 1


def test_baostock_eof_retries_and_recovers() -> None:
    state = BaostockState(
        daily=[["2024-01-02", "10.00", "10.50", "9.90", "10.20", "10.00", "1", "10", "", "1", ""]],
        fail_first=True,
    )
    with FakeBaostockServer(state) as server:
        adapter = baostock_for(server, retries=2)
        bars, _ = adapter.fetch_daily_bars("600000.SH", START, END)

    assert len(bars) == 1
    assert server.connections == 2


def test_baostock_eof_without_retry_fails_fast() -> None:
    state = BaostockState(daily=[], fail_first=True)
    with FakeBaostockServer(state) as server:
        adapter = baostock_for(server, retries=0)
        with pytest.raises(AdapterFetchError) as error:
            adapter.fetch_daily_bars("600000.SH", START, END)

    assert error.value.category == "NETWORK"


def test_baostock_adjust_factors_and_calendar() -> None:
    state = BaostockState(
        factors=[["sh600000", "2024-06-13", "1.2", "1.1", "1.15"]],
        calendar=[
            ["2024-01-01", "0"],
            ["2024-01-02", "1"],
            ["2024-01-03", "1"],
            ["2024-01-04", "1"],
            ["2024-01-05", "1"],
        ],
    )
    with FakeBaostockServer(state) as server:
        adapter = baostock_for(server)
        factors, _ = adapter.fetch_adjust_factors("600000.SH", START, END)
        calendar, _ = adapter.fetch_calendar(date(2024, 1, 2), END)

    assert len(factors) == 1
    assert factors[0].ex_dividend_date == date(2024, 6, 13)
    assert factors[0].adjust_factor == Decimal("1.15")
    assert calendar.open_days() == (
        date(2024, 1, 2),
        date(2024, 1, 3),
        date(2024, 1, 4),
        date(2024, 1, 5),
    )

    # Empty factor payload (e.g. ETF with no dividend history) returns empty tuple cleanly.
    empty_state = BaostockState(factors=[])
    with FakeBaostockServer(empty_state) as empty_server:
        empty_factors, _ = baostock_for(empty_server).fetch_adjust_factors("159915.SZ", START, END)
    assert empty_factors == ()


def test_baostock_five_minute_extension() -> None:
    state = BaostockState(
        intraday=[
            ["2024-01-02", "20240102093500000", "12.10", "12.20", "12.05", "12.15", "5000", "60000"]
        ]
    )
    with FakeBaostockServer(state) as server:
        adapter = baostock_for(server)
        bars, _ = adapter.fetch_5m_bars("600000.SH", START, END)

    assert len(bars) == 1
    assert bars[0].bar_end_at == datetime(2024, 1, 2, 9, 35, tzinfo=SHANGHAI_TZ)
    assert bars[0].volume == Decimal(5000)
    assert bars[0].amount == Decimal(60000)


# ---------------------------------------------------------------------------
# Sina JSONP
# ---------------------------------------------------------------------------


def sina_payload(rows: Sequence[Mapping[str, str]]) -> bytes:
    return ("var _data=" + json.dumps(rows)).encode("utf-8")


def test_sina_daily_parses_exact_decimals_without_amount() -> None:
    payload = sina_payload(
        [
            {
                "day": "2024-01-02",
                "open": "73.200",
                "high": "73.930",
                "low": "72.020",
                "close": "72.200",
                "volume": "34075815",
            },
            {
                "day": "2024-01-10",
                "open": "72.000",
                "high": "72.500",
                "low": "71.000",
                "close": "71.500",
                "volume": "100",
            },
        ]
    )
    seen: list[str] = []
    adapter = SinaDailyAdapter(clock=fixed_clock, http_get=http_bytes(payload, seen))
    bars, raw = adapter.fetch_daily_bars("600000.SH", START, END)

    assert raw == payload
    assert len(bars) == 1
    bar = bars[0]
    assert bar.provider == "akshare_sina"
    assert bar.open == Decimal("73.200")
    assert bar.close == Decimal("72.200")
    assert bar.volume == Decimal("34075815")
    assert bar.amount is None
    assert bar.market_at == datetime(2024, 1, 2, 15, 0, tzinfo=SHANGHAI_TZ)
    assert "scale=240" in seen[0]
    assert "symbol=sh600000" in seen[0]


def test_sina_five_minute_uses_scale_five() -> None:
    payload = sina_payload(
        [
            {
                "day": "2024-01-02 09:35:00",
                "open": "10.00",
                "high": "10.10",
                "low": "9.95",
                "close": "10.05",
                "volume": "1234",
            }
        ]
    )
    seen: list[str] = []
    adapter = SinaDailyAdapter(clock=fixed_clock, http_get=http_bytes(payload, seen))
    bars, _ = adapter.fetch_5m_bars("600000.SH", START, END)

    assert len(bars) == 1
    assert bars[0].bar_end_at == datetime(2024, 1, 2, 9, 35, tzinfo=SHANGHAI_TZ)
    assert bars[0].amount is None
    assert "scale=5" in seen[0]


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (http_error(429, "Too Many"), "RATE_LIMIT"),
        (http_error(403, "Forbidden"), "RATE_LIMIT"),
        (TimeoutError("slow"), "TIMEOUT"),
    ],
)
def test_sina_transport_errors_map_to_categories(error: Exception, category: str) -> None:
    adapter = SinaDailyAdapter(http_get=http_raises(error), clock=fixed_clock)
    with pytest.raises(AdapterFetchError) as caught:
        adapter.fetch_daily_bars("600000.SH", START, END)
    assert caught.value.category == category


def test_sina_empty_payload_is_empty_data() -> None:
    adapter = SinaDailyAdapter(http_get=http_bytes(b"var _data=[]"), clock=fixed_clock)
    with pytest.raises(AdapterFetchError) as error:
        adapter.fetch_daily_bars("600000.SH", START, END)
    assert error.value.category == "EMPTY_DATA"


def test_sina_akshare_fetcher_injection_bypasses_http() -> None:
    rows: list[Mapping[str, object]] = [
        {
            "day": "2024-01-02",
            "open": "10.0",
            "high": "10.5",
            "low": "9.9",
            "close": "10.2",
            "volume": "500",
        }
    ]
    adapter = SinaDailyAdapter(
        clock=fixed_clock,
        http_get=forbidden_get,
        akshare_fetcher=lambda symbol: rows if symbol == "sh600000" else [],
    )
    bars, raw = adapter.fetch_daily_bars("600000.SH", START, END)

    assert bars[0].open == Decimal("10.0")
    assert raw.startswith(b"[")


# ---------------------------------------------------------------------------
# Tencent
# ---------------------------------------------------------------------------


def tencent_quote_line(market: str, code: str, fields: Mapping[int, str]) -> str:
    parts = [""] * 40
    parts[1] = "浦发银行"
    parts[2] = code
    for index, value in fields.items():
        parts[index] = value
    return f'v_{market}{code}="' + "~".join(parts) + '";\n'


def test_tencent_snapshot_parses_gbk_lots_and_exact_amount() -> None:
    text = tencent_quote_line(
        "sh",
        "600000",
        {
            3: "10.00",
            4: "9.80",
            5: "9.90",
            6: "1234",
            9: "9.95",
            19: "10.05",
            30: "20240102150000",
            33: "10.50",
            34: "9.70",
            35: "10.00/1234/1234000",
            37: "999.99",
        },
    )
    adapter = TencentQuoteAdapter(clock=fixed_clock, http_get=http_bytes(text.encode("gbk")))
    snapshots, raw = adapter.fetch_snapshots(["600000.SH"])

    assert b"v_sh600000" in raw
    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert snapshot.symbol == "600000.SH"
    assert snapshot.name == "浦发银行"
    assert snapshot.last_price == Decimal("10.00")
    assert snapshot.volume == Decimal(123400)
    assert snapshot.amount == Decimal("1234000")
    assert snapshot.bid1_price == Decimal("9.95")
    assert snapshot.ask1_price == Decimal("10.05")
    assert snapshot.high == Decimal("10.50")
    assert snapshot.low == Decimal("9.70")
    assert snapshot.quote_at == datetime(2024, 1, 2, 15, 0, tzinfo=SHANGHAI_TZ)


def test_tencent_snapshot_amount_falls_back_to_wan_field() -> None:
    text = tencent_quote_line(
        "sz",
        "000001",
        {3: "12.00", 6: "10", 30: "20240102150000", 35: "", 37: "999.99"},
    )
    adapter = TencentQuoteAdapter(clock=fixed_clock, http_get=http_bytes(text.encode("gbk")))
    snapshots, _ = adapter.fetch_snapshots(["000001.SZ"])

    assert snapshots[0].amount == Decimal("9999900.00")
    assert snapshots[0].volume == Decimal(1000)


def test_tencent_snapshot_preserves_requested_order_and_rejects_gaps() -> None:
    text = tencent_quote_line("sh", "600000", {3: "10", 30: "20240102150000"}) + tencent_quote_line(
        "sz", "000001", {3: "12", 30: "20240102150000"}
    )
    adapter = TencentQuoteAdapter(clock=fixed_clock, http_get=http_bytes(text.encode("gbk")))
    snapshots, _ = adapter.fetch_snapshots(["000001.SZ", "600000.SH"])
    assert [item.symbol for item in snapshots] == ["000001.SZ", "600000.SH"]

    with pytest.raises(AdapterFetchError) as error:
        adapter.fetch_snapshots(["600519.SH"])
    assert error.value.category == "EMPTY_DATA"


def test_tencent_daily_kline_lots_to_shares_and_amount_omitted() -> None:
    payload = json.dumps(
        {
            "code": 0,
            "data": {
                "sh600000": {
                    "day": [
                        ["2024-01-02", "10.00", "10.50", "10.60", "9.90", "1234"],
                        ["2024-01-10", "10.50", "10.60", "10.70", "10.40", "10"],
                    ]
                }
            },
        }
    ).encode()
    adapter = TencentDailyAdapter(clock=fixed_clock, http_get=http_bytes(payload))
    bars, raw = adapter.fetch_daily_bars("600000.SH", START, END)

    assert raw == payload
    assert len(bars) == 1
    bar = bars[0]
    assert bar.provider == "tencent_kline"
    assert bar.open == Decimal("10.00")
    assert bar.close == Decimal("10.50")
    assert bar.high == Decimal("10.60")
    assert bar.low == Decimal("9.90")
    assert bar.volume == Decimal(123400)
    assert bar.amount is None
    assert bar.quality_note == ("Tencent kline volume normalized from lots (x100); amount omitted")


# ---------------------------------------------------------------------------
# Official calendar
# ---------------------------------------------------------------------------


def szse_month(rows: Mapping[str, str]) -> bytes:
    return json.dumps(
        {"data": [{"jyrq": day, "jybz": flag} for day, flag in rows.items()]}
    ).encode()


def test_szse_calendar_assembles_months_and_holidays_without_weekday_inference() -> None:
    responses = {
        "month=2024-12": szse_month({"2024-12-30": "1", "2024-12-31": "1"}),
        "month=2025-01": szse_month({"2025-01-01": "0", "2025-01-02": "1"}),
    }
    adapter = OfficialCalendarAdapter(clock=fixed_clock, http_get=http_by_url(responses))
    calendar, raw = adapter.fetch_calendar(date(2024, 12, 30), date(2025, 1, 2))

    assert raw == responses["month=2024-12"] + responses["month=2025-01"]
    assert [item.day for item in calendar.days] == [
        date(2024, 12, 30),
        date(2024, 12, 31),
        date(2025, 1, 1),
        date(2025, 1, 2),
    ]
    assert calendar.days[2].status == "CLOSED"
    assert calendar.open_days() == (
        date(2024, 12, 30),
        date(2024, 12, 31),
        date(2025, 1, 2),
    )
    assert all(item.provider == "szse_calendar" for item in calendar.days)


class FallbackCalendar:
    def __init__(self) -> None:
        self.calls = 0

    def fetch_calendar(self, start_date: date, end_date: date) -> tuple[FeedTradingCalendar, bytes]:
        self.calls += 1
        days: list[FeedCalendarDay] = []
        for offset in range((end_date - start_date).days + 1):
            days.append(
                FeedCalendarDay(
                    day=start_date + timedelta(days=offset),
                    status="OPEN",
                    provider="baostock",
                    source_locator="baostock:test",
                    fetched_at=FETCHED,
                )
            )
        return (
            FeedTradingCalendar(venue="CN_A", start=start_date, end=end_date, days=tuple(days)),
            b"fallback-raw",
        )


def test_szse_failure_falls_back_to_authoritative_baostock() -> None:
    fallback = FallbackCalendar()
    error = http_error(500, "Boom")
    adapter = OfficialCalendarAdapter(
        clock=fixed_clock, http_get=http_raises(error), baostock=fallback
    )
    calendar, raw = adapter.fetch_calendar(START, END)

    assert fallback.calls == 1
    assert raw == b"fallback-raw"
    assert all(item.provider == "baostock" for item in calendar.days)
    assert calendar.open_days() == (START, date(2024, 1, 3), date(2024, 1, 4), END)


def test_szse_partial_coverage_is_filled_by_fallback() -> None:
    responses = {"month=2024-01": szse_month({"2024-01-02": "1"})}
    fallback = FallbackCalendar()
    adapter = OfficialCalendarAdapter(
        clock=fixed_clock,
        http_get=http_by_url(responses, error=AssertionError()),
        baostock=fallback,
    )
    calendar, _ = adapter.fetch_calendar(START, date(2024, 1, 3))

    assert fallback.calls == 1
    assert calendar.days[0].provider == "szse_calendar"
    assert calendar.days[1].provider == "baostock"


def test_szse_missing_coverage_without_fallback_is_rejected() -> None:
    responses = {"month=2024-01": szse_month({"2024-01-02": "1"})}
    adapter = OfficialCalendarAdapter(
        clock=fixed_clock, http_get=http_by_url(responses, error=AssertionError())
    )
    with pytest.raises(AdapterFetchError) as error:
        adapter.fetch_calendar(START, END)

    assert error.value.category == "EMPTY_DATA"
    assert "weekday inference" in str(error.value)


# ---------------------------------------------------------------------------
# QuantSonar candidate
# ---------------------------------------------------------------------------


def test_quantsonar_candidate_stub_is_explicit() -> None:
    assert QUANTSONAR_CANDIDATE.provider == "quantsonar_candidate"
    assert QUANTSONAR_CANDIDATE.status == "CANDIDATE"
    adapter = QuantSonarCandidateAdapter()
    assert adapter.descriptor is QUANTSONAR_CANDIDATE
    with pytest.raises(AdapterFetchError) as error:
        adapter.fetch_daily_bars("600000.SH", START, END)

    assert error.value.provider == "quantsonar_candidate"
    assert error.value.category == "NOT_FOUND"


def test_provider_labels_are_stable() -> None:
    assert TdxLocalAdapter(Path("does-not-exist")).provider == "tdx_local"
    assert BaostockAdapter().provider == "baostock"
    assert SinaDailyAdapter().provider == "akshare_sina"
    assert TencentQuoteAdapter().provider == "tencent_quote"
    assert TencentDailyAdapter().provider == "tencent_kline"
    assert OfficialCalendarAdapter().provider == "szse_calendar"
    assert QuantSonarCandidateAdapter.provider == "quantsonar_candidate"


def test_r1_fixes_tencent_rejects_qfqday_and_baostock_raises_empty_data() -> None:
    # P1-4: TencentDailyAdapter must NEVER label qfqday as UNADJUSTED.
    qfq_only = json.dumps(
        {"data": {"sz002594": {"qfqday": [["2024-01-02", "10", "11", "12", "9", "100"]]}}}
    ).encode()
    tx = TencentDailyAdapter(clock=fixed_clock, http_get=lambda _u, _h, _t: qfq_only)
    with pytest.raises(AdapterFetchError) as tx_err:
        tx.fetch_daily_bars("002594.SZ", START, END)
    assert tx_err.value.category == "EMPTY_DATA"

    # P1-5: BaostockAdapter raises EMPTY_DATA when 0 daily/5m bars match.
    with FakeBaostockServer(BaostockState(daily=[], intraday=[])) as server:
        bs = baostock_for(server)
        with pytest.raises(AdapterFetchError) as daily_err:
            bs.fetch_daily_bars("899050.BJ", START, END)
        assert daily_err.value.category == "EMPTY_DATA"
        with pytest.raises(AdapterFetchError) as m5_err:
            bs.fetch_5m_bars("899050.BJ", START, END)
        assert m5_err.value.category == "EMPTY_DATA"


def test_r1_fixes_calendar_strict_flag_network_fallback_sina_datalen_and_bj_92() -> None:
    from trading_system.de.market_feed_contracts import parse_symbol

    # P3-1: 92xxxx plain code resolves to BJ.
    assert parse_symbol("920001").canonical == "920001.BJ"

    # P2-2: unknown jybz raises PARSE_ERROR (and triggers Baostock fallback when present).
    bad_month = szse_month({"2024-01-02": "X"})
    cal_no_fb = OfficialCalendarAdapter(clock=fixed_clock, http_get=lambda _u, _h, _t: bad_month)
    with pytest.raises(AdapterFetchError) as parse_err:
        cal_no_fb.fetch_calendar(START, START)
    assert isinstance(parse_err.value.__cause__, AdapterFetchError)
    assert parse_err.value.__cause__.category == "PARSE_ERROR"

    # P2-2: mid-read ConnectionResetError wraps to NETWORK and triggers fallback.
    def _boom(_u: str, _h: dict[str, str], _t: float) -> bytes:
        raise ConnectionResetError("connection dropped mid-body")

    fallback = FallbackCalendar()
    cal_fb = OfficialCalendarAdapter(clock=fixed_clock, http_get=_boom, baostock=fallback)
    cal_res, _ = cal_fb.fetch_calendar(START, START)
    assert fallback.calls == 1
    assert cal_res.days[0].status == "OPEN"

    # P2-1: Sina datalen scales from clock today and 48 bars/day for 5m.
    seen_urls: list[str] = []

    def _capture(url: str, _h: dict[str, str], _t: float) -> bytes:
        seen_urls.append(url)
        row = '{"day":"2024-01-02","open":"10","high":"11","low":"9","close":"10","volume":"100"}'
        return f"var _data=([{row}]);".encode()

    sina = SinaDailyAdapter(
        clock=lambda: datetime(2024, 10, 1, 16, 0, tzinfo=SHANGHAI_TZ), http_get=_capture
    )
    sina.fetch_daily_bars("002594.SZ", date(2024, 1, 2), date(2024, 1, 5))
    assert "datalen=334" in seen_urls[0]
    assert sina._datalen(date(2024, 9, 25), date(2024, 10, 1), scale=5) >= 336
