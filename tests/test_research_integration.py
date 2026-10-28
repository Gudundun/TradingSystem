"""Real PostgreSQL T04→T07→T06→T08, using synthetic bytes and local Fake only."""

import copy
import io
import json
import sys
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.test_extraction_integration import Harness
from tests.test_extraction_integration import t04_env as t04_env
from tests.test_market_integration import migrate, private, provision, stop
from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.de.verified_contracts import DEFINITION as DE_DEF
from trading_system.de.verified_contracts import OPERATION as DE_OP
from trading_system.governance.contracts import DEFINITION as GOV_DEF
from trading_system.governance.contracts import METHOD as GOV_METHOD
from trading_system.governance.contracts import OPERATION as GOV_OP
from trading_system.governance.contracts import ScopeParameters
from trading_system.governance.evaluator import evaluate_scope
from trading_system.governance.infrastructure import GovernanceStore
from trading_system.model.application import Command
from trading_system.model.contracts import DEFINITION as MODEL_DEF
from trading_system.model.contracts import OPERATION as MODEL_OP
from trading_system.model.infrastructure import GatewayCapability, stage
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.observability import StructuredLogger
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.research.contracts import DEFINITION, OPERATION
from trading_system.research.infrastructure import ResearchStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration
BUDGET = ExecutionPolicy(3, 600, 30, 0)
ACTOR = {"actor": "SYNTHETIC_TEST_OPERATOR", "reason": "SYNTHETIC_TEST_ONLY"}


class ResearchHarness:
    def __init__(self, engine: Engine, cas: LocalCAS) -> None:
        self.engine, self.cas = engine, cas
        self.clock, self.redactor = SystemClock(), SecretRedactor()
        self.de = VerifiedCapability(cas, "TEST")
        self.gov = GovernanceStore(engine, cas, "TEST", {GOV_METHOD: evaluate_scope}, self.redactor)
        self.gateway = GatewayCapability(
            engine,
            cas,
            "TEST",
            self.clock,
            StructuredLogger(io.StringIO(), self.clock, self.redactor),
            self.redactor,
        )
        self.research = ResearchStore(
            engine, cas, "TEST", self.de, self.gov, self.gateway, self.redactor
        )
        self.store = PostgresRuntime(
            engine,
            "TEST",
            definitions=frozenset({DEFINITION, DE_DEF, GOV_DEF, MODEL_DEF}),
            capabilities={
                OPERATION: self.research,
                DE_OP: self.de,
                GOV_OP: self.gov,
                MODEL_OP: self.gateway,
            },
        )
        self.fin = Harness(engine, self.de, self.store)

    def execute(self, definition: str, operation: str, inputs: dict[str, Any]) -> tuple[str, str]:
        run = self.store.admit_operation(
            str(uuid4()), definition, operation, inputs, BUDGET, self.clock.now()
        )
        Runtime(self.store).tick(run, self.clock.now(), Event())
        status = self.store.status(run)
        assert status["state"] == "SUCCEEDED", status
        return run, str(status["requests"][0]["result_ref"])

    def context(self) -> dict[str, Any]:
        _, candidate = self.fin.run(self.fin.extraction())
        _, verified = self.fin.run(self.fin.verification(candidate))
        _, frozen = self.fin.run(self.fin.freeze(verified["structured_ref"]))
        return frozen

    def policy(
        self,
        frozen: dict[str, Any],
        *,
        allow: bool = True,
        subject: str = "002594.SZ",
        as_of: str | None = None,
    ) -> tuple[str, str]:
        version = str(uuid4())
        self.gov.register(
            version,
            ScopeParameters.model_validate(
                {
                    "provenance": "SYNTHETIC_TEST",
                    "allowed": [{"object_id": subject, "version": "1"}] if allow else [],
                    "denied": [] if allow else [{"object_id": subject, "version": "1"}],
                    "unlisted_behavior": "INDETERMINATE",
                }
            ),
            method=GOV_METHOD,
            **ACTOR,
        )
        self.gov.approve_test(version, **ACTOR)
        head = self.gov.head()
        assert head is not None
        self.gov.activate_test(version, expected_generation=head.generation, **ACTOR)
        _, result = self.execute(
            GOV_DEF,
            GOV_OP,
            {
                "provenance": "SYNTHETIC_TEST",
                "subject_ref": {"object_id": subject, "version": "1"},
                "as_of": as_of or frozen["context"]["requested_as_of"],
                "evaluation_type": "DECISION_PREFLIGHT",
            },
        )
        return version, result

    def proposal(self, frozen: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema_version": "research.proposal@1",
            "claims": [
                {
                    "evidence_ref": frozen["context"]["members"][0]["ref"],
                    "field": "revenue",
                    "slot": "current",
                    "value": "0",
                }
            ],
            "missing_facts": [],
            "missing_explanations": [],
        }

    def model(
        self,
        frozen: dict[str, Any],
        policy: str,
        proposal: dict[str, Any] | None = None,
        command: Command | None = None,
    ) -> str:
        command = command or self.research.prepare(
            frozen["context_ref"], policy, proposal or self.proposal(frozen), str(uuid4())
        )
        inputs = stage(self.engine, self.cas, command, "TEST", self.redactor)
        run, _ = self.execute(MODEL_DEF, MODEL_OP, inputs)
        return str(self.store.status(run)["requests"][0]["id"])

    def admit(self, model: str, key: str | None = None) -> str:
        return self.store.admit_operation(
            key or str(uuid4()),
            DEFINITION,
            OPERATION,
            {"model_request_id": model},
            BUDGET,
            self.clock.now(),
        )

    def finish(self, run: str) -> dict[str, Any]:
        Runtime(self.store).tick(run, self.clock.now(), Event())
        status = self.store.status(run)
        assert status["state"] == "SUCCEEDED", status
        return self.research.result(str(status["requests"][0]["result_ref"]))


