"""IDEA-008 Milestone 2B — A-share hard-supply storage, PIT queries and sync.

This module owns:
* the independent SQLite schema (separate from ``stock_diagnosis/f10_cache.sqlite``),
* parsers for the public data sources (SSE/SZSE ETF shares and NAV, Eastmoney
  holder num / margin / unlock calendar / insider share changes),
* strict PIT readers (holder notices / insider notices / margin T-1 / ETF shares),
* ETF share/NAV summaries and ETF_FLOW_PROXY (including the 3-day turning check),
* four-dimension cross-validation between M2A Wyckoff volume-price states and
  hard-supply evidence,
* a polite, resumable, injectable network collector (``PoliteFetcher``/``run_sync``)
  with offline-only mode that performs zero network I/O.

All outputs keep the IDEA-008 red lines: ``PROPOSED``, ``authority=False``,
``investment_value=UNKNOWN``, ``param_status=V1_CANDIDATE_UNCALIBRATED``,
``live_execution_blocked=True``, ``broker_connected=False`` and
``actor_identity_status=UNIDENTIFIED``.  Network access only happens when
``run_sync`` is called without ``offline_only``; tests are fully offline.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast

from trading_system.supply_demand.config_paths import DEFAULT_HARD_SUPPLY_RULES_PATH
from trading_system.supply_demand.governance import (
    OUTPUT_META_V1,
    assert_no_unsourced_actor_claims,
    to_jsonable,
)
from trading_system.supply_demand.wyckoff_m25 import (
    DEADBAND_LOCATION_CN,
    etf_deadband,
    holder_deadband,
    margin_deadband,
)

__all__ = [
    "REQUIRED_TABLES",
    "USER_AGENT",
    "FetchError",
    "JsonFetcher",
    "PoliteFetcher",
    "build_cross_validation_payload",
    "build_tasks",
    "connect",
    "create_schema",
    "cross_validate_card",
    "etf_hard_supply_snapshot",
    "etf_share_summary",
    "extract_m2a_dimension",
    "insider_summary",
    "latest_holder_num",
    "ledger_status",
    "lift_summary",
    "load_hard_supply_config",
    "load_idea002_counts",
    "load_idea009_raw_close_map",
    "margin_summary",
    "parse_em_holder",
    "parse_em_insider",
    "parse_em_lift",
    "parse_em_margin",
    "parse_sse_shares",
    "parse_szse_nav",
    "parse_szse_share",
    "record_ledger",
    "run_sync",
    "set_metadata",
    "stock_hard_supply_snapshot",
    "upsert_etf_nav",
    "upsert_holder_num",
    "upsert_insider",
    "upsert_lift",
    "upsert_margin",
    "upsert_sse_shares",
]

_REQUIRED_META = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
}

REQUIRED_TABLES = (
    "etf_shares_daily",
    "etf_nav_daily",
    "holder_num_pit",
    "stock_margin_daily",
    "lift_unlock_calendar",
    "insider_share_change",
    "sync_ledger",
)

STOCK_UNIVERSE = (
    ("603659.SH", "璞泰来"),
    ("002384.SZ", "东山精密"),
    ("603662.SH", "柯力传感"),
    ("002472.SZ", "双环传动"),
)

ETF_UNIVERSE = (
    ("SSE", "515880", "通信基金", "user_watch"),
    ("SSE", "510300", "沪深300基金", "broad"),
    ("SSE", "510500", "中证500基金", "broad"),
    ("SSE", "588000", "科创50基金", "broad"),
    ("SZSE", "159792", "港股通互联网基金", "user_holding"),
    ("SZSE", "159915", "创业板基金", "broad"),
)

_USER_ETF_SYMBOLS = {"515880.SH", "159792.SZ"}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS etf_shares_daily (
    exchange TEXT NOT NULL,
    fund_code TEXT NOT NULL,
    sec_name TEXT,
    trade_date TEXT NOT NULL,
    etf_type TEXT,
    shares_wan REAL,
    shares_units REAL,
    snapshot_flag TEXT,
    source TEXT,
    source_url TEXT,
    fetched_at TEXT,
    PRIMARY KEY (exchange, fund_code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_etf_shares_code_date
    ON etf_shares_daily(fund_code, trade_date);

CREATE TABLE IF NOT EXISTS etf_nav_daily (
    fund_code TEXT NOT NULL,
    nav_date TEXT NOT NULL,
    nav_per_share REAL,
    security_short_name TEXT,
    source TEXT,
    source_url TEXT,
    fetched_at TEXT,
    PRIMARY KEY (fund_code, nav_date)
);

CREATE TABLE IF NOT EXISTS holder_num_pit (
    symbol TEXT NOT NULL,
    security_code TEXT,
    end_date TEXT NOT NULL,
    hold_notice_date TEXT NOT NULL,
    holder_num REAL,
    holder_num_change REAL,
    holder_num_ratio REAL,
    interval_change_ratio REAL,
    pre_holder_num REAL,
    pre_end_date TEXT,
    change_reason TEXT,
    report_label TEXT,
    total_a_shares REAL,
    avg_market_cap REAL,
    close_price REAL,
    source TEXT,
    source_url TEXT,
    fetched_at TEXT,
    PRIMARY KEY (symbol, end_date)
);
CREATE INDEX IF NOT EXISTS idx_holder_symbol_notice
    ON holder_num_pit(symbol, hold_notice_date);

CREATE TABLE IF NOT EXISTS stock_margin_daily (
    symbol TEXT NOT NULL,
    security_code TEXT,
    trade_date TEXT NOT NULL,
    rzye REAL,
    rzjme REAL,
    rzmre REAL,
    rzche REAL,
    rqye REAL,
    rqyl REAL,
    rzrqye REAL,
    close_price REAL,
    change_pct REAL,
    market TEXT,
    source TEXT,
    source_url TEXT,
    fetched_at TEXT,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_margin_symbol_date
    ON stock_margin_daily(symbol, trade_date);

CREATE TABLE IF NOT EXISTS lift_unlock_calendar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    security_code TEXT,
    free_date TEXT NOT NULL,
    batch_holder_num REAL,
    current_free_shares REAL,
    lift_market_cap REAL,
    free_shares_type TEXT,
    free_shares REAL,
    non_free_shares REAL,
    free_ratio REAL,
    total_ratio REAL,
    able_free_shares REAL,
    alift_market_cap REAL,
    listing_state TEXT,
    is_new TEXT,
    source TEXT,
    source_url TEXT,
    fetched_at TEXT,
    UNIQUE (symbol, free_date, free_shares_type, batch_holder_num, current_free_shares)
);
CREATE INDEX IF NOT EXISTS idx_lift_symbol_date
    ON lift_unlock_calendar(symbol, free_date);

CREATE TABLE IF NOT EXISTS insider_share_change (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    security_code TEXT,
    notice_date TEXT NOT NULL,
    start_date TEXT,
    end_date TEXT,
    trade_date TEXT,
    holder_name TEXT,
    direction TEXT,
    change_num REAL,
    change_num_symbol REAL,
    change_rate REAL,
    trade_average_price REAL,
    close_price REAL,
    holder_num_after REAL,
    after_change_rate REAL,
    source TEXT,
    source_url TEXT,
    fetched_at TEXT,
    UNIQUE (symbol, notice_date, holder_name, direction, change_num_symbol, start_date)
);
CREATE INDEX IF NOT EXISTS idx_insider_symbol_notice
    ON insider_share_change(symbol, notice_date);

CREATE TABLE IF NOT EXISTS sync_ledger (
    task_key TEXT PRIMARY KEY,
    source TEXT,
    endpoint TEXT,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    records_fetched INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    request_url TEXT,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);
"""


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def load_hard_supply_config(path: str | Path | None = None) -> dict[str, Any]:
    if path is None:
        path = DEFAULT_HARD_SUPPLY_RULES_PATH
    path = Path(path)
    with path.open("r", encoding="utf-8") as handle:
        data: dict[str, Any] = cast(dict[str, Any], json.load(handle))
    for key, expected in _REQUIRED_META.items():
        if data.get(key) != expected:
            raise ValueError(f"config metadata {key!r} must be {expected!r}")
    for section in (
        "request_policy",
        "windows",
        "thresholds",
        "cross_validation",
        "data_policy",
    ):
        sec = data.get(section)
        if not isinstance(sec, dict):
            raise ValueError(f"missing config section {section!r}")
        for key, expected in _REQUIRED_META.items():
            if sec.get(key) != expected:
                raise ValueError(f"{section}.{key} must be {expected!r}")
    return data


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _as_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    text = text[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _norm_date(value: Any) -> str | None:
    d = _as_date(value)
    return d.isoformat() if d else None


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except TypeError, ValueError:
            return None
        return number if math.isfinite(number) else None
    text = str(value).strip().replace(",", "").replace("，", "")
    if text in {"", "--", "-", "None", "null"}:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _to_int(value: Any) -> int | None:
    number = _to_float(value)
    return int(number) if number is not None else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Database connection / schema
# ---------------------------------------------------------------------------
def connect(db_path: str | Path, *, readonly: bool = True) -> sqlite3.Connection:
    path = Path(db_path)
    if readonly:
        uri = f"file:{path.as_posix()}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        conn.execute("PRAGMA journal_mode=DELETE")
    conn.row_factory = sqlite3.Row
    return conn


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_SQL)
    conn.commit()


def _upsert(
    table: str,
    columns: Sequence[str],
    conflict_columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    conn: sqlite3.Connection,
) -> int:
    if not rows:
        return 0
    cols = list(columns)
    placeholders = ",".join("?" for _ in cols)
    update_cols = [c for c in cols if c not in conflict_columns]
    if update_cols:
        set_clause = ",".join(f"{c}=excluded.{c}" for c in update_cols)
        sql = (
            f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT({','.join(conflict_columns)}) DO UPDATE SET {set_clause}"
        )
    else:
        sql = (
            f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT({','.join(conflict_columns)}) DO UPDATE SET "
            f"{conflict_columns[0]}=excluded.{conflict_columns[0]}"
        )
    values = [[row.get(c) for c in cols] for row in rows]
    conn.executemany(sql, values)
    return len(rows)


def upsert_sse_shares(conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]) -> int:
    return _upsert(
        "etf_shares_daily",
        [
            "exchange",
            "fund_code",
            "sec_name",
            "trade_date",
            "etf_type",
            "shares_wan",
            "shares_units",
            "snapshot_flag",
            "source",
            "source_url",
            "fetched_at",
        ],
        ["exchange", "fund_code", "trade_date"],
        rows,
        conn,
    )


def upsert_etf_nav(conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]) -> int:
    return _upsert(
        "etf_nav_daily",
        [
            "fund_code",
            "nav_date",
            "nav_per_share",
            "security_short_name",
            "source",
            "source_url",
            "fetched_at",
        ],
        ["fund_code", "nav_date"],
        rows,
        conn,
    )


def upsert_holder_num(conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]) -> int:
    return _upsert(
        "holder_num_pit",
        [
            "symbol",
            "security_code",
            "end_date",
            "hold_notice_date",
            "holder_num",
            "holder_num_change",
            "holder_num_ratio",
            "interval_change_ratio",
            "pre_holder_num",
            "pre_end_date",
            "change_reason",
            "report_label",
            "total_a_shares",
            "avg_market_cap",
            "close_price",
            "source",
            "source_url",
            "fetched_at",
        ],
        ["symbol", "end_date"],
        rows,
        conn,
    )


def upsert_margin(conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]) -> int:
    return _upsert(
        "stock_margin_daily",
        [
            "symbol",
            "security_code",
            "trade_date",
            "rzye",
            "rzjme",
            "rzmre",
            "rzche",
            "rqye",
            "rqyl",
            "rzrqye",
            "close_price",
            "change_pct",
            "market",
            "source",
            "source_url",
            "fetched_at",
        ],
        ["symbol", "trade_date"],
        rows,
        conn,
    )


def upsert_lift(conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]) -> int:
    if not rows:
        return 0
    cols = [
        "symbol",
        "security_code",
        "free_date",
        "batch_holder_num",
        "current_free_shares",
        "lift_market_cap",
        "free_shares_type",
        "free_shares",
        "non_free_shares",
        "free_ratio",
        "total_ratio",
        "able_free_shares",
        "alift_market_cap",
        "listing_state",
        "is_new",
        "source",
        "source_url",
        "fetched_at",
    ]
    placeholders = ",".join("?" for _ in cols)
    sql = f"INSERT OR REPLACE INTO lift_unlock_calendar ({','.join(cols)}) VALUES ({placeholders})"
    conn.executemany(sql, [[r.get(c) for c in cols] for r in rows])
    return len(rows)


