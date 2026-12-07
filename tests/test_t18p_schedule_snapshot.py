"""Offline same-snapshot Scheduler bundle checks for the 0026 restore."""

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from zoneinfo import ZoneInfo

import pytest
from psycopg.pq import TransactionStatus
from sqlalchemy import Connection

from trading_system.platform import maintenance_recovery_checks
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    SCHEDULE_EVENTS_REVISION,
    SCHEDULE_SNAPSHOT_BUNDLE,
    FrozenScheduleDefinitions,
    FrozenScheduleEvent,
    MonitoringMainHistoryIntegrity,
    ScheduleCompletedDispositions,
    ScheduleEventInventory,
    ScheduleEventSequence,
    ScheduleMainBindings,
    ScheduleSnapshotIntegrity,
    ScheduleSnapshotIntegrityError,
    ScheduleTriggerBindings,
    ScheduleTriggerIntegrityError,
    VerifiedScheduleMainBinding,
    VerifiedScheduleTrigger,
    verify_schedule_snapshot,
)

DAY = date(2026, 11, 20)
REGISTERED_AT = datetime(2026, 11, 1, 8, tzinfo=UTC)
TIMEZONE = ZoneInfo("Asia/Shanghai")


class _FakeConnection:
    def __init__(self) -> None:
        self.closed = False
        self.invalidated = False
        self.read_only = True
        self.isolation = "repeatable read"
        self.transaction_key = "43:3/27"
        self.role = "t18p_reader"
        self.dialect = SimpleNamespace(name="postgresql", driver="psycopg")
        self.driver = SimpleNamespace(
            autocommit=False,
            info=SimpleNamespace(transaction_status=TransactionStatus.INTRANS),
        )
        self.connection = SimpleNamespace(driver_connection=self.driver)
        self.statements: list[str] = []

    def in_transaction(self) -> bool:
        return True

    def scalar(self, statement: object, params: object = None) -> object:
        sql = str(statement)
        self.statements.append(sql)
        if "transaction_read_only" in sql:
            return "on" if self.read_only else "off"
        if "transaction_isolation" in sql:
            return self.isolation
        if "virtualxid" in sql:
            return self.transaction_key
        if "current_user" in sql or "session_user" in sql:
            return self.role
        raise AssertionError(f"unexpected SQL: {sql}")


def _events(*events: FrozenScheduleEvent) -> ScheduleEventInventory:
    return ScheduleEventInventory(
        revision=SCHEDULE_EVENTS_REVISION,
        sequence=ScheduleEventSequence(SCHEDULE_EVENTS_REVISION, 0, False, None, 1),
        definitions=FrozenScheduleDefinitions(SCHEDULE_EVENTS_REVISION, ()),
        events=events,
    )


def _work_event(event_id: int = 2) -> FrozenScheduleEvent:
    return FrozenScheduleEvent(
        event_id=event_id,
        schedule_id="s",
        version=1,
        logical_date=DAY,
        kind="INTENT",
        batch_id=None,
        trigger_id="trigger-1",
        recorded_at=REGISTERED_AT,
        payload_hash="a" * 64,
    )


def _triggers(revision: str = SCHEDULE_EVENTS_REVISION) -> ScheduleTriggerBindings:
    return ScheduleTriggerBindings(revision, ())


def _completed(
    revision: str = SCHEDULE_EVENTS_REVISION,
) -> ScheduleCompletedDispositions:
    return ScheduleCompletedDispositions(
        revision,
        (),
        ScheduleMainBindings(revision, ()),
        MonitoringMainHistoryIntegrity(revision, ()).sha256,
    )


def _call(connection: _FakeConnection, cas: LocalCAS) -> ScheduleSnapshotIntegrity:
    return verify_schedule_snapshot(
        cast("Connection", connection), cas, source_admission_timezone=TIMEZONE
    )


