"""Fast tests for the locking decisions used by the scheduler adapter."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from pydantic import SecretStr

from tests.test_scheduler_periods import CLOSED, OPEN, definition
from trading_system.de.market_contracts import Session, TradingCalendar
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import ExecutionPolicy, IntakeLookup, WorkflowConflict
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
    assert result["status"] == "CONFLICT"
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
    assert result["status"] == "CONFLICT"
    store.append.assert_not_called()


def test_skip_preserves_conflict_across_failed_evidence_and_missing_work() -> None:
    scheduler, store = setup()
    events: list[dict[str, object]] = []
    store.events.return_value = events

    def append(
        connection: object, schedule: object, kind: str, payload: object, *, day: object
    ) -> None:
        events.append(
            {"kind": kind, "event_id": len(events) + 1, "logical_date": day, "payload": payload}
        )

    store.append.side_effect = append
    schedule = definition(catch_up_policy="SKIP")
    period = ScheduledPeriod("missed", OPEN, "OPEN", AT, AT, AT)
    command: dict[str, object] = {"trigger_ref": {"object_id": "test-trigger"}}
    budget = ExecutionPolicy(1, 60, 15, 0)

    def tick(work: dict[str, object] | None) -> dict[str, object]:
        append(None, schedule, "TICK", {"tick_at": AT.isoformat()}, day=None)
        return scheduler._process(schedule, period, AT, work, budget, 1, None, len(events))

    with (
        patch.object(
            scheduler,
            "_verify_item",
            side_effect=[("test-trigger", AT + timedelta(hours=1)), ValueError("unknown evidence")],
        ),
        patch.object(scheduler.main, "lookup", side_effect=WorkflowConflict("different intake")),
    ):
        conflict = tick(command)
        assert conflict["status"] == "CONFLICT"
        assert tick(command) == conflict
        assert tick(None) == conflict

    assert [event["payload"] for event in events if event["kind"] == "DISPOSITION"] == [
        {"status": "CONFLICT", "reason": "INTAKE_MISMATCH"}
    ]


@pytest.mark.parametrize("matched", [False, True])
def test_only_a_match_for_the_current_conflict_can_record_progress(matched: bool) -> None:
    scheduler, store = setup()
    store.events.return_value = [
        {
            "kind": "DISPOSITION",
            "event_id": 22,
            "logical_date": OPEN,
            "payload": {"status": "CONFLICT", "reason": "INTAKE_MISMATCH"},
        }
    ]
    period = ScheduledPeriod("missed", OPEN, "OPEN", AT, AT, AT)
    result = scheduler._result(
        definition(), period, "WAITING", matched_disposition=22 if matched else 21, run_id="run"
    )
    if matched:
        assert result["status"] == "WAITING"
        store.append.assert_called_once()
    else:
        assert result["status"] == "CONFLICT"
        store.append.assert_not_called()


@pytest.mark.parametrize("kind", ["INTENT", "CLAIM"])
@pytest.mark.parametrize("change", ["tick", "disposition", None])
def test_existing_run_is_rechecked_before_recovery(kind: str, change: str | None) -> None:
    scheduler, store = setup()
    command = {"trigger_ref": {"object_id": "test-trigger"}}
    budget = ExecutionPolicy(1, 60, 15, 0)
    run = "existing-run"
    saved: dict[str, object] = {"command": command, "budget": asdict(budget)}
    if kind == "CLAIM":
        saved["run_id"] = run
    tick = {
        "kind": "TICK",
        "event_id": 20,
        "payload": {"tick_at": AT.isoformat()},
        "logical_date": None,
    }
    conflict = {
        "kind": "DISPOSITION",
        "event_id": 22,
        "logical_date": OPEN,
        "payload": {"status": "CONFLICT", "reason": "FROZEN_INPUT"},
    }
    events = [
        tick,
        {"kind": kind, "event_id": 21, "logical_date": OPEN, "payload": saved},
        conflict,
    ]
    store.events.return_value = events

    def lookup(*args: object) -> IntakeLookup:
        if change == "tick":
            events.append({**tick, "event_id": 23})
        elif change == "disposition":
            events.append({**conflict, "event_id": 23})
        return IntakeLookup(run, AT)

    period = ScheduledPeriod("missed", OPEN, "OPEN", AT, AT, AT)
    with (
        patch.object(scheduler, "_verify_item", return_value=("test-trigger", AT)),
        patch.object(scheduler.main, "lookup", side_effect=lookup),
        patch.object(
            scheduler.main,
            "recover_scheduled",
            return_value={
                "decision_workflow": None,
                "workflow": {"state": "WAITING"},
                "business_completed": False,
            },
        ) as recover,
    ):
        result = scheduler._process(definition(), period, AT, None, budget, 1, None, 20)

    if change is None:
        recover.assert_called_once_with(run, command, budget, 1)
        assert result["status"] == "WAITING"
    else:
        recover.assert_not_called()
        store.append.assert_not_called()
        assert result["status"] == "CONFLICT"


@pytest.mark.parametrize("same_input", [False, True], ids=["frozen-input", "intake"])
def test_stale_conflict_cannot_replace_waiting(same_input: bool) -> None:
    scheduler, store = setup()
    command = {"trigger_ref": {"object_id": "test-trigger"}}
    budget = ExecutionPolicy(1, 60, 15, 0)
    initial = [
        {
            "kind": "TICK",
            "event_id": 20,
            "logical_date": None,
            "payload": {"tick_at": AT.isoformat()},
        },
        {
            "kind": "INTENT",
            "event_id": 21,
            "logical_date": OPEN,
            "payload": {"command": command, "budget": asdict(budget)},
        },
        {
            "kind": "DISPOSITION",
            "event_id": 22,
            "logical_date": OPEN,
            "payload": {"status": "CONFLICT"},
        },
    ]
    waiting = {
        "kind": "DISPOSITION",
        "event_id": 23,
        "logical_date": OPEN,
        "payload": {"status": "WAITING", "run_id": "existing-run"},
    }
    store.events.side_effect = [initial, [*initial, waiting]]
    period = ScheduledPeriod("missed", OPEN, "OPEN", AT, AT, AT)
    with (
        patch.object(scheduler, "_verify_item", return_value=("test-trigger", AT)),
        patch.object(scheduler.main, "lookup", side_effect=WorkflowConflict("intake mismatch")),
        patch.object(scheduler.main, "recover_scheduled") as recover,
    ):
        result = scheduler._process(
            definition(), period, AT, command if same_input else {}, budget, 1, None, 20
        )

    assert result["reason"] == "RECHECK_REQUIRED"
    store.append.assert_not_called()
    recover.assert_not_called()


@pytest.mark.parametrize("phase", ["lookup", "submit", "lookup-error", "recover", None])
@pytest.mark.parametrize("concurrent_tick", [False, True], ids=["new-disposition", "new-tick"])
def test_frozen_intent_rechecks_before_submit_and_after_reply(
    phase: str | None, concurrent_tick: bool
) -> None:
    scheduler, store = setup()
    command = {"trigger_ref": {"object_id": "test-trigger"}}
    budget = ExecutionPolicy(1, 60, 15, 0)
    deadline = AT + timedelta(hours=1)
    tick = {
        "kind": "TICK",
        "event_id": 20,
        "logical_date": None,
        "payload": {"tick_at": AT.isoformat()},
    }
    events = [
        tick,
        {
            "kind": "INTENT",
            "event_id": 21,
            "logical_date": OPEN,
            "payload": {
                "command": command,
                "budget": asdict(budget),
                "admit_before": deadline.isoformat(),
            },
        },
    ]
    store.events.return_value = events

    def advance_schedule() -> None:
        events.append(
            {**tick, "event_id": 22}
            if concurrent_tick
            else {
                "kind": "DISPOSITION",
                "event_id": 22,
                "logical_date": OPEN,
                "payload": {"status": "WAITING", "run_id": "existing-run"},
            }
        )

    def lookup(*args: object) -> IntakeLookup:
        if phase in {"lookup", "lookup-error"}:
            advance_schedule()
        if phase == "lookup-error":
            raise OSError("evidence temporarily unavailable")
        return IntakeLookup(None, AT)

    def submit(*args: object, **kwargs: object) -> str:
        if phase == "submit":
            advance_schedule()
        return "existing-run"

    def recover_run(*args: object) -> dict[str, object]:
        if phase == "recover":
            advance_schedule()
        return {
            "decision_workflow": None,
            "workflow": {"state": "WAITING"},
            "business_completed": False,
        }

    period = ScheduledPeriod("due", OPEN, "OPEN", AT, deadline, deadline)
    with (
        patch.object(scheduler, "_verify_item", return_value=("test-trigger", deadline)),
        patch.object(scheduler.main, "lookup", side_effect=lookup),
        patch.object(scheduler.main, "submit", side_effect=submit) as submit_call,
        patch.object(
            scheduler.main,
            "recover_scheduled",
            side_effect=recover_run,
        ) as recover,
    ):
        result = scheduler._process(definition(), period, AT, None, budget, 1, None, 20)

    if phase in {"lookup", "lookup-error"}:
        submit_call.assert_not_called()
    else:
        submit_call.assert_called_once_with(command, budget, admit_before=deadline)
    if phase in {None, "recover"}:
        recover.assert_called_once_with("existing-run", command, budget, 1)
    else:
        recover.assert_not_called()
    if phase is None:
        assert result["status"] == "WAITING"
    else:
        store.append.assert_not_called()
        assert result["reason"] == "RECHECK_REQUIRED"


@pytest.mark.parametrize("policy", ["SKIP", "RECONCILE"])
@pytest.mark.parametrize("changed", [None, "disposition", "intent"])
def test_absence_receipt_rechecks_observation_before_append(
    policy: str, changed: str | None
) -> None:
    scheduler, store = setup()
    command = {"trigger_ref": {"object_id": "test-trigger"}}
    budget = ExecutionPolicy(1, 60, 15, 0)
    initial = [
        {
            "kind": "TICK",
            "event_id": 20,
            "logical_date": None,
            "payload": {"tick_at": AT.isoformat()},
        },
        {
            "kind": "INTENT",
            "event_id": 21,
            "logical_date": OPEN,
            "payload": {"command": command, "budget": asdict(budget)},
        },
    ]
    current = list(initial)
    if changed == "disposition":
        current.append(
            {
                "kind": "DISPOSITION",
                "event_id": 22,
                "logical_date": OPEN,
                "payload": {"status": "WAITING", "run_id": "existing-run"},
            }
        )
    elif changed == "intent":
        current.append({**initial[1], "event_id": 22})
    store.events.side_effect = [initial, current]
    period = ScheduledPeriod("missed", OPEN, "OPEN", AT, AT, AT + timedelta(hours=1))
    with (
        patch.object(scheduler, "_verify_item", return_value=("test-trigger", AT)),
        patch.object(scheduler.main, "lookup", return_value=IntakeLookup(None, AT)),
    ):
        result = scheduler._process(
            definition(catch_up_policy=policy), period, AT, None, budget, 1, None, 20
        )
    if changed is None:
        assert result["reason"] == "ABSENT_AFTER_WINDOW"
        receipt, disposition = store.append.call_args_list
        assert receipt.args[0] is disposition.args[0]
        assert receipt.args[2:4] == (
            "RECEIPT",
            {"status": "ABSENT_AT_CHECK", "intent_event_id": 21, "checked_at": AT.isoformat()},
        )
        assert disposition.args[2] == "DISPOSITION"
    else:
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
