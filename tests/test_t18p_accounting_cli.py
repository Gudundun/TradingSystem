"""Pure composition tests for the opt-in T18 managed Accounting CLI."""

import argparse
import json
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from trading_system import accounting_cli
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.maintenance_evidence import MaintenanceReadOnlyCAS
from trading_system.platform.config import Settings
from trading_system.portfolio.accounting_contracts import DEFINITION, OPERATION
from trading_system.workflow.contracts import Claim

CANARY = "synthetic-private-accounting-payload"
CONNECTION = object()
READ_CONNECTION = SimpleNamespace(
    scalars=lambda statement, params: SimpleNamespace(all=lambda: ["accounting-publication"])
)
SESSION = object()


def success_status() -> dict[str, Any]:
    return {
        "run_id": "managed-run",
        "state": "SUCCEEDED",
        "definition": DEFINITION,
        "blocked_reason": None,
        "requests": [{"state": "SUCCEEDED"}],
    }


def claim() -> Claim:
    return Claim(
        "managed-run",
        "known-request",
        "known-attempt",
        "known-completion",
        OPERATION,
        0,
        datetime.now(UTC) + timedelta(seconds=30),
    )


def arguments(
    command: str,
    *,
    profile: Path | None,
    run_id: str | None,
    command_file: str | None,
) -> argparse.Namespace:
    return argparse.Namespace(
        command=command,
        command_file=command_file,
        run_id=run_id,
        key="test-key",
        max_attempts=3,
        elapsed_seconds=120.0,
        lease_seconds=30.0,
        backoff_seconds=1.0,
        limit=1,
        maintenance_profile=str(profile) if profile is not None else None,
    )


class FakeStore:
    """Records only mutation order and refuses to mutate without the permit seam."""

    def __init__(self, status: dict[str, Any], claimed: Claim | None) -> None:
        self.write: Any = None
        self.runtime_kwargs: dict[str, Any] = {}
        self.status_value = status
        self.claim_value = claimed
        self.recover_result: list[str] = []
        self.publish_error: Exception | None = None
        self.events: list[str] = []
        self.recovered_scope: list[str | None] = []

    def _enter(self, name: str) -> None:
        self.events.append(name)
        if self.write is None:
            raise ValueError("Store mutation outside the runtime transaction seam")
        with self.write() as connection:
            assert connection is CONNECTION

    def admit_operation(self, *args: Any) -> str:
        self._enter("admit")
        return "managed-run"

    def recover(self, now: Any, *, run_id: str | None = None) -> list[str]:
        self._enter("recover")
        self.recovered_scope.append(run_id)
        return self.recover_result

    def claim(self, run_id: str, now: Any) -> Claim | None:
        assert run_id == "managed-run"
        self._enter("claim")
        return self.claim_value

    def publish(self, claimed: Claim, now: Any) -> str:
        self._enter("publish")
        if self.publish_error is not None:
            raise self.publish_error
        return "accounting-publication"

    def complete(self, claimed: Claim, now: Any) -> None:
        self._enter("complete")

    def status(self, run_id: str) -> dict[str, Any]:
        assert run_id == "managed-run"
        self.events.append("status")
        return dict(self.status_value)


class FakeRuntime:
    def __init__(self, actual_store: object) -> None:
        self.active_claim: Claim | None = None
        self.ticks = 0
        RUNTIMES.append(self)

    def tick(self, run_id: str, now: Any, stop: Any) -> None:
        self.ticks += 1
        return None


RUNTIMES: list[FakeRuntime] = []


@dataclass
class Harness:
    engine: Mock
    profile_path: Path
    profile: object
    store: FakeStore
    capability: Mock
    verify_bootstrap: Mock
    verify_identity: Mock
    managed_calls: list[tuple[object, ...]] = field(default_factory=list)
    permits: list[object] = field(default_factory=list)
    cas: list[str] = field(default_factory=list)


