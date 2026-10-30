"""T16 actual Owner chain, immutable Run isolation and atomic posting/recovery."""

import json
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from fractions import Fraction
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from tests.test_execution_assessment import parameters
from tests.test_pcr_integration import Harness as PlanHarness
from tests.test_research_integration import BUDGET, ResearchHarness
from tests.test_target_opening_fill_integration import Harness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.portfolio.accounting_contracts import (
    ACCOUNTING_POLICY,
    DEFINITION,
    OPERATION,
    SETTLEMENT_POLICY,
)
from trading_system.portfolio.contracts import DEFINITION as GENESIS_DEF
from trading_system.portfolio.contracts import OPERATION as GENESIS_OP
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.portfolio.projection import canonical_postings, money, sellability
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


@pytest.fixture(params=["UTC", "Asia/Shanghai"])
def db_timezone(research: ResearchHarness, request: pytest.FixtureRequest) -> Iterator[str]:
    zone = str(request.param)

    def begin(c: Any) -> None:
        c.exec_driver_sql("SET LOCAL TIME ZONE '" + zone + "'")

    event.listen(research.engine, "begin", begin)
    try:
        with research.engine.begin() as c:
            assert c.scalar(text("SHOW timezone")) == zone
        yield zone
    finally:
        event.remove(research.engine, "begin", begin)


def command(
    run: str,
    path: str,
    *,
    fill: dict[str, Any] | None = None,
    kind: str = "OPEN",
    version: int = -1,
) -> dict[str, Any]:
    return {
        "contract_version": DEFINITION,
        "applicability": "SYNTHETIC_TEST_ONLY",
        "command_id": str(uuid4()),
        "kind": kind,
        "portfolio_run_id": run,
        "approval_path": path,
        "accounting_policy": ACCOUNTING_POLICY,
        "settlement_policy": SETTLEMENT_POLICY,
        "expected_version": version,
        "fill_ref": fill,
        "target_event_id": None,
        "reason": "SYNTHETIC T16 adopted rules",
    }


