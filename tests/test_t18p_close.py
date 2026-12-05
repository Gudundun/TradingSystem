from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import cast
from unittest.mock import Mock

import pytest
from sqlalchemy import Connection, Engine

from tests.test_t18p_contracts import HASH, gate
from trading_system.platform import maintenance_close
from trading_system.platform.maintenance_contracts import GateSnapshot
from trading_system.platform.maintenance_io import MaintenanceFiles


class _CollectionTransaction:
    def __init__(self, trace: list[str]) -> None:
        self.trace = trace
        self.is_active = True


class _CollectionConnection:
    def __init__(
        self,
        trace: list[str],
        transaction: _CollectionTransaction,
        *,
        stats_failure_on: int | None = None,
    ) -> None:
        self.trace = trace
        self.transaction = transaction
        self.stats_failure_on = stats_failure_on
        self.stats_calls = 0
        self.barrier_transaction: str | None = "9/1"

    def execute(self, statement: object, parameters: object | None = None) -> None:
        sql = str(statement)
        if "pg_stat_clear_snapshot" in sql:
            self.stats_calls += 1
            self.trace.append("stats clear")
            if self.stats_calls == self.stats_failure_on:
                raise RuntimeError("stats snapshot reset failed")
            return
        if "SET TRANSACTION READ ONLY" in sql:
            self.trace.append("read only")
            return
        raise AssertionError(f"unexpected execute: {sql}")

    def scalar(self, statement: object, parameters: object | None = None) -> str | None:
        sql = str(statement)
        if "pg_locks" in sql and "virtualtransaction" in sql:
            assert "mode = 'ExclusiveLock'" in sql and "transaction_read_only" in sql
            self.trace.append("barrier transaction")
            return self.barrier_transaction
        raise AssertionError(f"unexpected scalar: {statement}")

    def commit(self) -> None:
        self.trace.append("commit")
        self.transaction.is_active = False

    @contextmanager
    def begin(self) -> Iterator[_CollectionTransaction]:
        self.trace.append("transaction begin")
        try:
            yield self.transaction
        except BaseException:
            self.trace.append("transaction rollback")
            self.transaction.is_active = False
            raise
        else:
            self.trace.append("transaction end")


class _CollectionEngine:
    def __init__(self, trace: list[str], connection: _CollectionConnection) -> None:
        self.trace = trace
        self.connection = connection

    @contextmanager
    def connect(self) -> Iterator[_CollectionConnection]:
        self.trace.append("connect")
        try:
            yield self.connection
        finally:
            self.trace.append("disconnect")


class _FileExpectation:
    def __init__(self, incarnation: str) -> None:
        self.incarnation = incarnation


class _CollectionFiles:
    def __init__(self, incarnation: str, trace: list[str]) -> None:
        self.expected = _FileExpectation(incarnation)
        self.trace = trace

    @contextmanager
    def lock(self, kind: str, digest: str) -> Iterator[None]:
        assert digest == HASH
        self.trace.append(f"{kind} lock")
        try:
            yield
        finally:
            self.trace.append(f"{kind} unlock")


def _collection_environment(
    monkeypatch: pytest.MonkeyPatch,
    closed: GateSnapshot,
    *,
    snapshots: list[GateSnapshot],
    drained: tuple[bool, ...],
    stats_failure_on: int | None = None,
) -> tuple[Engine, MaintenanceFiles, Connection, list[str]]:
    trace: list[str] = []
    transaction = _CollectionTransaction(trace)
    connection = _CollectionConnection(trace, transaction, stats_failure_on=stats_failure_on)
    engine = _CollectionEngine(trace, connection)
    files = _CollectionFiles(closed.resource.incarnation, trace)
    gate_reads = iter(snapshots)
    drain_results = iter(drained)

    def read_operator(_: object, __: object) -> GateSnapshot:
        trace.append("gate read")
        return next(gate_reads)

    def lock_barrier(_: object, __: str) -> None:
        trace.append("db barrier")

    def verify_cas(_: object) -> None:
        trace.append("cas verify")

    def processes_ended(_: object) -> bool:
        trace.append("processes")
        return True

    def database_drained(*_: object, **__: object) -> bool:
        trace.append("database drain")
        return next(drain_results)

    monkeypatch.setattr(maintenance_close, "_read_operator", read_operator)
    monkeypatch.setattr(maintenance_close, "_lock_database_barrier", lock_barrier)
    monkeypatch.setattr(maintenance_close, "verify_maintenance_cas", verify_cas)
    monkeypatch.setattr(maintenance_close, "windows_processes_ended", processes_ended)
    monkeypatch.setattr(maintenance_close, "_database_drained", database_drained)
    return cast(Engine, engine), cast(MaintenanceFiles, files), cast(Connection, connection), trace


