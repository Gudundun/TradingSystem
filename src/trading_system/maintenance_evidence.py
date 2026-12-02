"""Admit the explicitly connected TEST owners to a T18 maintenance session."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.pool import NullPool, QueuePool

from trading_system.de.contracts import DEFINITION, OPERATION
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import Settings
from trading_system.platform.maintenance_cas import verify_maintenance_cas
from trading_system.platform.maintenance_contracts import (
    Hash,
    Identifier,
    MaintenanceValue,
    ProcessIdentity,
    ResourceIdentity,
)
from trading_system.platform.maintenance_io import FileIdentity, MaintenanceFiles
from trading_system.platform.maintenance_lifecycle import ActiveSession
from trading_system.platform.maintenance_observer import run_observed_maintenance_session
from trading_system.platform.maintenance_permit import MaintenancePermit, acquire_maintenance_permit
from trading_system.platform.maintenance_physical import verify_maintenance_cluster
from trading_system.platform.maintenance_release_checkout import (
    maintenance_checkout_identity as _checkout_identity,
)
from trading_system.platform.release_manifest import CatalogCoverage, ReleaseManifest
from trading_system.platform.secrets import SecretProvider
from trading_system.workflow.application import Runtime
from trading_system.workflow.infrastructure import PostgresRuntime


class MaintenanceReadOnlyCAS(LocalCAS):
    """Expose the original CAS reads to a managed owner without file writes."""

    def put_bytes(self, content: bytes) -> str:
        raise ValueError("This managed owner does not have CAS write permission")

    def put_file(self, source: Path) -> str:
        raise ValueError("This managed owner does not have CAS write permission")


def advance_managed_owner(
    runtime: Runtime, store: PostgresRuntime, run: str, clock: SystemClock, limit: int
) -> dict[str, Any]:
    """Advance only the admitted run and leave uncertain work unconfirmed."""
    for _ in range(limit):
        runtime.active_claim = None
        if store.recover(clock.now(), run_id=run):
            raise ValueError("Managed owner reconciliation remains blocked")
        claim = store.claim(run, clock.now())
        if claim is None:
            break
        runtime.active_claim = claim
        store.publish(claim, clock.now())
        store.complete(claim, clock.now())
    status = store.status(run)
    if (
        status["blocked_reason"] is not None
        or status["state"] == "RUNNING"
        or any(request["state"] == "RUNNING" for request in status["requests"])
    ):
        raise ValueError("Managed owner has an unresolved publication attempt")
    return status


class EvidenceMaintenanceProfile(MaintenanceValue):
    release: ReleaseManifest
    control_root: Identifier
    control_identity: FileIdentity
    control_digest: Hash
    verification_hash: Hash

    @property
    def resource(self) -> ResourceIdentity:
        return self.release.config_profile.resource


def _verify_owner_profile(
    profile: EvidenceMaintenanceProfile, settings: Settings, definition: str, operation: str
) -> None:
    resource = profile.resource
    if (
        settings.environment.value != "TEST"
        or resource.cluster.host != "127.0.0.1"
        or (settings.database, settings.db_user)
        != (resource.database.name, resource.database.app_role)
        or (settings.db_host, settings.db_port) != (resource.cluster.host, resource.cluster.port)
        or settings.storage_path / "objects" != Path(resource.cas.root)
        or profile.control_identity.incarnation != resource.incarnation
        or Path(profile.control_root)
        != Path(resource.cluster.data_directory).parent / "maintenance-control"
    ):
        raise ValueError("Evidence settings differ from the admitted TEST resource")
    release = profile.release
    if _checkout_identity() != (release.code_commit, release.code_tree):
        raise ValueError("Loaded evidence checkout differs from the admitted code")
    if (
        release.tested_sha != release.code_commit
        or release.compatibility.result != "PASS"
        or any(
            getattr(release.completeness, name).result != "PASS"
            for name in CatalogCoverage.model_fields
        )
        or not any(
            item.definition == definition and item.operation == operation
            for item in release.workflows
        )
    ):
        raise ValueError("Maintenance release does not admit the tested owner operation")


def verify_evidence_profile(profile: EvidenceMaintenanceProfile, settings: Settings) -> None:
    _verify_owner_profile(profile, settings, DEFINITION, OPERATION)


@contextmanager
def evidence_write_permit(
    engine: Engine, profile: EvidenceMaintenanceProfile, session: ActiveSession
) -> Iterator[MaintenancePermit]:
    process = ProcessIdentity.model_validate(session.root.model_dump(exclude={"workers"}))
    with engine.begin() as connection:
        permit = acquire_maintenance_permit(
            connection,
            resource=profile.resource,
            process=process,
            nonce=session.nonce,
            release_hash=session.release_hash,
        )
        revisions = connection.scalars(text("SELECT version_num FROM public.alembic_version")).all()
        if tuple(revisions) != (profile.release.target_revision,):
            raise ValueError("Managed evidence schema revision differs from the admitted release")
        yield permit


def run_managed_evidence[T](
    engine: Engine,
    settings: Settings,
    secrets: SecretProvider,
    profile: EvidenceMaintenanceProfile,
    run: Callable[[ActiveSession, MaintenanceFiles], T],
) -> T:
    verify_evidence_profile(profile, settings)
    return _run_managed(engine, secrets, profile, run)


def run_managed_owner[T](
    engine: Engine,
    settings: Settings,
    secrets: SecretProvider,
    profile: EvidenceMaintenanceProfile,
    definition: str,
    operation: str,
    run: Callable[[ActiveSession, MaintenanceFiles], T],
) -> T:
    _verify_owner_profile(profile, settings, definition, operation)
    return _run_managed(engine, secrets, profile, run)


def _run_managed[T](
    engine: Engine,
    secrets: SecretProvider,
    profile: EvidenceMaintenanceProfile,
    run: Callable[[ActiveSession, MaintenanceFiles], T],
) -> T:
    verify_maintenance_cas(profile.resource.cas)
    with engine.connect() as connection:
        identity = connection.execute(
            text("""
                SELECT current_user, session_user, NOT (
                    r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication
                    OR r.rolbypassrls
                    OR EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid)
                ) FROM pg_catalog.pg_roles r WHERE r.rolname=current_user
            """)
        ).one()
        app_role = profile.resource.database.app_role
        if tuple(identity) != (app_role, app_role, True):
            raise ValueError("Managed APP has an unverified login or role membership")
        verify_maintenance_cluster(connection, profile.resource.cluster)
    files = MaintenanceFiles(Path(profile.control_root), profile.control_identity)
    drained_nonce: str | None = None

    def role_engine(role: str, secret: str) -> Engine:
        return create_engine(
            engine.url.set(username=role, password=secrets.get(secret).get_secret_value()),
            poolclass=NullPool,
            hide_parameters=True,
            connect_args={"connect_timeout": 3},
        )

    observer = role_engine("t18p_observer", "TS_T18P_OBSERVER_PASSWORD")
    try:
        recorder = role_engine("t18p_session", "TS_T18P_RECORDER_PASSWORD")
        try:

            def run_without_pooled_writers(session: ActiveSession) -> T:
                nonlocal drained_nonce
                result = run(session, files)
                # All command transactions and CAS writes are synchronous and scoped.
                # Close idle APP connections before recording the session's clean end.
                if not isinstance(engine.pool, QueuePool) or engine.pool.checkedout():
                    raise ValueError("Managed APP connections have not drained")
                engine.dispose()
                drained_nonce = session.nonce
                return result

            return run_observed_maintenance_session(
                files,
                profile.control_digest,
                resource=profile.resource,
                code_sha=profile.release.code_commit,
                worker_pids=(),
                expected_release_hash=profile.release.manifest_hash,
                expected_verification_hash=profile.verification_hash,
                observer=observer,
                open_recorder=recorder.connect,
                run=run_without_pooled_writers,
                verify_drained=lambda session: drained_nonce == session.nonce,
            ).value
        finally:
            recorder.dispose()
    finally:
        observer.dispose()
