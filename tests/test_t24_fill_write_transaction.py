"""Pure writer-factory checks for the Fill delivery adapter."""

from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import Mock

import pytest

from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.fill_delivery.infrastructure import FillDeliveryStore, identity

NOW = datetime(2026, 11, 30, tzinfo=UTC)
EVENT_ID = "00000000-0000-4000-8000-000000000001"
BINDING: dict[str, Any] = {
    "delivery_id": "delivery",
    "event_id": "event",
    "source": {"execution_ref": {"object_id": "fill", "version": "1"}},
    "command": {},
    "intake_key": "fill-delivery:delivery",
    "policy": {
        "max_attempts": 3,
        "elapsed_seconds": 60,
        "lease_seconds": 10,
        "backoff_seconds": 0,
    },
}


def _store(
    engine: Mock,
    accounting: Mock,
    fills: Mock,
    write_transaction: Mock | None = None,
) -> FillDeliveryStore:
    runtime = Mock(environment="TEST", engine=engine)
    runtime.definitions = {"portfolio.accounting@1"}
    runtime.capabilities = {"portfolio.accounting": accounting}
    return FillDeliveryStore(
        engine,
        "TEST",
        fills,
        accounting,
        runtime,
        write_transaction=write_transaction,
    )


def _writer(connection: Mock, engine: Mock) -> Mock:
    connection.engine = engine
    connection.in_transaction.return_value = True
    connection.connection.driver_connection.autocommit = False
    return Mock(return_value=nullcontext(connection))


def test_intake_uses_the_injected_write_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine, fills, accounting = Mock(), Mock(), Mock(), Mock()
    connection.scalar.return_value = None
    writer = _writer(connection, engine)
    store = _store(engine, accounting, fills, writer)
    lock = Mock()
    monkeypatch.setattr(store, "_lock", lock)
    fills.read_event.return_value = BINDING["source"]
    accounting.delivery_command.return_value = {}

    assert store.intake(EVENT_ID, ExecutionPolicy(**BINDING["policy"]), NOW) == identity(EVENT_ID)
    writer.assert_called_once_with()
    engine.begin.assert_not_called()
    lock.assert_called_once_with(connection, identity(EVENT_ID))
    fills.read_event.assert_called_once_with(connection, EVENT_ID)


def test_ack_uses_the_injected_write_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine, fills, accounting = Mock(), Mock(), Mock(), Mock()
    writer = _writer(connection, engine)
    store = _store(engine, accounting, fills, writer)
    lock, source, write_ack = Mock(), Mock(), Mock()
    monkeypatch.setattr(store, "_lock", lock)
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_source", source)
    monkeypatch.setattr(store, "_write_ack", write_ack)
    accounting.reconcile_fill.return_value = {"receipt": "exact"}

    assert store._ack("delivery", NOW) is True
    writer.assert_called_once_with()
    engine.begin.assert_not_called()
    lock.assert_called_once_with(connection, "delivery")
    source.assert_called_once_with(connection, BINDING)
    write_ack.assert_called_once_with(connection, BINDING, {"receipt": "exact"}, NOW)


def test_reconcile_hold_uses_the_injected_write_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine, fills, accounting = Mock(), Mock(), Mock(), Mock()
    writer = _writer(connection, engine)
    store = _store(engine, accounting, fills, writer)
    lock = Mock()
    reconcile = Mock(return_value="PENDING")
    monkeypatch.setattr(store, "_lock", lock)
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_reconcile_hold_in", reconcile)

    assert store._reconcile_hold("delivery", NOW, acknowledge=True) == "PENDING"
    writer.assert_called_once_with()
    engine.begin.assert_not_called()
    lock.assert_called_once_with(connection, "delivery")
    reconcile.assert_called_once_with(connection, BINDING, NOW, acknowledge=True)


def test_publish_or_hold_uses_the_injected_write_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine, fills, accounting = Mock(), Mock(), Mock(), Mock()
    writer = _writer(connection, engine)
    store = _store(engine, accounting, fills, writer)
    lock, reconcile = Mock(), Mock()
    monkeypatch.setattr(store, "_lock", lock)
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_hold", Mock(return_value={"disposition": "HOLD_UNKNOWN"}))
    monkeypatch.setattr(store, "_ack_record", Mock(return_value=None))
    monkeypatch.setattr(store, "_reconcile_hold_in", reconcile)

    assert store._publish_or_hold(Mock(), NOW, "delivery") is False
    writer.assert_called_once_with()
    engine.begin.assert_not_called()
    lock.assert_called_once_with(connection, "delivery")
    reconcile.assert_called_once_with(connection, BINDING, NOW, acknowledge=False)
    cast(Mock, store.runtime).publish_in.assert_not_called()


def test_initial_advance_uses_the_injected_write_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine, fills, accounting = Mock(), Mock(), Mock(), Mock()
    writer = _writer(connection, engine)
    store = _store(engine, accounting, fills, writer)
    lock, prepare = Mock(), Mock(return_value=(None, False))
    monkeypatch.setattr(store, "_lock", lock)
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_holds_enabled", Mock(return_value=True))
    monkeypatch.setattr(store, "_prepare_guarded_run", prepare)
    monkeypatch.setattr(store, "status", Mock(return_value={"state": "PENDING"}))

    assert store.advance("delivery", NOW) == {"state": "PENDING"}
    writer.assert_called_once_with()
    engine.begin.assert_not_called()
    lock.assert_called_once_with(connection, "delivery")
    prepare.assert_called_once_with(connection, BINDING, NOW)


def test_status_keeps_the_read_transaction_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine, fills, accounting = Mock(), Mock(), Mock(), Mock()
    engine.begin.return_value = nullcontext(connection)
    writer = Mock()
    store = _store(engine, accounting, fills, writer)
    source = Mock()
    monkeypatch.setattr(store, "_lock", Mock())
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_holds_enabled", Mock(return_value=False))
    monkeypatch.setattr(store, "_ack_record", Mock(return_value=None))
    monkeypatch.setattr(store, "_source", source)

    assert store.status("delivery")["state"] == "PENDING"
    writer.assert_not_called()
    engine.begin.assert_called_once_with()
    source.assert_called_once_with(connection, BINDING)


def test_default_store_keeps_legacy_engine_begin_for_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine, fills, accounting = Mock(), Mock(), Mock(), Mock()
    engine.begin.return_value = nullcontext(connection)
    store = _store(engine, accounting, fills)
    reconcile = Mock(return_value="PENDING")
    monkeypatch.setattr(store, "_lock", Mock())
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_reconcile_hold_in", reconcile)

    assert store._reconcile_hold("delivery", NOW, acknowledge=False) == "PENDING"
    engine.begin.assert_called_once_with()
    reconcile.assert_called_once_with(connection, BINDING, NOW, acknowledge=False)


def test_fill_intake_refuses_a_writer_from_another_engine() -> None:
    engine, connection, fills = Mock(), Mock(), Mock()
    writer = _writer(connection, Mock())
    store = _store(engine, Mock(), fills, writer)

    with pytest.raises(ValueError, match="exact active runtime transaction"):
        store.intake(EVENT_ID, ExecutionPolicy(**BINDING["policy"]), NOW)

    connection.execute.assert_not_called()
    fills.read_event.assert_not_called()
    engine.begin.assert_not_called()
