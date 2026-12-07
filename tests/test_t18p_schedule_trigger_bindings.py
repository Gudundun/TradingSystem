"""Offline Scheduler work entry to T20 Trigger binding checks for the 0026 restore."""

import json
from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg.pq import TransactionStatus
from sqlalchemy import Connection
from sqlalchemy.exc import NoResultFound

from tests.test_market_reference import values
from tests.test_monitoring import rule_value, state
from trading_system.de.verified_contracts import ExactRef
from trading_system.monitoring.application import evaluate
from trading_system.monitoring.contracts import MonitoringSpec, ObservationCommand, digest
from trading_system.monitoring.infrastructure import MonitoringHistoryReader
from trading_system.platform import maintenance_recovery_checks
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    SCHEDULE_EVENTS_REVISION,
    ScheduleTriggerBindings,
    ScheduleTriggerIntegrityError,
    verify_schedule_triggers,
)
from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.workflow.scheduler import ScheduleDefinition, ScheduleRuleRef

DAY_1 = date(2026, 11, 19)
DAY_2 = date(2026, 11, 20)
CUTOFF = datetime(2026, 11, 20, 7, 4, tzinfo=UTC)
OBSERVED = datetime(2026, 11, 20, 7, 5, tzinfo=UTC)
PUBLISHED = datetime(2026, 11, 20, 7, 6, tzinfo=UTC)
EXPIRES = datetime(2026, 11, 20, 7, 40, tzinfo=UTC)
REGISTERED_AT = datetime(2026, 11, 19, tzinfo=UTC)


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
        rules: Sequence[Mapping[str, Any]],
        observations: Sequence[Mapping[str, Any]],
        triggers: Sequence[Mapping[str, Any]],
        revision: str = SCHEDULE_EVENTS_REVISION,
        read_only: bool = True,
        isolation: str = "repeatable read",
    ) -> None:
        self.definitions = dict(definitions)
        self.events = {scope: tuple(rows) for scope, rows in events.items()}
        self.rules = tuple(rules)
        self.observations = tuple(observations)
        self.triggers = tuple(triggers)
        self.revision = revision
        self.read_only = read_only
        self.isolation = isolation
        self.closed = False
        self.invalidated = False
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
            return _Result(scalar_value="on" if self.read_only else "off")
        if "transaction_isolation" in sql:
            return _Result(scalar_value=self.isolation)
        if "FROM public.alembic_version" in sql:
            return _Result(scalar_values=(self.revision,))
        if "pg_catalog.to_regclass(:relation)" in sql:
            assert isinstance(params, dict)
            assert "relrowsecurity" in sql
            return _Result(scalar_value=isinstance(params["relation"], str))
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
        if "SELECT DISTINCT schedule_id COLLATE" in sql:
            return _Result(scalar_values=tuple(sorted(self.definitions)))
        if "SELECT DISTINCT schedule_id, version" in sql:
            return _Result(
                rows=tuple(
                    {"schedule_id": schedule_id, "version": version}
                    for (schedule_id, version), rows in self.events.items()
                    if rows
                )
            )
        if "FROM workflow.schedule_definitions" in sql:
            assert isinstance(params, dict)
            return _Result(rows=self.definitions.get(str(params["id"]), ()))
        if "FROM workflow.schedule_events" in sql:
            assert isinstance(params, dict)
            scope = (str(params["id"]), int(params["version"]))
            return _Result(rows=self.events.get(scope, ()))
        if "FROM monitoring.rules" in sql:
            assert isinstance(params, dict)
            return _Result(
                rows=tuple(
                    row
                    for row in self.rules
                    if (row["producer"], row["rule_id"], row["version"])
                    == (params["p"], params["id"], params["v"])
                )
            )
        if "FROM monitoring.observations" in sql:
            assert isinstance(params, dict)
            return _Result(
                rows=tuple(row for row in self.observations if row["id"] == params["id"])
            )
        if "FROM monitoring.triggers" in sql:
            assert isinstance(params, dict)
            return _Result(rows=tuple(row for row in self.triggers if row["id"] == params["id"]))
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, params: object = None) -> object:
        return self.execute(statement, params).scalar()


