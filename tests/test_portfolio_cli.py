"""Failure receipts retain known recovery identities without exposing driver payloads."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from trading_system import portfolio_cli
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.config import Settings
from trading_system.portfolio.contracts import DEFINITION
from trading_system.workflow.contracts import Claim


@pytest.mark.parametrize("phase", ["admission", "before_claim", "publication"])
def test_failed_genesis_retains_available_identity_and_safe_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    phase: str,
) -> None:
    canary = "synthetic-private-driver-payload"
    command = tmp_path / "command.json"
    command.write_text("{}", encoding="utf-8")
    args = argparse.Namespace(
        command="portfolio-genesis",
        command_file=str(command),
        run_id=None,
        key="test-key",
        max_attempts=3,
        elapsed_seconds=600,
        lease_seconds=30,
        backoff_seconds=0,
        limit=1,
    )
    monkeypatch.setenv("TS_DB_PASSWORD", "synthetic-test-password")
    engine, store = MagicMock(), MagicMock()
    store.admit_operation.return_value = "known-workflow-run"
    store.status.return_value = {"definition": DEFINITION}
    if phase == "admission":
        store.admit_operation.side_effect = RuntimeError(canary)
    claim = Claim(
        "known-workflow-run",
        "known-request",
        "known-attempt",
        "known-completion",
        "portfolio.genesis",
        0,
        datetime.now(UTC) + timedelta(seconds=30),
    )

    class FailedRuntime:
        def __init__(self, actual_store: object) -> None:
            assert actual_store is store
            self.active_claim = claim if phase == "publication" else None

        def tick(self, *args: Any) -> None:
            raise RuntimeError(canary)

    monkeypatch.setattr(
        portfolio_cli, "load_settings", lambda: Settings(environment=DeploymentEnvironment.TEST)
    )
    monkeypatch.setattr(portfolio_cli, "open_engine", lambda *_: engine)
    monkeypatch.setattr(portfolio_cli, "verify_database", lambda *_: None)
    monkeypatch.setattr(portfolio_cli, "PortfolioStore", lambda *_: object())
    monkeypatch.setattr(portfolio_cli, "PostgresRuntime", lambda *_, **__: store)
    monkeypatch.setattr(portfolio_cli, "Runtime", FailedRuntime)
    ticks = iter((10.0, 10.75, 20.0, 20.75))
    monkeypatch.setattr(portfolio_cli, "perf_counter", lambda: next(ticks), raising=False)
    traces = []
    for _ in range(2):
        assert portfolio_cli.portfolio_command(args, argparse.ArgumentParser()) == 1
        captured = capsys.readouterr()
        assert canary not in captured.out + captured.err
        assert "synthetic-test-password" not in captured.out + captured.err
        output, log = json.loads(captured.out), json.loads(captured.err)
        expected_run = None if phase == "admission" else "known-workflow-run"
        expected_request = "known-request" if phase == "publication" else None
        expected_attempt = "known-attempt" if phase == "publication" else None
        for receipt in (output, log):
            assert receipt["workflow_run_id"] == expected_run
            assert receipt["request_id"] == expected_request
            assert receipt["attempt_id"] == expected_attempt
            assert receipt["failure_category"] == "PORTFOLIO_COMMAND_FAILED"
        assert output["trace_id"] == log["trace_id"]
        assert str(UUID(log["trace_id"])) == log["trace_id"]
        assert log["duration"] == 0.75
        assert log["details"]["error_type"] == "RuntimeError"
        traces.append(log["trace_id"])
    assert traces[0] != traces[1]
    assert engine.dispose.call_count == 2
