"""Real Owner two-intent BUY chain. Every future instant is an explicit TEST clock."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from threading import Barrier, Event, current_thread
from typing import Any, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from tests.test_execution_assessment import parameters
from tests.test_market_integration import Harness as MarketHarness
from tests.test_market_reference import values
from tests.test_pcr_integration import Harness as PlanHarness
from tests.test_portfolio_ledger_integration import command as accounting_command
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from tests.test_target_opening_fill_integration import Harness as FillHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.approval.contracts import DEFINITION as APPROVAL_DEF
from trading_system.approval.contracts import OPERATION as APPROVAL_OP
from trading_system.de.market_contracts import DEFINITION as MARKET_DEF
from trading_system.de.market_contracts import OPERATION as MARKET_OP
from trading_system.de.opening.infrastructure import DEFINITION as OPEN_DEF
from trading_system.de.opening.infrastructure import OPERATION as OPEN_OP
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.execution.fill_contracts import DEFINITION as FILL_DEF
from trading_system.execution.fill_contracts import OPERATION as FILL_OP
from trading_system.governance.approval.infrastructure import (
    ApprovalPolicyStore,
    ReplanningApprovalPolicyStore,
)
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.governance.execution_policy import METHOD as EXEC_METHOD
from trading_system.governance.execution_policy import ExecutionParameters
from trading_system.governance.portfolio_policy import PortfolioConstraintParameters
from trading_system.governance.target_approval_policy import (
    REPLANNING_METHOD,
    ReplanningApprovalParameters,
)
from trading_system.pcr.contracts import DEFINITION as PLAN_DEF
from trading_system.pcr.contracts import OPERATION as PLAN_OP
from trading_system.platform.local_operator import local_principal
from trading_system.portfolio.accounting_contracts import DEFINITION as ACCOUNTING_DEF
from trading_system.portfolio.accounting_contracts import OPERATION as ACCOUNTING_OP
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.portfolio.planning.infrastructure import PlanningStore
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def test_policy_read_fences_allow_reverse_family_order(research: ResearchHarness) -> None:
    """Independent Runs share policies; read fences must not deadlock each other."""
    pcr = PlanHarness(research)
    _, portfolio_ref = pcr.policy()
    execution = ExecutionPolicyStore(research.engine, research.cas, "TEST", research.redactor)
    version = str(uuid4())
    execution.register(
        version, ExecutionParameters.model_validate(parameters()), method=EXEC_METHOD, **ACTOR
    )
    execution.approve_test(version, **ACTOR)
    head = execution.head()
    assert head is not None
    execution_ref = execution.activate_test(version, expected_generation=head.generation, **ACTOR)
    barrier = Barrier(2)

    def read_both(reverse: bool) -> None:
        with research.engine.begin() as c:
            if reverse:
                execution.read_execution(c, execution_ref)
            else:
                pcr.policies.read_portfolio(c, portfolio_ref)
            barrier.wait(timeout=30)
            if reverse:
                pcr.policies.read_portfolio(c, portfolio_ref)
            else:
                execution.read_execution(c, execution_ref)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(read_both, reverse) for reverse in (False, True)]
        for future in futures:
            future.result(timeout=60)

    # Shared read fences must still prevent revocation until consumer commit.
    # A TEST-only bounded lock timeout makes the refusal deterministic, without sleeps.
    def bounded_writer(c: Any) -> None:
        if current_thread().name.startswith("policy-revoker"):
            c.exec_driver_sql("SET LOCAL lock_timeout='200ms'")

    event.listen(research.engine, "begin", bounded_writer)
    try:
        with research.engine.begin() as c:
            execution.read_execution(c, execution_ref)
            with ThreadPoolExecutor(1, thread_name_prefix="policy-revoker") as pool:
                pending = pool.submit(
                    execution.revoke_test, version, expected_generation=head.generation + 1, **ACTOR
                )
                with pytest.raises(OperationalError, match="lock timeout"):
                    pending.result(timeout=10)
    finally:
        event.remove(research.engine, "begin", bounded_writer)
    active = execution.head()
    assert active is not None and active.generation == head.generation + 1
    execution.revoke_test(version, expected_generation=active.generation, **ACTOR)
    with research.engine.begin() as c:
        with pytest.raises(ValueError, match="Revoked"):
            execution.read_execution(c, execution_ref)
        assert (
            execution.read_execution(c, execution_ref, historical=True)["policy_snapshot_ref"]
            == execution_ref
        )


def finish(
    h: ResearchHarness, cap: Any, definition: str, operation: str, cmd: dict[str, Any]
) -> tuple[PostgresRuntime, str]:
    store = PostgresRuntime(
        h.engine, "TEST", definitions=frozenset({definition}), capabilities={operation: cap}
    )
    run = store.admit_operation(str(uuid4()), definition, operation, cmd, BUDGET, h.clock.now())
    claim = store.claim(run, h.clock.now())
    assert claim is not None
    store.publish(claim, h.clock.now())
    store.complete(claim, h.clock.now())
    assert store.status(run)["state"] == "SUCCEEDED"
    return store, run


class Chain(FillHarness):
    def __init__(self, h: ResearchHarness, patch: pytest.MonkeyPatch, path: str) -> None:
        self.h, self.patch, self.path = h, patch, path
        self.pcr = PlanHarness(h)
        # This helper only publishes a fresh explicit Decision, market and Genesis;
        # it has not constructed a Plan. The formal new Run is enrolled first.
        self.pc, _ = self.pcr.command()
        self.identity = self.pc["state_ref"]["object_id"]
        self.openings = OpeningStore(h.engine, h.cas, "TEST")
        self.policies = ExecutionPolicyStore(h.engine, h.cas, "TEST", h.redactor)
        ev = str(uuid4())
        self.policies.register(
            ev,
            ExecutionParameters.model_validate(
                parameters(
                    fee_rate="0.0003",
                    tax_rate="0.001",
                    max_data_age_seconds="300",
                    max_price_movement_fraction="0.05",
                )
            ),
            method=EXEC_METHOD,
            **ACTOR,
        )
        self.policies.approve_test(ev, **ACTOR)
        head = self.policies.head()
        assert head is not None
        self.execution_policy = self.policies.activate_test(
            ev, expected_generation=head.generation, **ACTOR
        )
        self.approvals = ApprovalStore(
            h.engine,
            h.cas,
            "TEST",
            self.pcr.cap,
            ApprovalPolicyStore(h.engine, h.cas, "TEST", h.redactor),
            h.redactor,
            calendars=self.pcr.market,
        )
        self.fills = FillStore(
            h.engine, "TEST", self.approvals, self.openings, self.policies, h.redactor
        )
        self.accounting = AccountingStore(
            h.engine,
            "TEST",
            self.fills,
            self.pcr.market,
            h.redactor,
            self.pcr.portfolio,
            self.pcr.cap,
        )
        cmd = accounting_command(self.identity, path)
        finish(h, self.accounting, ACCOUNTING_DEF, ACCOUNTING_OP, cmd)
        self.v0 = self.accounting.result(cmd["command_id"])["state"]
        self.planning = PlanningStore(h.engine, self.pcr.portfolio, self.pcr.market, self.fills)
        self.pcr.cap.planning, self.pcr.cap.execution_policies = self.planning, self.policies
        self.now = datetime.now(UTC) + timedelta(minutes=2)
        patch.setattr(self.planning, "_now", lambda c: self.now)
        patch.setattr(self.pcr.market, "_now", lambda c: self.now)
        patch.setattr(self.pcr.cap, "_now", lambda c: self.now)
        patch.setattr(self.accounting, "_now", lambda c: self.now)
        self.clock(self.now)
        self.oruntime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({OPEN_DEF}),
            capabilities={OPEN_OP: self.openings},
        )
        self.runtime = PostgresRuntime(
            h.engine, "TEST", definitions=frozenset({FILL_DEF}), capabilities={FILL_OP: self.fills}
        )
        mr = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({MARKET_DEF}),
            capabilities={MARKET_OP: self.pcr.market},
        )
        self.market_harness = MarketHarness(h.engine, self.pcr.market, mr)
        with h.engine.begin() as c:
            self.original_market = self.pcr.market.read_snapshot(c, self.pc["market_ref"])
        start = self.now.astimezone(ZoneInfo("Asia/Shanghai")).date()
        # All OPEN entries are explicit SYNTHETIC data, not inferred exchange days.
        cal = {
            "kind": "CALENDAR",
            "venue": "SYNTHETIC",
            "timezone": "Asia/Shanghai",
            "start": start.isoformat(),
            "end": (start + timedelta(days=10)).isoformat(),
            "sessions": [
                {"day": (start + timedelta(days=i)).isoformat(), "status": "OPEN"}
                for i in range(11)
            ],
        }
        self.calendar_ref = self.market_harness.ingest(
            self.market_harness.record("CALENDAR", data=cal)
        )
        # Explicit opt-in portfolio policy uses unchanged 10%/90% parameters.
        version = str(uuid4())
        self.pcr.policies.register(
            version,
            PortfolioConstraintParameters.model_validate(
                {
                    "provenance": "SYNTHETIC_TEST",
                    "operator": "TEST:nonzero",
                    "declaration": "SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY",
                    "max_instrument_fraction": "0.10",
                    "max_risk_asset_fraction": "0.10",
                    "min_cash_fraction": "0.90",
                }
            ),
            method="portfolio-constraint-replanning@2",
            **ACTOR,
        )
        self.pcr.policies.approve_test(version, **ACTOR)
        ph = self.pcr.policies.head()
        assert ph is not None
        self.constraint_policy = self.pcr.policies.activate_test(
            version, expected_generation=ph.generation, **ACTOR
        )

    def market(self) -> dict[str, Any]:
        day = self.now.astimezone(ZoneInfo("Asia/Shanghai")).date()
        data = values()["DAILY_BAR"]
        observed = (self.now - timedelta(seconds=1)).replace(microsecond=0)
        data.update(
            trade_date=day.isoformat(),
            market_at=observed.isoformat(),
            close="12.005",
            open="12.005",
            amount="312.130",
        )
        record = self.market_harness.record("DAILY_BAR", data=data).model_dump(mode="json")
        for field in ("published_at", "available_at", "first_observed_at"):
            record["provenance"][field] = observed.isoformat()
        bar = self.market_harness.ingest(
            type(self.market_harness.record("DAILY_BAR")).model_validate(record)
        )
        cmd = {
            **self.original_market["snapshot"]["input"],
            "bar_ref": bar,
            "calendar_ref": self.calendar_ref,
            "trade_date": day.isoformat(),
            "requested_as_of": self.now.isoformat(),
            "cutoff_at": self.now.isoformat(),
        }
        return cast(dict[str, Any], self.market_harness.run(cmd)[1]["snapshot_ref"])

    def new_plan(self, version: int, previous_plan: int) -> dict[str, Any]:
        # Fresh, independent explicit intent through the real Decision Owner.
        dc, _ = self.pcr.decision.command(necessity="NOT_REQUIRED")
        dc["expires_at"] = (self.now + timedelta(days=5)).isoformat()
        dc["candidate"]["expires_at"] = dc["expires_at"]
        dr = self.pcr.decision.admit(dc)
        from trading_system.workflow.application import Runtime

        Runtime(self.pcr.decision.runtime).tick(dr, self.h.clock.now(), Event())
        proposal = self.pcr.decision.cap.result(dc["decision_id"])["proposal"]["proposal_ref"]
        market = self.market()
        state = {"object_id": self.identity, "version": version}
        snapshot = self.planning.create(state, market, self.now)
        cmd = {
            **self.pc,
            "contract_version": "pcr.construct@2",
            "method": "pcr.single-buy-replanning@2",
            "plan_id": str(uuid4()),
            "candidate_ref": proposal,
            "market_ref": market,
            "state_ref": state,
            "planning_snapshot_ref": snapshot,
            "execution_policy_ref": self.execution_policy,
            "policy_snapshot_ref": self.constraint_policy,
            "expected_base_version": {
                "portfolio_state_version": version,
                "plan_version": previous_plan,
            },
            "as_of": self.now.isoformat(),
        }
        self.plan_command = cmd
        finish(self.h, self.pcr.cap, PLAN_DEF, PLAN_OP, cmd)
        self.plan = self.pcr.cap.result(
            {"object_id": cmd["plan_id"], "version": str(previous_plan + 1)}
        )
        return self.plan

    def approve(self) -> dict[str, Any]:
        registry = ReplanningApprovalPolicyStore(self.h.engine, self.h.cas, "TEST", self.h.redactor)
        binding = {
            "plan_ref": self.plan["plan_ref"],
            "action_ref": self.plan["actions"][0]["action_ref"],
            "state_ref": self.plan["state_ref"],
        }
        params = ReplanningApprovalParameters.model_validate_json(
            json.dumps(
                {
                    "provenance": "SYNTHETIC_TEST",
                    "declaration": "ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY",
                    "local_principal": local_principal(),
                    "auto_allowlist": [binding],
                    "authorization_model": "approval.replanning-opening-authorization@3",
                    "calendar_ref": self.calendar_ref,
                    "timezone": "Asia/Shanghai",
                    "opening_time": "09:30:00",
                    "exclusive_cutoff_time": "09:35:00",
                }
            )
        )
        v = str(uuid4())
        registry.register(v, params, method=REPLANNING_METHOD, **ACTOR)
        registry.approve_test(v, **ACTOR)
        ph = registry.head()
        assert ph is not None
        policy = registry.activate_test(v, expected_generation=ph.generation, **ACTOR)
        cmd = {
            "contract_version": "approval.decide@2",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "decision_id": str(uuid4()),
            "path": self.path,
            **binding,
            "policy_snapshot_ref": policy,
            "display_ref": None,
            "disposition": None,
        }
        if self.path == "HUMAN":
            cmd["display_ref"] = self.approvals.displays.display(
                self.plan["plan_ref"], lambda value: None
            )["display_ref"]
            cmd["disposition"] = "APPROVE"
        finish(self.h, self.approvals, APPROVAL_DEF, APPROVAL_OP, cmd)
        self.ac = cmd
        self.decision = self.approvals.result(cmd["decision_id"])
        self.auth = self.decision["authorization"]
        assert self.auth is not None
        self.target = datetime.fromisoformat(self.auth["valid_from"])
        self.cutoff = datetime.fromisoformat(self.auth["expires_at"])
        return cast(dict[str, Any], self.auth)

    def buy(self) -> dict[str, Any]:
        ref = self.publish_source()
        self.now = self.target + timedelta(seconds=3)
        self.clock(self.now)
        cmd = {**self.command(ref), "contract_version": "execution.target-opening-fill@2"}
        result = self.finish(cmd)
        assert result["fill_count"] == 1, result
        return result

    def book(self, fill: dict[str, Any], version: int) -> dict[str, Any]:
        self.now += timedelta(seconds=1)
        cmd = accounting_command(
            self.identity, self.path, fill=fill["execution_ref"], kind="BOOK_FILL", version=version
        )
        finish(self.h, self.accounting, ACCOUNTING_DEF, ACCOUNTING_OP, cmd)
        return self.accounting.result(cmd["command_id"])


@pytest.mark.parametrize("path", ["HUMAN", "AUTO"])
def test_two_independent_buy_intents_owner_state_v2_rebuild(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    h = Chain(research, monkeypatch, path)

    class UnknownExposure:
        def operational(self, transaction: object, identity: str) -> dict[str, Any]:
            return {"status": "UNKNOWN"}

    with monkeypatch.context() as patch:
        patch.setattr(h.planning, "effects", UnknownExposure())
        with pytest.raises(ValueError, match="UNKNOWN_EXPOSURE"):
            h.planning.create(h.v0["state_ref"], h.pc["market_ref"], h.now)
    first = h.new_plan(0, 0)
    first_auth = deepcopy(h.approve())
    with pytest.raises(ValueError, match="KNOWN_PENDING_EXPOSURE"):
        h.planning.create(first["state_ref"], first["market_ref"], h.now)
    fill1 = h.buy()
    with research.engine.begin() as c:
        before = c.scalar(
            text("SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'")
        )
        wrong_state = {"object_id": str(uuid4()), "version": 0}
        with pytest.raises(ValueError, match="binding required"):
            h.approvals.fence(c, wrong_state, decision_ref=h.decision["decision_ref"])
        with pytest.raises(ValueError, match="binding required"):
            h.pcr.cap.fence(c, wrong_state, plan_ref=first["plan_ref"])
        with pytest.raises(ValueError, match="another Run"):
            h.fills.read_fill(
                c, fill1["execution_ref"], portfolio_run_id=str(wrong_state["object_id"])
            )
        assert (
            c.scalar(
                text(
                    "SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid() "
                    "AND locktype='advisory'"
                )
            )
            == before
        )
    with pytest.raises(ValueError, match="PENDING_LEDGER"):
        h.planning.create(first["state_ref"], first["market_ref"], h.now)
    v1 = h.book(fill1, 0)["state"]
    with research.engine.begin() as c, pytest.raises(WorkflowConflict, match="advanced"):
        h.pcr.cap.approval_input(c, first["plan_ref"])
    second = h.new_plan(1, 1)
    # Freeze another request on exact V1 before the second approval/effect.
    # It has no new authority; publishing after V2 must reject its original base.
    pending = {
        **h.plan_command,
        "plan_id": str(uuid4()),
        "expected_base_version": {"portfolio_state_version": 1, "plan_version": 2},
    }
    plan_runtime = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({PLAN_DEF}),
        capabilities={PLAN_OP: h.pcr.cap},
    )
    pending_run = plan_runtime.admit_operation(
        str(uuid4()), PLAN_DEF, PLAN_OP, pending, BUDGET, research.clock.now()
    )
    pending_claim = plan_runtime.claim(pending_run, research.clock.now())
    assert pending_claim is not None
    second_auth = h.approve()
    assert first["candidate_ref"] != second["candidate_ref"]
    assert first_auth["authorization_ref"] != second_auth["authorization_ref"]
    assert second_auth["state_ref"]["version"] == 1
    fill2 = h.buy()
    h.now += timedelta(seconds=1)
    second_book = accounting_command(
        h.identity, path, fill=fill2["execution_ref"], kind="BOOK_FILL", version=1
    )
    ar = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({ACCOUNTING_DEF}),
        capabilities={ACCOUNTING_OP: h.accounting},
    )
    booking = ar.admit_operation(
        str(uuid4()), ACCOUNTING_DEF, ACCOUNTING_OP, second_book, BUDGET, research.clock.now()
    )
    claim = ar.claim(booking, research.clock.now())
    assert claim is not None

    def fail_outbox(
        c: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO portfolio.accounting_outbox" in statement:
            raise RuntimeError("SYNTHETIC second Fill rollback")

    event.listen(research.engine, "before_cursor_execute", fail_outbox)
    try:
        with pytest.raises(RuntimeError, match="second Fill rollback"):
            ar.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail_outbox)
    assert h.pcr.portfolio.result(v1["state_ref"]) == v1
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT version FROM portfolio.accounting_heads WHERE run_id=:id"),
                {"id": h.identity},
            )
            == 1
        )
    barrier = Barrier(2)

    def advance_state() -> str:
        barrier.wait(timeout=30)
        return ar.publish(claim, research.clock.now())

    def publish_old_plan() -> Exception:
        barrier.wait(timeout=30)
        try:
            plan_runtime.publish(pending_claim, research.clock.now())
        except (WorkflowConflict, ValueError) as exc:
            return exc
        raise AssertionError("Old planning published during a pending/committed State effect")

    with ThreadPoolExecutor(2) as pool:
        state_future, plan_future = pool.submit(advance_state), pool.submit(publish_old_plan)
        assert state_future.result(timeout=60) == second_book["command_id"]
        refusal = plan_future.result(timeout=60)
        assert "advanced" in str(refusal) or "PENDING_LEDGER" in str(refusal)
    ar.recover(research.clock.now())  # omit complete, reconcile exact prior publication
    assert ar.status(booking)["state"] == "SUCCEEDED"
    v2 = h.accounting.result(second_book["command_id"])["state"]
    with pytest.raises(WorkflowConflict, match="advanced"):
        plan_runtime.publish(pending_claim, research.clock.now())
    with research.engine.begin() as c, pytest.raises(WorkflowConflict, match="advanced"):
        h.approvals.authorize(
            c, h.ac["decision_id"], h.command(fill2["fill"]["opening_ref"])["expected"]
        )
    # A different request for the same original Fill returns the original effect.
    repeated = {**second_book, "command_id": str(uuid4())}
    finish(research, h.accounting, ACCOUNTING_DEF, ACCOUNTING_OP, repeated)
    assert h.accounting.result(repeated["command_id"])["state"] == v2
    wrong_mode = {
        **h.command(fill2["fill"]["opening_ref"]),
        "contract_version": "execution.target-opening-fill@2",
    }
    wrong_mode["expected"] = deepcopy(wrong_mode["expected"])
    wrong_mode["expected"]["mode"]["portfolio_mode"] = "REAL"
    with pytest.raises(ValueError, match="Exact Authorization"):
        h.admit(wrong_mode)
    # Actual Owner V2, legal fresh mark and explicit new intent, but no remaining lot.
    with pytest.raises(ValueError, match="whole lot|headroom"):
        h.new_plan(2, 2)
    assert v2["state_ref"]["version"] == 2
    assert h.pcr.portfolio.result(v2["state_ref"]) == v2
    assert h.pcr.portfolio.result(h.v0["state_ref"]) == h.v0
    held = next(iter(v2["positions"].values()))
    assert held["shares"] == fill1["fill"]["shares"] + fill2["fill"]["shares"]
    expense = sum(
        Fraction(f["fill"]["costs"]["notional"]) + Fraction(f["fill"]["costs"]["total_cost"])
        for f in (fill1, fill2)
    )
    cash, mv = Fraction(v2["confirmed_cash"]), held["shares"] * Fraction(fill2["fill"]["price"])
    assert cash == 1000000 - expense
    assert mv * 10 <= cash + mv and cash * 10 >= (cash + mv) * 9
    assert Fraction(held["total_cost"]) == expense
    assert Fraction(second["actions"][0]["economic_target"]["planning_market_value"]) != Fraction(
        next(iter(v1["positions"].values()))["total_cost"]
    )
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM portfolio.accounting_receipts WHERE run_id=:id"),
                {"id": h.identity},
            )
            == 2
        )
