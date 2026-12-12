"""Offline checks for the bounded Main Monitoring history recovery primitive."""

from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg.pq import TransactionStatus
from sqlalchemy import Connection
from sqlalchemy.exc import NoResultFound

from trading_system.decision.contracts import DEFINITION as DECISION_DEFINITION
from trading_system.monitoring.contracts import digest, encoded
from trading_system.platform import maintenance_recovery_checks
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    MONITORING_REVISION,
    MonitoringMainHistoryIntegrityError,
    verify_monitoring_main_history,
)
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.monitoring.infrastructure import (
    CHILD_OPERATION,
    DEFINITION,
    OPERATION,
    MonitoringMain,
    MonitoringMainHistoryReader,
    MonitoringReevaluation,
    intake,
)

TRIGGER_ID = "trigger-main-1"
INSTRUMENT = "TEST:002594.SZ"
OBSERVED = datetime(2026, 11, 25, 8, tzinfo=UTC)
PUBLISHED = OBSERVED + timedelta(minutes=1)
RUN_ID = "run-main"
REQUEST_ID = "request-main"
ATTEMPT_ID = "attempt-main"
COMPLETION_ID = "completion-main"
CHILD_RUN_ID = "run-child"
CHILD_REQUEST_ID = "request-child"
CHILD_ATTEMPT_ID = "attempt-child"
CHILD_PUBLICATION_ID = "publication-child"
SNAPSHOT_ID = "snapshot-child"


class _Scalars:
    def __init__(self, values: Sequence[object]) -> None:
        self._values = values

    def __iter__(self) -> Iterator[object]:
        return iter(self._values)

    def all(self) -> Sequence[object]:
        return self._values


class _Mappings:
    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = rows

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        return iter(self._rows)

    def all(self) -> Sequence[Mapping[str, Any]]:
        return self._rows

    def one(self) -> Mapping[str, Any]:
        if len(self._rows) != 1:
            raise NoResultFound("expected exactly one row")
        return self._rows[0]

    def one_or_none(self) -> Mapping[str, Any] | None:
        if len(self._rows) > 1:
            raise NoResultFound("expected at most one row")
        return self._rows[0] if self._rows else None


