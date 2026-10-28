"""Real PDF→T04→T07→Fake Gateway→T08→Thesis→Result COMMIT→Branch COMMIT."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from tests.fixtures.t04.pdf_factory import make_pdf
from tests.private_process import require_private_result
from tests.test_evidence import manifest
from tests.test_market_integration import migrate, provision, stop
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from trading_system.de.contracts import DEFINITION as RAW_DEF
from trading_system.de.contracts import OPERATION as RAW_OP
from trading_system.de.infrastructure import EvidenceCapability, stage
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.thesis.contracts import DEFINITION as THESIS_DEF
from trading_system.thesis.contracts import OPERATION as THESIS_OP
from trading_system.thesis.infrastructure import ThesisStore
from trading_system.thesis.valuation_contracts import (
    BRANCH_DEFINITION,
    BRANCH_OPERATION,
    EXEC_DEFINITION,
    EXEC_OPERATION,
    METHOD_REF,
    SCENARIO_REF,
)
from trading_system.thesis.valuation_store.infrastructure import ValuationStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def valuation_env() -> Iterator[dict[str, str]]:
    root, bin_dir, env = provision()
    try:
        migrate(env)
        yield env
    finally:
        stop(root, bin_dir, env)


@pytest.fixture
def research(
    valuation_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> Iterator[ResearchHarness]:
    for key, value in valuation_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    settings = load_settings()
    engine = open_engine(settings, EnvironmentSecrets())
    try:
        yield ResearchHarness(engine, LocalCAS(settings.storage_path / "objects"))
    finally:
        engine.dispose()


@pytest.fixture
def isolated_research(monkeypatch: pytest.MonkeyPatch) -> Iterator[ResearchHarness]:
    # T03 intentionally accepts one immutable RAW document identity, not corrections.
    # Each changed synthetic PDF therefore gets its own TEST database, never an
    # overwrite of the T04 fixture's existing RAW identity or a bypass adapter.
    root, bin_dir, env = provision()
    try:
        migrate(env)
        for key, value in env.items():
            if key.startswith("TS_"):
                monkeypatch.setenv(key, value)
        settings = load_settings()
        engine = open_engine(settings, EnvironmentSecrets())
        try:
            yield ResearchHarness(engine, LocalCAS(settings.storage_path / "objects"))
        finally:
            engine.dispose()
    finally:
        stop(root, bin_dir, env)


class ValuationHarness:
    def __init__(self, h: ResearchHarness) -> None:
        self.h = h
        self.theses = ThesisStore(h.engine, h.cas, "TEST", h.research, h.gov, h.redactor)
        self.execute = ValuationStore(self.theses, "EXECUTE")
        self.finalize = ValuationStore(self.theses, "FINALIZE")
        self.runtime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({THESIS_DEF, EXEC_DEFINITION, BRANCH_DEFINITION}),
            capabilities={
                THESIS_OP: self.theses,
                EXEC_OPERATION: self.execute,
                BRANCH_OPERATION: self.finalize,
            },
        )

    def run(self, definition: str, operation: str, command: dict[str, Any]) -> tuple[str, str]:
        run = self.runtime.admit_operation(
            str(uuid4()), definition, operation, command, BUDGET, self.h.clock.now()
        )
        Runtime(self.runtime).tick(run, self.h.clock.now(), Event())
        status = self.runtime.status(run)
        assert status["state"] == "SUCCEEDED", status
        return run, str(status["requests"][0]["result_ref"])

    def assessment(
        self,
        *,
        currency: str | None = "CNY",
        net_profit: str = "10.00",
        extractor: str = "byd-text-pdf@2",
    ) -> tuple[dict[str, Any], str]:
        h = self.h
        root = h.cas.root.parent / "t09-source"
        root.mkdir(parents=True, exist_ok=True)
        pdf, meta, usage = root / "source.pdf", root / "manifest.json", root / "usage.txt"
        if not pdf.exists():
            pdf.write_bytes(
                make_pdf(
                    currency=currency,
                    metrics={"net_profit": (net_profit, "8.00", "25%")},
                    explanation="SYNTHETIC TEST source",
                )
            )
        meta.write_text(json.dumps(manifest()), encoding="utf-8")
        usage.write_text("SYNTHETIC TEST local permission", encoding="utf-8")
        raw = EvidenceCapability(h.cas, "TEST")
        store = PostgresRuntime(
            h.engine, "TEST", definitions=frozenset({RAW_DEF}), capabilities={RAW_OP: raw}
        )
        run = store.admit_operation(
            str(uuid4()),
            RAW_DEF,
            RAW_OP,
            stage(h.cas, pdf, meta, usage, "TEST"),
            BUDGET,
            h.clock.now(),
        )
        Runtime(store).tick(run, h.clock.now(), Event())
        raw_ref = raw.inspect(h.engine, run)["evidence"][0]["ref"]
        with h.engine.connect() as c:
            current_candidate = c.scalar(
                text("""SELECT id FROM de.extraction_candidates
                WHERE raw_id=:id ORDER BY version DESC LIMIT 1"""),
                {"id": raw_ref["object_id"]},
            )
            current_evidence = c.scalar(
                text("""SELECT max(version) FROM de.structured_evidence
                WHERE id=:id"""),
                {"id": "structured:" + raw_ref["object_id"]},
            )
        _, candidate = h.fin.run(
            h.fin.extraction(
                raw_ref=raw_ref, expected_candidate=current_candidate, extractor_version=extractor
            )
        )
        expected = (
            {"object_id": "structured:" + raw_ref["object_id"], "version": str(current_evidence)}
            if current_evidence
            else None
        )
        _, verified = h.fin.run(h.fin.verification(candidate, expected_evidence=expected))
        _, frozen = h.fin.run(h.fin.freeze(verified["structured_ref"]))
        version, policy = h.policy(frozen)
        member = frozen["context"]["members"][0]["ref"]
        proposal: dict[str, Any] = {
            "schema_version": "research.proposal@1",
            "missing_facts": [],
            "missing_explanations": [],
            "claims": [
                {
                    "evidence_ref": member,
                    "field": "net_profit",
                    "slot": "current",
                    "value": net_profit,
                },
            ],
        }
        if currency is not None:
            proposal["claims"].append(
                {"evidence_ref": member, "field": "currency", "slot": "value", "value": currency}
            )
        assessment = h.finish(h.admit(h.model(frozen, policy, proposal)))
        return assessment, version

    def thesis(self, assessment: dict[str, Any], necessity: str = "REQUIRED") -> dict[str, Any]:
        _, identity = self.run(
            THESIS_DEF,
            THESIS_OP,
            {
                "provenance": "SYNTHETIC_TEST",
                "thesis_id": str(uuid4()),
                "assessment_ref": assessment["assessment_ref"],
                "actor": "TEST:synthetic-operator",
                "hypothesis": "SYNTHETIC unverified test hypothesis",
                "requirement": necessity,
                "requirement_reason": "Explicit TEST case requirement",
                "basis_refs": assessment["evidence_refs"],
            },
        )
        return self.theses.result(identity)

    def command(self, thesis: dict[str, Any], *, bne: bool = False) -> dict[str, Any]:
        assertion = None
        if bne:
            assertion = {
                "assertion_ref": {"object_id": str(uuid4()), "version": "1"},
                "kind": "SYNTHETIC_OPERATOR_ASSERTION",
                "statement": "本测试案例在指定Method/Scenario下业务上不可估值",
                "actor": "TEST:synthetic-operator",
                "reason": "Explicit adopted synthetic BNE case",
                "assessment_ref": thesis["assessment_ref"],
                "evidence_refs": thesis["evidence_refs"],
                "method_ref": METHOD_REF,
                "scenario_ref": SCENARIO_REF,
            }
        return {
            "provenance": "SYNTHETIC_TEST",
            "thesis_ref": thesis["thesis_ref"],
            "requirement_ref": thesis["valuation_requirement"]["requirement_ref"],
            "profit_ref": thesis["evidence_refs"][0],
            "bne_assertion": assertion,
        }

    def counts(self) -> list[int]:
        with self.h.engine.connect() as c:
            return [
                int(c.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
                for table in (
                    "thesis.valuation_executions",
                    "thesis.valuation_results",
                    "thesis.valuation_branches",
                    "thesis.valuation_assertions",
                    "thesis.valuation_publications",
                    "thesis.valuation_outbox",
                    "model.calls",
                )
            ]


def test_actual_result_commits_before_independent_formed_branch(research: ResearchHarness) -> None:
    v = ValuationHarness(research)
    assessment, _ = v.assessment()
    thesis = v.thesis(assessment)
    before = v.counts()
    execute_run, execution_id = v.run(EXEC_DEFINITION, EXEC_OPERATION, v.command(thesis))
    execution = v.execute.result(execution_id)
    # A separate connection sees the committed Result before any Branch exists.
    assert v.counts() == [
        before[0] + 1,
        before[1] + 1,
        before[2],
        before[3],
        before[4] + 1,
        before[5] + 1,
        before[6],
    ]
    with research.engine.connect() as c:
        result = (
            c.execute(
                text("SELECT * FROM thesis.valuation_results WHERE execution_id=:id"),
                {"id": execution_id},
            )
            .mappings()
            .one()
        )
        currency = result["content"]["currency_evidence"]
        assert result["content"]["amount"] == "100.00"
        assert result["content"]["currency"] == "CNY"
        assert result["content"]["unit"] == "元"
        assert currency["evidence_ref"] == thesis["evidence_refs"][0]
        assert "金额币种：CNY" in currency["quote"]
        assert result["content"]["assessment_ref"] == assessment["assessment_ref"]
        assert result["content"]["policy"] == thesis["policy"]
    final_run, branch_id = v.run(
        BRANCH_DEFINITION, BRANCH_OPERATION, {"execution_ref": execution["execution_ref"]}
    )
    branch = v.finalize.result(branch_id)
    assert execute_run != final_run
    assert branch["outcome"] == "FORMED"
    assert branch["result_ref"] == execution["result_ref"]
    assert branch["generated_at"] >= result["generated_at"].isoformat()
    assert branch["consumer_acceptance"] == "UNKNOWN"
    print(
        json.dumps(
            {
                "thesis": thesis["thesis_ref"],
                "assessment": assessment["assessment_ref"],
                "execution": execution["execution_ref"],
                "result": execution["result_ref"],
                "branch": branch["branch_ref"],
                "execute_run": execute_run,
                "finalize_run": final_run,
                "amount": result["content"]["amount"],
            }
        )
    )


def test_bne_actual_scoped_declaration_never_creates_numeric_result(
    isolated_research: ResearchHarness,
) -> None:
    v = ValuationHarness(isolated_research)
    assessment, _ = v.assessment(currency=None)
    thesis = v.thesis(assessment)
    before = v.counts()
    _, execution_id = v.run(EXEC_DEFINITION, EXEC_OPERATION, v.command(thesis, bne=True))
    execution = v.execute.result(execution_id)
    assert execution["result_ref"] is None
    assert execution["outcome"] == "BUSINESS_NOT_ESTIMABLE"
    _, branch_id = v.run(
        BRANCH_DEFINITION, BRANCH_OPERATION, {"execution_ref": execution["execution_ref"]}
    )
    branch = v.finalize.result(branch_id)
    assert branch["outcome"] == "BUSINESS_NOT_ESTIMABLE"
    assert branch["result_ref"] is None
    assert v.counts() == [
        before[0] + 1,
        before[1],
        before[2] + 1,
        before[3] + 1,
        before[4] + 2,
        before[5] + 2,
        before[6],
    ]


@pytest.mark.parametrize(
    "currency,profit,extractor",
    [
        (None, "10.00", "byd-text-pdf@2"),
        ("USD", "10.00", "byd-text-pdf@2"),
        ("CNY", "0", "byd-text-pdf@2"),
        ("CNY", "-1", "byd-text-pdf@2"),
        ("CNY", "10.00", "byd-text-pdf@1"),
    ],
)
def test_actual_invalid_inputs_no_result_no_automatic_bne(
    isolated_research: ResearchHarness,
    currency: str | None,
    profit: str,
    extractor: str,
) -> None:
    research = isolated_research
    v = ValuationHarness(research)
    assessment, _ = v.assessment(currency=currency, net_profit=profit, extractor=extractor)
    thesis = v.thesis(assessment)
    before = v.counts()
    _, identity = v.run(EXEC_DEFINITION, EXEC_OPERATION, v.command(thesis))
    execution = v.execute.result(identity)
    assert execution["result_ref"] is execution["outcome"] is None
    assert execution["business_completed"] is False
    assert v.counts()[1:4] == before[1:4]
    with pytest.raises(ValueError):
        v.runtime.admit_operation(
            str(uuid4()),
            BRANCH_DEFINITION,
            BRANCH_OPERATION,
            {"execution_ref": execution["execution_ref"]},
            BUDGET,
            research.clock.now(),
        )


@pytest.mark.parametrize("necessity", ["NOT_REQUIRED", "UNKNOWN_REQUIREMENT"])
def test_explicit_requirement_records_not_run_without_branch(
    research: ResearchHarness,
    necessity: str,
) -> None:
    v = ValuationHarness(research)
    assessment, _ = v.assessment()
    thesis = v.thesis(assessment, necessity)
    _, identity = v.run(EXEC_DEFINITION, EXEC_OPERATION, v.command(thesis))
    execution = v.execute.result(identity)
    assert execution["necessity"] == necessity
    assert execution["technical_state"] == "NOT_RUN"
    assert execution["business_completed"] is False
    assert execution["result_ref"] is execution["branch_ref"] is None


@pytest.mark.parametrize("phase", ["EXECUTE", "FINALIZE"])
def test_lost_completion_and_revoked_policy_recover_only_committed_exact_effect(
    research: ResearchHarness,
    phase: str,
) -> None:
    v = ValuationHarness(research)
    assessment, version = v.assessment()
    thesis = v.thesis(assessment)
    command = v.command(thesis)
    definition, operation, cap = EXEC_DEFINITION, EXEC_OPERATION, v.execute
    if phase == "FINALIZE":
        _, execution_id = v.run(definition, operation, command)
        command = {"execution_ref": {"object_id": execution_id, "version": "1"}}
        definition, operation, cap = BRANCH_DEFINITION, BRANCH_OPERATION, v.finalize
    key = str(uuid4())
    run = v.runtime.admit_operation(
        key, definition, operation, command, BUDGET, research.clock.now()
    )
    assert (
        v.runtime.admit_operation(key, definition, operation, command, BUDGET, research.clock.now())
        == run
    )
    pending = v.runtime.admit_operation(
        str(uuid4()), definition, operation, command, BUDGET, research.clock.now()
    )
    claim = v.runtime.claim(run, research.clock.now())
    assert claim is not None
    identity = v.runtime.publish(claim, research.clock.now())
    original, before = cap.result(identity), v.counts()
    head = research.gov.head()
    assert head is not None
    research.gov.revoke_test(version, expected_generation=head.generation, **ACTOR)
    restored = ValuationHarness(research)
    restored.runtime.recover(research.clock.now())
    assert restored.runtime.status(run)["state"] == "SUCCEEDED"
    assert restored.runtime.status(pending)["blocked_reason"] == "INPUT_INTEGRITY"
    restored_cap = restored.execute if phase == "EXECUTE" else restored.finalize
    assert restored_cap.result(identity) == original
    assert v.counts() == before


def test_publication_interruption_rolls_back_actual_result_and_recovers(
    research: ResearchHarness,
) -> None:
    v = ValuationHarness(research)
    assessment, _ = v.assessment()
    thesis = v.thesis(assessment)
    run = v.runtime.admit_operation(
        str(uuid4()),
        EXEC_DEFINITION,
        EXEC_OPERATION,
        v.command(thesis),
        BUDGET,
        research.clock.now(),
    )
    claim = v.runtime.claim(run, research.clock.now())
    assert claim is not None
    before = v.counts()

    def fail(*args: Any) -> None:
        if "INSERT INTO thesis.valuation_publications" in str(args[2]):
            raise RuntimeError("SYNTHETIC post-Result/pre-publication crash")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            v.runtime.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    assert v.counts() == before
    controlled = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({EXEC_DEFINITION}),
        capabilities={EXEC_OPERATION: v.execute},
        fixed_test_time=True,
    )
    controlled.recover(claim.lease_until + timedelta(seconds=1))
    assert controlled.status(run)["requests"][0]["state"] == "RETRYABLE_FAILURE"
    Runtime(controlled).tick(run, claim.lease_until + timedelta(seconds=2), Event())
    assert controlled.status(run)["state"] == "SUCCEEDED"
    identity = str(controlled.status(run)["requests"][0]["result_ref"])
    assert v.execute.result(identity)["result_ref"] is not None


def test_source_corruption_blocks_replay_and_new_publication(research: ResearchHarness) -> None:
    v = ValuationHarness(research)
    assessment, _ = v.assessment()
    thesis = v.thesis(assessment)
    pending = v.runtime.admit_operation(
        str(uuid4()),
        EXEC_DEFINITION,
        EXEC_OPERATION,
        v.command(thesis),
        BUDGET,
        research.clock.now(),
    )
    with research.engine.connect() as c:
        key = c.scalar(
            text("""SELECT r.storage_key FROM de.evidence e
            JOIN de.raw_artifacts r ON r.sha256=e.sha256
            JOIN de.extraction_candidates x ON x.raw_id=e.id
            JOIN de.structured_evidence s ON s.candidate_id=x.id WHERE s.id=:id"""),
            {"id": thesis["evidence_refs"][0]["object_id"]},
        )
    assert isinstance(key, str)
    path = research.cas.root / key
    original = path.read_bytes()
    try:
        path.write_bytes(b"SYNTHETIC corruption of currency source")
        v.runtime.recover(research.clock.now())
        assert v.runtime.status(pending)["blocked_reason"] == "INPUT_INTEGRITY"
        with pytest.raises(IntegrityError):
            research.research.result(assessment["assessment_ref"]["object_id"])
    finally:
        path.write_bytes(original)


def test_cli_restarts_and_append_only_valuation_history(research: ResearchHarness) -> None:
    v = ValuationHarness(research)
    assessment, _ = v.assessment()
    thesis = v.thesis(assessment)
    command_file = research.cas.root.parent / ("valuation-" + str(uuid4()) + ".json")
    command_file.write_text(json.dumps(v.command(thesis)), encoding="utf-8")
    args = [
        sys.executable,
        "-m",
        "trading_system.cli",
        "valuation-submit",
        "--command-file",
        str(command_file),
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
        "3",
    ]
    # Installed console entrypoint, run via uv so each call starts a fresh process.
    args = ["uv", "run", "--locked", "system", *args[3:]]
    response = subprocess.run(
        args, env=dict(os.environ), capture_output=True, text=True, check=False
    )
    require_private_result(response)
    first = json.loads(response.stdout.splitlines()[0])
    assert first["state"] == "SUCCEEDED"
    status = subprocess.run(
        ["uv", "run", "--locked", "system", "valuation-status", "--run-id", first["run_id"]],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        check=False,
    )
    require_private_result(status)
    assert json.loads(status.stdout.splitlines()[0])["artifacts"] == first["artifacts"]
    execution = first["artifacts"][0]
    v.run(BRANCH_DEFINITION, BRANCH_OPERATION, {"execution_ref": execution["execution_ref"]})
    for table in (
        "valuation_inputs",
        "valuation_executions",
        "valuation_results",
        "valuation_branches",
        "valuation_publications",
        "valuation_outbox",
    ):
        for sql in (f"DELETE FROM thesis.{table}", f"UPDATE thesis.{table} SET id=id"):
            with pytest.raises(DBAPIError), research.engine.begin() as c:
                c.execute(text(sql))


def test_legacy_assessment_replay_stays_identical_after_currency_v2(
    research: ResearchHarness,
) -> None:
    v = ValuationHarness(research)
    old, _ = v.assessment(extractor="byd-text-pdf@1")
    original = json.dumps(old, sort_keys=True)
    assert old["contract_version"] == "research.assessment@1"
    assert not any(c["evidence"]["field"] == "currency" for c in old["claims"])
    new, _ = v.assessment()
    assert new["contract_version"] == "research.assessment@2"
    assert any(c["evidence"]["field"] == "currency" for c in new["claims"])
    assert (
        json.dumps(research.research.result(old["assessment_ref"]["object_id"]), sort_keys=True)
        == original
    )


@pytest.mark.parametrize(
    "attack", ["text", "assessment", "evidence", "method", "scenario", "actor"]
)
def test_bne_rejects_unbound_or_unapproved_declaration(
    research: ResearchHarness,
    attack: str,
) -> None:
    v = ValuationHarness(research)
    assessment, _ = v.assessment()
    command = v.command(v.thesis(assessment), bne=True)
    assertion = command["bne_assertion"]
    if attack == "text":
        assertion["statement"] = "Model timeout therefore impossible to value"
    elif attack == "assessment":
        assertion["assessment_ref"] = {"object_id": "wrong", "version": "1"}
    elif attack == "evidence":
        assertion["evidence_refs"] = [{"object_id": "wrong", "version": "1"}]
    elif attack in {"method", "scenario"}:
        assertion[attack + "_ref"] = {"object_id": "unapproved", "version": "1"}
    else:
        assertion["actor"] = " "
    before = v.counts()
    with pytest.raises(ValueError):
        v.runtime.admit_operation(
            str(uuid4()), EXEC_DEFINITION, EXEC_OPERATION, command, BUDGET, research.clock.now()
        )
    assert v.counts() == before