@pytest.mark.parametrize("drained", [True, False])
def test_close_commits_while_both_drain_barriers_are_held(
    monkeypatch: pytest.MonkeyPatch, drained: bool
) -> None:
    closing = gate().model_copy(update={"state": "CLOSING"})
    closed = closing.model_copy(update={"state": "CLOSED", "epoch": closing.epoch + 1})
    trace: list[str] = []
    files = Mock()
    files.expected.incarnation = closing.resource.incarnation
    engine = Mock()
    connection = Mock()

    @contextmanager
    def lock(kind: str, digest: str) -> Iterator[None]:
        assert digest == HASH
        trace.append(kind)
        try:
            yield
        finally:
            trace.append(f"release {kind}")

    @contextmanager
    def begin() -> Iterator[Mock]:
        trace.append("transaction")
        yield connection

    def claim_barrier(statement: object, *_: object) -> bool:
        if "pg_locks" in str(statement):
            return False
        trace.append("db barrier")
        return True

    files.lock.side_effect = lock
    engine.begin.side_effect = begin
    connection.scalar.side_effect = claim_barrier
    connection.commit.side_effect = lambda: trace.append("commit")
    monkeypatch.setattr(maintenance_close, "_read_operator", Mock(return_value=closing))
    monkeypatch.setattr(maintenance_close, "verify_maintenance_cas", Mock())
    monkeypatch.setattr(maintenance_close, "windows_processes_ended", Mock(return_value=True))
    monkeypatch.setattr(maintenance_close, "_database_drained", Mock(return_value=drained))
    advance = Mock(return_value=closed)
    monkeypatch.setattr(maintenance_close, "_advance_close", advance)

    if not drained:
        with pytest.raises(ValueError, match="not drained"):
            maintenance_close.finish_maintenance_close(engine, files, HASH, closing)
        advance.assert_not_called()
        connection.commit.assert_not_called()
        assert trace == [
            "operator",
            "lifecycle",
            "transaction",
            "db barrier",
            "cas",
            "release cas",
            "release lifecycle",
            "release operator",
        ]
        return

    assert maintenance_close.finish_maintenance_close(engine, files, HASH, closing) == closed
    advance.assert_called_once_with(connection, closing, "CLOSED")
    assert trace == [
        "operator",
        "lifecycle",
        "transaction",
        "db barrier",
        "cas",
        "commit",
        "release cas",
        "release lifecycle",
        "release operator",
    ]


def test_close_rechecks_snapshot_under_row_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = gate()
    connection = Mock()
    monkeypatch.setattr(
        maintenance_close, "read_gate", Mock(return_value=expected.model_copy(update={"epoch": 9}))
    )
    with pytest.raises(ValueError, match="changed before close"):
        maintenance_close._advance_close(connection, expected, "CLOSING")
    connection.execute.assert_called_once()
    assert str(connection.execute.call_args.args[0]).endswith("FOR UPDATE")


