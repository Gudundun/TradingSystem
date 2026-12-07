"""Read-only integrity evidence for Learning, Monitoring and Scheduler state.

The caller supplies an already-open PostgreSQL connection for the maintenance
resource and the exact LocalCAS for Learning or Monitoring history. This module performs no
writes, starts no transaction, and does not establish P3 completion or
publication.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

from psycopg.pq import TransactionStatus
from pydantic import BaseModel
from sqlalchemy import Connection, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import SQLAlchemyError

from trading_system.de.verified_contracts import ExactRef
from trading_system.decision.contracts import DEFINITION as DECISION_DEFINITION
from trading_system.decision.infrastructure import DecisionHistoryReader
from trading_system.learning.application import instant
from trading_system.learning.contracts import EvaluationHorizon
from trading_system.learning.infrastructure import (
    ExactReader,
    MarketReader,
    decode_horizon_bytes,
    encoded,
)
from trading_system.learning.publication.infrastructure import LearningHistoryReader
from trading_system.learning.workflow_contracts import DEFINITION as LEARNING_DEFINITION
from trading_system.learning.workflow_contracts import OPERATION as LEARNING_OPERATION
from trading_system.monitoring.infrastructure import MonitoringHistoryReader
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.recovery_contracts import canonical_digest
from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.thesis.contracts import AssessmentRef
from trading_system.workflow.monitoring.infrastructure import (
    CHILD_OPERATION as MAIN_CHILD_OPERATION,
)
from trading_system.workflow.monitoring.infrastructure import (
    DEFINITION as MAIN_DEFINITION,
)
from trading_system.workflow.monitoring.infrastructure import (
    OPERATION as MAIN_OPERATION,
)
from trading_system.workflow.monitoring.infrastructure import (
    MonitoringMainHistoryReader,
)
from trading_system.workflow.monitoring.infrastructure import (
    intake as main_intake,
)
from trading_system.workflow.scheduling.infrastructure import ScheduleStore

LEARNING_REVISION = "0025_learning_review"
MONITORING_REVISION = "0024_monitoring_reevaluation"
SCHEDULE_EVENTS_REVISION = "0026_scheduler"
# The merged T21 revision adds tables in workflow and leaves Learning inputs unchanged.
_LEARNING_INPUT_REVISIONS = frozenset({LEARNING_REVISION, "0026_scheduler"})
_MONITORING_REVISIONS = _LEARNING_INPUT_REVISIONS | {MONITORING_REVISION}
_BIGINT_MAX = 2**63 - 1
_SCHEDULE_SEQUENCE = "workflow.schedule_events_event_id_seq"
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_CONTENT_KEY = re.compile(r"sha256/([0-9a-f]{2})/([0-9a-f]{64})\Z")

FailureReason = Literal[
    "MALFORMED_HASH",
    "MALFORMED_KEY",
    "MISSING_BYTES",
    "UNREADABLE_BYTES",
    "DAMAGED_BYTES",
    "HASH_MISMATCH",
]


class LearningInputIntegrityError(ValueError):
    """The caller did not supply the exact known Learning source."""


class LearningHorizonIntegrityError(ValueError):
    """The registered Learning horizons do not close over their frozen bytes."""


class LearningOwnerOriginIntegrityError(ValueError):
    """A frozen Learning horizon does not bind exact Plan/State/Market Owner origins."""


class LearningPublicationIntegrityError(ValueError):
    """Published Learning history does not close over its frozen inputs and T02 records."""


class MonitoringHistoryIntegrityError(ValueError):
    """The restored Monitoring history does not close over its exact origins."""


class MonitoringMainHistoryIntegrityError(ValueError):
    """The restored Main causal history does not close over its exact origins."""


class ScheduleEventSequenceError(ValueError):
    """The schedule event identity sequence is not safe for continued allocation."""


class ScheduleDefinitionIntegrityError(ValueError):
    """The restored schedule definitions are not a complete, readable frozen set."""


@dataclass(frozen=True)
class InputFailure:
    input_id: str
    reason: FailureReason
    detail: str


@dataclass(frozen=True)
class LearningInputIntegrity:
    revision: str
    verified: tuple[str, ...]
    failures: tuple[InputFailure, ...]

    @property
    def complete(self) -> bool:
        return not self.failures


@dataclass(frozen=True)
class FrozenLearningHorizon:
    horizon: EvaluationHorizon
    horizon_key: str
    declaration_id: str
    declared_at: datetime
    generated_at: datetime


@dataclass(frozen=True)
class LearningHorizonIntegrity:
    revision: str
    horizons: tuple[FrozenLearningHorizon, ...]

    @property
    def empty(self) -> bool:
        """True only when the restored horizon registry genuinely has no rows."""
        return not self.horizons


@dataclass(frozen=True)
class PublishedLearningResult:
    result_id: str
    kind: str
    frozen_at: datetime
    generated_at: datetime
    request_id: str
    attempt_id: str
    run_id: str
    content_sha256: str


@dataclass(frozen=True)
class LearningPublicationIntegrity:
    revision: str
    published: tuple[PublishedLearningResult, ...]
    unpublished: tuple[str, ...]

    @property
    def empty(self) -> bool:
        """True only when the restored Learning tables contain no inputs or results."""
        return not (self.published or self.unpublished)

    @property
    def coverage(self) -> dict[str, Any]:
        return {
            "scope": "PUBLISHED_LEARNING_HISTORY",
            "frozen_inputs": "EXACT_CAS_BYTES",
            "horizon_registry": "REUSED_HORIZON_CHECK",
            "published_results": "EXACT_OWNER_HISTORY_READ",
            "unpublished_inputs": "FROZEN_BYTES_ONLY",
            "t02_publication_outbox": "EXACT_OWNER_READ",
            "t02_request_attempt": "BIDIRECTIONAL_RESULT_CHECK",
            "authority_directory": "NOT_COVERED",
            "complete_recovery_set": False,
            "runtime_activation": False,
        }

    @property
    def sha256(self) -> str:
        return canonical_digest(
            {
                "revision": self.revision,
                "published": [
                    {
                        "result_id": result.result_id,
                        "kind": result.kind,
                        "frozen_at": result.frozen_at.isoformat(),
                        "generated_at": result.generated_at.isoformat(),
                        "request_id": result.request_id,
                        "attempt_id": result.attempt_id,
                        "run_id": result.run_id,
                        "content_sha256": result.content_sha256,
                    }
                    for result in self.published
                ],
                "unpublished": list(self.unpublished),
            }
        )


@dataclass(frozen=True)
class LearningOriginReaders:
    """The original PC&R, Portfolio and Market Owner read ports."""

    plans: ExactReader
    states: ExactReader
    markets: MarketReader


@dataclass(frozen=True)
class LearningOwnerTransactionIdentity:
    """One active PostgreSQL reader transaction bound to its exact raw driver."""

    backend_pid: int
    virtual_transaction: str
    current_role: str
    session_role: str

    @property
    def key(self) -> str:
        return f"{self.backend_pid}:{self.virtual_transaction}"


@dataclass(frozen=True)
class VerifiedLearningOrigin:
    horizon_key: str
    plan_ref: str
    state_ref: str
    market_ref: str


@dataclass(frozen=True)
class LearningOwnerOriginIntegrity:
    revision: str
    origins: tuple[VerifiedLearningOrigin, ...]

    @property
    def empty(self) -> bool:
        """True only when the restored horizon registry genuinely has no rows."""
        return not self.origins

    @property
    def coverage(self) -> dict[str, Any]:
        return {
            "scope": "REGISTERED_LEARNING_HORIZON_OWNER_ORIGINS",
            "declaration_bytes_and_lineage": "REUSED_HORIZON_CHECK",
            "plan_state_market": "EXACT_OWNER_READ",
            "complete_recovery_set": False,
            "runtime_activation": False,
        }

    @property
    def sha256(self) -> str:
        return canonical_digest(
            {
                "revision": self.revision,
                "origins": [
                    {
                        "horizon_key": origin.horizon_key,
                        "plan_ref": origin.plan_ref,
                        "state_ref": origin.state_ref,
                        "market_ref": origin.market_ref,
                    }
                    for origin in self.origins
                ],
            }
        )


@dataclass(frozen=True)
class VerifiedMonitoringTrigger:
    trigger_ref: str
    observation_id: str
    rule_ref: str
    previous_market_ref: str | None
    current_market_ref: str | None
    state_ref: str | None
    content_sha256: str


@dataclass(frozen=True)
class MonitoringHistoryIntegrity:
    revision: str
    rules: tuple[str, ...]
    observations: tuple[str, ...]
    triggers: tuple[VerifiedMonitoringTrigger, ...]

    @property
    def empty(self) -> bool:
        """True only when all three restored Monitoring tables have no rows."""
        return not (self.rules or self.observations or self.triggers)

    @property
    def coverage(self) -> dict[str, Any]:
        return {
            "scope": "MONITORING_HISTORY_OWNER_ORIGINS",
            "monitoring_tables": [
                "monitoring.rules",
                "monitoring.observations",
                "monitoring.triggers",
            ],
            "market_portfolio_originals": "EXACT_OWNER_READ",
            "main_tables": "NOT_COVERED",
            "main_tables_pending": [
                "workflow.monitoring_inputs",
                "workflow.monitoring_requests",
                "workflow.monitoring_outbox",
            ],
            "main_causal_chain_pending": [
                "workflow.requests",
                "workflow.runs",
                "workflow.attempts",
                "decision.results",
                "decision.publications",
                "decision.outbox",
                "T02 child Decision route",
            ],
            "authority_directory": "NOT_COVERED",
            "complete_recovery_set": False,
            "runtime_activation": False,
        }

    @property
    def sha256(self) -> str:
        return canonical_digest(
            {
                "revision": self.revision,
                "rules": list(self.rules),
                "observations": list(self.observations),
                "triggers": [
                    {
                        "trigger_ref": trigger.trigger_ref,
                        "observation_id": trigger.observation_id,
                        "rule_ref": trigger.rule_ref,
                        "previous_market_ref": trigger.previous_market_ref,
                        "current_market_ref": trigger.current_market_ref,
                        "state_ref": trigger.state_ref,
                        "content_sha256": trigger.content_sha256,
                    }
                    for trigger in self.triggers
                ],
            }
        )


MonitoringMainState = Literal["UNCONSUMED", "FROZEN", "PUBLISHED"]
MonitoringChildState = Literal["NOT_RECORDED", "FROZEN", "PUBLISHED"]


@dataclass(frozen=True)
class VerifiedMonitoringMainRecord:
    trigger_id: str
    decision_id: str | None
    state: MonitoringMainState
    parent_run_id: str | None
    parent_request_id: str | None
    parent_attempt_id: str | None
    parent_completion_id: str | None
    child_state: MonitoringChildState | None
    child_run_id: str | None
    child_publication_id: str | None


@dataclass(frozen=True)
class MonitoringMainHistoryIntegrity:
    revision: str
    records: tuple[VerifiedMonitoringMainRecord, ...]

    @property
    def empty(self) -> bool:
        """True only when the three restored Main tables contain no rows."""
        return not any(record.state != "UNCONSUMED" for record in self.records)

    @property
    def coverage(self) -> dict[str, Any]:
        return {
            "scope": "MONITORING_MAIN_HISTORY_OWNER_ORIGINS",
            "main_tables": [
                "workflow.monitoring_inputs",
                "workflow.monitoring_requests",
                "workflow.monitoring_outbox",
            ],
            "trigger_source": "REUSED_MONITORING_HISTORY_READER",
            "reevaluation_subject": "EXACT_DECISION_OWNER_HISTORY",
            "parent_request_run_attempt_completion": "EXACT_CAUSAL_CHECK",
            "main_outbox_ownership": "EXACT_CAUSAL_CHECK",
            "frozen_and_published_states": "EXPLICIT",
            "recorded_child_route": "EXACT_T02_CHILD_ADMISSION_CHECK",
            "published_child_publication_and_outbox": "EXACT_DECISION_HISTORY_AND_OUTBOX",
            "unpublished_child_snapshot_bytes": "EXACT_DECISION_HISTORY",
            "authority_directory": "NOT_COVERED",
            "complete_recovery_set": False,
            "runtime_activation": False,
        }

    @property
    def sha256(self) -> str:
        return canonical_digest(
            {
                "revision": self.revision,
                "records": [
                    {
                        "trigger_id": record.trigger_id,
                        "decision_id": record.decision_id,
                        "state": record.state,
                        "parent_run_id": record.parent_run_id,
                        "parent_request_id": record.parent_request_id,
                        "parent_attempt_id": record.parent_attempt_id,
                        "parent_completion_id": record.parent_completion_id,
                        "child_state": record.child_state,
                        "child_run_id": record.child_run_id,
                        "child_publication_id": record.child_publication_id,
                    }
                    for record in self.records
                ],
            }
        )


@dataclass(frozen=True)
class ScheduleEventSequence:
    revision: str
    last_value: int
    is_called: bool
    max_event_id: int | None
    next_event_id: int


@dataclass(frozen=True)
class FrozenScheduleDefinition:
    schedule_id: str
    version: int
    content_hash: str
    registered_at: datetime


@dataclass(frozen=True)
class FrozenScheduleDefinitions:
    revision: str
    records: tuple[FrozenScheduleDefinition, ...]

    @property
    def schedule_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(record.schedule_id for record in self.records))

    @property
    def empty(self) -> bool:
        """True only when the restored definition table genuinely has no rows."""
        return not self.records


def verify_learning_inputs(connection: Connection, cas: LocalCAS) -> LearningInputIntegrity:
    """Rebind every frozen Learning input to the exact bytes in the given CAS."""
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    _require_read_only_snapshot(connection, LearningInputIntegrityError, "Learning input integrity")
    revision = _require_known_revision(connection)
    _require_inputs_schema(connection)
    rows = (
        connection.execute(
            text("SELECT id, content_key, content_hash FROM learning.inputs ORDER BY id")
        )
        .mappings()
        .all()
    )
    verified: list[str] = []
    failures: list[InputFailure] = []
    for row in rows:
        input_id = str(row["id"])
        failure = _verify_row(cas, input_id, row["content_key"], row["content_hash"])
        if failure is None:
            verified.append(input_id)
        else:
            failures.append(failure)
    return LearningInputIntegrity(revision, tuple(verified), tuple(failures))


def verify_learning_publications(
    connection: Connection, cas: LocalCAS
) -> LearningPublicationIntegrity:
    """Rebind every published Learning result to its exact frozen history.

    The caller supplies one read-only repeatable-read snapshot and the exact
    LocalCAS from the same recovery set. Frozen inputs are first checked at the
    byte/hash level, then the registered horizon closure is reused. Every
    ``learning.results`` row is read through the Learning Owner's original
    ``LearningHistoryReader.read_in`` path, which checks the frozen input, the
    exact T02 request/run/attempt chain, publication, outbox and horizon
    registry. Frozen inputs without a published result are reported separately
    and are never given publication authority or written back.

    This bounded segment does not claim the complete Authority directory, a
    RecoverySet, runtime activation or P3 completion.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    try:
        transaction = learning_owner_transaction_identity(connection)
        driver = connection.connection.driver_connection
    except LearningOwnerOriginIntegrityError as exc:
        raise LearningPublicationIntegrityError(
            "Learning publication transaction is unavailable"
        ) from exc
    revision = _require_supported_revision(
        connection,
        _LEARNING_INPUT_REVISIONS,
        LearningPublicationIntegrityError,
        "Learning publication history",
    )
    _require_learning_publication_relations(connection)
    inputs = verify_learning_inputs(connection, cas)
    if inputs.failures:
        detail = ", ".join(f"{failure.input_id}:{failure.reason}" for failure in inputs.failures)
        raise LearningPublicationIntegrityError(f"Frozen Learning inputs failed: {detail}")
    verify_learning_horizons(connection, cas)
    reader = LearningHistoryReader(cas)
    published: list[PublishedLearningResult] = []
    result_ids = tuple(
        str(identity)
        for identity in connection.execute(
            text("SELECT id FROM learning.results ORDER BY id")
        ).scalars()
    )
    for result_id in result_ids:
        try:
            content = reader.read_in(connection, {"object_id": result_id, "version": "1"})
        except (KeyError, TypeError, ValueError, OSError, SQLAlchemyError) as exc:
            raise LearningPublicationIntegrityError(
                f"published Learning result {result_id!r} does not close over "
                "its frozen publication history"
            ) from exc
        kind = content.get("kind")
        frozen_text = content.get("frozen_at")
        generated_text = content.get("generated_at")
        request_id = content.get("request_id")
        attempt_id = content.get("attempt_id")
        run_id = content.get("workflow_run_id")
        if (
            not isinstance(kind, str)
            or not kind
            or not isinstance(frozen_text, str)
            or not frozen_text
            or not isinstance(generated_text, str)
            or not generated_text
            or not isinstance(request_id, str)
            or not request_id
            or not isinstance(attempt_id, str)
            or not attempt_id
            or not isinstance(run_id, str)
            or not run_id
        ):
            raise LearningPublicationIntegrityError(
                f"published Learning result {result_id!r} has no closed Owner identity"
            )
        try:
            frozen_at = instant(frozen_text)
            generated_at = instant(generated_text)
        except (TypeError, ValueError) as exc:
            raise LearningPublicationIntegrityError(
                f"published Learning result {result_id!r} has no Owner timestamps"
            ) from exc
        if generated_at < frozen_at:
            raise LearningPublicationIntegrityError(
                f"published Learning result {result_id!r} precedes its frozen input"
            )
        published.append(
            PublishedLearningResult(
                result_id=result_id,
                kind=kind,
                frozen_at=frozen_at,
                generated_at=generated_at,
                request_id=request_id,
                attempt_id=attempt_id,
                run_id=run_id,
                content_sha256=canonical_digest(content),
            )
        )
    _require_no_orphan_learning_publications(connection)
    _verify_learning_request_results(connection, set(inputs.verified), published)
    try:
        final_transaction = learning_owner_transaction_identity(connection, expected_driver=driver)
    except LearningOwnerOriginIntegrityError as exc:
        raise LearningPublicationIntegrityError("Learning publication transaction changed") from exc
    if final_transaction != transaction:
        raise LearningPublicationIntegrityError("Learning publication transaction changed")
    result_set = set(result_ids)
    unpublished = tuple(identity for identity in inputs.verified if identity not in result_set)
    return LearningPublicationIntegrity(revision, tuple(published), unpublished)


