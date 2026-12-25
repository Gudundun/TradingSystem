"""Zero-dependency TDX 7709 background auto-sync engine.

This module implements the "Plan A" Tongdaxin (TDX) auto-sync probe verified on
2026-12-22 using only the Python standard library (``socket``, ``struct``,
``zlib``):

- Two-packet handshake only (``HELLO_1`` + ``HELLO_2``); the legacy third
  broker-auth packet ``0c031899...`` is intentionally never sent.
- ``0x052d`` daily-bar query (``category=9``) with strict TDX variable-length
  price decoding, 4-byte compressed float decoding for volume/amount, optional
  4-byte index breadth tail (``up_count``/``down_count``), and strict
  ``pos == len(body)`` completeness validation.
- Isolated mirror bootstrap from ``D:\\new_tdx`` (read-only source; the source
  installation is never modified) plus atomic incremental ``.day`` appends.
- T-1 overlap scale verification (100 for equities/indices, 1000 for
  ETFs/LOFs) and ``lots -> shares`` (x100) volume conversion before writing.

All output is research/proposal metadata only: ``status="PROPOSED"``,
``authority=False``, ``investment_value="UNKNOWN"`` and
``live_execution_blocked=True``.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import shutil
import socket
import struct
import threading
import time
import zlib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol, Self
from zoneinfo import ZoneInfo

from trading_system.de.market_feed.tdx_gbbq import (
    XDXR_SOURCE,
    CorporateActionEvent,
    canonical_symbol,
    parse_symbol_market_code,
)

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger(__name__)

# Handshake: exactly the first two standard packets; never send SetupCmd3
# (``0c031899...``), which modern quote hosts reject with a mismatch error.
HELLO_1 = bytes.fromhex("0c0218930001030003000d0001")
HELLO_2 = bytes.fromhex("0c0218940001030003000d0002")
_BROKER_AUTH_PREFIX = bytes.fromhex("0c031899")

CMD_SECURITY_BARS = 0x052D
CMD_XDXR_INFO = 0x000F
CATEGORY_DAILY = 9
REQUEST_STRUCT = struct.Struct("<HIHHHH6sHHHHIIH")
_XDXR_REQUEST_HEADER = struct.Struct("<BIBHHH")
_XDXR_RECORD_STRUCT = struct.Struct("<B6sBIBffff")
_XDXR_MSG_ID = 0x0076181F
_XDXR_RECORD_SIZE = 29
_XDXR_HEADER_SIZE = 11
RESPONSE_HEADER_STRUCT = struct.Struct("<IIIHH")
DAILY_RECORD_STRUCT = struct.Struct("<IIIIIfII")
DAILY_RECORD_SIZE = DAILY_RECORD_STRUCT.size
_MAX_FRAME_PAYLOAD = 64 * 1024 * 1024
_MAX_BAR_COUNT = 2000

DEFAULT_CONNECT_CFG_PATH = Path(r"D:\new_tdx\connect.cfg")
DEFAULT_SOURCE_TDX_DIR = Path(r"D:\new_tdx")
DEFAULT_MIRROR_DIR = Path(r"D:\TradingSystem_Data\tdx_auto_mirror")


class TdxSyncError(RuntimeError):
    """Base error for TDX auto-sync operations."""


class TdxConnectionError(TdxSyncError):
    """Raised when the TDX TCP connection fails or is interrupted."""


class TdxProtocolError(TdxSyncError):
    """Raised when a TDX 7709 response violates the binary protocol."""


class ScaleVerificationError(TdxSyncError):
    """Raised when T-1 price-scale verification fails or overlap is missing."""


class UnsafeMirrorPathError(TdxSyncError):
    """Raised when a mirror path would touch a protected directory."""


@dataclass(frozen=True)
class TdxHost:
    """One TDX quote host entry from ``connect.cfg`` or a fallback list."""

    host: str
    port: int = 7709
    name: str = ""


DEFAULT_TDX_HOSTS = (
    TdxHost("110.41.147.114", 7709, "fallback-sz-1"),
    TdxHost("110.41.2.72", 7709, "fallback-sz-2"),
    TdxHost("101.33.225.16", 7709, "fallback-sz-3"),
    TdxHost("175.178.112.197", 7709, "fallback-sz-4"),
)

type HostSpec = TdxHost | tuple[str, int]


@dataclass(frozen=True)
class TdxFetchedBar:
    """One daily bar decoded from a ``0x052d`` response.

    ``open``/``high``/``low``/``close`` are in yuan (protocol raw integer
    divided by 1000); ``vol_lots`` is in lots (手) and ``amount`` is in yuan.
    """

    date_int: int
    open: float
    high: float
    low: float
    close: float
    vol_lots: float
    amount: float
    up_count: int | None = None
    down_count: int | None = None


@dataclass(frozen=True)
class TdxDayRecord:
    """One 32-byte ``.day`` record unpacked with ``<IIIIIfII``."""

    date_int: int
    open_raw: int
    high_raw: int
    low_raw: int
    close_raw: int
    amount: float
    vol_shares: int
    reserved: int


@dataclass(frozen=True)
class SyncTarget:
    """One mirror ``.day`` file selected for incremental synchronization."""

    market: int
    code: str
    exchange: str
    path: Path
    last_date_int: int | None = None

    @property
    def symbol(self) -> str:
        return f"{self.exchange}{self.code}"


@dataclass
class _TargetOutcome:
    symbol: str
    kind: Literal["UPDATED", "UP_TO_DATE", "FAILED", "NO_OVERLAP", "EMPTY"]
    new_bars: int = 0
    scale_fallback: bool = False
    error: str | None = None


class TdxClientLike(Protocol):
    """Minimal client surface used by probes and sync workers."""

    def connect(self) -> None: ...

    def close(self) -> None: ...

    def fetch_daily_bars(
        self, market: int, code: str, start: int = 0, count: int = 10
    ) -> list[TdxFetchedBar]: ...


type TdxClientFactory = Callable[[str, int, float], TdxClientLike]


# ---------------------------------------------------------------------------
# Symbol classification helpers
# ---------------------------------------------------------------------------


def _validate_market_code(market: int, code: str) -> None:
    if market not in (0, 1):
        raise ValueError(f"market must be 0 (SZ) or 1 (SH), got {market!r}")
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
        raise ValueError(f"code must be a 6-digit ASCII string, got {code!r}")


def is_index_symbol(market: int, code: str) -> bool:
    """Return True when the TDX 7709 bar response carries index breadth bytes."""
    _validate_market_code(market, code)
    if market == 1:
        return code.startswith(("000", "880", "881", "999"))
    return code.startswith("399")


def expected_day_scale(market: int, code: str) -> int:
    """Expected integer price divisor in ``.day`` files (100 or 1000)."""
    _validate_market_code(market, code)
    if market == 1 and code.startswith(("50", "51", "52", "56", "58")):
        return 1000
    if market == 0 and code.startswith(("15", "16", "18")):
        return 1000
    return 100


def date_int_to_date(day_int: int) -> date:
    """Convert a TDX ``YYYYMMDD`` integer into a validated ``date``."""
    try:
        return date(day_int // 10000, day_int // 100 % 100, day_int % 100)
    except ValueError as exc:
        raise ValueError(f"Invalid TDX date integer {day_int}") from exc


def format_date_int(day_int: int) -> str:
    """Format a TDX ``YYYYMMDD`` integer as ``YYYY-MM-DD``."""
    return date_int_to_date(day_int).isoformat()


# ---------------------------------------------------------------------------
# TDX 7709 binary protocol
# ---------------------------------------------------------------------------


def _decode_tdx_float(ivol: int) -> float:
    """Decode TDX's 4-byte compressed float (used for volume and amount).

    Implements the standard algorithm (``logpoint = ivol >> 24``,
    ``hleax = (ivol >> 16) & 0xFF``, ``lheax = (ivol >> 8) & 0xFF``,
    ``lleax = ivol & 0xFF``, ``dwEcx = logpoint * 2 - 0x7F``, ...). For
    non-negative normal values this is equivalent to IEEE-754 binary32.
    """
    if ivol < 0 or ivol > 0xFFFFFFFF:
        raise ValueError(f"ivol out of uint32 range: {ivol}")
    if ivol & 0x80000000:
        raise ValueError(f"negative TDX compressed float is unsupported: 0x{ivol:08x}")
    if ivol == 0:
        return 0.0
    logpoint = ivol >> 24
    hleax = (ivol >> 16) & 0xFF
    lheax = (ivol >> 8) & 0xFF
    lleax = ivol & 0xFF
    dw_ecx = logpoint * 2 - 0x7F
    dw_edx = logpoint * 2 - 0x86
    dw_esi = logpoint * 2 - 0x8E
    dw_eax = logpoint * 2 - 0x96

    xmm6 = 2.0**dw_ecx
    if hleax > 0x80:
        xmm4 = (2.0**dw_edx) * 128.0 + (hleax & 0x7F) * (2.0 ** (dw_edx + 1))
    else:
        xmm4 = (2.0**dw_edx) * hleax
    xmm3 = (2.0**dw_esi) * lheax
    xmm1 = (2.0**dw_eax) * lleax
    if hleax & 0x80:
        xmm3 *= 2.0
        xmm1 *= 2.0
    return xmm6 + xmm4 + xmm3 + xmm1


def _get_price(data: bytes, pos: int) -> tuple[int, int]:
    """Decode one signed TDX variable-length price difference."""
    if pos < 0 or pos >= len(data):
        raise TdxProtocolError(f"truncated price diff at offset {pos}")
    bdata = data[pos]
    intdata = bdata & 0x3F
    negative = bool(bdata & 0x40)
    shift = 6
    if bdata & 0x80:
        while True:
            pos += 1
            if pos >= len(data):
                raise TdxProtocolError("truncated multi-byte price diff")
            if shift > 42:
                raise TdxProtocolError("price diff varint too long")
            bdata = data[pos]
            intdata += (bdata & 0x7F) << shift
            shift += 7
            if not (bdata & 0x80):
                break
    pos += 1
    if negative:
        intdata = -intdata
    return intdata, pos


def build_daily_bars_request(
    market: int,
    code: str,
    start: int = 0,
    count: int = 10,
    *,
    category: int = CATEGORY_DAILY,
) -> bytes:
    """Pack the 38-byte ``0x052d`` daily-bar request."""
    _validate_market_code(market, code)
    if not (0 <= start <= 0xFFFF):
        raise ValueError(f"start must be in 0..65535, got {start}")
    if not (1 <= count <= 800):
        raise ValueError(f"count must be in 1..800, got {count}")
    if not (0 <= category <= 0xFFFF):
        raise ValueError(f"category must be in 0..65535, got {category}")
    pkg = REQUEST_STRUCT.pack(
        0x010C,
        0x01016408,
        0x001C,
        0x001C,
        CMD_SECURITY_BARS,
        market,
        code.encode("ascii"),
        category,
        1,
        start,
        count,
        0,
        0,
        0,
    )
    if len(pkg) != 38:
        raise TdxProtocolError(f"request packet length must be 38, got {len(pkg)}")
    return pkg


def parse_daily_bars_response(body: bytes, *, market: int, code: str) -> list[TdxFetchedBar]:
    """Parse a ``0x052d`` response body with strict byte-consumption checks."""
    _validate_market_code(market, code)
    if len(body) < 2:
        raise TdxProtocolError(f"response body too short: {len(body)} bytes")
    (bar_count,) = struct.unpack_from("<H", body, 0)
    if bar_count > _MAX_BAR_COUNT:
        raise TdxProtocolError(f"unreasonable bar_count: {bar_count}")
    index_symbol = is_index_symbol(market, code)
    pos = 2
    pre_diff_base = 0
    bars: list[TdxFetchedBar] = []
    for _ in range(bar_count):
        if pos + 4 > len(body):
            raise TdxProtocolError("truncated date field in 0x052d response")
        (date_int,) = struct.unpack_from("<I", body, pos)
        pos += 4
        try:
            date_int_to_date(date_int)
        except ValueError as exc:
            raise TdxProtocolError(f"invalid bar date {date_int}") from exc
        open_diff, pos = _get_price(body, pos)
        close_diff, pos = _get_price(body, pos)
        high_diff, pos = _get_price(body, pos)
        low_diff, pos = _get_price(body, pos)
        open_raw = open_diff + pre_diff_base
        close_raw = open_raw + close_diff
        high_raw = open_raw + high_diff
        low_raw = open_raw + low_diff
        pre_diff_base = close_raw
        if min(open_raw, high_raw, low_raw, close_raw) < 0:
            raise TdxProtocolError(f"negative price field on {date_int}")
        if pos + 8 > len(body):
            raise TdxProtocolError("truncated volume/amount in 0x052d response")
        vol_raw, amount_raw = struct.unpack_from("<II", body, pos)
        pos += 8
        if vol_raw & 0x80000000 or amount_raw & 0x80000000:
            raise TdxProtocolError("negative volume/amount in 0x052d response")
        vol_lots = _decode_tdx_float(vol_raw)
        amount = _decode_tdx_float(amount_raw)
        up_count: int | None = None
        down_count: int | None = None
        if index_symbol:
            if pos + 4 > len(body):
                raise TdxProtocolError("truncated index breadth field in 0x052d response")
            up_count, down_count = struct.unpack_from("<HH", body, pos)
            pos += 4
        bars.append(
            TdxFetchedBar(
                date_int=date_int,
                open=open_raw / 1000.0,
                high=high_raw / 1000.0,
                low=low_raw / 1000.0,
                close=close_raw / 1000.0,
                vol_lots=vol_lots,
                amount=amount,
                up_count=up_count,
                down_count=down_count,
            )
        )
    if pos != len(body):
        raise TdxProtocolError(
            f"0x052d response body not fully consumed: pos={pos}, len={len(body)}"
        )
    return bars


def build_xdxr_request(market: int, code: str) -> bytes:
    """Pack the 21-byte ``0x000F`` XDXR (权息/股本变迁) request packet."""
    _validate_market_code(market, code)
    pkg = (
        _XDXR_REQUEST_HEADER.pack(
            0x0C,
            _XDXR_MSG_ID,
            0x01,
            0x000B,
            0x000B,
            CMD_XDXR_INFO,
        )
        + bytes((0x01, 0x00, market))
        + code.encode("ascii")
    )
    if len(pkg) != 21:
        raise TdxProtocolError(f"xdxr request packet length must be 21, got {len(pkg)}")
    return pkg


def _xdxr_float(value: float, *, context: str) -> float:
    if not math.isfinite(value):
        raise TdxProtocolError(f"non-finite xdxr value in {context}: {value!r}")
    rounded = round(float(value), 4)
    return 0.0 if rounded == 0.0 else rounded


def decode_xdxr_response(body: bytes, symbol: str) -> list[CorporateActionEvent]:
    """Decode a ``0x000F`` XDXR response body into corporate-action events.

    Body layout: 2 header bytes, 7-byte identity (market byte + 6-byte code),
    2-byte record count, then ``count`` fixed 29-byte records:
    ``market(1) + code(6) + pad(1) + date_int(4) + category(1) + 4 floats(16)``.
    Category 1 carries ``cash_dividend_per_10`` / ``allotment_price`` /
    ``bonus_per_10`` / ``allotment_per_10``; category 11/12 carries the share
    ratio in the third float; other categories keep their code but no price
    adjustment fields.
    """
    if len(body) < _XDXR_HEADER_SIZE:
        raise TdxProtocolError(f"0x000f response body too short: {len(body)} bytes")
    header_market = int(body[2])
    try:
        header_code = body[3:9].decode("ascii")
    except UnicodeDecodeError as exc:
        raise TdxProtocolError("non-ASCII code in 0x000f response header") from exc
    if len(header_code) != 6 or not header_code.isdigit():
        raise TdxProtocolError(f"malformed code in 0x000f response header: {header_code!r}")
    try:
        expected_symbol = canonical_symbol(header_market, header_code)
        symbol_market, symbol_code = parse_symbol_market_code(symbol)
    except ValueError as exc:
        raise TdxProtocolError(str(exc)) from exc
    if symbol_market != header_market or symbol_code != header_code:
        raise TdxProtocolError(
            f"0x000f response identity mismatch: requested {symbol}, got {expected_symbol}"
        )
    (count,) = struct.unpack_from("<H", body, 9)
    if count > _MAX_BAR_COUNT:
        raise TdxProtocolError(f"unreasonable xdxr record count: {count}")
    pos = _XDXR_HEADER_SIZE
    events: list[CorporateActionEvent] = []
    for index in range(count):
        if pos + _XDXR_RECORD_SIZE > len(body):
            raise TdxProtocolError(f"truncated xdxr record {index}")
        record = body[pos : pos + _XDXR_RECORD_SIZE]
        pos += _XDXR_RECORD_SIZE
        market, record_code, _pad, date_int, category, f1, f2, f3, f4 = _XDXR_RECORD_STRUCT.unpack(
            record
        )
        if market != header_market or record_code != body[3:9]:
            raise TdxProtocolError(f"xdxr record {index} identity mismatch with response header")
        try:
            ex_date = format_date_int(int(date_int))
        except ValueError as exc:
            raise TdxProtocolError(f"invalid xdxr date {date_int}") from exc
        context = f"{expected_symbol} {ex_date} category={category}"
        if category == 1:
            cash = _xdxr_float(f1, context=context)
            allotment_price = _xdxr_float(f2, context=context)
            bonus = _xdxr_float(f3, context=context)
            allotment = _xdxr_float(f4, context=context)
            split_ratio = 0.0
        elif category in (11, 12):
            cash = allotment_price = bonus = allotment = 0.0
            split_ratio = _xdxr_float(f3, context=context)
        else:
            cash = allotment_price = bonus = allotment = 0.0
            split_ratio = 0.0
        events.append(
            CorporateActionEvent(
                symbol=expected_symbol,
                ex_date=ex_date,
                category=int(category),
                cash_dividend_per_10=cash,
                allotment_price=allotment_price,
                bonus_per_10=bonus,
                allotment_per_10=allotment,
                split_ratio=split_ratio,
                source=XDXR_SOURCE,
            )
        )
    if pos != len(body):
        raise TdxProtocolError(
            f"0x000f response body not fully consumed: pos={pos}, len={len(body)}"
        )
    return events


class Tdx7709Client:
    """Minimal synchronous TDX 7709 client using only the standard library."""

    def __init__(self, host: str, port: int = 7709, *, timeout: float = 6.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._lock = threading.RLock()

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def connect(self) -> None:
        with self._lock:
            if self._sock is None:
                self._connect_locked()

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _connect_locked(self) -> None:
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise TdxConnectionError(f"connect to {self.host}:{self.port} failed: {exc}") from exc
        sock.settimeout(self.timeout)
        self._sock = sock
        try:
            self._send(HELLO_1)
            self._recv_frame()
            self._send(HELLO_2)
            self._recv_frame()
        except Exception:
            self._close_locked()
            raise

    def _close_locked(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _send(self, payload: bytes) -> None:
        sock = self._sock
        if sock is None:
            raise TdxConnectionError("TDX client is not connected")
        if payload.startswith(_BROKER_AUTH_PREFIX):
            raise TdxProtocolError("refusing to send legacy broker-auth packet 0c031899")
        try:
            sock.sendall(payload)
        except OSError as exc:
            raise TdxConnectionError(f"send failed: {exc}") from exc

    def _recv_exact(self, size: int) -> bytes:
        sock = self._sock
        if sock is None:
            raise TdxConnectionError("TDX client is not connected")
        chunks = bytearray()
        while len(chunks) < size:
            try:
                chunk = sock.recv(size - len(chunks))
            except OSError as exc:
                raise TdxConnectionError(f"recv failed: {exc}") from exc
            if not chunk:
                raise TdxConnectionError("connection closed by remote host")
            chunks.extend(chunk)
        return bytes(chunks)

    def _recv_frame(self) -> bytes:
        header = self._recv_exact(RESPONSE_HEADER_STRUCT.size)
        _, _, _, zipsize, unzipsize = RESPONSE_HEADER_STRUCT.unpack(header)
        if zipsize > _MAX_FRAME_PAYLOAD or unzipsize > _MAX_FRAME_PAYLOAD:
            raise TdxProtocolError(
                f"response frame too large: zipsize={zipsize}, unzipsize={unzipsize}"
            )
        payload = self._recv_exact(zipsize) if zipsize else b""
        if zipsize != unzipsize:
            try:
                body = zlib.decompress(payload)
            except zlib.error as exc:
                raise TdxProtocolError(f"zlib decompress failed: {exc}") from exc
            if len(body) != unzipsize:
                raise TdxProtocolError(
                    f"decompressed length {len(body)} != declared unzipsize {unzipsize}"
                )
            return body
        return payload

    def fetch_daily_bars(
        self, market: int, code: str, start: int = 0, count: int = 10
    ) -> list[TdxFetchedBar]:
        payload = build_daily_bars_request(market, code, start=start, count=count)
        with self._lock:
            if self._sock is None:
                self._connect_locked()
            self._send(payload)
            body = self._recv_frame()
        return parse_daily_bars_response(body, market=market, code=code)

    def fetch_xdxr_info(self, market: int, code: str) -> list[CorporateActionEvent]:
        """Fetch ``0x000F`` XDXR (权息/股本变迁) records for one security."""
        _validate_market_code(market, code)
        payload = build_xdxr_request(market, code)
        with self._lock:
            if self._sock is None:
                self._connect_locked()
            self._send(payload)
            body = self._recv_frame()
        return decode_xdxr_response(body, canonical_symbol(market, code))


# Convenience alias used by callers that refer to the 7709 client generically.
TdxClient = Tdx7709Client


# ---------------------------------------------------------------------------
# Host discovery from connect.cfg
# ---------------------------------------------------------------------------


_CONNECT_HOST_RE = re.compile(r"^(HOSTNAME|IPADDRESS|PORT)(\d+)$")
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?$")


def _is_valid_host(host: str) -> bool:
    return bool(host) and len(host) <= 253 and _HOSTNAME_RE.fullmatch(host) is not None


def parse_connect_cfg_hosts(connect_cfg: Path | str | None = None) -> list[TdxHost]:
    """Read ``[HQHOST]`` entries from ``connect.cfg`` (GBK/UTF-8 tolerant).

    ``PrimaryHost`` is placed first when its entry is valid; remaining hosts
    follow numeric index order with duplicate ``(host, port)`` entries removed.
    A missing/unusable file falls back to :data:`DEFAULT_TDX_HOSTS`.
    """
    path = DEFAULT_CONNECT_CFG_PATH if connect_cfg is None else Path(connect_cfg)
    if not path.is_file():
        return list(DEFAULT_TDX_HOSTS)
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gbk", errors="replace")

    section = ""
    primary_index: int | None = None
    names: dict[int, str] = {}
    ips: dict[int, str] = {}
    ports: dict[int, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith((";", "#")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().upper()
            continue
        if section != "HQHOST" or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip().upper()
        value = value.strip()
        if key == "PRIMARYHOST":
            try:
                primary_index = int(value)
            except ValueError:
                primary_index = None
            continue
        match = _CONNECT_HOST_RE.fullmatch(key)
        if match is None:
            continue
        kind = match.group(1)
        try:
            idx = int(match.group(2))
        except ValueError:
            continue
        if kind == "HOSTNAME":
            names[idx] = value
        elif kind == "IPADDRESS":
            ips[idx] = value
        else:
            ports[idx] = value

    ordered = sorted(ips)
    if primary_index is not None and primary_index in ips:
        ordered = [primary_index, *(idx for idx in ordered if idx != primary_index)]
    hosts: list[TdxHost] = []
    seen: set[tuple[str, int]] = set()
    for idx in ordered:
        host = ips[idx].strip()
        if not _is_valid_host(host):
            continue
        try:
            port = int(ports.get(idx, "7709").strip())
        except ValueError:
            continue
        if not (1 <= port <= 65535):
            continue
        dedup_key = (host.lower(), port)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        hosts.append(TdxHost(host=host, port=port, name=names.get(idx, f"host-{idx}")))
    return hosts if hosts else list(DEFAULT_TDX_HOSTS)


# ---------------------------------------------------------------------------
# Mirror path safety and bootstrap
# ---------------------------------------------------------------------------


_FORBIDDEN_ROOTS = (
    Path(r"D:\new_tdx"),
    Path(r"E:\ChatGPT\_Projects\TradingSystem"),
    Path(r"E:\ChatGPT_Projects\TradingSystem_Research"),
)
_FORBIDDEN_DIR_NAMES = frozenset({"idea_research", "tradingsystem-main", "tradingsystem_ui_gemini"})
_BOOTSTRAP_METADATA = (
    "connect.cfg",
    "T0002/hq_cache/infoharbor_block.dat",
    "T0002/hq_cache/infoharbor_ex.code",
    "T0002/hq_cache/tdxhy.cfg",
)


def _norm_path(path: Path) -> Path:
    return Path(os.path.normcase(os.path.normpath(os.path.abspath(str(path)))))


def _validate_mirror_dir(mirror_dir: Path) -> Path:
    """Reject protected, relative, ``..`` and symlink/junction mirror paths."""
    raw = Path(mirror_dir)
    if not raw.is_absolute():
        raise UnsafeMirrorPathError(f"mirror_dir must be an absolute path: {mirror_dir}")
    if any(part == ".." for part in raw.parts):
        raise UnsafeMirrorPathError(f"mirror_dir must not contain '..': {mirror_dir}")
    for candidate in (raw, *raw.parents):
        if candidate.exists() and (candidate.is_symlink() or candidate.is_junction()):
            raise UnsafeMirrorPathError(
                f"mirror_dir must not traverse a symlink/junction: {candidate}"
            )
    for part in raw.parts:
        if part.lower() in _FORBIDDEN_DIR_NAMES:
            raise UnsafeMirrorPathError(f"mirror_dir is inside a protected directory: {mirror_dir}")
    normalized = _norm_path(raw)
    for root in _FORBIDDEN_ROOTS:
        root_norm = _norm_path(root)
        if normalized == root_norm or normalized.is_relative_to(root_norm):
            raise UnsafeMirrorPathError(
                f"mirror_dir must not be inside protected directory {root}: {mirror_dir}"
            )
    return normalized


def _ensure_disjoint(source: Path, mirror: Path) -> None:
    source_norm = _norm_path(source)
    if (
        source_norm == mirror
        or mirror.is_relative_to(source_norm)
        or source_norm.is_relative_to(mirror)
    ):
        raise UnsafeMirrorPathError(
            f"source and mirror directories must not overlap: {source} vs {mirror}"
        )


def _copy_file_atomic(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _governance_fields() -> dict[str, Any]:
    return {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "live_execution_blocked": True,
        "source_tdx_untouched": True,
    }


def bootstrap_mirror(
    source_tdx_dir: Path,
    mirror_dir: Path,
    *,
    force_recopy: bool = False,
) -> dict[str, Any]:
    """Read-only mirror ``vipdoc`` ``.day`` files into an isolated directory.

    Existing destination files whose size is at least the source size are kept
    (unless ``force_recopy=True``) so incremental appends in the mirror are
    never overwritten by stale source files.
    """
    started = time.perf_counter()
    source = Path(source_tdx_dir)
    if not source.is_dir():
        raise TdxSyncError(f"source TDX directory does not exist: {source}")
    if source.is_symlink() or source.is_junction():
        raise UnsafeMirrorPathError(f"source TDX directory must not be a link: {source}")
    mirror = _validate_mirror_dir(mirror_dir)
    _ensure_disjoint(source, mirror)
    mirror.mkdir(parents=True, exist_ok=True)

    copied_count = 0
    skipped_existing_count = 0
    metadata_copied = 0
    source_files: list[Path] = []
    for exchange in ("sh", "sz", "bj"):
        lday = source / "vipdoc" / exchange / "lday"
        if lday.is_dir():
            source_files.extend(sorted(lday.glob("*.day")))
    for rel in _BOOTSTRAP_METADATA:
        candidate = source / rel
        if candidate.is_file():
            source_files.append(candidate)

    for src in source_files:
        if src.is_symlink():
            continue
        try:
            rel_path = src.relative_to(source)
        except ValueError:
            continue
        dest = mirror / rel_path
        try:
            src_size = src.stat().st_size
        except OSError:
            continue
        if not force_recopy and dest.is_file() and dest.stat().st_size >= src_size:
            skipped_existing_count += 1
            continue
        _copy_file_atomic(src, dest)
        copied_count += 1
        if rel_path.suffix.lower() != ".day":
            metadata_copied += 1

    return {
        **_governance_fields(),
        "ok": True,
        "source_tdx_dir": str(source),
        "mirror_dir": str(mirror),
        "copied_count": copied_count,
        "skipped_existing_count": skipped_existing_count,
        "metadata_copied": metadata_copied,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }


def mirror_gbbq_from_source(source_tdx_dir: Path, mirror_dir: Path) -> dict[str, Any]:
    """Read-only mirror ``T0002/hq_cache/gbbq`` into an isolated mirror directory.

    The source TDX installation is never written.  The mirror file is copied
    atomically only when it is missing or the source file is newer (size or
    mtime change); otherwise the existing mirror copy is kept.
    """
    started = time.perf_counter()
    source = Path(source_tdx_dir)
    if not source.is_dir():
        raise TdxSyncError(f"source TDX directory does not exist: {source}")
    if source.is_symlink() or source.is_junction():
        raise UnsafeMirrorPathError(f"source TDX directory must not be a link: {source}")
    mirror = _validate_mirror_dir(mirror_dir)
    _ensure_disjoint(source, mirror)
    src_gbbq = source / "T0002" / "hq_cache" / "gbbq"
    for candidate in (src_gbbq, *src_gbbq.parents):
        if candidate.is_symlink() or candidate.is_junction():
            raise UnsafeMirrorPathError(f"source gbbq path must not traverse a link: {candidate}")
        if candidate == source:
            break
    if not src_gbbq.is_file():
        raise TdxSyncError(f"source gbbq file does not exist: {src_gbbq}")
    dest = mirror / "T0002" / "hq_cache" / "gbbq"
    source_stat = src_gbbq.stat()
    dest_stat = dest.stat() if dest.is_file() else None
    if dest_stat is None:
        copied = True
        reason = "COPIED_MISSING"
    elif (
        source_stat.st_size != dest_stat.st_size or source_stat.st_mtime_ns > dest_stat.st_mtime_ns
    ):
        copied = True
        reason = "COPIED_SOURCE_UPDATED"
    else:
        copied = False
        reason = "UP_TO_DATE"
    if copied:
        _copy_file_atomic(src_gbbq, dest)
    return {
        **_governance_fields(),
        "ok": True,
        "source_gbbq": str(src_gbbq),
        "mirror_gbbq": str(dest),
        "copied": copied,
        "reason": reason,
        "source_size": int(source_stat.st_size),
        "mirror_size": int(dest.stat().st_size) if dest.is_file() else None,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }


# ---------------------------------------------------------------------------
# .day file reading, T-1 scale verification, atomic append
# ---------------------------------------------------------------------------


def _unpack_day_record(raw: bytes) -> TdxDayRecord:
    values = DAILY_RECORD_STRUCT.unpack(raw)
    return TdxDayRecord(
        date_int=int(values[0]),
        open_raw=int(values[1]),
        high_raw=int(values[2]),
        low_raw=int(values[3]),
        close_raw=int(values[4]),
        amount=float(values[5]),
        vol_shares=int(values[6]),
        reserved=int(values[7]),
    )


def read_last_day_record(day_path: Path) -> TdxDayRecord | None:
    """Read only the final 32-byte record of a ``.day`` file."""
    path = Path(day_path)
    if not path.is_file():
        return None
    try:
        size = path.stat().st_size
        if size < DAILY_RECORD_SIZE:
            return None
        with path.open("rb") as handle:
            handle.seek(-DAILY_RECORD_SIZE, os.SEEK_END)
            raw = handle.read(DAILY_RECORD_SIZE)
    except OSError:
        return None
    if len(raw) != DAILY_RECORD_SIZE:
        return None
    return _unpack_day_record(raw)


def read_day_records(day_path: Path) -> list[TdxDayRecord]:
    """Read all 32-byte records of a ``.day`` file."""
    raw = Path(day_path).read_bytes()
    if len(raw) % DAILY_RECORD_SIZE != 0:
        raise TdxSyncError(
            f".day file length {len(raw)} is not a multiple of {DAILY_RECORD_SIZE}: {day_path}"
        )
    return [
        _unpack_day_record(raw[offset : offset + DAILY_RECORD_SIZE])
        for offset in range(0, len(raw), DAILY_RECORD_SIZE)
    ]


def _validate_fetched_bar(bar: TdxFetchedBar) -> None:
    try:
        date_int_to_date(bar.date_int)
    except ValueError as exc:
        raise TdxProtocolError(f"invalid bar date {bar.date_int}") from exc
    prices = (bar.open, bar.high, bar.low, bar.close)
    if any((not math.isfinite(p) or p <= 0.0) for p in prices):
        raise TdxProtocolError(f"invalid bar prices on {bar.date_int}: {prices}")
    if bar.high < max(bar.open, bar.close, bar.low) or bar.low > min(bar.open, bar.close, bar.high):
        raise TdxProtocolError(f"inconsistent OHLC ordering on {bar.date_int}: {prices}")
    if not math.isfinite(bar.vol_lots) or bar.vol_lots < 0.0:
        raise TdxProtocolError(f"invalid volume on {bar.date_int}: {bar.vol_lots}")
    if not math.isfinite(bar.amount) or bar.amount < 0.0:
        raise TdxProtocolError(f"invalid amount on {bar.date_int}: {bar.amount}")


def verify_scale_and_pack_new_bars(
    existing_last: TdxDayRecord,
    fetched_bars: Sequence[TdxFetchedBar],
    *,
    expected_scale: int,
) -> tuple[bytes, int, int]:
    """Verify the T-1 overlap scale and pack strictly newer bars as ``.day`` bytes.

    Returns ``(packed_bytes, applied_scale, new_bar_count)``. Raises
    :class:`ScaleVerificationError` when no T-1 overlap exists
    (``NO_OVERLAP_SKIPPED``) or when neither 100 nor 1000 matches the existing
    record, preventing 10x fake price jumps.
    """
    if expected_scale not in (100, 1000):
        raise ValueError(f"expected_scale must be 100 or 1000, got {expected_scale}")
    overlap = next((bar for bar in fetched_bars if bar.date_int == existing_last.date_int), None)
    if overlap is None:
        raise ScaleVerificationError(
            f"NO_OVERLAP_SKIPPED: no fetched bar matches existing T-1 date {existing_last.date_int}"
        )
    reference_raw = existing_last.close_raw
    if reference_raw <= 0:
        raise ScaleVerificationError(
            f"existing T-1 close_raw must be positive, got {reference_raw}"
        )
    candidates = [expected_scale, *(s for s in (100, 1000) if s != expected_scale)]
    applied_scale: int | None = None
    for scale in candidates:
        scaled = round(overlap.close * scale)
        diff = abs(scaled - reference_raw)
        if diff <= 2 and diff / reference_raw <= 0.005:
            applied_scale = scale
            break
    if applied_scale is None:
        raise ScaleVerificationError(
            f"T-1 scale verification failed for {existing_last.date_int}: "
            f"existing_close_raw={reference_raw}, fetched_close={overlap.close}, "
            f"expected_scale={expected_scale} would give "
            f"{round(overlap.close * expected_scale)}"
        )
    if applied_scale != expected_scale:
        logger.warning(
            "T-1 measured scale %s differs from expected %s on %s (existing_raw=%s, fetched=%s)",
            applied_scale,
            expected_scale,
            existing_last.date_int,
            reference_raw,
            overlap.close,
        )

    new_bars_by_date: dict[int, TdxFetchedBar] = {}
    for bar in fetched_bars:
        if bar.date_int <= existing_last.date_int:
            continue
        _validate_fetched_bar(bar)
        new_bars_by_date[bar.date_int] = bar

    packed: list[bytes] = []
    for date_int in sorted(new_bars_by_date):
        bar = new_bars_by_date[date_int]
        open_i = round(bar.open * applied_scale)
        high_i = round(bar.high * applied_scale)
        low_i = round(bar.low * applied_scale)
        close_i = round(bar.close * applied_scale)
        if min(open_i, high_i, low_i, close_i) <= 0:
            raise ScaleVerificationError(
                f"non-positive scaled price on {date_int} with scale {applied_scale}"
            )
        vol_shares = int(round(bar.vol_lots * 100.0))
        if vol_shares < 0:
            raise ScaleVerificationError(f"negative volume on {date_int}")
        # Official TDX .day uint32 volume field cannot hold > 4,294,967,295 shares
        # (e.g., high-volume ETFs like sh515880); fall back to lots clamped to uint32.
        vol_u32 = (
            min(int(round(bar.vol_lots)), 0xFFFFFFFF) if vol_shares > 0xFFFFFFFF else vol_shares
        )
        amount = float(bar.amount)
        if not math.isfinite(amount) or amount < 0.0:
            raise ScaleVerificationError(f"invalid amount on {date_int}")
        packed.append(
            DAILY_RECORD_STRUCT.pack(
                date_int,
                open_i,
                high_i,
                low_i,
                close_i,
                amount,
                vol_u32,
                0,
            )
        )
    return b"".join(packed), applied_scale, len(packed)


def append_day_file_atomic(day_path: Path, new_bytes: bytes) -> None:
    """Append new records to a ``.day`` file via a same-directory temp + replace."""
    if not new_bytes:
        return
    if len(new_bytes) % DAILY_RECORD_SIZE != 0:
        raise ValueError(
            f"new_bytes length {len(new_bytes)} is not a multiple of {DAILY_RECORD_SIZE}"
        )
    path = Path(day_path)
    existing = path.read_bytes() if path.is_file() else b""
    if len(existing) % DAILY_RECORD_SIZE != 0:
        raise TdxSyncError(
            f"existing .day file length {len(existing)} is not a multiple of 32: {path}"
        )
    if existing:
        (last_existing,) = struct.unpack_from("<I", existing, len(existing) - DAILY_RECORD_SIZE)
        (first_new,) = struct.unpack_from("<I", new_bytes, 0)
        if first_new <= last_existing:
            raise TdxSyncError(
                f"append would break date monotonicity: {first_new} <= {last_existing}"
            )
    previous = 0
    for offset in range(0, len(new_bytes), DAILY_RECORD_SIZE):
        (current,) = struct.unpack_from("<I", new_bytes, offset)
        if current <= previous:
            raise TdxSyncError("new bytes contain duplicate or non-increasing dates")
        previous = current
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp")
    try:
        with tmp.open("wb") as handle:
            handle.write(existing)
            handle.write(new_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Target selection
# ---------------------------------------------------------------------------


_ACTIVE_PREFIXES: dict[str, tuple[str, ...]] = {
    "sh": ("60", "688", "689", "000", "880", "881", "51", "56", "58"),
    "sz": ("000", "001", "002", "003", "300", "301", "399", "159"),
}
_CORE_EXPLICIT: frozenset[tuple[str, str]] = frozenset(
    {
        ("sh", "000001"),
        ("sh", "000300"),
        ("sh", "000688"),
        ("sh", "000852"),
        ("sh", "000905"),
        ("sz", "399001"),
        ("sz", "399006"),
        ("sh", "510300"),
        ("sh", "510500"),
        ("sh", "512480"),
        ("sh", "515880"),
        ("sh", "588000"),
        ("sz", "159915"),
        ("sz", "159919"),
        ("sh", "600519"),
        ("sh", "603659"),
        ("sz", "002384"),
        ("sz", "002594"),
    }
)
_PROTECTED_INDEX_PREFIXES: dict[str, tuple[str, ...]] = {
    "sh": ("000", "880", "881"),
    "sz": ("399001", "399006"),
}


def _is_core_symbol(exchange: str, code: str) -> bool:
    if (exchange, code) in _CORE_EXPLICIT:
        return True
    return exchange == "sh" and code.startswith(("880", "881"))


def _is_protected_index(exchange: str, code: str) -> bool:
    return code.startswith(_PROTECTED_INDEX_PREFIXES.get(exchange, ()))


def select_sync_targets(
    mirror_dir: Path,
    *,
    scope: str = "active",
    stale_cutoff_days: int = 90,
    reference_date: date | None = None,
    limit: int | None = None,
) -> list[SyncTarget]:
    """Select mirror ``.day`` files to sync for ``active`` or ``core`` scope."""
    if scope not in {"active", "core"}:
        raise ValueError(f"scope must be 'active' or 'core', got {scope!r}")
    if stale_cutoff_days < 0:
        raise ValueError(f"stale_cutoff_days must be >= 0, got {stale_cutoff_days}")
    if limit is not None and limit < 0:
        raise ValueError(f"limit must be >= 0, got {limit}")
    reference = reference_date or datetime.now(SHANGHAI_TZ).date()
    cutoff = reference - timedelta(days=stale_cutoff_days)
    base = Path(mirror_dir)
    targets: list[SyncTarget] = []
    for exchange, market in (("sh", 1), ("sz", 0)):
        directory = base / "vipdoc" / exchange / "lday"
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.day")):
            if path.is_symlink():
                continue
            stem = path.stem.lower()
            if len(stem) != 8 or stem[:2] != exchange or not stem[2:].isdigit():
                continue
            code = stem[2:]
            if scope == "active":
                if not code.startswith(_ACTIVE_PREFIXES[exchange]):
                    continue
            elif not _is_core_symbol(exchange, code):
                continue
            record = read_last_day_record(path)
            last_date_int = record.date_int if record is not None else None
            last_date: date | None = None
            if last_date_int is not None:
                try:
                    last_date = date_int_to_date(last_date_int)
                except ValueError:
                    last_date = None
            if scope == "active" and not _is_protected_index(exchange, code):
                if last_date is None or last_date < cutoff:
                    continue
            targets.append(
                SyncTarget(
                    market=market,
                    code=code,
                    exchange=exchange,
                    path=path,
                    last_date_int=last_date_int,
                )
            )
    targets.sort(key=lambda target: (target.exchange, target.code))
    if limit is not None:
        targets = targets[:limit]
    return targets


# ---------------------------------------------------------------------------
# Probe and incremental sync
# ---------------------------------------------------------------------------


def _coerce_host(item: HostSpec) -> TdxHost:
    if isinstance(item, TdxHost):
        return item
    host, port = item
    return TdxHost(host=str(host), port=int(port))


def _default_client_factory(host: str, port: int, timeout: float) -> TdxClientLike:
    return Tdx7709Client(host, port, timeout=timeout)


def probe_remote_latest_date(
    hosts: Sequence[HostSpec],
    *,
    timeout: float = 5.0,
    client_factory: TdxClientFactory | None = None,
) -> tuple[str | None, tuple[str, int] | None]:
    """Query ``sh000300`` latest 3 bars and return ``(YYYY-MM-DD, node)``."""
    factory = client_factory or _default_client_factory
    for item in hosts:
        host = _coerce_host(item)
        client: TdxClientLike | None = None
        try:
            client = factory(host.host, host.port, timeout)
            client.connect()
            bars = client.fetch_daily_bars(1, "000300", 0, 3)
            if not bars:
                continue
            latest_int = max(bar.date_int for bar in bars)
            return format_date_int(latest_int), (host.host, host.port)
        except OSError, TdxSyncError, ValueError:
            continue
        finally:
            if client is not None:
                try:
                    client.close()
                except OSError:
                    pass
    return None, None


class _ClientSession:
    """Per-worker long-lived client with one-shot host rotation on failure."""

    def __init__(
        self,
        hosts: Sequence[TdxHost],
        factory: TdxClientFactory,
        timeout: float,
    ) -> None:
        self._hosts = tuple(hosts)
        self._factory = factory
        self._timeout = timeout
        self._host_index = 0
        self._client: TdxClientLike | None = None

    def _connect_current(self) -> TdxClientLike:
        if self._client is not None:
            return self._client
        if not self._hosts:
            raise TdxConnectionError("no TDX hosts available")
        host = self._hosts[self._host_index % len(self._hosts)]
        client = self._factory(host.host, host.port, self._timeout)
        client.connect()
        self._client = client
        return client

    def _drop_current(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                client.close()
            except OSError:
                pass
        if self._hosts:
            self._host_index = (self._host_index + 1) % len(self._hosts)

    def fetch(self, market: int, code: str, count: int) -> list[TdxFetchedBar]:
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                client = self._connect_current()
                return client.fetch_daily_bars(market, code, 0, count)
            except (OSError, TdxSyncError) as exc:
                last_exc = exc
                self._drop_current()
                if attempt == 0:
                    continue
                break
        if last_exc is not None:
            raise last_exc
        raise TdxConnectionError("fetch failed without an exception")

    def close(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                client.close()
            except OSError:
                pass


def _mirror_initialized(mirror: Path) -> bool:
    for exchange in ("sh", "sz"):
        if (mirror / "vipdoc" / exchange / "lday").is_dir():
            return True
    return False


def _mirror_latest_date(mirror: Path) -> str | None:
    record = read_last_day_record(mirror / "vipdoc" / "sh" / "lday" / "sh000300.day")
    if record is None:
        return None
    try:
        return format_date_int(record.date_int)
    except ValueError:
        return None


def _process_single_target(
    session: _ClientSession,
    target: SyncTarget,
    *,
    force: bool,
    remote_latest_int: int,
) -> _TargetOutcome:
    existing = read_last_day_record(target.path)
    if existing is None:
        return _TargetOutcome(target.symbol, "FAILED", error="MISSING_OR_EMPTY_DAY_FILE")
    if not force and existing.date_int >= remote_latest_int:
        return _TargetOutcome(target.symbol, "UP_TO_DATE")
    scale_expected = expected_day_scale(target.market, target.code)
    try:
        bars = session.fetch(target.market, target.code, 10)
        if not bars:
            return _TargetOutcome(target.symbol, "EMPTY")
        latest_fetched = max(bar.date_int for bar in bars)
        if latest_fetched <= existing.date_int:
            return _TargetOutcome(target.symbol, "UP_TO_DATE")
        has_overlap = any(bar.date_int == existing.date_int for bar in bars)
        if not has_overlap:
            for extra_count in (60, 160, 800):
                more = session.fetch(target.market, target.code, extra_count)
                if not more:
                    continue
                bars = more
                if max(bar.date_int for bar in bars) <= existing.date_int:
                    return _TargetOutcome(target.symbol, "UP_TO_DATE")
                if any(bar.date_int == existing.date_int for bar in bars):
                    has_overlap = True
                    break
        if not has_overlap:
            return _TargetOutcome(
                target.symbol,
                "NO_OVERLAP",
                error=(
                    f"NO_OVERLAP_SKIPPED: no fetched bar matches existing T-1 date "
                    f"{existing.date_int}"
                ),
            )
        new_bytes, applied_scale, new_count = verify_scale_and_pack_new_bars(
            existing, bars, expected_scale=scale_expected
        )
        if new_count == 0:
            return _TargetOutcome(target.symbol, "UP_TO_DATE")
        append_day_file_atomic(target.path, new_bytes)
        return _TargetOutcome(
            target.symbol,
            "UPDATED",
            new_bars=new_count,
            scale_fallback=applied_scale != scale_expected,
        )
    except ScaleVerificationError as exc:
        if "NO_OVERLAP_SKIPPED" in str(exc):
            return _TargetOutcome(target.symbol, "NO_OVERLAP", error=str(exc))
        return _TargetOutcome(target.symbol, "FAILED", error=str(exc))
    except (OSError, TdxSyncError, ValueError) as exc:
        return _TargetOutcome(target.symbol, "FAILED", error=f"{type(exc).__name__}: {exc}")


def _process_targets(
    targets: Sequence[SyncTarget],
    *,
    hosts: Sequence[TdxHost],
    factory: TdxClientFactory,
    timeout: float,
    force: bool,
    remote_latest_int: int,
) -> list[_TargetOutcome]:
    session = _ClientSession(hosts, factory, timeout)
    outcomes: list[_TargetOutcome] = []
    try:
        for target in targets:
            outcomes.append(
                _process_single_target(
                    session,
                    target,
                    force=force,
                    remote_latest_int=remote_latest_int,
                )
            )
    finally:
        session.close()
    return outcomes


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp")
    try:
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _maybe_write_status(status_path: Path | None, payload: Mapping[str, Any]) -> None:
    if status_path is not None:
        _write_json_atomic(Path(status_path), payload)


def _now_iso() -> str:
    return datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")


def _empty_counts() -> dict[str, Any]:
    return {
        "target_count": 0,
        "updated_count": 0,
        "up_to_date_count": 0,
        "scale_mismatch_count": 0,
        "skipped_no_overlap_count": 0,
        "skipped_empty_count": 0,
        "failed_count": 0,
        "sample_errors": [],
        "warnings": [],
    }


def sync_tdx_mirror(
    *,
    source_tdx_dir: Path,
    mirror_dir: Path,
    scope: str = "active",
    workers: int = 3,
    force: bool = False,
    include_stale: bool = False,
    timeout: float = 6.0,
    client_factory: TdxClientFactory | None = None,
    status_path: Path | None = None,
    hosts: Sequence[HostSpec] | None = None,
) -> dict[str, Any]:
    """Incrementally sync mirror ``.day`` files from TDX 7709 quote hosts."""
    started_monotonic = time.perf_counter()
    started_at = _now_iso()
    source = Path(source_tdx_dir)
    if not source.is_dir():
        raise TdxSyncError(f"source TDX directory does not exist: {source}")
    mirror = _validate_mirror_dir(mirror_dir)
    _ensure_disjoint(source, mirror)

    bootstrap_result: dict[str, Any] | None = None
    if not _mirror_initialized(mirror):
        bootstrap_result = bootstrap_mirror(source, mirror)

    if hosts is not None:
        resolved_hosts = [_coerce_host(item) for item in hosts]
    else:
        resolved_hosts = parse_connect_cfg_hosts(source / "connect.cfg")
    factory: TdxClientFactory = client_factory or _default_client_factory
    remote_latest_date, remote_host = probe_remote_latest_date(
        resolved_hosts, timeout=timeout, client_factory=factory
    )
    mirror_before_date = _mirror_latest_date(mirror)
    base: dict[str, Any] = {
        **_governance_fields(),
        "scope": scope,
        "source_tdx_dir": str(source),
        "mirror_dir": str(mirror),
        "started_at": started_at,
        "remote_latest_date": remote_latest_date,
        "remote_host": list(remote_host) if remote_host is not None else None,
        "mirror_before_date": mirror_before_date,
        "bootstrap": bootstrap_result,
    }

    if remote_latest_date is None:
        summary: dict[str, Any] = {
            **base,
            "ok": False,
            "skipped": False,
            "reason": "NO_REMOTE_HOST_REACHABLE",
            "completed_at": _now_iso(),
            "elapsed_seconds": round(time.perf_counter() - started_monotonic, 3),
            "mirror_after_date": _mirror_latest_date(mirror),
            **_empty_counts(),
            "sample_errors": ["NO_REMOTE_HOST_REACHABLE"],
        }
        _maybe_write_status(status_path, summary)
        return summary

    if not force and mirror_before_date is not None and mirror_before_date >= remote_latest_date:
        summary = {
            **base,
            "ok": True,
            "skipped": True,
            "reason": "UP_TO_DATE",
            "completed_at": _now_iso(),
            "elapsed_seconds": round(time.perf_counter() - started_monotonic, 3),
            "mirror_after_date": mirror_before_date,
            **_empty_counts(),
        }
        _maybe_write_status(status_path, summary)
        return summary

    remote_latest_int = int(remote_latest_date.replace("-", ""))
    reference_date = datetime.now(SHANGHAI_TZ).date()
    targets = select_sync_targets(
        mirror,
        scope=scope,
        stale_cutoff_days=10**6 if include_stale else 90,
        reference_date=reference_date,
    )
    outcomes: list[_TargetOutcome] = []
    if targets:
        worker_count = max(1, min(workers, 4, len(targets)))
        chunks = [targets[index::worker_count] for index in range(worker_count)]
        with ThreadPoolExecutor(
            max_workers=worker_count, thread_name_prefix="tdx-sync"
        ) as executor:
            futures = [
                executor.submit(
                    _process_targets,
                    chunk,
                    hosts=resolved_hosts,
                    factory=factory,
                    timeout=timeout,
                    force=force,
                    remote_latest_int=remote_latest_int,
                )
                for chunk in chunks
            ]
            for future in as_completed(futures):
                outcomes.extend(future.result())
    outcomes.sort(key=lambda outcome: outcome.symbol)

    updated_count = sum(1 for outcome in outcomes if outcome.kind == "UPDATED")
    up_to_date_count = sum(1 for outcome in outcomes if outcome.kind == "UP_TO_DATE")
    scale_mismatch_count = sum(1 for outcome in outcomes if outcome.scale_fallback)
    no_overlap_count = sum(1 for outcome in outcomes if outcome.kind == "NO_OVERLAP")
    empty_count = sum(1 for outcome in outcomes if outcome.kind == "EMPTY")
    failed_count = sum(1 for outcome in outcomes if outcome.kind == "FAILED")
    sample_errors = [
        f"{outcome.symbol}: {outcome.error}" for outcome in outcomes if outcome.error is not None
    ][:10]
    warnings = [
        *[
            f"{outcome.symbol}: T-1 measured scale differs from expected; applied measured scale"
            for outcome in outcomes
            if outcome.scale_fallback
        ],
        *[
            f"{outcome.symbol}: EMPTY_RESPONSE (likely delisted or retired)"
            for outcome in outcomes
            if outcome.kind == "EMPTY"
        ],
    ][:10]

    if failed_count and updated_count:
        reason = "PARTIAL_FAILURE"
    elif failed_count:
        reason = "FAILED"
    elif no_overlap_count:
        reason = "NO_OVERLAP_SKIPPED"
    elif updated_count:
        reason = "SYNCED"
    elif up_to_date_count or not targets:
        reason = "UP_TO_DATE"
    else:
        reason = "EMPTY_RESPONSE"
    ok = (
        failed_count == 0
        and no_overlap_count == 0
        and (updated_count > 0 or up_to_date_count > 0 or not targets)
    )
    summary = {
        **base,
        "ok": ok,
        "skipped": False,
        "reason": reason,
        "completed_at": _now_iso(),
        "elapsed_seconds": round(time.perf_counter() - started_monotonic, 3),
        "mirror_after_date": _mirror_latest_date(mirror),
        "target_count": len(targets),
        "updated_count": updated_count,
        "up_to_date_count": up_to_date_count,
        "scale_mismatch_count": scale_mismatch_count,
        "skipped_no_overlap_count": no_overlap_count,
        "skipped_empty_count": empty_count,
        "failed_count": failed_count,
        "sample_errors": sample_errors,
        "warnings": warnings,
    }
    _maybe_write_status(status_path, summary)
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _emit_json(payload: Mapping[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Zero-GUI Tongdaxin 7709 background auto-sync engine"
    )
    parser.add_argument("--source-tdx", default=str(DEFAULT_SOURCE_TDX_DIR))
    parser.add_argument("--mirror-dir", default=str(DEFAULT_MIRROR_DIR))
    parser.add_argument("--scope", choices=("active", "core"), default="active")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=6.0)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--include-stale", action="store_true")
    parser.add_argument("--probe-only", action="store_true")
    parser.add_argument("--bootstrap-only", action="store_true")
    parser.add_argument("--status-path", default=None)
    args = parser.parse_args(argv)
    source = Path(str(args.source_tdx))
    mirror = Path(str(args.mirror_dir))
    status_path = Path(str(args.status_path)) if args.status_path else None

    if args.probe_only:
        hosts = parse_connect_cfg_hosts(source / "connect.cfg")
        latest, node = probe_remote_latest_date(hosts, timeout=float(args.timeout))
        payload: dict[str, Any] = {
            **_governance_fields(),
            "ok": latest is not None,
            "remote_latest_date": latest,
            "remote_host": list(node) if node is not None else None,
        }
        _emit_json(payload)
        return 0 if latest is not None else 1

    if args.bootstrap_only:
        result = bootstrap_mirror(source, mirror)
        _emit_json(result)
        return 0

    result = sync_tdx_mirror(
        source_tdx_dir=source,
        mirror_dir=mirror,
        scope=str(args.scope),
        workers=int(args.workers),
        force=bool(args.force),
        include_stale=bool(args.include_stale),
        timeout=float(args.timeout),
        status_path=status_path,
    )
    _emit_json(result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
