"""Controller for certificate-bound T18 release transactions on the TEST source."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import cast

from sqlalchemy import URL, Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from trading_system.platform import maintenance_migration_stage as migration_stage
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_cas import verify_maintenance_cas
from trading_system.platform.maintenance_close import (
    _lock_database_barrier,
    _read_operator,
    _verify_drained,
)
from trading_system.platform.maintenance_contracts import GateSnapshot, RootIdentity
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_observer import verify_reconciled_release_history
from trading_system.platform.maintenance_release import (
    IndependentReleaseOriginal,
    ReleaseAuthorization,
    verify_release_original,
    verify_verifying_original,
)
from trading_system.platform.maintenance_release_checkout import maintenance_checkout_identity
from trading_system.platform.maintenance_release_credentials import (
    ReleaseCredentials,
    hold_release_credentials,
)
from trading_system.platform.maintenance_release_issue import prepare_release_authorization
from trading_system.platform.maintenance_release_transport import (
    CONSUME_TRANSPORT,
    ISSUE_TRANSPORT,
    OPERATOR,
    READY_TRANSPORT,
    RECONCILE_TRANSPORT,
    TEST_DATABASE,
    TEST_HOST,
    TEST_PORT,
)
from trading_system.platform.maintenance_session import _event_hash
from trading_system.platform.maintenance_windows import observe_windows_root, verify_windows_root
from trading_system.platform.release_manifest import (
    ReleaseManifest,
    canonical_bytes,
    decode_document,
)

SCHEMA_ROLE = "ts_bootstrap_admin"
_CONNECT_TIMEOUT_SECONDS = 5


def _measurement_password(value: object) -> str:
    """Require the existing provision password without accepting an address or role."""
    if not isinstance(value, str) or not value:
        raise ValueError("Schema measurement requires the existing provision password")
    return value


def _tls_engine(role: str, password: str, tls: ReleaseCredentials) -> Engine:
    """Build one connection that reuses the held TLS credential set and exact TEST endpoint."""
    # Override libpq environment defaults before SQLAlchemy initializes the connection.
    options = "-c search_path=pg_catalog"
    if role == SCHEMA_ROLE:
        options += (
            " -c default_transaction_read_only=on"
            r" -c default_transaction_isolation=repeatable\ read"
        )
    return create_engine(
        URL.create(
            "postgresql+psycopg",
            username=role,
            password=password,
            host=TEST_HOST,
            port=TEST_PORT,
            database=TEST_DATABASE,
        ),
        connect_args={
            "hostaddr": TEST_HOST,
            "sslmode": "verify-full",
            "sslrootcert": str(tls.ca_file),
            "sslcert": str(tls.certificate_file),
            "sslkey": str(tls.private_key_file),
            "sslcertmode": "require",
            "gssencmode": "disable",
            "channel_binding": "require",
            "connect_timeout": _CONNECT_TIMEOUT_SECONDS,
            "options": options,
        },
        poolclass=NullPool,
        hide_parameters=True,
    )


class ReadyCommitUnknown(RuntimeError):
    """A READY write returned an event hash but commit outcome needs observer readback."""

    def __init__(self, operation_id: str, event_hash: str) -> None:
        super().__init__("READY commit outcome requires observer readback")
        self.operation_id = operation_id
        self.event_hash = event_hash


class ReconciliationCommitUnknown(RuntimeError):
    """An observer must resolve the attempted CLOSED reconciliation."""

    def __init__(self, operation_id: str, nonce: str, event_hash: str) -> None:
        super().__init__("Reconciliation commit outcome requires observer readback")
        self.operation_id = operation_id
        self.nonce = nonce
        self.event_hash = event_hash


class ReleaseCommitUnknown(RuntimeError):
    """The observer must resolve the exact issuance or consumption before retry."""

    def __init__(
        self, authorization: ReleaseAuthorization, event_hash: str, *, consumed: bool
    ) -> None:
        operation = "consumption" if consumed else "issuance"
        super().__init__(f"Release {operation} commit outcome requires observer readback")
        self.authorization = authorization
        self.event_hash = event_hash
        self.consumed = consumed


@dataclass(frozen=True)
class ReleaseController:
    """An admitted local controller with independently obtained control digests."""

    files: MaintenanceFiles
    identity_digest: str
    operator_sid: str
    operator_password: str = field(repr=False)

    @contextmanager
    def _locked_gate(
        self,
        expected: GateSnapshot,
        release: ReleaseManifest,
        *,
        state: str,
        writer_logins_restored: bool = False,
    ) -> Iterator[tuple[Connection, RootIdentity, tuple[str, str], ReleaseCredentials]]:
        resource = expected.resource
        cluster = resource.cluster
        resource_root = Path(cluster.data_directory).parent
        if (
            expected.state != state
            or expected.operation_id is None
            or resource.environment != "TEST"
            or resource.database.name != TEST_DATABASE
            or resource.database.app_role != "ts_test"
            or (cluster.host, cluster.port) != (TEST_HOST, TEST_PORT)
            or self.files.root != resource_root / "maintenance-control"
            or self.files.expected.incarnation != resource.incarnation
            or not self.operator_password
        ):
            raise ValueError(f"Release requires the exact admitted {state} source")
        commit, tree = maintenance_checkout_identity()
        if (commit, tree) != (release.code_commit, release.code_tree):
            raise ValueError("Actual maintenance checkout differs from the verified release")
        actor = observe_windows_root(commit)
        if actor.principal != self.operator_sid:
            raise ValueError("Actual Windows SID differs from the admitted release operator")

        with (
            self.files.lock("operator", self.identity_digest),
            self.files.lock("lifecycle", self.identity_digest),
            hold_release_credentials(resource_root, expected_owner_sid=actor.principal) as tls,
        ):
            engine = _tls_engine(OPERATOR, self.operator_password, tls)
            try:
                with engine.begin() as connection:
                    if _read_operator(connection, expected) != expected:
                        raise ValueError("Release gate changed before the transaction barrier")
                    _lock_database_barrier(connection, resource.incarnation)
                    with self.files.lock("cas", self.identity_digest):
                        if _read_operator(connection, expected) != expected:
                            raise ValueError("Release gate changed under the database barrier")
                        _verify_drained(
                            connection, expected, writer_logins_restored=writer_logins_restored
                        )
                        yield connection, actor, (commit, tree), tls
            finally:
                engine.dispose()

    def _read_pinned_original(
        self,
        expected: GateSnapshot,
        receipt_digest: str,
        *,
        reconciliation_nonce: str | None = None,
    ) -> tuple[LocalCAS, bytes]:
        if expected.operation_id is None:
            raise ValueError("Pinned verification requires a maintenance operation")
        receipt = self.files.read_receipt(
            expected.operation_id,
            receipt_digest,
            self.identity_digest,
            reconciliation_nonce=reconciliation_nonce,
        )
        digest = receipt.evidence_sha256
        cas = verify_maintenance_cas(expected.resource.cas)
        return cas, cas.read(f"sha256/{digest[:2]}/{digest}")

    def _read_original(
        self,
        connection: Connection,
        expected: GateSnapshot,
        release: ReleaseManifest,
        measured: ReleaseManifest,
        receipt_digest: str,
    ) -> tuple[bytes, IndependentReleaseOriginal, datetime]:
        _, original = self._read_pinned_original(expected, receipt_digest)
        verify = (
            verify_verifying_original if expected.state == "VERIFYING" else verify_release_original
        )
        verified = verify(expected, release, measured, original)
        verify_reconciled_release_history(connection, expected, verified)
        observed_at = cast(datetime, connection.scalar(text("SELECT clock_timestamp()")))
        if verified.verified_at > observed_at:
            raise ValueError("Independent original is dated after the database clock")
        return original, verified, observed_at

    @staticmethod
    def _before_write(
        connection: Connection, actor: RootIdentity, checkout: tuple[str, str]
    ) -> None:
        verify_windows_root(actor)
        if maintenance_checkout_identity() != checkout:
            raise ValueError("Actual maintenance checkout changed before release write")
        connection.execute(text("SET LOCAL synchronous_commit = on"))

    def record_closed_to_migrating(
        self,
        expected: GateSnapshot,
        release: ReleaseManifest,
        *,
        intent: migration_stage.MigrationIntent,
        provision_password: str,
        approved_digest: str,
    ) -> migration_stage.MigrationStageReceipt:
        """Register the approved migration intent through the trusted operator path.

        ``provision_password`` is the existing provision identity's secret. The
        controller builds its own read-only NullPool measurement engine for the
        fixed ``ts_bootstrap_admin`` role and admitted TEST endpoint while the
        same TLS credentials are held. ``approved_digest`` must come from the
        controlled launcher, not from the migration intent itself.
        """
        password = _measurement_password(provision_password)
        validated = migration_stage._validate_intent(
            expected, intent, release, source_state="CLOSED"
        )
        with self._locked_gate(expected, release, state="CLOSED") as (
            connection,
            actor,
            checkout,
            tls,
        ):
            schema_engine = _tls_engine(SCHEMA_ROLE, password, tls)
            try:
                return migration_stage._record_closed_to_migrating_locked(
                    connection,
                    expected,
                    validated,
                    schema_engine=schema_engine,
                    approved_digest=approved_digest,
                    before_write=lambda: self._before_write(connection, actor, checkout),
                )
            finally:
                schema_engine.dispose()

    def record_migrating_to_verifying(
        self,
        expected: GateSnapshot,
        release: ReleaseManifest,
        *,
        intent: migration_stage.MigrationIntent,
        provision_password: str,
        approved_digest: str,
    ) -> tuple[migration_stage.MigrationStageReceipt, migration_stage.MigrationOutcome]:
        """Measure and register VERIFYING through the trusted operator path."""
        password = _measurement_password(provision_password)
        validated = migration_stage._validate_intent(
            expected, intent, release, source_state="MIGRATING"
        )
        with self._locked_gate(expected, release, state="MIGRATING") as (
            connection,
            actor,
            checkout,
            tls,
        ):
            schema_engine = _tls_engine(SCHEMA_ROLE, password, tls)
            try:
                return migration_stage._record_migrating_to_verifying_locked(
                    connection,
                    expected,
                    validated,
                    schema_engine=schema_engine,
                    approved_digest=approved_digest,
                    before_write=lambda: self._before_write(connection, actor, checkout),
                )
            finally:
                schema_engine.dispose()

    def record_ready(
        self,
        expected: GateSnapshot,
        release: ReleaseManifest,
        measured: ReleaseManifest,
        *,
        verification_receipt_digest: str,
    ) -> str:
        """Advance a verified gate from a digest pinned by independent verification."""
        with self._locked_gate(expected, release, state="VERIFYING") as (
            connection,
            actor,
            checkout,
            _tls,
        ):
            original, verified, _ = self._read_original(
                connection, expected, release, measured, verification_receipt_digest
            )
            self._before_write(connection, actor, checkout)
            event_hash = _event_hash(
                connection.scalar(
                    text(
                        f"SELECT {READY_TRANSPORT}(CAST(:resource AS uuid), :epoch, "
                        "CAST(:operation AS uuid), :original, :principal)"
                    ),
                    {
                        "resource": expected.resource.incarnation,
                        "epoch": expected.epoch,
                        "operation": verified.operation_id,
                        "original": original.decode("utf-8"),
                        "principal": actor.principal,
                    },
                )
            )
            try:
                connection.commit()
            except DBAPIError:
                raise ReadyCommitUnknown(verified.operation_id, event_hash) from None
            return event_hash

    def record_reconciliation(
        self,
        expected: GateSnapshot,
        release: ReleaseManifest,
        *,
        verification_receipt_digest: str,
    ) -> str:
        """Record a CLOSED session using an independently pinned original and CAS proofs."""
        release = ReleaseManifest.model_validate(release.model_dump())
        session = expected.runtime_session
        if (
            expected.state != "CLOSED"
            or expected.operation_id is None
            or session.state != "ACTIVE"
            or session.nonce is None
            or release.manifest_hash != expected.to_release_hash
            or release.config_profile.resource != expected.resource
        ):
            raise ValueError("Reconciliation requires the exact CLOSED ACTIVE release session")
        with self._locked_gate(expected, release, state="CLOSED") as (
            connection,
            actor,
            checkout,
            _tls,
        ):
            cas, original = self._read_pinned_original(
                expected, verification_receipt_digest, reconciliation_nonce=session.nonce
            )
            original_text = original.decode("utf-8")
            document = decode_document(original_text)
            if canonical_bytes(document) != original:
                raise ValueError("Reconciliation original is not canonical")
            references = document.get("evidence")
            if not isinstance(references, dict):
                raise ValueError("Reconciliation original lacks its evidence references")
            for kind in ("writers", "database", "owner", "in_flight", "cas"):
                digest = _event_hash(references.get(f"{kind}_evidence_sha256"))
                cas.verify(f"sha256/{digest[:2]}/{digest}")
            self._before_write(connection, actor, checkout)
            event_hash = _event_hash(
                connection.scalar(
                    text(
                        f"SELECT {RECONCILE_TRANSPORT}(CAST(:resource AS uuid), :epoch, "
                        "CAST(:operation AS uuid), CAST(:nonce AS uuid), "
                        ":original, :evidence, :principal)"
                    ),
                    {
                        "resource": expected.resource.incarnation,
                        "epoch": expected.epoch,
                        "operation": expected.operation_id,
                        "nonce": session.nonce,
                        "original": original_text,
                        "evidence": sha256(original).hexdigest(),
                        "principal": actor.principal,
                    },
                )
            )
            try:
                connection.commit()
            except DBAPIError:
                raise ReconciliationCommitUnknown(
                    expected.operation_id, session.nonce, event_hash
                ) from None
            return event_hash

    def issue_release(
        self,
        expected: GateSnapshot,
        release: ReleaseManifest,
        measured: ReleaseManifest,
        *,
        verification_receipt_digest: str,
        expires_at: datetime,
    ) -> tuple[ReleaseAuthorization, str]:
        """Issue one explicit authorization while both writer roles have NOLOGIN."""
        with self._locked_gate(expected, release, state="READY_TO_RELEASE") as (
            connection,
            actor,
            checkout,
            _tls,
        ):
            original, _, observed_at = self._read_original(
                connection, expected, release, measured, verification_receipt_digest
            )
            authorization = prepare_release_authorization(
                expected,
                release,
                measured,
                original,
                observed_at=observed_at,
                expires_at=expires_at,
            )
            if authorization.principal != actor.principal:
                raise ValueError("Release authorization changed the admitted Windows SID")
            event_hash = self._write_authorization(
                connection, actor, checkout, authorization, original, consume=False
            )
            return authorization, event_hash

    def consume_release(
        self,
        expected: GateSnapshot,
        release: ReleaseManifest,
        measured: ReleaseManifest,
        authorization: ReleaseAuthorization,
        *,
        verification_receipt_digest: str,
    ) -> str:
        """Consume an issued authorization after the provisioner restores writer LOGIN."""
        with self._locked_gate(
            expected, release, state="READY_TO_RELEASE", writer_logins_restored=True
        ) as (connection, actor, checkout, _tls):
            original, _, observed_at = self._read_original(
                connection, expected, release, measured, verification_receipt_digest
            )
            if (
                authorization.resource != expected.resource
                or authorization.ready_epoch != expected.epoch
                or authorization.operation_id != expected.operation_id
                or authorization.release_hash != expected.to_release_hash
                or authorization.verification_hash != expected.last_verified_hash
                or authorization.principal != actor.principal
                or not observed_at < authorization.expires_at
            ):
                raise ValueError("Release authorization does not match the current READY gate")
            return self._write_authorization(
                connection, actor, checkout, authorization, original, consume=True
            )

    def _write_authorization(
        self,
        connection: Connection,
        actor: RootIdentity,
        checkout: tuple[str, str],
        authorization: ReleaseAuthorization,
        original: bytes,
        *,
        consume: bool,
    ) -> str:
        self._before_write(connection, actor, checkout)
        transport = CONSUME_TRANSPORT if consume else ISSUE_TRANSPORT
        event_hash = _event_hash(
            connection.scalar(
                text(f"SELECT {transport}(:authorization, :original, :principal)"),
                {
                    "authorization": authorization.original_bytes().decode("utf-8"),
                    "original": original.decode("utf-8"),
                    "principal": actor.principal,
                },
            )
        )
        try:
            connection.commit()
        except DBAPIError:
            raise ReleaseCommitUnknown(authorization, event_hash, consumed=consume) from None
        return event_hash
