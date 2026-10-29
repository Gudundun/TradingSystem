"""Adopted TEST permissions only: real Owner Plan, Governance and T02 atomic approval."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from tests.private_process import require_private_result
from tests.test_pcr_integration import Harness as PlanHarness
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.approval.authorization import infrastructure
from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.approval.contracts import DEFINITION, OPERATION
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.approval_policy import METHOD, ApprovalParameters
from trading_system.platform.local_operator import local_principal
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


class Harness:
    def __init__(
        self, h: ResearchHarness, *, auto_allowed: bool = True, principal: str | None = None
    ) -> None:
        self.h = h
        self.pcr = PlanHarness(h)
        self.plan_command, _ = self.pcr.command()
        self.plan = self.pcr.finish(self.pcr.admit(self.plan_command))
        self.policies = ApprovalPolicyStore(h.engine, h.cas, "TEST", h.redactor)
        self.version, self.policy_ref = self.policy(auto_allowed=auto_allowed, principal=principal)
        self.cap = ApprovalStore(h.engine, h.cas, "TEST", self.pcr.cap, self.policies, h.redactor)
        self.runtime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: self.cap},
        )

    def binding(self) -> dict[str, Any]:
        return {
            "plan_ref": self.plan["plan_ref"],
            "action_ref": self.plan["actions"][0]["action_ref"],
            "state_ref": self.plan["state_ref"],
        }

    def policy(
        self, *, auto_allowed: bool = True, principal: str | None = None
    ) -> tuple[str, dict[str, Any]]:
        version = str(uuid4())
        params = ApprovalParameters.model_validate_json(
            json.dumps(
                {
                    "provenance": "SYNTHETIC_TEST",
                    "declaration": "ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY",
                    "local_principal": local_principal() if principal is None else principal,
                    "auto_allowlist": [self.binding()] if auto_allowed else [],
                }
            )
        )
        self.policies.register(version, params, method=METHOD, **ACTOR)
        self.policies.approve_test(version, **ACTOR)
        head = self.policies.head()
        assert head is not None
        return version, self.policies.activate_test(
            version, expected_generation=head.generation, **ACTOR
        )

    def command(
        self, disposition: str | None = "APPROVE", *, path: str = "HUMAN"
    ) -> dict[str, Any]:
        display = None
        if path == "HUMAN":
            display = self.cap.displays.display(self.plan["plan_ref"], lambda value: None)[
                "display_ref"
            ]
        return {
            "contract_version": DEFINITION,
            "applicability": "SYNTHETIC_TEST_ONLY",
            "decision_id": str(uuid4()),
            "path": path,
            **self.binding(),
            "policy_snapshot_ref": self.policy_ref,
            "display_ref": display,
            "disposition": disposition if path == "HUMAN" else None,
        }

    def admit(self, command: dict[str, Any], key: str | None = None) -> str:
        return self.runtime.admit_operation(
            key or str(uuid4()), DEFINITION, OPERATION, command, BUDGET, self.h.clock.now()
        )

    def finish(self, run: str) -> dict[str, Any]:
        Runtime(self.runtime).tick(run, self.h.clock.now(), Event())
        assert self.runtime.status(run)["state"] == "SUCCEEDED"
        return self.cap.inspect(run)[0]

    def expected(self, auth: dict[str, Any]) -> dict[str, Any]:
        return {
            k: auth[k]
            for k in ("plan_ref", "action_ref", "state_ref", "policy_snapshot_ref", "mode")
        }

    def counts(self, identity: str) -> list[int]:
        with self.h.engine.connect() as c:
            return [
                int(
                    c.scalar(
                        text(
                            f"SELECT count(*) FROM approval.{table} WHERE "
                            + ("id=:id" if table == "decisions" else "decision_id=:id")
                        ),
                        {"id": identity},
                    )
                    or 0
                )
                for table in ("decisions", "envelopes", "publications", "outbox")
            ]


@pytest.mark.parametrize("choice", ["APPROVE", "REJECT", "DEFER", "REQUEST_REEVALUATION"])
def test_four_formal_human_dispositions_and_exact_authorization(
    research: ResearchHarness, choice: str
) -> None:
    h = Harness(research)
    command = h.command(choice)
    result = h.finish(h.admit(command))
    assert result["disposition"] == choice and result["approval_path"] == "HUMAN"
    assert result["display_ref"] == command["display_ref"]
    assert result["operator"] == local_principal()
    assert datetime.fromisoformat(result["acted_at"]) <= datetime.fromisoformat(result["issued_at"])
    assert h.counts(command["decision_id"]) == [1, int(choice == "APPROVE"), 1, 1]
    auth = result["authorization"]
    if choice == "APPROVE":
        assert datetime.fromisoformat(auth["expires_at"]) - datetime.fromisoformat(
            auth["issued_at"]
        ) == timedelta(minutes=5)
        assert auth["valid_from"] == auth["issued_at"] and auth["issued_at"].endswith("+00:00")
        assert auth["economic_target"] == h.plan["actions"][0]["economic_target"]
        assert auth["action_scope"] == h.plan["actions"][0]["scope"]
        assert auth["real_execution_eligibility"] == "UNKNOWN"
        with research.engine.begin() as c:
            assert h.cap.authorize(c, command["decision_id"], h.expected(auth)) == auth
    else:
        assert auth is None
    assert h.pcr.cap.result(h.plan["plan_ref"]) == h.plan
    assert h.cap.result(command["decision_id"]) == result


@pytest.mark.parametrize("allowed", [True, False])
def test_auto_independent_exact_allowlist_never_human(
    research: ResearchHarness, allowed: bool
) -> None:
    h = Harness(research, auto_allowed=allowed)
    command = h.command(path="AUTO")
    result = h.finish(h.admit(command))
    assert result["display_ref"] is None and result["approval_path"] == "AUTO"
    assert result["disposition"] == ("APPROVE" if allowed else "REJECT")
    assert (result["authorization"] is not None) is allowed
    if allowed:
        assert result["authorization"]["mode"]["approval_path"] == "AUTO"
    forged = {**command, "decision_id": str(uuid4()), "disposition": "APPROVE"}
    with pytest.raises(ValueError):
        h.admit(forged)


def test_os_identity_not_arbitrary_actor_and_display_must_match(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(research)
    cmd = h.command()
    monkeypatch.setattr(infrastructure, "local_principal", lambda: "posix-uid:999999")
    with pytest.raises(ValueError):
        h.admit(cmd)
    monkeypatch.undo()
    for field in ("operator", "issued_at", "expires_at", "mode", "economic_target", "action_scope"):
        with pytest.raises(ValueError):
            h.admit({**cmd, field: "untrusted caller override"})
    with pytest.raises(ValueError):
        h.admit({**cmd, "display_ref": {**cmd["display_ref"], "version": "2"}})
    with pytest.raises(ValueError):
        h.admit({**cmd, "display_ref": None})
    wrong = deepcopy(cmd)
    wrong["action_ref"]["version"] = "999"
    with pytest.raises(ValueError):
        h.admit(wrong)
    wrong = deepcopy(cmd)
    wrong["state_ref"]["object_id"] = str(uuid4())
    with pytest.raises(ValueError):
        h.admit(wrong)


def test_operator_rechecked_at_commit_consumption_and_revocation(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research)
    cmd = h.command()
    result = h.finish(h.admit(cmd))
    pending = h.command()
    run = h.admit(pending)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None
    monkeypatch.setattr(infrastructure, "local_principal", lambda: "posix-uid:999999")
    with pytest.raises(ValueError):
        h.runtime.publish(claim, research.clock.now())
    with pytest.raises(ValueError), research.engine.begin() as c:
        h.cap.authorize(c, cmd["decision_id"], h.expected(result["authorization"]))
    with pytest.raises(ValueError):
        h.cap.revoke(cmd["decision_id"], str(uuid4()), "unauthorized synthetic actor")
    assert h.counts(pending["decision_id"]) == [0, 0, 0, 0]
    assert h.cap.audit(cmd["decision_id"])["revocation"] is None


def test_duplicate_concurrent_submit_and_content_conflicts(research: ResearchHarness) -> None:
    h = Harness(research)
    cmd = h.command()
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: h.admit(cmd, key), range(2)))
    assert runs[0] == runs[1]
    with pytest.raises(WorkflowConflict):
        h.admit({**cmd, "disposition": "REJECT"}, key)
    with pytest.raises(WorkflowConflict):
        h.admit(cmd)
    result = h.finish(runs[0])
    assert h.finish(runs[0]) == result
    assert h.counts(cmd["decision_id"]) == [1, 1, 1, 1]


def test_policy_freeze_new_head_revocation_and_historical_replay(research: ResearchHarness) -> None:
    h = Harness(research)
    cmd = h.command()
    run = h.admit(cmd)
    h.policy(auto_allowed=False)
    result = h.finish(run)
    assert result["policy"]["policy_snapshot_ref"] == cmd["policy_snapshot_ref"]
    head = h.policies.head()
    assert head is not None
    h.policies.revoke_test(h.version, expected_generation=head.generation, **ACTOR)
    assert h.cap.result(cmd["decision_id"]) == result
    with pytest.raises(ValueError), research.engine.begin() as c:
        h.cap.authorize(c, cmd["decision_id"], h.expected(result["authorization"]))


def test_unpublished_revoked_policy_cannot_recover_into_authorization(
    research: ResearchHarness,
) -> None:
    h = Harness(research)
    cmd = h.command()
    run = h.admit(cmd)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None
    head = h.policies.head()
    assert head is not None
    h.policies.revoke_test(h.version, expected_generation=head.generation, **ACTOR)
    with pytest.raises(ValueError):
        h.runtime.publish(claim, research.clock.now())
    assert h.counts(cmd["decision_id"]) == [0, 0, 0, 0]


@pytest.mark.parametrize("table", ["decisions", "envelopes", "publications", "outbox"])
def test_atomic_publication_rollback_and_same_completion_recovery(
    research: ResearchHarness, table: str
) -> None:
    h = Harness(research)
    cmd = h.command()
    run = h.admit(cmd)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None

    def fail(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "INSERT INTO approval." + table + " " in statement:
            raise RuntimeError("synthetic publication boundary crash")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            h.runtime.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    assert h.counts(cmd["decision_id"]) == [0, 0, 0, 0]
    h.runtime.publish(claim, research.clock.now())
    original = h.cap.result(cmd["decision_id"])
    # Durable business publication precedes Main completion; process restart uses
    # the original completion even when the policy is subsequently revoked.
    head = h.policies.head()
    assert head is not None
    h.policies.revoke_test(h.version, expected_generation=head.generation, **ACTOR)
    with research.engine.begin() as c:
        c.execute(
            text(
                "UPDATE workflow.attempts SET lease_until=clock_timestamp()-interval '1 second' "
                "WHERE id=:id"
            ),
            {"id": claim.attempt_id},
        )
    h.runtime.recover(research.clock.now())
    assert h.runtime.status(run)["state"] == "SUCCEEDED"
    assert h.cap.result(cmd["decision_id"]) == original
    assert h.counts(cmd["decision_id"]) == [1, 1, 1, 1]


def test_authorization_expiry_revocation_and_exact_consumer_bindings(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(research)
    cmd = h.command()
    result = h.finish(h.admit(cmd))
    auth = result["authorization"]
    for field in ("plan_ref", "action_ref", "state_ref", "policy_snapshot_ref", "mode"):
        wrong = deepcopy(h.expected(auth))
        wrong[field] = {"wrong": "binding"}
        with pytest.raises(ValueError), research.engine.begin() as c:
            h.cap.authorize(c, cmd["decision_id"], wrong)
    monkeypatch.setattr(h.cap, "_now", lambda c: datetime.fromisoformat(auth["expires_at"]))
    with pytest.raises(ValueError), research.engine.begin() as c:
        h.cap.authorize(c, cmd["decision_id"], h.expected(auth))
    monkeypatch.setattr(
        h.cap,
        "_now",
        lambda c: datetime.fromisoformat(auth["valid_from"]) - timedelta(microseconds=1),
    )
    with pytest.raises(ValueError), research.engine.begin() as c:
        h.cap.authorize(c, cmd["decision_id"], h.expected(auth))
    monkeypatch.undo()
    rev_id = str(uuid4())
    audit = h.cap.revoke(cmd["decision_id"], rev_id, "synthetic revocation")
    assert h.cap.revoke(cmd["decision_id"], rev_id, "synthetic revocation") == audit
    with pytest.raises(WorkflowConflict):
        h.cap.revoke(cmd["decision_id"], rev_id, "changed reason")
    with pytest.raises(ValueError), research.engine.begin() as c:
        h.cap.authorize(c, cmd["decision_id"], h.expected(auth))
    assert h.cap.result(cmd["decision_id"]) == result


def test_short_plan_expiry_clips_window_and_expired_commit_rejected(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(research)
    cmd = h.command()
    run = h.admit(cmd)
    with research.engine.begin() as c:
        expires = datetime.fromisoformat(
            h.pcr.cap.approval_input(c, h.plan["plan_ref"])["expires_at"]
        ).astimezone(UTC)
    monkeypatch.setattr(h.cap, "_now", lambda c: expires - timedelta(seconds=20))
    result = h.finish(run)
    assert datetime.fromisoformat(result["authorization"]["expires_at"]) == expires
    assert datetime.fromisoformat(result["authorization"]["issued_at"]) == expires - timedelta(
        seconds=20
    )
    monkeypatch.undo()
    second = h.command()
    run2 = h.admit(second)
    claim = h.runtime.claim(run2, research.clock.now())
    assert claim is not None
    monkeypatch.setattr(h.cap, "_now", lambda c: expires)
    with pytest.raises(ValueError):
        h.runtime.publish(claim, research.clock.now())
    assert h.counts(second["decision_id"]) == [0, 0, 0, 0]


def test_plan_version_change_invalidates_admitted_and_consumed_approval(
    research: ResearchHarness,
) -> None:
    h = Harness(research)
    cmd = h.command()
    result = h.finish(h.admit(cmd))
    pending = h.command()
    run = h.admit(pending)
    next_cmd = deepcopy(h.plan_command)
    next_cmd["plan_id"] = str(uuid4())
    next_cmd["expected_base_version"]["plan_version"] = 1
    next_cmd["as_of"] = research.clock.now().isoformat()
    h.pcr.finish(h.pcr.admit(next_cmd))
    assert Runtime(h.runtime).tick(run, research.clock.now(), Event()) is None
    assert h.runtime.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
    assert h.counts(pending["decision_id"]) == [0, 0, 0, 0]
    with pytest.raises(WorkflowConflict), research.engine.begin() as c:
        h.cap.authorize(c, cmd["decision_id"], h.expected(result["authorization"]))
    assert h.cap.result(cmd["decision_id"]) == result


def test_human_cli_action_status_and_restart(research: ResearchHarness, tmp_path: Path) -> None:
    h = Harness(research)
    cmd = h.command("DEFER")
    path = tmp_path / "approval.json"
    path.write_text(json.dumps(cmd), encoding="utf-8")
    args = [
        "uv",
        "run",
        "--locked",
        "system",
        "approval-human",
        "--command-file",
        str(path),
        "--key",
        str(uuid4()),
        "--max-attempts",
        "3",
        "--elapsed-seconds",
        "600",
        "--lease-seconds",
        "30",
        "--backoff-seconds",
        "0",
        "--limit",
        "1",
    ]
    result = json.loads(
        require_private_result(subprocess.run(args, capture_output=True, text=True))
    )
    assert result["state"] == "SUCCEEDED" and result["artifacts"][0]["disposition"] == "DEFER"
    repeated = json.loads(
        require_private_result(subprocess.run(args, capture_output=True, text=True))
    )
    assert repeated == result
    status = subprocess.run(
        ["uv", "run", "--locked", "system", "approval-status", "--run-id", result["run_id"]],
        capture_output=True,
        text=True,
    )
    assert json.loads(require_private_result(status)) == result
