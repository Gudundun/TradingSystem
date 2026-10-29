"""T13-B approval display tests over one synthetic, complete ``pcr.plan@1``.

Every value below is an arbitrary synthetic test vector. Nothing here is an
adopted investment limit, approval, real eligibility or execution permission,
and no test touches PostgreSQL, a clock, the network or real records.
"""

import copy
import hashlib
import json
from typing import Any, cast

import pytest

from trading_system.approval.presentation import build_display, verify_display

OPTIONS = ("APPROVE", "REJECT", "DEFER", "REQUEST_REEVALUATION")
REQUIRED_FIELDS = (
    "owner",
    "contract_version",
    "applicability",
    "plan_ref",
    "state_ref",
    "candidate_ref",
    "market_ref",
    "policy",
    "target",
    "risk_assessment",
    "construction_evaluation",
    "actions",
    "upstream_status",
    "real_investment_eligibility",
    "investment_value",
    "execution_authority",
    "generated_at",
)


def canonical_hash(plan: dict[str, Any]) -> str:
    encoded = json.dumps(
        plan,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        ensure_ascii=True,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def synthetic_target(*, instrument: str = "002594.SZ", shares: int = 900) -> dict[str, Any]:
    return {
        "instrument": instrument,
        "direction": "BUY",
        "currency": "CNY",
        "price": "100.00",
        "buy_lot_shares": 100,
        "shares": shares,
        "target_notional": "90000.00",
        "remaining_cash": "910000.00",
        "maximum_notional": "100000.00",
        "equity": "1000000.00",
        "constraint_check": {
            "outcome": "PASS",
            "checks": {"max_instrument_fraction": "PASS", "min_cash_fraction": "PASS"},
        },
        "candidate_unknowns": ["REAL_STRICT_PIT", "INVESTMENT_VALUE"],
    }


def synthetic_action(
    plan_ref: dict[str, Any],
    *,
    suffix: str = "1",
    instrument: str = "002594.SZ",
    shares: int = 900,
) -> dict[str, Any]:
    return {
        "owner": "pcr",
        "action_ref": {"object_id": f"action-synthetic-t13-{suffix}", "version": "1"},
        "plan_ref": dict(plan_ref),
        "scope": {
            "owner": "pcr",
            "scope_ref": {
                "object_id": f"action-synthetic-t13-{suffix}:scope",
                "version": "1",
            },
            "instrument": instrument,
            "direction": "BUY",
            "shares": shares,
        },
        "economic_target": synthetic_target(instrument=instrument, shares=shares),
    }


def base_plan() -> dict[str, Any]:
    plan_ref = {"object_id": "plan-synthetic-t13", "version": "2"}
    state_ref = {"object_id": "state-synthetic-t13", "version": 0}
    candidate_ref = {"object_id": "candidate-synthetic-t13", "version": "1"}
    market_ref = {"object_id": "market-synthetic-t13", "version": "1"}
    snapshot_ref = {"object_id": "snapshot-synthetic-t13", "version": "1"}
    policy_ref = {"object_id": "policy-synthetic-t13", "version": "1"}
    target_ref = {"object_id": "plan-synthetic-t13:target", "version": "1"}
    risk_ref = {"object_id": "plan-synthetic-t13:risk", "version": "1"}
    evaluation_ref = {"object_id": "plan-synthetic-t13:evaluation", "version": "1"}
    target = synthetic_target()
    return {
        "owner": "pcr",
        "contract_version": "pcr.plan@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "plan_ref": plan_ref,
        "method": "pcr.single-buy-genesis@1",
        "expected_base_version": {"portfolio_state_version": 1, "plan_version": 1},
        "state_ref": state_ref,
        "candidate_ref": candidate_ref,
        "market_ref": market_ref,
        "policy": {
            "activated_at": "2026-10-29T00:00:00+00:00",
            "policy_snapshot_ref": policy_ref,
            "policy_version_ref": {"object_id": "PortfolioConstraintPolicy", "version": "1"},
            "method": "portfolio-constraint@1",
            "parameters": {
                "provenance": "SYNTHETIC_TEST",
                "operator": "SYNTHETIC-TEST-OPERATOR",
                "declaration": "SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY",
                "max_instrument_fraction": "0.10",
                "max_risk_asset_fraction": "0.10",
                "min_cash_fraction": "0.90",
            },
        },
        "input_snapshot_ref": snapshot_ref,
        "target": {
            "target_ref": target_ref,
            "input_snapshot_ref": snapshot_ref,
            "economic_target": target,
        },
        "risk_assessment": {
            "assessment_ref": risk_ref,
            "target_ref": target_ref,
            "policy_snapshot_ref": policy_ref,
            "decision": target["constraint_check"],
        },
        "construction_evaluation": {
            "evaluation_ref": evaluation_ref,
            "assessment_ref": risk_ref,
            "outcome": "PASS",
        },
        "actions": [synthetic_action(plan_ref)],
        "declaration": {
            "kind": "SYNTHETIC_OPERATOR_ASSERTION",
            "actor": "SYNTHETIC-TEST-OPERATOR",
            "input_acceptance": "SYNTHETIC_ENGINEERING_ONLY",
            "operational_exposure": "NONE_CONFIRMED",
        },
        "upstream_status": {
            "validity": "VALID",
            "readiness": {"state": "READY", "unknowns": ["INVESTMENT_VALUE"]},
            "consumer_acceptance": "UNKNOWN",
            "real_strict_pit": "UNKNOWN",
            "investment_value": "UNKNOWN",
        },
        "real_investment_eligibility": "UNKNOWN",
        "investment_value": "UNKNOWN",
        "execution_authority": False,
        "workflow_run_id": "run-synthetic-t13",
        "request_id": "request-synthetic-t13",
        "attempt_id": "attempt-synthetic-t13",
        "generated_at": "2026-10-29T05:30:00+00:00",
    }


def manifest_text(plan: dict[str, Any]) -> str:
    return cast(str, build_display(plan)["text"])


def plan_hash(plan: dict[str, Any]) -> str:
    return cast(str, build_display(plan)["plan_hash"])


def test_build_display_has_exact_contract_and_independent_hashes() -> None:
    plan = base_plan()
    display = build_display(plan)
    assert set(display) == {"contract_version", "plan_hash", "text", "display_hash"}
    assert display["contract_version"] == "approval.display@1"
    assert display["plan_hash"] == canonical_hash(plan)
    text = cast(str, display["text"])
    assert display["display_hash"] == sha256_text(text)
    assert display["display_hash"] == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_text_contains_prominent_notice_and_every_plan_field() -> None:
    plan = base_plan()
    text = manifest_text(plan)
    for marker in (
        "SYNTHETIC",
        "TEST",
        "SHADOW",
        "UNKNOWN",
        "本展示不产生审批权限、授权、执行资格或成交事实",
        "不表示真实投资适配性",
        "审批不会改变 PortfolioPlan 的经济目标",
        "AUTO 是独立的 ApprovalPath，不是人工处置",
        "仅允许以下四种正式 HUMAN 处置",
    ):
        assert marker in text

    for key in plan:
        assert f'"{key}"' in text
    for reference in (
        plan["plan_ref"],
        plan["state_ref"],
        plan["candidate_ref"],
        plan["market_ref"],
        plan["policy"]["policy_snapshot_ref"],
        plan["target"]["target_ref"],
        plan["risk_assessment"]["assessment_ref"],
        plan["construction_evaluation"]["evaluation_ref"],
    ):
        assert reference["object_id"] in text
    assert plan["generated_at"] in text
    assert plan["upstream_status"]["readiness"]["state"] in text
    assert "REAL_STRICT_PIT" in text

    for action in plan["actions"]:
        assert action["action_ref"]["object_id"] in text
        assert action["scope"]["instrument"] in text
        assert f'"shares": {action["scope"]["shares"]}' in text
        for key, value in action["economic_target"].items():
            assert f'"{key}"' in text
            if isinstance(value, (str, int)):
                assert json.dumps(value, ensure_ascii=False) in text

    options_section = text.split("【人工处置 / HUMAN OPTIONS】", 1)[1]
    listed = tuple(line[2:] for line in options_section.splitlines() if line.startswith("- "))
    assert listed == OPTIONS


def test_multiple_actions_are_all_rendered() -> None:
    plan = base_plan()
    plan["actions"].append(
        synthetic_action(plan["plan_ref"], suffix="2", instrument="000001.SZ", shares=300)
    )
    text = manifest_text(plan)
    assert "【动作 / ACTIONS (2)】" in text
    for action in plan["actions"]:
        assert action["action_ref"]["object_id"] in text
        assert action["scope"]["instrument"] in text
        assert f'"shares": {action["scope"]["shares"]}' in text


def test_nested_unknown_and_unmodelled_fields_are_not_dropped() -> None:
    plan = base_plan()
    plan["upstream_status"]["readiness"] = {
        "state": "UNKNOWN",
        "reasons": ["MISSING_INPUT"],
    }
    plan["experimental_note"] = {"状态": "UNKNOWN", "value": None}
    display = build_display(plan)
    text = cast(str, display["text"])
    assert '"MISSING_INPUT"' in text
    assert '"experimental_note"' in text
    assert '"状态": "UNKNOWN"' in text
    assert display["plan_hash"] == canonical_hash(plan)


def test_non_ascii_quotes_newlines_and_hash_escaping() -> None:
    plan = base_plan()
    instrument = '合成"标的"\n换行'
    plan["actions"][0]["scope"]["instrument"] = instrument
    plan["actions"][0]["economic_target"]["instrument"] = instrument
    display = build_display(plan)
    text = cast(str, display["text"])
    assert '合成\\"标的\\"' in text
    assert "\\n换行" in text
    assert json.dumps(instrument, ensure_ascii=False) in text
    assert display["plan_hash"] == canonical_hash(plan)
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert "\\u5408\\u6210" in canonical
    assert display["display_hash"] == sha256_text(text)


def test_repeat_build_is_identical_and_input_is_unchanged() -> None:
    plan = base_plan()
    before = copy.deepcopy(plan)
    first = build_display(plan)
    second = build_display(plan)
    assert first == second
    assert plan == before
    verify_display(plan, first)


def test_key_insertion_order_does_not_change_the_manifest() -> None:
    plan = base_plan()
    reversed_plan: dict[str, Any] = dict(reversed(list(copy.deepcopy(plan).items())))
    assert build_display(reversed_plan) == build_display(plan)


@pytest.mark.parametrize("field", ["contract_version", "plan_hash", "text", "display_hash"])
def test_verify_rejects_each_tampered_field(field: str) -> None:
    plan = base_plan()
    display = build_display(plan)
    tampered = dict(display)
    tampered[field] = f"{tampered[field]}-tampered"
    with pytest.raises(ValueError):
        verify_display(plan, tampered)


def test_verify_rejects_added_and_missing_keys() -> None:
    plan = base_plan()
    display = build_display(plan)
    added = {**display, "unexpected": "value"}
    removed = {key: value for key, value in display.items() if key != "text"}
    for candidate in (added, removed):
        with pytest.raises(ValueError):
            verify_display(plan, candidate)


def test_verify_rejects_rewritten_reference_even_with_matching_hash() -> None:
    plan = base_plan()
    display = build_display(plan)
    text = cast(str, display["text"])
    rewritten = text.replace("state-synthetic-t13", "state-forged-t13")
    assert rewritten != text
    tampered = dict(display)
    tampered["text"] = rewritten
    tampered["display_hash"] = sha256_text(rewritten)
    with pytest.raises(ValueError):
        verify_display(plan, tampered)


def test_verify_rejects_a_different_plan() -> None:
    display = build_display(base_plan())
    other = base_plan()
    other["generated_at"] = "2026-10-29T06:00:00+00:00"
    with pytest.raises(ValueError):
        verify_display(other, display)


def test_verify_requires_an_object_display() -> None:
    with pytest.raises(ValueError):
        verify_display(base_plan(), cast(dict[str, Any], []))


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_missing_required_field_is_rejected(field: str) -> None:
    plan = base_plan()
    del plan[field]
    with pytest.raises(ValueError, match=field):
        build_display(plan)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("owner", "decision"),
        ("contract_version", "pcr.plan@2"),
        ("applicability", "REAL_TRADING"),
        ("execution_authority", True),
        ("execution_authority", 0),
        ("real_investment_eligibility", "ELIGIBLE"),
        ("real_investment_eligibility", "UNKNOWN "),
    ],
)
def test_fixed_headers_and_eligibility_cannot_be_promoted(field: str, value: object) -> None:
    plan = base_plan()
    plan[field] = value
    with pytest.raises(ValueError):
        build_display(plan)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("plan_ref", {}),
        ("plan_ref", {"object_id": "plan-synthetic-t13"}),
        ("plan_ref", {"object_id": "", "version": "2"}),
        ("plan_ref", {"object_id": "   ", "version": "2"}),
        ("plan_ref", {"object_id": "plan-synthetic-t13", "version": "2", "extra": "x"}),
        ("plan_ref", "plan-synthetic-t13"),
        ("state_ref", {"object_id": "state-synthetic-t13", "version": 1}),
        ("state_ref", {"object_id": " state-synthetic-t13", "version": "1"}),
    ],
)
def test_inexact_references_are_rejected(field: str, value: object) -> None:
    plan = base_plan()
    plan[field] = value
    with pytest.raises(ValueError):
        build_display(plan)