class _ExactMarkets:
    def __init__(self, records: Mapping[tuple[str, str], Mapping[str, Any]]) -> None:
        self.records = dict(records)

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        key = (str(ref["object_id"]), str(ref["version"]))
        if key not in self.records:
            raise ValueError("exact Owner Market original is absent")
        return deepcopy(dict(self.records[key]))


class _ExactPortfolio:
    def __init__(self, records: Mapping[tuple[str, str], Mapping[str, Any]]) -> None:
        self.records = dict(records)

    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        key = (str(ref["object_id"]), str(ref["version"]))
        if key not in self.records:
            raise ValueError("exact Owner Portfolio original is absent")
        return deepcopy(dict(self.records[key]))


def _market_pair() -> tuple[dict[str, Any], dict[str, Any]]:
    base = values()
    calendar = deepcopy(base["CALENDAR"])
    calendar.update(start=DAY_1.isoformat(), end=DAY_2.isoformat())
    calendar["sessions"] = [
        {"day": DAY_1.isoformat(), "status": "OPEN"},
        {"day": DAY_2.isoformat(), "status": "OPEN"},
    ]
    pair = []
    for day, close in ((DAY_1, "12.004"), (DAY_2, "11.5")):
        bar = deepcopy(base["DAILY_BAR"])
        bar.update(
            trade_date=day.isoformat(),
            market_at=day.isoformat() + "T15:00:00+08:00",
            close=close,
        )
        pair.append(
            {
                "published_at": "2026-11-20T06:00:00Z",
                "snapshot": {
                    "input": {
                        "pit_mode": "SYSTEM_AVAILABLE",
                        "cutoff_at": "2026-11-20T05:00:00Z",
                        "requested_as_of": "2026-11-20T05:00:00Z",
                        **{
                            key: {"object_id": key, "version": "1"}
                            for key in ("instrument_ref", "rule_ref", "calendar_ref")
                        },
                    },
                    "session": {"status": "OPEN"},
                    "members": [
                        {"record": {"data": deepcopy(base["INSTRUMENT"])}},
                        {"record": {"data": deepcopy(base["RULE"])}},
                        {"record": {"data": deepcopy(calendar)}},
                        {"record": {"data": bar}},
                    ],
                },
            }
        )
    return pair[0], pair[1]


def _spec(expires_at: datetime) -> MonitoringSpec:
    body = rule_value()
    body["expires_at"] = expires_at.isoformat()
    return MonitoringSpec.model_validate_json(json.dumps(body))


def _definition(spec: MonitoringSpec, **overrides: Any) -> ScheduleDefinition:
    body: dict[str, Any] = {
        "contract_version": "schedule.definition@1",
        "schedule_id": "s",
        "version": 1,
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
        "portfolio_id": spec.portfolio_id,
        "instrument": spec.instrument,
        "calendar_ref": ExactRef(object_id="calendar_ref", version="1"),
        "rule_ref": ScheduleRuleRef.model_validate(spec.ref()),
        "venue": "SYNTHETIC",
        "timezone": "Asia/Shanghai",
        "first_date": DAY_2,
        "last_date": DAY_2,
        "local_due_time": time(15, 30),
        "on_time_seconds": 60,
        "catch_up_seconds": 3600,
        "catch_up_policy": "RUN_ALL",
    }
    body.update(overrides)
    return ScheduleDefinition.model_validate(body)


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


