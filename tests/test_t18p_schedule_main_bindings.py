"""Offline Scheduler work entry to Main admission binding checks for the 0026 restore."""

from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from psycopg.pq import TransactionStatus
from sqlalchemy import Connection
from sqlalchemy.exc import NoResultFound

from trading_system.de.verified_contracts import ExactRef
from trading_system.monitoring.contracts import encoded
from trading_system.platform import maintenance_recovery_checks
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    SCHEDULE_EVENTS_REVISION,
    ScheduleMainBindingIntegrityError,
    ScheduleMainBindings,
    verify_schedule_main_bindings,
)
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.monitoring.infrastructure import (
    DEFINITION as MAIN_DEFINITION,
)
from trading_system.workflow.monitoring.infrastructure import (
    OPERATION as MAIN_OPERATION,
)
from trading_system.workflow.monitoring.infrastructure import (
    MonitoringReevaluation,
    intake,
)
from trading_system.workflow.scheduler import ScheduleDefinition, ScheduleRuleRef

DAY = date(2026, 11, 20)
REGISTERED_AT = datetime(2026, 11, 1, 8, tzinfo=UTC)
TRIGGER_ID = "trigger-main"
RUN_ID = "run-main"
REQUEST_ID = "request-main"
SOURCE_UTC = ZoneInfo("UTC")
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

    def all(self) -> Sequence[object]:
        return self._values


class _Mappings:
    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = rows

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        return iter(self._rows)

    def all(self) -> Sequence[Mapping[str, Any]]:
        return self._rows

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


class _Connection:
    def __init__(
        self,
        *,
        definitions: Mapping[str, Sequence[Mapping[str, Any]]],
        events: Mapping[tuple[str, int], Sequence[Mapping[str, Any]]],
        runs: Mapping[str, Mapping[str, Any]],
        requests: Sequence[Mapping[str, Any]],
        inputs: set[str],
        read_only: bool = True,
        isolation: str = "repeatable read",
    ) -> None:
        self.definitions = dict(definitions)
        self.events = {scope: tuple(rows) for scope, rows in events.items()}
        self.runs = dict(runs)
        self.requests = tuple(requests)
        self.inputs = set(inputs)
        self.read_only = read_only
        self.isolation = isolation
        self.statements: list[str] = []
        self.closed = False
        self.invalidated = False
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
            return _Result(scalar_value="on" if self.read_only else "off")
        if "transaction_isolation" in sql:
            return _Result(scalar_value=self.isolation)
        if "FROM public.alembic_version" in sql:
            return _Result(scalar_values=(SCHEDULE_EVENTS_REVISION,))
        if "virtualtransaction" in sql:
            return _Result(scalar_value="43:3/27")
        if "SELECT current_user" in sql or "SELECT session_user" in sql:
            return _Result(scalar_value="t18p_reader")
        if "c.relname = ANY(:names)" in sql:
            assert isinstance(params, dict)
            return _Result(
                rows=tuple(
                    {
                        "relation": name,
                        "relkind": "r",
                        "relrowsecurity": False,
                        "relforcerowsecurity": False,
                        "has_children": False,
                    }
                    for name in params["names"]
                )
            )
        if "c.relname = 'schedule_definitions'" in sql:
            return _Result(rows=({"relkind": "r", "relrowsecurity": False},))
        if "a.attname = 'registered_at'" in sql:
            return _Result(scalar_value=True)
        if "SELECT DISTINCT schedule_id, version" in sql:
            return _Result(
                rows=tuple(
                    {"schedule_id": schedule_id, "version": version}
                    for schedule_id, version in sorted(self.events)
                )
            )
        if "SELECT DISTINCT schedule_id COLLATE" in sql:
            return _Result(scalar_values=tuple(sorted(self.definitions)))
        if "SELECT EXISTS" in sql and "workflow.monitoring_inputs" in sql:
            assert isinstance(params, dict)
            return _Result(scalar_value=params["id"] in self.inputs)
        if "FROM workflow.schedule_definitions" in sql:
            assert isinstance(params, dict)
            return _Result(rows=self.definitions.get(str(params["id"]), ()))
        if "FROM workflow.schedule_events" in sql:
            assert isinstance(params, dict)
            scope = (str(params["id"]), int(params["version"]))
            return _Result(rows=self.events.get(scope, ()))
        if "FROM workflow.runs WHERE intake_key=:key" in sql:
            assert isinstance(params, dict)
            found = self.runs.get(str(params["key"]))
            return _Result(rows=() if found is None else (found,))
        if "AS frozen_trigger" in sql:
            assert params == {"definition": MAIN_DEFINITION}
            return _Result(
                rows=tuple(
                    {
                        "intake_key": row["intake_key"],
                        "frozen_trigger": row["specification"]["inputs"]["monitoring_ref"][
                            "object_id"
                        ],
                        "original_trigger": row["specification"]["admission_specification"][
                            "inputs"
                        ]["trigger_ref"]["object_id"],
                    }
                    for row in self.runs.values()
                    if row["definition"] == MAIN_DEFINITION
                )
            )
        if "FROM workflow.requests WHERE run_id=:id" in sql:
            assert isinstance(params, dict)
            return _Result(
                rows=tuple(row for row in self.requests if str(row["run_id"]) == str(params["id"]))
            )
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, params: object = None) -> object:
        return self.execute(statement, params).scalar()


