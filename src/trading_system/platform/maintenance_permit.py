"""T18 APP transaction permits over real PostgreSQL advisory locks.

The caller must first admit the resource and process through the maintenance
coordinator. This module owns no Engine, CAS, or application composition root.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, NestedTransaction, RootTransaction, text

from trading_system.platform.maintenance_contracts import (
    GateSnapshot,
    ProcessIdentity,
    ResourceIdentity,
)
from trading_system.platform.maintenance_session import read_gate
from trading_system.platform.maintenance_windows import verify_windows_writer


@dataclass(frozen=True)
class MaintenancePermit:
    """Bound to one connection and database transaction."""

    connection: Connection
    transaction: RootTransaction
    resource: ResourceIdentity
    process: ProcessIdentity
    nonce: str
    release_hash: str
    epoch: int
    lock_key: int
    transaction_id: str
    savepoint: NestedTransaction | None


def _transaction_identity(connection: Connection, resource: ResourceIdentity) -> str:
    if connection.dialect.name != "postgresql" or not connection.in_transaction():
        raise ValueError("An authenticated PostgreSQL APP transaction is required")
    driver = connection.connection.driver_connection
    if driver is None or driver.autocommit:
        raise ValueError("An APP permit cannot be granted in autocommit")
    row: Any = connection.execute(
        text("""
            SELECT current_setting('transaction_isolation'),
                   current_setting('transaction_read_only'),
                   current_database(), current_user, session_user,
                   inet_server_addr()::text, inet_server_port(),
                   d.oid, pg_current_xact_id()::text
            FROM pg_catalog.pg_database d WHERE d.datname = current_database()
        """)
    ).one()
    if (
        row[:2] != ("read committed", "off")
        or row[2:5]
        != (resource.database.name, resource.database.app_role, resource.database.app_role)
        or (row[5], row[6], row[7])
        != (resource.cluster.host + "/32", resource.cluster.port, resource.database.oid)
    ):
        raise ValueError("APP transaction identity does not match the admitted Windows TEST source")
    return str(row[8])


def _matches(
    gate: GateSnapshot,
    resource: ResourceIdentity,
    process: ProcessIdentity,
    nonce: str,
    release_hash: str,
    epoch: int,
) -> bool:
    session = gate.runtime_session
    root = session.root_process_identity
    if (
        gate.resource != resource
        or gate.to_release_hash != release_hash
        or session.state != "ACTIVE"
        or session.nonce != nonce
        or session.start_epoch != epoch
        or root is None
    ):
        return False
    identities = (
        ProcessIdentity.model_validate(root.model_dump(exclude={"workers"})),
        *root.workers,
    )
    return process in identities


def _holds_lock(
    connection: Connection, resource: ResourceIdentity, key: int, *, shared_only: bool
) -> bool:
    return (
        connection.scalar(
            text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_catalog.pg_locks
                WHERE locktype = 'advisory' AND granted
                  AND (NOT :shared_only OR mode = 'ShareLock')
                  AND pid = pg_backend_pid() AND database = :database
                  AND classid::bigint = ((CAST(:key AS bigint) >> 32) & 4294967295)
                  AND objid::bigint = (CAST(:key AS bigint) & 4294967295)
                  AND objsubid = 1
            )
        """),
            {"database": resource.database.oid, "key": key, "shared_only": shared_only},
        )
        is True
    )


def acquire_maintenance_permit(
    connection: Connection,
    *,
    resource: ResourceIdentity,
    process: ProcessIdentity,
    nonce: str,
    release_hash: str,
) -> MaintenancePermit:
    """Acquire the transaction lock, then read a fresh OPEN snapshot."""
    transaction_id = _transaction_identity(connection, resource)
    transaction = connection.get_transaction()
    assert transaction is not None
    key = connection.scalar(
        text("SELECT hashtextextended(:resource, 1802)"), {"resource": resource.incarnation}
    )
    if type(key) is not int:
        raise ValueError("Invalid advisory lock identity")
    if _holds_lock(connection, resource, key, shared_only=False):
        raise ValueError("APP transaction connection already holds the maintenance advisory lock")
    connection.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": key})
    gate = read_gate(connection)
    if gate.state != "OPEN" or not _matches(
        gate, resource, process, nonce, release_hash, gate.epoch
    ):
        raise ValueError("No matching ACTIVE maintenance session in OPEN")
    if connection.scalar(text("SELECT platform.maintenance_recorder_live_v2()")) is not True:
        raise ValueError("The original maintenance recorder is not live")
    root = gate.runtime_session.root_process_identity
    if root is None:
        raise ValueError("The original maintenance root was not recorded")
    verify_windows_writer(root, process)
    return MaintenancePermit(
        connection,
        transaction,
        resource,
        process,
        nonce,
        release_hash,
        gate.epoch,
        key,
        transaction_id,
        connection.get_nested_transaction(),
    )


def recheck_maintenance_permit(connection: Connection, permit: MaintenancePermit) -> None:
    """Prove the original transaction and actual lock before a protected write."""
    if (
        connection is not permit.connection
        or connection.get_transaction() is not permit.transaction
    ):
        raise ValueError("Maintenance permit does not belong to this live transaction")
    if _transaction_identity(connection, permit.resource) != permit.transaction_id:
        raise ValueError("Maintenance permit database transaction no longer matches")
    if permit.savepoint is not None and not permit.savepoint.is_active:
        raise ValueError("Maintenance transaction advisory lock is missing after savepoint end")
    if not _holds_lock(connection, permit.resource, permit.lock_key, shared_only=True):
        raise ValueError("Maintenance transaction advisory lock is missing")

    gate = read_gate(connection)
    if not _matches(
        gate, permit.resource, permit.process, permit.nonce, permit.release_hash, permit.epoch
    ):
        raise ValueError("Maintenance session no longer matches the permit")
    if gate.state == "OPEN" and gate.epoch == permit.epoch:
        return
    if gate.state == "CLOSING" and gate.epoch == permit.epoch + 1:
        matching = connection.scalar(
            text("""
                SELECT EXISTS (
                    SELECT 1 FROM platform.maintenance_events
                    WHERE resource_incarnation = CAST(:resource AS uuid)
                      AND operation_id = CAST(:operation AS uuid)
                      AND event_kind = 'STATE_TRANSITION' AND result = 'APPLIED'
                      AND from_state = 'OPEN' AND to_state = 'CLOSING'
                      AND expected_epoch = :previous AND actual_epoch = :epoch
                      AND release_hash = :release_hash
                )
            """),
            {
                "resource": permit.resource.incarnation,
                "operation": gate.operation_id,
                "previous": permit.epoch,
                "epoch": gate.epoch,
                "release_hash": permit.release_hash,
            },
        )
        if matching is True:
            return
    raise ValueError("Maintenance gate does not allow the original transaction to continue")