class LedgerHarness:
    def __init__(
        self, h: ResearchHarness, patch: pytest.MonkeyPatch, path: str = "AUTO", tail: int = 7
    ) -> None:
        # OPEN needs no execution source. Its dependency ports are used only for BOOK_FILL.
        self.h, self.patch, self.identity, self.path = h, patch, str(uuid4()), path
        self.genesis = PortfolioStore(h.engine, "TEST")
        self.cap = AccountingStore(
            h.engine, "TEST", self, self, h.redactor, self.genesis, PlanHarness(h).cap
        )
        self.runtime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: self.cap},
        )
        self.create_genesis(self.identity)
        self.open_command = command(self.identity, path)
        opened = self.finish(self.open_command)
        self.v0 = opened["state"]
        self.execution = Harness(
            h,
            patch,
            portfolio_ref=opened["state_ref"],
            path=path,
            calendar_tail=tail,
            execution_parameters=parameters(
                fee_rate="0.0003", tax_rate="0.001", max_data_age_seconds="300"
            ),
        )
        self.cap.fills, self.cap.calendars = self.execution.fills, self.execution.pcr.market

    def read_fill(
        self, transaction: object, ref: dict[str, Any], *, portfolio_run_id: str | None = None
    ) -> dict[str, Any]:
        raise AssertionError("OPEN never reads a Fill")

    def read_calendar(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("OPEN never reads a calendar")

    def create_genesis(self, identity: str) -> None:
        store = PostgresRuntime(
            self.h.engine,
            "TEST",
            definitions=frozenset({GENESIS_DEF}),
            capabilities={GENESIS_OP: self.genesis},
        )
        run = store.admit_operation(
            str(uuid4()),
            GENESIS_DEF,
            GENESIS_OP,
            {
                "contract_version": GENESIS_DEF,
                "portfolio_run_id": identity,
                "environment": "TEST",
                "portfolio_mode": "SHADOW",
            },
            BUDGET,
            self.h.clock.now(),
        )
        Runtime(store).tick(run, self.h.clock.now(), Event())
        assert store.status(run)["state"] == "SUCCEEDED"

    def admit(self, cmd: dict[str, Any], key: str | None = None) -> str:
        return self.runtime.admit_operation(
            key or str(uuid4()), DEFINITION, OPERATION, cmd, BUDGET, self.h.clock.now()
        )

    def finish(self, cmd: dict[str, Any]) -> dict[str, Any]:
        run = self.admit(cmd)
        if cmd["kind"] == "OPEN":
            # This fresh request has no unknown commit. Do not recover unrelated
            # requests through the harness's not-yet-wired Execution dependency.
            claim = self.runtime.claim(run, self.h.clock.now())
            assert claim is not None
            self.runtime.publish(claim, self.h.clock.now())
            self.runtime.complete(claim, self.h.clock.now())
        else:
            Runtime(self.runtime).tick(run, self.h.clock.now(), Event())
        assert self.runtime.status(run)["state"] == "SUCCEEDED"
        return self.cap.result(cmd["command_id"])

    def fill(self) -> dict[str, Any]:
        h = self.execution
        cmd = h.command(h.publish_source())
        h.clock(h.target + timedelta(seconds=3))
        result = h.finish(cmd)
        assert result["fill"] is not None
        self.patch.setattr(self.cap, "_now", lambda c: h.target + timedelta(seconds=4))
        return result


class UnavailableFillPort:
    def read_fill(
        self, transaction: object, ref: dict[str, Any], *, portfolio_run_id: str | None = None
    ) -> dict[str, Any]:
        raise RuntimeError("SYNTHETIC source unavailable")


@pytest.mark.parametrize("path", ["HUMAN", "AUTO"])
def test_owner_chain_unique_ledger_state_rebuild_and_stale_v0(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    db_timezone: str,
) -> None:
    h = LedgerHarness(research, monkeypatch, path)
    original_v0 = deepcopy(h.v0)
    fill = h.fill()
    cmd = command(h.identity, path, fill=fill["execution_ref"], kind="BOOK_FILL", version=0)
    booked = h.finish(cmd)
    state = booked["state"]
    assert state["state_ref"]["version"] == 1
    assert state["approval_path"] == path
    costs = fill["fill"]["costs"]
    expected_cost = sum(Fraction(costs[k]) for k in ("notional", "fee", "tax"))
    assert Fraction(state["confirmed_cash"]) == 1000000 - expected_cost
    position = next(iter(state["positions"].values()))
    assert position["shares"] == fill["fill"]["shares"]
    assert Fraction(position["total_cost"]) == expected_cost
    assert sellability(position, fill["fill"]["market_at"]) == {"status": "KNOWN", "shares": 0}
    assert sellability(position, position["lots"][0]["unlock_at"])["shares"] == position["shares"]
    reader = PortfolioStore(research.engine, "TEST")
    assert reader.result({"object_id": h.identity, "version": 0}) == original_v0
    assert reader.result(booked["state_ref"]) == state
    with monkeypatch.context() as patch:
        patch.setattr(h.cap, "fills", UnavailableFillPort())
        assert h.cap.result(cmd["command_id"]) == booked
        with pytest.raises(RuntimeError, match="source unavailable"):
            h.admit({**cmd, "command_id": str(uuid4())})
    for entrypoint in ("portfolio-accounting-status", "portfolio-accounting-rebuild"):
        output = subprocess.run(
            [
                sys.executable,
                "-c",
                "from trading_system.cli import main; raise SystemExit(main())",
                entrypoint,
                "--run-id",
                booked["workflow_run_id"],
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert output.returncode == 0, output.stderr + output.stdout
        assert json.loads(output.stdout)["accounting"][0] == booked
    with research.engine.begin() as c, pytest.raises(WorkflowConflict, match="advanced"):
        reader.assert_current(c, {"object_id": h.identity, "version": 0})
    # Historical Authorization/Fill remains auditable; current consumption is refused.
    assert (
        h.execution.approvals.result(h.execution.ac["decision_id"])["authorization"]
        == h.execution.auth
    )
    with research.engine.begin() as c, pytest.raises(WorkflowConflict, match="advanced"):
        h.execution.approvals.authorize(
            c,
            h.execution.ac["decision_id"],
            h.execution.command(fill["fill"]["opening_ref"])["expected"],
        )
    h.execution.clock(h.execution.target + timedelta(seconds=5))
    refused = h.execution.finish(h.execution.command(fill["fill"]["opening_ref"]))
    assert refused["fill_count"] == 0
    duplicate = command(h.identity, path, fill=fill["execution_ref"], kind="BOOK_FILL", version=0)
    again = h.finish(duplicate)
    assert again["event_id"] == booked["event_id"] and again["state"] == state
    # A new key with the same command identity is a conflict, not a second request.
    with pytest.raises(WorkflowConflict, match="already admitted"):
        h.admit(cmd)
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM portfolio.accounting_receipts WHERE run_id=:id"),
                {"id": h.identity},
            )
            == 1
        )
        assert (
            c.scalar(
                text("SELECT count(*) FROM portfolio.accounting_events WHERE run_id=:id"),
                {"id": h.identity},
            )
            == 2
        )


def test_concurrent_duplicate_lost_completion_and_cross_path_refusal(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = LedgerHarness(research, monkeypatch)
    fill = h.fill()
    a = command(h.identity, "AUTO", fill=fill["execution_ref"], kind="BOOK_FILL", version=0)
    b = {**a, "command_id": str(uuid4())}
    runs = [h.admit(a), h.admit(b)]
    with ThreadPoolExecutor(2) as pool:
        claims = list(pool.map(lambda run: h.runtime.claim(run, h.h.clock.now()), runs))
    assert all(claim is not None for claim in claims)

    def publish(index: int) -> str:
        claim = claims[index]
        assert claim is not None
        return h.runtime.publish(claim, h.h.clock.now())

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(publish, [0, 1]))
    assert h.cap.result(a["command_id"])["event_id"] == h.cap.result(b["command_id"])["event_id"]
    # Deliberately omit complete: recovery reconciles the original publication.
    with monkeypatch.context() as patch:
        patch.setattr(h.cap, "fills", UnavailableFillPort())
        for run in runs:
            h.runtime.recover(h.h.clock.now())
            assert h.runtime.status(run)["state"] == "SUCCEEDED"
    wrong = {**a, "command_id": str(uuid4()), "approval_path": "HUMAN"}
    with pytest.raises(ValueError, match="path mismatch"):
        h.admit(wrong)
    # A second independent Owner Run cannot import this Fill.
    other = str(uuid4())
    h.create_genesis(other)
    h.finish(command(other, "HUMAN"))
    wrong.update(command_id=str(uuid4()), portfolio_run_id=other)
    with pytest.raises(ValueError, match="another Run"):
        h.admit(wrong)


@pytest.mark.parametrize("table", ["accounting_events", "accounting_heads", "accounting_outbox"])
def test_atomic_failure_rolls_back_then_same_request_recovers(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    table: str,
) -> None:
    h = LedgerHarness(research, monkeypatch)
    fill = h.fill()
    cmd = command(h.identity, "AUTO", fill=fill["execution_ref"], kind="BOOK_FILL", version=0)
    run = h.admit(cmd)
    claim = h.runtime.claim(run, h.h.clock.now())
    assert claim is not None

    def fail(
        c: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        if (
            "INSERT INTO portfolio." + table in statement
            or "UPDATE portfolio." + table in statement
        ):
            raise RuntimeError("SYNTHETIC publication failure")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="publication failure"):
            h.runtime.publish(claim, h.h.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    assert (
        PortfolioStore(research.engine, "TEST").result({"object_id": h.identity, "version": 0})
        == h.v0
    )
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT version FROM portfolio.accounting_heads WHERE run_id=:id"),
                {"id": h.identity},
            )
            == 0
        )
        assert (
            c.scalar(
                text("SELECT count(*) FROM portfolio.accounting_receipts WHERE run_id=:id"),
                {"id": h.identity},
            )
            == 0
        )
    h.runtime.publish(claim, h.h.clock.now())
    h.runtime.recover(h.h.clock.now())
    assert h.runtime.status(run)["state"] == "SUCCEEDED"
    assert h.cap.result(cmd["command_id"])["state_ref"]["version"] == 1


