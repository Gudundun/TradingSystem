"""Offline Scheduler event and batch causality checks for the 0026 restore."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg.pq import TransactionStatus
from sqlalchemy import Connection

from trading_system.de.verified_contracts import ExactRef
from trading_system.platform.maintenance_recovery_checks import (
    SCHEDULE_EVENTS_REVISION,
    ScheduleEventIntegrityError,
    ScheduleEventInventory,
    verify_schedule_events,
)
from trading_system.workflow.scheduler import ScheduleDefinition, ScheduleRuleRef

REGISTERED_AT = datetime(2026, 11, 1, 8, tzinfo=UTC)
DAY_1 = date(2026, 11, 20)
DAY_2 = date(2026, 11, 21)
DAY_3 = date(2026, 11, 22)
BIGINT_MAX = 2**63 - 1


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


class FakeConnection:
    def __init__(
        self,
        *,
        definitions: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        events: Mapping[tuple[str, int], Sequence[Mapping[str, Any]]] | None = None,
        revisions: Sequence[str] = (SCHEDULE_EVENTS_REVISION,),
        active: bool = True,
        read_only: bool = True,
        autocommit: bool = False,
        isolation: str = "repeatable read",
        schedule_table: bool = True,
        identity: Sequence[Mapping[str, Any]] | None = None,
        sequence: Mapping[str, Any] | None = None,
        event_count: int | None = None,
    ) -> None:
        self.active, self.read_only = active, read_only
        self.dialect = SimpleNamespace(name="postgresql", driver="psycopg")
        self.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(
                autocommit=autocommit,
                info=SimpleNamespace(transaction_status=TransactionStatus.INTRANS),
            )
        )
        self.isolation = isolation
        self.revisions = revisions
        self.schedule_table = schedule_table
        self.identity = (_default_identity(),) if identity is None else tuple(identity)
        self.definitions = {} if definitions is None else dict(definitions)
        self.events = {
            scope: tuple(rows) for scope, rows in ({} if events is None else events).items()
        }
        all_events = [row for rows in self.events.values() for row in rows]
        max_event_id = max((int(row["event_id"]) for row in all_events), default=None)
        self.sequence = _default_sequence(max_event_id) if sequence is None else dict(sequence)
        self.event_count = len(all_events) if event_count is None else event_count
        self.statements: list[str] = []
        self.events_rls = False

    def in_transaction(self) -> bool:
        return self.active

    def execute(self, statement: object, params: object = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if "transaction_read_only" in sql:
            return _Result(scalar_value="on" if self.read_only else "off")
        if "transaction_isolation" in sql:
            return _Result(scalar_value=self.isolation)
        if "c.relname = ANY(:names)" in sql:
            assert params == {
                "schema": "workflow",
                "names": ["schedule_definitions", "schedule_events"],
            }
            return _Result(
                rows=tuple(
                    {
                        "relation": name,
                        "relkind": "r",
                        "relrowsecurity": name == "schedule_events" and self.events_rls,
                        "relforcerowsecurity": False,
                        "has_children": False,
                    }
                    for name in params["names"]
                )
            )
        if "FROM public.alembic_version" in sql:
            return _Result(scalar_values=self.revisions)
        if "to_regclass('workflow.schedule_events')" in sql:
            return _Result(scalar_value=self.schedule_table)
        if "FROM pg_catalog.pg_attribute a" in sql:
            return _Result(rows=self.identity)
        if "FROM pg_catalog.pg_sequence AS p" in sql:
            return _Result(rows=(self.sequence,))
        if "max(event_id) FROM workflow.schedule_events" in sql:
            value = max(
                (int(row["event_id"]) for rows in self.events.values() for row in rows),
                default=None,
            )
            return _Result(scalar_value=value)
        if "pg_catalog.pg_class AS c" in sql and "schedule_definitions" in sql:
            return _Result(rows=({"relkind": "r", "relrowsecurity": False},))
        if "a.attname = 'registered_at'" in sql:
            return _Result(scalar_value=True)
        if 'SELECT DISTINCT schedule_id COLLATE pg_catalog."C" AS schedule_id' in sql:
            return _Result(scalar_values=tuple(sorted(self.definitions)))
        if "SELECT DISTINCT schedule_id, version" in sql:
            return _Result(
                rows=tuple(
                    {"schedule_id": schedule_id, "version": version}
                    for schedule_id, version in sorted(self.events)
                )
            )
        if "count(*) FROM workflow.schedule_events" in sql:
            return _Result(scalar_value=self.event_count)
        if "FROM workflow.schedule_definitions" in sql:
            assert isinstance(params, dict)
            return _Result(rows=self.definitions.get(str(params["id"]), ()))
        if "FROM workflow.schedule_events" in sql:
            assert isinstance(params, dict)
            scope = (str(params["id"]), int(params["version"]))
            return _Result(rows=self.events.get(scope, ()))
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, params: object = None) -> object:
        return self.execute(statement, params).scalar()


def _default_identity() -> dict[str, Any]:
    return {
        "table_kind": "r",
        "identity_kind": "a",
        "is_bigint": True,
        "sequence_schema": "workflow",
        "sequence_name": "schedule_events_event_id_seq",
        "dependency_type": "i",
    }


def _default_sequence(max_event_id: int | None) -> dict[str, Any]:
    return {
        "seqincrement": 1,
        "seqmin": 1,
        "seqmax": BIGINT_MAX,
        "seqstart": 1,
        "seqcache": 1,
        "seqcycle": False,
        "last_value": 1 if max_event_id is None else max_event_id,
        "is_called": max_event_id is not None,
    }


def _definition() -> ScheduleDefinition:
    return ScheduleDefinition.model_validate(
        {
            "contract_version": "schedule.definition@1",
            "schedule_id": "s",
            "version": 1,
            "environment": "TEST",
            "portfolio_mode": "SHADOW",
            "portfolio_id": "test-portfolio",
            "instrument": "002594.SZ",
            "calendar_ref": ExactRef(object_id="test-calendar", version="1"),
            "rule_ref": ScheduleRuleRef(
                producer="TEST:portfolio-operator",
                rule_id="r",
                version="1",
                content_hash="a" * 64,
            ),
            "venue": "TEST",
            "timezone": "Asia/Shanghai",
            "first_date": DAY_1,
            "last_date": date(2026, 11, 25),
            "local_due_time": time(15, 30),
            "on_time_seconds": 60,
            "catch_up_seconds": 3600,
            "catch_up_policy": "RUN_LATEST",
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


def _at(second: int) -> datetime:
    return datetime(2026, 11, 21, 7, 35, second, tzinfo=UTC)


def _event(
    event_id: int,
    definition: ScheduleDefinition,
    kind: str,
    *,
    day: date | None = None,
    batch_id: int | None = None,
    trigger_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
    recorded_at: datetime,
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "schedule_id": definition.schedule_id,
        "version": definition.version,
        "logical_date": day,
        "kind": kind,
        "batch_id": batch_id,
        "trigger_id": trigger_id,
        "payload": dict(payload or {}),
        "recorded_at": recorded_at,
    }


def _work_payload(
    definition: ScheduleDefinition,
    day: date,
    *,
    trigger_id: str,
    run_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "command": {"trigger_ref": {"object_id": trigger_id}},
        "budget": {},
        "admit_before": (
            definition.due_at(day) + timedelta(seconds=definition.catch_up_seconds)
        ).isoformat(),
    }
    if run_id is not None:
        payload["run_id"] = run_id
    return payload


def _baseline() -> list[dict[str, Any]]:
    definition = _definition()
    return [
        _event(
            1,
            definition,
            "TICK",
            payload={"tick_at": _at(0).isoformat()},
            recorded_at=_at(0),
        ),
        _event(
            2,
            definition,
            "BATCH_OPEN",
            payload={"tick_at": _at(0).isoformat()},
            recorded_at=_at(1),
        ),
        _event(3, definition, "BATCH_DATE", day=DAY_1, batch_id=2, recorded_at=_at(2)),
        _event(4, definition, "BATCH_DATE", day=DAY_2, batch_id=2, recorded_at=_at(3)),
        _event(
            5,
            definition,
            "DISPOSITION",
            day=DAY_2,
            payload={"status": "SKIPPED_SUPERSEDED"},
            recorded_at=_at(4),
        ),
        _event(
            6,
            definition,
            "INTENT",
            day=DAY_1,
            batch_id=2,
            trigger_id="trigger-1",
            payload=_work_payload(definition, DAY_1, trigger_id="trigger-1"),
            recorded_at=_at(5),
        ),
        _event(
            7,
            definition,
            "DISPOSITION",
            day=DAY_1,
            payload={"status": "WAITING", "run_id": "run-1"},
            recorded_at=_at(6),
        ),
        _event(
            8,
            definition,
            "DISPOSITION",
            day=DAY_1,
            payload={
                "status": "COMPLETED",
                "run_id": "run-1",
                "outcome": "NO_ACTION",
            },
            recorded_at=_at(7),
        ),
        _event(
            9,
            definition,
            "BATCH_CLOSE",
            batch_id=2,
            payload={"reason": "SELECTED"},
            recorded_at=_at(8),
        ),
        _event(
            10,
            definition,
            "RECEIPT",
            day=DAY_1,
            payload={
                "original_event_id": 6,
                "status": "MATCHED",
                "run_id": "run-1",
                "checked_at": _at(9).isoformat(),
            },
            recorded_at=_at(9),
        ),
    ]


def _claim_rows() -> list[dict[str, Any]]:
    definition = _definition()
    return [
        _event(
            1,
            definition,
            "TICK",
            payload={"tick_at": _at(0).isoformat()},
            recorded_at=_at(0),
        ),
        _event(
            2,
            definition,
            "CLAIM",
            day=DAY_1,
            trigger_id="trigger-2",
            payload=_work_payload(definition, DAY_1, trigger_id="trigger-2", run_id="run-2"),
            recorded_at=_at(1),
        ),
        _event(
            3,
            definition,
            "DISPOSITION",
            day=DAY_1,
            payload={"status": "COMPLETED", "run_id": "run-2", "outcome": "NO_ACTION"},
            recorded_at=_at(2),
        ),
    ]


def _fake(rows: Sequence[Mapping[str, Any]]) -> FakeConnection:
    definition = _definition()
    return FakeConnection(
        definitions={"s": (_definition_row(definition),)},
        events={("s", 1): tuple(rows)},
    )


def _verify(connection: FakeConnection) -> ScheduleEventInventory:
    return verify_schedule_events(cast(Connection, connection))


def _replace(
    rows: Sequence[Mapping[str, Any]], target_id: int, **changes: Any
) -> list[dict[str, Any]]:
    updated = [dict(row) for row in rows]
    target = next(row for row in updated if row["event_id"] == target_id)
    target.update(changes)
    return updated


def _payload(
    rows: Sequence[Mapping[str, Any]], event_id: int, **changes: Any
) -> list[dict[str, Any]]:
    updated = [dict(row) for row in rows]
    target = next(row for row in updated if row["event_id"] == event_id)
    target["payload"] = {**target["payload"], **changes}
    return updated


def _without(rows: Sequence[Mapping[str, Any]], event_id: int) -> list[dict[str, Any]]:
    return [dict(row) for row in rows if row["event_id"] != event_id]


def test_verifies_a_complete_selected_batch() -> None:
    connection = _fake(_baseline())

    inventory = _verify(connection)

    assert [event.event_id for event in inventory.events] == list(range(1, 11))
    assert [event.kind for event in inventory.events] == [
        "TICK",
        "BATCH_OPEN",
        "BATCH_DATE",
        "BATCH_DATE",
        "DISPOSITION",
        "INTENT",
        "DISPOSITION",
        "DISPOSITION",
        "BATCH_CLOSE",
        "RECEIPT",
    ]
    assert inventory.events[5].batch_id == 2
    assert inventory.events[5].trigger_id == "trigger-1"
    assert inventory.events[9].payload_hash
    assert inventory.sequence.next_event_id == 11
    assert inventory.definitions.records[0].version == 1
    assert not inventory.empty
    assert all(statement.lstrip().startswith("SELECT") for statement in connection.statements)
    assert not any("nextval" in statement.lower() for statement in connection.statements)


def test_keeps_an_open_batch_and_unclaimed_intent_pending() -> None:
    rows = _without(_baseline(), 8)
    rows = _without(rows, 9)
    rows = _without(rows, 10)

    inventory = _verify(_fake(rows))

    assert [event.kind for event in inventory.events][-2:] == ["INTENT", "DISPOSITION"]
    assert not any(event.kind == "BATCH_CLOSE" for event in inventory.events)
    assert not any(event.kind == "CLAIM" for event in inventory.events)


def test_keeps_a_claimed_run_without_an_intent() -> None:
    inventory = _verify(_fake(_claim_rows()))

    assert [event.kind for event in inventory.events] == ["TICK", "CLAIM", "DISPOSITION"]
    assert inventory.events[1].batch_id is None


def test_reports_an_empty_scheduler_explicitly() -> None:
    inventory = verify_schedule_events(cast(Connection, FakeConnection()))

    assert inventory.empty
    assert inventory.events == ()
    assert inventory.definitions.empty
    assert inventory.sequence.next_event_id == 1


@pytest.mark.parametrize(
    "revisions",
    [
        (),
        ("0025_learning_review",),
        (SCHEDULE_EVENTS_REVISION, SCHEDULE_EVENTS_REVISION),
    ],
)
def test_rejects_a_non_0026_revision_through_the_event_check(
    revisions: Sequence[str],
) -> None:
    with pytest.raises(ScheduleEventIntegrityError, match="sequence is not restorable"):
        _verify(FakeConnection(revisions=revisions))


@pytest.mark.parametrize(
    ("rows", "match"),
    [
        (_replace(_baseline(), 5, event_id=4), "strict identity order"),
        (_replace(_baseline(), 5, logical_date=date(2026, 12, 1)), "outside its frozen"),
        (
            _replace(_baseline(), 5, recorded_at=REGISTERED_AT - timedelta(seconds=1)),
            "predates its definition",
        ),
        (_replace(_baseline(), 4, batch_id=999), "outside its open batch"),
        (
            _replace(
                _baseline(),
                2,
                payload={"tick_at": datetime(2026, 11, 20, 7, 34, tzinfo=UTC).isoformat()},
            ),
            "latest tick",
        ),
        (_replace(_baseline(), 6, trigger_id="trigger-9"), "differs from its command"),
        (
            _payload(_baseline(), 6, admit_before="2026-11-20T09:30:00+00:00"),
            "outside its frozen period",
        ),
        (_payload(_baseline(), 7, status="DONE"), "unknown status"),
    ],
)
def test_rejects_tampered_identity_time_and_batch_fields(
    rows: Sequence[Mapping[str, Any]], match: str
) -> None:
    with pytest.raises(ScheduleEventIntegrityError, match=match):
        _verify(_fake(rows))


def test_rejects_an_intent_before_a_later_member_settles() -> None:
    with pytest.raises(ScheduleEventIntegrityError, match="later members settle"):
        _verify(_fake(_without(_baseline(), 5)))


def test_rejects_an_intent_outside_its_batch_members() -> None:
    definition = _definition()
    rows = _replace(_baseline(), 6, logical_date=DAY_3)
    rows = _payload(
        rows,
        6,
        admit_before=(
            definition.due_at(DAY_3) + timedelta(seconds=definition.catch_up_seconds)
        ).isoformat(),
    )

    with pytest.raises(ScheduleEventIntegrityError, match="not a member of its batch"):
        _verify(_fake(rows))


def test_rejects_a_close_before_members_settle() -> None:
    rows = _without(_baseline(), 5)
    rows = _without(rows, 6)
    rows = _payload(rows, 9, reason="NO_ELIGIBLE_PERIOD")

    with pytest.raises(ScheduleEventIntegrityError, match="members settle"):
        _verify(_fake(rows))


def test_rejects_a_close_reason_without_selection() -> None:
    with pytest.raises(ScheduleEventIntegrityError, match="close reason"):
        _verify(_fake(_payload(_baseline(), 9, reason="NO_ELIGIBLE_PERIOD")))


def test_rejects_a_duplicate_trigger_identity() -> None:
    definition = _definition()
    rows = _baseline()
    rows.append(
        _event(
            11,
            definition,
            "INTENT",
            day=DAY_3,
            trigger_id="trigger-1",
            payload=_work_payload(definition, DAY_3, trigger_id="trigger-1"),
            recorded_at=_at(20),
        )
    )

    with pytest.raises(ScheduleEventIntegrityError, match="reuses a trigger identity"):
        _verify(_fake(rows))


def test_rejects_a_receipt_bound_to_a_non_work_event() -> None:
    with pytest.raises(ScheduleEventIntegrityError, match="not a disposition or work"):
        _verify(_fake(_payload(_baseline(), 10, original_event_id=4)))


def test_rejects_a_receipt_bound_to_a_different_date() -> None:
    rows = _payload(_baseline(), 5, comparison={})
    with pytest.raises(ScheduleEventIntegrityError, match="different date"):
        _verify(_fake(_payload(rows, 10, original_event_id=5)))


def test_rejects_a_receipt_with_two_origins() -> None:
    with pytest.raises(ScheduleEventIntegrityError, match="exactly one origin"):
        _verify(_fake(_payload(_baseline(), 10, intent_event_id=6)))


def test_conflict_receipt_uses_the_production_shape_without_checked_at() -> None:
    rows = _replace(_baseline(), 10, payload={"status": "CONFLICT", "original_event_id": 6})
    assert _verify(_fake(rows)).events[-1].kind == "RECEIPT"


def test_rejects_matched_receipt_without_a_run() -> None:
    rows = _replace(
        _baseline(),
        10,
        payload={"status": "MATCHED", "original_event_id": 6, "checked_at": _at(9).isoformat()},
    )
    with pytest.raises(ScheduleEventIntegrityError, match="receipt run_id"):
        _verify(_fake(rows))


def test_rejects_events_hidden_by_row_security() -> None:
    connection = _fake(_baseline())
    connection.events_rls = True
    with pytest.raises(ScheduleEventIntegrityError, match="schedule_events.*row security"):
        _verify(connection)


def test_rejects_an_open_batch_with_no_members() -> None:
    with pytest.raises(ScheduleEventIntegrityError, match="empty batch"):
        _verify(_fake(_baseline()[:2]))


def test_rejects_a_batch_for_run_all() -> None:
    definition = _definition().model_copy(update={"catch_up_policy": "RUN_ALL"})
    connection = FakeConnection(
        definitions={"s": (_definition_row(definition),)},
        events={("s", 1): tuple(_baseline()[:4])},
    )
    with pytest.raises(ScheduleEventIntegrityError, match="outside RUN_LATEST"):
        _verify(connection)


@pytest.mark.parametrize("offset", [-86400, 0, 59, 60])
def test_batch_member_must_have_missed_its_normal_window(offset: int) -> None:
    definition = _definition()
    tick = definition.due_at(DAY_2) + timedelta(seconds=offset)
    rows = _payload(
        _payload(_baseline()[:4], 1, tick_at=tick.isoformat()), 2, tick_at=tick.isoformat()
    )
    if offset == definition.on_time_seconds:
        assert _verify(_fake(rows)).events[-1].logical_date == DAY_2
    else:
        with pytest.raises(ScheduleEventIntegrityError, match="normal window"):
            _verify(_fake(rows))


def test_rejects_batching_a_date_already_final() -> None:
    tick, opened, first, second = _baseline()[:4]
    rows = [
        tick,
        _event(
            2,
            _definition(),
            "DISPOSITION",
            day=DAY_2,
            payload={"status": "CLOSED"},
            recorded_at=_at(1),
        ),
        {**opened, "event_id": 3},
        {**first, "event_id": 4, "batch_id": 3},
        {**second, "event_id": 5, "batch_id": 3},
    ]
    with pytest.raises(ScheduleEventIntegrityError, match="already final"):
        _verify(_fake(rows))


@pytest.mark.parametrize("prior_final", [True, False])
def test_run_all_requires_all_earlier_dates_to_be_final(prior_final: bool) -> None:
    definition = _definition().model_copy(update={"catch_up_policy": "RUN_ALL"})
    rows = _claim_rows()[:1]
    if prior_final:
        rows.append(
            _event(
                2,
                definition,
                "DISPOSITION",
                day=DAY_1,
                payload={"status": "CLOSED"},
                recorded_at=_at(1),
            )
        )
    rows.append(
        _event(
            3,
            definition,
            "INTENT",
            day=DAY_2,
            trigger_id="trigger-new",
            payload=_work_payload(definition, DAY_2, trigger_id="trigger-new"),
            recorded_at=_at(2),
        )
    )
    connection = FakeConnection(
        definitions={"s": (_definition_row(definition),)}, events={("s", 1): tuple(rows)}
    )
    if prior_final:
        assert _verify(connection).events[-1].kind == "INTENT"
    else:
        with pytest.raises(ScheduleEventIntegrityError, match="RUN_ALL work precedes"):
            _verify(connection)


@pytest.mark.parametrize("duplicate_id", [True, False])
def test_rejects_duplicate_global_event_or_trigger_identity(duplicate_id: bool) -> None:
    first = _definition()
    second = first.model_copy(update={"schedule_id": "s2"})
    source = _claim_rows()[:2]
    other = [
        {**row, "schedule_id": "s2", "event_id": row["event_id"] + (0 if duplicate_id else 2)}
        for row in source
    ]
    connection = FakeConnection(
        definitions={"s": (_definition_row(first),), "s2": (_definition_row(second),)},
        events={("s", 1): tuple(source), ("s2", 1): tuple(other)},
    )
    with pytest.raises(ScheduleEventIntegrityError, match="duplicated|reuses a trigger identity"):
        _verify(connection)


@pytest.mark.parametrize(
    ("kind", "policy", "normal_deadline", "valid"),
    [
        ("INTENT", "SKIP", True, True),
        ("INTENT", "SKIP", False, False),
        ("INTENT", "RECONCILE", False, False),
        ("INTENT", "RUN_LATEST", True, False),
        ("CLAIM", "SKIP", True, False),
        ("CLAIM", "SKIP", False, True),
    ],
)
def test_work_deadline_is_bound_to_kind_and_frozen_policy(
    kind: str, policy: str, normal_deadline: bool, valid: bool
) -> None:
    definition = _definition().model_copy(update={"catch_up_policy": policy})
    payload = _work_payload(
        definition, DAY_1, trigger_id="trigger-1", run_id="run-1" if kind == "CLAIM" else None
    )
    if normal_deadline:
        payload["admit_before"] = (
            definition.due_at(DAY_1) + timedelta(seconds=definition.on_time_seconds)
        ).isoformat()
    tick_at = definition.due_at(DAY_1)
    rows = [
        _event(
            1, definition, "TICK", payload={"tick_at": tick_at.isoformat()}, recorded_at=tick_at
        ),
        _event(
            2,
            definition,
            kind,
            day=DAY_1,
            trigger_id="trigger-1",
            payload=payload,
            recorded_at=_at(1),
        ),
    ]
    connection = FakeConnection(
        definitions={"s": (_definition_row(definition),)}, events={("s", 1): tuple(rows)}
    )
    if valid:
        assert _verify(connection).events[-1].kind == kind
    else:
        with pytest.raises(ScheduleEventIntegrityError, match="admission deadline"):
            _verify(connection)


@pytest.mark.parametrize(
    ("status", "error"),
    [("EXPIRED", "absence despite"), ("WAITING", "changes a final disposition")],
)
def test_rejects_dispositions_the_scheduler_cannot_append(status: str, error: str) -> None:
    index = 7 if status == "EXPIRED" else 10
    rows = _baseline()[: index - 1]
    rows.append(
        _event(
            index,
            _definition(),
            "DISPOSITION",
            day=DAY_1,
            payload={"status": status, "run_id": "run-1"},
            recorded_at=_at(20),
        )
    )
    with pytest.raises(ScheduleEventIntegrityError, match=error):
        _verify(_fake(rows))


def test_rejects_a_completed_disposition_without_work() -> None:
    rows = _without(_baseline(), 6)
    rows = _payload(rows, 9, reason="NO_ELIGIBLE_PERIOD")

    with pytest.raises(ScheduleEventIntegrityError, match="no earlier work entry"):
        _verify(_fake(rows))


def test_rejects_a_disposition_for_a_different_claim_run() -> None:
    with pytest.raises(ScheduleEventIntegrityError, match="run differs from its claim"):
        _verify(_fake(_payload(_claim_rows(), 3, run_id="run-9")))


def test_rejects_a_claim_carrying_a_batch() -> None:
    with pytest.raises(ScheduleEventIntegrityError, match="unexpected batch identity"):
        _verify(_fake(_replace(_claim_rows(), 2, batch_id=1)))


def test_rejects_a_non_monotonic_tick() -> None:
    definition = _definition()
    rows = _baseline()
    rows.append(
        _event(
            11,
            definition,
            "TICK",
            payload={"tick_at": datetime(2026, 11, 20, 7, 0, tzinfo=UTC).isoformat()},
            recorded_at=_at(20),
        )
    )

    with pytest.raises(ScheduleEventIntegrityError, match="tick moved backwards"):
        _verify(_fake(rows))


def test_rejects_events_without_a_frozen_definition() -> None:
    definition = _definition()
    orphan = _event(
        11,
        definition,
        "TICK",
        payload={"tick_at": _at(20).isoformat()},
        recorded_at=_at(20),
    )
    orphan["version"] = 2
    connection = FakeConnection(
        definitions={"s": (_definition_row(definition),)},
        events={("s", 1): tuple(_baseline()), ("s", 2): (orphan,)},
    )

    with pytest.raises(ScheduleEventIntegrityError, match="no frozen definition"):
        _verify(connection)


def test_rejects_an_inventory_that_misses_stored_events() -> None:
    connection = _fake(_baseline())
    connection.event_count += 1

    with pytest.raises(ScheduleEventIntegrityError, match="does not cover"):
        _verify(connection)
