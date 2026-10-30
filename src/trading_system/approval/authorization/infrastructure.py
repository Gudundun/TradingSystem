"""Approval on T02: exact parent preflight -> Portfolio Run -> policy -> Plan -> decision.

Only matching durable publication may use historical reconciliation. Historical
actions and receipts cannot publish a fresh authorization after expiry/revocation.
"""

import hashlib
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from trading_system.approval.application import disposition, envelope
from trading_system.approval.contracts import (
    DEFINITION,
    ApprovalCommand,
    ApprovalPolicyReader,
    CalendarReader,
    PlanReader,
    ReplanningApprovalCommand,
)
from trading_system.approval.infrastructure import DisplayStore, encoded
from trading_system.pcr.contracts import PlanSuperseded
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.local_operator import local_principal
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import Claim, WorkflowConflict


def parse(value: dict[str, Any]) -> ApprovalCommand:
    return (
        ReplanningApprovalCommand
        if value.get("contract_version") == "approval.decide@2"
        else ApprovalCommand
    ).model_validate_json(encoded(value))


def comparable_times(value: dict[str, Any]) -> dict[str, Any]:
    """Legacy compatibility for two T13-owned timestamp representations only.

    The stored action and its original byte hash remain untouched. Every other
    field, exact reference and the represented instant still compare exactly.
    """
    result = deepcopy(value)
    for owner, field in (("policy", "activated_at"), ("display", "emitted_at")):
        if result[owner] is not None:
            raw = result[owner][field]
            if not isinstance(raw, str):
                raise IntegrityError("Invalid T13 timestamp representation")
            instant = datetime.fromisoformat(raw)
            if instant.utcoffset() is None:
                raise IntegrityError("T13 timestamp requires explicit UTC offset")
            result[owner][field] = instant.astimezone(UTC).isoformat()
    return result