def _verify_learning_request_results(
    connection: Connection, frozen_ids: set[str], published: list[PublishedLearningResult]
) -> None:
    outstanding = {publication.request_id: publication for publication in published}
    rows = connection.execute(
        text("""
            SELECT q.id, q.operation, q.specification, q.state, q.result_ref,
                   a.id AS attempt_id, a.state AS attempt_state
              FROM ONLY workflow.requests q
              LEFT JOIN ONLY learning.publications p ON p.request_id=q.id
              LEFT JOIN ONLY workflow.attempts a ON a.id=p.attempt_id AND a.request_id=q.id
             WHERE q.operation=:operation OR q.specification ->> 'definition'=:definition
             ORDER BY q.id
        """),
        {"operation": LEARNING_OPERATION, "definition": LEARNING_DEFINITION},
    ).mappings()
    for request in rows:
        specification = request["specification"]
        inputs = specification.get("inputs") if isinstance(specification, Mapping) else None
        ref = inputs.get("learning_input_ref") if isinstance(inputs, Mapping) else None
        input_id = ref.get("object_id") if isinstance(ref, Mapping) else None
        if (
            request["operation"] != LEARNING_OPERATION
            or not isinstance(specification, Mapping)
            or specification.get("definition") != LEARNING_DEFINITION
            or not isinstance(input_id, str)
            or input_id not in frozen_ids
            or inputs != {"learning_input_ref": {"object_id": input_id, "version": "1"}}
        ):
            raise LearningPublicationIntegrityError("Learning request lacks an exact frozen input")
        publication = outstanding.pop(request["id"], None)
        _verify_t02_result(
            request,
            publication.result_id if publication is not None else None,
            "Learning",
            error=LearningPublicationIntegrityError,
        )
        if publication is not None and (
            publication.result_id != input_id
            or request["attempt_id"] != publication.attempt_id
            or request["attempt_state"] != request["state"]
        ):
            raise LearningPublicationIntegrityError(
                "Learning request, attempt and publication differ"
            )
    if outstanding:
        raise LearningPublicationIntegrityError("Learning publication lacks its T02 request")


def _require_no_orphan_learning_publications(connection: Connection) -> None:
    orphaned = connection.scalar(
        text("""
            SELECT EXISTS (
                SELECT 1 FROM ONLY learning.publications p
                LEFT JOIN ONLY learning.results r ON r.id=p.result_id
                WHERE r.id IS NULL
                UNION ALL
                SELECT 1 FROM ONLY learning.outbox o
                LEFT JOIN ONLY learning.publications p ON p.id=o.id
                WHERE p.id IS NULL OR o.result_id IS DISTINCT FROM p.result_id
            )
        """)
    )
    if orphaned is not False:
        raise LearningPublicationIntegrityError(
            "Learning history has an orphan publication or outbox"
        )


