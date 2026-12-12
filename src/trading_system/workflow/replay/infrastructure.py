"""Dedicated TEST Replay of exact published Monitoring/Main/Decision evidence."""

from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast

from pydantic import model_validator
from sqlalchemy import Connection, Engine, RowMapping, text
from sqlalchemy.exc import NoResultFound

from trading_system.de.application import ExactRef
from trading_system.de.contracts import MarketSnapshotReader
from trading_system.monitoring.application import (
    ReplayCorrection,
    ReplayReceipt,
    ReplayRequest,
    replay,
)
from trading_system.monitoring.contracts import (
    MonitoringSpec,
    ObservationCommand,
    Record,
    digest,
    encoded,
)
from trading_system.platform.cas import IntegrityError
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import (
    REPLAY_DEFINITION,
    REPLAY_OPERATION,
    Claim,
    ExecutionPolicy,
    replay_intake_key,
)
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.monitoring.infrastructure import DEFINITION as MAIN_DEFINITION
from trading_system.workflow.monitoring.infrastructure import (
    MonitoringMain,
    MonitoringMainHistoryReader,
)


class ReplayOrigin(Record):
    run_id: str
    main_completion_id: str
    trigger_ref: ExactRef
    observation_id: str
    decision_ref: ExactRef


class ReplaySelection(Record):
    contract_version: Literal["replay.monitoring@1"]
    mode: Literal["ORIGINAL_PIT", "CORRECTED"]
    origin: ReplayOrigin
    correction: ReplayCorrection | None = None

    @model_validator(mode="after")
    def require_exact_mode(self) -> ReplaySelection:
        if (self.mode == "CORRECTED") != (self.correction is not None):
            raise ValueError("Only corrected Replay selects a correction")
        return self

    @classmethod
    def parse(cls, body: dict[str, Any]) -> ReplaySelection:
        return cls.model_validate_json(encoded(body))

    def canonical(self) -> dict[str, Any]:
        value = self.model_dump(mode="json")
        if self.correction is not None:
            value["correction"]["cutoff_at"] = self.correction.cutoff_at.astimezone(UTC).isoformat()
        return value

    def intake_key(self) -> str:
        return replay_intake_key(self.canonical())


