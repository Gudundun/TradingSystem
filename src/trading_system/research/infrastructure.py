"""Research owner adapter; T02 owns all control flow and transaction fences."""

import hashlib
import json
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.model.application import Command
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.clock import verified_timestamp
from trading_system.platform.secrets import SecretRedactor
from trading_system.research.application import assess, aware, check_context
from trading_system.research.contracts import (
    CURRENCY_METHOD,
    DEFINITION,
    METHOD,
    OPERATION,
    PROMPT,
    AssessmentCommand,
    ContextReader,
    ModelReader,
    PolicyReader,
)
from trading_system.workflow.contracts import Claim


def encoded(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class ResearchHistoryReader:
    """Exact published assessment replay on a caller-owned transaction.

    The reader owns no engine and exposes no write method. Production
    :class:`ResearchStore` adds the TEST database identity check, admission
    locks and publication while sharing this exact historical replay.
    """

    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        cas: LocalCAS,
        environment: str,
        contexts: ContextReader,
        policies: PolicyReader,
        models: ModelReader,
        redactor: SecretRedactor,
    ) -> None:
        if environment != "TEST":
            raise ValueError("T08 requires synthetic TEST")
        self.cas = cas
        self.contexts, self.policies, self.models = contexts, policies, models
        self.redactor = redactor

    def _safe(self, value: Any) -> None:
        if self.redactor.redact(value) != value:
            raise ValueError("Secret material refused")

    def _require_history(self, *, historical: bool) -> None:
        if not historical:
            raise ValueError("ResearchHistoryReader requires exact historical replay")

    def _boundary(self, context: dict[str, Any], policy: dict[str, Any]) -> None:
        check_context(context)
        if (
            policy["decision"]["outcome"] != "PASS"
            or policy["input"]["provenance"] != "SYNTHETIC_TEST"
            or policy["input"]["subject_ref"] != {"object_id": "002594.SZ", "version": "1"}
            or aware(policy["input"]["as_of"]) != aware(context["requested_as_of"])
        ):
            raise ValueError("Exact allowed subject/as-of Policy evaluation required")

    def _resolve(
        self, c: Connection, request_id: str, *, historical: bool = False
    ) -> dict[str, Any]:
        self._require_history(historical=historical)
        model = self.models.research_output(c, request_id)
        frozen = model["input"]
        if set(frozen) != {
            "schema_version",
            "context_ref",
            "context",
            "policy",
            "synthetic_proposal",
        } or frozen["schema_version"] not in {"research.model-input@1", "research.model-input@2"}:
            raise ValueError("Exact Research Model input required")
        context = self.contexts.research_context(c, frozen["context_ref"])
        policy = self.policies.research_policy(
            c, frozen["policy"]["evaluation_ref"]["object_id"], historical=historical
        )
        policy = {
            **policy,
            "evaluated_at": verified_timestamp(
                frozen["policy"]["evaluated_at"], policy["evaluated_at"]
            ),
        }
        self._boundary(context, policy)
        if context != frozen["context"] or policy != frozen["policy"]:
            raise IntegrityError("Model input does not match authoritative frozen members")
        if aware(model["created_at"]) < max(
            aware(context["created_at"]), aware(policy["evaluated_at"])
        ) or aware(model["result_at"]) < aware(model["created_at"]):
            raise ValueError("Research input time ordering mismatch")
        # T06 usage contains legitimate input_tokens/output_tokens keys. Inspect
        # serialized receipt values without treating those telemetry keys as secrets.
        self._safe(encoded(model).decode())
        return {
            "method": CURRENCY_METHOD
            if frozen["schema_version"] == "research.model-input@2"
            else METHOD,
            "model": model,
        }

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> tuple[str, dict[str, Any]]:
        if set(inputs) != {"input_snapshot_ref"}:
            raise ValueError("Frozen ResearchInputSnapshot required")
        ref = inputs["input_snapshot_ref"]
        if set(ref) != {"object_id", "version"} or ref["version"] != "1":
            raise ValueError("Exact ResearchInputSnapshotRef required")
        row = (
            c.execute(
                text("SELECT * FROM research.snapshots WHERE id=:id"), {"id": ref["object_id"]}
            )
            .mappings()
            .one()
        )
        raw = self.cas.read(str(row["content_key"]))
        if row["content_hash"] != digest(raw):
            raise IntegrityError("ResearchInputSnapshot mismatch")
        stored = json.loads(raw)
        frozen = self._resolve(c, str(row["model_request_id"]), historical=historical)
        # The Model owner returns independently read DB instants. The Research
        # snapshot owns the spelling originally used in this particular input.
        for key in ("created_at", "result_at"):
            frozen["model"][key] = verified_timestamp(
                stored["model"].get(key), frozen["model"][key]
            )
        if raw != encoded(frozen):
            raise IntegrityError("ResearchInputSnapshot mismatch")
        return str(row["id"]), frozen

    def thesis_assessment(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        """Read an exact published assessment, replaying its historical evidence.

        Historical integrity is not permission for a new downstream publication.
        The consumer supplies its transaction; Research retains all storage ownership.
        """
        if set(ref) != {"object_id", "version"} or ref["version"] != "1":
            raise ValueError("Exact Research AssessmentRef required")
        c = cast(Connection, transaction)
        assessment_id = ref["object_id"]
        if not isinstance(assessment_id, str) or not assessment_id:
            raise ValueError("Assessment identity required")
        return self._assessment(c, assessment_id)

    def _assessment(self, c: Connection, assessment_id: str) -> dict[str, Any]:
        row = (
            c.execute(
                text("""SELECT a.* FROM research.assessments a JOIN research.publications p
            ON p.assessment_id=a.id AND p.completion_id=a.completion_id WHERE a.id=:id"""),
                {"id": assessment_id},
            )
            .mappings()
            .one()
        )
        _, frozen = self._load(
            c,
            {"input_snapshot_ref": {"object_id": row["snapshot_id"], "version": "1"}},
            historical=True,
        )
        replay = assess(
            frozen["model"]["input"]["context"],
            frozen["model"]["response"],
            method=frozen["method"],
        )
        stored = cast(dict[str, Any], row["content"])
        model = frozen["model"]
        expected = {
            "assessment_ref": {"object_id": assessment_id, "version": "1"},
            "input_snapshot_ref": {"object_id": row["snapshot_id"], "version": "1"},
            "context_ref": model["input"]["context_ref"],
            "policy": model["input"]["policy"],
            "model_request_id": model["model_request_id"],
            "model_call_id": model["call_id"],
            "prompt_version": model["prompt_version"],
            "as_of": model["input"]["context"]["requested_as_of"],
            "cutoff_at": model["input"]["context"]["cutoff_at"],
            "generated_at": verified_timestamp(stored.get("generated_at"), row["generated_at"]),
            "trace_id": model["trace_id"],
            "workflow_run_id": row["run_id"],
            "request_id": row["request_id"],
            "attempt_id": row["attempt_id"],
        }
        if any(stored.get(key) != value for key, value in expected.items()):
            raise IntegrityError("Research Assessment provenance mismatch")
        for key, value in replay.items():
            # Publication adds identity/route fields, not business meaning.
            actual = stored[key]
            if key == "claims":
                actual = [{k: v for k, v in item.items() if k != "claim_ref"} for item in actual]
            if key == "requests":
                actual = [{k: item[k] for k in ("kind", "reason", "question")} for item in actual]
            if actual != value:
                raise IntegrityError("Research replay mismatch")
        return stored


class ResearchStore(ResearchHistoryReader):
    """Production Research writer sharing the exact history read path."""

    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        contexts: ContextReader,
        policies: PolicyReader,
        models: ModelReader,
        redactor: SecretRedactor,
    ) -> None:
        super().__init__(cas, environment, contexts, policies, models, redactor)
        with engine.connect() as c:
            if tuple(c.execute(text("SELECT current_database(),current_user")).one()) != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Research database identity mismatch")
        self.engine = engine

    def _require_history(self, *, historical: bool) -> None:
        return None

    def prepare(
        self,
        context_ref: dict[str, Any],
        policy_evaluation_id: str,
        synthetic_proposal: dict[str, Any],
        trace_id: str,
    ) -> Command:
        """Build a T06 input, never call a provider or publish Research authority."""
        with self.engine.begin() as c:
            context = self.contexts.research_context(c, context_ref)
            policy = self.policies.research_policy(c, policy_evaluation_id)
            self._boundary(context, policy)
        model_input = {
            "schema_version": "research.model-input@2"
            if any(
                m["content"]["facts"]["extraction"]["extractor"] == "byd-text-pdf@2"
                for m in context["members"]
            )
            else "research.model-input@1",
            "context_ref": context_ref,
            "context": context,
            "policy": policy,
            "synthetic_proposal": synthetic_proposal,
        }
        self._safe(model_input)
        return Command(
            capability="summarize",
            alias="local-ci",
            prompt_name="research-candidates",
            prompt_version=PROMPT,
            template="SYNTHETIC candidates, not facts: ${input}",
            input=model_input,
            module="research",
            operation=OPERATION,
            trace_id=trace_id,
            mode="research_proposal",
            provider_max_attempts=1,
            synthetic=True,
        )

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = AssessmentCommand.model_validate(inputs)
        # Take maintenance locks before owner reads and timestamps, as in T04.
        c.execute(text("LOCK TABLE research.snapshots IN ROW EXCLUSIVE MODE"))
        frozen = self._resolve(c, command.model_request_id)
        raw = encoded(frozen)
        snapshot_id = str(uuid4())
        c.execute(
            text("""INSERT INTO research.snapshots
            (id,model_request_id,content_key,content_hash,created_at)
            VALUES (:id,:model,:key,:hash,clock_timestamp())"""),
            {
                "id": snapshot_id,
                "model": command.model_request_id,
                "key": self.cas.put_bytes(raw),
                "hash": digest(raw),
            },
        )
        return {"input_snapshot_ref": {"object_id": snapshot_id, "version": "1"}}

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        ref = inputs.get("input_snapshot_ref")
        snapshot_id = ref.get("object_id") if isinstance(ref, dict) else None
        # T02 holds the Run fence in this same transaction. A committed, exact
        # publication is reconciled as history; revocation cannot undo its effect.
        # Without that proof, _load still requires current execution eligibility.
        published = c.scalar(
            text("""SELECT a.id FROM research.assessments a
            JOIN research.publications p ON p.assessment_id=a.id
            WHERE a.snapshot_id=:snapshot AND p.completion_id=a.completion_id"""),
            {"snapshot": snapshot_id},
        )
        self._load(c, inputs, historical=published is not None)

    def publication(self, transaction: object, completion_id: str) -> str | None:
        result = cast(Connection, transaction).scalar(
            text("SELECT assessment_id FROM research.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        return str(result) if result is not None else None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        for table in ("assessments", "publications", "outbox"):
            c.execute(text(f"LOCK TABLE research.{table} IN ROW EXCLUSIVE MODE"))
        snapshot_id, frozen = self._load(c, inputs)
        result = assess(
            frozen["model"]["input"]["context"],
            frozen["model"]["response"],
            method=frozen["method"],
        )
        result_id, publication_id = str(uuid4()), str(uuid4())
        # Server time only after locks, reconciliation and calculation.
        generated_at = cast(datetime, c.scalar(text("SELECT clock_timestamp()")))
        result.update(
            {
                "assessment_ref": {"object_id": result_id, "version": "1"},
                "input_snapshot_ref": inputs["input_snapshot_ref"],
                "context_ref": frozen["model"]["input"]["context_ref"],
                "policy": frozen["model"]["input"]["policy"],
                "model_request_id": frozen["model"]["model_request_id"],
                "model_call_id": frozen["model"]["call_id"],
                "prompt_version": frozen["model"]["prompt_version"],
                "as_of": frozen["model"]["input"]["context"]["requested_as_of"],
                "cutoff_at": frozen["model"]["input"]["context"]["cutoff_at"],
                "generated_at": generated_at.isoformat(),
                "trace_id": frozen["model"]["trace_id"],
                "workflow_run_id": claim.run_id,
                "request_id": claim.request_id,
                "attempt_id": claim.attempt_id,
            }
        )
        for index, item in enumerate(result["claims"]):
            item["claim_ref"] = {"object_id": result_id + ":claim:" + str(index), "version": "1"}
        for index, item in enumerate(result["requests"]):
            item.update(
                {
                    "request_ref": {
                        "object_id": result_id + ":request:" + str(index),
                        "version": "1",
                    },
                    "assessment_ref": result["assessment_ref"],
                    "context_ref": result["context_ref"],
                    "route": "MAIN",
                    "state": "PENDING",
                }
            )
        c.execute(
            text("""INSERT INTO research.assessments
            VALUES (:id,:snapshot,:completion,CAST(:content AS jsonb),
                    :request,:run,:attempt,:now)"""),
            {
                "id": result_id,
                "snapshot": snapshot_id,
                "completion": claim.completion_id,
                "content": encoded(result).decode(),
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": generated_at,
            },
        )
        c.execute(
            text(
                "INSERT INTO research.publications VALUES (:id,:completion,:result,:attempt,:now)"
            ),
            {
                "id": publication_id,
                "completion": claim.completion_id,
                "result": result_id,
                "attempt": claim.attempt_id,
                "now": generated_at,
            },
        )
        c.execute(
            text("INSERT INTO research.outbox VALUES (:id,:result)"),
            {"id": publication_id, "result": result_id},
        )
        return result_id

    def result(self, assessment_id: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.thesis_assessment(c, {"object_id": assessment_id, "version": "1"})

    def inspect(self, run_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            ids = list(
                c.scalars(
                    text("SELECT id FROM research.assessments WHERE run_id=:run"), {"run": run_id}
                )
            )
        return [self.result(str(identity)) for identity in ids]
