"""Read durable T18 startup and session evidence using an observer snapshot."""

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, text

from trading_system.platform.maintenance_contracts import (
    BackendIdentity,
    GateSnapshot,
    ProcessIdentity,
    ResourceIdentity,
    RootIdentity,
)
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_lifecycle import (
    ActiveSession,
    SessionCompletion,
    StartupEvidence,
    run_maintenance_session,
)
from trading_system.platform.maintenance_physical import verify_maintenance_cluster
from trading_system.platform.maintenance_release import (
    IndependentReleaseOriginal,
    ReleaseAuthorization,
    ReleaseReceipt,
    release_issuance,
    release_receipt,
)
from trading_system.platform.maintenance_session import _event_hash, read_gate
from trading_system.platform.maintenance_windows import (
    observe_windows_root,
    windows_processes_ended,
)

Event = Mapping[str, Any]


@dataclass(frozen=True)
class SessionReadback:
    gate: GateSnapshot
    begin_event_hash: str
    terminal_event_hash: str | None
    writers_ended: bool


@contextmanager
def _observer_snapshot(connection: Connection, resource: ResourceIdentity) -> Iterator[None]:
    if connection.dialect.name != "postgresql" or connection.in_transaction():
        raise ValueError("Maintenance observation requires an idle PostgreSQL connection")
    driver = connection.connection.driver_connection
    if driver is None or driver.autocommit is not False:
        raise ValueError("Maintenance observation requires a real PostgreSQL transaction")
    with connection.begin():
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        identity = connection.execute(
            text("""
                SELECT session_user, current_user, current_database(), oid::bigint,
                       inet_server_port(), pg_catalog.host(inet_server_addr()),
                       current_setting('transaction_isolation'),
                       current_setting('transaction_read_only')
                  FROM pg_catalog.pg_database
                 WHERE datname = current_database()
            """)
        ).one()
        hosts = (
            {"127.0.0.1", "::1"}
            if resource.cluster.host == "localhost"
            else {resource.cluster.host}
        )
        if (
            tuple(identity[:5])
            != (
                "t18p_observer",
                "t18p_observer",
                resource.database.name,
                resource.database.oid,
                resource.cluster.port,
            )
            or identity[5] not in hosts
            or tuple(identity[6:]) != ("repeatable read", "on")
        ):
            raise ValueError("Observer connection does not match the admitted TEST resource")
        yield


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def _generation_events(events: Sequence[Event], incarnation: str) -> list[Event]:
    """Return the contiguous suffix of verified events for the active generation."""
    if not events:
        return []
    if all("resource_key" not in event for event in events):
        return list(events)
    start: int | None = None
    for index, event in enumerate(events):
        resource_key = event.get("resource_key")
        if resource_key == incarnation:
            if start is None:
                start = index
        elif start is not None or not isinstance(resource_key, str) or not resource_key:
            raise ValueError("Maintenance event history failed the resource or hash-chain check")
    if start is None:
        raise ValueError("Maintenance event history failed the resource or hash-chain check")
    return list(events[start:])


