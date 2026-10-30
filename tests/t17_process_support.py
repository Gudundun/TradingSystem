"""T17 local process/snapshot packet contract v1 (TEST-only, no production writes).

This module is the only place that turns an explicit crash packet into a real
Owner composition. It never receives SQL, module names or commands from the
packet: the operation selects one of three frozen formal capabilities, and the
mode selects a bounded driver branch. Hard exits use ``os._exit(17)`` in the
worker rather than exceptions, so no rollback can mask an uncommitted boundary.

The snapshot is a static, schema-qualified table whitelist. Full-table row
counts and stable content hashes are intentional: a crash test runs against an
isolated single-writer TEST database, where the whole table is the evidence.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol, cast
from uuid import UUID

from sqlalchemy import Connection, Engine, event, text

from trading_system.workflow.contracts import Claim

SCHEMA_VERSION = 1
MAX_PACKET_BYTES = 64 * 1024
SOURCE_ROOT = Path(__file__).resolve().parents[1]

APPROVAL_DEFINITION = "approval.decide@1"
APPROVAL_OPERATION = "approval.decide"
FILL_DEFINITION = "execution.target-opening-fill@1"
FILL_OPERATION = "execution.target-opening-fill"
ACCOUNTING_DEFINITION = "portfolio.accounting@1"
ACCOUNTING_OPERATION = "portfolio.accounting"

PACKET_KEYS = frozenset({"schema_version", "operation", "mode", "run_id", "now", "receipt_path"})
MODES = frozenset({"CLAIM", "PRECOMMIT", "COMMITTED", "RESUME", "SNAPSHOT"})
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")


@dataclass(frozen=True)
class OperationSpec:
    definition: str
    runtime_operation: str
    outbox_table: str


OPERATIONS: dict[str, OperationSpec] = {
    "APPROVAL": OperationSpec(APPROVAL_DEFINITION, APPROVAL_OPERATION, "approval.outbox"),
    "FILL": OperationSpec(FILL_DEFINITION, FILL_OPERATION, "execution.fill_outbox"),
    "ACCOUNTING": OperationSpec(
        ACCOUNTING_DEFINITION, ACCOUNTING_OPERATION, "portfolio.accounting_outbox"
    ),
}

# (table, deterministic ordering columns). Names and ORDER BY columns come from
# migrations only; the packet cannot extend, rename or order this list.
TABLE_WHITELIST: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("workflow.runs", ("id",)),
    ("workflow.requests", ("run_id", "step")),
    ("workflow.attempts", ("request_id", "ordinal")),
    ("approval.decisions", ("id",)),
    ("approval.envelopes", ("id",)),
    ("approval.publications", ("id",)),
    ("approval.outbox", ("id",)),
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


class PacketError(ValueError):
    """The packet, receipt path or run identity is outside the frozen contract."""


class ReceiptError(ValueError):
    """The receipt could not be written without weakening evidence protection."""


@dataclass(frozen=True)
class Packet:
    schema_version: int
    operation: str
    mode: str
    run_id: str
    now: datetime
    receipt_path: Path


class StatusReader(Protocol):
    def status(self, run_id: str) -> dict[str, Any]: ...


class RuntimeStore(StatusReader, Protocol):
    def claim(self, run_id: str, now: datetime) -> Claim | None: ...
    def publish(self, claim: Claim, now: datetime) -> str: ...
    def complete(self, claim: Claim, now: datetime) -> None: ...
    def recover(self, now: datetime) -> list[str]: ...


@dataclass(frozen=True)
class Composition:
    engine: Engine
    runtime: RuntimeStore
    capability: Any
    now: datetime


SnapshotFn = Callable[..., dict[str, Any]]


# --------------------------------------------------------------------------- paths


def runner_temp_root(environ: Mapping[str, str]) -> Path:
    """Resolve RUNNER_TEMP explicitly; it must exist and cannot be a link."""
    raw = environ.get("RUNNER_TEMP")
    if raw is None or not raw.strip():
        raise PacketError("RUNNER_TEMP is required")
    root = Path(raw)
    if not root.is_absolute():
        raise PacketError("RUNNER_TEMP must be absolute")
    if root.is_symlink() or root.is_junction():
        raise PacketError("RUNNER_TEMP cannot be a link")
    try:
        resolved = root.resolve(strict=True)
    except OSError as exc:
        raise PacketError("RUNNER_TEMP must exist") from exc
    if not resolved.is_dir():
        raise PacketError("RUNNER_TEMP must be a directory")
    return resolved


def _ensure_inside(path: Path, root: Path, source_root: Path, label: str) -> None:
    if not (path == root or root in path.parents):
        raise PacketError(f"{label} is outside RUNNER_TEMP")
    if path == source_root or source_root in path.parents:
        raise PacketError(f"{label} is inside the source checkout")


def _absolute(path: Path, label: str) -> None:
    if not path.is_absolute():
        raise PacketError(f"{label} must be absolute")


def _resolve_existing(raw: str, label: str) -> Path:
    path = Path(raw)
    _absolute(path, label)
    if path.is_symlink():
        raise PacketError(f"{label} cannot be a link")
    try:
        return path.resolve(strict=True)
    except OSError as exc:
        raise PacketError(f"{label} must exist") from exc


def _resolve_receipt(raw: str, label: str) -> Path:
    path = Path(raw)
    _absolute(path, label)
    if path.is_symlink() or path.exists():
        raise PacketError(f"{label} must be a new path")
    parent = path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise PacketError(f"{label} parent must be a real directory")
    try:
        resolved_parent = parent.resolve(strict=True)
    except OSError as exc:
        raise PacketError(f"{label} parent cannot be resolved") from exc
    return resolved_parent / path.name


# --------------------------------------------------------------------------- packet


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PacketError("Packet contains duplicate keys")
        result[key] = value
    return result


def load_packet(packet_path: str, *, runner_temp: Path, source_root: Path = SOURCE_ROOT) -> Packet:
    """Read one absolute JSON packet and enforce the exact v1 field set."""
    if source_root == runner_temp or source_root in runner_temp.parents:
        raise PacketError("RUNNER_TEMP cannot live inside the source checkout")
    resolved = _resolve_existing(packet_path, "packet path")
    _ensure_inside(resolved, runner_temp, source_root, "packet path")
    if not resolved.is_file():
        raise PacketError("packet path must be a regular file")
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise PacketError("packet path cannot be read") from exc
    if len(raw) > MAX_PACKET_BYTES:
        raise PacketError("packet is too large")
    try:
        document: Any = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PacketError("packet must be UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise PacketError("packet must be a JSON object")
    packet = cast(dict[str, Any], document)
    if set(packet) != PACKET_KEYS:
        raise PacketError("packet fields are not exactly the v1 contract")
    schema_version = packet["schema_version"]
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        raise PacketError("packet schema_version must be 1")
    operation = packet["operation"]
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise PacketError("packet operation must be APPROVAL, FILL or ACCOUNTING")
    mode = packet["mode"]
    if not isinstance(mode, str) or mode not in MODES:
        raise PacketError("packet mode is not a v1 mode")
    run_id = packet["run_id"]
    if not isinstance(run_id, str) or RUN_ID_PATTERN.fullmatch(run_id) is None:
        raise PacketError("packet run_id is not an exact workflow identity")
    now = _packet_time(packet["now"])
    receipt_raw = packet["receipt_path"]
    if not isinstance(receipt_raw, str):
        raise PacketError("packet receipt_path must be a string")
    receipt_path = _resolve_receipt(receipt_raw, "receipt path")
    _ensure_inside(receipt_path, runner_temp, source_root, "receipt path")
    return Packet(SCHEMA_VERSION, operation, mode, run_id, now, receipt_path)


def _packet_time(raw: Any) -> datetime:
    if not isinstance(raw, str):
        raise PacketError("packet now must be an ISO timestamp string")
    try:
        instant = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise PacketError("packet now must be ISO-8601") from exc
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise PacketError("packet now must be timezone-aware (TEST clock)")
    return instant


# --------------------------------------------------------------------------- receipt


def build_receipt(
    packet: Packet,
    *,
    status: dict[str, Any],
    snapshot: dict[str, Any],
    **extra: Any,
) -> dict[str, Any]:
    return {
        "receipt_version": 1,
        "schema_version": packet.schema_version,
        "pid": os.getpid(),
        "mode": packet.mode,
        "operation": packet.operation,
        "run_id": packet.run_id,
        "requested_now": packet.now.isoformat(),
        "status": status,
        "workflow_state": status.get("state"),
        "snapshot": snapshot,
        **extra,
    }


def write_receipt(path: Path, payload: Mapping[str, Any]) -> None:
    """Write once with flush+fsync; never overwrite or follow a receipt link."""
    if path.is_symlink() or path.exists():
        raise ReceiptError("Receipt path already exists or is a link")
    parent = path.parent
    if not parent.is_dir():
        raise ReceiptError("Receipt parent must exist")
    data = json.dumps(
        _jsonable(payload),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    descriptor, temporary_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------------- snapshot


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return base64.b64encode(bytes(value)).decode("ascii")
    return value


def stable_digest(rows: Sequence[Mapping[str, Any]]) -> str:
    """Deterministic SHA-256 over mapping content (key order and types are stable)."""
    canonical = json.dumps(
        [_jsonable(row) for row in rows],
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def workflow_status(connection: Connection, run_id: str) -> dict[str, Any]:
    run = (
        connection.execute(text("SELECT * FROM workflow.runs WHERE id=:id"), {"id": run_id})
        .mappings()
        .one()
    )
    requests = (
        connection.execute(
            text(
                """SELECT id,step,state,attempts,completion_id,result_ref,retry_at
                FROM workflow.requests WHERE run_id=:id ORDER BY step"""
            ),
            {"id": run_id},
        )
        .mappings()
        .all()
    )
    return {
        "run_id": run_id,
        "state": run["state"],
        "definition": run["definition"],
        "blocked_reason": run["blocked_reason"],
        "requests": [{str(k): v for k, v in request.items()} for request in requests],
    }


def _tables(connection: Connection) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for table, order in TABLE_WHITELIST:
        statement = text(f"SELECT * FROM {table} ORDER BY {', '.join(order)}")
        rows = [
            {str(key): value for key, value in row.items()}
            for row in connection.execute(statement).mappings().all()
        ]
        result[table] = {"count": len(rows), "sha256": stable_digest(rows)}
    return result


def snapshot(
    engine: Engine,
    runtime: StatusReader,
    run_id: str,
    *,
    connection: Connection | None = None,
) -> dict[str, Any]:
    """Workflow status plus static whitelist table counts and content hashes.

    ``connection`` is the live publish transaction for PRECOMMIT (in-transaction
    visibility). Without it the snapshot is a fresh committed read.
    """
    if connection is not None:
        return {
            "run_id": run_id,
            "visibility": "IN_TRANSACTION",
            "status": workflow_status(connection, run_id),
            "tables": _tables(connection),
        }
    status_value = runtime.status(run_id)
    with engine.connect() as fresh:
        tables = _tables(fresh)
    return {
        "run_id": run_id,
        "visibility": "COMMITTED_READ",
        "status": status_value,
        "tables": tables,
    }


# --------------------------------------------------------------------------- composition


def apply_test_clock(stores: Sequence[Any], now: datetime) -> None:
    """Replace the instance ``_now`` of selected owners with the explicit TEST clock.

    Only test modules may do this; production clock semantics stay untouched.
    The stores call ``self._now(connection)``, so a one-argument instance
    attribute shadows the bound method exactly.
    """

    def fixed(_connection: Connection, instant: datetime = now) -> datetime:
        return instant

    for store in stores:
        store._now = fixed


def compose(packet: Packet) -> Composition:
    """Build one formal Owner capability through the existing composition roots."""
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
    from trading_system.portfolio.infrastructure import PortfolioStore
    from trading_system.portfolio.ledger.infrastructure import AccountingStore
    from trading_system.thesis_cli import build_plan_store
    from trading_system.workflow.infrastructure import PostgresRuntime

    settings = load_settings()
    if settings.environment.value != "TEST":
        raise PacketError("Explicit TEST environment required")
    clock = SystemClock()
    secrets = EnvironmentSecrets()
    redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
    logger = StructuredLogger(sys.stderr, clock, redactor)
    engine = open_engine(settings, secrets)
    with engine.connect() as connection:
        verify_database(connection, settings)
    cas = LocalCAS(settings.storage_path / "objects")
    spec = OPERATIONS[packet.operation]
    if packet.mode == "SNAPSHOT":
        runtime = PostgresRuntime(
            engine, "TEST", definitions=frozenset({spec.definition}), fixed_test_time=True
        )
        return Composition(engine, runtime, None, packet.now)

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
    by_operation: dict[str, Any] = {
        "APPROVAL": approvals,
        "FILL": fills,
        "ACCOUNTING": accounting,
    }
    capability: Any = by_operation[packet.operation]
    # Parent nonzero chain explicitly advances its market/Plan clocks too.
    # Reconstruct that same TEST instant when reading future synthetic calendars.
    apply_test_clock(
        (approvals, fills, accounting, market, plans.markets, plans, plans.planning), packet.now
    )
    runtime = PostgresRuntime(
        engine,
        "TEST",
        definitions=frozenset({spec.definition}),
        fixed_test_time=True,
        capabilities={spec.runtime_operation: capability},
    )
    return Composition(engine, runtime, capability, packet.now)


# --------------------------------------------------------------------------- driver


def _claim_receipt(claim: Claim | None) -> dict[str, Any] | None:
    if claim is None:
        return None
    return {
        "run_id": claim.run_id,
        "request_id": claim.request_id,
        "attempt_id": claim.attempt_id,
        "completion_id": claim.completion_id,
        "operation": claim.operation,
        "lease_until": claim.lease_until.isoformat(),
    }


def _is_outbox_insert(statement: object, table: str) -> bool:
    if not isinstance(statement, str):
        return False
    normalized = " ".join(statement.lower().split())
    return normalized.startswith(f"insert into {table} ")


def run_mode(
    packet: Packet,
    deps: Composition,
    *,
    exit_fn: Callable[[int], Any] = os._exit,
    receipt_writer: Callable[[Path, Mapping[str, Any]], None] = write_receipt,
    snapshot_fn: SnapshotFn = snapshot,
    listen: Callable[..., Any] = event.listen,
    remove: Callable[..., Any] = event.remove,
) -> int:
    """Execute exactly one bounded mode; crash modes never return normally."""
    spec = OPERATIONS[packet.operation]
    status = deps.runtime.status(packet.run_id)
    if status.get("definition") != spec.definition:
        raise PacketError("Run definition does not match the formal operation")
    if packet.mode != "SNAPSHOT" and deps.capability is None:
        raise PacketError("Selected operation requires a formal capability")

    if packet.mode == "SNAPSHOT":
        evidence = snapshot_fn(deps.engine, deps.runtime, packet.run_id)
        receipt_writer(
            packet.receipt_path,
            build_receipt(packet, status=status, snapshot=evidence, read_only=True),
        )
        return 0

    if packet.mode == "CLAIM":
        claim = deps.runtime.claim(packet.run_id, packet.now)
        status = deps.runtime.status(packet.run_id)
        evidence = snapshot_fn(deps.engine, deps.runtime, packet.run_id)
        receipt_writer(
            packet.receipt_path,
            build_receipt(
                packet,
                status=status,
                snapshot=evidence,
                claim=_claim_receipt(claim),
                boundary="claim_persisted",
            ),
        )
        exit_fn(17)
        return 17

    if packet.mode == "COMMITTED":
        claim = deps.runtime.claim(packet.run_id, packet.now)
        if claim is None:
            status = deps.runtime.status(packet.run_id)
            evidence = snapshot_fn(deps.engine, deps.runtime, packet.run_id)
            receipt_writer(
                packet.receipt_path,
                build_receipt(
                    packet,
                    status=status,
                    snapshot=evidence,
                    claim=None,
                    boundary="publish",
                    published=False,
                    published_ref=None,
                ),
            )
            exit_fn(17)
            return 17
        committed_ref = deps.runtime.publish(claim, packet.now)
        status = deps.runtime.status(packet.run_id)
        evidence = snapshot_fn(deps.engine, deps.runtime, packet.run_id)
        receipt_writer(
            packet.receipt_path,
            build_receipt(
                packet,
                status=status,
                snapshot=evidence,
                claim=_claim_receipt(claim),
                boundary="publish_returned",
                published=True,
                published_ref=committed_ref,
                visibility="COMMITTED_READ",
            ),
        )
        exit_fn(17)
        return 17

    if packet.mode == "PRECOMMIT":
        return _precommit(
            packet,
            deps,
            spec,
            exit_fn=exit_fn,
            receipt_writer=receipt_writer,
            snapshot_fn=snapshot_fn,
            listen=listen,
            remove=remove,
        )

    # RESUME: reconcile first; publish/complete only when a fresh claim exists.
    deps.runtime.recover(packet.now)
    claim = deps.runtime.claim(packet.run_id, packet.now)
    published_ref: str | None = None
    completed = False
    if claim is not None:
        published_ref = deps.runtime.publish(claim, packet.now)
        deps.runtime.complete(claim, packet.now)
        completed = True
    status = deps.runtime.status(packet.run_id)
    evidence = snapshot_fn(deps.engine, deps.runtime, packet.run_id)
    receipt_writer(
        packet.receipt_path,
        build_receipt(
            packet,
            status=status,
            snapshot=evidence,
            claim=_claim_receipt(claim),
            boundary="resume",
            reconciled=True,
            published=claim is not None,
            published_ref=published_ref,
            completed=completed,
        ),
    )
    return 0


def _precommit(
    packet: Packet,
    deps: Composition,
    spec: OperationSpec,
    *,
    exit_fn: Callable[[int], Any],
    receipt_writer: Callable[[Path, Mapping[str, Any]], None],
    snapshot_fn: SnapshotFn,
    listen: Callable[..., Any],
    remove: Callable[..., Any],
) -> int:
    fired = False
    claim_holder: list[Claim] = []

    def handler(
        connection: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        nonlocal fired
        if fired or not _is_outbox_insert(statement, spec.outbox_table):
            return
        fired = True
        evidence = snapshot_fn(deps.engine, deps.runtime, packet.run_id, connection=connection)
        receipt_writer(
            packet.receipt_path,
            build_receipt(
                packet,
                status=cast(dict[str, Any], evidence["status"]),
                snapshot=evidence,
                claim=_claim_receipt(claim_holder[0] if claim_holder else None),
                boundary="outbox_insert_after_execute",
                outbox_table=spec.outbox_table,
                visibility="IN_TRANSACTION",
                boundary_reached=True,
            ),
        )
        exit_fn(17)

    listen(deps.engine, "after_cursor_execute", handler)
    try:
        claim = deps.runtime.claim(packet.run_id, packet.now)
        if claim is not None:
            claim_holder.append(claim)
        if claim is None:
            status = deps.runtime.status(packet.run_id)
            evidence = snapshot_fn(deps.engine, deps.runtime, packet.run_id)
            receipt_writer(
                packet.receipt_path,
                build_receipt(
                    packet,
                    status=status,
                    snapshot=evidence,
                    claim=None,
                    boundary="outbox_insert_after_execute",
                    outbox_table=spec.outbox_table,
                    boundary_reached=False,
                ),
            )
            exit_fn(17)
            return 17
        deps.runtime.publish(claim, packet.now)
    finally:
        remove(deps.engine, "after_cursor_execute", handler)
    if fired:
        return 17
    status = deps.runtime.status(packet.run_id)
    evidence = snapshot_fn(deps.engine, deps.runtime, packet.run_id)
    receipt_writer(
        packet.receipt_path,
        build_receipt(
            packet,
            status=status,
            snapshot=evidence,
            claim=_claim_receipt(claim_holder[0] if claim_holder else None),
            boundary="outbox_insert_after_execute",
            outbox_table=spec.outbox_table,
            boundary_reached=False,
        ),
    )
    exit_fn(17)
    return 17


# --------------------------------------------------------------------------- entry


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="t17_crash_worker")
    parser.add_argument("--packet", required=True, help="absolute JSON packet path")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    exit_fn: Callable[[int], Any] = os._exit,
    compose_fn: Callable[[Packet], Composition] = compose,
) -> int:
    """Validate the packet, compose the formal Owner, and drive one mode.

    Failures print a fixed category only: no DB URL, credential, packet body or
    raw driver exception may reach stdout/stderr.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    namespace = _parser().parse_args(arguments)
    environment = os.environ if environ is None else environ
    try:
        root = runner_temp_root(environment)
        packet = load_packet(namespace.packet, runner_temp=root, source_root=SOURCE_ROOT)
    except PacketError:
        print(json.dumps({"ok": False, "failure_category": "T17_PACKET_INVALID"}))
        return 2
    try:
        deps = compose_fn(packet)
    except Exception:
        print(json.dumps({"ok": False, "failure_category": "T17_COMPOSITION_FAILED"}))
        return 1
    try:
        return run_mode(packet, deps, exit_fn=exit_fn)
    except Exception as exc:
        trace = exc.__traceback__
        while trace is not None and trace.tb_next is not None:
            trace = trace.tb_next
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "T17_WORKER_FAILED",
                    "exception_type": type(exc).__name__,
                    "source": None
                    if trace is None
                    else Path(trace.tb_frame.f_code.co_filename).name,
                    "line": None if trace is None else trace.tb_lineno,
                }
            )
        )
        return 1
    finally:
        try:
            deps.engine.dispose()
        except Exception:
            pass
