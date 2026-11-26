"""Scheduler-specific recovery against the real T20 Owner chain and TEST database."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any

import pytest
from sqlalchemy import event, text

from tests.test_monitoring_integration import Harness
from tests.test_research_integration import BUDGET, ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.monitoring_cli import MonitoringRunner
from trading_system.platform.cas import IntegrityError
from trading_system.workflow.contracts import ExpiredMonitoringParent, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.monitoring.infrastructure import MonitoringMain

pytestmark = pytest.mark.integration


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