def test_login_shutdown_is_scoped_to_the_exact_closing_epoch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closing = gate().model_copy(update={"state": "CLOSING"})
    files, engine, connection = Mock(), Mock(), Mock()
    files.expected.incarnation = closing.resource.incarnation
    files.lock.return_value = nullcontext()
    engine.begin.return_value = nullcontext(connection)
    connection.scalar.return_value = True
    observe = Mock(return_value=closing)
    monkeypatch.setattr(maintenance_close, "_read_operator", observe)

    maintenance_close.disable_maintenance_writers(engine, files, HASH, closing)
    assert connection.scalar.call_args.args[1] == {
        "resource": closing.resource.incarnation,
        "epoch": closing.epoch,
        "operation": closing.operation_id,
    }
    connection.reset_mock()
    observe.return_value = closing.model_copy(update={"epoch": closing.epoch + 1})
    with pytest.raises(ValueError, match="observation changed"):
        maintenance_close.disable_maintenance_writers(engine, files, HASH, closing)
    connection.scalar.assert_not_called()


@pytest.mark.parametrize("drain_proven", [True, False])
def test_closed_source_preflight_only_observes_the_drain(
    monkeypatch: pytest.MonkeyPatch,
    drain_proven: bool,
) -> None:
    closed = gate().model_copy(update={"state": "CLOSED"})
    files, engine, connection = Mock(), Mock(), Mock()
    files.expected.incarnation = closed.resource.incarnation
    files.lock.side_effect = lambda *_: nullcontext()
    engine.connect.return_value = nullcontext(connection)
    connection.begin.return_value = nullcontext()
    connection.scalar.side_effect = [False, True]
    observe = Mock(return_value=closed)
    monkeypatch.setattr(maintenance_close, "_read_operator", observe)
    monkeypatch.setattr(maintenance_close, "verify_maintenance_cas", Mock())
    monkeypatch.setattr(maintenance_close, "windows_processes_ended", Mock(return_value=True))
    monkeypatch.setattr(maintenance_close, "_database_drained", Mock(return_value=drain_proven))
    transition = Mock()
    monkeypatch.setattr(maintenance_close, "_advance_close", transition)

    if drain_proven:
        assert (
            maintenance_close.verify_closed_maintenance_source(engine, files, HASH, closed)
            == closed
        )
        connection.commit.assert_called_once_with()
    else:
        with pytest.raises(ValueError, match="not drained"):
            maintenance_close.verify_closed_maintenance_source(engine, files, HASH, closed)
        connection.commit.assert_not_called()
    assert observe.call_count == 2
    assert [call.args[0] for call in files.lock.call_args_list] == ["operator", "lifecycle", "cas"]
    assert [str(call.args[0]) for call in connection.execute.call_args_list] == [
        "SET TRANSACTION READ ONLY"
    ]
    transition.assert_not_called()


def test_operator_does_not_combine_session_and_transaction_advisory_locks() -> None:
    connection = Mock()
    connection.scalar.return_value = True

    with pytest.raises(ValueError, match="already holds"):
        maintenance_close._lock_database_barrier(connection, gate().resource.incarnation)

    connection.scalar.assert_called_once()
    assert "pg_locks" in str(connection.scalar.call_args.args[0])


