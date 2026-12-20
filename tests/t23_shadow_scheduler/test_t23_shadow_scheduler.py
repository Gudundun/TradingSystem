from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

import trading_system.cli as cli_module
import trading_system.t23_shadow_cli as t23_cli_module
from trading_system.de.market_feed.calendar_adapter import OfficialCalendarAdapter
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.t19_shadow.contracts import (
    GATE_ORDER,
    GateDecisionRecord,
    GateName,
    GateVerdict,
    RunStatus,
    T19Mode,
    T19ShadowRunSnapshot,
)
from trading_system.t19_shadow.store import T19ShadowStore
from trading_system.t23_shadow_scheduler.calendar import (
    CalendarStatus,
    compute_due_plan,
    fetch_exchange_calendar,
)
from trading_system.t23_shadow_scheduler.contracts import (
    T23Mode,
    T23PrerequisiteError,
    T23SafetyError,
    T23ScheduleSpec,
    T23ShadowRunRecord,
    T23StateEvent,
)
from trading_system.t23_shadow_scheduler.engine import T23ShadowSchedulerEngine
from trading_system.t23_shadow_scheduler.store import (
    SqliteT23ScheduleStore,
    compute_run_receipt_sha256,
)
from trading_system.t23_shadow_scheduler.windows_task_script import (
    export_windows_task_scripts,
    render_windows_task_scripts,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 17, 15, 45, tzinfo=SHANGHAI)
TODAY = NOW.date()


class FakeT19Source:
    def __init__(self, snapshots: Sequence[T19ShadowRunSnapshot]) -> None:
        self.snapshots = list(snapshots)

    def get_run(self, run_id: str) -> T19ShadowRunSnapshot:
        for snapshot in self.snapshots:
            if snapshot.run_id == run_id:
                return snapshot
        raise KeyError(run_id)

    def list_runs(self, *, limit: int = 50) -> list[T19ShadowRunSnapshot]:
        return self.snapshots[:limit]


def make_snapshot(
    *,
    run_id: str = "t19-passed",
    status: RunStatus = "PROD_SHADOW_MANUAL_PASSED",
    environment: Literal["PROD", "TEST", "DEV"] = "PROD",
    approved_gates: tuple[GateName, ...] = GATE_ORDER,
    verdicts: Mapping[GateName, GateVerdict] | None = None,
    final_receipt: str | None = "a" * 64,
) -> T19ShadowRunSnapshot:
    verdict_map = verdicts or {gate: "APPROVE" for gate in approved_gates}
    decisions = tuple(
        GateDecisionRecord(
            event_id=f"decision-{gate}",
            run_id=run_id,
            gate=gate,
            verdict=verdict_map[gate],
            reviewer="reviewer",
            notes="test",
            decided_at=NOW - timedelta(minutes=index),
            artifact_sha256=f"{index:064d}",
        )
        for index, gate in enumerate(verdict_map)
    )
    return T19ShadowRunSnapshot(
        run_id=run_id,
        created_at=NOW - timedelta(hours=1),
        updated_at=NOW,
        mode=T19Mode(environment=environment),
        status=status,
        symbol="002594.SZ",
        initial_cash_cny="200000.00",
        report_period="2026-Q3",
        announcement_no="ANNO-1",
        pdf_filename="report.pdf",
        pdf_sha256="b" * 64,
        gate1=None,
        gate2=None,
        gate3=None,
        gate4=None,
        decisions=decisions,
        final_receipt_sha256=final_receipt,
    )


def make_spec(
    *,
    now: datetime = NOW,
    schedule_id: str = "sched-1",
    policy: Literal["RUN_LATEST", "RUN_ALL", "SKIP", "RECONCILE"] = "RUN_LATEST",
    catch_up_days: int = 7,
) -> T23ScheduleSpec:
    return T23ScheduleSpec(
        schedule_id=schedule_id,
        version=1,
        created_at=now,
        mode=T23Mode(),
        symbols=("002594.SZ",),
        local_due_time="15:30",
        catch_up_days=catch_up_days,
        catch_up_policy=policy,
        prerequisite_t19_run_id="t19-passed",
        prerequisite_t19_receipt_sha256="a" * 64,
    )


def make_record(
    *,
    now: datetime = NOW,
    schedule_id: str = "sched-1",
    dry_run: bool = False,
    outcome: Literal["SUCCEEDED", "SKIPPED", "DEGRADED", "FAILED"] = "SUCCEEDED",
) -> T23ShadowRunRecord:
    base = T23ShadowRunRecord(
        run_id="run-1",
        schedule_id=schedule_id,
        logical_date=now.date(),
        timing="ON_TIME",
        trigger_source="MANUAL_TICK",
        started_at=now,
        finished_at=now,
        mode=T23Mode(),
        calendar_status="OPEN",
        calendar_provider="test",
        health_ok=True,
        health_checks=(),
        observations=(),
        reevaluation_required=False,
        reevaluation_summary="none",
        outcome=outcome,
        dry_run=dry_run,
        receipt_sha256="0" * 64,
    )
    return base.model_copy(update={"receipt_sha256": compute_run_receipt_sha256(base)})


class FixedClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def __call__(self) -> datetime:
        return self.current

    def set(self, value: datetime) -> None:
        self.current = value


@dataclass
class CallCounters:
    calendar: int = 0
    quotes: int = 0
    announcements: int = 0


@dataclass
class Harness:
    engine: T23ShadowSchedulerEngine
    store: SqliteT23ScheduleStore
    clock: FixedClock
    calls: CallCounters


