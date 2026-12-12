"""Close a previously qualified T18 TEST resource through its drain barriers."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, text

from trading_system.platform.maintenance_cas import verify_maintenance_cas
from trading_system.platform.maintenance_contracts import GateSnapshot, ProcessIdentity
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_physical import verify_maintenance_cluster
from trading_system.platform.maintenance_session import read_gate
from trading_system.platform.maintenance_windows import windows_processes_ended


def _read_operator(c: Connection, expected: GateSnapshot) -> GateSnapshot:
    driver = c.connection.driver_connection
    if (
        c.dialect.name != "postgresql"
        or not c.in_transaction()
        or driver is None
        or driver.autocommit
    ):
        raise ValueError("Maintenance close requires an operator PostgreSQL transaction")
    identity = c.execute(
        text("""
            SELECT current_user, session_user, current_database(),
                   inet_server_addr()::text, inet_server_port(),
                   (SELECT oid::bigint FROM pg_catalog.pg_database
                    WHERE datname=current_database()),
                   current_setting('transaction_isolation')
        """)
    ).one()
    resource = expected.resource
    if tuple(identity) != (
        "t18p_operator",
        "t18p_operator",
        resource.database.name,
        resource.cluster.host + "/32",
        resource.cluster.port,
        resource.database.oid,
        "read committed",
    ):
        raise ValueError("Maintenance close operator or physical endpoint mismatch")
    verify_maintenance_cluster(c, resource.cluster)
    return read_gate(c)


def _advance_close(c: Connection, gate: GateSnapshot, after: str) -> GateSnapshot:
    c.execute(
        text("SELECT gate_id FROM platform.maintenance_gate WHERE gate_id=1 FOR UPDATE")
    ).scalar_one()
    if read_gate(c) != gate:
        raise ValueError("Maintenance state or session changed before close")
    c.execute(text("SET LOCAL synchronous_commit = on"))
    changed = c.execute(
        text("""
            UPDATE platform.maintenance_gate
               SET state=:after, epoch=epoch+1, reason='controlled close', actor=session_user
             WHERE gate_id=1 AND state=:before AND epoch=:epoch
               AND resource_incarnation=CAST(:resource AS uuid)
               AND operation_id=CAST(:operation AS uuid)
        """),
        {
            "after": after,
            "before": gate.state,
            "epoch": gate.epoch,
            "resource": gate.resource.incarnation,
            "operation": gate.operation_id,
        },
    )
    if changed.rowcount != 1:
        raise ValueError("Maintenance state or session changed before close")
    c.execute(
        text("""
            INSERT INTO platform.maintenance_events (
                operation_id, gate_contract, event_kind, from_state, to_state, expected_epoch,
                actual_epoch, resource_incarnation, release_hash, result, actor, reason
            ) VALUES (
                CAST(:operation AS uuid), :contract, 'STATE_TRANSITION', :before, :after, :epoch,
                :epoch+1, CAST(:resource AS uuid), :release, 'APPLIED', session_user,
                'controlled close'
            )
        """),
        {
            "operation": gate.operation_id,
            "contract": gate.gate_contract,
            "before": gate.state,
            "after": after,
            "epoch": gate.epoch,
            "resource": gate.resource.incarnation,
            "release": gate.to_release_hash,
        },
    )
    return read_gate(c)


def request_maintenance_close(
    engine: Engine, files: MaintenanceFiles, digest: str, expected: GateSnapshot
) -> GateSnapshot:
    """Persist CLOSING, preventing new cooperating writes while prior work drains."""
    if files.expected.incarnation != expected.resource.incarnation or expected.state != "OPEN":
        raise ValueError("Close requires the approved OPEN resource")
    with files.lock("operator", digest):
        verify_maintenance_cas(expected.resource.cas)
        with engine.begin() as c:
            if _read_operator(c, expected) != expected:
                raise ValueError("OPEN maintenance observation changed")
            closing = _advance_close(c, expected, "CLOSING")
    disable_maintenance_writers(engine, files, digest, closing)
    return closing


def disable_maintenance_writers(
    engine: Engine, files: MaintenanceFiles, digest: str, expected: GateSnapshot
) -> None:
    """Resume login shutdown for the same durable CLOSING epoch."""
    if files.expected.incarnation != expected.resource.incarnation or expected.state != "CLOSING":
        raise ValueError("Writer shutdown requires the approved CLOSING resource")
    with files.lock("operator", digest), engine.begin() as c:
        observed = _read_operator(c, expected)
        if (
            observed.resource != expected.resource
            or observed.epoch != expected.epoch
            or observed.operation_id != expected.operation_id
            or observed.state != "CLOSING"
        ):
            raise ValueError("CLOSING writer shutdown observation changed")
        c.execute(text("SET LOCAL synchronous_commit = on"))
        if (
            c.scalar(
                text("""
                SELECT platform.maintenance_disable_writers_v2(
                    :epoch, CAST(:resource AS uuid), CAST(:operation AS uuid)
                )
            """),
                {
                    "epoch": expected.epoch,
                    "resource": expected.resource.incarnation,
                    "operation": expected.operation_id,
                },
            )
            is not True
        ):
            raise ValueError("Writer login shutdown could not be verified")


def _database_drained(
    c: Connection, gate: GateSnapshot, *, writer_logins_restored: bool = False
) -> bool:
    return (
        c.scalar(
            text("""
            WITH RECURSIVE writers(oid) AS (
                SELECT oid FROM pg_catalog.pg_roles WHERE rolname IN (:app, 't18p_session')
                UNION
                SELECT m.member FROM pg_catalog.pg_auth_members m JOIN writers w ON m.roleid=w.oid
            ), eligible_roles(oid) AS (
                SELECT oid FROM pg_catalog.pg_roles
                 WHERE rolcanlogin AND rolname NOT IN ('t18p_operator','ts_bootstrap_admin')
                   AND (NOT :restored OR rolname NOT IN (:app, 't18p_session'))
                   AND has_database_privilege(oid, :oid, 'CONNECT')
                UNION
                SELECT m.roleid FROM pg_catalog.pg_auth_members m
                JOIN eligible_roles r ON m.member=r.oid
            )
            SELECT (
                SELECT count(*) FROM pg_catalog.pg_roles
                WHERE rolname IN (:app, 't18p_session') AND rolcanlogin = :restored
                  AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb
                  AND NOT rolreplication AND NOT rolbypassrls
            ) = 2
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_auth_members AS member
                JOIN pg_catalog.pg_roles AS role ON role.oid = member.member
                WHERE role.rolname IN (:app, 't18p_session')
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles r JOIN writers w USING (oid)
                WHERE rolcanlogin AND (NOT :restored OR rolname NOT IN (:app, 't18p_session'))
            )
            AND NOT EXISTS (
                SELECT 1 FROM eligible_roles r
                JOIN pg_catalog.pg_roles login_role USING (oid)
                WHERE login_role.rolsuper OR EXISTS (
                    SELECT 1 FROM pg_catalog.pg_class rel
                    JOIN pg_catalog.pg_namespace n ON n.oid=rel.relnamespace
                    WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema'
                      AND (
                          rel.relkind IN ('r','p','v','f')
                          AND (has_table_privilege(r.oid,rel.oid,'INSERT,UPDATE,DELETE,TRUNCATE')
                               OR has_any_column_privilege(r.oid,rel.oid,'INSERT,UPDATE'))
                          OR rel.relkind='S'
                          AND has_sequence_privilege(r.oid,rel.oid,'USAGE,UPDATE')
                      )
                )
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_stat_activity
                 WHERE datid=:oid AND pid<>pg_backend_pid()
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_prepared_xacts WHERE database=current_database()
            )
        """),
            {
                "app": gate.resource.database.app_role,
                "oid": gate.resource.database.oid,
                "restored": writer_logins_restored,
            },
        )
        is True
    )


_DATABASE_BARRIER_ROWS = """
    FROM pg_catalog.pg_locks,
         (SELECT hashtextextended(:resource, 1802) AS key) AS barrier
    WHERE locktype = 'advisory' AND pid = pg_backend_pid()
      AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
      AND objsubid = 1 AND granted
      AND classid::bigint = ((barrier.key >> 32) & 4294967295)
      AND objid::bigint = (barrier.key & 4294967295)