def verify_learning_horizons(connection: Connection, cas: LocalCAS) -> LearningHorizonIntegrity:
    """Rebind every registered Learning horizon to its exact frozen declaration.

    The caller supplies one read-only repeatable-read snapshot and the exact
    LocalCAS from the same recovery set. The check binds the registered
    horizon_id/version/key to the stored declaration result, verifies the
    original artifact bytes with the Learning Owner decoder, and replays the
    declared predecessor chain. It does not rebuild Owner state, read plan or
    state facts, or establish P3 completion.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    _require_read_only_snapshot(
        connection, LearningHorizonIntegrityError, "Learning horizon integrity"
    )
    revision = _require_supported_revision(
        connection,
        _LEARNING_INPUT_REVISIONS,
        LearningHorizonIntegrityError,
        "Learning horizon integrity",
    )
    _require_horizon_relations(connection)
    if connection.scalar(
        text("""
            SELECT EXISTS (
                SELECT 1 FROM ONLY learning.results AS result
                 WHERE result.content ->> 'kind' = 'DECLARE'
                   AND NOT EXISTS (
                       SELECT 1 FROM ONLY learning.horizons AS horizon
                        WHERE horizon.declaration_id = result.id
                   )
            )
        """)
    ):
        raise LearningHorizonIntegrityError(
            "Learning declaration result lacks its horizon registration"
        )
    rows = (
        connection.execute(
            text(
                "SELECT horizon_id, version, declaration_id, horizon_key "
                "FROM ONLY learning.horizons ORDER BY horizon_id, version"
            )
        )
        .mappings()
        .all()
    )
    registered: dict[tuple[str, int], FrozenLearningHorizon] = {}
    for row in rows:
        record = _verify_registered_horizon(connection, cas, row)
        identity = (record.horizon.horizon_id, record.horizon.version)
        if identity in registered:
            raise LearningHorizonIntegrityError(
                f"horizon {identity[0]!r} version {identity[1]} is registered twice"
            )
        registered[identity] = record
    for record in registered.values():
        _verify_horizon_lineage(record, registered)
    return LearningHorizonIntegrity(revision, tuple(registered.values()))


def verify_learning_owner_origins(
    connection: Connection,
    cas: LocalCAS,
    readers: LearningOriginReaders,
    *,
    expected_driver: object | None = None,
    expected_transaction: LearningOwnerTransactionIdentity | None = None,
) -> LearningOwnerOriginIntegrity:
    """Rebind the typed Plan/State/Market refs frozen inside each horizon.

    The audited horizon check already proves the declaration bytes, registry
    identity and predecessor lineage.  This segment then reads the frozen
    ``original_plan_ref``, ``initial_state_ref`` and baseline market ref through
    the original PC&R, Portfolio and Market Owner ports and requires each
    returned origin to carry the same exact ref, Owner role and frozen payload. It is
    read-only, starts no transaction, rebuilds no Owner state and neither
    establishes P3 completion nor enables runtime activation.

    A caller that already captured the raw psycopg reader may bind it through
    ``expected_driver`` and ``expected_transaction``.  The connection must
    expose that exact driver object, and PostgreSQL must report the same
    backend PID, virtual transaction, current role and session role throughout
    the Owner reads.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    transaction_identity = learning_owner_transaction_identity(
        connection, expected_driver=expected_driver
    )
    if expected_transaction is not None and transaction_identity != expected_transaction:
        raise LearningOwnerOriginIntegrityError(
            "Learning Owner recovery transaction differs from the capture transaction"
        )
    horizons = verify_learning_horizons(connection, cas)
    origins = tuple(
        _verify_origin(connection, cas, record, readers) for record in horizons.horizons
    )
    if (
        learning_owner_transaction_identity(connection, expected_driver=expected_driver)
        != transaction_identity
    ):
        raise LearningOwnerOriginIntegrityError("Learning Owner recovery transaction changed")
    return LearningOwnerOriginIntegrity(horizons.revision, origins)


def _monitoring_history_reader(cas: LocalCAS) -> MonitoringHistoryReader:
    from trading_system.de.market.infrastructure import MarketCapability
    from trading_system.portfolio.infrastructure import PortfolioHistoryReader

    return MonitoringHistoryReader(MarketCapability(cas, "TEST"), PortfolioHistoryReader("TEST"))


