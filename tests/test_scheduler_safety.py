"""Fast tests for the locking decisions used by the scheduler adapter."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from tests.test_scheduler_periods import CLOSED, OPEN, definition
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.scheduler import ScheduledPeriod
from trading_system.workflow.scheduling.infrastructure import Scheduler

AT = datetime(2026, 11, 26, tzinfo=UTC)


def setup() -> tuple[Scheduler, MagicMock]:
    store = MagicMock()
    store.now.return_value = AT
    scheduler = Scheduler(
        store,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        SecretRedactor((SecretStr('fake-"credential'),)),
        MagicMock(),
    )
    return scheduler, store


def test_current_tick_cannot_select_older_date_while_newer_batch_member_is_unknown() -> None:
    scheduler, store = setup()
    store.events.return_value = [
        {
            "kind": "TICK",
            "event_id": 20,
            "logical_date": None,
            "payload": {"tick_at": AT.isoformat()},
        },
        {"kind": "BATCH_DATE", "batch_id": 21, "logical_date": OPEN},
        {"kind": "BATCH_DATE", "batch_id": 21, "logical_date": CLOSED},
    ]
    period = ScheduledPeriod("older", OPEN, "OPEN", AT, AT, AT + timedelta(hours=1))
    for tick in (19, 20):
        assert (
            scheduler._reserve(
                definition(catch_up_policy="RUN_LATEST"),
                period,
                "trigger",
                {},
                ExecutionPolicy(1, 60, 15, 0),
                period.catch_up_deadline,
                21,
                tick,
            )
            is None
        )
    store.append.assert_not_called()


def test_stale_absence_cannot_supersede_a_newly_recorded_conflict() -> None:
    scheduler, store = setup()
    store.events.return_value = [
        {
            "kind": "TICK",
            "event_id": 20,
            "logical_date": None,
            "payload": {"tick_at": AT.isoformat()},
        },
        {"kind": "INTENT", "event_id": 21, "logical_date": CLOSED},
        {
            "kind": "DISPOSITION",
            "event_id": 22,
            "logical_date": OPEN,
            "payload": {"status": "CONFLICT"},
        },
    ]
    period = ScheduledPeriod("older", OPEN, "OPEN", AT, AT, AT)
    result = scheduler._result(
        definition(), period, "SKIPPED_SUPERSEDED", supersede_guard=(20, 21, None)
    )
    assert result["reason"] == "RECHECK_REQUIRED"
    store.append.assert_not_called()


def test_escaped_secret_is_checked_before_persistence() -> None:
    scheduler, store = setup()
    with pytest.raises(ValueError, match="Sensitive scheduling content refused"):
        scheduler.tick(
            definition(),
            {OPEN: {"decision": {"business_reason": 'contains fake-"credential'}}},
            ExecutionPolicy(1, 60, 15, 0),
            limit=1,
            steps=1,
        )
    store.locked.assert_not_called()
