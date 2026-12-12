"""Main's closed monitoring cause and atomic monitored Decision admission."""

from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy import Connection, Engine, text

from trading_system.decision.contracts import DEFINITION as DECISION_DEF
from trading_system.decision.contracts import (
    DecisionCommand,
    MonitoredDecisionOwner,
    ReevaluationDecisionReader,
)
from trading_system.monitoring.contracts import (
    Record,
    TriggerHistoryReader,
    TriggerReader,
    digest,
    encoded,
)
from trading_system.platform.cas import IntegrityError
from trading_system.platform.secrets import SecretRedactor
from trading_system.portfolio.contracts import MonitoringStateReader
from trading_system.thesis.contracts import AssessmentRef
from trading_system.workflow.contracts import Claim, WorkflowConflict

DEFINITION = "main.monitoring-reevaluation@1"
OPERATION = DEFINITION
CHILD_OPERATION = "main.monitored-decision@1"


def now(c: Connection) -> datetime:
    return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)


def checked(row: Any) -> dict[str, Any]:
    content = cast(dict[str, Any], row["content"])
    if digest(content) != row["content_hash"]:
        raise IntegrityError("Main Monitoring content hash mismatch")
    return content


def intake(identity: str, stage: str) -> str:
    return "monitoring:" + identity + ":" + stage


class MonitoringReevaluation(Record):
    contract_version: Literal["main.monitoring-reevaluation@1"]
    trigger_ref: AssessmentRef
    decision: DecisionCommand