class _Result:
    def __init__(
        self,
        *,
        scalar_value: object = None,
        scalar_values: Sequence[object] = (),
        rows: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self._scalar = scalar_value
        self._scalars = scalar_values
        self._mappings = _Mappings(rows)

    def scalar(self) -> object:
        return self._scalar

    def scalars(self) -> _Scalars:
        return _Scalars(self._scalars)

    def mappings(self) -> _Mappings:
        return self._mappings


class _MainConnection:
    def __init__(
        self,
        *,
        triggers: Sequence[str] = (),
        inputs: Sequence[Mapping[str, Any]] = (),
        requests: Sequence[Mapping[str, Any]] = (),
        outbox: Sequence[Mapping[str, Any]] = (),
        runs: Mapping[str, Mapping[str, Any]] | None = None,
        workflow_requests: Mapping[str, Mapping[str, Any]] | None = None,
        attempts: Mapping[str, Mapping[str, Any]] | None = None,
        snapshots: Mapping[str, Mapping[str, Any]] | None = None,
        results: Mapping[str, Mapping[str, Any]] | None = None,
        publications: Mapping[str, Mapping[str, Any]] | None = None,
        decision_outbox: Mapping[str, Mapping[str, Any]] | None = None,
        revision: str = MONITORING_REVISION,
        missing_tables: frozenset[str] = frozenset(),
    ) -> None:
        self.triggers = tuple(triggers)
        self.inputs = {str(row["id"]): row for row in inputs}
        self.requests = {str(row["id"]): row for row in requests}
        self.outbox = tuple(outbox)
        self.runs = {} if runs is None else dict(runs)
        self.workflow_requests = {} if workflow_requests is None else dict(workflow_requests)
        self.attempts = {} if attempts is None else dict(attempts)
        self.snapshots = {} if snapshots is None else dict(snapshots)
        self.results = {} if results is None else dict(results)
        self.publications = {} if publications is None else dict(publications)
        self.decision_outbox = {} if decision_outbox is None else dict(decision_outbox)
        self.revision = revision
        self.missing_tables = missing_tables
        self.closed = False
        self.invalidated = False
        self.virtual_transaction = "43:3/27"
        self.statements: list[str] = []
        self.dialect = SimpleNamespace(name="postgresql", driver="psycopg")
        self.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(
                autocommit=False,
                info=SimpleNamespace(transaction_status=TransactionStatus.INTRANS),
            )
        )

    def in_transaction(self) -> bool:
        return True

    def execute(self, statement: object, params: object = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if "transaction_read_only" in sql:
            return _Result(scalar_value="on")
        if "transaction_isolation" in sql:
            return _Result(scalar_value="repeatable read")
        if "FROM public.alembic_version" in sql:
            return _Result(scalar_values=(self.revision,))
        if "pg_catalog.to_regclass(:relation)" in sql:
            assert isinstance(params, dict)
            return _Result(scalar_value=params["relation"] not in self.missing_tables)
        if "SELECT id FROM monitoring.triggers ORDER BY id" in sql:
            return _Result(scalar_values=self.triggers)
        if "SELECT id FROM workflow.monitoring_inputs ORDER BY id" in sql:
            return _Result(scalar_values=tuple(self.inputs))
        if "SELECT id FROM workflow.monitoring_requests ORDER BY id" in sql:
            return _Result(scalar_values=tuple(self.requests))
        if "SELECT id, trigger_id FROM workflow.monitoring_outbox ORDER BY id" in sql:
            return _Result(rows=tuple(sorted(self.outbox, key=lambda row: str(row["id"]))))
        if "SELECT * FROM workflow.runs WHERE intake_key=:key" in sql:
            assert isinstance(params, dict)
            found = self.runs.get(str(params["key"]))
            return _Result(rows=() if found is None else (found,))
        if "SELECT id, intake_key FROM workflow.runs" in sql:
            return _Result(
                rows=tuple(
                    {"id": row["id"], "intake_key": row["intake_key"]}
                    for row in sorted(self.runs.values(), key=lambda item: str(item["id"]))
                )
            )
        if "SELECT * FROM workflow.requests WHERE run_id=:id" in sql:
            assert isinstance(params, dict)
            return _Result(
                rows=tuple(
                    row
                    for row in self.workflow_requests.values()
                    if str(row["run_id"]) == str(params["id"])
                )
            )
        if "SELECT * FROM workflow.requests WHERE id=:id" in sql:
            assert isinstance(params, dict)
            found = self.workflow_requests.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "SELECT * FROM workflow.attempts WHERE id=:id" in sql:
            assert isinstance(params, dict)
            found = self.attempts.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "SELECT * FROM workflow.monitoring_inputs WHERE id=:id" in sql:
            assert isinstance(params, dict)
            found = self.inputs.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "SELECT * FROM workflow.monitoring_requests WHERE id=:id" in sql:
            assert isinstance(params, dict)
            found = self.requests.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "JOIN workflow.attempts a ON a.id=:attempt" in sql:
            assert isinstance(params, dict)
            request = self.workflow_requests.get(str(params["request"]))
            attempt = self.attempts.get(str(params["attempt"]))
            receipt = next(
                (row for row in self.outbox if str(row["id"]) == str(params["completion"])),
                None,
            )
            if request is None or attempt is None or receipt is None:
                return _Result(rows=())
            return _Result(
                rows=(
                    {
                        "specification": request["specification"],
                        "run_id": request["run_id"],
                        "request_id": attempt["request_id"],
                        "trigger_id": receipt["trigger_id"],
                    },
                )
            )
        if "SELECT EXISTS (SELECT 1 FROM workflow.monitoring_outbox" in sql:
            assert isinstance(params, dict)
            return _Result(
                scalar_value=any(str(row["id"]) == str(params["id"]) for row in self.outbox)
            )
        if "SELECT EXISTS (SELECT 1 FROM decision.results" in sql:
            assert isinstance(params, dict)
            return _Result(scalar_value=str(params["id"]) in self.results)
        if "SELECT * FROM decision.results WHERE id=:id" in sql:
            assert isinstance(params, dict)
            found = self.results.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "SELECT decision_id FROM decision.snapshots" in sql:
            return _Result(
                scalar_values=tuple(
                    key for key in self.snapshots if key.startswith("monitoring-decision:")
                )
            )
        if "SELECT * FROM decision.snapshots WHERE decision_id=:id" in sql:
            assert isinstance(params, dict)
            found = self.snapshots.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "SELECT EXISTS (SELECT 1 FROM decision.publications" in sql:
            assert isinstance(params, dict)
            return _Result(scalar_value=str(params["id"]) in self.publications)
        if "SELECT EXISTS (SELECT 1 FROM decision.outbox" in sql:
            assert isinstance(params, dict)
            return _Result(scalar_value=str(params["id"]) in self.decision_outbox)
        if "SELECT * FROM decision.publications WHERE decision_id=:id" in sql:
            assert isinstance(params, dict)
            found = self.publications.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "SELECT * FROM decision.outbox WHERE decision_id=:id" in sql:
            assert isinstance(params, dict)
            found = self.decision_outbox.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "virtualtransaction" in sql:
            return _Result(scalar_value=self.virtual_transaction)
        if "SELECT current_user" in sql or "SELECT session_user" in sql:
            return _Result(scalar_value="t18p_reader")
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, params: object = None) -> object:
        return self.execute(statement, params).scalar()


