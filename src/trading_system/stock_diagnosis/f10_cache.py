"""SQLite on-demand cache for the V2 Eastmoney F10 bundle.

Schema is compatible with IDEA-001 naming: ``raw_rows``, ``standard_facts``,
``company_profile``, ``main_business``, ``supply_events`` and ``fetch_meta``.

TTL policy:
* financial statements / indicators and supply events: 24 hours by default;
* company profile and main business composition: 7 days by default.

``get_or_fetch`` never raises on offline cache misses: it returns an honest
empty bundle with ``cache_status="OFFLINE_CACHE_MISS"``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from trading_system.stock_diagnosis.f10_fetcher import (
    EM2016_MAPPING_VERSION,
    F10_BUNDLE_SCHEMA,
    EastmoneyF10Fetcher,
    normalize_code,
    to_secucode,
)

CACHE_SCHEMA = "stock.diagnosis.f10_cache@1"
DEFAULT_FINANCIAL_TTL_SECONDS = 24 * 3600
DEFAULT_PROFILE_TTL_SECONDS = 7 * 24 * 3600

SUPPLY_EVENT_TYPES: tuple[str, ...] = (
    "unlocks",
    "holder_changes",
    "pledges",
    "forecasts",
)
SUPPLY_PIT_MODES: dict[str, str] = {
    "unlocks": "PIT_LIMITED_NO_ANNOUNCE_DATE",
    "holder_changes": "PIT_STRICT_NOTICE_DATE",
    "pledges": "PIT_LIMITED_NO_ANNOUNCE_DATE",
    "forecasts": "PIT_STRICT_NOTICE_DATE",
}
_ENDPOINT_NAMES: tuple[str, ...] = (
    "company_profile",
    "main_indicators",
    "bank_indicators",
    "balance_sheet",
    "income_statement",
    "cashflow_statement",
    "main_business",
    "unlocks",
    "holder_changes",
    "pledges",
    "forecasts",
)
_FINANCIAL_ENDPOINTS: tuple[str, ...] = (
    "main_indicators",
    "bank_indicators",
    "balance_sheet",
    "income_statement",
    "cashflow_statement",
)


def _default_now() -> datetime:
    return datetime.now(UTC)


def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _dump_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


def _load_json(text: str | None) -> Any:
    if text is None:
        return None
    return json.loads(text)


class StockF10Cache:
    """Local SQLite cache for on-demand F10 bundles."""

    def __init__(
        self,
        db_path: Path,
        *,
        financial_ttl_seconds: int = DEFAULT_FINANCIAL_TTL_SECONDS,
        profile_ttl_seconds: int = DEFAULT_PROFILE_TTL_SECONDS,
        now_fn: Callable[[], datetime] = _default_now,
    ) -> None:
        self.db_path = Path(db_path)
        self.financial_ttl_seconds = int(financial_ttl_seconds)
        self.profile_ttl_seconds = int(profile_ttl_seconds)
        self.now_fn = now_fn
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS raw_rows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                secucode TEXT,
                endpoint TEXT NOT NULL,
                fetched_at TEXT,
                row_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_raw_rows_code_endpoint
                ON raw_rows(code, endpoint);

            CREATE TABLE IF NOT EXISTS standard_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                secucode TEXT,
                report_date TEXT,
                notice_date TEXT,
                standard_account TEXT,
                value_text TEXT,
                status TEXT,
                source_dataset TEXT,
                fetched_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_standard_facts_code
                ON standard_facts(code, report_date);

            CREATE TABLE IF NOT EXISTS company_profile (
                code TEXT PRIMARY KEY,
                secucode TEXT,
                payload_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS main_business (
                code TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS supply_events (
                code TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (code, event_type)
            );

            CREATE TABLE IF NOT EXISTS fetch_meta (
                code TEXT PRIMARY KEY,
                secucode TEXT,
                fetched_at TEXT,
                observed_at TEXT,
                profile_fetched_at TEXT,
                financial_fetched_at TEXT,
                supply_fetched_at TEXT,
                bundle_meta_json TEXT NOT NULL,
                cache_status TEXT
            );
            """
        )
        self._conn.commit()

    # ---- write ---------------------------------------------------------- #
    def save_bundle(self, bundle: Mapping[str, Any]) -> None:
        """Persist one bundle (replaces previous rows for the same code)."""

        raw_code = bundle.get("code") or bundle.get("secucode") or ""
        code = normalize_code(str(raw_code))
        secucode = str(bundle.get("secucode") or to_secucode(code) or "")
        fetched_at = str(bundle.get("fetched_at") or self.now_fn().isoformat(timespec="seconds"))
        observed_at = str(bundle.get("observed_at") or fetched_at[:10])
        component_raw = bundle.get("component_fetched_at")
        component = (
            cast(Mapping[str, Any], component_raw) if isinstance(component_raw, Mapping) else {}
        )
        profile_fetched_at = str(component.get("profile") or fetched_at)
        financial_fetched_at = str(component.get("financial") or fetched_at)
        supply_fetched_at = str(component.get("supply") or fetched_at)

        endpoint_status_raw = bundle.get("endpoint_status")
        endpoint_status: dict[str, Any] = (
            dict(cast(Mapping[str, Any], endpoint_status_raw))
            if isinstance(endpoint_status_raw, Mapping)
            else {}
        )
        warnings_raw = bundle.get("warnings")
        warnings: list[Any] = list(warnings_raw) if isinstance(warnings_raw, list) else []
        meta_payload: dict[str, Any] = {
            "schema": str(bundle.get("schema") or F10_BUNDLE_SCHEMA),
            "code": code,
            "secucode": secucode,
            "emweb_code": bundle.get("emweb_code"),
            "fetched_at": fetched_at,
            "observed_at": observed_at,
            "mapping_version": str(bundle.get("mapping_version") or EM2016_MAPPING_VERSION),
            "is_bank": bool(bundle.get("is_bank")),
            "endpoint_status": endpoint_status,
            "warnings": warnings,
        }

        conn = self._conn
        with conn:
            for table in (
                "raw_rows",
                "standard_facts",
                "company_profile",
                "main_business",
                "supply_events",
                "fetch_meta",
            ):
                conn.execute(f"DELETE FROM {table} WHERE code = ?", (code,))

            # raw rows for financial endpoints
            for endpoint in _FINANCIAL_ENDPOINTS:
                rows_raw = bundle.get(endpoint)
                if not isinstance(rows_raw, list):
                    continue
                for row in rows_raw:
                    conn.execute(
                        "INSERT INTO raw_rows(code, secucode, endpoint, fetched_at, row_json) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (code, secucode, endpoint, fetched_at, _dump_json(row)),
                    )
            # raw rows for company profile & main business items
            profile_raw = bundle.get("company_profile")
            if isinstance(profile_raw, Mapping):
                conn.execute(
                    "INSERT INTO raw_rows(code, secucode, endpoint, fetched_at, row_json) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (code, secucode, "company_profile", fetched_at, _dump_json(profile_raw)),
                )
            main_business_raw = bundle.get("main_business")
            if isinstance(main_business_raw, Mapping):
                items_raw = cast(Mapping[str, Any], main_business_raw).get("items")
                if isinstance(items_raw, list):
                    for item in items_raw:
                        conn.execute(
                            "INSERT INTO raw_rows(code, secucode, endpoint, fetched_at, row_json) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (
                                code,
                                secucode,
                                "main_business",
                                fetched_at,
                                _dump_json(item),
                            ),
                        )
            # supply events raw rows
            supply_raw = bundle.get("supply_events")
            supply_map: Mapping[str, Any] = (
                cast(Mapping[str, Any], supply_raw) if isinstance(supply_raw, Mapping) else {}
            )
            for event_type in SUPPLY_EVENT_TYPES:
                section = supply_map.get(event_type)
                if not isinstance(section, Mapping):
                    continue
                rows_raw = cast(Mapping[str, Any], section).get("rows")
                if not isinstance(rows_raw, list):
                    continue
                for row in rows_raw:
                    conn.execute(
                        "INSERT INTO raw_rows(code, secucode, endpoint, fetched_at, row_json) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (code, secucode, event_type, fetched_at, _dump_json(row)),
                    )

            # standard facts
            facts_raw = bundle.get("standard_facts")
            if isinstance(facts_raw, list):
                for fact in facts_raw:
                    if not isinstance(fact, Mapping):
                        continue
                    fact_map = cast(Mapping[str, Any], fact)
                    conn.execute(
                        "INSERT INTO standard_facts(code, secucode, report_date, notice_date, "
                        "standard_account, value_text, status, source_dataset, fetched_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            code,
                            secucode,
                            fact_map.get("report_date"),
                            fact_map.get("notice_date"),
                            fact_map.get("standard_account"),
                            fact_map.get("value_text"),
                            fact_map.get("status"),
                            fact_map.get("source_dataset"),
                            fetched_at,
                        ),
                    )

            # company profile
            conn.execute(
                "INSERT INTO company_profile(code, secucode, payload_json, fetched_at) "
                "VALUES (?, ?, ?, ?)",
                (code, secucode, _dump_json(profile_raw), profile_fetched_at),
            )
            # main business
            conn.execute(
                "INSERT INTO main_business(code, payload_json, fetched_at) VALUES (?, ?, ?)",
                (
                    code,
                    _dump_json(
                        main_business_raw
                        if isinstance(main_business_raw, Mapping)
                        else {
                            "items": [],
                            "latest_commentary": None,
                            "latest_commentary_text": None,
                        }
                    ),
                    profile_fetched_at,
                ),
            )
            # supply events
            for event_type in SUPPLY_EVENT_TYPES:
                section = supply_map.get(event_type)
                if isinstance(section, Mapping):
                    payload = dict(cast(Mapping[str, Any], section))
                else:
                    payload = {
                        "pit_mode": SUPPLY_PIT_MODES[event_type],
                        "rows": [],
                        "endpoint_status": "EMPTY",
                    }
                payload.setdefault("observed_at", observed_at)
                conn.execute(
                    "INSERT INTO supply_events(code, event_type, payload_json, fetched_at) "
                    "VALUES (?, ?, ?, ?)",
                    (code, event_type, _dump_json(payload), supply_fetched_at),
                )
            # fetch meta
            conn.execute(
                "INSERT INTO fetch_meta(code, secucode, fetched_at, observed_at, "
                "profile_fetched_at, financial_fetched_at, supply_fetched_at, "
                "bundle_meta_json, cache_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    secucode,
                    fetched_at,
                    observed_at,
                    profile_fetched_at,
                    financial_fetched_at,
                    supply_fetched_at,
                    _dump_json(meta_payload),
                    str(bundle.get("cache_status") or "FETCHED"),
                ),
            )

    # ---- read ----------------------------------------------------------- #
    def _is_fresh(self, timestamp: Any, ttl_seconds: int, now: datetime) -> bool:
        parsed = _parse_ts(timestamp)
        if parsed is None:
            return False
        age = now - parsed
        return timedelta(seconds=-1) < age <= timedelta(seconds=ttl_seconds)

    def get_cached_bundle(self, code: str) -> dict[str, Any] | None:
        """Return the cached bundle when every component is within TTL, else None."""

        normalized = normalize_code(code)
        row = self._conn.execute(
            "SELECT * FROM fetch_meta WHERE code = ?", (normalized,)
        ).fetchone()
        if row is None:
            return None
        now = self.now_fn()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        if not self._is_fresh(row["profile_fetched_at"], self.profile_ttl_seconds, now):
            return None
        if not self._is_fresh(row["financial_fetched_at"], self.financial_ttl_seconds, now):
            return None
        if not self._is_fresh(row["supply_fetched_at"], self.financial_ttl_seconds, now):
            return None

        meta = _load_json(row["bundle_meta_json"])
        if not isinstance(meta, Mapping):
            return None
        bundle: dict[str, Any] = dict(cast(Mapping[str, Any], meta))

        profile_row = self._conn.execute(
            "SELECT payload_json FROM company_profile WHERE code = ?", (normalized,)
        ).fetchone()
        profile = _load_json(profile_row["payload_json"]) if profile_row is not None else None
        bundle["company_profile"] = profile if isinstance(profile, Mapping) else None

        main_business_row = self._conn.execute(
            "SELECT payload_json FROM main_business WHERE code = ?", (normalized,)
        ).fetchone()
        main_business = (
            _load_json(main_business_row["payload_json"]) if main_business_row is not None else None
        )
        if isinstance(main_business, Mapping):
            bundle["main_business"] = dict(cast(Mapping[str, Any], main_business))
        else:
            bundle["main_business"] = {
                "items": [],
                "latest_commentary": None,
                "latest_commentary_text": None,
            }

        rows_by_endpoint: dict[str, list[dict[str, Any]]] = {
            endpoint: [] for endpoint in _FINANCIAL_ENDPOINTS
        }
        for raw_row in self._conn.execute(
            "SELECT endpoint, row_json FROM raw_rows WHERE code = ? ORDER BY id",
            (normalized,),
        ).fetchall():
            endpoint = str(raw_row["endpoint"])
            if endpoint in rows_by_endpoint:
                parsed = _load_json(raw_row["row_json"])
                if isinstance(parsed, Mapping):
                    rows_by_endpoint[endpoint].append(dict(cast(Mapping[str, Any], parsed)))
        for endpoint, rows in rows_by_endpoint.items():
            bundle[endpoint] = rows

        facts: list[dict[str, Any]] = []
        for fact_row in self._conn.execute(
            "SELECT report_date, notice_date, standard_account, value_text, status, "
            "source_dataset FROM standard_facts WHERE code = ? ORDER BY id",
            (normalized,),
        ).fetchall():
            facts.append(
                {
                    "secucode": row["secucode"],
                    "report_date": fact_row["report_date"],
                    "notice_date": fact_row["notice_date"],
                    "standard_account": fact_row["standard_account"],
                    "value_text": fact_row["value_text"],
                    "status": fact_row["status"],
                    "source_dataset": fact_row["source_dataset"],
                }
            )
        bundle["standard_facts"] = facts

        supply_events: dict[str, Any] = {}
        for event_row in self._conn.execute(
            "SELECT event_type, payload_json FROM supply_events WHERE code = ?",
            (normalized,),
        ).fetchall():
            event_type = str(event_row["event_type"])
            payload = _load_json(event_row["payload_json"])
            if isinstance(payload, Mapping):
                supply_events[event_type] = dict(cast(Mapping[str, Any], payload))
        for event_type in SUPPLY_EVENT_TYPES:
            if event_type not in supply_events:
                supply_events[event_type] = {
                    "pit_mode": SUPPLY_PIT_MODES[event_type],
                    "rows": [],
                    "endpoint_status": "EMPTY",
                }
        bundle["supply_events"] = supply_events
        bundle["cache_status"] = "REUSED"
        return bundle

    def _offline_miss_bundle(self, code: str) -> dict[str, Any]:
        try:
            code6 = normalize_code(code)
        except ValueError:
            code6 = str(code)
        secucode = to_secucode(code6) or ""
        endpoint_status = {
            endpoint: {"status": "OFFLINE_CACHE_MISS", "rows": 0} for endpoint in _ENDPOINT_NAMES
        }
        supply_events: dict[str, Any] = {
            event_type: {
                "pit_mode": SUPPLY_PIT_MODES[event_type],
                "rows": [],
                "endpoint_status": "OFFLINE_CACHE_MISS",
                "endpoint_meta": {"status": "OFFLINE_CACHE_MISS", "rows": 0},
                "observed_at": None,
            }
            for event_type in SUPPLY_EVENT_TYPES
        }
        return {
            "schema": F10_BUNDLE_SCHEMA,
            "code": code6,
            "secucode": secucode,
            "emweb_code": None,
            "fetched_at": None,
            "observed_at": None,
            "mapping_version": EM2016_MAPPING_VERSION,
            "is_bank": False,
            "endpoint_status": endpoint_status,
            "company_profile": None,
            "main_business": {
                "items": [],
                "latest_commentary": None,
                "latest_commentary_text": None,
            },
            "main_indicators": [],
            "bank_indicators": [],
            "balance_sheet": [],
            "income_statement": [],
            "cashflow_statement": [],
            "standard_facts": [],
            "supply_events": supply_events,
            "warnings": ["OFFLINE_CACHE_MISS: no cached F10 bundle and network disabled"],
            "cache_status": "OFFLINE_CACHE_MISS",
        }

    @staticmethod
    def _has_usable_data(bundle: Mapping[str, Any]) -> bool:
        statuses_raw = bundle.get("endpoint_status")
        if not isinstance(statuses_raw, Mapping):
            return False
        statuses = cast(Mapping[str, Any], statuses_raw)
        for meta in statuses.values():
            if isinstance(meta, Mapping):
                status = str(cast(Mapping[str, Any], meta).get("status") or "")
                if status in {"OK", "EMPTY"}:
                    return True
        return False

    def get_or_fetch(
        self,
        code: str,
        *,
        force_refresh: bool = False,
        allow_network: bool = True,
        fetcher: EastmoneyF10Fetcher | None = None,
    ) -> dict[str, Any]:
        """Return a cached bundle or fetch a fresh one according to TTL rules."""

        if not force_refresh:
            cached = self.get_cached_bundle(code)
            if cached is not None:
                return cached
        if not allow_network:
            return self._offline_miss_bundle(code)
        active_fetcher = fetcher if fetcher is not None else EastmoneyF10Fetcher()
        bundle = active_fetcher.fetch(code)
        bundle["cache_status"] = "FETCHED"
        if self._has_usable_data(bundle):
            self.save_bundle(bundle)
        return bundle


__all__ = [
    "CACHE_SCHEMA",
    "DEFAULT_FINANCIAL_TTL_SECONDS",
    "DEFAULT_PROFILE_TTL_SECONDS",
    "SUPPLY_EVENT_TYPES",
    "SUPPLY_PIT_MODES",
    "StockF10Cache",
]
