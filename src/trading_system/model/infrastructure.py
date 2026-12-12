"""Fake-only Gateway journal and T02 local publication adapter.

Only the reviewed deterministic Fake is registered. Never install an external
provider in this local-transaction recovery capability.
"""

import json
from dataclasses import asdict
from datetime import datetime
from time import perf_counter
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.model.application import (
    FAKE_ROUTING,
    Command,
    RoutingConfig,
    canonical,
    digest,
    snapshot,
)
from trading_system.model.contracts import (
    DEFINITION,
    OPERATION,
    ModelResponse,
    ProviderReply,
    ProviderRequest,
    Usage,
)
from trading_system.model.fake import FakeProvider
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import Clock
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import Claim, WorkflowConflict


def _safe(value: object, redactor: SecretRedactor) -> None:
    if redactor.redact(value) != value:
        raise ValueError("Secret material refused before snapshot storage")
    if isinstance(value, dict):
        for key, member in value.items():
            if any(s in str(key).lower() for s in ("api_key", "authorization", "private_key")):
                raise ValueError("Secret field refused")
            _safe(member, redactor)
    elif isinstance(value, list):
        for member in value:
            _safe(member, redactor)


def stage(
    engine: Engine,
    cas: LocalCAS,
    command: Command,
    environment: str,
    redactor: SecretRedactor,
    routing: RoutingConfig = FAKE_ROUTING,
) -> dict[str, Any]:
    if environment not in {"DEV", "TEST"}:
        raise ValueError("Fake Gateway refuses PROD")
    content = snapshot(command, routing)
    _safe(content, redactor)
    encoded = canonical(content)
    ref = cas.put_bytes(encoded)
    with engine.begin() as c:
        c.execute(
            text("""INSERT INTO model.prompts(name,version,template_hash)
            VALUES (:name,:version,:hash) ON CONFLICT DO NOTHING"""),
            {
                "name": command.prompt_name,
                "version": command.prompt_version,
                "hash": digest(command.template.encode("utf-8")),
            },
        )
        old = c.scalar(
            text("SELECT template_hash FROM model.prompts WHERE name=:name AND version=:version"),
            {"name": command.prompt_name, "version": command.prompt_version},
        )
        if old != digest(command.template.encode("utf-8")):
            raise WorkflowConflict("Prompt version content conflict")
    return {"snapshot_ref": ref, "snapshot_hash": digest(encoded), "environment": environment}


class GatewayHistoryReader:
    """Exact published local Fake results on a caller-owned transaction.

    The reader owns no engine, opens no connection and exposes no provider or
    write method. The production :class:`GatewayCapability` keeps its database
    identity check, provider and write paths while sharing this exact replay.
    """

    definition = DEFINITION

    def __init__(self, cas: LocalCAS, environment: str, redactor: SecretRedactor) -> None:
        if environment not in {"DEV", "TEST"}:
            raise ValueError("Fake Gateway refuses PROD")
        self.cas, self.environment = cas, environment
        self.redactor = redactor

    def _load(self, inputs: dict[str, Any]) -> tuple[Command, dict[str, Any]]:
        if inputs.get("environment") != self.environment:
            raise ValueError("Gateway environment mismatch")
        encoded = self.cas.read(inputs["snapshot_ref"])
        if digest(encoded) != inputs["snapshot_hash"]:
            raise ValueError("Snapshot hash mismatch")
        content = json.loads(encoded)
        command = Command.model_validate(content["command"])
        # Recover using the exact admitted configuration, never today's alias map.
        routing = RoutingConfig.model_validate_json(canonical(content["routing"]))
        if canonical(snapshot(command, routing)) != encoded:
            raise ValueError("Noncanonical or inconsistent snapshot")
        _safe(content, self.redactor)
        return command, content

    def research_output(self, transaction: object, request_id: str) -> dict[str, Any]:
        """Published Fake result plus exact input/route/Prompt for Research's snapshot."""
        c = cast(Connection, transaction)
        row = (
            c.execute(
                text("""SELECT r.*,o.content,p.call_id,p.created_at AS result_at
            FROM model.results p JOIN model.runs r ON r.id=p.model_run_id
            JOIN model.outcomes o ON o.call_id=p.call_id
            JOIN model.publications b ON b.result_id=p.id WHERE r.id=:id"""),
                {"id": request_id},
            )
            .mappings()
            .one()
        )
        command, frozen = self._load(
            {
                "snapshot_ref": row["snapshot_ref"],
                "snapshot_hash": row["snapshot_hash"],
                "environment": self.environment,
            }
        )
        if (command.module, command.operation, command.prompt_version, command.mode) != (
            "research",
            "research.assess@1",
            "research-candidates@1",
            "research_proposal",
        ):
            raise ValueError("Exact T08 Fake ModelRun required")
        content = row["content"]
        if (content["actual_provider"], content["actual_model"]) != (
            command.provider,
            command.model,
        ) or content["failure"] is not None:
            raise ValueError("Successful actual Fake identity required")
        return {
            "model_request_id": request_id,
            "call_id": row["call_id"],
            "snapshot_ref": row["snapshot_ref"],
            "snapshot_hash": row["snapshot_hash"],
            "prompt_version": command.prompt_version,
            "routing": frozen["routing"],
            "resolved_route": frozen["resolved_route"],
            "actual_provider": content["actual_provider"],
            "actual_model": content["actual_model"],
            "usage": content["usage"],
            "trace_id": command.trace_id,
            "input": command.input,
            "response": content["response"],
            "created_at": row["created_at"].isoformat(),
            "result_at": row["result_at"].isoformat(),
        }


