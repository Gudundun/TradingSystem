"""SYNTHETIC company action guard coverage on standard CI's isolated TEST database."""

from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from queue import Queue
from threading import Event
from time import monotonic
from typing import cast
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.test_learning_workflow_integration import existing_research as existing_research
from tests.test_learning_workflow_integration import learning_env as learning_env
from tests.test_market_integration import Harness
from tests.test_market_reference import values
from tests.test_nonzero_replanning_integration import Chain
from tests.test_research_integration import ResearchHarness
from tests.test_t24_corporate_actions import FIRST, TARGET, action, coverage, fill
from tests.test_target_opening_fill_integration import Harness as OpeningHarness
from trading_system.de.application import ExactRef
from trading_system.de.corporate_action.infrastructure import (
    CREATE_PUBLICATIONS,
    CorporateActionStore,
)
from trading_system.de.corporate_actions import SyntheticSource
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.market_contracts import DEFINITION, OPERATION
from trading_system.portfolio.accounting_contracts import DEFINITION as ACCOUNTING_DEFINITION
from trading_system.portfolio.accounting_contracts import OPERATION as ACCOUNTING_OPERATION
from trading_system.portfolio.corporate_action.infrastructure import (
    CorporateActionBlocked,
    GuardedCorporateActionWrite,
    WriteKind,
    market_session,
)
from trading_system.workflow.contracts import Claim, ExecutionPolicy
from trading_system.workflow.fill_delivery.infrastructure import CREATE_HOLDS, FillDeliveryStore
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def test_revised_announcement_commits_before_waiting_fill_guard_rechecks(
    existing_research: ResearchHarness,
) -> None:
    research = existing_research
    engine = research.engine
    cap = MarketCapability(research.cas, "TEST")
    runtime = PostgresRuntime(
        engine, "TEST", definitions=frozenset({DEFINITION}), capabilities={OPERATION: cap}
    )
    market = Harness(engine, cap, runtime)
    rule_ref = market.ingest(market.record("RULE"))
    instrument_data = {**values()["INSTRUMENT"], "rule_ref": rule_ref}
    instrument = ExactRef.model_validate(
        market.ingest(market.record("INSTRUMENT", data=instrument_data))
    )
    later = date(2024, 1, 9)
    calendar_data = {
        **values()["CALENDAR"],
        "end": str(later),
        "sessions": [
            {"day": str(day), "status": "OPEN"} for day in (FIRST, date(2024, 1, 7), TARGET, later)
        ],
    }
    calendar = ExactRef.model_validate(market.ingest(market.record("CALENDAR", data=calendar_data)))
    source = SyntheticSource(
        provider="SYNTHETIC",
        source_version="fixture-1",
        locator="SYNTHETIC:local-fixture",
        raw_key=research.cas.put_bytes(b"SYNTHETIC T24 event and coverage evidence"),
        available_at=market.now(),
    )
    original = action(later).model_copy(
        update={"instrument_ref": instrument, "calendar_ref": calendar, "source": source}
    )
    proof = coverage().model_copy(
        update={"instrument_ref": instrument, "calendar_ref": calendar, "source": source}
    )
    store = CorporateActionStore(research.cas, cap, "TEST")
    run_id = str(uuid4())
    ledger = [
        {"kind": "OPENING_CASH", "run_id": run_id, "sequence": 0},
        fill(
            "synthetic-owner-read",
            FIRST,
            7,
            run_id=run_id,
            sequence=1,
            fill={"instrument_ref": instrument.model_dump()},
        ),
    ]
    guard = GuardedCorporateActionWrite(store, lambda _c, _run_id: ledger)
    calls: list[str] = []

    def guarded(c: Connection, stage: WriteKind) -> None:
        # This fixture supplies an explicit Owner-style ledger read through the port.
        # The concurrency proof here uses the same guard as the Owner integration below.
        guard.check(
            c,
            stage=stage,
            portfolio_run_id=run_id,
            instrument_ref=instrument,
            calendar_ref=calendar,
            target=TARGET,
        )
        calls.append(stage)

    with engine.begin() as c:
        store.require_test(c)
        for statement in CREATE_PUBLICATIONS:
            c.execute(text(statement))
        assert store.locked_evidence(c, instrument, calendar, FIRST, TARGET).status == "UNKNOWN"
        store.publish(c, original)
        store.publish(c, proof)
        assert (
            store.locked_evidence(c, instrument, calendar, FIRST, TARGET).status == "VERIFIED_NONE"
        )
        guarded(c, "PLAN")

    autocommit = create_engine(engine.url, isolation_level="AUTOCOMMIT", hide_parameters=True)
    try:
        with autocommit.begin() as c:
            with pytest.raises(ValueError, match="READ COMMITTED TEST Owner transaction"):
                store.require_test(c)
    finally:
        autocommit.dispose()

    for mutation in (
        "UPDATE de.t24_corporate_action_publications SET content='{}'::jsonb",
        "DELETE FROM de.t24_corporate_action_publications",
        "TRUNCATE TABLE de.t24_corporate_action_publications",
    ):
        with pytest.raises(DBAPIError, match="publication history is immutable"):
            with engine.begin() as c:
                c.execute(text(mutation))

    revised_ref = ExactRef(object_id=original.ref.object_id, version="2")
    revised = original.model_copy(
        update={"ref": revised_ref, "previous": original.ref, "effective_session": TARGET}
    )
    reader_pid: Queue[int] = Queue()

    def consume() -> None:
        with engine.begin() as c:
            reader_pid.put(cast(int, c.scalar(text("SELECT pg_backend_pid()"))))
            guarded(c, "FILL")

    with ThreadPoolExecutor(max_workers=1) as worker:
        pending: Future[None]
        with engine.begin() as publishing:
            publisher_pid = publishing.scalar(text("SELECT pg_backend_pid()"))
            store.publish(publishing, revised)
            pending = worker.submit(consume)
            pid = reader_pid.get(timeout=5)
            until = monotonic() + 5
            while monotonic() < until:
                with engine.connect() as observer:
                    blockers = observer.scalar(text("SELECT pg_blocking_pids(:p)"), {"p": pid})
                if publisher_pid in blockers:
                    break
                Event().wait(0.01)
            else:
                pytest.fail("FILL did not block on the uncommitted company-action revision")
            assert calls == ["PLAN"]
        with pytest.raises(CorporateActionBlocked) as rejected:
            pending.result(timeout=5)
        assert (rejected.value.stage, rejected.value.outcome) == ("FILL", "EVENT")

    with engine.begin() as c:
        with pytest.raises(CorporateActionBlocked) as rejected:
            guarded(c, "BOOK_FILL")
        assert (rejected.value.stage, rejected.value.outcome) == ("BOOK_FILL", "EVENT")
        assert (
            c.scalar(
                text("SELECT count(*) FROM de.t24_corporate_action_publications WHERE id=:id"),
                {"id": original.ref.object_id},
            )
            == 2
        )
        assert not store.locked_evidence(c, instrument, calendar, FIRST, TARGET).complete
        assert store.read(c, original.ref) == original
        assert store.read(c, revised.ref) == revised
    assert calls == ["PLAN"]