def new_harness(
    tmp_path: Path,
    *,
    now: datetime = NOW,
    snapshots: Sequence[T19ShadowRunSnapshot] | None = None,
    calendar_days: Mapping[date, CalendarStatus] | None = None,
    quote_payload: object | None = None,
    quote_fetcher: Callable[[tuple[str, ...]], object] | None = None,
    announcement_fetcher: Callable[[str], object] | None = None,
    health_checker: Callable[[], object] | None = None,
) -> Harness:
    clock = FixedClock(now)
    calls = CallCounters()
    source_snapshots = [make_snapshot()] if snapshots is None else list(snapshots)
    available_calendar: Mapping[date, CalendarStatus] = (
        {now.astimezone(SHANGHAI).date(): "OPEN"} if calendar_days is None else calendar_days
    )

    def calendar_fetcher(start: date, end: date) -> tuple[Mapping[date, CalendarStatus], str]:
        calls.calendar += 1
        return available_calendar, "TEST_CALENDAR"

    default_quotes: object = (
        {"002594.SZ": {"last_price": 100.0, "pre_close": 99.0, "quote_at": now}}
        if quote_payload is None
        else quote_payload
    )

    def default_quote_fetcher(symbols: tuple[str, ...]) -> object:
        calls.quotes += 1
        return default_quotes

    selected_quote_fetcher = quote_fetcher or default_quote_fetcher

    def default_announcement_fetcher(_symbol: str) -> object:
        calls.announcements += 1
        return []

    selected_announcement_fetcher = announcement_fetcher or default_announcement_fetcher
    store = SqliteT23ScheduleStore(
        tmp_path / "t23.sqlite",
        t19_store=FakeT19Source(source_snapshots),
    )
    engine = T23ShadowSchedulerEngine(
        store,
        calendar_fetcher=calendar_fetcher,
        quote_fetcher=selected_quote_fetcher,
        announcement_fetcher=selected_announcement_fetcher,
        health_checker=health_checker,
        clock=clock,
    )
    return Harness(engine=engine, store=store, clock=clock, calls=calls)


def register_default(
    harness: Harness,
    *,
    policy: Literal["RUN_LATEST", "RUN_ALL", "SKIP", "RECONCILE"] = "RUN_LATEST",
    catch_up_days: int = 7,
) -> T23ScheduleSpec:
    return harness.engine.register_schedule(
        catch_up_policy=policy,
        catch_up_days=catch_up_days,
    )


def test_mode_defaults_are_permanently_shadow_safe() -> None:
    mode = T23Mode()
    assert mode.environment == "PROD"
    assert mode.portfolio_mode == "SHADOW"
    assert mode.execution_mode == "SHADOW"
    assert mode.broker_connected is False
    assert mode.auto_order_execution is False
    assert mode.human_approval_required_for_action is True


@pytest.mark.parametrize(
    ("field_name", "unsafe_value"),
    [
        ("portfolio_mode", "PAPER"),
        ("portfolio_mode", "LIVE"),
        ("execution_mode", "PAPER"),
        ("execution_mode", "LIVE"),
        ("broker_connected", True),
        ("auto_order_execution", True),
        ("human_approval_required_for_action", False),
    ],
)
def test_mode_rejects_unsafe_values(field_name: str, unsafe_value: object) -> None:
    with pytest.raises(T23SafetyError):
        T23Mode(**{field_name: unsafe_value})


@pytest.mark.parametrize(
    "symbol",
    ["002594", "ABC594.SZ", "002594.SHX", "2594.SZ", "002594.sz"],
)
def test_schedule_rejects_invalid_symbols(symbol: str) -> None:
    with pytest.raises(ValidationError):
        T23ScheduleSpec(
            schedule_id="sched",
            version=1,
            created_at=NOW,
            symbols=(symbol,),
            prerequisite_t19_run_id="t19",
            prerequisite_t19_receipt_sha256="a" * 64,
        )


@pytest.mark.parametrize("due_time", ["24:00", "15:60", "9:30", "1530"])
def test_schedule_rejects_invalid_due_time(due_time: str) -> None:
    with pytest.raises(ValidationError):
        T23ScheduleSpec(
            schedule_id="sched",
            version=1,
            created_at=NOW,
            local_due_time=due_time,
            prerequisite_t19_run_id="t19",
            prerequisite_t19_receipt_sha256="a" * 64,
        )


def test_strict_contract_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        T23Mode.model_validate({"environment": "PROD", "unexpected": True})


def test_register_without_t19_prerequisite_is_rejected(tmp_path: Path) -> None:
    harness = new_harness(tmp_path, snapshots=[])
    with pytest.raises(T23PrerequisiteError):
        register_default(harness)
    assert harness.store.list_schedules() == []


def test_tick_without_t19_prerequisite_is_rejected(tmp_path: Path) -> None:
    harness = new_harness(tmp_path, snapshots=[])
    with pytest.raises(T23PrerequisiteError):
        harness.engine.tick()


def test_test_environment_t19_record_does_not_satisfy_prod_gate(tmp_path: Path) -> None:
    harness = new_harness(
        tmp_path,
        snapshots=[make_snapshot(environment="TEST")],
    )
    with pytest.raises(T23PrerequisiteError):
        harness.engine.verify_t19_prerequisite()


def test_rejected_t19_record_does_not_satisfy_gate(tmp_path: Path) -> None:
    rejected = make_snapshot(
        status="REJECTED",
        verdicts={
            "GATE_1_EVIDENCE": "REJECT",
            "GATE_2_RESEARCH": "APPROVE",
            "GATE_3_DECISION_PLAN": "APPROVE",
            "GATE_4_ACTION_LEDGER": "APPROVE",
        },
    )
    harness = new_harness(tmp_path, snapshots=[rejected])
    with pytest.raises(T23PrerequisiteError):
        harness.engine.verify_t19_prerequisite()


def test_incomplete_four_gate_t19_record_does_not_satisfy_gate(tmp_path: Path) -> None:
    incomplete = make_snapshot(approved_gates=GATE_ORDER[:3])
    harness = new_harness(tmp_path, snapshots=[incomplete])
    with pytest.raises(T23PrerequisiteError):
        harness.engine.verify_t19_prerequisite()


def test_empty_t19_receipt_does_not_satisfy_gate(tmp_path: Path) -> None:
    no_receipt = make_snapshot(final_receipt=None)
    harness = new_harness(tmp_path, snapshots=[no_receipt])
    with pytest.raises(T23PrerequisiteError):
        harness.engine.verify_t19_prerequisite()


