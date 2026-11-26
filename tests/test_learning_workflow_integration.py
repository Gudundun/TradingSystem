"""Formal T22 on an isolated TEST database provided by standard CI.

All business facts are produced through the original Owner workflows. Controlled
TEST observation clocks match T14/T16's convention, not a Strict PIT claim.
Use the repository standard CI fixture to provision and migrate the TEST database.
"""

from collections.abc import Iterator
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from psycopg import Error as PostgresError
from sqlalchemy import Connection, event, text
from sqlalchemy.exc import DBAPIError, NoResultFound

from tests.learning_migration_support import learning_ci_cluster
from tests.test_decision_integration import DecisionHarness
from tests.test_market_integration import Harness as MarketHarness
from tests.test_market_reference import values
from tests.test_portfolio_ledger_integration import LedgerHarness
from tests.test_portfolio_ledger_integration import command as booking_command
from tests.test_research_integration import BUDGET, ResearchHarness
from trading_system.de.market_contracts import DEFINITION as MARKET_DEFINITION
from trading_system.de.market_contracts import OPERATION as MARKET_OPERATION
from trading_system.learning.infrastructure import OwnerFacts
from trading_system.learning.publication.infrastructure import LearningStore
from trading_system.learning.workflow_contracts import DEFINITION, OPERATION, parse
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.platform.database import BOOTSTRAP_REVISION, open_engine, verify_database
from trading_system.platform.secrets import EnvironmentSecrets
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy, LeaseLost, WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def operation(kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "contract_version": DEFINITION,
        "applicability": "SYNTHETIC_TEST_ONLY",
        "operation_id": str(uuid4()),
        "kind": kind,
        "horizon": None,
        "horizon_ref": None,
        "predecessor_ref": None,
        "review": None,
        "source_review_ref": None,
        "change_kind": None,
        "reason": None,
        **fields,
    }


@pytest.fixture(scope="module")
def learning_env() -> Iterator[dict[str, str]]:
    # T03 and the valuation PDF use the same immutable document identity with
    # different bytes. Keep the valuation chain separate from the shared suite DB.
    with learning_ci_cluster() as environment:
        yield environment


