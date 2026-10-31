"""T17 new evidence: real Owner BUYs, hard exits, fresh process recovery.

The Owner chain gets a dedicated TEST-only cluster beneath explicit RUNNER_TEMP.
T03's shared database contains a different PDF for the same immutable identity.
"""

import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.t17_process_support import OPERATIONS, stable_digest
from tests.test_market_integration import migrate, private
from tests.test_nonzero_replanning_integration import Chain
from tests.test_portfolio_ledger_integration import command as accounting_command
from tests.test_research_integration import BUDGET, ResearchHarness
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.portfolio.ledger.infrastructure import read_state
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def owner_env() -> Iterator[dict[str, str]]:
    assert os.environ.get("RUNNER_TEMP"), "Explicit task runtime required"
    parent = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    # Retain each run; never clear a database or overwrite an earlier source.
    root = parent / ("t17-owner-" + str(uuid4()))
    default = (
        Path.home() / ".local/share/tradingsystem-t01/binaries/pgsql/bin"
        if os.name == "nt"
        else Path("/usr/lib/postgresql/18/bin")
    )
    bin_dir = Path(os.environ.get("TS_T05_PG_BIN", str(default)))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    private(
        [
            sys.executable,
            "scripts/provision_postgres.py",
            "--bin-dir",
            str(bin_dir),
            "--root",
            str(root),
            "--port",
            str(port),
            "--test-only",
        ],
        dict(os.environ),
    )
    injected = dict(line.split("=", 1) for line in (root / ".test.env").read_text().splitlines())
    env = {**os.environ, **injected}
    try:
        migrate(env)
        yield env
    finally:
        executable = "pg_ctl.exe" if os.name == "nt" else "pg_ctl"
        private(
            [str(bin_dir / executable), "-D", str(root / "cluster"), "-m", "fast", "-w", "stop"],
            env,
        )