@pytest.mark.parametrize("gate_changed", [False, True])
def test_ready_release_preflight_rolls_back_and_releases_barriers(
    monkeypatch: pytest.MonkeyPatch, gate_changed: bool
) -> None:
    ready = gate().model_copy(update={"state": "READY_TO_RELEASE"})
    drifted = ready.model_copy(update={"epoch": ready.epoch + 1})
    files, engine, connection = Mock(), Mock(), Mock()
    files.expected.incarnation = ready.resource.incarnation
    trace: list[str] = []

    @contextmanager
    def lock(kind: str, digest: str) -> Iterator[None]:
        assert digest == HASH
        trace.append(kind)
        try:
            yield
        finally:
            trace.append(f"release {kind}")

    @contextmanager
    def begin() -> Iterator[None]:
        try:
            yield
        except ValueError:
            trace.append("rollback")
            raise

    def observe(_: object, __: object) -> object:
        if "cas" in trace:
            assert "release cas" not in trace
            return drifted if gate_changed else ready
        return ready

    files.lock.side_effect = lock
    engine.connect.return_value = nullcontext(connection)
    connection.begin.side_effect = begin
    connection.scalar.side_effect = [False, True]
    monkeypatch.setattr(maintenance_close, "_read_operator", observe)
    verify = Mock()
    drain = Mock(return_value=True)
    monkeypatch.setattr(maintenance_close, "verify_maintenance_cas", verify)
    monkeypatch.setattr(maintenance_close, "windows_processes_ended", Mock(return_value=True))
    monkeypatch.setattr(maintenance_close, "_database_drained", drain)
    prepare = Mock(side_effect=ValueError("prepare failed"))

    message = (
        "READY_TO_RELEASE maintenance observation changed" if gate_changed else "prepare failed"
    )
    with pytest.raises(ValueError, match=message):
        with maintenance_close.hold_drained_maintenance_snapshot(
            engine, files, HASH, ready
        ) as observed:
            assert observed is connection
            prepare()

    connection.commit.assert_not_called()
    assert [str(call.args[0]) for call in connection.execute.call_args_list] == [
        "SET TRANSACTION READ ONLY"
    ]
    assert verify.call_count == drain.call_count == prepare.call_count == int(not gate_changed)
    assert trace == [
        "operator",
        "lifecycle",
        "cas",
        "release cas",
        "rollback",
        "release lifecycle",
        "release operator",
    ]


@pytest.mark.parametrize("gate_changed", [False, True])
def test_verifying_preflight_rolls_back_and_releases_the_same_barriers(
    monkeypatch: pytest.MonkeyPatch, gate_changed: bool
) -> None:
    verifying = gate().model_copy(update={"state": "VERIFYING", "last_verified_hash": None})
    drifted = verifying.model_copy(update={"epoch": verifying.epoch + 1})
    files, engine, connection = Mock(), Mock(), Mock()
    files.expected.incarnation = verifying.resource.incarnation
    trace: list[str] = []

    @contextmanager
    def lock(kind: str, digest: str) -> Iterator[None]:
        assert digest == HASH
        trace.append(kind)
        try:
            yield
        finally:
            trace.append(f"release {kind}")

    @contextmanager
    def begin() -> Iterator[None]:
        try:
            yield
        except ValueError:
            trace.append("rollback")
            raise

    def observe(_: object, __: object) -> object:
        if "cas" in trace:
            assert "release cas" not in trace
            return drifted if gate_changed else verifying
        return verifying

    files.lock.side_effect = lock
    engine.connect.return_value = nullcontext(connection)
    connection.begin.side_effect = begin
    connection.scalar.side_effect = [False, True]
    monkeypatch.setattr(maintenance_close, "_read_operator", observe)
    verify = Mock()
    drain = Mock(return_value=True)
    monkeypatch.setattr(maintenance_close, "verify_maintenance_cas", verify)
    monkeypatch.setattr(maintenance_close, "windows_processes_ended", Mock(return_value=True))
    monkeypatch.setattr(maintenance_close, "_database_drained", drain)
    prepare = Mock(side_effect=ValueError("prepare failed"))

    message = "VERIFYING maintenance observation changed" if gate_changed else "prepare failed"
    with pytest.raises(ValueError, match=message):
        with maintenance_close.hold_verifying_snapshot(engine, files, HASH, verifying) as observed:
            assert observed is connection
            prepare()

    connection.commit.assert_not_called()
    assert [str(call.args[0]) for call in connection.execute.call_args_list] == [
        "SET TRANSACTION READ ONLY"
    ]
    assert verify.call_count == drain.call_count == prepare.call_count == int(not gate_changed)
    assert trace == [
        "operator",
        "lifecycle",
        "cas",
        "release cas",
        "rollback",
        "release lifecycle",
        "release operator",
    ]


