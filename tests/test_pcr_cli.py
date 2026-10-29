"""CLI uses the same formal Owner ports; process restart cannot manufacture another Plan."""

import json
import subprocess
from pathlib import Path

import pytest

from tests.private_process import require_private_result
from tests.test_pcr_integration import Harness
from tests.test_research_integration import ResearchHarness
from tests.test_valuation_integration import research as research
from tests.test_valuation_integration import valuation_env as valuation_env

pytestmark = pytest.mark.integration


def test_pcr_cli_round_trip_and_process_restart(research: ResearchHarness, tmp_path: Path) -> None:
    h = Harness(research)
    command, _ = h.command()
    path = tmp_path / "synthetic-pcr.json"
    path.write_text(json.dumps(command), encoding="utf-8")
    args = [
        "uv",
        "run",
        "--locked",
        "system",
        "pcr-submit",
        "--command-file",
        str(path),
        "--key",
        "pcr-cli:" + command["plan_id"],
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
    ]
    first = json.loads(require_private_result(subprocess.run(args, capture_output=True, text=True)))
    assert first["state"] == "SUCCEEDED"
    second = json.loads(
        require_private_result(subprocess.run(args, capture_output=True, text=True))
    )
    assert second["run_id"] == first["run_id"]
    assert second["artifacts"] == first["artifacts"]
    assert first["artifacts"][0]["owner"] == "pcr"
    assert h.counts(command["plan_id"]) == [1] * 7
