"""Pure T21 schedule definitions, calendar periods and admission ordering."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal, Self
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_system.de.application import ExactRef, TradingCalendar
from trading_system.monitoring.contracts import digest

CatchUpPolicy = Literal["SKIP", "RUN_LATEST", "RUN_ALL", "RECONCILE"]
Timing = Literal["NOT_DUE", "ON_TIME", "MISSED", "EXPIRED"]
AdmissionEvidence = Literal["ELIGIBLE", "SETTLED", "UNRESOLVED"]

_MAX_CALENDAR_DAYS = 3700


class ScheduleRuleRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    producer: Literal["TEST:portfolio-operator"]
    rule_id: str = Field(min_length=1, max_length=100)
    version: str = Field(pattern=r"^[1-9][0-9]*$")
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ScheduleDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    contract_version: Literal["schedule.definition@1"]
    schedule_id: str = Field(min_length=1, max_length=100)
    version: int = Field(gt=0)
    environment: Literal["TEST"]
    portfolio_mode: Literal["SHADOW"]
    portfolio_id: str = Field(min_length=1, max_length=200)
    instrument: Literal["002594.SZ"]
    calendar_ref: ExactRef
    rule_ref: ScheduleRuleRef
    venue: str = Field(min_length=1)
    timezone: Literal["Asia/Shanghai"]
    first_date: date
    last_date: date
    local_due_time: time
    on_time_seconds: int = Field(gt=0, le=86_400)
    catch_up_seconds: int = Field(gt=0, le=_MAX_CALENDAR_DAYS * 86_400)
    catch_up_policy: CatchUpPolicy

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if not 0 <= (self.last_date - self.first_date).days < _MAX_CALENDAR_DAYS:
            raise ValueError("Schedule date range must be finite and ordered")
        if self.local_due_time.tzinfo is not None or self.local_due_time.fold:
            raise ValueError("Schedule requires an unambiguous venue-local time")
        if self.on_time_seconds >= self.catch_up_seconds:
            raise ValueError("Catch-up deadline must follow the normal deadline")
        return self

    def content_hash(self) -> str:
        return digest(self.model_dump(mode="json"))

    def due_at(self, day: date) -> datetime:
        if not self.first_date <= day <= self.last_date:
            raise ValueError("Date outside the schedule definition")
        return datetime.combine(day, self.local_due_time, ZoneInfo(self.timezone)).astimezone(UTC)

    def period(self, day: date, calendar: TradingCalendar) -> ScheduledPeriod:
        """Classify a day after the caller has resolved the exact calendar ref."""
        if (calendar.venue, calendar.timezone) != (self.venue, self.timezone):
            raise ValueError("Schedule calendar venue or time zone mismatch")
        due_at = self.due_at(day)
        status = (
            calendar.session(day).status if calendar.start <= day <= calendar.end else "UNKNOWN"
        )
        identity = digest(["schedule.period@1", self.schedule_id, self.version, day.isoformat()])
        return ScheduledPeriod(
            identity,
            day,
            status,
            due_at,
            due_at + timedelta(seconds=self.on_time_seconds),
            due_at + timedelta(seconds=self.catch_up_seconds),
        )


@dataclass(frozen=True)
class ScheduledPeriod:
    key: str
    day: date
    calendar_status: Literal["OPEN", "CLOSED", "UNKNOWN"]
    due_at: datetime
    normal_deadline: datetime
    catch_up_deadline: datetime

    def timing(self, actual_at: datetime) -> Timing:
        if actual_at.utcoffset() is None:
            raise ValueError("Schedule time must be timezone-aware")
        actual = actual_at.astimezone(UTC)
        if actual < self.due_at:
            return "NOT_DUE"
        if actual < self.normal_deadline:
            return "ON_TIME"
        if actual < self.catch_up_deadline:
            return "MISSED"
        return "EXPIRED"


@dataclass(frozen=True)
class PeriodEvidence:
    """A period and the caller's verified disposition for the current scan."""

    period: ScheduledPeriod
    disposition: AdmissionEvidence


@dataclass(frozen=True)
class AdmissionSelection:
    candidate: ScheduledPeriod | None = None
    blocked_by: ScheduledPeriod | None = None


def select_admission(
    policy: Literal["RUN_ALL", "RUN_LATEST"],
    periods: Sequence[PeriodEvidence],
) -> AdmissionSelection:
    """Choose one date from a scan before separately committing the intent.

    RUN_ALL supplies all due dates across windows. RUN_LATEST supplies the
    dates assigned to the active batch, including its unscanned dates.
    """
    if len({item.period.day for item in periods}) != len(periods):
        raise ValueError("Each logical date can appear only once in a schedule scan")
    ordered = sorted(periods, key=lambda item: item.period.day, reverse=policy == "RUN_LATEST")
    for item in ordered:
        if item.disposition == "UNRESOLVED":
            return AdmissionSelection(blocked_by=item.period)
        if item.disposition == "ELIGIBLE":
            if item.period.calendar_status != "OPEN":
                raise ValueError("Admission requires an open trading date")
            return AdmissionSelection(candidate=item.period)
    return AdmissionSelection()
