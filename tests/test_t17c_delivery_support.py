"""Pure contract tests for T17-C delivery support; no PostgreSQL and no cluster."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from tests import t17c_delivery_worker as worker
from tests.t17c_support import RUNTIME_ROOT, ClusterError, _authorized_runtime_root
from trading_system import fill_delivery_cli
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.config import Settings


@pytest.fixture
def root(tmp_path: Path) -> Path:
    runner = tmp_path / "runner"
    runner.mkdir()
    return runner


def _document(root: Path, **changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema_version": 1,
        "operation": "INTAKE",
        "mode": "NORMAL",
        "event_id": str(uuid4()),
        "delivery_id": None,
        "now": "2026-11-01T00:00:00+00:00",
        "receipt_path": str(root / ("receipt-" + str(uuid4()) + ".json")),
    }
    value.update(changes)
    return value


def _packet(root: Path, **changes: Any) -> Path:
    path = root / ("packet-" + str(uuid4()) + ".json")
    path.write_text(json.dumps(_document(root, **changes)), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- runtime root


def test_runner_temp_must_be_the_authorized_t17c_root(tmp_path: Path) -> None:
    """Windows branch logic only, exercised against a temporary root.

    The real fixed root is platform-specific and is checked separately, so this
    test never touches a Windows-style path that does not exist on Linux CI.
    """
    with pytest.MonkeyPatch.context() as patch:
        from tests import t17c_support

        authorized = tmp_path / "authorized"
        authorized.mkdir()
        patch.setattr(t17c_support, "RUNTIME_ROOT", authorized)
        assert _authorized_runtime_root({"RUNNER_TEMP": str(authorized)}, "nt") == authorized
        with pytest.raises(ClusterError, match="authorized"):
            _authorized_runtime_root({"RUNNER_TEMP": str(tmp_path)}, "nt")


def test_authorized_runtime_root_uses_the_current_platform_rule() -> None:
    """The live root is resolved with its own platform rule, never cross-platform."""
    if os.name == "nt":
        assert _authorized_runtime_root({"RUNNER_TEMP": str(RUNTIME_ROOT)}, "nt") == RUNTIME_ROOT
        return
    raw = os.environ.get("RUNNER_TEMP")
    if raw is None or not raw.strip():
        pytest.skip("This runner does not export an explicit RUNNER_TEMP")
    try:
        declared = Path(raw)
        root = declared.resolve(strict=True)
    except OSError:
        pytest.skip("This runner's RUNNER_TEMP does not exist")
    assert _authorized_runtime_root({"RUNNER_TEMP": str(root)}, os.name) == root


def test_linux_runtime_root_must_be_source_external(tmp_path: Path) -> None:
    with pytest.MonkeyPatch.context() as patch:
        from tests import t17a_support

        patch.setattr(t17a_support, "SOURCE_ROOT", tmp_path / "source")
        external = tmp_path / "runtime"
        external.mkdir()
        assert _authorized_runtime_root({"RUNNER_TEMP": str(external)}, "posix") == external
        with pytest.raises(ClusterError, match="separate"):
            _authorized_runtime_root({"RUNNER_TEMP": str(tmp_path)}, "posix")
        with pytest.raises(ClusterError, match="Unsupported"):
            _authorized_runtime_root({"RUNNER_TEMP": str(external)}, "java")


# --------------------------------------------------------------------------- packet


def test_packet_accepts_the_exact_closed_contract(root: Path) -> None:
    packet = worker.load_packet(str(_packet(root)), runner_temp=root)
    assert packet.schema_version == 1
    assert packet.operation == "INTAKE"
    assert packet.mode == "NORMAL"
    assert packet.delivery_id is None
    assert packet.now.isoformat() == "2026-11-01T00:00:00+00:00"


@pytest.mark.parametrize("key", ["sql", "module", "command", "budget", "db_url"])
def test_packet_rejects_extra_fields(root: Path, key: str) -> None:
    document = _document(root)
    document[key] = "SELECT 1"
    path = root / "extra.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(worker.WorkerError, match="fields"):
        worker.load_packet(str(path), runner_temp=root)


@pytest.mark.parametrize("key", sorted(worker.PACKET_KEYS))
def test_packet_rejects_missing_fields(root: Path, key: str) -> None:
    document = _document(root)
    document.pop(key)
    path = root / "missing.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(worker.WorkerError, match="fields"):
        worker.load_packet(str(path), runner_temp=root)


@pytest.mark.parametrize("value", [0, 2, True, "1", None, 1.0])
def test_packet_rejects_non_v1_schema(root: Path, value: Any) -> None:
    with pytest.raises(worker.WorkerError, match="schema_version"):
        worker.load_packet(str(_packet(root, schema_version=value)), runner_temp=root)


@pytest.mark.parametrize("value", ["BOOK", "intake", "", 1, None])
def test_packet_rejects_unknown_operation(root: Path, value: Any) -> None:
    with pytest.raises(worker.WorkerError, match="operation"):
        worker.load_packet(str(_packet(root, operation=value)), runner_temp=root)


@pytest.mark.parametrize("value", ["STOP", "normal", "", 1, None])
def test_packet_rejects_unknown_mode(root: Path, value: Any) -> None:
    with pytest.raises(worker.WorkerError, match="mode"):
        worker.load_packet(str(_packet(root, mode=value)), runner_temp=root)


@pytest.mark.parametrize(
    ("operation", "mode"),
    [
        ("INTAKE", "PRECOMMIT"),
        ("INTAKE", "COMMITTED"),
        ("ADVANCE", "AFTER_INTAKE"),
        ("STATUS", "ACK"),
        ("MANUAL_BOOK", "ACK"),
    ],
)
def test_packet_rejects_inapplicable_operation_mode(root: Path, operation: str, mode: str) -> None:
    path = _packet(
        root,
        operation=operation,
        mode=mode,
        event_id=str(uuid4()),
        delivery_id=None if operation == "INTAKE" else str(uuid4()),
    )
    with pytest.raises(worker.WorkerError, match="does not support"):
        worker.load_packet(str(path), runner_temp=root)


def test_packet_id_fields_match_operation(root: Path) -> None:
    with pytest.raises(worker.WorkerError, match="INTAKE requires"):
        worker.load_packet(str(_packet(root, delivery_id=str(uuid4()))), runner_temp=root)
    with pytest.raises(worker.WorkerError, match="ADVANCE/STATUS"):
        worker.load_packet(
            str(_packet(root, operation="ADVANCE", mode="NORMAL", event_id=None)),
            runner_temp=root,
        )
    with pytest.raises(worker.WorkerError, match="MANUAL_BOOK requires"):
        worker.load_packet(
            str(
                _packet(
                    root,
                    operation="MANUAL_BOOK",
                    mode="NORMAL",
                    event_id=str(uuid4()),
                    delivery_id=None,
                )
            ),
            runner_temp=root,
        )
    accepted = worker.load_packet(
        str(
            _packet(
                root,
                operation="MANUAL_BOOK",
                mode="NORMAL",
                event_id=str(uuid4()),
                delivery_id=str(uuid4()),
            )
        ),
        runner_temp=root,
    )
    assert accepted.operation == "MANUAL_BOOK" and accepted.delivery_id is not None


@pytest.mark.parametrize("value", ["", "not-a-uuid", "{" + str(uuid4()) + "}"])
def test_packet_requires_canonical_uuids(root: Path, value: str) -> None:
    with pytest.raises(worker.WorkerError, match="canonical UUID"):
        worker.load_packet(str(_packet(root, event_id=value)), runner_temp=root)


@pytest.mark.parametrize(
    "value",
    ["2026-11-01T00:00:00", "2026-11-01", "not-a-time", 0, None, "2026-11-01T00:00:00Z "],
)
def test_packet_rejects_naive_or_malformed_time(root: Path, value: Any) -> None:
    with pytest.raises(worker.WorkerError, match="now"):
        worker.load_packet(str(_packet(root, now=value)), runner_temp=root)


def test_packet_rejects_relative_or_existing_receipt(root: Path, tmp_path: Path) -> None:
    with pytest.raises(worker.WorkerError, match="absolute"):
        worker.load_packet(str(_packet(root, receipt_path="receipt.json")), runner_temp=root)
    existing = root / "existing.json"
    existing.write_text("{}", encoding="utf-8")
    with pytest.raises(worker.WorkerError, match="new path"):
        worker.load_packet(str(_packet(root, receipt_path=str(existing))), runner_temp=root)
    outside = tmp_path / "outside.json"
    with pytest.raises(worker.WorkerError, match="below RUNNER_TEMP"):
        worker.load_packet(str(_packet(root, receipt_path=str(outside))), runner_temp=root)


def test_packet_rejects_a_packet_outside_runner_temp(root: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    path = elsewhere / "packet.json"
    path.write_text(json.dumps(_document(root)), encoding="utf-8")
    with pytest.raises(worker.WorkerError, match="below RUNNER_TEMP"):
        worker.load_packet(str(path), runner_temp=root)


def test_packet_rejects_duplicate_keys_and_non_object(root: Path) -> None:
    receipt = json.dumps(str(root / "receipt.json"))
    raw = (
        '{"schema_version":1,"schema_version":1,"operation":"INTAKE","mode":"NORMAL",'
        f'"event_id":"{uuid4()}","delivery_id":null,"now":"2026-11-01T00:00:00+00:00",'
        f'"receipt_path":{receipt}}}'
    )
    duplicate = root / "duplicate.json"
    duplicate.write_text(raw, encoding="utf-8")
    with pytest.raises(worker.WorkerError, match="duplicate"):
        worker.load_packet(str(duplicate), runner_temp=root)
    array = root / "array.json"
    array.write_text("[]", encoding="utf-8")
    with pytest.raises(worker.WorkerError, match="object"):
        worker.load_packet(str(array), runner_temp=root)


def test_packet_rejects_a_linked_packet(root: Path, tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text(json.dumps(_document(root)), encoding="utf-8")
    link = root / "link.json"
    try:
        link.symlink_to(target)
    except OSError, NotImplementedError:
        pytest.skip("symlink creation is not permitted on this platform")
    with pytest.raises(worker.WorkerError, match="link"):
        worker.load_packet(str(link), runner_temp=root)


# --------------------------------------------------------------------------- worker entry


def test_worker_main_rejects_invalid_packet_before_composition(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNNER_TEMP", str(root))
    bad = root / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert worker.main(["--packet", str(bad)]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "ok": False,
        "failure_category": "T17C_PACKET_INVALID",
        "error_type": "WorkerError",
    }


def test_worker_main_never_leaks_composition_details(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNNER_TEMP", str(root))
    monkeypatch.delenv("TS_ENVIRONMENT", raising=False)
    path = _packet(root)
    assert worker.main(["--packet", str(path)]) == 1
    captured = capsys.readouterr()
    assert "postgresql" not in captured.out + captured.err
    assert json.loads(captured.out)["failure_category"] == "T17C_COMPOSITION_FAILED"


def test_outbox_boundary_matching() -> None:
    assert worker._is_outbox_insert("INSERT INTO portfolio.accounting_outbox VALUES (:id,:c)")
    assert worker._is_outbox_insert("insert   into\nportfolio.accounting_outbox values (1)")
    assert not worker._is_outbox_insert(
        "INSERT INTO portfolio.accounting_outbox_archive VALUES (1)"
    )
    assert not worker._is_outbox_insert("SELECT * FROM portfolio.accounting_outbox")
    assert not worker._is_outbox_insert(None)


# --------------------------------------------------------------------------- CLI contract


def _arguments(command: str, **changes: Any) -> argparse.Namespace:
    value: dict[str, Any] = {
        "command": command,
        "event_id": None,
        "delivery_id": None,
        "max_attempts": None,
        "elapsed_seconds": None,
        "lease_seconds": None,
        "backoff_seconds": None,
        "limit": None,
    }
    value.update(changes)
    return argparse.Namespace(**value)


@pytest.mark.parametrize(
    ("command", "changes"),
    [
        ("fill-delivery-submit", {}),
        ("fill-delivery-submit", {"event_id": str(uuid4()), "max_attempts": 3}),
        ("fill-delivery-status", {}),
        ("fill-delivery-resume", {"delivery_id": str(uuid4())}),
        ("fill-delivery-resume", {"delivery_id": str(uuid4()), "limit": 0}),
        ("fill-delivery-status", {"delivery_id": str(uuid4()), "limit": 1}),
    ],
)
def test_cli_rejects_incomplete_or_extra_arguments(command: str, changes: dict[str, Any]) -> None:
    parser = argparse.ArgumentParser()
    with pytest.raises(SystemExit):
        fill_delivery_cli.fill_delivery_command(_arguments(command, **changes), parser)


def _install_fake_composition(monkeypatch: pytest.MonkeyPatch, store: Any) -> Any:
    engine = MagicMock()
    monkeypatch.setattr(
        fill_delivery_cli, "load_settings", lambda: Settings(environment=DeploymentEnvironment.TEST)
    )
    monkeypatch.setattr(fill_delivery_cli, "open_engine", lambda *_: engine)
    monkeypatch.setattr(fill_delivery_cli, "verify_database", lambda *_: None)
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
        "PostgresRuntime",
    ):
        monkeypatch.setattr(fill_delivery_cli, name, lambda *_, **__: object())
    monkeypatch.setattr(
        fill_delivery_cli, "build_plan_store", lambda *_: MagicMock(corporate_actions=None)
    )
    monkeypatch.setattr(fill_delivery_cli, "FillDeliveryStore", lambda *_, **__: store)
    return engine


def test_cli_exit_codes_follow_acknowledged_state(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = MagicMock()
    store.intake.return_value = "delivery-1"
    store.status.return_value = {"delivery_id": "delivery-1", "state": "PENDING"}
    engine = _install_fake_composition(monkeypatch, store)
    parser = argparse.ArgumentParser()
    budgets = {
        "max_attempts": 3,
        "elapsed_seconds": 600.0,
        "lease_seconds": 30.0,
        "backoff_seconds": 0.0,
    }
    submit = _arguments("fill-delivery-submit", event_id=str(uuid4()), **budgets)
    assert fill_delivery_cli.fill_delivery_command(submit, parser) == 2
    assert json.loads(capsys.readouterr().out)["state"] == "PENDING"

    store.status.return_value = {"delivery_id": "delivery-1", "state": "ACKED"}
    status = _arguments("fill-delivery-status", delivery_id="delivery-1")
    assert fill_delivery_cli.fill_delivery_command(status, parser) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "ACKED"

    store.status.return_value = {"delivery_id": "delivery-1", "state": "PENDING"}
    store.advance.return_value = {"delivery_id": "delivery-1", "state": "ACKED"}
    resume = _arguments("fill-delivery-resume", delivery_id="delivery-1", limit=2)
    assert fill_delivery_cli.fill_delivery_command(resume, parser) == 0
    assert store.advance.call_count == 1
    assert json.loads(capsys.readouterr().out)["state"] == "ACKED"
    assert engine.dispose.call_count == 3


def test_cli_failure_keeps_only_a_safe_category(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    canary = "postgresql://ts_test:secret@127.0.0.1/ai_investment_test"
    store = MagicMock()
    store.intake.side_effect = RuntimeError(canary)
    _install_fake_composition(monkeypatch, store)
    monkeypatch.setenv("TS_DB_PASSWORD", "synthetic-secret-canary")
    parser = argparse.ArgumentParser()
    budgets = {
        "max_attempts": 3,
        "elapsed_seconds": 600.0,
        "lease_seconds": 30.0,
        "backoff_seconds": 0.0,
    }
    submit = _arguments("fill-delivery-submit", event_id=str(uuid4()), **budgets)
    assert fill_delivery_cli.fill_delivery_command(submit, parser) == 1
    captured = capsys.readouterr()
    assert canary not in captured.out + captured.err
    assert "synthetic-secret-canary" not in captured.out + captured.err
    output = json.loads(captured.out)
    assert output["failure_category"] == "FILL_DELIVERY_FAILED"
    assert output["error_type"] == "RuntimeError"
    assert output["delivery_id"] is None
    log = json.loads(captured.err)
    assert log["trace_id"] == output["trace_id"]
