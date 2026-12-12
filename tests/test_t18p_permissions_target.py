"""Offline exact permissions comparison against one pinned source set."""

from __future__ import annotations

import copy
import hashlib
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import ValidationError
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
    PersonalPermissionsComparison,
    PersonalPermissionsCoverage,
    PersonalRecoveryManifest,
    canonical_bytes,
    canonical_digest,
    document_digest,
    write_json_new,
)

_REVISION_0025 = _readback._REVISION_0025
_TARGET_OID = 7654321
_TARGET_SYSTEM_IDENTIFIER = "54321"
_TARGET_ROLE = "ts_target_read"
_DATABASE = "ai_investment_test"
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


def _permissions_document() -> dict[str, Any]:
    return {
        "database": [
            {
                "database": _DATABASE,
                "owner": "ts_test",
                "acl": "{ts_test=CTc/ts_test,ts_legacy=c/ts_test}",
            }
        ],
        "schemas": [
            {"schema": "public", "owner": "ts_test", "acl": None},
            {"schema": "workflow", "owner": "ts_test", "acl": "{ts_test=UC/ts_test}"},
        ],
        "relations": [
            {
                "schema": "workflow",
                "name": "runs",
                "kind": "r",
                "owner": "ts_test",
                "acl": "{ts_test=arwdDxt/ts_test}",
            },
            {
                "schema": "workflow",
                "name": "runs_sequence",
                "kind": "S",
                "owner": "ts_test",
                "acl": None,
            },
            {
                "schema": "workflow",
                "name": "runs_view",
                "kind": "v",
                "owner": "ts_test",
                "acl": None,
            },
        ],
        "routines": [
            {
                "schema": "workflow",
                "name": "protect_runs",
                "arguments": "",
                "owner": "ts_test",
                "acl": "{=X/ts_test,ts_test=X/ts_test}",
            }
        ],
        "default_acls": [
            {
                "owner": "ts_test",
                "schema": None,
                "object_type": "r",
                "acl": "{ts_test=arwdDxt/ts_test}",
            },
            {
                "owner": "ts_test",
                "schema": "workflow",
                "object_type": "r",
                "acl": None,
            },
        ],
    }


def _build_set(
    tmp_path: Path,
    *,
    permissions: dict[str, Any] | None = None,
    name: str = "permissions-set",
    revision: str = _REVISION_0025,
) -> tuple[Path, PersonalRecoveryManifest]:
    document = _permissions_document() if permissions is None else permissions
    base = _readback._base_manifest(tmp_path, revision)
    set_path = tmp_path / name
    set_path.mkdir()
    permissions_path = set_path / "permissions.json"
    write_json_new(permissions_path, document)
    permissions_sha256 = hashlib.sha256(permissions_path.read_bytes()).hexdigest()
    manifest = base.model_copy(
        update={
            "roles_sha256": permissions_sha256,
            "manifest_sha256": "0" * 64,
        }
    )
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    write_json_new(set_path / "manifest.json", manifest)
    return set_path, manifest