def _read_history(
    connection: Connection, resource: ResourceIdentity
) -> tuple[GateSnapshot, list[Event]]:
    gate = read_gate(connection)
    if gate.resource != resource:
        raise ValueError("Recorded gate belongs to a different resource")
    events: list[Event] = [
        dict(row)
        for row in connection.execute(
            text("""
                SELECT e.*, e.operation_id::text AS operation_key,
                       e.resource_incarnation::text AS resource_key,
                       e.session_nonce::text AS nonce_key,
                       e.event_hash = pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
                           (pg_catalog.to_jsonb(e) - 'event_hash')::text, 'UTF8'
                       )), 'hex') AS verified_hash
                  FROM platform.maintenance_events AS e ORDER BY e.event_seq
            """)
        ).mappings()
    ]
    predecessor = None
    prev_seq: int | None = None
    last_applied: Event | None = None
    current_resource: str | None = None
    seen_resources: set[str] = set()
    for event in events:
        seq = event.get("event_seq")
        if type(seq) is not int or seq < 1 or (prev_seq is not None and seq <= prev_seq):
            raise ValueError("Maintenance event history failed the resource or hash-chain check")
        prev_seq = seq
        event_resource = event.get("resource_key")
        if (
            not isinstance(event_resource, str)
            or not event_resource
            or event["gate_contract"] != gate.gate_contract
            or event["prev_event_hash"] != predecessor
            or event["verified_hash"] is not True
        ):
            raise ValueError("Maintenance event history failed the resource or hash-chain check")
        predecessor = event["event_hash"]
        if event["event_kind"] == "RESTORE_REBIND":
            if (
                event is events[0]
                or last_applied is None
                or event_resource in seen_resources
                or event["result"] != "APPLIED"
                or event["from_state"] != "CLOSED"
                or event["from_state"] != last_applied["to_state"]
                or event["to_state"] != "CLOSED"
                or event["expected_epoch"] != 0
                or event["actual_epoch"] != 0
                or event.get("release_hash") is not None
                or event.get("authorization_id") is not None
                or not _is_sha256(event.get("evidence_sha256"))
                or not _is_sha256(event.get("log_sha256"))
            ):
                raise ValueError("Maintenance applied event lineage is discontinuous")
            current_resource = event_resource
            seen_resources.add(current_resource)
            last_applied = event
            continue
        if current_resource is None:
            current_resource = event_resource
            seen_resources.add(current_resource)
        elif event_resource != current_resource:
            raise ValueError("Maintenance event history failed the resource or hash-chain check")
        if event["result"] == "APPLIED":
            if last_applied is None:
                continuous = (
                    event is events[0]
                    and event["event_kind"] == "INSTALL"
                    and event["from_state"] is None
                    and event["to_state"] == "CLOSED"
                    and event["actual_epoch"] == event["expected_epoch"] == 0
                )
            else:
                continuous = (
                    event["from_state"] == last_applied["to_state"]
                    and event["expected_epoch"] == last_applied["actual_epoch"]
                    and event["actual_epoch"]
                    == event["expected_epoch"] + (event["event_kind"] == "STATE_TRANSITION")
                    and (
                        event["event_kind"] == "STATE_TRANSITION"
                        or event["event_kind"]
                        in {"SESSION_BEGIN", "SESSION_END", "SESSION_RECONCILED"}
                        and event["to_state"] == event["from_state"]
                        or event["event_kind"] == "RELEASE_AUTHORIZED"
                        and event["from_state"] == event["to_state"] == "READY_TO_RELEASE"
                        and event["operation_key"] == last_applied["operation_key"]
                    )
                )
            if not continuous:
                raise ValueError("Maintenance applied event lineage is discontinuous")
            last_applied = event
    if current_resource != resource.incarnation:
        raise ValueError("Maintenance event history failed the resource or hash-chain check")
    if (
        last_applied is None
        or last_applied["resource_key"] != gate.resource.incarnation
        or last_applied["actual_epoch"] != gate.epoch
        or last_applied["to_state"] != gate.state
        or last_applied["operation_key"] != gate.operation_id
    ):
        raise ValueError("Maintenance gate does not match the last applied event")
    return gate, events


def observe_maintenance_release(
    connection: Connection, authorization: ReleaseAuthorization
) -> ReleaseReceipt | None:
    """Read an original receipt without reopening the gate or retrying a mutation."""
    with _observer_snapshot(connection, authorization.resource):
        verify_maintenance_cluster(connection, authorization.resource.cluster)
        _, events = _read_history(connection, authorization.resource)
        return release_receipt(
            _generation_events(events, authorization.resource.incarnation), authorization
        )


def observe_maintenance_issuance(
    connection: Connection, authorization: ReleaseAuthorization
) -> str | None:
    """Find the committed issuance after a lost response.

    None means absent in this read snapshot. While a commit is unresolved the
    controller must retain its original authorization and must not issue again.
    """
    with _observer_snapshot(connection, authorization.resource):
        verify_maintenance_cluster(connection, authorization.resource.cluster)
        _, events = _read_history(connection, authorization.resource)
        issued = release_issuance(
            _generation_events(events, authorization.resource.incarnation), authorization
        )
        return None if issued is None else _event_hash(issued["event_hash"])


