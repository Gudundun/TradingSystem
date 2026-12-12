"""Offline exact structure/sequence comparison against one pinned source set."""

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
    PersonalRecoveryManifest,
    PersonalStructureSequenceComparison,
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


def _structure_document() -> dict[str, Any]:
    return {
        "schemas": [{"schema": "workflow", "owner": "ts_test", "acl": None}],
        "relations": [
            {
                "schema": "workflow",
                "name": "runs",
                "kind": "r",
                "owner": "ts_test",
                "acl": None,
                "persistence": "p",
            },
            {
                "schema": "workflow",
                "name": "attempts",
                "kind": "r",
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
            {
                "schema": "workflow",
                "name": "attempts_sequence",
                "kind": "S",
                "owner": "ts_test",
                "acl": None,
                "persistence": "p",
            },
            {
                "schema": "workflow",
                "name": "runs_identity",
                "kind": "S",
                "owner": "ts_test",
                "acl": None,
                "persistence": "p",
            },
            {
                "schema": "workflow",
                "name": "runs_view",
                "kind": "v",
                "owner": "ts_test",
                "acl": None,
                "persistence": "p",
            },
        ],
        "columns": [
            {
                "schema": "workflow",
                "relation": "runs",
                "ordinal": 1,
                "name": "id",
                "data_type": "text",
                "not_null": True,
                "default_expression": None,
                "identity": "",
                "generated": "",
                "collation": None,
            },
            {
                "schema": "workflow",
                "relation": "runs",
                "ordinal": 2,
                "name": "attempt_no",
                "data_type": "bigint",
                "not_null": False,
                "default_expression": None,
                "identity": "",
                "generated": "",
                "collation": None,
            },
            {
                "schema": "workflow",
                "relation": "runs",
                "ordinal": 3,
                "name": "label",
                "data_type": "text",
                "not_null": False,
                "default_expression": None,
                "identity": "",
                "generated": "",
                "collation": None,
            },
            {
                "schema": "workflow",
                "relation": "attempts",
                "ordinal": 1,
                "name": "id",
                "data_type": "bigint",
                "not_null": True,
                "default_expression": None,
                "identity": "",
                "generated": "",
                "collation": None,
            },
        ],
        "constraints": [
            {
                "schema": "workflow",
                "relation": "runs",
                "name": "runs_pkey",
                "kind": "p",
                "definition": "PRIMARY KEY (id)",
                "deferrable": False,
                "deferred": False,
                "validated": True,
            }
        ],
        "indexes": [
            {
                "schema": "workflow",
                "relation": "runs",
                "name": "runs_pkey",
                "definition": ("CREATE UNIQUE INDEX runs_pkey ON workflow.runs USING btree (id)"),
                "is_unique": True,
                "is_primary": True,
                "is_valid": True,
            }
        ],
        "triggers": [
            {
                "schema": "workflow",
                "relation": "runs",
                "name": "runs_immutable",
                "definition": (
                    "CREATE TRIGGER runs_immutable BEFORE UPDATE ON workflow.runs "
                    "FOR EACH ROW EXECUTE FUNCTION workflow.protect_runs()"
                ),
                "enabled": "O",
            }
        ],
        "routines": [
            {
                "schema": "workflow",
                "name": "protect_runs",
                "arguments": "",
                "definition": "CREATE FUNCTION workflow.protect_runs() RETURNS trigger",
                "language": "plpgsql",
                "security_definer": False,
                "owner": "ts_test",
                "acl": None,
            }
        ],
        "views": [
            {
                "schema": "workflow",
                "name": "runs_view",
                "definition": " SELECT runs.id FROM workflow.runs;",
            }
        ],
        "types": [
            {
                "schema": "workflow",
                "name": "run_status",
                "kind": "e",
                "category": "E",
                "relation_schema": None,
                "relation_name": None,
                "relation_kind": None,
                "owner": "ts_test",
                "acl": None,
            }
        ],
        "extensions": [
            {
                "name": "sslinfo",
                "version": "1.2",
                "owner": "ts_bootstrap_admin",
                "schema": "t18p_tls",
            }
        ],
        "sequence_definitions": [
            {
                "schema": "workflow",
                "name": "attempts_sequence",
                "data_type": "bigint",
                "start_value": 1,
                "increment_by": 1,
                "min_value": 1,
                "max_value": 9223372036854775807,
                "cache_size": 1,
                "cycle": False,
                "owned_by_schema": "workflow",
                "owned_by_relation": "runs",
                "owned_by_column": "attempt_no",
                "owned_by_column_ordinal": 2,
                "ownership_dependency_type": "a",
            },
            {
                "schema": "workflow",
                "name": "runs_identity",
                "data_type": "bigint",
                "start_value": 1,
                "increment_by": 1,
                "min_value": 1,
                "max_value": 9223372036854775807,
                "cache_size": 1,
                "cycle": False,
                "owned_by_schema": "workflow",
                "owned_by_relation": "runs",
                "owned_by_column": "id",
                "owned_by_column_ordinal": 1,
                "ownership_dependency_type": "i",
            },
            {
                "schema": "workflow",
                "name": "runs_sequence",
                "data_type": "bigint",
                "start_value": 1,
                "increment_by": 1,
                "min_value": 1,
                "max_value": 9223372036854775807,
                "cache_size": 1,
                "cycle": False,
                "owned_by_schema": None,
                "owned_by_relation": None,
                "owned_by_column": None,
                "owned_by_column_ordinal": None,
                "ownership_dependency_type": None,
            },
        ],
    }


def _sequence_document() -> dict[str, dict[str, Any]]:
    return {
        "workflow.runs_sequence": {"last_value": 7, "is_called": True},
        "workflow.attempts_sequence": {"last_value": 1, "is_called": False},
        "workflow.runs_identity": {"last_value": 3, "is_called": True},
    }


def _build_set(
    tmp_path: Path,
    *,
    structure: dict[str, Any] | None = None,
    sequences: dict[str, dict[str, Any]] | None = None,
    revision: str = _REVISION_0025,
) -> tuple[Path, PersonalRecoveryManifest]:
    structure_document = _structure_document() if structure is None else structure
    sequence_document = _sequence_document() if sequences is None else sequences
    base = _readback._base_manifest(tmp_path, revision)
    set_path = tmp_path / "structure-set"
    set_path.mkdir()
    structure_path = set_path / "schema.json"
    sequences_path = set_path / "sequences.json"
    write_json_new(structure_path, structure_document)
    write_json_new(sequences_path, sequence_document)
    manifest = base.model_copy(
        update={
            "structure_sha256": hashlib.sha256(structure_path.read_bytes()).hexdigest(),
            "sequences_sha256": hashlib.sha256(sequences_path.read_bytes()).hexdigest(),
            "manifest_sha256": "0" * 64,
        }
    )
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    write_json_new(set_path / "manifest.json", manifest)
    return set_path, manifest


def _reseal_structure(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    structure_bytes: bytes,
) -> PersonalRecoveryManifest:
    (set_path / "schema.json").write_bytes(structure_bytes)
    resealed = manifest.model_copy(
        update={
            "structure_sha256": hashlib.sha256(structure_bytes).hexdigest(),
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
    target_structure: dict[str, Any],
    target_sequences: dict[str, dict[str, Any]],
    transaction: tuple[str, str] = ("on", "repeatable read"),
    revision: str = _REVISION_0025,
) -> tuple[_FakeDriver, ResourceIdentity, list[dict[str, bool]]]:
    driver = _FakeDriver(revision)
    target = _target_resource()
    transaction_identity = ("backend", "3/27", _TARGET_ROLE, _TARGET_ROLE)
    inventory_calls: list[dict[str, bool]] = []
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

    def structure_inventory(
        connection: Any,
        *,
        t18p_tls_overlay: bool = False,
        include_sequence_definitions: bool = False,
    ) -> Any:
        inventory_calls.append(
            {
                "overlay": t18p_tls_overlay,
                "definitions": include_sequence_definitions,
            }
        )
        return copy.deepcopy(target_structure)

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
    monkeypatch.setattr(recovery_module, "schema_inventory", structure_inventory)
    monkeypatch.setattr(
        recovery_module,
        "sequence_inventory",
        lambda connection: copy.deepcopy(target_sequences),
    )
    return driver, target, inventory_calls


def _compare(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    target: ResourceIdentity,
) -> Any:
    return recovery_module._compare_personal_structure_sequences_on_target(
        cast(Connection, object()),
        set_path=set_path,
        expected_manifest_sha256=manifest.manifest_sha256,
        source_resource=manifest.source.resource,
        expected_revision=manifest.source.revision,
        target_resource=target,
        expected_target_role=_TARGET_ROLE,
        expected_target_database_oid=target.database.oid,
    )


def test_structure_sequence_accepts_matching_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    driver, target, inventory_calls = _install_target_fakes(
        monkeypatch,
        target_structure=_structure_document(),
        target_sequences=_sequence_document(),
    )

    comparison = _compare(set_path, manifest, target)

    assert inventory_calls == [{"overlay": True, "definitions": True}]
    assert comparison.source_manifest_sha256 == manifest.manifest_sha256
    assert comparison.structure_file_sha256 == manifest.structure_sha256
    assert comparison.sequences_file_sha256 == manifest.sequences_sha256
    assert comparison.structure_relation_count == 6
    assert comparison.structure_constraint_count == 1
    assert comparison.structure_index_count == 1
    assert comparison.structure_trigger_count == 1
    assert comparison.sequence_count == 3
    assert comparison.sequence_definition_count == 3
    assert comparison.sequence_names == (
        "workflow.attempts_sequence",
        "workflow.runs_identity",
        "workflow.runs_sequence",
    )
    assert comparison.coverage.scope == "STRUCTURE_AND_SEQUENCE_EXACT"
    assert comparison.coverage.structure == "EXACT_FULL_INVENTORY"
    assert comparison.coverage.sequence_definitions == "EXACT_PARAMETERS_AND_OWNED_BY_DEPENDENCY"
    assert comparison.coverage.sequences == "EXACT_LAST_VALUE_AND_IS_CALLED"
    assert comparison.coverage.next_allocation == "NOT_VERIFIED_NO_NEXTVAL"
    assert comparison.coverage.permissions == "NOT_COVERED"
    assert comparison.coverage.complete_recovery_set is False
    assert comparison.comparison_version == "t18p.structure-sequence-comparison@2"
    assert len(comparison.comparison_sha256) == 64
    assert "SET LOCAL TIME ZONE 'UTC'" in driver.commands
    assert "SET LOCAL extra_float_digits = 3" in driver.commands


def test_structure_sequence_rejects_missing_constraint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_structure = _structure_document()
    target_structure["constraints"] = []
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=target_structure,
        target_sequences=_sequence_document(),
    )

    with pytest.raises(IntegrityFailure, match=r"constraints missing=.*runs_pkey"):
        _compare(set_path, manifest, target)


def test_structure_sequence_rejects_changed_trigger_definition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_structure = _structure_document()
    target_structure["triggers"][0]["definition"] = (
        "CREATE TRIGGER runs_immutable BEFORE UPDATE ON workflow.runs "
        "FOR EACH ROW EXECUTE FUNCTION workflow.other_runs()"
    )
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=target_structure,
        target_sequences=_sequence_document(),
    )

    with pytest.raises(IntegrityFailure, match=r"triggers missing=\[\] extra=\[\] changed="):
        _compare(set_path, manifest, target)


