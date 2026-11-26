"""Recovery scope is explicit when Main drives just one scheduled run."""

from datetime import UTC, datetime
from threading import Event
from unittest.mock import create_autospec

from trading_system.workflow.application import Runtime, RuntimeStore


def test_tick_can_recover_only_its_target_before_claim() -> None:
    store = create_autospec(RuntimeStore, instance=True)
    store.claim.return_value = None
    now = datetime(2026, 11, 26, tzinfo=UTC)
    assert Runtime(store).tick("scheduled-parent", now, Event(), targeted_recovery=True) is None
    assert [call[0] for call in store.mock_calls] == ["recover", "claim"]
    store.recover.assert_called_once_with(now, run_id="scheduled-parent")
    store.claim.assert_called_once_with("scheduled-parent", now)


def test_default_tick_preserves_existing_recovery_scope() -> None:
    store = create_autospec(RuntimeStore, instance=True)
    now = datetime(2026, 11, 26, tzinfo=UTC)
    stop = Event()
    stop.set()
    assert Runtime(store).tick("ordinary-run", now, stop) is None
    store.recover.assert_called_once_with(now)
    store.claim.assert_not_called()
