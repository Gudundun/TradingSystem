"""Pluggable market-data protocols and Tencent K-line fetch/cache.

The Tencent endpoint returns ``[date, open, close, high, low, volume_lots]``
and **no amount**. Amount is never fabricated: ``amount`` is always ``None``
and explicitly tagged ``UNKNOWN_TENCENT_NO_AMOUNT``. Callers must treat
amount-based lights as unavailable when only Tencent rows are present.

Data red lines inherited from IDEA-007:

- Index series use split-free index levels; ETFs and single stocks must use
  back-adjusted (``hfq`` / ``back_adjust_factor``) series, never unadjusted
  bars.
- Series with different price units or bases must never be spliced into one
  rolling window.
- Missing amounts stay ``None``; never fabricate ``amount``.
- Adjustment factors must begin at ``ipo_date`` (see the shared PIT reader).
- External providers are pluggable and rate-limit/outage tolerant; the default
  Tencent host is the stable ``ifzq.gtimg.cn`` with explicit timeouts and
  redirects disabled.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from datetime import date
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from trading_system.market_radar.market_dashboard import BarRow, Series
from trading_system.market_radar.market_engine import BreadthSnapshot

BASE_URL = "https://ifzq.gtimg.cn/appstock/app/fqkline/get"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TradingSystem-market-radar"
CACHE_SCHEMA = "idea007.tencent-cache@0.1"
AMOUNT_STATUS_UNKNOWN = "UNKNOWN_TENCENT_NO_AMOUNT"
SPLIT_LIKE_JUMP_THRESHOLD = -0.22

Transport = Callable[[urllib.request.Request, float], bytes]


@runtime_checkable
class MarketIndexProvider(Protocol):
    """Read-only provider of broad-market index daily series."""

    def index_series(
        self,
        code: str,
        *,
        start: date | None = None,
        end: date | None = None,
    ) -> Series: ...


@runtime_checkable
class SectorSeriesProvider(Protocol):
    """Read-only provider of industry/sector daily series."""

    def sector_series(
        self,
        code: str,
        *,
        start: date | None = None,
        end: date | None = None,
    ) -> Series: ...


@runtime_checkable
class MarketBreadthProvider(Protocol):
    """Read-only provider of a point-in-time market breadth snapshot."""

    def breadth_at(self, t: date) -> BreadthSnapshot: ...


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so data fetches cannot be silently rerouted."""

    def redirect_request(
        self,
        req: object,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        del req, fp, code, msg, headers, newurl
        return None


def _default_transport(request: urllib.request.Request, timeout: float) -> bytes:
    opener = urllib.request.build_opener(_NoRedirectHandler())
    with opener.open(request, timeout=timeout) as response:
        return cast(bytes, response.read())


def _request(
    param: str,
    *,
    timeout: float = 20.0,
    transport: Transport | None = None,
) -> dict[str, Any]:
    url = f"{BASE_URL}?param={urllib.parse.quote(param, safe=',')}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    raw_body = (transport or _default_transport)(request, timeout)
    raw_payload: object = json.loads(raw_body.decode("utf-8"))
    if not isinstance(raw_payload, dict):
        raise RuntimeError("Tencent payload must be a JSON object")
    payload = cast(dict[str, Any], raw_payload)
    if payload.get("code") not in (0, "0"):
        raise RuntimeError(f"Tencent error code={payload.get('code')} msg={payload.get('msg')}")
    return payload


def _rows_for(payload: dict[str, Any], symbol: str, fq: str) -> list[list[str]]:
    data: object = payload.get("data", {})
    item = data.get(symbol, {}) if isinstance(data, dict) else {}
    key = "hfqday" if fq == "hfq" else "day"
    rows = item.get(key) if isinstance(item, dict) else None
    if rows is None and fq == "hfq" and isinstance(item, dict):
        rows = item.get("day")
    if not isinstance(rows, list):
        raise RuntimeError(f"Tencent payload has no {key} rows for {symbol}")
    return cast(list[list[str]], rows)


def _to_rows(rows: Iterable[list[str]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        if len(row) < 6:
            continue
        day, open_, close, high, low, volume = row[:6]
        try:
            out.append(
                {
                    "trade_date": day,
                    "open": float(open_),
                    "close": float(close),
                    "high": float(high),
                    "low": float(low),
                    "volume_lots": float(volume),
                    # Tencent returns no amount; never fabricate it.
                    "amount": None,
                    "amount_status": AMOUNT_STATUS_UNKNOWN,
                }
            )
        except ValueError:
            continue
    out.sort(key=lambda item: item["trade_date"])
    return out


def fetch_symbol(
    symbol: str,
    *,
    fq: str = "",
    segments: Iterable[tuple[str, str]] = (),
    delay: float = 0.3,
    transport: Transport | None = None,
) -> dict[str, Any]:
    merged: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for start, end in segments:
        param = f"{symbol},day,{start},{end},640,{fq}"
        try:
            payload = _request(param, transport=transport)
            for row in _to_rows(_rows_for(payload, symbol, fq)):
                merged[row["trade_date"]] = row
        except Exception as exc:  # noqa: BLE001 - record and continue segments
            errors.append(f"{start}..{end}: {type(exc).__name__}: {exc}")
        time.sleep(delay)
    return {
        "symbol": symbol,
        "fq": fq or "none",
        "amount_status": AMOUNT_STATUS_UNKNOWN,
        "rows": [merged[key] for key in sorted(merged)],
        "errors": errors,
    }


def cache_is_valid(
    cache: dict[str, Any] | None,
    symbols: Iterable[str],
    min_last_date: str,
) -> bool:
    if not cache or cache.get("schema") != CACHE_SCHEMA:
        return False
    items = cache.get("items", {})
    for symbol in symbols:
        item = items.get(symbol)
        if not item or not item.get("rows"):
            return False
        if item["rows"][-1]["trade_date"] < min_last_date:
            return False
    return True


def load_or_fetch(
    cache_path: Path,
    *,
    indices: dict[str, str],
    etfs: dict[str, str],
    segments: list[tuple[str, str]],
    min_last_date: str,
    refresh: bool = False,
    delay: float = 0.3,
    transport: Transport | None = None,
) -> dict[str, Any]:
    cache: dict[str, Any] | None = None
    if cache_path.exists() and not refresh:
        try:
            raw_cache: object = json.loads(cache_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            raw_cache = None
        if isinstance(raw_cache, dict):
            cache = cast(dict[str, Any], raw_cache)
    all_symbols = list(indices.values()) + list(etfs.values())
    if cache_is_valid(cache, all_symbols, min_last_date):
        assert cache is not None
        cache["cache_status"] = "REUSED"
        return cache

    items: dict[str, Any] = {}
    for code, symbol in indices.items():
        item = fetch_symbol(symbol, fq="", segments=segments, delay=delay, transport=transport)
        item["canonical"] = code
        items[symbol] = item
    for code, symbol in etfs.items():
        item = fetch_symbol(symbol, fq="hfq", segments=segments, delay=delay, transport=transport)
        item["canonical"] = code
        items[symbol] = item
    payload = {
        "schema": CACHE_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_1_CANDIDATE_UNCALIBRATED",
        "fetched_at_local": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "segments": [list(seg) for seg in segments],
        "amount_available": False,
        "amount_status": AMOUNT_STATUS_UNKNOWN,
        "amount_note": (
            "Tencent daily rows are [date, open, close, high, low, volume_lots]; "
            "amount is intentionally null and must not be fabricated."
        ),
        "items": items,
        "cache_status": "FETCHED",
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def to_series(item: dict[str, Any]) -> Series:
    bars = [
        BarRow(date.fromisoformat(row["trade_date"]), row["close"], None)
        for row in item["rows"]
        if row.get("close") is not None
    ]
    return Series(item.get("canonical") or item["symbol"], bars)


def find_suspicious_unadjusted_jumps(
    series: Series,
    *,
    threshold: float = SPLIT_LIKE_JUMP_THRESHOLD,
) -> list[tuple[date, float]]:
    """Flag close-to-close moves below ``threshold`` (default ``< -22%``).

    Unadjusted ETF/stock series with splits create fake single-day crashes;
    the red-line guard asserts adjusted series return an empty list.
    """
    out: list[tuple[date, float]] = []
    for i in range(1, len(series.bars)):
        p0 = series.closes[i - 1]
        p1 = series.closes[i]
        if p0 is None or p1 is None or p0 <= 0:
            continue
        change = p1 / p0 - 1.0
        if change < threshold:
            out.append((series.dates[i], change))
    return out


def overlap_check(
    local_closes: dict[str, float | None],
    cache: dict[str, Any],
    canonical_by_symbol: dict[str, str],
    check_date: str = "2026-09-29",
    *,
    abs_tol: float = 0.05,
    rel_tol: float = 0.0001,
) -> dict[str, Any]:
    items = cache.get("items", {})
    results: dict[str, Any] = {}
    all_ok = True
    for symbol, canonical in canonical_by_symbol.items():
        local = local_closes.get(canonical)
        rows = items.get(symbol, {}).get("rows", [])
        remote = next((row["close"] for row in rows if row["trade_date"] == check_date), None)
        if local is None or remote is None:
            results[canonical] = {
                "local": local,
                "tencent": remote,
                "abs_diff": None,
                "rel_diff": None,
                "ok": False,
                "reason": "missing local or remote close",
            }
            all_ok = False
            continue
        abs_diff = abs(local - remote)
        rel_diff = abs_diff / abs(local) if local else None
        ok = abs_diff < abs_tol or (rel_diff is not None and rel_diff < rel_tol)
        all_ok = all_ok and ok
        results[canonical] = {
            "local": local,
            "tencent": remote,
            "abs_diff": abs_diff,
            "rel_diff": rel_diff,
            "ok": ok,
        }
    return {
        "check_date": check_date,
        "abs_tolerance": abs_tol,
        "rel_tolerance": rel_tol,
        "all_ok": all_ok,
        "items": results,
    }