@pytest.mark.parametrize(
    "field",
    [
        "target",
        "risk_assessment",
        "construction_evaluation",
        "candidate_ref",
        "market_ref",
        "policy",
        "upstream_status",
    ],
)
def test_required_objects_must_be_nonempty(field: str) -> None:
    plan = base_plan()
    plan[field] = {}
    with pytest.raises(ValueError):
        build_display(plan)
    plan[field] = "not-an-object"
    with pytest.raises(ValueError):
        build_display(plan)


@pytest.mark.parametrize("value", [[], {}, "actions", None])
def test_actions_must_be_a_nonempty_list(value: object) -> None:
    plan = base_plan()
    plan["actions"] = value
    with pytest.raises(ValueError):
        build_display(plan)


def test_duplicate_action_ref_is_rejected() -> None:
    plan = base_plan()
    plan["actions"].append(copy.deepcopy(plan["actions"][0]))
    with pytest.raises(ValueError, match="not unique"):
        build_display(plan)


def test_action_plan_ref_must_match_the_plan() -> None:
    plan = base_plan()
    other_ref = {"object_id": "other-plan", "version": "1"}
    plan["actions"].append(synthetic_action(other_ref, suffix="2"))
    with pytest.raises(ValueError, match="plan_ref"):
        build_display(plan)


