"""T18-A RecoverySet v1 contract, path, digest and OS-isolation unit evidence."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from trading_system.platform.recovery import (
    backup,
    isolate_cas,
    provision_owner,
    restore,
    restore_cas_isolation,
)
from trading_system.platform.recovery_contracts import (
    AUTHORIZED_RUNTIME_STOP_BYTES,
    RECOVERY_SET_VERSION,
    RESTORE_RECEIPT_VERSION,
    CASInventory,
    CASObject,
    CompletionMarker,
    ContractError,
    DatabaseArtifact,
    EnvironmentError,
    IntegrityFailure,
    IsolationFailure,
    PathError,
    RecoveryManifest,
    RestoreReceipt,
    SourceIdentity,
    StageRecord,
    ToolFailure,
    authorized_runtime_root,
    canonical_digest,
    cas_object_path,
    document_digest,
    load_completion,
    load_manifest,
    load_restore_receipt,
    read_environment_file,
    validate_owner_environment,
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


def test_cas_key_and_path_containment(tmp_path: Path) -> None:
    root = tmp_path / "cas"
    root.mkdir()
    path = cas_object_path(root, KEY)
    assert path == root / KEY
    for bad in ("../../escape", "sha256/ab/" + "0" * 63, "sha256/zz/" + "a" * 64):
        with pytest.raises(ContractError):
            cas_object_path(root, bad)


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