def test_structure_sequence_rejects_missing_relation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_structure = _structure_document()
    target_structure["relations"] = [
        entry for entry in target_structure["relations"] if entry["name"] != "runs_view"
    ]
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=target_structure,
        target_sequences=_sequence_document(),
    )

    with pytest.raises(IntegrityFailure, match=r"relations missing=.*runs_view"):
        _compare(set_path, manifest, target)


@pytest.mark.parametrize(
    "state",
    [
        {"last_value": 8, "is_called": True},
        {"last_value": 7, "is_called": False},
    ],
)
def test_structure_sequence_rejects_changed_sequence_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_sequences = _sequence_document()
    target_sequences["workflow.runs_sequence"] = state
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=_structure_document(),
        target_sequences=target_sequences,
    )

    with pytest.raises(
        IntegrityFailure, match=r"sequence inventory differs .*changed=.*runs_sequence"
    ):
        _compare(set_path, manifest, target)


@pytest.mark.parametrize("extra", [True, False])
def test_structure_sequence_rejects_unmapped_sequence_set_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: bool
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_sequences = _sequence_document()
    if extra:
        target_sequences["platform.new_generation_sequence"] = {
            "last_value": 0,
            "is_called": False,
        }
    else:
        del target_sequences["workflow.attempts_sequence"]
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=_structure_document(),
        target_sequences=target_sequences,
    )

    with pytest.raises(IntegrityFailure, match="independent mapping proof"):
        _compare(set_path, manifest, target)