class _TriggerHistory:
    def __init__(self, trigger: Mapping[str, Any]) -> None:
        self.trigger = deepcopy(dict(trigger))

    def read_in(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        if ref != self.trigger["trigger_ref"]:
            raise ValueError("unexpected Trigger reference")
        return deepcopy(self.trigger)


class _DecisionHistory:
    def __init__(
        self, subject: str, results: Mapping[str, Mapping[str, Any]], command: dict[str, Any]
    ) -> None:
        self.subject = subject
        self.results = {key: deepcopy(dict(value)) for key, value in results.items()}
        self.frozen_command = deepcopy(command)

    def read_frozen_input(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        return {"command": deepcopy(self.frozen_command)}

    def reevaluation_subject(
        self, transaction: object, command: dict[str, Any], *, historical: bool = False
    ) -> str:
        assert historical is True
        return self.subject

    def read(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        assert historical is True
        return deepcopy(self.results[str(ref["object_id"])])


@dataclass
class _Fixture:
    command: dict[str, Any]
    trigger: dict[str, Any]
    frozen: dict[str, Any]
    run_specification: dict[str, Any]
    child_inputs: dict[str, Any]
    connection: _MainConnection
    history: MonitoringMainHistoryReader

    @property
    def decision_id(self) -> str:
        return str(self.command["decision"]["decision_id"])


def _decision() -> dict[str, Any]:
    return {
        "provenance": "SYNTHETIC_TEST",
        "decision_id": "monitoring-decision:" + TRIGGER_ID,
        "thesis_ref": {"object_id": "thesis-main", "version": "1"},
        "valuation_branch_ref": None,
        "policy_context_ref": {"object_id": "policy-main", "version": "1"},
        "portfolio_context": {
            "context_ref": {"object_id": "test-context", "version": "1"},
            "kind": "SYNTHETIC_NON_PORTFOLIO_STATE",
            "description": "Synthetic Main recovery fixture",
        },
        "declaration": {
            "kind": "SYNTHETIC_OPERATOR_ASSERTION",
            "actor": "TEST:operator",
            "readiness": "READY",
            "support": ["Synthetic Main recovery fixture"],
            "counter_evidence": [],
            "challenge_checked": True,
            "basis_refs": [{"object_id": "evidence-main", "version": "1"}],
            "business_reason": "Synthetic NO_ACTION recovery fixture",
        },
        "outcome": "NO_ACTION",
        "expires_at": (OBSERVED + timedelta(days=1)).isoformat(),
        "candidate": None,
    }


def _command() -> dict[str, Any]:
    return MonitoringReevaluation.model_validate_json(
        encoded(
            {
                "contract_version": DEFINITION,
                "trigger_ref": {"object_id": TRIGGER_ID, "version": "1"},
                "decision": _decision(),
            }
        )
    ).model_dump(mode="json")


def _trigger() -> dict[str, Any]:
    return {
        "trigger_ref": {"object_id": TRIGGER_ID, "version": "1"},
        "evidence": {"rule": {"instrument": INSTRUMENT}},
        "expires_at": (OBSERVED + timedelta(days=1)).isoformat(),
    }


def _run_specification(command: Mapping[str, Any]) -> dict[str, Any]:
    admission = {
        "value": 0,
        "policy": {"max_attempts": 3},
        "environment": "TEST",
        "definition": DEFINITION,
        "inputs": deepcopy(dict(command)),
    }
    return {
        **admission,
        "inputs": {"monitoring_ref": {"object_id": TRIGGER_ID, "version": "1"}},
        "admission_specification": admission,
    }


def _parent_rows(fixture_command: dict[str, Any]) -> dict[str, Any]:
    specification = _run_specification(fixture_command)
    return {
        "run": {
            "id": RUN_ID,
            "intake_key": intake(TRIGGER_ID, "MAIN"),
            "definition": DEFINITION,
            "specification": deepcopy(specification),
            "state": "SUCCEEDED",
        },
        "request": {
            "id": REQUEST_ID,
            "run_id": RUN_ID,
            "step": 0,
            "operation": OPERATION,
            "specification": deepcopy(specification),
            "completion_id": COMPLETION_ID,
            "state": "SUCCEEDED",
            "result_ref": TRIGGER_ID,
        },
        "attempt": {"id": ATTEMPT_ID, "request_id": REQUEST_ID, "ordinal": 1, "state": "SUCCEEDED"},
    }


def _published_content(command: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "owner": "main",
        "contract_version": DEFINITION,
        "monitoring_ref": {"object_id": TRIGGER_ID, "version": "1"},
        "workflow_run_id": RUN_ID,
        "request_id": REQUEST_ID,
        "attempt_id": ATTEMPT_ID,
        "completion_id": COMPLETION_ID,
        "published_at": PUBLISHED.isoformat(),
    }


def _fixture(
    *,
    consumed: str = "PUBLISHED",
    child: str = "NOT_RECORDED",
) -> _Fixture:
    command = _command()
    decision = command["decision"]
    trigger = _trigger()
    frozen = {"command": command, "trigger": trigger}
    child_inputs = {
        "main_ref": {"object_id": TRIGGER_ID, "version": "1"},
        "main_completion_id": COMPLETION_ID,
        "decision": deepcopy(decision),
    }
    inputs: list[Mapping[str, Any]] = []
    requests: list[Mapping[str, Any]] = []
    outbox: list[Mapping[str, Any]] = []
    runs: dict[str, Mapping[str, Any]] = {}
    workflow_requests: dict[str, Mapping[str, Any]] = {}
    attempts: dict[str, Mapping[str, Any]] = {}
    snapshots: dict[str, Mapping[str, Any]] = {}
    results: dict[str, Mapping[str, Any]] = {}
    publications: dict[str, Mapping[str, Any]] = {}
    decision_outbox: dict[str, Mapping[str, Any]] = {}
    decision_results: dict[str, Mapping[str, Any]] = {}
    admitted = False
    if consumed != "UNCONSUMED":
        admitted = True
        parent = _parent_rows(command)
        runs[intake(TRIGGER_ID, "MAIN")] = parent["run"]
        workflow_requests[REQUEST_ID] = parent["request"]
        if consumed == "FROZEN":
            parent["run"]["state"] = "PENDING"
            workflow_requests[REQUEST_ID] = {
                **parent["request"],
                "state": "READY",
                "result_ref": None,
            }
        attempts[ATTEMPT_ID] = parent["attempt"]
        inputs.append(
            {
                "id": TRIGGER_ID,
                "decision_id": decision["decision_id"],
                "content": frozen,
                "content_hash": digest(frozen),
            }
        )
    if consumed == "PUBLISHED":
        requests.append(
            {
                "id": TRIGGER_ID,
                "content": _published_content(command),
                "completion_id": COMPLETION_ID,
                "request_id": REQUEST_ID,
                "run_id": RUN_ID,
                "attempt_id": ATTEMPT_ID,
                "published_at": PUBLISHED,
            }
        )
        outbox.append({"id": COMPLETION_ID, "trigger_id": TRIGGER_ID})
    if child != "NOT_RECORDED":
        child_specification = {
            "value": 0,
            "policy": {"max_attempts": 3},
            "environment": "TEST",
            "definition": DECISION_DEFINITION,
            "inputs": {"input_snapshot_ref": {"object_id": SNAPSHOT_ID, "version": "1"}},
            "admission_specification": {
                "value": 0,
                "policy": {"max_attempts": 3},
                "environment": "TEST",
                "definition": DECISION_DEFINITION,
                "inputs": deepcopy(child_inputs),
            },
        }
        runs[intake(TRIGGER_ID, "DECISION")] = {
            "id": CHILD_RUN_ID,
            "intake_key": intake(TRIGGER_ID, "DECISION"),
            "definition": DECISION_DEFINITION,
            "specification": deepcopy(child_specification),
            "state": "RUNNING" if child == "PUBLISHED" else "PENDING",
        }
        workflow_requests[CHILD_REQUEST_ID] = {
            "id": CHILD_REQUEST_ID,
            "run_id": CHILD_RUN_ID,
            "step": 0,
            "operation": CHILD_OPERATION,
            "specification": deepcopy(child_specification),
            "completion_id": "completion-child",
            "state": "RUNNING" if child == "PUBLISHED" else "READY",
            "result_ref": None,
        }
        snapshots[str(decision["decision_id"])] = {
            "id": SNAPSHOT_ID,
            "decision_id": decision["decision_id"],
        }
    if child == "PUBLISHED":
        attempts[CHILD_ATTEMPT_ID] = {
            "id": CHILD_ATTEMPT_ID,
            "request_id": CHILD_REQUEST_ID,
            "ordinal": 1,
            "state": "RUNNING",
        }
        decision_results[str(decision["decision_id"])] = {
            "id": decision["decision_id"],
            "snapshot_id": SNAPSHOT_ID,
            "completion_id": "completion-child",
            "request_id": CHILD_REQUEST_ID,
            "run_id": CHILD_RUN_ID,
            "attempt_id": CHILD_ATTEMPT_ID,
            "generated_at": (PUBLISHED + timedelta(seconds=1)).isoformat(),
        }
        results[str(decision["decision_id"])] = {
            "workflow_run_id": CHILD_RUN_ID,
            "request_id": CHILD_REQUEST_ID,
            "attempt_id": CHILD_ATTEMPT_ID,
            "input_snapshot_ref": {"object_id": SNAPSHOT_ID, "version": "1"},
            "business_outcome": "NO_ACTION",
            "generated_at": (PUBLISHED + timedelta(seconds=1)).isoformat(),
        }
        publications[str(decision["decision_id"])] = {
            "id": CHILD_PUBLICATION_ID,
            "decision_id": decision["decision_id"],
            "attempt_id": CHILD_ATTEMPT_ID,
            "completion_id": "completion-child",
        }
        decision_outbox[str(decision["decision_id"])] = {
            "id": CHILD_PUBLICATION_ID,
            "decision_id": decision["decision_id"],
        }
    connection = _MainConnection(
        triggers=(TRIGGER_ID,),
        inputs=inputs,
        requests=requests,
        outbox=outbox,
        runs=runs,
        workflow_requests=workflow_requests,
        attempts=attempts,
        snapshots=snapshots,
        results=decision_results,
        publications=publications,
        decision_outbox=decision_outbox,
    )
    history = MonitoringMainHistoryReader(
        _TriggerHistory(trigger),
        _DecisionHistory(INSTRUMENT, results, child_inputs["decision"]),
        SecretRedactor(),
    )
    return _Fixture(
        command=command,
        trigger=trigger,
        frozen=frozen,
        run_specification={} if not admitted else workflow_requests[REQUEST_ID]["specification"],
        child_inputs=child_inputs,
        connection=connection,
        history=history,
    )


def _verify(fixture: _Fixture, tmp_path: Path) -> Any:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            maintenance_recovery_checks,
            "_monitoring_main_history_reader",
            lambda cas: fixture.history,
        )
        return verify_monitoring_main_history(
            cast(Connection, fixture.connection), LocalCAS(tmp_path / "cas")
        )


def test_history_reader_constructs_without_engine_and_reuses_exact_reads(
    tmp_path: Path,
) -> None:
    cas = LocalCAS(tmp_path / "cas")
    history = maintenance_recovery_checks._monitoring_main_history_reader(cas)
    assert isinstance(history, MonitoringMainHistoryReader)
    assert not hasattr(history, "engine")
    assert not hasattr(MonitoringMainHistoryReader, "freeze")
    assert not hasattr(MonitoringMainHistoryReader, "publish")
    assert issubclass(MonitoringMain, MonitoringMainHistoryReader)
    assert "engine" in MonitoringMain.__init__.__code__.co_varnames

    fixture = _fixture()
    frozen = fixture.history.read_frozen(fixture.connection, TRIGGER_ID)
    published = fixture.history.read_in(cast(Connection, fixture.connection), TRIGGER_ID)
    assert frozen["command"] == fixture.command
    assert published["workflow_run_id"] == RUN_ID
    assert published["request_id"] == REQUEST_ID
    assert published["attempt_id"] == ATTEMPT_ID
    assert published["completion_id"] == COMPLETION_ID


def test_unconsumed_trigger_is_retained_without_damage(tmp_path: Path) -> None:
    fixture = _fixture(consumed="UNCONSUMED")
    result = _verify(fixture, tmp_path)
    assert result.empty
    assert result.records == (
        maintenance_recovery_checks.VerifiedMonitoringMainRecord(
            trigger_id=TRIGGER_ID,
            decision_id=None,
            state="UNCONSUMED",
            parent_run_id=None,
            parent_request_id=None,
            parent_attempt_id=None,
            parent_completion_id=None,
            child_state=None,
            child_run_id=None,
            child_publication_id=None,
        ),
    )
    assert result.coverage["complete_recovery_set"] is False
    assert result.coverage["runtime_activation"] is False


def test_frozen_intent_is_distinct_from_publication(tmp_path: Path) -> None:
    fixture = _fixture(consumed="FROZEN")
    result = _verify(fixture, tmp_path)
    record = result.records[0]
    assert record.state == "FROZEN"
    assert record.decision_id == fixture.decision_id
    assert record.parent_run_id == RUN_ID
    assert record.parent_request_id == REQUEST_ID
    assert record.parent_attempt_id is None
    assert record.parent_completion_id is None
    assert record.child_state == "NOT_RECORDED"
    assert not result.empty


def test_published_main_without_child_keeps_child_not_recorded(tmp_path: Path) -> None:
    fixture = _fixture()
    result = _verify(fixture, tmp_path)
    record = result.records[0]
    assert record.state == "PUBLISHED"
    assert record.parent_run_id == RUN_ID
    assert record.parent_request_id == REQUEST_ID
    assert record.parent_attempt_id == ATTEMPT_ID
    assert record.parent_completion_id == COMPLETION_ID
    assert record.child_state == "NOT_RECORDED"
    assert record.child_run_id is None
    assert result.coverage["main_outbox_ownership"] == "EXACT_CAUSAL_CHECK"


def test_recorded_child_frozen_is_in_flight_not_damage(tmp_path: Path) -> None:
    fixture = _fixture(child="FROZEN")
    record = _verify(fixture, tmp_path).records[0]
    assert record.state == "PUBLISHED"
    assert record.child_state == "FROZEN"
    assert record.child_run_id == CHILD_RUN_ID
    assert record.child_publication_id is None


def test_published_child_closes_over_decision_publication_and_outbox(
    tmp_path: Path,
) -> None:
    fixture = _fixture(child="PUBLISHED")
    record = _verify(fixture, tmp_path).records[0]
    assert record.child_state == "PUBLISHED"
    assert record.child_run_id == CHILD_RUN_ID
    assert record.child_publication_id == CHILD_PUBLICATION_ID
    assert record.parent_confirmed
    assert not record.child_confirmed
    assert "SELECT * FROM decision.outbox WHERE decision_id=:id" in fixture.connection.statements


def test_child_confirmation_requires_canonical_result_and_succeeded_run(tmp_path: Path) -> None:
    fixture = _fixture(child="PUBLISHED")
    request = fixture.connection.workflow_requests[CHILD_REQUEST_ID]
    fixture.connection.workflow_requests[CHILD_REQUEST_ID] = {
        **request,
        "state": "SUCCEEDED",
        "result_ref": fixture.decision_id,
    }
    assert not _verify(fixture, tmp_path).records[0].child_confirmed
    key = intake(TRIGGER_ID, "DECISION")
    fixture.connection.runs[key] = {**fixture.connection.runs[key], "state": "SUCCEEDED"}
    fixture.connection.attempts[CHILD_ATTEMPT_ID] = {
        **fixture.connection.attempts[CHILD_ATTEMPT_ID],
        "state": "FAILED",
    }
    assert not _verify(fixture, tmp_path).records[0].child_confirmed
    fixture.connection.attempts[CHILD_ATTEMPT_ID] = {
        **fixture.connection.attempts[CHILD_ATTEMPT_ID],
        "state": "SUCCEEDED",
    }
    assert _verify(fixture, tmp_path).records[0].child_confirmed


def test_parent_confirmation_requires_the_published_attempt_to_succeed(tmp_path: Path) -> None:
    fixture = _fixture()
    fixture.connection.attempts[ATTEMPT_ID] = {
        **fixture.connection.attempts[ATTEMPT_ID],
        "state": "FAILED",
    }
    record = _verify(fixture, tmp_path).records[0]
    assert record.state == "PUBLISHED"
    assert not record.parent_confirmed


def test_frozen_input_with_outbox_is_rejected(tmp_path: Path) -> None:
    fixture = _fixture(consumed="FROZEN")
    fixture.connection.outbox = ({"id": COMPLETION_ID, "trigger_id": TRIGGER_ID},)
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="outbox"):
        _verify(fixture, tmp_path)


def test_child_run_without_main_publication_is_an_orphan(tmp_path: Path) -> None:
    fixture = _fixture(consumed="UNCONSUMED")
    fixture.connection.runs[intake(TRIGGER_ID, "DECISION")] = {
        "id": CHILD_RUN_ID,
        "intake_key": intake(TRIGGER_ID, "DECISION"),
        "definition": DECISION_DEFINITION,
        "specification": {},
    }
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="child Decision run"):
        _verify(fixture, tmp_path)


