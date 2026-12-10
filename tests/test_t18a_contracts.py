"""T18-A RecoverySet v1 contract, path, digest and OS-isolation unit evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any, Literal, cast
from uuid import uuid4

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from pydantic import ValidationError
from sqlalchemy.pool import NullPool

from trading_system.platform import recovery as recovery_module
from trading_system.platform import recovery_contracts as recovery_contracts_module
from trading_system.platform.cas import IntegrityError as CASIntegrityError
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_contracts import (
    GATE_CONTRACT,
    CASIdentity,
    ClusterIdentity,
    DatabaseIdentity,
    GateSnapshot,
    ResourceIdentity,
    RuntimeSession,
)
from trading_system.platform.maintenance_recovery_checks import (
    SCHEDULE_EVENTS_REVISION,
    SCHEDULE_SNAPSHOT_BUNDLE,
    FrozenScheduleDefinition,
    FrozenScheduleDefinitions,
    LearningOwnerOriginIntegrity,
    LearningOwnerOriginIntegrityError,
    LearningOwnerTransactionIdentity,
    LearningPublicationIntegrity,
    LearningPublicationIntegrityError,
    MonitoringHistoryIntegrity,
    MonitoringHistoryIntegrityError,
    MonitoringMainHistoryIntegrity,
    MonitoringMainHistoryIntegrityError,
    PublishedLearningResult,
    ScheduleCompletedDispositions,
    ScheduleEventInventory,
    ScheduleEventSequence,
    ScheduleMainBindings,
    ScheduleSnapshotIntegrity,
    ScheduleSnapshotIntegrityError,
    ScheduleTriggerBindings,
    VerifiedLearningOrigin,
    VerifiedMonitoringMainRecord,
    VerifiedMonitoringTrigger,
)
from trading_system.platform.recovery import (
    MaintenanceCASCollection,
    PersonalSourceDocuments,
    PersonalTargetObservation,
    PersonalTargetStorageObservation,
    _capture_closed_personal_source,
    _capture_personal_source_database,
    _ClosedPersonalSourceCapture,
    _PersonalSourceCapture,
    _pg_dump_launch_plan,
    _PgDumpEnvironment,
    _PgDumpLaunchPlan,
    _run_pg_dump_archive,
    backup,
    collect_locked_maintenance_cas,
    collect_personal_source_documents,
    isolate_cas,
    observe_personal_target,
    observe_personal_target_storage,
    provision_owner,
    read_personal_recovery_set,
    reference_closure,
    restore,
    restore_cas_isolation,
)
from trading_system.platform.recovery_contracts import (
    AUTHORIZED_RUNTIME_STOP_BYTES,
    CLOSURE_MODE_LEARNING_V2,
    PERSONAL_RECOVERY_PROFILE,
    PERSONAL_RECOVERY_SET_VERSION,
    PERSONAL_TARGET_CAS_ROOT,
    PERSONAL_TARGET_CREATION_RECEIPT_VERSION,
    PERSONAL_TARGET_INTENT_VERSION,
    PERSONAL_TARGET_PGDATA,
    PERSONAL_TARGET_PORT,
    PERSONAL_TARGET_ROOT,
    RECOVERY_SET_VERSION,
    RESTORE_RECEIPT_VERSION,
    CASInventory,
    CASObject,
    CompletionMarker,
    ContractError,
    CreationIntent,
    CreationReceipt,
    DatabaseArtifact,
    EnvironmentError,
    IntegrityFailure,
    IsolationFailure,
    PathError,
    PersonalCoordinationEvidence,
    PersonalRecoveryManifest,
    PersonalRecoverySource,
    PersonalTargetCreationIntent,
    PersonalTargetCreationReceipt,
    PersonalTargetPlan,
    RecoveryManifest,
    RestoreReceipt,
    SourceIdentity,
    StageRecord,
    ToolFailure,
    authorized_runtime_root,
    canonical_bytes,
    canonical_digest,
    cas_object_path,
    document_digest,
    load_completion,
    load_creation_intent,
    load_creation_receipt,
    load_manifest,
    load_personal_manifest,
    load_personal_target_creation_receipt,
    load_personal_target_intent,
    load_restore_receipt,
    new_personal_target_intent,
    personal_target_precreation,
    read_environment_file,
    validate_owner_environment,
    validate_personal_target_separation,
    validate_run_dir,
    write_json_new,
)

KEY = "sha256/ab/" + "ab" * 32


def _env_file(directory: Path, **overrides: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    storage = directory / "storage"
    storage.mkdir(exist_ok=True)
    values = {
        "TS_ENVIRONMENT": "TEST",
        "TS_DB_HOST": "127.0.0.1",
        "TS_DB_PORT": "63181",
        "TS_DB_PASSWORD": "synthetic-password",
        "TS_STORAGE_ROOT": str(storage),
    }
    values.update(overrides)
    path = directory / "test.env"
    path.write_text(
        "\n".join(f"{key}={value}" for key, value in values.items()) + "\n",
        encoding="utf-8",
    )
    return path


def test_authorized_root_requires_explicit_layout(tmp_path: Path) -> None:
    root = tmp_path / "t18a"
    root.mkdir()
    assert authorized_runtime_root({"RUNNER_TEMP": str(tmp_path)}, platform="posix") == root
    with pytest.raises(PathError):
        authorized_runtime_root({"RUNNER_TEMP": str(tmp_path / "missing")}, platform="posix")
    run = root / "runs" / str(uuid4())
    run.mkdir(parents=True)
    assert validate_run_dir(run, root) == run.resolve()
    with pytest.raises(PathError):
        validate_run_dir(root / "runs" / "not-a-uuid", root)
    with pytest.raises(PathError):
        validate_run_dir(root / "other" / str(uuid4()), root)


def test_provision_owner_requires_new_owner_and_pg18(tmp_path: Path) -> None:
    root = tmp_path / "t18a"
    (root / "runs").mkdir(parents=True)
    run = root / "runs" / str(uuid4())
    run.mkdir()
    environ = {"RUNNER_TEMP": str(tmp_path)}
    (run / "source").mkdir()
    with pytest.raises(ContractError):
        provision_owner(run, "source", None, pg_bin_path=tmp_path, environ=environ)
    with pytest.raises(ToolFailure):
        provision_owner(
            run,
            "target",
            str(uuid4()),
            pg_bin_path=tmp_path / "missing",
            environ=environ,
        )
    assert not (run / "control" / "creation-intents").exists()


def test_environment_contract(tmp_path: Path) -> None:
    owner = tmp_path / "source"
    path = _env_file(owner)
    values = read_environment_file(path)
    assert values["TS_ENVIRONMENT"] == "TEST"
    resolved, storage = validate_owner_environment(
        owner, fixed_port=None, expected_storage_parent=owner
    )
    assert resolved["TS_DB_PORT"] == "63181" and storage == owner / "storage"
    cases = [
        {"TS_ENVIRONMENT": "PROD"},
        {"TS_DB_HOST": "10.0.0.1"},
        {"TS_DB_PORT": "70000"},
        {"TS_STORAGE_ROOT": "relative"},
        {"TS_UNKNOWN": "x"},
    ]
    for overrides in cases:
        bad = _env_file(owner, **overrides)
        with pytest.raises(EnvironmentError):
            read_environment_file(bad)
    with pytest.raises(EnvironmentError):
        validate_owner_environment(owner, fixed_port=63182, expected_storage_parent=owner)
    duplicate = owner / "duplicate.env"
    duplicate.write_text(path.read_text(encoding="utf-8") + "TS_DB_PORT=1\n", encoding="utf-8")
    with pytest.raises(EnvironmentError):
        read_environment_file(duplicate)


def test_inventory_bound_local_cas_rejects_unknown_or_grown_objects(tmp_path: Path) -> None:
    store = LocalCAS(tmp_path)
    key = store.put_bytes(b"expected")
    other = store.put_bytes(b"outside inventory")
    reader = LocalCAS(tmp_path, read_sizes={key: len(b"expected")})
    assert reader.read(key) == b"expected"
    with pytest.raises(CASIntegrityError, match="outside the admitted read inventory"):
        reader.read(other)

    path = tmp_path / key
    path.chmod(0o600)
    path.write_bytes(b"expected with trailing bytes")
    with pytest.raises(CASIntegrityError, match="differs from the admitted read inventory"):
        reader.read(key)


def test_cas_key_and_path_containment(tmp_path: Path) -> None:
    root = tmp_path / "cas"
    root.mkdir()
    path = cas_object_path(root, KEY)
    assert path == root / KEY
    for bad in ("../../escape", "sha256/ab/" + "0" * 63, "sha256/zz/" + "a" * 64):
        with pytest.raises(ContractError):
            cas_object_path(root, bad)


def _maintenance_cas_source(
    tmp_path: Path, contents: tuple[bytes, ...] = (b"alpha", b"beta")
) -> tuple[Path, CASIdentity, list[CASObject]]:
    root = tmp_path / "source" / "objects"
    root.mkdir(parents=True)
    objects: list[CASObject] = []
    for content in contents:
        digest = hashlib.sha256(content).hexdigest()
        key = f"sha256/{digest[:2]}/{digest}"
        path = root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        objects.append(CASObject(key=key, sha256=digest, size=len(content)))
    objects.sort(key=lambda item: item.key)
    info = root.stat()
    identity = CASIdentity(
        root=str(root),
        file_identity=f"{info.st_dev}:{info.st_ino}",
        nonce=str(uuid4()),
    )
    return root, identity, objects


def test_locked_maintenance_cas_stages_exact_inventory(tmp_path: Path) -> None:
    root, identity, objects = _maintenance_cas_source(tmp_path)
    set_path = tmp_path / "set"
    set_path.mkdir()
    total = sum(item.size for item in objects)

    result = collect_locked_maintenance_cas(identity, set_path, byte_limit=total)

    assert result.cas_path == set_path / "cas"
    assert result.objects == tuple(objects)
    assert result.total_bytes == total
    assert result.inventory_sha256 == canonical_digest(
        [item.model_dump(mode="json") for item in objects]
    )
    for item in objects:
        assert (set_path / "cas" / item.key).read_bytes() == (root / item.key).read_bytes()
    with pytest.raises(ContractError, match="already exists"):
        collect_locked_maintenance_cas(identity, set_path, byte_limit=total)


def test_locked_maintenance_cas_rejects_extra_source_object(tmp_path: Path) -> None:
    root, identity, _ = _maintenance_cas_source(tmp_path)
    (root / "extra.bin").write_bytes(b"extra")
    set_path = tmp_path / "set"
    set_path.mkdir()

    with pytest.raises(IntegrityFailure, match="unknown object path"):
        collect_locked_maintenance_cas(identity, set_path, byte_limit=1_000_000)

    assert not (set_path / "cas").exists()


def test_locked_maintenance_cas_refuses_existing_target(tmp_path: Path) -> None:
    _root, identity, _ = _maintenance_cas_source(tmp_path)
    set_path = tmp_path / "set"
    set_path.mkdir()
    cas = set_path / "cas"
    cas.mkdir()
    marker = cas / "keep.bin"
    marker.write_bytes(b"keep")

    with pytest.raises(ContractError, match="already exists"):
        collect_locked_maintenance_cas(identity, set_path, byte_limit=1_000_000)

    assert marker.read_bytes() == b"keep"
    assert [path.name for path in cas.iterdir()] == ["keep.bin"]


def test_locked_maintenance_cas_rejects_overlapping_paths(tmp_path: Path) -> None:
    root, identity, _ = _maintenance_cas_source(tmp_path)
    staging = root / "staging"
    staging.mkdir()

    with pytest.raises(PathError, match="overlap"):
        collect_locked_maintenance_cas(identity, staging, byte_limit=1_000_000)

    assert not (staging / "cas").exists()


def test_locked_maintenance_cas_checks_byte_limit_before_writing(tmp_path: Path) -> None:
    _root, identity, objects = _maintenance_cas_source(tmp_path)
    set_path = tmp_path / "set"
    set_path.mkdir()
    total = sum(item.size for item in objects)

    with pytest.raises(ContractError, match="byte limit"):
        collect_locked_maintenance_cas(identity, set_path, byte_limit=total - 1)

    assert not (set_path / "cas").exists()


def test_locked_maintenance_cas_rejects_growth_without_exceeding_byte_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    root, identity, objects = _maintenance_cas_source(tmp_path)
    set_path = tmp_path / "set"
    set_path.mkdir()
    total = sum(item.size for item in objects)
    original = recovery_module._copy_cas

    def grow_then_copy(
        source_root: Path, destination: Path, copied: list[CASObject], *, bound_member_size: bool
    ) -> str:
        with (root / copied[0].key).open("ab") as stream:
            stream.write(b"x" * (total + 1))
        return original(source_root, destination, copied, bound_member_size=bound_member_size)

    monkeypatch.setattr(recovery_module, "_copy_cas", grow_then_copy)
    with pytest.raises(IntegrityFailure, match="grew beyond its inventoried size"):
        collect_locked_maintenance_cas(identity, set_path, byte_limit=total)

    files = [path for path in (set_path / "cas").rglob("*") if path.is_file()]
    assert files
    assert sum(path.stat().st_size for path in files) <= total


def test_locked_maintenance_cas_rejects_alias_of_source_ancestor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    _root, identity, _objects = _maintenance_cas_source(tmp_path)
    alias = tmp_path / "alias"
    staging = alias / "set"
    staging.mkdir(parents=True)
    original = recovery_module._directory_file_identity

    def file_identity(path: Path) -> str:
        return identity.file_identity if path == alias else original(path)

    monkeypatch.setattr(recovery_module, "_directory_file_identity", file_identity)
    with pytest.raises(PathError, match="physically overlap"):
        collect_locked_maintenance_cas(identity, staging, byte_limit=1_000_000)

    assert not (staging / "cas").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows extended paths")
def test_locked_maintenance_cas_rejects_extended_path_inside_source(tmp_path: Path) -> None:
    root, identity, _objects = _maintenance_cas_source(tmp_path)
    staging = root / "set"
    staging.mkdir()
    extended = Path("\\\\?\\" + str(staging))

    with pytest.raises(PathError, match="overlap"):
        collect_locked_maintenance_cas(identity, extended, byte_limit=1_000_000)

    assert not (staging / "cas").exists()


def test_locked_maintenance_cas_rechecks_staging_before_first_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    _root, identity, _objects = _maintenance_cas_source(tmp_path)
    staging = tmp_path / "set"
    staging.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    original = recovery_module._cas_inventory

    def inventory_then_replace(
        root: Path, *, strict: bool, byte_limit: int | None = None
    ) -> tuple[list[CASObject], int]:
        objects = original(root, strict=strict, byte_limit=byte_limit)
        staging.rename(tmp_path / "original-set")
        _make_directory_link(elsewhere, staging)
        return objects

    monkeypatch.setattr(recovery_module, "_cas_inventory", inventory_then_replace)
    try:
        with pytest.raises(PathError, match="links are forbidden"):
            collect_locked_maintenance_cas(identity, staging, byte_limit=1_000_000)
        assert not (elsewhere / "cas").exists()
    finally:
        if staging.is_junction():
            staging.rmdir()
        elif staging.is_symlink():
            staging.unlink()


def test_locked_maintenance_cas_retains_readback_failure_and_refuses_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    _root, identity, objects = _maintenance_cas_source(tmp_path)
    set_path = tmp_path / "set"
    set_path.mkdir()
    total = sum(item.size for item in objects)
    original = recovery_module._copy_cas

    def copy_then_corrupt(
        source_root: Path, destination: Path, copied: list[CASObject], *, bound_member_size: bool
    ) -> str:
        digest = original(source_root, destination, copied, bound_member_size=bound_member_size)
        victim = destination / copied[0].key
        os.chmod(victim, 0o600)
        victim.write_bytes(b"corrupt")
        return digest

    monkeypatch.setattr(recovery_module, "_copy_cas", copy_then_corrupt)
    with pytest.raises(IntegrityFailure, match="digest"):
        collect_locked_maintenance_cas(identity, set_path, byte_limit=total)

    assert (set_path / "cas").is_dir()
    with pytest.raises(ContractError, match="already exists"):
        collect_locked_maintenance_cas(identity, set_path, byte_limit=total)


def test_locked_maintenance_cas_rechecks_source_identity_after_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    root, identity, objects = _maintenance_cas_source(tmp_path)
    set_path = tmp_path / "set"
    set_path.mkdir()
    total = sum(item.size for item in objects)
    replacement = root.with_name("objects-replaced")
    original = recovery_module._copy_cas

    def copy_then_replace(
        source_root: Path, destination: Path, copied: list[CASObject], *, bound_member_size: bool
    ) -> str:
        digest = original(source_root, destination, copied, bound_member_size=bound_member_size)
        source_root.rename(replacement)
        source_root.mkdir()
        return digest

    monkeypatch.setattr(recovery_module, "_copy_cas", copy_then_replace)
    with pytest.raises(IntegrityFailure, match="identity changed"):
        collect_locked_maintenance_cas(identity, set_path, byte_limit=total)

    assert (set_path / "cas").is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_locked_maintenance_cas_rejects_junction_staging(tmp_path: Path) -> None:
    _root, identity, _ = _maintenance_cas_source(tmp_path)
    real = tmp_path / "real-set"
    real.mkdir()
    link = tmp_path / "linked-set"
    created = subprocess.run(
        ["cmd", "/d", "/c", "mklink", "/J", str(link), str(real)],
        capture_output=True,
        text=True,
        check=False,
    )
    if created.returncode:
        pytest.skip("junction creation unavailable")
    try:
        with pytest.raises(PathError, match="links are forbidden"):
            collect_locked_maintenance_cas(identity, link, byte_limit=1_000_000)
    finally:
        if link.is_junction():
            link.rmdir()


def test_budget_parameters_can_only_tighten_hard_limits(tmp_path: Path) -> None:
    from trading_system.platform.recovery_contracts import (
        AUTHORIZED_RUNTIME_STOP_BYTES,
        MAX_ROUND_BYTES,
        check_round_budget,
        check_runtime_budget,
    )

    assert AUTHORIZED_RUNTIME_STOP_BYTES == 16_641_252_898
    with pytest.raises(ContractError):
        check_runtime_budget(tmp_path, budget=AUTHORIZED_RUNTIME_STOP_BYTES + 1)
    with pytest.raises(ContractError):
        check_round_budget(1, budget=MAX_ROUND_BYTES + 1)
    check_round_budget(MAX_ROUND_BYTES)
    with pytest.raises(ContractError):
        check_round_budget(MAX_ROUND_BYTES + 1)


def _assert_budget_rejection(run: Path, operation: str, set_id: str, case_id: str | None) -> None:
    rejections = sorted((run / "evidence").rglob("rejection.json"))
    assert len(rejections) == 1
    data = json.loads(rejections[0].read_text(encoding="utf-8"))
    assert data["operation"] == operation
    assert data["run_id"] == run.name
    assert data["set_id"] == set_id
    assert data["case_id"] == case_id
    assert len(data["code_sha"]) == 40
    assert data["stage"] == "REJECTION"
    assert data["stage_exit_code"] == 1
    assert data["stage_error_category"] == "RECOVERY_CONTRACT_REJECTED"
    assert data["log_reference"] == "REJECTION.log"
    log = run / "evidence" / data["operation_id"] / "REJECTION.log"
    assert log.is_file()
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["event"] == "START"
    assert lines[-1]["event"] == "END"
    assert lines[-1]["exit_code"] == 1
    assert lines[-1]["error_category"] == "RECOVERY_CONTRACT_REJECTED"
    assert hashlib.sha256(log.read_bytes()).hexdigest() == data["stage_evidence_sha256"]


def test_budget_limit_rejection_is_audited() -> None:
    from tests import t18a_support as support

    set_id, case_id = str(uuid4()), str(uuid4())
    backup_run = support.new_run()
    with pytest.raises(ContractError):
        backup(
            backup_run,
            set_id,
            runtime_budget=AUTHORIZED_RUNTIME_STOP_BYTES + 1,
        )
    _assert_budget_rejection(backup_run, "BACKUP", set_id, None)
    restore_run = support.new_run()
    with pytest.raises(ContractError):
        restore(
            restore_run,
            set_id,
            case_id,
            runtime_budget=AUTHORIZED_RUNTIME_STOP_BYTES + 1,
        )
    _assert_budget_rejection(restore_run, "RESTORE", set_id, case_id)


def test_terminate_and_wait_does_not_kill_reused_token() -> None:
    from tests import t18a_support as support

    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        token = support.process_start_token(process.pid)
        assert token
        assert support.terminate_and_wait(process.pid, "python", "0") is True
        time.sleep(0.2)
        assert process.poll() is None
        assert support.terminate_and_wait(process.pid, "python", token) is True
        assert process.poll() is not None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)


def test_unknown_process_identity_does_not_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests import t18a_support as support

    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        monkeypatch.setattr(support, "process_identity", lambda pid: None)
        with pytest.raises(support.SupportError):
            support.terminate_and_wait(process.pid, "python", "1")
        assert process.poll() is None

        def fail(pid: int) -> object:
            raise RuntimeError("synthetic identity query failure")

        monkeypatch.setattr(support, "process_identity", fail)
        with pytest.raises(support.SupportError):
            support.terminate_and_wait(process.pid, "python", "1")
        assert process.poll() is None
        monkeypatch.undo()
        token = support.process_start_token(process.pid)
        assert token
        assert support.terminate_and_wait(process.pid, "python", token)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)


def test_worker_popen_cleanup_on_identity_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests import t18a_support as support
    from trading_system.platform import recovery as recovery_module

    run = support.new_run()
    operation_id = str(uuid4())
    evidence = run / "evidence" / operation_id
    evidence.mkdir(parents=True)
    pid_file = tmp_path / "child.pid"
    code = f"import os,time; open(r'{pid_file}','w').write(str(os.getpid())); time.sleep(30)"
    monkeypatch.setattr(recovery_module, "_await_test_lock", lambda *a, **k: None)

    def fail(pid: int) -> str:
        time.sleep(0.5)
        raise RuntimeError("synthetic identity query failure")

    monkeypatch.setattr(recovery_module, "_process_start_token", fail)
    with pytest.raises(RuntimeError, match="synthetic identity query failure"):
        recovery_module._run_tool_in_progress(  # noqa: SLF001
            [sys.executable, "-c", code],
            environment=os.environ,
            log_path=evidence / "pg_dump.log",
            passwords=(),
            read_only=False,
            application_name="t18a-pg-dump",
            fault="DURING_DUMP",
            boundary="DURING_DUMP",
            run_dir=run,
            operation_id=operation_id,
            exit_fn=lambda code: None,
            progress=lambda: None,
            sync_label="lock_wait",
        )
    assert pid_file.is_file()
    pid = int(pid_file.read_text(encoding="utf-8"))
    state = support.process_identity(pid)
    assert state == ("ABSENT", None, None)


def test_posix_process_identity_running_zombie_absent(tmp_path: Path) -> None:
    from tests import t18a_support as support

    proc_root = tmp_path / "proc"
    running = proc_root / "100"
    running.mkdir(parents=True)
    (running / "comm").write_text("python\n", encoding="utf-8")
    (running / "stat").write_text(
        "100 (python) R " + " ".join(["0"] * 18) + " 12345\n",
        encoding="utf-8",
    )
    assert support._posix_process_identity(  # noqa: SLF001
        100, proc_root
    ) == ("PRESENT", "python", "12345")

    zombie = proc_root / "101"
    zombie.mkdir()
    (zombie / "comm").write_text("python\n", encoding="utf-8")
    (zombie / "stat").write_text(
        "101 (python) Z " + " ".join(["0"] * 18) + " 12346\n",
        encoding="utf-8",
    )
    assert support._posix_process_identity(  # noqa: SLF001
        101, proc_root
    ) == ("EXITED", "python", "12346")

    assert support._posix_process_identity(  # noqa: SLF001
        999, proc_root
    ) == ("ABSENT", None, None)

    unreadable = proc_root / "102"
    (unreadable / "comm").mkdir(parents=True)
    (unreadable / "stat").write_text("102 (python) R", encoding="utf-8")
    assert (
        support._posix_process_identity(  # noqa: SLF001
            102, proc_root
        )
        is None
    )

    malformed = proc_root / "103"
    malformed.mkdir()
    (malformed / "comm").write_text("python\n", encoding="utf-8")
    (malformed / "stat").write_text("not-a-stat-line", encoding="utf-8")
    assert (
        support._posix_process_identity(  # noqa: SLF001
            103, proc_root
        )
        is None
    )


def test_terminate_and_wait_accepts_exited_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests import t18a_support as support

    states = iter(
        [
            ("PRESENT", "python", "12345"),
            ("EXITED", "python", "12345"),
        ]
    )
    monkeypatch.setattr(support, "process_identity", lambda pid: next(states))
    monkeypatch.setattr(support, "terminate_child", lambda *args: True)
    assert support.terminate_and_wait(1, "python", "12345") is True


@pytest.mark.skipif(os.name != "nt", reason="Windows CIM adapter")
def test_cim_error_does_not_become_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests import t18a_support as support

    def fake_result(stdout: str, stderr: str) -> Any:
        def run(args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, 0, stdout, stderr)

        return run

    monkeypatch.setattr(
        subprocess,
        "run",
        fake_result("ABSENT\n", "Get-CimInstance : access denied\n"),
    )
    assert support.process_identity(123) is None
    monkeypatch.setattr(
        subprocess,
        "run",
        fake_result("ERROR|CimException\n", ""),
    )
    assert support.process_identity(123) is None
    monkeypatch.setattr(
        subprocess,
        "run",
        fake_result("ABSENT\n", ""),
    )
    assert support.process_identity(123) == ("ABSENT", None, None)
    monkeypatch.setattr(
        subprocess,
        "run",
        fake_result("PRESENT|python.exe|639294396572037200\n", ""),
    )
    assert support.process_identity(123) == (
        "PRESENT",
        "python.exe",
        "639294396572037200",
    )


def test_restore_cas_closure_failure_is_staged(tmp_path: Path) -> None:
    from tests import t18a_support as support
    from trading_system.platform import recovery as recovery_module

    run = support.new_run()
    operation_id = str(uuid4())
    storage = tmp_path / "storage"
    objects = storage / "test" / "objects"
    bad = objects / "sha256" / "aa" / "not-a-digest"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"x")
    with pytest.raises(IntegrityFailure):
        recovery_module._stage_log(  # noqa: SLF001
            run,
            operation_id,
            "VERIFY_CAS_CLOSURE",
            lambda: recovery_module._verify_cas_closure_action(  # noqa: SLF001
                None, storage, {}, object()
            ),
            passwords=(),
        )
    log = run / "evidence" / operation_id / "VERIFY_CAS_CLOSURE.log"
    assert log.is_file()
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["stage"] == "VERIFY_CAS_CLOSURE"
    assert lines[0]["event"] == "START"
    assert lines[-1]["event"] == "END"
    assert lines[-1]["exit_code"] == 1
    assert lines[-1]["error_category"] == "RECOVERY_INTEGRITY_FAILED"
    assert not (run / "evidence" / operation_id / "REJECTION.log").exists()


def test_owned_child_identity_ignores_corrupt_marker(tmp_path: Path) -> None:
    from tests import t18a_support as support

    directory = tmp_path / "operation"
    directory.mkdir()
    valid = {
        "child_pid": 1234,
        "child_start_token": "639294396572037200",
        "tool": "pg_dump.exe",
    }
    (directory / "child-start.json").write_text(json.dumps(valid), encoding="utf-8")
    assert support.owned_child_identity({"summary": {"child_pid": "bad"}}, directory) == valid
    assert support.owned_child_identity(None, directory) == valid
    (directory / "child-start.json").write_text("not-json", encoding="utf-8")
    assert support.read_child_start(directory) is None
    assert support.owned_child_identity({"summary": {}}, directory) is None
    assert support.owned_child_identity({"summary": valid}, directory) == valid


def test_document_write_is_exclusive_and_digest_is_canonical(tmp_path: Path) -> None:
    path = tmp_path / "document.json"
    first = write_json_new(path, {"b": 2, "a": 1})
    assert first == hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ContractError):
        write_json_new(path, {"a": 1})
    assert canonical_digest({"a": 1, "b": 2}) == canonical_digest({"b": 2, "a": 1})


def _manifest(tmp_path: Path) -> RecoveryManifest:
    dump = tmp_path / "db.dump"
    dump.write_bytes(b"synthetic dump bytes")
    schema = tmp_path / "schema.json"
    write_json_new(schema, {"schemas": ["de"]})
    now = datetime.now(UTC)
    stage = StageRecord(
        name="IDENTITY",
        started_at=now,
        ended_at=now,
        exit_code=0,
        error_category=None,
        evidence_sha256="a" * 64,
        summary={"ok": True},
    )
    manifest = RecoveryManifest(
        recovery_set_version=RECOVERY_SET_VERSION,
        set_id=str(uuid4()),
        run_id=str(uuid4()),
        operation_id=str(uuid4()),
        created_at=now,
        code_sha="b" * 40,
        source=SourceIdentity(
            environment="TEST",
            database="ai_investment_test",
            db_user="ts_bootstrap_admin",
            server_version_num=180006,
            system_identifier="12345",
            data_directory=str(tmp_path / "cluster"),
            port=63181,
            revision="0023_fill_delivery",
            code_sha="b" * 40,
        ),
        database=DatabaseArtifact(
            file="db.dump",
            format="custom",
            sha256=hashlib.sha256(dump.read_bytes()).hexdigest(),
            size=dump.stat().st_size,
        ),
        cas=CASInventory(
            object_count=0,
            total_bytes=0,
            inventory_sha256=canonical_digest([]),
            objects=[],
        ),
        artifacts={"schema.json": hashlib.sha256(schema.read_bytes()).hexdigest()},
        schema_sha256="c" * 64,
        content_sha256="d" * 64,
        sequences_sha256="e" * 64,
        permissions_sha256="f" * 64,
        closure_sha256="1" * 64,
        owner_rebuild_sha256="2" * 64,
        reference_count=0,
        table_count=0,
        stages=[stage],
        manifest_sha256="0" * 64,
    )
    digest = document_digest(manifest, exclude="manifest_sha256")
    return manifest.model_copy(update={"manifest_sha256": digest})


def test_manifest_completion_and_receipt_bind_exactly(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    manifest_path = tmp_path / "manifest.json"
    write_json_new(manifest_path, manifest)
    loaded = load_manifest(manifest_path)
    assert loaded.manifest_sha256 == manifest.manifest_sha256
    completion = CompletionMarker(
        recovery_set_version=RECOVERY_SET_VERSION,
        set_id=manifest.set_id,
        operation_id=manifest.operation_id,
        manifest_sha256=manifest.manifest_sha256,
        completed_at=datetime.now(UTC),
        publish_stage=manifest.stages[0],
    )
    completion_path = tmp_path / "completion.json"
    write_json_new(completion_path, completion)
    assert load_completion(completion_path, loaded).manifest_sha256 == manifest.manifest_sha256
    receipt = RestoreReceipt(
        receipt_version=RESTORE_RECEIPT_VERSION,
        operation_id=str(uuid4()),
        set_id=manifest.set_id,
        case_id=str(uuid4()),
        run_id=manifest.run_id,
        restored_at=datetime.now(UTC),
        manifest_sha256=manifest.manifest_sha256,
        target=manifest.source,
        verification_sha256="3" * 64,
        cas_sha256="4" * 64,
        owner_rebuild_sha256="5" * 64,
        stages=manifest.stages,
        receipt_sha256="0" * 64,
    )
    receipt = receipt.model_copy(
        update={"receipt_sha256": document_digest(receipt, exclude="receipt_sha256")}
    )
    receipt_path = tmp_path / "receipt.json"
    write_json_new(receipt_path, receipt)
    assert load_restore_receipt(receipt_path, loaded, receipt.case_id).set_id == manifest.set_id
    with pytest.raises(IntegrityFailure):
        load_restore_receipt(receipt_path, loaded, str(uuid4()))
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    document["source"]["port"] = 1
    manifest_path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(IntegrityFailure):
        load_manifest(manifest_path)


def test_referenced_cas_content_missing_member_or_version_is_rejected(
    tmp_path: Path,
) -> None:
    import hashlib

    from trading_system.platform.recovery import validate_cas_contents

    root = tmp_path / "objects"
    data = b'{"method":"x","model":{"snapshot_ref":"missing"}}'
    digest = hashlib.sha256(data).hexdigest()
    key = f"sha256/{digest[:2]}/{digest}"
    path = root / key
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    inventory = {key: CASObject(key=key, sha256=digest, size=len(data))}
    references = [
        {
            "schema": "research",
            "table": "snapshots",
            "column": "content_key",
            "key": key,
            "member": "",
        }
    ]
    with pytest.raises(IntegrityFailure, match="members are incomplete"):
        validate_cas_contents(None, root, inventory, references)


def test_unknown_nested_cas_reference_is_rejected() -> None:
    from trading_system.platform.recovery import _collect_cas_json

    with pytest.raises(ContractError, match="unknown nested CAS reference member"):
        _collect_cas_json(
            {"unexpected_member": KEY},
            inventory={KEY: CASObject(key=KEY, sha256="ab" * 32, size=1)},
            typed_refs=[],
            nested_keys=[],
        )


def test_isolation_failure_aborts_and_restores_write_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    root = tmp_path / "objects"
    (root / KEY).parent.mkdir(parents=True)
    (root / KEY).write_bytes(b"x")

    def fail(_root: Path) -> dict[str, object]:
        raise IsolationFailure("synthetic probe failure")

    monkeypatch.setattr(recovery_module, "_isolation_probe", fail)
    with pytest.raises(IsolationFailure):
        recovery_module.isolate_cas(root)
    (root / "after-failure").write_bytes(b"z")


def test_posix_modes_include_the_cas_root(tmp_path: Path) -> None:
    from trading_system.platform.recovery import _posix_modes

    root = tmp_path / "objects"
    (root / KEY).parent.mkdir(parents=True)
    (root / KEY).write_bytes(b"x")
    modes = _posix_modes(root)
    assert "." in modes
    assert KEY in modes


@pytest.mark.skipif(os.name == "nt" and not hasattr(os, "geteuid"), reason="POSIX-only marker")
def test_cas_write_isolation_posix(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    (root / KEY).parent.mkdir(parents=True)
    (root / KEY).write_bytes(b"x")
    evidence = isolate_cas(root)
    try:
        with pytest.raises(PermissionError):
            (root / "new-object").write_bytes(b"y")
        with pytest.raises(PermissionError):
            with (root / KEY).open("ab"):
                pass
        assert (root / KEY).read_bytes() == b"x"
    finally:
        restore_cas_isolation(root, evidence)
    (root / "after").write_bytes(b"z")


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL evidence")
def test_cas_write_isolation_windows(tmp_path: Path) -> None:
    root = tmp_path / "objects"
    (root / KEY).parent.mkdir(parents=True)
    (root / KEY).write_bytes(b"x")
    evidence = isolate_cas(root)
    try:
        with pytest.raises(PermissionError):
            (root / "new-object").write_bytes(b"y")
        with pytest.raises(PermissionError):
            with (root / KEY).open("ab"):
                pass
        assert (root / KEY).read_bytes() == b"x"
    finally:
        restore_cas_isolation(root, evidence)
    (root / "after").write_bytes(b"z")


class _ClosureRows:
    def __init__(self, rows: Any = ()) -> None:
        self._rows = list(rows)

    def fetchall(self) -> list[Any]:
        return self._rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _ClosureConnection:
    """Read-only SQL stand-in for the exact queries reference_closure issues."""

    def __init__(
        self,
        *,
        revision: str = "0025_learning_review",
        registered: dict[str, list[tuple[Any, ...]]] | None = None,
        typed: dict[str, list[str]] | None = None,
        json_rows: dict[tuple[str, str], list[Any]] | None = None,
        text_columns: tuple[tuple[str, str, str], ...] = (),
        json_columns: tuple[tuple[str, str, str], ...] = (),
        stray: dict[tuple[str, str], list[str]] | None = None,
    ) -> None:
        self.revision = revision
        self.info = SimpleNamespace(transaction_status=TransactionStatus.INTRANS)
        self.snapshot_settings = ("repeatable read", "on")
        self.row_security_active = False
        self.hidden_learning_columns = False
        self.registered = registered or {}
        self.typed = typed or {}
        self.json_rows = json_rows or {}
        self.text_columns = text_columns
        self.json_columns = json_columns
        self.stray = stray or {}
        self.statements: list[str] = []

    def execute(self, statement: Any, params: Any = None) -> _ClosureRows:
        render = getattr(statement, "as_string", None)
        if render is not None:
            statement_text = render().replace('"', "")
        elif isinstance(statement, str):
            statement_text = statement
        else:
            statement_text = str(statement)
        statement_text = " ".join(statement_text.split())
        self.statements.append(statement_text)
        if "pg_catalog.current_setting" in statement_text:
            return _ClosureRows([self.snapshot_settings])
        if "pg_catalog.row_security_active" in statement_text:
            return _ClosureRows([(self.row_security_active,)])
        if "FROM public.alembic_version" in statement_text:
            return _ClosureRows([(self.revision,)])
        if "FROM information_schema.columns" in statement_text:
            if "'text','character varying','character'" in statement_text:
                return _ClosureRows(self.text_columns)
            if "'jsonb','json'" in statement_text:
                learning = (
                    ()
                    if self.hidden_learning_columns
                    else (("learning", "inputs", "command"), ("learning", "results", "content"))
                )
                return _ClosureRows(tuple(dict.fromkeys((*self.json_columns, *learning))))
            return _ClosureRows()
        if statement_text.startswith("SELECT to_regclass"):
            table = str(params[0])
            return _ClosureRows([(table if table in self.typed else None,)])
        selected, table = self._select_table(statement_text)
        if statement_text.startswith("SELECT DISTINCT"):
            selected = selected.removeprefix("DISTINCT ")
            return _ClosureRows([(value,) for value in self.stray.get((table, selected), ())])
        if selected == "id" and table in self.typed:
            return _ClosureRows([(value,) for value in self.typed[table]])
        if selected == "id":
            return _ClosureRows()
        if (table, selected) in self.json_rows:
            return _ClosureRows([(value,) for value in self.json_rows[(table, selected)]])
        if table in self.registered:
            return _ClosureRows(self.registered[table])
        return _ClosureRows()

    @staticmethod
    def _select_table(statement_text: str) -> tuple[str, str]:
        match = re.match(r"SELECT (.*?) FROM ([a-z_]+\.[a-z_]+)", statement_text)
        assert match is not None, statement_text
        return match.group(1), match.group(2)


def _learning_cas(root: Path, payload: dict[str, Any]) -> tuple[str, CASObject]:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    key = f"sha256/{digest[:2]}/{digest}"
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return key, CASObject(key=key, sha256=digest, size=len(raw))


def _learning_closure_fixture(
    tmp_path: Path,
) -> tuple[Path, dict[str, CASObject], _ClosureConnection]:
    root = tmp_path / "objects"
    predecessor = {
        "kind": "T22_HORIZON_ARTIFACT",
        "declared_at": "2026-11-01T00:00:00+00:00",
        "horizon": {"horizon_id": "h-1", "version": 1, "supersedes_key": None},
        "original_plan": {},
        "initial_state": {},
        "baseline_market": {},
        "timestamp_assurance": "LOCAL_TEST_CLOCK_ONLY",
    }
    predecessor_key, predecessor_object = _learning_cas(root, predecessor)
    horizon = {
        **predecessor,
        "horizon": {"horizon_id": "h-1", "version": 2, "supersedes_key": predecessor_key},
    }
    horizon_key, horizon_object = _learning_cas(root, horizon)
    command = {
        "kind": "DECLARE",
        "horizon": {"horizon_id": "h-1", "version": 2, "supersedes_key": predecessor_key},
    }
    body = {
        "declaration": horizon,
        "horizon_key": horizon_key,
        "predecessor_ref": {"object_id": "input-1", "version": "1"},
    }
    frozen = {
        "body": body,
        "command": command,
        "frozen_at": "2026-12-01T00:00:00+00:00",
    }
    frozen_key, frozen_object = _learning_cas(root, frozen)
    inventory = {
        predecessor_key: predecessor_object,
        horizon_key: horizon_object,
        frozen_key: frozen_object,
    }
    connection = _ClosureConnection(
        registered={
            "learning.inputs": [(frozen_key, frozen_object.sha256)],
            "learning.horizons": [(horizon_key,)],
        },
        typed={"learning.inputs": ["input-1"]},
        json_rows={
            ("learning.inputs", "command"): [command],
            ("learning.results", "content"): [
                {"body": body},
                {"kind": "REVIEW", "body": {"command": {"horizon_key": horizon_key}}},
            ],
        },
        text_columns=(
            ("learning", "inputs", "content_key"),
            ("learning", "horizons", "horizon_key"),
        ),
        json_columns=(
            ("learning", "inputs", "command"),
            ("learning", "results", "content"),
        ),
        stray={
            ("learning.inputs", "content_key"): [frozen_key],
            ("learning.horizons", "horizon_key"): [horizon_key],
        },
    )
    return root, inventory, connection


def test_legacy_closure_mode_does_not_expand_to_learning_columns() -> None:
    connection = _ClosureConnection(
        revision="0023_fill_delivery",
        text_columns=(("learning", "inputs", "content_key"),),
        stray={("learning.inputs", "content_key"): [KEY]},
    )
    with pytest.raises(ContractError, match="unregistered column"):
        reference_closure(connection, {})
    assert not any(
        item.startswith("SELECT learning.inputs.content_key") for item in connection.statements
    )


def test_legacy_closure_document_keeps_its_original_shape() -> None:
    connection = _ClosureConnection(revision="0023_fill_delivery")
    document = reference_closure(connection, {})
    assert set(document) == {
        "references",
        "nested_references",
        "object_count",
        "referenced_count",
        "unreferenced_count",
        "unreferenced",
        "cas_content",
        "closure_sha256",
    }
    assert not any("FROM public.alembic_version" in item for item in connection.statements)


@pytest.mark.parametrize("revision", ["0025_learning_review", "0026_scheduler"])
def test_learning_v2_closure_binds_exact_learning_cas_keys(tmp_path: Path, revision: str) -> None:
    _root, inventory, connection = _learning_closure_fixture(tmp_path)
    connection.revision = revision
    document = reference_closure(connection, inventory, closure_mode=CLOSURE_MODE_LEARNING_V2)
    assert document["closure_mode"] == CLOSURE_MODE_LEARNING_V2
    assert document["schema_revision"] == revision
    assert document["coverage"] == {
        "scope": "SQL_CAS_REFERENCES_ONLY",
        "cas_origin_typed_chain": "NOT_COVERED",
        "owner_origin_segment": "REQUIRED_SEPARATELY",
        "complete_recovery_set": False,
    }
    assert len(document["references"]) == 2
    assert any(row["member"] == "body.command.horizon_key" for row in document["nested_references"])
    assert document["unreferenced"] == []
    assert document["cas_content"]["objects"] == 0
    assert document["referenced_count"] == len(inventory)
    assert any("FROM public.alembic_version" in item for item in connection.statements)


def test_learning_v2_closure_rejects_an_unknown_revision() -> None:
    connection = _ClosureConnection(revision="0024_monitoring_reevaluation")
    with pytest.raises(ContractError, match="requires one 0025/0026 revision"):
        reference_closure(connection, {}, closure_mode=CLOSURE_MODE_LEARNING_V2)


def test_learning_v2_closure_rejects_an_unrelated_nested_scope() -> None:
    connection = _ClosureConnection(
        json_columns=(("governance", "snapshots", "content_key"),),
        json_rows={("governance.snapshots", "content_key"): [{"horizon_key": KEY}]},
    )
    with pytest.raises(ContractError, match="unknown nested CAS reference member"):
        reference_closure(connection, {}, closure_mode=CLOSURE_MODE_LEARNING_V2)


def test_learning_v2_closure_rejects_missing_object_and_wrong_companion(
    tmp_path: Path,
) -> None:
    _root, inventory, connection = _learning_closure_fixture(tmp_path)
    with pytest.raises(IntegrityFailure, match="registered CAS reference is missing"):
        reference_closure(connection, {}, closure_mode=CLOSURE_MODE_LEARNING_V2)
    frozen_key = connection.registered["learning.inputs"][0][0]
    connection.registered["learning.inputs"] = [(frozen_key, "0" * 64)]
    with pytest.raises(IntegrityFailure, match="companion hash mismatch"):
        reference_closure(connection, inventory, closure_mode=CLOSURE_MODE_LEARNING_V2)


def test_learning_v2_closure_requires_read_only_repeatable_read() -> None:
    connection = _ClosureConnection()
    connection.snapshot_settings = ("read committed", "on")
    with pytest.raises(ContractError, match="repeatable-read read-only"):
        reference_closure(connection, {}, closure_mode=CLOSURE_MODE_LEARNING_V2)
    connection.info.transaction_status = TransactionStatus.IDLE
    with pytest.raises(ContractError, match="active read-only snapshot"):
        reference_closure(connection, {}, closure_mode=CLOSURE_MODE_LEARNING_V2)


def test_learning_v2_closure_rejects_scanning_cas_originals(tmp_path: Path) -> None:
    connection = _ClosureConnection()
    with pytest.raises(ContractError, match="SQL references only"):
        reference_closure(connection, {}, tmp_path, closure_mode=CLOSURE_MODE_LEARNING_V2)
    assert not connection.statements


def test_learning_v2_closure_rejects_unregistered_path_inside_learning() -> None:
    connection = _ClosureConnection(
        json_columns=(("learning", "inputs", "command"),),
        json_rows={("learning.inputs", "command"): [{"unrelated": {"horizon_key": KEY}}]},
    )
    with pytest.raises(ContractError, match="unknown nested CAS reference member"):
        reference_closure(connection, {}, closure_mode=CLOSURE_MODE_LEARNING_V2)


def test_learning_v2_closure_rejects_rls_hidden_rows() -> None:
    connection = _ClosureConnection()
    connection.row_security_active = True
    with pytest.raises(ContractError, match="cannot observe all Learning rows"):
        reference_closure(connection, {}, closure_mode=CLOSURE_MODE_LEARNING_V2)


@pytest.mark.parametrize("malformed", ["garbage", None, [KEY]])
def test_learning_v2_closure_rejects_invalid_review_horizon_key(
    tmp_path: Path, malformed: object
) -> None:
    _, inventory, connection = _learning_closure_fixture(tmp_path)
    rows = connection.json_rows[("learning.results", "content")]
    rows[1]["body"]["command"]["horizon_key"] = malformed
    with pytest.raises(ContractError, match="registered nested CAS reference"):
        reference_closure(connection, inventory, closure_mode=CLOSURE_MODE_LEARNING_V2)


def test_learning_v2_closure_rejects_invisible_registered_json_column() -> None:
    connection = _ClosureConnection()
    connection.hidden_learning_columns = True
    with pytest.raises(ContractError, match="visible registered JSON columns"):
        reference_closure(connection, {}, closure_mode=CLOSURE_MODE_LEARNING_V2)


def test_learning_v2_closure_rejects_inconsistent_cas_inventory() -> None:
    item = CASObject(key=KEY, sha256="b" * 64, size=0)
    with pytest.raises(IntegrityFailure, match="key and digest disagree"):
        reference_closure(_ClosureConnection(), {KEY: item}, closure_mode=CLOSURE_MODE_LEARNING_V2)


def test_learning_v2_closure_rejects_an_unknown_mode() -> None:
    with pytest.raises(ContractError, match="unknown closure mode"):
        reference_closure(_ClosureConnection(), {}, closure_mode="0024")


class _PersonalSourceConnection:
    """Minimal psycopg stand-in for the collector's own statements."""

    def __init__(
        self,
        *,
        autocommit: bool = False,
        status: TransactionStatus = TransactionStatus.INTRANS,
        current_user: str = "t18p_observer",
        session_user: str | None = None,
        database: str = "ai_investment_test",
        host: str | None = "127.0.0.1",
        port: int | None = 63371,
        database_oid: int = 7,
        read_only: str = "on",
        isolation: str = "repeatable read",
        revisions: tuple[str, ...] = ("0025_learning_review",),
        apply_row_security: bool = True,
        unsupported_objects: bool = False,
        export_snapshot: str | BaseException = "00000003-0000001B-1",
        cluster_system_identifier: str = "7000000001",
        cluster_data_directory: str | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.autocommit = autocommit
        self.closed = False
        self.info = SimpleNamespace(transaction_status=status)
        self.current_user = current_user
        self.session_user = current_user if session_user is None else session_user
        self.database = database
        self.host = host
        self.port = port
        self.database_oid = database_oid
        self.read_only = read_only
        self.isolation = isolation
        self.revisions = revisions
        self.apply_row_security = apply_row_security
        self.unsupported_objects = unsupported_objects
        self.export_snapshot = export_snapshot
        self.cluster_system_identifier = cluster_system_identifier
        self.cluster_data_directory = cluster_data_directory
        self.events = [] if events is None else events
        self.lifecycle: list[str] = []
        self.virtual_transaction = "3/27"
        self.row_security = "on"
        self.statements: list[str] = []

    def execute(self, statement: Any) -> _ClosureRows:
        statement_text = " ".join(str(statement).split())
        self.statements.append(statement_text)
        if statement_text == "SELECT pg_catalog.pg_export_snapshot()":
            self.events.append("export")
            if isinstance(self.export_snapshot, BaseException):
                raise self.export_snapshot
            return _ClosureRows([(self.export_snapshot,)])
        if "platform.maintenance_cluster_identity_v2()" in statement_text:
            self.events.append("cluster")
            return _ClosureRows([(self.cluster_system_identifier, self.cluster_data_directory)])
        if "virtualtransaction" in statement_text:
            return _ClosureRows(
                [(43, self.virtual_transaction, self.current_user, self.session_user)]
            )
        if "current_setting('transaction_read_only')" in statement_text:
            return _ClosureRows([(self.read_only, self.isolation)])
        if statement_text == "SET LOCAL search_path = pg_catalog, pg_temp":
            return _ClosureRows()
        if statement_text.startswith("SET LOCAL row_security = off"):
            if self.apply_row_security:
                self.row_security = "off"
            return _ClosureRows()
        if "current_setting('row_security')" in statement_text:
            return _ClosureRows([(self.row_security,)])
        if "current_user, session_user" in statement_text:
            return _ClosureRows(
                [
                    (
                        self.current_user,
                        self.session_user,
                        self.database,
                        self.host,
                        self.port,
                        self.database_oid,
                    )
                ]
            )
        if "FROM public.alembic_version" in statement_text:
            assert self.row_security == "off"
            return _ClosureRows([(revision,) for revision in self.revisions])
        if "pg_catalog.pg_class AS relation" in statement_text:
            assert "relation.relkind IN ('m', 'f')" in statement_text
            assert "pg_catalog.pg_policy" in statement_text
            assert "attacl IS NOT NULL" in statement_text
            return _ClosureRows([(self.unsupported_objects,)])
        if statement_text.startswith("SET LOCAL "):
            return _ClosureRows()
        raise AssertionError(f"unexpected personal source SQL: {statement_text}")

    def begin(self) -> None:
        self.lifecycle.append("begin")

    def commit(self) -> None:
        self.lifecycle.append("commit")

    def rollback(self) -> None:
        self.lifecycle.append("rollback")

    def close(self) -> None:
        self.lifecycle.append("close")


_PERSONAL_INVENTORY_FUNCTIONS = {
    "schema": "schema_inventory",
    "content": "content_inventory",
    "sequences": "sequence_inventory",
    "permissions": "permission_inventory",
}


def _patch_personal_inventories(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[tuple[str, Any, dict[str, Any]]],
    *,
    error: Exception | None = None,
    events: list[str] | None = None,
) -> None:
    from trading_system.platform import recovery as recovery_module

    documents = {
        "schema": {"kind": "schema"},
        "content": {"kind": "content"},
        "sequences": {"kind": "sequences"},
        "permissions": {"kind": "permissions"},
    }

    def install(name: str) -> Any:
        def collect(connection: Any, **kwargs: Any) -> dict[str, Any]:
            calls.append((name, connection, kwargs))
            if events is not None:
                events.append(name)
            if name == "content" and error is not None:
                raise error
            return documents[name]

        return collect

    for name, function_name in _PERSONAL_INVENTORY_FUNCTIONS.items():
        monkeypatch.setattr(recovery_module, function_name, install(name))


def _collect_personal(
    connection: Any,
    *,
    role: str = "t18p_observer",
    database_oid: int = 7,
    revision: str = "0025_learning_review",
) -> PersonalSourceDocuments:
    return collect_personal_source_documents(
        connection,
        expected_role=role,
        expected_database_oid=database_oid,
        expected_revision=revision,
    )


def test_personal_source_documents_share_one_verified_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _PersonalSourceConnection()
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)

    documents = _collect_personal(connection)

    assert documents == PersonalSourceDocuments(
        schema={"kind": "schema"},
        content={"kind": "content"},
        sequences={"kind": "sequences"},
        permissions={"kind": "permissions"},
    )
    assert [name for name, _, _ in calls] == ["schema", "content", "sequences", "permissions"]
    assert all(shared is connection for _, shared, _ in calls)
    assert calls[0][2] == {
        "t18p_tls_overlay": True,
        "include_sequence_definitions": True,
    }
    assert all(kwargs == {} for _, _, kwargs in calls[1:3])
    assert calls[3][2] == {"normalize_legacy_database_acl": False}
    assert connection.statements[0].startswith(
        "SELECT pg_catalog.current_setting('transaction_read_only')"
    )
    set_local = connection.statements.index("SET LOCAL row_security = off")
    assert connection.statements[set_local - 1] == "SET LOCAL search_path = pg_catalog, pg_temp"
    assert (
        connection.statements[set_local + 1] == "SELECT pg_catalog.current_setting('row_security')"
    )
    assert connection.statements.index("SELECT version_num FROM public.alembic_version") > set_local
    assert connection.row_security == "off"
    assert connection.statements[-7:-1] == [
        "SET LOCAL TIME ZONE 'UTC'",
        "SET LOCAL DateStyle = 'ISO, YMD'",
        "SET LOCAL IntervalStyle = 'postgres'",
        "SET LOCAL extra_float_digits = 3",
        "SET LOCAL bytea_output = 'hex'",
        "SET LOCAL client_encoding = 'UTF8'",
    ]


