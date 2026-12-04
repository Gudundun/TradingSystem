"""Pure checks for the bounded Learning input integrity primitive."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import Connection

from trading_system.de.verified_contracts import ExactRef
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    LEARNING_REVISION,
    SCHEDULE_EVENTS_REVISION,
    FrozenScheduleDefinition,
    FrozenScheduleDefinitions,
    LearningInputIntegrity,
    LearningInputIntegrityError,
    ScheduleDefinitionIntegrityError,
    ScheduleEventSequence,
    ScheduleEventSequenceError,
    verify_learning_inputs,
    verify_schedule_definitions,
    verify_schedule_event_sequence,
)
from trading_system.workflow.scheduler import ScheduleDefinition, ScheduleRuleRef
from trading_system.workflow.scheduling.infrastructure import ScheduleStore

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
        revisions: Sequence[str] = (LEARNING_REVISION,),
        table: bool = True,
        rows: Sequence[Mapping[str, Any]] = (),
        on_rows: Callable[[], None] | None = None,
        active: bool = True,
        read_only: bool = True,
        autocommit: bool = False,
        isolation: str = "repeatable read",
        schedule_table: bool = True,
        schedule_identity: Sequence[Mapping[str, Any]] | None = None,
        schedule_sequence: Mapping[str, Any] | None = None,
        max_event_id: int | None = None,
        schedule_definitions_kind: str | None = "r",
        schedule_definitions_rls: bool = False,
        schedule_registration_zoned: bool = True,
        definition_ids: Sequence[str] = (),
        definition_rows: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    ) -> None:
        self.active, self.read_only = active, read_only
        self.dialect = SimpleNamespace(name="postgresql")
        self.connection = SimpleNamespace(driver_connection=SimpleNamespace(autocommit=autocommit))
        self.isolation = isolation
        self.revisions = revisions
        self.table = table
        self.rows = rows
        self.on_rows = on_rows
        self.schedule_table = schedule_table
        self.schedule_identity = (
            (_default_schedule_identity(),) if schedule_identity is None else schedule_identity
        )
        self.schedule_sequence = (
            _default_schedule_sequence() if schedule_sequence is None else dict(schedule_sequence)
        )
        self.max_event_id = max_event_id
        self.schedule_definitions_kind = schedule_definitions_kind
        self.schedule_definitions_rls = schedule_definitions_rls
        self.schedule_registration_zoned = schedule_registration_zoned
        self.definition_ids = tuple(definition_ids)
        self.definition_rows: dict[str, Sequence[Mapping[str, Any]]] = (
            {} if definition_rows is None else dict(definition_rows)
        )
        self.statements: list[str] = []

    def in_transaction(self) -> bool:
        return self.active

    def execute(self, statement: object, params: object = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if "transaction_read_only" in sql:
            return _Result(scalar_value="on" if self.read_only else "off")
        if "transaction_isolation" in sql:
            return _Result(scalar_value=self.isolation)
        if "FROM public.alembic_version" in sql:
            return _Result(scalar_values=self.revisions)
        if "to_regclass('learning.inputs')" in sql:
            return _Result(scalar_value=self.table)
        if "FROM learning.inputs" in sql:
            if self.on_rows is not None:
                self.on_rows()
            ordered = tuple(sorted(self.rows, key=lambda row: str(row["id"])))
            return _Result(rows=ordered)
        if "pg_catalog.pg_class AS c" in sql and "schedule_definitions" in sql:
            return _Result(
                rows=()
                if self.schedule_definitions_kind is None
                else (
                    {
                        "relkind": self.schedule_definitions_kind,
                        "relrowsecurity": self.schedule_definitions_rls,
                    },
                )
            )
        if "a.attname = 'registered_at'" in sql:
            return _Result(scalar_value=self.schedule_registration_zoned)
        if 'SELECT DISTINCT schedule_id COLLATE pg_catalog."C" AS schedule_id' in sql:
            return _Result(scalar_values=tuple(sorted(self.definition_ids)))
        if "FROM workflow.schedule_definitions" in sql:
            assert "WHERE schedule_id=:id" in sql
            assert "ORDER BY first_date, version" in sql
            assert isinstance(params, dict)
            return _Result(rows=self.definition_rows.get(str(params["id"]), ()))
        if "to_regclass('workflow.schedule_events')" in sql:
            return _Result(scalar_value=self.schedule_table)
        if "FROM pg_catalog.pg_attribute a" in sql:
            return _Result(rows=self.schedule_identity)
        if "FROM pg_catalog.pg_sequence AS p" in sql:
            assert "CROSS JOIN workflow.schedule_events_event_id_seq AS s" in sql
            assert (
                "p.seqrelid = 'workflow.schedule_events_event_id_seq'::pg_catalog.regclass" in sql
            )
            return _Result(rows=(self.schedule_sequence,))
        if "max(event_id) FROM workflow.schedule_events" in sql:
            return _Result(scalar_value=self.max_event_id)
        raise AssertionError(f"unexpected SQL: {sql}")

    def scalar(self, statement: object, params: object = None) -> object:
        return self.execute(statement, params).scalar()


def _cas(tmp_path: Path) -> LocalCAS:
    return LocalCAS(tmp_path / "cas")


def _row(cas: LocalCAS, input_id: str, data: bytes) -> dict[str, str]:
    key = cas.put_bytes(data)
    return {
        "id": input_id,
        "content_key": key,
        "content_hash": key.rsplit("/", 1)[-1],
    }


def _verify(connection: FakeConnection, cas: LocalCAS) -> LearningInputIntegrity:
    return verify_learning_inputs(cast(Connection, connection), cas)


def _default_schedule_identity() -> dict[str, Any]:
    return {
        "table_kind": "r",
        "identity_kind": "a",
        "is_bigint": True,
        "sequence_schema": "workflow",
        "sequence_name": "schedule_events_event_id_seq",
        "dependency_type": "i",
    }


def _default_schedule_sequence(*, last_value: int = 1, is_called: bool = False) -> dict[str, Any]:
    return {
        "seqincrement": 1,
        "seqmin": 1,
        "seqmax": BIGINT_MAX,
        "seqstart": 1,
        "seqcache": 1,
        "seqcycle": False,
        "last_value": last_value,
        "is_called": is_called,
    }


def _verify_schedule(connection: FakeConnection) -> ScheduleEventSequence:
    return verify_schedule_event_sequence(cast(Connection, connection))


@pytest.mark.parametrize("revision", [LEARNING_REVISION, "0026_scheduler"])
def test_reads_every_input_in_id_order_and_rebinds_hash(tmp_path: Path, revision: str) -> None:
    cas = _cas(tmp_path)
    connection = FakeConnection(
        revisions=(revision,), rows=[_row(cas, "b", b"second"), _row(cas, "a", b"first")]
    )

    result = _verify(connection, cas)

    assert result.revision == revision
    assert result.verified == ("a", "b")
    assert result.failures == ()
    assert result.complete
    assert "ORDER BY id" in connection.statements[-1]
    assert all(statement.lstrip().startswith("SELECT") for statement in connection.statements)


def test_wrong_key_and_wrong_hash_do_not_verify(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    first = cas.put_bytes(b"first")
    second = cas.put_bytes(b"second")
    rows = [
        {"id": "a", "content_key": first, "content_hash": first.rsplit("/", 1)[-1]},
        {"id": "b", "content_key": second, "content_hash": first.rsplit("/", 1)[-1]},
        {"id": "c", "content_key": first, "content_hash": second.rsplit("/", 1)[-1]},
    ]

    result = _verify(FakeConnection(rows=rows), cas)

    assert result.verified == ("a",)
    assert {failure.input_id: failure.reason for failure in result.failures} == {
        "b": "MALFORMED_KEY",
        "c": "MALFORMED_KEY",
    }
    assert not result.complete


def test_missing_and_damaged_bytes_fail_closed(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    missing_digest = "1" * 64
    missing_key = f"sha256/{missing_digest[:2]}/{missing_digest}"
    damaged_digest = "2" * 64
    damaged_key = f"sha256/{damaged_digest[:2]}/{damaged_digest}"
    damaged_path = cas.root / damaged_key
    damaged_path.parent.mkdir(parents=True)
    damaged_path.write_bytes(b"not the expected bytes")
    rows = [
        {"id": "missing", "content_key": missing_key, "content_hash": missing_digest},
        {"id": "damaged", "content_key": damaged_key, "content_hash": damaged_digest},
    ]

    result = _verify(FakeConnection(rows=rows), cas)

    assert result.verified == ()
    assert {failure.input_id: failure.reason for failure in result.failures} == {
        "damaged": "DAMAGED_BYTES",
        "missing": "MISSING_BYTES",
    }
    assert not result.complete


def test_malformed_key_and_hash_do_not_touch_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cas = _cas(tmp_path)
    reads: list[str] = []

    def fake_read(self: LocalCAS, key: str) -> bytes:
        reads.append(key)
        return b""

    monkeypatch.setattr(LocalCAS, "read", fake_read)
    digest = "a" * 64
    rows = [
        {"id": "key", "content_key": "../sha256/aa/" + digest, "content_hash": digest},
        {"id": "hash", "content_key": f"sha256/aa/{digest}", "content_hash": "XYZ"},
    ]

    result = _verify(FakeConnection(rows=rows), cas)

    assert reads == []
    assert {failure.input_id: failure.reason for failure in result.failures} == {
        "hash": "MALFORMED_HASH",
        "key": "MALFORMED_KEY",
    }
    assert not result.complete


@pytest.mark.parametrize(
    "revisions",
    [
        (),
        ("0024_monitoring_reevaluation",),
        ("0026_unknown",),
        (LEARNING_REVISION, "0026_scheduler"),
    ],
)
def test_unknown_revision_refuses_before_row_or_cas_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revisions: Sequence[str],
) -> None:
    cas = _cas(tmp_path)
    monkeypatch.setattr(LocalCAS, "read", lambda self, key: pytest.fail("CAS read attempted"))

    def rows_attempted() -> None:
        pytest.fail("row enumeration attempted")

    connection = FakeConnection(revisions=revisions, on_rows=rows_attempted)
    with pytest.raises(
        LearningInputIntegrityError, match="requires exactly one supported revision"
    ):
        _verify(connection, cas)
    assert not any("FROM learning.inputs" in statement for statement in connection.statements)


def test_absent_inputs_schema_refuses_before_row_or_cas_io(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cas = _cas(tmp_path)
    monkeypatch.setattr(LocalCAS, "read", lambda self, key: pytest.fail("CAS read attempted"))

    def rows_attempted() -> None:
        pytest.fail("row enumeration attempted")

    connection = FakeConnection(table=False, on_rows=rows_attempted)
    with pytest.raises(LearningInputIntegrityError, match="schema is absent"):
        _verify(connection, cas)
    assert not any("FROM learning.inputs" in statement for statement in connection.statements)


def test_one_bad_row_keeps_aggregate_incomplete(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    missing_digest = "3" * 64
    rows = [
        _row(cas, "a", b"good"),
        {
            "id": "b",
            "content_key": f"sha256/{missing_digest[:2]}/{missing_digest}",
            "content_hash": missing_digest,
        },
    ]

    result = _verify(FakeConnection(rows=rows), cas)

    assert result.verified == ("a",)
    assert [failure.input_id for failure in result.failures] == ["b"]
    assert result.failures[0].reason == "MISSING_BYTES"
    assert not result.complete


def test_non_exact_cas_is_refused_before_database_io() -> None:
    connection = FakeConnection()

    with pytest.raises(TypeError, match="Exact LocalCAS"):
        verify_learning_inputs(cast(Connection, connection), cast(LocalCAS, object()))

    assert connection.statements == []


@pytest.mark.parametrize("active", [True, False])
def test_rejects_an_unqualified_transaction(tmp_path: Path, active: bool) -> None:
    connection = FakeConnection(active=active, read_only=False)
    with pytest.raises(LearningInputIntegrityError, match="transaction is required"):
        _verify(connection, _cas(tmp_path))
    assert not any("alembic_version" in statement for statement in connection.statements)


def test_rejects_dbapi_autocommit_even_with_a_sqlalchemy_transaction(tmp_path: Path) -> None:
    connection = FakeConnection(autocommit=True)
    with pytest.raises(LearningInputIntegrityError, match="non-autocommit"):
        _verify(connection, _cas(tmp_path))
    assert connection.statements == []


def test_rejects_a_snapshot_that_can_change_between_queries(tmp_path: Path) -> None:
    connection = FakeConnection(isolation="read committed")
    with pytest.raises(LearningInputIntegrityError, match="consistent DB snapshot"):
        _verify(connection, _cas(tmp_path))
    assert not any("alembic_version" in statement for statement in connection.statements)


def test_schedule_sequence_is_allocatable_for_an_empty_table() -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        schedule_sequence=_default_schedule_sequence(),
        max_event_id=None,
    )

    result = _verify_schedule(connection)

    assert result == ScheduleEventSequence(
        revision=SCHEDULE_EVENTS_REVISION,
        last_value=1,
        is_called=False,
        max_event_id=None,
        next_event_id=1,
    )
    assert all(statement.lstrip().startswith("SELECT") for statement in connection.statements)
    assert not any(
        token in statement.lower()
        for statement in connection.statements
        for token in ("nextval", "setval")
    )


def test_schedule_sequence_advances_past_used_events() -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        schedule_sequence=_default_schedule_sequence(last_value=7, is_called=True),
        max_event_id=7,
    )

    result = _verify_schedule(connection)

    assert (result.last_value, result.is_called, result.next_event_id) == (7, True, 8)
    assert result.max_event_id == 7


def test_schedule_sequence_respects_an_uncalled_last_value() -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        schedule_sequence=_default_schedule_sequence(last_value=9, is_called=False),
        max_event_id=5,
    )

    result = _verify_schedule(connection)

    assert (result.last_value, result.is_called, result.next_event_id) == (9, False, 9)


@pytest.mark.parametrize("max_event_id", [11, 12])
def test_schedule_sequence_rejects_a_conflicting_next_id(max_event_id: int) -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        schedule_sequence=_default_schedule_sequence(last_value=10, is_called=True),
        max_event_id=max_event_id,
    )

    with pytest.raises(ScheduleEventSequenceError, match="does not exceed"):
        _verify_schedule(connection)


def test_schedule_sequence_rejects_bigint_overflow() -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        schedule_sequence=_default_schedule_sequence(last_value=BIGINT_MAX, is_called=True),
        max_event_id=None,
    )

    with pytest.raises(ScheduleEventSequenceError, match="bigint maximum"):
        _verify_schedule(connection)


def test_schedule_sequence_allows_the_last_uncalled_value() -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        schedule_sequence=_default_schedule_sequence(last_value=BIGINT_MAX, is_called=False),
        max_event_id=None,
    )

    result = _verify_schedule(connection)

    assert result.next_event_id == BIGINT_MAX


@pytest.mark.parametrize(
    "revisions",
    [
        (),
        ("0025_learning_review",),
        ("0026_unknown",),
        (SCHEDULE_EVENTS_REVISION, SCHEDULE_EVENTS_REVISION),
    ],
)
def test_schedule_sequence_requires_the_exact_0026_revision(
    revisions: Sequence[str],
) -> None:
    connection = FakeConnection(revisions=revisions)

    with pytest.raises(ScheduleEventSequenceError, match="exactly one supported revision"):
        _verify_schedule(connection)

    assert not any(
        "to_regclass('workflow.schedule_events')" in statement
        for statement in connection.statements
    )


def test_schedule_sequence_rejects_an_absent_table() -> None:
    connection = FakeConnection(revisions=(SCHEDULE_EVENTS_REVISION,), schedule_table=False)

    with pytest.raises(ScheduleEventSequenceError, match="is absent"):
        _verify_schedule(connection)

    assert not any(
        "FROM pg_catalog.pg_attribute a" in statement for statement in connection.statements
    )


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("table_kind", "v", "ordinary table"),
        ("identity_kind", "d", "GENERATED ALWAYS"),
        ("identity_kind", "", "GENERATED ALWAYS"),
        ("is_bigint", False, "not bigint"),
        ("dependency_type", "a", "does not own"),
        ("sequence_schema", "public", "does not own"),
        ("sequence_name", "other_event_id_seq", "does not own"),
    ],
)
def test_schedule_sequence_rejects_wrong_identity_ownership(
    field: str, value: object, match: str
) -> None:
    identity = _default_schedule_identity()
    identity[field] = value
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,), schedule_identity=(identity,)
    )

    with pytest.raises(ScheduleEventSequenceError, match=match):
        _verify_schedule(connection)


@pytest.mark.parametrize("rows", [(), (_default_schedule_identity(), _default_schedule_identity())])
def test_schedule_sequence_rejects_an_ambiguous_identity(
    rows: Sequence[Mapping[str, Any]],
) -> None:
    connection = FakeConnection(revisions=(SCHEDULE_EVENTS_REVISION,), schedule_identity=rows)

    with pytest.raises(ScheduleEventSequenceError, match="absent or ambiguous"):
        _verify_schedule(connection)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("seqincrement", 2),
        ("seqmin", 0),
        ("seqmax", BIGINT_MAX - 1),
        ("seqstart", 2),
        ("seqcache", 10),
        ("seqcycle", True),
    ],
)
def test_schedule_sequence_rejects_nondefault_parameters(field: str, value: object) -> None:
    sequence = _default_schedule_sequence()
    sequence[field] = value
    connection = FakeConnection(revisions=(SCHEDULE_EVENTS_REVISION,), schedule_sequence=sequence)

    with pytest.raises(ScheduleEventSequenceError, match="0026 defaults"):
        _verify_schedule(connection)


def test_schedule_sequence_rejects_an_out_of_range_last_value() -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        schedule_sequence=_default_schedule_sequence(last_value=0, is_called=False),
        max_event_id=None,
    )

    with pytest.raises(ScheduleEventSequenceError, match="out of range"):
        _verify_schedule(connection)


@pytest.mark.parametrize(
    ("active", "autocommit", "read_only", "isolation", "match"),
    [
        (False, False, True, "repeatable read", "transaction is required"),
        (True, True, True, "repeatable read", "non-autocommit"),
        (True, False, False, "repeatable read", "transaction is required"),
        (True, False, True, "read committed", "consistent DB snapshot"),
    ],
)
def test_schedule_sequence_rejects_an_unqualified_snapshot(
    active: bool,
    autocommit: bool,
    read_only: bool,
    isolation: str,
    match: str,
) -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        active=active,
        autocommit=autocommit,
        read_only=read_only,
        isolation=isolation,
    )

    with pytest.raises(ScheduleEventSequenceError, match=match):
        _verify_schedule(connection)

    assert not any("alembic_version" in statement for statement in connection.statements)


REGISTERED_AT = datetime(2026, 11, 1, 8, tzinfo=UTC)


def _schedule_definition(schedule_id: str, version: int, first_date: date) -> ScheduleDefinition:
    return ScheduleDefinition.model_validate(
        {
            "contract_version": "schedule.definition@1",
            "schedule_id": schedule_id,
            "version": version,
            "environment": "TEST",
            "portfolio_mode": "SHADOW",
            "portfolio_id": "test-portfolio",
            "instrument": "002594.SZ",
            "calendar_ref": ExactRef(object_id="test-calendar", version="1"),
            "rule_ref": ScheduleRuleRef(
                producer="TEST:portfolio-operator", rule_id="r", version="1", content_hash="a" * 64
            ),
            "venue": "TEST",
            "timezone": "Asia/Shanghai",
            "first_date": first_date,
            "last_date": first_date,
            "local_due_time": time(15, 30),
            "on_time_seconds": 60,
            "catch_up_seconds": 3600,
            "catch_up_policy": "RUN_ALL",
        }
    )


def _schedule_row(definition: ScheduleDefinition, **overrides: object) -> dict[str, Any]:
    row: dict[str, Any] = {
        "schedule_id": definition.schedule_id,
        "version": definition.version,
        "first_date": definition.first_date,
        "last_date": definition.last_date,
        "definition": definition.model_dump(mode="json"),
        "content_hash": definition.content_hash(),
        "registered_at": REGISTERED_AT,
    }
    row.update(overrides)
    return row


def _verify_definitions(connection: FakeConnection) -> FrozenScheduleDefinitions:
    return verify_schedule_definitions(cast(Connection, connection))


def test_definition_inventory_reuses_the_owner_read_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _schedule_definition("a", 1, date(2026, 11, 20))
    second_v1 = _schedule_definition("b", 1, date(2026, 11, 20))
    second_v2 = _schedule_definition("b", 2, date(2026, 12, 1))
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        definition_ids=("b", "a"),
        definition_rows={
            "a": (_schedule_row(first),),
            "b": (_schedule_row(second_v1), _schedule_row(second_v2)),
        },
    )
    calls: list[str] = []
    original = ScheduleStore.definitions

    def spy(c: Connection, schedule_id: str) -> list[tuple[ScheduleDefinition, datetime]]:
        calls.append(schedule_id)
        return original(c, schedule_id)

    monkeypatch.setattr(ScheduleStore, "definitions", staticmethod(spy))

    result = _verify_definitions(connection)

    assert result == FrozenScheduleDefinitions(
        revision=SCHEDULE_EVENTS_REVISION,
        records=(
            FrozenScheduleDefinition("a", 1, first.content_hash(), REGISTERED_AT),
            FrozenScheduleDefinition("b", 1, second_v1.content_hash(), REGISTERED_AT),
            FrozenScheduleDefinition("b", 2, second_v2.content_hash(), REGISTERED_AT),
        ),
    )
    assert result.schedule_ids == ("a", "b")
    assert calls == ["a", "b"]
    assert all(statement.lstrip().startswith("SELECT") for statement in connection.statements)


def test_empty_definition_inventory_is_explicit() -> None:
    connection = FakeConnection(revisions=(SCHEDULE_EVENTS_REVISION,))

    result = _verify_definitions(connection)

    assert result == FrozenScheduleDefinitions(SCHEDULE_EVENTS_REVISION, ())
    assert result.empty
    assert result.schedule_ids == ()
    assert not any(
        "SELECT * FROM workflow.schedule_definitions" in statement
        for statement in connection.statements
    )


def test_definition_inventory_rejects_a_different_returned_schedule() -> None:
    other = _schedule_definition("b", 1, date(2026, 11, 20))
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        definition_ids=("a",),
        definition_rows={"a": (_schedule_row(other),)},
    )

    with pytest.raises(ScheduleDefinitionIntegrityError, match="different schedule ID"):
        _verify_definitions(connection)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("content_hash", "0" * 64),
        ("version", 2),
        ("first_date", date(2026, 11, 21)),
        ("schedule_id", "other"),
    ],
)
def test_definition_inventory_rejects_tampered_rows(field: str, value: object) -> None:
    definition = _schedule_definition("a", 1, date(2026, 11, 20))
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        definition_ids=("a",),
        definition_rows={"a": (_schedule_row(definition, **{field: value}),)},
    )

    with pytest.raises(ScheduleDefinitionIntegrityError, match="Owner integrity read"):
        _verify_definitions(connection)


def test_definition_inventory_rejects_duplicate_versions() -> None:
    first = _schedule_definition("a", 1, date(2026, 11, 20))
    second = _schedule_definition("a", 1, date(2026, 11, 21))
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        definition_ids=("a",),
        definition_rows={"a": (_schedule_row(first), _schedule_row(second))},
    )

    with pytest.raises(ScheduleDefinitionIntegrityError, match="duplicated"):
        _verify_definitions(connection)


def test_definition_inventory_rejects_an_enumerated_id_without_rows() -> None:
    definition = _schedule_definition("a", 1, date(2026, 11, 20))
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,),
        definition_ids=("a", "b"),
        definition_rows={"a": (_schedule_row(definition),)},
    )

    with pytest.raises(ScheduleDefinitionIntegrityError, match="has no definition"):
        _verify_definitions(connection)


@pytest.mark.parametrize(
    "revisions",
    [
        (),
        ("0025_learning_review",),
        ("0026_unknown",),
        (SCHEDULE_EVENTS_REVISION, SCHEDULE_EVENTS_REVISION),
    ],
)
def test_definition_inventory_requires_the_exact_0026_revision(
    revisions: Sequence[str],
) -> None:
    connection = FakeConnection(revisions=revisions)

    with pytest.raises(ScheduleDefinitionIntegrityError, match="exactly one supported revision"):
        _verify_definitions(connection)

    assert not any("schedule_definitions" in statement for statement in connection.statements)


@pytest.mark.parametrize(
    ("kind", "match"),
    [(None, "is absent"), ("v", "not an ordinary table")],
)
def test_definition_inventory_rejects_a_wrong_definition_relation(
    kind: str | None, match: str
) -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,), schedule_definitions_kind=kind
    )

    with pytest.raises(ScheduleDefinitionIntegrityError, match=match):
        _verify_definitions(connection)

    assert not any(
        "SELECT DISTINCT schedule_id" in statement for statement in connection.statements
    )


def test_definition_inventory_rejects_an_unqualified_snapshot() -> None:
    connection = FakeConnection(revisions=(SCHEDULE_EVENTS_REVISION,), read_only=False)

    with pytest.raises(ScheduleDefinitionIntegrityError, match="read-only"):
        _verify_definitions(connection)

    assert not any("alembic_version" in statement for statement in connection.statements)


def test_definition_inventory_rejects_row_security_before_enumeration() -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,), schedule_definitions_rls=True
    )

    with pytest.raises(ScheduleDefinitionIntegrityError, match="row security"):
        _verify_definitions(connection)

    assert all("SELECT DISTINCT schedule_id" not in sql for sql in connection.statements)


def test_definition_inventory_rejects_an_unzoned_registration_column() -> None:
    connection = FakeConnection(
        revisions=(SCHEDULE_EVENTS_REVISION,), schedule_registration_zoned=False
    )

    with pytest.raises(ScheduleDefinitionIntegrityError, match="not timestamptz"):
        _verify_definitions(connection)

    assert not any(
        "SELECT DISTINCT schedule_id" in statement for statement in connection.statements
    )
