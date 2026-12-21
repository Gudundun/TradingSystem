#!/usr/bin/env python3
"""Polite public-data fetcher + local cache for IDEA-007 Milestone 3.

Sources (all free public endpoints):
  * Eastmoney RPTA_WEB_TREASURYYIELD (CN/US treasury yields)
  * CSIndex index-perf (broad indices, PE-TTM, total-return indices)
  * Eastmoney RPTA_RZRQ_LSHJ (margin balance history)
  * Eastmoney RPT_ECONOMY_CURRENCY_SUPPLY (M1/M2), RPT_ECONOMY_PMI (PMI)
  * Eastmoney RPTA_WEB_RATE (LPR), RPT_ECONOMY_DEPOSIT_RATE (PBOC deposit benchmark)
  * Eastmoney RPTA_APP_IPOAPPLY (IPO listing rhythm / first-day break proxy)

Single-threaded; minimum interval >= 0.35s; retries with exponential backoff
(max 3 retries).  No amount is fabricated for Tencent-style rows; missing
fields stay ``null``.  Run with ``--refresh`` to re-fetch; otherwise an
existing valid cache is reused offline.
"""

from __future__ import annotations

import argparse
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, cast

DEFAULT_CACHE = Path(__file__).resolve().parents[3] / "outputs" / "macro_cycle_cache.json"
CACHE_SCHEMA = "idea007.macro-cycle-cache@0.1"
LABELS = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V2_MACRO_CANDIDATE_UNCALIBRATED",
}
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) IDEA-007-research",
    "Referer": "https://data.eastmoney.com/",
}
CSINDEX_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) IDEA-007-research",
    "Referer": "https://www.csindex.com.cn/",
    "Accept": "application/json, text/plain, */*",
}
TOKEN = "894050c76af8597a853f5b408b759f5d"
DANJUAN_CODES = ["SH000300", "SH000016", "SH000922"]
DANJUAN_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) IDEA-007-research",
    "Referer": "https://danjuanfunds.com/",
    "Accept": "application/json",
}
CSINDEX_CODES = ["000300", "H00300", "000016", "H00016", "000922", "H00922"]
CSINDEX_SEGMENTS = [
    ("20100101", "20131231"),
    ("20140101", "20171231"),
    ("20180101", "20211231"),
    ("20220101", "20241231"),
    ("20250101", "20261231"),
]


class RateLimitedError(RuntimeError):
    """Raised immediately when the upstream endpoint returns HTTP 403."""


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return number if math.isfinite(number) else None


