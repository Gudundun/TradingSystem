"""Cross-process TEST policy lifecycle, AUTO, consumer check and revocation."""

import json
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.private_process import require_private_result
from tests.test_approval_integration import Harness
from tests.test_research_integration import ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env
from trading_system.platform.local_operator import local_principal

pytestmark = pytest.mark.integration


def test_cli_policy_auto_check_revoke(research: ResearchHarness, tmp_path: Path) -> None:
    h = Harness(research)
    path = tmp_path / "command.json"

    def cli(operation: str, value: dict[str, Any], *args: str, expected: int = 0) -> dict[str, Any]:
        path.write_text(json.dumps(value), encoding="utf-8")
        process = subprocess.run(
            ["uv", "run", "--locked", "system", operation, "--command-file", str(path), *args],
            capture_output=True,
            text=True,
        )
        # Failed commands log a redacted diagnostic to stderr; parse stdout only.
        require_private_result(process, expected=expected)
        return json.loads(process.stdout)  # type: ignore[no-any-return]

    version = str(uuid4())
    params = {
        "provenance": "SYNTHETIC_TEST",
        "local_principal": local_principal(),
        "declaration": "ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY",
        "auto_allowlist": [h.binding()],
    }
    head = cli(
        "approval-policy",
        {
            "action": "register",
            "version": version,
            "parameters": params,
            "reason": "synthetic adopted test",
        },
    )["head"]
    cli("approval-policy", {"action": "approve_test", "version": version, "reason": "TEST only"})
    active = cli(
        "approval-policy",
        {
            "action": "activate_test",
            "version": version,
            "expected_generation": head["generation"],
            "reason": "TEST only",
        },
    )
    command = h.command(path="AUTO")
    command["policy_snapshot_ref"] = active["head"]["policy_snapshot_ref"]
    budgets = (
        "--key",
        str(uuid4()),
        "--max-attempts",
        "3",
        "--elapsed-seconds",
        "600",
        "--lease-seconds",
        "30",
        "--backoff-seconds",
        "0",
        "--limit",
        "1",
    )
    result = cli("approval-auto", command, *budgets)
    assert result["state"] == "SUCCEEDED"
    decision = result["artifacts"][0]
    assert decision["approval_path"] == "AUTO" and decision["display_ref"] is None
    auth = decision["authorization"]
    assert (
        cli(
            "approval-check",
            {"decision_ref": decision["decision_ref"], "expected": h.expected(auth)},
        )
        == auth
    )
    revoke = {
        "decision_ref": decision["decision_ref"],
        "revocation_id": str(uuid4()),
        "reason": "synthetic revocation after exact AUTO",
    }
    assert cli("approval-revoke", revoke) == cli("approval-revoke", revoke)
    audit = cli("approval-audit", {"decision_ref": decision["decision_ref"]})
    assert audit["decision"] == decision
    assert audit["revocation"]["id"] == revoke["revocation_id"]
    assert audit["revocation"]["revoked_at"].endswith("+00:00")
    assert audit["current_eligibility"] == "NOT_EVALUATED"
    assert (
        cli(
            "approval-check",
            {"decision_ref": decision["decision_ref"], "expected": h.expected(auth)},
            expected=1,
        )["ok"]
        is False
    )
    assert cli("approval-human", command, *budgets, expected=1)["ok"] is False
