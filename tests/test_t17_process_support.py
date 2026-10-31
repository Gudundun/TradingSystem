"""T17 packet/snapshot contract unit tests: no database and no runtime directory."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from sqlalchemy import Engine

from tests import t17_process_support as support
from tests.t17_process_support import (
    TABLE_WHITELIST,
    Composition,
    Packet,
    PacketError,
    ReceiptError,
    load_packet,
)
from trading_system.workflow.contracts import Claim

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
RUN_ID = "11111111-1111-4111-8111-111111111111"
STATUS: dict[str, Any] = {
    "run_id": RUN_ID,
    "state": "RUNNING",
    "definition": support.APPROVAL_DEFINITION,
    "blocked_reason": None,
    "requests": [],
}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    runner = tmp_path / "runner"
    runner.mkdir()
    return runner


@pytest.fixture
def source(tmp_path: Path) -> Path:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    return checkout


@pytest.fixture
def external_runner(tmp_path: Path) -> Path:
    directory = tmp_path / "t17-runner"
    directory.mkdir()
    return directory


def make_document(root: Path, **overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema_version": 1,
        "operation": "APPROVAL",
        "mode": "SNAPSHOT",
        "run_id": RUN_ID,
        "now": NOW.isoformat(),
        "receipt_path": str(root / "receipt.json"),
    }
    document.update(overrides)
    return document


def write_packet(root: Path, document: Mapping[str, Any], name: str = "packet.json") -> Path:
    path = root / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- packet


def test_packet_accepts_exact_contract(root: Path, source: Path) -> None:
    path = write_packet(root, make_document(root))
    packet = load_packet(str(path), runner_temp=root, source_root=source)
    assert packet.schema_version == 1
    assert packet.operation == "APPROVAL"
    assert packet.mode == "SNAPSHOT"
    assert packet.run_id == RUN_ID
    assert packet.now == NOW
    assert packet.receipt_path == root / "receipt.json"


@pytest.mark.parametrize("key", ["sql", "module", "command", "extra", "db_url"])
def test_packet_rejects_extra_fields(root: Path, source: Path, key: str) -> None:
    document = make_document(root)
    document[key] = "SELECT 1"
    path = write_packet(root, document)
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


@pytest.mark.parametrize("key", sorted(support.PACKET_KEYS))
def test_packet_rejects_missing_fields(root: Path, source: Path, key: str) -> None:
    document = make_document(root)
    document.pop(key)
    path = write_packet(root, document)
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


@pytest.mark.parametrize("value", [0, 2, True, "1", None, 1.0])
def test_packet_rejects_non_v1_schema(root: Path, source: Path, value: Any) -> None:
    path = write_packet(root, make_document(root, schema_version=value))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


@pytest.mark.parametrize("value", ["OTHER", "approval", "", 1, None])
def test_packet_rejects_unknown_operation(root: Path, source: Path, value: Any) -> None:
    path = write_packet(root, make_document(root, operation=value))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


@pytest.mark.parametrize("value", ["STOP", "precommit", "", 1, None])
def test_packet_rejects_unknown_mode(root: Path, source: Path, value: Any) -> None:
    path = write_packet(root, make_document(root, mode=value))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


@pytest.mark.parametrize(
    "value",
    ["2026-10-30T12:00:00", "2026-10-30", "not-a-time", 0, None, "2026-10-30T12:00:00Z "],
)
def test_packet_rejects_non_aware_or_malformed_time(root: Path, source: Path, value: Any) -> None:
    path = write_packet(root, make_document(root, now=value))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


@pytest.mark.parametrize("value", ["", " ", "../run", "run id", "run\n", "a" * 201, 7])
def test_packet_rejects_invalid_run_identity(root: Path, source: Path, value: Any) -> None:
    path = write_packet(root, make_document(root, run_id=value))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


def test_packet_rejects_duplicate_keys(root: Path, source: Path) -> None:
    receipt = json.dumps(str(root / "receipt.json"))
    raw = (
        '{"schema_version":1,"schema_version":1,"operation":"APPROVAL",'
        f'"mode":"SNAPSHOT","run_id":"{RUN_ID}","now":"{NOW.isoformat()}",'
        f'"receipt_path":{receipt}}}'
    )
    path = root / "duplicate.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


def test_packet_rejects_non_object_json(root: Path, source: Path) -> None:
    path = root / "array.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


def test_packet_rejects_relative_path(root: Path, source: Path) -> None:
    with pytest.raises(PacketError):
        load_packet("packet.json", runner_temp=root, source_root=source)


def test_packet_rejects_path_outside_runner_temp(tmp_path: Path, root: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    path = write_packet(elsewhere, make_document(root))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=tmp_path / "checkout")


def test_runner_temp_inside_source_checkout_is_rejected(source: Path) -> None:
    runner = source / "runner"
    runner.mkdir()
    path = write_packet(runner, make_document(runner))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=runner, source_root=source)


def test_packet_rejects_existing_receipt_path(root: Path, source: Path) -> None:
    (root / "receipt.json").write_text("prior evidence", encoding="utf-8")
    path = write_packet(root, make_document(root))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


def test_packet_rejects_receipt_outside_runner_temp(
    tmp_path: Path, root: Path, source: Path
) -> None:
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    path = write_packet(root, make_document(root, receipt_path=str(elsewhere / "r.json")))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


def _symlink_or_skip(target: Path, link: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError, NotImplementedError:
        pytest.skip("symlink creation is not permitted on this platform")


def test_packet_rejects_linked_packet(root: Path, source: Path, tmp_path: Path) -> None:
    target = tmp_path / "outside.json"
    target.write_text(json.dumps(make_document(root)), encoding="utf-8")
    link = root / "packet-link.json"
    _symlink_or_skip(target, link)
    with pytest.raises(PacketError):
        load_packet(str(link), runner_temp=root, source_root=source)


def test_packet_rejects_linked_receipt(root: Path, source: Path, tmp_path: Path) -> None:
    target = tmp_path / "outside-receipt.json"
    target.write_text("{}", encoding="utf-8")
    link = root / "receipt.json"
    _symlink_or_skip(target, link)
    path = write_packet(root, make_document(root))
    with pytest.raises(PacketError):
        load_packet(str(path), runner_temp=root, source_root=source)


# --------------------------------------------------------------------------- receipt


def test_write_receipt_round_trips_and_serializes(root: Path) -> None:
    path = root / "receipt.json"
    support.write_receipt(
        path,
        {"when": NOW, "amount": Decimal("1.50"), "id": UUID(RUN_ID), "nested": {"b": 1}},
    )
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["when"] == NOW.isoformat()
    assert loaded["amount"] == "1.50"
    assert loaded["id"] == RUN_ID
    assert loaded["nested"] == {"b": 1}
    assert list(root.glob("receipt.json.*.tmp")) == []


def test_write_receipt_refuses_overwrite(root: Path) -> None:
    path = root / "receipt.json"
    path.write_text("prior", encoding="utf-8")
    with pytest.raises(ReceiptError):
        support.write_receipt(path, {"ok": True})


def test_write_receipt_refuses_linked_target(root: Path, tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    link = root / "receipt.json"
    _symlink_or_skip(target, link)
    with pytest.raises(ReceiptError):
        support.write_receipt(link, {"ok": True})


# --------------------------------------------------------------------------- snapshot


def test_whitelist_is_static_and_exact() -> None:
    expected = {
        "workflow.runs",
        "workflow.requests",
        "workflow.attempts",
        "approval.decisions",
        "approval.envelopes",
        "approval.publications",
        "approval.outbox",
        "execution.fill_results",
        "execution.fills",
        "execution.fill_outbox",
        "portfolio.ledger",
        "portfolio.accounting_runs",
        "portfolio.accounting_events",
        "portfolio.accounting_receipts",
        "portfolio.accounting_states",
        "portfolio.accounting_heads",
        "portfolio.accounting_publications",
        "portfolio.accounting_outbox",
    }
    assert {name for name, _ in TABLE_WHITELIST} == expected
    for name, order in TABLE_WHITELIST:
        assert re.fullmatch(r"[a-z_]+\.[a-z_]+", name)
        assert order and all(re.fullmatch(r"[a-z_]+", column) for column in order)


def test_operation_constants_match_formal_owners() -> None:
    from trading_system.approval.contracts import DEFINITION as approval_definition
    from trading_system.approval.contracts import OPERATION as approval_operation
    from trading_system.execution.fill_contracts import DEFINITION as fill_definition
    from trading_system.execution.fill_contracts import OPERATION as fill_operation
    from trading_system.portfolio.accounting_contracts import DEFINITION as accounting_definition
    from trading_system.portfolio.accounting_contracts import OPERATION as accounting_operation

    assert support.APPROVAL_DEFINITION == approval_definition
    assert support.APPROVAL_OPERATION == approval_operation
    assert support.FILL_DEFINITION == fill_definition
    assert support.FILL_OPERATION == fill_operation
    assert support.ACCOUNTING_DEFINITION == accounting_definition
    assert support.ACCOUNTING_OPERATION == accounting_operation


def test_stable_digest_is_canonical_but_row_order_sensitive() -> None:
    first = support.stable_digest([{"b": NOW, "a": Decimal("1.50")}, {"id": UUID(RUN_ID)}])
    reordered_keys = support.stable_digest([{"a": Decimal("1.50"), "b": NOW}, {"id": UUID(RUN_ID)}])
    reordered_rows = support.stable_digest([{"id": UUID(RUN_ID)}, {"b": NOW, "a": Decimal("1.50")}])
    assert first == reordered_keys
    assert first != reordered_rows
    assert first != support.stable_digest([{"a": "1.5", "b": NOW.isoformat()}])


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _Result:
        return self

    def one(self) -> dict[str, Any]:
        return self._rows[0]

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, tables: dict[str, list[dict[str, Any]]], run: dict[str, Any]) -> None:
        self.tables = tables
        self.run = run

    def execute(self, statement: Any, parameters: Any = None) -> _Result:
        del parameters
        sql = " ".join(str(statement).split())
        if sql.startswith("SELECT id,step,state"):
            requests = cast(list[dict[str, Any]], self.run.get("_requests", []))
            return _Result(requests)
        for name, rows in self.tables.items():
            if sql.startswith(f"SELECT * FROM {name} ORDER BY"):
                return _Result(rows)
        if sql.startswith("SELECT * FROM workflow.runs "):
            return _Result([self.run])
        raise AssertionError(f"unexpected SQL: {sql}")

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _FakeEngine:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection
        self.opened = 0

    def connect(self) -> _FakeConnection:
        self.opened += 1
        return self.connection


class _FakeStatus:
    def __init__(self, status: dict[str, Any]) -> None:
        self._status = status

    def status(self, run_id: str) -> dict[str, Any]:
        del run_id
        return dict(self._status)


def _empty_tables() -> dict[str, list[dict[str, Any]]]:
    return {name: [] for name, _ in TABLE_WHITELIST}


def test_snapshot_committed_read_uses_a_fresh_connection() -> None:
    tables = _empty_tables()
    tables["approval.outbox"] = [{"id": "outbox-1"}]
    connection = _FakeConnection(
        tables, {"state": "RUNNING", "definition": "approval.decide@1", "blocked_reason": None}
    )
    engine = _FakeEngine(connection)
    result = support.snapshot(cast(Engine, engine), _FakeStatus(STATUS), RUN_ID)
    assert result["visibility"] == "COMMITTED_READ"
    assert result["status"] == STATUS
    assert result["tables"]["approval.outbox"] == {
        "count": 1,
        "sha256": support.stable_digest([{"id": "outbox-1"}]),
    }
    assert result["tables"]["workflow.runs"]["count"] == 0
    assert engine.opened == 1


def test_snapshot_in_transaction_reads_the_publish_connection() -> None:
    connection = _FakeConnection(
        _empty_tables(),
        {"state": "RUNNING", "definition": "approval.decide@1", "blocked_reason": None},
    )
    engine = _FakeEngine(connection)
    result = support.snapshot(
        cast(Engine, engine), _FakeStatus(STATUS), RUN_ID, connection=cast(Any, connection)
    )
    assert result["visibility"] == "IN_TRANSACTION"
    assert result["status"]["state"] == "RUNNING"
    assert engine.opened == 0


# --------------------------------------------------------------------------- driver


def _claim() -> Claim:
    return Claim(RUN_ID, "request-1", "attempt-1", "completion-1", "approval.decide", 0, NOW)


class _Crash(BaseException):
    def __init__(self, code: int) -> None:
        self.code = code


def _hard_exit(code: int) -> Any:
    raise _Crash(code)


class _FakeRuntime:
    def __init__(self, claim: Claim | None = None, status: dict[str, Any] | None = None) -> None:
        self.claim_value = claim
        self.status_value = dict(STATUS if status is None else status)
        self.calls: list[tuple[str, str]] = []
        self.publish_hook: Any = None

    def status(self, run_id: str) -> dict[str, Any]:
        self.calls.append(("status", run_id))
        return dict(self.status_value)

    def claim(self, run_id: str, now: datetime) -> Claim | None:
        self.calls.append(("claim", run_id))
        return self.claim_value

    def publish(self, claim: Claim, now: datetime) -> str:
        self.calls.append(("publish", claim.request_id))
        if self.publish_hook is not None:
            self.publish_hook()
        return "published-ref"

    def complete(self, claim: Claim, now: datetime) -> None:
        self.calls.append(("complete", claim.request_id))

    def recover(self, now: datetime) -> list[str]:
        self.calls.append(("recover", ""))
        return []


_CAPABILITY = object()


def _composition(
    runtime: Any, engine: Engine | None = None, capability: Any = _CAPABILITY
) -> Composition:
    return Composition(
        engine if engine is not None else cast(Engine, MagicMock()),
        cast(Any, runtime),
        capability,
        NOW,
    )


def _packet(mode: str, root: Path, operation: str = "APPROVAL") -> Packet:
    return Packet(1, operation, mode, RUN_ID, NOW, root / "receipt.json")


def _capture() -> tuple[list[tuple[Path, Mapping[str, Any]]], Any]:
    receipts: list[tuple[Path, Mapping[str, Any]]] = []

    def writer(path: Path, payload: Mapping[str, Any]) -> None:
        receipts.append((path, payload))

    return receipts, writer


def _snapshot_for(status: dict[str, Any]) -> Any:
    def fake(*args: Any, **kwargs: Any) -> dict[str, Any]:
        del args
        visibility = "IN_TRANSACTION" if "connection" in kwargs else "COMMITTED_READ"
        return {"run_id": RUN_ID, "visibility": visibility, "status": status, "tables": {}}

    return fake


def test_claim_mode_persists_claim_then_hard_exits(tmp_path: Path) -> None:
    runtime = _FakeRuntime(claim=_claim())
    receipts, writer = _capture()
    with pytest.raises(_Crash) as raised:
        support.run_mode(
            _packet("CLAIM", tmp_path),
            _composition(runtime),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(STATUS),
        )
    assert raised.value.code == 17
    assert ("claim", RUN_ID) in runtime.calls
    assert not [call for call in runtime.calls if call[0] == "publish"]
    receipt = receipts[0][1]
    assert receipt["boundary"] == "claim_persisted"
    assert receipt["workflow_state"] == "RUNNING"
    assert receipt["claim"]["request_id"] == "request-1"
    assert receipt["requested_now"] == NOW.isoformat()


def test_committed_mode_publishes_then_hard_exits(tmp_path: Path) -> None:
    runtime = _FakeRuntime(claim=_claim())
    receipts, writer = _capture()
    with pytest.raises(_Crash) as raised:
        support.run_mode(
            _packet("COMMITTED", tmp_path),
            _composition(runtime),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(STATUS),
        )
    assert raised.value.code == 17
    assert ("publish", "request-1") in runtime.calls
    assert ("complete", "request-1") not in runtime.calls
    receipt = receipts[0][1]
    assert receipt["boundary"] == "publish_returned"
    assert receipt["published"] is True
    assert receipt["published_ref"] == "published-ref"
    assert receipt["visibility"] == "COMMITTED_READ"


def test_committed_mode_without_claim_does_not_fabricate_publication(tmp_path: Path) -> None:
    runtime = _FakeRuntime(claim=None)
    receipts, writer = _capture()
    with pytest.raises(_Crash):
        support.run_mode(
            _packet("COMMITTED", tmp_path),
            _composition(runtime),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(STATUS),
        )
    assert not [call for call in runtime.calls if call[0] == "publish"]
    assert receipts[0][1]["published"] is False


def test_resume_reconciles_then_completes_when_a_claim_exists(tmp_path: Path) -> None:
    runtime = _FakeRuntime(claim=_claim())
    receipts, writer = _capture()
    assert (
        support.run_mode(
            _packet("RESUME", tmp_path),
            _composition(runtime),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(STATUS),
        )
        == 0
    )
    assert [call[0] for call in runtime.calls] == [
        "status",
        "recover",
        "claim",
        "publish",
        "complete",
        "status",
    ]
    receipt = receipts[0][1]
    assert receipt["completed"] is True
    assert receipt["published"] is True


def test_resume_without_claim_reports_actual_status(tmp_path: Path) -> None:
    actual = {**STATUS, "state": "RUNNING"}
    runtime = _FakeRuntime(claim=None, status=actual)
    receipts, writer = _capture()
    assert (
        support.run_mode(
            _packet("RESUME", tmp_path),
            _composition(runtime),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(actual),
        )
        == 0
    )
    assert not [call for call in runtime.calls if call[0] in {"publish", "complete"}]
    receipt = receipts[0][1]
    assert receipt["workflow_state"] == "RUNNING"
    assert receipt["completed"] is False
    assert receipt["published"] is False


def test_snapshot_mode_is_read_only(tmp_path: Path) -> None:
    runtime = _FakeRuntime(claim=_claim())
    receipts, writer = _capture()
    assert (
        support.run_mode(
            _packet("SNAPSHOT", tmp_path),
            _composition(runtime, capability=None),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(STATUS),
        )
        == 0
    )
    assert [call[0] for call in runtime.calls] == ["status"]
    assert receipts[0][1]["read_only"] is True


def test_run_definition_mismatch_is_refused_before_claim(tmp_path: Path) -> None:
    old = {**STATUS, "definition": "approval.decide@0"}
    runtime = _FakeRuntime(claim=_claim(), status=old)
    _receipts, writer = _capture()
    with pytest.raises(PacketError):
        support.run_mode(
            _packet("CLAIM", tmp_path),
            _composition(runtime),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(old),
        )
    assert not [call for call in runtime.calls if call[0] != "status"]


def test_non_snapshot_mode_requires_a_capability(tmp_path: Path) -> None:
    runtime = _FakeRuntime(claim=_claim())
    _receipts, writer = _capture()
    with pytest.raises(PacketError):
        support.run_mode(
            _packet("CLAIM", tmp_path),
            _composition(runtime, capability=None),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(STATUS),
        )


@pytest.mark.parametrize(
    ("statement", "table", "expected"),
    [
        ("INSERT INTO approval.outbox VALUES (:id,:d)", "approval.outbox", True),
        ("insert   into\napproval.outbox values (1)", "approval.outbox", True),
        ("INSERT INTO execution.fill_outbox VALUES (:id,:r)", "execution.fill_outbox", True),
        (
            "INSERT INTO portfolio.accounting_outbox VALUES (:id,:c)",
            "portfolio.accounting_outbox",
            True,
        ),
        ("INSERT INTO approval.decisions VALUES (:id)", "approval.outbox", False),
        ("INSERT INTO approval.outbox_archive VALUES (1)", "approval.outbox", False),
        ("SELECT * FROM approval.outbox", "approval.outbox", False),
        (None, "approval.outbox", False),
    ],
)
def test_outbox_boundary_matching(statement: object, table: str, expected: bool) -> None:
    assert support._is_outbox_insert(statement, table) is expected


def test_precommit_writes_receipt_inside_outbox_boundary(tmp_path: Path) -> None:
    runtime = _FakeRuntime(claim=_claim())
    receipts, writer = _capture()
    listeners: dict[str, Any] = {}

    def listen(engine: Any, name: str, handler: Any) -> None:
        del engine
        listeners[name] = handler

    def remove(engine: Any, name: str, handler: Any) -> None:
        del engine, handler
        listeners.pop(name, None)

    def publish_hook() -> None:
        listeners["after_cursor_execute"](
            object(), None, "INSERT INTO approval.outbox VALUES (:id,:d)", None, None, False
        )

    runtime.publish_hook = publish_hook
    with pytest.raises(_Crash) as raised:
        support.run_mode(
            _packet("PRECOMMIT", tmp_path),
            _composition(runtime),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(STATUS),
            listen=listen,
            remove=remove,
        )
    assert raised.value.code == 17
    receipt = receipts[0][1]
    assert receipt["boundary_reached"] is True
    assert receipt["boundary"] == "outbox_insert_after_execute"
    assert receipt["visibility"] == "IN_TRANSACTION"
    assert receipt["outbox_table"] == "approval.outbox"
    assert receipt["claim"]["request_id"] == "request-1"
    assert listeners == {}


def test_precommit_reports_when_the_boundary_was_not_reached(tmp_path: Path) -> None:
    runtime = _FakeRuntime(claim=_claim())
    receipts, writer = _capture()
    with pytest.raises(_Crash):
        support.run_mode(
            _packet("PRECOMMIT", tmp_path),
            _composition(runtime),
            exit_fn=_hard_exit,
            receipt_writer=writer,
            snapshot_fn=_snapshot_for(STATUS),
            listen=lambda *args: None,
            remove=lambda *args: None,
        )
    assert receipts[0][1]["boundary_reached"] is False


# --------------------------------------------------------------------------- entry


def _unexpected_composition(packet: Packet) -> Composition:
    raise AssertionError(f"composition must not run for {packet.mode}")


def test_main_rejects_invalid_packet_before_composition(
    external_runner: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = external_runner / "bad.json"
    path.write_text("{}", encoding="utf-8")
    result = support.main(
        ["--packet", str(path)],
        environ={"RUNNER_TEMP": str(external_runner)},
        compose_fn=_unexpected_composition,
    )
    assert result == 2
    output = capsys.readouterr().out
    assert json.loads(output)["failure_category"] == "T17_PACKET_INVALID"


def test_main_does_not_leak_raw_composition_errors(
    external_runner: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    canary = "postgresql://ts_test:secret@127.0.0.1/ai_investment_test"
    document = make_document(external_runner)
    path = write_packet(external_runner, document)

    def exploding(packet: Packet) -> Composition:
        del packet
        raise RuntimeError(canary)

    result = support.main(
        ["--packet", str(path)],
        environ={"RUNNER_TEMP": str(external_runner)},
        compose_fn=exploding,
    )
    assert result == 1
    output = capsys.readouterr().out
    assert canary not in output
    assert "secret" not in output
    assert json.loads(output)["failure_category"] == "T17_COMPOSITION_FAILED"


def test_main_requires_runner_temp(
    external_runner: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_packet(external_runner, make_document(external_runner))
    result = support.main(["--packet", str(path)], environ={}, compose_fn=_unexpected_composition)
    assert result == 2
    assert json.loads(capsys.readouterr().out)["failure_category"] == "T17_PACKET_INVALID"
