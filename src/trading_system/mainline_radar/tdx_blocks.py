"""Offline TDX block and daily-bar readers for the mainline radar.

Membership caveat: ``infoharbor_block.dat`` is a current TDX snapshot. Using it
for an earlier date is a backcast proxy, never point-in-time historical
membership. Every downstream output must carry
``MEMBERSHIP_POLICY_BACKCAST`` explicitly.
"""

from __future__ import annotations

import math
import re
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from trading_system.mainline_radar.config import required_section, resolve_config

MEMBERSHIP_POLICY_BACKCAST = "TDX_CURRENT_MEMBERSHIP_SNAPSHOT_BACKCAST"
_TDX_MARKET_SUFFIX = {"0": "SZ", "1": "SH", "2": "BJ"}
_DAY_RECORD = struct.Struct("<IIIIIfII")
_DAY_RECORD_SIZE = 32


@dataclass(frozen=True)
class DailyBar:
    """Daily OHLCV bar used by the offline radar (plain float, research only)."""

    trade_date: date
    close: float
    amount: float = 0.0
    volume: float = 0.0
    open: float | None = None
    high: float | None = None
    low: float | None = None
    status: str = "TRADED"

    def __post_init__(self) -> None:
        if self.status not in {"TRADED", "SUSPENDED", "NO_DATA"}:
            raise ValueError(f"unknown bar status {self.status!r}")
        if not math.isfinite(self.close) or self.close <= 0:
            raise ValueError("bar close must be finite and > 0")
        if not math.isfinite(self.amount) or self.amount < 0:
            raise ValueError("bar amount must be finite and >= 0")
        if not math.isfinite(self.volume) or self.volume < 0:
            raise ValueError("bar volume must be finite and >= 0")
        for name, value in (
            ("open", self.open),
            ("high", self.high),
            ("low", self.low),
        ):
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError(f"bar {name} must be finite and > 0")
        if self.high is not None and self.low is not None and self.high < self.low:
            raise ValueError("bar high must be >= low")

    def high_or_close(self) -> float:
        return self.close if self.high is None else self.high

    def low_or_close(self) -> float:
        return self.close if self.low is None else self.low


@dataclass(frozen=True)
class TdxBlock:
    """One TDX concept/industry block parsed from ``infoharbor_block.dat``."""

    block_id: str
    prefix: str
    name: str
    index_code: str
    member_codes: tuple[str, ...]


def truncate_bars(bars: Sequence[DailyBar], as_of_date: date | None = None) -> tuple[DailyBar, ...]:
    """Keep only bars with ``trade_date <= as_of_date``, sorted and deduplicated."""
    selected = [bar for bar in bars if as_of_date is None or bar.trade_date <= as_of_date]
    by_date = {bar.trade_date: bar for bar in selected}
    return tuple(by_date[key] for key in sorted(by_date))


def _parse_member_token(token: str) -> str | None:
    cleaned = token.strip()
    if "#" not in cleaned:
        return None
    market, code = cleaned.split("#", 1)
    suffix = _TDX_MARKET_SUFFIX.get(market.strip())
    code = code.strip()
    if suffix is None or not code:
        return None
    return f"{code}.{suffix}"


def parse_infoharbor_blocks(content: bytes | str) -> tuple[TdxBlock, ...]:
    """Parse GB18030 TDX block text into immutable :class:`TdxBlock` records."""
    text = content.decode("gb18030") if isinstance(content, bytes) else content
    raw_blocks: list[tuple[str, str, str, str, list[str]]] = []
    current: tuple[str, str, str, str, list[str]] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#") and "_" in line:
            header_fields = [field.strip() for field in line.split(",")]
            header = header_fields[0]
            prefix, name = header[1:].split("_", 1)
            prefix = prefix.strip().upper()
            name = name.strip()
            index_code = header_fields[2].strip() if len(header_fields) >= 3 else ""
            members: list[str] = []
            current = (f"{prefix}_{name}", prefix, name, index_code, members)
            raw_blocks.append(current)
            continue
        if current is None or "#" not in line:
            continue
        for token in line.split(","):
            code = _parse_member_token(token)
            if code is not None and code not in current[4]:
                current[4].append(code)

    return tuple(
        TdxBlock(
            block_id=block_id,
            prefix=prefix,
            name=name,
            index_code=index_code,
            member_codes=tuple(members),
        )
        for block_id, prefix, name, index_code, members in raw_blocks
        if name
    )