def test_structure_sequence_rejects_unsupported_target_relation_before_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    driver, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=_structure_document(),
        target_sequences=_sequence_document(),
    )
    driver.unsupported_objects = True

    with pytest.raises(ContractError, match="personal target contains unsupported data relations"):
        _compare(set_path, manifest, target)


def test_structure_sequence_requires_repeatable_read_only_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _install_target_fakes(
        monkeypatch,
        target_structure=_structure_document(),
        target_sequences=_sequence_document(),
        transaction=("off", "read committed"),
    )
    target = _target_resource()

    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _compare(set_path, manifest, target)


def test_structure_sequence_rejects_transaction_that_ends_during_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=_structure_document(),
        target_sequences=_sequence_document(),
    )
    stable = ("backend", "3/27", _TARGET_ROLE, _TARGET_ROLE)
    replacement = ("backend", "3/28", _TARGET_ROLE, _TARGET_ROLE)
    calls = {"count": 0}

    def identity(connection: Any, driver: Any) -> tuple[str, str, str, str]:
        calls["count"] += 1
        return stable if calls["count"] <= 2 else replacement

    monkeypatch.setattr(recovery_module, "_owner_capture_transaction_identity", identity)

    with pytest.raises(IntegrityFailure, match="transaction changed during comparison"):
        _compare(set_path, manifest, target)


