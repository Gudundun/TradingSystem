"""Offline unit tests for the zero-dependency TDX 7709 auto-sync engine.

Every test is fully offline: socket tests use an ephemeral 127.0.0.1 loopback
server and all files live under pytest's ``tmp_path``. Nothing touches
``D:\\new_tdx`` or public quote hosts.
"""

from __future__ import annotations

import json
import logging
import socket
import struct
import threading
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from trading_system.de.market_feed.tdx_auto_sync import (
    DEFAULT_TDX_HOSTS,
    HELLO_1,
    HELLO_2,
    ScaleVerificationError,
    Tdx7709Client,
    TdxDayRecord,
    TdxFetchedBar,
    TdxHost,
    TdxProtocolError,
    TdxSyncError,
    UnsafeMirrorPathError,
    _decode_tdx_float,
    append_day_file_atomic,
    bootstrap_mirror,
    build_daily_bars_request,
    expected_day_scale,
    is_index_symbol,
    main,
    parse_connect_cfg_hosts,
    parse_daily_bars_response,
    probe_remote_latest_date,
    read_day_records,
    read_last_day_record,
    select_sync_targets,
    sync_tdx_mirror,
    verify_scale_and_pack_new_bars,
)
from trading_system.de.market_feed.tdx_local import TdxLocalAdapter

BarSpec = tuple[int, float, float, float, float, float, float]
DayRow = tuple[int, int, int, int, int, float, int]


def encode_price_diff(value: int) -> bytes:
    """Inverse of the TDX signed variable-length price difference encoding."""
    negative = value < 0
    magnitude = -value if negative else value
    first = magnitude & 0x3F
    rest = magnitude >> 6
    first_byte = first | (0x40 if negative else 0)
    out = bytearray()
    if rest:
        out.append(first_byte | 0x80)
        while rest:
            chunk = rest & 0x7F
            rest >>= 7
            out.append(chunk | (0x80 if rest else 0))
    else:
        out.append(first_byte)
    return bytes(out)


def build_bars_body(
    rows: Sequence[BarSpec],
    *,
    is_index: bool = False,
    breadth: tuple[int, int] = (0, 0),
) -> bytes:
    """Build a ``0x052d`` response body from ``(date, o, h, l, c, lots, amount)``."""
    body = bytearray(struct.pack("<H", len(rows)))
    pre_diff_base = 0
    for date_int, open_p, high_p, low_p, close_p, vol_lots, amount in rows:
        open_raw = round(open_p * 1000)
        high_raw = round(high_p * 1000)
        low_raw = round(low_p * 1000)
        close_raw = round(close_p * 1000)
        body.extend(struct.pack("<I", date_int))
        diffs = (
            open_raw - pre_diff_base,
            close_raw - open_raw,
            high_raw - open_raw,
            low_raw - open_raw,
        )
        for diff in diffs:
            body.extend(encode_price_diff(diff))
        body.extend(struct.pack("<f", vol_lots))
        body.extend(struct.pack("<f", amount))
        if is_index:
            body.extend(struct.pack("<HH", breadth[0], breadth[1]))
        pre_diff_base = close_raw
    return bytes(body)


def make_frame(body: bytes, *, compress: bool = False) -> bytes:
    if compress:
        payload = zlib.compress(body)
        zipsize = len(payload)
        unzipsize = len(body)
    else:
        payload = body
        zipsize = len(body)
        unzipsize = len(body)
    header = struct.pack("<IIIHH", 0, 0, 0, zipsize, unzipsize)
    return header + payload


def _recv_exact(conn: socket.socket, size: int) -> bytes | None:
    chunks = bytearray()
    while len(chunks) < size:
        try:
            chunk = conn.recv(size - len(chunks))
        except OSError:
            return None
        if not chunk:
            return None
        chunks.extend(chunk)
    return bytes(chunks)


class FakeTdxServer:
    """Minimal loopback 7709 server: 2 handshakes + 38-byte bar requests."""

    def __init__(self, responder: Callable[[bytes], bytes], *, compress: bool = False) -> None:
        self.responder = responder
        self.compress = compress
        self.received: list[bytes] = []
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(5)
        self.port = int(self._listener.getsockname()[1])
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> FakeTdxServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        self._listener.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(3.0)
            try:
                for _ in range(2):
                    hello = _recv_exact(conn, len(HELLO_1))
                    if hello is None:
                        return
                    self.received.append(hello)
                    conn.sendall(make_frame(b"\x01\x00", compress=False))
                while True:
                    request = _recv_exact(conn, 38)
                    if request is None:
                        return
                    self.received.append(request)
                    body = self.responder(request)
                    conn.sendall(make_frame(body, compress=self.compress))
            except OSError:
                return


@dataclass
class FakeClientBehavior:
    handler: Callable[[int, str, int, int], list[TdxFetchedBar]]
    fail_connect: bool = False
    fail_fetch_codes: set[str] = field(default_factory=set)
    fetch_calls: list[tuple[int, str, int, int]] = field(default_factory=list)
    connect_calls: int = 0


class FakeTdxClient:
    """In-memory client satisfying the sync engine's ``TdxClientLike`` protocol."""

    def __init__(self, host: str, port: int, timeout: float, behavior: FakeClientBehavior) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.behavior = behavior
        self.connected = False
        self.closed = False

    def connect(self) -> None:
        self.behavior.connect_calls += 1
        if self.behavior.fail_connect:
            raise ConnectionError(f"connect refused: {self.host}:{self.port}")
        self.connected = True

    def close(self) -> None:
        self.closed = True
        self.connected = False

    def fetch_daily_bars(
        self, market: int, code: str, start: int = 0, count: int = 10
    ) -> list[TdxFetchedBar]:
        self.behavior.fetch_calls.append((market, code, start, count))
        if code in self.behavior.fail_fetch_codes:
            raise ConnectionError(f"reset by peer for {code} on {self.host}")
        if not self.connected:
            raise ConnectionError("not connected")
        return self.behavior.handler(market, code, start, count)