class _History:
    def __init__(self, command: Mapping[str, Any], trigger_ref: Mapping[str, str]) -> None:
        self.command = deepcopy(dict(command))
        self.trigger_ref = deepcopy(dict(trigger_ref))
        self.requested: list[str] = []
        self.parser = maintenance_recovery_checks._monitoring_main_history_reader(
            LocalCAS(Path("cas"))
        )

    def read_frozen(self, transaction: object, identity: str) -> dict[str, Any]:
        self.requested.append(identity)
        return {
            "command": deepcopy(self.command),
            "trigger": {"trigger_ref": deepcopy(self.trigger_ref)},
        }

    def parse_command(self, inputs: dict[str, Any]) -> MonitoringReevaluation:
        return self.parser.parse_command(inputs)


def _command() -> dict[str, Any]:
    return MonitoringReevaluation.model_validate_json(
        encoded(
            {
                "contract_version": MAIN_DEFINITION,
                "trigger_ref": {"object_id": TRIGGER_ID, "version": "1"},
                "decision": {
                    "provenance": "SYNTHETIC_TEST",
                    "decision_id": "monitoring-decision:" + TRIGGER_ID,
                    "thesis_ref": {"object_id": "thesis-main", "version": "1"},
                    "valuation_branch_ref": None,
                    "policy_context_ref": {"object_id": "policy-main", "version": "1"},
                    "portfolio_context": {
                        "context_ref": {"object_id": "context-main", "version": "1"},
                        "kind": "SYNTHETIC_NON_PORTFOLIO_STATE",
                        "description": "Synthetic Main recovery fixture",
                    },
                    "declaration": {
                        "kind": "SYNTHETIC_OPERATOR_ASSERTION",
                        "actor": "TEST:operator",
                        "readiness": "READY",
                        "support": ["Synthetic trigger evidence"],
                        "counter_evidence": [],
                        "challenge_checked": True,
                        "basis_refs": [{"object_id": "evidence-main", "version": "1"}],
                        "business_reason": "Synthetic NO_ACTION recovery fixture",
                    },
                    "outcome": "NO_ACTION",
                    "expires_at": "2026-11-20T08:00:00Z",
                    "candidate": None,
                },
            }
        )
    ).model_dump(mode="json")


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


