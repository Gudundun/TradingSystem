"""Offline contract tests and local PostgreSQL 18 integration tests for T19."""

from __future__ import annotations

import inspect
import json
import socket
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg import errors as pg_errors
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

import trading_system.t19_shadow.engine as engine_module
from tests.test_t19_shadow_golden_run import (
    _FAKE_PDF_BYTES,
    _SAMPLE_Q3_PAGES,
    _good_llm_payload,
    _StubLLMProvider,
)
from trading_system import cli
from trading_system.de import real_pdf_extraction
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import Settings
from trading_system.platform.database import verify_database_identity
from trading_system.platform.recovery import pg_bin
from trading_system.t19_shadow import pg_store as pg_store_module
from trading_system.t19_shadow.contracts import (
    GateDecisionRecord,
    MarketPriceEvidence,
    T19ShadowRunSnapshot,
)
from trading_system.t19_shadow.engine import T19ShadowEngine
from trading_system.t19_shadow.governance_plan import IPSGovernanceConfig
from trading_system.t19_shadow.pg_store import (
    RESERVED_TEST_PORTS,
    PostgresT19ShadowStore,
    open_pg_store_from_cluster,
    prod_shadow_cluster_status,
    provision_prod_shadow_cluster,
    start_prod_shadow_cluster,
    stop_prod_shadow_cluster,
)
from trading_system.t19_shadow.preflight import T19StoreProtocol
from trading_system.t19_shadow.store import T19ShadowStore, canonical_json, sha256_text

REPO_ROOT = Path(__file__).resolve().parents[1]
_PROTOCOL_METHODS = (
    "create_run_with_gate1",
    "put_gate_artifact",
    "put_decision",
    "put_decision_and_artifact",
    "get_artifact_sha256",
    "get_run",
    "list_runs",
)
_FIXED_CLOCK = datetime(2026, 12, 13, 7, 0, tzinfo=UTC)


def _free_high_port() -> int:
    for _ in range(32):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        if port >= 1024 and port not in RESERVED_TEST_PORTS:
            return port
    raise RuntimeError("Could not allocate a free high port")


def _settings(tmp_path: Path, *, port: int = 63399) -> Settings:
    return Settings(
        environment=DeploymentEnvironment.TEST,
        db_host="127.0.0.1",
        db_port=port,
        storage_root=tmp_path / "storage",
    )


def test_postgres_store_satisfies_protocol() -> None:
    assert issubclass(PostgresT19ShadowStore, T19StoreProtocol)
    for method_name in _PROTOCOL_METHODS:
        assert inspect.signature(getattr(T19StoreProtocol, method_name)) == inspect.signature(
            getattr(PostgresT19ShadowStore, method_name)
        )


def test_postgres_store_rejects_non_loopback_host(tmp_path: Path) -> None:
    settings = Settings.model_construct(
        environment=DeploymentEnvironment.TEST,
        db_host="10.0.0.5",
        db_port=63399,
        storage_root=tmp_path,
    )
    with pytest.raises(ValueError, match="loopback"):
        PostgresT19ShadowStore(settings, password=SecretStr("synthetic-password"))


@pytest.mark.parametrize("port", [63371, 63372])
def test_provision_and_store_reject_reserved_ports(tmp_path: Path, port: int) -> None:
    cluster_root = tmp_path / f"reserved-{port}"
    with pytest.raises(ValueError, match="reserved"):
        provision_prod_shadow_cluster(
            cluster_root,
            port=port,
            confirm_prod_shadow_provision=True,
        )
    assert not cluster_root.exists()

    settings = Settings.model_construct(
        environment=DeploymentEnvironment.TEST,
        db_host="127.0.0.1",
        db_port=port,
        storage_root=tmp_path,
    )
    with pytest.raises(ValueError, match="reserved"):
        PostgresT19ShadowStore(settings, password=SecretStr("synthetic-password"))