def make_factory(
    behavior_by_host: dict[str, FakeClientBehavior],
) -> tuple[Callable[[str, int, float], FakeTdxClient], list[tuple[str, int, float]]]:
    created: list[tuple[str, int, float]] = []

    def factory(host: str, port: int, timeout: float) -> FakeTdxClient:
        created.append((host, port, timeout))
        behavior = behavior_by_host.get(host)
        if behavior is None:
            raise ConnectionError(f"unknown host {host}")
        return FakeTdxClient(host, port, timeout, behavior)

    return factory, created


def write_day(path: Path, rows: Sequence[DayRow]) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = b"".join(
        struct.pack("<IIIIIfII", day_int, open_i, high_i, low_i, close_i, amount, vol, 0)
        for day_int, open_i, high_i, low_i, close_i, amount, vol in rows
    )
    path.write_bytes(payload)
    return payload


def make_bar(
    date_int: int,
    close: float,
    *,
    open_price: float | None = None,
    vol_lots: float = 1000.0,
    amount: float = 1_000_000.0,
) -> TdxFetchedBar:
    open_value = open_price if open_price is not None else close
    high = max(open_value, close) + 0.01
    low = max(0.001, min(open_value, close) - 0.01)
    return TdxFetchedBar(
        date_int=date_int,
        open=open_value,
        high=high,
        low=low,
        close=close,
        vol_lots=vol_lots,
        amount=amount,
    )


def _make_mirror_with_index(mirror: Path, day_int: int) -> None:
    (mirror / "vipdoc" / "sz" / "lday").mkdir(parents=True, exist_ok=True)
    write_day(
        mirror / "vipdoc" / "sh" / "lday" / "sh000300.day",
        [(day_int, 398907, 400747, 398425, 398746, 340187742208.0, 136986610)],
    )


# ---------------------------------------------------------------------------
# connect.cfg parsing
# ---------------------------------------------------------------------------


def test_parse_connect_cfg_hosts_orders_primary_and_filters_invalid(tmp_path: Path) -> None:
    cfg = tmp_path / "connect.cfg"
    text = (
        "[USER]\r\nUserName=ignored\r\n\r\n"
        "[HQHOST]\r\nHostNum=4\r\nPrimaryHost=02\r\n\r\n"
        "; comment\r\n"
        "HostName01=深圳主站1\r\nIPAddress01=110.41.147.114\r\nPort01=7709\r\n\r\n"
        "HostName02=上海主站2\r\nIPAddress02=110.41.2.72\r\nPort02=7709\r\n\r\n"
        "HostName03=坏节点\r\nIPAddress03=not an ip!\r\nPort03=7709\r\n\r\n"
        "HostName04=缺端口\r\nIPAddress04=101.33.225.16\r\nPort04=bad\r\n"
    )
    cfg.write_bytes(text.encode("gbk"))
    hosts = parse_connect_cfg_hosts(cfg)
    assert [(h.host, h.port) for h in hosts] == [
        ("110.41.2.72", 7709),
        ("110.41.147.114", 7709),
    ]
    assert hosts[0].name == "上海主站2"


def test_parse_connect_cfg_hosts_missing_file_uses_defaults(tmp_path: Path) -> None:
    hosts = parse_connect_cfg_hosts(tmp_path / "missing.cfg")
    assert hosts == list(DEFAULT_TDX_HOSTS)
    assert hosts
    assert all(h.port == 7709 for h in hosts)


def test_parse_connect_cfg_hosts_utf8_dedup_and_missing_primary(tmp_path: Path) -> None:
    cfg = tmp_path / "connect.cfg"
    cfg.write_text(
        "[hqhost]\nPrimaryHost=99\n"
        "IPAddress01=10.0.0.1\nPort01=7709\n"
        "IPAddress02=10.0.0.1\nPort02=7709\n"
        "IPAddress03=10.0.0.2\nPort03=7710\n"
        "[OTHER]\nIPAddress04=10.0.0.3\n",
        encoding="utf-8",
    )
    hosts = parse_connect_cfg_hosts(cfg)
    assert [(h.host, h.port) for h in hosts] == [("10.0.0.1", 7709), ("10.0.0.2", 7710)]


# ---------------------------------------------------------------------------
# 7709 protocol: handshake, request, response parsing
# ---------------------------------------------------------------------------


def test_hello_packets_only_two_and_request_through_loopback() -> None:
    body = build_bars_body([(20261222, 17.78, 18.48, 17.77, 18.42, 251306.0, 458899232.0)])

    def responder(request: bytes) -> bytes:
        values = struct.unpack("<HIHHHH6sHHHHIIH", request)
        assert values[4] == 0x052D
        assert values[5] == 1
        assert values[6] == b"603659"
        assert values[7] == 9
        return body

    with FakeTdxServer(responder) as server:
        with Tdx7709Client("127.0.0.1", server.port, timeout=3.0) as client:
            bars = client.fetch_daily_bars(1, "603659", 0, 5)
    assert server.received[:2] == [HELLO_1, HELLO_2]
    assert not any(pkt.startswith(bytes.fromhex("0c031899")) for pkt in server.received)
    assert len(server.received) == 3
    assert len(server.received[2]) == 38
    assert len(bars) == 1
    assert bars[0].close == pytest.approx(18.42)


def test_build_daily_bars_request_layout() -> None:
    pkg = build_daily_bars_request(1, "000300", start=0, count=3)
    assert len(pkg) == 38
    assert pkg[0:2] == bytes.fromhex("0c01")
    assert pkg[2:6] == bytes.fromhex("08640101")
    assert pkg[6:8] == bytes.fromhex("1c00")
    assert pkg[8:10] == bytes.fromhex("1c00")
    assert pkg[10:12] == bytes.fromhex("2d05")
    assert pkg[12:14] == struct.pack("<H", 1)
    assert pkg[14:20] == b"000300"
    assert pkg[20:22] == struct.pack("<H", 9)
    assert pkg[22:24] == struct.pack("<H", 1)
    assert pkg[24:26] == struct.pack("<H", 0)
    assert pkg[26:28] == struct.pack("<H", 3)
    assert pkg[28:38] == b"\x00" * 10
    with pytest.raises(ValueError):
        build_daily_bars_request(2, "000300")
    with pytest.raises(ValueError):
        build_daily_bars_request(1, "00030")
    with pytest.raises(ValueError):
        build_daily_bars_request(1, "000300", count=0)
    with pytest.raises(ValueError):
        build_daily_bars_request(1, "000300", count=801)


