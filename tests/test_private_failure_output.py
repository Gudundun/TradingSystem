import os
import subprocess
from pathlib import Path

import pytest


def test_pytest_failure_report_does_not_disclose_private_output(tmp_path: Path) -> None:
    canary = "synthetic-failure-output-canary"
    file = tmp_path / "test_private_report.py"
    file.write_text(
        "import os\n"
        "from subprocess import CompletedProcess\n"
        "from tests.private_process import require_private_result\n"
        "def test_leak():\n"
        '    require_private_result(CompletedProcess(["probe"], 0, '
        'os.environ["TS_DB_PASSWORD"], ""))\n'
        "def test_exit_code():\n"
        '    require_private_result(CompletedProcess(["probe"], 7, "private details", ""))\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        ["uv", "run", "--locked", "pytest", str(file), "--tb=long", "--showlocals", "-q"],
        env={
            **os.environ,
            "TS_DB_PASSWORD": canary,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    output = result.stdout + result.stderr
    if canary in output or "private details" in output:
        pytest.fail("Nested failure report disclosed protected output", pytrace=False)
    assert result.returncode == 1
    assert "2 failed" in output
    assert "protected value" in output
    assert "unexpected exit code" in output
