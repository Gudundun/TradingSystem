"""Real PostgreSQL Owner chain; standard CI owns the provisioned TEST fixture.

Do not run locally without authorization to provision that fixture. Pure checks
are separate; no fake Market/Portfolio/Main publication stands in for this file.
"""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, event, text
from sqlalchemy.exc import DBAPIError

from tests.t20_schema import ADDITIONS
from tests.test_decision_integration import DecisionHarness
from tests.test_market_integration import Harness as MarketHarness
from tests.test_monitoring import rule_value
from tests.test_portfolio_ledger_integration import LedgerHarness
from tests.test_portfolio_ledger_integration import command as accounting
from tests.test_research_integration import BUDGET, ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.market_contracts import DEFINITION as MARKET_DEF
from trading_system.de.market_contracts import OPERATION as MARKET_OP
from trading_system.decision.contracts import DEFINITION as DECISION_DEF
from trading_system.monitoring.contracts import ProducerRegistry
from trading_system.monitoring.infrastructure import MonitoringStore
from trading_system.monitoring_cli import MonitoringRunner
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import AdmissionExpired, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.monitoring.infrastructure import (
    CHILD_OPERATION,
    DEFINITION,
    MonitoringMain,
    intake,
)

pytestmark = pytest.mark.integration


class Harness:
    def __init__(
        self,
        h: ResearchHarness,
        patch: pytest.MonkeyPatch,
        ttl: int = 86400,
        *,
        necessity: str = "NOT_REQUIRED",
        last_session: date | None = None,
    ) -> None:
        self.h = h
        self.ledger = LedgerHarness(h, patch)
        self.decisions = DecisionHarness(h)
        decision, _ = self.decisions.command(necessity=necessity, proposal=False)
        market = MarketCapability(h.cas, "TEST")
        mh = MarketHarness(
            h.engine,
            market,
            PostgresRuntime(
                h.engine,
                "TEST",
                definitions=frozenset({MARKET_DEF}),
                capabilities={MARKET_OP: market},
            ),
        )
        rule_ref = mh.ingest(mh.record("RULE"))
        instrument = mh.record("INSTRUMENT").data.model_dump(mode="json")
        instrument["rule_ref"] = rule_ref
        instrument_ref = mh.ingest(mh.record("INSTRUMENT", data=instrument))
        calendar = mh.record("CALENDAR").data.model_dump(mode="json")
        calendar["sessions"][1]["status"] = "OPEN"
        sessions = ("2024-01-06", "2024-01-07")
        if last_session is not None:
            sessions = ((last_session - timedelta(days=1)).isoformat(), last_session.isoformat())
            calendar.update(
                start=sessions[0],
                end=sessions[1],
                sessions=[{"day": day, "status": "OPEN"} for day in sessions],
            )
        calendar_ref = mh.ingest(mh.record("CALENDAR", data=calendar))
        self.refs = []
        self.market_commands = []
        for day, close in zip(sessions, ("12", "11.5"), strict=True):
            market_at = datetime.fromisoformat(f"{day}T15:00:00+08:00")
            bar = mh.record("DAILY_BAR").data.model_dump(mode="json")
            bar.update(trade_date=day, market_at=market_at.isoformat(), close=close)
            provenance = mh.record("DAILY_BAR").provenance.model_dump(mode="json")
            provenance.update(
                published_at=market_at.isoformat(),
                available_at=(market_at + timedelta(minutes=1)).isoformat(),
                first_observed_at=(market_at + timedelta(minutes=2)).isoformat(),
            )
            bar_ref = mh.ingest(mh.record("DAILY_BAR", data=bar, provenance=provenance))
            at = mh.now().isoformat()
            cmd = {
                "action": "freeze",
                "instrument_ref": instrument_ref,
                "rule_ref": rule_ref,
                "calendar_ref": calendar_ref,
                "bar_ref": bar_ref,
                "trade_date": day,
                "requested_as_of": at,
                "cutoff_at": at,
                "pit_mode": "SYSTEM_AVAILABLE",
                "purpose": "TRADING_ACCOUNTING",
            }
            _, snapshot = mh.run(cmd)
            self.refs.append(snapshot["snapshot_ref"])
            self.market_commands.append(cmd)
        self.mh = mh
        value = rule_value(self.ledger.identity)
        value["rule_id"] = str(uuid4())
        value["expires_at"] = (datetime.now(UTC) + timedelta(seconds=ttl)).isoformat()
        self.registry = ProducerRegistry.model_validate_json(
            json.dumps(
                {
                    "contract_version": "portfolio.monitoring-producers@1",
                    "environment": "TEST",
                    "portfolio_mode": "SHADOW",
                    "portfolio_id": self.ledger.identity,
                    "rules": [value],
                }
            )
        )
        self.monitoring = MonitoringStore(
            h.engine, market, self.ledger.genesis, self.registry, h.redactor
        )
        self.observation = {
            "rule_ref": self.registry.rules[0].ref(),
            "previous": self.refs[0],
            "current": self.refs[1],
            "state_ref": self.ledger.v0["state_ref"],
            "cutoff_at": mh.now().isoformat(),
        }
        published = self.monitoring.observe(self.observation)
        self.observed_at = datetime.fromisoformat(published["observation"]["observed_at"])
        self.trigger = published["trigger"]
        assert self.trigger is not None
        decision["decision_id"] = "monitoring-decision:" + self.trigger["trigger_ref"]["object_id"]
        self.command = {
            "contract_version": DEFINITION,
            "trigger_ref": self.trigger["trigger_ref"],
            "decision": decision,
        }
        self.runner = MonitoringRunner(
            MonitoringMain(h.engine, self.monitoring, self.decisions.cap, h.redactor)
        )

    def parent(self) -> str:
        run = self.runner.submit(self.command, BUDGET)
        Runtime(self.runner.runtime).tick(run, datetime.now(UTC), Event())
        assert self.runner.runtime.status(run)["state"] == "SUCCEEDED"
        return run

    def child(self) -> str:
        identity = self.trigger["trigger_ref"]["object_id"]
        with self.h.engine.begin() as c:
            inputs = self.runner.main.child_inputs(c, identity)
        return self.runner.runtime.admit_operation(
            intake(identity, "DECISION"),
            DECISION_DEF,
            CHILD_OPERATION,
            inputs,
            BUDGET,
            datetime.now(UTC),
        )

    def advance_state(self) -> None:
        fill = self.ledger.fill()
        self.ledger.finish(
            accounting(
                self.ledger.identity,
                "AUTO",
                fill=fill["execution_ref"],
                kind="BOOK_FILL",
                version=0,
            )
        )

    def expire(self) -> None:
        with self.h.engine.begin() as c:
            c.execute(
                text(
                    "SELECT pg_sleep(GREATEST(0,extract(epoch FROM "
                    "CAST(:expiry AS timestamptz)-clock_timestamp()))+0.05)"
                ),
                {"expiry": self.trigger["expires_at"]},
            )


