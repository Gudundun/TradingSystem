"""T17-C closed packet driver for bounded Fill delivery over a real TEST database.

Each invocation composes the production Execution Fill source, the Portfolio
accounting Owner and the Platform delivery store. The packet only selects one
bounded operation/mode pair; it never supplies SQL, table names, module names,
commands, budgets or arbitrary Python. Crash modes persist a receipt (flush +
fsync) and call ``os._exit(17)`` so no exception handler or rollback can hide
the uncommitted boundary.

Packet v1 fields: ``schema_version, operation, mode, event_id, delivery_id,
now, receipt_path``. ``operation`` is one of INTAKE/ADVANCE/STATUS/MANUAL_BOOK;
``mode`` is one of NORMAL/BEFORE_INTAKE/AFTER_INTAKE/PRECOMMIT/COMMITTED/ACK.
``delivery_id`` denotes the technical delivery for ADVANCE/STATUS and the
explicitly different manual AccountingCommand identity for MANUAL_BOOK.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Any, NoReturn, cast
from uuid import UUID

from sqlalchemy import Connection, Engine, event, text

from tests.t17_process_support import apply_test_clock, stable_digest, write_receipt
from tests.t17a_support import SOURCE_ROOT
from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.portfolio.accounting_contracts import DEFINITION as ACCOUNTING_DEFINITION
from trading_system.portfolio.accounting_contracts import OPERATION as ACCOUNTING_OPERATION
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.thesis_cli import build_plan_store
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.fill_delivery.infrastructure import FillDeliveryStore
from trading_system.workflow.infrastructure import PostgresRuntime

SCHEMA_VERSION = 1
MAX_PACKET_BYTES = 64 * 1024
PACKET_KEYS = frozenset(
    {"schema_version", "operation", "mode", "event_id", "delivery_id", "now", "receipt_path"}
)
OPERATIONS = frozenset({"INTAKE", "ADVANCE", "STATUS", "MANUAL_BOOK"})
MODES = frozenset({"NORMAL", "BEFORE_INTAKE", "AFTER_INTAKE", "PRECOMMIT", "COMMITTED", "ACK"})
APPLICABILITY = frozenset(
    {
        ("INTAKE", "NORMAL"),
        ("INTAKE", "BEFORE_INTAKE"),
        ("INTAKE", "AFTER_INTAKE"),
        ("ADVANCE", "NORMAL"),
        ("ADVANCE", "PRECOMMIT"),
        ("ADVANCE", "COMMITTED"),
        ("ADVANCE", "ACK"),
        ("STATUS", "NORMAL"),
        ("MANUAL_BOOK", "NORMAL"),
        ("MANUAL_BOOK", "COMMITTED"),
    }
)
POLICY = ExecutionPolicy(3, 600.0, 30.0, 0.0)

# (table, deterministic ordering columns). Names and ORDER BY columns come from
# migrations only; the packet cannot extend, rename or order this list.
TABLE_WHITELIST: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("platform.fill_deliveries", ("id",)),
    ("platform.fill_delivery_acks", ("delivery_id",)),
    ("workflow.runs", ("id",)),
    ("workflow.requests", ("run_id", "step")),
    ("workflow.attempts", ("request_id", "ordinal")),
    ("execution.fill_results", ("id",)),
    ("execution.fills", ("id",)),
    ("execution.fill_outbox", ("id",)),
    ("portfolio.ledger", ("id",)),
    ("portfolio.accounting_runs", ("id",)),
    ("portfolio.accounting_events", ("run_id", "sequence")),
    ("portfolio.accounting_receipts", ("fill_id",)),
    ("portfolio.accounting_states", ("run_id", "version")),
    ("portfolio.accounting_heads", ("run_id",)),
    ("portfolio.accounting_publications", ("id",)),
    ("portfolio.accounting_outbox", ("id",)),
)

OUTBOX_INSERT = "insert into portfolio.accounting_outbox "


class WorkerError(RuntimeError):
    """The packet or invocation is outside the frozen T17-C contract."""


@dataclass(frozen=True)
class Packet:
    schema_version: int
    operation: str
    mode: str
    event_id: str | None
    delivery_id: str | None
    now: datetime
    receipt_path: Path


@dataclass(frozen=True)
class Composition:
    engine: Engine
    delivery: FillDeliveryStore
    fills: FillStore
    accounting: AccountingStore
    clocks: tuple[Any, ...]


# --------------------------------------------------------------------------- paths


def _root() -> Path:
    raw = os.environ.get("RUNNER_TEMP")
    if raw is None or not raw.strip():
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


def _resolve_existing(raw: str, root: Path) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        raise WorkerError("Packet path must be absolute")
    if path.is_symlink():
        raise WorkerError("Packet path cannot be a link")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise WorkerError("Packet path must exist") from exc
    if not _inside(resolved, root) or not resolved.is_file():
        raise WorkerError("Packet must be a regular file below RUNNER_TEMP")
    return resolved


def _receipt_path(raw: Any, root: Path) -> Path:
    if not isinstance(raw, str):
        raise WorkerError("receipt_path must be a string")
    path = Path(raw)
    if not path.is_absolute():
        raise WorkerError("receipt_path must be absolute")
    if path.is_symlink() or path.exists():
        raise WorkerError("receipt_path must be a new path")
    parent = path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise WorkerError("receipt_path parent must be a real directory")
    try:
        resolved_parent = parent.resolve(strict=True)
    except OSError as exc:
        raise WorkerError("receipt_path parent cannot be resolved") from exc
    if not _inside(resolved_parent, root):
        raise WorkerError("receipt_path must remain below RUNNER_TEMP")
    if resolved_parent == SOURCE_ROOT or SOURCE_ROOT in resolved_parent.parents:
        raise WorkerError("receipt_path cannot live inside the source checkout")
    return resolved_parent / path.name


def _uuid_or_none(value: Any, label: str) -> str | None:
    if value is None:
        return None
    try:
        canonical = str(UUID(value))
    except (TypeError, ValueError) as exc:
        raise WorkerError(f"{label} must be a canonical UUID") from exc
    if not isinstance(value, str) or canonical != value:
        raise WorkerError(f"{label} must be a canonical UUID")
    return value


def _packet_time(raw: Any) -> datetime:
    if not isinstance(raw, str):
        raise WorkerError("now must be an ISO timestamp string")
    try:
        instant = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise WorkerError("now must be ISO-8601") from exc
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise WorkerError("now must be timezone-aware (TEST clock)")
    return instant


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise WorkerError("Packet contains duplicate keys")
        result[key] = value
    return result


def load_packet(path: str, *, runner_temp: Path) -> Packet:
    """Read one absolute JSON packet and enforce the exact v1 field set."""
    if SOURCE_ROOT == runner_temp or SOURCE_ROOT in runner_temp.parents:
        raise WorkerError("RUNNER_TEMP cannot live inside the source checkout")
    resolved = _resolve_existing(path, runner_temp)
    if resolved.stat().st_size > MAX_PACKET_BYTES:
        raise WorkerError("Packet too large")
    try:
        document: Any = json.loads(
            resolved.read_bytes().decode("utf-8"), object_pairs_hook=_unique_object
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkerError("Packet must be UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise WorkerError("Packet must be a JSON object")
    packet = cast(dict[str, Any], document)
    if set(packet) != PACKET_KEYS:
        raise WorkerError("Packet fields do not match the worker contract")
    schema_version = packet["schema_version"]
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        raise WorkerError("Packet schema_version must be 1")
    operation, mode = packet["operation"], packet["mode"]
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise WorkerError("Unsupported operation")
    if not isinstance(mode, str) or mode not in MODES:
        raise WorkerError("Unsupported mode")
    if (operation, mode) not in APPLICABILITY:
        raise WorkerError("Operation does not support that mode")
    event_id = _uuid_or_none(packet["event_id"], "event_id")
    delivery_id = _uuid_or_none(packet["delivery_id"], "delivery_id")
    if operation == "INTAKE" and (event_id is None or delivery_id is not None):
        raise WorkerError("INTAKE requires event_id only")
    if operation in {"ADVANCE", "STATUS"} and (delivery_id is None or event_id is not None):
        raise WorkerError("ADVANCE/STATUS require delivery_id only")
    if operation == "MANUAL_BOOK" and (event_id is None or delivery_id is None):
        raise WorkerError("MANUAL_BOOK requires event_id and manual delivery_id")
    return Packet(
        SCHEMA_VERSION,
        operation,
        mode,
        event_id,
        delivery_id,
        _packet_time(packet["now"]),
        _receipt_path(packet["receipt_path"], runner_temp),
    )


# --------------------------------------------------------------------------- composition


def compose() -> Composition:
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
        market = MarketCapability(cas, "TEST")
        plans = build_plan_store(engine, cas, clock, logger, redactor)
        approvals = ApprovalStore(
            engine,
            cas,
            "TEST",
            plans,
            ApprovalPolicyStore(engine, cas, "TEST", redactor),
            redactor,
            calendars=market,
        )
        fills = FillStore(
            engine,
            "TEST",
            approvals,
            OpeningStore(engine, cas, "TEST"),
            ExecutionPolicyStore(engine, cas, "TEST", redactor),
            redactor,
        )
        accounting = AccountingStore(
            engine, "TEST", fills, market, redactor, PortfolioStore(engine, "TEST"), plans
        )
        runtime = PostgresRuntime(
            engine,
            "TEST",
            definitions=frozenset({ACCOUNTING_DEFINITION}),
            fixed_test_time=True,
            capabilities={ACCOUNTING_OPERATION: accounting},
        )
        delivery = FillDeliveryStore(engine, "TEST", fills, accounting, runtime)
        owners: tuple[Any, ...] = (
            approvals,
            fills,
            accounting,
            market,
            plans,
            plans.planning,
            plans.markets,
            plans.states,
            plans.execution_policies,
            getattr(approvals, "calendars", None),
        )
        clocks = tuple(
            owner
            for owner in owners
            if owner is not None and callable(getattr(owner, "_now", None))
        )
        return Composition(engine, delivery, fills, accounting, clocks)
    except BaseException:
        engine.dispose()
        raise


# --------------------------------------------------------------------------- evidence


def _tables(connection: Connection) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for table, order in TABLE_WHITELIST:
        statement = text(f"SELECT * FROM {table} ORDER BY {', '.join(order)}")
        rows = [
            {str(key): value for key, value in row.items()}
            for row in connection.execute(statement).mappings().all()
        ]
        result[table] = {"count": len(rows), "sha256": stable_digest(rows)}
    return result


def _committed(engine: Engine) -> dict[str, Any]:
    with engine.connect() as connection:
        return _tables(connection)


def _receipt(
    packet: Packet,
    *,
    boundary: str,
    tables: Mapping[str, Any],
    visibility: str,
    result: Mapping[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "receipt_version": 1,
        "schema_version": packet.schema_version,
        "pid": os.getpid(),
        "operation": packet.operation,
        "mode": packet.mode,
        "event_id": packet.event_id,
        "delivery_id": packet.delivery_id,
        "requested_now": packet.now.isoformat(),
        "boundary": boundary,
        "visibility": visibility,
        "tables": dict(tables),
        "result": None if result is None else dict(result),
        **extra,
    }


def _hard_exit(packet: Packet, **kwargs: Any) -> NoReturn:
    value = _receipt(packet, **kwargs)
    write_receipt(packet.receipt_path, value)
    print(json.dumps(value, sort_keys=True, default=str))
    sys.stdout.flush()
    os._exit(17)


# --------------------------------------------------------------------------- driver


def _intake(owned: Composition, packet: Packet) -> dict[str, Any]:
    assert packet.event_id is not None
    if packet.mode == "BEFORE_INTAKE":
        _hard_exit(
            packet,
            boundary="before_intake",
            tables=_committed(owned.engine),
            visibility="COMMITTED_READ",
        )
    delivery_id = owned.delivery.intake(packet.event_id, POLICY, packet.now)
    status = owned.delivery.status(delivery_id)
    if packet.mode == "AFTER_INTAKE":
        _hard_exit(
            packet,
            boundary="intake_committed",
            tables=_committed(owned.engine),
            visibility="COMMITTED_READ",
            result={"delivery_id": delivery_id, "status": status},
        )
    return {"delivery_id": delivery_id, "status": status}


def _is_outbox_insert(statement: object) -> bool:
    if not isinstance(statement, str):
        return False
    return " ".join(statement.lower().split()).startswith(OUTBOX_INSERT)


def _precommit(owned: Composition, packet: Packet, delivery_id: str) -> NoReturn:
    fired = False

    def handler(
        connection: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        nonlocal fired
        if fired or not _is_outbox_insert(statement):
            return
        fired = True
        _hard_exit(
            packet,
            boundary="outbox_insert_after_execute",
            tables=_tables(connection),
            visibility="IN_TRANSACTION",
            boundary_reached=True,
        )

    event.listen(owned.engine, "after_cursor_execute", handler)
    try:
        status = owned.delivery.advance(delivery_id, packet.now)
    finally:
        event.remove(owned.engine, "after_cursor_execute", handler)
    _hard_exit(
        packet,
        boundary="outbox_insert_after_execute",
        tables=_committed(owned.engine),
        visibility="COMMITTED_READ",
        boundary_reached=False,
        result={"status": status},
    )


def _committed_crash(owned: Composition, packet: Packet, delivery_id: str) -> NoReturn:
    status = owned.delivery.status(delivery_id)
    if status["state"] == "ACKED":
        raise WorkerError("COMMITTED requires a still pending delivery")
    value: dict[str, Any] = status["binding"]
    runtime = owned.delivery.runtime
    run = runtime.admit_operation(
        value["intake_key"],
        ACCOUNTING_DEFINITION,
        ACCOUNTING_OPERATION,
        value["command"],
        ExecutionPolicy(**value["policy"]),
        packet.now,
    )
    claim = runtime.claim(run, packet.now)
    if claim is None:
        raise WorkerError("No claim available for committed publication")
    published = runtime.publish(claim, packet.now)
    _hard_exit(
        packet,
        boundary="publish_returned",
        tables=_committed(owned.engine),
        visibility="COMMITTED_READ",
        published=True,
        published_ref=published,
        result={
            "workflow_run_id": run,
            "request_id": claim.request_id,
            "attempt_id": claim.attempt_id,
            "completion_id": claim.completion_id,
            "delivery_status": status["state"],
        },
    )


def _advance(owned: Composition, packet: Packet) -> dict[str, Any]:
    assert packet.delivery_id is not None
    if packet.mode == "PRECOMMIT":
        _precommit(owned, packet, packet.delivery_id)
    if packet.mode == "COMMITTED":
        _committed_crash(owned, packet, packet.delivery_id)
    status = owned.delivery.advance(packet.delivery_id, packet.now)
    if packet.mode == "ACK":
        _hard_exit(
            packet,
            boundary="ack_returned",
            tables=_committed(owned.engine),
            visibility="COMMITTED_READ",
            result={"status": status},
        )
    return {"status": status}


def _manual(owned: Composition, packet: Packet) -> dict[str, Any]:
    assert packet.event_id is not None and packet.delivery_id is not None
    with owned.engine.begin() as connection:
        source = owned.fills.read_event(connection, packet.event_id)
        command = owned.accounting.delivery_command(
            connection, source["execution_ref"], packet.delivery_id
        )
    runtime = owned.delivery.runtime
    run = runtime.admit_operation(
        "manual-book:" + packet.delivery_id,
        ACCOUNTING_DEFINITION,
        ACCOUNTING_OPERATION,
        command,
        POLICY,
        packet.now,
    )
    if packet.mode == "COMMITTED":
        claim = runtime.claim(run, packet.now)
        if claim is None:
            raise WorkerError("No claim available for committed manual publication")
        published = runtime.publish(claim, packet.now)
        _hard_exit(
            packet,
            boundary="publish_returned",
            tables=_committed(owned.engine),
            visibility="COMMITTED_READ",
            published=True,
            published_ref=published,
            result={
                "workflow_run_id": run,
                "manual_command_id": packet.delivery_id,
                "request_id": claim.request_id,
                "attempt_id": claim.attempt_id,
                "completion_id": claim.completion_id,
            },
        )
    Runtime(runtime).tick(run, packet.now, Event())
    with owned.engine.begin() as connection:
        receipt = owned.accounting.reconcile_fill(connection, command)
    return {
        "workflow_run_id": run,
        "workflow": runtime.status(run),
        "manual_command_id": packet.delivery_id,
        "command": command,
        "receipt": receipt,
    }


def execute(owned: Composition, packet: Packet) -> dict[str, Any]:
    # The packet owns one explicit TEST instant for every participating Owner,
    # including formal accounting admission/publication and historical reads.
    apply_test_clock(owned.clocks, packet.now)
    if packet.operation == "INTAKE":
        return _intake(owned, packet)
    if packet.operation == "STATUS":
        assert packet.delivery_id is not None
        if packet.mode != "NORMAL":
            raise WorkerError("STATUS supports NORMAL only")
        return {"status": owned.delivery.status(packet.delivery_id)}
    if packet.operation == "ADVANCE":
        return _advance(owned, packet)
    if packet.operation == "MANUAL_BOOK":
        return _manual(owned, packet)
    raise WorkerError("Unsupported operation")


def _failure(category: str, error_type: str) -> int:
    print(json.dumps({"ok": False, "failure_category": category, "error_type": error_type}))
    return 2 if category == "T17C_PACKET_INVALID" else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="t17c_delivery_worker")
    parser.add_argument("--packet", required=True)
    namespace = parser.parse_args(argv)
    try:
        packet = load_packet(namespace.packet, runner_temp=_root())
    except WorkerError as exc:
        return _failure("T17C_PACKET_INVALID", type(exc).__name__)
    except BaseException as exc:
        return _failure("T17C_PACKET_INVALID", type(exc).__name__)
    try:
        owned = compose()
    except BaseException as exc:
        return _failure("T17C_COMPOSITION_FAILED", type(exc).__name__)
    try:
        result = execute(owned, packet)
        value = _receipt(
            packet,
            boundary="completed",
            tables=_committed(owned.engine),
            visibility="COMMITTED_READ",
            result=result,
        )
        write_receipt(packet.receipt_path, value)
        print(json.dumps(value, sort_keys=True, default=str))
        return 0
    except BaseException as exc:
        # Never print raw driver text, SQL or credentials: only the safe type.
        return _failure("T17C_WORKER_FAILED", type(exc).__name__)
    finally:
        try:
            owned.engine.dispose()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
