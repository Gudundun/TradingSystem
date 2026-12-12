"""Portfolio guard for the synthetic, versioned company-action boundary."""

from collections.abc import Callable
from datetime import date, datetime
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, text

from trading_system.de.application import ActionEvidence, CorporateActionStore, ExactRef
from trading_system.portfolio.projection import active_postings, instant

Outcome = Literal["ALLOW", "EVENT", "UNKNOWN"]
WriteKind = Literal["PLAN", "FILL", "BOOK_FILL"]
DeliveryDisposition = Literal["ACK_ORIGINAL", "HOLD_UNBOOKED", "HOLD_UNKNOWN"]
_VENUE_TIME = ZoneInfo("Asia/Shanghai")


class CorporateActionBlocked(ValueError):
    def __init__(
        self, outcome: Outcome, stage: WriteKind, evidence: dict[str, Any] | None = None
    ) -> None:
        self.outcome, self.stage = outcome, stage
        self.evidence = evidence
        super().__init__(f"{stage} company-action guard: {outcome}")


def market_session(value: str) -> date:
    return instant(value).astimezone(_VENUE_TIME).date()


def _ordered_changes(events: list[dict[str, Any]], instrument_id: str) -> list[tuple[date, int]]:
    postings = active_postings(events)
    changes: list[tuple[date, int]] = []
    for event in events:
        if event["kind"] != "FILL" or event["fill"]["instrument_ref"]["object_id"] != instrument_id:
            continue
        day = market_session(event["effective_at"])
        delta = postings[event["id"]]["shares_delta"]
        if type(delta) is not int or delta == 0:
            raise ValueError("Invalid share delta at company-action boundary")
        changes.append((day, delta))
    return sorted(changes)


def _held_before(changes: list[tuple[date, int]], boundary: date) -> bool:
    shares = sum(delta for day, delta in changes if day < boundary)
    if shares < 0:
        raise ValueError("Negative position at company-action boundary")
    return shares > 0


def evaluate(
    evidence: ActionEvidence,
    ledger: list[dict[str, Any]],
    instrument_ref: ExactRef,
    first: date,
    target: date,
) -> Outcome:
    """The caller supplies the complete Owner Ledger and its exact OPEN sessions."""
    changes = _ordered_changes(ledger, instrument_ref.object_id)
    for event in evidence.events:
        if first <= event.effective_session <= target and _held_before(
            changes, event.effective_session
        ):
            return "EVENT"

    if not evidence.complete and any(
        first <= day <= target and _held_before(changes, day) for day in evidence.sessions
    ):
        return "UNKNOWN"
    return "ALLOW"


class GuardedCorporateActionWrite:
    """Use inside the Owner transaction so both fences survive the economic write."""

    def __init__(
        self,
        store: CorporateActionStore,
        read_ledger: Callable[[Connection, str], list[dict[str, Any]]],
    ) -> None:
        self.store = store
        self.read_ledger = read_ledger

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()")))

    def check(
        self,
        c: Connection,
        *,
        stage: WriteKind,
        portfolio_run_id: str,
        instrument_ref: ExactRef,
        calendar_ref: ExactRef,
        target: date | None = None,
        new_ledger_event: dict[str, Any] | None = None,
    ) -> None:
        self.store.require_test(c)
        # Order: ordinary PortfolioRun fence first, shared stable instrument second.
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,23))"),
            {"id": portfolio_run_id},
        )
        ledger = self.read_ledger(c, portfolio_run_id)
        if new_ledger_event is not None:
            if stage != "BOOK_FILL" or new_ledger_event.get("kind") != "FILL":
                raise ValueError("Only BOOK_FILL may check a prospective Ledger posting")
            ledger = [*ledger, new_ledger_event]
        if (
            not ledger
            or ledger[0].get("kind") != "OPENING_CASH"
            or any(
                event.get("run_id") != portfolio_run_id or event.get("sequence") != index
                for index, event in enumerate(ledger)
            )
        ):
            raise CorporateActionBlocked("UNKNOWN", stage)
        self.store.fence(c, instrument_ref)
        if target is None or new_ledger_event is not None:
            today = self._now(c).astimezone(_VENUE_TIME).date()
            target = today if target is None else max(today, target)
        changes = _ordered_changes(ledger, instrument_ref.object_id)
        first = min(target, changes[0][0]) if changes else target
        evidence = self.store.locked_evidence(c, instrument_ref, calendar_ref, first, target)
        result = evaluate(evidence, ledger, instrument_ref, first, target)
        if result != "ALLOW":
            raise CorporateActionBlocked(
                result,
                stage,
                {
                    "instrument_ref": instrument_ref.model_dump(mode="json"),
                    "calendar_ref": calendar_ref.model_dump(mode="json"),
                    "first_session": first.isoformat(),
                    "target_session": target.isoformat(),
                    "observed_at": evidence.checked_at.isoformat() if evidence.checked_at else None,
                    "event_refs": [event.ref.model_dump(mode="json") for event in evidence.events],
                    "coverage_refs": [
                        ref.model_dump(mode="json") for ref in evidence.coverage_refs
                    ],
                },
            )


def late_fill_disposition(
    fill_ref: ExactRef,
    *,
    observed_fill_ref: ExactRef,
    ledger_state: Literal["BOOKED", "NOT_BOOKED", "UNKNOWN"],
    receipt_fill_ref: ExactRef | None,
) -> DeliveryDisposition:
    """Consume only the original BOOK_FILL authority; hold all new posting."""
    if observed_fill_ref != fill_ref:
        return "HOLD_UNKNOWN"
    if ledger_state == "BOOKED" and receipt_fill_ref == fill_ref:
        return "ACK_ORIGINAL"
    if ledger_state == "NOT_BOOKED" and receipt_fill_ref is None:
        return "HOLD_UNBOOKED"
    return "HOLD_UNKNOWN"
