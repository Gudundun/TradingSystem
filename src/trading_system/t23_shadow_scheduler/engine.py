"""T23 automated production shadow scheduler with injectable external dependencies."""

from __future__ import annotations

import inspect
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from trading_system.de.market_feed.tencent_adapter import TencentQuoteAdapter
from trading_system.t23_shadow_scheduler.calendar import (
    CalendarStatus,
    compute_due_plan,
    fetch_exchange_calendar,
)
from trading_system.t23_shadow_scheduler.contracts import (
    CatchUpPolicy,
    ScheduleState,
    T19PrerequisiteProof,
    T23HealthCheckItem,
    T23Maturity,
    T23Mode,
    T23PrerequisiteError,
    T23ScheduleSpec,
    T23ShadowRunRecord,
    T23StateEvent,
    T23StatusSnapshot,
    T23SymbolObservation,
    TriggerSource,
)
from trading_system.t23_shadow_scheduler.store import (
    T23ScheduleStore,
    compute_run_receipt_sha256,
)

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_ZERO_SHA256 = "0" * 64
_REEVALUATION_CHANGE_PCT = 5.0
_ANNOUNCEMENT_LOOKBACK_DAYS = 3

CalendarFetcher = Callable[
    [date, date],
    tuple[Mapping[date, CalendarStatus], str],
]
QuoteFetcher = Callable[[tuple[str, ...]], object]
AnnouncementFetcher = Callable[[str], object]
HealthChecker = Callable[[], object]
Clock = Callable[[], datetime]


@dataclass(frozen=True)
class _QuoteValues:
    last_price: float | None
    pre_close: float | None
    change_pct: float | None
    quote_at: str | None


@dataclass(frozen=True)
class _Announcement:
    published: date
    title: str


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _shanghai_time(value: datetime) -> datetime:
    if value.utcoffset() is None:
        return value.replace(tzinfo=SHANGHAI_TZ)
    return value.astimezone(SHANGHAI_TZ)


def _default_quote_fetcher(symbols: tuple[str, ...]) -> dict[str, dict[str, object]]:
    adapter = TencentQuoteAdapter()
    snapshots, _raw = adapter.fetch_snapshots(symbols)
    return {
        snapshot.symbol: {
            "last_price": snapshot.last_price,
            "pre_close": snapshot.pre_close,
            "quote_at": snapshot.quote_at,
        }
        for snapshot in snapshots
    }


def _default_announcement_fetcher(_symbol: str) -> None:
    """Return an honest unavailable result until an authoritative provider is injected."""

    return None


def _finite_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        decimal_value = Decimal(str(value))
    except InvalidOperation, ValueError:
        return None
    if not decimal_value.is_finite():
        return None
    result = float(decimal_value)
    return result if math.isfinite(result) else None


def _object_field(value: object, name: str) -> object:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _quote_values(value: object | None) -> _QuoteValues:
    if value is None:
        return _QuoteValues(None, None, None, None)
    last_price = _finite_float(_object_field(value, "last_price"))
    pre_close = _finite_float(_object_field(value, "pre_close"))
    change_pct = _finite_float(_object_field(value, "change_pct"))
    if change_pct is None and last_price is not None and pre_close not in {None, 0.0}:
        assert pre_close is not None
        change_pct = (last_price - pre_close) / pre_close * 100.0
    raw_quote_at = _object_field(value, "quote_at")
    if isinstance(raw_quote_at, datetime):
        quote_at = _shanghai_time(raw_quote_at).isoformat()
    elif raw_quote_at is None:
        quote_at = None
    else:
        quote_at = str(raw_quote_at)
    return _QuoteValues(last_price, pre_close, change_pct, quote_at)


def _quote_values_by_symbol(payload: object) -> dict[str, _QuoteValues]:
    if isinstance(payload, Mapping):
        return {str(symbol): _quote_values(value) for symbol, value in payload.items()}
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes, bytearray)):
        result: dict[str, _QuoteValues] = {}
        for item in payload:
            symbol = _object_field(item, "symbol")
            if symbol is not None:
                result[str(symbol)] = _quote_values(item)
        return result
    return {}


