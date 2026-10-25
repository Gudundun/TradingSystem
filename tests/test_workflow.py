"""T02 behavior tests against the explicit isolated PostgreSQL TEST database."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, text

from tests.private_process import require_private_result
from trading_system.platform import test_operation
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import DEFINITION, PostgresRuntime

pytestmark = pytest.mark.integration
NOW = datetime(2026, 10, 23, tzinfo=UTC)
POLICY = ExecutionPolicy(3, 300, 10, 2)


@pytest.fixture
def engine() -> Iterator[Engine]:
    settings = load_settings()
    if settings.environment.value != "TEST" or not os.environ.get("TS_DB_PASSWORD"):
        pytest.fail("Workflow tests require explicit TEST configuration", pytrace=False)
    engine = open_engine(settings, EnvironmentSecrets())
    with engine.connect() as c:
        verify_database(c, settings)
    yield engine
    engine.dispose()


@pytest.fixture
def store(engine: Engine) -> PostgresRuntime:
    return PostgresRuntime(engine, "TEST", fixed_test_time=True)


def new_run(store: PostgresRuntime, policy: ExecutionPolicy = POLICY) -> str:
    return store.admit(str(uuid4()), 7, policy, NOW)


def scalar(engine: Engine, sql: str, **params: object) -> object:
    with engine.connect() as c:
        return c.scalar(text(sql), params)


def finish(store: PostgresRuntime, run: str, now: datetime = NOW) -> None:
    for _ in range(3):
        Runtime(store).tick(run, now, Event())
    assert store.status(run)["state"] == "SUCCEEDED"


def test_full_chain_dependency_and_snapshots(store: PostgresRuntime, engine: Engine) -> None:
    run = new_run(store)
    before = store.status(run)
    assert [r["state"] for r in before["requests"]] == ["READY", "PENDING"]
    a = store.claim(run, NOW)
    assert a is not None
    with pytest.raises(ValueError, match="No published"):
        store.complete(a, NOW)
    assert store.claim(run, NOW) is None
    ref = store.publish(a, NOW)
    assert store.publish(a, NOW) == ref
    store.complete(a, NOW)
    b = store.claim(run, NOW)
    assert b is not None and b.value == 7
    assert scalar(
        engine, "SELECT context->'input_refs' FROM workflow.attempts WHERE id=:id", id=b.attempt_id
    ) == [ref]
    store.publish(b, NOW)
    store.complete(b, NOW)
    assert store.status(run)["state"] == "SUCCEEDED"
    assert (
        scalar(
            engine,
            "SELECT value FROM platform.t02_results WHERE completion_id=:id",
            id=b.completion_id,
        )
        == 49
    )
    assert (
        scalar(
            engine,
            "SELECT count(*) FROM workflow.attempts a JOIN workflow.requests r "
            "ON r.id=a.request_id WHERE r.run_id=:run",
            run=run,
        )
        == 2
    )
    assert (
        scalar(
            engine,
            "SELECT count(*) FROM platform.t02_publications p JOIN workflow.requests r "
            "ON r.completion_id=p.completion_id WHERE r.run_id=:run",
            run=run,
        )
        == 2
    )


def test_duplicate_intake_and_conflict(store: PostgresRuntime) -> None:
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda _: store.admit(key, 7, POLICY, NOW), range(4)))
    assert len(set(runs)) == 1
    with pytest.raises(WorkflowConflict):
        store.admit(key, 8, POLICY, NOW)
    finish(store, runs[0])
    assert store.admit(key, 7, POLICY, NOW) == runs[0]
    assert store.claim(runs[0], NOW) is None


def test_concurrent_claim_renew_expiry_and_retry(store: PostgresRuntime, engine: Engine) -> None:
    run = new_run(store)
    with ThreadPoolExecutor(max_workers=5) as pool:
        claims = list(pool.map(lambda _: store.claim(run, NOW), range(5)))
    active = [a for a in claims if a is not None]
    assert len(active) == 1
    a = active[0]
    assert store.renew(a, NOW + timedelta(seconds=5)) == NOW + timedelta(seconds=15)
    store.recover(NOW + timedelta(seconds=11))
    assert store.claim(run, NOW + timedelta(seconds=11)) is None
    store.recover(NOW + timedelta(seconds=16))
    assert store.status(run)["requests"][0]["state"] == "RETRYABLE_FAILURE"
    with pytest.raises(LeaseLost):
        store.publish(a, NOW + timedelta(seconds=16))
    store.recover(NOW + timedelta(seconds=18))
    b = store.claim(run, NOW + timedelta(seconds=18))
    assert b is not None
    assert b.request_id == a.request_id and b.attempt_id != a.attempt_id
    assert b.completion_id == a.completion_id
    assert (
        scalar(engine, "SELECT state FROM workflow.attempts WHERE id=:id", id=a.attempt_id)
        == "TIMED_OUT"
    )
    store.publish(b, NOW + timedelta(seconds=18))
    store.complete(b, NOW + timedelta(seconds=18))
    finish(store, run, NOW + timedelta(seconds=18))


def test_known_failure_backoff_and_attempt_budget(store: PostgresRuntime) -> None:
    run = new_run(store, ExecutionPolicy(2, 300, 10, 2))
    a = store.claim(run, NOW)
    assert a is not None
    store.fail(a, NOW)
    store.recover(NOW + timedelta(seconds=1))
    assert store.claim(run, NOW + timedelta(seconds=1)) is None
    store.recover(NOW + timedelta(seconds=2))
    b = store.claim(run, NOW + timedelta(seconds=2))
    assert b is not None
    store.fail(b, NOW + timedelta(seconds=2))
    assert store.status(run)["state"] == "TERMINAL_FAILURE"
    assert store.claim(run, NOW + timedelta(seconds=3)) is None


def test_elapsed_budget(store: PostgresRuntime) -> None:
    run = new_run(store, ExecutionPolicy(20, 5, 2, 1))
    store.recover(NOW + timedelta(seconds=6))
    assert store.status(run)["state"] == "TERMINAL_FAILURE"


def test_publication_conflict_and_atomic_rollback(
    store: PostgresRuntime, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = new_run(store)
    a = store.claim(run, NOW)
    assert a is not None
    original = test_operation.publish

    def interrupt(
        connection: Connection,
        completion_id: str,
        attempt_id: str,
        operation: str,
        value: int,
        now: datetime,
    ) -> str:
        original(connection, completion_id, attempt_id, operation, value, now)
        raise RuntimeError("Injected transaction interruption")

    with monkeypatch.context() as patch:
        patch.setattr(test_operation, "publish", interrupt)
        with pytest.raises(RuntimeError):
            store.publish(a, NOW)
    assert (
        scalar(
            engine,
            "SELECT count(*) FROM platform.t02_results WHERE completion_id=:id",
            id=a.completion_id,
        )
        == 0
    )
    result = store.publish(a, NOW)
    with engine.begin() as c, pytest.raises(WorkflowConflict):
        test_operation.publish(c, a.completion_id, a.attempt_id, a.operation, 999, NOW)
    assert store.publish(a, NOW) == result
    with pytest.raises(ValueError, match="reconcile"):
        store.fail(a, NOW)
    store.recover(NOW)
    finish(store, run)


def test_forged_claim_rejected(store: PostgresRuntime) -> None:
    run = new_run(store)
    a = store.claim(run, NOW)
    assert a is not None
    with pytest.raises(LeaseLost):
        store.publish(replace(a, value=99), NOW)
    store.publish(a, NOW)
    store.complete(a, NOW)
    finish(store, run)


def test_outbox_duplicate_delivery_receipt(store: PostgresRuntime, engine: Engine) -> None:
    run = new_run(store)
    finish(store, run)
    # Drain ALL existing TEST events with an explicit bound, retaining history.
    store.deliver(10000, NOW, acknowledge=False)
    store.deliver(10000, NOW)
    assert (
        scalar(
            engine,
            "SELECT count(*) FROM platform.t02_receipts s JOIN platform.t02_publications p "
            "ON p.id=s.event_id JOIN workflow.requests r ON r.completion_id=p.completion_id "
            "WHERE r.run_id=:run",
            run=run,
        )
        == 2
    )
    assert (
        scalar(
            engine,
            "SELECT min(deliveries) FROM platform.t02_outbox o "
            "JOIN platform.t02_publications p ON p.id=o.id JOIN workflow.requests r "
            "ON r.completion_id=p.completion_id WHERE r.run_id=:run",
            run=run,
        )
        == 2
    )


def test_missing_old_handler_blocks_then_original_version_resumes(store: PostgresRuntime) -> None:
    run = new_run(store)
    a = store.claim(run, NOW)
    assert a is not None
    absent = PostgresRuntime(store.engine, "TEST", definitions=frozenset(), fixed_test_time=True)
    assert run in absent.recover(NOW + timedelta(seconds=20))
    assert absent.claim(run, NOW + timedelta(seconds=20)) is None
    assert store.status(run)["requests"][0]["state"] == "RUNNING"
    assert store.status(run)["blocked_reason"] == "HANDLER_UNAVAILABLE"
    store.recover(NOW + timedelta(seconds=20))
    finish(store, run, NOW + timedelta(seconds=22))
    assert store.status(run)["definition"] == DEFINITION


def test_unsupported_operation_has_no_dispatch_path(store: PostgresRuntime) -> None:
    run = new_run(store)
    a = store.claim(run, NOW)
    assert a is not None
    with pytest.raises(LeaseLost):
        store.publish(replace(a, operation="external.unknown@1"), NOW)
    store.publish(a, NOW)
    store.complete(a, NOW)
    finish(store, run)


def test_graceful_stop_preserves_inflight(store: PostgresRuntime) -> None:
    run = new_run(store)
    stop = Event()
    stop.set()
    assert Runtime(store).tick(run, NOW, stop) is None
    a = store.claim(run, NOW)
    assert a is not None
    assert Runtime(store).tick(run, NOW, stop) is None
    store.publish(a, NOW)
    store.complete(a, NOW)
    finish(store, run)


@pytest.mark.parametrize("phase", ["claimed", "uncommitted", "published"])
def test_real_process_crash_and_startup_recovery(
    store: PostgresRuntime, engine: Engine, phase: str
) -> None:
    run = new_run(store)
    result = subprocess.run(
        [sys.executable, "-m", "tests.workflow_crash_worker", run, phase],
        capture_output=True,
        text=True,
        check=False,
    )
    # os._exit is intentional. Inspect privately before asserting exit status.
    require_private_result(result, expected=17)
    before = store.status(run)["requests"][0]
    assert before["state"] == "RUNNING"
    store.recover(NOW + timedelta(seconds=11))
    if phase == "published":
        assert store.status(run)["requests"][0]["attempts"] == 1
        finish(store, run, NOW + timedelta(seconds=13))
    else:
        finish(store, run, NOW + timedelta(seconds=13))
        assert store.status(run)["requests"][0]["attempts"] == 2
    assert (
        scalar(
            engine,
            "SELECT count(*) FROM platform.t02_results WHERE completion_id=:id",
            id=before["completion_id"],
        )
        == 1
    )


def test_cli_end_to_end(store: PostgresRuntime) -> None:
    args = [sys.executable, "-m", "tests.workflow_cli_worker", str(uuid4())]
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    require_private_result(result)
    status = json.loads(result.stdout)
    assert status["state"] == "SUCCEEDED"
    assert len(status["requests"]) == 2


def test_server_time_fences_stale_caller_time(store: PostgresRuntime, engine: Engine) -> None:
    live = PostgresRuntime(engine, "TEST")
    now = datetime.now(UTC)
    run = live.admit(str(uuid4()), 7, POLICY, now)
    a = live.claim(run, now)
    assert a is not None
    with engine.begin() as c:
        c.execute(
            text(
                "UPDATE workflow.attempts SET lease_until=clock_timestamp()-interval '1 second' "
                "WHERE id=:id"
            ),
            {"id": a.attempt_id},
        )
    with pytest.raises(LeaseLost):
        live.publish(a, NOW)  # Caller supplies an old instant, DB time still rejects it.
    live.recover(now)
    # Finish at the real clock after explicit retry_at rather than sleeping in this test.
    # The normal persisted retry is verified; deterministic TEST recovery completes history.
    later = datetime.now(UTC) + timedelta(seconds=3)
    store.recover(later)
    finish(store, run, later)


def test_environment_identity_cannot_be_relabelled(engine: Engine) -> None:
    with pytest.raises(ValueError, match="identity"):
        PostgresRuntime(engine, "DEV")


def test_actual_delivery_ack_gap_crash(store: PostgresRuntime, engine: Engine) -> None:
    run = new_run(store)
    finish(store, run)
    result = subprocess.run(
        [sys.executable, "-m", "tests.workflow_crash_worker", run, "delivered"],
        capture_output=True,
        text=True,
        check=False,
    )
    require_private_result(result, expected=17)
    store.deliver(10000, NOW)
    assert (
        scalar(
            engine,
            "SELECT count(*) FROM platform.t02_receipts s "
            "JOIN platform.t02_publications p ON p.id=s.event_id "
            "JOIN workflow.requests r ON r.completion_id=p.completion_id "
            "WHERE r.run_id=:run",
            run=run,
        )
        == 2
    )


@pytest.mark.parametrize("boundary", ["claim", "publish", "complete"])
def test_cli_failure_diagnostics_correlate_known_identity(
    store: PostgresRuntime,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    boundary: str,
) -> None:
    from trading_system.cli import main

    key = str(uuid4())
    # Intentionally include protected data in an exception; it must never be rendered.

    def interrupted(*args: object, **kwargs: object) -> None:
        raise RuntimeError("synthetic-private-diagnostic " + os.environ["TS_DB_PASSWORD"])

    with monkeypatch.context() as patch:
        patch.setattr(PostgresRuntime, boundary, interrupted)
        patch.setattr(
            sys,
            "argv",
            [
                "system",
                "workflow-test",
                "--key",
                key,
                "--value",
                "7",
                "--max-attempts",
                "3",
                "--elapsed-seconds",
                "300",
                "--lease-seconds",
                "10",
                "--backoff-seconds",
                "2",
                "--limit",
                "3",
            ],
        )
        code = main()
    captured = capsys.readouterr()
    output = captured.out + captured.err
    if os.environ["TS_DB_PASSWORD"] in output or "synthetic-private-diagnostic" in output:
        pytest.fail("Workflow diagnostics disclosed protected details", pytrace=False)
    assert code == 1
    log = json.loads(captured.err)
    assert log["module"] == "workflow" and log["operation"] == "workflow-test"
    assert log["trace_id"] and log["workflow_run_id"]
    assert log["failure_category"] == "RuntimeError" and log["duration"] >= 0
    assert bool(log["request_id"]) == (boundary != "claim")
    assert bool(log["attempt_id"]) == (boundary != "claim")
    assert json.loads(captured.out) == {"ok": False, "failure_category": "RuntimeError"}
    # Leave no ambiguous active fixture work: original identities continue after recovery.
    later = datetime.now(UTC) + timedelta(seconds=13)
    store.recover(later)
    finish(store, log["workflow_run_id"], later + timedelta(seconds=2))