class ApprovalStore:
    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        plans: PlanReader,
        policies: ApprovalPolicyReader,
        redactor: SecretRedactor,
        calendars: CalendarReader | None = None,
    ) -> None:
        self.displays = DisplayStore(engine, cas, environment, plans, redactor)
        self.engine, self.plans, self.policies, self.redactor = engine, plans, policies, redactor
        self.calendars = calendars

    def fence(
        self,
        transaction: object,
        ref: dict[str, Any],
        *,
        decision_ref: dict[str, Any] | None = None,
    ) -> None:
        plan_ref = None
        if decision_ref is not None:
            if set(decision_ref) != {"object_id", "version"} or decision_ref["version"] != "1":
                raise ValueError("Exact decision required before Run fence")
            stored = cast(Connection, transaction).scalar(
                text("SELECT content FROM approval.decisions WHERE id=:id"),
                {"id": decision_ref["object_id"]},
            )
            auth = None if stored is None else stored["authorization"]
            if auth is None or auth["state_ref"] != ref:
                raise ValueError("Exact Authorization/State binding required before Run fence")
            plan_ref = auth["plan_ref"]
        self.plans.fence(transaction, ref, plan_ref=plan_ref)

    def _lock(self, c: Connection, identity: str) -> None:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id,13))"), {"id": identity})

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    def _resolve(
        self,
        c: Connection,
        command: ApprovalCommand,
        *,
        historical: bool = False,
        admission: bool = False,
    ) -> dict[str, Any]:
        self.plans.fence(c, command.state_ref.model_dump(), plan_ref=command.plan_ref.model_dump())
        policy = self.policies.read_approval(
            c, command.policy_snapshot_ref.model_dump(), historical=historical, admission=admission
        )
        current_plan = command.path == "AUTO" or command.disposition == "APPROVE"
        plan = self.plans.approval_input(
            c, command.plan_ref.model_dump(), historical=historical or not current_plan
        )
        if plan.get("approval_path", command.path) != command.path:
            raise ValueError("Approval path does not match immutable PortfolioRun path")
        replanning = isinstance(command, ReplanningApprovalCommand)
        if (plan["plan"]["contract_version"] == "pcr.plan@2") != replanning or (
            (policy["method"] == "approval.synthetic-replanning-opening@3") != replanning
        ):
            raise ValueError("Explicit matching Plan/Approval/Policy versions required")
        display = None
        if command.display_ref is not None:
            if command.display_ref.version != "1":
                raise ValueError("Exact display version required")
            display = self.displays.read_in(c, command.display_ref.object_id)
        result = {
            "command": command.model_dump(mode="json"),
            "policy": policy,
            "plan_input": plan,
            "display": display,
        }
        if policy["method"] in {
            "approval.synthetic-target-opening@2",
            "approval.synthetic-replanning-opening@3",
        }:
            if self.calendars is None:
                raise ValueError("Target opening requires the calendar Owner port")
            result["opening_calendar"] = self.calendars.read_calendar(
                c, policy["parameters"]["calendar_ref"]
            )
            result["opening_basis"] = self.calendars.read_snapshot(c, plan["plan"]["market_ref"])
        return result

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = parse(inputs)
        frozen = self._resolve(c, command, admission=True)
        self._lock(c, command.decision_id)
        if c.scalar(
            text("SELECT id FROM approval.actions WHERE id=:id"), {"id": command.decision_id}
        ):
            raise WorkflowConflict("Decision identity already admitted under another intake")
        now = self._now(c)
        frozen.update(local_principal=local_principal(), acted_at=now.isoformat())
        disposition(command, frozen)  # action-time permission
        if (
            frozen["display"] is not None
            and datetime.fromisoformat(frozen["display"]["emitted_at"]) > now
        ):
            raise ValueError("Display must precede action")
        if datetime.fromisoformat(frozen["policy"]["activated_at"]) > now:
            raise ValueError("Policy unavailable at action time")
        raw = encoded(frozen)
        if self.redactor.redact(raw.decode()) != raw.decode():
            raise ValueError("Secret material refused")
        c.execute(
            text("INSERT INTO approval.actions VALUES (:id,CAST(:v AS jsonb),:hash,:now)"),
            {
                "id": command.decision_id,
                "v": raw.decode(),
                "hash": hashlib.sha256(raw).hexdigest(),
                "now": now,
            },
        )
        return {"action_ref": {"object_id": command.decision_id, "version": "1"}}

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        if set(inputs) != {"action_ref"} or inputs["action_ref"].get("version") != "1":
            raise ValueError("Exact frozen action ref required")
        row = (
            c.execute(
                text("SELECT * FROM approval.actions WHERE id=:id"),
                {"id": inputs["action_ref"]["object_id"]},
            )
            .mappings()
            .one()
        )
        frozen = cast(dict[str, Any], row["content"])
        command = parse(frozen["command"])
        expected = self._resolve(c, command, historical=historical)
        expected.update(local_principal=frozen["local_principal"], acted_at=frozen["acted_at"])
        if (
            command.decision_id != row["id"]
            or hashlib.sha256(encoded(frozen)).hexdigest() != row["content_hash"]
            or datetime.fromisoformat(frozen["acted_at"]) != row["acted_at"]
            or encoded(comparable_times(expected)) != encoded(comparable_times(frozen))
        ):
            raise IntegrityError("Frozen approval action mismatch")
        disposition(command, frozen)
        if not historical and local_principal() != frozen["local_principal"]:
            raise ValueError("Current OS principal is not the bound operator")
        return frozen

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        identity = inputs.get("action_ref", {}).get("object_id")
        published = c.scalar(
            text("SELECT id FROM approval.decisions WHERE id=:id"), {"id": identity}
        )
        frozen = self._load(c, inputs, historical=published is not None)
        if published is not None:
            self.read_in(c, str(published))
        else:
            envelope(parse(frozen["command"]), frozen, self._now(c))

    def _content(self, frozen: dict[str, Any], claim: Claim, issued: datetime) -> dict[str, Any]:
        issued = issued.astimezone(UTC)
        command = parse(frozen["command"])
        return {
            "contract_version": "approval.decision@1",
            "owner": "approval",
            "decision_ref": {"object_id": command.decision_id, "version": "1"},
            "approval_path": command.path,
            "disposition": disposition(command, frozen),
            "operator": frozen["local_principal"],
            "acted_at": frozen["acted_at"],
            "issued_at": issued.isoformat(),
            "plan_ref": command.plan_ref.model_dump(),
            "action_ref": command.action_ref.model_dump(),
            "state_ref": command.state_ref.model_dump(),
            "policy": frozen["policy"],
            "display_ref": frozen["command"]["display_ref"],
            "authorization": envelope(command, frozen, issued),
            "applicability": "SYNTHETIC_TEST_ONLY",
            "real_investment_eligibility": "UNKNOWN",
            "workflow_run_id": claim.run_id,
            "request_id": claim.request_id,
            "attempt_id": claim.attempt_id,
            "completion_id": claim.completion_id,
        }

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        for table in ("decisions", "envelopes", "publications", "outbox"):
            c.execute(text(f"LOCK TABLE approval.{table} IN ROW EXCLUSIVE MODE"))
        old = self.publication(c, claim.completion_id)
        if old is not None:
            if old != inputs.get("action_ref", {}).get("object_id"):
                raise IntegrityError("Completion belongs to another action")
            return old
        frozen = self._load(c, inputs)
        command = parse(frozen["command"])
        self._lock(c, command.decision_id)
        issued = self._now(c)  # after lifecycle, Plan and publication locks
        content = self._content(frozen, claim, issued)
        c.execute(
            text("""INSERT INTO approval.decisions VALUES
            (:id,CAST(:v AS jsonb),:completion,:request,:run,:attempt,:issued)"""),
            {
                "id": command.decision_id,
                "v": encoded(content).decode(),
                "completion": claim.completion_id,
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "issued": issued,
            },
        )
        auth = content["authorization"]
        if auth is not None:
            c.execute(
                text("INSERT INTO approval.envelopes VALUES (:id,:decision,CAST(:v AS jsonb))"),
                {
                    "id": auth["authorization_ref"]["object_id"],
                    "decision": command.decision_id,
                    "v": encoded(auth).decode(),
                },
            )
        c.execute(
            text("INSERT INTO approval.publications VALUES (:id,:d,:completion,:attempt,:now)"),
            {
                "id": claim.completion_id,
                "d": command.decision_id,
                "completion": claim.completion_id,
                "attempt": claim.attempt_id,
                "now": issued,
            },
        )
        c.execute(
            text("INSERT INTO approval.outbox VALUES (:id,:d)"),
            {"id": claim.completion_id, "d": command.decision_id},
        )
        return command.decision_id

    def read_in(self, c: Connection, identity: str) -> dict[str, Any]:
        row = (
            c.execute(text("SELECT * FROM approval.decisions WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
        frozen = self._load(
            c, {"action_ref": {"object_id": identity, "version": "1"}}, historical=True
        )
        claim = Claim(
            row["run_id"],
            row["request_id"],
            row["attempt_id"],
            row["completion_id"],
            "approval.decide",
            0,
            row["issued_at"],
        )
        expected = self._content(frozen, claim, row["issued_at"])
        receipt = (
            c.execute(
                text("""SELECT q.specification,q.run_id AS request_run,
            a.request_id AS attempt_request,
            pub.published_at,pub.attempt_id FROM approval.publications pub
            JOIN approval.outbox o ON o.id=pub.id AND o.decision_id=pub.decision_id
            JOIN workflow.requests q ON q.id=:request AND q.completion_id=pub.completion_id
            JOIN workflow.attempts a ON a.id=pub.attempt_id
            WHERE pub.decision_id=:id AND pub.completion_id=:completion"""),
                {"request": row["request_id"], "id": identity, "completion": row["completion_id"]},
            )
            .mappings()
            .one()
        )
        stored_auth = c.scalar(
            text("SELECT content FROM approval.envelopes WHERE decision_id=:id"), {"id": identity}
        )
        if (
            row["content"] != expected
            or stored_auth != expected["authorization"]
            or receipt["attempt_id"] != row["attempt_id"]
            or receipt["attempt_request"] != row["request_id"]
            or receipt["request_run"] != row["run_id"]
            or receipt["specification"]["definition"] != DEFINITION
            or receipt["published_at"] != row["issued_at"]
            or receipt["specification"]["inputs"]
            != {"action_ref": {"object_id": identity, "version": "1"}}
            or parse(receipt["specification"]["admission_specification"]["inputs"]).model_dump(
                mode="json"
            )
            != frozen["command"]
        ):
            raise IntegrityError("Approval publication/provenance mismatch")
        return expected

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT decision_id FROM approval.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if identity is not None:
            self.read_in(c, str(identity))
        return None if identity is None else str(identity)

    def result(self, identity: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read_in(c, identity)

    def audit(self, identity: str) -> dict[str, Any]:
        """Historical decision plus immutable revocation; never a current grant."""
        with self.engine.begin() as c:
            decision = self.read_in(c, identity)
            auth = decision["authorization"]
            row = (
                None
                if auth is None
                else c.execute(
                    text("SELECT * FROM approval.revocations WHERE envelope_id=:id"),
                    {"id": auth["authorization_ref"]["object_id"]},
                )
                .mappings()
                .one_or_none()
            )
            revocation = None if row is None else dict(row)
            if revocation is not None:
                revocation["revoked_at"] = revocation["revoked_at"].astimezone(UTC).isoformat()
            return {
                "decision": decision,
                "revocation": revocation,
                "current_eligibility": "NOT_EVALUATED",
                "real_execution_eligibility": "UNKNOWN",
            }

    def inspect(self, run_id: str) -> list[dict[str, Any]]:
        with self.engine.begin() as c:
            identities = c.scalars(
                text("SELECT id FROM approval.decisions WHERE run_id=:id"), {"id": run_id}
            ).all()
            return [self.read_in(c, identity) for identity in identities]

    def authorize(
        self, transaction: object, identity: str, expected: dict[str, Any]
    ) -> dict[str, Any]:
        """Read current TEST eligibility inside the consumer transaction; no Fill/effect."""
        c = cast(Connection, transaction)
        decision = self.read_in(c, identity)
        superseded = None
        try:
            frozen = self._load(c, {"action_ref": {"object_id": identity, "version": "1"}})
        except PlanSuperseded as exc:
            # Retain policy -> Plan -> decision lock order, but never classify a
            # revoked/expired authorization as a pure stale business trigger.
            superseded = exc
        self._lock(c, identity)
        auth = decision["authorization"]
        now = self._now(c)
        if (
            auth is None
            or expected
            != {
                key: auth[key]
                for key in ("plan_ref", "action_ref", "state_ref", "policy_snapshot_ref", "mode")
            }
            or not datetime.fromisoformat(auth["valid_from"])
            <= now
            < datetime.fromisoformat(auth["expires_at"])
            or c.scalar(
                text("SELECT id FROM approval.revocations WHERE envelope_id=:id"),
                {"id": auth["authorization_ref"]["object_id"]},
            )
        ):
            raise ValueError("Invalid, expired, revoked or conflicting Authorization")
        if superseded is not None:
            raise superseded
        disposition(parse(frozen["command"]), frozen)
        return cast(dict[str, Any], auth)

    def revoke(self, identity: str, revocation_id: str, reason: str) -> dict[str, Any]:
        if not reason.strip() or reason != reason.strip() or not revocation_id.strip():
            raise ValueError("Explicit revocation identity/reason required")
        if self.redactor.redact(reason) != reason:
            raise ValueError("Secret material refused")
        with self.engine.begin() as c:
            decision = self.read_in(c, identity)
            if decision["operator"] != local_principal() or decision["authorization"] is None:
                raise ValueError("Only original bound operator may revoke this TEST authorization")
            self._lock(c, identity)
            auth_id = decision["authorization"]["authorization_ref"]["object_id"]
            old = (
                c.execute(
                    text("SELECT * FROM approval.revocations WHERE envelope_id=:id"),
                    {"id": auth_id},
                )
                .mappings()
                .one_or_none()
            )
            if old is not None:
                if (old["id"], old["reason"], old["local_principal"]) != (
                    revocation_id,
                    reason,
                    local_principal(),
                ):
                    raise WorkflowConflict("Revocation content conflict")
                audit = dict(old)
                audit["revoked_at"] = audit["revoked_at"].astimezone(UTC).isoformat()
                return audit
            now = self._now(c)
            c.execute(
                text("INSERT INTO approval.revocations VALUES (:id,:auth,:principal,:reason,:now)"),
                {
                    "id": revocation_id,
                    "auth": auth_id,
                    "principal": local_principal(),
                    "reason": reason,
                    "now": now,
                },
            )
            return {
                "id": revocation_id,
                "envelope_id": auth_id,
                "local_principal": local_principal(),
                "reason": reason,
                "revoked_at": now.isoformat(),
            }

    def operational_grants(self, transaction: object, identity: str) -> list[dict[str, Any]]:
        """Conservative inventory only, not current authorization or a policy replay.

        Planning must reject any unconsumed unexpired grant, even if its current
        eligibility is not established. No upstream policy/head locks are taken.
        """
        c = cast(Connection, transaction)
        rows = c.execute(
            text("""SELECT e.content, d.content AS decision, r.id AS revoked
            FROM approval.envelopes e JOIN approval.decisions d ON d.id=e.decision_id
            JOIN approval.publications p ON p.decision_id=d.id
            JOIN approval.outbox o ON o.id=p.id AND o.decision_id=d.id
            LEFT JOIN approval.revocations r ON r.envelope_id=e.id
            WHERE e.content->'state_ref'->>'object_id'=:id"""),
            {"id": identity},
        ).mappings()
        inventory = list(rows)
        total = c.scalar(
            text(
                "SELECT count(*) FROM approval.envelopes "
                "WHERE content->'state_ref'->>'object_id'=:id"
            ),
            {"id": identity},
        )
        if total != len(inventory):
            raise IntegrityError("Incomplete operational authorization publication")
        result = []
        for row in inventory:
            auth = row["content"]
            if row["decision"]["authorization"] != auth:
                raise IntegrityError("Operational authorization inventory mismatch")
            if row["revoked"] is None:
                result.append(auth)
        return result
