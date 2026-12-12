"""T23 preparation: scheduling stays behind the current TEST entry boundary."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests.test_monitoring import rule_value
from trading_system import cli, monitoring_cli
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.config import Settings


@pytest.mark.parametrize("environment", list(DeploymentEnvironment))
def test_scheduler_startup_checks_environment_before_runtime_access(
    environment: DeploymentEnvironment,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rule = rule_value()
    registry = tmp_path / "producer.json"
    registry.write_text(
        json.dumps(
            {
                "contract_version": "portfolio.monitoring-producers@1",
                "environment": "TEST",
                "portfolio_mode": "SHADOW",
                "portfolio_id": rule["portfolio_id"],
                "rules": [rule],
            }
        ),
        encoding="utf-8",
    )
    command = tmp_path / "startup.json"
    command.write_text(
        json.dumps({"schedule_id": "synthetic-schedule", "work": {}}), encoding="utf-8"
    )
    monkeypatch.setenv("TS_DB_PORT", "0")
    settings = Settings(
        environment=environment,
        db_host="127.0.0.1",
        db_port=55432,
        storage_root=tmp_path,
    )
    assert settings.environment is environment
    load_settings = MagicMock(return_value=settings)
    open_engine, secrets = MagicMock(), MagicMock()
    secrets.get.side_effect = RuntimeError("Synthetic first resource boundary")
    monkeypatch.setattr(monitoring_cli, "load_settings", load_settings)
    monkeypatch.setattr(monitoring_cli, "open_engine", open_engine)
    monkeypatch.setattr(monitoring_cli, "EnvironmentSecrets", lambda: secrets)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "scheduler-tick",
            "--scheduler-mode",
            "startup",
            "--producer-registry",
            str(registry),
            "--command-file",
            str(command),
        ],
    )

    assert cli.main() == 1

    assert json.loads(capsys.readouterr().out) == {
        "ok": False,
        "failure_category": "SCHEDULER_COMMAND_FAILED",
    }
    load_settings.assert_called_once_with()
    open_engine.assert_not_called()
    if environment is DeploymentEnvironment.TEST:
        secrets.get.assert_called_once_with("TS_DB_PASSWORD")
    else:
        secrets.get.assert_not_called()
