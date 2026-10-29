"""T11 real Owner Genesis survives upgrade to T12 and re-entry without fixture State."""

from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.test_market_integration import migrate, provision, stop
from tests.test_research_integration import BUDGET
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import BOOTSTRAP_REVISION, open_engine
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.portfolio.contracts import DEFINITION, OPERATION
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def test_t11_owner_genesis_survives_t12_upgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    root, binary, env = provision()
    try:
        migrate(env, "0012_portfolio_genesis")
        for key, value in env.items():
            if key.startswith("TS_"):
                monkeypatch.setenv(key, value)
        settings = load_settings()
        engine = open_engine(settings, EnvironmentSecrets())
        try:
            cap = PortfolioStore(engine, "TEST")
            store = PostgresRuntime(
                engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
            )
            identity = str(uuid4())
            clock = SystemClock()
            run = store.admit_operation(
                str(uuid4()),
                DEFINITION,
                OPERATION,
                {
                    "contract_version": "portfolio.genesis@1",
                    "portfolio_run_id": identity,
                    "environment": "TEST",
                    "portfolio_mode": "SHADOW",
                },
                BUDGET,
                clock.now(),
            )
            Runtime(store).tick(run, clock.now(), Event())
            ref = {"object_id": identity, "version": 0}
            before = cap.result(ref)
            migrate(env)
            migrate(env)
            assert cap.result(ref) == before
            assert store.status(run)["state"] == "SUCCEEDED"
            assert check_health(settings, EnvironmentSecrets())["ok"]
            with engine.connect() as c:
                assert (
                    c.scalar(text("SELECT version_num FROM alembic_version")) == BOOTSTRAP_REVISION
                )
                assert c.scalar(text("SELECT count(*) FROM pcr.plans")) == 0
        finally:
            engine.dispose()
    finally:
        stop(root, binary, env)
