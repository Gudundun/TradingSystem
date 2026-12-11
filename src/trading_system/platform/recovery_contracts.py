"""T18-A RecoverySet contract v1 (SYNTHETIC/TEST only, no production writes).

The contract is deliberately closed: paths, environment keys, CAS reference
columns and JSON reference keys come from this module, never from a packet or
caller-supplied document.  Unknown structure is rejected instead of guessed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import stat
import tempfile
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from trading_system.platform.maintenance_contracts import (
    Epoch,
    GitSHA,
    Hash,
    Identifier,
    Nonce,
    ResourceIdentity,
    Timestamp,
)
from trading_system.platform.maintenance_release_transport import (
    TEST_DATABASE,
    TEST_HOST,
    TEST_PORT,
)

RECOVERY_SET_VERSION: Literal["t18a.recovery-set@1"] = "t18a.recovery-set@1"
RESTORE_RECEIPT_VERSION: Literal["t18a.restore-receipt@1"] = "t18a.restore-receipt@1"
PERSONAL_RECOVERY_SET_VERSION: Literal["t18p.recovery-set@1"] = "t18p.recovery-set@1"
PERSONAL_RECOVERY_PROFILE: Literal["t18p.recovery-profile@1"] = "t18p.recovery-profile@1"
PERSONAL_COMPLETION_VERSION: Literal["t18p.completion-marker@1"] = "t18p.completion-marker@1"
PERSONAL_PUBLICATION_VERSION: Literal["t18p.recovery-publication@1"] = "t18p.recovery-publication@1"
PERSONAL_COORDINATION_VERSION: Literal["t18p.coordination-evidence@1"] = (
    "t18p.coordination-evidence@1"
)
PERSONAL_COORDINATION_MEMBER = "coordination.json"
PERSONAL_OWNER_CLOSURE_EXPECTATION_VERSION: Literal["t18p.owner-closure-expectation@1"] = (
    "t18p.owner-closure-expectation@1"
)
PERSONAL_OWNER_CLOSURE_COMPARISON_VERSION: Literal["t18p.owner-closure-comparison@1"] = (
    "t18p.owner-closure-comparison@1"
)
PERSONAL_STABLE_CONTENT_COMPARISON_VERSION: Literal["t18p.stable-content-comparison@1"] = (
    "t18p.stable-content-comparison@1"
)
PERSONAL_STRUCTURE_SEQUENCE_COMPARISON_VERSION: Literal["t18p.structure-sequence-comparison@2"] = (
    "t18p.structure-sequence-comparison@2"
)
PERSONAL_PERMISSIONS_COMPARISON_VERSION: Literal["t18p.permissions-comparison@1"] = (
    "t18p.permissions-comparison@1"
)
PERSONAL_MAINTENANCE_HISTORY_READBACK_VERSION: Literal["t18p.maintenance-history-readback@1"] = (
    "t18p.maintenance-history-readback@1"
)
PERSONAL_TARGET_VERIFICATION_VERSION: Literal["t18p.target-verification@1"] = (
    "t18p.target-verification@1"
)
PERSONAL_GENERATION_PAIRING_VERSION: Literal["t18p.target-generation-pairing@1"] = (
    "t18p.target-generation-pairing@1"
)
PERSONAL_CLUSTER_ROLES_VERIFICATION_VERSION: Literal["t18p.cluster-roles-verification@1"] = (
    "t18p.cluster-roles-verification@1"
)
PERSONAL_SEQUENCE_READINESS_VERSION: Literal["t18p.sequence-allocation-readiness@1"] = (
    "t18p.sequence-allocation-readiness@1"
)
_PERSONAL_SOURCE_ROOT = PureWindowsPath("D:/TradingSystem_Development/T18-v2-TEST-source")
PERSONAL_TARGET_ROOT = PureWindowsPath("D:/TradingSystem_Development/T18-v2-TEST-target")
PERSONAL_TARGET_PGDATA = PERSONAL_TARGET_ROOT / "cluster"
PERSONAL_TARGET_CAS_ROOT = PERSONAL_TARGET_ROOT / "storage" / "objects"
PERSONAL_TARGET_PORT = 63372
PERSONAL_TARGET_PLAN_VERSION: Literal["t18p.target-plan@1"] = "t18p.target-plan@1"
PERSONAL_TARGET_INTENT_VERSION: Literal["t18p.target-creation-intent@1"] = (
    "t18p.target-creation-intent@1"
)
PERSONAL_TARGET_CREATION_RECEIPT_VERSION: Literal["t18p.target-creation-receipt@1"] = (
    "t18p.target-creation-receipt@1"
)
SCHEMA_REVISION = "0023_fill_delivery"
AUTHORIZED_WINDOWS_ROOT = Path(r"D:\TradingSystem_Development\T18-A-runtime-20261102")
SOURCE_PORT = 63181
TARGET_PORT = 63182
MAX_ROUND_BYTES = 512 * 1024 * 1024
MAX_RUNTIME_BYTES = 16 * 1024 * 1024 * 1024
AUTHORIZED_ROUND_BASELINE_BYTES = 15_997_007_804
AUTHORIZED_ROUND_ADDITIONAL_BYTES = 644_245_094
AUTHORIZED_RUNTIME_STOP_BYTES = min(
    MAX_RUNTIME_BYTES,
    AUTHORIZED_ROUND_BASELINE_BYTES + AUTHORIZED_ROUND_ADDITIONAL_BYTES,
)
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024
SOURCE_ROOT = Path(__file__).resolve().parents[3]

EXPECTED_DATABASE = "ai_investment_test"
EXPECTED_ROLE = "ts_test"
ADMIN_ROLE = "ts_bootstrap_admin"
BACKUP_ROLE = "t18a_backup"
VERIFY_ROLE = "t18a_verify"
ENVIRONMENT_KEYS = frozenset(
    {"TS_ENVIRONMENT", "TS_DB_HOST", "TS_DB_PORT", "TS_DB_PASSWORD", "TS_STORAGE_ROOT"}
)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema", "public"})
ALLOWED_EXTRA_SCHEMA = "public"
# 14 domain namespaces from prebuild 02; any other user schema is unknown.
DOMAIN_SCHEMAS = frozenset(
    {
        "de",
        "research",
        "thesis",
        "decision",
        "pcr",
        "approval",
        "execution",
        "portfolio",
        "monitoring",
        "workflow",
        "governance",
        "learning",
        "model",
        "platform",
    }
)

CAS_KEY = re.compile(r"sha256/[0-9a-f]{2}/[0-9a-f]{64}\Z")
UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
GIT_SHA = re.compile(r"[0-9a-f]{40}\Z")

# Explicit DB columns whose values are CAS storage keys.  The list is frozen
# from migrations 0003-0023; a CAS-like value in any other text column is an
# unknown reference structure and is rejected.
CAS_REFERENCE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("de", "raw_artifacts", "storage_key"),
    ("de", "lineage", "usage_basis_key"),
    ("de", "market_versions", "record_key"),
    ("de", "opening_observations", "record_key"),
    ("governance", "versions", "parameter_key"),
    ("governance", "snapshots", "content_key"),
    ("model", "runs", "snapshot_ref"),
    ("governance", "contexts", "content_key"),
    ("research", "snapshots", "content_key"),
    ("thesis", "snapshots", "content_key"),
    ("thesis", "valuation_inputs", "content_key"),
    ("decision", "snapshots", "content_key"),
    ("pcr", "snapshots", "content_key"),
    ("approval", "displays", "content_key"),
)
# Explicit nested JSON member names that may carry a CAS key.  A CAS-shaped
# string in any other nested member (or a bare list element) is unknown.
NESTED_CAS_KEYS = frozenset(
    {
        "storage_key",
        "usage_basis_key",
        "basis_key",
        "availability_basis_key",
        "published_date_timezone_basis_key",
        "record_key",
        "raw_key",
        "snapshot_ref",
        "content_key",
        "parameter_key",
    }
)
# Companion hashes that must equal the CAS object's own SHA-256.
CAS_COMPANION_HASH: dict[tuple[str, str, str], str] = {
    ("de", "raw_artifacts", "storage_key"): "sha256",
    ("de", "opening_observations", "record_key"): "content_hash",
    ("governance", "versions", "parameter_key"): "parameter_hash",
    ("governance", "snapshots", "content_key"): "content_hash",
    ("model", "runs", "snapshot_ref"): "snapshot_hash",
    ("governance", "contexts", "content_key"): "content_hash",
    ("research", "snapshots", "content_key"): "content_hash",
    ("thesis", "snapshots", "content_key"): "content_hash",
    ("thesis", "valuation_inputs", "content_key"): "content_hash",
    ("decision", "snapshots", "content_key"): "content_hash",
    ("pcr", "snapshots", "content_key"): "content_hash",
    ("approval", "displays", "content_key"): "content_hash",
}

# Default-off Learning (0025/0026) closure mode.  The legacy 0023 registry
# above stays authoritative unless a caller explicitly selects the v2 mode and
# the same database snapshot reports a supported revision.
CLOSURE_MODE_LEGACY = "0023_fill_delivery"
CLOSURE_MODE_LEARNING_V2 = "0025_0026_learning_v2"
LEARNING_CLOSURE_REVISIONS = frozenset({"0025_learning_review", "0026_scheduler"})
# Learning stores two CAS keys in its own tables.  Only content_key has a
# same-row companion hash; horizon_key is itself a content-addressed key.
LEARNING_CAS_REFERENCE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("learning", "inputs", "content_key"),
    ("learning", "horizons", "horizon_key"),
)
LEARNING_CAS_COMPANION_HASH: dict[tuple[str, str, str], str] = {
    ("learning", "inputs", "content_key"): "content_hash",
}
# Additional SQL JSON paths emitted by the already-registered Learning Owner.
LEARNING_NESTED_CAS_KEYS: dict[tuple[str, str, str], frozenset[tuple[str, ...]]] = {
    ("learning", "inputs", "command"): frozenset(
        {("horizon", "supersedes_key"), ("review", "horizon_key")}
    ),
    ("learning", "results", "content"): frozenset(
        {
            ("body", "horizon_key"),
            ("body", "declaration", "horizon", "supersedes_key"),
            ("body", "protocol", "supersedes_key"),
            ("body", "command", "horizon_key"),
        }
    ),
}

# Closed set of DB tables that can satisfy a typed {object_id, version} ref.
# A version column of None means the object's only version is "1".
REF_TABLE_REGISTRY: tuple[tuple[str, str, str | None], ...] = (
    ("de.market_versions", "id", "version"),
    ("de.market_snapshots", "id", None),
    ("de.structured_evidence", "id", "version"),
    ("de.research_contexts", "id", "version"),
    ("de.evidence", "id", None),
    ("research.snapshots", "id", None),
    ("research.assessments", "id", None),
    ("thesis.snapshots", "id", None),
    ("thesis.versions", "id", None),
    ("thesis.requirements", "id", None),
    ("thesis.valuation_inputs", "id", None),
    ("thesis.valuation_executions", "id", None),
    ("thesis.valuation_results", "id", None),
    ("thesis.valuation_branches", "id", None),
    ("decision.snapshots", "id", None),
    ("decision.results", "id", None),
    ("decision.proposals", "id", None),
    ("pcr.snapshots", "id", None),
    ("pcr.plans", "id", "version"),
    ("pcr.actions", "id", None),
    ("pcr.targets", "id", None),
    ("pcr.assessments", "id", None),
    ("pcr.evaluations", "id", None),
    ("portfolio.runs", "id", None),
    ("portfolio.commands", "id", None),
    ("portfolio.planning_snapshots", "id", None),
    ("portfolio.accounting_runs", "id", None),
    ("portfolio.accounting_inputs", "id", None),
    ("portfolio.accounting_events", "id", None),
    ("portfolio.accounting_states", "run_id", "version"),
    ("portfolio.states", "portfolio_run_id", "version"),
    ("execution.inputs", "id", None),
    ("execution.assessments", "id", None),
    ("execution.fill_inputs", "id", None),
    ("execution.fill_results", "id", None),
    ("execution.fills", "id", None),
    ("approval.envelopes", "id", None),
    ("approval.decisions", "id", None),
    ("governance.snapshots", "id", None),
    ("governance.contexts", "id", None),
    ("governance.evaluations", "id", None),
    ("workflow.runs", "id", None),
    ("workflow.requests", "id", None),
    ("model.runs", "id", None),
    ("platform.fill_deliveries", "id", None),
)
# Logical refs that are not stored as rows but are defined by the owning DTO.
LOGICAL_REF_PREFIXES = ("TEST:", "TEST-context:", "raw:")
LOGICAL_REF_FAMILIES = frozenset(
    {
        "InvestmentScopePolicy",
        "PortfolioConstraintPolicy",
        "ApprovalPolicy",
        "ExecutionPolicy",
    }
)
SYMBOL_REF = re.compile(r"[0-9]{6}\.(SZ|SH|BJ)\Z")
REF_SUFFIX = re.compile(
    r":(claim|request|action|target|assessment|evaluation|proposal|plan|state|envelope)"
    r"(:[0-9]+)?\Z"
)

# Referenced CAS objects must match the owning DTO's exact top-level shape.
# kind: json requires the listed members; pdf/text are validated by original type.
CAS_CONTENT_SCHEMAS: dict[tuple[str, str, str], dict[str, Any]] = {
    ("approval", "displays", "content_key"): {
        "kind": "json",
        "required": ("contract_version", "display_hash", "plan_hash", "text"),
        "contract": "approval.display@1",
    },
    ("de", "market_versions", "record_key"): {
        "kind": "json",
        "required": ("contract_version", "data", "identity", "provenance"),
        "contract": "de.market-record@1",
    },
    ("de", "opening_observations", "record_key"): {
        "kind": "json",
        "required": (
            "contract_version",
            "identity",
            "instrument_ref",
            "rule_ref",
            "calendar_ref",
            "provenance",
        ),
        "contract": "de.opening-observation@1",
    },
    ("decision", "snapshots", "content_key"): {
        "kind": "json",
        "required": ("command", "policy", "thesis", "valuation"),
    },
    ("governance", "contexts", "content_key"): {
        "kind": "json",
        "required": ("as_of", "evaluation_type", "provenance", "subject_ref"),
    },
    ("governance", "snapshots", "content_key"): {
        "kind": "json",
        "required": (
            "event_id",
            "family",
            "method",
            "parameter_hash",
            "parameter_key",
            "policy_version",
            "provenance",
        ),
    },
    ("governance", "versions", "parameter_key"): {
        "kind": "json",
        "required": ("provenance",),
    },
    ("model", "runs", "snapshot_ref"): {
        "kind": "json",
        "required": (
            "command",
            "input_hash",
            "input_json",
            "rendered_prompt",
            "resolved_route",
            "routing",
            "routing_hash",
        ),
    },
    ("pcr", "snapshots", "content_key"): {
        "kind": "json",
        "required": ("candidate", "command", "market", "policy", "state"),
    },
    ("research", "snapshots", "content_key"): {
        "kind": "json",
        "required": ("method", "model"),
    },
    ("thesis", "snapshots", "content_key"): {
        "kind": "json",
        "required": ("command", "inspection"),
    },
    ("thesis", "valuation_inputs", "content_key"): {
        "kind": "json",
        "required": ("command",),
    },
    ("de", "raw_artifacts", "storage_key"): {"kind": "pdf"},
    ("de", "lineage", "usage_basis_key"): {"kind": "text"},
}

GOVERNANCE_PARAMETER_REQUIRED: dict[str, frozenset[str]] = {
    "ExecutionPolicy": frozenset(
        {
            "declaration",
            "provenance",
            "fee_rate",
            "tax_rate",
            "max_data_age_seconds",
            "max_price_movement_fraction",
            "execution_model",
        }
    ),
    "ApprovalPolicy": frozenset(
        {
            "auto_allowlist",
            "declaration",
            "local_principal",
            "provenance",
        }
    ),
    "InvestmentScopePolicy": frozenset({"allowed", "denied", "provenance", "unlisted_behavior"}),
    "PortfolioConstraintPolicy": frozenset(
        {
            "declaration",
            "provenance",
            "max_instrument_fraction",
            "max_risk_asset_fraction",
            "min_cash_fraction",
        }
    ),
}

GOVERNANCE_METHOD_REQUIRED: dict[str, frozenset[str]] = {
    "approval.synthetic-target-opening@2": frozenset(
        {
            "authorization_model",
            "calendar_ref",
            "timezone",
            "opening_time",
            "exclusive_cutoff_time",
        }
    ),
    "approval.synthetic-replanning-opening@3": frozenset(
        {
            "authorization_model",
            "calendar_ref",
            "timezone",
            "opening_time",
            "exclusive_cutoff_time",
        }
    ),
}

STAGE_NAMES = (
    "IDENTITY",
    "STOP_WRITE",
    "CAS_ISOLATION",
    "DB_DUMP",
    "CAS_COPY",
    "CLOSURE",
    "STABILITY",
    "PUBLISH",
)
RESTORE_STAGE_NAMES = (
    "SET_VALIDATION",
    "TARGET_VALIDATION",
    "DB_RESTORE",
    "CAS_RESTORE",
    "ROLE_LOCK",
    "VERIFY_SCHEMA",
    "VERIFY_CONTENT",
    "VERIFY_SEQUENCES",
    "VERIFY_PERMISSIONS",
    "VERIFY_CAS_CLOSURE",
    "OWNER_REBUILD",
    "PUBLISH",
)
BOUNDARIES = frozenset(
    {
        "DURING_DUMP",
        "AFTER_DUMP",
        "DURING_CAS_COPY",
        "AFTER_CAS_COPY",
        "BEFORE_COMPLETION",
        "DURING_RESTORE_DB",
        "AFTER_RESTORE_DB",
        "DURING_VERIFY",
        "BEFORE_RECEIPT",
    }
)


class RecoveryError(RuntimeError):
    """A bounded recovery operation refused or failed without widening scope."""

    category = "RECOVERY_FAILED"
    operation_id: str | None = None

    def __init__(self, detail: str = "") -> None:
        self.detail = detail
        super().__init__(self.category if not detail else f"{self.category}: {detail}")


class ContractError(RecoveryError):
    category = "RECOVERY_CONTRACT_REJECTED"


class PathError(ContractError):
    category = "RECOVERY_PATH_REJECTED"


class EnvironmentError(ContractError):
    category = "RECOVERY_ENVIRONMENT_REJECTED"


class IncompleteSetError(ContractError):
    category = "RECOVERY_SET_INCOMPLETE"


class IntegrityFailure(RecoveryError):
    category = "RECOVERY_INTEGRITY_FAILED"


class IsolationFailure(RecoveryError):
    category = "RECOVERY_CAS_ISOLATION_FAILED"


class SessionFailure(RecoveryError):
    category = "RECOVERY_UNKNOWN_SESSION"


class ToolFailure(RecoveryError):
    category = "RECOVERY_TOOL_FAILED"


class VerificationFailure(RecoveryError):
    category = "RECOVERY_VERIFICATION_FAILED"


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class CASObject(FrozenModel):
    key: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)

    def validate_key(self) -> None:
        if CAS_KEY.fullmatch(self.key) is None:
            raise ContractError("CAS key shape")
        if self.key.rsplit("/", 1)[-1] != self.sha256:
            raise ContractError("CAS key digest mismatch")


class StageRecord(FrozenModel):
    name: str
    started_at: datetime
    ended_at: datetime
    exit_code: int
    error_category: str | None
    evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    summary: dict[str, Any]


class SourceIdentity(FrozenModel):
    environment: Literal["TEST"]
    database: str
    db_user: str
    server_version_num: int
    system_identifier: str
    data_directory: str
    port: int
    revision: str
    code_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    database_bytes: int = Field(default=0, ge=0)


class DatabaseArtifact(FrozenModel):
    file: str
    format: Literal["custom"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)


class CASInventory(FrozenModel):
    object_count: int = Field(ge=0)
    total_bytes: int = Field(ge=0)
    inventory_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    objects: list[CASObject]


class ReferenceClosure(FrozenModel):
    references: list[dict[str, str]]
    nested_references: list[dict[str, str]]
    closure_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RecoveryManifest(FrozenModel):
    recovery_set_version: Literal["t18a.recovery-set@1"]
    set_id: str
    run_id: str
    operation_id: str
    created_at: datetime
    code_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    source: SourceIdentity
    database: DatabaseArtifact
    cas: CASInventory
    artifacts: dict[str, str]
    schema_sha256: str
    content_sha256: str
    sequences_sha256: str
    permissions_sha256: str
    closure_sha256: str
    owner_rebuild_sha256: str
    reference_count: int = Field(ge=0)
    table_count: int = Field(ge=0)
    stages: list[StageRecord]
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PersonalRecoverySource(FrozenModel):
    """The exact v2 TEST source at the CLOSED boundary; no target is implied."""

    resource: ResourceIdentity
    state: Literal["CLOSED"]
    epoch: Epoch
    operation_id: Nonce
    closed_at: Timestamp
    code_commit: GitSHA
    code_tree: GitSHA
    revision: Literal["0025_learning_review", "0026_scheduler"]
    migration_chain_sha256: Hash

    @model_validator(mode="after")
    def dedicated_source(self) -> Self:
        database, cluster = self.resource.database, self.resource.cluster
        if (database.name, database.app_role, cluster.host, cluster.port) != (
            TEST_DATABASE,
            "ts_test",
            TEST_HOST,
            TEST_PORT,
        ):
            raise ValueError("RecoverySet requires the dedicated TEST source endpoint")
        if (
            PureWindowsPath(cluster.data_directory) != _PERSONAL_SOURCE_ROOT / "cluster"
            or PureWindowsPath(self.resource.cas.root)
            != _PERSONAL_SOURCE_ROOT / "storage" / "objects"
        ):
            raise ValueError("RecoverySet requires the dedicated source data and CAS paths")
        return self


class PersonalRecoveryManifest(FrozenModel):
    """Typed `t18p.recovery-set@1` source-set manifest; not a restore or PASS."""

    recovery_set_version: Literal["t18p.recovery-set@1"]
    profile: Literal["t18p.recovery-profile@1"]
    gate_contract: Literal["t18.personal-maintenance@2"]
    set_id: Nonce
    run_id: Nonce
    created_at: Timestamp
    source: PersonalRecoverySource
    database: DatabaseArtifact
    cas: CASInventory
    structure_sha256: Hash
    content_sha256: Hash
    roles_sha256: Hash
    sequences_sha256: Hash
    closure_sha256: Hash
    authority_directory_version: Identifier
    coordination_evidence_sha256: Hash
    manifest_sha256: Hash

    @model_validator(mode="after")
    def coherent_members(self) -> Self:
        if self.source.closed_at > self.created_at:
            raise ValueError("RecoverySet source closure follows manifest creation")
        if self.database.file != "db.dump" or self.database.size == 0:
            raise ValueError("RecoverySet requires a nonempty db.dump member")
        keys = [item.key for item in self.cas.objects]
        if keys != sorted(keys) or len(keys) != len(set(keys)):
            raise ValueError("CAS members must be unique and ordered")
        if self.cas.object_count != len(keys):
            raise ValueError("CAS object count does not match members")
        if self.cas.total_bytes != sum(item.size for item in self.cas.objects):
            raise ValueError("CAS total bytes do not match members")
        for item in self.cas.objects:
            if item.key != f"sha256/{item.sha256[:2]}/{item.sha256}":
                raise ValueError("CAS member address does not match its digest")
        if self.cas.inventory_sha256 != canonical_digest(
            [item.model_dump(mode="json") for item in self.cas.objects]
        ):
            raise ValueError("CAS inventory digest does not match members")
        return self


class PersonalCoordinationEvidence(FrozenModel):
    """Fixed `coordination.json` member: the CLOSED boundary and collection interval.

    It binds only facts that are checkable against the manifest source and
    creation time. It is not lock evidence, a completion marker, an approval,
    or proof that restore or Owner verification passed.
    """

    coordination_version: Literal["t18p.coordination-evidence@1"]
    resource: ResourceIdentity
    state: Literal["CLOSED"]
    epoch: Epoch
    operation_id: Nonce
    closed_at: Timestamp
    started_at: Timestamp
    ended_at: Timestamp

    @model_validator(mode="after")
    def ordered_interval(self) -> Self:
        if self.started_at < self.closed_at:
            raise ValueError("coordination collection starts before the source closed")
        if self.ended_at < self.started_at:
            raise ValueError("coordination collection ends before it starts")
        return self


class PersonalRecoveryCompletion(FrozenModel):
    """The atomic `completion.json` marker for one published personal set."""

    completion_version: Literal["t18p.completion-marker@1"]
    recovery_set_version: Literal["t18p.recovery-set@1"]
    profile: Literal["t18p.recovery-profile@1"]
    gate_contract: Literal["t18.personal-maintenance@2"]
    set_id: Nonce
    run_id: Nonce
    operation_id: Nonce
    source_resource_incarnation: Nonce
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    manifest_sha256: Hash
    manifest_file_sha256: Hash
    completed_at: Timestamp
    completion_sha256: Hash


class PersonalRecoveryPublicationCoverage(FrozenModel):
    """The exact boundary of the publication receipt; no restore is implied."""

    scope: Literal["CLOSED_SOURCE_RECOVERY_SET_PUBLISHED"]
    owner_closure_verified: Literal[True]
    members_readback_verified: Literal[True]
    completion_marker_published: Literal[True]
    authority: Literal["NOT_COVERED"]
    target_restore: Literal["NOT_RUN"]
    owner_rebuild: Literal["NOT_RUN"]
    p3: Literal["NOT_RUN"]


class PersonalRecoveryPublication(FrozenModel):
    """One in-memory receipt returned only after the CLOSED holder exits."""

    publication_version: Literal["t18p.recovery-publication@1"]
    set_id: Nonce
    run_id: Nonce
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    manifest: PersonalRecoveryManifest
    manifest_file_sha256: Hash
    completion: PersonalRecoveryCompletion
    completion_file_sha256: Hash
    staging_file_identity: str = Field(pattern=r"^[0-9]+:[0-9]+$")
    coverage: PersonalRecoveryPublicationCoverage
    publication_sha256: Hash

    @model_validator(mode="after")
    def coherent_publication(self) -> Self:
        source = self.manifest.source
        if self.set_id != self.manifest.set_id or self.set_id != self.completion.set_id:
            raise ValueError("publication set_id must match manifest and completion")
        if self.run_id != self.manifest.run_id or self.run_id != self.completion.run_id:
            raise ValueError("publication run_id must match manifest and completion")
        if (
            self.schema_revision != source.revision
            or self.schema_revision != self.completion.schema_revision
        ):
            raise ValueError("publication schema_revision must match manifest and completion")
        if self.completion.manifest_sha256 != self.manifest.manifest_sha256:
            raise ValueError("publication completion must bind manifest_sha256")
        if self.completion.manifest_file_sha256 != self.manifest_file_sha256:
            raise ValueError("publication completion must bind manifest_file_sha256")
        if self.completion.operation_id != source.operation_id:
            raise ValueError("publication completion must bind source operation_id")
        if self.completion.source_resource_incarnation != source.resource.incarnation:
            raise ValueError("publication completion must bind source resource incarnation")
        if self.completion.completed_at < self.manifest.created_at:
            raise ValueError("publication completion precedes manifest creation")
        return self


class PersonalOwnerEvidenceExpectation(FrozenModel):
    """Typed digest of one already-verified Owner evidence segment.

    The value is a comparison target for a later target-side recomputation. It
    is not an observation of a restored target, a restore authorization, an
    Authority result, or a P3 completion.
    """

    segment_type: Identifier
    verifier: Identifier
    integrity_type: Identifier
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    counts: dict[str, int]
    recorded_count: int = Field(ge=0)
    empty: bool
    segment_sha256: Hash
    evidence_segment_sha256: Hash
    source_admission_timezone: str | None = None


class PersonalOwnerClosureExpectation(FrozenModel):
    """Bounded Owner digests from one read-only canonical `closure.json` read.

    The readback binds the closure file bytes to the independently verified
    manifest and exposes only typed digests for a later target recomputation to
    compare. It does not restore anything, contact a target, write a completion
    marker, or claim Authority/P3 status.
    """

    expectation_version: Literal["t18p.owner-closure-expectation@1"]
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    source_manifest_sha256: Hash
    closure_file_sha256: Hash
    closure_document_sha256: Hash
    sql_closure_sha256: Hash
    source_cas_inventory_sha256: Hash
    staged_cas_inventory_sha256: Hash
    object_count: int = Field(ge=0)
    referenced_count: int = Field(ge=0)
    unreferenced_count: int = Field(ge=0)
    owner_evidence_segments: dict[str, PersonalOwnerEvidenceExpectation]
    learning_owner_origins_sha256: Hash
    expectation_sha256: Hash

    @model_validator(mode="after")
    def coherent_expected_owner(self) -> Self:
        if self.referenced_count + self.unreferenced_count != self.object_count:
            raise ValueError("Owner closure reference counts do not partition objects")
        if self.source_cas_inventory_sha256 != self.staged_cas_inventory_sha256:
            raise ValueError("Owner closure source and staged CAS inventories differ")
        for name, segment in self.owner_evidence_segments.items():
            if segment.segment_type != name:
                raise ValueError("Owner evidence segment key and type differ")
            if segment.schema_revision != self.schema_revision:
                raise ValueError("Owner evidence segment revision differs")
        return self


class PersonalOwnerClosureComparison(FrozenModel):
    """Target-side Owner recomputation already matched to a pinned source expectation.

    The value records only target-observed SQL, CAS and Owner digests that were
    recomputed on one admitted read-only target snapshot and then compared
    segment by segment with ``read_personal_owner_closure``.  It is not restore
    authorization, an Authority result, a completion marker or a P3 claim, and
    it never treats the source CAS physical identity as a target identity.
    """

    comparison_version: Literal["t18p.owner-closure-comparison@1"]
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    source_manifest_sha256: Hash
    expectation_sha256: Hash
    target_resource_incarnation: Nonce
    target_database_oid: int = Field(gt=0)
    target_cluster_system_identifier: str
    target_cas_file_identity: Identifier
    target_cas_object_count: int = Field(ge=0)
    target_cas_total_bytes: int = Field(ge=0)
    target_cas_inventory_sha256: Hash
    target_sql_closure_sha256: Hash
    learning_owner_origins_sha256: Hash
    owner_evidence_segments: dict[str, PersonalOwnerEvidenceExpectation]
    matched_segment_names: tuple[str, ...]
    comparison_sha256: Hash

    @model_validator(mode="after")
    def coherent_target_comparison(self) -> Self:
        if re.fullmatch(r"[0-9]+", self.target_cluster_system_identifier) is None:
            raise ValueError("target cluster system identifier is invalid")
        if set(self.matched_segment_names) != set(self.owner_evidence_segments):
            raise ValueError("matched Owner segment names differ from the recomputed segments")
        if len(self.matched_segment_names) != len(self.owner_evidence_segments):
            raise ValueError("matched Owner segment names are not unique")
        for name, segment in self.owner_evidence_segments.items():
            if segment.segment_type != name:
                raise ValueError("Owner evidence segment key and type differ")
            if segment.schema_revision != self.schema_revision:
                raise ValueError("Owner evidence segment revision differs")
        return self


class PersonalStableContentCoverage(FrozenModel):
    """Explicit limits of the stable table-content comparison.

    The slice compares complete table row serializations only. Structure,
    permissions, sequences, Owner rebuild, Authority and P3 remain separate
    checks and are not implied by a successful comparison.
    """

    scope: Literal["STABLE_TABLE_CONTENT_ONLY"]
    structure: Literal["NOT_COVERED"]
    permissions: Literal["NOT_COVERED"]
    sequences: Literal["NOT_COVERED"]
    owner_rebuild: Literal["NOT_COVERED"]
    authority: Literal["NOT_COVERED"]
    complete_recovery_set: Literal[False]


class PersonalStableContentComparison(FrozenModel):
    """Target stable table content already matched to one pinned source set.

    ``compared_tables`` names every business table whose complete
    ``content_inventory`` entry (row count plus the full-row byte digest)
    matched. ``not_compared_tables`` contains the active gate that the restored
    target re-binds to its own resource. This is
    not a structural, permission, sequence, Owner rebuild, Authority or P3
    result.
    """

    comparison_version: Literal["t18p.stable-content-comparison@1"]
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    source_manifest_sha256: Hash
    content_file_sha256: Hash
    source_resource_incarnation: Nonce
    target_resource_incarnation: Nonce
    target_database_oid: int = Field(gt=0)
    target_cluster_system_identifier: str
    compared_table_count: int = Field(ge=0)
    compared_tables: tuple[str, ...]
    not_compared_tables: tuple[Literal["platform.maintenance_gate"]]
    compared_content_sha256: Hash
    coverage: PersonalStableContentCoverage
    comparison_sha256: Hash

    @model_validator(mode="after")
    def coherent_stable_content(self) -> Self:
        if re.fullmatch(r"[0-9]+", self.target_cluster_system_identifier) is None:
            raise ValueError("target cluster system identifier is invalid")
        if self.compared_table_count != len(self.compared_tables):
            raise ValueError("compared table count does not match the table names")
        if len(set(self.compared_tables)) != len(self.compared_tables):
            raise ValueError("compared table names are not unique")
        if set(self.compared_tables) & set(self.not_compared_tables):
            raise ValueError("a table cannot be both compared and not compared")
        for name in (*self.compared_tables, *self.not_compared_tables):
            if not isinstance(name, str) or "." not in name:
                raise ValueError("stable content table names must be schema-qualified")
        return self


class PersonalStructureSequenceCoverage(FrozenModel):
    """Explicit limits of the exact structure and sequence comparison.

    The slice compares the complete source ``schema_inventory`` document,
    including constraints, indexes, triggers, routines, views and definitions,
    every sequence's definition parameters and ``OWNED BY``/identity column
    dependency, and every sequence's ``last_value`` and ``is_called``. It does
    not call ``nextval``, prove that the next allocation succeeds, compare
    permissions, rebuild Owner state, or claim Authority/P3.
    """

    scope: Literal["STRUCTURE_AND_SEQUENCE_EXACT"]
    structure: Literal["EXACT_FULL_INVENTORY"]
    sequence_definitions: Literal["EXACT_PARAMETERS_AND_OWNED_BY_DEPENDENCY"]
    sequences: Literal["EXACT_LAST_VALUE_AND_IS_CALLED"]
    next_allocation: Literal["NOT_VERIFIED_NO_NEXTVAL"]
    permissions: Literal["NOT_COVERED"]
    owner_rebuild: Literal["NOT_COVERED"]
    authority: Literal["NOT_COVERED"]
    complete_recovery_set: Literal[False]


class PersonalStructureSequenceComparison(FrozenModel):
    """Target structure and sequences already matched to one pinned source set.

    ``structure_sha256`` and ``sequence_sha256`` are digests of the complete
    target inventories, not of the source members. Every sequence must match
    exactly, including a platform sequence added for an unimplemented
    generation; such a target requires a separate mapping proof and is not
    ignored here. A successful comparison is not a permission, Owner rebuild,
    next-allocation, Authority or P3 result.
    """

    comparison_version: Literal["t18p.structure-sequence-comparison@2"]
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    source_manifest_sha256: Hash
    structure_file_sha256: Hash
    sequences_file_sha256: Hash
    source_resource_incarnation: Nonce
    target_resource_incarnation: Nonce
    target_database_oid: int = Field(gt=0)
    target_cluster_system_identifier: str
    structure_sha256: Hash
    sequence_sha256: Hash
    structure_relation_count: int = Field(ge=0)
    structure_constraint_count: int = Field(ge=0)
    structure_index_count: int = Field(ge=0)
    structure_trigger_count: int = Field(ge=0)
    sequence_count: int = Field(ge=0)
    sequence_definition_count: int = Field(ge=0)
    sequence_names: tuple[str, ...]
    coverage: PersonalStructureSequenceCoverage
    comparison_sha256: Hash

    @model_validator(mode="after")
    def coherent_structure_sequence(self) -> Self:
        if re.fullmatch(r"[0-9]+", self.target_cluster_system_identifier) is None:
            raise ValueError("target cluster system identifier is invalid")
        if self.sequence_count != len(self.sequence_names):
            raise ValueError("sequence count does not match the sequence names")
        if self.sequence_definition_count != self.sequence_count:
            raise ValueError("sequence definition count does not match the sequence count")
        if len(set(self.sequence_names)) != len(self.sequence_names):
            raise ValueError("sequence names are not unique")
        for name in self.sequence_names:
            if not isinstance(name, str) or "." not in name:
                raise ValueError("sequence names must be schema-qualified")
        return self


class PersonalPermissionsCoverage(FrozenModel):
    """Explicit limits of the exact permissions inventory comparison.

    The slice compares the complete ``permissions.json`` document: the target
    database row, schemas, relations, routines and default ACLs, with legacy
    database ACL normalization disabled. It does not inspect cluster roles or
    memberships, embedded structure/sequence ACL fields, Owner rebuild state or
    Authority/P3.
    """

    scope: Literal["PERMISSIONS_EXACT"]
    object_acls: Literal["EXACT_DATABASE_SCHEMA_RELATION_ROUTINE_DEFAULT_ACLS"]
    legacy_acl_normalization: Literal["DISABLED_EXACT_RAW_ACL"]
    cluster_roles_and_memberships: Literal["NOT_COVERED_SEPARATE_ROLE_CHECK"]
    structure_and_sequences: Literal["NOT_COVERED"]
    owner_rebuild: Literal["NOT_COVERED"]
    authority: Literal["NOT_COVERED"]
    complete_recovery_set: Literal[False]


class PersonalPermissionsComparison(FrozenModel):
    """Target object permissions already matched to one pinned source set.

    ``permissions_sha256`` is the canonical digest of the complete target
    ``permission_inventory`` document, not of the source member. The source
    member is bound by ``permissions_file_sha256`` and the manifest's
    ``roles_sha256``. A successful comparison is not a cluster-role check, an
    Owner rebuild, an Authority decision or a PASS.
    """

    comparison_version: Literal["t18p.permissions-comparison@1"]
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    source_manifest_sha256: Hash
    permissions_file_sha256: Hash
    source_resource_incarnation: Nonce
    target_resource_incarnation: Nonce
    target_database_oid: int = Field(gt=0)
    target_cluster_system_identifier: str
    permissions_sha256: Hash
    database_count: Literal[1]
    schema_count: int = Field(ge=0)
    relation_count: int = Field(ge=0)
    routine_count: int = Field(ge=0)
    default_acl_count: int = Field(ge=0)
    coverage: PersonalPermissionsCoverage
    comparison_sha256: Hash

    @model_validator(mode="after")
    def coherent_permissions(self) -> Self:
        if re.fullmatch(r"[0-9]+", self.target_cluster_system_identifier) is None:
            raise ValueError("target cluster system identifier is invalid")
        if self.source_resource_incarnation == self.target_resource_incarnation:
            raise ValueError("source and target resource incarnations must differ")
        return self


class PersonalMaintenanceHistoryCoverage(FrozenModel):
    """Explicit limits of the retained maintenance-history readback.

    The readback proves the original event rows and their event_seq values are
    an exact prefix of the target table. It checks that appended rows do not
    collide or move before that prefix, that they carry the target resource
    incarnation and that their recomputed hash chain continues from the original tail.
    It does not validate the appended rows' state-machine transitions, the
    active gate, other tables, sequences or a complete RecoverySet.
    """

    original_rows: Literal["EXACT_COUNT_AND_FULL_ROW_SHA256"]
    original_event_sequence: Literal["EXACT_ORDERED_PREFIX"]
    appended_sequence: Literal["COLLISION_AND_ORDER_CHECKED"]
    appended_resource_incarnation: Literal["TARGET_ONLY"]
    appended_hash_chain: Literal["ROW_DIGESTS_LINKED_TO_ORIGINAL_TAIL"]
    appended_state_machine: Literal["NOT_VERIFIED"]
    target_gate: Literal["NOT_COVERED"]
    other_tables: Literal["NOT_COVERED"]
    sequences: Literal["NOT_VERIFIED"]
    complete_recovery_set: Literal[False]


class PersonalMaintenanceHistoryReadback(FrozenModel):
    """Read-only evidence for the original maintenance event prefix.

    This is deliberately narrower than a new-generation history PASS. It
    proves the pinned source `content.json` count/full-row digest still matches
    the target's first ``source_event_count`` events in event_seq order, and
    reports any appended events separately as unverified state-machine history.
    """

    readback_version: Literal["t18p.maintenance-history-readback@1"]
    source_manifest_sha256: Hash
    content_file_sha256: Hash
    source_resource_incarnation: Nonce
    target_resource_incarnation: Nonce
    source_event_count: int = Field(gt=0)
    target_event_count: int = Field(ge=1)
    appended_event_count: int = Field(ge=0)
    original_first_event_seq: int = Field(gt=0)
    original_last_event_seq: int = Field(gt=0)
    appended_first_event_seq: int | None = None
    appended_last_event_seq: int | None = None
    original_tail_event_hash: Hash
    appended_tail_event_hash: Hash | None = None
    source_events_sha256: Hash
    observed_original_sha256: Hash
    coverage: PersonalMaintenanceHistoryCoverage
    readback_sha256: Hash

    @model_validator(mode="after")
    def coherent_maintenance_history(self) -> Self:
        if self.target_event_count != self.source_event_count + self.appended_event_count:
            raise ValueError("maintenance history event counts are inconsistent")
        if self.original_first_event_seq > self.original_last_event_seq:
            raise ValueError("original maintenance event sequence range is inverted")
        if self.observed_original_sha256 != self.source_events_sha256:
            raise ValueError("observed original maintenance history digest differs")
        if self.appended_event_count == 0:
            if (
                self.appended_first_event_seq is not None
                or self.appended_last_event_seq is not None
                or self.appended_tail_event_hash is not None
            ):
                raise ValueError("empty appended history has a sequence range or tail hash")
        else:
            if self.appended_first_event_seq is None or self.appended_last_event_seq is None:
                raise ValueError("appended history is missing its sequence range")
            if self.appended_first_event_seq <= self.original_last_event_seq:
                raise ValueError("appended history does not follow the original sequence")
            if self.appended_last_event_seq < self.appended_first_event_seq:
                raise ValueError("appended maintenance event sequence range is inverted")
            if self.appended_tail_event_hash is None:
                raise ValueError("appended history is missing its tail hash")
        return self


class PersonalTargetVerificationCoverage(FrozenModel):
    """Explicit limits of the unified CLOSED target readback.

    Each component above is exact within its own stated scope. This coverage
    adds no cluster-role, next-allocation, generation state-machine,
    full-authority-directory or P3 claim.
    """

    scope: Literal["CLOSED_TARGET_FIVE_COMPONENT_READBACK"]
    source_set_completed: Literal[True]
    structure_and_sequences: Literal["EXACT_V2_PARAMETERS_OWNERSHIP_AND_STATE"]
    permissions: Literal["EXACT_OBJECT_ACLS_RAW"]
    stable_content: Literal["EXACT_NON_GATE_TABLES"]
    retained_maintenance_history: Literal["EXACT_PREFIX_AND_HASH_CHAIN"]
    owner_closure: Literal["EXACT_BOUNDED_OWNER_SEGMENTS"]
    cluster_roles_and_memberships: Literal["NOT_COVERED_SEPARATE_ROLE_CHECK"]
    next_allocation: Literal["NOT_VERIFIED_NO_NEXTVAL"]
    new_generation_state_machine: Literal["NOT_VERIFIED"]
    full_authority_directory: Literal["NOT_COVERED"]
    p3: Literal["NOT_RUN"]


class PersonalTargetVerificationReceipt(FrozenModel):
    """One self-digested receipt from the five-component CLOSED target readback.

    The receipt is assembled only by the unified verifier from one open
    REPEATABLE READ, READ ONLY target transaction. It is not restore
    authorization, an Authority decision, a business acceptance or a P3 result.

    The component contracts do not all carry the same shared identity fields:
    ``PersonalOwnerClosureComparison`` has no source incarnation and
    ``PersonalMaintenanceHistoryReadback`` has no schema revision, database oid
    or cluster system identifier. Every shared field that a component does
    declare must equal the top-level value; the remaining identity is bound by
    that component's own target recomputation.
    """

    verification_version: Literal["t18p.target-verification@1"]
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    set_id: Nonce
    run_id: Nonce
    source_manifest_sha256: Hash
    source_manifest_file_sha256: Hash
    source_completion_sha256: Hash
    source_resource_incarnation: Nonce
    target_resource_incarnation: Nonce
    target_database_oid: int = Field(gt=0)
    target_cluster_system_identifier: str
    structure_sequence: PersonalStructureSequenceComparison
    permissions: PersonalPermissionsComparison
    stable_content: PersonalStableContentComparison
    maintenance_history: PersonalMaintenanceHistoryReadback
    owner_closure: PersonalOwnerClosureComparison
    coverage: PersonalTargetVerificationCoverage
    verification_sha256: Hash

    @model_validator(mode="after")
    def coherent_verification(self) -> Self:
        if re.fullmatch(r"[0-9]+", self.target_cluster_system_identifier) is None:
            raise ValueError("target cluster system identifier is invalid")
        if self.source_resource_incarnation == self.target_resource_incarnation:
            raise ValueError("source and target resource incarnations must differ")

        def shared(sub: Any, label: str, names: tuple[str, ...]) -> None:
            for name in names:
                if getattr(sub, name) != getattr(self, name):
                    raise ValueError(f"{label} {name} differs from the unified receipt")

        all_identity = (
            "schema_revision",
            "source_manifest_sha256",
            "source_resource_incarnation",
            "target_resource_incarnation",
            "target_database_oid",
            "target_cluster_system_identifier",
        )
        shared(self.structure_sequence, "structure/sequence", all_identity)
        shared(self.permissions, "permissions", all_identity)
        shared(self.stable_content, "stable content", all_identity)
        shared(
            self.owner_closure,
            "Owner closure",
            (
                "schema_revision",
                "source_manifest_sha256",
                "target_resource_incarnation",
                "target_database_oid",
                "target_cluster_system_identifier",
            ),
        )
        shared(
            self.maintenance_history,
            "maintenance history",
            (
                "source_manifest_sha256",
                "source_resource_incarnation",
                "target_resource_incarnation",
            ),
        )
        for label, sub, field in (
            ("structure/sequence", self.structure_sequence, "comparison_sha256"),
            ("permissions", self.permissions, "comparison_sha256"),
            ("stable content", self.stable_content, "comparison_sha256"),
            ("maintenance history", self.maintenance_history, "readback_sha256"),
            ("Owner closure", self.owner_closure, "comparison_sha256"),
        ):
            if getattr(sub, field) != document_digest(sub, exclude=field):
                raise ValueError(f"{label} self-digest does not match its content")
        if self.stable_content.content_file_sha256 != self.maintenance_history.content_file_sha256:
            raise ValueError("stable content and maintenance history content_file_sha256 differ")
        if (
            "platform.maintenance_events" in self.stable_content.compared_tables
            and self.maintenance_history.appended_event_count != 0
        ):
            raise ValueError(
                "stable content exact maintenance_events conflicts with appended events"
            )
        expected_segments = (
            ("monitoring_history", "monitoring_main_history", "learning_publications")
            if self.schema_revision == "0025_learning_review"
            else (
                "monitoring_history",
                "monitoring_main_history",
                "learning_publications",
                "scheduler_snapshot",
            )
        )
        if self.owner_closure.matched_segment_names != expected_segments:
            raise ValueError("Owner closure segment set does not match schema_revision")
        if self.verification_sha256 != document_digest(self, exclude="verification_sha256"):
            raise ValueError("unified target verification self-digest does not match its content")
        return self


_PG_SEQUENCE_TYPE_BOUNDS: dict[str, tuple[int, int]] = {
    "smallint": (-32768, 32767),
    "integer": (-2147483648, 2147483647),
    "bigint": (-9223372036854775808, 9223372036854775807),
}
_PERSONAL_REQUIRED_CLUSTER_ROLES = frozenset(
    {
        "t18p_gate_owner",
        "t18p_observer",
        "t18p_operator",
        "t18p_session",
        "ts_bootstrap_admin",
        "ts_test",
    }
)
_PERSONAL_TARGET_READER_PREDEFINED_ROLES = frozenset(
    {
        "pg_read_all_data",
        "pg_read_all_settings",
    }
)


def _is_schema_qualified(value: str) -> bool:
    parts = value.split(".")
    return len(parts) == 2 and all(bool(part.strip()) and part == part.strip() for part in parts)


class PersonalClusterRolesCoverage(FrozenModel):
    """Explicit limits of the closed target cluster-role verification."""

    scope: Literal["CLOSED_TARGET_CLUSTER_ROLES_AND_MEMBERSHIPS"]
    required_roles: Literal["EXACT_ATTRIBUTES_AND_NOLOGIN_ISOLATION"]
    role_memberships: Literal["EXACT_CLOSED_ALLOWLIST_CHECKED"]
    object_acls: Literal["NOT_COVERED_SEPARATE_PERMISSIONS_CHECK"]
    next_allocation: Literal["NOT_VERIFIED_NO_NEXTVAL"]
    p3: Literal["NOT_RUN"]


class PersonalClusterRolesVerification(FrozenModel):
    """Self-digested receipt for closed target cluster roles and memberships."""

    verification_version: Literal["t18p.cluster-roles-verification@1"]
    target_resource_incarnation: Nonce
    target_database_oid: int = Field(gt=0)
    target_cluster_system_identifier: str
    checked_roles: tuple[Identifier, ...]
    observed_memberships: tuple[tuple[str, str, bool, bool, bool], ...]
    roles_snapshot_sha256: Hash
    coverage: PersonalClusterRolesCoverage
    verification_sha256: Hash

    @model_validator(mode="after")
    def coherent_roles(self) -> Self:
        if re.fullmatch(r"[0-9]+", self.target_cluster_system_identifier) is None:
            raise ValueError("target cluster system identifier is invalid")
        if (
            self.checked_roles != tuple(sorted(set(self.checked_roles)))
            or not _PERSONAL_REQUIRED_CLUSTER_ROLES.issubset(self.checked_roles)
            or len(self.checked_roles) not in (6, 7)
            or any(role.startswith("pg_") for role in self.checked_roles)
        ):
            raise ValueError("checked roles are not the exact closed role set")
        base_membership = ("t18p_session", "t18p_gate_owner", False, True, False)
        if (
            self.observed_memberships != tuple(sorted(set(self.observed_memberships)))
            or base_membership not in self.observed_memberships
        ):
            raise ValueError("observed memberships are not the exact closed allowlist")
        extra_memberships = tuple(
            edge for edge in self.observed_memberships if edge != base_membership
        )
        if len(self.checked_roles) == 6:
            if extra_memberships:
                raise ValueError("observed memberships are not the exact closed allowlist")
        else:
            extra_roles = set(self.checked_roles) - _PERSONAL_REQUIRED_CLUSTER_ROLES
            if len(extra_roles) != 1:
                raise ValueError("checked roles are not the exact closed role set")
            target_reader = next(iter(extra_roles))
            allowed_extra = {
                (predefined, target_reader, False, True, False)
                for predefined in _PERSONAL_TARGET_READER_PREDEFINED_ROLES
            }
            if any(edge not in allowed_extra for edge in extra_memberships):
                raise ValueError("observed memberships are not the exact closed allowlist")
        if self.verification_sha256 != document_digest(self, exclude="verification_sha256"):
            raise ValueError("cluster roles verification self-digest does not match its content")
        return self


class PersonalSequenceReadinessCoverage(FrozenModel):
    """Explicit limits of the read-only sequence allocation readiness check."""

    scope: Literal["CLOSED_TARGET_SEQUENCE_ALLOCATION_READINESS"]
    definition_and_bounds: Literal["EXACT_NEXT_VALUE_WITHIN_MIN_MAX"]
    owned_column_headroom: Literal["STRICT_NEXT_GT_TABLE_MAX_OR_LT_MIN"]
    maintenance_event_seq_headroom: Literal["EXACT_NEXT_GT_TAIL_SEQ"]
    nextval_executed: Literal[False]
    p3: Literal["NOT_RUN"]


class PersonalSequenceReadinessEntry(FrozenModel):
    """One sequence's read-only next-allocation readiness evidence."""

    sequence_name: Identifier
    data_type: Literal["smallint", "integer", "bigint"]
    increment_by: int
    min_value: int
    max_value: int
    cycle: Literal[False]
    last_value: int | None
    is_called: bool
    expected_next_value: int
    owned_by_table: Identifier | None
    owned_by_column: Identifier | None
    observed_column_extreme: int | None

    @model_validator(mode="after")
    def coherent_entry(self) -> Self:
        if not _is_schema_qualified(self.sequence_name):
            raise ValueError("sequence name must be schema-qualified")
        type_min, type_max = _PG_SEQUENCE_TYPE_BOUNDS[self.data_type]
        if self.increment_by == 0:
            raise ValueError("sequence increment cannot be zero")
        if not type_min <= self.increment_by <= type_max:
            raise ValueError("sequence increment exceeds PostgreSQL data type range")
        if not type_min <= self.min_value <= self.max_value <= type_max:
            raise ValueError("sequence bounds exceed PostgreSQL data type range")
        if not self.min_value <= self.expected_next_value <= self.max_value:
            raise ValueError("expected next value is outside the sequence bounds")
        if self.last_value is not None and not type_min <= self.last_value <= type_max:
            raise ValueError("last value exceeds PostgreSQL data type range")
        if (self.owned_by_table is None) != (self.owned_by_column is None):
            raise ValueError("owned table and column must both be present or both absent")
        if self.owned_by_table is not None and not _is_schema_qualified(self.owned_by_table):
            raise ValueError("owned table must be schema-qualified")
        if self.owned_by_table is None and self.observed_column_extreme is not None:
            raise ValueError("unowned sequence cannot carry a column extreme")
        if self.observed_column_extreme is not None:
            if not type_min <= self.observed_column_extreme <= type_max:
                raise ValueError("observed column extreme exceeds PostgreSQL data type range")
            if self.increment_by > 0 and self.expected_next_value <= self.observed_column_extreme:
                raise ValueError("ascending sequence next value is not above the column maximum")
            if self.increment_by < 0 and self.expected_next_value >= self.observed_column_extreme:
                raise ValueError("descending sequence next value is not below the column minimum")
        if self.is_called:
            if self.last_value is None:
                raise ValueError("called sequence is missing its last value")
            if self.expected_next_value != self.last_value + self.increment_by:
                raise ValueError("expected next value does not follow the last value")
        elif self.last_value is not None and self.expected_next_value != self.last_value:
            raise ValueError("uncalled sequence expected next value differs from its last value")
        return self


