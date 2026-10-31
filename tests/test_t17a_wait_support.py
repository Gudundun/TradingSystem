"""Pure contract tests for T17-A process support; no PostgreSQL side effects."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from tests import t17a_wait_worker
from tests.t17a_support import (
    RUNTIME_ROOT,
    SOURCE_ROOT,
    ClusterError,
    _authorized_runtime_root,
    _load_environment,
    _runner_temp,
    _safe_process,
)


def test_runner_temp_is_absolute_existing_and_not_script_guessed(tmp_path: Path) -> None:
    assert _runner_temp({"RUNNER_TEMP": str(tmp_path)}) == tmp_path.resolve()
    with pytest.raises(ClusterError, match="required"):
        _runner_temp({})
    with pytest.raises(ClusterError, match="absolute"):
        _runner_temp({"RUNNER_TEMP": "relative/runtime"})
    with pytest.raises(ClusterError, match="exist"):
        _runner_temp({"RUNNER_TEMP": str(tmp_path / "missing")})


def test_authorized_runtime_root_exists_real_and_empty() -> None:
    root = _authorized_runtime_root(os.environ)
    assert root.is_absolute() and root.is_dir()
    assert not root.is_symlink() and not root.is_junction()
    if os.name == "nt":
        assert root == RUNTIME_ROOT.resolve()
    assert SOURCE_ROOT == Path(__file__).resolve().parents[1]


def test_runner_temp_must_be_the_single_authorized_root(tmp_path: Path) -> None:
    with pytest.MonkeyPatch.context() as patch:
        from tests import t17a_support

        authorized = tmp_path / "authorized"
        authorized.mkdir()
        patch.setattr(t17a_support, "RUNTIME_ROOT", authorized)
        with pytest.raises(ClusterError, match="authorized"):
            _authorized_runtime_root({"RUNNER_TEMP": str(tmp_path)}, "nt")


def test_authorized_runtime_root_platform_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests import t17a_support

    with pytest.raises(ClusterError, match="required"):
        _authorized_runtime_root({}, "posix")
    windows_root = tmp_path / "windows-runtime"
    windows_root.mkdir()
    monkeypatch.setattr(t17a_support, "RUNTIME_ROOT", windows_root)
    assert _authorized_runtime_root({"RUNNER_TEMP": str(windows_root)}, "nt") == windows_root
    other = tmp_path / "other-runtime"
    other.mkdir()
    with pytest.raises(ClusterError, match="authorized"):
        _authorized_runtime_root({"RUNNER_TEMP": str(other)}, "nt")

    authorized = tmp_path / "linux-runtime"
    authorized.mkdir()
    monkeypatch.setattr(t17a_support, "SOURCE_ROOT", tmp_path / "source")
    assert _authorized_runtime_root({"RUNNER_TEMP": str(authorized)}, "posix") == authorized
    with pytest.raises(ClusterError, match="separate"):
        _authorized_runtime_root({"RUNNER_TEMP": str(tmp_path)}, "posix")
    with pytest.raises(ClusterError, match="Unsupported"):
        _authorized_runtime_root({"RUNNER_TEMP": str(authorized)}, "java")


def test_cluster_creation_uses_new_unique_child_without_touching_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests import t17a_support

    authorized = tmp_path / "authorized"
    authorized.mkdir()
    previous = authorized / "cluster-existing"
    previous.mkdir()
    monkeypatch.setattr(t17a_support, "RUNTIME_ROOT", authorized)
    monkeypatch.setenv("RUNNER_TEMP", str(authorized))
    monkeypatch.setattr(t17a_support, "pg_bin", lambda environment: tmp_path / "pg")

    def fail(*args: object, **kwargs: object) -> dict[str, str]:
        raise ClusterError("STOP_BEFORE_PROCESS")

    monkeypatch.setattr(t17a_support, "_provision_test_cluster", fail)
    with pytest.raises(ClusterError, match="STOP_BEFORE_PROCESS"):
        with t17a_support.cluster():
            pass
    children = [item for item in authorized.iterdir() if item.name.startswith("cluster-")]
    assert previous in children
    assert children == [previous]


def test_cluster_environment_requires_test_identity_and_contained_storage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "runtime"
    root.mkdir()
    env_file = root / ".test.env"
    env_file.write_text(
        f"TS_ENVIRONMENT=TEST\nTS_STORAGE_ROOT={root / 'storage'}\n", encoding="utf-8"
    )
    assert _load_environment(root)["TS_ENVIRONMENT"] == "TEST"
    env_file.write_text(
        f"TS_ENVIRONMENT=DEV\nTS_STORAGE_ROOT={root / 'storage'}\n", encoding="utf-8"
    )
    with pytest.raises(ClusterError, match="TEST"):
        _load_environment(root)
    env_file.write_text(
        f"TS_ENVIRONMENT=TEST\nTS_STORAGE_ROOT={tmp_path / 'outside'}\n", encoding="utf-8"
    )
    with pytest.raises(ClusterError, match="inside"):
        _load_environment(root)


def test_safe_process_never_returns_secret_material(tmp_path: Path) -> None:
    environment = {**os.environ, "TS_DB_PASSWORD": "protected-probe-value"}
    code = "print('protected-' + 'probe-value')"
    with pytest.raises(ClusterError, match="Protected"):
        _safe_process([sys.executable, "-c", code], environment)


def _packet(root: Path, **changes: object) -> Path:
    value: dict[str, object] = {
        "operation": "STATUS",
        "payload": {"wait_id": str(uuid4())},
        "now": "2026-10-31T00:00:00+00:00",
        "fault": "NONE",
        "result_path": str(root / ("result-" + str(uuid4()) + ".json")),
    }
    value.update(changes)
    path = root / ("packet-" + str(uuid4()) + ".json")
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_worker_packet_is_closed_and_confined_to_runner_temp(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    packet = _packet(root)
    assert t17a_wait_worker._packet(packet, root)["operation"] == "STATUS"
    invalid = _packet(root, extra="not-accepted")
    with pytest.raises(t17a_wait_worker.WorkerError, match="fields"):
        t17a_wait_worker._packet(invalid, root)


def test_worker_packet_rejects_naive_time_and_existing_result(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    naive = _packet(root, now="2026-10-31T00:00:00")
    with pytest.raises(t17a_wait_worker.WorkerError, match="offset"):
        t17a_wait_worker._packet(naive, root)
    result = root / "existing.json"
    result.write_text("{}", encoding="utf-8")
    exists = _packet(root, result_path=str(result))
    with pytest.raises(t17a_wait_worker.WorkerError, match="new"):
        t17a_wait_worker._packet(exists, root)


def test_worker_packet_rejects_non_approval_operation(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    packet = _packet(root, operation="sql")
    with pytest.raises(t17a_wait_worker.WorkerError, match="Unsupported"):
        t17a_wait_worker._packet(packet, root)


def test_worker_packet_rejects_result_outside_runtime(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    outside = tmp_path.parent / ("outside-" + str(uuid4()) + ".json")
    packet = _packet(root, result_path=str(outside))
    with pytest.raises(t17a_wait_worker.WorkerError, match="below"):
        t17a_wait_worker._packet(packet, root)