@pytest.mark.parametrize("port", [0, 70000, True])
def test_provision_rejects_invalid_ports(tmp_path: Path, port: int) -> None:
    with pytest.raises(ValueError, match="port"):
        provision_prod_shadow_cluster(
            tmp_path / "bad-port",
            port=port,
            confirm_prod_shadow_provision=True,
        )


def test_provision_rejects_relative_and_in_repo_cluster_roots(tmp_path: Path) -> None:
    relative = Path("relative_pg_cluster")
    with pytest.raises(ValueError, match="absolute"):
        provision_prod_shadow_cluster(
            relative,
            port=63399,
            confirm_prod_shadow_provision=True,
        )
    assert not relative.exists()

    in_repo = REPO_ROOT / "tmp_pg_cluster_rejected"
    with pytest.raises(ValueError, match="outside"):
        provision_prod_shadow_cluster(
            in_repo,
            port=63399,
            confirm_prod_shadow_provision=True,
        )
    assert not in_repo.exists()

    with pytest.raises(ValueError, match="outside"):
        provision_prod_shadow_cluster(
            in_repo,
            port=63399,
            repo_root=tmp_path,
            confirm_prod_shadow_provision=True,
        )
    assert not in_repo.exists()


def test_provision_requires_explicit_confirmation(tmp_path: Path) -> None:
    cluster_root = tmp_path / "unconfirmed_cluster"
    with pytest.raises(ValueError, match="confirm"):
        provision_prod_shadow_cluster(cluster_root, port=63399)
    with pytest.raises(ValueError, match="confirm"):
        provision_prod_shadow_cluster(
            cluster_root,
            port=63399,
            confirm_prod_shadow_provision=False,
        )
    assert not cluster_root.exists()


def test_provision_validates_custom_migration_repo(tmp_path: Path) -> None:
    invalid_repo = tmp_path / "invalid_repo"
    invalid_repo.mkdir()
    with pytest.raises(ValueError, match="Alembic repository"):
        provision_prod_shadow_cluster(
            tmp_path / "invalid_repo_cluster",
            port=63399,
            repo_root=invalid_repo,
            confirm_prod_shadow_provision=True,
        )