class PersonalSequenceReadinessReceipt(FrozenModel):
    """Self-digested receipt for read-only sequence allocation readiness."""

    readiness_version: Literal["t18p.sequence-allocation-readiness@1"]
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    target_resource_incarnation: Nonce
    target_database_oid: int = Field(gt=0)
    target_cluster_system_identifier: str
    sequence_count: int = Field(ge=1)
    sequences: tuple[PersonalSequenceReadinessEntry, ...]
    maintenance_events_tail_seq: int = Field(ge=1)
    maintenance_events_next_seq: int = Field(ge=2)
    coverage: PersonalSequenceReadinessCoverage
    readiness_sha256: Hash

    @model_validator(mode="after")
    def coherent_readiness(self) -> Self:
        if re.fullmatch(r"[0-9]+", self.target_cluster_system_identifier) is None:
            raise ValueError("target cluster system identifier is invalid")
        if len(self.sequences) != self.sequence_count:
            raise ValueError("sequence count does not match the sequence entries")
        names = [entry.sequence_name for entry in self.sequences]
        if names != sorted(names) or len(set(names)) != len(names):
            raise ValueError("sequence names are not strictly ordered and unique")
        matching = [
            entry
            for entry in self.sequences
            if entry.sequence_name == "platform.maintenance_events_event_seq_seq"
        ]
        if len(matching) != 1:
            raise ValueError("maintenance event sequence is missing or duplicated")
        event_sequence = matching[0]
        if (
            event_sequence.owned_by_table != "platform.maintenance_events"
            or event_sequence.owned_by_column != "event_seq"
            or event_sequence.increment_by <= 0
        ):
            raise ValueError("maintenance event sequence ownership or direction is invalid")
        if event_sequence.expected_next_value != self.maintenance_events_next_seq:
            raise ValueError("maintenance event next value differs from the receipt")
        if self.maintenance_events_next_seq <= self.maintenance_events_tail_seq:
            raise ValueError("maintenance event next value does not exceed the tail")
        if event_sequence.observed_column_extreme != self.maintenance_events_tail_seq:
            raise ValueError("maintenance event column extreme differs from the tail")
        if self.readiness_sha256 != document_digest(self, exclude="readiness_sha256"):
            raise ValueError("sequence readiness self-digest does not match its content")
        return self


