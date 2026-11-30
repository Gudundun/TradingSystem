"""Explicit synthetic TEST for the recorder database protocol.

The coordinator supplies a pre-admitted, freshly installed source and approved
role credentials. This fixture never creates or resets an instance, and only
consumes the initial empty gate once. It does not attest OS or Owner admission.
"""

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

import pytest
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError

from trading_system.platform.maintenance_contracts import (
    GATE_CONTRACT,
    ProcessIdentity,
    ResourceIdentity,
    RootIdentity,
    RuntimeSession,
)
from trading_system.platform.maintenance_permit import (
    acquire_maintenance_permit,
    recheck_maintenance_permit,
)
from trading_system.platform.maintenance_session import (
    read_gate,
    record_session_begin,
    record_session_end,
)

SOURCE = Path("D:/TradingSystem_Development/T18-v2-TEST-source")
ROLE_ENV = {
    "ts_test": "TS_T18P_APP_PASSWORD",
    "t18p_operator": "TS_T18P_OPERATOR_PASSWORD",
    "t18p_observer": "TS_T18P_OBSERVER_PASSWORD",
    "t18p_session": "TS_T18P_RECORDER_PASSWORD",
}
RELEASE = "a" * 64
VERIFICATION = "b" * 64


class SessionParameters(TypedDict):
    identity: ResourceIdentity
    nonce: str
    root: RootIdentity


class AppParameters(TypedDict):
    resource: ResourceIdentity
    process: ProcessIdentity
    nonce: str
    release_hash: str


def _source() -> ResourceIdentity:
    value = os.getenv("TS_T18P_SOURCE_IDENTITY")
    if value is None:
        pytest.skip("Explicit T18 synthetic source and roles required")
    path = Path(value)
    if path.is_symlink() or path.is_junction() or not path.is_absolute():
        raise ValueError("T18 identity file must be an absolute ordinary file")
    path = path.resolve(strict=True)
    if not path.is_relative_to(SOURCE) or path.stat().st_size > 8192:
        raise ValueError("Identity file must be bounded to the admitted TEST root")
    identity = ResourceIdentity.model_validate_json(path.read_bytes())
    if (
        identity.cluster.host != "127.0.0.1"
        or identity.cluster.port != 63371
        or identity.database.name != "ai_investment_test"
        or identity.database.app_role != "ts_test"
        or Path(identity.cluster.data_directory).resolve(strict=True) != SOURCE / "cluster"
        or not Path(identity.cas.root).resolve(strict=True).is_relative_to(SOURCE)
    ):
        raise ValueError("Identity does not match the approved TEST source")
    return identity


def _event(
    connection: Connection,
    identity: ResourceIdentity,
    operation: str,
    kind: str,
    from_state: str | None,
    to_state: str,
    epoch: int,
) -> str:
    actual = connection.scalar(
        text("""
            INSERT INTO platform.maintenance_events (
                operation_id, authorization_id, gate_contract, event_kind, from_state, to_state,
                expected_epoch, actual_epoch, resource_incarnation, release_hash, evidence_sha256,
                result, actor, reason
            ) VALUES (
                CAST(:operation AS uuid), CAST(:authorization AS uuid), :contract, :kind,
                :from_state, :to_state, :expected, :epoch, CAST(:incarnation AS uuid),
                :release, :verification, 'APPLIED', 'synthetic-fixture', 'synthetic P1 exercise'
            ) RETURNING event_hash
        """),
        {
            "operation": operation,
            "authorization": str(uuid4()) if to_state == "OPEN" else None,
            "contract": GATE_CONTRACT,
            "kind": kind,
            "from_state": from_state,
            "to_state": to_state,
            "expected": max(epoch - 1, 0),
            "epoch": epoch,
            "incarnation": identity.incarnation,
            "release": RELEASE if epoch else None,
            "verification": VERIFICATION if to_state == "OPEN" else None,
        },
    )
    assert isinstance(actual, str)
    return actual


