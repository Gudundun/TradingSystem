"""Recoverable CLI failure receipts retain known identities without leaking payloads."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from trading_system import accounting_cli
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.config import Settings
from trading_system.portfolio.accounting_contracts import DEFINITION
from trading_system.workflow.contracts import Claim


@pytest.mark.parametrize(
    "phase", ["admission", "before_claim", "publication", "completion", "status"]
)
def test_failed_accounting_retains_identity_trace_duration_and_safe_type(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    phase: str,
) -> None:
    canary = "SYNTHETIC private driver payload"
    source = tmp_path / "command.json"
    source.write_text("{}", encoding="utf-8")
    args = argparse.Namespace(
        command="portfolio-accounting-status" if phase == "status" else "portfolio-accounting",
        command_file=str(source),
        run_id="known-run" if phase == "status" else None,
        key="synthetic-key",
        max_attempts=3,
        elapsed_seconds=600,
        lease_seconds=30,
        backoff_seconds=0,
        limit=1,
    )
    monkeypatch.setenv("TS_DB_PASSWORD", "synthetic-secret-canary")
    engine, store = MagicMock(), MagicMock()
    store.admit_operation.return_value = "known-run"
    store.status.return_value = {"definition": DEFINITION}
    if phase == "admission":
        store.admit_operation.side_effect = RuntimeError(canary)
    if phase == "status":
        store.status.side_effect = RuntimeError(canary)
    claim = Claim(
        "known-run",
        "known-request",
        "known-attempt",
        "known-completion",
        "portfolio.accounting",
        0,
        datetime.now(UTC) + timedelta(seconds=30),
    )

    class FailedRuntime:
        def __init__(self, value: object) -> None:
            assert value is store
            self.active_claim = claim if phase in {"publication", "completion"} else None

        def tick(self, *args: Any) -> None:
            raise RuntimeError(canary)

    monkeypatch.setattr(
        accounting_cli, "load_settings", lambda: Settings(environment=DeploymentEnvironment.TEST)
    )
    monkeypatch.setattr(accounting_cli, "open_engine", lambda *_: engine)
    monkeypatch.setattr(accounting_cli, "verify_database", lambda *_: None)
    for name in (
        "LocalCAS",
        "MarketCapability",
        "ApprovalStore",
        "ApprovalPolicyStore",
        "FillStore",
        "OpeningStore",
        "ExecutionPolicyStore",
        "PortfolioStore",
        "AccountingStore",
    ):
        monkeypatch.setattr(accounting_cli, name, lambda *_, **__: object())
    monkeypatch.setattr(
        accounting_cli, "build_plan_store", lambda *_: SimpleNamespace(corporate_actions=None)
    )
    monkeypatch.setattr(accounting_cli, "PostgresRuntime", lambda *_, **__: store)
    monkeypatch.setattr(accounting_cli, "Runtime", FailedRuntime)
    ticks = iter((10.0, 10.75, 20.0, 20.75))
    monkeypatch.setattr(accounting_cli, "perf_counter", lambda: next(ticks), raising=False)
    traces = []
    for _ in range(2):
        assert accounting_cli.accounting_command(args, argparse.ArgumentParser()) == 1
        captured = capsys.readouterr()
        assert canary not in captured.out + captured.err
        assert "synthetic-secret-canary" not in captured.out + captured.err
        output, log = json.loads(captured.out), json.loads(captured.err)
        for receipt in (output, log):
            assert receipt["workflow_run_id"] == (None if phase == "admission" else "known-run")
            assert receipt["request_id"] == (
                "known-request" if phase in {"publication", "completion"} else None
            )
            assert receipt["attempt_id"] == (
                "known-attempt" if phase in {"publication", "completion"} else None
            )
            assert receipt["failure_category"] == "PORTFOLIO_ACCOUNTING_FAILED"
        assert output["trace_id"] == log["trace_id"]
        assert str(UUID(log["trace_id"])) == log["trace_id"]
        assert log["duration"] == 0.75
        assert log["details"] == {"error_type": "RuntimeError"}
        traces.append(log["trace_id"])
    assert traces[0] != traces[1]
    assert engine.dispose.call_count == 2
