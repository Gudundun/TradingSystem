"""Pure transaction-boundary checks for the synthetic Hold adapter."""

import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from trading_system.portfolio.application import CorporateActionBlocked
from trading_system.workflow.fill_delivery.infrastructure import FillDeliveryStore

NOW = datetime(2026, 11, 30, tzinfo=UTC)
BINDING = {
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


@pytest.mark.parametrize("late_hold", [False, True])
def test_publication_stops_without_acknowledging_an_incomplete_run(
    monkeypatch: pytest.MonkeyPatch,
    late_hold: bool,
) -> None:
    connection = Mock()
    engine = Mock()
    engine.begin.return_value = nullcontext(connection)
    runtime = Mock(environment="TEST", engine=engine)
    accounting = Mock()
    runtime.definitions = {"portfolio.accounting@1"}
    runtime.capabilities = {"portfolio.accounting": accounting}
    store = FillDeliveryStore(engine, "TEST", Mock(), accounting, runtime)
    monkeypatch.setattr(store, "_lock", Mock())
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    hold = {"disposition": "HOLD_UNKNOWN"} if late_hold else None
    monkeypatch.setattr(store, "_hold", Mock(return_value=hold))
    monkeypatch.setattr(store, "_ack_record", Mock(return_value=None))
    persist = Mock(return_value="RECEIPT_VERIFIED")
    monkeypatch.setattr(store, "_reconcile_hold_in", persist)
    claim = Mock()
    rejection = CorporateActionBlocked("EVENT", "BOOK_FILL")
    runtime.publish_in.side_effect = rejection

    assert store._publish_or_hold(claim, NOW, "delivery") is False
    engine.begin.assert_called_once()
    if late_hold:
        runtime.publish_in.assert_not_called()
        persist.assert_called_once_with(connection, BINDING, NOW, acknowledge=False)
    else:
        runtime.publish_in.assert_called_once_with(connection, claim, NOW)
        persist.assert_called_once_with(
            connection, BINDING, NOW, (claim, rejection), acknowledge=False
        )
    runtime.complete.assert_not_called()


@pytest.mark.parametrize(
    ("receipt", "readable", "expected"),
    [
        ({"original": "receipt"}, True, "ACKED"),
        (None, True, "PENDING"),
        (None, False, "HELD"),
    ],
)
def test_uncertain_original_receipt_is_persisted_before_admission(
    monkeypatch: pytest.MonkeyPatch, receipt: dict[str, str] | None, readable: bool, expected: str
) -> None:
    engine = Mock()
    runtime = Mock(environment="TEST", engine=engine)
    accounting = Mock()
    runtime.definitions = {"portfolio.accounting@1"}
    runtime.capabilities = {"portfolio.accounting": accounting}
    store = FillDeliveryStore(engine, "TEST", Mock(), accounting, runtime)
    monkeypatch.setattr(store, "_hold", Mock(return_value=None))
    monkeypatch.setattr(store, "_ack_record", Mock(return_value=None))
    monkeypatch.setattr(store, "_source", Mock())
    ack = Mock()
    monkeypatch.setattr(store, "_write_ack", ack)
    connection = Mock()
    connection.begin_nested.return_value = nullcontext(SimpleNamespace())
    accounting.reconcile_fill.return_value = receipt
    if not readable:
        accounting.reconcile_fill.side_effect = ValueError("receipt integrity unknown")

    assert store._reconcile_hold_in(connection, BINDING, NOW, acknowledge=True) == expected
    accounting.fence_fill_receipt.assert_called_once_with(connection, BINDING["command"])
    if expected == "HELD":
        hold = json.loads(connection.execute.call_args.args[1]["content"])
        assert hold["disposition"] == "HOLD_UNKNOWN"
        assert hold["attempt_id"] is None
        ack.assert_not_called()
    else:
        connection.execute.assert_not_called()
        assert ack.called == (expected == "ACKED")


def test_held_status_keeps_history_when_ack_source_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine = Mock(), Mock()
    engine.begin.return_value = nullcontext(connection)
    connection.begin_nested.return_value = nullcontext()
    accounting = Mock()
    runtime = Mock(environment="TEST", engine=engine)
    runtime.definitions = {"portfolio.accounting@1"}
    runtime.capabilities = {"portfolio.accounting": accounting}
    store = FillDeliveryStore(engine, "TEST", Mock(), accounting, runtime)
    hold = {"disposition": "HOLD_UNKNOWN"}
    monkeypatch.setattr(store, "_lock", Mock())
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_hold", Mock(return_value=hold))
    monkeypatch.setattr(store, "_ack_record", Mock(return_value={"content": {}}))
    monkeypatch.setattr(store, "_source", Mock(side_effect=FileNotFoundError))
    accounting.review_held_fill.side_effect = FileNotFoundError

    status = store.status("delivery")
    assert status["state"] == "HELD"
    assert status["receipt"] is None
    assert status["hold"] == hold
    assert status["current_company_action"] == "UNKNOWN"
    connection.execute.assert_not_called()


@pytest.mark.parametrize("already_held", [False, True])
def test_original_receipt_preflight_defers_ack_until_existing_run_is_complete(
    monkeypatch: pytest.MonkeyPatch,
    already_held: bool,
) -> None:
    connection, engine = Mock(), Mock()
    engine.begin.return_value = nullcontext(connection)
    accounting = Mock()
    runtime = Mock(environment="TEST", engine=engine)
    runtime.definitions = {"portfolio.accounting@1"}
    runtime.capabilities = {"portfolio.accounting": accounting}
    runtime.admit_operation.return_value = "existing"
    runtime.recover.side_effect = RuntimeError("response lost before technical completion")
    run_in_db: str | None = None

    def published_by_other_worker(*_: object) -> None:
        nonlocal run_in_db
        run_in_db = "existing"

    runtime.lock_intake.side_effect = published_by_other_worker
    connection.scalar.side_effect = lambda *_: run_in_db
    store = FillDeliveryStore(engine, "TEST", Mock(), accounting, runtime)
    monkeypatch.setattr(store, "_lock", Mock())
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_holds_enabled", Mock(return_value=True))
    previous_hold = {"disposition": "HOLD_UNKNOWN"} if already_held else None
    monkeypatch.setattr(store, "_hold", Mock(return_value=previous_hold))
    monkeypatch.setattr(store, "_ack_record", Mock(return_value=None))
    reconcile = Mock(return_value="RECEIPT_VERIFIED")
    monkeypatch.setattr(store, "_reconcile_hold_in", reconcile)

    with pytest.raises(RuntimeError, match="response lost"):
        store.advance("delivery", NOW)
    reconcile.assert_called_once_with(
        connection, BINDING, NOW, acknowledge=False, alternate_to_run="existing"
    )
    assert runtime.admit_operation.call_args.kwargs["transaction"] is connection
    runtime.recover.assert_called_once_with(NOW, run_id="existing")

    runtime.reset_mock(side_effect=True)
    runtime.claim.return_value = None
    runtime.status.return_value = {"state": "SUCCEEDED"}
    reconcile.reset_mock()
    reconcile.side_effect = ["RECEIPT_VERIFIED", "ACKED"]
    monkeypatch.setattr(store, "status", Mock(return_value={"state": "ACKED"}))
    assert store.advance("delivery", NOW)["state"] == "ACKED"
    assert runtime.claim.called == (not already_held)
    assert [entry.kwargs for entry in reconcile.call_args_list] == [
        {"acknowledge": False, "alternate_to_run": "existing"},
        {"acknowledge": True},
    ]


def test_a_verified_manual_receipt_settles_a_held_delivery_without_reclaim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, engine = Mock(), Mock()
    engine.begin.return_value = nullcontext(connection)
    connection.begin_nested.return_value = nullcontext()
    connection.scalar.return_value = "technical-run"
    accounting = Mock()
    runtime = Mock(environment="TEST", engine=engine)
    runtime.definitions = {"portfolio.accounting@1"}
    runtime.capabilities = {"portfolio.accounting": accounting}
    store = FillDeliveryStore(engine, "TEST", Mock(), accounting, runtime)
    receipt = {"workflow_run_id": "manual-run", "completion_id": "manual-completion"}
    accounting.reconcile_fill.return_value = receipt
    monkeypatch.setattr(store, "_lock", Mock())
    monkeypatch.setattr(store, "_load", Mock(return_value=BINDING))
    monkeypatch.setattr(store, "_holds_enabled", Mock(return_value=True))
    monkeypatch.setattr(store, "_hold", Mock(return_value={"disposition": "HOLD_UNKNOWN"}))
    monkeypatch.setattr(store, "_ack_record", Mock(return_value=None))
    monkeypatch.setattr(store, "_source", Mock())
    ack = Mock()
    monkeypatch.setattr(store, "_write_ack", ack)
    monkeypatch.setattr(store, "status", Mock(return_value={"state": "ACKED"}))

    assert store.advance("delivery", NOW)["state"] == "ACKED"
    runtime.lock_intake.assert_called_once_with(connection, BINDING["intake_key"])
    ack.assert_called_once_with(connection, BINDING, receipt, NOW)
    runtime.admit_operation.assert_not_called()
    runtime.recover.assert_not_called()
    runtime.claim.assert_not_called()
    runtime.publish_in.assert_not_called()
    runtime.complete.assert_not_called()
