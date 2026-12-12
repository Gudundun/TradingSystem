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
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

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
from trading_system.monitoring.contracts import MonitoringSpec
from trading_system.monitoring.infrastructure import MonitoringHistoryReader
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.recovery_contracts import canonical_digest
from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.thesis.contracts import AssessmentRef
from trading_system.workflow.contracts import ExecutionPolicy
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
from trading_system.workflow.scheduler import ScheduleDefinition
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


class ScheduleEventIntegrityError(ValueError):
    """Restored schedule events do not close over their frozen definitions."""


class ScheduleTriggerIntegrityError(ValueError):
    """Restored schedule work entries do not bind their exact T20 Trigger."""


class ScheduleMainBindingIntegrityError(ValueError):
    """Restored schedule work entries do not bind their exact Main admission."""


class ScheduleCompletedDispositionIntegrityError(ValueError):
    """A restored Scheduler disposition does not bind its exact T02 history."""


class ScheduleSnapshotIntegrityError(ValueError):
    """Scheduler segments were not verified together in one read-only snapshot."""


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
    parent_confirmed: bool = False
    child_confirmed: bool = False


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
                        "parent_confirmed": record.parent_confirmed,
                        "child_confirmed": record.child_confirmed,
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


@dataclass(frozen=True)
class FrozenScheduleEvent:
    event_id: int
    schedule_id: str
    version: int
    logical_date: date | None
    kind: str
    batch_id: int | None
    trigger_id: str | None
    recorded_at: datetime
    payload_hash: str
    disposition_status: str | None = None
    matched_publication_origin: int | None = None


@dataclass(frozen=True)
class ScheduleEventInventory:
    revision: str
    sequence: ScheduleEventSequence
    definitions: FrozenScheduleDefinitions
    events: tuple[FrozenScheduleEvent, ...]

    @property
    def empty(self) -> bool:
        """True only when the restored event table genuinely has no rows."""
        return not self.events


@dataclass(frozen=True)
class VerifiedScheduleTrigger:
    event_id: int
    kind: str
    schedule_id: str
    version: int
    logical_date: date
    trigger_ref: str
    rule_ref: str
    calendar_ref: str
    observation_id: str
    published_at: datetime
    expires_at: datetime
    content_sha256: str


@dataclass(frozen=True)
class ScheduleTriggerBindings:
    revision: str
    bindings: tuple[VerifiedScheduleTrigger, ...]

    @property
    def empty(self) -> bool:
        """True only when the restored schedules claim no T20 Trigger."""
        return not self.bindings

    @property
    def coverage(self) -> dict[str, Any]:
        return {
            "scope": "SCHEDULE_WORK_ENTRY_TO_T20_TRIGGER",
            "work_entry_events": ["INTENT", "CLAIM"],
            "trigger_owner": "monitoring.triggers/observations/rules",
            "trigger_originals": "EXACT_OWNER_READ_WITH_LOCAL_CAS",
            "rule_calendar_and_trade_date": "EXACT_FROZEN_DEFINITION",
            "rule_portfolio_instrument_and_mode": "EXACT_REGISTERED_RULE_CONTENT",
            "trigger_owner_envelope": "EXACT_MONITORING_TRIGGER_CONTRACT",
            "schedule_event_inventory": "VERIFY_SEPARATELY",
            "t02_calendar_content": "NOT_COVERED",
            "instrument_market_originals": "NOT_COVERED",
            "portfolio_state_originals": "NOT_COVERED",
            "main_run_claim_and_intake": "NOT_COVERED",
            "authority_directory": "NOT_COVERED",
            "complete_recovery_set": False,
            "runtime_activation": False,
        }

    @property
    def sha256(self) -> str:
        return canonical_digest(
            {
                "revision": self.revision,
                "bindings": [
                    {
                        "event_id": binding.event_id,
                        "kind": binding.kind,
                        "schedule_id": binding.schedule_id,
                        "version": binding.version,
                        "logical_date": binding.logical_date.isoformat(),
                        "trigger_ref": binding.trigger_ref,
                        "rule_ref": binding.rule_ref,
                        "calendar_ref": binding.calendar_ref,
                        "observation_id": binding.observation_id,
                        "published_at": binding.published_at.isoformat(),
                        "expires_at": binding.expires_at.isoformat(),
                        "content_sha256": binding.content_sha256,
                    }
                    for binding in self.bindings
                ],
            }
        )


ScheduleMainState = Literal["UNSUBMITTED", "ADMITTED", "CLAIMED"]


@dataclass(frozen=True)
class VerifiedScheduleMainBinding:
    event_id: int
    kind: Literal["INTENT", "CLAIM"]
    schedule_id: str
    version: int
    logical_date: date
    trigger_ref: str
    intake_key: str
    state: ScheduleMainState
    run_id: str | None
    request_id: str | None


@dataclass(frozen=True)
class ScheduleMainBindings:
    revision: str
    bindings: tuple[VerifiedScheduleMainBinding, ...]

    @property
    def empty(self) -> bool:
        """True only when the restored schedules claim no Main work entry."""
        return not self.bindings

    @property
    def coverage(self) -> dict[str, Any]:
        return {
            "scope": "SCHEDULE_WORK_ENTRY_TO_MAIN_ADMISSION",
            "work_entry_events": ["INTENT", "CLAIM"],
            "main_intake_key": "monitoring:<trigger_id>:MAIN",
            "main_run_and_request": "EXACT_PERSISTED_ADMISSION_SPECIFICATION",
            "command_budget_and_trigger": "EXACT_SCHEDULE_TO_MAIN_BINDING",
            "claim_run_id": "EXACT_EXISTING_MAIN_RUN",
            "unsubmitted_intent": "EXPLICIT_WITHOUT_RUN_OR_FROZEN_INPUT",
            "admitted_intent_without_claim": "EXPLICIT_IN_FLIGHT",
            "frozen_main_command": "REUSED_MAIN_HISTORY_READER",
            "schedule_event_inventory": "VERIFY_SEPARATELY",
            "schedule_receipt_and_disposition_publication": "NOT_COVERED",
            "main_publication_and_outbox": "VERIFY_SEPARATELY",
            "decision_originals": "NOT_INDEPENDENTLY_VERIFIED",
            "authority_directory": "NOT_COVERED",
            "complete_recovery_set": False,
            "runtime_activation": False,
        }

    @property
    def sha256(self) -> str:
        return canonical_digest(
            {
                "revision": self.revision,
                "bindings": [
                    {
                        "event_id": binding.event_id,
                        "kind": binding.kind,
                        "schedule_id": binding.schedule_id,
                        "version": binding.version,
                        "logical_date": binding.logical_date.isoformat(),
                        "trigger_ref": binding.trigger_ref,
                        "intake_key": binding.intake_key,
                        "state": binding.state,
                        "run_id": binding.run_id,
                        "request_id": binding.request_id,
                    }
                    for binding in self.bindings
                ],
            }
        )


@dataclass(frozen=True)
class VerifiedScheduleCompletedDisposition:
    event_id: int
    schedule_id: str
    version: int
    logical_date: date
    run_id: str
    monitoring_ref: str
    main_completion_id: str
    decision_ref: str
    work_event_id: int
    work_state: ScheduleMainState
    main_state: MonitoringMainState
    child_state: MonitoringChildState


ScheduleFailureStage = Literal["MAIN", "DECISION"]


@dataclass(frozen=True)
class VerifiedScheduleTerminalFailureDisposition:
    event_id: int
    schedule_id: str
    version: int
    logical_date: date
    run_id: str
    failed_run: str
    reason: str
    failed_stage: ScheduleFailureStage
    work_event_id: int
    work_state: ScheduleMainState


@dataclass(frozen=True)
class VerifiedScheduleMatchedReceipt:
    event_id: int
    original_event_id: int
    payload_sha256: str


@dataclass(frozen=True)
class ScheduleCompletedDispositions:
    revision: str
    dispositions: tuple[VerifiedScheduleCompletedDisposition, ...]
    main_bindings: ScheduleMainBindings
    main_history_sha256: str
    matched_receipts: tuple[VerifiedScheduleMatchedReceipt, ...] = ()
    terminal_failures: tuple[VerifiedScheduleTerminalFailureDisposition, ...] = ()
    main_history: MonitoringMainHistoryIntegrity | None = None

    @property
    def empty(self) -> bool:
        """True when there are no verified final dispositions or receipts."""
        return not (self.dispositions or self.matched_receipts or self.terminal_failures)

    @property
    def coverage(self) -> dict[str, Any]:
        return {
            "scope": "SCHEDULE_COMPLETED_DISPOSITION_TO_MAIN_PUBLICATION",
            "disposition_status": "COMPLETED",
            "disposition_shape": "SCHEDULER_ADVANCE_PUBLICATION_REFS",
            "work_entry_to_main_admission": "REUSED_SCHEDULE_MAIN_BINDINGS",
            "main_publication_and_child_decision": "REUSED_MONITORING_MAIN_HISTORY",
            "exact_run": "DISPOSITION_TO_ADMITTED_AND_PUBLISHED_MAIN_RUN",
            "monitoring_ref": "EXACT_PUBLISHED_MAIN_TRIGGER",
            "main_completion_id": "EXACT_PUBLISHED_MAIN_COMPLETION",
            "decision_ref": "EXACT_PUBLISHED_CHILD_DECISION",
            "receipts": "MATCHED_PUBLICATION_REFS_WHEN_PRESENT",
            "matched_receipts_without_publication_refs": "LEGAL_OLD_STATE",
            "non_matched_receipts": "NOT_COVERED",
            "waiting_dispositions": "NOT_COVERED",
            "terminal_failure_dispositions": "EXACT_FAILED_T02_RUN_WITH_EMPTY_RESULTS",
            "terminal_failure_reason": "PARENT_TRANSITION_OR_WORKFLOW_FAILURE_FALLBACK",
            "closed_dispositions": "NOT_COVERED",
            "blocked_and_conflict_dispositions": "NOT_COVERED",
            "absence_dispositions": "NOT_COVERED",
            "authority_directory": "NOT_COVERED",
            "complete_recovery_set": False,
            "runtime_activation": False,
        }

    @property
    def sha256(self) -> str:
        return canonical_digest(
            {
                "revision": self.revision,
                "matched_receipts": [asdict(receipt) for receipt in self.matched_receipts],
                "main_bindings_sha256": self.main_bindings.sha256,
                "main_history_sha256": self.main_history_sha256,
                "terminal_failures": [
                    {
                        "event_id": item.event_id,
                        "schedule_id": item.schedule_id,
                        "version": item.version,
                        "logical_date": item.logical_date.isoformat(),
                        "run_id": item.run_id,
                        "failed_run": item.failed_run,
                        "reason": item.reason,
                        "failed_stage": item.failed_stage,
                        "work_event_id": item.work_event_id,
                        "work_state": item.work_state,
                    }
                    for item in self.terminal_failures
                ],
                "dispositions": [
                    {
                        "event_id": item.event_id,
                        "schedule_id": item.schedule_id,
                        "version": item.version,
                        "logical_date": item.logical_date.isoformat(),
                        "run_id": item.run_id,
                        "monitoring_ref": item.monitoring_ref,
                        "main_completion_id": item.main_completion_id,
                        "decision_ref": item.decision_ref,
                        "work_event_id": item.work_event_id,
                        "work_state": item.work_state,
                        "main_state": item.main_state,
                        "child_state": item.child_state,
                    }
                    for item in self.dispositions
                ],
            }
        )


SCHEDULE_SNAPSHOT_BUNDLE = "scheduler-snapshot@1"