@pytest.fixture
def research(t04_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[ResearchHarness]:
    for key, value in t04_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    settings = load_settings()
    engine = open_engine(settings, EnvironmentSecrets())
    try:
        yield ResearchHarness(engine, LocalCAS(settings.storage_path / "objects"))
    finally:
        engine.dispose()


def test_formal_application_idempotency_and_exact_replay(research: ResearchHarness) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(frozen)
    model = h.model(frozen, policy)
    key = str(uuid4())
    run = h.admit(model, key)
    assert h.admit(model, key) == run
    result = h.finish(run)
    assert result["claims"][0]["evidence"]["value"] == "0"
    assert result["claims"][0]["evidence"]["evidence_ref"] == frozen["context"]["members"][0]["ref"]
    assert result["context_ref"] == frozen["context_ref"]
    assert result["model_request_id"] == model
    # A new root and newer Context/Policy cannot rewrite the historical assessment.
    h.context()
    h.policy(frozen, allow=False)
    restored = ResearchHarness(h.engine, h.cas)
    assert restored.research.result(result["assessment_ref"]["object_id"]) == result
    assert h.admit(model, key) == run
    assert restored.finish(run) == result
    with pytest.raises(IntegrityError):
        h.admit(model)  # same actual ModelRun cannot generate another authority
    with h.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM research.assessments WHERE run_id=:run"), {"run": run}
            )
            == 1
        )
    print(
        json.dumps(
            {
                "run": run,
                "assessment": result["assessment_ref"],
                "context": result["context_ref"],
                "model": model,
            }
        )
    )


@pytest.mark.parametrize(
    "attack", ["outside", "wrong_version", "wrong_value", "assertion", "empty"]
)
def test_fake_candidates_cannot_become_unsupported_facts(
    research: ResearchHarness, attack: str
) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(frozen)
    proposal = h.proposal(frozen)
    candidate = proposal["claims"][0]
    if attack == "outside":
        candidate["evidence_ref"]["object_id"] = "not-in-context"
    elif attack == "wrong_version":
        candidate["evidence_ref"]["version"] = "9999"
    elif attack == "wrong_value":
        candidate["value"] = "99999999"
    elif attack == "assertion":
        candidate["assertion"] = "Global monopoly because a valid citation is attached"
    else:
        proposal["claims"] = []
    model = h.model(frozen, policy, proposal)
    result = h.finish(h.admit(model))
    assert result["claims"] == []
    assert result["outcome"] == "INCONCLUSIVE"
    assert all(r["route"] == "MAIN" and r["state"] == "PENDING" for r in result["requests"])


@pytest.mark.parametrize("attack", ["deny", "subject", "time"])
def test_ineligible_policy_cannot_prepare_model(research: ResearchHarness, attack: str) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(
        frozen,
        allow=attack != "deny",
        subject="other" if attack == "subject" else "002594.SZ",
        as_of="2020-01-01T00:00:00+00:00" if attack == "time" else None,
    )
    with pytest.raises(ValueError):
        h.research.prepare(frozen["context_ref"], policy, h.proposal(frozen), str(uuid4()))


def test_forged_context_inside_actual_model_snapshot_is_refused(research: ResearchHarness) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(frozen)
    command = h.research.prepare(frozen["context_ref"], policy, h.proposal(frozen), str(uuid4()))
    changed = copy.deepcopy(command.input)
    changed["context"]["members"][0]["content"]["facts"]["fixture"] = False
    model = h.model(frozen, policy, command=command.model_copy(update={"input": changed}))
    with pytest.raises(ValueError):
        h.admit(model)


