"""Pure coordinator sequencing checks with a simulated recorder and lock."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Connection
from sqlalchemy.pool import NullPool

from tests.test_t18p_contracts import HASH, NONCE, OTHER, gate, resource, root
from trading_system.platform import maintenance_lifecycle as lifecycle
from trading_system.platform.maintenance_contracts import GateSnapshot, RuntimeSession
from trading_system.platform.maintenance_io import MaintenanceFiles


class Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.log: list[str] = []
        self.commit_failure: int | None = None
        self.interrupt_commit = False
        self.transactions = 0
        self.driver = SimpleNamespace(autocommit=False)
        self.recorder = Mock(
            spec=Connection,
            dialect=SimpleNamespace(name="postgresql"),
            engine=SimpleNamespace(pool=Mock(spec=NullPool)),
            closed=False,
            invalidated=False,
            connection=SimpleNamespace(driver_connection=self.driver),
        )
        self.recorder.in_transaction.return_value = False
        self.recorder.begin.side_effect = self.transaction
        self.recorder.execute.side_effect = self.execute_sql
        self.files = Mock(spec=MaintenanceFiles, expected=SimpleNamespace(incarnation=NONCE))
        self.files.lock.side_effect = self.lock
        self.begin = Mock(side_effect=self.record_begin)
        self.end = Mock(side_effect=self.record_end)
        monkeypatch.setattr(lifecycle, "record_session_begin", self.begin)
        monkeypatch.setattr(lifecycle, "record_session_end", self.end)
        self.verify_root = Mock()
        self.workers_ended = Mock(return_value=True)
        monkeypatch.setattr(lifecycle, "verify_windows_root", self.verify_root)
        monkeypatch.setattr(lifecycle, "windows_processes_ended", self.workers_ended)
        self.snapshot = GateSnapshot.model_validate(
            {
                **gate().model_dump(),
                "runtime_session": RuntimeSession(
                    nonce=None,
                    root_process_identity=None,
                    backend_identity=None,
                    start_epoch=None,
                    state="NONE",
                    outcome=None,
                    verification_hash=None,
                ),
            }
        )
        self.root = root().model_copy(update={"pid": os.getpid()})
        self.drain_verified = True
        self.body_failure = False
        self.replace_driver = False

    @contextmanager
    def lock(self, kind: str, digest: str) -> Iterator[None]:
        assert (kind, digest) == ("lifecycle", HASH)
        self.log.append("lock")
        try:
            yield
        finally:
            self.log.append("unlock")

    def observe(self) -> lifecycle.StartupEvidence:
        assert self.log[-1] == "lock"
        self.log.append("observe")
        return lifecycle.StartupEvidence(self.snapshot, HASH)

    @contextmanager
    def connect(self) -> Iterator[Connection]:
        self.log.append("connect")
        try:
            yield self.recorder
        finally:
            self.log.append("close")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.transactions += 1
        number = self.transactions
        self.log.append(f"transaction {number}")
        yield
        if self.commit_failure == number:
            if self.interrupt_commit:
                raise KeyboardInterrupt
            raise RuntimeError("Commit reply lost")
        self.log.append(f"commit {number}")

    def execute_sql(self, statement: object) -> None:
        assert str(statement) == "SET LOCAL synchronous_commit = on"
        assert self.log[-1] == f"transaction {self.transactions}"
        self.log.append("enable synchronous commit")

    def record_begin(self, connection: Connection, **identities: object) -> str:
        assert connection is self.recorder
        assert identities["identity"] == resource()
        assert identities["root"] == self.root
        assert identities["expected_epoch"] == self.snapshot.epoch
        assert identities["previous_evidence"] == HASH
        self.log.append("begin")
        return "b" * 64

    def record_end(self, connection: Connection, **identities: object) -> str:
        assert connection is self.recorder
        assert identities["nonce"] == self.begin.call_args.kwargs["nonce"]
        assert identities["start_epoch"] == self.snapshot.epoch
        assert identities["root"] == self.root
        self.log.append("end")
        return "c" * 64

    def run(self, session: lifecycle.ActiveSession) -> int:
        assert self.log[-1] == "commit 1"
        assert session.begin_event_hash == "b" * 64
        self.log.append("run")
        if self.body_failure:
            raise ValueError("Application result unknown")
        return 23

    def drain(self, session: lifecycle.ActiveSession) -> bool:
        assert session.nonce == self.begin.call_args.kwargs["nonce"]
        self.log.append("drain")
        if self.replace_driver:
            self.recorder.connection.driver_connection = SimpleNamespace(autocommit=False)
        return self.drain_verified

    def execute(self) -> lifecycle.SessionCompletion[int]:
        return lifecycle.run_maintenance_session(
            self.files,
            HASH,
            resource=resource(),
            root=self.root,
            observe_start=self.observe,
            open_recorder=self.connect,
            run=self.run,
            verify_drained=self.drain,
        )


def test_acknowledged_begin_and_end_are_inside_lifecycle_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch)
    outcome = h.execute()
    assert outcome.value == 23
    assert outcome.end_event_hash == "c" * 64
    assert h.log == [
        "lock",
        "observe",
        "connect",
        "transaction 1",
        "enable synchronous commit",
        "begin",
        "commit 1",
        "run",
        "drain",
        "transaction 2",
        "enable synchronous commit",
        "end",
        "commit 2",
        "close",
        "unlock",
    ]


def test_active_previous_session_is_refused_before_recorder_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch)
    h.snapshot = gate()
    with pytest.raises(ValueError, match="Startup requires"):
        h.execute()
    assert h.log == ["lock", "observe", "unlock"]


@pytest.mark.parametrize("failure", ["run", "drain"])
def test_unproved_completion_never_records_end(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    h = Harness(monkeypatch)
    h.body_failure = failure == "run"
    h.drain_verified = False
    with pytest.raises(ValueError, match="unknown|verified"):
        h.execute()
    h.end.assert_not_called()
    assert h.log[-2:] == ["close", "unlock"]


@pytest.mark.parametrize(("position", "phase"), [(1, "BEGIN"), (2, "END")])
@pytest.mark.parametrize("interrupt", [False, True])
def test_missing_commit_response_stops_without_repeating(
    monkeypatch: pytest.MonkeyPatch, position: int, phase: str, interrupt: bool
) -> None:
    h = Harness(monkeypatch)
    h.commit_failure = position
    h.interrupt_commit = interrupt
    with pytest.raises(lifecycle.SessionOutcomeUnknown) as failure:
        h.execute()
    assert (failure.value.phase, failure.value.nonce) == (
        phase,
        h.begin.call_args.kwargs["nonce"],
    )
    assert h.transactions == position
    assert ("run" in h.log) == (phase == "END")
    assert h.log[-2:] == ["close", "unlock"]


def test_replaced_backend_cannot_record_end(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch)
    h.replace_driver = True
    with pytest.raises(lifecycle.SessionOutcomeUnknown, match="END"):
        h.execute()
    h.end.assert_not_called()
    assert h.transactions == 1


def test_mismatched_local_resource_never_takes_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch)
    h.files.expected.incarnation = OTHER
    with pytest.raises(ValueError, match="lifecycle resource must match"):
        h.execute()
    assert not h.log


def test_pooled_recorder_attempt_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch)
    h.recorder.engine.pool = object()
    with pytest.raises(ValueError, match="using NullPool"):
        h.execute()
    h.begin.assert_not_called()
    assert h.log[-2:] == ["close", "unlock"]


def test_registered_writer_still_running_prevents_end(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch)
    h.workers_ended.return_value = False
    with pytest.raises(ValueError, match="drain"):
        h.execute()
    h.verify_root.assert_called_once_with(h.root)
    h.end.assert_not_called()