class ReplayObservationReader(Protocol):
    @property
    def markets(self) -> MarketSnapshotReader: ...

    def read_trigger_observation(
        self, transaction: object, ref: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...


class ReplayCapability:
    environment = "TEST"
    definition = REPLAY_DEFINITION

    def __init__(
        self,
        original: MonitoringMain,
        monitoring: ReplayObservationReader,
        redactor: SecretRedactor,
        *,
        history: MonitoringMainHistoryReader | None = None,
    ) -> None:
        bound_owner: object = original.monitoring
        if bound_owner is not monitoring:
            raise ValueError("Replay requires the original Monitoring owner")
        if history is not None:
            history_owner: object = history.monitoring
            if history_owner is not monitoring:
                raise ValueError("Replay requires the original Monitoring owner")
        self.original, self.monitoring, self.redactor = original, monitoring, redactor
        self.history = history

    def _calculate(self, selection: ReplaySelection) -> tuple[ReplayReceipt, str]:
        try:
            with self.original.engine.begin() as owner:
                driver = owner.connection.driver_connection
                if driver is None or driver.autocommit is not False:
                    raise ValueError("Replay Owner readback requires a real transaction")
                owner.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                owner.execute(text("SET LOCAL TIME ZONE 'UTC'"))
                return self._calculate_in(owner, selection)
        except NoResultFound as error:
            raise ValueError("Missing exact published Replay origin") from error

    def _calculate_in(
        self, owner: Connection, selection: ReplaySelection
    ) -> tuple[ReplayReceipt, str]:
        origin = selection.origin
        reader = self.history if self.history is not None else self.original
        receipt = reader.read_in(owner, origin.trigger_ref.object_id)
        trigger, observation = self.monitoring.read_trigger_observation(
            owner, origin.trigger_ref.model_dump()
        )
        run = (
            owner.execute(
                text("""SELECT r.definition,r.state,q.completion_id,q.result_ref,q.state AS step
                    FROM workflow.runs r JOIN workflow.requests q ON q.run_id=r.id
                    WHERE r.id=:run AND q.id=:request"""),
                {"run": origin.run_id, "request": receipt["request_id"]},
            )
            .mappings()
            .one()
        )
        decision = reader.decision_in(owner, origin.trigger_ref.object_id)
        if (
            run["definition"] != MAIN_DEFINITION
            or run["state"] != "SUCCEEDED"
            or run["step"] != "SUCCEEDED"
            or run["completion_id"] != origin.main_completion_id
            or run["result_ref"] != origin.trigger_ref.object_id
            or receipt["completion_id"] != origin.main_completion_id
            or receipt["workflow_run_id"] != origin.run_id
            or receipt["trigger"] != trigger
            or trigger["observation_id"] != origin.observation_id
            or decision["decision_ref"] != origin.decision_ref.model_dump()
        ):
            raise IntegrityError("Replay origin does not match the exact published causal chain")
        command = ObservationCommand.model_validate_json(encoded(observation["command"]))
        rule = MonitoringSpec.model_validate_json(encoded(observation["rule"]))
        corrected = (
            None
            if selection.correction is None
            else self.monitoring.markets.read_snapshot(
                owner, selection.correction.snapshot_ref.model_dump()
            )
        )
        result = replay(
            ReplayRequest(
                mode=selection.mode,
                original=command,
                original_observed_at=datetime.fromisoformat(observation["observed_at"]),
                correction=selection.correction,
            ),
            rule,
            observation["previous"],
            observation["current"],
            observation["state"],
            corrected=corrected,
        )
        return result, digest({"main": receipt, "observation": observation, "decision": decision})

    def freeze(self, transaction: object, inputs: dict[str, Any]) -> dict[str, Any]:
        selection = ReplaySelection.parse(inputs)
        if selection.canonical() != inputs:
            raise ValueError("Canonical Replay intake required")
        if self.redactor.redact(encoded(inputs)) != encoded(inputs):
            raise ValueError("Secret material refused")
        self._calculate(selection)
        return inputs

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        self._calculate(ReplaySelection.parse(inputs))

    def publication(self, transaction: object, completion_id: str) -> str | None:
        row = self.read_publication(cast(Connection, transaction), completion_id)
        return None if row is None else str(row["completion_id"])

    def read_publication(self, c: Connection, completion_id: str) -> RowMapping | None:
        row = (
            c.execute(
                text("""SELECT p.*,q.specification,q.run_id AS request_run,q.operation,
                    q.completion_id AS request_completion,
                    r.definition,r.intake_key,a.request_id AS attempt_request
                    FROM replay.publications p JOIN workflow.requests q ON q.id=p.request_id
                    JOIN workflow.runs r ON r.id=p.run_id
                    JOIN workflow.attempts a ON a.id=p.attempt_id
                    WHERE p.completion_id=:completion"""),
                {"completion": completion_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        selection = ReplaySelection.parse(row["specification"]["inputs"])
        if (
            row["request_run"] != row["run_id"]
            or row["attempt_request"] != row["request_id"]
            or row["request_completion"] != row["completion_id"]
            or row["definition"] != REPLAY_DEFINITION
            or row["operation"] != REPLAY_OPERATION
            or row["intake_key"] != selection.intake_key()
        ):
            raise IntegrityError("Replay publication does not match its durable request")
        expected = self._body(selection)
        if row["content"] != expected or digest(expected) != row["content_hash"]:
            raise IntegrityError("Replay publication evidence mismatch")
        return row

    def _body(self, selection: ReplaySelection) -> dict[str, Any]:
        result, origin_hash = self._calculate(selection)
        return {
            "owner": "replay",
            "selection": selection.canonical(),
            "original_evidence_sha256": origin_hash,
            "receipt": result.model_dump(mode="json"),
        }

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        if claim.operation != REPLAY_OPERATION:
            raise ValueError("Exact Replay claim required")
        existing = self.read_publication(c, claim.completion_id)
        if existing is not None:
            return str(existing["completion_id"])
        body = self._body(ReplaySelection.parse(inputs))
        if self.redactor.redact(encoded(body)) != encoded(body):
            raise ValueError("Secret material refused")
        c.execute(
            text("""INSERT INTO replay.publications
                (completion_id,run_id,request_id,attempt_id,content,content_hash,published_at)
                VALUES (:completion,:run,:request,:attempt,CAST(:body AS jsonb),:hash,:now)"""),
            {
                "completion": claim.completion_id,
                "run": claim.run_id,
                "request": claim.request_id,
                "attempt": claim.attempt_id,
                "body": encoded(body),
                "hash": digest(body),
                "now": now,
            },
        )
        return claim.completion_id


class ReplayRunner:
    """Only the selected Replay run may be advanced or recovered."""

    def __init__(self, engine: Engine, capability: ReplayCapability) -> None:
        self.capability = capability
        self.runtime = PostgresRuntime(
            engine,
            "TEST",
            definitions=frozenset({REPLAY_DEFINITION}),
            capabilities={REPLAY_OPERATION: capability},
        )

    def submit(self, command: dict[str, Any], budget: ExecutionPolicy) -> str:
        parsed = ReplaySelection.parse(command)
        body = parsed.canonical()
        if self.capability.redactor.redact(encoded(body)) != encoded(body):
            raise ValueError("Secret material refused")
        return self.runtime.admit_operation(
            parsed.intake_key(),
            REPLAY_DEFINITION,
            REPLAY_OPERATION,
            body,
            budget,
            datetime.now(UTC),
        )

    def advance(self, run_id: str) -> dict[str, Any]:
        self.runtime.status(run_id)
        now = datetime.now(UTC)
        self.runtime.recover(now, run_id=run_id)
        claim = self.runtime.claim(run_id, now)
        if claim is not None:
            self.runtime.publish(claim, now)
            self.runtime.complete(claim, now)
        return self.status(run_id)

    def status(self, run_id: str) -> dict[str, Any]:
        status = self.runtime.status(run_id)
        (request,) = status["requests"]
        publication = None
        if request["result_ref"] is not None:
            with self.runtime.engine.begin() as c:
                row = self.capability.read_publication(c, request["completion_id"])
                if row is None or row["completion_id"] != request["result_ref"]:
                    raise IntegrityError("Replay result lacks its exact publication")
                publication = dict(row["content"])
        return {"workflow": status, "publication": publication}