@dataclass(frozen=True)
class ScheduleSnapshotIntegrity:
    """Stable 0026 Scheduler evidence read from one read-only snapshot.

    The bundle is computed only from the three Owner-check results obtained by
    ``verify_schedule_snapshot``. The transaction identity is provenance, not
    content: it proves the start/end reader but is excluded from ``sha256`` so
    source and restored target content remain comparable across sessions.
    """

    bundle_version: str
    revision: str
    source_admission_timezone: str
    transaction: LearningOwnerTransactionIdentity
    events: ScheduleEventInventory
    triggers: ScheduleTriggerBindings
    completed_dispositions: ScheduleCompletedDispositions

    @property
    def events_sha256(self) -> str:
        return _schedule_inventory_sha256(self.events)

    @property
    def triggers_sha256(self) -> str:
        return self.triggers.sha256

    @property
    def completed_dispositions_sha256(self) -> str:
        return self.completed_dispositions.sha256

    @property
    def coverage(self) -> dict[str, Any]:
        return {
            "bundle_version": self.bundle_version,
            "scope": "SCHEDULER_DEFINITIONS_EVENTS_TRIGGERS_AND_PUBLICATIONS",
            "snapshot": "ONE_READ_ONLY_REPEATABLE_READ_OR_SERIALIZABLE_TRANSACTION",
            "source_admission_timezone": "EXPLICIT_CALLER_EVIDENCE",
            "definition_and_event_inventory": "VERIFIED_BY_SEGMENT",
            "event_identity_sequence": "READ_ONLY_NEXT_ID_CHECK",
            "t20_trigger_originals": "VERIFIED_BY_SEGMENT_WITH_LOCAL_CAS",
            "main_admission_and_publication": "REUSED_BY_COMPLETED_DISPOSITIONS",
            "completed_and_terminal_failure_dispositions": "VERIFIED_BY_SEGMENT",
            "matched_receipt_publication_refs": "VERIFIED_WHEN_PRESENT",
            "other_receipt_statuses": "NOT_COVERED",
            "waiting_closed_blocked_and_absence_dispositions": "NOT_COVERED",
            "historical_transient_facts": "NOT_COVERED",
            "authority_directory": "NOT_COVERED",
            "complete_recovery_set": False,
            "p3_orchestration": "NOT_RUN",
            "runtime_activation": False,
            "staging_manifest_or_completion_written": False,
        }

    @property
    def sha256(self) -> str:
        return canonical_digest(
            {
                "bundle_version": self.bundle_version,
                "revision": self.revision,
                "source_admission_timezone": self.source_admission_timezone,
                "events_sha256": self.events_sha256,
                "triggers_sha256": self.triggers_sha256,
                "completed_dispositions_sha256": self.completed_dispositions_sha256,
                "next_event_id": self.events.sequence.next_event_id,
                "definition_count": len(self.events.definitions.records),
                "event_count": len(self.events.events),
                "trigger_binding_count": len(self.triggers.bindings),
                "completed_disposition_count": len(self.completed_dispositions.dispositions),
                "terminal_failure_count": len(self.completed_dispositions.terminal_failures),
                "matched_receipt_count": len(self.completed_dispositions.matched_receipts),
            }
        )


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
            SELECT r.id AS run_id, r.definition AS run_definition,
                   r.specification AS run_specification, r.state AS run_state,
                   q.id, q.step, q.operation, q.specification, q.state, q.result_ref, q.attempts,
                   a.id AS attempt_id, a.state AS attempt_state, a.ordinal AS attempt_ordinal,
                   EXISTS (
                       SELECT 1 FROM ONLY workflow.attempts later
                        WHERE later.request_id=q.id AND later.ordinal>a.ordinal
                   ) AS has_later_attempt
              FROM ONLY workflow.runs r
              LEFT JOIN ONLY workflow.requests q ON q.run_id=r.id
              LEFT JOIN ONLY learning.publications p ON p.request_id=q.id
              LEFT JOIN ONLY workflow.attempts a ON a.id=p.attempt_id AND a.request_id=q.id
             WHERE r.definition=:definition OR r.specification ->> 'definition'=:definition
                OR q.operation=:operation OR q.specification ->> 'definition'=:definition
             ORDER BY r.id, q.step
        """),
        {"operation": LEARNING_OPERATION, "definition": LEARNING_DEFINITION},
    ).mappings()
    seen_runs: set[str] = set()
    for request in rows:
        run_id = request["run_id"]
        if request["id"] is None or request["step"] != 0 or run_id in seen_runs:
            raise LearningPublicationIntegrityError("Learning run must have exactly one request")
        seen_runs.add(run_id)
        specification = request["specification"]
        inputs = specification.get("inputs") if isinstance(specification, Mapping) else None
        ref = inputs.get("learning_input_ref") if isinstance(inputs, Mapping) else None
        input_id = ref.get("object_id") if isinstance(ref, Mapping) else None
        if (
            request["run_definition"] != LEARNING_DEFINITION
            or request["run_specification"] != specification
            or request["operation"] != LEARNING_OPERATION
            or not isinstance(specification, Mapping)
            or specification.get("definition") != LEARNING_DEFINITION
            or specification.get("environment") != "TEST"
            or not isinstance(input_id, str)
            or input_id not in frozen_ids
            or inputs != {"learning_input_ref": {"object_id": input_id, "version": "1"}}
        ):
            raise LearningPublicationIntegrityError("Learning request lacks an exact frozen input")
        if (request["run_state"] == "SUCCEEDED") != (request["state"] == "SUCCEEDED"):
            raise LearningPublicationIntegrityError("Learning run and request completion differ")
        publication = outstanding.pop(request["id"], None)
        _verify_t02_result(
            request,
            publication.result_id if publication is not None else None,
            "Learning",
            error=LearningPublicationIntegrityError,
        )
        if publication is not None and (
            publication.run_id != run_id
            or publication.result_id != input_id
            or request["run_state"] != request["state"]
            or request["attempt_id"] != publication.attempt_id
            or request["attempt_state"] != request["state"]
            or request["attempt_ordinal"] != request["attempts"]
            or request["has_later_attempt"] is not False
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
    confirmed: bool = False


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
                request = _verify_main_request(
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
                    parent_request_id=str(request["id"]),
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
            request = _verify_main_request(
                connection, run, frozen, history, trigger_id, published=True
            )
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
        parent_confirmed = False
        if run["state"] == request["state"] == "SUCCEEDED":
            attempt = (
                connection.execute(
                    text("SELECT * FROM workflow.attempts WHERE id=:id"),
                    {"id": str(record["attempt_id"])},
                )
                .mappings()
                .one_or_none()
            )
            parent_confirmed = (
                attempt is not None
                and attempt["request_id"] == request["id"]
                and attempt["state"] == "SUCCEEDED"
            )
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
                parent_confirmed=parent_confirmed,
                child_confirmed=child.confirmed,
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
) -> RowMapping:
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
    return request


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
    return _MainChild(
        "PUBLISHED",
        str(child_run["id"]),
        str(publication["id"]),
        confirmed=child_run["state"] == request["state"] == attempt["state"] == "SUCCEEDED",
    )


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
    revision, saved = _read_schedule_definitions(
        connection, ScheduleDefinitionIntegrityError, "Schedule definitions"
    )
    records: list[FrozenScheduleDefinition] = []
    for versions in saved.values():
        for definition, registered_at in versions:
            records.append(
                FrozenScheduleDefinition(
                    schedule_id=definition.schedule_id,
                    version=definition.version,
                    content_hash=definition.content_hash(),
                    registered_at=registered_at,
                )
            )
    return FrozenScheduleDefinitions(revision, tuple(records))


def verify_schedule_events(connection: Connection) -> ScheduleEventInventory:
    """Rebind every restored schedule event to its frozen definition and batch.

    The caller must hold the same consistent read-only snapshot used by the
    sequence and definition checks. Events are read through the Scheduler
    Owner by schedule ID and version, never replayed and never ticked. Legal
    interruptions remain legal: an open batch, an INTENT without a CLAIM and a
    WAITING disposition are reported, not repaired. This proves only the
    Scheduler-owned tables; referenced T20/T02 originals and the remaining
    Authority require their own checks.
    """
    _require_read_only_snapshot(connection, ScheduleEventIntegrityError, "Schedule events")
    _require_complete_history_tables(
        connection,
        "workflow",
        ["schedule_definitions", "schedule_events"],
        error=ScheduleEventIntegrityError,
    )
    try:
        sequence = verify_schedule_event_sequence(connection)
    except ScheduleEventSequenceError as exc:
        raise ScheduleEventIntegrityError(
            f"schedule event sequence is not restorable: {exc}"
        ) from exc
    revision, saved = _read_schedule_definitions(
        connection, ScheduleEventIntegrityError, "Schedule events"
    )
    if revision != sequence.revision:
        raise ScheduleEventIntegrityError("schedule event revision changed during verification")
    defined = {
        (schedule_id, definition.version)
        for schedule_id, versions in saved.items()
        for definition, _ in versions
    }
    _require_schedule_event_scopes(connection, defined)
    definitions = FrozenScheduleDefinitions(
        revision,
        tuple(
            FrozenScheduleDefinition(
                schedule_id=definition.schedule_id,
                version=definition.version,
                content_hash=definition.content_hash(),
                registered_at=registered_at,
            )
            for versions in saved.values()
            for definition, registered_at in versions
        ),
    )
    rows: list[_ScheduleEventRow] = []
    for schedule_id in saved:
        schedule_rows: list[_ScheduleEventRow] = []
        for definition, registered_at in saved[schedule_id]:
            try:
                persisted = ScheduleStore.events(connection, definition)
                version_rows = [
                    _normalize_schedule_event(row, definition, registered_at) for row in persisted
                ]
            except (KeyError, TypeError) as exc:
                raise ScheduleEventIntegrityError(
                    f"schedule {schedule_id!r} version {definition.version} events are malformed"
                ) from exc
            _verify_schedule_version_events(version_rows, definition)
            _verify_schedule_dispositions(version_rows, definition)
            schedule_rows.extend(version_rows)
        _verify_schedule_receipts(schedule_rows)
        rows.extend(schedule_rows)
    _verify_schedule_scope_identity(rows)
    _require_schedule_event_count(connection, len(rows))
    return ScheduleEventInventory(
        revision,
        sequence,
        definitions,
        tuple(
            FrozenScheduleEvent(
                event_id=row.event_id,
                schedule_id=row.schedule_id,
                version=row.version,
                logical_date=row.logical_date,
                kind=row.kind,
                batch_id=row.batch_id,
                trigger_id=row.trigger_id,
                recorded_at=row.recorded_at,
                payload_hash=canonical_digest(row.payload),
                disposition_status=row.payload["status"] if row.kind == "DISPOSITION" else None,
                matched_publication_origin=(
                    row.payload["original_event_id"]
                    if row.kind == "RECEIPT"
                    and row.payload["status"] == "MATCHED"
                    and any(key in row.payload for key in _MATCHED_RECEIPT_PUBLICATION_KEYS)
                    else None
                ),
            )
            for row in sorted(rows, key=lambda item: item.event_id)
        ),
    )


def verify_schedule_triggers(
    connection: Connection,
    cas: LocalCAS,
) -> ScheduleTriggerBindings:
    """Rebind every restored Scheduler work entry to its exact T20 Trigger.

    Only ``INTENT`` and ``CLAIM`` rows are in scope. Each persisted
    ``command.trigger_ref`` is read from the schedule event itself, never
    inferred from the local ``trigger_id`` column, and resolved through the real
    Monitoring Owner history reader. That read reconstructs the observation and
    its registered rule, proves the semantic Trigger identity and publication
    envelope, and returns the calendar reference and trade date. The bindings
    Scheduler's ``_verify_item`` actually persists are then checked against the
    frozen definition: exact Trigger reference and version, rule reference,
    calendar reference, trade date and
    ``cutoff_at <= observed_at <= published_at <= due_at``. The latest preceding
    tick must have reached the due time. For an INTENT the Trigger must have
    remained eligible beyond that due time. An already matched run may be
    claimed after the Trigger expires.

    The caller must supply the exact LocalCAS and the same live read-only
    repeatable-read or serializable PostgreSQL transaction used for the schedule
    event check. This function starts no transaction and performs no write, tick
    or business admission. It does not repeat the separate event/sequence
    inventory. T02 calendar content, PortfolioState origins, Main/T02 run claims,
    the Authority directory and any complete RecoverySet remain unverified.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    try:
        transaction = learning_owner_transaction_identity(connection)
        driver = connection.connection.driver_connection
    except LearningOwnerOriginIntegrityError as exc:
        raise ScheduleTriggerIntegrityError("Schedule trigger transaction is unavailable") from exc
    history = _monitoring_history_reader(cas)
    _require_complete_history_tables(
        connection,
        "workflow",
        ["schedule_definitions", "schedule_events"],
        error=ScheduleTriggerIntegrityError,
    )
    try:
        _require_monitoring_tables(connection)
    except MonitoringHistoryIntegrityError as exc:
        raise ScheduleTriggerIntegrityError(str(exc)) from exc
    revision, saved = _read_schedule_definitions(
        connection, ScheduleTriggerIntegrityError, "Schedule triggers"
    )
    try:
        _require_schedule_event_scopes(
            connection,
            {
                (schedule_id, definition.version)
                for schedule_id, versions in saved.items()
                for definition, _ in versions
            },
        )
    except ScheduleEventIntegrityError as exc:
        raise ScheduleTriggerIntegrityError(str(exc)) from exc
    specs: dict[str, MonitoringSpec] = {}
    seen_triggers: set[tuple[str, str]] = set()
    seen_days: set[tuple[str, date]] = set()
    bindings: list[VerifiedScheduleTrigger] = []
    for schedule_id in saved:
        for definition, _ in saved[schedule_id]:
            latest_tick: datetime | None = None
            for row in ScheduleStore.events(connection, definition):
                if row.get("kind") == "TICK":
                    payload = row.get("payload")
                    latest_tick = _schedule_trigger_instant(
                        payload.get("tick_at") if isinstance(payload, Mapping) else None, "tick_at"
                    )
                    continue
                if row.get("kind") not in {"INTENT", "CLAIM"}:
                    continue
                event_id, kind, day, reference = _schedule_trigger_input(row, definition)
                due_at = definition.due_at(day)
                if latest_tick is None or latest_tick < due_at:
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} has no preceding tick at or after its due time"
                    )
                if _schedule_uses_normal_window(kind, definition) and latest_tick >= (
                    due_at + timedelta(seconds=definition.on_time_seconds)
                ):
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} began after its normal admission window"
                    )
                trigger_key = (reference["object_id"], reference["version"])
                if trigger_key in seen_triggers:
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} reuses a T20 Trigger"
                    )
                day_key = (definition.schedule_id, day)
                if day_key in seen_days:
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} reuses a logical work date"
                    )
                try:
                    facts = history.read_schedule_evidence(connection, reference)
                except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} has no exact T20 Trigger"
                    ) from exc
                trigger = facts.get("trigger")
                if not isinstance(trigger, Mapping):
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} Trigger evidence has no publication"
                    )
                try:
                    verified = _verified_monitoring_trigger(trigger)
                except (TypeError, ValueError) as exc:
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} Trigger envelope is not the Owner contract"
                    ) from exc
                if verified.trigger_ref != (reference["object_id"] + "@" + reference["version"]):
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} Trigger reference differs from its publication"
                    )
                if trigger.get("rule_ref") != definition.rule_ref.model_dump():
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} Trigger rule differs from its definition"
                    )
                calendar = facts.get("calendar_ref")
                if calendar != definition.calendar_ref.model_dump():
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} Trigger calendar differs from its definition"
                    )
                if facts.get("trade_date") != day.isoformat():
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} Trigger trade date differs from its period"
                    )
                cutoff = _schedule_trigger_instant(facts.get("cutoff_at"), "cutoff_at")
                observed_at = _schedule_trigger_instant(facts.get("observed_at"), "observed_at")
                published = _schedule_trigger_instant(trigger.get("published_at"), "published_at")
                expires = _schedule_trigger_instant(trigger.get("expires_at"), "expires_at")
                if not cutoff <= observed_at <= published <= due_at:
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} Trigger was not published inside "
                        "its frozen period"
                    )
                if kind == "INTENT" and expires <= due_at:
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} had no eligible Trigger window at its due time"
                    )
                spec = specs.get(verified.rule_ref)
                if spec is None:
                    try:
                        registered = history.read_rule(
                            connection, cast(dict[str, str], trigger["rule_ref"])
                        )
                        spec = MonitoringSpec.model_validate_json(encoded(registered))
                    except (
                        IntegrityError,
                        KeyError,
                        TypeError,
                        ValueError,
                        SQLAlchemyError,
                    ) as exc:
                        raise ScheduleTriggerIntegrityError(
                            f"schedule event {event_id} Trigger rule content is unavailable"
                        ) from exc
                    specs[verified.rule_ref] = spec
                if (
                    spec.portfolio_id,
                    spec.instrument,
                    spec.environment,
                    spec.portfolio_mode,
                ) != (
                    definition.portfolio_id,
                    definition.instrument,
                    definition.environment,
                    definition.portfolio_mode,
                ):
                    raise ScheduleTriggerIntegrityError(
                        f"schedule event {event_id} Trigger rule portfolio or instrument "
                        "differs from its definition"
                    )
                seen_triggers.add(trigger_key)
                seen_days.add(day_key)
                bindings.append(
                    VerifiedScheduleTrigger(
                        event_id=event_id,
                        kind=kind,
                        schedule_id=definition.schedule_id,
                        version=definition.version,
                        logical_date=day,
                        trigger_ref=verified.trigger_ref,
                        rule_ref=verified.rule_ref,
                        calendar_ref=_exact_monitoring_ref(calendar, "calendar"),
                        observation_id=verified.observation_id,
                        published_at=published,
                        expires_at=expires,
                        content_sha256=verified.content_sha256,
                    )
                )
    try:
        final_transaction = learning_owner_transaction_identity(connection, expected_driver=driver)
    except LearningOwnerOriginIntegrityError as exc:
        raise ScheduleTriggerIntegrityError("Schedule trigger transaction changed") from exc
    if final_transaction != transaction:
        raise ScheduleTriggerIntegrityError("Schedule trigger transaction changed")
    return ScheduleTriggerBindings(
        revision, tuple(sorted(bindings, key=lambda binding: binding.event_id))
    )


