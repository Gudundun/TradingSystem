"""Exact release authorization and receipt values for the T18 TEST candidate."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from hashlib import sha256
from typing import Literal, Self

from pydantic import model_validator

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
from trading_system.platform.release_manifest import (
    ReleaseManifest,
    canonical_bytes,
    compare_release,
    decode_document,
)


class ReleaseAuthorization(MaintenanceValue):
    contract: Literal["t18.personal-release-authorization@2"]
    authorization_id: Nonce
    resource: ResourceIdentity
    ready_epoch: Epoch
    operation_id: Nonce
    release_hash: Hash
    verification_hash: Hash
    principal: Identifier
    expires_at: Timestamp

    @model_validator(mode="after")
    def require_ipv4_loopback(self) -> Self:
        if self.resource.cluster.host != "127.0.0.1":
            raise ValueError("Release authorization requires the dedicated IPv4 TEST endpoint")
        return self

    def original_bytes(self) -> bytes:
        return canonical_bytes(self.model_dump(mode="json"))


class VerifiedRecoveryOriginal(MaintenanceValue):
    set_id: Nonce
    original_manifest_hash: Hash
    verification_hash: Hash


class ReconciledSessionOriginal(MaintenanceValue):
    session_nonce: Nonce
    verification_hash: Hash
    event_hash: Hash


class IndependentReleaseOriginal(MaintenanceValue):
    contract: Literal["t18.personal-independent-release-verification@2"]
    gate_contract: Literal["t18.personal-maintenance@2"]
    resource: ResourceIdentity
    operation_id: Nonce
    release_hash: Hash
    measured_release_hash: Hash
    verified_at: Timestamp
    recovery_originals: tuple[VerifiedRecoveryOriginal, ...]
    reconciled_session: ReconciledSessionOriginal | None = None

    def original_bytes(self) -> bytes:
        exclude = {"reconciled_session"} if self.reconciled_session is None else set()
        return canonical_bytes(self.model_dump(mode="json", exclude=exclude))


def verify_release_original(
    gate: GateSnapshot,
    release: ReleaseManifest,
    measured: ReleaseManifest,
    original: bytes,
) -> IndependentReleaseOriginal:
    """Match original bytes pinned in an already independently verified READY gate."""
    gate = GateSnapshot.model_validate(gate.model_dump())
    release = ReleaseManifest.model_validate(release.model_dump())
    measured = ReleaseManifest.model_validate(measured.model_dump())
    message = "Release does not match the recorded READY verification"
    if not (
        gate.state == "READY_TO_RELEASE" and gate.last_verified_hash == sha256(original).hexdigest()
    ):
        raise ValueError(message)
    _require_release_binding(gate, release, measured, message)
    result = _verified_original(gate, release, measured, original)
    _require_recovery_originals(result, release, measured)
    return result


def verify_verifying_original(
    gate: GateSnapshot,
    release: ReleaseManifest,
    measured: ReleaseManifest,
    original: bytes,
) -> IndependentReleaseOriginal:
    """Match supplied original bytes to an actual VERIFYING gate and release.

    This is evidence-content validation only. It grants no authority, writes no
    event and says nothing about whether the original was produced independently
    of the gate owner. A VERIFYING gate has no release-verification pin yet, so
    the original is bound through the target manifest and exact resource instead.
    """
    gate = GateSnapshot.model_validate(gate.model_dump())
    release = ReleaseManifest.model_validate(release.model_dump())
    measured = ReleaseManifest.model_validate(measured.model_dump())
    message = "Release does not match the recorded VERIFYING gate"
    if gate.state != "VERIFYING":
        raise ValueError(message)
    _require_release_binding(gate, release, measured, message)
    result = _verified_original(gate, release, measured, original)
    _require_recovery_originals(result, release, measured)
    return result


def _require_release_binding(
    gate: GateSnapshot,
    release: ReleaseManifest,
    measured: ReleaseManifest,
    message: str,
) -> None:
    if not (
        gate.runtime_session.state in {"NONE", "CLEAN"}
        and gate.operation_id is not None
        and gate.operation_id == release.operation_id == measured.operation_id
        and gate.from_release_hash
        == release.compatibility.from_release_hash
        == measured.compatibility.from_release_hash
        and gate.to_release_hash == release.manifest_hash
        and gate.resource == release.config_profile.resource == measured.config_profile.resource
        and gate.resource.cluster.host == "127.0.0.1"
    ):
        raise ValueError(message)


def _verified_original(
    gate: GateSnapshot,
    release: ReleaseManifest,
    measured: ReleaseManifest,
    original: bytes,
) -> IndependentReleaseOriginal:
    result = IndependentReleaseOriginal.model_validate_json(
        canonical_bytes(decode_document(original.decode("utf-8")))
    )
    comparison = compare_release(release, measured)
    migrated_match = (
        release.observed_schema_revision != release.target_revision
        and measured.observed_schema_revision == release.target_revision
        and measured.target_revision == release.target_revision
        and comparison.differences == ("observed_schema_revision",)
    )
    if not (
        original == result.original_bytes()
        and result.gate_contract == gate.gate_contract
        and result.resource == gate.resource
        and result.operation_id == gate.operation_id
        and result.release_hash == release.manifest_hash
        and result.measured_release_hash == measured.manifest_hash
        and max(release.created_at, measured.created_at) <= result.verified_at
        and release.tested_sha == release.code_commit
        and measured.tested_sha == measured.code_commit
        and measured.observed_schema_revision == measured.target_revision
        and (comparison.matches or migrated_match)
    ):
        raise ValueError("Independent original does not verify the exact measured release")
    session = gate.runtime_session
    reconciliation = result.reconciled_session
    if session.outcome == "RECONCILED":
        if (
            reconciliation is None
            or reconciliation.session_nonce != session.nonce
            or reconciliation.verification_hash != session.verification_hash
            or reconciliation.verification_hash == sha256(original).hexdigest()
        ):
            raise ValueError("Original must reference the prior RECONCILED session verification")
    elif reconciliation is not None:
        raise ValueError("Unexpected RECONCILED evidence for this session")
    return result


def _require_recovery_originals(
    result: IndependentReleaseOriginal,
    release: ReleaseManifest,
    measured: ReleaseManifest,
) -> None:
    for manifest in (release, measured):
        expected_recoveries = tuple(
            VerifiedRecoveryOriginal(
                set_id=reference.set_id,
                original_manifest_hash=reference.original_manifest_hash,
                verification_hash=reference.verification.sha256,
            )
            for reference in manifest.recovery_refs
        )
        if result.recovery_originals != expected_recoveries:
            raise ValueError("Independent original does not verify the exact recovery originals")


class ReleaseReceipt(MaintenanceValue):
    authorization: ReleaseAuthorization
    authorization_event_hash: Hash
    event_hash: Hash
    open_epoch: Epoch
    recorded_at: Timestamp


def _authorization_event_fields(authorization: ReleaseAuthorization) -> dict[str, object]:
    return {
        "operation_key": authorization.operation_id,
        "resource_key": authorization.resource.incarnation,
        "release_hash": authorization.release_hash,
        "evidence_sha256": authorization.verification_hash,
        "log_sha256": sha256(authorization.original_bytes()).hexdigest(),
        "actor": authorization.principal,
        "from_state": "READY_TO_RELEASE",
        "expected_epoch": authorization.ready_epoch,
        "result": "APPLIED",
    }


def release_issuance(
    events: Sequence[Mapping[str, object]], authorization: ReleaseAuthorization
) -> Mapping[str, object] | None:
    """Read exact issuance from already verified, append-only resource history."""
    issued = [event for event in events if str(event["event_id"]) == authorization.authorization_id]
    if not issued:
        return None
    if len(issued) != 1:
        raise ValueError("Release history does not match the original authorization")
    event = issued[0]
    recorded = event["recorded_at"]
    if (
        any(
            event.get(key) != value
            for key, value in _authorization_event_fields(authorization).items()
        )
        or event["event_kind"] != "RELEASE_AUTHORIZED"
        or event["to_state"] != "READY_TO_RELEASE"
        or event["actual_epoch"] != authorization.ready_epoch
        or event["authorization_id"] is not None
    ):
        raise ValueError("Release history does not match the original authorization")
    if (
        not isinstance(recorded, datetime)
        or recorded.utcoffset() is None
        or recorded >= authorization.expires_at
    ):
        raise ValueError("Release authorization was not valid at issuance")
    return event


def release_receipt(
    events: Sequence[Mapping[str, object]], authorization: ReleaseAuthorization
) -> ReleaseReceipt | None:
    """Find exact consumption in already verified, append-only resource history."""
    consumed = [
        event
        for event in events
        if event["authorization_id"] is not None
        and str(event["authorization_id"]) == authorization.authorization_id
        and event["result"] == "APPLIED"
    ]
    if not consumed:
        return None
    issue = release_issuance(events, authorization)
    if issue is None or len(consumed) != 1:
        raise ValueError("Release history does not match the original authorization")
    use = consumed[0]
    if (
        any(
            use.get(key) != value
            for key, value in _authorization_event_fields(authorization).items()
        )
        or use["event_kind"] != "STATE_TRANSITION"
        or use["to_state"] != "OPEN"
        or use["actual_epoch"] != authorization.ready_epoch + 1
    ):
        raise ValueError("Release history does not match the original authorization")
    receipt = ReleaseReceipt.model_validate(
        {
            "authorization": authorization,
            "authorization_event_hash": issue["event_hash"],
            "event_hash": use["event_hash"],
            "open_epoch": use["actual_epoch"],
            "recorded_at": use["recorded_at"],
        }
    )
    issued_at = issue["recorded_at"]
    if (
        not isinstance(issued_at, datetime)
        or issued_at.utcoffset() is None
        or not isinstance(issue["event_seq"], int)
        or not isinstance(use["event_seq"], int)
        or issue["event_seq"] >= use["event_seq"]
        or not issued_at <= receipt.recorded_at < authorization.expires_at
    ):
        raise ValueError("Release authorization was not valid at consumption")
    return receipt
