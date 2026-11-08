"""T18-A real-process driver: one bounded backup/restore/verify mode.

The packet selects only a frozen operation and fault boundary.  It never
contains SQL, module names, commands or credentials.  Hard exits use
``os._exit(17)`` inside the recovery engine so no rollback can hide them.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from trading_system.platform.recovery import backup, restore, verify
from trading_system.platform.recovery_contracts import (
    BOUNDARIES,
    RecoveryError,
    authorized_runtime_root,
    validate_run_dir,
)

OPERATIONS = frozenset({"BACKUP", "RESTORE", "VERIFY"})
PACKET_KEYS = frozenset(
    {"schema_version", "operation", "run_dir", "set_id", "case_id", "fault", "receipt_path"}
)
MAX_PACKET_BYTES = 16 * 1024


class WorkerError(RuntimeError):
    pass


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise WorkerError("duplicate packet key")
        result[key] = value
    return result


def _packet(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_PACKET_BYTES:
        raise WorkerError("packet is invalid")
    try:
        value: Any = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkerError("packet is not UTF-8 JSON") from exc
    if not isinstance(value, dict) or set(value) != PACKET_KEYS:
        raise WorkerError("packet fields are not v1")
    if value["schema_version"] != 1 or type(value["schema_version"]) is not int:
        raise WorkerError("packet schema_version must be 1")
    if value["operation"] not in OPERATIONS:
        raise WorkerError("packet operation is not bounded")
    if value["fault"] != "NONE" and value["fault"] not in BOUNDARIES:
        raise WorkerError("packet fault is not bounded")
    for key in ("run_dir", "set_id", "receipt_path"):
        if not isinstance(value[key], str):
            raise WorkerError("packet paths must be strings")
    if value["case_id"] is not None and not isinstance(value["case_id"], str):
        raise WorkerError("packet case_id must be a string or null")
    return value


def _uuid(value: str, label: str) -> str:
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise WorkerError(f"{label} must be a UUID") from exc


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="t18a_worker")
    parser.add_argument("--packet", required=True)
    arguments = parser.parse_args(sys.argv[1:] if argv is None else argv)
    values = os.environ if environ is None else environ
    try:
        root = authorized_runtime_root(values)
        packet = _packet(Path(arguments.packet))
        run_dir = validate_run_dir(Path(packet["run_dir"]), root)
        evidence = run_dir / "evidence"
        packet_path = Path(arguments.packet).resolve(strict=True)
        if evidence.resolve() not in packet_path.parents:
            raise WorkerError("packet is outside run evidence")
        receipt = Path(packet["receipt_path"])
        if not receipt.is_absolute() or receipt.exists() or receipt.is_symlink():
            raise WorkerError("receipt must be a new absolute path")
        if evidence.resolve() not in receipt.parent.resolve(strict=True).parents:
            raise WorkerError("receipt is outside run evidence")
        set_id = _uuid(packet["set_id"], "set_id")
        case_id = None if packet["case_id"] is None else _uuid(packet["case_id"], "case_id")
        operation = packet["operation"]
        fault = None if packet["fault"] == "NONE" else str(packet["fault"])
        if operation == "BACKUP":
            result = backup(run_dir, set_id, fault=fault)
        elif operation == "RESTORE":
            if case_id is None:
                raise WorkerError("RESTORE requires case_id")
            result = restore(run_dir, set_id, case_id, fault=fault)
        else:
            if case_id is None:
                raise WorkerError("VERIFY requires case_id")
            if fault is not None:
                raise WorkerError("VERIFY has no fault boundary")
            result = verify(run_dir, set_id, case_id)
        payload = {
            "schema_version": 1,
            "pid": os.getpid(),
            "operation": operation,
            "fault": packet["fault"],
            "ok": True,
            "result": result,
        }
        descriptor = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, sort_keys=True, default=str))
            stream.flush()
            os.fsync(stream.fileno())
        return 0
    except RecoveryError as exc:
        print(json.dumps({"ok": False, "failure_category": exc.category}))
        return 1
    except WorkerError as exc:
        print(json.dumps({"ok": False, "failure_category": "T18A_PACKET_INVALID"}))
        del exc
        return 2
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "T18A_WORKER_FAILED",
                    "error_type": type(exc).__name__,
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
