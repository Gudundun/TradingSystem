"""T09 real TEST persistence/recovery with exact T08/T07 inputs; no valuation execution."""

from datetime import timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from tests.test_research_integration import research as research
from tests.test_research_integration import t04_env as t04_env
from trading_system.de.verified_contracts import (
    DEFINITION as FIN_DEF,
)
from trading_system.de.verified_contracts import (
    OPERATION as FIN_OP,
)
from trading_system.de.verified_contracts import (
    parse_command,
)
from trading_system.thesis.contracts import DEFINITION, OPERATION
from trading_system.thesis.infrastructure import ThesisStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import LeaseLost
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def setup(
    h: ResearchHarness, necessity: str = "UNKNOWN_REQUIREMENT"
) -> tuple[ThesisStore, PostgresRuntime, dict[str, Any], str]:
    frozen = h.context()
    version, policy = h.policy(frozen)
    assessment = h.finish(h.admit(h.model(frozen, policy)))
    thesis = ThesisStore(h.engine, h.cas, "TEST", h.research, h.gov, h.redactor)
    runtime = PostgresRuntime(
        h.engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: thesis}
    )
    command = {
        "provenance": "SYNTHETIC_TEST",
        "thesis_id": str(uuid4()),
        "assessment_ref": assessment["assessment_ref"],
        "actor": "SYNTHETIC_TEST_OPERATOR",
        "hypothesis": "SYNTHETIC unverified hypothesis, no investment conclusion",
        "requirement": necessity,
        "requirement_reason": "Explicit synthetic fixture declaration, not inferred from gaps",
        "basis_refs": assessment["evidence_refs"],
    }
    return thesis, runtime, command, version


def admit(
    h: ResearchHarness, runtime: PostgresRuntime, command: dict[str, Any], key: str | None = None
) -> str:
    return runtime.admit_operation(
        key or str(uuid4()), DEFINITION, OPERATION, command, BUDGET, h.clock.now()
    )


def counts(h: ResearchHarness) -> list[int]:
    with h.engine.connect() as c:
        return [
            int(c.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
            for table in (
                "thesis.versions",
                "thesis.requirements",
                "thesis.publications",
                "thesis.outbox",
                "model.calls",
            )
        ]


@pytest.mark.parametrize("necessity", ["REQUIRED", "NOT_REQUIRED", "UNKNOWN_REQUIREMENT"])
def test_actual_records_idempotency_and_history_without_valuation(
    research: ResearchHarness,
    necessity: str,
) -> None:
    h = research
    thesis, runtime, command, _ = setup(h, necessity)
    key = str(uuid4())
    run = admit(h, runtime, command, key)
    assert admit(h, runtime, command, key) == run
    before = counts(h)
    Runtime(runtime).tick(run, h.clock.now(), Event())
    assert runtime.status(run)["state"] == "SUCCEEDED"
    result = thesis.result(command["thesis_id"])
    assert result["assessment_ref"] == command["assessment_ref"]
    assert result["valuation_requirement"]["necessity"] == necessity
    assert result["valuation_requirement"]["basis_refs"] == command["basis_refs"]
    assert result["hypothesis"]["truth"] == "UNVERIFIED"
    assert result["consumer_acceptance"] == "UNKNOWN"
    assert result["valuation_execution"] == "NOT_RUN"
    assert result["valuation_business_completed"] is False
    assert result["valuation_branch_ref"] is result["valuation_result_ref"] is None
    assert counts(h) == [n + 1 for n in before[:4]] + [before[4]]
    again = counts(h)
    Runtime(runtime).tick(run, h.clock.now(), Event())
    assert counts(h) == again
    assert thesis.result(command["thesis_id"]) == result
    with pytest.raises(IntegrityError):
        admit(h, runtime, command)  # same business identity cannot publish another version 1


def test_committed_thesis_lost_completion_then_policy_revocation(research: ResearchHarness) -> None:
    h = research
    thesis, runtime, command, version = setup(h)
    run = admit(h, runtime, command)
    pending = admit(h, runtime, {**command, "thesis_id": str(uuid4())})
    claim = runtime.claim(run, h.clock.now())
    assert claim is not None
    runtime.publish(claim, h.clock.now())
    original = thesis.result(command["thesis_id"])
    before = counts(h)
    head = h.gov.head()
    assert head is not None
    h.gov.revoke_test(version, expected_generation=head.generation, **ACTOR)
    restored = ThesisStore(h.engine, h.cas, "TEST", h.research, h.gov, h.redactor)
    runtime = PostgresRuntime(
        h.engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: restored}
    )
    runtime.recover(h.clock.now())
    assert runtime.status(run)["state"] == "SUCCEEDED"
    assert runtime.status(run)["requests"][0]["result_ref"] == command["thesis_id"]
    assert runtime.status(pending)["blocked_reason"] == "INPUT_INTEGRITY"
    assert restored.result(command["thesis_id"]) == original
    assert counts(h) == before
    with pytest.raises(ValueError):
        admit(h, runtime, {**command, "thesis_id": str(uuid4())})