def test_personal_source_documents_reject_unsupported_objects_before_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)

    with pytest.raises(ContractError, match="unsupported data relations or permissions"):
        _collect_personal(_PersonalSourceConnection(unsupported_objects=True))

    assert calls == []


def test_personal_permission_inventory_preserves_database_acl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trading_system.platform import recovery as recovery_module

    raw_acl = "{t18a_backup=c/ts_test,ts_test=CTc/ts_test}"

    def table_rows(_: object, query: str) -> list[dict[str, Any]]:
        return [{"acl": raw_acl}] if "FROM pg_database" in query else []

    monkeypatch.setattr(recovery_module, "_table_rows", table_rows)
    exact = recovery_module.permission_inventory(object(), normalize_legacy_database_acl=False)
    assert exact["database"] == [{"acl": raw_acl}]
    assert recovery_module.permission_inventory(object())["database"] == [
        {"acl": "{ts_test=CTc/ts_test}"}
    ]


@pytest.mark.parametrize(
    "state",
    [
        {"autocommit": True},
        {"status": TransactionStatus.IDLE},
        {"status": TransactionStatus.INERROR},
    ],
    ids=["autocommit", "idle", "in-error"],
)
def test_personal_source_documents_reject_inactive_connection(
    monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]
) -> None:
    connection = _PersonalSourceConnection(**state)
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)
    with pytest.raises(ContractError):
        _collect_personal(connection)
    assert connection.statements == []
    assert calls == []


@pytest.mark.parametrize(
    ("read_only", "isolation"),
    [("off", "repeatable read"), ("on", "read committed")],
    ids=["read-write", "read-committed"],
)
def test_personal_source_documents_require_repeatable_read_only(
    monkeypatch: pytest.MonkeyPatch, read_only: str, isolation: str
) -> None:
    connection = _PersonalSourceConnection(read_only=read_only, isolation=isolation)
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)
    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _collect_personal(connection)
    assert len(connection.statements) == 1
    assert calls == []


def test_personal_source_documents_require_effective_row_security(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _PersonalSourceConnection(apply_row_security=False)
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)
    with pytest.raises(IntegrityFailure, match="row_security=off is not effective"):
        _collect_personal(connection)
    assert calls == []


@pytest.mark.parametrize(
    "endpoint",
    [{"host": "127.0.0.2"}, {"host": None}, {"port": 63372}],
    ids=["host", "no-tcp", "port"],
)
def test_personal_source_documents_reject_other_endpoints(
    monkeypatch: pytest.MonkeyPatch, endpoint: dict[str, Any]
) -> None:
    connection = _PersonalSourceConnection(**endpoint)
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)
    with pytest.raises(EnvironmentError, match="dedicated 127.0.0.1:63371 endpoint"):
        _collect_personal(connection)
    assert calls == []


@pytest.mark.parametrize(
    ("identity", "message"),
    [
        ({"session_user": "t18p_operator"}, "current/session identity"),
        ({"current_user": "t18p_operator"}, "designated identity"),
    ],
    ids=["current-session", "designated"],
)
def test_personal_source_documents_reject_unexpected_identity(
    monkeypatch: pytest.MonkeyPatch, identity: dict[str, Any], message: str
) -> None:
    connection = _PersonalSourceConnection(**identity)
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)
    with pytest.raises(EnvironmentError, match=message):
        _collect_personal(connection)
    assert calls == []


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ({"database": "other_db"}, "dedicated TEST database"),
        ({"database_oid": 8}, "oid differs"),
    ],
    ids=["database", "oid"],
)
def test_personal_source_documents_bind_database_and_oid(
    monkeypatch: pytest.MonkeyPatch, state: dict[str, Any], message: str
) -> None:
    connection = _PersonalSourceConnection(**state)
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)
    with pytest.raises(EnvironmentError, match=message):
        _collect_personal(connection)
    assert calls == []