def observe_maintenance_ready(
    connection: Connection, expected: GateSnapshot, event_hash: str
) -> str | None:
    """Confirm the exact READY event after commit ambiguity.

    None only describes visibility in this snapshot and is not permission to
    retry an unresolved transaction.
    """
    if expected.state != "VERIFYING" or expected.operation_id is None:
        raise ValueError("READY readback requires the original VERIFYING gate")
    _event_hash(event_hash)
    with _observer_snapshot(connection, expected.resource):
        verify_maintenance_cluster(connection, expected.resource.cluster)
        _, events = _read_history(connection, expected.resource)
        active = _generation_events(events, expected.resource.incarnation)
        transitions = [
            event
            for event in active
            if event["event_kind"] == "STATE_TRANSITION"
            and event["result"] == "APPLIED"
            and event["expected_epoch"] == expected.epoch
        ]
        if not transitions:
            return None
        event = _one(transitions)
        if (
            event["event_hash"] != event_hash
            or event["operation_key"] != expected.operation_id
            or event["from_state"] != "VERIFYING"
            or event["to_state"] != "READY_TO_RELEASE"
            or event["actual_epoch"] != expected.epoch + 1
            or event["release_hash"] != expected.to_release_hash
        ):
            raise ValueError("Durable READY event does not match the attempted release")
        return _event_hash(event["evidence_sha256"])


def _one(events: Sequence[Event]) -> Event:
    if len(events) != 1:
        raise ValueError("Maintenance history does not contain one matching applied event")
    return events[0]


def _session_events(gate: GateSnapshot, events: Sequence[Event]) -> tuple[Event, Event | None]:
    session = gate.runtime_session
    if session.nonce is None or session.start_epoch is None:
        raise ValueError("There is no durable session to read")
    active = _generation_events(events, gate.resource.incarnation)
    related = [
        event
        for event in active
        if event["result"] == "APPLIED" and event["nonce_key"] == session.nonce
    ]
    for event in related:
        if (
            event["session_start_epoch"] != session.start_epoch
            or RootIdentity.model_validate_json(json.dumps(event["root_process_identity"]))
            != session.root_process_identity
            or BackendIdentity.model_validate_json(json.dumps(event["backend_identity"]))
            != session.backend_identity
        ):
            raise ValueError("Session event does not match the recorded process and backend")
    begin = _one([event for event in related if event["event_kind"] == "SESSION_BEGIN"])
    finish = [event for event in related if event["event_kind"] != "SESSION_BEGIN"]
    opening = _one(
        [
            event
            for event in active
            if event["event_kind"] == "STATE_TRANSITION"
            and event["result"] == "APPLIED"
            and event["actual_epoch"] == session.start_epoch
            and event["to_state"] == "OPEN"
        ]
    )
    if (
        begin["event_seq"] <= opening["event_seq"]
        or begin["to_state"] != "OPEN"
        or begin["actual_epoch"] != session.start_epoch
        or begin["operation_key"] != opening["operation_key"]
        or begin["release_hash"] != opening["release_hash"]
    ):
        raise ValueError("Session start is not bound to its original OPEN release")
    if session.state == "ACTIVE":
        if finish:
            raise ValueError("ACTIVE session has a competing terminal event")
        return begin, None

    terminal = _one(finish)
    if terminal["event_seq"] <= begin["event_seq"]:
        raise ValueError("Session terminal event does not follow its start")
    if session.outcome == "COMPLETED":
        if (
            terminal["event_kind"] != "SESSION_END"
            or terminal["release_hash"] != begin["release_hash"]
        ):
            raise ValueError("Normal session completion does not match the original release")
        if terminal["to_state"] == "OPEN":
            if (
                terminal["actual_epoch"] != session.start_epoch
                or terminal["operation_key"] != begin["operation_key"]
            ):
                raise ValueError("Session completion is outside the original OPEN epoch")
        else:
            _one(
                [
                    event
                    for event in active
                    if event["event_kind"] == "STATE_TRANSITION"
                    and event["result"] == "APPLIED"
                    and event["from_state"] == "OPEN"
                    and event["to_state"] == terminal["to_state"] == "CLOSING"
                    and event["actual_epoch"] == terminal["actual_epoch"] == session.start_epoch + 1
                    and event["operation_key"] == terminal["operation_key"]
                    and event["release_hash"] == terminal["release_hash"]
                    and begin["event_seq"] < event["event_seq"] < terminal["event_seq"]
                ]
            )
    elif (
        terminal["event_kind"] != "SESSION_RECONCILED"
        or terminal["to_state"] != "CLOSED"
        or terminal["evidence_sha256"] != session.verification_hash
    ):
        raise ValueError("Session reconciliation does not match the recorded verification")
    return begin, terminal