@pytest.mark.parametrize("receipt_readable", [True, False])
def test_owner_economic_writes_recheck_published_company_actions(
    existing_research: ResearchHarness, monkeypatch: pytest.MonkeyPatch, receipt_readable: bool
) -> None:
    research = existing_research
    h = Chain(research, monkeypatch, "AUTO")
    store = CorporateActionStore(research.cas, h.pcr.market, "TEST")
    guard = GuardedCorporateActionWrite(store, h.pcr.portfolio.corporate_action_ledger)
    monkeypatch.setattr(guard, "_now", lambda _c: h.now)
    h.pcr.cap.corporate_actions = h.fills.corporate_actions = h.accounting.corporate_actions = guard
    with research.engine.begin() as c:
        if c.scalar(text("SELECT to_regclass('de.t24_corporate_action_publications')")) is None:
            for statement in CREATE_PUBLICATIONS:
                c.execute(text(statement))
        if c.scalar(text("SELECT to_regclass('platform.fill_delivery_holds')")) is None:
            for statement in CREATE_HOLDS:
                c.execute(text(statement))

    h.new_plan(0, 0)
    h.approve()
    first = h.buy()
    h.book(first, 0)
    h.book(first, 0)

    first_day = market_session(first["fill"]["market_at"])
    h.now += timedelta(days=1)
    h.clock(h.now)
    plan_day = h.now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    with pytest.raises(CorporateActionBlocked) as unverified_plan:
        h.new_plan(1, 1)
    assert (unverified_plan.value.stage, unverified_plan.value.outcome) == ("PLAN", "UNKNOWN")
    instrument = ExactRef.model_validate(first["fill"]["instrument_ref"])
    calendar = ExactRef.model_validate(h.calendar_ref)
    source_key = research.cas.put_bytes(b"SYNTHETIC T24 late announcement and coverage records")
    with research.engine.begin() as c:
        available_at = cast(datetime, c.scalar(text("SELECT clock_timestamp()")))
        source = SyntheticSource(
            provider="SYNTHETIC",
            source_version="fixture-2",
            locator="SYNTHETIC:owner-boundary",
            raw_key=source_key,
            available_at=available_at,
        )
        initial_proof = coverage().model_copy(
            update={
                "ref": ExactRef(object_id=f"SYNTHETIC:coverage:{uuid4()}", version="1"),
                "instrument_ref": instrument,
                "calendar_ref": calendar,
                "source": source,
                "first_session": first_day,
                "last_session": plan_day,
            }
        )
        store.publish(c, initial_proof)

    h.new_plan(1, 1)
    h.approve()
    fill_day = h.target.astimezone(ZoneInfo("Asia/Shanghai")).date()
    assert first_day < plan_day < fill_day
    with research.engine.begin() as c:
        later = fill_day + timedelta(days=1)
        event = action(later).model_copy(
            update={
                "ref": ExactRef(object_id=f"SYNTHETIC:action:{uuid4()}", version="1"),
                "instrument_ref": instrument,
                "calendar_ref": calendar,
                "source": source,
            }
        )
        proof = initial_proof.model_copy(
            update={
                "ref": ExactRef(object_id=initial_proof.ref.object_id, version="2"),
                "previous": initial_proof.ref,
                "last_session": fill_day,
            }
        )
        store.publish(c, event)

    opening_ref = h.publish_source()
    h.now = h.target + timedelta(seconds=3)
    h.clock(h.now)
    cmd = {**h.command(opening_ref), "contract_version": "execution.target-opening-fill@2"}
    fill_run = h.admit(cmd)
    claim = h.runtime.claim(fill_run, research.clock.now())
    assert claim is not None
    with pytest.raises(CorporateActionBlocked) as unknown:
        h.runtime.publish(claim, research.clock.now())
    assert (unknown.value.stage, unknown.value.outcome) == ("FILL", "UNKNOWN")
    with research.engine.begin() as c:
        assert (
            c.scalar(
                text("SELECT id FROM execution.fill_results WHERE id=:id"),
                {"id": cmd["execution_id"]},
            )
            is None
        )

        store.publish(c, proof)

    revised = event.model_copy(
        update={
            "ref": ExactRef(object_id=event.ref.object_id, version="2"),
            "previous": event.ref,
            "effective_session": fill_day,
        }
    )
    worker_pid: Queue[int] = Queue()

    def publish_while_revision_held(claim: Claim) -> None:
        with research.engine.begin() as c:
            worker_pid.put(cast(int, c.scalar(text("SELECT pg_backend_pid()"))))
            h.runtime.publish_in(c, claim, research.clock.now())

    with ThreadPoolExecutor(max_workers=1) as worker:
        pending: Future[None]
        with research.engine.begin() as publishing:
            publisher_pid = publishing.scalar(text("SELECT pg_backend_pid()"))
            store.publish(publishing, revised)
            pending = worker.submit(publish_while_revision_held, claim)
            pid = worker_pid.get(timeout=5)
            until = monotonic() + 5
            while monotonic() < until:
                with research.engine.connect() as observer:
                    blockers = observer.scalar(text("SELECT pg_blocking_pids(:p)"), {"p": pid})
                if publisher_pid in blockers:
                    break
                Event().wait(0.01)
            else:
                pytest.fail("FILL did not block on the uncommitted company-action revision")
        with pytest.raises(CorporateActionBlocked) as fill_blocked:
            pending.result(timeout=5)
        assert (fill_blocked.value.stage, fill_blocked.value.outcome) == ("FILL", "EVENT")
    with research.engine.begin() as c:
        assert (
            c.scalar(
                text("SELECT id FROM execution.fill_results WHERE id=:id"),
                {"id": cmd["execution_id"]},
            )
            is None
        )

        assert (
            c.scalar(
                text("SELECT id FROM execution.fill_outbox WHERE id=:id"),
                {"id": claim.completion_id},
            )
            is None
        )

    corrected = revised.model_copy(
        update={
            "ref": ExactRef(object_id=event.ref.object_id, version="3"),
            "previous": revised.ref,
            "effective_session": event.effective_session,
        }
    )
    with research.engine.begin() as c:
        store.publish(c, corrected)
    h.runtime.publish(claim, research.clock.now())
    h.runtime.complete(claim, research.clock.now())
    second = h.fills.result(cmd["execution_id"])
    assert second["fill_count"] == 1

    restored = corrected.model_copy(
        update={
            "ref": ExactRef(object_id=event.ref.object_id, version="4"),
            "previous": corrected.ref,
            "effective_session": fill_day,
        }
    )
    with research.engine.begin() as c:
        store.publish(c, restored)
    h.now = h.now.astimezone(UTC) + timedelta(seconds=1)
    with pytest.raises(CorporateActionBlocked) as blocked:
        h.book(second, 1)
    assert (blocked.value.stage, blocked.value.outcome) == ("BOOK_FILL", "EVENT")

    runtime = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({ACCOUNTING_DEFINITION}),
        capabilities={ACCOUNTING_OPERATION: h.accounting},
    )
    delivery = FillDeliveryStore(research.engine, "TEST", h.fills, h.accounting, runtime)
    budget = ExecutionPolicy(3, 600, 30, 0)
    now = research.clock.now()
    booked = delivery.intake(first["completion_id"], budget, now)
    assert delivery.advance(booked, now)["state"] == "ACKED"
    late = delivery.intake(second["completion_id"], budget, now)

    def unavailable(*_: object) -> None:
        raise ValueError("SYNTHETIC receipt evidence unavailable")

    publish = runtime.publish_in
    with monkeypatch.context() as patch:
        if not receipt_readable:

            def fail_read_after_block(c: Connection, claim: Claim, observed_at: datetime) -> str:
                try:
                    return publish(c, claim, observed_at)
                except CorporateActionBlocked:
                    patch.setattr(h.accounting, "reconcile_fill", unavailable)
                    raise

            patch.setattr(runtime, "publish_in", fail_read_after_block)
        with pytest.raises(RuntimeError, match="SYNTHETIC lost reply"):
            patch.setattr(
                delivery, "status", Mock(side_effect=RuntimeError("SYNTHETIC lost reply"))
            )
            delivery.advance(late, now)
    held = delivery.status(late)
    assert held["state"] == "HELD"
    assert held["receipt"] is None
    assert held["hold"]["fill_ref"] == second["execution_ref"]
    assert held["hold"]["company_action"]["event_refs"] == [
        {"object_id": event.ref.object_id, "version": "4"}
    ]
    assert held["hold"]["disposition"] == ("HOLD_UNBOOKED" if receipt_readable else "HOLD_UNKNOWN")
    retry = FillDeliveryStore(research.engine, "TEST", h.fills, h.accounting, runtime)
    assert retry.advance(late, now) == held

    cleared = restored.model_copy(
        update={
            "ref": ExactRef(object_id=event.ref.object_id, version="5"),
            "previous": restored.ref,
            "effective_session": event.effective_session,
        }
    )
    with research.engine.begin() as c:
        store.publish(c, cleared)
    after_revision = retry.advance(late, now)
    assert after_revision == {**held, "current_company_action": "CLEAR_ON_CURRENT_LEDGER"}

    h.accounting.corporate_actions = None
    with pytest.raises(CorporateActionBlocked, match="BOOK_FILL"):
        h.book(second, 1)
    with research.engine.begin() as c:
        assert len(h.pcr.portfolio.corporate_action_ledger(c, h.identity)) == 2
        assert (
            h.fills.publication(c, second["completion_id"]) == second["execution_ref"]["object_id"]
        )
        assert (
            c.scalar(
                text("SELECT event_id FROM portfolio.accounting_receipts WHERE fill_id=:id"),
                {"id": second["execution_ref"]["object_id"]},
            )
            is None
        )