def verify_schedule_main_bindings(
    connection: Connection,
    cas: LocalCAS,
    *,
    source_admission_timezone: ZoneInfo | None = None,
) -> ScheduleMainBindings:
    """Rebind every restored Scheduler work entry to its exact Main admission.

    Only ``INTENT`` and ``CLAIM`` rows are in scope. The exact
    ``monitoring:<trigger>:MAIN`` intake key is resolved through
    ``workflow.runs``, and the persisted ``workflow.requests`` row must bind the
    same run and operation. The scheduled command, budget, Trigger reference and
    claim run ID are compared with the frozen Main input and the persisted
    production specification shape:

    - ``specification.inputs`` is the frozen ``monitoring_ref``;
    - ``specification.admission_specification.inputs`` is the original command;
    - both policies equal the Scheduler budget; and
    - the request specification is identical to the admitted run.

    An ``INTENT`` may legitimately have no Main run or frozen input yet. If a
    Main run exists after an interrupted submit, it is checked as an in-flight
    ``ADMITTED`` state rather than treated as a missing claim. A ``CLAIM`` must
    name an already persisted Main run.

    For persisted runs the caller supplies the independently established
    timezone used by the source admission sessions. PostgreSQL preserves the
    instants, so the restored session timezone cannot recover the original
    wall-clock arithmetic used by T02 to compute its deadline.

    The caller must supply the exact LocalCAS and the same live read-only
    repeatable-read or serializable PostgreSQL transaction used for the schedule
    event check. This function starts no transaction and performs no write, tick
    or business admission. It reuses the Main history reader for the frozen
    command, but leaves Scheduler receipt/disposition publication, Main
    publication/outbox, Decision originals, the Authority directory and any
    complete RecoverySet to separate verification.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    try:
        transaction = learning_owner_transaction_identity(connection)
        driver = connection.connection.driver_connection
    except LearningOwnerOriginIntegrityError as exc:
        raise ScheduleMainBindingIntegrityError(
            "Schedule Main binding transaction is unavailable"
        ) from exc
    history = _monitoring_main_history_reader(cas)
    _require_complete_history_tables(
        connection,
        "workflow",
        ["schedule_definitions", "schedule_events", "runs", "requests", "monitoring_inputs"],
        error=ScheduleMainBindingIntegrityError,
    )
    revision, saved = _read_schedule_definitions(
        connection, ScheduleMainBindingIntegrityError, "Schedule Main bindings"
    )
    try:
        _require_schedule_event_scopes(
            connection,
            {
                (schedule_id, definition.version)
                for schedule_id, versions in saved.items()
                for definition, _ in versions
            },
        )
    except ScheduleEventIntegrityError as exc:
        raise ScheduleMainBindingIntegrityError(str(exc)) from exc

    misrouted = _misrouted_schedule_main_triggers(connection)
    seen_runs: dict[str, int] = {}
    bindings: list[VerifiedScheduleMainBinding] = []
    for schedule_id in saved:
        for definition, _ in saved[schedule_id]:
            for row in ScheduleStore.events(connection, definition):
                if row.get("kind") not in {"INTENT", "CLAIM"}:
                    continue
                try:
                    event_id, kind, day, reference = _schedule_trigger_input(row, definition)
                except ScheduleTriggerIntegrityError as exc:
                    raise ScheduleMainBindingIntegrityError(str(exc)) from exc
                payload = row.get("payload")
                if not isinstance(payload, dict):
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} payload is not an object"
                    )
                try:
                    _verify_schedule_payload(
                        kind,
                        payload,
                        day,
                        row.get("batch_id"),
                        row.get("trigger_id"),
                        definition,
                        event_id,
                    )
                except ScheduleEventIntegrityError as exc:
                    raise ScheduleMainBindingIntegrityError(str(exc)) from exc
                budget_value = payload.get("budget")
                if not isinstance(budget_value, dict):
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} budget is not an object"
                    )
                try:
                    budget = ExecutionPolicy(**budget_value)
                except (TypeError, ValueError) as exc:
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} budget is not an exact ExecutionPolicy"
                    ) from exc
                if asdict(budget) != budget_value:
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} budget differs from its exact fields"
                    )
                command = payload.get("command")
                if not isinstance(command, dict):
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} command is not an object"
                    )
                try:
                    admitted_command = history.parse_command(command).model_dump(mode="json")
                except (TypeError, ValueError) as exc:
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} command is not an exact Main command"
                    ) from exc
                trigger_id = reference["object_id"]
                if trigger_id in misrouted:
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} Main run has a different causal intake key"
                    )
                intake_key = main_intake(trigger_id, "MAIN")
                try:
                    run = (
                        connection.execute(
                            text("SELECT * FROM workflow.runs WHERE intake_key=:key"),
                            {"key": intake_key},
                        )
                        .mappings()
                        .one_or_none()
                    )
                except SQLAlchemyError as exc:
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} Main intake is unreadable"
                    ) from exc
                if run is None:
                    if kind == "CLAIM":
                        raise ScheduleMainBindingIntegrityError(
                            f"schedule event {event_id} CLAIM has no exact Main run"
                        )
                    input_exists = connection.scalar(
                        text(
                            """SELECT EXISTS (
                            SELECT 1 FROM workflow.monitoring_inputs WHERE id=:id)"""
                        ),
                        {"id": trigger_id},
                    )
                    if input_exists not in {True, False}:
                        raise ScheduleMainBindingIntegrityError(
                            f"schedule event {event_id} Main input state is unreadable"
                        )
                    if input_exists:
                        raise ScheduleMainBindingIntegrityError(
                            f"schedule event {event_id} unsubmitted INTENT has a frozen "
                            "Main input without a run"
                        )
                    bindings.append(
                        VerifiedScheduleMainBinding(
                            event_id=event_id,
                            kind="INTENT",
                            schedule_id=schedule_id,
                            version=definition.version,
                            logical_date=day,
                            trigger_ref=trigger_id + "@" + reference["version"],
                            intake_key=intake_key,
                            state="UNSUBMITTED",
                            run_id=None,
                            request_id=None,
                        )
                    )
                    continue
                claim_run_id = payload.get("run_id") if kind == "CLAIM" else None
                if source_admission_timezone is None:
                    raise ScheduleMainBindingIntegrityError(
                        "persisted Main runs require the original source admission timezone"
                    )
                run_id, request_id = _verify_schedule_main_admission(
                    connection,
                    history,
                    run,
                    event_id=event_id,
                    kind=kind,
                    reference=reference,
                    command=command,
                    admitted_command=admitted_command,
                    budget=budget,
                    claim_run_id=claim_run_id,
                    source_admission_timezone=source_admission_timezone,
                )
                if run_id in seen_runs:
                    raise ScheduleMainBindingIntegrityError(
                        f"schedule event {event_id} reuses Main run {run_id!r} "
                        f"from event {seen_runs[run_id]}"
                    )
                seen_runs[run_id] = event_id
                event_kind: Literal["INTENT", "CLAIM"] = "CLAIM" if kind == "CLAIM" else "INTENT"
                bindings.append(
                    VerifiedScheduleMainBinding(
                        event_id=event_id,
                        kind=event_kind,
                        schedule_id=schedule_id,
                        version=definition.version,
                        logical_date=day,
                        trigger_ref=trigger_id + "@" + reference["version"],
                        intake_key=intake_key,
                        state="CLAIMED" if event_kind == "CLAIM" else "ADMITTED",
                        run_id=run_id,
                        request_id=request_id,
                    )
                )
    try:
        final_transaction = learning_owner_transaction_identity(connection, expected_driver=driver)
    except LearningOwnerOriginIntegrityError as exc:
        raise ScheduleMainBindingIntegrityError(
            "Schedule Main binding transaction changed"
        ) from exc
    if final_transaction != transaction:
        raise ScheduleMainBindingIntegrityError("Schedule Main binding transaction changed")
    return ScheduleMainBindings(
        revision, tuple(sorted(bindings, key=lambda binding: binding.event_id))
    )


_COMPLETED_DISPOSITION_KEYS = frozenset(
    {"status", "run_id", "outcome", "monitoring_ref", "main_completion_id", "decision_ref"}
)
_TERMINAL_FAILURE_DISPOSITION_KEYS = frozenset({"status", "run_id", "failed_run", "reason"})
_MONITORING_TRIGGER_EXPIRED = "MONITORING_TRIGGER_EXPIRED"
_WORKFLOW_TERMINAL_FAILURE = "WORKFLOW_TERMINAL_FAILURE"
_TERMINAL_FAILURE_REASONS = frozenset({_MONITORING_TRIGGER_EXPIRED, _WORKFLOW_TERMINAL_FAILURE})


def verify_schedule_completed_dispositions(
    connection: Connection,
    cas: LocalCAS,
    *,
    source_admission_timezone: ZoneInfo | None = None,
) -> ScheduleCompletedDispositions:
    """Rebind restored Scheduler COMPLETED and TERMINAL_FAILURE dispositions.

    ``COMPLETED`` rows are rebound through the exact Scheduler write shape from
    ``Scheduler._advance`` and ``_publication_refs``: ``run_id``, ``outcome``
    (``NO_ACTION``), ``monitoring_ref``, ``main_completion_id`` and
    ``decision_ref``. Each field is resolved against the original evidence
    returned by ``verify_schedule_main_bindings`` and
    ``verify_monitoring_main_history`` for the same read-only snapshot:

    - ``run_id`` is the admitted Main run of the earlier work entry;
    - ``monitoring_ref`` is that work entry's Trigger;
    - ``main_completion_id`` is the published Main completion; and
    - ``decision_ref`` is the published child Decision of ``ScheduledMain.status``.

    A ``TERMINAL_FAILURE`` row is rebound to the exact parent Main run selected
    by ``Scheduler._advance`` or, when the parent is not terminal, the recorded
    child Decision run. Its ``run_id`` must be the earlier work entry's admitted
    Main run, ``failed_run`` must be that selected T02 run, every request on the
    failed run must have an empty ``result_ref``, and the reason must be the
    production ``MONITORING_TRIGGER_EXPIRED`` transition reason for a Main
    parent or the literal ``WORKFLOW_TERMINAL_FAILURE`` fallback. A child's
    transition reason is not promoted by ``WorkflowRuntime.status``.

    A missing, duplicate or differently bound field is rejected. A ``MATCHED``
    receipt that carries any of the same optional publication references is
    bound through its exact earlier work or comparison event and Main/Decision originals; parent
    references must appear as a pair and ``decision_ref`` must bind that exact
    parent-child chain. A ``MATCHED`` receipt with no publication references
    remains a legal older shape and is not backfilled from current state. Other
    receipt statuses, WAITING, absence and other disposition statuses, the
    Authority directory and a complete RecoverySet remain explicitly
    unverified. This function starts no transaction, replays no Scheduler step,
    infers no past absence from current state and fabricates no original.

    The returned segment retains the exact verified Main history object used
    by its internal ``verify_monitoring_main_history`` read so a caller can
    reuse that same snapshot evidence instead of scanning Main again.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    try:
        transaction = learning_owner_transaction_identity(connection)
    except LearningOwnerOriginIntegrityError as exc:
        raise ScheduleCompletedDispositionIntegrityError(
            "completed disposition requires a live read-only snapshot"
        ) from exc
    driver = connection.connection.driver_connection
    bindings = verify_schedule_main_bindings(
        connection, cas, source_admission_timezone=source_admission_timezone
    )
    main_history = verify_monitoring_main_history(connection, cas)
    completed = _read_schedule_completed_dispositions(
        connection, cas, bindings, main_history, source_admission_timezone
    )
    try:
        final_transaction = learning_owner_transaction_identity(connection, expected_driver=driver)
    except LearningOwnerOriginIntegrityError as exc:
        raise ScheduleCompletedDispositionIntegrityError(
            "completed disposition transaction changed"
        ) from exc
    if final_transaction != transaction:
        raise ScheduleCompletedDispositionIntegrityError(
            "completed disposition transaction changed"
        )
    return completed