def test_main_history_rejects_an_incomplete_or_filtered_causal_relation(tmp_path: Path) -> None:
    fixture = _fixture()
    fixture.connection.missing_tables = frozenset({"workflow.runs"})
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="without row security"):
        _verify(fixture, tmp_path)


@pytest.mark.parametrize("child", ["FROZEN", "PUBLISHED"])
def test_child_frozen_command_must_match_the_main_route(tmp_path: Path, child: str) -> None:
    fixture = _fixture(child=child)
    decisions = cast(_DecisionHistory, fixture.history.decisions)
    decisions.frozen_command["decision_id"] = "another-decision"

    with pytest.raises(MonitoringMainHistoryIntegrityError, match="exact frozen snapshot bytes"):
        _verify(fixture, tmp_path)


def test_child_result_and_publication_must_bind_the_t02_completion(tmp_path: Path) -> None:
    fixture = _fixture(child="PUBLISHED")
    decision_id = fixture.child_inputs["decision"]["decision_id"]
    fixture.connection.results[decision_id] = {
        **fixture.connection.results[decision_id],
        "completion_id": "another-completion",
    }
    fixture.connection.publications[decision_id] = {
        **fixture.connection.publications[decision_id],
        "completion_id": "another-completion",
    }
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="different T02 completion"):
        _verify(fixture, tmp_path)


