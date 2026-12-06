"""Pure checks for the bounded Learning input integrity primitive."""

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg.pq import TransactionStatus
from sqlalchemy import Connection
from sqlalchemy.exc import NoResultFound

from trading_system.de.verified_contracts import ExactRef
from trading_system.learning.contracts import EvaluationHorizon
from trading_system.learning.infrastructure import encoded
from trading_system.pcr.infrastructure import PlanHistoryReader
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    LEARNING_REVISION,
    SCHEDULE_EVENTS_REVISION,
    FrozenLearningHorizon,
    FrozenScheduleDefinition,
    FrozenScheduleDefinitions,
    LearningHorizonIntegrity,
    LearningHorizonIntegrityError,
    LearningInputIntegrity,
    LearningInputIntegrityError,
    LearningOriginReaders,
    LearningOwnerOriginIntegrity,
    LearningOwnerOriginIntegrityError,
    LearningOwnerTransactionIdentity,
    ScheduleDefinitionIntegrityError,
    ScheduleEventSequence,
    ScheduleEventSequenceError,
    learning_owner_transaction_identity,
    verify_learning_horizons,
    verify_learning_inputs,
    verify_learning_owner_origins,
    verify_schedule_definitions,
    verify_schedule_event_sequence,
)
from trading_system.platform.secrets import SecretRedactor
from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.thesis.contracts import AssessmentRef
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
        learning_relations: Mapping[str, tuple[str, bool, bool]] | None = None,
        horizons: Sequence[Mapping[str, Any]] = (),
        results: Mapping[str, Mapping[str, Any]] | None = None,
        dialect_driver: str = "psycopg",
        current_user: str = "t18p_reader",
        session_user: str = "t18p_reader",
    ) -> None:
        self.active, self.read_only = active, read_only
        self.closed = False
        self.invalidated = False
        self.virtual_transaction = "43:3/27"
        self.dialect = SimpleNamespace(name="postgresql", driver=dialect_driver)
        self.connection = SimpleNamespace(
            driver_connection=SimpleNamespace(
                autocommit=autocommit,
                info=SimpleNamespace(transaction_status=TransactionStatus.INTRANS),
            )
        )
        self.current_user = current_user
        self.session_user = session_user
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
        self.learning_relations = (
            {
                "horizons": ("r", False, False),
                "results": ("r", False, False),
            }
            if learning_relations is None
            else dict(learning_relations)
        )
        self.horizons = tuple(horizons)
        self.results: dict[str, Mapping[str, Any]] = {} if results is None else dict(results)
        self.learning_children: frozenset[str] = frozenset()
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
        if "c.relname IN ('horizons','results')" in sql:
            assert "n.nspname = 'learning'" in sql
            return _Result(
                rows=tuple(
                    {
                        "relation": name,
                        "relkind": kind,
                        "relrowsecurity": rls,
                        "relforcerowsecurity": forced,
                        "has_children": name in self.learning_children,
                    }
                    for name, (kind, rls, forced) in sorted(self.learning_relations.items())
                )
            )
        if "FROM ONLY learning.results AS result" in sql:
            registered = {row["declaration_id"] for row in self.horizons}
            return _Result(
                scalar_value=any(
                    value["content"].get("kind") == "DECLARE" and key not in registered
                    for key, value in self.results.items()
                )
            )
        if "FROM ONLY learning.horizons" in sql:
            assert "ORDER BY horizon_id, version" in sql
            return _Result(
                rows=tuple(
                    sorted(
                        self.horizons,
                        key=lambda row: (str(row["horizon_id"]), int(row["version"])),
                    )
                )
            )
        if "FROM ONLY learning.results WHERE id=:id" in sql:
            assert isinstance(params, dict)
            found = self.results.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "FROM pcr.plans WHERE id=:id AND version=:v" in sql:
            return _Result(rows=())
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
        if "virtualtransaction" in sql and "pg_catalog.pg_locks" in sql:
            return _Result(scalar_value=self.virtual_transaction)
        if sql.strip() == "SELECT current_user":
            return _Result(scalar_value=self.current_user)
        if sql.strip() == "SELECT session_user":
            return _Result(scalar_value=self.session_user)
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


