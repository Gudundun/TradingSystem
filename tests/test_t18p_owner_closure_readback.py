"""Bounded offline Owner closure readback for one verified personal RecoverySet."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

import pytest

from trading_system.platform import recovery as recovery_module
from trading_system.platform import recovery_contracts as contracts_module
from trading_system.platform.maintenance_contracts import (
    CASIdentity,
    ClusterIdentity,
    DatabaseIdentity,
    ResourceIdentity,
)
from trading_system.platform.maintenance_recovery_checks import (
    SCHEDULE_EVENTS_REVISION,
    SCHEDULE_SNAPSHOT_BUNDLE,
    FrozenScheduleDefinitions,
    LearningOwnerOriginIntegrity,
    LearningOwnerTransactionIdentity,
    LearningPublicationIntegrity,
    MonitoringHistoryIntegrity,
    MonitoringMainHistoryIntegrity,
    ScheduleCompletedDispositions,
    ScheduleEventInventory,
    ScheduleEventSequence,
    ScheduleMainBindings,
    ScheduleSnapshotIntegrity,
    ScheduleTriggerBindings,
)
from trading_system.platform.recovery import (
    read_personal_owner_closure,
    read_personal_recovery_set,
)
from trading_system.platform.recovery_contracts import (
    CLOSURE_MODE_LEARNING_V2,
    PERSONAL_RECOVERY_PROFILE,
    PERSONAL_RECOVERY_SET_VERSION,
    CASInventory,
    CASObject,
    ContractError,
    DatabaseArtifact,
    IntegrityFailure,
    PersonalCoordinationEvidence,
    PersonalRecoveryManifest,
    PersonalRecoverySource,
    canonical_bytes,
    canonical_digest,
    document_digest,
    write_json_new,
)

_REVISION_0025 = "0025_learning_review"
_REVISION_0026 = SCHEDULE_EVENTS_REVISION


def _base_manifest(tmp_path: Path, revision: str) -> PersonalRecoveryManifest:
    now = datetime.now(UTC)
    source_root = contracts_module._PERSONAL_SOURCE_ROOT
    dump = tmp_path / "db.dump"
    dump.write_bytes(b"synthetic personal dump")
    object_bytes = b"synthetic personal CAS member"
    object_sha = hashlib.sha256(object_bytes).hexdigest()
    manifest = PersonalRecoveryManifest(
        recovery_set_version=PERSONAL_RECOVERY_SET_VERSION,
        profile=PERSONAL_RECOVERY_PROFILE,
        gate_contract="t18.personal-maintenance@2",
        set_id=str(uuid4()),
        run_id=str(uuid4()),
        created_at=now,
        source=PersonalRecoverySource(
            resource=ResourceIdentity(
                environment="TEST",
                incarnation=str(uuid4()),
                database=DatabaseIdentity(name="ai_investment_test", oid=1, app_role="ts_test"),
                cluster=ClusterIdentity(
                    system_identifier="12345",
                    data_directory=(source_root / "cluster").as_posix(),
                    host="127.0.0.1",
                    port=63371,
                ),
                cas=CASIdentity(
                    root=(source_root / "storage" / "objects").as_posix(),
                    file_identity="synthetic-cas",
                    nonce=str(uuid4()),
                ),
            ),
            state="CLOSED",
            epoch=4,
            operation_id=str(uuid4()),
            closed_at=now,
            code_commit="a" * 40,
            code_tree="b" * 40,
            revision=cast(Literal["0025_learning_review", "0026_scheduler"], revision),
            migration_chain_sha256="c" * 64,
        ),
        database=DatabaseArtifact(
            file="db.dump",
            format="custom",
            sha256=hashlib.sha256(dump.read_bytes()).hexdigest(),
            size=dump.stat().st_size,
        ),
        cas=CASInventory(
            object_count=1,
            total_bytes=len(object_bytes),
            inventory_sha256=canonical_digest(
                [
                    CASObject(
                        key=f"sha256/{object_sha[:2]}/{object_sha}",
                        sha256=object_sha,
                        size=len(object_bytes),
                    ).model_dump(mode="json")
                ]
            ),
            objects=[
                CASObject(
                    key=f"sha256/{object_sha[:2]}/{object_sha}",
                    sha256=object_sha,
                    size=len(object_bytes),
                )
            ],
        ),
        structure_sha256="d" * 64,
        content_sha256="e" * 64,
        roles_sha256="f" * 64,
        sequences_sha256="1" * 64,
        closure_sha256="2" * 64,
        authority_directory_version="t18p.authority-directory@1",
        coordination_evidence_sha256="3" * 64,
        manifest_sha256="0" * 64,
    )
    return manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )


def _scheduler_integrity(revision: str, timezone: str) -> ScheduleSnapshotIntegrity:
    history = MonitoringMainHistoryIntegrity(revision, ())
    completed = ScheduleCompletedDispositions(
        revision,
        (),
        ScheduleMainBindings(revision, ()),
        history.sha256,
        main_history=history,
    )
    return ScheduleSnapshotIntegrity(
        bundle_version=SCHEDULE_SNAPSHOT_BUNDLE,
        revision=revision,
        source_admission_timezone=timezone,
        transaction=LearningOwnerTransactionIdentity(
            backend_pid=43,
            virtual_transaction="3/27",
            current_role="ts_test",
            session_role="ts_test",
        ),
        events=ScheduleEventInventory(
            revision,
            ScheduleEventSequence(revision, 0, False, None, 1),
            FrozenScheduleDefinitions(revision, ()),
            (),
        ),
        triggers=ScheduleTriggerBindings(revision, ()),
        completed_dispositions=completed,
    )


def _sql_closure(objects: tuple[CASObject, ...], revision: str) -> dict[str, Any]:
    document: dict[str, Any] = {
        "references": [],
        "nested_references": [],
        "object_count": len(objects),
        "referenced_count": 0,
        "unreferenced_count": len(objects),
        "unreferenced": [item.key for item in objects],
        "cas_content": {
            "objects": 0,
            "typed_refs": 0,
            "typed_objects": 0,
            "content_sha256": canonical_digest({"skipped": True}),
        },
        "closure_mode": CLOSURE_MODE_LEARNING_V2,
        "schema_revision": revision,
        "coverage": {
            "scope": "SQL_CAS_REFERENCES_ONLY",
            "cas_origin_typed_chain": "NOT_COVERED",
            "owner_origin_segment": "REQUIRED_SEPARATELY",
            "complete_recovery_set": False,
        },
    }
    document["closure_sha256"] = canonical_digest(document)
    return document


def _owner_segments(
    revision: str, sql_sha256: str, inventory_sha256: str, timezone: str
) -> dict[str, dict[str, Any]]:
    values: dict[str, Any] = {
        "monitoring_history": MonitoringHistoryIntegrity(revision, (), (), ()),
        "monitoring_main_history": MonitoringMainHistoryIntegrity(revision, ()),
        "learning_publications": LearningPublicationIntegrity(revision, (), ()),
    }
    segments = {
        name: recovery_module._owner_evidence_segment(
            name,
            integrity,
            verifier=recovery_module._owner_evidence_verifier(name),
            expected_revision=revision,
            sql_closure_sha256=sql_sha256,
            source_cas_inventory_sha256=inventory_sha256,
        )
        for name, integrity in values.items()
    }
    if revision == _REVISION_0026:
        segments["scheduler_snapshot"] = recovery_module._owner_evidence_segment(
            "scheduler_snapshot",
            _scheduler_integrity(revision, timezone),
            verifier="verify_schedule_snapshot",
            expected_revision=revision,
            sql_closure_sha256=sql_sha256,
            source_cas_inventory_sha256=inventory_sha256,
        )
    return segments


def _closure_document(
    manifest: PersonalRecoveryManifest,
    set_path: Path,
    *,
    timezone: str,
) -> dict[str, Any]:
    revision = manifest.source.revision
    objects = tuple(manifest.cas.objects)
    sql_closure = _sql_closure(objects, revision)
    sql_sha256 = sql_closure["closure_sha256"]
    origins = recovery_module._learning_owner_origin_segment(
        LearningOwnerOriginIntegrity(revision, ()),
        expected_revision=revision,
        sql_closure_sha256=sql_sha256,
        source_cas_inventory_sha256=manifest.cas.inventory_sha256,
    )
    staged = recovery_module.MaintenanceCASCollection(
        identity=manifest.source.resource.cas,
        set_path=set_path,
        cas_path=set_path / "cas",
        objects=objects,
        total_bytes=manifest.cas.total_bytes,
        inventory_sha256=manifest.cas.inventory_sha256,
        source_file_identity=manifest.source.resource.cas.file_identity,
        target_file_identity="100:9",
    )
    document, _ = recovery_module._bind_learning_closure_to_staged_cas(
        sql_closure,
        expected_identity=manifest.source.resource.cas,
        expected_revision=revision,
        source_file_identity=manifest.source.resource.cas.file_identity,
        source_objects=objects,
        source_total=manifest.cas.total_bytes,
        source_inventory_sha256=manifest.cas.inventory_sha256,
        staged=staged,
        learning_owner_origins=origins,
        owner_evidence_segments=_owner_segments(
            revision, sql_sha256, manifest.cas.inventory_sha256, timezone
        ),
    )
    return document


def _build_set(
    tmp_path: Path, revision: str, *, timezone: str = "Asia/Shanghai"
) -> tuple[Path, PersonalRecoveryManifest]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    base = _base_manifest(tmp_path, revision)
    set_path = tmp_path / "set"
    set_path.mkdir()
    closed_at = base.created_at - timedelta(hours=1)
    coordination = PersonalCoordinationEvidence(
        coordination_version="t18p.coordination-evidence@1",
        resource=base.source.resource,
        state="CLOSED",
        epoch=base.source.epoch,
        operation_id=base.source.operation_id,
        closed_at=closed_at,
        started_at=closed_at + timedelta(minutes=1),
        ended_at=base.created_at - timedelta(minutes=1),
    )
    write_json_new(set_path / "coordination.json", coordination)
    coordination_sha256 = hashlib.sha256((set_path / "coordination.json").read_bytes()).hexdigest()
    dump_bytes = b"synthetic sealed db.dump"
    (set_path / "db.dump").write_bytes(dump_bytes)
    artifact_bytes = {
        "schema.json": b'{"synthetic":"schema"}',
        "content.json": b'{"synthetic":"content"}',
        "permissions.json": b'{"synthetic":"permissions"}',
        "sequences.json": b'{"synthetic":"sequences"}',
    }
    artifact_sha256 = {
        name: hashlib.sha256(data).hexdigest() for name, data in artifact_bytes.items()
    }
    for name, data in artifact_bytes.items():
        (set_path / name).write_bytes(data)
    cas_bytes = b"synthetic sealed CAS member"
    object_sha = hashlib.sha256(cas_bytes).hexdigest()
    object_key = f"sha256/{object_sha[:2]}/{object_sha}"
    object_path = set_path / "cas" / object_key
    object_path.parent.mkdir(parents=True)
    object_path.write_bytes(cas_bytes)
    cas_object = CASObject(key=object_key, sha256=object_sha, size=len(cas_bytes))
    manifest = base.model_copy(
        update={
            "source": base.source.model_copy(update={"closed_at": closed_at}),
            "database": DatabaseArtifact(
                file="db.dump",
                format="custom",
                sha256=hashlib.sha256(dump_bytes).hexdigest(),
                size=len(dump_bytes),
            ),
            "cas": CASInventory(
                object_count=1,
                total_bytes=len(cas_bytes),
                inventory_sha256=canonical_digest([cas_object.model_dump(mode="json")]),
                objects=[cas_object],
            ),
            "structure_sha256": artifact_sha256["schema.json"],
            "content_sha256": artifact_sha256["content.json"],
            "roles_sha256": artifact_sha256["permissions.json"],
            "sequences_sha256": artifact_sha256["sequences.json"],
            "closure_sha256": "2" * 64,
            "coordination_evidence_sha256": coordination_sha256,
            "manifest_sha256": "0" * 64,
        }
    )
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    document = _closure_document(manifest, set_path, timezone=timezone)
    write_json_new(set_path / "closure.json", document)
    closure_sha256 = hashlib.sha256((set_path / "closure.json").read_bytes()).hexdigest()
    manifest = manifest.model_copy(
        update={"closure_sha256": closure_sha256, "manifest_sha256": "0" * 64}
    )
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    write_json_new(set_path / "manifest.json", manifest)
    return set_path, manifest


def _read_set(set_path: Path, manifest: PersonalRecoveryManifest) -> Any:
    return read_personal_recovery_set(
        set_path,
        expected_manifest_sha256=manifest.manifest_sha256,
        expected_resource=manifest.source.resource,
        expected_revision=manifest.source.revision,
    )


def _read_closure(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    *,
    expected_source_timezone: str | None = None,
) -> Any:
    return read_personal_owner_closure(
        set_path,
        expected_manifest_sha256=manifest.manifest_sha256,
        expected_resource=manifest.source.resource,
        expected_revision=manifest.source.revision,
        expected_source_timezone=expected_source_timezone,
    )


def _reseal_closure(
    set_path: Path, manifest: PersonalRecoveryManifest, document: dict[str, Any]
) -> tuple[PersonalRecoveryManifest, dict[str, Any]]:
    document = dict(document)
    document["closure_sha256"] = canonical_digest(
        {key: value for key, value in document.items() if key != "closure_sha256"}
    )
    data = canonical_bytes(document) + b"\n"
    (set_path / "closure.json").write_bytes(data)
    resealed = manifest.model_copy(
        update={
            "closure_sha256": hashlib.sha256(data).hexdigest(),
            "manifest_sha256": "0" * 64,
        }
    )
    resealed = resealed.model_copy(
        update={"manifest_sha256": document_digest(resealed, exclude="manifest_sha256")}
    )
    (set_path / "manifest.json").write_bytes(
        canonical_bytes(resealed.model_dump(mode="json")) + b"\n"
    )
    return resealed, document


def _document(set_path: Path) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        json.loads((set_path / "closure.json").read_text(encoding="utf-8")),
    )


def test_owner_closure_readback_0025_returns_typed_digests(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0025)
    readback = _read_set(set_path, manifest)
    document = _document(set_path)

    expectation = _read_closure(set_path, manifest)

    assert readback.coordination_evidence.state == "CLOSED"
    assert expectation.schema_revision == _REVISION_0025
    assert expectation.source_manifest_sha256 == manifest.manifest_sha256
    assert expectation.closure_file_sha256 == manifest.closure_sha256
    assert expectation.closure_document_sha256 == document["closure_sha256"]
    assert expectation.sql_closure_sha256 == document["sql_closure_sha256"]
    assert expectation.staged_cas_inventory_sha256 == manifest.cas.inventory_sha256
    assert expectation.object_count == manifest.cas.object_count
    assert (
        expectation.learning_owner_origins_sha256
        == document["learning_owner_origins"]["owner_segment_sha256"]
    )
    assert tuple(expectation.owner_evidence_segments) == (
        "monitoring_history",
        "monitoring_main_history",
        "learning_publications",
    )
    for name, segment in expectation.owner_evidence_segments.items():
        assert segment.segment_type == name
        assert segment.segment_sha256 == document["owner_evidence_segments"][name]["segment_sha256"]
        assert (
            segment.evidence_segment_sha256
            == document["owner_evidence_segments"][name]["evidence_segment_sha256"]
        )
        assert segment.source_admission_timezone is None
    assert expectation.expectation_sha256 == document_digest(
        expectation, exclude="expectation_sha256"
    )


def test_owner_closure_readback_0026_matches_independent_timezone(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0026, timezone="Asia/Shanghai")
    expectation = _read_closure(set_path, manifest, expected_source_timezone="Asia/Shanghai")

    assert expectation.schema_revision == _REVISION_0026
    assert tuple(expectation.owner_evidence_segments) == (
        "monitoring_history",
        "monitoring_main_history",
        "learning_publications",
        "scheduler_snapshot",
    )
    scheduler = expectation.owner_evidence_segments["scheduler_snapshot"]
    assert scheduler.source_admission_timezone == "Asia/Shanghai"
    assert scheduler.verifier == "verify_schedule_snapshot"
    with pytest.raises(ContractError, match="requires the expected source admission timezone"):
        _read_closure(set_path, manifest)
    with pytest.raises(IntegrityFailure, match="differs from the independent expectation"):
        _read_closure(set_path, manifest, expected_source_timezone="UTC")


def test_owner_closure_readback_binds_the_same_single_raw_read(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0025)
    readback = _read_set(set_path, manifest)
    path = readback.artifact_paths["closure.json"]
    path.write_bytes(path.read_bytes().replace(b'"0025_learning_review"', b'"0026_scheduler"', 1))

    with pytest.raises(IntegrityFailure, match="does not match the manifest"):
        _read_closure(set_path, manifest)


def test_owner_closure_readback_rejects_noncanonical_and_legacy_shapes(
    tmp_path: Path,
) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0025)
    path = set_path / "closure.json"
    path.write_text(json.dumps(_document(set_path), indent=1), encoding="utf-8")
    raw = path.read_bytes()
    manifest = manifest.model_copy(
        update={
            "closure_sha256": hashlib.sha256(raw).hexdigest(),
            "manifest_sha256": "0" * 64,
        }
    )
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    (set_path / "manifest.json").write_bytes(
        canonical_bytes(manifest.model_dump(mode="json")) + b"\n"
    )

    with pytest.raises(IntegrityFailure, match="not canonical"):
        _read_closure(set_path, manifest)

    legacy_set, legacy_manifest = _build_set(tmp_path / "legacy", _REVISION_0025)
    (legacy_set / "closure.json").write_bytes(b'{"synthetic":"closure"}')
    raw = (legacy_set / "closure.json").read_bytes()
    legacy_manifest = legacy_manifest.model_copy(
        update={
            "closure_sha256": hashlib.sha256(raw).hexdigest(),
            "manifest_sha256": "0" * 64,
        }
    )
    legacy_manifest = legacy_manifest.model_copy(
        update={"manifest_sha256": document_digest(legacy_manifest, exclude="manifest_sha256")}
    )
    (legacy_set / "manifest.json").write_bytes(
        canonical_bytes(legacy_manifest.model_dump(mode="json")) + b"\n"
    )

    assert _read_set(legacy_set, legacy_manifest).manifest == legacy_manifest
    with pytest.raises(IntegrityFailure, match="bounded Owner profile"):
        _read_closure(legacy_set, legacy_manifest)


def test_owner_closure_readback_rejects_wrong_segment_set_or_derived_digest(
    tmp_path: Path,
) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0026)
    document = _document(set_path)
    document["owner_evidence_segments"].pop("scheduler_snapshot")
    manifest, document = _reseal_closure(set_path, manifest, document)
    with pytest.raises(IntegrityFailure, match="segment set does not match"):
        _read_closure(set_path, manifest, expected_source_timezone="Asia/Shanghai")

    set_path, manifest = _build_set(tmp_path / "derived", _REVISION_0025)
    document = _document(set_path)
    document["owner_evidence_segments"]["monitoring_history"]["coverage"]["tampered"] = "x"
    manifest, _ = _reseal_closure(set_path, manifest, document)
    with pytest.raises(IntegrityFailure, match="does not bind the staged CAS"):
        _read_closure(set_path, manifest)


def test_owner_closure_readback_rejects_staged_inventory_or_sql_binding(
    tmp_path: Path,
) -> None:
    set_path, manifest = _build_set(tmp_path / "staged", _REVISION_0025)
    document = _document(set_path)
    document["staged_cas_binding"]["staged"]["inventory_sha256"] = "0" * 64
    manifest, _ = _reseal_closure(set_path, manifest, document)
    with pytest.raises(IntegrityFailure, match="staged CAS inventory"):
        _read_closure(set_path, manifest)

    set_path, manifest = _build_set(tmp_path / "sql", _REVISION_0025)
    document = _document(set_path)
    wrong_digest = "0" * 64
    document["sql_closure_sha256"] = wrong_digest
    for segment in document["owner_evidence_segments"].values():
        segment["sql_closure_sha256"] = wrong_digest
        del segment["evidence_segment_sha256"]
        segment["evidence_segment_sha256"] = canonical_digest(segment)
    origins = document["learning_owner_origins"]
    origins["sql_closure_sha256"] = wrong_digest
    del origins["owner_segment_sha256"]
    origins["owner_segment_sha256"] = canonical_digest(origins)
    manifest, _ = _reseal_closure(set_path, manifest, document)
    with pytest.raises(IntegrityFailure, match="SQL digest does not match the SQL evidence"):
        _read_closure(set_path, manifest)


def test_owner_closure_readback_rejects_unbounded_coverage_without_echoing_values(
    tmp_path: Path,
) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0025)
    document = _document(set_path)
    document["owner_evidence_segments"]["monitoring_history"]["coverage"][
        "complete_recovery_set"
    ] = True
    sentinel = "postgresql://user:secret@example.invalid/db"
    document["owner_evidence_segments"]["monitoring_main_history"]["verifier"] = sentinel
    manifest, _ = _reseal_closure(set_path, manifest, document)

    with pytest.raises(IntegrityFailure) as caught:
        _read_closure(set_path, manifest)
    assert sentinel not in str(caught.value)
    assert "secret" not in str(caught.value)


def test_owner_closure_readback_requires_timezone_only_for_0026(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0025)
    with pytest.raises(ContractError, match="applies only to 0026"):
        _read_closure(set_path, manifest, expected_source_timezone="UTC")


@pytest.mark.parametrize("revision", [_REVISION_0025, _REVISION_0026])
def test_owner_closure_requires_the_horizon_origin_segment(tmp_path: Path, revision: str) -> None:
    timezone = "Asia/Shanghai" if revision == _REVISION_0026 else None
    set_path, manifest = _build_set(tmp_path, revision)
    document = _document(set_path)
    del document["learning_owner_origins"]
    del document["staged_cas_binding"]["coverage"]["learning_horizon_owner_segment"]
    manifest, _ = _reseal_closure(set_path, manifest, document)
    with pytest.raises(IntegrityFailure, match="bounded Owner profile"):
        _read_closure(set_path, manifest, expected_source_timezone=timezone)


def test_owner_closure_requires_the_independent_manifest_pin(tmp_path: Path) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0025)
    with pytest.raises(IntegrityFailure, match="manifest digest does not match"):
        read_personal_owner_closure(
            set_path,
            expected_manifest_sha256="0" * 64,
            expected_resource=manifest.source.resource,
            expected_revision=_REVISION_0025,
        )


def test_owner_closure_reads_its_fixed_member_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _build_set(tmp_path, _REVISION_0025)
    closure_path = set_path.resolve() / "closure.json"
    original_open = Path.open
    opened: list[Path] = []

    def track_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.name == "closure.json":
            opened.append(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track_open)

    _read_closure(set_path, manifest)

    assert opened == [closure_path]