def _seed_synthetic_gate(connection: Connection, identity: ResourceIdentity, operation: str) -> str:
    actual = connection.execute(
        text("""
            SELECT current_database(),
                   (SELECT oid::bigint FROM pg_catalog.pg_database
                    WHERE datname=current_database()),
                   inet_server_port(), host(inet_server_addr()), session_user
        """)
    ).one()
    assert tuple(actual) == (
        identity.database.name,
        identity.database.oid,
        identity.cluster.port,
        identity.cluster.host,
        "t18p_operator",
    )
    assert connection.scalar(text("SELECT count(*) FROM platform.maintenance_gate")) == 0
    assert connection.scalar(text("SELECT count(*) FROM platform.maintenance_events")) == 0
    empty = RuntimeSession(
        state="NONE",
        nonce=None,
        root_process_identity=None,
        backend_identity=None,
        start_epoch=None,
        outcome=None,
        verification_hash=None,
    )
    connection.execute(
        text("""
            INSERT INTO platform.maintenance_gate (
                gate_id, gate_contract, state, epoch, resource_incarnation, database_identity,
                cluster_identity, cas_root_identity, operation_id, runtime_session, reason, actor
            ) VALUES (
                1, :contract, 'CLOSED', 0, CAST(:incarnation AS uuid), CAST(:database AS jsonb),
                CAST(:cluster AS jsonb), CAST(:cas AS jsonb), CAST(:operation AS uuid),
                CAST(:session AS jsonb), 'synthetic install', 'synthetic-fixture'
            )
        """),
        {
            "contract": GATE_CONTRACT,
            "incarnation": identity.incarnation,
            "database": identity.database.model_dump_json(),
            "cluster": identity.cluster.model_dump_json(),
            "cas": identity.cas.model_dump_json(),
            "operation": operation,
            "session": empty.model_dump_json(),
        },
    )
    _event(connection, identity, operation, "INSTALL", None, "CLOSED", 0)
    prior = "CLOSED"
    for epoch, stage in enumerate(("MIGRATING", "VERIFYING", "READY_TO_RELEASE", "OPEN"), 1):
        connection.execute(
            text("""
                UPDATE platform.maintenance_gate SET state=:stage, epoch=:epoch,
                    to_release_hash=:release, last_verified_hash=:verification
                WHERE gate_id=1 AND epoch=:previous
            """),
            {
                "stage": stage,
                "epoch": epoch,
                "previous": epoch - 1,
                "release": RELEASE,
                "verification": VERIFICATION,
            },
        )
        tail = _event(connection, identity, operation, "STATE_TRANSITION", prior, stage, epoch)
        prior = stage
    return tail