def install(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    store: FakeStore,
    managed_session: object | None = SESSION,
) -> Harness:
    RUNTIMES.clear()
    monkeypatch.setenv("TS_DB_PASSWORD", "synthetic-test-password")
    settings = Settings(environment=DeploymentEnvironment.TEST)
    engine = Mock()
    engine.connect.side_effect = lambda: nullcontext(CONNECTION)
    engine.begin.side_effect = lambda: nullcontext(READ_CONNECTION)
    monkeypatch.setattr(accounting_cli, "load_settings", lambda: settings)
    monkeypatch.setattr(accounting_cli, "open_engine", lambda *_: engine)
    verify_bootstrap, verify_identity = Mock(), Mock()
    monkeypatch.setattr(accounting_cli, "verify_database", verify_bootstrap)
    monkeypatch.setattr(accounting_cli, "verify_database_identity", verify_identity)

    profile_path = tmp_path / "profile.json"
    profile_path.write_bytes(b'{"synthetic": true}')
    profile = object()

    class Profile:
        @classmethod
        def model_validate_json(cls, payload: bytes) -> object:
            assert payload == profile_path.read_bytes()
            return profile

    monkeypatch.setattr(accounting_cli, "EvidenceMaintenanceProfile", Profile)

    capability = Mock()
    capability.result_in.return_value = {"identity": "accounting-publication"}
    cas_choices: list[str] = []

    def cas(name: str, result: object) -> Any:
        def factory(*args: object) -> object:
            cas_choices.append(name)
            return result

        return factory

    monkeypatch.setattr(accounting_cli, "LocalCAS", cas("local", object()))
    monkeypatch.setattr(accounting_cli, "MaintenanceReadOnlyCAS", cas("readonly", object()))
    for name in (
        "MarketCapability",
        "ApprovalStore",
        "ApprovalPolicyStore",
        "OpeningStore",
        "ExecutionPolicyStore",
        "PortfolioStore",
    ):
        monkeypatch.setattr(accounting_cli, name, lambda *_, **__: object())
    action_guard = object()
    monkeypatch.setattr(
        accounting_cli,
        "build_plan_store",
        lambda *_: SimpleNamespace(corporate_actions=action_guard),
    )

    def action_bound(result: object) -> Any:
        def create(*_args: object, corporate_actions: object) -> object:
            assert corporate_actions is action_guard
            return result

        return create

    monkeypatch.setattr(accounting_cli, "FillStore", action_bound(object()))
    monkeypatch.setattr(accounting_cli, "AccountingStore", action_bound(capability))

    def make_runtime(*args: object, write_transaction: Any = None, **kwargs: Any) -> FakeStore:
        store.write = write_transaction
        store.runtime_kwargs = kwargs
        return store

    monkeypatch.setattr(accounting_cli, "PostgresRuntime", make_runtime)
    monkeypatch.setattr(accounting_cli, "Runtime", FakeRuntime)
    managed_calls: list[tuple[object, ...]] = []

    def managed(
        engine_arg: object,
        settings_arg: object,
        secrets_arg: object,
        profile_arg: object,
        definition: str,
        operation: str,
        run: Any,
    ) -> Any:
        managed_calls.append((engine_arg, settings_arg, profile_arg, definition, operation))
        return run(managed_session, SimpleNamespace())

    monkeypatch.setattr(accounting_cli, "run_managed_owner", managed)
    permits: list[object] = []

    @contextmanager
    def permit(_engine: object, _profile: object, observed: object) -> Iterator[SimpleNamespace]:
        assert _engine is engine
        assert _profile is profile
        permits.append(observed)
        yield SimpleNamespace(connection=CONNECTION)

    monkeypatch.setattr(accounting_cli, "evidence_write_permit", permit)
    return Harness(
        engine,
        profile_path,
        profile,
        store,
        capability,
        verify_bootstrap,
        verify_identity,
        managed_calls,
        permits,
        cas_choices,
    )


