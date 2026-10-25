"""Actual hard exit after persisted claim/publication; used only by TEST integration."""

import os
import sys
from datetime import UTC, datetime

from trading_system.platform import test_operation
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.infrastructure import PostgresRuntime

settings = load_settings()
if settings.environment.value != "TEST":
    raise RuntimeError("Crash worker is TEST-only")
store = PostgresRuntime(open_engine(settings, EnvironmentSecrets()), "TEST", fixed_test_time=True)
if sys.argv[2] == "delivered":
    store.deliver(10000, datetime(2026, 10, 23, tzinfo=UTC), acknowledge=False)
    os._exit(17)
claim = store.claim(sys.argv[1], datetime(2026, 10, 23, tzinfo=UTC))
if claim is None:
    raise RuntimeError("Expected a persisted claim")
if sys.argv[2] == "uncommitted":
    with store.engine.begin() as connection:
        store._run(connection, claim.run_id)
        test_operation.publish(
            connection,
            claim.completion_id,
            claim.attempt_id,
            claim.operation,
            claim.value,
            datetime(2026, 10, 23, tzinfo=UTC),
        )
        os._exit(17)
if sys.argv[2] == "published":
    store.publish(claim, datetime(2026, 10, 23, tzinfo=UTC))
os._exit(17)
