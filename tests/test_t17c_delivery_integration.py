"""Cross-process T17-C Fill delivery on one module-private PostgreSQL 18 TEST cluster.

Every fill, approval, policy, calendar and accounting fact comes from the
formal Owner chain (``Chain``); the delivery layer only receives the published
Execution event identity. Crash evidence comes from real subprocesses that call
``os._exit(17)`` inside or after the owning transaction.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time as clock
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import NoResultFound

from tests.private_process import require_private_result
from tests.t17a_support import SOURCE_ROOT
from tests.t17c_support import cluster
from tests.test_execution_rejection_integration import Harness as RejectionHarness
from tests.test_execution_rejection_integration import assert_refusal
from tests.test_nonzero_replanning_integration import Chain
from tests.test_portfolio_ledger_integration import LedgerHarness
from tests.test_portfolio_ledger_integration import command as ledger_command
from tests.test_research_integration import ResearchHarness
from tests.test_target_opening_fill_integration import Harness as FillHarness
from trading_system.de.application import TradingCalendar
from trading_system.execution.opening import next_opening_day
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.portfolio.accounting_contracts import DEFINITION as ACCOUNTING_DEFINITION
from trading_system.portfolio.accounting_contracts import OPERATION as ACCOUNTING_OPERATION
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, WorkflowConflict
from trading_system.workflow.fill_delivery.infrastructure import FillDeliveryStore, identity
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration

COUNTED_TABLES = (
    "platform.fill_deliveries",
    "platform.fill_delivery_acks",
    "workflow.runs",
    "workflow.requests",
    "workflow.attempts",
    "execution.fill_results",
    "execution.fills",
    "execution.fill_outbox",
    "portfolio.ledger",
    "portfolio.accounting_runs",
    "portfolio.accounting_events",
    "portfolio.accounting_receipts",
    "portfolio.accounting_states",
    "portfolio.accounting_heads",
    "portfolio.accounting_publications",
    "portfolio.accounting_outbox",
)


@pytest.fixture(scope="module")
def delivery_env() -> Any:
    with cluster("head") as environment:
        yield environment


@pytest.fixture
def research(delivery_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Any:
    for key, value in delivery_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    settings = load_settings()
    engine = open_engine(settings, EnvironmentSecrets())
    try:
        yield ResearchHarness(engine, LocalCAS(settings.storage_path / "objects"))
    finally:
        engine.dispose()


@dataclass(frozen=True)
class Case:
    chain: Chain
    fill: dict[str, Any]
    event_id: str
    now: datetime

    @property
    def delivery_id(self) -> str:
        return identity(self.event_id)

    @property
    def fill_id(self) -> str:
        return str(self.fill["execution_ref"]["object_id"])


@dataclass(frozen=True)
class Started:
    process: subprocess.Popen[str]
    receipt_path: Path
    stdout_path: Path
    stderr_path: Path


def make_case(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch, path: str = "AUTO"
) -> Case:
    chain = Chain(research, monkeypatch, path)
    chain.new_plan(0, 0)
    chain.approve()
    fill = chain.buy()
    assert fill["outcome"] == "FILLED" and fill["fill_count"] == 1
    return Case(chain, fill, str(fill["completion_id"]), chain.now + timedelta(seconds=1))


def await_calendar_available(case: Case, timeout: float = 240.0) -> None:
    """Wait until the chain's synthetic calendar is really available.

    The production CLI has no TEST clock flag; a new process reads the real wall
    clock, as an operator would, and the Market Owner correctly refuses a
    member whose ``system_available_at`` is still in the future. ``Chain``
    ingests its synthetic calendar at its own construction instant, so a
    real-clock caller must wait for exactly that stamped instant. This reads the
    Owner's own row instead of guessing, and fails loudly rather than retrying a
    refusal blindly.
    """
    with case.chain.h.engine.connect() as connection:
        declared = connection.scalar(
            text("SELECT system_available_at FROM de.market_versions WHERE id=:id"),
            {"id": case.chain.calendar_ref["object_id"]},
        )
    assert isinstance(declared, datetime)
    deadline = clock.monotonic() + timeout
    while datetime.now(UTC) <= declared:
        if clock.monotonic() > deadline:
            pytest.fail("Synthetic calendar availability instant was never reached")
        clock.sleep(1.0)


def delivery_store(research: ResearchHarness, chain: Chain) -> FillDeliveryStore:
    runtime = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({ACCOUNTING_DEFINITION}),
        fixed_test_time=True,
        capabilities={ACCOUNTING_OPERATION: chain.accounting},
    )
    return FillDeliveryStore(research.engine, "TEST", chain.fills, chain.accounting, runtime)


def ledger_delivery_store(research: ResearchHarness, ledger: LedgerHarness) -> FillDeliveryStore:
    runtime = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({ACCOUNTING_DEFINITION}),
        fixed_test_time=True,
        capabilities={ACCOUNTING_OPERATION: ledger.cap},
    )
    return FillDeliveryStore(research.engine, "TEST", ledger.execution.fills, ledger.cap, runtime)


def _evidence(environment: dict[str, str]) -> Path:
    path = Path(environment["TS_STORAGE_ROOT"]).parent / "evidence"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _start_worker(
    environment: dict[str, str],
    *,
    operation: str,
    mode: str,
    now: datetime,
    label: str,
    event_id: str | None = None,
    delivery_id: str | None = None,
) -> Started:
    directory = _evidence(environment)
    token = str(uuid4())
    packet_path = directory / f"packet-{label}-{token}.json"
    receipt_path = directory / f"receipt-{label}-{token}.json"
    packet = {
        "schema_version": 1,
        "operation": operation,
        "mode": mode,
        "event_id": event_id,
        "delivery_id": delivery_id,
        "now": now.isoformat(),
        "receipt_path": str(receipt_path),
    }
    packet_path.write_text(json.dumps(packet, sort_keys=True), encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.t17c_delivery_worker", "--packet", str(packet_path)],
        cwd=SOURCE_ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return Started(
        process,
        receipt_path,
        directory / f"stdout-{label}-{token}.log",
        directory / f"stderr-{label}-{token}.log",
    )


def _finish(started: Started) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
    stdout, stderr = started.process.communicate(timeout=300)
    completed = subprocess.CompletedProcess(
        started.process.args, started.process.returncode, stdout, stderr
    )
    started.stdout_path.write_text(stdout, encoding="utf-8")
    started.stderr_path.write_text(stderr, encoding="utf-8")
    receipt = (
        json.loads(started.receipt_path.read_text(encoding="utf-8"))
        if started.receipt_path.is_file()
        else None
    )
    return completed, receipt


def _worker(
    environment: dict[str, str], **kwargs: Any
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
    return _finish(_start_worker(environment, **kwargs))


def _cli(
    environment: dict[str, str], command: str, *arguments: str, label: str, expected: int
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
    directory = _evidence(environment)
    token = str(uuid4())
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "from trading_system.cli import main; raise SystemExit(main())",
            command,
            *arguments,
        ],
        cwd=SOURCE_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    (directory / f"cli-stdout-{label}-{token}.log").write_text(process.stdout, encoding="utf-8")
    (directory / f"cli-stderr-{label}-{token}.log").write_text(process.stderr, encoding="utf-8")
    require_private_result(process, expected=expected)
    output = process.stdout.strip().splitlines()
    return process, (json.loads(output[-1]) if output else None)


def _counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            table: int(connection.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
            for table in COUNTED_TABLES
        }


def _delta(before: dict[str, int], after: dict[str, int], table: str) -> int:
    return after[table] - before[table]


def _accounting_events(engine: Engine, run_id: str) -> int:
    """Count economic FILL events; the new Run's V0 Genesis is not a delivery effect."""
    with engine.connect() as connection:
        return int(
            connection.scalar(
                text(
                    "SELECT count(*) FROM portfolio.accounting_events "
                    "WHERE run_id=:id AND content->>'kind'='FILL'"
                ),
                {"id": run_id},
            )
            or 0
        )


