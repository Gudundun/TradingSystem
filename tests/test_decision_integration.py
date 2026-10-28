"""Actual PDF/Fake chain into Decision; isolated PostgreSQL, no real portfolio."""

import json
import os
import subprocess
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from tests.private_process import require_private_result
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from tests.test_valuation_integration import ValuationHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.decision import infrastructure as decision_infrastructure
from trading_system.decision.application import check_expiry
from trading_system.decision.contracts import DEFINITION, OPERATION
from trading_system.decision.infrastructure import DecisionStore, parse
from trading_system.thesis.valuation_contracts import (
    BRANCH_DEFINITION,
    BRANCH_OPERATION,
    EXEC_DEFINITION,
    EXEC_OPERATION,
)
from trading_system.workflow.application import Runtime
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


class DecisionHarness:
    def __init__(self, h: ResearchHarness) -> None:
        self.h, self.v = h, ValuationHarness(h)
        self.cap = DecisionStore(
            h.engine, h.cas, "TEST", self.v.theses, self.v.finalize, h.gov, h.redactor
        )
        self.runtime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: self.cap},
        )

    def command(
        self, *, necessity: str = "REQUIRED", bne: bool = False, proposal: bool = True
    ) -> tuple[dict[str, Any], str]:
        assessment, version = self.v.assessment()
        thesis = self.v.thesis(assessment, necessity)
        branch = None
        refs = []
        if necessity == "REQUIRED":
            _, identity = self.v.run(
                EXEC_DEFINITION, EXEC_OPERATION, self.v.command(thesis, bne=bne)
            )
            _, branch_id = self.v.run(
                BRANCH_DEFINITION,
                BRANCH_OPERATION,
                {"execution_ref": {"object_id": identity, "version": "1"}},
            )
            branch = self.v.finalize.result(branch_id)
            refs = [branch["branch_ref"]] + ([branch["result_ref"]] if branch["result_ref"] else [])
        expiry = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        context = {
            "context_ref": {"object_id": "TEST-context:" + str(uuid4()), "version": "1"},
            "kind": "SYNTHETIC_NON_PORTFOLIO_STATE",
            "description": "Synthetic context only; no holdings or PortfolioState",
        }
        policy_ref = thesis["policy"]["policy_snapshot_ref"]
        candidate = (
            None
            if not proposal
            else {
                "contract_version": "decision.candidate@1",
                "applicability": "SYNTHETIC_TEST_ONLY",
                "instrument": assessment["scope"]["instrument"],
                "direction": "BUY",
                "thesis_ref": thesis["thesis_ref"],
                "valuation_refs": refs,
                "conviction": "MEDIUM",
                "confidence": "LOW",
                "expires_at": expiry,
                "key_unknowns": ["Synthetic hypothesis unverified", "Real portfolio state absent"],
                "invalidation_conditions": ["Synthetic catalyst withdrawn"],
                "rationale": "Explicit TEST opportunity case, no valuation-based threshold",
                "portfolio_context_ref": context["context_ref"],
                "policy_context_ref": policy_ref,
            }
        )
        return {
            "provenance": "SYNTHETIC_TEST",
            "decision_id": str(uuid4()),
            "thesis_ref": thesis["thesis_ref"],
            "valuation_branch_ref": branch["branch_ref"] if branch else None,
            "policy_context_ref": policy_ref,
            "portfolio_context": context,
            "declaration": {
                "kind": "SYNTHETIC_OPERATOR_ASSERTION",
                "actor": "TEST:operator",
                "readiness": "READY",
                "support": ["Explicit synthetic case comparison"],
                "counter_evidence": ["Synthetic risk reviewed"],
                "challenge_checked": True,
                "basis_refs": thesis["evidence_refs"],
                "business_reason": (
                    "Synthetic opportunity retained for PC&R consideration"
                    if proposal
                    else "Synthetic catalyst absent; no action warranted"
                ),
            },
            "outcome": "PROPOSAL" if proposal else "NO_ACTION",
            "expires_at": expiry,
            "candidate": candidate,
        }, version

    def admit(self, command: dict[str, Any], key: str | None = None) -> str:
        return self.runtime.admit_operation(
            key or str(uuid4()), DEFINITION, OPERATION, command, BUDGET, self.h.clock.now()
        )

    def counts(self) -> list[int]:
        with self.h.engine.connect() as c:
            return [
                int(c.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
                for table in (
                    "decision.results",
                    "decision.proposals",
                    "decision.publications",
                    "decision.outbox",
                    "model.calls",
                )
            ]


@pytest.mark.parametrize(
    ("necessity", "bne", "proposal"),
    [
        ("REQUIRED", False, True),
        ("REQUIRED", True, False),
        ("NOT_REQUIRED", False, True),
        ("NOT_REQUIRED", False, False),
    ],
)
def test_actual_outcomes_exact_semantics_and_no_new_model_call(
    research: ResearchHarness, necessity: str, bne: bool, proposal: bool
) -> None:
    d = DecisionHarness(research)
    command, _ = d.command(necessity=necessity, bne=bne, proposal=proposal)
    before = d.counts()
    run = d.admit(command)
    Runtime(d.runtime).tick(run, research.clock.now(), Event())
    assert d.runtime.status(run)["state"] == "SUCCEEDED"
    result = d.cap.result(command["decision_id"])
    assert result["business_outcome"] == command["outcome"]
    assert result["upstream_status"]["readiness"] == "UNKNOWN"
    assert result["portfolio_context"]["kind"] == "SYNTHETIC_NON_PORTFOLIO_STATE"
    if proposal:
        expected = parse(command).candidate
        assert expected is not None
        assert result["proposal"]["candidate"] == expected.model_dump(mode="json")
        assert result["proposal"]["executable"] is False
    else:
        assert result["proposal"] is None
        assert result["rationale"] == command["declaration"]["business_reason"]
    assert d.counts() == [
        before[0] + 1,
        before[1] + int(proposal),
        before[2] + 1,
        before[3] + 1,
        before[4],
    ]
    print(
        json.dumps(
            {
                "run": run,
                "decision": result["decision_ref"],
                "valuation_refs": result["valuation_refs"],
                "outcome": result["business_outcome"],
            }
        )
    )


def test_unknown_and_mismatched_inputs_publish_nothing(research: ResearchHarness) -> None:
    d = DecisionHarness(research)
    command, _ = d.command(necessity="NOT_REQUIRED")
    before = d.counts()
    changes = [
        ("candidate", "instrument", "WRONG"),
        ("candidate", "valuation_refs", [command["thesis_ref"]]),
        ("declaration", "readiness", "UNKNOWN"),
        ("declaration", "challenge_checked", False),
        ("candidate", "policy_context_ref", command["thesis_ref"]),
        ("candidate", "thesis_ref", command["policy_context_ref"]),
        ("candidate", "expires_at", "2000-01-01T00:00:00Z"),
    ]
    for section, key, value in changes:
        wrong = deepcopy(command)
        wrong[section][key] = value
        with pytest.raises(ValueError):
            d.admit(wrong)
    command["expires_at"] = command["candidate"]["expires_at"] = "2000-01-01T00:00:00Z"
    with pytest.raises(ValueError):
        d.admit(command)
    assert d.counts() == before


def test_committed_recovery_after_revocation_and_unpublished_blocked(
    research: ResearchHarness,
) -> None:
    d = DecisionHarness(research)
    command, version = d.command(necessity="NOT_REQUIRED")
    key = str(uuid4())
    run = d.admit(command, key)
    assert d.admit(command, key) == run
    pending = deepcopy(command)
    pending["decision_id"] = str(uuid4())
    pending_run = d.admit(pending)
    claim = d.runtime.claim(run, research.clock.now())
    assert claim is not None
    identity = d.runtime.publish(claim, research.clock.now())
    original, before = d.cap.result(identity), d.counts()
    head = research.gov.head()
    assert head is not None
    research.gov.revoke_test(version, expected_generation=head.generation, **ACTOR)
    restored = DecisionHarness(research)
    restored.runtime.recover(research.clock.now())
    assert restored.runtime.status(run)["state"] == "SUCCEEDED"
    assert restored.runtime.status(pending_run)["blocked_reason"] == "INPUT_INTEGRITY"
    assert restored.cap.result(identity) == original and d.counts() == before


def test_atomic_rollback_then_retry(research: ResearchHarness) -> None:
    d = DecisionHarness(research)
    command, _ = d.command(necessity="NOT_REQUIRED")
    run = d.admit(command)
    claim = d.runtime.claim(run, research.clock.now())
    assert claim is not None
    before = d.counts()

    def fail(*args: Any) -> None:
        if "INSERT INTO decision.publications" in str(args[2]):
            raise RuntimeError("SYNTHETIC crash after Proposal before publication")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            d.runtime.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    assert d.counts() == before
    controlled = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        capabilities={OPERATION: d.cap},
        fixed_test_time=True,
    )
    controlled.recover(claim.lease_until + timedelta(seconds=1))
    Runtime(controlled).tick(run, claim.lease_until + timedelta(seconds=2), Event())
    assert controlled.status(run)["state"] == "SUCCEEDED"
    assert d.cap.result(command["decision_id"])["proposal"] is not None


