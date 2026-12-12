"""Offline tests for the retained maintenance-event history readback."""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Connection

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_t18p_stable_content_target as _stable  # type: ignore[import-not-found]

import trading_system.platform.recovery as recovery_module
from trading_system.platform.recovery_contracts import (
    IntegrityFailure,
    canonical_bytes,
)

_REVISION = _stable._REVISION_0025
_CONTRACT = "t18.personal-maintenance@2"


def _prefix_sha(chunks: list[bytes]) -> str:
    digest = hashlib.sha256()
    digest.update(f"{len(chunks)}\n".encode())
    for chunk in chunks:
        digest.update(chunk)
    return digest.hexdigest()


def _build_set(
    tmp_path: Path,
    chunks: list[bytes],
) -> tuple[Path, Any]:
    set_path, manifest, source_tables = _stable._build_set(tmp_path)
    tables = {name: dict(entry) for name, entry in source_tables.items()}
    tables["platform.maintenance_events"] = {
        "count": len(chunks),
        "sha256": _prefix_sha(chunks),
    }
    manifest = _stable._reseal_content(set_path, manifest, canonical_bytes(tables) + b"\n")
    return set_path, manifest


class _Copy:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    def __enter__(self) -> _Copy:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def __iter__(self) -> Iterator[bytes]:
        return iter(self._chunks)


class _Cursor:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    def copy(self, statement: Any) -> _Copy:
        return _Copy(self._chunks)


class _Driver:
    def __init__(
        self,
        bindings: list[tuple[Any, ...]],
        chunks: list[bytes],
    ) -> None:
        self.bindings = bindings
        self.chunks = chunks
        self.commands: list[str] = []
        self.permanent_events_table = True

    def execute(self, statement: Any) -> Any:
        command = str(statement)
        self.commands.append(command)
        if "current_setting('search_path')" in command:
            return _stable._FakeRows([_stable._EXPECTED_SETTINGS])
        if "alembic_version" in command:
            return _stable._FakeRows([(_REVISION,)])
        if "relation.relrowsecurity" in command:
            return _stable._FakeRows([(False,)])
        if "relation.relpersistence" in command:
            return _stable._FakeRows([(self.permanent_events_table,)])
        if "maintenance_events" in command:
            assert "FROM ONLY platform.maintenance_events" in command
            assert "(pg_catalog.to_jsonb(e) - 'event_hash')::text" in command
            return _stable._FakeRows(self.bindings)
        return _stable._FakeRows([])

    def cursor(self) -> _Cursor:
        return _Cursor(self.chunks)


def _install_target(
    monkeypatch: pytest.MonkeyPatch,
    *,
    driver: _Driver,
    target: Any,
) -> None:
    transaction_identity = ("backend", "7/9", _stable._TARGET_ROLE, _stable._TARGET_ROLE)
    identity = {
        "database": "ai_investment_test",
        "database_oid": _stable._TARGET_OID,
        "role": _stable._TARGET_ROLE,
        "system_identifier": _stable._TARGET_SYSTEM_IDENTIFIER,
        "data_directory": target.cluster.data_directory,
        "host": "127.0.0.1",
        "port": 63372,
        "server_version_num": 180000,
    }
    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: driver)
    monkeypatch.setattr(
        recovery_module,
        "_personal_target_transaction",
        lambda connection: ("on", "repeatable read"),
    )
    monkeypatch.setattr(
        recovery_module,
        "_owner_capture_transaction_identity",
        lambda connection, driver: transaction_identity,
    )
    monkeypatch.setattr(
        recovery_module,
        "_personal_target_identity",
        lambda connection, *, expected, expected_role, expected_database_oid: identity,
    )
    monkeypatch.setattr(recovery_module, "_personal_row_security", lambda connection: "off")


def _read(
    set_path: Path,
    manifest: Any,
    target: Any,
) -> Any:
    return recovery_module._read_personal_maintenance_history_on_target(
        cast(Connection, object()),
        set_path=set_path,
        expected_manifest_sha256=manifest.manifest_sha256,
        source_resource=manifest.source.resource,
        expected_revision=manifest.source.revision,
        target_resource=target,
        expected_target_role=_stable._TARGET_ROLE,
        expected_target_database_oid=target.database.oid,
    )


def _bindings(
    source_incarnation: str,
    target_incarnation: str,
    *,
    appended_resource: str | None = None,
    appended_prev_hash: str | None = None,
) -> list[tuple[Any, ...]]:
    return [
        (1, source_incarnation, _CONTRACT, None, "a" * 64, True),
        (2, source_incarnation, _CONTRACT, "a" * 64, "b" * 64, True),
        (
            4,
            target_incarnation if appended_resource is None else appended_resource,
            _CONTRACT,
            "b" * 64 if appended_prev_hash is None else appended_prev_hash,
            "c" * 64,
            True,
        ),
    ]


