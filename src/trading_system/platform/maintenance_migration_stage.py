"""Register only the bounded T18 maintenance migration phases.

This module records the contract's ``CLOSED -> MIGRATING`` and
``MIGRATING -> VERIFYING`` phases. The phase registrations never run DDL, a
migration tool or a role/privilege change. A caller must supply an exact,
approved target release manifest and an exact migration intent; a boolean
"approved" or "verified" input is deliberately not part of the interface.

The separate ``_apply_fixed_scheduler_migration_locked`` core applies only the
reviewed ``0025_learning_review -> 0026_scheduler`` Alembic asset on an
already-locked provision connection. It is internal, non-deployable, opens no
connection, acquires no lock and never commits; the outer admission, locks,
barriers, approval original and rollback stay caller-owned.

The controlled caller must obtain the approval pin independently of the
migration intent. The original is read from the bound CAS and checked before
registration. The source of that trusted pin is the caller's responsibility.
Full release verification and the later
``READY_TO_RELEASE`` transition remain outside this module.

The existing release manifest does not carry a separate expected database
schema-inventory digest. The ``MIGRATING -> VERIFYING`` step therefore binds
the measured revision and canonical inventory digest to the approved chain,
but it does not claim full target-schema equivalence. That comparison remains
part of the independent VERIFYING/READY work.

The product write path is the certificate-bound ``ReleaseController``. The
internal locked cores are not standalone entries and require the caller's
in-lock recheck callback before any phase write.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, Self

from alembic.migration import MigrationContext
from alembic.operations import Operations
from pydantic import field_validator, model_validator
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, MultipleResultsFound, NoResultFound
from sqlalchemy.pool import NullPool

from trading_system.platform import maintenance_close
from trading_system.platform.maintenance_cas import verify_maintenance_cas
from trading_system.platform.maintenance_contracts import (
    Epoch,
    GateSnapshot,
    Hash,
    Identifier,
    MaintenanceValue,
    Nonce,
    ResourceIdentity,
    Timestamp,
)
from trading_system.platform.maintenance_observer import (
    Event,
    _generation_events,
    _observer_snapshot,
    _read_history,
)
from trading_system.platform.maintenance_overlay_install import _read_provision
from trading_system.platform.maintenance_physical import verify_maintenance_cluster
from trading_system.platform.maintenance_release_checkout import maintenance_checkout_identity
from trading_system.platform.maintenance_release_transport import (
    TEST_DATABASE,
    TEST_HOST,
    TEST_PORT,
)
from trading_system.platform.maintenance_session import _event_hash, read_gate
from trading_system.platform.release_manifest import (
    MigrationEntry,
    ReleaseManifest,
    canonical_bytes,
    canonical_digest,
    compare_release,
)

INTENT_CONTRACT: Literal["t18.personal-migration-intent@2"] = "t18.personal-migration-intent@2"
OUTCOME_CONTRACT: Literal["t18.personal-migration-outcome@2"] = "t18.personal-migration-outcome@2"
_SOURCE_STATES = {"CLOSED": "MIGRATING", "MIGRATING": "VERIFYING"}

FIXED_FROM_REVISION: Literal["0025_learning_review"] = "0025_learning_review"
FIXED_TO_REVISION: Literal["0026_scheduler"] = "0026_scheduler"
_PROVISION_ROLE: Literal["ts_bootstrap_admin"] = "ts_bootstrap_admin"
_MIGRATION_ROLE: Literal["ts_test"] = "ts_test"
_CHECKOUT_ROOT = Path(__file__).resolve(strict=True).parents[3]
_FIXED_ASSET = _CHECKOUT_ROOT / "migrations" / "versions" / "0026_scheduler.py"


def _validate_chain(chain: tuple[MigrationEntry, ...]) -> None:
    if not chain or chain[0].parent is not None:
        raise ValueError("Migration chain must start at its root")
    seen: set[str] = set()
    previous: str | None = None
    for entry in chain:
        if entry.parent != previous or entry.revision in seen:
            raise ValueError("Migration chain must be a unique ordered single head")
        seen.add(entry.revision)
        previous = entry.revision


def _source_state(expected: GateSnapshot) -> Literal["CLOSED", "MIGRATING"]:
    if expected.state == "CLOSED":
        return "CLOSED"
    if expected.state == "MIGRATING":
        return "MIGRATING"
    raise ValueError("Migration phase requires a CLOSED or MIGRATING gate")


class MigrationApprovalRef(MaintenanceValue):
    kind: Literal["MIGRATION_APPROVAL"]
    approval_id: Nonce
    sha256: Hash


class MigrationIntent(MaintenanceValue):
    contract: Literal["t18.personal-migration-intent@2"]
    intent_id: Nonce
    resource: ResourceIdentity
    operation_id: Nonce
    from_epoch: Epoch
    from_release_hash: Hash | None
    to_release_hash: Hash
    observed_schema_revision: Identifier
    target_schema_revision: Identifier
    migration_chain: tuple[MigrationEntry, ...]
    approval: MigrationApprovalRef
    approved_by: Identifier
    approved_at: Timestamp

    @model_validator(mode="after")
    def exact_migration_scope(self) -> Self:
        _validate_chain(self.migration_chain)
        revisions = [entry.revision for entry in self.migration_chain]
        if self.target_schema_revision != revisions[-1]:
            raise ValueError("Target revision must be the migration chain head")
        if self.observed_schema_revision == self.target_schema_revision:
            raise ValueError("Migration intent must target a different schema revision")
        if self.observed_schema_revision != "empty" and (
            self.observed_schema_revision not in revisions
            or revisions.index(self.observed_schema_revision) == len(revisions) - 1
        ):
            raise ValueError("Observed revision is outside the approved migration chain")
        if self.resource.cluster.host != "127.0.0.1":
            raise ValueError("Migration registration requires the dedicated IPv4 TEST endpoint")
        return self

    def evidence_sha256(self) -> str:
        return canonical_digest(self.model_dump(mode="json"))


class MigrationApprovalOriginal(MaintenanceValue):
    contract: Literal["t18.personal-migration-approval@2"]
    approval_id: Nonce
    scope_sha256: Hash


class MigrationOutcome(MaintenanceValue):
    contract: Literal["t18.personal-migration-outcome@2"]
    intent_sha256: Hash
    resource: ResourceIdentity
    operation_id: Nonce
    observed_schema_revision: Identifier
    target_schema_revision: Identifier
    migration_chain: tuple[MigrationEntry, ...]
    schema_inventory_sha256: Hash
    measured_at: Timestamp
    measured_by: Identifier

    @field_validator("migration_chain")
    @classmethod
    def ordered_chain(cls, value: tuple[MigrationEntry, ...]) -> tuple[MigrationEntry, ...]:
        _validate_chain(value)
        return value

    @model_validator(mode="after")
    def exact_measured_outcome(self) -> Self:
        if self.observed_schema_revision != self.target_schema_revision:
            raise ValueError("Measured schema revision does not equal the target revision")
        if self.target_schema_revision != self.migration_chain[-1].revision:
            raise ValueError("Measured target must be the approved migration chain head")
        return self

    def evidence_sha256(self) -> str:
        return canonical_digest(self.model_dump(mode="json"))


class MigrationStageReceipt(MaintenanceValue):
    resource: ResourceIdentity
    operation_id: Nonce
    from_state: Literal["CLOSED", "MIGRATING"]
    to_state: Literal["MIGRATING", "VERIFYING"]
    expected_epoch: Epoch
    actual_epoch: Epoch
    event_hash: Hash
    evidence_sha256: Hash

    @model_validator(mode="after")
    def direct_transition(self) -> Self:
        if _SOURCE_STATES.get(self.from_state) != self.to_state:
            raise ValueError("Migration receipt is not a direct phase transition")
        if self.actual_epoch != self.expected_epoch + 1:
            raise ValueError("Migration phase must advance exactly one epoch")
        return self


class MigrationStageCommitUnknown(RuntimeError):
    """The commit response is unknown; resolve it through an observer readback."""

    def __init__(self, receipt: MigrationStageReceipt) -> None:
        super().__init__("Migration phase commit outcome requires observer readback")
        self.receipt = receipt


def _validate_intent(
    expected: GateSnapshot,
    intent: MigrationIntent,
    release: ReleaseManifest,
    *,
    source_state: Literal["CLOSED", "MIGRATING"],
) -> MigrationIntent:
    expected = GateSnapshot.model_validate(expected.model_dump())
    intent = MigrationIntent.model_validate(intent.model_dump())
    release = ReleaseManifest.model_validate(release.model_dump())
    if expected.state != source_state:
        raise ValueError(f"Migration registration requires {source_state}")
    if expected.runtime_session.state == "ACTIVE":
        raise ValueError("Migration registration requires a drained, non-active session")
    _verify_intent_scope(expected, intent)
    if (
        release.manifest_hash != intent.to_release_hash
        or release.operation_id != intent.operation_id
        or release.config_profile.resource != intent.resource
        or release.observed_schema_revision != intent.observed_schema_revision
        or release.target_revision != intent.target_schema_revision
        or release.migration_chain != intent.migration_chain
        or release.compatibility.from_release_hash != intent.from_release_hash
        or release.tested_sha != release.code_commit
    ):
        raise ValueError("Approved release manifest does not match the migration intent")
    comparison = compare_release(release, release)
    if not comparison.matches:
        raise ValueError(
            "Approved release manifest is not complete: " + ", ".join(comparison.differences)
        )
    if intent.approved_at < release.created_at:
        raise ValueError("Migration approval predates the approved target release")
    return intent


def _verify_intent_scope(expected: GateSnapshot, intent: MigrationIntent) -> None:
    if expected.resource != intent.resource:
        raise ValueError("Migration intent does not match the admitted resource")
    if expected.state == "CLOSED":
        if expected.epoch != intent.from_epoch:
            raise ValueError("Migration intent is bound to a different CLOSED epoch")
        if expected.to_release_hash != intent.from_release_hash:
            raise ValueError("Migration intent does not start at the closed release")
        if expected.operation_id == intent.operation_id:
            raise ValueError("Migration intent requires a new maintenance operation")
    elif (
        expected.epoch != intent.from_epoch + 1
        or expected.operation_id != intent.operation_id
        or expected.from_release_hash != intent.from_release_hash
        or expected.to_release_hash != intent.to_release_hash
    ):
        raise ValueError("MIGRATING gate does not directly follow the intent")


def _validate_outcome(intent: MigrationIntent, outcome: MigrationOutcome) -> None:
    outcome = MigrationOutcome.model_validate(outcome.model_dump())
    if (
        outcome.intent_sha256 != intent.evidence_sha256()
        or outcome.resource != intent.resource
        or outcome.operation_id != intent.operation_id
        or outcome.target_schema_revision != intent.target_schema_revision
        or outcome.observed_schema_revision != intent.target_schema_revision
        or outcome.migration_chain != intent.migration_chain
    ):
        raise ValueError("Measured schema outcome does not match the approved migration intent")
    if outcome.measured_at < intent.approved_at:
        raise ValueError("Schema outcome predates the approved migration intent")


def _read_schema_revision(connection: Connection) -> str:
    if connection.scalar(text("SELECT to_regclass('public.alembic_version')")) is None:
        return "empty"
    revisions = connection.scalars(text("SELECT version_num FROM public.alembic_version")).all()
    if len(revisions) != 1 or type(revisions[0]) is not str:
        raise ValueError("Exactly one schema revision is required")
    revision = revisions[0]
    if not revision or any(character.isspace() for character in revision):
        raise ValueError("Schema revision is not a single identifier")
    return revision


def _schema_inventory(connection: Connection) -> dict[str, Any]:
    from trading_system.platform.recovery import schema_inventory

    # The recovery scanner uses psycopg's raw SQL interface. Keep its reads in
    # the same read-only transaction as the revision and timestamp.
    return schema_inventory(connection.connection.driver_connection, t18p_tls_overlay=True)


def _measure_migration_outcome(
    connection: Connection, intent: MigrationIntent
) -> tuple[MigrationOutcome, dict[str, Any]]:
    if _read_schema_revision(connection) != intent.target_schema_revision:
        raise ValueError("Actual schema revision is not the approved target")
    inventory = _schema_inventory(connection)
    if not isinstance(inventory, dict) or not inventory:
        raise ValueError("Actual schema inventory is empty or malformed")
    measured_at = connection.scalar(text("SELECT clock_timestamp()"))
    measured_by = connection.scalar(text("SELECT session_user"))
    outcome = MigrationOutcome(
        contract=OUTCOME_CONTRACT,
        intent_sha256=intent.evidence_sha256(),
        resource=intent.resource,
        operation_id=intent.operation_id,
        observed_schema_revision=intent.target_schema_revision,
        target_schema_revision=intent.target_schema_revision,
        migration_chain=intent.migration_chain,
        schema_inventory_sha256=canonical_digest(inventory),
        measured_at=measured_at,
        measured_by=measured_by,
    )
    _validate_outcome(intent, outcome)
    return outcome, inventory


@contextmanager
def _schema_snapshot(engine: Engine, expected: GateSnapshot) -> Iterator[Connection]:
    """Measure with the existing provision identity while the operator holds the barrier."""
    if not isinstance(engine.pool, NullPool):
        raise ValueError("Schema measurement requires a dedicated non-pooled connection")
    with engine.connect() as connection, connection.begin():
        driver = connection.connection.driver_connection
        if connection.dialect.name != "postgresql" or driver is None or driver.autocommit:
            raise ValueError("Schema measurement requires a PostgreSQL transaction")
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        connection.execute(text("SET LOCAL search_path TO pg_catalog, public"))
        identity = connection.execute(
            text("""
                SELECT current_user, session_user, current_database(),
                       inet_server_addr()::text, inet_server_port(),
                       (SELECT oid::bigint FROM pg_catalog.pg_database
                        WHERE datname=current_database()),
                       current_setting('transaction_isolation'),
                       current_setting('transaction_read_only')
            """)
        ).one()
        resource = expected.resource
        if tuple(identity) != (
            "ts_bootstrap_admin",
            "ts_bootstrap_admin",
            resource.database.name,
            resource.cluster.host + "/32",
            resource.cluster.port,
            resource.database.oid,
            "repeatable read",
            "on",
        ):
            raise ValueError("Schema measurement provision identity or physical endpoint mismatch")
        verify_maintenance_cluster(connection, resource.cluster)
        if read_gate(connection) != expected:
            raise ValueError("Schema measurement gate does not match the locked phase")
        yield connection


def _verify_after_measurement(connection: Connection, expected: GateSnapshot) -> None:
    connection.execute(text("SELECT pg_catalog.pg_stat_clear_snapshot()"))
    maintenance_close._verify_drained(connection, expected)


def _advance_migration_stage(
    connection: Connection,
    expected: GateSnapshot,
    to_state: Literal["MIGRATING", "VERIFYING"],
    evidence_sha256: str,
    *,
    intent: MigrationIntent,
) -> MigrationStageReceipt:
    source_state = _source_state(expected)
    if _SOURCE_STATES.get(source_state) != to_state:
        raise ValueError("Migration phase is not a permitted direct transition")
    _verify_intent_scope(expected, intent)
    _event_hash(evidence_sha256)
    connection.execute(
        text("SELECT gate_id FROM platform.maintenance_gate WHERE gate_id=1 FOR UPDATE")
    ).scalar_one()
    if read_gate(connection) != expected:
        raise ValueError("Migration gate changed before the phase write")
    connection.execute(text("SET LOCAL synchronous_commit = on"))
    changed = connection.execute(
        text("""
            UPDATE platform.maintenance_gate
               SET state=:after, epoch=epoch+1, reason='maintenance migration phase',
                   actor=session_user, operation_id=CAST(:operation AS uuid),
                   from_release_hash=:from_release, to_release_hash=:release
             WHERE gate_id=1 AND state=:before AND epoch=:epoch
               AND gate_contract=:contract
               AND resource_incarnation=CAST(:resource AS uuid)
               AND operation_id IS NOT DISTINCT FROM CAST(:old_operation AS uuid)
               AND from_release_hash IS NOT DISTINCT FROM :old_from_release
               AND to_release_hash IS NOT DISTINCT FROM :old_release
        """),
        {
            "after": to_state,
            "before": expected.state,
            "epoch": expected.epoch,
            "contract": expected.gate_contract,
            "resource": expected.resource.incarnation,
            "operation": intent.operation_id,
            "from_release": intent.from_release_hash,
            "old_operation": expected.operation_id,
            "old_from_release": expected.from_release_hash,
            "old_release": expected.to_release_hash,
            "release": intent.to_release_hash,
        },
    )
    if changed.rowcount != 1:
        raise ValueError("Migration phase changed before the conditional update")
    event_hash = _event_hash(
        connection.scalar(
            text("""
                INSERT INTO platform.maintenance_events (
                    operation_id, authorization_id, gate_contract, event_kind, from_state, to_state,
                    expected_epoch, actual_epoch, resource_incarnation, release_hash,
                    evidence_sha256, result, actor, reason
                ) VALUES (
                    CAST(:operation AS uuid), CAST(:authorization AS uuid), :contract,
                    'STATE_TRANSITION', :before, :after, :epoch, :next_epoch,
                    CAST(:resource AS uuid), :release,
                    :evidence, 'APPLIED', session_user, 'maintenance migration phase'
                ) RETURNING event_hash
            """),
            {
                "operation": intent.operation_id,
                "authorization": intent.approval.approval_id if source_state == "CLOSED" else None,
                "contract": expected.gate_contract,
                "before": expected.state,
                "after": to_state,
                "epoch": expected.epoch,
                "next_epoch": expected.epoch + 1,
                "resource": expected.resource.incarnation,
                "release": intent.to_release_hash,
                "evidence": evidence_sha256,
            },
        )
    )
    actual = read_gate(connection)
    if (
        actual.state != to_state
        or actual.epoch != expected.epoch + 1
        or actual.operation_id != intent.operation_id
        or actual.resource != expected.resource
        or actual.from_release_hash != intent.from_release_hash
        or actual.to_release_hash != intent.to_release_hash
        or actual.last_verified_hash != expected.last_verified_hash
        or actual.runtime_session != expected.runtime_session
    ):
        raise ValueError("Migration phase readback does not match the atomic write")
    return MigrationStageReceipt(
        resource=expected.resource,
        operation_id=intent.operation_id,
        from_state=source_state,
        to_state=to_state,
        expected_epoch=expected.epoch,
        actual_epoch=actual.epoch,
        event_hash=event_hash,
        evidence_sha256=evidence_sha256,
    )


def _verify_registered_intent(
    connection: Connection, expected: GateSnapshot, intent: MigrationIntent
) -> None:
    connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    gate, history = _read_history(connection, expected.resource)
    if gate != expected:
        raise ValueError("Gate changed before the registered migration intent check")
    _verify_intent_event(history, expected, intent)


def _verify_intent_event(
    history: list[Event], expected: GateSnapshot, intent: MigrationIntent
) -> None:
    active = _generation_events(history, expected.resource.incarnation)
    prior = [
        event
        for event in active
        if event["result"] == "APPLIED"
        and event["event_kind"] == "STATE_TRANSITION"
        and event["from_state"] == "CLOSED"
        and event["to_state"] == "MIGRATING"
        and event["actual_epoch"] == expected.epoch
    ]
    if len(prior) != 1:
        raise ValueError("MIGRATING requires the exact registered intent event")
    event = prior[0]
    if (
        event["operation_key"] != intent.operation_id
        or event["expected_epoch"] != intent.from_epoch
        or event["release_hash"] != intent.to_release_hash
        or str(event["authorization_id"]) != intent.approval.approval_id
        or event["evidence_sha256"] != intent.evidence_sha256()
    ):
        raise ValueError("Migration intent does not match its durable registration")


def _verify_approval_original(
    expected: GateSnapshot, intent: MigrationIntent, approved_digest: str
) -> None:
    # This pin must come from the controlled launcher's trusted approval input.
    if _event_hash(approved_digest) != intent.approval.sha256:
        raise ValueError("Migration intent does not match the pinned approval")
    cas = verify_maintenance_cas(expected.resource.cas)
    content = cas.read(f"sha256/{approved_digest[:2]}/{approved_digest}")
    original = MigrationApprovalOriginal.model_validate_json(content)
    scope_sha256 = canonical_digest(intent.model_dump(mode="json", exclude={"approval"}))
    if (
        original.approval_id != intent.approval.approval_id
        or original.scope_sha256 != scope_sha256
        or content != canonical_bytes(original.model_dump(mode="json"))
    ):
        raise ValueError("Pinned approval original does not bind the exact migration intent")


def _retain_phase_original(expected: GateSnapshot, value: dict[str, Any], digest: str) -> None:
    content = canonical_bytes(value)
    if canonical_digest(value) != digest:
        raise ValueError("Migration evidence digest does not match the original")
    cas = verify_maintenance_cas(expected.resource.cas)
    key = f"sha256/{digest[:2]}/{digest}"
    if cas.put_bytes(content) != key or cas.read(key) != content:
        raise ValueError("Migration evidence could not be read back before phase registration")


def _verify_observed_original(expected: GateSnapshot, intent: MigrationIntent, digest: str) -> None:
    cas = verify_maintenance_cas(expected.resource.cas)
    content = cas.read(f"sha256/{digest[:2]}/{digest}")
    if expected.state == "CLOSED":
        if content != canonical_bytes(intent.model_dump(mode="json")):
            raise ValueError("Durable migration intent differs from its approved original")
        return
    outcome = MigrationOutcome.model_validate_json(content)
    _validate_outcome(intent, outcome)
    if content != canonical_bytes(outcome.model_dump(mode="json")):
        raise ValueError("Durable migration outcome differs from its canonical original")
    inventory_digest = outcome.schema_inventory_sha256
    cas.read(f"sha256/{inventory_digest[:2]}/{inventory_digest}")


def _commit_phase(connection: Connection, receipt: MigrationStageReceipt) -> None:
    try:
        connection.commit()
    except DBAPIError as error:
        sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
        if (
            error.connection_invalidated
            or sqlstate is None
            or sqlstate == "40003"
            or str(sqlstate).startswith("08")
        ):
            raise MigrationStageCommitUnknown(receipt) from None
        raise


def _record_closed_to_migrating_locked(
    connection: Connection,
    expected: GateSnapshot,
    intent: MigrationIntent,
    *,
    schema_engine: Engine,
    approved_digest: str,
    before_write: Callable[[], None],
) -> MigrationStageReceipt:
    """Register the intent on an already-locked operator connection.

    The caller owns the operator/lifecycle OS locks, the database barrier and
    the CAS lock on this same connection. This internal entry is reused by the
    trusted local release controller and is not a standalone write path.
    """
    _verify_approval_original(expected, intent, approved_digest)
    with _schema_snapshot(schema_engine, expected) as measurement:
        if _read_schema_revision(measurement) != intent.observed_schema_revision:
            raise ValueError("Actual schema revision does not match the approved CLOSED source")
    _verify_after_measurement(connection, expected)
    before_write()
    _retain_phase_original(expected, intent.model_dump(mode="json"), intent.evidence_sha256())
    receipt = _advance_migration_stage(
        connection,
        expected,
        "MIGRATING",
        intent.evidence_sha256(),
        intent=intent,
    )
    _commit_phase(connection, receipt)
    return receipt


def _record_migrating_to_verifying_locked(
    connection: Connection,
    expected: GateSnapshot,
    intent: MigrationIntent,
    *,
    schema_engine: Engine,
    approved_digest: str,
    before_write: Callable[[], None],
) -> tuple[MigrationStageReceipt, MigrationOutcome]:
    """Measure and register VERIFYING on an already-locked operator connection."""
    _verify_approval_original(expected, intent, approved_digest)
    _verify_registered_intent(connection, expected, intent)
    with _schema_snapshot(schema_engine, expected) as measurement:
        outcome, inventory = _measure_migration_outcome(measurement, intent)
    _verify_after_measurement(connection, expected)
    before_write()
    _retain_phase_original(expected, inventory, outcome.schema_inventory_sha256)
    _retain_phase_original(expected, outcome.model_dump(mode="json"), outcome.evidence_sha256())
    receipt = _advance_migration_stage(
        connection, expected, "VERIFYING", outcome.evidence_sha256(), intent=intent
    )
    _commit_phase(connection, receipt)
    return receipt, outcome


def observe_migration_stage(
    connection: Connection,
    expected: GateSnapshot,
    *,
    intent: MigrationIntent,
    to_state: Literal["MIGRATING", "VERIFYING"],
    expected_evidence_sha256: str | None = None,
    event_hash: str | None = None,
) -> MigrationStageReceipt | None:
    """Resolve an unknown commit using one independent read-only observer snapshot.

    With no in-memory attempt digest after a restart, the unique applied event
    supplies the digest, but its original still has to bind the exact intent.

    ``None`` only means the exact source phase is still visible in this snapshot;
    it is not permission to retry the unresolved write.
    """
    source_state = _source_state(expected)
    if _SOURCE_STATES.get(source_state) != to_state:
        raise ValueError("Observer readback does not describe a direct migration phase")
    intent = MigrationIntent.model_validate(intent.model_dump())
    _verify_intent_scope(expected, intent)
    authorization_id = intent.approval.approval_id if source_state == "CLOSED" else None
    if source_state == "CLOSED":
        intent_digest = intent.evidence_sha256()
        if expected_evidence_sha256 is not None and expected_evidence_sha256 != intent_digest:
            raise ValueError("Observer evidence must identify the exact migration intent")
        expected_evidence_sha256 = intent_digest
    if expected_evidence_sha256 is not None:
        _event_hash(expected_evidence_sha256)
    if event_hash is not None:
        _event_hash(event_hash)
    with _observer_snapshot(connection, expected.resource):
        verify_maintenance_cluster(connection, expected.resource.cluster)
        gate, events = _read_history(connection, expected.resource)
        matches = [
            event
            for event in events
            if event["event_kind"] == "STATE_TRANSITION"
            and event["result"] == "APPLIED"
            and event["operation_key"] == intent.operation_id
            and event["resource_key"] == expected.resource.incarnation
            and event["from_state"] == expected.state
            and event["to_state"] == to_state
            and event["expected_epoch"] == expected.epoch
        ]
        if not matches:
            if gate == expected and gate.state == expected.state and gate.epoch == expected.epoch:
                return None
            raise ValueError("Durable migration phase lacks its exact applied event")
        if len(matches) != 1:
            raise ValueError("Durable migration phase has multiple matching events")
        event = matches[0]
        evidence_digest = _event_hash(event["evidence_sha256"])
        event_authorization = event["authorization_id"]
        if event_authorization is not None:
            event_authorization = str(event_authorization)
        if (
            (event_hash is not None and event["event_hash"] != event_hash)
            or event["actual_epoch"] != expected.epoch + 1
            or event["release_hash"] != intent.to_release_hash
            or (
                expected_evidence_sha256 is not None and evidence_digest != expected_evidence_sha256
            )
            or event_authorization != authorization_id
            or gate.state != to_state
            or gate.epoch != expected.epoch + 1
            or gate.operation_id != intent.operation_id
            or gate.resource != expected.resource
            or gate.from_release_hash != intent.from_release_hash
            or gate.to_release_hash != intent.to_release_hash
            or gate.last_verified_hash != expected.last_verified_hash
            or gate.runtime_session != expected.runtime_session
        ):
            raise ValueError("Durable migration phase does not match the attempted write")
        if source_state == "MIGRATING":
            _verify_intent_event(events, expected, intent)
        _verify_observed_original(expected, intent, evidence_digest)
        return MigrationStageReceipt(
            resource=gate.resource,
            operation_id=intent.operation_id,
            from_state=source_state,
            to_state=to_state,
            expected_epoch=expected.epoch,
            actual_epoch=gate.epoch,
            event_hash=event["event_hash"],
            evidence_sha256=evidence_digest,
        )


class FixedMigrationReceipt(MaintenanceValue):
    """Observation of the fixed SQL unit before its caller-owned commit."""

    operation_id: Nonce
    from_revision: Literal["0025_learning_review"]
    to_revision: Literal["0026_scheduler"]
    migration_asset_sha256: Hash
    provision_identity: Literal["ts_bootstrap_admin"]
    migration_role: Literal["ts_test"]
    executed_at_in_transaction: Timestamp


def _fixed_scheduler_entry(chain: tuple[MigrationEntry, ...]) -> MigrationEntry:
    """Return the exact 0026 entry only when it directly follows 0025."""
    targets = [entry for entry in chain if entry.revision == FIXED_TO_REVISION]
    if len(targets) != 1:
        raise ValueError("Fixed SQL unit requires exactly one 0026_scheduler migration entry")
    entry = targets[0]
    if entry.parent != FIXED_FROM_REVISION:
        raise ValueError("Fixed 0026 migration must directly follow 0025_learning_review")
    return entry


def _read_fixed_asset(entry: MigrationEntry) -> bytes:
    """Read the fixed revision asset and bind its bytes to the approved manifest."""
    source = _FIXED_ASSET.read_bytes()
    if sha256(source).hexdigest() != entry.source_sha256:
        raise ValueError("Fixed migration asset hash does not match the approved manifest")
    return source


def _load_fixed_upgrade(source: bytes) -> ModuleType:
    """Compile the exact approved bytes; business SQL stays in the Alembic asset."""
    module = ModuleType("t18_fixed_migration_0026_scheduler")
    module.__file__ = str(_FIXED_ASSET)
    exec(compile(source, str(_FIXED_ASSET), "exec"), module.__dict__)
    if getattr(module, "revision", None) != FIXED_TO_REVISION:
        raise ValueError("Fixed migration asset declares another revision")
    if getattr(module, "down_revision", None) != FIXED_FROM_REVISION:
        raise ValueError("Fixed migration asset declares another parent revision")
    if not callable(getattr(module, "upgrade", None)):
        raise ValueError("Fixed migration asset does not provide an upgrade")
    return module


def _set_local_migration_role(connection: Connection) -> None:
    """Switch the transaction to ts_test and verify the exact role order."""
    connection.execute(text(f"SET LOCAL ROLE {_MIGRATION_ROLE}"))
    row = connection.execute(
        text("""
            SELECT current_user, session_user,
                   current_setting('transaction_read_only'),
                   pg_catalog.pg_has_role(session_user, 'ts_test', 'MEMBER')
        """)
    ).one()
    if tuple(row) != (_MIGRATION_ROLE, _PROVISION_ROLE, "off", True):
        raise ValueError("Migration role switch did not produce the exact provision/app order")


def _restore_local_provision_role(connection: Connection) -> None:
    """Restore the provision identity inside the caller-owned transaction."""
    connection.execute(text("RESET ROLE"))
    row = connection.execute(text("SELECT current_user, session_user")).one()
    if tuple(row) != (_PROVISION_ROLE, _PROVISION_ROLE):
        raise ValueError("Provision identity was not restored after the migration asset")


def _advance_alembic_version(connection: Connection) -> None:
    """Conditionally move exactly one known Alembic row to the fixed revision."""
    try:
        actual = connection.execute(
            text("""
                UPDATE public.alembic_version
                   SET version_num=:after
                 WHERE version_num=:before
             RETURNING version_num
            """),
            {"after": FIXED_TO_REVISION, "before": FIXED_FROM_REVISION},
        ).scalar_one()
    except MultipleResultsFound, NoResultFound:
        raise ValueError("Alembic update must change exactly one known revision row") from None
    if actual != FIXED_TO_REVISION:
        raise ValueError("Alembic conditional update returned an unknown revision")


def _execute_fixed_upgrade(connection: Connection, module: ModuleType) -> None:
    """Run the official Alembic upgrade body without its environment or commit."""
    migration_context = MigrationContext.configure(connection)
    upgrade = getattr(module, "upgrade", None)
    if not callable(upgrade):
        raise ValueError("Fixed migration asset does not provide an upgrade")
    with Operations.context(migration_context):
        upgrade()


def _apply_fixed_scheduler_migration_locked(
    connection: Connection,
    expected: GateSnapshot,
    intent: MigrationIntent,
    release: ReleaseManifest,
    *,
    approved_digest: str,
    before_write: Callable[[], None],
) -> FixedMigrationReceipt:
    """Apply only the reviewed 0025_learning_review -> 0026_scheduler unit.

    This is an internal, non-deployable transaction core. It opens no
    connection, acquires no lock, runs no Alembic environment and never
    commits; rollback remains caller-owned. The caller must already hold the
    admitted provision transaction and the operator/lifecycle/CAS locks plus
    database barrier and drained predicates, have durably committed the exact
    MIGRATING intent, and supply the independently pinned approval digest.

    Restore prerequisites, the later VERIFYING registration and the outer
    recovery/approval chain are not provided here. On failure the caller's
    rollback also discards the transaction-local role switch.
    """
    validated = _validate_intent(expected, intent, release, source_state="MIGRATING")
    if (
        validated.observed_schema_revision != FIXED_FROM_REVISION
        or validated.target_schema_revision != FIXED_TO_REVISION
    ):
        raise ValueError("Fixed SQL unit only supports 0025_learning_review -> 0026_scheduler")
    if expected.resource.database.app_role != _MIGRATION_ROLE:
        raise ValueError("Fixed SQL unit requires the admitted ts_test app role")
    resource = expected.resource
    if (resource.database.name, resource.cluster.host, resource.cluster.port) != (
        TEST_DATABASE,
        TEST_HOST,
        TEST_PORT,
    ):
        raise ValueError("Fixed SQL unit requires the exact dedicated TEST endpoint")
    entry = _fixed_scheduler_entry(validated.migration_chain)
    if maintenance_checkout_identity() != (release.code_commit, release.code_tree):
        raise ValueError("Actual maintenance checkout differs from the approved release")
    source = _read_fixed_asset(entry)

    _read_provision(connection, expected)
    _verify_approval_original(expected, validated, approved_digest)
    _verify_registered_intent(connection, expected, validated)
    if _read_schema_revision(connection) != FIXED_FROM_REVISION:
        raise ValueError("Actual schema revision is not the approved 0025 source")

    before_write()
    if _read_schema_revision(connection) != FIXED_FROM_REVISION:
        raise ValueError("Schema revision changed before the fixed migration write")
    if read_gate(connection) != expected:
        raise ValueError("Migration gate changed before the fixed migration write")

    module = _load_fixed_upgrade(source)
    _set_local_migration_role(connection)
    _execute_fixed_upgrade(connection, module)
    _advance_alembic_version(connection)
    _restore_local_provision_role(connection)
    if _read_schema_revision(connection) != FIXED_TO_REVISION:
        raise ValueError("Actual schema revision is not the fixed 0026 target")
    executed_at = connection.scalar(text("SELECT clock_timestamp()"))
    return FixedMigrationReceipt(
        operation_id=validated.operation_id,
        from_revision=FIXED_FROM_REVISION,
        to_revision=FIXED_TO_REVISION,
        migration_asset_sha256=entry.source_sha256,
        provision_identity=_PROVISION_ROLE,
        migration_role=_MIGRATION_ROLE,
        executed_at_in_transaction=executed_at,
    )
