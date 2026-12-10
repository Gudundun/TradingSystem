"""Offline unified five-component CLOSED target verification."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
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
from trading_system.platform.maintenance_recovery_checks import (
    LearningOwnerTransactionIdentity,
)
from trading_system.platform.recovery_contracts import (
    PERSONAL_COMPLETION_VERSION,
    ContractError,
    IncompleteSetError,
    IntegrityFailure,
    PersonalMaintenanceHistoryCoverage,
    PersonalMaintenanceHistoryReadback,
    PersonalOwnerClosureComparison,
    PersonalPermissionsComparison,
    PersonalPermissionsCoverage,
    PersonalRecoveryCompletion,
    PersonalRecoveryManifest,
    PersonalStableContentComparison,
    PersonalStableContentCoverage,
    PersonalStructureSequenceComparison,
    PersonalStructureSequenceCoverage,
    PersonalTargetVerificationCoverage,
    PersonalTargetVerificationReceipt,
    canonical_bytes,
    document_digest,
    write_json_new,
)

_REVISION_0025 = _readback._REVISION_0025
_REVISION_0026 = _readback._REVISION_0026
_TARGET_OID = 7654321
_TARGET_SYSTEM_IDENTIFIER = "54321"
_TARGET_ROLE = "ts_target_read"
_DATABASE = "ai_investment_test"
_COMPONENTS = (
    "structure_sequence",
    "permissions",
    "stable_content",
    "maintenance_history",
    "owner_closure",
)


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


def _target_reusing_source_cluster(source: ResourceIdentity) -> ResourceIdentity:
    return ResourceIdentity(
        environment="TEST",
        incarnation=str(uuid4()),
        database=DatabaseIdentity(name=_DATABASE, oid=_TARGET_OID, app_role="ts_test"),
        cluster=ClusterIdentity(
            system_identifier=source.cluster.system_identifier,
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


def _completed_set(
    tmp_path: Path, revision: str
) -> tuple[Path, PersonalRecoveryManifest, PersonalRecoveryCompletion]:
    set_path, manifest = _readback._build_set(tmp_path, revision)
    manifest_file_sha256 = hashlib.sha256((set_path / "manifest.json").read_bytes()).hexdigest()
    completion = PersonalRecoveryCompletion(
        completion_version=PERSONAL_COMPLETION_VERSION,
        recovery_set_version=manifest.recovery_set_version,
        profile=manifest.profile,
        gate_contract=manifest.gate_contract,
        set_id=manifest.set_id,
        run_id=manifest.run_id,
        operation_id=manifest.source.operation_id,
        source_resource_incarnation=manifest.source.resource.incarnation,
        schema_revision=manifest.source.revision,
        manifest_sha256=manifest.manifest_sha256,
        manifest_file_sha256=manifest_file_sha256,
        completed_at=manifest.created_at + timedelta(minutes=1),
        completion_sha256="0" * 64,
    )
    completion = completion.model_copy(
        update={"completion_sha256": document_digest(completion, exclude="completion_sha256")}
    )
    write_json_new(set_path / "completion.json", completion)
    return set_path, manifest, completion


def _structure(
    manifest: PersonalRecoveryManifest, target: ResourceIdentity, revision: str
) -> PersonalStructureSequenceComparison:
    comparison = PersonalStructureSequenceComparison(
        comparison_version="t18p.structure-sequence-comparison@2",
        schema_revision=cast(Any, revision),
        source_manifest_sha256=manifest.manifest_sha256,
        structure_file_sha256=manifest.structure_sha256,
        sequences_file_sha256=manifest.sequences_sha256,
        source_resource_incarnation=manifest.source.resource.incarnation,
        target_resource_incarnation=target.incarnation,
        target_database_oid=target.database.oid,
        target_cluster_system_identifier=target.cluster.system_identifier,
        structure_sha256="a" * 64,
        sequence_sha256="b" * 64,
        structure_relation_count=1,
        structure_constraint_count=1,
        structure_index_count=1,
        structure_trigger_count=0,
        sequence_count=1,
        sequence_definition_count=1,
        sequence_names=("public.runs_sequence",),
        coverage=PersonalStructureSequenceCoverage(
            scope="STRUCTURE_AND_SEQUENCE_EXACT",
            structure="EXACT_FULL_INVENTORY",
            sequence_definitions="EXACT_PARAMETERS_AND_OWNED_BY_DEPENDENCY",
            sequences="EXACT_LAST_VALUE_AND_IS_CALLED",
            next_allocation="NOT_VERIFIED_NO_NEXTVAL",
            permissions="NOT_COVERED",
            owner_rebuild="NOT_COVERED",
            authority="NOT_COVERED",
            complete_recovery_set=False,
        ),
        comparison_sha256="0" * 64,
    )
    return comparison.model_copy(
        update={"comparison_sha256": document_digest(comparison, exclude="comparison_sha256")}
    )


def _permissions(
    manifest: PersonalRecoveryManifest, target: ResourceIdentity, revision: str
) -> PersonalPermissionsComparison:
    comparison = PersonalPermissionsComparison(
        comparison_version="t18p.permissions-comparison@1",
        schema_revision=cast(Any, revision),
        source_manifest_sha256=manifest.manifest_sha256,
        permissions_file_sha256=manifest.roles_sha256,
        source_resource_incarnation=manifest.source.resource.incarnation,
        target_resource_incarnation=target.incarnation,
        target_database_oid=target.database.oid,
        target_cluster_system_identifier=target.cluster.system_identifier,
        permissions_sha256="c" * 64,
        database_count=1,
        schema_count=2,
        relation_count=3,
        routine_count=1,
        default_acl_count=1,
        coverage=PersonalPermissionsCoverage(
            scope="PERMISSIONS_EXACT",
            object_acls="EXACT_DATABASE_SCHEMA_RELATION_ROUTINE_DEFAULT_ACLS",
            legacy_acl_normalization="DISABLED_EXACT_RAW_ACL",
            cluster_roles_and_memberships="NOT_COVERED_SEPARATE_ROLE_CHECK",
            structure_and_sequences="NOT_COVERED",
            owner_rebuild="NOT_COVERED",
            authority="NOT_COVERED",
            complete_recovery_set=False,
        ),
        comparison_sha256="0" * 64,
    )
    return comparison.model_copy(
        update={"comparison_sha256": document_digest(comparison, exclude="comparison_sha256")}
    )


def _stable_content(
    manifest: PersonalRecoveryManifest, target: ResourceIdentity, revision: str
) -> PersonalStableContentComparison:
    comparison = PersonalStableContentComparison(
        comparison_version="t18p.stable-content-comparison@1",
        schema_revision=cast(Any, revision),
        source_manifest_sha256=manifest.manifest_sha256,
        content_file_sha256=manifest.content_sha256,
        source_resource_incarnation=manifest.source.resource.incarnation,
        target_resource_incarnation=target.incarnation,
        target_database_oid=target.database.oid,
        target_cluster_system_identifier=target.cluster.system_identifier,
        compared_table_count=1,
        compared_tables=("public.runs",),
        not_compared_tables=("platform.maintenance_gate",),
        compared_content_sha256="d" * 64,
        coverage=PersonalStableContentCoverage(
            scope="STABLE_TABLE_CONTENT_ONLY",
            structure="NOT_COVERED",
            permissions="NOT_COVERED",
            sequences="NOT_COVERED",
            owner_rebuild="NOT_COVERED",
            authority="NOT_COVERED",
            complete_recovery_set=False,
        ),
        comparison_sha256="0" * 64,
    )
    return comparison.model_copy(
        update={"comparison_sha256": document_digest(comparison, exclude="comparison_sha256")}
    )


def _maintenance_history(
    manifest: PersonalRecoveryManifest, target: ResourceIdentity, revision: str
) -> PersonalMaintenanceHistoryReadback:
    readback = PersonalMaintenanceHistoryReadback(
        readback_version="t18p.maintenance-history-readback@1",
        source_manifest_sha256=manifest.manifest_sha256,
        content_file_sha256=manifest.content_sha256,
        source_resource_incarnation=manifest.source.resource.incarnation,
        target_resource_incarnation=target.incarnation,
        source_event_count=2,
        target_event_count=2,
        appended_event_count=0,
        original_first_event_seq=1,
        original_last_event_seq=2,
        original_tail_event_hash="e" * 64,
        source_events_sha256="f" * 64,
        observed_original_sha256="f" * 64,
        coverage=PersonalMaintenanceHistoryCoverage(
            original_rows="EXACT_COUNT_AND_FULL_ROW_SHA256",
            original_event_sequence="EXACT_ORDERED_PREFIX",
            appended_sequence="COLLISION_AND_ORDER_CHECKED",
            appended_resource_incarnation="TARGET_ONLY",
            appended_hash_chain="ROW_DIGESTS_LINKED_TO_ORIGINAL_TAIL",
            appended_state_machine="NOT_VERIFIED",
            target_gate="NOT_COVERED",
            other_tables="NOT_COVERED",
            sequences="NOT_VERIFIED",
            complete_recovery_set=False,
        ),
        readback_sha256="0" * 64,
    )
    return readback.model_copy(
        update={"readback_sha256": document_digest(readback, exclude="readback_sha256")}
    )


def _owner_closure(
    manifest: PersonalRecoveryManifest, target: ResourceIdentity, revision: str
) -> PersonalOwnerClosureComparison:
    comparison = PersonalOwnerClosureComparison(
        comparison_version="t18p.owner-closure-comparison@1",
        schema_revision=cast(Any, revision),
        source_manifest_sha256=manifest.manifest_sha256,
        expectation_sha256="1" * 64,
        target_resource_incarnation=target.incarnation,
        target_database_oid=target.database.oid,
        target_cluster_system_identifier=target.cluster.system_identifier,
        target_cas_file_identity="100:9",
        target_cas_object_count=1,
        target_cas_total_bytes=32,
        target_cas_inventory_sha256="2" * 64,
        target_sql_closure_sha256="3" * 64,
        learning_owner_origins_sha256="4" * 64,
        owner_evidence_segments={},
        matched_segment_names=(),
        comparison_sha256="0" * 64,
    )
    return comparison.model_copy(
        update={"comparison_sha256": document_digest(comparison, exclude="comparison_sha256")}
    )


_BUILDERS = {
    "structure_sequence": _structure,
    "permissions": _permissions,
    "stable_content": _stable_content,
    "maintenance_history": _maintenance_history,
    "owner_closure": _owner_closure,
}
_FUNCTIONS = {
    "structure_sequence": "_compare_personal_structure_sequences_on_target",
    "permissions": "_compare_personal_permissions_on_target",
    "stable_content": "_compare_personal_stable_content_on_target",
    "maintenance_history": "_read_personal_maintenance_history_on_target",
    "owner_closure": "_compare_personal_owner_closure_on_target",
}


def _install_components(
    monkeypatch: pytest.MonkeyPatch,
    manifest: PersonalRecoveryManifest,
    target: ResourceIdentity,
    revision: str,
    *,
    fail: str | None = None,
    on_call: Any = None,
) -> list[tuple[str, Any, dict[str, Any]]]:
    calls: list[tuple[str, Any, dict[str, Any]]] = []

    def factory(name: str) -> Any:
        def run(connection: Any, **kwargs: Any) -> Any:
            calls.append((name, connection, kwargs))
            if on_call is not None:
                on_call(name)
            if fail == name:
                raise IntegrityFailure(f"injected {name} failure")
            return _BUILDERS[name](manifest, target, revision)

        return run

    for name in _COMPONENTS:
        monkeypatch.setattr(recovery_module, _FUNCTIONS[name], factory(name))
    return calls


class _TargetHarness:
    def __init__(
        self,
        target: ResourceIdentity,
        *,
        transaction: tuple[str, str] = ("on", "repeatable read"),
        transaction_drift_at: int | None = None,
        identity_drift_at: int | None = None,
    ) -> None:
        self.target = target
        self.transaction = transaction
        self.transaction_drift_at = transaction_drift_at
        self.identity_drift_at = identity_drift_at
        self.driver_calls: list[bool] = []
        self.transaction_calls = 0
        self.identity_calls = 0
        self.initial_transaction = LearningOwnerTransactionIdentity(
            backend_pid=42,
            virtual_transaction="3/27",
            current_role=_TARGET_ROLE,
            session_role=_TARGET_ROLE,
        )
        self.initial_identity = {
            "database": _DATABASE,
            "database_oid": _TARGET_OID,
            "role": _TARGET_ROLE,
            "system_identifier": _TARGET_SYSTEM_IDENTIFIER,
            "data_directory": target.cluster.data_directory,
            "host": "127.0.0.1",
            "port": 63372,
            "server_version_num": 180000,
        }

    def driver(self, connection: Any) -> Any:
        self.driver_calls.append(True)
        return object()

    def settings(self, driver: Any) -> tuple[str, str]:
        return self.transaction

    def transaction_identity(
        self, connection: Any, driver: Any
    ) -> LearningOwnerTransactionIdentity:
        self.transaction_calls += 1
        if (
            self.transaction_drift_at is not None
            and self.transaction_calls >= self.transaction_drift_at
        ):
            return LearningOwnerTransactionIdentity(
                backend_pid=42,
                virtual_transaction="3/99",
                current_role=_TARGET_ROLE,
                session_role=_TARGET_ROLE,
            )
        return self.initial_transaction

    def identity(
        self,
        driver: Any,
        *,
        expected: ResourceIdentity,
        expected_role: str,
        expected_database_oid: int,
    ) -> dict[str, Any]:
        self.identity_calls += 1
        if self.identity_drift_at is not None and self.identity_calls >= self.identity_drift_at:
            return {**self.initial_identity, "system_identifier": "99999"}
        return dict(self.initial_identity)


def _install_target(
    monkeypatch: pytest.MonkeyPatch,
    target: ResourceIdentity,
    **kwargs: Any,
) -> _TargetHarness:
    harness = _TargetHarness(target, **kwargs)
    monkeypatch.setattr(recovery_module, "_owner_mode_driver", harness.driver)
    monkeypatch.setattr(recovery_module, "_personal_target_transaction", harness.settings)
    monkeypatch.setattr(
        recovery_module, "_owner_capture_transaction_identity", harness.transaction_identity
    )
    monkeypatch.setattr(recovery_module, "_personal_target_identity", harness.identity)
    return harness


def _call(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    target: ResourceIdentity,
    *,
    source_resource: ResourceIdentity | None = None,
    expected_target_role: str = _TARGET_ROLE,
    timezone: str | None = None,
) -> PersonalTargetVerificationReceipt:
    return recovery_module._verify_personal_recovery_on_target(
        cast(Connection, object()),
        set_path=set_path,
        expected_manifest_sha256=manifest.manifest_sha256,
        source_resource=source_resource or manifest.source.resource,
        expected_revision=manifest.source.revision,
        target_resource=target,
        expected_target_role=expected_target_role,
        expected_target_database_oid=target.database.oid,
        expected_source_timezone=timezone,
    )


@pytest.mark.parametrize(
    ("revision", "timezone"),
    [(_REVISION_0025, None), (_REVISION_0026, "Asia/Shanghai")],
)
def test_unified_verification_runs_five_components_in_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revision: str,
    timezone: str | None,
) -> None:
    set_path, manifest, completion = _completed_set(tmp_path, revision)
    target = _target_resource()
    harness = _install_target(monkeypatch, target)
    calls = _install_components(monkeypatch, manifest, target, revision)

    receipt = _call(set_path, manifest, target, timezone=timezone)

    assert [name for name, _, _ in calls] == list(_COMPONENTS)
    assert len({id(connection) for _, connection, _ in calls}) == 1
    assert calls[-1][2]["expected_source_timezone"] == timezone
    assert harness.transaction_calls == 7
    assert harness.identity_calls == 7
    assert receipt.verification_version == "t18p.target-verification@1"
    assert receipt.schema_revision == revision
    assert receipt.set_id == manifest.set_id
    assert receipt.run_id == manifest.run_id
    assert receipt.source_manifest_sha256 == manifest.manifest_sha256
    assert (
        receipt.source_manifest_file_sha256
        == hashlib.sha256((set_path / "manifest.json").read_bytes()).hexdigest()
    )
    assert receipt.source_completion_sha256 == completion.completion_sha256
    assert receipt.source_resource_incarnation == manifest.source.resource.incarnation
    assert receipt.target_resource_incarnation == target.incarnation
    assert receipt.target_database_oid == _TARGET_OID
    assert receipt.target_cluster_system_identifier == _TARGET_SYSTEM_IDENTIFIER
    assert receipt.structure_sequence == _structure(manifest, target, revision)
    assert receipt.permissions == _permissions(manifest, target, revision)
    assert receipt.stable_content == _stable_content(manifest, target, revision)
    assert receipt.maintenance_history == _maintenance_history(manifest, target, revision)
    assert receipt.owner_closure == _owner_closure(manifest, target, revision)
    assert receipt.coverage == PersonalTargetVerificationCoverage(
        scope="CLOSED_TARGET_FIVE_COMPONENT_READBACK",
        source_set_completed=True,
        structure_and_sequences="EXACT_V2_PARAMETERS_OWNERSHIP_AND_STATE",
        permissions="EXACT_OBJECT_ACLS_RAW",
        stable_content="EXACT_NON_GATE_TABLES",
        retained_maintenance_history="EXACT_PREFIX_AND_HASH_CHAIN",
        owner_closure="EXACT_BOUNDED_OWNER_SEGMENTS",
        cluster_roles_and_memberships="NOT_COVERED_SEPARATE_ROLE_CHECK",
        next_allocation="NOT_VERIFIED_NO_NEXTVAL",
        new_generation_state_machine="NOT_VERIFIED",
        full_authority_directory="NOT_COVERED",
        p3="NOT_RUN",
    )
    assert receipt.verification_sha256 == document_digest(receipt, exclude="verification_sha256")


def test_incomplete_set_is_rejected_before_target_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    (set_path / "completion.json").unlink()
    target = _target_resource()
    harness = _install_target(monkeypatch, target)
    calls = _install_components(monkeypatch, manifest, target, _REVISION_0025)

    with pytest.raises(IncompleteSetError, match="completion marker is missing"):
        _call(set_path, manifest, target)

    assert harness.driver_calls == []
    assert harness.transaction_calls == 0
    assert harness.identity_calls == 0
    assert calls == []


@pytest.mark.parametrize("fail", _COMPONENTS)
def test_component_failure_stops_the_remaining_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: str
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    _install_target(monkeypatch, target)
    calls = _install_components(monkeypatch, manifest, target, _REVISION_0025, fail=fail)

    with pytest.raises(IntegrityFailure, match=f"injected {fail} failure"):
        _call(set_path, manifest, target)

    expected = list(_COMPONENTS[: _COMPONENTS.index(fail) + 1])
    assert [name for name, _, _ in calls] == expected


def test_transaction_identity_drift_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    _install_target(monkeypatch, target, transaction_drift_at=2)
    calls = _install_components(monkeypatch, manifest, target, _REVISION_0025)

    with pytest.raises(IntegrityFailure, match="transaction changed after structure/sequence"):
        _call(set_path, manifest, target)

    assert [name for name, _, _ in calls] == ["structure_sequence"]


def test_source_directory_identity_drift_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    _install_target(monkeypatch, target)
    calls = _install_components(monkeypatch, manifest, target, _REVISION_0025)
    identities: list[str] = []

    def changing_identity(path: Path) -> str:
        identities.append("1:1" if len(identities) < 1 else "2:2")
        return identities[-1]

    monkeypatch.setattr(recovery_module, "_directory_file_identity", changing_identity)

    with pytest.raises(IntegrityFailure, match="source RecoverySet identity changed"):
        _call(set_path, manifest, target)

    assert [name for name, _, _ in calls] == ["structure_sequence"]


def test_completion_marker_tamper_during_verification_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    _install_target(monkeypatch, target)

    def tamper(name: str) -> None:
        if name != "structure_sequence":
            return
        path = set_path / "completion.json"
        document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
        document["completion_sha256"] = "0" * 64
        path.write_bytes(canonical_bytes(document) + b"\n")

    _install_components(monkeypatch, manifest, target, _REVISION_0025, on_call=tamper)

    with pytest.raises(IntegrityFailure, match="completion marker digest mismatch"):
        _call(set_path, manifest, target)


def test_completion_marker_deletion_during_verification_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    _install_target(monkeypatch, target)

    def remove(name: str) -> None:
        if name == "structure_sequence":
            (set_path / "completion.json").unlink()

    _install_components(monkeypatch, manifest, target, _REVISION_0025, on_call=remove)

    with pytest.raises(IntegrityFailure, match="completion.json is missing"):
        _call(set_path, manifest, target)


def test_target_physical_identity_change_at_final_recheck_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    _install_target(monkeypatch, target, identity_drift_at=7)
    _install_components(monkeypatch, manifest, target, _REVISION_0025)

    with pytest.raises(IntegrityFailure, match="identity changed during verification"):
        _call(set_path, manifest, target)


def test_non_repeatable_read_transaction_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    _install_target(monkeypatch, target, transaction=("on", "read committed"))
    calls = _install_components(monkeypatch, manifest, target, _REVISION_0025)

    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _call(set_path, manifest, target)

    assert calls == []


def test_target_reader_role_cannot_be_application_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    harness = _install_target(monkeypatch, target)

    with pytest.raises(ContractError, match="cannot be the application role"):
        _call(set_path, manifest, target, expected_target_role="ts_test")

    assert harness.driver_calls == []


def test_same_source_resource_is_rejected_before_source_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    source = manifest.source.resource
    target = _target_reusing_source_cluster(source)
    harness = _install_target(monkeypatch, target)

    with pytest.raises(ContractError, match="cluster identity equals the source"):
        _call(set_path, manifest, target, source_resource=source)

    assert harness.driver_calls == []


def _gate(resource: ResourceIdentity, state: str = "CLOSED") -> GateSnapshot:
    return GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state=cast(Any, state),
        epoch=4,
        resource=resource,
        operation_id=None,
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


def test_closed_wrapper_rejects_non_closed_before_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target_resource()
    source = _readback._base_manifest(tmp_path, _REVISION_0025).source.resource
    entered: list[str] = []

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        entered.append("hold")
        yield

    @contextmanager
    def reader() -> Iterator[Any]:
        entered.append("reader")
        yield object()

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)

    with pytest.raises(ContractError, match="admitted CLOSED snapshot"):
        recovery_module._verify_closed_personal_recovery_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(target, "CLOSING"),
            reader,
            set_path=Path("C:/unused"),
            expected_manifest_sha256="0" * 64,
            source_resource=source,
            expected_revision=_REVISION_0025,
            expected_target_role=_TARGET_ROLE,
        )

    assert entered == []


def test_closed_wrapper_rejects_same_source_before_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _readback._base_manifest(tmp_path, _REVISION_0025).source.resource
    entered: list[str] = []

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        entered.append("hold")
        yield

    @contextmanager
    def reader() -> Iterator[Any]:
        entered.append("reader")
        yield object()

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)

    same_cluster = _target_reusing_source_cluster(source)
    with pytest.raises(ContractError, match="cluster identity equals the source"):
        recovery_module._verify_closed_personal_recovery_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(same_cluster),
            reader,
            set_path=Path("C:/unused"),
            expected_manifest_sha256="0" * 64,
            source_resource=source,
            expected_revision=_REVISION_0025,
            expected_target_role=_TARGET_ROLE,
        )

    assert entered == []


def test_closed_wrapper_nests_reader_strictly_before_hold_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    events: list[str] = []
    receipt = cast(PersonalTargetVerificationReceipt, object())

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        events.append("hold_enter")
        yield
        events.append("hold_exit")

    @contextmanager
    def reader() -> Iterator[Any]:
        events.append("reader_enter")
        yield object()
        events.append("reader_exit")

    def verify(connection: Any, **kwargs: Any) -> PersonalTargetVerificationReceipt:
        events.append("verify")
        assert kwargs["target_resource"] == target
        assert kwargs["expected_target_database_oid"] == target.database.oid
        return receipt

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    monkeypatch.setattr(recovery_module, "_verify_personal_recovery_on_target", verify)

    observed = recovery_module._verify_closed_personal_recovery_target(
        cast(Any, object()),
        cast(Any, object()),
        "d" * 64,
        _gate(target),
        reader,
        set_path=tmp_path / "unused",
        expected_manifest_sha256=manifest.manifest_sha256,
        source_resource=manifest.source.resource,
        expected_revision=_REVISION_0025,
        expected_target_role=_TARGET_ROLE,
    )

    assert observed is receipt
    assert events == ["hold_enter", "reader_enter", "verify", "reader_exit", "hold_exit"]


def _valid_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> PersonalTargetVerificationReceipt:
    set_path, manifest, _ = _completed_set(tmp_path, _REVISION_0025)
    target = _target_resource()
    _install_target(monkeypatch, target)
    _install_components(monkeypatch, manifest, target, _REVISION_0025)
    return _call(set_path, manifest, target)


@pytest.mark.parametrize(
    ("component", "field", "value"),
    [
        ("structure_sequence", "schema_revision", "0026_scheduler"),
        ("permissions", "source_manifest_sha256", "0" * 64),
        ("stable_content", "target_resource_incarnation", str(uuid4())),
        ("owner_closure", "target_database_oid", _TARGET_OID + 1),
        ("structure_sequence", "target_cluster_system_identifier", "99999"),
        ("maintenance_history", "source_resource_incarnation", str(uuid4())),
        ("owner_closure", "schema_revision", "0026_scheduler"),
        ("owner_closure", "source_manifest_sha256", "0" * 64),
        ("maintenance_history", "target_resource_incarnation", str(uuid4())),
        ("stable_content", "source_manifest_sha256", "0" * 64),
    ],
)
def test_receipt_rejects_component_identity_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    component: str,
    field: str,
    value: Any,
) -> None:
    receipt = _valid_receipt(tmp_path, monkeypatch)
    document = receipt.model_dump(mode="python")
    document[component] = getattr(receipt, component).model_copy(update={field: value})

    with pytest.raises(ValidationError):
        PersonalTargetVerificationReceipt.model_validate(document)


@pytest.mark.parametrize(
    ("component", "field"),
    [
        ("structure_sequence", "comparison_sha256"),
        ("permissions", "comparison_sha256"),
        ("stable_content", "comparison_sha256"),
        ("maintenance_history", "readback_sha256"),
        ("owner_closure", "comparison_sha256"),
    ],
)
def test_receipt_rejects_component_self_digest_tamper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    component: str,
    field: str,
) -> None:
    receipt = _valid_receipt(tmp_path, monkeypatch)
    document = receipt.model_dump(mode="python")
    document[component] = getattr(receipt, component).model_copy(update={field: "0" * 64})

    with pytest.raises(ValidationError, match="self-digest does not match"):
        PersonalTargetVerificationReceipt.model_validate(document)


def test_receipt_rejects_equal_resource_incarnations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = _valid_receipt(tmp_path, monkeypatch)
    document = receipt.model_dump(mode="python")
    document["source_resource_incarnation"] = receipt.target_resource_incarnation
    for component in ("structure_sequence", "permissions", "stable_content", "maintenance_history"):
        document[component] = getattr(receipt, component).model_copy(
            update={"source_resource_incarnation": receipt.target_resource_incarnation}
        )

    with pytest.raises(ValidationError, match="incarnations must differ"):
        PersonalTargetVerificationReceipt.model_validate(document)