def verify_monitoring_history(
    connection: Connection,
    cas: LocalCAS,
) -> MonitoringHistoryIntegrity:
    """Rebind every restored Monitoring rule, observation and trigger.

    The caller supplies the exact CAS and a consistent read-only PostgreSQL
    transaction. The check constructs the Market and Portfolio history ports.
    Every registered rule is checked against its frozen
    digest and canonical content. Every observation is replayed through the
    Owner's exact Market/Portfolio history read. Every trigger is then read
    through the same Owner path, which also checks its rule, observation,
    semantic identity, evidence and upstream/downstream references.

    The Monitoring rule/observation contract carries no Owner reference beyond
    the exact Market snapshots and Portfolio state, so no other Owner is read
    for this closure.

    This bounded slice covers the three Monitoring tables only. Main's
    ``workflow.monitoring_*`` tables, their Decision/T02 causal chain, the
    complete Authority directory, a RecoverySet and any P3 completion remain
    explicitly unverified.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    try:
        transaction = learning_owner_transaction_identity(connection)
        driver = connection.connection.driver_connection
    except LearningOwnerOriginIntegrityError as exc:
        raise MonitoringHistoryIntegrityError(
            "Monitoring history transaction is unavailable"
        ) from exc
    history = _monitoring_history_reader(cas)
    revision = _require_supported_revision(
        connection,
        _MONITORING_REVISIONS,
        MonitoringHistoryIntegrityError,
        "Monitoring history",
    )
    _require_monitoring_tables(connection)

    rules: list[str] = []
    for row in (
        connection.execute(
            text(
                "SELECT producer,rule_id,version,content_hash "
                "FROM monitoring.rules ORDER BY producer,rule_id,version"
            )
        )
        .mappings()
        .all()
    ):
        ref = {
            "producer": str(row["producer"]),
            "rule_id": str(row["rule_id"]),
            "version": str(row["version"]),
            "content_hash": str(row["content_hash"]),
        }
        try:
            history.read_rule(connection, ref)
        except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
            raise MonitoringHistoryIntegrityError(
                "restored Monitoring rule failed its exact content check"
            ) from exc
        rules.append(f"{ref['producer']}:{ref['rule_id']}@{ref['version']}#{ref['content_hash']}")

    observations: list[str] = []
    expected_triggers: dict[str, dict[str, Any]] = {}
    for observation_id in (
        connection.execute(text("SELECT id FROM monitoring.observations ORDER BY id"))
        .scalars()
        .all()
    ):
        try:
            expected = history.read_observation_trigger(connection, str(observation_id))
            if expected is not None:
                key, evidence = expected
                if expected_triggers.setdefault(key, evidence) != evidence:
                    raise ValueError("Monitoring observation has conflicting Trigger evidence")
        except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
            raise MonitoringHistoryIntegrityError(
                f"restored Monitoring observation {observation_id!r} has no exact origins"
            ) from exc
        observations.append(str(observation_id))

    triggers: list[VerifiedMonitoringTrigger] = []
    for trigger_id in (
        connection.execute(text("SELECT id FROM monitoring.triggers ORDER BY id")).scalars().all()
    ):
        try:
            body = history.read_in(connection, {"object_id": str(trigger_id), "version": "1"})
            triggers.append(_verified_monitoring_trigger(body))
            if expected_triggers.pop(str(trigger_id), None) != body["evidence"]:
                raise ValueError("Monitoring Trigger does not close a replayed observation")
        except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
            raise MonitoringHistoryIntegrityError(
                f"restored Monitoring trigger {trigger_id!r} has no exact cause"
            ) from exc

    if expected_triggers:
        raise MonitoringHistoryIntegrityError(
            "Monitoring transition is missing its semantic Trigger"
        )
    try:
        final_transaction = learning_owner_transaction_identity(connection, expected_driver=driver)
    except LearningOwnerOriginIntegrityError as exc:
        raise MonitoringHistoryIntegrityError("Monitoring history transaction changed") from exc
    if final_transaction != transaction:
        raise MonitoringHistoryIntegrityError("Monitoring history transaction changed")
    return MonitoringHistoryIntegrity(revision, tuple(rules), tuple(observations), tuple(triggers))


def _monitoring_main_history_reader(cas: LocalCAS) -> MonitoringMainHistoryReader:
    from trading_system.de.verified.infrastructure import VerifiedCapability
    from trading_system.governance.infrastructure import ScopePolicyHistoryReader
    from trading_system.model.infrastructure import GatewayHistoryReader
    from trading_system.platform.secrets import SecretRedactor
    from trading_system.research.infrastructure import ResearchHistoryReader
    from trading_system.thesis.infrastructure import ThesisHistoryReader
    from trading_system.thesis.valuation_store.infrastructure import ValuationHistoryReader

    redactor = SecretRedactor()
    scope = ScopePolicyHistoryReader(cas, "TEST", redactor)
    research = ResearchHistoryReader(
        cas,
        "TEST",
        VerifiedCapability(cas, "TEST"),
        scope,
        GatewayHistoryReader(cas, "TEST", redactor),
        redactor,
    )
    thesis = ThesisHistoryReader(cas, "TEST", research, scope, redactor)
    decisions = DecisionHistoryReader(
        cas,
        "TEST",
        thesis,
        ValuationHistoryReader(thesis, "FINALIZE"),
        scope,
        redactor,
    )
    return MonitoringMainHistoryReader(_monitoring_history_reader(cas), decisions, redactor)


@dataclass(frozen=True)
class _MainChild:
    state: MonitoringChildState
    run_id: str | None
    publication_id: str | None


def verify_monitoring_main_history(
    connection: Connection,
    cas: LocalCAS,
) -> MonitoringMainHistoryIntegrity:
    """Rebind the restored Main inputs, requests and outbox to their exact causes.

    The caller supplies the exact CAS and one read-only repeatable-read
    PostgreSQL transaction. Every Trigger is classified as unconsumed, frozen
    intent only, or actually published. A frozen input must close over its
    original run and request without an outbox row; a published input must also
    close over the exact request, run, attempt, completion and outbox identity.
    A recorded child Decision run is checked against its exact T02 admission;
    a published child additionally reuses the Decision Owner history and its
    outbox. Legitimate unconsumed Triggers and unpublished in-flight Main
    children are retained as states, never repaired, synthesized or replayed.

    This bounded slice covers only the three ``workflow.monitoring_*`` tables
    and the causal chain they reference. The complete Authority directory, a
    RecoverySet, P3 completion and runtime activation remain explicitly
    unverified. The original Decision reader verifies unpublished input bytes
    and their exact binding to the admitted Main route.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    try:
        transaction = learning_owner_transaction_identity(connection)
        driver = connection.connection.driver_connection
    except LearningOwnerOriginIntegrityError as exc:
        raise MonitoringMainHistoryIntegrityError(
            "Main Monitoring history transaction is unavailable"
        ) from exc
    history = _monitoring_main_history_reader(cas)
    revision = _require_supported_revision(
        connection,
        _MONITORING_REVISIONS,
        MonitoringMainHistoryIntegrityError,
        "Main Monitoring history",
    )
    _require_monitoring_main_tables(connection)

    trigger_ids = tuple(
        str(value)
        for value in connection.execute(
            text("SELECT id FROM monitoring.triggers ORDER BY id")
        ).scalars()
    )
    input_ids = {
        str(value)
        for value in connection.execute(
            text("SELECT id FROM workflow.monitoring_inputs ORDER BY id")
        ).scalars()
    }
    request_ids = {
        str(value)
        for value in connection.execute(
            text("SELECT id FROM workflow.monitoring_requests ORDER BY id")
        ).scalars()
    }
    outbox: dict[str, str] = {}
    for row in (
        connection.execute(
            text("SELECT id, trigger_id FROM workflow.monitoring_outbox ORDER BY id")
        )
        .mappings()
        .all()
    ):
        trigger_id = str(row["trigger_id"])
        if trigger_id in outbox:
            raise MonitoringMainHistoryIntegrityError(
                "Main outbox binds one Trigger more than once"
            )
        outbox[trigger_id] = str(row["id"])
    trigger_set = set(trigger_ids)
    if not input_ids <= trigger_set:
        raise MonitoringMainHistoryIntegrityError(
            "Main input does not bind a restored MonitoringTrigger"
        )
    if not request_ids <= input_ids:
        raise MonitoringMainHistoryIntegrityError(
            "Main request does not bind a restored Main input"
        )
    if not set(outbox) <= request_ids:
        raise MonitoringMainHistoryIntegrityError(
            "Main outbox does not bind a restored Main request"
        )

    records: list[VerifiedMonitoringMainRecord] = []
    published_ids: set[str] = set()
    for trigger_id in trigger_ids:
        parent_run = (
            connection.execute(
                text("SELECT * FROM workflow.runs WHERE intake_key=:key"),
                {"key": main_intake(trigger_id, "MAIN")},
            )
            .mappings()
            .one_or_none()
        )
        if trigger_id not in input_ids:
            if parent_run is not None:
                raise MonitoringMainHistoryIntegrityError(
                    f"Main run for unconsumed Trigger {trigger_id!r} has no frozen input"
                )
            if trigger_id in request_ids or trigger_id in outbox:
                raise MonitoringMainHistoryIntegrityError(
                    f"unconsumed Trigger {trigger_id!r} has a Main publication without input"
                )
            records.append(
                VerifiedMonitoringMainRecord(
                    trigger_id=trigger_id,
                    decision_id=None,
                    state="UNCONSUMED",
                    parent_run_id=None,
                    parent_request_id=None,
                    parent_attempt_id=None,
                    parent_completion_id=None,
                    child_state=None,
                    child_run_id=None,
                    child_publication_id=None,
                )
            )
            continue

        try:
            frozen = history.read_frozen(connection, trigger_id)
        except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
            raise MonitoringMainHistoryIntegrityError(
                f"restored Main input {trigger_id!r} has no exact frozen cause"
            ) from exc
        decision_id = _main_decision_id(frozen)
        try:
            run = _verify_main_run(parent_run, frozen, history, trigger_id)
        except MonitoringMainHistoryIntegrityError:
            raise
        except (KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
            raise MonitoringMainHistoryIntegrityError(
                f"Main input {trigger_id!r} has no exact parent run"
            ) from exc
        if trigger_id not in request_ids:
            if trigger_id in outbox:
                raise MonitoringMainHistoryIntegrityError(
                    f"frozen Main input {trigger_id!r} has an outbox row without a request"
                )
            try:
                request_id = _verify_main_request(
                    connection, run, frozen, history, trigger_id, published=False
                )
            except MonitoringMainHistoryIntegrityError:
                raise
            except (KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
                raise MonitoringMainHistoryIntegrityError(
                    f"frozen Main request for {trigger_id!r} is not exact"
                ) from exc
            records.append(
                VerifiedMonitoringMainRecord(
                    trigger_id=trigger_id,
                    decision_id=decision_id,
                    state="FROZEN",
                    parent_run_id=str(run["id"]),
                    parent_request_id=request_id,
                    parent_attempt_id=None,
                    parent_completion_id=None,
                    child_state="NOT_RECORDED",
                    child_run_id=None,
                    child_publication_id=None,
                )
            )
            continue

        try:
            record = history.read_in(connection, trigger_id)
        except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
            raise MonitoringMainHistoryIntegrityError(
                f"restored Main request {trigger_id!r} has no exact causal chain"
            ) from exc
        if str(record["workflow_run_id"]) != str(run["id"]):
            raise MonitoringMainHistoryIntegrityError(
                f"published Main request {trigger_id!r} binds a different run"
            )
        try:
            _verify_main_request(connection, run, frozen, history, trigger_id, published=True)
        except MonitoringMainHistoryIntegrityError:
            raise
        except (KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
            raise MonitoringMainHistoryIntegrityError(
                f"published Main request for {trigger_id!r} is not exact"
            ) from exc
        if outbox.get(trigger_id) != str(record["completion_id"]):
            raise MonitoringMainHistoryIntegrityError(
                f"published Main request {trigger_id!r} binds a different outbox row"
            )
        try:
            child = _verify_main_child(connection, history, trigger_id, record)
        except MonitoringMainHistoryIntegrityError:
            raise
        except (KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
            raise MonitoringMainHistoryIntegrityError(
                f"child Decision history for {trigger_id!r} is not exact"
            ) from exc
        published_ids.add(trigger_id)
        records.append(
            VerifiedMonitoringMainRecord(
                trigger_id=trigger_id,
                decision_id=decision_id,
                state="PUBLISHED",
                parent_run_id=str(record["workflow_run_id"]),
                parent_request_id=str(record["request_id"]),
                parent_attempt_id=str(record["attempt_id"]),
                parent_completion_id=str(record["completion_id"]),
                child_state=child.state,
                child_run_id=child.run_id,
                child_publication_id=child.publication_id,
            )
        )

    _verify_no_orphan_main_runs(connection, input_ids, published_ids)
    expected_children = {
        record.decision_id for record in records if record.child_run_id is not None
    }
    frozen_children = set(
        connection.execute(
            text("""SELECT decision_id FROM decision.snapshots
                WHERE decision_id LIKE 'monitoring-decision:%' ORDER BY decision_id""")
        ).scalars()
    )
    if frozen_children != expected_children:
        raise MonitoringMainHistoryIntegrityError(
            "restored Monitoring Decision snapshots do not match the recorded child runs"
        )
    try:
        final_transaction = learning_owner_transaction_identity(connection, expected_driver=driver)
    except LearningOwnerOriginIntegrityError as exc:
        raise MonitoringMainHistoryIntegrityError(
            "Main Monitoring history transaction changed"
        ) from exc
    if final_transaction != transaction:
        raise MonitoringMainHistoryIntegrityError("Main Monitoring history transaction changed")
    return MonitoringMainHistoryIntegrity(revision, tuple(records))


def _main_mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MonitoringMainHistoryIntegrityError(f"{label} is not a JSON object")
    return value


def _main_decision_id(frozen: Mapping[str, Any]) -> str:
    command = _main_mapping(frozen.get("command"), "frozen Main command")
    decision = _main_mapping(command.get("decision"), "frozen Main Decision")
    decision_id = decision.get("decision_id")
    if not isinstance(decision_id, str) or not decision_id:
        raise MonitoringMainHistoryIntegrityError("frozen Main Decision has no exact decision_id")
    return decision_id


def _verify_main_run(
    run: RowMapping | None,
    frozen: Mapping[str, Any],
    history: MonitoringMainHistoryReader,
    trigger_id: str,
) -> RowMapping:
    if run is None:
        raise MonitoringMainHistoryIntegrityError(
            f"Main input {trigger_id!r} has no exact parent run"
        )
    if run["definition"] != MAIN_DEFINITION:
        raise MonitoringMainHistoryIntegrityError(
            f"Main run for {trigger_id!r} has a different definition"
        )
    specification = _main_mapping(run["specification"], "Main run specification")
    admission = _main_mapping(
        specification.get("admission_specification"),
        "Main run admission specification",
    )
    expected_ref = {"object_id": trigger_id, "version": "1"}
    if (
        specification.get("environment") != "TEST"
        or specification.get("definition") != MAIN_DEFINITION
        or specification.get("inputs") != {"monitoring_ref": expected_ref}
        or admission.get("definition") != MAIN_DEFINITION
    ):
        raise MonitoringMainHistoryIntegrityError(
            f"Main run for {trigger_id!r} does not bind the frozen input route"
        )
    try:
        admitted = history.parse_command(
            dict(_main_mapping(admission.get("inputs"), "Main admitted command"))
        ).model_dump(mode="json")
    except (TypeError, ValueError) as exc:
        raise MonitoringMainHistoryIntegrityError(
            f"Main run for {trigger_id!r} has no exact admitted command"
        ) from exc
    if admitted != frozen["command"]:
        raise MonitoringMainHistoryIntegrityError(
            f"Main run for {trigger_id!r} differs from its frozen input"
        )
    return run


def _verify_main_request(
    connection: Connection,
    run: RowMapping,
    frozen: Mapping[str, Any],
    history: MonitoringMainHistoryReader,
    trigger_id: str,
    *,
    published: bool,
) -> str:
    rows = (
        connection.execute(
            text("SELECT * FROM workflow.requests WHERE run_id=:id"),
            {"id": str(run["id"])},
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        raise MonitoringMainHistoryIntegrityError(
            f"Main run for {trigger_id!r} does not have exactly one request"
        )
    request = rows[0]
    if request["run_id"] != run["id"] or request["operation"] != MAIN_OPERATION:
        raise MonitoringMainHistoryIntegrityError(
            f"Main request for {trigger_id!r} has a different run or operation"
        )
    specification = _main_mapping(request["specification"], "Main request specification")
    if specification != run["specification"]:
        raise MonitoringMainHistoryIntegrityError(
            f"Main request for {trigger_id!r} differs from its admitted run"
        )
    if specification.get("definition") != MAIN_DEFINITION:
        raise MonitoringMainHistoryIntegrityError(
            f"Main request for {trigger_id!r} has a different definition"
        )
    admission = _main_mapping(
        specification.get("admission_specification"),
        "Main request admission specification",
    )
    try:
        admitted = history.parse_command(
            dict(_main_mapping(admission.get("inputs"), "Main admitted command"))
        ).model_dump(mode="json")
    except (TypeError, ValueError) as exc:
        raise MonitoringMainHistoryIntegrityError(
            f"Main request for {trigger_id!r} has no exact admitted command"
        ) from exc
    if admitted != frozen["command"]:
        raise MonitoringMainHistoryIntegrityError(
            f"Main request for {trigger_id!r} differs from its frozen input"
        )
    _verify_t02_result(request, trigger_id if published else None, "Main Monitoring")
    if not published:
        claimed = connection.scalar(
            text(
                """SELECT EXISTS (SELECT 1 FROM workflow.monitoring_outbox
        WHERE id=:id)"""
            ),
            {"id": str(request["completion_id"])},
        )
        if claimed is not False:
            raise MonitoringMainHistoryIntegrityError(
                f"frozen Main request for {trigger_id!r} already has an outbox row"
            )
    return str(request["id"])


def _verify_t02_result(
    request: RowMapping,
    publication_id: str | None,
    subject: str,
    *,
    error: type[ValueError] = MonitoringMainHistoryIntegrityError,
) -> None:
    result_ref = request["result_ref"]
    if request["state"] == "SUCCEEDED":
        if publication_id is None or result_ref != publication_id:
            raise error(f"succeeded {subject} request has no matching publication result")
    elif result_ref is not None:
        raise error(f"incomplete {subject} request has a canonical result reference")
    elif publication_id is not None and request["state"] != "RUNNING":
        raise error(f"published {subject} request has an invalid unconfirmed T02 state")


def _verify_main_child(
    connection: Connection,
    history: MonitoringMainHistoryReader,
    trigger_id: str,
    record: Mapping[str, Any],
) -> _MainChild:
    decision_id = _main_decision_id(record)
    child_run = (
        connection.execute(
            text("SELECT * FROM workflow.runs WHERE intake_key=:key"),
            {"key": main_intake(trigger_id, "DECISION")},
        )
        .mappings()
        .one_or_none()
    )
    if child_run is None:
        published = connection.scalar(
            text("SELECT EXISTS (SELECT 1 FROM decision.results WHERE id=:id)"),
            {"id": decision_id},
        )
        if published is not False:
            raise MonitoringMainHistoryIntegrityError(
                f"published child Decision {decision_id!r} has no recorded T02 run"
            )
        return _MainChild("NOT_RECORDED", None, None)

    try:
        expected = history.child_inputs(connection, trigger_id)
    except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision run for {trigger_id!r} has no exact Main route"
        ) from exc
    if child_run["definition"] != DECISION_DEFINITION:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision run for {trigger_id!r} has a different definition"
        )
    run_specification = _main_mapping(
        child_run["specification"], "child Decision run specification"
    )
    run_admission = _main_mapping(
        run_specification.get("admission_specification"),
        "child Decision run admission specification",
    )
    if (
        run_specification.get("environment") != "TEST"
        or run_specification.get("definition") != DECISION_DEFINITION
        or run_admission.get("inputs") != expected
    ):
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision run for {trigger_id!r} does not bind the Main route"
        )
    requests = (
        connection.execute(
            text("SELECT * FROM workflow.requests WHERE run_id=:id"),
            {"id": str(child_run["id"])},
        )
        .mappings()
        .all()
    )
    if len(requests) != 1:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision run for {trigger_id!r} does not have exactly one request"
        )
    request = requests[0]
    if request["run_id"] != child_run["id"] or request["operation"] != MAIN_CHILD_OPERATION:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision request for {trigger_id!r} has a different run or operation"
        )
    request_specification = _main_mapping(
        request["specification"], "child Decision request specification"
    )
    if request_specification != run_specification:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision request for {trigger_id!r} differs from its admitted run"
        )
    if request_specification.get("definition") != DECISION_DEFINITION:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision request for {trigger_id!r} has a different definition"
        )
    request_admission = _main_mapping(
        request_specification.get("admission_specification"),
        "child Decision request admission specification",
    )
    if request_admission.get("inputs") != expected:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision request for {trigger_id!r} differs from the Main route"
        )
    inputs = _main_mapping(request_specification.get("inputs"), "child Decision inputs")
    snapshot_ref = _main_mapping(
        inputs.get("input_snapshot_ref"), "child Decision snapshot reference"
    )
    snapshot_id = snapshot_ref.get("object_id")
    if (
        set(snapshot_ref) != {"object_id", "version"}
        or not isinstance(snapshot_id, str)
        or not snapshot_id
        or snapshot_ref["version"] != "1"
    ):
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision request for {trigger_id!r} has no exact snapshot reference"
        )

    try:
        decisions = cast(DecisionHistoryReader, history.decisions)
        frozen = decisions.read_frozen_input(connection, dict(snapshot_ref))
        if frozen["command"] != expected["decision"]:
            raise IntegrityError("Frozen Decision command differs from the Main route")
    except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError, OSError) as exc:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision run for {trigger_id!r} has no exact frozen snapshot bytes"
        ) from exc

    result = (
        connection.execute(text("SELECT * FROM decision.results WHERE id=:id"), {"id": decision_id})
        .mappings()
        .one_or_none()
    )
    _verify_t02_result(request, decision_id if result is not None else None, "child Decision")
    if result is None:
        snapshot = (
            connection.execute(
                text("SELECT * FROM decision.snapshots WHERE decision_id=:id"),
                {"id": decision_id},
            )
            .mappings()
            .one_or_none()
        )
        if snapshot is None or str(snapshot["id"]) != snapshot_id:
            raise MonitoringMainHistoryIntegrityError(
                f"child Decision run for {trigger_id!r} has no exact frozen snapshot"
            )
        for table in ("decision.publications", "decision.outbox"):
            exists = connection.scalar(
                text(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE decision_id=:id)"),
                {"id": decision_id},
            )
            if exists is not False:
                raise MonitoringMainHistoryIntegrityError(
                    f"unpublished child Decision {decision_id!r} has a {table} row"
                )
        return _MainChild("FROZEN", str(child_run["id"]), None)

    try:
        published = history.decision_in(connection, trigger_id)
    except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
        raise MonitoringMainHistoryIntegrityError(
            f"child Decision {decision_id!r} does not belong to its T02 run"
        ) from exc
    if str(published["workflow_run_id"]) != str(child_run["id"]) or str(
        published["request_id"]
    ) != str(request["id"]):
        raise MonitoringMainHistoryIntegrityError(
            f"published child Decision {decision_id!r} binds a different run or request"
        )
    publication = (
        connection.execute(
            text("SELECT * FROM decision.publications WHERE decision_id=:id"),
            {"id": decision_id},
        )
        .mappings()
        .one_or_none()
    )
    outbox = (
        connection.execute(
            text("SELECT * FROM decision.outbox WHERE decision_id=:id"),
            {"id": decision_id},
        )
        .mappings()
        .one_or_none()
    )
    if publication is None or outbox is None or str(outbox["id"]) != str(publication["id"]):
        raise MonitoringMainHistoryIntegrityError(
            f"published child Decision {decision_id!r} has no exact outbox ownership"
        )
    if (
        result["completion_id"] != request["completion_id"]
        or publication["completion_id"] != request["completion_id"]
    ):
        raise MonitoringMainHistoryIntegrityError(
            f"published child Decision {decision_id!r} binds a different T02 completion"
        )
    if str(publication["attempt_id"]) != str(published["attempt_id"]):
        raise MonitoringMainHistoryIntegrityError(
            f"published child Decision {decision_id!r} binds a different attempt"
        )
    attempt = (
        connection.execute(
            text("SELECT * FROM workflow.attempts WHERE id=:id"),
            {"id": str(published["attempt_id"])},
        )
        .mappings()
        .one_or_none()
    )
    if attempt is None or str(attempt["request_id"]) != str(request["id"]):
        raise MonitoringMainHistoryIntegrityError(
            f"published child Decision {decision_id!r} has no exact attempt ownership"
        )
    return _MainChild("PUBLISHED", str(child_run["id"]), str(publication["id"]))