def verify_reconciled_release_history(
    connection: Connection, expected: GateSnapshot, original: IndependentReleaseOriginal
) -> None:
    """Check the previously committed session evidence in the caller's snapshot."""
    reference = original.reconciled_session
    if reference is None:
        return
    connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    observed, events = _read_history(connection, expected.resource)
    if observed != expected:
        raise ValueError("Maintenance gate changed before reconciliation readback")
    _, terminal = _session_events(observed, events)
    if (
        terminal is None
        or terminal["event_hash"] != reference.event_hash
        or terminal["actual_epoch"] >= expected.epoch
        or terminal["recorded_at"] > original.verified_at
    ):
        raise ValueError("Original does not reference the prior durable RECONCILED event")


def observe_maintenance_reconciliation(
    connection: Connection, expected: GateSnapshot, event_hash: str
) -> str | None:
    """Read the exact attempted reconciliation. None is only absence in this snapshot."""
    session = expected.runtime_session
    if expected.state != "CLOSED" or session.state != "ACTIVE" or session.nonce is None:
        raise ValueError("Reconciliation readback requires the original CLOSED ACTIVE gate")
    if expected.operation_id is None:
        raise ValueError("Reconciliation readback requires the original operation")
    _event_hash(event_hash)
    with _observer_snapshot(connection, expected.resource):
        verify_maintenance_cluster(connection, expected.resource.cluster)
        _, events = _read_history(connection, expected.resource)
        active = _generation_events(events, expected.resource.incarnation)
        terminal = [
            event
            for event in active
            if event["result"] == "APPLIED"
            and event["nonce_key"] == session.nonce
            and event["event_kind"] in {"SESSION_RECONCILED", "SESSION_END"}
        ]
        if not terminal:
            return None
        event = _one(terminal)
        if (
            event["event_kind"] != "SESSION_RECONCILED"
            or event["event_hash"] != event_hash
            or event["operation_key"] != expected.operation_id
            or event["from_state"] != "CLOSED"
            or event["to_state"] != "CLOSED"
            or event["expected_epoch"] != expected.epoch
            or event["actual_epoch"] != expected.epoch
            or event["release_hash"] != expected.to_release_hash
        ):
            raise ValueError("Durable reconciliation does not match the attempted operation")
        return _event_hash(event["evidence_sha256"])


def _writers_ended(
    connection: Connection,
    gate: GateSnapshot,
    windows_group_ended: Callable[[RootIdentity], bool],
) -> bool:
    session = gate.runtime_session
    root, backend = session.root_process_identity, session.backend_identity
    if root is None or backend is None or windows_group_ended(root) is not True:
        return False
    # The restricted observer need not see another role's backend_start. Any
    # visible holder of this PID, including PID reuse, leaves departure unproved.
    departed = connection.execute(
        text("SELECT NOT EXISTS (SELECT FROM pg_catalog.pg_stat_activity WHERE pid = :pid)"),
        {"pid": backend.pid},
    ).scalar_one()
    return departed is True