def _announcement_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return _shanghai_time(value).date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _announcement_items(payload: object) -> tuple[list[_Announcement], bool]:
    if payload is None:
        return [], False
    raw_items: object = payload
    if isinstance(payload, Mapping) and "items" in payload:
        raw_items = payload.get("items")
    if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes, bytearray)):
        return [], False
    items: list[_Announcement] = []
    for raw in raw_items:
        title_value = _object_field(raw, "title")
        date_value: object = None
        for key in ("published_at", "date", "announcement_date", "pub_date"):
            date_value = _object_field(raw, key)
            if date_value is not None:
                break
        published = _announcement_date(date_value)
        if published is not None and isinstance(title_value, str) and title_value.strip():
            items.append(_Announcement(published=published, title=title_value.strip()))
    items.sort(key=lambda item: (item.published, item.title), reverse=True)
    return items, True


def _external_health_items(payload: object) -> list[T23HealthCheckItem]:
    if payload is None:
        return []
    if isinstance(payload, bool):
        return [
            T23HealthCheckItem(
                name="external_health_checker",
                status="PASS" if payload else "FAIL",
                detail="Injected external health checker reported its result",
            )
        ]
    if isinstance(payload, T23HealthCheckItem):
        return [payload]
    if isinstance(payload, Mapping):
        if "name" in payload and "status" in payload:
            return [T23HealthCheckItem.model_validate(dict(payload))]
        items: list[T23HealthCheckItem] = []
        for name, raw in payload.items():
            if isinstance(raw, bool):
                status: Literal["PASS", "WARN", "FAIL"] = "PASS" if raw else "FAIL"
                detail = "Injected external health checker reported its result"
            elif isinstance(raw, Mapping):
                raw_status = str(raw.get("status", "FAIL"))
                status = (
                    cast(Literal["PASS", "WARN", "FAIL"], raw_status)
                    if raw_status in {"PASS", "WARN", "FAIL"}
                    else "FAIL"
                )
                detail = str(raw.get("detail", "Injected external health result"))
            else:
                status = "FAIL"
                detail = f"Unsupported external health result: {type(raw).__name__}"
            items.append(T23HealthCheckItem(name=f"external:{name}", status=status, detail=detail))
        return items
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes, bytearray)):
        items = []
        for item in payload:
            items.extend(_external_health_items(item))
        return items
    return [
        T23HealthCheckItem(
            name="external_health_checker",
            status="FAIL",
            detail=f"Unsupported external health result: {type(payload).__name__}",
        )
    ]