def test_valid_t19_snapshot_produces_proof(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    proof = harness.engine.verify_t19_prerequisite()
    assert proof.run_id == "t19-passed"
    assert proof.status == "PROD_SHADOW_MANUAL_PASSED"
    assert proof.approved_gates == GATE_ORDER
    assert proof.final_receipt_sha256 == "a" * 64


def test_unknown_calendar_for_today_never_infers_open() -> None:
    now = datetime(2026, 12, 14, 16, 0, tzinfo=SHANGHAI)  # Monday
    plan = compute_due_plan(
        make_spec(now=now),
        now=now,
        calendar_days={},
        settled_dates=set(),
    )
    assert plan.today_calendar_status == "UNKNOWN"
    assert plan.target_dates_to_run == ()
    assert plan.is_due_today is False
    assert "unavailable" in plan.reason.lower()


def test_closed_calendar_day_is_not_due() -> None:
    plan = compute_due_plan(
        make_spec(),
        now=NOW,
        calendar_days={TODAY: "CLOSED"},
        settled_dates=set(),
    )
    assert plan.today_calendar_status == "CLOSED"
    assert plan.is_due_today is False
    assert plan.target_dates_to_run == ()


def test_open_day_before_due_time_is_not_due() -> None:
    before = datetime(2026, 12, 17, 15, 0, tzinfo=SHANGHAI)
    plan = compute_due_plan(
        make_spec(now=before),
        now=before,
        calendar_days={TODAY: "OPEN"},
        settled_dates=set(),
    )
    assert plan.today_calendar_status == "OPEN"
    assert plan.is_due_today is False
    assert plan.target_dates_to_run == ()


def test_open_day_after_due_time_runs_today_on_time() -> None:
    plan = compute_due_plan(
        make_spec(),
        now=NOW,
        calendar_days={TODAY: "OPEN"},
        settled_dates=set(),
    )
    assert plan.is_due_today is True
    assert plan.target_dates_to_run == (TODAY,)


def test_run_latest_prefers_today_over_missed_days() -> None:
    missed = [TODAY - timedelta(days=2), TODAY - timedelta(days=1)]
    mapping: dict[date, CalendarStatus] = {
        missed[0]: "OPEN",
        missed[1]: "OPEN",
        TODAY: "OPEN",
    }
    plan = compute_due_plan(
        make_spec(policy="RUN_LATEST"),
        now=NOW,
        calendar_days=mapping,
        settled_dates=set(),
    )
    assert plan.pending_catchup_dates == tuple(missed)
    assert plan.target_dates_to_run == (TODAY,)


def test_run_latest_uses_latest_missed_day_before_due() -> None:
    before = datetime(2026, 12, 17, 14, 0, tzinfo=SHANGHAI)
    missed = [TODAY - timedelta(days=2), TODAY - timedelta(days=1)]
    mapping: dict[date, CalendarStatus] = {
        missed[0]: "OPEN",
        missed[1]: "OPEN",
        TODAY: "OPEN",
    }
    plan = compute_due_plan(
        make_spec(now=before, policy="RUN_LATEST"),
        now=before,
        calendar_days=mapping,
        settled_dates=set(),
    )
    assert plan.target_dates_to_run == (missed[-1],)


def test_run_all_returns_pending_and_today_in_order() -> None:
    missed = TODAY - timedelta(days=1)
    plan = compute_due_plan(
        make_spec(policy="RUN_ALL"),
        now=NOW,
        calendar_days={missed: "OPEN", TODAY: "OPEN"},
        settled_dates=set(),
    )
    assert plan.target_dates_to_run == (missed, TODAY)


def test_skip_policy_runs_today_only() -> None:
    missed = TODAY - timedelta(days=1)
    plan = compute_due_plan(
        make_spec(policy="SKIP"),
        now=NOW,
        calendar_days={missed: "OPEN", TODAY: "OPEN"},
        settled_dates=set(),
    )
    assert plan.pending_catchup_dates == (missed,)
    assert plan.target_dates_to_run == (TODAY,)


def test_reconcile_blocks_historical_gap() -> None:
    missed = TODAY - timedelta(days=1)
    plan = compute_due_plan(
        make_spec(policy="RECONCILE"),
        now=NOW,
        calendar_days={missed: "OPEN", TODAY: "OPEN"},
        settled_dates=set(),
    )
    assert plan.target_dates_to_run == ()
    assert "reconciliation" in plan.reason.lower()


def test_reconcile_runs_today_without_historical_gap() -> None:
    plan = compute_due_plan(
        make_spec(policy="RECONCILE"),
        now=NOW,
        calendar_days={TODAY: "OPEN"},
        settled_dates=set(),
    )
    assert plan.target_dates_to_run == (TODAY,)


def test_settled_open_day_is_excluded() -> None:
    missed = TODAY - timedelta(days=1)
    plan = compute_due_plan(
        make_spec(policy="RUN_ALL"),
        now=NOW,
        calendar_days={missed: "OPEN", TODAY: "OPEN"},
        settled_dates={missed},
    )
    assert plan.pending_catchup_dates == ()
    assert plan.target_dates_to_run == (TODAY,)


def test_next_open_comes_only_from_calendar_mapping() -> None:
    tomorrow = TODAY + timedelta(days=1)
    plan = compute_due_plan(
        make_spec(),
        now=NOW,
        calendar_days={TODAY: "OPEN", tomorrow: "OPEN"},
        settled_dates=set(),
    )
    assert plan.next_open_date == tomorrow
    assert plan.next_due_at == datetime(2026, 12, 18, 15, 30, tzinfo=SHANGHAI)


class FakeCalendarAdapter:
    provider = "fake_exchange"

    def fetch_calendar(self, start_date: date, end_date: date) -> tuple[Any, bytes]:
        days = []
        current = start_date
        while current <= end_date:
            days.append(
                SimpleNamespace(
                    day=current,
                    status="OPEN" if current != start_date else "CLOSED",
                )
            )
            current += timedelta(days=1)
        return SimpleNamespace(days=tuple(days)), b"raw"


def test_fetch_exchange_calendar_maps_success() -> None:
    days, provider = fetch_exchange_calendar(
        TODAY,
        TODAY + timedelta(days=1),
        adapter=cast(OfficialCalendarAdapter, FakeCalendarAdapter()),
    )
    assert provider == "fake_exchange"
    assert days[TODAY] == "CLOSED"
    assert days[TODAY + timedelta(days=1)] == "OPEN"


class FailingCalendarAdapter:
    provider = "fake_exchange"

    def fetch_calendar(self, start_date: date, end_date: date) -> tuple[Any, bytes]:
        raise ValueError("unavailable")


def test_fetch_exchange_calendar_degrades_to_unavailable() -> None:
    days, provider = fetch_exchange_calendar(
        TODAY,
        TODAY,
        adapter=cast(OfficialCalendarAdapter, FailingCalendarAdapter()),
    )
    assert days == {}
    assert provider == "UNAVAILABLE"


def test_sqlite_store_round_trips_schedule_events_and_runs(tmp_path: Path) -> None:
    store = SqliteT23ScheduleStore(
        tmp_path / "t23.sqlite",
        t19_store=FakeT19Source([make_snapshot()]),
    )
    spec = make_spec()
    event = T23StateEvent(
        event_id="event-1",
        schedule_id=spec.schedule_id,
        state="ACTIVE",
        operator="tester",
        reason="registered",
        recorded_at=NOW,
    )
    record = make_record()
    store.create_schedule(spec)
    store.append_state_event(event)
    store.append_run(record)
    assert store.get_schedule(spec.schedule_id) == spec
    assert store.get_latest_schedule() == spec
    assert store.list_state_events(spec.schedule_id) == [event]
    assert store.list_runs(spec.schedule_id) == [record]
    assert store.settled_dates(spec.schedule_id) == {TODAY}


def test_sqlite_store_refuses_dry_run_persistence(tmp_path: Path) -> None:
    store = SqliteT23ScheduleStore(
        tmp_path / "t23.sqlite",
        t19_store=FakeT19Source([make_snapshot()]),
    )
    with pytest.raises(ValueError):
        store.append_run(make_record(dry_run=True))


def test_sqlite_store_rejects_duplicate_immutable_schedule(tmp_path: Path) -> None:
    store = SqliteT23ScheduleStore(
        tmp_path / "t23.sqlite",
        t19_store=FakeT19Source([make_snapshot()]),
    )
    store.create_schedule(make_spec())
    with pytest.raises(sqlite3.IntegrityError):
        store.create_schedule(make_spec())


@pytest.mark.parametrize(
    ("table_name", "operation"),
    [
        ("t23_schedules", "UPDATE"),
        ("t23_schedules", "DELETE"),
        ("t23_schedule_state_events", "UPDATE"),
        ("t23_schedule_state_events", "DELETE"),
        ("t23_shadow_runs", "UPDATE"),
        ("t23_shadow_runs", "DELETE"),
    ],
)
def test_sqlite_append_only_triggers_reject_mutation(
    tmp_path: Path,
    table_name: str,
    operation: str,
) -> None:
    harness = new_harness(tmp_path)
    register_default(harness)
    harness.engine.tick()
    connection = sqlite3.connect(harness.store.db_path)
    try:
        if operation == "UPDATE":
            statement = f"UPDATE {table_name} SET payload_json = '{{}}'"
        else:
            statement = f"DELETE FROM {table_name}"
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(statement)
    finally:
        connection.close()


def test_receipt_hash_is_deterministic_and_excludes_receipt_field() -> None:
    record = make_record()
    assert compute_run_receipt_sha256(record) == record.receipt_sha256
    assert compute_run_receipt_sha256(record) == compute_run_receipt_sha256(record)
    changed = record.model_copy(update={"notes": "different"})
    assert compute_run_receipt_sha256(changed) != record.receipt_sha256


def test_register_schedule_persists_immutable_spec_and_active_event(
    tmp_path: Path,
) -> None:
    harness = new_harness(tmp_path)
    spec = harness.engine.register_schedule(notes="prospective shadow")
    events = harness.store.list_state_events(spec.schedule_id)
    assert spec.version == 1
    assert spec.mode == T23Mode()
    assert spec.prerequisite_t19_run_id == "t19-passed"
    assert spec.prerequisite_t19_receipt_sha256 == "a" * 64
    assert harness.store.get_schedule(spec.schedule_id) == spec
    assert [event.state for event in events] == ["ACTIVE"]
    assert "prospective shadow" in events[0].reason


def test_paused_schedule_appends_skipped_record_without_inspection(
    tmp_path: Path,
) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    harness.engine.set_schedule_state(
        spec.schedule_id,
        "PAUSED",
        operator="tester",
        reason="maintenance",
    )
    calendar_calls = harness.calls.calendar
    quote_calls = harness.calls.quotes
    records = harness.engine.tick(trigger_source="TASK_SCHEDULER")
    assert len(records) == 1
    assert records[0].timing == "SKIPPED_PAUSED"
    assert records[0].outcome == "SKIPPED"
    assert records[0].calendar_status == "UNKNOWN"
    assert records[0].observations == ()
    assert harness.calls.calendar == calendar_calls
    assert harness.calls.quotes == quote_calls
    assert harness.store.list_runs(spec.schedule_id) == records


def test_paused_dry_run_is_not_persisted(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    harness.engine.set_schedule_state(
        spec.schedule_id,
        "PAUSED",
        operator="tester",
        reason="maintenance",
    )
    records = harness.engine.tick(dry_run=True)
    assert len(records) == 1
    assert records[0].dry_run is True
    assert records[0].timing == "SKIPPED_PAUSED"
    assert harness.store.list_runs(spec.schedule_id) == []


def test_resume_returns_schedule_to_active_execution(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    harness.engine.set_schedule_state(
        spec.schedule_id,
        "PAUSED",
        operator="tester",
        reason="maintenance",
    )
    resumed = harness.engine.set_schedule_state(
        spec.schedule_id,
        "ACTIVE",
        operator="tester",
        reason="resume",
    )
    records = harness.engine.tick()
    assert resumed.state == "ACTIVE"
    assert [event.state for event in harness.store.list_state_events(spec.schedule_id)] == [
        "ACTIVE",
        "PAUSED",
        "ACTIVE",
    ]
    assert records[0].timing == "ON_TIME"
    assert records[0].outcome == "SUCCEEDED"


def test_force_manual_ignores_due_time_and_runs_on_closed_day(tmp_path: Path) -> None:
    harness = new_harness(
        tmp_path,
        calendar_days={TODAY: "CLOSED"},
        now=datetime(2026, 12, 17, 9, 0, tzinfo=SHANGHAI),
    )
    register_default(harness)
    records = harness.engine.tick(force_manual=True)
    assert len(records) == 1
    assert records[0].timing == "MANUAL"
    assert records[0].calendar_status == "CLOSED"
    assert records[0].outcome == "SUCCEEDED"
    assert records[0].trigger_source == "MANUAL_TICK"


def test_force_manual_runs_even_when_schedule_is_paused(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    harness.engine.set_schedule_state(
        spec.schedule_id,
        "PAUSED",
        operator="tester",
        reason="maintenance",
    )
    records = harness.engine.tick(force_manual=True)
    assert records[0].timing == "MANUAL"
    assert records[0].outcome == "SUCCEEDED"


def test_normal_tick_records_on_time_run(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    records = harness.engine.tick(trigger_source="TASK_SCHEDULER")
    assert len(records) == 1
    record = records[0]
    assert record.schedule_id == spec.schedule_id
    assert record.logical_date == TODAY
    assert record.timing == "ON_TIME"
    assert record.calendar_status == "OPEN"
    assert record.trigger_source == "TASK_SCHEDULER"
    assert record.mode.broker_connected is False
    assert record.health_ok is True


def test_run_all_tick_processes_catchup_and_today_then_settles(tmp_path: Path) -> None:
    yesterday = TODAY - timedelta(days=1)
    harness = new_harness(
        tmp_path,
        calendar_days={yesterday: "OPEN", TODAY: "OPEN"},
    )
    spec = register_default(harness, policy="RUN_ALL")
    records = harness.engine.tick()
    assert [record.logical_date for record in records] == [yesterday, TODAY]
    assert [record.timing for record in records] == ["CATCH_UP", "ON_TIME"]
    assert harness.store.settled_dates(spec.schedule_id) == {yesterday, TODAY}
    assert harness.engine.tick() == []


def test_dry_run_tick_returns_record_without_persisting(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    register_default(harness)
    records = harness.engine.tick(dry_run=True)
    assert len(records) == 1
    assert records[0].dry_run is True
    assert records[0].timing == "ON_TIME"
    assert harness.store.list_runs() == []


@pytest.mark.parametrize(
    ("last_price", "pre_close", "expected_trigger"),
    [
        (105.0, 100.0, True),
        (94.9, 100.0, True),
        (104.99, 100.0, False),
    ],
)
def test_price_move_reevaluation_threshold(
    tmp_path: Path,
    last_price: float,
    pre_close: float,
    expected_trigger: bool,
) -> None:
    harness = new_harness(
        tmp_path,
        quote_payload={
            "002594.SZ": {
                "last_price": last_price,
                "pre_close": pre_close,
                "quote_at": NOW,
            }
        },
    )
    register_default(harness)
    record = harness.engine.tick()[0]
    observation = record.observations[0]
    assert record.reevaluation_required is expected_trigger
    assert observation.reevaluation_suggested is expected_trigger
    if expected_trigger:
        assert any("absolute_change_pct" in reason for reason in observation.reevaluation_reasons)


def test_recent_announcement_triggers_reevaluation(tmp_path: Path) -> None:
    def announcements(_symbol: str) -> object:
        return [{"title": "重大事项公告", "date": TODAY.isoformat()}]

    harness = new_harness(tmp_path, announcement_fetcher=announcements)
    register_default(harness)
    record = harness.engine.tick()[0]
    observation = record.observations[0]
    assert observation.announcements_checked is True
    assert observation.recent_announcements_count == 1
    assert observation.latest_announcement_title == "重大事项公告"
    assert observation.reevaluation_suggested is True
    assert "announcement_within_3_days" in observation.reevaluation_reasons


def test_old_first_seen_announcement_does_not_trigger_reevaluation(
    tmp_path: Path,
) -> None:
    old_date = (TODAY - timedelta(days=10)).isoformat()

    def announcements(_symbol: str) -> object:
        return [{"title": "旧公告", "date": old_date}]

    harness = new_harness(tmp_path, announcement_fetcher=announcements)
    register_default(harness)
    record = harness.engine.tick()[0]
    assertion = record.observations[0]
    assert assertion.recent_announcements_count == 0
    assert assertion.latest_announcement_title == "旧公告"
    assert assertion.reevaluation_suggested is False


def test_changed_announcement_title_triggers_even_if_old(tmp_path: Path) -> None:
    old_date = (TODAY - timedelta(days=10)).isoformat()
    title = ["公告 A"]

    def announcements(_symbol: str) -> object:
        return [{"title": title[0], "date": old_date}]

    harness = new_harness(tmp_path, announcement_fetcher=announcements)
    register_default(harness)
    first = harness.engine.tick(force_manual=True)[0]
    assert first.reevaluation_required is False
    title[0] = "公告 B"
    second = harness.engine.tick(force_manual=True)[0]
    observation = second.observations[0]
    assert observation.reevaluation_suggested is True
    assert "new_announcement_title_since_previous_run" in observation.reevaluation_reasons


def test_announcement_fetch_failure_is_reported_as_unchecked(tmp_path: Path) -> None:
    def announcements(_symbol: str) -> object:
        raise RuntimeError("provider down")

    harness = new_harness(tmp_path, announcement_fetcher=announcements)
    register_default(harness)
    record = harness.engine.tick()[0]
    observation = record.observations[0]
    assert observation.announcements_checked is False
    assert observation.recent_announcements_count == 0
    assert observation.reevaluation_suggested is False
    assert record.outcome == "SUCCEEDED"


def test_partial_quote_availability_degrades_outcome(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    harness.engine.register_schedule(symbols=("002594.SZ", "600000.SH"))
    record = harness.engine.tick()[0]
    assert [observation.quote_status for observation in record.observations] == [
        "OK",
        "UNAVAILABLE",
    ]
    assert record.outcome == "DEGRADED"
    assert record.health_ok is True


def test_all_quotes_unavailable_fails_run(tmp_path: Path) -> None:
    harness = new_harness(tmp_path, quote_payload={})
    register_default(harness)
    record = harness.engine.tick()[0]
    assert record.observations[0].quote_status == "UNAVAILABLE"
    assert record.outcome == "FAILED"


def test_unknown_calendar_manual_run_finishes_degraded(tmp_path: Path) -> None:
    harness = new_harness(tmp_path, calendar_days={})
    register_default(harness)
    record = harness.engine.tick(force_manual=True)[0]
    assert record.calendar_status == "UNKNOWN"
    assert record.outcome == "DEGRADED"


def test_external_health_failure_fails_before_observation(tmp_path: Path) -> None:
    harness = new_harness(tmp_path, health_checker=lambda: False)
    register_default(harness)
    record = harness.engine.tick()[0]
    assert record.health_ok is False
    assert record.outcome == "FAILED"
    assert record.observations == ()
    assert harness.calls.quotes == 0
    assert record.health_checks[-1].name == "external_health_checker"


def test_external_health_warning_degrades_successful_observation(
    tmp_path: Path,
) -> None:
    harness = new_harness(
        tmp_path,
        health_checker=lambda: {"optional_feed": {"status": "WARN", "detail": "slow"}},
    )
    register_default(harness)
    record = harness.engine.tick()[0]
    assert record.health_ok is True
    assert record.outcome == "DEGRADED"
    assert any(check.status == "WARN" for check in record.health_checks)


def test_maturity_transitions_from_blocked_to_ready_to_automated(
    tmp_path: Path,
) -> None:
    blocked = new_harness(tmp_path / "blocked", snapshots=[])
    assert blocked.engine.status().maturity == "BLOCKED_T19_PREREQUISITE"

    harness = new_harness(tmp_path / "ready")
    ready = harness.engine.status()
    assert ready.maturity == "PROD_SHADOW_MANUAL_READY_FOR_T23"
    assert ready.prerequisite_verified is True
    assert ready.due_plan is None

    spec = register_default(harness)
    assert harness.engine.status(spec.schedule_id).maturity == "PROD_SHADOW_MANUAL_READY_FOR_T23"
    harness.engine.tick()
    automated = harness.engine.status(spec.schedule_id)
    assert automated.maturity == "PROD_SHADOW_AUTOMATED"
    assert automated.total_runs == 1
    assert automated.succeeded_runs == 1
    assert automated.latest_health_ok is True
    assert automated.due_plan is not None
    assert automated.due_plan.today_calendar_status == "OPEN"


def test_status_exposes_state_history_and_paused_state(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    harness.engine.set_schedule_state(
        spec.schedule_id,
        "PAUSED",
        operator="operator",
        reason="review",
    )
    snapshot = harness.engine.status(spec.schedule_id)
    assert snapshot.current_state == "PAUSED"
    assert [event.state for event in snapshot.state_events] == ["ACTIVE", "PAUSED"]
    assert snapshot.schedule == spec
    assert snapshot.broker_connected is False


def test_status_does_not_count_skipped_run_as_succeeded(tmp_path: Path) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    harness.engine.set_schedule_state(
        spec.schedule_id,
        "PAUSED",
        operator="operator",
        reason="review",
    )
    harness.engine.tick()
    snapshot = harness.engine.status(spec.schedule_id)
    assert snapshot.total_runs == 1
    assert snapshot.succeeded_runs == 0
    assert snapshot.maturity == "PROD_SHADOW_MANUAL_READY_FOR_T23"


def task_script_arguments(tmp_path: Path) -> dict[str, Any]:
    return {
        "python_exe": tmp_path / "venv" / "python.exe",
        "repo_root": tmp_path / "repo",
        "pg_cluster_dir": tmp_path / "pg",
        "storage_root": tmp_path / "storage",
    }


def test_render_task_scripts_produces_reviewable_manual_scripts(
    tmp_path: Path,
) -> None:
    scripts = render_windows_task_scripts(**task_script_arguments(tmp_path))
    assert set(scripts) == {
        "install_t23_daily_task.ps1",
        "uninstall_t23_daily_task.ps1",
    }
    install = scripts["install_t23_daily_task.ps1"]
    uninstall = scripts["uninstall_t23_daily_task.ps1"]
    assert "did NOT run it" in install
    assert "-ConfirmRegister" in install
    assert "-RunDaily" in install
    assert "$env:TS_T23_TRIGGER_SOURCE = 'TASK_SCHEDULER'" in install
    assert "schtasks.exe /Create" in install
    assert "TradingSystem_T23_ProdShadow_Daily" in install
    assert "SHADOW-only" in install
    assert "did NOT run it" in uninstall
    assert "-ConfirmRemove" in uninstall
    assert "schtasks.exe /Delete" in uninstall


def test_export_task_scripts_writes_utf8_bom_files(tmp_path: Path) -> None:
    output_dir = tmp_path / "scripts"
    exported = export_windows_task_scripts(
        output_dir,
        **task_script_arguments(tmp_path),
    )
    assert set(exported) == {
        "install_t23_daily_task.ps1",
        "uninstall_t23_daily_task.ps1",
    }
    for filename, raw_path in exported.items():
        path = Path(raw_path)
        assert path == output_dir / filename
        raw = path.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        assert b"REVIEW ONLY" in raw


def test_script_generation_never_invokes_process_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_run(*args: Any, **kwargs: Any) -> object:
        raise AssertionError("script generation must not run external commands")

    monkeypatch.setattr(subprocess, "run", forbidden_run)
    render_windows_task_scripts(**task_script_arguments(tmp_path))
    export_windows_task_scripts(tmp_path / "out", **task_script_arguments(tmp_path))


def test_task_script_escapes_single_quotes(tmp_path: Path) -> None:
    args = task_script_arguments(tmp_path)
    args["task_name"] = "T23 Operator's Shadow Task"
    scripts = render_windows_task_scripts(**args)
    assert "T23 Operator''s Shadow Task" in scripts["install_t23_daily_task.ps1"]


@pytest.mark.parametrize("trigger_time", ["24:00", "15:60", "9:30", "1530"])
def test_task_script_rejects_invalid_trigger_time(
    tmp_path: Path,
    trigger_time: str,
) -> None:
    with pytest.raises(ValueError):
        render_windows_task_scripts(
            **task_script_arguments(tmp_path),
            trigger_time=trigger_time,
        )


def test_postgres_ddl_contains_append_only_and_shadow_constraints() -> None:
    from trading_system.t23_shadow_scheduler.pg_store import (
        POSTGRES_T23_SCHEMA_DDL,
        T23_TABLES,
    )

    ddl = "\n".join(POSTGRES_T23_SCHEMA_DDL)
    assert T23_TABLES == (
        "t23_schedules",
        "t23_schedule_state_events",
        "t23_shadow_runs",
    )
    assert "CREATE OR REPLACE FUNCTION public.t23_reject_mutation()" in ddl
    assert "BEFORE UPDATE OR DELETE" in ddl
    assert "BEFORE TRUNCATE" in ddl
    assert "portfolio_mode = 'SHADOW' AND execution_mode = 'SHADOW'" in ddl
    assert "broker_connected = FALSE" in ddl
    assert "auto_order_execution = FALSE" in ddl
    assert "human_approval_required_for_action = TRUE" in ddl
    assert "alembic_version" not in ddl


def test_postgres_ddl_does_not_touch_t19_tables() -> None:
    from trading_system.t23_shadow_scheduler.pg_store import POSTGRES_T23_SCHEMA_DDL

    ddl = "\n".join(POSTGRES_T23_SCHEMA_DDL)
    assert "t19_runs" not in ddl
    assert "t19_gate_artifacts" not in ddl
    assert "t19_gate_decisions" not in ddl
    assert "t19_reject_mutation" not in ddl


def invoke_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: Sequence[str],
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr(sys, "argv", list(argv))
    exit_code = cli_module.main()
    captured = capsys.readouterr().out.strip()
    parsed: object = json.loads(captured)
    assert isinstance(parsed, dict)
    return exit_code, cast(dict[str, Any], parsed)


def patch_cli_engine(
    monkeypatch: pytest.MonkeyPatch,
    harness: Harness,
) -> None:
    def builder(_args: argparse.Namespace) -> T23ShadowSchedulerEngine:
        return harness.engine

    monkeypatch.setattr(t23_cli_module, "_build_engine", builder)


def test_cli_register_command_uses_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = new_harness(tmp_path)
    patch_cli_engine(monkeypatch, harness)
    exit_code, payload = invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t23-shadow-register",
            "--symbols",
            "002594.SZ",
            "--due-time",
            "15:30",
            "--operator",
            "tester",
        ],
    )
    assert exit_code == 0
    assert payload["ok"] is True
    schedule = cast(dict[str, Any], payload["schedule"])
    assert schedule["mode"]["portfolio_mode"] == "SHADOW"
    assert len(harness.store.list_schedules()) == 1


def test_cli_status_command_reports_ready_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = new_harness(tmp_path)
    register_default(harness)
    patch_cli_engine(monkeypatch, harness)
    exit_code, payload = invoke_cli(
        monkeypatch,
        capsys,
        ["system", "t23-shadow-status"],
    )
    assert exit_code == 0
    status = cast(dict[str, Any], payload["status"])
    assert status["maturity"] == "PROD_SHADOW_MANUAL_READY_FOR_T23"
    assert status["prerequisite_verified"] is True
    assert status["due_plan"]["today_calendar_status"] == "OPEN"


def test_cli_tick_command_returns_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = new_harness(tmp_path)
    register_default(harness)
    patch_cli_engine(monkeypatch, harness)
    exit_code, payload = invoke_cli(
        monkeypatch,
        capsys,
        ["system", "t23-shadow-tick", "--manual"],
    )
    assert exit_code == 0
    runs = cast(list[dict[str, Any]], payload["runs"])
    assert len(runs) == 1
    assert runs[0]["timing"] == "MANUAL"
    assert runs[0]["trigger_source"] == "CLI"


def test_cli_pause_command_appends_paused_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    patch_cli_engine(monkeypatch, harness)
    exit_code, payload = invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t23-shadow-pause",
            "--schedule-id",
            spec.schedule_id,
            "--operator",
            "tester",
            "--reason",
            "maintenance",
        ],
    )
    assert exit_code == 0
    event = cast(dict[str, Any], payload["event"])
    assert event["state"] == "PAUSED"
    assert harness.engine.status(spec.schedule_id).current_state == "PAUSED"


def test_cli_resume_command_appends_active_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    harness = new_harness(tmp_path)
    spec = register_default(harness)
    harness.engine.set_schedule_state(
        spec.schedule_id,
        "PAUSED",
        operator="tester",
        reason="maintenance",
    )
    patch_cli_engine(monkeypatch, harness)
    exit_code, payload = invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t23-shadow-resume",
            "--schedule-id",
            spec.schedule_id,
            "--operator",
            "tester",
            "--reason",
            "resume",
        ],
    )
    assert exit_code == 0
    event = cast(dict[str, Any], payload["event"])
    assert event["state"] == "ACTIVE"


def test_cli_export_task_scripts_without_engine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output_dir = tmp_path / "scripts"
    exit_code, payload = invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t23-shadow-export-task-scripts",
            "--output-dir",
            str(output_dir),
            "--pg-cluster-dir",
            str(tmp_path / "pg"),
            "--storage-root",
            str(tmp_path / "storage"),
        ],
    )
    assert exit_code == 0
    scripts = cast(dict[str, str], payload["scripts"])
    assert set(scripts) == {
        "install_t23_daily_task.ps1",
        "uninstall_t23_daily_task.ps1",
    }
    assert (output_dir / "install_t23_daily_task.ps1").is_file()


