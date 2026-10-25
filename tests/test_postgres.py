import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from tests.private_process import require_private_result
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.config import Settings, load_settings
from trading_system.platform.database import BOOTSTRAP_REVISION, SCHEMAS, open_engine
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    settings = load_settings()
    if settings.environment != DeploymentEnvironment.TEST or not os.environ.get("TS_DB_PASSWORD"):
        pytest.fail("Integration requires explicit TEST environment and its secret; no fallback")
    return settings


def test_migration_from_empty_and_reentrant(settings: Settings) -> None:
    # Provisioner creates an empty TEST DB. No drop/create_all or destructive cleanup here.
    if os.environ.get("TS_EXPECT_EMPTY_DB") == "1":
        engine = open_engine(settings, EnvironmentSecrets())
        try:
            with engine.connect() as connection:
                assert (
                    connection.scalar(text("SELECT to_regclass('public.alembic_version')")) is None
                )
                existing = set(
                    connection.scalars(text("SELECT schema_name FROM information_schema.schemata"))
                )
                assert not (set(SCHEMAS) & existing)
            report = check_health(settings, EnvironmentSecrets())
            assert not report["ok"]
            assert report["checks"]["database"]["ok"]
            assert report["checks"]["revision"]["reason"] == "REVISION_NOT_INITIALIZED"
        finally:
            engine.dispose()
    for _ in range(2):
        result = subprocess.run(
            ["uv", "run", "--locked", "alembic", "upgrade", "head"],
            capture_output=True,
            text=True,
            check=False,
        )
        require_private_result(result)
    engine = open_engine(settings, EnvironmentSecrets())
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == (
                BOOTSTRAP_REVISION
            )
            actual = set(
                connection.scalars(text("SELECT schema_name FROM information_schema.schemata"))
            )
            assert set(SCHEMAS) <= actual
            business_tables = connection.scalar(
                text(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = ANY(:schemas)"
                ),
                {"schemas": list(SCHEMAS)},
            )
            assert business_tables == 9  # T02 control tables plus synthetic capability fixture
    finally:
        engine.dispose()


def test_database_identity_and_transaction_rollback(settings: Settings) -> None:
    engine = open_engine(settings, EnvironmentSecrets())
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT current_user")) == "ts_test"
            transaction = connection.get_transaction()
            assert transaction is not None
            transaction.rollback()
            transaction = connection.begin()
            connection.execute(text("CREATE TABLE platform.t01_rollback_probe (value int)"))
            transaction.rollback()
            assert (
                connection.scalar(text("SELECT to_regclass('platform.t01_rollback_probe')")) is None
            )
        cross = create_engine(
            engine.url.set(database="ai_investment_dev"), connect_args={"connect_timeout": 3}
        )
        try:
            with pytest.raises(OperationalError), cross.connect():
                pass
        finally:
            cross.dispose()
    finally:
        engine.dispose()


def test_real_health_and_faults(settings: Settings, tmp_path: Path) -> None:
    assert check_health(settings, EnvironmentSecrets())["ok"]
    unavailable = load_settings(db_port=1)
    assert not check_health(unavailable, EnvironmentSecrets())["ok"]
    broken = tmp_path / "blocked"
    broken.write_bytes(b"a file cannot be a storage directory")
    broken_settings = load_settings(storage_root=broken)
    report = check_health(broken_settings, EnvironmentSecrets())
    assert not report["ok"]
    assert report["checks"]["database"]["ok"]
    result = subprocess.run(
        ["uv", "run", "--locked", "system", "health"], capture_output=True, text=True, check=False
    )
    require_private_result(result)
    result = subprocess.run(
        ["uv", "run", "--locked", "system", "health"],
        env={**os.environ, "TS_DB_PORT": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    output = require_private_result(result, expected=1)
    assert "HEALTH_FAILED" in output


def test_health_revision_mismatch(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("trading_system.platform.health.BOOTSTRAP_REVISION", "future_revision")
    report = check_health(settings, EnvironmentSecrets())
    assert not report["ok"]
    assert report["checks"]["database"]["ok"]
    assert report["checks"]["revision"] == {"ok": False, "reason": "REVISION_MISMATCH"}