def test_real_rollback_and_expired_attempt_do_not_complete_business(
    research: ResearchHarness,
) -> None:
    h = research
    thesis, runtime, command, _ = setup(h)
    run = admit(h, runtime, command)
    claim = runtime.claim(run, h.clock.now())
    assert claim is not None
    before = counts(h)

    def fail(*args: Any) -> None:
        if "INSERT INTO thesis.publications" in str(args[2]):
            raise RuntimeError("SYNTHETIC publication interruption")

    event.listen(h.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            runtime.publish(claim, h.clock.now())
    finally:
        event.remove(h.engine, "before_cursor_execute", fail)
    assert counts(h) == before
    controlled = PostgresRuntime(
        h.engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        capabilities={OPERATION: thesis},
        fixed_test_time=True,
    )
    with pytest.raises(LeaseLost):
        controlled.publish(claim, claim.lease_until + timedelta(seconds=1))
    controlled.recover(claim.lease_until + timedelta(seconds=1))
    assert controlled.status(run)["requests"][0]["state"] == "RETRYABLE_FAILURE"
    assert counts(h) == before
    Runtime(controlled).tick(run, claim.lease_until + timedelta(seconds=2), Event())
    assert controlled.status(run)["state"] == "SUCCEEDED"
    result = thesis.result(command["thesis_id"])
    assert result["valuation_business_completed"] is False
    assert result["valuation_execution"] == "NOT_RUN"


def test_append_only_tables(research: ResearchHarness) -> None:
    h = research
    _, runtime, command, _ = setup(h)
    run = admit(h, runtime, command)
    Runtime(runtime).tick(run, h.clock.now(), Event())
    for table in ("snapshots", "versions", "requirements", "publications", "outbox"):
        for sql in (f"DELETE FROM thesis.{table}", f"UPDATE thesis.{table} SET id=id"):
            with pytest.raises(DBAPIError), h.engine.begin() as c:
                c.execute(text(sql))


def test_legacy_extraction_intake_shape_reuses_original_key(research: ResearchHarness) -> None:
    h = research
    command = h.fin.extraction()
    original = parse_command(command).model_dump(mode="json")
    original.pop("extractor_version", None)  # exact serialized shape before this addition
    key = str(uuid4())
    run = h.store.admit_operation(key, FIN_DEF, FIN_OP, original, BUDGET, h.clock.now())
    restored = parse_command(command).model_dump(mode="json")
    assert "extractor_version" not in restored
    assert h.store.admit_operation(key, FIN_DEF, FIN_OP, restored, BUDGET, h.clock.now()) == run


@pytest.mark.parametrize(
    "change",
    [
        {"requirement": "BUSINESS_NOT_ESTIMABLE"},
        {"requirement": "FORMED"},
        {"basis_refs": []},
        {"requirement_reason": " "},
        {"basis_refs": [{"object_id": "wrong", "version": "1"}]},
    ],
)
def test_no_admission_for_unadopted_branch_or_missing_basis(
    research: ResearchHarness,
    change: dict[str, Any],
) -> None:
    h = research
    _, runtime, command, _ = setup(h)
    before = counts(h)
    with pytest.raises(ValueError):
        admit(h, runtime, {**command, **change})
    assert counts(h) == before