@pytest.mark.integration
def test_postgres_recorder_commits_atomic_events_on_its_original_backend() -> None:
    identity = _source()
    engines = {
        role: create_engine(
            URL.create(
                "postgresql+psycopg",
                username=role,
                password=os.environ[variable],
                host=identity.cluster.host,
                port=identity.cluster.port,
                database=identity.database.name,
            ),
            hide_parameters=True,
        )
        for role, variable in ROLE_ENV.items()
    }
    operator = engines["t18p_operator"]
    observer = engines["t18p_observer"]
    recorder = engines["t18p_session"]
    operation = str(uuid4())
    nonce = str(uuid4())
    root = RootIdentity(
        pid=os.getpid(),
        started_at=datetime.now(UTC),
        principal="SYNTHETIC fixture",
        code_sha="1" * 40,
        workers=(),
    )
    parameters: SessionParameters = {"identity": identity, "nonce": nonce, "root": root}

    try:
        with operator.begin() as connection:
            prior = _seed_synthetic_gate(connection, identity, operation)
        with pytest.raises(DBAPIError, match="lacks an atomic APPLIED event"):
            with operator.begin() as connection:
                connection.execute(
                    text("UPDATE platform.maintenance_gate SET state='CLOSING', epoch=5")
                )
        with pytest.raises(DBAPIError, match="invalid maintenance state transition"):
            with operator.begin() as connection:
                connection.execute(
                    text("UPDATE platform.maintenance_gate SET state='MIGRATING', epoch=5")
                )
        with pytest.raises(DBAPIError, match="cannot change in the same epoch"):
            with operator.begin() as connection:
                connection.execute(
                    text("UPDATE platform.maintenance_gate SET to_release_hash=:wrong"),
                    {"wrong": "f" * 64},
                )
        with recorder.connect() as real:
            with pytest.raises(DBAPIError), real.begin():
                real.execute(text("UPDATE platform.maintenance_gate SET epoch=9"))
            with pytest.raises(DBAPIError), real.begin():
                record_session_begin(
                    real, expected_epoch=4, previous_evidence="0" * 64, **parameters
                )
            with real.begin():
                started = record_session_begin(
                    real, expected_epoch=4, previous_evidence=prior, **parameters
                )
            with observer.begin() as connection:
                active = read_gate(connection)
                assert active.runtime_session.state == "ACTIVE"
                assert active.runtime_session.backend_identity is not None
                assert active.runtime_session.backend_identity.session_user == "t18p_session"
            with pytest.raises(DBAPIError), recorder.begin() as another:
                record_session_end(another, start_epoch=4, **parameters)

            app = engines["ts_test"]
            app_parameters: AppParameters = {
                "resource": identity,
                "process": ProcessIdentity.model_validate(root.model_dump(exclude={"workers"})),
                "nonce": nonce,
                "release_hash": RELEASE,
            }
            with app.begin() as overlapping:
                lock = {"resource": identity.incarnation}
                overlapping.execute(
                    text("SELECT pg_advisory_lock_shared(hashtextextended(:resource, 1802))"),
                    lock,
                )
                try:
                    with pytest.raises(ValueError, match="already holds"):
                        acquire_maintenance_permit(overlapping, **app_parameters)
                finally:
                    assert (
                        overlapping.scalar(
                            text(
                                "SELECT pg_advisory_unlock_shared("
                                "hashtextextended(:resource, 1802))"
                            ),
                            lock,
                        )
                        is True
                    )

            with app.begin() as scoped:
                savepoint = scoped.begin_nested()
                lost = acquire_maintenance_permit(scoped, **app_parameters)
                recheck_maintenance_permit(scoped, lost)
                savepoint.rollback()
                with pytest.raises(ValueError, match="lock is missing"):
                    recheck_maintenance_permit(scoped, lost)

            with app.begin() as original:
                permit = acquire_maintenance_permit(original, **app_parameters)
                recheck_maintenance_permit(original, permit)
                with app.begin() as foreign:
                    with pytest.raises(ValueError, match="this live transaction"):
                        recheck_maintenance_permit(foreign, permit)
                with operator.begin() as connection:
                    assert (
                        connection.scalar(
                            text("SELECT pg_try_advisory_xact_lock(:candidate)"),
                            {"candidate": permit.lock_key},
                        )
                        is False
                    )
                    connection.execute(
                        text("""
                            UPDATE platform.maintenance_gate SET state='CLOSING', epoch=5
                            WHERE gate_id=1 AND state='OPEN' AND epoch=4
                        """)
                    )
                    closing = _event(
                        connection, identity, operation, "STATE_TRANSITION", "OPEN", "CLOSING", 5
                    )
                recheck_maintenance_permit(original, permit)
                with app.begin() as new:
                    with pytest.raises(ValueError, match="in OPEN"):
                        acquire_maintenance_permit(new, **app_parameters)
            with operator.begin() as connection:
                assert (
                    connection.scalar(
                        text("SELECT pg_try_advisory_xact_lock(:candidate)"),
                        {"candidate": permit.lock_key},
                    )
                    is True
                )
            transaction = real.begin()
            record_session_end(real, start_epoch=4, **parameters)
            transaction.rollback()
            with observer.begin() as connection:
                assert read_gate(connection).runtime_session.state == "ACTIVE"
            with real.begin():
                ended = record_session_end(real, start_epoch=4, **parameters)
            with pytest.raises(DBAPIError), real.begin():
                record_session_end(real, start_epoch=4, **parameters)

        with observer.begin() as connection:
            gate = read_gate(connection)
            assert gate.state == "CLOSING"
            assert gate.epoch == 5
            assert gate.runtime_session.state == "CLEAN"
            assert gate.runtime_session.outcome == "COMPLETED"
            events = connection.execute(
                text("""
                    SELECT event_kind, prev_event_hash, event_hash FROM platform.maintenance_events
                    WHERE event_kind <> 'INSTALL' ORDER BY event_seq
                """)
            ).all()
            assert [tuple(event) for event in events[-3:]] == [
                ("SESSION_BEGIN", prior, started),
                ("STATE_TRANSITION", started, closing),
                ("SESSION_END", closing, ended),
            ]
    finally:
        for engine in engines.values():
            engine.dispose()
