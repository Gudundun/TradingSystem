"""Exact release authorization and receipt values for the T18 TEST candidate."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from hashlib import sha256
from typing import Literal, Self

from pydantic import model_validator

from trading_system.platform.maintenance_contracts import (
    Epoch,
    Hash,
    Identifier,
    MaintenanceValue,
    Nonce,
    ResourceIdentity,
    Timestamp,
)
from trading_system.platform.release_manifest import canonical_bytes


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


class ReleaseReceipt(MaintenanceValue):
    authorization: ReleaseAuthorization
    authorization_event_hash: Hash
    event_hash: Hash
    open_epoch: Epoch
    recorded_at: Timestamp


def release_receipt(
    events: Sequence[Mapping[str, object]], authorization: ReleaseAuthorization
) -> ReleaseReceipt | None:
    """Find exact consumption in already verified, append-only resource history."""
    authorization_id = authorization.authorization_id
    consumed = [
        event
        for event in events
        if event["authorization_id"] is not None
        and str(event["authorization_id"]) == authorization_id
        and event["result"] == "APPLIED"
    ]
    if not consumed:
        return None
    issued = [event for event in events if str(event["event_id"]) == authorization_id]
    if len(issued) != 1 or len(consumed) != 1:
        raise ValueError("Release history does not match the original authorization")
    issue, use = issued[0], consumed[0]
    expected = {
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
    if (
        any(event.get(key) != value for event in (issue, use) for key, value in expected.items())
        or issue["event_kind"] != "RELEASE_AUTHORIZED"
        or issue["to_state"] != "READY_TO_RELEASE"
        or issue["actual_epoch"] != authorization.ready_epoch
        or issue["authorization_id"] is not None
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
