"""Approval-owned durable HUMAN wait; original Workflow owns submitted execution.

Requests and closures are immutable. The sole closure insert serializes submit,
cancel and invalidation. Waiting creates no Workflow attempt or authorization.
"""

import hashlib
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast

from sqlalchemy import Connection, text

from trading_system.approval.application import disposition
from trading_system.approval.authorization.infrastructure import (
    ApprovalStore,
    comparable_times,
    parse,
)
from trading_system.approval.contracts import ApprovalCommand
from trading_system.approval.infrastructure import encoded
from trading_system.approval.wait_contracts import WaitCancel, WaitCommand, WaitDisposition
from trading_system.platform.cas import IntegrityError
from trading_system.platform.local_operator import local_principal
from trading_system.workflow.contracts import WorkflowConflict


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value)).hexdigest()


def binding(command: WaitCommand, principal: str) -> str:
    return digest(
        {
            "run": command.state_ref.object_id,
            "plan": command.plan_ref.model_dump(),
            "action": command.action_ref.model_dump(),
            "principal": principal,
        }
    )


def approval(command: WaitCommand, choice: str = "APPROVE") -> ApprovalCommand:
    value = command.model_dump(mode="json")
    value.pop("wait_id")
    value["contract_version"] = value.pop("approval_contract_version")
    return parse({**value, "decision_id": command.wait_id, "disposition": choice})


