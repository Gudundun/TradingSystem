"""T18-A real independent-process hard exits, refusals and retained failures."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import text

from tests import t18a_support as support
from trading_system.platform.cas import LocalCAS
from trading_system.platform.recovery import backup, restore
from trading_system.platform.recovery_contracts import (
    CompletionMarker,
    ContractError,
    DatabaseArtifact,
    directory_usage,
    document_digest,
    file_sha256,
    load_completion,
    load_creation_receipt,
    load_manifest,
    write_json_new,
)

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class SetArtifact:
    run: Path
    set_id: str
    source_values: dict[str, str]


@pytest.fixture(scope="module")
def minimal_set() -> Iterator[SetArtifact]:
    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    try:
        LocalCAS(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects").put_bytes(
            b"T18-A minimal synthetic object"
        )
        set_id = str(uuid4())
        backup = support.worker_run(run, operation="BACKUP", set_id=set_id, label="minimal-backup")
        assert backup.returncode == 0, (backup.stdout, backup.stderr)
    finally:
        support.stop_cluster(owner, values)
    yield SetArtifact(run, set_id, values)


@pytest.fixture
def fault_source() -> Iterator[SetArtifact]:
    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    try:
        cas = LocalCAS(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects")
        cas.put_bytes(b"T18-A fault synthetic object one")
        cas.put_bytes(b"T18-A fault synthetic object two")
        yield SetArtifact(run, "", values)
    finally:
        support.stop_cluster(owner, values)


@pytest.fixture
def session_source() -> Iterator[tuple[Path, dict[str, str], Any]]:
    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    connection = psycopg.connect(
        host=values["TS_DB_HOST"],
        port=int(values["TS_DB_PORT"]),
        user="ts_test",
        password=values["TS_DB_PASSWORD"],
        dbname="ai_investment_test",
        autocommit=True,
    )
    try:
        yield run, values, connection
    finally:
        connection.close()
        support.stop_cluster(owner, values)


def _boundary(run: Path, name: str) -> dict[str, Any] | None:
    files = [
        path
        for path in support.boundary_files(run)
        if json.loads(path.read_text(encoding="utf-8"))["boundary"] == name
    ]
    if not files:
        return None
    latest = max(files, key=lambda path: path.stat().st_mtime)
    return dict(json.loads(latest.read_text(encoding="utf-8")))


def _target(run: Path) -> tuple[str, Path, dict[str, str]]:
    case_id = str(uuid4())
    owner = run / "targets" / case_id
    values = support.provision(owner, port=63182 if os.name == "nt" else None, migrate=False)
    return case_id, owner, values


def test_backup_hard_exits_leave_incomplete_sets(fault_source: SetArtifact) -> None:
    expected = ["AFTER_DUMP", "AFTER_CAS_COPY", "BEFORE_COMPLETION"]
    before = (
        len(list((fault_source.run / "sets").glob("*")))
        if (fault_source.run / "sets").is_dir()
        else 0
    )
    for boundary in expected:
        set_id = str(uuid4())
        result = support.worker_run(
            fault_source.run,
            operation="BACKUP",
            set_id=set_id,
            fault=boundary,
            label=f"backup-{boundary}",
        )
        assert result.returncode == 17, (boundary, result.returncode, result.stdout)
        set_path = fault_source.run / "sets" / set_id
        assert set_path.is_dir()
        assert not (set_path / "completion.json").exists()
        markers = [
            path
            for path in support.boundary_files(fault_source.run)
            if json.loads(path.read_text(encoding="utf-8"))["boundary"] == boundary
        ]
        assert markers, boundary
        support.clear_source_isolation(fault_source.run)
    after = len(list((fault_source.run / "sets").glob("*")))
    assert after == before + len(expected)


def test_unknown_session_blocks_backup(session_source: tuple[Path, dict[str, str], Any]) -> None:
    run, _, connection = session_source
    assert connection.execute("SELECT 1").fetchone() == (1,)
    set_id = str(uuid4())
    result = support.worker_run(run, operation="BACKUP", set_id=set_id, label="unknown-session")
    assert result.returncode == 1
    assert "RECOVERY_UNKNOWN_SESSION" in result.stdout
    assert not (run / "sets" / set_id / "completion.json").exists()


def test_restore_refuses_non_empty_target(minimal_set: SetArtifact) -> None:
    case_id = str(uuid4())
    owner = minimal_set.run / "targets" / case_id
    values = support.provision(owner, port=63182 if os.name == "nt" else None, migrate=True)
    try:
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            label="nonempty-target",
        )
        assert result.returncode == 1
        assert not (owner / "restore-receipt.json").exists()
    finally:
        support.stop_cluster(owner, values)


def test_restore_hard_exits_leave_partial_targets(minimal_set: SetArtifact) -> None:
    for boundary in ("AFTER_RESTORE_DB", "DURING_VERIFY", "BEFORE_RECEIPT"):
        case_id, owner, values = _target(minimal_set.run)
        try:
            result = support.worker_run(
                minimal_set.run,
                operation="RESTORE",
                set_id=minimal_set.set_id,
                case_id=case_id,
                fault=boundary,
                label=f"restore-{boundary}",
            )
            assert result.returncode == 17, (boundary, result.returncode, result.stdout)
            assert owner.is_dir()
            assert not (owner / "restore-receipt.json").exists()
            markers = [
                path
                for path in support.boundary_files(minimal_set.run)
                if json.loads(path.read_text(encoding="utf-8"))["boundary"] == boundary
            ]
            assert markers, boundary
        finally:
            support.stop_cluster(owner, values)


def _fake_target(run: Path, *, port: str, environment: str = "TEST") -> Path:
    case_id = str(uuid4())
    target = run / "targets" / case_id
    target.mkdir(parents=True)
    (target / "cluster").mkdir()
    (target / "storage").mkdir()
    (target / ".admin-password").write_text("dummy-admin", encoding="utf-8")
    (target / ".test.env").write_text(
        "\n".join(
            [
                f"TS_ENVIRONMENT={environment}",
                "TS_DB_HOST=127.0.0.1",
                f"TS_DB_PORT={port}",
                "TS_DB_PASSWORD=dummy",
                f"TS_STORAGE_ROOT={target / 'storage'}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return target


def test_wrong_port_and_prod_environment_are_rejected(minimal_set: SetArtifact) -> None:
    for port, environment in (("63181", "TEST"), ("63182", "PROD")):
        target = _fake_target(minimal_set.run, port=port, environment=environment)
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=target.name,
            label=f"wrong-env-{environment}-{port}",
        )
        assert result.returncode == 1
        assert '"ok": true' not in result.stdout
        assert not (target / "restore-receipt.json").exists()


def test_restore_rejects_corrupt_dump_tool_failure(minimal_set: SetArtifact) -> None:
    new_set = str(uuid4())
    copied = support.clone_set(minimal_set.run, minimal_set.set_id, new_set)
    manifest = load_manifest(copied / "manifest.json")
    completion = load_completion(copied / "completion.json", manifest)
    (copied / "db.dump").write_bytes(b"not a PostgreSQL archive")
    updated = manifest.model_copy(
        update={
            "database": DatabaseArtifact(
                file="db.dump",
                format="custom",
                sha256=hashlib.sha256((copied / "db.dump").read_bytes()).hexdigest(),
                size=(copied / "db.dump").stat().st_size,
            ),
            "manifest_sha256": "0" * 64,
        }
    )
    updated = updated.model_copy(
        update={"manifest_sha256": document_digest(updated, exclude="manifest_sha256")}
    )
    (copied / "manifest.json").unlink()
    write_json_new(copied / "manifest.json", updated)
    (copied / "completion.json").unlink()
    write_json_new(
        copied / "completion.json",
        CompletionMarker(
            recovery_set_version="t18a.recovery-set@1",
            set_id=updated.set_id,
            operation_id=updated.operation_id,
            manifest_sha256=updated.manifest_sha256,
            completed_at=completion.completed_at,
            publish_stage=completion.publish_stage,
        ),
    )
    case_id, owner, values = _target(minimal_set.run)
    try:
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=new_set,
            case_id=case_id,
            label="corrupt-dump",
        )
        assert result.returncode == 1
        assert "RECOVERY_TOOL_FAILED" in result.stdout
        assert not (owner / "restore-receipt.json").exists()
    finally:
        support.stop_cluster(owner, values)


def test_unsupported_recovery_set_version_is_rejected(minimal_set: SetArtifact) -> None:
    new_set = str(uuid4())
    copied = support.clone_set(minimal_set.run, minimal_set.set_id, new_set)
    document = json.loads((copied / "manifest.json").read_text(encoding="utf-8"))
    document["recovery_set_version"] = "t18a.recovery-set@2"
    (copied / "manifest.json").unlink()
    write_json_new(copied / "manifest.json", document)
    result = support.worker_run(
        minimal_set.run,
        operation="RESTORE",
        set_id=new_set,
        case_id=str(uuid4()),
        label="unsupported-version",
    )
    assert result.returncode == 1
    assert '"ok": true' not in result.stdout


def test_backup_in_progress_hard_exits(fault_source: SetArtifact) -> None:
    set_id = str(uuid4())
    started = support.start_worker(
        fault_source.run,
        operation="BACKUP",
        set_id=set_id,
        fault="DURING_DUMP",
        label="in-progress-DURING_DUMP",
    )
    sync_directory = support.wait_sync_ready(fault_source.run, "DURING_DUMP")
    marker: dict[str, Any] | None = None
    summary: dict[str, Any] | None = None
    result: subprocess.CompletedProcess[str] | None = None
    body_error: BaseException | None = None
    cleanup_error: BaseException | None = None
    try:
        with support.backend_probe(
            fault_source.source_values,
            fault_source.run / "source",
            "t18a-pg-dump",
        ) as probe:
            with support.external_lock(
                fault_source.source_values,
                fault_source.run / "source",
                ["LOCK TABLE workflow.runs IN ACCESS EXCLUSIVE MODE"],
            ):
                try:
                    support.release_sync(sync_directory)
                    result = support.finish_worker(started, timeout=180)
                    marker = _boundary(fault_source.run, "DURING_DUMP")
                    assert marker is not None
                    summary = marker["summary"]
                    assert summary["child_start_token"]
                    assert summary["backend_pid"]
                    assert "xact_start" in summary
                except BaseException as exc:
                    body_error = exc
                finally:
                    try:
                        identity = support.owned_child_identity(marker, sync_directory)
                        if identity is None:
                            raise support.SupportError("owned child identity is unavailable")
                        assert support.terminate_and_wait(
                            int(identity["child_pid"]),
                            str(identity["tool"]),
                            identity["child_start_token"],
                        )
                    except BaseException as exc:
                        cleanup_error = exc
                try:
                    backend_pid = (
                        int(summary["backend_pid"])
                        if summary is not None and "backend_pid" in summary
                        else None
                    )
                    if not probe.terminate(
                        backend_pid,
                        summary.get("backend_start") if summary else None,
                        summary.get("xact_start") if summary else None,
                    ):
                        raise support.SupportError("bound backend is unavailable")
                    probe.wait_absent()
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    else:
                        cleanup_error.add_note(f"backend probe also failed: {type(exc).__name__}")
        if body_error is not None:
            if cleanup_error is not None:
                body_error.add_note(f"cleanup also failed: {type(cleanup_error).__name__}")
            raise body_error
        if cleanup_error is not None:
            raise cleanup_error
        assert result is not None and result.returncode == 17, (
            None if result is None else (result.returncode, result.stdout)
        )
        assert summary is not None and summary["in_progress"] is True
        assert summary["sync_label"] == "lock_wait"
        assert support.wait_backend_gone(
            fault_source.source_values,
            fault_source.run / "source",
            int(summary["backend_pid"]),
        ) == (0, 0, 0)
        assert not (fault_source.run / "sets" / set_id / "completion.json").exists()
        assert (fault_source.run / "sets" / set_id / "db.dump.tmp").exists()
    finally:
        support.clear_source_isolation(fault_source.run)

    set_id = str(uuid4())
    result = support.worker_run(
        fault_source.run,
        operation="BACKUP",
        set_id=set_id,
        fault="DURING_CAS_COPY",
        label="in-progress-DURING_CAS_COPY",
    )
    assert result.returncode == 17, (result.returncode, result.stdout)
    marker = _boundary(fault_source.run, "DURING_CAS_COPY")
    assert marker is not None
    summary = marker["summary"]
    assert summary["in_progress"] is True
    assert int(summary["copied"]) < int(summary["total"])
    files = [
        path for path in (fault_source.run / "sets" / set_id / "cas").rglob("*") if path.is_file()
    ]
    assert 0 < len(files) == int(summary["copied"])
    assert not (fault_source.run / "sets" / set_id / "completion.json").exists()
    support.clear_source_isolation(fault_source.run)


def test_restore_in_progress_hard_exit(minimal_set: SetArtifact) -> None:
    case_id, owner, values = _target(minimal_set.run)
    try:
        started = support.start_worker(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            fault="DURING_RESTORE_DB",
            label="in-progress-restore",
        )
        sync_directory = support.wait_sync_ready(minimal_set.run, "DURING_RESTORE_DB")
        marker: dict[str, Any] | None = None
        summary: dict[str, Any] | None = None
        result: subprocess.CompletedProcess[str] | None = None
        body_error: BaseException | None = None
        cleanup_error: BaseException | None = None
        with support.backend_probe(values, owner, "t18a-pg-restore") as probe:
            with support.external_lock(
                values,
                owner,
                ["LOCK TABLE pg_catalog.pg_proc IN ACCESS EXCLUSIVE MODE"],
            ):
                try:
                    support.release_sync(sync_directory)
                    result = support.finish_worker(started, timeout=180)
                    marker = _boundary(minimal_set.run, "DURING_RESTORE_DB")
                    assert marker is not None
                    summary = marker["summary"]
                    assert summary["child_start_token"]
                    assert summary["backend_pid"]
                    assert "xact_start" in summary
                except BaseException as exc:
                    body_error = exc
                finally:
                    try:
                        identity = support.owned_child_identity(marker, sync_directory)
                        if identity is None:
                            raise support.SupportError("owned child identity is unavailable")
                        assert support.terminate_and_wait(
                            int(identity["child_pid"]),
                            str(identity["tool"]),
                            identity["child_start_token"],
                        )
                    except BaseException as exc:
                        cleanup_error = exc
                try:
                    backend_pid = (
                        int(summary["backend_pid"])
                        if summary is not None and "backend_pid" in summary
                        else None
                    )
                    if not probe.terminate(
                        backend_pid,
                        summary.get("backend_start") if summary else None,
                        summary.get("xact_start") if summary else None,
                    ):
                        raise support.SupportError("bound backend is unavailable")
                    probe.wait_absent()
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    else:
                        cleanup_error.add_note(f"backend probe also failed: {type(exc).__name__}")
        if body_error is not None:
            if cleanup_error is not None:
                body_error.add_note(f"cleanup also failed: {type(cleanup_error).__name__}")
            raise body_error
        if cleanup_error is not None:
            raise cleanup_error
        assert result is not None and result.returncode == 17, (
            None if result is None else (result.returncode, result.stdout)
        )
        assert summary is not None and summary["in_progress"] is True
        assert summary["sync_label"] == "catalog_lock_wait"
        assert support.wait_backend_gone(values, owner, int(summary["backend_pid"])) == (0, 0, 0)
        assert not (owner / "restore-receipt.json").exists()
        assert support.login_denied(values)
        assert not support.relation_exists(values, owner, "public.alembic_version")
    finally:
        support.stop_cluster(owner, values)


def test_real_pgdump_identity_exception_cleans_child(
    fault_source: SetArtifact, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.platform import recovery as recovery_module

    operation_id = str(uuid4())
    evidence = fault_source.run / "evidence" / operation_id
    evidence.mkdir(parents=True)
    executable = "pg_dump.exe" if os.name == "nt" else "pg_dump"
    args = [
        str(support.pg_bin() / executable),
        "--host",
        fault_source.source_values["TS_DB_HOST"],
        "--port",
        fault_source.source_values["TS_DB_PORT"],
        "--username",
        support.ADMIN_ROLE,
        "--dbname",
        support.EXPECTED_DATABASE,
        "--format=custom",
        "--file",
        str(evidence / "child.dump"),
    ]
    monkeypatch.setattr(recovery_module, "_await_test_lock", lambda *a, **k: None)

    def fail(pid: int) -> str:
        time.sleep(0.5)
        raise RuntimeError("synthetic identity query failure")

    monkeypatch.setattr(recovery_module, "_process_start_token", fail)
    with pytest.raises(RuntimeError, match="synthetic identity query failure"):
        recovery_module._run_tool_in_progress(  # noqa: SLF001
            args,
            environment=os.environ,
            log_path=evidence / "pg_dump.log",
            passwords=(support.admin_password(fault_source.run / "source"),),
            read_only=True,
            application_name="t18a-pg-dump",
            fault="DURING_DUMP",
            boundary="DURING_DUMP",
            run_dir=fault_source.run,
            operation_id=operation_id,
            exit_fn=lambda code: None,
            progress=lambda: None,
            sync_label="lock_wait",
        )
    assert (
        support.wait_application_backend_gone(
            fault_source.source_values,
            fault_source.run / "source",
            "t18a-pg-dump",
        )
        == 0
    )


def test_in_progress_timeout_cleanup_is_bounded(fault_source: SetArtifact) -> None:
    started = support.start_worker(
        fault_source.run,
        operation="BACKUP",
        set_id=str(uuid4()),
        fault="DURING_DUMP",
        label="timeout-cleanup",
    )
    support.wait_sync_ready(fault_source.run, "DURING_DUMP")
    try:
        with pytest.raises(support.SupportError):
            support.finish_worker(started, timeout=1)
        assert started.process.poll() is not None
        engine = support.admin_engine(fault_source.source_values, fault_source.run / "source")
        try:
            with engine.connect() as connection:
                count = int(
                    connection.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE application_name='t18a-pg-dump'"
                        )
                    )
                )
        finally:
            engine.dispose()
        assert count == 0
    finally:
        support.clear_source_isolation(fault_source.run)


def test_in_progress_timeout_after_tool_start_cleans_child(
    fault_source: SetArtifact,
) -> None:
    started = support.start_worker(
        fault_source.run,
        operation="BACKUP",
        set_id=str(uuid4()),
        fault="DURING_DUMP",
        label="timeout-after-tool-start",
    )
    sync_directory = support.wait_sync_ready(fault_source.run, "DURING_DUMP")
    support.terminate_application_backend(
        fault_source.source_values,
        fault_source.run / "source",
        "t18a-recovery",
    )
    child: dict[str, Any] | None = None
    body_error: BaseException | None = None
    cleanup_error: BaseException | None = None
    try:
        with support.backend_probe(
            fault_source.source_values,
            fault_source.run / "source",
            "t18a-pg-dump",
        ) as probe:
            with support.external_lock(
                fault_source.source_values,
                fault_source.run / "source",
                ["LOCK TABLE workflow.runs IN ACCESS EXCLUSIVE MODE"],
            ):
                try:
                    support.release_sync(sync_directory)
                    child = support.wait_child_start(fault_source.run, "DURING_DUMP")
                    with pytest.raises(support.SupportError):
                        support.finish_worker(started, timeout=0.0)
                except BaseException as exc:
                    body_error = exc
                finally:
                    try:
                        if child is None:
                            child = support.read_child_start(sync_directory)
                        if child is None:
                            raise support.SupportError("owned child identity is unavailable")
                        assert support.terminate_and_wait(
                            int(child["child_pid"]),
                            str(child["tool"]),
                            child["child_start_token"],
                        )
                    except BaseException as exc:
                        cleanup_error = exc
                try:
                    if not probe.terminate():
                        raise support.SupportError("bound backend is unavailable")
                    probe.wait_absent()
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    else:
                        cleanup_error.add_note(f"backend probe also failed: {type(exc).__name__}")
        if body_error is not None:
            if cleanup_error is not None:
                body_error.add_note(f"cleanup also failed: {type(cleanup_error).__name__}")
            raise body_error
        if cleanup_error is not None:
            raise cleanup_error
        assert started.process.poll() is not None
        assert not (fault_source.run / "sets").exists() or not any(
            (fault_source.run / "sets").glob("*/completion.json")
        )
    finally:
        support.clear_source_isolation(fault_source.run)


def test_in_progress_missing_marker_uses_child_start(
    fault_source: SetArtifact,
) -> None:
    started = support.start_worker(
        fault_source.run,
        operation="BACKUP",
        set_id=str(uuid4()),
        fault="DURING_DUMP",
        label="missing-marker",
    )
    sync_directory = support.wait_sync_ready(fault_source.run, "DURING_DUMP")
    child: dict[str, Any] | None = None
    body_error: BaseException | None = None
    cleanup_error: BaseException | None = None
    try:
        with support.backend_probe(
            fault_source.source_values,
            fault_source.run / "source",
            "t18a-pg-dump",
        ) as probe:
            with support.external_lock(
                fault_source.source_values,
                fault_source.run / "source",
                [
                    "LOCK TABLE workflow.runs IN ACCESS EXCLUSIVE MODE",
                    "LOCK TABLE pg_catalog.pg_proc IN ACCESS EXCLUSIVE MODE",
                ],
            ):
                try:
                    support.release_sync(sync_directory)
                    child = support.wait_child_start(fault_source.run, "DURING_DUMP")
                    result = support.finish_worker(started, timeout=180)
                    assert result.returncode == 17
                    for path in (fault_source.run / "evidence").glob(
                        "*/boundary-DURING_DUMP-*.json"
                    ):
                        path.unlink()
                    marker = _boundary(fault_source.run, "DURING_DUMP")
                    assert marker is None
                except BaseException as exc:
                    body_error = exc
                finally:
                    try:
                        if child is None:
                            child = support.read_child_start(sync_directory)
                        if child is None:
                            raise support.SupportError("owned child identity is unavailable")
                        assert support.terminate_and_wait(
                            int(child["child_pid"]),
                            str(child["tool"]),
                            child["child_start_token"],
                        )
                    except BaseException as exc:
                        cleanup_error = exc
                try:
                    if not probe.terminate():
                        raise support.SupportError("bound backend is unavailable")
                    probe.wait_absent()
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    else:
                        cleanup_error.add_note(f"backend probe also failed: {type(exc).__name__}")
        if body_error is not None:
            if cleanup_error is not None:
                body_error.add_note(f"cleanup also failed: {type(cleanup_error).__name__}")
            raise body_error
        if cleanup_error is not None:
            raise cleanup_error
        assert started.process.poll() is not None
        assert (
            support.wait_application_backend_gone(
                fault_source.source_values,
                fault_source.run / "source",
                "t18a-pg-dump",
            )
            == 0
        )
        assert not (fault_source.run / "sets").exists() or not any(
            (fault_source.run / "sets").glob("*/completion.json")
        )
    finally:
        support.clear_source_isolation(fault_source.run)


def test_restore_owner_rebuild_failure_records_stage(minimal_set: SetArtifact) -> None:
    new_set = str(uuid4())
    copied = support.clone_set(minimal_set.run, minimal_set.set_id, new_set)
    old_manifest = load_manifest(copied / "manifest.json")
    completion = load_completion(copied / "completion.json", old_manifest)
    rebuild_path = copied / "owner-rebuild.json"
    rebuild_path.unlink()
    write_json_new(rebuild_path, {"states": [{"injected": True}]})
    artifacts = dict(old_manifest.artifacts)
    artifacts["owner-rebuild.json"] = file_sha256(rebuild_path)
    manifest = old_manifest.model_copy(update={"artifacts": artifacts, "manifest_sha256": "0" * 64})
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    (copied / "manifest.json").unlink()
    write_json_new(copied / "manifest.json", manifest)
    (copied / "completion.json").unlink()
    write_json_new(
        copied / "completion.json",
        completion.model_copy(update={"manifest_sha256": manifest.manifest_sha256}),
    )
    case_id, owner, values = _target(minimal_set.run)
    try:
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=new_set,
            case_id=case_id,
            label="owner-rebuild-failure",
        )
        assert result.returncode == 1
        assert "RECOVERY_VERIFICATION_FAILED" in result.stdout
        assert not (owner / "restore-receipt.json").exists()
        rejection = support.latest_rejection(minimal_set.run)
        assert rejection is not None
        data = json.loads(rejection.read_text(encoding="utf-8"))
        assert data["stage"] == "OWNER_REBUILD"
        assert data["log_reference"] == "OWNER_REBUILD.log"
        log = minimal_set.run / "evidence" / data["operation_id"] / "OWNER_REBUILD.log"
        assert log.is_file()
        lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        assert lines[0]["event"] == "START"
        assert lines[-1]["event"] == "END"
        assert lines[-1]["exit_code"] == 1
        assert lines[-1]["error_category"]
        assert hashlib.sha256(log.read_bytes()).hexdigest() == data["stage_evidence_sha256"]
    finally:
        support.stop_cluster(owner, values)


def test_restore_pre_gate_refuses_existing_login(minimal_set: SetArtifact) -> None:
    case_id, owner, values = _target(minimal_set.run)
    connection = psycopg.connect(
        host=values["TS_DB_HOST"],
        port=int(values["TS_DB_PORT"]),
        user="ts_test",
        password=values["TS_DB_PASSWORD"],
        dbname="ai_investment_test",
        autocommit=True,
    )
    try:
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            label="existing-login",
        )
        assert result.returncode == 1
        assert "RECOVERY_UNKNOWN_SESSION" in result.stdout
        assert support.login_denied(values)
        assert not (owner / "restore-receipt.json").exists()
        assert not support.relation_exists(values, owner, "public.alembic_version")
        assert connection.execute("SELECT 1").fetchone() == (1,)
    finally:
        connection.close()
        support.stop_cluster(owner, values)


def test_restore_pre_gate_refuses_nonempty_cas(minimal_set: SetArtifact) -> None:
    case_id, owner, values = _target(minimal_set.run)
    try:
        foreign = owner / "storage" / "test" / "objects"
        foreign.mkdir(parents=True)
        (foreign / "foreign-object").write_bytes(b"foreign")
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            label="nonempty-cas",
        )
        assert result.returncode == 1
        assert "RECOVERY_CONTRACT_REJECTED" in result.stdout
        assert support.login_denied(values)
        assert not (owner / "restore-receipt.json").exists()
        assert not support.relation_exists(values, owner, "public.alembic_version")
    finally:
        support.stop_cluster(owner, values)


def test_restore_pre_gate_refuses_application_function(
    minimal_set: SetArtifact,
) -> None:
    case_id, owner, values = _target(minimal_set.run)
    try:
        engine = support.admin_engine(values, owner)
        try:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "CREATE FUNCTION public.t18a_probe() RETURNS int LANGUAGE sql AS 'SELECT 1'"
                    )
                )
        finally:
            engine.dispose()
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            label="application-function",
        )
        assert result.returncode == 1
        assert "RECOVERY_CONTRACT_REJECTED" in result.stdout
        assert support.login_denied(values)
        assert not (owner / "restore-receipt.json").exists()
        assert not support.relation_exists(values, owner, "public.alembic_version")
    finally:
        support.stop_cluster(owner, values)


def test_restore_after_db_fault_keeps_login_denied(minimal_set: SetArtifact) -> None:
    case_id, owner, values = _target(minimal_set.run)
    try:
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            fault="AFTER_RESTORE_DB",
            label="after-db-nologin",
        )
        assert result.returncode == 17
        assert support.login_denied(values)
        assert not (owner / "restore-receipt.json").exists()
        # This boundary is after the committed DB restore; the login lock and
        # missing receipt are the required invariants, not an empty database.
        assert support.relation_exists(values, owner, "public.alembic_version")
    finally:
        support.stop_cluster(owner, values)


def test_budget_refuses_backup_before_growth() -> None:
    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    try:
        LocalCAS(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects").put_bytes(
            b"T18-A budget object"
        )
        usage = directory_usage(support.runtime_root())
        with pytest.raises(ContractError):
            backup(run, str(uuid4()), runtime_budget=usage + 1)
    finally:
        support.stop_cluster(owner, values)


def test_budget_refuses_restore_before_growth(minimal_set: SetArtifact) -> None:
    case_id, owner, values = _target(minimal_set.run)
    try:
        usage = directory_usage(support.runtime_root())
        with pytest.raises(ContractError):
            restore(
                minimal_set.run,
                minimal_set.set_id,
                case_id,
                runtime_budget=usage + 1,
            )
        assert not (owner / "restore-receipt.json").exists()
    finally:
        support.stop_cluster(owner, values)


def test_cas_nested_missing_object_blocks_backup() -> None:
    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    try:
        support.generate_source(values, run)
        cas = LocalCAS(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects")
        cas.put_bytes(
            json.dumps(
                {"raw_key": "sha256/00/" + "0" * 64},
                sort_keys=True,
            ).encode("utf-8")
        )
        set_id = str(uuid4())
        result = support.worker_run(run, operation="BACKUP", set_id=set_id, label="missing-nested")
        assert result.returncode == 1
        assert "RECOVERY_INTEGRITY_FAILED" in result.stdout
        assert not (run / "sets" / set_id / "completion.json").exists()
        _assert_closure_failure(run)
    finally:
        support.stop_cluster(owner, values)


def test_cas_wrong_typed_version_blocks_backup() -> None:
    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    try:
        support.generate_source(values, run)
        engine = support.engine_for(values)
        try:
            with engine.connect() as connection:
                row = connection.execute(
                    text("SELECT id, version FROM pcr.plans ORDER BY generated_at LIMIT 1")
                ).one()
        finally:
            engine.dispose()
        plan_id, version = str(row[0]), int(row[1])
        cas = LocalCAS(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects")
        cas.put_bytes(
            json.dumps(
                {"ref": {"object_id": plan_id, "version": str(version + 1)}},
                sort_keys=True,
            ).encode("utf-8")
        )
        set_id = str(uuid4())
        result = support.worker_run(run, operation="BACKUP", set_id=set_id, label="wrong-version")
        assert result.returncode == 1
        assert "RECOVERY_INTEGRITY_FAILED" in result.stdout
        assert not (run / "sets" / set_id / "completion.json").exists()
        _assert_closure_failure(run)
    finally:
        support.stop_cluster(owner, values)


def test_verify_rejects_extra_role_grants(minimal_set: SetArtifact) -> None:
    case_id, owner, values = _target(minimal_set.run)
    try:
        restore_result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            label="role-grants-restore",
        )
        assert restore_result.returncode == 0
        engine = support.admin_engine(values, owner)
        try:
            with engine.begin() as connection:
                connection.execute(text("GRANT pg_write_all_data TO t18a_verify"))
            denied = support.worker_run(
                minimal_set.run,
                operation="VERIFY",
                set_id=minimal_set.set_id,
                case_id=case_id,
                label="write-all-data-grant",
            )
            assert denied.returncode == 1
            with engine.begin() as connection:
                connection.execute(text("REVOKE pg_write_all_data FROM t18a_verify"))
                connection.execute(
                    text("GRANT CREATE ON DATABASE ai_investment_test TO t18a_verify")
                )
            create_denied = support.worker_run(
                minimal_set.run,
                operation="VERIFY",
                set_id=minimal_set.set_id,
                case_id=case_id,
                label="database-create-grant",
            )
            assert create_denied.returncode == 1
            with engine.begin() as connection:
                connection.execute(
                    text("REVOKE CREATE ON DATABASE ai_investment_test FROM t18a_verify")
                )
            allowed = support.worker_run(
                minimal_set.run,
                operation="VERIFY",
                set_id=minimal_set.set_id,
                case_id=case_id,
                label="role-grants-clean",
            )
            assert allowed.returncode == 0, allowed.stdout
        finally:
            engine.dispose()
    finally:
        support.stop_cluster(owner, values)


def test_creation_receipt_and_raw_cluster_link_gate() -> None:
    first = support.new_run()
    first_owner = first / "source"
    first_values = support.provision(
        first_owner, port=63181 if os.name == "nt" else None, migrate=True
    )
    second = support.new_run()
    second_owner = second / "source"
    third = support.new_run()
    third_owner = third / "source"
    third_values: dict[str, str] | None = None
    try:
        # Missing creation receipt must fail before any source write.
        (first_owner / "creation-receipt.json").unlink()
        missing = support.worker_run(
            first, operation="BACKUP", set_id=str(uuid4()), label="missing-receipt"
        )
        assert missing.returncode == 1
        assert "RECOVERY_CONTRACT_REJECTED" in missing.stdout
        assert not support.login_denied(first_values)

        # Recreate the receipt, then bind a junction to the live first cluster.
        from trading_system.platform.recovery import record_creation_receipt

        record_creation_receipt(first, "source")
        second_owner.mkdir(parents=True)
        shutil.copy2(first_owner / ".test.env", second_owner / ".test.env")
        shutil.copy2(first_owner / ".admin-password", second_owner / ".admin-password")
        (second_owner / "storage").mkdir()
        environment_text = (second_owner / ".test.env").read_text(encoding="utf-8")
        (second_owner / ".test.env").write_text(
            "\n".join(
                f"TS_STORAGE_ROOT={second_owner / 'storage'}"
                if line.startswith("TS_STORAGE_ROOT=")
                else line
                for line in environment_text.splitlines()
            )
            + "\n",
            encoding="utf-8",
        )
        support.make_junction(second_owner / "cluster", first_owner / "cluster")
        linked = support.worker_run(
            second, operation="BACKUP", set_id=str(uuid4()), label="cluster-junction"
        )
        assert linked.returncode == 1
        assert "RECOVERY_PATH_REJECTED" in linked.stdout
        assert not support.login_denied(first_values)
        (second_owner / "cluster").unlink()
        support.stop_cluster(first_owner, first_values)
        first_receipt = load_creation_receipt(first_owner / "creation-receipt.json")
        for intent_file in (first / "control" / "creation-intents").glob("*"):
            intent_file.unlink()
        (first_owner / "creation-receipt.json").unlink()
        with pytest.raises(ContractError):
            record_creation_receipt(first, "source")

        # A receipt for a different new cluster must not authorize this one.
        third_values = support.provision(
            third_owner, port=63181 if os.name == "nt" else None, migrate=True
        )
        receipt = load_creation_receipt(third_owner / "creation-receipt.json")
        wrong = receipt.model_copy(
            update={
                "system_identifier": first_receipt.system_identifier,
                "receipt_sha256": "0" * 64,
            }
        )
        wrong = wrong.model_copy(
            update={"receipt_sha256": document_digest(wrong, exclude="receipt_sha256")}
        )
        (third_owner / "creation-receipt.json").unlink()
        write_json_new(third_owner / "creation-receipt.json", wrong)
        mismatched = support.worker_run(
            third, operation="BACKUP", set_id=str(uuid4()), label="wrong-receipt"
        )
        assert mismatched.returncode == 1
        assert "RECOVERY_INTEGRITY_FAILED" in mismatched.stdout
        assert not support.login_denied(third_values)
    finally:
        link = second_owner / "cluster"
        if link.is_junction() or link.is_symlink():
            link.unlink()
        support.stop_cluster(first_owner, first_values)
        if third_values is not None:
            support.stop_cluster(third_owner, third_values)


def test_restore_pre_gate_refuses_independent_composite_type(
    minimal_set: SetArtifact,
) -> None:
    case_id, owner, values = _target(minimal_set.run)
    try:
        engine = support.admin_engine(values, owner)
        try:
            with engine.begin() as connection:
                connection.execute(text("CREATE TYPE public.t18a_pair AS (x integer)"))
        finally:
            engine.dispose()
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            label="composite-type",
        )
        assert result.returncode == 1
        assert "RECOVERY_CONTRACT_REJECTED" in result.stdout
        assert support.login_denied(values)
        assert not (owner / "restore-receipt.json").exists()
        assert not support.relation_exists(values, owner, "public.alembic_version")
        rejection = support.latest_rejection(minimal_set.run)
        assert rejection is not None
        assert json.loads(rejection.read_text(encoding="utf-8"))["category"] == (
            "RECOVERY_CONTRACT_REJECTED"
        )
    finally:
        support.stop_cluster(owner, values)


def test_restore_pre_gate_refuses_unknown_admin_session(
    minimal_set: SetArtifact,
) -> None:
    case_id, owner, values = _target(minimal_set.run)
    extra = psycopg.connect(
        host=values["TS_DB_HOST"],
        port=int(values["TS_DB_PORT"]),
        user="ts_bootstrap_admin",
        password=support.admin_password(owner),
        dbname="ai_investment_test",
        autocommit=True,
    )
    try:
        result = support.worker_run(
            minimal_set.run,
            operation="RESTORE",
            set_id=minimal_set.set_id,
            case_id=case_id,
            label="unknown-admin-session",
        )
        assert result.returncode == 1
        assert "RECOVERY_UNKNOWN_SESSION" in result.stdout
        assert support.login_denied(values)
        assert not (owner / "restore-receipt.json").exists()
        assert not support.relation_exists(values, owner, "public.alembic_version")
        assert extra.execute("SELECT 1").fetchone() == (1,)
    finally:
        extra.close()
        support.stop_cluster(owner, values)


def test_post_hoc_register_without_provision_result_is_rejected() -> None:
    from trading_system.platform.recovery import (
        record_creation_receipt,
        write_creation_intent,
    )

    run = support.new_run()
    owner = run / "source"
    port = 63181 if os.name == "nt" else 64000
    write_creation_intent(run, "source", None, port)
    owner.mkdir(parents=True)
    (owner / "cluster").mkdir()
    (owner / "cluster" / "PG_VERSION").write_text("18\n", encoding="utf-8")
    (owner / "storage").mkdir()
    (owner / ".admin-password").write_text("dummy", encoding="utf-8")
    (owner / ".test.env").write_text(
        "\n".join(
            [
                "TS_ENVIRONMENT=TEST",
                "TS_DB_HOST=127.0.0.1",
                f"TS_DB_PORT={port}",
                "TS_DB_PASSWORD=dummy",
                f"TS_STORAGE_ROOT={owner / 'storage'}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ContractError):
        record_creation_receipt(run, "source")


def _env_values(owner: Path) -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in (owner / ".test.env").read_text(encoding="utf-8").splitlines()
    )


def test_recovery_provision_cli_creates_bound_chain() -> None:
    run = support.new_run()
    owner = run / "source"
    values: dict[str, str] | None = None
    try:
        result = support.cli_run(
            "recovery-provision",
            "--run-dir",
            str(run),
            "--owner-kind",
            "source",
            "--pg-bin",
            str(support.pg_bin()),
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        value = json.loads(result.stdout.strip().splitlines()[-1])
        assert value["owner_kind"] == "source" and value["migrated"] is True
        if os.name == "nt":
            assert value["port"] == 63181
        intent_path = run / "control" / "creation-intents" / "source-source.json.consumed"
        result_path = run / "control" / "creation-results" / "source-source.json"
        assert intent_path.is_file() and result_path.is_file()
        intent = json.loads(intent_path.read_text(encoding="utf-8"))
        provision_result = json.loads(result_path.read_text(encoding="utf-8"))
        nonce = (owner / "cluster" / ".t18a-provision-nonce").read_text(encoding="utf-8").strip()
        assert nonce == intent["nonce"] == provision_result["nonce"]
        assert provision_result["intent_sha256"] == intent["intent_sha256"]
        receipt = load_creation_receipt(owner / "creation-receipt.json")
        assert receipt.intent_sha256 == intent["intent_sha256"]
        assert (
            receipt.provision_evidence["provision_result_sha256"]
            == provision_result["result_sha256"]
        )
        values = _env_values(owner)
        with psycopg.connect(
            host=values["TS_DB_HOST"],
            port=int(values["TS_DB_PORT"]),
            user=support.ADMIN_ROLE,
            password=support.admin_password(owner),
            dbname=support.EXPECTED_DATABASE,
            autocommit=True,
            connect_timeout=5,
        ) as connection:
            row = connection.execute(
                "SELECT current_setting('data_directory'), current_setting('port'), "
                "(SELECT system_identifier::text FROM pg_control_system())"
            ).fetchone()
        assert row is not None
        assert row[1] == str(value["port"])
        assert Path(row[0]).resolve() == (owner / "cluster").resolve()
        assert row[2] == receipt.system_identifier
    finally:
        if values is None and (owner / ".test.env").is_file():
            values = _env_values(owner)
        if values is not None:
            support.stop_cluster(owner, values)


def test_recovery_provision_cli_rejects_wrong_port_and_outside_root(
    tmp_path: Path,
) -> None:
    run = support.new_run()
    for port in ("70000", "63182" if os.name == "nt" else "0"):
        rejected = support.cli_run(
            "recovery-provision",
            "--run-dir",
            str(run),
            "--owner-kind",
            "source",
            "--pg-bin",
            str(support.pg_bin()),
            "--port",
            port,
        )
        assert rejected.returncode == 1, (port, rejected.stdout)
        assert "RECOVERY_CONTRACT_REJECTED" in rejected.stdout
        assert not (run / "source").exists()
    outside = tmp_path / str(uuid4())
    outside.mkdir()
    rejected = support.cli_run(
        "recovery-provision",
        "--run-dir",
        str(outside),
        "--owner-kind",
        "source",
        "--pg-bin",
        str(support.pg_bin()),
    )
    assert rejected.returncode == 1
    assert "RECOVERY_PATH_REJECTED" in rejected.stdout


def _insert_mutated_snapshot(
    values: dict[str, str],
    table: str,
    mutate: Any,
    encoded: Any,
) -> None:
    """Append a hash-consistent snapshot whose members disagree with Authority."""
    engine = support.engine_for(values)
    try:
        with engine.begin() as connection:
            row = (
                connection.execute(text(f"SELECT * FROM {table} ORDER BY id LIMIT 1"))
                .mappings()
                .one()
            )
            cas = LocalCAS(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects")
            content = json.loads(cas.read(str(row["content_key"])))
            mutate(content)
            new_id = str(uuid4())
            if table == "decision.snapshots":
                decision_id = str(uuid4())
                content["command"]["decision_id"] = decision_id
                raw = encoded(content)
                key = cas.put_bytes(raw)
                connection.execute(
                    text(
                        "INSERT INTO decision.snapshots VALUES "
                        "(:id,:decision,:key,:hash,clock_timestamp())"
                    ),
                    {
                        "id": new_id,
                        "decision": decision_id,
                        "key": key,
                        "hash": hashlib.sha256(raw).hexdigest(),
                    },
                )
            elif table == "pcr.snapshots":
                raw = encoded(content)
                key = cas.put_bytes(raw)
                connection.execute(
                    text(
                        "INSERT INTO pcr.snapshots VALUES (:id,:plan,:key,:hash,clock_timestamp())"
                    ),
                    {
                        "id": new_id,
                        "plan": str(row["plan_id"]),
                        "key": key,
                        "hash": hashlib.sha256(raw).hexdigest(),
                    },
                )
            else:
                raise AssertionError(f"unsupported snapshot table: {table}")
    finally:
        engine.dispose()


def _assert_closure_failure(run: Path) -> None:
    rejection = support.latest_rejection(run)
    assert rejection is not None
    data = json.loads(rejection.read_text(encoding="utf-8"))
    assert data["stage"] == "CLOSURE"
    assert data["log_reference"] == "CLOSURE.log"
    log = run / "evidence" / data["operation_id"] / "CLOSURE.log"
    assert log.is_file()
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["event"] == "START"
    assert lines[-1]["event"] == "END"
    assert lines[-1]["exit_code"] == 1
    assert lines[-1]["error_category"]
    assert hashlib.sha256(log.read_bytes()).hexdigest() == data["stage_evidence_sha256"]


def test_owner_history_rejects_decision_thesis_hypothesis_mismatch() -> None:
    from trading_system.decision.infrastructure import encoded as decision_encoded

    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    try:
        support.generate_source(values, run)

        def mutate(content: dict[str, Any]) -> None:
            content["thesis"]["hypothesis"]["text"] += " tampered"

        _insert_mutated_snapshot(values, "decision.snapshots", mutate, decision_encoded)
        set_id = str(uuid4())
        result = support.worker_run(
            run, operation="BACKUP", set_id=set_id, label="decision-member-mismatch"
        )
        assert result.returncode == 1
        assert "RECOVERY_INTEGRITY_FAILED" in result.stdout
        assert not (run / "sets" / set_id / "completion.json").exists()
        _assert_closure_failure(run)
    finally:
        support.stop_cluster(owner, values)


def test_owner_history_rejects_pcr_market_published_at_mismatch() -> None:
    from trading_system.pcr.infrastructure import encoded as pcr_encoded

    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    try:
        support.generate_source(values, run)

        def mutate(content: dict[str, Any]) -> None:
            content["market"]["published_at"] = "2099-01-01T00:00:00+00:00"

        _insert_mutated_snapshot(values, "pcr.snapshots", mutate, pcr_encoded)
        set_id = str(uuid4())
        result = support.worker_run(
            run, operation="BACKUP", set_id=set_id, label="pcr-market-mismatch"
        )
        assert result.returncode == 1
        assert "RECOVERY_INTEGRITY_FAILED" in result.stdout
        assert not (run / "sets" / set_id / "completion.json").exists()
        _assert_closure_failure(run)
    finally:
        support.stop_cluster(owner, values)


def test_owner_history_accepts_unpublished_pcr_snapshot() -> None:
    from trading_system.platform.cas import LocalCAS as CasStore
    from trading_system.platform.clock import SystemClock
    from trading_system.platform.observability import StructuredLogger
    from trading_system.platform.secrets import SecretRedactor
    from trading_system.thesis_cli import build_plan_store

    run = support.new_run()
    owner = run / "source"
    values = support.provision(owner, port=63181 if os.name == "nt" else None, migrate=True)
    try:
        support.generate_source(values, run)
        engine = support.engine_for(values)
        try:
            cas = CasStore(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects")
            clock = SystemClock()
            redactor = SecretRedactor()
            plans = build_plan_store(
                engine,
                cas,
                clock,
                StructuredLogger(io.StringIO(), clock, redactor),
                redactor,
            )
            with engine.begin() as connection:
                rows = connection.execute(
                    text("SELECT content_key FROM pcr.snapshots ORDER BY frozen_at DESC")
                ).all()
                command = None
                for (content_key,) in rows:
                    candidate = json.loads(cas.read(str(content_key)))["command"]
                    if candidate.get("contract_version") == "pcr.construct@1":
                        command = candidate
                        break
                assert command is not None
                # Reuse a genesis command; replanning has stricter exact
                # policy/planning requirements.  If the fixture advanced,
                # generate a fresh command through the formal Owner.
                command["plan_id"] = str(uuid4())
                policy_reader = cast(Any, plans.policies)
                policy_head = policy_reader._head(  # noqa: SLF001 - active policy
                    connection, read_only=True
                )
                command["policy_snapshot_ref"] = {
                    "object_id": policy_head["snapshot_id"],
                    "version": "1",
                }
                plan_head = plans._head(  # noqa: SLF001 - current plan head
                    connection, command["state_ref"]["object_id"]
                )
                state = plans.states.read(connection, command["state_ref"])
                command["expected_base_version"] = {
                    "portfolio_state_version": state["state_ref"]["version"],
                    "plan_version": plan_head["version"],
                }
                ref = plans.freeze(connection, command)
                snapshot_id = ref["input_snapshot_ref"]["object_id"]
                assert (
                    connection.scalar(
                        text("SELECT count(*) FROM pcr.plans WHERE snapshot_id=:id"),
                        {"id": snapshot_id},
                    )
                    == 0
                )
        finally:
            engine.dispose()
        set_id = str(uuid4())
        result = support.worker_run(run, operation="BACKUP", set_id=set_id, label="unpublished-pcr")
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert (run / "sets" / set_id / "completion.json").is_file()
    finally:
        support.stop_cluster(owner, values)