class T23ShadowSchedulerEngine:
    """Register, gate, tick, and report automated T23 PROD+SHADOW runs."""

    def __init__(
        self,
        store: T23ScheduleStore,
        *,
        calendar_fetcher: CalendarFetcher = fetch_exchange_calendar,
        quote_fetcher: QuoteFetcher = _default_quote_fetcher,
        announcement_fetcher: AnnouncementFetcher = _default_announcement_fetcher,
        health_checker: HealthChecker | None = None,
        clock: Clock = _utc_now,
    ) -> None:
        self.store = store
        self._calendar_fetcher = calendar_fetcher
        self._quote_fetcher = quote_fetcher
        self._announcement_fetcher = announcement_fetcher
        self._health_checker = health_checker
        self._clock = clock

    def _now(self) -> datetime:
        return _shanghai_time(self._clock())

    def verify_t19_prerequisite(self) -> T19PrerequisiteProof:
        try:
            proof = self.store.find_t19_prerequisite()
        except Exception as exc:
            raise T23PrerequisiteError(
                f"T19 prerequisite verification failed: {type(exc).__name__}"
            ) from None
        if proof is None:
            raise T23PrerequisiteError(
                "T23 requires a real T19 PROD+SHADOW record with status "
                "PROD_SHADOW_MANUAL_PASSED, all four approved gates, and a final receipt"
            )
        return proof

    def _verify_schedule_prerequisite(self, spec: T23ScheduleSpec) -> T19PrerequisiteProof:
        finder = self.store.find_t19_prerequisite
        signature = inspect.signature(finder)
        supports_filter = "run_id" in signature.parameters or any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in signature.parameters.values()
        )
        try:
            proof = (
                finder(
                    run_id=spec.prerequisite_t19_run_id,
                    receipt_sha256=spec.prerequisite_t19_receipt_sha256,
                )
                if supports_filter
                else finder()
            )
        except Exception as exc:
            raise T23PrerequisiteError(
                f"T19 prerequisite verification failed: {type(exc).__name__}"
            ) from None
        if proof is None:
            raise T23PrerequisiteError(
                "Schedule references T19 proof that no longer exists or is not valid"
            )
        if (
            proof.run_id != spec.prerequisite_t19_run_id
            or proof.final_receipt_sha256 != spec.prerequisite_t19_receipt_sha256
        ):
            raise T23PrerequisiteError(
                "Schedule T19 prerequisite identity does not match the verified proof"
            )
        return proof

    def register_schedule(
        self,
        *,
        symbols: Sequence[str] | str = ("002594.SZ",),
        local_due_time: str = "15:30",
        catch_up_days: int = 7,
        catch_up_policy: CatchUpPolicy = "RUN_LATEST",
        operator: str = "tanghulu",
        notes: str = "",
        environment: Literal["PROD", "TEST"] = "PROD",
        schedule_id: str | None = None,
        on_time_seconds: int = 3600,
    ) -> T23ScheduleSpec:
        proof = self.verify_t19_prerequisite()
        symbol_tuple = (symbols,) if isinstance(symbols, str) else tuple(symbols)
        now = self._now()
        spec = T23ScheduleSpec(
            schedule_id=schedule_id or f"t23-{uuid4().hex}",
            version=1,
            created_at=now,
            mode=T23Mode(environment=environment),
            symbols=symbol_tuple,
            local_due_time=local_due_time,
            on_time_seconds=on_time_seconds,
            catch_up_days=catch_up_days,
            catch_up_policy=catch_up_policy,
            prerequisite_t19_run_id=proof.run_id,
            prerequisite_t19_receipt_sha256=proof.final_receipt_sha256,
            notes=notes,
        )
        self.store.create_schedule(spec)
        reason = f"Schedule registered: {notes}" if notes else "Schedule registered"
        self.store.append_state_event(
            T23StateEvent(
                event_id=f"evt-{uuid4().hex}",
                schedule_id=spec.schedule_id,
                state="ACTIVE",
                operator=operator,
                reason=reason,
                recorded_at=now,
            )
        )
        return spec

    def set_schedule_state(
        self,
        schedule_id: str,
        state: ScheduleState,
        *,
        operator: str,
        reason: str,
    ) -> T23StateEvent:
        if self.store.get_schedule(schedule_id) is None:
            raise KeyError(f"Unknown T23 schedule: {schedule_id}")
        event = T23StateEvent(
            event_id=f"evt-{uuid4().hex}",
            schedule_id=schedule_id,
            state=state,
            operator=operator,
            reason=reason,
            recorded_at=self._now(),
        )
        self.store.append_state_event(event)
        return event

    def _resolve_schedule(self, schedule_id: str | None) -> T23ScheduleSpec | None:
        return (
            self.store.get_schedule(schedule_id)
            if schedule_id is not None
            else self.store.get_latest_schedule()
        )

    def _calendar_window(
        self,
        spec: T23ScheduleSpec,
        today: date,
    ) -> tuple[dict[date, CalendarStatus], str]:
        start = today - timedelta(days=spec.catch_up_days)
        lookahead_end = today + timedelta(days=14)
        year_end = date(today.year, 12, 31)
        candidates: list[date] = [lookahead_end]
        if lookahead_end > year_end > today:
            candidates.append(year_end)
        candidates.append(today)
        for end in candidates:
            try:
                calendar_days, provider = self._calendar_fetcher(start, end)
            except Exception:
                continue
            if calendar_days:
                return dict(calendar_days), str(provider)
        return {}, "UNAVAILABLE"

    def _current_state(self, schedule_id: str) -> ScheduleState | None:
        events = self.store.list_state_events(schedule_id)
        return events[-1].state if events else None

    def _run_health_checks(
        self,
        spec: T23ScheduleSpec,
        *,
        check_prerequisite: bool = True,
    ) -> list[T23HealthCheckItem]:
        mode = spec.mode
        mode_locked = (
            mode.portfolio_mode == "SHADOW"
            and mode.execution_mode == "SHADOW"
            and mode.broker_connected is False
            and mode.auto_order_execution is False
            and mode.human_approval_required_for_action is True
        )
        checks = [
            T23HealthCheckItem(
                name="shadow_mode_and_no_broker",
                status="PASS" if mode_locked else "FAIL",
                detail=(
                    "SHADOW-only mode is locked; broker and automatic orders remain disabled"
                    if mode_locked
                    else "T23 safety mode guard failed"
                ),
            )
        ]
        if check_prerequisite:
            try:
                self._verify_schedule_prerequisite(spec)
            except T23PrerequisiteError as exc:
                checks.append(
                    T23HealthCheckItem(
                        name="t19_prerequisite",
                        status="FAIL",
                        detail=str(exc),
                    )
                )
            else:
                checks.append(
                    T23HealthCheckItem(
                        name="t19_prerequisite",
                        status="PASS",
                        detail="The referenced T19 passed snapshot remains valid",
                    )
                )
        try:
            readable = self.store.get_schedule(spec.schedule_id) is not None
        except Exception as exc:
            readable = False
            detail = f"Schedule store read failed: {type(exc).__name__}"
        else:
            detail = (
                "Schedule store is readable" if readable else "Schedule disappeared from the store"
            )
        checks.append(
            T23HealthCheckItem(
                name="schedule_store_readable",
                status="PASS" if readable else "FAIL",
                detail=detail,
            )
        )
        if self._health_checker is not None:
            try:
                external_payload = self._health_checker()
            except Exception as exc:
                checks.append(
                    T23HealthCheckItem(
                        name="external_health_checker",
                        status="FAIL",
                        detail=f"External health checker failed: {type(exc).__name__}",
                    )
                )
            else:
                checks.extend(_external_health_items(external_payload))
        return checks

    def _previous_announcement_titles(
        self,
        schedule_id: str,
    ) -> dict[str, str | None]:
        previous: dict[str, str | None] = {}
        for record in self.store.list_runs(schedule_id):
            for observation in record.observations:
                if observation.symbol not in previous:
                    previous[observation.symbol] = observation.latest_announcement_title
        return previous

    def _observe_symbols(
        self,
        spec: T23ScheduleSpec,
        *,
        observation_date: date,
        previous_titles: Mapping[str, str | None],
    ) -> tuple[T23SymbolObservation, ...]:
        try:
            raw_quote_payload = self._quote_fetcher(spec.symbols)
        except Exception:
            quotes: dict[str, _QuoteValues] = {}
        else:
            quotes = _quote_values_by_symbol(raw_quote_payload)

        observations: list[T23SymbolObservation] = []
        recent_start = observation_date - timedelta(days=_ANNOUNCEMENT_LOOKBACK_DAYS)
        for symbol in spec.symbols:
            quote = quotes.get(symbol, _QuoteValues(None, None, None, None))
            quote_status: Literal["OK", "UNAVAILABLE"] = (
                "OK" if quote.last_price is not None else "UNAVAILABLE"
            )
            try:
                raw_announcements = self._announcement_fetcher(symbol)
            except Exception:
                announcements_checked = False
                announcements: list[_Announcement] = []
            else:
                announcements, announcements_checked = _announcement_items(raw_announcements)
            recent = [
                item for item in announcements if recent_start <= item.published <= observation_date
            ]
            latest = announcements[0] if announcements else None
            previous_title = previous_titles.get(symbol)
            reasons: list[str] = []
            if quote.change_pct is not None and abs(quote.change_pct) >= _REEVALUATION_CHANGE_PCT:
                reasons.append(
                    f"absolute_change_pct={abs(quote.change_pct):.2f} >= "
                    f"{_REEVALUATION_CHANGE_PCT:.2f}"
                )
            if recent:
                reasons.append(f"announcement_within_{_ANNOUNCEMENT_LOOKBACK_DAYS}_days")
            if latest is not None and symbol in previous_titles and latest.title != previous_title:
                reasons.append("new_announcement_title_since_previous_run")
            observations.append(
                T23SymbolObservation(
                    symbol=symbol,
                    quote_status=quote_status,
                    last_price=quote.last_price,
                    pre_close=quote.pre_close,
                    change_pct=quote.change_pct,
                    quote_at=quote.quote_at,
                    announcements_checked=announcements_checked,
                    recent_announcements_count=len(recent),
                    latest_announcement_title=latest.title if latest else None,
                    latest_announcement_date=(latest.published.isoformat() if latest else None),
                    reevaluation_suggested=bool(reasons),
                    reevaluation_reasons=tuple(reasons),
                )
            )
        return tuple(observations)

    def _inspect(
        self,
        spec: T23ScheduleSpec,
        *,
        logical_date: date,
        timing: Literal["ON_TIME", "CATCH_UP", "MANUAL"],
        trigger_source: TriggerSource,
        calendar_status: Literal["OPEN", "CLOSED", "UNKNOWN"],
        calendar_provider: str,
        dry_run: bool,
        notes: str,
    ) -> T23ShadowRunRecord:
        started_at = self._now()
        checks = self._run_health_checks(spec)
        core_failed = any(check.status == "FAIL" for check in checks)
        if core_failed:
            observations: tuple[T23SymbolObservation, ...] = ()
        else:
            observations = self._observe_symbols(
                spec,
                observation_date=started_at.date(),
                previous_titles=self._previous_announcement_titles(spec.schedule_id),
            )

        any_quote_ok = any(item.quote_status == "OK" for item in observations)
        if any(check.status == "FAIL" for check in checks) or (observations and not any_quote_ok):
            outcome: Literal["SUCCEEDED", "SKIPPED", "DEGRADED", "FAILED"] = "FAILED"
        elif (
            any(check.status == "WARN" for check in checks)
            or calendar_status == "UNKNOWN"
            or any(item.quote_status == "UNAVAILABLE" for item in observations)
        ):
            outcome = "DEGRADED"
        else:
            outcome = "SUCCEEDED"

        health_ok = not any(check.status == "FAIL" for check in checks)
        reevaluation_required = any(
            observation.reevaluation_suggested for observation in observations
        )
        summary_parts = [
            f"{observation.symbol}: {', '.join(observation.reevaluation_reasons)}"
            for observation in observations
            if observation.reevaluation_suggested
        ]
        reevaluation_summary = (
            "; ".join(summary_parts) if summary_parts else "No T23 reevaluation trigger detected"
        )
        finished_at = self._now()
        base_record = T23ShadowRunRecord(
            run_id=f"t23run-{uuid4().hex}",
            schedule_id=spec.schedule_id,
            logical_date=logical_date,
            timing=timing,
            trigger_source=trigger_source,
            started_at=started_at,
            finished_at=finished_at,
            mode=spec.mode,
            calendar_status=calendar_status,
            calendar_provider=calendar_provider,
            health_ok=health_ok,
            health_checks=tuple(checks),
            observations=observations,
            reevaluation_required=reevaluation_required,
            reevaluation_summary=reevaluation_summary,
            outcome=outcome,
            dry_run=dry_run,
            receipt_sha256=_ZERO_SHA256,
            notes=notes,
        )
        receipt = compute_run_receipt_sha256(base_record)
        record = base_record.model_copy(update={"receipt_sha256": receipt})
        if not dry_run:
            self.store.append_run(record)
        return record

    def _paused_record(
        self,
        spec: T23ScheduleSpec,
        *,
        now: datetime,
        trigger_source: TriggerSource,
        dry_run: bool,
        notes: str,
    ) -> T23ShadowRunRecord:
        checks = self._run_health_checks(spec)
        checks.append(
            T23HealthCheckItem(
                name="schedule_state",
                status="PASS",
                detail="Schedule is PAUSED; symbol inspection was skipped",
            )
        )
        base_record = T23ShadowRunRecord(
            run_id=f"t23run-{uuid4().hex}",
            schedule_id=spec.schedule_id,
            logical_date=now.date(),
            timing="SKIPPED_PAUSED",
            trigger_source=trigger_source,
            started_at=now,
            finished_at=now,
            mode=spec.mode,
            calendar_status="UNKNOWN",
            calendar_provider="NOT_CHECKED",
            health_ok=not any(check.status == "FAIL" for check in checks),
            health_checks=tuple(checks),
            observations=(),
            reevaluation_required=False,
            reevaluation_summary="Skipped because the T23 schedule is paused",
            outcome="SKIPPED",
            dry_run=dry_run,
            receipt_sha256=_ZERO_SHA256,
            notes=notes,
        )
        receipt = compute_run_receipt_sha256(base_record)
        record = base_record.model_copy(update={"receipt_sha256": receipt})
        if not dry_run:
            self.store.append_run(record)
        return record

    def tick(
        self,
        schedule_id: str | None = None,
        *,
        trigger_source: TriggerSource = "MANUAL_TICK",
        force_manual: bool = False,
        dry_run: bool = False,
        now: datetime | None = None,
        notes: str = "",
    ) -> list[T23ShadowRunRecord]:
        spec = self._resolve_schedule(schedule_id)
        if spec is None:
            self.verify_t19_prerequisite()
            if schedule_id is not None:
                raise KeyError(f"Unknown T23 schedule: {schedule_id}")
            raise ValueError("No T23 schedule is registered")
        self._verify_schedule_prerequisite(spec)
        current_time = _shanghai_time(now) if now is not None else self._now()
        current_state = self._current_state(spec.schedule_id) or "ACTIVE"
        if current_state == "PAUSED" and not force_manual:
            return [
                self._paused_record(
                    spec,
                    now=current_time,
                    trigger_source=trigger_source,
                    dry_run=dry_run,
                    notes=notes,
                )
            ]

        calendar_days, provider = self._calendar_window(spec, current_time.date())
        if force_manual:
            status = calendar_days.get(current_time.date())
            calendar_status: Literal["OPEN", "CLOSED", "UNKNOWN"] = (
                status if status in {"OPEN", "CLOSED"} else "UNKNOWN"
            )
            return [
                self._inspect(
                    spec,
                    logical_date=current_time.date(),
                    timing="MANUAL",
                    trigger_source=trigger_source,
                    calendar_status=calendar_status,
                    calendar_provider=provider,
                    dry_run=dry_run,
                    notes=notes,
                )
            ]

        plan = compute_due_plan(
            spec,
            now=current_time,
            calendar_days=calendar_days,
            settled_dates=self.store.settled_dates(spec.schedule_id),
        )
        records: list[T23ShadowRunRecord] = []
        for target_date in plan.target_dates_to_run:
            timing: Literal["ON_TIME", "CATCH_UP"] = (
                "ON_TIME" if target_date == current_time.date() else "CATCH_UP"
            )
            target_status = calendar_days.get(target_date)
            calendar_status = target_status if target_status in {"OPEN", "CLOSED"} else "UNKNOWN"
            records.append(
                self._inspect(
                    spec,
                    logical_date=target_date,
                    timing=timing,
                    trigger_source=trigger_source,
                    calendar_status=calendar_status,
                    calendar_provider=provider,
                    dry_run=dry_run,
                    notes=notes,
                )
            )
        return records

    def _is_prod_shadow(self, record: T23ShadowRunRecord) -> bool:
        return (
            record.mode.environment == "PROD"
            and record.mode.portfolio_mode == "SHADOW"
            and record.mode.execution_mode == "SHADOW"
            and record.mode.broker_connected is False
            and record.mode.auto_order_execution is False
            and record.mode.human_approval_required_for_action is True
        )

    def status(
        self,
        schedule_id: str | None = None,
        *,
        now: datetime | None = None,
    ) -> T23StatusSnapshot:
        schedule = self._resolve_schedule(schedule_id)
        if schedule_id is not None and schedule is None:
            raise KeyError(f"Unknown T23 schedule: {schedule_id}")
        proof: T19PrerequisiteProof | None = None
        prerequisite_error: str | None = None
        try:
            proof = (
                self._verify_schedule_prerequisite(schedule)
                if schedule is not None
                else self.verify_t19_prerequisite()
            )
        except T23PrerequisiteError as exc:
            prerequisite_error = str(exc)

        events = (
            tuple(self.store.list_state_events(schedule.schedule_id))
            if schedule is not None
            else ()
        )
        current_state = events[-1].state if events else None
        stored_runs = self.store.list_runs(schedule.schedule_id if schedule is not None else None)
        succeeded_runs = sum(
            1
            for record in stored_runs
            if not record.dry_run and record.outcome == "SUCCEEDED" and self._is_prod_shadow(record)
        )
        if proof is None:
            maturity: T23Maturity = "BLOCKED_T19_PREREQUISITE"
        elif schedule is not None and succeeded_runs > 0:
            maturity = "PROD_SHADOW_AUTOMATED"
        else:
            maturity = "PROD_SHADOW_MANUAL_READY_FOR_T23"

        due_plan = None
        if schedule is not None and proof is not None:
            current_time = _shanghai_time(now) if now is not None else self._now()
            calendar_days, _provider = self._calendar_window(schedule, current_time.date())
            due_plan = compute_due_plan(
                schedule,
                now=current_time,
                calendar_days=calendar_days,
                settled_dates=self.store.settled_dates(schedule.schedule_id),
            )

        return T23StatusSnapshot(
            maturity=maturity,
            mode=schedule.mode if schedule is not None else T23Mode(),
            prerequisite_verified=proof is not None,
            prerequisite_error=prerequisite_error,
            prerequisite_proof=proof,
            schedule=schedule,
            current_state=current_state,
            state_events=events,
            due_plan=due_plan,
            total_runs=len(stored_runs),
            succeeded_runs=succeeded_runs,
            recent_runs=tuple(stored_runs[:5]),
            latest_health_ok=stored_runs[0].health_ok if stored_runs else None,
            broker_connected=False,
        )