def test_action_owner_must_be_pcr() -> None:
    plan = base_plan()
    plan["actions"][0]["owner"] = "decision"
    with pytest.raises(ValueError, match="owner"):
        build_display(plan)


@pytest.mark.parametrize("field", ["action_ref", "scope", "economic_target"])
def test_action_required_parts_are_validated(field: str) -> None:
    plan = base_plan()
    del plan["actions"][0][field]
    with pytest.raises(ValueError):
        build_display(plan)
    plan = base_plan()
    plan["actions"][0][field] = {}
    with pytest.raises(ValueError):
        build_display(plan)


@pytest.mark.parametrize("value", ["", "   ", 123, None])
def test_generated_at_must_be_a_nonblank_string(value: object) -> None:
    plan = base_plan()
    plan["generated_at"] = value
    with pytest.raises(ValueError):
        build_display(plan)


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), float("-inf"), object(), {"set"}, b"bytes"],
    ids=["nan", "inf", "neg-inf", "object", "set", "bytes"],
)
def test_non_finite_or_non_json_values_are_rejected(value: object) -> None:
    plan = base_plan()
    plan["policy"]["parameters"]["injected"] = value
    with pytest.raises(ValueError):
        build_display(plan)


def test_cyclic_plan_is_rejected() -> None:
    plan = base_plan()
    plan["cycle"] = plan
    with pytest.raises(ValueError):
        build_display(plan)


