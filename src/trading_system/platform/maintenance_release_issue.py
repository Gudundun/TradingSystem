"""Prepare one exact release authorization from independently pinned evidence."""

import re
from datetime import datetime
from hashlib import sha256
from uuid import uuid4

from trading_system.platform.maintenance_contracts import GateSnapshot
from trading_system.platform.maintenance_release import (
    ReleaseAuthorization,
    verify_release_original,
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