def _verify_no_orphan_main_runs(
    connection: Connection,
    input_ids: set[str],
    published_ids: set[str],
) -> None:
    rows = (
        connection.execute(
            text(
                """SELECT id, intake_key FROM workflow.runs
        WHERE intake_key LIKE 'monitoring:%' ORDER BY id"""
            )
        )
        .mappings()
        .all()
    )
    for row in rows:
        key = str(row["intake_key"])
        body = key.removeprefix("monitoring:")
        identity, separator, stage = body.rpartition(":")
        if not separator or not identity or stage not in {"MAIN", "DECISION"}:
            raise MonitoringMainHistoryIntegrityError(
                f"Monitoring run {row['id']!r} has no exact causal intake key"
            )
        if stage == "MAIN" and identity not in input_ids:
            raise MonitoringMainHistoryIntegrityError(
                f"Main run for unconsumed Trigger {identity!r} has no frozen input"
            )
        if stage == "DECISION" and identity not in published_ids:
            raise MonitoringMainHistoryIntegrityError(
                f"child Decision run for unpublished Trigger {identity!r} has no Main cause"
            )


def learning_owner_transaction_identity(
    connection: Connection,
    *,
    expected_driver: object | None = None,
) -> LearningOwnerTransactionIdentity:
    """Return the active read-only transaction identity from PostgreSQL itself.

    ``expected_driver`` is the exact psycopg connection used by the caller for
    the archive and SQL closure. The SQLAlchemy connection must resolve to that
    same live driver object; a second session, a different driver or a replaced
    connection is rejected before any Owner record is read.
    """
    if connection.closed or connection.invalidated or not connection.in_transaction():
        raise LearningOwnerOriginIntegrityError(
            "Learning Owner recovery requires a live connection"
        )
    if (connection.dialect.name, connection.dialect.driver) != ("postgresql", "psycopg"):
        raise LearningOwnerOriginIntegrityError(
            "Learning Owner recovery requires the psycopg SQLAlchemy driver"
        )
    driver = connection.connection.driver_connection
    if driver is None or driver.autocommit is not False:
        raise LearningOwnerOriginIntegrityError(
            "Learning Owner recovery requires a non-autocommit driver"
        )
    if expected_driver is not None and driver is not expected_driver:
        raise LearningOwnerOriginIntegrityError(
            "Learning Owner recovery SQLAlchemy driver differs from the capture driver"
        )
    if driver.info.transaction_status != TransactionStatus.INTRANS:
        raise LearningOwnerOriginIntegrityError(
            "Learning Owner recovery requires an active psycopg transaction"
        )
    _require_read_only_snapshot(connection, LearningOwnerOriginIntegrityError, "Learning origins")
    key = connection.scalar(
        text("""
        SELECT pid::text || ':' || virtualtransaction FROM pg_catalog.pg_locks
        WHERE pid = pg_catalog.pg_backend_pid()
          AND locktype = 'virtualxid' AND mode = 'ExclusiveLock' AND granted
          AND virtualxid = virtualtransaction
    """)
    )
    current_role = connection.scalar(text("SELECT current_user"))
    session_role = connection.scalar(text("SELECT session_user"))
    if (
        not isinstance(key, str)
        or not key
        or not isinstance(current_role, str)
        or not current_role
        or not isinstance(session_role, str)
        or not session_role
    ):
        raise LearningOwnerOriginIntegrityError(
            "Learning Owner recovery transaction is unavailable"
        )
    backend_text, separator, virtual_transaction = key.partition(":")
    if not separator or not backend_text.isdecimal() or not virtual_transaction:
        raise LearningOwnerOriginIntegrityError(
            "Learning Owner recovery transaction identity is malformed"
        )
    return LearningOwnerTransactionIdentity(
        backend_pid=int(backend_text),
        virtual_transaction=virtual_transaction,
        current_role=current_role,
        session_role=session_role,
    )