def test_real_owner_chain_dedupe_concurrency_no_economic_side_effect_and_process_status(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    h = Harness(research, monkeypatch)
    with research.engine.begin() as c:
        before = [
            c.scalar(text("SELECT count(*) FROM " + table))
            for table in (
                "pcr.plans",
                "approval.envelopes",
                "execution.fills",
                "portfolio.accounting_events",
            )
        ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        triggers = list(
            pool.map(lambda _: h.monitoring.observe(h.observation)["trigger"], range(2))
        )
    assert triggers == [h.trigger, h.trigger]
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: h.runner.submit(h.command, BUDGET), range(2)))
    assert runs[0] == runs[1]
    result = h.runner.advance(runs[0], BUDGET, 2)
    assert result["business_completed"] and result["business_outcome"] == "NO_ACTION"
    assert result["decision"]["workflow_run_id"] != runs[0]
    assert h.runner.advance(runs[0], BUDGET, 2) == result
    registry = tmp_path / "producer.json"
    registry.write_text(h.registry.model_dump_json(), encoding="utf-8")
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "from trading_system.cli import main; raise SystemExit(main())",
            "monitoring-status",
            "--run-id",
            runs[0],
            "--producer-registry",
            str(registry),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0
    assert json.loads(process.stdout)["decision"] == result["decision"]
    with research.engine.begin() as c:
        after = [
            c.scalar(text("SELECT count(*) FROM " + table))
            for table in (
                "pcr.plans",
                "approval.envelopes",
                "execution.fills",
                "portfolio.accounting_events",
            )
        ]
        assert after == before
        assert (
            c.scalar(
                text("SELECT count(*) FROM workflow.monitoring_requests WHERE id=:id"),
                {"id": h.trigger["trigger_ref"]["object_id"]},
            )
            == 1
        )

    for schema, table in ADDITIONS:
        with pytest.raises(DBAPIError), research.engine.begin() as c:
            assignment = "id=id" if table == "monitoring_outbox" else "content=content"
            c.execute(text(f"UPDATE {schema}.{table} SET {assignment}"))


