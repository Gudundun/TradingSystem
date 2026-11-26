"""T15's complete 101-table schema/rows and historical positive Fill survive T16."""

import hashlib
import json
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Connection, text

from tests.learning_migration_support import LEARNING_TABLES
from tests.t17c_support import cluster, migrate
from tests.t20_schema import ADDITIONS as T20_ADDITIONS
from tests.t21_schema import SCHEDULE_TABLES
from tests.test_research_integration import ResearchHarness
from tests.test_target_opening_fill_integration import Harness
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import BOOTSTRAP_REVISION, SCHEMAS, open_engine
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets

pytestmark = pytest.mark.integration
ADDITIONS = {
    ("portfolio", "accounting_" + n)
    for n in ("inputs", "runs", "events", "states", "heads", "publications", "outbox", "receipts")
}
ADDITIONS.add(("portfolio", "planning_snapshots"))
ADDITIONS |= {("approval", "wait_requests"), ("approval", "wait_closures")}

ADDITIONS |= {("platform", "fill_deliveries"), ("platform", "fill_delivery_acks")}
ADDITIONS |= LEARNING_TABLES


ADDITIONS |= T20_ADDITIONS | SCHEDULE_TABLES


def snapshot(c: Connection) -> dict[tuple[str, str], Any]:
    result = {}
    tables = c.execute(
        text("""SELECT table_schema,table_name FROM information_schema.tables
        WHERE table_schema=ANY(:schemas) ORDER BY 1,2"""),
        {"schemas": list(SCHEMAS)},
    ).all()
    for schema, name in tables:
        if (schema, name) in ADDITIONS:
            continue
        columns = c.execute(
            text("""SELECT column_name,data_type,is_nullable,column_default
            FROM information_schema.columns WHERE table_schema=:s AND table_name=:n
            ORDER BY ordinal_position"""),
            {"s": schema, "n": name},
        ).all()
        constraints = c.execute(
            text("""SELECT conname,pg_get_constraintdef(oid)
            FROM pg_constraint WHERE conrelid=CAST(:name AS regclass) ORDER BY conname"""),
            {"name": schema + "." + name},
        ).all()
        # Only this exact constraint is deliberately versioned by 0021.
        # All other legacy columns, constraints, indexes, triggers and rows remain compared.
        constraints = [
            row
            for row in constraints
            if not (
                schema == "pcr" and name == "plans" and row[0] == "plans_base_state_version_check"
            )
        ]
        indexes = c.execute(
            text("""SELECT indexname,indexdef FROM pg_indexes
            WHERE schemaname=:s AND tablename=:n ORDER BY indexname"""),
            {"s": schema, "n": name},
        ).all()
        triggers = c.execute(
            text("""SELECT tgname,pg_get_triggerdef(oid)
            FROM pg_trigger WHERE tgrelid=CAST(:name AS regclass)
            AND NOT tgisinternal ORDER BY tgname"""),
            {"name": schema + "." + name},
        ).all()
        rows = sorted(c.scalars(text(f'SELECT row_to_json(t)::text FROM "{schema}"."{name}" t')))
        result[schema, name] = (
            columns,
            constraints,
            indexes,
            triggers,
            hashlib.sha256(json.dumps(rows).encode()).hexdigest(),
        )
    return result


def test_t15_complete_schema_rowhash_positive_fill_reentry_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with cluster("0019_reevaluation") as env:
        for key, value in env.items():
            if key.startswith("TS_"):
                monkeypatch.setenv(key, value)
        settings = load_settings()
        engine = open_engine(settings, EnvironmentSecrets())
        try:
            h = Harness(
                ResearchHarness(engine, LocalCAS(settings.storage_path / "objects")), monkeypatch
            )
            cmd = h.command(h.publish_source())
            h.clock(h.target + timedelta(seconds=3))
            fill = h.finish(cmd)
            assert fill["fill_count"] == 1
            original = h.pcr.portfolio.result(h.plan["state_ref"])
            with engine.begin() as c:
                c.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
                before = snapshot(c)
            assert len(before) == 101
            migrate(env)
            migrate(env)
            with engine.begin() as c:
                c.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
                assert snapshot(c) == before
                tables = set(
                    c.execute(
                        text("""SELECT table_schema,table_name FROM information_schema.tables
                    WHERE table_schema=ANY(:schemas)"""),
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
                assert c.scalar(text("SELECT count(*) FROM portfolio.accounting_runs")) == 0
            assert h.fills.result(cmd["execution_id"]) == fill
            assert h.pcr.portfolio.result(h.plan["state_ref"]) == original
            assert check_health(settings, EnvironmentSecrets())["ok"]
        finally:
            engine.dispose()