def _reseal_permissions(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    permissions_bytes: bytes,
) -> PersonalRecoveryManifest:
    (set_path / "permissions.json").write_bytes(permissions_bytes)
    resealed = manifest.model_copy(
        update={
            "roles_sha256": hashlib.sha256(permissions_bytes).hexdigest(),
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
        database=DatabaseIdentity(name=_DATABASE, oid=_TARGET_OID, app_role="ts_test"),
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
        database=DatabaseIdentity(name=_DATABASE, oid=1, app_role="ts_test"),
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
    target_permissions: dict[str, Any],
    transaction: tuple[str, str] = ("on", "repeatable read"),
    revision: str = _REVISION_0025,
) -> tuple[_FakeDriver, ResourceIdentity, list[dict[str, bool]], list[bool]]:
    driver = _FakeDriver(revision)
    target = _target_resource()
    transaction_identity = ("backend", "3/27", _TARGET_ROLE, _TARGET_ROLE)
    inventory_calls: list[dict[str, bool]] = []
    known_schema_calls: list[bool] = []
    identity = {
        "database": _DATABASE,
        "database_oid": _TARGET_OID,
        "role": _TARGET_ROLE,
        "system_identifier": _TARGET_SYSTEM_IDENTIFIER,
        "data_directory": target.cluster.data_directory,
        "host": "127.0.0.1",
        "port": 63372,
        "server_version_num": 180000,
    }

    def permissions_inventory(
        connection: Any, *, normalize_legacy_database_acl: bool = True
    ) -> Any:
        inventory_calls.append({"normalize": normalize_legacy_database_acl})
        return copy.deepcopy(target_permissions)

    def known_schemas(connection: Any, *, t18p_tls_overlay: bool = False) -> None:
        known_schema_calls.append(t18p_tls_overlay)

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
    monkeypatch.setattr(recovery_module, "_check_known_schemas", known_schemas)
    monkeypatch.setattr(recovery_module, "permission_inventory", permissions_inventory)
    return driver, target, inventory_calls, known_schema_calls


def _compare(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    target: ResourceIdentity,
    *,
    expected_target_role: str = _TARGET_ROLE,
) -> Any:
    return recovery_module._compare_personal_permissions_on_target(
        cast(Connection, object()),
        set_path=set_path,
        expected_manifest_sha256=manifest.manifest_sha256,
        source_resource=manifest.source.resource,
        expected_revision=manifest.source.revision,
        target_resource=target,
        expected_target_role=expected_target_role,
        expected_target_database_oid=target.database.oid,
    )


def test_permissions_accepts_matching_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _, target, inventory_calls, known_schema_calls = _install_target_fakes(
        monkeypatch, target_permissions=_permissions_document()
    )

    comparison = _compare(set_path, manifest, target)

    assert inventory_calls == [{"normalize": False}]
    assert known_schema_calls == [True]
    assert comparison.comparison_version == "t18p.permissions-comparison@1"
    assert comparison.schema_revision == manifest.source.revision
    assert comparison.source_manifest_sha256 == manifest.manifest_sha256
    assert comparison.permissions_file_sha256 == manifest.roles_sha256
    assert comparison.source_resource_incarnation == manifest.source.resource.incarnation
    assert comparison.target_resource_incarnation == target.incarnation
    assert comparison.target_database_oid == _TARGET_OID
    assert comparison.target_cluster_system_identifier == _TARGET_SYSTEM_IDENTIFIER
    assert comparison.permissions_sha256 == canonical_digest(_permissions_document())
    assert comparison.database_count == 1
    assert comparison.schema_count == 2
    assert comparison.relation_count == 3
    assert comparison.routine_count == 1
    assert comparison.default_acl_count == 2
    assert comparison.coverage == PersonalPermissionsCoverage(
        scope="PERMISSIONS_EXACT",
        object_acls="EXACT_DATABASE_SCHEMA_RELATION_ROUTINE_DEFAULT_ACLS",
        legacy_acl_normalization="DISABLED_EXACT_RAW_ACL",
        cluster_roles_and_memberships="NOT_COVERED_SEPARATE_ROLE_CHECK",
        structure_and_sequences="NOT_COVERED",
        owner_rebuild="NOT_COVERED",
        authority="NOT_COVERED",
        complete_recovery_set=False,
    )
    assert comparison.comparison_sha256 == document_digest(comparison, exclude="comparison_sha256")


def _drift(label: str, mutate: Any) -> Any:
    def apply(document: dict[str, Any]) -> None:
        mutate(document)

    return pytest.param(apply, id=label)


@pytest.mark.parametrize(
    "mutate",
    [
        _drift(
            "database-extra-legacy-grant",
            lambda d: d["database"][0].update(
                {"acl": "{ts_test=CTc/ts_test,ts_legacy=c/ts_test,ts_extra=c/ts_test}"}
            ),
        ),
        _drift("database-owner", lambda d: d["database"][0].update({"owner": "ts_other"})),
        _drift(
            "schema-acl",
            lambda d: d["schemas"][1].update({"acl": "{ts_test=UC/ts_test,ts_other=U/ts_test}"}),
        ),
        _drift(
            "relation-acl",
            lambda d: d["relations"][0].update({"acl": "{ts_test=r/ts_test}"}),
        ),
        _drift("relation-owner", lambda d: d["relations"][0].update({"owner": "ts_other"})),
        _drift("relation-kind", lambda d: d["relations"][1].update({"kind": "r"})),
        _drift(
            "routine-acl",
            lambda d: d["routines"][0].update({"acl": "{ts_test=X/ts_test}"}),
        ),
        _drift(
            "default-acl-global-changed",
            lambda d: d["default_acls"][0].update({"acl": "{ts_test=r/ts_test}"}),
        ),
        _drift(
            "default-acl-schema-changed",
            lambda d: d["default_acls"][1].update({"acl": "{ts_test=arwdDxt/ts_test}"}),
        ),
        _drift(
            "default-acl-added",
            lambda d: d["default_acls"].append(
                {"owner": "ts_test", "schema": None, "object_type": "S", "acl": None}
            ),
        ),
        _drift("default-acl-removed", lambda d: d["default_acls"].pop()),
    ],
)
def test_permissions_rejects_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutate: Any
) -> None:
    set_path, manifest = _build_set(tmp_path)
    drifted = _permissions_document()
    mutate(drifted)
    _, target, _, _ = _install_target_fakes(monkeypatch, target_permissions=drifted)

    with pytest.raises(IntegrityFailure, match="permissions differ"):
        _compare(set_path, manifest, target)


