"""0020 historical authority survives explicitly enumerated later additions."""

import hashlib
import json
from typing import Any

import pytest
from sqlalchemy import Connection, text

from tests.learning_migration_support import LEARNING_TABLES
from tests.t17c_support import cluster, migrate
from tests.t20_schema import ADDITIONS as T20_ADDITIONS
from tests.t21_schema import SCHEDULE_TABLES
from tests.test_portfolio_ledger_integration import LedgerHarness, command
from tests.test_research_integration import ResearchHarness
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import BOOTSTRAP_REVISION, SCHEMAS, open_engine
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets

pytestmark = pytest.mark.integration
ADDITIONS = {
    ("portfolio", "planning_snapshots"),
    ("approval", "wait_requests"),
    ("approval", "wait_closures"),
}

ADDITIONS |= {("platform", "fill_deliveries"), ("platform", "fill_delivery_acks")}
ADDITIONS |= LEARNING_TABLES


ADDITIONS |= T20_ADDITIONS | SCHEDULE_TABLES


def fingerprint(c: Connection) -> dict[tuple[str, str], Any]:
    result = {}
    tables = c.execute(
        text("""SELECT table_schema,table_name FROM information_schema.tables
        WHERE table_schema=ANY(:schemas) ORDER BY 1,2"""),
        {"schemas": list(SCHEMAS)},
    ).all()
    for schema, name in tables:
        if (schema, name) in ADDITIONS:
            continue
        ref = schema + "." + name
        columns = c.execute(
            text("""SELECT column_name,data_type,is_nullable,column_default
            FROM information_schema.columns WHERE table_schema=:s AND table_name=:n
            ORDER BY ordinal_position"""),
            {"s": schema, "n": name},
        ).all()
        constraints = c.execute(
            text("""SELECT conname,pg_get_constraintdef(oid)
            FROM pg_constraint WHERE conrelid=CAST(:ref AS regclass) ORDER BY conname"""),
            {"ref": ref},
        ).all()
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
            text("""SELECT tgname,pg_get_triggerdef(oid) FROM pg_trigger
            WHERE tgrelid=CAST(:ref AS regclass) AND NOT tgisinternal ORDER BY tgname"""),
            {"ref": ref},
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


def test_complete_t16_schema_state_fill_rowhash_reentry(monkeypatch: pytest.MonkeyPatch) -> None:
    with cluster("0020_portfolio_accounting") as env:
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
            historical = h.finish(cmd)
            with engine.begin() as c:
                c.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
                before = fingerprint(c)
                original_check = c.scalar(
                    text("""SELECT pg_get_constraintdef(oid) FROM pg_constraint
                    WHERE conrelid='pcr.plans'::regclass
                    AND conname='plans_base_state_version_check'""")
                )
            assert len(before) == 109 and original_check == "CHECK ((base_state_version = 0))"
            migrate(env)
            migrate(env)
            with engine.begin() as c:
                c.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
                assert fingerprint(c) == before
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
                changed = c.scalar(
                    text("""SELECT pg_get_constraintdef(oid) FROM pg_constraint
                    WHERE conrelid='pcr.plans'::regclass
                    AND conname='plans_base_state_version_check'""")
                )
                assert changed != original_check
                assert "base_state_version >= 0" in changed
                assert "pcr.plan@2" in changed and "state_ref" in changed
                assert c.scalar(text("SELECT count(*) FROM portfolio.planning_snapshots")) == 0
                assert c.scalar(text("SELECT count(*) FROM approval.wait_requests")) == 0
                assert c.scalar(text("SELECT count(*) FROM approval.wait_closures")) == 0
            assert h.cap.result(cmd["command_id"]) == historical
            assert h.execution.fills.result(fill["execution_ref"]["object_id"]) == fill
            assert check_health(settings, EnvironmentSecrets())["ok"]
        finally:
            engine.dispose()
