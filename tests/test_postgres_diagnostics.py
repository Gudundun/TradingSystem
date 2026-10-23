from pathlib import Path

import pytest
from scripts.provision_postgres import startup_diagnostics


def test_startup_diagnostics_redact_known_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    canary = "synthetic-startup-secret"
    (tmp_path / "pg_ctl.log").write_text("pg_ctl failed " + canary, encoding="utf-8")
    (tmp_path / "postgres.log").write_text("socket permission denied " + canary, encoding="utf-8")
    startup_diagnostics(tmp_path, (canary,), "initdb error " + canary)
    output = capsys.readouterr().out
    assert canary not in output
    assert "socket permission denied" in output
    assert "[REDACTED]" in output