def _event(
    definition: ScheduleDefinition,
    semantic: str,
    *,
    kind: str = "INTENT",
    day: date = DAY_2,
    event_id: int = 2,
    recorded_at: datetime | None = None,
    reference: dict[str, str] | None = None,
    trigger_id: str | None = None,
) -> dict[str, Any]:
    column = semantic if trigger_id is None else trigger_id
    frozen = {"object_id": semantic, "version": "1"} if reference is None else reference
    window_seconds = (
        definition.on_time_seconds
        if kind == "INTENT" and definition.catch_up_policy in {"SKIP", "RECONCILE"}
        else definition.catch_up_seconds
    )
    payload: dict[str, Any] = {
        "command": {"trigger_ref": frozen},
        "budget": {},
        "admit_before": (definition.due_at(day) + timedelta(seconds=window_seconds)).isoformat(),
    }
    if kind == "CLAIM":
        payload["run_id"] = "run-1"
    return {
        "event_id": event_id,
        "schedule_id": definition.schedule_id,
        "version": definition.version,
        "logical_date": day,
        "kind": kind,
        "trigger_id": column,
        "payload": payload,
        "recorded_at": definition.due_at(day) if recorded_at is None else recorded_at,
    }


@dataclass
class _Fixture:
    spec: MonitoringSpec
    observation_id: str
    semantic: str
    definition: ScheduleDefinition
    events: list[dict[str, Any]]
    trigger_row: dict[str, Any]
    connection: _Connection
    history: MonitoringHistoryReader

    def use_definition(self, definition: ScheduleDefinition) -> None:
        self.definition = definition
        self.connection.definitions = {definition.schedule_id: (_definition_row(definition),)}
        self.use_events(self.events)

    def use_events(self, events: Sequence[dict[str, Any]], *, with_tick: bool = True) -> None:
        self.events = [dict(event) for event in events]
        tick: tuple[Mapping[str, Any], ...] = ()
        if self.events and with_tick:
            at = self.events[0]["recorded_at"]
            tick = ({"kind": "TICK", "payload": {"tick_at": at.isoformat()}},)
        self.connection.events = {
            (self.definition.schedule_id, self.definition.version): tick + tuple(self.events)
        }


