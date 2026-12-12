"""TEST-only Governance authority; Main still owns all workflow writes.

Lock order: admission intake -> family head; runtime run -> family head.
Governance mutations take only family head, never workflow locks. A superseded
policy remains usable by its frozen runs; revocation blocks further execution.
"""

import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal, cast
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import Connection, Engine, RowMapping, text

from trading_system.governance.contracts import (
    DEFINITION,
    FAMILY,
    METHOD,
    ActiveHead,
    PolicyCheckResult,
    ScopeDecision,
    ScopeEvaluator,
    ScopeInput,
    ScopeParameters,
    exact,
)
from trading_system.governance.evaluator import evaluate_scope
from trading_system.kernel.primitives import Ref, StableId, VersionId
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import Claim, WorkflowConflict


def encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def connection(transaction: object) -> Connection:
    if not isinstance(transaction, Connection):
        raise TypeError("A local database transaction is required")
    return transaction


class PolicySnapshotReader[Parameters: BaseModel]:
    """Exact snapshot, original and activation history without an engine.

    The reader owns a CAS handle and the family contract only. It opens no
    connection, takes no family head lock and exposes no lifecycle write, so an
    independent replay can use it inside a caller-owned transaction.
    """

    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        cas: LocalCAS,
        environment: str,
        evaluators: dict[str, Any],
        redactor: SecretRedactor,
        *,
        family: Literal[
            "InvestmentScopePolicy",
            "PortfolioConstraintPolicy",
            "ApprovalPolicy",
            "ExecutionPolicy",
        ],
        parameter_type: type[Parameters],
    ) -> None:
        if environment != "TEST":
            raise ValueError("T07 synthetic governance requires TEST")
        self.cas = cas
        if family not in {FAMILY, "PortfolioConstraintPolicy", "ApprovalPolicy", "ExecutionPolicy"}:
            raise ValueError("Unsupported policy family")
        self.family, self.parameter_type = family, parameter_type
        # Copy the registry; lookup is always by exact frozen method version.
        self.evaluators = dict(evaluators)
        self.redactor = redactor

    def _safe(self, value: Any) -> None:
        if self.redactor.redact(value) != value:
            raise ValueError("Governance input contains secret material")

    def _version(self, c: Connection, version: str) -> RowMapping:
        row = (
            c.execute(
                text("SELECT * FROM governance.versions WHERE family=:f AND version=:v"),
                {"f": self.family, "v": exact(version)},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise ValueError("Exact policy version unavailable")
        return row

    def _state(self, c: Connection, version: str) -> str:
        state = c.scalar(
            text("""SELECT state FROM governance.events
            WHERE family=:f AND version=:v ORDER BY sequence DESC LIMIT 1"""),
            {"f": self.family, "v": version},
        )
        if state is None:
            raise IntegrityError("Policy lifecycle missing")
        return str(state)

    def _parameters(self, row: RowMapping) -> Parameters:
        raw = self.cas.read(str(row["parameter_key"]))
        if digest(raw) != row["parameter_hash"]:
            raise IntegrityError("Policy parameter hash mismatch")
        return self.parameter_type.model_validate_json(raw)

    def _activation_time(
        self, c: Connection, snapshot_id: Any, *, exact_event: bool = False
    ) -> datetime | None:
        """Read the snapshot's event time and optionally verify exact activation provenance."""
        return cast(
            datetime | None,
            c.scalar(
                text("""SELECT e.recorded_at
            FROM governance.snapshots s JOIN governance.events e ON e.id=s.event_id
            WHERE s.id=:id AND (
                NOT :exact_event OR (
                    e.family=s.family AND e.version=s.policy_version
                    AND e.state='ACTIVE' AND e.action IN ('ACTIVATE','RESTORE')
                )
            )"""),
                {"id": snapshot_id, "exact_event": exact_event},
            ),
        )

    def _snapshot(
        self, c: Connection, ref: dict[str, Any], *, historical: bool = False
    ) -> tuple[RowMapping, Parameters]:
        if set(ref) != {"object_id", "version"} or ref["version"] != "1":
            raise ValueError("Exact PolicySnapshotRef required")
        snap = (
            c.execute(
                text("SELECT * FROM governance.snapshots WHERE id=:id"), {"id": ref["object_id"]}
            )
            .mappings()
            .one_or_none()
        )
        if snap is None or snap["family"] != self.family:
            raise ValueError("Policy snapshot unavailable")
        raw = self.cas.read(str(snap["content_key"]))
        if digest(raw) != snap["content_hash"]:
            raise IntegrityError("Policy snapshot hash mismatch")
        row = self._version(c, str(snap["policy_version"]))
        expected = {
            "family": self.family,
            "policy_version": row["version"],
            "method": row["method"],
            "parameter_key": row["parameter_key"],
            "parameter_hash": row["parameter_hash"],
            "provenance": "SYNTHETIC_TEST",
            "event_id": snap["event_id"],
        }
        if json.loads(raw) != expected:
            raise IntegrityError("Policy snapshot member mismatch")
        if row["method"] not in self.evaluators:
            raise ValueError("Exact evaluator unavailable")
        if not historical and self._state(c, str(row["version"])) == "REVOKED":
            raise ValueError("Revoked policy cannot execute")
        return row, self._parameters(row)


class PolicyLifecycle[Parameters: BaseModel](PolicySnapshotReader[Parameters]):
    """Explicit synthetic bootstrap, not a production ChangePromotion platform."""

    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        evaluators: dict[str, Any],
        redactor: SecretRedactor,
        *,
        family: Literal[
            "InvestmentScopePolicy",
            "PortfolioConstraintPolicy",
            "ApprovalPolicy",
            "ExecutionPolicy",
        ],
        parameter_type: type[Parameters],
    ) -> None:
        super().__init__(
            cas,
            environment,
            evaluators,
            redactor,
            family=family,
            parameter_type=parameter_type,
        )
        with engine.connect() as c:
            if c.execute(text("SELECT current_database(), current_user")).one() != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Governance database identity mismatch")
        self.engine = engine

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()")))

    def head(self) -> ActiveHead | None:
        with self.engine.connect() as c:
            row = (
                c.execute(
                    text("SELECT * FROM governance.heads WHERE family=:f"), {"f": self.family}
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            return ActiveHead(
                family=self.family,
                generation=int(row["generation"]),
                policy_snapshot_ref=None
                if row["snapshot_id"] is None
                else Ref(StableId(str(row["snapshot_id"])), VersionId("1")),
                event_id=row["event_id"],
            )

    def _head(self, c: Connection, *, read_only: bool = False) -> RowMapping:
        head = (
            c.execute(
                text(
                    "SELECT * FROM governance.heads WHERE family=:f "
                    + ("FOR SHARE" if read_only else "FOR UPDATE")
                ),
                {"f": self.family},
            )
            .mappings()
            .one_or_none()
        )
        if head is None:
            raise ValueError("Policy family unavailable")
        return head

    def _event(
        self, c: Connection, version: str, state: str, action: str, actor: str, reason: str
    ) -> str:
        self._safe({"actor": actor, "reason": reason})
        event_id = str(uuid4())
        c.execute(
            text("""INSERT INTO governance.events
            (id,family,version,state,action,actor,reason,recorded_at)
            VALUES (:id,:f,:v,:s,:a,:actor,:reason,:now)"""),
            {
                "id": event_id,
                "f": self.family,
                "v": version,
                "s": state,
                "a": action,
                "actor": exact(actor),
                "reason": exact(reason),
                "now": self._now(c),
            },
        )
        return event_id

    def register(
        self, version: str, parameters: Parameters, *, method: str, actor: str, reason: str
    ) -> None:
        self._safe(
            {
                "version": version,
                "method": method,
                "parameters": parameters.model_dump(mode="json"),
                "actor": actor,
                "reason": reason,
            }
        )
        parameters = self.parameter_type.model_validate(parameters.model_dump())
        version, method = exact(version), exact(method)
        if method not in self.evaluators:
            raise ValueError("Exact evaluator unavailable")
        raw = encoded(parameters.model_dump(mode="json"))
        key = self.cas.put_bytes(raw)
        with self.engine.begin() as c:
            c.execute(
                text("""INSERT INTO governance.families VALUES (:f,'SYNTHETIC_TEST')
                ON CONFLICT DO NOTHING"""),
                {"f": self.family},
            )
            c.execute(
                text("""INSERT INTO governance.heads(family,generation)
                VALUES (:f,0) ON CONFLICT DO NOTHING"""),
                {"f": self.family},
            )
            self._head(c)
            old = (
                c.execute(
                    text("SELECT * FROM governance.versions WHERE family=:f AND version=:v"),
                    {"f": self.family, "v": version},
                )
                .mappings()
                .one_or_none()
            )
            if old is not None:
                if (old["method"], old["parameter_key"], old["parameter_hash"]) != (
                    method,
                    key,
                    digest(raw),
                ):
                    raise WorkflowConflict("Policy version content conflict")
                self._parameters(old)
                return
            c.execute(
                text("""INSERT INTO governance.versions
                VALUES (:f,:v,:m,:key,:hash,:now)"""),
                {
                    "f": self.family,
                    "v": version,
                    "m": method,
                    "key": key,
                    "hash": digest(raw),
                    "now": self._now(c),
                },
            )
            self._event(c, version, "DRAFT", "REGISTER_SYNTHETIC", actor, reason)

    def approve_test(self, version: str, *, actor: str, reason: str) -> None:
        with self.engine.begin() as c:
            self._head(c)
            row = self._version(c, version)
            if self._state(c, version) != "DRAFT":
                raise WorkflowConflict("Only DRAFT can be TEST approved")
            self._parameters(row)
            self._event(c, version, "APPROVED", "APPROVE_SYNTHETIC", actor, reason)

    def activate_test(
        self, version: str, *, expected_generation: int, actor: str, reason: str
    ) -> dict[str, Any]:
        with self.engine.begin() as c:
            head = self._head(c)
            if type(expected_generation) is not int or head["generation"] != expected_generation:
                raise WorkflowConflict("ActiveHead expected base conflict")
            row = self._version(c, version)
            state = self._state(c, version)
            if state not in {"APPROVED", "SUPERSEDED"}:
                raise ValueError("Policy is not eligible for TEST activation")
            self._parameters(row)
            if row["method"] not in self.evaluators:
                raise ValueError("Exact evaluator unavailable")
            if head["snapshot_id"] is not None:
                old = c.execute(
                    text("SELECT policy_version FROM governance.snapshots WHERE id=:id"),
                    {"id": head["snapshot_id"]},
                ).scalar_one()
                self._event(c, str(old), "SUPERSEDED", "SUPERSEDE", actor, reason)
            event_id = self._event(
                c,
                version,
                "ACTIVE",
                "RESTORE" if state == "SUPERSEDED" else "ACTIVATE",
                actor,
                reason,
            )
            body = {
                "family": self.family,
                "policy_version": version,
                "method": row["method"],
                "parameter_key": row["parameter_key"],
                "parameter_hash": row["parameter_hash"],
                "provenance": "SYNTHETIC_TEST",
                "event_id": event_id,
            }
            raw = encoded(body)
            snapshot_id = str(uuid4())
            c.execute(
                text("""INSERT INTO governance.snapshots
                VALUES (:id,'1',:f,:v,:key,:hash,:event)"""),
                {
                    "id": snapshot_id,
                    "f": self.family,
                    "v": version,
                    "key": self.cas.put_bytes(raw),
                    "hash": digest(raw),
                    "event": event_id,
                },
            )
            c.execute(
                text("""UPDATE governance.heads SET generation=generation+1,
                snapshot_id=:id,event_id=:event WHERE family=:f"""),
                {"id": snapshot_id, "event": event_id, "f": self.family},
            )
            return {"object_id": snapshot_id, "version": "1"}

    def revoke_test(
        self, version: str, *, expected_generation: int, actor: str, reason: str
    ) -> None:
        with self.engine.begin() as c:
            head = self._head(c)
            if type(expected_generation) is not int or head["generation"] != expected_generation:
                raise WorkflowConflict("ActiveHead expected base conflict")
            self._version(c, version)
            if self._state(c, version) == "REVOKED":
                raise WorkflowConflict("Policy already revoked")
            event_id = self._event(c, version, "REVOKED", "REVOKE", actor, reason)
            # Revocation invalidates the head generation even for an older member.
            c.execute(
                text("""UPDATE governance.heads SET generation=generation+1,event_id=:event,
                snapshot_id=CASE WHEN snapshot_id IN
                  (SELECT id FROM governance.snapshots WHERE family=:f AND policy_version=:v)
                  THEN NULL ELSE snapshot_id END WHERE family=:f"""),
                {"f": self.family, "v": version, "event": event_id},
            )


class ScopePolicyHistoryReader(PolicySnapshotReader[ScopeParameters]):
    """Exact historical InvestmentScopePolicy evaluations on a caller transaction.

    The reader owns no engine, opens no connection and takes no family head
    lock. The caller supplies its transaction and CAS; the production store
    keeps the live FOR SHARE gate and revocation check.
    """

    def __init__(
        self,
        cas: LocalCAS,
        environment: str,
        redactor: SecretRedactor,
    ) -> None:
        super().__init__(
            cas,
            environment,
            {METHOD: evaluate_scope},
            redactor,
            family=FAMILY,
            parameter_type=ScopeParameters,
        )

    def _load_history(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> tuple[RowMapping, ScopeParameters, ScopeInput]:
        if not historical:
            raise ValueError("ScopePolicyHistoryReader requires exact historical replay")
        return _scope_inputs(self, c, inputs, historical=True)

    def research_policy(
        self, transaction: object, evaluation_id: str, *, historical: bool = False
    ) -> dict[str, Any]:
        if not historical:
            raise ValueError("ScopePolicyHistoryReader requires exact historical replay")
        return _scope_policy_content(
            self,
            connection(transaction),
            evaluation_id,
            historical=True,
            load=self._load_history,
            exact_provenance=True,
        )


def _require_scope_inputs(inputs: dict[str, Any]) -> None:
    if set(inputs) != {"policy_snapshot_ref", "evaluation_context_ref", "head_generation"}:
        raise ValueError("Frozen governance inputs required")


def _scope_inputs(
    reader: PolicySnapshotReader[ScopeParameters],
    c: Connection,
    inputs: dict[str, Any],
    *,
    historical: bool,
) -> tuple[RowMapping, ScopeParameters, ScopeInput]:
    _require_scope_inputs(inputs)
    row, parameters = reader._snapshot(c, inputs["policy_snapshot_ref"], historical=historical)
    ref = inputs["evaluation_context_ref"]
    if set(ref) != {"object_id", "version"} or ref["version"] != "1":
        raise ValueError("Exact PolicyEvaluationContextRef required")
    context = (
        c.execute(text("SELECT * FROM governance.contexts WHERE id=:id"), {"id": ref["object_id"]})
        .mappings()
        .one_or_none()
    )
    if context is None:
        raise ValueError("Evaluation context unavailable")
    raw = reader.cas.read(str(context["content_key"]))
    if digest(raw) != context["content_hash"]:
        raise IntegrityError("Evaluation context hash mismatch")
    return row, parameters, ScopeInput.model_validate_json(raw)


def _scope_policy_content(
    reader: PolicySnapshotReader[ScopeParameters],
    c: Connection,
    evaluation_id: str,
    *,
    historical: bool,
    load: Callable[..., tuple[RowMapping, ScopeParameters, ScopeInput]],
    exact_provenance: bool = False,
) -> dict[str, Any]:
    query = """SELECT e.* FROM governance.evaluations e
            JOIN governance.publications p ON p.evaluation_id=e.id WHERE e.id=:id"""
    if exact_provenance:
        query += """
            AND p.completion_id=e.completion_id AND p.attempt_id=e.attempt_id
            AND EXISTS (
                SELECT 1 FROM governance.outbox o
                WHERE o.id=p.id AND o.evaluation_id=e.id
            )"""
    result = c.execute(text(query), {"id": exact(evaluation_id)}).mappings().one()
    row, parameters, context = load(
        c,
        {
            "policy_snapshot_ref": {"object_id": result["snapshot_id"], "version": "1"},
            "evaluation_context_ref": {"object_id": result["context_id"], "version": "1"},
            "head_generation": 0,
        },
        historical=historical,
    )
    if exact_provenance:
        if row["method"] != METHOD or row["method"] != result["method"]:
            raise IntegrityError("Evaluation method mismatch")
        if reader._activation_time(c, result["snapshot_id"], exact_event=True) is None:
            raise IntegrityError("Policy activation event unavailable")
    evaluator = (
        evaluate_scope
        if exact_provenance
        else cast(ScopeEvaluator, reader.evaluators[str(row["method"])])
    )
    decision = evaluator(parameters, context)
    if decision.model_dump(mode="json") != result["decision"]:
        raise IntegrityError("Policy evaluation mismatch")
    return {
        "evaluation_ref": {"object_id": evaluation_id, "version": "1"},
        "policy_snapshot_ref": {"object_id": result["snapshot_id"], "version": "1"},
        "policy_version": row["version"],
        "method": row["method"],
        "input": context.model_dump(mode="json"),
        "decision": decision.model_dump(mode="json"),
        "evaluated_at": result["evaluated_at"].isoformat(),
    }


class GovernanceStore(PolicyLifecycle[ScopeParameters]):
    """Investment scope consumer, sharing the established family lifecycle."""

    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        evaluators: dict[str, ScopeEvaluator],
        redactor: SecretRedactor,
    ) -> None:
        super().__init__(
            engine,
            cas,
            environment,
            evaluators,
            redactor,
            family=FAMILY,
            parameter_type=ScopeParameters,
        )

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = connection(transaction)
        self._safe(inputs)
        context = ScopeInput.model_validate(inputs)
        head = self._head(c, read_only=True)
        if head["snapshot_id"] is None:
            raise ValueError("No active policy")
        ref = {"object_id": head["snapshot_id"], "version": "1"}
        self._snapshot(c, ref)
        raw = encoded(context.model_dump(mode="json"))
        context_id = str(uuid4())
        c.execute(
            text("INSERT INTO governance.contexts VALUES (:id,'1',:key,:hash,:now)"),
            {
                "id": context_id,
                "key": self.cas.put_bytes(raw),
                "hash": digest(raw),
                "now": self._now(c),
            },
        )
        return {
            "policy_snapshot_ref": ref,
            "evaluation_context_ref": {"object_id": context_id, "version": "1"},
            "head_generation": head["generation"],
        }

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> tuple[RowMapping, ScopeParameters, ScopeInput]:
        _require_scope_inputs(inputs)
        # Historical reads use the exact published versions. Only new publication
        # must hold the live head against concurrent revocation until commit.
        if not historical:
            self._head(c, read_only=True)  # fence revocation through the outer publication commit
        return _scope_inputs(self, c, inputs, historical=historical)

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        self._load(connection(transaction), inputs)

    def publication(self, transaction: object, completion_id: str) -> str | None:
        result = connection(transaction).scalar(
            text("""SELECT evaluation_id
            FROM governance.publications WHERE completion_id=:id"""),
            {"id": completion_id},
        )
        return str(result) if result is not None else None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = connection(transaction)
        row, parameters, context = self._load(c, inputs)
        old = self.publication(c, claim.completion_id)
        if old is not None:
            return old
        evaluator = cast(ScopeEvaluator, self.evaluators[str(row["method"])])
        decision = evaluator(parameters, context)
        result_id, publication_id = str(uuid4()), str(uuid4())
        c.execute(
            text("""INSERT INTO governance.evaluations
            VALUES (:id,:completion,:snapshot,:context,:method,CAST(:decision AS jsonb),
                    :request,:run,:attempt,:now)"""),
            {
                "id": result_id,
                "completion": claim.completion_id,
                "snapshot": inputs["policy_snapshot_ref"]["object_id"],
                "context": inputs["evaluation_context_ref"]["object_id"],
                "method": row["method"],
                "decision": decision.model_dump_json(),
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": self._now(c),
            },
        )
        c.execute(
            text("""INSERT INTO governance.publications
            VALUES (:id,:completion,:result,:attempt,:now)"""),
            {
                "id": publication_id,
                "completion": claim.completion_id,
                "result": result_id,
                "attempt": claim.attempt_id,
                "now": self._now(c),
            },
        )
        c.execute(
            text("INSERT INTO governance.outbox VALUES (:id,:result)"),
            {"id": publication_id, "result": result_id},
        )
        return result_id

    def result(self, evaluation_id: str) -> PolicyCheckResult | None:
        with self.engine.connect() as c:
            row = (
                c.execute(
                    text("""SELECT e.*,s.policy_version,v.parameter_hash,c.content_hash
                FROM governance.evaluations e
                JOIN governance.snapshots s ON s.id=e.snapshot_id
                JOIN governance.versions v ON v.family=s.family AND v.version=s.policy_version
                JOIN governance.contexts c ON c.id=e.context_id
                JOIN governance.publications p ON p.evaluation_id=e.id WHERE e.id=:id"""),
                    {"id": exact(evaluation_id)},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            return PolicyCheckResult(
                evaluation_ref=Ref(StableId(str(row["id"])), VersionId("1")),
                policy_version_ref=Ref(StableId(FAMILY), VersionId(str(row["policy_version"]))),
                policy_snapshot_ref=Ref(StableId(str(row["snapshot_id"])), VersionId("1")),
                evaluation_context_ref=Ref(StableId(str(row["context_id"])), VersionId("1")),
                input_hash=str(row["content_hash"]),
                parameter_hash=str(row["parameter_hash"]),
                method=str(row["method"]),
                decision=ScopeDecision.model_validate(row["decision"]),
                workflow_run_id=str(row["run_id"]),
                request_id=str(row["request_id"]),
                evaluated_at=row["evaluated_at"],
            )

    def research_policy(
        self, transaction: object, evaluation_id: str, *, historical: bool = False
    ) -> dict[str, Any]:
        """Exact frozen policy read; revocation still fences new Research publication."""
        return _scope_policy_content(
            self,
            connection(transaction),
            evaluation_id,
            historical=historical,
            load=self._load,
        )

    def reevaluate(self, evaluation_id: str) -> ScopeDecision:
        """Read-only historical calculation; grants no current execution eligibility."""
        with self.engine.begin() as c:
            result = (
                c.execute(
                    text("SELECT * FROM governance.evaluations WHERE id=:id"),
                    {"id": exact(evaluation_id)},
                )
                .mappings()
                .one()
            )
            row, parameters, context = self._load(
                c,
                {
                    "policy_snapshot_ref": {"object_id": result["snapshot_id"], "version": "1"},
                    "evaluation_context_ref": {"object_id": result["context_id"], "version": "1"},
                    "head_generation": 0,
                },
                historical=True,
            )
            if row["method"] != result["method"]:
                raise IntegrityError("Evaluation method mismatch")
            evaluator = cast(ScopeEvaluator, self.evaluators[str(row["method"])])
            decision = evaluator(parameters, context)
            if decision.model_dump(mode="json") != result["decision"]:
                raise IntegrityError("Exact evaluator result mismatch")
            return decision
