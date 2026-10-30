"""Adopted synthetic exact permission checks; never infer real authority from UNKNOWN."""

from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from trading_system.approval.contracts import ApprovalCommand
from trading_system.de.application import TradingCalendar


def disposition(command: ApprovalCommand, frozen: dict[str, Any]) -> str:
    policy = frozen["policy"]
    plan = frozen["plan_input"]["plan"]
    if (
        policy["method"]
        not in {
            "approval.synthetic-exact@1",
            "approval.synthetic-target-opening@2",
            "approval.synthetic-replanning-opening@3",
        }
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
    result = {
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
    if frozen["policy"]["method"] in {
        "approval.synthetic-target-opening@2",
        "approval.synthetic-replanning-opening@3",
    }:
        calendar_input = frozen["opening_calendar"]
        calendar = TradingCalendar.model_validate(calendar_input["calendar"])
        if datetime.fromisoformat(calendar_input["system_available_at"]) > issued:
            raise ValueError("Calendar must be known before actual authorization issuance")
        day = issued.astimezone(ZoneInfo(calendar.timezone)).date()
        calendar.session(day)
        target = day + timedelta(days=1)
        while target <= calendar.end and calendar.session(target).status != "OPEN":
            target += timedelta(days=1)
        if target > calendar.end:
            raise ValueError("No known next available trading day")
        opening = datetime.combine(target, time(9, 30), ZoneInfo(calendar.timezone)).astimezone(UTC)
        cutoff = datetime.combine(target, time(9, 35), ZoneInfo(calendar.timezone)).astimezone(UTC)
        if datetime.fromisoformat(frozen["plan_input"]["expires_at"]) < cutoff:
            raise ValueError("Fresh Plan/Action expiry must cover target opening and cutoff")
        result.update(
            contract_version="approval.target-opening-authorization@2",
            authorization_ref={"object_id": command.decision_id + ":authorization", "version": "2"},
            valid_from=opening.isoformat(),
            expires_at=cutoff.isoformat(),
            target_opening={
                "calendar_ref": calendar_input["calendar_ref"],
                "trade_date": target.isoformat(),
                "market_at": opening.isoformat(),
                "exclusive_cutoff_at": cutoff.isoformat(),
            },
        )
        basis = frozen["opening_basis"]
        result["market_basis"] = {
            "snapshot_ref": basis["snapshot_ref"],
            "instrument_ref": basis["snapshot"]["input"]["instrument_ref"],
            "rule_ref": basis["snapshot"]["input"]["rule_ref"],
        }
    if frozen["policy"]["method"] == "approval.synthetic-replanning-opening@3":
        result["contract_version"] = "approval.replanning-opening-authorization@3"
        result["authorization_ref"]["version"] = "3"
    return result