def _fixture(*, expires_at: datetime = EXPIRES) -> _Fixture:
    spec = _spec(expires_at)
    previous_record, current_record = _market_pair()
    previous = {
        **previous_record,
        "snapshot_ref": {"object_id": "market-snapshot:previous", "version": "1"},
    }
    current = {
        **current_record,
        "snapshot_ref": {"object_id": "market-snapshot:current", "version": "1"},
    }
    portfolio_state = state()
    portfolio_state["as_of"] = "2026-11-20T06:30:00Z"
    command = ObservationCommand(
        rule_ref=spec.ref(),
        previous=ExactRef(object_id="market-snapshot:previous", version="1"),
        current=ExactRef(object_id="market-snapshot:current", version="1"),
        state_ref=PortfolioStateRef(object_id="TEST:portfolio", version=0),
        cutoff_at=CUTOFF,
    )
    expected_previous = deepcopy(previous)
    expected_current = deepcopy(current)
    for fact in (expected_previous, expected_current):
        fact["published_at"] = (
            datetime.fromisoformat(fact["published_at"]).astimezone(UTC).isoformat()
        )
    observation = {
        "owner": "monitoring",
        "contract_version": "monitoring.observation@1",
        "rule": spec.content(),
        "command": command.model_dump(mode="json"),
        "previous": expected_previous,
        "current": expected_current,
        "state": deepcopy(portfolio_state),
        "observed_at": OBSERVED.isoformat(),
        **evaluate(
            spec,
            command,
            expected_previous,
            expected_current,
            portfolio_state,
            OBSERVED,
        ),
    }
    assert observation["transition"] == "FALSE_TO_TRUE"
    observation_id = digest(observation)
    semantic = digest(
        {
            "rule_ref": spec.ref(),
            "portfolio": spec.portfolio_id,
            "mode": [spec.environment, spec.portfolio_mode],
            "instrument": spec.instrument,
            "sessions": observation["sessions"],
            "transition": observation["transition"],
        }
    )
    trigger = {
        "owner": "monitoring",
        "contract_version": "monitoring.trigger@1",
        "trigger_ref": {"object_id": semantic, "version": "1"},
        "rule_ref": spec.ref(),
        "route_hint": None,
        "observation_id": observation_id,
        "evidence": {
            key: observation[key]
            for key in ("rule", "previous", "current", "state", "sessions", "transition")
        },
        "published_at": PUBLISHED.isoformat(),
        "expires_at": spec.content()["expires_at"],
    }
    rule_row = {
        "producer": spec.producer,
        "rule_id": spec.rule_id,
        "version": spec.version,
        "content": spec.content(),
        "content_hash": digest(spec.content()),
    }
    observation_row = {
        "id": observation_id,
        "content": observation,
        "content_hash": digest(observation),
        "observed_at": OBSERVED,
    }
    trigger_row = {
        "id": semantic,
        "semantic_key": semantic,
        "observation_id": observation_id,
        "content": trigger,
        "content_hash": digest(trigger),
        "published_at": PUBLISHED,
    }
    definition = _definition(spec)
    events = [_event(definition, semantic)]
    connection = _Connection(
        definitions={definition.schedule_id: (_definition_row(definition),)},
        events={(definition.schedule_id, definition.version): tuple(events)},
        rules=(rule_row,),
        observations=(observation_row,),
        triggers=(trigger_row,),
    )
    history = MonitoringHistoryReader(
        _ExactMarkets(
            {
                ("market-snapshot:previous", "1"): previous,
                ("market-snapshot:current", "1"): current,
            }
        ),
        _ExactPortfolio({("TEST:portfolio", "0"): portfolio_state}),
    )
    fixture = _Fixture(
        spec=spec,
        observation_id=observation_id,
        semantic=semantic,
        definition=definition,
        events=events,
        trigger_row=trigger_row,
        connection=connection,
        history=history,
    )
    fixture.use_events(events)
    return fixture


def _verify(fixture: _Fixture) -> ScheduleTriggerBindings:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            maintenance_recovery_checks,
            "_monitoring_history_reader",
            lambda cas: fixture.history,
        )
        return verify_schedule_triggers(cast(Connection, fixture.connection), LocalCAS(Path("cas")))


def test_binds_each_work_entry_to_the_exact_owner_trigger() -> None:
    fixture = _fixture()

    result = _verify(fixture)

    assert result.revision == SCHEDULE_EVENTS_REVISION
    assert len(result.bindings) == 1
    binding = result.bindings[0]
    assert binding.event_id == 2
    assert binding.kind == "INTENT"
    assert binding.schedule_id == "s"
    assert binding.version == 1
    assert binding.logical_date == DAY_2
    assert binding.trigger_ref == fixture.semantic + "@1"
    assert binding.rule_ref == (
        f"{fixture.spec.producer}:{fixture.spec.rule_id}@{fixture.spec.version}"
        f"#{digest(fixture.spec.content())}"
    )
    assert binding.calendar_ref == "calendar_ref@1"
    assert binding.observation_id == fixture.observation_id
    assert binding.published_at == PUBLISHED
    assert binding.expires_at == EXPIRES
    assert len(binding.content_sha256) == 64
    assert result.empty is False
    assert result.coverage["t02_calendar_content"] == "NOT_COVERED"
    assert result.coverage["instrument_market_originals"] == "NOT_COVERED"
    assert result.coverage["portfolio_state_originals"] == "NOT_COVERED"
    assert result.coverage["complete_recovery_set"] is False
    assert result.coverage["runtime_activation"] is False
    assert len(result.sha256) == 64
    statements = fixture.connection.statements
    assert any("FROM monitoring.triggers" in statement for statement in statements)
    assert any("FROM monitoring.observations" in statement for statement in statements)
    assert any("FROM monitoring.rules" in statement for statement in statements)
    assert any("FROM workflow.schedule_events" in statement for statement in statements)
    assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
    lowered = " ".join(statements).lower()
    for forbidden in ("clock_timestamp", "nextval", "insert ", "update ", "delete "):
        assert forbidden not in lowered