def test_permissions_rejects_section_order_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    drifted = _permissions_document()
    drifted["relations"].reverse()
    _, target, _, _ = _install_target_fakes(monkeypatch, target_permissions=drifted)

    with pytest.raises(IntegrityFailure, match="order differs"):
        _compare(set_path, manifest, target)


def test_permissions_read_rejects_wrong_independent_pin(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path)

    with pytest.raises(IntegrityFailure, match="independent pin"):
        recovery_module._read_personal_permissions(
            set_path,
            expected_manifest_sha256="0" * 64,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_permissions_read_rejects_wrong_manifest_roles_digest(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path)
    forged = manifest.model_copy(update={"roles_sha256": "0" * 64, "manifest_sha256": "0" * 64})
    forged = forged.model_copy(
        update={"manifest_sha256": document_digest(forged, exclude="manifest_sha256")}
    )
    (set_path / "manifest.json").write_bytes(canonical_bytes(forged.model_dump(mode="json")))

    with pytest.raises(IntegrityFailure, match="does not match the manifest"):
        recovery_module._read_personal_permissions(
            set_path,
            expected_manifest_sha256=forged.manifest_sha256,
            expected_resource=forged.source.resource,
            expected_revision=forged.source.revision,
        )


@pytest.mark.parametrize(
    ("label", "mutate", "message"),
    [
        ("missing-section", lambda d: d.pop("default_acls"), "sections are incomplete"),
        ("extra-section", lambda d: d.update({"extra": []}), "sections are incomplete"),
        (
            "duplicate-schema",
            lambda d: d["schemas"].append(copy.deepcopy(d["schemas"][0])),
            "duplicate identity",
        ),
        (
            "database-name",
            lambda d: d["database"][0].update({"database": "other_db"}),
            "database name",
        ),
        (
            "database-row-count",
            lambda d: d["database"].append(copy.deepcopy(d["database"][0])),
            "exactly one row",
        ),
    ],
)
def test_permissions_read_rejects_incomplete_or_forged_document(
    tmp_path: Path, label: str, mutate: Any, message: str
) -> None:
    document = _permissions_document()
    mutate(document)
    set_path, manifest = _build_set(tmp_path, permissions=document, name=label)
    if label == "database-row-count":
        (set_path / "permissions.json").write_bytes(canonical_bytes(document) + b"\n")
        manifest = _reseal_permissions(set_path, manifest, canonical_bytes(document) + b"\n")

    with pytest.raises(IntegrityFailure, match=message):
        recovery_module._read_personal_permissions(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


@pytest.mark.parametrize(
    ("section", "field", "bad_value", "message"),
    [
        ("database", "acl", 1, "must be a string or null"),
        ("schemas", "owner", True, "must be a non-empty string"),
        ("relations", "kind", "x", "not a supported kind"),
        ("routines", "arguments", None, "must be a string"),
        ("default_acls", "schema", "", "must be a non-empty string or null"),
    ],
)
def test_permissions_read_rejects_field_type_confusion(
    tmp_path: Path,
    section: str,
    field: str,
    bad_value: Any,
    message: str,
) -> None:
    document = _permissions_document()
    document[section][0][field] = bad_value
    set_path, manifest = _build_set(tmp_path, permissions=document, name=f"type-{section}")

    with pytest.raises(IntegrityFailure, match=message):
        recovery_module._read_personal_permissions(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


@pytest.mark.parametrize(
    ("section", "field", "bad_value"),
    [
        ("schemas", "schema", ["workflow"]),
        ("relations", "name", {"nested": "runs"}),
        ("routines", "arguments", ["text"]),
        ("default_acls", "owner", {"owner": "ts_test"}),
    ],
)
def test_permissions_read_rejects_unhashable_identity_as_integrity_failure(
    tmp_path: Path, section: str, field: str, bad_value: Any
) -> None:
    document = _permissions_document()
    document[section][0][field] = bad_value
    set_path, manifest = _build_set(tmp_path, permissions=document, name=f"unhashable-{section}")

    with pytest.raises(IntegrityFailure, match="must be"):
        recovery_module._read_personal_permissions(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_permissions_read_rejects_missing_member(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path)
    (set_path / "permissions.json").unlink()

    with pytest.raises(IntegrityFailure):
        recovery_module._read_personal_permissions(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_permissions_rejects_non_repeatable_read_only_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _, target, _, _ = _install_target_fakes(
        monkeypatch,
        target_permissions=_permissions_document(),
        transaction=("off", "repeatable read"),
    )

    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _compare(set_path, manifest, target)


def test_permissions_rejects_transaction_change_during_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _, target, _, _ = _install_target_fakes(monkeypatch, target_permissions=_permissions_document())
    identities = iter(
        [
            ("backend", "3/27", _TARGET_ROLE, _TARGET_ROLE),
            ("backend", "3/28", _TARGET_ROLE, _TARGET_ROLE),
            ("backend", "3/28", _TARGET_ROLE, _TARGET_ROLE),
            ("backend", "3/28", _TARGET_ROLE, _TARGET_ROLE),
        ]
    )
    monkeypatch.setattr(
        recovery_module,
        "_owner_capture_transaction_identity",
        lambda connection, driver: next(identities),
    )

    with pytest.raises(IntegrityFailure, match="transaction changed"):
        _compare(set_path, manifest, target)


def test_permissions_rejects_row_security_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _, target, _, _ = _install_target_fakes(monkeypatch, target_permissions=_permissions_document())
    values = iter(["off", "on"])
    monkeypatch.setattr(recovery_module, "_personal_row_security", lambda connection: next(values))

    with pytest.raises(IntegrityFailure, match="row_security changed"):
        _compare(set_path, manifest, target)


def test_permissions_rejects_application_role_as_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _, target, _, _ = _install_target_fakes(monkeypatch, target_permissions=_permissions_document())

    with pytest.raises(ContractError, match="application role"):
        _compare(set_path, manifest, target, expected_target_role="ts_test")


def test_permissions_unknown_schema_is_rejected_before_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _, target, inventory_calls, _ = _install_target_fakes(
        monkeypatch, target_permissions=_permissions_document()
    )

    def reject_unknown(connection: Any, *, t18p_tls_overlay: bool = False) -> None:
        raise ContractError("unknown user schema")

    monkeypatch.setattr(recovery_module, "_check_known_schemas", reject_unknown)

    with pytest.raises(ContractError, match="unknown user schema"):
        _compare(set_path, manifest, target)
    assert inventory_calls == []


def _gate(target: ResourceIdentity) -> GateSnapshot:
    return GateSnapshot(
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


def _closed_verifier_args(
    set_path: Path,
    expected: Any,
    reader: Any,
    *,
    source: ResourceIdentity | None = None,
) -> dict[str, Any]:
    return {
        "set_path": set_path,
        "expected_manifest_sha256": "e" * 64,
        "source_resource": _source_resource() if source is None else source,
        "expected_revision": _REVISION_0025,
        "expected_target_role": _TARGET_ROLE,
    }


def test_closed_permissions_verifier_rejects_non_closed_before_reader(
    tmp_path: Path,
) -> None:
    set_path, _ = _build_set(tmp_path)
    entered: list[bool] = []

    @contextmanager
    def reader() -> Iterator[Connection]:
        entered.append(True)
        yield cast(Connection, object())

    with pytest.raises(ContractError, match="CLOSED"):
        recovery_module._verify_closed_personal_permissions_target(
            object(),  # type: ignore[arg-type]
            object(),  # type: ignore[arg-type]
            "d" * 64,
            SimpleNamespace(state="OPEN"),  # type: ignore[arg-type]
            reader,
            **_closed_verifier_args(set_path, None, reader),
        )
    assert entered == []


def test_closed_permissions_verifier_rejects_same_resource_before_reader(
    tmp_path: Path,
) -> None:
    set_path, _ = _build_set(tmp_path)
    source = _source_resource()
    entered: list[bool] = []

    @contextmanager
    def reader() -> Iterator[Connection]:
        entered.append(True)
        yield cast(Connection, object())

    with pytest.raises(ContractError):
        recovery_module._verify_closed_personal_permissions_target(
            object(),  # type: ignore[arg-type]
            object(),  # type: ignore[arg-type]
            "d" * 64,
            _gate(source),
            reader,
            **_closed_verifier_args(set_path, None, reader, source=source),
        )
    assert entered == []


def test_closed_permissions_verifier_exits_reader_before_releasing_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, _ = _build_set(tmp_path)
    events: list[str] = []

    @contextmanager
    def holder(*args: Any, **kwargs: Any) -> Iterator[object]:
        events.append("hold_enter")
        try:
            yield object()
        finally:
            events.append("hold_exit")

    @contextmanager
    def reader() -> Iterator[Connection]:
        events.append("reader_enter")
        try:
            yield cast(Connection, object())
        finally:
            events.append("reader_exit")

    def compare_stub(*args: Any, **kwargs: Any) -> object:
        events.append("compare")
        return object()

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", holder)
    monkeypatch.setattr(recovery_module, "_compare_personal_permissions_on_target", compare_stub)

    recovery_module._verify_closed_personal_permissions_target(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        "d" * 64,
        _gate(_target_resource()),
        reader,
        **_closed_verifier_args(set_path, None, reader),
    )
    assert events == ["hold_enter", "reader_enter", "compare", "reader_exit", "hold_exit"]


def _comparison_kwargs() -> dict[str, Any]:
    return {
        "comparison_version": "t18p.permissions-comparison@1",
        "schema_revision": "0025_learning_review",
        "source_manifest_sha256": "a" * 64,
        "permissions_file_sha256": "b" * 64,
        "source_resource_incarnation": str(uuid4()),
        "target_resource_incarnation": str(uuid4()),
        "target_database_oid": _TARGET_OID,
        "target_cluster_system_identifier": _TARGET_SYSTEM_IDENTIFIER,
        "permissions_sha256": "c" * 64,
        "database_count": 1,
        "schema_count": 1,
        "relation_count": 1,
        "routine_count": 0,
        "default_acl_count": 0,
        "coverage": PersonalPermissionsCoverage(
            scope="PERMISSIONS_EXACT",
            object_acls="EXACT_DATABASE_SCHEMA_RELATION_ROUTINE_DEFAULT_ACLS",
            legacy_acl_normalization="DISABLED_EXACT_RAW_ACL",
            cluster_roles_and_memberships="NOT_COVERED_SEPARATE_ROLE_CHECK",
            structure_and_sequences="NOT_COVERED",
            owner_rebuild="NOT_COVERED",
            authority="NOT_COVERED",
            complete_recovery_set=False,
        ),
        "comparison_sha256": "d" * 64,
    }


def test_permissions_comparison_rejects_same_incarnation() -> None:
    kwargs = _comparison_kwargs()
    kwargs["target_resource_incarnation"] = kwargs["source_resource_incarnation"]
    with pytest.raises(ValidationError, match="incarnations must differ"):
        PersonalPermissionsComparison(**kwargs)


def test_permissions_comparison_rejects_invalid_version() -> None:
    kwargs = _comparison_kwargs()
    kwargs["comparison_version"] = "t18p.permissions-comparison@2"
    with pytest.raises(ValidationError):
        PersonalPermissionsComparison(**kwargs)


def test_permissions_comparison_rejects_non_single_database_count() -> None:
    kwargs = _comparison_kwargs()
    kwargs["database_count"] = 2
    with pytest.raises(ValidationError):
        PersonalPermissionsComparison(**kwargs)


def test_permissions_comparison_rejects_non_numeric_cluster_identifier() -> None:
    kwargs = _comparison_kwargs()
    kwargs["target_cluster_system_identifier"] = "not-a-number"
    with pytest.raises(ValidationError, match="system identifier"):
        PersonalPermissionsComparison(**kwargs)


def test_real_permission_inventory_raw_vs_legacy_normalization_and_owner_order() -> None:
    """Execute real permission_inventory to verify raw ACL retention and SQL order."""
    raw_acl = (
        "{ts_test=CTc/ts_test,t18a_backup=c/ts_test,t18a_verify=c/ts_test,t18p_observer=c/ts_test}"
    )
    executed: list[str] = []

    class _RowCursor:
        def __init__(self, columns: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
            self.description = [SimpleNamespace(name=name) for name in columns]
            self._rows = rows

        def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self._rows)

    class _FakePermissionConnection:
        def execute(self, statement: str) -> _RowCursor:
            executed.append(statement)
            if "FROM pg_database" in statement:
                return _RowCursor(
                    ("database", "owner", "acl"), [("ai_investment_test", "ts_test", raw_acl)]
                )
            if "FROM pg_namespace" in statement:
                return _RowCursor(("schema", "owner", "acl"), [("workflow", "ts_test", None)])
            if "FROM pg_class" in statement:
                return _RowCursor(
                    ("schema", "name", "kind", "owner", "acl"),
                    [("workflow", "runs", "r", "ts_test", None)],
                )
            if "FROM pg_proc" in statement:
                return _RowCursor(("schema", "name", "arguments", "owner", "acl"), [])
            if "FROM pg_default_acl" in statement:
                return _RowCursor(
                    ("owner", "schema", "object_type", "acl"),
                    [("ts_bootstrap_admin", None, "r", None), ("ts_test", None, "r", None)],
                )
            raise AssertionError(f"unexpected SQL: {statement}")

    raw_result = recovery_module.permission_inventory(
        _FakePermissionConnection(), normalize_legacy_database_acl=False
    )
    assert raw_result["database"][0]["acl"] == raw_acl
    assert any(
        "ORDER BY n.nspname NULLS FIRST, d.defaclobjtype, pg_get_userbyid(d.defaclrole)" in sql
        for sql in executed
    )

    legacy_result = recovery_module.permission_inventory(
        _FakePermissionConnection(), normalize_legacy_database_acl=True
    )
    assert legacy_result["database"][0]["acl"] == "{ts_test=CTc/ts_test,t18p_observer=c/ts_test}"


def test_permissions_rejects_real_legacy_backup_verify_grants_on_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_permissions = _permissions_document()
    target_permissions["database"][0]["acl"] = (
        "{ts_test=CTc/ts_test,t18a_backup=c/ts_test,t18a_verify=c/ts_test,"
        "t18p_session=c/ts_test,t18p_observer=c/ts_test,t18p_operator=c/ts_test}"
    )
    _, target, _, _ = _install_target_fakes(monkeypatch, target_permissions=target_permissions)

    with pytest.raises(IntegrityFailure, match=r"database missing=\[\] extra=\[\] changed="):
        _compare(set_path, manifest, target)


def test_permissions_rejects_unsupported_objects_before_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    driver, target, calls, _ = _install_target_fakes(
        monkeypatch, target_permissions=_permissions_document()
    )
    driver.unsupported_objects = True

    with pytest.raises(ContractError):
        _compare(set_path, manifest, target)
    assert calls == []


def test_permissions_read_rejects_invalid_default_acl_object_type_and_non_str_pin(
    tmp_path: Path,
) -> None:
    permissions = _permissions_document()
    permissions["default_acls"][0]["object_type"] = "x"
    set_path, manifest = _build_set(tmp_path, permissions=permissions)

    with pytest.raises(IntegrityFailure, match="not a supported default ACL object type"):
        recovery_module._read_personal_permissions(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )

    with pytest.raises(ContractError, match="expected manifest digest is invalid"):
        recovery_module._read_personal_permissions(
            set_path,
            expected_manifest_sha256=cast(str, 12345),
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )
