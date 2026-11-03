"""T18-A real TEST backup -> fresh-cluster restore -> read-only verification."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from tests import t18a_support as support
from trading_system.platform.recovery import ConnectionSpec, owner_rebuild
from trading_system.platform.recovery_contracts import (
    EXPECTED_DATABASE,
    VERIFY_ROLE,
    load_completion,
    load_manifest,
    load_restore_receipt,
    load_verify_receipt,
)

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class Happy:
    run: Path
    set_id: str
    case_id: str
    source_values: dict[str, str]
    target_values: dict[str, str]
    summary: dict[str, Any]


@pytest.fixture(scope="module")
def happy() -> Iterator[Happy]:
    run = support.new_run()
    source_owner = run / "source"
    target_owner: Path | None = None
    source_values: dict[str, str] | None = None
    target_values: dict[str, str] | None = None
    try:
        source_values = support.provision(
            source_owner, port=63181 if os.name == "nt" else None, migrate=True
        )
        summary = support.generate_source(source_values, run)
        set_id = str(uuid4())
        backup = support.worker_run(run, operation="BACKUP", set_id=set_id, label="happy-backup")
        assert backup.returncode == 0, (backup.stdout, backup.stderr)
        case_id = str(uuid4())
        target_owner = run / "targets" / case_id
        target_values = support.provision(
            target_owner, port=63182 if os.name == "nt" else None, migrate=False
        )
        restore = support.worker_run(
            run,
            operation="RESTORE",
            set_id=set_id,
            case_id=case_id,
            label="happy-restore",
        )
        assert restore.returncode == 0, (restore.stdout, restore.stderr)
        yield Happy(run, set_id, case_id, source_values, target_values, summary)
    finally:
        if target_owner is not None and target_values is not None:
            support.stop_cluster(target_owner, target_values)
        if source_values is not None:
            support.stop_cluster(source_owner, source_values)


def _postgres(target_values: dict[str, str], owner: Path) -> Any:
    return psycopg.connect(
        host=target_values["TS_DB_HOST"],
        port=int(target_values["TS_DB_PORT"]),
        user="ts_bootstrap_admin",
        password=support.admin_password(owner),
        dbname=EXPECTED_DATABASE,
        connect_timeout=5,
        autocommit=True,
    )


def test_manifest_completion_and_receipt_are_complete(happy: Happy) -> None:
    set_path = happy.run / "sets" / happy.set_id
    manifest = load_manifest(set_path / "manifest.json")
    completion = load_completion(set_path / "completion.json", manifest)
    receipt = load_restore_receipt(
        happy.run / "targets" / happy.case_id / "restore-receipt.json",
        manifest,
        happy.case_id,
    )
    assert manifest.recovery_set_version == "t18a.recovery-set@1"
    assert manifest.run_id == happy.run.name and manifest.set_id == happy.set_id
    assert (
        manifest.code_sha
        == subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=support.SOURCE_ROOT, text=True, capture_output=True
        ).stdout.strip()
    )
    assert manifest.source.environment == "TEST"
    assert manifest.source.database == EXPECTED_DATABASE
    assert manifest.source.revision == "0023_fill_delivery"
    assert manifest.database.sha256 and manifest.database.size > 0
    assert manifest.cas.object_count > 0 and manifest.cas.total_bytes > 0
    assert set(manifest.artifacts) == {
        "schema.json",
        "content.json",
        "sequences.json",
        "permissions.json",
        "closure.json",
        "owner-rebuild.json",
    }
    assert [stage.name for stage in manifest.stages] == [
        "IDENTITY",
        "STOP_WRITE",
        "CAS_ISOLATION",
        "DB_DUMP",
        "CAS_COPY",
        "CLOSURE",
        "STABILITY",
    ]
    assert completion.manifest_sha256 == manifest.manifest_sha256
    assert completion.publish_stage.name == "PUBLISH"
    assert completion.publish_stage.exit_code == 0
    assert receipt.manifest_sha256 == manifest.manifest_sha256
    assert receipt.operation_id
    assert [stage.name for stage in receipt.stages] == [
        "SET_VALIDATION",
        "TARGET_VALIDATION",
        "DB_RESTORE",
        "CAS_RESTORE",
        "ROLE_LOCK",
        "VERIFY_SCHEMA",
        "VERIFY_CONTENT",
        "VERIFY_SEQUENCES",
        "VERIFY_PERMISSIONS",
        "VERIFY_CAS_CLOSURE",
        "OWNER_REBUILD",
        "PUBLISH",
    ]
    assert receipt.target.system_identifier != manifest.source.system_identifier
    assert receipt.target.data_directory != manifest.source.data_directory
    assert receipt.target.port != manifest.source.port


def test_pre_and_post_fingerprints_are_equal(happy: Happy) -> None:
    set_path = happy.run / "sets" / happy.set_id
    load_manifest(set_path / "manifest.json")
    source_content = json.loads((set_path / "content.json").read_text(encoding="utf-8"))
    target_owner = happy.run / "targets" / happy.case_id
    with _postgres(happy.target_values, target_owner) as connection:
        for table, summary in source_content.items():
            schema, relation = table.split(".", 1)
            count = connection.execute(f'SELECT count(*) FROM "{schema}"."{relation}"').fetchone()
            assert count is not None and int(count[0]) == int(summary["count"]), table
        counts = {
            "waiting": connection.execute(
                "SELECT count(*) FROM approval.wait_requests w WHERE NOT EXISTS "
                "(SELECT 1 FROM approval.wait_closures c WHERE c.wait_id=w.id)"
            ).fetchone()[0],
            "running_attempts": connection.execute(
                "SELECT count(*) FROM workflow.attempts WHERE state='RUNNING'"
            ).fetchone()[0],
            "fills": connection.execute("SELECT count(*) FROM execution.fills").fetchone()[0],
            "deliveries": connection.execute(
                "SELECT count(*) FROM platform.fill_deliveries"
            ).fetchone()[0],
            "acks": connection.execute(
                "SELECT count(*) FROM platform.fill_delivery_acks"
            ).fetchone()[0],
            "accounting_states": connection.execute(
                "SELECT count(*) FROM portfolio.accounting_states"
            ).fetchone()[0],
        }
        assert counts == {
            "waiting": happy.summary["waiting"],
            "running_attempts": happy.summary["running_attempts"],
            "fills": 2,
            "deliveries": 2,
            "acks": 1,
            "accounting_states": happy.summary["accounting_states"],
        }
        login = connection.execute(
            "SELECT rolcanlogin FROM pg_roles WHERE rolname='ts_test'"
        ).fetchone()
        assert login == (False,)
    credentials = support.verify_credentials(target_owner)
    with psycopg.connect(
        host=str(credentials["host"]),
        port=int(credentials["port"]),
        user=VERIFY_ROLE,
        password=str(credentials["password"]),
        dbname=str(credentials["database"]),
        connect_timeout=5,
        autocommit=True,
    ) as verifier:
        verifier.execute("SET default_transaction_read_only=off")
        assert verifier.execute("SHOW transaction_read_only").fetchone() == ("off",)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            verifier.execute(
                "INSERT INTO de.sources(id,role) VALUES ('SZSE','PRIMARY') ON CONFLICT DO NOTHING"
            )
    rebuild = owner_rebuild(
        ConnectionSpec(
            host=str(credentials["host"]),
            port=int(credentials["port"]),
            user=str(credentials["role"]),
            password=str(credentials["password"]),
            database=str(credentials["database"]),
        )
    )
    assert len(rebuild) == happy.summary["accounting_states"]
    assert (
        rebuild
        == json.loads((set_path / "owner-rebuild.json").read_text(encoding="utf-8"))["states"]
    )


def test_verify_and_status_cli(happy: Happy) -> None:
    run_dir = str(happy.run)
    verify = support.cli_run(
        "recovery-verify",
        "--run-dir",
        run_dir,
        "--set-id",
        happy.set_id,
        "--case-id",
        happy.case_id,
    )
    assert verify.returncode == 0, (verify.stdout, verify.stderr)
    value = json.loads(verify.stdout)
    assert value["ok"] and value["operation"] == "VERIFY"
    assert value["operation_id"] and value["verify_receipt"]
    verify_receipt = load_verify_receipt(Path(value["verify_receipt"]))
    assert verify_receipt.status == "PASSED"
    assert [stage.name for stage in verify_receipt.stages] == [
        "SET_VALIDATION",
        "TARGET_VALIDATION",
        "VERIFY_STATE",
        "OWNER_REBUILD",
    ]
    assert all(Path(path).is_file() for path in verify_receipt.logs.values())
    status = support.cli_run(
        "recovery-status",
        "--run-dir",
        run_dir,
        "--set-id",
        happy.set_id,
        "--case-id",
        happy.case_id,
    )
    assert status.returncode == 0, status.stdout
    assert json.loads(status.stdout)["receipt"] is True


def test_no_secret_enters_set_or_evidence(happy: Happy) -> None:
    secrets = support.secrets_for_run(happy.run)
    assert secrets
    hits: list[str] = []
    for base in (happy.run / "sets" / happy.set_id, happy.run / "evidence"):
        for path in base.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for secret in secrets:
                    if secret and secret.encode("utf-8") in data:
                        hits.append(str(path))
                        break
    assert hits == []


def test_source_nologin_backup_role_and_isolation_evidence(happy: Happy) -> None:
    source_owner = happy.run / "source"
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(
            host=happy.source_values["TS_DB_HOST"],
            port=int(happy.source_values["TS_DB_PORT"]),
            user="ts_test",
            password=happy.source_values["TS_DB_PASSWORD"],
            dbname=EXPECTED_DATABASE,
            connect_timeout=5,
        )
    controls = sorted((happy.run / "control").glob("backup-role-*.json"))
    assert controls
    backup = json.loads(controls[-1].read_text(encoding="utf-8"))
    with psycopg.connect(
        host=str(backup["host"]),
        port=int(backup["port"]),
        user=str(backup["role"]),
        password=str(backup["password"]),
        dbname=str(backup["database"]),
        connect_timeout=5,
        autocommit=True,
    ) as reader:
        assert reader.execute("SELECT count(*) FROM de.raw_artifacts").fetchone() is not None
        reader.execute("SET default_transaction_read_only=off")
        assert reader.execute("SHOW transaction_read_only").fetchone() == ("off",)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute(
                "INSERT INTO de.sources(id,role) VALUES ('SZSE','PRIMARY') ON CONFLICT DO NOTHING"
            )
    manifest = load_manifest(happy.run / "sets" / happy.set_id / "manifest.json")
    isolation = next(stage for stage in manifest.stages if stage.name == "CAS_ISOLATION")
    probe = isolation.summary["probe"]
    assert probe == {"append_denied": True, "create_denied": True, "read_allowed": True}
    del source_owner


@pytest.mark.parametrize(
    "mutation",
    ["dump", "cas", "closure", "completion"],
)
def test_corrupt_or_incomplete_set_is_rejected(happy: Happy, mutation: str) -> None:
    new_set = str(uuid4())
    copied = support.clone_set(happy.run, happy.set_id, new_set)
    if mutation == "dump":
        (copied / "db.dump").write_bytes(b"corrupted")
    elif mutation == "cas":
        first = next(path for path in (copied / "cas").rglob("*") if path.is_file())
        first.chmod(0o600)
        first.write_bytes(b"corrupted")
    elif mutation == "closure":
        document = json.loads((copied / "closure.json").read_text(encoding="utf-8"))
        document["references"] = []
        (copied / "closure.json").write_text(json.dumps(document), encoding="utf-8")
    else:
        (copied / "completion.json").unlink()
    result = support.worker_run(
        happy.run,
        operation="RESTORE",
        set_id=new_set,
        case_id=str(uuid4()),
        label=f"corrupt-{mutation}",
    )
    assert result.returncode == 1, (mutation, result.stdout)
    assert '"ok": true' not in result.stdout


def test_target_corruption_is_detected_by_read_only_verify(happy: Happy) -> None:
    """Last test: stop the positive target, restore a clean copy, then corrupt it."""
    target_owner = happy.run / "targets" / happy.case_id
    support.stop_cluster(target_owner, happy.target_values)
    case_id = str(uuid4())
    fresh_owner = happy.run / "targets" / case_id
    fresh_values = support.provision(
        fresh_owner, port=63182 if os.name == "nt" else None, migrate=False
    )
    try:
        restore = support.worker_run(
            happy.run,
            operation="RESTORE",
            set_id=happy.set_id,
            case_id=case_id,
            label="negative-restore",
        )
        assert restore.returncode == 0, (restore.stdout, restore.stderr)
        with _postgres(fresh_values, fresh_owner) as connection:
            connection.execute(
                "INSERT INTO public.alembic_version(version_num) VALUES ('tampered')"
            )
        verify = support.cli_run(
            "recovery-verify",
            "--run-dir",
            str(happy.run),
            "--set-id",
            happy.set_id,
            "--case-id",
            case_id,
        )
        assert verify.returncode == 1, verify.stdout
        assert json.loads(verify.stdout)["failure_category"] == "RECOVERY_VERIFICATION_FAILED"
        failed_receipt = support.latest_verify_receipt(happy.run)
        assert failed_receipt is not None
        failed = load_verify_receipt(failed_receipt)
        assert failed.status == "FAILED"
        assert any(
            stage.name == "VERIFY_STATE" and stage.error_category
            for stage in failed.stages
        )
        assert Path(failed.logs["VERIFY_STATE"]).is_file()
    finally:
        support.stop_cluster(fresh_owner, fresh_values)