def test_cli_provision_command_delegates_to_idempotent_provisioner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cluster_dir = tmp_path / "pg"

    def fake_provision(root: Path) -> dict[str, Any]:
        assert root == cluster_dir
        return {"ok": True, "cluster_root": str(root), "alembic_modified": False}

    monkeypatch.setattr(t23_cli_module, "provision_t23_tables", fake_provision)
    exit_code, payload = invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t23-shadow-provision",
            "--store-backend",
            "postgres",
            "--pg-cluster-dir",
            str(cluster_dir),
        ],
    )
    assert exit_code == 0
    assert payload["ok"] is True
    assert payload["alembic_modified"] is False


def seed_real_t19_sqlite(db_path: Path, *, environment: Literal["PROD", "TEST"] = "PROD") -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    T19ShadowStore(db_path, LocalCAS(db_path.parent / "objects"))
    connection = sqlite3.connect(db_path)
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO t19_runs (
                    run_id, created_at, environment, portfolio_mode,
                    execution_mode, approval_path, symbol, initial_cash_cny,
                    report_period, announcement_no, pdf_filename, pdf_sha256,
                    pdf_cas_key
                ) VALUES (?, ?, ?, ?, 'SHADOW', 'HUMAN', '002594.SZ',
                          '200000.00', '2026-Q3', 'ANNO-1', 'report.pdf', ?, ?)
                """,
                (
                    "real-t19-run",
                    NOW.isoformat(),
                    environment,
                    "SHADOW",
                    "b" * 64,
                    "sha256/bb/" + "b" * 64,
                ),
            )
            for index, gate in enumerate(GATE_ORDER):
                connection.execute(
                    """
                    INSERT INTO t19_gate_decisions (
                        event_id, run_id, gate, verdict, reviewer, notes,
                        decided_at, artifact_sha256
                    ) VALUES (?, 'real-t19-run', ?, 'APPROVE', 'tester', 'ok',
                              ?, ?)
                    """,
                    (
                        f"real-decision-{index}",
                        gate,
                        (NOW - timedelta(minutes=index)).isoformat(),
                        f"{index:064d}",
                    ),
                )
    finally:
        connection.close()


def test_cli_sqlite_backend_register_pause_and_tick_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    storage_root = tmp_path / "storage"
    monkeypatch.setenv("TS_ENVIRONMENT", "DEV")
    monkeypatch.delenv("TS_T23_STORE_BACKEND", raising=False)
    monkeypatch.delenv("TS_T23_PG_CLUSTER_DIR", raising=False)
    settings = load_settings(
        storage_root=storage_root,
        environment=DeploymentEnvironment.DEV,
    )
    t19_db = settings.storage_path / "t19_shadow" / "t19_shadow.sqlite"
    seed_real_t19_sqlite(t19_db)

    register_code, register_payload = invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t23-shadow-register",
            "--storage-root",
            str(storage_root),
            "--symbols",
            "002594.SZ",
            "--operator",
            "tester",
        ],
    )
    assert register_code == 0
    schedule = cast(dict[str, Any], register_payload["schedule"])
    schedule_id = str(schedule["schedule_id"])

    pause_code, _pause_payload = invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t23-shadow-pause",
            "--storage-root",
            str(storage_root),
            "--schedule-id",
            schedule_id,
            "--operator",
            "tester",
            "--reason",
            "offline paused tick",
        ],
    )
    assert pause_code == 0
    tick_code, tick_payload = invoke_cli(
        monkeypatch,
        capsys,
        [
            "system",
            "t23-shadow-tick",
            "--storage-root",
            str(storage_root),
            "--schedule-id",
            schedule_id,
        ],
    )
    assert tick_code == 0
    runs = cast(list[dict[str, Any]], tick_payload["runs"])
    assert len(runs) == 1
    assert runs[0]["timing"] == "SKIPPED_PAUSED"
    assert runs[0]["outcome"] == "SKIPPED"


def test_mode_validation_and_copy_paths_cannot_weaken_locks() -> None:
    with pytest.raises(T23SafetyError):
        T23Mode.model_validate({"portfolio_mode": "LIVE"})
    with pytest.raises(T23SafetyError):
        T23Mode().model_copy(update={"broker_connected": True})


def test_fetch_exchange_calendar_rejects_incomplete_interior_date() -> None:
    class IncompleteAdapter:
        provider = "fake_exchange"

        def fetch_calendar(self, start_date: date, end_date: date) -> tuple[Any, bytes]:
            days = (
                SimpleNamespace(day=start_date, status="OPEN"),
                SimpleNamespace(day=end_date, status="OPEN"),
            )
            return SimpleNamespace(days=days), b"raw"

    days, provider = fetch_exchange_calendar(
        TODAY,
        TODAY + timedelta(days=2),
        adapter=cast(OfficialCalendarAdapter, IncompleteAdapter()),
    )
    assert days == {}
    assert provider == "UNAVAILABLE"


def test_canonical_receipt_accepts_python_mode_mapping() -> None:
    record = make_record()
    python_dump = record.model_dump(exclude={"receipt_sha256"})
    assert compute_run_receipt_sha256(python_dump) == record.receipt_sha256


def test_run_latest_supersedes_older_missed_days_after_latest_settled() -> None:
    spec = make_spec(policy="RUN_LATEST", catch_up_days=7)
    calendar_days: dict[date, CalendarStatus] = {
        date(2026, 12, 14): "OPEN",
        date(2026, 12, 15): "OPEN",
        date(2026, 12, 16): "OPEN",
        date(2026, 12, 17): "OPEN",
        date(2026, 12, 18): "OPEN",
        date(2026, 12, 19): "CLOSED",
        date(2026, 12, 20): "CLOSED",
        date(2026, 12, 21): "OPEN",
    }
    plan = compute_due_plan(
        spec,
        now=datetime(2026, 12, 20, 22, 0, tzinfo=SHANGHAI),
        calendar_days=calendar_days,
        settled_dates={date(2026, 12, 18)},
    )
    assert plan.pending_catchup_dates == ()
    assert plan.target_dates_to_run == ()
    assert plan.next_open_date == date(2026, 12, 21)


def test_calendar_window_falls_back_when_next_year_lookahead_unavailable(
    tmp_path: Path,
) -> None:
    store = SqliteT23ScheduleStore(
        tmp_path / "t23_lookahead.sqlite",
        t19_store=FakeT19Source([make_snapshot()]),
    )
    calls: list[tuple[date, date]] = []

    def flaky_lookahead(start: date, end: date) -> tuple[dict[date, CalendarStatus], str]:
        calls.append((start, end))
        if end.year > 2026:
            return {}, "UNAVAILABLE"
        return {
            date(2026, 12, 20): "CLOSED",
            date(2026, 12, 21): "OPEN",
        }, "szse_calendar"

    engine = T23ShadowSchedulerEngine(
        store,
        calendar_fetcher=flaky_lookahead,
        quote_fetcher=lambda _syms: {},
        announcement_fetcher=lambda _sym: None,
        clock=lambda: datetime(2026, 12, 20, 22, 0, tzinfo=SHANGHAI),
    )
    engine.register_schedule(operator="tester")
    snap = engine.status()
    assert snap.due_plan is not None
    assert snap.due_plan.next_open_date == date(2026, 12, 21)
    assert any(end == date(2026, 12, 31) for _start, end in calls)