def _workflow_identity(connection: Any, run_id: str) -> dict[str, Any]:
    """Exact Workflow/Run/Request/Attempt identity and terminal states."""
    row = (
        connection.execute(
            text(
                """SELECT r.state AS run_state, q.id AS request_id, q.state AS request_state,
                q.completion_id AS completion_id, a.id AS attempt_id, a.state AS attempt_state,
                (SELECT count(*) FROM workflow.attempts x WHERE x.request_id=q.id) AS attempt_count
                FROM workflow.runs r
                JOIN workflow.requests q ON q.run_id=r.id
                JOIN workflow.attempts a ON a.request_id=q.id
                WHERE r.id=:run ORDER BY a.ordinal DESC LIMIT 1"""
            ),
            {"run": run_id},
        )
        .mappings()
        .one()
    )
    return {str(key): value for key, value in row.items()}


def _receipt(engine: Engine, run_id: str, fill_id: str) -> int:
    with engine.connect() as connection:
        return int(
            connection.scalar(
                text(
                    "SELECT count(*) FROM portfolio.accounting_receipts "
                    "WHERE run_id=:run AND fill_id=:fill"
                ),
                {"run": run_id, "fill": fill_id},
            )
            or 0
        )


@pytest.fixture
def case(research: ResearchHarness, monkeypatch: pytest.MonkeyPatch) -> Case:
    return make_case(research, monkeypatch)


@pytest.fixture
def cli_case(research: ResearchHarness, monkeypatch: pytest.MonkeyPatch) -> Case:
    return make_case(research, monkeypatch)


# --------------------------------------------------------------------------- crash boundaries


def test_intake_crash_boundaries_persist_only_the_frozen_delivery(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    before = _counts(research.engine)
    crashed, receipt = _worker(
        delivery_env,
        operation="INTAKE",
        mode="BEFORE_INTAKE",
        now=case.now,
        event_id=case.event_id,
        label="before-intake",
    )
    assert crashed.returncode == 17, crashed.stderr + crashed.stdout
    assert receipt is not None
    assert receipt["boundary"] == "before_intake"
    assert (
        receipt["tables"]["platform.fill_deliveries"]["count"] == before["platform.fill_deliveries"]
    )
    assert _counts(research.engine) == before

    crashed, receipt = _worker(
        delivery_env,
        operation="INTAKE",
        mode="AFTER_INTAKE",
        now=case.now,
        event_id=case.event_id,
        label="after-intake",
    )
    assert crashed.returncode == 17, crashed.stderr + crashed.stdout
    assert receipt is not None
    assert receipt["boundary"] == "intake_committed"
    assert (
        receipt["tables"]["platform.fill_deliveries"]["count"]
        == before["platform.fill_deliveries"] + 1
    )
    after = _counts(research.engine)
    assert _delta(before, after, "platform.fill_deliveries") == 1
    # Intake only freezes transport identity; no workflow or economic effect yet.
    for table in (
        "workflow.runs",
        "workflow.requests",
        "workflow.attempts",
        "portfolio.accounting_events",
        "portfolio.accounting_receipts",
        "portfolio.accounting_publications",
        "portfolio.accounting_outbox",
        "platform.fill_delivery_acks",
    ):
        assert after[table] == before[table], table

    status_process, status_receipt = _worker(
        delivery_env,
        operation="STATUS",
        mode="NORMAL",
        now=case.now,
        delivery_id=case.delivery_id,
        label="after-intake-status",
    )
    assert status_process.returncode == 0, status_process.stderr + status_process.stdout
    assert status_receipt is not None
    status = status_receipt["result"]["status"]
    assert status["state"] == "PENDING"
    assert status["delivery_id"] == case.delivery_id
    assert status["binding"]["event_id"] == case.event_id
    assert status["binding"]["consumer"] == "portfolio.book-fill@1"
    assert status["binding"]["intake_key"] == f"fill-delivery:{case.delivery_id}"
    assert status["receipt"] is None

    repeat_process, repeat_receipt = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now + timedelta(seconds=1),
        event_id=case.event_id,
        label="after-intake-repeat",
    )
    assert repeat_process.returncode == 0, repeat_process.stderr + repeat_process.stdout
    assert repeat_receipt is not None
    assert repeat_receipt["result"]["delivery_id"] == case.delivery_id
    assert repeat_receipt["result"]["status"]["binding"] == status["binding"]
    assert _counts(research.engine) == after