@pytest.mark.parametrize("compress", [False, True])
def test_recv_frame_compressed_and_uncompressed(compress: bool) -> None:
    rows: list[BarSpec] = [
        (20261221, 3989.07, 4007.47, 3984.25, 3987.46, 1369866.0, 340187742208.0),
        (20261222, 3987.46, 4010.0, 3980.0, 3990.0, 1400000.0, 350000000000.0),
    ]
    body = build_bars_body(rows, is_index=True, breadth=(120, 170))

    def responder(request: bytes) -> bytes:
        del request
        return body

    with FakeTdxServer(responder, compress=compress) as server:
        with Tdx7709Client("127.0.0.1", server.port, timeout=3.0) as client:
            bars = client.fetch_daily_bars(1, "000300", 0, 2)
    assert len(bars) == 2
    assert bars[0].date_int == 20261221
    assert bars[0].open == pytest.approx(3989.07)
    assert bars[0].close == pytest.approx(3987.46)
    assert bars[0].vol_lots == pytest.approx(1369866.0)
    assert bars[0].amount == pytest.approx(340187742208.0, rel=1e-6)
    assert bars[0].up_count == 120
    assert bars[0].down_count == 170
    assert bars[1].close == pytest.approx(3990.0)


def test_decode_tdx_float_matches_ieee_float32_and_zero() -> None:
    assert _decode_tdx_float(0) == 0.0
    assert _decode_tdx_float(0x48AD81A0) == pytest.approx(355341.0)
    assert _decode_tdx_float(0x4D98D616) == pytest.approx(320520896.0, rel=1e-6)
    assert _decode_tdx_float(0x529E698A) == pytest.approx(340187742208.0, rel=1e-6)
    for raw in (0x3F800000, 0x40000000, 0x3F000000, 0x42F6E979, 0x4EACA6E8):
        expected = struct.unpack("<f", struct.pack("<I", raw))[0]
        assert _decode_tdx_float(raw) == pytest.approx(expected)
    with pytest.raises(ValueError):
        _decode_tdx_float(-1)
    with pytest.raises(ValueError):
        _decode_tdx_float(0x80000000)


def test_parse_daily_bars_stock_and_index_breadth() -> None:
    stock_rows: list[BarSpec] = [(20261221, 17.78, 18.48, 17.77, 18.42, 251306.0, 458899232.0)]
    stock_body = build_bars_body(stock_rows, is_index=False)
    stock = parse_daily_bars_response(stock_body, market=1, code="603659")
    assert len(stock) == 1
    assert stock[0].up_count is None
    assert stock[0].down_count is None
    assert stock[0].vol_lots == pytest.approx(251306.0)
    assert stock[0].amount == pytest.approx(458899232.0)
    assert (stock[0].open, stock[0].high, stock[0].low, stock[0].close) == pytest.approx(
        (17.78, 18.48, 17.77, 18.42)
    )
    index_rows: list[BarSpec] = [
        (20261221, 3989.07, 4007.47, 3984.25, 3987.46, 1369866.0, 340187742208.0)
    ]
    index_body = build_bars_body(index_rows, is_index=True, breadth=(123, 456))
    index_bars = parse_daily_bars_response(index_body, market=1, code="000300")
    assert index_bars[0].up_count == 123
    assert index_bars[0].down_count == 456


def test_parse_daily_bars_rejects_trailing_and_truncated_bytes() -> None:
    body = build_bars_body([(20261221, 17.78, 18.48, 17.77, 18.42, 251306.0, 458899232.0)])
    with pytest.raises(TdxProtocolError):
        parse_daily_bars_response(body + b"\x00", market=1, code="603659")
    with pytest.raises(TdxProtocolError):
        parse_daily_bars_response(body[:-1], market=1, code="603659")
    with pytest.raises(TdxProtocolError):
        parse_daily_bars_response(b"\x00", market=1, code="603659")
    with pytest.raises(TdxProtocolError):
        parse_daily_bars_response(struct.pack("<H", 5000) + b"\x00" * 8, market=1, code="603659")


def test_parse_daily_bars_rejects_index_missing_breadth() -> None:
    body = build_bars_body(
        [(20261221, 3989.07, 4007.47, 3984.25, 3987.46, 1369866.0, 340187742208.0)],
        is_index=False,
    )
    with pytest.raises(TdxProtocolError):
        parse_daily_bars_response(body, market=1, code="000300")


@pytest.mark.parametrize(
    ("market", "code", "scale", "index_flag"),
    [
        (1, "000300", 100, True),
        (1, "880001", 100, True),
        (1, "881001", 100, True),
        (1, "999999", 100, True),
        (1, "603659", 100, False),
        (1, "515880", 1000, False),
        (1, "510300", 1000, False),
        (0, "399001", 100, True),
        (0, "002384", 100, False),
        (0, "159915", 1000, False),
        (0, "161725", 1000, False),
        (0, "184688", 1000, False),
    ],
)
def test_expected_scale_and_is_index_symbol(
    market: int, code: str, scale: int, index_flag: bool
) -> None:
    assert expected_day_scale(market, code) == scale
    assert is_index_symbol(market, code) is index_flag


def test_expected_scale_rejects_invalid_market() -> None:
    with pytest.raises(ValueError):
        expected_day_scale(2, "000300")
    with pytest.raises(ValueError):
        is_index_symbol(1, "300")


# ---------------------------------------------------------------------------
# T-1 scale verification, packing, atomic append, adapter consistency
# ---------------------------------------------------------------------------


