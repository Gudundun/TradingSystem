"""Coordinate one admitted TEST command group and its dedicated recorder.

The caller must authenticate the resource and observed process group, provide
the observer's startup check, and prove completion of every writer and attempt.
The composition root and OS process observation are outside this coordinator.
"""

import os
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from trading_system.platform.maintenance_contracts import (
    GateSnapshot,
    ResourceIdentity,
    RootIdentity,
)
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_session import record_session_begin, record_session_end
from trading_system.platform.maintenance_windows import verify_windows_root, windows_processes_ended


@dataclass(frozen=True)
class StartupEvidence:
    gate: GateSnapshot
    predecessor_hash: str


@dataclass(frozen=True)
class ActiveSession:
    resource: ResourceIdentity
    root: RootIdentity
    nonce: str
    epoch: int
    release_hash: str
    begin_event_hash: str


@dataclass(frozen=True)
class SessionCompletion[T]:
    value: T
    session: ActiveSession
    end_event_hash: str


class SessionOutcomeUnknown(RuntimeError):
    """Resolve the actual durable outcome by observation under the original nonce."""

    def __init__(self, phase: Literal["BEGIN", "END"], nonce: str) -> None:
        self.phase = phase
        self.nonce = nonce
        super().__init__(f"Maintenance session {phase} response unknown for {nonce}")


def _recorder_driver(connection: Connection) -> object:
    if (
        connection.dialect.name != "postgresql"
        or not isinstance(connection.engine.pool, NullPool)
        or connection.closed
        or connection.invalidated
        or connection.in_transaction()
    ):
        raise ValueError("A dedicated idle PostgreSQL recorder using NullPool is required")
    driver = connection.connection.driver_connection
    if driver is None or driver.autocommit is not False:
        raise ValueError("The recorder requires a real PostgreSQL transaction")
    return driver


def run_maintenance_session[T](
    files: MaintenanceFiles,
    identity_digest: str,
    *,
    resource: ResourceIdentity,
    root: RootIdentity,
    observe_start: Callable[[], StartupEvidence],
    open_recorder: Callable[[], AbstractContextManager[Connection]],
    run: Callable[[ActiveSession], T],
    verify_drained: Callable[[ActiveSession], bool],
) -> SessionCompletion[T]:
    """Run one command group, leaving incomplete sessions for operator recovery."""
    if root.pid != os.getpid() or files.expected.incarnation != resource.incarnation:
        raise ValueError("Observed root process and lifecycle resource must match this command")
    with files.lock("lifecycle", identity_digest):
        verify_windows_root(root)
        evidence = observe_start()
        gate = evidence.gate
        if (
            gate.resource != resource
            or gate.state != "OPEN"
            or gate.to_release_hash is None
            or gate.runtime_session.state not in {"NONE", "CLEAN"}
        ):
            raise ValueError("Startup requires verified evidence for this OPEN resource")
        nonce = str(uuid4())
        with open_recorder() as recorder:
            driver = _recorder_driver(recorder)
            begin_hash = None
            try:
                with recorder.begin():
                    recorder.execute(text("SET LOCAL synchronous_commit = on"))
                    begin_hash = record_session_begin(
                        recorder,
                        identity=resource,
                        expected_epoch=gate.epoch,
                        previous_evidence=evidence.predecessor_hash,
                        nonce=nonce,
                        root=root,
                    )
            except (Exception, KeyboardInterrupt) as error:
                if (
                    isinstance(error, KeyboardInterrupt)
                    or begin_hash is not None
                    or (isinstance(error, DBAPIError) and error.connection_invalidated)
                ):
                    raise SessionOutcomeUnknown("BEGIN", nonce) from error
                raise
            if begin_hash is None:
                raise SessionOutcomeUnknown("BEGIN", nonce)

            session = ActiveSession(
                resource, root, nonce, gate.epoch, gate.to_release_hash, begin_hash
            )
            value = run(session)
            if verify_drained(session) is not True or not windows_processes_ended(root.workers):
                raise ValueError("Writer drain and business completion could not be verified")

            try:
                if _recorder_driver(recorder) is not driver:
                    raise ValueError("Original recorder backend is unavailable")
            except Exception as error:
                raise SessionOutcomeUnknown("END", nonce) from error

            end_hash = None
            try:
                with recorder.begin():
                    recorder.execute(text("SET LOCAL synchronous_commit = on"))
                    end_hash = record_session_end(
                        recorder,
                        identity=resource,
                        start_epoch=session.epoch,
                        nonce=session.nonce,
                        root=session.root,
                    )
            except (Exception, KeyboardInterrupt) as error:
                if (
                    isinstance(error, KeyboardInterrupt)
                    or end_hash is not None
                    or (isinstance(error, DBAPIError) and error.connection_invalidated)
                ):
                    raise SessionOutcomeUnknown("END", nonce) from error
                raise
            if end_hash is None:
                raise SessionOutcomeUnknown("END", nonce)
            return SessionCompletion(value, session, end_hash)
