"""Fast tests for the locking decisions used by the scheduler adapter."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from pydantic import SecretStr

from tests.test_scheduler_periods import CLOSED, OPEN, definition
from trading_system.de.market_contracts import Session, TradingCalendar
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import ExecutionPolicy, IntakeLookup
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
        definition(), period, "SKIPPED_SUPERSEDED", write_guard=(20, 21, None)
    )
    assert result["reason"] == "RECHECK_REQUIRED"
    store.append.assert_not_called()


@pytest.mark.parametrize(
    "status", ["EXPIRED", "SKIPPED_POLICY", "SKIPPED_SUPERSEDED", "RECONCILED_NO_ADMISSION"]
)
def test_current_absence_cannot_close_an_unresolved_conflict(status: str) -> None:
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
    selection = 21 if status == "SKIPPED_SUPERSEDED" else None
    result = scheduler._result(definition(), period, status, write_guard=(20, selection, 22))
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


def test_older_absence_cannot_write_expired_after_new_tick() -> None:
    scheduler, store = setup()
    store.events.return_value = [
        {
            "kind": "TICK",
            "event_id": 22,
            "logical_date": None,
            "payload": {"tick_at": AT.isoformat()},
        },
    ]
    period = ScheduledPeriod("older", OPEN, "OPEN", AT, AT, AT)
    assert (
        scheduler._result(definition(), period, "EXPIRED", write_guard=(20, None, None))["reason"]
        == "RECHECK_REQUIRED"
    )
    store.append.assert_not_called()


def test_supersede_cannot_clear_a_block_without_current_eligibility() -> None:
    scheduler, store = setup()
    store.events.return_value = [
        {
            "kind": "TICK",
            "event_id": 20,
            "logical_date": None,
            "payload": {"tick_at": AT.isoformat()},
        },
        {"kind": "INTENT", "event_id": 21, "batch_id": 99, "logical_date": CLOSED},
        {
            "kind": "DISPOSITION",
            "event_id": 22,
            "logical_date": OPEN,
            "payload": {"status": "BLOCKED", "reason": "EVIDENCE_UNCONFIRMED"},
        },
    ]
    period = ScheduledPeriod("older", OPEN, "OPEN", AT, AT, AT + timedelta(hours=1))
    with (
        patch.object(
            scheduler, "_verify_item", return_value=("test-trigger", AT + timedelta(hours=2))
        ),
        patch.object(scheduler.main, "lookup", return_value=IntakeLookup(None, AT)),
        patch.object(
            scheduler.monitoring, "eligible", side_effect=ValueError("State mismatch")
        ) as eligible,
    ):
        result = scheduler._process(
            definition(catch_up_policy="RUN_LATEST"),
            period,
            AT,
            {"trigger_ref": {"object_id": "test-trigger", "version": "1"}},
            ExecutionPolicy(1, 60, 15, 0),
            steps=1,
            batch=99,
            tick_id=20,
        )
    assert result["status"] == "BLOCKED"
    eligible.assert_called_once()
    store.append.assert_not_called()


def test_closed_period_reconcile_reports_exact_published_references() -> None:
    scheduler, store = setup()
    schedule = definition(first_date=OPEN, last_date=OPEN)
    calendar = TradingCalendar(
        kind="CALENDAR",
        venue=schedule.venue,
        timezone=schedule.timezone,
        start=OPEN,
        end=OPEN,
        sessions=(Session(day=OPEN, status="OPEN"),),
    )
    budget = {"max_attempts": 1, "elapsed_seconds": 60, "lease_seconds": 15, "backoff_seconds": 0}
    store.definitions.return_value = [(schedule, AT)]
    store.events.return_value = [
        {
            "kind": "INTENT",
            "event_id": 9,
            "logical_date": OPEN,
            "payload": {"command": {}, "budget": budget},
        },
    ]
    parent_ref = {"object_id": "test-trigger", "version": "1"}
    decision_ref = {"object_id": "test-decision", "version": "1"}
    with (
        patch.object(scheduler, "_calendar", return_value=(calendar, AT)),
        patch.object(scheduler, "_verify_item"),
        patch.object(scheduler.main, "lookup", return_value=IntakeLookup("existing-run", AT)),
        patch.object(
            scheduler.main,
            "status",
            return_value={
                "main": {"monitoring_ref": parent_ref, "completion_id": "main-completion"},
                "decision": {"decision_ref": decision_ref},
                "business_completed": True,
            },
        ) as status,
        patch.object(scheduler.main, "recover_scheduled") as recover,
    ):
        result = scheduler.reconcile(schedule, schedule.period(OPEN, calendar).key)
    assert result["decision_ref"] == decision_ref
    assert result["monitoring_ref"] == parent_ref
    status.assert_called_once_with("existing-run")
    recover.assert_not_called()
    assert result["original_event_id"] == 9
    assert store.append.call_args.args[3] == {
        key: value for key, value in result.items() if key != "period_key"
    }