class WaitStore:
    def __init__(self, authority: ApprovalStore) -> None:
        self.authority = authority
        self.engine = authority.engine

    def _lock(self, c: Connection, identity: str) -> None:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id,22))"), {"id": identity})

    def _request(self, c: Connection, identity: str) -> dict[str, Any]:
        row = (
            c.execute(text("SELECT * FROM approval.wait_requests WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
        body = cast(dict[str, Any], row["content"])
        command = WaitCommand.model_validate_json(encoded(body["command"]))
        if (
            digest(body) != row["content_hash"]
            or command.wait_id != row["id"]
            or binding(command, body["local_principal"]) != row["binding_hash"]
            or datetime.fromisoformat(body["created_at"]) != row["created_at"]
            or datetime.fromisoformat(body["expires_at"]) != row["expires_at"]
            or body["expires_at"] != body["frozen"]["plan_input"]["expires_at"]
        ):
            raise IntegrityError("Wait request integrity mismatch")
        return body

    def _owner(self, body: dict[str, Any]) -> None:
        if body["local_principal"] != local_principal():
            raise ValueError("Only original HUMAN local operator may dispose or cancel wait")

    def _resolve(
        self, c: Connection, command: WaitCommand, *, historical: bool = False
    ) -> dict[str, Any]:
        original = approval(command)
        frozen = self.authority._resolve(
            c, original, historical=historical, admission=not historical
        )
        frozen["local_principal"] = local_principal()
        disposition(original, frozen)
        return frozen

    def _current(self, c: Connection, body: dict[str, Any]) -> None:
        self._owner(body)
        command = WaitCommand.model_validate_json(encoded(body["command"]))
        frozen = self._resolve(c, command)
        now = self.authority._now(c)
        if now >= datetime.fromisoformat(body["expires_at"]):
            raise ValueError("WAIT_DEADLINE_EXPIRED")
        if encoded(comparable_times(frozen)) != encoded(comparable_times(body["frozen"])):
            raise IntegrityError("Wait frozen input mismatch")

    def _closure(self, c: Connection, identity: str) -> dict[str, Any] | None:
        row = (
            c.execute(
                text("SELECT * FROM approval.wait_closures WHERE wait_id=:id"), {"id": identity}
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        body = cast(dict[str, Any], row["content"])
        if (
            digest(body) != row["content_hash"]
            or body["wait_id"] != identity
            or body["kind"] != row["kind"]
            or datetime.fromisoformat(body["recorded_at"]) != row["recorded_at"]
        ):
            raise IntegrityError("Wait closure integrity mismatch")
        return body

    def _close(self, c: Connection, identity: str, kind: str, detail: dict[str, Any]) -> None:
        now = self.authority._now(c)
        body = {
            "wait_id": identity,
            "kind": kind,
            "detail": detail,
            "recorded_at": now.isoformat(),
            "local_principal": local_principal(),
        }
        raw = encoded(body).decode()
        if self.authority.redactor.redact(raw) != raw:
            raise ValueError("Secret material refused")
        c.execute(
            text("""INSERT INTO approval.wait_closures VALUES
            (:id,:kind,CAST(:body AS jsonb),:hash,:now)"""),
            {"id": identity, "kind": kind, "body": raw, "hash": digest(body), "now": now},
        )

    def submit(self, value: dict[str, Any]) -> dict[str, Any]:
        command = WaitCommand.model_validate_json(encoded(value))
        principal = local_principal()
        identity = binding(command, principal)
        with self.engine.begin() as c:
            # Submission-only lock; no disposition/cancel takes it in reverse.
            self._lock(c, "binding:" + identity)
            old = c.scalar(
                text("SELECT id FROM approval.wait_requests WHERE id=:id OR binding_hash=:hash"),
                {"id": command.wait_id, "hash": identity},
            )
            if old is not None:
                body = self._request(c, old)
                self._owner(body)
                expected = {**value, "wait_id": old}
                if body["command"] != expected:
                    raise WorkflowConflict("Wait identity or exact binding content conflict")
                return self._view(c, body)
            frozen = self._resolve(c, command)
            now = self.authority._now(c)
            if (
                datetime.fromisoformat(frozen["display"]["emitted_at"]) > now
                or datetime.fromisoformat(frozen["policy"]["activated_at"]) > now
            ):
                raise ValueError("Display and Policy must precede wait submission")
            expires = datetime.fromisoformat(frozen["plan_input"]["expires_at"])
            if expires.utcoffset() is None or expires <= now:
                raise ValueError("Explicit unexpired Plan deadline required")
            body = {
                "command": command.model_dump(mode="json"),
                "local_principal": principal,
                "frozen": frozen,
                "created_at": now.isoformat(),
                "expires_at": frozen["plan_input"]["expires_at"],
            }
            raw = encoded(body).decode()
            if self.authority.redactor.redact(raw) != raw:
                raise ValueError("Secret material refused")
            c.execute(
                text("""INSERT INTO approval.wait_requests VALUES
                (:id,:binding,CAST(:body AS jsonb),:hash,:now,:expires)"""),
                {
                    "id": command.wait_id,
                    "binding": identity,
                    "body": raw,
                    "hash": digest(body),
                    "now": now,
                    "expires": expires,
                },
            )
            return self._view(c, body)

    def _view(self, c: Connection, body: dict[str, Any]) -> dict[str, Any]:
        identity = body["command"]["wait_id"]
        closure = self._closure(c, identity)
        result = {"wait_id": identity, "request": body, "state": "WAITING", "closure": closure}
        if closure is not None:
            result["state"] = closure["kind"]
            if closure["kind"] == "SUBMITTED":
                run = c.scalar(
                    text("SELECT id FROM workflow.runs WHERE intake_key=:key"),
                    {"key": "approval-wait:" + identity},
                )
                if run is None:
                    raise IntegrityError("Submitted wait missing atomic Workflow admission")
                result["workflow_run_id"] = run
                if c.scalar(
                    text("SELECT id FROM approval.decisions WHERE id=:id"), {"id": identity}
                ):
                    result["decision"] = self.authority.read_in(c, identity)
                    result["state"] = result["decision"]["disposition"]
        return result

    def status(self, identity: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            body = self._request(c, identity)
            self._owner(body)
            if self._closure(c, identity) is None:
                failure = None
                try:
                    self._current(c, body)
                except IntegrityError:
                    raise
                except (ValueError, WorkflowConflict) as exc:
                    # An ineligible exact input is a business observation. SQL,
                    # CAS corruption and infrastructure failures remain errors.
                    failure = type(exc).__name__ + ":" + str(exc)
                self._lock(c, identity)
                if failure is not None and self._closure(c, identity) is None:
                    self._close(c, identity, "INVALIDATED", {"reason": failure})
            return self._view(c, body)

    def cancel(self, value: dict[str, Any]) -> dict[str, Any]:
        command = WaitCancel.model_validate_json(encoded(value))
        if not command.reason.strip():
            raise ValueError("Nonblank cancellation reason required")
        with self.engine.begin() as c:
            body = self._request(c, command.wait_id)
            self._owner(body)
            self._lock(c, command.wait_id)
            closure = self._closure(c, command.wait_id)
            detail = command.model_dump(mode="json")
            if closure is not None:
                if closure["kind"] != "CANCELLED" or closure["detail"] != detail:
                    raise WorkflowConflict(
                        "Wait already closed; submitted approval requires original revoke"
                    )
            else:
                self._close(c, command.wait_id, "CANCELLED", detail)
            return self._view(c, body)

    def dispose(
        self,
        value: dict[str, Any],
        admit: Callable[[ApprovalStore, dict[str, Any]], str],
    ) -> dict[str, Any]:
        choice = WaitDisposition.model_validate_json(encoded(value))
        # Immutable request read first; all authoritative admission and closure
        # checks below run in the original Workflow transaction via freeze.
        with self.engine.connect() as c:
            body = self._request(c, choice.wait_id)
            self._owner(body)
        command = WaitCommand.model_validate_json(encoded(body["command"]))
        adapter = _WaitAdmission(self, choice.wait_id)
        try:
            admit(adapter, approval(command, choice.disposition).model_dump(mode="json"))
        except IntegrityError:
            raise
        except ValueError, WorkflowConflict:
            self.status(choice.wait_id)  # persist observed ineligibility, never grant
            raise
        return self.status(choice.wait_id)


class _WaitAdmission(ApprovalStore):
    """Use original Approval DTO/operation and atomic intake; no Workflow changes."""

    def __init__(self, waits: WaitStore, identity: str) -> None:
        original = waits.authority
        super().__init__(
            original.engine,
            original.displays.cas,
            "TEST",
            original.plans,
            original.policies,
            original.redactor,
            calendars=original.calendars,
        )
        self.waits, self.identity = waits, identity

    def _now(self, c: Connection) -> datetime:
        return self.waits.authority._now(c)

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        body = self.waits._request(c, self.identity)
        choice = parse(inputs)
        command = WaitCommand.model_validate_json(encoded(body["command"]))
        if choice.disposition is None or inputs != approval(command, choice.disposition).model_dump(
            mode="json"
        ):
            raise WorkflowConflict("Disposition must preserve the exact waiting request")
        self.waits._current(c, body)  # Run -> policy -> Plan before wait lock
        self.waits._lock(c, self.identity)
        if self.waits._closure(c, self.identity) is not None:
            raise WorkflowConflict("Wait already closed")
        if self._now(c) >= datetime.fromisoformat(body["expires_at"]):
            raise ValueError("WAIT_DEADLINE_EXPIRED")
        frozen = super().freeze(c, inputs)
        # The original action lock may itself have waited. An action accepted
        # after the wait deadline must roll back with its closure, even though
        # the later original Authorization publication also checks eligibility.
        if self._now(c) >= datetime.fromisoformat(body["expires_at"]):
            raise ValueError("WAIT_DEADLINE_EXPIRED")
        self.waits._close(c, self.identity, "SUBMITTED", {"command": inputs})
        return frozen
