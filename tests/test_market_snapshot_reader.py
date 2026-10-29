"""The D&E consumer port proves exact published references and original member integrity."""

import pytest

from tests.test_market_integration import Harness
from tests.test_market_integration import h as h
from tests.test_market_integration import market_env as market_env

pytestmark = pytest.mark.integration


def test_exact_snapshot_reader_replays_published_members(h: Harness) -> None:
    _, result = h.run(h.chain())
    ref = result["snapshot_ref"]
    with h.engine.begin() as c:
        actual = h.cap.read_snapshot(c, ref)
        assert actual["snapshot"] == result["snapshot"]
        assert actual["snapshot_ref"] == ref
        assert actual["published_at"]
        with pytest.raises(ValueError):
            h.cap.read_snapshot(c, {**ref, "version": "2"})


def test_snapshot_read_rechecks_cas_bytes(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    from trading_system.platform.cas import IntegrityError

    _, result = h.run(h.chain())
    key = result["snapshot"]["members"][0]["record_key"]
    original = h.cap.cas.read

    def unavailable(requested: str) -> bytes:
        if requested == key:
            raise IntegrityError("Injected original member corruption")
        return original(requested)

    with monkeypatch.context() as fault:
        fault.setattr(h.cap.cas, "read", unavailable)
        with h.engine.begin() as c, pytest.raises(IntegrityError, match="original member"):
            h.cap.read_snapshot(c, result["snapshot_ref"])
    with h.engine.begin() as c:
        assert h.cap.read_snapshot(c, result["snapshot_ref"])["snapshot"] == result["snapshot"]
