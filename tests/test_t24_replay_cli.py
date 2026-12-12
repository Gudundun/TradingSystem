"""T24 synthetic Replay CLI: exact selection, budgets and the dedicated writer boundary."""

import argparse
import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr
from sqlalchemy.engine import URL

from trading_system import monitoring_cli
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.config import Settings
from trading_system.workflow.contracts import REPLAY_ROLE, ExecutionPolicy
from trading_system.workflow.replay.infrastructure import ReplayRunner


def _args(**overrides: Any) -> argparse.Namespace:
    values: dict[str, Any] = {
        "command": "replay-submit",
        "command_file": None,
        "run_id": None,
        "max_attempts": None,
        "elapsed_seconds": None,
        "lease_seconds": None,
        "backoff_seconds": None,
        "producer_registry": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class _FakeReplayRunner:
    instances: list[_FakeReplayRunner] = []

    def __init__(self, engine: object, capability: object) -> None:
        self.engine = engine
        self.capability = capability
        self.calls: list[tuple[str, object]] = []
        _FakeReplayRunner.instances.append(self)

    def submit(self, command: dict[str, Any], budget: ExecutionPolicy) -> str:
        self.calls.append(("submit", (command, budget)))
        return "replay-run"

    def advance(self, run_id: str) -> dict[str, Any]:
        self.calls.append(("advance", run_id))
        return {"workflow": {"state": "SUCCEEDED"}, "publication": None}

    def status(self, run_id: str) -> dict[str, Any]:
        self.calls.append(("status", run_id))
        return {"workflow": {"state": "PENDING"}, "publication": None}


def test_submit_parses_selection_and_returns_the_admitted_run(tmp_path: Path) -> None:
    source = tmp_path / "selection.json"
    selection = {"mode": "ORIGINAL_PIT", "original": {"object_id": "obs-1", "version": "1"}}
    source.write_text(json.dumps(selection), encoding="utf-8")
    runner = _FakeReplayRunner(object(), object())
    args = _args(
        command_file=str(source),
        max_attempts=2,
        elapsed_seconds=60.0,
        lease_seconds=10.0,
        backoff_seconds=0.5,
    )

    result = monitoring_cli._run_replay(args, cast(ReplayRunner, runner))

    assert result["workflow"]["state"] == "SUCCEEDED"
    assert [name for name, _ in runner.calls] == ["submit", "advance"]
    assert runner.calls[0][1] == (selection, ExecutionPolicy(2, 60.0, 10.0, 0.5))
    assert runner.calls[1][1] == "replay-run"


@pytest.mark.parametrize(
    "overrides",
    [
        {"run_id": "mixed-run"},
        {"command_file": None},
        {"max_attempts": None},
        {"elapsed_seconds": None},
        {"lease_seconds": None},
        {"backoff_seconds": None},
    ],
)
def test_submit_refuses_mixed_selection_or_missing_budget(
    overrides: dict[str, Any], tmp_path: Path
) -> None:
    source = tmp_path / "selection.json"
    source.write_text("{}", encoding="utf-8")
    values: dict[str, Any] = {
        "command_file": str(source),
        "max_attempts": 2,
        "elapsed_seconds": 60.0,
        "lease_seconds": 10.0,
        "backoff_seconds": 0.5,
    }
    values.update(overrides)
    args = _args(command="replay-submit", **values)
    runner = _FakeReplayRunner(object(), object())

    with pytest.raises(ValueError, match="exact selection file and explicit budgets"):
        monitoring_cli._run_replay(args, cast(ReplayRunner, runner))
    assert runner.calls == []


def test_status_is_read_only_for_the_exact_run() -> None:
    runner = _FakeReplayRunner(object(), object())

    result = monitoring_cli._run_replay(
        _args(command="replay-status", run_id="replay-run"), cast(ReplayRunner, runner)
    )

    assert result["workflow"]["state"] == "PENDING"
    assert [name for name, _ in runner.calls] == ["status"]
    assert runner.calls[0][1] == "replay-run"


def test_resume_advances_only_the_exact_run() -> None:
    runner = _FakeReplayRunner(object(), object())

    result = monitoring_cli._run_replay(
        _args(command="replay-resume", run_id="replay-run"), cast(ReplayRunner, runner)
    )

    assert result["workflow"]["state"] == "SUCCEEDED"
    assert [name for name, _ in runner.calls] == ["advance"]
    assert runner.calls[0][1] == "replay-run"


@pytest.mark.parametrize("overrides", [{"command_file": "selection.json"}, {"run_id": None}])
def test_status_and_resume_refuse_non_exact_runs(overrides: dict[str, Any]) -> None:
    for command in ("replay-status", "replay-resume"):
        values: dict[str, Any] = {"run_id": "replay-run"}
        values.update(overrides)
        runner = _FakeReplayRunner(object(), object())
        with pytest.raises(ValueError, match="exact Replay run"):
            monitoring_cli._run_replay(_args(command=command, **values), cast(ReplayRunner, runner))
        assert runner.calls == []


class _Connection:
    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _OwnerEngine:
    def __init__(self, url: URL, password: str) -> None:
        self.url = url
        self.password = password
        self.disposed = 0

    def connect(self) -> _Connection:
        return _Connection()

    def dispose(self) -> None:
        self.disposed += 1


class _Secrets:
    def get(self, name: str) -> SecretStr:
        return SecretStr(
            {
                "TS_DB_PASSWORD": "owner-pw",
                "TS_DB_REPLAY_PASSWORD": "writer-pw",
            }[name]
        )


class _ForbiddenRunner:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("Replay commands must not build MonitoringRunner")


def _install_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[_OwnerEngine, MagicMock, list[tuple[URL, dict[str, Any]]]]:
    settings = Settings(environment=DeploymentEnvironment.TEST, storage_root=tmp_path)
    owner = _OwnerEngine(
        URL.create(
            "postgresql+psycopg",
            username="ts_test",
            password="owner-pw",
            host="127.0.0.1",
            port=55432,
            database="ai_investment_test",
        ),
        "owner-pw",
    )
    writer = MagicMock()
    created: list[tuple[URL, dict[str, Any]]] = []

    def fake_create_engine(url: URL, **kwargs: Any) -> MagicMock:
        created.append((url, kwargs))
        return writer

    _FakeReplayRunner.instances.clear()
    monkeypatch.setattr(monitoring_cli, "load_settings", lambda: settings)
    monkeypatch.setattr(monitoring_cli, "EnvironmentSecrets", _Secrets)
    monkeypatch.setattr(monitoring_cli, "open_engine", lambda *_: owner)
    monkeypatch.setattr(monitoring_cli, "verify_database", lambda *_: None)
    monkeypatch.setattr(monitoring_cli, "create_engine", fake_create_engine)
    monkeypatch.setattr(monitoring_cli, "ProducerRegistry", MagicMock())
    for name in (
        "LocalCAS",
        "GovernanceStore",
        "ResearchStore",
        "ThesisStore",
        "DecisionStore",
        "MonitoringStore",
        "MarketCapability",
        "VerifiedCapability",
        "GatewayCapability",
        "PortfolioStore",
        "MonitoringMain",
        "ReplayCapability",
    ):
        monkeypatch.setattr(monitoring_cli, name, lambda *_, **__: MagicMock())
    monkeypatch.setattr(monitoring_cli, "MonitoringRunner", _ForbiddenRunner)
    monkeypatch.setattr(monitoring_cli, "ReplayRunner", _FakeReplayRunner)
    return owner, writer, created


def test_replay_submit_uses_dedicated_writer_and_skips_monitoring_runner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner, writer, created = _install_cli(monkeypatch, tmp_path)
    source = tmp_path / "selection.json"
    source.write_text("{}", encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text("{}", encoding="utf-8")
    args = _args(
        command="replay-submit",
        command_file=str(source),
        producer_registry=str(registry),
        max_attempts=2,
        elapsed_seconds=60.0,
        lease_seconds=10.0,
        backoff_seconds=0.5,
    )

    assert monitoring_cli.monitoring_command(args, argparse.ArgumentParser()) == 0

    captured = capsys.readouterr()
    printed = json.loads(captured.out)
    assert printed["workflow"]["state"] == "SUCCEEDED"
    runner = _FakeReplayRunner.instances[0]
    assert runner.engine is writer
    assert isinstance(runner.capability, MagicMock)
    assert [name for name, _ in runner.calls] == ["submit", "advance"]
    assert (created[0][0].username, created[0][0].password) == (REPLAY_ROLE, "writer-pw")
    assert created[0][1]["hide_parameters"] is True

    writer.dispose.assert_called_once()
    assert owner.disposed == 1


def test_replay_rejection_reports_its_own_failure_category(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner, writer, created = _install_cli(monkeypatch, tmp_path)
    registry = tmp_path / "registry.json"
    registry.write_text("{}", encoding="utf-8")
    args = _args(
        command="replay-submit",
        run_id="mixed-run",
        producer_registry=str(registry),
        max_attempts=2,
        elapsed_seconds=60.0,
        lease_seconds=10.0,
        backoff_seconds=0.5,
    )

    assert monitoring_cli.monitoring_command(args, argparse.ArgumentParser()) == 1

    printed = json.loads(capsys.readouterr().out)
    assert printed == {"ok": False, "failure_category": "REPLAY_COMMAND_FAILED"}
    assert _FakeReplayRunner.instances[0].calls == []
    assert (created[0][0].username, created[0][0].password) == (REPLAY_ROLE, "writer-pw")
    writer.dispose.assert_called_once()
    assert owner.disposed == 1