DECLARED_AT = datetime(2026, 11, 1, 8, tzinfo=UTC)


def _horizon(
    *,
    horizon_id: str = "case-1",
    version: int = 1,
    supersedes_key: str | None = None,
    start_at: datetime | None = None,
    plan_ref: AssessmentRef | None = None,
    state_ref: PortfolioStateRef | None = None,
) -> EvaluationHorizon:
    start = start_at or datetime(2026, 11, 2, 8, tzinfo=UTC)
    return EvaluationHorizon.model_validate(
        {
            "contract_version": "learning.horizon@1",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "protocol_version": "learning.single-buy-mark-to-market@1",
            "horizon_id": horizon_id,
            "version": version,
            "supersedes_key": supersedes_key,
            "original_plan_ref": plan_ref or AssessmentRef(object_id="test-plan", version="1"),
            "initial_state_ref": state_ref or PortfolioStateRef(object_id="test-state", version=0),
            "baseline_at": datetime(2026, 11, 1, 6, tzinfo=UTC),
            "start_at": start,
            "end_at": start + timedelta(days=1),
            "benchmark": "BYD_UNADJUSTED_BUY_HOLD_GROSS@1",
            "baseline_kinds": ("NO_ACTION_HOLD", "ORIGINAL_PLAN", "SIMPLE_MARKET"),
            "dataset_role": "SHADOW",
            "dataset_ref": AssessmentRef(object_id="test-dataset", version="1"),
            "experiment_ref": AssessmentRef(object_id="test-experiment", version="1"),
        }
    )


def _horizon_receipt(
    horizon: EvaluationHorizon,
    declared_at: datetime,
    origin: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    volumes = origin or {}
    return {
        "kind": "T22_HORIZON_ARTIFACT",
        "declared_at": declared_at.isoformat(),
        "horizon": horizon.model_dump(mode="json"),
        "original_plan": volumes.get(
            "original_plan",
            {"plan_ref": horizon.original_plan_ref.model_dump(mode="json")},
        ),
        "initial_state": volumes.get(
            "initial_state",
            {"state_ref": horizon.initial_state_ref.model_dump(mode="json")},
        ),
        "baseline_market": volumes.get(
            "baseline_market",
            {"published_at": declared_at.isoformat()},
        ),
        "timestamp_assurance": "LOCAL_TEST_CLOCK_ONLY",
    }


def _horizon_result(
    declaration_id: str,
    receipt: dict[str, Any],
    key: str,
    declared_at: datetime,
    generated_at: datetime,
) -> dict[str, Any]:
    return {
        "owner": "learning",
        "contract_version": "learning.result@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "kind": "DECLARE",
        "result_ref": {"object_id": declaration_id, "version": "1"},
        "input_snapshot_ref": {"object_id": declaration_id, "version": "1"},
        "body": {
            "declaration": receipt,
            "horizon_key": key,
            "production_activation": False,
            "execution_authority": False,
        },
        "frozen_at": declared_at.isoformat(),
        "workflow_run_id": "test-run",
        "request_id": "test-request",
        "attempt_id": "test-attempt",
        "generated_at": generated_at.isoformat(),
        "production_activation": False,
        "execution_authority": False,
    }


def _register_horizon(
    cas: LocalCAS,
    horizon: EvaluationHorizon,
    *,
    declared_at: datetime,
    generated_at: datetime,
    store_bytes: bool = True,
    origin: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], FrozenLearningHorizon]:
    receipt = _horizon_receipt(horizon, declared_at, origin)
    raw = encoded(receipt)
    if store_bytes:
        key = cas.put_bytes(raw)
    else:
        digest = hashlib.sha256(raw).hexdigest()
        key = f"sha256/{digest[:2]}/{digest}"
    declaration_id = f"{horizon.horizon_id}@v{horizon.version}"
    content = _horizon_result(declaration_id, receipt, key, declared_at, generated_at)
    row = {
        "horizon_id": horizon.horizon_id,
        "version": horizon.version,
        "declaration_id": declaration_id,
        "horizon_key": key,
    }
    result = {
        "content": content,
        "content_hash": hashlib.sha256(encoded(content)).hexdigest(),
        "generated_at": generated_at,
    }
    record = FrozenLearningHorizon(
        horizon=horizon,
        horizon_key=key,
        declaration_id=declaration_id,
        declared_at=declared_at,
        generated_at=generated_at,
    )
    return row, result, record