class PersonalGenerationPairingCoverage(FrozenModel):
    """Explicit limits of the controlled target generation pairing verification.

    The receipt proves that a restored target retained its source maintenance
    history prefix verbatim, appended one controlled RESTORE_REBIND event linked
    to the source tail hash, and established a new CLOSED / epoch 0 / NONE gate
    bound to a verified pre-pairing receipt and restore intent. It does not
    verify nextval allocation, authorize release/OPEN, or claim P3 completion.
    """

    scope: Literal["CONTROLLED_TARGET_GENERATION_PAIRING"]
    prior_history_preserved: Literal["IMMUTABLE_PREFIX_AND_CONTINUOUS_HASH_CHAIN"]
    new_generation_gate: Literal["CLOSED_EPOCH_ZERO_SESSION_NONE"]
    appended_state_machine: Literal["VERIFIED_RESTORE_REBIND_BOUNDARY"]
    target_verification_bound: Literal[True]
    restore_intent_bound: Literal[True]
    next_allocation: Literal["NOT_VERIFIED_NO_NEXTVAL"]
    release_or_open: Literal["NOT_AUTHORIZED"]
    p3: Literal["NOT_RUN"]


class PersonalGenerationPairingReceipt(FrozenModel):
    """Self-digested receipt proving a restored target's new-generation pairing."""

    pairing_version: Literal["t18p.target-generation-pairing@1"]
    schema_revision: Literal["0025_learning_review", "0026_scheduler"]
    restore_operation_id: Nonce
    source_resource_incarnation: Nonce
    target_resource_incarnation: Nonce
    target_database_oid: int = Field(gt=0)
    target_cluster_system_identifier: str
    source_manifest_sha256: Hash
    verification_receipt_sha256: Hash
    restore_intent_sha256: Hash
    source_event_count: int = Field(ge=1)
    source_tail_event_seq: int = Field(ge=1)
    source_tail_event_hash: Hash
    rebind_event_seq: int = Field(ge=2)
    rebind_event_hash: Hash
    target_gate_state: Literal["CLOSED"]
    target_gate_epoch: Literal[0]
    target_runtime_session_state: Literal["NONE"]
    rebind_sql_sha256: Hash
    verified_principal: Identifier
    coverage: PersonalGenerationPairingCoverage
    pairing_sha256: Hash

    @model_validator(mode="after")
    def coherent_pairing(self) -> Self:
        if re.fullmatch(r"[0-9]+", self.target_cluster_system_identifier) is None:
            raise ValueError("target cluster system identifier is invalid")
        if self.source_resource_incarnation == self.target_resource_incarnation:
            raise ValueError("source and target resource incarnations must differ")
        if self.source_tail_event_seq < self.source_event_count:
            raise ValueError("source tail sequence cannot be smaller than source event count")
        if self.rebind_event_seq <= self.source_tail_event_seq:
            raise ValueError("rebind event sequence must strictly follow the retained source tail")
        if self.rebind_event_hash == self.source_tail_event_hash:
            raise ValueError("rebind event hash must differ from the retained source tail hash")
        if re.fullmatch(r"S-1-([0-9]+-)+[0-9]+", self.verified_principal) is None:
            raise ValueError("verified principal must be a Windows SID")
        if self.pairing_sha256 != document_digest(self, exclude="pairing_sha256"):
            raise ValueError("generation pairing self-digest does not match its content")
        return self


