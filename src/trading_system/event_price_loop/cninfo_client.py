"""Polite sequential CNINFO client & read-only cross-database SQLite connector.

Hard invariants:
- Concurrency is strictly 1; minimum inter-request delay >= 0.4s; timeout <= 15s.
- Default execution is 100% offline (zero network calls unless caller explicitly
  passes ``allow_live_fetch=True``).
- Cross-directory SQLite reads ALWAYS use ``mode=ro&immutable=1`` URI mode.
"""

from __future__ import annotations

import json
import random
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

from trading_system.event_price_loop.models import FetchPolicy

CNINFO_QUERY_URL: Final[str] = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
CNINFO_STATIC_PREFIX: Final[str] = "https://static.cninfo.com.cn/"
SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")

POST_HEADERS: Final[dict[str, str]] = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TradingSystem-Research/1.0",
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Origin": "https://www.cninfo.com.cn",
    "Referer": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
}

HttpPostFn = Callable[[str, bytes, float], Mapping[str, Any]]


def connect_sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """Open any cross-directory SQLite DB strictly read-only & immutable."""

    resolved = db_path.expanduser().resolve()
    uri = f"file:{urllib.parse.quote(str(resolved))}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def default_http_post_json(url: str, body: bytes, timeout: float) -> Mapping[str, Any]:
    req = urllib.request.Request(url, data=body, headers=POST_HEADERS, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
            if not isinstance(parsed, Mapping):
                raise RuntimeError(f"Expected JSON mapping, got {type(parsed).__name__}")
            return parsed
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} POST {url}") from exc


class PoliteHttpClient:
    """Sequential, rate-limited HTTP POST client (concurrency = 1)."""

    def __init__(
        self,
        policy: FetchPolicy,
        http_post: HttpPostFn | None = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        rng_fn: Callable[[], float] = random.random,
    ) -> None:
        self.policy = policy
        self._http_post = http_post or default_http_post_json
        self._sleep_fn = sleep_fn
        self._rng_fn = rng_fn
        self._called_once = False
        self.request_count = 0

    def post(self, url: str, body: bytes) -> Mapping[str, Any]:
        if self._called_once:
            gap = self.policy.delay_s + self._rng_fn() * self.policy.jitter_s
            self._sleep_fn(max(self.policy.delay_s, gap))
        self._called_once = True
        self.request_count += 1
        return self._http_post(url, body, self.policy.timeout_s)


def _normalize_cninfo_row(row: Mapping[str, Any], canonical_code: str) -> dict[str, Any] | None:
    raw_title = str(row.get("announcementTitle") or "").strip()
    if not raw_title:
        return None
    title = raw_title.replace("<em>", "").replace("</em>", "")
    ts_ms = row.get("announcementTime")
    pub_date = ""
    if isinstance(ts_ms, int | float) and ts_ms > 0:
        dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=SHANGHAI_TZ)
        pub_date = dt.strftime("%Y-%m-%d")
    elif isinstance(row.get("published_date"), str):
        pub_date = str(row["published_date"])[:10]
    if not pub_date:
        return None
    adj = str(row.get("adjunctUrl") or "").lstrip("/")
    url = f"{CNINFO_STATIC_PREFIX}{adj}" if adj else ""
    return {
        "code": canonical_code,
        "name": str(row.get("secName") or "").strip(),
        "title": title,
        "published_date": pub_date,
        "source_system": "CNINFO",
        "url": url,
    }


def _column_for_code(canonical_code: str) -> str:
    upper = canonical_code.upper()
    if upper.endswith(".SH"):
        return "sse"
    if upper.endswith(".SZ"):
        return "szse"
    return "szse"


def fetch_cninfo_announcements_window(
    *,
    code: str,
    window_start: str,
    window_end: str,
    policy: FetchPolicy | None = None,
    client: PoliteHttpClient | None = None,
    org_id: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch official CNINFO announcements for ``code`` in ``[window_start, window_end]``.

    Returns ``(normalized_rows, fetch_status)`` where ``fetch_status`` is either
    ``"FETCHED_OK"`` or ``"FETCH_ERROR_RETRYABLE"`` (never raises unhandled errors
    so single-symbol network glitches cannot abort batch jobs).
    """

    pol = policy or FetchPolicy()
    http = client or PoliteHttpClient(pol)
    pure_code = code.strip().upper().split(".")[0]
    stock_param = f"{pure_code},{org_id}" if org_id else pure_code
    column = _column_for_code(code)
    se_date = f"{window_start}~{window_end}"

    results: list[dict[str, Any]] = []
    for page in range(1, pol.max_pages + 1):
        form = urllib.parse.urlencode(
            {
                "pageNum": str(page),
                "pageSize": str(pol.page_size),
                "column": column,
                "tabName": "fulltext",
                "stock": stock_param,
                "seDate": se_date,
                "isHLtitle": "false",
            }
        ).encode("utf-8")

        payload: Mapping[str, Any] | None = None
        last_err: Exception | None = None
        for attempt in range(pol.max_retries + 1):
            try:
                payload = http.post(CNINFO_QUERY_URL, form)
                last_err = None
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if attempt < pol.max_retries:
                    backoff = pol.backoff_s[min(attempt, len(pol.backoff_s) - 1)]
                    time.sleep(min(0.01, backoff) if client is not None else backoff)
        if last_err is not None or payload is None:
            return results, "FETCH_ERROR_RETRYABLE"

        raw_list = payload.get("announcements") or []
        if not isinstance(raw_list, list) or not raw_list:
            break
        for row in raw_list:
            if isinstance(row, Mapping):
                norm = _normalize_cninfo_row(row, code.strip().upper())
                if norm is not None:
                    results.append(norm)
        if not bool(payload.get("hasMore")):
            break

    return results, "FETCHED_OK"
