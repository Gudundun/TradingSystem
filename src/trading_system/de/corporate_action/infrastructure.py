"""D&E adapter for SYNTHETIC-only company-action publication and fencing."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol, cast

from pydantic import TypeAdapter
from sqlalchemy import Connection, text

from trading_system.de.corporate_actions import (
    CorporateActionFact,
    CorporateActionRecord,
    CoverageReceipt,
    SyntheticID,
)
from trading_system.de.market.infrastructure import digest, encoded
from trading_system.de.market_contracts import TradingCalendar
from trading_system.de.verified_contracts import ExactRef
from trading_system.platform.cas import IntegrityError, LocalCAS

_ADAPTER = TypeAdapter(CorporateActionRecord)
_ID = TypeAdapter(SyntheticID)

# Shared by the isolated CI fixture and the later explicitly registered migration.
CREATE_PUBLICATIONS = (
    """CREATE TABLE de.t24_corporate_action_publications (
    id text NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    instrument_id text NOT NULL,
    content jsonb NOT NULL,
    content_hash text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (id, version)
)""",
    """CREATE FUNCTION de.reject_t24_corporate_action_history() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'Company-action publication history is immutable';
    END;
    $$""",
    """CREATE TRIGGER t24_corporate_action_history
    BEFORE UPDATE OR DELETE OR TRUNCATE ON de.t24_corporate_action_publications
    FOR EACH STATEMENT EXECUTE FUNCTION de.reject_t24_corporate_action_history()""",
)


class CalendarReader(Protocol):
    def read_calendar(self, transaction: object, ref: dict[str, str]) -> dict[str, object]: ...


@dataclass(frozen=True)
class ActionEvidence:
    events: tuple[CorporateActionFact, ...]
    sessions: tuple[date, ...]
    complete: bool
    checked_at: datetime | None = None
    coverage_refs: tuple[ExactRef, ...] = ()

    @property
    def status(self) -> Literal["EVENT", "VERIFIED_NONE", "UNKNOWN"]:
        if self.events:
            return "EVENT"
        return "VERIFIED_NONE" if self.complete else "UNKNOWN"


class CorporateActionStore:
    def __init__(self, cas: LocalCAS, calendars: CalendarReader, environment: str) -> None:
        if environment != "TEST":
            raise ValueError("Corporate-action publication requires SYNTHETIC TEST")
        self.cas = cas
        self.calendars = calendars

    @staticmethod
    def require_test(c: Connection) -> None:
        driver = c.connection.driver_connection
        if (
            c.dialect.name != "postgresql"
            or driver is None
            or driver.autocommit is not False
            or not c.in_transaction()
            or c.get_isolation_level() != "READ COMMITTED"
        ):
            raise ValueError("A READ COMMITTED TEST Owner transaction is required")
        row = c.execute(
            text("""SELECT current_database(),current_user,
                       current_setting('server_version_num')::integer""")
        ).one()
        if row[0:2] != ("ai_investment_test", "ts_test") or not 180000 <= row[2] < 190000:
            raise ValueError("Corporate-action publication requires TEST PostgreSQL 18")

    @staticmethod
    def fence(c: Connection, instrument_ref: ExactRef) -> None:
        # Calendar and instrument revisions share the same stable instrument fence.
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,37))"),
            {"id": instrument_ref.object_id},
        )

    def _calendar(self, c: Connection, calendar_ref: ExactRef) -> TradingCalendar:
        value = self.calendars.read_calendar(c, calendar_ref.model_dump())
        if ExactRef.model_validate(value["calendar_ref"]) != calendar_ref or not isinstance(
            value["calendar"], dict
        ):
            raise ValueError("Exact published Calendar required")
        return TradingCalendar.model_validate(value["calendar"])

    def _basis(self, record: CorporateActionRecord) -> None:
        if not self.cas.read(record.source.raw_key).strip():
            raise IntegrityError("Empty synthetic company-action source")

    def _head(self, c: Connection, ref: ExactRef) -> CorporateActionRecord | None:
        row = (
            c.execute(
                text("""SELECT * FROM de.t24_corporate_action_publications
                WHERE id=:id ORDER BY version DESC LIMIT 1"""),
                {"id": ref.object_id},
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else self._decode(dict(row))

    def read(self, c: Connection, ref: ExactRef) -> CorporateActionRecord:
        """Re-read the exact published synthetic version and its source bytes."""
        self.require_test(c)
        row = (
            c.execute(
                text("""SELECT * FROM de.t24_corporate_action_publications
                WHERE id=:id AND version=:version"""),
                {"id": ref.object_id, "version": int(ref.version)},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise IntegrityError("Exact company-action publication is absent")
        record = self._decode(dict(row))
        if record.ref != ref:
            raise IntegrityError("Company-action publication does not match the requested version")
        return record

    def _decode(self, row: dict[str, object]) -> CorporateActionRecord:
        value = row["content"]
        if digest(value) != row["content_hash"]:
            raise IntegrityError("Company-action publication digest mismatch")
        record = _ADAPTER.validate_python(value)
        when = cast(datetime, row["published_at"])
        if (
            (record.ref.object_id, int(record.ref.version)) != (row["id"], row["version"])
            or record.instrument_ref.object_id != row["instrument_id"]
            or record.source.available_at > when
        ):
            raise IntegrityError("Company-action publication identity/time mismatch")
        self._basis(record)
        return record

    def publish(self, c: Connection, record: CorporateActionRecord) -> ExactRef:
        self.require_test(c)
        record = _ADAPTER.validate_python(record.model_dump(mode="json"))
        _ID.validate_python(record.ref.object_id)
        self.fence(c, record.instrument_ref)
        # Same stable fact ID must not be created concurrently for different instruments.
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,38))"),
            {"id": record.ref.object_id},
        )
        self._basis(record)
        head = self._head(c, record.ref)
        if head == record:
            return record.ref
        if head is None:
            if record.previous is not None or record.ref.version != "1":
                raise ValueError("Initial publication requires version 1 and no predecessor")
        elif (
            record.previous != head.ref
            or int(record.ref.version) != int(head.ref.version) + 1
            or record.instrument_ref != head.instrument_ref
            or record.calendar_ref != head.calendar_ref
            or type(record) is not type(head)
        ):
            raise ValueError("Exact next revision of the same publication is required")
        now = cast(datetime, c.scalar(text("SELECT clock_timestamp()")))
        if record.source.available_at > now:
            raise ValueError("Future company-action source")
        calendar = self._calendar(c, record.calendar_ref)
        if isinstance(record, CorporateActionFact):
            if calendar.session(record.effective_session).status != "OPEN":
                raise ValueError("Company action requires an effective OPEN session")
        else:
            for day in (record.first_session, record.last_session):
                calendar.session(day)
            for ref in record.event_refs:
                event = self._head(c, ref)
                if (
                    not isinstance(event, CorporateActionFact)
                    or event.ref != ref
                    or event.instrument_ref != record.instrument_ref
                    or event.calendar_ref != record.calendar_ref
                    or not record.first_session <= event.effective_session <= record.last_session
                ):
                    raise ValueError("Coverage lists a non-current or out-of-scope event")
        value = record.model_dump(mode="json")
        c.execute(
            text("""INSERT INTO de.t24_corporate_action_publications
                (id, version, instrument_id, content, content_hash, published_at)
                VALUES (:id, :version, :instrument, CAST(:content AS jsonb), :digest, :now)"""),
            {
                "id": record.ref.object_id,
                "version": int(record.ref.version),
                "instrument": record.instrument_ref.object_id,
                "content": encoded(value),
                "digest": digest(value),
                "now": now,
            },
        )
        return record.ref

    def locked_evidence(
        self,
        c: Connection,
        instrument_ref: ExactRef,
        calendar_ref: ExactRef,
        first: date,
        target: date,
    ) -> ActionEvidence:
        self.require_test(c)
        self.fence(c, instrument_ref)
        if target < first:
            raise ValueError("Invalid company-action query interval")
        calendar = self._calendar(c, calendar_ref)
        # Missing calendar coverage cannot be treated as a covered empty period.
        calendar.session(first)
        calendar.session(target)
        sessions = tuple(
            s.day for s in calendar.sessions if first <= s.day <= target and s.status == "OPEN"
        )
        checked_at = cast(datetime, c.scalar(text("SELECT clock_timestamp()")))
        rows = c.execute(
            text("""SELECT DISTINCT ON (id) * FROM de.t24_corporate_action_publications
                WHERE instrument_id=:id ORDER BY id,version DESC"""),
            {"id": instrument_ref.object_id},
        ).mappings()
        heads = []
        for row in rows:
            if row["published_at"] > checked_at:
                raise IntegrityError("Company-action time precedes the committed publication")
            heads.append(self._decode(dict(row)))
        events = tuple(x for x in heads if isinstance(x, CorporateActionFact))
        affected = tuple(x for x in events if first <= x.effective_session <= target)
        # Other versions remain known hazards, but cannot certify complete coverage.
        proofs = tuple(
            proof
            for proof in heads
            if isinstance(proof, CoverageReceipt)
            and proof.instrument_ref == instrument_ref
            and proof.calendar_ref == calendar_ref
            and proof.first_session <= first <= target <= proof.last_session
        )
        return ActionEvidence(
            events=affected,
            sessions=sessions,
            complete=any(self._complete(proof, events) for proof in proofs),
            checked_at=checked_at,
            coverage_refs=tuple(proof.ref for proof in proofs),
        )

    @staticmethod
    def _complete(proof: CoverageReceipt, events: tuple[CorporateActionFact, ...]) -> bool:
        applicable = [
            event
            for event in events
            if proof.first_session <= event.effective_session <= proof.last_session
        ]
        return all(
            e.instrument_ref == proof.instrument_ref and e.calendar_ref == proof.calendar_ref
            for e in applicable
        ) and {(e.ref.object_id, e.ref.version) for e in applicable} == {
            (r.object_id, r.version) for r in proof.event_refs
        }