def _verify_horizons(connection: FakeConnection, cas: LocalCAS) -> LearningHorizonIntegrity:
    return verify_learning_horizons(cast(Connection, connection), cas)


def test_horizon_registry_rebinds_frozen_bytes_and_successor_lineage(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    first = _horizon()
    row1, result1, record1 = _register_horizon(
        cas, first, declared_at=DECLARED_AT, generated_at=DECLARED_AT
    )
    declared2 = DECLARED_AT + timedelta(hours=1)
    second = _horizon(
        version=2,
        supersedes_key=record1.horizon_key,
        start_at=datetime(2026, 11, 3, 8, tzinfo=UTC),
    )
    row2, result2, record2 = _register_horizon(
        cas, second, declared_at=declared2, generated_at=declared2
    )
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,),
        horizons=[row2, row1],
        results={row1["declaration_id"]: result1, row2["declaration_id"]: result2},
    )

    result = _verify_horizons(connection, cas)

    assert result == LearningHorizonIntegrity(LEARNING_REVISION, (record1, record2))
    assert all(statement.lstrip().startswith("SELECT") for statement in connection.statements)


def test_horizon_registry_rejects_missing_artifact_bytes(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    row, result, _ = _register_horizon(
        cas, _horizon(), declared_at=DECLARED_AT, generated_at=DECLARED_AT, store_bytes=False
    )
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,), horizons=[row], results={row["declaration_id"]: result}
    )

    with pytest.raises(LearningHorizonIntegrityError, match="artifact bytes are absent"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_publication_generated_after_observation_start(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    horizon = _horizon()
    row, result, _ = _register_horizon(
        cas,
        horizon,
        declared_at=DECLARED_AT,
        generated_at=horizon.start_at + timedelta(seconds=1),
    )
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,), horizons=[row], results={row["declaration_id"]: result}
    )

    with pytest.raises(LearningHorizonIntegrityError, match="generation time is inconsistent"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_noncanonical_original_bytes(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    horizon = _horizon()
    receipt = _horizon_receipt(horizon, DECLARED_AT)
    raw = json.dumps(receipt, indent=2).encode()
    key = cas.put_bytes(raw)
    declaration_id = "case-1@v1"
    content = _horizon_result(declaration_id, receipt, key, DECLARED_AT, DECLARED_AT)
    row = {
        "horizon_id": horizon.horizon_id,
        "version": horizon.version,
        "declaration_id": declaration_id,
        "horizon_key": key,
    }
    result = {
        "content": content,
        "content_hash": hashlib.sha256(encoded(content)).hexdigest(),
        "generated_at": DECLARED_AT,
    }
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,), horizons=[row], results={declaration_id: result}
    )

    with pytest.raises(LearningHorizonIntegrityError, match="canonical artifact"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_a_missing_declaration_result(tmp_path: Path) -> None:
    digest = "a" * 64
    row = {
        "horizon_id": "case-1",
        "version": 1,
        "declaration_id": "absent",
        "horizon_key": f"sha256/{digest[:2]}/{digest}",
    }
    connection = FakeConnection(revisions=(LEARNING_REVISION,), horizons=[row])

    with pytest.raises(LearningHorizonIntegrityError, match="no exact declaration result"):
        _verify_horizons(connection, _cas(tmp_path))


def test_horizon_registry_rejects_a_declaration_missing_its_registration(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    row, stored, _ = _register_horizon(
        cas, _horizon(), declared_at=DECLARED_AT, generated_at=DECLARED_AT
    )
    connection = FakeConnection(results={row["declaration_id"]: stored})

    with pytest.raises(LearningHorizonIntegrityError, match="lacks its horizon registration"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_inherited_rows(tmp_path: Path) -> None:
    connection = FakeConnection()
    connection.learning_children = frozenset({"horizons"})

    with pytest.raises(LearningHorizonIntegrityError, match="has inheritance children"):
        _verify_horizons(connection, _cas(tmp_path))

    assert not any("FROM ONLY learning.horizons" in sql for sql in connection.statements)


@pytest.mark.parametrize("field", ["original_plan", "initial_state", "timestamp_assurance"])
def test_horizon_registry_rejects_incomplete_owner_artifact(tmp_path: Path, field: str) -> None:
    cas = _cas(tmp_path)
    horizon = _horizon()
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT
    )
    content = result["content"]
    artifact = content["body"]["declaration"]
    artifact.pop(field)
    key = cas.put_bytes(encoded(artifact))
    row["horizon_key"] = key
    content["body"]["horizon_key"] = key
    result["content_hash"] = hashlib.sha256(encoded(content)).hexdigest()
    connection = FakeConnection(horizons=[row], results={row["declaration_id"]: result})

    with pytest.raises(LearningHorizonIntegrityError, match="artifact envelope"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_a_different_registered_prior(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    row1, result1, _ = _register_horizon(
        cas, _horizon(), declared_at=DECLARED_AT, generated_at=DECLARED_AT
    )
    other_key = cas.put_bytes(b"another artifact")
    declared2 = DECLARED_AT + timedelta(hours=1)
    second = _horizon(
        version=2,
        supersedes_key=other_key,
        start_at=datetime(2026, 11, 3, 8, tzinfo=UTC),
    )
    row2, result2, _ = _register_horizon(cas, second, declared_at=declared2, generated_at=declared2)
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,),
        horizons=[row1, row2],
        results={row1["declaration_id"]: result1, row2["declaration_id"]: result2},
    )

    with pytest.raises(LearningHorizonIntegrityError, match="registered prior bytes"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_a_revision_without_a_registered_prior(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    declared2 = DECLARED_AT + timedelta(hours=1)
    second = _horizon(
        version=2,
        supersedes_key="sha256/aa/" + "b" * 64,
        start_at=datetime(2026, 11, 3, 8, tzinfo=UTC),
    )
    row2, result2, _ = _register_horizon(cas, second, declared_at=declared2, generated_at=declared2)
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,),
        horizons=[row2],
        results={row2["declaration_id"]: result2},
    )

    with pytest.raises(LearningHorizonIntegrityError, match="no registered prior"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_a_changed_state_or_plan_identity(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    row1, result1, record1 = _register_horizon(
        cas, _horizon(), declared_at=DECLARED_AT, generated_at=DECLARED_AT
    )
    declared2 = DECLARED_AT + timedelta(hours=1)
    second = _horizon(
        version=2,
        supersedes_key=record1.horizon_key,
        start_at=datetime(2026, 11, 3, 8, tzinfo=UTC),
        plan_ref=AssessmentRef(object_id="other-plan", version="1"),
    )
    row2, result2, _ = _register_horizon(cas, second, declared_at=declared2, generated_at=declared2)
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,),
        horizons=[row1, row2],
        results={row1["declaration_id"]: result1, row2["declaration_id"]: result2},
    )

    with pytest.raises(LearningHorizonIntegrityError, match="preserved state/plan identity"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_a_successor_declared_after_the_prior_start(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    row1, result1, record1 = _register_horizon(
        cas, _horizon(), declared_at=DECLARED_AT, generated_at=DECLARED_AT
    )
    declared2 = datetime(2026, 11, 2, 9, tzinfo=UTC)
    second = _horizon(
        version=2,
        supersedes_key=record1.horizon_key,
        start_at=datetime(2026, 11, 3, 8, tzinfo=UTC),
    )
    row2, result2, _ = _register_horizon(cas, second, declared_at=declared2, generated_at=declared2)
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,),
        horizons=[row1, row2],
        results={row1["declaration_id"]: result1, row2["declaration_id"]: result2},
    )

    with pytest.raises(LearningHorizonIntegrityError, match="predecessor started"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_a_successor_before_the_prior_publication(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    row1, result1, record1 = _register_horizon(
        cas,
        _horizon(),
        declared_at=DECLARED_AT,
        generated_at=DECLARED_AT + timedelta(hours=5),
    )
    declared2 = DECLARED_AT + timedelta(hours=1)
    second = _horizon(
        version=2,
        supersedes_key=record1.horizon_key,
        start_at=datetime(2026, 11, 3, 8, tzinfo=UTC),
    )
    row2, result2, _ = _register_horizon(cas, second, declared_at=declared2, generated_at=declared2)
    connection = FakeConnection(
        revisions=(LEARNING_REVISION,),
        horizons=[row1, row2],
        results={row1["declaration_id"]: result1, row2["declaration_id"]: result2},
    )

    with pytest.raises(LearningHorizonIntegrityError, match="predecessor generation"):
        _verify_horizons(connection, cas)


def test_horizon_registry_rejects_row_security_before_enumeration(tmp_path: Path) -> None:
    connection = FakeConnection(
        learning_relations={
            "horizons": ("r", True, False),
            "results": ("r", False, False),
        }
    )

    with pytest.raises(LearningHorizonIntegrityError, match="row security"):
        _verify_horizons(connection, _cas(tmp_path))

    assert not any("FROM learning.horizons" in statement for statement in connection.statements)


@pytest.mark.parametrize(
    "revisions",
    [
        (),
        ("0024_monitoring_reevaluation",),
        ("0026_unknown",),
        (LEARNING_REVISION, SCHEDULE_EVENTS_REVISION),
    ],
)
def test_horizon_registry_requires_one_admitted_revision(
    tmp_path: Path, revisions: Sequence[str]
) -> None:
    connection = FakeConnection(revisions=revisions)

    with pytest.raises(LearningHorizonIntegrityError, match="exactly one supported revision"):
        _verify_horizons(connection, _cas(tmp_path))

    assert not any("FROM learning.horizons" in statement for statement in connection.statements)


def test_horizon_registry_rejects_a_non_exact_cas_before_database_io() -> None:
    connection = FakeConnection()

    with pytest.raises(TypeError, match="Exact LocalCAS"):
        verify_learning_horizons(cast(Connection, connection), cast(LocalCAS, object()))

    assert connection.statements == []


PLAN_ID = "plan-1"
STATE_ID = "run-1"
MARKET_ID = "market-snapshot:" + "a" * 64
PLAN_REF: dict[str, Any] = {"object_id": PLAN_ID, "version": "1"}
STATE_REF: dict[str, Any] = {"object_id": STATE_ID, "version": 0}
MARKET_REF: dict[str, Any] = {"object_id": MARKET_ID, "version": "1"}


def _origin_volumes() -> dict[str, dict[str, Any]]:
    return {
        "original_plan": {
            "owner": "pcr",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "plan_ref": dict(PLAN_REF),
            "state_ref": dict(STATE_REF),
            "market_ref": dict(MARKET_REF),
            "actions": [{"owner": "pcr", "plan_ref": dict(PLAN_REF)}],
        },
        "initial_state": {
            "owner": "PORTFOLIO",
            "environment": "TEST",
            "portfolio_mode": "SHADOW",
            "portfolio_run_id": STATE_REF["object_id"],
            "state_ref": dict(STATE_REF),
        },
        "baseline_market": {
            "snapshot_ref": dict(MARKET_REF),
            "snapshot": {"owner": "de", "contract_version": "de.market-snapshot@1"},
            "published_at": "2026-11-01T00:00:00+00:00",
        },
    }


# Stand-ins for PlanStore.read, PortfolioStore.read and
# MarketCapability.read_snapshot.  Those production ports enforce the exact
# row layer, version and publication receipt; these fakes only exercise the
# segment's ref binding and role checks.
class _FakeExactReader:
    def __init__(self, records: Mapping[tuple[str, str], dict[str, Any]]) -> None:
        self.records = dict(records)

    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        key = (str(ref["object_id"]), str(ref["version"]))
        if key not in self.records:
            raise ValueError("exact Owner record is absent")
        return cast(dict[str, Any], self.records[key])


class _FakeMarketReader:
    def __init__(self, records: Mapping[tuple[str, str], dict[str, Any]]) -> None:
        self.records = dict(records)

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        if ref.get("version") != "1":
            raise ValueError("exact MarketSnapshot version 1 required")
        key = (str(ref["object_id"]), str(ref["version"]))
        if key not in self.records:
            raise ValueError("exact Owner record is absent")
        return cast(dict[str, Any], self.records[key])


def _origin_readers(
    volumes: Mapping[str, Mapping[str, Any]],
    *,
    plan: Mapping[str, Any] | None = None,
    state: Mapping[str, Any] | None = None,
    market: Mapping[str, Any] | None = None,
) -> LearningOriginReaders:
    return LearningOriginReaders(
        plans=_FakeExactReader(
            {(PLAN_ID, "1"): dict(volumes["original_plan"] if plan is None else plan)}
        ),
        states=_FakeExactReader(
            {(STATE_ID, "0"): dict(volumes["initial_state"] if state is None else state)}
        ),
        markets=_FakeMarketReader(
            {(MARKET_ID, "1"): dict(volumes["baseline_market"] if market is None else market)}
        ),
    )


def _origin_connection(row: Mapping[str, Any], result: Mapping[str, Any]) -> FakeConnection:
    return FakeConnection(
        revisions=(LEARNING_REVISION,),
        horizons=[row],
        results={row["declaration_id"]: result},
    )


def _verify_origins(
    connection: FakeConnection, cas: LocalCAS, readers: LearningOriginReaders
) -> LearningOwnerOriginIntegrity:
    return verify_learning_owner_origins(cast(Connection, connection), cas, readers)


def test_owner_transaction_identity_binds_exact_psycopg_driver_and_roles() -> None:
    connection = FakeConnection()

    identity = learning_owner_transaction_identity(
        cast(Connection, connection),
        expected_driver=connection.connection.driver_connection,
    )

    assert identity == LearningOwnerTransactionIdentity(
        backend_pid=43,
        virtual_transaction="3/27",
        current_role="t18p_reader",
        session_role="t18p_reader",
    )
    assert identity.key == "43:3/27"
    assert all(statement.lstrip().startswith("SELECT") for statement in connection.statements)


def test_owner_transaction_identity_rejects_a_non_psycopg_sqlalchemy_driver() -> None:
    connection = FakeConnection(dialect_driver="psycopg2")

    with pytest.raises(LearningOwnerOriginIntegrityError, match="psycopg SQLAlchemy driver"):
        learning_owner_transaction_identity(cast(Connection, connection))


@pytest.mark.parametrize(
    "status", [TransactionStatus.IDLE, TransactionStatus.INERROR, TransactionStatus.UNKNOWN]
)
def test_owner_transaction_identity_rejects_raw_transaction_state_before_sql(
    status: TransactionStatus,
) -> None:
    connection = FakeConnection()
    driver = connection.connection.driver_connection
    driver.info.transaction_status = status

    assert connection.in_transaction()
    with pytest.raises(LearningOwnerOriginIntegrityError, match="active psycopg transaction"):
        learning_owner_transaction_identity(cast(Connection, connection), expected_driver=driver)

    assert connection.statements == []


def test_owner_transaction_identity_rejects_a_replaced_raw_driver() -> None:
    connection = FakeConnection()

    with pytest.raises(LearningOwnerOriginIntegrityError, match="capture driver"):
        learning_owner_transaction_identity(
            cast(Connection, connection),
            expected_driver=object(),
        )


def test_owner_origin_rejects_a_captured_transaction_from_another_reader(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(plan_ref=AssessmentRef(**PLAN_REF), state_ref=PortfolioStateRef(**STATE_REF))
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(LearningOwnerOriginIntegrityError, match="capture transaction"):
        verify_learning_owner_origins(
            cast(Connection, _origin_connection(row, result)),
            cas,
            _origin_readers(volumes),
            expected_transaction=LearningOwnerTransactionIdentity(
                backend_pid=44,
                virtual_transaction="3/27",
                current_role="t18p_reader",
                session_role="t18p_reader",
            ),
        )


def test_owner_origin_rebinds_exact_plan_state_market_refs(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, record = _register_horizon(
        cas,
        horizon,
        declared_at=DECLARED_AT,
        generated_at=DECLARED_AT,
        origin=volumes,
    )
    connection = _origin_connection(row, result)

    integrity = _verify_origins(connection, cas, _origin_readers(volumes))

    assert integrity.revision == LEARNING_REVISION
    assert integrity.origins[0].horizon_key == record.horizon_key
    assert integrity.origins[0].plan_ref == "plan-1@1"
    assert integrity.origins[0].state_ref == "run-1@0"
    assert integrity.origins[0].market_ref == f"{MARKET_REF['object_id']}@1"
    assert integrity.coverage == {
        "scope": "REGISTERED_LEARNING_HORIZON_OWNER_ORIGINS",
        "declaration_bytes_and_lineage": "REUSED_HORIZON_CHECK",
        "plan_state_market": "EXACT_OWNER_READ",
        "complete_recovery_set": False,
        "runtime_activation": False,
    }
    assert integrity.sha256 == _verify_origins(connection, cas, _origin_readers(volumes)).sha256
    assert all(statement.lstrip().startswith("SELECT") for statement in connection.statements)


def test_owner_origin_is_empty_only_for_an_empty_horizon_registry(tmp_path: Path) -> None:
    integrity = _verify_origins(
        FakeConnection(revisions=(LEARNING_REVISION,)),
        _cas(tmp_path),
        _origin_readers(_origin_volumes()),
    )

    assert integrity.empty
    assert integrity.origins == ()
    assert integrity.coverage["complete_recovery_set"] is False


@pytest.mark.parametrize(
    ("kind", "member", "changed"),
    [
        ("plan", "original_plan", {"target": {"quantity": "100"}}),
        ("state", "initial_state", {"holdings": [{"quantity": "200"}]}),
        ("market", "baseline_market", {"published_at": "2026-11-02T00:00:00+00:00"}),
    ],
)
def test_owner_origin_rejects_changed_payload_under_the_same_ref(
    tmp_path: Path, kind: str, member: str, changed: dict[str, Any]
) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(plan_ref=AssessmentRef(**PLAN_REF), state_ref=PortfolioStateRef(**STATE_REF))
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )
    replay = _origin_readers(volumes, **{kind: {**volumes[member], **changed}})

    with pytest.raises(LearningOwnerOriginIntegrityError, match=f"Owner {kind.title()} content"):
        _verify_origins(_origin_connection(row, result), cas, replay)


def test_owner_origin_rejects_a_different_still_active_postgresql_transaction(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(plan_ref=AssessmentRef(**PLAN_REF), state_ref=PortfolioStateRef(**STATE_REF))
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )
    connection = _origin_connection(row, result)
    readers = _origin_readers(volumes)

    class RotatingPlanReader:
        def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
            assert transaction is connection
            connection.virtual_transaction = "43:3/28"
            return readers.plans.read(transaction, ref)

    with pytest.raises(LearningOwnerOriginIntegrityError, match="transaction changed"):
        _verify_origins(
            connection,
            cas,
            LearningOriginReaders(RotatingPlanReader(), readers.states, readers.markets),
        )
    assert connection.active


def test_owner_origin_rejects_a_plan_reference_that_differs_from_the_horizon(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(
        plan_ref=AssessmentRef(object_id="other-plan", version="1"),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(LearningOwnerOriginIntegrityError, match="original Plan reference differs"):
        _verify_origins(_origin_connection(row, result), cas, _origin_readers(volumes))


def test_owner_origin_rejects_a_state_reference_that_differs_from_the_horizon(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(object_id="other-run", version=0),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(LearningOwnerOriginIntegrityError, match="initial State reference differs"):
        _verify_origins(_origin_connection(row, result), cas, _origin_readers(volumes))


def test_owner_origin_rejects_a_baseline_market_that_differs_from_the_plan(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    volumes["baseline_market"]["snapshot_ref"] = {**MARKET_REF, "object_id": "other-market"}
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(LearningOwnerOriginIntegrityError, match="baseline Market does not bind"):
        _verify_origins(_origin_connection(row, result), cas, _origin_readers(volumes))


def test_owner_origin_rejects_a_missing_owner_record(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )
    readers = LearningOriginReaders(
        plans=_FakeExactReader({}),
        states=_FakeExactReader({}),
        markets=_FakeMarketReader({}),
    )

    with pytest.raises(LearningOwnerOriginIntegrityError, match="no exact Owner Plan origin"):
        _verify_origins(_origin_connection(row, result), cas, readers)


def test_owner_origin_rejects_a_missing_plan_through_the_real_pcr_history_reader(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )
    absent = cast(Any, None)
    plans = PlanHistoryReader(
        cas,
        "TEST",
        absent,
        absent,
        absent,
        absent,
        SecretRedactor(),
    )
    readers = _origin_readers(volumes)
    connection = _origin_connection(row, result)

    with pytest.raises(LearningOwnerOriginIntegrityError, match="no exact Owner Plan origin"):
        _verify_origins(
            connection,
            cas,
            LearningOriginReaders(plans=plans, states=readers.states, markets=readers.markets),
        )

    assert "SELECT * FROM pcr.plans WHERE id=:id AND version=:v" in connection.statements


def test_owner_origin_rejects_a_wrong_layer_plan_volume(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(LearningOwnerOriginIntegrityError, match="not a synthetic PC&R record"):
        _verify_origins(
            _origin_connection(row, result),
            cas,
            _origin_readers(volumes, plan=volumes["initial_state"]),
        )


def test_owner_origin_rejects_a_wrong_layer_state_volume(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(
        LearningOwnerOriginIntegrityError,
        match="not the exact SHADOW TEST accounting state",
    ):
        _verify_origins(
            _origin_connection(row, result),
            cas,
            _origin_readers(volumes, state=volumes["original_plan"]),
        )


def test_owner_origin_rejects_a_market_that_is_not_a_de_snapshot(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    volumes["baseline_market"]["snapshot"] = {
        "owner": "portfolio",
        "contract_version": "de.market-snapshot@1",
    }
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(LearningOwnerOriginIntegrityError, match="not a D&E market snapshot"):
        _verify_origins(_origin_connection(row, result), cas, _origin_readers(volumes))


@pytest.mark.parametrize("version", ["2", 1])
def test_owner_origin_rejects_a_non_exact_plan_reference(tmp_path: Path, version: object) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    volumes["original_plan"]["plan_ref"] = {"object_id": "plan-1", "version": version}
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(
        LearningOwnerOriginIntegrityError, match="Plan reference is not an exact Owner reference"
    ):
        _verify_origins(_origin_connection(row, result), cas, _origin_readers(volumes))


@pytest.mark.parametrize("value", [None, [], "plan-1"])
def test_owner_origin_rejects_a_missing_plan_reference(tmp_path: Path, value: object) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    volumes["original_plan"]["plan_ref"] = value
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(
        LearningOwnerOriginIntegrityError, match="Plan reference is not an exact object"
    ):
        _verify_origins(_origin_connection(row, result), cas, _origin_readers(volumes))


@pytest.mark.parametrize("field", ["original_plan", "initial_state", "baseline_market"])
def test_owner_origin_reuses_the_horizon_check_for_a_missing_volume(
    tmp_path: Path, field: str
) -> None:
    cas = _cas(tmp_path)
    valid = _origin_volumes()
    volumes: dict[str, dict[str, Any]] = {
        **valid,
        field: cast(dict[str, Any], None),
    }
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(LearningHorizonIntegrityError, match="invalid Owner artifact envelope"):
        _verify_origins(_origin_connection(row, result), cas, _origin_readers(valid))


def test_owner_origin_rejects_a_market_version_other_than_one(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    volumes = _origin_volumes()
    volumes["original_plan"]["market_ref"] = {**MARKET_REF, "version": "2"}
    volumes["baseline_market"]["snapshot_ref"] = {**MARKET_REF, "version": "2"}
    horizon = _horizon(
        plan_ref=AssessmentRef(**PLAN_REF),
        state_ref=PortfolioStateRef(**STATE_REF),
    )
    row, result, _ = _register_horizon(
        cas, horizon, declared_at=DECLARED_AT, generated_at=DECLARED_AT, origin=volumes
    )

    with pytest.raises(LearningOwnerOriginIntegrityError, match="no exact Owner Market origin"):
        _verify_origins(_origin_connection(row, result), cas, _origin_readers(volumes))


def test_owner_origin_requires_an_exact_cas_before_database_io() -> None:
    connection = FakeConnection()

    with pytest.raises(TypeError, match="Exact LocalCAS"):
        verify_learning_owner_origins(
            cast(Connection, connection),
            cast(LocalCAS, object()),
            _origin_readers(_origin_volumes()),
        )

    assert connection.statements == []
