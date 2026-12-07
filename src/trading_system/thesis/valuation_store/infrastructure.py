"""T02 local capabilities: commit actual valuation execution, then finalize its Branch."""

import hashlib
import json
from datetime import datetime
from typing import Any, Literal, cast
from uuid import uuid4

from sqlalchemy import Connection, text

from trading_system.platform.cas import IntegrityError
from trading_system.platform.clock import verified_timestamp
from trading_system.thesis.contracts import AssessmentRef
from trading_system.thesis.infrastructure import ThesisHistoryReader, ThesisStore, encoded
from trading_system.thesis.valuation import calculate
from trading_system.thesis.valuation_contracts import (
    BRANCH_DEFINITION,
    EXEC_DEFINITION,
    METHOD_REF,
    PARAMETER_REF,
    SCENARIO_REF,
    FinalizeCommand,
    ValuationCommand,
)
from trading_system.workflow.contracts import Claim


def numeric_result(execution: dict[str, Any]) -> dict[str, Any]:
    return {
        **execution["calculation"],
        "contract_version": "valuation.result@1",
        **{
            key: execution[key]
            for key in (
                "result_ref",
                "execution_ref",
                "input_snapshot_ref",
                "thesis_ref",
                "requirement_ref",
                "assessment_ref",
                "evidence_refs",
                "policy",
                "gateway",
                "as_of",
                "cutoff_at",
                "generated_at",
                "applicability",
                "consumer_acceptance",
                "investment_value",
            )
        },
    }


def branch_content(
    execution: dict[str, Any],
    identity: str,
    snapshot: str,
    run: str,
    request: str,
    attempt: str,
    generated: datetime,
) -> dict[str, Any]:
    result_ref = execution["result_ref"]
    return {
        "branch_ref": {"object_id": identity, "version": "1"},
        "outcome": "FORMED" if result_ref else "BUSINESS_NOT_ESTIMABLE",
        "execution_ref": execution["execution_ref"],
        "result_ref": result_ref,
        "requirement_ref": execution["requirement_ref"],
        "input_snapshot_ref": {"object_id": snapshot, "version": "1"},
        "generated_at": generated.isoformat(),
        "workflow_run_id": run,
        "request_id": request,
        "attempt_id": attempt,
        "business_completed": True,
        "consumer_acceptance": "UNKNOWN",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "investment_value": "UNKNOWN",
    }


def evaluate(
    command: ValuationCommand, thesis: dict[str, Any], assessment: dict[str, Any]
) -> dict[str, Any]:
    if (
        thesis["thesis_ref"] != command.thesis_ref.model_dump()
        or thesis["valuation_requirement"]["requirement_ref"]
        != command.requirement_ref.model_dump()
        or command.profit_ref.model_dump() not in assessment["evidence_refs"]
    ):
        raise ValueError("Exact Thesis/Requirement/actual EvidenceRefs required")
    necessity = thesis["valuation_requirement"]["necessity"]
    outcome: dict[str, Any] = {
        "necessity": necessity,
        "technical_state": "NOT_RUN",
        "outcome": None,
        "business_completed": False,
        "result_ref": None,
        "branch_ref": None,
        "reason": "EXPLICIT_REQUIREMENT_NOT_NUMERIC_EXECUTION",
        "method_ref": METHOD_REF.copy(),
        "parameter_ref": PARAMETER_REF.copy(),
        "scenario_ref": SCENARIO_REF.copy(),
        "valuation_model_run_ref": None,
    }
    if command.bne_assertion is not None:
        assertion = command.bne_assertion
        refs = [r.model_dump() for r in assertion.evidence_refs]
        if (
            necessity != "REQUIRED"
            or assertion.assessment_ref.model_dump() != assessment["assessment_ref"]
            or len({(r["object_id"], r["version"]) for r in refs}) != len(refs)
            or command.profit_ref.model_dump() not in refs
            or any(r not in assessment["evidence_refs"] for r in refs)
        ):
            raise ValueError("BNE declaration must bind this exact required TEST case")
        outcome.update(
            technical_state="SUCCEEDED",
            outcome="BUSINESS_NOT_ESTIMABLE",
            reason="VALIDATED_SYNTHETIC_OPERATOR_ASSERTION",
            assertion=assertion.model_dump(),
        )
    elif necessity == "REQUIRED":
        calculation = calculate(assessment, command.profit_ref.model_dump())
        outcome.update(
            technical_state="SUCCEEDED", calculation=calculation, reason=calculation["reason"]
        )
    return outcome