def _personal_paths_overlap(left: PureWindowsPath, right: PureWindowsPath) -> bool:
    return left == right or left in right.parents or right in left.parents


class PersonalTargetPlan(FrozenModel):
    """The only planned P3 v2 TEST target; planning is not creation evidence."""

    plan_version: Literal["t18p.target-plan@1"]
    root: str
    host: Literal["127.0.0.1"]
    port: int
    database: Literal["ai_investment_test"]
    pgdata: str
    cas_root: str
    nonce: Nonce

    @model_validator(mode="after")
    def dedicated_target(self) -> Self:
        if PureWindowsPath(self.root) != PERSONAL_TARGET_ROOT:
            raise ValueError("v2 target requires the approved P3 root")
        if self.port != PERSONAL_TARGET_PORT:
            raise ValueError("v2 target requires the approved P3 port")
        if PureWindowsPath(self.pgdata) != PERSONAL_TARGET_PGDATA:
            raise ValueError("v2 target requires the approved PGDATA path")
        if PureWindowsPath(self.cas_root) != PERSONAL_TARGET_CAS_ROOT:
            raise ValueError("v2 target requires the approved CAS root")
        return self


class PersonalTargetCreationIntent(FrozenModel):
    """A versioned pre-provision intent; it cannot assert that a target exists."""

    intent_version: Literal["t18p.target-creation-intent@1"]
    source_manifest_sha256: Hash
    source: PersonalRecoverySource
    target: PersonalTargetPlan
    created_at: Timestamp
    code_sha: GitSHA
    intent_sha256: Hash

    @model_validator(mode="after")
    def independent_target(self) -> Self:
        resource = self.source.resource
        if self.created_at < self.source.closed_at:
            raise ValueError("creation intent precedes the source closure")
        if self.target.nonce in {
            resource.incarnation,
            resource.cas.nonce,
            self.source.operation_id,
        }:
            raise ValueError("v2 target nonce must differ from every source nonce")
        source_paths = (
            PureWindowsPath(resource.cluster.data_directory),
            PureWindowsPath(resource.cas.root),
        )
        target_paths = (
            PureWindowsPath(self.target.pgdata),
            PureWindowsPath(self.target.cas_root),
        )
        if any(
            _personal_paths_overlap(source_path, target_path)
            for source_path in source_paths
            for target_path in target_paths
        ):
            raise ValueError("v2 target paths must not overlap the source")
        return self


