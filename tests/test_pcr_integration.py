"""Actual synthetic Decision/Market + Owner Genesis -> PC&R on PostgreSQL 18 TEST."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, NoResultFound

from tests.test_decision_integration import DecisionHarness
from tests.test_market_integration import Harness as MarketHarness
from tests.test_market_reference import values
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.market_contracts import DEFINITION as MARKET_DEF
from trading_system.de.market_contracts import OPERATION as MARKET_OP
from trading_system.governance.portfolio.infrastructure import PortfolioPolicyStore
from trading_system.governance.portfolio_policy import METHOD as POLICY_METHOD
from trading_system.governance.portfolio_policy import PortfolioConstraintParameters
from trading_system.pcr.application import construct
from trading_system.pcr.contracts import DEFINITION, METHOD, OPERATION
from trading_system.pcr.infrastructure import PlanStore, parse
from trading_system.platform.cas import IntegrityError
from trading_system.portfolio.contracts import DEFINITION as GENESIS_DEF
from trading_system.portfolio.contracts import OPERATION as GENESIS_OP
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration
PUBLISHED_TABLES = (
    "targets",
    "assessments",
    "evaluations",
    "plans",
    "actions",
    "publications",
    "outbox",
)


class Harness:
    def __init__(self, h: ResearchHarness) -> None:
        self.h = h
        self.decision = DecisionHarness(h)
        self.market = MarketCapability(h.cas, "TEST")
        self.portfolio = PortfolioStore(h.engine, "TEST")
        self.policies = PortfolioPolicyStore(h.engine, h.cas, "TEST", h.redactor)
        self.cap = PlanStore(
            h.engine,
            h.cas,
            "TEST",
            self.decision.cap,
            self.market,
            self.portfolio,
            self.policies,
            h.redactor,
        )
        self.runtime = PostgresRuntime(
            h.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: self.cap},
        )

    def policy(self) -> tuple[str, dict[str, Any]]:
        version = str(uuid4())
        self.policies.register(
            version,
            PortfolioConstraintParameters.model_validate(
                {
                    "provenance": "SYNTHETIC_TEST",
                    "operator": "TEST:adopted-t12",
                    "declaration": "SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY",
                    "max_instrument_fraction": "0.10",
                    "max_risk_asset_fraction": "0.10",
                    "min_cash_fraction": "0.90",
                }
            ),
            method=POLICY_METHOD,
            **ACTOR,
        )
        self.policies.approve_test(version, **ACTOR)
        head = self.policies.head()
        assert head is not None
        return version, self.policies.activate_test(
            version, expected_generation=head.generation, **ACTOR
        )

    def command(self, direction: str = "BUY") -> tuple[dict[str, Any], str]:
        value, _ = self.decision.command(necessity="NOT_REQUIRED")
        value["candidate"]["direction"] = direction
        run = self.decision.admit(value)
        Runtime(self.decision.runtime).tick(run, self.h.clock.now(), Event())
        candidate_ref = self.decision.cap.result(value["decision_id"])["proposal"]["proposal_ref"]
        market_runtime = PostgresRuntime(
            self.h.engine,
            "TEST",
            definitions=frozenset({MARKET_DEF}),
            capabilities={MARKET_OP: self.market},
        )
        market = MarketHarness(self.h.engine, self.market, market_runtime)
        market_command = market.chain()
        # T05's broad DTO fixture is not tick-aligned. T12 publishes a new exact
        # synthetic member, leaving all original fixtures and rows unchanged.
        aligned = values()["DAILY_BAR"]
        aligned.update(close="12.005", amount="312.130")  # .007 * 1715
        market_command["bar_ref"] = market.ingest(market.record("DAILY_BAR", data=aligned))
        cutoff = market.now().isoformat()
        market_command.update(requested_as_of=cutoff, cutoff_at=cutoff)
        _, quote = market.run(market_command)
        portfolio_id = str(uuid4())
        genesis_runtime = PostgresRuntime(
            self.h.engine,
            "TEST",
            definitions=frozenset({GENESIS_DEF}),
            capabilities={GENESIS_OP: self.portfolio},
        )
        genesis_run = genesis_runtime.admit_operation(
            str(uuid4()),
            GENESIS_DEF,
            GENESIS_OP,
            {
                "contract_version": "portfolio.genesis@1",
                "portfolio_run_id": portfolio_id,
                "environment": "TEST",
                "portfolio_mode": "SHADOW",
            },
            BUDGET,
            self.h.clock.now(),
        )
        Runtime(genesis_runtime).tick(genesis_run, self.h.clock.now(), Event())
        assert genesis_runtime.status(genesis_run)["state"] == "SUCCEEDED"
        version, policy_ref = self.policy()
        return {
            "contract_version": "pcr.construct@1",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "plan_id": str(uuid4()),
            "candidate_ref": candidate_ref,
            "market_ref": quote["snapshot_ref"],
            "state_ref": {"object_id": portfolio_id, "version": 0},
            "policy_snapshot_ref": policy_ref,
            "expected_base_version": {"portfolio_state_version": 0, "plan_version": 0},
            "declaration": {
                "kind": "SYNTHETIC_OPERATOR_ASSERTION",
                "actor": "TEST:operator",
                "input_acceptance": "SYNTHETIC_ENGINEERING_ONLY",
                "operational_exposure": "NONE_CONFIRMED",
            },
            "method": METHOD,
            "as_of": self.h.clock.now().isoformat(),
        }, version

    def admit(self, value: dict[str, Any], key: str | None = None) -> str:
        return self.runtime.admit_operation(
            key or str(uuid4()), DEFINITION, OPERATION, value, BUDGET, self.h.clock.now()
        )

    def finish(self, run: str) -> dict[str, Any]:
        Runtime(self.runtime).tick(run, self.h.clock.now(), Event())
        assert self.runtime.status(run)["state"] == "SUCCEEDED"
        return self.cap.inspect(run)[0]

    def counts(self, plan: str) -> list[int]:
        with self.h.engine.connect() as c:
            return [
                int(
                    c.scalar(
                        text(
                            f"SELECT count(*) FROM pcr.{table} WHERE "
                            + (
                                "id=:id"
                                if table == "plans"
                                else "id=:id"
                                if table in {"targets", "assessments", "evaluations"}
                                else "plan_id=:id"
                            )
                        ),
                        {
                            "id": plan
                            + {
                                "targets": ":target",
                                "assessments": ":risk",
                                "evaluations": ":evaluation",
                            }.get(table, "")
                        },
                    )
                    or 0
                )
                for table in PUBLISHED_TABLES
            ]


def test_actual_chain_closure_atomic_actions_and_exact_replay(research: ResearchHarness) -> None:
    h = Harness(research)
    command, _ = h.command()
    with research.engine.connect() as c:
        model_count = c.scalar(text("SELECT count(*) FROM model.calls"))
    result = h.finish(h.admit(command))
    target = result["target"]["economic_target"]
    price, lot = Decimal(target["price"]), target["buy_lot_shares"]
    assert target["shares"] == int(Decimal("100000") // (price * lot)) * lot
    assert Decimal(target["target_notional"]) <= Decimal("100000")
    assert Decimal(target["remaining_cash"]) >= Decimal("900000")
    assert Decimal(target["target_notional"]) + price * lot > Decimal("100000")
    assert h.counts(command["plan_id"]) == [1] * 7
    assert result["owner"] == "pcr" and result["execution_authority"] is False
    assert result["upstream_status"]["readiness"] == "UNKNOWN"
    assert result["actions"][0]["economic_target"] == target
    assert result["actions"][0]["scope"]["shares"] == target["shares"]
    assert h.cap.result(result["plan_ref"]) == result
    assert Harness(research).cap.result(result["plan_ref"]) == result
    assert h.portfolio.result(command["state_ref"])["confirmed_cash"] == "1000000.00"
    with research.engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM model.calls")) == model_count
    with pytest.raises(NoResultFound):
        h.cap.result({**result["plan_ref"], "version": "2"})


def test_duplicate_intake_and_content_conflict(research: ResearchHarness) -> None:
    h = Harness(research)
    command, _ = h.command()
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: h.admit(command, key), range(2)))
    assert runs[0] == runs[1]
    with pytest.raises(WorkflowConflict):
        h.admit({**command, "plan_id": str(uuid4())}, key)
    result = h.finish(runs[0])
    assert h.admit(command, key) == runs[0]
    assert h.cap.result(result["plan_ref"]) == result
    assert h.counts(command["plan_id"]) == [1] * 7


def test_stale_expected_base_rejected_at_atomic_publication(research: ResearchHarness) -> None:
    h = Harness(research)
    command, _ = h.command()
    other = {**command, "plan_id": str(uuid4())}
    first, second = h.admit(command), h.admit(other)
    a, b = (
        h.runtime.claim(first, research.clock.now()),
        h.runtime.claim(second, research.clock.now()),
    )
    assert a is not None and b is not None
    # Both attempts hold the same exact State V0 and previous Plan version zero.
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(h.runtime.publish, claim, research.clock.now()) for claim in (a, b)]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(future.result(timeout=15))
            except WorkflowConflict as error:
                outcomes.append(str(error))
    assert sum(value in {command["plan_id"], other["plan_id"]} for value in outcomes) == 1
    assert sum("Stale ExpectedBaseVersion" in value for value in outcomes) == 1
    assert sorted([h.counts(command["plan_id"]), h.counts(other["plan_id"])]) == [[0] * 7, [1] * 7]


def test_new_policy_and_plan_versions_preserve_frozen_history(research: ResearchHarness) -> None:
    h = Harness(research)
    command, _ = h.command()
    run = h.admit(command)
    _, new_policy = h.policy()
    first = h.finish(run)
    assert first["policy"]["policy_snapshot_ref"] == command["policy_snapshot_ref"]
    changed = deepcopy(command)
    changed.update(
        plan_id=str(uuid4()), policy_snapshot_ref=new_policy, as_of=research.clock.now().isoformat()
    )
    changed["expected_base_version"]["plan_version"] = 1
    second = h.finish(h.admit(changed))
    assert second["plan_ref"]["version"] == "2"
    assert second["policy"]["policy_snapshot_ref"] == new_policy
    assert h.cap.result(first["plan_ref"]) == first
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT version FROM pcr.heads WHERE portfolio_run_id=:id"),
                {"id": command["state_ref"]["object_id"]},
            )
            == 2
        )


@pytest.mark.parametrize("table", [*PUBLISHED_TABLES, "heads"])
def test_failure_at_each_publication_boundary_rolls_back_then_recovers(
    research: ResearchHarness,
    table: str,
) -> None:
    h = Harness(research)
    command, _ = h.command()
    run = h.admit(command)
    claim = h.runtime.claim(run, research.clock.now())
    assert claim is not None

    def fault(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        verb = "UPDATE" if table == "heads" else "INSERT INTO"
        if statement.startswith(f"{verb} pcr.{table}"):
            raise RuntimeError("Injected atomic publication failure")

    event.listen(research.engine, "before_cursor_execute", fault)
    try:
        with pytest.raises(RuntimeError, match="Injected"):
            h.runtime.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fault)
    assert h.counts(command["plan_id"]) == [0] * 7
    assert h.runtime.publish(claim, research.clock.now()) == command["plan_id"]
    h.runtime.complete(claim, research.clock.now())
    assert h.runtime.status(run)["state"] == "SUCCEEDED"
    assert h.counts(command["plan_id"]) == [1] * 7


def test_revoke_blocks_unpublished_but_reconciles_exact_published_completion(
    research: ResearchHarness,
) -> None:
    h = Harness(research)
    command, version = h.command()
    published_run = h.admit(command)
    unpublished = {**command, "plan_id": str(uuid4())}
    unpublished_run = h.admit(unpublished)
    claim = h.runtime.claim(published_run, research.clock.now())
    assert claim is not None
    h.runtime.publish(claim, research.clock.now())  # lose response before complete
    original = h.cap.inspect(published_run)[0]
    head = h.policies.head()
    assert head is not None
    h.policies.revoke_test(version, expected_generation=head.generation, **ACTOR)
    h.runtime.recover(research.clock.now())
    assert h.runtime.status(published_run)["state"] == "SUCCEEDED"
    assert h.runtime.status(unpublished_run)["blocked_reason"] == "INPUT_INTEGRITY"
    assert h.counts(unpublished["plan_id"]) == [0] * 7
    assert Harness(research).cap.result(original["plan_ref"]) == original


@pytest.mark.parametrize("direction", ["SELL", "HOLD"])
def test_unsupported_formal_candidate_is_blocked(research: ResearchHarness, direction: str) -> None:
    h = Harness(research)
    command, _ = h.command(direction)
    with pytest.raises(ValueError, match="Unsupported/unknown"):
        h.admit(command)
    assert h.counts(command["plan_id"]) == [0] * 7


@pytest.mark.parametrize(
    "invalid", ["unknown_exposure", "future", "late_input", "stale_state", "fixture", "alias"]
)
def test_unknown_inexact_and_temporal_inputs_do_not_complete(
    research: ResearchHarness, invalid: str
) -> None:
    h = Harness(research)
    command, _ = h.command()
    if invalid == "unknown_exposure":
        command["declaration"]["operational_exposure"] = "UNKNOWN"
    elif invalid == "future":
        command["as_of"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    elif invalid == "late_input":
        command["as_of"] = "2020-01-01T00:00:00+00:00"
    elif invalid == "stale_state":
        command["expected_base_version"]["portfolio_state_version"] = 1
    elif invalid == "fixture":
        command["state_ref"]["object_id"] = "fixture-not-an-owner-state"
    else:
        command["market_ref"]["version"] = "latest"
    with pytest.raises((ValueError, NoResultFound)):
        h.admit(command)
    assert h.counts(command["plan_id"]) == [0] * 7


def test_corrupt_frozen_input_cannot_publish(
    research: ResearchHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(research)
    command, _ = h.command()
    run = h.admit(command)
    with research.engine.connect() as c:
        snapshot = c.scalar(
            text("SELECT content_key FROM pcr.snapshots WHERE plan_id=:id"),
            {"id": command["plan_id"]},
        )
    original = h.cap.cas.read

    def corrupted(key: str) -> bytes:
        if key == snapshot:
            raise IntegrityError("Injected PC&R input corruption")
        return original(key)

    monkeypatch.setattr(h.cap.cas, "read", corrupted)
    h.runtime.recover(research.clock.now())
    assert h.runtime.status(run)["blocked_reason"] == "INPUT_INTEGRITY"
    assert h.counts(command["plan_id"]) == [0] * 7


def test_rule_floor_and_missing_market_are_not_silent_success(research: ResearchHarness) -> None:
    h = Harness(research)
    command, _ = h.command()
    run = h.admit(command)
    with research.engine.begin() as c:
        ref = c.scalar(
            text("SELECT specification->'inputs' FROM workflow.runs WHERE id=:id"), {"id": run}
        )
        _, frozen = h.cap._load(c, ref)
    changed = deepcopy(frozen)
    changed["market"]["snapshot"]["members"][3]["record"]["data"].update(
        open="1400000", high="1400000", low="1400000", close="1400000"
    )
    with pytest.raises(ValueError, match="positive lot"):
        construct(parse(command), changed)
    changed["market"]["snapshot"]["members"][3]["record"]["data"].update(
        status="NO_DATA", open=None, high=None, low=None, close=None, volume=None, amount=None
    )
    with pytest.raises(ValueError, match="tradable market"):
        construct(parse(command), changed)


def test_plan_history_append_only(research: ResearchHarness) -> None:
    h = Harness(research)
    command, _ = h.command()
    h.finish(h.admit(command))
    with pytest.raises(DBAPIError), research.engine.begin() as c:
        c.execute(text("DELETE FROM pcr.plans WHERE id=:id"), {"id": command["plan_id"]})
