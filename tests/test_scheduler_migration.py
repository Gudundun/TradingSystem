"""Tests for the 0025 to 0026 transition and the immutable scheduler tables."""

from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from sqlalchemy import text

from tests.learning_migration_support import learning_ci_cluster
from tests.t17c_support import migrate
from tests.t21_schema import SCHEDULE_TABLES
from tests.test_approval_wait_migration import snapshot
from tests.test_scheduler_periods import definition
from trading_system.platform.config import load_settings
from trading_system.platform.database import BOOTSTRAP_REVISION, SCHEMAS, open_engine
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.scheduling.infrastructure import ScheduleStore

pytestmark = pytest.mark.integration


def test_0026_preserves_history_and_schedule_registration_survives_reopen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with learning_ci_cluster("0025_learning_review") as environment:
        for key, value in environment.items():
            if key.startswith("TS_"):
                monkeypatch.setenv(key, value)
        settings, secrets = load_settings(), EnvironmentSecrets()
        engine = open_engine(settings, secrets)
        try:
            runtime = PostgresRuntime(engine, "TEST")
            at = datetime.now(UTC)
            run = runtime.admit("t21-retain-t02", 7, ExecutionPolicy(3, 600, 30, 0), at)
            for _ in range(2):
                Runtime(runtime).tick(run, at, Event())
            original = runtime.status(run)
            assert original["state"] == "SUCCEEDED"
            with engine.begin() as c:
                before = snapshot(c, additions=SCHEDULE_TABLES)
            assert len(before) == 125
            migrate(environment)
            migrate(environment)
            with engine.begin() as c:
                assert snapshot(c, additions=SCHEDULE_TABLES) == before
                tables = set(
                    c.execute(
                        text("""SELECT table_schema,table_name FROM information_schema.tables
                    WHERE table_schema=ANY(:schemas)"""),
                        {"schemas": list(SCHEMAS)},
                    ).all()
                )
                assert tables - set(before) == SCHEDULE_TABLES
                assert (
                    c.scalar(text("SELECT version_num FROM alembic_version")) == BOOTSTRAP_REVISION
                )
                assert c.scalar(text("SELECT count(*) FROM workflow.schedule_definitions")) == 0
                assert c.scalar(text("SELECT count(*) FROM workflow.schedule_events")) == 0
            assert runtime.status(run) == original
            assert check_health(settings, secrets)["ok"]
            first = at.date() + timedelta(days=2)
            schedule = definition(first_date=first, last_date=first)
            store = ScheduleStore(engine)
            with store.locked(schedule.schedule_id) as c:
                registered = store.register(c, schedule)
                event = store.append(c, schedule, "TICK", {"tick_at": store.now(c).isoformat()})
            reopened = ScheduleStore(engine)
            with reopened.locked(schedule.schedule_id) as c:
                assert reopened.register(c, schedule) == registered
                assert reopened.definitions(c, schedule.schedule_id) == [(schedule, registered)]
                assert [e["event_id"] for e in reopened.events(c, schedule)] == [event]
        finally:
            engine.dispose()