"""
_DATABASE_BARRIER_HELD = text(f"SELECT EXISTS (SELECT 1 {_DATABASE_BARRIER_ROWS})")
_COLLECTION_BARRIER_TRANSACTION = text(f"""
    SELECT virtualtransaction {_DATABASE_BARRIER_ROWS}
      AND mode = 'ExclusiveLock' AND current_setting('transaction_read_only') = 'on'
""")


def _lock_database_barrier(c: Connection, resource_incarnation: str) -> None:
    params = {"resource": resource_incarnation}
    already_held = c.scalar(_DATABASE_BARRIER_HELD, params)
    if already_held is not False:
        raise ValueError("Maintenance connection already holds the database barrier")
    locked = c.scalar(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:resource, 1802))"),
        params,
    )
    if locked is not True:
        raise ValueError("Maintenance database barrier is still busy")


def _collection_barrier_transaction(c: Connection, resource_incarnation: str) -> str:
    virtual_id = c.scalar(_COLLECTION_BARRIER_TRANSACTION, {"resource": resource_incarnation})
    if not isinstance(virtual_id, str) or not virtual_id:
        raise ValueError(
            "Collection requires the exclusive database barrier in a read-only transaction"
        )
    return virtual_id


def _verify_drained(
    c: Connection, snapshot: GateSnapshot, *, writer_logins_restored: bool = False
) -> None:
    verify_maintenance_cas(snapshot.resource.cas)
    root = snapshot.runtime_session.root_process_identity
    if root is not None:
        process = ProcessIdentity.model_validate(root.model_dump(exclude={"workers"}))
        if not windows_processes_ended((process, *root.workers)):
            raise ValueError("Registered maintenance writers are still present")
    if not _database_drained(c, snapshot, writer_logins_restored=writer_logins_restored):
        raise ValueError("Maintenance database identities or transactions are not drained")


@contextmanager
def _hold_drained_snapshot(
    engine: Engine,
    files: MaintenanceFiles,
    digest: str,
    expected: GateSnapshot,
    states: frozenset[str],
    *,
    recheck_collection: bool = False,
) -> Iterator[Connection]:
    if files.expected.incarnation != expected.resource.incarnation or expected.state not in states:
        raise ValueError("Maintenance verification requires an approved non-open resource")
    changed = f"{expected.state} maintenance observation changed"
    with files.lock("operator", digest), files.lock("lifecycle", digest):
        with engine.connect() as c, c.begin() as transaction:
            c.execute(text("SET TRANSACTION READ ONLY"))
            if _read_operator(c, expected) != expected:
                raise ValueError(changed)
            _lock_database_barrier(c, expected.resource.incarnation)
            with files.lock("cas", digest):
                if _read_operator(c, expected) != expected:
                    raise ValueError(changed)
                collection_transaction = None
                if recheck_collection:
                    collection_transaction = _collection_barrier_transaction(
                        c, expected.resource.incarnation
                    )
                    c.execute(text("SELECT pg_catalog.pg_stat_clear_snapshot()"))
                _verify_drained(c, expected)
                yield c
                if collection_transaction is not None:
                    if not transaction.is_active:
                        raise ValueError("Collection transaction ended before recheck")
                    if collection_transaction != _collection_barrier_transaction(
                        c, expected.resource.incarnation
                    ):
                        raise ValueError(
                            "Collection database transaction changed during collection"
                        )
                    c.execute(text("SELECT pg_catalog.pg_stat_clear_snapshot()"))
                    if _read_operator(c, expected) != expected:
                        raise ValueError(f"{changed} during collection")
                    _verify_drained(c, expected)
                c.commit()


def recheck_closed_collection_quiescence(
    c: Connection, expected: GateSnapshot, *, expected_barrier_transaction: str
) -> None:
    """Re-verify barrier transaction, CLOSED gate, and drain before publishing.

    Calling this inside an active ``hold_closed_collection_snapshot`` block
    before writing ``completion.json`` ensures any barrier drift, gate change,
    or drain failure aborts before an authoritative completion marker hits disk.
    """
    if expected.state != "CLOSED":
        raise ValueError("Collection quiescence recheck requires an admitted CLOSED snapshot")
    if not isinstance(expected_barrier_transaction, str) or not expected_barrier_transaction:
        raise ValueError("Collection quiescence recheck requires the original barrier transaction")
    if not c.in_transaction():
        raise ValueError("Collection transaction ended before recheck")
    if expected_barrier_transaction != _collection_barrier_transaction(
        c, expected.resource.incarnation
    ):
        raise ValueError("Collection database transaction changed during collection")
    c.execute(text("SELECT pg_catalog.pg_stat_clear_snapshot()"))
    if _read_operator(c, expected) != expected:
        raise ValueError("CLOSED maintenance observation changed during collection")
    _verify_drained(c, expected)


@contextmanager
def hold_closed_collection_snapshot(
    engine: Engine, files: MaintenanceFiles, digest: str, expected: GateSnapshot
) -> Iterator[Connection]:
    """Hold an exact CLOSED source while a collector reads it.

    The collector must close every auxiliary database connection before leaving
    the block. The post-collection recheck runs in the same read-only operator
    transaction after clearing the PostgreSQL statistics snapshot, so a backend
    left behind, a state change, or a CAS/process drain failure raises instead
    of producing a successful exit.
    """
    if files.expected.incarnation != expected.resource.incarnation or expected.state != "CLOSED":
        raise ValueError("Collection requires the approved CLOSED resource")
    with _hold_drained_snapshot(
        engine,
        files,
        digest,
        expected,
        frozenset({"CLOSED"}),
        recheck_collection=True,
    ) as c:
        yield c


@contextmanager
def hold_drained_maintenance_snapshot(
    engine: Engine, files: MaintenanceFiles, digest: str, expected: GateSnapshot
) -> Iterator[Connection]:
    """Hold the file and DB barriers over an exact, read-only drained snapshot."""
    with _hold_drained_snapshot(
        engine,
        files,
        digest,
        expected,
        frozenset({"CLOSED", "READY_TO_RELEASE"}),
    ) as c:
        yield c


@contextmanager
def hold_verifying_snapshot(
    engine: Engine, files: MaintenanceFiles, digest: str, expected: GateSnapshot
) -> Iterator[Connection]:
    """Hold the same barriers over an exact, read-only VERIFYING snapshot."""
    with _hold_drained_snapshot(engine, files, digest, expected, frozenset({"VERIFYING"})) as c:
        yield c


def verify_closed_maintenance_source(
    engine: Engine, files: MaintenanceFiles, digest: str, expected: GateSnapshot
) -> GateSnapshot:
    """Measure physical identity and drain on an exact CLOSED source without changing it."""
    if files.expected.incarnation != expected.resource.incarnation or expected.state != "CLOSED":
        raise ValueError("Source verification requires the approved CLOSED resource")
    with hold_drained_maintenance_snapshot(engine, files, digest, expected):
        return expected


def finish_maintenance_close(
    engine: Engine, files: MaintenanceFiles, digest: str, expected: GateSnapshot
) -> GateSnapshot:
    """Try to finish closure after independently authorized login shutdown and drain."""
    if files.expected.incarnation != expected.resource.incarnation or expected.state != "CLOSING":
        raise ValueError("Finish requires the approved CLOSING resource")
    with files.lock("operator", digest), files.lock("lifecycle", digest):
        with engine.begin() as c:
            snapshot = _read_operator(c, expected)
            if (
                snapshot.resource != expected.resource
                or snapshot.state != "CLOSING"
                or snapshot.epoch != expected.epoch
                or snapshot.operation_id != expected.operation_id
            ):
                raise ValueError("CLOSING maintenance observation changed")
            _lock_database_barrier(c, snapshot.resource.incarnation)
            with files.lock("cas", digest):
                snapshot = _read_operator(c, snapshot)
                _verify_drained(c, snapshot)
                closed = _advance_close(c, snapshot, "CLOSED")
                c.commit()
    return closed
