"""Bounded TEST delivery adapter. Platform owns transport, Portfolio owns economics."""

import hashlib
import json
from dataclasses import asdict
from datetime import datetime
from typing import Any, Protocol, cast
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, NoResultFound

from trading_system.platform.cas import IntegrityError
from trading_system.portfolio.application import CorporateActionBlocked
from trading_system.workflow.contracts import Claim, ExecutionPolicy, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

CONSUMER = "portfolio.book-fill@1"
DEFINITION = "portfolio.accounting@1"
OPERATION = "portfolio.accounting"

CREATE_HOLDS = (
    """CREATE TABLE platform.fill_delivery_holds (
        delivery_id text PRIMARY KEY REFERENCES platform.fill_deliveries(id),
        fill_id text NOT NULL UNIQUE,
        content jsonb NOT NULL,
        content_hash text NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
    )""",
    """CREATE TRIGGER retain_history BEFORE UPDATE OR DELETE OR TRUNCATE
    ON platform.fill_delivery_holds FOR EACH STATEMENT
    EXECUTE FUNCTION platform.retain_fill_delivery()""",
)


class FillEventReader(Protocol):
    def read_event(self, transaction: object, event_id: str) -> dict[str, Any]: ...


class AccountingDelivery(Protocol):
    def delivery_command(
        self, transaction: object, fill_ref: dict[str, Any], command_id: str
    ) -> dict[str, Any]: ...
    def reconcile_fill(
        self, transaction: object, command: dict[str, Any]
    ) -> dict[str, Any] | None: ...


def encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def identity(event_id: str) -> str:
    if str(UUID(event_id)) != event_id:
        raise ValueError("Canonical exact event UUID required")
    return str(uuid5(NAMESPACE_URL, f"trading-system/{CONSUMER}/{event_id}"))