def verify_schedule_snapshot(
    connection: Connection,
    cas: LocalCAS,
    *,
    source_admission_timezone: ZoneInfo,
) -> ScheduleSnapshotIntegrity:
    """Verify the 0026 Scheduler segments in one read-only snapshot.

    The caller supplies an already-open read-only repeatable-read or
    serializable PostgreSQL transaction, the exact LocalCAS, and the source
    admission timezone as independently provable input. The timezone is never
    inferred from the restored target.
    The caller drains Scheduler activity and holds the established maintenance
    locks for the duration. PostgreSQL sequence state and LocalCAS bytes are
    outside the row snapshot.

    The three reused segments run in a fixed order:

    - ``verify_schedule_events`` reads the complete definitions, event sequence
      and Scheduler-owned event history;
    - ``verify_schedule_triggers`` rebinds each INTENT/CLAIM to its exact T20
      Trigger original; and
    - ``verify_schedule_completed_dispositions`` rebinds COMPLETED and
      TERMINAL_FAILURE rows, reusing its internal Main admission and published
      Main/T02 history checks instead of scanning Main again here.

    The raw psycopg driver and transaction identity are captured before the
    first segment and re-proved with the same driver after the last one. The
    segment revisions and event references must close over one another. Only
    then are the stable segment digests bound into ``SCHEDULE_SNAPSHOT_BUNDLE``.

    Nothing is written: no staging, manifest, completion marker, tick,
    migration or business admission. Other receipt statuses, WAITING/CLOSED/
    BLOCKED/absence dispositions, historical transient facts, the Authority
    directory and any RecoverySet or P3 acceptance remain unverified.
    """
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    if not isinstance(source_admission_timezone, ZoneInfo):
        raise ScheduleSnapshotIntegrityError(
            "Scheduler snapshot requires the explicit source admission timezone"
        )
    try:
        transaction = learning_owner_transaction_identity(connection)
        driver = connection.connection.driver_connection
    except LearningOwnerOriginIntegrityError as exc:
        raise ScheduleSnapshotIntegrityError(
            "Scheduler snapshot requires a live read-only transaction"
        ) from exc
    try:
        events = verify_schedule_events(connection)
    except (ValueError, SQLAlchemyError) as exc:
        raise ScheduleSnapshotIntegrityError(f"Scheduler event segment failed: {exc}") from exc
    try:
        triggers = verify_schedule_triggers(connection, cas)
    except (ValueError, SQLAlchemyError) as exc:
        raise ScheduleSnapshotIntegrityError(f"Scheduler trigger segment failed: {exc}") from exc
    try:
        completed = verify_schedule_completed_dispositions(
            connection, cas, source_admission_timezone=source_admission_timezone
        )
    except (ValueError, SQLAlchemyError) as exc:
        raise ScheduleSnapshotIntegrityError(
            f"Scheduler disposition segment failed: {exc}"
        ) from exc
    try:
        final_transaction = learning_owner_transaction_identity(connection, expected_driver=driver)
    except LearningOwnerOriginIntegrityError as exc:
        raise ScheduleSnapshotIntegrityError("Scheduler snapshot transaction changed") from exc
    if final_transaction != transaction:
        raise ScheduleSnapshotIntegrityError("Scheduler snapshot transaction changed")
    _require_schedule_snapshot_closure(events, triggers, completed)
    return ScheduleSnapshotIntegrity(
        bundle_version=SCHEDULE_SNAPSHOT_BUNDLE,
        revision=events.revision,
        source_admission_timezone=source_admission_timezone.key,
        transaction=transaction,
        events=events,
        triggers=triggers,
        completed_dispositions=completed,
    )


def _require_schedule_snapshot_closure(
    events: ScheduleEventInventory,
    triggers: ScheduleTriggerBindings,
    completed: ScheduleCompletedDispositions,
) -> None:
    if not (
        events.revision
        == triggers.revision
        == completed.revision
        == completed.main_bindings.revision
        == SCHEDULE_EVENTS_REVISION
    ):
        raise ScheduleSnapshotIntegrityError("Scheduler segments were not read at one revision")
    by_id = {event.event_id: event for event in events.events}
    if len(by_id) != len(events.events):
        raise ScheduleSnapshotIntegrityError("Scheduler inventory repeats an event ID")
    work = {
        (
            event.event_id,
            event.schedule_id,
            event.version,
            event.logical_date,
            event.kind,
            event.trigger_id + "@1",
        )
        for event in events.events
        if event.kind in {"INTENT", "CLAIM"} and event.trigger_id is not None
    }
    for segment, bindings in (
        ("trigger", triggers.bindings),
        ("Main admission", completed.main_bindings.bindings),
    ):
        identities = {
            (
                binding.event_id,
                binding.schedule_id,
                binding.version,
                binding.logical_date,
                binding.kind,
                binding.trigger_ref,
            )
            for binding in bindings
        }
        if identities != work or len(bindings) != len(work):
            raise ScheduleSnapshotIntegrityError(
                f"Scheduler {segment} bindings do not cover exactly the INTENT/CLAIM events"
            )
    work_by_id = {
        event.event_id: (event.schedule_id, event.version, event.logical_date)
        for event in events.events
        if event.kind in {"INTENT", "CLAIM"}
    }
    for status, dispositions in (
        ("COMPLETED", completed.dispositions),
        ("TERMINAL_FAILURE", completed.terminal_failures),
    ):
        expected = {
            (event.event_id, event.schedule_id, event.version, event.logical_date)
            for event in events.events
            if event.kind == "DISPOSITION" and event.disposition_status == status
        }
        observed = {
            (item.event_id, item.schedule_id, item.version, item.logical_date)
            for item in dispositions
        }
        if (
            observed != expected
            or len(dispositions) != len(expected)
            or any(
                item.work_event_id >= item.event_id
                or work_by_id.get(item.work_event_id)
                != (item.schedule_id, item.version, item.logical_date)
                for item in dispositions
            )
        ):
            raise ScheduleSnapshotIntegrityError(
                f"Scheduler {status} evidence does not cover exactly its disposition events"
            )
    expected_receipts = {
        (event.event_id, event.matched_publication_origin)
        for event in events.events
        if event.kind == "RECEIPT" and event.matched_publication_origin is not None
    }
    observed_receipts = {
        (receipt.event_id, receipt.original_event_id) for receipt in completed.matched_receipts
    }
    if observed_receipts != expected_receipts or len(completed.matched_receipts) != len(
        expected_receipts
    ):
        raise ScheduleSnapshotIntegrityError(
            "Scheduler matched receipt evidence does not cover exactly its publication receipts"
        )
    for receipt_id, origin_id in observed_receipts:
        origin = by_id.get(origin_id)
        receipt_event = by_id[receipt_id]
        if (
            origin is None
            or origin_id >= receipt_id
            or origin.kind not in {"INTENT", "CLAIM", "DISPOSITION"}
            or (origin.schedule_id, origin.version, origin.logical_date)
            != (receipt_event.schedule_id, receipt_event.version, receipt_event.logical_date)
        ):
            raise ScheduleSnapshotIntegrityError(
                f"matched receipt {receipt_id} does not close over its original event"
            )


def _schedule_inventory_sha256(inventory: ScheduleEventInventory) -> str:
    sequence = inventory.sequence
    return canonical_digest(
        {
            "revision": inventory.revision,
            "sequence": {
                "last_value": sequence.last_value,
                "is_called": sequence.is_called,
                "max_event_id": sequence.max_event_id,
                "next_event_id": sequence.next_event_id,
            },
            "definitions": [
                {
                    "schedule_id": definition.schedule_id,
                    "version": definition.version,
                    "content_hash": definition.content_hash,
                    "registered_at": definition.registered_at.isoformat(),
                }
                for definition in inventory.definitions.records
            ],
            "events": [
                {
                    "event_id": event.event_id,
                    "schedule_id": event.schedule_id,
                    "version": event.version,
                    "logical_date": (
                        None if event.logical_date is None else event.logical_date.isoformat()
                    ),
                    "kind": event.kind,
                    "batch_id": event.batch_id,
                    "trigger_id": event.trigger_id,
                    "recorded_at": event.recorded_at.isoformat(),
                    "payload_hash": event.payload_hash,
                }
                for event in inventory.events
            ],
        }
    )


