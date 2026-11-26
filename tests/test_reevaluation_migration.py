"""0018 history preserved exactly; four explicit Main tables, health and re-entry."""

import hashlib
import json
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
    ("workflow", name)
    for name in (
        "reevaluation_inputs",
        "reevaluations",
        "reevaluation_outbox",
        "reevaluation_routes",
    )
}
ADDITIONS |= LEARNING_TABLES


ADDITIONS |= {
    ("portfolio", "accounting_" + name)
    for name in (
        "inputs",
        "runs",
        "events",
        "states",
        "heads",
        "publications",
        "outbox",
        "receipts",
    )
}

ADDITIONS.add(("portfolio", "planning_snapshots"))
ADDITIONS |= {("approval", "wait_requests"), ("approval", "wait_closures")}

ADDITIONS |= {("platform", "fill_deliveries"), ("platform", "fill_delivery_acks")}


ADDITIONS |= T20_ADDITIONS | SCHEDULE_TABLES


def fingerprint(c: Connection) -> dict[tuple[str, str], Any]:
    tables = c.execute(
        text("""SELECT table_schema,table_name FROM information_schema.tables
        WHERE table_schema=ANY(:schemas) ORDER BY 1,2"""),
        {"schemas": list(SCHEMAS)},
    ).all()
    result = {}
    for schema, table in tables:
        if (schema, table) in ADDITIONS:
            continue
        columns = c.execute(
            text("""SELECT column_name,data_type,is_nullable,column_default
            FROM information_schema.columns WHERE table_schema=:schema AND table_name=:table
            ORDER BY ordinal_position"""),
            {"schema": schema, "table": table},
        ).all()
        rows = sorted(c.scalars(text(f'SELECT row_to_json(t)::text FROM "{schema}"."{table}" t')))
        result[schema, table] = (columns, hashlib.sha256(json.dumps(rows).encode()).hexdigest())
    return result


def test_old_owner_fill_history_schema_rows_health_and_reentry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with cluster("0018_target_opening_fill") as env:
        for key, value in env.items():
            if key.startswith("TS_"):
                monkeypatch.setenv(key, value)
        settings = load_settings()
        engine = open_engine(settings, EnvironmentSecrets())
        try:
            research = ResearchHarness(engine, LocalCAS(settings.storage_path / "objects"))
            h = Harness(research, monkeypatch)
            command = h.command(h.publish_source())
            h.clock(h.target)
            # Old schemas already support refusal facts. No T15 table is needed.
            fact = h.finish(command)
            assert fact["fill_count"] == 0
            with engine.connect() as c:
                before = fingerprint(c)
            assert len(before) == 97
            migrate(env)
            migrate(env)
            with engine.connect() as c:
                assert fingerprint(c) == before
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
            assert h.fills.result(command["execution_id"]) == fact
            assert check_health(settings, EnvironmentSecrets())["ok"]
        finally:
            engine.dispose()