@pytest.fixture
def owner(owner_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[ResearchHarness]:
    for key, value in owner_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    settings = load_settings()
    assert settings.environment.value == "TEST"
    assert os.environ.get("RUNNER_TEMP"), "Explicit task runtime required"
    engine = open_engine(settings, EnvironmentSecrets())
    try:
        yield ResearchHarness(engine, LocalCAS(settings.storage_path / "objects"))
    finally:
        engine.dispose()


def process(operation: str, mode: str, run: str, now: datetime) -> dict[str, Any]:
    root = Path(os.environ["RUNNER_TEMP"]).resolve()
    evidence = root / "t17-process-evidence"
    evidence.mkdir(exist_ok=True)
    identity = str(uuid4())
    receipt = evidence / f"{identity}-{operation}-{mode}-receipt.json"
    packet = evidence / f"{identity}-packet.json"
    packet.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "operation": operation,
                "mode": mode,
                "run_id": run,
                "now": now.isoformat(),
                "receipt_path": str(receipt),
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "tests.t17_crash_worker", "--packet", str(packet)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    # The worker prints fixed diagnostic categories only. Preserve every run.
    (evidence / f"{identity}-process.json").write_text(
        json.dumps(
            {
                "exit": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "packet": str(packet),
            }
        ),
        encoding="utf-8",
    )
    expected = 17 if mode in {"CLAIM", "PRECOMMIT", "COMMITTED"} else 0
    assert result.returncode == expected, (mode, result.returncode, result.stdout)
    value: dict[str, Any] = json.loads(receipt.read_text(encoding="utf-8"))
    assert value["pid"] != os.getpid()
    assert value["run_id"] == run and value["operation"] == operation
    return value


def economic(value: dict[str, Any]) -> dict[str, Any]:
    return {
        table: summary
        for table, summary in value["snapshot"]["tables"].items()
        if not table.startswith("workflow.")
    }


def frozen(h: ResearchHarness, run: str) -> str:
    with h.engine.connect() as c:
        rows = (
            c.execute(
                text(
                    "SELECT id,operation,completion_id,specification FROM workflow.requests "
                    "WHERE run_id=:id ORDER BY step"
                ),
                {"id": run},
            )
            .mappings()
            .all()
        )
        return stable_digest([dict(row) for row in rows])


def crash_recover(
    h: ResearchHarness,
    capability: Any,
    operation: str,
    command: dict[str, Any],
    now: datetime,
    mode: str,
) -> tuple[str, dict[str, Any]]:
    spec = OPERATIONS[operation]
    runtime = PostgresRuntime(
        h.engine,
        "TEST",
        definitions=frozenset({spec.definition}),
        capabilities={spec.runtime_operation: capability},
        fixed_test_time=True,
    )
    run = runtime.admit_operation(
        str(uuid4()), spec.definition, spec.runtime_operation, command, BUDGET, now
    )
    original = frozen(h, run)
    before = process(operation, "SNAPSHOT", run, now)
    crash = process(operation, mode, run, now)
    if mode == "PRECOMMIT":
        assert crash["boundary_reached"] is True
        assert crash["snapshot"]["visibility"] == "IN_TRANSACTION"
    else:
        assert crash["published"] is True
    after_exit = process(operation, "SNAPSHOT", run, now)
    if mode == "PRECOMMIT":
        assert economic(before) == economic(after_exit), "Hard exit must roll back every fact"
        assert economic(crash) != economic(after_exit), "Fault must be after actual business writes"
    else:
        assert economic(before) != economic(after_exit)
        assert economic(crash) == economic(after_exit)
    restarted = process(operation, "RESUME", run, now + timedelta(seconds=31))
    if mode == "PRECOMMIT":
        # Existing Runtime persists confirmed absence / timeout first. The next
        # bounded startup tick promotes the durable retry; do not hide that state.
        assert restarted["status"]["requests"][0]["state"] == "RETRYABLE_FAILURE"
        assert economic(restarted) == economic(after_exit)
        restarted = process(operation, "RESUME", run, now + timedelta(seconds=32))
    assert restarted["status"]["state"] == "SUCCEEDED"
    assert frozen(h, run) == original, "Recovery must retain exact Request and frozen refs"
    if mode == "COMMITTED":
        assert economic(restarted) == economic(after_exit)
        assert restarted["claim"] is None, "Committed publication must only reconcile"
    else:
        assert restarted["claim"]["request_id"] == crash["claim"]["request_id"]
        assert restarted["claim"]["attempt_id"] != crash["claim"]["attempt_id"]
    repeated = process(operation, "RESUME", run, now + timedelta(seconds=33))
    assert repeated["status"]["state"] == "SUCCEEDED"
    assert economic(repeated) == economic(restarted), "Restart cannot duplicate business effects"
    return run, restarted


@pytest.mark.parametrize("path", ["HUMAN", "AUTO"])
def test_owner_two_buys_hard_exit_v2_rebuild(
    owner: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    h = Chain(owner, monkeypatch, path)
    initial = h.v0
    fills = []
    for version, fill_mode, book_mode in (
        (0, "PRECOMMIT", "COMMITTED"),
        (1, "COMMITTED", "PRECOMMIT"),
    ):
        plan = h.new_plan(version, version)
        h.approve()
        assert h.auth["state_ref"]["version"] == version
        assert h.auth["approval_path"] == path
        ref = h.publish_source()
        h.now = h.target + timedelta(seconds=3)
        h.clock(h.now)
        cmd = {**h.command(ref), "contract_version": "execution.target-opening-fill@2"}
        crash_recover(owner, h.fills, "FILL", cmd, h.now, fill_mode)
        fill = h.fills.result(cmd["execution_id"])
        assert fill["fill_count"] == 1
        assert fill["fill"]["authorization_ref"] == h.auth["authorization_ref"]
        fills.append(fill)
        h.now += timedelta(seconds=40)
        h.clock(h.now)
        book = accounting_command(
            h.identity, path, fill=fill["execution_ref"], kind="BOOK_FILL", version=version
        )
        crash_recover(owner, h.accounting, "ACCOUNTING", book, h.now, book_mode)
        state = h.accounting.result(book["command_id"])["state"]
        assert state["state_ref"]["version"] == version + 1
        with owner.engine.begin() as c:
            # The existing Owner read rebuilds from the entire original Ledger
            # and compares the stored State; it does not grant new execution rights.
            assert read_state(c, state["state_ref"]) == state
        assert h.pcr.portfolio.result(initial["state_ref"]) == initial
        assert h.pcr.cap.result(plan["plan_ref"])["plan_ref"] == plan["plan_ref"]
    with owner.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM portfolio.accounting_receipts WHERE run_id=:id"),
                {"id": h.identity},
            )
            == 2
        )
    assert fills[0]["execution_ref"] != fills[1]["execution_ref"]


