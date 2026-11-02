"""T18-A real independent-process hard exits, refusals and retained failures."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from tests import t18a_support as support
from trading_system.platform.cas import LocalCAS
from trading_system.platform.recovery_contracts import (
    CompletionMarker,
    DatabaseArtifact,
    document_digest,
    load_completion,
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
        LocalCAS(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects").put_bytes(
            b"T18-A fault synthetic object"
        )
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
