"""Actual publication locks and current-consumption/revocation serialization, TEST only."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from tests.test_approval_integration import Harness
from tests.test_research_integration import ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env

pytestmark = pytest.mark.integration


def test_real_table_lock_precedes_issued_timestamp(research: ResearchHarness) -> None:
    h = Harness(research)
    cmd = h.command()
    run = h.admit(cmd)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None
    entered = Event()

    def observe(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if statement == "LOCK TABLE approval.envelopes IN ROW EXCLUSIVE MODE":
            entered.set()

    with research.engine.connect() as blocker:
        tx = blocker.begin()
        blocker.execute(text("LOCK TABLE approval.envelopes IN ACCESS EXCLUSIVE MODE"))
        event.listen(research.engine, "before_cursor_execute", observe)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(h.runtime.publish, claim, research.clock.now())
                try:
                    assert entered.wait(timeout=10)
                    released = blocker.scalar(text("SELECT clock_timestamp()"))
                finally:
                    tx.commit()
                assert future.result(timeout=15) == cmd["decision_id"]
        finally:
            event.remove(research.engine, "before_cursor_execute", observe)
    result = h.cap.result(cmd["decision_id"])
    issued = datetime.fromisoformat(result["issued_at"])
    assert issued >= released
    assert datetime.fromisoformat(result["authorization"]["expires_at"]) == issued + timedelta(
        minutes=5
    )


def test_current_consumer_transaction_fences_revocation(research: ResearchHarness) -> None:
    h = Harness(research)
    cmd = h.command()
    auth = h.finish(h.admit(cmd))["authorization"]
    entered = Event()

    # Lifecycle row locks precede the advisory decision lock; the revoker may
    # block there first. Capture its first query rather than relying on sleeps.
    def began(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "SELECT * FROM approval.decisions" in statement:
            entered.set()

    with research.engine.connect() as consumer:
        tx = consumer.begin()
        assert h.cap.authorize(consumer, cmd["decision_id"], h.expected(auth)) == auth
        event.listen(research.engine, "before_cursor_execute", began)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    h.cap.revoke, cmd["decision_id"], str(uuid4()), "synthetic race"
                )
                try:
                    assert entered.wait(timeout=10)
                    assert not future.done()
                    released = consumer.scalar(text("SELECT clock_timestamp()"))
                finally:
                    tx.commit()
                audit = future.result(timeout=15)
        finally:
            event.remove(research.engine, "before_cursor_execute", began)
    assert datetime.fromisoformat(audit["revoked_at"]) >= released
    with pytest.raises(ValueError), research.engine.begin() as c:
        h.cap.authorize(c, cmd["decision_id"], h.expected(auth))