def test_outbox_precommit_crash_rolls_back_and_restart_publishes_once(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    admitted, receipt = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="precommit-intake",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    before = _counts(research.engine)

    crashed, crash_receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="PRECOMMIT",
        now=case.now,
        delivery_id=case.delivery_id,
        label="precommit-crash",
    )
    assert crashed.returncode == 17, crashed.stderr + crashed.stdout
    assert crash_receipt is not None
    assert crash_receipt["boundary"] == "outbox_insert_after_execute"
    assert crash_receipt["boundary_reached"] is True
    assert crash_receipt["visibility"] == "IN_TRANSACTION"
    in_transaction = crash_receipt["tables"]["portfolio.accounting_outbox"]["count"]
    assert in_transaction == before["portfolio.accounting_outbox"] + 1

    after_crash = _counts(research.engine)
    # The INSERT was visible inside its transaction but the hard exit rolled it all back.
    assert after_crash["portfolio.accounting_outbox"] == before["portfolio.accounting_outbox"]
    for table in (
        "portfolio.accounting_events",
        "portfolio.accounting_receipts",
        "portfolio.accounting_publications",
        "portfolio.accounting_states",
        "platform.fill_delivery_acks",
    ):
        assert after_crash[table] == before[table], table
    assert _accounting_events(research.engine, case.chain.identity) == 0
    assert _receipt(research.engine, case.chain.identity, case.fill_id) == 0
    assert _delta(before, after_crash, "workflow.runs") == 1

    final: dict[str, Any] | None = None
    for seconds in (33, 34, 35):
        process, receipt = _worker(
            delivery_env,
            operation="ADVANCE",
            mode="NORMAL",
            now=case.now + timedelta(seconds=seconds),
            delivery_id=case.delivery_id,
            label=f"precommit-retry-{seconds}",
        )
        assert process.returncode == 0, process.stderr + process.stdout
        assert receipt is not None
        final = receipt["result"]["status"]
        if final["state"] == "ACKED":
            break
    assert final is not None and final["state"] == "ACKED"
    assert final["receipt"] is not None
    assert final["receipt"]["command_ref"]["object_id"] == case.delivery_id

    settled = _counts(research.engine)
    for table in (
        "portfolio.accounting_events",
        "portfolio.accounting_receipts",
        "portfolio.accounting_publications",
        "portfolio.accounting_outbox",
        "platform.fill_delivery_acks",
    ):
        assert _delta(before, settled, table) == 1, table
    # Retry reused the original admitted Run instead of creating a second request.
    assert _delta(before, settled, "workflow.runs") == 1
    assert _accounting_events(research.engine, case.chain.identity) == 1


def test_publish_commit_with_lost_completion_and_ack_recovers_original_request(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    admitted, _ = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="committed-intake",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    before = _counts(research.engine)
    status_process, status_receipt = _worker(
        delivery_env,
        operation="STATUS",
        mode="NORMAL",
        now=case.now,
        delivery_id=case.delivery_id,
        label="committed-status-before",
    )
    assert status_process.returncode == 0
    assert status_receipt is not None
    original_binding = status_receipt["result"]["status"]["binding"]

    crashed, crash_receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="COMMITTED",
        now=case.now + timedelta(seconds=1),
        delivery_id=case.delivery_id,
        label="committed-crash",
    )
    assert crashed.returncode == 17, crashed.stderr + crashed.stdout
    assert crash_receipt is not None
    assert crash_receipt["boundary"] == "publish_returned"
    assert crash_receipt["published"] is True
    committed_run = crash_receipt["result"]["workflow_run_id"]

    after_crash = _counts(research.engine)
    for table in (
        "portfolio.accounting_events",
        "portfolio.accounting_receipts",
        "portfolio.accounting_publications",
        "portfolio.accounting_outbox",
    ):
        assert _delta(before, after_crash, table) == 1, table
    assert after_crash["platform.fill_delivery_acks"] == before["platform.fill_delivery_acks"]
    assert _receipt(research.engine, case.chain.identity, case.fill_id) == 1

    pending_process, pending_receipt = _worker(
        delivery_env,
        operation="STATUS",
        mode="NORMAL",
        now=case.now + timedelta(seconds=2),
        delivery_id=case.delivery_id,
        label="committed-status-pending",
    )
    assert pending_process.returncode == 0
    assert pending_receipt is not None
    pending = pending_receipt["result"]["status"]
    assert pending["state"] == "PENDING"
    assert pending["binding"] == original_binding

    # The lost completion must be reconciled: this is the exact gap the first
    # delivery package missed (it acked before the original Workflow finished).
    with research.engine.connect() as connection:
        before_recovery = _workflow_identity(connection, committed_run)
        unrelated = connection.scalars(
            text("""SELECT id FROM workflow.runs
            WHERE id<>:run AND state NOT IN
            ('SUCCEEDED','TERMINAL_FAILURE','CANCELLED','OBSOLETE')"""),
            {"run": committed_run},
        ).all()
        unrelated_before = {run: _workflow_identity(connection, run) for run in unrelated}
    assert before_recovery["run_state"] == "RUNNING"
    assert before_recovery["request_state"] == "RUNNING"
    assert before_recovery["attempt_state"] == "RUNNING"

    recovered_process, recovered_receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="NORMAL",
        now=case.now + timedelta(seconds=3),
        delivery_id=case.delivery_id,
        label="committed-recover",
    )
    assert recovered_process.returncode == 0, recovered_process.stderr + recovered_process.stdout
    assert recovered_receipt is not None
    recovered = recovered_receipt["result"]["status"]
    assert recovered["state"] == "ACKED"
    assert recovered["binding"] == original_binding
    assert recovered["receipt"] is not None
    assert recovered["receipt"]["workflow_run_id"] == committed_run
    assert recovered["receipt"]["command_ref"]["object_id"] == case.delivery_id

    with research.engine.connect() as connection:
        after_recovery = _workflow_identity(connection, committed_run)
        unrelated_after = {run: _workflow_identity(connection, run) for run in unrelated}
    # The original Workflow, Request and Attempt all reach SUCCEEDED, reusing the
    # very same identities: recovery completes the existing attempt rather than
    # opening a replacement one.
    assert after_recovery["run_state"] == "SUCCEEDED"
    assert after_recovery["request_state"] == "SUCCEEDED"
    assert after_recovery["attempt_state"] == "SUCCEEDED"
    for key in ("request_id", "attempt_id", "completion_id", "attempt_count"):
        assert after_recovery[key] == before_recovery[key], key
    assert after_recovery["attempt_count"] == 1
    # Recovery was scoped to this run: no other unfinished Run changed state.
    assert unrelated_after == unrelated_before

    final = _counts(research.engine)
    # Reconciliation acknowledged the committed fact without a second economic command.
    for table in (
        "portfolio.accounting_events",
        "portfolio.accounting_receipts",
        "portfolio.accounting_publications",
        "portfolio.accounting_outbox",
    ):
        assert final[table] == after_crash[table], table
    assert _delta(before, final, "platform.fill_delivery_acks") == 1


