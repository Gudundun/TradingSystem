"""Learning-owned T02 admission freeze, atomic result/outbox and exact readback."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.learning.application import evaluate, instant
from trading_system.learning.contracts import EvaluationHorizon, ReviewFacts
from trading_system.learning.infrastructure import ReviewArtifacts, encoded
from trading_system.learning.workflow_contracts import (
    DEFINITION,
    OPERATION,
    OperationCommand,
    parse,
)
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.clock import FixedClock
from trading_system.platform.secrets import SecretRedactor
from trading_system.thesis.contracts import AssessmentRef
from trading_system.workflow.contracts import Claim, WorkflowConflict


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value)).hexdigest()


def business_key(command: OperationCommand) -> str:
    if command.horizon is not None:
        return "DECLARE:" + digest([command.horizon.horizon_id, command.horizon.version])
    return command.kind + ":" + digest(command.model_dump(mode="json", exclude={"operation_id"}))


class LearningHistoryReader:
    """Read published Learning authority in the caller's exact transaction and CAS.

    This reader contains the Learning Owner's original read path. It opens no
    connection, starts no transaction, writes no row and grants no current
    eligibility. A recovery caller supplies its own repeatable-read, read-only
    connection and the exact admitted LocalCAS from the same closed source.
    """

    def __init__(self, cas: LocalCAS) -> None:
        self.cas = cas

    def _load(
        self, c: Connection, inputs: dict[str, Any]
    ) -> tuple[dict[str, Any], datetime | None]:
        if set(inputs) != {"learning_input_ref"}:
            raise ValueError("Exact frozen Learning input reference required")
        ref = AssessmentRef.model_validate(inputs["learning_input_ref"])
        if ref.version != "1":
            raise ValueError("Exact Learning input version 1 required")
        row = (
            c.execute(text("SELECT * FROM learning.inputs WHERE id=:id"), {"id": ref.object_id})
            .mappings()
            .one()
        )
        raw = self.cas.read(row["content_key"])
        frozen: dict[str, Any] = json.loads(raw)
        command = parse(frozen["command"])
        if (
            hashlib.sha256(raw).hexdigest() != row["content_hash"]
            or command.operation_id != ref.object_id
            or command.kind != row["kind"]
            or command.model_dump(mode="json") != row["command"]
            or business_key(command) != row["business_key"]
            or instant(frozen["frozen_at"]) != row["frozen_at"]
        ):
            raise IntegrityError("Learning frozen input identity/hash mismatch")
        body = frozen["body"]
        declaration_deadline = command.horizon.start_at if command.horizon else None
        if command.kind == "REVIEW":
            assert command.review is not None and command.horizon_ref is not None
            declared = self.read_in(c, command.horizon_ref.model_dump())
            if (
                declared["kind"] != "DECLARE"
                or declared["body"]["horizon_key"] != command.review.horizon_key
            ):
                raise IntegrityError("Frozen Review declaration mismatch")
            horizon = EvaluationHorizon.model_validate_json(encoded(body["protocol"]))
            if declared["body"]["declaration"]["horizon"] != horizon.model_dump(mode="json"):
                raise IntegrityError("Review protocol differs from authoritative horizon")
            receipt = declared["body"]["declaration"]
            if any(
                body["input_snapshot"][k] != receipt[k]
                for k in ("initial_state", "original_plan", "baseline_market")
            ):
                raise IntegrityError("Review changed predeclared inputs")
            replay = evaluate(
                horizon, command.review, body["input_snapshot"], instant(frozen["frozen_at"])
            )
            replay["publication_status"] = "AUTHORITATIVE_T02_PUBLICATION"
            if replay != body:
                raise IntegrityError("Learning evaluation replay mismatch")
        elif command.kind == "DECLARE":
            assert command.horizon is not None
            receipt = body["declaration"]
            if (
                receipt["horizon"] != command.horizon.model_dump(mode="json")
                or receipt["declared_at"] != frozen["frozen_at"]
                or self.cas.read(body["horizon_key"]) != encoded(receipt)
                or instant(frozen["frozen_at"]) > command.horizon.start_at
            ):
                raise IntegrityError("Learning declaration replay mismatch")
            if command.predecessor_ref is not None:
                previous = self.read_in(c, command.predecessor_ref.model_dump())
                old = EvaluationHorizon.model_validate_json(
                    encoded(previous["body"]["declaration"]["horizon"])
                )
                if (
                    previous["kind"] != "DECLARE"
                    or previous["body"]["horizon_key"] != command.horizon.supersedes_key
                    or old.horizon_id != command.horizon.horizon_id
                    or old.version + 1 != command.horizon.version
                    or old.initial_state_ref != command.horizon.initial_state_ref
                    or old.original_plan_ref != command.horizon.original_plan_ref
                    or not instant(previous["generated_at"])
                    <= instant(frozen["frozen_at"])
                    <= old.start_at
                ):
                    raise IntegrityError("Learning predecessor authority/lineage mismatch")
                declaration_deadline = min(command.horizon.start_at, old.start_at)
        else:
            assert command.source_review_ref is not None
            source = self.read_in(c, command.source_review_ref.model_dump())
            expected = {
                "contract_version": "learning.change-proposal@1",
                "source_review_ref": command.source_review_ref.model_dump(),
                "source_review_hash": digest(source),
                "finding_index": 0,
                "kind": command.change_kind,
                "reason": command.reason,
                "status": "PROPOSED_UNVALIDATED",
                "activation_authority": False,
                "required_next_owner": "Governance",
            }
            if (
                source["kind"] != "REVIEW"
                or body != expected
                or instant(source["generated_at"]) > instant(frozen["frozen_at"])
            ):
                raise IntegrityError("Learning ChangeProposal source mismatch")
        return frozen, declaration_deadline

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        result = c.scalar(
            text("SELECT result_id FROM learning.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if result is not None:
            self.read_in(c, {"object_id": result, "version": "1"})
        return str(result) if result is not None else None

    def _content(
        self, frozen: dict[str, Any], run: str, request: str, attempt: str, generated: datetime
    ) -> dict[str, Any]:
        command = parse(frozen["command"])
        return {
            "owner": "learning",
            "contract_version": "learning.result@1",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "kind": command.kind,
            "result_ref": {"object_id": command.operation_id, "version": "1"},
            "input_snapshot_ref": {"object_id": command.operation_id, "version": "1"},
            "body": frozen["body"],
            "frozen_at": frozen["frozen_at"],
            "workflow_run_id": run,
            "request_id": request,
            "attempt_id": attempt,
            "generated_at": generated.astimezone(UTC).isoformat(),
            "production_activation": False,
            "execution_authority": False,
        }

    def read_in(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        exact = AssessmentRef.model_validate(ref)
        if exact.version != "1":
            raise ValueError("Exact Learning result version 1 required")
        row = (
            c.execute(text("SELECT * FROM learning.results WHERE id=:id"), {"id": exact.object_id})
            .mappings()
            .one()
        )
        frozen, deadline = self._load(c, {"learning_input_ref": exact.model_dump()})
        expected = self._content(
            frozen, row["run_id"], row["request_id"], row["attempt_id"], row["generated_at"]
        )
        pub = (
            c.execute(
                text("""SELECT p.*,o.result_id AS outbox_result,
            q.specification,q.operation,q.completion_id AS request_completion,
            q.run_id AS request_run,
            r.specification AS run_specification,
            a.request_id AS attempt_request FROM learning.publications p
            JOIN learning.outbox o ON o.id=p.id
            JOIN workflow.requests q ON q.id=p.request_id
            JOIN workflow.runs r ON r.id=q.run_id
            JOIN workflow.attempts a ON a.id=p.attempt_id WHERE p.result_id=:id"""),
                {"id": exact.object_id},
            )
            .mappings()
            .one()
        )
        command = parse(frozen["command"])
        if (
            row["content"] != expected
            or row["content_hash"] != digest(expected)
            or pub["outbox_result"] != exact.object_id
            or pub["request_id"] != row["request_id"]
            or pub["attempt_id"] != row["attempt_id"]
            or pub["attempt_request"] != row["request_id"]
            or pub["published_at"] != row["generated_at"]
            or pub["request_run"] != row["run_id"]
            or pub["completion_id"] != pub["request_completion"]
            or pub["specification"]["definition"] != DEFINITION
            or pub["operation"] != OPERATION
            or pub["run_specification"] != pub["specification"]
            or pub["specification"]["environment"] != "TEST"
            or row["generated_at"] < instant(frozen["frozen_at"])
            or pub["specification"]["inputs"] != {"learning_input_ref": exact.model_dump()}
            or pub["specification"]["admission_specification"]["inputs"]
            != command.model_dump(mode="json")
        ):
            raise IntegrityError("Learning publication/Owner provenance mismatch")
        if command.horizon is not None:
            if deadline is None or row["generated_at"] > deadline:
                raise IntegrityError("Authoritative horizon was published after observation began")
            registered = (
                c.execute(
                    text("SELECT * FROM learning.horizons WHERE declaration_id=:id"),
                    {"id": exact.object_id},
                )
                .mappings()
                .one()
            )
            if (registered["horizon_id"], registered["version"], registered["horizon_key"]) != (
                command.horizon.horizon_id,
                command.horizon.version,
                expected["body"]["horizon_key"],
            ):
                raise IntegrityError("Authoritative horizon registry mismatch")
        return expected


class LearningStore(LearningHistoryReader):
    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        facts: ReviewFacts,
        redactor: SecretRedactor,
    ) -> None:
        if environment != "TEST":
            raise ValueError("Learning formal operations support SYNTHETIC TEST only")
        with engine.connect() as c:
            if tuple(c.execute(text("SELECT current_database(),current_user")).one()) != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Learning database identity mismatch")
        super().__init__(cas)
        self.engine, self.facts, self.redactor = engine, facts, redactor

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    def _service(self, now: datetime) -> ReviewArtifacts:
        return ReviewArtifacts("TEST", self.cas, FixedClock(now), self.facts)

    def _resolve(self, c: Connection, command: OperationCommand, now: datetime) -> dict[str, Any]:
        service = self._service(now)
        if command.kind == "DECLARE":
            assert command.horizon is not None
            horizon = command.horizon
            if command.predecessor_ref is not None:
                previous = self.read_in(c, command.predecessor_ref.model_dump())
                if (
                    previous["kind"] != "DECLARE"
                    or previous["body"]["horizon_key"] != horizon.supersedes_key
                    or instant(previous["generated_at"]) > now
                ):
                    raise ValueError("Horizon revision requires its authoritative predecessor")
            receipt = service.declaration(c, horizon)
            key = self.cas.put_bytes(encoded(receipt))
            return {
                "declaration": receipt,
                "horizon_key": key,
                "production_activation": False,
                "execution_authority": False,
            }
        if command.kind == "REVIEW":
            assert command.review is not None and command.horizon_ref is not None
            declared = self.read_in(c, command.horizon_ref.model_dump())
            if (
                declared["kind"] != "DECLARE"
                or declared["body"]["horizon_key"] != command.review.horizon_key
                or instant(declared["generated_at"]) > now
            ):
                raise ValueError("Review requires the exact authoritative horizon, not an artifact")
            result = service.review_content(c, command.review)
            if instant(declared["generated_at"]) > instant(result["protocol"]["start_at"]):
                raise ValueError("Authoritative declaration must precede observation")
            result["publication_status"] = "AUTHORITATIVE_T02_PUBLICATION"
            return result
        assert command.source_review_ref is not None
        source = self.read_in(c, command.source_review_ref.model_dump())
        if source["kind"] != "REVIEW" or instant(source["generated_at"]) > now:
            raise ValueError("ChangeProposal requires an authoritative ReviewCase")
        return {
            "contract_version": "learning.change-proposal@1",
            "source_review_ref": command.source_review_ref.model_dump(),
            "source_review_hash": digest(source),
            "finding_index": 0,
            "kind": command.change_kind,
            "reason": command.reason,
            "status": "PROPOSED_UNVALIDATED",
            "activation_authority": False,
            "required_next_owner": "Governance",
        }

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = parse(inputs)
        key = business_key(command)
        # Business identity precedes any source reads. A second intake cannot
        # silently create a second authority for the same declared review.
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,32))"), {"key": key})
        if (
            c.scalar(
                text("SELECT id FROM learning.inputs WHERE id=:id OR business_key=:key"),
                {"id": command.operation_id, "key": key},
            )
            is not None
        ):
            raise WorkflowConflict("Learning operation/business identity already admitted")
        now = self._now(c)
        body = self._resolve(c, command, now)
        frozen = {
            "command": command.model_dump(mode="json"),
            "body": body,
            "frozen_at": now.isoformat(),
        }
        raw = encoded(frozen)
        if self.redactor.redact(raw.decode()) != raw.decode():
            raise ValueError("Sensitive Learning input refused")
        c.execute(
            text("""INSERT INTO learning.inputs
            (id,kind,business_key,command,content_key,content_hash,frozen_at)
            VALUES (:id,:kind,:business,CAST(:command AS jsonb),:key,:hash,:now)"""),
            {
                "id": command.operation_id,
                "kind": command.kind,
                "business": key,
                "command": encoded(command.model_dump(mode="json")).decode(),
                "key": self.cas.put_bytes(raw),
                "hash": hashlib.sha256(raw).hexdigest(),
                "now": now,
            },
        )
        return {"learning_input_ref": {"object_id": command.operation_id, "version": "1"}}

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        frozen, _ = self._load(c, inputs)
        command = parse(frozen["command"])
        published = c.scalar(
            text("SELECT id FROM learning.results WHERE id=:id"), {"id": command.operation_id}
        )
        if published is not None:
            self.read_in(c, {"object_id": published, "version": "1"})
        elif self._resolve(c, command, instant(frozen["frozen_at"])) != frozen["body"]:
            raise IntegrityError("Learning exact Owner inputs changed before publication")

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        previous = self.publication(c, claim.completion_id)
        if previous is not None:
            return previous
        # Locks precede the business publication timestamp; Runtime independently
        # fences the lease again after this entire transaction-local method.
        for table in ("results", "publications", "outbox", "horizons"):
            c.execute(text(f"LOCK TABLE learning.{table} IN ROW EXCLUSIVE MODE"))
        frozen, deadline = self._load(c, inputs)
        command = parse(frozen["command"])
        generated = self._now(c)
        if generated < instant(frozen["frozen_at"]):
            raise ValueError("Publication cannot precede frozen inputs")
        if deadline is not None and generated > deadline:
            raise ValueError("Horizon publication after observation start refused")
        content = self._content(frozen, claim.run_id, claim.request_id, claim.attempt_id, generated)
        c.execute(
            text("""INSERT INTO learning.results
            (id,content,content_hash,request_id,attempt_id,run_id,generated_at)
            VALUES (:id,CAST(:content AS jsonb),:hash,:request,:attempt,:run,:now)"""),
            {
                "id": command.operation_id,
                "content": encoded(content).decode(),
                "hash": digest(content),
                "request": claim.request_id,
                "attempt": claim.attempt_id,
                "run": claim.run_id,
                "now": generated,
            },
        )
        publication = str(uuid4())
        c.execute(
            text("""INSERT INTO learning.publications
            (id,completion_id,result_id,request_id,attempt_id,published_at)
            VALUES (:id,:completion,:result,:request,:attempt,:now)"""),
            {
                "id": publication,
                "completion": claim.completion_id,
                "result": command.operation_id,
                "request": claim.request_id,
                "attempt": claim.attempt_id,
                "now": generated,
            },
        )
        c.execute(
            text("INSERT INTO learning.outbox VALUES (:id,:result)"),
            {"id": publication, "result": command.operation_id},
        )
        if command.horizon is not None:
            c.execute(
                text("INSERT INTO learning.horizons VALUES (:id,:v,:declaration,:key)"),
                {
                    "id": command.horizon.horizon_id,
                    "v": command.horizon.version,
                    "declaration": command.operation_id,
                    "key": frozen["body"]["horizon_key"],
                },
            )
        return command.operation_id

    def result(self, ref: dict[str, Any]) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read_in(c, ref)

    def results(self, transaction: object, run_id: str) -> list[dict[str, Any]]:
        c = cast(Connection, transaction)
        ids = c.scalars(
            text("SELECT id FROM learning.results WHERE run_id=:id ORDER BY id"), {"id": run_id}
        )
        return [self.read_in(c, {"object_id": identity, "version": "1"}) for identity in ids]
