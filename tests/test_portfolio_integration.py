"""Formal Owner path on isolated PostgreSQL TEST, including transaction/recovery faults."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError, NoResultFound

from tests.private_process import require_private_result
from tests.test_portfolio import command
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.portfolio.contracts import DEFINITION, OPERATION
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration
BUDGET = ExecutionPolicy(3, 600, 30, 0)
TABLES = ("runs", "ledger", "states", "publications", "outbox")


@pytest.fixture
def engine() -> Iterator[Engine]:
    settings = load_settings()
    if settings.environment.value != "TEST" or not os.environ.get("TS_DB_PASSWORD"):
        pytest.fail("Dedicated TEST database and secret required")
    engine = open_engine(settings, EnvironmentSecrets())
    with engine.connect() as c:
        verify_database(c, settings)
    yield engine
    engine.dispose()


def runtime(engine: Engine) -> tuple[PostgresRuntime, PortfolioStore]:
    cap = PortfolioStore(engine, "TEST")
    return PostgresRuntime(
        engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
    ), cap


def admit(store: PostgresRuntime, value: dict[str, Any], key: str | None = None) -> str:
    return store.admit_operation(
        key or str(uuid4()), DEFINITION, OPERATION, value, BUDGET, datetime.now(UTC)
    )


def counts(engine: Engine, identity: str) -> list[int]:
    with engine.connect() as c:
        return [
            int(
                c.scalar(
                    text(
                        f"SELECT count(*) FROM portfolio.{table} WHERE "
                        + ("id" if table == "runs" else "portfolio_run_id")
                        + "=:id"
                    ),
                    {"id": identity},
                )
                or 0
            )
            for table in TABLES
        ]


def test_owner_publication_restart_rebuild_cli_and_idempotency(engine: Engine) -> None:
    store, cap = runtime(engine)
    value, key = command(), str(uuid4())
    run = admit(store, value, key)
    assert admit(store, value, key) == run
    assert cap.inspect(run) == []  # Admission alone is not an authoritative PortfolioRun.
    Runtime(store).tick(run, datetime.now(UTC), Event())
    assert store.status(run)["state"] == "SUCCEEDED"
    state = cap.inspect(run)[0]
    assert state["source"] == "LEDGER_PROJECTION" and state["state_ref"]["version"] == 0
    assert state["environment"] == "TEST" and state["portfolio_mode"] == "SHADOW"
    assert state["confirmed_cash"] == "1000000.00" and state["positions"] == []
    assert counts(engine, value["portfolio_run_id"]) == [1] * 5
    restarted, restarted_cap = runtime(engine)
    assert restarted_cap.result(state["state_ref"]) == state
    assert Runtime(restarted).tick(run, datetime.now(UTC), Event()) is None
    assert admit(restarted, value, key) == run
    with pytest.raises(WorkflowConflict):
        admit(store, value)  # A fresh intake cannot create a second Genesis for this portfolio.
    with pytest.raises(WorkflowConflict):
        admit(store, command(), key)
    for action in ("portfolio-status", "portfolio-rebuild"):
        output = require_private_result(
            subprocess.run(
                ["uv", "run", "--locked", "system", action, "--run-id", run],
                capture_output=True,
                text=True,
                check=False,
            )
        )
        assert json.loads(output)["artifacts"] == [state]
    assert counts(engine, value["portfolio_run_id"]) == [1] * 5


def test_concurrent_duplicate_intake_and_conflicting_portfolio_identity(engine: Engine) -> None:
    store, _ = runtime(engine)
    value, key = command(), str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: admit(store, value, key), range(2)))
    assert runs[0] == runs[1]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(
            pool.map(
                lambda _: Runtime(runtime(engine)[0]).tick(runs[0], datetime.now(UTC), Event()),
                range(2),
            )
        )
    assert counts(engine, value["portfolio_run_id"]) == [1] * 5


@pytest.mark.parametrize("table", ["ledger", "states", "publications", "outbox"])
def test_failure_mid_publication_rolls_back_all_owner_facts_and_recovers(
    engine: Engine,
    table: str,
) -> None:
    store, _ = runtime(engine)
    value = command()
    run = admit(store, value)
    now = datetime.now(UTC)
    claim = store.claim(run, now)
    assert claim is not None

    def fail(*args: Any) -> None:
        if f"INSERT INTO portfolio.{table}" in args[2]:
            raise RuntimeError("T11 injected transaction failure")

    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            store.publish(claim, now)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert counts(engine, value["portfolio_run_id"]) == [0] * 5
    store.fail(claim, now)
    restarted, _ = runtime(engine)
    Runtime(restarted).tick(run, datetime.now(UTC), Event())
    assert restarted.status(run)["state"] == "SUCCEEDED"
    assert counts(engine, value["portfolio_run_id"]) == [1] * 5
    with engine.connect() as c:
        attempts = list(
            c.scalars(
                text("SELECT id FROM workflow.attempts WHERE request_id=:id"),
                {"id": claim.request_id},
            )
        )
    assert len(attempts) == 2 and len(set(attempts)) == 2


def test_lost_publish_response_reconciles_original_request_without_duplicate(
    engine: Engine,
) -> None:
    store, cap = runtime(engine)
    value = command()
    run = admit(store, value)
    now = datetime.now(UTC)
    claim = store.claim(run, now)
    assert claim is not None
    identity = store.publish(claim, now)  # Crash before complete; DB commit already happened.
    expected = cap.result({"object_id": identity, "version": 0})
    restarted, cap = runtime(engine)
    restarted.recover(claim.lease_until + timedelta(seconds=1))
    assert restarted.status(run)["state"] == "SUCCEEDED"
    assert cap.result(expected["state_ref"]) == expected
    assert counts(engine, identity) == [1] * 5
    with engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM workflow.attempts WHERE request_id=:id"),
                {"id": claim.request_id},
            )
            == 1
        )


def test_expired_lease_cannot_commit_genesis(engine: Engine) -> None:
    _, cap = runtime(engine)
    store = PostgresRuntime(
        engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        fixed_test_time=True,
        capabilities={OPERATION: cap},
    )
    value = command()
    run = admit(store, value)
    claim = store.claim(run, datetime.now(UTC))
    assert claim is not None
    with pytest.raises(LeaseLost):
        store.publish(claim, claim.lease_until + timedelta(seconds=1))
    assert counts(engine, value["portfolio_run_id"]) == [0] * 5


def test_real_process_exit_after_commit_reconciles_on_fresh_runtime(engine: Engine) -> None:
    store, cap = runtime(engine)
    value = command()
    run = admit(store, value)
    worker = """