class PersonalTargetCreationReceipt(FrozenModel):
    """Associated content from one v2 target creation; not a qualification.

    The value only carries the claimed creation binding. It is not an
    observation made by this contract, a Verified/clean target result, an
    empty-database proof, an approval, a restore authorization, or a PASS.
    """

    receipt_version: Literal["t18p.target-creation-receipt@1"]
    intent_sha256: Hash
    root: Identifier
    target: ResourceIdentity
    root_file_identity: Identifier
    pgdata_file_identity: Identifier
    pg_version: Literal[18]
    code_sha: GitSHA
    created_at: Timestamp
    receipt_sha256: Hash

    @model_validator(mode="after")
    def coherent_target(self) -> Self:
        target = self.target
        root = PureWindowsPath(self.root)
        pgdata = PureWindowsPath(target.cluster.data_directory)
        cas_root = PureWindowsPath(target.cas.root)
        if root != PERSONAL_TARGET_ROOT:
            raise ValueError("target creation receipt requires the approved root")
        if pgdata != PERSONAL_TARGET_PGDATA:
            raise ValueError("target creation receipt requires the approved PGDATA")
        if cas_root != PERSONAL_TARGET_CAS_ROOT:
            raise ValueError("target creation receipt requires the approved CAS root")
        if root not in pgdata.parents or root not in cas_root.parents:
            raise ValueError("target creation receipt paths are outside the approved root")
        if (target.cluster.host, target.cluster.port) != (TEST_HOST, PERSONAL_TARGET_PORT):
            raise ValueError("target creation receipt requires the approved endpoint")
        if (target.database.name, target.database.app_role) != (TEST_DATABASE, EXPECTED_ROLE):
            raise ValueError("target creation receipt requires the dedicated TEST database")
        identities = (
            self.root_file_identity,
            self.pgdata_file_identity,
            target.cas.file_identity,
        )
        if any(
            re.fullmatch(r"(?:0|[1-9][0-9]*):(?:0|[1-9][0-9]*)", item) is None
            for item in identities
        ):
            raise ValueError("target physical identities must use canonical st_dev:st_ino")
        if len(set(identities)) != len(identities):
            raise ValueError("target physical identities must be distinct across members")
        return self