def test_provision_rejects_linked_and_nonempty_cluster_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "linked_cluster"
    monkeypatch.setattr(Path, "is_junction", lambda self: self == target)
    with pytest.raises(ValueError, match="symlink or junction"):
        provision_prod_shadow_cluster(
            target,
            port=63399,
            confirm_prod_shadow_provision=True,
        )

    occupied = tmp_path / "occupied_cluster"
    occupied.mkdir()
    root_marker = occupied / "keep-root.txt"
    root_marker.write_text("existing-root", encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty"):
        provision_prod_shadow_cluster(
            occupied,
            port=63399,
            confirm_prod_shadow_provision=True,
        )
    assert root_marker.read_text(encoding="utf-8") == "existing-root"

    occupied_data = tmp_path / "occupied_data_cluster"
    data_dir = occupied_data / "data"
    data_dir.mkdir(parents=True)
    marker = data_dir / "keep.txt"
    marker.write_text("existing-data", encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty"):
        provision_prod_shadow_cluster(
            occupied_data,
            port=63399,
            confirm_prod_shadow_provision=True,
        )
    assert marker.read_text(encoding="utf-8") == "existing-data"


def test_write_secret_file_refuses_existing_file(tmp_path: Path) -> None:
    secret_file = tmp_path / ".admin-password"
    secret_file.write_text("keep-existing", encoding="utf-8")
    with pytest.raises(FileExistsError):
        pg_store_module._write_secret_file(secret_file, "replacement")
    assert secret_file.read_text(encoding="utf-8") == "keep-existing"


def test_password_file_size_is_bounded(tmp_path: Path) -> None:
    port = _free_high_port()
    settings = _settings(tmp_path, port=port)
    oversized = tmp_path / "oversized-password"
    oversized.write_bytes(b"x" * 4097)
    with pytest.raises(ValueError, match="too large"):
        PostgresT19ShadowStore(settings, password_file=oversized)


@pytest.mark.parametrize(
    "bad_rule",
    [
        "host all all 127.0.0.1/32 trust",
        "host all all 0.0.0.0/0 scram-sha-256",
        "host all all 10.0.0.5/32 scram-sha-256",
    ],
)
def test_start_rejects_tampered_pg_hba(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_rule: str,
) -> None:
    cluster_root = tmp_path / "cluster"
    data_dir = cluster_root / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "PG_VERSION").write_text("18\n", encoding="utf-8")
    (data_dir / "pg_hba.conf").write_text(
        "host all all 127.0.0.1/32 scram-sha-256\n" + bad_rule + "\n",
        encoding="utf-8",
    )
    meta = {
        "host": "127.0.0.1",
        "port": 63399,
        "database": "ai_investment_test",
        "app_user": "ts_test",
        "environment": "TEST",
        "alembic_head": "0026_scheduler",
        "t19_tables": ["t19_runs", "t19_gate_artifacts", "t19_gate_decisions"],
        "provisioned_at": "2026-12-15T00:00:00+00:00",
    }
    (cluster_root / "cluster-meta.json").write_text(
        json.dumps(meta, ensure_ascii=False),
        encoding="utf-8",
    )
    fake_bin = tmp_path / "pg_bin"
    fake_bin.mkdir()
    executable = ".exe" if sys.platform == "win32" else ""
    for name in ("initdb", "pg_ctl", "psql"):
        (fake_bin / f"{name}{executable}").write_text("", encoding="utf-8")
    monkeypatch.setattr(pg_store_module, "pg_bin", lambda: fake_bin)
    monkeypatch.setattr(pg_store_module, "_pg_ctl_status", lambda *_args: False)
    with pytest.raises(ValueError, match="pg_hba"):
        start_prod_shadow_cluster(cluster_root)


def test_postgres_store_password_guards_and_no_secret_leak(tmp_path: Path) -> None:
    port = _free_high_port()
    settings = _settings(tmp_path, port=port)
    canary = "synthetic-canary-password"
    with pytest.raises(TypeError) as caught:
        PostgresT19ShadowStore(
            settings,
            password=cast(Any, canary),
        )
    assert canary not in str(caught.value)

    password_file = tmp_path / "secret-file"
    password_file.write_text("file-secret-value", encoding="utf-8")
    with pytest.raises(ValueError, match="either"):
        PostgresT19ShadowStore(
            settings,
            password=SecretStr(canary),
            password_file=password_file,
        )
    with pytest.raises(ValueError, match="requires"):
        PostgresT19ShadowStore(settings)
    with pytest.raises(ValueError, match="unavailable"):
        PostgresT19ShadowStore(settings, password_file=tmp_path / "missing-password")

    with pytest.raises(RuntimeError) as failure:
        PostgresT19ShadowStore(
            settings,
            password=SecretStr(canary),
        )
    assert canary not in str(failure.value)
    assert failure.value.__cause__ is None


def test_cluster_metadata_mismatch_does_not_leak_password(tmp_path: Path) -> None:
    cluster_root = tmp_path / "cluster"
    cluster_root.mkdir()
    canary = "synthetic-meta-canary"
    (cluster_root / ".app-password").write_text(canary, encoding="utf-8")
    meta = {
        "host": "127.0.0.1",
        "port": 63399,
        "database": "ai_investment_dev",
        "app_user": "ts_test",
        "environment": "TEST",
        "alembic_head": "0026_scheduler",
        "t19_tables": ["t19_runs", "t19_gate_artifacts", "t19_gate_decisions"],
        "provisioned_at": "2026-12-15T00:00:00+00:00",
    }
    (cluster_root / "cluster-meta.json").write_text(
        json.dumps(meta, ensure_ascii=False),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="identity mismatch") as caught:
        open_pg_store_from_cluster(cluster_root, tmp_path / "storage")
    assert canary not in str(caught.value)


def test_cli_provision_requires_explicit_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cluster_dir = tmp_path / "pg_should_not_exist"
    monkeypatch.delenv("TS_T19_PG_CLUSTER_DIR", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "t19-prod-pg-provision",
            "--pg-cluster-dir",
            str(cluster_dir),
        ],
    )
    assert cli.main() == 1
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is False
    assert output["failure_category"] == "PermissionError"
    assert "--confirm-prod-shadow-provision" in output["message"]
    assert not cluster_dir.exists()