def test_original_fill_policy_correction_appends_and_retains_erroneous_history(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trading_system.portfolio.ledger import infrastructure as ledger_store

    h = LedgerHarness(research, monkeypatch)
    fill = h.fill()
    cmd = command(h.identity, "AUTO", fill=fill["execution_ref"], kind="BOOK_FILL", version=0)
    correct_function = canonical_postings

    def historical_bug(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        postings = correct_function(events)
        last = postings[events[-1]["id"]]
        last["cash_delta"] = money(Fraction(last["cash_delta"]) - 1)
        last["cost_delta"] = money(Fraction(last["cost_delta"]) + 1)
        return postings

    # Simulate an old writer's bookkeeping defect, through the real Owner publication.
    # No caller-chosen balance, fabricated Fill/State, SQL history update or new policy.
    with monkeypatch.context() as patch:
        patch.setattr(ledger_store, "canonical_postings", historical_bug)
        patch.setattr(ledger_store, "replacements", lambda events, target=None: [])
        erroneous = h.finish(cmd)
    correction = command(h.identity, "AUTO", kind="CORRECT", version=1)
    correction["target_event_id"] = erroneous["event_id"]
    corrected = h.finish(correction)
    assert corrected["state_ref"]["version"] == 2
    assert (
        Fraction(corrected["state"]["confirmed_cash"])
        == Fraction(erroneous["state"]["confirmed_cash"]) + 1
    )
    assert h.cap.result(cmd["command_id"]) == erroneous
    reader = PortfolioStore(research.engine, "TEST")
    assert reader.result(corrected["state_ref"]) == corrected["state"]
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM portfolio.accounting_receipts WHERE run_id=:id"),
                {"id": h.identity},
            )
            == 1
        )
    correction.update(command_id=str(uuid4()), expected_version=2)
    run = h.admit(correction)
    claim = h.runtime.claim(run, h.h.clock.now())
    assert claim is not None
    with pytest.raises(ValueError, match="already canonical"):
        h.runtime.publish(claim, h.h.clock.now())
