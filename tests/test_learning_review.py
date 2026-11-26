"""T22 pure/real-CAS evidence only; fixture ports are not a PostgreSQL Owner proof."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from trading_system.learning.application import evaluate
from trading_system.learning.contracts import EvaluationHorizon, ReviewCommand
from trading_system.learning.infrastructure import ReviewArtifacts, encoded
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import FixedClock


def ref(name: str, version: Any = "1") -> dict[str, Any]:
    return {"object_id": name, "version": version}


BASE = "2026-11-20T07:00:00+00:00"
DECLARED = "2026-11-20T08:00:00+00:00"
START = "2026-11-21T01:30:00+00:00"
END = "2026-11-24T07:00:00+00:00"
NOW = datetime(2026, 11, 25, tzinfo=UTC)


def market(name: str, at: str, price: str) -> dict[str, Any]:
    return {
        "snapshot_ref": ref(name),
        "published_at": at,
        "snapshot": {
            "owner": "de",
            "fixture": True,
            "input": {"instrument_ref": ref("byd-instrument")},
            "members": [
                {
                    "system_available_at": at,
                    "record": {
                        "provenance": {"available_at": at, "first_observed_at": at},
                        "data": {
                            "kind": "DAILY_BAR",
                            "symbol": "002594.SZ",
                            "currency": "CNY",
                            "price_unit": "CNY_PER_SHARE",
                            "price_basis": "UNADJUSTED",
                            "market_at": at,
                            "status": "TRADED",
                            "close": price,
                        },
                    },
                }
            ],
        },
    }


def vectors() -> tuple[EvaluationHorizon, ReviewCommand, dict[str, Any]]:
    horizon = EvaluationHorizon.model_validate_json(
        encoded(
            {
                "contract_version": "learning.horizon@1",
                "applicability": "SYNTHETIC_TEST_ONLY",
                "protocol_version": "learning.single-buy-mark-to-market@1",
                "horizon_id": "synthetic-byd",
                "version": 1,
                "supersedes_key": None,
                "original_plan_ref": ref("original"),
                "initial_state_ref": ref("portfolio-run", 0),
                "baseline_at": BASE,
                "start_at": START,
                "end_at": END,
                "benchmark": "BYD_UNADJUSTED_BUY_HOLD_GROSS@1",
                "baseline_kinds": ["NO_ACTION_HOLD", "ORIGINAL_PLAN", "SIMPLE_MARKET"],
                "dataset_role": "DISCOVERY",
                "dataset_ref": ref("synthetic-fixture"),
                "experiment_ref": ref("synthetic-test"),
            }
        )
    )
    cmd = ReviewCommand.model_validate(
        {
            "contract_version": "learning.review@1",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "horizon_key": "sha256/aa/" + "a" * 64,
            "decision_ref": ref("decision"),
            "plan_ref": ref("actual"),
            "fill_ref": ref("execution"),
            "accounting_ref": ref("booking"),
            "end_market_ref": ref("end-market"),
        }
    )
    state = {
        "state_ref": ref("portfolio-run", 0),
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
        "currency": "CNY",
        "positions": [],
        "confirmed_cash": "1000000.00",
        "ledger_event_ids": ["genesis"],
        "as_of": BASE,
    }
    target = {
        "instrument": "002594.SZ",
        "currency": "CNY",
        "direction": "BUY",
        "shares": 100,
        "price": "100",
    }
    original: dict[str, Any] = {
        "owner": "pcr",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "plan_ref": ref("original"),
        "state_ref": state["state_ref"],
        "generated_at": BASE,
        "market_ref": ref("base-market"),
        "actions": [
            {
                "owner": "pcr",
                "plan_ref": ref("original"),
                "action_ref": ref("original:action"),
                "economic_target": target,
            }
        ],
    }
    actual = deepcopy(original)
    actual.update(plan_ref=ref("actual"), candidate_ref=ref("proposal"), generated_at=DECLARED)
    actual["actions"][0].update(plan_ref=ref("actual"), action_ref=ref("actual:action"))
    fill = {
        "owner": "execution",
        "contract_version": "execution.fill-fact@1",
        "model_version": "execution.target-opening-fill@1",
        "instrument_ref": ref("byd-instrument"),
        "plan_ref": ref("actual"),
        "action_ref": ref("actual:action"),
        "state_ref": state["state_ref"],
        "direction": "BUY",
        "shares": 100,
        "currency": "CNY",
        "price": "101",
        "market_at": START,
        "published_at": START,
        "mode": {"environment": "TEST", "portfolio_mode": "SHADOW", "approval_path": "AUTO"},
        "costs": {"is_fill_cost_fact": True, "total_cost": "5"},
    }
    after = {
        **state,
        "state_ref": ref("portfolio-run", 1),
        "confirmed_cash": "989895",
        "ledger_event_ids": ["genesis", "fill-event"],
        "positions": {"byd": {"shares": 100, "instrument_ref": ref("byd-instrument")}},
        "approval_path": "AUTO",
        "as_of": START,
    }
    decision = {
        "decision_ref": ref("decision"),
        "owner": "decision",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "business_completed": True,
        "business_outcome": "PROPOSAL",
        "proposal": {"proposal_ref": ref("proposal")},
        "thesis_ref": ref("thesis"),
        "generated_at": BASE,
    }
    chain = {
        "thesis": {
            "thesis_ref": ref("thesis"),
            "assessment_ref": ref("research"),
            "generated_at": BASE,
            "gateway": {"request_id": "model", "call_id": "call"},
        },
        "research": {
            "assessment_ref": ref("research"),
            "model_request_id": "model",
            "model_call_id": "call",
            "generated_at": BASE,
        },
        "model": {
            "model_request_id": "model",
            "call_id": "call",
            "result_at": BASE,
            "usage": {"input_tokens": 10, "output_tokens": 5, "cost_amount": None},
        },
    }
    return (
        horizon,
        cmd,
        {
            "initial_state": state,
            "original_plan": original,
            "decision": decision,
            "research_chain": chain,
            "plan": actual,
            "fill": {
                "execution_ref": ref("execution"),
                "owner": "execution",
                "outcome": "FILLED",
                "fill_count": 1,
                "fill": fill,
            },
            "booking": {
                "command_ref": ref("booking"),
                "fill_ref": ref("execution"),
                "state_ref": after["state_ref"],
                "state": after,
                "event_id": "fill-event",
            },
            "baseline_market": market("base-market", BASE, "100"),
            "end_market": market("end-market", END, "110"),
        },
    )


def test_three_baselines_four_evaluations_without_causal_claim() -> None:
    h, c, facts = vectors()
    result = evaluate(h, c, facts, NOW)
    assert result["baselines"]["NO_ACTION_HOLD"]["incremental_effect_cny"] == "895"
    assert result["baselines"]["ORIGINAL_PLAN"]["gross_mark_to_market_cny"] == "1000"
    assert result["baselines"]["ORIGINAL_PLAN"]["net_incremental_effect_cny"] is None
    assert result["baselines"]["SIMPLE_MARKET"]["gross_return"] == "1/10"
    assert set(result["evaluations"]) == {
        "ResearchQuality",
        "DecisionQuality",
        "ActionQuality",
        "ResourceEfficiency",
    }
    assert result["evaluations"]["ResourceEfficiency"]["total_tokens"] == 15
    assert result["evaluations"]["ActionQuality"]["causal_improvement"] == "UNKNOWN"
    assert result["production_activation"] is False


@pytest.mark.parametrize(
    "path,value",
    [
        (("initial_state", "environment"), "PROD"),
        (("plan", "state_ref"), ref("wrong-run", 0)),
        (("plan", "candidate_ref"), ref("unrelated-proposal")),
        (("fill", "fill", "action_ref"), ref("wrong-action")),
        (("fill", "fill", "mode", "portfolio_mode"), "LIVE"),
        (("fill", "fill", "model_version"), "unknown-execution-model"),
        (("fill", "fill", "published_at"), "2026-11-26T00:00:00+00:00"),
        (("fill", "fill", "costs", "total_cost"), None),
        (("booking", "fill_ref"), ref("wrong-fill")),
        (("booking", "state", "confirmed_cash"), "990000"),
        (("research_chain", "model", "call_id"), "unrelated-call"),
        (("research_chain", "model", "result_at"), END),
    ],
)
def test_bad_chain_rejected(path: tuple[str, ...], value: Any) -> None:
    h, c, facts = vectors()
    node = facts
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    with pytest.raises(ValueError):
        evaluate(h, c, facts, NOW)


def test_unknown_price_and_tokens_do_not_become_zero() -> None:
    h, c, facts = vectors()
    facts["end_market"]["snapshot"]["members"][0]["record"]["data"].update(
        status="NO_DATA", close=None
    )
    facts["research_chain"]["model"]["usage"]["input_tokens"] = None
    result = evaluate(h, c, facts, NOW)
    assert result["maturity"] == "UNKNOWN"
    assert result["baselines"]["NO_ACTION_HOLD"]["incremental_effect_cny"] is None
    assert result["evaluations"]["ResourceEfficiency"]["total_tokens"] is None


def test_no_action_requires_explicit_decision_and_does_not_claim_no_other_effects() -> None:
    h, c, facts = vectors()
    c = c.model_copy(update={"plan_ref": None, "fill_ref": None, "accounting_ref": None})
    with pytest.raises(ValueError, match="NO_ACTION"):
        evaluate(h, c, facts, NOW)
    facts["decision"].update(business_outcome="NO_ACTION", proposal=None)
    result = evaluate(h, c, facts, NOW)
    assert result["outcome"] == "NO_ACTION"
    assert result["action_delta"]["actual_cash_delta"] is None
    assert result["baselines"]["NO_ACTION_HOLD"]["incremental_effect_cny"] is None


class FixtureFacts:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    def plan(self, transaction: object, exact: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(self.data["original_plan" if exact == ref("original") else "plan"])

    def state(self, transaction: object, exact: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(self.data["initial_state"])

    def decision(self, transaction: object, exact: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(self.data["decision"])

    def research_chain(self, transaction: object, decision: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(self.data["research_chain"])

    def fill(self, transaction: object, exact: dict[str, Any], run: str) -> dict[str, Any]:
        return deepcopy(self.data["fill"])

    def booking(self, transaction: object, exact: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(self.data["booking"])

    def market(self, transaction: object, exact: dict[str, Any]) -> dict[str, Any]:
        return deepcopy(
            self.data["baseline_market" if exact == ref("base-market") else "end_market"]
        )


def test_cas_declaration_review_replay_and_nonactivating_proposal(tmp_path: Path) -> None:
    h, c, data = vectors()
    cas, facts = LocalCAS(tmp_path / "TEST"), FixtureFacts(data)
    declarations = ReviewArtifacts("TEST", cas, FixedClock(datetime.fromisoformat(DECLARED)), facts)
    key = declarations.declare(None, h)
    c = c.model_copy(update={"horizon_key": key})
    service = ReviewArtifacts("TEST", cas, FixedClock(NOW), facts)
    result_key = service.review(None, c)
    assert service.review(None, c) == result_key
    assert service.read_review(result_key)["outcome"] == "BUY"
    proposal = json.loads(
        cas.read(service.propose(result_key, kind="SIMPLIFY", reason="Investigate cost"))
    )
    assert proposal["activation_authority"] is False
    assert proposal["status"] == "PROPOSED_UNVALIDATED"
    with pytest.raises(ValueError):
        service.propose(result_key, kind="ACTIVATE", reason="forbidden")
    with pytest.raises(ValueError, match="before observation"):
        service.declare(None, h)
    with pytest.raises(ValueError, match="TEST"):
        ReviewArtifacts("PROD", cas, FixedClock(NOW), facts)


def test_invalid_chain_writes_no_review_artifact(tmp_path: Path) -> None:
    h, c, data = vectors()
    cas, facts = LocalCAS(tmp_path / "TEST"), FixtureFacts(data)
    key = ReviewArtifacts("TEST", cas, FixedClock(datetime.fromisoformat(DECLARED)), facts).declare(
        None, h
    )
    before = sorted(p for p in cas.root.rglob("*") if p.is_file())
    data["booking"]["fill_ref"] = ref("wrong-fill")
    with pytest.raises(ValueError):
        ReviewArtifacts("TEST", cas, FixedClock(NOW), facts).review(
            None, c.model_copy(update={"horizon_key": key})
        )
    assert sorted(p for p in cas.root.rglob("*") if p.is_file()) == before


@pytest.mark.parametrize("field", ["price_basis", "market_at", "symbol"])
def test_wrong_market_basis_rejected(field: str) -> None:
    h, c, facts = vectors()
    facts["end_market"]["snapshot"]["members"][0]["record"]["data"][field] = "WRONG"
    with pytest.raises(ValueError):
        evaluate(h, c, facts, NOW)


def test_unknown_availability_preserved_and_future_member_rejected() -> None:
    h, c, facts = vectors()
    member = facts["end_market"]["snapshot"]["members"][0]
    member["record"]["provenance"]["available_at"] = None
    assert evaluate(h, c, facts, NOW)["maturity"] == "UNKNOWN"
    member["record"]["provenance"]["available_at"] = END
    member["system_available_at"] = "2026-11-26T00:00:00+00:00"
    with pytest.raises(ValueError, match="not actually available"):
        evaluate(h, c, facts, NOW)


def test_horizon_revisions_keep_old_bytes_and_require_preobservation_freeze(tmp_path: Path) -> None:
    h, _, data = vectors()
    cas, facts = LocalCAS(tmp_path / "TEST"), FixtureFacts(data)
    service = ReviewArtifacts("TEST", cas, FixedClock(datetime.fromisoformat(DECLARED)), facts)
    original_key = service.declare(None, h)
    original_bytes = cas.read(original_key)
    revised = h.model_copy(
        update={
            "version": 2,
            "supersedes_key": original_key,
            "end_at": datetime(2026, 11, 25, 7, tzinfo=UTC),
        }
    )
    revised_key = service.declare(None, revised)
    assert revised_key != original_key
    assert cas.read(original_key) == original_bytes
    assert service.read_horizon(revised_key).version == 2
    late = revised.model_copy(
        update={
            "start_at": datetime(2026, 11, 26, tzinfo=UTC),
            "end_at": datetime(2026, 11, 27, tzinfo=UTC),
        }
    )
    with pytest.raises(ValueError, match="lineage"):
        ReviewArtifacts("TEST", cas, FixedClock(NOW), facts).declare(None, late)


def test_horizon_and_command_reject_hidden_activation_or_incomplete_effect() -> None:
    h, c, _ = vectors()
    with pytest.raises(ValueError):
        EvaluationHorizon.model_validate_json(
            encoded({**h.model_dump(mode="json"), "activate": True})
        )
    with pytest.raises(ValueError):
        ReviewCommand.model_validate({**c.model_dump(), "fill_ref": None})
