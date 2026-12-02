"""T21 deterministic periods with no runtime or external resources."""

from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest
from pydantic import ValidationError

from trading_system.de.market_contracts import Session, TradingCalendar
from trading_system.de.verified_contracts import ExactRef
from trading_system.workflow.scheduler import (
    PeriodEvidence,
    ScheduleDefinition,
    ScheduleRuleRef,
    select_admission,
)

OPEN = date(2026, 11, 20)
CLOSED = date(2026, 11, 21)
UNKNOWN = date(2026, 11, 22)


def definition(**changes: object) -> ScheduleDefinition:
    return ScheduleDefinition.model_validate(
        {
            "contract_version": "schedule.definition@1",
            "schedule_id": "test-byd-daily",
            "version": 1,
            "environment": "TEST",
            "portfolio_mode": "SHADOW",
            "portfolio_id": "test-portfolio",
            "instrument": "002594.SZ",
            "calendar_ref": ExactRef(object_id="test-calendar", version="1"),
            "rule_ref": ScheduleRuleRef(
                producer="TEST:portfolio-operator", rule_id="r", version="1", content_hash="a" * 64
            ),
            "venue": "TEST",
            "timezone": "Asia/Shanghai",
            "first_date": OPEN,
            "last_date": UNKNOWN,
            "local_due_time": time(15, 30),
            "on_time_seconds": 60,
            "catch_up_seconds": 3600,
            "catch_up_policy": "RUN_ALL",
            **changes,
        }
    )


@pytest.fixture
def calendar() -> TradingCalendar:
    return TradingCalendar(
        kind="CALENDAR",
        venue="TEST",
        timezone="Asia/Shanghai",
        start=OPEN,
        end=CLOSED,
        sessions=(Session(day=OPEN, status="OPEN"), Session(day=CLOSED, status="CLOSED")),
    )


def test_calendar_has_distinct_closed_and_unknown_days(calendar: TradingCalendar) -> None:
    schedule = definition()
    assert schedule.period(OPEN, calendar).calendar_status == "OPEN"
    assert schedule.period(CLOSED, calendar).calendar_status == "CLOSED"
    assert schedule.period(UNKNOWN, calendar).calendar_status == "UNKNOWN"
    with pytest.raises(ValueError, match="outside"):
        schedule.period(OPEN - timedelta(days=1), calendar)
    with pytest.raises(ValueError, match="venue"):
        schedule.period(OPEN, calendar.model_copy(update={"venue": "OTHER"}))


def test_period_identity_is_stable_and_bound_to_version_date_and_schedule(
    calendar: TradingCalendar,
) -> None:
    schedule = definition()
    original = schedule.period(OPEN, calendar)
    assert original.key == definition().period(OPEN, calendar).key
    assert original.key != schedule.period(CLOSED, calendar).key
    assert original.key != definition(version=2).period(OPEN, calendar).key
    assert original.key != definition(schedule_id="other").period(OPEN, calendar).key
    update = definition(on_time_seconds=30)
    assert update.period(OPEN, calendar).key == original.key
    assert update.content_hash() != schedule.content_hash()


def test_half_open_actual_clock_windows(calendar: TradingCalendar) -> None:
    period = definition().period(OPEN, calendar)
    assert period.due_at == datetime(2026, 11, 20, 7, 30, tzinfo=UTC)
    assert period.timing(period.due_at - timedelta(microseconds=1)) == "NOT_DUE"
    assert period.timing(period.due_at.astimezone(timezone(timedelta(hours=-5)))) == "ON_TIME"
    assert period.timing(period.normal_deadline) == "MISSED"
    assert period.timing(period.catch_up_deadline - timedelta(microseconds=1)) == "MISSED"
    assert period.timing(period.catch_up_deadline) == "EXPIRED"
    with pytest.raises(ValueError, match="timezone-aware"):
        period.timing(period.due_at.replace(tzinfo=None))


@pytest.mark.parametrize(
    "changes",
    [
        {"version": True},
        {"environment": "PROD"},
        {"portfolio_mode": "PAPER"},
        {"first_date": UNKNOWN, "last_date": OPEN},
        {"last_date": OPEN + timedelta(days=3700)},
        {"local_due_time": time(15, 30, tzinfo=UTC)},
        {"local_due_time": time(15, 30, fold=1)},
        {"catch_up_seconds": 60},
        {"on_time_seconds": 86401, "catch_up_seconds": 86402},
    ],
)
def test_invalid_schedule_definition_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        definition(**changes)


def test_run_all_does_not_pass_an_unknown_earlier_period(calendar: TradingCalendar) -> None:
    schedule = definition()
    earlier = schedule.period(OPEN, calendar)
    later = schedule.period(
        CLOSED,
        calendar.model_copy(
            update={
                "sessions": (Session(day=OPEN, status="OPEN"), Session(day=CLOSED, status="OPEN")),
            }
        ),
    )
    actual_at = later.due_at
    assert earlier.timing(actual_at) == "EXPIRED"
    assert later.timing(actual_at) == "ON_TIME"
    ready = PeriodEvidence(later, "ELIGIBLE")
    assert (
        select_admission("RUN_ALL", [ready, PeriodEvidence(earlier, "UNRESOLVED")]).blocked_by
        == earlier
    )
    assert (
        select_admission("RUN_ALL", [ready, PeriodEvidence(earlier, "SETTLED")]).candidate == later
    )


def test_run_latest_does_not_pick_an_older_date_while_newer_is_unproven(
    calendar: TradingCalendar,
) -> None:
    schedule = definition()
    earlier = schedule.period(OPEN, calendar)
    later = schedule.period(UNKNOWN, calendar)
    closed = schedule.period(CLOSED, calendar)
    ready = PeriodEvidence(earlier, "ELIGIBLE")
    assert (
        select_admission("RUN_LATEST", [ready, PeriodEvidence(later, "UNRESOLVED")]).blocked_by
        == later
    )
    assert (
        select_admission("RUN_LATEST", [ready, PeriodEvidence(closed, "SETTLED")]).candidate
        == earlier
    )
    assert select_admission("RUN_LATEST", [PeriodEvidence(closed, "SETTLED")]).candidate is None
    with pytest.raises(ValueError, match="only once"):
        select_admission("RUN_ALL", [ready, ready])
    with pytest.raises(ValueError, match="open trading date"):
        select_admission("RUN_LATEST", [PeriodEvidence(later, "ELIGIBLE")])