class PersonalTargetPrecreation(FrozenModel):
    """Workflow draft only; the value does not observe the filesystem or port."""

    intent_sha256: Hash
    source_manifest_sha256: Hash
    state: Literal["DRAFT_NOT_CREATED"]
    evidence: Literal["NONE"]
    clean_qualified: Literal[False]


class CreationIntent(FrozenModel):
    intent_version: Literal["t18a.creation-intent@1"]
    run_id: str
    owner_kind: Literal["source", "target"]
    owner: str
    case_id: str | None
    port: int
    nonce: str
    created_at: datetime
    code_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    intent_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CreationReceipt(FrozenModel):
    receipt_version: Literal["t18a.creation@1"]
    run_id: str
    owner_kind: Literal["source", "target"]
    owner: str
    case_id: str | None
    cluster: str
    system_identifier: str
    database: str
    db_user: str
    port: int
    revision: str
    created_at: datetime
    code_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    intent_sha256: str = "0" * 64
    provisioned_at: datetime | None = None
    provision_evidence: dict[str, str] = Field(default_factory=dict)
    receipt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CompletionMarker(FrozenModel):
    recovery_set_version: Literal["t18a.recovery-set@1"]
    set_id: str
    operation_id: str
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    completed_at: datetime
    publish_stage: StageRecord