def _fixed_price(_symbol: str) -> MarketPriceEvidence:
    return MarketPriceEvidence(
        symbol="002594.SZ",
        price_cny="98.50",
        price_date="2026-12-13",
        source="stub_quote",
        observed_at=datetime(2026, 12, 13, 6, 30, tzinfo=UTC),
    )


def _make_engine(store: T19StoreProtocol) -> T19ShadowEngine:
    return T19ShadowEngine(
        store,
        environment="TEST",
        price_resolver=_fixed_price,
        history_resolver=lambda _symbol, _as_of: ((), "stub_offline"),
        ips_config=IPSGovernanceConfig(),
        clock=lambda: _FIXED_CLOCK,
    )


def _execute_four_gates(
    engine: T19ShadowEngine,
    pdf_path: Path,
) -> list[T19ShadowRunSnapshot]:
    snapshots: list[T19ShadowRunSnapshot] = []
    run = engine.start_run(pdf_path, symbol="002594.SZ", initial_cash_cny=Decimal("200000.00"))
    snapshots.append(run)
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_1_EVIDENCE",
        verdict="APPROVE",
        reviewer="tanghulu",
        notes="已核对营收与归母净利润原文无误",
        llm_provider=_StubLLMProvider(_good_llm_payload()),
    )
    snapshots.append(run)
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_2_RESEARCH",
        verdict="APPROVE",
        reviewer="tanghulu",
        notes="论点与引用核对一致",
    )
    snapshots.append(run)
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_3_DECISION_PLAN",
        verdict="APPROVE",
        reviewer="tanghulu",
        override_action="BUY",
        override_shares=200,
        notes="人工按成长股估值覆写首仓200股",
    )
    snapshots.append(run)
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_4_ACTION_LEDGER",
        verdict="APPROVE",
        reviewer="tanghulu",
        notes="影子账本资金与持仓核对准确",
    )
    snapshots.append(run)
    return snapshots


def _assert_port_closed(port: int) -> None:
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                time.sleep(0.1)
                continue
        except OSError:
            return
    raise AssertionError("PostgreSQL port remained open after cluster stop")