def observe_maintenance_start(
    connection: Connection,
    *,
    resource: ResourceIdentity,
    windows_group_ended: Callable[[RootIdentity], bool],
    expected_release_hash: str,
    expected_verification_hash: str,
) -> StartupEvidence:
    """Prove prior departure and the exact OPEN evidence under the lifecycle lock."""
    with _observer_snapshot(connection, resource):
        gate, events = _read_history(connection, resource)
        active = _generation_events(events, resource.incarnation)
        if (
            gate.state != "OPEN"
            or gate.to_release_hash != expected_release_hash
            or gate.last_verified_hash != expected_verification_hash
            or gate.runtime_session.state == "ACTIVE"
        ):
            raise ValueError("Maintenance startup lacks a verified OPEN release and clean session")
        release = _one(
            [
                event
                for event in active
                if event["event_kind"] == "STATE_TRANSITION"
                and event["result"] == "APPLIED"
                and event["from_state"] == "READY_TO_RELEASE"
                and event["to_state"] == "OPEN"
                and event["expected_epoch"] == gate.epoch - 1
                and event["actual_epoch"] == gate.epoch
                and event["operation_key"] == gate.operation_id
                and event["release_hash"] == expected_release_hash
                and event["evidence_sha256"] == expected_verification_hash
                and event["authorization_id"] is not None
            ]
        )
        if release["event_seq"] <= active[0]["event_seq"]:
            raise ValueError("OPEN release does not follow the original installation")
        if gate.runtime_session.state == "NONE":
            if any(
                event["nonce_key"] is not None and event["result"] == "APPLIED" for event in active
            ):
                raise ValueError("Initial gate state conflicts with durable session history")
        else:
            begin, terminal = _session_events(gate, events)
            if (
                terminal is None
                or (
                    release["event_seq"] > begin["event_seq"]
                    and release["event_seq"] <= terminal["event_seq"]
                )
                or (
                    gate.runtime_session.outcome == "RECONCILED"
                    and release["event_seq"] <= terminal["event_seq"]
                )
            ):
                raise ValueError("OPEN release does not follow the applicable session evidence")
            if not _writers_ended(connection, gate, windows_group_ended):
                raise ValueError("Prior writer group or recorder backend departure is unproved")
        return StartupEvidence(gate, str(events[-1]["event_hash"]))


def observe_maintenance_session(
    connection: Connection,
    *,
    resource: ResourceIdentity,
    nonce: str,
    windows_group_ended: Callable[[RootIdentity], bool],
) -> SessionReadback:
    """Read the exact recorded session without retrying its uncertain commit."""
    with _observer_snapshot(connection, resource):
        gate, events = _read_history(connection, resource)
        if gate.runtime_session.nonce != nonce:
            raise ValueError("Observer cannot establish the requested session outcome")
        begin, terminal = _session_events(gate, events)
        return SessionReadback(
            gate,
            str(begin["event_hash"]),
            str(terminal["event_hash"]) if terminal is not None else None,
            _writers_ended(connection, gate, windows_group_ended),
        )


def run_observed_maintenance_session[T](
    files: MaintenanceFiles,
    identity_digest: str,
    *,
    resource: ResourceIdentity,
    code_sha: str,
    worker_pids: tuple[int, ...],
    expected_release_hash: str,
    expected_verification_hash: str,
    observer: Engine,
    open_recorder: Callable[[], AbstractContextManager[Connection]],
    run: Callable[[ActiveSession], T],
    verify_drained: Callable[[ActiveSession], bool],
) -> SessionCompletion[T]:
    """Compose the real observer and Windows adapter for an admitted TEST resource."""

    def group_ended(group: RootIdentity) -> bool:
        prior_root = ProcessIdentity.model_validate(group.model_dump(exclude={"workers"}))
        return windows_processes_ended((prior_root, *group.workers))

    def observe() -> StartupEvidence:
        with observer.connect() as connection:
            return observe_maintenance_start(
                connection,
                resource=resource,
                windows_group_ended=group_ended,
                expected_release_hash=expected_release_hash,
                expected_verification_hash=expected_verification_hash,
            )

    return run_maintenance_session(
        files,
        identity_digest,
        resource=resource,
        root=observe_windows_root(code_sha, worker_pids),
        observe_start=observe,
        open_recorder=open_recorder,
        run=run,
        verify_drained=verify_drained,
    )