# --------------------------------------------------------------------------- duplicates


def test_duplicate_delivery_and_ack_are_stable_and_budget_conflict_refused(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    first_process, first = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="duplicate-intake-1",
    )
    assert first_process.returncode == 0
    assert first is not None
    second_process, second = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now + timedelta(seconds=5),
        event_id=case.event_id,
        label="duplicate-intake-2",
    )
    assert second_process.returncode == 0
    assert second is not None
    assert first["result"]["delivery_id"] == case.delivery_id
    assert second["result"]["delivery_id"] == case.delivery_id
    assert second["result"]["status"]["binding"] == first["result"]["status"]["binding"]

    store = delivery_store(research, case.chain)
    with pytest.raises(WorkflowConflict, match="budget"):
        store.intake(case.event_id, ExecutionPolicy(5, 600.0, 30.0, 0.0), case.now)

    accepted, receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="NORMAL",
        now=case.now + timedelta(seconds=6),
        delivery_id=case.delivery_id,
        label="duplicate-advance-1",
    )
    assert accepted.returncode == 0, accepted.stderr + accepted.stdout
    assert receipt is not None
    acked = receipt["result"]["status"]
    assert acked["state"] == "ACKED"
    before_repeat = _counts(research.engine)

    again_process, again = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="NORMAL",
        now=case.now + timedelta(seconds=7),
        delivery_id=case.delivery_id,
        label="duplicate-advance-2",
    )
    assert again_process.returncode == 0
    assert again is not None
    assert again["result"]["status"] == acked
    status_process, status = _worker(
        delivery_env,
        operation="STATUS",
        mode="NORMAL",
        now=case.now + timedelta(seconds=8),
        delivery_id=case.delivery_id,
        label="duplicate-status",
    )
    assert status_process.returncode == 0
    assert status is not None
    assert status["result"]["status"] == acked
    assert _counts(research.engine) == before_repeat


# --------------------------------------------------------------------------- manual acknowledgement


def test_manual_book_then_delivery_ack_reuses_the_single_economic_effect(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    admitted, _ = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="manual-intake",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    before = _counts(research.engine)
    manual_command_id = str(uuid4())
    assert manual_command_id != case.delivery_id

    booked, booked_receipt = _worker(
        delivery_env,
        operation="MANUAL_BOOK",
        mode="NORMAL",
        now=case.now + timedelta(seconds=1),
        event_id=case.event_id,
        delivery_id=manual_command_id,
        label="manual-book",
    )
    assert booked.returncode == 0, booked.stderr + booked.stdout
    assert booked_receipt is not None
    manual = booked_receipt["result"]
    assert manual["manual_command_id"] == manual_command_id
    assert manual["command"]["command_id"] == manual_command_id
    assert manual["receipt"]["command_ref"]["object_id"] == manual_command_id
    after_manual = _counts(research.engine)
    for table in (
        "portfolio.accounting_events",
        "portfolio.accounting_receipts",
        "portfolio.accounting_publications",
        "portfolio.accounting_outbox",
    ):
        assert _delta(before, after_manual, table) == 1, table
    assert after_manual["platform.fill_delivery_acks"] == before["platform.fill_delivery_acks"]

    acked_process, acked_receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="NORMAL",
        now=case.now + timedelta(seconds=2),
        delivery_id=case.delivery_id,
        label="manual-ack",
    )
    assert acked_process.returncode == 0, acked_process.stderr + acked_process.stdout
    assert acked_receipt is not None
    acked = acked_receipt["result"]["status"]
    assert acked["state"] == "ACKED"
    assert acked["receipt"]["command_ref"]["object_id"] == manual_command_id
    assert acked["binding"]["command"]["command_id"] == case.delivery_id
    assert acked["binding"]["command"]["command_id"] != acked["receipt"]["command_ref"]["object_id"]
    final = _counts(research.engine)
    for table in (
        "portfolio.accounting_events",
        "portfolio.accounting_receipts",
        "portfolio.accounting_publications",
        "portfolio.accounting_outbox",
    ):
        assert final[table] == after_manual[table], table
    assert _delta(before, final, "platform.fill_delivery_acks") == 1


