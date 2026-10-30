"""Owner facts through Main and new Decision/PC&R; no accounting or real market."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, event, text

from tests.test_execution_assessment import parameters
from tests.test_market_integration import Harness as MarketHarness
from tests.test_market_reference import values
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from tests.test_target_opening_fill_integration import Harness
from tests.test_valuation_integration import isolated_research as isolated_research
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.de.market_contracts import DEFINITION as MARKET_DEF
from trading_system.de.market_contracts import OPERATION as MARKET_OP
from trading_system.governance.execution_policy import METHOD as EXEC_METHOD
from trading_system.governance.execution_policy import ExecutionParameters
from trading_system.platform.cas import IntegrityError
from trading_system.reevaluation_cli import ReevaluationRunner
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime
from trading_system.workflow.reevaluation.infrastructure import ReevaluationStore
from trading_system.workflow.reevaluation_contracts import DEFINITION, OPERATION

pytestmark = pytest.mark.integration


def setup(
    research: ResearchHarness,
    patch: pytest.MonkeyPatch,
    *,
    stale: bool = True,
) -> tuple[Harness, dict[str, Any], ReevaluationRunner, dict[str, Any]]:
    h = Harness(research, patch)
    original = h.source
    if stale:

        def changed_source(**kwargs: Any) -> dict[str, Any]:
            value = original(**kwargs)
            value["price"] = "24.010"  # same exact rule tick, beyond the adopted tolerance
            return value

        patch.setattr(h, "source", changed_source)
    ref = h.publish_source()
    now = h.target + timedelta(seconds=3)
    h.clock(now)
    fact = h.finish(h.command(ref))
    main = ReevaluationStore(
        research.engine, "TEST", h.fills, h.pcr.cap, h.pcr.decision.cap, research.redactor
    )
    patch.setattr(main, "_now", lambda c: now)

    # These are observation/publication clocks after the real Owner-issued grant;
    # no historical issuance/expiry or database records are rewritten.
    def publication_clock(c: Connection) -> datetime:
        # Preserve the session's real timestamptz representation when moving the
        # TEST observation forward. CI may use UTC; local PostgreSQL may not.
        database_now = c.scalar(text("SELECT clock_timestamp()"))
        assert isinstance(database_now, datetime) and database_now.tzinfo is not None
        return now.astimezone(database_now.tzinfo)

    patch.setattr(h.pcr.decision.cap, "_now", publication_clock)
    patch.setattr(h.pcr.cap, "_now", publication_clock)
    runner = ReevaluationRunner(main, h.pcr.decision.cap, h.pcr.cap)
    old_id = h.plan["candidate_ref"]["object_id"].removesuffix(":proposal")
    with research.engine.begin() as c:
        key = c.scalar(
            text("""SELECT s.content_key FROM decision.snapshots s
            JOIN decision.results r ON r.snapshot_id=s.id WHERE r.id=:id"""),
            {"id": old_id},
        )
    decision = json.loads(research.cas.read(key))["command"]
    decision["decision_id"] = str(uuid4())
    decision["declaration"]["business_reason"] = "SYNTHETIC reconsideration after exact stale fact"
    construction = deepcopy(h.plan_command)
    construction.update(
        plan_id=str(uuid4()),
        candidate_ref={"object_id": decision["decision_id"] + ":proposal", "version": "1"},
        expected_base_version={"portfolio_state_version": 0, "plan_version": 1},
    )
    return (
        h,
        fact,
        runner,
        {
            "contract_version": DEFINITION,
            "applicability": "SYNTHETIC_TEST_ONLY",
            "reevaluation_id": str(uuid4()),
            "execution_ref": fact["execution_ref"],
            "decision": decision,
            "construction": construction,
        },
    )


def admit(runner: ReevaluationRunner, command: dict[str, Any], key: str | None = None) -> str:
    return runner.runtime.admit_operation(
        key or str(uuid4()), DEFINITION, OPERATION, command, BUDGET, runner.clock.now()
    )


def test_owner_stale_main_new_plan_no_authorization_and_immutable_history(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h, fact, runner, command = setup(research, monkeypatch)
    assert set(fact["reasons"]) == {"STALE_REQUIRES_REEVALUATION"}
    old = deepcopy(h.plan)
    state = h.pcr.portfolio.result(h.plan["state_ref"])
    run = admit(runner, command)
    result = runner.advance(run, BUDGET, 3)
    assert result["plan"]["plan_ref"] == {
        "object_id": command["construction"]["plan_id"],
        "version": "2",
    }
    assert result["plan"]["candidate_ref"] == command["construction"]["candidate_ref"]
    assert result["plan"]["execution_authority"] is False
    assert result["new_authorization"] is None
    assert result["reevaluation"]["source"]["execution"] == fact
    assert result["stages"]["DECISION"]["state"] == result["stages"]["PCR"]["state"] == "SUCCEEDED"
    assert h.pcr.cap.result(old["plan_ref"]) == old
    assert h.fills.result(fact["execution_ref"]["object_id"]) == fact
    assert runner.advance(run, BUDGET, 3) == result
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text(
                    "SELECT count(*) FROM approval.envelopes "
                    "WHERE content->'plan_ref'=CAST(:v AS jsonb)"
                ),
                {"v": json.dumps(result["plan"]["plan_ref"])},
            )
            == 0
        )
        assert (
            c.scalar(
                text("SELECT count(*) FROM execution.fills WHERE authorization_id=:id"),
                {"id": h.auth["authorization_ref"]["object_id"]},
            )
            == 0
        )
    # Real separate process status reads the exact stored cause and both Owner results.
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "from trading_system.cli import main; raise SystemExit(main())",
            "reevaluation-status",
            "--run-id",
            run,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0
    assert json.loads(process.stdout)["plan"] == result["plan"]
    assert h.pcr.portfolio.result(h.plan["state_ref"]) == state
    with research.engine.begin() as c:
        wrong = deepcopy(h.command({})["expected"])
        wrong.update(
            plan_ref=result["plan"]["plan_ref"],
            action_ref=result["plan"]["actions"][0]["action_ref"],
        )
        with pytest.raises(ValueError):
            h.approvals.authorize(c, h.ac["decision_id"], wrong)


def test_duplicate_concurrent_intake_and_conflicting_second_request(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, runner, command = setup(research, monkeypatch)
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: admit(runner, deepcopy(command), key), range(2)))
    assert runs[0] == runs[1]
    other = deepcopy(command)
    other["reevaluation_id"] = str(uuid4())
    with pytest.raises(WorkflowConflict):
        admit(runner, other)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: runner.advance(runs[0], BUDGET, 3), range(2)))
    assert runner.status(runs[0])["plan"] is not None
    with runner.main.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM workflow.reevaluations WHERE id=:id"),
                {"id": command["reevaluation_id"]},
            )
            == 1
        )
        assert (
            c.scalar(
                text("SELECT count(*) FROM workflow.reevaluation_routes WHERE reevaluation_id=:id"),
                {"id": command["reevaluation_id"]},
            )
            == 2
        )


@pytest.mark.parametrize("table", ["reevaluations", "reevaluation_outbox"])
def test_main_atomic_rollback_and_lost_completion_reconciles(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    table: str,
) -> None:
    h, fact, runner, command = setup(research, monkeypatch)
    run = admit(runner, command)
    claim = runner.runtime.claim(run, research.clock.now())
    assert claim is not None

    def fail(c: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool) -> None:
        if statement.startswith("INSERT INTO workflow." + table):
            raise RuntimeError("SYNTHETIC transaction fault")

    event.listen(research.engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            runner.runtime.publish(claim, research.clock.now())
    finally:
        event.remove(research.engine, "before_cursor_execute", fail)
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM workflow.reevaluations WHERE id=:id"),
                {"id": command["reevaluation_id"]},
            )
            == 0
        )
    runner.runtime.publish(claim, research.clock.now())
    # Publication committed, completion reply lost. Revoking the old grant may
    # not destroy historical reconciliation or create a new grant.
    h.approvals.revoke(h.ac["decision_id"], str(uuid4()), "SYNTHETIC old grant revoked")
    result = runner.advance(run, BUDGET, 3)
    assert result["plan"] is not None
    assert result["reevaluation"]["source"]["execution"] == fact
    assert runner.runtime.status(run)["state"] == "SUCCEEDED"


def test_no_stale_route_for_a_successful_fill(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, fact, runner, command = setup(research, monkeypatch, stale=False)
    assert fact["fill_count"] == 1
    with pytest.raises(ValueError, match="first durable stale"):
        admit(runner, command)


def test_old_action_cannot_regain_execution_with_a_more_permissive_policy(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h, fact, _, _ = setup(research, monkeypatch)
    # Reusing the exact old source/action remains stale regardless of new requests.
    with research.engine.begin() as c:
        frozen = h.fills._load(c, {"fill_request_ref": fact["execution_ref"]}, historical=True)
    version = str(uuid4())
    h.policies.register(
        version,
        ExecutionParameters.model_validate(
            parameters(
                scenario_version="SYNTHETIC:T15:permissive@1",
                max_data_age_seconds="300",
                max_price_movement_fraction="1",
            )
        ),
        method=EXEC_METHOD,
        **ACTOR,
    )
    h.policies.approve_test(version, **ACTOR)
    head = h.policies.head()
    assert head is not None
    policy = h.policies.activate_test(version, expected_generation=head.generation, **ACTOR)
    command = h.command(frozen["command"]["opening_ref"])
    command["execution_policy_ref"] = policy
    replay = h.finish(command)
    assert replay["stale_action"] and replay["fill_count"] == 0
    with pytest.raises(ValueError, match="first durable stale"):
        with research.engine.begin() as c:
            h.fills.reevaluation_source(c, replay["execution_ref"])


def test_revoked_new_input_blocks_dispatch_but_historical_main_remains_readable(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, runner, command = setup(research, monkeypatch)
    run = admit(runner, command)
    runner.advance(run, BUDGET, 1)
    # Main and its route may be durable while the current new Decision input is revoked.
    # This is not permission to use the historical read path for a fresh publication.
    # Policy ref is a snapshot; resolve its exact version through the ordinary Owner.
    with research.engine.begin() as c:
        decision = command["decision"]
        thesis = runner.decisions.theses.read(c, decision["thesis_ref"])
    version = thesis["policy"]["policy_version"]
    head = research.gov.head()
    assert head is not None
    research.gov.revoke_test(
        version,
        expected_generation=head.generation,
        actor="SYNTHETIC_TEST_OPERATOR",
        reason="SYNTHETIC revoked input",
    )
    # Existing admitted work is fenced to INPUT_INTEGRITY/PENDING by T02 recovery.
    try:
        runner.advance(run, BUDGET, 3)
    except ValueError, IntegrityError:
        pass
    assert runner.status(run)["plan"] is None


@pytest.mark.parametrize("stage", ["DECISION", "PCR"])
def test_downstream_publication_without_completion_reconciles_same_causal_run(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    _, _, runner, command = setup(research, monkeypatch)
    run = admit(runner, command)
    runner.advance(run, BUDGET, 1 if stage == "DECISION" else 2)
    status = runner.status(run)["stages"][stage]
    child = status["run_id"]
    claim = runner.runtime.claim(child, research.clock.now())
    assert claim is not None
    runner.runtime.publish(claim, research.clock.now())
    # Crash between Business Effect and completion; the next call reconciles.
    result = runner.advance(run, BUDGET, 3)
    assert result["plan"] is not None
    assert result["stages"][stage]["run_id"] == child
    assert result["stages"][stage]["requests"][0]["attempts"] == 1


@pytest.mark.parametrize("revoked", [False, True])
def test_superseded_plan_is_stale_but_revocation_remains_a_separate_rejection(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    revoked: bool,
) -> None:
    h, fact, runner, command = setup(research, monkeypatch)
    run = admit(runner, command)
    assert runner.advance(run, BUDGET, 3)["plan"] is not None
    if revoked:
        h.approvals.revoke(h.ac["decision_id"], str(uuid4()), "SYNTHETIC revoked old grant")
    with research.engine.begin() as c:
        frozen = h.fills._load(c, {"fill_request_ref": fact["execution_ref"]}, historical=True)
    result = h.finish(h.command(frozen["command"]["opening_ref"]))
    assert result["fill_count"] == 0
    if revoked:
        assert "AUTHORIZATION_CURRENT_CHECK_REJECTED" in result["reasons"]
        assert not result["stale_base"]
    else:
        assert result["stale_base"]
        assert result["stale_base_ref"] == runner.status(run)["plan"]["plan_ref"]
        assert set(result["reasons"]) == {"STALE_REQUIRES_REEVALUATION"}


def test_new_exact_market_snapshot_changes_new_plan_economics_without_old_mutation(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h, _, runner, command = setup(research, monkeypatch)
    runtime = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({MARKET_DEF}),
        capabilities={MARKET_OP: h.pcr.market},
    )
    market = MarketHarness(research.engine, h.pcr.market, runtime)
    with research.engine.begin() as c:
        old = h.pcr.market.read_snapshot(c, h.plan_command["market_ref"])
    snapshot_input = deepcopy(old["snapshot"]["input"])
    bar = values()["DAILY_BAR"]
    bar.update(open="24.010", high="24.010", low="24.010", close="24.010", amount="624.260")
    snapshot_input["bar_ref"] = market.ingest(market.record("DAILY_BAR", data=bar))
    cutoff = market.now().isoformat()
    snapshot_input.update(requested_as_of=cutoff, cutoff_at=cutoff)
    _, new_market = market.run(snapshot_input)
    command["construction"]["market_ref"] = new_market["snapshot_ref"]
    run = admit(runner, command)
    result = runner.advance(run, BUDGET, 3)
    assert result["plan"]["market_ref"] == new_market["snapshot_ref"]
    assert result["plan"]["target"]["economic_target"]["price"] == "24.010"
    assert h.pcr.cap.result(h.plan["plan_ref"]) == h.plan


def test_future_stale_source_and_conflicting_new_declaration_are_not_eligible(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h, _, runner, command = setup(research, monkeypatch)
    monkeypatch.setattr(runner.main, "_now", lambda c: h.target - timedelta(seconds=1))
    with pytest.raises(ValueError, match="precede"):
        admit(runner, command)
    monkeypatch.setattr(runner.main, "_now", lambda c: h.target + timedelta(seconds=3))
    command["decision"]["candidate"]["thesis_ref"]["version"] = "999"
    run = admit(runner, command)
    with pytest.raises(ValueError):
        runner.advance(run, BUDGET, 3)
    assert runner.status(run)["plan"] is None


@pytest.mark.parametrize("cause", ["superseded", "revoked", "expired", "no_price"])
def test_freshness_business_base_and_other_rejections_use_distinct_routes(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    cause: str,
) -> None:
    h = Harness(research, monkeypatch)
    if cause == "superseded":
        new = deepcopy(h.plan_command)
        new["plan_id"] = str(uuid4())
        new["expected_base_version"]["plan_version"] = 1
        h.pcr.finish(h.pcr.admit(new))
    ref = h.publish_source(status="NO_DATA" if cause == "no_price" else "TRADED")
    h.clock(h.cutoff if cause == "expired" else h.target + timedelta(seconds=3))
    if cause == "revoked":
        h.approvals.revoke(h.ac["decision_id"], str(uuid4()), "SYNTHETIC revoked before attempt")
    fact = h.finish(h.command(ref))
    assert fact["fill_count"] == 0
    if cause == "superseded":
        assert fact["stale_base"]
        assert fact["stale_base_ref"] == {"object_id": new["plan_id"], "version": "2"}
        assert set(fact["reasons"]) == {"STALE_REQUIRES_REEVALUATION"}
        with research.engine.begin() as c:
            assert h.fills.reevaluation_source(c, fact["execution_ref"])["execution"] == fact
    else:
        assert set(fact["reasons"]) != {"STALE_REQUIRES_REEVALUATION"}
        with research.engine.begin() as c:
            with pytest.raises(ValueError, match="first durable stale"):
                h.fills.reevaluation_source(c, fact["execution_ref"])


def no_action(command: dict[str, Any]) -> dict[str, Any]:
    value = deepcopy(command)
    value["decision"].update(outcome="NO_ACTION", candidate=None)
    value["decision"]["declaration"]["business_reason"] = (
        "SYNTHETIC stale review: no further action"
    )
    value["construction"] = None
    return value


@pytest.mark.parametrize("case", ["ordinary", "lost_completion", "revoke_after_completion"])
def test_no_action_formally_completes_same_causal_reevaluation_without_plan_or_grant(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    h, fact, runner, proposal = setup(research, monkeypatch)
    command = no_action(proposal)
    state = h.pcr.portfolio.result(h.plan["state_ref"])
    key = str(uuid4())
    run = admit(runner, command, key)
    if case == "lost_completion":
        runner.advance(run, BUDGET, 1)
        child = runner.status(run)["stages"]["DECISION"]["run_id"]
        claim = runner.runtime.claim(child, research.clock.now())
        assert claim is not None
        runner.runtime.publish(claim, research.clock.now())
    result = runner.advance(run, BUDGET, 3)
    assert result["business_completed"] and result["business_outcome"] == "NO_ACTION"
    assert result["decision"]["decision_ref"] == {
        "object_id": command["decision"]["decision_id"],
        "version": "1",
    }
    assert result["decision"]["proposal"] is None
    assert result["plan"] is None and result["new_authorization"] is None
    assert set(result["stages"]) == {"DECISION"}
    assert result["reevaluation"]["source"]["execution"] == fact
    if case == "revoke_after_completion":
        with research.engine.begin() as c:
            thesis = runner.decisions.theses.read(c, command["decision"]["thesis_ref"])
        head = research.gov.head()
        assert head is not None
        research.gov.revoke_test(
            thesis["policy"]["policy_version"],
            expected_generation=head.generation,
            actor="SYNTHETIC_TEST_OPERATOR",
            reason="SYNTHETIC completed review revoked input",
        )
    assert admit(runner, deepcopy(command), key) == run
    assert runner.advance(run, BUDGET, 3) == result
    with pytest.raises(ValueError, match="NO_ACTION"):
        runner.main.route(command["reevaluation_id"], "PCR", BUDGET)
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM workflow.reevaluation_routes WHERE reevaluation_id=:id"),
                {"id": command["reevaluation_id"]},
            )
            == 1
        )
        assert (
            c.scalar(
                text("SELECT count(*) FROM pcr.plans WHERE id=:id"),
                {"id": proposal["construction"]["plan_id"]},
            )
            == 0
        )
    assert h.pcr.cap.result(h.plan["plan_ref"]) == h.plan
    assert h.pcr.portfolio.result(h.plan["state_ref"]) == state
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "from trading_system.cli import main; raise SystemExit(main())",
            "reevaluation-status",
            "--run-id",
            run,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0
    assert json.loads(process.stdout)["business_outcome"] == "NO_ACTION"


def test_no_action_concurrent_requests_keep_one_formal_result(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, runner, command = setup(research, monkeypatch)
    command = no_action(command)
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(lambda _: admit(runner, deepcopy(command), key), range(2)))
    assert runs[0] == runs[1]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: runner.advance(runs[0], BUDGET, 3), range(2)))
    # A bounded caller may observe the other worker's active claim and return
    # PENDING. It must not wait indefinitely or fabricate a completed outcome.
    assert all(r["business_outcome"] in {"PENDING", "NO_ACTION"} for r in results)
    assert all(r["plan"] is None for r in results)
    assert runner.advance(runs[0], BUDGET, 3)["business_outcome"] == "NO_ACTION"
    with research.engine.connect() as c:
        assert (
            c.scalar(
                text("SELECT count(*) FROM decision.results WHERE id=:id"),
                {"id": command["decision"]["decision_id"]},
            )
            == 1
        )


def test_revoked_unpublished_no_action_cannot_use_historical_inspection_as_eligibility(
    research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, runner, command = setup(research, monkeypatch)
    command = no_action(command)
    run = admit(runner, command)
    runner.advance(run, BUDGET, 1)
    with research.engine.begin() as c:
        thesis = runner.decisions.theses.read(c, command["decision"]["thesis_ref"])
    head = research.gov.head()
    assert head is not None
    research.gov.revoke_test(
        thesis["policy"]["policy_version"],
        expected_generation=head.generation,
        actor="SYNTHETIC_TEST_OPERATOR",
        reason="SYNTHETIC uncompleted review revoked",
    )
    result = runner.advance(run, BUDGET, 3)
    assert not result["business_completed"] and result["business_outcome"] == "PENDING"
    assert result["decision"] is None and result["plan"] is None
    assert result["stages"]["DECISION"]["blocked_reason"] == "INPUT_INTEGRITY"
    assert "PCR" not in result["stages"]


@pytest.mark.parametrize("timezone", ["UTC", "Asia/Shanghai"])
@pytest.mark.parametrize("outcome", ["PROPOSAL", "NO_ACTION"])
def test_future_publication_clock_keeps_actual_database_session_timezone(
    isolated_research: ResearchHarness,
    monkeypatch: pytest.MonkeyPatch,
    timezone: str,
    outcome: str,
) -> None:
    # Each case starts with a new DB: this is two supported session settings,
    # not a claim that existing upstream history can switch timezones in place.
    def session_zone(connection: Any, record: Any, proxy: Any) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('TimeZone',%s,false)", (timezone,))
        connection.commit()

    event.listen(isolated_research.engine, "checkout", session_zone)
    try:
        h, _, runner, command = setup(isolated_research, monkeypatch)
        with isolated_research.engine.connect() as c:
            assert c.scalar(text("SELECT current_setting('TimeZone')")) == timezone
        if outcome == "NO_ACTION":
            command = no_action(command)
        run = admit(runner, command)
        result = runner.advance(run, BUDGET, 3)
        assert result["business_completed"]
        assert result["business_outcome"] == (
            "NO_ACTION" if outcome == "NO_ACTION" else "PLAN_FORMED"
        )
        assert result["decision"]["business_outcome"] == outcome
        assert h.fills.result(command["execution_ref"]["object_id"])["fill_count"] == 0
    finally:
        event.remove(isolated_research.engine, "checkout", session_zone)