def test_structure_sequence_read_rejects_wrong_independent_pin(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path)

    with pytest.raises(IntegrityFailure, match="independent pin"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256="0" * 64,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_structure_sequence_read_rejects_wrong_source_binding(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path)
    other_resource = manifest.source.resource.model_copy(update={"incarnation": str(uuid4())})

    with pytest.raises(IntegrityFailure, match="source resource mismatch"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=other_resource,
            expected_revision=manifest.source.revision,
        )
    with pytest.raises(IntegrityFailure, match="source revision mismatch"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision="0026_scheduler",
        )


def test_structure_sequence_read_rejects_dropped_section(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path)
    broken = _structure_document()
    del broken["constraints"]
    manifest = _reseal_structure(set_path, manifest, canonical_bytes(broken) + b"\n")

    with pytest.raises(IntegrityFailure, match=r"sections are incomplete.*constraints"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_structure_sequence_read_rejects_partial_constraint_entry(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path)
    broken = _structure_document()
    del broken["constraints"][0]["definition"]
    manifest = _reseal_structure(set_path, manifest, canonical_bytes(broken) + b"\n")

    with pytest.raises(IntegrityFailure, match="constraints entry shape is invalid"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_closed_verifier_rejects_non_closed_snapshot_before_reader() -> None:
    entered: list[bool] = []

    @contextmanager
    def reader() -> Iterator[Connection]:
        entered.append(True)
        yield cast(Connection, object())

    with pytest.raises(ContractError, match="CLOSED"):
        recovery_module._verify_closed_personal_structure_sequences_target(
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
    set_path, _ = _build_set(tmp_path)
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
        "_compare_personal_structure_sequences_on_target",
        compare,
    )

    result = recovery_module._verify_closed_personal_structure_sequences_target(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        "d" * 64,
        expected,
        reader,
        set_path=set_path,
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


@pytest.mark.parametrize(
    ("field", "drifted"),
    [
        ("data_type", "integer"),
        ("start_value", 2),
        ("increment_by", 2),
        ("min_value", 0),
        ("max_value", 10),
        ("cache_size", 5),
        ("cycle", True),
    ],
)
def test_structure_sequence_rejects_definition_parameter_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, drifted: Any
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_structure = _structure_document()
    target_structure["sequence_definitions"][2][field] = drifted
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=target_structure,
        target_sequences=_sequence_document(),
    )

    with pytest.raises(
        IntegrityFailure, match=r"sequence_definitions missing=\[\] extra=\[\] changed="
    ):
        _compare(set_path, manifest, target)


@pytest.mark.parametrize(
    ("index", "update"),
    [
        (
            0,
            {
                "owned_by_schema": None,
                "owned_by_relation": None,
                "owned_by_column": None,
                "owned_by_column_ordinal": None,
                "ownership_dependency_type": None,
            },
        ),
        (0, {"owned_by_column": "label", "owned_by_column_ordinal": 3}),
        (
            0,
            {
                "owned_by_relation": "attempts",
                "owned_by_column": "id",
                "owned_by_column_ordinal": 1,
            },
        ),
        (0, {"ownership_dependency_type": "i"}),
        (1, {"ownership_dependency_type": "a"}),
    ],
)
def test_structure_sequence_rejects_ownership_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: int, update: dict[str, Any]
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_structure = _structure_document()
    target_structure["sequence_definitions"][index].update(update)
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=target_structure,
        target_sequences=_sequence_document(),
    )

    with pytest.raises(
        IntegrityFailure, match=r"sequence_definitions missing=\[\] extra=\[\] changed="
    ):
        _compare(set_path, manifest, target)


@pytest.mark.parametrize(
    ("index", "update", "message"),
    [
        (0, {"owned_by_relation": "missing_table"}, "references an unknown table relation"),
        (
            0,
            {
                "owned_by_relation": "runs_view",
                "owned_by_column": "id",
                "owned_by_column_ordinal": 1,
            },
            "references an unknown table relation",
        ),
        (0, {"owned_by_column": "missing_column"}, "references an unknown column"),
        (0, {"owned_by_column_ordinal": 0}, "invalid ownership ordinal"),
        (0, {"ownership_dependency_type": "n"}, "invalid dependency type"),
        (2, {"increment_by": 0}, "out-of-range parameters"),
        (2, {"cache_size": 0}, "out-of-range parameters"),
        (2, {"min_value": 10, "max_value": 5}, "out-of-range parameters"),
        (2, {"start_value": 0, "min_value": 1, "max_value": 10}, "out-of-range parameters"),
    ],
)
def test_structure_sequence_rejects_invalid_ownership_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    index: int,
    update: dict[str, Any],
    message: str,
) -> None:
    set_path, manifest = _build_set(tmp_path)
    target_structure = _structure_document()
    target_structure["sequence_definitions"][index].update(update)
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=target_structure,
        target_sequences=_sequence_document(),
    )

    with pytest.raises(IntegrityFailure, match=message):
        _compare(set_path, manifest, target)