class MonitoringMainHistoryReader:
    """Engine-free exact Main history on a caller-owned transaction.

    The caller supplies the original Monitoring and Decision Owner readers and
    a read-only repeatable-read PostgreSQL transaction. This reader retains no
    engine, opens no connection, performs no eligibility check and exposes no
    freeze or publish path.
    """

    environment = "TEST"
    definition = DEFINITION

    def __init__(
        self,
        monitoring: TriggerHistoryReader,
        decisions: ReevaluationDecisionReader,
        redactor: SecretRedactor,
        *,
        portfolio: MonitoringStateReader | None = None,
    ) -> None:
        self.monitoring, self.decisions = monitoring, decisions
        self.redactor = redactor
        self.portfolio = portfolio

    def _parse(self, inputs: dict[str, Any]) -> MonitoringReevaluation:
        command = MonitoringReevaluation.model_validate_json(encoded(inputs))
        if (
            command.decision.outcome != "NO_ACTION"
            or command.decision.decision_id
            != "monitoring-decision:" + command.trigger_ref.object_id
        ):
            raise ValueError("Only a new exact causal NO_ACTION Decision is supported")
        return command

    def parse_command(self, inputs: dict[str, Any]) -> MonitoringReevaluation:
        """Validate the exact Main command envelope without freezing it."""
        return self._parse(inputs)

    def _source(self, c: Connection, command: MonitoringReevaluation) -> dict[str, Any]:
        trigger = self.monitoring.read_in(c, command.trigger_ref.model_dump())
        instrument = self.decisions.reevaluation_subject(
            c, command.decision.model_dump(mode="json"), historical=True
        )
        if instrument != trigger["evidence"]["rule"]["instrument"]:
            raise ValueError("Decision subject does not match MonitoringTrigger")
        return trigger

    def _load(
        self, c: Connection, inputs: dict[str, Any], *, lock_portfolio: bool = False
    ) -> dict[str, Any]:
        if set(inputs) != {"monitoring_ref"}:
            raise ValueError("Exact Main Monitoring reference required")
        ref = AssessmentRef.model_validate(inputs["monitoring_ref"])
        row = (
            c.execute(
                text("SELECT * FROM workflow.monitoring_inputs WHERE id=:id"), {"id": ref.object_id}
            )
            .mappings()
            .one()
        )
        body = checked(row)
        command = self._parse(body["command"])
        if lock_portfolio:
            if self.portfolio is None:
                raise IntegrityError("Portfolio fence required for Main parent expiry")
            self.portfolio.fence(c, body["trigger"]["evidence"]["state"]["state_ref"])
        if (
            command.trigger_ref != ref
            or row["decision_id"] != command.decision.decision_id
            or body["trigger"] != self._source(c, command)
        ):
            raise IntegrityError("Main Monitoring frozen source mismatch")
        return body

    def read_frozen(self, transaction: object, identity: str) -> dict[str, Any]:
        """Exact frozen Main intent, without requiring a Main publication."""
        return self._load(
            cast(Connection, transaction),
            {"monitoring_ref": {"object_id": identity, "version": "1"}},
        )

    def read_in(self, c: Connection, identity: str) -> dict[str, Any]:
        frozen = self._load(c, {"monitoring_ref": {"object_id": identity, "version": "1"}})
        row = (
            c.execute(
                text("SELECT * FROM workflow.monitoring_requests WHERE id=:id"), {"id": identity}
            )
            .mappings()
            .one()
        )
        receipt = (
            c.execute(
                text("""SELECT q.specification,q.run_id,a.request_id,o.trigger_id
        FROM workflow.requests q JOIN workflow.attempts a ON a.id=:attempt
        JOIN workflow.monitoring_outbox o ON o.id=q.completion_id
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
        expected = {
            "owner": "main",
            "contract_version": DEFINITION,
            "monitoring_ref": {"object_id": identity, "version": "1"},
            "workflow_run_id": row["run_id"],
            "request_id": row["request_id"],
            "attempt_id": row["attempt_id"],
            "completion_id": row["completion_id"],
            "published_at": row["published_at"].astimezone(UTC).isoformat(),
        }
        if (
            row["content"] != expected
            or receipt["run_id"] != row["run_id"]
            or receipt["request_id"] != row["request_id"]
            or receipt["trigger_id"] != identity
            or receipt["specification"]["definition"] != DEFINITION
            or receipt["specification"]["inputs"] != {"monitoring_ref": expected["monitoring_ref"]}
            or self._parse(
                receipt["specification"]["admission_specification"]["inputs"]
            ).model_dump(mode="json")
            != frozen["command"]
        ):
            raise IntegrityError("Main Monitoring publication causal mismatch")
        return {**expected, **frozen}

    def publication(
        self, transaction: object, completion_id: str, *, attempt_id: str | None = None
    ) -> str | None:
        c = cast(Connection, transaction)
        identity = c.scalar(
            text("SELECT id FROM workflow.monitoring_requests WHERE completion_id=:id"),
            {"id": completion_id},
        )
        if identity is not None:
            record = self.read_in(c, str(identity))
            if attempt_id is not None and record["attempt_id"] != attempt_id:
                raise IntegrityError("Main Monitoring publication attempt mismatch")
        return None if identity is None else str(identity)

    def child_inputs(self, c: Connection, identity: str) -> dict[str, Any]:
        record = self.read_in(c, identity)
        return {
            "main_ref": record["monitoring_ref"],
            "main_completion_id": record["completion_id"],
            "decision": record["command"]["decision"],
        }

    def decision_in(self, c: Connection, identity: str) -> dict[str, Any]:
        record = self.read_in(c, identity)
        expected = self.child_inputs(c, identity)
        run = (
            c.execute(
                text("SELECT * FROM workflow.runs WHERE intake_key=:key"),
                {"key": intake(identity, "DECISION")},
            )
            .mappings()
            .one()
        )
        result = self.decisions.read(
            c,
            {"object_id": record["command"]["decision"]["decision_id"], "version": "1"},
            historical=True,
        )
        request = (
            c.execute(
                text("SELECT * FROM workflow.requests WHERE id=:id"), {"id": result["request_id"]}
            )
            .mappings()
            .one()
        )
        if (
            run["definition"] != DECISION_DEF
            or run["specification"]["admission_specification"]["inputs"] != expected
            or result["workflow_run_id"] != run["id"]
            or request["run_id"] != run["id"]
            or request["operation"] != CHILD_OPERATION
            or request["specification"]["inputs"]["input_snapshot_ref"]
            != result["input_snapshot_ref"]
            or result["business_outcome"] != "NO_ACTION"
            or datetime.fromisoformat(result["generated_at"])
            < datetime.fromisoformat(record["published_at"])
        ):
            raise IntegrityError("Decision must belong to this exact Main causal request")
        return result


class MonitoringMain(MonitoringMainHistoryReader):
    """Production Main writer sharing the exact historical read path."""

    def __init__(
        self,
        engine: Engine,
        monitoring: TriggerReader,
        decisions: MonitoredDecisionOwner,
        redactor: SecretRedactor,
        *,
        portfolio: MonitoringStateReader | None = None,
    ) -> None:
        super().__init__(monitoring, decisions, redactor, portfolio=portfolio)
        self.engine = engine

    def _eligible(self, c: Connection, ref: dict[str, Any]) -> dict[str, Any]:
        return cast(TriggerReader, self.monitoring).eligible(c, ref)

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        command = self._parse(inputs)
        trigger = self._eligible(c, command.trigger_ref.model_dump())
        if self._source(c, command) != trigger or command.decision.expires_at <= now(c):
            raise ValueError("Invalid new Decision or source")
        identity = command.trigger_ref.object_id
        # Different caller intake keys still serialize on this single domain cause.
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id,26))"), {"id": identity})
        if c.scalar(
            text("SELECT id FROM workflow.monitoring_inputs WHERE id=:id"), {"id": identity}
        ):
            raise WorkflowConflict("MonitoringTrigger already has a Main request")
        actual = now(c)
        if actual >= min(
            datetime.fromisoformat(trigger["expires_at"]), command.decision.expires_at
        ):
            raise ValueError("Trigger or Decision expired before Main admission")
        body = {"command": command.model_dump(mode="json"), "trigger": trigger}
        if self.redactor.redact(body) != body:
            raise ValueError("Secret material refused")
        c.execute(
            text("""INSERT INTO workflow.monitoring_inputs VALUES
        (:id,:decision,CAST(:v AS jsonb),:h)"""),
            {
                "id": identity,
                "decision": command.decision.decision_id,
                "v": encoded(body),
                "h": digest(body),
            },
        )
        return {"monitoring_ref": command.trigger_ref.model_dump()}

    def parent_expires_at(
        self,
        transaction: object,
        inputs: dict[str, Any],
        command: dict[str, Any],
        completion_id: str,
        request_id: str,
        run_id: str,
    ) -> datetime:
        """Verify the frozen historical cause while holding the corresponding Portfolio fence."""
        c = cast(Connection, transaction)
        body = self._load(c, inputs, lock_portfolio=True)
        if self._parse(command).model_dump(mode="json") != body["command"]:
            raise IntegrityError("Main Monitoring admission source mismatch")
        if c.scalar(
            text("""SELECT EXISTS (SELECT 1 FROM workflow.monitoring_requests
              WHERE id=:id OR request_id=:request OR run_id=:run)
            OR EXISTS (SELECT 1 FROM workflow.monitoring_outbox WHERE id=:completion)"""),
            {
                "id": body["command"]["trigger_ref"]["object_id"],
                "completion": completion_id,
                "request": request_id,
                "run": run_id,
            },
        ):
            raise IntegrityError("Main Monitoring publication identity mismatch")
        expiry = datetime.fromisoformat(body["trigger"]["expires_at"])
        if expiry.utcoffset() is None:
            raise IntegrityError("Main Monitoring expiry must be timezone aware")
        return expiry

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        body = self._load(c, inputs)
        identity = body["command"]["trigger_ref"]["object_id"]
        if c.scalar(
            text("SELECT id FROM workflow.monitoring_requests WHERE id=:id"), {"id": identity}
        ):
            self.read_in(c, identity)
        else:
            self._eligible(c, body["command"]["trigger_ref"])

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, at: datetime
    ) -> str:
        c = cast(Connection, transaction)
        body = self._load(c, inputs)
        self._eligible(c, body["command"]["trigger_ref"])
        if datetime.fromisoformat(body["command"]["decision"]["expires_at"]) <= now(c):
            raise ValueError("New Decision expired before Main publication")
        identity = body["command"]["trigger_ref"]["object_id"]
        published = now(c)
        content = {
            "owner": "main",
            "contract_version": DEFINITION,
            "monitoring_ref": {"object_id": identity, "version": "1"},
            "workflow_run_id": claim.run_id,
            "request_id": claim.request_id,
            "attempt_id": claim.attempt_id,
            "completion_id": claim.completion_id,
            "published_at": published.isoformat(),
        }
        c.execute(
            text("""INSERT INTO workflow.monitoring_requests VALUES
        (:id,CAST(:v AS jsonb),:completion,:request,:run,:attempt,:now)"""),
            {
                "id": identity,
                "v": encoded(content),
                "completion": claim.completion_id,
                "request": claim.request_id,
                "run": claim.run_id,
                "attempt": claim.attempt_id,
                "now": published,
            },
        )
        c.execute(
            text("INSERT INTO workflow.monitoring_outbox VALUES (:id,:trigger)"),
            {"id": claim.completion_id, "trigger": identity},
        )
        return str(identity)


class MonitoredDecision:
    """T02 calls freeze after intake lock, in the child run creation transaction."""

    environment = "TEST"
    definition = DECISION_DEF

    def __init__(self, main: MonitoringMain) -> None:
        self.main = main
        self.owner = cast(MonitoredDecisionOwner, main.decisions)

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        identity = AssessmentRef.model_validate(inputs.get("main_ref")).object_id
        if inputs != self.main.child_inputs(c, identity):
            raise ValueError("Exact published Main Decision route required")
        self.main._eligible(c, inputs["main_ref"])
        # The Portfolio fence remains held through Owner freeze and run commit.
        frozen = self.owner.freeze_monitoring(c, inputs["decision"])
        self.main._eligible(c, inputs["main_ref"])
        return frozen

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        self.owner.validate(transaction, inputs)

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, at: datetime
    ) -> str:
        return self.owner.publish(transaction, inputs, claim, at)

    def publication(self, transaction: object, completion_id: str) -> str | None:
        return self.owner.publication(transaction, completion_id)
