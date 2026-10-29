"""Adopted synthetic exact permission checks; never infer real authority from UNKNOWN."""

from datetime import UTC, datetime, timedelta
from typing import Any

from trading_system.approval.contracts import ApprovalCommand


def disposition(command: ApprovalCommand, frozen: dict[str, Any]) -> str:
    policy = frozen["policy"]
    plan = frozen["plan_input"]["plan"]
    if (
        policy["method"] != "approval.synthetic-exact@1"
        or policy["parameters"]["local_principal"] != frozen["local_principal"]
        or frozen["plan_input"]["environment"] != "TEST"
        or frozen["plan_input"]["portfolio_mode"] != "SHADOW"
        or plan["real_investment_eligibility"] != "UNKNOWN"
        or command.plan_ref.model_dump() != plan["plan_ref"]
        or command.state_ref.model_dump() != plan["state_ref"]
        or not any(a["action_ref"] == command.action_ref.model_dump() for a in plan["actions"])
    ):
        raise ValueError("Invalid exact synthetic permission binding")
    if command.path == "HUMAN":
        receipt = frozen["display"]
        if (
            receipt["plan_ref"] != plan["plan_ref"]
            or receipt["local_principal"] != frozen["local_principal"]
        ):
            raise ValueError("Human action must bind its operator and exact displayed Plan")
        assert command.disposition is not None
        return command.disposition
    binding = {
        "plan_ref": command.plan_ref.model_dump(),
        "action_ref": command.action_ref.model_dump(),
        "state_ref": command.state_ref.model_dump(),
    }
    return "APPROVE" if binding in policy["parameters"]["auto_allowlist"] else "REJECT"


def envelope(
    command: ApprovalCommand, frozen: dict[str, Any], issued: datetime
) -> dict[str, Any] | None:
    if disposition(command, frozen) != "APPROVE":
        return None
    issued = issued.astimezone(UTC)
    expires = min(
        issued + timedelta(minutes=5),
        datetime.fromisoformat(frozen["plan_input"]["expires_at"]).astimezone(UTC),
    )
    if expires <= issued:
        raise ValueError("Expired Plan cannot authorize")
    plan = frozen["plan_input"]["plan"]
    action = next(a for a in plan["actions"] if a["action_ref"] == command.action_ref.model_dump())
    return {
        "contract_version": "approval.authorization@1",
        "owner": "approval",
        "authorization_ref": {"object_id": command.decision_id + ":authorization", "version": "1"},
        "decision_ref": {"object_id": command.decision_id, "version": "1"},
        "operator": frozen["local_principal"],
        "approval_path": command.path,
        "plan_ref": command.plan_ref.model_dump(),
        "action_ref": command.action_ref.model_dump(),
        "state_ref": command.state_ref.model_dump(),
        "action_scope": action["scope"],
        "economic_target": action["economic_target"],
        "policy_snapshot_ref": command.policy_snapshot_ref.model_dump(),
        "construction_policy": plan["policy"],
        "mode": {"environment": "TEST", "portfolio_mode": "SHADOW", "approval_path": command.path},
        "applicability": "SYNTHETIC_TEST_ONLY",
        "real_execution_eligibility": "UNKNOWN",
        "issued_at": issued.isoformat(),
        "valid_from": issued.isoformat(),
        "expires_at": expires.isoformat(),
    }
