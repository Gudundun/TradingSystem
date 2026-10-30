"""Main owns causal requests/routes; the original domains retain all authority.

Source facts are historical evidence only. Every new Decision/PC&R dispatch uses
their ordinary current admission/publication checks, never a historical mode.
"""

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from trading_system.approval.contracts import PlanReader
from trading_system.decision.contracts import ReevaluationDecisionReader
from trading_system.execution.contracts import ReevaluationSource
from trading_system.platform.cas import IntegrityError
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import Claim, ExecutionPolicy, WorkflowConflict
from trading_system.workflow.reevaluation_contracts import (
    DEFINITION,
    ReevaluationCommand,
    ReplanningReevaluationCommand,
    validate_replacement,
)


def encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def parse(value: dict[str, Any]) -> ReevaluationCommand:
    return (
        ReplanningReevaluationCommand
        if value.get("contract_version") == "main.reevaluation@2"
        else ReevaluationCommand
    ).model_validate_json(encoded(value))


class ReevaluationStore:
    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        engine: Engine,
        environment: str,
        sources: ReevaluationSource,
        plans: PlanReader,
        decisions: ReevaluationDecisionReader,
        redactor: SecretRedactor,
    ) -> None:
        if environment != "TEST":
            raise ValueError("Reevaluation supports SYNTHETIC TEST only")
        with engine.connect() as c:
            if c.execute(text("SELECT current_database(),current_user")).one() != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Reevaluation database identity mismatch")
        self.engine, self.sources, self.plans = engine, sources, plans
        self.decisions, self.redactor = decisions, redactor

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    def _source(self, c: Connection, command: ReevaluationCommand) -> dict[str, Any]:
        source = self.sources.reevaluation_source(c, command.execution_ref.model_dump())
        old = self.plans.approval_input(c, source["authorization"]["plan_ref"], historical=True)
        proposal = old["plan"]["candidate_ref"]["object_id"]
        if not proposal.endswith(":proposal"):
            raise IntegrityError("Original Plan must identify its exact Decision candidate")
        source["old_decision_id"] = proposal.removesuffix(":proposal")
        if source["execution"].get("stale_base", False):
            replacement = self.plans.approval_input(
                c, source["execution"]["stale_base_ref"], historical=True
            )
            if datetime.fromisoformat(replacement["plan"]["generated_at"]) > datetime.fromisoformat(
                source["execution"]["published_at"]
            ):
                raise IntegrityError("Superseding Plan cannot follow the stale observation")
        validate_replacement(command, source)
        if command.construction is None:
            subject = self.decisions.reevaluation_subject(
                c, command.decision.model_dump(mode="json"), historical=True
            )
            if subject != source["authorization"]["action_scope"]["instrument"]:
                raise ValueError("NO_ACTION must reevaluate the exact original instrument")
        return source

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = parse(inputs)
        source = self._source(c, command)
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:id,20))"),
            {"id": command.execution_ref.object_id},
        )
        if c.scalar(
            text("SELECT id FROM workflow.reevaluation_inputs WHERE execution_id=:id OR id=:new"),
            {"id": command.execution_ref.object_id, "new": command.reevaluation_id},
        ):
            raise WorkflowConflict("Stale fact already has a formal reevaluation request")
        now = self._now(c)
        if datetime.fromisoformat(source["execution"]["published_at"]) > now:
            raise ValueError("Reevaluation cannot precede the actual stale publication")
        if command.decision.expires_at <= now:
            raise ValueError("New Decision declaration already expired")
        frozen = {"command": command.model_dump(mode="json"), "source": source}
        raw = encoded(frozen)
        if self.redactor.redact(raw.decode()) != raw.decode():
            raise ValueError("Secret material refused")
        c.execute(
            text(
                "INSERT INTO workflow.reevaluation_inputs VALUES (:id,:source,CAST(:v AS jsonb),:h)"
            ),
            {
                "id": command.reevaluation_id,
                "source": command.execution_ref.object_id,
                "v": raw.decode(),
                "h": hashlib.sha256(raw).hexdigest(),
            },
        )
        return {"reevaluation_ref": {"object_id": command.reevaluation_id, "version": "1"}}

    def _load(self, c: Connection, inputs: dict[str, Any]) -> dict[str, Any]:
        if set(inputs) != {"reevaluation_ref"} or inputs["reevaluation_ref"].get("version") != "1":
            raise ValueError("Exact formal reevaluation required")
        row = (
            c.execute(
                text("SELECT * FROM workflow.reevaluation_inputs WHERE id=:id"),
                {"id": inputs["reevaluation_ref"]["object_id"]},
            )
            .mappings()
            .one()
        )
        frozen = cast(dict[str, Any], row["content"])
        command = parse(frozen["command"])
        if (
            command.reevaluation_id != row["id"]
            or command.execution_ref.object_id != row["execution_id"]
            or hashlib.sha256(encoded(frozen)).hexdigest() != row["content_hash"]
            or encoded(self._source(c, command)) != encoded(frozen["source"])
        ):
            raise IntegrityError("Reevaluation exact frozen source mismatch")
        return frozen

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        self._load(c, inputs)
        identity = inputs["reevaluation_ref"]["object_id"]
        if c.scalar(text("SELECT id FROM workflow.reevaluations WHERE id=:id"), {"id": identity}):
            self.read_in(c, identity)

    def publish(self, transaction: object, inputs: dict[str, Any], claim: Claim, now: Any) -> str:
        c = cast(Connection, transaction)
        old = self.publication(c, claim.completion_id)
        identity = inputs["reevaluation_ref"]["object_id"]
        if old is not None:
            if old != identity:
                raise IntegrityError("Reevaluation completion mismatch")
            return old
        frozen = self._load(c, inputs)
        command = parse(frozen["command"])
        actual = self._now(c)
        content = {
            "owner": "main",
            "contract_version": command.contract_version,
            "reevaluation_ref": inputs["reevaluation_ref"],
            "state": "REQUESTED",
            "published_at": actual.isoformat(),
            "workflow_run_id": claim.run_id,
            "request_id": claim.request_id,
            "attempt_id": claim.attempt_id,
            "completion_id": claim.completion_id,
        }
        c.execute(
            text("""INSERT INTO workflow.reevaluations VALUES
            (:id,CAST(:v AS jsonb),:completion,:request,:run,:attempt,:now)"""),
            {
                "id": identity,
                "v": encoded(content).decode(),
                "completion": claim.completion_id,
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": actual,
            },
        )
        c.execute(
            text("INSERT INTO workflow.reevaluation_outbox VALUES (:id,:result)"),
            {"id": claim.completion_id, "result": identity},
        )
        return str(identity)

    def read_in(self, c: Connection, identity: str) -> dict[str, Any]:
        frozen = self._load(c, {"reevaluation_ref": {"object_id": identity, "version": "1"}})
        row = (
            c.execute(text("SELECT * FROM workflow.reevaluations WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
        receipt = (
            c.execute(
                text("""SELECT q.specification,q.run_id,a.request_id,o.reevaluation_id
            FROM workflow.requests q JOIN workflow.attempts a ON a.id=:attempt
            JOIN workflow.reevaluation_outbox o ON o.id=q.completion_id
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
        command = parse(frozen["command"])
        expected = {
            "owner": "main",
            "contract_version": command.contract_version,
            "reevaluation_ref": {"object_id": identity, "version": "1"},
            "state": "REQUESTED",
            "published_at": row["published_at"].astimezone(UTC).isoformat(),
            "workflow_run_id": row["run_id"],
            "request_id": row["request_id"],
            "attempt_id": row["attempt_id"],
            "completion_id": row["completion_id"],
        }
        if (
            row["content"] != expected
            or receipt["run_id"] != row["run_id"]
            or receipt["request_id"] != row["request_id"]
            or receipt["reevaluation_id"] != identity
            or receipt["specification"]["definition"] != DEFINITION
            or receipt["specification"]["inputs"]
            != {"reevaluation_ref": expected["reevaluation_ref"]}
            or parse(receipt["specification"]["admission_specification"]["inputs"]).model_dump(
                mode="json"
            )
            != frozen["command"]
        ):
            raise IntegrityError("Reevaluation publication provenance mismatch")
        return {**expected, **frozen}

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT id FROM workflow.reevaluations WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if identity is not None:
            self.read_in(c, str(identity))
        return None if identity is None else str(identity)

    def _decision(
        self, c: Connection, record: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        command = parse(record["command"])
        decision = self.decisions.read(
            c, {"object_id": command.decision.decision_id, "version": "1"}, historical=historical
        )
        route = (
            c.execute(
                text("""SELECT * FROM workflow.reevaluation_routes
            WHERE reevaluation_id=:id AND stage='DECISION'"""),
                {"id": command.reevaluation_id},
            )
            .mappings()
            .one()
        )
        body = route["content"]
        run = (
            c.execute(
                text("SELECT * FROM workflow.runs WHERE intake_key=:key"),
                {"key": route["intake_key"]},
            )
            .mappings()
            .one()
        )
        if (
            hashlib.sha256(encoded(body)).hexdigest() != route["content_hash"]
            or body["inputs"] != command.decision.model_dump(mode="json")
            or run["specification"]["admission_specification"]["inputs"] != body["inputs"]
            or decision["workflow_run_id"] != run["id"]
            or decision["business_outcome"] != command.decision.outcome
            or datetime.fromisoformat(decision["generated_at"])
            < datetime.fromisoformat(record["published_at"])
        ):
            raise IntegrityError("New Decision must follow this exact formal reevaluation route")
        return decision

    def decision_in(self, c: Connection, identity: str) -> dict[str, Any]:
        """Historical result inspection reconciles the exact already-published cause."""
        return self._decision(c, self.read_in(c, identity), historical=True)

    def route(self, identity: str, stage: str, budget: ExecutionPolicy) -> dict[str, Any]:
        """Durably bind exact new inputs before dispatch; repeat returns the same route.

        PC&R receives a fresh actual cutoff for this new request, never an update
        to any historical Decision/Plan timestamp. A lost dispatch is safe to retry.
        """
        if stage not in {"DECISION", "PCR"}:
            raise ValueError("Unknown reevaluation stage")
        with self.engine.begin() as c:
            record = self.read_in(c, identity)
            command = parse(record["command"])
            if stage == "PCR" and command.construction is None:
                raise ValueError("NO_ACTION completes reevaluation without a PC&R route")
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:id,21))"), {"id": identity}
            )
            old = (
                c.execute(
                    text("""SELECT * FROM workflow.reevaluation_routes
                WHERE reevaluation_id=:id AND stage=:stage"""),
                    {"id": identity, "stage": stage},
                )
                .mappings()
                .one_or_none()
            )
            if old is not None:
                body = cast(dict[str, Any], old["content"])
                command = parse(record["command"])
                expected_inputs = command.decision.model_dump(mode="json")
                if stage == "PCR":
                    assert command.construction is not None
                    expected_inputs = command.construction.model_dump(mode="json")
                    expected_inputs["as_of"] = old["created_at"].astimezone(UTC).isoformat()
                if (
                    hashlib.sha256(encoded(body)).hexdigest() != old["content_hash"]
                    or body["budget"] != asdict(budget)
                    or body["intake_key"] != old["intake_key"]
                    or body["intake_key"] != "reevaluation:" + identity + ":" + stage
                    or body["inputs"] != expected_inputs
                ):
                    raise IntegrityError("Reevaluation route identity/budget mismatch")
                return body
            now = self._now(c)
            if now < datetime.fromisoformat(record["published_at"]):
                raise ValueError("Route cannot precede reevaluation")
            command = parse(record["command"])
            inputs = command.decision.model_dump(mode="json")
            if stage == "PCR":
                decision = self._decision(c, record)
                if datetime.fromisoformat(decision["generated_at"]) > now:
                    raise IntegrityError("New Decision must follow this formal reevaluation route")
                assert command.construction is not None
                inputs = command.construction.model_dump(mode="json")
                inputs["as_of"] = now.isoformat()
            body = {
                "intake_key": "reevaluation:" + identity + ":" + stage,
                "inputs": inputs,
                "budget": asdict(budget),
            }
            c.execute(
                text("""INSERT INTO workflow.reevaluation_routes VALUES
                (:id,:stage,:key,CAST(:v AS jsonb),:hash,:now)"""),
                {
                    "id": identity,
                    "stage": stage,
                    "key": body["intake_key"],
                    "v": encoded(body).decode(),
                    "hash": hashlib.sha256(encoded(body)).hexdigest(),
                    "now": now,
                },
            )
            return body