def test_passes_the_exact_local_cas_to_the_owner_reader() -> None:
    fixture = _fixture()
    cas = LocalCAS(Path("cas"))
    seen: list[LocalCAS] = []

    def factory(value: LocalCAS) -> MonitoringHistoryReader:
        seen.append(value)
        return fixture.history

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(maintenance_recovery_checks, "_monitoring_history_reader", factory)
        verify_schedule_triggers(cast(Connection, fixture.connection), cas)

    assert seen == [cas]


def test_existing_claim_stays_bound_after_trigger_expiry() -> None:
    fixture = _fixture()
    fixture.use_events(
        [
            _event(
                fixture.definition,
                fixture.semantic,
                kind="CLAIM",
                recorded_at=datetime(2026, 12, 1, tzinfo=UTC),
            )
        ]
    )

    result = _verify(fixture)

    assert result.bindings[0].kind == "CLAIM"
    assert result.bindings[0].trigger_ref == fixture.semantic + "@1"
    assert result.bindings[0].expires_at == EXPIRES
    assert "clock_timestamp" not in " ".join(fixture.connection.statements).lower()


def test_rejects_a_local_trigger_id_without_its_exact_reference() -> None:
    fixture = _fixture()
    fixture.use_events(
        [
            _event(
                fixture.definition,
                fixture.semantic,
                reference={"object_id": "other-trigger", "version": "1"},
            )
        ]
    )

    with pytest.raises(ScheduleTriggerIntegrityError, match="frozen command"):
        _verify(fixture)


def test_rejects_a_work_entry_without_a_frozen_reference() -> None:
    fixture = _fixture()
    fixture.events[0]["payload"]["command"] = {}

    with pytest.raises(ScheduleTriggerIntegrityError, match="no exact Trigger reference"):
        _verify(fixture)


def test_rejects_a_trigger_bound_to_another_rule() -> None:
    fixture = _fixture()
    fixture.use_definition(
        _definition(
            fixture.spec,
            rule_ref=ScheduleRuleRef(
                producer="TEST:portfolio-operator",
                rule_id="close-crossing",
                version="1",
                content_hash="b" * 64,
            ),
        )
    )

    with pytest.raises(ScheduleTriggerIntegrityError, match="Trigger rule differs"):
        _verify(fixture)


def test_rejects_a_trigger_bound_to_another_calendar() -> None:
    fixture = _fixture()
    fixture.use_definition(
        _definition(
            fixture.spec,
            calendar_ref=ExactRef(object_id="other-calendar", version="1"),
        )
    )

    with pytest.raises(ScheduleTriggerIntegrityError, match="Trigger calendar differs"):
        _verify(fixture)


def test_rejects_a_logical_date_that_differs_from_the_trigger_trade_date() -> None:
    fixture = _fixture()
    definition = _definition(fixture.spec, first_date=DAY_1, last_date=DAY_2)
    fixture.use_definition(definition)
    fixture.use_events([_event(definition, fixture.semantic, day=DAY_1)])

    with pytest.raises(ScheduleTriggerIntegrityError, match="trade date differs"):
        _verify(fixture)


def test_rejects_a_trigger_published_after_its_frozen_due_time() -> None:
    fixture = _fixture()
    fixture.use_definition(_definition(fixture.spec, local_due_time=time(14, 55)))

    with pytest.raises(ScheduleTriggerIntegrityError, match="not published inside"):
        _verify(fixture)


