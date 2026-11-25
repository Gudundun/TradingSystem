"""The D&E consumer port proves exact published references and original member integrity."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, text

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


@pytest.mark.parametrize(
    ("publish_zone", "read_zone", "publish_offset"),
    [("UTC", "Asia/Shanghai", 0), ("Asia/Shanghai", "UTC", 8)],
)
def test_historical_snapshot_survives_session_timezone_change(
    h: Harness, publish_zone: str, read_zone: str, publish_offset: int
) -> None:
    def session_zone(connection: Any, record: Any, proxy: Any) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('TimeZone',%s,false)", (publish_zone,))
        connection.commit()

    event.listen(h.engine, "checkout", session_zone)
    try:
        _, result = h.run(h.chain())
        ref = result["snapshot_ref"]
        assert all(
            datetime.fromisoformat(member["system_available_at"]).utcoffset()
            == timedelta(hours=publish_offset)
            for member in result["snapshot"]["members"]
        )
        with h.engine.begin() as c:
            c.execute(text("SELECT set_config('TimeZone',:zone,true)"), {"zone": read_zone})
            assert c.scalar(text("SHOW TimeZone")) == read_zone
            actual = h.cap.read_snapshot(c, ref)
            assert actual["snapshot_ref"] == ref
            assert actual["snapshot"] == result["snapshot"]
    finally:
        event.remove(h.engine, "checkout", session_zone)
