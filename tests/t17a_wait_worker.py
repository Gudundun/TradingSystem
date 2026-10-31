"""Real-process driver for T17-A wait and original publication boundaries.

Each invocation composes the production Approval Owner and Workflow Runtime.
The packet only selects a bounded operation or fault point; it never supplies
SQL, table names or arbitrary Python.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Any, Protocol, cast

from sqlalchemy import Engine, event

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.approval.contracts import DEFINITION, OPERATION
from trading_system.approval.wait.infrastructure import WaitStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime

MAX_PACKET_BYTES = 64 * 1024
OPERATIONS = frozenset({"SUBMIT", "STATUS", "DISPOSE", "CANCEL", "RESUME"})
FAULTS = frozenset(
    {
        "NONE",
        "AFTER_ADMISSION",
        "HOLD_AFTER_CLOSE",
        "BEFORE_PUBLICATION",
        "AFTER_PUBLICATION",
    }
)
PACKET_KEYS = frozenset({"operation", "payload", "now", "fault", "result_path"})


class WorkerError(RuntimeError):
    """The packet or invocation is outside the finite test contract."""


class _TestClockOwner(Protocol):
    __dict__: dict[str, Any]


@dataclass(frozen=True)
class Owned:
    engine: Engine
    waits: WaitStore
    approvals: ApprovalStore
    runtime: PostgresRuntime
    clocks: tuple[_TestClockOwner, ...]


def _root() -> Path:
    raw = os.environ.get("RUNNER_TEMP")
    if raw is None or not raw:
        raise WorkerError("RUNNER_TEMP is required")
    root = Path(raw)
    if not root.is_absolute() or root.is_symlink() or root.is_junction():
        raise WorkerError("RUNNER_TEMP must be an absolute real directory")
    try:
        resolved = root.resolve(strict=True)
    except OSError as exc:
        raise WorkerError("RUNNER_TEMP must exist") from exc
    if not resolved.is_dir():
        raise WorkerError("RUNNER_TEMP must be a directory")
    return resolved


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _packet(path: Path, root: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise WorkerError("Packet must be a regular file")
    resolved = path.resolve(strict=True)
    if not _inside(resolved, root):
        raise WorkerError("Packet must remain below RUNNER_TEMP")
    if resolved.stat().st_size > MAX_PACKET_BYTES:
        raise WorkerError("Packet too large")
    value: Any = json.loads(resolved.read_bytes())
    if not isinstance(value, dict) or set(value) != PACKET_KEYS:
        raise WorkerError("Packet fields do not match the worker contract")
    if value["operation"] not in OPERATIONS or value["fault"] not in FAULTS:
        raise WorkerError("Unsupported operation or fault")
    if not isinstance(value["payload"], dict):
        raise WorkerError("Payload must be an object")
    if value["now"] is not None:
        if not isinstance(value["now"], str):
            raise WorkerError("Explicit TEST time must be an ISO string")
        instant = datetime.fromisoformat(value["now"])
        if instant.utcoffset() is None:
            raise WorkerError("Explicit TEST time requires an offset")
    result = Path(str(value["result_path"]))
    if not result.is_absolute() or result.is_symlink() or result.exists():
        raise WorkerError("Result must be a new absolute path")
    if not _inside(result.parent, root):
        raise WorkerError("Result must remain below RUNNER_TEMP")
    return value


def _write(path: Path, value: dict[str, Any]) -> None:
    if path.is_symlink() or path.exists():
        raise WorkerError("Result path was replaced after validation")
    data = json.dumps(value, sort_keys=True, default=str).encode("utf-8")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _hold_after_close(packet: dict[str, Any]) -> None:
    """Hold a real process after its committed closure for a competing process."""
    result = Path(str(packet["result_path"]))
    marker = result.with_name(result.name + ".hold")
    release = result.with_name(result.name + ".release")
    descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if release.is_file():
            return
        time.sleep(0.05)
    raise WorkerError("Timed out holding a committed wait closure")


def compose() -> Owned:
    settings = load_settings()
    if settings.environment.value != "TEST":
        raise WorkerError("Synthetic TEST required")
    clock = SystemClock()
    secrets = EnvironmentSecrets()
    redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
    logger = StructuredLogger(sys.stderr, clock, redactor)
    engine = open_engine(settings, secrets)
    try:
        with engine.connect() as connection:
            verify_database(connection, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        plans = build_plan_store(engine, cas, clock, logger, redactor)
        approvals = ApprovalStore(
            engine,
            cas,
            "TEST",
            plans,
            ApprovalPolicyStore(engine, cas, "TEST", redactor),
            redactor,
            calendars=MarketCapability(cas, "TEST"),
        )
        waits = WaitStore(approvals)
        runtime = PostgresRuntime(
            engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            fixed_test_time=True,
            capabilities={OPERATION: approvals},
        )
        # The packet owns one explicit TEST instant. Read-side Owner ports that
        # validate the same Plan/cutoff must observe that instant too; otherwise
        # a future-dated @2 Plan is rejected by the database wall clock. Market
        # is included because target-opening policy resolves its calendar there.
        clock_owners = tuple(
            cast(_TestClockOwner, owner)
            for owner in (
                plans,
                plans.planning,
                plans.execution_policies,
                getattr(approvals, "calendars", None),
                getattr(plans, "states", None),
            )
            if owner is not None and callable(getattr(owner, "_now", None))
        )
        return Owned(engine, waits, approvals, runtime, clock_owners)
    except BaseException:
        engine.dispose()
        raise


def _admit(owned: Owned, wait_id: str, payload: dict[str, Any], now: datetime) -> str:
    def callback(adapter: ApprovalStore, command: dict[str, Any]) -> str:
        store = PostgresRuntime(
            owned.engine,
            "TEST",
            definitions=frozenset({DEFINITION}),
            fixed_test_time=True,
            capabilities={OPERATION: adapter},
        )
        return store.admit_operation(
            "approval-wait:" + wait_id,
            DEFINITION,
            OPERATION,
            command,
            ExecutionPolicy(
                payload["max_attempts"],
                payload["elapsed_seconds"],
                payload["lease_seconds"],
                payload["backoff_seconds"],
            ),
            now,
        )

    waits = owned.waits
    original = waits.authority.__dict__.get("_now")
    waits.authority.__dict__["_now"] = lambda _connection: now
    try:
        result = waits.dispose(
            {
                "wait_id": wait_id,
                "disposition": payload["disposition"],
            },
            callback,
        )
        return cast(str, result["workflow_run_id"])
    finally:
        if original is None:
            waits.authority.__dict__.pop("_now", None)
        else:
            waits.authority.__dict__["_now"] = original


def _resume(owned: Owned, payload: dict[str, Any], now: datetime, fault: str) -> dict[str, Any]:
    run_id = payload["run_id"]
    if fault == "BEFORE_PUBLICATION":
        fired = False

        def before(_c: Any, _cursor: Any, statement: str, *_args: Any) -> None:
            nonlocal fired
            if fired or "INSERT INTO approval.decisions " not in statement:
                return
            fired = True
            os._exit(17)

        event.listen(owned.engine, "before_cursor_execute", before)
        try:
            claim = owned.runtime.claim(run_id, now)
            if claim is not None:
                owned.runtime.publish(claim, now)
        finally:
            event.remove(owned.engine, "before_cursor_execute", before)
        raise WorkerError("Pre-publication fault point was not reached")
    if fault == "AFTER_PUBLICATION":
        owned.runtime.recover(now)
        claim = owned.runtime.claim(run_id, now)
        if claim is None:
            raise WorkerError("No claim available for committed publication")
        published = owned.runtime.publish(claim, now)
        return {
            "run_id": run_id,
            "published": published,
            "attempt_id": claim.attempt_id,
            "completed": False,
        }
    Runtime(owned.runtime).tick(run_id, now, Event())
    return owned.runtime.status(run_id)


def _execute_unclocked(owned: Owned, packet: dict[str, Any], now: datetime) -> dict[str, Any]:
    operation = packet["operation"]
    payload = packet["payload"]
    fault = packet["fault"]
    if operation == "SUBMIT":
        result = owned.waits.submit(payload)
    elif operation == "STATUS":
        result = owned.waits.status(payload["wait_id"])
    elif operation == "CANCEL":
        result = owned.waits.cancel(payload)
        if fault == "HOLD_AFTER_CLOSE":
            _hold_after_close(packet)
    elif operation == "DISPOSE":
        _admit(owned, payload["wait_id"], payload, now)
        if fault == "AFTER_ADMISSION":
            return {"wait_id": payload["wait_id"], "admission": "COMMITTED"}
        if fault == "HOLD_AFTER_CLOSE":
            _hold_after_close(packet)
        result = owned.waits.status(payload["wait_id"])
    else:
        return _resume(owned, payload, now, fault)
    if fault == "AFTER_ADMISSION" and operation == "SUBMIT":
        return {"wait_id": result["wait_id"], "submission": "COMMITTED"}
    if fault == "HOLD_AFTER_CLOSE" and operation not in {"DISPOSE", "CANCEL"}:
        raise WorkerError("Fault is invalid for this operation")
    if fault not in {"NONE", "HOLD_AFTER_CLOSE"}:
        raise WorkerError("Fault is invalid for this operation")
    return result


def _execute(owned: Owned, packet: dict[str, Any], now: datetime) -> dict[str, Any]:
    # Every operation, including original publication and recovery, uses the
    # packet's explicit TEST instant. Production clock semantics stay untouched.
    owners: tuple[_TestClockOwner, ...] = (owned.waits.authority, *owned.clocks)
    originals = tuple(owner.__dict__.get("_now") for owner in owners)
    for owner in owners:
        owner.__dict__["_now"] = lambda _connection: now
    try:
        return _execute_unclocked(owned, packet, now)
    finally:
        for owner, original in zip(owners, originals, strict=True):
            if original is None:
                owner.__dict__.pop("_now", None)
            else:
                owner.__dict__["_now"] = original


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="t17a_wait_worker")
    parser.add_argument("--packet", required=True)
    namespace = parser.parse_args(argv)
    owned: Owned | None = None
    packet: dict[str, Any] | None = None
    try:
        root = _root()
        packet = _packet(Path(namespace.packet), root)
        now = (
            SystemClock().now() if packet["now"] is None else datetime.fromisoformat(packet["now"])
        )
        owned = compose()
        result = _execute(owned, packet, now)
        receipt = {
            "pid": os.getpid(),
            "operation": packet["operation"],
            "fault": packet["fault"],
            "result": result,
        }
        _write(Path(packet["result_path"]), receipt)
        print(json.dumps(receipt, sort_keys=True, default=str))
        if packet["fault"] in {"AFTER_ADMISSION", "AFTER_PUBLICATION"}:
            sys.stdout.flush()
            os._exit(17)
        return 0
    except BaseException as exc:
        detail = f"{type(exc).__name__}: {exc}"[:1000]
        secrets = EnvironmentSecrets()
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "T17A_WORKER_FAILED",
                    "failure": redactor.redact(detail),
                }
            )
        )
        return 1
    finally:
        if owned is not None:
            try:
                owned.engine.dispose()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