class ValuationHistoryReader:
    """Exact published Valuation history on a caller-owned transaction.

    The reader owns no engine, opens no connection and exposes no write method.
    It reuses the production Branch/execution replay unchanged; the caller
    supplies its read-only repeatable-read transaction, exact CAS and the
    upstream Thesis history reader.
    """

    environment = "TEST"

    def __init__(self, theses: ThesisHistoryReader, phase: Literal["EXECUTE", "FINALIZE"]) -> None:
        self.theses, self.phase = theses, phase
        self.cas = theses.cas
        self.definition = EXEC_DEFINITION if phase == "EXECUTE" else BRANCH_DEFINITION

    def _require_history(self, *, historical: bool) -> None:
        if not historical:
            raise ValueError("ValuationHistoryReader requires exact historical replay")

    def _execute_reader(self) -> ValuationHistoryReader:
        return ValuationHistoryReader(self.theses, "EXECUTE")

    def _resolve(
        self, c: Connection, command: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        self._require_history(historical=historical)
        if self.phase == "FINALIZE":
            finalize = FinalizeCommand.model_validate(command)
            execution = self._execution(c, finalize.execution_ref.object_id, historical=historical)
            if execution["result_ref"] is None and execution["outcome"] != "BUSINESS_NOT_ESTIMABLE":
                raise ValueError("No completed numerical Result or validated BNE execution")
            return {"command": finalize.model_dump(), "execution": execution}
        parsed = ValuationCommand.model_validate(command)
        thesis = self.theses.read(c, parsed.thesis_ref.model_dump(), historical=historical)
        assessment = self.theses.assessments.thesis_assessment(c, thesis["assessment_ref"])
        evaluate(parsed, thesis, assessment)
        frozen = {
            "command": parsed.model_dump(),
            "thesis": thesis,
            "assessment": assessment,
            "method_ref": METHOD_REF.copy(),
            "parameter_ref": PARAMETER_REF.copy(),
            "parameter": {"multiple": "10", "dimension": "DIMENSIONLESS"},
            "scenario_ref": SCENARIO_REF.copy(),
        }
        if self.theses.redactor.redact(encoded(frozen).decode()) != encoded(frozen).decode():
            raise ValueError("Secret material refused")
        return frozen

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> tuple[str, dict[str, Any]]:
        self._require_history(historical=historical)
        if set(inputs) != {"input_snapshot_ref"}:
            raise ValueError("Actual ValuationInputSnapshot required")
        ref = AssessmentRef.model_validate(inputs["input_snapshot_ref"])
        row = (
            c.execute(
                text("SELECT * FROM thesis.valuation_inputs WHERE id=:id"), {"id": ref.object_id}
            )
            .mappings()
            .one()
        )
        raw = self.cas.read(str(row["content_key"]))
        if row["phase"] != self.phase or hashlib.sha256(raw).hexdigest() != row["content_hash"]:
            raise IntegrityError("Valuation snapshot phase/digest mismatch")
        frozen = json.loads(raw)
        if encoded(self._resolve(c, frozen["command"], historical=historical)) != raw:
            raise IntegrityError("Valuation actual input mismatch")
        return ref.object_id, frozen

    def _execution_content(
        self,
        frozen: dict[str, Any],
        identity: str,
        snapshot: str,
        run: str,
        request: str,
        attempt: str,
        generated: datetime,
    ) -> dict[str, Any]:
        command = ValuationCommand.model_validate(frozen["command"])
        outcome = evaluate(command, frozen["thesis"], frozen["assessment"])
        if outcome.get("calculation", {}).get("state") == "CALCULATED":
            outcome["result_ref"] = {"object_id": identity + ":result", "version": "1"}
        return {
            **outcome,
            "execution_ref": {"object_id": identity, "version": "1"},
            "input_snapshot_ref": {"object_id": snapshot, "version": "1"},
            "thesis_ref": command.thesis_ref.model_dump(),
            "requirement_ref": command.requirement_ref.model_dump(),
            "assessment_ref": frozen["assessment"]["assessment_ref"],
            "evidence_refs": frozen["assessment"]["evidence_refs"],
            "policy": frozen["thesis"]["policy"],
            "gateway": frozen["thesis"]["gateway"],
            "as_of": frozen["thesis"]["as_of"],
            "cutoff_at": frozen["thesis"]["cutoff_at"],
            "applicability": "SYNTHETIC_TEST_ONLY",
            "consumer_acceptance": "UNKNOWN",
            "workflow_run_id": run,
            "request_id": request,
            "attempt_id": attempt,
            "generated_at": generated.isoformat(),
            "investment_value": "UNKNOWN",
        }

    def _execution(self, c: Connection, identity: str, *, historical: bool) -> dict[str, Any]:
        row = (
            c.execute(
                text("""SELECT e.* FROM thesis.valuation_executions e
            JOIN thesis.valuation_publications p ON p.execution_id=e.id
            AND p.completion_id=e.completion_id AND p.snapshot_id=e.snapshot_id
            WHERE e.id=:id AND p.branch_id IS NULL"""),
                {"id": identity},
            )
            .mappings()
            .one()
        )
        execute = self if self.phase == "EXECUTE" else self._execute_reader()
        snapshot, frozen = execute._load(
            c,
            {"input_snapshot_ref": {"object_id": row["snapshot_id"], "version": "1"}},
            historical=historical,
        )
        expected = self._execution_content(
            frozen,
            identity,
            snapshot,
            str(row["run_id"]),
            str(row["request_id"]),
            str(row["attempt_id"]),
            row["generated_at"],
        )
        expected["generated_at"] = verified_timestamp(
            row["content"].get("generated_at"), row["generated_at"]
        )
        result_row = (
            c.execute(
                text("SELECT * FROM thesis.valuation_results WHERE execution_id=:id"),
                {"id": identity},
            )
            .mappings()
            .one_or_none()
        )
        result = result_row["content"] if result_row else None
        calculated = expected.get("calculation", {}).get("state") == "CALCULATED"
        if row["content"] != expected or result != (
            numeric_result(expected) if calculated else None
        ):
            raise IntegrityError("Valuation execution/Result replay mismatch")
        if result_row and (
            result_row["id"] != expected["result_ref"]["object_id"]
            or result_row["generated_at"] != row["generated_at"]
        ):
            raise IntegrityError("Valuation Result identity/time mismatch")
        if "assertion" in expected:
            assertion = expected["assertion"]
            actual = c.scalar(
                text("SELECT content FROM thesis.valuation_assertions WHERE id=:id"),
                {"id": assertion["assertion_ref"]["object_id"]},
            )
            if actual != {**assertion, "input_snapshot_ref": expected["input_snapshot_ref"]}:
                raise IntegrityError("BNE declaration/actual input mismatch")
        return expected

    def read(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        """Public exact Branch read; replay preserves Owner authority.

        New consumers must also validate their own current Policy eligibility.
        This read does not grant downstream publication or execution permission.
        """
        self._require_history(historical=historical)
        if self.phase != "FINALIZE":
            raise ValueError("Decision consumes completed Branches only")
        identity = AssessmentRef.model_validate(ref).object_id
        c = cast(Connection, transaction)
        branch = self._branch(c, identity)
        # _branch verifies historical lineage; this also enforces current eligibility
        # when a new downstream publication resolves its inputs.
        self._execution(c, branch["execution_ref"]["object_id"], historical=historical)
        return branch

    def _branch(self, c: Connection, identity: str) -> dict[str, Any]:
        row = (
            c.execute(
                text("""SELECT b.*,p.snapshot_id,p.attempt_id,
            q.id AS request_id,q.run_id
            FROM thesis.valuation_branches b JOIN thesis.valuation_publications p
            ON p.branch_id=b.id AND p.execution_id=b.execution_id
            JOIN workflow.requests q ON q.completion_id=p.completion_id WHERE b.id=:id"""),
                {"id": identity},
            )
            .mappings()
            .one()
        )
        snapshot, frozen = self._load(
            c,
            {"input_snapshot_ref": {"object_id": row["snapshot_id"], "version": "1"}},
            historical=True,
        )
        expected = branch_content(
            frozen["execution"],
            identity,
            snapshot,
            str(row["run_id"]),
            str(row["request_id"]),
            str(row["attempt_id"]),
            row["generated_at"],
        )
        expected["generated_at"] = verified_timestamp(
            row["content"].get("generated_at"), row["generated_at"]
        )
        expected_result = expected["result_ref"]
        if (
            row["content"] != expected
            or row["outcome"] != expected["outcome"]
            or row["execution_id"] != expected["execution_ref"]["object_id"]
            or row["result_id"] != (expected_result["object_id"] if expected_result else None)
        ):
            raise IntegrityError("Valuation Branch identity/lineage replay mismatch")
        return expected


class ValuationStore(ValuationHistoryReader):
    """Two concrete T02 operations; no configurable method/provider framework."""

    def __init__(self, theses: ThesisStore, phase: Literal["EXECUTE", "FINALIZE"]) -> None:
        super().__init__(theses, phase)
        self.engine = theses.engine

    def _require_history(self, *, historical: bool) -> None:
        return None

    def _execute_reader(self) -> ValuationStore:
        return ValuationStore(cast(ThesisStore, self.theses), "EXECUTE")

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        c.execute(text("LOCK TABLE thesis.valuation_inputs IN ROW EXCLUSIVE MODE"))
        frozen = self._resolve(c, inputs)
        raw = encoded(frozen)
        identity = str(uuid4())
        key = self.cas.put_bytes(raw)
        c.execute(
            text("""INSERT INTO thesis.valuation_inputs
            VALUES (:id,:phase,:key,:hash,clock_timestamp())"""),
            {
                "id": identity,
                "phase": self.phase,
                "key": key,
                "hash": hashlib.sha256(raw).hexdigest(),
            },
        )
        return {"input_snapshot_ref": {"object_id": identity, "version": "1"}}

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        ref = inputs.get("input_snapshot_ref")
        identity = ref.get("object_id") if isinstance(ref, dict) else None
        published = (
            c.execute(
                text("""SELECT p.* FROM thesis.valuation_publications p
            JOIN thesis.valuation_inputs i ON i.id=p.snapshot_id
            WHERE p.snapshot_id=:id AND i.phase=:phase"""),
                {"id": identity, "phase": self.phase},
            )
            .mappings()
            .one_or_none()
        )
        self._load(c, inputs, historical=published is not None)
        if published is not None:
            if self.phase == "EXECUTE":
                self._execution(c, str(published["execution_id"]), historical=True)
            else:
                self._branch(c, str(published["branch_id"]))

    def publication(self, transaction: object, completion_id: str) -> str | None:
        row = (
            cast(Connection, transaction)
            .execute(
                text("""SELECT p.*
            FROM thesis.valuation_publications p
            JOIN thesis.valuation_inputs i ON i.id=p.snapshot_id
            WHERE completion_id=:id AND i.phase=:phase"""),
                {"id": completion_id, "phase": self.phase},
            )
            .mappings()
            .one_or_none()
        )
        return str(row["branch_id"] or row["execution_id"]) if row else None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        for table in (
            "valuation_executions",
            "valuation_results",
            "valuation_branches",
            "valuation_assertions",
            "valuation_publications",
            "valuation_outbox",
        ):
            c.execute(text(f"LOCK TABLE thesis.{table} IN ROW EXCLUSIVE MODE"))
        snapshot, frozen = self._load(c, inputs)
        generated = cast(datetime, c.scalar(text("SELECT clock_timestamp()")))
        identity, publication = str(uuid4()), str(uuid4())
        branch_id: str | None = None
        if self.phase == "EXECUTE":
            execution_id = identity
            content = self._execution_content(
                frozen,
                identity,
                snapshot,
                claim.run_id,
                claim.request_id,
                claim.attempt_id,
                generated,
            )
            c.execute(
                text("""INSERT INTO thesis.valuation_executions
                VALUES (:id,:snapshot,CAST(:content AS jsonb),:completion,
                        :request,:run,:attempt,:now)"""),
                {
                    "id": identity,
                    "snapshot": snapshot,
                    "content": encoded(content).decode(),
                    "completion": claim.completion_id,
                    "request": claim.request_id,
                    "run": claim.run_id,
                    "attempt": claim.attempt_id,
                    "now": generated,
                },
            )
            if content["result_ref"] is not None:
                c.execute(
                    text("""INSERT INTO thesis.valuation_results
                    VALUES (:id,:execution,CAST(:content AS jsonb),:now)"""),
                    {
                        "id": content["result_ref"]["object_id"],
                        "execution": identity,
                        "content": encoded(numeric_result(content)).decode(),
                        "now": generated,
                    },
                )
            if "assertion" in content:
                assertion = {
                    **content["assertion"],
                    "input_snapshot_ref": content["input_snapshot_ref"],
                }
                c.execute(
                    text("INSERT INTO thesis.valuation_assertions VALUES (:id,CAST(:c AS jsonb))"),
                    {
                        "id": assertion["assertion_ref"]["object_id"],
                        "c": encoded(assertion).decode(),
                    },
                )
        else:
            execution = frozen["execution"]
            execution_id, branch_id = execution["execution_ref"]["object_id"], identity
            result_ref = execution["result_ref"]
            outcome = "FORMED" if result_ref else "BUSINESS_NOT_ESTIMABLE"
            if generated < datetime.fromisoformat(execution["generated_at"]):
                raise ValueError("Branch cannot precede actual execution commit")
            content = branch_content(
                execution,
                identity,
                snapshot,
                claim.run_id,
                claim.request_id,
                claim.attempt_id,
                generated,
            )

            c.execute(
                text("""INSERT INTO thesis.valuation_branches
                VALUES (:id,:execution,:result,:outcome,CAST(:content AS jsonb),:now)"""),
                {
                    "id": identity,
                    "execution": execution_id,
                    "result": result_ref["object_id"] if result_ref else None,
                    "outcome": outcome,
                    "content": encoded(content).decode(),
                    "now": generated,
                },
            )
        c.execute(
            text("""INSERT INTO thesis.valuation_publications
            VALUES (:id,:completion,:snapshot,:execution,:branch,:attempt,:now)"""),
            {
                "id": publication,
                "completion": claim.completion_id,
                "snapshot": snapshot,
                "execution": execution_id,
                "branch": branch_id,
                "attempt": claim.attempt_id,
                "now": generated,
            },
        )
        c.execute(
            text("INSERT INTO thesis.valuation_outbox VALUES (:id,:execution,:branch)"),
            {"id": publication, "execution": execution_id, "branch": branch_id},
        )
        return identity

    def result(self, identity: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            if self.phase == "EXECUTE":
                return self._execution(c, identity, historical=True)
            return self._branch(c, identity)

    def inspect(self, run_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            ids = list(
                c.scalars(
                    text("""SELECT COALESCE(p.branch_id,p.execution_id)
                FROM thesis.valuation_publications p JOIN workflow.attempts a ON a.id=p.attempt_id
                JOIN workflow.requests q ON q.id=a.request_id
                JOIN thesis.valuation_inputs i ON i.id=p.snapshot_id
                WHERE q.run_id=:run AND i.phase=:phase"""),
                    {"run": run_id, "phase": self.phase},
                )
            )
        return [self.result(str(identity)) for identity in ids]
