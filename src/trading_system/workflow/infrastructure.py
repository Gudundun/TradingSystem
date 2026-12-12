"""PostgreSQL control repository. Run-row locking establishes one lock order.

The synthetic fixture remains installed by default. The composition root may
register explicit local-artifact/DB capabilities; missing handlers block dispatch.
No external effect is inferred absent.
"""

import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any, Literal, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, RowMapping, text
from sqlalchemy.exc import SQLAlchemyError

from trading_system.platform import test_operation
from trading_system.platform.cas import IntegrityError
from trading_system.platform.database import require_unmanaged_database
from trading_system.workflow.application import AdmissionFreeze, LocalCapability
from trading_system.workflow.contracts import (
    REPLAY_DEFINITION,
    REPLAY_OPERATION,
    REPLAY_ROLE,
    AdmissionExpired,
    Claim,
    ExecutionPolicy,
    ExpiredMonitoringParent,
    IntakeLookup,
    LeaseLost,
    MonitoringParentRecovery,
    WorkflowConflict,
    replay_intake_key,
)
from trading_system.workflow.replay.schema.infrastructure import verify_replay_writer

DEFINITION = "t02.local-square@1"
OPERATIONS = frozenset({"test.seed@1", "test.square@1"})
TERMINAL = frozenset({"SUCCEEDED", "TERMINAL_FAILURE", "CANCELLED", "OBSOLETE"})
MONITORING_PARENT = "main.monitoring-reevaluation@1"
ACTIVE_ATTEMPTS = frozenset({"CREATED", "DISPATCHED", "RUNNING", "RECONCILING"})
MONITORING_TRIGGER_EXPIRED = "MONITORING_TRIGGER_EXPIRED"


def _one(c: Connection, sql: str, **params: Any) -> RowMapping:
    return c.execute(text(sql), params).mappings().one()


def _history(c: Connection, entity: str, state: str, reason: str, now: datetime) -> None:
    c.execute(
        text("""INSERT INTO workflow.transitions(entity_id,state,reason,recorded_at)
        VALUES (:entity,:state,:reason,:now)"""),
        {"entity": entity, "state": state, "reason": reason, "now": now},
    )


def _database_now(c: Connection) -> datetime:
    return cast(datetime, c.scalar(text("SELECT clock_timestamp()")))


def _lock_intake(c: Connection, intake_key: str) -> None:
    c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 7))"), {"key": intake_key})


def _matching_intake(c: Connection, intake_key: str, specification: dict[str, Any]) -> str | None:
    old = (
        c.execute(text("SELECT * FROM workflow.runs WHERE intake_key=:key"), {"key": intake_key})
        .mappings()
        .one_or_none()
    )
    if old is None:
        return None
    stored = old["specification"]
    if (
        old["definition"] != specification["definition"]
        or stored.get("admission_specification", stored) != specification
    ):
        raise WorkflowConflict("Intake identity content conflict")
    return str(old["id"])


def _require_runtime_transaction(engine: Engine, c: Connection, purpose: str) -> None:
    if c.engine is not engine or not c.in_transaction():
        raise ValueError(f"{purpose} requires the exact active runtime transaction")
    driver = c.connection.driver_connection
    if driver is None or driver.autocommit is not False:
        raise ValueError(f"{purpose} requires a real PostgreSQL transaction")


def runtime_write_transaction(
    engine: Engine,
    factory: Callable[[], AbstractContextManager[Connection]] | None,
) -> Callable[[], AbstractContextManager[Connection]]:
    if factory is None:
        return engine.begin

    @contextmanager
    def injected() -> Iterator[Connection]:
        with factory() as connection:
            _require_runtime_transaction(engine, connection, "Injected writer")
            yield connection

    return injected


