"""Append-only T23 scheduler persistence and deterministic receipt helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from trading_system.platform.cas import LocalCAS
from trading_system.t19_shadow.contracts import (
    GATE_ORDER,
    T19ShadowRunSnapshot,
)
from trading_system.t19_shadow.store import T19ShadowStore
from trading_system.t23_shadow_scheduler.contracts import (
    T19PrerequisiteProof,
    T23ScheduleSpec,
    T23ShadowRunRecord,
    T23StateEvent,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS t23_schedules (
    schedule_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    created_at TEXT NOT NULL,
    environment TEXT NOT NULL CHECK (environment IN ('PROD', 'TEST')),
    portfolio_mode TEXT NOT NULL CHECK (portfolio_mode = 'SHADOW'),
    execution_mode TEXT NOT NULL CHECK (execution_mode = 'SHADOW'),
    broker_connected INTEGER NOT NULL CHECK (broker_connected = 0),
    auto_order_execution INTEGER NOT NULL CHECK (auto_order_execution = 0),
    human_approval_required_for_action INTEGER NOT NULL
        CHECK (human_approval_required_for_action = 1),
    payload_json TEXT NOT NULL,
    PRIMARY KEY (schedule_id, version)
);

CREATE TABLE IF NOT EXISTS t23_schedule_state_events (
    event_id TEXT PRIMARY KEY,
    schedule_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('ACTIVE', 'PAUSED')),
    operator TEXT NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS t23_shadow_runs (
    run_id TEXT PRIMARY KEY,
    schedule_id TEXT NOT NULL,
    logical_date TEXT NOT NULL,
    timing TEXT NOT NULL,
    trigger_source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    environment TEXT NOT NULL CHECK (environment IN ('PROD', 'TEST')),
    portfolio_mode TEXT NOT NULL CHECK (portfolio_mode = 'SHADOW'),
    execution_mode TEXT NOT NULL CHECK (execution_mode = 'SHADOW'),
    broker_connected INTEGER NOT NULL CHECK (broker_connected = 0),
    auto_order_execution INTEGER NOT NULL CHECK (auto_order_execution = 0),
    human_approval_required_for_action INTEGER NOT NULL
        CHECK (human_approval_required_for_action = 1),
    calendar_status TEXT NOT NULL CHECK (calendar_status IN ('OPEN', 'CLOSED', 'UNKNOWN')),
    outcome TEXT NOT NULL CHECK (outcome IN ('SUCCEEDED', 'SKIPPED', 'DEGRADED', 'FAILED')),
    dry_run INTEGER NOT NULL CHECK (dry_run = 0),
    receipt_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_t23_schedules_no_update
BEFORE UPDATE ON t23_schedules
BEGIN
    SELECT RAISE(ABORT, 't23_schedules is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t23_schedules_no_delete
BEFORE DELETE ON t23_schedules
BEGIN
    SELECT RAISE(ABORT, 't23_schedules is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t23_state_events_no_update
BEFORE UPDATE ON t23_schedule_state_events
BEGIN
    SELECT RAISE(ABORT, 't23_schedule_state_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t23_state_events_no_delete
BEFORE DELETE ON t23_schedule_state_events
BEGIN
    SELECT RAISE(ABORT, 't23_schedule_state_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t23_shadow_runs_no_update
BEFORE UPDATE ON t23_shadow_runs
BEGIN
    SELECT RAISE(ABORT, 't23_shadow_runs is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t23_shadow_runs_no_delete
BEFORE DELETE ON t23_shadow_runs
BEGIN
    SELECT RAISE(ABORT, 't23_shadow_runs is append-only');
END;
"""


class _T19PrerequisiteSource(Protocol):
    def get_run(self, run_id: str) -> T19ShadowRunSnapshot: ...

    def list_runs(self, *, limit: int = 50) -> list[T19ShadowRunSnapshot]: ...


