"""Published synthetic opening observations with original CAS and availability proof."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.market_contracts import Instrument, TradingCalendar, TradingRuleProfile
from trading_system.de.opening_contracts import OpeningObservation
from trading_system.de.verified_contracts import ExactRef
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.workflow.contracts import Claim, WorkflowConflict

DEFINITION = "de.opening-observation@1"
OPERATION = "de.publish-opening"


class OpeningStore:
    environment = "TEST"
    definition = DEFINITION

    def __init__(self, engine: Engine, cas: LocalCAS, environment: str) -> None:
        if environment != "TEST":
            raise ValueError("Synthetic TEST opening only")
        with engine.connect() as c:
            if c.execute(text("SELECT current_database(),current_user")).one() != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Opening database identity mismatch")
        self.engine, self.cas = engine, cas
        self.markets = MarketCapability(cas, environment)

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    def _record(self, c: Connection, inputs: dict[str, Any], now: datetime) -> OpeningObservation:
        if set(inputs) != {"record_key"}:
            raise ValueError("Exact opening record CAS key required")
        record = OpeningObservation.model_validate_json(self.cas.read(inputs["record_key"]))
        p = record.provenance
        for key in (p.raw_key, p.usage_basis_key, p.availability_basis_key):
            if key is None or not self.cas.read(key).strip():
                raise IntegrityError("Missing opening evidence bytes")
        if p.first_observed_at > now or p.usage.reviewed_at > now:
            raise ValueError("Opening observation not actually available yet")
        refs = (record.instrument_ref, record.rule_ref, record.calendar_ref)
        members = [self.markets._member(c, ref, now) for ref in refs]
        instrument, rule, calendar = [r.data for _, r in members]
        if not (
            isinstance(instrument, Instrument)
            and isinstance(rule, TradingRuleProfile)
            and isinstance(calendar, TradingCalendar)
        ):
            raise ValueError("Exact opening applicability members required")
        if (
            instrument.rule_ref != record.rule_ref
            or instrument.symbol != record.symbol
            or instrument.currency != record.currency
            or instrument.venue != rule.venue
            or calendar.venue != instrument.venue
            or calendar.session(record.trade_date).status != "OPEN"
        ):
            raise ValueError("Opening applicability/calendar conflict")
        for row, source in members:
            if (
                row["system_available_at"] > now
                or source.valid_from > record.trade_date
                or (source.valid_to is not None and source.valid_to < record.trade_date)
            ):
                raise ValueError("Opening reference not available/effective")
        if record.price is not None:
            a, b = record.price.as_integer_ratio()
            n, d = rule.price_tick.as_integer_ratio()
            if (a * d) % (b * n):
                raise ValueError("Opening price does not align with exact Rule tick")
        return record

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        self._record(c, inputs, self._now(c))

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        old = self.publication(c, claim.completion_id)
        if old is not None:
            return old
        c.execute(text("LOCK TABLE de.opening_observations IN ROW EXCLUSIVE MODE"))
        actual = self._now(c)
        record = self._record(c, inputs, actual)
        if c.scalar(
            text("SELECT id FROM de.opening_observations WHERE id=:id"), {"id": record.identity}
        ):
            raise WorkflowConflict(
                "Opening identity already published; revisions require new identity"
            )
        raw = self.cas.read(inputs["record_key"])
        c.execute(
            text("""INSERT INTO de.opening_observations VALUES
            (:id,:key,:hash,:event,:completion,:request,:run,:attempt,:now)"""),
            {
                "id": record.identity,
                "key": inputs["record_key"],
                "hash": hashlib.sha256(raw).hexdigest(),
                "event": hashlib.sha256(
                    json.dumps(
                        {
                            "instrument": record.instrument_ref.model_dump(),
                            "calendar": record.calendar_ref.model_dump(),
                            "market_at": record.market_at.astimezone(UTC).isoformat(),
                        },
                        sort_keys=True,
                    ).encode()
                ).hexdigest(),
                "completion": claim.completion_id,
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": actual,
            },
        )
        c.execute(
            text("INSERT INTO de.opening_outbox VALUES (:id,:observation)"),
            {"id": claim.completion_id, "observation": record.identity},
        )
        return record.identity

    def read_opening(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        exact = ExactRef.model_validate(ref)
        if exact.version != "1":
            raise ValueError("Exact opening version 1 required")
        row = (
            c.execute(
                text("SELECT * FROM de.opening_observations WHERE id=:id"), {"id": exact.object_id}
            )
            .mappings()
            .one()
        )
        record = self._record(c, {"record_key": row["record_key"]}, row["recorded_at"])
        receipt = (
            c.execute(
                text("""SELECT q.specification,q.run_id,a.request_id,o.observation_id
            FROM workflow.requests q JOIN workflow.attempts a ON a.id=:attempt
            JOIN de.opening_outbox o ON o.id=q.completion_id
            WHERE q.id=:request AND q.completion_id=:completion"""),
                {
                    "attempt": row["attempt_id"],
                    "request": row["request_id"],
                    "completion": row["completion_id"],
                },
            )
            .mappings()
            .one()
        )
        if (
            record.identity != row["id"]
            or hashlib.sha256(self.cas.read(row["record_key"])).hexdigest() != row["content_hash"]
            or receipt["run_id"] != row["run_id"]
            or receipt["request_id"] != row["request_id"]
            or receipt["observation_id"] != row["id"]
            or receipt["specification"]["definition"] != DEFINITION
            or receipt["specification"]["inputs"] != {"record_key": row["record_key"]}
        ):
            raise IntegrityError("Opening publication/source mismatch")
        return {
            "observation_ref": ref,
            "observation": record.model_dump(mode="json"),
            "system_available_at": row["recorded_at"].astimezone(UTC).isoformat(),
        }

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT id FROM de.opening_observations WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if identity is not None:
            self.read_opening(c, {"object_id": str(identity), "version": "1"})
        return None if identity is None else str(identity)
