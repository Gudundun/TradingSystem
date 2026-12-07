"""T09 TEST Owner records through T02, without valuation execution or external effects."""

import hashlib
import json
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.clock import verified_timestamp
from trading_system.platform.secrets import SecretRedactor
from trading_system.thesis.application import inspect_assessment, record_declarations
from trading_system.thesis.contracts import (
    DEFINITION,
    AssessmentReader,
    PolicyReader,
    ThesisCommand,
)
from trading_system.workflow.contracts import Claim


def encoded(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


class ThesisHistoryReader:
    """Exact published Thesis history on a caller-owned transaction.

    The reader owns no engine, opens no connection and exposes no write method.
    Callers supply their own read-only repeatable-read transaction and the
    exact CAS used by the source snapshot.
    The production :class:`ThesisStore` keeps the TEST database identity check,
    admission locks and publication while sharing this exact historical replay.
    """

    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        cas: LocalCAS,
        environment: str,
        assessments: AssessmentReader,
        policies: PolicyReader,
        redactor: SecretRedactor,
    ) -> None:
        if environment != "TEST":
            raise ValueError("T09 requires synthetic TEST")
        self.cas = cas
        self.assessments, self.policies, self.redactor = assessments, policies, redactor

    def _require_history(self, *, historical: bool) -> None:
        if not historical:
            raise ValueError("ThesisHistoryReader requires exact historical replay")

    def _resolve(
        self, c: Connection, command: ThesisCommand, *, historical: bool = False
    ) -> dict[str, Any]:
        self._require_history(historical=historical)
        assessment = self.assessments.thesis_assessment(c, command.assessment_ref.model_dump())
        inspection = inspect_assessment(
            self.assessments,
            c,
            command.assessment_ref,
            environment="TEST",
            instrument=assessment["scope"]["instrument"],
            period=assessment["scope"]["period"],
            as_of=assessment["as_of"],
            cutoff_at=assessment["cutoff_at"],
        )
        policy = self.policies.research_policy(
            c, assessment["policy"]["evaluation_ref"]["object_id"], historical=historical
        )
        policy = {
            **policy,
            "evaluated_at": verified_timestamp(
                assessment["policy"]["evaluated_at"], policy["evaluated_at"]
            ),
        }
        if policy != assessment["policy"] or policy["decision"]["outcome"] != "PASS":
            raise IntegrityError("Exact allowed Policy required")
        record_declarations(command, inspection)
        result = {"command": command.model_dump(), "inspection": inspection}
        if self.redactor.redact(encoded(result).decode()) != encoded(result).decode():
            raise ValueError("Secret material refused")
        return result

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> tuple[str, dict[str, Any]]:
        self._require_history(historical=historical)
        if set(inputs) != {"input_snapshot_ref"}:
            raise ValueError("Exact ThesisInputSnapshot required")
        ref = inputs["input_snapshot_ref"]
        if set(ref) != {"object_id", "version"} or ref["version"] != "1":
            raise ValueError("Exact ThesisInputSnapshotRef required")
        row = (
            c.execute(text("SELECT * FROM thesis.snapshots WHERE id=:id"), {"id": ref["object_id"]})
            .mappings()
            .one()
        )
        raw = self.cas.read(str(row["content_key"]))
        if hashlib.sha256(raw).hexdigest() != row["content_hash"]:
            raise IntegrityError("Thesis snapshot digest mismatch")
        frozen = json.loads(raw)
        command = ThesisCommand.model_validate(frozen["command"])
        if (
            row["thesis_id"] != command.thesis_id
            or encoded(self._resolve(c, command, historical=historical)) != raw
        ):
            raise IntegrityError("Thesis actual input mismatch")
        return str(row["id"]), frozen

    def read(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        self._require_history(historical=historical)
        from trading_system.thesis.contracts import AssessmentRef

        thesis_id = AssessmentRef.model_validate(ref).object_id
        c = cast(Connection, transaction)
        row = (
            c.execute(
                text("""SELECT v.* FROM thesis.versions v
            JOIN thesis.publications p ON p.thesis_id=v.id AND p.completion_id=v.completion_id
            WHERE v.id=:id"""),
                {"id": thesis_id},
            )
            .mappings()
            .one()
        )
        _, frozen = self._load(
            c,
            {"input_snapshot_ref": {"object_id": row["snapshot_id"], "version": "1"}},
            historical=historical,
        )
        replay = record_declarations(
            ThesisCommand.model_validate(frozen["command"]), frozen["inspection"]
        )
        replay.update(
            {
                "input_snapshot_ref": {"object_id": row["snapshot_id"], "version": "1"},
                "generated_at": verified_timestamp(
                    row["content"].get("generated_at"), row["generated_at"]
                ),
                "workflow_run_id": row["run_id"],
                "request_id": row["request_id"],
                "attempt_id": row["attempt_id"],
            }
        )
        requirement = c.scalar(
            text("SELECT content FROM thesis.requirements WHERE thesis_id=:id"),
            {"id": thesis_id},
        )
        if row["content"] != replay or requirement != replay["valuation_requirement"]:
            raise IntegrityError("Thesis/Requirement replay mismatch")
        return replay


class ThesisStore(ThesisHistoryReader):
    """Production Thesis writer sharing the exact history read path."""

    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        assessments: AssessmentReader,
        policies: PolicyReader,
        redactor: SecretRedactor,
    ) -> None:
        super().__init__(cas, environment, assessments, policies, redactor)
        with engine.connect() as c:
            if tuple(c.execute(text("SELECT current_database(),current_user")).one()) != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Thesis database identity mismatch")
        self.engine = engine

    def _require_history(self, *, historical: bool) -> None:
        return None

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = ThesisCommand.model_validate(inputs)
        c.execute(text("LOCK TABLE thesis.snapshots IN ROW EXCLUSIVE MODE"))
        frozen = self._resolve(c, command)
        raw = encoded(frozen)
        identity = str(uuid4())
        key = self.cas.put_bytes(raw)
        c.execute(
            text("""INSERT INTO thesis.snapshots
            VALUES (:id,:thesis,:key,:hash,clock_timestamp())"""),
            {
                "id": identity,
                "thesis": command.thesis_id,
                "key": key,
                "hash": hashlib.sha256(raw).hexdigest(),
            },
        )
        return {"input_snapshot_ref": {"object_id": identity, "version": "1"}}

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        ref = inputs.get("input_snapshot_ref")
        snapshot = ref.get("object_id") if isinstance(ref, dict) else None
        published = c.scalar(
            text("""SELECT v.id FROM thesis.versions v
            JOIN thesis.publications p ON p.thesis_id=v.id AND p.completion_id=v.completion_id
            WHERE v.snapshot_id=:id"""),
            {"id": snapshot},
        )
        self._load(c, inputs, historical=published is not None)

    def publication(self, transaction: object, completion_id: str) -> str | None:
        identity = cast(Connection, transaction).scalar(
            text("SELECT thesis_id FROM thesis.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        return str(identity) if identity is not None else None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        for table in ("versions", "requirements", "publications", "outbox"):
            c.execute(text(f"LOCK TABLE thesis.{table} IN ROW EXCLUSIVE MODE"))
        snapshot_id, frozen = self._load(c, inputs)
        command = ThesisCommand.model_validate(frozen["command"])
        result = record_declarations(command, frozen["inspection"])
        generated_at = cast(datetime, c.scalar(text("SELECT clock_timestamp()")))
        result.update(
            {
                "input_snapshot_ref": inputs["input_snapshot_ref"],
                "generated_at": generated_at.isoformat(),
                "workflow_run_id": claim.run_id,
                "request_id": claim.request_id,
                "attempt_id": claim.attempt_id,
            }
        )
        c.execute(
            text("""INSERT INTO thesis.versions VALUES
            (:id,:snapshot,:completion,CAST(:content AS jsonb),:request,:run,:attempt,:now)"""),
            {
                "id": command.thesis_id,
                "snapshot": snapshot_id,
                "completion": claim.completion_id,
                "content": encoded(result).decode(),
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": generated_at,
            },
        )
        requirement = result["valuation_requirement"]
        c.execute(
            text("INSERT INTO thesis.requirements VALUES (:id,:thesis,CAST(:content AS jsonb))"),
            {
                "id": requirement["requirement_ref"]["object_id"],
                "thesis": command.thesis_id,
                "content": encoded(requirement).decode(),
            },
        )
        publication_id = str(uuid4())
        c.execute(
            text("INSERT INTO thesis.publications VALUES (:id,:completion,:thesis,:attempt,:now)"),
            {
                "id": publication_id,
                "completion": claim.completion_id,
                "thesis": command.thesis_id,
                "attempt": claim.attempt_id,
                "now": generated_at,
            },
        )
        c.execute(
            text("INSERT INTO thesis.outbox VALUES (:id,:thesis)"),
            {"id": publication_id, "thesis": command.thesis_id},
        )
        return command.thesis_id

    def result(self, thesis_id: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read(c, {"object_id": thesis_id, "version": "1"}, historical=True)

    def inspect(self, run_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            identities = list(
                c.scalars(text("SELECT id FROM thesis.versions WHERE run_id=:run"), {"run": run_id})
            )
        return [self.result(str(identity)) for identity in identities]