def test_drained_snapshot_entry_keeps_closed_ready_only_semantics() -> None:
    expected = gate().model_copy(update={"state": "VERIFYING"})
    files = Mock()
    files.expected.incarnation = expected.resource.incarnation
    with pytest.raises(ValueError, match="approved non-open"):
        with maintenance_close.hold_drained_maintenance_snapshot(Mock(), files, HASH, expected):
            pytest.fail("VERIFYING must not enter the drained CLOSED/READY entry")


@pytest.mark.parametrize("state", ["CLOSED", "READY_TO_RELEASE"])
def test_verifying_snapshot_rejects_non_verifying_states(state: str) -> None:
    expected = gate().model_copy(update={"state": state})
    files = Mock()
    files.expected.incarnation = expected.resource.incarnation
    with pytest.raises(ValueError, match="approved non-open"):
        with maintenance_close.hold_verifying_snapshot(Mock(), files, HASH, expected):
            pytest.fail("unexpected snapshot entry")


@pytest.mark.parametrize("state", ["OPEN", "CLOSING", "MIGRATING", "VERIFYING", "READY_TO_RELEASE"])
def test_closed_collection_rejects_non_closed_state_before_locks(state: str) -> None:
    expected = gate().model_copy(update={"state": state})
    files, engine = Mock(), Mock()
    files.expected.incarnation = expected.resource.incarnation

    with pytest.raises(ValueError, match="approved CLOSED"):
        with maintenance_close.hold_closed_collection_snapshot(engine, files, HASH, expected):
            pytest.fail("unexpected collection entry")

    files.lock.assert_not_called()
    engine.connect.assert_not_called()


def test_closed_collection_rejects_a_mismatched_file_incarnation() -> None:
    expected = gate().model_copy(update={"state": "CLOSED"})
    files, engine = Mock(), Mock()
    files.expected.incarnation = "00000000-0000-0000-0000-000000000099"

    with pytest.raises(ValueError, match="approved CLOSED"):
        with maintenance_close.hold_closed_collection_snapshot(engine, files, HASH, expected):
            pytest.fail("unexpected collection entry")

    files.lock.assert_not_called()
    engine.connect.assert_not_called()


def test_closed_collection_holds_barriers_through_the_final_recheck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = gate().model_copy(update={"state": "CLOSED"})
    engine, files, connection, trace = _collection_environment(
        monkeypatch,
        closed,
        snapshots=[closed, closed, closed],
        drained=(True, True),
    )

    with maintenance_close.hold_closed_collection_snapshot(engine, files, HASH, closed) as observed:
        assert observed is connection
        trace.append("collect")

    assert trace == [
        "operator lock",
        "lifecycle lock",
        "connect",
        "transaction begin",
        "read only",
        "gate read",
        "db barrier",
        "cas lock",
        "gate read",
        "barrier transaction",
        "stats clear",
        "cas verify",
        "processes",
        "database drain",
        "collect",
        "barrier transaction",
        "stats clear",
        "gate read",
        "cas verify",
        "processes",
        "database drain",
        "commit",
        "cas unlock",
        "transaction end",
        "disconnect",
        "lifecycle unlock",
        "operator unlock",
    ]


def test_closed_collection_rejects_gate_drift_after_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = gate().model_copy(update={"state": "CLOSED"})
    drifted = closed.model_copy(update={"epoch": closed.epoch + 1})
    engine, files, connection, trace = _collection_environment(
        monkeypatch,
        closed,
        snapshots=[closed, closed, drifted],
        drained=(True, True),
    )

    with pytest.raises(ValueError, match="changed during collection"):
        with maintenance_close.hold_closed_collection_snapshot(
            engine, files, HASH, closed
        ) as observed:
            assert observed is connection
            trace.append("collect")

    assert trace.count("gate read") == 3
    assert trace.count("stats clear") == 2
    assert trace.count("database drain") == 1
    assert "commit" not in trace
    assert trace[-5:] == [
        "cas unlock",
        "transaction rollback",
        "disconnect",
        "lifecycle unlock",
        "operator unlock",
    ]