def test_revocation_blocks_unpublished_but_preserves_history(research: ResearchHarness) -> None:
    h = research
    frozen = h.context()
    version, policy = h.policy(frozen)
    published = h.finish(h.admit(h.model(frozen, policy)))
    pending = h.admit(h.model(frozen, policy))
    head = h.gov.head()
    assert head is not None
    h.gov.revoke_test(version, expected_generation=head.generation, **ACTOR)
    Runtime(h.store).tick(pending, h.clock.now(), Event())
    assert h.store.status(pending)["blocked_reason"] == "INPUT_INTEGRITY"
    assert h.research.inspect(pending) == []
    assert h.research.result(published["assessment_ref"]["object_id"]) == published


def test_transaction_rollback_recovery_and_lost_completion(research: ResearchHarness) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(frozen)
    run = h.admit(h.model(frozen, policy))
    claim = h.store.claim(run, h.clock.now())
    assert claim is not None

    def crash(_c: Any, _cursor: Any, statement: str, _params: Any, _ctx: Any, _many: Any) -> None:
        if "INSERT INTO research.outbox" in statement:
            raise RuntimeError("SYNTHETIC_CRASH_BEFORE_OUTBOX")

    event.listen(h.engine, "before_cursor_execute", crash)
    try:
        with pytest.raises(RuntimeError, match="SYNTHETIC_CRASH"):
            h.store.publish(claim, h.clock.now())
    finally:
        event.remove(h.engine, "before_cursor_execute", crash)
    assert h.research.inspect(run) == []
    h.store.publish(claim, h.clock.now())
    # Publication committed, process lost completion acknowledgement. Recovery reconciles it.
    restored = ResearchHarness(h.engine, h.cas)
    restored.store.recover(h.clock.now())
    result = restored.finish(run)
    assert len(result["claims"]) == 1
    assert len(h.research.inspect(run)) == 1