def test_plan_must_be_an_object() -> None:
    with pytest.raises(ValueError):
        build_display(cast(dict[str, Any], []))


def test_non_string_top_level_key_is_rejected() -> None:
    plan: dict[Any, Any] = {**base_plan(), 1: "not-json"}
    with pytest.raises(ValueError):
        build_display(cast(dict[str, Any], plan))


MUTABLE_FIELDS = (
    "method",
    "expected_base_version",
    "state_ref",
    "candidate_ref",
    "market_ref",
    "policy",
    "input_snapshot_ref",
    "target",
    "risk_assessment",
    "construction_evaluation",
    "actions",
    "declaration",
    "upstream_status",
    "investment_value",
    "workflow_run_id",
    "request_id",
    "attempt_id",
    "generated_at",
)


def mutate(plan: dict[str, Any], field: str) -> None:
    value = plan[field]
    if field == "state_ref":
        value["object_id"] += "-changed"
    elif isinstance(value, dict):
        value["_synthetic_change"] = "CHANGED"
    elif isinstance(value, list):
        value[0]["scope"]["shares"] = 100
        value[0]["economic_target"]["shares"] = 100
    elif isinstance(value, str):
        plan[field] = value + "-changed"
    else:
        raise AssertionError(f"no synthetic mutation for {field}")


