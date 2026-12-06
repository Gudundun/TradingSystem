"""Append-only SQLite + LocalCAS market feed store owned by D&E.

Strict design invariants:
1. Runtime data lives strictly under ``settings.storage_path`` (never in repo).
2. Raw provider bytes are content-addressed in ``LocalCAS`` (SHA-256 verified).
3. All historical market tables enforce append-only immutability via SQLite
   BEFORE UPDATE / BEFORE DELETE triggers (mirroring T05's PostgreSQL trigger).
4. Re-inserting identical records is idempotent (deduplicated by content_hash).
5. Revisions append version = max_version + 1 without overwriting prior facts,
   preserving PIT (``as_of_fetched_at``) and historical replay traceability.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from trading_system.de.market_contracts import aware
from trading_system.de.market_feed_contracts import (
    ConflictSeverity,
    FeedAdjustFactor,
    FeedCalendarDay,
    FeedDailyBar,
    FeedIntradayBar,
    FeedQuoteSnapshot,
    FeedTradingCalendar,
    ProviderId,
    ReconciliationConflict,
    SyncRunReport,
    SyncWatermark,
    parse_symbol,
)
from trading_system.platform.cas import LocalCAS

_APPEND_ONLY_TABLES = (
    "market_feed_bars",
    "market_feed_adjust_factors",
    "market_feed_calendar_days",
    "market_feed_quote_snapshots",
    "market_feed_intraday_5m",
    "market_feed_conflicts",
    "market_feed_sync_runs",
)

_QUALITY_RANK: dict[str, int] = {
    "VERIFIED": 5,
    "SINGLE_SOURCE": 4,
    "DEGRADED_AMOUNT_PRECISION": 3,
    "SUSPENDED": 2,
    "NO_DATA": 1,
    "STALE": 1,
    "CONFLICT_ISOLATED": 0,
}

_PROVIDER_RANK: dict[str, int] = {
    "baostock": 5,
    "akshare_sina": 4,
    "tdx_local": 3,
    "tencent_kline": 2,
    "tencent_quote": 2,
    "szse_calendar": 5,
    "quantsonar_candidate": 1,
}


def _canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _content_hash(payload: object) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _utc_iso(value: datetime) -> str:
    return aware(value).astimezone(UTC).isoformat(timespec="microseconds")


def _bar_fact_digest(bar: FeedDailyBar) -> str:
    """Hash business facts + quality status (excluding request-window metadata) for dedup."""
    data = bar.model_dump(mode="json")
    data.pop("fetched_at", None)
    data.pop("raw_cas_key", None)
    data.pop("source_locator", None)
    return _content_hash(data)


def _factor_fact_digest(factor: FeedAdjustFactor) -> str:
    data = factor.model_dump(mode="json")
    data.pop("fetched_at", None)
    data.pop("raw_cas_key", None)
    data.pop("source_locator", None)
    return _content_hash(data)


def _intraday_fact_digest(bar: FeedIntradayBar) -> str:
    data = bar.model_dump(mode="json")
    data.pop("fetched_at", None)
    data.pop("raw_cas_key", None)
    data.pop("source_locator", None)
    return _content_hash(data)


def _conflict_digest(conflict: ReconciliationConflict) -> str:
    data = conflict.model_dump(mode="json")
    data.pop("detected_at", None)
    return _content_hash(data)


class MarketFeedStore:
    """Append-only versioned market feed store backed by SQLite + LocalCAS."""

    def __init__(self, db_path: Path, cas: LocalCAS) -> None:
        if any(p.is_symlink() or p.is_junction() for p in (db_path, *db_path.parents)):
            raise ValueError("Market feed store path cannot traverse links")
        self.db_path = db_path.resolve()
        self.cas = cas
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS market_feed_bars (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    instrument_type TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    price_basis TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    content_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    quality_flag TEXT NOT NULL,
                    fetched_at_utc TEXT NOT NULL,
                    raw_cas_key TEXT,
                    payload_json TEXT NOT NULL,
                    UNIQUE(symbol, trade_date, price_basis, provider, version),
                    UNIQUE(symbol, trade_date, price_basis, provider, content_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_mfb_sym_date
                    ON market_feed_bars(symbol, trade_date, fetched_at_utc);

                CREATE TABLE IF NOT EXISTS market_feed_adjust_factors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    ex_dividend_date TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    content_hash TEXT NOT NULL,
                    fetched_at_utc TEXT NOT NULL,
                    raw_cas_key TEXT,
                    payload_json TEXT NOT NULL,
                    UNIQUE(symbol, ex_dividend_date, provider, version),
                    UNIQUE(symbol, ex_dividend_date, provider, content_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_mfaf_sym_date
                    ON market_feed_adjust_factors(symbol, ex_dividend_date);

                CREATE TABLE IF NOT EXISTS market_feed_calendar_days (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('OPEN', 'CLOSED')),
                    provider TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    content_hash TEXT NOT NULL,
                    fetched_at_utc TEXT NOT NULL,
                    raw_cas_key TEXT,
                    payload_json TEXT NOT NULL,
                    UNIQUE(day, provider, version),
                    UNIQUE(day, provider, content_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_mfcal_day
                    ON market_feed_calendar_days(day);

                CREATE TABLE IF NOT EXISTS market_feed_quote_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    quote_at_utc TEXT NOT NULL,
                    fetched_at_utc TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    raw_cas_key TEXT,
                    payload_json TEXT NOT NULL,
                    UNIQUE(symbol, provider, quote_at_utc, content_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_mfqs_sym_time
                    ON market_feed_quote_snapshots(symbol, fetched_at_utc DESC);

                CREATE TABLE IF NOT EXISTS market_feed_intraday_5m (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    bar_end_at_utc TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    content_hash TEXT NOT NULL,
                    fetched_at_utc TEXT NOT NULL,
                    raw_cas_key TEXT,
                    payload_json TEXT NOT NULL,
                    UNIQUE(symbol, bar_end_at_utc, provider, version),
                    UNIQUE(symbol, bar_end_at_utc, provider, content_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_mf5m_sym_date
                    ON market_feed_intraday_5m(symbol, trade_date, bar_end_at_utc);

                CREATE TABLE IF NOT EXISTS market_feed_conflicts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    field_name TEXT NOT NULL,
                    primary_provider TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    detected_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    UNIQUE(symbol, trade_date, field_name, primary_provider, content_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_mfconf_sym_date
                    ON market_feed_conflicts(symbol, trade_date);

                CREATE TABLE IF NOT EXISTS market_feed_sync_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    started_at_utc TEXT NOT NULL,
                    completed_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mfsr_run_id
                    ON market_feed_sync_runs(run_id, id);

                -- Mutable operational checkpoint table ONLY for resumable batch recovery.
                CREATE TABLE IF NOT EXISTS market_feed_checkpoints (
                    run_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('PENDING', 'SUCCEEDED', 'FAILED')),
                    error_message TEXT,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY(run_id, symbol)
                );
                """
            )
            for table in _APPEND_ONLY_TABLES:
                conn.execute(
                    f"""
                    CREATE TRIGGER IF NOT EXISTS retain_{table}_no_update
                    BEFORE UPDATE ON {table}
                    BEGIN
                        SELECT RAISE(ABORT, '{table} history is append only');
                    END;
                    """
                )
                conn.execute(
                    f"""
                    CREATE TRIGGER IF NOT EXISTS retain_{table}_no_delete
                    BEFORE DELETE ON {table}
                    BEGIN
                        SELECT RAISE(ABORT, '{table} history is append only');
                    END;
                    """
                )

    def stage_raw(self, raw_bytes: bytes) -> str:
        """Persist raw source bytes in LocalCAS and return verified sha256 key."""
        if not raw_bytes:
            raise ValueError("Cannot stage empty raw market payload")
        return self.cas.put_bytes(raw_bytes)

    def put_daily_bars(
        self, bars: Sequence[FeedDailyBar], *, raw_bytes: bytes | None = None
    ) -> tuple[int, int, int]:
        """Append bars idempotently. Returns ``(inserted, deduplicated, revised)``."""
        raw_key = self.stage_raw(raw_bytes) if raw_bytes else None
        inserted = 0
        deduplicated = 0
        revised = 0
        with self._connect() as conn:
            for item in bars:
                bar = (
                    item.model_copy(update={"raw_cas_key": raw_key})
                    if raw_key is not None and item.raw_cas_key is None
                    else item
                )
                c_hash = _bar_fact_digest(bar)
                existing = conn.execute(
                    """
                    SELECT version, content_hash FROM market_feed_bars
                    WHERE symbol=? AND trade_date=? AND price_basis=? AND provider=?
                    ORDER BY version DESC
                    """,
                    (bar.symbol, bar.trade_date.isoformat(), bar.price_basis, bar.provider),
                ).fetchall()
                if any(row["content_hash"] == c_hash for row in existing):
                    deduplicated += 1
                    continue
                next_version = (int(existing[0]["version"]) + 1) if existing else 1
                if existing:
                    revised += 1
                else:
                    inserted += 1
                conn.execute(
                    """
                    INSERT INTO market_feed_bars (
                        symbol, exchange, instrument_type, trade_date, price_basis, provider,
                        version, content_hash, status, quality_flag, fetched_at_utc,
                        raw_cas_key, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bar.symbol,
                        bar.exchange,
                        bar.instrument_type,
                        bar.trade_date.isoformat(),
                        bar.price_basis,
                        bar.provider,
                        next_version,
                        c_hash,
                        bar.status,
                        bar.quality_flag,
                        _utc_iso(bar.fetched_at),
                        bar.raw_cas_key,
                        bar.model_dump_json(),
                    ),
                )
        return inserted, deduplicated, revised

    def put_adjust_factors(
        self, factors: Sequence[FeedAdjustFactor], *, raw_bytes: bytes | None = None
    ) -> tuple[int, int]:
        """Append adjust factors idempotently. Returns ``(inserted_or_revised, deduplicated)``."""
        raw_key = self.stage_raw(raw_bytes) if raw_bytes else None
        inserted = 0
        deduplicated = 0
        with self._connect() as conn:
            for item in factors:
                factor = (
                    item.model_copy(update={"raw_cas_key": raw_key})
                    if raw_key is not None and item.raw_cas_key is None
                    else item
                )
                c_hash = _factor_fact_digest(factor)
                existing = conn.execute(
                    """
                    SELECT version, content_hash FROM market_feed_adjust_factors
                    WHERE symbol=? AND ex_dividend_date=? AND provider=?
                    ORDER BY version DESC
                    """,
                    (factor.symbol, factor.ex_dividend_date.isoformat(), factor.provider),
                ).fetchall()
                if any(row["content_hash"] == c_hash for row in existing):
                    deduplicated += 1
                    continue
                next_version = (int(existing[0]["version"]) + 1) if existing else 1
                inserted += 1
                conn.execute(
                    """
                    INSERT INTO market_feed_adjust_factors (
                        symbol, ex_dividend_date, provider, version, content_hash,
                        fetched_at_utc, raw_cas_key, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        factor.symbol,
                        factor.ex_dividend_date.isoformat(),
                        factor.provider,
                        next_version,
                        c_hash,
                        _utc_iso(factor.fetched_at),
                        factor.raw_cas_key,
                        factor.model_dump_json(),
                    ),
                )
        return inserted, deduplicated

    def put_calendar(
        self, calendar: FeedTradingCalendar, *, raw_bytes: bytes | None = None
    ) -> tuple[int, int]:
        """Append official calendar days idempotently."""
        raw_key = self.stage_raw(raw_bytes) if raw_bytes else None
        inserted = 0
        deduplicated = 0
        with self._connect() as conn:
            for item in calendar.days:
                day_rec = (
                    item.model_copy(update={"raw_cas_key": raw_key})
                    if raw_key is not None and item.raw_cas_key is None
                    else item
                )
                c_hash = _content_hash(
                    {
                        "day": day_rec.day.isoformat(),
                        "status": day_rec.status,
                        "p": day_rec.provider,
                    }
                )
                existing = conn.execute(
                    """
                    SELECT version, content_hash FROM market_feed_calendar_days
                    WHERE day=? AND provider=?
                    ORDER BY version DESC
                    """,
                    (day_rec.day.isoformat(), day_rec.provider),
                ).fetchall()
                if any(row["content_hash"] == c_hash for row in existing):
                    deduplicated += 1
                    continue
                next_version = (int(existing[0]["version"]) + 1) if existing else 1
                inserted += 1
                conn.execute(
                    """
                    INSERT INTO market_feed_calendar_days (
                        day, status, provider, version, content_hash,
                        fetched_at_utc, raw_cas_key, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        day_rec.day.isoformat(),
                        day_rec.status,
                        day_rec.provider,
                        next_version,
                        c_hash,
                        _utc_iso(day_rec.fetched_at),
                        day_rec.raw_cas_key,
                        day_rec.model_dump_json(),
                    ),
                )
        return inserted, deduplicated

    def put_snapshots(
        self, snapshots: Sequence[FeedQuoteSnapshot], *, raw_bytes: bytes | None = None
    ) -> tuple[int, int]:
        raw_key = self.stage_raw(raw_bytes) if raw_bytes else None
        inserted = 0
        deduplicated = 0
        with self._connect() as conn:
            for item in snapshots:
                snap = (
                    item.model_copy(update={"raw_cas_key": raw_key})
                    if raw_key is not None and item.raw_cas_key is None
                    else item
                )
                data = snap.model_dump(mode="json")
                data.pop("fetched_at", None)
                data.pop("raw_cas_key", None)
                data.pop("source_locator", None)
                c_hash = _content_hash(data)
                exists = conn.execute(
                    """
                    SELECT 1 FROM market_feed_quote_snapshots
                    WHERE symbol=? AND provider=? AND quote_at_utc=? AND content_hash=?
                    """,
                    (snap.symbol, snap.provider, _utc_iso(snap.quote_at), c_hash),
                ).fetchone()
                if exists is not None:
                    deduplicated += 1
                    continue
                inserted += 1
                conn.execute(
                    """
                    INSERT INTO market_feed_quote_snapshots (
                        symbol, provider, quote_at_utc, fetched_at_utc,
                        content_hash, raw_cas_key, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snap.symbol,
                        snap.provider,
                        _utc_iso(snap.quote_at),
                        _utc_iso(snap.fetched_at),
                        c_hash,
                        snap.raw_cas_key,
                        snap.model_dump_json(),
                    ),
                )
        return inserted, deduplicated

    def put_5m_bars(
        self, bars: Sequence[FeedIntradayBar], *, raw_bytes: bytes | None = None
    ) -> tuple[int, int]:
        """Append 5-minute bars (reserved extension store)."""
        raw_key = self.stage_raw(raw_bytes) if raw_bytes else None
        inserted = 0
        deduplicated = 0
        with self._connect() as conn:
            for item in bars:
                bar = (
                    item.model_copy(update={"raw_cas_key": raw_key})
                    if raw_key is not None and item.raw_cas_key is None
                    else item
                )
                c_hash = _intraday_fact_digest(bar)
                end_utc = _utc_iso(bar.bar_end_at)
                existing = conn.execute(
                    """
                    SELECT version, content_hash FROM market_feed_intraday_5m
                    WHERE symbol=? AND bar_end_at_utc=? AND provider=?
                    ORDER BY version DESC
                    """,
                    (bar.symbol, end_utc, bar.provider),
                ).fetchall()
                if any(row["content_hash"] == c_hash for row in existing):
                    deduplicated += 1
                    continue
                next_version = (int(existing[0]["version"]) + 1) if existing else 1
                inserted += 1
                conn.execute(
                    """
                    INSERT INTO market_feed_intraday_5m (
                        symbol, trade_date, bar_end_at_utc, provider, version,
                        content_hash, fetched_at_utc, raw_cas_key, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bar.symbol,
                        bar.trade_date.isoformat(),
                        end_utc,
                        bar.provider,
                        next_version,
                        c_hash,
                        _utc_iso(bar.fetched_at),
                        bar.raw_cas_key,
                        bar.model_dump_json(),
                    ),
                )
        return inserted, deduplicated

    def put_conflicts(self, conflicts: Sequence[ReconciliationConflict]) -> int:
        inserted = 0
        with self._connect() as conn:
            for conflict in conflicts:
                c_hash = _conflict_digest(conflict)
                exists = conn.execute(
                    """
                    SELECT 1 FROM market_feed_conflicts
                    WHERE symbol=? AND trade_date=? AND field_name=?
                      AND primary_provider=? AND content_hash=?
                    """,
                    (
                        conflict.symbol,
                        conflict.trade_date.isoformat(),
                        conflict.field_name,
                        conflict.primary_provider,
                        c_hash,
                    ),
                ).fetchone()
                if exists is not None:
                    continue
                inserted += 1
                conn.execute(
                    """
                    INSERT INTO market_feed_conflicts (
                        symbol, trade_date, field_name, primary_provider, severity,
                        content_hash, detected_at_utc, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        conflict.symbol,
                        conflict.trade_date.isoformat(),
                        conflict.field_name,
                        conflict.primary_provider,
                        conflict.severity,
                        c_hash,
                        _utc_iso(conflict.detected_at),
                        conflict.model_dump_json(),
                    ),
                )
        return inserted

    def put_sync_run(self, report: SyncRunReport) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO market_feed_sync_runs (
                    run_id, mode, started_at_utc, completed_at_utc, payload_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    report.run_id,
                    report.mode,
                    _utc_iso(report.started_at),
                    _utc_iso(report.completed_at),
                    report.model_dump_json(),
                ),
            )

    def set_checkpoint(
        self,
        run_id: str,
        symbol: str,
        status: str,
        *,
        error_message: str | None = None,
        updated_at: datetime,
    ) -> None:
        canon = parse_symbol(symbol).canonical
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO market_feed_checkpoints (
                    run_id, symbol, status, error_message, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id, symbol) DO UPDATE SET
                    status=excluded.status,
                    error_message=excluded.error_message,
                    updated_at_utc=excluded.updated_at_utc
                """,
                (run_id, canon, status, error_message, _utc_iso(updated_at)),
            )

    def load_succeeded_checkpoints(self, run_id: str) -> frozenset[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT symbol FROM market_feed_checkpoints WHERE run_id=? AND status='SUCCEEDED'",
                (run_id,),
            ).fetchall()
        return frozenset(str(r["symbol"]) for r in rows)

    def query_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        as_of_fetched_at: datetime | None = None,
        include_isolated: bool = False,
    ) -> tuple[FeedDailyBar, ...]:
        canon = parse_symbol(symbol).canonical
        sql = """
            SELECT provider, version, quality_flag, fetched_at_utc, payload_json
            FROM market_feed_bars
            WHERE symbol=? AND price_basis='UNADJUSTED'
              AND trade_date >= ? AND trade_date <= ?
        """
        params: list[str] = [canon, start_date.isoformat(), end_date.isoformat()]
        if as_of_fetched_at is not None:
            sql += " AND fetched_at_utc <= ?"
            params.append(_utc_iso(as_of_fetched_at))
        sql += " ORDER BY trade_date ASC, version ASC"

        # Collapse to the latest version per (trade_date, provider) BEFORE isolation filtering,
        # so an earlier non-isolated revision is never resurrected after a newer CONFLICT_ISOLATED.
        latest_per_provider: dict[tuple[str, str], tuple[int, str, FeedDailyBar]] = {}
        with self._connect() as conn:
            for row in conn.execute(sql, params):
                bar = FeedDailyBar.model_validate_json(row["payload_json"])
                key = (bar.trade_date.isoformat(), bar.provider)
                latest_per_provider[key] = (int(row["version"]), str(row["fetched_at_utc"]), bar)

        by_date: dict[str, list[tuple[int, str, FeedDailyBar]]] = {}
        for (d_str, _prov), entry in latest_per_provider.items():
            by_date.setdefault(d_str, []).append(entry)

        chosen: list[FeedDailyBar] = []
        for d_str in sorted(by_date):
            candidates = by_date[d_str]
            if not include_isolated:
                has_verified = any(c[2].quality_flag == "VERIFIED" for c in candidates)
                has_isolated = any(c[2].quality_flag == "CONFLICT_ISOLATED" for c in candidates)
                if has_isolated and not has_verified:
                    continue
                candidates = [c for c in candidates if c[2].quality_flag != "CONFLICT_ISOLATED"]
                if not candidates:
                    continue
            candidates.sort(
                key=lambda item: (
                    _QUALITY_RANK.get(item[2].quality_flag, 0),
                    1 if item[2].amount is not None else 0,
                    _PROVIDER_RANK.get(item[2].provider, 0),
                    item[0],
                    item[1],
                ),
                reverse=True,
            )
            chosen.append(candidates[0][2])
        return tuple(chosen)

    def query_bar_history(
        self, symbol: str, trade_date: date, *, provider: ProviderId | None = None
    ) -> tuple[FeedDailyBar, ...]:
        """Return every append-only revision for a single symbol & date (for PIT audit)."""
        canon = parse_symbol(symbol).canonical
        sql = """
            SELECT payload_json FROM market_feed_bars
            WHERE symbol=? AND trade_date=?
        """
        params: list[str] = [canon, trade_date.isoformat()]
        if provider is not None:
            sql += " AND provider=?"
            params.append(provider)
        sql += " ORDER BY id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return tuple(FeedDailyBar.model_validate_json(r["payload_json"]) for r in rows)

    def query_adjust_factors(
        self,
        symbol: str,
        start_date: date | None = None,
        end_date: date | None = None,
        *,
        as_of_fetched_at: datetime | None = None,
    ) -> tuple[FeedAdjustFactor, ...]:
        canon = parse_symbol(symbol).canonical
        sql = (
            "SELECT ex_dividend_date, provider, version, fetched_at_utc, payload_json "
            "FROM market_feed_adjust_factors WHERE symbol=?"
        )
        params: list[str] = [canon]
        if start_date is not None:
            sql += " AND ex_dividend_date >= ?"
            params.append(start_date.isoformat())
        if end_date is not None:
            sql += " AND ex_dividend_date <= ?"
            params.append(end_date.isoformat())
        if as_of_fetched_at is not None:
            sql += " AND fetched_at_utc <= ?"
            params.append(_utc_iso(as_of_fetched_at))
        sql += " ORDER BY ex_dividend_date ASC, version ASC"

        by_day_provider: dict[tuple[str, str], tuple[int, str, FeedAdjustFactor]] = {}
        with self._connect() as conn:
            for row in conn.execute(sql, params):
                factor = FeedAdjustFactor.model_validate_json(row["payload_json"])
                key = (factor.ex_dividend_date.isoformat(), factor.provider)
                by_day_provider[key] = (int(row["version"]), str(row["fetched_at_utc"]), factor)

        by_day: dict[str, list[tuple[int, str, FeedAdjustFactor]]] = {}
        for (d_str, _prov), entry in by_day_provider.items():
            by_day.setdefault(d_str, []).append(entry)

        chosen: list[FeedAdjustFactor] = []
        for d_str in sorted(by_day):
            cands = by_day[d_str]
            cands.sort(
                key=lambda item: (_PROVIDER_RANK.get(item[2].provider, 0), item[0], item[1]),
                reverse=True,
            )
            chosen.append(cands[0][2])
        return tuple(chosen)

    def query_calendar(self, start_date: date, end_date: date) -> FeedTradingCalendar:
        sql = """
            SELECT day, provider, version, fetched_at_utc, payload_json
            FROM market_feed_calendar_days
            WHERE day >= ? AND day <= ?
            ORDER BY day ASC, version ASC
        """
        by_day_provider: dict[tuple[str, str], tuple[int, str, FeedCalendarDay]] = {}
        with self._connect() as conn:
            for row in conn.execute(sql, (start_date.isoformat(), end_date.isoformat())):
                rec = FeedCalendarDay.model_validate_json(row["payload_json"])
                by_day_provider[(rec.day.isoformat(), rec.provider)] = (
                    int(row["version"]),
                    str(row["fetched_at_utc"]),
                    rec,
                )

        by_day: dict[str, list[tuple[int, str, FeedCalendarDay]]] = {}
        for (d_str, _prov), entry in by_day_provider.items():
            by_day.setdefault(d_str, []).append(entry)

        chosen: list[FeedCalendarDay] = []
        for d_str in sorted(by_day):
            cands = by_day[d_str]
            cands.sort(
                key=lambda item: (_PROVIDER_RANK.get(item[2].provider, 0), item[0], item[1]),
                reverse=True,
            )
            chosen.append(cands[0][2])
        if not chosen:
            raise ValueError(f"Calendar coverage missing for {start_date}..{end_date}")
        return FeedTradingCalendar(
            venue="CN_A",
            timezone="Asia/Shanghai",
            start=start_date,
            end=end_date,
            days=tuple(chosen),
        )

    def query_missing_open_days(
        self, symbol: str, start_date: date, end_date: date
    ) -> tuple[date, ...]:
        calendar = self.query_calendar(start_date, end_date)
        open_days = set(calendar.open_days(start_date, end_date))
        bars = self.query_daily_bars(symbol, start_date, end_date, include_isolated=False)
        present = {b.trade_date for b in bars}
        return tuple(sorted(open_days - present))

    def query_latest_snapshot(self, symbol: str) -> FeedQuoteSnapshot | None:
        canon = parse_symbol(symbol).canonical
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json FROM market_feed_quote_snapshots
                WHERE symbol=? ORDER BY fetched_at_utc DESC, id DESC LIMIT 1
                """,
                (canon,),
            ).fetchone()
        if row is None:
            return None
        return FeedQuoteSnapshot.model_validate_json(row["payload_json"])

    def query_5m_bars(
        self, symbol: str, start_date: date, end_date: date
    ) -> tuple[FeedIntradayBar, ...]:
        canon = parse_symbol(symbol).canonical
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT bar_end_at_utc, provider, version, fetched_at_utc, payload_json
                FROM market_feed_intraday_5m
                WHERE symbol=? AND trade_date >= ? AND trade_date <= ?
                ORDER BY bar_end_at_utc ASC, version ASC
                """,
                (canon, start_date.isoformat(), end_date.isoformat()),
            ).fetchall()
        by_ts_provider: dict[tuple[str, str], tuple[int, str, FeedIntradayBar]] = {}
        for row in rows:
            bar = FeedIntradayBar.model_validate_json(row["payload_json"])
            by_ts_provider[(str(row["bar_end_at_utc"]), bar.provider)] = (
                int(row["version"]),
                str(row["fetched_at_utc"]),
                bar,
            )
        by_ts: dict[str, list[tuple[int, str, FeedIntradayBar]]] = {}
        for (ts_str, _prov), entry in by_ts_provider.items():
            by_ts.setdefault(ts_str, []).append(entry)
        chosen: list[FeedIntradayBar] = []
        for ts_str in sorted(by_ts):
            cands = by_ts[ts_str]
            cands.sort(
                key=lambda item: (_PROVIDER_RANK.get(item[2].provider, 0), item[0], item[1]),
                reverse=True,
            )
            chosen.append(cands[0][2])
        return tuple(chosen)

    def query_conflicts(
        self,
        symbol: str | None = None,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        severity: ConflictSeverity | None = None,
        limit: int | None = 100,
    ) -> tuple[ReconciliationConflict, ...]:
        sql = "SELECT payload_json FROM market_feed_conflicts WHERE 1=1"
        params: list[object] = []
        if symbol is not None:
            sql += " AND symbol=?"
            params.append(parse_symbol(symbol).canonical)
        if start_date is not None:
            sql += " AND trade_date >= ?"
            params.append(start_date.isoformat())
        if end_date is not None:
            sql += " AND trade_date <= ?"
            params.append(end_date.isoformat())
        if severity is not None:
            sql += " AND severity=?"
            params.append(severity)
        sql += " ORDER BY id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return tuple(ReconciliationConflict.model_validate_json(r["payload_json"]) for r in rows)

    def get_watermark(
        self, symbol: str, *, start_date: date, expected_latest_date: date
    ) -> SyncWatermark:
        canon = parse_symbol(symbol).canonical
        bars = self.query_daily_bars(canon, start_date, expected_latest_date)
        latest_bar = bars[-1] if bars else None
        try:
            missing = self.query_missing_open_days(canon, start_date, expected_latest_date)
        except ValueError:
            missing = ()
        return SyncWatermark(
            symbol=canon,
            latest_trade_date=latest_bar.trade_date if latest_bar else None,
            expected_latest_trade_date=expected_latest_date,
            missing_open_days=missing,
            last_provider=latest_bar.provider if latest_bar else None,
            last_synced_at=latest_bar.fetched_at if latest_bar else None,
        )