def test_verify_scale_pack_stock_scale100_and_lots_to_shares() -> None:
    existing = TdxDayRecord(
        date_int=20261221,
        open_raw=1778,
        high_raw=1848,
        low_raw=1777,
        close_raw=1842,
        amount=458899232.0,
        vol_shares=25130600,
        reserved=0,
    )
    fetched = [
        TdxFetchedBar(20261221, 17.78, 18.48, 17.77, 18.42, 251306.0, 458899232.0),
        TdxFetchedBar(20261222, 18.42, 18.60, 18.30, 18.50, 200000.0, 370000000.0),
        TdxFetchedBar(20261222, 18.42, 18.60, 18.30, 18.50, 200000.0, 370000000.0),
    ]
    new_bytes, applied_scale, count = verify_scale_and_pack_new_bars(
        existing, fetched, expected_scale=100
    )
    assert applied_scale == 100
    assert count == 1
    assert len(new_bytes) == 32
    values = struct.unpack("<IIIIIfII", new_bytes)
    assert values[0] == 20261222
    assert values[1:5] == (1842, 1860, 1830, 1850)
    assert values[5] == pytest.approx(370000000.0)
    assert values[6] == 20000000
    assert values[7] == 0


def test_verify_scale_pack_etf_scale1000() -> None:
    existing = TdxDayRecord(20261221, 419, 427, 418, 423, 1448309760.0, 3422573824, 0)
    fetched = [
        TdxFetchedBar(20261221, 0.419, 0.427, 0.418, 0.423, 34225738.0, 1448309760.0),
        TdxFetchedBar(20261222, 0.423, 0.435, 0.420, 0.431, 1000000.0, 431000000.0),
    ]
    new_bytes, applied_scale, count = verify_scale_and_pack_new_bars(
        existing, fetched, expected_scale=1000
    )
    assert applied_scale == 1000
    assert count == 1
    values = struct.unpack("<IIIIIfII", new_bytes)
    assert values[1:5] == (423, 435, 420, 431)
    assert values[6] == 100000000


def test_verify_scale_rejects_unmatched_scale_and_logs_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    existing = TdxDayRecord(20261221, 1778, 1848, 1777, 1842, 458899232.0, 25130600, 0)
    mismatched = [
        TdxFetchedBar(20261221, 99.99, 100.0, 99.0, 99.99, 100.0, 100000.0),
        TdxFetchedBar(20261222, 18.42, 18.60, 18.30, 18.50, 200000.0, 370000000.0),
    ]
    with pytest.raises(ScaleVerificationError):
        verify_scale_and_pack_new_bars(existing, mismatched, expected_scale=100)
    fetched = [
        TdxFetchedBar(20261221, 17.78, 18.48, 17.77, 18.42, 251306.0, 458899232.0),
        TdxFetchedBar(20261222, 18.42, 18.60, 18.30, 18.50, 200000.0, 370000000.0),
    ]
    with caplog.at_level(logging.WARNING, logger="trading_system.de.market_feed.tdx_auto_sync"):
        new_bytes, applied_scale, count = verify_scale_and_pack_new_bars(
            existing, fetched, expected_scale=1000
        )
    assert applied_scale == 100
    assert count == 1
    values = struct.unpack("<IIIIIfII", new_bytes)
    assert values[4] == 1850
    assert "differs from expected" in caplog.text


def test_verify_scale_no_overlap_raises_no_overlap_skipped() -> None:
    existing = TdxDayRecord(20261221, 1778, 1848, 1777, 1842, 1.0, 1, 0)
    fetched = [TdxFetchedBar(20261222, 18.42, 18.60, 18.30, 18.50, 200000.0, 370000000.0)]
    with pytest.raises(ScaleVerificationError, match="NO_OVERLAP_SKIPPED"):
        verify_scale_and_pack_new_bars(existing, fetched, expected_scale=100)


def test_append_day_file_atomic_preserves_existing_and_rejects_non_monotonic(
    tmp_path: Path,
) -> None:
    day_path = tmp_path / "vipdoc" / "sh" / "lday" / "sh603659.day"
    write_day(
        day_path,
        [
            (20261218, 1804, 1825, 1765, 1778, 1.0, 100),
            (20261221, 1778, 1848, 1777, 1842, 2.0, 200),
        ],
    )
    original = day_path.read_bytes()
    new_record = struct.pack("<IIIIIfII", 20261222, 1842, 1860, 1830, 1850, 3.0, 300, 0)
    append_day_file_atomic(day_path, new_record)
    data = day_path.read_bytes()
    assert data[: len(original)] == original
    assert len(data) == len(original) + 32
    records = read_day_records(day_path)
    assert [r.date_int for r in records] == [20261218, 20261221, 20261222]
    assert read_last_day_record(day_path) == records[-1]
    assert not list(day_path.parent.glob("*.tmp"))
    with pytest.raises(TdxSyncError):
        append_day_file_atomic(day_path, new_record)
    assert day_path.read_bytes() == data
    duplicate_new = new_record + struct.pack(
        "<IIIIIfII", 20261222, 1842, 1860, 1830, 1850, 3.0, 300, 0
    )
    with pytest.raises(TdxSyncError):
        append_day_file_atomic(tmp_path / "fresh.day", duplicate_new)
    with pytest.raises(ValueError):
        append_day_file_atomic(tmp_path / "fresh.day", b"short")