@pytest.mark.parametrize("state", ["READY", "TERMINAL_FAILURE"])
def test_published_child_requires_running_until_confirmed(tmp_path: Path, state: str) -> None:
    fixture = _fixture(child="PUBLISHED")
    fixture.connection.workflow_requests[CHILD_REQUEST_ID] = {
        **fixture.connection.workflow_requests[CHILD_REQUEST_ID],
        "state": state,
    }
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="invalid unconfirmed T02 state"):
        _verify(fixture, tmp_path)


def test_published_main_stays_valid_while_awaiting_t02_confirmation(tmp_path: Path) -> None:
    fixture = _fixture()
    fixture.connection.workflow_requests[REQUEST_ID] = {
        **fixture.connection.workflow_requests[REQUEST_ID],
        "state": "RUNNING",
        "result_ref": None,
    }

    record = _verify(fixture, tmp_path).records[0]
    assert record.state == "PUBLISHED"
    assert not record.parent_confirmed


def test_succeeded_child_request_without_publication_is_rejected(tmp_path: Path) -> None:
    fixture = _fixture(child="FROZEN")
    fixture.connection.workflow_requests[CHILD_REQUEST_ID] = {
        **fixture.connection.workflow_requests[CHILD_REQUEST_ID],
        "state": "SUCCEEDED",
        "result_ref": fixture.child_inputs["decision"]["decision_id"],
    }
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="succeeded child Decision"):
        _verify(fixture, tmp_path)


