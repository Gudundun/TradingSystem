"""T18-A real independent-process hard exits, refusals and retained failures."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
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
    with support.external_lock(
        fault_source.source_values,
        fault_source.run / "source",
        ["LOCK TABLE workflow.runs IN ACCESS EXCLUSIVE MODE"],
    ):
        support.release_sync(sync_directory)
        result = support.finish_worker(started, timeout=180)
        assert result.returncode == 17, (result.returncode, result.stdout)
        marker = _boundary(fault_source.run, "DURING_DUMP")
        assert marker is not None
        summary = marker["summary"]
        assert summary["in_progress"] is True
        assert summary["sync_label"] == "lock_wait"
        pid = int(summary["child_pid"])
        try:
            if support.process_name(pid) is not None:
                assert support.terminate_and_wait(pid, "pg_dump")
        finally:
            assert not (fault_source.run / "sets" / set_id / "completion.json").exists()
            assert (fault_source.run / "sets" / set_id / "db.dump.tmp").exists()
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
        with support.external_lock(
            values,
            owner,
            ["LOCK TABLE pg_catalog.pg_namespace, pg_catalog.pg_class IN ACCESS EXCLUSIVE MODE"],
        ):
            support.release_sync(sync_directory)
            result = support.finish_worker(started, timeout=180)
            assert result.returncode == 17, (result.returncode, result.stdout)
            marker = _boundary(minimal_set.run, "DURING_RESTORE_DB")
            assert marker is not None and marker["summary"]["in_progress"] is True
            assert marker["summary"]["sync_label"] == "catalog_lock_wait"
            pid = int(marker["summary"]["child_pid"])
            try:
                if support.process_name(pid) is not None:
                    assert support.terminate_and_wait(pid, "pg_restore")
            finally:
                assert not (owner / "restore-receipt.json").exists()
                assert support.login_denied(values)
                assert not support.relation_exists(values, owner, "public.alembic_version")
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
        first_receipt = load_creation_receipt(first_owner / "creation-receipt.json")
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