def test_expiry_after_admission_blocks_new_effect_but_not_committed_reconciliation(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = DecisionHarness(research)
    command, _ = d.command(necessity="NOT_REQUIRED")
    run = d.admit(command)
    pending = deepcopy(command)
    pending["decision_id"] = str(uuid4())
    pending_run = d.admit(pending)
    claim = d.runtime.claim(run, research.clock.now())
    assert claim is not None
    d.runtime.publish(claim, research.clock.now())
    before = d.counts()
    # Inject an expired observation without sleeping or rewriting frozen inputs.
    monkeypatch.setattr(
        decision_infrastructure,
        "check_expiry",
        lambda command, now: check_expiry(command, command.expires_at + timedelta(seconds=1)),
    )
    d.runtime.recover(research.clock.now())
    assert d.runtime.status(run)["state"] == "SUCCEEDED"
    assert d.runtime.status(pending_run)["blocked_reason"] == "INPUT_INTEGRITY"
    assert d.counts() == before


def test_snapshot_corruption_blocks_recovery(research: ResearchHarness) -> None:
    d = DecisionHarness(research)
    command, _ = d.command(necessity="NOT_REQUIRED")
    run = d.admit(command)
    with research.engine.connect() as c:
        key = c.scalar(
            text("SELECT content_key FROM decision.snapshots WHERE decision_id=:id"),
            {"id": command["decision_id"]},
        )
    path = research.cas.root / str(key)
    original = path.read_bytes()
    try:
        path.write_bytes(b"SYNTHETIC corruption")
        d.runtime.recover(research.clock.now())
        assert d.runtime.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
    finally:
        path.write_bytes(original)


def test_cli_restart_and_append_only(research: ResearchHarness) -> None:
    d = DecisionHarness(research)
    command, _ = d.command(necessity="NOT_REQUIRED", proposal=True)
    path = research.cas.root.parent / ("decision-" + str(uuid4()) + ".json")
    path.write_text(json.dumps(command), encoding="utf-8")
    args = [
        "uv",
        "run",
        "--locked",
        "system",
        "decision-submit",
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
    result = subprocess.run(args, env=dict(os.environ), capture_output=True, text=True, check=False)
    output = json.loads(require_private_result(result))
    assert output["state"] == "SUCCEEDED"
    status = subprocess.run(
        [
            "uv",
            "run",
            "--locked",
            "system",
            "decision-status",
            "--run-id",
            output["run_id"],
        ],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert json.loads(require_private_result(status))["artifacts"] == output["artifacts"]
    for table in ("snapshots", "results", "proposals", "publications", "outbox"):
        with research.engine.begin() as c, pytest.raises(DBAPIError):
            c.execute(text(f"DELETE FROM decision.{table}"))