def test_tdx_local_adapter_reads_appended_bars_consistently(tmp_path: Path) -> None:
    mirror = tmp_path / "mirror"
    stock_path = mirror / "vipdoc" / "sh" / "lday" / "sh603659.day"
    write_day(stock_path, [(20261221, 1778, 1848, 1777, 1842, 458899232.0, 25130600)])
    existing = read_last_day_record(stock_path)
    assert existing is not None
    fetched = [
        TdxFetchedBar(20261221, 17.78, 18.48, 17.77, 18.42, 251306.0, 458899232.0),
        TdxFetchedBar(20261222, 18.42, 18.60, 18.30, 18.50, 200000.0, 370000000.0),
    ]
    new_bytes, scale, count = verify_scale_and_pack_new_bars(existing, fetched, expected_scale=100)
    assert (scale, count) == (100, 1)
    append_day_file_atomic(stock_path, new_bytes)
    adapter = TdxLocalAdapter(mirror)
    bars, raw = adapter.fetch_daily_bars("603659.SH", date(2026, 12, 21), date(2026, 12, 22))
    assert len(bars) == 2
    assert bars[-1].trade_date == date(2026, 12, 22)
    assert bars[-1].open == Decimal("18.42")
    assert bars[-1].close == Decimal("18.50")
    assert bars[-1].volume == Decimal("20000000")
    assert bars[-1].amount == Decimal("370000000.00")
    assert len(raw) == 64

    etf_path = mirror / "vipdoc" / "sh" / "lday" / "sh515880.day"
    write_day(etf_path, [(20261221, 419, 427, 418, 423, 1448309760.0, 3422573824)])
    etf_existing = read_last_day_record(etf_path)
    assert etf_existing is not None
    etf_fetched = [
        TdxFetchedBar(20261221, 0.419, 0.427, 0.418, 0.423, 34225738.0, 1448309760.0),
        TdxFetchedBar(20261222, 0.423, 0.435, 0.420, 0.431, 1000000.0, 431000000.0),
    ]
    etf_bytes, etf_scale, etf_count = verify_scale_and_pack_new_bars(
        etf_existing, etf_fetched, expected_scale=1000
    )
    assert (etf_scale, etf_count) == (1000, 1)
    append_day_file_atomic(etf_path, etf_bytes)
    etf_bars, _ = adapter.fetch_daily_bars("515880.SH", date(2026, 12, 22), date(2026, 12, 22))
    assert len(etf_bars) == 1
    assert etf_bars[0].close == Decimal("0.431")
    assert etf_bars[0].instrument_type == "ETF"
    assert etf_bars[0].volume == Decimal("100000000")