class GatewayCapability(GatewayHistoryReader):
    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        clock: Clock,
        logger: StructuredLogger,
        redactor: SecretRedactor,
    ) -> None:
        super().__init__(cas, environment, redactor)
        with engine.connect() as c:
            if tuple(c.execute(text("SELECT current_database(), current_user")).one()) != (
                f"ai_investment_{environment.lower()}",
                f"ts_{environment.lower()}",
            ):
                raise ValueError("Gateway database identity mismatch")
        self.engine = engine
        self.clock, self.logger = clock, logger
        self.provider = FakeProvider()

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        command, _ = self._load(inputs)
        c = cast(Connection, transaction)
        stored = c.scalar(
            text("SELECT template_hash FROM model.prompts WHERE name=:name AND version=:version"),
            {"name": command.prompt_name, "version": command.prompt_version},
        )
        if stored != digest(command.template.encode("utf-8")):
            raise ValueError("Exact Prompt version unavailable")
        # A different adapter cannot acquire T02's local deterministic retry authority.
        if type(self.provider) is not FakeProvider:
            raise ValueError("Unknown external effect: provider not registered")

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        result = c.scalar(
            text("SELECT result_id FROM model.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        return str(result) if result is not None else None

    def _invoke(self, inputs: dict[str, Any], claim: Claim) -> tuple[str, dict[str, Any]]:
        command, frozen = self._load(inputs)
        # Separate commits retain actual attempts and failures even if publication rolls back.
        with self.engine.begin() as c:
            context = {
                "capability": command.capability,
                "alias": command.alias,
                "requested_provider": command.provider,
                "requested_model": command.model,
                "module": command.module,
                "operation": command.operation,
                "trace_id": command.trace_id,
                "prompt_name": command.prompt_name,
                "prompt_version": command.prompt_version,
                "input_hash": frozen["input_hash"],
                "routing_version": frozen["routing"]["version"],
                "routing_hash": frozen["routing_hash"],
            }
            c.execute(
                text("""INSERT INTO model.runs
                (id,workflow_run_id,snapshot_ref,snapshot_hash,context,created_at)
                VALUES (:id,:run,:ref,:hash,CAST(:context AS jsonb),:now)
                ON CONFLICT DO NOTHING"""),
                {
                    "id": claim.request_id,
                    "run": claim.run_id,
                    "ref": inputs["snapshot_ref"],
                    "hash": inputs["snapshot_hash"],
                    "context": json.dumps(context),
                    "now": self.clock.now(),
                },
            )
            old = (
                c.execute(
                    text("SELECT * FROM model.runs WHERE id=:id FOR UPDATE"),
                    {"id": claim.request_id},
                )
                .mappings()
                .one()
            )
            if (
                old["snapshot_ref"] != inputs["snapshot_ref"]
                or old["context"] != context
                or old["workflow_run_id"] != claim.run_id
            ):
                raise WorkflowConflict("ModelRun content conflict")
        for _ in range(command.provider_max_attempts):
            with self.engine.begin() as c:
                # Serialize a logical request. T02 already holds its workflow run fence.
                c.execute(
                    text("SELECT id FROM model.runs WHERE id=:id FOR UPDATE"),
                    {"id": claim.request_id},
                )
                history = (
                    c.execute(
                        text("""SELECT c.*,o.content FROM model.calls c
                    LEFT JOIN model.outcomes o ON o.call_id=c.id
                    WHERE model_run_id=:id ORDER BY ordinal"""),
                        {"id": claim.request_id},
                    )
                    .mappings()
                    .all()
                )
                for previous in history:
                    outcome = previous["content"]
                    if outcome and outcome["failure"] not in {
                        "PROVIDER_ERROR",
                        "PROVIDER_TIMEOUT",
                        "INTERRUPTED_LOCAL_FAKE",
                    }:
                        return str(previous["id"]), dict(outcome)
                    if outcome is None:
                        # A crashed local invocation keeps its own identity and UNKNOWN
                        # metadata. Only the registered pure Fake permits a fresh call.
                        c.execute(
                            text("""INSERT INTO model.outcomes
                            (call_id,content,recorded_at)
                            VALUES (:id,CAST(:body AS jsonb),:now)"""),
                            {
                                "id": previous["id"],
                                "now": self.clock.now(),
                                "body": json.dumps(self._unknown("INTERRUPTED_LOCAL_FAKE")),
                            },
                        )
                current = [h for h in history if h["workflow_attempt_id"] == claim.attempt_id]
                if len(current) >= command.provider_max_attempts:
                    body = current[-1]["content"] or self._unknown("INTERRUPTED_LOCAL_FAKE")
                    return str(current[-1]["id"]), dict(body)
                call_id = str(uuid4())
                c.execute(
                    text("""INSERT INTO model.calls
                        (id,model_run_id,ordinal,workflow_attempt_id,started_at)
                        VALUES (:id,:run,:ordinal,:attempt,:now)"""),
                    {
                        "id": call_id,
                        "run": claim.request_id,
                        "ordinal": len(history) + 1,
                        "attempt": claim.attempt_id,
                        "now": self.clock.now(),
                    },
                )
            request = ProviderRequest(
                claim.request_id,
                call_id,
                command.prompt_version,
                frozen["rendered_prompt"],
                frozen["input_json"],
                frozen["resolved_route"]["provider"],
                frozen["resolved_route"]["model"],
                command.mode,
            )
            started = perf_counter()
            try:
                reply = self.provider.generate(request)
                elapsed = perf_counter() - started
                result = self._outcome(reply, command, elapsed)
            except Exception:
                elapsed = perf_counter() - started
                result = {
                    **self._unknown("PROVIDER_EXCEPTION"),
                    "latency_seconds": elapsed,
                    "latency_source": "LOCAL_MONOTONIC",
                }
            with self.engine.begin() as c:
                c.execute(
                    text("""INSERT INTO model.outcomes(call_id,content,recorded_at)
                    VALUES (:id,CAST(:content AS jsonb),:now) ON CONFLICT DO NOTHING"""),
                    {"id": call_id, "content": json.dumps(result), "now": self.clock.now()},
                )
                result = dict(
                    c.execute(
                        text("SELECT content FROM model.outcomes WHERE call_id=:id"),
                        {"id": call_id},
                    ).scalar_one()
                )
            self.logger.emit(
                "model",
                OPERATION,
                TraceContext(command.trace_id, claim.run_id, claim.request_id, claim.attempt_id),
                failure_category=result["failure"],
                duration=elapsed,
                details={"call_id": call_id, "phase": "CALL_RECORDED"},
            )
            if result["failure"] not in {"PROVIDER_ERROR", "PROVIDER_TIMEOUT"}:
                return call_id, result
        return call_id, result

    @staticmethod
    def _unknown(failure: str) -> dict[str, Any]:
        return {
            "actual_provider": None,
            "actual_model": None,
            "usage": {
                "input_tokens": None,
                "output_tokens": None,
                "cached_tokens": None,
                "provenance": "UNKNOWN",
                "cost_amount": None,
                "currency": None,
                "pricing_rule_version": None,
                "cost_source": "UNKNOWN",
            },
            "latency_seconds": None,
            "latency_source": "UNKNOWN",
            "failure": failure,
            "response": None,
            "provenance": "DETERMINISTIC_FAKE",
            "external_cost": "UNKNOWN",
        }

    def _outcome(self, reply: ProviderReply, command: Command, elapsed: float) -> dict[str, Any]:
        failure = reply.failure
        if not reply.actual_provider or not reply.actual_model:
            failure = "MISSING_ACTUAL_IDENTITY"
        elif (reply.actual_provider, reply.actual_model) != (command.provider, command.model):
            failure = "IDENTITY_MISMATCH"
        elif reply.truncated:
            failure = "CONTEXT_TRUNCATED"
        elif failure is None and (not isinstance(reply.content, str) or not reply.content):
            failure = "MALFORMED_RESPONSE"
        content = reply.content if failure is None else None
        _safe(content, self.redactor)
        return {
            "actual_provider": reply.actual_provider,
            "actual_model": reply.actual_model,
            "usage": asdict(reply.usage),
            "latency_seconds": elapsed,
            "latency_source": "LOCAL_MONOTONIC",
            "failure": failure,
            "response": content,
            "provenance": "DETERMINISTIC_FAKE",
            "external_cost": "UNKNOWN",
        }

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        previous = self.publication(c, claim.completion_id)
        if previous is not None:
            return previous
        call_id, outcome = self._invoke(inputs, claim)
        if outcome["failure"] is not None:
            # Journal is already committed. T02 records failure/retry separately.
            raise ValueError("Recorded model call failed")
        result_id, publication_id = str(uuid4()), str(uuid4())
        c.execute(
            text("""INSERT INTO model.results
            (id,completion_id,model_run_id,call_id,created_at)
            VALUES (:id,:completion,:run,:call,:now)"""),
            {
                "id": result_id,
                "completion": claim.completion_id,
                "run": claim.request_id,
                "call": call_id,
                "now": self.clock.now(),
            },
        )
        c.execute(
            text("""INSERT INTO model.publications
            (id,completion_id,result_id,attempt_id,published_at)
            VALUES (:id,:completion,:result,:attempt,:now)"""),
            {
                "id": publication_id,
                "completion": claim.completion_id,
                "result": result_id,
                "attempt": claim.attempt_id,
                "now": self.clock.now(),
            },
        )
        c.execute(
            text("INSERT INTO model.outbox(id,result_id) VALUES (:id,:result)"),
            {"id": publication_id, "result": result_id},
        )
        return result_id

    def inspect(self, run_id: str) -> dict[str, Any]:
        # Diagnostic output excludes prompt/input/response values and exception bodies.
        with self.engine.connect() as c:
            rows = c.execute(
                text("""SELECT r.id AS model_run_id,r.context,c.id AS call_id,
                c.workflow_attempt_id,c.ordinal,o.content - 'response' AS telemetry,
                p.id AS result_id FROM model.runs r LEFT JOIN model.calls c ON c.model_run_id=r.id
                LEFT JOIN model.outcomes o ON o.call_id=c.id
                LEFT JOIN model.results p ON p.model_run_id=r.id
                WHERE r.workflow_run_id=:run ORDER BY c.ordinal"""),
                {"run": run_id},
            ).mappings()
            return {"model_calls": [dict(row) for row in rows], "consumer": "NOT_IMPLEMENTED"}

    def response(self, request_id: str) -> ModelResponse | None:
        with self.engine.connect() as c:
            row = (
                c.execute(
                    text("""SELECT r.*,o.content,p.call_id FROM model.results p
                JOIN model.runs r ON r.id=p.model_run_id
                JOIN model.outcomes o ON o.call_id=p.call_id WHERE r.id=:id"""),
                    {"id": request_id},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            self._load(
                {
                    "snapshot_ref": row["snapshot_ref"],
                    "snapshot_hash": row["snapshot_hash"],
                    "environment": self.environment,
                }
            )
            content = row["content"]
            return ModelResponse(
                request_id,
                str(row["call_id"]),
                row["context"]["prompt_version"],
                row["snapshot_ref"],
                row["snapshot_hash"],
                content["response"],
                content["actual_provider"],
                content["actual_model"],
                Usage(**content["usage"]),
            )