def test_readback_verifies_original_prefix_and_reports_appended_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = [b'{"event_seq":1}\n', b'{"event_seq":2}\n']
    set_path, manifest = _build_set(tmp_path, chunks)
    target = _stable._target_resource()
    driver = _Driver(
        _bindings(manifest.source.resource.incarnation, target.incarnation),
        chunks,
    )
    _install_target(monkeypatch, driver=driver, target=target)

    evidence = _read(set_path, manifest, target)

    assert evidence.source_event_count == 2
    assert evidence.target_event_count == 3
    assert evidence.appended_event_count == 1
    assert evidence.original_first_event_seq == 1
    assert evidence.original_last_event_seq == 2
    assert evidence.appended_first_event_seq == 4
    assert evidence.original_tail_event_hash == "b" * 64
    assert evidence.appended_tail_event_hash == "c" * 64
    assert evidence.observed_original_sha256 == evidence.source_events_sha256
    assert evidence.coverage.original_rows == "EXACT_COUNT_AND_FULL_ROW_SHA256"
    assert evidence.coverage.appended_state_machine == "NOT_VERIFIED"
    assert evidence.coverage.target_gate == "NOT_COVERED"
    assert evidence.coverage.other_tables == "NOT_COVERED"
    assert evidence.coverage.complete_recovery_set is False
    assert len(evidence.readback_sha256) == 64


def test_readback_rejects_appended_row_with_forged_digest_despite_valid_pointer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = [b'{"event_seq":1}\n', b'{"event_seq":2}\n']
    set_path, manifest = _build_set(tmp_path, chunks)
    target = _stable._target_resource()
    bindings = _bindings(manifest.source.resource.incarnation, target.incarnation)
    bindings[-1] = (*bindings[-1][:-1], False)
    driver = _Driver(bindings, chunks)
    _install_target(monkeypatch, driver=driver, target=target)

    with pytest.raises(IntegrityFailure, match="row hash does not match its content"):
        _read(set_path, manifest, target)


def test_readback_rejects_an_event_view_before_reading_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = [b'{"event_seq":1}\n', b'{"event_seq":2}\n']
    set_path, manifest = _build_set(tmp_path, chunks)
    target = _stable._target_resource()
    driver = _Driver(_bindings(manifest.source.resource.incarnation, target.incarnation), chunks)
    driver.permanent_events_table = False
    _install_target(monkeypatch, driver=driver, target=target)

    with pytest.raises(IntegrityFailure, match="must be a standalone permanent table"):
        _read(set_path, manifest, target)
    assert not any(
        "FROM ONLY platform.maintenance_events" in command for command in driver.commands
    )


def test_readback_rejects_changed_original_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_chunks = [b'{"event_seq":1}\n', b'{"event_seq":2}\n']
    set_path, manifest = _build_set(tmp_path, source_chunks)
    target = _stable._target_resource()
    driver = _Driver(
        _bindings(manifest.source.resource.incarnation, target.incarnation),
        [b'{"event_seq":1}\n', b'{"event_seq":2,"changed":true}\n'],
    )
    _install_target(monkeypatch, driver=driver, target=target)

    with pytest.raises(IntegrityFailure, match="original maintenance event prefix"):
        _read(set_path, manifest, target)


def test_readback_rejects_appended_row_from_old_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = [b'{"event_seq":1}\n', b'{"event_seq":2}\n']
    set_path, manifest = _build_set(tmp_path, chunks)
    target = _stable._target_resource()
    driver = _Driver(
        _bindings(
            manifest.source.resource.incarnation,
            target.incarnation,
            appended_resource=manifest.source.resource.incarnation,
        ),
        chunks,
    )
    _install_target(monkeypatch, driver=driver, target=target)

    with pytest.raises(IntegrityFailure, match="not bound to the target resource"):
        _read(set_path, manifest, target)


def test_readback_rejects_broken_appended_hash_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = [b'{"event_seq":1}\n', b'{"event_seq":2}\n']
    set_path, manifest = _build_set(tmp_path, chunks)
    target = _stable._target_resource()
    driver = _Driver(
        _bindings(
            manifest.source.resource.incarnation,
            target.incarnation,
            appended_prev_hash="d" * 64,
        ),
        chunks,
    )
    _install_target(monkeypatch, driver=driver, target=target)

    with pytest.raises(IntegrityFailure, match="hash chain is not continuous"):
        _read(set_path, manifest, target)


def test_readback_rejects_short_or_out_of_order_target_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks = [b'{"event_seq":1}\n', b'{"event_seq":2}\n']
    set_path, manifest = _build_set(tmp_path, chunks)
    target = _stable._target_resource()

    short_driver = _Driver(
        [(1, manifest.source.resource.incarnation, _CONTRACT, None, "a" * 64, True)],
        chunks,
    )
    _install_target(monkeypatch, driver=short_driver, target=target)
    with pytest.raises(IntegrityFailure, match="fewer events"):
        _read(set_path, manifest, target)

    duplicate_driver = _Driver(
        [
            (1, manifest.source.resource.incarnation, _CONTRACT, None, "a" * 64, True),
            (2, manifest.source.resource.incarnation, _CONTRACT, "a" * 64, "b" * 64, True),
            (2, target.incarnation, _CONTRACT, "b" * 64, "c" * 64, True),
        ],
        chunks,
    )
    _install_target(monkeypatch, driver=duplicate_driver, target=target)
    with pytest.raises(IntegrityFailure, match="sequence binding is invalid"):
        _read(set_path, manifest, target)


def test_readback_rejects_missing_source_event_inventory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_path, manifest, source_tables = _stable._build_set(tmp_path)
    tables = {name: dict(entry) for name, entry in source_tables.items()}
    del tables["platform.maintenance_events"]
    manifest = _stable._reseal_content(set_path, manifest, canonical_bytes(tables) + b"\n")
    target = _stable._target_resource()
    _install_target(
        monkeypatch,
        driver=_Driver([], [b'{"event_seq":1}\n']),
        target=target,
    )

    with pytest.raises(IntegrityFailure, match="coverage differs"):
        _read(set_path, manifest, target)
