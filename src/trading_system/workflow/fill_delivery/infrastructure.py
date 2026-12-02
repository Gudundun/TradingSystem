"""Bounded TEST delivery adapter. Platform owns transport, Portfolio owns economics."""

import hashlib
import json
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict
from datetime import datetime
from typing import Any, Protocol, cast
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, NoResultFound

from trading_system.platform.cas import IntegrityError
from trading_system.platform.fill_delivery_hold import has_fill_delivery_holds
from trading_system.portfolio.application import CorporateActionBlocked
from trading_system.workflow.contracts import Claim, ExecutionPolicy, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

CONSUMER = "portfolio.book-fill@1"
DEFINITION = "portfolio.accounting@1"
OPERATION = "portfolio.accounting"
UNVERIFIABLE_RECEIPT = (ValueError, OSError, NoResultFound, DBAPIError)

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
    def fence_fill_receipt(self, transaction: object, command: dict[str, Any]) -> None: ...
    def review_held_fill(self, transaction: object, command: dict[str, Any]) -> str: ...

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
        *,
        require_holds: bool = False,
        write_transaction: Callable[[], AbstractContextManager[Connection]] | None = None,
    ) -> None:
        if environment != "TEST" or runtime.environment != "TEST" or runtime.engine is not engine:
            raise ValueError("Fill delivery requires the same explicit TEST runtime/database")
        if DEFINITION not in runtime.definitions or OPERATION not in runtime.capabilities:
            raise ValueError("Formal Portfolio accounting runtime required")
        if runtime.capabilities[OPERATION] is not cast(object, accounting):
            raise ValueError("Exact registered Portfolio Owner required")
        self.engine, self.fills, self.accounting, self.runtime = engine, fills, accounting, runtime
        self.require_holds = require_holds
        self.write_transaction = (
            write_transaction
            if write_transaction is not None
            else cast(Callable[[], AbstractContextManager[Connection]], engine.begin)
        )

    def _holds_enabled(self, c: Connection) -> bool:
        installed = has_fill_delivery_holds(c)
        if self.require_holds and not installed:
            raise IntegrityError("Required SYNTHETIC TEST Fill hold schema is missing")
        return installed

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
        with self.write_transaction() as c:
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
        with self.write_transaction() as c:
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
        old = self._ack_record(c, delivery_id)
        if old is not None:
            if old["content"] != content or old["content_hash"] != digest(content):
                raise IntegrityError("Economic acknowledgement mismatch")
            return
        c.execute(
            text("""INSERT INTO platform.fill_delivery_acks
            VALUES (:id,CAST(:v AS jsonb),:h,:now)"""),
            {"id": delivery_id, "v": encoded(content), "h": digest(content), "now": now},
        )

    def _ack_record(self, c: Connection, delivery_id: str) -> Any:
        return (
            c.execute(
                text("SELECT * FROM platform.fill_delivery_acks WHERE delivery_id=:id"),
                {"id": delivery_id},
            )
            .mappings()
            .one_or_none()
        )

    def _verify_receipt(
        self, c: Connection, value: dict[str, Any], ack: Any
    ) -> dict[str, Any] | None:
        self._source(c, value)
        receipt = self.accounting.reconcile_fill(c, value["command"])
        if ack is not None:
            expected = {
                "delivery_id": value["delivery_id"],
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
        return receipt

    def _hold(self, c: Connection, value: dict[str, Any]) -> dict[str, Any] | None:
        if not self._holds_enabled(c):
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

    def _reconcile_hold(self, delivery_id: str, now: datetime, *, acknowledge: bool) -> str:
        with self.write_transaction() as c:
            self._lock(c, delivery_id)
            return self._reconcile_hold_in(
                c, self._load(c, delivery_id), now, acknowledge=acknowledge
            )

    def _reconcile_hold_in(
        self,
        c: Connection,
        value: dict[str, Any],
        now: datetime,
        blocked: tuple[Claim, CorporateActionBlocked] | None = None,
        *,
        acknowledge: bool,
        alternate_to_run: str | None = None,
    ) -> str:
        old = self._hold(c, value)
        self.accounting.fence_fill_receipt(c, value["command"])
        ack = self._ack_record(c, value["delivery_id"])
        try:
            with c.begin_nested():
                receipt = self._verify_receipt(c, value, ack)
        except UNVERIFIABLE_RECEIPT:
            disposition = "HOLD_UNKNOWN"
        else:
            if receipt is not None:
                if not acknowledge and (
                    alternate_to_run is None or receipt["workflow_run_id"] == alternate_to_run
                ):
                    return "RECEIPT_VERIFIED"
                self._write_ack(c, value, receipt, now)
                return "ACKED"
            if blocked is None and old is None:
                return "PENDING"
            disposition = "HOLD_UNBOOKED"
        if old is not None:
            return "HELD"
        claim, rejection = blocked if blocked is not None else (None, None)
        fill_ref = value["source"]["execution_ref"]
        content = {
            "delivery_id": value["delivery_id"],
            "event_id": value["event_id"],
            "fill_ref": fill_ref,
            "run_id": claim.run_id if claim is not None else None,
            "request_id": claim.request_id if claim is not None else None,
            "attempt_id": claim.attempt_id if claim is not None else None,
            "completion_id": claim.completion_id if claim is not None else None,
            "reason": rejection.outcome if rejection is not None else "RECEIPT_UNVERIFIED",
            "company_action": rejection.evidence if rejection is not None else None,
            "disposition": disposition,
        }
        c.execute(
            text("""INSERT INTO platform.fill_delivery_holds
                (delivery_id,fill_id,content,content_hash)
                VALUES (:id,:fill,CAST(:content AS jsonb),:digest)"""),
            {
                "id": value["delivery_id"],
                "fill": fill_ref["object_id"],
                "content": encoded(content),
                "digest": digest(content),
            },
        )
        return "HELD"

    def _publish_or_hold(self, claim: Claim, now: datetime, delivery_id: str) -> bool:
        with self.write_transaction() as c:
            self._lock(c, delivery_id)
            value = self._load(c, delivery_id)
            if self._hold(c, value) is not None or self._ack_record(c, delivery_id) is not None:
                self._reconcile_hold_in(c, value, now, acknowledge=False)
                return False
            try:
                self.runtime.publish_in(c, claim, now)
            except CorporateActionBlocked as error:
                if error.stage != "BOOK_FILL":
                    raise
                # The guard raises before any economic write. Keep its transaction
                # fences until the hold or verified original receipt commits.
                self._reconcile_hold_in(c, value, now, (claim, error), acknowledge=False)
                return False
            return True

    def status(self, delivery_id: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            self._lock(c, delivery_id)
            value = self._load(c, delivery_id)
            holds_enabled = self._holds_enabled(c)
            hold = self._hold(c, value) if holds_enabled else None
            ack = self._ack_record(c, delivery_id)
            receipt = None
            uncertain = False
            if holds_enabled and (hold is None or ack is not None):
                try:
                    with c.begin_nested():
                        if ack is None:
                            self._source(c, value)
                        else:
                            receipt = self._verify_receipt(c, value, ack)
                except UNVERIFIABLE_RECEIPT:
                    uncertain = True
            elif not holds_enabled:
                if ack is None:
                    self._source(c, value)
                else:
                    receipt = self._verify_receipt(c, value, ack)
            state = "PENDING"
            if receipt is not None:
                state = "ACKED"
            elif hold is not None:
                state = "HELD"
            elif uncertain:
                state = "RECONCILE_REQUIRED"
            result = {
                "delivery_id": delivery_id,
                "state": state,
                "binding": value,
                "receipt": receipt,
            }
            if hold is not None:
                result["hold"] = hold
                if receipt is None:
                    try:
                        with c.begin_nested():
                            result["current_company_action"] = self.accounting.review_held_fill(
                                c, value["command"]
                            )
                    except UNVERIFIABLE_RECEIPT:
                        result["current_company_action"] = "UNKNOWN"
            return result

    def _prepare_guarded_run(
        self, c: Connection, value: dict[str, Any], now: datetime
    ) -> tuple[str | None, bool]:
        # Serialize the absence check and admission of this technical run before
        # entering the Portfolio fence. A stale no-run read cannot issue an ACK.
        intake_key = value["intake_key"]
        self.runtime.lock_intake(c, intake_key)
        existing = c.scalar(
            text("SELECT id FROM workflow.runs WHERE intake_key=:key"), {"key": intake_key}
        )
        reconcile_only = (
            self._hold(c, value) is not None
            or self._ack_record(c, value["delivery_id"]) is not None
        )
        # An exact Owner receipt from another run settles the delivery without
        # claiming this run or representing it as technically completed.
        receipt_state = self._reconcile_hold_in(
            c, value, now, acknowledge=existing is None, alternate_to_run=existing
        )
        if receipt_state in {"HELD", "ACKED"}:
            return None, reconcile_only
        if reconcile_only and receipt_state != "RECEIPT_VERIFIED":
            return None, True
        run = self.runtime.admit_operation(
            intake_key,
            DEFINITION,
            OPERATION,
            value["command"],
            ExecutionPolicy(**value["policy"]),
            now,
            transaction=c,
        )
        return run, reconcile_only

    def advance(self, delivery_id: str, now: datetime) -> dict[str, Any]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Explicit timezone-aware recovery time required")
        with self.write_transaction() as c:
            holds_enabled = self._holds_enabled(c)
            if holds_enabled:
                self._lock(c, delivery_id)
            value = self._load(c, delivery_id)
            if holds_enabled:
                run, reconcile_only = self._prepare_guarded_run(c, value, now)
            else:
                existing = c.scalar(
                    text("SELECT id FROM workflow.runs WHERE intake_key=:key"),
                    {"key": value["intake_key"]},
                )
                run = None
                reconcile_only = False
        if holds_enabled:
            if run is None:
                return self.status(delivery_id)
        else:
            if existing is None and self._ack(delivery_id, now):
                return self.status(delivery_id)
            run = self.runtime.admit_operation(
                value["intake_key"],
                DEFINITION,
                OPERATION,
                value["command"],
                ExecutionPolicy(**value["policy"]),
                now,
            )
        self.runtime.recover(now, run_id=run)
        # Held deliveries may settle their original durable publication only.
        claim = None if reconcile_only else self.runtime.claim(run, now)
        if claim is not None:
            if holds_enabled:
                if not self._publish_or_hold(claim, now, delivery_id):
                    return self.status(delivery_id)
            else:
                self.runtime.publish(claim, now)
            self.runtime.complete(claim, now)
        if holds_enabled:
            finished = self.runtime.status(run)["state"] == "SUCCEEDED"
            self._reconcile_hold(delivery_id, now, acknowledge=finished)
        else:
            self._ack(delivery_id, now)
        return self.status(delivery_id)
