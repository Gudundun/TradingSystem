"""Offline Thesis and Valuation Branch history replay.

The fake connection below only proves the exact SQL statements and parameters
emitted by the real Owner replay methods. It is not PostgreSQL evidence, and
the synthetic records are not real Thesis, Valuation or research authority.
"""

import hashlib
import inspect
import json
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy.exc import NoResultFound

from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.governance.infrastructure import ScopePolicyHistoryReader
from trading_system.model.infrastructure import GatewayHistoryReader
from trading_system.platform.cas import IntegrityError
from trading_system.platform.secrets import SecretRedactor
from trading_system.research.infrastructure import ResearchHistoryReader
from trading_system.thesis.application import inspect_assessment, record_declarations
from trading_system.thesis.contracts import DEFINITION, ThesisCommand
from trading_system.thesis.infrastructure import ThesisHistoryReader, ThesisStore
from trading_system.thesis.valuation_contracts import (
    METHOD_REF,
    PARAMETER_REF,
    SCENARIO_REF,
    FinalizeCommand,
    ValuationCommand,
)
from trading_system.thesis.valuation_store.infrastructure import (
    ValuationHistoryReader,
    ValuationStore,
    branch_content,
    numeric_result,
)

AS_OF = "2026-12-07T08:00:00+00:00"
CUTOFF = "2026-12-07T08:00:00+00:00"
POLICY_AT = "2026-12-07T07:00:00+00:00"
GENERATED = "2026-12-07T08:00:05+00:00"
EXEC_AT = "2026-12-07T08:05:00+00:00"
BRANCH_AT = "2026-12-07T08:06:00+00:00"

ASSESSMENT_REF = {"object_id": "assessment-1", "version": "1"}
THESIS_REF = {"object_id": "thesis-1", "version": "1"}
REQUIREMENT_REF = {"object_id": "thesis-1:requirement", "version": "1"}
EVIDENCE_REF = {"object_id": "evidence", "version": "2"}
ASSERTION_REF = {"object_id": "assertion-1", "version": "1"}
EXECUTION_ID = "execution-1"
EXECUTION_REF = {"object_id": EXECUTION_ID, "version": "1"}
EXECUTE_SNAPSHOT = "execute-snapshot"
FINALIZE_SNAPSHOT = "finalize-snapshot"
BRANCH_ID = "branch-1"
BRANCH_REF = {"object_id": BRANCH_ID, "version": "1"}
RESULT_ID = "execution-1:result"
RESULT_REF = {"object_id": RESULT_ID, "version": "1"}
RUN = "run-1"
REQUEST = "request-1"
ATTEMPT = "attempt-1"


class _Mappings:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def one(self) -> dict[str, Any]:
        if self._row is None:
            raise NoResultFound("No row was found when one was required")
        return self._row

    def one_or_none(self) -> dict[str, Any] | None:
        return self._row


class _Result:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def mappings(self) -> _Mappings:
        return _Mappings(self._row)


class _Connection:
    def __init__(self) -> None:
        self.thesis_version: dict[str, Any] | None = None
        self.thesis_snapshot: dict[str, Any] | None = None
        self.thesis_requirement: dict[str, Any] | None = None
        self.valuation_inputs: dict[str, dict[str, Any]] = {}
        self.execution: dict[str, Any] | None = None
        self.result: dict[str, Any] | None = None
        self.assertion: dict[str, Any] | None = None
        self.branch: dict[str, Any] | None = None
        self.statements: list[str] = []

    def execute(self, statement: object, parameters: object = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        params = parameters if isinstance(parameters, dict) else {}
        if "FROM thesis.versions v" in sql:
            return _Result(self.thesis_version)
        if "FROM thesis.snapshots" in sql:
            return _Result(self.thesis_snapshot)
        if "FROM thesis.valuation_branches b" in sql:
            return _Result(self.branch)
        if "FROM thesis.valuation_inputs" in sql:
            return _Result(self.valuation_inputs.get(str(params.get("id"))))
        if "FROM thesis.valuation_executions e" in sql:
            return _Result(self.execution)
        if "FROM thesis.valuation_results" in sql:
            return _Result(self.result)
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, parameters: object = None) -> Any:
        sql = str(statement)
        self.statements.append(sql)
        if "FROM thesis.requirements" in sql:
            return self.thesis_requirement
        if "FROM thesis.valuation_assertions" in sql:
            return self.assertion
        raise AssertionError(f"unexpected scalar SQL: {sql}")