def verify_schedule_event_sequence(connection: Connection) -> ScheduleEventSequence:
    """Prove the restored 0026 schedule event identity can allocate a safe next ID.

    The caller must drain Scheduler activity and hold a consistent read-only
    snapshot. This check neither calls nextval nor writes Scheduler/Owner state.
    """
    _require_read_only_snapshot(connection, ScheduleEventSequenceError, "Schedule event sequence")
    revision = _require_supported_revision(
        connection,
        frozenset({SCHEDULE_EVENTS_REVISION}),
        ScheduleEventSequenceError,
        "Schedule event sequence",
    )
    _require_schedule_table(connection)
    _require_schedule_identity(connection)
    last_value, is_called = _schedule_sequence_state(connection)
    next_event_id = last_value + 1 if is_called else last_value
    if next_event_id > _BIGINT_MAX:
        raise ScheduleEventSequenceError("next schedule event ID exceeds the bigint maximum")
    max_event_id = _schedule_max_event_id(connection)
    if max_event_id is not None and next_event_id <= max_event_id:
        raise ScheduleEventSequenceError(
            f"next schedule event ID {next_event_id} does not exceed {max_event_id}"
        )
    return ScheduleEventSequence(revision, last_value, is_called, max_event_id, next_event_id)


def verify_schedule_definitions(connection: Connection) -> FrozenScheduleDefinitions:
    """Enumerate every restored schedule version through the Scheduler Owner.

    The caller must hold a consistent read-only snapshot. The result is evidence
    for source/target comparison only: it starts no tick, writes no Scheduler
    state, and does not establish P3 acceptance. An empty definition table is
    reported explicitly instead of being treated as verified.
    """
    _require_read_only_snapshot(
        connection, ScheduleDefinitionIntegrityError, "Schedule definitions"
    )
    revision = _require_supported_revision(
        connection,
        frozenset({SCHEDULE_EVENTS_REVISION}),
        ScheduleDefinitionIntegrityError,
        "Schedule definitions",
    )
    _require_schedule_definitions_table(connection)
    schedule_ids = tuple(
        connection.execute(
            text(
                'SELECT DISTINCT schedule_id COLLATE pg_catalog."C" AS schedule_id '
                "FROM workflow.schedule_definitions "
                "ORDER BY schedule_id"
            )
        ).scalars()
    )
    seen: set[str] = set()
    records: list[FrozenScheduleDefinition] = []
    for schedule_id in schedule_ids:
        if not isinstance(schedule_id, str) or not schedule_id:
            raise ScheduleDefinitionIntegrityError("schedule_id is not a non-empty string")
        if schedule_id in seen:
            raise ScheduleDefinitionIntegrityError(f"schedule {schedule_id!r} is enumerated twice")
        seen.add(schedule_id)
        try:
            saved = ScheduleStore.definitions(connection, schedule_id)
        except (TypeError, ValueError) as exc:
            raise ScheduleDefinitionIntegrityError(
                f"schedule {schedule_id!r} failed the Scheduler Owner integrity read"
            ) from exc
        if not saved:
            raise ScheduleDefinitionIntegrityError(
                f"schedule {schedule_id!r} was enumerated but has no definition"
            )
        versions: set[int] = set()
        for definition, registered_at in saved:
            if definition.schedule_id != schedule_id:
                raise ScheduleDefinitionIntegrityError(
                    f"schedule {schedule_id!r} returned a different schedule ID"
                )
            if definition.version in versions:
                raise ScheduleDefinitionIntegrityError(
                    f"schedule {schedule_id!r} version {definition.version} is duplicated"
                )
            versions.add(definition.version)
            records.append(
                FrozenScheduleDefinition(
                    schedule_id=definition.schedule_id,
                    version=definition.version,
                    content_hash=definition.content_hash(),
                    registered_at=registered_at,
                )
            )
    return FrozenScheduleDefinitions(revision, tuple(records))


def _require_read_only_snapshot(
    connection: Connection, error: type[ValueError], subject: str
) -> None:
    if connection.dialect.name != "postgresql" or not connection.in_transaction():
        raise error("An active PostgreSQL transaction is required")
    driver = connection.connection.driver_connection
    if driver is None or driver.autocommit is not False:
        raise error("A non-autocommit PostgreSQL connection is required")
    if connection.scalar(text("SELECT current_setting('transaction_read_only')")) != "on":
        raise error("A read-only PostgreSQL transaction is required")
    if connection.scalar(text("SELECT current_setting('transaction_isolation')")) not in {
        "repeatable read",
        "serializable",
    }:
        raise error(f"{subject} requires a consistent DB snapshot")


def _require_known_revision(connection: Connection) -> str:
    return _require_supported_revision(
        connection,
        _LEARNING_INPUT_REVISIONS,
        LearningInputIntegrityError,
        "Learning input integrity",
    )


def _require_supported_revision(
    connection: Connection,
    supported: frozenset[str],
    error: type[ValueError],
    subject: str,
) -> str:
    revisions = tuple(
        connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars()
    )
    revision = revisions[0] if len(revisions) == 1 else None
    if not isinstance(revision, str) or revision not in supported:
        raise error(f"{subject} requires exactly one supported revision; observed {revisions!r}")
    return revision


def _require_inputs_schema(connection: Connection) -> None:
    present = connection.scalar(text("SELECT to_regclass('learning.inputs') IS NOT NULL"))
    if present is not True:
        raise LearningInputIntegrityError("learning.inputs schema is absent")


def _require_learning_publication_relations(connection: Connection) -> None:
    _require_publication_tables(
        connection, "learning", ["inputs", "results", "publications", "outbox", "horizons"]
    )
    _require_publication_tables(connection, "workflow", ["requests", "runs", "attempts"])


def _require_publication_tables(connection: Connection, schema: str, names: list[str]) -> None:
    rows = (
        connection.execute(
            text(
                """
                SELECT c.relname AS relation, c.relkind, c.relrowsecurity,
                       c.relforcerowsecurity,
                       EXISTS (SELECT 1 FROM pg_catalog.pg_inherits AS child
                               WHERE child.inhparent = c.oid) AS has_children
                FROM pg_catalog.pg_class AS c
                JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = :schema AND c.relname = ANY(:names)
                ORDER BY c.relname
                """
            ),
            {"schema": schema, "names": names},
        )
        .mappings()
        .all()
    )
    relations = {str(row["relation"]): row for row in rows}
    for name in names:
        row = relations.get(name)
        relation = f"{schema}.{name}"
        if row is None:
            raise LearningPublicationIntegrityError(f"{relation} is absent")
        if row["relkind"] != "r":
            raise LearningPublicationIntegrityError(f"{relation} is not an ordinary table")
        if row["has_children"] is not False:
            raise LearningPublicationIntegrityError(f"{relation} has inheritance children")
        if row["relrowsecurity"] is not False or row["relforcerowsecurity"] is not False:
            raise LearningPublicationIntegrityError(f"{relation} may be filtered by row security")


def _require_horizon_relations(connection: Connection) -> None:
    rows = (
        connection.execute(
            text(
                """
                SELECT c.relname AS relation, c.relkind, c.relrowsecurity,
                       c.relforcerowsecurity,
                       EXISTS (SELECT 1 FROM pg_catalog.pg_inherits AS child
                               WHERE child.inhparent = c.oid) AS has_children
                FROM pg_catalog.pg_class AS c
                JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'learning'
                  AND c.relname IN ('horizons','results')
                ORDER BY c.relname
                """
            )
        )
        .mappings()
        .all()
    )
    relations = {str(row["relation"]): row for row in rows}
    for name in ("horizons", "results"):
        row = relations.get(name)
        if row is None:
            raise LearningHorizonIntegrityError(f"learning.{name} is absent")
        if row["relkind"] != "r":
            raise LearningHorizonIntegrityError(f"learning.{name} is not an ordinary table")
        if row["has_children"] is not False:
            raise LearningHorizonIntegrityError(f"learning.{name} has inheritance children")
        if row["relrowsecurity"] is not False or row["relforcerowsecurity"] is not False:
            raise LearningHorizonIntegrityError(f"learning.{name} may be filtered by row security")