def test_two_real_processes_compete_for_one_economic_effect(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    admitted, _ = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="race-intake",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    before = _counts(research.engine)
    manual_command_id = str(uuid4())
    manual = _start_worker(
        delivery_env,
        operation="MANUAL_BOOK",
        mode="NORMAL",
        now=case.now + timedelta(seconds=1),
        event_id=case.event_id,
        delivery_id=manual_command_id,
        label="race-manual",
    )
    delivery = _start_worker(
        delivery_env,
        operation="ADVANCE",
        mode="NORMAL",
        now=case.now + timedelta(seconds=1),
        delivery_id=case.delivery_id,
        label="race-delivery",
    )
    manual_process, manual_receipt = _finish(manual)
    delivery_process, delivery_receipt = _finish(delivery)
    assert manual_process.returncode == 0, manual_process.stderr + manual_process.stdout
    assert delivery_process.returncode == 0, delivery_process.stderr + delivery_process.stdout
    assert manual_receipt is not None and delivery_receipt is not None
    manual_effect = manual_receipt["result"]["receipt"]
    delivery_status = delivery_receipt["result"]["status"]
    assert delivery_status["state"] == "ACKED"
    assert delivery_status["receipt"] is not None
    # Both real processes observed the exact same single economic original.
    assert manual_effect is not None
    assert manual_effect["command_ref"] == delivery_status["receipt"]["command_ref"]
    assert manual_effect["event_id"] == delivery_status["receipt"]["event_id"]
    after = _counts(research.engine)
    # Exactly one economic effect: one FILL event and one global Fill receipt.
    assert _delta(before, after, "portfolio.accounting_events") == 1
    assert _delta(before, after, "portfolio.accounting_receipts") == 1
    assert _delta(before, after, "platform.fill_delivery_acks") == 1
    assert _accounting_events(research.engine, case.chain.identity) == 1
    assert _receipt(research.engine, case.chain.identity, case.fill_id) == 1
    with research.engine.connect() as connection:
        publications = [
            row["event_id"]
            for row in connection.execute(
                text(
                    "SELECT p.event_id FROM portfolio.accounting_publications p "
                    "JOIN portfolio.accounting_events e ON e.id=p.event_id "
                    "WHERE p.run_id=:id AND e.content->>'kind'='FILL'"
                ),
                {"id": case.chain.identity},
            ).mappings()
        ]
        outbox = [
            row["command_id"]
            for row in connection.execute(
                text(
                    "SELECT o.command_id FROM portfolio.accounting_outbox o "
                    "JOIN portfolio.accounting_publications p ON p.completion_id=o.id "
                    "JOIN portfolio.accounting_events e ON e.id=p.event_id "
                    "WHERE p.run_id=:id AND e.content->>'kind'='FILL'"
                ),
                {"id": case.chain.identity},
            ).mappings()
        ]
    # Both processes are real and genuinely race: whoever commits first creates
    # the single economic effect, and the loser's Owner path reuses it. Which
    # technical commands end up with a publication row is scheduling dependent:
    # once the manual booking committed, the consumer may satisfy `_ack` from
    # the existing receipt without ever admitting its own accounting command.
    # The invariant is therefore: every FILL publication points at the identical
    # single economic event, the manual publication always exists, and the global
    # Fill receipt is unique. Requiring both commands would over-specify timing.
    assert set(publications) == {manual_effect["event_id"]}
    assert manual_command_id in outbox
    assert set(outbox) <= {case.delivery_id, manual_command_id}
    assert len(publications) == len(outbox)
    # Rebuild of the online Ledger equals the online State: no duplicate posting.
    _, rebuilt = _cli(
        delivery_env,
        "portfolio-accounting-rebuild",
        "--run-id",
        manual_effect["workflow_run_id"],
        label="race-rebuild",
        expected=0,
    )
    assert rebuilt is not None
    assert rebuilt["accounting"] == [manual_effect]
    assert case.chain.pcr.portfolio.result(manual_effect["state_ref"]) == manual_effect["state"]


# --------------------------------------------------------------------------- refusals


def _rejected_event(research: ResearchHarness, monkeypatch: pytest.MonkeyPatch) -> str:
    """Real Owner refusal fact: a zero-fill execution published at the next session."""
    harness = RejectionHarness(research)
    command = harness.command()
    authorization = deepcopy(harness.decision["authorization"])
    issued = datetime.fromisoformat(authorization["issued_at"])
    local_day = issued.astimezone(ZoneInfo("Asia/Shanghai")).date()
    calendar = TradingCalendar.model_validate(
        {
            "kind": "CALENDAR",
            "venue": "SYNTHETIC",
            "timezone": "Asia/Shanghai",
            "start": local_day.isoformat(),
            "end": (local_day + timedelta(days=1)).isoformat(),
            "sessions": [
                {"day": (local_day + timedelta(days=i)).isoformat(), "status": "OPEN"}
                for i in range(2)
            ],
        }
    )
    observation = datetime.combine(
        next_opening_day(calendar, issued), time(9, 30), ZoneInfo("Asia/Shanghai")
    )
    monkeypatch.setattr(harness.approval.cap, "_now", lambda c: observation)
    monkeypatch.setattr(harness.cap, "_now", lambda c: observation)
    run = harness.admit(command)
    Runtime(harness.runtime).tick(run, research.clock.now(), Event())
    result = harness.cap.result(command["execution_id"])
    assert_refusal(result)
    return str(result["completion_id"])


def test_unknown_rejected_and_forged_sources_never_receive_ack(
    research: ResearchHarness,
    delivery_env: dict[str, str],
    case: Case,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admitted, _ = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="refusal-intake",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    before = _counts(research.engine)

    unknown = str(uuid4())
    unknown_process, unknown_receipt = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=unknown,
        label="refusal-unknown",
    )
    assert unknown_process.returncode == 1
    assert unknown_receipt is None
    assert _counts(research.engine) == before

    rejected_event = _rejected_event(research, monkeypatch)
    rejected_process, rejected_receipt = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=rejected_event,
        label="refusal-rejected",
    )
    assert rejected_process.returncode == 1
    assert rejected_receipt is None
    assert (
        _counts(research.engine)["platform.fill_deliveries"] == before["platform.fill_deliveries"]
    )

    store = delivery_store(research, case.chain)
    binding = store.status(case.delivery_id)["binding"]
    command = binding["command"]
    forged_cases: list[dict[str, Any]] = [
        {**command, "portfolio_run_id": str(uuid4())},
        {
            **command,
            "approval_path": "AUTO" if command["approval_path"] == "HUMAN" else "HUMAN",
        },
        {**command, "expected_version": command["expected_version"] + 1},
    ]
    with research.engine.begin() as connection:
        for forged in forged_cases:
            with pytest.raises((ValueError, IntegrityError, NoResultFound)):
                case.chain.accounting.reconcile_fill(connection, forged)
        with pytest.raises(ValueError):
            # The policy binding is a closed literal: a different Policy cannot even be typed.
            case.chain.accounting.reconcile_fill(
                connection, {**command, "accounting_policy": "portfolio.other@9"}
            )
    # No forged input produced a technical acknowledgement.
    assert (
        _counts(research.engine)["platform.fill_delivery_acks"]
        == before["platform.fill_delivery_acks"]
    )
    status = store.status(case.delivery_id)
    assert status["state"] == "PENDING"


# ------------------------------------------------------------------ unbooked State conflict


