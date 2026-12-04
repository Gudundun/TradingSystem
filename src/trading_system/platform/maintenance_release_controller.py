"""Controller for a certificate-bound T18 READY transaction on the TEST source."""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import cast

from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from trading_system.platform.maintenance_cas import verify_maintenance_cas
from trading_system.platform.maintenance_close import (
    _lock_database_barrier,
    _read_operator,
    _verify_drained,
)
from trading_system.platform.maintenance_contracts import GateSnapshot
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_observer import verify_reconciled_release_history
from trading_system.platform.maintenance_release import verify_verifying_original
from trading_system.platform.maintenance_release_checkout import maintenance_checkout_identity
from trading_system.platform.maintenance_release_credentials import hold_release_credentials
from trading_system.platform.maintenance_release_transport import (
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


@dataclass(frozen=True)
class ReleaseController:
    """An admitted local controller with independently obtained control digests."""

    files: MaintenanceFiles
    identity_digest: str
    operator_sid: str
    operator_password: str = field(repr=False)

    def record_ready(
        self,
        expected: GateSnapshot,
        release: ReleaseManifest,
        measured: ReleaseManifest,
        *,
        verification_receipt_digest: str,
    ) -> str:
        """Advance a verified gate using the digest of an independent receipt.

        The receipt must already be published and its digest obtained through
        the independent verification handoff. It points to the original in the
        admitted CAS. This operation cannot publish that receipt or activate SQL
        privileges.
        """
        resource = expected.resource
        cluster = resource.cluster
        resource_root = Path(cluster.data_directory).parent
        if (
            expected.state != "VERIFYING"
            or expected.operation_id is None
            or resource.environment != "TEST"
            or resource.database.name != TEST_DATABASE
            or resource.database.app_role != "ts_test"
            or (cluster.host, cluster.port) != (TEST_HOST, TEST_PORT)
            or self.files.root != resource_root / "maintenance-control"
            or self.files.expected.incarnation != resource.incarnation
            or not self.operator_password
        ):
            raise ValueError("READY requires the exact admitted VERIFYING source")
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
                        raise ValueError("VERIFYING gate changed before READY")
                    _lock_database_barrier(connection, resource.incarnation)
                    with self.files.lock("cas", self.identity_digest):
                        if _read_operator(connection, expected) != expected:
                            raise ValueError("VERIFYING gate changed under the READY barrier")
                        _verify_drained(connection, expected)
                        receipt = self.files.read_receipt(
                            expected.operation_id, verification_receipt_digest, self.identity_digest
                        )
                        digest = receipt.evidence_sha256
                        cas = verify_maintenance_cas(resource.cas)
                        original = cas.read(f"sha256/{digest[:2]}/{digest}")
                        verified = verify_verifying_original(expected, release, measured, original)
                        verify_reconciled_release_history(connection, expected, verified)
                        observed_at = cast(
                            datetime, connection.scalar(text("SELECT clock_timestamp()"))
                        )
                        if verified.verified_at > observed_at:
                            raise ValueError(
                                "Independent original is dated after the database clock"
                            )
                        verify_windows_root(actor)
                        if maintenance_checkout_identity() != (commit, tree):
                            raise ValueError("Actual maintenance checkout changed before READY")
                        connection.execute(text("SET LOCAL synchronous_commit = on"))
                        event_hash = _event_hash(
                            connection.scalar(
                                text(
                                    f"SELECT {READY_TRANSPORT}(CAST(:resource AS uuid), :epoch, "
                                    "CAST(:operation AS uuid), :original, :principal)"
                                ),
                                {
                                    "resource": resource.incarnation,
                                    "epoch": expected.epoch,
                                    "operation": expected.operation_id,
                                    "original": original.decode("utf-8"),
                                    "principal": actor.principal,
                                },
                            )
                        )
                        try:
                            connection.commit()
                        except DBAPIError:
                            raise ReadyCommitUnknown(expected.operation_id, event_hash) from None
                return event_hash
            finally:
                engine.dispose()