def test_structure_sequence_read_rejects_legacy_document_without_definitions(
    tmp_path: Path,
) -> None:
    structure = _structure_document()
    del structure["sequence_definitions"]
    set_path, manifest = _build_set(tmp_path, structure=structure)

    with pytest.raises(IntegrityFailure, match=r"sections are incomplete.*sequence_definitions"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_structure_sequence_read_rejects_definition_relation_set_mismatch(
    tmp_path: Path,
) -> None:
    structure = _structure_document()
    structure["sequence_definitions"] = structure["sequence_definitions"][:2]
    set_path, manifest = _build_set(tmp_path, structure=structure)

    with pytest.raises(IntegrityFailure, match=r"do not match the relations of kind 'S'"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


@pytest.mark.parametrize("missing", [True, False])
def test_structure_sequence_read_rejects_sequence_state_name_mismatch(
    tmp_path: Path, missing: bool
) -> None:
    sequences = _sequence_document()
    if missing:
        del sequences["workflow.runs_identity"]
    else:
        sequences["workflow.orphan_sequence"] = {"last_value": 0, "is_called": False}
    set_path, manifest = _build_set(tmp_path, sequences=sequences)

    with pytest.raises(IntegrityFailure, match="sequence names differ"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_structure_sequence_read_rejects_boolean_parameter_disguised_as_int(
    tmp_path: Path,
) -> None:
    structure = _structure_document()
    structure["sequence_definitions"][2]["start_value"] = True
    set_path, manifest = _build_set(tmp_path, structure=structure)

    with pytest.raises(IntegrityFailure, match="non-integer parameter"):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_sequence_name_coverage_rejects_orphans_and_missing_names() -> None:
    structure: dict[str, list[dict[str, Any]]] = {
        "sequence_definitions": [{"schema": "workflow", "name": "runs_sequence"}]
    }

    with pytest.raises(IntegrityFailure, match="sequence names differ"):
        recovery_module._require_sequence_name_coverage(
            structure, {"workflow.attempts_sequence": {}}, "synthetic"
        )


def test_structure_sequence_comparison_rejects_version_and_count_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path)
    _, target, _ = _install_target_fakes(
        monkeypatch,
        target_structure=_structure_document(),
        target_sequences=_sequence_document(),
    )
    comparison = _compare(set_path, manifest, target)

    wrong_count = comparison.model_dump()
    wrong_count["sequence_definition_count"] = comparison.sequence_count + 1
    with pytest.raises(ValidationError, match="sequence definition count"):
        PersonalStructureSequenceComparison.model_validate(wrong_count)

    old_version = comparison.model_dump()
    old_version["comparison_version"] = "t18p.structure-sequence-comparison@1"
    with pytest.raises(ValidationError):
        PersonalStructureSequenceComparison.model_validate(old_version)


@pytest.mark.parametrize(
    ("section", "field", "bad_value", "message"),
    [
        ("columns", "ordinal", True, r"columns\.ordinal must be a positive integer"),
        ("columns", "ordinal", 1.0, r"columns\.ordinal must be a positive integer"),
        ("columns", "not_null", 1, r"columns\.not_null must be a boolean"),
        ("constraints", "validated", 1, r"constraints\.validated must be a boolean"),
        ("indexes", "is_valid", 1, r"indexes\.is_valid must be a boolean"),
        ("routines", "security_definer", 0, r"routines\.security_definer must be a boolean"),
        ("schemas", "schema", ["workflow"], r"schemas\.schema must be a non-empty string"),
        ("relations", "name", {"bad": True}, r"relations\.name must be a non-empty string"),
        (
            "sequence_definitions",
            "schema",
            ["workflow"],
            r"sequence_definitions\.schema must be a non-empty string",
        ),
        ("sequence_definitions", "data_type", "numeric", r"invalid data type"),
    ],
)
def test_structure_sequence_read_rejects_field_type_confusion_and_unhashable_keys(
    tmp_path: Path, section: str, field: str, bad_value: Any, message: str
) -> None:
    structure = _structure_document()
    structure[section][0][field] = bad_value
    set_path, manifest = _build_set(tmp_path, structure=structure)

    with pytest.raises(IntegrityFailure, match=message):
        recovery_module._read_personal_structure_sequences(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_closed_verifier_exits_reader_before_releasing_hold_and_rejects_same_resource(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, _ = _build_set(tmp_path)
    source = _source_resource()
    same_expected = GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state="CLOSED",
        epoch=4,
        resource=source,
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

    def _compare_stub(*args: Any, **kwargs: Any) -> object:
        events.append("compare")
        return object()

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", holder)
    monkeypatch.setattr(
        recovery_module,
        "_compare_personal_structure_sequences_on_target",
        _compare_stub,
    )

    with pytest.raises(ContractError):
        recovery_module._verify_closed_personal_structure_sequences_target(
            object(),  # type: ignore[arg-type]
            object(),  # type: ignore[arg-type]
            "d" * 64,
            same_expected,
            reader,
            set_path=set_path,
            expected_manifest_sha256="e" * 64,
            source_resource=source,
            expected_revision=_REVISION_0025,
            expected_target_role=_TARGET_ROLE,
        )
    assert events == []

    target_expected = same_expected.model_copy(update={"resource": _target_resource()})
    recovery_module._verify_closed_personal_structure_sequences_target(
        object(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        "d" * 64,
        target_expected,
        reader,
        set_path=set_path,
        expected_manifest_sha256="e" * 64,
        source_resource=source,
        expected_revision=_REVISION_0025,
        expected_target_role=_TARGET_ROLE,
    )
    assert events == ["hold_enter", "reader_enter", "compare", "reader_exit", "hold_exit"]