def _same_run_second_fill(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch, ledger: LedgerHarness
) -> tuple[FillHarness, dict[str, Any]]:
    """Produce a second legal Fill on the same Run and State 0, through the Owners.

    A second Plan on an already-planned Run is refused by PC&R's plan-head CAS
    (`Stale ExpectedBaseVersion Plan head`), so the second chain is built while
    temporarily wrapping the harness's own ``PlanHarness.command``: the wrapper
    re-points the *formally constructed* command at the same Run and expected
    plan_version=1, then publishes it through the real Plan/Approval/Execution
    Runtime. No Owner result is mocked and no SQL is bypassed; the Owner still
    decides whether that base version is acceptable.
    """
    from tests.test_pcr_integration import Harness as PlanHarness

    run_ref = ledger.v0["state_ref"]
    original = PlanHarness.command
    accepted: list[str] = []

    def wrapped(self: Any, direction: str = "BUY") -> Any:
        command, version = original(self, direction)
        command["state_ref"] = run_ref
        command["expected_base_version"] = {
            "portfolio_state_version": 0,
            "plan_version": 1,
        }
        accepted.append(command["plan_id"])
        return command, version

    monkeypatch.setattr(PlanHarness, "command", wrapped)
    try:
        second = FillHarness(research, monkeypatch, portfolio_ref=run_ref, path=ledger.path)
    finally:
        monkeypatch.setattr(PlanHarness, "command", original)
    assert accepted, "the second formal Plan command must have been constructed"
    second.clock(second.target + timedelta(seconds=3))
    result = second.finish(second.command(second.publish_source()))
    assert result["outcome"] == "FILLED" and result["fill_count"] == 1
    assert result["fill"]["state_ref"] == run_ref
    return second, result


def test_unbooked_state_conflict_keeps_delivery_pending(
    research: ResearchHarness, delivery_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real unbooked State conflict must block, not be papered over by a new base."""
    ledger = LedgerHarness(research, monkeypatch, "AUTO")
    fill_a = ledger.fill()
    _second, fill_b = _same_run_second_fill(research, monkeypatch, ledger)
    assert fill_a["fill"]["state_ref"] == ledger.v0["state_ref"]
    assert fill_b["fill"]["state_ref"] == ledger.v0["state_ref"]

    event_a = str(fill_a["completion_id"])
    delivery_a = identity(event_a)

    admitted, _ = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=ledger.h.clock.now(),
        event_id=event_a,
        label="conflict-intake-a",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    before = _counts(research.engine)
    frozen = ledger_delivery_store(research, ledger).status(delivery_a)
    assert frozen["state"] == "PENDING"
    expected_version = frozen["binding"]["command"]["expected_version"]
    assert expected_version == 0

    # A real, legal Owner booking of Fill B advances the Run to V1 first.
    booked = ledger.finish(
        ledger_command(
            ledger.identity, "AUTO", fill=fill_b["execution_ref"], kind="BOOK_FILL", version=0
        )
    )
    assert booked["state_ref"]["version"] == 1
    after_book = _counts(research.engine)
    fill_b_id = str(fill_b["execution_ref"]["object_id"])
    fill_a_id = str(fill_a["execution_ref"]["object_id"])
    assert _receipt(research.engine, ledger.identity, fill_b_id) == 1
    assert _receipt(research.engine, ledger.identity, fill_a_id) == 0

    # Delivery A keeps being refused on its original frozen expected version.
    # The first attempt reaches Owner publication and fails the State CAS with
    # `WorkflowConflict`; later attempts fail the same Owner validation during
    # recovery, leave the Run blocked and return `PENDING`. Both are refusals:
    # no acknowledgement, no receipt, no second economic event.
    outcomes: list[str] = []
    for attempt in range(3):
        ran, ran_receipt = _worker(
            delivery_env,
            operation="ADVANCE",
            mode="NORMAL",
            now=ledger.h.clock.now() + timedelta(seconds=attempt + 1),
            delivery_id=delivery_a,
            label=f"conflict-advance-a-{attempt}",
        )
        if ran.returncode == 0:
            assert ran_receipt is not None, ran.stdout
            status_after = ran_receipt["result"]["status"]
            assert status_after["state"] == "PENDING"
            assert status_after["receipt"] is None
            outcomes.append("PENDING")
        else:
            assert ran.returncode == 1, ran.stderr + ran.stdout
            assert ran_receipt is None, ran.stdout
            failure = json.loads(ran.stdout.strip().splitlines()[-1])
            assert failure["failure_category"] == "T17C_WORKER_FAILED"
            outcomes.append(str(failure["error_type"]))
    # The Owner's State CAS rejection is observed at least once, and no attempt
    # ever produced an acknowledgement.
    assert "WorkflowConflict" in outcomes, outcomes
    assert "ACKED" not in outcomes, outcomes

    with research.engine.connect() as connection:
        attempt_states = connection.scalars(
            text(
                "SELECT a.state FROM workflow.attempts a JOIN workflow.requests q "
                "ON q.id=a.request_id JOIN workflow.runs r ON r.id=q.run_id "
                "WHERE r.intake_key=:key ORDER BY a.ordinal"
            ),
            {"key": f"fill-delivery:{delivery_a}"},
        ).all()
        head = connection.scalar(
            text("SELECT version FROM portfolio.accounting_heads WHERE run_id=:id"),
            {"id": ledger.identity},
        )
        fill_a_events = connection.scalar(
            text(
                "SELECT count(*) FROM portfolio.accounting_events "
                "WHERE run_id=:id AND content->'fill_ref'->>'object_id'=:fill"
            ),
            {"id": ledger.identity, "fill": fill_a_id},
        )
    # Repeated attempts may retry, but they never publish and never advance the
    # head past the run that was legally booked first.
    assert head == 1
    assert fill_a_events == 0
    assert all(state != "SUCCEEDED" for state in attempt_states)

    final = _counts(research.engine)
    # The frozen binding was never refreshed to the advanced head.
    unchanged = ledger_delivery_store(research, ledger).status(delivery_a)
    assert unchanged["state"] == "PENDING"
    assert unchanged["binding"]["command"]["expected_version"] == expected_version == 0
    assert unchanged["receipt"] is None
    assert final["platform.fill_delivery_acks"] == before["platform.fill_delivery_acks"]
    assert _receipt(research.engine, ledger.identity, fill_a_id) == 0
    # No second economic event was created by the refused delivery.
    assert final["portfolio.accounting_events"] == after_book["portfolio.accounting_events"]
    assert _accounting_events(research.engine, ledger.identity) == 1


def test_unregistered_shared_genesis_fill_intake_is_refused(
    research: ResearchHarness, delivery_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A legal Fill whose Run was never enrolled for accounting stays out of delivery.

    ``FillHarness`` publishes through the real Execution Owner but its Run only
    exists as the legacy shared-Genesis ``portfolio.runs`` row; it is not a T16
    enrolled Run. Delivery must refuse it at intake and never migrate it.
    """
    legacy = FillHarness(research, monkeypatch)
    legacy.clock(legacy.target + timedelta(seconds=3))
    legacy_fill = legacy.finish(legacy.command(legacy.publish_source()))
    assert legacy_fill["outcome"] == "FILLED" and legacy_fill["fill_count"] == 1
    legacy_run = legacy_fill["fill"]["state_ref"]["object_id"]
    event = str(legacy_fill["completion_id"])
    before = _counts(research.engine)

    with research.engine.connect() as connection:
        is_enrolled = connection.scalar(
            text("SELECT id FROM portfolio.accounting_runs WHERE id=:id"), {"id": legacy_run}
        )
    assert is_enrolled is None, "the legacy Run must not be enrolled for accounting"

    refused, receipt = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=datetime.now(UTC),
        event_id=event,
        label="legacy-intake",
    )
    assert refused.returncode == 1, refused.stderr + refused.stdout
    assert receipt is None
    after = _counts(research.engine)
    assert after["platform.fill_deliveries"] == before["platform.fill_deliveries"]
    assert after["portfolio.accounting_events"] == before["portfolio.accounting_events"]
    assert after["portfolio.accounting_receipts"] == before["portfolio.accounting_receipts"]
    assert after["portfolio.accounting_runs"] == before["portfolio.accounting_runs"]

    # The exact refusal comes from the Owner's own enrollment rule.
    with research.engine.connect() as connection:
        source = legacy.fills.read_event(connection, event)
    probe = AccountingStore(
        research.engine,
        "TEST",
        legacy.fills,
        legacy.pcr.market,
        research.redactor,
        PortfolioStore(research.engine, "TEST"),
        legacy.pcr.cap,
    )
    with research.engine.begin() as connection:
        with pytest.raises(NoResultFound):
            probe.delivery_command(connection, source["execution_ref"], str(uuid4()))


