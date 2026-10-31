"""Cross-process T17-A waits on one module-private PostgreSQL 18 TEST cluster."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text

from tests.private_process import require_private_result
from tests.t17a_support import SOURCE_ROOT, cluster
from tests.test_nonzero_replanning_integration import Chain
from tests.test_pcr_integration import Harness as PlanHarness
from tests.test_research_integration import ACTOR, ResearchHarness
from trading_system.approval.authorization.infrastructure import ApprovalStore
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

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def wait_env() -> Iterator[dict[str, str]]:
    with cluster("head") as environment:
        yield environment


@pytest.fixture  # type: ignore[untyped-decorator]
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


def _evidence_dir(environment: dict[str, str]) -> Path:
    path = Path(environment["TS_STORAGE_ROOT"]).parent / "evidence"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _worker(
    environment: dict[str, str],
    operation: str,
    payload: dict[str, Any],
    now: datetime,
    *,
    fault: str = "NONE",
    label: str,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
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
    process = subprocess.run(
        [sys.executable, "-m", "tests.t17a_wait_worker", "--packet", str(packet_path)],
        cwd=SOURCE_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    (directory / f"stdout-{label}-{identity}.log").write_text(process.stdout, encoding="utf-8")
    (directory / f"stderr-{label}-{identity}.log").write_text(process.stderr, encoding="utf-8")
    receipt = json.loads(result_path.read_text(encoding="utf-8")) if result_path.is_file() else None
    return process, receipt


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
    approvals.policies.register(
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
    approvals.policies.approve_test(policy_version, **ACTOR)
    head = approvals.policies.head()
    assert head is not None
    policy_ref = approvals.policies.activate_test(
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

    original = infrastructure.local_principal
    infrastructure.local_principal = lambda: "posix-uid:999999"
    try:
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
    finally:
        infrastructure.local_principal = original

    status = case.waits.status(case.command["wait_id"])
    assert status["state"] == "WAITING"
    assert status["closure"] is None


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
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


def test_two_real_processes_cannot_close_same_wait_twice(
    research: ResearchHarness, wait_env: dict[str, str]
) -> None:
    case = _v1_case(research)
    submitted, receipt = _worker(wait_env, "SUBMIT", case.command, case.now, label="submit-race")
    assert submitted.returncode == 0, submitted.stderr + submitted.stdout
    assert receipt is not None
    cancellation = {
        "wait_id": case.command["wait_id"],
        "cancellation_id": str(uuid4()),
        "reason": "Concurrent synthetic cancellation",
    }
    barrier = Barrier(2)

    def call(operation: str, payload: dict[str, Any], label: str) -> Any:
        barrier.wait(timeout=30)
        return _worker(wait_env, operation, payload, case.now, label=label)

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        dispose_future = pool.submit(call, "DISPOSE", _dispose(case, "APPROVE"), "race-dispose")
        cancel_future = pool.submit(call, "CANCEL", cancellation, "race-cancel")
        dispose_process, dispose_receipt = dispose_future.result(timeout=180)
        cancel_process, cancel_receipt = cancel_future.result(timeout=180)

    assert {dispose_process.returncode, cancel_process.returncode} <= {0, 1}
    successful = int(dispose_process.returncode == 0) + int(cancel_process.returncode == 0)
    assert successful == 1
    if dispose_process.returncode == 0:
        assert dispose_receipt is not None
        assert dispose_receipt["result"]["state"] == "SUBMITTED"
    if cancel_process.returncode == 0:
        assert cancel_receipt is not None and cancel_receipt["result"]["state"] == "CANCELLED"
    status = case.waits.status(case.command["wait_id"])
    assert status["state"] in {"SUBMITTED", "CANCELLED"}
    with research.engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.wait_closures WHERE wait_id=:id"),
                {"id": case.command["wait_id"]},
            )
            == 1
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

    revoked = _v1_case(research)
    process, receipt = _worker(
        wait_env, "SUBMIT", revoked.command, revoked.now, label="revoke-submit"
    )
    assert process.returncode == 0, process.stderr + process.stdout
    assert receipt is not None
    head = revoked.approvals.policies.head()
    assert head is not None
    revoked.approvals.policies.revoke_test(
        revoked.policy_version, expected_generation=head.generation, **ACTOR
    )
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
    with research.engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.decisions WHERE id=:id"),
                {"id": superseded.command["wait_id"]},
            )
            == 0
        )


def test_state_advance_invalidates_original_wait(
    research: ResearchHarness,
    wait_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain, case = _v2_case(research, monkeypatch)
    process, receipt = _worker(wait_env, "SUBMIT", case.command, case.now, label="state-submit")
    assert process.returncode == 0, process.stderr + process.stdout
    assert receipt is not None and receipt["result"]["state"] == "WAITING"

    # The established Chain approve creates its own frozen @3 decision. Consume
    # that through one Fill and append State V1; the pending wait remains bound
    # to its original Plan/Policy inputs and must observe the State advance.
    chain.approve()
    fill = chain.buy()
    booked = chain.book(fill, 0)
    assert booked["state_ref"]["version"] == 1
    status_process, status_receipt = _worker(
        wait_env, "STATUS", {"wait_id": case.command["wait_id"]}, chain.now, label="state-status"
    )
    assert status_process.returncode == 0, status_process.stderr + status_process.stdout
    assert status_receipt is not None
    assert status_receipt["result"]["state"] == "INVALIDATED"
    assert (
        "advanced" in status_receipt["result"]["closure"]["detail"]["reason"]
        or "exact active ApprovalPolicy" in status_receipt["result"]["closure"]["detail"]["reason"]
    )
    with research.engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM approval.decisions WHERE id=:id"),
                {"id": case.command["wait_id"]},
            )
            == 0
        )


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