@pytest.mark.integration
def test_real_pg18_full_four_gate_parity_and_append_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    try:
        pg_bin()
    except Exception:
        pytest.skip("PostgreSQL 18 binaries are unavailable")

    port = _free_high_port()
    cluster_root = tmp_path / "pg_test"
    storage_root = tmp_path / "storage"
    pdf_path = tmp_path / "BYD_2026Q3.pdf"
    pdf_path.write_bytes(_FAKE_PDF_BYTES)
    monkeypatch.setattr(
        real_pdf_extraction, "read_pdf_pages", lambda _bytes: list(_SAMPLE_Q3_PAGES)
    )

    uuid_state = {"next": 0}

    def _deterministic_uuid4() -> UUID:
        uuid_state["next"] += 1
        return UUID(hex=f"{uuid_state['next']:08x}" + "0" * 24)

    monkeypatch.setattr(engine_module, "uuid4", _deterministic_uuid4)

    pg_store: PostgresT19ShadowStore | None = None
    final_summary: dict[str, Any] | None = None
    try:
        summary = provision_prod_shadow_cluster(
            cluster_root,
            port=port,
            environment="TEST",
            confirm_prod_shadow_provision=True,
        )
        admin_password = (cluster_root / ".admin-password").read_text(encoding="utf-8").strip()
        app_password = (cluster_root / ".app-password").read_text(encoding="utf-8").strip()
        assert len(admin_password) == 64
        assert len(app_password) == 64
        assert admin_password != app_password
        assert summary["running"] is True
        assert summary["alembic_head"] == "0026_scheduler"
        assert summary["database"] == "ai_investment_test"
        assert summary["app_user"] == "ts_test"
        assert summary["environment"] == "TEST"
        assert summary["host"] == "127.0.0.1"
        assert summary["port"] == port
        assert set(summary["t19_tables"]) == {
            "t19_runs",
            "t19_gate_artifacts",
            "t19_gate_decisions",
        }

        meta_text = (cluster_root / "cluster-meta.json").read_text(encoding="utf-8")
        meta = json.loads(meta_text)
        assert "password" not in meta_text.lower()
        assert all("password" not in str(key).lower() for key in meta)
        serialized_summary = json.dumps(summary, ensure_ascii=False)
        for secret in (admin_password, app_password):
            assert secret not in serialized_summary
            assert secret not in meta_text
            assert secret not in repr(summary)

        status = prod_shadow_cluster_status(cluster_root)
        assert status["running"] is True
        assert status["database_reachable"] is True
        assert status["current_database"] == "ai_investment_test"
        assert status["current_user"] == "ts_test"
        assert "PostgreSQL 18" in status["server_version"]
        assert status["alembic_version"] == ["0026_scheduler"]
        assert status["t19_runs_count"] == 0
        for secret in (admin_password, app_password):
            assert secret not in json.dumps(status, ensure_ascii=False)

        stopped = stop_prod_shadow_cluster(cluster_root)
        assert stopped["running"] is False
        stopped_status = prod_shadow_cluster_status(cluster_root)
        assert stopped_status["running"] is False
        assert stopped_status["database_reachable"] is False
        _assert_port_closed(port)
        hba_path = cluster_root / "data" / "pg_hba.conf"
        original_hba = hba_path.read_text(encoding="utf-8")
        hba_path.write_text(
            original_hba + "host all all 0.0.0.0/0 trust\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="pg_hba"):
            start_prod_shadow_cluster(cluster_root)
        hba_path.write_text(original_hba, encoding="utf-8")
        restarted = start_prod_shadow_cluster(cluster_root)
        assert restarted["running"] is True
        assert prod_shadow_cluster_status(cluster_root)["database_reachable"] is True

        settings = Settings(
            environment=DeploymentEnvironment.TEST,
            db_host="127.0.0.1",
            db_port=port,
            storage_root=storage_root,
        )
        verify_url = URL.create(
            "postgresql+psycopg",
            username=settings.db_user,
            password=app_password,
            host=settings.db_host,
            port=settings.db_port,
            database=settings.database,
        )
        verify_engine = create_engine(
            verify_url,
            hide_parameters=True,
            connect_args={"connect_timeout": 5, "options": "-c timezone=UTC"},
        )
        try:
            with verify_engine.connect() as sql_connection:
                verify_database_identity(sql_connection, settings)
                role_row = sql_connection.execute(
                    text(
                        "SELECT current_user, rolsuper, rolcreatedb, rolcreaterole, "
                        "rolreplication FROM pg_roles WHERE rolname = current_user"
                    )
                ).one()
                assert role_row[0] == "ts_test"
                assert not any(bool(value) for value in role_row[1:])
                assert (
                    sql_connection.scalar(text("SELECT count(*) FROM public.alembic_version")) == 1
                )
                assert (
                    sql_connection.scalar(text("SELECT version_num FROM public.alembic_version"))
                    == "0026_scheduler"
                )
                owners = {
                    str(row[0]): str(row[1])
                    for row in sql_connection.execute(
                        text(
                            "SELECT c.relname, pg_get_userbyid(c.relowner) "
                            "FROM pg_class c "
                            "JOIN pg_namespace n ON n.oid = c.relnamespace "
                            "WHERE n.nspname = 'public' AND c.relname = ANY(:tables)"
                        ),
                        {"tables": list(pg_store_module.T19_TABLES)},
                    ).all()
                }
                assert owners == {
                    "t19_runs": "postgres",
                    "t19_gate_artifacts": "postgres",
                    "t19_gate_decisions": "postgres",
                }
        finally:
            verify_engine.dispose()

        pg_store = open_pg_store_from_cluster(cluster_root, storage_root)
        assert pg_store.settings.environment == DeploymentEnvironment.TEST
        assert pg_store.cas.root == (storage_root / "test" / "objects").resolve()
        for secret in (admin_password, app_password):
            assert secret not in repr(pg_store)

        uuid_state["next"] = 0
        pg_engine = _make_engine(pg_store)
        pg_snapshots = _execute_four_gates(pg_engine, pdf_path)

        sqlite_store = T19ShadowStore(
            tmp_path / "sqlite" / "t19_shadow.sqlite",
            LocalCAS(tmp_path / "sqlite_cas" / "test" / "objects"),
        )
        uuid_state["next"] = 0
        sqlite_engine = _make_engine(sqlite_store)
        sqlite_snapshots = _execute_four_gates(sqlite_engine, pdf_path)

        expected_statuses = [
            "AWAITING_GATE_1",
            "AWAITING_GATE_2",
            "AWAITING_GATE_3",
            "AWAITING_GATE_4",
            "PROD_SHADOW_MANUAL_PASSED",
        ]
        assert [snapshot.status for snapshot in pg_snapshots] == expected_statuses
        assert [snapshot.status for snapshot in sqlite_snapshots] == expected_statuses

        gate2_run = pg_snapshots[1]
        assert gate2_run.gate2 is not None
        assert gate2_run.gate2.valuation is not None
        assert gate2_run.gate2.valuation["valuation_zone"] == "EXPENSIVE"
        assert len(gate2_run.gate2.valuation["scenarios"]) == 3
        gate3_run = pg_snapshots[2]
        assert gate3_run.gate3 is not None
        assert gate3_run.gate3.governance_bundle is not None
        assert len(gate3_run.gate3.governance_bundle["family_checks"]) >= 8
        assert gate3_run.gate3.action == "WATCH"
        gate4_run = pg_snapshots[3]
        assert gate4_run.gate4 is not None
        assert gate4_run.gate4.schema_version == "t19.gate4-action-ledger@2"
        assert gate4_run.gate4.side == "BUY"
        assert gate4_run.gate4.filled_shares == 200
        assert gate4_run.gate4.human_override is not None
        assert gate4_run.gate4.human_override["effective_plan_sha256"]

        for pg_snapshot, sqlite_snapshot in zip(pg_snapshots, sqlite_snapshots, strict=True):
            assert pg_snapshot.model_dump(mode="json") == sqlite_snapshot.model_dump(mode="json")

        final_snapshot = pg_snapshots[-1]
        assert final_snapshot.status == "PROD_SHADOW_MANUAL_PASSED"
        assert final_snapshot.final_receipt_sha256 is not None
        assert final_snapshot.final_receipt_sha256 == sqlite_snapshots[-1].final_receipt_sha256
        run_id = final_snapshot.run_id

        with open_pg_store_from_cluster(cluster_root, storage_root) as reopened:
            readback = reopened.get_run(run_id)
            assert readback.model_dump(mode="json") == final_snapshot.model_dump(mode="json")
            listed = reopened.list_runs(limit=10)
            assert [item.run_id for item in listed] == [run_id]

        pg_store.close()
        pg_store = None

        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            user="ts_test",
            password=app_password,
            dbname="ai_investment_test",
            autocommit=True,
            connect_timeout=10,
            options="-c timezone=UTC",
        ) as connection:
            mutations = (
                ("UPDATE t19_runs SET symbol = '000001.SZ' WHERE run_id = %s", (run_id,)),
                (
                    "DELETE FROM t19_gate_artifacts WHERE run_id = %s",
                    (run_id,),
                ),
                ("TRUNCATE t19_runs", ()),
                (
                    "DROP TRIGGER trg_t19_runs_no_mutation ON t19_runs",
                    (),
                ),
            )
            for statement, params in mutations:
                with pytest.raises(pg_errors.InsufficientPrivilege) as caught:
                    connection.execute(statement, params)
                assert caught.value.sqlstate == "42501"
            assert connection.execute(
                "SELECT count(*) FROM t19_runs WHERE run_id = %s", (run_id,)
            ).fetchone() == (1,)
            assert connection.execute(
                "SELECT count(*) FROM t19_gate_artifacts WHERE run_id = %s", (run_id,)
            ).fetchone() == (4,)
            assert connection.execute(
                "SELECT count(*) FROM t19_gate_decisions WHERE run_id = %s", (run_id,)
            ).fetchone() == (4,)
            assert connection.execute(
                "SELECT symbol FROM t19_runs WHERE run_id = %s", (run_id,)
            ).fetchone() == ("002594.SZ",)

        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            user="postgres",
            password=admin_password,
            dbname="ai_investment_test",
            autocommit=True,
            connect_timeout=10,
            options="-c timezone=UTC",
        ) as admin_connection:
            owner_mutations = (
                ("UPDATE t19_runs SET symbol = '000001.SZ' WHERE run_id = %s", run_id, "t19_runs"),
                (
                    "DELETE FROM t19_gate_artifacts WHERE run_id = %s",
                    run_id,
                    "t19_gate_artifacts",
                ),
                (
                    "UPDATE t19_gate_decisions SET notes = 'tampered' WHERE run_id = %s",
                    run_id,
                    "t19_gate_decisions",
                ),
                ("TRUNCATE t19_gate_artifacts", None, "t19_gate_artifacts"),
            )
            for statement, parameter, table in owner_mutations:
                with pytest.raises(pg_errors.CheckViolation) as owner_caught:
                    if parameter is None:
                        admin_connection.execute(statement)
                    else:
                        admin_connection.execute(statement, (parameter,))
                assert owner_caught.value.sqlstate == "23514"
                assert f"{table} is append-only" in str(owner_caught.value)

        final_status = prod_shadow_cluster_status(cluster_root)
        assert final_status["database_reachable"] is True
        assert final_status["t19_runs_count"] == 1

        with open_pg_store_from_cluster(cluster_root, storage_root) as probe_store:
            probe_run_id = "t19-probe-run"
            gate1_digest = sha256_text(canonical_json({"probe": "g1"}))
            gate1_key, stored_gate1_digest = probe_store.create_run_with_gate1(
                run_id=probe_run_id,
                created_at=_FIXED_CLOCK,
                mode=final_snapshot.mode,
                symbol="002594.SZ",
                initial_cash_cny="1.00",
                report_period="2026Q3",
                announcement_no="2026-045",
                pdf_filename="probe.pdf",
                pdf_sha256="a" * 64,
                pdf_cas_key="sha256/aa/" + "a" * 64,
                artifact_id="art-probe-g1",
                gate1_payload={"probe": "g1"},
            )
            assert stored_gate1_digest == gate1_digest
            assert gate1_key == probe_store.cas.put_bytes(
                canonical_json({"probe": "g1"}).encode("utf-8")
            )

            gate2_key, gate2_digest = probe_store.put_gate_artifact(
                artifact_id="art-probe-g2",
                run_id=probe_run_id,
                gate="GATE_2_RESEARCH",
                created_at=_FIXED_CLOCK,
                payload={"probe": "g2"},
            )
            assert probe_store.get_artifact_sha256(probe_run_id, "GATE_2_RESEARCH") == gate2_digest
            assert gate2_key == probe_store.cas.put_bytes(
                canonical_json({"probe": "g2"}).encode("utf-8")
            )
            probe_store.put_decision(
                GateDecisionRecord(
                    event_id="dec-probe-1",
                    run_id=probe_run_id,
                    gate="GATE_1_EVIDENCE",
                    verdict="REJECT",
                    reviewer="probe",
                    notes="probe",
                    decided_at=_FIXED_CLOCK,
                    artifact_sha256=gate1_digest,
                )
            )
            with pytest.raises(IntegrityError):
                probe_store.create_run_with_gate1(
                    run_id="t19-rollback-run",
                    created_at=_FIXED_CLOCK,
                    mode=final_snapshot.mode,
                    symbol="002594.SZ",
                    initial_cash_cny="1.00",
                    report_period="2026Q3",
                    announcement_no="2026-045",
                    pdf_filename="probe.pdf",
                    pdf_sha256="a" * 64,
                    pdf_cas_key="sha256/aa/" + "a" * 64,
                    artifact_id="art-probe-g1",
                    gate1_payload={"probe": "rollback"},
                )
            with pytest.raises(IntegrityError):
                probe_store.put_decision_and_artifact(
                    GateDecisionRecord(
                        event_id="dec-probe-rollback",
                        run_id=probe_run_id,
                        gate="GATE_2_RESEARCH",
                        verdict="APPROVE",
                        reviewer="probe",
                        notes="probe",
                        decided_at=_FIXED_CLOCK,
                        artifact_sha256=gate2_digest,
                    ),
                    artifact_id="art-probe-g3",
                    next_gate="GATE_2_RESEARCH",
                    created_at=_FIXED_CLOCK,
                    payload={"probe": "rollback"},
                )
            probe_store.put_decision_and_artifact(
                GateDecisionRecord(
                    event_id="dec-probe-ok",
                    run_id=probe_run_id,
                    gate="GATE_2_RESEARCH",
                    verdict="APPROVE",
                    reviewer="probe",
                    notes="probe",
                    decided_at=_FIXED_CLOCK,
                    artifact_sha256=gate2_digest,
                ),
                artifact_id="art-probe-g3",
                next_gate="GATE_3_DECISION_PLAN",
                created_at=_FIXED_CLOCK,
                payload={"probe": "g3"},
            )

        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            user="ts_test",
            password=app_password,
            dbname="ai_investment_test",
            connect_timeout=10,
            options="-c timezone=UTC",
        ) as probe_connection:
            assert probe_connection.execute(
                "SELECT count(*) FROM t19_runs WHERE run_id = 't19-rollback-run'"
            ).fetchone() == (0,)
            assert probe_connection.execute(
                "SELECT count(*) FROM t19_gate_decisions WHERE event_id = 'dec-probe-rollback'"
            ).fetchone() == (0,)
            assert probe_connection.execute(
                "SELECT count(*) FROM t19_gate_decisions WHERE event_id = 'dec-probe-1'"
            ).fetchone() == (1,)
            assert probe_connection.execute(
                "SELECT count(*) FROM t19_gate_decisions WHERE event_id = 'dec-probe-ok'"
            ).fetchone() == (1,)
            assert probe_connection.execute(
                "SELECT count(*) FROM t19_gate_artifacts WHERE run_id = %s",
                (probe_run_id,),
            ).fetchone() == (3,)
    finally:
        if pg_store is not None:
            pg_store.close()
        if (cluster_root / "cluster-meta.json").is_file():
            final_summary = stop_prod_shadow_cluster(cluster_root)
    assert final_summary is not None
    assert final_summary["running"] is False
    assert not (cluster_root / "data" / "postmaster.pid").exists()
    status_after_stop = prod_shadow_cluster_status(cluster_root)
    assert status_after_stop["running"] is False
    _assert_port_closed(port)
