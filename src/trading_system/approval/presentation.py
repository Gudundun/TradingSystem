"""T13-B approval display: deterministic readable summary of one complete ``pcr.plan@1``.

The caller supplies the Plan JSON it read from the formal Plan Owner. This module
validates only the structure needed for presentation and renders it. It does not
authenticate the source, approve anything, create Authorization, decide AUTO
rules or validity, read a clock/database, or emit IO. Nothing here is an
investment verdict, and a human action on this text must not change the Plan's
economic target.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Final

CONTRACT_VERSION: Final = "approval.display@1"
PLAN_OWNER: Final = "pcr"
PLAN_CONTRACT_VERSION: Final = "pcr.plan@1"
APPLICABILITY: Final = "SYNTHETIC_TEST_ONLY"
REAL_ELIGIBILITY_UNKNOWN: Final = "UNKNOWN"
HUMAN_OPTIONS: Final = ("APPROVE", "REJECT", "DEFER", "REQUEST_REEVALUATION")

_REQUIRED_FIELDS: Final = (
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


def _canonical_json(value: object, label: str) -> str:
    """Strict canonical JSON used for hashing; NaN and non-JSON values are refused."""
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            ensure_ascii=True,
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label} is not canonical JSON: {error}") from error


def _render(value: object, label: str) -> str:
    """Readable indented JSON; non-ASCII text stays visible for the human reader."""
    try:
        return json.dumps(
            value,
            sort_keys=True,
            indent=2,
            allow_nan=False,
            ensure_ascii=False,
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label} is not renderable JSON: {error}") from error


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _require_object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{label} must be a non-empty object")
    result: dict[str, Any] = {}
    for key, child in value.items():
        if not isinstance(key, str):
            raise ValueError(f"{label} keys must be strings")
        result[key] = child
    return result


def _require_nonblank_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{label} must be a nonblank string")
    return value


def _require_ref(value: object, label: str) -> dict[str, Any]:
    ref = _require_object(value, label)
    if set(ref) != {"object_id", "version"}:
        raise ValueError(f"{label} must contain exactly object_id and version")
    for key in ("object_id", "version"):
        _require_nonblank_string(ref[key], f"{label}.{key}")
    return ref


def _require_actions(value: object, plan_ref: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise ValueError("plan.actions must be a non-empty list")
    actions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        label = f"plan.actions[{index}]"
        action = _require_object(item, label)
        if action.get("owner") != PLAN_OWNER:
            raise ValueError(f"{label}.owner must be {PLAN_OWNER!r}")
        action_ref = _require_ref(action.get("action_ref"), f"{label}.action_ref")
        identity = _canonical_json(action_ref, f"{label}.action_ref")
        if identity in seen:
            raise ValueError(f"{label}.action_ref is not unique")
        seen.add(identity)
        if action.get("plan_ref") != plan_ref:
            raise ValueError(f"{label}.plan_ref must equal plan.plan_ref")
        _require_object(action.get("scope"), f"{label}.scope")
        _require_object(action.get("economic_target"), f"{label}.economic_target")
        actions.append(action)
    return actions


def _validate(
    plan: object,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    if not isinstance(plan, dict):
        raise ValueError("plan must be a JSON object")
    plan_object = _require_object(plan, "plan")
    for field in _REQUIRED_FIELDS:
        if field not in plan_object:
            raise ValueError(f"plan is missing required field {field!r}")

    if plan_object["owner"] != PLAN_OWNER:
        raise ValueError(f"plan.owner must be {PLAN_OWNER!r}")
    if plan_object["contract_version"] not in {PLAN_CONTRACT_VERSION, "pcr.plan@2"}:
        raise ValueError(f"plan.contract_version must be {PLAN_CONTRACT_VERSION!r}")
    if plan_object["contract_version"] == "pcr.plan@2" and (
        plan_object.get("method") != "pcr.single-buy-replanning@2"
        or "planning_snapshot_ref" not in plan_object.get("target", {}).get("economic_target", {})
    ):
        raise ValueError("Explicit complete replanning Plan required")
    if plan_object["applicability"] != APPLICABILITY:
        raise ValueError(f"plan.applicability must be {APPLICABILITY!r}")
    if plan_object["execution_authority"] is not False:
        raise ValueError("plan.execution_authority must be false")
    if plan_object["real_investment_eligibility"] != REAL_ELIGIBILITY_UNKNOWN:
        raise ValueError("plan.real_investment_eligibility must remain UNKNOWN")

    plan_ref = _require_ref(plan_object["plan_ref"], "plan.plan_ref")
    state_ref = _require_object(plan_object["state_ref"], "plan.state_ref")
    if set(state_ref) != {"object_id", "version"}:
        raise ValueError("StateRef requires exact object_id/version")
    _require_nonblank_string(state_ref["object_id"], "plan.state_ref.object_id")
    if (
        type(state_ref["version"]) is not int
        or state_ref["version"] < 0
        or (plan_object["contract_version"] == PLAN_CONTRACT_VERSION and state_ref["version"] != 0)
    ):
        raise ValueError("Formal Portfolio Genesis StateRef requires integer zero")
    _require_object(plan_object["candidate_ref"], "plan.candidate_ref")
    _require_object(plan_object["market_ref"], "plan.market_ref")
    _require_object(plan_object["policy"], "plan.policy")
    _require_object(plan_object["target"], "plan.target")
    _require_object(plan_object["risk_assessment"], "plan.risk_assessment")
    _require_object(plan_object["construction_evaluation"], "plan.construction_evaluation")
    _require_object(plan_object["upstream_status"], "plan.upstream_status")
    _require_nonblank_string(plan_object["generated_at"], "plan.generated_at")
    actions = _require_actions(plan_object["actions"], plan_ref)

    # Canonicalization proves the complete input is ordinary finite JSON, including
    # fields this presentation does not interpret by name.
    _canonical_json(plan_object, "plan")
    return plan_object, plan_ref, state_ref, actions


def _build_text(
    plan: dict[str, Any],
    plan_ref: dict[str, Any],
    state_ref: dict[str, Any],
    actions: list[dict[str, Any]],
) -> str:
    display_contract = (
        CONTRACT_VERSION
        if plan["contract_version"] == PLAN_CONTRACT_VERSION
        else "approval.display@2"
    )
    lines: list[str] = [
        "=" * 72,
        "审批可读摘要 / APPROVAL DISPLAY",
        f"contract_version: {display_contract}",
        "=" * 72,
        "",
        "【醒目声明 / PROMINENT NOTICE】",
        "SYNTHETIC / TEST / SHADOW：本计划只用于合成测试与影子流程，不是真实交易指令。",
        "真实投资资格 real_investment_eligibility: UNKNOWN —— 未验证，不表示真实投资适配性。",
        "本展示不产生审批权限、授权、执行资格或成交事实，也不构成投资建议。",
        "",
        "【精确引用 / EXACT REFERENCES】",
        "PlanVersion / plan_ref:",
        _render(plan_ref, "plan.plan_ref"),
        "StateRef:",
        _render(state_ref, "plan.state_ref"),
        "Policy:",
        _render(plan["policy"], "plan.policy"),
        "",
        "【生成时间 / GENERATED AT】",
        _require_nonblank_string(plan["generated_at"], "plan.generated_at"),
        "",
        "【上游状态与 UNKNOWN / UPSTREAM STATUS】",
        "upstream_status:",
        _render(plan["upstream_status"], "plan.upstream_status"),
        f"real_investment_eligibility: {REAL_ELIGIBILITY_UNKNOWN}",
        "investment_value:",
        _render(plan["investment_value"], "plan.investment_value"),
        "",
        "【候选与行情引用 / CANDIDATE AND MARKET REFERENCES】",
        "candidate_ref:",
        _render(plan["candidate_ref"], "plan.candidate_ref"),
        "market_ref:",
        _render(plan["market_ref"], "plan.market_ref"),
        "",
        f"【动作 / ACTIONS ({len(actions)})】",
    ]
    for index, action in enumerate(actions, start=1):
        lines.extend(
            [
                f"--- action {index} ---",
                "ActionRef / action_ref:",
                _render(action["action_ref"], f"plan.actions[{index - 1}].action_ref"),
                "ActionScope / scope:",
                _render(action["scope"], f"plan.actions[{index - 1}].scope"),
                "economic_target（全部字段 / all fields）:",
                _render(
                    action["economic_target"],
                    f"plan.actions[{index - 1}].economic_target",
                ),
            ]
        )
    lines.extend(
        [
            "",
            "【完整计划 / COMPLETE PLAN（缩进排序 JSON，包含全部字段与未知值）】",
            _render(plan, "plan"),
            "",
            "【人工处置 / HUMAN OPTIONS】",
            "仅允许以下四种正式 HUMAN 处置：",
            *(f"- {option}" for option in HUMAN_OPTIONS),
            "审批不会改变 PortfolioPlan 的经济目标，也不表示真实投资适配性、授权或可执行性。",
            "AUTO 是独立的 ApprovalPath，不是人工处置；本清单不提供 AUTO 选项。",
        ]
    )
    return "\n".join(lines)


def build_display(plan: dict[str, Any]) -> dict[str, Any]:
    """Build the four-key ``approval.display@1`` manifest; invalid input raises ValueError."""
    plan_object, plan_ref, state_ref, actions = _validate(plan)
    text = _build_text(plan_object, plan_ref, state_ref, actions)
    return {
        "contract_version": CONTRACT_VERSION
        if plan_object["contract_version"] == PLAN_CONTRACT_VERSION
        else "approval.display@2",
        "plan_hash": _sha256_text(_canonical_json(plan_object, "plan")),
        "text": text,
        "display_hash": _sha256_text(text),
    }


def verify_display(plan: dict[str, Any], display: dict[str, Any]) -> None:
    """Rebuild the manifest and require exact equality, rejecting added or altered fields."""
    if not isinstance(display, dict):
        raise ValueError("display must be a JSON object")
    expected = build_display(plan)
    if display != expected:
        raise ValueError("display manifest does not match the rebuilt Plan display")
