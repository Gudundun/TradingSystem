"""Main-owned storage for immutable schedule definitions and decisions."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol, cast

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, NoResultFound

from trading_system.de.application import TradingCalendar
from trading_system.monitoring.contracts import MonitoringSpec
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import (
    AdmissionExpired,
    ExecutionPolicy,
    IntakeLookup,
    WorkflowConflict,
)
from trading_system.workflow.scheduler import ScheduleDefinition, ScheduledPeriod


class MarketCalendarReader(Protocol):
    def read_calendar(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class ScheduleMonitoring(Protocol):
    def rule(self, ref: dict[str, str]) -> MonitoringSpec: ...
    def read_schedule_evidence(
        self, transaction: object, ref: dict[str, Any]
    ) -> dict[str, Any]: ...
    def eligible(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class SchedulePortfolio(Protocol):
    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class ScheduledMain(Protocol):
    def lookup(self, command: dict[str, Any], budget: ExecutionPolicy) -> IntakeLookup: ...
    def status(self, run: str) -> dict[str, Any]: ...
    def submit(
        self,
        command: dict[str, Any],
        budget: ExecutionPolicy,
        *,
        admit_before: datetime | None = None,
    ) -> str: ...
    def recover_scheduled(
        self,
        run: str,
        command: dict[str, Any],
        budget: ExecutionPolicy,
        steps: int,
    ) -> dict[str, Any]: ...


_ABSENCE_TERMINAL = frozenset(
    {"EXPIRED", "SKIPPED_POLICY", "SKIPPED_SUPERSEDED", "RECONCILED_NO_ADMISSION"}
)
_FINAL = _ABSENCE_TERMINAL | {"CLOSED", "COMPLETED", "TERMINAL_FAILURE"}


def _by_day(events: list[dict[str, Any]], day: date, kind: str) -> dict[str, Any] | None:
    return next(
        (e for e in reversed(events) if e["logical_date"] == day and e["kind"] == kind),
        None,
    )


def _current_disposition(events: list[dict[str, Any]], day: date) -> str | None:
    event = _by_day(events, day, "DISPOSITION")
    return None if event is None else str(event["payload"]["status"])


def _work_event(events: list[dict[str, Any]], day: date) -> dict[str, Any] | None:
    return next(
        (
            e
            for e in reversed(events)
            if e["logical_date"] == day and e["kind"] in {"INTENT", "CLAIM"}
        ),
        None,
    )


def _publication_refs(result: dict[str, Any]) -> dict[str, Any]:
    refs = {}
    main = result["main"]
    if main is not None:
        refs["monitoring_ref"] = main["monitoring_ref"]
        refs["main_completion_id"] = main["completion_id"]
    decision = result["decision"]
    if decision is not None and result["business_completed"]:
        refs["decision_ref"] = decision["decision_ref"]
    return refs


class ScheduleStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        with engine.connect() as c:
            identity = c.execute(text("SELECT current_database(), current_user")).one()
            if identity != ("ai_investment_test", "ts_test"):
                raise ValueError("Scheduler requires the TEST runtime identity")

    @contextmanager
    def locked(self, schedule_id: str) -> Iterator[Connection]:
        with self.engine.begin() as c:
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 46))"),
                {"id": schedule_id},
            )
            yield c

    @staticmethod
    def now(c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    @staticmethod
    def definitions(c: Connection, schedule_id: str) -> list[tuple[ScheduleDefinition, datetime]]:
        rows = c.execute(
            text("""SELECT * FROM workflow.schedule_definitions
            WHERE schedule_id=:id ORDER BY first_date, version"""),
            {"id": schedule_id},
        ).mappings()
        result = []
        for row in rows:
            definition = ScheduleDefinition.model_validate_json(json.dumps(row["definition"]))
            if (
                definition.content_hash() != row["content_hash"]
                or definition.schedule_id != row["schedule_id"]
                or definition.version != row["version"]
                or definition.first_date != row["first_date"]
                or definition.last_date != row["last_date"]
            ):
                raise WorkflowConflict("Schedule definition integrity mismatch")
            result.append((definition, row["registered_at"].astimezone(UTC)))
        return result

    def register(self, c: Connection, definition: ScheduleDefinition) -> datetime:
        for existing, registered in self.definitions(c, definition.schedule_id):
            if existing.version == definition.version:
                if existing != definition:
                    raise WorkflowConflict("Schedule version content conflict")
                return registered
            if (
                existing.version >= definition.version
                or existing.last_date >= definition.first_date
                or (existing.portfolio_id, existing.instrument, existing.venue)
                != (definition.portfolio_id, definition.instrument, definition.venue)
            ):
                raise WorkflowConflict("Schedule version is not a future segment of this series")
        actual = self.now(c)
        if actual >= definition.due_at(definition.first_date):
            raise ValueError("Schedule registration must precede its first logical time")
        c.execute(
            text("""INSERT INTO workflow.schedule_definitions
            (schedule_id,version,first_date,last_date,definition,content_hash,registered_at)
            VALUES (:id,:version,:first,:last,CAST(:data AS jsonb),:hash,:at)"""),
            {
                "id": definition.schedule_id,
                "version": definition.version,
                "first": definition.first_date,
                "last": definition.last_date,
                "data": definition.model_dump_json(),
                "hash": definition.content_hash(),
                "at": actual,
            },
        )
        return actual

    @staticmethod
    def events(c: Connection, definition: ScheduleDefinition) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in c.execute(
                text("""SELECT * FROM workflow.schedule_events
                WHERE schedule_id=:id AND version=:version ORDER BY event_id"""),
                {"id": definition.schedule_id, "version": definition.version},
            ).mappings()
        ]

    def append(
        self,
        c: Connection,
        definition: ScheduleDefinition,
        kind: str,
        payload: dict[str, Any],
        *,
        day: date | None = None,
        batch_id: int | None = None,
        trigger_id: str | None = None,
    ) -> int:
        event_id = c.scalar(
            text("""INSERT INTO workflow.schedule_events
                (schedule_id,version,logical_date,kind,batch_id,trigger_id,payload,recorded_at)
                VALUES (:id,:version,:day,:kind,:batch_id,:trigger,CAST(:payload AS jsonb),:at)
                ON CONFLICT DO NOTHING RETURNING event_id"""),
            {
                "id": definition.schedule_id,
                "version": definition.version,
                "day": day,
                "kind": kind,
                "batch_id": batch_id,
                "trigger": trigger_id,
                "payload": json.dumps(payload, allow_nan=False),
                "at": self.now(c),
            },
        )
        if event_id is None:
            raise WorkflowConflict("Schedule event identity already assigned")
        return int(event_id)


class Scheduler:
    def __init__(
        self,
        store: ScheduleStore,
        markets: MarketCalendarReader,
        monitoring: ScheduleMonitoring,
        main: ScheduledMain,
        redactor: SecretRedactor,
        portfolio: SchedulePortfolio,
    ) -> None:
        self.store, self.markets, self.monitoring = store, markets, monitoring
        self.main, self.redactor = main, redactor
        self.portfolio = portfolio

    def _calendar(
        self, c: Connection, definition: ScheduleDefinition
    ) -> tuple[TradingCalendar, datetime]:
        ref = definition.calendar_ref.model_dump(mode="json")
        fact = self.markets.read_calendar(c, ref)
        calendar = TradingCalendar.model_validate(fact["calendar"])
        rule = self.monitoring.rule(definition.rule_ref.model_dump())
        if (
            fact["calendar_ref"] != ref
            or calendar.venue != definition.venue
            or calendar.timezone != definition.timezone
            or definition.venue != "SYNTHETIC"
            or rule.portfolio_id != definition.portfolio_id
            or rule.instrument != definition.instrument
        ):
            raise ValueError("Schedule does not bind the exact TEST calendar and Producer rule")
        return calendar, datetime.fromisoformat(fact["system_available_at"])

    def register(self, definition: ScheduleDefinition) -> datetime:
        self._check_text(definition.model_dump(mode="json"))
        with self.store.locked(definition.schedule_id) as c:
            _, available = self._calendar(c, definition)
            genesis = self.portfolio.read(c, {"object_id": definition.portfolio_id, "version": 0})
            if (
                genesis["portfolio_run_id"] != definition.portfolio_id
                or genesis["environment"] != definition.environment
                or genesis["portfolio_mode"] != definition.portfolio_mode
            ):
                raise ValueError("Schedule Portfolio identity mismatch")
            if available > definition.due_at(definition.first_date):
                raise ValueError("Schedule calendar was unavailable at its first due time")
            return self.store.register(c, definition)

    def startup(
        self,
        schedule_id: str,
        items: dict[date, dict[str, Any]],
        budget: ExecutionPolicy,
        *,
        limit: int,
        steps: int,
    ) -> dict[str, Any]:
        if limit < 1 or steps < 1:
            raise ValueError("Positive scheduling and execution limits required")
        with self.store.locked(schedule_id) as c:
            definitions = self.store.definitions(c, schedule_id)
        if not definitions:
            raise ValueError("Schedule is not registered")
        results: list[dict[str, Any]] = []
        remaining = limit
        for index, (definition, _) in enumerate(definitions):
            if not remaining or (
                results
                and results[-1]["pending_dates"]
                and (
                    definition.catch_up_policy == "RUN_ALL"
                    or definitions[index - 1][0].catch_up_policy == "RUN_ALL"
                )
            ):
                break
            result = self.tick(definition, items, budget, limit=remaining, steps=steps)
            results.append(result)
            remaining -= result["processed"]
        return {
            "versions": results,
            "pending_versions": [d.version for d, _ in definitions[len(results) :]],
        }

    def tick(
        self,
        definition: ScheduleDefinition,
        items: dict[date, dict[str, Any]],
        budget: ExecutionPolicy,
        *,
        limit: int,
        steps: int,
    ) -> dict[str, Any]:
        if limit < 1 or steps < 1:
            raise ValueError("Positive scheduling and execution limits required")
        for command in items.values():
            self._check_text(command)
        with self.store.locked(definition.schedule_id) as c:
            registered = next(
                (
                    at
                    for saved, at in self.store.definitions(c, definition.schedule_id)
                    if saved == definition
                ),
                None,
            )
            if registered is None:
                raise ValueError("Exact registered schedule version required")
            calendar, available = self._calendar(c, definition)
            events = self.store.events(c, definition)
            actual = self.store.now(c)
            last = next((e for e in reversed(events) if e["kind"] == "TICK"), None)
            if last is not None and actual < datetime.fromisoformat(last["payload"]["tick_at"]):
                raise ValueError("Schedule database time moved backwards")
            tick_id = self.store.append(c, definition, "TICK", {"tick_at": actual.isoformat()})
        periods = [
            definition.period(definition.first_date + timedelta(days=offset), calendar)
            for offset in range((definition.last_date - definition.first_date).days + 1)
        ]
        due = [
            period
            for period in periods
            if period.due_at <= actual and _current_disposition(events, period.day) not in _FINAL
        ]
        if any(max(registered, available) > period.due_at for period in due):
            raise ValueError("Historical schedule calendar cannot be proven")
        batch = None
        if definition.catch_up_policy == "RUN_LATEST":
            batch, due = self._latest_order(definition, due, actual, tick_id)
        results = []
        for period in due[:limit]:
            result = self._process(
                definition, period, actual, items.get(period.day), budget, steps, batch, tick_id
            )
            results.append(result)
            if definition.catch_up_policy == "RUN_ALL" and result["status"] not in _FINAL:
                break
            if batch is not None and result["status"] in {"BLOCKED", "CONFLICT"}:
                break
        with self.store.locked(definition.schedule_id) as c:
            events = self.store.events(c, definition)
            if batch is not None and self._current_tick(c, events, tick_id):
                self._close_batch(c, definition, events, batch)
        return {
            "schedule_id": definition.schedule_id,
            "version": definition.version,
            "tick_at": actual.isoformat(),
            "dispatch_status": "UNKNOWN",
            "processed": len(results),
            "periods": results,
            "pending_dates": [
                p.day.isoformat()
                for p in periods
                if p.due_at <= actual and _current_disposition(events, p.day) not in _FINAL
            ],
        }

    def _check_text(self, value: dict[str, Any]) -> None:
        json.dumps(value, allow_nan=False)
        if self.redactor.redact(value) != value:
            raise ValueError("Sensitive scheduling content refused")

    def _current_tick(self, c: Connection, events: list[dict[str, Any]], tick_id: int) -> bool:
        last = next((e for e in reversed(events) if e["kind"] == "TICK"), None)
        return bool(
            last is not None
            and last["event_id"] == tick_id
            and self.store.now(c) >= datetime.fromisoformat(last["payload"]["tick_at"])
        )

    def reconcile(self, definition: ScheduleDefinition, period_key: str) -> dict[str, Any]:
        """Recheck a closed disposition without authorizing execution."""
        with self.store.locked(definition.schedule_id) as c:
            if not any(
                d == definition for d, _ in self.store.definitions(c, definition.schedule_id)
            ):
                raise ValueError("Exact registered schedule version required")
            calendar, _ = self._calendar(c, definition)
            events = self.store.events(c, definition)
        period = next(
            (
                p
                for offset in range((definition.last_date - definition.first_date).days + 1)
                if (
                    p := definition.period(definition.first_date + timedelta(days=offset), calendar)
                ).key
                == period_key
            ),
            None,
        )
        if period is None:
            raise ValueError("Unknown schedule period")
        event = _by_day(events, period.day, "DISPOSITION")
        saved = None if event is None else event["payload"].get("comparison")
        if saved is None:
            event = _work_event(events, period.day)
            saved = None if event is None else event["payload"]
        if saved is None:
            return {"period_key": period_key, "status": "CAUSE_UNKNOWN"}
        assert event is not None
        command = saved["command"]
        budget = ExecutionPolicy(**saved["budget"])
        try:
            self._verify_item(definition, period, command)
            lookup = self.main.lookup(command, budget)
            observed = {
                "status": "ABSENT_AT_CHECK" if lookup.run_id is None else "MATCHED",
                "run_id": lookup.run_id,
                "checked_at": lookup.checked_at.isoformat(),
            }
            if lookup.run_id is not None:
                observed.update(_publication_refs(self.main.status(lookup.run_id)))
        except WorkflowConflict:
            observed = {"status": "CONFLICT"}
        except ValueError, OSError, DBAPIError, NoResultFound:
            return {"period_key": period_key, "status": "EVIDENCE_UNCONFIRMED"}
        receipt = {"original_event_id": event["event_id"], **observed}
        with self.store.locked(definition.schedule_id) as c:
            self.store.append(c, definition, "RECEIPT", receipt, day=period.day)
        return {"period_key": period_key, **receipt}

    def _latest_order(
        self,
        definition: ScheduleDefinition,
        due: list[ScheduledPeriod],
        actual: datetime,
        tick_id: int,
    ) -> tuple[int | None, list[ScheduledPeriod]]:
        with self.store.locked(definition.schedule_id) as c:
            events = self.store.events(c, definition)
            if not self._current_tick(c, events, tick_id):
                return None, []
            closed = {e["batch_id"] for e in events if e["kind"] == "BATCH_CLOSE"}
            assigned = {e["logical_date"] for e in events if e["kind"] == "BATCH_DATE"}
            batch = next(
                (
                    e["event_id"]
                    for e in events
                    if e["kind"] == "BATCH_OPEN" and e["event_id"] not in closed
                ),
                None,
            )
            if batch is None:
                missed = [
                    p
                    for p in due
                    if p.day not in assigned
                    and p.timing(actual) in {"MISSED", "EXPIRED"}
                    and _current_disposition(events, p.day) not in _FINAL
                ]
                if missed:
                    batch = self.store.append(
                        c, definition, "BATCH_OPEN", {"tick_at": actual.isoformat()}
                    )
                    for p in missed:
                        self.store.append(
                            c, definition, "BATCH_DATE", {}, day=p.day, batch_id=batch
                        )
                    pending = [p for p in due if p.day in assigned and _work_event(events, p.day)]
                    return batch, pending + list(reversed(missed))
                return None, [p for p in due if p.day not in assigned or _work_event(events, p.day)]
            dates = {
                e["logical_date"]
                for e in events
                if e["kind"] == "BATCH_DATE" and e["batch_id"] == batch
            }
            pending = [p for p in due if p.day not in dates and _work_event(events, p.day)]
            return batch, pending + [p for p in reversed(due) if p.day in dates]

    def _close_batch(
        self,
        c: Connection,
        definition: ScheduleDefinition,
        events: list[dict[str, Any]],
        batch: int,
    ) -> None:
        if any(e["kind"] == "BATCH_CLOSE" and e["batch_id"] == batch for e in events):
            return
        members = [
            e["logical_date"]
            for e in events
            if e["kind"] == "BATCH_DATE" and e["batch_id"] == batch
        ]
        selected = next(
            (e["logical_date"] for e in events if e["kind"] == "INTENT" and e["batch_id"] == batch),
            None,
        )
        if all(day == selected or _current_disposition(events, day) in _FINAL for day in members):
            self.store.append(
                c,
                definition,
                "BATCH_CLOSE",
                {"reason": "SELECTED" if selected is not None else "NO_ELIGIBLE_PERIOD"},
                batch_id=batch,
            )

    def _verify_item(
        self, definition: ScheduleDefinition, period: ScheduledPeriod, command: dict[str, Any]
    ) -> tuple[str, datetime]:
        self._check_text(command)
        ref = command.get("trigger_ref")
        if not isinstance(ref, dict):
            raise ValueError("Exact scheduled Trigger reference required")
        with self.store.engine.connect() as c:
            facts = self.monitoring.read_schedule_evidence(c, ref)
        trigger = facts["trigger"]
        if (
            trigger["trigger_ref"] != ref
            or trigger["rule_ref"] != definition.rule_ref.model_dump()
            or facts["calendar_ref"] != definition.calendar_ref.model_dump()
            or facts["trade_date"] != period.day.isoformat()
            or not datetime.fromisoformat(facts["cutoff_at"])
            <= datetime.fromisoformat(facts["observed_at"])
            <= datetime.fromisoformat(trigger["published_at"])
            <= period.due_at
        ):
            raise ValueError("Scheduled Trigger does not match the period and historical evidence")
        return str(ref["object_id"]), datetime.fromisoformat(trigger["expires_at"])

    def _result(
        self,
        definition: ScheduleDefinition,
        period: ScheduledPeriod,
        status: str,
        *,
        write_guard: tuple[int, int | None, int | None] | None = None,
        matched_disposition: int | None = None,
        absence_receipt: dict[str, Any] | None = None,
        **detail: Any,
    ) -> dict[str, Any]:
        body = {"status": status, **detail}
        with self.store.locked(definition.schedule_id) as c:
            events = self.store.events(c, definition)
            latest = _by_day(events, period.day, "DISPOSITION")
            work = _work_event(events, period.day)
            if latest is not None and latest["payload"]["status"] in _FINAL:
                body = latest["payload"]
            elif (
                latest is not None
                and latest["payload"]["status"] == "CONFLICT"
                and latest["event_id"] != matched_disposition
            ):
                body = latest["payload"]
            elif (
                status in _ABSENCE_TERMINAL or absence_receipt is not None
            ) and write_guard is None:
                body = {"status": "BLOCKED", "reason": "RECHECK_REQUIRED"}
            elif write_guard is not None and (
                not self._current_tick(c, events, write_guard[0])
                or (None if latest is None else latest["event_id"]) != write_guard[2]
                or (
                    write_guard[1] is not None
                    and not any(
                        e["event_id"] == write_guard[1] and e["kind"] == "INTENT" for e in events
                    )
                )
            ):
                body = {"status": "BLOCKED", "reason": "RECHECK_REQUIRED"}
            elif status in _ABSENCE_TERMINAL and work is not None:
                body = {"status": "BLOCKED", "reason": "EXISTING_INTENT"}
            elif absence_receipt is not None and (
                work is None
                or work["kind"] != "INTENT"
                or work["event_id"] != absence_receipt["intent_event_id"]
            ):
                body = {"status": "BLOCKED", "reason": "RECHECK_REQUIRED"}
            else:
                if absence_receipt is not None:
                    self.store.append(c, definition, "RECEIPT", absence_receipt, day=period.day)
                if latest is None or latest["payload"] != body:
                    self.store.append(c, definition, "DISPOSITION", body, day=period.day)
        return {
            "day": period.day.isoformat(),
            "period_key": period.key,
            "due_at": period.due_at.isoformat(),
            **{k: v for k, v in body.items() if k != "comparison"},
        }

    def _reserve(
        self,
        definition: ScheduleDefinition,
        period: ScheduledPeriod,
        trigger_id: str,
        command: dict[str, Any],
        budget: ExecutionPolicy,
        deadline: datetime,
        batch: int | None,
        tick_id: int,
        *,
        observed_disposition: int | None = None,
        matched_run: str | None = None,
    ) -> dict[str, Any] | None:
        intent = {
            "command": command,
            "budget": asdict(budget),
            "admit_before": deadline.isoformat(),
        }
        with self.store.locked(definition.schedule_id) as c:
            events = self.store.events(c, definition)
            latest = _by_day(events, period.day, "DISPOSITION")
            disposition = None if latest is None else latest["payload"]["status"]
            if (
                not self._current_tick(c, events, tick_id)
                or (None if latest is None else latest["event_id"]) != observed_disposition
                or disposition in _FINAL
                or (matched_run is None and disposition == "CONFLICT")
            ):
                return None
            previous = _work_event(events, period.day)
            if previous is not None:
                saved = previous["payload"]
                if (
                    saved["command"] != command
                    or saved["budget"] != asdict(budget)
                    or (saved.get("run_id") is not None and saved["run_id"] != matched_run)
                ):
                    raise WorkflowConflict("Schedule intent content conflict")
                return cast(dict[str, Any], saved)
            if (
                matched_run is None
                and batch is not None
                and (
                    not any(
                        e["kind"] == "BATCH_DATE"
                        and e["batch_id"] == batch
                        and e["logical_date"] == period.day
                        for e in events
                    )
                    or any(
                        e["kind"] in {"INTENT", "BATCH_CLOSE"} and e["batch_id"] == batch
                        for e in events
                    )
                    or any(
                        e["kind"] == "BATCH_DATE"
                        and e["batch_id"] == batch
                        and e["logical_date"] > period.day
                        and _current_disposition(events, e["logical_date"]) not in _FINAL
                        for e in events
                    )
                )
            ):
                return None
            if definition.catch_up_policy == "RUN_ALL":
                # Earlier dates must have a durable final disposition before
                # this transaction can authorize a new later intent.
                for offset in range((period.day - definition.first_date).days):
                    earlier = definition.first_date + timedelta(days=offset)
                    if _current_disposition(events, earlier) not in _FINAL:
                        return None
            if matched_run is not None:
                intent["run_id"] = matched_run
            self.store.append(
                c,
                definition,
                "INTENT" if matched_run is None else "CLAIM",
                intent,
                day=period.day,
                batch_id=batch if matched_run is None else None,
                trigger_id=trigger_id,
            )
        return intent

    def _process(
        self,
        definition: ScheduleDefinition,
        period: ScheduledPeriod,
        actual: datetime,
        command: dict[str, Any] | None,
        budget: ExecutionPolicy,
        steps: int,
        batch: int | None,
        tick_id: int,
    ) -> dict[str, Any]:
        with self.store.locked(definition.schedule_id) as c:
            events = self.store.events(c, definition)
            if not self._current_tick(c, events, tick_id):
                return {
                    "day": period.day.isoformat(),
                    "period_key": period.key,
                    "status": "BLOCKED",
                    "reason": "STALE_TICK",
                }
        previous = _work_event(events, period.day)
        prior = _by_day(events, period.day, "DISPOSITION")
        prior_id = None if prior is None else prior["event_id"]
        observed_guard = (tick_id, None, prior_id)
        if period.calendar_status != "OPEN":
            status = "CLOSED" if period.calendar_status == "CLOSED" else "BLOCKED"
            return self._result(
                definition,
                period,
                status,
                reason="CALENDAR_" + period.calendar_status,
                write_guard=observed_guard,
            )
        missed = period.timing(actual) != "ON_TIME"
        policy = definition.catch_up_policy
        if previous is not None:
            intent = previous["payload"]
            if command is not None and (
                command != intent["command"] or asdict(budget) != intent["budget"]
            ):
                return self._result(
                    definition,
                    period,
                    "CONFLICT",
                    reason="FROZEN_INPUT",
                    write_guard=observed_guard,
                )
            command = intent["command"]
            budget = ExecutionPolicy(**intent["budget"])
        try:
            verified = None if command is None else self._verify_item(definition, period, command)
            lookup = None if command is None else self.main.lookup(command, budget)
            if (
                previous is not None
                and previous["kind"] == "CLAIM"
                and (lookup is None or lookup.run_id != previous["payload"]["run_id"])
            ):
                return self._result(
                    definition,
                    period,
                    "BLOCKED",
                    reason="CLAIMED_RUN_UNCONFIRMED",
                    write_guard=observed_guard,
                )
            if lookup is not None and lookup.run_id is not None and command is not None:
                assert verified is not None
                if (
                    self._reserve(
                        definition,
                        period,
                        verified[0],
                        command,
                        budget,
                        period.catch_up_deadline,
                        batch,
                        tick_id,
                        observed_disposition=prior_id,
                        matched_run=lookup.run_id,
                    )
                    is None
                ):
                    return self._result(
                        definition,
                        period,
                        "BLOCKED",
                        reason="CONCURRENT_SELECTION",
                        write_guard=observed_guard,
                    )
                return self._advance(
                    definition,
                    period,
                    lookup.run_id,
                    command,
                    budget,
                    steps,
                    write_guard=observed_guard,
                    matched_disposition=prior_id,
                )
            if prior is not None and prior["payload"]["status"] == "CONFLICT":
                return self._result(
                    definition,
                    period,
                    "BLOCKED",
                    reason="CONFLICT_UNCONFIRMED",
                    write_guard=observed_guard,
                )
            if command is None:
                if missed and policy == "SKIP":
                    return self._result(
                        definition,
                        period,
                        "SKIPPED_POLICY",
                        reason="NO_LOCAL_INTENT",
                        write_guard=observed_guard,
                    )
                return self._result(
                    definition,
                    period,
                    "BLOCKED",
                    reason="CAUSE_UNKNOWN",
                    write_guard=observed_guard,
                )
            assert lookup is not None and verified is not None
            trigger_id, trigger_expires_at = verified
            comparison = {
                "command": command,
                "budget": asdict(budget),
                "trigger_id": trigger_id,
                "intake": "monitoring:" + trigger_id + ":MAIN",
                "checked_at": lookup.checked_at.isoformat(),
            }
            if missed and policy in {"SKIP", "RECONCILE"}:
                if previous is not None:
                    return self._result(
                        definition,
                        period,
                        "BLOCKED",
                        reason="ABSENT_AFTER_WINDOW",
                        write_guard=observed_guard,
                        absence_receipt={
                            "status": "ABSENT_AT_CHECK",
                            "intent_event_id": previous["event_id"],
                            "checked_at": lookup.checked_at.isoformat(),
                        },
                    )
                status = "SKIPPED_POLICY" if policy == "SKIP" else "RECONCILED_NO_ADMISSION"
                return self._result(
                    definition, period, status, comparison=comparison, write_guard=observed_guard
                )
            selected = (
                next((e for e in events if e["kind"] == "INTENT" and e["batch_id"] == batch), None)
                if batch is not None
                else None
            )
            if previous is None and selected is not None and selected["logical_date"] != period.day:
                if prior is not None and prior["payload"]["status"] == "BLOCKED":
                    with self.store.engine.begin() as c:
                        self.monitoring.eligible(c, command["trigger_ref"])
                return self._result(
                    definition,
                    period,
                    "SKIPPED_SUPERSEDED",
                    comparison=comparison,
                    write_guard=(tick_id, selected["event_id"], prior_id),
                )
            deadline = (
                datetime.fromisoformat(previous["payload"]["admit_before"])
                if previous is not None
                else period.normal_deadline
                if policy in {"SKIP", "RECONCILE"}
                else period.catch_up_deadline
            )
            if lookup.checked_at >= min(deadline, trigger_expires_at):
                if previous is not None:
                    return self._result(
                        definition,
                        period,
                        "BLOCKED",
                        reason="EXPIRED_INTENT",
                        write_guard=observed_guard,
                    )
                return self._result(
                    definition, period, "EXPIRED", comparison=comparison, write_guard=observed_guard
                )
            with self.store.engine.begin() as c:
                self.monitoring.eligible(c, command["trigger_ref"])
            if (
                self._reserve(
                    definition,
                    period,
                    trigger_id,
                    command,
                    budget,
                    deadline,
                    batch,
                    tick_id,
                    observed_disposition=prior_id,
                )
                is None
            ):
                return self._result(
                    definition,
                    period,
                    "BLOCKED",
                    reason="CONCURRENT_SELECTION",
                    write_guard=observed_guard,
                )
            run = self.main.submit(command, budget, admit_before=deadline)
            if (
                self._reserve(
                    definition,
                    period,
                    trigger_id,
                    command,
                    budget,
                    deadline,
                    batch,
                    tick_id,
                    observed_disposition=prior_id,
                    matched_run=run,
                )
                is None
            ):
                return self._result(
                    definition,
                    period,
                    "BLOCKED",
                    reason="CONCURRENT_SELECTION",
                    write_guard=observed_guard,
                )
            return self._advance(
                definition, period, run, command, budget, steps, write_guard=observed_guard
            )
        except WorkflowConflict:
            return self._result(
                definition, period, "CONFLICT", reason="INTAKE_MISMATCH", write_guard=observed_guard
            )
        except AdmissionExpired:
            return self._result(
                definition,
                period,
                "BLOCKED",
                reason="ADMISSION_DEADLINE",
                write_guard=observed_guard,
            )
        except ValueError, OSError, DBAPIError, NoResultFound:
            return self._result(
                definition,
                period,
                "BLOCKED",
                reason="EVIDENCE_UNCONFIRMED",
                write_guard=observed_guard,
            )

    def _advance(
        self,
        definition: ScheduleDefinition,
        period: ScheduledPeriod,
        run: str,
        command: dict[str, Any],
        budget: ExecutionPolicy,
        steps: int,
        *,
        write_guard: tuple[int, int | None, int | None],
        matched_disposition: int | None = None,
    ) -> dict[str, Any]:
        result = self.main.recover_scheduled(run, command, budget, steps)
        child = result["decision_workflow"]
        if result["business_completed"] and result["business_outcome"] == "NO_ACTION":
            return self._result(
                definition,
                period,
                "COMPLETED",
                matched_disposition=matched_disposition,
                run_id=run,
                outcome="NO_ACTION",
                **_publication_refs(result),
            )
        failed = next(
            (
                item
                for item in (result["workflow"], child)
                if item is not None and item["state"] == "TERMINAL_FAILURE"
            ),
            None,
        )
        if failed is not None and all(r["result_ref"] is None for r in failed["requests"]):
            return self._result(
                definition,
                period,
                "TERMINAL_FAILURE",
                matched_disposition=matched_disposition,
                run_id=run,
                failed_run=failed["run_id"],
                reason=failed.get("terminal_reason") or "WORKFLOW_TERMINAL_FAILURE",
            )
        return self._result(
            definition,
            period,
            "WAITING",
            write_guard=write_guard,
            matched_disposition=matched_disposition,
            run_id=run,
        )
