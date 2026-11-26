"""0023 adds exactly two empty technical tables; all 112 old schemas/rows survive."""

from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.learning_migration_support import LEARNING_TABLES
from tests.t17c_support import cluster, migrate
from tests.t20_schema import ADDITIONS as T20_ADDITIONS
from tests.t21_schema import SCHEDULE_TABLES
from tests.test_approval_wait_migration import snapshot
from tests.test_portfolio_ledger_integration import LedgerHarness, command
from tests.test_research_integration import ResearchHarness
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import BOOTSTRAP_REVISION, SCHEMAS, open_engine
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.fill_delivery.infrastructure import FillDeliveryStore

pytestmark = pytest.mark.integration
ADDITIONS = {("platform", "fill_deliveries"), ("platform", "fill_delivery_acks")}
ADDITIONS |= LEARNING_TABLES


ADDITIONS |= T20_ADDITIONS | SCHEDULE_TABLES


def test_112_table_schema_rows_economics_reentry_health(monkeypatch: pytest.MonkeyPatch) -> None:
    with cluster("0022_approval_human_wait") as env:
        for key, value in env.items():
            if key.startswith("TS_"):
                monkeypatch.setenv(key, value)
        settings = load_settings()
        engine = open_engine(settings, EnvironmentSecrets())
        try:
            h = LedgerHarness(
                ResearchHarness(engine, LocalCAS(settings.storage_path / "objects")), monkeypatch
            )
            fill = h.fill()
            cmd = command(
                h.identity, "AUTO", fill=fill["execution_ref"], kind="BOOK_FILL", version=0
            )
            booked = h.finish(cmd)
            with engine.begin() as c:
                c.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
                before = snapshot(c, additions=ADDITIONS)
            assert len(before) == 112
            migrate(env)
            migrate(env)
            with engine.begin() as c:
                c.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
                assert snapshot(c, additions=ADDITIONS) == before
                tables = set(
                    c.execute(
                        text("""SELECT table_schema,table_name
                    FROM information_schema.tables WHERE table_schema=ANY(:schemas)"""),
                        {"schemas": list(SCHEMAS)},
                    ).all()
                )
                assert tables - set(before) == ADDITIONS
                assert len(tables) == 127
                for schema, name in ADDITIONS:
                    assert c.scalar(text(f'SELECT count(*) FROM "{schema}"."{name}"')) == 0
                assert (
                    c.scalar(text("SELECT version_num FROM alembic_version")) == BOOTSTRAP_REVISION
                )
            assert h.cap.result(cmd["command_id"]) == booked
            assert h.execution.fills.result(fill["execution_ref"]["object_id"]) == fill
            assert check_health(settings, EnvironmentSecrets())["ok"]
            delivery = FillDeliveryStore(engine, "TEST", h.execution.fills, h.cap, h.runtime)
            now = h.execution.target + timedelta(seconds=5)
            identity = delivery.intake(fill["completion_id"], ExecutionPolicy(3, 600, 30, 0), now)
            assert delivery.advance(identity, now)["receipt"] == booked
            # The immutable technical history cannot be updated or deleted,
            # just like its source facts. Each failed mutation rolls back alone.
            for table, column in (("fill_deliveries", "id"), ("fill_delivery_acks", "delivery_id")):
                for statement in (
                    f"UPDATE platform.{table} SET content=content WHERE {column}=:id",
                    f"DELETE FROM platform.{table} WHERE {column}=:id",
                ):
                    with pytest.raises(DBAPIError), engine.begin() as c:
                        c.execute(text(statement), {"id": identity})
            assert delivery.status(identity)["receipt"] == booked
        finally:
            engine.dispose()
