"""IDEA-002 Milestone 2 - deterministic CNINFO announcement archive & adapter.

Pure logic + SQLite persistence.  Network access is injected via ``http_get`` /
``http_post`` callables so all unit tests run offline with zero network.

Design & honesty contract
-------------------------
* **Zero ingestion drop**: every fetched announcement is stored verbatim in
  ``raw_announcements`` (including ``raw_json``).  ``intake_tier`` and
  ``action_tag`` are transparent structural labels, never hidden filters.
* **Strict PIT precision**: ``announcementTime`` (ms epoch) maps to ISO-8601
  ``+08:00`` with ``first_public_precision = "TIMESTAMP"``.  Missing or invalid
  timestamps become ``first_public_at = None`` and ``PRECISION_UNKNOWN``;
  they NEVER fall back to ``now()`` or ``00:00``.
* **No fabricated revision/withdrawal links**: CNINFO does not provide upstream
  ``revision_of`` / ``withdraws`` IDs.  Title hints are recorded only as
  ``candidate_change_flag`` for human audit; the engine never invents cross-
  announcement pointers.
* **Polite sync & resumability**: concurrency = 1, inter-request delay + jitter,
  exponential backoff on errors, circuit breaker after consecutive failures,
  truncation guard (``PARTIAL`` instead of ``SUCCESS``), and ``sync_ledger``
  so re-runs skip completed tasks with 0 HTTP requests.
* **Extensible to macro/policy primary docs**: ``manual_events`` stores
  curated official policy/macro/geopolitical primary records (with optional
  ``storyline_id``) that convert cleanly into ``idea002_engine.Report``.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3
import time
import urllib.parse
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trading_system.de.announcements import event_engine as eng

SCHEMA_VERSION = "idea002.announcement-store@0.1"
UNIVERSE_SCHEMA = "idea002.pilot-universe@0.1"
RULES_SCHEMA = "idea002.cninfo-rules@0.1"

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"

CNINFO_CATALOG_URL = "http://www.cninfo.com.cn/new/data/szse_stock.json"
CNINFO_QUERY_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
CNINFO_STATIC_BASE = "https://static.cninfo.com.cn/"

SOURCE_ID_CNINFO = "CNINFO_OFFICIAL"
SOURCE_KIND_COMPANY_FILING = "OFFICIAL_ANNOUNCEMENT"
DEFAULT_SOURCE_USAGE = "UNKNOWN_RESEARCH_LOCAL_ONLY"

CHANGE_FLAG_NONE = "NONE"
CHANGE_FLAG_REVISION = "CANDIDATE_REVISION"
CHANGE_FLAG_WITHDRAWAL = "CANDIDATE_WITHDRAWAL"

TIER_SUBSTANTIVE = "CANDIDATE_SUBSTANTIVE"
TIER_ROUTINE = "ROUTINE_GOVERNANCE"
TIER_UNCLASSIFIED = "UNCLASSIFIED"

_HTML_TAG = re.compile(r"<[^>]+>")


class SyncAborted(RuntimeError):
    """Raised when the circuit breaker trips; committed tasks remain saved."""


class FetchFailed(RuntimeError):
    """A single task failed after exhausting retries."""


@dataclass(frozen=True)
class StockEntry:
    code: str  # e.g. 002594.SZ
    name: str
    industry: str
    theme_id: str
    role: str = "pilot"

    @property
    def sec_code(self) -> str:
        return self.code.split(".")[0].strip()

    @property
    def exchange(self) -> str:
        parts = self.code.upper().split(".")
        return (
            parts[1] if len(parts) > 1 else ("SH" if self.sec_code.startswith(("6", "9")) else "SZ")
        )

    @property
    def cninfo_column(self) -> str:
        return "sse" if self.exchange == "SH" else "szse"


@dataclass(frozen=True)
class ActionRule:
    action: str
    intake_tier: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class RulesConfig:
    schema: str
    action_rules: tuple[ActionRule, ...]
    default_action: str
    default_intake_tier: str
    candidate_withdrawal_keywords: tuple[str, ...]
    candidate_revision_keywords: tuple[str, ...]


@dataclass(frozen=True)
class FetchPolicy:
    delay_s: float = 1.2
    jitter_s: float = 0.5
    page_size: int = 30
    max_pages: int = 20
    timeout_s: float = 12.0
    max_retries: int = 3
    backoff_s: tuple[float, ...] = (3.0, 9.0, 27.0)
    max_consecutive_failures: int = 2


@dataclass(frozen=True)
class StockSyncResult:
    std_code: str
    task_key: str
    status: str
    skipped: bool
    pages_fetched: int
    total_reported: int | None
    rows_written: int
    http_requests: int
    error_message: str | None = None


# --------------------------------------------------------------------------- #
# Config loaders & deterministic classification
# --------------------------------------------------------------------------- #
def load_universe(path: Path | str) -> list[StockEntry]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != UNIVERSE_SCHEMA:
        raise ValueError(f"Unexpected universe schema: {data.get('schema')}")
    if data.get("authority") is not False:
        raise ValueError("universe config must declare authority=false")
    seen: set[str] = set()
    stocks: list[StockEntry] = []
    for item in data.get("stocks") or []:
        code = str(item["code"]).strip().upper()
        if code in seen:
            continue
        seen.add(code)
        stocks.append(
            StockEntry(
                code=code,
                name=str(item.get("name") or code).strip(),
                industry=str(item.get("industry") or "UNKNOWN").strip(),
                theme_id=str(item.get("theme_id") or "").strip(),
                role=str(item.get("role") or "pilot").strip(),
            )
        )
    return stocks


def load_rules(path: Path | str) -> RulesConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != RULES_SCHEMA:
        raise ValueError(f"Unexpected rules schema: {data.get('schema')}")
    if data.get("authority") is not False:
        raise ValueError("rules config must declare authority=false")
    action_rules = tuple(
        ActionRule(
            action=str(item["action"]),
            intake_tier=str(item["intake_tier"]),
            keywords=tuple(str(k) for k in item.get("keywords") or []),
        )
        for item in data.get("action_rules") or []
    )
    return RulesConfig(
        schema=str(data["schema"]),
        action_rules=action_rules,
        default_action=str(data.get("default_action") or "OTHER_UNCLASSIFIED"),
        default_intake_tier=str(data.get("default_intake_tier") or TIER_UNCLASSIFIED),
        candidate_withdrawal_keywords=tuple(
            str(k) for k in data.get("candidate_withdrawal_keywords") or []
        ),
        candidate_revision_keywords=tuple(
            str(k) for k in data.get("candidate_revision_keywords") or []
        ),
    )


def load_pilot_universe_34(path: Path | str | None = None) -> list[StockEntry]:
    """Load the bundled 34-stock CNINFO pilot universe from package configs."""
    target = Path(path) if path is not None else _CONFIG_DIR / "pilot_universe_34.json"
    return load_universe(target)


def load_cninfo_rules(path: Path | str | None = None) -> RulesConfig:
    """Load the bundled CNINFO title classification rules from package configs."""
    target = Path(path) if path is not None else _CONFIG_DIR / "cninfo_rules.json"
    return load_rules(target)


def clean_title(raw_title: str | None) -> str:
    if not raw_title:
        return ""
    stripped = _HTML_TAG.sub("", str(raw_title))
    return eng.normalize_text(stripped)


def classify_title(title: str, rules: RulesConfig) -> tuple[str, str, str]:
    """Return ``(action_tag, intake_tier, candidate_change_flag)``.

    This is a deterministic structural label, never an economic-impact rating.
    """
    action_tag = rules.default_action
    intake_tier = rules.default_intake_tier
    for rule in rules.action_rules:
        if any(kw in title for kw in rule.keywords):
            action_tag = rule.action
            intake_tier = rule.intake_tier
            break

    if any(kw in title for kw in rules.candidate_withdrawal_keywords):
        change_flag = CHANGE_FLAG_WITHDRAWAL
    elif any(kw in title for kw in rules.candidate_revision_keywords):
        change_flag = CHANGE_FLAG_REVISION
    else:
        change_flag = CHANGE_FLAG_NONE
    return action_tag, intake_tier, change_flag


def parse_cninfo_timestamp_ms(ts_ms: Any) -> tuple[int | None, str | None, str]:
    """Convert CNINFO ``announcementTime`` (ms epoch) without inventing time.

    Returns ``(ts_ms_int, iso_str_shanghai, precision)``.
    """
    if ts_ms is None or isinstance(ts_ms, bool):
        return None, None, eng.PRECISION_UNKNOWN
    try:
        ms = int(ts_ms)
    except TypeError, ValueError:
        return None, None, eng.PRECISION_UNKNOWN
    if ms <= 0:
        return None, None, eng.PRECISION_UNKNOWN
    try:
        dt = datetime.fromtimestamp(ms / 1000.0, tz=eng.SHANGHAI)
    except OverflowError, OSError, ValueError:
        return None, None, eng.PRECISION_UNKNOWN
    timespec = "milliseconds" if ms % 1000 else "seconds"
    return ms, dt.isoformat(timespec=timespec), eng.PRECISION_TIMESTAMP


def announcement_content_sha256(
    sec_code: str,
    title: str,
    ts_ms: int | None,
    adjunct_url: str | None,
) -> str:
    payload = "|".join(
        [
            sec_code.strip(),
            eng.normalize_text(title),
            "" if ts_ms is None else str(ts_ms),
            (adjunct_url or "").strip(),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def std_code_from_sec_code(sec_code: str, exchange_hint: str | None = None) -> str:
    code = sec_code.strip()
    if exchange_hint:
        return f"{code}.{exchange_hint.upper()}"
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    if code.startswith(("4", "8", "92")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def build_cninfo_form(
    sec_code: str,
    org_id: str,
    column: str,
    start_date: str,
    end_date: str,
    page_num: int,
    page_size: int,
) -> bytes:
    return urllib.parse.urlencode(
        {
            "pageNum": page_num,
            "pageSize": page_size,
            "column": column,
            "tabName": "fulltext",
            "stock": f"{sec_code},{org_id}",
            "searchkey": "",
            "secid": "",
            "plate": "",
            "category": "",
            "trade": "",
            "seDate": f"{start_date}~{end_date}",
            "sortName": "",
            "sortType": "",
            "isHLtitle": "false",
        }
    ).encode("utf-8")


# --------------------------------------------------------------------------- #
# SQLite store
# --------------------------------------------------------------------------- #
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stock_catalog (
    sec_code TEXT PRIMARY KEY,
    std_code TEXT NOT NULL,
    sec_name TEXT,
    org_id TEXT NOT NULL,
    exchange TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_announcements (
    announcement_id TEXT PRIMARY KEY,
    sec_code TEXT NOT NULL,
    std_code TEXT NOT NULL,
    sec_name TEXT,
    title TEXT NOT NULL,
    raw_title TEXT NOT NULL,
    announcement_time_ms INTEGER,
    first_public_at TEXT,
    first_public_precision TEXT NOT NULL,
    adjunct_url TEXT,
    pdf_url TEXT,
    adjunct_type TEXT,
    adjunct_size INTEGER,
    column_id TEXT,
    acquired_at TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_usage TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    action_tag TEXT NOT NULL,
    intake_tier TEXT NOT NULL,
    candidate_change_flag TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_raw_ann_std_time
    ON raw_announcements (std_code, first_public_at);

CREATE INDEX IF NOT EXISTS idx_raw_ann_tier_action
    ON raw_announcements (intake_tier, action_tag);

CREATE TABLE IF NOT EXISTS manual_events (
    doc_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    published_at TEXT NOT NULL,
    published_precision TEXT NOT NULL,
    occurred_at TEXT,
    occurred_precision TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    subject_refs_json TEXT NOT NULL,
    theme_refs_json TEXT NOT NULL,
    action TEXT,
    links_json TEXT NOT NULL,
    reprint_of TEXT,
    revision_of TEXT,
    change_type TEXT NOT NULL,
    event_key TEXT,
    storyline_id TEXT,
    source_usage TEXT NOT NULL,
    content_sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_ledger (
    task_key TEXT PRIMARY KEY,
    std_code TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    status TEXT NOT NULL,
    pages_fetched INTEGER NOT NULL,
    total_reported INTEGER,
    rows_written INTEGER NOT NULL,
    http_requests INTEGER NOT NULL,
    error_message TEXT,
    updated_at TEXT NOT NULL
);
"""