def _event(definition: ScheduleDefinition, command: Mapping[str, Any], kind: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "command": deepcopy(dict(command)),
        "budget": asdict(BUDGET),
        "admit_before": (
            definition.due_at(DAY) + timedelta(seconds=definition.catch_up_seconds)
        ).isoformat(),
    }
    if kind == "CLAIM":
        payload["run_id"] = RUN_ID
    return {
        "event_id": 2,
        "schedule_id": definition.schedule_id,
        "version": definition.version,
        "logical_date": DAY,
        "kind": kind,
        "batch_id": None,
        "trigger_id": TRIGGER_ID,
        "payload": payload,
        "recorded_at": definition.due_at(DAY) + timedelta(seconds=5),
    }


def _specification(command: Mapping[str, Any]) -> dict[str, Any]:
    admission = {
        "value": 0,
        "policy": asdict(BUDGET),
        "environment": "TEST",
        "definition": MAIN_DEFINITION,
        "inputs": deepcopy(dict(command)),
    }
    return {
        **admission,
        "inputs": {"monitoring_ref": {"object_id": TRIGGER_ID, "version": "1"}},
        "admission_specification": admission,
    }


def _run_row(command: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": RUN_ID,
        "intake_key": intake(TRIGGER_ID, "MAIN"),
        "definition": MAIN_DEFINITION,
        "specification": _specification(command),
        "state": "PENDING",
        "created_at": REGISTERED_AT,
        "deadline": REGISTERED_AT + timedelta(seconds=60),
        "blocked_reason": None,
    }


def _request_row(command: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": REQUEST_ID,
        "run_id": RUN_ID,
        "step": 0,
        "operation": MAIN_OPERATION,
        "specification": _specification(command),
        "completion_id": "completion-main",
        "state": "READY",
        "attempts": 0,
        "retry_at": None,
        "result_ref": None,
    }


@dataclass
class _Fixture:
    definition: ScheduleDefinition
    command: dict[str, Any]
    connection: _Connection
    history: _History
    run: dict[str, Any] | None
    request: dict[str, Any] | None

    def work_row(self) -> dict[str, Any]:
        scope = (self.definition.schedule_id, self.definition.version)
        return cast(dict[str, Any], self.connection.events[scope][0])


def _fixture(*, kind: str = "INTENT", with_run: bool = True) -> _Fixture:
    command = _command()
    definition = _definition()
    run = _run_row(command) if with_run else None
    request = _request_row(command) if with_run else None
    scope = (definition.schedule_id, definition.version)
    connection = _Connection(
        definitions={definition.schedule_id: (_definition_row(definition),)},
        events={scope: (_event(definition, command, kind),)},
        runs={} if run is None else {str(run["intake_key"]): run},
        requests=() if request is None else (request,),
        inputs=set() if run is None else {TRIGGER_ID},
    )
    return _Fixture(
        definition=definition,
        command=command,
        connection=connection,
        history=_History(command, {"object_id": TRIGGER_ID, "version": "1"}),
        run=run,
        request=request,
    )


def _verify(
    fixture: _Fixture, source_timezone: ZoneInfo | None = SOURCE_UTC
) -> ScheduleMainBindings:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            maintenance_recovery_checks,
            "_monitoring_main_history_reader",
            lambda cas: fixture.history,
        )
        return verify_schedule_main_bindings(
            cast(Connection, fixture.connection),
            LocalCAS(Path("cas")),
            source_admission_timezone=source_timezone,
        )


def test_unsubmitted_intent_is_legal_without_a_main_run() -> None:
    fixture = _fixture(kind="INTENT", with_run=False)

    result = _verify(fixture)

    assert result.revision == SCHEDULE_EVENTS_REVISION
    binding = result.bindings[0]
    assert binding.kind == "INTENT"
    assert binding.state == "UNSUBMITTED"
    assert binding.run_id is None
    assert binding.request_id is None
    assert binding.intake_key == intake(TRIGGER_ID, "MAIN")
    assert fixture.history.requested == []
    assert result.empty is False
    assert result.coverage["schedule_receipt_and_disposition_publication"] == "NOT_COVERED"
    assert result.coverage["decision_originals"] == "NOT_INDEPENDENTLY_VERIFIED"
    assert len(result.sha256) == 64
    assert all(
        statement.lstrip().upper().startswith("SELECT")
        for statement in fixture.connection.statements
    )