def test_frozen_snapshot_without_a_child_run_is_rejected(tmp_path: Path) -> None:
    fixture = _fixture(child="NOT_RECORDED")
    identity = fixture.child_inputs["decision"]["decision_id"]
    fixture.connection.snapshots[identity] = {"id": SNAPSHOT_ID, "decision_id": identity}
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="recorded child runs"):
        _verify(fixture, tmp_path)


def test_succeeded_main_request_without_a_matching_result_is_rejected(tmp_path: Path) -> None:
    fixture = _fixture()
    fixture.connection.workflow_requests[REQUEST_ID] = {
        **fixture.connection.workflow_requests[REQUEST_ID],
        "result_ref": "another-Trigger",
    }
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="matching publication result"):
        _verify(fixture, tmp_path)


def test_child_result_without_publication_is_rejected(tmp_path: Path) -> None:
    fixture = _fixture(child="PUBLISHED")
    fixture.connection.publications.clear()
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="outbox ownership"):
        _verify(fixture, tmp_path)


def test_tampered_frozen_intent_is_rejected(tmp_path: Path) -> None:
    fixture = _fixture()
    row = dict(fixture.connection.inputs[TRIGGER_ID])
    row["content_hash"] = "0" * 64
    fixture.connection.inputs[TRIGGER_ID] = row
    with pytest.raises(MonitoringMainHistoryIntegrityError, match="frozen cause"):
        _verify(fixture, tmp_path)
