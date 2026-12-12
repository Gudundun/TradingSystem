"""Offline stable table-content comparison against one pinned source set."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Connection

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_t18p_owner_closure_readback as _readback  # type: ignore[import-not-found]

import trading_system.platform.recovery as recovery_module
from trading_system.platform import recovery_contracts as contracts_module
from trading_system.platform.maintenance_contracts import (
    CASIdentity,
    ClusterIdentity,
    DatabaseIdentity,
    GateSnapshot,
    ResourceIdentity,
    RuntimeSession,
)
from trading_system.platform.recovery_contracts import (
    ContractError,
    IntegrityFailure,
    PersonalRecoveryManifest,
    canonical_bytes,
    document_digest,
    write_json_new,
)

_REVISION_0025 = _readback._REVISION_0025
_TARGET_OID = 7654321
_TARGET_SYSTEM_IDENTIFIER = "54321"
_TARGET_ROLE = "ts_target_read"
_EXPECTED_SETTINGS = (
    "pg_catalog, pg_temp",
    "off",
    "UTC",
    "ISO, YMD",
    "postgres",
    "3",
    "hex",
    "UTF8",
)


def _digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _source_tables() -> dict[str, dict[str, Any]]:
    names = (
        "workflow.runs",
        "workflow.requests",
        "workflow.dependencies",
        "workflow.attempts",
        "workflow.transitions",
        "workflow.monitoring_inputs",
        "workflow.monitoring_requests",
        "workflow.monitoring_outbox",
        "platform.t02_results",
        "platform.t02_publications",
        "platform.t02_outbox",
        "platform.t02_receipts",
        "platform.fill_deliveries",
        "platform.fill_delivery_acks",
        "platform.maintenance_gate",
        "platform.maintenance_events",
        "monitoring.rules",
        "monitoring.observations",
        "monitoring.triggers",
        "learning.inputs",
        "learning.results",
        "learning.publications",
        "learning.outbox",
        "learning.horizons",
        "public.alembic_version",
    )
    return {
        name: {"count": index + 1, "sha256": _digest(f"source:{name}")}
        for index, name in enumerate(names)
    }


def _schema_document(tables: dict[str, dict[str, Any]]) -> dict[str, Any]:
    relations = []
    for name in tables:
        schema, table = name.split(".", 1)
        relations.append(
            {
                "schema": schema,
                "name": table,
                "kind": "r",
                "owner": "ts_test",
                "acl": None,
                "persistence": "p",
            }
        )
    relations.extend(
        [
            {
                "schema": "workflow",
                "name": "runs_view",
                "kind": "v",
                "owner": "ts_test",
                "acl": None,
                "persistence": "p",
            },
            {
                "schema": "workflow",
                "name": "runs_sequence",
                "kind": "S",
                "owner": "ts_test",
                "acl": None,
                "persistence": "p",
            },
        ]
    )
    return {
        "schemas": [],
        "relations": relations,
        "columns": [],
        "constraints": [],
        "indexes": [],
        "triggers": [],
        "routines": [],
        "views": [],
        "types": [],
    }


def _build_set(
    tmp_path: Path,
    *,
    tables: dict[str, dict[str, Any]] | None = None,
    revision: str = _REVISION_0025,
) -> tuple[Path, PersonalRecoveryManifest, dict[str, dict[str, Any]]]:
    source_tables = _source_tables() if tables is None else tables
    base = _readback._base_manifest(tmp_path, revision)
    set_path = tmp_path / "stable-set"
    set_path.mkdir()
    schema_path = set_path / "schema.json"
    content_path = set_path / "content.json"
    write_json_new(schema_path, _schema_document(source_tables))
    write_json_new(content_path, source_tables)
    manifest = base.model_copy(
        update={
            "structure_sha256": hashlib.sha256(schema_path.read_bytes()).hexdigest(),
            "content_sha256": hashlib.sha256(content_path.read_bytes()).hexdigest(),
            "manifest_sha256": "0" * 64,
        }
    )
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    write_json_new(set_path / "manifest.json", manifest)
    return set_path, manifest, source_tables


def _reseal_content(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    content_bytes: bytes,
) -> PersonalRecoveryManifest:
    (set_path / "content.json").write_bytes(content_bytes)
    resealed = manifest.model_copy(
        update={
            "content_sha256": hashlib.sha256(content_bytes).hexdigest(),
            "manifest_sha256": "0" * 64,
        }
    )
    resealed = resealed.model_copy(
        update={"manifest_sha256": document_digest(resealed, exclude="manifest_sha256")}
    )
    (set_path / "manifest.json").write_bytes(
        canonical_bytes(resealed.model_dump(mode="json")) + b"\n"
    )
    return resealed


def _target_resource() -> ResourceIdentity:
    return ResourceIdentity(
        environment="TEST",
        incarnation=str(uuid4()),
        database=DatabaseIdentity(name="ai_investment_test", oid=_TARGET_OID, app_role="ts_test"),
        cluster=ClusterIdentity(
            system_identifier=_TARGET_SYSTEM_IDENTIFIER,
            data_directory=contracts_module.PERSONAL_TARGET_PGDATA.as_posix(),
            host="127.0.0.1",
            port=63372,
        ),
        cas=CASIdentity(
            root=contracts_module.PERSONAL_TARGET_CAS_ROOT.as_posix(),
            file_identity="100:9",
            nonce=str(uuid4()),
        ),
    )


def _source_resource() -> ResourceIdentity:
    return ResourceIdentity(
        environment="TEST",
        incarnation=str(uuid4()),
        database=DatabaseIdentity(name="ai_investment_test", oid=1, app_role="ts_test"),
        cluster=ClusterIdentity(
            system_identifier="12345",
            data_directory=(contracts_module._PERSONAL_SOURCE_ROOT / "cluster").as_posix(),
            host="127.0.0.1",
            port=63371,
        ),
        cas=CASIdentity(
            root=(contracts_module._PERSONAL_SOURCE_ROOT / "storage" / "objects").as_posix(),
            file_identity="synthetic-source-cas",
            nonce=str(uuid4()),
        ),
    )


class _FakeRows:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeDriver:
    def __init__(self, revision: str = _REVISION_0025) -> None:
        self.revision = revision
        self.commands: list[str] = []
        self.unsupported_objects = False

    def execute(self, statement: Any) -> _FakeRows:
        command = str(statement)
        self.commands.append(command)
        if "current_setting('search_path')" in command:
            return _FakeRows([_EXPECTED_SETTINGS])
        if "alembic_version" in command:
            return _FakeRows([(self.revision,)])
        if "relation.relrowsecurity" in command:
            return _FakeRows([(self.unsupported_objects,)])
        return _FakeRows([])


def _install_target_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    target_tables: dict[str, dict[str, Any]],
    transaction: tuple[str, str] = ("on", "repeatable read"),
    revision: str = _REVISION_0025,
) -> tuple[_FakeDriver, ResourceIdentity]:
    driver = _FakeDriver(revision)
    target = _target_resource()
    transaction_identity = ("backend", "3/27", _TARGET_ROLE, _TARGET_ROLE)
    identity = {
        "database": "ai_investment_test",
        "database_oid": _TARGET_OID,
        "role": _TARGET_ROLE,
        "system_identifier": _TARGET_SYSTEM_IDENTIFIER,
        "data_directory": target.cluster.data_directory,
        "host": "127.0.0.1",
        "port": 63372,
        "server_version_num": 180000,
    }
    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: driver)
    monkeypatch.setattr(
        recovery_module,
        "_personal_target_transaction",
        lambda connection: transaction,
    )
    monkeypatch.setattr(
        recovery_module,
        "_owner_capture_transaction_identity",
        lambda connection, driver: transaction_identity,
    )
    monkeypatch.setattr(
        recovery_module,
        "_personal_target_identity",
        lambda connection, *, expected, expected_role, expected_database_oid: identity,
    )
    monkeypatch.setattr(recovery_module, "_personal_row_security", lambda connection: "off")
    monkeypatch.setattr(recovery_module, "content_inventory", lambda connection: target_tables)
    return driver, target


def _compare(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    target: ResourceIdentity,
) -> Any:
    return recovery_module._compare_personal_stable_content_on_target(
        cast(Connection, object()),
        set_path=set_path,
        expected_manifest_sha256=manifest.manifest_sha256,
        source_resource=manifest.source.resource,
        expected_revision=manifest.source.revision,
        target_resource=target,
        expected_target_role=_TARGET_ROLE,
        expected_target_database_oid=target.database.oid,
    )


def test_stable_content_accepts_t02_and_platform_business_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    target_tables = {name: dict(entry) for name, entry in source_tables.items()}
    target_tables["platform.maintenance_gate"] = {
        "count": 1,
        "sha256": _digest("target maintenance gate"),
    }
    driver, target = _install_target_fakes(
        monkeypatch,
        target_tables=target_tables,
    )

    comparison = _compare(set_path, manifest, target)

    assert "workflow.runs" in comparison.compared_tables
    assert "workflow.attempts" in comparison.compared_tables
    assert "platform.t02_publications" in comparison.compared_tables
    assert "platform.fill_delivery_acks" in comparison.compared_tables
    assert "platform.maintenance_events" in comparison.compared_tables
    assert comparison.not_compared_tables == ("platform.maintenance_gate",)
    assert comparison.compared_table_count == len(source_tables) - 1
    assert comparison.coverage.scope == "STABLE_TABLE_CONTENT_ONLY"
    assert comparison.coverage.structure == "NOT_COVERED"
    assert comparison.coverage.permissions == "NOT_COVERED"
    assert comparison.coverage.sequences == "NOT_COVERED"
    assert comparison.coverage.owner_rebuild == "NOT_COVERED"
    assert comparison.coverage.authority == "NOT_COVERED"
    assert comparison.coverage.complete_recovery_set is False
    assert comparison.source_manifest_sha256 == manifest.manifest_sha256
    assert comparison.content_file_sha256 == manifest.content_sha256
    assert len(comparison.comparison_sha256) == 64
    assert "SET LOCAL TIME ZONE 'UTC'" in driver.commands
    assert "SET LOCAL extra_float_digits = 3" in driver.commands


def test_stable_content_rejects_t02_change_with_same_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    target_tables = {name: dict(entry) for name, entry in source_tables.items()}
    target_tables["workflow.runs"]["sha256"] = _digest("changed t02 run")
    _install_target_fakes(monkeypatch, target_tables=target_tables)
    target = _target_resource()

    with pytest.raises(IntegrityFailure, match="workflow.runs"):
        _compare(set_path, manifest, target)


@pytest.mark.parametrize("extra_events", [0, 1])
def test_stable_content_rejects_changed_or_unmapped_maintenance_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra_events: int
) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    target_tables = {name: dict(entry) for name, entry in source_tables.items()}
    events = target_tables["platform.maintenance_events"]
    events["count"] += extra_events
    events["sha256"] = _digest("different maintenance history")
    _, target = _install_target_fakes(monkeypatch, target_tables=target_tables)

    with pytest.raises(IntegrityFailure, match=r"platform\.maintenance_events"):
        _compare(set_path, manifest, target)


def test_stable_content_rejects_unsupported_target_relation_before_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    driver, target = _install_target_fakes(monkeypatch, target_tables=source_tables)
    driver.unsupported_objects = True

    with pytest.raises(ContractError, match="personal target contains unsupported data relations"):
        _compare(set_path, manifest, target)


def test_table_inventory_does_not_treat_schema_underscore_as_wildcard() -> None:
    class Catalog:
        def execute(self, statement: str) -> _FakeRows:
            assert "starts_with(n.nspname::text, 'pg_temp')" in statement
            assert "starts_with(n.nspname::text, 'pg_toast')" in statement
            assert "LIKE" not in statement
            return _FakeRows([("pgXtemp_alpha", "extra_table")])

    assert recovery_module._table_list(Catalog()) == [("pgXtemp_alpha", "extra_table")]


def test_source_allowlist_rejects_unknown_schema_resembling_system_schema() -> None:
    class Catalog:
        def execute(self, statement: str) -> _FakeRows:
            assert "starts_with(nspname::text, 'pg_temp')" in statement
            assert "LIKE" not in statement
            return _FakeRows([("pgXtemp_alpha",)])

    with pytest.raises(ContractError, match="unknown user schema"):
        recovery_module._check_known_schemas(Catalog(), t18p_tls_overlay=True)


def test_stable_content_rejects_platform_business_table_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    target_tables = {name: dict(entry) for name, entry in source_tables.items()}
    target_tables["platform.t02_publications"]["sha256"] = _digest("changed platform publication")
    _install_target_fakes(monkeypatch, target_tables=target_tables)
    target = _target_resource()

    with pytest.raises(IntegrityFailure, match="platform.t02_publications"):
        _compare(set_path, manifest, target)


def test_stable_content_rejects_table_set_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    missing = {name: dict(entry) for name, entry in source_tables.items()}
    del missing["platform.t02_outbox"]
    _install_target_fakes(monkeypatch, target_tables=missing)
    target = _target_resource()

    with pytest.raises(IntegrityFailure, match="missing.*platform.t02_outbox"):
        _compare(set_path, manifest, target)

    extra = {name: dict(entry) for name, entry in source_tables.items()}
    extra["workflow.unexpected_business_table"] = {"count": 0, "sha256": _digest("extra")}
    _install_target_fakes(monkeypatch, target_tables=extra)
    with pytest.raises(IntegrityFailure, match="extra.*workflow.unexpected_business_table"):
        _compare(set_path, manifest, target)


def test_stable_content_rejects_unproven_maintenance_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    target_tables = {name: dict(entry) for name, entry in source_tables.items()}
    del target_tables["platform.maintenance_gate"]
    _install_target_fakes(monkeypatch, target_tables=target_tables)
    target = _target_resource()

    with pytest.raises(IntegrityFailure, match="missing required maintenance inventory"):
        _compare(set_path, manifest, target)


def test_stable_content_requires_repeatable_read_only_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    _install_target_fakes(
        monkeypatch,
        target_tables=source_tables,
        transaction=("off", "read committed"),
    )
    target = _target_resource()

    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _compare(set_path, manifest, target)


def test_stable_content_read_rejects_content_file_sha_change(tmp_path: Path) -> None:
    set_path, manifest, _ = _build_set(tmp_path)
    content_path = set_path / "content.json"
    content_path.write_bytes(content_path.read_bytes() + b" ")

    with pytest.raises(IntegrityFailure, match="content file digest"):
        recovery_module._read_personal_stable_content(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_stable_content_read_rejects_noncanonical_content(tmp_path: Path) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    pretty = json.dumps(source_tables, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    manifest = _reseal_content(set_path, manifest, pretty)

    with pytest.raises(IntegrityFailure, match="not canonical"):
        recovery_module._read_personal_stable_content(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_stable_content_read_rejects_content_shape_error(tmp_path: Path) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    broken = {name: dict(entry) for name, entry in source_tables.items()}
    broken["workflow.runs"] = {"count": 2}
    manifest = _reseal_content(set_path, manifest, canonical_bytes(broken) + b"\n")

    with pytest.raises(IntegrityFailure, match="invalid shape"):
        recovery_module._read_personal_stable_content(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_stable_content_read_rejects_missing_table(tmp_path: Path) -> None:
    set_path, manifest, source_tables = _build_set(tmp_path)
    missing = {name: dict(entry) for name, entry in source_tables.items()}
    del missing["platform.t02_receipts"]
    manifest = _reseal_content(set_path, manifest, canonical_bytes(missing) + b"\n")

    with pytest.raises(IntegrityFailure, match="coverage differs.*platform.t02_receipts"):
        recovery_module._read_personal_stable_content(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_stable_content_read_rejects_self_sealed_manifest(tmp_path: Path) -> None:
    set_path, manifest, _ = _build_set(tmp_path)

    with pytest.raises(IntegrityFailure, match="independent pin"):
        recovery_module._read_personal_stable_content(
            set_path,
            expected_manifest_sha256="0" * 64,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_stable_content_read_rejects_wrong_source_binding(tmp_path: Path) -> None:
    set_path, manifest, _ = _build_set(tmp_path)
    other_resource = manifest.source.resource.model_copy(update={"incarnation": str(uuid4())})

    with pytest.raises(IntegrityFailure, match="source resource mismatch"):
        recovery_module._read_personal_stable_content(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=other_resource,
            expected_revision=manifest.source.revision,
        )
    with pytest.raises(IntegrityFailure, match="source revision mismatch"):
        recovery_module._read_personal_stable_content(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision="0026_scheduler",
        )


def test_table_content_digest_covers_full_row_bytes() -> None:
    class _Copy:
        def __init__(self, chunks: list[bytes]) -> None:
            self.chunks = chunks

        def __enter__(self) -> _Copy:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def __iter__(self) -> Iterator[bytes]:
            return iter(self.chunks)

    class _Cursor:
        def __init__(self, chunks: list[bytes]) -> None:
            self.chunks = chunks

        def copy(self, statement: Any) -> _Copy:
            return _Copy(self.chunks)

    class _Connection:
        def __init__(self, chunks: list[bytes]) -> None:
            self.chunks = chunks

        def execute(self, statement: Any) -> _FakeRows:
            return _FakeRows([(1,)])

        def cursor(self) -> _Cursor:
            return _Cursor(self.chunks)

    first = recovery_module.table_content(
        _Connection([b'{"id":"run-1","payload":"' + b"a" * 100_000 + b'"}\n']),
        "workflow",
        "runs",
    )
    second = recovery_module.table_content(
        _Connection([b'{"id":"run-1","payload":"' + b"b" * 100_000 + b'"}\n']),
        "workflow",
        "runs",
    )

    assert first["count"] == second["count"] == 1
    assert first["sha256"] != second["sha256"]


def test_closed_verifier_rejects_non_closed_snapshot_before_reader() -> None:
    entered: list[bool] = []

    @contextmanager
    def reader() -> Iterator[Connection]:
        entered.append(True)
        yield cast(Connection, object())

    with pytest.raises(ContractError, match="CLOSED"):
        recovery_module._verify_closed_personal_stable_content_target(
            object(),  # type: ignore[arg-type]
            object(),  # type: ignore[arg-type]
            "d" * 64,
            SimpleNamespace(state="OPEN"),  # type: ignore[arg-type]
            reader,
            set_path=Path("D:/synthetic/set"),
            expected_manifest_sha256="e" * 64,
            source_resource=_source_resource(),
            expected_revision=_REVISION_0025,
            expected_target_role=_TARGET_ROLE,
        )
    assert entered == []


def test_closed_verifier_uses_one_target_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _ = _build_set(tmp_path)
    target = _target_resource()
    expected = GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state="CLOSED",
        epoch=4,
        resource=target,
        operation_id=str(uuid4()),
        from_release_hash=None,
        to_release_hash=None,
        last_verified_hash=None,
        runtime_session=RuntimeSession(
            nonce=None,
            root_process_identity=None,
            backend_identity=None,
            start_epoch=None,
            state="NONE",
            outcome=None,
            verification_hash=None,
        ),
    )
    entered: list[bool] = []
    calls: list[dict[str, Any]] = []
    sentinel = object()

    @contextmanager
    def holder(*args: Any, **kwargs: Any) -> Iterator[object]:
        yield object()

    @contextmanager
    def reader() -> Iterator[Connection]:
        entered.append(True)
        yield cast(Connection, object())

    def compare(connection: Any, **kwargs: Any) -> object:
        calls.append(kwargs)
        return sentinel

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", holder)
    monkeypatch.setattr(
        recovery_module,
        "_compare_personal_stable_content_on_target",
        compare,
    )

    result = recovery_module._verify_closed_personal_stable_content_target(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        "d" * 64,
        expected,
        reader,
        set_path=tmp_path / "stable-set",
        expected_manifest_sha256="e" * 64,
        source_resource=_source_resource(),
        expected_revision=_REVISION_0025,
        expected_target_role=_TARGET_ROLE,
    )

    assert result is sentinel
    assert entered == [True]
    assert len(calls) == 1
    assert calls[0]["target_resource"] == target
    assert calls[0]["expected_target_database_oid"] == _TARGET_OID