@pytest.mark.parametrize(
    ("publish_zone", "read_zone", "necessity", "offset"),
    [("UTC", "Asia/Shanghai", "NOT_REQUIRED", 0), ("Asia/Shanghai", "UTC", "REQUIRED", 8)],
)
def test_public_history_replays_exact_owner_result_across_session_timezones(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    publish_zone: str,
    read_zone: str,
    necessity: str,
    offset: int,
) -> None:
    zone = publish_zone

    def session_zone(c: Connection) -> None:
        c.execute(text("SELECT set_config('TimeZone',:zone,true)"), {"zone": zone})

    event.listen(research.engine, "begin", session_zone)
    try:
        h = Harness(research, monkeypatch, necessity=necessity)
        run = h.runner.submit(h.command, BUDGET)
        expected = h.runner.advance(run, BUDGET, 2)
        assert expected["business_outcome"] == "NO_ACTION"
        assert datetime.fromisoformat(expected["decision"]["generated_at"]).utcoffset() == (
            timedelta(hours=offset)
        )
        zone = read_zone
        with research.engine.begin() as c:
            assert c.scalar(text("SHOW TimeZone")) == read_zone
        assert h.runner.status(run)["decision"] == expected["decision"]
        assert h.runner.advance(run, BUDGET, 2)["decision"] == expected["decision"]
    finally:
        event.remove(research.engine, "begin", session_zone)


@pytest.mark.parametrize("admitted", [False, True])
def test_state_change_before_child_refuses_after_child_preserves_frozen_qualification(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    admitted: bool,
) -> None:
    h = Harness(research, monkeypatch)
    run = h.parent()
    if admitted:
        h.child()  # crash boundary: committed run+snapshot, no Decision publication
    h.advance_state()
    restarted = MonitoringRunner(
        MonitoringMain(research.engine, h.monitoring, h.decisions.cap, research.redactor)
    )
    if admitted:
        assert restarted.advance(run, BUDGET, 2)["business_completed"]
        assert restarted.status(run)["decision"]["business_outcome"] == "NO_ACTION"
    else:
        with pytest.raises(WorkflowConflict):
            restarted.advance(run, BUDGET, 2)
        with research.engine.begin() as c:
            assert (
                c.scalar(
                    text("SELECT id FROM decision.snapshots WHERE decision_id=:id"),
                    {"id": h.command["decision"]["decision_id"]},
                )
                is None
            )