def _verify_registered_horizon(
    connection: Connection, cas: LocalCAS, row: RowMapping
) -> FrozenLearningHorizon:
    horizon_id = row["horizon_id"]
    version = row["version"]
    declaration_id = row["declaration_id"]
    key = row["horizon_key"]
    if not isinstance(horizon_id, str) or not horizon_id:
        raise LearningHorizonIntegrityError("registered horizon_id is not a non-empty string")
    if type(version) is not int or version < 1:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} has an unsupported registered version"
        )
    if not isinstance(declaration_id, str) or not declaration_id:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} has no declaration ID"
        )
    if not isinstance(key, str) or _CONTENT_KEY.fullmatch(key) is None:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} is not registered to a CAS key"
        )
    results = (
        connection.execute(
            text(
                "SELECT content, content_hash, generated_at FROM ONLY learning.results WHERE id=:id"
            ),
            {"id": declaration_id},
        )
        .mappings()
        .all()
    )
    if len(results) != 1:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} has no exact declaration result"
        )
    result = results[0]
    content = result["content"]
    if not isinstance(content, dict):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} declaration content is not an object"
        )
    if result["content_hash"] != hashlib.sha256(encoded(content)).hexdigest():
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} declaration hash does not bind content"
        )
    body = content.get("body")
    if content.get("kind") != "DECLARE" or not isinstance(body, dict):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} result is not a DECLARE body"
        )
    if content.get("result_ref") != {"object_id": declaration_id, "version": "1"}:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} result identity differs from the registry"
        )
    if body.get("horizon_key") != key:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} result does not bind the registered key"
        )
    declaration = body.get("declaration")
    if not isinstance(declaration, dict) or declaration.get("kind") != "T22_HORIZON_ARTIFACT":
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} result has no frozen receipt"
        )
    declared = declaration.get("horizon")
    if (
        not isinstance(declared, dict)
        or declared.get("horizon_id") != horizon_id
        or declared.get("version") != version
    ):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} registry differs from the declaration"
        )
    try:
        raw = cas.read(key)
    except FileNotFoundError:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} artifact bytes are absent"
        ) from None
    except IntegrityError:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} artifact failed CAS integrity"
        ) from None
    except OSError:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} artifact bytes are unreadable"
        ) from None
    except ValueError:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} artifact key was refused"
        ) from None
    try:
        receipt, horizon = decode_horizon_bytes(raw)
    except KeyError, TypeError, ValueError:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} artifact is not a valid declaration"
        ) from None
    if raw != encoded(receipt):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} bytes are not the canonical artifact"
        )
    if receipt != declaration:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} artifact differs from the receipt"
        )
    context_fields = {"original_plan", "initial_state", "baseline_market"}
    if (
        receipt.keys() != context_fields | {"kind", "declared_at", "horizon", "timestamp_assurance"}
        or receipt["timestamp_assurance"] != "LOCAL_TEST_CLOCK_ONLY"
        or any(not isinstance(receipt[field], dict) for field in context_fields)
    ):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} has an invalid Owner artifact envelope"
        )
    if horizon.model_dump(mode="json") != declared:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} declaration DTO differs from the artifact"
        )
    if horizon.horizon_id != horizon_id or horizon.version != version:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} artifact identity differs from the registry"
        )
    generated_text = content.get("generated_at")
    if not isinstance(generated_text, str):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} timestamps are not Owner timestamps"
        )
    try:
        declared_at = instant(receipt["declared_at"])
        generated_at = instant(generated_text)
    except TypeError, ValueError:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} timestamps are not Owner timestamps"
        ) from None
    if receipt["declared_at"] != content.get("frozen_at"):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} declaration time differs from the freeze"
        )
    if (
        generated_at != result["generated_at"]
        or not declared_at <= generated_at <= horizon.start_at
    ):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon_id!r} version {version} generation time is inconsistent"
        )
    return FrozenLearningHorizon(
        horizon=horizon,
        horizon_key=key,
        declaration_id=declaration_id,
        declared_at=declared_at,
        generated_at=generated_at,
    )


def _verify_horizon_lineage(
    record: FrozenLearningHorizon,
    registered: Mapping[tuple[str, int], FrozenLearningHorizon],
) -> None:
    horizon = record.horizon
    if horizon.version == 1:
        if horizon.supersedes_key is not None:
            raise LearningHorizonIntegrityError(
                f"horizon {horizon.horizon_id!r} version 1 declares a predecessor"
            )
        return
    if not horizon.supersedes_key:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon.horizon_id!r} version {horizon.version} has no predecessor key"
        )
    previous = registered.get((horizon.horizon_id, horizon.version - 1))
    if previous is None:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon.horizon_id!r} version {horizon.version} has no registered prior"
        )
    if horizon.supersedes_key != previous.horizon_key:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon.horizon_id!r} version {horizon.version} "
            "does not supersede the registered prior bytes"
        )
    if (
        horizon.initial_state_ref != previous.horizon.initial_state_ref
        or horizon.original_plan_ref != previous.horizon.original_plan_ref
    ):
        raise LearningHorizonIntegrityError(
            f"horizon {horizon.horizon_id!r} version {horizon.version} "
            "changed the preserved state/plan identity"
        )
    if record.declared_at < previous.generated_at:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon.horizon_id!r} version {horizon.version} "
            "predates its predecessor generation"
        )
    if record.generated_at > previous.horizon.start_at:
        raise LearningHorizonIntegrityError(
            f"horizon {horizon.horizon_id!r} version {horizon.version} "
            "was declared or generated after the predecessor started"
        )


def _verify_origin(
    connection: Connection,
    cas: LocalCAS,
    record: FrozenLearningHorizon,
    readers: LearningOriginReaders,
) -> VerifiedLearningOrigin:
    horizon = record.horizon
    subject = f"horizon {horizon.horizon_id!r} version {horizon.version}"
    try:
        receipt: Any = json.loads(cas.read(record.horizon_key))
    except (OSError, IntegrityError, ValueError) as exc:
        raise LearningOwnerOriginIntegrityError(f"{subject} origin bytes are not readable") from exc
    if not isinstance(receipt, dict):
        raise LearningOwnerOriginIntegrityError(f"{subject} origin is not a JSON object")
    original_plan = receipt.get("original_plan")
    initial_state = receipt.get("initial_state")
    baseline_market = receipt.get("baseline_market")
    if not isinstance(original_plan, dict):
        raise LearningOwnerOriginIntegrityError(f"{subject} original_plan is not an object")
    if not isinstance(initial_state, dict):
        raise LearningOwnerOriginIntegrityError(f"{subject} initial_state is not an object")
    if not isinstance(baseline_market, dict):
        raise LearningOwnerOriginIntegrityError(f"{subject} baseline_market is not an object")

    plan_ref = _exact_ref(original_plan.get("plan_ref"), AssessmentRef, "Plan", subject)
    state_ref = _exact_ref(original_plan.get("state_ref"), PortfolioStateRef, "State", subject)
    market_ref = _exact_ref(original_plan.get("market_ref"), ExactRef, "Market", subject)
    plan_json = plan_ref.model_dump(mode="json")
    state_json = state_ref.model_dump(mode="json")
    market_json = market_ref.model_dump(mode="json")
    if plan_ref != horizon.original_plan_ref:
        raise LearningOwnerOriginIntegrityError(
            f"{subject} original Plan reference differs from the registered horizon"
        )
    if state_ref != horizon.initial_state_ref:
        raise LearningOwnerOriginIntegrityError(
            f"{subject} initial State reference differs from the registered horizon"
        )
    if initial_state.get("state_ref") != state_json:
        raise LearningOwnerOriginIntegrityError(
            f"{subject} initial State volume does not bind the exact State reference"
        )
    if baseline_market.get("snapshot_ref") != market_json:
        raise LearningOwnerOriginIntegrityError(
            f"{subject} baseline Market does not bind the exact Market reference"
        )

    try:
        plan = readers.plans.read(connection, plan_json)
    except (KeyError, TypeError, ValueError, OSError, SQLAlchemyError) as exc:
        raise LearningOwnerOriginIntegrityError(
            f"{subject} has no exact Owner Plan origin"
        ) from exc
    try:
        state = readers.states.read(connection, state_json)
    except (KeyError, TypeError, ValueError, OSError, SQLAlchemyError) as exc:
        raise LearningOwnerOriginIntegrityError(
            f"{subject} has no exact Owner State origin"
        ) from exc
    try:
        market = readers.markets.read_snapshot(connection, market_json)
    except (KeyError, TypeError, ValueError, OSError, SQLAlchemyError) as exc:
        raise LearningOwnerOriginIntegrityError(
            f"{subject} has no exact Owner Market origin"
        ) from exc

    if plan.get("owner") != "pcr" or plan.get("applicability") != "SYNTHETIC_TEST_ONLY":
        raise LearningOwnerOriginIntegrityError(
            f"{subject} Owner Plan origin is not a synthetic PC&R record"
        )
    if (
        plan.get("plan_ref") != plan_json
        or plan.get("state_ref") != state_json
        or plan.get("market_ref") != market_json
    ):
        raise LearningOwnerOriginIntegrityError(
            f"{subject} Owner Plan origin does not bind the exact Plan/State/Market refs"
        )
    if (
        state.get("state_ref") != state_json
        or state.get("portfolio_run_id") != state_ref.object_id
        or state.get("owner") != "PORTFOLIO"
        or state.get("environment") != "TEST"
        or state.get("portfolio_mode") != "SHADOW"
    ):
        raise LearningOwnerOriginIntegrityError(
            f"{subject} Owner State origin is not the exact SHADOW TEST accounting state"
        )
    snapshot = market.get("snapshot")
    if market.get("snapshot_ref") != market_json or not isinstance(snapshot, dict):
        raise LearningOwnerOriginIntegrityError(
            f"{subject} Owner Market origin does not bind the exact snapshot reference"
        )
    if snapshot.get("owner") != "de" or snapshot.get("contract_version") != "de.market-snapshot@1":
        raise LearningOwnerOriginIntegrityError(
            f"{subject} Owner Market origin is not a D&E market snapshot"
        )
    for label, observed, frozen in (
        ("Plan", plan, original_plan),
        ("State", state, initial_state),
        ("Market", market, baseline_market),
    ):
        if encoded(observed) != encoded(frozen):
            raise LearningOwnerOriginIntegrityError(
                f"{subject} Owner {label} content differs from frozen horizon inputs"
            )
    return VerifiedLearningOrigin(
        horizon_key=record.horizon_key,
        plan_ref=f"{plan_ref.object_id}@{plan_ref.version}",
        state_ref=f"{state_ref.object_id}@{state_ref.version}",
        market_ref=f"{market_ref.object_id}@{market_ref.version}",
    )


def _exact_ref[Ref: BaseModel](value: object, model: type[Ref], label: str, subject: str) -> Ref:
    if not isinstance(value, dict):
        raise LearningOwnerOriginIntegrityError(
            f"{subject} {label} reference is not an exact object"
        )
    try:
        return model.model_validate(value)
    except (TypeError, ValueError) as exc:
        raise LearningOwnerOriginIntegrityError(
            f"{subject} {label} reference is not an exact Owner reference"
        ) from exc


def _verify_row(cas: LocalCAS, input_id: str, key: object, expected: object) -> InputFailure | None:
    if not isinstance(expected, str) or _DIGEST.fullmatch(expected) is None:
        return InputFailure(input_id, "MALFORMED_HASH", "content_hash is not a lowercase SHA-256")
    if not isinstance(key, str):
        return InputFailure(input_id, "MALFORMED_KEY", "content_key is not a string")
    match = _CONTENT_KEY.fullmatch(key)
    if match is None or match.group(1) != expected[:2] or match.group(2) != expected:
        return InputFailure(
            input_id, "MALFORMED_KEY", "content_key does not bind the same-row SHA-256"
        )
    try:
        raw = cas.read(key)
    except FileNotFoundError:
        return InputFailure(input_id, "MISSING_BYTES", "CAS object is absent")
    except IntegrityError:
        return InputFailure(input_id, "DAMAGED_BYTES", "CAS integrity verification failed")
    except OSError:
        return InputFailure(input_id, "UNREADABLE_BYTES", "CAS object could not be read")
    except ValueError:
        return InputFailure(input_id, "MALFORMED_KEY", "CAS rejected the frozen key")
    if hashlib.sha256(raw).hexdigest() != expected:
        return InputFailure(input_id, "HASH_MISMATCH", "CAS bytes differ from content_hash")
    return None