@pytest.mark.parametrize("command", ["portfolio-accounting-status", "portfolio-accounting-rebuild"])
def test_read_only_commands_refuse_maintenance_profile(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(
        accounting_cli, "load_settings", Mock(side_effect=AssertionError("configuration loaded"))
    )
    args = arguments(command, profile=Path("unused-profile.json"), run_id="run", command_file=None)
    with pytest.raises(SystemExit) as exit:
        accounting_cli.accounting_command(args, argparse.ArgumentParser())
    assert exit.value.code == 2


def test_default_accounting_keeps_bootstrap_verification_and_runtime_tick(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = Mock()
    store.admit_operation.return_value = "managed-run"
    store.status.return_value = success_status()
    harness = install(monkeypatch, tmp_path, store=store)

    def make_runtime(*args: object, **kwargs: Any) -> Mock:
        store.runtime_kwargs = kwargs
        return store

    monkeypatch.setattr(accounting_cli, "PostgresRuntime", make_runtime)
    command_file = tmp_path / "command.json"
    command_file.write_text("{}", encoding="utf-8")
    args = arguments(
        "portfolio-accounting", profile=None, run_id=None, command_file=str(command_file)
    )
    assert accounting_cli.accounting_command(args, argparse.ArgumentParser()) == 0
    harness.verify_bootstrap.assert_called_once()
    harness.verify_identity.assert_not_called()
    assert store.runtime_kwargs["write_transaction"] is None
    assert len(RUNTIMES) == 1 and RUNTIMES[0].ticks == 1
    assert harness.managed_calls == []
    assert harness.cas == ["local"]
    store.admit_operation.assert_called_once()
    store.claim.assert_not_called()
    output = json.loads(capsys.readouterr().out)
    assert output["workflow"]["state"] == "SUCCEEDED"
    assert output["accounting"] == [{"identity": "accounting-publication"}]
    harness.engine.dispose.assert_called_once()


def test_managed_accounting_mutates_only_through_permit_bound_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    claimed = claim()
    store = FakeStore(success_status(), claimed)
    harness = install(monkeypatch, tmp_path, store=store)
    command_file = tmp_path / "command.json"
    command_file.write_text('{"portfolio_run_id": "managed-run"}', encoding="utf-8")
    args = arguments(
        "portfolio-accounting",
        profile=harness.profile_path,
        run_id=None,
        command_file=str(command_file),
    )
    assert accounting_cli.accounting_command(args, argparse.ArgumentParser()) == 0
    harness.verify_identity.assert_called_once()
    harness.verify_bootstrap.assert_not_called()
    assert [call[2] for call in harness.managed_calls] == [harness.profile]
    assert harness.managed_calls[0][3:] == (DEFINITION, OPERATION)
    assert store.events == [
        "admit",
        "status",
        "recover",
        "claim",
        "publish",
        "complete",
        "status",
    ]
    assert store.recovered_scope == ["managed-run"]
    assert harness.permits == [SESSION, SESSION, SESSION, SESSION, SESSION]
    assert harness.cas == ["readonly"]
    assert len(RUNTIMES) == 1
    assert RUNTIMES[0].ticks == 0
    assert RUNTIMES[0].active_claim is claimed
    assert harness.capability.result_in.call_args.args == (
        READ_CONNECTION,
        "accounting-publication",
    )
    output = json.loads(capsys.readouterr().out)
    assert output["workflow"]["state"] == "SUCCEEDED"
    assert output["accounting"] == [{"identity": "accounting-publication"}]
    harness.engine.dispose.assert_called_once()


def test_managed_resume_skips_admission(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = FakeStore(success_status(), claim())
    harness = install(monkeypatch, tmp_path, store=store)
    args = arguments(
        "portfolio-accounting-resume",
        profile=harness.profile_path,
        run_id="managed-run",
        command_file=None,
    )
    assert accounting_cli.accounting_command(args, argparse.ArgumentParser()) == 0
    assert "admit" not in store.events
    assert store.events == ["status", "recover", "claim", "publish", "complete", "status"]


def test_managed_resume_requires_explicit_run_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = install(monkeypatch, tmp_path, store=FakeStore(success_status(), None))
    args = arguments(
        "portfolio-accounting-resume",
        profile=harness.profile_path,
        run_id=None,
        command_file=None,
    )
    with pytest.raises(SystemExit) as exit:
        accounting_cli.accounting_command(args, argparse.ArgumentParser())
    assert exit.value.code == 2


@pytest.mark.parametrize("mode", ["blocked", "publication", "running", "status_blocked"])
def test_managed_failure_is_sanitized_and_still_closes_engine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    claimed = claim()
    store = FakeStore(success_status(), claimed)
    if mode == "blocked":
        store.recover_result = ["another-run"]
    elif mode == "publication":
        store.publish_error = RuntimeError(CANARY)
    elif mode == "running":
        store.status_value = {
            **success_status(),
            "state": "RUNNING",
            "requests": [{"state": "RUNNING"}],
        }
    else:
        store.status_value = {**success_status(), "blocked_reason": "HANDLER_UNAVAILABLE"}
    harness = install(monkeypatch, tmp_path, store=store)
    command_file = tmp_path / "command.json"
    command_file.write_text("{}", encoding="utf-8")
    args = arguments(
        "portfolio-accounting",
        profile=harness.profile_path,
        run_id=None,
        command_file=str(command_file),
    )
    assert accounting_cli.accounting_command(args, argparse.ArgumentParser()) == 1
    captured = capsys.readouterr()
    assert CANARY not in captured.out + captured.err
    output, log = json.loads(captured.out), json.loads(captured.err)
    assert output["failure_category"] == "PORTFOLIO_ACCOUNTING_FAILED"
    assert output["workflow_run_id"] == "managed-run"
    assert output["trace_id"] == log["trace_id"]
    expected_error = "RuntimeError" if mode == "publication" else "ValueError"
    assert log["details"]["error_type"] == expected_error
    if mode != "blocked":
        assert output["request_id"] == claimed.request_id
        assert output["attempt_id"] == claimed.attempt_id
    else:
        assert output["request_id"] is None
        assert output["attempt_id"] is None
    if mode == "blocked":
        assert "publish" not in store.events and "complete" not in store.events
    harness.engine.dispose.assert_called_once()


def test_managed_store_mutation_without_verified_session_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = FakeStore(success_status(), claim())
    harness = install(monkeypatch, tmp_path, store=store, managed_session=None)
    command_file = tmp_path / "command.json"
    command_file.write_text("{}", encoding="utf-8")
    args = arguments(
        "portfolio-accounting",
        profile=harness.profile_path,
        run_id=None,
        command_file=str(command_file),
    )
    assert accounting_cli.accounting_command(args, argparse.ArgumentParser()) == 1
    assert harness.permits == []
    assert store.events == ["admit"]
    output = json.loads(capsys.readouterr().out)
    assert output["failure_category"] == "PORTFOLIO_ACCOUNTING_FAILED"


def test_managed_cas_refuses_every_write(tmp_path: Path) -> None:
    cas = MaintenanceReadOnlyCAS(tmp_path / "objects")
    with pytest.raises(ValueError):
        cas.put_bytes(b"synthetic")
    source = tmp_path / "source.bin"
    source.write_bytes(b"synthetic")
    with pytest.raises(ValueError):
        cas.put_file(source)


@pytest.mark.parametrize("command", ["portfolio-accounting", "portfolio-accounting-resume"])
def test_system_entrypoint_routes_managed_accounting(
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    import sys

    from trading_system import cli

    received: list[tuple[str, str]] = []

    def execute(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
        received.append((args.command, args.maintenance_profile))
        return 17

    monkeypatch.setattr(accounting_cli, "accounting_command", execute)
    monkeypatch.setattr(sys, "argv", ["system", command, "--maintenance-profile", "profile.json"])
    assert cli.main() == 17
    assert received == [(command, "profile.json")]
