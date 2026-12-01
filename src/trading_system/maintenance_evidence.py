"""Admit the explicitly connected TEST owners to a T18 maintenance session."""

import os
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.pool import NullPool, QueuePool

from trading_system.de.contracts import DEFINITION, OPERATION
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
from trading_system.platform.release_manifest import CatalogCoverage, ReleaseManifest
from trading_system.platform.secrets import SecretProvider


class EvidenceMaintenanceProfile(MaintenanceValue):
    release: ReleaseManifest
    control_root: Identifier
    control_identity: FileIdentity
    control_digest: Hash
    verification_hash: Hash

    @property
    def resource(self) -> ResourceIdentity:
        return self.release.config_profile.resource


def _checkout_identity() -> tuple[str, str]:
    checkout = Path(__file__).resolve(strict=True).parents[2]
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(checkout), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
            env=environment,
        ).stdout.strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != checkout or git(
        "status", "--porcelain", "--untracked-files=all"
    ):
        raise ValueError("Managed evidence admission requires a clean source checkout")
    return git("rev-parse", "--verify", "HEAD"), git("rev-parse", "--verify", "HEAD^{tree}")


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
