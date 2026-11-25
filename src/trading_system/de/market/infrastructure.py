"""D&E market publication inside T02's lease-fenced transaction."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, text

from trading_system.de.market_contracts import (
    DEFINITION,
    DailyBar,
    FreezeMarket,
    Ingest,
    Instrument,
    MarketRecord,
    TradingCalendar,
    TradingRuleProfile,
    parse_command,
)
from trading_system.de.verified_contracts import ExactRef
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.workflow.contracts import Claim, WorkflowConflict


def encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def stage(cas: LocalCAS, record: MarketRecord) -> str:
    """Retain adapter output before admission; the request freezes its exact CAS key."""
    return cas.put_bytes(encoded(record.model_dump(mode="json")).encode())


def one(c: Connection, sql: str, **params: Any) -> dict[str, Any]:
    row = c.execute(text(sql), params).mappings().one_or_none()
    if row is None:
        raise ValueError("Exact market member missing")
    return dict(row)


class MarketCapability:
    definition = DEFINITION

    def __init__(self, cas: LocalCAS, environment: str) -> None:
        if environment != "TEST":
            raise ValueError("T05 synthetic capability requires TEST; real selection pending")
        self.cas, self.environment = cas, environment

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()")))

    def _basis(self, key: str) -> None:
        if not self.cas.read(key).strip():
            raise IntegrityError("Empty market evidence")

    def _record(self, key: str, now: datetime) -> MarketRecord:
        record = MarketRecord.model_validate_json(self.cas.read(key))
        p = record.provenance
        self._basis(p.raw_key)
        self._basis(p.usage_basis_key)
        if p.availability_basis_key is not None:
            self._basis(p.availability_basis_key)
        times = [p.first_observed_at, p.usage.reviewed_at]
        if p.available_at is not None:
            times.append(p.available_at)
            if p.available_at > p.first_observed_at:
                raise ValueError("Available later than actual observation")
        if p.published_precision == "SECOND":
            published = datetime.fromisoformat(cast(str, p.published_at))
            times.append(published)
            if p.available_at is not None and published > p.available_at:
                raise ValueError("Available before publication")
        elif p.published_precision == "DATE":
            if p.published_date_timezone is None or p.published_date_timezone_basis_key is None:
                raise ValueError("Published DATE timezone unknown; related qualification blocked")
            self._basis(p.published_date_timezone_basis_key)
            zone = ZoneInfo(p.published_date_timezone)
            published_date = cast(str, p.published_at)
            # Compare date ranges in the evidenced source timezone, never manufacture midnight.
            if published_date > now.astimezone(zone).date().isoformat():
                raise ValueError("Future publication date")
            if published_date > p.first_observed_at.astimezone(zone).date().isoformat():
                raise ValueError("Observation before publication date")
            if p.available_at is not None and p.available_at.astimezone(zone).date().isoformat() < (
                published_date
            ):
                raise ValueError("Available before publication date")
        if isinstance(record.data, DailyBar):
            times.append(record.data.market_at)
            if p.available_at is not None and p.available_at < record.data.market_at:
                raise ValueError("Daily bar available before market event")
        if any(t > now for t in times):
            raise ValueError("Future provenance/event/review time")
        return record

    def _member(
        self, c: Connection, ref: ExactRef, now: datetime
    ) -> tuple[dict[str, Any], MarketRecord]:
        row = one(
            c,
            "SELECT * FROM de.market_versions WHERE id=:id AND version=:v",
            id=ref.object_id,
            v=int(ref.version),
        )
        record = self._record(row["record_key"], now)
        if (
            json.loads(self.cas.read(row["record_key"])) != row["content"]
            or record.identity != row["id"]
            or record.data.kind != row["kind"]
        ):
            raise IntegrityError("Market version content mismatch")
        receipt = c.scalar(
            text("""SELECT p.id FROM de.t05_publications p
            JOIN de.t05_results r ON r.id=p.result_id
            JOIN workflow.requests q ON q.completion_id=p.completion_id
            WHERE q.id=:request AND r.content->'member_ref'=CAST(:ref AS jsonb)"""),
            {"request": row["request_id"], "ref": encoded(ref.model_dump(mode="json"))},
        )
        if receipt is None:
            raise IntegrityError("Market origin publication missing")
        return row, record

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        now = self._now(c)
        command = parse_command(inputs)
        if isinstance(command, Ingest):
            self._record(command.record_key, now)
            if command.expected_previous is not None:
                self._member(c, command.expected_previous, now)
        else:
            self._freeze_content(c, command, now)

    def publication(self, transaction: object, completion_id: str) -> str | None:
        value = cast(Connection, transaction).scalar(
            text("SELECT result_id FROM de.t05_publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        return str(value) if value is not None else None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        previous = self.publication(c, claim.completion_id)
        if previous is not None:
            return previous
        command = parse_command(inputs)
        # Every actual destination table lock is acquired before system availability.
        # Normal ROW EXCLUSIVE publishers remain compatible. No separate scheduler.
        tables = ["de.t05_results", "de.t05_publications", "de.t05_outbox"]
        tables.append(
            "de.market_versions" if isinstance(command, Ingest) else "de.market_snapshots"
        )
        c.execute(text("LOCK TABLE " + ",".join(sorted(tables)) + " IN ROW EXCLUSIVE MODE"))
        if isinstance(command, Ingest):
            result = self._ingest(c, command, claim)
        else:
            now = self._now(c)
            content = self._freeze_content(c, command, now)
            snapshot_id = "market-snapshot:" + digest(content)
            c.execute(
                text("""INSERT INTO de.market_snapshots
                (id,version,owner,contract_version,content_hash,content,created_at,request_id)
                VALUES (:id,1,'de','de.market-snapshot@1',:hash,CAST(:content AS jsonb),:now,:q)
                ON CONFLICT (id) DO NOTHING"""),
                {
                    "id": snapshot_id,
                    "hash": digest(content),
                    "content": encoded(content),
                    "now": now,
                    "q": claim.request_id,
                },
            )
            result = {
                "snapshot_ref": {"object_id": snapshot_id, "version": "1"},
                "fixture": True,
                "snapshot": content,
            }
        now = self._now(c)
        result_id, publication_id = str(uuid4()), str(uuid4())
        c.execute(
            text("""INSERT INTO de.t05_results(id,completion_id,content,created_at)
            VALUES (:id,:completion,CAST(:content AS jsonb),:now)"""),
            {
                "id": result_id,
                "completion": claim.completion_id,
                "content": encoded(result),
                "now": now,
            },
        )
        c.execute(
            text("""INSERT INTO de.t05_publications
            (id,completion_id,result_id,attempt_id,published_at)
            VALUES (:id,:completion,:result,:attempt,:now)"""),
            {
                "id": publication_id,
                "completion": claim.completion_id,
                "result": result_id,
                "attempt": claim.attempt_id,
                "now": now,
            },
        )
        c.execute(
            text("INSERT INTO de.t05_outbox(id,result_id) VALUES (:id,:result)"),
            {"id": publication_id, "result": result_id},
        )
        return result_id

    def _ingest(self, c: Connection, cmd: Ingest, claim: Claim) -> dict[str, Any]:
        # Obtain identity from hash-checked input, then serialize only its version chain.
        record = MarketRecord.model_validate_json(self.cas.read(cmd.record_key))
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,0))"), {"id": record.identity}
        )
        now = self._now(c)
        record = self._record(cmd.record_key, now)
        old = (
            c.execute(
                text("SELECT * FROM de.market_versions WHERE id=:id ORDER BY version"),
                {"id": record.identity},
            )
            .mappings()
            .all()
        )
        # Identical re-submission returns the original exact ref, even if later revised.
        for row in old:
            self._member(c, ExactRef(object_id=row["id"], version=str(row["version"])), now)
            if row["record_key"] == cmd.record_key:
                return {
                    "member_ref": {"object_id": row["id"], "version": str(row["version"])},
                    "fixture": True,
                    "deduplicated": True,
                }
        actual = (
            ExactRef(object_id=record.identity, version=str(old[-1]["version"])) if old else None
        )
        if actual != cmd.expected_previous:
            raise WorkflowConflict("Exact expected previous market version required")
        if old and old[-1]["kind"] != record.data.kind:
            raise WorkflowConflict("Market identity cannot change kind")
        if old:
            prior = MarketRecord.model_validate(old[-1]["content"])
            before, after = prior.data.model_dump(mode="json"), record.data.model_dump(mode="json")
            stable_fields = {
                "INSTRUMENT": ("symbol", "venue", "currency", "timezone"),
                "RULE": ("venue",),
                "CALENDAR": ("venue", "timezone"),
                "DAILY_BAR": (
                    "symbol",
                    "trade_date",
                    "timezone",
                    "currency",
                    "price_basis",
                    "price_unit",
                    "volume_unit",
                    "amount_unit",
                ),
            }[record.data.kind]
            if any(before[key] != after[key] for key in stable_fields):
                raise WorkflowConflict("Revision cannot change the market business identity")
            p, q = prior.provenance, record.provenance
            if (
                prior.data == record.data
                and prior.valid_from == record.valid_from
                and prior.valid_to == record.valid_to
            ):
                raise WorkflowConflict(
                    "Availability-only promotion is unsupported; do not invent a changed fact/time"
                )
            known_times: list[datetime] = []
            for row in old:
                available = MarketRecord.model_validate(row["content"]).provenance.available_at
                if available is not None:
                    known_times.append(available)
            known_floor = max(known_times, default=None)
            if (
                q.provider != p.provider
                or q.source_version
                in {row["content"]["provenance"]["source_version"] for row in old}
                or q.first_observed_at <= p.first_observed_at
                or (
                    q.available_at is not None
                    and known_floor is not None
                    and q.available_at <= known_floor
                )
            ):
                raise WorkflowConflict(
                    "Correction needs a new source version and later time evidence"
                )
        version = len(old) + 1
        original_payload = self.cas.read(cmd.record_key).decode("utf-8")
        # Stamp after all lock waits, provenance reads and origin checks.
        now = self._now(c)
        c.execute(
            text("""INSERT INTO de.market_versions
            (id,version,kind,owner,contract_version,record_key,content,system_available_at,request_id)
            VALUES (:id,:v,:kind,'de','de.market-record@1',:key,
                    CAST(:content AS jsonb),:now,:q)"""),
            {
                "id": record.identity,
                "v": version,
                "kind": record.data.kind,
                "key": cmd.record_key,
                "content": original_payload,
                "now": now,
                "q": claim.request_id,
            },
        )
        return {
            "member_ref": {"object_id": record.identity, "version": str(version)},
            "fixture": True,
            "deduplicated": False,
        }

    def _freeze_content(self, c: Connection, cmd: FreezeMarket, now: datetime) -> dict[str, Any]:
        if cmd.requested_as_of > now:
            raise ValueError("Future as-of")
        refs = (cmd.instrument_ref, cmd.rule_ref, cmd.calendar_ref, cmd.bar_ref)
        members = [self._member(c, ref, now) for ref in refs]
        instrument, rule, calendar, bar = (r.data for _, r in members)
        if not (
            isinstance(instrument, Instrument)
            and isinstance(rule, TradingRuleProfile)
            and isinstance(calendar, TradingCalendar)
            and isinstance(bar, DailyBar)
        ):
            raise ValueError("Exact member kinds required")
        if (
            instrument.rule_ref != cmd.rule_ref
            or instrument.venue != rule.venue
            or instrument.venue != calendar.venue
            or instrument.currency != bar.currency
            or instrument.timezone != calendar.timezone
            or calendar.timezone != bar.timezone
            or instrument.symbol != bar.symbol
            or bar.trade_date != cmd.trade_date
        ):
            raise ValueError("Market reference applicability mismatch")
        if bar.market_at > cmd.cutoff_at:
            raise ValueError("Market event after cutoff")
        session = calendar.session(cmd.trade_date)
        if session.status == "CLOSED" and bar.status != "NO_DATA":
            raise ValueError("Closed session cannot carry quotes or suspension")
        if cmd.purpose == "TRADING_ACCOUNTING" and bar.price_basis != "UNADJUSTED":
            raise ValueError("Trading/accounting requires actual unadjusted prices")
        if bar.derived_from is not None:
            origin_row, origin = self._member(c, bar.derived_from, now)
            if (
                not isinstance(origin.data, DailyBar)
                or origin.data.price_basis != "UNADJUSTED"
                or origin.data.trade_date != bar.trade_date
                or origin.data.symbol != bar.symbol
            ):
                raise ValueError("Invalid adjustment origin")
            self._eligible(origin_row, origin, cmd)
        for row, record in members:
            self._eligible(row, record, cmd)
        return {
            "contract_version": "de.market-snapshot@1",
            "owner": "de",
            "fixture": True,
            "input": cmd.model_dump(mode="json"),
            "session": session.model_dump(mode="json"),
            "members": [
                {
                    "ref": ref.model_dump(mode="json"),
                    "record_key": row["record_key"],
                    "system_available_at": row["system_available_at"].isoformat(),
                    "record": row["content"],
                }
                for ref, (row, record) in zip(refs, members, strict=True)
            ],
        }

    def _eligible(self, row: dict[str, Any], record: MarketRecord, cmd: FreezeMarket) -> None:
        if not (
            record.valid_from <= cmd.trade_date
            and (record.valid_to is None or cmd.trade_date <= record.valid_to)
        ):
            raise ValueError("Reference outside effective period")
        p = record.provenance
        available = (
            p.available_at if cmd.pit_mode == "MARKET_AVAILABLE" else row["system_available_at"]
        )
        if available is None or available > cmd.cutoff_at:
            raise ValueError("Unknown or future availability at cutoff")
        if cmd.pit_mode == "SYSTEM_AVAILABLE" and p.first_observed_at > cmd.cutoff_at:
            raise ValueError("Observation later than cutoff")

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        """Exact public Owner port; replay source members and require publication/outbox."""
        c = cast(Connection, transaction)
        exact = ExactRef.model_validate(ref)
        if exact.version != "1":
            raise ValueError("Exact MarketSnapshot version 1 required")
        row = (
            c.execute(
                text("SELECT * FROM de.market_snapshots WHERE id=:id"),
                {"id": exact.object_id},
            )
            .mappings()
            .one()
        )
        content = row["content"]
        command = FreezeMarket.model_validate(content["input"])
        expected = self._freeze_content(c, command, row["created_at"])
        # timestamptz preserves the instant; the driver renders it in the reader's
        # session zone. Preserve each published spelling only after proving the instant.
        try:
            for rebuilt, stored in zip(expected["members"], content["members"], strict=True):
                recorded = datetime.fromisoformat(stored["system_available_at"])
                actual = datetime.fromisoformat(rebuilt["system_available_at"])
                if recorded.utcoffset() is None or recorded != actual:
                    raise ValueError("Market member availability changed")
                rebuilt["system_available_at"] = stored["system_available_at"]
        except (KeyError, TypeError, ValueError) as exc:
            raise IntegrityError("MarketSnapshot replay mismatch") from exc
        if (
            row["version"] != 1
            or row["owner"] != "de"
            or row["contract_version"] != "de.market-snapshot@1"
            or content != expected
            or row["content_hash"] != digest(expected)
            or row["id"] != "market-snapshot:" + digest(expected)
        ):
            raise IntegrityError("MarketSnapshot replay mismatch")
        published = c.scalar(
            text("""SELECT min(p.published_at)
            FROM de.t05_results r JOIN de.t05_publications p ON p.result_id=r.id
            AND p.completion_id=r.completion_id
            JOIN de.t05_outbox o ON o.id=p.id AND o.result_id=r.id
            WHERE r.content->'snapshot_ref' = CAST(:ref AS jsonb)
            AND r.content->'snapshot' = CAST(:body AS jsonb)"""),
            {"ref": encoded(ref), "body": encoded(expected)},
        )
        if published is None:
            raise IntegrityError("MarketSnapshot lacks atomic publication")
        return {"snapshot_ref": ref, "snapshot": expected, "published_at": published.isoformat()}

    def read_calendar(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        """Published immutable calendar only; no future price is involved."""
        c = cast(Connection, transaction)
        now = self._now(c)
        row, record = self._member(c, ExactRef.model_validate(ref), now)
        if not isinstance(record.data, TradingCalendar) or row["system_available_at"] > now:
            raise ValueError("Published known calendar required")
        return {
            "calendar_ref": ref,
            "calendar": record.data.model_dump(mode="json"),
            "system_available_at": row["system_available_at"].astimezone(UTC).isoformat(),
        }

    def inspect(self, engine: Engine, run_id: str) -> dict[str, Any]:
        with engine.connect() as c:
            rows = c.execute(
                text("""SELECT r.id AS result_id,p.id AS publication_id,r.content
                FROM workflow.requests q JOIN de.t05_publications p
                ON p.completion_id=q.completion_id JOIN de.t05_results r ON r.id=p.result_id
                WHERE q.run_id=:run ORDER BY q.id"""),
                {"run": run_id},
            ).mappings()
            return {"results": [dict(row) for row in rows]}