def _read_schedule_completed_dispositions(
    connection: Connection,
    cas: LocalCAS,
    bindings: ScheduleMainBindings,
    main_history: MonitoringMainHistoryIntegrity,
    source_admission_timezone: ZoneInfo | None,
) -> ScheduleCompletedDispositions:
    if bindings.revision != main_history.revision:
        raise ScheduleCompletedDispositionIntegrityError(
            "Scheduler dispositions and Main history were not read at one revision"
        )
    _require_complete_history_tables(
        connection,
        "workflow",
        ["schedule_definitions", "schedule_events", "transitions"],
        error=ScheduleCompletedDispositionIntegrityError,
    )
    revision, saved = _read_schedule_definitions(
        connection,
        ScheduleCompletedDispositionIntegrityError,
        "Schedule completed dispositions",
    )
    if revision != bindings.revision:
        raise ScheduleCompletedDispositionIntegrityError(
            "schedule revision changed during completed disposition verification"
        )
    work: dict[tuple[str, int, date], VerifiedScheduleMainBinding] = {}
    for binding in bindings.bindings:
        key = (binding.schedule_id, binding.version, binding.logical_date)
        if key in work:
            raise ScheduleCompletedDispositionIntegrityError(
                f"schedule {binding.schedule_id!r} version {binding.version} reuses a work date"
            )
        work[key] = binding
    records: dict[str, VerifiedMonitoringMainRecord] = {}
    for record in main_history.records:
        if record.trigger_id in records:
            raise ScheduleCompletedDispositionIntegrityError(
                f"Main history repeats Trigger {record.trigger_id!r}"
            )
        records[record.trigger_id] = record
    verified: list[VerifiedScheduleCompletedDisposition] = []
    terminal_failures: list[VerifiedScheduleTerminalFailureDisposition] = []
    receipts: list[VerifiedScheduleMatchedReceipt] = []
    final_days: set[tuple[str, int, date]] = set()
    for schedule_id in saved:
        for definition, registered_at in saved[schedule_id]:
            previous: dict[int, _ScheduleEventRow] = {}
            for row in ScheduleStore.events(connection, definition):
                try:
                    event = _normalize_schedule_event(row, definition, registered_at)
                except ScheduleEventIntegrityError as exc:
                    raise ScheduleCompletedDispositionIntegrityError(str(exc)) from exc
                except (KeyError, TypeError) as exc:
                    raise ScheduleCompletedDispositionIntegrityError(
                        f"schedule {schedule_id!r} version {definition.version} event is malformed"
                    ) from exc
                if event.kind == "RECEIPT" and event.payload.get("status") == "MATCHED":
                    if event.logical_date is None:
                        raise ScheduleCompletedDispositionIntegrityError(
                            "MATCHED receipt lacks date"
                        )
                    receipt = _verify_schedule_matched_receipt(
                        connection,
                        cas,
                        source_admission_timezone,
                        event,
                        definition,
                        previous.get(event.payload["original_event_id"]),
                        work.get((schedule_id, definition.version, event.logical_date)),
                        records,
                    )
                    if receipt is not None:
                        receipts.append(receipt)
                if event.event_id in previous:
                    raise ScheduleCompletedDispositionIntegrityError("duplicate Scheduler event ID")
                previous[event.event_id] = event
                if event.kind != "DISPOSITION":
                    continue
                status = event.payload.get("status")
                if status not in {"COMPLETED", "TERMINAL_FAILURE"}:
                    continue
                day = event.logical_date
                if day is None:
                    raise ScheduleCompletedDispositionIntegrityError(
                        f"schedule event {event.event_id} {status} disposition has no date"
                    )
                key = (schedule_id, definition.version, day)
                if key in final_days:
                    raise ScheduleCompletedDispositionIntegrityError(
                        f"schedule event {event.event_id} repeats a {status} disposition"
                    )
                final_days.add(key)
                if status == "COMPLETED":
                    verified.append(
                        _verify_completed_disposition(event, day, work.get(key), records)
                    )
                else:
                    terminal_failures.append(
                        _verify_terminal_failure_disposition(
                            connection, event, day, work.get(key), records
                        )
                    )
    return ScheduleCompletedDispositions(
        revision,
        tuple(verified),
        main_bindings=bindings,
        main_history_sha256=main_history.sha256,
        matched_receipts=tuple(receipts),
        terminal_failures=tuple(terminal_failures),
        main_history=main_history,
    )


_MATCHED_RECEIPT_PUBLICATION_KEYS = (
    "monitoring_ref",
    "main_completion_id",
    "decision_ref",
)


def _verify_schedule_matched_receipt(
    connection: Connection,
    cas: LocalCAS,
    source_admission_timezone: ZoneInfo | None,
    event: _ScheduleEventRow,
    definition: ScheduleDefinition,
    origin: _ScheduleEventRow | None,
    binding: VerifiedScheduleMainBinding | None,
    main_records: Mapping[str, VerifiedMonitoringMainRecord],
) -> VerifiedScheduleMatchedReceipt | None:
    """Bind an optional reconcile publication snapshot without inventing old refs."""
    payload = event.payload
    if (
        origin is None
        or origin.event_id >= event.event_id
        or origin.logical_date != event.logical_date
        or origin.kind not in {"INTENT", "CLAIM", "DISPOSITION"}
        or (origin.kind == "DISPOSITION" and not isinstance(origin.payload.get("comparison"), dict))
    ):
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt lacks its exact earlier origin"
        )
    if origin.kind == "DISPOSITION":
        _require_matched_comparison_status(origin, definition)
    if not any(key in payload for key in _MATCHED_RECEIPT_PUBLICATION_KEYS):
        return None
    if ("monitoring_ref" in payload) != ("main_completion_id" in payload):
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt parent publication "
            "references are not paired"
        )
    if "decision_ref" in payload and "monitoring_ref" not in payload:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt decision_ref has no "
            "parent publication references"
        )
    run_id = _completed_disposition_text(payload["run_id"], "run_id", event.event_id)
    if origin.kind == "DISPOSITION":
        expected_run, request_id, expected_trigger = _verify_matched_comparison(
            connection,
            cas,
            source_admission_timezone,
            origin,
        )
    else:
        if (
            binding is None
            or binding.event_id != origin.event_id
            or binding.run_id is None
            or binding.request_id is None
        ):
            raise ScheduleCompletedDispositionIntegrityError(
                f"schedule event {event.event_id} MATCHED receipt has no verified work entry"
            )
        expected_run, request_id, expected_trigger = (
            binding.run_id,
            binding.request_id,
            binding.trigger_ref,
        )
    monitoring_ref = _completed_disposition_ref(
        payload["monitoring_ref"], "monitoring_ref", event.event_id
    )
    completion_id = _completed_disposition_text(
        payload["main_completion_id"], "main_completion_id", event.event_id
    )
    if expected_run != run_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt run differs from the "
            "verified Main admission"
        )
    trigger_ref = monitoring_ref["object_id"] + "@" + monitoring_ref["version"]
    if trigger_ref != expected_trigger:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt monitoring_ref differs "
            "from the verified work Trigger"
        )
    record = main_records.get(monitoring_ref["object_id"])
    if record is None:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt has no verified Main publication"
        )
    if record.state != "PUBLISHED":
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt does not bind a published "
            "Main request"
        )
    if record.parent_run_id != run_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt binds a different published Main run"
        )
    if record.parent_request_id != request_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt binds a different published "
            "Main request"
        )
    if record.parent_completion_id != completion_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt main_completion_id differs "
            "from the published Main completion"
        )
    if not record.parent_confirmed:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt lacks confirmed Main T02 completion"
        )
    if "decision_ref" in payload:
        _verify_matched_child_publication(event, record)
    return VerifiedScheduleMatchedReceipt(
        event.event_id,
        origin.event_id,
        canonical_digest({"receipt": payload, "origin": origin.payload}),
    )


def _verify_matched_child_publication(
    event: _ScheduleEventRow, record: VerifiedMonitoringMainRecord
) -> None:
    decision_ref = _completed_disposition_ref(
        event.payload["decision_ref"], "decision_ref", event.event_id
    )
    if decision_ref["version"] != "1":
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt decision_ref has an unknown version"
        )
    if (
        record.child_state != "PUBLISHED"
        or record.decision_id is None
        or record.child_publication_id is None
    ):
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt does not bind a published "
            "child Decision"
        )
    if decision_ref["object_id"] != record.decision_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt decision_ref differs from "
            "the published child Decision"
        )
    if not record.child_confirmed:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} MATCHED receipt lacks confirmed Decision "
            "T02 completion"
        )


def _require_matched_comparison_status(
    origin: _ScheduleEventRow, definition: ScheduleDefinition
) -> None:
    status = origin.payload["status"]
    expected_status = {
        "SKIP": "SKIPPED_POLICY",
        "RECONCILE": "RECONCILED_NO_ADMISSION",
        "RUN_LATEST": "SKIPPED_SUPERSEDED",
    }.get(definition.catch_up_policy)
    if status != "EXPIRED" and status != expected_status:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {origin.event_id} comparison does not match its disposition policy"
        )


def _verify_matched_comparison(
    connection: Connection,
    cas: LocalCAS,
    source_admission_timezone: ZoneInfo | None,
    origin: _ScheduleEventRow,
) -> tuple[str, str, str]:
    comparison = origin.payload["comparison"]
    if set(comparison) != {"command", "budget", "trigger_id", "intake", "checked_at"}:
        raise ScheduleCompletedDispositionIntegrityError("MATCHED comparison fields differ")
    command = comparison["command"]
    trigger_id = comparison["trigger_id"]
    if not isinstance(trigger_id, str) or not trigger_id or not isinstance(command, dict):
        raise ScheduleCompletedDispositionIntegrityError("MATCHED comparison command is invalid")
    reference = {"object_id": trigger_id, "version": "1"}
    key = main_intake(trigger_id, "MAIN")
    if command.get("trigger_ref") != reference or comparison["intake"] != key:
        raise ScheduleCompletedDispositionIntegrityError("MATCHED comparison Trigger differs")
    if source_admission_timezone is None:
        raise ScheduleCompletedDispositionIntegrityError("MATCHED comparison lacks source timezone")
    _schedule_event_instant(comparison["checked_at"], "comparison checked_at")
    history = _monitoring_main_history_reader(cas)
    try:
        budget = ExecutionPolicy(**comparison["budget"])
        admitted = history.parse_command(command).model_dump(mode="json")
        run = (
            connection.execute(
                text("SELECT * FROM workflow.runs WHERE intake_key=:key"), {"key": key}
            )
            .mappings()
            .one_or_none()
        )
        if run is None:
            raise ScheduleCompletedDispositionIntegrityError("MATCHED comparison has no Main run")
        run_id, request_id = _verify_schedule_main_admission(
            connection,
            history,
            run,
            event_id=origin.event_id,
            kind=origin.kind,
            reference=reference,
            command=command,
            admitted_command=admitted,
            budget=budget,
            claim_run_id=None,
            source_admission_timezone=source_admission_timezone,
        )
    except (TypeError, ValueError, SQLAlchemyError) as exc:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {origin.event_id} MATCHED comparison does not bind its Main admission"
        ) from exc
    return run_id, request_id, trigger_id + "@1"


def _verify_completed_disposition(
    event: _ScheduleEventRow,
    day: date,
    binding: VerifiedScheduleMainBinding | None,
    main_records: Mapping[str, VerifiedMonitoringMainRecord],
) -> VerifiedScheduleCompletedDisposition:
    payload = event.payload
    if set(payload) != _COMPLETED_DISPOSITION_KEYS:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} COMPLETED disposition fields differ "
            "from the Scheduler publication shape"
        )
    if payload["outcome"] != "NO_ACTION":
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} COMPLETED disposition is not NO_ACTION"
        )
    run_id = _completed_disposition_text(payload["run_id"], "run_id", event.event_id)
    monitoring_ref = _completed_disposition_ref(
        payload["monitoring_ref"], "monitoring_ref", event.event_id
    )
    completion_id = _completed_disposition_text(
        payload["main_completion_id"], "main_completion_id", event.event_id
    )
    decision_ref = _completed_disposition_ref(
        payload["decision_ref"], "decision_ref", event.event_id
    )
    if decision_ref["version"] != "1":
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} decision_ref has an unknown version"
        )
    if binding is None:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} COMPLETED disposition has no verified work entry"
        )
    if binding.state not in {"ADMITTED", "CLAIMED"} or binding.run_id is None:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} COMPLETED disposition binds an unsubmitted work entry"
        )
    if binding.event_id >= event.event_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} COMPLETED disposition has no earlier work entry"
        )
    if binding.run_id != run_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} run differs from the verified Main admission"
        )
    trigger_ref = monitoring_ref["object_id"] + "@" + monitoring_ref["version"]
    if trigger_ref != binding.trigger_ref:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} monitoring_ref differs from the verified work Trigger"
        )
    record = main_records.get(monitoring_ref["object_id"])
    if record is None:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} COMPLETED disposition has no verified "
            "Main publication"
        )
    main_state = record.state
    if main_state != "PUBLISHED":
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} does not bind a published Main request"
        )
    if record.parent_run_id != run_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} binds a different published Main run"
        )
    if record.parent_request_id != binding.request_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} binds a different published Main request"
        )
    if record.parent_completion_id != completion_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} main_completion_id differs from the "
            "published Main completion"
        )
    child_state = record.child_state
    if (
        child_state != "PUBLISHED"
        or record.decision_id is None
        or record.child_publication_id is None
    ):
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} does not bind a published child Decision"
        )
    if decision_ref["object_id"] != record.decision_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} decision_ref differs from the "
            "published child Decision"
        )
    if not (record.parent_confirmed and record.child_confirmed):
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} lacks confirmed Main and Decision T02 completion"
        )
    return VerifiedScheduleCompletedDisposition(
        event_id=event.event_id,
        schedule_id=event.schedule_id,
        version=event.version,
        logical_date=day,
        run_id=run_id,
        monitoring_ref=trigger_ref,
        main_completion_id=completion_id,
        decision_ref=decision_ref["object_id"] + "@" + decision_ref["version"],
        work_event_id=binding.event_id,
        work_state=binding.state,
        main_state=main_state,
        child_state=child_state,
    )