def test_closed_collection_rejects_a_backend_left_after_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = gate().model_copy(update={"state": "CLOSED"})
    engine, files, connection, trace = _collection_environment(
        monkeypatch,
        closed,
        snapshots=[closed, closed, closed],
        drained=(True, False),
    )

    with pytest.raises(ValueError, match="not drained"):
        with maintenance_close.hold_closed_collection_snapshot(
            engine, files, HASH, closed
        ) as observed:
            assert observed is connection
            trace.append("collect")

    assert trace.count("stats clear") == 2
    assert trace.count("database drain") == 2
    assert "commit" not in trace
    assert trace[-5:] == [
        "cas unlock",
        "transaction rollback",
        "disconnect",
        "lifecycle unlock",
        "operator unlock",
    ]


def test_closed_collection_propagates_a_failed_final_recheck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = gate().model_copy(update={"state": "CLOSED"})
    engine, files, connection, trace = _collection_environment(
        monkeypatch,
        closed,
        snapshots=[closed, closed],
        drained=(True,),
        stats_failure_on=2,
    )

    with pytest.raises(RuntimeError, match="stats snapshot reset failed"):
        with maintenance_close.hold_closed_collection_snapshot(
            engine, files, HASH, closed
        ) as observed:
            assert observed is connection
            trace.append("collect")

    assert trace.count("stats clear") == 2
    assert trace.count("gate read") == 2
    assert "commit" not in trace
    assert trace[-5:] == [
        "cas unlock",
        "transaction rollback",
        "disconnect",
        "lifecycle unlock",
        "operator unlock",
    ]


def test_closed_collection_propagates_a_collector_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = gate().model_copy(update={"state": "CLOSED"})
    engine, files, connection, trace = _collection_environment(
        monkeypatch,
        closed,
        snapshots=[closed, closed],
        drained=(True,),
    )

    with pytest.raises(RuntimeError, match="collector failed"):
        with maintenance_close.hold_closed_collection_snapshot(
            engine, files, HASH, closed
        ) as observed:
            assert observed is connection
            trace.append("collect")
            raise RuntimeError("collector failed")

    assert trace.count("stats clear") == 1
    assert "commit" not in trace


def test_closed_collection_rejects_a_transaction_ended_by_the_collector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = gate().model_copy(update={"state": "CLOSED"})
    engine, files, connection, trace = _collection_environment(
        monkeypatch,
        closed,
        snapshots=[closed, closed],
        drained=(True,),
    )

    with pytest.raises(ValueError, match="transaction ended"):
        with maintenance_close.hold_closed_collection_snapshot(
            engine, files, HASH, closed
        ) as observed:
            trace.append("collect")
            observed.commit()

    assert trace.count("stats clear") == 1
    assert trace.count("gate read") == 2
    assert trace[-5:] == [
        "cas unlock",
        "transaction rollback",
        "disconnect",
        "lifecycle unlock",
        "operator unlock",
    ]


@pytest.mark.parametrize(
    ("replacement", "error"),
    [("9/2", "transaction changed"), (None, "requires the exclusive database barrier")],
)
def test_closed_collection_rejects_a_replaced_or_lost_database_barrier(
    monkeypatch: pytest.MonkeyPatch, replacement: str | None, error: str
) -> None:
    closed = gate().model_copy(update={"state": "CLOSED"})
    engine, files, connection, trace = _collection_environment(
        monkeypatch, closed, snapshots=[closed, closed], drained=(True,)
    )

    with pytest.raises(ValueError, match=error):
        with maintenance_close.hold_closed_collection_snapshot(engine, files, HASH, closed):
            # The logical SQLAlchemy transaction stays active in this counterexample.
            cast(_CollectionConnection, connection).barrier_transaction = replacement

    assert trace.count("barrier transaction") == 2
    assert trace.count("database drain") == 1
    assert "commit" not in trace