@pytest.fixture
def existing_research(
    learning_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> Iterator[ResearchHarness]:
    for key, value in learning_env.items():
        if key.startswith("TS_"):
            monkeypatch.setenv(key, value)
    settings = load_settings()
    assert settings.environment.value == "TEST"
    engine = open_engine(settings, EnvironmentSecrets())
    try:
        with engine.connect() as c:
            verify_database(c, settings)
            assert c.scalar(text("SELECT version_num FROM alembic_version")) == BOOTSTRAP_REVISION
        yield ResearchHarness(engine, LocalCAS(settings.storage_path / "objects"))
    finally:
        engine.dispose()


class Scenario:
    def __init__(
        self, research: ResearchHarness, patch: pytest.MonkeyPatch, path: str = "AUTO"
    ) -> None:
        self.h, self.patch = research, patch
        self.ledger = LedgerHarness(research, patch, path)
        execution = self.ledger.execution
        plans, decisions = execution.pcr.cap, execution.pcr.decision.cap
        theses = execution.pcr.decision.v.theses
        facts = OwnerFacts(
            plans,
            self.ledger.genesis,
            decisions,
            theses,
            research.research,
            research.gateway,
            execution.fills,
            self.ledger.cap,
            execution.pcr.market,
        )
        self.cap = LearningStore(research.engine, research.cas, "TEST", facts, research.redactor)
        self.at = datetime.now(UTC)
        patch.setattr(self.cap, "_now", lambda c: self.at)
        self.store = self.restarted()
        self.end_at = execution.target + timedelta(hours=5, minutes=30)
        with research.engine.begin() as c:
            market = execution.pcr.market.read_snapshot(c, execution.plan["market_ref"])
            candidate = decisions.read_candidate(
                c, execution.plan["candidate_ref"], historical=True
            )
            self.decision_ref = candidate["decision_ref"]
        bar = next(
            m["record"]["data"]
            for m in market["snapshot"]["members"]
            if m["record"]["data"]["kind"] == "DAILY_BAR"
        )
        self.declaration = operation(
            "DECLARE",
            horizon={
                "contract_version": "learning.horizon@1",
                "applicability": "SYNTHETIC_TEST_ONLY",
                "protocol_version": "learning.single-buy-mark-to-market@1",
                "horizon_id": str(uuid4()),
                "version": 1,
                "supersedes_key": None,
                "original_plan_ref": execution.plan["plan_ref"],
                "initial_state_ref": execution.plan["state_ref"],
                "baseline_at": bar["market_at"],
                "start_at": execution.target.isoformat(),
                "end_at": self.end_at.isoformat(),
                "benchmark": "BYD_UNADJUSTED_BUY_HOLD_GROSS@1",
                "baseline_kinds": ["NO_ACTION_HOLD", "ORIGINAL_PLAN", "SIMPLE_MARKET"],
                "dataset_role": "SHADOW",
                "dataset_ref": execution.plan["input_snapshot_ref"],
                "experiment_ref": {"object_id": "TEST:T22:" + str(uuid4()), "version": "1"},
            },
        )
        self.declare_run, self.declared = self.finish(self.declaration)

    def restarted(self) -> PostgresRuntime:
        return PostgresRuntime(
            self.h.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            capabilities={OPERATION: self.cap},
        )

    def admit(
        self, command: dict[str, Any], key: str | None = None, budget: ExecutionPolicy = BUDGET
    ) -> str:
        return self.store.admit_operation(
            key or str(uuid4()),
            DEFINITION,
            OPERATION,
            parse(command).model_dump(mode="json"),
            budget,
            self.h.clock.now(),
        )

    def finish(self, command: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        run = self.admit(command)
        Runtime(self.store).tick(run, self.h.clock.now(), Event())
        assert self.store.status(run)["state"] == "SUCCEEDED"
        return run, self.cap.result({"object_id": command["operation_id"], "version": "1"})

    def ready_review(self) -> dict[str, Any]:
        self.fill = self.ledger.fill()
        self.book = booking_command(
            self.ledger.identity,
            self.ledger.path,
            fill=self.fill["execution_ref"],
            kind="BOOK_FILL",
            version=0,
        )
        self.booked = self.ledger.finish(self.book)
        execution = self.ledger.execution
        market_cap = execution.pcr.market
        self.at = self.end_at + timedelta(seconds=5)
        self.patch.setattr(market_cap, "_now", lambda c: self.at)
        runtime = PostgresRuntime(
            self.h.engine,
            "TEST",
            definitions=frozenset({MARKET_DEFINITION}),
            capabilities={MARKET_OPERATION: market_cap},
        )
        market = MarketHarness(self.h.engine, market_cap, runtime)
        day = self.end_at.date().isoformat()
        data = values()["DAILY_BAR"]
        data.update(trade_date=day, market_at=self.end_at.isoformat(), close="12.705")
        source = market.record("DAILY_BAR", data=data)
        provenance = source.provenance.model_copy(
            update={
                "published_at": self.end_at.isoformat(),
                "available_at": self.end_at + timedelta(seconds=1),
                "first_observed_at": self.end_at + timedelta(seconds=2),
            }
        )
        record = source.model_copy(update={"provenance": provenance})
        bar_ref = market.ingest(record)
        _, end = market.run(
            {
                "action": "freeze",
                "instrument_ref": execution.auth["market_basis"]["instrument_ref"],
                "rule_ref": execution.auth["market_basis"]["rule_ref"],
                "calendar_ref": execution.calendar_ref,
                "bar_ref": bar_ref,
                "trade_date": day,
                "requested_as_of": self.at.isoformat(),
                "cutoff_at": self.at.isoformat(),
                "pit_mode": "SYSTEM_AVAILABLE",
                "purpose": "TRADING_ACCOUNTING",
            }
        )
        return operation(
            "REVIEW",
            horizon_ref=self.declared["result_ref"],
            review={
                "contract_version": "learning.review@1",
                "applicability": "SYNTHETIC_TEST_ONLY",
                "horizon_key": self.declared["body"]["horizon_key"],
                "decision_ref": self.decision_ref,
                "plan_ref": execution.plan["plan_ref"],
                "fill_ref": self.fill["execution_ref"],
                "accounting_ref": self.booked["command_ref"],
                "end_market_ref": end["snapshot_ref"],
            },
        )


def economic_snapshot(s: Scenario) -> dict[str, Any]:
    with s.h.engine.begin() as c:
        return {
            "fill": s.ledger.execution.fills.read_fill(c, s.fill["execution_ref"]),
            "booking": s.ledger.cap.result_in(c, s.book["command_id"]),
            "policy_events": list(c.execute(text("SELECT id FROM governance.events ORDER BY id"))),
        }


@pytest.mark.parametrize("path", ["HUMAN", "AUTO"])
def test_real_owner_chain_idempotent_admission_publication_and_proposal(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    s = Scenario(existing_research, monkeypatch, path)
    command = s.ready_review()
    before = economic_snapshot(s)
    key = str(uuid4())
    run = s.admit(command, key)
    assert s.admit(command, key) == run
    with pytest.raises(WorkflowConflict):
        s.admit({**command, "operation_id": str(uuid4())}, str(uuid4()))
    frozen_at = s.at
    s.at += timedelta(hours=1)
    Runtime(s.store).tick(run, s.h.clock.now(), Event())
    result = s.cap.result({"object_id": command["operation_id"], "version": "1"})
    assert result["frozen_at"] == frozen_at.isoformat()
    assert result["body"]["evaluated_at"] == frozen_at.isoformat()
    assert result["generated_at"] == s.at.isoformat()
    assert result["body"]["publication_status"] == "AUTHORITATIVE_T02_PUBLICATION"
    assert result["body"]["maturity"] == "MATURE"
    assert len(result["body"]["baselines"]) == 3
    assert len(result["body"]["evaluations"]) == 4
    fill = s.fill["fill"]
    expected = (Fraction("12.705") - Fraction(fill["price"])) * fill["shares"] - Fraction(
        fill["costs"]["total_cost"]
    )
    assert (
        Fraction(result["body"]["baselines"]["NO_ACTION_HOLD"]["incremental_effect_cny"])
        == expected
    )
    with s.h.engine.begin() as c:
        assert s.cap.results(c, run) == [result]
        assert (
            c.scalar(
                text("SELECT count(*) FROM learning.outbox WHERE result_id=:id"),
                {"id": command["operation_id"]},
            )
            == 1
        )
    _, proposed = s.finish(
        operation(
            "PROPOSE",
            source_review_ref=result["result_ref"],
            change_kind="SIMPLIFY",
            reason="TEST review cost evidence",
        )
    )
    assert proposed["body"]["activation_authority"] is False
    assert proposed["body"]["status"] == "PROPOSED_UNVALIDATED"
    assert economic_snapshot(s) == before
    assert s.restarted().status(run)["state"] == "SUCCEEDED"


def test_bad_fill_and_horizon_binding_leave_no_authority(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = Scenario(existing_research, monkeypatch)
    command = s.ready_review()
    for field in ("fill_ref", "accounting_ref"):
        bad = deepcopy(command)
        bad["operation_id"] = str(uuid4())
        bad["review"][field] = {"object_id": str(uuid4()), "version": "1"}
        with pytest.raises((ValueError, NoResultFound)):
            s.admit(bad)
        with s.h.engine.connect() as c:
            for table in ("inputs", "results"):
                assert (
                    c.scalar(
                        text(f"SELECT count(*) FROM learning.{table} WHERE id=:id"),
                        {"id": bad["operation_id"]},
                    )
                    == 0
                )
    wrong = deepcopy(command)
    wrong["horizon_ref"] = {"object_id": str(uuid4()), "version": "1"}
    with pytest.raises(NoResultFound):
        s.admit(wrong)
    # Frozen declaration is still its original Owner-verified baseline.
    assert s.cap.result(s.declared["result_ref"]) == s.declared


def test_formal_no_action_is_decision_only_even_when_run_has_a_fill(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = Scenario(existing_research, monkeypatch)
    command = s.ready_review()
    decision_harness = s.ledger.execution.pcr.decision
    # Invoke the original helper: the positive opening harness's local wrapper
    # expects a BUY candidate. NO_ACTION still uses the same real Decision Owner.
    decision_command, _ = DecisionHarness.command(
        decision_harness, necessity="NOT_REQUIRED", proposal=False
    )
    run = decision_harness.admit(decision_command)
    Runtime(decision_harness.runtime).tick(run, s.h.clock.now(), Event())
    no_action = decision_harness.cap.result(decision_command["decision_id"])
    assert no_action["business_outcome"] == "NO_ACTION"
    command["review"].update(
        decision_ref=no_action["decision_ref"], plan_ref=None, fill_ref=None, accounting_ref=None
    )
    _, result = s.finish(command)
    body = result["body"]
    assert body["outcome"] == "NO_ACTION"
    assert body["effect_scope"] == "DECISION_ONLY"
    assert body["action_delta"]["actual_cash_delta"] is None
    assert body["baselines"]["NO_ACTION_HOLD"]["incremental_effect_cny"] is None


def test_existing_foreign_run_plan_fill_and_booking_are_rejected(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = Scenario(existing_research, monkeypatch)
    command = s.ready_review()
    other = Scenario(existing_research, monkeypatch)
    foreign = other.ready_review()
    for field in ("plan_ref", "fill_ref", "accounting_ref"):
        bad = deepcopy(command)
        bad["operation_id"] = str(uuid4())
        bad["review"][field] = foreign["review"][field]
        with pytest.raises(ValueError):
            s.admit(bad)
        with s.h.engine.connect() as c:
            assert (
                c.scalar(
                    text("SELECT count(*) FROM learning.inputs WHERE id=:id"),
                    {"id": bad["operation_id"]},
                )
                == 0
            )
            assert (
                c.scalar(
                    text("SELECT count(*) FROM learning.results WHERE id=:id"),
                    {"id": bad["operation_id"]},
                )
                == 0
            )


@pytest.mark.parametrize("delay_start", [False, True])
def test_horizon_admission_does_not_allow_late_publication(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    delay_start: bool,
) -> None:
    s = Scenario(existing_research, monkeypatch)
    revised = deepcopy(s.declaration["horizon"])
    revised.update(version=2, supersedes_key=s.declared["body"]["horizon_key"])
    if delay_start:
        revised["start_at"] = (s.ledger.execution.target + timedelta(minutes=5)).isoformat()
    command = operation("DECLARE", horizon=revised, predecessor_ref=s.declared["result_ref"])
    run = s.admit(command)
    claim = s.store.claim(run, s.h.clock.now())
    assert claim is not None
    s.at = s.ledger.execution.target + timedelta(seconds=1)
    with pytest.raises(ValueError, match="publication after observation"):
        s.store.publish(claim, s.h.clock.now())
    with s.h.engine.connect() as c:
        for table, column in (
            ("results", "id"),
            ("publications", "result_id"),
            ("outbox", "result_id"),
        ):
            assert (
                c.scalar(
                    text(f"SELECT count(*) FROM learning.{table} WHERE {column}=:id"),
                    {"id": command["operation_id"]},
                )
                == 0
            )
        assert (
            c.scalar(
                text("SELECT count(*) FROM learning.horizons WHERE horizon_id=:id"),
                {"id": revised["horizon_id"]},
            )
            == 1
        )

    assert s.cap.result(s.declared["result_ref"]) == s.declared


def test_publication_rolls_back_outbox_failure_then_recovers_lost_completion(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = Scenario(existing_research, monkeypatch)
    command = s.ready_review()
    run = s.admit(command)
    claim = s.store.claim(run, s.h.clock.now())
    assert claim is not None

    def fail_outbox(
        c: Connection, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        if "INSERT INTO learning.outbox" in statement:
            raise RuntimeError("SYNTHETIC crash before atomic outbox")

    event.listen(s.h.engine, "before_cursor_execute", fail_outbox)
    try:
        with pytest.raises(RuntimeError, match="SYNTHETIC crash"):
            s.store.publish(claim, s.h.clock.now())
    finally:
        event.remove(s.h.engine, "before_cursor_execute", fail_outbox)
    with s.h.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM learning.results WHERE id=:id"),
                {"id": command["operation_id"]},
            )
            == 0
        )
        assert (
            c.scalar(
                text("SELECT count(*) FROM learning.publications WHERE completion_id=:id"),
                {"id": claim.completion_id},
            )
            == 0
        )
    s.store.publish(claim, s.h.clock.now())
    assert s.store.publish(claim, s.h.clock.now()) == command["operation_id"]
    # Process disappears before Main.complete. Recreate both runtime and owner,
    # and make upstream temporarily unavailable: committed authority survives.
    restarted_cap = LearningStore(s.h.engine, s.h.cas, "TEST", s.cap.facts, s.h.redactor)

    def unavailable_sources(*args: object) -> dict[str, Any]:
        raise AssertionError("No new Owner eligibility read after commit")

    monkeypatch.setattr(restarted_cap, "_resolve", unavailable_sources)
    restarted = PostgresRuntime(
        s.h.engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        capabilities={OPERATION: restarted_cap},
    )
    assert restarted.recover(s.h.clock.now(), run_id=run) == []
    assert restarted.status(run)["state"] == "SUCCEEDED"
    assert (
        restarted_cap.result({"object_id": command["operation_id"], "version": "1"})["kind"]
        == "REVIEW"
    )
    with s.h.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM learning.outbox WHERE result_id=:id"),
                {"id": command["operation_id"]},
            )
            == 1
        )


def test_lease_loss_before_publication_does_not_create_result(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = Scenario(existing_research, monkeypatch)
    command = s.ready_review()
    # Fixed TEST technical time expires the actual claim without sleeping.
    store = PostgresRuntime(
        s.h.engine,
        "TEST",
        definitions=frozenset({DEFINITION}),
        capabilities={OPERATION: s.cap},
        fixed_test_time=True,
    )
    at = s.h.clock.now()
    run = store.admit_operation(
        str(uuid4()), DEFINITION, OPERATION, command, ExecutionPolicy(3, 600, 1, 0), at
    )
    claim = store.claim(run, at)
    assert claim is not None
    with pytest.raises(LeaseLost):
        store.publish(claim, at + timedelta(seconds=2))
    with s.h.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM learning.results WHERE id=:id"),
                {"id": command["operation_id"]},
            )
            == 0
        )


def test_learning_history_rejects_update_and_delete(
    existing_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = Scenario(existing_research, monkeypatch)
    for table, column in (
        ("inputs", "id"),
        ("results", "id"),
        ("publications", "result_id"),
        ("outbox", "result_id"),
        ("horizons", "declaration_id"),
    ):
        for sql in (
            f"UPDATE learning.{table} SET {column}={column} WHERE {column}=:id",
            f"DELETE FROM learning.{table} WHERE {column}=:id",
        ):
            with pytest.raises(DBAPIError) as exc, s.h.engine.begin() as c:
                c.execute(text(sql), {"id": s.declaration["operation_id"]})
            assert isinstance(exc.value.orig, PostgresError)
            assert exc.value.orig.sqlstate == "P0001"
    assert s.cap.result(s.declared["result_ref"]) == s.declared
