"""Controller for certificate-bound T18 release transactions on the TEST source."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import cast

from sqlalchemy import URL, Connection, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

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
from trading_system.platform.maintenance_release_credentials import hold_release_credentials
from trading_system.platform.maintenance_release_issue import prepare_release_authorization
from trading_system.platform.maintenance_release_transport import (
    CONSUME_TRANSPORT,
    ISSUE_TRANSPORT,
    READY_TRANSPORT,
    TEST_DATABASE,
    TEST_HOST,
    TEST_PORT,
)
from trading_system.platform.maintenance_session import _event_hash
from trading_system.platform.maintenance_windows import observe_windows_root, verify_windows_root
from trading_system.platform.release_manifest import ReleaseManifest


class ReadyCommitUnknown(RuntimeError):
    """A READY write returned an event hash but commit outcome needs observer readback."""

    def __init__(self, operation_id: str, event_hash: str) -> None:
        super().__init__("READY commit outcome requires observer readback")
        self.operation_id = operation_id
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
    ) -> Iterator[tuple[Connection, RootIdentity, tuple[str, str]]]:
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
            engine = create_engine(
                URL.create(
                    "postgresql+psycopg",
                    username="t18p_operator",
                    password=self.operator_password,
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
                    "gssencmode": "disable",
                    "channel_binding": "require",
                    "connect_timeout": 5,
                },
                poolclass=NullPool,
                hide_parameters=True,
            )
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
                        yield connection, actor, (commit, tree)
            finally:
                engine.dispose()

    def _read_original(
        self,
        connection: Connection,
        expected: GateSnapshot,
        release: ReleaseManifest,
        measured: ReleaseManifest,
        receipt_digest: str,
    ) -> tuple[bytes, IndependentReleaseOriginal, datetime]:
        if expected.operation_id is None:
            raise ValueError("Verified release requires a maintenance operation")
        receipt = self.files.read_receipt(
            expected.operation_id, receipt_digest, self.identity_digest
        )
        digest = receipt.evidence_sha256
        cas = verify_maintenance_cas(expected.resource.cas)
        original = cas.read(f"sha256/{digest[:2]}/{digest}")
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
        ) as (connection, actor, checkout):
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