def upsert_insider(conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]) -> int:
    if not rows:
        return 0
    cols = [
        "symbol",
        "security_code",
        "notice_date",
        "start_date",
        "end_date",
        "trade_date",
        "holder_name",
        "direction",
        "change_num",
        "change_num_symbol",
        "change_rate",
        "trade_average_price",
        "close_price",
        "holder_num_after",
        "after_change_rate",
        "source",
        "source_url",
        "fetched_at",
    ]
    placeholders = ",".join("?" for _ in cols)
    sql = f"INSERT OR REPLACE INTO insider_share_change ({','.join(cols)}) VALUES ({placeholders})"
    conn.executemany(sql, [[r.get(c) for c in cols] for r in rows])
    return len(rows)


def record_ledger(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    source: str,
    endpoint: str,
    status: str,
    attempts: int = 0,
    records_fetched: int = 0,
    last_error: str | None = None,
    request_url: str | None = None,
    started_at: str | None = None,
    finished_at: str | None = None,
    note: str | None = None,
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO sync_ledger (task_key, source, endpoint, status, attempts,
            records_fetched, last_error, request_url, started_at, finished_at,
            updated_at, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_key) DO UPDATE SET
            source=excluded.source, endpoint=excluded.endpoint,
            status=excluded.status, attempts=excluded.attempts,
            records_fetched=excluded.records_fetched,
            last_error=excluded.last_error, request_url=excluded.request_url,
            started_at=excluded.started_at, finished_at=excluded.finished_at,
            updated_at=excluded.updated_at, note=excluded.note
        """,
        (
            task_key,
            source,
            endpoint,
            status,
            attempts,
            records_fetched,
            last_error,
            request_url,
            started_at,
            finished_at,
            now,
            note,
        ),
    )


def ledger_status(conn: sqlite3.Connection, task_key: str) -> str | None:
    row = conn.execute("SELECT status FROM sync_ledger WHERE task_key=?", (task_key,)).fetchone()
    return str(row["status"]) if row else None


def set_metadata(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO metadata (key,value,updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, datetime.now().isoformat(timespec="seconds")),
    )


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------
def parse_sse_shares(
    payload: Mapping[str, Any], trade_date: str, source_url: str, fetched_at: str
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in payload.get("result") or []:
        code = str(item.get("SEC_CODE") or "").strip()
        if not code:
            continue
        stat_date = _norm_date(item.get("STAT_DATE")) or _norm_date(trade_date)
        shares_wan = _to_float(item.get("TOT_VOL"))
        rows.append(
            {
                "exchange": "SSE",
                "fund_code": code,
                "sec_name": str(item.get("SEC_NAME") or "").strip(),
                "trade_date": stat_date,
                "etf_type": str(item.get("ETF_TYPE") or "").strip(),
                "shares_wan": shares_wan,
                "shares_units": shares_wan * 10000.0 if shares_wan is not None else None,
                "snapshot_flag": "DAILY_SERIES",
                "source": "SSE_COMMON_QUERY",
                "source_url": source_url,
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_szse_share(
    payload: Any, fund_code: str, source_url: str, fetched_at: str
) -> dict[str, Any] | None:
    if not isinstance(payload, list):
        return None
    part = next(
        (p for p in payload if isinstance(p, Mapping) and (p.get("data") or p.get("metadata"))),
        None,
    )
    if part is None:
        return None
    meta = part.get("metadata") or {}
    data = part.get("data") or []
    row = next(
        (
            r
            for r in data
            if fund_code in str(r.get("sys_key") or "") or fund_code in str(r.get("jjjcurl") or "")
        ),
        data[0] if data else None,
    )
    if row is None:
        return None
    snapshot_date = None
    subname = str(meta.get("subname") or "")
    match = re.search(r"\d{4}-\d{2}-\d{2}", subname)
    if match:
        snapshot_date = match.group(0)
    name_match = re.search(r"<u>(.*?)</u>", str(row.get("jjjcurl") or ""))
    sec_name = name_match.group(1).strip() if name_match else str(row.get("jjjcurl") or "")[:60]
    shares_wan = _to_float(row.get("dqgm"))
    return {
        "exchange": "SZSE",
        "fund_code": fund_code,
        "sec_name": sec_name,
        "trade_date": snapshot_date,
        "etf_type": str(row.get("jjlb") or "ETF"),
        "shares_wan": shares_wan,
        "shares_units": shares_wan * 10000.0 if shares_wan is not None else None,
        "snapshot_flag": "SINGLE_SNAPSHOT_ONLY",
        "source": "SZSE_SHOW_REPORT_1105",
        "source_url": source_url,
        "fetched_at": fetched_at,
    }


def parse_szse_nav(
    payload: Any, fund_code: str, source_url: str, fetched_at: str
) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        return []
    part = next(
        (p for p in payload if isinstance(p, Mapping) and p.get("data")),
        None,
    )
    if part is None:
        return []
    rows: list[dict[str, Any]] = []
    for r in part.get("data") or []:
        nav_date = _norm_date(r.get("nav_date"))
        if not nav_date:
            continue
        rows.append(
            {
                "fund_code": str(r.get("fund_code") or fund_code),
                "nav_date": nav_date,
                "nav_per_share": _to_float(r.get("nav_per_share")),
                "security_short_name": str(r.get("security_short_name") or ""),
                "source": "SZSE_SHOW_REPORT_1785_CHILD",
                "source_url": source_url,
                "fetched_at": fetched_at,
            }
        )
    return rows


def _em_data(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    result = payload.get("result") or {}
    data = result.get("data") if isinstance(result, Mapping) else None
    return list(data or [])


def parse_em_holder(
    payload: Mapping[str, Any], symbol: str, source_url: str, fetched_at: str
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for r in _em_data(payload):
        end_date = _norm_date(r.get("END_DATE"))
        notice_date = _norm_date(r.get("HOLD_NOTICE_DATE"))
        if not end_date or not notice_date:
            continue
        rows.append(
            {
                "symbol": symbol,
                "security_code": str(r.get("SECURITY_CODE") or ""),
                "end_date": end_date,
                "hold_notice_date": notice_date,
                "holder_num": _to_float(r.get("HOLDER_NUM")),
                "holder_num_change": _to_float(r.get("HOLDER_NUM_CHANGE")),
                "holder_num_ratio": _to_float(r.get("HOLDER_NUM_RATIO")),
                "interval_change_ratio": _to_float(r.get("INTERVAL_CHRATE")),
                "pre_holder_num": _to_float(r.get("PRE_HOLDER_NUM")),
                "pre_end_date": _norm_date(r.get("PRE_END_DATE")),
                "change_reason": str(r.get("CHANGE_REASON") or ""),
                "report_label": str(r.get("REPORT") or ""),
                "total_a_shares": _to_float(r.get("TOTAL_A_SHARES")),
                "avg_market_cap": _to_float(r.get("AVG_MARKET_CAP")),
                "close_price": _to_float(r.get("CLOSE_PRICE")),
                "source": "EASTMONEY_RPT_HOLDERNUM_DET",
                "source_url": source_url,
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_em_margin(
    payload: Mapping[str, Any], symbol: str, source_url: str, fetched_at: str
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for r in _em_data(payload):
        trade_date = _norm_date(r.get("DATE"))
        if not trade_date:
            continue
        rows.append(
            {
                "symbol": symbol,
                "security_code": str(r.get("SCODE") or ""),
                "trade_date": trade_date,
                "rzye": _to_float(r.get("RZYE")),
                "rzjme": _to_float(r.get("RZJME")),
                "rzmre": _to_float(r.get("RZMRE")),
                "rzche": _to_float(r.get("RZCHE")),
                "rqye": _to_float(r.get("RQYE")),
                "rqyl": _to_float(r.get("RQYL")),
                "rzrqye": _to_float(r.get("RZRQYE")),
                "close_price": _to_float(r.get("SPJ")),
                "change_pct": _to_float(r.get("ZDF")),
                "market": str(r.get("MARKET") or ""),
                "source": "EASTMONEY_RPTA_WEB_RZRQ_GGMX",
                "source_url": source_url,
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_em_lift(
    payload: Mapping[str, Any], symbol: str, source_url: str, fetched_at: str
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for r in _em_data(payload):
        free_date = _norm_date(r.get("FREE_DATE"))
        if not free_date:
            continue
        rows.append(
            {
                "symbol": symbol,
                "security_code": str(r.get("SECURITY_CODE") or ""),
                "free_date": free_date,
                "batch_holder_num": _to_float(r.get("BATCH_HOLDER_NUM")),
                "current_free_shares": _to_float(r.get("CURRENT_FREE_SHARES")),
                "lift_market_cap": _to_float(r.get("LIFT_MARKET_CAP")),
                "free_shares_type": str(r.get("FREE_SHARES_TYPE") or ""),
                "free_shares": _to_float(r.get("FREE_SHARES")),
                "non_free_shares": _to_float(r.get("NON_FREE_SHARES")),
                "free_ratio": _to_float(r.get("FREE_RATIO")),
                "total_ratio": _to_float(r.get("TOTAL_RATIO")),
                "able_free_shares": _to_float(r.get("ABLE_FREE_SHARES")),
                "alift_market_cap": _to_float(r.get("ALIFT_MARKET_CAP")),
                "listing_state": str(r.get("LISTING_STATE") or ""),
                "is_new": str(r.get("IS_NEW") or ""),
                "source": "EASTMONEY_RPT_LIFT_STAGE",
                "source_url": source_url,
                "fetched_at": fetched_at,
            }
        )
    return rows


def parse_em_insider(
    payload: Mapping[str, Any], symbol: str, source_url: str, fetched_at: str
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for r in _em_data(payload):
        notice_date = _norm_date(r.get("NOTICE_DATE"))
        if not notice_date:
            continue
        rows.append(
            {
                "symbol": symbol,
                "security_code": str(r.get("SECURITY_CODE") or ""),
                "notice_date": notice_date,
                "start_date": _norm_date(r.get("START_DATE")),
                "end_date": _norm_date(r.get("END_DATE")),
                "trade_date": _norm_date(r.get("TRADE_DATE")),
                "holder_name": str(r.get("HOLDER_NAME") or ""),
                "direction": str(r.get("DIRECTION") or ""),
                "change_num": _to_float(r.get("CHANGE_NUM")),
                "change_num_symbol": _to_float(r.get("CHANGE_NUM_SYMBOL")),
                "change_rate": _to_float(r.get("CHANGE_RATE")),
                "trade_average_price": _to_float(r.get("TRADE_AVERAGE_PRICE")),
                "close_price": _to_float(r.get("CLOSE_PRICE")),
                "holder_num_after": _to_float(r.get("AFTER_HOLDER_NUM")),
                "after_change_rate": _to_float(r.get("AFTER_CHANGE_RATE")),
                "source": "EASTMONEY_RPT_SHARE_HOLDER_INCREASE",
                "source_url": source_url,
                "fetched_at": fetched_at,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# PIT readers and summaries
# ---------------------------------------------------------------------------
def latest_holder_num(
    conn: sqlite3.Connection, symbol: str, as_of_date: str, threshold_pct: float = 0.0
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM holder_num_pit WHERE symbol=? AND hold_notice_date < ? "
        "ORDER BY end_date DESC, hold_notice_date DESC",
        (symbol, as_of_date),
    ).fetchall()
    excluded = conn.execute(
        "SELECT COUNT(*) AS n FROM holder_num_pit WHERE symbol=? AND hold_notice_date >= ?",
        (symbol, as_of_date),
    ).fetchone()["n"]
    if not rows:
        return {
            "status": "NO_PIT_DATA",
            "symbol": symbol,
            "as_of_date": as_of_date,
            "excluded_future_rows": int(excluded),
            "stance": "NO_PIT_DATA",
            "score": 0,
            "latest": None,
        }
    latest = dict(rows[0])
    ratio = latest.get("holder_num_ratio")
    if ratio is None:
        stance = "NEUTRAL"
    elif ratio < -abs(threshold_pct):
        stance = "CONVERGENCE"
    elif ratio > abs(threshold_pct):
        stance = "DIVERGENCE"
    else:
        stance = "NEUTRAL"
    score = 1 if stance == "CONVERGENCE" else (-1 if stance == "DIVERGENCE" else 0)
    return {
        "status": "PIT_VISIBLE",
        "symbol": symbol,
        "as_of_date": as_of_date,
        "excluded_future_rows": int(excluded),
        "latest": latest,
        "visible_row_count": len(rows),
        "stance": stance,
        "score": score,
    }


def margin_summary(
    conn: sqlite3.Connection,
    symbol: str,
    as_of_date: str,
    windows: Sequence[int] = (5, 20),
    *,
    balance_change_threshold_pct: float = 0.0,
    net_buy_threshold_cny: float = 0.0,
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM stock_margin_daily WHERE symbol=? AND trade_date < ? "
        "ORDER BY trade_date ASC",
        (symbol, as_of_date),
    ).fetchall()
    excluded = conn.execute(
        "SELECT COUNT(*) AS n FROM stock_margin_daily WHERE symbol=? AND trade_date >= ?",
        (symbol, as_of_date),
    ).fetchone()["n"]
    if not rows:
        return {
            "status": "NO_PIT_DATA",
            "symbol": symbol,
            "as_of_date": as_of_date,
            "t_minus_1_cutoff": as_of_date,
            "excluded_t0_or_future_rows": int(excluded),
            "stance": "NO_PIT_DATA",
            "score": 0,
        }
    latest = dict(rows[-1])
    changes: dict[int, float | None] = {}
    net_buys: dict[int, float | None] = {}
    for w in windows:
        w = int(w)
        if len(rows) > w:
            prev = rows[-1 - w]
            prev_bal = prev["rzye"]
            latest_bal = latest["rzye"]
            if prev_bal is not None and latest_bal is not None and prev_bal > 0:
                changes[w] = latest_bal / prev_bal - 1.0
            else:
                changes[w] = None
            net_buys[w] = sum(float(r["rzjme"] or 0.0) for r in rows[-w:])
        else:
            changes[w] = None
            net_buys[w] = None
    primary_w = int(windows[0]) if windows else 5
    c5 = changes.get(primary_w)
    n5 = net_buys.get(primary_w)
    if c5 is None or n5 is None:
        stance = "MIXED_OR_NEUTRAL"
    elif c5 > balance_change_threshold_pct and n5 > net_buy_threshold_cny:
        stance = "LEVERAGE_INCREASE"
    elif c5 < -abs(balance_change_threshold_pct) and n5 < -abs(net_buy_threshold_cny):
        stance = "LEVERAGE_DECREASE"
    else:
        stance = "MIXED_OR_NEUTRAL"
    score = 1 if stance == "LEVERAGE_INCREASE" else (-1 if stance == "LEVERAGE_DECREASE" else 0)
    return {
        "status": "PIT_VISIBLE",
        "symbol": symbol,
        "as_of_date": as_of_date,
        "t_minus_1_cutoff": str(latest["trade_date"]),
        "excluded_t0_or_future_rows": int(excluded),
        "visible_row_count": len(rows),
        "latest": latest,
        "windows": [int(w) for w in windows],
        "balance_changes": {str(k): v for k, v in changes.items()},
        "net_buys": {str(k): v for k, v in net_buys.items()},
        "stance": stance,
        "score": score,
    }


def _ratio_pct(value: float | None) -> float | None:
    if value is None:
        return None
    return value * 100.0 if abs(value) <= 1.0 else value


def lift_summary(
    conn: sqlite3.Connection,
    symbol: str,
    as_of_date: str,
    horizons: Sequence[int] = (20, 60),
    *,
    peak_ratio_pct: float = 3.0,
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM lift_unlock_calendar WHERE symbol=? ORDER BY free_date ASC",
        (symbol,),
    ).fetchall()
    as_of = date.fromisoformat(as_of_date)
    future = [dict(r) for r in rows if r["free_date"] and r["free_date"] > as_of_date]
    horizon_data: dict[str, Any] = {}
    for h in horizons:
        h = int(h)
        end = (as_of + timedelta(days=h)).isoformat()
        selected = [r for r in future if r["free_date"] <= end]
        sum_shares = sum(float(r["current_free_shares"] or 0.0) for r in selected)
        sum_cap = sum(float(r["lift_market_cap"] or 0.0) for r in selected)
        ratio_pcts = [_ratio_pct(r.get("free_ratio")) for r in selected]
        sum_ratio_pct = sum(x for x in ratio_pcts if x is not None)
        horizon_data[str(h)] = {
            "horizon_days": h,
            "end_date": end,
            "has_unlock": bool(selected),
            "count": len(selected),
            "rows": selected,
            "sum_current_free_shares": sum_shares if selected else 0.0,
            "sum_lift_market_cap": sum_cap if selected else 0.0,
            "sum_free_ratio_pct": sum_ratio_pct if selected else 0.0,
            "peak": bool(selected and sum_ratio_pct >= peak_ratio_pct),
        }
    max_h = max(int(h) for h in horizons) if horizons else 60
    peak_any = any(v["peak"] for v in horizon_data.values())
    return {
        "status": "PIT_VISIBLE",
        "symbol": symbol,
        "as_of_date": as_of_date,
        "stored_row_count": len(rows),
        "future_row_count": len(future),
        "horizons": horizon_data,
        "has_future_unlock_20d": horizon_data.get("20", {}).get("has_unlock", False),
        "has_future_unlock_60d": horizon_data.get(str(max_h), {}).get("has_unlock", False),
        "peak_flag": peak_any,
        "score": -1 if peak_any else 0,
    }


def insider_summary(
    conn: sqlite3.Connection,
    symbol: str,
    as_of_date: str,
    window_days: int = 90,
    *,
    net_threshold_shares: float = 0.0,
) -> dict[str, Any]:
    as_of = date.fromisoformat(as_of_date)
    start = (as_of - timedelta(days=window_days)).isoformat()
    rows = conn.execute(
        "SELECT * FROM insider_share_change WHERE symbol=? AND notice_date < ? "
        "AND notice_date >= ? "
        "ORDER BY notice_date DESC",
        (symbol, as_of_date, start),
    ).fetchall()
    excluded_future = conn.execute(
        "SELECT COUNT(*) AS n FROM insider_share_change WHERE symbol=? AND notice_date >= ?",
        (symbol, as_of_date),
    ).fetchone()["n"]
    rows = [dict(r) for r in rows]
    increase_count = 0
    reduction_count = 0
    net = 0.0
    for r in rows:
        direction = str(r.get("direction") or "")
        change = r.get("change_num_symbol")
        if change is None:
            change = r.get("change_num") or 0.0
            if "减" in direction:
                change = -abs(float(change))
            elif "增" in direction:
                change = abs(float(change))
        change = float(change or 0.0)
        net += change
        if "减" in direction or change < 0:
            reduction_count += 1
        elif "增" in direction or change > 0:
            increase_count += 1
    if not rows:
        stance = "NO_RECENT_FILINGS"
    elif net < -abs(net_threshold_shares):
        stance = "INSIDER_NET_REDUCTION"
    elif net > abs(net_threshold_shares):
        stance = "INSIDER_NET_INCREASE"
    else:
        stance = "MIXED_OR_NEUTRAL"
    score = (
        1 if stance == "INSIDER_NET_INCREASE" else (-1 if stance == "INSIDER_NET_REDUCTION" else 0)
    )
    return {
        "status": "PIT_VISIBLE",
        "symbol": symbol,
        "as_of_date": as_of_date,
        "window_start": start,
        "window_days": window_days,
        "excluded_future_rows": int(excluded_future),
        "row_count": len(rows),
        "rows": rows,
        "increase_count": increase_count,
        "reduction_count": reduction_count,
        "net_change_symbol": net,
        "stance": stance,
        "score": score,
    }


def _price_lookup(price_map: Mapping[str, float] | None, d: str) -> float | None:
    if not price_map:
        return None
    return price_map.get(d)


def etf_share_summary(
    conn: sqlite3.Connection,
    exchange: str,
    fund_code: str,
    as_of_date: str,
    windows: Sequence[int] = (5, 10),
    *,
    price_map: Mapping[str, float] | None = None,
    price_source: str = "IDEA009_RAW_CLOSE_UNADJUSTED",
    threshold_pct: float = 0.0,
) -> dict[str, Any]:
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM etf_shares_daily WHERE exchange=? AND fund_code=? AND trade_date <= ? "
            "ORDER BY trade_date ASC",
            (exchange, fund_code, as_of_date),
        ).fetchall()
    ]
    nav_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM etf_nav_daily WHERE fund_code=? AND nav_date <= ? ORDER BY nav_date ASC",
            (fund_code, as_of_date),
        ).fetchall()
    ]
    latest_nav = dict(nav_rows[-1]) if nav_rows else None
    if not rows:
        return {
            "status": "NO_DATA",
            "exchange": exchange,
            "fund_code": fund_code,
            "as_of_date": as_of_date,
            "history_days": 0,
            "snapshot_flag": None,
            "stance": "NO_DATA",
            "score": 0,
            "reason": "NO_ETF_SHARE_ROWS",
            "latest_nav": latest_nav,
        }
    latest = dict(rows[-1])
    snapshot_flag = str(latest.get("snapshot_flag") or "")
    if snapshot_flag == "SINGLE_SNAPSHOT_ONLY" or len(rows) == 1:
        return {
            "status": "SINGLE_SNAPSHOT_ONLY",
            "exchange": exchange,
            "fund_code": fund_code,
            "as_of_date": as_of_date,
            "history_days": len(rows),
            "snapshot_flag": snapshot_flag or "SINGLE_SNAPSHOT_ONLY",
            "latest": latest,
            "latest_nav": latest_nav,
            "changes_pct": {str(w): None for w in windows},
            "net_share_change_units": {str(w): None for w in windows},
            "flow_proxy_cny": {str(w): None for w in windows},
            "latest_flow_proxy_cny": None,
            "daily_flows": [],
            "price_basis": "NOT_APPLICABLE_SINGLE_SNAPSHOT",
            "stance": "SINGLE_SNAPSHOT_ONLY",
            "score": 0,
            "reason": "SINGLE_SNAPSHOT_ONLY_HISTORY_PENDING_DAILY_ACCUMULATION",
            "note": (
                "深交所接口当前仅提供单日份额快照；需每日同步后在 SQLite 中逐日积累，"
                "绝不编造历史申赎。"
            ),
        }
    changes: dict[str, float | None] = {}
    net_changes: dict[str, float | None] = {}
    for w in windows:
        w = int(w)
        if len(rows) > w:
            prev = rows[-1 - w]
            cur_units = latest.get("shares_units")
            prev_units = prev.get("shares_units")
            if cur_units is not None and prev_units is not None and prev_units != 0:
                changes[str(w)] = float(cur_units) / float(prev_units) - 1.0
                net_changes[str(w)] = float(cur_units) - float(prev_units)
            else:
                changes[str(w)] = None
                net_changes[str(w)] = None
        else:
            changes[str(w)] = None
            net_changes[str(w)] = None
    daily_flows: list[dict[str, Any]] = []
    for i in range(1, len(rows)):
        prev = rows[i - 1]
        cur = rows[i]
        prev_units = prev.get("shares_units")
        cur_units = cur.get("shares_units")
        delta = (
            float(cur_units) - float(prev_units)
            if cur_units is not None and prev_units is not None
            else None
        )
        price = _price_lookup(price_map, str(prev["trade_date"]))
        price_date = str(prev["trade_date"])
        basis = price_source if price is not None else "PRICE_MISSING_NO_PREV_NAV_OR_IDEA009_PRICE"
        if price is None:
            price = _price_lookup(price_map, str(cur["trade_date"]))
            if price is not None:
                price_date = str(cur["trade_date"])
                basis = f"{price_source}_SAME_DATE_FALLBACK"
        flow = delta * price if delta is not None and price is not None else None
        daily_flows.append(
            {
                "trade_date": str(cur["trade_date"]),
                "prev_trade_date": str(prev["trade_date"]),
                "delta_shares_units": delta,
                "price_used": price,
                "price_date": price_date,
                "price_basis": basis,
                "flow_proxy_cny": flow,
            }
        )
    flow_windows: dict[str, float | None] = {}
    for w in windows:
        w = int(w)
        tail = daily_flows[-w:] if len(daily_flows) >= w else []
        if len(tail) == w and all(x["flow_proxy_cny"] is not None for x in tail):
            flow_windows[str(w)] = sum(float(x["flow_proxy_cny"]) for x in tail)
        else:
            flow_windows[str(w)] = None
    primary_w = str(int(windows[0])) if windows else "5"
    primary_change = changes.get(primary_w)
    if primary_change is None:
        stance = "FLAT_OR_NEUTRAL"
    elif primary_change > threshold_pct:
        stance = "NET_SUBSCRIPTION"
    elif primary_change < -abs(threshold_pct):
        stance = "NET_REDEMPTION"
    else:
        stance = "FLAT_OR_NEUTRAL"
    score = 1 if stance == "NET_SUBSCRIPTION" else (-1 if stance == "NET_REDEMPTION" else 0)
    latest_flow = daily_flows[-1]["flow_proxy_cny"] if daily_flows else None
    return {
        "status": "DAILY_SERIES",
        "exchange": exchange,
        "fund_code": fund_code,
        "as_of_date": as_of_date,
        "history_days": len(rows),
        "snapshot_flag": snapshot_flag,
        "latest": latest,
        "latest_nav": latest_nav,
        "changes_pct": changes,
        "net_share_change_units": net_changes,
        "flow_proxy_cny": flow_windows,
        "latest_flow_proxy_cny": latest_flow,
        "daily_flows": daily_flows,
        "price_basis": price_source
        if any(x["price_used"] is not None for x in daily_flows)
        else "PRICE_MISSING_NO_PREV_NAV_OR_IDEA009_PRICE",
        "stance": stance,
        "score": score,
        "reason": None,
    }


# ---------------------------------------------------------------------------
# External context readers
# ---------------------------------------------------------------------------
def load_idea009_raw_close_map(
    path: str | Path | None,
) -> tuple[dict[str, dict[str, float]], dict[str, Any]]:
    """Return {symbol: {date: unadjusted close}} from IDEA-009 raw bars."""
    if path is None:
        return {}, {"status": "NOT_PROVIDED"}
    p = Path(path)
    if not p.is_file():
        return {}, {"status": "FILE_MISSING", "path": str(p)}
    with p.open("r", encoding="utf-8") as handle:
        obj = json.load(handle)
    out: dict[str, dict[str, float]] = {}
    for symbol, data in (obj.get("symbols") or {}).items():
        raw = data.get("raw") or {}
        bars = raw.get("bars") or []
        out[symbol] = {
            str(b["date"]): float(b["close"])
            for b in bars
            if b.get("date") and b.get("close") is not None
        }
    return out, {
        "status": "OK",
        "path": str(p),
        "sha256": _sha256(p),
        "schema": obj.get("schema"),
        "as_of_date": obj.get("as_of_date"),
        "symbols": sorted(out),
    }


def load_idea002_counts(
    path: str | Path | None, as_of_date: str, window_days: int = 90
) -> dict[str, Any]:
    if path is None:
        return {"status": "NOT_PROVIDED", "window_days": window_days, "by_symbol": {}}
    p = Path(path)
    if not p.is_file():
        return {
            "status": "FILE_MISSING",
            "path": str(p),
            "window_days": window_days,
            "by_symbol": {},
        }
    with p.open("r", encoding="utf-8") as handle:
        obj = json.load(handle)
    as_of = date.fromisoformat(as_of_date)
    start = (as_of - timedelta(days=window_days)).isoformat()
    by_symbol: dict[str, dict[str, int]] = {}
    for ann in obj.get("all_announcements") or []:
        code = str(ann.get("std_code") or "")
        tag = str(ann.get("action_tag") or "")
        if code not in {s for s, _name in STOCK_UNIVERSE}:
            continue
        if tag not in {"SHARE_BUYBACK", "SHARE_CHANGE_REDUCTION"}:
            continue
        pub = str(ann.get("first_public_at") or "")[:10]
        if not pub or not (start <= pub < as_of_date):
            continue
        entry = by_symbol.setdefault(code, {"buyback_count": 0, "reduction_count": 0})
        if tag == "SHARE_BUYBACK":
            entry["buyback_count"] += 1
        else:
            entry["reduction_count"] += 1
    for code, _name in STOCK_UNIVERSE:
        by_symbol.setdefault(code, {"buyback_count": 0, "reduction_count": 0})
    return {
        "status": "OK",
        "path": str(p),
        "sha256": _sha256(p),
        "schema": obj.get("schema"),
        "generated_at": obj.get("generated_at"),
        "window_start": start,
        "as_of_date": as_of_date,
        "window_days": window_days,
        "by_symbol": by_symbol,
    }


# ---------------------------------------------------------------------------
# M2A dimension
# ---------------------------------------------------------------------------
def extract_m2a_dimension(
    m2a_payload: Mapping[str, Any] | None,
    symbol: str,
    *,
    equilibrium_lean_by_wave_direction: bool = True,
) -> dict[str, Any]:
    if not m2a_payload:
        return {"status": "M2A_NOT_PROVIDED", "symbol": symbol, "lean": "UNKNOWN", "score": 0}
    for entry in m2a_payload.get("user_symbols") or []:
        if entry.get("symbol") != symbol:
            continue
        analysis = entry.get("analysis") or {}
        latest = analysis.get("latest") or {}
        wave = latest.get("wave_state") or {}
        state = latest.get("state")
        state_cn = latest.get("state_cn")
        direction = wave.get("direction")
        direction_cn = wave.get("direction_cn")
        events = [e.get("event_cn") for e in latest.get("events") or []]
        if state in {"DEMAND_DOMINANT", "ABSORPTION_WATCH"}:
            lean = "DEMAND"
        elif state in {"SUPPLY_PRESSURE", "DISTRIBUTION_WARN"}:
            lean = "SUPPLY"
        elif state == "EQUILIBRIUM":
            if equilibrium_lean_by_wave_direction:
                if direction == "UP":
                    lean = "DEMAND"
                elif direction == "DOWN":
                    lean = "SUPPLY"
                else:
                    lean = "NEUTRAL"
            else:
                lean = "NEUTRAL"
        else:
            lean = "UNKNOWN"
        score = {"DEMAND": 1, "SUPPLY": -1}.get(lean, 0)
        return {
            "status": "AVAILABLE",
            "symbol": symbol,
            "display_name": entry.get("display_name") or entry.get("name"),
            "as_of": analysis.get("as_of"),
            "state": state,
            "state_cn": state_cn,
            "wave_direction": direction,
            "wave_direction_cn": direction_cn,
            "wave_start_date": wave.get("start_date"),
            "wave_ret_so_far": wave.get("wave_ret_so_far"),
            "events_cn": events,
            "lean": lean,
            "score": score,
            "source": "outputs/wyckoff_m2a_2026_12_23.json",
        }
    return {
        "status": "NOT_IN_M2A_OUTPUT",
        "symbol": symbol,
        "lean": "UNKNOWN",
        "score": 0,
        "note": "该标的未包含在 M2A 用户 6 只标的输出中，量价状态待后续接入。",
    }


# ---------------------------------------------------------------------------
# Cross-validation
# ---------------------------------------------------------------------------
def _make_hypothesis(
    hypothesis_id: str,
    label: str,
    statement: str,
    support: Sequence[str],
    counter: Sequence[str],
    discriminating: Sequence[str],
    falsifiers: Sequence[str],
) -> dict[str, Any]:
    assert_no_unsourced_actor_claims(statement)
    assert_no_unsourced_actor_claims(label)
    return {
        "hypothesis_id": hypothesis_id,
        "label": label,
        "statement": statement,
        "coexistence_relation": "COEXIST",
        "support_candidates": list(support),
        "counter_candidates": list(counter),
        "discriminating_evidence": list(discriminating),
        "falsifiers": list(falsifiers),
        "review_dates": [],
        "review_dates_status": "NOT_YET_OBSERVED",
        "review_horizons_trading_days": [5, 10, 20],
        "actor_identity_status": "UNIDENTIFIED",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
        "broker_connected": False,
    }


def _hard_supply_score(
    lift: Mapping[str, Any] | None,
    insider: Mapping[str, Any] | None,
    idea002_counts: Mapping[str, int] | None,
) -> dict[str, Any]:
    if lift is None and insider is None:
        return {"stance": "NOT_APPLICABLE_ETF", "score": 0}
    peak = bool(lift and lift.get("peak_flag"))
    insider_reduction = bool(insider and insider.get("stance") == "INSIDER_NET_REDUCTION")
    insider_increase = bool(insider and insider.get("stance") == "INSIDER_NET_INCREASE")
    buyback = int((idea002_counts or {}).get("buyback_count", 0))
    reduction = int((idea002_counts or {}).get("reduction_count", 0))
    risk = peak or insider_reduction or reduction > buyback
    support = (insider_increase or buyback > reduction) and not peak
    if risk and not support:
        stance, score = "HARD_SUPPLY_RISK", -1
    elif support and not risk:
        stance, score = "HARD_SUPPLY_SUPPORT", 1
    elif risk and support:
        stance, score = "MIXED_OR_NEUTRAL", 0
    else:
        stance, score = "NO_HARD_SUPPLY_RISK_NEUTRAL", 0
    return {
        "stance": stance,
        "score": score,
        "unlock_peak": peak,
        "insider_reduction": insider_reduction,
        "insider_increase": insider_increase,
        "idea002_buyback_count": buyback,
        "idea002_reduction_count": reduction,
    }


def _conclusion(
    m2a_dim: Mapping[str, Any],
    dimension_scores: Sequence[tuple[str, int]],
    config: Mapping[str, Any],
) -> dict[str, Any]:
    labels = config["cross_validation"]
    lean = m2a_dim.get("lean", "UNKNOWN")
    if lean not in {"DEMAND", "SUPPLY"}:
        return {
            "code": "PRICE_ONLY",
            "label": labels["price_only_label"],
            "reason": f"量价方向为{_LEAN_CN.get(lean, '未知')}，不形成同向/背离比较。",
            "same_count": 0,
            "opposite_count": 0,
        }
    sign = 1 if lean == "DEMAND" else -1
    same = sum(1 for _name, s in dimension_scores if s == sign)
    opposite = sum(1 for _name, s in dimension_scores if s == -sign)
    if same == 0 and opposite == 0:
        return {
            "code": "PRICE_ONLY",
            "label": labels["price_only_label"],
            "reason": "硬供需维度暂无可比较方向线索。",
            "same_count": same,
            "opposite_count": opposite,
        }
    if opposite > same:
        return {
            "code": "DIVERGENCE",
            "label": labels["divergence_label"],
            "reason": (
                f"量价偏{'需求' if sign > 0 else '供给'}，"
                f"但硬供需反向线索 {opposite} 项、同向 {same} 项。"
            ),
            "same_count": same,
            "opposite_count": opposite,
        }
    if same > opposite:
        return {
            "code": "SAME_DIRECTION",
            "label": labels["same_direction_label"],
            "reason": (
                f"量价偏{'需求' if sign > 0 else '供给'}，"
                f"硬供需同向 {same} 项、反向 {opposite} 项。"
            ),
            "same_count": same,
            "opposite_count": opposite,
        }
    return {
        "code": "DIVERGENCE",
        "label": labels["divergence_label"],
        "reason": f"量价与硬供需同向 {same} 项、反向 {opposite} 项，方向冲突需复核。",
        "same_count": same,
        "opposite_count": opposite,
    }


def cross_validate_card(
    *,
    symbol: str,
    display_name: str,
    asset_kind: str,
    m2a_dim: Mapping[str, Any],
    holder: Mapping[str, Any] | None,
    margin: Mapping[str, Any] | None,
    etf_flow: Mapping[str, Any] | None,
    lift: Mapping[str, Any] | None,
    insider: Mapping[str, Any] | None,
    idea002_counts: Mapping[str, int] | None,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    dimensions: list[tuple[str, int]] = []
    if holder and holder.get("score"):
        dimensions.append(("holder", int(holder["score"])))
    if margin and margin.get("score"):
        dimensions.append(("margin", int(margin["score"])))
    if etf_flow and etf_flow.get("score"):
        dimensions.append(("etf_flow", int(etf_flow["score"])))
    if asset_kind == "STOCK":
        hard = _hard_supply_score(lift, insider, idea002_counts)
        if hard.get("score"):
            dimensions.append(("hard_supply", int(hard["score"])))
    else:
        hard = {"stance": "NOT_APPLICABLE_ETF", "score": 0}
    conclusion = _conclusion(m2a_dim, dimensions, config)
    hypothesis_set: list[dict[str, Any]] = []
    if conclusion["code"] == "SAME_DIRECTION":
        hypothesis_set.append(
            _make_hypothesis(
                "M2B-SAME-DIRECTION-CONTINUATION",
                "量价与硬供需同向，延续线索",
                "量价状态与可见硬供需线索同向；后续需观察硬供需是否继续同向确认。",
                [
                    f"量价维度：{m2a_dim.get('state_cn', '未知')}，"
                    f"方向倾向{_LEAN_CN.get(str(m2a_dim.get('lean') or 'UNKNOWN'), '未知')}"
                ],
                ["硬供需数据可能滞后或口径不同，同向不等于因果"],
                ["后续解禁/减持/份额/融资是否继续同向", "下一期股东户数与两融是否确认"],
                ["硬供需方向反转且量价继续原方向", "同向线索被后续公告证伪"],
            )
        )
        hypothesis_set.append(
            _make_hypothesis(
                "M2B-SAME-DIRECTION-NOISE",
                "同向也可能来自共同噪音或滞后",
                "同向线索也可能来自共同市场噪音或披露滞后，需独立证据区分。",
                ["量价与硬供需同向只是描述性吻合"],
                ["未做统计显著性或因果识别"],
                ["跨期稳定性与独立样本", "公告实际发生时间与量价反应顺序"],
                ["独立样本中同向关系不成立"],
            )
        )
    elif conclusion["code"] == "DIVERGENCE":
        hypothesis_set.append(
            _make_hypothesis(
                "M2B-DIVERGENCE-REVIEW",
                "量价与硬供需背离，需复核",
                "量价与硬供需出现反向线索；需要复核口径、时滞与真实供需方向。",
                [
                    f"量价倾向{_LEAN_CN.get(str(m2a_dim.get('lean') or 'UNKNOWN'), '未知')}",
                    f"结论：{conclusion['label']}",
                ],
                ["硬供需数据可能滞后、口径不同或单日快照不足"],
                [
                    "下一期股东户数/两融/份额是否转向",
                    "解禁或减持是否真正实施",
                    "量价是否补跌或修复",
                ],
                ["硬供需与量价重新同向", "背离由数据错误导致"],
            )
        )
        hypothesis_set.append(
            _make_hypothesis(
                "M2B-DIVERGENCE-MEASUREMENT",
                "背离来自口径差异或数据滞后",
                "背离也可能来自价格口径、前一交易日时滞或单日快照差异，未必代表真实供需冲突。",
                ["存在按当时可得信息时点差异或缺失价格口径"],
                ["量价与硬供需均来自公开数据"],
                ["统一时点后的重算", "补齐历史份额/价格口径"],
                ["统一口径后背离消失"],
            )
        )
    else:
        hypothesis_set.append(
            _make_hypothesis(
                "M2B-PRICE-ONLY-WAIT",
                "仅量价观察，硬供需待积累",
                "当前硬供需可用维度不足或量价方向中性，暂只做量价观察并等待数据积累。",
                ["硬供需缺失/仅单日快照/量价中性"],
                ["已有硬供需数据可能提供线索但不足以定方向"],
                ["深交所份额逐日积累", "补齐宽基基金前日价格或净值"],
                ["硬供需积累后形成可比较方向"],
            )
        )
        hypothesis_set.append(
            _make_hypothesis(
                "M2B-PRICE-ONLY-FALSIFY",
                "后续硬供需可能确认或否定当前量价",
                "当前量价结论仍需后续硬供需数据确认或否定。",
                ["量价状态已知但硬供需方向未形成"],
                ["未来公告与资金流可能改变判断"],
                ["下一期股东户数、两融、解禁、份额变化"],
                ["硬供需与量价形成明确同向或背离"],
            )
        )
    for h in hypothesis_set:
        assert_no_unsourced_actor_claims(json.dumps(h, ensure_ascii=False))
    return {
        "symbol": symbol,
        "display_name": display_name,
        "asset_kind": asset_kind,
        "dimensions": {
            "A_volume_price": dict(m2a_dim),
            "B_holder_concentration": dict(holder)
            if holder is not None
            else {"status": "NOT_APPLICABLE"},
            "C_leverage_or_etf_flow": dict(etf_flow)
            if etf_flow is not None
            else (dict(margin) if margin is not None else {"status": "NOT_APPLICABLE"}),
            "D_hard_supply": {
                "lift": dict(lift) if lift is not None else None,
                "insider": dict(insider) if insider is not None else None,
                "idea002_events": dict(idea002_counts) if idea002_counts is not None else None,
                "stance": hard.get("stance"),
                "score": hard.get("score", 0),
                "detail": hard,
            },
        },
        "direction_scores": {name: score for name, score in dimensions},
        "conclusion": conclusion,
        "hypotheses": hypothesis_set,
        "actor_identity_status": "UNIDENTIFIED",
        "actor_identity_evidence_refs": [],
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
        "broker_connected": False,
    }


def build_cross_validation_payload(
    *,
    db_path: str | Path,
    m2a_path: str | Path,
    idea009_path: str | Path | None,
    idea002_path: str | Path | None,
    config: Mapping[str, Any],
    as_of_date: str = "2026-12-23",
) -> dict[str, Any]:
    db_path = Path(db_path)
    m2a_path = Path(m2a_path)
    conn = connect(db_path, readonly=True)
    try:
        with m2a_path.open("r", encoding="utf-8") as handle:
            m2a_payload = json.load(handle)
        raw_close_map, idea009_meta = load_idea009_raw_close_map(idea009_path)
        idea002 = load_idea002_counts(
            idea002_path, as_of_date, int(config["windows"]["insider_window_days"])
        )
        windows_etf = [int(x) for x in config["windows"]["etf_change_windows_days"]]
        windows_margin = [int(x) for x in config["windows"]["margin_change_windows_days"]]
        horizons = [int(x) for x in config["windows"]["unlock_horizons_days"]]
        thresholds = config["thresholds"]
        cards: list[dict[str, Any]] = []
        # Stocks
        for symbol, name in STOCK_UNIVERSE:
            m2a_dim = extract_m2a_dimension(
                m2a_payload,
                symbol,
                equilibrium_lean_by_wave_direction=bool(
                    config["cross_validation"]["equilibrium_lean_by_wave_direction"]
                ),
            )
            holder = latest_holder_num(
                conn,
                symbol,
                as_of_date,
                float(thresholds["holder_change_ratio_threshold_pct"]),
            )
            margin = margin_summary(
                conn,
                symbol,
                as_of_date,
                windows_margin,
                balance_change_threshold_pct=float(
                    thresholds["margin_balance_change_threshold_pct"]
                ),
                net_buy_threshold_cny=float(thresholds["margin_net_buy_threshold_cny"]),
            )
            lift = lift_summary(
                conn,
                symbol,
                as_of_date,
                horizons,
                peak_ratio_pct=float(thresholds["unlock_peak_ratio_pct"]),
            )
            insider = insider_summary(
                conn,
                symbol,
                as_of_date,
                int(config["windows"]["insider_window_days"]),
                net_threshold_shares=float(thresholds["insider_net_threshold_shares"]),
            )
            counts = idea002.get("by_symbol", {}).get(symbol)
            card = cross_validate_card(
                symbol=symbol,
                display_name=name,
                asset_kind="STOCK",
                m2a_dim=m2a_dim,
                holder=holder,
                margin=margin,
                etf_flow=None,
                lift=lift,
                insider=insider,
                idea002_counts=counts,
                config=config,
            )
            cards.append(card)
        # ETFs
        for exchange, code, name, role in ETF_UNIVERSE:
            symbol = f"{code}.{'SH' if exchange == 'SSE' else 'SZ'}"
            m2a_dim = extract_m2a_dimension(
                m2a_payload,
                symbol,
                equilibrium_lean_by_wave_direction=bool(
                    config["cross_validation"]["equilibrium_lean_by_wave_direction"]
                ),
            )
            price_map = raw_close_map.get(symbol, {}) if symbol in _USER_ETF_SYMBOLS else {}
            etf_flow = etf_share_summary(
                conn,
                exchange,
                code,
                as_of_date,
                windows_etf,
                price_map=price_map if price_map else None,
                price_source=str(config["data_policy"]["price_basis"]),
                threshold_pct=float(thresholds["etf_share_change_threshold_pct"]),
            )
            etf_flow["role"] = role
            etf_flow["display_name"] = name
            etf_flow["symbol"] = symbol
            card = cross_validate_card(
                symbol=symbol,
                display_name=name,
                asset_kind="ETF",
                m2a_dim=m2a_dim,
                holder=None,
                margin=None,
                etf_flow=etf_flow,
                lift=None,
                insider=None,
                idea002_counts=None,
                config=config,
            )
            cards.append(card)
        # Sync ledger summary + table counts
        table_counts: dict[str, int] = {}
        for table in REQUIRED_TABLES:
            table_counts[table] = int(
                conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            )
        meta_rows = conn.execute("SELECT key,value FROM metadata ORDER BY key").fetchall()
        metadata = {str(r["key"]): str(r["value"]) for r in meta_rows}
        ledger_rows = conn.execute(
            "SELECT task_key,source,endpoint,status,attempts,records_fetched,last_error,"
            "started_at,finished_at,note "
            "FROM sync_ledger ORDER BY task_key"
        ).fetchall()
        ledger = [dict(r) for r in ledger_rows]
    finally:
        conn.close()
    payload = {
        "schema_id": "idea008.wyckoff-hard-supply-m2b@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
        "broker_connected": False,
        "empirical_validation": "NOTRUN",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "as_of_date": as_of_date,
        "m2a_as_of": str(
            (m2a_payload.get("user_symbols") or [{}])[0].get("analysis", {}).get("as_of") or ""
        ),
        "config_ref": "configs/v1_hard_supply_rules.json",
        "config": dict(config),
        "sources": {
            "m2a": {
                "path": str(m2a_path),
                "sha256": _sha256(m2a_path),
                "schema_id": m2a_payload.get("schema_id"),
            },
            "hard_supply_db": {"path": str(db_path), "sha256": _sha256(db_path)},
            "idea009": idea009_meta,
            "idea002": idea002,
        },
        "data_sync_summary": {
            "table_counts": table_counts,
            "metadata": metadata,
            "ledger": ledger,
        },
        "cards": cards,
        "stock_cards": [c for c in cards if c["asset_kind"] == "STOCK"],
        "etf_cards": [c for c in cards if c["asset_kind"] == "ETF"],
    }
    payload["key_findings"] = _build_key_findings(payload)
    payload["limitations"] = [
        "所有硬供需与交叉验真规则均为 V1 候选未校准，不构成投资建议或交易指令。",
        "深交所基金份额接口当前仅提供单日快照；本地数据库已诚实标记为单日快照，需每日同步后逐日积累，未编造历史申赎。",
        (
            "上交所 4 只基金中仅 515880.SH 在用户行情缓存中有同日或前日未复权收盘价，"
            "其余 3 只宽基基金的申赎资金估算保持未计算状态；份额变化率仍可计算。"
        ),
        (
            "159792.SZ 在里程碑 2A 中为后复权日线回退（比值一）；"
            "宽基基金不在里程碑 2A 用户 6 只标的中，量价维度标记为未接入。"
        ),
        "股东户数与内部人增减持按公告日严格小于截止日截断；两融按交易日期严格小于截止日（前一日）截断。",
        (
            "里程碑 2A 量价截至 2026-12-22，里程碑 2B 硬供需截至 2026-12-23"
            "（上交所份额最新可得 2026-12-22，深交所快照 2026-12-23）；跨时点对照已显式标注。"
        ),
        (
            "股东户数、两融与基金份额阈值当前为 0，微小变化也会被记为方向线索"
            "（例如东山精密股东户数仅上升 0.01%）；这些阈值均为未校准候选，"
            "后续需引入中性带与独立校准。"
        ),
        "内部人增减持源字段单位尚未独立核实，当前仅作方向与条数参考；公告库减持/回购为公告条数，不等于实际实施金额。",
        "主体身份始终未识别；每条卡片保留至少两条共存竞争假设；无来源的人格化断言为零。",
    ]
    normalized = cast(dict[str, Any], to_jsonable(payload))
    assert_no_unsourced_actor_claims(json.dumps(normalized, ensure_ascii=False))
    return normalized


_LEAN_CN = {"DEMAND": "需求", "SUPPLY": "供给", "NEUTRAL": "中性", "UNKNOWN": "未知"}
_HOLDER_STANCE_CN = {
    "CONVERGENCE": "筹码收敛线索",
    "DIVERGENCE": "筹码发散线索",
    "NEUTRAL": "中性",
    "NO_PIT_DATA": "无按当时可得信息数据",
}
_MARGIN_STANCE_CN = {
    "LEVERAGE_INCREASE": "融资余额增加",
    "LEVERAGE_DECREASE": "融资余额减少",
    "MIXED_OR_NEUTRAL": "中性或混合",
    "NO_PIT_DATA": "无按当时可得信息数据",
}
_HARD_SUPPLY_CN = {
    "HARD_SUPPLY_RISK": "硬供给风险",
    "HARD_SUPPLY_SUPPORT": "硬供给支持",
    "MIXED_OR_NEUTRAL": "中性或混合",
    "NO_HARD_SUPPLY_RISK_NEUTRAL": "未见硬供给风险",
    "NOT_APPLICABLE_ETF": "基金不适用",
}
_ETF_STANCE_CN = {
    "NET_SUBSCRIPTION": "净申购",
    "NET_REDEMPTION": "净赎回",
    "FLAT_OR_NEUTRAL": "持平或中性",
    "SINGLE_SNAPSHOT_ONLY": "仅单日快照",
    "NO_DATA": "无数据",
}
_INSIDER_STANCE_CN = {
    "NO_RECENT_FILINGS": "近窗口无申报记录",
    "INSIDER_NET_REDUCTION": "内部人净减持",
    "INSIDER_NET_INCREASE": "内部人净增持",
    "MIXED_OR_NEUTRAL": "中性或混合",
}
_CONCLUSION_CN = {
    "SAME_DIRECTION": "量价与硬供需同向印证",
    "DIVERGENCE": "量价与硬供需背离需复核",
    "PRICE_ONLY": "仅量价观察（部分硬供需待积累）",
}
_PRICE_BASIS_CN = {
    "IDEA009_RAW_CLOSE_UNADJUSTED": "用户缓存同日未复权收盘价",
    "PRICE_MISSING_NO_PREV_NAV_OR_IDEA009_PRICE": "缺前日净值或未复权价格，金额未计算",
    "NOT_APPLICABLE_SINGLE_SNAPSHOT": "单日快照不适用",
}


def _fmt_pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.2f}%"


def _fmt_num(v: float | None, digits: int = 2) -> str:
    if v is None:
        return "—"
    if abs(v) >= 1e8:
        return f"{v / 1e8:.2f} 亿"
    if abs(v) >= 1e4:
        return f"{v / 1e4:.2f} 万"
    return f"{v:.{digits}f}"


def _build_key_findings(payload: Mapping[str, Any]) -> list[str]:
    findings: list[str] = []
    cards = payload.get("cards") or []
    stocks = [c for c in cards if c["asset_kind"] == "STOCK"]
    etfs = [c for c in cards if c["asset_kind"] == "ETF"]

    for c in stocks:
        dims = c["dimensions"]
        a = dims["A_volume_price"]
        b = dims["B_holder_concentration"]
        d = dims["C_leverage_or_etf_flow"]
        hard = dims["D_hard_supply"]
        b_latest = (b.get("latest") or {}) if isinstance(b, Mapping) else {}
        m_latest = (d.get("latest") or {}) if isinstance(d, Mapping) else {}
        lift = hard.get("lift") or {}
        insider = hard.get("insider") or {}
        idea002 = hard.get("idea002_events") or {}
        ratio = b_latest.get("holder_num_ratio")
        ratio_text = "—" if ratio is None else f"{ratio:.2f}%"
        shares20 = (lift.get("horizons") or {}).get("20", {})
        shares60 = (lift.get("horizons") or {}).get("60", {})
        findings.append(
            f"{c['display_name']}（{c['symbol']}）：量价状态{a.get('state_cn', '未知')}"
            f"（当前波浪{a.get('wave_direction_cn') or '未知'}）；"
            f"股东户数较上期变化 {ratio_text}（{_HOLDER_STANCE_CN.get(b.get('stance'), '未知')}，"
            f"公告日 {b_latest.get('hold_notice_date') or '—'}，"
            f"报告期 {b_latest.get('end_date') or '—'}）；"
            f"两融近5日融资余额变化 {_fmt_pct((d.get('balance_changes') or {}).get('5'))}、"
            f"融资净买入 {_fmt_num((d.get('net_buys') or {}).get('5'))}元"
            f"（{_MARGIN_STANCE_CN.get(d.get('stance'), '未知')}，"
            f"截至 {m_latest.get('trade_date') or '—'}）；"
            f"硬供给：{_HARD_SUPPLY_CN.get(hard.get('stance'), '未知')}"
            f"（未来20日解禁 {shares20.get('count', 0)} 笔，"
            f"未来60日 {shares60.get('count', 0)} 笔，"
            f"近90日内部人申报 {insider.get('row_count', 0)} 条"
            + (
                f"（增持 {insider.get('increase_count', 0)}/"
                f"减持 {insider.get('reduction_count', 0)}，"
                f"源字段净变动 {_fmt_num(insider.get('net_change_symbol'))}，单位待核实）"
                if insider.get("row_count", 0) > 0
                else ""
            )
            + "，"
            f"公告库减持/回购 {idea002.get('reduction_count', 0)}/"
            f"{idea002.get('buyback_count', 0)} 条）；"
            f"交叉验真：{c['conclusion']['label']}。"
        )

    for c in etfs:
        dims = c["dimensions"]
        c_flow = dims["C_leverage_or_etf_flow"]
        a = dims["A_volume_price"]
        if c["symbol"] == "515880.SH":
            latest = c_flow.get("latest") or {}
            flows = c_flow.get("daily_flows") or []
            last3 = flows[-3:]
            last3_sum = None
            if len(last3) == 3 and all(x.get("flow_proxy_cny") is not None for x in last3):
                last3_sum = sum(float(x["flow_proxy_cny"]) for x in last3)
            findings.append(
                f"515880 通信基金：近5日份额变化 "
                f"{_fmt_pct((c_flow.get('changes_pct') or {}).get('5'))}、"
                f"近10日 {_fmt_pct((c_flow.get('changes_pct') or {}).get('10'))}；"
                f"近5日申赎资金估算 {_fmt_num((c_flow.get('flow_proxy_cny') or {}).get('5'))}元、"
                f"近10日 {_fmt_num((c_flow.get('flow_proxy_cny') or {}).get('10'))}元；"
                f"最新交易日 {latest.get('trade_date') or '—'} 单日申赎资金 "
                f"{_fmt_num(c_flow.get('latest_flow_proxy_cny'))}元，"
                f"最近3个交易日合计 {_fmt_num(last3_sum)}元；"
                f"量价状态{a.get('state_cn', '未知')}"
                f"（波浪{a.get('wave_direction_cn') or '未知'}）；"
                f"交叉验真：{c['conclusion']['label']}。"
            )
        elif c_flow.get("status") == "SINGLE_SNAPSHOT_ONLY":
            latest = c_flow.get("latest") or {}
            findings.append(
                f"{c['display_name']}（{c['symbol']}）：深交所份额仅单日快照"
                f"（{latest.get('trade_date') or '—'}，{_fmt_num(latest.get('shares_units'))}份），"
                "历史申赎需每日同步后在本地库积累；未编造历史申赎；交叉验真："
                f"{c['conclusion']['label']}。"
            )
        elif c_flow.get("status") == "DAILY_SERIES":
            findings.append(
                f"{c['display_name']}（{c['symbol']}）：上交所近5日份额变化 "
                f"{_fmt_pct((c_flow.get('changes_pct') or {}).get('5'))}、近10日 "
                f"{_fmt_pct((c_flow.get('changes_pct') or {}).get('10'))}；"
                f"近5日申赎资金估算 {_fmt_num((c_flow.get('flow_proxy_cny') or {}).get('5'))}元"
                f"（{_PRICE_BASIS_CN.get(c_flow.get('price_basis'), '无可用价格口径')}）；"
                f"交叉验真：{c['conclusion']['label']}。"
            )
    if not findings:
        findings.append("暂无可用交叉验真结果。")
    return findings


# ---------------------------------------------------------------------------
# Deadband snapshots (v2 books rules deadband) for M2.5 / discipline-gate reuse
# ---------------------------------------------------------------------------
_DIRECTION_CN: dict[str, str] = {
    "DEMAND": "需求",
    "SUPPLY": "供给",
    "NEUTRAL": "中性",
    "UNKNOWN": "未知",
}


def _deadband_view(db: Mapping[str, Any] | None) -> dict[str, Any]:
    data = dict(db or {})
    loc = data.get("location")
    return {
        "value_pct": data.get("value_pct"),
        "lower": data.get("lower"),
        "upper": data.get("upper"),
        "location": loc,
        "location_cn": (
            DEADBAND_LOCATION_CN.get(str(loc), "数据不足") if loc is not None else "数据不足"
        ),
        "within_deadband": data.get("within_deadband"),
        "label": data.get("label"),
    }


def _fmt_pct_value(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.2f}%"
    except TypeError, ValueError:
        return "—"


def _fmt_ratio_pct(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value) * 100.0:.2f}%"
    except TypeError, ValueError:
        return "—"


def _fmt_bound(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.2f}"
    except TypeError, ValueError:
        return "—"


def _fmt_shares_yi(value: Any) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except TypeError, ValueError:
        return "—"
    if not math.isfinite(number):
        return "—"
    return f"{number / 1e8:.2f} 亿份"


def stock_hard_supply_snapshot(
    conn: sqlite3.Connection,
    symbol: str,
    as_of: str,
    config: Mapping[str, Any],
    *,
    idea002_counts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Combine PIT holder/margin/lift/insider evidence with the v2 deadband.

    ``config`` is the ``v2_wyckoff_books_rules`` mapping that carries the
    ``deadband`` section.  The returned mapping can be passed straight to
    ``analyze_m25(..., hard_supply_context=...)``.
    """
    holder_raw = latest_holder_num(conn, symbol, as_of, 0.0)
    holder = holder_deadband(holder_raw, config)
    margin_raw = margin_summary(conn, symbol, as_of, (5, 20))
    margin = margin_deadband(margin_raw, config)
    lift_raw = lift_summary(conn, symbol, as_of, (20, 60))
    insider_raw = insider_summary(conn, symbol, as_of, 90)
    counts = {
        "buyback_count": int((idea002_counts or {}).get("buyback_count", 0)),
        "reduction_count": int((idea002_counts or {}).get("reduction_count", 0)),
    }
    peak = bool(lift_raw.get("peak_flag"))
    insider_stance = str(insider_raw.get("stance") or "NO_RECENT_FILINGS")
    insider_reduction = insider_stance == "INSIDER_NET_REDUCTION"
    insider_increase = insider_stance == "INSIDER_NET_INCREASE"
    risk = peak or insider_reduction or counts["reduction_count"] > counts["buyback_count"]
    support = (insider_increase or counts["buyback_count"] > counts["reduction_count"]) and not peak
    if risk and not support:
        hard_stance, hard_score = "HARD_SUPPLY_RISK", -1
    elif support and not risk:
        hard_stance, hard_score = "HARD_SUPPLY_SUPPORT", 1
    elif risk and support:
        hard_stance, hard_score = "MIXED_OR_NEUTRAL", 0
    else:
        hard_stance, hard_score = "NO_HARD_SUPPLY_RISK_NEUTRAL", 0
    dim_scores: list[int] = []
    holder_stance = str(holder.get("stance"))
    if holder_stance == "CONVERGENCE":
        dim_scores.append(1)
    elif holder_stance == "DIVERGENCE":
        dim_scores.append(-1)
    margin_stance = str(margin.get("stance"))
    if margin_stance == "LEVERAGE_INCREASE":
        dim_scores.append(1)
    elif margin_stance == "LEVERAGE_DECREASE":
        dim_scores.append(-1)
    if hard_score:
        dim_scores.append(hard_score)
    score = sum(dim_scores)
    if not dim_scores:
        direction = "UNKNOWN"
    elif score > 0:
        direction = "DEMAND"
    elif score < 0:
        direction = "SUPPLY"
    else:
        direction = "NEUTRAL"
    holder_label = str(holder.get("stance_label_cn") or "中性/无显著变化")
    margin_label = str(margin.get("stance_label_cn") or "中性/无显著变化")
    hard_label = _HARD_SUPPLY_CN.get(hard_stance, "中性或混合")
    holder_latest_raw = holder.get("latest")
    h_latest: Mapping[str, Any] = (
        holder_latest_raw if isinstance(holder_latest_raw, Mapping) else {}
    )
    margin_latest_raw = margin.get("latest")
    m_latest: Mapping[str, Any] = (
        margin_latest_raw if isinstance(margin_latest_raw, Mapping) else {}
    )
    holder_db_raw = holder.get("deadband")
    holder_db = _deadband_view(holder_db_raw if isinstance(holder_db_raw, Mapping) else None)
    margin_db_raw = margin.get("deadband")
    margin_db = _deadband_view(margin_db_raw if isinstance(margin_db_raw, Mapping) else None)
    horizons = lift_raw.get("horizons") or {}
    h20 = horizons.get("20") or {}
    h60 = horizons.get("60") or {}
    brief_cn = "；".join(
        [
            "股东户数：" + holder_label,
            "融资余额：" + margin_label,
            "硬供给公告：" + hard_label,
        ]
    )
    summary_cn = (
        f"股东户数较上期变化 {_fmt_pct_value(holder_db.get('value_pct'))}"
        f"（中性带 {_fmt_bound(holder_db.get('lower'))}% "
        f"至 {_fmt_bound(holder_db.get('upper'))}%），"
        f"判定{holder_label}；近5日融资余额变化 {_fmt_pct_value(margin_db.get('value_pct'))}"
        f"（中性带 {_fmt_bound(margin_db.get('lower'))}% "
        f"至 {_fmt_bound(margin_db.get('upper'))}%），"
        f"判定{margin_label}；硬供给公告判定{hard_label}"
        f"（未来20日解禁 {int(h20.get('count', 0))} 笔、"
        f"未来60日解禁 {int(h60.get('count', 0))} 笔；"
        f"近90日内部人申报 {int(insider_raw.get('row_count', 0))} 条；"
        f"公告库近90日回购 {counts['buyback_count']} 条、减持 {counts['reduction_count']} 条）；"
        f"综合方向：{_DIRECTION_CN.get(direction, '未知')}"
        f"（中性带外有效线索 {len(dim_scores)} 项）。"
    )
    return {
        **OUTPUT_META_V1,
        "kind": "STOCK",
        "symbol": symbol,
        "as_of_date": as_of,
        "direction": direction,
        "direction_cn": _DIRECTION_CN.get(direction, "未知"),
        "score": score,
        "summary_cn": summary_cn,
        "deadband_brief_cn": brief_cn,
        "holder": {
            "status": holder.get("status"),
            "stance": holder_stance,
            "stance_label_cn": holder_label,
            "deadband": holder_db,
            "report_label": h_latest.get("report_label"),
            "end_date": h_latest.get("end_date"),
            "hold_notice_date": h_latest.get("hold_notice_date"),
            "holder_num": h_latest.get("holder_num"),
            "holder_num_change": h_latest.get("holder_num_change"),
            "holder_num_ratio": h_latest.get("holder_num_ratio"),
            "excluded_future_rows": holder.get("excluded_future_rows"),
            "visible_row_count": holder.get("visible_row_count"),
        },
        "margin": {
            "status": margin.get("status"),
            "stance": margin_stance,
            "stance_label_cn": margin_label,
            "deadband": margin_db,
            "balance_changes": dict(margin.get("balance_changes") or {}),
            "net_buys": dict(margin.get("net_buys") or {}),
            "latest_trade_date": m_latest.get("trade_date"),
            "net_buy_5": margin.get("net_buy_5"),
            "excluded_t0_or_future_rows": margin.get("excluded_t0_or_future_rows"),
            "visible_row_count": margin.get("visible_row_count"),
        },
        "lift": {
            "status": lift_raw.get("status"),
            "peak_flag": peak,
            "has_future_unlock_20d": bool(lift_raw.get("has_future_unlock_20d")),
            "has_future_unlock_60d": bool(lift_raw.get("has_future_unlock_60d")),
            "horizons": {
                "20": {
                    "end_date": h20.get("end_date"),
                    "count": int(h20.get("count", 0)),
                    "has_unlock": bool(h20.get("has_unlock")),
                    "sum_free_ratio_pct": h20.get("sum_free_ratio_pct"),
                },
                "60": {
                    "end_date": h60.get("end_date"),
                    "count": int(h60.get("count", 0)),
                    "has_unlock": bool(h60.get("has_unlock")),
                    "sum_free_ratio_pct": h60.get("sum_free_ratio_pct"),
                },
            },
        },
        "insider": {
            "status": insider_raw.get("status"),
            "stance": insider_stance,
            "stance_label_cn": _INSIDER_STANCE_CN.get(insider_stance, "中性或混合"),
            "row_count": int(insider_raw.get("row_count", 0)),
            "increase_count": int(insider_raw.get("increase_count", 0)),
            "reduction_count": int(insider_raw.get("reduction_count", 0)),
            "net_change_symbol": insider_raw.get("net_change_symbol"),
            "window_days": insider_raw.get("window_days"),
            "excluded_future_rows": insider_raw.get("excluded_future_rows"),
        },
        "idea002_events": counts,
        "hard_supply_stance": hard_stance,
        "hard_supply_stance_cn": hard_label,
    }


def etf_hard_supply_snapshot(
    conn: sqlite3.Connection,
    exchange: str,
    fund_code: str,
    as_of: str,
    config: Mapping[str, Any],
    *,
    price_map: Mapping[str, float] | None = None,
    price_source: str = "IDEA009_RAW_CLOSE_UNADJUSTED",
) -> dict[str, Any]:
    """ETF share-flow snapshot with the 5-day deadband and 3-day turning check.

    Uses ``windows=(5, 10, 3)`` so the short-term 3-day flow is always computed
    alongside the 5-day deadband.  A SZSE single snapshot is reported honestly
    as ``SINGLE_SNAPSHOT_ONLY`` with direction ``UNKNOWN``.
    """
    raw = etf_share_summary(
        conn,
        exchange,
        fund_code,
        as_of,
        (5, 10, 3),
        price_map=price_map if price_map else None,
        price_source=price_source,
        threshold_pct=0.0,
    )
    db_full = etf_deadband(raw, config)
    stance = str(db_full.get("stance"))
    if stance == "NET_SUBSCRIPTION":
        direction, score = "DEMAND", 1
    elif stance == "NET_REDEMPTION":
        direction, score = "SUPPLY", -1
    elif stance == "FLAT_OR_NEUTRAL":
        direction, score = "NEUTRAL", 0
    else:
        direction, score = "UNKNOWN", 0
    stance_label = str(db_full.get("stance_label_cn") or _ETF_STANCE_CN.get(stance, "暂无可比数据"))
    deadband_raw = db_full.get("deadband")
    deadband = _deadband_view(deadband_raw if isinstance(deadband_raw, Mapping) else None)
    short_term = db_full.get("short_term")
    st: Mapping[str, Any] = short_term if isinstance(short_term, Mapping) else {}
    st_deadband_raw = st.get("deadband")
    st_deadband = _deadband_view(st_deadband_raw if isinstance(st_deadband_raw, Mapping) else None)
    st_view = {
        "window_days": st.get("window_days"),
        "change_pct": st.get("change_pct"),
        "change_ratio": st.get("change_ratio"),
        "flow_proxy_cny": st.get("flow_proxy_cny"),
        "deadband": st_deadband,
        "direction": st.get("direction"),
        "turning": bool(st.get("turning")),
        "label": st.get("label") or "短期流向数据不足",
    }
    latest_raw = raw.get("latest")
    latest: Mapping[str, Any] = latest_raw if isinstance(latest_raw, Mapping) else {}
    nav_latest_raw = raw.get("latest_nav")
    nav_latest: Mapping[str, Any] = nav_latest_raw if isinstance(nav_latest_raw, Mapping) else {}
    changes_pct = dict(raw.get("changes_pct") or {})
    flow_proxy = dict(raw.get("flow_proxy_cny") or {})
    status = str(raw.get("status") or "NO_DATA")
    if status == "DAILY_SERIES":
        brief_cn = (
            f"基金份额：{stance_label}（近5日 {_fmt_ratio_pct(changes_pct.get('5'))}；"
            f"近3日 {st_view.get('label') or '短期流向数据不足'}）"
        )
        summary_cn = (
            f"基金份额近5日变化 {_fmt_ratio_pct(changes_pct.get('5'))}"
            f"（中性带 {_fmt_bound(deadband.get('lower'))}% "
            f"至 {_fmt_bound(deadband.get('upper'))}%），"
            f"判定{stance_label}；近10日变化 {_fmt_ratio_pct(changes_pct.get('10'))}；"
            f"短期（近{st_view.get('window_days')}日）变化 "
            f"{_fmt_pct_value(st_view.get('change_pct'))}，"
            f"{st_view.get('label')}；份额快照日 {latest.get('trade_date') or '—'}，"
            f"历史记录 {raw.get('history_days')} 个交易日。"
        )
    else:
        brief_cn = (
            f"基金份额：{stance_label}"
            f"（{latest.get('trade_date') or '—'} 单日快照，历史待每日同步积累）"
        )
        summary_cn = (
            f"基金份额仅单日快照（快照日 {latest.get('trade_date') or '—'}，"
            f"份额 {_fmt_shares_yi(latest.get('shares_units'))}），"
            "历史申赎需每日同步后逐日累积，未编造历史数据；中性带无法计算，硬供需方向暂记未知。"
        )
    return {
        **OUTPUT_META_V1,
        "kind": "ETF",
        "exchange": exchange,
        "fund_code": fund_code,
        "as_of_date": as_of,
        "status_detail": status,
        "stance": stance,
        "stance_label_cn": stance_label,
        "deadband": deadband,
        "changes_pct": changes_pct,
        "flow_proxy_cny": flow_proxy,
        "short_term": st_view,
        "history_days": raw.get("history_days"),
        "price_basis": raw.get("price_basis"),
        "latest": {
            "trade_date": latest.get("trade_date"),
            "shares_units": latest.get("shares_units"),
            "snapshot_flag": latest.get("snapshot_flag"),
        },
        "latest_nav": (
            {
                "nav_date": nav_latest.get("nav_date"),
                "nav_per_share": nav_latest.get("nav_per_share"),
            }
            if nav_latest
            else None
        ),
        "note": raw.get("note") or raw.get("reason"),
        "direction": direction,
        "direction_cn": _DIRECTION_CN.get(direction, "未知"),
        "score": score,
        "summary_cn": summary_cn,
        "deadband_brief_cn": brief_cn,
    }


# ---------------------------------------------------------------------------
# Polite, resumable network collector (offline-only mode performs zero HTTP)
# ---------------------------------------------------------------------------
USER_AGENT = "Mozilla/5.0 (TradingSystem supply_demand research; polite offline-first)"
SYNC_STOCKS: tuple[str, ...] = tuple(symbol for symbol, _name in STOCK_UNIVERSE)
SZSE_ETFS: tuple[str, ...] = tuple(
    code for exchange, code, _name, _role in ETF_UNIVERSE if exchange == "SZSE"
)


class FetchError(RuntimeError):
    """Raised when a polite fetch still fails after bounded retries."""


class JsonFetcher(Protocol):
    """Minimal injectable JSON fetcher contract used by :func:`run_sync`."""

    calls: int
    last_attempts: int

    def get_json(self, url: str, headers: Mapping[str, str]) -> Any: ...


class PoliteFetcher:
    """Single-threaded polite JSON fetcher with jitter, retry and backoff."""

    def __init__(
        self,
        *,
        min_interval: float = 0.8,
        jitter_max: float = 0.3,
        timeout: float = 25.0,
        max_retries: int = 2,
        backoff_base: float = 1.5,
        opener: Callable[[urllib.request.Request, float], Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        random_fn: Callable[[], float] = random.random,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.min_interval = float(min_interval)
        self.jitter_max = float(jitter_max)
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.backoff_base = float(backoff_base)
        self._opener = opener or self._default_opener
        self._sleep = sleep_fn
        self._random = random_fn
        self._clock = clock_fn
        self._last_call: float | None = None
        self.calls = 0
        self.last_attempts = 0

    def _default_opener(self, request: urllib.request.Request, timeout: float) -> Any:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.read()

    def _wait(self) -> None:
        now = self._clock()
        jitter = self.jitter_max * self._random()
        target = self.min_interval + jitter
        if self._last_call is not None:
            elapsed = now - self._last_call
            if elapsed < target:
                self._sleep(target - elapsed)
        else:
            self._sleep(jitter)
        self._last_call = self._clock()

    def get_json(self, url: str, headers: Mapping[str, str]) -> Any:
        last_exc: Exception | None = None
        attempts = 0
        for attempt in range(self.max_retries + 1):
            attempts = attempt + 1
            self._wait()
            self.calls += 1
            request = urllib.request.Request(url, headers=dict(headers))
            try:
                raw = self._opener(request, self.timeout)
                text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                self.last_attempts = attempts
                return json.loads(text)
            except Exception as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    self._sleep(self.backoff_base * (2**attempt))
        self.last_attempts = attempts
        raise FetchError(f"{type(last_exc).__name__}: {last_exc}") from last_exc


def _trade_dates_from_user_quotes(path: Path, as_of_date: str, lookback: int) -> list[str]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            obj: Any = json.load(handle)
        symbols = obj.get("symbols") or {}
        if not symbols:
            raise ValueError("no symbols")
        first = next(iter(symbols.values()))
        bars = (first.get("hfq") or {}).get("bars") or []
        dates = sorted(
            {str(b["date"])[:10] for b in bars if str(b.get("date", ""))[:10] <= as_of_date}
        )
        if dates:
            return dates[-lookback:]
    except Exception:
        pass
    # Fallback: business days ending at as_of-1 (never fetch a future date).
    end = date.fromisoformat(as_of_date) - timedelta(days=1)
    out: list[str] = []
    cursor = end
    while len(out) < lookback:
        if cursor.weekday() < 5:
            out.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    return sorted(out)


def _sse_headers() -> dict[str, str]:
    return {"Referer": "https://www.sse.com.cn/", "User-Agent": USER_AGENT}


def _szse_headers() -> dict[str, str]:
    return {"Referer": "https://www.szse.cn/", "User-Agent": USER_AGENT}


def _em_headers() -> dict[str, str]:
    return {"Referer": "https://data.eastmoney.com/", "User-Agent": USER_AGENT}


def _em_url(params: Mapping[str, Any]) -> str:
    return "https://datacenter-web.eastmoney.com/api/data/v1/get?" + urllib.parse.urlencode(params)


def build_tasks(
    as_of_date: str,
    user_quotes_path: str | Path,
    config: Mapping[str, Any],
    *,
    stocks: Sequence[str] | None = None,
    szse_etfs: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Build the deterministic polite-sync task list (no network I/O here)."""
    lookback = int(config["windows"]["sse_share_lookback_days"])
    dates = _trade_dates_from_user_quotes(Path(user_quotes_path), as_of_date, lookback)
    tasks: list[dict[str, Any]] = []
    for d in dates:
        url = (
            "https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L"
            f"&STAT_DATE={d}&pageHelp.pageSize=1000&pageHelp.pageNo=1"
        )
        tasks.append(
            {
                "task_key": f"sse_etf_shares:{d}",
                "source": "SSE_COMMON_QUERY",
                "endpoint": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
                "url": url,
                "headers": _sse_headers(),
                "kind": "sse_shares",
                "trade_date": d,
            }
        )
    for code in szse_etfs if szse_etfs is not None else SZSE_ETFS:
        url = (
            "https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1105"
            f"&TABKEY=tab1&txtkey1={code}&txtQueryKeyAndCode={code}&PAGENO=1&PAGESIZE=20"
        )
        tasks.append(
            {
                "task_key": f"szse_etf_shares:{code}",
                "source": "SZSE_SHOW_REPORT_1105",
                "endpoint": "CATALOGID=1105",
                "url": url,
                "headers": _szse_headers(),
                "kind": "szse_share",
                "fund_code": code,
            }
        )
        nav_url = (
            "https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1785_child"
            f"&TABKEY=tab1&txtDm={code}&PAGENO=1&PAGESIZE=20"
        )
        tasks.append(
            {
                "task_key": f"szse_etf_nav:{code}",
                "source": "SZSE_SHOW_REPORT_1785_CHILD",
                "endpoint": "CATALOGID=1785_child",
                "url": nav_url,
                "headers": _szse_headers(),
                "kind": "szse_nav",
                "fund_code": code,
            }
        )
    reports = (
        ("holder_num", "RPT_HOLDERNUM_DET", "END_DATE", 12, "SECURITY_CODE"),
        ("margin", "RPTA_WEB_RZRQ_GGMX", "DATE", 30, "SCODE"),
        ("lift_unlock", "RPT_LIFT_STAGE", "FREE_DATE", 20, "SECURITY_CODE"),
        ("insider", "RPT_SHARE_HOLDER_INCREASE", "NOTICE_DATE", 20, "SECURITY_CODE"),
    )
    for symbol in stocks if stocks is not None else SYNC_STOCKS:
        code6 = symbol.split(".")[0]
        for kind, report_name, sort_col, page_size, filter_field in reports:
            params = {
                "reportName": report_name,
                "columns": "ALL",
                "filter": f'({filter_field}="{code6}")',
                "sortColumns": sort_col,
                "sortTypes": "-1",
                "pageSize": str(page_size),
                "pageNumber": "1",
                "source": "WEB",
                "client": "WEB",
            }
            tasks.append(
                {
                    "task_key": f"em_{kind}:{symbol}",
                    "source": "EASTMONEY_DATACENTER",
                    "endpoint": report_name,
                    "url": _em_url(params),
                    "headers": _em_headers(),
                    "kind": f"em_{kind}",
                    "symbol": symbol,
                    "security_code": code6,
                }
            )
    return tasks


def _upsert_task_rows(
    conn: sqlite3.Connection, task: Mapping[str, Any], payload: Any, fetched_at: str
) -> int:
    kind = task["kind"]
    url = task["url"]
    if kind == "sse_shares":
        rows = parse_sse_shares(payload, task["trade_date"], url, fetched_at)
        return upsert_sse_shares(conn, rows)
    if kind == "szse_share":
        row = parse_szse_share(payload, task["fund_code"], url, fetched_at)
        if row is None:
            return 0
        return upsert_sse_shares(conn, [row])
    if kind == "szse_nav":
        rows = parse_szse_nav(payload, task["fund_code"], url, fetched_at)
        return upsert_etf_nav(conn, rows)
    if kind == "em_holder_num":
        rows = parse_em_holder(payload, task["symbol"], url, fetched_at)
        return upsert_holder_num(conn, rows)
    if kind == "em_margin":
        rows = parse_em_margin(payload, task["symbol"], url, fetched_at)
        return upsert_margin(conn, rows)
    if kind == "em_lift_unlock":
        rows = parse_em_lift(payload, task["symbol"], url, fetched_at)
        return upsert_lift(conn, rows)
    if kind == "em_insider":
        rows = parse_em_insider(payload, task["symbol"], url, fetched_at)
        return upsert_insider(conn, rows)
    raise ValueError(f"unknown task kind {kind!r}")


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: int(conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
        for table in REQUIRED_TABLES
    }


def _ledger_summary(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM sync_ledger GROUP BY status ORDER BY status"
    ).fetchall()
    return {str(r["status"]): int(r["n"]) for r in rows}


def run_sync(
    *,
    db_path: str | Path,
    as_of_date: str,
    config: Mapping[str, Any],
    user_quotes_path: str | Path,
    offline_only: bool = False,
    force: bool = False,
    fetcher: JsonFetcher | None = None,
) -> dict[str, Any]:
    """Run the polite hard-supply sync, or inspect an existing DB offline-only."""
    db = Path(db_path)
    quotes = Path(user_quotes_path)
    if offline_only:
        if not db.is_file():
            raise FileNotFoundError(f"offline-only requires existing DB: {db}")
        conn = connect(db, readonly=True)
        try:
            counts = _table_counts(conn)
            ledger = _ledger_summary(conn)
            meta_rows = conn.execute("SELECT key,value FROM metadata ORDER BY key").fetchall()
            metadata = {str(r["key"]): str(r["value"]) for r in meta_rows}
        finally:
            conn.close()
        return {
            **OUTPUT_META_V1,
            "mode": "OFFLINE_ONLY",
            "db_path": str(db),
            "as_of_date": as_of_date,
            "network_calls": 0,
            "table_counts": counts,
            "ledger_status": ledger,
            "metadata": metadata,
        }

    policy = config["request_policy"]
    active_fetcher: JsonFetcher
    if fetcher is None:
        active_fetcher = PoliteFetcher(
            min_interval=float(policy["min_interval_seconds"]),
            jitter_max=float(policy["jitter_max_seconds"]),
            timeout=float(policy["timeout_seconds"]),
            max_retries=int(policy["max_retries"]),
            backoff_base=float(policy["backoff_base_seconds"]),
        )
    else:
        active_fetcher = fetcher
    max_consecutive_failures = int(policy["max_consecutive_failures"])
    conn = connect(db, readonly=False)
    create_schema(conn)
    tasks = build_tasks(as_of_date, quotes, config)
    summary: dict[str, Any] = {
        **OUTPUT_META_V1,
        "mode": "SYNC",
        "db_path": str(db),
        "as_of_date": as_of_date,
        "tasks_total": len(tasks),
        "success": 0,
        "skipped_cached": 0,
        "failed": 0,
        "circuit_open": 0,
        "fetcher_calls": 0,
    }
    consecutive_failures = 0
    circuit_open = False
    try:
        set_metadata(conn, "schema_id", "idea008.hard-supply-store@0.1")
        set_metadata(conn, "as_of_date", as_of_date)
        set_metadata(conn, "last_sync_started_at", datetime.now().isoformat(timespec="seconds"))
        conn.commit()
        for task in tasks:
            task_key = str(task["task_key"])
            existing = ledger_status(conn, task_key)
            if existing == "SUCCESS" and not force:
                summary["skipped_cached"] += 1
                continue
            if circuit_open:
                record_ledger(
                    conn,
                    task_key=task_key,
                    source=task["source"],
                    endpoint=task["endpoint"],
                    status="CIRCUIT_OPEN",
                    attempts=0,
                    records_fetched=0,
                    last_error="circuit breaker open after consecutive failures",
                    request_url=task["url"],
                    note="no network call made",
                )
                conn.commit()
                summary["circuit_open"] += 1
                continue
            started_at = datetime.now().isoformat(timespec="seconds")
            fetched_at = started_at
            try:
                payload = active_fetcher.get_json(task["url"], task["headers"])
                records = _upsert_task_rows(conn, task, payload, fetched_at)
                record_ledger(
                    conn,
                    task_key=task_key,
                    source=task["source"],
                    endpoint=task["endpoint"],
                    status="SUCCESS",
                    attempts=active_fetcher.last_attempts,
                    records_fetched=records,
                    request_url=task["url"],
                    started_at=started_at,
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                    note=None,
                )
                conn.commit()
                summary["success"] += 1
                consecutive_failures = 0
            except Exception as exc:
                conn.rollback()
                record_ledger(
                    conn,
                    task_key=task_key,
                    source=task["source"],
                    endpoint=task["endpoint"],
                    status="FAILED",
                    attempts=getattr(active_fetcher, "last_attempts", 1),
                    records_fetched=0,
                    last_error=f"{type(exc).__name__}: {exc}",
                    request_url=task["url"],
                    started_at=started_at,
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                    note=None,
                )
                conn.commit()
                summary["failed"] += 1
                consecutive_failures += 1
                if consecutive_failures >= max_consecutive_failures:
                    circuit_open = True
        set_metadata(conn, "last_sync_finished_at", datetime.now().isoformat(timespec="seconds"))
        conn.commit()
        summary["table_counts"] = _table_counts(conn)
        summary["ledger_status"] = _ledger_summary(conn)
        summary["fetcher_calls"] = active_fetcher.calls
    finally:
        conn.close()
    return summary