class RestoreReceipt(FrozenModel):
    receipt_version: Literal["t18a.restore-receipt@1"]
    operation_id: str
    set_id: str
    case_id: str
    run_id: str
    restored_at: datetime
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    target: SourceIdentity
    verification_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    cas_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    owner_rebuild_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    stages: list[StageRecord]
    receipt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class VerifyReceipt(FrozenModel):
    receipt_version: Literal["t18a.verify-receipt@1"]
    operation_id: str
    set_id: str
    case_id: str
    run_id: str
    started_at: datetime
    ended_at: datetime
    status: Literal["PASSED", "FAILED"]
    failure_category: str | None
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    code_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    stages: list[StageRecord]
    logs: dict[str, str]
    receipt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
        default=_json_default,
    ).encode("utf-8")


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def document_digest(model: BaseModel, *, exclude: str) -> str:
    value = model.model_dump(mode="json")
    value.pop(exclude, None)
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def canonical_digest(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _reject_links(path: Path) -> None:
    for component in (path, *path.parents):
        if component.is_symlink() or component.is_junction():
            raise PathError("links are forbidden in runtime paths")


def authorized_runtime_root(
    environ: Mapping[str, str] | None = None, platform: str | None = None
) -> Path:
    """Return the only authorized T18-A runtime root for this platform."""
    values = os.environ if environ is None else environ
    current = os.name if platform is None else platform
    if current == "nt":
        root = AUTHORIZED_WINDOWS_ROOT
    elif current == "posix":
        raw = values.get("RUNNER_TEMP")
        if raw is None or not raw.strip():
            raise PathError("RUNNER_TEMP is required")
        candidate = Path(raw)
        if not candidate.is_absolute():
            raise PathError("RUNNER_TEMP must be absolute")
        root = candidate / "t18a"
    else:
        raise PathError("unsupported platform")
    _reject_links(root)
    try:
        resolved = root.resolve(strict=True)
    except OSError as exc:
        raise PathError("authorized runtime root must exist") from exc
    if not resolved.is_dir():
        raise PathError("authorized runtime root must be a directory")
    if resolved == SOURCE_ROOT.resolve() or _inside(SOURCE_ROOT.resolve(), resolved):
        raise PathError("runtime root cannot contain the source checkout")
    return resolved


def ensure_runtime_root(environ: Mapping[str, str] | None = None) -> Path:
    """Create the fixed authorized root once, with owner-only permissions."""
    values = os.environ if environ is None else environ
    if os.name == "nt":
        root = AUTHORIZED_WINDOWS_ROOT
        if root.exists():
            return authorized_runtime_root(values)
        root.mkdir(parents=True, mode=0o700)
        return authorized_runtime_root(values)
    raw = values.get("RUNNER_TEMP")
    if raw is None or not raw.strip():
        raise PathError("RUNNER_TEMP is required")
    temp = Path(raw)
    if not temp.is_absolute() or not temp.is_dir():
        raise PathError("RUNNER_TEMP must be an absolute directory")
    root = temp / "t18a"
    root.mkdir(mode=0o700, exist_ok=True)
    return authorized_runtime_root(values)


def validate_run_dir(run_dir: Path, root: Path) -> Path:
    if not run_dir.is_absolute():
        raise PathError("run directory must be absolute")
    _reject_links(run_dir)
    try:
        resolved = run_dir.resolve(strict=True)
    except OSError as exc:
        raise PathError("run directory must exist") from exc
    expected_parent = root / "runs"
    if resolved.parent != expected_parent or UUID_TEXT.fullmatch(resolved.name) is None:
        raise PathError("run directory is outside the authorized layout")
    if not resolved.is_dir():
        raise PathError("run directory must be a directory")
    return resolved


def new_run_dir(root: Path, run_id: str) -> Path:
    if UUID_TEXT.fullmatch(run_id) is None:
        raise PathError("run id must be a UUID")
    parent = root / "runs"
    parent.mkdir(mode=0o700, exist_ok=True)
    path = parent / run_id
    try:
        path.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise PathError("run directory must be new") from exc
    return validate_run_dir(path, root)


def owner_dir(run_dir: Path, name: str) -> Path:
    if name not in {"source", "targets"}:
        raise PathError("unknown runtime owner")
    path = run_dir / name
    if name == "targets":
        path.mkdir(mode=0o700, exist_ok=True)
    return path


def source_dir(run_dir: Path) -> Path:
    return run_dir / "source"


def target_dir(run_dir: Path, case_id: str) -> Path:
    if UUID_TEXT.fullmatch(case_id) is None:
        raise PathError("case id must be a UUID")
    return run_dir / "targets" / case_id


def set_dir(run_dir: Path, set_id: str) -> Path:
    if UUID_TEXT.fullmatch(set_id) is None:
        raise PathError("set id must be a UUID")
    return run_dir / "sets" / set_id


def evidence_dir(run_dir: Path, identity: str) -> Path:
    if UUID_TEXT.fullmatch(identity) is None:
        raise PathError("evidence identity must be a UUID")
    return run_dir / "evidence" / identity


def control_dir(run_dir: Path) -> Path:
    return run_dir / "control"


def directory_usage(root: Path) -> int:
    total = 0
    stack = [root]
    while stack:
        directory = stack.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.is_symlink() or entry.is_junction():
                    raise PathError("links are forbidden in runtime data")
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                else:
                    total += entry.stat(follow_symlinks=False).st_size
    return total


def check_runtime_budget(
    root: Path, additional: int = 0, *, budget: int = AUTHORIZED_RUNTIME_STOP_BYTES
) -> None:
    if budget > AUTHORIZED_RUNTIME_STOP_BYTES:
        raise ContractError("runtime budget cannot exceed the authorized round stop line")
    if directory_usage(root) + additional > budget:
        raise ContractError("runtime budget exceeded")


def check_round_budget(size: int, *, budget: int = MAX_ROUND_BYTES) -> None:
    if budget > MAX_ROUND_BYTES:
        raise ContractError("round budget cannot exceed the authorized hard limit")
    if size > budget:
        raise ContractError("per-round DB/CAS component budget exceeded")


def environment_file(directory: Path) -> Path:
    _reject_links(directory)
    if not directory.is_dir():
        raise EnvironmentError("environment directory must exist")
    for name in ("test.env", ".test.env"):
        candidate = directory / name
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    raise EnvironmentError("TEST environment file is missing")


def read_environment_file(
    path: Path,
) -> dict[str, str]:
    if not path.is_absolute():
        raise EnvironmentError("environment file must be absolute")
    _reject_links(path)
    if not path.is_file():
        raise EnvironmentError("environment file must be a regular file")
    if path.stat().st_size > 8192:
        raise EnvironmentError("environment file is too large")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise EnvironmentError("environment file is unreadable") from exc
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        key, separator, value = line.partition("=")
        if separator != "=" or not key or not value:
            raise EnvironmentError("environment line is malformed")
        if key in values:
            raise EnvironmentError("environment key is duplicated")
        values[key] = value
    if set(values) != ENVIRONMENT_KEYS:
        raise EnvironmentError("environment keys are not exactly the TEST contract")
    if values["TS_ENVIRONMENT"] != "TEST":
        raise EnvironmentError("only TEST is permitted")
    if values["TS_DB_HOST"] not in LOOPBACK_HOSTS:
        raise EnvironmentError("database must be loopback-only")
    try:
        port = int(values["TS_DB_PORT"])
    except ValueError as exc:
        raise EnvironmentError("database port is invalid") from exc
    if not 1 <= port <= 65535:
        raise EnvironmentError("database port is out of range")
    storage = Path(values["TS_STORAGE_ROOT"])
    if not storage.is_absolute():
        raise EnvironmentError("storage root must be absolute")
    return values


def validate_owner_environment(
    directory: Path, *, fixed_port: int | None, expected_storage_parent: Path
) -> tuple[dict[str, str], Path]:
    path = environment_file(directory)
    values = read_environment_file(path)
    if fixed_port is not None and int(values["TS_DB_PORT"]) != fixed_port:
        raise EnvironmentError("authorized fixed port required")
    storage = Path(values["TS_STORAGE_ROOT"])
    _reject_links(storage)
    try:
        resolved = storage.resolve()
    except OSError as exc:
        raise EnvironmentError("storage root cannot be resolved") from exc
    expected = (expected_storage_parent / "storage").resolve()
    if resolved != expected:
        raise EnvironmentError("storage root is outside its runtime owner")
    checkout = SOURCE_ROOT.resolve()
    if resolved == checkout or _inside(checkout, resolved):
        raise EnvironmentError("storage root cannot be inside the source checkout")
    return values, resolved


def fixed_ports_for_platform(platform: str | None = None) -> tuple[int | None, int | None]:
    current = os.name if platform is None else platform
    if current == "nt":
        return SOURCE_PORT, TARGET_PORT
    return None, None


def free_fixed_port(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise PathError(f"authorized port {port} is already in use") from exc


def cas_object_path(root: Path, key: str) -> Path:
    if CAS_KEY.fullmatch(key) is None:
        raise ContractError("invalid CAS key")
    path = root / key
    _reject_links(root)
    for component in (root, root / "sha256", path.parent, path):
        if component.exists() and (component.is_symlink() or component.is_junction()):
            raise PathError("CAS links are forbidden")
    if not _inside(path, root):
        raise PathError("CAS path escapes root")
    return path


def cas_root(storage_root: Path) -> Path:
    return storage_root / "test" / "objects"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def write_json_new(path: Path, value: BaseModel | Mapping[str, Any]) -> str:
    """Write a canonical document exactly once, with fsync and no overwrite."""
    if path.is_symlink() or path.exists():
        raise ContractError("document path must be new")
    parent = path.parent
    _reject_links(parent)
    if not parent.is_dir():
        raise ContractError("document parent must be a real directory")
    document = value.model_dump(mode="json") if isinstance(value, BaseModel) else dict(value)
    data = canonical_bytes(document) + b"\n"
    descriptor, temporary_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
        return hashlib.sha256(data).hexdigest()
    except FileExistsError as exc:
        raise ContractError("document path already exists") from exc
    finally:
        temporary.unlink(missing_ok=True)


def _json_document_bytes(path: Path) -> tuple[bytes, dict[str, Any]]:
    if path.is_symlink() or not path.is_file():
        raise ContractError("document must be a regular file")
    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ContractError("document is too large")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ContractError("document contains duplicate keys")
            result[key] = value
        return result

    try:
        raw = path.read_bytes()
        value: Any = json.loads(raw, object_pairs_hook=unique)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractError("document is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ContractError("document must be a JSON object")
    return raw, cast(dict[str, Any], value)


def read_json_document(path: Path) -> dict[str, Any]:
    return _json_document_bytes(path)[1]


def load_manifest(path: Path) -> RecoveryManifest:
    raw, _ = _json_document_bytes(path)
    try:
        manifest = RecoveryManifest.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError("manifest does not match the v1 contract") from exc
    if manifest.manifest_sha256 != document_digest(manifest, exclude="manifest_sha256"):
        raise IntegrityFailure("manifest digest mismatch")
    if manifest.recovery_set_version != RECOVERY_SET_VERSION:
        raise ContractError("unsupported RecoverySet version")
    for artifact, digest in manifest.artifacts.items():
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ContractError("artifact digest is invalid")
        if artifact.startswith("/") or ".." in Path(artifact).parts:
            raise ContractError("artifact path is invalid")
    return manifest


def load_personal_manifest(
    path: Path,
    *,
    expected_resource: ResourceIdentity | None = None,
    expected_revision: str | None = None,
) -> PersonalRecoveryManifest:
    """Parse only a strict `t18p.recovery-set@1` document; perform no recovery."""
    raw, _ = _json_document_bytes(path)
    try:
        manifest = PersonalRecoveryManifest.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError("manifest does not match the t18p.recovery-set@1 contract") from exc
    if manifest.manifest_sha256 != document_digest(manifest, exclude="manifest_sha256"):
        raise IntegrityFailure("manifest digest mismatch")
    if expected_resource is not None and manifest.source.resource != expected_resource:
        raise IntegrityFailure("manifest source resource mismatch")
    if expected_revision is not None and manifest.source.revision != expected_revision:
        raise IntegrityFailure("manifest source revision mismatch")
    return manifest


def _read_bounded_personal_document(path: Path, label: str) -> bytes:
    if path.is_symlink() or path.is_junction() or not is_regular_file(path):
        raise ContractError(f"{label} must be a regular file")
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_DOCUMENT_BYTES + 1)
    except OSError as exc:
        raise ContractError(f"{label} cannot be read") from exc
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ContractError(f"{label} is too large")
    return raw


def load_personal_coordination(path: Path, *, expected_sha256: str) -> PersonalCoordinationEvidence:
    """Read the fixed coordination.json member and bind it to the manifest digest.

    ``expected_sha256`` is ``manifest.coordination_evidence_sha256``, computed
    over this file's exact bytes. The member must also be the canonical document
    produced by ``write_json_new``.
    """
    if re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None:
        raise ContractError("expected coordination digest is invalid")
    raw = _read_bounded_personal_document(path, "coordination evidence")
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise IntegrityFailure("coordination evidence digest mismatch")
    try:
        evidence = PersonalCoordinationEvidence.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError(
            f"coordination evidence does not match the {PERSONAL_COORDINATION_VERSION} contract"
        ) from exc
    canonical = canonical_bytes(evidence.model_dump(mode="json"))
    # Comparing against the typed serialization also rejects duplicate JSON keys.
    if raw not in (canonical, canonical + b"\n"):
        raise IntegrityFailure("coordination evidence is not canonical")
    return evidence


def load_personal_completion(
    path: Path,
    *,
    manifest: PersonalRecoveryManifest,
    expected_manifest_file_sha256: str,
    expected_completion_file_sha256: str | None = None,
) -> PersonalRecoveryCompletion:
    """Read the fixed completion marker and bind every key to the manifest.

    A missing marker means the staged set was not published and raises
    ``IncompleteSetError``. A present marker must be a canonical regular file
    with no symlink/junction ancestors whose self-digest and every
    source/manifest binding are exact.
    """
    if not isinstance(path, Path) or not path.is_absolute():
        raise ContractError("personal completion marker path must be an absolute Path")
    if not isinstance(expected_manifest_file_sha256, str) or (
        re.fullmatch(r"[0-9a-f]{64}", expected_manifest_file_sha256) is None
    ):
        raise ContractError("expected manifest file digest is invalid")
    if expected_completion_file_sha256 is not None and (
        not isinstance(expected_completion_file_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_completion_file_sha256) is None
    ):
        raise ContractError("expected completion file digest is invalid")
    if not isinstance(manifest, PersonalRecoveryManifest):
        raise ContractError("completion binding requires a personal manifest")
    _reject_links(path)
    if not path.exists():
        raise IncompleteSetError("personal RecoverySet completion marker is missing")
    if not is_regular_file(path):
        raise ContractError("personal completion marker must be a regular file")
    raw = _read_bounded_personal_document(path, "personal completion marker")
    if (
        expected_completion_file_sha256 is not None
        and hashlib.sha256(raw).hexdigest() != expected_completion_file_sha256
    ):
        raise IntegrityFailure("personal completion file digest changed during publication")
    try:
        completion = PersonalRecoveryCompletion.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError(
            f"completion marker does not match the {PERSONAL_COMPLETION_VERSION} contract"
        ) from exc
    if completion.completion_sha256 != document_digest(completion, exclude="completion_sha256"):
        raise IntegrityFailure("completion marker digest mismatch")
    canonical = canonical_bytes(completion.model_dump(mode="json"))
    if raw not in (canonical, canonical + b"\n"):
        raise IntegrityFailure("completion marker is not canonical")
    source = manifest.source
    if (
        completion.recovery_set_version != manifest.recovery_set_version
        or completion.profile != manifest.profile
        or completion.gate_contract != manifest.gate_contract
        or completion.set_id != manifest.set_id
    ):
        raise IntegrityFailure("completion marker does not bind the manifest")
    if completion.run_id != manifest.run_id:
        raise IntegrityFailure("completion run does not match the manifest")
    if completion.operation_id != source.operation_id:
        raise IntegrityFailure("completion operation does not match the manifest source")
    if completion.source_resource_incarnation != source.resource.incarnation:
        raise IntegrityFailure("completion resource does not match the manifest source")
    if completion.schema_revision != source.revision:
        raise IntegrityFailure("completion revision does not match the manifest source")
    if completion.manifest_sha256 != manifest.manifest_sha256:
        raise IntegrityFailure("completion typed manifest digest does not match")
    if completion.manifest_file_sha256 != expected_manifest_file_sha256:
        raise IntegrityFailure("completion manifest file digest does not match")
    if completion.completed_at < manifest.created_at:
        raise IntegrityFailure("completion precedes manifest creation")
    return completion


def new_personal_target_plan(nonce: str) -> PersonalTargetPlan:
    """Build the fixed P3 target plan; this performs no IO and creates nothing."""
    return PersonalTargetPlan(
        plan_version=PERSONAL_TARGET_PLAN_VERSION,
        root=PERSONAL_TARGET_ROOT.as_posix(),
        host=cast(Literal["127.0.0.1"], TEST_HOST),
        port=PERSONAL_TARGET_PORT,
        database=cast(Literal["ai_investment_test"], TEST_DATABASE),
        pgdata=PERSONAL_TARGET_PGDATA.as_posix(),
        cas_root=PERSONAL_TARGET_CAS_ROOT.as_posix(),
        nonce=nonce,
    )


def new_personal_target_intent(
    source: PersonalRecoverySource,
    source_manifest_sha256: str,
    *,
    nonce: str,
    created_at: datetime,
    code_sha: str,
) -> PersonalTargetCreationIntent:
    """Build a draft intent; this performs no IO and creates no target."""
    intent = PersonalTargetCreationIntent(
        intent_version=PERSONAL_TARGET_INTENT_VERSION,
        source_manifest_sha256=source_manifest_sha256,
        source=source,
        target=new_personal_target_plan(nonce),
        created_at=created_at,
        code_sha=code_sha,
        intent_sha256="0" * 64,
    )
    digest = document_digest(intent, exclude="intent_sha256")
    return intent.model_copy(update={"intent_sha256": digest})


def validate_personal_target_separation(source: ResourceIdentity, target: ResourceIdentity) -> None:
    """Reject a created target that reuses the source endpoint or physical identity.

    This is a pure contract check.  It does not read the target, prove that its
    database and CAS are empty, verify creation evidence, or authorize restore.
    """
    if (target.cluster.host, target.cluster.port) != (TEST_HOST, PERSONAL_TARGET_PORT):
        raise ContractError("v2 target requires the approved P3 endpoint")
    if PureWindowsPath(target.cluster.data_directory) != PERSONAL_TARGET_PGDATA:
        raise ContractError("v2 target requires the approved PGDATA path")
    if PureWindowsPath(target.cas.root) != PERSONAL_TARGET_CAS_ROOT:
        raise ContractError("v2 target requires the approved CAS root")
    if (target.database.name, target.database.app_role) != (TEST_DATABASE, EXPECTED_ROLE):
        raise ContractError("v2 target requires the dedicated TEST database and role")
    if target.cluster.system_identifier == source.cluster.system_identifier:
        raise ContractError("v2 target cluster identity equals the source")
    if {target.incarnation, target.cas.nonce} & {source.incarnation, source.cas.nonce}:
        raise ContractError("v2 target reuses a source incarnation or CAS nonce")
    if target.cas.file_identity == source.cas.file_identity:
        raise ContractError("v2 target CAS file identity equals the source")
    if any(
        _personal_paths_overlap(PureWindowsPath(source_path), PureWindowsPath(target_path))
        for source_path in (source.cluster.data_directory, source.cas.root)
        for target_path in (target.cluster.data_directory, target.cas.root)
    ):
        raise ContractError("v2 target paths overlap the source")


def _validate_personal_target_source_manifest(
    expected_source_manifest: PersonalRecoveryManifest,
    expected_source_manifest_sha256: str,
) -> PersonalRecoveryManifest:
    if (
        not isinstance(expected_source_manifest_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_source_manifest_sha256) is None
    ):
        raise ContractError("expected source manifest digest is invalid")
    if not isinstance(expected_source_manifest, PersonalRecoveryManifest):
        raise ContractError("an independent source manifest is required")
    try:
        manifest = PersonalRecoveryManifest.model_validate_json(
            canonical_bytes(expected_source_manifest.model_dump(mode="json"))
        )
    except ValidationError as exc:
        raise ContractError("expected source manifest violates its contract") from exc
    if (
        manifest.manifest_sha256 != expected_source_manifest_sha256
        or document_digest(manifest, exclude="manifest_sha256") != expected_source_manifest_sha256
    ):
        raise IntegrityFailure("expected source manifest digest mismatch")
    return manifest


def load_personal_target_intent(
    path: Path,
    *,
    expected_source_manifest_sha256: str,
    expected_source_manifest: PersonalRecoveryManifest,
) -> PersonalTargetCreationIntent:
    """Read a target draft against a separately supplied manifest and its pinned SHA."""
    manifest = _validate_personal_target_source_manifest(
        expected_source_manifest, expected_source_manifest_sha256
    )
    raw = _read_bounded_personal_document(path, "creation intent")
    try:
        intent = PersonalTargetCreationIntent.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError(
            "creation intent does not match the t18p.target-creation-intent@1 contract"
        ) from exc
    if intent.intent_sha256 != document_digest(intent, exclude="intent_sha256"):
        raise IntegrityFailure("creation intent digest mismatch")
    canonical = canonical_bytes(intent.model_dump(mode="json"))
    if raw not in (canonical, canonical + b"\n"):
        raise IntegrityFailure("creation intent is not canonical")
    _bind_personal_target_intent_source(intent, manifest)
    return intent


def _bind_personal_target_intent_source(
    intent: PersonalTargetCreationIntent, manifest: PersonalRecoveryManifest
) -> None:
    if intent.source_manifest_sha256 != manifest.manifest_sha256:
        raise IntegrityFailure("creation intent does not match the source manifest pin")
    if intent.source != manifest.source:
        raise IntegrityFailure("creation intent source does not match the pinned manifest source")
    if intent.created_at < manifest.created_at:
        raise IntegrityFailure("creation intent precedes the pinned manifest")


def load_personal_target_creation_receipt(
    path: Path,
    *,
    expected_receipt_sha256: str,
    expected_intent: PersonalTargetCreationIntent,
    expected_intent_sha256: str,
    expected_source_manifest_sha256: str,
    expected_source_manifest: PersonalRecoveryManifest,
) -> PersonalTargetCreationReceipt:
    """Read one v2 creation receipt against independent receipt, intent and source pins.

    ``expected_receipt_sha256`` is the caller's independent pin of the
    canonical receipt self-digest. ``expected_intent`` is the independently
    fixed creation intent, and must itself be the exact typed intent pinned by
    ``expected_intent_sha256`` and bound to ``expected_source_manifest_sha256``.
    The receipt's own reported intent or receipt digest is never accepted as
    either independent pin.

    The returned value is only the associated receipt content. It observes no
    target, database, filesystem or process, and is neither a Verified/clean
    target result nor an approval, restore authorization or PASS.
    """
    for label, value in (
        ("expected receipt digest", expected_receipt_sha256),
        ("expected intent digest", expected_intent_sha256),
    ):
        if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
            raise ContractError(f"{label} is invalid")
    if not isinstance(expected_intent, PersonalTargetCreationIntent):
        raise ContractError("an independently pinned creation intent is required")
    try:
        intent = PersonalTargetCreationIntent.model_validate_json(
            canonical_bytes(expected_intent.model_dump(mode="json"))
        )
    except ValidationError as exc:
        raise ContractError("pinned creation intent violates its contract") from exc
    if intent.intent_sha256 != document_digest(intent, exclude="intent_sha256"):
        raise IntegrityFailure("pinned creation intent digest mismatch")
    if intent.intent_sha256 != expected_intent_sha256:
        raise IntegrityFailure("pinned creation intent does not match the independent pin")
    manifest = _validate_personal_target_source_manifest(
        expected_source_manifest, expected_source_manifest_sha256
    )
    _bind_personal_target_intent_source(intent, manifest)

    raw = _read_bounded_personal_document(path, "target creation receipt")
    try:
        receipt = PersonalTargetCreationReceipt.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError(
            "target creation receipt does not match the "
            f"{PERSONAL_TARGET_CREATION_RECEIPT_VERSION} contract"
        ) from exc
    if receipt.receipt_version != PERSONAL_TARGET_CREATION_RECEIPT_VERSION:
        raise ContractError("unsupported target creation receipt version")
    if receipt.receipt_sha256 != document_digest(receipt, exclude="receipt_sha256"):
        raise IntegrityFailure("target creation receipt digest mismatch")
    canonical = canonical_bytes(receipt.model_dump(mode="json"))
    if raw not in (canonical, canonical + b"\n"):
        raise IntegrityFailure("target creation receipt is not canonical")
    if receipt.receipt_sha256 != expected_receipt_sha256:
        raise IntegrityFailure("target creation receipt does not match the independent pin")
    if receipt.intent_sha256 != intent.intent_sha256:
        raise IntegrityFailure("target creation receipt does not bind the pinned intent")
    if receipt.created_at < intent.created_at:
        raise IntegrityFailure("target creation receipt precedes the pinned intent")
    if receipt.code_sha != intent.code_sha:
        raise IntegrityFailure("target creation receipt code SHA differs from the pinned intent")

    target = receipt.target
    if target.incarnation != intent.target.nonce:
        raise ContractError("target resource incarnation differs from the creation intent nonce")
    validate_personal_target_separation(intent.source.resource, target)

    members = (receipt.root_file_identity, receipt.pgdata_file_identity, target.cas.file_identity)
    if manifest.source.resource.cas.file_identity in members:
        raise ContractError("target physical identity is reused across members")
    return receipt


def personal_target_precreation(intent: PersonalTargetCreationIntent) -> PersonalTargetPrecreation:
    """Return the only draft state: a legal target that has not been created.

    A valid intent is not creation evidence, an empty-DB/CAS proof, a PASS
    marker, or an admission authorization.
    """
    try:
        intent = PersonalTargetCreationIntent.model_validate_json(
            canonical_bytes(intent.model_dump(mode="json"))
        )
    except ValidationError as exc:
        raise ContractError("creation intent violates its contract") from exc
    if intent.intent_sha256 != document_digest(intent, exclude="intent_sha256"):
        raise IntegrityFailure("creation intent digest mismatch")
    return PersonalTargetPrecreation(
        intent_sha256=intent.intent_sha256,
        source_manifest_sha256=intent.source_manifest_sha256,
        state="DRAFT_NOT_CREATED",
        evidence="NONE",
        clean_qualified=False,
    )


def load_completion(path: Path, manifest: RecoveryManifest) -> CompletionMarker:
    raw, _ = _json_document_bytes(path)
    try:
        marker = CompletionMarker.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError("completion marker does not match v1") from exc
    if (
        marker.recovery_set_version != RECOVERY_SET_VERSION
        or marker.set_id != manifest.set_id
        or marker.operation_id != manifest.operation_id
        or marker.manifest_sha256 != manifest.manifest_sha256
    ):
        raise IntegrityFailure("completion marker does not bind the manifest")
    return marker


def load_restore_receipt(path: Path, manifest: RecoveryManifest, case_id: str) -> RestoreReceipt:
    raw, _ = _json_document_bytes(path)
    try:
        receipt = RestoreReceipt.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError("restore receipt does not match v1") from exc
    if receipt.receipt_sha256 != document_digest(receipt, exclude="receipt_sha256"):
        raise IntegrityFailure("restore receipt digest mismatch")
    if (
        receipt.set_id != manifest.set_id
        or receipt.run_id != manifest.run_id
        or receipt.manifest_sha256 != manifest.manifest_sha256
        or receipt.case_id != case_id
    ):
        raise IntegrityFailure("restore receipt does not bind the set and case")
    return receipt


def load_creation_intent(path: Path) -> CreationIntent:
    raw, _ = _json_document_bytes(path)
    try:
        intent = CreationIntent.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError("creation intent does not match v1") from exc
    if intent.intent_sha256 != document_digest(intent, exclude="intent_sha256"):
        raise IntegrityFailure("creation intent digest mismatch")
    if intent.intent_version != "t18a.creation-intent@1":
        raise ContractError("unsupported creation intent version")
    if not Path(intent.owner).is_absolute():
        raise PathError("creation intent owner must be absolute")
    return intent


def load_creation_receipt(path: Path) -> CreationReceipt:
    raw, _ = _json_document_bytes(path)
    try:
        receipt = CreationReceipt.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError("creation receipt does not match v1") from exc
    if receipt.receipt_sha256 != document_digest(receipt, exclude="receipt_sha256"):
        raise IntegrityFailure("creation receipt digest mismatch")
    if receipt.receipt_version != "t18a.creation@1":
        raise ContractError("unsupported creation receipt version")
    if not Path(receipt.cluster).is_absolute() or not Path(receipt.owner).is_absolute():
        raise PathError("creation receipt paths must be absolute")
    return receipt


def load_verify_receipt(path: Path) -> VerifyReceipt:
    raw, _ = _json_document_bytes(path)
    try:
        receipt = VerifyReceipt.model_validate_json(raw)
    except ValidationError as exc:
        raise ContractError("verify receipt does not match v1") from exc
    if receipt.receipt_sha256 != document_digest(receipt, exclude="receipt_sha256"):
        raise IntegrityFailure("verify receipt digest mismatch")
    if receipt.receipt_version != "t18a.verify-receipt@1":
        raise ContractError("unsupported verify receipt version")
    return receipt


def ensure_no_symlink(path: Path, label: str) -> Path:
    _reject_links(path)
    try:
        return path.resolve(strict=True)
    except OSError as exc:
        raise PathError(f"{label} must exist") from exc


def is_regular_file(path: Path) -> bool:
    try:
        mode = path.stat(follow_symlinks=False).st_mode
    except OSError:
        return False
    return stat.S_ISREG(mode)


__all__ = [
    "ADMIN_ROLE",
    "ALLOWED_EXTRA_SCHEMA",
    "AUTHORIZED_ROUND_ADDITIONAL_BYTES",
    "AUTHORIZED_ROUND_BASELINE_BYTES",
    "AUTHORIZED_RUNTIME_STOP_BYTES",
    "AUTHORIZED_WINDOWS_ROOT",
    "BACKUP_ROLE",
    "BOUNDARIES",
    "CAS_COMPANION_HASH",
    "CAS_KEY",
    "CAS_REFERENCE_COLUMNS",
    "CompletionMarker",
    "ContractError",
    "DOMAIN_SCHEMAS",
    "DatabaseArtifact",
    "ENVIRONMENT_KEYS",
    "EXPECTED_DATABASE",
    "EXPECTED_ROLE",
    "EnvironmentError",
    "FrozenModel",
    "GIT_SHA",
    "IncompleteSetError",
    "IntegrityFailure",
    "IsolationFailure",
    "MAX_ROUND_BYTES",
    "MAX_RUNTIME_BYTES",
    "NESTED_CAS_KEYS",
    "PathError",
    "PERSONAL_COORDINATION_MEMBER",
    "PERSONAL_COORDINATION_VERSION",
    "PERSONAL_COMPLETION_VERSION",
    "PERSONAL_CLUSTER_ROLES_VERIFICATION_VERSION",
    "PERSONAL_GENERATION_PAIRING_VERSION",
    "PERSONAL_OWNER_CLOSURE_COMPARISON_VERSION",
    "PERSONAL_OWNER_CLOSURE_EXPECTATION_VERSION",
    "PERSONAL_PERMISSIONS_COMPARISON_VERSION",
    "PERSONAL_PUBLICATION_VERSION",
    "PERSONAL_RECOVERY_PROFILE",
    "PERSONAL_RECOVERY_SET_VERSION",
    "PERSONAL_STABLE_CONTENT_COMPARISON_VERSION",
    "PERSONAL_STRUCTURE_SEQUENCE_COMPARISON_VERSION",
    "PERSONAL_SEQUENCE_READINESS_VERSION",
    "PERSONAL_TARGET_CAS_ROOT",
    "PERSONAL_TARGET_CREATION_RECEIPT_VERSION",
    "PERSONAL_TARGET_INTENT_VERSION",
    "PERSONAL_TARGET_PGDATA",
    "PERSONAL_TARGET_PLAN_VERSION",
    "PERSONAL_TARGET_PORT",
    "PERSONAL_TARGET_ROOT",
    "PERSONAL_TARGET_VERIFICATION_VERSION",
    "PersonalCoordinationEvidence",
    "PersonalClusterRolesCoverage",
    "PersonalClusterRolesVerification",
    "PersonalGenerationPairingCoverage",
    "PersonalGenerationPairingReceipt",
    "PersonalOwnerClosureComparison",
    "PersonalOwnerClosureExpectation",
    "PersonalOwnerEvidenceExpectation",
    "PersonalPermissionsComparison",
    "PersonalPermissionsCoverage",
    "PersonalRecoveryManifest",
    "PersonalRecoveryCompletion",
    "PersonalRecoveryPublication",
    "PersonalRecoveryPublicationCoverage",
    "PersonalRecoverySource",
    "PersonalSequenceReadinessCoverage",
    "PersonalSequenceReadinessEntry",
    "PersonalSequenceReadinessReceipt",
    "PersonalStableContentComparison",
    "PersonalStableContentCoverage",
    "PersonalStructureSequenceComparison",
    "PersonalStructureSequenceCoverage",
    "PersonalTargetCreationReceipt",
    "PersonalTargetCreationIntent",
    "PersonalTargetPlan",
    "PersonalTargetPrecreation",
    "PersonalTargetVerificationCoverage",
    "PersonalTargetVerificationReceipt",
    "RECOVERY_SET_VERSION",
    "RESTORE_RECEIPT_VERSION",
    "RESTORE_STAGE_NAMES",
    "RecoveryError",
    "RecoveryManifest",
    "ReferenceClosure",
    "RestoreReceipt",
    "SCHEMA_REVISION",
    "SOURCE_PORT",
    "SOURCE_ROOT",
    "STAGE_NAMES",
    "SessionFailure",
    "SourceIdentity",
    "StageRecord",
    "TARGET_PORT",
    "ToolFailure",
    "UUID_TEXT",
    "VERIFY_ROLE",
    "VerificationFailure",
    "CASInventory",
    "CASObject",
    "authorized_runtime_root",
    "canonical_bytes",
    "canonical_digest",
    "cas_object_path",
    "cas_root",
    "check_round_budget",
    "check_runtime_budget",
    "control_dir",
    "directory_usage",
    "document_digest",
    "ensure_no_symlink",
    "ensure_runtime_root",
    "environment_file",
    "evidence_dir",
    "file_sha256",
    "fixed_ports_for_platform",
    "free_fixed_port",
    "is_regular_file",
    "load_completion",
    "load_manifest",
    "load_personal_coordination",
    "load_personal_completion",
    "load_personal_manifest",
    "load_personal_target_creation_receipt",
    "load_personal_target_intent",
    "load_restore_receipt",
    "new_personal_target_intent",
    "new_personal_target_plan",
    "new_run_dir",
    "owner_dir",
    "personal_target_precreation",
    "read_environment_file",
    "read_json_document",
    "set_dir",
    "source_dir",
    "target_dir",
    "validate_owner_environment",
    "validate_personal_target_separation",
    "validate_run_dir",
    "write_json_new",
]