def _iso_day(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    elif len(text) >= 10 and text[4] == "-" and text[7] == "-":
        text = text[:10]
    else:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _iso_month(value: Any) -> str | None:
    day = _iso_day(value)
    return day[:7] if day else None


class PoliteFetcher:
    """Sequential HTTP JSON fetcher with rate limiting and bounded retries."""

    def __init__(
        self,
        *,
        min_interval: float = 0.35,
        max_retries: int = 3,
        timeout: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        opener: Callable[[urllib.request.Request, float], Any] | None = None,
    ) -> None:
        self.min_interval = max(0.0, float(min_interval))
        self.max_retries = max(0, int(max_retries))
        self.timeout = float(timeout)
        self._clock = clock
        self._sleep = sleep
        self._last_request: float | None = None
        self.request_count = 0
        self._opener = opener or self._default_open

    @staticmethod
    def _default_open(request: urllib.request.Request, timeout: float) -> bytes:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return cast(bytes, response.read())

    def _pace(self) -> None:
        now = self._clock()
        if self._last_request is not None:
            wait = self.min_interval - (now - self._last_request)
            if wait > 0:
                self._sleep(wait)

    def get_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        label: str = "",
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._pace()
            started = time.perf_counter()
            try:
                request = urllib.request.Request(url, headers=headers or HEADERS)
                raw = self._opener(request, self.timeout)
                self._last_request = self._clock()
                self.request_count += 1
                parsed: object = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError(f"expected JSON object for {label or 'request'}")
                payload = {str(key): value for key, value in parsed.items()}
                print(
                    f"[fetch] {label or 'request'} attempt={attempt + 1} "
                    f"bytes={len(raw)} elapsed={time.perf_counter() - started:.2f}s",
                    flush=True,
                )
                return payload
            except Exception as exc:  # noqa: BLE001 - retried below
                self._last_request = self._clock()
                self.request_count += 1
                last_error = exc
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 403:
                    print(
                        f"[fetch] {label or 'request'} HTTP 403 rate limit; no retry",
                        flush=True,
                    )
                    raise RateLimitedError(
                        f"fetch stopped on HTTP 403 rate limit: {label}"
                    ) from exc
                if attempt >= self.max_retries:
                    break
                backoff = 1.0 * (2**attempt)
                print(
                    f"[fetch] {label or 'request'} attempt={attempt + 1} FAILED "
                    f"{type(exc).__name__}: {exc}; backoff={backoff}s",
                    flush=True,
                )
                self._sleep(backoff)
        raise RuntimeError(
            f"fetch failed after {self.max_retries + 1} attempts: {label}: {last_error}"
        )


# ---------------------------------------------------------------------------
# Eastmoney treasury yields
# ---------------------------------------------------------------------------
def fetch_treasury(fetcher: PoliteFetcher, *, max_pages: int = 20) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    page = 1
    while page <= max_pages:
        url = (
            "https://datacenter.eastmoney.com/api/data/get?"
            f"type=RPTA_WEB_TREASURYYIELD&sty=ALL&st=SOLAR_DATE&sr=-1&p={page}"
            f"&ps=500&token={TOKEN}"
        )
        payload = fetcher.get_json(url, label=f"treasury p{page}")
        result = payload.get("result") or {}
        rows = result.get("data") or []
        if not rows:
            break
        for row in rows:
            day = _iso_day(row.get("SOLAR_DATE"))
            if not day:
                continue
            merged[day] = {
                "date": day,
                "cn_2y": _num(row.get("EMM00588704")),
                "cn_5y": _num(row.get("EMM00166462")),
                "cn_10y": _num(row.get("EMM00166466")),
                "cn_30y": _num(row.get("EMM00166469")),
                "us_10y": _num(row.get("EMG00001310")),
            }
        if rows[-1].get("SOLAR_DATE", "")[:10] < "2007-01-01":
            break
        page += 1
    return [merged[key] for key in sorted(merged)]


# ---------------------------------------------------------------------------
# CSIndex daily performance / PE / total return
# ---------------------------------------------------------------------------
def _clean_csindex_rows(rows: list[dict[str, Any]], segment_start: str) -> list[dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        day = row.get("trade_date")
        if not day:
            continue
        if date.fromisoformat(day).weekday() >= 5:
            continue
        by_date[day] = row
    ordered = [by_date[key] for key in sorted(by_date)]
    cleaned: list[dict[str, Any]] = []
    for i, row in enumerate(ordered):
        if row["trade_date"] == segment_start and i + 1 < len(ordered):
            nxt = ordered[i + 1]
            same = (
                row.get("close") == nxt.get("close")
                and row.get("change") == nxt.get("change")
                and row.get("change_pct") == nxt.get("change_pct")
                and row.get("trading_value") == nxt.get("trading_value")
            )
            if same:
                # The API duplicates the first trading day onto a holiday
                # startDate; drop the holiday artifact.
                continue
        cleaned.append(row)
    return cleaned


def _csindex_clean_rows(data: list[dict[str, Any]], start: str) -> list[dict[str, Any]]:
    raw_rows = []
    for row in data:
        day = _iso_day(row.get("tradeDate"))
        if not day:
            continue
        raw_rows.append(
            {
                "trade_date": day,
                "close": _num(row.get("close")),
                "change": _num(row.get("change")),
                "change_pct": _num(row.get("changePct")),
                "trading_value": _num(row.get("tradingValue")),
                "pe_ttm": _num(row.get("peg")),
            }
        )
    seg_start_iso = f"{start[:4]}-{start[4:6]}-{start[6:]}"
    return _clean_csindex_rows(raw_rows, seg_start_iso)


def fetch_csindex(
    fetcher: PoliteFetcher,
    *,
    partial_path: Path | None = None,
    segment_delay: float = 0.0,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch csindex segments; persist each successful segment if partial_path.

    A 403 is treated as rate limiting: the segment is recorded as failed and
    the caller may retry later; completed segments are reused from disk.
    """
    partial: dict[str, Any] = {}
    if partial_path is not None and partial_path.exists():
        try:
            loaded: object = json.loads(partial_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                partial = {str(key): value for key, value in loaded.items()}
        except OSError, json.JSONDecodeError:
            partial = {}
    rate_limited = False
    for code in CSINDEX_CODES:
        partial.setdefault(code, {})
        for start, end in CSINDEX_SEGMENTS:
            key = f"{start}-{end}"
            if partial[code].get(key):
                continue
            url = (
                "https://www.csindex.com.cn/csindex-home/perf/index-perf?"
                f"indexCode={code}&startDate={start}&endDate={end}"
            )
            try:
                payload = fetcher.get_json(
                    url,
                    headers=CSINDEX_HEADERS,
                    label=f"csindex {code} {start[:4]}-{end[:4]}",
                )
                partial[code][key] = _csindex_clean_rows(payload.get("data") or [], start)
                if partial_path is not None:
                    partial_path.parent.mkdir(parents=True, exist_ok=True)
                    partial_path.write_text(
                        json.dumps(partial, ensure_ascii=False), encoding="utf-8"
                    )
            except RateLimitedError as exc:
                partial.setdefault("_errors", {}).setdefault(code, {})[key] = str(exc)[:200]
                print(f"[csindex] {code} {key} HTTP 403; stopping retries", flush=True)
                rate_limited = True
                break
            except Exception as exc:  # noqa: BLE001 - record and continue
                partial.setdefault("_errors", {}).setdefault(code, {})[key] = str(exc)[:200]
                print(f"[csindex] {code} {key} FAILED: {type(exc).__name__}: {exc}", flush=True)
            if segment_delay > 0:
                time.sleep(segment_delay)
        if rate_limited:
            break
    out: dict[str, list[dict[str, Any]]] = {}
    for code in CSINDEX_CODES:
        merged: dict[str, dict[str, Any]] = {}
        for seg_rows in partial.get(code, {}).values():
            for row in seg_rows:
                merged[row["trade_date"]] = row
        out[code] = [merged[key] for key in sorted(merged)]
    return out


# ---------------------------------------------------------------------------
# Eastmoney margin balance history
# ---------------------------------------------------------------------------
def fetch_margin(fetcher: PoliteFetcher, *, max_pages: int = 20) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    page = 1
    while page <= max_pages:
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get?"
            "reportName=RPTA_RZRQ_LSHJ&columns=DIM_DATE,LTSZ,RZYE,RZYEZB,RQYE,RZRQYE"
            f"&source=WEB&client=WEB&pageNumber={page}&pageSize=500&sortColumns=DIM_DATE"
            f"&sortTypes=-1&token={TOKEN}"
        )
        payload = fetcher.get_json(url, label=f"margin p{page}")
        result = payload.get("result") or {}
        rows = result.get("data") or []
        if not rows:
            break
        for row in rows:
            day = _iso_day(row.get("DIM_DATE"))
            if not day:
                continue
            merged[day] = {
                "date": day,
                "ltsz": _num(row.get("LTSZ")),
                "rzye": _num(row.get("RZYE")),
                "rzyezb_pct": _num(row.get("RZYEZB")),
                "rqye": _num(row.get("RQYE")),
                "rzrqye": _num(row.get("RZRQYE")),
            }
        if rows[-1].get("DIM_DATE", "")[:10] < "2010-01-01":
            break
        page += 1
    return [merged[key] for key in sorted(merged)]


# ---------------------------------------------------------------------------
# Eastmoney monthly macro (M1/M2, PMI), LPR, deposit benchmark
# ---------------------------------------------------------------------------
def fetch_money_supply(fetcher: PoliteFetcher) -> list[dict[str, Any]]:
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        "reportName=RPT_ECONOMY_CURRENCY_SUPPLY&columns=REPORT_DATE,BASIC_CURRENCY_SAME,"
        f"CURRENCY_SAME&source=WEB&client=WEB&pageNumber=1&pageSize=300"
        f"&sortColumns=REPORT_DATE&sortTypes=-1&token={TOKEN}"
    )
    rows = (fetcher.get_json(url, label="money_supply").get("result") or {}).get("data") or []
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        month = _iso_month(row.get("REPORT_DATE"))
        if not month:
            continue
        m2 = _num(row.get("BASIC_CURRENCY_SAME"))
        m1 = _num(row.get("CURRENCY_SAME"))
        out[month] = {
            "report_month": month,
            "m2_yoy": m2,
            "m1_yoy": m1,
            "m1_m2_scissors": (m1 - m2) if (m1 is not None and m2 is not None) else None,
        }
    return [out[key] for key in sorted(out)]


def fetch_pmi(fetcher: PoliteFetcher) -> list[dict[str, Any]]:
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        "reportName=RPT_ECONOMY_PMI&columns=REPORT_DATE,MAKE_INDEX,NMAKE_INDEX"
        f"&source=WEB&client=WEB&pageNumber=1&pageSize=300"
        f"&sortColumns=REPORT_DATE&sortTypes=-1&token={TOKEN}"
    )
    rows = (fetcher.get_json(url, label="pmi").get("result") or {}).get("data") or []
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        month = _iso_month(row.get("REPORT_DATE"))
        if not month:
            continue
        out[month] = {
            "report_month": month,
            "pmi_mfg": _num(row.get("MAKE_INDEX")),
            "pmi_non_mfg": _num(row.get("NMAKE_INDEX")),
        }
    return [out[key] for key in sorted(out)]


def fetch_lpr(fetcher: PoliteFetcher) -> list[dict[str, Any]]:
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        "reportName=RPTA_WEB_RATE&columns=TRADE_DATE,LPR1Y,LPR5Y"
        f"&source=WEB&client=WEB&pageNumber=1&pageSize=300"
        f"&sortColumns=TRADE_DATE&sortTypes=-1&token={TOKEN}"
    )
    rows = (fetcher.get_json(url, label="lpr").get("result") or {}).get("data") or []
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        day = _iso_day(row.get("TRADE_DATE"))
        if not day:
            continue
        out[day] = {
            "trade_date": day,
            "lpr1y": _num(row.get("LPR1Y")),
            "lpr5y": _num(row.get("LPR5Y")),
        }
    return [out[key] for key in sorted(out)]


def fetch_deposit_rate(fetcher: PoliteFetcher) -> list[dict[str, Any]]:
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        "reportName=RPT_ECONOMY_DEPOSIT_RATE&columns=REPORT_DATE,DEPOSIT_RATE_BA"
        f"&source=WEB&client=WEB&pageNumber=1&pageSize=100"
        f"&sortColumns=REPORT_DATE&sortTypes=-1&token={TOKEN}"
    )
    rows = (fetcher.get_json(url, label="deposit_rate").get("result") or {}).get("data") or []
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        day = _iso_day(row.get("REPORT_DATE"))
        if not day:
            continue
        out[day] = {"report_date": day, "deposit_rate_ba": _num(row.get("DEPOSIT_RATE_BA"))}
    return [out[key] for key in sorted(out)]


# ---------------------------------------------------------------------------
# IPO rhythm / first-day break proxy
# ---------------------------------------------------------------------------
def normalize_ipo_raise(
    issue_price: float | None,
    total_issue_num: float | None,
    dec_sumfina_raw: float | None,
) -> tuple[float | None, str, bool]:
    """Return (raise_cny, source, unit_normalized).

    DEC_SUMFINA is primary, but Eastmoney mixes CNY and 亿元 across market
    types.  When the issue-price fallback is available we pick the closest
    scale (CNY / 万元 / 亿元) and record the normalization explicitly.
    """
    fallback = None
    if (
        issue_price is not None
        and total_issue_num is not None
        and issue_price > 0
        and total_issue_num > 0
    ):
        fallback = float(issue_price) * float(total_issue_num) * 10000.0
    if dec_sumfina_raw is not None:
        value = float(dec_sumfina_raw)
        if fallback and fallback > 0:
            candidates = [(value, 1.0), (value * 1e4, 1e4), (value * 1e8, 1e8)]
            best, scale = min(candidates, key=lambda item: abs(item[0] - fallback) / fallback)
            if abs(best - fallback) / fallback <= 0.05:
                if scale == 1.0:
                    return best, "DEC_SUMFINA_CNY", False
                return best, "DEC_SUMFINA_UNIT_NORMALIZED_CNY", True
        return value, "DEC_SUMFINA_RAW_ASSUMED_CNY", False
    if fallback is not None:
        return fallback, "ISSUE_PRICE_X_TOTAL_ISSUE_NUM_X10000", False
    return None, "MISSING", False


def fetch_ipo(fetcher: PoliteFetcher, *, max_pages: int = 20) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    page = 1
    while page <= max_pages:
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get?"
            "reportName=RPTA_APP_IPOAPPLY&columns=SECURITY_CODE,SECURITY_NAME_ABBR,LISTING_DATE,"
            "ISSUE_PRICE,TOTAL_ISSUE_NUM,DEC_SUMFINA,NETSUMFINA,LD_CLOSE_CHANGE,MARKET_TYPE_NEW"
            f"&source=WEB&client=WEB&pageNumber={page}&pageSize=500&sortColumns=LISTING_DATE"
            f"&sortTypes=-1&token={TOKEN}"
        )
        payload = fetcher.get_json(url, label=f"ipo p{page}")
        result = payload.get("result") or {}
        rows = result.get("data") or []
        if not rows:
            break
        min_listing: str | None = None
        for row in rows:
            listing = _iso_day(row.get("LISTING_DATE"))
            if not listing:
                continue
            if min_listing is None or listing < min_listing:
                min_listing = listing
            code = str(row.get("SECURITY_CODE") or "").strip()
            if not code:
                continue
            issue_price = _num(row.get("ISSUE_PRICE"))
            total_issue_num = _num(row.get("TOTAL_ISSUE_NUM"))
            dec_raw = _num(row.get("DEC_SUMFINA"))
            raise_cny, raise_source, unit_normalized = normalize_ipo_raise(
                issue_price, total_issue_num, dec_raw
            )
            merged[(code, listing)] = {
                "code": code,
                "name": row.get("SECURITY_NAME_ABBR"),
                "listing_date": listing,
                "issue_price": issue_price,
                "total_issue_num": total_issue_num,
                "dec_sumfina_raw": dec_raw,
                "netsumfina_raw": _num(row.get("NETSUMFINA")),
                "ld_close_change": _num(row.get("LD_CLOSE_CHANGE")),
                "market_type": row.get("MARKET_TYPE_NEW"),
                "raise_cny": raise_cny,
                "raise_source": raise_source,
                "raise_unit_normalized": unit_normalized,
            }
        if min_listing is not None and min_listing < "2010-01-01":
            break
        page += 1
    return [merged[key] for key in sorted(merged, key=lambda k: (k[1], k[0]))]


# ---------------------------------------------------------------------------
# Danjuan free index valuation (weekly PE/PB history + latest snapshot)
# ---------------------------------------------------------------------------
def _ms_to_cn_date(ms: Any) -> str | None:
    value = _num(ms)
    if value is None:
        return None
    from datetime import datetime, timedelta, timezone

    try:
        return (
            datetime.fromtimestamp(value / 1000.0, timezone(timedelta(hours=8))).date().isoformat()
        )
    except OverflowError, OSError, ValueError:
        return None


def fetch_danjuan(fetcher: PoliteFetcher) -> dict[str, Any]:
    """7 polite requests: PE history x3, PB history x3, latest snapshot x1."""
    result: dict[str, Any] = {"pe_history": {}, "pb_history": {}, "snapshot": {}}
    for code in DANJUAN_CODES:
        url = f"https://danjuanfunds.com/djapi/index_eva/pe_history/{code}?day=all"
        payload = fetcher.get_json(url, headers=DANJUAN_HEADERS, label=f"danjuan pe {code}")
        rows = (payload.get("data") or {}).get("index_eva_pe_growths") or []
        result["pe_history"][code] = [
            {"date": _ms_to_cn_date(row.get("ts")), "pe": _num(row.get("pe"))}
            for row in rows
            if _ms_to_cn_date(row.get("ts"))
        ]
    for code in DANJUAN_CODES:
        url = f"https://danjuanfunds.com/djapi/index_eva/pb_history/{code}?day=all"
        payload = fetcher.get_json(url, headers=DANJUAN_HEADERS, label=f"danjuan pb {code}")
        rows = (payload.get("data") or {}).get("index_eva_pb_growths") or []
        result["pb_history"][code] = [
            {"date": _ms_to_cn_date(row.get("ts")), "pb": _num(row.get("pb"))}
            for row in rows
            if _ms_to_cn_date(row.get("ts"))
        ]
    url = "https://danjuanfunds.com/djapi/index_eva/dj"
    payload = fetcher.get_json(url, headers=DANJUAN_HEADERS, label="danjuan snapshot")
    items = (payload.get("data") or {}).get("items") or []
    for item in items:
        code = item.get("index_code")
        if code not in DANJUAN_CODES:
            continue
        dividend_yield = _num(item.get("yeild"))
        result["snapshot"][code] = {
            "index_code": code,
            "name": item.get("name"),
            "pe": _num(item.get("pe")),
            "pb": _num(item.get("pb")),
            "roe": _num(item.get("roe")),
            "dividend_yield": dividend_yield,
            "dividend_yield_pct": (dividend_yield * 100.0 if dividend_yield is not None else None),
            "pe_percentile": _num(item.get("pe_percentile")),
            "pb_percentile": _num(item.get("pb_percentile")),
            "eva_type": item.get("eva_type"),
            "bond_yield": _num(item.get("bond_yeild")),
            "date": _ms_to_cn_date(item.get("ts")),
            "ts": _num(item.get("ts")),
        }
    for code in DANJUAN_CODES:
        for kind in ("pe_history", "pb_history"):
            result[kind].setdefault(code, [])
        result["snapshot"].setdefault(code, {})
    return result


def fetch_csindex_optional(
    fetcher: PoliteFetcher,
    *,
    codes: list[str] | None = None,
    segment_delay: float = 3.0,
    partial_path: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Optional csindex plugin: single code/segment per request, >=3s gap.

    NOT used by default in this run (danjuan is the default source); kept for
    a future user-authorized run when csindex permits access again.
    """
    global CSINDEX_CODES
    saved = CSINDEX_CODES
    if codes:
        CSINDEX_CODES = codes
    try:
        return fetch_csindex(fetcher, partial_path=partial_path, segment_delay=segment_delay)
    finally:
        CSINDEX_CODES = saved


# ---------------------------------------------------------------------------
# Cache assembly / CLI
# ---------------------------------------------------------------------------
def build_coverage(cache_sources: dict[str, Any]) -> dict[str, Any]:
    treasury = cache_sources["treasury"]
    csindex = cache_sources.get("csindex", {})
    danjuan = cache_sources.get("danjuan", {})
    margin = cache_sources["margin"]
    money = cache_sources["money_supply"]
    pmi = cache_sources["pmi"]
    lpr = cache_sources["lpr"]
    deposit = cache_sources["deposit_rate"]
    ipo = cache_sources["ipo"]

    def _range(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
        values = [row[key] for row in rows if row.get(key)]
        return {
            "count": len(rows),
            "first": min(values) if values else None,
            "last": max(values) if values else None,
        }

    coverage = {
        "treasury": {
            **_range(treasury, "date"),
            "cn_10y_non_null": sum(1 for r in treasury if r.get("cn_10y") is not None),
            "us_10y_non_null": sum(1 for r in treasury if r.get("us_10y") is not None),
        },
        "csindex": {},
        "margin": _range(margin, "date"),
        "money_supply": _range(money, "report_month"),
        "pmi": _range(pmi, "report_month"),
        "lpr": _range(lpr, "trade_date"),
        "deposit_rate": _range(deposit, "report_date"),
        "ipo": {
            **_range(ipo, "listing_date"),
            "raise_source_counts": {
                key: sum(1 for r in ipo if r.get("raise_source") == key)
                for key in sorted({r.get("raise_source") for r in ipo})
            },
            "unit_normalized_count": sum(1 for r in ipo if r.get("raise_unit_normalized")),
        },
    }
    for code, rows in csindex.items():
        coverage["csindex"][code] = {
            **_range(rows, "trade_date"),
            "pe_non_null": sum(1 for r in rows if r.get("pe_ttm") is not None),
        }
    if danjuan:
        coverage["danjuan"] = {
            "pe_history": {
                code: _range(rows, "date") for code, rows in danjuan.get("pe_history", {}).items()
            },
            "pb_history": {
                code: _range(rows, "date") for code, rows in danjuan.get("pb_history", {}).items()
            },
            "snapshot": {
                code: {
                    "date": item.get("date"),
                    "pe": item.get("pe"),
                    "pb": item.get("pb"),
                    "dividend_yield": item.get("dividend_yield"),
                }
                for code, item in danjuan.get("snapshot", {}).items()
            },
        }
    return coverage


def build_cache(
    fetcher: PoliteFetcher,
    *,
    fetched_at: str | None = None,
    partial_path: Path | None = None,
) -> dict[str, Any]:
    print("[fetch] starting macro cycle fetch (sequential, polite)", flush=True)
    sources = {
        "treasury": fetch_treasury(fetcher),
        "danjuan": fetch_danjuan(fetcher),
        "margin": fetch_margin(fetcher),
        "money_supply": fetch_money_supply(fetcher),
        "pmi": fetch_pmi(fetcher),
        "lpr": fetch_lpr(fetcher),
        "deposit_rate": fetch_deposit_rate(fetcher),
        "ipo": fetch_ipo(fetcher),
    }
    cache = {
        "schema": CACHE_SCHEMA,
        **LABELS,
        "fetched_at_local": fetched_at or time.strftime("%Y-%m-%dT%H:%M:%S"),
        "request_count": fetcher.request_count,
        "min_interval_seconds": fetcher.min_interval,
        "sources": sources,
        "coverage": build_coverage(sources),
        "notes": [
            "全部为公开免费接口；单线程顺序请求、间隔 >= 0.35s、失败指数退避最多 3 次。",
            "缺失字段保持 null，不填 0；PE-TTM 在 2010-2012 为 null 并原样保留。",
            "csindex 在节假日 startDate 会复制下一交易日行，已按重复值识别并剔除。",
            (
                "IPO DEC_SUMFINA 单位在 CNY/亿元 间混用，"
                "已按发行价×发行量交叉校验后统一为 CNY 并记录 raise_source。"
            ),
        ],
    }
    return cache


def validate_cache(cache: dict[str, Any] | None) -> bool:
    if not isinstance(cache, dict):
        return False
    if cache.get("schema") != CACHE_SCHEMA:
        return False
    sources = cache.get("sources")
    if not isinstance(sources, dict):
        return False
    required = {
        "treasury",
        "margin",
        "money_supply",
        "pmi",
        "lpr",
        "deposit_rate",
        "ipo",
    }
    if not required <= set(sources.keys()):
        return False
    return bool(sources.get("danjuan")) or bool(sources.get("csindex"))


def load_cache(path: Path = DEFAULT_CACHE) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    return cache if validate_cache(cache) else None


def load_or_fetch(
    path: Path = DEFAULT_CACHE,
    *,
    refresh: bool = False,
    min_interval: float = 0.35,
    max_retries: int = 3,
    timeout: float = 60.0,
) -> dict[str, Any]:
    if not refresh:
        cache = load_cache(path)
        if cache is not None:
            cache["cache_status"] = "REUSED_OFFLINE"
            return cache
    fetcher = PoliteFetcher(min_interval=min_interval, max_retries=max_retries, timeout=timeout)
    cache = build_cache(fetcher, partial_path=path.with_suffix(".csindex_partial.json"))
    cache["cache_status"] = "FETCHED"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    return cache


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_CACHE))
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--min-interval", type=float, default=0.35)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args(argv)
    path = Path(args.out)
    cache = load_or_fetch(
        path,
        refresh=args.refresh,
        min_interval=args.min_interval,
        max_retries=args.max_retries,
        timeout=args.timeout,
    )
    print(f"cache={path} status={cache.get('cache_status')} requests={cache.get('request_count')}")
    print(json.dumps(cache.get("coverage", {}), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