def parse_infoharbor_block_dat(path: Path | str) -> tuple[TdxBlock, ...]:
    """Read and parse a TDX ``infoharbor_block.dat`` file."""
    return parse_infoharbor_blocks(Path(path).read_bytes())


def read_infoharbor_blocks(path: Path | str) -> tuple[TdxBlock, ...]:
    """Alias for :func:`parse_infoharbor_block_dat`."""
    return parse_infoharbor_block_dat(path)


def _compact_name(name: str) -> str:
    return re.sub(r"\s+", "", name).upper()


def filter_research_blocks(
    blocks: Sequence[TdxBlock],
    config: Mapping[str, Any] | None = None,
    *,
    extra_prefixes: Sequence[str] = (),
) -> tuple[TdxBlock, ...]:
    """Keep GN concepts (plus explicitly requested prefixes), excluding noise."""
    cfg = resolve_config(config)
    section = required_section(cfg, "block_filters")
    allowed = {
        str(prefix).strip().upper()
        for prefix in section.get("allowed_prefixes", ["GN"])
        if str(prefix).strip()
    }
    allowed.update(
        str(prefix).strip().upper()
        for prefix in section.get("included_prefixes", [])
        if str(prefix).strip()
    )
    allowed.update(prefix.strip().upper() for prefix in extra_prefixes if prefix.strip())
    excluded_raw = section.get("excluded_name_tokens", [])
    excluded = [_compact_name(str(token)) for token in excluded_raw if str(token).strip()]
    min_members = int(float(section.get("min_members", 5)))
    max_members = int(float(section.get("max_members", 450)))

    kept: list[TdxBlock] = []
    for block in blocks:
        if block.prefix.upper() not in allowed:
            continue
        member_count = len(dict.fromkeys(block.member_codes))
        if member_count < min_members or member_count > max_members:
            continue
        compact = _compact_name(block.name)
        if any(token and token in compact for token in excluded):
            continue
        kept.append(block)
    return tuple(kept)


def read_tdx_day_bars(
    path: Path | str,
    *,
    as_of_date: date | None = None,
    max_bars: int | None = None,
) -> list[DailyBar]:
    """Read TDX 32-byte ``.day`` records with a strict ``<= as_of_date`` cutoff."""
    if max_bars is not None and max_bars <= 0:
        raise ValueError("max_bars must be > 0 when supplied")
    payload = Path(path).read_bytes()
    if len(payload) % _DAY_RECORD_SIZE != 0:
        raise ValueError(
            f"invalid .day size {len(payload)}; expected a multiple of {_DAY_RECORD_SIZE}"
        )
    bars: list[DailyBar] = []
    for offset in range(0, len(payload), _DAY_RECORD_SIZE):
        day_int, open_i, high_i, low_i, close_i, amount, volume, _reserved = (
            _DAY_RECORD.unpack_from(payload, offset)
        )
        year, month, day_of_month = (
            day_int // 10000,
            (day_int // 100) % 100,
            day_int % 100,
        )
        try:
            trade_date = date(year, month, day_of_month)
        except ValueError as exc:
            raise ValueError(
                f"invalid trade date {day_int} at record {offset // _DAY_RECORD_SIZE}"
            ) from exc
        prices = {
            "open": open_i / 100.0,
            "high": high_i / 100.0,
            "low": low_i / 100.0,
            "close": close_i / 100.0,
        }
        if any(not math.isfinite(value) or value <= 0 for value in prices.values()):
            raise ValueError(f"non-positive OHLC at record {offset // _DAY_RECORD_SIZE}")
        bar = DailyBar(
            trade_date=trade_date,
            close=prices["close"],
            amount=float(amount),
            volume=float(volume),
            open=prices["open"],
            high=prices["high"],
            low=prices["low"],
        )
        if as_of_date is None or bar.trade_date <= as_of_date:
            bars.append(bar)
    bars.sort(key=lambda bar: bar.trade_date)
    if max_bars is not None:
        bars = bars[-max_bars:]
    return bars