@pytest.mark.parametrize("missing_decision", [True, False])
def test_unsubmitted_intent_still_requires_exact_main_command(missing_decision: bool) -> None:
    fixture = _fixture(kind="INTENT", with_run=False)
    command = fixture.work_row()["payload"]["command"]
    if missing_decision:
        del command["decision"]
    else:
        command["decision"]["decision_id"] = "monitoring-decision:another-trigger"
    with pytest.raises(ScheduleMainBindingIntegrityError, match="not an exact Main command"):
        _verify(fixture)
    assert fixture.history.requested == []


def test_claim_binds_the_exact_persisted_main_run_and_request() -> None:
    fixture = _fixture(kind="CLAIM")

    result = _verify(fixture)

    binding = result.bindings[0]
    assert binding.kind == "CLAIM"
    assert binding.state == "CLAIMED"
    assert binding.trigger_ref == TRIGGER_ID + "@1"
    assert binding.run_id == RUN_ID
    assert binding.request_id == REQUEST_ID
    assert fixture.history.requested == [TRIGGER_ID]
    lowered = " ".join(fixture.connection.statements).lower()
    for forbidden in ("clock_timestamp", "nextval", "insert ", "update ", "delete "):
        assert forbidden not in lowered


def test_interrupted_submit_leaves_a_legal_admitted_intent() -> None:
    fixture = _fixture(kind="INTENT")

    result = _verify(fixture)

    binding = result.bindings[0]
    assert binding.kind == "INTENT"
    assert binding.state == "ADMITTED"
    assert binding.run_id == RUN_ID
    assert binding.request_id == REQUEST_ID


def test_raw_admitted_command_is_parsed_to_its_frozen_canonical_form() -> None:
    fixture = _fixture(kind="CLAIM")
    raw = deepcopy(fixture.command)
    raw["decision"]["expires_at"] = "2026-11-20T08:00:00+00:00"
    fixture.work_row()["payload"]["command"] = deepcopy(raw)
    assert fixture.run is not None
    assert fixture.request is not None
    fixture.run["specification"]["admission_specification"]["inputs"] = deepcopy(raw)
    fixture.request["specification"] = deepcopy(fixture.run["specification"])

    result = _verify(fixture)

    assert result.bindings[0].state == "CLAIMED"


def test_rejects_a_scheduled_command_that_differs_from_the_frozen_main_input() -> None:
    fixture = _fixture(kind="CLAIM")
    fixture.history.command["decision"]["decision_id"] = "monitoring-decision:other"

    with pytest.raises(ScheduleMainBindingIntegrityError, match="frozen Main admission"):
        _verify(fixture)


def test_rejects_a_scheduled_budget_that_differs_from_the_persisted_run_policy() -> None:
    fixture = _fixture(kind="CLAIM")
    row = fixture.work_row()
    row["payload"]["budget"] = {**asdict(BUDGET), "lease_seconds": 11.0}

    with pytest.raises(ScheduleMainBindingIntegrityError, match="Main run specification"):
        _verify(fixture)


def test_rejects_a_claim_run_id_from_another_main_run() -> None:
    fixture = _fixture(kind="CLAIM")
    fixture.work_row()["payload"]["run_id"] = "run-other"

    with pytest.raises(ScheduleMainBindingIntegrityError, match="claim run ID"):
        _verify(fixture)


def test_rejects_a_main_run_with_a_foreign_intake_key() -> None:
    fixture = _fixture(kind="CLAIM")
    assert fixture.run is not None
    fixture.run["intake_key"] = "monitoring:other-trigger:MAIN"

    with pytest.raises(ScheduleMainBindingIntegrityError, match="causal intake key"):
        _verify(fixture)


