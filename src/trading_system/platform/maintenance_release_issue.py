"""Prepare one exact release authorization from independently pinned evidence."""

import re
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import cast
from uuid import uuid4

from sqlalchemy import Engine, text

from trading_system.platform.maintenance_close import (
    hold_drained_maintenance_snapshot,
    hold_verifying_snapshot,
)
from trading_system.platform.maintenance_contracts import GateSnapshot
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_observer import verify_reconciled_release_history
from trading_system.platform.maintenance_release import (
    IndependentReleaseOriginal,
    ReleaseAuthorization,
    verify_release_original,
    verify_verifying_original,
)
from trading_system.platform.maintenance_release_checkout import maintenance_checkout_identity
from trading_system.platform.maintenance_windows import observe_windows_root, verify_windows_root
from trading_system.platform.release_manifest import ReleaseManifest


def prepare_release_authorization(
    gate: GateSnapshot,
    release: ReleaseManifest,
    measured: ReleaseManifest,
    original_verification: bytes,
    *,
    observed_at: datetime,
    expires_at: datetime,
) -> ReleaseAuthorization:
    """Prepare bytes for the owner-only writer while the controller holds all barriers."""
    verified = verify_release_original(gate, release, measured, original_verification)
    if (
        observed_at.utcoffset() is None
        or expires_at.utcoffset() is None
        or not verified.verified_at <= observed_at < expires_at
    ):
        raise ValueError("Release authorization observation or expiration is invalid")
    commit, tree = maintenance_checkout_identity()
    if (commit, tree) != (release.code_commit, release.code_tree):
        raise ValueError("Actual maintenance checkout differs from the independently verified code")
    root = observe_windows_root(commit)
    verify_windows_root(root)
    if re.fullmatch(r"S-1-(?:[0-9]+-)+[0-9]+", root.principal) is None:
        raise ValueError("Observed release principal is not a Windows SID")
    return ReleaseAuthorization(
        contract="t18.personal-release-authorization@2",
        authorization_id=str(uuid4()),
        resource=gate.resource,
        ready_epoch=gate.epoch,
        operation_id=verified.operation_id,
        release_hash=verified.release_hash,
        verification_hash=sha256(original_verification).hexdigest(),
        principal=root.principal,
        expires_at=expires_at,
    )


def preflight_release_authorization(
    engine: Engine,
    files: MaintenanceFiles,
    identity_digest: str,
    expected: GateSnapshot,
    release: ReleaseManifest,
    measured: ReleaseManifest,
    original_verification: bytes,
    *,
    expires_at: datetime,
) -> ReleaseAuthorization:
    """Prepare candidate bytes from an admitted control identity and a read-only snapshot.

    Issuance must remeasure the live inputs under its own barriers before writing.
    """
    if expected.state != "READY_TO_RELEASE":
        raise ValueError("Release preflight requires READY_TO_RELEASE")
    control_root = Path(expected.resource.cluster.data_directory).parent / "maintenance-control"
    if files.root != control_root:
        raise ValueError("Release preflight does not match the admitted maintenance control root")
    with hold_drained_maintenance_snapshot(engine, files, identity_digest, expected) as c:
        observed_at = c.execute(text("SELECT clock_timestamp()")).scalar_one()
        original = verify_release_original(expected, release, measured, original_verification)
        verify_reconciled_release_history(c, expected, original)
        return prepare_release_authorization(
            expected,
            release,
            measured,
            original_verification,
            observed_at=observed_at,
            expires_at=expires_at,
        )


def preflight_verifying_original(
    engine: Engine,
    files: MaintenanceFiles,
    identity_digest: str,
    expected: GateSnapshot,
    release: ReleaseManifest,
    measured: ReleaseManifest,
    original_verification: bytes,
) -> IndependentReleaseOriginal:
    """Match supplied original bytes against one exact VERIFYING snapshot.

    The result is evidence-content validation only. It does not authenticate the
    original's source, mark the gate READY, issue an authorization or grant any
    release permission.
    """
    if expected.state != "VERIFYING":
        raise ValueError("Original preflight requires VERIFYING")
    control_root = Path(expected.resource.cluster.data_directory).parent / "maintenance-control"
    if files.root != control_root:
        raise ValueError("Original preflight does not match the admitted maintenance control root")
    with hold_verifying_snapshot(engine, files, identity_digest, expected) as c:
        observed_at = cast(datetime, c.execute(text("SELECT clock_timestamp()")).scalar_one())
        verified = verify_verifying_original(expected, release, measured, original_verification)
        if not verified.verified_at <= observed_at:
            raise ValueError("Independent original is dated after the database clock")
        verify_reconciled_release_history(c, expected, verified)
        return verified
