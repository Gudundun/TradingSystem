from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock

import pytest

from tests.test_t18p_contracts import HASH, gate
from trading_system.platform import maintenance_close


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