@pytest.mark.parametrize("invalidation", ["EXPIRED", "REVOKED"])
@pytest.mark.parametrize("mode", ["PRECOMMIT", "COMMITTED"])
def test_restart_invalid_authority_cannot_create_effect_but_history_reconciles(
    owner: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    invalidation: str,
    mode: str,
) -> None:
    h = Chain(owner, monkeypatch, "AUTO")
    h.new_plan(0, 0)
    h.approve()
    source = h.publish_source()
    h.now = h.target + timedelta(seconds=3)
    h.clock(h.now)
    cmd = {**h.command(source), "contract_version": "execution.target-opening-fill@2"}
    spec = OPERATIONS["FILL"]
    runtime = PostgresRuntime(
        owner.engine,
        "TEST",
        definitions=frozenset({spec.definition}),
        capabilities={spec.runtime_operation: h.fills},
        fixed_test_time=True,
    )
    run = runtime.admit_operation(
        str(uuid4()), spec.definition, spec.runtime_operation, cmd, BUDGET, h.now
    )
    original = frozen(owner, run)
    before = process("FILL", "SNAPSHOT", run, h.now)
    crashed = process("FILL", mode, run, h.now)
    assert crashed.get("boundary_reached", crashed.get("published")) is True
    after_exit = process("FILL", "SNAPSHOT", run, h.now)
    if invalidation == "REVOKED":
        h.approvals.revoke(h.ac["decision_id"], str(uuid4()), "SYNTHETIC T17 crash interval")
        restarted_at = h.now + timedelta(seconds=31)
    else:
        # Authorization excludes its cutoff; price freshness includes age=300s.
        # Both independent startup ticks use this explicit TEST instant. Existing
        # BUDGET has zero backoff, so retry_at <= now permits the second tick.
        restarted_at = h.cutoff
        assert h.now < h.cutoff == restarted_at
        assert restarted_at - h.target == timedelta(seconds=300)
    resumed = process("FILL", "RESUME", run, restarted_at)
    assert frozen(owner, run) == original
    assert economic(resumed) == economic(after_exit)
    if mode == "COMMITTED":
        assert resumed["status"]["state"] == "SUCCEEDED"
        assert resumed["claim"] is None
        assert h.fills.result(cmd["execution_id"])["fill_count"] == 1
    else:
        if resumed["status"]["blocked_reason"] is None:
            assert resumed["status"]["requests"][0]["state"] == "RETRYABLE_FAILURE"
            resumed = process("FILL", "RESUME", run, restarted_at)
        assert resumed["status"]["state"] == "SUCCEEDED"
        refusal = h.fills.result(cmd["execution_id"])
        # Workflow completion may correctly publish a refusal. It must never
        # be reported as successful execution or consuming the authorization.
        assert refusal["outcome"] == "REJECTED"
        assert refusal["execution_success"] is False
        assert refusal["authorization_consumed"] is False
        assert refusal["fill_count"] == 0 and refusal["fill"] is None
        expected_reasons = ["AUTHORIZATION_CURRENT_CHECK_REJECTED"]
        if invalidation == "EXPIRED":
            expected_reasons.append("AUTHORIZATION_OUTSIDE_EXCLUSIVE_WINDOW")
        assert refusal["reasons"] == expected_reasons
        for table, summary in economic(before).items():
            if table not in {"execution.fill_results", "execution.fill_outbox"}:
                assert economic(resumed)[table] == summary
        with owner.engine.connect() as c:
            assert (
                c.scalar(
                    text("SELECT count(*) FROM execution.fills WHERE id=:id"),
                    {"id": cmd["execution_id"]},
                )
                == 0
            )


def test_committed_fill_recovers_after_owner_state_advance_without_new_authority(
    owner: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Chain(owner, monkeypatch, "AUTO")
    h.new_plan(0, 0)
    h.approve()
    source = h.publish_source()
    h.now = h.target + timedelta(seconds=3)
    h.clock(h.now)
    cmd = {**h.command(source), "contract_version": "execution.target-opening-fill@2"}
    spec = OPERATIONS["FILL"]
    runtime = PostgresRuntime(
        owner.engine,
        "TEST",
        definitions=frozenset({spec.definition}),
        capabilities={spec.runtime_operation: h.fills},
        fixed_test_time=True,
    )
    run = runtime.admit_operation(
        str(uuid4()), spec.definition, spec.runtime_operation, cmd, BUDGET, h.now
    )
    original = frozen(owner, run)
    process("FILL", "SNAPSHOT", run, h.now)
    committed = process("FILL", "COMMITTED", run, h.now)
    assert committed["published"] is True
    fill = h.fills.result(cmd["execution_id"])
    # State changes through its real Owner before the caller gets completion.
    v1 = h.book(fill, 0)["state"]
    after_booking = process("FILL", "SNAPSHOT", run, h.now)
    resumed = process("FILL", "RESUME", run, h.now + timedelta(seconds=31))
    assert resumed["status"]["state"] == "SUCCEEDED" and resumed["claim"] is None
    assert economic(resumed) == economic(after_booking)
    assert frozen(owner, run) == original
    with owner.engine.begin() as c:
        assert read_state(c, v1["state_ref"]) == v1
    # Historical reconciliation cannot authorize another economic execution.
    with owner.engine.begin() as c, pytest.raises(WorkflowConflict, match="advanced"):
        h.approvals.authorize(c, h.ac["decision_id"], cmd["expected"])
    new_cmd = {**cmd, "execution_id": str(uuid4())}
    new_run = runtime.admit_operation(
        str(uuid4()), spec.definition, spec.runtime_operation, new_cmd, BUDGET, h.now
    )
    new_result = process("FILL", "RESUME", new_run, h.now + timedelta(seconds=32))
    assert new_result["status"]["state"] == "SUCCEEDED"
    refusal = h.fills.result(new_cmd["execution_id"])
    assert refusal["outcome"] == "REJECTED" and refusal["fill_count"] == 0
    assert refusal["execution_success"] is False and refusal["authorization_consumed"] is False
    assert "AUTHORIZATION_CURRENT_CHECK_REJECTED" in refusal["reasons"]