@pytest.mark.parametrize("admitted", [False, True])
def test_actual_database_clock_expiry_at_child_commit_boundary(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    admitted: bool,
) -> None:
    h = Harness(research, monkeypatch, ttl=5)
    run = h.parent()
    if admitted:
        h.child()
    h.expire()
    if admitted:
        assert h.runner.advance(run, BUDGET, 2)["business_completed"]
    else:
        with pytest.raises(ValueError, match="expired"):
            h.runner.advance(run, BUDGET, 2)
    assert h.runner.status(run)["main"] is not None  # historical receipt remains readable


def test_atomic_freeze_rollback_reserved_identity_and_causal_conflicts(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research, monkeypatch)
    run = h.parent()
    identity = h.trigger["trigger_ref"]["object_id"]
    with pytest.raises(ValueError, match="Reserved"):
        h.decisions.admit(h.command["decision"], intake(identity, "DECISION"))
    with pytest.raises(ValueError, match="Reserved"):
        h.decisions.admit(h.command["decision"])
    wrong = deepcopy(h.command)
    wrong["decision"]["outcome"] = "PROPOSAL"
    with pytest.raises(ValueError):
        h.runner.submit(wrong, BUDGET)
    other = deepcopy(h.command)
    other["decision"]["declaration"]["business_reason"] = "different frozen reason"
    with pytest.raises(WorkflowConflict):
        h.runner.submit(other, BUDGET)
    with research.engine.begin() as c:
        wrong_cause = h.runner.main.child_inputs(c, identity)
    wrong_cause["main_completion_id"] = str(uuid4())
    with pytest.raises(ValueError, match="route"):
        h.runner.runtime.admit_operation(
            intake(identity, "DECISION"),
            DECISION_DEF,
            CHILD_OPERATION,
            wrong_cause,
            BUDGET,
            datetime.now(UTC),
        )

    def crash(
        c: Connection, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO workflow.runs" in statement:
            raise RuntimeError("SYNTHETIC crash after Owner freeze, before run commit")

    event.listen(research.engine, "before_cursor_execute", crash)
    try:
        with pytest.raises(RuntimeError, match="SYNTHETIC crash"):
            h.child()
    finally:
        event.remove(research.engine, "before_cursor_execute", crash)
    with research.engine.begin() as c:
        assert (
            c.scalar(
                text("SELECT id FROM decision.snapshots WHERE decision_id=:id"),
                {"id": h.command["decision"]["decision_id"]},
            )
            is None
        )
    assert h.runner.advance(run, BUDGET, 2)["business_completed"]


def test_deadline_rolls_back_new_intake_but_allows_exact_existing_intake(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(research, monkeypatch)
    absent = h.runner.lookup(h.command, BUDGET)
    assert absent.run_id is None
    assert absent.checked_at.utcoffset() is not None
    with pytest.raises(AdmissionExpired):
        h.runner.submit(h.command, BUDGET, admit_before=absent.checked_at)
    assert h.runner.lookup(h.command, BUDGET).run_id is None
    with research.engine.connect() as c:
        identity = h.trigger["trigger_ref"]["object_id"]
        assert (
            c.scalar(
                text("SELECT id FROM workflow.monitoring_inputs WHERE id=:id"), {"id": identity}
            )
            is None
        )
        assert (
            c.scalar(
                text(
                    "SELECT id FROM workflow.requests WHERE specification #>> "
                    "'{inputs,monitoring_ref,object_id}' = :id"
                ),
                {"id": identity},
            )
            is None
        )
    run = h.runner.submit(h.command, BUDGET)
    assert h.runner.lookup(h.command, BUDGET).run_id == run
    assert h.runner.submit(h.command, BUDGET, admit_before=absent.checked_at) == run
    other = deepcopy(h.command)
    other["decision"]["declaration"]["business_reason"] = "different original command"
    with pytest.raises(WorkflowConflict):
        h.runner.lookup(other, BUDGET)


@pytest.mark.parametrize("business_deadline", [False, True])
def test_owner_lock_wait_cannot_extend_scheduler_admission_deadline(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch, business_deadline: bool
) -> None:
    h = Harness(research, monkeypatch)
    identity = h.trigger["trigger_ref"]["object_id"]
    reached = Event()

    def waiting(
        c: Connection, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "pg_advisory_xact_lock" in statement and ",26)" in statement:
            reached.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with research.engine.begin() as holder:
            holder.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:id,26))"), {"id": identity}
            )
            deadline = holder.execute(
                text("SELECT clock_timestamp() + interval '5 seconds'")
            ).scalar_one()
            if business_deadline:
                h.command["decision"]["expires_at"] = deadline.isoformat()
            event.listen(research.engine, "before_cursor_execute", waiting)
            try:
                pending = pool.submit(
                    h.runner.submit,
                    h.command,
                    BUDGET,
                    admit_before=deadline + timedelta(minutes=1) if business_deadline else deadline,
                )
                assert reached.wait(15)
                assert not pending.done()
                holder.execute(
                    text("""SELECT pg_sleep(GREATEST(0,
                    extract(epoch FROM CAST(:deadline AS timestamptz)-clock_timestamp()))+0.05)"""),
                    {"deadline": deadline},
                )
            finally:
                event.remove(research.engine, "before_cursor_execute", waiting)
        expected = ValueError if business_deadline else AdmissionExpired
        with pytest.raises(expected, match="expired|deadline elapsed"):
            pending.result(timeout=15)
    assert h.runner.lookup(h.command, BUDGET).run_id is None
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT id FROM workflow.monitoring_inputs WHERE id=:id"), {"id": identity}
            )
            is None
        )


