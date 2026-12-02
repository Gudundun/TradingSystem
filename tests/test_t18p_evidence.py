"""Guarded T03 entry checks without a dedicated PostgreSQL source."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from tests.test_evidence import files
from tests.test_t18p_contracts import HASH, NONCE, root
from tests.test_t18p_manifest import contents, refresh_synthetic_evidence
from trading_system import cli, maintenance_evidence
from trading_system.de.contracts import DEFINITION, OPERATION
from trading_system.de.infrastructure import EvidenceCapability
from trading_system.platform import database, health
from trading_system.platform.config import Settings
from trading_system.platform.maintenance_io import FileIdentity
from trading_system.platform.maintenance_lifecycle import ActiveSession
from trading_system.platform.maintenance_physical import verify_maintenance_cluster
from trading_system.platform.release_manifest import ReleaseContents, seal_release
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow import infrastructure


def test_physical_cluster_asserts_live_server_directory(tmp_path: Path) -> None:
    settings = Settings(environment="TEST", storage_root=tmp_path)
    expected = admitted_profile(settings).resource.cluster
    expected_path = Path(expected.data_directory)
    expected_path.mkdir()
    connection = Mock()
    connection.execute.return_value.one.return_value = (
        expected.system_identifier,
        str(expected_path),
    )
    verify_maintenance_cluster(connection, expected)
    connection.execute.return_value.one.return_value = (
        expected.system_identifier,
        str(tmp_path / "different"),
    )
    with pytest.raises(ValueError, match="physical identity"):
        verify_maintenance_cluster(connection, expected)


def admitted_profile(settings: Settings) -> maintenance_evidence.EvidenceMaintenanceProfile:
    data: dict[str, Any] = contents().model_dump()
    target = data["config_profile"]["resource"]
    target["database"]["name"] = settings.database
    target["cluster"]["host"] = settings.db_host
    target["cluster"]["port"] = settings.db_port
    target["cluster"]["data_directory"] = str(settings.storage_root / "cluster")
    target["cas"]["root"] = str(settings.storage_path / "objects")
    data["workflows"] = (
        {
            "definition": DEFINITION,
            "operation": OPERATION,
            "input_contract": "synthetic",
            "handler_identity": "synthetic",
            "definition_hash": HASH,
        },
    )
    refresh_synthetic_evidence(data)
    return maintenance_evidence.EvidenceMaintenanceProfile(
        release=seal_release(ReleaseContents.model_validate(data)),
        control_root=str(settings.storage_root / "maintenance-control"),
        control_identity=FileIdentity(device=1, node=1, incarnation=NONCE),
        control_digest=HASH,
        verification_hash=HASH,
    )


def test_profile_binds_actual_test_config_and_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(environment="TEST", storage_root=tmp_path)
    profile = admitted_profile(settings)
    monkeypatch.setattr(
        maintenance_evidence,
        "_checkout_identity",
        lambda: (profile.release.code_commit, profile.release.code_tree),
    )
    maintenance_evidence.verify_evidence_profile(profile, settings)
    with pytest.raises(ValueError, match="admitted TEST resource"):
        maintenance_evidence.verify_evidence_profile(
            profile, settings.model_copy(update={"db_port": 1})
        )
    monkeypatch.setattr(
        maintenance_evidence, "_checkout_identity", lambda: ("e" * 40, profile.release.code_tree)
    )
    with pytest.raises(ValueError, match="admitted code"):
        maintenance_evidence.verify_evidence_profile(profile, settings)


def test_owner_receives_permit_connection_only_at_admitted_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = admitted_profile(Settings(environment="TEST", storage_root=tmp_path))
    session = ActiveSession(profile.resource, root(), NONCE, 5, profile.release.manifest_hash, HASH)
    connection = Mock()
    connection.scalars.return_value.all.return_value = [profile.release.target_revision]
    engine = Mock()
    engine.begin.side_effect = lambda: nullcontext(connection)
    permit = Mock(connection=connection)
    acquire = Mock(return_value=permit)
    monkeypatch.setattr(maintenance_evidence, "acquire_maintenance_permit", acquire)
    with maintenance_evidence.evidence_write_permit(engine, profile, session) as admitted:
        assert admitted.connection is connection
    assert acquire.call_args.kwargs["nonce"] == NONCE
    connection.scalars.return_value.all.return_value = ["wrong"]
    with (
        pytest.raises(ValueError, match="schema revision"),
        maintenance_evidence.evidence_write_permit(engine, profile, session),
    ):
        pytest.fail("Unexpected write without the admitted schema")


def test_managed_health_does_not_create_a_storage_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(environment="TEST", storage_root=tmp_path)
    connection = Mock()
    connection.scalar.return_value = True
    engine = Mock()
    engine.connect.return_value = nullcontext(connection)
    monkeypatch.setattr(health, "open_engine", lambda *_: engine)
    monkeypatch.setattr(database, "verify_database_identity", lambda *_: None)
    report = health.check_health(settings, EnvironmentSecrets())
    assert not report["ok"]
    assert report["checks"]["identity"]["reason"] == "MAINTENANCE_ADMISSION_REQUIRED"
    assert not settings.storage_path.exists()


@pytest.mark.parametrize("mode", ["complete", "closed", "blocked", "running"])
def test_evidence_submit_uses_the_observed_session_for_staging_and_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    settings = Settings(environment="TEST", storage_root=tmp_path / "storage")
    profile = admitted_profile(settings)
    path = tmp_path / "profile.json"
    path.write_text(profile.model_dump_json(), encoding="utf-8")
    pdf, manifest, usage = files(tmp_path)
    command = [
        "system",
        "evidence-submit",
        "--maintenance-profile",
        str(path),
        "--pdf",
        str(pdf),
        "--manifest",
        str(manifest),
        "--usage-basis",
        str(usage),
        "--key",
        "test",
        "--limit",
        "1",
        "--max-attempts",
        "3",
        "--elapsed-seconds",
        "120",
        "--lease-seconds",
        "30",
        "--backoff-seconds",
        "1",
    ]
    monkeypatch.setattr(sys, "argv", command)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    connection = Mock()
    connection.scalar.return_value = "true"
    engine = Mock()
    engine.connect.return_value = nullcontext(connection)
    monkeypatch.setattr(database, "open_engine", lambda *_: engine)
    monkeypatch.setattr(database, "verify_database_identity", lambda *_: None)
    session = ActiveSession(profile.resource, root(), NONCE, 5, profile.release.manifest_hash, HASH)
    cas = Mock()
    trace: list[str] = []
    control = Mock()

    def run_session(_engine: Any, _settings: Any, _secrets: Any, _profile: Any, run: Any) -> Any:
        trace.append("session")
        if mode == "closed":
            raise ValueError("Maintenance resource is CLOSED")
        return run(session, control)

    @contextmanager
    def permit_for(_engine: Any, _profile: Any, observed: Any) -> Iterator[Mock]:
        assert observed is session
        trace.append("permit")
        yield Mock(connection=connection)

    def make_store(*_: Any, write_transaction: Any, **__: Any) -> Mock:
        def write() -> str:
            with write_transaction() as owner_connection:
                assert owner_connection is connection
                trace.append("owner")
                return "run"

        store = Mock()
        store.admit_operation.side_effect = lambda *_: write()
        store.claim.return_value = None
        store.recover.return_value = ["run"] if mode == "blocked" else []
        store.status.return_value = {
            "definition": DEFINITION,
            "state": "RUNNING" if mode == "running" else "SUCCEEDED",
            "blocked_reason": None,
            "requests": [{"state": "RUNNING" if mode == "running" else "SUCCEEDED"}],
        }
        return store

    monkeypatch.setattr(maintenance_evidence, "run_managed_evidence", run_session)
    monkeypatch.setattr(maintenance_evidence, "evidence_write_permit", permit_for)
    monkeypatch.setattr(infrastructure, "PostgresRuntime", make_store)
    monkeypatch.setattr(EvidenceCapability, "inspect", lambda *_: {})
    monkeypatch.setattr("trading_system.platform.maintenance_cas.MaintenanceCAS", lambda *_: cas)
    if mode == "complete":
        assert cli.main() == 0
        assert trace == ["session", "permit", "permit", "owner", "permit"]
        assert cas.put_bytes.call_count == 2
    elif mode == "closed":
        assert cli.main() == 1
        assert trace == ["session"]
        cas.put_bytes.assert_not_called()
    else:
        assert cli.main() == 1
        assert trace == ["session", "permit", "permit", "owner", "permit"]