def test_snapshot_reuses_one_live_connection_and_exact_cas(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection = _FakeConnection()
    cas = LocalCAS(tmp_path / "cas")
    calls: dict[str, object] = {}
    events = _events()
    triggers = _triggers()
    completed = _completed()

    def read_events(received: object) -> ScheduleEventInventory:
        calls["events"] = received
        return events

    def read_triggers(received: object, received_cas: object) -> ScheduleTriggerBindings:
        calls["triggers"] = (received, received_cas)
        return triggers

    def read_completed(
        received: object,
        received_cas: object,
        *,
        source_admission_timezone: ZoneInfo,
    ) -> ScheduleCompletedDispositions:
        calls["completed"] = (received, received_cas, source_admission_timezone)
        return completed

    monkeypatch.setattr(maintenance_recovery_checks, "verify_schedule_events", read_events)
    monkeypatch.setattr(maintenance_recovery_checks, "verify_schedule_triggers", read_triggers)
    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_completed_dispositions",
        read_completed,
    )

    bundle = _call(connection, cas)
    again = _call(connection, cas)

    assert calls["events"] is connection
    assert calls["triggers"] == (connection, cas)
    assert calls["completed"] == (connection, cas, TIMEZONE)
    assert bundle.bundle_version == SCHEDULE_SNAPSHOT_BUNDLE
    assert bundle.revision == SCHEDULE_EVENTS_REVISION
    assert bundle.source_admission_timezone == "Asia/Shanghai"
    assert bundle.events_sha256 == again.events_sha256
    assert bundle.triggers_sha256 == again.triggers_sha256
    assert bundle.completed_dispositions_sha256 == again.completed_dispositions_sha256
    assert bundle.sha256 == again.sha256
    assert len(bundle.sha256) == 64
    assert bundle.coverage["p3_orchestration"] == "NOT_RUN"
    assert bundle.coverage["complete_recovery_set"] is False
    assert all(
        statement.lstrip().upper().startswith("SELECT") for statement in connection.statements
    )


def test_snapshot_rejects_replaced_transaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection = _FakeConnection()
    cas = LocalCAS(tmp_path / "cas")
    events = _events()
    triggers = _triggers()
    completed = _completed()

    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_events",
        lambda received: events,
    )
    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_triggers",
        lambda received, received_cas: triggers,
    )

    def read_completed(
        received: object,
        received_cas: object,
        *,
        source_admission_timezone: ZoneInfo,
    ) -> ScheduleCompletedDispositions:
        connection.transaction_key = "44:4/28"
        return completed

    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_completed_dispositions",
        read_completed,
    )

    with pytest.raises(ScheduleSnapshotIntegrityError, match="transaction changed"):
        _call(connection, cas)


def test_snapshot_rejects_upstream_segment_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection = _FakeConnection()
    cas = LocalCAS(tmp_path / "cas")

    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_events",
        lambda received: _events(),
    )

    def read_triggers(received: object, received_cas: object) -> ScheduleTriggerBindings:
        raise ScheduleTriggerIntegrityError("missing T20 Trigger")

    monkeypatch.setattr(maintenance_recovery_checks, "verify_schedule_triggers", read_triggers)

    with pytest.raises(
        ScheduleSnapshotIntegrityError, match="trigger segment failed: missing T20 Trigger"
    ):
        _call(connection, cas)


def test_snapshot_rejects_revision_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection = _FakeConnection()
    cas = LocalCAS(tmp_path / "cas")

    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_events",
        lambda received: _events(),
    )
    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_triggers",
        lambda received, received_cas: _triggers("0025_learning_review"),
    )
    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_completed_dispositions",
        lambda received, received_cas, *, source_admission_timezone: _completed(),
    )

    with pytest.raises(ScheduleSnapshotIntegrityError, match="one revision"):
        _call(connection, cas)


def test_snapshot_rejects_missing_work_entry_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection = _FakeConnection()
    cas = LocalCAS(tmp_path / "cas")

    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_events",
        lambda received: _events(_work_event()),
    )
    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_triggers",
        lambda received, received_cas: _triggers(),
    )
    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_completed_dispositions",
        lambda received, received_cas, *, source_admission_timezone: _completed(),
    )

    with pytest.raises(ScheduleSnapshotIntegrityError, match="do not cover exactly"):
        _call(connection, cas)