@pytest.mark.parametrize("with_tick", [False, True])
def test_rejects_work_without_a_tick_at_or_after_due(with_tick: bool) -> None:
    fixture = _fixture()
    event = _event(
        fixture.definition,
        fixture.semantic,
        recorded_at=fixture.definition.due_at(DAY_2) - timedelta(seconds=1),
    )
    fixture.use_events([event], with_tick=with_tick)
    with pytest.raises(ScheduleTriggerIntegrityError, match="no preceding tick"):
        _verify(fixture)


def test_intent_cannot_use_a_trigger_already_expired_at_due() -> None:
    fixture = _fixture(expires_at=datetime(2026, 11, 20, 7, 30, tzinfo=UTC))
    with pytest.raises(ScheduleTriggerIntegrityError, match="no eligible Trigger window"):
        _verify(fixture)


@pytest.mark.parametrize("policy", ["SKIP", "RECONCILE"])
@pytest.mark.parametrize(
    ("kind", "seconds", "valid"),
    [
        ("INTENT", 59, True),
        ("INTENT", 60, False),
        ("CLAIM", 60, True),
    ],
)
def test_normal_window_boundary_uses_tick_for_new_intents_only(
    policy: str, kind: str, seconds: int, valid: bool
) -> None:
    fixture = _fixture()
    fixture.use_definition(_definition(fixture.spec, catch_up_policy=policy))
    fixture.use_events(
        [
            _event(
                fixture.definition,
                fixture.semantic,
                kind=kind,
                recorded_at=fixture.definition.due_at(DAY_2) + timedelta(seconds=seconds),
            )
        ]
    )
    if valid:
        assert _verify(fixture).bindings[0].kind == kind
    else:
        with pytest.raises(ScheduleTriggerIntegrityError, match="normal admission window"):
            _verify(fixture)


def test_trigger_bindings_reject_an_event_without_a_frozen_scope() -> None:
    fixture = _fixture()
    fixture.connection.definitions.clear()
    with pytest.raises(ScheduleTriggerIntegrityError, match="definition"):
        _verify(fixture)


def test_rejects_a_rule_bound_to_another_portfolio() -> None:
    fixture = _fixture()
    fixture.use_definition(_definition(fixture.spec, portfolio_id="TEST:other-portfolio"))

    with pytest.raises(ScheduleTriggerIntegrityError, match="portfolio or instrument"):
        _verify(fixture)


def test_rejects_a_trigger_with_a_foreign_owner_envelope() -> None:
    fixture = _fixture()
    trigger = deepcopy(fixture.trigger_row["content"])
    trigger["owner"] = "main"
    fixture.trigger_row["content"] = trigger
    fixture.trigger_row["content_hash"] = digest(trigger)

    with pytest.raises(ScheduleTriggerIntegrityError, match="envelope"):
        _verify(fixture)


def test_rejects_a_non_exact_trigger_version() -> None:
    fixture = _fixture()
    fixture.use_events(
        [
            _event(
                fixture.definition,
                fixture.semantic,
                reference={"object_id": fixture.semantic, "version": "2"},
            )
        ]
    )

    with pytest.raises(ScheduleTriggerIntegrityError, match="no exact T20 Trigger"):
        _verify(fixture)


def test_rejects_a_non_read_only_schedule_trigger_transaction() -> None:
    fixture = _fixture()
    fixture.connection.read_only = False

    with pytest.raises(ScheduleTriggerIntegrityError, match="transaction is unavailable"):
        _verify(fixture)


def test_requires_the_exact_local_cas() -> None:
    fixture = _fixture()

    with pytest.raises(TypeError, match="Exact LocalCAS"):
        verify_schedule_triggers(cast(Connection, fixture.connection), cast(LocalCAS, object()))


def test_reports_an_empty_schedule_explicitly() -> None:
    fixture = _fixture()
    fixture.connection.definitions = {}
    fixture.connection.events = {}

    result = _verify(fixture)

    assert result.empty is True
    assert result.bindings == ()