def _require_monitoring_tables(connection: Connection) -> None:
    for table in ("monitoring.rules", "monitoring.observations", "monitoring.triggers"):
        ordinary = connection.scalar(
            text("""
                SELECT c.relkind = 'r' AND NOT c.relrowsecurity AND NOT c.relforcerowsecurity
                    AND NOT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_inherits AS child WHERE child.inhparent=c.oid
                    )
                FROM pg_catalog.pg_class AS c WHERE c.oid=pg_catalog.to_regclass(:relation)
            """),
            {"relation": table},
        )
        if ordinary is not True:
            raise MonitoringHistoryIntegrityError(
                f"{table} must be an ordinary table without row security or inheritance children"
            )


def _require_monitoring_main_tables(connection: Connection) -> None:
    for table in (
        "monitoring.triggers",
        "workflow.monitoring_inputs",
        "workflow.monitoring_requests",
        "workflow.monitoring_outbox",
        "workflow.runs",
        "workflow.requests",
        "workflow.attempts",
        "decision.snapshots",
        "decision.results",
        "decision.publications",
        "decision.outbox",
    ):
        ordinary = connection.scalar(
            text("""
                SELECT c.relkind = 'r' AND NOT c.relrowsecurity AND NOT c.relforcerowsecurity
                    AND NOT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_inherits AS child WHERE child.inhparent=c.oid
                    )
                FROM pg_catalog.pg_class AS c WHERE c.oid=pg_catalog.to_regclass(:relation)
            """),
            {"relation": table},
        )
        if ordinary is not True:
            raise MonitoringMainHistoryIntegrityError(
                f"{table} must be an ordinary table without row security or inheritance children"
            )


def _verified_monitoring_trigger(body: Mapping[str, Any]) -> VerifiedMonitoringTrigger:
    if set(body) != {
        "owner",
        "contract_version",
        "trigger_ref",
        "rule_ref",
        "route_hint",
        "observation_id",
        "evidence",
        "published_at",
        "expires_at",
    } or (body["owner"], body["contract_version"], body["route_hint"]) != (
        "monitoring",
        "monitoring.trigger@1",
        None,
    ):
        raise ValueError("Monitoring Trigger authority envelope differs from the Owner contract")
    if datetime.fromisoformat(body["published_at"]) >= datetime.fromisoformat(body["expires_at"]):
        raise ValueError("Monitoring Trigger publication was outside its rule lifetime")
    trigger_ref = body.get("trigger_ref")
    rule_ref = body.get("rule_ref")
    evidence = body.get("evidence")
    observation_id = body.get("observation_id")
    if not isinstance(trigger_ref, dict) or not isinstance(rule_ref, dict):
        raise ValueError("Monitoring trigger references are not exact objects")
    if not isinstance(evidence, dict) or not isinstance(observation_id, str):
        raise ValueError("Monitoring trigger evidence is not a closed record")
    return VerifiedMonitoringTrigger(
        trigger_ref=_exact_monitoring_ref(trigger_ref, "trigger"),
        observation_id=observation_id,
        rule_ref=_monitoring_rule_ref(rule_ref),
        previous_market_ref=_monitoring_market_ref(evidence.get("previous")),
        current_market_ref=_monitoring_market_ref(evidence.get("current")),
        state_ref=_monitoring_state_ref(evidence.get("state")),
        content_sha256=canonical_digest(body),
    )


def _exact_monitoring_ref(value: Mapping[str, Any], label: str) -> str:
    object_id = value.get("object_id")
    version = value.get("version")
    if (
        not isinstance(object_id, str)
        or not object_id
        or isinstance(version, bool)
        or not isinstance(version, (str, int))
        or version == ""
    ):
        raise ValueError(f"Monitoring {label} reference is not exact")
    return f"{object_id}@{version}"


def _monitoring_rule_ref(value: Mapping[str, Any]) -> str:
    producer = value.get("producer")
    rule_id = value.get("rule_id")
    version = value.get("version")
    content_hash = value.get("content_hash")
    if not all(
        isinstance(item, str) and item for item in (producer, rule_id, version, content_hash)
    ):
        raise ValueError("Monitoring rule reference is not exact")
    return f"{producer}:{rule_id}@{version}#{content_hash}"


def _monitoring_market_ref(fact: object) -> str | None:
    if fact is None:
        return None
    if not isinstance(fact, dict):
        raise ValueError("Monitoring Market evidence is not an object")
    snapshot_ref = fact.get("snapshot_ref")
    if not isinstance(snapshot_ref, dict):
        raise ValueError("Monitoring Market evidence has no exact reference")
    return _exact_monitoring_ref(snapshot_ref, "Market")


def _monitoring_state_ref(state: object) -> str | None:
    if state is None:
        return None
    if not isinstance(state, dict):
        raise ValueError("Monitoring State evidence is not an object")
    state_ref = state.get("state_ref")
    if not isinstance(state_ref, dict):
        raise ValueError("Monitoring State evidence has no exact reference")
    return _exact_monitoring_ref(state_ref, "State")


def _require_schedule_table(connection: Connection) -> None:
    present = connection.scalar(
        text("SELECT pg_catalog.to_regclass('workflow.schedule_events') IS NOT NULL")
    )
    if present is not True:
        raise ScheduleEventSequenceError("workflow.schedule_events is absent")


def _require_schedule_definitions_table(connection: Connection) -> None:
    rows = (
        connection.execute(
            text("""
            SELECT c.relkind, c.relrowsecurity
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'workflow' AND c.relname = 'schedule_definitions'
        """)
        )
        .mappings()
        .all()
    )
    if not rows:
        raise ScheduleDefinitionIntegrityError("workflow.schedule_definitions is absent")
    if len(rows) != 1 or rows[0]["relkind"] != "r":
        raise ScheduleDefinitionIntegrityError(
            "workflow.schedule_definitions is not an ordinary table"
        )
    if rows[0]["relrowsecurity"] is not False:
        raise ScheduleDefinitionIntegrityError(
            "schedule definitions may be filtered by row security"
        )
    timestamp_is_zoned = connection.scalar(
        text("""
            SELECT a.atttypid = 'pg_catalog.timestamptz'::pg_catalog.regtype
            FROM pg_catalog.pg_attribute AS a
            WHERE a.attrelid = 'workflow.schedule_definitions'::pg_catalog.regclass
              AND a.attname = 'registered_at' AND a.attnum > 0 AND NOT a.attisdropped
        """)
    )
    if timestamp_is_zoned is not True:
        raise ScheduleDefinitionIntegrityError("schedule registration time is not timestamptz")


def _require_schedule_identity(connection: Connection) -> None:
    rows = (
        connection.execute(
            text(
                """
                SELECT t.relkind AS table_kind,
                       a.attidentity AS identity_kind,
                       a.atttypid = 'pg_catalog.int8'::pg_catalog.regtype AS is_bigint,
                       ns.nspname AS sequence_schema,
                       s.relname AS sequence_name,
                       d.deptype AS dependency_type
                FROM pg_catalog.pg_attribute a
                JOIN pg_catalog.pg_class t ON t.oid = a.attrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                LEFT JOIN pg_catalog.pg_depend d
                  ON d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
                 AND d.refobjid = t.oid
                 AND d.refobjsubid = a.attnum
                 AND d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
                 AND d.deptype IN ('a', 'i')
                LEFT JOIN pg_catalog.pg_class s ON s.oid = d.objid AND s.relkind = 'S'
                LEFT JOIN pg_catalog.pg_namespace ns ON ns.oid = s.relnamespace
                WHERE n.nspname = 'workflow'
                  AND t.relname = 'schedule_events'
                  AND a.attname = 'event_id'
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                """
            )
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        raise ScheduleEventSequenceError(
            "workflow.schedule_events.event_id identity is absent or ambiguous"
        )
    row = rows[0]
    if row["table_kind"] != "r":
        raise ScheduleEventSequenceError("workflow.schedule_events is not an ordinary table")
    if row["is_bigint"] is not True:
        raise ScheduleEventSequenceError("workflow.schedule_events.event_id is not bigint")
    if row["identity_kind"] != "a":
        raise ScheduleEventSequenceError(
            "workflow.schedule_events.event_id is not GENERATED ALWAYS AS IDENTITY"
        )
    if (
        row["dependency_type"] != "i"
        or row["sequence_schema"] != "workflow"
        or row["sequence_name"] != "schedule_events_event_id_seq"
    ):
        raise ScheduleEventSequenceError(
            f"workflow.schedule_events.event_id does not own {_SCHEDULE_SEQUENCE}"
        )


def _schedule_sequence_state(connection: Connection) -> tuple[int, bool]:
    rows = (
        connection.execute(
            text(
                """
                SELECT p.seqincrement, p.seqmin, p.seqmax, p.seqstart, p.seqcache,
                       p.seqcycle, s.last_value, s.is_called
                  FROM pg_catalog.pg_sequence AS p
                 CROSS JOIN workflow.schedule_events_event_id_seq AS s
                 WHERE p.seqrelid = 'workflow.schedule_events_event_id_seq'::pg_catalog.regclass
                """
            )
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        raise ScheduleEventSequenceError("schedule event sequence state is unreadable")
    row = rows[0]
    increment = _sequence_integer(row["seqincrement"], "seqincrement")
    minimum = _sequence_integer(row["seqmin"], "seqmin")
    maximum = _sequence_integer(row["seqmax"], "seqmax")
    start = _sequence_integer(row["seqstart"], "seqstart")
    cache = _sequence_integer(row["seqcache"], "seqcache")
    cycle = _sequence_boolean(row["seqcycle"], "seqcycle")
    last_value = _sequence_integer(row["last_value"], "last_value")
    is_called = _sequence_boolean(row["is_called"], "is_called")
    if (increment, minimum, maximum, start, cache, cycle) != (
        1,
        1,
        _BIGINT_MAX,
        1,
        1,
        False,
    ):
        raise ScheduleEventSequenceError(
            "schedule event sequence parameters are not the 0026 defaults"
        )
    if not minimum <= last_value <= maximum:
        raise ScheduleEventSequenceError("schedule event sequence last_value is out of range")
    return last_value, is_called


def _schedule_max_event_id(connection: Connection) -> int | None:
    value = connection.scalar(text("SELECT pg_catalog.max(event_id) FROM workflow.schedule_events"))
    if value is None:
        return None
    if type(value) is not int:
        raise ScheduleEventSequenceError("workflow.schedule_events max(event_id) is not an integer")
    return value


def _sequence_integer(value: object, field: str) -> int:
    if type(value) is not int:
        raise ScheduleEventSequenceError(f"schedule event sequence {field} is not an integer")
    return value


def _sequence_boolean(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise ScheduleEventSequenceError(f"schedule event sequence {field} is not a boolean")
    return value