def test_evidence_refetch_conflict_bad_price_pit_late_publication_and_registry_conflict(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research, monkeypatch)
    with pytest.raises(ValueError, match="publication"):
        h.monitoring.observe({**h.observation, "cutoff_at": h.market_commands[1]["cutoff_at"]})
    cmd = deepcopy(h.market_commands[1])
    # A new cutoff yields a different frozen Snapshot, never a second semantic trigger.
    cmd.update(requested_as_of=h.mh.now().isoformat(), cutoff_at=h.mh.now().isoformat())
    cmd["requested_as_of"] = cmd["cutoff_at"]
    _, fresh = h.mh.run(cmd)
    observed = {
        **h.observation,
        "current": fresh["snapshot_ref"],
        "cutoff_at": h.mh.now().isoformat(),
    }
    with pytest.raises(WorkflowConflict):
        h.monitoring.observe(observed)
    for pit in ("MARKET_AVAILABLE",):
        cmd.update(pit_mode=pit)
        _, snapshot = h.mh.run(cmd)
        with pytest.raises(ValueError, match="PIT"):
            h.monitoring.observe({**observed, "current": snapshot["snapshot_ref"]})
    changed = h.registry.model_dump(mode="json")
    changed["rules"][0]["threshold"] = "12.5"
    registry = ProducerRegistry.model_validate_json(json.dumps(changed))
    monitoring = MonitoringStore(
        research.engine, h.mh.cap, h.ledger.genesis, registry, research.redactor
    )
    with pytest.raises(WorkflowConflict, match="version"):
        monitoring.observe({**h.observation, "rule_ref": registry.rules[0].ref()})
    original = h.trigger["evidence"]["current"]["snapshot"]["members"][3]["record"]
    bar = {
        **original["data"],
        "price_basis": "ADJUSTED_DERIVED",
        "derived_from": h.market_commands[1]["bar_ref"],
        "method_version": "SYNTHETIC-adjust@1",
    }
    ref = h.mh.ingest(h.mh.record("DAILY_BAR", data=bar, provenance=original["provenance"]))
    at = h.mh.now().isoformat()
    cmd.update(
        bar_ref=ref,
        pit_mode="SYSTEM_AVAILABLE",
        purpose="ANALYSIS",
        requested_as_of=at,
        cutoff_at=at,
    )
    _, adjusted = h.mh.run(cmd)
    with pytest.raises(ValueError, match="price basis"):
        h.monitoring.observe(
            {
                **h.observation,
                "current": adjusted["snapshot_ref"],
                "cutoff_at": h.mh.now().isoformat(),
            }
        )