# --------------------------------------------------------------------------- history and rebuild


def test_historical_ack_survives_expiry_and_rebuild_matches_online_state(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    admitted, _ = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="history-intake",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    acked_process, acked_receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="NORMAL",
        now=case.now + timedelta(seconds=1),
        delivery_id=case.delivery_id,
        label="history-advance",
    )
    assert acked_process.returncode == 0, acked_process.stderr + acked_process.stdout
    assert acked_receipt is not None
    acked = acked_receipt["result"]["status"]
    assert acked["state"] == "ACKED"
    before = _counts(research.engine)

    later = case.chain.cutoff + timedelta(hours=1)
    expired_process, expired_receipt = _worker(
        delivery_env,
        operation="STATUS",
        mode="NORMAL",
        now=later,
        delivery_id=case.delivery_id,
        label="history-expired-status",
    )
    assert expired_process.returncode == 0, expired_process.stderr + expired_process.stdout
    assert expired_receipt is not None
    historical = expired_receipt["result"]["status"]
    assert historical["state"] == "ACKED"
    assert historical["receipt"] == acked["receipt"]
    assert _counts(research.engine) == before

    accounting_run = acked["receipt"]["workflow_run_id"]
    _, rebuild = _cli(
        delivery_env,
        "portfolio-accounting-rebuild",
        "--run-id",
        accounting_run,
        label="history-rebuild",
        expected=0,
    )
    assert rebuild is not None
    assert rebuild["workflow"]["state"] == "SUCCEEDED"
    assert rebuild["accounting"] == [acked["receipt"]]
    assert case.chain.accounting.result(case.delivery_id) == acked["receipt"]
    assert _counts(research.engine) == before


def test_legal_fill_first_booked_after_authorization_expiry(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    """A legal, still unbooked Fill is booked and acked for the first time after expiry.

    The frozen contract keeps legal history reconcilable while granting no new
    execution right: Portfolio authenticates the already published Fill, not
    today's Authorization eligibility.
    """
    admitted, _ = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="late-intake",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    before = _counts(research.engine)
    assert _receipt(research.engine, case.chain.identity, case.fill_id) == 0
    assert _accounting_events(research.engine, case.chain.identity) == 0

    expired_at = case.chain.cutoff + timedelta(hours=1)
    assert expired_at > datetime.fromisoformat(case.chain.auth["expires_at"])

    process, receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="NORMAL",
        now=expired_at,
        delivery_id=case.delivery_id,
        label="late-advance",
    )
    assert process.returncode == 0, process.stderr + process.stdout
    assert receipt is not None
    status = receipt["result"]["status"]
    assert status["state"] == "ACKED"
    assert status["receipt"] is not None
    assert status["receipt"]["command_ref"]["object_id"] == case.delivery_id

    after = _counts(research.engine)
    # Exactly one first-time economic effect and one acknowledgement.
    assert _delta(before, after, "portfolio.accounting_events") == 1
    assert _delta(before, after, "portfolio.accounting_receipts") == 1
    assert _delta(before, after, "platform.fill_delivery_acks") == 1
    assert _accounting_events(research.engine, case.chain.identity) == 1
    assert _receipt(research.engine, case.chain.identity, case.fill_id) == 1

    # A later repeat is still the same single effect, not a second one.
    repeat_process, repeat_receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="NORMAL",
        now=expired_at + timedelta(hours=1),
        delivery_id=case.delivery_id,
        label="late-advance-repeat",
    )
    assert repeat_process.returncode == 0, repeat_process.stderr + repeat_process.stdout
    assert repeat_receipt is not None
    assert repeat_receipt["result"]["status"] == status
    assert _counts(research.engine) == after


