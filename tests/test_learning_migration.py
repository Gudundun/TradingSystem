"""T22 migration retains earlier authority and T02 state across repeated upgrades."""

from datetime import UTC, datetime
from threading import Event

import pytest
from sqlalchemy import text

from tests.learning_migration_support import LEARNING_TABLES, learning_ci_cluster
from tests.t17c_support import migrate
from tests.test_approval_wait_migration import snapshot
from trading_system.platform.config import load_settings
from trading_system.platform.database import BOOTSTRAP_REVISION, SCHEMAS, open_engine
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def test_learning_migration_preserves_existing_tables_and_completed_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with learning_ci_cluster("0024_monitoring_reevaluation") as env:
        for key, value in env.items():
            if key.startswith("TS_"):
                monkeypatch.setenv(key, value)
        settings = load_settings()
        engine = open_engine(settings, EnvironmentSecrets())
        try:
            runtime = PostgresRuntime(engine, "TEST")
            at = datetime.now(UTC)
            run = runtime.admit("t22-preserve-t02", 7, ExecutionPolicy(3, 600, 30, 0), at)
            for _ in range(2):
                Runtime(runtime).tick(run, at, Event())
            status = runtime.status(run)
            assert status["state"] == "SUCCEEDED"
            with engine.begin() as c:
                c.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
                before = snapshot(c, additions=LEARNING_TABLES)
            assert len(before) == 120
            migrate(env)
            migrate(env)
            with engine.begin() as c:
                c.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
                assert snapshot(c, additions=LEARNING_TABLES) == before
                tables = set(
                    c.execute(
                        text("""SELECT table_schema,table_name
                FROM information_schema.tables WHERE table_schema=ANY(:schemas)"""),
                        {"schemas": list(SCHEMAS)},
                    ).all()
                )
                assert tables - set(before) == LEARNING_TABLES
                assert (
                    c.scalar(text("SELECT version_num FROM alembic_version")) == BOOTSTRAP_REVISION
                )
                for schema, table in LEARNING_TABLES:
                    assert c.scalar(text(f"SELECT count(*) FROM {schema}.{table}")) == 0
            assert runtime.status(run) == status
            assert check_health(settings, EnvironmentSecrets())["ok"]
        finally:
            engine.dispose()