@pytest.mark.parametrize("with_canonical_run", [False, True])
def test_rejects_main_run_hidden_under_a_foreign_namespace(with_canonical_run: bool) -> None:
    fixture = _fixture(with_run=with_canonical_run)
    foreign_key = "elsewhere:main"
    fixture.connection.runs[foreign_key] = {
        **_run_row(fixture.command),
        "intake_key": foreign_key,
        "id": "misrouted-main",
    }
    with pytest.raises(ScheduleMainBindingIntegrityError, match="causal intake key"):
        _verify(fixture)


@pytest.mark.parametrize("naive", [False, True])
def test_main_run_deadline_must_match_the_frozen_elapsed_budget(naive: bool) -> None:
    fixture = _fixture(kind="CLAIM")
    assert fixture.run is not None
    original = fixture.run["deadline"]
    fixture.run["deadline"] = (
        original.replace(tzinfo=None) if naive else original + timedelta(days=1)
    )
    with pytest.raises(ScheduleMainBindingIntegrityError, match="deadline differs"):
        _verify(fixture)


def test_main_run_deadline_replays_original_session_across_dst() -> None:
    fixture = _fixture(kind="CLAIM")
    assert fixture.run is not None
    source = ZoneInfo("America/New_York")
    created = datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=source)
    fixture.run["created_at"] = created.astimezone(UTC)
    fixture.run["deadline"] = (created + timedelta(seconds=BUDGET.elapsed_seconds)).astimezone(UTC)

    assert _verify(fixture, source).bindings[0].state == "CLAIMED"
    with pytest.raises(ScheduleMainBindingIntegrityError, match="deadline differs"):
        _verify(fixture, ZoneInfo("UTC"))


def test_persisted_run_needs_its_independently_known_source_timezone() -> None:
    with pytest.raises(
        ScheduleMainBindingIntegrityError, match="original source admission timezone"
    ):
        _verify(_fixture(kind="CLAIM"), None)
    pending = _verify(_fixture(kind="INTENT", with_run=False), None)
    assert pending.bindings[0].state == "UNSUBMITTED"


def test_rejects_a_request_specification_that_differs_from_its_admitted_run() -> None:
    fixture = _fixture(kind="CLAIM")
    assert fixture.request is not None
    fixture.request["specification"]["admission_specification"]["policy"] = {
        **asdict(BUDGET),
        "lease_seconds": 99.0,
    }

    with pytest.raises(ScheduleMainBindingIntegrityError, match="request specification"):
        _verify(fixture)


def test_rejects_a_frozen_trigger_reference_that_differs_from_the_schedule() -> None:
    fixture = _fixture(kind="CLAIM")
    fixture.history.trigger_ref = {"object_id": "other-trigger", "version": "1"}

    with pytest.raises(ScheduleMainBindingIntegrityError, match="frozen Main Trigger reference"):
        _verify(fixture)


def test_claim_cannot_omit_its_exact_main_run() -> None:
    fixture = _fixture(kind="CLAIM", with_run=False)

    with pytest.raises(ScheduleMainBindingIntegrityError, match="CLAIM has no exact Main run"):
        _verify(fixture)


def test_intent_cannot_hide_a_frozen_main_input_without_a_run() -> None:
    fixture = _fixture(kind="INTENT", with_run=False)
    fixture.connection.inputs.add(TRIGGER_ID)

    with pytest.raises(
        ScheduleMainBindingIntegrityError,
        match="frozen Main input without a run",
    ):
        _verify(fixture)


def test_requires_a_read_only_repeatable_read_transaction() -> None:
    fixture = _fixture(kind="INTENT")
    fixture.connection.read_only = False

    with pytest.raises(ScheduleMainBindingIntegrityError, match="transaction is unavailable"):
        _verify(fixture)