@pytest.mark.parametrize(
    "revisions",
    [(), ("0024_maintenance_gate",), ("0025_learning_review", "0025_learning_review")],
    ids=["absent", "wrong", "duplicated"],
)
def test_personal_source_documents_require_one_matching_revision(
    monkeypatch: pytest.MonkeyPatch, revisions: tuple[str, ...]
) -> None:
    connection = _PersonalSourceConnection(revisions=revisions)
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls)
    with pytest.raises(EnvironmentError, match="revision"):
        _collect_personal(connection)
    assert calls == []


def test_personal_source_documents_reject_unsupported_expected_revision() -> None:
    connection = _PersonalSourceConnection()
    with pytest.raises(ContractError, match="supported personal source revision"):
        _collect_personal(connection, revision="0023_fill_delivery")
    assert connection.statements == []


@pytest.mark.parametrize(
    "error",
    [
        psycopg.errors.InsufficientPrivilege("row-level security"),
        psycopg.errors.QueryCanceled("statement canceled"),
    ],
    ids=["rls", "canceled"],
)
def test_personal_source_documents_abort_incomplete_content(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    connection = _PersonalSourceConnection()
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, calls, error=error)
    with pytest.raises(IntegrityFailure, match="inventory is incomplete") as caught:
        _collect_personal(connection)
    assert caught.value.__cause__ is error
    assert [name for name, _, _ in calls] == ["schema", "content"]


def _personal_manifest(tmp_path: Path) -> PersonalRecoveryManifest:
    now = datetime.now(UTC)
    source_root = recovery_contracts_module._PERSONAL_SOURCE_ROOT
    assert GATE_CONTRACT == "t18.personal-maintenance@2"
    dump = tmp_path / "db.dump"
    dump.write_bytes(b"synthetic personal dump")
    object_bytes = b"synthetic personal CAS member"
    object_sha = hashlib.sha256(object_bytes).hexdigest()
    cas_object = CASObject(
        key=f"sha256/{object_sha[:2]}/{object_sha}",
        sha256=object_sha,
        size=len(object_bytes),
    )
    manifest = PersonalRecoveryManifest(
        recovery_set_version=PERSONAL_RECOVERY_SET_VERSION,
        profile=PERSONAL_RECOVERY_PROFILE,
        gate_contract=cast(Literal["t18.personal-maintenance@2"], GATE_CONTRACT),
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
            revision="0025_learning_review",
            migration_chain_sha256="c" * 64,
        ),
        database=DatabaseArtifact(
            file=dump.name,
            format="custom",
            sha256=hashlib.sha256(dump.read_bytes()).hexdigest(),
            size=dump.stat().st_size,
        ),
        cas=CASInventory(
            object_count=1,
            total_bytes=len(object_bytes),
            inventory_sha256=canonical_digest([cas_object.model_dump(mode="json")]),
            objects=[cas_object],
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
    digest = document_digest(manifest, exclude="manifest_sha256")
    return manifest.model_copy(update={"manifest_sha256": digest})


def test_personal_recovery_manifest_positive_and_bound(tmp_path: Path) -> None:
    manifest = _personal_manifest(tmp_path)
    path = tmp_path / "personal.json"
    write_json_new(path, manifest)

    loaded = load_personal_manifest(
        path,
        expected_resource=manifest.source.resource,
        expected_revision=manifest.source.revision,
    )

    assert loaded.recovery_set_version == PERSONAL_RECOVERY_SET_VERSION
    assert loaded.source.state == "CLOSED"
    assert loaded.source.epoch == 4
    assert loaded.source.operation_id == manifest.source.operation_id
    assert loaded.manifest_sha256 == manifest.manifest_sha256


def test_personal_and_legacy_manifests_remain_separate(tmp_path: Path) -> None:
    legacy = _manifest(tmp_path)
    legacy_path = tmp_path / "legacy.json"
    write_json_new(legacy_path, legacy)

    assert load_manifest(legacy_path).recovery_set_version == RECOVERY_SET_VERSION
    with pytest.raises(ContractError):
        load_personal_manifest(legacy_path)

    personal = _personal_manifest(tmp_path)
    personal_path = tmp_path / "personal.json"
    write_json_new(personal_path, personal)

    with pytest.raises(ContractError):
        load_manifest(personal_path)


@pytest.mark.parametrize(
    "member,value",
    [
        ("port", 63372),
        ("revision", "0023_fill_delivery"),
        ("cas_root", "D:/TradingSystem_Development/T18-v2-TEST-target/storage/objects"),
        ("dump", r"C:db.dump"),
        ("cas_shard", "zz"),
    ],
)
def test_personal_recovery_manifest_rejects_out_of_scope_members(
    tmp_path: Path, member: str, value: str | int
) -> None:
    document = _personal_manifest(tmp_path).model_dump(mode="json")
    if member == "port":
        document["source"]["resource"]["cluster"]["port"] = value
    elif member == "revision":
        document["source"]["revision"] = value
    elif member == "cas_root":
        document["source"]["resource"]["cas"]["root"] = value
    elif member == "dump":
        document["database"]["file"] = value
    else:
        item = document["cas"]["objects"][0]
        item["key"] = f"sha256/{value}/{item['sha256']}"
        document["cas"]["inventory_sha256"] = canonical_digest(document["cas"]["objects"])
    document.pop("manifest_sha256")
    document["manifest_sha256"] = canonical_digest(document)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ContractError, match="t18p.recovery-set@1"):
        load_personal_manifest(path)


def test_personal_recovery_manifest_rejects_incomplete_unknown_tampered_and_wrong(
    tmp_path: Path,
) -> None:
    manifest = _personal_manifest(tmp_path)
    path = tmp_path / "personal.json"
    write_json_new(path, manifest)
    original = path.read_bytes()

    def reset() -> dict[str, Any]:
        path.write_bytes(original)
        return cast(dict[str, Any], json.loads(original))

    document = reset()
    del document["roles_sha256"]
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ContractError):
        load_personal_manifest(path)

    document = reset()
    document["status"] = "PASS"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ContractError):
        load_personal_manifest(path)

    document = reset()
    document["content_sha256"] = "0" * 64
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(IntegrityFailure):
        load_personal_manifest(path)

    document = reset()
    document["source"]["closed_at"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    document.pop("manifest_sha256")
    document["manifest_sha256"] = canonical_digest(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ContractError) as closure_error:
        load_personal_manifest(path)
    assert "source closure" in str(closure_error.value.__cause__)

    document = reset()
    document["cas"]["object_count"] = 2
    document.pop("manifest_sha256")
    document["manifest_sha256"] = canonical_digest(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ContractError) as count_error:
        load_personal_manifest(path)
    assert "CAS object count" in str(count_error.value.__cause__)

    reset()
    with pytest.raises(IntegrityFailure, match="source resource"):
        load_personal_manifest(
            path,
            expected_resource=manifest.source.resource.model_copy(
                update={"incarnation": str(uuid4())}
            ),
        )
    with pytest.raises(IntegrityFailure, match="source revision"):
        load_personal_manifest(path, expected_revision="other_revision")


def _personal_set(tmp_path: Path) -> tuple[Path, PersonalRecoveryManifest]:
    base = _personal_manifest(tmp_path)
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
        "closure.json": b'{"synthetic":"closure"}',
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
            "closure_sha256": artifact_sha256["closure.json"],
            "coordination_evidence_sha256": coordination_sha256,
            "manifest_sha256": "0" * 64,
        }
    )
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    write_json_new(set_path / "manifest.json", manifest)
    return set_path, manifest


def _read_personal_set(set_path: Path, manifest: PersonalRecoveryManifest) -> Any:
    return read_personal_recovery_set(
        set_path,
        expected_manifest_sha256=manifest.manifest_sha256,
        expected_resource=manifest.source.resource,
        expected_revision=manifest.source.revision,
    )


def _coordination_document(set_path: Path) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        json.loads((set_path / "coordination.json").read_text(encoding="utf-8")),
    )


