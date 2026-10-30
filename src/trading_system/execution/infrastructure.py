"""Durable refusal assessments. No Fill/Order/ledger/consumption write path exists."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from trading_system.execution.application import assess
from trading_system.execution.contracts import (
    DEFINITION,
    AssessmentCommand,
    AuthorizationReader,
    ExecutionPolicyReader,
    MarketReader,
)
from trading_system.governance.application import ExecutionParameters
from trading_system.platform.cas import IntegrityError
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import Claim, WorkflowConflict


def encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def parse(value: dict[str, Any]) -> AssessmentCommand:
    return AssessmentCommand.model_validate_json(encoded(value))


class ExecutionStore:
    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        engine: Engine,
        environment: str,
        approvals: AuthorizationReader,
        markets: MarketReader,
        policies: ExecutionPolicyReader,
        redactor: SecretRedactor,
    ) -> None:
        if environment != "TEST":
            raise ValueError("Rejection stage requires TEST")
        with engine.connect() as c:
            if c.execute(text("SELECT current_database(),current_user")).one() != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Execution database identity mismatch")
        self.engine, self.approvals, self.markets = engine, approvals, markets
        self.policies, self.redactor = policies, redactor

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    def _resolve(
        self,
        c: Connection,
        command: AssessmentCommand,
        *,
        historical: bool = False,
        admission: bool = False,
    ) -> dict[str, Any]:
        self.approvals.fence(
            c,
            command.expected.state_ref.model_dump(),
            decision_ref=command.decision_ref.model_dump(),
        )
        policy = self.policies.read_execution(
            c, command.execution_policy_ref.model_dump(), historical=historical, admission=admission
        )
        decision = self.approvals.read_in(c, command.decision_ref.object_id)
        auth = decision["authorization"]
        if (
            command.decision_ref.version != "1"
            or auth is None
            or command.authorization_ref.model_dump() != auth["authorization_ref"]
            or command.expected.model_dump()
            != {k: auth[k] for k in type(command.expected).model_fields}
            or auth["mode"]["environment"] != "TEST"
            or auth["mode"]["portfolio_mode"] != "SHADOW"
            or auth["applicability"] != "SYNTHETIC_TEST_ONLY"
        ):
            raise ValueError("Exact original synthetic authorization bindings required")
        market = self.markets.read_snapshot(c, command.market_snapshot_ref.model_dump())
        return {
            "command": command.model_dump(mode="json"),
            "authorization": auth,
            "policy": policy,
            "market": market,
        }

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = parse(inputs)
        frozen = self._resolve(c, command, admission=True)
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,14))"),
            {"id": command.execution_id},
        )
        if c.scalar(
            text("SELECT id FROM execution.inputs WHERE id=:id"), {"id": command.execution_id}
        ):
            raise WorkflowConflict("Execution identity already admitted")
        raw = encoded(frozen)
        if self.redactor.redact(raw.decode()) != raw.decode():
            raise ValueError("Secret material refused")
        c.execute(
            text("INSERT INTO execution.inputs VALUES (:id,CAST(:v AS jsonb),:hash)"),
            {
                "id": command.execution_id,
                "v": raw.decode(),
                "hash": hashlib.sha256(raw).hexdigest(),
            },
        )
        return {"assessment_ref": {"object_id": command.execution_id, "version": "1"}}

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        if set(inputs) != {"assessment_ref"} or inputs["assessment_ref"].get("version") != "1":
            raise ValueError("Exact rejection assessment reference required")
        row = (
            c.execute(
                text("SELECT * FROM execution.inputs WHERE id=:id"),
                {"id": inputs["assessment_ref"]["object_id"]},
            )
            .mappings()
            .one()
        )
        frozen = cast(dict[str, Any], row["content"])
        command = parse(frozen["command"])
        if (
            command.execution_id != row["id"]
            or hashlib.sha256(encoded(frozen)).hexdigest() != row["content_hash"]
            or encoded(self._resolve(c, command, historical=historical)) != encoded(frozen)
        ):
            raise IntegrityError("Execution frozen input/Owner mismatch")
        return frozen

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        identity = inputs.get("assessment_ref", {}).get("object_id")
        published = c.scalar(
            text("SELECT id FROM execution.assessments WHERE id=:id"), {"id": identity}
        )
        self._load(c, inputs, historical=published is not None)
        if published is not None:
            self.read_in(c, str(published))

    def _content(
        self, frozen: dict[str, Any], claim: Claim, now: datetime, current: bool
    ) -> dict[str, Any]:
        result = assess(
            ExecutionParameters.model_validate(frozen["policy"]["parameters"]),
            frozen["authorization"],
            frozen["market"],
            now,
            current_authorization=current,
        )
        result.update(
            assessment_ref={"object_id": frozen["command"]["execution_id"], "version": "1"},
            authorization_ref=frozen["authorization"]["authorization_ref"],
            expected=frozen["command"]["expected"],
            policy=frozen["policy"],
            market_snapshot_ref=frozen["command"]["market_snapshot_ref"],
            current_authorization_check=current,
            workflow_run_id=claim.run_id,
            request_id=claim.request_id,
            attempt_id=claim.attempt_id,
            completion_id=claim.completion_id,
        )
        return result

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        old = self.publication(c, claim.completion_id)
        identity = inputs["assessment_ref"]["object_id"]
        if old is not None:
            if old != identity:
                raise IntegrityError("Completion belongs to another assessment")
            return old
        for table in ("assessments", "publications", "outbox"):
            c.execute(text(f"LOCK TABLE execution.{table} IN ROW EXCLUSIVE MODE"))
        frozen = self._load(c, inputs)
        command = parse(frozen["command"])
        current = False
        try:
            self.approvals.authorize(
                c, command.decision_ref.object_id, command.expected.model_dump()
            )
            current = True
        except IntegrityError:
            raise
        except ValueError:
            # This is a refusal assessment, not a way to authorize a new effect.
            # Integrity/DB exceptions are not converted into business success.
            current = False
        evaluated = self._now(c)
        result = self._content(frozen, claim, evaluated, current)
        c.execute(
            text("""INSERT INTO execution.assessments VALUES
            (:id,CAST(:v AS jsonb),:completion,:request,:run,:attempt,:now)"""),
            {
                "id": identity,
                "v": encoded(result).decode(),
                "completion": claim.completion_id,
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": evaluated,
            },
        )
        c.execute(
            text("INSERT INTO execution.publications VALUES (:id,:a,:id,:attempt,:now)"),
            {
                "id": claim.completion_id,
                "a": identity,
                "attempt": claim.attempt_id,
                "now": evaluated,
            },
        )
        c.execute(
            text("INSERT INTO execution.outbox VALUES (:id,:a)"),
            {"id": claim.completion_id, "a": identity},
        )
        return str(identity)

    def read_in(self, c: Connection, identity: str) -> dict[str, Any]:
        row = (
            c.execute(text("SELECT * FROM execution.assessments WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
        frozen = self._load(
            c, {"assessment_ref": {"object_id": identity, "version": "1"}}, historical=True
        )
        claim = Claim(
            row["run_id"],
            row["request_id"],
            row["attempt_id"],
            row["completion_id"],
            OPERATION_NAME,
            0,
            row["evaluated_at"],
        )
        expected = self._content(
            frozen, claim, row["evaluated_at"], row["content"]["current_authorization_check"]
        )
        receipt = (
            c.execute(
                text("""SELECT p.*, q.specification, q.run_id AS request_run,
            a.request_id AS attempt_request
            FROM execution.publications p JOIN execution.outbox o ON o.id=p.id
            AND o.assessment_id=p.assessment_id
            JOIN workflow.requests q ON q.id=:request AND q.completion_id=p.completion_id
            JOIN workflow.attempts a ON a.id=p.attempt_id
            WHERE p.assessment_id=:id"""),
                {"request": row["request_id"], "id": identity},
            )
            .mappings()
            .one()
        )
        if (
            row["content"] != expected
            or receipt["completion_id"] != row["completion_id"]
            or receipt["attempt_id"] != row["attempt_id"]
            or receipt["attempt_request"] != row["request_id"]
            or receipt["request_run"] != row["run_id"]
            or receipt["published_at"] != row["evaluated_at"]
            or receipt["specification"]["definition"] != DEFINITION
            or receipt["specification"]["inputs"]
            != {"assessment_ref": {"object_id": identity, "version": "1"}}
            or receipt["specification"]["admission_specification"]["inputs"] != frozen["command"]
        ):
            raise IntegrityError("Execution refusal publication/provenance mismatch")
        return expected

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT assessment_id FROM execution.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if identity is not None:
            self.read_in(c, str(identity))
        return None if identity is None else str(identity)

    def result(self, identity: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read_in(c, identity)

    def inspect(self, run_id: str) -> list[dict[str, Any]]:
        with self.engine.begin() as c:
            identities = c.scalars(
                text("SELECT id FROM execution.assessments WHERE run_id=:id"), {"id": run_id}
            ).all()
            return [self.read_in(c, identity) for identity in identities]


OPERATION_NAME = "execution.assess-rejection"