def test_snapshot_binds_main_state_and_checks_cross_segment_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection = _FakeConnection()
    cas = LocalCAS(tmp_path / "cas")
    event = _work_event()
    trigger = VerifiedScheduleTrigger(
        event.event_id,
        "INTENT",
        "s",
        1,
        DAY,
        "trigger-1@1",
        "rule@1",
        "calendar@1",
        "obs-1",
        REGISTERED_AT,
        REGISTERED_AT,
        "a" * 64,
    )
    pending = VerifiedScheduleMainBinding(
        event.event_id,
        "INTENT",
        "s",
        1,
        DAY,
        "trigger-1@1",
        "monitoring:trigger-1:MAIN",
        "UNSUBMITTED",
        None,
        None,
    )
    completed = replace(
        _completed(), main_bindings=ScheduleMainBindings(SCHEDULE_EVENTS_REVISION, (pending,))
    )
    events = _events(event)
    triggers = ScheduleTriggerBindings(SCHEDULE_EVENTS_REVISION, (trigger,))
    monkeypatch.setattr(maintenance_recovery_checks, "verify_schedule_events", lambda c: events)
    monkeypatch.setattr(
        maintenance_recovery_checks, "verify_schedule_triggers", lambda c, s: triggers
    )
    monkeypatch.setattr(
        maintenance_recovery_checks,
        "verify_schedule_completed_dispositions",
        lambda c, s, *, source_admission_timezone: completed,
    )

    unsubmitted = _call(connection, cas)
    admitted = replace(pending, state="ADMITTED", run_id="run-1", request_id="request-1")
    completed = replace(
        completed, main_bindings=ScheduleMainBindings(SCHEDULE_EVENTS_REVISION, (admitted,))
    )
    admitted_snapshot = _call(connection, cas)
    assert admitted_snapshot.sha256 != unsubmitted.sha256
    completed = replace(completed, main_history_sha256="b" * 64)
    published_snapshot = _call(connection, cas)
    assert published_snapshot.sha256 != admitted_snapshot.sha256

    triggers = replace(triggers, bindings=(replace(trigger, schedule_id="other"),))
    with pytest.raises(
        ScheduleSnapshotIntegrityError, match="trigger bindings do not cover exactly"
    ):
        _call(connection, cas)
    triggers = replace(triggers, bindings=(trigger,))

    events = _events(
        event, replace(event, event_id=3, kind="DISPOSITION", disposition_status="COMPLETED")
    )
    with pytest.raises(ScheduleSnapshotIntegrityError, match="COMPLETED evidence"):
        _call(connection, cas)

    events = _events(
        event, replace(event, event_id=4, kind="RECEIPT", matched_publication_origin=2)
    )
    with pytest.raises(ScheduleSnapshotIntegrityError, match="receipt evidence"):
        _call(connection, cas)


def test_snapshot_requires_explicit_timezone_and_rejects_caller_evidence(
    tmp_path: Path,
) -> None:
    connection = _FakeConnection()
    cas = LocalCAS(tmp_path / "cas")

    with pytest.raises(ScheduleSnapshotIntegrityError, match="explicit source admission timezone"):
        verify_schedule_snapshot(
            cast("Connection", connection),
            cas,
            source_admission_timezone="Asia/Shanghai",  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError):
        verify_schedule_snapshot(
            cast("Connection", connection),
            cas,
            source_admission_timezone=TIMEZONE,
            events=object(),  # type: ignore[call-arg]
        )


def test_snapshot_rejects_writable_transaction_before_segments(tmp_path: Path) -> None:
    connection = _FakeConnection()
    connection.read_only = False
    cas = LocalCAS(tmp_path / "cas")

    with pytest.raises(ScheduleSnapshotIntegrityError, match="live read-only transaction"):
        _call(connection, cas)

    assert connection.statements == ["SELECT current_setting('transaction_read_only')"]