@pytest.mark.parametrize("field", MUTABLE_FIELDS)
def test_any_mutable_input_field_changes_plan_hash(field: str) -> None:
    plan = base_plan()
    original = plan_hash(plan)
    mutate(plan, field)
    changed = build_display(plan)
    assert changed["plan_hash"] != original
    assert changed["plan_hash"] == canonical_hash(plan)


def test_plan_ref_change_changes_hash_and_requires_matching_actions() -> None:
    plan = base_plan()
    original = plan_hash(plan)
    plan["plan_ref"]["object_id"] += "-changed"
    for action in plan["actions"]:
        action["plan_ref"]["object_id"] = plan["plan_ref"]["object_id"]
    changed = plan_hash(plan)
    assert changed != original

    mismatched = base_plan()
    mismatched["plan_ref"]["object_id"] += "-changed"
    with pytest.raises(ValueError, match="plan_ref"):
        build_display(mismatched)


def test_unknown_extra_field_is_hashed_and_rendered() -> None:
    plan = base_plan()
    original = plan_hash(plan)
    plan["experimental_extension"] = {"状态": "UNKNOWN", "nested": [1, None, "原文"]}
    display = build_display(plan)
    assert display["plan_hash"] != original
    assert display["plan_hash"] == canonical_hash(plan)
    text = cast(str, display["text"])
    assert "experimental_extension" in text
    assert "原文" in text


def test_display_claims_no_authority_or_real_suitability() -> None:
    text = manifest_text(base_plan())
    assert "不是真实交易指令" in text
    assert "不表示真实投资适配性" in text
    assert "不产生审批权限" in text
    assert "不构成投资建议" in text
    assert "AUTO" in text