def _verify_terminal_failure_disposition(
    connection: Connection,
    event: _ScheduleEventRow,
    day: date,
    binding: VerifiedScheduleMainBinding | None,
    main_records: Mapping[str, VerifiedMonitoringMainRecord],
) -> VerifiedScheduleTerminalFailureDisposition:
    payload = event.payload
    if set(payload) != _TERMINAL_FAILURE_DISPOSITION_KEYS:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} TERMINAL_FAILURE disposition fields differ "
            "from the Scheduler failure shape"
        )
    run_id = _completed_disposition_text(payload["run_id"], "run_id", event.event_id)
    failed_run = _completed_disposition_text(payload["failed_run"], "failed_run", event.event_id)
    reason = _completed_disposition_text(payload["reason"], "reason", event.event_id)
    if reason not in _TERMINAL_FAILURE_REASONS:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} TERMINAL_FAILURE reason is not produced "
            "by the Scheduler"
        )
    if (
        binding is None
        or binding.state not in {"ADMITTED", "CLAIMED"}
        or binding.run_id is None
        or binding.request_id is None
    ):
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} TERMINAL_FAILURE disposition has no "
            "submitted work entry"
        )
    if binding.event_id >= event.event_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} TERMINAL_FAILURE disposition has no "
            "earlier work entry"
        )
    if binding.run_id != run_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} run differs from the verified Main admission"
        )
    trigger_id = _schedule_binding_trigger_id(binding, event.event_id)
    record = main_records.get(trigger_id)
    if record is None:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} TERMINAL_FAILURE disposition has no "
            "verified Main history"
        )
    if record.parent_run_id != run_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} binds a different Main run"
        )
    if record.parent_request_id != binding.request_id:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} binds a different Main request"
        )

    parent_state = _read_schedule_terminal_run_state(
        connection, run_id, MAIN_DEFINITION, event.event_id
    )
    if parent_state == "TERMINAL_FAILURE":
        if record.state != "FROZEN":
            raise ScheduleCompletedDispositionIntegrityError(
                f"schedule event {event.event_id} parent failure does not bind a frozen "
                "Main admission"
            )
        failed_stage: ScheduleFailureStage = "MAIN"
        selected_run = run_id
        transition_reason = _schedule_terminal_transition_reason(connection, run_id, event.event_id)
        expected_reason = (
            _MONITORING_TRIGGER_EXPIRED
            if transition_reason == _MONITORING_TRIGGER_EXPIRED
            else _WORKFLOW_TERMINAL_FAILURE
        )
    else:
        if (
            record.state != "PUBLISHED"
            or not record.parent_confirmed
            or parent_state != "SUCCEEDED"
        ):
            raise ScheduleCompletedDispositionIntegrityError(
                f"schedule event {event.event_id} child failure has no confirmed Main request"
            )
        if record.child_run_id is None:
            raise ScheduleCompletedDispositionIntegrityError(
                f"schedule event {event.event_id} has no recorded child Decision run"
            )
        child_state = _read_schedule_terminal_run_state(
            connection, record.child_run_id, DECISION_DEFINITION, event.event_id
        )
        if child_state != "TERMINAL_FAILURE":
            raise ScheduleCompletedDispositionIntegrityError(
                f"schedule event {event.event_id} has no terminal parent or child T02 run"
            )
        if record.child_state != "FROZEN":
            raise ScheduleCompletedDispositionIntegrityError(
                f"schedule event {event.event_id} child failure does not bind an "
                "unpublished Decision"
            )
        failed_stage = "DECISION"
        selected_run = record.child_run_id
        _schedule_terminal_transition_reason(connection, selected_run, event.event_id)
        # WorkflowRuntime.status only exposes terminal_reason for the Main parent.
        expected_reason = _WORKFLOW_TERMINAL_FAILURE

    if failed_run != selected_run:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} failed_run differs from the selected T02 run"
        )
    if reason != expected_reason:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event.event_id} reason differs from the production failed-run source"
        )
    _verify_schedule_terminal_run_requests(connection, selected_run, event.event_id)
    return VerifiedScheduleTerminalFailureDisposition(
        event_id=event.event_id,
        schedule_id=event.schedule_id,
        version=event.version,
        logical_date=day,
        run_id=run_id,
        failed_run=selected_run,
        reason=reason,
        failed_stage=failed_stage,
        work_event_id=binding.event_id,
        work_state=binding.state,
    )


def _schedule_binding_trigger_id(binding: VerifiedScheduleMainBinding, event_id: int) -> str:
    trigger_id, separator, version = binding.trigger_ref.rpartition("@")
    if not separator or not trigger_id or not version:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} work entry has no exact Trigger reference"
        )
    return trigger_id


def _read_schedule_terminal_run_state(
    connection: Connection,
    run_id: str,
    expected_definition: str,
    event_id: int,
) -> str:
    row = (
        connection.execute(
            text("SELECT definition, state FROM workflow.runs WHERE id=:id"),
            {"id": run_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} failed run is not a restored T02 run"
        )
    if row["definition"] != expected_definition:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} failed run has a different definition"
        )
    state = _completed_disposition_text(row["state"], "failed run state", event_id)
    return state


def _schedule_terminal_transition_reason(connection: Connection, run_id: str, event_id: int) -> str:
    reason = connection.scalar(
        text(
            """SELECT reason FROM workflow.transitions
            WHERE entity_id=:id AND state='TERMINAL_FAILURE'
            ORDER BY sequence DESC LIMIT 1"""
        ),
        {"id": run_id},
    )
    if not isinstance(reason, str) or not reason:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} failed run has no terminal transition"
        )
    return reason


def _verify_schedule_terminal_run_requests(
    connection: Connection, run_id: str, event_id: int
) -> None:
    requests = (
        connection.execute(
            text(
                """SELECT state, result_ref FROM workflow.requests
                WHERE run_id=:id ORDER BY step"""
            ),
            {"id": run_id},
        )
        .mappings()
        .all()
    )
    if len(requests) != 1:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} failed run has no unique request"
        )
    if requests[0]["result_ref"] is not None:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} failed run has a canonical result reference"
        )
    if requests[0]["state"] != "TERMINAL_FAILURE":
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} failed run lacks a terminal request"
        )


def _completed_disposition_text(value: object, field: str, event_id: int) -> str:
    if not isinstance(value, str) or not value:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} {field} is not a non-empty string"
        )
    return value


def _completed_disposition_ref(value: object, field: str, event_id: int) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != {"object_id", "version"}:
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} {field} is not an exact reference"
        )
    object_id = value["object_id"]
    version = value["version"]
    if (
        not isinstance(object_id, str)
        or not object_id
        or not isinstance(version, str)
        or not version
    ):
        raise ScheduleCompletedDispositionIntegrityError(
            f"schedule event {event_id} {field} is not an exact reference"
        )
    return {"object_id": object_id, "version": version}


def _misrouted_schedule_main_triggers(connection: Connection) -> set[str]:
    rows = connection.execute(
        text("""
            SELECT intake_key,
                   specification #>> '{inputs,monitoring_ref,object_id}' AS frozen_trigger,
                   specification #>> '{admission_specification,inputs,trigger_ref,object_id}'
                       AS original_trigger
              FROM workflow.runs
             WHERE definition=:definition OR specification ->> 'definition'=:definition
        """),
        {"definition": MAIN_DEFINITION},
    ).mappings()
    return {
        trigger_id
        for row in rows
        for trigger_id in (row["frozen_trigger"], row["original_trigger"])
        if trigger_id is not None and row["intake_key"] != main_intake(trigger_id, "MAIN")
    }


def _verify_schedule_main_admission(
    connection: Connection,
    history: MonitoringMainHistoryReader,
    run: RowMapping,
    *,
    event_id: int,
    kind: str,
    reference: dict[str, str],
    command: dict[str, Any],
    admitted_command: dict[str, Any],
    budget: ExecutionPolicy,
    claim_run_id: object,
    source_admission_timezone: ZoneInfo,
) -> tuple[str, str]:
    trigger_id = reference["object_id"]
    run_id = _schedule_main_text(run["id"], "run ID")
    if run["intake_key"] != main_intake(trigger_id, "MAIN"):
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} Main run has a different causal intake key"
        )
    if run["definition"] != MAIN_DEFINITION:
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} Main run has a different definition"
        )
    try:
        frozen = history.read_frozen(connection, trigger_id)
    except (IntegrityError, KeyError, TypeError, ValueError, SQLAlchemyError) as exc:
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} has no exact frozen Main admission"
        ) from exc
    if not isinstance(frozen, Mapping) or frozen.get("command") != admitted_command:
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} command differs from the frozen Main admission"
        )
    trigger = frozen.get("trigger")
    if not isinstance(trigger, Mapping) or trigger.get("trigger_ref") != reference:
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} frozen Main Trigger reference differs from its command"
        )
    expected = _schedule_main_specification(reference, command, asdict(budget))
    if run["specification"] != expected:
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} Main run specification differs from its frozen admission"
        )
    created_at = run["created_at"]
    deadline = run["deadline"]
    if (
        not isinstance(created_at, datetime)
        or not isinstance(deadline, datetime)
        or created_at.utcoffset() is None
        or deadline.utcoffset() is None
    ):
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} Main run deadline differs from its elapsed budget"
        )
    try:
        expected_deadline = created_at.astimezone(source_admission_timezone) + timedelta(
            seconds=budget.elapsed_seconds
        )
    except OverflowError as exc:
        raise ScheduleMainBindingIntegrityError(
            "Main elapsed budget exceeds timestamp range"
        ) from exc
    if deadline.astimezone(UTC) != expected_deadline.astimezone(UTC):
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} Main run deadline differs from its elapsed budget"
        )
    requests = (
        connection.execute(
            text("SELECT * FROM workflow.requests WHERE run_id=:id"),
            {"id": run_id},
        )
        .mappings()
        .all()
    )
    if len(requests) != 1:
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} Main run does not have exactly one request"
        )
    request = requests[0]
    request_id = _schedule_main_text(request["id"], "request ID")
    if (
        request["run_id"] != run["id"]
        or request["step"] != 0
        or request["operation"] != MAIN_OPERATION
    ):
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} Main request has a different run, step or operation"
        )
    if request["specification"] != expected:
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} Main request specification differs from its admitted run"
        )
    if kind == "CLAIM" and _schedule_main_text(claim_run_id, "claim run ID") != run_id:
        raise ScheduleMainBindingIntegrityError(
            f"schedule event {event_id} claim run ID differs from its exact Main run"
        )
    return run_id, request_id


def _schedule_main_specification(
    reference: dict[str, str],
    command: dict[str, Any],
    budget: dict[str, Any],
) -> dict[str, Any]:
    admission = {
        "value": 0,
        "policy": budget,
        "environment": "TEST",
        "definition": MAIN_DEFINITION,
        "inputs": command,
    }
    return {
        **admission,
        "inputs": {"monitoring_ref": reference},
        "admission_specification": admission,
    }


def _schedule_main_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ScheduleMainBindingIntegrityError(f"schedule Main {field} is not a non-empty string")
    return value


def _schedule_trigger_input(
    row: Mapping[str, Any], definition: ScheduleDefinition
) -> tuple[int, str, date, dict[str, str]]:
    event_id = _schedule_trigger_positive_int(row.get("event_id"), "event_id")
    if (row.get("schedule_id"), row.get("version")) != (
        definition.schedule_id,
        definition.version,
    ):
        raise ScheduleTriggerIntegrityError(
            f"schedule event {event_id} belongs to a different frozen definition"
        )
    kind = _schedule_trigger_text(row.get("kind"), "kind")
    if kind not in {"INTENT", "CLAIM"}:
        raise ScheduleTriggerIntegrityError(f"schedule event {event_id} is not a work entry")
    day = row.get("logical_date")
    if not isinstance(day, date) or isinstance(day, datetime):
        raise ScheduleTriggerIntegrityError(f"schedule event {event_id} has no exact logical date")
    if not definition.first_date <= day <= definition.last_date:
        raise ScheduleTriggerIntegrityError(
            f"schedule event {event_id} date {day.isoformat()} is outside its frozen definition"
        )
    trigger_id = _schedule_trigger_text(row.get("trigger_id"), "trigger identity")
    payload = row.get("payload")
    if not isinstance(payload, Mapping):
        raise ScheduleTriggerIntegrityError(f"schedule event {event_id} payload is not an object")
    command = payload.get("command")
    if not isinstance(command, Mapping):
        raise ScheduleTriggerIntegrityError(f"schedule event {event_id} has no frozen command")
    reference = command.get("trigger_ref")
    if not isinstance(reference, Mapping) or set(reference) != {"object_id", "version"}:
        raise ScheduleTriggerIntegrityError(
            f"schedule event {event_id} has no exact Trigger reference"
        )
    object_id = reference.get("object_id")
    version = reference.get("version")
    if not isinstance(object_id, str) or not object_id:
        raise ScheduleTriggerIntegrityError(
            f"schedule event {event_id} Trigger reference has no object ID"
        )
    if not isinstance(version, str) or not version:
        raise ScheduleTriggerIntegrityError(
            f"schedule event {event_id} Trigger reference has no exact version"
        )
    if object_id != trigger_id:
        raise ScheduleTriggerIntegrityError(
            f"schedule event {event_id} Trigger column differs from its frozen command"
        )
    return event_id, kind, day, {"object_id": object_id, "version": version}


