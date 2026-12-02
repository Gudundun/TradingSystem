"""Scheduler-specific recovery against the real T20 Owner chain and TEST database."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, text

from tests.learning_migration_support import learning_ci_cluster
from tests.test_monitoring_integration import Harness
from tests.test_research_integration import BUDGET, ResearchHarness
from tests.test_scheduler_periods import definition
from tests.test_valuation_integration import research as research
from trading_system.de.application import ExactRef
from trading_system.monitoring_cli import MonitoringRunner
from trading_system.platform.cas import IntegrityError
from trading_system.workflow.contracts import ExpiredMonitoringParent, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.monitoring.infrastructure import MonitoringMain
from trading_system.workflow.scheduler import ScheduleRuleRef

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def valuation_env() -> Iterator[dict[str, str]]:
    # The imported research fixture consumes this dedicated TEST-only runtime.
    with learning_ci_cluster() as environment:
        yield environment


@pytest.mark.parametrize("offline", [False, True], ids=["real-clock", "multi-day-offline"])
def test_startup_cli_reopens_due_periods(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, offline: bool
) -> None:
    h = Harness(research, monkeypatch)
    venue = ZoneInfo("Asia/Shanghai")
    first = datetime.now(venue).date()
    if offline:
        first += timedelta(days=1)
    last = first + timedelta(days=1)
    calendar = h.mh.record("CALENDAR").data.model_dump(mode="json")
    calendar.update(
        start=first.isoformat(),
        end=last.isoformat(),
        sessions=[
            {"day": first.isoformat(), "status": "CLOSED"},
            {"day": last.isoformat(), "status": "OPEN" if offline else "CLOSED"},
        ],
    )
    ref = h.mh.ingest(h.mh.record("CALENDAR", data=calendar))
    due = datetime.now(venue) + timedelta(seconds=12)
    if offline:
        due = datetime.combine(first, due.timetz())
    gap = last + timedelta(days=1)
    schedule = definition(
        schedule_id="test-offline-calendar" if offline else "test-byd-daily",
        first_date=due.date(),
        last_date=gap if offline else due.date(),
        catch_up_policy="SKIP" if offline else "RUN_ALL",
        local_due_time=due.time(),
        venue=calendar["venue"],
        calendar_ref=ExactRef.model_validate(ref),
        portfolio_id=h.ledger.identity,
        rule_ref=ScheduleRuleRef.model_validate(h.registry.rules[0].ref()),
    )
    registry = tmp_path / "producer.json"
    registry.write_text(h.registry.model_dump_json(), encoding="utf-8")
    command = tmp_path / "schedule.json"

    scan_at = schedule.due_at(gap) + timedelta(days=10) if offline else None

    def call(mode: str, payload: dict[str, Any], *options: str) -> dict[str, Any]:
        command.write_text(json.dumps(payload), encoding="utf-8")
        script = "from trading_system.cli import main; raise SystemExit(main())"
        if scan_at is not None and mode == "startup":
            # This isolated startup uses synthetic scan and schedule-event times.
            # Registration, the PostgreSQL clock, and all Owner clocks remain real.
            script = (
                "from datetime import datetime; "
                "from trading_system.workflow.scheduling.infrastructure import ScheduleStore; "
                f"ScheduleStore.now = staticmethod(lambda connection: "
                f"datetime.fromisoformat({scan_at.isoformat()!r})); " + script
            )
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                "scheduler-tick",
                "--scheduler-mode",
                mode,
                "--command-file",
                str(command),
                "--producer-registry",
                str(registry),
                *options,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0
        response: dict[str, Any] = json.loads(result.stdout)
        return response

    assert call("register", {"definition": schedule.model_dump(mode="json")})["version"] == 1
    if not offline:
        with research.engine.connect() as c:
            c.execute(
                text("""SELECT pg_sleep(GREATEST(0,
                     extract(epoch FROM CAST(:due AS timestamptz)-clock_timestamp()))+0.05)"""),
                {"due": due},
            )
    options = (
        "--limit",
        "3" if offline else "1",
        "--scheduler-steps",
        "2",
        "--max-attempts",
        "1",
        "--elapsed-seconds",
        "60",
        "--lease-seconds",
        "15",
        "--backoff-seconds",
        "0",
    )
    work: dict[str, Any] = {"schedule_id": schedule.schedule_id, "work": {}}
    with research.engine.connect() as c:
        runs_before = c.scalar(text("SELECT count(*) FROM workflow.runs"))
    first_tick = call("startup", work, *options)["versions"][0]
    if scan_at is not None:
        expected = [
            (first.isoformat(), "CLOSED", "CALENDAR_CLOSED"),
            (last.isoformat(), "SKIPPED_POLICY", "NO_LOCAL_INTENT"),
            (gap.isoformat(), "BLOCKED", "CALENDAR_UNKNOWN"),
        ]
        assert [(p["day"], p["status"], p["reason"]) for p in first_tick["periods"]] == expected
        assert datetime.fromisoformat(first_tick["tick_at"]) == scan_at
        assert first_tick["pending_dates"] == [gap.isoformat()]
        repeated = call("startup", work, *options)["versions"][0]
        assert [(p["day"], p["status"], p["reason"]) for p in repeated["periods"]] == expected[-1:]
        assert repeated["pending_dates"] == first_tick["pending_dates"]
        assert repeated["periods"][0]["period_key"] == first_tick["periods"][-1]["period_key"]
        with research.engine.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM workflow.runs")) == runs_before
            closed = c.execute(
                text("""SELECT logical_date, count(*) FROM workflow.schedule_events
                    WHERE schedule_id=:id AND kind='DISPOSITION'
                        AND logical_date IN (:closed, :skipped)
                    GROUP BY logical_date ORDER BY logical_date"""),
                {"id": schedule.schedule_id, "closed": first, "skipped": last},
            ).all()
            assert closed == [(first, 1), (last, 1)]
            assert (
                c.scalar(
                    text("""SELECT count(*) FROM workflow.schedule_events
                    WHERE schedule_id=:id AND kind IN ('INTENT','CLAIM')"""),
                    {"id": schedule.schedule_id},
                )
                == 0
            )
        return

    assert first_tick["periods"][0]["status"] == "CLOSED"
    assert first_tick["pending_dates"] == []
    repeated = call("startup", work, *options)["versions"][0]
    assert repeated["processed"] == 0
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("""SELECT count(*) FROM workflow.schedule_events
            WHERE schedule_id=:id AND kind='DISPOSITION'"""),
                {"id": schedule.schedule_id},
            )
            == 1
        )


@pytest.mark.parametrize(
    "scenario", ["on-time", "catch-up", "expired", "overnight-expired", "overnight-resume"]
)
def test_open_cli_admission_and_startup(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scenario: str
) -> None:
    venue = ZoneInfo("Asia/Shanghai")
    overnight = scenario.startswith("overnight-")
    if overnight and (entry := os.environ.get("TS_T21_OVERNIGHT_ENTRY")):
        requested = datetime.fromisoformat(entry)
        assert requested.utcoffset() is not None
        requested = requested.astimezone(venue)
        assert (requested.hour, requested.minute) == (23, 54)
        with research.engine.connect() as c:
            actual = c.execute(text("SELECT clock_timestamp()")).scalar_one()
            assert timedelta(minutes=-3) < requested - actual <= timedelta(minutes=25)
            c.execute(
                text("""SELECT pg_sleep(GREATEST(0,
                    extract(epoch FROM CAST(:entry AS timestamptz)-clock_timestamp()))+0.1)"""),
                {"entry": requested},
            )
    now = datetime.now(venue)
    if (
        now.hour < 15
        or (now.hour == 15 and now.minute < 3)
        or (now.hour == 23 and now.minute >= 58)
    ):
        pytest.skip("Current-session evidence requires 15:03–23:57 Asia/Shanghai")
    if overnight and (now.hour != 23 or now.minute < 54):
        pytest.skip("Overnight evidence requires a real 23:54–23:57 Asia/Shanghai start")
    expired = scenario in {"expired", "overnight-expired"}
    h = Harness(research, monkeypatch, last_session=now.date())
    due = datetime.now(venue) + timedelta(seconds=20)
    assert due.date() == now.date(), "Fixture setup passed the original session date"
    schedule = definition(
        schedule_id=f"test-byd-open-process-{scenario}",
        on_time_seconds=3 if scenario == "catch-up" or expired else 60,
        catch_up_seconds=5 if expired else 3600,
        first_date=due.date(),
        last_date=due.date(),
        local_due_time=due.time(),
        venue=h.mh.record("CALENDAR").data.model_dump(mode="json")["venue"],
        calendar_ref=ExactRef.model_validate(h.market_commands[-1]["calendar_ref"]),
        portfolio_id=h.ledger.identity,
        rule_ref=ScheduleRuleRef.model_validate(h.registry.rules[0].ref()),
    )
    registry = tmp_path / "producer.json"
    registry.write_text(h.registry.model_dump_json(), encoding="utf-8")
    command = tmp_path / "schedule.json"
    elapsed_seconds = 900 if overnight else 180
    options = [
        "--limit",
        "2" if overnight else "1",
        "--scheduler-steps",
        "4",
        "--max-attempts",
        "2",
        "--elapsed-seconds",
        str(elapsed_seconds),
        "--lease-seconds",
        "30",
        "--backoff-seconds",
        "0",
    ]
    budget = replace(
        BUDGET, max_attempts=2, elapsed_seconds=elapsed_seconds, lease_seconds=30, backoff_seconds=0
    )

    def call(mode: str, payload: dict[str, Any], *, interrupt: bool = False) -> dict[str, Any]:
        command.write_text(json.dumps(payload), encoding="utf-8")
        script = "from trading_system.cli import main; raise SystemExit(main())"
        if interrupt:
            script = (
                "import os; from trading_system.monitoring_cli import MonitoringRunner; "
                "MonitoringRunner.recover_scheduled = lambda *args, **kwargs: os._exit(77); "
                + script
            )
        process = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                "scheduler-tick",
                "--scheduler-mode",
                mode,
                "--command-file",
                str(command),
                "--producer-registry",
                str(registry),
                *options,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=45,
        )
        assert process.returncode == (77 if interrupt else 0), process.stdout
        return {} if interrupt else dict(json.loads(process.stdout))

    payload = schedule.model_dump(mode="json")
    assert call("register", {"definition": payload})["version"] == 1
    next_due = None
    if overnight:
        next_due = due.replace(hour=0, minute=0, second=15, microsecond=0) + timedelta(days=1)
        calendar = h.mh.record("CALENDAR").data.model_dump(mode="json")
        day = next_due.date().isoformat()
        calendar.update(start=day, end=day, sessions=[{"day": day, "status": "CLOSED"}])
        next_calendar = h.mh.ingest(h.mh.record("CALENDAR", data=calendar))
        next_schedule = definition(
            **{
                **schedule.model_dump(),
                "version": 2,
                "first_date": next_due.date(),
                "last_date": next_due.date(),
                "local_due_time": next_due.time(),
                "calendar_ref": ExactRef.model_validate(next_calendar),
            }
        )
        assert (
            call("register", {"definition": next_schedule.model_dump(mode="json")})["version"] == 2
        )
    normal_deadline = due + timedelta(seconds=schedule.on_time_seconds)
    catch_up_deadline = due + timedelta(seconds=schedule.catch_up_seconds)
    dispatch_at = {
        "on-time": due,
        "catch-up": normal_deadline,
        "expired": catch_up_deadline,
        "overnight-expired": next_due,
        "overnight-resume": due,
    }[scenario]

    def wait_until(instant: datetime) -> None:
        with research.engine.connect() as c:
            c.execute(
                text("""SELECT pg_sleep(GREATEST(0,
                    extract(epoch FROM CAST(:due AS timestamptz)-clock_timestamp()))+0.05)"""),
                {"due": instant},
            )

    assert dispatch_at is not None
    wait_until(dispatch_at)
    submitted_work = {due.date().isoformat(): h.command}
    if expired:
        counts = text("""SELECT
            (SELECT count(*) FROM workflow.runs),
            (SELECT count(*) FROM workflow.requests),
            (SELECT count(*) FROM workflow.monitoring_inputs),
            (SELECT count(*) FROM decision.results),
            (SELECT count(*) FROM pcr.plans),
            (SELECT count(*) FROM approval.decisions),
            (SELECT count(*) FROM approval.envelopes),
            (SELECT count(*) FROM execution.assessments),
            (SELECT count(*) FROM execution.fills),
            (SELECT count(*) FROM portfolio.accounting_events),
            (SELECT count(*) FROM portfolio.accounting_states)""")
        with research.engine.connect() as c:
            before = c.execute(counts).one()
        assert h.runner.lookup(h.command, budget).run_id is None

        startup = {"schedule_id": schedule.schedule_id, "work": submitted_work}
        versions = call("startup", startup)["versions"]
        response = versions[0]
        tick_at = datetime.fromisoformat(response["tick_at"])
        if overnight:
            assert next_due is not None
            assert tick_at >= next_due
            assert tick_at.astimezone(venue).date() > due.date()
            assert len(versions) == 2
            assert versions[1]["periods"][0]["day"] == next_due.date().isoformat()
            assert versions[1]["periods"][0]["status"] == "CLOSED"
        assert catch_up_deadline <= tick_at < datetime.fromisoformat(h.trigger["expires_at"])
        period = response["periods"][0]
        assert period["day"] == due.date().isoformat()
        assert period["status"] == "EXPIRED"
        receipt = call("reconcile", {"definition": payload, "period_key": period["period_key"]})
        assert receipt["status"] == "ABSENT_AT_CHECK"
        assert receipt["run_id"] is None
        assert (
            call("startup", {"schedule_id": schedule.schedule_id, "work": {}})["versions"][0][
                "processed"
            ]
            == 0
        )
        assert h.runner.lookup(h.command, budget).run_id is None
        with research.engine.connect() as c:
            assert c.execute(counts).one() == before
        return

    call("tick", {"definition": payload, "work": submitted_work}, interrupt=True)
    run = h.runner.lookup(h.command, budget).run_id
    assert run is not None
    with research.engine.connect() as c:
        admitted_at = c.execute(
            text("SELECT created_at FROM workflow.runs WHERE id=:id"), {"id": run}
        ).scalar_one()
    if scenario == "catch-up":
        assert normal_deadline <= admitted_at < catch_up_deadline
    else:
        assert due <= admitted_at < normal_deadline
    assert admitted_at < datetime.fromisoformat(h.trigger["expires_at"])
    parent = h.runner.runtime.status(run)
    assert parent["state"] == "PENDING"
    assert parent["requests"][0]["state"] == "READY"
    work = {"schedule_id": schedule.schedule_id, "work": {}}
    if overnight:
        assert next_due is not None
        assert admitted_at.astimezone(venue).date() == due.date()
        wait_until(next_due)
    versions = call("startup", work)["versions"]
    period = versions[0]["periods"][0]
    if overnight:
        assert next_due is not None
        assert datetime.fromisoformat(versions[0]["tick_at"]) >= next_due
        assert len(versions) == 2
        assert versions[1]["periods"][0]["day"] == next_due.date().isoformat()
        assert versions[1]["periods"][0]["status"] == "CLOSED"
    assert period["status"] == "COMPLETED"
    assert period["run_id"] == run
    authority = h.runner.status(run)
    assert period["monitoring_ref"] == authority["main"]["monitoring_ref"]
    assert period["main_completion_id"] == authority["main"]["completion_id"]
    assert period["decision_ref"] == authority["decision"]["decision_ref"]
    receipt = call("reconcile", {"definition": payload, "period_key": period["period_key"]})
    for key in ("run_id", "monitoring_ref", "main_completion_id", "decision_ref"):
        assert receipt[key] == period[key]
    with research.engine.connect() as c:
        origin = c.execute(
            text("""SELECT event_id, kind FROM workflow.schedule_events
                     WHERE schedule_id=:id AND kind IN ('CLAIM','INTENT') ORDER BY event_id"""),
            {"id": schedule.schedule_id},
        ).one()
    assert origin.kind == "INTENT"
    assert receipt["original_event_id"] == origin.event_id
    assert call("startup", work)["versions"][0]["processed"] == 0


def setup(
    research: ResearchHarness, patch: pytest.MonkeyPatch, *, lease_seconds: float = 2
) -> tuple[Harness, MonitoringRunner, ExpiredMonitoringParent]:
    h = Harness(research, patch, ttl=6)
    runner = MonitoringRunner(
        MonitoringMain(
            research.engine,
            h.monitoring,
            h.decisions.cap,
            research.redactor,
            portfolio=h.ledger.genesis,
        )
    )
    budget = replace(BUDGET, lease_seconds=lease_seconds, elapsed_seconds=120, max_attempts=3)
    run = runner.submit(h.command, budget)
    assert runner.lookup(h.command, budget).run_id == run
    return h, runner, ExpiredMonitoringParent(run, h.command, budget)


def recover(runner: MonitoringRunner, target: ExpiredMonitoringParent) -> list[str]:
    # An injected caller time cannot decide the trigger / attempt lease comparison.
    return runner.runtime.recover(
        datetime.now(UTC) - timedelta(days=1), run_id=target.run_id, expired_parent=target
    )


def history(research: ResearchHarness, identity: str) -> list[tuple[str, str]]:
    with research.engine.connect() as c:
        return [
            (row.state, row.reason)
            for row in c.execute(
                text("""SELECT state,reason FROM workflow.transitions
                WHERE entity_id=:id ORDER BY sequence"""),
                {"id": identity},
            )
        ]


@pytest.mark.parametrize("case", ["ready", "lease_expired", "lease_valid", "publication"])
def test_exact_expired_parent_recovery(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    leases = {"lease_valid": 90, "publication": 4}
    h, runner, target = setup(research, monkeypatch, lease_seconds=leases.get(case, 2))
    runtime = runner.runtime
    run = target.run_id
    request = runtime.status(run)["requests"][0]["id"]
    other_runtime = PostgresRuntime(research.engine, "TEST")
    other = other_runtime.admit(f"unrelated:{run}", 4, target.budget, datetime.now(UTC))
    other_claim = other_runtime.claim(other, datetime.now(UTC))
    assert other_claim is not None
    other_before = other_runtime.status(other)
    claim = None
    if case != "ready":
        claim = runtime.claim(run, datetime.now(UTC))
        assert claim is not None
        if case == "publication":
            assert (
                runtime.publish(claim, datetime.now(UTC)) == h.trigger["trigger_ref"]["object_id"]
            )
    h.expire()
    if case == "publication":

        def unverifiable_publication(*args: Any) -> dict[str, Any]:
            raise IntegrityError("Injected publication verification failure")

        with monkeypatch.context() as patch:
            patch.setattr(runner.main, "read_in", unverifiable_publication)
            assert recover(runner, target) == [run]
        assert runtime.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
        assert runtime.status(run)["state"] == "RUNNING"
    blocked = recover(runner, target)
    status = runtime.status(run)
    if case == "lease_valid":
        assert blocked == [run]
        assert claim is not None
        assert status["requests"][0]["state"] == "RUNNING"
        assert history(research, claim.attempt_id) == [("RUNNING", "PERSIST_BEFORE_DISPATCH")]
    elif case == "publication":
        assert not blocked
        assert status["state"] == "SUCCEEDED"
        assert runner.status(run)["main"]["completion_id"] == status["requests"][0]["completion_id"]
        assert history(research, request)[-1] == ("SUCCEEDED", "CANONICAL_COMPLETION")
    else:
        assert not blocked
        assert status["state"] == status["requests"][0]["state"] == "TERMINAL_FAILURE"
        assert status["terminal_reason"] == "MONITORING_TRIGGER_EXPIRED"
        assert status["blocked_reason"] is status["requests"][0]["result_ref"] is None
        expected = [("READY", "ADMIT_NEW")]
        if claim is not None:
            expected.append(("RUNNING", "ATTEMPT_CLAIMED"))
            assert history(research, claim.attempt_id) == [
                ("RUNNING", "PERSIST_BEFORE_DISPATCH"),
                ("RECONCILING", "LEASE_EXPIRED"),
                ("TIMED_OUT", "CONFIRMED_NO_LOCAL_PUBLICATION"),
            ]
            with pytest.raises(LeaseLost):
                runtime.publish(claim, datetime.now(UTC))
        expected.append(("TERMINAL_FAILURE", "MONITORING_TRIGGER_EXPIRED"))
        assert history(research, request) == expected
        assert not recover(runner, target)
        assert history(research, request) == expected
    assert other_runtime.status(other) == other_before
    assert history(research, other_claim.attempt_id) == [("RUNNING", "PERSIST_BEFORE_DISPATCH")]


def test_owner_lock_wait_uses_actual_expiry_and_lease(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, runner, target = setup(research, monkeypatch, lease_seconds=4)
    claim = runner.runtime.claim(target.run_id, datetime.now(UTC))
    assert claim is not None
    waiting = Event()

    def mark_wait(*args: Any) -> None:
        if "pg_advisory_xact_lock(hashtextextended" in args[2] and ",23))" in args[2]:
            waiting.set()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with research.engine.begin() as c:
            h.ledger.genesis.fence(c, h.observation["state_ref"])
            event.listen(research.engine, "before_cursor_execute", mark_wait)
            try:
                result = executor.submit(recover, runner, target)
                assert waiting.wait(5)
                before_wait = c.scalar(text("SELECT clock_timestamp()"))
                assert before_wait < min(
                    claim.lease_until, datetime.fromisoformat(h.trigger["expires_at"])
                )
                h.expire()
                assert not result.done()
            finally:
                event.remove(research.engine, "before_cursor_execute", mark_wait)
        assert result.result(timeout=5) == []
    assert runner.runtime.status(target.run_id)["state"] == "TERMINAL_FAILURE"
    assert history(research, claim.attempt_id)[-1] == (
        "TIMED_OUT",
        "CONFIRMED_NO_LOCAL_PUBLICATION",
    )


def test_lock_busy_and_missing_history_leave_parent_unresolved(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, runner, target = setup(research, monkeypatch)
    run = target.run_id
    runtime = runner.runtime
    claim = runtime.claim(run, datetime.now(UTC))
    assert claim is not None
    h.expire()
    with research.engine.begin() as c:
        c.execute(text("SELECT id FROM workflow.runs WHERE id=:id FOR UPDATE"), {"id": run})
        assert recover(runner, target) == [run]
        assert runtime.status(run)["blocked_reason"] is None
    # The existing untargeted recovery still treats expiry as a generic input failure.
    assert run in runtime.recover(datetime.now(UTC))
    with pytest.raises(WorkflowConflict):
        recover(runner, replace(target, budget=replace(target.budget, max_attempts=99)))

    def unavailable(*args: Any) -> dict[str, Any]:
        raise IntegrityError("Injected historical source verification failure")

    with monkeypatch.context() as patch:
        patch.setattr(h.monitoring, "read_in", unavailable)
        assert recover(runner, target) == [run]
    assert runtime.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
    assert runtime.status(run)["requests"][0]["state"] == "RUNNING"
    assert history(research, claim.attempt_id) == [("RUNNING", "PERSIST_BEFORE_DISPATCH")]
    assert not recover(runner, target)
    assert runtime.status(run)["state"] == "TERMINAL_FAILURE"


def test_timeout_and_terminal_states_rollback_together(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, runner, target = setup(research, monkeypatch)
    run = target.run_id
    claim = runner.runtime.claim(run, datetime.now(UTC))
    assert claim is not None
    h.expire()

    def fail(*args: Any) -> None:
        if "UPDATE workflow.requests SET state='TERMINAL_FAILURE'" in args[2]:
            raise RuntimeError("Injected failure after attempt disposition")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="Injected failure"):
            recover(runner, target)
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    status = runner.runtime.status(run)
    assert status["state"] == status["requests"][0]["state"] == "RUNNING"
    assert history(research, claim.attempt_id) == [("RUNNING", "PERSIST_BEFORE_DISPATCH")]
    assert not recover(runner, target)
    assert runner.runtime.status(run)["state"] == "TERMINAL_FAILURE"


def test_unexpired_parent_can_publish_and_admitted_child_recovers_after_trigger_expiry(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, runner, target = setup(research, monkeypatch, lease_seconds=30)
    runtime = runner.runtime
    assert not recover(runner, target)
    assert runtime.status(target.run_id)["requests"][0]["state"] == "READY"
    claim = runtime.claim(target.run_id, datetime.now(UTC))
    assert claim is not None
    runtime.publish(claim, datetime.now(UTC))
    runtime.complete(claim, datetime.now(UTC))
    child = h.child()
    child_claim = runtime.claim(child, datetime.now(UTC))
    assert child_claim is not None
    runtime.publish(child_claim, datetime.now(UTC))
    h.expire()
    assert not recover(runner, target)
    assert runtime.status(child)["requests"][0]["state"] == "RUNNING"
    assert not runtime.recover(datetime.now(UTC), run_id=child)
    assert runner.status(target.run_id)["business_outcome"] == "NO_ACTION"
