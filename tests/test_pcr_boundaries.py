"""Exact arithmetic, repeated completion and real table-lock timing boundaries."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import getcontext
from threading import Event
from typing import Any

import pytest
from sqlalchemy import event, text

from tests.test_pcr_integration import Harness
from tests.test_research_integration import ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.pcr import infrastructure
from trading_system.pcr.application import check_publication_time, construct
from trading_system.pcr.infrastructure import parse

pytestmark = pytest.mark.integration


def test_exact_rational_floor_does_not_round_up_across_lot_boundary(
    research: ResearchHarness,
) -> None:
    h = Harness(research)
    command, _ = h.command()
    run = h.admit(command)
    with research.engine.begin() as c:
        inputs = c.scalar(
            text("SELECT specification->'inputs' FROM workflow.runs WHERE id=:id"), {"id": run}
        )
        _, frozen = h.cap._load(c, inputs)
    # Pure derived unit vector, never published as a replacement for Owner Market data.
    changed = deepcopy(frozen)
    members = changed["market"]["snapshot"]["members"]
    price = "333.3333333333333333333333333333333334"
    members[1]["record"]["data"].update(
        buy_lot_shares=100, price_tick="0.0000000000000000000000000000000001"
    )
    members[3]["record"]["data"].update(open=price, high=price, low=price, close=price)
    before = getcontext().copy()
    result = construct(parse(command), changed)
    assert result["shares"] == 200  # 300 shares cost strictly more than the 100000 bound
    assert getcontext().prec == before.prec and getcontext().flags == before.flags
    changed["policy"]["parameters"]["max_instrument_fraction"] = "0.20"
    with pytest.raises(ValueError, match="Unsupported/unknown"):
        construct(parse(command), changed)


def test_expiry_after_admission_blocks_new_publication_and_same_completion_is_idempotent(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research)
    command, _ = h.command()
    run = h.admit(command)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None

    def expired(value: Any, frozen: dict[str, Any], now: datetime) -> None:
        # Explicit simulated future observation at the publication boundary; no sleeps
        # and no mutation of the frozen candidate or the real DB clock.
        check_publication_time(value, frozen, now + timedelta(days=2))

    with monkeypatch.context() as fault:
        fault.setattr(infrastructure, "check_publication_time", expired)
        with pytest.raises(ValueError, match="Expired"):
            h.runtime.publish(claim, research.clock.now())
    assert h.counts(command["plan_id"]) == [0] * 7
    assert h.runtime.publish(claim, research.clock.now()) == command["plan_id"]
    assert h.runtime.publish(claim, research.clock.now()) == command["plan_id"]
    h.runtime.complete(claim, research.clock.now())
    assert h.counts(command["plan_id"]) == [1] * 7


def test_publication_time_follows_actual_destination_table_lock(research: ResearchHarness) -> None:
    h = Harness(research)
    command, _ = h.command()
    run = h.admit(command)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None
    entered = Event()

    def observe(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if statement == "LOCK TABLE pcr.actions IN ROW EXCLUSIVE MODE":
            entered.set()

    with research.engine.connect() as blocker:
        transaction = blocker.begin()
        blocker.execute(text("LOCK TABLE pcr.actions IN ACCESS EXCLUSIVE MODE"))
        event.listen(research.engine, "before_cursor_execute", observe)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(h.runtime.publish, claim, research.clock.now())
                try:
                    assert entered.wait(timeout=10)
                    released = blocker.scalar(text("SELECT clock_timestamp()"))
                finally:
                    transaction.commit()
                assert future.result(timeout=15) == command["plan_id"]
        finally:
            event.remove(research.engine, "before_cursor_execute", observe)
    result = h.cap.inspect(run)[0]
    assert datetime.fromisoformat(result["generated_at"]) >= released