def _reseal_personal_set(
    set_path: Path,
    manifest: PersonalRecoveryManifest,
    evidence: dict[str, Any],
) -> PersonalRecoveryManifest:
    normalized = PersonalCoordinationEvidence.model_validate_json(canonical_bytes(evidence))
    data = canonical_bytes(normalized.model_dump(mode="json")) + b"\n"
    (set_path / "coordination.json").write_bytes(data)
    resealed = manifest.model_copy(
        update={
            "coordination_evidence_sha256": hashlib.sha256(data).hexdigest(),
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


def _make_directory_link(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except OSError:
        if os.name != "nt":
            pytest.skip("directory links are unavailable")
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        pytest.skip("directory links are unavailable")


def test_personal_recovery_set_readback_accepts_exact_members(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)

    readback = _read_personal_set(set_path, manifest)

    assert readback.manifest == manifest
    assert readback.set_path == set_path.resolve()
    assert readback.database_path == readback.set_path / "db.dump"
    assert readback.cas_path == readback.set_path / "cas"
    assert set(readback.artifact_paths) == {
        "schema.json",
        "content.json",
        "permissions.json",
        "sequences.json",
        "closure.json",
    }
    assert readback.cas_objects == tuple(manifest.cas.objects)
    assert readback.cas_total_bytes == manifest.cas.total_bytes
    assert readback.coordination_path == readback.set_path / "coordination.json"
    assert readback.coordination_evidence.state == "CLOSED"
    assert readback.coordination_evidence.closed_at == manifest.source.closed_at
    assert (
        readback.manifest_file_sha256
        == hashlib.sha256((set_path / "manifest.json").read_bytes()).hexdigest()
    )


def test_personal_recovery_set_rejects_separate_digest_before_members(
    tmp_path: Path,
) -> None:
    set_path, manifest = _personal_set(tmp_path)
    (set_path / "schema.json").unlink()

    with pytest.raises(IntegrityFailure, match="manifest digest"):
        read_personal_recovery_set(
            set_path,
            expected_manifest_sha256="0" * 64,
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_personal_recovery_set_rejects_invalid_expected_digest(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)

    with pytest.raises(ContractError, match="expected manifest digest"):
        read_personal_recovery_set(
            set_path,
            expected_manifest_sha256="not-a-digest",
            expected_resource=manifest.source.resource,
            expected_revision=manifest.source.revision,
        )


def test_personal_recovery_set_requires_external_source_binding(tmp_path: Path) -> None:
    with pytest.raises(ContractError, match="requires an independent source binding"):
        read_personal_recovery_set(
            tmp_path / "not-opened",
            expected_manifest_sha256="a" * 64,
            expected_resource=cast(ResourceIdentity, None),
            expected_revision="0025_learning_review",
        )


def test_personal_recovery_set_rejects_absent_manifest(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    (set_path / "manifest.json").unlink()

    with pytest.raises(IntegrityFailure, match="manifest.json is missing"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_noncanonical_manifest(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    document = manifest.model_dump(mode="json")
    (set_path / "manifest.json").write_text(json.dumps(document, indent=1), encoding="utf-8")

    with pytest.raises(IntegrityFailure, match="not canonical"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_wrong_expected_identity(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)

    with pytest.raises(IntegrityFailure, match="source resource"):
        read_personal_recovery_set(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource.model_copy(
                update={"incarnation": str(uuid4())}
            ),
            expected_revision=manifest.source.revision,
        )
    with pytest.raises(IntegrityFailure, match="source revision"):
        read_personal_recovery_set(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision="0026_scheduler",
        )
    with pytest.raises(IntegrityFailure, match="source revision"):
        read_personal_recovery_set(
            set_path,
            expected_manifest_sha256=manifest.manifest_sha256,
            expected_resource=manifest.source.resource,
            expected_revision="0023_fill_delivery",
        )


@pytest.mark.parametrize(
    "name",
    ["schema.json", "content.json", "permissions.json", "sequences.json", "closure.json"],
)
def test_personal_recovery_set_rejects_absent_artifact(tmp_path: Path, name: str) -> None:
    set_path, manifest = _personal_set(tmp_path)
    (set_path / name).unlink()

    with pytest.raises(IntegrityFailure, match=name):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_tampered_artifact(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    (set_path / "permissions.json").write_bytes(b"tampered")

    with pytest.raises(IntegrityFailure, match="permissions.json digest"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_absent_coordination_evidence(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    (set_path / "coordination.json").unlink()

    with pytest.raises(IntegrityFailure, match="coordination.json is missing"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_tampered_coordination_bytes(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    path = set_path / "coordination.json"
    path.write_bytes(b'{"nested":' + b"[" * 3000 + b"0" + b"]" * 3000 + b"}")

    with pytest.raises(IntegrityFailure, match="coordination evidence digest"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_resealed_coordination_wrong_source(
    tmp_path: Path,
) -> None:
    set_path, manifest = _personal_set(tmp_path)
    evidence = _coordination_document(set_path)
    evidence["resource"]["incarnation"] = str(uuid4())
    resealed = _reseal_personal_set(set_path, manifest, evidence)

    with pytest.raises(IntegrityFailure, match="coordination resource"):
        _read_personal_set(set_path, resealed)


def test_personal_recovery_set_rejects_resealed_coordination_wrong_epoch(
    tmp_path: Path,
) -> None:
    set_path, manifest = _personal_set(tmp_path)
    evidence = _coordination_document(set_path)
    evidence["epoch"] = manifest.source.epoch + 1
    resealed = _reseal_personal_set(set_path, manifest, evidence)

    with pytest.raises(IntegrityFailure, match="coordination epoch"):
        _read_personal_set(set_path, resealed)


def test_personal_recovery_set_rejects_resealed_coordination_wrong_closed_at(
    tmp_path: Path,
) -> None:
    set_path, manifest = _personal_set(tmp_path)
    evidence = _coordination_document(set_path)
    evidence["closed_at"] = (manifest.source.closed_at - timedelta(minutes=5)).isoformat()
    resealed = _reseal_personal_set(set_path, manifest, evidence)

    with pytest.raises(IntegrityFailure, match="coordination closed_at"):
        _read_personal_set(set_path, resealed)


def test_personal_recovery_set_rejects_coordination_after_manifest_creation(
    tmp_path: Path,
) -> None:
    set_path, manifest = _personal_set(tmp_path)
    evidence = _coordination_document(set_path)
    evidence["ended_at"] = (manifest.created_at + timedelta(seconds=1)).isoformat()
    resealed = _reseal_personal_set(set_path, manifest, evidence)

    with pytest.raises(IntegrityFailure, match="collection ends after manifest creation"):
        _read_personal_set(set_path, resealed)


def test_personal_recovery_set_rejects_dump_mismatch(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    dump_path = set_path / "db.dump"
    original = dump_path.read_bytes()

    dump_path.write_bytes(original[:-1])
    with pytest.raises(IntegrityFailure, match="dump size"):
        _read_personal_set(set_path, manifest)

    dump_path.write_bytes(b"x" + original[1:])
    with pytest.raises(IntegrityFailure, match="dump digest"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_absent_cas_member(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    object_path = set_path / "cas" / manifest.cas.objects[0].key
    object_path.unlink()

    with pytest.raises(IntegrityFailure, match="CAS inventory"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_extra_cas_member(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    extra = b"synthetic extra CAS member"
    digest = hashlib.sha256(extra).hexdigest()
    extra_path = set_path / "cas" / "sha256" / digest[:2] / digest
    extra_path.parent.mkdir(parents=True)
    extra_path.write_bytes(extra)

    with pytest.raises(IntegrityFailure, match="CAS inventory"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_unknown_cas_path(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    (set_path / "cas" / "loose.bin").write_bytes(b"loose")

    with pytest.raises(IntegrityFailure, match="unknown object path"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_unreadable_cas_shard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_path, manifest = _personal_set(tmp_path)
    extra = b"synthetic unreadable CAS member"
    digest = hashlib.sha256(extra).hexdigest()
    shard = set_path / "cas" / "sha256" / digest[:2]
    shard.mkdir()
    (shard / digest).write_bytes(extra)
    original_scandir = os.scandir

    def scandir(path: str | bytes | os.PathLike[str] | os.PathLike[bytes] | int) -> Any:
        if isinstance(path, (str, Path)) and Path(path) == shard:
            raise PermissionError("synthetic CAS shard permission denied")
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)

    with pytest.raises(IntegrityFailure, match="CAS directory enumeration failed"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_noncanonical_cas_shard(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    item = manifest.cas.objects[0]
    source = set_path / "cas" / item.key
    target = set_path / "cas" / "sha256" / "zz" / item.sha256
    target.parent.mkdir(parents=True)
    source.rename(target)

    with pytest.raises(IntegrityFailure, match="unknown object path"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_cas_digest_mismatch(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    item = manifest.cas.objects[0]
    (set_path / "cas" / item.key).write_bytes(b"tampered")

    with pytest.raises(IntegrityFailure, match="CAS object digest mismatch"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_linked_cas_root(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    real = set_path / "cas-real"
    (set_path / "cas").rename(real)
    _make_directory_link(real, set_path / "cas")

    with pytest.raises(PathError, match="missing"):
        _read_personal_set(set_path, manifest)


def test_personal_recovery_set_rejects_linked_set_root(tmp_path: Path) -> None:
    set_path, manifest = _personal_set(tmp_path)
    real = tmp_path / "real-set"
    set_path.rename(real)
    _make_directory_link(real, set_path)

    with pytest.raises(PathError, match="links"):
        _read_personal_set(set_path, manifest)


def _target_intent(
    tmp_path: Path,
) -> tuple[PersonalRecoveryManifest, PersonalTargetCreationIntent]:
    manifest = _personal_manifest(tmp_path)
    intent = new_personal_target_intent(
        manifest.source,
        manifest.manifest_sha256,
        nonce=str(uuid4()),
        created_at=manifest.created_at + timedelta(minutes=1),
        code_sha="9" * 40,
    )
    return manifest, intent


def _target_resource(incarnation: str | None = None) -> ResourceIdentity:
    return ResourceIdentity(
        environment="TEST",
        incarnation=str(uuid4()) if incarnation is None else incarnation,
        database=DatabaseIdentity(name="ai_investment_test", oid=2, app_role="ts_test"),
        cluster=ClusterIdentity(
            system_identifier="67890",
            data_directory=recovery_contracts_module.PERSONAL_TARGET_PGDATA.as_posix(),
            host="127.0.0.1",
            port=recovery_contracts_module.PERSONAL_TARGET_PORT,
        ),
        cas=CASIdentity(
            root=recovery_contracts_module.PERSONAL_TARGET_CAS_ROOT.as_posix(),
            file_identity="synthetic-target-cas",
            nonce=str(uuid4()),
        ),
    )


def _creation_receipt(
    intent: PersonalTargetCreationIntent,
    *,
    target: ResourceIdentity | None = None,
    root: str | None = None,
    root_file_identity: str = "100:1",
    pgdata_file_identity: str = "100:2",
    code_sha: str | None = None,
    created_at: datetime | None = None,
    intent_sha256: str | None = None,
) -> PersonalTargetCreationReceipt:
    if target is None:
        base = _target_resource(intent.target.nonce)
        target = base.model_copy(
            update={
                "cas": base.cas.model_copy(update={"file_identity": "100:3"}),
            }
        )
    receipt = PersonalTargetCreationReceipt(
        receipt_version=PERSONAL_TARGET_CREATION_RECEIPT_VERSION,
        intent_sha256=intent.intent_sha256 if intent_sha256 is None else intent_sha256,
        root=PERSONAL_TARGET_ROOT.as_posix() if root is None else root,
        target=target,
        root_file_identity=root_file_identity,
        pgdata_file_identity=pgdata_file_identity,
        pg_version=18,
        code_sha=intent.code_sha if code_sha is None else code_sha,
        created_at=intent.created_at + timedelta(seconds=5) if created_at is None else created_at,
        receipt_sha256="0" * 64,
    )
    return receipt.model_copy(
        update={"receipt_sha256": document_digest(receipt, exclude="receipt_sha256")}
    )


def _write_creation_receipt(tmp_path: Path, receipt: PersonalTargetCreationReceipt) -> Path:
    path = tmp_path / "target-creation-receipt.json"
    write_json_new(path, receipt)
    return path


def _load_creation_receipt(
    path: Path,
    manifest: PersonalRecoveryManifest,
    intent: PersonalTargetCreationIntent,
    receipt: PersonalTargetCreationReceipt,
) -> PersonalTargetCreationReceipt:
    return load_personal_target_creation_receipt(
        path,
        expected_receipt_sha256=receipt.receipt_sha256,
        expected_intent=intent,
        expected_intent_sha256=intent.intent_sha256,
        expected_source_manifest=manifest,
        expected_source_manifest_sha256=manifest.manifest_sha256,
    )


def test_personal_target_intent_is_legal_precreation_only(tmp_path: Path) -> None:
    manifest, intent = _target_intent(tmp_path)
    path = tmp_path / "target-intent.json"
    write_json_new(path, intent)

    loaded = load_personal_target_intent(
        path,
        expected_source_manifest_sha256=manifest.manifest_sha256,
        expected_source_manifest=manifest,
    )

    assert loaded.intent_version == PERSONAL_TARGET_INTENT_VERSION
    assert PureWindowsPath(loaded.target.root) == PERSONAL_TARGET_ROOT
    assert PureWindowsPath(loaded.target.pgdata) == PERSONAL_TARGET_PGDATA
    assert PureWindowsPath(loaded.target.cas_root) == PERSONAL_TARGET_CAS_ROOT
    assert loaded.target.port == PERSONAL_TARGET_PORT
    assert loaded.source_manifest_sha256 == manifest.manifest_sha256
    assert loaded.source.resource == manifest.source.resource
    assert loaded.source.revision == manifest.source.revision

    status = personal_target_precreation(loaded)
    assert status.intent_sha256 == intent.intent_sha256
    assert status.source_manifest_sha256 == manifest.manifest_sha256
    assert status.state == "DRAFT_NOT_CREATED"
    assert status.evidence == "NONE"
    assert status.clean_qualified is False


@pytest.mark.parametrize(
    "member,value",
    [
        ("root", "D:/TradingSystem_Development/T18-v2-TEST-target-2"),
        ("port", 63371),
        ("host", "127.0.0.2"),
        ("database", "other_test"),
        ("pgdata", "D:/TradingSystem_Development/T18-v2-TEST-source/cluster"),
        ("cas_root", "D:/TradingSystem_Development/T18-v2-TEST-source/storage/objects"),
        ("nonce", "not-a-nonce"),
    ],
)
def test_personal_target_plan_rejects_wrong_endpoint_or_path(
    tmp_path: Path, member: str, value: str | int
) -> None:
    _, intent = _target_intent(tmp_path)
    document = intent.target.model_dump(mode="json")
    document[member] = value

    with pytest.raises(ValidationError):
        PersonalTargetPlan.model_validate(document)


@pytest.mark.parametrize("source_nonce", ["incarnation", "cas", "operation"])
def test_personal_target_intent_rejects_source_nonce_reuse(
    tmp_path: Path, source_nonce: str
) -> None:
    manifest = _personal_manifest(tmp_path)
    resource = manifest.source.resource
    nonce = {
        "incarnation": resource.incarnation,
        "cas": resource.cas.nonce,
        "operation": manifest.source.operation_id,
    }[source_nonce]

    with pytest.raises(ValidationError, match="nonce"):
        new_personal_target_intent(
            manifest.source,
            manifest.manifest_sha256,
            nonce=nonce,
            created_at=manifest.created_at + timedelta(minutes=1),
            code_sha="9" * 40,
        )


def test_personal_target_intent_rejects_time_before_source_closure(tmp_path: Path) -> None:
    manifest = _personal_manifest(tmp_path)

    with pytest.raises(ValidationError, match="precedes"):
        new_personal_target_intent(
            manifest.source,
            manifest.manifest_sha256,
            nonce=str(uuid4()),
            created_at=manifest.source.closed_at - timedelta(seconds=1),
            code_sha="9" * 40,
        )


def test_personal_target_intent_loader_binds_independent_source(tmp_path: Path) -> None:
    manifest, intent = _target_intent(tmp_path)
    path = tmp_path / "target-intent.json"
    write_json_new(path, intent)

    with pytest.raises(IntegrityFailure, match="source manifest"):
        load_personal_target_intent(
            path, expected_source_manifest_sha256="f" * 64, expected_source_manifest=manifest
        )
    with pytest.raises(ContractError, match="expected source manifest digest"):
        load_personal_target_intent(
            path, expected_source_manifest_sha256="not-a-digest", expected_source_manifest=manifest
        )

    document = cast(dict[str, Any], json.loads(path.read_bytes()))
    document["source_manifest_sha256"] = "f" * 64
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(IntegrityFailure, match="digest mismatch"):
        load_personal_target_intent(
            path,
            expected_source_manifest_sha256=manifest.manifest_sha256,
            expected_source_manifest=manifest,
        )


@pytest.mark.parametrize("field", ["resource", "revision", "epoch", "code_tree"])
def test_personal_target_intent_rejects_resealed_wrong_source(tmp_path: Path, field: str) -> None:
    manifest, intent = _target_intent(tmp_path)
    updates = {
        "resource": manifest.source.resource.model_copy(update={"incarnation": str(uuid4())}),
        "revision": "0026_scheduler",
        "epoch": manifest.source.epoch + 1,
        "code_tree": "a" * 40,
    }
    assert updates[field] != getattr(manifest.source, field)
    changed = intent.model_copy(
        update={"source": manifest.source.model_copy(update={field: updates[field]})}
    )
    changed = changed.model_copy(
        update={"intent_sha256": document_digest(changed, exclude="intent_sha256")}
    )
    path = tmp_path / "changed.json"
    write_json_new(path, changed)

    with pytest.raises(IntegrityFailure, match="source does not match the pinned manifest source"):
        load_personal_target_intent(
            path,
            expected_source_manifest_sha256=manifest.manifest_sha256,
            expected_source_manifest=manifest,
        )


def test_personal_target_intent_rejects_unbounded_or_noncanonical_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery_contracts

    manifest, intent = _target_intent(tmp_path)
    path = tmp_path / "bad-intent.json"
    path.write_bytes(json.dumps(intent.model_dump(mode="json"), indent=2).encode("utf-8"))
    with pytest.raises(IntegrityFailure, match="not canonical"):
        load_personal_target_intent(
            path,
            expected_source_manifest_sha256=manifest.manifest_sha256,
            expected_source_manifest=manifest,
        )
    monkeypatch.setattr(recovery_contracts, "MAX_DOCUMENT_BYTES", 64)
    with pytest.raises(ContractError, match="creation intent is too large"):
        load_personal_target_intent(
            path,
            expected_source_manifest_sha256=manifest.manifest_sha256,
            expected_source_manifest=manifest,
        )


def _legacy_creation_documents(tmp_path: Path) -> tuple[Path, Path]:
    now = datetime.now(UTC)
    intent = CreationIntent(
        intent_version="t18a.creation-intent@1",
        run_id=str(uuid4()),
        owner_kind="target",
        owner=str(tmp_path / "legacy-target"),
        case_id=str(uuid4()),
        port=63182,
        nonce="legacy-target-nonce",
        created_at=now,
        code_sha="a" * 40,
        intent_sha256="0" * 64,
    )
    intent = intent.model_copy(
        update={"intent_sha256": document_digest(intent, exclude="intent_sha256")}
    )
    intent_path = tmp_path / "legacy-intent.json"
    write_json_new(intent_path, intent)

    receipt = CreationReceipt(
        receipt_version="t18a.creation@1",
        run_id=intent.run_id,
        owner_kind="target",
        owner=intent.owner,
        case_id=intent.case_id,
        cluster=str(tmp_path / "legacy-target" / "cluster"),
        system_identifier="12345",
        database="ai_investment_test",
        db_user="ts_test",
        port=63182,
        revision="0023_fill_delivery",
        created_at=now,
        code_sha="a" * 40,
        intent_sha256=intent.intent_sha256,
        receipt_sha256="0" * 64,
    )
    receipt = receipt.model_copy(
        update={"receipt_sha256": document_digest(receipt, exclude="receipt_sha256")}
    )
    receipt_path = tmp_path / "legacy-receipt.json"
    write_json_new(receipt_path, receipt)
    return intent_path, receipt_path


def test_personal_target_loader_rejects_legacy_a_documents(tmp_path: Path) -> None:
    intent_path, receipt_path = _legacy_creation_documents(tmp_path)
    manifest = _personal_manifest(tmp_path)

    assert load_creation_intent(intent_path).intent_version == "t18a.creation-intent@1"
    assert load_creation_receipt(receipt_path).receipt_version == "t18a.creation@1"

    for path in (intent_path, receipt_path):
        with pytest.raises(ContractError, match="t18p.target-creation-intent@1"):
            load_personal_target_intent(
                path,
                expected_source_manifest_sha256=manifest.manifest_sha256,
                expected_source_manifest=manifest,
            )


def test_personal_target_creation_receipt_binds_two_independent_pins(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    receipt = _creation_receipt(intent)
    path = _write_creation_receipt(tmp_path, receipt)

    loaded = _load_creation_receipt(path, manifest, intent, receipt)

    assert loaded.receipt_version == PERSONAL_TARGET_CREATION_RECEIPT_VERSION
    assert loaded.intent_sha256 == intent.intent_sha256
    assert loaded.target == receipt.target
    assert loaded.target.incarnation == intent.target.nonce
    assert loaded.root == intent.target.root
    assert loaded.root_file_identity == "100:1"
    assert loaded.pgdata_file_identity == "100:2"
    assert loaded.target.cas.file_identity == "100:3"
    assert loaded.pg_version == 18
    assert loaded.code_sha == intent.code_sha
    assert loaded.receipt_sha256 == document_digest(loaded, exclude="receipt_sha256")
    assert not hasattr(loaded, "clean_qualified")
    assert not hasattr(loaded, "verified")


def test_personal_target_creation_receipt_rejects_resealed_receipt_pin_mismatch(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    receipt = _creation_receipt(intent)
    resealed = receipt.model_copy(update={"root_file_identity": "100:9"})
    resealed = resealed.model_copy(
        update={"receipt_sha256": document_digest(resealed, exclude="receipt_sha256")}
    )
    path = _write_creation_receipt(tmp_path, resealed)

    with pytest.raises(IntegrityFailure, match="independent pin"):
        _load_creation_receipt(path, manifest, intent, receipt)


def test_personal_target_creation_receipt_rejects_wrong_intent_pin(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    other = new_personal_target_intent(
        manifest.source,
        manifest.manifest_sha256,
        nonce=str(uuid4()),
        created_at=intent.created_at,
        code_sha=intent.code_sha,
    )
    receipt = _creation_receipt(intent)
    path = _write_creation_receipt(tmp_path, receipt)

    with pytest.raises(IntegrityFailure, match="independent pin"):
        load_personal_target_creation_receipt(
            path,
            expected_receipt_sha256=receipt.receipt_sha256,
            expected_intent=other,
            expected_intent_sha256=intent.intent_sha256,
            expected_source_manifest=manifest,
            expected_source_manifest_sha256=manifest.manifest_sha256,
        )


def test_personal_target_creation_receipt_rejects_receipt_reported_intent(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    other = new_personal_target_intent(
        manifest.source,
        manifest.manifest_sha256,
        nonce=str(uuid4()),
        created_at=intent.created_at,
        code_sha=intent.code_sha,
    )
    receipt = _creation_receipt(intent, intent_sha256=other.intent_sha256)
    path = _write_creation_receipt(tmp_path, receipt)

    with pytest.raises(IntegrityFailure, match="bind the pinned intent"):
        _load_creation_receipt(path, manifest, intent, receipt)


def test_personal_target_creation_receipt_rejects_tampered_or_wrong_source_intent(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    receipt = _creation_receipt(intent)
    path = _write_creation_receipt(tmp_path, receipt)
    tampered = intent.model_copy(update={"intent_sha256": "0" * 64})

    with pytest.raises(IntegrityFailure, match="pinned creation intent digest"):
        _load_creation_receipt(path, manifest, tampered, receipt)
    with pytest.raises(IntegrityFailure, match="source manifest digest mismatch"):
        load_personal_target_creation_receipt(
            path,
            expected_receipt_sha256=receipt.receipt_sha256,
            expected_intent=intent,
            expected_intent_sha256=intent.intent_sha256,
            expected_source_manifest=manifest,
            expected_source_manifest_sha256="f" * 64,
        )


def test_personal_target_creation_receipt_rejects_intent_with_a_different_manifest_source(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    wrong_source = manifest.source.model_copy(update={"operation_id": str(uuid4())})
    altered = new_personal_target_intent(
        wrong_source,
        manifest.manifest_sha256,
        nonce=intent.target.nonce,
        created_at=intent.created_at,
        code_sha=intent.code_sha,
    )
    receipt = _creation_receipt(altered)
    path = _write_creation_receipt(tmp_path, receipt)

    with pytest.raises(IntegrityFailure, match="does not match the pinned manifest source"):
        _load_creation_receipt(path, manifest, altered, receipt)


def test_personal_target_creation_receipt_rejects_wrong_nonce(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    target = _target_resource(str(uuid4()))
    target = target.model_copy(
        update={"cas": target.cas.model_copy(update={"file_identity": "100:3"})}
    )
    receipt = _creation_receipt(intent, target=target)
    path = _write_creation_receipt(tmp_path, receipt)

    with pytest.raises(ContractError, match="incarnation"):
        _load_creation_receipt(path, manifest, intent, receipt)


@pytest.mark.parametrize(
    "member,value",
    [
        ("root", "D:/TradingSystem_Development/T18-v2-TEST-target-2"),
        ("pg_version", 17),
        ("cluster_port", 63371),
        ("cluster_path", "D:/TradingSystem_Development/T18-v2-TEST-source/cluster"),
        ("database", "other_test"),
        ("database_oid", 0),
        ("cas_root", "D:/TradingSystem_Development/T18-v2-TEST-source/storage/objects"),
        ("cas_nonce", None),
        ("root_file_identity", "0100:01"),
        ("pgdata_file_identity", "100:00"),
        ("cas_file_identity", "0100:1"),
        ("cas_file_identity", "arbitrary-identifier"),
    ],
)
def test_personal_target_creation_receipt_rejects_wrong_target_member(
    tmp_path: Path, member: str, value: str | int | None
) -> None:
    manifest, intent = _target_intent(tmp_path)
    receipt = _creation_receipt(intent)
    document = receipt.model_dump(mode="json")
    if member == "root":
        document["root"] = value
    elif member == "pg_version":
        document["pg_version"] = value
    elif member == "cluster_port":
        document["target"]["cluster"]["port"] = value
    elif member == "cluster_path":
        document["target"]["cluster"]["data_directory"] = value
    elif member == "database":
        document["target"]["database"]["name"] = value
    elif member == "database_oid":
        document["target"]["database"]["oid"] = value
    elif member == "cas_root":
        document["target"]["cas"]["root"] = value
    elif member == "cas_nonce":
        document["target"]["cas"]["nonce"] = intent.source.resource.cas.nonce
    elif member == "cas_file_identity":
        document["target"]["cas"]["file_identity"] = value
    elif member in ("root_file_identity", "pgdata_file_identity"):
        document[member] = value
    document.pop("receipt_sha256")
    document["receipt_sha256"] = canonical_digest(document)
    path = tmp_path / f"wrong-{member}-creation-receipt.json"
    write_json_new(path, document)

    with pytest.raises(ContractError):
        load_personal_target_creation_receipt(
            path,
            expected_receipt_sha256=document["receipt_sha256"],
            expected_intent=intent,
            expected_intent_sha256=intent.intent_sha256,
            expected_source_manifest=manifest,
            expected_source_manifest_sha256=manifest.manifest_sha256,
        )


def test_personal_target_creation_receipt_rejects_wrong_target_members(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    base = _target_resource(intent.target.nonce)
    target = base.model_copy(
        update={
            "cluster": base.cluster.model_copy(update={"system_identifier": "12345"}),
            "cas": base.cas.model_copy(update={"file_identity": "100:3"}),
        }
    )
    receipt = _creation_receipt(intent, target=target)
    path = _write_creation_receipt(tmp_path, receipt)

    with pytest.raises(ContractError, match="cluster identity equals the source"):
        _load_creation_receipt(path, manifest, intent, receipt)


def test_personal_target_creation_receipt_rejects_chained_physical_identity(
    tmp_path: Path,
) -> None:
    manifest = _personal_manifest(tmp_path)
    source_cas = manifest.source.resource.cas.model_copy(update={"file_identity": "100:9"})
    source = manifest.source.model_copy(
        update={
            "resource": manifest.source.resource.model_copy(update={"cas": source_cas}),
        }
    )
    manifest = manifest.model_copy(update={"source": source})
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    intent = new_personal_target_intent(
        source,
        manifest.manifest_sha256,
        nonce=str(uuid4()),
        created_at=manifest.created_at + timedelta(minutes=1),
        code_sha="9" * 40,
    )
    base = _target_resource(intent.target.nonce)
    target = base.model_copy(
        update={
            "cas": base.cas.model_copy(
                update={"file_identity": intent.source.resource.cas.file_identity}
            )
        }
    )
    receipt = _creation_receipt(intent, target=target)
    path = _write_creation_receipt(tmp_path, receipt)

    with pytest.raises(ContractError, match="CAS file identity equals the source"):
        _load_creation_receipt(path, manifest, intent, receipt)

    document = receipt.model_dump(mode="json")
    document["root_file_identity"] = intent.source.resource.cas.file_identity
    document["target"]["cas"]["file_identity"] = "100:3"
    document.pop("receipt_sha256")
    document["receipt_sha256"] = canonical_digest(document)
    chained = tmp_path / "chained-creation-receipt.json"
    write_json_new(chained, document)
    with pytest.raises(ContractError, match="physical identity is reused"):
        load_personal_target_creation_receipt(
            chained,
            expected_receipt_sha256=document["receipt_sha256"],
            expected_intent=intent,
            expected_intent_sha256=intent.intent_sha256,
            expected_source_manifest=manifest,
            expected_source_manifest_sha256=manifest.manifest_sha256,
        )


def test_personal_target_creation_receipt_rejects_duplicate_member_identity(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    receipt = _creation_receipt(intent)
    document = receipt.model_dump(mode="json")
    document["root_file_identity"] = document["pgdata_file_identity"]
    document.pop("receipt_sha256")
    document["receipt_sha256"] = canonical_digest(document)
    path = tmp_path / "duplicate-creation-receipt.json"
    write_json_new(path, document)

    with pytest.raises(ContractError, match="target-creation-receipt"):
        load_personal_target_creation_receipt(
            path,
            expected_receipt_sha256=document["receipt_sha256"],
            expected_intent=intent,
            expected_intent_sha256=intent.intent_sha256,
            expected_source_manifest=manifest,
            expected_source_manifest_sha256=manifest.manifest_sha256,
        )


def test_personal_target_creation_receipt_rejects_timing_and_code_sha(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    early = _creation_receipt(intent, created_at=intent.created_at - timedelta(seconds=1))
    early_path = tmp_path / "early-creation-receipt.json"
    write_json_new(early_path, early)
    with pytest.raises(IntegrityFailure, match="precedes"):
        _load_creation_receipt(early_path, manifest, intent, early)

    other_code = _creation_receipt(intent, code_sha="8" * 40)
    code_path = tmp_path / "wrong-code-creation-receipt.json"
    write_json_new(code_path, other_code)
    with pytest.raises(IntegrityFailure, match="code SHA"):
        _load_creation_receipt(code_path, manifest, intent, other_code)


def test_personal_target_creation_receipt_rejects_noncanonical_wrong_version_and_verdicts(
    tmp_path: Path,
) -> None:
    manifest, intent = _target_intent(tmp_path)
    receipt = _creation_receipt(intent)
    pretty = tmp_path / "pretty-creation-receipt.json"
    pretty.write_bytes(json.dumps(receipt.model_dump(mode="json"), indent=1).encode("utf-8"))
    with pytest.raises(IntegrityFailure, match="not canonical"):
        _load_creation_receipt(pretty, manifest, intent, receipt)

    wrong_version = receipt.model_dump(mode="json")
    wrong_version["receipt_version"] = "t18p.target-creation-receipt@2"
    wrong_version.pop("receipt_sha256")
    wrong_version["receipt_sha256"] = canonical_digest(wrong_version)
    version_path = tmp_path / "wrong-version-creation-receipt.json"
    write_json_new(version_path, wrong_version)
    with pytest.raises(ContractError, match="target-creation-receipt"):
        load_personal_target_creation_receipt(
            version_path,
            expected_receipt_sha256=wrong_version["receipt_sha256"],
            expected_intent=intent,
            expected_intent_sha256=intent.intent_sha256,
            expected_source_manifest=manifest,
            expected_source_manifest_sha256=manifest.manifest_sha256,
        )

    verdict = receipt.model_dump(mode="json")
    verdict["clean_qualified"] = True
    verdict.pop("receipt_sha256")
    verdict["receipt_sha256"] = canonical_digest(verdict)
    verdict_path = tmp_path / "verdict-creation-receipt.json"
    write_json_new(verdict_path, verdict)
    with pytest.raises(ContractError, match="target-creation-receipt"):
        load_personal_target_creation_receipt(
            verdict_path,
            expected_receipt_sha256=verdict["receipt_sha256"],
            expected_intent=intent,
            expected_intent_sha256=intent.intent_sha256,
            expected_source_manifest=manifest,
            expected_source_manifest_sha256=manifest.manifest_sha256,
        )


def test_personal_target_creation_receipt_rejects_oversized_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, intent = _target_intent(tmp_path)
    receipt = _creation_receipt(intent)
    path = _write_creation_receipt(tmp_path, receipt)
    monkeypatch.setattr(recovery_contracts_module, "MAX_DOCUMENT_BYTES", 64)

    with pytest.raises(ContractError, match="too large"):
        _load_creation_receipt(path, manifest, intent, receipt)


def test_personal_target_creation_receipt_rejects_legacy_a_receipt(
    tmp_path: Path,
) -> None:
    _intent_path, receipt_path = _legacy_creation_documents(tmp_path)
    manifest, intent = _target_intent(tmp_path)

    assert load_creation_receipt(receipt_path).receipt_version == "t18a.creation@1"
    with pytest.raises(ContractError, match="target-creation-receipt"):
        load_personal_target_creation_receipt(
            receipt_path,
            expected_receipt_sha256="a" * 64,
            expected_intent=intent,
            expected_intent_sha256=intent.intent_sha256,
            expected_source_manifest=manifest,
            expected_source_manifest_sha256=manifest.manifest_sha256,
        )


def test_personal_target_separation_accepts_independent_physical_identity(
    tmp_path: Path,
) -> None:
    source = _personal_manifest(tmp_path).source.resource

    target = _target_resource()
    same_oid = target.model_copy(
        update={"database": target.database.model_copy(update={"oid": source.database.oid})}
    )
    validate_personal_target_separation(source, same_oid)


@pytest.mark.parametrize(
    "member",
    [
        "system_identifier",
        "incarnation",
        "cas_nonce",
        "cas_file_identity",
        "port",
        "pgdata",
        "cas_root",
        "database",
        "source_pgdata",
        "source_cas_root",
    ],
)
def test_personal_target_separation_rejects_reused_identity(tmp_path: Path, member: str) -> None:
    source = _personal_manifest(tmp_path).source.resource
    target = _target_resource()
    if member == "system_identifier":
        target = target.model_copy(
            update={
                "cluster": target.cluster.model_copy(
                    update={"system_identifier": source.cluster.system_identifier}
                )
            }
        )
    elif member == "incarnation":
        target = target.model_copy(update={"incarnation": source.incarnation})
    elif member == "cas_nonce":
        target = target.model_copy(
            update={"cas": target.cas.model_copy(update={"nonce": source.cas.nonce})}
        )
    elif member == "cas_file_identity":
        target = target.model_copy(
            update={
                "cas": target.cas.model_copy(update={"file_identity": source.cas.file_identity})
            }
        )
    elif member == "port":
        target = target.model_copy(
            update={"cluster": target.cluster.model_copy(update={"port": 63371})}
        )
    elif member == "pgdata":
        target = target.model_copy(
            update={
                "cluster": target.cluster.model_copy(
                    update={"data_directory": source.cluster.data_directory}
                )
            }
        )
    elif member == "cas_root":
        target = target.model_copy(
            update={"cas": target.cas.model_copy(update={"root": source.cas.root})}
        )
    elif member == "database":
        target = target.model_copy(
            update={"database": target.database.model_copy(update={"name": "other_test"})}
        )
    elif member == "source_pgdata":
        source = source.model_copy(
            update={
                "cluster": source.cluster.model_copy(
                    update={"data_directory": target.cluster.data_directory}
                )
            }
        )
    else:
        source = source.model_copy(
            update={"cas": source.cas.model_copy(update={"root": target.cas.root})}
        )

    with pytest.raises(ContractError):
        validate_personal_target_separation(source, target)


@pytest.mark.parametrize("from_cas", [True, False])
def test_personal_target_separation_rejects_crossed_source_paths(
    tmp_path: Path, from_cas: bool
) -> None:
    source = _personal_manifest(tmp_path).source.resource
    target = _target_resource()
    if from_cas:
        source = source.model_copy(
            update={"cas": source.cas.model_copy(update={"root": target.cluster.data_directory})}
        )
    else:
        source = source.model_copy(
            update={
                "cluster": source.cluster.model_copy(update={"data_directory": target.cas.root})
            }
        )

    with pytest.raises(ContractError, match="paths overlap"):
        validate_personal_target_separation(source, target)


def test_personal_target_precreation_rejects_resealed_intent(tmp_path: Path) -> None:
    _, intent = _target_intent(tmp_path)
    tampered = intent.model_copy(update={"intent_sha256": "0" * 64})

    with pytest.raises(IntegrityFailure, match="digest mismatch"):
        personal_target_precreation(tampered)


_TARGET_READER = "t18p_target_reader"
_TARGET_SCHEMAS = ("information_schema", "pg_catalog", "pg_toast", "public")


class _PersonalTargetConnection:
    """Minimal psycopg stand-in for the target observer's own SELECTs."""

    def __init__(
        self,
        *,
        autocommit: bool = False,
        status: TransactionStatus = TransactionStatus.INTRANS,
        current_user: str = _TARGET_READER,
        session_user: str | None = None,
        database: str = "ai_investment_test",
        host: str | None = "127.0.0.1",
        port: int | None = PERSONAL_TARGET_PORT,
        database_oid: int = 2,
        read_only: str = "on",
        isolation: str = "repeatable read",
        system_identifier: str = "67890",
        data_directory: str = PERSONAL_TARGET_PGDATA.as_posix(),
        server_version_num: int = 180004,
        schemas: tuple[str, ...] = _TARGET_SCHEMAS,
        relations: tuple[tuple[str, str], ...] = (),
        routines: tuple[tuple[str, str], ...] = (),
        types: tuple[tuple[str, str], ...] = (),
        extensions: tuple[str, ...] = ("plpgsql",),
        extension_oid: int = 13539,
        default_acls: int = 0,
        non_template_catalog: bool = False,
    ) -> None:
        self.autocommit = autocommit
        self.closed = False
        self.info = SimpleNamespace(transaction_status=status)
        self.current_user = current_user
        self.session_user = current_user if session_user is None else session_user
        self.database = database
        self.host = host
        self.port = port
        self.database_oid = database_oid
        self.read_only = read_only
        self.isolation = isolation
        self.system_identifier = system_identifier
        self.data_directory = data_directory
        self.server_version_num = server_version_num
        self.schemas = schemas
        self.relations = relations
        self.routines = routines
        self.types = types
        self.extensions = extensions
        self.extension_oid = extension_oid
        self.default_acls = default_acls
        self.non_template_catalog = non_template_catalog
        self.statements: list[str] = []
        self.lifecycle: list[str] = []

    def execute(self, statement: Any) -> _ClosureRows:
        statement_text = " ".join(str(statement).split())
        self.statements.append(statement_text)
        if "transaction_read_only" in statement_text:
            return _ClosureRows([(self.read_only, self.isolation)])
        if "inet_server_addr" in statement_text:
            return _ClosureRows(
                [
                    (
                        self.current_user,
                        self.session_user,
                        self.database,
                        self.host,
                        self.port,
                        self.database_oid,
                        self.server_version_num,
                    )
                ]
            )
        if "pg_control_system" in statement_text:
            return _ClosureRows([(self.system_identifier, self.data_directory)])
        if "pg_largeobject_metadata" in statement_text:
            assert "pg_event_trigger" in statement_text and "pg_subscription" in statement_text
            return _ClosureRows([(self.non_template_catalog,)])
        if "pg_catalog.pg_class" in statement_text:
            assert "16384::oid" in statement_text and "nspname" not in statement_text
            return _ClosureRows(self.relations)
        if "pg_catalog.pg_proc" in statement_text:
            return _ClosureRows(self.routines)
        if "pg_catalog.pg_type" in statement_text:
            return _ClosureRows(self.types)
        if "pg_catalog.pg_extension" in statement_text:
            return _ClosureRows(
                [(name, "1.0", "pg_catalog", False, self.extension_oid) for name in self.extensions]
            )
        if "pg_catalog.pg_default_acl" in statement_text:
            return _ClosureRows([(self.default_acls,)])
        if "pg_catalog.pg_namespace" in statement_text:
            return _ClosureRows([(name,) for name in self.schemas])
        raise AssertionError(f"unexpected personal target SQL: {statement_text}")

    def begin(self) -> None:
        self.lifecycle.append("begin")

    def commit(self) -> None:
        self.lifecycle.append("commit")

    def rollback(self) -> None:
        self.lifecycle.append("rollback")

    def close(self) -> None:
        self.lifecycle.append("close")


def _observe_target(
    connection: Any,
    intent: PersonalTargetCreationIntent,
    *,
    expected: ResourceIdentity | None = None,
    expected_role: str = _TARGET_READER,
    expected_database_oid: int | None = None,
) -> PersonalTargetObservation:
    resource = _target_resource(intent.target.nonce) if expected is None else expected
    oid = resource.database.oid if expected_database_oid is None else expected_database_oid
    return observe_personal_target(
        connection,
        intent=intent,
        expected=resource,
        expected_role=expected_role,
        expected_database_oid=oid,
    )


def test_personal_target_observation_accepts_default_empty_catalog(tmp_path: Path) -> None:
    _, intent = _target_intent(tmp_path)
    expected = _target_resource(intent.target.nonce)
    connection = _PersonalTargetConnection()

    observation = _observe_target(connection, intent, expected=expected)

    assert observation.database == "ai_investment_test"
    assert observation.database_oid == expected.database.oid
    assert observation.role == _TARGET_READER
    assert observation.system_identifier == expected.cluster.system_identifier
    assert PureWindowsPath(observation.data_directory) == PERSONAL_TARGET_PGDATA
    assert (observation.host, observation.port) == ("127.0.0.1", PERSONAL_TARGET_PORT)
    assert observation.server_version_num == 180004
    assert observation.system_schemas == _TARGET_SCHEMAS
    assert observation.extensions == ("plpgsql",)
    assert observation.empty_database is True
    assert observation.clean_qualified is False
    assert connection.lifecycle == []
    assert connection.statements
    assert all(statement.startswith("SELECT") for statement in connection.statements)
    assert all("alembic_version" not in statement for statement in connection.statements)
    assert all("platform." not in statement for statement in connection.statements)


def test_personal_target_observation_rejects_session_temp_schemas(tmp_path: Path) -> None:
    _, intent = _target_intent(tmp_path)
    connection = _PersonalTargetConnection(
        schemas=(
            "information_schema",
            "pg_catalog",
            "pg_temp_5",
            "pg_toast",
            "pg_toast_temp_5",
            "public",
        )
    )

    with pytest.raises(ContractError, match="application schema"):
        _observe_target(connection, intent)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"current_user": "other_reader"}, "role differs"),
        ({"session_user": "other_reader"}, "current/session"),
        ({"database": "other_test"}, "dedicated TEST database"),
        ({"host": "127.0.0.2"}, "127.0.0.1:63372"),
        ({"port": 63371}, "127.0.0.1:63372"),
        ({"database_oid": 9}, "database oid"),
        ({"system_identifier": "11111"}, "cluster identity"),
        ({"data_directory": "D:/elsewhere/cluster"}, "data directory"),
    ],
)
def test_personal_target_observation_rejects_wrong_observed_identity(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    _, intent = _target_intent(tmp_path)
    connection = _PersonalTargetConnection(**changes)

    with pytest.raises(EnvironmentError, match=message):
        _observe_target(connection, intent)
    if "system_identifier" not in changes and "data_directory" not in changes:
        assert not any("pg_control_system" in statement for statement in connection.statements)


def test_personal_target_observation_rejects_the_application_read_identity(
    tmp_path: Path,
) -> None:
    _, intent = _target_intent(tmp_path)
    connection = _PersonalTargetConnection(current_user="ts_test")

    with pytest.raises(EnvironmentError, match="application role"):
        _observe_target(connection, intent, expected_role="ts_test")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"autocommit": True}, "non-autocommit"),
        ({"status": TransactionStatus.IDLE}, "active PostgreSQL transaction"),
        ({"read_only": "off"}, "repeatable-read read-only"),
        ({"isolation": "read committed"}, "repeatable-read read-only"),
    ],
)
def test_personal_target_observation_requires_a_read_only_snapshot(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    _, intent = _target_intent(tmp_path)
    connection = _PersonalTargetConnection(**changes)

    with pytest.raises(ContractError, match=message):
        _observe_target(connection, intent)


def test_personal_target_observation_requires_designated_identity_arguments(
    tmp_path: Path,
) -> None:
    _, intent = _target_intent(tmp_path)

    for role in ("", "   "):
        with pytest.raises(ContractError, match="caller-designated"):
            _observe_target(_PersonalTargetConnection(), intent, expected_role=role)
    for oid in (0, -1, True):
        with pytest.raises(ContractError, match="positive caller-designated database oid"):
            _observe_target(_PersonalTargetConnection(), intent, expected_database_oid=oid)


def test_personal_target_observation_rejects_resealed_or_mismatched_draft(
    tmp_path: Path,
) -> None:
    _, intent = _target_intent(tmp_path)
    connection = _PersonalTargetConnection()
    tampered = intent.model_copy(update={"intent_sha256": "0" * 64})

    with pytest.raises(IntegrityFailure, match="digest mismatch"):
        _observe_target(connection, tampered)

    source = intent.source.resource
    expected = _target_resource(intent.target.nonce)
    mismatches = (
        expected.model_copy(
            update={"cluster": expected.cluster.model_copy(update={"port": 63371})}
        ),
        expected.model_copy(
            update={
                "cluster": expected.cluster.model_copy(
                    update={"data_directory": source.cluster.data_directory}
                )
            }
        ),
        expected.model_copy(
            update={"cas": expected.cas.model_copy(update={"root": source.cas.root})}
        ),
        expected.model_copy(
            update={"database": expected.database.model_copy(update={"name": "other_test"})}
        ),
        expected.model_copy(
            update={
                "cluster": expected.cluster.model_copy(
                    update={"system_identifier": source.cluster.system_identifier}
                )
            }
        ),
        expected.model_copy(update={"incarnation": source.incarnation}),
        expected.model_copy(update={"incarnation": str(uuid4())}),
    )
    for target in mismatches:
        with pytest.raises(ContractError):
            _observe_target(connection, intent, expected=target)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schemas": (*_TARGET_SCHEMAS, "app")}, "application schema"),
        ({"schemas": (*_TARGET_SCHEMAS, "pg_temp_evil")}, "application schema"),
        ({"relations": (("public", "portfolio"),)}, "application relations"),
        ({"relations": (("pg_catalog", "extra_relation"),)}, "application relations"),
        ({"routines": (("public", "rebuild_state"),)}, "application functions"),
        ({"types": (("public", "mood"),)}, "application types"),
        ({"extensions": ("plpgsql", "hstore")}, "non-default extension"),
        ({"extension_oid": 17000}, "non-default extension"),
        ({"default_acls": 1}, "default privileges"),
        ({"non_template_catalog": True}, "non-template catalog objects"),
    ],
)
def test_personal_target_observation_rejects_application_catalog_objects(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    _, intent = _target_intent(tmp_path)
    connection = _PersonalTargetConnection(**changes)

    with pytest.raises(ContractError, match=message):
        _observe_target(connection, intent)


@pytest.mark.parametrize("missing", _TARGET_SCHEMAS)
def test_personal_target_observation_requires_default_system_schemas(
    tmp_path: Path, missing: str
) -> None:
    _, intent = _target_intent(tmp_path)
    connection = _PersonalTargetConnection(
        schemas=tuple(name for name in _TARGET_SCHEMAS if name != missing)
    )

    with pytest.raises(ContractError, match="default system schema"):
        _observe_target(connection, intent)


def test_personal_target_observation_requires_default_extension(tmp_path: Path) -> None:
    _, intent = _target_intent(tmp_path)
    connection = _PersonalTargetConnection(extensions=())

    with pytest.raises(ContractError, match="default plpgsql"):
        _observe_target(connection, intent)


@pytest.fixture
def personal_target_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    pgdata = target_root / "cluster"
    cas_root = target_root / "storage" / "objects"
    staging = tmp_path / "backup-staging"
    for path in (
        source_root / "cluster",
        source_root / "storage" / "objects",
        pgdata,
        cas_root,
        staging,
    ):
        path.mkdir(parents=True, exist_ok=True)
    (pgdata / "PG_VERSION").write_bytes(b"18\n")

    source_pure = PureWindowsPath(source_root.as_posix())
    target_pure = PureWindowsPath(target_root.as_posix())
    monkeypatch.setattr(recovery_contracts_module, "_PERSONAL_SOURCE_ROOT", source_pure)
    monkeypatch.setattr(recovery_contracts_module, "PERSONAL_TARGET_ROOT", target_pure)
    monkeypatch.setattr(
        recovery_contracts_module, "PERSONAL_TARGET_PGDATA", target_pure / "cluster"
    )
    monkeypatch.setattr(
        recovery_contracts_module,
        "PERSONAL_TARGET_CAS_ROOT",
        target_pure / "storage" / "objects",
    )
    monkeypatch.setattr(recovery_module, "PERSONAL_TARGET_ROOT", target_pure)
    monkeypatch.setattr(recovery_module, "PERSONAL_TARGET_PGDATA", target_pure / "cluster")
    monkeypatch.setattr(
        recovery_module,
        "PERSONAL_TARGET_CAS_ROOT",
        target_pure / "storage" / "objects",
    )
    return SimpleNamespace(
        source_root=source_root,
        target_root=target_root,
        pgdata=pgdata,
        pgdata_identity=recovery_module._directory_file_identity(pgdata),
        cas_root=cas_root,
        staging=staging,
    )


def _storage_subject(
    tmp_path: Path,
) -> tuple[PersonalTargetCreationIntent, ResourceIdentity]:
    _, intent = _target_intent(tmp_path)
    expected = _target_resource(intent.target.nonce)
    cas_identity = recovery_module._directory_file_identity(Path(expected.cas.root))
    return intent, expected.model_copy(
        update={"cas": expected.cas.model_copy(update={"file_identity": cas_identity})}
    )


def _observe_storage(
    intent: PersonalTargetCreationIntent,
    expected: ResourceIdentity,
    storage: SimpleNamespace,
    *,
    root_identity: str | None = None,
    staging: Path | None = None,
) -> PersonalTargetStorageObservation:
    identity = (
        recovery_module._directory_file_identity(storage.target_root)
        if root_identity is None
        else root_identity
    )
    return observe_personal_target_storage(
        intent=intent,
        expected=expected,
        expected_root_identity=identity,
        expected_pgdata_identity=storage.pgdata_identity,
        backup_staging=storage.staging if staging is None else staging,
    )


def test_personal_target_storage_observation_accepts_fixed_empty_target(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))

    observation = _observe_storage(intent, expected, personal_target_storage)

    after = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))
    assert before == after
    assert isinstance(observation, PersonalTargetStorageObservation)
    assert observation.intent_sha256 == intent.intent_sha256
    assert observation.resource_incarnation == intent.target.nonce
    assert Path(observation.root) == personal_target_storage.target_root
    assert Path(observation.pgdata) == personal_target_storage.pgdata
    assert Path(observation.cas_root) == personal_target_storage.cas_root
    assert observation.root_file_identity == recovery_module._directory_file_identity(
        personal_target_storage.target_root
    )
    assert observation.pgdata_file_identity == recovery_module._directory_file_identity(
        personal_target_storage.pgdata
    )
    assert observation.cas_file_identity == expected.cas.file_identity
    assert observation.cas_file_identity == recovery_module._directory_file_identity(
        personal_target_storage.cas_root
    )
    assert observation.cas_nonce == expected.cas.nonce
    assert observation.pg_version == 18
    assert observation.cas_object_count == 0
    assert observation.cas_total_bytes == 0
    assert observation.empty_cas is True
    assert observation.clean_qualified is False
    assert (personal_target_storage.pgdata / "PG_VERSION").read_bytes() == b"18\n"
    assert not any(personal_target_storage.cas_root.iterdir())


def test_personal_target_storage_rejects_nonempty_cas(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    content = b"synthetic target object"
    digest = hashlib.sha256(content).hexdigest()
    target = personal_target_storage.cas_root / "sha256" / digest[:2] / digest
    target.parent.mkdir(parents=True)
    target.write_bytes(content)

    with pytest.raises(ContractError, match="not empty"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_unknown_cas_path(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    (personal_target_storage.cas_root / "unexpected").write_bytes(b"x")

    with pytest.raises(IntegrityFailure, match="unknown object path"):
        _observe_storage(intent, expected, personal_target_storage)


@pytest.mark.parametrize("member", ["root", "pgdata", "cas_root"])
def test_personal_target_storage_rejects_linked_target_member(
    tmp_path: Path, personal_target_storage: SimpleNamespace, member: str
) -> None:
    intent, expected = _storage_subject(tmp_path)
    path = {
        "root": personal_target_storage.target_root,
        "pgdata": personal_target_storage.pgdata,
        "cas_root": personal_target_storage.cas_root,
    }[member]
    real = path.with_name(path.name + "-real")
    path.rename(real)
    _make_directory_link(real, path)

    with pytest.raises(PathError, match="links are forbidden"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_root_identity_mismatch(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    actual = recovery_module._directory_file_identity(personal_target_storage.target_root)
    wrong = "0:0" if actual != "0:0" else "0:1"

    with pytest.raises(IntegrityFailure, match="identity differs"):
        _observe_storage(intent, expected, personal_target_storage, root_identity=wrong)


def test_personal_target_storage_rejects_pgdata_replaced_before_observation(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    pgdata = personal_target_storage.pgdata
    pgdata.rename(pgdata.with_name("original-cluster"))
    pgdata.mkdir()
    (pgdata / "PG_VERSION").write_bytes(b"18\n")

    with pytest.raises(IntegrityFailure, match="PGDATA.*identity changed"):
        _observe_storage(intent, expected, personal_target_storage)


@pytest.mark.parametrize(
    "member", ["source PGDATA", "source CAS root", "independent backup staging"]
)
def test_personal_target_storage_rejects_isolation_directory_drift(
    tmp_path: Path,
    personal_target_storage: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    member: str,
) -> None:
    intent, expected = _storage_subject(tmp_path)
    protected = {
        "source PGDATA": Path(intent.source.resource.cluster.data_directory),
        "source CAS root": Path(intent.source.resource.cas.root),
        "independent backup staging": personal_target_storage.staging,
    }[member]
    original = recovery_module._cas_inventory

    def inventory_then_swap(root: Path, *, strict: bool) -> tuple[list[CASObject], int]:
        result = original(root, strict=strict)
        protected.rename(protected.with_name(protected.name + "-original"))
        protected.mkdir()
        return result

    monkeypatch.setattr(recovery_module, "_cas_inventory", inventory_then_swap)
    with pytest.raises(IntegrityFailure, match=f"{member}.*identity changed"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_root_identity_drift(
    tmp_path: Path,
    personal_target_storage: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    intent, expected = _storage_subject(tmp_path)
    original = recovery_module._cas_inventory

    def inventory_then_swap(root: Path, *, strict: bool) -> tuple[list[CASObject], int]:
        objects = original(root, strict=strict)
        target_root = personal_target_storage.target_root
        target_root.rename(target_root.with_name("target-moved"))
        target_root.mkdir()
        return objects

    monkeypatch.setattr(recovery_module, "_cas_inventory", inventory_then_swap)
    with pytest.raises(IntegrityFailure, match="identity changed"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_pg_version_swap_on_open(
    tmp_path: Path,
    personal_target_storage: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    intent, expected = _storage_subject(tmp_path)
    version = personal_target_storage.pgdata / "PG_VERSION"
    original_open = Path.open
    replacement = version.with_name("replacement-version")
    replacement.write_bytes(b"18\n")

    def open_after_swap(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == version:
            version.rename(version.with_name("original-version"))
            replacement.rename(version)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_after_swap)
    with pytest.raises(IntegrityFailure, match="PG_VERSION identity changed"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rechecks_pg_version_after_cas_enumeration(
    tmp_path: Path,
    personal_target_storage: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    intent, expected = _storage_subject(tmp_path)
    version = personal_target_storage.pgdata / "PG_VERSION"
    inventory = recovery_module._cas_inventory

    def inventory_then_change(root: Path, *, strict: bool) -> tuple[list[CASObject], int]:
        result = inventory(root, strict=strict)
        version.write_bytes(b"17\n")
        return result

    monkeypatch.setattr(recovery_module, "_cas_inventory", inventory_then_change)
    with pytest.raises(IntegrityFailure, match="PG_VERSION is not exactly 18"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_pgdata_swap_during_final_version_read(
    tmp_path: Path,
    personal_target_storage: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    intent, expected = _storage_subject(tmp_path)
    read_version = recovery_module._personal_target_pg_version
    reads = 0

    def read_after_swap(pgdata: Path) -> Literal[18]:
        nonlocal reads
        reads += 1
        if reads == 2:
            pgdata.rename(pgdata.with_name("original-pgdata"))
            pgdata.mkdir()
            (pgdata / "PG_VERSION").write_bytes(b"18\n")
        return read_version(pgdata)

    monkeypatch.setattr(recovery_module, "_personal_target_pg_version", read_after_swap)
    with pytest.raises(IntegrityFailure, match="PGDATA.*identity changed"):
        _observe_storage(intent, expected, personal_target_storage)


@pytest.mark.parametrize("content", [b"17\n", b"18x", b"", b"18\n\n", b"19\r\n"])
def test_personal_target_storage_rejects_wrong_pg_version(
    tmp_path: Path, personal_target_storage: SimpleNamespace, content: bytes
) -> None:
    intent, expected = _storage_subject(tmp_path)
    (personal_target_storage.pgdata / "PG_VERSION").write_bytes(content)

    with pytest.raises(IntegrityFailure, match="PG_VERSION"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_missing_pg_version(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    (personal_target_storage.pgdata / "PG_VERSION").unlink()

    with pytest.raises(IntegrityFailure, match="must be a regular file"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_directory_pg_version(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    version = personal_target_storage.pgdata / "PG_VERSION"
    version.unlink()
    version.mkdir()

    with pytest.raises(IntegrityFailure, match="must be a regular file"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_linked_pg_version(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    version = personal_target_storage.pgdata / "PG_VERSION"
    real = personal_target_storage.pgdata / "version-real"
    version.unlink()
    real.mkdir()
    _make_directory_link(real, version)

    with pytest.raises(IntegrityFailure, match="must be a regular file"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_staging_inside_target(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)
    staging = personal_target_storage.target_root / "backup-staging"
    staging.mkdir()

    with pytest.raises(PathError, match="overlaps"):
        _observe_storage(intent, expected, personal_target_storage, staging=staging)


def test_personal_target_storage_rejects_physically_aliased_staging(
    tmp_path: Path,
    personal_target_storage: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    intent, expected = _storage_subject(tmp_path)
    original = recovery_module._directory_file_identity
    root_identity = original(personal_target_storage.target_root)

    def alias_identity(path: Path) -> str:
        if path == personal_target_storage.staging:
            return root_identity
        return original(path)

    monkeypatch.setattr(recovery_module, "_directory_file_identity", alias_identity)
    with pytest.raises(PathError, match="physically overlaps"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_physically_aliased_source(
    tmp_path: Path,
    personal_target_storage: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    intent, expected = _storage_subject(tmp_path)
    source_pgdata = Path(intent.source.resource.cluster.data_directory)
    original = recovery_module._directory_file_identity
    root_identity = original(personal_target_storage.target_root)

    def alias_identity(path: Path) -> str:
        if path == source_pgdata:
            return root_identity
        return original(path)

    monkeypatch.setattr(recovery_module, "_directory_file_identity", alias_identity)
    with pytest.raises(PathError, match="physically overlaps"):
        _observe_storage(intent, expected, personal_target_storage)


def test_personal_target_storage_rejects_wrong_resource(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, _expected = _storage_subject(tmp_path)
    wrong = _target_resource(str(uuid4()))

    with pytest.raises(ContractError, match="incarnation"):
        _observe_storage(intent, wrong, personal_target_storage)


def test_personal_target_storage_rejects_invalid_root_identity(
    tmp_path: Path, personal_target_storage: SimpleNamespace
) -> None:
    intent, expected = _storage_subject(tmp_path)

    with pytest.raises(ContractError, match="physical identity"):
        _observe_storage(intent, expected, personal_target_storage, root_identity="not-an-identity")


def test_personal_target_storage_rejects_abnormal_cas_enumeration(
    tmp_path: Path,
    personal_target_storage: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    intent, expected = _storage_subject(tmp_path)

    def failing_walk(
        root: str, *, followlinks: bool, onerror: Callable[[OSError], None]
    ) -> Iterator[tuple[str, list[str], list[str]]]:
        assert followlinks is False
        onerror(OSError("denied"))
        return iter(())

    monkeypatch.setattr(os, "walk", failing_walk)
    with pytest.raises(IntegrityFailure, match="enumeration failed"):
        _observe_storage(intent, expected, personal_target_storage)


_PG_DUMP_ROLE = "t18p_operator"
_PG_DUMP_PASSWORD = "synthetic-pg-dump-password"
_PG_DUMP_SNAPSHOT = "00000003-0000001B-1"
_PG_DUMP_ROOT = Path("C:/" if os.name == "nt" else "/")
_PG_DUMP_BIN = _PG_DUMP_ROOT / "PG18" / "bin"
_PG_DUMP_CA = _PG_DUMP_ROOT / "release-credentials" / "ca.crt"
_PG_DUMP_CERT = _PG_DUMP_CA.with_name("client.crt")
_PG_DUMP_KEY = _PG_DUMP_CA.with_name("client.key")
_PG_DUMP_CALLER_ENVIRONMENT = {
    "PATH": "C:\\Windows\\System32",
    "PGHOST": "localhost",
    "PGHOSTADDR": "localhost",
    "PGPORT": "5432",
    "PGDATABASE": "other",
    "PGUSER": "other",
    "PGPASSWORD": "stale-password",
    "PGSSLMODE": "disable",
    "PGSSLROOTCERT": "C:\\stale\\ca.crt",
    "PGOPTIONS": "-c search_path=public",
    "PGPASSFILE": "C:\\stale\\pgpass.conf",
    "TS_T05_PG_BIN": "C:\\stale\\pg18",
}


def _pg_dump_inputs() -> dict[str, Any]:
    return {
        "binary": _PG_DUMP_BIN,
        "role": _PG_DUMP_ROLE,
        "password": _PG_DUMP_PASSWORD,
        "ca_file": _PG_DUMP_CA,
        "certificate_file": _PG_DUMP_CERT,
        "private_key_file": _PG_DUMP_KEY,
        "snapshot_id": _PG_DUMP_SNAPSHOT,
        "base_environment": _PG_DUMP_CALLER_ENVIRONMENT,
    }


def _pg_dump_plan() -> _PgDumpLaunchPlan:
    return _pg_dump_launch_plan(**_pg_dump_inputs())


def test_pg_dump_launch_plan_fixes_argv_and_drops_caller_pg_environment() -> None:
    plan = _pg_dump_plan()
    executable = "pg_dump.exe" if os.name == "nt" else "pg_dump"

    assert plan.argv == (
        str(_PG_DUMP_BIN / executable),
        "--format=custom",
        "--no-password",
        "--snapshot",
        _PG_DUMP_SNAPSHOT,
        "--host",
        "127.0.0.1",
        "--port",
        "63371",
        "--username",
        _PG_DUMP_ROLE,
        "--dbname",
        "ai_investment_test",
    )
    assert not {"--file", "--no-owner", "--no-acl", "--no-data", "--no-sequences"}.intersection(
        plan.argv
    )

    environment = plan.environment.as_dict()
    assert environment["PATH"] == "C:\\Windows\\System32"
    assert environment["PGPASSWORD"] == _PG_DUMP_PASSWORD
    assert environment["PGHOSTADDR"] == "127.0.0.1"
    assert environment["PGCONNECT_TIMEOUT"] == "10"
    assert environment["PGAPPNAME"] == "t18-main-pg-dump"
    assert environment["PGOPTIONS"] == (
        "-c default_transaction_read_only=on -c search_path=pg_catalog"
    )
    assert environment["PGSSLMODE"] == "verify-full"
    assert environment["PGSSLROOTCERT"] == str(_PG_DUMP_CA)
    assert environment["PGSSLCERT"] == str(_PG_DUMP_CERT)
    assert environment["PGSSLKEY"] == str(_PG_DUMP_KEY)
    assert environment["PGSSLCERTMODE"] == "require"
    assert environment["PGGSSENCMODE"] == "disable"
    assert environment["PGCHANNELBINDING"] == "require"

    # Only the fixed endpoint, database and TLS material may reach the child.
    for name in (
        "PGHOST",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGPASSFILE",
        "TS_T05_PG_BIN",
    ):
        assert name not in environment
    assert "localhost" not in environment.values()


def test_pg_dump_launch_plan_keeps_secrets_out_of_argv_and_repr() -> None:
    plan = _pg_dump_plan()
    argv = "\n".join(plan.argv)

    assert _PG_DUMP_PASSWORD not in argv
    assert str(_PG_DUMP_CA) not in argv
    assert str(_PG_DUMP_CERT) not in argv
    assert str(_PG_DUMP_KEY) not in argv
    for text in (repr(plan), repr(plan.environment), str(plan.environment)):
        assert _PG_DUMP_PASSWORD not in text
        assert str(_PG_DUMP_CA.parent) not in text
        assert "PGPASSWORD" not in text
        assert "<redacted>" in text


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("binary", PureWindowsPath("PG18/bin")),
        ("binary", ""),
        ("binary", 3),
        ("binary", "/usr/pgsql/bin" if os.name == "nt" else r"C:\PG18\bin"),
        ("role", ""),
        ("role", "t18p_operator; DROP ROLE x"),
        ("role", "-h"),
        ("role", "operator name"),
        ("password", ""),
        ("password", "secret\x00value"),
        ("snapshot_id", ""),
        ("snapshot_id", "not-a-snapshot"),
        ("snapshot_id", "1-2-3 --file=x"),
        ("ca_file", PureWindowsPath("ca.crt")),
        ("ca_file", PureWindowsPath("C:/release-credentials/../ca.crt")),
        ("ca_file", "C:/release-credentials/ca\n.crt"),
        ("certificate_file", PureWindowsPath("\\\\server\\share\\client.crt")),
        ("private_key_file", "release-credentials/client.key"),
    ],
)
def test_pg_dump_launch_plan_rejects_unqualified_inputs(field: str, value: object) -> None:
    inputs = _pg_dump_inputs()
    inputs[field] = value

    with pytest.raises(ValueError):
        _pg_dump_launch_plan(**inputs)


def test_pg_dump_launch_plan_errors_never_echo_rejected_inputs() -> None:
    inputs = _pg_dump_inputs()
    inputs["ca_file"] = "C:/secret-location/ca.crt/../ca.crt"

    with pytest.raises(ValueError) as recorded:
        _pg_dump_launch_plan(**inputs)

    assert "secret-location" not in str(recorded.value)


_PG_DUMP_ARCHIVE_BYTES = b"PGDMP" + b"synthetic-custom-archive"


def _pg_dump_archive_plan(code: str) -> _PgDumpLaunchPlan:
    environment = _pg_dump_plan().environment.as_dict()
    environment["PATH"] = os.environ.get("PATH", environment.get("PATH", ""))
    for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE"):
        if key in os.environ:
            environment[key] = os.environ[key]
    return _PgDumpLaunchPlan(
        argv=(sys.executable, "-c", code),
        environment=_PgDumpEnvironment(environment),
    )


def test_pg_dump_archive_stages_and_publishes_fixed_members(tmp_path: Path) -> None:
    staging = tmp_path / "set"
    staging.mkdir()
    code = (
        "import sys\n"
        "assert sys.stdin.buffer.read() == b''\n"
        f"sys.stdout.buffer.write({_PG_DUMP_ARCHIVE_BYTES!r})\n"
    )

    artifact = _run_pg_dump_archive(
        _pg_dump_archive_plan(code),
        staging,
        byte_limit=len(_PG_DUMP_ARCHIVE_BYTES),
        timeout=60,
    )

    assert artifact == DatabaseArtifact(
        file="db.dump",
        format="custom",
        sha256=hashlib.sha256(_PG_DUMP_ARCHIVE_BYTES).hexdigest(),
        size=len(_PG_DUMP_ARCHIVE_BYTES),
    )
    assert (staging / "db.dump").read_bytes() == _PG_DUMP_ARCHIVE_BYTES
    assert [path.name for path in staging.iterdir()] == ["db.dump"]


@pytest.mark.parametrize(
    ("byte_limit", "timeout"),
    [
        (0, 30),
        (-1, 30),
        (True, 30),
        (1024, 0),
        (1024, -1),
        (1024, float("nan")),
        (1024, float("inf")),
        (1024, 10**100),
        (1024, True),
    ],
)
def test_pg_dump_archive_rejects_invalid_limits(
    tmp_path: Path, byte_limit: int, timeout: float
) -> None:
    staging = tmp_path / "set"
    staging.mkdir()

    with pytest.raises(ContractError):
        _run_pg_dump_archive(
            _pg_dump_archive_plan("pass"),
            staging,
            byte_limit=byte_limit,
            timeout=timeout,
        )
    assert list(staging.iterdir()) == []


@pytest.mark.parametrize("existing", ["db.dump.partial", "db.dump"])
def test_pg_dump_archive_never_overwrites_existing_members(tmp_path: Path, existing: str) -> None:
    staging = tmp_path / "set"
    staging.mkdir()
    preserved = staging / existing
    preserved.write_bytes(b"preserved")
    marker = tmp_path / "launched"
    code = f"open({str(marker)!r}, 'w').close()"

    with pytest.raises(ContractError):
        _run_pg_dump_archive(
            _pg_dump_archive_plan(code),
            staging,
            byte_limit=1024,
            timeout=30,
        )

    assert preserved.read_bytes() == b"preserved"
    assert not marker.exists()
    assert sorted(path.name for path in staging.iterdir()) == [existing]


def test_pg_dump_archive_requires_absolute_existing_staging(tmp_path: Path) -> None:
    plan = _pg_dump_archive_plan("pass")

    with pytest.raises(PathError):
        _run_pg_dump_archive(plan, Path("relative-set"), byte_limit=1024, timeout=30)
    with pytest.raises(PathError):
        _run_pg_dump_archive(plan, tmp_path / "missing", byte_limit=1024, timeout=30)


@pytest.mark.parametrize("replace_file", [True, False])
def test_pg_dump_archive_rejects_same_size_partial_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replace_file: bool
) -> None:
    from trading_system.platform import recovery as recovery_module

    staging = tmp_path / "set"
    staging.mkdir()
    partial = staging / "db.dump.partial"
    code = f"import sys; sys.stdout.buffer.write({_PG_DUMP_ARCHIVE_BYTES!r})"
    original = recovery_module._verify_directory_identity
    checked = 0

    def verify(path: Path, expected: str, label: str) -> None:
        nonlocal checked
        original(path, expected, label)
        checked += 1
        if checked != 2:
            return
        wrong = b"x" * len(_PG_DUMP_ARCHIVE_BYTES)
        if replace_file:
            replacement = staging / "replacement"
            replacement.write_bytes(wrong)
            replacement.replace(partial)
        else:
            partial.write_bytes(wrong)

    monkeypatch.setattr(recovery_module, "_verify_directory_identity", verify)
    with pytest.raises(IntegrityFailure, match="identity or bytes changed"):
        _run_pg_dump_archive(_pg_dump_archive_plan(code), staging, byte_limit=1024, timeout=30)

    assert partial.is_file()
    assert not (staging / "db.dump").exists()


def test_pg_dump_archive_returns_when_stop_fails_with_an_open_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staging = tmp_path / "set"
    staging.mkdir()
    read_descriptor, write_descriptor = os.pipe()

    class UnreapableChild:
        stdout = os.fdopen(read_descriptor, "rb")

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            raise OSError("simulated inability to stop")

        def wait(self, timeout: float) -> int:
            raise subprocess.TimeoutExpired("fake pg_dump", timeout)

    child = UnreapableChild()
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: child)
    try:
        with pytest.raises(ToolFailure, match="could not be reaped"):
            _run_pg_dump_archive(
                _pg_dump_archive_plan("pass"), staging, byte_limit=1024, timeout=0.05
            )
        assert child.stdout.closed
        assert (staging / "db.dump.partial").is_file()
        assert not (staging / "db.dump").exists()
    finally:
        os.close(write_descriptor)


def test_pg_dump_archive_refuses_publication_after_slow_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    staging = tmp_path / "set"
    staging.mkdir()
    code = f"import sys; sys.stdout.buffer.write({_PG_DUMP_ARCHIVE_BYTES!r})"
    original_fsync = os.fsync
    elapsed_offset = 0.0

    def delayed_fsync(descriptor: int) -> None:
        nonlocal elapsed_offset
        original_fsync(descriptor)
        elapsed_offset = 60.0

    monkeypatch.setattr(
        recovery_module,
        "time",
        SimpleNamespace(monotonic=lambda: time.monotonic() + elapsed_offset, sleep=time.sleep),
    )
    monkeypatch.setattr(os, "fsync", delayed_fsync)
    with pytest.raises(ToolFailure, match="wait limit"):
        _run_pg_dump_archive(_pg_dump_archive_plan(code), staging, byte_limit=1024, timeout=30)

    assert (staging / "db.dump.partial").read_bytes() == _PG_DUMP_ARCHIVE_BYTES
    assert not (staging / "db.dump").exists()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import sys; sys.stdout.buffer.write(b'no-magic')", "PGDMP"),
        ("pass", "PGDMP"),
        ("import sys; sys.stdout.buffer.write(b'PGDMPtail'); sys.exit(3)", "exit=3"),
    ],
)
def test_pg_dump_archive_requires_clean_pgdmp_child(
    tmp_path: Path, code: str, expected: str
) -> None:
    staging = tmp_path / "set"
    staging.mkdir()

    with pytest.raises(ToolFailure) as recorded:
        _run_pg_dump_archive(
            _pg_dump_archive_plan(code),
            staging,
            byte_limit=1024,
            timeout=60,
        )

    message = str(recorded.value)
    assert "RECOVERY_TOOL_FAILED" in message
    assert expected in message
    assert _PG_DUMP_PASSWORD not in message
    assert str(_PG_DUMP_CA) not in message
    assert (staging / "db.dump.partial").is_file()
    assert not (staging / "db.dump").exists()


def test_pg_dump_archive_byte_limit_leaves_bounded_partial(tmp_path: Path) -> None:
    staging = tmp_path / "set"
    staging.mkdir()
    code = (
        "import sys, time\n"
        "out = sys.stdout.buffer\n"
        "out.write(b'PGDMP' + b'a' * 1000)\n"
        "out.flush()\n"
        "time.sleep(0.3)\n"
        "out.write(b'b' * 1000)\n"
        "out.flush()\n"
        "time.sleep(30)\n"
    )

    with pytest.raises(ToolFailure, match="byte limit"):
        _run_pg_dump_archive(
            _pg_dump_archive_plan(code),
            staging,
            byte_limit=1500,
            timeout=60,
        )

    partial = staging / "db.dump.partial"
    assert partial.is_file()
    assert 0 < partial.stat().st_size <= 1500
    assert not (staging / "db.dump").exists()


def test_pg_dump_archive_timeout_terminates_and_reaps_child(tmp_path: Path) -> None:
    from tests import t18a_support as support

    staging = tmp_path / "set"
    staging.mkdir()
    pid_file = tmp_path / "child.pid"
    code = (
        "import os, sys, time\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "sys.stdout.buffer.write(b'PGDMP')\n"
        "sys.stdout.buffer.flush()\n"
        "time.sleep(30)\n"
    )

    started = time.monotonic()
    with pytest.raises(ToolFailure, match="wait limit"):
        _run_pg_dump_archive(
            _pg_dump_archive_plan(code),
            staging,
            byte_limit=1024,
            timeout=0.5,
        )

    assert time.monotonic() - started < 15
    pid = int(pid_file.read_text(encoding="utf-8"))
    state = support.process_identity(pid)
    assert state is not None and state[0] in {"ABSENT", "EXITED"}
    assert (staging / "db.dump.partial").read_bytes() == b"PGDMP"
    assert not (staging / "db.dump").exists()


def _capture_inputs(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    staging = tmp_path / "set"
    staging.mkdir(exist_ok=True)
    inputs: dict[str, Any] = {
        "expected_role": _PG_DUMP_ROLE,
        "expected_database_oid": 7,
        "expected_revision": "0025_learning_review",
        "binary": _PG_DUMP_BIN,
        "password": _PG_DUMP_PASSWORD,
        "ca_file": _PG_DUMP_CA,
        "certificate_file": _PG_DUMP_CERT,
        "private_key_file": _PG_DUMP_KEY,
        "staging": staging,
        "byte_limit": 1024,
        "timeout": 30,
        "base_environment": _PG_DUMP_CALLER_ENVIRONMENT,
    }
    inputs.update(overrides)
    return inputs


def test_personal_database_capture_orders_inventory_export_plan_and_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    events: list[str] = []
    connection = _PersonalSourceConnection(current_user=_PG_DUMP_ROLE, events=events)
    inventories: list[tuple[str, Any, dict[str, Any]]] = []
    _patch_personal_inventories(monkeypatch, inventories, events=events)

    collect = recovery_module.collect_personal_source_documents

    def collect_with_event(*args: Any, **kwargs: Any) -> PersonalSourceDocuments:
        events.append("collect-start")
        documents = collect(*args, **kwargs)
        events.append("collect-end")
        return documents

    monkeypatch.setattr(recovery_module, "collect_personal_source_documents", collect_with_event)
    launch_plan = recovery_module._pg_dump_launch_plan

    def plan_with_event(*args: Any, **kwargs: Any) -> _PgDumpLaunchPlan:
        events.append("plan")
        assert kwargs["snapshot_id"] == "00000003-0000001B-1"
        assert connection.info.transaction_status == TransactionStatus.INTRANS
        return launch_plan(*args, **kwargs)

    monkeypatch.setattr(recovery_module, "_pg_dump_launch_plan", plan_with_event)
    artifact = DatabaseArtifact(file="db.dump", format="custom", sha256="a" * 64, size=1)

    def run_with_event(
        plan: _PgDumpLaunchPlan,
        staging: str | Path,
        *,
        byte_limit: int,
        timeout: float,
    ) -> DatabaseArtifact:
        events.append("runner")
        assert plan.argv[plan.argv.index("--snapshot") + 1] == "00000003-0000001B-1"
        assert Path(staging) == tmp_path / "set"
        assert byte_limit == 2048
        assert timeout == 45
        assert connection.info.transaction_status == TransactionStatus.INTRANS
        return artifact

    monkeypatch.setattr(recovery_module, "_run_pg_dump_archive", run_with_event)

    result = _capture_personal_source_database(
        cast(psycopg.Connection[Any], connection),
        **_capture_inputs(tmp_path, byte_limit=2048, timeout=45),
    )

    assert result == _PersonalSourceCapture(
        documents=PersonalSourceDocuments(
            schema={"kind": "schema"},
            content={"kind": "content"},
            sequences={"kind": "sequences"},
            permissions={"kind": "permissions"},
        ),
        artifact=artifact,
    )
    assert events == [
        "collect-start",
        "schema",
        "content",
        "sequences",
        "permissions",
        "collect-end",
        "export",
        "plan",
        "runner",
    ]
    assert all(shared is connection for _, shared, _ in inventories)
    export_sql = "SELECT pg_catalog.pg_export_snapshot()"
    assert connection.statements.count(export_sql) == 1
    assert "virtualtransaction" in connection.statements[-1]
    assert sum("virtualtransaction" in statement for statement in connection.statements) == 4
    assert connection.autocommit is False
    assert connection.info.transaction_status == TransactionStatus.INTRANS
    assert connection.lifecycle == []


@pytest.mark.parametrize("drift", ["role", "database_oid", "revision"])
def test_personal_database_capture_rejects_identity_drift_before_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drift: str
) -> None:
    from trading_system.platform import recovery as recovery_module

    connection = _PersonalSourceConnection(
        current_user="t18p_other" if drift == "role" else _PG_DUMP_ROLE,
        database_oid=8 if drift == "database_oid" else 7,
        revisions=("0024_monitoring_reevaluation",)
        if drift == "revision"
        else ("0025_learning_review",),
    )
    _patch_personal_inventories(monkeypatch, [])
    launched: list[str] = []

    def unexpected(*args: Any, **kwargs: Any) -> Any:
        launched.append("unexpected")
        raise AssertionError("identity drift must not launch the archive")

    monkeypatch.setattr(recovery_module, "_pg_dump_launch_plan", unexpected)
    monkeypatch.setattr(recovery_module, "_run_pg_dump_archive", unexpected)

    with pytest.raises(EnvironmentError):
        _capture_personal_source_database(
            cast(psycopg.Connection[Any], connection), **_capture_inputs(tmp_path)
        )

    assert "SELECT pg_catalog.pg_export_snapshot()" not in connection.statements
    assert launched == []
    assert connection.lifecycle == []


def test_personal_database_capture_hides_export_failure_and_never_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    secret = "secret-dsn-snapshot-export"
    connection = _PersonalSourceConnection(
        current_user=_PG_DUMP_ROLE, export_snapshot=psycopg.Error(f"connection failure: {secret}")
    )
    _patch_personal_inventories(monkeypatch, [])
    launched: list[str] = []

    def unexpected(*args: Any, **kwargs: Any) -> Any:
        launched.append("unexpected")
        raise AssertionError("an export failure must not launch the archive")

    monkeypatch.setattr(recovery_module, "_pg_dump_launch_plan", unexpected)
    monkeypatch.setattr(recovery_module, "_run_pg_dump_archive", unexpected)

    with pytest.raises(IntegrityFailure, match="snapshot export failed") as recorded:
        _capture_personal_source_database(
            cast(psycopg.Connection[Any], connection), **_capture_inputs(tmp_path)
        )

    assert secret not in str(recorded.value)
    assert recorded.value.__cause__ is None
    assert launched == []
    assert connection.lifecycle == []
    assert connection.statements[-1] == "SELECT pg_catalog.pg_export_snapshot()"


def test_personal_database_capture_rejects_unqualified_exported_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    secret = "sensitive-snapshot-value"
    connection = _PersonalSourceConnection(
        current_user=_PG_DUMP_ROLE,
        export_snapshot=secret,
    )
    _patch_personal_inventories(monkeypatch, [])
    launched: list[str] = []

    def unexpected(*args: Any, **kwargs: Any) -> Any:
        launched.append("unexpected")
        raise AssertionError("an invalid snapshot must not launch the archive")

    monkeypatch.setattr(recovery_module, "_pg_dump_launch_plan", unexpected)
    monkeypatch.setattr(recovery_module, "_run_pg_dump_archive", unexpected)

    with pytest.raises(IntegrityFailure, match="snapshot id is invalid") as recorded:
        _capture_personal_source_database(
            cast(psycopg.Connection[Any], connection), **_capture_inputs(tmp_path)
        )

    assert secret not in str(recorded.value)
    assert recorded.value.__cause__ is None
    assert launched == []
    assert connection.lifecycle == []


def test_personal_database_capture_rechecks_active_transaction_before_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    connection = _PersonalSourceConnection(current_user=_PG_DUMP_ROLE)
    _patch_personal_inventories(monkeypatch, [])
    launch_plan = recovery_module._pg_dump_launch_plan

    def plan_then_idle(*args: Any, **kwargs: Any) -> _PgDumpLaunchPlan:
        plan = launch_plan(*args, **kwargs)
        connection.info.transaction_status = TransactionStatus.IDLE
        return plan

    monkeypatch.setattr(recovery_module, "_pg_dump_launch_plan", plan_then_idle)
    runner_calls: list[str] = []

    def unexpected_runner(*args: Any, **kwargs: Any) -> DatabaseArtifact:
        runner_calls.append("unexpected")
        raise AssertionError("an inactive transaction must not launch the archive")

    monkeypatch.setattr(recovery_module, "_run_pg_dump_archive", unexpected_runner)

    with pytest.raises(ContractError, match="transaction is no longer active"):
        _capture_personal_source_database(
            cast(psycopg.Connection[Any], connection), **_capture_inputs(tmp_path)
        )

    assert runner_calls == []
    assert connection.lifecycle == []


@pytest.mark.parametrize(
    ("change_after", "message", "should_launch"),
    [
        ("inventory", "during inventory collection", False),
        ("plan", "before archive launch", False),
        ("archive", "during archive capture", True),
    ],
)
def test_personal_database_capture_rejects_another_active_transaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change_after: str,
    message: str,
    should_launch: bool,
) -> None:
    from trading_system.platform import recovery as recovery_module

    connection = _PersonalSourceConnection(current_user=_PG_DUMP_ROLE)
    _patch_personal_inventories(monkeypatch, [])
    collect = recovery_module.collect_personal_source_documents
    build = recovery_module._pg_dump_launch_plan
    launches: list[bool] = []

    def collect_then_change(*args: Any, **kwargs: Any) -> PersonalSourceDocuments:
        documents = collect(*args, **kwargs)
        if change_after == "inventory":
            connection.virtual_transaction = "3/28"
        return documents

    def plan_then_change(*args: Any, **kwargs: Any) -> _PgDumpLaunchPlan:
        plan = build(*args, **kwargs)
        if change_after == "plan":
            connection.virtual_transaction = "3/28"
        return plan

    def run_then_change(*args: Any, **kwargs: Any) -> DatabaseArtifact:
        launches.append(True)
        if change_after == "archive":
            connection.virtual_transaction = "3/28"
        return DatabaseArtifact(file="db.dump", format="custom", sha256="a" * 64, size=1)

    monkeypatch.setattr(recovery_module, "collect_personal_source_documents", collect_then_change)
    monkeypatch.setattr(recovery_module, "_pg_dump_launch_plan", plan_then_change)
    monkeypatch.setattr(recovery_module, "_run_pg_dump_archive", run_then_change)

    with pytest.raises(IntegrityFailure, match=message):
        _capture_personal_source_database(
            cast(psycopg.Connection[Any], connection), **_capture_inputs(tmp_path)
        )

    assert bool(launches) is should_launch
    assert connection.info.transaction_status == TransactionStatus.INTRANS
    assert connection.lifecycle == []


_JOINT_READER_ROLE = "t18p_test_archive_reader"
_JOINT_CLOSED_AT = datetime(2026, 12, 6, 0, 0, 0, tzinfo=UTC)
_JOINT_STARTED_AT = _JOINT_CLOSED_AT + timedelta(seconds=1)
_JOINT_ENDED_AT = _JOINT_CLOSED_AT + timedelta(seconds=2)


def _joint_gate(tmp_path: Path, *, epoch: int = 3) -> GateSnapshot:
    nonce = str(uuid4())
    cluster = tmp_path / "cluster"
    cluster.mkdir()
    cas = tmp_path / "cas"
    cas.mkdir()
    cas_info = cas.stat()
    return GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state="CLOSED",
        epoch=epoch,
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
                file_identity=f"{cas_info.st_dev}:{cas_info.st_ino}",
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


def _joint_staging(tmp_path: Path) -> tuple[Path, str]:
    staging = tmp_path / "set"
    staging.mkdir()
    info = staging.stat()
    return staging, f"{info.st_dev}:{info.st_ino}"


def _joint_closed_event(gate: GateSnapshot, **overrides: Any) -> dict[str, Any]:
    kind = "INSTALL" if gate.epoch == 0 else "STATE_TRANSITION"
    event: dict[str, Any] = {
        "event_seq": 1,
        "result": "APPLIED",
        "event_kind": kind,
        "from_state": None if kind == "INSTALL" else "CLOSING",
        "to_state": "CLOSED",
        "expected_epoch": 0 if kind == "INSTALL" else gate.epoch - 1,
        "actual_epoch": gate.epoch,
        "resource_key": gate.resource.incarnation,
        "operation_key": gate.operation_id,
        "recorded_at": _JOINT_CLOSED_AT,
        "event_hash": "e" * 64,
    }
    event.update(overrides)
    return event


class _PersonalOperatorConnection:
    """Operator transaction stand-in for UTC, clock and history calls."""

    def __init__(
        self,
        *,
        timestamps: list[datetime] | None = None,
        zone: str = "UTC",
    ) -> None:
        self.zone = zone
        self.timestamps = None if timestamps is None else list(timestamps)
        self._clock_index = 0
        self.closed_at: datetime | None = None
        self.statements: list[str] = []

    def execute(self, statement: Any) -> _ClosureRows:
        statement_text = " ".join(str(statement).split())
        self.statements.append(statement_text)
        if statement_text == "SET LOCAL TIME ZONE 'UTC'":
            self.zone = "UTC"
            return _ClosureRows()
        if "clock_timestamp()" in statement_text:
            if self.timestamps is None:
                if self.closed_at is None:
                    raise AssertionError("gate history must be read before the clock")
                value = self.closed_at + timedelta(seconds=self._clock_index + 1)
            else:
                value = self.timestamps[self._clock_index]
            self._clock_index += 1
            return _ClosureRows([(self.zone, value)])
        raise AssertionError(f"unexpected operator SQL: {statement_text}")


def _patch_joint_hold(
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    *,
    enter_error: BaseException | None = None,
    exit_error: BaseException | None = None,
    on_enter: Callable[[], object] | None = None,
    history: Callable[[GateSnapshot], list[dict[str, Any]]] | list[dict[str, Any]] | None = None,
    timestamps: list[datetime] | None = None,
) -> SimpleNamespace:
    from trading_system.platform import recovery as recovery_module

    state: dict[str, Any] = {}
    operator = _PersonalOperatorConnection(timestamps=timestamps)
    read_calls: list[tuple[Any, ResourceIdentity]] = []

    def read_history(
        connection: Any, resource: ResourceIdentity
    ) -> tuple[GateSnapshot, list[dict[str, Any]]]:
        expected = state["gate"]
        read_calls.append((connection, resource))
        assert connection is operator
        if history is None:
            rows = [_joint_closed_event(expected)]
        elif callable(history):
            rows = history(expected)
        else:
            rows = list(history)
        for row in rows:
            if row.get("recorded_at") is not None:
                operator.closed_at = row["recorded_at"]
                break
        return expected, rows

    @contextmanager
    def hold(
        engine: Any, files: Any, digest: str, expected: GateSnapshot
    ) -> Iterator[_PersonalOperatorConnection]:
        state["gate"] = expected
        events.append("hold-open")
        if enter_error is not None:
            raise enter_error
        if on_enter is not None:
            on_enter()
        try:
            yield operator
        finally:
            events.append("hold-close")
            if exit_error is not None:
                raise exit_error

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    monkeypatch.setattr(recovery_module, "_read_history", read_history)
    return SimpleNamespace(operator=operator, read_calls=read_calls, state=state)


def _joint_reader(connection: _PersonalSourceConnection, events: list[str]) -> Any:
    @contextmanager
    def open_reader() -> Iterator[_PersonalSourceConnection]:
        events.append("reader-open")
        try:
            yield connection
        finally:
            connection.closed = True
            events.append("reader-close")

    return open_reader


def _joint_database(
    documents: PersonalSourceDocuments | None = None,
) -> _PersonalSourceCapture:
    return _PersonalSourceCapture(
        documents=PersonalSourceDocuments(
            schema={"kind": "schema"},
            content={"kind": "content"},
            sequences={"kind": "sequences"},
            permissions={"kind": "permissions"},
        )
        if documents is None
        else documents,
        artifact=DatabaseArtifact(
            file="db.dump",
            format="custom",
            sha256="d" * 64,
            size=len(_PG_DUMP_ARCHIVE_BYTES),
        ),
    )


def _joint_inputs(
    gate: GateSnapshot, staging: Path, staging_identity: str, **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "staging": staging,
        "staging_file_identity": staging_identity,
        "expected_reader_role": _JOINT_READER_ROLE,
        "expected_revision": "0025_learning_review",
        "database_byte_limit": 2048,
        "cas_byte_limit": 4096,
        "binary": _PG_DUMP_BIN,
        "password": _PG_DUMP_PASSWORD,
        "ca_file": _PG_DUMP_CA,
        "certificate_file": _PG_DUMP_CERT,
        "private_key_file": _PG_DUMP_KEY,
        "timeout": 30,
        "base_environment": _PG_DUMP_CALLER_ENVIRONMENT,
    }
    values.update(overrides)
    return values


def _joint_cas_object(root: Path, content: bytes) -> CASObject:
    digest = hashlib.sha256(content).hexdigest()
    key = f"sha256/{digest[:2]}/{digest}"
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return CASObject(key=key, sha256=digest, size=len(content))


def _joint_sql_closure(
    objects: tuple[CASObject, ...], *, revision: str = "0025_learning_review"
) -> dict[str, Any]:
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


def _owner_evidence_monitoring(
    *, revision: str = "0025_learning_review", empty: bool = True
) -> MonitoringHistoryIntegrity:
    if empty:
        return MonitoringHistoryIntegrity(revision, (), (), ())
    rule_ref = f"producer:rule@1#{'b' * 64}"
    return MonitoringHistoryIntegrity(
        revision,
        (rule_ref,),
        ("observation-1",),
        (
            VerifiedMonitoringTrigger(
                trigger_ref="trigger-1@1",
                observation_id="observation-1",
                rule_ref=rule_ref,
                previous_market_ref=None,
                current_market_ref="market-1@1",
                state_ref="state-1@0",
                content_sha256="c" * 64,
            ),
        ),
    )


def _unconsumed_main_record() -> VerifiedMonitoringMainRecord:
    return VerifiedMonitoringMainRecord(
        trigger_id="trigger-1",
        decision_id=None,
        state="UNCONSUMED",
        parent_run_id=None,
        parent_request_id=None,
        parent_attempt_id=None,
        parent_completion_id=None,
        child_state=None,
        child_run_id=None,
        child_publication_id=None,
    )


def _frozen_main_record() -> VerifiedMonitoringMainRecord:
    return VerifiedMonitoringMainRecord(
        trigger_id="trigger-2",
        decision_id="decision-1@1",
        state="FROZEN",
        parent_run_id="run-1",
        parent_request_id="request-1",
        parent_attempt_id=None,
        parent_completion_id=None,
        child_state="NOT_RECORDED",
        child_run_id=None,
        child_publication_id=None,
    )


def _owner_evidence_main(
    *,
    revision: str = "0025_learning_review",
    records: tuple[VerifiedMonitoringMainRecord, ...] = (),
) -> MonitoringMainHistoryIntegrity:
    return MonitoringMainHistoryIntegrity(revision, records)


def _owner_evidence_publications(
    *,
    revision: str = "0025_learning_review",
    published: tuple[PublishedLearningResult, ...] = (),
    unpublished: tuple[str, ...] = (),
) -> LearningPublicationIntegrity:
    return LearningPublicationIntegrity(revision, published, unpublished)


def _scheduler_evidence(
    *,
    revision: str = SCHEDULE_EVENTS_REVISION,
    timezone: str = "Asia/Shanghai",
    definitions: bool = False,
    main_history: MonitoringMainHistoryIntegrity | None = None,
    main_history_sha256: str | None = None,
) -> ScheduleSnapshotIntegrity:
    history = main_history or MonitoringMainHistoryIntegrity(revision, ())
    records = (
        (FrozenScheduleDefinition("schedule-1", 1, "a" * 64, _JOINT_CLOSED_AT),)
        if definitions
        else ()
    )
    completed = ScheduleCompletedDispositions(
        revision,
        (),
        ScheduleMainBindings(revision, ()),
        main_history_sha256 or history.sha256,
        main_history=history,
    )
    return ScheduleSnapshotIntegrity(
        bundle_version=SCHEDULE_SNAPSHOT_BUNDLE,
        revision=revision,
        source_admission_timezone=timezone,
        transaction=LearningOwnerTransactionIdentity(
            backend_pid=43,
            virtual_transaction="3/27",
            current_role=_JOINT_READER_ROLE,
            session_role=_JOINT_READER_ROLE,
        ),
        events=ScheduleEventInventory(
            revision,
            ScheduleEventSequence(revision, 0, False, None, 1),
            FrozenScheduleDefinitions(revision, records),
            (),
        ),
        triggers=ScheduleTriggerBindings(revision, ()),
        completed_dispositions=completed,
    )


def _owner_evidence_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    exit_error: BaseException | None = None,
    responses: Mapping[str, Any] | None = None,
    revision: str = "0025_learning_review",
    timezone: str | None = None,
    scheduler: Any = None,
    reuse_main: bool = False,
) -> SimpleNamespace:
    """Patch one explicit Owner-mode capture for T20/T22/0026 segment tests."""
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    source = _joint_cas_object(Path(gate.resource.cas.root), b"owner-evidence-object")
    sql_closure = _joint_sql_closure((source,), revision=revision)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events, exit_error=exit_error)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    owner_connection = SimpleNamespace(
        connection=SimpleNamespace(driver_connection=reader),
        closed=False,
    )
    transaction_identity = LearningOwnerTransactionIdentity(
        backend_pid=43,
        virtual_transaction=reader.virtual_transaction,
        current_role=_JOINT_READER_ROLE,
        session_role=_JOINT_READER_ROLE,
    )
    values: dict[str, Any] = {
        "monitoring_history": _owner_evidence_monitoring(),
        "monitoring_main_history": _owner_evidence_main(),
        "learning_publications": _owner_evidence_publications(),
    }
    if responses is not None:
        values.update(responses)
    calls: dict[str, list[Any]] = {
        "monitoring_history": [],
        "monitoring_main_history": [],
        "learning_publications": [],
        "scheduler_snapshot": [],
    }

    @contextmanager
    def owner_reader() -> Iterator[SimpleNamespace]:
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
        return _joint_database()

    def capture_closure(connection: Any, inventory: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        assert connection is reader
        return sql_closure

    def transaction_identity_query(
        connection: Any, *, expected_driver: object
    ) -> LearningOwnerTransactionIdentity:
        assert connection is owner_connection
        assert expected_driver is reader
        return transaction_identity

    def verify_origins(*args: Any, **kwargs: Any) -> LearningOwnerOriginIntegrity:
        events.append("owner")
        return LearningOwnerOriginIntegrity(revision, ())

    def verify_monitoring(connection: Any, cas: Any) -> Any:
        events.append("monitoring_history")
        assert connection is owner_connection
        calls["monitoring_history"].append((connection, cas))
        value = values["monitoring_history"]
        if isinstance(value, BaseException):
            raise value
        return value

    def verify_main(connection: Any, cas: Any) -> Any:
        if reuse_main:
            raise AssertionError("Main history must be reused from the Scheduler snapshot")
        events.append("monitoring_main_history")
        assert connection is owner_connection
        calls["monitoring_main_history"].append((connection, cas))
        value = values["monitoring_main_history"]
        if isinstance(value, BaseException):
            raise value
        return value

    def verify_scheduler(connection: Any, cas: Any, *, source_admission_timezone: Any) -> Any:
        events.append("scheduler_snapshot")
        assert connection is owner_connection
        assert cas.root == Path(gate.resource.cas.root).resolve()
        calls["scheduler_snapshot"].append((connection, cas, source_admission_timezone))
        if isinstance(scheduler, BaseException):
            raise scheduler
        return scheduler

    def verify_publications(connection: Any, cas: Any) -> Any:
        events.append("learning_publications")
        assert connection is owner_connection
        calls["learning_publications"].append((connection, cas))
        value = values["learning_publications"]
        if isinstance(value, BaseException):
            raise value
        return value

    original_cas = recovery_module.collect_locked_maintenance_cas

    def capture_cas(identity: CASIdentity, set_path: str | Path, *, byte_limit: int) -> Any:
        events.append("cas")
        return original_cas(identity, set_path, byte_limit=byte_limit)

    original_write = write_json_new

    def tracked_write(path: Path, value: Any) -> str:
        events.append(f"write:{path.name}")
        return original_write(path, value)

    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: reader)
    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    monkeypatch.setattr(
        recovery_module, "learning_owner_transaction_identity", transaction_identity_query
    )
    monkeypatch.setattr(recovery_module, "verify_learning_owner_origins", verify_origins)
    monkeypatch.setattr(recovery_module, "verify_monitoring_history", verify_monitoring)
    monkeypatch.setattr(recovery_module, "verify_monitoring_main_history", verify_main)
    monkeypatch.setattr(recovery_module, "verify_learning_publications", verify_publications)
    if scheduler is not None:
        monkeypatch.setattr(recovery_module, "verify_schedule_snapshot", verify_scheduler)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)
    monkeypatch.setattr(recovery_module, "write_json_new", tracked_write)

    def run() -> _ClosedPersonalSourceCapture:
        return _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            None,
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                expected_revision=revision,
                source_admission_timezone=timezone,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
                source_owner_reader=owner_reader,
            ),
        )

    return SimpleNamespace(
        gate=gate,
        staging=staging,
        staging_identity=staging_identity,
        source=source,
        sql_closure=sql_closure,
        events=events,
        reader=reader,
        owner_connection=owner_connection,
        scheduler=scheduler,
        calls=calls,
        values=values,
        run=run,
    )


def test_closed_personal_capture_orders_reader_close_before_cas_and_returns_after_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    hold = _patch_joint_hold(monkeypatch, events)
    connection = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    database_capture = _joint_database()
    cas_marker = object()
    database_calls: list[dict[str, Any]] = []
    cas_calls: list[tuple[CASIdentity, Path, int]] = []

    def capture(reader: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        assert reader is connection
        database_calls.append(kwargs)
        return database_capture

    def capture_cas(
        identity: CASIdentity, set_path: str | Path, *, byte_limit: int
    ) -> MaintenanceCASCollection:
        events.append("cas")
        cas_calls.append((identity, Path(set_path), byte_limit))
        return cast(MaintenanceCASCollection, cas_marker)

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)

    def unexpected_closure(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("legacy staged capture must not run a Learning v2 closure")

    monkeypatch.setattr(recovery_module, "reference_closure", unexpected_closure)
    original_write = write_json_new

    def tracked_write(path: Path, value: Any) -> str:
        events.append(f"write:{path.name}")
        return original_write(path, value)

    monkeypatch.setattr(recovery_module, "write_json_new", tracked_write)

    result = _capture_closed_personal_source(
        cast(Any, object()),
        cast(Any, object()),
        "a" * 64,
        gate,
        _joint_reader(connection, events),
        **_joint_inputs(gate, staging, staging_identity),
    )

    assert result.database == database_capture
    assert result.cas is cas_marker
    assert result.staging_file_identity == staging_identity
    assert result.closure is None
    assert result.learning_owner_origins is None
    assert not (staging / "closure.json").exists()
    expected_fields = {
        "schema.json": "schema_sha256",
        "content.json": "content_sha256",
        "sequences.json": "sequences_sha256",
        "permissions.json": "permissions_sha256",
    }
    expected_documents = {
        "schema.json": database_capture.documents.schema,
        "content.json": database_capture.documents.content,
        "sequences.json": database_capture.documents.sequences,
        "permissions.json": database_capture.documents.permissions,
    }
    for name, field in expected_fields.items():
        raw = (staging / name).read_bytes()
        assert raw == canonical_bytes(expected_documents[name]) + b"\n"
        assert hashlib.sha256(raw).hexdigest() == getattr(result.inventories, field)
    coordination_raw = (staging / "coordination.json").read_bytes()
    assert result.coordination.sha256 == hashlib.sha256(coordination_raw).hexdigest()
    assert result.coordination.evidence.closed_at == _JOINT_CLOSED_AT
    assert result.coordination.evidence.started_at == _JOINT_STARTED_AT
    assert result.coordination.evidence.ended_at == _JOINT_ENDED_AT
    assert result.coordination.evidence.resource == gate.resource
    assert result.coordination.evidence.epoch == gate.epoch
    assert result.coordination.evidence.operation_id == gate.operation_id
    assert hold.operator.statements[0] == "SET LOCAL TIME ZONE 'UTC'"
    assert hold.read_calls == [(hold.operator, gate.resource)]
    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "reader-close",
        "cas",
        "write:schema.json",
        "write:content.json",
        "write:sequences.json",
        "write:permissions.json",
        "write:coordination.json",
        "hold-close",
    ]
    assert database_calls[0]["expected_role"] == _JOINT_READER_ROLE
    assert database_calls[0]["expected_database_oid"] == 7
    assert database_calls[0]["staging"] == staging
    assert database_calls[0]["byte_limit"] == 2048
    assert cas_calls == [(gate.resource.cas, staging, 4096)]
    assert connection.lifecycle == []


def test_closed_personal_v2_closure_uses_same_reader_and_binds_staged_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    source = _joint_cas_object(Path(gate.resource.cas.root), b"exact-staged-object")
    sql_closure = _joint_sql_closure((source,))
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    closure_calls: list[tuple[Any, dict[str, CASObject], dict[str, Any]]] = []

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        assert connection is reader
        return _joint_database()

    def capture_closure(connection: Any, inventory: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        assert connection is reader
        assert connection.closed is False
        assert connection.info.transaction_status == TransactionStatus.INTRANS
        assert reader.closed is False
        closure_calls.append((connection, dict(inventory), dict(kwargs)))
        return sql_closure

    original_cas = recovery_module.collect_locked_maintenance_cas

    def capture_cas(identity: CASIdentity, set_path: str | Path, *, byte_limit: int) -> Any:
        events.append("cas")
        return original_cas(identity, set_path, byte_limit=byte_limit)

    original_write = write_json_new

    def tracked_write(path: Path, value: Any) -> str:
        events.append(f"write:{path.name}")
        return original_write(path, value)

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)
    monkeypatch.setattr(recovery_module, "write_json_new", tracked_write)

    result = _capture_closed_personal_source(
        cast(Any, object()),
        cast(Any, object()),
        "a" * 64,
        gate,
        _joint_reader(reader, events),
        **_joint_inputs(
            gate,
            staging,
            staging_identity,
            closure_mode=CLOSURE_MODE_LEARNING_V2,
        ),
    )

    assert closure_calls == [
        (reader, {source.key: source}, {"closure_mode": CLOSURE_MODE_LEARNING_V2})
    ]
    assert result.closure is not None
    assert result.closure.sql_sha256 == sql_closure["closure_sha256"]
    document = result.closure.document
    assert "owner_evidence_segments" not in document
    binding = document["staged_cas_binding"]
    assert document["sql_closure_sha256"] == sql_closure["closure_sha256"]
    assert binding["source"] == {
        "file_identity": gate.resource.cas.file_identity,
        "object_count": 1,
        "total_bytes": source.size,
        "inventory_sha256": result.cas.inventory_sha256,
    }
    assert binding["staged"] == {
        "file_identity": result.cas.target_file_identity,
        "object_count": 1,
        "total_bytes": source.size,
        "inventory_sha256": result.cas.inventory_sha256,
    }
    assert result.cas.objects == (source,)
    assert result.cas.total_bytes == source.size
    assert binding["coverage"] == {
        "scope": "SQL_CAS_REFERENCES_ONLY",
        "owner_originals": "REQUIRED_SEPARATELY",
        "owner_originals_overwritten": False,
        "authority_directory": "REQUIRED_SEPARATELY",
        "complete_recovery_set": False,
        "completion_marker": False,
        "prior_real_collections": "NOT_MODIFIED",
    }
    assert document["closure_sha256"] == canonical_digest(
        {key: value for key, value in document.items() if key != "closure_sha256"}
    )
    closure_raw = (staging / "closure.json").read_bytes()
    assert closure_raw == canonical_bytes(document) + b"\n"
    assert result.closure.sha256 == hashlib.sha256(closure_raw).hexdigest()
    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "closure",
        "reader-close",
        "cas",
        "write:closure.json",
        "write:schema.json",
        "write:content.json",
        "write:sequences.json",
        "write:permissions.json",
        "write:coordination.json",
        "hold-close",
    ]
    assert reader.closed is True
    assert reader.lifecycle == []
    assert not (staging / "manifest.json").exists()
    assert not (staging / "completion.json").exists()


def test_closed_personal_v2_owner_mode_uses_one_reader_and_binds_owner_segment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    source = _joint_cas_object(Path(gate.resource.cas.root), b"owner-segment-object")
    sql_closure = _joint_sql_closure((source,))
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    owner_connection = SimpleNamespace(
        connection=SimpleNamespace(driver_connection=reader),
        closed=False,
    )
    transaction_identity = LearningOwnerTransactionIdentity(
        backend_pid=43,
        virtual_transaction=reader.virtual_transaction,
        current_role=_JOINT_READER_ROLE,
        session_role=_JOINT_READER_ROLE,
    )
    integrity = LearningOwnerOriginIntegrity(
        revision="0025_learning_review",
        origins=(
            VerifiedLearningOrigin(
                horizon_key=source.key,
                plan_ref="plan-1@1",
                state_ref="run-1@0",
                market_ref="market-1@1",
            ),
        ),
    )
    identity_calls: list[tuple[object, object]] = []
    owner_calls: list[tuple[Any, Any, Any, Any]] = []

    @contextmanager
    def owner_reader() -> Iterator[SimpleNamespace]:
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
        return _joint_database()

    def capture_closure(connection: Any, inventory: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        assert connection is reader
        assert connection.closed is False
        assert connection.info.transaction_status == TransactionStatus.INTRANS
        return sql_closure

    def transaction_identity_query(
        connection: Any, *, expected_driver: object
    ) -> LearningOwnerTransactionIdentity:
        identity_calls.append((connection, expected_driver))
        assert connection is owner_connection
        assert expected_driver is reader
        return transaction_identity

    def verify_origins(
        connection: Any,
        cas: Any,
        origins: Any,
        *,
        expected_driver: object,
        expected_transaction: object,
    ) -> LearningOwnerOriginIntegrity:
        events.append("owner")
        assert connection is owner_connection
        assert cas.root == Path(gate.resource.cas.root).resolve()
        assert type(origins.plans).__name__ == "PlanHistoryReader"
        assert origins.plans.cas is cas
        assert origins.markets.cas is cas
        assert expected_driver is reader
        assert expected_transaction == transaction_identity
        owner_calls.append((connection, cas, origins, expected_driver))
        return integrity

    def verify_monitoring(connection: Any, cas: Any) -> MonitoringHistoryIntegrity:
        events.append("monitoring")
        assert connection is owner_connection
        assert cas.root == Path(gate.resource.cas.root).resolve()
        return MonitoringHistoryIntegrity("0025_learning_review", (), (), ())

    def verify_main(connection: Any, cas: Any) -> MonitoringMainHistoryIntegrity:
        events.append("monitoring-main")
        assert connection is owner_connection
        assert cas.root == Path(gate.resource.cas.root).resolve()
        return MonitoringMainHistoryIntegrity("0025_learning_review", ())

    def verify_publications(connection: Any, cas: Any) -> LearningPublicationIntegrity:
        events.append("publications")
        assert connection is owner_connection
        assert cas.root == Path(gate.resource.cas.root).resolve()
        return LearningPublicationIntegrity("0025_learning_review", (), ())

    original_cas = recovery_module.collect_locked_maintenance_cas

    def capture_cas(identity: CASIdentity, set_path: str | Path, *, byte_limit: int) -> Any:
        events.append("cas")
        return original_cas(identity, set_path, byte_limit=byte_limit)

    original_write = write_json_new

    def tracked_write(path: Path, value: Any) -> str:
        events.append(f"write:{path.name}")
        return original_write(path, value)

    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: reader)
    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    monkeypatch.setattr(
        recovery_module,
        "learning_owner_transaction_identity",
        transaction_identity_query,
    )
    monkeypatch.setattr(recovery_module, "verify_learning_owner_origins", verify_origins)
    monkeypatch.setattr(recovery_module, "verify_monitoring_history", verify_monitoring)
    monkeypatch.setattr(recovery_module, "verify_monitoring_main_history", verify_main)
    monkeypatch.setattr(recovery_module, "verify_learning_publications", verify_publications)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)
    monkeypatch.setattr(recovery_module, "write_json_new", tracked_write)

    result = _capture_closed_personal_source(
        cast(Any, object()),
        cast(Any, object()),
        "a" * 64,
        gate,
        None,
        **_joint_inputs(
            gate,
            staging,
            staging_identity,
            closure_mode=CLOSURE_MODE_LEARNING_V2,
            source_owner_reader=owner_reader,
        ),
    )

    assert len(identity_calls) == 5
    assert len(owner_calls) == 1
    assert owner_calls[0][0] is owner_connection
    assert owner_calls[0][3] is reader
    assert owner_calls[0][1].root == Path(gate.resource.cas.root).resolve()
    assert result.learning_owner_origins is not None
    assert result.closure is not None
    document = result.closure.document
    segment = document["learning_owner_origins"]
    assert segment == result.learning_owner_origins
    assert segment["schema_revision"] == "0025_learning_review"
    assert segment["origin_count"] == 1
    assert segment["empty"] is False
    assert segment["origins"] == [
        {
            "horizon_key": source.key,
            "plan_ref": "plan-1@1",
            "state_ref": "run-1@0",
            "market_ref": "market-1@1",
        }
    ]
    assert segment["origins_sha256"] == integrity.sha256
    assert segment["sql_closure_sha256"] == sql_closure["closure_sha256"]
    assert segment["source_cas_inventory_sha256"] == result.cas.inventory_sha256
    assert segment["staged_cas_inventory_sha256"] == result.cas.inventory_sha256
    assert segment["coverage"]["scope"] == "REGISTERED_LEARNING_HORIZON_OWNER_ORIGINS"
    assert segment["coverage"]["complete_recovery_set"] is False
    assert segment["coverage"]["runtime_activation"] is False
    assert segment["coverage"]["authority_directory"] == "NOT_COVERED"
    assert segment["coverage"]["completion_marker"] is False
    assert segment["coverage"]["staged_cas"] == "BOUND_EXACT_COPY_INVENTORY"
    assert segment["coverage"]["owner_ports_source_binding"] == (
        "BUILT_IN_READERS_ON_CAPTURE_TRANSACTION"
    )
    assert document["staged_cas_binding"]["coverage"]["learning_horizon_owner_segment"] == (
        "EXACT_OWNER_READS_BOUND"
    )
    assert segment["owner_segment_sha256"] == canonical_digest(
        {key: value for key, value in segment.items() if key != "owner_segment_sha256"}
    )
    assert document["closure_sha256"] == canonical_digest(
        {key: value for key, value in document.items() if key != "closure_sha256"}
    )
    assert owner_connection.closed is True
    assert reader.closed is True
    assert events == [
        "hold-open",
        "owner-reader-open",
        "cluster",
        "database",
        "closure",
        "owner",
        "monitoring",
        "monitoring-main",
        "publications",
        "owner-reader-close",
        "cas",
        "write:closure.json",
        "write:schema.json",
        "write:content.json",
        "write:sequences.json",
        "write:permissions.json",
        "write:coordination.json",
        "hold-close",
    ]


def test_owner_origin_segment_keeps_an_empty_registry_empty() -> None:
    segment = recovery_module._learning_owner_origin_segment(
        LearningOwnerOriginIntegrity(
            revision="0025_learning_review",
            origins=(),
        ),
        expected_revision="0025_learning_review",
        sql_closure_sha256="a" * 64,
        source_cas_inventory_sha256="b" * 64,
    )

    assert segment["origin_count"] == 0
    assert segment["empty"] is True
    assert segment["origins"] == []
    assert segment["coverage"]["scope"] == "REGISTERED_LEARNING_HORIZON_OWNER_ORIGINS"
    assert segment["coverage"]["complete_recovery_set"] is False
    assert segment["coverage"]["runtime_activation"] is False
    assert segment["coverage"]["authority_directory"] == "NOT_COVERED"
    assert segment["coverage"]["completion_marker"] is False


def test_closed_personal_v2_owner_mode_rejects_a_non_psycopg_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    raw = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    owner_connection = SimpleNamespace(
        connection=SimpleNamespace(driver_connection=SimpleNamespace(autocommit=False)),
        closed=False,
        invalidated=False,
        in_transaction=lambda: True,
        dialect=SimpleNamespace(name="postgresql", driver="psycopg"),
        engine=SimpleNamespace(pool=NullPool(lambda: pytest.fail("no connection expected"))),
    )

    @contextmanager
    def owner_reader() -> Iterator[SimpleNamespace]:
        events.append("owner-reader-open")
        try:
            yield owner_connection
        finally:
            owner_connection.closed = True
            events.append("owner-reader-close")

    with pytest.raises(IntegrityFailure, match="exact psycopg driver"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            None,
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
                source_owner_reader=owner_reader,
            ),
        )

    assert events == ["hold-open", "owner-reader-open", "owner-reader-close", "hold-close"]
    assert owner_connection.closed is True
    assert raw.lifecycle == []
    assert not (staging / "closure.json").exists()


@pytest.mark.parametrize("state", ["invalidated", "inactive", "pooled"])
def test_owner_mode_rejects_reader_before_driver_access(state: str) -> None:
    class Reader:
        closed = False
        invalidated = state == "invalidated"
        dialect = SimpleNamespace(name="postgresql", driver="psycopg")
        engine = SimpleNamespace(pool=object())

        def in_transaction(self) -> bool:
            return state != "inactive"

        @property
        def connection(self) -> Any:
            raise AssertionError("inadmissible reader must not access its driver")

    with pytest.raises(IntegrityFailure, match="live SQLAlchemy transaction|non-pooled reader"):
        recovery_module._owner_mode_driver(cast(Any, Reader()))


def test_closed_personal_v2_owner_mode_rejects_a_second_raw_reader(
    tmp_path: Path,
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    raw = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
    )

    @contextmanager
    def owner_reader() -> Iterator[Any]:
        yield SimpleNamespace()

    with pytest.raises(ContractError, match="must not supply a second raw reader"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(raw, []),
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
                source_owner_reader=owner_reader,
            ),
        )

    assert raw.closed is False
    assert not (staging / "closure.json").exists()


def test_closed_personal_v2_owner_mode_rejects_staged_inventory_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    source = _joint_cas_object(Path(gate.resource.cas.root), b"owner-staged-drift")
    sql_closure = _joint_sql_closure((source,))
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    owner_connection = SimpleNamespace(
        connection=SimpleNamespace(driver_connection=reader),
        closed=False,
    )
    transaction_identity = LearningOwnerTransactionIdentity(
        backend_pid=43,
        virtual_transaction=reader.virtual_transaction,
        current_role=_JOINT_READER_ROLE,
        session_role=_JOINT_READER_ROLE,
    )
    integrity = LearningOwnerOriginIntegrity(
        revision="0025_learning_review",
        origins=(),
    )

    @contextmanager
    def owner_reader() -> Iterator[SimpleNamespace]:
        events.append("owner-reader-open")
        try:
            yield owner_connection
        finally:
            owner_connection.closed = True
            reader.closed = True
            events.append("owner-reader-close")

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def capture_closure(*args: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        return sql_closure

    def transaction_identity_query(
        connection: Any, *, expected_driver: object
    ) -> LearningOwnerTransactionIdentity:
        assert connection is owner_connection
        assert expected_driver is reader
        return transaction_identity

    def verify_origins(*args: Any, **kwargs: Any) -> LearningOwnerOriginIntegrity:
        events.append("owner")
        return integrity

    def verify_monitoring(*args: Any, **kwargs: Any) -> MonitoringHistoryIntegrity:
        return MonitoringHistoryIntegrity("0025_learning_review", (), (), ())

    def verify_main(*args: Any, **kwargs: Any) -> MonitoringMainHistoryIntegrity:
        return MonitoringMainHistoryIntegrity("0025_learning_review", ())

    def verify_publications(*args: Any, **kwargs: Any) -> LearningPublicationIntegrity:
        return LearningPublicationIntegrity("0025_learning_review", (), ())

    def drift_cas(identity: CASIdentity, set_path: str | Path, *, byte_limit: int) -> Any:
        events.append("cas")
        return MaintenanceCASCollection(
            identity=identity,
            set_path=Path(set_path),
            cas_path=Path(set_path) / "cas",
            objects=(source,),
            total_bytes=source.size,
            inventory_sha256="f" * 64,
            source_file_identity=identity.file_identity,
            target_file_identity="1:2",
        )

    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: reader)
    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    monkeypatch.setattr(
        recovery_module,
        "learning_owner_transaction_identity",
        transaction_identity_query,
    )
    monkeypatch.setattr(recovery_module, "verify_learning_owner_origins", verify_origins)
    monkeypatch.setattr(recovery_module, "verify_monitoring_history", verify_monitoring)
    monkeypatch.setattr(recovery_module, "verify_monitoring_main_history", verify_main)
    monkeypatch.setattr(recovery_module, "verify_learning_publications", verify_publications)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", drift_cas)

    with pytest.raises(IntegrityFailure, match="staged CAS inventory digest differs"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            None,
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
                source_owner_reader=owner_reader,
            ),
        )

    assert owner_connection.closed is True
    assert reader.closed is True
    assert not (staging / "closure.json").exists()


def test_closed_personal_v2_owner_mode_rejects_reader_transaction_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    source = _joint_cas_object(Path(gate.resource.cas.root), b"owner-drift-object")
    sql_closure = _joint_sql_closure((source,))
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    owner_connection = SimpleNamespace(
        connection=SimpleNamespace(driver_connection=reader),
        closed=False,
    )
    transaction_identity = LearningOwnerTransactionIdentity(
        backend_pid=43,
        virtual_transaction=reader.virtual_transaction,
        current_role=_JOINT_READER_ROLE,
        session_role=_JOINT_READER_ROLE,
    )

    @contextmanager
    def owner_reader() -> Iterator[SimpleNamespace]:
        events.append("owner-reader-open")
        try:
            yield owner_connection
        finally:
            owner_connection.closed = True
            reader.closed = True
            events.append("owner-reader-close")

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def capture_closure(*args: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        return sql_closure

    def transaction_identity_query(
        connection: Any, *, expected_driver: object
    ) -> LearningOwnerTransactionIdentity:
        assert connection is owner_connection
        assert expected_driver is reader
        return transaction_identity

    def verify_origins(*args: Any, **kwargs: Any) -> LearningOwnerOriginIntegrity:
        events.append("owner")
        reader.virtual_transaction = "3/28"
        return LearningOwnerOriginIntegrity(
            revision="0025_learning_review",
            origins=(),
        )

    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: reader)
    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    monkeypatch.setattr(
        recovery_module,
        "learning_owner_transaction_identity",
        transaction_identity_query,
    )
    monkeypatch.setattr(recovery_module, "verify_learning_owner_origins", verify_origins)

    with pytest.raises(IntegrityFailure, match="differs from the capture driver"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            None,
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
                source_owner_reader=owner_reader,
            ),
        )

    assert owner_connection.closed is True
    assert reader.closed is True
    assert not (staging / "cas").exists()
    assert not (staging / "closure.json").exists()


def test_closed_personal_v2_owner_mode_stops_on_owner_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    sql_closure = _joint_sql_closure(())
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    owner_connection = SimpleNamespace(
        connection=SimpleNamespace(driver_connection=reader),
        closed=False,
    )
    transaction_identity = LearningOwnerTransactionIdentity(
        backend_pid=43,
        virtual_transaction=reader.virtual_transaction,
        current_role=_JOINT_READER_ROLE,
        session_role=_JOINT_READER_ROLE,
    )

    @contextmanager
    def owner_reader() -> Iterator[SimpleNamespace]:
        events.append("owner-reader-open")
        try:
            yield owner_connection
        finally:
            owner_connection.closed = True
            reader.closed = True
            events.append("owner-reader-close")

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def capture_closure(*args: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        return sql_closure

    def transaction_identity_query(
        connection: Any, *, expected_driver: object
    ) -> LearningOwnerTransactionIdentity:
        assert connection is owner_connection
        assert expected_driver is reader
        return transaction_identity

    def failed_origins(*args: Any, **kwargs: Any) -> LearningOwnerOriginIntegrity:
        events.append("owner")
        raise LearningOwnerOriginIntegrityError("Owner record is missing")

    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: reader)
    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    monkeypatch.setattr(
        recovery_module,
        "learning_owner_transaction_identity",
        transaction_identity_query,
    )
    monkeypatch.setattr(recovery_module, "verify_learning_owner_origins", failed_origins)

    with pytest.raises(IntegrityFailure, match="Learning Owner origin segment failed"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            None,
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
                source_owner_reader=owner_reader,
            ),
        )

    assert owner_connection.closed is True
    assert reader.closed is True
    assert not (staging / "cas").exists()
    assert not (staging / "closure.json").exists()


@pytest.mark.parametrize(
    ("name", "changes", "message"),
    [
        ("monitoring_history", {"counts": {}}, "counts are malformed"),
        (
            "monitoring_history",
            {"counts": {"rules": 99, "observations": 0, "triggers": 0}},
            "record count differs",
        ),
        (
            "monitoring_main_history",
            {"counts": {"records": 1, "unconsumed": 0, "frozen": 0, "published": 0}},
            "do not partition",
        ),
        ("learning_publications", {"verifier": "verify_other"}, "verifier or result type"),
        ("learning_publications", {"integrity_type": "other.Result"}, "verifier or result type"),
    ],
)
def test_owner_segment_binding_refuses_inconsistent_identity_or_counts(
    name: str, changes: dict[str, Any], message: str
) -> None:
    revision = "0025_learning_review"
    sql_sha = "a" * 64
    inventory_sha = "b" * 64
    integrity = {
        "monitoring_history": _owner_evidence_monitoring(),
        "monitoring_main_history": _owner_evidence_main(),
        "learning_publications": _owner_evidence_publications(),
    }[name]
    captured = recovery_module._owner_evidence_segment(
        name,
        integrity,
        verifier=f"verify_{name}",
        expected_revision=revision,
        sql_closure_sha256=sql_sha,
        source_cas_inventory_sha256=inventory_sha,
    )
    with pytest.raises(IntegrityFailure, match=message):
        recovery_module._bind_owner_evidence_segment_to_staged_cas(
            {**captured, **changes},
            expected_name=name,
            expected_revision=revision,
            sql_closure_sha256=sql_sha,
            source_cas_inventory_sha256=inventory_sha,
            staged_cas_inventory_sha256=inventory_sha,
        )


def test_closed_personal_v2_owner_mode_runs_t20_t22_segments_on_one_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published = PublishedLearningResult(
        result_id="result-1",
        kind="REVIEW",
        frozen_at=_JOINT_CLOSED_AT,
        generated_at=_JOINT_CLOSED_AT + timedelta(seconds=1),
        request_id="request-1",
        attempt_id="attempt-1",
        run_id="run-1",
        content_sha256="d" * 64,
    )
    harness = _owner_evidence_setup(
        tmp_path,
        monkeypatch,
        responses={
            "monitoring_history": _owner_evidence_monitoring(empty=False),
            "monitoring_main_history": _owner_evidence_main(records=(_frozen_main_record(),)),
            "learning_publications": _owner_evidence_publications(
                published=(published,), unpublished=("input-1",)
            ),
        },
    )

    result = harness.run()

    assert harness.events == [
        "hold-open",
        "owner-reader-open",
        "cluster",
        "database",
        "closure",
        "owner",
        "monitoring_history",
        "monitoring_main_history",
        "learning_publications",
        "owner-reader-close",
        "cas",
        "write:closure.json",
        "write:schema.json",
        "write:content.json",
        "write:sequences.json",
        "write:permissions.json",
        "write:coordination.json",
        "hold-close",
    ]
    all_calls = [call for calls in harness.calls.values() for call in calls]
    assert len(all_calls) == 3
    assert all(call[0] is harness.owner_connection for call in all_calls)
    assert len({id(call[1]) for call in all_calls}) == 1
    assert all(call[1].root == Path(harness.gate.resource.cas.root).resolve() for call in all_calls)
    assert result.closure is not None
    document = result.closure.document
    segments = document["owner_evidence_segments"]
    assert segments == result.owner_evidence_segments
    assert tuple(segments) == (
        "monitoring_history",
        "monitoring_main_history",
        "learning_publications",
    )
    monitoring = segments["monitoring_history"]
    main = segments["monitoring_main_history"]
    publications = segments["learning_publications"]
    assert monitoring["segment_version"] == "t18p.owner-evidence-segment@1"
    assert monitoring["verifier"] == "verify_monitoring_history"
    assert monitoring["integrity_type"].endswith("MonitoringHistoryIntegrity")
    assert monitoring["schema_revision"] == "0025_learning_review"
    assert monitoring["empty"] is False
    assert monitoring["counts"] == {"rules": 1, "observations": 1, "triggers": 1}
    assert monitoring["recorded_count"] == 3
    assert monitoring["segment_sha256"] == harness.values["monitoring_history"].sha256
    assert main["segment_type"] == "monitoring_main_history"
    assert main["empty"] is False
    assert main["counts"] == {
        "records": 1,
        "unconsumed": 0,
        "frozen": 1,
        "published": 0,
    }
    assert main["recorded_count"] == 1
    assert main["segment_sha256"] == harness.values["monitoring_main_history"].sha256
    assert publications["segment_type"] == "learning_publications"
    assert publications["empty"] is False
    assert publications["counts"] == {"published": 1, "unpublished": 1}
    assert publications["recorded_count"] == 2
    assert publications["segment_sha256"] == harness.values["learning_publications"].sha256
    assert publications["coverage"]["t02_transient_state_comparison"] == (
        "REQUIRES_DATABASE_CONTENT_INVENTORY"
    )
    for segment in (monitoring, main, publications):
        assert segment["sql_closure_sha256"] == harness.sql_closure["closure_sha256"]
        assert segment["source_cas_inventory_sha256"] == result.cas.inventory_sha256
        assert segment["staged_cas_inventory_sha256"] == result.cas.inventory_sha256
        assert segment["coverage"]["staged_cas"] == "BOUND_EXACT_COPY_INVENTORY"
        assert segment["coverage"]["complete_recovery_set"] is False
        assert segment["coverage"]["runtime_activation"] is False
        assert segment["coverage"]["authority_directory"] == "NOT_COVERED"
        assert segment["coverage"]["completion_marker"] is False
        assert segment["evidence_segment_sha256"] == canonical_digest(
            {key: value for key, value in segment.items() if key != "evidence_segment_sha256"}
        )
    assert document["staged_cas_binding"]["coverage"]["owner_evidence_segments"] == (
        "EXACT_OWNER_READS_BOUND"
    )
    assert document["closure_sha256"] == canonical_digest(
        {key: value for key, value in document.items() if key != "closure_sha256"}
    )
    assert harness.reader.closed is True
    assert not (harness.staging / "manifest.json").exists()
    assert not (harness.staging / "completion.json").exists()


def test_closed_personal_v2_owner_segments_stage_explicit_empty_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _owner_evidence_setup(
        tmp_path,
        monkeypatch,
        responses={
            "monitoring_main_history": _owner_evidence_main(records=(_unconsumed_main_record(),)),
        },
    )

    result = harness.run()

    assert result.closure is not None
    segments = result.closure.document["owner_evidence_segments"]
    monitoring = segments["monitoring_history"]
    main = segments["monitoring_main_history"]
    publications = segments["learning_publications"]
    assert monitoring["empty"] is True
    assert monitoring["counts"] == {"rules": 0, "observations": 0, "triggers": 0}
    assert monitoring["recorded_count"] == 0
    assert main["empty"] is True
    assert main["counts"] == {
        "records": 1,
        "unconsumed": 1,
        "frozen": 0,
        "published": 0,
    }
    assert main["recorded_count"] == 0
    assert publications["empty"] is True
    assert publications["counts"] == {"published": 0, "unpublished": 0}
    assert publications["recorded_count"] == 0
    for segment in (monitoring, main, publications):
        assert segment["coverage"]["complete_recovery_set"] is False
        assert segment["coverage"]["runtime_activation"] is False
        assert segment["coverage"]["staged_cas"] == "BOUND_EXACT_COPY_INVENTORY"


@pytest.mark.parametrize(
    ("timezone", "message"),
    [
        (None, "explicit source admission timezone"),
        ("Mars/Olympus", "valid IANA source admission timezone"),
    ],
)
def test_closed_personal_v2_owner_0026_rejects_missing_or_invalid_timezone_before_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    timezone: str | None,
    message: str,
) -> None:
    harness = _owner_evidence_setup(
        tmp_path,
        monkeypatch,
        revision="0026_scheduler",
        timezone=timezone,
    )

    with pytest.raises(ContractError, match=message):
        harness.run()

    assert harness.events == []
    assert not (harness.staging / "cas").exists()
    assert not (harness.staging / "closure.json").exists()
    assert not (harness.staging / "completion.json").exists()


def test_closed_personal_v2_owner_0026_binds_scheduler_and_reuses_main_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main_history = MonitoringMainHistoryIntegrity("0026_scheduler", ())
    scheduler = _scheduler_evidence(definitions=True, main_history=main_history)
    harness = _owner_evidence_setup(
        tmp_path,
        monkeypatch,
        revision="0026_scheduler",
        timezone="Asia/Shanghai",
        scheduler=scheduler,
        reuse_main=True,
        responses={
            "monitoring_history": _owner_evidence_monitoring(revision="0026_scheduler"),
            "monitoring_main_history": _owner_evidence_main(revision="0026_scheduler"),
            "learning_publications": _owner_evidence_publications(revision="0026_scheduler"),
        },
    )

    result = harness.run()

    assert harness.events == [
        "hold-open",
        "owner-reader-open",
        "cluster",
        "database",
        "closure",
        "owner",
        "monitoring_history",
        "scheduler_snapshot",
        "learning_publications",
        "owner-reader-close",
        "cas",
        "write:closure.json",
        "write:schema.json",
        "write:content.json",
        "write:sequences.json",
        "write:permissions.json",
        "write:coordination.json",
        "hold-close",
    ]
    assert harness.calls["monitoring_main_history"] == []
    assert len(harness.calls["scheduler_snapshot"]) == 1
    connection, cas, zone = harness.calls["scheduler_snapshot"][0]
    assert connection is harness.owner_connection
    assert cas.root == Path(harness.gate.resource.cas.root).resolve()
    assert zone.key == "Asia/Shanghai"
    assert result.closure is not None
    document = result.closure.document
    segments = document["owner_evidence_segments"]
    assert segments == result.owner_evidence_segments
    assert tuple(segments) == (
        "monitoring_history",
        "monitoring_main_history",
        "learning_publications",
        "scheduler_snapshot",
    )
    scheduler_segment = segments["scheduler_snapshot"]
    assert scheduler_segment["segment_type"] == "scheduler_snapshot"
    assert scheduler_segment["verifier"] == "verify_schedule_snapshot"
    assert scheduler_segment["integrity_type"].endswith("ScheduleSnapshotIntegrity")
    assert scheduler_segment["schema_revision"] == "0026_scheduler"
    assert scheduler_segment["empty"] is False
    assert scheduler_segment["counts"] == {
        "definitions": 1,
        "events": 0,
        "trigger_bindings": 0,
        "completed_dispositions": 0,
        "terminal_failures": 0,
        "matched_receipts": 0,
    }
    assert scheduler_segment["recorded_count"] == 1
    assert scheduler_segment["segment_sha256"] == scheduler.sha256
    assert scheduler_segment["bundle_version"] == SCHEDULE_SNAPSHOT_BUNDLE
    assert scheduler_segment["source_admission_timezone"] == "Asia/Shanghai"
    assert scheduler_segment["coverage"]["p3_orchestration"] == "NOT_RUN"
    assert scheduler_segment["coverage"]["complete_recovery_set"] is False
    assert scheduler_segment["coverage"]["runtime_activation"] is False
    assert scheduler_segment["coverage"]["authority_directory"] == "NOT_COVERED"
    assert scheduler_segment["coverage"]["source_admission_timezone"] == "EXPLICIT_CALLER_EVIDENCE"
    assert segments["monitoring_main_history"]["segment_sha256"] == main_history.sha256
    for segment in segments.values():
        assert segment["sql_closure_sha256"] == harness.sql_closure["closure_sha256"]
        assert segment["source_cas_inventory_sha256"] == result.cas.inventory_sha256
        assert segment["staged_cas_inventory_sha256"] == result.cas.inventory_sha256
        assert segment["coverage"]["staged_cas"] == "BOUND_EXACT_COPY_INVENTORY"
        assert segment["coverage"]["complete_recovery_set"] is False
        assert segment["coverage"]["runtime_activation"] is False
        assert segment["coverage"]["authority_directory"] == "NOT_COVERED"
        assert segment["coverage"]["completion_marker"] is False
        assert segment["evidence_segment_sha256"] == canonical_digest(
            {key: value for key, value in segment.items() if key != "evidence_segment_sha256"}
        )
    assert document["staged_cas_binding"]["coverage"]["owner_evidence_segments"] == (
        "EXACT_OWNER_READS_BOUND"
    )
    assert document["closure_sha256"] == canonical_digest(
        {key: value for key, value in document.items() if key != "closure_sha256"}
    )
    assert harness.reader.closed is True
    assert not (harness.staging / "manifest.json").exists()
    assert not (harness.staging / "completion.json").exists()


@pytest.mark.parametrize("wrong_timezone", [False, True])
def test_closed_personal_v2_owner_0026_rejects_inconsistent_scheduler_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong_timezone: bool
) -> None:
    main_history = MonitoringMainHistoryIntegrity("0026_scheduler", ())
    scheduler = _scheduler_evidence(
        timezone="UTC" if wrong_timezone else "Asia/Shanghai",
        main_history=main_history,
        main_history_sha256=main_history.sha256 if wrong_timezone else "b" * 64,
    )
    harness = _owner_evidence_setup(
        tmp_path,
        monkeypatch,
        revision="0026_scheduler",
        timezone="Asia/Shanghai",
        scheduler=scheduler,
        reuse_main=True,
        responses={
            "monitoring_history": _owner_evidence_monitoring(revision="0026_scheduler"),
            "learning_publications": _owner_evidence_publications(revision="0026_scheduler"),
        },
    )

    message = (
        "source admission timezone is inconsistent"
        if wrong_timezone
        else "Main history evidence is inconsistent"
    )
    with pytest.raises(IntegrityFailure, match=message):
        harness.run()

    assert harness.events[-1] == "hold-close"
    assert harness.reader.closed is True
    assert harness.owner_connection.closed is True
    assert not (harness.staging / "cas").exists()
    assert not (harness.staging / "closure.json").exists()


def test_closed_personal_v2_owner_0026_stops_on_scheduler_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler_error = ScheduleSnapshotIntegrityError("Scheduler trigger segment failed")
    harness = _owner_evidence_setup(
        tmp_path,
        monkeypatch,
        revision="0026_scheduler",
        timezone="Asia/Shanghai",
        scheduler=scheduler_error,
        reuse_main=True,
        responses={
            "monitoring_history": _owner_evidence_monitoring(revision="0026_scheduler"),
            "learning_publications": _owner_evidence_publications(revision="0026_scheduler"),
        },
    )

    with pytest.raises(IntegrityFailure, match="Scheduler snapshot segment failed"):
        harness.run()

    assert harness.events[-1] == "hold-close"
    assert harness.reader.closed is True
    assert harness.owner_connection.closed is True
    assert not (harness.staging / "cas").exists()
    assert not (harness.staging / "closure.json").exists()


def test_owner_scheduler_segment_rejects_injected_p3_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler = _scheduler_evidence()
    coverage = {**scheduler.coverage, "p3_orchestration": "RUN"}
    monkeypatch.setattr(ScheduleSnapshotIntegrity, "coverage", property(lambda self: coverage))

    with pytest.raises(IntegrityFailure, match="P3 orchestration"):
        recovery_module._owner_evidence_segment(
            "scheduler_snapshot",
            scheduler,
            verifier="verify_schedule_snapshot",
            expected_revision="0026_scheduler",
            sql_closure_sha256="b" * 64,
            source_cas_inventory_sha256="c" * 64,
        )


def test_closed_personal_v2_owner_segments_reject_a_wrong_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _owner_evidence_setup(
        tmp_path,
        monkeypatch,
        responses={
            "monitoring_history": _owner_evidence_monitoring(
                revision="0026_scheduler", empty=False
            ),
        },
    )

    with pytest.raises(IntegrityFailure, match="monitoring_history revision differs"):
        harness.run()

    assert harness.events[-1] == "hold-close"
    assert harness.reader.closed is True
    assert not (harness.staging / "cas").exists()
    assert not (harness.staging / "closure.json").exists()
    assert not (harness.staging / "completion.json").exists()


@pytest.mark.parametrize(
    ("name", "error", "message"),
    [
        (
            "monitoring_history",
            MonitoringHistoryIntegrityError("rule has no exact origin"),
            "Monitoring history segment failed",
        ),
        (
            "monitoring_main_history",
            MonitoringMainHistoryIntegrityError("main input has no exact cause"),
            "Monitoring Main segment failed",
        ),
        (
            "learning_publications",
            LearningPublicationIntegrityError("publication has no exact history"),
            "Learning publication segment failed",
        ),
    ],
)
def test_closed_personal_v2_owner_segments_stop_on_any_segment_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    error: BaseException,
    message: str,
) -> None:
    harness = _owner_evidence_setup(tmp_path, monkeypatch, responses={name: error})

    with pytest.raises(IntegrityFailure, match=message):
        harness.run()

    assert harness.events[-1] == "hold-close"
    assert harness.reader.closed is True
    assert not (harness.staging / "cas").exists()
    assert not (harness.staging / "closure.json").exists()
    assert not (harness.staging / "manifest.json").exists()
    assert not (harness.staging / "completion.json").exists()


def test_closed_personal_v2_owner_segments_do_not_bypass_exit_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _owner_evidence_setup(
        tmp_path,
        monkeypatch,
        exit_error=RuntimeError("final gate and drain recheck failed"),
    )
    returned: list[_ClosedPersonalSourceCapture] = []

    with pytest.raises(RuntimeError, match="final gate and drain recheck failed"):
        returned.append(harness.run())

    assert returned == []
    assert harness.owner_connection.closed is True
    assert harness.reader.closed is True
    assert (harness.staging / "cas").is_dir()
    assert (harness.staging / "closure.json").is_file()
    assert not (harness.staging / "manifest.json").exists()
    assert not (harness.staging / "completion.json").exists()


@pytest.mark.parametrize("change_at", ["archive", "closure"])
def test_closed_personal_v2_rejects_snapshot_transaction_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change_at: str
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def capture_archive(
        connection: _PersonalSourceConnection, **kwargs: Any
    ) -> _PersonalSourceCapture:
        if change_at == "archive":
            connection.virtual_transaction = "3/28"
        return _joint_database()

    def check_closure(
        connection: _PersonalSourceConnection, *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        assert change_at == "closure"
        connection.virtual_transaction = "3/28"
        return _joint_sql_closure(())

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_archive)
    monkeypatch.setattr(recovery_module, "reference_closure", check_closure)
    with pytest.raises(IntegrityFailure, match="transaction changed (before|during) SQL closure"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(reader, events),
            **_joint_inputs(gate, staging, staging_identity, closure_mode=CLOSURE_MODE_LEARNING_V2),
        )
    assert reader.closed
    assert not (staging / "cas").exists()
    assert not (staging / "closure.json").exists()


def test_closed_personal_v2_closure_rejects_missing_cas_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    _joint_cas_object(Path(gate.resource.cas.root), b"staged-object")
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def missing_reference(*args: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        raise IntegrityFailure("registered CAS reference is missing")

    def unexpected_capture(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("missing SQL CAS references must stop before the CAS copy")

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", missing_reference)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", unexpected_capture)

    with pytest.raises(IntegrityFailure, match="registered CAS reference is missing"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(reader, events),
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
            ),
        )

    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "closure",
        "reader-close",
        "hold-close",
    ]
    assert not (staging / "cas").exists()
    assert not (staging / "closure.json").exists()


def test_closed_personal_v2_closure_rejects_cas_budget_before_closure_and_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    content = b"cas-budget-object"
    _joint_cas_object(Path(gate.resource.cas.root), content)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def unexpected_closure(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("the CAS budget must be checked before the SQL closure")

    def unexpected_capture(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the CAS budget must be checked before the CAS copy")

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", unexpected_closure)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", unexpected_capture)
    monkeypatch.setattr(recovery_module, "_hash_bounded_cas_member", unexpected_capture)

    with pytest.raises(ContractError, match="exceeds the caller byte limit"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(reader, events),
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                cas_byte_limit=len(content) - 1,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
            ),
        )

    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "reader-close",
        "hold-close",
    ]
    assert not (staging / "cas").exists()
    assert not (staging / "closure.json").exists()


@pytest.mark.parametrize(
    ("drift", "message"),
    [
        ("missing", "staged CAS objects differ from the source observation"),
        ("objects", "staged CAS objects differ from the source observation"),
        ("total", "staged CAS total size differs from the source observation"),
        ("digest", "staged CAS inventory digest differs from the source observation"),
    ],
)
def test_closed_personal_v2_closure_rejects_staged_cas_metric_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    drift: str,
    message: str,
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    source = _joint_cas_object(Path(gate.resource.cas.root), b"source-object")
    other = CASObject(key=f"sha256/ff/{'f' * 64}", sha256="f" * 64, size=1)
    sql_closure = _joint_sql_closure((source,))
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def capture_closure(*args: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        return sql_closure

    def capture_cas(
        identity: CASIdentity, set_path: str | Path, *, byte_limit: int
    ) -> MaintenanceCASCollection:
        events.append("cas")
        objects: tuple[CASObject, ...] = (source,)
        total = source.size
        inventory = canonical_digest([item.model_dump(mode="json") for item in objects])
        if drift == "missing":
            objects = ()
            total = 0
            inventory = canonical_digest([])
        elif drift == "objects":
            objects = (other,)
            total = other.size
            inventory = canonical_digest([item.model_dump(mode="json") for item in objects])
        elif drift == "total":
            total += 1
        else:
            inventory = "f" * 64
        return MaintenanceCASCollection(
            identity=identity,
            set_path=Path(set_path),
            cas_path=Path(set_path) / "cas",
            objects=objects,
            total_bytes=total,
            inventory_sha256=inventory,
            source_file_identity=identity.file_identity,
            target_file_identity="1:2",
        )

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)

    with pytest.raises(IntegrityFailure, match=message):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(reader, events),
            **_joint_inputs(
                gate,
                staging,
                staging_identity,
                closure_mode=CLOSURE_MODE_LEARNING_V2,
            ),
        )

    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "closure",
        "reader-close",
        "cas",
        "hold-close",
    ]
    assert not (staging / "closure.json").exists()
    assert not (staging / "schema.json").exists()


@pytest.mark.parametrize("late_change", ["directory", "object"])
def test_closed_personal_v2_rechecks_cas_after_writing_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late_change: str
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    item = _joint_cas_object(Path(gate.resource.cas.root), b"cas contents")
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def write_then_change(path: Path, value: Any) -> str:
        digest = write_json_new(path, value)
        if path.name == "coordination.json":
            cas_path = staging / "cas"
            if late_change == "directory":
                cas_path.rename(staging / "original-cas")
                cas_path.mkdir()
            else:
                object_path = cas_path / item.key
                object_path.chmod(0o600)
                object_path.unlink()
        return digest

    monkeypatch.setattr(
        recovery_module, "_capture_personal_source_database", lambda *a, **k: _joint_database()
    )
    monkeypatch.setattr(
        recovery_module, "reference_closure", lambda *a, **k: _joint_sql_closure((item,))
    )
    monkeypatch.setattr(recovery_module, "write_json_new", write_then_change)

    with pytest.raises(IntegrityFailure, match="identity changed|staged CAS changed"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(reader, events),
            **_joint_inputs(gate, staging, staging_identity, closure_mode=CLOSURE_MODE_LEARNING_V2),
        )
    assert events[-1] == "hold-close"
    assert not (staging / "completion.json").exists()


def test_personal_sql_closure_rejects_overlarge_document_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staging, identity = _joint_staging(tmp_path)
    monkeypatch.setattr(recovery_module, "MAX_DOCUMENT_BYTES", 1)
    with pytest.raises(ContractError, match="closure exceeds the document byte limit"):
        recovery_module._write_personal_closure(staging, identity, {}, sql_sha256="a" * 64)
    assert not (staging / "closure.json").exists()


def test_closed_personal_v2_closure_does_not_return_when_hold_exit_recheck_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    source = _joint_cas_object(Path(gate.resource.cas.root), b"retained-after-exit-failure")
    sql_closure = _joint_sql_closure((source,))
    events: list[str] = []
    _patch_joint_hold(
        monkeypatch,
        events,
        exit_error=RuntimeError("final gate and drain recheck failed"),
    )
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def capture_database(connection: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def capture_closure(*args: Any, **kwargs: Any) -> dict[str, Any]:
        events.append("closure")
        return sql_closure

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture_database)
    monkeypatch.setattr(recovery_module, "reference_closure", capture_closure)
    returned: list[_ClosedPersonalSourceCapture] = []

    with pytest.raises(RuntimeError, match="final gate and drain recheck failed"):
        returned.append(
            _capture_closed_personal_source(
                cast(Any, object()),
                cast(Any, object()),
                "a" * 64,
                gate,
                _joint_reader(reader, events),
                **_joint_inputs(
                    gate,
                    staging,
                    staging_identity,
                    closure_mode=CLOSURE_MODE_LEARNING_V2,
                ),
            )
        )

    assert returned == []
    assert (staging / "cas").is_dir()
    assert (staging / "closure.json").is_file()
    assert (staging / "coordination.json").is_file()
    assert not (staging / "manifest.json").exists()
    assert not (staging / "completion.json").exists()


@pytest.mark.parametrize(
    "name",
    ["schema.json", "content.json", "sequences.json", "permissions.json"],
)
@pytest.mark.parametrize("during_lock_entry", [False, True])
def test_closed_personal_capture_refuses_existing_inventory_before_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, during_lock_entry: bool
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    target = staging / name
    events: list[str] = []
    if during_lock_entry:
        _patch_joint_hold(
            monkeypatch, events, on_enter=lambda: target.write_bytes(b'{"existing":true}\n')
        )
    else:
        target.write_bytes(b'{"existing":true}\n')
    opened: list[str] = []

    def source_reader() -> Any:
        opened.append("unexpected")
        raise AssertionError("the reader must not be created for an existing inventory target")

    with pytest.raises(ContractError, match=f"{re.escape(name)} already exists"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            source_reader,
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert opened == []
    assert events == (["hold-open", "hold-close"] if during_lock_entry else [])
    assert target.read_bytes() == b'{"existing":true}\n'


def test_closed_personal_capture_uses_install_epoch_zero_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path, epoch=0)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    hold = _patch_joint_hold(monkeypatch, events)
    connection = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    monkeypatch.setattr(
        recovery_module,
        "_capture_personal_source_database",
        lambda *args, **kwargs: _joint_database(),
    )
    monkeypatch.setattr(
        recovery_module,
        "collect_locked_maintenance_cas",
        lambda *args, **kwargs: cast(MaintenanceCASCollection, object()),
    )

    result = _capture_closed_personal_source(
        cast(Any, object()),
        cast(Any, object()),
        "a" * 64,
        gate,
        _joint_reader(connection, events),
        **_joint_inputs(gate, staging, staging_identity),
    )

    assert hold.read_calls == [(hold.operator, gate.resource)]
    assert result.coordination.evidence.epoch == 0
    assert result.coordination.evidence.closed_at == _JOINT_CLOSED_AT
    assert result.coordination.evidence.started_at == _JOINT_STARTED_AT
    assert result.coordination.evidence.ended_at == _JOINT_ENDED_AT


@pytest.mark.parametrize(
    "overrides",
    [
        {"resource_key": "00000000-0000-0000-0000-000000000001"},
        {"actual_epoch": 2},
        {"operation_key": "00000000-0000-0000-0000-000000000002"},
        {"to_state": "CLOSING"},
        {"result": "REJECTED"},
    ],
)
def test_closed_personal_capture_requires_the_exact_applied_closed_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, Any]
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(
        monkeypatch,
        events,
        history=lambda expected: [_joint_closed_event(expected, **overrides)],
    )
    opened: list[str] = []

    def source_reader() -> Any:
        opened.append("unexpected")
        raise AssertionError("the reader must not be created without one exact CLOSED event")

    with pytest.raises(IntegrityFailure, match="exactly one applied CLOSED event"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            source_reader,
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert opened == []
    assert events == ["hold-open", "hold-close"]
    assert not (staging / "coordination.json").exists()


def test_closed_personal_capture_requires_one_applied_closed_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events, history=[])

    def source_reader() -> Any:
        raise AssertionError("the reader must not be created without one exact CLOSED event")

    with pytest.raises(IntegrityFailure, match="exactly one applied CLOSED event"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            source_reader,
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert events == ["hold-open", "hold-close"]
    assert not (staging / "coordination.json").exists()


def test_closed_personal_capture_rejects_duplicate_applied_closed_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(
        monkeypatch,
        events,
        history=lambda expected: [
            _joint_closed_event(expected),
            _joint_closed_event(expected, event_seq=2),
        ],
    )

    def source_reader() -> Any:
        raise AssertionError("the reader must not be created for duplicate CLOSED events")

    with pytest.raises(IntegrityFailure, match="exactly one applied CLOSED event"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            source_reader,
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert events == ["hold-open", "hold-close"]
    assert not (staging / "coordination.json").exists()


def test_closed_personal_capture_rejects_naive_closed_event_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(
        monkeypatch,
        events,
        history=lambda expected: [
            _joint_closed_event(expected, recorded_at=datetime(2026, 12, 6, 0, 0, 0))
        ],
    )

    def source_reader() -> Any:
        raise AssertionError("the reader must not be created for a naive CLOSED event time")

    with pytest.raises(IntegrityFailure, match="recorded_at is not timezone-aware"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            source_reader,
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert events == ["hold-open", "hold-close"]


@pytest.mark.parametrize(
    ("timestamps", "message"),
    [
        (
            [_JOINT_CLOSED_AT - timedelta(seconds=1), _JOINT_STARTED_AT],
            "starts before the source closed",
        ),
        (
            [_JOINT_STARTED_AT, _JOINT_STARTED_AT - timedelta(seconds=1)],
            "ends before it starts",
        ),
    ],
)
def test_closed_personal_capture_rejects_reverse_database_timestamps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    timestamps: list[datetime],
    message: str,
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events, timestamps=timestamps)
    connection = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    monkeypatch.setattr(
        recovery_module,
        "_capture_personal_source_database",
        lambda *args, **kwargs: _joint_database(),
    )
    monkeypatch.setattr(
        recovery_module,
        "collect_locked_maintenance_cas",
        lambda *args, **kwargs: cast(MaintenanceCASCollection, object()),
    )

    with pytest.raises(IntegrityFailure, match=message):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(connection, events),
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert not (staging / "coordination.json").exists()
    if timestamps[0] < _JOINT_CLOSED_AT:
        assert "reader-open" not in events
        assert list(staging.iterdir()) == []


@pytest.mark.parametrize("position", ["outside", "inside", "before_archive"])
def test_closed_personal_capture_refuses_existing_coordination_without_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, position: str
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    target = staging / "coordination.json"
    existing = b'{"existing":true}\n'
    events: list[str] = []
    if position == "outside":
        target.write_bytes(existing)
    elif position == "inside":
        _patch_joint_hold(monkeypatch, events, on_enter=lambda: target.write_bytes(existing))
    else:
        _patch_joint_hold(monkeypatch, events)

    opened: list[str] = []

    reader_factory: Any

    def reject_reader() -> Any:
        opened.append("unexpected")
        raise AssertionError("the reader must not be created for an existing coordination member")

    if position == "before_archive":
        connection = _PersonalSourceConnection(
            current_user=_JOINT_READER_ROLE,
            database_oid=gate.resource.database.oid,
            cluster_data_directory=gate.resource.cluster.data_directory,
            events=events,
        )

        @contextmanager
        def open_reader() -> Iterator[_PersonalSourceConnection]:
            events.append("reader-open")
            target.write_bytes(existing)
            try:
                yield connection
            finally:
                connection.closed = True
                events.append("reader-close")

        reader_factory = open_reader
    else:
        reader_factory = reject_reader

    with pytest.raises(ContractError, match="coordination.json already exists"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            reader_factory,
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert opened == []
    assert target.read_bytes() == existing
    assert (
        events
        == {
            "outside": [],
            "inside": ["hold-open", "hold-close"],
            "before_archive": [
                "hold-open",
                "reader-open",
                "cluster",
                "reader-close",
                "hold-close",
            ],
        }[position]
    )


def test_closed_personal_capture_does_not_return_when_inventory_readback_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    connection = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def capture(reader: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def capture_cas(*args: Any, **kwargs: Any) -> MaintenanceCASCollection:
        events.append("cas")
        return cast(MaintenanceCASCollection, object())

    original_write = write_json_new
    original_open = Path.open
    read_sizes: list[int] = []

    @contextmanager
    def record_content_read(path: Path) -> Iterator[SimpleNamespace]:
        with original_open(path, "rb") as disk:

            def read(size: int = -1) -> bytes:
                read_sizes.append(size)
                return disk.read(size)

            yield SimpleNamespace(read=read)

    def track_open(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if mode == "rb" and path == staging / "content.json":
            return record_content_read(path)
        return original_open(path, mode, *args, **kwargs)

    def corrupt_after_write(path: Path, value: Any) -> str:
        digest = original_write(path, value)
        if path.name == "content.json":
            with original_open(path, "ab") as disk:
                disk.write(b" " * 65536)
        return digest

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)
    monkeypatch.setattr(recovery_module, "write_json_new", corrupt_after_write)
    monkeypatch.setattr(Path, "open", track_open)
    returned: list[_ClosedPersonalSourceCapture] = []

    with pytest.raises(IntegrityFailure, match="content.json is not canonical"):
        returned.append(
            _capture_closed_personal_source(
                cast(Any, object()),
                cast(Any, object()),
                "a" * 64,
                gate,
                _joint_reader(connection, events),
                **_joint_inputs(gate, staging, staging_identity),
            )
        )

    assert returned == []
    assert (staging / "schema.json").is_file()
    assert (staging / "content.json").stat().st_size > 65536
    expected_bytes = canonical_bytes(_joint_database().documents.content) + b"\n"
    assert read_sizes == [len(expected_bytes) + 1]
    assert not (staging / "sequences.json").exists()
    assert not (staging / "permissions.json").exists()
    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "reader-close",
        "cas",
        "hold-close",
    ]


def test_closed_personal_capture_does_not_return_when_staging_replaced_during_inventory_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    replaced = tmp_path / "inventory-replaced"
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    connection = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def capture(reader: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def capture_cas(*args: Any, **kwargs: Any) -> MaintenanceCASCollection:
        events.append("cas")
        return cast(MaintenanceCASCollection, object())

    original_write = write_json_new

    def replace_staging_after_write(path: Path, value: Any) -> str:
        digest = original_write(path, value)
        if path.name == "schema.json":
            staging.rename(replaced)
            staging.mkdir()
        return digest

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)
    monkeypatch.setattr(recovery_module, "write_json_new", replace_staging_after_write)
    returned: list[_ClosedPersonalSourceCapture] = []

    with pytest.raises(IntegrityFailure, match="joint staging root identity changed"):
        returned.append(
            _capture_closed_personal_source(
                cast(Any, object()),
                cast(Any, object()),
                "a" * 64,
                gate,
                _joint_reader(connection, events),
                **_joint_inputs(gate, staging, staging_identity),
            )
        )

    assert returned == []
    assert (replaced / "schema.json").is_file()
    assert list(staging.iterdir()) == []
    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "reader-close",
        "cas",
        "hold-close",
    ]


def test_closed_personal_capture_does_not_enter_reader_when_hold_entry_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events, enter_error=RuntimeError("maintenance lock busy"))
    opened: list[str] = []

    def source_reader() -> Any:
        opened.append("unexpected")
        raise AssertionError("the reader must not be created before the CLOSED locks")

    with pytest.raises(RuntimeError, match="maintenance lock busy"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            source_reader,
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert events == ["hold-open"]
    assert opened == []


@pytest.mark.parametrize("writer", ["ts_test", "t18p_session"])
def test_closed_personal_capture_refuses_closed_writer_as_archive_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: str
) -> None:
    gate = _joint_gate(tmp_path)
    staging, identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    with pytest.raises(ContractError, match="independent of the CLOSED writers"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(_PersonalSourceConnection(current_user=writer), events),
            **_joint_inputs(gate, staging, identity, expected_reader_role=writer),
        )
    assert events == []


@pytest.mark.parametrize("parent", ["cas", "cluster"])
def test_closed_personal_capture_refuses_source_nested_staging_before_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parent: str
) -> None:
    gate = _joint_gate(tmp_path)
    staging, identity = _joint_staging(tmp_path / parent)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)

    with pytest.raises(PathError, match="overlaps a source directory"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(_PersonalSourceConnection(), events),
            **_joint_inputs(gate, staging, identity),
        )

    assert events == ["hold-open", "hold-close"]
    assert list(staging.iterdir()) == []


@pytest.mark.parametrize("wrong", [{"host": "127.0.0.2"}, {"current_user": "t18p_wrong_reader"}])
def test_closed_personal_capture_rejects_reader_before_calling_cluster_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: dict[str, Any]
) -> None:
    gate = _joint_gate(tmp_path)
    staging, identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader_fields = {"current_user": _JOINT_READER_ROLE, **wrong}
    reader = _PersonalSourceConnection(**reader_fields)

    with pytest.raises(EnvironmentError):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(reader, events),
            **_joint_inputs(gate, staging, identity),
        )

    assert not any("maintenance_cluster_identity_v2" in item for item in reader.statements)
    assert events == ["hold-open", "reader-open", "reader-close", "hold-close"]


@pytest.mark.parametrize("suppress_error", [True, False])
def test_closed_personal_capture_requires_database_result_and_actual_reader_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suppress_error: bool
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    reader = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    @contextmanager
    def broken_reader() -> Iterator[_PersonalSourceConnection]:
        try:
            yield reader
        except ToolFailure:
            assert suppress_error
            reader.closed = True

    def database_capture(*args: Any, **kwargs: Any) -> _PersonalSourceCapture:
        if suppress_error:
            raise ToolFailure("simulated dump failure")
        return _joint_database()

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", database_capture)
    with pytest.raises(IntegrityFailure, match="reader did not complete and close"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            cast(Any, broken_reader),
            **_joint_inputs(gate, staging, identity),
        )

    assert not (staging / "cas").exists()


def test_closed_personal_capture_rejects_another_cluster_before_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    connection = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_system_identifier="7000000002",
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    unexpected: list[str] = []

    def capture(*args: Any, **kwargs: Any) -> _PersonalSourceCapture:
        unexpected.append("database")
        raise AssertionError("a different cluster must not reach database capture")

    def capture_cas(*args: Any, **kwargs: Any) -> MaintenanceCASCollection:
        unexpected.append("cas")
        raise AssertionError("a different cluster must not reach CAS capture")

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)

    with pytest.raises(EnvironmentError, match="cluster identity differs"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(connection, events),
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert unexpected == []
    assert events == ["hold-open", "reader-open", "cluster", "reader-close", "hold-close"]
    assert "maintenance_cluster_identity_v2" in connection.statements[-1]
    assert not any("alembic_version" in statement for statement in connection.statements)


def test_closed_personal_capture_rejects_staging_identity_replacement_before_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(monkeypatch, events)
    connection = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )
    cas_calls: list[str] = []

    def replace_staging(reader: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        staging.rename(tmp_path / "replaced-set")
        staging.mkdir()
        return _joint_database()

    def capture_cas(*args: Any, **kwargs: Any) -> MaintenanceCASCollection:
        cas_calls.append("unexpected")
        raise AssertionError("a replaced staging directory must not receive CAS")

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", replace_staging)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)

    with pytest.raises(IntegrityFailure, match="joint staging root identity changed"):
        _capture_closed_personal_source(
            cast(Any, object()),
            cast(Any, object()),
            "a" * 64,
            gate,
            _joint_reader(connection, events),
            **_joint_inputs(gate, staging, staging_identity),
        )

    assert cas_calls == []
    assert not (staging / "cas").exists()
    assert (tmp_path / "replaced-set").is_dir()
    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "reader-close",
        "hold-close",
    ]


def test_closed_personal_capture_does_not_return_when_hold_exit_recheck_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    gate = _joint_gate(tmp_path)
    staging, staging_identity = _joint_staging(tmp_path)
    events: list[str] = []
    _patch_joint_hold(
        monkeypatch,
        events,
        exit_error=RuntimeError("final gate and drain recheck failed"),
    )
    connection = _PersonalSourceConnection(
        current_user=_JOINT_READER_ROLE,
        database_oid=gate.resource.database.oid,
        cluster_data_directory=gate.resource.cluster.data_directory,
        events=events,
    )

    def capture(reader: Any, **kwargs: Any) -> _PersonalSourceCapture:
        events.append("database")
        return _joint_database()

    def capture_cas(*args: Any, **kwargs: Any) -> MaintenanceCASCollection:
        events.append("cas")
        return cast(MaintenanceCASCollection, object())

    monkeypatch.setattr(recovery_module, "_capture_personal_source_database", capture)
    monkeypatch.setattr(recovery_module, "collect_locked_maintenance_cas", capture_cas)
    returned: list[_ClosedPersonalSourceCapture] = []

    with pytest.raises(RuntimeError, match="final gate and drain recheck failed"):
        returned.append(
            _capture_closed_personal_source(
                cast(Any, object()),
                cast(Any, object()),
                "a" * 64,
                gate,
                _joint_reader(connection, events),
                **_joint_inputs(gate, staging, staging_identity),
            )
        )

    assert returned == []
    assert events == [
        "hold-open",
        "reader-open",
        "cluster",
        "database",
        "reader-close",
        "cas",
        "hold-close",
    ]
    assert (staging / "coordination.json").is_file()
    assert not (staging / "manifest.json").exists()
    assert not (staging / "closure.json").exists()
    assert not (staging / "completion.json").exists()