def test_ack_crash_after_commit_is_idempotent_on_restart(
    research: ResearchHarness, delivery_env: dict[str, str], case: Case
) -> None:
    """A hard exit right after the technical ack commit must not duplicate anything."""
    admitted, _ = _worker(
        delivery_env,
        operation="INTAKE",
        mode="NORMAL",
        now=case.now,
        event_id=case.event_id,
        label="ack-intake",
    )
    assert admitted.returncode == 0, admitted.stderr + admitted.stdout
    before = _counts(research.engine)

    crashed, crash_receipt = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="ACK",
        now=case.now + timedelta(seconds=1),
        delivery_id=case.delivery_id,
        label="ack-crash",
    )
    assert crashed.returncode == 17, crashed.stderr + crashed.stdout
    assert crash_receipt is not None
    assert crash_receipt["boundary"] == "ack_returned"
    assert crash_receipt["result"]["status"]["state"] == "ACKED"
    acked = crash_receipt["result"]["status"]
    after_crash = _counts(research.engine)
    assert _delta(before, after_crash, "platform.fill_delivery_acks") == 1
    assert _delta(before, after_crash, "portfolio.accounting_events") == 1

    for seconds in (2, 3):
        restarted, restarted_receipt = _worker(
            delivery_env,
            operation="ADVANCE",
            mode="NORMAL",
            now=case.now + timedelta(seconds=seconds),
            delivery_id=case.delivery_id,
            label=f"ack-restart-{seconds}",
        )
        assert restarted.returncode == 0, restarted.stderr + restarted.stdout
        assert restarted_receipt is not None
        status = restarted_receipt["result"]["status"]
        assert status["state"] == "ACKED"
        assert status["receipt"] == acked["receipt"]
    # The committed ack and its single economic effect were never re-created.
    assert _counts(research.engine) == after_crash


def test_human_auto_shadow_isolation_and_v0_basis(
    research: ResearchHarness, delivery_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    receipts: dict[str, dict[str, Any]] = {}
    for path in ("HUMAN", "AUTO"):
        current = make_case(research, monkeypatch, path)
        assert current.chain.v0["state_ref"]["version"] == 0
        assert current.chain.pcr.portfolio.result(current.chain.v0["state_ref"]) == (
            current.chain.v0
        )
        process, receipt = _worker(
            delivery_env,
            operation="INTAKE",
            mode="NORMAL",
            now=current.now,
            event_id=current.event_id,
            label=f"isolation-intake-{path}",
        )
        assert process.returncode == 0, process.stderr + process.stdout
        assert receipt is not None
        binding = receipt["result"]["status"]["binding"]
        assert binding["command"]["approval_path"] == path
        fill = binding["source"]["fill_result"]["fill"]
        assert fill["mode"] == {
            "environment": "TEST",
            "portfolio_mode": "SHADOW",
            "approval_path": path,
        }
        advanced, advanced_receipt = _worker(
            delivery_env,
            operation="ADVANCE",
            mode="NORMAL",
            now=current.now + timedelta(seconds=1),
            delivery_id=current.delivery_id,
            label=f"isolation-advance-{path}",
        )
        assert advanced.returncode == 0, advanced.stderr + advanced.stdout
        assert advanced_receipt is not None
        status = advanced_receipt["result"]["status"]
        assert status["state"] == "ACKED"
        assert status["binding"]["command"]["approval_path"] == path
        assert status["receipt"]["state_ref"]["version"] == 1
        assert _accounting_events(research.engine, current.chain.identity) == 1
        receipts[path] = status
    assert (
        receipts["HUMAN"]["receipt"]["state_ref"]["object_id"]
        != (receipts["AUTO"]["receipt"]["state_ref"]["object_id"])
    )
    assert receipts["HUMAN"]["delivery_id"] != receipts["AUTO"]["delivery_id"]


# --------------------------------------------------------------------------- CLI


def test_cli_submit_status_and_bounded_resume(
    research: ResearchHarness, delivery_env: dict[str, str], cli_case: Case
) -> None:
    case = cli_case
    # A real-clock CLI process must not read facts before the Market Owner
    # declared them available; wait for that stamped instant instead of
    # backdating data or injecting a clock.
    await_calendar_available(case)
    budgets = (
        "--max-attempts",
        "3",
        "--elapsed-seconds",
        "600",
        "--lease-seconds",
        "30",
        "--backoff-seconds",
        "0",
    )
    _, submitted = _cli(
        delivery_env,
        "fill-delivery-submit",
        "--event-id",
        case.event_id,
        *budgets,
        label="cli-submit",
        expected=2,
    )
    assert submitted is not None
    assert submitted["state"] == "PENDING"
    assert submitted["delivery_id"] == case.delivery_id
    assert submitted["binding"]["event_id"] == case.event_id

    _, status = _cli(
        delivery_env,
        "fill-delivery-status",
        "--delivery-id",
        case.delivery_id,
        label="cli-status",
        expected=2,
    )
    assert status is not None
    assert status["state"] == "PENDING"
    assert status["binding"] == submitted["binding"]

    # A real worker commits the economic publication first; the CLI then resumes
    # the original bounded request and may only record the technical ack.
    crashed, _ = _worker(
        delivery_env,
        operation="ADVANCE",
        mode="COMMITTED",
        now=case.now,
        delivery_id=case.delivery_id,
        label="cli-committed",
    )
    assert crashed.returncode == 17, crashed.stderr + crashed.stdout

    _, resumed = _cli(
        delivery_env,
        "fill-delivery-resume",
        "--delivery-id",
        case.delivery_id,
        "--limit",
        "1",
        label="cli-resume",
        expected=0,
    )
    assert resumed is not None
    assert resumed["state"] == "ACKED"
    assert resumed["binding"] == submitted["binding"]
    assert resumed["receipt"]["command_ref"]["object_id"] == case.delivery_id

    _, final = _cli(
        delivery_env,
        "fill-delivery-status",
        "--delivery-id",
        case.delivery_id,
        label="cli-status-final",
        expected=0,
    )
    assert final is not None
    assert final["state"] == "ACKED"
    assert final["receipt"] == resumed["receipt"]

    deliveries = _counts(research.engine)["platform.fill_deliveries"]
    _, error = _cli(
        delivery_env,
        "fill-delivery-submit",
        "--event-id",
        str(uuid4()),
        *budgets,
        label="cli-unknown",
        expected=1,
    )
    assert error is not None
    assert error["failure_category"] == "FILL_DELIVERY_FAILED"
    assert error["error_type"] == "ValueError"
    assert error["delivery_id"] is None

    _, resume_error = _cli(
        delivery_env,
        "fill-delivery-resume",
        "--delivery-id",
        str(uuid4()),
        "--limit",
        "1",
        label="cli-resume-error",
        expected=1,
    )
    assert resume_error is not None
    assert resume_error["failure_category"] == "FILL_DELIVERY_FAILED"
    assert _counts(research.engine)["platform.fill_deliveries"] == deliveries
