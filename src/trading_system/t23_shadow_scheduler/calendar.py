"""Authoritative exchange-calendar planning for T23 without weekday inference."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from trading_system.de.market_feed.calendar_adapter import OfficialCalendarAdapter
from trading_system.t23_shadow_scheduler.contracts import T23DuePlan, T23ScheduleSpec

CalendarStatus = Literal["OPEN", "CLOSED"]
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _shanghai_time(value: datetime) -> datetime:
    if value.utcoffset() is None:
        return value.replace(tzinfo=SHANGHAI_TZ)
    return value.astimezone(SHANGHAI_TZ)


def _due_time(spec: T23ScheduleSpec, on_date: date) -> datetime:
    hour_text, minute_text = spec.local_due_time.split(":")
    return datetime.combine(
        on_date,
        time(hour=int(hour_text), minute=int(minute_text)),
        tzinfo=SHANGHAI_TZ,
    )


def compute_due_plan(
    spec: T23ScheduleSpec,
    *,
    now: datetime,
    calendar_days: Mapping[date, CalendarStatus],
    settled_dates: set[date],
) -> T23DuePlan:
    """Compute one deterministic due plan using only supplied exchange-calendar facts."""

    as_of = _shanghai_time(now)
    today = as_of.date()
    due_at = _due_time(spec, today)
    raw_today_status = calendar_days.get(today)
    today_status: Literal["OPEN", "CLOSED", "UNKNOWN"] = (
        raw_today_status if raw_today_status in {"OPEN", "CLOSED"} else "UNKNOWN"
    )

    window_start = today - timedelta(days=spec.catch_up_days)
    latest_settled = max(settled_dates) if settled_dates else None
    pending_catchup = tuple(
        sorted(
            day
            for day, status in calendar_days.items()
            if window_start <= day < today
            and status == "OPEN"
            and day not in settled_dates
            and not (
                spec.catch_up_policy == "RUN_LATEST"
                and latest_settled is not None
                and day < latest_settled
            )
        )
    )

    if today_status == "UNKNOWN":
        next_open = next(
            (day for day in sorted(calendar_days) if day > today and calendar_days[day] == "OPEN"),
            None,
        )
        return T23DuePlan(
            as_of=as_of,
            today=today,
            today_calendar_status="UNKNOWN",
            today_due_at=due_at,
            is_due_today=False,
            pending_catchup_dates=pending_catchup,
            target_dates_to_run=(),
            next_open_date=next_open,
            next_due_at=_due_time(spec, next_open) if next_open is not None else None,
            reason=(
                "Authoritative exchange calendar is unavailable for today; "
                "refusing weekday inference and skipping execution"
            ),
        )

    is_due_today = today_status == "OPEN" and today not in settled_dates and as_of >= due_at

    if spec.catch_up_policy == "RUN_LATEST":
        if is_due_today:
            targets: tuple[date, ...] = (today,)
            reason = "Today is an unsettled open trading day and is due"
        elif pending_catchup:
            targets = (pending_catchup[-1],)
            reason = "Run the latest unsettled catch-up trading day"
        else:
            targets = ()
            reason = "No unsettled due trading day is currently actionable"
    elif spec.catch_up_policy == "RUN_ALL":
        targets = (*pending_catchup, today) if is_due_today else pending_catchup
        reason = (
            "Run every unsettled catch-up trading day in ascending order"
            if targets
            else "No unsettled due trading day is currently actionable"
        )
    elif spec.catch_up_policy == "SKIP":
        targets = (today,) if is_due_today else ()
        reason = (
            "Run today only and intentionally skip missed historical trading days"
            if targets
            else "Today is not due; historical missed days are skipped by policy"
        )
    elif pending_catchup:
        targets = ()
        reason = (
            "Manual reconciliation is required before running because unsettled "
            "historical open trading days exist"
        )
    else:
        targets = (today,) if is_due_today else ()
        reason = (
            "No historical gap requires reconciliation; today may run"
            if targets
            else "No unsettled due trading day is currently actionable"
        )

    next_open = next(
        (day for day in sorted(calendar_days) if day > today and calendar_days[day] == "OPEN"),
        None,
    )
    return T23DuePlan(
        as_of=as_of,
        today=today,
        today_calendar_status=today_status,
        today_due_at=due_at,
        is_due_today=is_due_today,
        pending_catchup_dates=pending_catchup,
        target_dates_to_run=targets,
        next_open_date=next_open,
        next_due_at=_due_time(spec, next_open) if next_open is not None else None,
        reason=reason,
    )


def fetch_exchange_calendar(
    start_date: date,
    end_date: date,
    *,
    adapter: OfficialCalendarAdapter | None = None,
) -> tuple[dict[date, CalendarStatus], str]:
    """Fetch a complete authoritative calendar or return an explicit unavailable result."""

    calendar_adapter = adapter if adapter is not None else OfficialCalendarAdapter()
    try:
        calendar, _raw = calendar_adapter.fetch_calendar(start_date, end_date)
    except Exception:
        return {}, "UNAVAILABLE"
    days: dict[date, CalendarStatus] = {}
    for item in calendar.days:
        if item.status in {"OPEN", "CLOSED"}:
            days[item.day] = item.status
    current = start_date
    while current <= end_date:
        if current not in days:
            return {}, "UNAVAILABLE"
        current += timedelta(days=1)
    return days, str(calendar_adapter.provider)
