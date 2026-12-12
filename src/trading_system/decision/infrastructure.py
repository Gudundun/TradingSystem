"""T02 atomic TEST publication and exact replay, owned solely by Decision."""

import hashlib
import json
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.decision.application import check_expiry, evaluate
from trading_system.decision.contracts import DEFINITION, DecisionCommand, DecisionReader
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.clock import verified_timestamp
from trading_system.platform.secrets import SecretRedactor
from trading_system.thesis.contracts import AssessmentRef, PolicyReader
from trading_system.workflow.contracts import Claim


def encoded(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def parse(value: dict[str, Any]) -> DecisionCommand:
    # JSON is the public wire format, including aware ISO datetimes.
    return DecisionCommand.model_validate_json(encoded(value))


class DecisionHistoryReader:
    """Exact published Decision history on a caller-owned transaction.

    The reader owns no engine, opens no connection and exposes no write method.
    Callers supply their own read-only repeatable-read transaction and the
    exact CAS used by the source snapshot. The production :class:`DecisionStore`
    keeps the TEST database identity check, admission/expiry checks and
    publication while sharing this exact historical replay.
    """

    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        cas: LocalCAS,
        environment: str,
        theses: DecisionReader,
        valuations: DecisionReader,
        policies: PolicyReader,
        redactor: SecretRedactor,
    ) -> None:
        if environment != "TEST":
            raise ValueError("T10 is SYNTHETIC TEST only")
        self.cas = cas
        self.theses, self.valuations, self.policies = theses, valuations, policies
        self.redactor = redactor

    def _require_history(self, *, historical: bool) -> None:
        if not historical:
            raise ValueError("DecisionHistoryReader requires exact historical replay")

    def reevaluation_subject(
        self, transaction: object, command: dict[str, Any], *, historical: bool = False
    ) -> str:
        """Exact consumed Thesis subject; inspection creates no Decision or permission."""
        self._require_history(historical=historical)
        frozen = self._resolve(cast(Connection, transaction), parse(command), historical=historical)
        return str(frozen["thesis"]["input_dimensions"]["scope"]["instrument"])

    def _resolve(
        self, c: Connection, command: DecisionCommand, *, historical: bool = False
    ) -> dict[str, Any]:
        self._require_history(historical=historical)
        thesis = self.theses.read(c, command.thesis_ref.model_dump(), historical=historical)
        valuation = (
            None
            if command.valuation_branch_ref is None
            else self.valuations.read(
                c, command.valuation_branch_ref.model_dump(), historical=historical
            )
        )
        policy = self.policies.research_policy(
            c, thesis["policy"]["evaluation_ref"]["object_id"], historical=historical
        )
        policy = {
            **policy,
            "evaluated_at": verified_timestamp(
                thesis["policy"]["evaluated_at"], policy["evaluated_at"]
            ),
        }
        evaluate(command, thesis, valuation, policy)
        frozen = {
            "command": command.model_dump(mode="json"),
            "thesis": thesis,
            "valuation": valuation,
            "policy": policy,
        }
        raw = encoded(frozen).decode()
        if self.redactor.redact(raw) != raw:
            raise ValueError("Secret material refused")
        return frozen

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, historical: bool = False
    ) -> tuple[str, dict[str, Any]]:
        self._require_history(historical=historical)
        if set(inputs) != {"input_snapshot_ref"}:
            raise ValueError("Exact DecisionInputSnapshot required")
        ref = AssessmentRef.model_validate(inputs["input_snapshot_ref"])
        row = (
            c.execute(text("SELECT * FROM decision.snapshots WHERE id=:id"), {"id": ref.object_id})
            .mappings()
            .one()
        )
        raw = self.cas.read(str(row["content_key"]))
        if hashlib.sha256(raw).hexdigest() != row["content_hash"]:
            raise IntegrityError("Decision snapshot digest mismatch")
        frozen = json.loads(raw)
        command = parse(frozen["command"])
        if (
            row["decision_id"] != command.decision_id
            or encoded(self._resolve(c, command, historical=historical)) != raw
        ):
            raise IntegrityError("Decision actual input mismatch")
        return ref.object_id, frozen

    def read_frozen_input(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        """Recheck a frozen Decision input before it has a published result."""
        _, frozen = self._load(
            cast(Connection, transaction), {"input_snapshot_ref": ref}, historical=True
        )
        return frozen

    def _content(
        self,
        frozen: dict[str, Any],
        snapshot: str,
        run: str,
        request: str,
        attempt: str,
        generated: datetime,
    ) -> dict[str, Any]:
        return {
            **evaluate(
                parse(frozen["command"]), frozen["thesis"], frozen["valuation"], frozen["policy"]
            ),
            "input_snapshot_ref": {"object_id": snapshot, "version": "1"},
            "workflow_run_id": run,
            "request_id": request,
            "attempt_id": attempt,
            "generated_at": generated.isoformat(),
        }

    def read(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        self._require_history(historical=historical)
        identity = AssessmentRef.model_validate(ref).object_id
        c = cast(Connection, transaction)
        row = (
            c.execute(
                text("""SELECT r.* FROM decision.results r
            JOIN decision.publications p ON p.decision_id=r.id AND p.completion_id=r.completion_id
            WHERE r.id=:id"""),
                {"id": identity},
            )
            .mappings()
            .one()
        )
        snapshot, frozen = self._load(
            c,
            {"input_snapshot_ref": {"object_id": row["snapshot_id"], "version": "1"}},
            historical=historical,
        )
        expected = self._content(
            frozen,
            snapshot,
            str(row["run_id"]),
            str(row["request_id"]),
            str(row["attempt_id"]),
            row["generated_at"],
        )
        expected["generated_at"] = verified_timestamp(
            row["content"].get("generated_at"), row["generated_at"]
        )
        proposal = c.scalar(
            text("SELECT content FROM decision.proposals WHERE decision_id=:id"), {"id": identity}
        )
        if row["content"] != expected or proposal != expected["proposal"]:
            raise IntegrityError("Decision/Proposal replay mismatch")
        return expected

    def read_candidate(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        """Address the single Candidate through its existing exact ProposalRef."""
        self._require_history(historical=historical)
        c = cast(Connection, transaction)
        identity = AssessmentRef.model_validate(ref).object_id
        decision_id = c.scalar(
            text("SELECT decision_id FROM decision.proposals WHERE id=:id"), {"id": identity}
        )
        if decision_id is None:
            raise ValueError("Exact published Candidate container unavailable")
        result = self.read(
            c, {"object_id": str(decision_id), "version": "1"}, historical=historical
        )
        proposal = result["proposal"]
        if proposal is None or proposal["proposal_ref"] != ref:
            raise IntegrityError("Candidate container reference mismatch")
        return {
            "candidate_ref": ref,
            "candidate": proposal["candidate"],
            "decision_ref": {"object_id": str(decision_id), "version": "1"},
            "expires_at": result["expires_at"],
            "generated_at": result["generated_at"],
            "upstream_status": result["upstream_status"],
        }


class DecisionStore(DecisionHistoryReader):
    """Production Decision writer sharing the exact history read path."""

    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        theses: DecisionReader,
        valuations: DecisionReader,
        policies: PolicyReader,
        redactor: SecretRedactor,
    ) -> None:
        super().__init__(cas, environment, theses, valuations, policies, redactor)
        with engine.connect() as c:
            if tuple(c.execute(text("SELECT current_database(),current_user")).one()) != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Decision database identity mismatch")
        self.engine = engine

    def _require_history(self, *, historical: bool) -> None:
        return None

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()")))

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        if str(inputs.get("decision_id", "")).startswith("monitoring-decision:"):
            raise ValueError("Reserved Monitoring Decision requires Main admission")
        return self._freeze(transaction, inputs)

    def _freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        """Owner freeze shared with the explicitly registered Main causal adapter."""
        c = cast(Connection, transaction)
        command = parse(inputs)
        c.execute(text("LOCK TABLE decision.snapshots IN ROW EXCLUSIVE MODE"))
        frozen = self._resolve(c, command)
        check_expiry(command, self._now(c))
        raw, identity = encoded(frozen), str(uuid4())
        key = self.cas.put_bytes(raw)
        c.execute(
            text("""INSERT INTO decision.snapshots
            VALUES (:id,:decision,:key,:hash,clock_timestamp())"""),
            {
                "id": identity,
                "decision": command.decision_id,
                "key": key,
                "hash": hashlib.sha256(raw).hexdigest(),
            },
        )
        return {"input_snapshot_ref": {"object_id": identity, "version": "1"}}

    def freeze_monitoring(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        """Registered Main adapter supplies its checked cause in this same transaction."""
        if not str(inputs.get("decision_id", "")).startswith("monitoring-decision:"):
            raise ValueError("Exact reserved Monitoring Decision identity required")
        return self._freeze(transaction, inputs)

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        ref = inputs.get("input_snapshot_ref")
        snapshot = ref.get("object_id") if isinstance(ref, dict) else None
        published = c.scalar(
            text("""SELECT r.id FROM decision.results r
            JOIN decision.publications p ON p.decision_id=r.id AND p.completion_id=r.completion_id
            WHERE r.snapshot_id=:id"""),
            {"id": snapshot},
        )
        _, frozen = self._load(c, inputs, historical=published is not None)
        if published is not None:
            self.read(c, {"object_id": str(published), "version": "1"}, historical=True)
        else:
            check_expiry(parse(frozen["command"]), self._now(c))

    def publication(self, transaction: object, completion_id: str) -> str | None:
        identity = cast(Connection, transaction).scalar(
            text("SELECT decision_id FROM decision.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        return str(identity) if identity is not None else None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        for table in ("results", "proposals", "publications", "outbox"):
            c.execute(text(f"LOCK TABLE decision.{table} IN ROW EXCLUSIVE MODE"))
        snapshot, frozen = self._load(c, inputs)
        generated = self._now(c)
        command = parse(frozen["command"])
        check_expiry(command, generated)
        # A newly committed Decision cannot precede the actual inputs it consumed.
        if any(
            datetime.fromisoformat(item["generated_at"]) > generated
            for item in (frozen["thesis"], *([frozen["valuation"]] if frozen["valuation"] else []))
        ):
            raise ValueError("Decision cannot precede consumed Owner publication")
        content = self._content(
            frozen, snapshot, claim.run_id, claim.request_id, claim.attempt_id, generated
        )
        c.execute(
            text("""INSERT INTO decision.results VALUES
            (:id,:snapshot,:completion,CAST(:content AS jsonb),:request,:run,:attempt,:now)"""),
            {
                "id": command.decision_id,
                "snapshot": snapshot,
                "completion": claim.completion_id,
                "content": encoded(content).decode(),
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": generated,
            },
        )
        if content["proposal"] is not None:
            c.execute(
                text("INSERT INTO decision.proposals VALUES (:id,:decision,CAST(:c AS jsonb))"),
                {
                    "id": content["proposal"]["proposal_ref"]["object_id"],
                    "decision": command.decision_id,
                    "c": encoded(content["proposal"]).decode(),
                },
            )
        publication = str(uuid4())
        c.execute(
            text(
                "INSERT INTO decision.publications VALUES (:id,:completion,:decision,:attempt,:now)"
            ),
            {
                "id": publication,
                "completion": claim.completion_id,
                "decision": command.decision_id,
                "attempt": claim.attempt_id,
                "now": generated,
            },
        )
        c.execute(
            text("INSERT INTO decision.outbox VALUES (:id,:decision)"),
            {
                "id": publication,
                "decision": command.decision_id,
            },
        )
        return command.decision_id

    def result(self, identity: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read(c, {"object_id": identity, "version": "1"}, historical=True)

    def inspect(self, run_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            ids = list(
                c.scalars(
                    text("SELECT id FROM decision.results WHERE run_id=:run"), {"run": run_id}
                )
            )
        return [self.result(str(identity)) for identity in ids]
