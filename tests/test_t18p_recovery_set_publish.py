"""Offline publication tests for one complete personal RecoverySet."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest

from trading_system.platform import recovery as recovery_module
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
    PersonalSourceDocuments,
    _capture_closed_personal_source,
    _ClosedPersonalSourceCapture,
    _collect_closed_personal_source,
    _PersonalPublicationSpec,
    _PersonalSourceCapture,
    _publish_closed_personal_recovery_set,
    read_completed_personal_recovery_set,
    read_personal_owner_closure,
)
from trading_system.platform.recovery_contracts import (
    CLOSURE_MODE_LEARNING_V2,
    CLOSURE_MODE_LEGACY,
    PERSONAL_COMPLETION_VERSION,
    PERSONAL_PUBLICATION_VERSION,
    CASObject,
    ContractError,
    DatabaseArtifact,
    IncompleteSetError,
    IntegrityFailure,
    PersonalRecoveryCompletion,
    PersonalRecoveryPublication,
    canonical_bytes,
    canonical_digest,
    document_digest,
    load_personal_completion,
    write_json_new,
)

_REVISION_0025 = "0025_learning_review"
_REVISION_0026 = "0026_scheduler"
_READER_ROLE = "t18p_test_archive_reader"
_CLOSED_AT = datetime(2026, 12, 6, 0, 0, 0, tzinfo=UTC)

_STRUCTURE_SECTIONS = (
    "schemas",
    "relations",
    "columns",
    "constraints",
    "indexes",
    "triggers",
    "routines",
    "views",
    "types",
    "sequence_definitions",
)


def _gate(tmp_path: Path, *, revision: str) -> GateSnapshot:
    source_root = tmp_path / "source"
    cluster = source_root / "cluster"
    cas = source_root / "storage" / "objects"
    cluster.mkdir(parents=True)
    cas.mkdir(parents=True)
    nonce = str(uuid4())
    identity = cas.stat()
    return GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state="CLOSED",
        epoch=3,
        resource=ResourceIdentity(
            environment="TEST",
            incarnation=nonce,
            database=DatabaseIdentity(name="ai_investment_test", oid=7, app_role="ts_test"),
            cluster=ClusterIdentity(
                system_identifier="7000000001",
                data_directory=str(cluster),
                host="127.0.0.1",
                port=63371,
            ),
            cas=CASIdentity(
                root=str(cas),
                file_identity=f"{identity.st_dev}:{identity.st_ino}",
                nonce=nonce,
            ),
        ),
        operation_id=str(uuid4()),
        from_release_hash=None,
        to_release_hash="b" * 64,
        last_verified_hash="c" * 64,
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


def _staging(tmp_path: Path) -> tuple[Path, str]:
    staging = tmp_path / "set"
    staging.mkdir()
    info = staging.stat()
    return staging, f"{info.st_dev}:{info.st_ino}"


def _closed_event(gate: GateSnapshot) -> dict[str, Any]:
    return {
        "event_seq": 1,
        "result": "APPLIED",
        "event_kind": "STATE_TRANSITION",
        "from_state": "CLOSING",
        "to_state": "CLOSED",
        "expected_epoch": gate.epoch - 1,
        "actual_epoch": gate.epoch,
        "resource_key": gate.resource.incarnation,
        "operation_key": gate.operation_id,
        "recorded_at": _CLOSED_AT,
        "event_hash": "e" * 64,
    }


class _Operator:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement: Any) -> None:
        self.statements.append(" ".join(str(statement).split()))


def _patch_hold(
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    *,
    gate: GateSnapshot,
    exit_error: BaseException | None,
    timestamps: list[datetime],
) -> SimpleNamespace:
    operator = _Operator()
    state: dict[str, Any] = {"gate": gate}

    def read_history(
        connection: Any, resource: ResourceIdentity
    ) -> tuple[GateSnapshot, list[dict[str, Any]]]:
        assert connection is operator
        assert resource == state["gate"].resource
        return cast(GateSnapshot, state["gate"]), [_closed_event(state["gate"])]

    remaining = list(timestamps)

    def clock(connection: Any, label: str) -> datetime:
        assert connection is operator
        events.append(f"clock:{label}")
        if not remaining:
            raise AssertionError("unexpected publication clock read")
        return remaining.pop(0)

    @contextmanager
    def hold(engine: Any, files: Any, digest: str, expected: GateSnapshot) -> Iterator[_Operator]:
        state["gate"] = expected
        events.append("hold-open")
        try:
            yield operator
        finally:
            events.append("hold-close")
            if exit_error is not None:
                raise exit_error

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    monkeypatch.setattr(recovery_module, "_read_history", read_history)
    monkeypatch.setattr(recovery_module, "_operator_utc_timestamp", clock)
    return SimpleNamespace(operator=operator, remaining=remaining)


def _cas_object(root: Path, content: bytes) -> CASObject:
    digest = hashlib.sha256(content).hexdigest()
    key = f"sha256/{digest[:2]}/{digest}"
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return CASObject(key=key, sha256=digest, size=len(content))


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
            current_role=_READER_ROLE,
            session_role=_READER_ROLE,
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


def _owner_segments(
    revision: str, sql_sha256: str, inventory_sha256: str, timezone: str | None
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
        assert timezone is not None
        segments["scheduler_snapshot"] = recovery_module._owner_evidence_segment(
            "scheduler_snapshot",
            _scheduler_integrity(revision, timezone),
            verifier="verify_schedule_snapshot",
            expected_revision=revision,
            sql_closure_sha256=sql_sha256,
            source_cas_inventory_sha256=inventory_sha256,
        )
    return segments


def _documents() -> PersonalSourceDocuments:
    return PersonalSourceDocuments(
        schema={section: [] for section in _STRUCTURE_SECTIONS},
        content={},
        sequences={},
        permissions={
            "database": [{"database": "ai_investment_test", "owner": "ts_test", "acl": None}],
            "schemas": [],
            "relations": [],
            "routines": [],
            "default_acls": [],
        },
    )


def _setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    revision: str = _REVISION_0025,
    timezone: str | None = None,
    exit_error: BaseException | None = None,
    timestamps: list[datetime] | None = None,
) -> SimpleNamespace:
    source_root = tmp_path / "source"
    monkeypatch.setattr(contracts_module, "_PERSONAL_SOURCE_ROOT", PureWindowsPath(source_root))
    gate = _gate(tmp_path, revision=revision)
    staging, staging_identity = _staging(tmp_path)
    source = _cas_object(Path(gate.resource.cas.root), b"published-cas-object")
    sql_closure = _sql_closure((source,), revision)
    events: list[str] = []
    _patch_hold(
        monkeypatch,
        events,
        gate=gate,
        exit_error=exit_error,
        timestamps=timestamps
        or [
            _CLOSED_AT + timedelta(seconds=1),
            _CLOSED_AT + timedelta(seconds=2),
            _CLOSED_AT + timedelta(seconds=3),
            _CLOSED_AT + timedelta(seconds=4),
        ],
    )
    reader = SimpleNamespace(closed=False)
    owner_connection = SimpleNamespace(closed=False)
    transaction_identity = LearningOwnerTransactionIdentity(
        backend_pid=43,
        virtual_transaction="3/27",
        current_role=_READER_ROLE,
        session_role=_READER_ROLE,
    )

    @contextmanager
    def open_reader() -> Iterator[Any]:
        events.append("owner-reader-open")
        try:
            yield owner_connection
        finally:
            owner_connection.closed = True
            reader.closed = True
            events.append("owner-reader-close")

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        assert connection is reader
        dump = b"synthetic published personal dump"
        (staging / "db.dump").write_bytes(dump)
        return _PersonalSourceCapture(
            documents=_documents(),
            artifact=DatabaseArtifact(
                file="db.dump",
                format="custom",
                sha256=hashlib.sha256(dump).hexdigest(),
                size=len(dump),
            ),
        )

    def capture_closure(connection: Any, inventory: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        assert connection is reader
        return sql_closure

    def run_owner_segments(*args: Any, **kwargs: Any) -> dict[str, dict[str, Any]]:
        events.append("owner-segments")
        return _owner_segments(
            revision,
            cast(str, sql_closure["closure_sha256"]),
            canonical_digest([source.model_dump(mode="json")]),
            timezone,
        )

    original_write = write_json_new

    def tracked_write(path: Path, value: Any) -> str:
        events.append(f"write:{path.name}")
        return original_write(path, value)

    def tracked_quiescence(
        connection: Any, snapshot: Any, *, expected_barrier_transaction: str
    ) -> None:
        assert expected_barrier_transaction == "barrier-vxid-1"
        events.append("quiescence-recheck")

    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: reader)
    monkeypatch.setattr(
        recovery_module,
        "_collection_barrier_transaction",
        lambda connection, resource_incarnation: "barrier-vxid-1",
    )
    monkeypatch.setattr(recovery_module, "recheck_closed_collection_quiescence", tracked_quiescence)
    monkeypatch.setattr(
        recovery_module,
        "_capture_transaction_identity",
        lambda connection: (7, "3/27", _READER_ROLE, _READER_ROLE),
    )
    monkeypatch.setattr(
        recovery_module,
        "_owner_capture_transaction_identity",
        lambda connection, driver: transaction_identity,
    )
    monkeypatch.setattr(recovery_module, "_verify_personal_source_identity", lambda *args: None)
    monkeypatch.setattr(recovery_module, "_verify_personal_source_cluster", lambda *args: None)
    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    monkeypatch.setattr(recovery_module, "_learning_owner_readers", lambda cas: SimpleNamespace())
    monkeypatch.setattr(
        recovery_module,
        "verify_learning_owner_origins",
        lambda *args, **kwargs: LearningOwnerOriginIntegrity(revision, ()),
    )
    monkeypatch.setattr(recovery_module, "_run_owner_evidence_segments", run_owner_segments)
    monkeypatch.setattr(recovery_module, "write_json_new", tracked_write)

    spec = _PersonalPublicationSpec(
        set_id=str(uuid4()),
        run_id=str(uuid4()),
        code_commit="a" * 40,
        code_tree="b" * 40,
        migration_chain_sha256="c" * 64,
        authority_directory_version="t18p.authority-directory@1",
    )

    def run() -> PersonalRecoveryPublication:
        return _publish_closed_personal_recovery_set(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            open_reader,
            staging=staging,
            staging_file_identity=staging_identity,
            expected_reader_role=_READER_ROLE,
            expected_revision=revision,
            database_byte_limit=2048,
            cas_byte_limit=4096,
            binary="pg_dump",
            password="not-a-real-password",
            ca_file="ca.pem",
            certificate_file="cert.pem",
            private_key_file="key.pem",
            timeout=30,
            publish_spec=spec,
            source_admission_timezone=timezone,
        )

    return SimpleNamespace(
        gate=gate,
        staging=staging,
        staging_identity=staging_identity,
        source=source,
        spec=spec,
        events=events,
        reader=reader,
        owner_connection=owner_connection,
        run=run,
        open_reader=open_reader,
    )


def _read_completed(
    harness: SimpleNamespace, publication: PersonalRecoveryPublication
) -> tuple[Any, PersonalRecoveryCompletion]:
    return read_completed_personal_recovery_set(
        harness.staging,
        expected_manifest_sha256=publication.manifest.manifest_sha256,
        expected_resource=harness.gate.resource,
        expected_revision=publication.schema_revision,
    )


@pytest.mark.parametrize("revision", [_REVISION_0025, _REVISION_0026])
def test_complete_publication_is_readable_before_and_after_hold_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revision: str
) -> None:
    timezone = "Asia/Shanghai" if revision == _REVISION_0026 else None
    harness = _setup(tmp_path, monkeypatch, revision=revision, timezone=timezone)

    publication = harness.run()

    assert publication.publication_version == PERSONAL_PUBLICATION_VERSION
    assert publication.set_id == harness.spec.set_id
    assert publication.manifest.set_id == harness.spec.set_id
    assert publication.completion.completion_version == PERSONAL_COMPLETION_VERSION
    assert publication.completion.manifest_sha256 == publication.manifest.manifest_sha256
    assert publication.completion.manifest_file_sha256 == publication.manifest_file_sha256
    assert publication.completion.completed_at >= publication.manifest.created_at
    assert publication.coverage.model_dump() == {
        "scope": "CLOSED_SOURCE_RECOVERY_SET_PUBLISHED",
        "owner_closure_verified": True,
        "members_readback_verified": True,
        "completion_marker_published": True,
        "authority": "NOT_COVERED",
        "target_restore": "NOT_RUN",
        "owner_rebuild": "NOT_RUN",
        "p3": "NOT_RUN",
    }
    assert publication.publication_sha256 == document_digest(
        publication, exclude="publication_sha256"
    )
    manifest_index = harness.events.index("write:manifest.json")
    quiescence_index = harness.events.index("quiescence-recheck")
    completion_index = harness.events.index("write:completion.json")
    exit_index = harness.events.index("hold-close")
    assert harness.events.index("clock:manifest") < manifest_index
    assert harness.events.index("clock:manifest") < harness.events.index("clock:completion")
    assert manifest_index < quiescence_index < completion_index < exit_index
    assert (harness.staging / "manifest.json").is_file()
    assert (harness.staging / "completion.json").is_file()
    readback, completion = _read_completed(harness, publication)
    assert readback.manifest == publication.manifest
    assert completion == publication.completion
    owner = read_personal_owner_closure(
        harness.staging,
        expected_manifest_sha256=publication.manifest.manifest_sha256,
        expected_resource=harness.gate.resource,
        expected_revision=revision,
        expected_source_timezone=timezone,
    )
    assert owner.schema_revision == revision
    assert "write:completion.json" in harness.events[:exit_index]


def test_manifest_readback_failure_leaves_no_completion_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _setup(tmp_path, monkeypatch)

    def fail_permissions(*args: Any, **kwargs: Any) -> Any:
        raise IntegrityFailure("injected permissions readback failure")

    monkeypatch.setattr(recovery_module, "_read_personal_permissions", fail_permissions)
    with pytest.raises(IntegrityFailure, match="injected permissions"):
        harness.run()

    assert (harness.staging / "manifest.json").is_file()
    assert not (harness.staging / "completion.json").exists()
    with pytest.raises(IncompleteSetError, match="completion marker is missing"):
        read_completed_personal_recovery_set(
            harness.staging,
            expected_manifest_sha256=cast(
                str,
                json.loads((harness.staging / "manifest.json").read_text())["manifest_sha256"],
            ),
            expected_resource=harness.gate.resource,
            expected_revision=_REVISION_0025,
        )


@pytest.mark.parametrize(
    "name", ["db.dump", "db.dump.partial", "cas", "manifest.json", "completion.json"]
)
def test_existing_publication_target_is_rejected_before_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    harness = _setup(tmp_path, monkeypatch)
    target = harness.staging / name
    if name == "cas":
        target.mkdir()
    else:
        target.write_text("{}", encoding="utf-8")

    with pytest.raises(ContractError, match="already exists"):
        harness.run()

    assert "hold-open" not in harness.events
    assert harness.owner_connection.closed is False


def test_non_owner_and_legacy_publication_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _setup(tmp_path, monkeypatch)
    with pytest.raises(ContractError, match="requires explicit Owner mode"):
        _collect_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            harness.gate,
            harness.open_reader,
            staging=harness.staging,
            staging_file_identity=harness.staging_identity,
            expected_reader_role=_READER_ROLE,
            expected_revision=_REVISION_0025,
            database_byte_limit=2048,
            cas_byte_limit=4096,
            binary="pg_dump",
            password="not-a-real-password",
            ca_file="ca.pem",
            certificate_file="cert.pem",
            private_key_file="key.pem",
            timeout=30,
            closure_mode=CLOSURE_MODE_LEARNING_V2,
            publish_spec=harness.spec,
        )
    with pytest.raises(ContractError, match="Learning v2 closure"):
        _collect_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            harness.gate,
            None,
            staging=harness.staging,
            staging_file_identity=harness.staging_identity,
            expected_reader_role=_READER_ROLE,
            expected_revision=_REVISION_0025,
            database_byte_limit=2048,
            cas_byte_limit=4096,
            binary="pg_dump",
            password="not-a-real-password",
            ca_file="ca.pem",
            certificate_file="cert.pem",
            private_key_file="key.pem",
            timeout=30,
            closure_mode=CLOSURE_MODE_LEGACY,
            source_owner_reader=harness.open_reader,
            publish_spec=harness.spec,
        )
    assert "hold-open" not in harness.events


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("set_id", "not-a-uuid"),
        ("run_id", "not-a-uuid"),
        ("code_commit", "A" * 40),
        ("code_tree", "short"),
        ("migration_chain_sha256", "C" * 64),
        ("authority_directory_version", " "),
    ],
)
def test_publication_spec_rejects_invalid_fields(field: str, value: str) -> None:
    values: dict[str, str] = {
        "set_id": str(uuid4()),
        "run_id": str(uuid4()),
        "code_commit": "a" * 40,
        "code_tree": "b" * 40,
        "migration_chain_sha256": "c" * 64,
        "authority_directory_version": "t18p.authority-directory@1",
    }
    values[field] = value
    with pytest.raises(ContractError):
        _PersonalPublicationSpec(**values)


def test_manifest_creation_must_follow_coordination_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _setup(
        tmp_path,
        monkeypatch,
        timestamps=[
            _CLOSED_AT + timedelta(seconds=1),
            _CLOSED_AT + timedelta(seconds=5),
            _CLOSED_AT + timedelta(seconds=4),
            _CLOSED_AT + timedelta(seconds=6),
        ],
    )
    with pytest.raises(IntegrityFailure, match="manifest creation precedes"):
        harness.run()
    assert not (harness.staging / "manifest.json").exists()
    assert not (harness.staging / "completion.json").exists()


def test_completion_must_follow_manifest_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _setup(
        tmp_path,
        monkeypatch,
        timestamps=[
            _CLOSED_AT + timedelta(seconds=1),
            _CLOSED_AT + timedelta(seconds=2),
            _CLOSED_AT + timedelta(seconds=3),
            _CLOSED_AT + timedelta(seconds=2),
        ],
    )
    with pytest.raises(IntegrityFailure, match="completion precedes manifest creation"):
        harness.run()
    assert (harness.staging / "manifest.json").is_file()
    assert not (harness.staging / "completion.json").exists()


def test_quiescence_recheck_failure_aborts_before_completion_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _setup(tmp_path, monkeypatch)

    def fail_quiescence(*args: Any, **kwargs: Any) -> None:
        raise ValueError("Maintenance database identities or transactions are not drained")

    monkeypatch.setattr(recovery_module, "recheck_closed_collection_quiescence", fail_quiescence)
    with pytest.raises(ValueError, match="not drained"):
        harness.run()
    assert (harness.staging / "manifest.json").is_file()
    assert not (harness.staging / "completion.json").exists()


def test_real_recheck_closed_collection_quiescence_enforces_barrier_gate_and_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import maintenance_close as close_module

    harness = _setup(tmp_path, monkeypatch)
    gate = harness.gate
    executed: list[str] = []

    class _FakeOperatorConnection:
        def __init__(self, active: bool = True) -> None:
            self._active = active

        def in_transaction(self) -> bool:
            return self._active

        def execute(self, statement: Any) -> None:
            executed.append(str(statement))

    monkeypatch.setattr(close_module, "_collection_barrier_transaction", lambda c, r: "vxid-1")
    monkeypatch.setattr(close_module, "_read_operator", lambda c, e: gate)
    monkeypatch.setattr(close_module, "_verify_drained", lambda c, e: None)

    close_module.recheck_closed_collection_quiescence(
        cast(Any, _FakeOperatorConnection(active=True)),
        gate,
        expected_barrier_transaction="vxid-1",
    )
    assert any("pg_stat_clear_snapshot" in stmt for stmt in executed)

    with pytest.raises(ValueError, match="ended before recheck"):
        close_module.recheck_closed_collection_quiescence(
            cast(Any, _FakeOperatorConnection(active=False)),
            gate,
            expected_barrier_transaction="vxid-1",
        )
    with pytest.raises(ValueError, match="transaction changed"):
        close_module.recheck_closed_collection_quiescence(
            cast(Any, _FakeOperatorConnection(active=True)),
            gate,
            expected_barrier_transaction="vxid-other",
        )


def test_hold_exit_failure_returns_no_publication_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _setup(tmp_path, monkeypatch, exit_error=RuntimeError("commit failed"))
    with pytest.raises(RuntimeError, match="commit failed"):
        harness.run()
    assert "quiescence-recheck" in harness.events


def _rewrite_completion(path: Path, document: dict[str, Any]) -> None:
    completion = PersonalRecoveryCompletion.model_validate_json(canonical_bytes(document))
    completion = completion.model_copy(
        update={"completion_sha256": document_digest(completion, exclude="completion_sha256")}
    )
    path.write_bytes(canonical_bytes(completion.model_dump(mode="json")) + b"\n")


def _completed_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[SimpleNamespace, PersonalRecoveryPublication]:
    harness = _setup(tmp_path, monkeypatch)
    return harness, harness.run()


def test_completion_loader_rejects_missing_noncanonical_and_tampered_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, publication = _completed_set(tmp_path, monkeypatch)
    path = harness.staging / "completion.json"
    manifest = publication.manifest
    expected_file = publication.manifest_file_sha256

    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    tampered = dict(document)
    tampered["completion_sha256"] = "0" * 64
    path.write_bytes(canonical_bytes(tampered) + b"\n")
    with pytest.raises(IntegrityFailure, match="completion marker digest mismatch"):
        load_personal_completion(
            path, manifest=manifest, expected_manifest_file_sha256=expected_file
        )

    path.write_text(json.dumps(document, indent=1), encoding="utf-8")
    with pytest.raises(IntegrityFailure, match="not canonical"):
        load_personal_completion(
            path, manifest=manifest, expected_manifest_file_sha256=expected_file
        )

    canonical = canonical_bytes(document)
    path.write_bytes(canonical[:-1] + b',"set_id":"' + document["set_id"].encode() + b'"}')
    with pytest.raises(IntegrityFailure, match="not canonical"):
        load_personal_completion(
            path, manifest=manifest, expected_manifest_file_sha256=expected_file
        )

    path.unlink()
    with pytest.raises(IncompleteSetError, match="completion marker is missing"):
        load_personal_completion(
            path, manifest=manifest, expected_manifest_file_sha256=expected_file
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("manifest_sha256", "0" * 64),
        ("manifest_file_sha256", "0" * 64),
        ("set_id", str(uuid4())),
        ("run_id", str(uuid4())),
        ("operation_id", str(uuid4())),
        ("source_resource_incarnation", str(uuid4())),
        ("schema_revision", _REVISION_0026),
    ],
)
def test_completion_loader_rejects_wrong_bindings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: str
) -> None:
    harness, publication = _completed_set(tmp_path, monkeypatch)
    path = harness.staging / "completion.json"
    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    document[field] = value
    _rewrite_completion(path, document)
    with pytest.raises(IntegrityFailure):
        load_personal_completion(
            path,
            manifest=publication.manifest,
            expected_manifest_file_sha256=publication.manifest_file_sha256,
        )


def test_completion_loader_rejects_early_completion_and_bad_expected_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, publication = _completed_set(tmp_path, monkeypatch)
    path = harness.staging / "completion.json"
    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    document["completed_at"] = (publication.manifest.created_at - timedelta(seconds=1)).isoformat()
    _rewrite_completion(path, document)
    with pytest.raises(IntegrityFailure, match="precedes manifest creation"):
        load_personal_completion(
            path,
            manifest=publication.manifest,
            expected_manifest_file_sha256=publication.manifest_file_sha256,
        )
    with pytest.raises(ContractError, match="expected manifest file digest is invalid"):
        load_personal_completion(
            path,
            manifest=publication.manifest,
            expected_manifest_file_sha256=cast(Any, 42),
        )


def test_completion_loader_rejects_a_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, publication = _completed_set(tmp_path, monkeypatch)
    path = harness.staging / "completion.json"
    target = tmp_path / "completion-target.json"
    path.replace(target)
    try:
        os.symlink(target, path)
    except OSError:
        if os.name != "nt":
            pytest.skip("link creation unavailable")
        path.unlink(missing_ok=True)
        real = tmp_path / "completion-junction-target"
        real.mkdir()
        created = subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(path), str(real)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode:
            pytest.skip("link creation unavailable")
    with pytest.raises(ContractError, match="links are forbidden|must not be a link"):
        load_personal_completion(
            path,
            manifest=publication.manifest,
            expected_manifest_file_sha256=publication.manifest_file_sha256,
        )

    if os.name == "nt":
        ancestor_link = tmp_path / "staging-junction"
        linked = subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(ancestor_link), str(harness.staging)],
            capture_output=True,
            text=True,
            check=False,
        )
        if linked.returncode == 0:
            with pytest.raises(ContractError, match="links are forbidden"):
                load_personal_completion(
                    ancestor_link / "completion.json",
                    manifest=publication.manifest,
                    expected_manifest_file_sha256=publication.manifest_file_sha256,
                )


def test_completed_readback_rejects_missing_or_tampered_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, publication = _completed_set(tmp_path, monkeypatch)
    readback, completion = _read_completed(harness, publication)
    assert readback.manifest.manifest_sha256 == publication.manifest.manifest_sha256
    assert completion == publication.completion

    path = harness.staging / "completion.json"
    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    document["completion_sha256"] = "0" * 64
    path.write_bytes(canonical_bytes(document) + b"\n")
    with pytest.raises(IntegrityFailure, match="completion marker digest mismatch"):
        _read_completed(harness, publication)

    path.unlink()
    with pytest.raises(IncompleteSetError, match="completion marker is missing"):
        _read_completed(harness, publication)


def test_staged_only_capture_remains_staged_and_is_not_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _setup(tmp_path, monkeypatch)

    result = _capture_closed_personal_source(
        cast(Any, object()),
        cast(Any, object()),
        "a" * 64,
        harness.gate,
        None,
        staging=harness.staging,
        staging_file_identity=harness.staging_identity,
        expected_reader_role=_READER_ROLE,
        expected_revision=_REVISION_0025,
        database_byte_limit=2048,
        cas_byte_limit=4096,
        binary="pg_dump",
        password="not-a-real-password",
        ca_file="ca.pem",
        certificate_file="cert.pem",
        private_key_file="key.pem",
        timeout=30,
        closure_mode=CLOSURE_MODE_LEARNING_V2,
        source_owner_reader=harness.open_reader,
    )
    assert isinstance(result, _ClosedPersonalSourceCapture)
    assert not (harness.staging / "manifest.json").exists()
    assert not (harness.staging / "completion.json").exists()
    with pytest.raises(IncompleteSetError, match="completion marker is missing"):
        read_completed_personal_recovery_set(
            harness.staging,
            expected_manifest_sha256="a" * 64,
            expected_resource=harness.gate.resource,
            expected_revision=_REVISION_0025,
        )
    assert set(result.inventories.__dict__) == {
        "schema_sha256",
        "content_sha256",
        "sequences_sha256",
        "permissions_sha256",
    }
    assert isinstance(cast(Mapping[str, Any], result.coordination.evidence.model_dump()), dict)


def test_publication_model_rejects_cross_field_mismatch_and_loader_rejects_bad_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import ValidationError

    harness, publication = _completed_set(tmp_path, monkeypatch)
    with pytest.raises(ValidationError, match="set_id must match"):
        PersonalRecoveryPublication.model_validate(
            {**publication.model_dump(mode="python"), "set_id": str(uuid4())}
        )
    with pytest.raises(ValidationError, match="manifest_file_sha256"):
        PersonalRecoveryPublication.model_validate(
            {**publication.model_dump(mode="python"), "manifest_file_sha256": "f" * 64}
        )
    with pytest.raises(ContractError, match="absolute Path"):
        load_personal_completion(
            Path("relative/completion.json"),
            manifest=publication.manifest,
            expected_manifest_file_sha256=publication.manifest_file_sha256,
        )
    with pytest.raises(IntegrityFailure, match="completion file digest changed"):
        load_personal_completion(
            harness.staging / "completion.json",
            manifest=publication.manifest,
            expected_manifest_file_sha256=publication.manifest_file_sha256,
            expected_completion_file_sha256="0" * 64,
        )