import os, sys
from datetime import UTC, datetime
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.portfolio.contracts import DEFINITION, OPERATION
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.workflow.infrastructure import PostgresRuntime
engine = open_engine(load_settings(), EnvironmentSecrets())
cap = PortfolioStore(engine, 'TEST')
store = PostgresRuntime(engine, 'TEST', definitions=frozenset({DEFINITION}),
                        capabilities={OPERATION: cap})
claim = store.claim(sys.argv[1], datetime.now(UTC))
assert claim is not None
store.publish(claim, datetime.now(UTC))
os._exit(71)
"""
    require_private_result(
        subprocess.run(
            [sys.executable, "-c", worker, run],
            capture_output=True,
            text=True,
            check=False,
        ),
        expected=71,
    )
    assert store.status(run)["state"] == "RUNNING"
    expected = cap.inspect(run)
    restarted, restarted_cap = runtime(engine)
    restarted.recover(datetime.now(UTC))
    assert restarted.status(run)["state"] == "SUCCEEDED"
    assert restarted_cap.inspect(run) == expected
    assert counts(engine, value["portfolio_run_id"]) == [1] * 5


def test_actual_server_time_fence_rolls_back_if_publication_exhausts_lease(engine: Engine) -> None:
    store, _ = runtime(engine)
    value = command()
    run = store.admit_operation(
        str(uuid4()),
        DEFINITION,
        OPERATION,
        value,
        ExecutionPolicy(3, 600, 0.2, 0),
        datetime.now(UTC),
    )
    claim = store.claim(run, datetime.now(UTC))
    assert claim is not None

    def delay(*args: Any) -> None:
        if "INSERT INTO portfolio.outbox" in args[2]:
            args[0].exec_driver_sql("SELECT pg_sleep(0.3)")

    event.listen(engine, "before_cursor_execute", delay)
    try:
        with pytest.raises(LeaseLost):
            store.publish(claim, datetime.now(UTC))
    finally:
        event.remove(engine, "before_cursor_execute", delay)
    assert counts(engine, value["portfolio_run_id"]) == [0] * 5


def test_corrupt_committed_chain_blocks_workflow_reconciliation(engine: Engine) -> None:
    store, cap = runtime(engine)
    value = command()
    run = admit(store, value)
    claim = store.claim(run, datetime.now(UTC))
    assert claim is not None
    identity = store.publish(claim, datetime.now(UTC))
    with engine.connect() as c:
        tx = c.begin()
        try:
            c.execute(text("ALTER TABLE portfolio.states DISABLE TRIGGER retain_history"))
            c.execute(
                text("""UPDATE portfolio.states SET content=jsonb_set(content,
                '{confirmed_cash}','\"999999.00\"') WHERE portfolio_run_id=:id"""),
                {"id": identity},
            )
            with pytest.raises(ValueError, match="mismatch"):
                cap.validate(c, {"genesis_ref": {"object_id": identity, "version": 0}})
            with pytest.raises(ValueError, match="mismatch"):
                cap.publication(c, claim.completion_id)
        finally:
            tx.rollback()
    store.recover(datetime.now(UTC))
    assert store.status(run)["state"] == "SUCCEEDED"


@pytest.mark.parametrize("table", ["commands", *TABLES])
def test_history_cannot_be_updated_or_deleted(engine: Engine, table: str) -> None:
    store, _ = runtime(engine)
    value = command()
    run = admit(store, value)
    Runtime(store).tick(run, datetime.now(UTC), Event())
    column = "id" if table in {"commands", "runs"} else "portfolio_run_id"
    for statement in (
        f"UPDATE portfolio.{table} SET {column}={column} WHERE {column}=:id",
        f"DELETE FROM portfolio.{table} WHERE {column}=:id",
    ):
        with pytest.raises(DBAPIError), engine.begin() as c:
            c.execute(text(statement), {"id": value["portfolio_run_id"]})


def test_fixture_and_cross_environment_admission_leave_no_command(engine: Engine) -> None:
    store, cap = runtime(engine)
    with pytest.raises(ValueError):
        admit(store, command("DEV"))
    with pytest.raises(ValueError):
        admit(store, {**command(), "state": {"confirmed_cash": "1000000.00"}})
    with pytest.raises(ValueError), engine.begin() as c:
        cap.validate(c, {"state_ref": {"object_id": str(uuid4()), "version": 0}})
    with pytest.raises(ValueError):
        PortfolioStore(engine, "PROD")


@pytest.mark.parametrize("damage", ["state", "ledger", "outbox"])
def test_rebuild_refuses_corruption_or_incomplete_publication(engine: Engine, damage: str) -> None:
    store, cap = runtime(engine)
    value = command()
    run = admit(store, value)
    Runtime(store).tick(run, datetime.now(UTC), Event())
    state = cap.inspect(run)[0]
    # Corruption simulation only within a rolled-back TEST transaction. History is restored.
    with engine.connect() as c:
        tx = c.begin()
        try:
            table = {"state": "states", "ledger": "ledger", "outbox": "outbox"}[damage]
            c.execute(text(f"ALTER TABLE portfolio.{table} DISABLE TRIGGER retain_history"))
            if damage == "outbox":
                c.execute(
                    text("DELETE FROM portfolio.outbox WHERE portfolio_run_id=:id"),
                    {"id": value["portfolio_run_id"]},
                )
            else:
                c.execute(
                    text(
                        f"UPDATE portfolio.{table} SET content=jsonb_set(content,"
                        "'{source}','\"TEST_FIXTURE\"') WHERE portfolio_run_id=:id"
                    ),
                    {"id": value["portfolio_run_id"]},
                )
            with pytest.raises((ValueError, NoResultFound)):
                cap.read(c, state["state_ref"])
        finally:
            tx.rollback()
    assert cap.result(state["state_ref"]) == state
