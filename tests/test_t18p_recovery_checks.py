"""Pure checks for the bounded Learning input integrity primitive."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import Connection

from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    LEARNING_REVISION,
    LearningInputIntegrity,
    LearningInputIntegrityError,
    verify_learning_inputs,
)


class _Scalars:
    def __init__(self, values: Sequence[object]) -> None:
        self._values = values

    def __iter__(self) -> Iterator[object]:
        return iter(self._values)


class _Mappings:
    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = rows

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
    ) -> None:
        self.active, self.read_only = active, read_only
        self.dialect = SimpleNamespace(name="postgresql")
        self.connection = SimpleNamespace(driver_connection=SimpleNamespace(autocommit=autocommit))
        self.isolation = isolation
        self.revisions = revisions
        self.table = table
        self.rows = rows
        self.on_rows = on_rows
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
