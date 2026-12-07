"""Offline Scheduler COMPLETED disposition to Main publication checks."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from psycopg.pq import TransactionStatus
from sqlalchemy import Connection

from tests.test_t18p_schedule_main_bindings import _command, _History, _request_row, _run_row
from trading_system.de.verified_contracts import ExactRef
from trading_system.decision.contracts import DEFINITION as DECISION_DEFINITION
from trading_system.platform import maintenance_recovery_checks
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    SCHEDULE_EVENTS_REVISION,
    MonitoringMainHistoryIntegrity,
    ScheduleCompletedDispositionIntegrityError,
    ScheduleCompletedDispositions,
    ScheduleMainBindings,
    VerifiedMonitoringMainRecord,
    VerifiedScheduleMainBinding,
    verify_schedule_completed_dispositions,
)
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.monitoring.infrastructure import DEFINITION as MAIN_DEFINITION
from trading_system.workflow.monitoring.infrastructure import intake as main_intake
from trading_system.workflow.scheduler import ScheduleDefinition, ScheduleRuleRef

DAY = date(2026, 11, 20)
REGISTERED_AT = datetime(2026, 11, 1, 8, tzinfo=UTC)
TRIGGER_ID = "trigger-main"
RUN_ID = "run-main"
REQUEST_ID = "request-main"
ATTEMPT_ID = "attempt-main"
COMPLETION_ID = "completion-main"
DECISION_ID = "monitoring-decision:" + TRIGGER_ID
CHILD_RUN_ID = "run-decision"
CHILD_PUBLICATION_ID = "publication-decision"
BUDGET = ExecutionPolicy(
    max_attempts=3,
    elapsed_seconds=60.0,
    lease_seconds=10.0,
    backoff_seconds=1.0,
)


class _Scalars:
    def __init__(self, values: Sequence[object]) -> None:
        self._values = values

    def __iter__(self) -> Iterator[object]:
        return iter(self._values)


class _Mappings:
    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = rows

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        return iter(self._rows)

    def all(self) -> Sequence[Mapping[str, Any]]:
        return self._rows

    def one_or_none(self) -> Mapping[str, Any] | None:
        assert len(self._rows) <= 1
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


class _Connection:
    def __init__(
        self,
        *,
        definitions: Mapping[str, Sequence[Mapping[str, Any]]],
        events: Mapping[tuple[str, int], Sequence[Mapping[str, Any]]],
        read_only: bool = True,
    ) -> None:
        self.definitions = dict(definitions)
        self.events = {scope: tuple(rows) for scope, rows in events.items()}
        self.read_only = read_only
        self.closed = False
        self.invalidated = False
        self.transaction_key = "43:3/27"
        self.comparison_rows: dict[str, Mapping[str, Any]] = {}
        self.workflow_runs: dict[str, Mapping[str, Any]] = {}
        self.workflow_requests: dict[str, Sequence[Mapping[str, Any]]] = {}
        self.workflow_transitions: dict[str, Sequence[str]] = {}
        self.transitions_rls = False
        self.dialect = SimpleNamespace(name="postgresql", driver="psycopg")
        self.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(
                autocommit=False,
                info=SimpleNamespace(transaction_status=TransactionStatus.INTRANS),
            )
        )
        self.statements: list[str] = []

    def in_transaction(self) -> bool:
        return True

    def execute(self, statement: object, params: object = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if "transaction_read_only" in sql:
            return _Result(scalar_value="on" if self.read_only else "off")
        if "transaction_isolation" in sql:
            return _Result(scalar_value="repeatable read")
        if "virtualtransaction" in sql:
            return _Result(scalar_value=self.transaction_key)
        if "SELECT current_user" in sql or "SELECT session_user" in sql:
            return _Result(scalar_value="t18p_reader")
        if "FROM public.alembic_version" in sql:
            return _Result(scalar_values=(SCHEDULE_EVENTS_REVISION,))
        if "c.relname = ANY(:names)" in sql:
            assert isinstance(params, dict)
            return _Result(
                rows=tuple(
                    {
                        "relation": name,
                        "relkind": "r",
                        "relrowsecurity": name == "transitions" and self.transitions_rls,
                        "relforcerowsecurity": False,
                        "has_children": False,
                    }
                    for name in params["names"]
                )
            )
        if "pg_catalog.pg_class AS c" in sql and "schedule_definitions" in sql:
            return _Result(rows=({"relkind": "r", "relrowsecurity": False},))
        if "a.attname = 'registered_at'" in sql:
            return _Result(scalar_value=True)
        if "SELECT DISTINCT schedule_id COLLATE" in sql:
            return _Result(scalar_values=tuple(sorted(self.definitions)))
        if "SELECT DISTINCT schedule_id, version" in sql:
            return _Result(
                rows=tuple(
                    {"schedule_id": schedule_id, "version": version}
                    for (schedule_id, version), events in self.events.items()
                    if events
                )
            )
        if "FROM workflow.schedule_definitions" in sql:
            assert isinstance(params, dict)
            return _Result(rows=self.definitions.get(str(params["id"]), ()))
        if "FROM workflow.schedule_events" in sql:
            assert isinstance(params, dict)
            scope = (str(params["id"]), int(params["version"]))
            return _Result(rows=self.events.get(scope, ()))
        if "FROM workflow.runs WHERE intake_key=:key" in sql:
            assert params == {"key": main_intake(TRIGGER_ID, "MAIN")}
            return _Result(rows=(self.comparison_rows["run"],))
        if "SELECT definition, state FROM workflow.runs WHERE id=:id" in sql:
            assert isinstance(params, dict)
            row = self.workflow_runs.get(str(params["id"]))
            return _Result(rows=() if row is None else (row,))
        if "FROM workflow.requests" in sql:
            assert isinstance(params, dict)
            run_id = str(params["id"])
            if run_id == RUN_ID and "request" in self.comparison_rows:
                return _Result(rows=(self.comparison_rows["request"],))
            return _Result(rows=self.workflow_requests.get(run_id, ()))
        if "FROM workflow.transitions" in sql:
            assert isinstance(params, dict)
            reasons = self.workflow_transitions.get(str(params["id"]), ())
            return _Result(scalar_value=reasons[-1] if reasons else None)
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, params: object = None) -> object:
        return self.execute(statement, params).scalar()


def _definition() -> ScheduleDefinition:
    return ScheduleDefinition.model_validate(
        {
            "contract_version": "schedule.definition@1",
            "schedule_id": "s",
            "version": 1,
            "environment": "TEST",
            "portfolio_mode": "SHADOW",
            "portfolio_id": "TEST:portfolio",
            "instrument": "002594.SZ",
            "calendar_ref": ExactRef(object_id="calendar-main", version="1"),
            "rule_ref": ScheduleRuleRef(
                producer="TEST:portfolio-operator",
                rule_id="close-crossing",
                version="1",
                content_hash="a" * 64,
            ),
            "venue": "SYNTHETIC",
            "timezone": "Asia/Shanghai",
            "first_date": DAY,
            "last_date": DAY,
            "local_due_time": time(15, 30),
            "on_time_seconds": 60,
            "catch_up_seconds": 3600,
            "catch_up_policy": "RUN_ALL",
        }
    )


def _definition_row(definition: ScheduleDefinition) -> dict[str, Any]:
    return {
        "schedule_id": definition.schedule_id,
        "version": definition.version,
        "first_date": definition.first_date,
        "last_date": definition.last_date,
        "definition": definition.model_dump(mode="json"),
        "content_hash": definition.content_hash(),
        "registered_at": REGISTERED_AT,
    }


def _work_row(definition: ScheduleDefinition) -> dict[str, Any]:
    return {
        "event_id": 2,
        "schedule_id": definition.schedule_id,
        "version": definition.version,
        "logical_date": DAY,
        "kind": "INTENT",
        "batch_id": None,
        "trigger_id": TRIGGER_ID,
        "payload": {
            "command": {
                "contract_version": "main.monitoring-reevaluation@1",
                "trigger_ref": {"object_id": TRIGGER_ID, "version": "1"},
            },
            "budget": asdict(BUDGET),
            "admit_before": (
                definition.due_at(DAY) + timedelta(seconds=definition.catch_up_seconds)
            ).isoformat(),
        },
        "recorded_at": definition.due_at(DAY) + timedelta(seconds=5),
    }


def _disposition_row(
    definition: ScheduleDefinition, event_id: int, payload: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "schedule_id": definition.schedule_id,
        "version": definition.version,
        "logical_date": DAY,
        "kind": "DISPOSITION",
        "batch_id": None,
        "trigger_id": None,
        "payload": dict(payload),
        "recorded_at": definition.due_at(DAY) + timedelta(seconds=10),
    }


def _receipt_row(
    definition: ScheduleDefinition, event_id: int, payload: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "schedule_id": definition.schedule_id,
        "version": definition.version,
        "logical_date": DAY,
        "kind": "RECEIPT",
        "batch_id": None,
        "trigger_id": None,
        "payload": dict(payload),
        "recorded_at": definition.due_at(DAY) + timedelta(seconds=20),
    }


def _matched_receipt_payload(
    *, refs: bool = True, decision: bool = True, **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "MATCHED",
        "original_event_id": 2,
        "run_id": RUN_ID,
        "checked_at": (_definition().due_at(DAY) + timedelta(seconds=15)).isoformat(),
    }
    if refs:
        payload.update(
            monitoring_ref={"object_id": TRIGGER_ID, "version": "1"},
            main_completion_id=COMPLETION_ID,
        )
    if decision:
        payload.update(
            decision_ref={"object_id": DECISION_ID, "version": "1"},
        )
    payload.update(overrides)
    return payload


def _completed_payload() -> dict[str, Any]:
    return {
        "status": "COMPLETED",
        "run_id": RUN_ID,
        "outcome": "NO_ACTION",
        "monitoring_ref": {"object_id": TRIGGER_ID, "version": "1"},
        "main_completion_id": COMPLETION_ID,
        "decision_ref": {"object_id": DECISION_ID, "version": "1"},
    }


def _terminal_failure_payload(failed_run: str, reason: str) -> dict[str, Any]:
    return {
        "status": "TERMINAL_FAILURE",
        "run_id": RUN_ID,
        "failed_run": failed_run,
        "reason": reason,
    }


def _binding(**overrides: Any) -> VerifiedScheduleMainBinding:
    values: dict[str, Any] = {
        "event_id": 2,
        "kind": "INTENT",
        "schedule_id": "s",
        "version": 1,
        "logical_date": DAY,
        "trigger_ref": TRIGGER_ID + "@1",
        "intake_key": main_intake(TRIGGER_ID, "MAIN"),
        "state": "ADMITTED",
        "run_id": RUN_ID,
        "request_id": REQUEST_ID,
    }
    values.update(overrides)
    return VerifiedScheduleMainBinding(**values)


def _record(**overrides: Any) -> VerifiedMonitoringMainRecord:
    values: dict[str, Any] = {
        "trigger_id": TRIGGER_ID,
        "decision_id": DECISION_ID,
        "state": "PUBLISHED",
        "parent_run_id": RUN_ID,
        "parent_request_id": REQUEST_ID,
        "parent_attempt_id": ATTEMPT_ID,
        "parent_completion_id": COMPLETION_ID,
        "child_state": "PUBLISHED",
        "child_run_id": CHILD_RUN_ID,
        "child_publication_id": CHILD_PUBLICATION_ID,
        "parent_confirmed": True,
        "child_confirmed": True,
    }
    values.update(overrides)
    return VerifiedMonitoringMainRecord(**values)


@dataclass
class _Fixture:
    connection: _Connection
    bindings: ScheduleMainBindings
    main: MonitoringMainHistoryIntegrity


def _fixture(
    *,
    status: str = "COMPLETED",
    payload: Mapping[str, Any] | None = None,
    binding: VerifiedScheduleMainBinding | None = None,
    record: VerifiedMonitoringMainRecord | None = None,
    extra_events: Sequence[Mapping[str, Any]] = (),
) -> _Fixture:
    definition = _definition()
    if payload is None:
        payload = (
            _completed_payload() if status == "COMPLETED" else {"status": status, "run_id": RUN_ID}
        )
    events = [
        _work_row(definition),
        _disposition_row(definition, 3, payload),
        *extra_events,
    ]
    connection = _Connection(
        definitions={definition.schedule_id: (_definition_row(definition),)},
        events={(definition.schedule_id, definition.version): tuple(events)},
    )
    bindings = ScheduleMainBindings(
        SCHEDULE_EVENTS_REVISION,
        (_binding() if binding is None else binding,),
    )
    main = MonitoringMainHistoryIntegrity(
        SCHEDULE_EVENTS_REVISION,
        (_record() if record is None else record,),
    )
    return _Fixture(connection, bindings, main)


def _verify(fixture: _Fixture, *, drift: bool = False) -> ScheduleCompletedDispositions:
    connection = cast(Connection, fixture.connection)
    cas = LocalCAS(Path("cas"))
    source_timezone = ZoneInfo("UTC")
    calls: list[str] = []

    def admission(
        c: Connection, store: LocalCAS, *, source_admission_timezone: ZoneInfo
    ) -> ScheduleMainBindings:
        assert c is connection and store is cas and source_admission_timezone is source_timezone
        calls.append("admission")
        return fixture.bindings

    def history(c: Connection, store: LocalCAS) -> MonitoringMainHistoryIntegrity:
        assert c is connection and store is cas and calls == ["admission"]
        if drift:
            fixture.connection.transaction_key = "43:3/28"
        return fixture.main

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(maintenance_recovery_checks, "verify_schedule_main_bindings", admission)
        patch.setattr(maintenance_recovery_checks, "verify_monitoring_main_history", history)
        return verify_schedule_completed_dispositions(
            connection, cas, source_admission_timezone=source_timezone
        )


def test_completed_disposition_rebinds_published_main_publication() -> None:
    fixture = _fixture()

    result = _verify(fixture)

    assert result.revision == SCHEDULE_EVENTS_REVISION
    [item] = result.dispositions
    assert item.event_id == 3
    assert item.schedule_id == "s"
    assert item.version == 1
    assert item.logical_date == DAY
    assert item.run_id == RUN_ID
    assert item.monitoring_ref == TRIGGER_ID + "@1"
    assert item.main_completion_id == COMPLETION_ID
    assert item.decision_ref == DECISION_ID + "@1"
    assert item.work_event_id == 2
    assert item.work_state == "ADMITTED"
    assert item.main_state == "PUBLISHED"
    assert item.child_state == "PUBLISHED"
    assert result.empty is False
    assert result.coverage["scope"] == "SCHEDULE_COMPLETED_DISPOSITION_TO_MAIN_PUBLICATION"
    assert result.coverage["receipts"] == "MATCHED_PUBLICATION_REFS_WHEN_PRESENT"
    assert result.coverage["matched_receipts_without_publication_refs"] == "LEGAL_OLD_STATE"
    assert result.coverage["non_matched_receipts"] == "NOT_COVERED"
    assert result.coverage["waiting_dispositions"] == "NOT_COVERED"
    assert (
        result.coverage["terminal_failure_dispositions"]
        == "EXACT_FAILED_T02_RUN_WITH_EMPTY_RESULTS"
    )
    assert result.coverage["absence_dispositions"] == "NOT_COVERED"
    assert len(result.sha256) == 64
    assert all(
        statement.lstrip().upper().startswith("SELECT")
        for statement in fixture.connection.statements
    )


@pytest.mark.parametrize("field", ["parent_confirmed", "child_confirmed"])
def test_completed_disposition_rejects_unconfirmed_t02_publication(field: str) -> None:
    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="lacks confirmed"):
        _verify(_fixture(record=_record(**{field: False})))


def test_completed_disposition_rejects_replaced_transaction() -> None:
    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="transaction changed"):
        _verify(_fixture(), drift=True)


def test_completed_disposition_rejects_writable_transaction_before_owner_reads() -> None:
    fixture = _fixture()
    fixture.connection.read_only = False
    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="live read-only snapshot"):
        _verify(fixture)
    assert all("workflow.runs" not in statement for statement in fixture.connection.statements)


def test_completed_disposition_rejects_missing_publication_ref() -> None:
    payload = _completed_payload()
    del payload["decision_ref"]

    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="fields differ"):
        _verify(_fixture(payload=payload))


def test_completed_disposition_rejects_missing_run_id() -> None:
    payload = _completed_payload()
    del payload["run_id"]

    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="no run ID"):
        _verify(_fixture(payload=payload))


def test_completed_disposition_rejects_wrong_run() -> None:
    payload = _completed_payload()
    payload["run_id"] = "run-other"

    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="run differs"):
        _verify(_fixture(payload=payload))


def test_completed_disposition_rejects_wrong_monitoring_ref() -> None:
    payload = _completed_payload()
    payload["monitoring_ref"] = {"object_id": "trigger-other", "version": "1"}

    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="monitoring_ref differs"):
        _verify(_fixture(payload=payload))


def test_completed_disposition_rejects_wrong_completion() -> None:
    payload = _completed_payload()
    payload["main_completion_id"] = "completion-other"

    with pytest.raises(
        ScheduleCompletedDispositionIntegrityError, match="main_completion_id differs"
    ):
        _verify(_fixture(payload=payload))


def test_completed_disposition_rejects_wrong_decision() -> None:
    payload = _completed_payload()
    payload["decision_ref"] = {
        "object_id": "monitoring-decision:other-trigger",
        "version": "1",
    }

    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="decision_ref differs"):
        _verify(_fixture(payload=payload))


def test_completed_disposition_rejects_unpublished_child_decision() -> None:
    with pytest.raises(
        ScheduleCompletedDispositionIntegrityError, match="published child Decision"
    ):
        _verify(_fixture(record=_record(child_state="FROZEN")))


def test_completed_disposition_rejects_unsubmitted_work_entry() -> None:
    binding = _binding(state="UNSUBMITTED", run_id=None, request_id=None)

    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="unsubmitted work entry"):
        _verify(_fixture(binding=binding))


def test_completed_disposition_rejects_missing_main_publication() -> None:
    with pytest.raises(
        ScheduleCompletedDispositionIntegrityError, match="no verified Main publication"
    ):
        _verify(_fixture(record=_record(trigger_id="trigger-other")))


def test_completed_disposition_rejects_different_main_request() -> None:
    with pytest.raises(
        ScheduleCompletedDispositionIntegrityError, match="different published Main request"
    ):
        _verify(_fixture(record=_record(parent_request_id="request-other")))


def test_completed_disposition_rejects_duplicate_day() -> None:
    duplicate = 4
    extra = _disposition_row(_definition(), duplicate, _completed_payload())

    with pytest.raises(
        ScheduleCompletedDispositionIntegrityError, match="repeats a COMPLETED disposition"
    ):
        _verify(_fixture(extra_events=(extra,)))


def test_non_completed_disposition_is_explicitly_out_of_scope() -> None:
    result = _verify(_fixture(status="WAITING"))

    assert result.dispositions == ()
    assert result.empty is True
    assert result.coverage["disposition_status"] == "COMPLETED"
    assert result.coverage["waiting_dispositions"] == "NOT_COVERED"


@pytest.mark.parametrize(
    ("failed_stage", "transition_reason", "reason"),
    [
        pytest.param(
            "MAIN",
            "MONITORING_TRIGGER_EXPIRED",
            "MONITORING_TRIGGER_EXPIRED",
            id="parent-expiry",
        ),
        pytest.param(
            "MAIN",
            "COMPLETION_CONTRACT",
            "WORKFLOW_TERMINAL_FAILURE",
            id="parent-generic",
        ),
        pytest.param(
            "DECISION",
            "MONITORING_TRIGGER_EXPIRED",
            "WORKFLOW_TERMINAL_FAILURE",
            id="child-does-not-promote-expiry",
        ),
    ],
)
@pytest.mark.parametrize(
    "defect", [None, "nonterminal", "duplicate-requests", "missing-transition", "filtered"]
)
def test_terminal_failure_disposition_binds_selected_t02_run(
    failed_stage: str, transition_reason: str, reason: str, defect: str | None
) -> None:
    if failed_stage == "MAIN":
        failed_run = RUN_ID
        record = _record(
            state="FROZEN",
            parent_attempt_id=None,
            parent_completion_id=None,
            child_state="NOT_RECORDED",
            child_run_id=None,
            child_publication_id=None,
            parent_confirmed=False,
            child_confirmed=False,
        )
        fixture = _fixture(
            status="TERMINAL_FAILURE",
            payload=_terminal_failure_payload(failed_run, reason),
            record=record,
        )
        fixture.connection.workflow_runs[RUN_ID] = {
            "id": RUN_ID,
            "definition": MAIN_DEFINITION,
            "state": "TERMINAL_FAILURE",
        }
        fixture.connection.workflow_requests[RUN_ID] = (
            {"state": "TERMINAL_FAILURE", "result_ref": None},
        )
        fixture.connection.workflow_transitions[RUN_ID] = (transition_reason,)
    else:
        failed_run = CHILD_RUN_ID
        record = _record(
            child_state="FROZEN",
            child_run_id=CHILD_RUN_ID,
            child_publication_id=None,
            child_confirmed=False,
        )
        fixture = _fixture(
            status="TERMINAL_FAILURE",
            payload=_terminal_failure_payload(failed_run, reason),
            record=record,
        )
        fixture.connection.workflow_runs[RUN_ID] = {
            "id": RUN_ID,
            "definition": MAIN_DEFINITION,
            "state": "SUCCEEDED",
        }
        fixture.connection.workflow_runs[CHILD_RUN_ID] = {
            "id": CHILD_RUN_ID,
            "definition": DECISION_DEFINITION,
            "state": "TERMINAL_FAILURE",
        }
        fixture.connection.workflow_requests[CHILD_RUN_ID] = (
            {"state": "TERMINAL_FAILURE", "result_ref": None},
        )
        fixture.connection.workflow_transitions[CHILD_RUN_ID] = (transition_reason,)

    if defect is not None:
        if defect == "nonterminal":
            fixture.connection.workflow_requests[failed_run] = (
                {"state": "READY", "result_ref": None},
            )
            error = "lacks a terminal request"
        elif defect == "duplicate-requests":
            request = fixture.connection.workflow_requests[failed_run][0]
            fixture.connection.workflow_requests[failed_run] = (request, request)
            error = "no unique request"
        elif defect == "missing-transition":
            del fixture.connection.workflow_transitions[failed_run]
            error = "no terminal transition"
        else:
            fixture.connection.transitions_rls = True
            error = "transitions may be filtered"
        with pytest.raises(ScheduleCompletedDispositionIntegrityError, match=error):
            _verify(fixture)
        return
    result = _verify(fixture)

    [failure] = result.terminal_failures
    assert failure.event_id == 3
    assert failure.logical_date == DAY
    assert failure.run_id == RUN_ID
    assert failure.failed_run == failed_run
    assert failure.reason == reason
    assert failure.failed_stage == failed_stage
    assert failure.work_event_id == 2
    assert failure.work_state == "ADMITTED"
    assert result.empty is False
    assert all(
        statement.lstrip().upper().startswith("SELECT")
        for statement in fixture.connection.statements
    )


def test_terminal_failure_disposition_requires_production_reason_source() -> None:
    record = _record(
        state="FROZEN",
        parent_attempt_id=None,
        parent_completion_id=None,
        child_state="NOT_RECORDED",
        child_run_id=None,
        child_publication_id=None,
        parent_confirmed=False,
        child_confirmed=False,
    )
    fixture = _fixture(
        status="TERMINAL_FAILURE",
        payload=_terminal_failure_payload(RUN_ID, "WORKFLOW_TERMINAL_FAILURE"),
        record=record,
    )
    fixture.connection.workflow_runs[RUN_ID] = {
        "id": RUN_ID,
        "definition": MAIN_DEFINITION,
        "state": "TERMINAL_FAILURE",
    }
    fixture.connection.workflow_requests[RUN_ID] = (
        {"state": "TERMINAL_FAILURE", "result_ref": None},
    )
    fixture.connection.workflow_transitions[RUN_ID] = ("MONITORING_TRIGGER_EXPIRED",)

    with pytest.raises(
        ScheduleCompletedDispositionIntegrityError, match="production failed-run source"
    ):
        _verify(fixture)


def test_child_terminal_failure_requires_a_confirmed_main_parent() -> None:
    fixture = _fixture(
        status="TERMINAL_FAILURE",
        payload=_terminal_failure_payload(CHILD_RUN_ID, "WORKFLOW_TERMINAL_FAILURE"),
        record=_record(parent_confirmed=False, child_state="FROZEN", child_confirmed=False),
    )
    fixture.connection.workflow_runs[RUN_ID] = {
        "id": RUN_ID,
        "definition": MAIN_DEFINITION,
        "state": "RUNNING",
    }
    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="no confirmed Main"):
        _verify(fixture)


def test_terminal_failure_disposition_rejects_failed_run_result() -> None:
    record = _record(
        state="FROZEN",
        parent_attempt_id=None,
        parent_completion_id=None,
        child_state="NOT_RECORDED",
        child_run_id=None,
        child_publication_id=None,
        parent_confirmed=False,
        child_confirmed=False,
    )
    fixture = _fixture(
        status="TERMINAL_FAILURE",
        payload=_terminal_failure_payload(RUN_ID, "WORKFLOW_TERMINAL_FAILURE"),
        record=record,
    )
    fixture.connection.workflow_runs[RUN_ID] = {
        "id": RUN_ID,
        "definition": MAIN_DEFINITION,
        "state": "TERMINAL_FAILURE",
    }
    fixture.connection.workflow_requests[RUN_ID] = (
        {"state": "TERMINAL_FAILURE", "result_ref": COMPLETION_ID},
    )
    fixture.connection.workflow_transitions[RUN_ID] = ("COMPLETION_CONTRACT",)

    with pytest.raises(
        ScheduleCompletedDispositionIntegrityError, match="canonical result reference"
    ):
        _verify(fixture)


@pytest.mark.parametrize(
    ("refs", "decision", "payload_overrides", "record_overrides", "message"),
    [
        pytest.param(True, True, {}, {}, None, id="exact-parent-child-chain"),
        pytest.param(True, False, {}, {}, None, id="parent-refs-without-child"),
        pytest.param(False, False, {}, {}, None, id="legacy-matched-without-refs"),
        pytest.param(
            False,
            False,
            {"monitoring_ref": {"object_id": TRIGGER_ID, "version": "1"}},
            {},
            "not paired",
            id="unpaired-parent-refs",
        ),
        pytest.param(
            False,
            True,
            {},
            {},
            "no parent publication references",
            id="child-without-parent-refs",
        ),
        pytest.param(
            True,
            True,
            {"run_id": "run-other"},
            {},
            "run differs",
            id="wrong-main-run",
        ),
        pytest.param(
            True,
            True,
            {"monitoring_ref": {"object_id": "trigger-other", "version": "1"}},
            {},
            "monitoring_ref differs",
            id="wrong-monitoring-ref",
        ),
        pytest.param(
            True,
            True,
            {"main_completion_id": "completion-other"},
            {},
            "main_completion_id differs",
            id="wrong-main-completion",
        ),
        pytest.param(
            True,
            True,
            {
                "decision_ref": {
                    "object_id": "monitoring-decision:other-trigger",
                    "version": "1",
                }
            },
            {},
            "decision_ref differs",
            id="wrong-child-decision",
        ),
        pytest.param(
            True,
            True,
            {},
            {"parent_confirmed": False},
            "lacks confirmed Main",
            id="unconfirmed-main",
        ),
        pytest.param(
            True,
            True,
            {},
            {"child_confirmed": False},
            "lacks confirmed Decision",
            id="unconfirmed-decision",
        ),
    ],
)
def test_matched_receipt_publication_refs_bind_exact_parent_child_chain(
    refs: bool,
    decision: bool,
    payload_overrides: Mapping[str, Any],
    record_overrides: Mapping[str, Any],
    message: str | None,
) -> None:
    definition = _definition()
    receipt = _receipt_row(
        definition,
        4,
        _matched_receipt_payload(refs=refs, decision=decision, **payload_overrides),
    )
    fixture = _fixture(
        status="WAITING",
        record=_record(**record_overrides),
        extra_events=(receipt,),
    )

    if message is None:
        result = _verify(fixture)
        assert result.dispositions == ()
        assert result.coverage["receipts"] == "MATCHED_PUBLICATION_REFS_WHEN_PRESENT"
        assert bool(result.matched_receipts) is refs
        return
    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match=message):
        _verify(fixture)


@pytest.mark.parametrize("origin", [3, 4, 9])
def test_matched_receipt_rejects_false_original_event(origin: int) -> None:
    receipt = _receipt_row(_definition(), 4, _matched_receipt_payload(original_event_id=origin))
    with pytest.raises(ScheduleCompletedDispositionIntegrityError, match="exact earlier origin"):
        _verify(_fixture(status="WAITING", extra_events=(receipt,)))


@pytest.mark.parametrize(
    ("policy", "status", "error"),
    [
        ("SKIP", "SKIPPED_POLICY", None),
        ("RECONCILE", "RECONCILED_NO_ADMISSION", None),
        ("RUN_LATEST", "SKIPPED_SUPERSEDED", None),
        ("RUN_ALL", "EXPIRED", None),
        ("SKIP", "WAITING", "disposition policy"),
        ("RUN_ALL", "SKIPPED_POLICY", "disposition policy"),
        ("RECONCILE", "SKIPPED_POLICY", "disposition policy"),
        ("SKIP", "SKIPPED_POLICY", "comparison does not bind"),
    ],
)
def test_matched_comparison_can_bind_main_without_local_work(
    policy: str, status: str, error: str | None
) -> None:
    command = _command()
    definition = _definition().model_copy(update={"catch_up_policy": policy})
    fixture = _fixture(status="SKIPPED_POLICY")
    fixture.connection.definitions = {"s": (_definition_row(definition),)}
    fixture.bindings = ScheduleMainBindings(SCHEDULE_EVENTS_REVISION, ())
    fixture.connection.comparison_rows = {
        "run": _run_row(command),
        "request": _request_row(command),
    }
    comparison = {
        "command": command,
        "budget": asdict(BUDGET),
        "trigger_id": TRIGGER_ID,
        "intake": main_intake(TRIGGER_ID, "MAIN"),
        "checked_at": definition.due_at(DAY).isoformat(),
    }
    if error == "comparison does not bind":
        comparison["budget"] = {**asdict(BUDGET), "lease_seconds": 11.0}
    disposition: dict[str, Any] = {"status": status, "comparison": comparison}
    if status == "WAITING":
        disposition["run_id"] = RUN_ID
    origin = _disposition_row(definition, 3, disposition)
    receipt = _receipt_row(definition, 4, _matched_receipt_payload(original_event_id=3))
    with pytest.MonkeyPatch.context() as patch:
        history = _History(command, {"object_id": TRIGGER_ID, "version": "1"})
        patch.setattr(
            maintenance_recovery_checks, "_monitoring_main_history_reader", lambda cas: history
        )
        if error is not None:
            fixture.connection.events[("s", 1)] = (origin, receipt)
            with pytest.raises(ScheduleCompletedDispositionIntegrityError, match=error):
                _verify(fixture)
        else:
            fixture.connection.events[("s", 1)] = (origin,)
            without_receipt = _verify(fixture)
            fixture.connection.events[("s", 1)] = (origin, receipt)
            checked = _verify(fixture)
            assert not checked.empty
            assert checked.matched_receipts[0].original_event_id == 3
            assert checked.sha256 != without_receipt.sha256