class PostgresRuntime:
    def __init__(
        self,
        engine: Engine,
        environment: str,
        definitions: frozenset[str] = frozenset({DEFINITION}),
        fixed_test_time: bool = False,
        capabilities: dict[str, LocalCapability] | None = None,
        *,
        write_transaction: Callable[[], AbstractContextManager[Connection]] | None = None,
    ) -> None:
        if environment not in {"DEV", "TEST"}:
            raise ValueError("T02 fixture refuses PROD")
        self.replay_only = REPLAY_DEFINITION in definitions
        if self.replay_only and (
            environment != "TEST"
            or fixed_test_time
            or definitions != frozenset({REPLAY_DEFINITION})
            or set(capabilities or {}) != {REPLAY_OPERATION}
        ):
            raise ValueError("Replay requires its isolated TEST runtime")
        if write_transaction is not None and (self.replay_only or environment == "DEV"):
            raise ValueError("Write transaction injection requires the ordinary TEST runtime")
        with engine.connect() as c:
            identity = c.execute(text("SELECT current_database(), current_user")).one()
            role = REPLAY_ROLE if self.replay_only else f"ts_{environment.lower()}"
            if identity != (f"ai_investment_{environment.lower()}", role) or (
                self.replay_only and c.scalar(text("SELECT session_user")) != REPLAY_ROLE
            ):
                raise ValueError("Runtime database identity mismatch")
            if self.replay_only:
                verify_replay_writer(c)
        self.engine = engine
        self._write_transaction = runtime_write_transaction(engine, write_transaction)
        self.environment = environment
        self.definitions = definitions
        self.capabilities = capabilities or {}
        if any(cap.environment != environment for cap in self.capabilities.values()):
            raise ValueError("Capability environment mismatch")
        if set(self.capabilities) & OPERATIONS:
            raise ValueError("Cannot replace installed T02 operations")
        if fixed_test_time and environment != "TEST":
            raise ValueError("Fixed time is TEST-only")
        self.fixed_test_time = fixed_test_time

    def _time(self, c: Connection, requested: datetime) -> datetime:
        if requested.tzinfo is None or requested.utcoffset() is None:
            raise ValueError("Timezone-aware time required")
        if self.fixed_test_time:
            return requested
        # Server wall clock read AFTER lock acquisition: lock waits cannot extend a lease.
        return _database_now(c)

    def admit(self, intake_key: str, value: int, policy: ExecutionPolicy, now: datetime) -> str:
        if self.replay_only or not intake_key or len(intake_key) > 200 or abs(value) > 1_000_000:
            raise ValueError("Invalid synthetic operation input")
        specification = {
            "value": value,
            "policy": asdict(policy),
            "environment": self.environment,
            "definition": DEFINITION,
        }
        return self._admit(intake_key, specification, policy, now, ("test.seed@1", "test.square@1"))

    def admit_operation(
        self,
        intake_key: str,
        definition: str,
        operation: str,
        inputs: dict[str, Any],
        policy: ExecutionPolicy,
        now: datetime,
        *,
        admission: AdmissionFreeze | None = None,
        admit_before: datetime | None = None,
        transaction: Connection | None = None,
    ) -> str:
        specification = self._operation_specification(
            intake_key, definition, operation, inputs, policy
        )
        capability = self.capabilities[operation]
        if admit_before is not None and (
            self.environment != "TEST"
            or operation != MONITORING_PARENT
            or not isinstance(capability, AdmissionFreeze)
            or admit_before.utcoffset() is None
        ):
            raise ValueError(
                "An aware admission deadline requires the registered TEST Monitoring owner"
            )
        if isinstance(capability, AdmissionFreeze):
            if admission is not None and admission is not capability:
                raise ValueError("Cannot replace the registered owner admission adapter")
            admission = capability
        return self._admit(
            intake_key,
            specification,
            policy,
            now,
            (operation,),
            admission,
            admit_before,
            transaction,
        )

    def lookup_operation(
        self,
        intake_key: str,
        definition: str,
        operation: str,
        inputs: dict[str, Any],
        policy: ExecutionPolicy,
    ) -> IntakeLookup:
        specification = self._operation_specification(
            intake_key, definition, operation, inputs, policy
        )
        with self.engine.begin() as c:
            _lock_intake(c, intake_key)
            run_id = _matching_intake(c, intake_key, specification)
            if run_id is not None:
                operations = c.scalars(
                    text("SELECT operation FROM workflow.requests WHERE run_id=:run ORDER BY step"),
                    {"run": run_id},
                ).all()
                if tuple(operations) != (operation,):
                    raise WorkflowConflict("Intake operation conflict")
            return IntakeLookup(run_id, _database_now(c))

    def _operation_specification(
        self,
        intake_key: str,
        definition: str,
        operation: str,
        inputs: dict[str, Any],
        policy: ExecutionPolicy,
    ) -> dict[str, Any]:
        if (
            not intake_key
            or len(intake_key) > 200
            or definition not in self.definitions
            or operation not in self.capabilities
            or self.capabilities[operation].definition != definition
        ):
            raise ValueError("Unregistered local operation or invalid intake key")
        if operation == REPLAY_OPERATION and intake_key != replay_intake_key(inputs):
            raise ValueError("Replay requires the exact derived intake key")
        if operation in {MONITORING_PARENT, "main.monitored-decision@1"}:
            ref = inputs.get("trigger_ref" if operation == MONITORING_PARENT else "main_ref")
            stage = "MAIN" if operation == MONITORING_PARENT else "DECISION"
            if not isinstance(ref, dict) or intake_key != (
                "monitoring:" + str(ref.get("object_id")) + ":" + stage
            ):
                raise ValueError("Monitoring requires the exact fixed causal intake key")
        return {
            "value": 0,
            "policy": asdict(policy),
            "environment": self.environment,
            "definition": definition,
            "inputs": inputs,
        }

    def lock_intake(self, c: Connection, intake_key: str) -> None:
        _require_runtime_transaction(self.engine, c, "Intake fencing")
        require_unmanaged_database(c)
        _lock_intake(c, intake_key)

    def _admit(
        self,
        intake_key: str,
        specification: dict[str, Any],
        policy: ExecutionPolicy,
        now: datetime,
        operations: tuple[str, ...],
        admission: AdmissionFreeze | None = None,
        admit_before: datetime | None = None,
        transaction: Connection | None = None,
    ) -> str:
        # Monitoring identities are a closed causal namespace. Even a runtime
        # composed only with the ordinary Decision Owner cannot preempt them.
        if intake_key.startswith("monitoring:") and operations not in {
            (MONITORING_PARENT,),
            ("main.monitored-decision@1",),
        }:
            raise ValueError("Reserved Monitoring intake requires its registered adapter")
        if intake_key.startswith("replay:") != (operations == (REPLAY_OPERATION,)):
            raise ValueError("Reserved Replay intake requires its registered adapter")
        if (operations == (REPLAY_OPERATION,)) != self.replay_only:
            raise ValueError("Replay intake requires its isolated runtime")
        run_id = str(uuid4())
        with self._write_transaction() if transaction is None else nullcontext(transaction) as c:
            _require_runtime_transaction(self.engine, c, "Intake fencing")
            if transaction is not None:
                require_unmanaged_database(c)
            # Serialize duplicate intake before resolving any mutable owner head.
            # Every admission follows intake -> owner locks; activation takes no
            # workflow locks. Repeated intake preserves its original frozen world.
            _lock_intake(c, intake_key)
            existing_run = _matching_intake(c, intake_key, specification)
            if existing_run is not None:
                return existing_run
            if admission is not None:
                specification = {
                    **specification,
                    "inputs": admission.freeze(c, specification["inputs"]),
                    "admission_specification": specification,
                }
            encoded = json.dumps(specification, sort_keys=True)
            now = self._time(c, now)
            if admit_before is not None and _database_now(c) >= admit_before:
                raise AdmissionExpired("Monitoring admission deadline elapsed")
            inserted = c.scalar(
                text("""INSERT INTO workflow.runs
                (id,intake_key,definition,specification,state,created_at,deadline)
                VALUES (:id,:key,:definition,CAST(:spec AS jsonb),'PENDING',:now,:deadline)
                ON CONFLICT (intake_key) DO NOTHING RETURNING id"""),
                {
                    "id": run_id,
                    "key": intake_key,
                    "definition": specification["definition"],
                    "spec": encoded,
                    "now": now,
                    "deadline": now + timedelta(seconds=policy.elapsed_seconds),
                },
            )
            if inserted is None:
                old = _one(c, "SELECT * FROM workflow.runs WHERE intake_key=:key", key=intake_key)
                if (
                    old["definition"] != specification["definition"]
                    or old["specification"] != specification
                ):
                    raise WorkflowConflict("Intake identity content conflict")
                return str(old["id"])
            previous = None
            for step, operation in enumerate(operations):
                request_id = str(uuid4())
                state = "READY" if previous is None else "PENDING"
                c.execute(
                    text("""INSERT INTO workflow.requests
                    (id,run_id,step,operation,specification,completion_id,state)
                    VALUES (:id,:run,:step,:op,CAST(:spec AS jsonb),:completion,:state)"""),
                    {
                        "id": request_id,
                        "run": run_id,
                        "step": step,
                        "op": operation,
                        "spec": encoded,
                        "completion": str(uuid4()),
                        "state": state,
                    },
                )
                if previous:
                    c.execute(
                        text("""INSERT INTO workflow.dependencies
                        (request_id,producer_id,state) VALUES (:id,:producer,'UNRESOLVED')"""),
                        {"id": request_id, "producer": previous},
                    )
                _history(c, request_id, state, "ADMIT_NEW", now)
                previous = request_id
            _history(c, run_id, "PENDING", "ADMIT_NEW", now)
        return run_id

    def _run(self, c: Connection, run_id: str) -> RowMapping:
        run = _one(
            c,
            """SELECT * FROM workflow.runs WHERE id=:id
            AND ((definition=:replay) = :replay_only) FOR UPDATE""",
            id=run_id,
            replay=REPLAY_DEFINITION,
            replay_only=self.replay_only,
        )
        if run["specification"]["environment"] != self.environment:
            raise ValueError("Execution environment mismatch")
        return run

    def _available(self, c: Connection, run: RowMapping) -> bool:
        operations = set(
            c.scalars(
                text("SELECT operation FROM workflow.requests WHERE run_id=:id"), {"id": run["id"]}
            )
        )
        return (
            run["definition"] in self.definitions
            and operations <= OPERATIONS | self.capabilities.keys()
            and all(
                self.capabilities[op].definition == run["definition"]
                for op in operations
                if op in self.capabilities
            )
        )

    def _publication(self, c: Connection, request: RowMapping) -> str | None:
        capability = self.capabilities.get(str(request["operation"]))
        if capability is not None:
            return capability.publication(c, str(request["completion_id"]))
        result = c.scalar(
            text("SELECT result_id FROM platform.t02_publications WHERE completion_id=:id"),
            {"id": request["completion_id"]},
        )
        return str(result) if result is not None else None

    def _finish(
        self, c: Connection, request: RowMapping, attempt_id: str, result_id: str, now: datetime
    ) -> None:
        c.execute(
            text("UPDATE workflow.attempts SET state='SUCCEEDED' WHERE id=:id"), {"id": attempt_id}
        )
        c.execute(
            text("""UPDATE workflow.requests SET state='SUCCEEDED', result_ref=:ref,
            retry_at=NULL WHERE id=:id"""),
            {"ref": result_id, "id": request["id"]},
        )
        _history(c, attempt_id, "SUCCEEDED", "PUBLICATION_RECONCILED", now)
        _history(c, str(request["id"]), "SUCCEEDED", "CANONICAL_COMPLETION", now)

    def _retry(
        self,
        c: Connection,
        run: RowMapping,
        request: RowMapping,
        attempt_id: str,
        now: datetime,
        reason: str,
    ) -> None:
        policy = run["specification"]["policy"]
        retry_at = now + timedelta(seconds=policy["backoff_seconds"])
        allowed = request["attempts"] < policy["max_attempts"] and retry_at < run["deadline"]
        state = "RETRYABLE_FAILURE" if allowed else "TERMINAL_FAILURE"
        c.execute(
            text("""UPDATE workflow.requests SET state=:state,retry_at=:retry WHERE id=:id"""),
            {"state": state, "retry": retry_at if allowed else None, "id": request["id"]},
        )
        _history(
            c, attempt_id, "FAILED" if reason == "TECHNICAL_FAILURE" else "TIMED_OUT", reason, now
        )
        _history(c, str(request["id"]), state, reason, now)

    def _timeout_attempt(self, c: Connection, attempt_id: str, now: datetime) -> None:
        c.execute(
            text("UPDATE workflow.attempts SET state='RECONCILING' WHERE id=:id"),
            {"id": attempt_id},
        )
        _history(c, attempt_id, "RECONCILING", "LEASE_EXPIRED", now)
        # The original run lock fences the old worker until this disposition commits.
        c.execute(
            text("""UPDATE workflow.attempts SET state='TIMED_OUT',
            failure_class='CONFIRMED_NO_LOCAL_PUBLICATION' WHERE id=:id"""),
            {"id": attempt_id},
        )

    def _terminal_request(self, c: Connection, request_id: str, reason: str, now: datetime) -> None:
        c.execute(
            text("""UPDATE workflow.requests SET state='TERMINAL_FAILURE',
            retry_at=NULL WHERE id=:id"""),
            {"id": request_id},
        )
        _history(c, request_id, "TERMINAL_FAILURE", reason, now)

    def _refresh(
        self, c: Connection, run: RowMapping, now: datetime, *, reason: str = "COMPLETION_CONTRACT"
    ) -> None:
        # Published result refs, not upstream success alone, satisfy dependencies.
        producers = (
            c.execute(
                text("SELECT * FROM workflow.requests WHERE run_id=:run AND state='SUCCEEDED'"),
                {"run": run["id"]},
            )
            .mappings()
            .all()
        )
        for producer in producers:
            result = self._publication(c, producer)
            if result == producer["result_ref"]:
                c.execute(
                    text("""UPDATE workflow.dependencies SET state='SATISFIED',
                    result_ref=:result WHERE producer_id=:producer AND state='UNRESOLVED'"""),
                    {"result": result, "producer": producer["id"]},
                )
        ready = c.scalars(
            text("""UPDATE workflow.requests r SET state='READY'
            WHERE run_id=:run AND state='PENDING' AND NOT EXISTS
            (SELECT 1 FROM workflow.dependencies d WHERE d.request_id=r.id AND d.state!='SATISFIED')
            RETURNING id"""),
            {"run": run["id"]},
        ).all()
        for request_id in ready:
            _history(c, request_id, "READY", "DEPENDENCIES_PUBLISHED", now)
        states = set(
            c.scalars(
                text("SELECT state FROM workflow.requests WHERE run_id=:id"), {"id": run["id"]}
            )
        )
        state = "SUCCEEDED" if states == {"SUCCEEDED"} else "RUNNING"
        if "TERMINAL_FAILURE" in states:
            state = "TERMINAL_FAILURE"
            c.execute(
                text("""UPDATE workflow.dependencies d SET state='IMPOSSIBLE'
                FROM workflow.requests r WHERE d.producer_id=r.id AND r.run_id=:run
                AND r.state='TERMINAL_FAILURE' AND d.state='UNRESOLVED'"""),
                {"run": run["id"]},
            )
            cancelled = c.scalars(
                text("""UPDATE workflow.requests SET state='CANCELLED',retry_at=NULL
                WHERE run_id=:run AND state IN ('PENDING','READY','RETRYABLE_FAILURE')
                RETURNING id"""),
                {"run": run["id"]},
            ).all()
            for request_id in cancelled:
                _history(c, request_id, "CANCELLED", "WORKFLOW_TERMINAL_FAILURE", now)
        if state != run["state"]:
            c.execute(
                text("UPDATE workflow.runs SET state=:state WHERE id=:id"),
                {"state": state, "id": run["id"]},
            )
            _history(c, str(run["id"]), state, reason, now)

    def _recover_monitoring_parent(
        self,
        c: Connection,
        run: RowMapping,
        target: ExpiredMonitoringParent,
        capability: MonitoringParentRecovery,
    ) -> Literal["CONTINUE", "HANDLED", "WAIT"]:
        """Use this only inside recovery, while the selected parent run row stays locked."""
        request = _one(c, "SELECT * FROM workflow.requests WHERE run_id=:id", id=target.run_id)
        if (
            request["operation"] != MONITORING_PARENT
            or request["step"] != 0
            or request["specification"] != run["specification"]
        ):
            raise IntegrityError("Monitoring parent request mismatch")
        attempts = (
            c.execute(
                text("SELECT * FROM workflow.attempts WHERE request_id=:id ORDER BY ordinal"),
                {"id": request["id"]},
            )
            .mappings()
            .all()
        )
        active = next((a for a in attempts if a["state"] in ACTIVE_ATTEMPTS), None)
        publication = capability.publication(
            c, str(request["completion_id"]), attempt_id=None if active is None else active["id"]
        )
        if (
            request["state"] not in {"READY", "RUNNING", "RETRYABLE_FAILURE"}
            or (request["state"] == "RUNNING") != (active is not None)
            or request["attempts"] != len(attempts)
            or any(
                a["ordinal"] != ordinal
                or (a is active and ordinal != len(attempts))
                or (
                    a is not active
                    and (a["state"], a["failure_class"])
                    not in {
                        ("FAILED", "TECHNICAL_FAILURE"),
                        ("TIMED_OUT", "CONFIRMED_NO_LOCAL_PUBLICATION"),
                    }
                )
                for ordinal, a in enumerate(attempts, start=1)
            )
        ):
            raise IntegrityError("Monitoring parent attempt history is unresolved")
        if publication is not None:
            if active is None:
                raise IntegrityError("Monitoring parent publication has no active attempt")
            actual = _database_now(c)
            self._finish(c, request, str(active["id"]), publication, actual)
            self._refresh(c, run, actual)
        else:
            expiry = capability.parent_expires_at(
                c,
                request["specification"]["inputs"],
                target.command,
                str(request["completion_id"]),
                str(request["id"]),
                target.run_id,
            )
            # The historical source read can wait for Owner locks.
            actual = _database_now(c)
            if actual < expiry:
                return "CONTINUE"
            if active is not None:
                if actual < active["lease_until"]:
                    return "WAIT"
                attempt_id = str(active["id"])
                self._timeout_attempt(c, attempt_id, actual)
                _history(c, attempt_id, "TIMED_OUT", "CONFIRMED_NO_LOCAL_PUBLICATION", actual)
            self._terminal_request(c, str(request["id"]), MONITORING_TRIGGER_EXPIRED, actual)
            self._refresh(c, run, actual, reason=MONITORING_TRIGGER_EXPIRED)
        c.execute(
            text("UPDATE workflow.runs SET blocked_reason=NULL WHERE id=:id"),
            {"id": target.run_id},
        )
        return "HANDLED"

    def recover(
        self,
        now: datetime,
        *,
        run_id: str | None = None,
        expired_parent: ExpiredMonitoringParent | None = None,
    ) -> list[str]:
        if self.replay_only and run_id is None:
            raise ValueError("Replay recovery requires one exact run")
        blocked: list[str] = []
        parent_capability = self.capabilities.get(MONITORING_PARENT)
        if expired_parent is not None and (
            not run_id
            or run_id != expired_parent.run_id
            or self.environment != "TEST"
            or self.fixed_test_time
            or not isinstance(parent_capability, MonitoringParentRecovery)
        ):
            raise ValueError(
                "Exact targeted recovery requires the registered TEST Monitoring owner"
            )
        with self._write_transaction() as c:
            runs = (
                c.execute(
                    text("""SELECT * FROM workflow.runs
                WHERE (:targeted_parent OR
                  state NOT IN ('SUCCEEDED','TERMINAL_FAILURE','CANCELLED','OBSOLETE'))
                AND (CAST(:run AS text) IS NULL OR id=:run)
                AND ((definition=:replay) = :replay_only)
                ORDER BY id FOR UPDATE SKIP LOCKED"""),
                    {
                        "run": run_id,
                        "targeted_parent": expired_parent is not None,
                        "replay": REPLAY_DEFINITION,
                        "replay_only": self.replay_only,
                    },
                )
                .mappings()
                .all()
            )
            if expired_parent is not None and not runs:
                return [expired_parent.run_id]
            for run in runs:
                now = self._time(c, now)
                if run["specification"]["environment"] != self.environment:
                    raise ValueError("Execution environment mismatch")
                if expired_parent is not None:
                    expected = self._operation_specification(
                        run["intake_key"],
                        MONITORING_PARENT,
                        MONITORING_PARENT,
                        expired_parent.command,
                        expired_parent.budget,
                    )
                    if (
                        run["definition"] != MONITORING_PARENT
                        or run["specification"].get("admission_specification") != expected
                    ):
                        raise WorkflowConflict("Monitoring parent recovery target mismatch")
                    if run["state"] in TERMINAL:
                        continue
                if not self._available(c, run):
                    c.execute(
                        text(
                            "UPDATE workflow.runs SET blocked_reason='HANDLER_UNAVAILABLE' "
                            "WHERE id=:id"
                        ),
                        {"id": run["id"]},
                    )
                    blocked.append(str(run["id"]))
                    continue
                try:
                    if expired_parent is not None:
                        assert isinstance(parent_capability, MonitoringParentRecovery)
                        with c.begin_nested():
                            try:
                                recovery = self._recover_monitoring_parent(
                                    c, run, expired_parent, parent_capability
                                )
                            except (KeyError, TypeError, SQLAlchemyError) as exc:
                                raise IntegrityError("Unable to verify Monitoring parent") from exc
                        if recovery == "WAIT":
                            blocked.append(str(run["id"]))
                        if recovery != "CONTINUE":
                            continue
                        now = self._time(c, now)
                    items = (
                        c.execute(
                            text("SELECT * FROM workflow.requests WHERE run_id=:id"),
                            {"id": run["id"]},
                        )
                        .mappings()
                        .all()
                    )
                    for item in items:
                        capability = self.capabilities.get(str(item["operation"]))
                        if capability is not None:
                            capability.validate(c, item["specification"]["inputs"])
                except OSError, ValueError:
                    c.execute(
                        text(
                            "UPDATE workflow.runs SET blocked_reason='INPUT_INTEGRITY' WHERE id=:id"
                        ),
                        {"id": run["id"]},
                    )
                    blocked.append(str(run["id"]))
                    continue
                c.execute(
                    text("UPDATE workflow.runs SET blocked_reason=NULL WHERE id=:id"),
                    {"id": run["id"]},
                )
                requests = (
                    c.execute(
                        text("SELECT * FROM workflow.requests WHERE run_id=:id ORDER BY step"),
                        {"id": run["id"]},
                    )
                    .mappings()
                    .all()
                )
                for request in requests:
                    if request["state"] in TERMINAL:
                        continue
                    active = (
                        c.execute(
                            text("""SELECT * FROM workflow.attempts WHERE request_id=:id
                        AND state IN ('CREATED','DISPATCHED','RUNNING','RECONCILING')"""),
                            {"id": request["id"]},
                        )
                        .mappings()
                        .one_or_none()
                    )
                    if active is not None:
                        # A committed publication can outlive its lost response.
                        publication = self._publication(c, request)
                        if publication is not None:
                            self._finish(c, request, str(active["id"]), str(publication), now)
                        elif active["lease_until"] <= now:
                            # Only these registered local-transaction operations can prove absence.
                            self._timeout_attempt(c, str(active["id"]), now)
                            self._retry(
                                c,
                                run,
                                request,
                                str(active["id"]),
                                now,
                                "CONFIRMED_NO_LOCAL_PUBLICATION",
                            )
                    elif now >= run["deadline"]:
                        self._terminal_request(c, str(request["id"]), "ELAPSED_BUDGET", now)
                    elif request["state"] == "RETRYABLE_FAILURE" and request["retry_at"] <= now:
                        c.execute(
                            text(
                                "UPDATE workflow.requests SET state='READY',retry_at=NULL "
                                "WHERE id=:id"
                            ),
                            {"id": request["id"]},
                        )
                        _history(c, str(request["id"]), "READY", "RETRY_CONDITION_MET", now)
                self._refresh(c, run, now)
        return blocked

    def claim(self, run_id: str, now: datetime) -> Claim | None:
        with self._write_transaction() as c:
            run = self._run(c, run_id)
            now = self._time(c, now)
            if (
                run["state"] in TERMINAL
                or run["blocked_reason"] is not None
                or now >= run["deadline"]
                or not self._available(c, run)
            ):
                return None
            request = (
                c.execute(
                    text("""SELECT * FROM workflow.requests WHERE run_id=:run
                AND state='READY' ORDER BY step LIMIT 1 FOR UPDATE"""),
                    {"run": run_id},
                )
                .mappings()
                .one_or_none()
            )
            if request is None:
                return None
            if request["attempts"] >= run["specification"]["policy"]["max_attempts"]:
                raise ValueError("Attempt budget exhausted")
            refs = c.scalars(
                text("""SELECT result_ref FROM workflow.dependencies WHERE request_id=:id
                AND state='SATISFIED' ORDER BY producer_id"""),
                {"id": request["id"]},
            ).all()
            value = run["specification"]["value"]
            if request["operation"] == "test.square@1":
                value = int(
                    c.scalar(
                        text("SELECT value FROM platform.t02_results WHERE id=:id"), {"id": refs[0]}
                    )
                )
            attempt_id = str(uuid4())
            until = min(
                now + timedelta(seconds=run["specification"]["policy"]["lease_seconds"]),
                cast(datetime, run["deadline"]),
            )
            context = {
                "definition": run["definition"],
                "operation": request["operation"],
                "value": value,
                "input_refs": list(refs),
                "environment": self.environment,
                "policy": run["specification"]["policy"],
            }
            c.execute(
                text("""INSERT INTO workflow.attempts
                (id,request_id,ordinal,state,context,started_at,lease_until)
                VALUES (:id,:request,:ordinal,'RUNNING',CAST(:context AS jsonb),:now,:until)"""),
                {
                    "id": attempt_id,
                    "request": request["id"],
                    "ordinal": request["attempts"] + 1,
                    "context": json.dumps(context),
                    "now": now,
                    "until": until,
                },
            )
            c.execute(
                text(
                    "UPDATE workflow.requests SET state='RUNNING',attempts=attempts+1 WHERE id=:id"
                ),
                {"id": request["id"]},
            )
            c.execute(text("UPDATE workflow.runs SET state='RUNNING' WHERE id=:id"), {"id": run_id})
            _history(c, attempt_id, "RUNNING", "PERSIST_BEFORE_DISPATCH", now)
            _history(c, str(request["id"]), "RUNNING", "ATTEMPT_CLAIMED", now)
            return Claim(
                run_id,
                str(request["id"]),
                attempt_id,
                str(request["completion_id"]),
                str(request["operation"]),
                value,
                until,
            )

    def _fence(self, c: Connection, claim: Claim, now: datetime) -> RowMapping:
        run = self._run(c, claim.run_id)
        now = self._time(c, now)
        attempt = _one(c, "SELECT * FROM workflow.attempts WHERE id=:id", id=claim.attempt_id)
        request = _one(c, "SELECT * FROM workflow.requests WHERE id=:id", id=claim.request_id)
        context = attempt["context"]
        if (
            run["state"] in TERMINAL
            or request["state"] != "RUNNING"
            or request["run_id"] != claim.run_id
            or attempt["request_id"] != claim.request_id
            or request["completion_id"] != claim.completion_id
            or context["operation"] != claim.operation
            or context["value"] != claim.value
            or attempt["state"] != "RUNNING"
            or attempt["lease_until"] <= now
            or run["deadline"] <= now
            or not self._available(c, run)
        ):
            raise LeaseLost("Attempt is no longer eligible")
        return request

    def renew(self, claim: Claim, now: datetime) -> datetime:
        with self._write_transaction() as c:
            self._fence(c, claim, now)
            now = self._time(c, now)
            run = self._run(c, claim.run_id)
            until = min(
                now + timedelta(seconds=run["specification"]["policy"]["lease_seconds"]),
                cast(datetime, run["deadline"]),
            )
            c.execute(
                text("UPDATE workflow.attempts SET lease_until=:until WHERE id=:id"),
                {"until": until, "id": claim.attempt_id},
            )
            _history(c, claim.attempt_id, "RUNNING", "LEASE_RENEWED", now)
            return until

    def publish(self, claim: Claim, now: datetime) -> str:
        with self._write_transaction() as c:
            _require_runtime_transaction(self.engine, c, "Publication")
            return self._publish_in(c, claim, now)

    def publish_in(self, c: Connection, claim: Claim, now: datetime) -> str:
        _require_runtime_transaction(self.engine, c, "Publication")
        require_unmanaged_database(c)
        return self._publish_in(c, claim, now)

    def _publish_in(self, c: Connection, claim: Claim, now: datetime) -> str:
        self._run(c, claim.run_id)
        now = self._time(c, now)
        self._fence(c, claim, now)
        capability = self.capabilities.get(claim.operation)
        if capability is not None:
            request = _one(c, "SELECT * FROM workflow.requests WHERE id=:id", id=claim.request_id)
            inputs = request["specification"]["inputs"]
            capability.validate(c, inputs)
            result = capability.publish(c, inputs, claim, now)
            # File work may consume the lease: recheck at the actual commit boundary.
            self._fence(c, claim, now)
            return result
        value = test_operation.compute(claim.operation, claim.value)
        return test_operation.publish(
            c, claim.completion_id, claim.attempt_id, claim.operation, value, now
        )

    def complete(self, claim: Claim, now: datetime) -> None:
        with self._write_transaction() as c:
            run = self._run(c, claim.run_id)
            now = self._time(c, now)
            request = _one(c, "SELECT * FROM workflow.requests WHERE id=:id", id=claim.request_id)
            if request["state"] == "SUCCEEDED":
                return
            self._fence(c, claim, now)
            result = self._publication(c, request)
            if result is None:
                raise ValueError("No published result")
            self._finish(c, request, claim.attempt_id, str(result), now)
            self._refresh(c, run, now)

    def fail(self, claim: Claim, now: datetime) -> None:
        with self._write_transaction() as c:
            self._run(c, claim.run_id)
            now = self._time(c, now)
            request = self._fence(c, claim, now)
            # A lost publication response is not a confirmed technical failure.
            if self._publication(c, request):
                raise ValueError("Publication exists; reconcile instead")
            c.execute(
                text(
                    "UPDATE workflow.attempts SET state='FAILED',"
                    "failure_class='TECHNICAL_FAILURE' WHERE id=:id"
                ),
                {"id": claim.attempt_id},
            )
            run = self._run(c, claim.run_id)
            self._retry(c, run, request, claim.attempt_id, now, "TECHNICAL_FAILURE")
            self._refresh(c, run, now)

    def deliver(self, limit: int, now: datetime, *, acknowledge: bool = True) -> int:
        if self.replay_only:
            raise ValueError("Replay runtime cannot deliver")
        if limit < 1:
            raise ValueError("Delivery limit must be positive")
        with self._write_transaction() as c:
            now = self._time(c, now)
            events = (
                c.execute(
                    text("""SELECT * FROM platform.t02_outbox
                WHERE NOT acknowledged ORDER BY id LIMIT :limit FOR UPDATE SKIP LOCKED"""),
                    {"limit": limit},
                )
                .mappings()
                .all()
            )
            for event in events:
                test_operation.delivered_effect(c, str(event["id"]), str(event["result_id"]), now)
                c.execute(
                    text("UPDATE platform.t02_outbox SET deliveries=deliveries+1 WHERE id=:id"),
                    {"id": event["id"]},
                )
        # Deliberate separate delivery acknowledgement boundary: duplicate delivery is safe.
        if acknowledge:
            with self._write_transaction() as c:
                for event in events:
                    c.execute(
                        text("UPDATE platform.t02_outbox SET acknowledged=true WHERE id=:id"),
                        {"id": event["id"]},
                    )
        return len(events)

    def status(self, run_id: str) -> dict[str, Any]:
        with self.engine.connect() as c:
            run = _one(
                c,
                """SELECT * FROM workflow.runs WHERE id=:id
                AND ((definition=:replay) = :replay_only)""",
                id=run_id,
                replay=REPLAY_DEFINITION,
                replay_only=self.replay_only,
            )
            requests = (
                c.execute(
                    text("""SELECT id,step,state,attempts,completion_id,result_ref,retry_at
                FROM workflow.requests WHERE run_id=:id ORDER BY step"""),
                    {"id": run_id},
                )
                .mappings()
                .all()
            )
            result = {
                "run_id": run_id,
                "state": run["state"],
                "definition": run["definition"],
                "blocked_reason": run["blocked_reason"],
                "requests": [dict(r) for r in requests],
            }
            if run["definition"] == MONITORING_PARENT and run["state"] == "TERMINAL_FAILURE":
                reason = c.scalar(
                    text("""SELECT reason FROM workflow.transitions
                    WHERE entity_id=:id AND state='TERMINAL_FAILURE'
                    ORDER BY sequence DESC LIMIT 1"""),
                    {"id": run_id},
                )
                if reason == MONITORING_TRIGGER_EXPIRED:
                    result["terminal_reason"] = reason
            return result