def _schedule_trigger_positive_int(value: object, field: str) -> int:
    if type(value) is not int or value <= 0:
        raise ScheduleTriggerIntegrityError(f"schedule trigger {field} is not a positive integer")
    return value


def _schedule_trigger_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ScheduleTriggerIntegrityError(f"schedule trigger {field} is not a non-empty string")
    return value


def _schedule_trigger_instant(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise ScheduleTriggerIntegrityError(f"schedule trigger {field} is not an ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ScheduleTriggerIntegrityError(
            f"schedule trigger {field} is not an ISO timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ScheduleTriggerIntegrityError(f"schedule trigger {field} is not a zoned timestamp")
    return parsed.astimezone(UTC)


def _read_schedule_definitions(
    connection: Connection,
    error: type[ValueError],
    subject: str,
) -> tuple[str, dict[str, tuple[tuple[ScheduleDefinition, datetime], ...]]]:
    """Read and validate every frozen schedule version through the Owner."""
    _require_read_only_snapshot(connection, error, subject)
    revision = _require_supported_revision(
        connection,
        frozenset({SCHEDULE_EVENTS_REVISION}),
        error,
        subject,
    )
    _require_schedule_definitions_table(connection, error)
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
    saved: dict[str, tuple[tuple[ScheduleDefinition, datetime], ...]] = {}
    for schedule_id in schedule_ids:
        if not isinstance(schedule_id, str) or not schedule_id:
            raise error("schedule_id is not a non-empty string")
        if schedule_id in seen:
            raise error(f"schedule {schedule_id!r} is enumerated twice")
        seen.add(schedule_id)
        try:
            saved_versions = ScheduleStore.definitions(connection, schedule_id)
        except (TypeError, ValueError) as exc:
            raise error(
                f"schedule {schedule_id!r} failed the Scheduler Owner integrity read"
            ) from exc
        if not saved_versions:
            raise error(f"schedule {schedule_id!r} was enumerated but has no definition")
        versions: set[int] = set()
        for definition, _ in saved_versions:
            if definition.schedule_id != schedule_id:
                raise error(f"schedule {schedule_id!r} returned a different schedule ID")
            if definition.version in versions:
                raise error(f"schedule {schedule_id!r} version {definition.version} is duplicated")
            versions.add(definition.version)
        saved[schedule_id] = tuple(saved_versions)
    return revision, saved


_SCHEDULE_EVENT_KINDS = frozenset(
    {
        "TICK",
        "BATCH_OPEN",
        "BATCH_DATE",
        "BATCH_CLOSE",
        "INTENT",
        "CLAIM",
        "RECEIPT",
        "DISPOSITION",
    }
)
_SCHEDULE_NULL_DATE_KINDS = frozenset({"TICK", "BATCH_OPEN", "BATCH_CLOSE"})
_SCHEDULE_ABSENCE_STATUSES = frozenset(
    {
        "EXPIRED",
        "SKIPPED_POLICY",
        "SKIPPED_SUPERSEDED",
        "RECONCILED_NO_ADMISSION",
    }
)
_SCHEDULE_FINAL_STATUSES = _SCHEDULE_ABSENCE_STATUSES | {"CLOSED", "COMPLETED", "TERMINAL_FAILURE"}
_SCHEDULE_DISPOSITION_STATUSES = _SCHEDULE_FINAL_STATUSES | {
    "BLOCKED",
    "CONFLICT",
    "WAITING",
}
_SCHEDULE_RECEIPT_STATUSES = frozenset({"MATCHED", "ABSENT_AT_CHECK", "CONFLICT"})


@dataclass(frozen=True)
class _ScheduleEventRow:
    event_id: int
    schedule_id: str
    version: int
    logical_date: date | None
    kind: str
    batch_id: int | None
    trigger_id: str | None
    recorded_at: datetime
    payload: dict[str, Any]


def _normalize_schedule_event(
    row: Mapping[str, Any],
    definition: ScheduleDefinition,
    registered_at: datetime,
) -> _ScheduleEventRow:
    event_id = _schedule_event_positive_int(row["event_id"], "event_id")
    schedule_id = _schedule_event_text(row["schedule_id"], "schedule_id")
    if schedule_id != definition.schedule_id:
        raise ScheduleEventIntegrityError(
            f"schedule event {event_id} belongs to a different schedule"
        )
    version = _schedule_event_positive_int(row["version"], "version")
    if version != definition.version:
        raise ScheduleEventIntegrityError(
            f"schedule event {event_id} belongs to a different version"
        )
    kind = _schedule_event_text(row["kind"], "kind")
    if kind not in _SCHEDULE_EVENT_KINDS:
        raise ScheduleEventIntegrityError(f"schedule event {event_id} has unknown kind {kind!r}")
    logical_date = _schedule_event_logical_date(row["logical_date"], kind, definition)
    batch_id = _schedule_event_optional_positive_int(row["batch_id"], "batch_id")
    trigger_id = _schedule_event_optional_text(row["trigger_id"], "trigger_id")
    payload = row["payload"]
    if not isinstance(payload, dict):
        raise ScheduleEventIntegrityError(f"schedule event {event_id} payload is not an object")
    recorded_at = _schedule_event_recorded_at(row["recorded_at"])
    if recorded_at < registered_at:
        raise ScheduleEventIntegrityError(
            f"schedule event {event_id} predates its definition registration"
        )
    _verify_schedule_payload(
        kind,
        cast(dict[str, Any], payload),
        logical_date,
        batch_id,
        trigger_id,
        definition,
        event_id,
    )
    return _ScheduleEventRow(
        event_id,
        schedule_id,
        version,
        logical_date,
        kind,
        batch_id,
        trigger_id,
        recorded_at,
        cast(dict[str, Any], payload),
    )


def _verify_schedule_payload(
    kind: str,
    payload: dict[str, Any],
    logical_date: date | None,
    batch_id: int | None,
    trigger_id: str | None,
    definition: ScheduleDefinition,
    event_id: int,
) -> None:
    if kind in {"INTENT", "CLAIM"}:
        if trigger_id is None:
            raise ScheduleEventIntegrityError(f"schedule event {event_id} has no trigger identity")
    elif trigger_id is not None:
        raise ScheduleEventIntegrityError(
            f"schedule event {event_id} has an unexpected trigger identity"
        )
    if kind in {"BATCH_DATE", "BATCH_CLOSE"}:
        if batch_id is None:
            raise ScheduleEventIntegrityError(f"schedule event {event_id} has no batch identity")
    elif batch_id is not None and kind != "INTENT":
        raise ScheduleEventIntegrityError(
            f"schedule event {event_id} has an unexpected batch identity"
        )
    if kind == "TICK":
        _require_schedule_payload_keys(payload, {"tick_at"}, event_id)
        _schedule_event_instant(payload["tick_at"], "tick_at")
        return
    if kind == "BATCH_OPEN":
        _require_schedule_payload_keys(payload, {"tick_at"}, event_id)
        _schedule_event_instant(payload["tick_at"], "tick_at")
        return
    if kind == "BATCH_DATE":
        if payload:
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} batch date payload is not empty"
            )
        return
    if kind == "BATCH_CLOSE":
        _require_schedule_payload_keys(payload, {"reason"}, event_id)
        reason = payload["reason"]
        if not isinstance(reason, str) or reason not in {
            "SELECTED",
            "NO_ELIGIBLE_PERIOD",
        }:
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} has an unknown batch close reason"
            )
        return
    if kind in {"INTENT", "CLAIM"}:
        expected = {"command", "budget", "admit_before"}
        if kind == "CLAIM":
            expected.add("run_id")
        _require_schedule_payload_keys(payload, expected, event_id)
        command = payload["command"]
        if not isinstance(command, dict):
            raise ScheduleEventIntegrityError(f"schedule event {event_id} command is not an object")
        trigger_ref = command.get("trigger_ref")
        if not isinstance(trigger_ref, dict):
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} has no exact trigger reference"
            )
        object_id = trigger_ref.get("object_id")
        if not isinstance(object_id, str) or not object_id:
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} trigger reference has no object ID"
            )
        if object_id != trigger_id:
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} trigger column differs from its command"
            )
        if not isinstance(payload["budget"], dict):
            raise ScheduleEventIntegrityError(f"schedule event {event_id} budget is not an object")
        if logical_date is None:
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} work entry has no logical date"
            )
        deadline = _schedule_event_instant(payload["admit_before"], "admit_before")
        due_at = definition.due_at(logical_date)
        seconds = (
            definition.on_time_seconds
            if _schedule_uses_normal_window(kind, definition)
            else definition.catch_up_seconds
        )
        if deadline != due_at + timedelta(seconds=seconds):
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} admission deadline is outside its frozen period"
            )
        if kind == "CLAIM":
            run_id = payload["run_id"]
            if not isinstance(run_id, str) or not run_id:
                raise ScheduleEventIntegrityError(f"schedule event {event_id} claim has no run ID")
        return
    if kind == "RECEIPT":
        status = payload.get("status")
        if not isinstance(status, str) or status not in _SCHEDULE_RECEIPT_STATUSES:
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} receipt has an unknown status"
            )
        references = [key for key in ("original_event_id", "intent_event_id") if key in payload]
        if len(references) != 1:
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} receipt must reference exactly one origin"
            )
        origin = references[0]
        _schedule_event_positive_int(payload[origin], origin)
        keys = {"status", origin}
        if status == "CONFLICT" and origin == "original_event_id":
            _require_schedule_payload_keys(payload, keys, event_id)
            return
        keys.add("checked_at")
        _schedule_event_instant(payload.get("checked_at"), "checked_at")
        if status == "ABSENT_AT_CHECK":
            if origin == "original_event_id":
                keys.add("run_id")
                if payload.get("run_id") is not None:
                    raise ScheduleEventIntegrityError("absent receipt has a run ID")
            _require_schedule_payload_keys(payload, keys, event_id)
        elif status == "MATCHED" and origin == "original_event_id":
            _schedule_event_text(payload.get("run_id"), "receipt run_id")
            keys.add("run_id")
            if (
                not keys
                <= payload.keys()
                <= keys | {"monitoring_ref", "main_completion_id", "decision_ref"}
            ):
                raise ScheduleEventIntegrityError("matched receipt fields differ from its contract")
        else:
            raise ScheduleEventIntegrityError("schedule receipt status does not match its origin")
        return
    status = payload.get("status")
    if not isinstance(status, str) or status not in _SCHEDULE_DISPOSITION_STATUSES:
        raise ScheduleEventIntegrityError(
            f"schedule event {event_id} disposition has an unknown status"
        )
    if status in {"COMPLETED", "TERMINAL_FAILURE", "WAITING"}:
        run_id = payload.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise ScheduleEventIntegrityError(
                f"schedule event {event_id} disposition has no run ID"
            )


def _schedule_uses_normal_window(kind: str, definition: ScheduleDefinition) -> bool:
    return kind == "INTENT" and definition.catch_up_policy in {"SKIP", "RECONCILE"}


def _require_schedule_payload_keys(
    payload: dict[str, Any], expected: set[str], event_id: int
) -> None:
    if set(payload) != expected:
        raise ScheduleEventIntegrityError(
            f"schedule event {event_id} payload keys differ from the frozen contract"
        )


