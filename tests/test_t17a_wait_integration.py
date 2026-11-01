"""Cross-process T17-A waits on one module-private PostgreSQL 18 TEST cluster."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text

from tests.private_process import require_private_result
from tests.t17a_support import SOURCE_ROOT, cluster
from tests.test_nonzero_replanning_integration import Chain
from tests.test_pcr_integration import Harness as PlanHarness
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.approval.contracts import DEFINITION as APPROVAL_DEFINITION
from trading_system.approval.contracts import OPERATION as APPROVAL_OPERATION
from trading_system.approval.wait.infrastructure import WaitStore
from trading_system.governance.approval.infrastructure import (
    ApprovalPolicyStore,
    ReplanningApprovalPolicyStore,
)
from trading_system.governance.approval_policy import METHOD as APPROVAL_METHOD
from trading_system.governance.approval_policy import ApprovalParameters
from trading_system.governance.target_approval_policy import (
    REPLANNING_METHOD,
    ReplanningApprovalParameters,
)
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.local_operator import local_principal
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def wait_env() -> Iterator[dict[str, str]]:
    with cluster("head") as environment:
        yield environment


@pytest.fixture
def research(
    wait_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> Iterator[ResearchHarness]:
    for key, value in wait_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    settings = load_settings()
    engine = open_engine(settings, EnvironmentSecrets())
    try:
        yield ResearchHarness(engine, LocalCAS(settings.storage_path / "objects"))
    finally:
        engine.dispose()


@dataclass(frozen=True)
class WaitCase:
    plans: PlanHarness
    approvals: ApprovalStore
    waits: WaitStore
    plan: dict[str, Any]
    plan_command: dict[str, Any]
    policy_version: str
    policy_ref: dict[str, Any]
    now: datetime
    command: dict[str, Any]


@dataclass(frozen=True)
class StartedWorker:
    process: subprocess.Popen[str]
    directory: Path
    result_path: Path
    label: str
    identity: str


def _evidence_dir(environment: dict[str, str]) -> Path:
    path = Path(environment["TS_STORAGE_ROOT"]).parent / "evidence"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _start_worker(
    environment: dict[str, str],
    operation: str,
    payload: dict[str, Any],
    now: datetime,
    *,
    fault: str = "NONE",
    label: str,
) -> StartedWorker:
    directory = _evidence_dir(environment)
    identity = str(uuid4())
    packet_path = directory / f"packet-{label}-{identity}.json"
    result_path = directory / f"result-{label}-{identity}.json"
    packet = {
        "operation": operation,
        "payload": payload,
        "now": now.isoformat(),
        "fault": fault,
        "result_path": str(result_path),
    }
    packet_path.write_text(json.dumps(packet, sort_keys=True), encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.t17a_wait_worker", "--packet", str(packet_path)],
        cwd=SOURCE_ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return StartedWorker(process, directory, result_path, label, identity)


def _finish_worker(
    started: StartedWorker,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
    stdout, stderr = started.process.communicate(timeout=180)
    completed = subprocess.CompletedProcess(
        started.process.args, started.process.returncode, stdout, stderr
    )
    (started.directory / f"stdout-{started.label}-{started.identity}.log").write_text(
        stdout, encoding="utf-8"
    )
    (started.directory / f"stderr-{started.label}-{started.identity}.log").write_text(
        stderr, encoding="utf-8"
    )
    receipt = (
        json.loads(started.result_path.read_text(encoding="utf-8"))
        if started.result_path.is_file()
        else None
    )
    return completed, receipt


def _worker(
    environment: dict[str, str],
    operation: str,
    payload: dict[str, Any],
    now: datetime,
    *,
    fault: str = "NONE",
    label: str,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
    return _finish_worker(
        _start_worker(environment, operation, payload, now, fault=fault, label=label)
    )


def _await_worker_hold(started: StartedWorker) -> Path:
    hold = started.result_path.with_name(started.result_path.name + ".hold")
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if hold.is_file():
            return started.result_path.with_name(started.result_path.name + ".release")
        if started.process.poll() is not None:
            process, _receipt = _finish_worker(started)
            pytest.fail(process.stderr + process.stdout)
        time.sleep(0.05)
    pytest.fail("Timed out waiting for the committed-closure hold marker")


def _cli(
    environment: dict[str, str],
    command: str,
    payload: dict[str, Any] | None,
    *arguments: str,
    label: str,
) -> dict[str, Any]:
    directory = _evidence_dir(environment)
    identity = str(uuid4())
    call = [
        sys.executable,
        "-c",
        "from trading_system.cli import main; raise SystemExit(main())",
        command,
    ]
    if payload is not None:
        command_path = directory / f"cli-command-{label}-{identity}.json"
        command_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        call.extend(("--command-file", str(command_path)))
    call.extend(arguments)
    process = subprocess.run(
        call,
        cwd=SOURCE_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    (directory / f"cli-stdout-{label}-{identity}.log").write_text(process.stdout, encoding="utf-8")
    (directory / f"cli-stderr-{label}-{identity}.log").write_text(process.stderr, encoding="utf-8")
    require_private_result(process)
    return cast(dict[str, Any], json.loads(process.stdout.strip().splitlines()[-1]))


def _dispose(case: WaitCase, choice: str) -> dict[str, Any]:
    return {
        "wait_id": case.command["wait_id"],
        "disposition": choice,
        "max_attempts": 3,
        "elapsed_seconds": 600,
        "lease_seconds": 30,
        "backoff_seconds": 0,
    }


def _counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            table: int(connection.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
            for table in (
                "approval.actions",
                "approval.decisions",
                "approval.envelopes",
                "approval.publications",
                "approval.outbox",
                "approval.wait_requests",
                "approval.wait_closures",
                "workflow.runs",
                "workflow.attempts",
            )
        }


def _assert_no_decision_or_envelope(engine: Engine, identity: str) -> None:
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.decisions WHERE id=:id"),
                {"id": identity},
            )
            == 0
        )
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.envelopes WHERE decision_id=:id"),
                {"id": identity},
            )
            == 0
        )


def _assert_dispose_refused(
    case: WaitCase, environment: dict[str, str], now: datetime, *, label: str
) -> None:
    before = _counts(case.waits.engine)
    process, receipt = _worker(
        environment,
        "DISPOSE",
        _dispose(case, "APPROVE"),
        now,
        label=label,
    )
    assert process.returncode == 1, process.stderr + process.stdout
    assert receipt is None
    after = _counts(case.waits.engine)
    for table in (
        "approval.decisions",
        "approval.envelopes",
        "approval.publications",
        "approval.outbox",
        "approval.wait_closures",
        "workflow.runs",
        "workflow.attempts",
    ):
        assert after[table] == before[table], table
    _assert_no_decision_or_envelope(case.waits.engine, case.command["wait_id"])


def _identity(decision: dict[str, Any]) -> dict[str, Any]:
    authorization = decision["authorization"]
    return {
        "decision_ref": decision["decision_ref"],
        "authorization_ref": None if authorization is None else authorization["authorization_ref"],
        "plan_ref": decision["plan_ref"],
        "action_ref": decision["action_ref"],
        "state_ref": decision["state_ref"],
        "policy_snapshot_ref": decision["policy"]["policy_snapshot_ref"],
        "request_id": decision["request_id"],
        "attempt_id": decision["attempt_id"],
        "completion_id": decision["completion_id"],
        "issued_at": decision["issued_at"],
    }


def _approval_store(research: ResearchHarness, plans: PlanHarness) -> ApprovalStore:
    return ApprovalStore(
        research.engine,
        research.cas,
        "TEST",
        plans.cap,
        ApprovalPolicyStore(research.engine, research.cas, "TEST", research.redactor),
        research.redactor,
    )


def _v1_case(research: ResearchHarness) -> WaitCase:
    plans = PlanHarness(research)
    plan_command, _ = plans.command()
    plan = plans.finish(plans.admit(plan_command))
    approvals = _approval_store(research, plans)
    policy_version = str(uuid4())
    policy_store = approvals.policies
    assert isinstance(policy_store, ApprovalPolicyStore)
    policy_store.register(
        policy_version,
        ApprovalParameters.model_validate(
            {
                "provenance": "SYNTHETIC_TEST",
                "declaration": "ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY",
                "local_principal": local_principal(),
                "auto_allowlist": (),
            }
        ),
        method=APPROVAL_METHOD,
        **ACTOR,
    )
    policy_store.approve_test(policy_version, **ACTOR)
    head = policy_store.head()
    assert head is not None
    policy_ref = policy_store.activate_test(
        policy_version, expected_generation=head.generation, **ACTOR
    )
    display_ref = approvals.displays.display(plan["plan_ref"], lambda _value: None)["display_ref"]
    now = datetime.now(UTC) + timedelta(minutes=2)
    command = {
        "contract_version": "approval.human-wait@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "wait_id": str(uuid4()),
        "path": "HUMAN",
        "approval_contract_version": "approval.decide@1",
        "plan_ref": plan["plan_ref"],
        "action_ref": plan["actions"][0]["action_ref"],
        "state_ref": plan["state_ref"],
        "policy_snapshot_ref": policy_ref,
        "display_ref": display_ref,
    }
    return WaitCase(
        plans,
        approvals,
        WaitStore(approvals),
        plan,
        plan_command,
        policy_version,
        policy_ref,
        now,
        command,
    )


def _v2_case(research: ResearchHarness, monkeypatch: pytest.MonkeyPatch) -> tuple[Chain, WaitCase]:
    chain = Chain(research, monkeypatch, "HUMAN")
    plan = chain.new_plan(0, 0)
    registry = ReplanningApprovalPolicyStore(
        research.engine, research.cas, "TEST", research.redactor
    )
    version = str(uuid4())
    parameters = ReplanningApprovalParameters.model_validate_json(
        json.dumps(
            {
                "provenance": "SYNTHETIC_TEST",
                "declaration": "ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY",
                "local_principal": local_principal(),
                "auto_allowlist": (),
                "authorization_model": "approval.replanning-opening-authorization@3",
                "calendar_ref": chain.calendar_ref,
                "timezone": "Asia/Shanghai",
                "opening_time": "09:30:00",
                "exclusive_cutoff_time": "09:35:00",
            }
        )
    )
    registry.register(version, parameters, method=REPLANNING_METHOD, **ACTOR)
    registry.approve_test(version, **ACTOR)
    head = registry.head()
    assert head is not None
    policy_ref = registry.activate_test(version, expected_generation=head.generation, **ACTOR)
    display_ref = chain.approvals.displays.display(plan["plan_ref"], lambda _value: None)[
        "display_ref"
    ]
    command = {
        "contract_version": "approval.human-wait@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "wait_id": str(uuid4()),
        "path": "HUMAN",
        "approval_contract_version": "approval.decide@2",
        "plan_ref": plan["plan_ref"],
        "action_ref": plan["actions"][0]["action_ref"],
        "state_ref": plan["state_ref"],
        "policy_snapshot_ref": policy_ref,
        "display_ref": display_ref,
    }
    case = WaitCase(
        chain.pcr,
        chain.approvals,
        WaitStore(chain.approvals),
        plan,
        chain.plan_command,
        version,
        policy_ref,
        chain.now,
        command,
    )
    return chain, case


def test_submit_hard_exit_new_process_waiting_without_approval_artifacts(
    research: ResearchHarness, wait_env: dict[str, str]
) -> None:
    case = _v1_case(research)
    before = _counts(research.engine)
    process, receipt = _worker(
        wait_env,
        "SUBMIT",
        case.command,
        case.now,
        fault="AFTER_ADMISSION",
        label="submit-crash",
    )
    assert process.returncode == 17, process.stderr + process.stdout
    assert receipt is not None and receipt["result"]["submission"] == "COMMITTED"
    after = _counts(research.engine)
    assert after["approval.wait_requests"] == before["approval.wait_requests"] + 1
    for table in (
        "approval.actions",
        "approval.decisions",
        "approval.envelopes",
        "approval.publications",
        "approval.outbox",
        "approval.wait_closures",
        "workflow.runs",
        "workflow.attempts",
    ):
        assert after[table] == before[table], table

    status_process, status_receipt = _worker(
        wait_env,
        "STATUS",
        {"wait_id": case.command["wait_id"]},
        case.now,
        label="submit-status",
    )
    assert status_process.returncode == 0, status_process.stderr + status_process.stdout
    assert status_receipt is not None
    result = status_receipt["result"]
    assert result["state"] == "WAITING"
    assert result["closure"] is None
    assert result["request"]["command"] == case.command
    assert result["request"]["frozen"]["plan_input"]["plan"]["plan_ref"] == case.plan["plan_ref"]
    assert (
        result["request"]["expires_at"] == result["request"]["frozen"]["plan_input"]["expires_at"]
    )
    assert _counts(research.engine) == after


def test_submit_and_cancel_identity_retries_and_content_conflicts(
    research: ResearchHarness, wait_env: dict[str, str]
) -> None:
    case = _v1_case(research)
    first_process, first = _worker(wait_env, "SUBMIT", case.command, case.now, label="submit-first")
    assert first_process.returncode == 0, first_process.stderr + first_process.stdout
    assert first is not None and first["result"]["wait_id"] == case.command["wait_id"]

    repeat_process, repeat = _worker(
        wait_env, "SUBMIT", case.command, case.now, label="submit-repeat"
    )
    assert repeat_process.returncode == 0, repeat_process.stderr + repeat_process.stdout
    assert repeat is not None
    assert repeat["result"]["request"] == first["result"]["request"]

    same_binding = {**case.command, "wait_id": str(uuid4())}
    binding_process, binding = _worker(
        wait_env, "SUBMIT", same_binding, case.now, label="submit-same-binding"
    )
    assert binding_process.returncode == 0, binding_process.stderr + binding_process.stdout
    assert binding is not None and binding["result"]["wait_id"] == case.command["wait_id"]

    conflict = {
        **case.command,
        "policy_snapshot_ref": {"object_id": str(uuid4()), "version": "1"},
    }
    conflict_process, conflict_receipt = _worker(
        wait_env, "SUBMIT", conflict, case.now, label="submit-conflict"
    )
    assert conflict_process.returncode == 1
    assert conflict_receipt is None

    cancellation = {
        "wait_id": case.command["wait_id"],
        "cancellation_id": str(uuid4()),
        "reason": "Explicit synthetic cancellation",
    }
    cancel_process, cancelled = _worker(
        wait_env, "CANCEL", cancellation, case.now, label="cancel-first"
    )
    assert cancel_process.returncode == 0, cancel_process.stderr + cancel_process.stdout
    assert cancelled is not None and cancelled["result"]["state"] == "CANCELLED"
    retry_process, retried = _worker(
        wait_env, "CANCEL", cancellation, case.now, label="cancel-retry"
    )
    assert retry_process.returncode == 0, retry_process.stderr + retry_process.stdout
    assert retried is not None and retried["result"] == cancelled["result"]
    changed_process, changed = _worker(
        wait_env,
        "CANCEL",
        {**cancellation, "cancellation_id": str(uuid4())},
        case.now,
        label="cancel-conflict",
    )
    assert changed_process.returncode == 1
    assert changed is None
    assert case.waits.status(case.command["wait_id"])["state"] == "CANCELLED"


def test_cli_cancel_retry_preserves_waiting_lifecycle(
    research: ResearchHarness,
    wait_env: dict[str, str],
) -> None:
    case = _v1_case(research)
    submitted = _cli(
        wait_env,
        "approval-wait-submit",
        case.command,
        label="cancel-submit",
    )
    assert submitted["state"] == "WAITING"
    cancel = {
        "wait_id": case.command["wait_id"],
        "cancellation_id": str(uuid4()),
        "reason": "Explicit synthetic CLI cancellation",
    }
    first = _cli(wait_env, "approval-wait-cancel", cancel, label="cancel")
    assert first["state"] == "CANCELLED"
    assert _cli(wait_env, "approval-wait-cancel", cancel, label="cancel-retry") == first
    assert (
        _cli(
            wait_env,
            "approval-wait-status",
            {"wait_id": case.command["wait_id"]},
            label="cancel-status",
        )
        == first
    )
    with research.engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM workflow.runs WHERE intake_key=:key"),
                {"key": "approval-wait:" + case.command["wait_id"]},
            )
            == 0
        )


def test_cli_submit_status_and_disposition_retry_conflict(
    research: ResearchHarness,
    wait_env: dict[str, str],
) -> None:
    case = _v1_case(research)
    submitted = _cli(
        wait_env,
        "approval-wait-submit",
        case.command,
        label="submit",
    )
    assert submitted["state"] == "WAITING"
    assert (
        _cli(
            wait_env,
            "approval-wait-submit",
            case.command,
            label="submit-retry",
        )
        == submitted
    )
    status = _cli(
        wait_env,
        "approval-wait-status",
        {"wait_id": case.command["wait_id"]},
        label="status",
    )
    assert status == submitted

    dispose = {
        "wait_id": case.command["wait_id"],
        "disposition": "APPROVE",
    }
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
    # The command-file DTO is exactly {wait_id, disposition}; original Workflow
    # budgets are explicit CLI flags and must not be smuggled into the DTO.
    admitted = _cli(
        wait_env,
        "approval-wait-dispose",
        dispose,
        *budgets,
        label="dispose",
    )
    assert admitted["state"] == "SUBMITTED"
    run_id = admitted["workflow_run_id"]
    # Identical disposition retries return the same original Run; changing the
    # already submitted choice cannot repurpose it.
    assert (
        _cli(
            wait_env,
            "approval-wait-dispose",
            dispose,
            *budgets,
            label="dispose-retry",
        )
        == admitted
    )
    directory = _evidence_dir(wait_env)
    conflicting_path = directory / f"cli-command-dispose-conflict-{uuid4()}.json"
    conflicting_path.write_text(json.dumps({**dispose, "disposition": "REJECT"}), encoding="utf-8")
    conflicting = subprocess.run(
        [
            sys.executable,
            "-c",
            "from trading_system.cli import main; raise SystemExit(main())",
            "approval-wait-dispose",
            "--command-file",
            str(conflicting_path),
            *budgets,
        ],
        cwd=SOURCE_ROOT,
        env=wait_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert conflicting.returncode == 1
    assert json.loads(conflicting.stdout.strip().splitlines()[-1]) == {
        "ok": False,
        "failure_category": "APPROVAL_COMMAND_FAILED",
    }
    resumed = _cli(
        wait_env,
        "approval-resume",
        None,
        "--run-id",
        run_id,
        "--limit",
        "1",
        label="resume",
    )
    assert resumed["state"] == "SUCCEEDED"
    assert resumed["artifacts"][0]["decision_ref"]["object_id"] == case.command["wait_id"]
    final = _cli(
        wait_env,
        "approval-wait-status",
        {"wait_id": case.command["wait_id"]},
        label="status-final",
    )
    assert final["state"] == "APPROVE"
    assert final["decision"]["authorization"] is not None
    audit = _cli(
        wait_env,
        "approval-audit",
        {"decision_ref": final["decision"]["decision_ref"]},
        label="audit-final",
    )
    assert audit["decision"] == final["decision"]
    assert audit["revocation"] is None

    # An approved wait no longer has a cancellable pending disposition.
    cancel_path = directory / f"cli-command-cancel-conflict-{uuid4()}.json"
    cancel_path.write_text(
        json.dumps(
            {
                "wait_id": case.command["wait_id"],
                "cancellation_id": str(uuid4()),
                "reason": "Must not erase the published authorization",
            }
        ),
        encoding="utf-8",
    )
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "from trading_system.cli import main; raise SystemExit(main())",
            "approval-wait-cancel",
            "--command-file",
            str(cancel_path),
        ],
        cwd=SOURCE_ROOT,
        env=wait_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert process.returncode == 1
    assert json.loads(process.stdout.strip().splitlines()[-1]) == {
        "ok": False,
        "failure_category": "APPROVAL_COMMAND_FAILED",
    }
    assert final == _cli(
        wait_env,
        "approval-wait-status",
        {"wait_id": case.command["wait_id"]},
        label="status-after-cancel-conflict",
    )


def test_wrong_os_principal_cannot_inspect_or_dispose_wait(
    research: ResearchHarness,
    wait_env: dict[str, str],
) -> None:
    case = _v1_case(research)
    submitted, receipt = _worker(wait_env, "SUBMIT", case.command, case.now, label="owner-submit")
    assert submitted.returncode == 0, submitted.stderr + submitted.stdout
    assert receipt is not None

    from trading_system.approval.wait import infrastructure

    with patch.object(infrastructure, "local_principal", lambda: "posix-uid:999999"):
        with pytest.raises(ValueError, match="original HUMAN"):
            case.waits.status(case.command["wait_id"])
        with pytest.raises(ValueError, match="original HUMAN"):
            case.waits.dispose(
                {
                    "wait_id": case.command["wait_id"],
                    "disposition": "APPROVE",
                },
                lambda _adapter, _command: str(uuid4()),
            )
        with pytest.raises(ValueError, match="original HUMAN"):
            case.waits.cancel(
                {
                    "wait_id": case.command["wait_id"],
                    "cancellation_id": str(uuid4()),
                    "reason": "WRONG principal must not cancel",
                }
            )

    status = case.waits.status(case.command["wait_id"])
    assert status["state"] == "WAITING"
    assert status["closure"] is None


@pytest.mark.parametrize(
    ("choice", "authorization", "terminal"),
    [("APPROVE", True, "APPROVE"), ("REJECT", False, "REJECT")],
)
def test_formal_approve_and_reject_restart_with_one_original_publication(
    research: ResearchHarness,
    wait_env: dict[str, str],
    choice: str,
    authorization: bool,
    terminal: str,
) -> None:
    case = _v1_case(research)
    submitted, submitted_receipt = _worker(
        wait_env, "SUBMIT", case.command, case.now, label=f"submit-{choice}"
    )
    assert submitted.returncode == 0, submitted.stderr + submitted.stdout
    assert submitted_receipt is not None and submitted_receipt["result"]["state"] == "WAITING"

    before = _counts(research.engine)
    dispose_process, dispose_receipt = _worker(
        wait_env,
        "DISPOSE",
        _dispose(case, choice),
        case.now,
        fault="AFTER_ADMISSION",
        label=f"dispose-{choice}",
    )
    assert dispose_process.returncode == 17, dispose_process.stderr + dispose_process.stdout
    assert dispose_receipt is not None
    assert dispose_receipt["result"]["admission"] == "COMMITTED"
    after_admission = _counts(research.engine)
    assert after_admission["workflow.runs"] == before["workflow.runs"] + 1
    assert after_admission["workflow.attempts"] == before["workflow.attempts"]
    assert after_admission["approval.wait_closures"] == before["approval.wait_closures"] + 1
    assert after_admission["approval.decisions"] == before["approval.decisions"]

    run_id = case.waits.status(case.command["wait_id"])["workflow_run_id"]
    restart_time = case.now + timedelta(seconds=1)
    resume_process, resume_receipt = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        restart_time,
        fault="AFTER_PUBLICATION",
        label=f"resume-publication-{choice}",
    )
    assert resume_process.returncode == 17, resume_process.stderr + resume_process.stdout
    assert (
        resume_receipt is not None
        and resume_receipt["result"]["published"] == (case.command["wait_id"])
    )
    assert resume_receipt["result"]["completed"] is False

    reconcile_process, reconcile_receipt = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        restart_time + timedelta(seconds=1),
        label=f"resume-reconcile-{choice}",
    )
    assert reconcile_process.returncode == 0, reconcile_process.stderr + reconcile_process.stdout
    assert reconcile_receipt is not None
    assert reconcile_receipt["result"]["state"] == "SUCCEEDED"
    status = case.waits.status(case.command["wait_id"])
    assert status["state"] == terminal
    assert status["workflow_run_id"] == run_id
    assert ("decision" in status) is True
    assert status["decision"]["disposition"] == choice
    assert (status["decision"]["authorization"] is not None) is authorization
    published = status["decision"]
    original_identity = _identity(published)
    counts = _counts(research.engine)
    assert counts["approval.decisions"] == before["approval.decisions"] + 1
    assert counts["approval.envelopes"] == before["approval.envelopes"] + int(authorization)
    assert counts["approval.publications"] == before["approval.publications"] + 1
    assert counts["approval.outbox"] == before["approval.outbox"] + 1
    assert counts["workflow.attempts"] == before["workflow.attempts"] + 1

    # A later cancel is not a fifth disposition and cannot erase publication.
    cancel = {
        "wait_id": case.command["wait_id"],
        "cancellation_id": str(uuid4()),
        "reason": "Must not erase original submitted decision",
    }
    cancel_process, cancel_receipt = _worker(
        wait_env, "CANCEL", cancel, restart_time + timedelta(seconds=2), label=f"cancel-{choice}"
    )
    assert cancel_process.returncode == 1
    assert cancel_receipt is None
    assert _counts(research.engine) == counts

    # Reconciliation creates no replacement publication or changed provenance.
    replay_process, replay_receipt = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        restart_time + timedelta(seconds=3),
        label=f"resume-reconcile-again-{choice}",
    )
    assert replay_process.returncode == 0, replay_process.stderr + replay_process.stdout
    assert replay_receipt is not None and replay_receipt["result"]["state"] == "SUCCEEDED"
    replay_status = case.waits.status(case.command["wait_id"])
    assert replay_status["decision"] == published
    assert _identity(replay_status["decision"]) == original_identity
    assert _counts(research.engine) == counts


def test_resume_before_publication_rolls_back_then_same_attempt_recovers(
    research: ResearchHarness, wait_env: dict[str, str]
) -> None:
    case = _v1_case(research)
    submitted, receipt = _worker(
        wait_env, "SUBMIT", case.command, case.now, label="submit-before-publication"
    )
    assert submitted.returncode == 0, submitted.stderr + submitted.stdout
    assert receipt is not None
    dispose, admission = _worker(
        wait_env,
        "DISPOSE",
        _dispose(case, "APPROVE"),
        case.now,
        label="dispose-before-publication",
    )
    assert dispose.returncode == 0, dispose.stderr + dispose.stdout
    assert admission is not None and admission["result"]["state"] == "SUBMITTED"
    run_id = admission["result"]["workflow_run_id"]
    with research.engine.connect() as connection:
        original_completion = connection.scalar(
            text("SELECT completion_id FROM workflow.requests WHERE run_id=:id"),
            {"id": run_id},
        )
    assert isinstance(original_completion, str)

    crash, crash_receipt = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        case.now + timedelta(seconds=1),
        fault="BEFORE_PUBLICATION",
        label="resume-before-publication",
    )
    assert crash.returncode == 17, crash.stderr + crash.stdout
    assert crash_receipt is None
    with research.engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.decisions WHERE id=:id"),
                {"id": case.command["wait_id"]},
            )
            == 0
        )
        assert (
            connection.scalar(
                text(
                    "SELECT a.state FROM workflow.attempts a JOIN workflow.requests q "
                    "ON q.id=a.request_id WHERE q.run_id=:id ORDER BY a.ordinal DESC LIMIT 1"
                ),
                {"id": run_id},
            )
            == "RUNNING"
        )

    recover_at = case.now + timedelta(seconds=33)
    recovered, recovered_receipt = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        recover_at,
        label="resume-lease-expired",
    )
    assert recovered.returncode == 0, recovered.stderr + recovered.stdout
    assert recovered_receipt is not None
    assert recovered_receipt["result"]["state"] == "RUNNING"
    assert recovered_receipt["result"]["requests"][0]["state"] == "RETRYABLE_FAILURE"
    retried, retried_receipt = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        recover_at + timedelta(seconds=1),
        label="resume-retry-ready",
    )
    assert retried.returncode == 0, retried.stderr + retried.stdout
    assert retried_receipt is not None and retried_receipt["result"]["state"] == "SUCCEEDED"
    status = case.waits.status(case.command["wait_id"])
    assert status["state"] == "APPROVE"
    assert status["decision"]["authorization"] is not None
    published = status["decision"]
    original_identity = _identity(published)
    counts = _counts(research.engine)
    with research.engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.decisions WHERE id=:id"),
                {"id": case.command["wait_id"]},
            )
            == 1
        )
        attempts = connection.scalar(
            text(
                "SELECT count(*) FROM workflow.attempts a JOIN workflow.requests q "
                "ON q.id=a.request_id WHERE q.run_id=:id"
            ),
            {"id": run_id},
        )
    assert attempts == 2
    with research.engine.connect() as connection:
        request = (
            connection.execute(
                text("SELECT completion_id FROM workflow.requests WHERE run_id=:id"),
                {"id": run_id},
            )
            .mappings()
            .one()
        )
    assert request["completion_id"] == original_completion
    assert _identity(status["decision"]) == original_identity
    assert _counts(research.engine) == counts


def test_two_real_processes_cannot_close_same_wait_twice(
    research: ResearchHarness, wait_env: dict[str, str]
) -> None:
    approve_case = _v1_case(research)
    submitted, receipt = _worker(
        wait_env, "SUBMIT", approve_case.command, approve_case.now, label="race-approve-submit"
    )
    assert submitted.returncode == 0, submitted.stderr + submitted.stdout
    assert receipt is not None
    approve_dispose = _start_worker(
        wait_env,
        "DISPOSE",
        _dispose(approve_case, "APPROVE"),
        approve_case.now,
        fault="HOLD_AFTER_CLOSE",
        label="race-approve-dispose",
    )
    approve_release = _await_worker_hold(approve_dispose)
    approve_cancel_process, approve_cancel_receipt = _worker(
        wait_env,
        "CANCEL",
        {
            "wait_id": approve_case.command["wait_id"],
            "cancellation_id": str(uuid4()),
            "reason": "Competing cancellation",
        },
        approve_case.now,
        label="race-approve-cancel",
    )
    approve_release.touch()
    approve_dispose_process, approve_dispose_receipt = _finish_worker(approve_dispose)
    assert approve_dispose_process.returncode == 0, (
        approve_dispose_process.stderr + approve_dispose_process.stdout
    )
    assert approve_dispose_receipt is not None
    assert approve_dispose_receipt["result"]["state"] == "SUBMITTED"
    run_id = approve_dispose_receipt["result"]["workflow_run_id"]
    assert approve_cancel_process.returncode == 1, (
        approve_cancel_process.stderr + approve_cancel_process.stdout
    )
    assert approve_cancel_receipt is None
    resume_process, resumed = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        approve_case.now + timedelta(seconds=1),
        label="race-approve-resume",
    )
    assert resume_process.returncode == 0, resume_process.stderr + resume_process.stdout
    assert resumed is not None and resumed["result"]["state"] == "SUCCEEDED"
    approved_status = approve_case.waits.status(approve_case.command["wait_id"])
    assert approved_status["state"] == "APPROVE"
    assert approved_status["decision"]["authorization"] is not None
    approved_identity = _identity(approved_status["decision"])
    approved_counts = _counts(research.engine)
    retry_process, retried = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        approve_case.now + timedelta(seconds=2),
        label="race-approve-resume-retry",
    )
    assert retry_process.returncode == 0, retry_process.stderr + retry_process.stdout
    assert retried is not None and retried["result"]["state"] == "SUCCEEDED"
    retried_status = approve_case.waits.status(approve_case.command["wait_id"])
    assert _identity(retried_status["decision"]) == approved_identity
    assert _counts(research.engine) == approved_counts
    with research.engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.decisions WHERE run_id=:id"),
                {"id": run_id},
            )
            == 1
        )
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM approval.envelopes e "
                    "JOIN approval.decisions d ON d.id=e.decision_id WHERE d.run_id=:id"
                ),
                {"id": run_id},
            )
            == 1
        )
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.wait_closures WHERE wait_id=:id"),
                {"id": approve_case.command["wait_id"]},
            )
            == 1
        )

    cancel_case = _v1_case(research)
    submitted, receipt = _worker(
        wait_env, "SUBMIT", cancel_case.command, cancel_case.now, label="race-cancel-submit"
    )
    assert submitted.returncode == 0, submitted.stderr + submitted.stdout
    assert receipt is not None
    cancel = {
        "wait_id": cancel_case.command["wait_id"],
        "cancellation_id": str(uuid4()),
        "reason": "Concurrent synthetic cancellation",
    }
    cancel_first = _start_worker(
        wait_env,
        "CANCEL",
        cancel,
        cancel_case.now,
        fault="HOLD_AFTER_CLOSE",
        label="race-cancel-first",
    )
    cancel_release = _await_worker_hold(cancel_first)
    dispose_process, dispose_receipt = _worker(
        wait_env,
        "DISPOSE",
        _dispose(cancel_case, "APPROVE"),
        cancel_case.now,
        label="race-cancel-dispose",
    )
    cancel_release.touch()
    cancel_process, cancel_receipt = _finish_worker(cancel_first)
    assert cancel_process.returncode == 0, cancel_process.stderr + cancel_process.stdout
    assert cancel_receipt is not None and cancel_receipt["result"]["state"] == "CANCELLED"
    assert dispose_process.returncode == 1, dispose_process.stderr + dispose_process.stdout
    assert dispose_receipt is None
    with research.engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.decisions WHERE id=:id"),
                {"id": cancel_case.command["wait_id"]},
            )
            == 0
        )
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.envelopes WHERE decision_id=:id"),
                {"id": cancel_case.command["wait_id"]},
            )
            == 0
        )
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.wait_closures WHERE wait_id=:id"),
                {"id": cancel_case.command["wait_id"]},
            )
            == 1
        )
        assert (
            connection.scalar(
                text("SELECT count(*) FROM workflow.runs WHERE intake_key=:key"),
                {"key": "approval-wait:" + cancel_case.command["wait_id"]},
            )
            == 0
        )


def test_expiry_revocation_and_plan_supersession_invalidate_without_new_authority(
    research: ResearchHarness,
    wait_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expired = _v1_case(research)
    process, receipt = _worker(
        wait_env, "SUBMIT", expired.command, expired.now, label="expiry-submit"
    )
    assert process.returncode == 0, process.stderr + process.stdout
    assert receipt is not None
    deadline = datetime.fromisoformat(receipt["result"]["request"]["expires_at"])
    status_process, status_receipt = _worker(
        wait_env, "STATUS", {"wait_id": expired.command["wait_id"]}, deadline, label="expiry-status"
    )
    assert status_process.returncode == 0, status_process.stderr + status_process.stdout
    assert status_receipt is not None
    assert status_receipt["result"]["state"] == "INVALIDATED"
    expiry_reason = status_receipt["result"]["closure"]["detail"]["reason"]
    assert "WAIT_DEADLINE_EXPIRED" in expiry_reason or "Expired candidate" in expiry_reason
    _assert_dispose_refused(expired, wait_env, deadline, label="expiry-dispose-refused")

    revoked = _v1_case(research)
    process, receipt = _worker(
        wait_env, "SUBMIT", revoked.command, revoked.now, label="revoke-submit"
    )
    assert process.returncode == 0, process.stderr + process.stdout
    assert receipt is not None
    policy_store = revoked.approvals.policies
    assert isinstance(policy_store, ApprovalPolicyStore)
    head = policy_store.head()
    assert head is not None
    policy_store.revoke_test(revoked.policy_version, expected_generation=head.generation, **ACTOR)
    status_process, status_receipt = _worker(
        wait_env,
        "STATUS",
        {"wait_id": revoked.command["wait_id"]},
        revoked.now,
        label="revoke-status",
    )
    assert status_process.returncode == 0, status_process.stderr + status_process.stdout
    assert status_receipt is not None
    assert status_receipt["result"]["state"] == "INVALIDATED"
    assert "exact active ApprovalPolicy" in status_receipt["result"]["closure"]["detail"]["reason"]
    _assert_dispose_refused(revoked, wait_env, revoked.now, label="revoke-dispose-refused")

    chain, superseded = _v2_case(research, monkeypatch)
    process, receipt = _worker(
        wait_env, "SUBMIT", superseded.command, superseded.now, label="superseded-submit"
    )
    assert process.returncode == 0, process.stderr + process.stdout
    assert receipt is not None
    # Publish a second formal replanning Plan on the same State. This advances
    # the PC&R head without changing the already frozen waiting request.
    chain.new_plan(0, 1)
    status_process, status_receipt = _worker(
        wait_env,
        "STATUS",
        {"wait_id": superseded.command["wait_id"]},
        superseded.now,
        label="superseded-status",
    )
    assert status_process.returncode == 0, status_process.stderr + status_process.stdout
    assert status_receipt is not None
    assert status_receipt["result"]["state"] == "INVALIDATED"
    assert "PlanSuperseded" in status_receipt["result"]["closure"]["detail"]["reason"]
    _assert_dispose_refused(
        superseded, wait_env, superseded.now, label="superseded-dispose-refused"
    )
    _assert_no_decision_or_envelope(research.engine, superseded.command["wait_id"])


def test_state_advance_invalidates_original_wait(
    research: ResearchHarness,
    wait_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain, case = _v2_case(research, monkeypatch)
    process, receipt = _worker(wait_env, "SUBMIT", case.command, case.now, label="state-submit")
    assert process.returncode == 0, process.stderr + process.stdout
    assert receipt is not None and receipt["result"]["state"] == "WAITING"

    # Approve the same exact Plan under the still-active original Policy. This
    # avoids activating a replacement Policy before testing State protection.
    policy_store = chain.approvals.policies
    assert isinstance(policy_store, ApprovalPolicyStore)
    active = policy_store.head()
    assert active is not None and active.policy_snapshot_ref is not None
    assert active.policy_snapshot_ref.object_id == case.policy_ref["object_id"]
    decision_command = {
        "contract_version": "approval.decide@2",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "decision_id": str(uuid4()),
        "path": "HUMAN",
        "plan_ref": case.plan["plan_ref"],
        "action_ref": case.plan["actions"][0]["action_ref"],
        "state_ref": case.plan["state_ref"],
        "policy_snapshot_ref": case.policy_ref,
        "display_ref": case.command["display_ref"],
        "disposition": "APPROVE",
    }
    approval_runtime = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({APPROVAL_DEFINITION}),
        capabilities={APPROVAL_OPERATION: chain.approvals},
    )
    approval_run = approval_runtime.admit_operation(
        "approval-state-advance:" + case.command["wait_id"],
        APPROVAL_DEFINITION,
        APPROVAL_OPERATION,
        decision_command,
        BUDGET,
        chain.now,
    )
    Runtime(approval_runtime).tick(approval_run, chain.now, Event())
    assert approval_runtime.status(approval_run)["state"] == "SUCCEEDED"
    approved = chain.approvals.result(decision_command["decision_id"])
    assert approved["policy"]["policy_snapshot_ref"] == case.policy_ref
    chain.decision, chain.auth = approved, approved["authorization"]
    assert chain.auth is not None
    chain.target = datetime.fromisoformat(chain.auth["valid_from"])
    chain.cutoff = datetime.fromisoformat(chain.auth["expires_at"])

    fill = chain.buy()
    booked = chain.book(fill, 0)
    assert booked["state_ref"]["version"] == 1
    with research.engine.connect() as connection:
        advanced_version = connection.scalar(
            text("SELECT version FROM portfolio.accounting_heads WHERE run_id=:id"),
            {"id": booked["state_ref"]["object_id"]},
        )
    assert advanced_version == 1
    current = policy_store.head()
    assert current is not None and current.policy_snapshot_ref is not None
    assert current.policy_snapshot_ref.object_id == case.policy_ref["object_id"]
    frozen_expiry = datetime.fromisoformat(receipt["result"]["request"]["expires_at"])
    assert frozen_expiry > chain.now
    status_process, status_receipt = _worker(
        wait_env, "STATUS", {"wait_id": case.command["wait_id"]}, chain.now, label="state-status"
    )
    assert status_process.returncode == 0, status_process.stderr + status_process.stdout
    assert status_receipt is not None
    assert status_receipt["result"]["state"] == "INVALIDATED"
    reason = status_receipt["result"]["closure"]["detail"]["reason"]
    assert any(
        marker in reason
        for marker in (
            "advanced",
            "Current PortfolioState advanced",
            "Planning operational context advanced",
        )
    )
    assert "exact active ApprovalPolicy" not in reason
    _assert_dispose_refused(case, wait_env, chain.now, label="state-dispose-refused")
    _assert_no_decision_or_envelope(research.engine, case.command["wait_id"])


def test_at2_plan_at3_authorization_wait(
    research: ResearchHarness,
    wait_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _chain, case = _v2_case(research, monkeypatch)
    submit, submitted = _worker(wait_env, "SUBMIT", case.command, case.now, label="at2-submit")
    assert submit.returncode == 0, submit.stderr + submit.stdout
    assert submitted is not None and submitted["result"]["state"] == "WAITING"
    dispose, submitted_decision = _worker(
        wait_env,
        "DISPOSE",
        _dispose(case, "APPROVE"),
        case.now,
        label="at2-dispose",
    )
    assert dispose.returncode == 0, dispose.stderr + dispose.stdout
    assert submitted_decision is not None
    run_id = submitted_decision["result"]["workflow_run_id"]
    resume, resumed = _worker(
        wait_env,
        "RESUME",
        {"run_id": run_id},
        case.now + timedelta(seconds=1),
        label="at2-resume",
    )
    assert resume.returncode == 0, resume.stderr + resume.stdout
    assert resumed is not None and resumed["result"]["state"] == "SUCCEEDED"
    status = case.waits.status(case.command["wait_id"])
    assert status["state"] == "APPROVE"
    decision = status["decision"]
    assert decision["approval_path"] == "HUMAN"
    assert decision["policy"]["method"] == REPLANNING_METHOD
    assert decision["authorization"]["contract_version"] == (
        "approval.replanning-opening-authorization@3"
    )
    assert decision["authorization"]["policy_snapshot_ref"] == case.policy_ref