@pytest.mark.parametrize("inject_writer", [False, True], ids=["default", "injected-writer"])
def test_held_delivery_recovers_the_manual_original_receipt(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    inject_writer: bool,
) -> None:
    research = existing_research
    h = Chain(research, monkeypatch, "AUTO")
    with research.engine.begin() as c:
        if c.scalar(text("SELECT to_regclass('platform.fill_delivery_holds')")) is None:
            for statement in CREATE_HOLDS:
                c.execute(text(statement))
    h.new_plan(0, 0)
    h.approve()
    fill_result = h.buy()
    transaction_ids: list[str] = []

    @contextmanager
    def open_writer() -> Iterator[Connection]:
        with research.engine.begin() as connection:
            txid = connection.scalar(text("SELECT pg_current_xact_id()::text"))
            assert isinstance(txid, str)
            transaction_ids.append(txid)
            yield connection

    writer = open_writer if inject_writer else None
    runtime = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({ACCOUNTING_DEFINITION}),
        capabilities={ACCOUNTING_OPERATION: h.accounting},
        write_transaction=writer,
    )
    delivery = FillDeliveryStore(
        research.engine, "TEST", h.fills, h.accounting, runtime, write_transaction=writer
    )
    budget = ExecutionPolicy(3, 600, 30, 0)
    now = research.clock.now()
    delivery_id = delivery.intake(fill_result["completion_id"], budget, now)
    assert len(transaction_ids) == int(inject_writer)
    binding = delivery.status(delivery_id)["binding"]
    assert len(transaction_ids) == int(inject_writer)
    technical_run = runtime.admit_operation(
        binding["intake_key"],
        ACCOUNTING_DEFINITION,
        ACCOUNTING_OPERATION,
        binding["command"],
        budget,
        now,
    )
    assert runtime.claim(technical_run, now) is not None

    manual = h.book(fill_result, 0)
    assert manual["workflow_run_id"] != technical_run
    assert manual["command_ref"]["object_id"] != binding["command"]["command_id"]
    with monkeypatch.context() as patch:
        patch.setattr(
            h.accounting,
            "reconcile_fill",
            Mock(side_effect=ValueError("SYNTHETIC original receipt temporarily unreadable")),
        )
        held = delivery.advance(delivery_id, now)
    assert held["state"] == "HELD"
    assert held["hold"]["disposition"] == "HOLD_UNKNOWN"
    assert held["receipt"] is None
    before = runtime.status(technical_run)

    resumed = delivery.advance(delivery_id, now)
    assert resumed["state"] == "ACKED"
    assert resumed["receipt"] == manual
    assert resumed["hold"] == held["hold"]
    assert delivery.advance(delivery_id, now) == resumed
    assert runtime.status(technical_run) == before
    if inject_writer:
        assert len(transaction_ids) >= 5
        assert len(set(transaction_ids)) == len(transaction_ids)
    else:
        assert transaction_ids == []
    with research.engine.begin() as c:
        assert len(h.pcr.portfolio.corporate_action_ledger(c, h.identity)) == 2


def test_fill_resamples_authorization_time_after_company_action_guard(
    existing_research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = OpeningHarness(existing_research, monkeypatch)
    command = h.command(h.publish_source())
    before_expiry = h.target + timedelta(seconds=3)
    h.clock(before_expiry)
    run = h.admit(command)
    claim = h.runtime.claim(run, existing_research.clock.now())
    assert claim is not None
    guard = Mock(spec=GuardedCorporateActionWrite)
    h.fills.corporate_actions = guard
    monkeypatch.setattr(
        h.fills, "_now", lambda _c: h.cutoff if guard.check.called else before_expiry
    )

    h.runtime.publish(claim, existing_research.clock.now())
    result = h.fills.result(command["execution_id"])
    guard.check.assert_called_once()
    assert result["fill_count"] == 0
    assert not result["authorization_consumed"]
    assert "AUTHORIZATION_OUTSIDE_EXCLUSIVE_WINDOW" in result["reasons"]