class T23ScheduleStore(Protocol):
    """Persistence contract shared by SQLite and PostgreSQL 18 implementations."""

    def create_schedule(self, spec: T23ScheduleSpec) -> None: ...

    def get_schedule(self, schedule_id: str) -> T23ScheduleSpec | None: ...

    def get_latest_schedule(self) -> T23ScheduleSpec | None: ...

    def list_schedules(self) -> list[T23ScheduleSpec]: ...

    def append_state_event(self, event: T23StateEvent) -> None: ...

    def list_state_events(self, schedule_id: str) -> list[T23StateEvent]: ...

    def append_run(self, record: T23ShadowRunRecord) -> None: ...

    def list_runs(
        self,
        schedule_id: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[T23ShadowRunRecord]: ...

    def settled_dates(self, schedule_id: str) -> set[date]: ...

    def find_t19_prerequisite(
        self,
        *,
        run_id: str | None = None,
        receipt_sha256: str | None = None,
    ) -> T19PrerequisiteProof | None: ...


def canonical_json(payload: Any) -> str:
    """Serialize JSON deterministically without allowing NaN or hidden whitespace drift."""

    return json.dumps(
        _json_compatible(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _json_compatible(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_compatible(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_compatible(item) for item in value]
    return value


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def compute_run_receipt_sha256(
    record: T23ShadowRunRecord | Mapping[str, Any],
) -> str:
    """Hash the canonical JSON body while excluding the receipt field itself."""

    if isinstance(record, T23ShadowRunRecord):
        body: dict[str, Any] = record.model_dump(mode="json", exclude={"receipt_sha256"})
    else:
        body = dict(record)
        body.pop("receipt_sha256", None)
    return sha256_text(canonical_json(body))


def _timestamp_key(value: datetime) -> str:
    normalized = value if value.utcoffset() is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat(timespec="microseconds")


def _latest_schedules(specs: Sequence[T23ScheduleSpec]) -> list[T23ScheduleSpec]:
    latest: dict[str, T23ScheduleSpec] = {}
    for spec in specs:
        current = latest.get(spec.schedule_id)
        if current is None or spec.version > current.version:
            latest[spec.schedule_id] = spec
    return sorted(
        latest.values(),
        key=lambda item: (
            _timestamp_key(item.created_at),
            item.schedule_id,
            item.version,
        ),
        reverse=True,
    )


def _proof_from_snapshot(snapshot: T19ShadowRunSnapshot) -> T19PrerequisiteProof | None:
    if snapshot.status != "PROD_SHADOW_MANUAL_PASSED":
        return None
    if snapshot.mode.environment != "PROD":
        return None
    if snapshot.mode.portfolio_mode != "SHADOW" or snapshot.mode.execution_mode != "SHADOW":
        return None
    if not snapshot.final_receipt_sha256:
        return None
    decision_by_gate = {decision.gate: decision for decision in snapshot.decisions}
    approved_gates = tuple(
        gate
        for gate in GATE_ORDER
        if gate in decision_by_gate and decision_by_gate[gate].verdict == "APPROVE"
    )
    if approved_gates != GATE_ORDER:
        return None
    verified_at = max(decision.decided_at for decision in snapshot.decisions)
    return T19PrerequisiteProof(
        run_id=snapshot.run_id,
        symbol=snapshot.symbol,
        report_period=snapshot.report_period,
        status="PROD_SHADOW_MANUAL_PASSED",
        final_receipt_sha256=snapshot.final_receipt_sha256,
        approved_gates=approved_gates,
        verified_at=verified_at,
    )


def find_prerequisite_in_t19_source(
    source: _T19PrerequisiteSource,
    *,
    run_id: str | None = None,
    receipt_sha256: str | None = None,
) -> T19PrerequisiteProof | None:
    """Validate an actual T19 passed snapshot and return one immutable proof."""

    if run_id is not None:
        try:
            snapshots: Sequence[T19ShadowRunSnapshot] = [source.get_run(run_id)]
        except KeyError:
            return None
    else:
        snapshots = source.list_runs(limit=10_000)
    for snapshot in snapshots:
        if receipt_sha256 is not None and snapshot.final_receipt_sha256 != receipt_sha256:
            continue
        proof = _proof_from_snapshot(snapshot)
        if proof is not None:
            return proof
    return None


class SqliteT23ScheduleStore:
    """Immutable SQLite implementation with database-enforced append-only triggers."""

    def __init__(
        self,
        db_path: Path,
        t19_store: _T19PrerequisiteSource | None = None,
        *,
        t19_db_path: Path | None = None,
    ) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._t19_store = t19_store
        self._t19_db_path = t19_db_path if t19_db_path is not None else db_path
        with self._connect() as connection:
            connection.executescript(_SCHEMA_SQL)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA recursive_triggers = ON")
            with connection:
                yield connection
        finally:
            connection.close()

    def create_schedule(self, spec: T23ScheduleSpec) -> None:
        encoded = canonical_json(spec.model_dump(mode="json"))
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO t23_schedules (
                    schedule_id, version, created_at, environment,
                    portfolio_mode, execution_mode, broker_connected,
                    auto_order_execution, human_approval_required_for_action,
                    payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    spec.schedule_id,
                    spec.version,
                    _timestamp_key(spec.created_at),
                    spec.mode.environment,
                    spec.mode.portfolio_mode,
                    spec.mode.execution_mode,
                    int(spec.mode.broker_connected),
                    int(spec.mode.auto_order_execution),
                    int(spec.mode.human_approval_required_for_action),
                    encoded,
                ),
            )

    def get_schedule(self, schedule_id: str) -> T23ScheduleSpec | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT payload_json
                FROM t23_schedules
                WHERE schedule_id = ?
                ORDER BY version DESC
                LIMIT 1
                """,
                (schedule_id,),
            ).fetchone()
        return (
            T23ScheduleSpec.model_validate_json(str(row["payload_json"]))
            if row is not None
            else None
        )

    def list_schedules(self) -> list[T23ScheduleSpec]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM t23_schedules ORDER BY schedule_id, version DESC"
            ).fetchall()
        return _latest_schedules(
            [T23ScheduleSpec.model_validate_json(str(row["payload_json"])) for row in rows]
        )

    def get_latest_schedule(self) -> T23ScheduleSpec | None:
        schedules = self.list_schedules()
        return schedules[0] if schedules else None

    def append_state_event(self, event: T23StateEvent) -> None:
        encoded = canonical_json(event.model_dump(mode="json"))
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO t23_schedule_state_events (
                    event_id, schedule_id, state, operator, reason,
                    recorded_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.schedule_id,
                    event.state,
                    event.operator,
                    event.reason,
                    _timestamp_key(event.recorded_at),
                    encoded,
                ),
            )

    def list_state_events(self, schedule_id: str) -> list[T23StateEvent]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT payload_json
                FROM t23_schedule_state_events
                WHERE schedule_id = ?
                ORDER BY recorded_at ASC, rowid ASC
                """,
                (schedule_id,),
            ).fetchall()
        return [T23StateEvent.model_validate_json(str(row["payload_json"])) for row in rows]

    def append_run(self, record: T23ShadowRunRecord) -> None:
        if record.dry_run:
            raise ValueError("T23 dry-run records must never be persisted")
        encoded = canonical_json(record.model_dump(mode="json"))
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO t23_shadow_runs (
                    run_id, schedule_id, logical_date, timing, trigger_source,
                    started_at, finished_at, environment, portfolio_mode,
                    execution_mode, broker_connected, auto_order_execution,
                    human_approval_required_for_action, calendar_status,
                    outcome, dry_run, receipt_sha256, payload_json
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    record.run_id,
                    record.schedule_id,
                    record.logical_date.isoformat(),
                    record.timing,
                    record.trigger_source,
                    _timestamp_key(record.started_at),
                    _timestamp_key(record.finished_at),
                    record.mode.environment,
                    record.mode.portfolio_mode,
                    record.mode.execution_mode,
                    int(record.mode.broker_connected),
                    int(record.mode.auto_order_execution),
                    int(record.mode.human_approval_required_for_action),
                    record.calendar_status,
                    record.outcome,
                    int(record.dry_run),
                    record.receipt_sha256,
                    encoded,
                ),
            )

    def list_runs(
        self,
        schedule_id: str | None = None,
        *,
        limit: int | None = None,
    ) -> list[T23ShadowRunRecord]:
        query = (
            "SELECT payload_json FROM t23_shadow_runs "
            + ("WHERE schedule_id = ? " if schedule_id is not None else "")
            + "ORDER BY started_at DESC, rowid DESC"
        )
        params: tuple[Any, ...] = () if schedule_id is None else (schedule_id,)
        if limit is not None:
            if limit < 0:
                raise ValueError("T23 run limit must be non-negative")
            query += " LIMIT ?"
            params = (*params, limit)
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [T23ShadowRunRecord.model_validate_json(str(row["payload_json"])) for row in rows]

    def settled_dates(self, schedule_id: str) -> set[date]:
        return {
            record.logical_date
            for record in self.list_runs(schedule_id)
            if not record.dry_run and record.outcome in {"SUCCEEDED", "DEGRADED"}
        }

    def _get_t19_source(self) -> _T19PrerequisiteSource | None:
        if self._t19_store is not None:
            return self._t19_store
        if not self._t19_db_path.is_file():
            return None
        connection = sqlite3.connect(self._t19_db_path)
        try:
            exists = connection.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE type = 'table' AND name = 't19_runs'
                """
            ).fetchone()
        finally:
            connection.close()
        if exists is None:
            return None
        self._t19_store = T19ShadowStore(
            self._t19_db_path,
            LocalCAS(self._t19_db_path.parent / "objects"),
        )
        return self._t19_store

    def find_t19_prerequisite(
        self,
        *,
        run_id: str | None = None,
        receipt_sha256: str | None = None,
    ) -> T19PrerequisiteProof | None:
        source = self._get_t19_source()
        if source is None:
            return None
        try:
            return find_prerequisite_in_t19_source(
                source,
                run_id=run_id,
                receipt_sha256=receipt_sha256,
            )
        except sqlite3.Error, ValueError:
            return None