def _verify_schedule_version_events(
    events: list[_ScheduleEventRow], definition: ScheduleDefinition
) -> None:
    previous_id = 0
    last_tick: datetime | None = None
    open_batch: int | None = None
    batch_tick: datetime | None = None
    batch_members: list[_ScheduleEventRow] = []
    selected: _ScheduleEventRow | None = None
    accepting_members = False
    final_days: set[date | None] = set()
    for event in events:
        if event.event_id <= previous_id:
            raise ScheduleEventIntegrityError(
                f"schedule event {event.event_id} is not in strict identity order"
            )
        previous_id = event.event_id
        if accepting_members and event.kind != "BATCH_DATE":
            if not batch_members:
                raise ScheduleEventIntegrityError("schedule opens an empty batch")
            accepting_members = False
        if event.kind == "TICK":
            tick_at = _schedule_event_instant(event.payload["tick_at"], "tick_at")
            if event.recorded_at < tick_at:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} was recorded before its tick"
                )
            if last_tick is not None and tick_at < last_tick:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} tick moved backwards"
                )
            last_tick = tick_at
        elif event.kind == "BATCH_OPEN":
            tick_at = _schedule_event_instant(event.payload["tick_at"], "tick_at")
            if event.recorded_at < tick_at:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} batch predates its tick"
                )
            if tick_at != last_tick:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} batch does not bind the latest tick"
                )
            if open_batch is not None:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} opens a second batch"
                )
            open_batch = event.event_id
            batch_tick = tick_at
            if definition.catch_up_policy != "RUN_LATEST":
                raise ScheduleEventIntegrityError("schedule opens a batch outside RUN_LATEST")
            batch_members = []
            selected = None
            accepting_members = True
        elif event.kind == "BATCH_DATE":
            if open_batch is None or event.batch_id != open_batch or not accepting_members:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} is outside its open batch"
                )
            day = event.logical_date
            if day is None or batch_tick is None:
                raise ScheduleEventIntegrityError(
                    "schedule batch member has no date or opening tick"
                )
            window_end = definition.due_at(day) + timedelta(seconds=definition.on_time_seconds)
            if batch_tick < window_end or day in final_days:
                raise ScheduleEventIntegrityError(
                    "schedule batch member had not missed its normal window or was already final"
                )
            batch_members.append(event)
        elif event.kind == "INTENT" and event.batch_id is not None:
            if open_batch is None or event.batch_id != open_batch:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} claims a closed or foreign batch"
                )
            if selected is not None:
                raise ScheduleEventIntegrityError("schedule batch has more than one selection")
            _verify_schedule_batch_intent(final_days, event, batch_members)
            selected = event
        elif event.kind == "BATCH_CLOSE":
            if open_batch is None or event.batch_id != open_batch:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} closes a foreign batch"
                )
            _verify_schedule_batch_close(
                final_days,
                event,
                batch_members,
                selected,
            )
            open_batch = None
        elif event.kind == "DISPOSITION" and event.payload["status"] in _SCHEDULE_FINAL_STATUSES:
            final_days.add(event.logical_date)
    if open_batch is not None and not batch_members:
        raise ScheduleEventIntegrityError("schedule opens an empty batch")


def _verify_schedule_batch_intent(
    final_days: set[date | None],
    intent: _ScheduleEventRow,
    members: list[_ScheduleEventRow],
) -> None:
    if not members:
        raise ScheduleEventIntegrityError(f"schedule event {intent.event_id} has no batch members")
    member_days = {member.logical_date for member in members}
    if intent.logical_date not in member_days:
        raise ScheduleEventIntegrityError(
            f"schedule event {intent.event_id} is not a member of its batch"
        )
    for member in members:
        if member.logical_date is None or intent.logical_date is None:
            raise ScheduleEventIntegrityError(
                f"schedule event {intent.event_id} has an undated batch member"
            )
        if member.logical_date <= intent.logical_date:
            continue
        if member.logical_date not in final_days:
            raise ScheduleEventIntegrityError(
                f"schedule event {intent.event_id} selects before later members settle"
            )


def _verify_schedule_batch_close(
    final_days: set[date | None],
    close: _ScheduleEventRow,
    members: list[_ScheduleEventRow],
    selected: _ScheduleEventRow | None,
) -> None:
    if not members:
        raise ScheduleEventIntegrityError(f"schedule event {close.event_id} closes an empty batch")
    if (selected is not None) != (close.payload["reason"] == "SELECTED"):
        raise ScheduleEventIntegrityError(
            f"schedule event {close.event_id} close reason differs from its selection"
        )
    for member in members:
        if member.logical_date is None:
            raise ScheduleEventIntegrityError(
                f"schedule event {close.event_id} has an undated batch member"
            )
        if selected is not None and member.logical_date == selected.logical_date:
            continue
        if member.logical_date not in final_days:
            raise ScheduleEventIntegrityError(
                f"schedule event {close.event_id} closes before its members settle"
            )


def _verify_schedule_scope_identity(events: list[_ScheduleEventRow]) -> None:
    event_ids: set[int] = set()
    work_dates: set[tuple[str, date]] = set()
    work_triggers: set[str] = set()
    batch_dates: set[tuple[str, date]] = set()
    for event in events:
        if event.event_id in event_ids:
            raise ScheduleEventIntegrityError(
                f"schedule event {event.event_id} identity is duplicated or out of order"
            )
        event_ids.add(event.event_id)
        if event.kind in {"INTENT", "CLAIM"}:
            if event.logical_date is None or event.trigger_id is None:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} work entry is incomplete"
                )
            key = (event.schedule_id, event.logical_date)
            if key in work_dates:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} reuses a logical work date"
                )
            if event.trigger_id in work_triggers:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} reuses a trigger identity"
                )
            work_dates.add(key)
            work_triggers.add(event.trigger_id)
        elif event.kind == "BATCH_DATE":
            if event.logical_date is None:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} batch member has no date"
                )
            key = (event.schedule_id, event.logical_date)
            if key in batch_dates:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} reuses a batch date"
                )
            batch_dates.add(key)


def _verify_schedule_receipts(events: list[_ScheduleEventRow]) -> None:
    by_id = {event.event_id: event for event in events}
    for event in events:
        if event.kind != "RECEIPT":
            continue
        payload = event.payload
        if "original_event_id" in payload:
            target = by_id.get(payload["original_event_id"])
            if target is None or target.event_id >= event.event_id:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} receipt origin is not earlier"
                )
            if target.schedule_id != event.schedule_id or target.version != event.version:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} receipt crosses a schedule version"
                )
            if target.kind not in {"DISPOSITION", "INTENT", "CLAIM"}:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} receipt origin is not a "
                    "disposition or work entry"
                )
            if target.kind == "DISPOSITION" and not isinstance(
                target.payload.get("comparison"), dict
            ):
                raise ScheduleEventIntegrityError("schedule receipt disposition has no comparison")
        else:
            target = by_id.get(payload["intent_event_id"])
            if target is None or target.event_id >= event.event_id:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} receipt intent is not earlier"
                )
            if target.schedule_id != event.schedule_id or target.version != event.version:
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} receipt intent crosses a schedule version"
                )
            if target.kind != "INTENT":
                raise ScheduleEventIntegrityError(
                    f"schedule event {event.event_id} receipt intent is not an INTENT"
                )
        if target.logical_date != event.logical_date:
            raise ScheduleEventIntegrityError(
                f"schedule event {event.event_id} receipt origin has a different date"
            )


def _verify_schedule_dispositions(
    events: list[_ScheduleEventRow], definition: ScheduleDefinition
) -> None:
    work_by_day: dict[int, _ScheduleEventRow] = {}
    final_days: set[int] = set()
    first_unfinished = definition.first_date.toordinal()
    for event in events:
        if event.logical_date is None:
            continue
        day = event.logical_date.toordinal()
        if event.kind in {"INTENT", "CLAIM"}:
            if day in final_days:
                raise ScheduleEventIntegrityError(
                    "schedule authorizes work after final disposition"
                )
            if definition.catch_up_policy == "RUN_ALL" and day > first_unfinished:
                raise ScheduleEventIntegrityError(
                    "RUN_ALL work precedes an earlier final disposition"
                )
            work_by_day[day] = event
            continue
        if event.kind != "DISPOSITION":
            continue
        if day in final_days:
            raise ScheduleEventIntegrityError("schedule changes a final disposition")
        status = event.payload["status"]
        work = work_by_day.get(day)
        if status in _SCHEDULE_FINAL_STATUSES:
            final_days.add(day)
            while first_unfinished in final_days:
                first_unfinished += 1
        if status in _SCHEDULE_ABSENCE_STATUSES and work is not None:
            raise ScheduleEventIntegrityError("schedule records absence despite existing work")
        if status not in {"COMPLETED", "TERMINAL_FAILURE", "WAITING"}:
            continue
        if work is None:
            raise ScheduleEventIntegrityError(
                f"schedule event {event.event_id} disposition has no earlier work entry"
            )
        if work.kind == "CLAIM" and event.payload.get("run_id") != work.payload["run_id"]:
            raise ScheduleEventIntegrityError(
                f"schedule event {event.event_id} disposition run differs from its claim"
            )


def _require_schedule_event_scopes(connection: Connection, defined: set[tuple[str, int]]) -> None:
    rows = (
        connection.execute(
            text(
                """
                SELECT DISTINCT schedule_id, version
                FROM workflow.schedule_events
                ORDER BY schedule_id, version
                """
            )
        )
        .mappings()
        .all()
    )
    seen: set[tuple[str, int]] = set()
    for row in rows:
        schedule_id = _schedule_event_text(row["schedule_id"], "schedule_id")
        version = _schedule_event_positive_int(row["version"], "version")
        scope = (schedule_id, version)
        if scope in seen:
            raise ScheduleEventIntegrityError(
                f"schedule {schedule_id!r} version {version} is enumerated twice"
            )
        if scope not in defined:
            raise ScheduleEventIntegrityError(
                f"schedule {schedule_id!r} version {version} has no frozen definition"
            )
        seen.add(scope)


def _require_schedule_event_count(connection: Connection, expected: int) -> None:
    count = connection.scalar(text("SELECT pg_catalog.count(*) FROM workflow.schedule_events"))
    if type(count) is not int or count < 0:
        raise ScheduleEventIntegrityError("schedule event row count is unreadable")
    if count != expected:
        raise ScheduleEventIntegrityError(
            f"schedule event inventory {expected} does not cover {count} stored events"
        )


def _schedule_event_positive_int(value: object, field: str) -> int:
    if type(value) is not int or value <= 0:
        raise ScheduleEventIntegrityError(f"schedule event {field} is not a positive integer")
    return value


def _schedule_event_optional_positive_int(value: object, field: str) -> int | None:
    return None if value is None else _schedule_event_positive_int(value, field)


def _schedule_event_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ScheduleEventIntegrityError(f"schedule event {field} is not a non-empty string")
    return value


def _schedule_event_optional_text(value: object, field: str) -> str | None:
    return None if value is None else _schedule_event_text(value, field)


def _schedule_event_logical_date(
    value: object, kind: str, definition: ScheduleDefinition
) -> date | None:
    if kind in _SCHEDULE_NULL_DATE_KINDS:
        if value is not None:
            raise ScheduleEventIntegrityError(
                f"schedule event kind {kind} must not have a logical date"
            )
        return None
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ScheduleEventIntegrityError(f"schedule event kind {kind} has no exact logical date")
    if not definition.first_date <= value <= definition.last_date:
        raise ScheduleEventIntegrityError(
            f"schedule event date {value.isoformat()} is outside its frozen definition"
        )
    return value


def _schedule_event_recorded_at(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ScheduleEventIntegrityError("schedule event recorded_at is not a zoned timestamp")
    return value.astimezone(UTC)


def _schedule_event_instant(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise ScheduleEventIntegrityError(f"schedule event {field} is not an ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ScheduleEventIntegrityError(
            f"schedule event {field} is not an ISO timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ScheduleEventIntegrityError(f"schedule event {field} is not a zoned timestamp")
    return parsed.astimezone(UTC)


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
    _require_complete_history_tables(
        connection,
        "learning",
        ["inputs", "results", "publications", "outbox", "horizons"],
        error=LearningPublicationIntegrityError,
    )
    _require_complete_history_tables(
        connection,
        "workflow",
        ["requests", "runs", "attempts"],
        error=LearningPublicationIntegrityError,
    )


def _require_complete_history_tables(
    connection: Connection,
    schema: str,
    names: list[str],
    *,
    error: type[ValueError],
) -> None:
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
            raise error(f"{relation} is absent")
        if row["relkind"] != "r":
            raise error(f"{relation} is not an ordinary table")
        if row["has_children"] is not False:
            raise error(f"{relation} has inheritance children")
        if row["relrowsecurity"] is not False or row["relforcerowsecurity"] is not False:
            raise error(f"{relation} may be filtered by row security")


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


def _require_schedule_definitions_table(
    connection: Connection,
    error: type[ValueError] = ScheduleDefinitionIntegrityError,
) -> None:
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
        raise error("workflow.schedule_definitions is absent")
    if len(rows) != 1 or rows[0]["relkind"] != "r":
        raise error("workflow.schedule_definitions is not an ordinary table")
    if rows[0]["relrowsecurity"] is not False:
        raise error("schedule definitions may be filtered by row security")
    timestamp_is_zoned = connection.scalar(
        text("""
            SELECT a.atttypid = 'pg_catalog.timestamptz'::pg_catalog.regtype
            FROM pg_catalog.pg_attribute AS a
            WHERE a.attrelid = 'workflow.schedule_definitions'::pg_catalog.regclass
              AND a.attname = 'registered_at' AND a.attnum > 0 AND NOT a.attisdropped
        """)
    )
    if timestamp_is_zoned is not True:
        raise error("schedule registration time is not timestamptz")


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