def connect(db_path: Path | str) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(SCHEMA_SQL)
    conn.execute(
        "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)",
        ("schema_version", SCHEMA_VERSION),
    )
    conn.commit()
    return conn


def now_shanghai_iso() -> str:
    return datetime.now(UTC).astimezone(eng.SHANGHAI).isoformat(timespec="seconds")


def load_catalog_from_db(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT sec_code, org_id FROM stock_catalog").fetchall()
    return {str(r["sec_code"]): str(r["org_id"]) for r in rows}


def sync_catalog(
    conn: sqlite3.Connection,
    http_get: Callable[[str, float], Mapping[str, Any]],
    *,
    policy: FetchPolicy | None = None,
    refresh: bool = False,
    now_fn: Callable[[], str] = now_shanghai_iso,
) -> tuple[dict[str, str], int]:
    """Return ``(sec_code -> org_id, http_requests_made)``."""
    existing = load_catalog_from_db(conn)
    if existing and not refresh:
        return existing, 0

    pol = policy or FetchPolicy()
    payload = _call_with_retry(
        lambda: http_get(CNINFO_CATALOG_URL, pol.timeout_s),
        pol,
        sleep_fn=time.sleep,
    )
    fetched_at = now_fn()
    rows_to_insert: list[tuple[Any, ...]] = []
    org_map: dict[str, str] = {}
    for item in payload.get("stockList") or []:
        sec_code = str(item.get("code") or "").strip()
        org_id = str(item.get("orgId") or "").strip()
        sec_name = str(item.get("zwjc") or sec_code).strip()
        if not re.fullmatch(r"\d{6}", sec_code) or not org_id:
            continue
        std_code = std_code_from_sec_code(sec_code)
        exchange = std_code.split(".")[1]
        org_map[sec_code] = org_id
        rows_to_insert.append((sec_code, std_code, sec_name, org_id, exchange, fetched_at))

    with conn:
        conn.executemany(
            """
            INSERT OR REPLACE INTO stock_catalog
                (sec_code, std_code, sec_name, org_id, exchange, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )
    return org_map, 1


def _call_with_retry(
    fn: Callable[[], Mapping[str, Any]],
    policy: FetchPolicy,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Mapping[str, Any]:
    last_exc: Exception | None = None
    for attempt in range(policy.max_retries + 1):
        try:
            result = fn()
            if not isinstance(result, Mapping):
                raise RuntimeError(f"Expected JSON mapping, got {type(result).__name__}")
            return result
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt >= policy.max_retries:
                break
            wait = policy.backoff_s[min(attempt, len(policy.backoff_s) - 1)]
            sleep_fn(wait)
    raise FetchFailed(str(last_exc) if last_exc else "unknown fetch failure") from last_exc


def normalize_cninfo_row(
    raw: Mapping[str, Any],
    stock: StockEntry,
    rules: RulesConfig,
    *,
    acquired_at: str,
    source_usage: str = DEFAULT_SOURCE_USAGE,
) -> dict[str, Any] | None:
    """Parse one CNINFO announcement dict into a DB row dict."""
    raw_title = str(raw.get("announcementTitle") or "").strip()
    title = clean_title(raw_title)
    if not title:
        return None

    sec_code = str(raw.get("secCode") or stock.sec_code).strip() or stock.sec_code
    sec_name = str(raw.get("secName") or stock.name).strip() or stock.name
    ts_ms, first_public_at, precision = parse_cninfo_timestamp_ms(raw.get("announcementTime"))

    adjunct_raw = str(raw.get("adjunctUrl") or "").strip()
    adjunct_url = adjunct_raw.lstrip("/") if adjunct_raw else None
    pdf_url = f"{CNINFO_STATIC_BASE}{adjunct_url}" if adjunct_url else None

    raw_ann_id = str(raw.get("announcementId") or "").strip()
    sha = announcement_content_sha256(sec_code, title, ts_ms, adjunct_url)
    announcement_id = raw_ann_id if raw_ann_id else f"FALLBACK-{sec_code}-{sha[:16]}"

    action_tag, intake_tier, change_flag = classify_title(title, rules)
    adjunct_size_raw = raw.get("adjunctSize")
    try:
        adjunct_size = int(adjunct_size_raw) if adjunct_size_raw not in (None, "") else None
    except TypeError, ValueError:
        adjunct_size = None

    return {
        "announcement_id": announcement_id,
        "sec_code": sec_code,
        "std_code": stock.code,
        "sec_name": sec_name,
        "title": title,
        "raw_title": raw_title,
        "announcement_time_ms": ts_ms,
        "first_public_at": first_public_at,
        "first_public_precision": precision,
        "adjunct_url": adjunct_url,
        "pdf_url": pdf_url,
        "adjunct_type": str(raw.get("adjunctType") or "").strip() or None,
        "adjunct_size": adjunct_size,
        "column_id": str(raw.get("columnId") or "").strip() or None,
        "acquired_at": acquired_at,
        "source_id": SOURCE_ID_CNINFO,
        "source_usage": source_usage,
        "content_sha256": sha,
        "raw_json": json.dumps(dict(raw), ensure_ascii=False, sort_keys=True),
        "action_tag": action_tag,
        "intake_tier": intake_tier,
        "candidate_change_flag": change_flag,
    }


def _upsert_announcements(conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]) -> None:
    if not rows:
        return
    conn.executemany(
        """
        INSERT OR REPLACE INTO raw_announcements (
            announcement_id, sec_code, std_code, sec_name, title, raw_title,
            announcement_time_ms, first_public_at, first_public_precision,
            adjunct_url, pdf_url, adjunct_type, adjunct_size, column_id,
            acquired_at, source_id, source_usage, content_sha256, raw_json,
            action_tag, intake_tier, candidate_change_flag
        ) VALUES (
            :announcement_id, :sec_code, :std_code, :sec_name, :title, :raw_title,
            :announcement_time_ms, :first_public_at, :first_public_precision,
            :adjunct_url, :pdf_url, :adjunct_type, :adjunct_size, :column_id,
            :acquired_at, :source_id, :source_usage, :content_sha256, :raw_json,
            :action_tag, :intake_tier, :candidate_change_flag
        )
        """,
        rows,
    )


def _write_ledger(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    std_code: str,
    start_date: str,
    end_date: str,
    status: str,
    pages_fetched: int,
    total_reported: int | None,
    rows_written: int,
    http_requests: int,
    error_message: str | None,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO sync_ledger (
            task_key, std_code, start_date, end_date, status,
            pages_fetched, total_reported, rows_written, http_requests,
            error_message, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            task_key,
            std_code,
            start_date,
            end_date,
            status,
            pages_fetched,
            total_reported,
            rows_written,
            http_requests,
            error_message,
            updated_at,
        ),
    )


def task_key_for(std_code: str, start_date: str, end_date: str) -> str:
    return f"cninfo::{std_code}::{start_date}::{end_date}"


def sync_stock_announcements(
    conn: sqlite3.Connection,
    stock: StockEntry,
    org_id: str,
    start_date: str,
    end_date: str,
    rules: RulesConfig,
    http_post: Callable[[str, bytes, float], Mapping[str, Any]],
    *,
    policy: FetchPolicy | None = None,
    refresh: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
    now_fn: Callable[[], str] = now_shanghai_iso,
) -> StockSyncResult:
    """Sync all CNINFO announcement pages for one stock within ``[start_date, end_date]``."""
    pol = policy or FetchPolicy()
    tkey = task_key_for(stock.code, start_date, end_date)
    if not refresh:
        existing = conn.execute(
            "SELECT status, pages_fetched, total_reported, rows_written "
            "FROM sync_ledger WHERE task_key = ?",
            (tkey,),
        ).fetchone()
        if existing and existing["status"] == "SUCCESS":
            return StockSyncResult(
                std_code=stock.code,
                task_key=tkey,
                status="SUCCESS",
                skipped=True,
                pages_fetched=int(existing["pages_fetched"]),
                total_reported=(
                    int(existing["total_reported"])
                    if existing["total_reported"] is not None
                    else None
                ),
                rows_written=int(existing["rows_written"]),
                http_requests=0,
            )

    collected: dict[str, dict[str, Any]] = {}
    pages_fetched = 0
    http_requests = 0
    total_reported: int | None = None
    truncated = False

    try:
        for page_num in range(1, pol.max_pages + 1):
            if http_requests > 0:
                sleep_fn(pol.delay_s + rng() * pol.jitter_s)
            form = build_cninfo_form(
                sec_code=stock.sec_code,
                org_id=org_id,
                column=stock.cninfo_column,
                start_date=start_date,
                end_date=end_date,
                page_num=page_num,
                page_size=pol.page_size,
            )

            def call_post(form_data: bytes = form) -> Mapping[str, Any]:
                return http_post(CNINFO_QUERY_URL, form_data, pol.timeout_s)

            payload = _call_with_retry(call_post, pol, sleep_fn=sleep_fn)
            http_requests += 1
            pages_fetched += 1

            raw_total = payload.get("totalAnnouncement")
            if raw_total is None:
                raw_total = payload.get("totalRecordNum")
            if raw_total is not None and not isinstance(raw_total, bool):
                try:
                    total_reported = int(raw_total)
                except TypeError, ValueError:
                    pass

            announcements = payload.get("announcements") or []
            acquired_at = now_fn()
            new_on_page = 0
            for item in announcements:
                if not isinstance(item, Mapping):
                    continue
                row = normalize_cninfo_row(item, stock, rules, acquired_at=acquired_at)
                if row is None:
                    continue
                if row["announcement_id"] not in collected:
                    new_on_page += 1
                collected[row["announcement_id"]] = row

            has_more = bool(payload.get("hasMore"))
            if not announcements or new_on_page == 0:
                if has_more and total_reported is not None and len(collected) < total_reported:
                    truncated = True
                break
            if not has_more:
                if total_reported is not None and len(collected) < total_reported:
                    # CNINFO occasionally sets hasMore=False only on the last page;
                    # if totalAnnouncement is strictly larger than fetched rows and
                    # page was full, fetch next page to avoid silent truncation.
                    if len(announcements) < pol.page_size:
                        break
                else:
                    break
            if page_num == pol.max_pages:
                truncated = True
                break

        status = "PARTIAL" if truncated else "SUCCESS"
        err = (
            f"TRUNCATED_AT_MAX_PAGES({pol.max_pages}); split date window to complete"
            if truncated
            else None
        )
        rows = list(collected.values())
        with conn:
            _upsert_announcements(conn, rows)
            _write_ledger(
                conn,
                task_key=tkey,
                std_code=stock.code,
                start_date=start_date,
                end_date=end_date,
                status=status,
                pages_fetched=pages_fetched,
                total_reported=total_reported,
                rows_written=len(rows),
                http_requests=http_requests,
                error_message=err,
                updated_at=now_fn(),
            )
        return StockSyncResult(
            std_code=stock.code,
            task_key=tkey,
            status=status,
            skipped=False,
            pages_fetched=pages_fetched,
            total_reported=total_reported,
            rows_written=len(rows),
            http_requests=http_requests,
            error_message=err,
        )
    except Exception as exc:  # noqa: BLE001
        rows = list(collected.values())
        with conn:
            if rows:
                _upsert_announcements(conn, rows)
            _write_ledger(
                conn,
                task_key=tkey,
                std_code=stock.code,
                start_date=start_date,
                end_date=end_date,
                status="FAILED",
                pages_fetched=pages_fetched,
                total_reported=total_reported,
                rows_written=len(rows),
                http_requests=http_requests,
                error_message=str(exc),
                updated_at=now_fn(),
            )
        raise FetchFailed(f"{stock.code}: {exc}") from exc


def sync_universe(
    conn: sqlite3.Connection,
    stocks: Sequence[StockEntry],
    org_map: Mapping[str, str],
    start_date: str,
    end_date: str,
    rules: RulesConfig,
    http_post: Callable[[str, bytes, float], Mapping[str, Any]],
    *,
    policy: FetchPolicy | None = None,
    refresh: bool = False,
    max_stocks: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
    now_fn: Callable[[], str] = now_shanghai_iso,
) -> list[StockSyncResult]:
    """Sequentially sync announcements for the pilot universe with circuit breaker."""
    pol = policy or FetchPolicy()
    results: list[StockSyncResult] = []
    consecutive_failures = 0
    executed_live = 0

    for stock in stocks:
        if max_stocks is not None and len(results) >= max_stocks:
            break
        org_id = org_map.get(stock.sec_code)
        if not org_id:
            tkey = task_key_for(stock.code, start_date, end_date)
            msg = f"ORG_ID_MISSING_IN_CATALOG:{stock.sec_code}"
            with conn:
                _write_ledger(
                    conn,
                    task_key=tkey,
                    std_code=stock.code,
                    start_date=start_date,
                    end_date=end_date,
                    status="FAILED",
                    pages_fetched=0,
                    total_reported=None,
                    rows_written=0,
                    http_requests=0,
                    error_message=msg,
                    updated_at=now_fn(),
                )
            results.append(
                StockSyncResult(
                    std_code=stock.code,
                    task_key=tkey,
                    status="FAILED",
                    skipped=False,
                    pages_fetched=0,
                    total_reported=None,
                    rows_written=0,
                    http_requests=0,
                    error_message=msg,
                )
            )
            consecutive_failures += 1
            if consecutive_failures >= pol.max_consecutive_failures:
                raise SyncAborted(
                    "Circuit breaker tripped after "
                    f"{consecutive_failures} consecutive failures (last: {msg})"
                )
            continue

        if executed_live > 0:
            sleep_fn(pol.delay_s + rng() * pol.jitter_s)

        try:
            res = sync_stock_announcements(
                conn,
                stock,
                org_id,
                start_date,
                end_date,
                rules,
                http_post,
                policy=pol,
                refresh=refresh,
                sleep_fn=sleep_fn,
                rng=rng,
                now_fn=now_fn,
            )
            results.append(res)
            if not res.skipped:
                executed_live += 1
            consecutive_failures = 0
        except FetchFailed as exc:
            executed_live += 1
            consecutive_failures += 1
            results.append(
                StockSyncResult(
                    std_code=stock.code,
                    task_key=task_key_for(stock.code, start_date, end_date),
                    status="FAILED",
                    skipped=False,
                    pages_fetched=0,
                    total_reported=None,
                    rows_written=0,
                    http_requests=0,
                    error_message=str(exc),
                )
            )
            if consecutive_failures >= pol.max_consecutive_failures:
                raise SyncAborted(
                    "Circuit breaker tripped after "
                    f"{consecutive_failures} consecutive failures (last: {exc})"
                ) from exc
    return results


def reclassify_stored_announcements(
    conn: sqlite3.Connection,
    rules: RulesConfig,
) -> int:
    """Re-apply deterministic structural rules offline to all archived rows."""
    rows = conn.execute("SELECT announcement_id, title FROM raw_announcements").fetchall()
    updates = []
    for row in rows:
        action_tag, intake_tier, change_flag = classify_title(str(row["title"]), rules)
        updates.append((action_tag, intake_tier, change_flag, str(row["announcement_id"])))
    with conn:
        conn.executemany(
            """
            UPDATE raw_announcements
            SET action_tag = ?, intake_tier = ?, candidate_change_flag = ?
            WHERE announcement_id = ?
            """,
            updates,
        )
    return len(updates)


# --------------------------------------------------------------------------- #
# Manual official policy / macro / geopolitical primary-doc ledger
# --------------------------------------------------------------------------- #
def upsert_manual_event(
    conn: sqlite3.Connection,
    *,
    doc_id: str,
    source_id: str,
    source_kind: str,
    title: str,
    body: str,
    published_at: str,
    published_precision: str,
    occurred_at: str | None = None,
    occurred_precision: str = eng.PRECISION_UNKNOWN,
    acquired_at: str | None = None,
    subject_refs: Sequence[str] = (),
    theme_refs: Sequence[str] = (),
    action: str | None = None,
    links: Sequence[str] = (),
    reprint_of: str | None = None,
    revision_of: str | None = None,
    change_type: str = eng.CHANGE_ORIGINAL,
    event_key: str | None = None,
    storyline_id: str | None = None,
    source_usage: str = DEFAULT_SOURCE_USAGE,
) -> str:
    """Insert/replace a curated primary policy/macro/revision record."""
    acq = acquired_at or now_shanghai_iso()
    sha = eng.content_hash(title, body)
    with conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO manual_events (
                doc_id, source_id, source_kind, title, body,
                published_at, published_precision, occurred_at, occurred_precision,
                acquired_at, subject_refs_json, theme_refs_json, action, links_json,
                reprint_of, revision_of, change_type, event_key, storyline_id,
                source_usage, content_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                source_id,
                source_kind,
                eng.normalize_text(title),
                eng.normalize_text(body),
                published_at,
                published_precision,
                occurred_at,
                occurred_precision,
                acq,
                json.dumps(list(subject_refs), ensure_ascii=False),
                json.dumps(list(theme_refs), ensure_ascii=False),
                action,
                json.dumps(list(links), ensure_ascii=False),
                reprint_of,
                revision_of,
                change_type,
                event_key,
                storyline_id,
                source_usage,
                sha,
            ),
        )
    return sha


# --------------------------------------------------------------------------- #
# Adapter: SQLite archive -> idea002_engine.Report & pilot runner
# --------------------------------------------------------------------------- #
def build_reports_from_store(
    conn: sqlite3.Connection,
    universe_map: Mapping[str, StockEntry] | None = None,
    *,
    tiers: Sequence[str] | None = None,
    std_codes: Sequence[str] | None = None,
    include_manual: bool = True,
) -> list[eng.Report]:
    """Convert archived SQLite records into ``idea002_engine.Report`` objects.

    Each CNINFO announcement receives its own ``event_key = CNINFO-<id>`` so
    distinct announcements are never erroneously merged on same-day collision.
    """
    clauses: list[str] = []
    params: list[Any] = []
    if tiers:
        placeholders = ",".join("?" for _ in tiers)
        clauses.append(f"intake_tier IN ({placeholders})")
        params.extend(tiers)
    if std_codes:
        placeholders = ",".join("?" for _ in std_codes)
        clauses.append(f"std_code IN ({placeholders})")
        params.extend(std_codes)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT * FROM raw_announcements
        {where}
        ORDER BY first_public_at ASC, announcement_id ASC
    """
    rows = conn.execute(sql, params).fetchall()
    umap = universe_map or {}

    reports: list[eng.Report] = []
    for row in rows:
        std_code = str(row["std_code"])
        stock = umap.get(std_code)
        theme_refs = (stock.theme_id,) if (stock and stock.theme_id) else ()
        pdf_url = row["pdf_url"]
        links = (str(pdf_url),) if pdf_url else ()
        ann_id = str(row["announcement_id"])
        sec_name = str(row["sec_name"] or std_code)
        title = str(row["title"])
        body = (
            f"CNINFO 官方公告 | {sec_name} ({std_code}) | "
            f"结构分类={row['action_tag']} | 分层={row['intake_tier']} | "
            f"候选修订标记={row['candidate_change_flag']}"
        )
        reports.append(
            eng.Report(
                doc_id=f"cninfo-{ann_id}",
                source_id=str(row["source_id"]),
                source_kind=SOURCE_KIND_COMPANY_FILING,
                title=title,
                body=body,
                published_at=str(row["first_public_at"] or ""),
                published_precision=str(row["first_public_precision"]),
                occurred_at=None,
                occurred_precision=eng.PRECISION_UNKNOWN,
                acquired_at=str(row["acquired_at"]),
                revised_at=None,
                subject_refs=(std_code,),
                theme_refs=theme_refs,
                action=str(row["action_tag"]),
                links=links,
                reprint_of=None,
                revision_of=None,
                change_type=eng.CHANGE_ORIGINAL,
                event_key=f"CNINFO-{ann_id}",
                content_hash=str(row["content_sha256"]),
            )
        )

    if include_manual:
        mrows = conn.execute(
            "SELECT * FROM manual_events ORDER BY published_at ASC, doc_id ASC"
        ).fetchall()
        for m in mrows:
            reports.append(
                eng.Report(
                    doc_id=str(m["doc_id"]),
                    source_id=str(m["source_id"]),
                    source_kind=str(m["source_kind"]),
                    title=str(m["title"]),
                    body=str(m["body"]),
                    published_at=str(m["published_at"]),
                    published_precision=str(m["published_precision"]),
                    occurred_at=m["occurred_at"],
                    occurred_precision=str(m["occurred_precision"]),
                    acquired_at=str(m["acquired_at"]),
                    revised_at=None,
                    subject_refs=tuple(json.loads(m["subject_refs_json"])),
                    theme_refs=tuple(json.loads(m["theme_refs_json"])),
                    action=m["action"],
                    links=tuple(json.loads(m["links_json"])),
                    reprint_of=m["reprint_of"],
                    revision_of=m["revision_of"],
                    change_type=str(m["change_type"]),
                    event_key=m["event_key"],
                    content_hash=str(m["content_sha256"]),
                )
            )
    return reports


def summarize_archive(
    conn: sqlite3.Connection,
    stocks: Sequence[StockEntry],
) -> dict[str, Any]:
    """Compute honest coverage, structural breakdown, and candidate revision audit."""
    stock_by_code = {s.code: s for s in stocks}
    rows = conn.execute(
        """
        SELECT announcement_id, std_code, sec_name, title, first_public_at,
               first_public_precision, pdf_url, action_tag, intake_tier,
               candidate_change_flag, acquired_at
        FROM raw_announcements
        ORDER BY first_public_at DESC, announcement_id DESC
        """
    ).fetchall()

    by_tier: Counter[str] = Counter()
    by_action: Counter[str] = Counter()
    by_precision: Counter[str] = Counter()
    by_change_flag: Counter[str] = Counter()
    by_industry: dict[str, Counter[str]] = defaultdict(Counter)
    by_stock: dict[str, dict[str, Any]] = {}
    for s in stocks:
        by_stock[s.code] = {
            "code": s.code,
            "name": s.name,
            "industry": s.industry,
            "theme_id": s.theme_id,
            "total": 0,
            "substantive": 0,
            "routine": 0,
            "unclassified": 0,
            "candidate_revisions": 0,
            "candidate_withdrawals": 0,
            "earliest_public_at": None,
            "latest_public_at": None,
        }

    candidate_changes: list[dict[str, Any]] = []
    missing_pdf = 0
    for r in rows:
        tier = str(r["intake_tier"])
        action = str(r["action_tag"])
        prec = str(r["first_public_precision"])
        cflag = str(r["candidate_change_flag"])
        std_code = str(r["std_code"])
        fpub = r["first_public_at"]
        if not r["pdf_url"]:
            missing_pdf += 1

        by_tier[tier] += 1
        by_action[action] += 1
        by_precision[prec] += 1
        by_change_flag[cflag] += 1

        st = stock_by_code.get(std_code)
        ind = st.industry if st else "UNKNOWN"
        by_industry[ind]["total"] += 1
        by_industry[ind][tier] += 1

        if std_code in by_stock:
            slot = by_stock[std_code]
            slot["total"] += 1
            if tier == TIER_SUBSTANTIVE:
                slot["substantive"] += 1
            elif tier == TIER_ROUTINE:
                slot["routine"] += 1
            else:
                slot["unclassified"] += 1
            if cflag == CHANGE_FLAG_REVISION:
                slot["candidate_revisions"] += 1
            elif cflag == CHANGE_FLAG_WITHDRAWAL:
                slot["candidate_withdrawals"] += 1
            if fpub:
                if slot["earliest_public_at"] is None or fpub < slot["earliest_public_at"]:
                    slot["earliest_public_at"] = fpub
                if slot["latest_public_at"] is None or fpub > slot["latest_public_at"]:
                    slot["latest_public_at"] = fpub

        if cflag != CHANGE_FLAG_NONE:
            candidate_changes.append(
                {
                    "announcement_id": str(r["announcement_id"]),
                    "std_code": std_code,
                    "sec_name": str(r["sec_name"] or ""),
                    "first_public_at": fpub,
                    "action_tag": action,
                    "candidate_change_flag": cflag,
                    "title": str(r["title"]),
                    "pdf_url": r["pdf_url"],
                }
            )

    ledger_rows = conn.execute("SELECT * FROM sync_ledger ORDER BY std_code ASC").fetchall()
    ledger_status = Counter(str(r["status"]) for r in ledger_rows)
    total_http = sum(int(r["http_requests"]) for r in ledger_rows)
    manual_count = int(conn.execute("SELECT COUNT(*) FROM manual_events").fetchone()[0])

    total_rows = len(rows)
    substantive_count = by_tier[TIER_SUBSTANTIVE]
    triage_reduction = round(1.0 - (substantive_count / total_rows), 4) if total_rows > 0 else None

    return {
        "schema": "idea002.archive-summary@0.1",
        "status": eng.STATUS_PROPOSED,
        "authority": False,
        "investment_value": "UNKNOWN",
        "calibration_status": "V1_CANDIDATE_UNCALIBRATED",
        "total_announcements": total_rows,
        "manual_event_count": manual_count,
        "missing_pdf_url_count": missing_pdf,
        "by_tier": dict(by_tier),
        "by_action": dict(by_action.most_common()),
        "by_precision": dict(by_precision),
        "by_candidate_change_flag": dict(by_change_flag),
        "by_industry": {k: dict(v) for k, v in sorted(by_industry.items())},
        "by_stock": [by_stock[s.code] for s in stocks],
        "triage_candidate_reduction_vs_b0": triage_reduction,
        "triage_reduction_caveat": (
            "仅表示结构分类将常规治理公告分离后的条目压缩比，不等于真实省时，"
            "也不代表被标为 ROUTINE/UNCLASSIFIED 的条目一定无经济影响；原始公告全部保留。"
        ),
        "candidate_change_items": candidate_changes,
        "ledger_status_counts": dict(ledger_status),
        "ledger_total_http_requests": total_http,
    }


__all__ = [
    "ActionRule",
    "CHANGE_FLAG_NONE",
    "CHANGE_FLAG_REVISION",
    "CHANGE_FLAG_WITHDRAWAL",
    "CNINFO_CATALOG_URL",
    "CNINFO_QUERY_URL",
    "CNINFO_STATIC_BASE",
    "DEFAULT_SOURCE_USAGE",
    "FetchFailed",
    "FetchPolicy",
    "RULES_SCHEMA",
    "RulesConfig",
    "SCHEMA_VERSION",
    "SOURCE_ID_CNINFO",
    "SOURCE_KIND_COMPANY_FILING",
    "StockEntry",
    "StockSyncResult",
    "SyncAborted",
    "TIER_ROUTINE",
    "TIER_SUBSTANTIVE",
    "TIER_UNCLASSIFIED",
    "UNIVERSE_SCHEMA",
    "announcement_content_sha256",
    "build_cninfo_form",
    "build_reports_from_store",
    "classify_title",
    "clean_title",
    "connect",
    "load_catalog_from_db",
    "load_cninfo_rules",
    "load_pilot_universe_34",
    "load_rules",
    "load_universe",
    "normalize_cninfo_row",
    "now_shanghai_iso",
    "parse_cninfo_timestamp_ms",
    "reclassify_stored_announcements",
    "std_code_from_sec_code",
    "summarize_archive",
    "sync_catalog",
    "sync_stock_announcements",
    "sync_universe",
    "task_key_for",
    "upsert_manual_event",
]
