"""Pure issuance boundary checks; production authority is validated by Owner tests."""

from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from trading_system.approval.application import envelope
from trading_system.approval.contracts import ApprovalCommand

ISSUED = datetime.fromisoformat("2026-10-26T12:00:00+00:00")
CUTOFF = datetime.fromisoformat("2026-10-27T01:35:00+00:00")


def inputs() -> tuple[ApprovalCommand, dict[str, Any]]:
    ref = {"object_id": "SYNTHETIC:plan", "version": "1"}
    action = {"object_id": "SYNTHETIC:action", "version": "1"}
    state = {"object_id": "SYNTHETIC:state", "version": 0}
    binding = {"plan_ref": ref, "action_ref": action, "state_ref": state}
    command = ApprovalCommand.model_validate(
        {
            "contract_version": "approval.decide@1",
            "applicability": "SYNTHETIC_TEST_ONLY",
            "decision_id": str(uuid4()),
            "path": "AUTO",
            **binding,
            "policy_snapshot_ref": {"object_id": "SYNTHETIC:policy", "version": "1"},
            "display_ref": None,
            "disposition": None,
        }
    )
    calendar_ref = {"object_id": "SYNTHETIC:calendar", "version": "1"}
    frozen = {
        "local_principal": "posix-uid:1",
        "policy": {
            "method": "approval.synthetic-target-opening@2",
            "parameters": {"local_principal": "posix-uid:1", "auto_allowlist": [binding]},
        },
        "plan_input": {
            "environment": "TEST",
            "portfolio_mode": "SHADOW",
            "expires_at": CUTOFF.isoformat(),
            "plan": {
                "real_investment_eligibility": "UNKNOWN",
                "plan_ref": ref,
                "state_ref": state,
                "policy": {},
                "actions": [{"action_ref": action, "scope": {}, "economic_target": {}}],
            },
        },
        "opening_calendar": {
            "calendar_ref": calendar_ref,
            "system_available_at": (ISSUED - timedelta(seconds=1)).isoformat(),
            "calendar": {
                "kind": "CALENDAR",
                "venue": "SYNTHETIC",
                "timezone": "Asia/Shanghai",
                "start": "2026-10-26",
                "end": "2026-10-27",
                "sessions": [
                    {"day": "2026-10-26", "status": "OPEN"},
                    {"day": "2026-10-27", "status": "OPEN"},
                ],
            },
        },
        "opening_basis": {
            "snapshot_ref": ref,
            "snapshot": {"input": {"instrument_ref": ref, "rule_ref": ref}},
        },
    }
    return command, frozen


def test_new_target_is_absolute_and_old_five_minute_envelope_has_no_added_fields() -> None:
    command, frozen = inputs()
    result = envelope(command, frozen, ISSUED)
    assert result is not None
    assert result["valid_from"] == "2026-10-27T01:30:00+00:00"
    assert result["expires_at"] == CUTOFF.isoformat()
    assert result["authorization_ref"]["version"] == "2"
    assert "price" not in result["target_opening"]
    legacy = deepcopy(frozen)
    legacy["policy"]["method"] = "approval.synthetic-exact@1"
    old = envelope(command, legacy, ISSUED)
    assert old is not None and old["contract_version"] == "approval.authorization@1"
    assert old["expires_at"] == (ISSUED + timedelta(minutes=5)).isoformat()
    assert "target_opening" not in old and "market_basis" not in old


@pytest.mark.parametrize("expiry", [ISSUED, CUTOFF - timedelta(microseconds=1)])
def test_expired_or_short_new_plan_is_never_renewed(expiry: datetime) -> None:
    command, frozen = inputs()
    frozen["plan_input"]["expires_at"] = expiry.isoformat()
    original = deepcopy(frozen)
    with pytest.raises(ValueError):
        envelope(command, frozen, ISSUED)
    assert frozen == original


def test_unavailable_calendar_or_unknown_next_day_cannot_authorize() -> None:
    command, frozen = inputs()
    frozen["opening_calendar"]["system_available_at"] = (
        ISSUED + timedelta(microseconds=1)
    ).isoformat()
    with pytest.raises(ValueError, match="known"):
        envelope(command, frozen, ISSUED)
    frozen["opening_calendar"]["system_available_at"] = ISSUED.isoformat()
    frozen["opening_calendar"]["calendar"]["sessions"][1]["status"] = "CLOSED"
    with pytest.raises(ValueError, match="No known"):
        envelope(command, frozen, ISSUED)