def test_public_one_call_routes_trigger_automatically_through_main(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research, monkeypatch)
    decision = deepcopy(h.command["decision"])
    del decision["decision_id"]
    inputs = {"observation": h.observation, "decision": decision}
    result = h.runner.run_observation(h.monitoring, inputs, BUDGET, 2)
    assert result["business_completed"] and result["business_outcome"] == "NO_ACTION"
    assert result["trigger"] == h.trigger
    repeated = h.runner.run_observation(h.monitoring, inputs, BUDGET, 2)
    assert repeated["trigger"] == result["trigger"]
    assert repeated["workflow"] == result["workflow"]
    assert repeated["decision"] == result["decision"]


def test_response_loss_after_both_atomic_publications_recovers_exact_cause(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research, monkeypatch)
    run = h.runner.submit(h.command, BUDGET)
    claim = h.runner.runtime.claim(run, datetime.now(UTC))
    assert claim is not None
    h.runner.runtime.publish(claim, datetime.now(UTC))  # response lost before complete
    restarted = MonitoringRunner(
        MonitoringMain(research.engine, h.monitoring, h.decisions.cap, research.redactor)
    )
    restarted.runtime.recover(datetime.now(UTC))
    child = h.child()
    claim = restarted.runtime.claim(child, datetime.now(UTC))
    assert claim is not None
    restarted.runtime.publish(claim, datetime.now(UTC))
    restarted.runtime.recover(datetime.now(UTC))
    result = restarted.status(run)
    assert result["business_completed"]
    assert restarted.advance(run, BUDGET, 2) == result


def test_portfolio_update_cannot_cross_child_freeze_commit_fence(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(research, monkeypatch)
    run = h.parent()
    fill = h.ledger.fill()
    update = accounting(
        h.ledger.identity, "AUTO", fill=fill["execution_ref"], kind="BOOK_FILL", version=0
    )
    # Prepare the ordinary accounting run before racing its publication with child admission.
    update_run = h.ledger.admit(update)
    update_claim = h.ledger.runtime.claim(update_run, datetime.now(UTC))
    assert update_claim is not None
    frozen, release, writer_started = Event(), Event(), Event()

    def pause(
        c: Connection, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO workflow.runs" in statement and isinstance(params, dict):
            spec = json.loads(params.get("spec", "{}"))
            if spec.get("definition") == DECISION_DEF:
                frozen.set()
                if not release.wait(20):
                    raise RuntimeError("Timed out waiting for TEST commit release")

    def writer() -> None:
        writer_started.set()
        h.ledger.runtime.publish(update_claim, datetime.now(UTC))
        h.ledger.runtime.complete(update_claim, datetime.now(UTC))

    event.listen(research.engine, "before_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            child = pool.submit(h.child)
            assert frozen.wait(20)
            booked = pool.submit(writer)
            assert writer_started.wait(20)
            try:
                # Actual PostgreSQL reports the waiting accounting publisher;
                # a completed writer here would violate the commit fence.
                waiting = 0
                deadline = monotonic() + 5
                while not waiting and monotonic() < deadline:
                    with research.engine.connect() as c:
                        waiting = int(
                            c.scalar(
                                text("""SELECT count(*) FROM pg_locks l
                        JOIN pg_stat_activity a ON a.pid=l.pid
                        WHERE l.locktype='advisory' AND NOT l.granted
                        AND a.datname=current_database() AND a.usename=current_user""")
                            )
                            or 0
                        )
                    if not waiting:
                        sleep(0.01)
                assert waiting >= 1
                assert not booked.done()
            finally:
                release.set()
            assert child.result(timeout=20)
            booked.result(timeout=20)
    finally:
        release.set()
        event.remove(research.engine, "before_cursor_execute", pause)
    assert h.runner.advance(run, BUDGET, 2)["business_completed"]