class _CAS:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.reads: list[str] = []

    def read(self, key: str) -> bytes:
        self.reads.append(key)
        return self.objects[key]

    def put_bytes(self, value: bytes) -> str:
        raise AssertionError("history reader must not write CAS")


def _encoded(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _assessment() -> dict[str, Any]:
    return {
        "assessment_ref": ASSESSMENT_REF,
        "owner": "research",
        "contract_version": "research.assessment@2",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "scope": {"instrument": "002594.SZ", "period": "2026Q1"},
        "as_of": AS_OF,
        "cutoff_at": CUTOFF,
        "generated_at": GENERATED,
        "validity": "SUPPORTED",
        "validity_scope": "EXACT_FROZEN_INPUTS_ONLY",
        "unknowns": [],
        "contradictions": [],
        "real_strict_pit": "UNKNOWN",
        "evidence_refs": [EVIDENCE_REF],
        "claims": [
            {
                "kind": "SOURCE_REPORTED_FACT",
                "evidence": {
                    "evidence_ref": EVIDENCE_REF,
                    "field": "net_profit",
                    "slot": "current",
                    "state": "VALUE",
                    "value": "10.00",
                    "unit": "元",
                    "page": 1,
                    "quote": "净利润 10.00 元",
                },
            },
            {
                "kind": "SOURCE_REPORTED_FACT",
                "evidence": {
                    "evidence_ref": EVIDENCE_REF,
                    "field": "currency",
                    "slot": "value",
                    "state": "VALUE",
                    "value": "CNY",
                    "page": 1,
                    "quote": "金额币种：CNY",
                },
            },
        ],
        "policy": {
            "evaluation_ref": {"object_id": "policy", "version": "1"},
            "policy_snapshot_ref": {"object_id": "policy-snapshot", "version": "1"},
            "policy_version": POLICY_AT,
            "method": "scope.exact@1",
            "input": {
                "provenance": "SYNTHETIC_TEST",
                "subject_ref": {"object_id": "002594.SZ", "version": "1"},
                "as_of": AS_OF,
            },
            "decision": {"outcome": "PASS"},
            "evaluated_at": POLICY_AT,
        },
        "model_request_id": "gateway-request",
        "model_call_id": "call-1",
        "context_ref": {"object_id": "context", "version": "1"},
        "trace_id": "SYNTHETIC:thesis-history",
    }


class _Ports:
    """Declared test replaces for the real Research and Scope Policy readers."""

    def __init__(self) -> None:
        self.assessment = _assessment()
        self.calls: list[tuple[str, bool]] = []

    def thesis_assessment(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        assert ref == ASSESSMENT_REF
        return deepcopy(self.assessment)

    def research_policy(
        self, transaction: object, evaluation_id: str, *, historical: bool = False
    ) -> dict[str, Any]:
        self.calls.append(("policy", historical))
        if not historical:
            raise AssertionError("history replay must request exact historical policy")
        assert evaluation_id == "policy"
        return deepcopy(self.assessment["policy"])


def _command() -> ThesisCommand:
    return ThesisCommand.model_validate(
        {
            "provenance": "SYNTHETIC_TEST",
            "thesis_id": THESIS_REF["object_id"],
            "assessment_ref": ASSESSMENT_REF,
            "actor": "TEST:operator",
            "hypothesis": "SYNTHETIC unverified hypothesis",
            "requirement": "REQUIRED",
            "requirement_reason": "Explicit TEST requirement",
            "basis_refs": [EVIDENCE_REF],
        }
    )


def _thesis_record(
    ports: _Ports,
) -> tuple[bytes, dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    command = _command()
    inspection = inspect_assessment(
        ports,
        cast(Any, None),
        command.assessment_ref,
        environment="TEST",
        instrument="002594.SZ",
        period="2026Q1",
        as_of=AS_OF,
        cutoff_at=CUTOFF,
    )
    raw = _encoded({"command": command.model_dump(), "inspection": inspection})
    content = record_declarations(command, deepcopy(inspection))
    content.update(
        {
            "input_snapshot_ref": {"object_id": "thesis-snapshot", "version": "1"},
            "generated_at": GENERATED,
            "workflow_run_id": RUN,
            "request_id": REQUEST,
            "attempt_id": ATTEMPT,
        }
    )
    snapshot = {
        "id": "thesis-snapshot",
        "thesis_id": THESIS_REF["object_id"],
        "content_key": "thesis-snapshot",
        "content_hash": hashlib.sha256(raw).hexdigest(),
    }
    version = {
        "id": THESIS_REF["object_id"],
        "snapshot_id": "thesis-snapshot",
        "generated_at": datetime(2026, 12, 7, 8, 0, 5, tzinfo=UTC),
        "content": content,
        "run_id": RUN,
        "request_id": REQUEST,
        "attempt_id": ATTEMPT,
    }
    return raw, content, snapshot, version, content["valuation_requirement"]


def _valuation_command(*, bne: bool) -> ValuationCommand:
    assertion = None
    if bne:
        assertion = {
            "assertion_ref": ASSERTION_REF,
            "kind": "SYNTHETIC_OPERATOR_ASSERTION",
            "statement": "本测试案例在指定Method/Scenario下业务上不可估值",
            "actor": "TEST:operator",
            "reason": "Explicit adopted synthetic BNE case",
            "assessment_ref": ASSESSMENT_REF,
            "evidence_refs": [EVIDENCE_REF],
            "method_ref": METHOD_REF,
            "scenario_ref": SCENARIO_REF,
        }
    return ValuationCommand.model_validate(
        {
            "provenance": "SYNTHETIC_TEST",
            "thesis_ref": THESIS_REF,
            "requirement_ref": REQUIREMENT_REF,
            "profit_ref": EVIDENCE_REF,
            "bne_assertion": assertion,
        }
    )


def _chain(
    *, bne: bool = False
) -> tuple[ValuationHistoryReader, ThesisHistoryReader, _Connection, _CAS, dict[str, Any]]:
    ports = _Ports()
    cas = _CAS({})
    thesis = ThesisHistoryReader(cast(Any, cas), "TEST", ports, ports, SecretRedactor())
    thesis_raw, thesis_content, thesis_snapshot, thesis_version, requirement = _thesis_record(ports)
    cas.objects["thesis-snapshot"] = thesis_raw
    connection = _Connection()
    connection.thesis_version = thesis_version
    connection.thesis_snapshot = thesis_snapshot
    connection.thesis_requirement = requirement
    assert thesis.read(connection, THESIS_REF, historical=True) == thesis_content

    command = _valuation_command(bne=bne)
    frozen = {
        "command": command.model_dump(),
        "thesis": thesis_content,
        "assessment": _assessment(),
        "method_ref": METHOD_REF.copy(),
        "parameter_ref": PARAMETER_REF.copy(),
        "parameter": {"multiple": "10", "dimension": "DIMENSIONLESS"},
        "scenario_ref": SCENARIO_REF.copy(),
    }
    execute_raw = _encoded(frozen)
    cas.objects[EXECUTE_SNAPSHOT] = execute_raw
    execute = ValuationHistoryReader(thesis, "EXECUTE")
    execution = execute._execution_content(  # noqa: SLF001 - exact replay under test
        frozen,
        EXECUTION_ID,
        EXECUTE_SNAPSHOT,
        RUN,
        REQUEST,
        ATTEMPT,
        datetime(2026, 12, 7, 8, 5, tzinfo=UTC),
    )
    connection.valuation_inputs[EXECUTE_SNAPSHOT] = {
        "id": EXECUTE_SNAPSHOT,
        "phase": "EXECUTE",
        "content_key": EXECUTE_SNAPSHOT,
        "content_hash": hashlib.sha256(execute_raw).hexdigest(),
    }
    connection.execution = {
        "id": EXECUTION_ID,
        "snapshot_id": EXECUTE_SNAPSHOT,
        "content": execution,
        "completion_id": "execute-completion",
        "run_id": RUN,
        "request_id": REQUEST,
        "attempt_id": ATTEMPT,
        "generated_at": datetime(2026, 12, 7, 8, 5, tzinfo=UTC),
    }
    if execution["result_ref"] is not None:
        connection.result = {
            "id": RESULT_ID,
            "execution_id": EXECUTION_ID,
            "content": numeric_result(execution),
            "generated_at": datetime(2026, 12, 7, 8, 5, tzinfo=UTC),
        }
    if "assertion" in execution:
        connection.assertion = {
            **execution["assertion"],
            "input_snapshot_ref": execution["input_snapshot_ref"],
        }

    finalize = ValuationHistoryReader(thesis, "FINALIZE")
    finalize_raw = _encoded(
        {
            "command": FinalizeCommand.model_validate(
                {"execution_ref": EXECUTION_REF}
            ).model_dump(),
            "execution": execution,
        }
    )
    cas.objects[FINALIZE_SNAPSHOT] = finalize_raw
    connection.valuation_inputs[FINALIZE_SNAPSHOT] = {
        "id": FINALIZE_SNAPSHOT,
        "phase": "FINALIZE",
        "content_key": FINALIZE_SNAPSHOT,
        "content_hash": hashlib.sha256(finalize_raw).hexdigest(),
    }
    branch = branch_content(
        execution,
        BRANCH_ID,
        FINALIZE_SNAPSHOT,
        RUN,
        REQUEST,
        ATTEMPT,
        datetime(2026, 12, 7, 8, 6, tzinfo=UTC),
    )
    connection.branch = {
        "id": BRANCH_ID,
        "execution_id": EXECUTION_ID,
        "result_id": execution["result_ref"]["object_id"]
        if execution["result_ref"] is not None
        else None,
        "outcome": branch["outcome"],
        "content": branch,
        "generated_at": datetime(2026, 12, 7, 8, 6, tzinfo=UTC),
        "snapshot_id": FINALIZE_SNAPSHOT,
        "attempt_id": ATTEMPT,
        "request_id": REQUEST,
        "run_id": RUN,
    }
    connection.statements.clear()
    cas.reads.clear()
    return finalize, thesis, connection, cas, branch


def test_history_readers_are_engine_free_and_have_no_writes() -> None:
    assert list(inspect.signature(ThesisHistoryReader).parameters) == [
        "cas",
        "environment",
        "assessments",
        "policies",
        "redactor",
    ]
    assert list(inspect.signature(ValuationHistoryReader).parameters) == ["theses", "phase"]
    _, thesis, _, cas, _ = _chain()
    valuation = ValuationHistoryReader(thesis, "FINALIZE")
    assert cast(Any, valuation.cas) is cas
    for reader in (thesis, valuation):
        assert not hasattr(reader, "engine")
        for name in ("freeze", "validate", "publish", "publication", "result", "inspect"):
            assert not hasattr(reader, name)
    assert issubclass(ThesisStore, ThesisHistoryReader)
    assert issubclass(ValuationStore, ValuationHistoryReader)


def test_real_engine_free_owner_composition_is_constructible() -> None:
    cas = cast(Any, _CAS({}))
    models = GatewayHistoryReader(cas, "TEST", SecretRedactor())
    research = ResearchHistoryReader(
        cas,
        "TEST",
        VerifiedCapability(cas, "TEST"),
        ScopePolicyHistoryReader(cas, "TEST", SecretRedactor()),
        models,
        SecretRedactor(),
    )
    thesis = ThesisHistoryReader(
        cas,
        "TEST",
        research,
        ScopePolicyHistoryReader(cas, "TEST", SecretRedactor()),
        SecretRedactor(),
    )
    valuation = ValuationHistoryReader(thesis, "FINALIZE")
    assert not hasattr(research, "engine")
    assert not hasattr(thesis, "engine")
    assert not hasattr(valuation, "engine")
    assert hasattr(research, "thesis_assessment")


def test_thesis_replays_exact_history_on_the_caller_transaction() -> None:
    ports = _Ports()
    cas = _CAS({})
    reader = ThesisHistoryReader(cast(Any, cas), "TEST", ports, ports, SecretRedactor())
    raw, content, snapshot, version, requirement = _thesis_record(ports)
    cas.objects["thesis-snapshot"] = raw
    connection = _Connection()
    connection.thesis_version = version
    connection.thesis_snapshot = snapshot
    connection.thesis_requirement = requirement

    assert reader.read(connection, THESIS_REF, historical=True) == content
    assert "FROM thesis.versions v" in connection.statements[0]
    assert "FROM thesis.snapshots" in connection.statements[1]
    assert "FROM thesis.requirements" in connection.statements[2]
    assert ports.calls == [("policy", True)]
    assert cas.reads == ["thesis-snapshot"]


def test_thesis_history_refuses_live_replay_before_reading() -> None:
    _, reader, connection, _, _ = _chain()
    connection.statements.clear()
    with pytest.raises(ValueError, match="exact historical replay"):
        reader.read(connection, THESIS_REF)
    with pytest.raises(ValueError, match="exact historical replay"):
        reader._load(  # noqa: SLF001 - exact historical entry under test
            cast(Any, connection), {"input_snapshot_ref": THESIS_REF}
        )
    assert connection.statements == []


@pytest.mark.parametrize(
    "ref",
    [
        {"object_id": "thesis-1"},
        {"object_id": "thesis-1", "version": "2"},
        {"object_id": "thesis-1", "version": "1", "extra": True},
    ],
)
def test_thesis_ref_must_be_exact(ref: dict[str, Any]) -> None:
    _, thesis, connection, _, _ = _chain()
    connection.statements.clear()
    with pytest.raises(ValueError):
        thesis.read(connection, ref, historical=True)
    assert connection.statements == []


def test_thesis_missing_version_or_corrupt_snapshot_is_refused() -> None:
    _, thesis, connection, _, _ = _chain()
    connection.thesis_version = None
    with pytest.raises(NoResultFound):
        thesis.read(connection, THESIS_REF, historical=True)

    _, thesis, connection, cas, _ = _chain()
    connection.thesis_snapshot = {
        **cast(dict[str, Any], connection.thesis_snapshot),
        "content_hash": "0" * 64,
    }
    with pytest.raises(IntegrityError, match="snapshot digest mismatch"):
        thesis.read(connection, THESIS_REF, historical=True)
    assert cas.reads


def test_thesis_requirement_or_replay_mismatch_is_refused() -> None:
    _, thesis, connection, _, _ = _chain()
    connection.thesis_requirement = {"object_id": "other"}
    with pytest.raises(IntegrityError, match="Thesis/Requirement replay mismatch"):
        thesis.read(connection, THESIS_REF, historical=True)

    _, thesis, connection, _, _ = _chain()
    version = cast(dict[str, Any], connection.thesis_version)
    version["content"] = {**version["content"], "generated_at": "2026-12-07T08:00:06+00:00"}
    with pytest.raises(IntegrityError):
        thesis.read(connection, THESIS_REF, historical=True)


def test_numeric_branch_reads_exact_execution_result_and_provenance() -> None:
    finalize, _, connection, cas, branch = _chain()

    assert finalize.read(connection, BRANCH_REF, historical=True) == branch
    assert branch["outcome"] == "FORMED"
    assert branch["result_ref"] == RESULT_REF
    assert branch["execution_ref"] == EXECUTION_REF
    assert branch["requirement_ref"] == REQUIREMENT_REF
    assert branch["generated_at"] == BRANCH_AT
    assert any("FROM thesis.valuation_branches b" in sql for sql in connection.statements)
    assert any("FROM thesis.valuation_executions e" in sql for sql in connection.statements)
    assert any("FROM thesis.valuation_results" in sql for sql in connection.statements)
    assert cas.reads == [
        "finalize-snapshot",
        "execute-snapshot",
        "thesis-snapshot",
        "execute-snapshot",
        "thesis-snapshot",
    ]


def test_bne_branch_reads_exact_assertion_and_never_invents_a_result() -> None:
    finalize, _, connection, _, branch = _chain(bne=True)

    assert finalize.read(connection, BRANCH_REF, historical=True) == branch
    assert branch["outcome"] == "BUSINESS_NOT_ESTIMABLE"
    assert branch["result_ref"] is None
    assert connection.result is None
    assert connection.assertion is not None
    assert connection.assertion["assertion_ref"] == ASSERTION_REF
    assert any("FROM thesis.valuation_assertions" in sql for sql in connection.statements)


def test_valuation_history_refuses_live_replay_before_reading() -> None:
    finalize, _, connection, _, _ = _chain()
    connection.statements.clear()
    with pytest.raises(ValueError, match="exact historical replay"):
        finalize.read(connection, BRANCH_REF)
    with pytest.raises(ValueError, match="exact historical replay"):
        finalize._load(  # noqa: SLF001 - exact historical entry under test
            cast(Any, connection), {"input_snapshot_ref": BRANCH_REF}
        )
    assert connection.statements == []


@pytest.mark.parametrize(
    "ref",
    [
        {"object_id": BRANCH_ID},
        {"object_id": BRANCH_ID, "version": "2"},
        {"object_id": BRANCH_ID, "version": "1", "extra": True},
    ],
)
def test_branch_ref_must_be_exact(ref: dict[str, Any]) -> None:
    finalize, _, connection, _, _ = _chain()
    connection.statements.clear()
    with pytest.raises(ValueError):
        finalize.read(connection, ref, historical=True)
    assert connection.statements == []


def test_missing_branch_or_execution_is_refused() -> None:
    finalize, _, connection, _, _ = _chain()
    connection.branch = None
    with pytest.raises(NoResultFound):
        finalize.read(connection, BRANCH_REF, historical=True)

    finalize, _, connection, _, _ = _chain()
    connection.execution = None
    with pytest.raises(NoResultFound):
        finalize.read(connection, BRANCH_REF, historical=True)


@pytest.mark.parametrize(
    "field,value,message",
    [
        ("content", {"consumer_acceptance": "ACCEPTED"}, "execution/Result replay mismatch"),
        ("generated_at", "2026-12-07T08:05:01+00:00", "does not match authoritative instant"),
    ],
)
def test_execution_content_or_time_mismatch_is_refused(
    field: str, value: Any, message: str
) -> None:
    finalize, _, connection, _, _ = _chain()
    execution = cast(dict[str, Any], connection.execution)
    if field == "content":
        execution["content"] = {**execution["content"], **value}
    else:
        execution["content"] = {**execution["content"], "generated_at": value}
    with pytest.raises(IntegrityError, match=message):
        finalize.read(connection, BRANCH_REF, historical=True)


def test_numeric_result_or_identity_mismatch_is_refused() -> None:
    finalize, _, connection, _, _ = _chain()
    result = cast(dict[str, Any], connection.result)
    result["content"] = {**result["content"], "amount": "101.00"}
    with pytest.raises(IntegrityError, match="execution/Result replay mismatch"):
        finalize.read(connection, BRANCH_REF, historical=True)

    finalize, _, connection, _, _ = _chain()
    result = cast(dict[str, Any], connection.result)
    result["id"] = "other-result"
    with pytest.raises(IntegrityError, match="Result identity/time mismatch"):
        finalize.read(connection, BRANCH_REF, historical=True)


def test_bne_assertion_mismatch_is_refused() -> None:
    finalize, _, connection, _, _ = _chain(bne=True)
    connection.assertion = {"assertion_ref": {"object_id": "other", "version": "1"}}
    with pytest.raises(IntegrityError, match="BNE declaration/actual input mismatch"):
        finalize.read(connection, BRANCH_REF, historical=True)


@pytest.mark.parametrize(
    "field,value",
    [
        ("outcome", "BUSINESS_NOT_ESTIMABLE"),
        ("execution_id", "other-execution"),
        ("result_id", "other-result"),
        ("content", {"outcome": "BUSINESS_NOT_ESTIMABLE"}),
    ],
)
def test_branch_lineage_or_outcome_mismatch_is_refused(field: str, value: Any) -> None:
    finalize, _, connection, _, _ = _chain()
    branch = cast(dict[str, Any], connection.branch)
    if field == "content":
        branch["content"] = {**branch["content"], **value}
    else:
        branch[field] = value
    with pytest.raises(IntegrityError, match="Branch identity/lineage replay mismatch"):
        finalize.read(connection, BRANCH_REF, historical=True)


def test_production_stores_keep_their_signatures_and_write_paths() -> None:
    assert list(inspect.signature(ThesisStore).parameters) == [
        "engine",
        "cas",
        "environment",
        "assessments",
        "policies",
        "redactor",
    ]
    assert list(inspect.signature(ValuationStore).parameters) == ["theses", "phase"]
    assert ThesisStore.read is ThesisHistoryReader.read
    assert ValuationStore.read is ValuationHistoryReader.read
    for store, names in (
        (
            ThesisStore,
            ("freeze", "validate", "publish", "publication", "result", "inspect"),
        ),
        (
            ValuationStore,
            ("freeze", "validate", "publish", "publication", "result", "inspect"),
        ),
    ):
        for name in names:
            assert callable(getattr(store, name))
    assert ThesisHistoryReader.definition == DEFINITION