# ---------------------------------------------------------------------------
# Mirror path guard and bootstrap
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_path",
    [
        Path(r"D:\new_tdx"),
        Path(r"D:\new_tdx\vipdoc"),
        Path(r"D:\work\IDEA_Research\mirror"),
        Path(r"D:\work\TradingSystem-main\data"),
        Path(r"D:\work\TradingSystem_UI_Gemini\data"),
        Path(r"E:\ChatGPT\_Projects\TradingSystem\mirror"),
        Path(r"D:\TradingSystem_Data\..\new_tdx"),
        Path("relative_mirror"),
    ],
)
def test_validate_mirror_dir_guard(tmp_path: Path, bad_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    with pytest.raises(UnsafeMirrorPathError):
        bootstrap_mirror(source, bad_path)


def test_bootstrap_mirror_rejects_overlapping_source_and_mirror(tmp_path: Path) -> None:
    source = tmp_path / "source_tdx"
    source.mkdir()
    with pytest.raises(UnsafeMirrorPathError):
        bootstrap_mirror(source, source / "mirror")
    with pytest.raises(UnsafeMirrorPathError):
        bootstrap_mirror(source, tmp_path)


def test_bootstrap_mirror_copies_readonly_and_preserves_newer_mirror_files(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source_tdx"
    sh_day = source / "vipdoc" / "sh" / "lday" / "sh000300.day"
    sz_day = source / "vipdoc" / "sz" / "lday" / "sz002384.day"
    source_payload_sh = write_day(
        sh_day, [(20261221, 398907, 400747, 398425, 398746, 340187742208.0, 136986610)]
    )
    source_payload_sz = write_day(
        sz_day, [(20261221, 7818, 7923, 7688, 7821, 6083461632.0, 77774216)]
    )
    cfg = source / "connect.cfg"
    cfg.write_bytes("[HQHOST]\r\nIPAddress01=10.0.0.1\r\nPort01=7709\r\n".encode("gbk"))
    meta = source / "T0002" / "hq_cache" / "tdxhy.cfg"
    meta.parent.mkdir(parents=True)
    meta.write_text("meta", encoding="utf-8")
    mirror = tmp_path / "mirror"

    result = bootstrap_mirror(source, mirror)
    assert result["ok"] is True
    assert result["copied_count"] == 4
    assert result["skipped_existing_count"] == 0
    assert result["metadata_copied"] == 2
    assert result["source_tdx_untouched"] is True
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["live_execution_blocked"] is True
    assert (mirror / "vipdoc" / "sh" / "lday" / "sh000300.day").read_bytes() == source_payload_sh
    assert (mirror / "vipdoc" / "sz" / "lday" / "sz002384.day").read_bytes() == source_payload_sz
    assert (mirror / "connect.cfg").is_file()
    assert (mirror / "T0002" / "hq_cache" / "tdxhy.cfg").read_text(encoding="utf-8") == "meta"

    new_record = struct.pack("<IIIIIfII", 20261222, 399000, 401000, 398000, 399500, 1.0, 100, 0)
    mirror_sh = mirror / "vipdoc" / "sh" / "lday" / "sh000300.day"
    append_day_file_atomic(mirror_sh, new_record)
    mirror_bytes = mirror_sh.read_bytes()
    second = bootstrap_mirror(source, mirror)
    assert second["copied_count"] == 0
    assert second["skipped_existing_count"] == 4
    assert mirror_sh.read_bytes() == mirror_bytes
    assert sh_day.read_bytes() == source_payload_sh
    forced = bootstrap_mirror(source, mirror, force_recopy=True)
    assert forced["copied_count"] == 4
    assert mirror_sh.read_bytes() == source_payload_sh


# ---------------------------------------------------------------------------
# Target selection
# ---------------------------------------------------------------------------


def test_select_sync_targets_active_and_core_filters(tmp_path: Path) -> None:
    mirror = tmp_path / "mirror"

    def add(exchange: str, code: str, day_int: int) -> None:
        write_day(
            mirror / "vipdoc" / exchange / "lday" / f"{exchange}{code}.day",
            [(day_int, 100, 101, 99, 100, 1.0, 100)],
        )

    add("sh", "000300", 20261221)
    add("sh", "880001", 20261221)
    add("sh", "881001", 20261221)
    add("sh", "603659", 20261221)
    add("sh", "688001", 20261221)
    add("sh", "515880", 20261221)
    add("sh", "510300", 20261221)
    add("sh", "600001", 20250101)
    add("sh", "000001", 20250101)
    add("sz", "002384", 20261221)
    add("sz", "300001", 20261221)
    add("sz", "159915", 20261221)
    add("sz", "399001", 20261221)
    add("sz", "399999", 20261221)
    ref = date(2026, 12, 22)
    active = select_sync_targets(mirror, scope="active", reference_date=ref)
    active_symbols = [t.symbol for t in active]
    for expected in (
        "sh000300",
        "sh880001",
        "sh881001",
        "sh603659",
        "sh688001",
        "sh515880",
        "sh510300",
        "sh000001",
        "sz002384",
        "sz300001",
        "sz159915",
        "sz399001",
        "sz399999",
    ):
        assert expected in active_symbols
    assert "sh600001" not in active_symbols
    assert active == sorted(active, key=lambda t: (t.exchange, t.code))
    assert all(t.market == (1 if t.exchange == "sh" else 0) for t in active)
    core = select_sync_targets(mirror, scope="core", reference_date=ref)
    core_symbols = [t.symbol for t in core]
    assert core_symbols == [
        "sh000001",
        "sh000300",
        "sh510300",
        "sh515880",
        "sh603659",
        "sh880001",
        "sh881001",
        "sz002384",
        "sz159915",
        "sz399001",
    ]
    limited = select_sync_targets(mirror, scope="core", reference_date=ref, limit=2)
    assert [t.symbol for t in limited] == core_symbols[:2]
    with pytest.raises(ValueError):
        select_sync_targets(mirror, scope="bogus")


# ---------------------------------------------------------------------------
# Probe and sync end-to-end with mock clients
# ---------------------------------------------------------------------------


def test_probe_remote_latest_date_returns_first_working_host() -> None:
    def handler(market: int, code: str, start: int, count: int) -> list[TdxFetchedBar]:
        del start, count
        assert (market, code) == (1, "000300")
        return [make_bar(20261221, 3987.46), make_bar(20261222, 3990.0)]

    failing = FakeClientBehavior(handler=handler, fail_connect=True)
    working = FakeClientBehavior(handler=handler)
    factory, created = make_factory({"10.0.0.1": failing, "10.0.0.2": working})
    latest, node = probe_remote_latest_date(
        [TdxHost("10.0.0.1", 7709, "bad"), TdxHost("10.0.0.2", 7709, "good")],
        timeout=2.0,
        client_factory=factory,
    )
    assert latest == "2026-12-22"
    assert node == ("10.0.0.2", 7709)
    assert [item[0] for item in created] == ["10.0.0.1", "10.0.0.2"]
    none_latest, none_node = probe_remote_latest_date(
        [TdxHost("10.0.0.1", 7709)], timeout=2.0, client_factory=factory
    )
    assert (none_latest, none_node) == (None, None)


def test_sync_tdx_mirror_idempotent_fast_exit_up_to_date(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    mirror = tmp_path / "mirror"
    _make_mirror_with_index(mirror, 20261222)

    def handler(market: int, code: str, start: int, count: int) -> list[TdxFetchedBar]:
        del market, code, start, count
        return [make_bar(20261222, 3990.0)]

    behavior = FakeClientBehavior(handler=handler)
    factory, _ = make_factory({"10.0.0.1": behavior})
    status_path = tmp_path / "status" / "sync.json"
    result = sync_tdx_mirror(
        source_tdx_dir=source,
        mirror_dir=mirror,
        scope="core",
        hosts=[TdxHost("10.0.0.1", 7709, "h1")],
        client_factory=factory,
        status_path=status_path,
    )
    assert result["ok"] is True
    assert result["skipped"] is True
    assert result["reason"] == "UP_TO_DATE"
    assert result["mirror_before_date"] == "2026-12-22"
    assert result["mirror_after_date"] == "2026-12-22"
    assert result["remote_latest_date"] == "2026-12-22"
    assert result["updated_count"] == 0
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["live_execution_blocked"] is True
    assert result["source_tdx_untouched"] is True
    assert isinstance(result["elapsed_seconds"], float)
    assert behavior.fetch_calls == [(1, "000300", 0, 3)]
    saved = json.loads(status_path.read_text(encoding="utf-8"))
    assert saved["reason"] == "UP_TO_DATE"
    assert saved["skipped"] is True


def test_sync_tdx_mirror_incremental_append_and_governance_fields(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    mirror = tmp_path / "mirror"
    _make_mirror_with_index(mirror, 20261221)
    write_day(
        mirror / "vipdoc" / "sh" / "lday" / "sh603659.day",
        [(20261221, 1778, 1848, 1777, 1842, 458899232.0, 25130600)],
    )
    write_day(
        mirror / "vipdoc" / "sh" / "lday" / "sh515880.day",
        [(20261221, 419, 427, 418, 423, 1448309760.0, 3422573824)],
    )
    write_day(
        mirror / "vipdoc" / "sz" / "lday" / "sz002384.day",
        [(20261221, 7818, 7923, 7688, 7821, 6083461632.0, 77774216)],
    )

    def handler(market: int, code: str, start: int, count: int) -> list[TdxFetchedBar]:
        del start
        if (market, code) == (1, "000300"):
            del count
            return [
                make_bar(20261221, 3987.46),
                make_bar(20261222, 3990.0),
            ]
        if (market, code) == (1, "603659"):
            del count
            return [
                TdxFetchedBar(20261221, 17.78, 18.48, 17.77, 18.42, 251306.0, 458899232.0),
                TdxFetchedBar(20261222, 18.42, 18.60, 18.30, 18.50, 200000.0, 370000000.0),
            ]
        if (market, code) == (1, "515880"):
            del count
            return [
                TdxFetchedBar(20261221, 0.419, 0.427, 0.418, 0.423, 34225738.0, 1448309760.0),
                TdxFetchedBar(20261222, 0.423, 0.435, 0.420, 0.431, 1000000.0, 431000000.0),
            ]
        if (market, code) == (0, "002384"):
            del count
            return [
                TdxFetchedBar(20261221, 78.18, 79.23, 76.88, 78.21, 777742.0, 6083461632.0),
                TdxFetchedBar(20261222, 78.21, 79.00, 77.50, 78.50, 500000.0, 3900000000.0),
            ]
        raise AssertionError(f"unexpected request {market} {code}")

    behavior = FakeClientBehavior(handler=handler)
    factory, _ = make_factory({"10.0.0.1": behavior})
    status_path = tmp_path / "status" / "sync.json"
    result = sync_tdx_mirror(
        source_tdx_dir=source,
        mirror_dir=mirror,
        scope="core",
        workers=2,
        hosts=[TdxHost("10.0.0.1", 7709, "h1")],
        client_factory=factory,
        status_path=status_path,
    )
    assert result["ok"] is True
    assert result["skipped"] is False
    assert result["reason"] == "SYNCED"
    assert result["target_count"] == 4
    assert result["updated_count"] == 4
    assert result["up_to_date_count"] == 0
    assert result["failed_count"] == 0
    assert result["scale_mismatch_count"] == 0
    assert result["mirror_before_date"] == "2026-12-21"
    assert result["mirror_after_date"] == "2026-12-22"
    assert result["remote_latest_date"] == "2026-12-22"
    assert result["remote_host"] == ["10.0.0.1", 7709]
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    assert result["live_execution_blocked"] is True
    assert result["source_tdx_untouched"] is True
    assert result["sample_errors"] == []
    stock_last = read_last_day_record(mirror / "vipdoc" / "sh" / "lday" / "sh603659.day")
    assert stock_last is not None
    assert stock_last.date_int == 20261222
    assert stock_last.close_raw == 1850
    assert stock_last.vol_shares == 20000000
    assert stock_last.amount == pytest.approx(370000000.0)
    assert len(read_day_records(mirror / "vipdoc" / "sh" / "lday" / "sh603659.day")) == 2
    etf_last = read_last_day_record(mirror / "vipdoc" / "sh" / "lday" / "sh515880.day")
    assert etf_last is not None
    assert etf_last.close_raw == 431
    assert etf_last.vol_shares == 100000000
    index_last = read_last_day_record(mirror / "vipdoc" / "sh" / "lday" / "sh000300.day")
    assert index_last is not None
    assert index_last.date_int == 20261222
    assert index_last.close_raw == 399000
    assert not list(mirror.rglob("*.tmp"))
    saved = json.loads(status_path.read_text(encoding="utf-8"))
    assert saved["updated_count"] == 4
    assert saved["status"] == "PROPOSED"


def test_sync_tdx_mirror_retries_next_host_on_failure(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    mirror = tmp_path / "mirror"
    _make_mirror_with_index(mirror, 20261221)
    write_day(
        mirror / "vipdoc" / "sh" / "lday" / "sh603659.day",
        [(20261221, 1778, 1848, 1777, 1842, 458899232.0, 25130600)],
    )

    def handler(market: int, code: str, start: int, count: int) -> list[TdxFetchedBar]:
        del market, start, count
        if code == "000300":
            return [make_bar(20261221, 3987.46), make_bar(20261222, 3990.0)]
        if code == "603659":
            return [
                TdxFetchedBar(20261221, 17.78, 18.48, 17.77, 18.42, 251306.0, 458899232.0),
                TdxFetchedBar(20261222, 18.42, 18.60, 18.30, 18.50, 200000.0, 370000000.0),
            ]
        raise AssertionError(code)

    host1 = FakeClientBehavior(handler=handler, fail_fetch_codes={"603659"})
    host2 = FakeClientBehavior(handler=handler)
    factory, created = make_factory({"10.0.0.1": host1, "10.0.0.2": host2})
    result = sync_tdx_mirror(
        source_tdx_dir=source,
        mirror_dir=mirror,
        scope="core",
        workers=1,
        hosts=[TdxHost("10.0.0.1", 7709, "h1"), TdxHost("10.0.0.2", 7709, "h2")],
        client_factory=factory,
    )
    assert result["ok"] is True
    assert result["updated_count"] == 2
    assert result["failed_count"] == 0
    assert [item[0] for item in created] == ["10.0.0.1", "10.0.0.1", "10.0.0.2"]
    assert (1, "603659", 0, 10) in host1.fetch_calls
    assert (1, "603659", 0, 10) in host2.fetch_calls
    stock_last = read_last_day_record(mirror / "vipdoc" / "sh" / "lday" / "sh603659.day")
    assert stock_last is not None
    assert stock_last.date_int == 20261222
    assert stock_last.close_raw == 1850


def test_sync_tdx_mirror_scale_mismatch_refuses_write(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    mirror = tmp_path / "mirror"
    _make_mirror_with_index(mirror, 20261221)
    day_path = mirror / "vipdoc" / "sh" / "lday" / "sh000300.day"
    before = day_path.read_bytes()

    def handler(market: int, code: str, start: int, count: int) -> list[TdxFetchedBar]:
        del start
        assert (market, code) == (1, "000300")
        if count == 3:
            return [make_bar(20261221, 3987.46), make_bar(20261222, 3990.0)]
        return [
            TdxFetchedBar(20261221, 3999.99, 4000.0, 3990.0, 3999.99, 100.0, 1000000.0),
            TdxFetchedBar(20261222, 3990.0, 4000.0, 3980.0, 3995.0, 100.0, 1000000.0),
        ]

    behavior = FakeClientBehavior(handler=handler)
    factory, _ = make_factory({"10.0.0.1": behavior})
    result = sync_tdx_mirror(
        source_tdx_dir=source,
        mirror_dir=mirror,
        scope="core",
        workers=1,
        hosts=[TdxHost("10.0.0.1", 7709, "h1")],
        client_factory=factory,
    )
    assert result["ok"] is False
    assert result["reason"] == "FAILED"
    assert result["updated_count"] == 0
    assert result["failed_count"] == 1
    assert "scale verification failed" in result["sample_errors"][0]
    assert day_path.read_bytes() == before
    assert result["mirror_after_date"] == "2026-12-21"


def test_sync_tdx_mirror_escalates_count_to_find_t1_overlap(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    mirror = tmp_path / "mirror"
    _make_mirror_with_index(mirror, 20261221)

    def handler(market: int, code: str, start: int, count: int) -> list[TdxFetchedBar]:
        del market, code, start
        if count == 3:
            return [make_bar(20261222, 3990.0)]
        if count == 10:
            return [make_bar(20261222, 3990.0)]
        if count == 60:
            return [make_bar(20261221, 3987.46), make_bar(20261222, 3990.0)]
        raise AssertionError(f"unexpected count {count}")

    behavior = FakeClientBehavior(handler=handler)
    factory, _ = make_factory({"10.0.0.1": behavior})
    result = sync_tdx_mirror(
        source_tdx_dir=source,
        mirror_dir=mirror,
        scope="core",
        workers=1,
        hosts=[TdxHost("10.0.0.1", 7709, "h1")],
        client_factory=factory,
    )
    assert result["ok"] is True
    assert result["updated_count"] == 1
    assert result["failed_count"] == 0
    assert (1, "000300", 0, 60) in behavior.fetch_calls
    last = read_last_day_record(mirror / "vipdoc" / "sh" / "lday" / "sh000300.day")
    assert last is not None
    assert last.date_int == 20261222


def test_sync_tdx_mirror_marks_no_overlap_skipped_without_write(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    mirror = tmp_path / "mirror"
    _make_mirror_with_index(mirror, 20261221)
    day_path = mirror / "vipdoc" / "sh" / "lday" / "sh000300.day"
    before = day_path.read_bytes()

    def handler(market: int, code: str, start: int, count: int) -> list[TdxFetchedBar]:
        del market, code, start, count
        return [make_bar(20261222, 3990.0)]

    behavior = FakeClientBehavior(handler=handler)
    factory, _ = make_factory({"10.0.0.1": behavior})
    result = sync_tdx_mirror(
        source_tdx_dir=source,
        mirror_dir=mirror,
        scope="core",
        workers=1,
        hosts=[TdxHost("10.0.0.1", 7709, "h1")],
        client_factory=factory,
    )
    assert result["ok"] is False
    assert result["reason"] == "NO_OVERLAP_SKIPPED"
    assert result["skipped_no_overlap_count"] == 1
    assert result["failed_count"] == 0
    assert result["updated_count"] == 0
    assert day_path.read_bytes() == before
    assert [call[3] for call in behavior.fetch_calls] == [3, 10, 60, 160, 800]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_bootstrap_only_outputs_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "source"
    write_day(
        source / "vipdoc" / "sh" / "lday" / "sh000300.day",
        [(20261221, 398907, 400747, 398425, 398746, 1.0, 100)],
    )
    mirror = tmp_path / "mirror"
    exit_code = main(["--source-tdx", str(source), "--mirror-dir", str(mirror), "--bootstrap-only"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["copied_count"] == 1
    assert (mirror / "vipdoc" / "sh" / "lday" / "sh000300.day").is_file()


def test_verify_scale_handles_mega_volume_etf_exceeding_uint32() -> None:
    existing = TdxDayRecord(
        date_int=20261221,
        open_raw=419,
        high_raw=427,
        low_raw=418,
        close_raw=423,
        amount=1448309760.0,
        vol_shares=3422573824,
        reserved=0,
    )
    fetched = [
        TdxFetchedBar(
            date_int=20261221,
            open=0.419,
            high=0.427,
            low=0.418,
            close=0.423,
            vol_lots=34225740.0,
            amount=1448309760.0,
        ),
        TdxFetchedBar(
            date_int=20261222,
            open=0.420,
            high=0.424,
            low=0.393,
            close=0.393,
            vol_lots=73848408.0,
            amount=2999906816.0,
        ),
    ]
    new_bytes, used_scale, added = verify_scale_and_pack_new_bars(
        existing, fetched, expected_scale=1000
    )
    assert used_scale == 1000
    assert added == 1
    rec = struct.unpack("<IIIIIfII", new_bytes)
    assert rec[0] == 20261222
    assert rec[1:5] == (420, 424, 393, 393)
    assert rec[6] == 73848408


def test_sync_treats_delisted_empty_response_as_warning_not_failure(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    write_day(
        source / "vipdoc" / "sh" / "lday" / "sh000300.day",
        [(20261221, 398907, 400747, 398425, 398746, 340187742208.0, 136986600)],
    )
    write_day(
        source / "vipdoc" / "sh" / "lday" / "sh512390.day",
        [(20261221, 1000, 1010, 990, 1005, 1000000.0, 100000)],
    )
    mirror = tmp_path / "mirror"

    def handler(market: int, code: str, start: int, count: int) -> list[TdxFetchedBar]:
        del start, count
        if (market, code) == (1, "000300"):
            return [
                TdxFetchedBar(
                    20261221, 3989.07, 4007.47, 3984.25, 3987.46, 1369866.0, 340187742208.0
                ),
                TdxFetchedBar(
                    20261222, 3990.00, 4010.00, 3985.00, 4005.00, 1400000.0, 350000000000.0
                ),
            ]
        return []

    behavior = FakeClientBehavior(handler=handler)
    factory, _ = make_factory({"10.0.0.1": behavior})
    result = sync_tdx_mirror(
        source_tdx_dir=source,
        mirror_dir=mirror,
        scope="active",
        workers=1,
        hosts=[TdxHost("10.0.0.1", 7709, "h1")],
        client_factory=factory,
    )
    assert result["ok"] is True
    assert result["reason"] == "SYNCED"
    assert result["updated_count"] == 1
    assert result["skipped_empty_count"] == 1
    assert result["failed_count"] == 0
    assert any("sh512390: EMPTY_RESPONSE" in w for w in result["warnings"])
