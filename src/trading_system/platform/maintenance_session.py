"""Typed T18 P1 recorder calls on an already authenticated transaction.

The operating-system lifecycle lock, observer evidence and live resource admission
belong to the eventual run coordinator. This module only records a checked
begin/end in the caller-owned SQL transaction.
"""

import json
import re
from typing import Any

from sqlalchemy import Connection, text

from trading_system.platform.maintenance_contracts import (
    GateSnapshot,
    ResourceIdentity,
    RootIdentity,
)


def _require_transaction(connection: Connection) -> None:
    if connection.dialect.name != "postgresql" or not connection.in_transaction():
        raise ValueError("A live PostgreSQL transaction is required")


def read_gate(connection: Connection) -> GateSnapshot:
    """Read the singleton using the caller's APP, operator or observer privileges."""
    _require_transaction(connection)
    row = (
        connection.execute(
            text("""
            SELECT gate_contract, state, epoch, resource_incarnation, database_identity,
                   cluster_identity, cas_root_identity, operation_id, from_release_hash,
                   to_release_hash, last_verified_hash, runtime_session
            FROM platform.maintenance_gate WHERE gate_id = 1
        """)
        )
        .mappings()
        .one()
    )
    payload: dict[str, Any] = dict(row)
    payload["resource"] = {
        "environment": "TEST",
        "incarnation": payload.pop("resource_incarnation"),
        "database": payload.pop("database_identity"),
        "cluster": payload.pop("cluster_identity"),
        "cas": payload.pop("cas_root_identity"),
    }
    return GateSnapshot.model_validate_json(json.dumps(payload, default=str))


def _identity_parameters(
    identity: ResourceIdentity, epoch: int, nonce: str, root: RootIdentity
) -> dict[str, object]:
    if type(epoch) is not int or epoch < 0:
        raise ValueError("An exact nonnegative OPEN epoch is required")
    if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", nonce) is None:
        raise ValueError("A canonical session nonce is required")
    identity = ResourceIdentity.model_validate(identity.model_dump())
    root = RootIdentity.model_validate(root.model_dump())
    return {
        "identity": identity.model_dump_json(),
        "epoch": epoch,
        "nonce": nonce,
        "root": root.model_dump_json(),
    }


def _event_hash(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("Recorder did not produce an event hash")
    return value


def record_session_begin(
    connection: Connection,
    *,
    identity: ResourceIdentity,
    expected_epoch: int,
    previous_evidence: str,
    nonce: str,
    root: RootIdentity,
) -> str:
    """Write ACTIVE and BEGIN in one transaction, returning its event hash before commit."""
    _require_transaction(connection)
    parameters = _identity_parameters(identity, expected_epoch, nonce, root)
    parameters["previous_evidence"] = _event_hash(previous_evidence)
    return _event_hash(
        connection.scalar(
            text("""
                SELECT platform.session_begin_v2(
                    CAST(:identity AS jsonb), :epoch, :previous_evidence,
                    CAST(:nonce AS uuid), CAST(:root AS jsonb)
                )
            """),
            parameters,
        )
    )


def record_session_end(
    connection: Connection,
    *,
    identity: ResourceIdentity,
    start_epoch: int,
    nonce: str,
    root: RootIdentity,
) -> str:
    """Write CLEAN and END on the original authenticated backend before caller commit."""
    _require_transaction(connection)
    return _event_hash(
        connection.scalar(
            text("""
                SELECT platform.session_end_v2(
                    CAST(:identity AS jsonb), :epoch, CAST(:nonce AS uuid), CAST(:root AS jsonb)
                )
            """),
            _identity_parameters(identity, start_epoch, nonce, root),
        )
    )
