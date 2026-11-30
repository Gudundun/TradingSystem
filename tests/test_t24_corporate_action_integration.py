"""Real TEST PG guard fence fixture. No production Owner wiring or local provision."""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from queue import Queue
from threading import Event
from time import monotonic
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.test_learning_workflow_integration import existing_research as existing_research
from tests.test_learning_workflow_integration import learning_env as learning_env
from tests.test_market_integration import Harness
from tests.test_market_reference import values
from tests.test_research_integration import ResearchHarness
from tests.test_t24_corporate_actions import FIRST, TARGET, action, coverage, fill
from trading_system.de.corporate_action_store import CREATE_PUBLICATIONS, CorporateActionStore
from trading_system.de.corporate_actions import SyntheticSource
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.market_contracts import DEFINITION, OPERATION
from trading_system.de.verified_contracts import ExactRef
from trading_system.portfolio.corporate_action_guard import (
    CorporateActionBlocked,
    GuardedCorporateActionWrite,
    WriteKind,
)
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
    guard = GuardedCorporateActionWrite(store)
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
    calls: list[str] = []

    def guarded(c: Connection, stage: WriteKind) -> None:
        def write(owner_tx: Connection) -> None:
            assert owner_tx is c
            calls.append(stage)

        # This fixture supplies an explicit Owner-style ledger read through the port.
        # The real PG proof here is publication/locking. It does not create economic rows.
        guard.run(
            c,
            stage=stage,
            portfolio_run_id=run_id,
            instrument_ref=instrument,
            calendar_ref=calendar,
            target=TARGET,
            read_ledger=lambda _c, _run_id: ledger,
            write=write,
        )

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