class FillDeliveryStore:
    def __init__(
        self,
        engine: Engine,
        environment: str,
        fills: FillEventReader,
        accounting: AccountingDelivery,
        runtime: PostgresRuntime,
    ) -> None:
        if environment != "TEST" or runtime.environment != "TEST" or runtime.engine is not engine:
            raise ValueError("Fill delivery requires the same explicit TEST runtime/database")
        if DEFINITION not in runtime.definitions or OPERATION not in runtime.capabilities:
            raise ValueError("Formal Portfolio accounting runtime required")
        if runtime.capabilities[OPERATION] is not cast(object, accounting):
            raise ValueError("Exact registered Portfolio Owner required")
        self.engine, self.fills, self.accounting, self.runtime = engine, fills, accounting, runtime

    def _lock(self, c: Connection, delivery_id: str) -> None:
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,27))"), {"id": delivery_id}
        )

    def _load(self, c: Connection, delivery_id: str) -> dict[str, Any]:
        row = (
            c.execute(
                text("SELECT * FROM platform.fill_deliveries WHERE id=:id"), {"id": delivery_id}
            )
            .mappings()
            .one()
        )
        value = cast(dict[str, Any], row["content"])
        if (
            digest(value) != row["content_hash"]
            or value["delivery_id"] != row["id"]
            or value["event_id"] != row["event_id"]
            or value["consumer"] != CONSUMER
            or row["consumer"] != CONSUMER
            or identity(row["event_id"]) != delivery_id
            or value["intake_key"] != f"fill-delivery:{delivery_id}"
            or value["command"]["command_id"] != delivery_id
        ):
            raise IntegrityError("Frozen Fill delivery identity/hash mismatch")
        return value

    def _source(self, c: Connection, value: dict[str, Any]) -> None:
        source = self.fills.read_event(c, value["event_id"])
        if source != value["source"]:
            raise IntegrityError("Frozen Execution event changed")
        expected = self.accounting.delivery_command(
            c, source["execution_ref"], value["delivery_id"]
        )
        if expected != value["command"]:
            raise IntegrityError("Frozen Portfolio command binding changed")

    def intake(self, event_id: str, policy: ExecutionPolicy, now: datetime) -> str:
        delivery_id = identity(event_id)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Explicit timezone-aware intake time required")
        with self.engine.begin() as c:
            self._lock(c, delivery_id)
            exists = c.scalar(
                text("SELECT id FROM platform.fill_deliveries WHERE id=:id"), {"id": delivery_id}
            )
            if exists is not None:
                value = self._load(c, delivery_id)
                if value["policy"] != asdict(policy):
                    raise WorkflowConflict("Delivery identity technical budget conflict")
                return delivery_id
            source = self.fills.read_event(c, event_id)
            command = self.accounting.delivery_command(c, source["execution_ref"], delivery_id)
            value = {
                "contract_version": "workflow.fill-delivery@1",
                "consumer": CONSUMER,
                "delivery_id": delivery_id,
                "event_id": event_id,
                "source": source,
                "command": command,
                "policy": asdict(policy),
                "intake_key": f"fill-delivery:{delivery_id}",
            }
            c.execute(
                text("""INSERT INTO platform.fill_deliveries
                VALUES (:id,:event,:consumer,CAST(:v AS jsonb),:h,:now)"""),
                {
                    "id": delivery_id,
                    "event": event_id,
                    "consumer": CONSUMER,
                    "v": encoded(value),
                    "h": digest(value),
                    "now": now,
                },
            )
        return delivery_id

    def _ack(self, delivery_id: str, now: datetime) -> bool:
        with self.engine.begin() as c:
            self._lock(c, delivery_id)
            value = self._load(c, delivery_id)
            self._source(c, value)
            receipt = self.accounting.reconcile_fill(c, value["command"])
            if receipt is None:
                return False
            self._write_ack(c, value, receipt, now)
        return True

    def _write_ack(
        self, c: Connection, value: dict[str, Any], receipt: dict[str, Any], now: datetime
    ) -> None:
        delivery_id = value["delivery_id"]
        content = {
            "delivery_id": delivery_id,
            "event_id": value["event_id"],
            "consumer": CONSUMER,
            "receipt": receipt,
        }
        old = (
            c.execute(
                text("SELECT * FROM platform.fill_delivery_acks WHERE delivery_id=:id"),
                {"id": delivery_id},
            )
            .mappings()
            .one_or_none()
        )
        if old is not None:
            if old["content"] != content or old["content_hash"] != digest(content):
                raise IntegrityError("Economic acknowledgement mismatch")
            return
        c.execute(
            text("""INSERT INTO platform.fill_delivery_acks
            VALUES (:id,CAST(:v AS jsonb),:h,:now)"""),
            {"id": delivery_id, "v": encoded(content), "h": digest(content), "now": now},
        )

    def _hold(self, c: Connection, value: dict[str, Any]) -> dict[str, Any] | None:
        if c.scalar(text("SELECT to_regclass('platform.fill_delivery_holds')")) is None:
            return None
        row = (
            c.execute(
                text("SELECT * FROM platform.fill_delivery_holds WHERE delivery_id=:id"),
                {"id": value["delivery_id"]},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        content = cast(dict[str, Any], row["content"])
        if (
            digest(content) != row["content_hash"]
            or content["delivery_id"] != value["delivery_id"]
            or content["event_id"] != value["event_id"]
            or content["fill_ref"] != value["source"]["execution_ref"]
            or row["fill_id"] != content["fill_ref"]["object_id"]
        ):
            raise IntegrityError("Company-action hold binding mismatch")
        return content

    def _reconcile_hold(
        self, delivery_id: str, now: datetime, blocked: tuple[Claim, str] | None = None
    ) -> None:
        with self.engine.begin() as c:
            self._lock(c, delivery_id)
            value = self._load(c, delivery_id)
            old = self._hold(c, value)
            if blocked is None and old is None:
                raise IntegrityError("Company-action hold no longer present")
            # Preserve the Portfolio fence even if the reconciliation savepoint rolls back.
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:run,23))"),
                {"run": value["command"]["portfolio_run_id"]},
            )
            try:
                with c.begin_nested():
                    self._source(c, value)
                    receipt = self.accounting.reconcile_fill(c, value["command"])
            except ValueError, NoResultFound, DBAPIError:
                disposition = "HOLD_UNKNOWN"
            else:
                if receipt is not None:
                    self._write_ack(c, value, receipt, now)
                    return
                disposition = "HOLD_UNBOOKED"
            if old is not None:
                return
            assert blocked is not None
            claim, reason = blocked
            fill_ref = value["source"]["execution_ref"]
            content = {
                "delivery_id": delivery_id,
                "event_id": value["event_id"],
                "fill_ref": fill_ref,
                "run_id": claim.run_id,
                "request_id": claim.request_id,
                "attempt_id": claim.attempt_id,
                "completion_id": claim.completion_id,
                "reason": reason,
                "disposition": disposition,
            }
            c.execute(
                text("""INSERT INTO platform.fill_delivery_holds
                    (delivery_id,fill_id,content,content_hash)
                    VALUES (:id,:fill,CAST(:content AS jsonb),:digest)"""),
                {
                    "id": delivery_id,
                    "fill": fill_ref["object_id"],
                    "content": encoded(content),
                    "digest": digest(content),
                },
            )

    def status(self, delivery_id: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            self._lock(c, delivery_id)
            value = self._load(c, delivery_id)
            hold = self._hold(c, value)
            ack = (
                c.execute(
                    text("SELECT * FROM platform.fill_delivery_acks WHERE delivery_id=:id"),
                    {"id": delivery_id},
                )
                .mappings()
                .one_or_none()
            )
            receipt = None
            if hold is None or ack is not None:
                self._source(c, value)
            if ack is not None:
                receipt = self.accounting.reconcile_fill(c, value["command"])
                expected = {
                    "delivery_id": delivery_id,
                    "event_id": value["event_id"],
                    "consumer": CONSUMER,
                    "receipt": receipt,
                }
                if (
                    receipt is None
                    or ack["content"] != expected
                    or ack["content_hash"] != digest(expected)
                ):
                    raise IntegrityError("Acknowledgement lacks exact economic authority")
            result = {
                "delivery_id": delivery_id,
                "state": "ACKED" if ack else "HELD" if hold is not None else "PENDING",
                "binding": value,
                "receipt": receipt,
            }
            if hold is not None:
                result["hold"] = hold
            return result

    def advance(self, delivery_id: str, now: datetime) -> dict[str, Any]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Explicit timezone-aware recovery time required")
        # No delivery/Owner lock crosses the workflow transaction boundary.
        with self.engine.begin() as c:
            value = self._load(c, delivery_id)
            hold = self._hold(c, value)
            existing = c.scalar(
                text("SELECT id FROM workflow.runs WHERE intake_key=:key"),
                {"key": value["intake_key"]},
            )
        if hold is not None:
            self._reconcile_hold(delivery_id, now)
            return self.status(delivery_id)
        if existing is None and self._ack(delivery_id, now):
            return self.status(delivery_id)
        # Re-admission is an exact content check, including on recovery. An
        # existing workflow must finish its original completion even when its
        # economic commit survived and the ack could already be reconstructed.
        run = self.runtime.admit_operation(
            value["intake_key"],
            DEFINITION,
            OPERATION,
            value["command"],
            ExecutionPolicy(**value["policy"]),
            now,
        )
        self.runtime.recover(now, run_id=run)
        claim = self.runtime.claim(run, now)
        if claim is not None:
            try:
                self.runtime.publish(claim, now)
            except CorporateActionBlocked as error:
                if error.stage != "BOOK_FILL":
                    raise
                self._reconcile_hold(delivery_id, now, (claim, error.outcome))
                return self.status(delivery_id)
            self.runtime.complete(claim, now)
        self._ack(delivery_id, now)
        return self.status(delivery_id)