def test_committed_publication_reconciles_after_policy_revocation(
    research: ResearchHarness,
) -> None:
    h = research
    frozen = h.context()
    version, policy = h.policy(frozen)
    model = h.model(frozen, policy)
    run = h.admit(model)
    unpublished = h.admit(h.model(frozen, policy))
    claim = h.store.claim(run, h.clock.now())
    assert claim is not None
    assessment_id = h.store.publish(claim, h.clock.now())
    original = h.research.result(assessment_id)

    def counts() -> tuple[int, ...]:
        with h.engine.connect() as c:
            return tuple(
                int(c.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
                for table in (
                    "research.assessments",
                    "research.publications",
                    "research.outbox",
                    "model.calls",
                )
            )

    before = counts()
    head = h.gov.head()
    assert head is not None
    h.gov.revoke_test(version, expected_generation=head.generation, **ACTOR)
    restored = ResearchHarness(h.engine, h.cas)
    restored.store.recover(h.clock.now())
    status = restored.store.status(run)
    assert status["state"] == "SUCCEEDED", status
    assert status["blocked_reason"] is None
    assert status["requests"][0]["result_ref"] == assessment_id
    assert restored.finish(run) == original
    assert restored.store.status(unpublished)["blocked_reason"] == "INPUT_INTEGRITY"
    assert restored.research.inspect(unpublished) == []
    assert counts() == before
    print(
        json.dumps(
            {
                "run": run,
                "assessment": assessment_id,
                "recovered": status["state"],
                "counts": before,
            }
        )
    )


def test_expired_attempt_and_corrupt_snapshot_fail_closed(research: ResearchHarness) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(frozen)
    run = h.admit(h.model(frozen, policy))
    controlled = PostgresRuntime(
        h.engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        capabilities={OPERATION: h.research},
        fixed_test_time=True,
    )
    claim = controlled.claim(run, h.clock.now())
    assert claim is not None
    with pytest.raises(LeaseLost):
        controlled.publish(claim, claim.lease_until + timedelta(seconds=1))
    assert h.research.inspect(run) == []
    with h.engine.connect() as c:
        key = str(
            c.scalar(
                text("""SELECT content_key FROM research.snapshots s
        JOIN workflow.runs r ON r.specification->'inputs'->'input_snapshot_ref'->>'object_id'=s.id
        WHERE r.id=:run"""),
                {"run": run},
            )
        )
    path = h.cas.root / key
    # LocalCAS key is a relative content path; retain bytes and restore after failure injection.
    original = path.read_bytes()
    try:
        path.write_bytes(b"SYNTHETIC_CORRUPTION")
        h.store.recover(h.clock.now())
        assert h.store.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
    finally:
        path.write_bytes(original)


def test_history_tables_refuse_update_and_delete(research: ResearchHarness) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(frozen)
    h.finish(h.admit(h.model(frozen, policy)))
    for table in ("snapshots", "assessments", "publications", "outbox"):
        for action in ("DELETE FROM", "UPDATE"):
            sql = f"{action} research.{table}"
            if action == "UPDATE":
                sql += " SET id=id"
            with pytest.raises(DBAPIError), h.engine.begin() as c:
                c.execute(text(sql))


def test_research_cli_status_and_prepare(
    research: ResearchHarness, t04_env: dict[str, str], tmp_path: Path
) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(frozen)
    prepare = tmp_path / "prepare.json"
    prepare.write_text(
        json.dumps(
            {
                "context_ref": frozen["context_ref"],
                "policy_evaluation_id": policy,
                "synthetic_proposal": h.proposal(frozen),
                "trace_id": str(uuid4()),
            }
        )
    )
    command = json.loads(
        private(
            ["uv", "run", "--locked", "system", "research-prepare", "--command-file", str(prepare)],
            t04_env,
        )
    )
    assert command["mode"] == "research_proposal"
    model = h.model(frozen, policy)
    command_file = tmp_path / "assessment.json"
    command_file.write_text(json.dumps({"model_request_id": model}))
    submitted = json.loads(
        private(
            [
                "uv",
                "run",
                "--locked",
                "system",
                "research-submit",
                "--key",
                str(uuid4()),
                "--command-file",
                str(command_file),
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
            ],
            t04_env,
        )
    )
    run = submitted["run_id"]
    expected = h.research.inspect(run)[0]
    assert submitted["assessments"] == [expected]
    result = json.loads(
        private(["uv", "run", "--locked", "system", "research-status", "--run-id", run], t04_env)
    )
    assert result["assessments"] == [expected]
    resumed = json.loads(
        private(
            ["uv", "run", "--locked", "system", "research-resume", "--run-id", run, "--limit", "1"],
            t04_env,
        )
    )
    assert resumed["assessments"] == [expected]


def test_restart_after_unpublished_attempt_and_formal_requests(research: ResearchHarness) -> None:
    h = research
    frozen = h.context()
    _, policy = h.policy(frozen)
    proposal = h.proposal(frozen)
    proposal.update(
        {
            "missing_facts": ["Additional verified period required"],
            "missing_explanations": ["Explain current vs prior conversion"],
        }
    )
    model = h.model(frozen, policy, proposal)
    run = h.store.admit_operation(
        str(uuid4()),
        DEFINITION,
        OPERATION,
        {"model_request_id": model},
        ExecutionPolicy(3, 600, 0.2, 0),
        h.clock.now(),
    )
    claim = h.store.claim(run, h.clock.now())
    assert claim is not None
    # Simulate process loss before any owner publication, allow the real lease to expire.
    Event().wait(0.25)
    restored = ResearchHarness(h.engine, h.cas)
    # T02 first records confirmed absence, then a subsequent tick admits retry.
    restored.store.recover(h.clock.now())
    assert restored.store.status(run)["requests"][0]["state"] == "RETRYABLE_FAILURE"
    result = restored.finish(run)
    assert {r["kind"] for r in result["requests"]} == {
        "ContextExpansionRequest",
        "FollowUpResearchRequest",
    }
    assert result["attempt_id"] != claim.attempt_id
    assert all(r["assessment_ref"] == result["assessment_ref"] for r in result["requests"])
    with h.engine.connect() as c:
        assert (
            c.scalar(text("SELECT count(*) FROM model.calls WHERE model_run_id=:id"), {"id": model})
            == 1
        )


def test_0007_upgrade_retains_history_and_empty_reentrant() -> None:
    root, binary, env = provision()
    try:
        migrate(env, "0007_governance")
        script = """from datetime import UTC,datetime
from threading import Event
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.application import Runtime
e=open_engine(load_settings(),EnvironmentSecrets());s=PostgresRuntime(e,'TEST');n=datetime.now(UTC)
r=s.admit('t08-preserve-t02',7,ExecutionPolicy(3,600,30,0),n)
for _ in range(2): Runtime(s).tick(r,n,Event())
assert s.status(r)['state']=='SUCCEEDED'
print(s.status(r));e.dispose()
"""
        before = private([sys.executable, "-c", script], env)
        migrate(env)
        migrate(env)
        assert private([sys.executable, "-c", script], env) == before
    finally:
        stop(root, binary, env)
