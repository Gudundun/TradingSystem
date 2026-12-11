"""T18-A bounded TEST backup, isolated restore and read-only verification.

Only a new loopback PostgreSQL 18 TEST cluster below the authorized runtime
root is accepted.  The source is stopped (NOLOGIN plus a proven empty client
session set), its CAS is isolated with real OS write-denial probes, and the
RecoverySet is published only after every member and reference closes.
Restore always targets a different new empty cluster and never runs business
recovery, resume, delivery or acknowledgement commands.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Any, BinaryIO, Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from psycopg import sql
from pydantic import ValidationError
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_cas import verify_maintenance_cas
from trading_system.platform.maintenance_close import (
    _collection_barrier_transaction,
    hold_closed_collection_snapshot,
    recheck_closed_collection_quiescence,
)
from trading_system.platform.maintenance_contracts import (
    GATE_CONTRACT,
    CASIdentity,
    ClusterIdentity,
    GateSnapshot,
    ResourceIdentity,
    absolute_path,
)
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_observer import _read_history
from trading_system.platform.maintenance_recovery_checks import (
    SCHEDULE_SNAPSHOT_BUNDLE,
    LearningHorizonIntegrityError,
    LearningInputIntegrityError,
    LearningOriginReaders,
    LearningOwnerOriginIntegrity,
    LearningOwnerOriginIntegrityError,
    LearningOwnerTransactionIdentity,
    LearningPublicationIntegrity,
    LearningPublicationIntegrityError,
    MonitoringHistoryIntegrity,
    MonitoringHistoryIntegrityError,
    MonitoringMainHistoryIntegrity,
    MonitoringMainHistoryIntegrityError,
    ScheduleSnapshotIntegrity,
    ScheduleSnapshotIntegrityError,
    learning_owner_transaction_identity,
    verify_learning_owner_origins,
    verify_learning_publications,
    verify_monitoring_history,
    verify_monitoring_main_history,
    verify_schedule_snapshot,
)
from trading_system.platform.maintenance_release_transport import (
    GATE_OWNER,
    TEST_DATABASE,
    TEST_HOST,
    TEST_PORT,
)
from trading_system.platform.recovery_contracts import (
    ADMIN_ROLE,
    AUTHORIZED_RUNTIME_STOP_BYTES,
    BACKUP_ROLE,
    BOUNDARIES,
    CAS_CONTENT_SCHEMAS,
    CAS_KEY,
    CAS_REFERENCE_COLUMNS,
    CLOSURE_MODE_LEARNING_V2,
    CLOSURE_MODE_LEGACY,
    EXPECTED_DATABASE,
    EXPECTED_ROLE,
    GOVERNANCE_METHOD_REQUIRED,
    GOVERNANCE_PARAMETER_REQUIRED,
    LEARNING_CAS_COMPANION_HASH,
    LEARNING_CAS_REFERENCE_COLUMNS,
    LEARNING_CLOSURE_REVISIONS,
    LEARNING_NESTED_CAS_KEYS,
    LOGICAL_REF_FAMILIES,
    LOGICAL_REF_PREFIXES,
    MAX_DOCUMENT_BYTES,
    MAX_ROUND_BYTES,
    NESTED_CAS_KEYS,
    PERSONAL_CLUSTER_ROLES_VERIFICATION_VERSION,
    PERSONAL_COMPLETION_VERSION,
    PERSONAL_COORDINATION_MEMBER,
    PERSONAL_GENERATION_PAIRING_VERSION,
    PERSONAL_MAINTENANCE_HISTORY_READBACK_VERSION,
    PERSONAL_OWNER_CLOSURE_COMPARISON_VERSION,
    PERSONAL_OWNER_CLOSURE_EXPECTATION_VERSION,
    PERSONAL_PERMISSIONS_COMPARISON_VERSION,
    PERSONAL_PUBLICATION_VERSION,
    PERSONAL_SEQUENCE_READINESS_VERSION,
    PERSONAL_STABLE_CONTENT_COMPARISON_VERSION,
    PERSONAL_STRUCTURE_SEQUENCE_COMPARISON_VERSION,
    PERSONAL_TARGET_CAS_ROOT,
    PERSONAL_TARGET_PGDATA,
    PERSONAL_TARGET_PORT,
    PERSONAL_TARGET_ROOT,
    PERSONAL_TARGET_VERIFICATION_VERSION,
    RECOVERY_SET_VERSION,
    REF_SUFFIX,
    REF_TABLE_REGISTRY,
    RESTORE_RECEIPT_VERSION,
    SCHEMA_REVISION,
    SOURCE_ROOT,
    SYMBOL_REF,
    UUID_TEXT,
    VERIFY_ROLE,
    CASInventory,
    CASObject,
    ContractError,
    CreationIntent,
    CreationReceipt,
    DatabaseArtifact,
    EnvironmentError,
    IncompleteSetError,
    IntegrityFailure,
    IsolationFailure,
    PathError,
    PersonalClusterRolesCoverage,
    PersonalClusterRolesVerification,
    PersonalCoordinationEvidence,
    PersonalGenerationPairingCoverage,
    PersonalGenerationPairingReceipt,
    PersonalMaintenanceHistoryCoverage,
    PersonalMaintenanceHistoryReadback,
    PersonalOwnerClosureComparison,
    PersonalOwnerClosureExpectation,
    PersonalOwnerEvidenceExpectation,
    PersonalPermissionsComparison,
    PersonalPermissionsCoverage,
    PersonalRecoveryCompletion,
    PersonalRecoveryManifest,
    PersonalRecoveryPublication,
    PersonalRecoveryPublicationCoverage,
    PersonalRecoverySource,
    PersonalSequenceReadinessCoverage,
    PersonalSequenceReadinessEntry,
    PersonalSequenceReadinessReceipt,
    PersonalStableContentComparison,
    PersonalStableContentCoverage,
    PersonalStructureSequenceComparison,
    PersonalStructureSequenceCoverage,
    PersonalTargetCreationIntent,
    PersonalTargetVerificationCoverage,
    PersonalTargetVerificationReceipt,
    RecoveryError,
    SessionFailure,
    SourceIdentity,
    StageRecord,
    ToolFailure,
    VerificationFailure,
    VerifyReceipt,
    authorized_runtime_root,
    canonical_bytes,
    canonical_digest,
    cas_object_path,
    cas_root,
    check_round_budget,
    check_runtime_budget,
    control_dir,
    directory_usage,
    document_digest,
    ensure_no_symlink,
    evidence_dir,
    file_sha256,
    fixed_ports_for_platform,
    free_fixed_port,
    is_regular_file,
    load_completion,
    load_creation_intent,
    load_creation_receipt,
    load_manifest,
    load_personal_completion,
    load_personal_coordination,
    load_personal_manifest,
    load_restore_receipt,
    read_environment_file,
    read_json_document,
    set_dir,
    source_dir,
    target_dir,
    validate_owner_environment,
    validate_personal_target_separation,
    validate_run_dir,
    write_json_new,
)
from trading_system.portfolio.ledger.infrastructure import read_state

RESTORE_GROWTH_FACTOR = 3
RESTORE_CAS_FACTOR = 2
RESTORE_FIXED_OVERHEAD = 256 * 1024 * 1024
BACKUP_GROWTH_FACTOR = 2
BACKUP_FIXED_OVERHEAD = 64 * 1024 * 1024
PROVISION_MARGIN_BYTES = 256 * 1024 * 1024

RESTORE_STAGES = (
    "SET_VALIDATION",
    "TARGET_VALIDATION",
    "DB_RESTORE",
    "CAS_RESTORE",
    "ROLE_LOCK",
    "VERIFY_SCHEMA",
    "VERIFY_CONTENT",
    "VERIFY_SEQUENCES",
    "VERIFY_PERMISSIONS",
    "VERIFY_CAS_CLOSURE",
    "OWNER_REBUILD",
)
CAS_EXCLUDED_SCHEMAS = frozenset({"pg_catalog", "information_schema"})

T18P_TLS_SCHEMA = "t18p_tls"
T18P_TLS_EXTENSION = "sslinfo"
T18P_TLS_EXTENSION_VERSION = "1.2"
# PostgreSQL 18 ships sslinfo 1.2 (share/extension/sslinfo--1.2.sql); a bare
# CREATE EXTENSION sslinfo installs exactly these native routines.
_T18P_TLS_RESULTS = {
    ("ssl_client_serial", ""): "numeric",
    ("ssl_is_used", ""): "boolean",
    ("ssl_version", ""): "text",
    ("ssl_cipher", ""): "text",
    ("ssl_client_cert_present", ""): "boolean",
    ("ssl_client_dn_field", "text"): "text",
    ("ssl_issuer_field", "text"): "text",
    ("ssl_client_dn", ""): "text",
    ("ssl_issuer_dn", ""): "text",
    ("ssl_extension_info", "OUT name text, OUT value text, OUT critical boolean"): "SETOF record",
}
_T18P_TLS_ROUTINES = frozenset(_T18P_TLS_RESULTS)
_T18P_TLS_SCHEMA_ACL = frozenset(
    {
        (ADMIN_ROLE, "USAGE", False),
        (ADMIN_ROLE, "CREATE", False),
        (GATE_OWNER, "USAGE", False),
    }
)
_T18P_TLS_ROUTINE_ACL = frozenset(
    {
        (ADMIN_ROLE, "EXECUTE", False),
        ("PUBLIC", "EXECUTE", False),
    }
)


@dataclass(frozen=True)
class ConnectionSpec:
    host: str
    port: int
    user: str
    password: str
    database: str


@dataclass(frozen=True)
class SourceTarget:
    run_dir: Path
    owner_dir: Path
    values: dict[str, str]
    storage_root: Path
    spec: ConnectionSpec
    admin: ConnectionSpec
    admin_db: ConnectionSpec
    cluster_dir: Path


@dataclass(frozen=True)
class StageResult:
    record: StageRecord
    summary: dict[str, Any]


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.isoformat()


def git_head() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=SOURCE_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    value = result.stdout.strip()
    if (
        result.returncode != 0
        or len(value) != 40
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise ContractError("source code SHA is unavailable")
    return value


def pg_bin(environ: Mapping[str, str] | None = None) -> Path:
    values = os.environ if environ is None else environ
    explicit = values.get("TS_T05_PG_BIN")
    if explicit:
        path = Path(explicit)
    else:
        path = (
            Path.home() / ".local/share/tradingsystem-t01/binaries/pgsql/bin"
            if os.name == "nt"
            else Path("/usr/lib/postgresql/18/bin")
        )
    if not path.is_absolute() or not path.is_dir():
        raise ToolFailure("PostgreSQL 18 bin directory is unavailable")
    executable = "postgres.exe" if os.name == "nt" else "postgres"
    result = subprocess.run(
        [str(path / executable), "--version"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if result.returncode != 0 or "PostgreSQL) 18." not in result.stdout:
        raise ToolFailure("PostgreSQL 18 tools are required")
    return path


def _tool_environment(
    base: Mapping[str, str],
    password: str,
    *,
    read_only: bool,
    application_name: str = "t18a-recovery",
) -> dict[str, str]:
    """Drop inherited TS_*/PG* so a caller cannot redirect the connection."""
    environment: dict[str, str] = {}
    for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE"):
        value = base.get(key)
        if value:
            environment[key] = value
    environment.update(
        {
            "PGPASSWORD": password,
            "PGCONNECT_TIMEOUT": "10",
            "PGAPPNAME": application_name,
        }
    )
    if read_only:
        environment["PGOPTIONS"] = "-c default_transaction_read_only=on"
    return environment


PG_DUMP_APPLICATION_NAME = "t18-main-pg-dump"

_SNAPSHOT_ID = re.compile(r"[0-9A-Fa-f]{1,16}-[0-9A-Fa-f]{1,16}-[0-9A-Fa-f]{1,16}")
_LOGIN_ROLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class _PgDumpEnvironment(Mapping[str, str]):
    """A child-only environment that never renders its values."""

    __slots__ = ("_values",)

    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = dict(values)

    def __getitem__(self, key: str) -> str:
        return self._values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return f"PgDumpEnvironment(<redacted>, keys={len(self._values)})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _PgDumpEnvironment):
            return self._values == other._values
        return NotImplemented

    def as_dict(self) -> dict[str, str]:
        """Return a copy for the process launcher; never log or persist it."""
        return dict(self._values)


@dataclass(frozen=True)
class _PgDumpLaunchPlan:
    """One constructed pg_dump launch; no process starts and no DB is contacted."""

    argv: tuple[str, ...]
    environment: _PgDumpEnvironment


def _plan_absolute_text(value: str | os.PathLike[str], field: str) -> str:
    try:
        text = os.fspath(value)
    except TypeError:
        raise ValueError(f"{field} must be an absolute local path") from None
    if not isinstance(text, str) or not Path(text).is_absolute():
        raise ValueError(f"{field} must be an absolute local path")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in text):
        raise ValueError(f"{field} must not contain control characters")
    try:
        return absolute_path(text)
    except ValueError:
        raise ValueError(f"{field} must be an absolute local path") from None


def _pg_dump_executable(directory: str) -> str:
    return str(Path(directory) / ("pg_dump.exe" if os.name == "nt" else "pg_dump"))


def _plan_login_role(value: object) -> str:
    if not isinstance(value, str) or _LOGIN_ROLE.fullmatch(value) is None:
        raise ValueError("pg_dump launch requires a plain existing login role name")
    return value


def _plan_password(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("pg_dump launch requires a non-empty login password")
    if "\x00" in value:
        raise ValueError("pg_dump launch password must not contain a NUL character")
    return value


def _plan_snapshot(value: object) -> str:
    if not isinstance(value, str) or _SNAPSHOT_ID.fullmatch(value) is None:
        raise ValueError("pg_dump launch requires an exported PostgreSQL snapshot id")
    return value


def _pg_dump_launch_plan(
    binary: str | os.PathLike[str],
    *,
    role: str,
    password: str,
    ca_file: str | os.PathLike[str],
    certificate_file: str | os.PathLike[str],
    private_key_file: str | os.PathLike[str],
    snapshot_id: str,
    base_environment: Mapping[str, str] | None = None,
) -> _PgDumpLaunchPlan:
    """Construct one native custom-format ``pg_dump`` launch without running it.

    The caller must already be authorized, hold the CLOSED coordination lock
    and hold the open REPEATABLE READ, READ ONLY transaction whose exported
    snapshot is bound here, so the archive and the four inventories describe
    one boundary. Running the plan, verifying the login and TLS identity,
    budgets and waits stay with that caller; this function starts no process,
    opens no connection, reads no credential file and logs nothing.

    ``argv`` writes the PostgreSQL custom archive to stdout because no
    ``--file`` or destination is accepted, and keeps pg_dump's default data,
    owner, ACL and sequence options. The password and the TLS material paths
    live only in ``environment``; ``repr`` never renders them. Inherited
    ``PG*``/``TS_*`` values are dropped. Producing an archive still requires
    the separate export authorization.
    """
    tool_directory = _plan_absolute_text(binary, "PG18 tool directory")
    login = _plan_login_role(role)
    secret = _plan_password(password)
    ca = _plan_absolute_text(ca_file, "CA certificate path")
    certificate = _plan_absolute_text(certificate_file, "client certificate path")
    key = _plan_absolute_text(private_key_file, "client private key path")
    snapshot = _plan_snapshot(snapshot_id)

    argv = (
        _pg_dump_executable(tool_directory),
        "--format=custom",
        "--no-password",
        "--snapshot",
        snapshot,
        "--host",
        TEST_HOST,
        "--port",
        str(TEST_PORT),
        "--username",
        login,
        "--dbname",
        TEST_DATABASE,
    )

    environment = _tool_environment(
        os.environ if base_environment is None else base_environment,
        secret,
        read_only=True,
        application_name=PG_DUMP_APPLICATION_NAME,
    )
    environment["PGOPTIONS"] = "-c default_transaction_read_only=on -c search_path=pg_catalog"
    environment.update(
        {
            "PGHOSTADDR": TEST_HOST,
            "PGSSLMODE": "verify-full",
            "PGSSLROOTCERT": ca,
            "PGSSLCERT": certificate,
            "PGSSLKEY": key,
            "PGSSLCERTMODE": "require",
            "PGGSSENCMODE": "disable",
            "PGCHANNELBINDING": "require",
        }
    )
    return _PgDumpLaunchPlan(argv=argv, environment=_PgDumpEnvironment(environment))


_DB_DUMP_PARTIAL_NAME = "db.dump.partial"
_DB_DUMP_NAME = "db.dump"
_PGDMP_MAGIC = b"PGDMP"
_PG_DUMP_CHUNK_BYTES = 1024 * 1024
_PG_DUMP_REAP_SECONDS = 30.0


def _stop_and_reap(process: subprocess.Popen[bytes]) -> int | None:
    """Terminate one started child and reap it; ``None`` means it survived."""
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
    try:
        return process.wait(timeout=_PG_DUMP_REAP_SECONDS)
    except subprocess.TimeoutExpired:
        return None


def _pg_dump_wait_remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ToolFailure("pg_dump archive exceeded the caller wait limit")
    return remaining


def _stream_pg_dump(
    process: subprocess.Popen[bytes], output: BinaryIO, deadline: float, byte_limit: int
) -> tuple[int, str]:
    stdout = process.stdout
    digest = hashlib.sha256()
    header = b""
    written = 0
    try:
        if stdout is None:
            raise ToolFailure("pg_dump archive has no stdout stream")
        pipe = stdout.fileno()
        os.set_blocking(pipe, False)
        while True:
            _pg_dump_wait_remaining(deadline)
            try:
                chunk = os.read(pipe, min(_PG_DUMP_CHUNK_BYTES, byte_limit - written + 1))
            except BlockingIOError:
                time.sleep(min(0.01, _pg_dump_wait_remaining(deadline)))
                continue
            except OSError:
                raise ToolFailure("pg_dump archive stream could not be read") from None
            if not chunk:
                break
            if written + len(chunk) > byte_limit:
                raise ToolFailure("pg_dump archive exceeded the caller byte limit")
            output.write(chunk)
            written += len(chunk)
            digest.update(chunk)
            if len(header) < len(_PGDMP_MAGIC):
                header += chunk[: len(_PGDMP_MAGIC) - len(header)]
        while True:
            try:
                returncode = process.wait(timeout=min(1, _pg_dump_wait_remaining(deadline)))
                break
            except subprocess.TimeoutExpired:
                continue
        if returncode != 0:
            raise ToolFailure(f"pg_dump archive failed (exit={returncode})")
        if header != _PGDMP_MAGIC:
            raise ToolFailure("pg_dump archive is not a non-empty PGDMP archive")
        return written, digest.hexdigest()
    finally:
        reaped = _stop_and_reap(process)
        if stdout is not None:
            stdout.close()
        if reaped is None:
            raise ToolFailure("pg_dump archive process could not be reaped") from None


def _publish_pg_dump_archive(partial: Path, final: Path) -> None:
    try:
        if os.name == "nt":
            # Windows rename is atomic within the directory and refuses to replace final.
            partial.rename(final)
        else:
            os.link(partial, final, follow_symlinks=False)
            try:
                partial.unlink()
            except OSError:
                try:
                    final.unlink()
                except OSError:
                    raise IntegrityFailure(
                        "pg_dump archive publication outcome requires readback"
                    ) from None
                raise
    except FileExistsError:
        raise ContractError("pg_dump final target already exists") from None
    except OSError:
        raise ToolFailure("pg_dump archive could not be published") from None


def _run_pg_dump_archive(
    plan: _PgDumpLaunchPlan,
    staging: str | Path,
    *,
    byte_limit: int,
    timeout: float,
) -> DatabaseArtifact:
    """Stream one prepared ``pg_dump`` custom archive into an admitted set.

    The caller must already hold the CLOSED barrier, keep the exported
    snapshot open and hold execution authorization. This runner writes only
    the fixed ``db.dump.partial`` below ``staging`` and, after the child exits
    cleanly with a non-empty PGDMP stream and after its bytes are fsynced,
    publishes the fixed ``db.dump`` without replacing an existing file.
    An interrupted stream leaves an uncompleted partial. No manifest or
    completion marker is written. The deadline bounds process waits and
    prevents publication after slow filesystem I/O returns. Process reaping
    has its own bounded wait.
    """
    if not isinstance(plan, _PgDumpLaunchPlan):
        raise ContractError("pg_dump archive requires a prepared launch plan")
    if not plan.argv:
        raise ContractError("pg_dump archive launch plan has no executable")
    if isinstance(byte_limit, bool) or not isinstance(byte_limit, int) or byte_limit <= 0:
        raise ContractError("pg_dump archive byte limit must be a positive integer")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= threading.TIMEOUT_MAX
    ):
        raise ContractError("pg_dump archive wait limit must be positive and finite")
    candidate = Path(staging)
    if not candidate.is_absolute():
        raise PathError("pg_dump staging set must be absolute")
    staging_path = ensure_no_symlink(candidate, "pg_dump staging set")
    if not staging_path.is_dir():
        raise PathError("pg_dump staging set must be a directory")
    partial = staging_path / _DB_DUMP_PARTIAL_NAME
    final = staging_path / _DB_DUMP_NAME
    for path in (partial, final):
        if path.exists() or path.is_symlink() or path.is_junction():
            raise ContractError("pg_dump staging target already exists")
    staging_identity = _directory_file_identity(staging_path)
    _verify_directory_identity(staging_path, staging_identity, "pg_dump staging set")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(partial, flags, 0o600)
    except FileExistsError:
        raise ContractError("pg_dump partial already exists") from None
    try:
        output = os.fdopen(descriptor, "wb")
    except OSError:
        os.close(descriptor)
        raise ToolFailure("pg_dump archive could not open its partial stream") from None
    try:
        with output:
            deadline = time.monotonic() + float(timeout)
            try:
                process = subprocess.Popen(
                    list(plan.argv),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=plan.environment.as_dict(),
                    shell=False,
                )
            except OSError, ValueError:
                raise ToolFailure("pg_dump archive could not be started") from None
            written, digest = _stream_pg_dump(process, output, deadline, byte_limit)
            output.flush()
            os.fsync(output.fileno())
            written_file = os.fstat(output.fileno())
    except OSError:
        raise ToolFailure("pg_dump archive could not be written") from None
    _pg_dump_wait_remaining(deadline)
    _verify_directory_identity(staging_path, staging_identity, "pg_dump staging set")
    if not is_regular_file(partial):
        raise IntegrityFailure("pg_dump archive partial is no longer a regular file")
    try:
        observed_file = partial.lstat()
        if (
            not os.path.samestat(written_file, observed_file)
            or observed_file.st_size != written
            or file_sha256(partial) != digest
        ):
            raise IntegrityFailure("pg_dump archive partial identity or bytes changed")
    except OSError:
        raise ToolFailure("pg_dump archive could not be inspected") from None
    artifact = DatabaseArtifact(
        file=_DB_DUMP_NAME,
        format="custom",
        sha256=digest,
        size=written,
    )
    _verify_directory_identity(staging_path, staging_identity, "pg_dump staging set")
    if final.exists() or final.is_symlink() or final.is_junction():
        raise ContractError("pg_dump final target already exists")
    _pg_dump_wait_remaining(deadline)
    _publish_pg_dump_archive(partial, final)
    return artifact


def _redact(text_value: str, secrets_to_hide: Sequence[str]) -> str:
    value = text_value
    for secret in secrets_to_hide:
        if secret:
            value = value.replace(secret, "[REDACTED]")
    return value


def _write_log(path: Path, lines: Sequence[Mapping[str, Any]]) -> str:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = b"".join(canonical_bytes(dict(line)) + b"\n" for line in lines)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return hashlib.sha256(data).hexdigest()


def _run_tool(
    args: Sequence[str],
    *,
    environment: Mapping[str, str],
    log_path: Path,
    passwords: Sequence[str],
    read_only: bool = True,
    timeout: int = 600,
    application_name: str = "t18a-recovery",
) -> int:
    result = subprocess.run(
        list(args),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
        env=_tool_environment(
            environment,
            passwords[0] if passwords else "",
            read_only=read_only,
            application_name=application_name,
        ),
    )
    output = _redact(result.stdout + result.stderr, passwords)
    _write_log(
        log_path,
        [
            {
                "tool": Path(args[0]).name,
                "argv": [Path(arg).name if i == 0 else arg for i, arg in enumerate(args)],
                "returncode": result.returncode,
                "output_tail": "\n".join(output.splitlines()[-200:]),
            }
        ],
    )
    return result.returncode


def _await_test_lock(run_dir: Path, operation_id: str, boundary: str) -> None:
    """Test-only handshake: parent holds the lock before the tool starts."""
    directory = evidence_dir(run_dir, operation_id)
    ready = directory / "sync-ready.json"
    go = directory / "sync-go.json"
    write_json_new(
        ready,
        {"boundary": boundary, "pid": os.getpid(), "at": _iso(_now())},
    )
    deadline = time.monotonic() + 120
    while not go.is_file():
        if time.monotonic() > deadline:
            raise ToolFailure("test lock handshake timed out")
        time.sleep(0.05)


def _write_tool_outcome(
    log_path: Path,
    args: Sequence[str],
    returncode: int | None,
    stdout: str,
    stderr: str,
    passwords: Sequence[str],
) -> None:
    output = _redact(stdout + stderr, passwords)
    _write_log(
        log_path,
        [
            {
                "tool": Path(args[0]).name,
                "argv": [Path(arg).name if i == 0 else arg for i, arg in enumerate(args)],
                "returncode": returncode,
                "output_tail": "\n".join(output.splitlines()[-200:]),
            }
        ],
    )


PROGRESS_APPLICATIONS = frozenset({"t18a-pg-dump", "t18a-pg-restore"})


def _prepare_progress_probe(connection: Any, application_name: str) -> None:
    """Resolve the lock-wait probe before a test may lock the catalogs."""
    if application_name not in PROGRESS_APPLICATIONS:
        raise ContractError("unknown progress application name")
    connection.execute(
        "PREPARE t18a_progress AS SELECT pid, backend_start, xact_start "
        "FROM pg_stat_get_activity(NULL) "
        f"WHERE application_name = '{application_name}' AND state='active' "
        "AND wait_event_type='Lock'"
    )


def _progress_probe(connection: Any) -> tuple[int, str | None, str | None] | None:
    row = connection.execute("EXECUTE t18a_progress").fetchone()
    if row is None:
        return None
    return (
        int(row[0]),
        None if row[1] is None else str(row[1]),
        None if row[2] is None else str(row[2]),
    )


def _process_start_token(pid: int) -> str | None:
    """Bind a child PID to its creation time so PID reuse is detectable."""
    if os.name == "nt":
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "$p=Get-CimInstance Win32_Process -Filter "
                f"'ProcessId={pid}'; if ($p) "
                "{ ([datetime]$p.CreationDate).ToUniversalTime().Ticks }",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        value = result.stdout.strip()
        return value if value.isdigit() else None
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    fields = raw.rsplit(")", 1)[1].split()
    return fields[19] if len(fields) > 19 else None


def _run_tool_in_progress(
    args: Sequence[str],
    *,
    environment: Mapping[str, str],
    log_path: Path,
    passwords: Sequence[str],
    read_only: bool,
    application_name: str,
    fault: str | None,
    boundary: str,
    run_dir: Path,
    operation_id: str,
    exit_fn: Callable[[int], Any],
    progress: Callable[[], tuple[int, str | None, str | None] | None],
    sync_label: str = "unknown",
    timeout: int = 600,
) -> int:
    if fault == boundary:
        _await_test_lock(run_dir, operation_id, boundary)
    process = subprocess.Popen(
        list(args),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_tool_environment(
            environment,
            passwords[0] if passwords else "",
            read_only=read_only,
            application_name=application_name,
        ),
    )
    child_start: str | None = None
    if fault == boundary:
        try:
            child_start = _process_start_token(process.pid)
            if child_start is None:
                raise ToolFailure("tool process identity is unavailable")
            write_json_new(
                evidence_dir(run_dir, operation_id) / "child-start.json",
                {
                    "boundary": boundary,
                    "child_pid": process.pid,
                    "child_start_token": child_start,
                    "tool": Path(args[0]).name,
                    "application_name": application_name,
                    "at": _iso(_now()),
                },
            )
            deadline = time.monotonic() + 120
            while process.poll() is None:
                try:
                    reached = progress()
                except Exception:
                    reached = None
                if reached is not None:
                    if process.poll() is not None:
                        stdout, stderr = process.communicate(timeout=30)
                        _write_tool_outcome(
                            log_path, args, process.returncode, stdout, stderr, passwords
                        )
                        raise ToolFailure("tool completed before the synchronization point")
                    assert child_start is not None
                    backend_pid, backend_start, xact_start = reached
                    _mark_boundary(
                        run_dir,
                        operation_id,
                        boundary,
                        {
                            "in_progress": True,
                            "child_pid": process.pid,
                            "child_start_token": child_start,
                            "backend_pid": backend_pid,
                            "backend_start": backend_start,
                            "xact_start": xact_start,
                            "tool": Path(args[0]).name,
                            "application_name": application_name,
                            "sync_label": sync_label,
                        },
                    )
                    exit_fn(17)
                if time.monotonic() > deadline:
                    raise ToolFailure("in-progress boundary was not reached")
                time.sleep(0.05)
            stdout, stderr = process.communicate(timeout=30)
            _write_tool_outcome(log_path, args, process.returncode, stdout, stderr, passwords)
            raise ToolFailure(
                f"tool exited before the in-progress boundary (exit {process.returncode})"
            )
        except BaseException as exc:
            if process.poll() is None:
                try:
                    process.kill()
                    process.communicate(timeout=30)
                except Exception as cleanup_exc:
                    exc.add_note(f"child cleanup failed: {type(cleanup_exc).__name__}")
            raise
    stdout, stderr = process.communicate(timeout=timeout)
    _write_tool_outcome(log_path, args, process.returncode, stdout, stderr, passwords)
    return int(process.returncode or 0)


def _connect(spec: ConnectionSpec, *, autocommit: bool = True) -> Any:
    return psycopg.connect(
        host=spec.host,
        port=spec.port,
        user=spec.user,
        password=spec.password,
        dbname=spec.database,
        connect_timeout=5,
        autocommit=autocommit,
        application_name="t18a-recovery",
    )


def _admin_password(owner: Path) -> str:
    path = owner / ".admin-password"
    if path.is_symlink() or not path.is_file():
        raise EnvironmentError("admin password file is unavailable")
    if path.stat().st_size > 512:
        raise EnvironmentError("admin password file is invalid")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise EnvironmentError("admin password is empty")
    return value


def _validate_cluster_path(owner: Path) -> Path:
    """Reject links on the raw cluster path before resolve can follow them."""
    if not owner.is_absolute():
        raise PathError("owner path must be absolute")
    for component in (owner, *owner.parents):
        if component.is_symlink() or component.is_junction():
            raise PathError("owner path links are forbidden")
    cluster = owner / "cluster"
    for component in (cluster, *cluster.parents):
        if component.is_symlink() or component.is_junction():
            raise PathError("cluster path links are forbidden")
    try:
        resolved_owner = owner.resolve(strict=True)
        resolved_cluster = cluster.resolve(strict=True)
    except OSError as exc:
        raise PathError("cluster path must exist") from exc
    if not resolved_owner.is_dir() or not resolved_cluster.is_dir():
        raise PathError("cluster path must be a directory")
    if resolved_cluster.parent != resolved_owner:
        raise PathError("cluster path escapes its runtime owner")
    return resolved_cluster


def _intent_directory(run_dir: Path) -> Path:
    directory = control_dir(run_dir) / "creation-intents"
    _restrict_directory(directory)
    return directory


def _intent_names(owner_kind: str, case_id: str | None) -> tuple[str, str]:
    name = f"{owner_kind}-{case_id or 'source'}.json"
    return name, name + ".consumed"


def write_creation_intent(
    run_dir_value: str | Path,
    owner_kind: str,
    case_id: str | None,
    port: int,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Write the pre-provision intent before the owner directory exists."""
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    if owner_kind not in {"source", "target"}:
        raise ContractError("owner kind must be source or target")
    kind: Literal["source", "target"] = cast(Literal["source", "target"], owner_kind)
    owner = source_dir(run_dir) if kind == "source" else target_dir(run_dir, case_id or "")
    if owner.exists() or owner.is_symlink():
        raise ContractError("creation intent requires a new owner path")
    active, consumed = _intent_names(kind, case_id)
    directory = _intent_directory(run_dir)
    if (directory / active).exists() or (directory / consumed).exists():
        raise ContractError("creation intent already exists")
    intent = CreationIntent(
        intent_version="t18a.creation-intent@1",
        run_id=run_dir.name,
        owner_kind=kind,
        owner=str(owner),
        case_id=case_id,
        port=port,
        nonce=secrets.token_urlsafe(32),
        created_at=_now(),
        code_sha=git_head(),
        intent_sha256="0" * 64,
    )
    digest = document_digest(intent, exclude="intent_sha256")
    intent = intent.model_copy(update={"intent_sha256": digest})
    write_json_new(directory / active, intent)
    return intent.model_dump(mode="json")


def _load_creation_intent(run_dir: Path, owner_kind: str, case_id: str | None) -> CreationIntent:
    active, consumed = _intent_names(owner_kind, case_id)
    directory = control_dir(run_dir) / "creation-intents"
    for name in (active, consumed):
        path = directory / name
        if path.is_file() and not path.is_symlink():
            return load_creation_intent(path)
    raise ContractError("pre-provision creation intent is missing")


def _provision_result_directory(run_dir: Path) -> Path:
    directory = control_dir(run_dir) / "creation-results"
    _restrict_directory(directory)
    return directory


def write_provision_result(
    run_dir_value: str | Path,
    owner_kind: str,
    case_id: str | None,
    intent: Mapping[str, Any],
    *,
    returncode: int,
    started_at: datetime,
    ended_at: datetime,
    output: str,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    if owner_kind not in {"source", "target"}:
        raise ContractError("owner kind must be source or target")
    kind: Literal["source", "target"] = cast(Literal["source", "target"], owner_kind)
    owner = source_dir(run_dir) if kind == "source" else target_dir(run_dir, case_id or "")
    intent_sha = str(intent.get("intent_sha256", ""))
    nonce = str(intent.get("nonce", ""))
    if not intent_sha or not nonce:
        raise ContractError("provision result requires an intent")
    result = {
        "result_version": "t18a.provision-result@1",
        "run_id": run_dir.name,
        "owner_kind": kind,
        "case_id": case_id,
        "owner": str(owner.resolve(strict=True)),
        "intent_sha256": intent_sha,
        "nonce": nonce,
        "returncode": returncode,
        "started_at": started_at.isoformat(),
        "ended_at": ended_at.isoformat(),
        "output_sha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
        "code_sha": git_head(),
    }
    result["result_sha256"] = canonical_digest(result)
    directory = _provision_result_directory(run_dir)
    name = f"{kind}-{case_id or 'source'}.json"
    path = directory / name
    if path.exists() or path.is_symlink():
        raise ContractError("provision result already exists")
    write_json_new(path, result)
    return result


def _load_provision_result(run_dir: Path, owner_kind: str, case_id: str | None) -> dict[str, Any]:
    directory = control_dir(run_dir) / "creation-results"
    path = directory / f"{owner_kind}-{case_id or 'source'}.json"
    raw = read_json_document(path)
    if raw.get("result_version") != "t18a.provision-result@1":
        raise ContractError("unsupported provision result version")
    digest = raw.get("result_sha256")
    if not isinstance(digest, str):
        raise ContractError("provision result digest is missing")
    value = dict(raw)
    value.pop("result_sha256", None)
    if digest != canonical_digest(value):
        raise IntegrityFailure("provision result digest mismatch")
    return raw


def _nonce_path(cluster: Path) -> Path:
    return cluster / ".t18a-provision-nonce"


def _verify_provision_chain(
    run_dir: Path,
    owner_kind: str,
    case_id: str | None,
    intent: CreationIntent,
    cluster: Path,
    receipt: CreationReceipt,
) -> None:
    result = _load_provision_result(run_dir, owner_kind, case_id)
    if (
        result.get("intent_sha256") != intent.intent_sha256
        or result.get("nonce") != intent.nonce
        or result.get("returncode") != 0
        or result.get("owner") != str(receipt.owner)
        or result.get("case_id") != case_id
        or result.get("owner_kind") != owner_kind
    ):
        raise IntegrityFailure("provision result does not bind this intent")
    nonce_path = _nonce_path(cluster)
    if not nonce_path.is_file() or nonce_path.is_symlink():
        raise IntegrityFailure("provision nonce is missing")
    nonce = nonce_path.read_text(encoding="utf-8").strip()
    if nonce != intent.nonce:
        raise IntegrityFailure("provision nonce mismatch")
    evidence = receipt.provision_evidence
    if (
        evidence.get("provision_result_sha256") != result.get("result_sha256")
        or evidence.get("nonce_sha256") != hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    ):
        raise IntegrityFailure("creation receipt provision evidence mismatch")


def _provision_port(owner_kind: Literal["source", "target"], requested: int | None) -> int:
    """Use the authorized fixed port, or a fresh loopback port on POSIX."""
    fixed_source, fixed_target = fixed_ports_for_platform()
    fixed = fixed_source if owner_kind == "source" else fixed_target
    if requested is not None:
        if not 1 <= requested <= 65535:
            raise ContractError("provision port is invalid")
        if fixed is not None and requested != fixed:
            raise ContractError("authorized fixed port required")
        port = requested
    elif fixed is not None:
        port = fixed
    else:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
    free_fixed_port(port)
    return port


def _provision_environment(values: Mapping[str, str]) -> dict[str, str]:
    """Strip inherited TEST credentials before invoking another process."""
    environment = {key: value for key, value in values.items() if not key.startswith(("TS_", "PG"))}
    environment["PYTEST_ADDOPTS"] = ""
    return environment


def _migration_environment(
    values: Mapping[str, str], owner_values: Mapping[str, str]
) -> dict[str, str]:
    environment = _provision_environment(values)
    environment.update(owner_values)
    return environment


def _write_provision_nonce(owner: Path, nonce: str) -> None:
    path = _nonce_path(owner / "cluster")
    if path.exists() or path.is_symlink():
        raise ContractError("provision nonce already exists")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(nonce)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(path, 0o600)


def provision_owner(
    run_dir_value: str | Path,
    owner_kind: str,
    case_id: str | None = None,
    *,
    pg_bin_path: str | Path | None = None,
    port: int | None = None,
    migrate: bool | None = None,
    register: bool = True,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Provision one new TEST owner and bind the real creation chain.

    The supported CLI path writes the intent, runs the existing provisioner,
    records its real result and cluster nonce, optionally migrates a source,
    and registers the creation receipt.  It never registers an existing
    cluster: both the intent and the owner path must be new.
    """
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    if owner_kind not in {"source", "target"}:
        raise ContractError("owner kind must be source or target")
    kind: Literal["source", "target"] = cast(Literal["source", "target"], owner_kind)
    if kind == "target" and not case_id:
        raise ContractError("target provisioning requires a case id")
    owner = source_dir(run_dir) if kind == "source" else target_dir(run_dir, case_id or "")
    if owner.exists() or owner.is_symlink():
        raise ContractError("provision requires a new owner path")
    binary = (
        pg_bin(values)
        if pg_bin_path is None
        else pg_bin({**values, "TS_T05_PG_BIN": str(pg_bin_path)})
    )
    chosen = _provision_port(kind, port)
    check_runtime_budget(root, PROVISION_MARGIN_BYTES)
    intent = write_creation_intent(run_dir, kind, case_id, chosen, environ=values)
    started = _now()
    result = subprocess.run(
        [
            sys.executable,
            str(SOURCE_ROOT / "scripts" / "provision_postgres.py"),
            "--bin-dir",
            str(binary),
            "--root",
            str(owner),
            "--port",
            str(chosen),
            "--test-only",
        ],
        cwd=SOURCE_ROOT,
        env=_provision_environment(values),
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )
    ended = _now()
    write_provision_result(
        run_dir,
        kind,
        case_id,
        intent,
        returncode=result.returncode,
        started_at=started,
        ended_at=ended,
        output=result.stdout + result.stderr,
        environ=values,
    )
    if result.returncode:
        raise ToolFailure("PostgreSQL TEST provisioning failed")
    _write_provision_nonce(owner, str(intent["nonce"]))
    should_migrate = kind == "source" if migrate is None else migrate
    if should_migrate:
        owner_values = read_environment_file(owner / ".test.env")
        migration = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", SCHEMA_REVISION],
            cwd=SOURCE_ROOT,
            env=_migration_environment(values, owner_values),
            capture_output=True,
            text=True,
            check=False,
            timeout=900,
        )
        if migration.returncode:
            raise ToolFailure("source migration failed")
    receipt = record_creation_receipt(run_dir, kind, case_id, environ=values) if register else None
    return {
        "owner_kind": kind,
        "case_id": case_id,
        "owner": str(owner.resolve(strict=True)),
        "port": chosen,
        "migrated": should_migrate,
        "creation_receipt_sha256": (None if receipt is None else str(receipt["receipt_sha256"])),
    }


def _intent_matches(
    intent: CreationIntent,
    run_dir: Path,
    owner_kind: str,
    case_id: str | None,
    owner: Path,
    port: int,
) -> bool:
    return (
        intent.run_id == run_dir.name
        and intent.owner_kind == owner_kind
        and intent.case_id == case_id
        and intent.owner == str(owner)
        and intent.port == port
    )


def record_creation_receipt(
    run_dir_value: str | Path,
    owner_kind: str,
    case_id: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Bind one freshly provisioned TEST cluster to this run before any write."""
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    if owner_kind not in {"source", "target"}:
        raise ContractError("owner kind must be source or target")
    kind: Literal["source", "target"] = cast(Literal["source", "target"], owner_kind)
    owner = source_dir(run_dir) if owner_kind == "source" else target_dir(run_dir, case_id or "")
    fixed_source, fixed_target = fixed_ports_for_platform()
    fixed_port = fixed_source if owner_kind == "source" else fixed_target
    env_values, storage = validate_owner_environment(
        owner, fixed_port=fixed_port, expected_storage_parent=owner
    )
    del storage
    port = int(env_values["TS_DB_PORT"])
    intent = _load_creation_intent(run_dir, kind, case_id)
    if not _intent_matches(intent, run_dir, kind, case_id, owner, port):
        raise IntegrityFailure("creation intent does not bind this owner and port")
    cluster = _validate_cluster_path(owner)
    version_file = cluster / "PG_VERSION"
    if not version_file.is_file() or version_file.is_symlink():
        raise IntegrityFailure("cluster creation evidence is missing")
    result = _load_provision_result(run_dir, kind, case_id)
    if (
        result.get("intent_sha256") != intent.intent_sha256
        or result.get("nonce") != intent.nonce
        or result.get("returncode") != 0
        or result.get("owner") != str(owner.resolve(strict=True))
        or result.get("owner_kind") != kind
        or result.get("case_id") != case_id
    ):
        raise IntegrityFailure("provision result does not bind this intent")
    nonce_path = _nonce_path(cluster)
    if not nonce_path.is_file() or nonce_path.is_symlink():
        raise IntegrityFailure("provision nonce is missing")
    nonce = nonce_path.read_text(encoding="utf-8").strip()
    if nonce != intent.nonce:
        raise IntegrityFailure("provision nonce mismatch")
    try:
        provisioned_at = datetime.fromisoformat(str(result["ended_at"]))
    except (KeyError, ValueError) as exc:
        raise IntegrityFailure("provision result time is invalid") from exc
    if provisioned_at.tzinfo is None:
        raise IntegrityFailure("provision result time lacks timezone")
    admin_db = ConnectionSpec(
        host=env_values["TS_DB_HOST"],
        port=port,
        user=ADMIN_ROLE,
        password=_admin_password(owner),
        database=EXPECTED_DATABASE,
    )
    path = owner / "creation-receipt.json"
    with _connect(admin_db) as connection:
        identity = _server_identity(connection, cluster, ADMIN_ROLE)
        revision = _revision_or_empty(connection)
        if path.exists():
            old = load_creation_receipt(path)
            if (
                old.run_id != run_dir.name
                or old.owner_kind != kind
                or old.case_id != case_id
                or old.cluster != str(cluster)
                or old.system_identifier != identity["system_identifier"]
                or old.port != identity["port"]
                or old.intent_sha256 != intent.intent_sha256
            ):
                raise ContractError("creation receipt already binds different identity")
            _verify_provision_chain(run_dir, kind, case_id, intent, cluster, old)
            return old.model_dump(mode="json")
        receipt = CreationReceipt(
            receipt_version="t18a.creation@1",
            run_id=run_dir.name,
            owner_kind=kind,
            owner=str(owner.resolve(strict=True)),
            case_id=case_id,
            cluster=str(cluster),
            system_identifier=identity["system_identifier"],
            database=identity["database"],
            db_user=identity["db_user"],
            port=identity["port"],
            revision=revision,
            created_at=_now(),
            code_sha=git_head(),
            intent_sha256=intent.intent_sha256,
            provisioned_at=provisioned_at,
            provision_evidence={
                "provision_result_sha256": str(result["result_sha256"]),
                "nonce_sha256": hashlib.sha256(nonce.encode("utf-8")).hexdigest(),
                "pg_version_size": str(version_file.stat().st_size),
            },
            receipt_sha256="0" * 64,
        )
        digest = document_digest(receipt, exclude="receipt_sha256")
        receipt = receipt.model_copy(update={"receipt_sha256": digest})
        write_json_new(path, receipt)
        os.chmod(path, 0o600)
    active, consumed = _intent_names(kind, case_id)
    directory = control_dir(run_dir) / "creation-intents"
    if (directory / active).is_file():
        os.replace(directory / active, directory / consumed)
    return receipt.model_dump(mode="json")


def _revision_or_empty(connection: Any) -> str:
    value = connection.execute("SELECT to_regclass('public.alembic_version')").fetchone()
    if value is None or value[0] is None:
        return ""
    return _revision(connection)


def _verify_creation(
    target: SourceTarget,
    run_dir: Path,
    *,
    owner_kind: str,
    case_id: str | None,
    allow_revision_change: bool = False,
) -> CreationReceipt:
    path = target.owner_dir / "creation-receipt.json"
    receipt = load_creation_receipt(path)
    if (
        receipt.run_id != run_dir.name
        or receipt.owner_kind != owner_kind
        or receipt.case_id != case_id
        or receipt.owner != str(target.owner_dir.resolve(strict=True))
        or receipt.cluster != str(target.cluster_dir)
        or receipt.database != target.spec.database
        or receipt.port != target.spec.port
        or receipt.db_user != ADMIN_ROLE
        or receipt.intent_sha256 == "0" * 64
        or receipt.provisioned_at is None
        or not receipt.provision_evidence
    ):
        raise IntegrityFailure("creation receipt does not bind this runtime owner")
    intent = _load_creation_intent(run_dir, owner_kind, case_id)
    if (
        not _intent_matches(
            intent, run_dir, owner_kind, case_id, target.owner_dir, target.spec.port
        )
        or intent.intent_sha256 != receipt.intent_sha256
        or intent.created_at.timestamp() - 2 > receipt.provisioned_at.timestamp()
    ):
        raise IntegrityFailure("creation receipt lacks a valid pre-provision intent")
    version_file = target.cluster_dir / "PG_VERSION"
    if not version_file.is_file() or str(
        version_file.stat().st_size
    ) != receipt.provision_evidence.get("pg_version_size"):
        raise IntegrityFailure("creation receipt provision evidence changed")
    _verify_provision_chain(run_dir, owner_kind, case_id, intent, target.cluster_dir, receipt)
    with _connect(target.admin_db) as connection:
        identity = _server_identity(connection, target.cluster_dir, ADMIN_ROLE)
        revision = _revision_or_empty(connection)
    if (
        identity["system_identifier"] != receipt.system_identifier
        or identity["data_directory"] != receipt.cluster
        or identity["port"] != receipt.port
        or identity["database"] != receipt.database
    ):
        raise IntegrityFailure("connected cluster does not match creation receipt")
    if not allow_revision_change and revision != receipt.revision:
        raise IntegrityFailure("connected revision does not match creation receipt")
    return receipt


def _verify_creation_on(connection: Any, target: SourceTarget, receipt: CreationReceipt) -> None:
    identity = _server_identity(connection, target.cluster_dir, ADMIN_ROLE, expected_database=None)
    if (
        identity["system_identifier"] != receipt.system_identifier
        or identity["data_directory"] != receipt.cluster
        or identity["port"] != receipt.port
    ):
        raise IntegrityFailure("connection does not match creation receipt")


def _owner_target(run_dir: Path, *, owner: Path, fixed_port: int | None) -> SourceTarget:
    values, storage = validate_owner_environment(
        owner, fixed_port=fixed_port, expected_storage_parent=owner
    )
    password = values["TS_DB_PASSWORD"]
    return SourceTarget(
        run_dir=run_dir,
        owner_dir=owner,
        values=values,
        storage_root=storage,
        spec=ConnectionSpec(
            host=values["TS_DB_HOST"],
            port=int(values["TS_DB_PORT"]),
            user=EXPECTED_ROLE,
            password=password,
            database=EXPECTED_DATABASE,
        ),
        admin=ConnectionSpec(
            host=values["TS_DB_HOST"],
            port=int(values["TS_DB_PORT"]),
            user=ADMIN_ROLE,
            password=_admin_password(owner),
            database="postgres",
        ),
        admin_db=ConnectionSpec(
            host=values["TS_DB_HOST"],
            port=int(values["TS_DB_PORT"]),
            user=ADMIN_ROLE,
            password=_admin_password(owner),
            database=EXPECTED_DATABASE,
        ),
        cluster_dir=_validate_cluster_path(owner),
    )


def _server_identity(
    connection: Any,
    expected_data_directory: Path,
    expected_user: str,
    expected_database: str | None = EXPECTED_DATABASE,
) -> dict[str, Any]:
    row = connection.execute(
        """
        SELECT current_database(), current_user,
               current_setting('server_version_num')::int,
               (SELECT system_identifier::text FROM pg_control_system()),
               current_setting('data_directory'),
               inet_server_port()
        """
    ).fetchone()
    if row is None:
        raise IntegrityFailure("database identity unavailable")
    database, user, version, system_identifier, data_directory, port = row
    if expected_database is not None and database != expected_database:
        raise EnvironmentError("database identity mismatch")
    if user != expected_user:
        raise EnvironmentError("database role identity mismatch")
    if not 180000 <= int(version) < 190000:
        raise EnvironmentError("PostgreSQL 18 is required")
    try:
        actual = Path(str(data_directory)).resolve(strict=True)
    except OSError as exc:
        raise EnvironmentError("cluster data directory is unavailable") from exc
    expected = expected_data_directory.resolve(strict=True)
    if actual != expected:
        raise EnvironmentError("connected cluster is not the authorized one")
    return {
        "database": str(database),
        "db_user": str(user),
        "server_version_num": int(version),
        "system_identifier": str(system_identifier),
        "data_directory": str(actual),
        "port": int(port),
    }


def _revision(connection: Any) -> str:
    value = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    if value is None:
        raise EnvironmentError("migration revision is absent")
    return str(value[0])


def _identity_document(
    connection: Any,
    target: SourceTarget,
    *,
    expected_user: str,
    code_sha: str,
    revision: str,
) -> SourceIdentity:
    identity = _server_identity(connection, target.cluster_dir, expected_user)
    size = connection.execute("SELECT pg_database_size(current_database())").fetchone()
    return SourceIdentity(
        environment="TEST",
        database=identity["database"],
        db_user=identity["db_user"],
        server_version_num=identity["server_version_num"],
        system_identifier=identity["system_identifier"],
        data_directory=identity["data_directory"],
        port=identity["port"],
        revision=revision,
        code_sha=code_sha,
        database_bytes=int(size[0]) if size is not None else 0,
    )


def _stop_write(admin: Any) -> dict[str, Any]:
    admin.execute("ALTER ROLE ts_test NOLOGIN")
    login = admin.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='ts_test'").fetchone()
    if login != (False,):
        raise SessionFailure("application role is still login-capable")
    sessions = admin.execute(
        """
        SELECT pid, usename, application_name, state
        FROM pg_stat_activity
        WHERE backend_type='client backend' AND pid <> pg_backend_pid()
        ORDER BY pid
        """
    ).fetchall()
    if sessions:
        raise SessionFailure("unknown client session exists")
    prepared = admin.execute("SELECT count(*) FROM pg_prepared_xacts").fetchone()
    if prepared is None or int(prepared[0]) != 0:
        raise SessionFailure("prepared transaction exists")
    return {"nologin": True, "client_sessions": 0, "prepared_transactions": 0}


def _acl_output(root: Path, *arguments: str) -> tuple[int, str]:
    result = subprocess.run(
        ["icacls", str(root), *arguments],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    return result.returncode, result.stdout + result.stderr


def _windows_acl_evidence(root: Path) -> dict[str, Any]:
    code, output = _acl_output(root, "/T", "/C")
    if code != 0:
        raise IsolationFailure("CAS ACL cannot be read")
    if "DENY" in output.upper():
        raise IsolationFailure("CAS has a pre-existing deny ACL")
    user = os.environ.get("USERNAME") or os.environ.get("USER")
    if not user:
        raise IsolationFailure("local OS user is unavailable")
    rights = f"{user}:(OI)(CI)(WD,AD,WEA,WA,DE,DC)"
    code, applied = _acl_output(root, "/deny", rights, "/T", "/C", "/Q")
    if code != 0:
        raise IsolationFailure("CAS write ACL could not be applied")
    return {"platform": "windows", "user": user, "acl_before": output, "acl_applied": applied}


def _posix_modes(root: Path) -> dict[str, int]:
    modes: dict[str, int] = {".": root.stat().st_mode & 0o7777}
    for directory, names, files in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in names:
            candidate = base / name
            if candidate.is_symlink() or candidate.is_junction():
                raise IsolationFailure("CAS link is forbidden")
            modes[candidate.relative_to(root).as_posix()] = candidate.stat().st_mode & 0o7777
        for name in files:
            candidate = base / name
            if candidate.is_symlink() or candidate.is_junction():
                raise IsolationFailure("CAS link is forbidden")
            modes[candidate.relative_to(root).as_posix()] = candidate.stat().st_mode & 0o7777
    return modes


def _first_cas_file(root: Path) -> Path | None:
    for directory, names, files in os.walk(root, followlinks=False):
        del names
        for name in sorted(files):
            candidate = Path(directory) / name
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
    return None


def _isolation_probe(root: Path) -> dict[str, Any]:
    probe = root / f".t18a-write-probe-{uuid4()}"
    create_denied = False
    append_denied = False
    read_ok = False
    try:
        descriptor = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except PermissionError:
        create_denied = True
    else:
        os.close(descriptor)
        probe.unlink(missing_ok=True)
    existing = _first_cas_file(root)
    if existing is not None:
        try:
            with existing.open("ab"):
                append_denied = False
        except PermissionError:
            append_denied = True
        try:
            with existing.open("rb") as stream:
                stream.read(1)
            read_ok = True
        except PermissionError:
            read_ok = False
    else:
        append_denied = True
    if not create_denied or not append_denied or not read_ok:
        raise IsolationFailure("CAS write isolation could not be proven")
    return {"create_denied": create_denied, "append_denied": append_denied, "read_allowed": read_ok}


def isolate_cas(root: Path) -> dict[str, Any]:
    if not root.is_dir():
        raise IsolationFailure("CAS root does not exist")
    if os.name == "nt":
        evidence = _windows_acl_evidence(root)
    else:
        modes = _posix_modes(root)
        for relative, mode in modes.items():
            os.chmod(root / relative, mode & ~0o222)
        evidence = {"platform": "posix", "modes": modes}
    try:
        evidence["probe"] = _isolation_probe(root)
    except BaseException:
        try:
            restore_cas_isolation(root, evidence)
        except Exception:
            pass
        raise
    return evidence


def restore_cas_isolation(root: Path, evidence: Mapping[str, Any]) -> None:
    if os.name == "nt":
        user = str(evidence.get("user", ""))
        if user:
            _acl_output(root, "/remove:d", user, "/T", "/C", "/Q")
    else:
        modes = evidence.get("modes")
        if isinstance(modes, dict):
            for relative, mode in cast(dict[str, int], modes).items():
                target = root / relative
                if target.exists():
                    os.chmod(target, int(mode))


def _raise_cas_walk_error(error: OSError) -> None:
    raise IntegrityFailure("CAS directory enumeration failed") from error


def _hash_bounded_cas_member(path: Path, expected_size: int) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_size != expected_size:
            raise IntegrityFailure("CAS object changed before inventory hashing")
        remaining = expected_size
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise IntegrityFailure("CAS object shrank during inventory hashing")
            digest.update(chunk)
            remaining -= len(chunk)
        observed = path.lstat()
        if (
            not stat.S_ISREG(observed.st_mode)
            or getattr(observed, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not os.path.samestat(opened, observed)
            or (opened.st_size, opened.st_mtime_ns) != (observed.st_size, observed.st_mtime_ns)
        ):
            raise IntegrityFailure("CAS object changed during inventory hashing")
    return digest.hexdigest()


def _cas_inventory(
    root: Path, *, strict: bool = False, byte_limit: int | None = None
) -> tuple[list[CASObject], int]:
    if not root.exists():
        if strict:
            raise IntegrityFailure("CAS directory is missing")
        return [], 0
    objects: list[CASObject] = []
    total = 0
    onerror = _raise_cas_walk_error if strict else None
    for directory, names, files in os.walk(root, followlinks=False, onerror=onerror):
        base = Path(directory)
        for name in names:
            candidate = base / name
            if candidate.is_symlink() or candidate.is_junction():
                raise IntegrityFailure("CAS link is forbidden")
        for name in sorted(files):
            candidate = base / name
            if candidate.is_symlink() or candidate.is_junction():
                raise IntegrityFailure("CAS link is forbidden")
            relative = candidate.relative_to(root).as_posix()
            if CAS_KEY.fullmatch(relative) is None:
                raise IntegrityFailure("CAS contains an unknown object path")
            if strict and not is_regular_file(candidate):
                raise IntegrityFailure("CAS object must be a regular file")
            if byte_limit is None:
                digest = file_sha256(candidate)
                size = candidate.stat().st_size
            else:
                size = candidate.stat().st_size
                if total + size > byte_limit:
                    raise ContractError("maintenance CAS collection exceeds the caller byte limit")
                digest = _hash_bounded_cas_member(candidate, size)
            if relative.rsplit("/", 1)[-1] != digest:
                raise IntegrityFailure("CAS object digest mismatch")
            objects.append(CASObject(key=relative, sha256=digest, size=size))
            total += size
    objects.sort(key=lambda item: item.key)
    return objects, total


def _cas_inventory_digest(objects: Sequence[CASObject]) -> str:
    return canonical_digest([item.model_dump(mode="json") for item in objects])


def _copy_cas(
    source_root: Path,
    destination: Path,
    objects: Sequence[CASObject],
    *,
    fault: str | None = None,
    run_dir: Path | None = None,
    operation_id: str | None = None,
    exit_fn: Callable[[int], Any] | None = None,
    bound_member_size: bool = False,
) -> str:
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    for index, item in enumerate(objects, start=1):
        source = cas_object_path(source_root, item.key)
        target = cas_object_path(destination, item.key)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        digest = hashlib.sha256()
        size = 0
        with os.fdopen(descriptor, "wb") as output, source.open("rb") as input_stream:
            chunk_size = 1024 * 1024
            if bound_member_size:
                chunk_size = min(chunk_size, item.size + 1)
            while chunk := input_stream.read(chunk_size):
                size += len(chunk)
                if bound_member_size and size > item.size:
                    raise IntegrityFailure("CAS object grew beyond its inventoried size")
                digest.update(chunk)
                output.write(chunk)
                if bound_member_size:
                    chunk_size = min(chunk_size, item.size - size + 1)
            output.flush()
            os.fsync(output.fileno())
        if digest.hexdigest() != item.sha256 or size != item.size:
            raise IntegrityFailure("CAS copy mismatch")
        os.chmod(target, 0o400)
        if (
            fault == "DURING_CAS_COPY"
            and run_dir is not None
            and operation_id is not None
            and exit_fn is not None
        ):
            if index >= len(objects):
                raise ToolFailure("CAS copy completed before the in-progress boundary")
            _mark_boundary(
                run_dir,
                operation_id,
                "DURING_CAS_COPY",
                {
                    "in_progress": True,
                    "copied": index,
                    "total": len(objects),
                    "last_key": item.key,
                },
            )
            exit_fn(17)
    expected_total = sum(item.size for item in objects)
    copied, total = _cas_inventory(
        destination, byte_limit=expected_total if bound_member_size else None
    )
    if copied != list(objects) or total != expected_total:
        raise IntegrityFailure("CAS copy inventory mismatch")
    return _cas_inventory_digest(copied)


@dataclass(frozen=True)
class MaintenanceCASCollection:
    """Exact CAS bytes staged below one caller-admitted backup set."""

    identity: CASIdentity
    set_path: Path
    cas_path: Path
    objects: tuple[CASObject, ...]
    total_bytes: int
    inventory_sha256: str
    source_file_identity: str
    target_file_identity: str


def _directory_file_identity(path: Path) -> str:
    info = path.stat()
    return f"{info.st_dev}:{info.st_ino}"


def _directory_paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def _directory_identities_overlap(left: Path, right: Path) -> bool:
    left_identity, right_identity = _directory_file_identity(left), _directory_file_identity(right)
    return any(
        _directory_file_identity(parent) == left_identity for parent in (right, *right.parents)
    ) or any(_directory_file_identity(parent) == right_identity for parent in left.parents)


def _verify_directory_identity(path: Path, expected_identity: str, label: str) -> None:
    if (
        ensure_no_symlink(path, label) != path
        or not path.is_dir()
        or _directory_file_identity(path) != expected_identity
    ):
        raise IntegrityFailure(f"{label} identity changed during collection")


def collect_locked_maintenance_cas(
    identity: CASIdentity,
    set_path: str | Path,
    *,
    byte_limit: int,
) -> MaintenanceCASCollection:
    """Copy one admitted, already-closed CAS into ``<set_path>/cas``.

    The caller must already hold the CLOSED maintenance lock and must have
    admitted both ``identity`` and ``set_path``. This function neither reads
    the gate nor acquires a lock. It stages only the fixed ``cas`` member and
    never writes a manifest, completion marker, authorization or closure, and
    never publishes a set. Any failure leaves the target residue in place; a
    retry therefore cannot overwrite an earlier attempt.
    """
    if not isinstance(identity, CASIdentity):
        raise ContractError("maintenance CAS collection requires an admitted CAS identity")
    if isinstance(byte_limit, bool) or not isinstance(byte_limit, int) or byte_limit < 0:
        raise ContractError("maintenance CAS byte limit is invalid")
    candidate = Path(set_path)
    if not candidate.is_absolute():
        raise PathError("maintenance CAS staging set must be absolute")
    staging = ensure_no_symlink(candidate, "maintenance CAS staging set")
    if not staging.is_dir():
        raise PathError("maintenance CAS staging set must be a directory")

    try:
        source = verify_maintenance_cas(identity).root
    except ValueError as exc:
        raise IntegrityFailure("maintenance CAS source identity does not match") from exc
    if _directory_paths_overlap(source, staging):
        raise PathError("maintenance CAS source and staging set overlap")
    source_identity = identity.file_identity
    staging_identity = _directory_file_identity(staging)
    if _directory_identities_overlap(source, staging):
        raise PathError("maintenance CAS source and staging set physically overlap")

    target = staging / "cas"
    if target.exists() or target.is_symlink() or target.is_junction():
        raise ContractError("maintenance CAS staging target already exists")

    objects, total = _cas_inventory(source, strict=True, byte_limit=byte_limit)
    inventory_sha256 = _cas_inventory_digest(objects)

    _verify_directory_identity(source, source_identity, "maintenance CAS source")
    _verify_directory_identity(staging, staging_identity, "maintenance CAS staging set")
    try:
        os.mkdir(target, 0o700)
    except FileExistsError as exc:
        raise ContractError("maintenance CAS staging target already exists") from exc
    if target.is_symlink() or target.is_junction():
        raise PathError("maintenance CAS target links are forbidden")
    target_identity = _directory_file_identity(target)
    if target_identity == source_identity:
        raise PathError("maintenance CAS target aliases the source")

    _copy_cas(source, target, objects, bound_member_size=True)
    _verify_directory_identity(target, target_identity, "maintenance CAS target")

    try:
        verify_maintenance_cas(identity)
    except ValueError as exc:
        raise IntegrityFailure("maintenance CAS source identity changed during collection") from exc
    current_objects, current_total = _cas_inventory(source, strict=True, byte_limit=byte_limit)
    if current_objects != objects or current_total != total:
        raise IntegrityFailure("maintenance CAS source changed during collection")

    copied, copied_total = _cas_inventory(target, strict=True, byte_limit=byte_limit)
    if copied != objects:
        raise IntegrityFailure("maintenance CAS target inventory mismatch")
    if copied_total != total:
        raise IntegrityFailure("maintenance CAS target total size mismatch")
    if _cas_inventory_digest(copied) != inventory_sha256:
        raise IntegrityFailure("maintenance CAS target digest mismatch")
    _verify_directory_identity(source, source_identity, "maintenance CAS source")
    _verify_directory_identity(staging, staging_identity, "maintenance CAS staging set")
    _verify_directory_identity(target, target_identity, "maintenance CAS target")
    return MaintenanceCASCollection(
        identity=identity,
        set_path=staging,
        cas_path=target,
        objects=tuple(copied),
        total_bytes=copied_total,
        inventory_sha256=inventory_sha256,
        source_file_identity=source_identity,
        target_file_identity=target_identity,
    )


def _verify_read_only_role(admin: Any, app_admin: Any, role: str) -> None:
    attributes = admin.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
        "FROM pg_roles WHERE rolname=%s",
        (role,),
    ).fetchone()
    if attributes != (False, False, False, False, False):
        raise IntegrityFailure("read-only role has elevated attributes")
    memberships = admin.execute(
        """
        SELECT r.rolname, m.admin_option
        FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid
        WHERE m.member=(SELECT oid FROM pg_roles WHERE rolname=%s)
        """,
        (role,),
    ).fetchall()
    if memberships != [("pg_read_all_data", False)]:
        raise IntegrityFailure("read-only role has unexpected memberships")
    members = admin.execute(
        "SELECT count(*) FROM pg_auth_members "
        "WHERE roleid=(SELECT oid FROM pg_roles WHERE rolname=%s)",
        (role,),
    ).fetchone()
    if members != (0,):
        raise IntegrityFailure("other roles belong to the read-only role")
    writes = app_admin.execute(
        """
        SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%%' AND n.nspname NOT LIKE 'pg_temp%%'
          AND c.relkind IN ('r','p','v','m','S','f')
          AND (has_table_privilege(%s,c.oid,'INSERT')
               OR has_table_privilege(%s,c.oid,'UPDATE')
               OR has_table_privilege(%s,c.oid,'DELETE')
               OR has_table_privilege(%s,c.oid,'TRUNCATE'))
        """,
        (role, role, role, role),
    ).fetchone()
    if writes != (0,):
        raise IntegrityFailure("read-only role can write application tables")
    schema_create = app_admin.execute(
        """
        SELECT count(*) FROM pg_namespace n
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%%' AND n.nspname NOT LIKE 'pg_temp%%'
          AND has_schema_privilege(%s,n.oid,'CREATE')
        """,
        (role,),
    ).fetchone()
    if schema_create != (0,):
        raise IntegrityFailure("read-only role can create application objects")
    database_write = app_admin.execute(
        "SELECT has_database_privilege(%s,current_database(),'CREATE') "
        "OR has_database_privilege(%s,current_database(),'TEMP')",
        (role, role),
    ).fetchone()
    if database_write != (False,):
        raise IntegrityFailure("read-only role can create database objects")


def _create_read_role(admin: Any, app_admin: Any, role: str) -> str:
    password = secrets.token_urlsafe(36)
    exists = admin.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone()
    if exists is None:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        admin.execute(
            sql.SQL(
                "ALTER ROLE {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
            ).format(sql.Identifier(role))
        )
    else:
        _verify_read_only_role(admin, app_admin, role)
        admin.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
        )
    admin.execute(
        sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(sql.Identifier(role))
    )
    admin.execute(sql.SQL("GRANT pg_read_all_data TO {}").format(sql.Identifier(role)))
    app_admin.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(EXPECTED_DATABASE), sql.Identifier(role)
        )
    )
    _verify_read_only_role(admin, app_admin, role)
    return password


def _restrict_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "nt":
        user = os.environ.get("USERNAME") or os.environ.get("USER")
        if not user:
            raise EnvironmentError("local OS user is unavailable")
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if result.returncode != 0:
            raise EnvironmentError("control directory ACL could not be restricted")
    else:
        os.chmod(path, 0o700)


def _write_control(run_dir: Path, name: str, value: Mapping[str, Any]) -> Path:
    directory = control_dir(run_dir)
    _restrict_directory(directory)
    path = directory / name
    if path.exists() or path.is_symlink():
        raise ContractError("control file already exists")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(value, sort_keys=True))
        stream.flush()
        os.fsync(stream.fileno())
    return path


def _table_rows(connection: Any, query: str) -> list[dict[str, Any]]:
    cursor = connection.execute(query)
    columns = [description.name for description in cursor.description or ()]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _user_schemas(connection: Any) -> list[str]:
    rows = connection.execute(
        """
        SELECT nspname FROM pg_namespace
        WHERE nspname NOT IN ('pg_catalog','information_schema')
          AND NOT pg_catalog.starts_with(nspname::text, 'pg_toast')
          AND NOT pg_catalog.starts_with(nspname::text, 'pg_temp')
        ORDER BY nspname
        """
    ).fetchall()
    return [str(row[0]) for row in rows]


def _check_known_schemas(connection: Any, *, t18p_tls_overlay: bool = False) -> None:
    from trading_system.platform.recovery_contracts import ALLOWED_EXTRA_SCHEMA, DOMAIN_SCHEMAS

    for schema in _user_schemas(connection):
        if schema in DOMAIN_SCHEMAS or schema == ALLOWED_EXTRA_SCHEMA:
            continue
        if t18p_tls_overlay and schema == T18P_TLS_SCHEMA:
            continue
        raise ContractError("unknown user schema")
    public_objects = connection.execute(
        """
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','S','f','c')
        ORDER BY c.relname
        """
    ).fetchall()
    if any(str(row[0]) != "alembic_version" for row in public_objects):
        raise ContractError("public schema contains unknown objects")


def _check_t18p_tls_overlay(connection: Any) -> dict[str, Any]:
    """Accept only the exact T18 v2 sslinfo overlay installed in ``t18p_tls``.

    The approved transport asset creates the schema, revokes PUBLIC and the
    application roles, installs PostgreSQL 18's native sslinfo 1.2 extension
    and grants USAGE only to the NOLOGIN gate owner.  Its routines keep
    PostgreSQL's default EXECUTE grant (owner and PUBLIC), which the revoked
    schema USAGE makes inert.  Any other object, owner or privilege fails.
    """
    schemas = _table_rows(
        connection,
        """
        SELECT n.oid::bigint AS oid, pg_get_userbyid(n.nspowner) AS owner
        FROM pg_namespace n WHERE n.nspname = 't18p_tls'
        """,
    )
    if len(schemas) != 1:
        raise ContractError("t18p_tls overlay schema is missing or duplicated")
    if schemas[0]["owner"] != ADMIN_ROLE:
        raise ContractError("t18p_tls schema owner is not the provisioner")

    schema_acl = _table_rows(
        connection,
        """
        SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
               a.privilege_type AS privilege, a.is_grantable AS grantable
        FROM pg_namespace n
        CROSS JOIN LATERAL aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) AS a
        WHERE n.nspname = 't18p_tls'
        ORDER BY 1, 2
        """,
    )
    actual_schema_acl = {
        (str(row["grantee"]), str(row["privilege"]), bool(row["grantable"])) for row in schema_acl
    }
    if actual_schema_acl != _T18P_TLS_SCHEMA_ACL:
        raise ContractError("t18p_tls schema ACL is not the approved set")

    effective_access = _table_rows(
        connection,
        """
        SELECT gate.rolcanlogin, count(candidate.oid) = 4 AND count(*) FILTER (
            WHERE has_schema_privilege(candidate.oid, n.oid, 'USAGE, CREATE')
               OR pg_has_role(candidate.oid, gate.oid, 'MEMBER')
        ) = 0 AS restricted
        FROM pg_namespace n
        CROSS JOIN pg_roles gate
        LEFT JOIN pg_roles candidate
          ON candidate.rolname IN ('ts_test', 't18p_session', 't18p_observer', 't18p_operator')
        WHERE n.nspname = 't18p_tls' AND gate.rolname = 't18p_gate_owner'
        GROUP BY gate.rolcanlogin
        """,
    )
    if effective_access != [{"rolcanlogin": False, "restricted": True}]:
        raise ContractError("t18p_tls effective access is not restricted to the approved roles")

    extensions = _table_rows(
        connection,
        """
        SELECT e.extversion AS version, pg_get_userbyid(e.extowner) AS owner,
               n.nspname AS schema
        FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
        WHERE e.extname = 'sslinfo'
        """,
    )
    if len(extensions) != 1:
        raise ContractError("t18p_tls sslinfo extension is missing or duplicated")
    extension = extensions[0]
    if extension["schema"] != T18P_TLS_SCHEMA:
        raise ContractError("sslinfo extension is not installed in t18p_tls")
    if extension["owner"] != ADMIN_ROLE:
        raise ContractError("sslinfo extension owner is not the provisioner")
    if extension["version"] != T18P_TLS_EXTENSION_VERSION:
        raise ContractError("sslinfo extension version is not the approved version")

    members = _table_rows(
        connection,
        """
        SELECT d.classid::regclass::text AS class_name, p.proname AS name,
               pg_get_function_identity_arguments(p.oid) AS arguments,
               n.nspname AS schema, pg_get_userbyid(p.proowner) AS owner,
               l.lanname AS language, p.prosecdef AS security_definer,
               p.probin AS module, p.prosrc AS symbol,
               pg_get_function_result(p.oid) AS result,
               (p.prokind = 'f' AND p.proisstrict AND p.provolatile = 'v'
                    AND p.proparallel = 'r' AND NOT p.proleakproof
                    AND p.proconfig IS NULL AND p.pronargdefaults = 0
                    AND p.provariadic = 0 AND p.prosupport = 0) AS approved_execution
        FROM pg_depend d
        JOIN pg_extension e ON e.oid = d.refobjid
        LEFT JOIN pg_proc p ON d.classid = 'pg_proc'::regclass AND p.oid = d.objid
        LEFT JOIN pg_language l ON l.oid = p.prolang
        LEFT JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE e.extname = 'sslinfo' AND d.refclassid = 'pg_extension'::regclass
          AND d.deptype = 'e'
        ORDER BY p.proname, arguments
        """,
    )
    member_routines: set[tuple[str, str]] = set()
    for member in members:
        if member["class_name"] != "pg_proc":
            raise ContractError("sslinfo extension contains a non-routine member")
        if member["schema"] != T18P_TLS_SCHEMA:
            raise ContractError("sslinfo extension member is outside t18p_tls")
        if member["owner"] != ADMIN_ROLE:
            raise ContractError("sslinfo extension member owner is not the provisioner")
        if member["language"] != "c" or member["security_definer"] is not False:
            raise ContractError("sslinfo extension member is not a native C routine")
        if member["module"] != "$libdir/sslinfo":
            raise ContractError("sslinfo extension member is not the native module")
        if member["symbol"] != member["name"]:
            raise ContractError("sslinfo extension member symbol is not native")
        key = (str(member["name"]), str(member["arguments"]))
        if key not in _T18P_TLS_ROUTINES:
            raise ContractError("sslinfo extension members are not the approved natives")
        if member["approved_execution"] is not True or member["result"] != _T18P_TLS_RESULTS[key]:
            raise ContractError(
                "sslinfo routine execution attributes do not match the approved asset"
            )
        member_routines.add(key)
    if member_routines != _T18P_TLS_ROUTINES:
        raise ContractError("sslinfo extension members are not the approved natives")

    routines = _table_rows(
        connection,
        """
        SELECT p.proname AS name, pg_get_function_identity_arguments(p.oid) AS arguments
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 't18p_tls'
        ORDER BY p.proname, arguments
        """,
    )
    routine_keys = {(str(row["name"]), str(row["arguments"])) for row in routines}
    if routine_keys != _T18P_TLS_ROUTINES:
        raise ContractError("t18p_tls contains an unknown routine")

    routine_acl = _table_rows(
        connection,
        """
        SELECT p.proname AS name, pg_get_function_identity_arguments(p.oid) AS arguments,
               CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee,
               a.privilege_type AS privilege, a.is_grantable AS grantable
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) AS a
        WHERE n.nspname = 't18p_tls'
        ORDER BY p.proname, arguments, grantee, privilege
        """,
    )
    actual_routine_acl: dict[tuple[str, str], set[tuple[str, str, bool]]] = {}
    for entry in routine_acl:
        key = (str(entry["name"]), str(entry["arguments"]))
        actual_routine_acl.setdefault(key, set()).add(
            (str(entry["grantee"]), str(entry["privilege"]), bool(entry["grantable"]))
        )
    if actual_routine_acl != {key: set(_T18P_TLS_ROUTINE_ACL) for key in _T18P_TLS_ROUTINES}:
        raise ContractError("sslinfo routine ACL is not the approved default")

    others = _table_rows(
        connection,
        """
        SELECT d.classid::regclass::text AS kind, d.objid::bigint AS oid
        FROM pg_depend d
        JOIN pg_namespace n ON d.refclassid = 'pg_namespace'::regclass AND d.refobjid = n.oid
        WHERE n.nspname = 't18p_tls'
          AND d.classid NOT IN ('pg_proc'::regclass, 'pg_extension'::regclass)
        UNION ALL
        SELECT 'pg_extension' AS kind, e.oid::bigint AS oid
        FROM pg_extension e JOIN pg_namespace n ON e.extnamespace = n.oid
        WHERE n.nspname = 't18p_tls' AND e.extname <> 'sslinfo'
        """,
    )
    if others:
        raise ContractError("t18p_tls contains an unknown object")
    return {"name": T18P_TLS_EXTENSION, **extension}


_SEQUENCE_DATA_TYPES: frozenset[str] = frozenset({"smallint", "integer", "bigint"})
_SEQUENCE_DEFINITION_KEYS: tuple[str, ...] = (
    "schema",
    "name",
    "data_type",
    "start_value",
    "increment_by",
    "min_value",
    "max_value",
    "cache_size",
    "cycle",
    "owned_by_schema",
    "owned_by_relation",
    "owned_by_column",
    "owned_by_column_ordinal",
    "ownership_dependency_type",
)


def _sequence_definitions(connection: Any) -> list[dict[str, Any]]:
    """Read PostgreSQL sequence parameters and their column ownership.

    A sequence without an ``OWNED BY``/identity dependency is independent and
    reports every ``owned_by_*`` field as ``None``. Any sequence that appears
    twice in ``pg_depend``, that owns a missing or dropped column, or that
    depends on a non-table object fails closed; the caller never receives a
    partially attributed definition.
    """
    classes = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS name,
               s.seqrelid IS NOT NULL AS has_sequence_definition
        FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_sequence s ON s.seqrelid=c.oid
        WHERE c.relkind='S'
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND NOT pg_catalog.starts_with(n.nspname::text, 'pg_toast')
          AND NOT pg_catalog.starts_with(n.nspname::text, 'pg_temp')
        ORDER BY n.nspname, c.relname
        """,
    )
    parameters = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS name,
               format_type(s.seqtypid, NULL) AS data_type,
               s.seqstart AS start_value, s.seqincrement AS increment_by,
               s.seqmin AS min_value, s.seqmax AS max_value,
               s.seqcache AS cache_size, s.seqcycle AS cycle
        FROM pg_sequence s
        JOIN pg_class c ON c.oid=s.seqrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind='S'
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND NOT pg_catalog.starts_with(n.nspname::text, 'pg_toast')
          AND NOT pg_catalog.starts_with(n.nspname::text, 'pg_temp')
        ORDER BY n.nspname, c.relname
        """,
    )
    dependencies = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS name,
               tn.nspname AS owned_by_schema, tc.relname AS owned_by_relation,
               ta.attname AS owned_by_column, ta.attnum AS owned_by_column_ordinal,
               d.deptype AS ownership_dependency_type,
               d.refobjsubid AS reference_subid,
               tc.relkind AS owning_relation_kind,
               ta.attisdropped AS owning_column_dropped
        FROM pg_depend d
        JOIN pg_class c ON c.oid=d.objid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_class tc ON tc.oid=d.refobjid
        LEFT JOIN pg_namespace tn ON tn.oid=tc.relnamespace
        LEFT JOIN pg_attribute ta ON ta.attrelid=d.refobjid AND ta.attnum=d.refobjsubid
        WHERE d.classid='pg_class'::regclass AND d.objid=c.oid AND d.objsubid=0
          AND d.refclassid='pg_class'::regclass AND d.deptype IN ('a','i')
          AND c.relkind='S'
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND NOT pg_catalog.starts_with(n.nspname::text, 'pg_toast')
          AND NOT pg_catalog.starts_with(n.nspname::text, 'pg_temp')
        ORDER BY n.nspname, c.relname, d.deptype
        """,
    )

    class_keys = {(str(row["schema"]), str(row["name"])) for row in classes}
    parameter_keys = {(str(row["schema"]), str(row["name"])) for row in parameters}
    if len(class_keys) != len(classes) or len(parameter_keys) != len(parameters):
        raise IntegrityFailure("sequence catalog contains duplicate identities")
    if any(row["has_sequence_definition"] is not True for row in classes) or (
        class_keys != parameter_keys
    ):
        raise IntegrityFailure("pg_class sequences and pg_sequence definitions disagree")

    ownership: dict[tuple[str, str], dict[str, Any]] = {}
    for row in dependencies:
        key = (str(row["schema"]), str(row["name"]))
        if key not in parameter_keys:
            raise IntegrityFailure("sequence ownership dependency targets an unknown sequence")
        if key in ownership:
            raise IntegrityFailure("sequence has multiple ownership dependencies")
        reference_subid = row["reference_subid"]
        if type(reference_subid) is not int or reference_subid <= 0:
            raise IntegrityFailure("sequence ownership dependency does not reference a column")
        if row["owning_relation_kind"] not in ("r", "p"):
            raise IntegrityFailure("sequence ownership dependency does not reference a table")
        if row["owned_by_schema"] is None or row["owned_by_relation"] is None:
            raise IntegrityFailure("sequence ownership dependency relation is unreadable")
        if row["owning_column_dropped"] is not False or row["owned_by_column"] is None:
            raise IntegrityFailure("sequence ownership dependency column is missing or dropped")
        if (
            type(row["owned_by_column_ordinal"]) is not int
            or row["owned_by_column_ordinal"] != reference_subid
        ):
            raise IntegrityFailure("sequence ownership dependency column ordinal disagrees")
        dependency_type = row["ownership_dependency_type"]
        if dependency_type not in ("a", "i"):
            raise IntegrityFailure("sequence ownership dependency type is invalid")
        ownership[key] = {
            "owned_by_schema": str(row["owned_by_schema"]),
            "owned_by_relation": str(row["owned_by_relation"]),
            "owned_by_column": str(row["owned_by_column"]),
            "owned_by_column_ordinal": int(reference_subid),
            "ownership_dependency_type": dependency_type,
        }

    result: list[dict[str, Any]] = []
    for row in parameters:
        key = (str(row["schema"]), str(row["name"]))
        data_type = row["data_type"]
        if type(data_type) is not str or data_type not in _SEQUENCE_DATA_TYPES:
            raise IntegrityFailure("sequence definition data_type is invalid")
        numeric_values: dict[str, int] = {}
        for field_name in ("start_value", "increment_by", "min_value", "max_value", "cache_size"):
            value = row[field_name]
            if type(value) is not int:
                raise IntegrityFailure(f"sequence definition {field_name} is not an integer")
            numeric_values[field_name] = value
        cycle = row["cycle"]
        if type(cycle) is not bool:
            raise IntegrityFailure("sequence definition cycle flag is not a boolean")
        if (
            numeric_values["increment_by"] == 0
            or numeric_values["cache_size"] < 1
            or numeric_values["min_value"] > numeric_values["max_value"]
            or not (
                numeric_values["min_value"]
                <= numeric_values["start_value"]
                <= numeric_values["max_value"]
            )
        ):
            raise IntegrityFailure("sequence definition parameters are outside PostgreSQL bounds")
        record: dict[str, Any] = {
            "schema": key[0],
            "name": key[1],
            "data_type": data_type,
            **numeric_values,
            "cycle": cycle,
            "owned_by_schema": None,
            "owned_by_relation": None,
            "owned_by_column": None,
            "owned_by_column_ordinal": None,
            "ownership_dependency_type": None,
        }
        record.update(ownership.get(key, {}))
        result.append(record)
    return result


def schema_inventory(
    connection: Any,
    *,
    t18p_tls_overlay: bool = False,
    include_sequence_definitions: bool = False,
) -> dict[str, Any]:
    _check_known_schemas(connection, t18p_tls_overlay=t18p_tls_overlay)
    extension = _check_t18p_tls_overlay(connection) if t18p_tls_overlay else None
    schemas = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, pg_get_userbyid(n.nspowner) AS owner,
               n.nspacl::text AS acl
        FROM pg_namespace n
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname
        """,
    )
    relations = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS name, c.relkind AS kind,
               pg_get_userbyid(c.relowner) AS owner, c.relacl::text AS acl,
               c.relpersistence AS persistence
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
          AND c.relkind IN ('r','p','v','m','S','f','c')
        ORDER BY n.nspname, c.relname
        """,
    )
    columns = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS relation, a.attnum AS ordinal,
               a.attname AS name, format_type(a.atttypid, a.atttypmod) AS data_type,
               a.attnotnull AS not_null,
               pg_get_expr(d.adbin, d.adrelid) AS default_expression,
               a.attidentity AS identity, a.attgenerated AS generated,
               co.collname AS collation
        FROM pg_attribute a
        JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
        LEFT JOIN pg_collation co ON co.oid=a.attcollation
        WHERE a.attnum > 0 AND NOT a.attisdropped
          AND c.relkind IN ('r','p','v','m','f','c')
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname, c.relname, a.attnum
        """,
    )
    constraints = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS relation, con.conname AS name,
               con.contype AS kind, pg_get_constraintdef(con.oid, true) AS definition,
               con.condeferrable AS deferrable, con.condeferred AS deferred,
               con.convalidated AS validated
        FROM pg_constraint con
        JOIN pg_class c ON c.oid=con.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname, c.relname, con.conname
        """,
    )
    indexes = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, t.relname AS relation, i.relname AS name,
               pg_get_indexdef(x.indexrelid, 0, true) AS definition,
               x.indisunique AS is_unique, x.indisprimary AS is_primary,
               x.indisvalid AS is_valid
        FROM pg_index x
        JOIN pg_class i ON i.oid=x.indexrelid
        JOIN pg_class t ON t.oid=x.indrelid
        JOIN pg_namespace n ON n.oid=t.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname, t.relname, i.relname
        """,
    )
    triggers = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS relation, t.tgname AS name,
               pg_get_triggerdef(t.oid, true) AS definition, t.tgenabled AS enabled
        FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE NOT t.tgisinternal
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname, c.relname, t.tgname
        """,
    )
    routines = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, p.proname AS name,
               pg_get_function_identity_arguments(p.oid) AS arguments,
               pg_get_functiondef(p.oid) AS definition,
               l.lanname AS language, p.prosecdef AS security_definer,
               pg_get_userbyid(p.proowner) AS owner, p.proacl::text AS acl
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN pg_language l ON l.oid=p.prolang
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname, p.proname, arguments
        """,
    )
    views = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS name, pg_get_viewdef(c.oid, true) AS definition
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN ('v','m')
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname, c.relname
        """,
    )
    types = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, t.typname AS name, t.typtype AS kind,
               t.typcategory AS category,
               rn.nspname AS relation_schema, rc.relname AS relation_name,
               rc.relkind AS relation_kind,
               pg_get_userbyid(t.typowner) AS owner, t.typacl::text AS acl
        FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
        LEFT JOIN pg_class rc ON rc.oid=t.typrelid
        LEFT JOIN pg_namespace rn ON rn.oid=rc.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
          AND t.typelem=0 AND t.typtype IN ('b','c','d','e','r','m')
          AND t.typname NOT LIKE '\\_%'
        ORDER BY n.nspname, t.typname
        """,
    )
    inventory = {
        "schemas": schemas,
        "relations": relations,
        "columns": columns,
        "constraints": constraints,
        "indexes": indexes,
        "triggers": triggers,
        "routines": routines,
        "views": views,
        "types": types,
    }
    if include_sequence_definitions:
        inventory["sequence_definitions"] = _sequence_definitions(connection)
    if extension is not None:
        inventory["extensions"] = [extension]
    return inventory


def _normalize_database_acl(value: Any) -> str | None:
    """Remove only the exact per-side CONNECT grant for one recovery role."""
    if value is None:
        return None
    text_value = str(value).strip()
    if not (text_value.startswith("{") and text_value.endswith("}")):
        return text_value
    allowed = {
        f"{BACKUP_ROLE}=c/{EXPECTED_ROLE}",
        f"{VERIFY_ROLE}=c/{EXPECTED_ROLE}",
    }
    entries = [entry for entry in text_value[1:-1].split(",") if entry and entry not in allowed]
    return "{" + ",".join(entries) + "}"


def permission_inventory(
    connection: Any, *, normalize_legacy_database_acl: bool = True
) -> dict[str, Any]:
    database = _table_rows(
        connection,
        """
        SELECT current_database() AS database, pg_get_userbyid(datdba) AS owner, datacl::text AS acl
        FROM pg_database WHERE datname=current_database()
        """,
    )
    schemas = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, pg_get_userbyid(n.nspowner) AS owner, n.nspacl::text AS acl
        FROM pg_namespace n
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname
        """,
    )
    relations = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, c.relname AS name, c.relkind AS kind,
               pg_get_userbyid(c.relowner) AS owner, c.relacl::text AS acl
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
          AND c.relkind IN ('r','p','v','m','S')
        ORDER BY n.nspname, c.relname
        """,
    )
    routines = _table_rows(
        connection,
        """
        SELECT n.nspname AS schema, p.proname AS name,
               pg_get_function_identity_arguments(p.oid) AS arguments,
               pg_get_userbyid(p.proowner) AS owner, p.proacl::text AS acl
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname, p.proname, arguments
        """,
    )
    default_acls = _table_rows(
        connection,
        """
        SELECT pg_get_userbyid(d.defaclrole) AS owner,
               n.nspname AS schema, d.defaclobjtype AS object_type, d.defaclacl::text AS acl
        FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace
        ORDER BY n.nspname NULLS FIRST, d.defaclobjtype, pg_get_userbyid(d.defaclrole)
        """,
    )
    if normalize_legacy_database_acl:
        for row in database:
            row["acl"] = _normalize_database_acl(row.get("acl"))
    return {
        "database": database,
        "schemas": schemas,
        "relations": relations,
        "routines": routines,
        "default_acls": default_acls,
    }


def _table_list(connection: Any) -> list[tuple[str, str]]:
    rows = connection.execute(
        """
        SELECT n.nspname, c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN ('r','p')
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND NOT pg_catalog.starts_with(n.nspname::text, 'pg_toast')
          AND NOT pg_catalog.starts_with(n.nspname::text, 'pg_temp')
        ORDER BY n.nspname, c.relname
        """
    ).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


def table_content(connection: Any, schema: str, table: str) -> dict[str, Any]:
    identifier = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
    count = connection.execute(sql.SQL("SELECT count(*) FROM {}").format(identifier)).fetchone()
    digest = hashlib.sha256()
    digest.update(f"{int(count[0])}\n".encode())
    query = sql.SQL(
        "COPY (SELECT row_to_json(t)::text FROM {} t "
        'ORDER BY (row_to_json(t)::text) COLLATE "C") TO STDOUT'
    ).format(identifier)
    with connection.cursor().copy(query) as copy:
        for chunk in copy:
            digest.update(bytes(chunk))
    return {"count": int(count[0]), "sha256": digest.hexdigest()}


def content_inventory(connection: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for schema, table in _table_list(connection):
        result[f"{schema}.{table}"] = table_content(connection, schema, table)
    return result


def sequence_inventory(connection: Any) -> dict[str, Any]:
    rows = connection.execute(
        """
        SELECT n.nspname, c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind='S'
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        ORDER BY n.nspname, c.relname
        """
    ).fetchall()
    result: dict[str, Any] = {}
    for schema, name in rows:
        identifier = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(name))
        value = connection.execute(
            sql.SQL("SELECT last_value, is_called FROM {}").format(identifier)
        ).fetchone()
        if value is None:
            raise IntegrityFailure("sequence state is unreadable")
        result[f"{schema}.{name}"] = {"last_value": int(value[0]), "is_called": bool(value[1])}
    return result


@dataclass(frozen=True)
class PersonalSourceDocuments:
    """The four in-memory documents from one verified personal source snapshot."""

    schema: dict[str, Any]
    content: dict[str, Any]
    sequences: dict[str, Any]
    permissions: dict[str, Any]


_PERSONAL_OUTPUT_CONTEXT = (
    ("SET LOCAL search_path = pg_catalog, pg_temp", "pg_catalog, pg_temp"),
    ("SET LOCAL row_security = off", "off"),
)
_PERSONAL_OUTPUT_FORMAT = (
    ("SET LOCAL TIME ZONE 'UTC'", "UTC"),
    ("SET LOCAL DateStyle = 'ISO, YMD'", "ISO, YMD"),
    ("SET LOCAL IntervalStyle = 'postgres'", "postgres"),
    ("SET LOCAL extra_float_digits = 3", "3"),
    ("SET LOCAL bytea_output = 'hex'", "hex"),
    ("SET LOCAL client_encoding = 'UTF8'", "UTF8"),
)


def _personal_source_transaction(connection: psycopg.Connection[Any]) -> tuple[str, str]:
    row = connection.execute(
        "SELECT pg_catalog.current_setting('transaction_read_only'), "
        "pg_catalog.current_setting('transaction_isolation')"
    ).fetchone()
    if row is None or len(row) != 2:
        raise ContractError("personal source transaction settings are unavailable")
    return str(row[0]), str(row[1])


def _personal_row_security(connection: psycopg.Connection[Any]) -> str:
    row = connection.execute("SELECT pg_catalog.current_setting('row_security')").fetchone()
    if row is None or len(row) != 1:
        raise IntegrityFailure("personal recovery row_security setting is unavailable")
    return str(row[0])


def _verify_personal_source_identity(
    connection: psycopg.Connection[Any], expected_role: str, expected_database_oid: int
) -> None:
    row = connection.execute(
        """
        SELECT current_user, session_user, pg_catalog.current_database(),
               pg_catalog.host(pg_catalog.inet_server_addr()), pg_catalog.inet_server_port(),
               (SELECT oid FROM pg_catalog.pg_database
                WHERE datname = pg_catalog.current_database())
        """
    ).fetchone()
    if row is None or len(row) != 6:
        raise EnvironmentError("personal source identity is unavailable")
    current_user, session_user, database, host, port, database_oid = row
    if current_user != session_user:
        raise EnvironmentError("personal source current/session identity mismatch")
    if current_user != expected_role:
        raise EnvironmentError("personal source role differs from the designated identity")
    if database != TEST_DATABASE:
        raise EnvironmentError("personal source is not the dedicated TEST database")
    if host != TEST_HOST or port != TEST_PORT:
        raise EnvironmentError("personal source is not the dedicated 127.0.0.1:63371 endpoint")
    if database_oid != expected_database_oid:
        raise EnvironmentError("personal source database oid differs from the designated oid")


def _verify_personal_source_revision(
    connection: psycopg.Connection[Any], expected_revision: str
) -> None:
    rows = connection.execute("SELECT version_num FROM public.alembic_version").fetchall()
    if len(rows) != 1 or len(rows[0]) != 1:
        raise EnvironmentError("personal source requires exactly one alembic revision")
    observed = rows[0][0]
    if not isinstance(observed, str) or observed != expected_revision:
        raise EnvironmentError("personal source revision differs from the designated revision")


def _require_supported_personal_data_objects(
    connection: psycopg.Connection[Any], *, location: Literal["source", "target"]
) -> None:
    row = connection.execute("""
        SELECT EXISTS (
            SELECT 1 FROM pg_catalog.pg_class AS relation
            JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname NOT IN ('pg_catalog', 'information_schema')
              AND NOT pg_catalog.starts_with(namespace.nspname::text, 'pg_toast')
              AND NOT pg_catalog.starts_with(namespace.nspname::text, 'pg_temp')
              AND (relation.relkind IN ('m', 'f')
                   OR relation.relrowsecurity OR relation.relforcerowsecurity
                   OR EXISTS (SELECT 1 FROM pg_catalog.pg_policy
                              WHERE polrelid = relation.oid)
                   OR EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
                              WHERE attrelid = relation.oid AND attacl IS NOT NULL))
        )
    """).fetchone()
    if row is None or row[0] is not False:
        raise ContractError(
            f"personal {location} contains unsupported data relations or permissions"
        )


def collect_personal_source_documents(
    connection: psycopg.Connection[Any],
    *,
    expected_role: str,
    expected_database_oid: int,
    expected_revision: str,
) -> PersonalSourceDocuments:
    """Collect the four personal v2 source documents from the closed boundary.

    The caller owns, authenticates and closes ``connection``; this function
    never creates a connection, begins or commits a transaction, or writes a
    file.  The caller must already hold an active REPEATABLE READ, READ ONLY
    transaction.  The endpoint, database and one supported Alembic revision
    must match the dedicated personal source, while the login identity is the
    caller's independently designated role.

    The caller holds the CLOSED coordination barrier. A database snapshot
    alone does not freeze sequences.

    ``row_security=off`` is fixed inside that transaction and verified.  Any
    PostgreSQL error that can hide rows then aborts collection instead of
    returning a partial document.  This is not a CLOSED-gate, lock, role-grant,
    TLS or physical-cluster check and it does not make a RecoverySet or a PASS.
    """
    if not isinstance(expected_role, str) or not expected_role.strip():
        raise ContractError("a caller-designated personal source role is required")
    if (
        isinstance(expected_database_oid, bool)
        or not isinstance(expected_database_oid, int)
        or expected_database_oid <= 0
    ):
        raise ContractError("a positive caller-designated database oid is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported personal source revision is required")
    if getattr(connection, "autocommit", None) is not False:
        raise ContractError("a non-autocommit psycopg connection is required")
    info = getattr(connection, "info", None)
    if info is None or info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
        raise ContractError("an active PostgreSQL transaction is required")
    read_only, isolation = _personal_source_transaction(connection)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only transaction is required")

    _verify_personal_source_identity(connection, expected_role, expected_database_oid)

    # The shared inventory SQL assumes built-in catalog names and functions.
    for command, _ in _PERSONAL_OUTPUT_CONTEXT:
        connection.execute(command)
    if _personal_row_security(connection) != "off":
        raise IntegrityFailure("personal source row_security=off is not effective")
    _verify_personal_source_revision(connection, expected_revision)
    _require_supported_personal_data_objects(connection, location="source")
    for command, _ in _PERSONAL_OUTPUT_FORMAT:
        connection.execute(command)
    try:
        schema = schema_inventory(
            connection, t18p_tls_overlay=True, include_sequence_definitions=True
        )
        content = content_inventory(connection)
        sequences = sequence_inventory(connection)
        permissions = permission_inventory(connection, normalize_legacy_database_acl=False)
    except psycopg.Error as exc:
        raise IntegrityFailure("personal source inventory is incomplete") from exc
    if _personal_row_security(connection) != "off":
        raise IntegrityFailure("personal source row_security changed during collection")
    return PersonalSourceDocuments(
        schema=schema,
        content=content,
        sequences=sequences,
        permissions=permissions,
    )


_PERSONAL_TARGET_SYSTEM_SCHEMAS = frozenset(
    {"pg_catalog", "information_schema", "public", "pg_toast"}
)
# PostgreSQL 18 reserves lower OIDs for bootstrap and initdb objects.
_PG18_FIRST_NORMAL_OID = 16384
_TARGET_DIRECTORY_IDENTITY = re.compile(r"[0-9]+:[0-9]+")


@dataclass(frozen=True)
class PersonalTargetObservation:
    """Read-only catalog facts from one designated, empty target database.

    The value is not creation evidence, an empty-CAS or physical-resource
    proof, a restore authorization, or a PASS.  The empty CAS, creation
    receipt, PGDATA directory/ACL/budget and source recoverability remain
    independent outer checks.
    """

    database: str
    database_oid: int
    role: str
    system_identifier: str
    data_directory: str
    host: str
    port: int
    server_version_num: int
    system_schemas: tuple[str, ...]
    extensions: tuple[str, ...]
    empty_database: Literal[True] = True
    clean_qualified: Literal[False] = False


@dataclass(frozen=True)
class PersonalTargetStorageObservation:
    """Read-only disk facts from the fixed P3 target root.

    The value is not creation evidence, a clean-target qualification, a SQL
    empty-database or ACL/budget proof, a restore authorization, or a PASS.
    The creation receipt, trusted original and source recoverability remain
    independent outer checks.
    """

    intent_sha256: str
    resource_incarnation: str
    root: str
    pgdata: str
    cas_root: str
    root_file_identity: str
    pgdata_file_identity: str
    cas_file_identity: str
    cas_nonce: str
    pg_version: Literal[18] = 18
    cas_object_count: Literal[0] = 0
    cas_total_bytes: Literal[0] = 0
    empty_cas: Literal[True] = True
    clean_qualified: Literal[False] = False


def _personal_target_transaction(connection: psycopg.Connection[Any]) -> tuple[str, str]:
    row = connection.execute(
        "SELECT pg_catalog.current_setting('transaction_read_only'), "
        "pg_catalog.current_setting('transaction_isolation')"
    ).fetchone()
    if row is None or len(row) != 2:
        raise ContractError("personal target transaction settings are unavailable")
    return str(row[0]), str(row[1])


def _verify_personal_target_draft(
    intent: PersonalTargetCreationIntent, expected: ResourceIdentity
) -> None:
    try:
        intent = PersonalTargetCreationIntent.model_validate_json(
            canonical_bytes(intent.model_dump(mode="json"))
        )
    except ValidationError as exc:
        raise ContractError("creation intent violates its contract") from exc
    if intent.intent_sha256 != document_digest(intent, exclude="intent_sha256"):
        raise IntegrityFailure("creation intent digest mismatch")
    target = intent.target
    if expected.incarnation != target.nonce:
        raise ContractError("target resource incarnation differs from the creation draft nonce")
    if (expected.cluster.host, expected.cluster.port) != (target.host, target.port):
        raise ContractError("target resource endpoint differs from the creation draft")
    if PureWindowsPath(expected.cluster.data_directory) != PureWindowsPath(target.pgdata):
        raise ContractError("target resource data directory differs from the creation draft")
    if expected.database.name != target.database:
        raise ContractError("target resource database differs from the creation draft")
    if PureWindowsPath(expected.cas.root) != PureWindowsPath(target.cas_root):
        raise ContractError("target resource CAS root differs from the creation draft")
    validate_personal_target_separation(intent.source.resource, expected)


def _personal_target_identity(
    connection: psycopg.Connection[Any],
    *,
    expected: ResourceIdentity,
    expected_role: str,
    expected_database_oid: int,
) -> dict[str, Any]:
    try:
        row = connection.execute(
            """
            SELECT current_user, session_user, pg_catalog.current_database(),
                   pg_catalog.host(pg_catalog.inet_server_addr()),
                   pg_catalog.inet_server_port(),
                   (SELECT oid FROM pg_catalog.pg_database
                    WHERE datname = pg_catalog.current_database()),
                   pg_catalog.current_setting('server_version_num')::int
            """
        ).fetchone()
    except psycopg.Error as exc:
        raise EnvironmentError("personal target identity is unavailable") from exc
    if row is None or len(row) != 7:
        raise EnvironmentError("personal target identity is unavailable")
    (
        current_user,
        session_user,
        database,
        host,
        port,
        database_oid,
        server_version_num,
    ) = row
    if current_user != session_user:
        raise EnvironmentError("personal target current/session identity mismatch")
    if current_user != expected_role:
        raise EnvironmentError("personal target role differs from the designated identity")
    if current_user == expected.database.app_role:
        raise EnvironmentError("personal target read identity cannot be the application role")
    if database != TEST_DATABASE or database != expected.database.name:
        raise EnvironmentError("personal target is not the dedicated TEST database")
    if (host, port) != (TEST_HOST, PERSONAL_TARGET_PORT):
        raise EnvironmentError("personal target is not the dedicated 127.0.0.1:63372 endpoint")
    if (host, port) != (expected.cluster.host, expected.cluster.port):
        raise EnvironmentError("personal target endpoint differs from the admitted resource")
    if database_oid != expected_database_oid or database_oid != expected.database.oid:
        raise EnvironmentError("personal target database oid differs from the designated oid")
    if not isinstance(server_version_num, int) or not 180000 <= server_version_num < 190000:
        raise EnvironmentError("PostgreSQL 18 is required")
    try:
        physical = connection.execute("""
            SELECT system_identifier::text, pg_catalog.current_setting('data_directory')
            FROM pg_catalog.pg_control_system()
        """).fetchone()
    except psycopg.Error as exc:
        raise EnvironmentError("personal target physical identity is unavailable") from exc
    if physical is None or len(physical) != 2:
        raise EnvironmentError("personal target physical identity is unavailable")
    system_identifier, data_directory = physical
    if (
        not isinstance(system_identifier, str)
        or system_identifier != expected.cluster.system_identifier
    ):
        raise EnvironmentError(
            "personal target cluster identity differs from the admitted resource"
        )
    if (
        not isinstance(data_directory, str)
        or PureWindowsPath(data_directory) != PERSONAL_TARGET_PGDATA
    ):
        raise EnvironmentError("personal target data directory is not the approved P3 PGDATA")
    if PureWindowsPath(data_directory) != PureWindowsPath(expected.cluster.data_directory):
        raise EnvironmentError("personal target data directory differs from the admitted resource")
    return {
        "database": database,
        "database_oid": database_oid,
        "role": current_user,
        "system_identifier": system_identifier,
        "data_directory": data_directory,
        "host": host,
        "port": port,
        "server_version_num": server_version_num,
    }


def _personal_target_schemas(connection: psycopg.Connection[Any]) -> tuple[str, ...]:
    try:
        rows = connection.execute(
            "SELECT pg_catalog.pg_namespace.nspname FROM pg_catalog.pg_namespace "
            "ORDER BY pg_catalog.pg_namespace.nspname"
        ).fetchall()
    except psycopg.Error as exc:
        raise IntegrityFailure("personal target schema inventory is unavailable") from exc
    names: list[str] = []
    for row in rows:
        if len(row) != 1 or not isinstance(row[0], str):
            raise IntegrityFailure("personal target schema inventory is invalid")
        names.append(row[0])
    if any(name not in _PERSONAL_TARGET_SYSTEM_SCHEMAS for name in names):
        raise ContractError("target database has an application schema")
    if not _PERSONAL_TARGET_SYSTEM_SCHEMAS.issubset(names):
        raise ContractError("target database lacks a default system schema")
    return tuple(names)


def _require_empty_personal_target_catalog(
    connection: psycopg.Connection[Any],
) -> tuple[str, ...]:
    try:
        relations = connection.execute(
            f"""
            SELECT relation.oid
            FROM pg_catalog.pg_class AS relation
            WHERE relation.oid >= {_PG18_FIRST_NORMAL_OID}::oid LIMIT 1
            """
        ).fetchall()
        routines = connection.execute(
            f"""
            SELECT routine.oid
            FROM pg_catalog.pg_proc AS routine
            WHERE routine.oid >= {_PG18_FIRST_NORMAL_OID}::oid LIMIT 1
            """
        ).fetchall()
        types = connection.execute(
            f"""
            SELECT data_type.oid
            FROM pg_catalog.pg_type AS data_type
            WHERE data_type.oid >= {_PG18_FIRST_NORMAL_OID}::oid LIMIT 1
            """
        ).fetchall()
        extensions = connection.execute(
            "SELECT e.extname, e.extversion, n.nspname, e.extrelocatable, e.oid "
            "FROM pg_catalog.pg_extension AS e "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid=e.extnamespace ORDER BY e.extname"
        ).fetchall()
        default_acls = connection.execute(
            "SELECT count(*) FROM pg_catalog.pg_default_acl"
        ).fetchone()
        extra_objects = connection.execute(f"""
            SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_largeobject_metadata)
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_event_trigger)
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_publication)
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_subscription WHERE subdbid = (
                    SELECT oid FROM pg_catalog.pg_database
                    WHERE datname = pg_catalog.current_database()
                ))
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_foreign_server)
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_foreign_data_wrapper)
                OR EXISTS (SELECT 1 FROM pg_catalog.pg_depend
                           WHERE objid >= {_PG18_FIRST_NORMAL_OID}::oid)
        """).fetchone()
    except psycopg.Error as exc:
        raise IntegrityFailure("personal target catalog inventory is incomplete") from exc
    if relations:
        raise ContractError("target database has application relations")
    if routines:
        raise ContractError("target database has application functions")
    if types:
        raise ContractError("target database has application types")
    extension_names: list[str] = []
    for row in extensions:
        if len(row) != 5 or not isinstance(row[4], int):
            raise IntegrityFailure("personal target extension inventory is invalid")
        if tuple(row[:4]) != ("plpgsql", "1.0", "pg_catalog", False) or not (
            0 < row[4] < _PG18_FIRST_NORMAL_OID
        ):
            raise ContractError("target database has a non-default extension")
        extension_names.append(row[0])
    if extension_names != ["plpgsql"]:
        raise ContractError("target database lacks its default plpgsql extension")
    if default_acls is None or len(default_acls) != 1:
        raise IntegrityFailure("personal target default privilege inventory is invalid")
    if default_acls[0] != 0:
        raise ContractError("target database has default privileges")
    if extra_objects is None or len(extra_objects) != 1:
        raise IntegrityFailure("personal target unscoped catalog inventory is invalid")
    if extra_objects[0] is not False:
        raise ContractError("target database has non-template catalog objects")
    return tuple(extension_names)


def observe_personal_target(
    connection: psycopg.Connection[Any],
    *,
    intent: PersonalTargetCreationIntent,
    expected: ResourceIdentity,
    expected_role: str,
    expected_database_oid: int,
) -> PersonalTargetObservation:
    """Observe one independently admitted P3 target inside a read-only snapshot.

    The caller owns, authenticates and closes ``connection``; this function
    never creates a connection, begins or commits a transaction, changes a
    role, writes a file, or starts provision or restore.  The caller must
    already hold an active REPEATABLE READ, READ ONLY transaction and must
    have loaded ``intent`` against its pinned source manifest.

    The target endpoint is fixed to the approved TEST ``127.0.0.1:63372``
    PGDATA.  The actual current/session identity, database name and oid,
    ``pg_catalog.pg_control_system()`` system identifier and current
    ``data_directory`` are compared with ``expected`` and the separate
    designated role and oid.  That role must be allowed to execute
    ``pg_catalog.pg_control_system()``; without the grant the identity query
    fails closed.  The catalog must contain only PostgreSQL 18 default system
    schemas, the default ``public`` schema and the default ``plpgsql``
    extension; any other schema, relation, routine, type, extension or
    default privilege rejects the observation.

    No application table is consulted for identity.  The empty CAS, creation
    receipt, PGDATA physical directory/ACL/budget and source recoverability
    are not verified here, so this is neither a full target qualification nor
    a restore authorization.
    """
    if not isinstance(intent, PersonalTargetCreationIntent):
        raise ContractError("a personal target creation draft is required")
    if not isinstance(expected, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    if not isinstance(expected_role, str) or not expected_role.strip():
        raise ContractError("a caller-designated personal target role is required")
    if (
        isinstance(expected_database_oid, bool)
        or not isinstance(expected_database_oid, int)
        or expected_database_oid <= 0
    ):
        raise ContractError("a positive caller-designated database oid is required")
    if getattr(connection, "autocommit", None) is not False:
        raise ContractError("a non-autocommit psycopg connection is required")
    info = getattr(connection, "info", None)
    if info is None or info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
        raise ContractError("an active PostgreSQL transaction is required")
    read_only, isolation = _personal_target_transaction(connection)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only transaction is required")

    _verify_personal_target_draft(intent, expected)
    identity = _personal_target_identity(
        connection,
        expected=expected,
        expected_role=expected_role,
        expected_database_oid=expected_database_oid,
    )
    system_schemas = _personal_target_schemas(connection)
    extensions = _require_empty_personal_target_catalog(connection)
    return PersonalTargetObservation(
        database=identity["database"],
        database_oid=identity["database_oid"],
        role=identity["role"],
        system_identifier=identity["system_identifier"],
        data_directory=identity["data_directory"],
        host=identity["host"],
        port=identity["port"],
        server_version_num=identity["server_version_num"],
        system_schemas=system_schemas,
        extensions=extensions,
    )


def _personal_target_pg_version(pgdata: Path) -> Literal[18]:
    version = pgdata / "PG_VERSION"
    try:
        named = version.lstat()
        if not stat.S_ISREG(named.st_mode) or (
            getattr(named, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise IntegrityFailure("target PG_VERSION must be a regular file")
        with version.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(named, opened):
                raise IntegrityFailure("target PG_VERSION identity changed")
            raw = stream.read(17)
            observed = version.lstat()
            if (
                not stat.S_ISREG(observed.st_mode)
                or getattr(observed, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not os.path.samestat(opened, observed)
                or (opened.st_size, opened.st_mtime_ns) != (observed.st_size, observed.st_mtime_ns)
            ):
                raise IntegrityFailure("target PG_VERSION changed during read")
    except FileNotFoundError as exc:
        raise IntegrityFailure("target PG_VERSION must be a regular file") from exc
    except OSError as exc:
        raise IntegrityFailure("target PG_VERSION cannot be read") from exc
    if len(raw) > 16 or raw not in (b"18", b"18\n", b"18\r\n"):
        raise IntegrityFailure("target PG_VERSION is not exactly 18")
    return 18


def _reject_personal_target_storage_crossing(
    targets: Sequence[tuple[str, Path]],
    references: Sequence[tuple[str, Path]],
) -> None:
    for target_label, target in targets:
        for reference_label, reference in references:
            if _directory_paths_overlap(target, reference):
                raise PathError(f"{target_label} overlaps {reference_label}")
            if _directory_identities_overlap(target, reference):
                raise PathError(f"{target_label} physically overlaps {reference_label}")


def observe_personal_target_storage(
    *,
    intent: PersonalTargetCreationIntent,
    expected: ResourceIdentity,
    expected_root_identity: str,
    expected_pgdata_identity: str,
    backup_staging: str | Path,
) -> PersonalTargetStorageObservation:
    """Observe only the fixed P3 target root, PGDATA and empty CAS on disk.

    The caller supplies a draft already loaded against its pinned source, the
    admitted target resource identity, and independently pinned physical
    identities for the target root and PGDATA.  The creation receipt and trusted
    originals remain outer inputs.  This function reads no database, opens no
    connection, changes no file, and creates no directory.

    The target root, PGDATA and CAS root are fixed to the approved P3 paths.
    Links, junctions, identity drift, path or physical-ancestor crossings
    between the target resources and the source PGDATA/CAS or independent
    backup staging, a ``PG_VERSION`` other than exactly 18, a CAS root that
    differs from the admitted file identity, and any CAS object or nonempty
    CAS total reject the observation.  The admitted CAS nonce is returned, but
    no on-disk nonce file is asserted.

    The value is not creation evidence, a clean-target qualification, an
    empty-database/ACL/budget/approval proof, a restore authorization, or a
    PASS.
    """
    if not isinstance(intent, PersonalTargetCreationIntent):
        raise ContractError("a personal target creation draft is required")
    if not isinstance(expected, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    for label, identity in (("root", expected_root_identity), ("PGDATA", expected_pgdata_identity)):
        if not isinstance(identity, str) or _TARGET_DIRECTORY_IDENTITY.fullmatch(identity) is None:
            raise ContractError(f"a controlled target {label} physical identity is required")
    if not isinstance(backup_staging, (str, Path)):
        raise ContractError("an independent backup staging path is required")

    _verify_personal_target_draft(intent, expected)
    target = intent.target
    if (
        PureWindowsPath(target.root) != PERSONAL_TARGET_ROOT
        or PureWindowsPath(target.pgdata) != PERSONAL_TARGET_PGDATA
        or PureWindowsPath(target.cas_root) != PERSONAL_TARGET_CAS_ROOT
    ):
        raise ContractError("creation draft does not use the approved P3 target paths")
    if (
        PureWindowsPath(expected.cluster.data_directory) != PERSONAL_TARGET_PGDATA
        or PureWindowsPath(expected.cas.root) != PERSONAL_TARGET_CAS_ROOT
    ):
        raise ContractError("admitted target resource does not use the approved P3 paths")

    root_candidate = Path(PERSONAL_TARGET_ROOT.as_posix())
    root = ensure_no_symlink(root_candidate, "personal target root")
    if root != root_candidate or not root.is_dir():
        raise PathError("personal target root must be the approved directory")
    root_identity = _directory_file_identity(root)
    if root_identity != expected_root_identity:
        raise IntegrityFailure("personal target root identity differs from the controlled root")

    pgdata_candidate = Path(PERSONAL_TARGET_PGDATA.as_posix())
    pgdata = ensure_no_symlink(pgdata_candidate, "personal target PGDATA")
    if pgdata != pgdata_candidate or not pgdata.is_dir():
        raise PathError("personal target PGDATA must be the approved directory")
    if root not in pgdata.parents:
        raise PathError("personal target PGDATA is outside the approved root")
    _verify_directory_identity(pgdata, expected_pgdata_identity, "personal target PGDATA")

    cas_candidate = Path(PERSONAL_TARGET_CAS_ROOT.as_posix())
    cas_root = ensure_no_symlink(cas_candidate, "personal target CAS root")
    if cas_root != cas_candidate or not cas_root.is_dir():
        raise PathError("personal target CAS root must be the approved directory")
    if root not in cas_root.parents:
        raise PathError("personal target CAS root is outside the approved root")
    try:
        verify_maintenance_cas(expected.cas)
    except ValueError as exc:
        raise IntegrityFailure(
            "personal target CAS root differs from the admitted identity"
        ) from exc
    cas_identity = _directory_file_identity(cas_root)
    if cas_identity != expected.cas.file_identity:
        raise IntegrityFailure(
            "personal target CAS root identity differs from the admitted identity"
        )
    if _directory_identities_overlap(pgdata, cas_root):
        raise PathError("personal target PGDATA and CAS root physically overlap")

    source_pgdata = ensure_no_symlink(
        Path(intent.source.resource.cluster.data_directory), "source PGDATA"
    )
    if not source_pgdata.is_dir():
        raise PathError("source PGDATA must be a directory")
    source_cas = ensure_no_symlink(Path(intent.source.resource.cas.root), "source CAS root")
    if not source_cas.is_dir():
        raise PathError("source CAS root must be a directory")
    staging_candidate = Path(backup_staging)
    if not staging_candidate.is_absolute():
        raise PathError("independent backup staging must be absolute")
    staging = ensure_no_symlink(staging_candidate, "independent backup staging")
    if staging != staging_candidate or not staging.is_dir():
        raise PathError("independent backup staging must be the approved directory")

    protected_paths = (
        ("source PGDATA", source_pgdata),
        ("source CAS root", source_cas),
        ("independent backup staging", staging),
    )
    protected_identities = [
        (label, path, _directory_file_identity(path)) for label, path in protected_paths
    ]
    _reject_personal_target_storage_crossing(
        (
            ("personal target root", root),
            ("personal target PGDATA", pgdata),
            ("personal target CAS root", cas_root),
        ),
        protected_paths,
    )

    _personal_target_pg_version(pgdata)
    objects, total = _cas_inventory(cas_root, strict=True)
    if objects or total:
        raise ContractError("personal target CAS root is not empty")

    _verify_directory_identity(root, root_identity, "personal target root")
    _verify_directory_identity(pgdata, expected_pgdata_identity, "personal target PGDATA")
    _verify_directory_identity(cas_root, cas_identity, "personal target CAS root")
    for label, path, identity in protected_identities:
        _verify_directory_identity(path, identity, label)
    pg_version = _personal_target_pg_version(pgdata)
    _verify_directory_identity(root, root_identity, "personal target root")
    _verify_directory_identity(pgdata, expected_pgdata_identity, "personal target PGDATA")
    return PersonalTargetStorageObservation(
        intent_sha256=intent.intent_sha256,
        resource_incarnation=expected.incarnation,
        root=str(root),
        pgdata=str(pgdata),
        cas_root=str(cas_root),
        root_file_identity=root_identity,
        pgdata_file_identity=expected_pgdata_identity,
        cas_file_identity=cas_identity,
        cas_nonce=expected.cas.nonce,
        pg_version=pg_version,
    )


@dataclass(frozen=True)
class _PersonalSourceCapture:
    """Four inventories and the single database archive from one snapshot."""

    documents: PersonalSourceDocuments
    artifact: DatabaseArtifact


def _capture_transaction_identity(
    connection: psycopg.Connection[Any],
) -> tuple[int, str, str, str]:
    if (
        connection.autocommit is not False
        or connection.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS
    ):
        raise ContractError("personal source transaction is no longer active")
    try:
        rows = connection.execute("""
            SELECT pid, virtualtransaction, current_user, session_user
            FROM pg_catalog.pg_locks
            WHERE pid = pg_catalog.pg_backend_pid()
              AND locktype = 'virtualxid' AND mode = 'ExclusiveLock' AND granted
              AND virtualxid = virtualtransaction
              AND pg_catalog.current_setting('transaction_read_only') = 'on'
              AND pg_catalog.current_setting('transaction_isolation') = 'repeatable read'
        """).fetchall()
    except psycopg.Error:
        raise IntegrityFailure("personal source transaction identity check failed") from None
    if len(rows) != 1 or len(rows[0]) != 4:
        raise IntegrityFailure("personal source read-only transaction identity is unavailable")
    backend, virtual_id, current_role, session_role = rows[0]
    if not isinstance(backend, int) or not all(
        isinstance(value, str) and value for value in (virtual_id, current_role, session_role)
    ):
        raise IntegrityFailure("personal source read-only transaction identity is invalid")
    return backend, virtual_id, current_role, session_role


def _capture_personal_source_database(
    connection: psycopg.Connection[Any],
    *,
    expected_role: str,
    expected_database_oid: int,
    expected_revision: str,
    binary: str | os.PathLike[str],
    password: str,
    ca_file: str | os.PathLike[str],
    certificate_file: str | os.PathLike[str],
    private_key_file: str | os.PathLike[str],
    staging: str | Path,
    byte_limit: int,
    timeout: float,
    base_environment: Mapping[str, str] | None = None,
) -> _PersonalSourceCapture:
    """Capture one database archive and four inventories from the same source.

    The caller has already authenticated and opened ``connection``, holds the
    stable CLOSED coordination boundary, and admitted ``staging``.  That
    caller also owns the connection and transaction lifecycle: this function
    opens no connection, begins or commits nothing, and writes no gate, CAS,
    manifest or completion marker.

    The four inventories are collected and the designated role, database,
    database oid and 0025/0026 revision are verified first.  Only then does
    this function export the real PostgreSQL snapshot on the same active
    REPEATABLE READ, READ ONLY transaction.  The launch plan and synchronous
    archive runner use that exported id while the outer transaction stays
    active.  TLS, physical-cluster identity and whole-database read
    authorization remain the caller's responsibility.
    """
    transaction_identity = _capture_transaction_identity(connection)
    documents = collect_personal_source_documents(
        connection,
        expected_role=expected_role,
        expected_database_oid=expected_database_oid,
        expected_revision=expected_revision,
    )

    if _capture_transaction_identity(connection) != transaction_identity:
        raise IntegrityFailure("personal source transaction changed during inventory collection")
    try:
        row = connection.execute("SELECT pg_catalog.pg_export_snapshot()").fetchone()
    except psycopg.Error:
        raise IntegrityFailure("personal source snapshot export failed") from None
    if row is None or len(row) != 1:
        raise IntegrityFailure("personal source snapshot export returned no id")
    try:
        snapshot_id = _plan_snapshot(row[0])
    except ValueError:
        raise IntegrityFailure("personal source exported snapshot id is invalid") from None

    plan = _pg_dump_launch_plan(
        binary,
        role=expected_role,
        password=password,
        ca_file=ca_file,
        certificate_file=certificate_file,
        private_key_file=private_key_file,
        snapshot_id=snapshot_id,
        base_environment=base_environment,
    )
    if _capture_transaction_identity(connection) != transaction_identity:
        raise IntegrityFailure("personal source transaction changed before archive launch")
    artifact = _run_pg_dump_archive(
        plan,
        staging,
        byte_limit=byte_limit,
        timeout=timeout,
    )
    if _capture_transaction_identity(connection) != transaction_identity:
        raise IntegrityFailure("personal source transaction changed during archive capture")
    return _PersonalSourceCapture(documents=documents, artifact=artifact)


@dataclass(frozen=True)
class _ClosedPersonalSourceCapture:
    """Offline database, CAS and coordination capture from one CLOSED boundary."""

    database: _PersonalSourceCapture
    cas: MaintenanceCASCollection
    inventories: _PersonalInventoryArtifacts
    coordination: _PersonalCoordinationArtifact
    staging_file_identity: str
    closure: _PersonalClosureArtifact | None = None
    learning_owner_origins: dict[str, Any] | None = None
    owner_evidence_segments: dict[str, Any] | None = None


@dataclass(frozen=True)
class _PersonalCoordinationArtifact:
    """The fixed coordination member and the digest of its exact bytes."""

    sha256: str
    evidence: PersonalCoordinationEvidence


@dataclass(frozen=True)
class _PersonalClosureArtifact:
    """The fixed closure member, its SQL-only digest and its staged CAS binding."""

    sha256: str
    document: dict[str, Any]
    sql_sha256: str


def _verify_joint_staging(staging: str | Path, expected_file_identity: str) -> Path:
    if not isinstance(expected_file_identity, str) or not expected_file_identity:
        raise ContractError("joint staging requires an admitted physical identity")
    candidate = Path(staging)
    if not candidate.is_absolute():
        raise PathError("joint staging root must be absolute")
    path = ensure_no_symlink(candidate, "joint staging root")
    _verify_directory_identity(path, expected_file_identity, "joint staging root")
    return path


_PERSONAL_PUBLICATION_NONCE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_PERSONAL_PUBLICATION_OBJECT_ID = re.compile(r"^[0-9a-f]{40}$")
_PERSONAL_PUBLICATION_HASH = re.compile(r"^[0-9a-f]{64}$")
_PERSONAL_PUBLICATION_IDENTIFIER = re.compile(r"^\S(?:.*\S)?$")
_PERSONAL_PUBLICATION_PRELOCK_MEMBERS = (
    "db.dump",
    "db.dump.partial",
    "cas",
    "manifest.json",
    "completion.json",
)
_PERSONAL_PUBLICATION_MEMBERS = ("manifest.json", "completion.json")


@dataclass(frozen=True, slots=True)
class _PersonalPublicationSpec:
    """Validated non-evidence inputs for one closed-set publication receipt."""

    set_id: str
    run_id: str
    code_commit: str
    code_tree: str
    migration_chain_sha256: str
    authority_directory_version: str

    def __post_init__(self) -> None:
        for name in ("set_id", "run_id"):
            value = getattr(self, name)
            if type(value) is not str or _PERSONAL_PUBLICATION_NONCE.fullmatch(value) is None:
                raise ContractError(f"personal publication {name} must be a lowercase UUID")
        for name in ("code_commit", "code_tree"):
            value = getattr(self, name)
            if type(value) is not str or _PERSONAL_PUBLICATION_OBJECT_ID.fullmatch(value) is None:
                raise ContractError(f"personal publication {name} must be a lowercase Git SHA")
        if (
            type(self.migration_chain_sha256) is not str
            or _PERSONAL_PUBLICATION_HASH.fullmatch(self.migration_chain_sha256) is None
        ):
            raise ContractError(
                "personal publication migration_chain_sha256 must be a lowercase SHA-256"
            )
        if (
            type(self.authority_directory_version) is not str
            or _PERSONAL_PUBLICATION_IDENTIFIER.fullmatch(self.authority_directory_version) is None
        ):
            raise ContractError(
                "personal publication authority_directory_version must be a non-empty token"
            )


def _reject_existing_personal_publication_targets(staging: Path) -> None:
    for name in _PERSONAL_PUBLICATION_PRELOCK_MEMBERS:
        target = staging / name
        if target.exists() or target.is_symlink() or target.is_junction():
            raise ContractError(f"personal RecoverySet publication target {name} already exists")


def _reject_existing_personal_manifest_targets(staging: Path) -> None:
    for name in _PERSONAL_PUBLICATION_MEMBERS:
        target = staging / name
        if target.exists() or target.is_symlink() or target.is_junction():
            raise ContractError(f"personal RecoverySet publication target {name} already exists")


def _reject_existing_personal_completion_target(staging: Path) -> None:
    target = staging / "completion.json"
    if target.exists() or target.is_symlink() or target.is_junction():
        raise ContractError(
            "personal RecoverySet publication target completion.json already exists"
        )


_PERSONAL_INVENTORY_ARTIFACTS = (
    ("schema.json", "schema", "structure_sha256"),
    ("content.json", "content", "content_sha256"),
    ("sequences.json", "sequences", "sequences_sha256"),
    ("permissions.json", "permissions", "roles_sha256"),
)


@dataclass(frozen=True)
class _PersonalInventoryArtifacts:
    """Raw-byte digests of the four fixed personal source inventory files."""

    schema_sha256: str
    content_sha256: str
    sequences_sha256: str
    permissions_sha256: str


def _reject_existing_personal_inventory_target(staging: Path, name: str) -> None:
    target = staging / name
    if target.exists() or target.is_symlink() or target.is_junction():
        raise ContractError(f"personal source inventory target {name} already exists")


def _reject_existing_personal_inventory_targets(staging: Path) -> None:
    for name, _, _ in _PERSONAL_INVENTORY_ARTIFACTS:
        _reject_existing_personal_inventory_target(staging, name)


def _reject_existing_personal_coordination_target(staging: Path) -> None:
    target = staging / PERSONAL_COORDINATION_MEMBER
    if target.exists() or target.is_symlink() or target.is_junction():
        raise ContractError(
            f"personal coordination target {PERSONAL_COORDINATION_MEMBER} already exists"
        )


def _reject_existing_personal_closure_target(staging: Path) -> None:
    target = staging / "closure.json"
    if target.exists() or target.is_symlink() or target.is_junction():
        raise ContractError("personal closure target closure.json already exists")


def _reject_existing_personal_targets(staging: Path) -> None:
    _reject_existing_personal_inventory_targets(staging)
    _reject_existing_personal_coordination_target(staging)


def _write_personal_source_inventories(
    staging: Path,
    staging_file_identity: str,
    documents: PersonalSourceDocuments,
) -> _PersonalInventoryArtifacts:
    """Write the four fixed inventory documents below one admitted staging root.

    The caller already holds the CLOSED boundary, has closed the source reader
    and has copied CAS. Every target must be new. The staging root identity is
    rechecked before and after each write, and the raw canonical bytes are read
    back and compared with the writer digest. Any failure leaves the files
    already written in place and returns no result.
    """
    digests: dict[str, str] = {}
    for name, attribute, _ in _PERSONAL_INVENTORY_ARTIFACTS:
        _verify_joint_staging(staging, staging_file_identity)
        _reject_existing_personal_inventory_target(staging, name)
        value: dict[str, Any] = getattr(documents, attribute)
        expected = canonical_bytes(value) + b"\n"
        digest = write_json_new(staging / name, value)
        _verify_joint_staging(staging, staging_file_identity)
        member = _personal_member_file(staging, name)
        try:
            with member.open("rb") as stream:
                raw = stream.read(len(expected) + 1)
        except OSError as exc:
            raise IntegrityFailure(f"personal source inventory {name} readback failed") from exc
        if raw != expected:
            raise IntegrityFailure(f"personal source inventory {name} is not canonical")
        if hashlib.sha256(raw).hexdigest() != digest:
            raise IntegrityFailure(f"personal source inventory {name} digest changed")
        digests[name] = digest
    return _PersonalInventoryArtifacts(
        schema_sha256=digests["schema.json"],
        content_sha256=digests["content.json"],
        sequences_sha256=digests["sequences.json"],
        permissions_sha256=digests["permissions.json"],
    )


def _joint_closed_recorded_at(
    events: Sequence[Mapping[str, Any]], expected: GateSnapshot
) -> datetime:
    """Return the timezone-aware time of the exact applied CLOSED event.

    The history itself is verified by ``_read_history``.  This second check
    starts only from the current resource, epoch and operation, so an event
    from another close cannot supply the source time.
    """
    if expected.state != "CLOSED" or expected.operation_id is None:
        raise IntegrityFailure("joint collection requires one applied CLOSED operation")
    kind = "INSTALL" if expected.epoch == 0 else "STATE_TRANSITION"
    matching = [
        event
        for event in events
        if event.get("result") == "APPLIED"
        and event.get("event_kind") == kind
        and event.get("to_state") == "CLOSED"
        and event.get("resource_key") == expected.resource.incarnation
        and event.get("actual_epoch") == expected.epoch
        and event.get("operation_key") == expected.operation_id
        and (
            (
                kind == "INSTALL"
                and event.get("from_state") is None
                and event.get("expected_epoch") == 0
            )
            or (
                kind == "STATE_TRANSITION"
                and event.get("from_state") == "CLOSING"
                and event.get("expected_epoch") == expected.epoch - 1
            )
        )
    ]
    if len(matching) != 1:
        raise IntegrityFailure(
            "joint collection requires exactly one applied CLOSED event "
            "for the current resource, epoch and operation"
        )
    recorded_at = matching[0].get("recorded_at")
    if (
        not isinstance(recorded_at, datetime)
        or recorded_at.tzinfo is None
        or recorded_at.utcoffset() is None
    ):
        raise IntegrityFailure("applied CLOSED event recorded_at is not timezone-aware")
    return recorded_at


def _operator_utc_timestamp(connection: Connection, label: str) -> datetime:
    """Read one collection instant from the same operator database clock."""
    row = connection.execute(
        text("SELECT pg_catalog.current_setting('TimeZone'), pg_catalog.clock_timestamp()")
    ).fetchone()
    if row is None or len(row) != 2:
        raise IntegrityFailure(f"coordination {label} database clock is unavailable")
    zone, value = row
    if zone != "UTC":
        raise IntegrityFailure(f"coordination {label} database clock is not fixed to UTC")
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise IntegrityFailure(f"coordination {label} is not a timezone-aware database timestamp")
    return value


def _write_personal_coordination(
    staging: Path,
    staging_file_identity: str,
    expected: GateSnapshot,
    *,
    closed_at: datetime,
    started_at: datetime,
    ended_at: datetime,
) -> _PersonalCoordinationArtifact:
    """Write the fixed coordination member once and read it back within bounds."""
    if started_at < closed_at:
        raise IntegrityFailure("coordination collection starts before the source closed")
    if ended_at < started_at:
        raise IntegrityFailure("coordination collection ends before it starts")
    operation_id = expected.operation_id
    if operation_id is None:
        raise IntegrityFailure("coordination evidence requires a CLOSED operation id")
    _verify_joint_staging(staging, staging_file_identity)
    _reject_existing_personal_coordination_target(staging)
    evidence = PersonalCoordinationEvidence(
        coordination_version="t18p.coordination-evidence@1",
        resource=expected.resource,
        state="CLOSED",
        epoch=expected.epoch,
        operation_id=operation_id,
        closed_at=closed_at,
        started_at=started_at,
        ended_at=ended_at,
    )
    digest = write_json_new(staging / PERSONAL_COORDINATION_MEMBER, evidence)
    _verify_joint_staging(staging, staging_file_identity)
    member = _personal_member_file(staging, PERSONAL_COORDINATION_MEMBER)
    readback = load_personal_coordination(member, expected_sha256=digest)
    if readback != evidence:
        raise IntegrityFailure("coordination evidence readback does not match collection")
    return _PersonalCoordinationArtifact(sha256=digest, evidence=readback)


def _observe_maintenance_cas_for_closure(
    identity: CASIdentity,
    *,
    byte_limit: int,
) -> tuple[str, tuple[CASObject, ...], int, str]:
    """Observe the exact source CAS that the SQL closure will bind.

    This runs while the CLOSED maintenance lock and the pg_dump reader
    transaction are both still active. The returned tuple is the observation
    that the post-copy binding must match exactly.
    """
    try:
        source = verify_maintenance_cas(identity).root
    except ValueError as exc:
        raise IntegrityFailure("maintenance CAS source identity does not match") from exc
    source_identity = identity.file_identity
    _verify_directory_identity(source, source_identity, "maintenance CAS source")
    objects, total = _cas_inventory(source, strict=True, byte_limit=byte_limit)
    inventory_sha256 = _cas_inventory_digest(objects)
    _verify_directory_identity(source, source_identity, "maintenance CAS source")
    return source_identity, tuple(objects), total, inventory_sha256


def _owner_capture_transaction_identity(
    connection: Connection,
    driver: psycopg.Connection[Any],
) -> LearningOwnerTransactionIdentity:
    """Bind the SQLAlchemy reader to the exact raw capture transaction."""
    try:
        identity = learning_owner_transaction_identity(
            connection,
            expected_driver=driver,
        )
    except LearningOwnerOriginIntegrityError as exc:
        raise IntegrityFailure(f"Learning Owner reader identity is unavailable: {exc}") from exc
    raw_identity = _capture_transaction_identity(driver)
    observed = (
        identity.backend_pid,
        identity.virtual_transaction,
        identity.current_role,
        identity.session_role,
    )
    if observed != raw_identity:
        raise IntegrityFailure("Learning Owner reader identity differs from the capture driver")
    return identity


def _owner_mode_driver(connection: Connection) -> psycopg.Connection[Any]:
    """Return the exact driver without reconnecting or accepting a pooled session."""
    if connection.closed or connection.invalidated or not connection.in_transaction():
        raise IntegrityFailure("explicit Owner mode requires a live SQLAlchemy transaction")
    if (connection.dialect.name, connection.dialect.driver) != ("postgresql", "psycopg"):
        raise IntegrityFailure("explicit Owner mode requires the exact psycopg driver")
    if not isinstance(connection.engine.pool, NullPool):
        raise IntegrityFailure("explicit Owner mode requires a dedicated non-pooled reader")
    driver = connection.connection.driver_connection
    if not isinstance(driver, psycopg.Connection):
        raise IntegrityFailure("explicit Owner mode requires the exact psycopg driver")
    return driver


def _learning_owner_readers(cas: LocalCAS) -> LearningOriginReaders:
    """Compose the real Owner history readers for the admitted source CAS."""
    from trading_system.de.market.infrastructure import MarketCapability
    from trading_system.de.verified.infrastructure import VerifiedCapability
    from trading_system.decision.infrastructure import DecisionHistoryReader
    from trading_system.governance.execution.infrastructure import ExecutionPolicyHistoryReader
    from trading_system.governance.infrastructure import ScopePolicyHistoryReader
    from trading_system.governance.portfolio.infrastructure import PortfolioPolicyHistoryReader
    from trading_system.model.infrastructure import GatewayHistoryReader
    from trading_system.pcr.infrastructure import PlanHistoryReader
    from trading_system.platform.secrets import SecretRedactor
    from trading_system.portfolio.infrastructure import PortfolioHistoryReader
    from trading_system.portfolio.planning.infrastructure import PlanningSnapshotHistoryReader
    from trading_system.research.infrastructure import ResearchHistoryReader
    from trading_system.thesis.infrastructure import ThesisHistoryReader
    from trading_system.thesis.valuation_store.infrastructure import ValuationHistoryReader

    redactor = SecretRedactor()
    scope = ScopePolicyHistoryReader(cas, "TEST", redactor)
    research = ResearchHistoryReader(
        cas,
        "TEST",
        VerifiedCapability(cas, "TEST"),
        scope,
        GatewayHistoryReader(cas, "TEST", redactor),
        redactor,
    )
    thesis = ThesisHistoryReader(cas, "TEST", research, scope, redactor)
    decision = DecisionHistoryReader(
        cas, "TEST", thesis, ValuationHistoryReader(thesis, "FINALIZE"), scope, redactor
    )
    states = PortfolioHistoryReader("TEST")
    markets = MarketCapability(cas, "TEST")
    plans = PlanHistoryReader(
        cas,
        "TEST",
        decision,
        markets,
        states,
        PortfolioPolicyHistoryReader(cas, "TEST", redactor),
        redactor,
        planning=PlanningSnapshotHistoryReader(states, markets),
        execution_policies=ExecutionPolicyHistoryReader(cas, "TEST", redactor),
    )
    return LearningOriginReaders(plans=plans, states=states, markets=markets)


def _learning_owner_origin_segment(
    integrity: LearningOwnerOriginIntegrity,
    *,
    expected_revision: str,
    sql_closure_sha256: str,
    source_cas_inventory_sha256: str,
) -> dict[str, Any]:
    """Build the bounded Learning Horizon Owner segment before CAS copy binding."""
    if integrity.revision != expected_revision:
        raise IntegrityFailure("Learning Owner origin revision differs from the source")
    coverage = dict(integrity.coverage)
    if (
        coverage.get("scope") != "REGISTERED_LEARNING_HORIZON_OWNER_ORIGINS"
        or coverage.get("complete_recovery_set") is not False
        or coverage.get("runtime_activation") is not False
    ):
        raise IntegrityFailure("Learning Owner origin coverage exceeds its bounded scope")
    origins = [
        {
            "horizon_key": origin.horizon_key,
            "plan_ref": origin.plan_ref,
            "state_ref": origin.state_ref,
            "market_ref": origin.market_ref,
        }
        for origin in integrity.origins
    ]
    origins_sha256 = canonical_digest({"revision": integrity.revision, "origins": origins})
    if origins_sha256 != integrity.sha256:
        raise IntegrityFailure("Learning Owner origin segment digest does not bind its rows")
    coverage.update(
        {
            "horizon_source_cas": "EXACT_INVENTORIED_SOURCE_LOCAL_CAS",
            "owner_ports_source_binding": "BUILT_IN_READERS_ON_CAPTURE_TRANSACTION",
            "sql_closure": "BOUND",
            "staged_cas": "PENDING_COPY_BINDING",
            "authority_directory": "NOT_COVERED",
            "completion_marker": False,
        }
    )
    return {
        "segment_version": "t18p.learning-owner-origins@1",
        "schema_revision": integrity.revision,
        "origin_count": len(origins),
        "empty": integrity.empty,
        "origins_sha256": origins_sha256,
        "origins": origins,
        "sql_closure_sha256": sql_closure_sha256,
        "source_cas_inventory_sha256": source_cas_inventory_sha256,
        "coverage": coverage,
    }


_SCHEDULER_REVISION = "0026_scheduler"
_SCHEDULER_EVIDENCE_SEGMENT = "scheduler_snapshot"
_OWNER_EVIDENCE_SEGMENT_BASE_ORDER = (
    "monitoring_history",
    "monitoring_main_history",
    "learning_publications",
)
_OWNER_EVIDENCE_SEGMENT_ORDER = _OWNER_EVIDENCE_SEGMENT_BASE_ORDER + (_SCHEDULER_EVIDENCE_SEGMENT,)
_OWNER_EVIDENCE_SEGMENT_VERSION = "t18p.owner-evidence-segment@1"
_OWNER_EVIDENCE_RESULT_TYPES = {
    "monitoring_history": MonitoringHistoryIntegrity,
    "monitoring_main_history": MonitoringMainHistoryIntegrity,
    "learning_publications": LearningPublicationIntegrity,
    _SCHEDULER_EVIDENCE_SEGMENT: ScheduleSnapshotIntegrity,
}
_OWNER_EVIDENCE_COUNT_KEYS = {
    "monitoring_history": {"rules", "observations", "triggers"},
    "monitoring_main_history": {"records", "unconsumed", "frozen", "published"},
    "learning_publications": {"published", "unpublished"},
    _SCHEDULER_EVIDENCE_SEGMENT: {
        "definitions",
        "events",
        "trigger_bindings",
        "completed_dispositions",
        "terminal_failures",
        "matched_receipts",
    },
}


def _owner_evidence_verifier(name: str) -> str:
    return "verify_schedule_snapshot" if name == _SCHEDULER_EVIDENCE_SEGMENT else f"verify_{name}"


def _owner_evidence_segment_names(revision: str) -> tuple[str, ...]:
    """Return the registered Owner evidence segments for one schema revision."""
    if revision == _SCHEDULER_REVISION:
        return _OWNER_EVIDENCE_SEGMENT_ORDER
    return _OWNER_EVIDENCE_SEGMENT_BASE_ORDER


def _owner_evidence_counts(name: str, integrity: Any) -> tuple[dict[str, int], int]:
    """Return the type-specific counts and the rows that make the segment non-empty."""
    if name == "monitoring_history":
        counts = {
            "rules": len(integrity.rules),
            "observations": len(integrity.observations),
            "triggers": len(integrity.triggers),
        }
        return counts, sum(counts.values())
    if name == "monitoring_main_history":
        states = [record.state for record in integrity.records]
        counts = {
            "records": len(states),
            "unconsumed": states.count("UNCONSUMED"),
            "frozen": states.count("FROZEN"),
            "published": states.count("PUBLISHED"),
        }
        return counts, counts["frozen"] + counts["published"]
    if name == "learning_publications":
        counts = {
            "published": len(integrity.published),
            "unpublished": len(integrity.unpublished),
        }
        return counts, sum(counts.values())
    if name == _SCHEDULER_EVIDENCE_SEGMENT:
        completed = integrity.completed_dispositions
        counts = {
            "definitions": len(integrity.events.definitions.records),
            "events": len(integrity.events.events),
            "trigger_bindings": len(integrity.triggers.bindings),
            "completed_dispositions": len(completed.dispositions),
            "terminal_failures": len(completed.terminal_failures),
            "matched_receipts": len(completed.matched_receipts),
        }
        return counts, sum(counts.values())
    raise ContractError(f"unknown Owner evidence segment: {name!r}")


def _owner_evidence_segment(
    name: str,
    integrity: Any,
    *,
    verifier: str,
    expected_revision: str,
    sql_closure_sha256: str,
    source_cas_inventory_sha256: str,
) -> dict[str, Any]:
    """Build one bounded T20/T22/0026 evidence segment before CAS copy binding."""
    expected_type = _OWNER_EVIDENCE_RESULT_TYPES.get(name)
    if expected_type is None:
        raise ContractError(f"unknown Owner evidence segment: {name!r}")
    if type(integrity) is not expected_type or verifier != _owner_evidence_verifier(name):
        raise IntegrityFailure(f"{name} verifier or result type is invalid")
    revision = getattr(integrity, "revision", None)
    if revision != expected_revision:
        raise IntegrityFailure(f"{name} revision differs from the source")
    counts, recorded_count = _owner_evidence_counts(name, integrity)
    empty: Any
    if name == _SCHEDULER_EVIDENCE_SEGMENT:
        empty = recorded_count == 0
    else:
        empty = getattr(integrity, "empty", None)
        if type(empty) is not bool:
            raise IntegrityFailure(f"{name} empty flag is not explicit")
    if empty is not (recorded_count == 0):
        raise IntegrityFailure(f"{name} empty flag is inconsistent with its records")
    segment_sha256 = getattr(integrity, "sha256", None)
    if not isinstance(segment_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", segment_sha256) is None:
        raise IntegrityFailure(f"{name} segment digest is invalid")
    coverage = getattr(integrity, "coverage", None)
    if not isinstance(coverage, Mapping):
        raise IntegrityFailure(f"{name} coverage is unavailable")
    coverage_document = dict(coverage)
    if (
        coverage_document.get("complete_recovery_set") is not False
        or coverage_document.get("runtime_activation") is not False
        or coverage_document.get("authority_directory") != "NOT_COVERED"
    ):
        raise IntegrityFailure(f"{name} coverage exceeds its bounded scope")
    if name == _SCHEDULER_EVIDENCE_SEGMENT:
        if coverage_document.get("p3_orchestration") != "NOT_RUN":
            raise IntegrityFailure(f"{name} coverage claims P3 orchestration")
        if coverage_document.get("staging_manifest_or_completion_written") is not False:
            raise IntegrityFailure(f"{name} coverage claims a staging marker")
        if coverage_document.get("source_admission_timezone") != "EXPLICIT_CALLER_EVIDENCE":
            raise IntegrityFailure(f"{name} coverage does not preserve explicit timezone evidence")
    coverage_document.update(
        {
            "sql_closure": "BOUND",
            "staged_cas": "PENDING_COPY_BINDING",
            "completion_marker": False,
        }
    )
    if name == "learning_publications":
        coverage_document["t02_transient_state_comparison"] = "REQUIRES_DATABASE_CONTENT_INVENTORY"
    document: dict[str, Any] = {
        "segment_version": _OWNER_EVIDENCE_SEGMENT_VERSION,
        "segment_type": name,
        "verifier": verifier,
        "integrity_type": f"{type(integrity).__module__}.{type(integrity).__qualname__}",
        "schema_revision": revision,
        "empty": empty,
        "counts": counts,
        "recorded_count": recorded_count,
        "segment_sha256": segment_sha256,
        "sql_closure_sha256": sql_closure_sha256,
        "source_cas_inventory_sha256": source_cas_inventory_sha256,
        "coverage": coverage_document,
    }
    if name == _SCHEDULER_EVIDENCE_SEGMENT:
        bundle_version = getattr(integrity, "bundle_version", None)
        if bundle_version != SCHEDULE_SNAPSHOT_BUNDLE:
            raise IntegrityFailure(f"{name} bundle version is unknown")
        timezone_key = getattr(integrity, "source_admission_timezone", None)
        if not isinstance(timezone_key, str) or not timezone_key:
            raise IntegrityFailure(f"{name} source admission timezone is unavailable")
        try:
            ZoneInfo(timezone_key)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise IntegrityFailure(f"{name} source admission timezone is invalid") from exc
        document["bundle_version"] = bundle_version
        document["source_admission_timezone"] = timezone_key
    return document


def _bind_owner_evidence_segment_to_staged_cas(
    segment: Mapping[str, Any],
    *,
    expected_name: str,
    expected_revision: str,
    sql_closure_sha256: str,
    source_cas_inventory_sha256: str,
    staged_cas_inventory_sha256: str,
) -> dict[str, Any]:
    """Bind one T20/T22/0026 evidence segment to the exact copied CAS inventory."""
    document = dict(segment)
    if document.get("segment_version") != _OWNER_EVIDENCE_SEGMENT_VERSION:
        raise IntegrityFailure(f"{expected_name} segment version is unknown")
    if document.get("segment_type") != expected_name:
        raise IntegrityFailure(f"{expected_name} segment type is inconsistent")
    expected_type = _OWNER_EVIDENCE_RESULT_TYPES.get(expected_name)
    if expected_type is None:
        raise IntegrityFailure(f"{expected_name} segment type is unknown")
    if (
        document.get("verifier") != _owner_evidence_verifier(expected_name)
        or document.get("integrity_type")
        != f"{expected_type.__module__}.{expected_type.__qualname__}"
    ):
        raise IntegrityFailure(f"{expected_name} segment verifier or result type is invalid")
    if document.get("schema_revision") != expected_revision:
        raise IntegrityFailure(f"{expected_name} segment revision differs from the source")
    if document.get("sql_closure_sha256") != sql_closure_sha256:
        raise IntegrityFailure(f"{expected_name} segment does not bind the SQL closure")
    if document.get("source_cas_inventory_sha256") != source_cas_inventory_sha256:
        raise IntegrityFailure(f"{expected_name} segment does not bind the source CAS")
    counts = document.get("counts")
    if (
        not isinstance(counts, Mapping)
        or counts.keys() != _OWNER_EVIDENCE_COUNT_KEYS[expected_name]
        or any(type(value) is not int or value < 0 for value in counts.values())
    ):
        raise IntegrityFailure(f"{expected_name} segment counts are malformed")
    recorded_count = document.get("recorded_count")
    if (
        isinstance(recorded_count, bool)
        or not isinstance(recorded_count, int)
        or recorded_count < 0
    ):
        raise IntegrityFailure(f"{expected_name} segment record count is malformed")
    if expected_name == "monitoring_main_history":
        expected_count = counts["frozen"] + counts["published"]
        if counts["records"] != counts["unconsumed"] + expected_count:
            raise IntegrityFailure(
                "monitoring_main_history segment counts do not partition records"
            )
    else:
        expected_count = sum(counts.values())
    if recorded_count != expected_count:
        raise IntegrityFailure(f"{expected_name} segment record count differs from its counts")
    if document.get("empty") is not (recorded_count == 0):
        raise IntegrityFailure(f"{expected_name} segment empty flag is inconsistent")
    segment_sha256 = document.get("segment_sha256")
    if not isinstance(segment_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", segment_sha256) is None:
        raise IntegrityFailure(f"{expected_name} segment digest is invalid")
    coverage = document.get("coverage")
    if (
        not isinstance(coverage, Mapping)
        or coverage.get("complete_recovery_set") is not False
        or coverage.get("runtime_activation") is not False
        or coverage.get("authority_directory") != "NOT_COVERED"
        or coverage.get("completion_marker") is not False
        or coverage.get("sql_closure") != "BOUND"
        or coverage.get("staged_cas") != "PENDING_COPY_BINDING"
    ):
        raise IntegrityFailure(f"{expected_name} segment coverage is not bounded")
    if expected_name == _SCHEDULER_EVIDENCE_SEGMENT:
        if document.get("bundle_version") != SCHEDULE_SNAPSHOT_BUNDLE:
            raise IntegrityFailure(f"{expected_name} bundle version is unknown")
        timezone_key = document.get("source_admission_timezone")
        if not isinstance(timezone_key, str) or not timezone_key:
            raise IntegrityFailure(f"{expected_name} source admission timezone is unavailable")
        try:
            ZoneInfo(timezone_key)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise IntegrityFailure(f"{expected_name} source admission timezone is invalid") from exc
        if coverage.get("p3_orchestration") != "NOT_RUN":
            raise IntegrityFailure(f"{expected_name} coverage claims P3 orchestration")
        if coverage.get("staging_manifest_or_completion_written") is not False:
            raise IntegrityFailure(f"{expected_name} coverage claims a staging marker")
        if coverage.get("source_admission_timezone") != "EXPLICIT_CALLER_EVIDENCE":
            raise IntegrityFailure(
                f"{expected_name} coverage does not preserve explicit timezone evidence"
            )
    document["staged_cas_inventory_sha256"] = staged_cas_inventory_sha256
    document["coverage"] = {
        **dict(coverage),
        "staged_cas": "BOUND_EXACT_COPY_INVENTORY",
    }
    document["evidence_segment_sha256"] = canonical_digest(document)
    return document


def _run_owner_evidence_segments(
    connection: Connection,
    driver: psycopg.Connection[Any],
    cas: LocalCAS,
    *,
    cas_identity: CASIdentity,
    transaction_identity: tuple[int, str, str, str],
    owner_transaction_identity: LearningOwnerTransactionIdentity,
    expected_revision: str,
    sql_closure_sha256: str,
    source_cas_inventory_sha256: str,
    source_admission_timezone: ZoneInfo | None = None,
) -> dict[str, dict[str, Any]]:
    """Run the T20/T22/0026 Owner checks on the capture driver and one exact CAS.

    The caller has already bound ``connection`` to the raw archive driver and
    opened no second transaction.  The pre/post checks reuse the existing
    Owner and raw transaction identity checks, and every verifier reads the
    same ``LocalCAS`` that the post-copy binding must match byte for byte.

    For ``0026_scheduler`` the audited ``verify_schedule_snapshot`` segment is
    added on that same reader and source ``LocalCAS``. Its completed-disposition
    check has already read the exact Main history on this snapshot, so that
    verified object is reused for the ``monitoring_main_history`` segment
    instead of scanning Main a second time. ``0025_learning_review`` keeps the
    previous three segments and still performs its own Main history read. The
    caller must supply the explicit source admission timezone for 0026.
    """
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction_identity:
        raise IntegrityFailure("Learning Owner reader transaction changed before T20/T22 segments")
    if _capture_transaction_identity(driver) != transaction_identity:
        raise IntegrityFailure("personal source transaction changed before T20/T22 segments")
    _verify_directory_identity(cas.root, cas_identity.file_identity, "maintenance CAS source")
    try:
        monitoring = verify_monitoring_history(connection, cas)
    except MonitoringHistoryIntegrityError as exc:
        raise IntegrityFailure(f"Monitoring history segment failed: {exc}") from exc
    scheduler: ScheduleSnapshotIntegrity | None = None
    if expected_revision == _SCHEDULER_REVISION:
        if source_admission_timezone is None:
            raise IntegrityFailure(
                "Scheduler snapshot requires the explicit source admission timezone"
            )
        try:
            scheduler = verify_schedule_snapshot(
                connection,
                cas,
                source_admission_timezone=source_admission_timezone,
            )
        except ScheduleSnapshotIntegrityError as exc:
            raise IntegrityFailure(f"Scheduler snapshot segment failed: {exc}") from exc
        if scheduler.source_admission_timezone != source_admission_timezone.key:
            raise IntegrityFailure("Scheduler snapshot source admission timezone is inconsistent")
        main = scheduler.completed_dispositions.main_history
        if main is None:
            raise IntegrityFailure("Scheduler snapshot did not retain its verified Main history")
        if (
            main.revision != expected_revision
            or main.sha256 != scheduler.completed_dispositions.main_history_sha256
        ):
            raise IntegrityFailure("Scheduler snapshot Main history evidence is inconsistent")
    else:
        try:
            main = verify_monitoring_main_history(connection, cas)
        except MonitoringMainHistoryIntegrityError as exc:
            raise IntegrityFailure(f"Monitoring Main segment failed: {exc}") from exc
    try:
        publications = verify_learning_publications(connection, cas)
    except (
        LearningPublicationIntegrityError,
        LearningInputIntegrityError,
        LearningHorizonIntegrityError,
    ) as exc:
        raise IntegrityFailure(f"Learning publication segment failed: {exc}") from exc
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction_identity:
        raise IntegrityFailure("Learning Owner reader transaction changed during T20/T22 segments")
    if _capture_transaction_identity(driver) != transaction_identity:
        raise IntegrityFailure("personal source transaction changed during T20/T22 segments")
    _verify_directory_identity(cas.root, cas_identity.file_identity, "maintenance CAS source")
    segments: dict[str, dict[str, Any]] = {
        "monitoring_history": _owner_evidence_segment(
            "monitoring_history",
            monitoring,
            verifier="verify_monitoring_history",
            expected_revision=expected_revision,
            sql_closure_sha256=sql_closure_sha256,
            source_cas_inventory_sha256=source_cas_inventory_sha256,
        ),
        "monitoring_main_history": _owner_evidence_segment(
            "monitoring_main_history",
            main,
            verifier="verify_monitoring_main_history",
            expected_revision=expected_revision,
            sql_closure_sha256=sql_closure_sha256,
            source_cas_inventory_sha256=source_cas_inventory_sha256,
        ),
        "learning_publications": _owner_evidence_segment(
            "learning_publications",
            publications,
            verifier="verify_learning_publications",
            expected_revision=expected_revision,
            sql_closure_sha256=sql_closure_sha256,
            source_cas_inventory_sha256=source_cas_inventory_sha256,
        ),
    }
    if scheduler is not None:
        segments[_SCHEDULER_EVIDENCE_SEGMENT] = _owner_evidence_segment(
            _SCHEDULER_EVIDENCE_SEGMENT,
            scheduler,
            verifier="verify_schedule_snapshot",
            expected_revision=expected_revision,
            sql_closure_sha256=sql_closure_sha256,
            source_cas_inventory_sha256=source_cas_inventory_sha256,
        )
    return segments


def _bind_learning_owner_origins_to_staged_cas(
    segment: Mapping[str, Any],
    *,
    expected_revision: str,
    sql_closure_sha256: str,
    source_cas_inventory_sha256: str,
    staged_cas_inventory_sha256: str,
) -> dict[str, Any]:
    """Bind the Owner segment to the same SQL closure and exact copied inventory."""
    document = dict(segment)
    if document.get("segment_version") != "t18p.learning-owner-origins@1":
        raise IntegrityFailure("Learning Owner origin segment version is unknown")
    if document.get("schema_revision") != expected_revision:
        raise IntegrityFailure("Learning Owner origin segment revision differs from the source")
    if document.get("sql_closure_sha256") != sql_closure_sha256:
        raise IntegrityFailure("Learning Owner origin segment does not bind the SQL closure")
    if document.get("source_cas_inventory_sha256") != source_cas_inventory_sha256:
        raise IntegrityFailure("Learning Owner origin segment does not bind the source CAS")
    origins = document.get("origins")
    if not isinstance(origins, list) or any(not isinstance(item, dict) for item in origins):
        raise IntegrityFailure("Learning Owner origin segment rows are malformed")
    count = document.get("origin_count")
    if isinstance(count, bool) or not isinstance(count, int) or count != len(origins):
        raise IntegrityFailure("Learning Owner origin segment count is inconsistent")
    if document.get("empty") is not (count == 0):
        raise IntegrityFailure("Learning Owner origin empty flag is inconsistent")
    origins_sha256 = canonical_digest({"revision": expected_revision, "origins": origins})
    if document.get("origins_sha256") != origins_sha256:
        raise IntegrityFailure("Learning Owner origin segment digest is inconsistent")
    coverage = document.get("coverage")
    if (
        not isinstance(coverage, Mapping)
        or coverage.get("scope") != "REGISTERED_LEARNING_HORIZON_OWNER_ORIGINS"
        or coverage.get("complete_recovery_set") is not False
        or coverage.get("runtime_activation") is not False
        or coverage.get("completion_marker") is not False
        or coverage.get("authority_directory") != "NOT_COVERED"
    ):
        raise IntegrityFailure("Learning Owner origin coverage is not bounded")
    document["staged_cas_inventory_sha256"] = staged_cas_inventory_sha256
    document["coverage"] = {
        **dict(coverage),
        "staged_cas": "BOUND_EXACT_COPY_INVENTORY",
    }
    document["owner_segment_sha256"] = canonical_digest(document)
    return document


def _bind_learning_closure_to_staged_cas(
    closure: Mapping[str, Any],
    *,
    expected_identity: CASIdentity,
    expected_revision: str,
    source_file_identity: str,
    source_objects: Sequence[CASObject],
    source_total: int,
    source_inventory_sha256: str,
    staged: MaintenanceCASCollection,
    learning_owner_origins: Mapping[str, Any] | None = None,
    owner_evidence_segments: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any], str]:
    """Bind one same-transaction SQL closure to the exact copied CAS inventory."""
    if closure.get("closure_mode") != CLOSURE_MODE_LEARNING_V2:
        raise IntegrityFailure("SQL closure is not in the Learning v2 mode")
    if closure.get("schema_revision") != expected_revision:
        raise IntegrityFailure("SQL closure schema revision does not match the source")
    if closure.get("object_count") != len(source_objects):
        raise IntegrityFailure("SQL closure object count does not match the source inventory")
    referenced = closure.get("referenced_count")
    unreferenced = closure.get("unreferenced_count")
    if (
        isinstance(referenced, bool)
        or not isinstance(referenced, int)
        or isinstance(unreferenced, bool)
        or not isinstance(unreferenced, int)
        or referenced + unreferenced != len(source_objects)
    ):
        raise IntegrityFailure("SQL closure reference counts do not match the source inventory")
    sql_sha256 = closure.get("closure_sha256")
    if not isinstance(sql_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sql_sha256) is None:
        raise IntegrityFailure("SQL closure digest is invalid")

    if staged.identity != expected_identity:
        raise IntegrityFailure("staged CAS identity differs from the CLOSED resource")
    if staged.source_file_identity != source_file_identity:
        raise IntegrityFailure("staged CAS source identity differs from the observation")
    if tuple(staged.objects) != tuple(source_objects):
        raise IntegrityFailure("staged CAS objects differ from the source observation")
    if staged.total_bytes != source_total:
        raise IntegrityFailure("staged CAS total size differs from the source observation")
    if staged.inventory_sha256 != source_inventory_sha256:
        raise IntegrityFailure("staged CAS inventory digest differs from the source observation")

    document = dict(closure)
    document.pop("closure_sha256", None)
    document["sql_closure_sha256"] = sql_sha256
    if learning_owner_origins is not None:
        document["learning_owner_origins"] = _bind_learning_owner_origins_to_staged_cas(
            learning_owner_origins,
            expected_revision=expected_revision,
            sql_closure_sha256=sql_sha256,
            source_cas_inventory_sha256=source_inventory_sha256,
            staged_cas_inventory_sha256=staged.inventory_sha256,
        )
    if owner_evidence_segments is not None:
        expected_segments = _owner_evidence_segment_names(expected_revision)
        if set(owner_evidence_segments) != set(expected_segments):
            raise IntegrityFailure("Owner evidence segment set is not the registered set")
        document["owner_evidence_segments"] = {
            name: _bind_owner_evidence_segment_to_staged_cas(
                owner_evidence_segments[name],
                expected_name=name,
                expected_revision=expected_revision,
                sql_closure_sha256=sql_sha256,
                source_cas_inventory_sha256=source_inventory_sha256,
                staged_cas_inventory_sha256=staged.inventory_sha256,
            )
            for name in expected_segments
        }
    document["staged_cas_binding"] = {
        "binding_version": "t18p.staged-cas-closure@1",
        "closure_mode": CLOSURE_MODE_LEARNING_V2,
        "schema_revision": expected_revision,
        "source": {
            "file_identity": source_file_identity,
            "object_count": len(source_objects),
            "total_bytes": source_total,
            "inventory_sha256": source_inventory_sha256,
        },
        "staged": {
            "file_identity": staged.target_file_identity,
            "object_count": len(staged.objects),
            "total_bytes": staged.total_bytes,
            "inventory_sha256": staged.inventory_sha256,
        },
        "coverage": {
            "scope": "SQL_CAS_REFERENCES_ONLY",
            "owner_originals": "REQUIRED_SEPARATELY",
            "owner_originals_overwritten": False,
            "authority_directory": "REQUIRED_SEPARATELY",
            "complete_recovery_set": False,
            "completion_marker": False,
            "prior_real_collections": "NOT_MODIFIED",
        },
    }
    if learning_owner_origins is not None:
        document["staged_cas_binding"]["coverage"]["learning_horizon_owner_segment"] = (
            "EXACT_OWNER_READS_BOUND"
        )
    if owner_evidence_segments is not None:
        document["staged_cas_binding"]["coverage"]["owner_evidence_segments"] = (
            "EXACT_OWNER_READS_BOUND"
        )
    document["closure_sha256"] = canonical_digest(document)
    return document, sql_sha256


def _write_personal_closure(
    staging: Path,
    staging_file_identity: str,
    document: Mapping[str, Any],
    *,
    sql_sha256: str,
) -> _PersonalClosureArtifact:
    """Write and byte-readback the fixed closure member without publishing a set."""
    _verify_joint_staging(staging, staging_file_identity)
    _reject_existing_personal_closure_target(staging)
    expected = canonical_bytes(document) + b"\n"
    if len(expected) > MAX_DOCUMENT_BYTES:
        raise ContractError("personal closure exceeds the document byte limit")
    digest = write_json_new(staging / "closure.json", document)
    _verify_joint_staging(staging, staging_file_identity)
    member = _personal_member_file(staging, "closure.json")
    try:
        with member.open("rb") as stream:
            raw = stream.read(len(expected) + 1)
    except OSError as exc:
        raise IntegrityFailure("personal closure readback failed") from exc
    if raw != expected:
        raise IntegrityFailure("personal closure is not canonical")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise IntegrityFailure("personal closure digest changed")
    return _PersonalClosureArtifact(
        sha256=digest,
        document=dict(document),
        sql_sha256=sql_sha256,
    )


def _read_bounded_dump_digest(path: Path, expected_size: int) -> tuple[int, str]:
    """Single-open bounded digest of db.dump capped at expected_size + 1."""
    if expected_size <= 0:
        raise IntegrityFailure("personal publication dump size must be positive")
    digest = hashlib.sha256()
    remaining = expected_size + 1
    total = 0
    try:
        with path.open("rb") as stream:
            while remaining > 0:
                chunk = stream.read(min(65536, remaining))
                if not chunk:
                    break
                total += len(chunk)
                remaining -= len(chunk)
                digest.update(chunk)
    except OSError as exc:
        raise IntegrityFailure("personal publication dump cannot be read") from exc
    return total, digest.hexdigest()


def _publish_personal_recovery_set_in_closed_scope(
    connection: Connection,
    *,
    expected: GateSnapshot,
    expected_revision: str,
    expected_barrier_transaction: str,
    staging: Path,
    staging_file_identity: str,
    database: _PersonalSourceCapture,
    cas: MaintenanceCASCollection,
    inventories: _PersonalInventoryArtifacts,
    coordination: _PersonalCoordinationArtifact,
    closure: _PersonalClosureArtifact | None,
    publish_spec: _PersonalPublicationSpec,
    source_admission_timezone: str | None,
) -> PersonalRecoveryPublication:
    """Publish manifest/completion inside one already-held CLOSED boundary."""
    if closure is None:
        raise IntegrityFailure("personal publication requires the Learning v2 closure member")
    operation_id = expected.operation_id
    if operation_id is None:
        raise IntegrityFailure("personal publication requires a CLOSED operation id")
    revision = cast(Literal["0025_learning_review", "0026_scheduler"], expected_revision)
    dump = _personal_member_file(staging, "db.dump")
    dump_size, dump_sha256 = _read_bounded_dump_digest(dump, database.artifact.size)
    if (dump_size, dump_sha256) != (database.artifact.size, database.artifact.sha256):
        raise IntegrityFailure("personal publication dump differs from the captured artifact")
    created_at = _operator_utc_timestamp(connection, "manifest")
    if created_at < coordination.evidence.ended_at:
        raise IntegrityFailure("manifest creation precedes the end of coordination collection")
    manifest = PersonalRecoveryManifest(
        recovery_set_version="t18p.recovery-set@1",
        profile="t18p.recovery-profile@1",
        gate_contract="t18.personal-maintenance@2",
        set_id=publish_spec.set_id,
        run_id=publish_spec.run_id,
        created_at=created_at,
        source=PersonalRecoverySource(
            resource=expected.resource,
            state="CLOSED",
            epoch=expected.epoch,
            operation_id=operation_id,
            closed_at=coordination.evidence.closed_at,
            code_commit=publish_spec.code_commit,
            code_tree=publish_spec.code_tree,
            revision=revision,
            migration_chain_sha256=publish_spec.migration_chain_sha256,
        ),
        database=DatabaseArtifact(
            file="db.dump",
            format="custom",
            sha256=dump_sha256,
            size=dump_size,
        ),
        cas=CASInventory(
            object_count=len(cas.objects),
            total_bytes=cas.total_bytes,
            inventory_sha256=cas.inventory_sha256,
            objects=list(cas.objects),
        ),
        structure_sha256=inventories.schema_sha256,
        content_sha256=inventories.content_sha256,
        roles_sha256=inventories.permissions_sha256,
        sequences_sha256=inventories.sequences_sha256,
        closure_sha256=closure.sha256,
        authority_directory_version=publish_spec.authority_directory_version,
        coordination_evidence_sha256=coordination.sha256,
        manifest_sha256="0" * 64,
    )
    manifest = manifest.model_copy(
        update={"manifest_sha256": document_digest(manifest, exclude="manifest_sha256")}
    )
    expected_manifest_bytes = canonical_bytes(manifest.model_dump(mode="json")) + b"\n"
    if len(expected_manifest_bytes) > MAX_DOCUMENT_BYTES:
        raise IntegrityFailure("personal manifest exceeds the bounded document limit")
    _verify_joint_staging(staging, staging_file_identity)
    _reject_existing_personal_manifest_targets(staging)
    written_manifest_sha256 = write_json_new(staging / "manifest.json", manifest)
    _verify_joint_staging(staging, staging_file_identity)
    manifest_file = _personal_member_file(staging, "manifest.json")
    with manifest_file.open("rb") as stream:
        manifest_readback_bytes = stream.read(len(expected_manifest_bytes) + 1)
    manifest_file_sha256 = hashlib.sha256(manifest_readback_bytes).hexdigest()
    if (
        manifest_readback_bytes != expected_manifest_bytes
        or manifest_file_sha256 != written_manifest_sha256
    ):
        raise IntegrityFailure("personal manifest file digest changed during publication")

    readback = read_personal_recovery_set(
        staging,
        expected_manifest_sha256=manifest.manifest_sha256,
        expected_resource=expected.resource,
        expected_revision=expected_revision,
    )
    if readback.manifest != manifest or readback.manifest_file_sha256 != manifest_file_sha256:
        raise IntegrityFailure("personal manifest readback differs from publication")
    read_personal_owner_closure(
        staging,
        expected_manifest_sha256=manifest.manifest_sha256,
        expected_resource=expected.resource,
        expected_revision=expected_revision,
        expected_source_timezone=(
            source_admission_timezone if expected_revision == _SCHEDULER_REVISION else None
        ),
    )
    _read_personal_structure_sequences(
        staging,
        expected_manifest_sha256=manifest.manifest_sha256,
        expected_resource=expected.resource,
        expected_revision=expected_revision,
    )
    _read_personal_permissions(
        staging,
        expected_manifest_sha256=manifest.manifest_sha256,
        expected_resource=expected.resource,
        expected_revision=expected_revision,
    )
    _read_personal_stable_content(
        staging,
        expected_manifest_sha256=manifest.manifest_sha256,
        expected_resource=expected.resource,
        expected_revision=expected_revision,
    )
    _verify_joint_staging(staging, staging_file_identity)
    _verify_directory_identity(
        readback.cas_path,
        cas.target_file_identity,
        "maintenance CAS target",
    )

    completed_at = _operator_utc_timestamp(connection, "completion")
    if completed_at < manifest.created_at:
        raise IntegrityFailure("completion precedes manifest creation")
    completion = PersonalRecoveryCompletion(
        completion_version=PERSONAL_COMPLETION_VERSION,
        recovery_set_version=manifest.recovery_set_version,
        profile=manifest.profile,
        gate_contract=manifest.gate_contract,
        set_id=manifest.set_id,
        run_id=manifest.run_id,
        operation_id=manifest.source.operation_id,
        source_resource_incarnation=manifest.source.resource.incarnation,
        schema_revision=manifest.source.revision,
        manifest_sha256=manifest.manifest_sha256,
        manifest_file_sha256=manifest_file_sha256,
        completed_at=completed_at,
        completion_sha256="0" * 64,
    )
    completion = completion.model_copy(
        update={"completion_sha256": document_digest(completion, exclude="completion_sha256")}
    )
    expected_completion_bytes = canonical_bytes(completion.model_dump(mode="json")) + b"\n"
    if len(expected_completion_bytes) > MAX_DOCUMENT_BYTES:
        raise IntegrityFailure("personal completion exceeds the bounded document limit")
    _verify_joint_staging(staging, staging_file_identity)
    _reject_existing_personal_completion_target(staging)
    recheck_closed_collection_quiescence(
        connection,
        expected,
        expected_barrier_transaction=expected_barrier_transaction,
    )
    written_completion_sha256 = write_json_new(staging / "completion.json", completion)
    _verify_joint_staging(staging, staging_file_identity)
    completion_file = _personal_member_file(staging, "completion.json")
    loaded_completion = load_personal_completion(
        completion_file,
        manifest=readback.manifest,
        expected_manifest_file_sha256=readback.manifest_file_sha256,
        expected_completion_file_sha256=written_completion_sha256,
    )
    if loaded_completion != completion:
        raise IntegrityFailure("personal completion readback differs from publication")
    _verify_joint_staging(staging, staging_file_identity)
    _verify_directory_identity(
        readback.cas_path,
        cas.target_file_identity,
        "maintenance CAS target",
    )
    publication = PersonalRecoveryPublication(
        publication_version=PERSONAL_PUBLICATION_VERSION,
        set_id=manifest.set_id,
        run_id=manifest.run_id,
        schema_revision=manifest.source.revision,
        manifest=manifest,
        manifest_file_sha256=manifest_file_sha256,
        completion=completion,
        completion_file_sha256=written_completion_sha256,
        staging_file_identity=staging_file_identity,
        coverage=PersonalRecoveryPublicationCoverage(
            scope="CLOSED_SOURCE_RECOVERY_SET_PUBLISHED",
            owner_closure_verified=True,
            members_readback_verified=True,
            completion_marker_published=True,
            authority="NOT_COVERED",
            target_restore="NOT_RUN",
            owner_rebuild="NOT_RUN",
            p3="NOT_RUN",
        ),
        publication_sha256="0" * 64,
    )
    return publication.model_copy(
        update={"publication_sha256": document_digest(publication, exclude="publication_sha256")}
    )


def _require_joint_source_isolation(staging: Path, resource: ResourceIdentity) -> None:
    for candidate in (resource.cluster.data_directory, resource.cas.root):
        source = ensure_no_symlink(Path(candidate), "joint collection source root")
        if (
            not source.is_dir()
            or _directory_paths_overlap(source, staging)
            or _directory_identities_overlap(source, staging)
        ):
            raise PathError("joint staging root overlaps a source directory")


def _verify_personal_source_cluster(
    connection: psycopg.Connection[Any], expected: ClusterIdentity
) -> None:
    try:
        rows = connection.execute("""
            SELECT system_identifier, data_directory
              FROM platform.maintenance_cluster_identity_v2()
        """).fetchall()
    except psycopg.Error:
        raise EnvironmentError("personal source cluster identity is unavailable") from None
    if len(rows) != 1 or len(rows[0]) != 2:
        raise EnvironmentError("personal source cluster identity is unavailable")
    system_identifier, data_directory = rows[0]
    if not isinstance(system_identifier, str) or not isinstance(data_directory, str):
        raise EnvironmentError("personal source cluster identity is invalid")
    actual, declared = Path(data_directory), Path(expected.data_directory)
    if (
        system_identifier != expected.system_identifier
        or actual != declared
        or not declared.is_absolute()
        or any(p.is_symlink() or p.is_junction() for p in (declared, *declared.parents))
        or not declared.is_dir()
    ):
        raise EnvironmentError(
            "personal source cluster identity differs from the approved CLOSED resource"
        )


def _collect_closed_personal_source(
    engine: Engine,
    files: MaintenanceFiles,
    digest: str,
    expected: GateSnapshot,
    source_reader: Callable[[], AbstractContextManager[psycopg.Connection[Any]]] | None = None,
    *,
    staging: str | Path,
    staging_file_identity: str,
    expected_reader_role: str,
    expected_revision: str,
    database_byte_limit: int,
    cas_byte_limit: int,
    binary: str | os.PathLike[str],
    password: str,
    ca_file: str | os.PathLike[str],
    certificate_file: str | os.PathLike[str],
    private_key_file: str | os.PathLike[str],
    timeout: float,
    base_environment: Mapping[str, str] | None = None,
    closure_mode: str = CLOSURE_MODE_LEGACY,
    source_owner_reader: Callable[[], AbstractContextManager[Connection]] | None = None,
    source_admission_timezone: str | None = None,
    publish_spec: _PersonalPublicationSpec | None = None,
) -> _ClosedPersonalSourceCapture | PersonalRecoveryPublication:
    """Collect one database archive, inventories and CAS below one CLOSED source.

    The caller supplies an already authorized source-reader context factory.
    That factory is entered only after the CLOSED maintenance locks and the
    initial drain check succeed.  It must yield an authenticated, non-autocommit
    PostgreSQL connection already in a REPEATABLE READ, READ ONLY transaction,
    and must close that connection on exit.

    An explicit Owner mode instead supplies ``source_owner_reader``, yielding
    one already-open SQLAlchemy ``Connection`` in that same active READ ONLY,
    REPEATABLE READ transaction. The capture composes the Owner readers internally.
    Its exact ``connection.driver_connection`` is the single psycopg connection
    used for the archive, SQL closure and Owner-origin check.  In this mode the
    raw ``source_reader`` must be absent, so no second connection or
    transaction can be opened.  The SQLAlchemy driver, backend PID, virtual
    transaction, current role and session role are rechecked around each
    segment.

    The reader's physical cluster identity is checked through the existing
    maintenance identity function before any inventory or archive work.  The
    database capture then reuses that reader transaction.

    With the explicit Learning v2 closure mode, the source CAS inventory is
    observed and ``reference_closure(... closure_mode=...)`` runs on that same
    active REPEATABLE READ, READ ONLY reader transaction before it closes.
    When Owner mode is explicitly selected, the audited
    ``verify_learning_owner_origins`` segment also runs on that transaction and
    reads the exact source ``LocalCAS``.  The post-copy binding then requires
    the exact observed objects, count, total bytes and inventory digest, and
    writes the fixed Learning v2 ``closure.json`` member.  The Owner segment is
    bounded to registered Learning Horizon origins and is bound to the SQL
    closure digest and the exact copied CAS inventory.  A genuinely empty
    horizon registry remains empty evidence only.  With the default legacy
    mode no closure is read or written.

    In that explicit Owner mode the T20 ``verify_monitoring_history`` and
    ``verify_monitoring_main_history`` checks and the T22
    ``verify_learning_publications`` check also run on the same SQLAlchemy
    connection, driver, READ ONLY REPEATABLE READ transaction and exact
    inventoried source ``LocalCAS`` as the archive and SQL closure. Each
    segment stages its type, revision, explicit empty flag, actual digest and
    bounded coverage, and the post-copy binding adds the exact copied CAS
    inventory digest.  These segments cover only the registered T20/T22 Owner
    history; they do not claim the complete Authority directory, a
    RecoverySet, runtime activation or completion.

    For the ``0026_scheduler`` revision, the same explicit Owner mode also runs
    the audited ``verify_schedule_snapshot`` segment on that connection,
    driver, transaction and exact source ``LocalCAS``, and binds its real
    digest, counts and coverage into the same ``closure.json``.  The caller
    must also supply the independently established source admission timezone
    as a valid IANA key; a missing or invalid key is rejected before the CLOSED
    lock and before any pg_dump.  The Scheduler segment retains that timezone
    and its explicit P3 ``NOT_RUN`` coverage.  Its completed-disposition check
    already read the exact Main history on this snapshot, so that verified
    object is reused for the ``monitoring_main_history`` segment instead of a
    second Main scan.  ``0025_learning_review`` and the legacy raw/default mode
    add no timezone requirement and keep their previous evidence unchanged.

    The reader is closed before the exact CAS copy is taken while the original
    maintenance locks remain held.  The admitted staging root must retain one
    physical identity before database capture, between database and CAS
    capture, and after CAS capture.

    After CAS capture, still below the same CLOSED boundary, the four fixed
    inventory documents are written once each into the admitted staging root
    and read back as canonical bytes. The result carries their raw-byte SHA-256
    digests. The result is returned only after the CLOSED holder's exit recheck
    of the real gate, original transaction and drained database/process state
    succeeds. Without a publication spec this function writes no manifest,
    completion marker or release. With one, it requires explicit Owner mode and
    the Learning v2 closure, then writes the manifest and atomic completion
    marker only after every fixed-member readback succeeds. The Learning v2
    closure member itself still claims only the selected SQL and Owner
    segments; publication does not claim the full Authority directory, a target
    restore, Owner rebuild or P3. Failure deliberately leaves staged residue
    for explicit reconciliation.
    """
    if not isinstance(expected, GateSnapshot) or expected.state != "CLOSED":
        raise ContractError("joint collection requires an admitted CLOSED snapshot")
    resource = expected.resource
    if (resource.cluster.host, resource.cluster.port, resource.database.name) != (
        TEST_HOST,
        TEST_PORT,
        TEST_DATABASE,
    ):
        raise EnvironmentError("joint collection requires the dedicated TEST source")
    try:
        reader_role = _plan_login_role(expected_reader_role)
    except ValueError:
        raise ContractError("joint collection requires a designated reader role") from None
    if reader_role in (resource.database.app_role, "t18p_session"):
        raise ContractError("joint collection reader must be independent of the CLOSED writers")
    owner_mode = source_owner_reader is not None
    if owner_mode:
        if not callable(source_owner_reader):
            raise ContractError("explicit Owner mode requires a SQLAlchemy reader context")
        if source_reader is not None:
            raise ContractError("explicit Owner mode must not supply a second raw reader")
        if closure_mode != CLOSURE_MODE_LEARNING_V2:
            raise ContractError("explicit Owner mode requires the Learning v2 closure")
    elif not callable(source_reader):
        raise ContractError("joint collection requires a source-reader context factory")
    if publish_spec is not None:
        if not isinstance(publish_spec, _PersonalPublicationSpec):
            raise ContractError("personal publication requires a validated publication spec")
        if not owner_mode:
            raise ContractError("personal RecoverySet publication requires explicit Owner mode")
        if closure_mode != CLOSURE_MODE_LEARNING_V2:
            raise ContractError("personal RecoverySet publication requires the Learning v2 closure")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported personal source revision is required")
    if (
        isinstance(database_byte_limit, bool)
        or not isinstance(database_byte_limit, int)
        or database_byte_limit <= 0
    ):
        raise ContractError("joint database byte limit must be a positive integer")
    if (
        isinstance(cas_byte_limit, bool)
        or not isinstance(cas_byte_limit, int)
        or cas_byte_limit < 0
    ):
        raise ContractError("joint CAS byte limit is invalid")
    if closure_mode not in (CLOSURE_MODE_LEGACY, CLOSURE_MODE_LEARNING_V2):
        raise ContractError(f"unknown closure mode: {closure_mode!r}")
    source_admission_zone: ZoneInfo | None = None
    if owner_mode and expected_revision == _SCHEDULER_REVISION:
        if not isinstance(source_admission_timezone, str) or not source_admission_timezone.strip():
            raise ContractError(
                "0026 Owner capture requires the explicit source admission timezone"
            )
        try:
            source_admission_zone = ZoneInfo(source_admission_timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ContractError(
                "0026 Owner capture requires a valid IANA source admission timezone"
            ) from exc
    elif source_admission_timezone is not None:
        raise ContractError(
            "source admission timezone is only applicable to the 0026 Owner capture"
        )

    staging_path = _verify_joint_staging(staging, staging_file_identity)
    _reject_existing_personal_targets(staging_path)
    if publish_spec is not None:
        _reject_existing_personal_publication_targets(staging_path)
    if closure_mode == CLOSURE_MODE_LEARNING_V2:
        _reject_existing_personal_closure_target(staging_path)
    capture: _ClosedPersonalSourceCapture | None = None
    publication: PersonalRecoveryPublication | None = None
    with hold_closed_collection_snapshot(engine, files, digest, expected) as c:
        c.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        observed, events = _read_history(c, expected.resource)
        if observed != expected:
            raise ValueError("Maintenance gate changed during joint collection")
        initial_barrier_transaction = (
            _collection_barrier_transaction(c, expected.resource.incarnation)
            if publish_spec is not None
            else None
        )
        closed_at = _joint_closed_recorded_at(events, expected)
        _verify_joint_staging(staging_path, staging_file_identity)
        _require_joint_source_isolation(staging_path, resource)
        _reject_existing_personal_targets(staging_path)
        if publish_spec is not None:
            _reject_existing_personal_publication_targets(staging_path)
        if closure_mode == CLOSURE_MODE_LEARNING_V2:
            _reject_existing_personal_closure_target(staging_path)
        started_at = _operator_utc_timestamp(c, "start")
        if started_at < closed_at:
            raise IntegrityFailure("coordination collection starts before the source closed")
        database = None
        closure_observation: tuple[str, tuple[CASObject, ...], int, str, dict[str, Any]] | None = (
            None
        )
        owner_origin_segment: dict[str, Any] | None = None
        owner_evidence_segments: dict[str, dict[str, Any]] | None = None
        owner_connection: Connection | None = None
        reader: psycopg.Connection[Any]
        with ExitStack() as stack:
            if owner_mode:
                assert source_owner_reader is not None
                owner_connection = stack.enter_context(source_owner_reader())
                reader = _owner_mode_driver(owner_connection)
            else:
                assert source_reader is not None
                reader = stack.enter_context(source_reader())
            transaction_identity = _capture_transaction_identity(reader)
            owner_transaction_identity: LearningOwnerTransactionIdentity | None = None
            if owner_connection is not None:
                owner_transaction_identity = _owner_capture_transaction_identity(
                    owner_connection,
                    reader,
                )
            _verify_personal_source_identity(reader, reader_role, resource.database.oid)
            _verify_personal_source_cluster(reader, resource.cluster)
            _verify_joint_staging(staging_path, staging_file_identity)
            _reject_existing_personal_targets(staging_path)
            if publish_spec is not None:
                _reject_existing_personal_publication_targets(staging_path)
            if closure_mode == CLOSURE_MODE_LEARNING_V2:
                _reject_existing_personal_closure_target(staging_path)
            database = _capture_personal_source_database(
                reader,
                expected_role=reader_role,
                expected_database_oid=resource.database.oid,
                expected_revision=expected_revision,
                binary=binary,
                password=password,
                ca_file=ca_file,
                certificate_file=certificate_file,
                private_key_file=private_key_file,
                staging=staging_path,
                byte_limit=database_byte_limit,
                timeout=timeout,
                base_environment=base_environment,
            )
            if closure_mode == CLOSURE_MODE_LEARNING_V2:
                source_identity, source_objects, source_total, source_inventory = (
                    _observe_maintenance_cas_for_closure(
                        resource.cas,
                        byte_limit=cas_byte_limit,
                    )
                )
                if _capture_transaction_identity(reader) != transaction_identity:
                    raise IntegrityFailure("personal source transaction changed before SQL closure")
                sql_closure = reference_closure(
                    reader,
                    {item.key: item for item in source_objects},
                    closure_mode=CLOSURE_MODE_LEARNING_V2,
                )
                if _capture_transaction_identity(reader) != transaction_identity:
                    raise IntegrityFailure("personal source transaction changed during SQL closure")
                if owner_connection is not None:
                    if (
                        _owner_capture_transaction_identity(owner_connection, reader)
                        != owner_transaction_identity
                    ):
                        raise IntegrityFailure(
                            "Learning Owner reader transaction changed before Owner check"
                        )
                    try:
                        source_cas = verify_maintenance_cas(
                            resource.cas,
                            read_sizes={item.key: item.size for item in source_objects},
                        )
                    except ValueError as exc:
                        raise IntegrityFailure(
                            "maintenance CAS source identity does not match"
                        ) from exc
                    _verify_directory_identity(
                        source_cas.root,
                        resource.cas.file_identity,
                        "maintenance CAS source",
                    )
                    assert owner_transaction_identity is not None
                    sql_sha256 = sql_closure.get("closure_sha256")
                    if (
                        not isinstance(sql_sha256, str)
                        or re.fullmatch(r"[0-9a-f]{64}", sql_sha256) is None
                    ):
                        raise IntegrityFailure("SQL closure digest is invalid")
                    try:
                        owner_integrity = verify_learning_owner_origins(
                            owner_connection,
                            source_cas,
                            _learning_owner_readers(source_cas),
                            expected_driver=reader,
                            expected_transaction=owner_transaction_identity,
                        )
                    except (
                        LearningHorizonIntegrityError,
                        LearningOwnerOriginIntegrityError,
                    ) as exc:
                        raise IntegrityFailure(
                            f"Learning Owner origin segment failed: {exc}"
                        ) from exc
                    _verify_directory_identity(
                        source_cas.root,
                        resource.cas.file_identity,
                        "maintenance CAS source",
                    )
                    if (
                        _owner_capture_transaction_identity(owner_connection, reader)
                        != owner_transaction_identity
                    ):
                        raise IntegrityFailure(
                            "Learning Owner reader transaction changed during Owner check"
                        )
                    if _capture_transaction_identity(reader) != transaction_identity:
                        raise IntegrityFailure(
                            "personal source transaction changed during Owner check"
                        )
                    owner_origin_segment = _learning_owner_origin_segment(
                        owner_integrity,
                        expected_revision=expected_revision,
                        sql_closure_sha256=sql_sha256,
                        source_cas_inventory_sha256=source_inventory,
                    )
                    owner_evidence_segments = _run_owner_evidence_segments(
                        owner_connection,
                        reader,
                        source_cas,
                        cas_identity=resource.cas,
                        transaction_identity=transaction_identity,
                        owner_transaction_identity=owner_transaction_identity,
                        expected_revision=expected_revision,
                        sql_closure_sha256=sql_sha256,
                        source_cas_inventory_sha256=source_inventory,
                        source_admission_timezone=source_admission_zone,
                    )
                closure_observation = (
                    source_identity,
                    source_objects,
                    source_total,
                    source_inventory,
                    sql_closure,
                )
        if (
            not reader.closed
            or (owner_connection is not None and not owner_connection.closed)
            or (database is None)
        ):
            raise IntegrityFailure("joint collection reader did not complete and close")
        _verify_joint_staging(staging_path, staging_file_identity)
        cas = collect_locked_maintenance_cas(
            resource.cas,
            staging_path,
            byte_limit=cas_byte_limit,
        )
        _verify_joint_staging(staging_path, staging_file_identity)
        closure: _PersonalClosureArtifact | None = None
        if closure_mode == CLOSURE_MODE_LEARNING_V2:
            if closure_observation is None:
                raise IntegrityFailure("Learning v2 closure observation did not complete")
            (
                source_identity,
                source_objects,
                source_total,
                source_inventory,
                sql_closure,
            ) = closure_observation
            closure_document, sql_sha256 = _bind_learning_closure_to_staged_cas(
                sql_closure,
                expected_identity=resource.cas,
                expected_revision=expected_revision,
                source_file_identity=source_identity,
                source_objects=source_objects,
                source_total=source_total,
                source_inventory_sha256=source_inventory,
                staged=cas,
                learning_owner_origins=owner_origin_segment,
                owner_evidence_segments=owner_evidence_segments,
            )
            closure = _write_personal_closure(
                staging_path,
                staging_file_identity,
                closure_document,
                sql_sha256=sql_sha256,
            )
            _verify_joint_staging(staging_path, staging_file_identity)
        inventories = _write_personal_source_inventories(
            staging_path,
            staging_file_identity,
            database.documents,
        )
        _verify_joint_staging(staging_path, staging_file_identity)
        ended_at = _operator_utc_timestamp(c, "end")
        coordination = _write_personal_coordination(
            staging_path,
            staging_file_identity,
            expected,
            closed_at=closed_at,
            started_at=started_at,
            ended_at=ended_at,
        )
        _verify_joint_staging(staging_path, staging_file_identity)
        if closure is not None:
            target = staging_path / "cas"
            _verify_directory_identity(target, cas.target_file_identity, "maintenance CAS target")
            final_objects, final_total = _cas_inventory(
                target, strict=True, byte_limit=cas_byte_limit
            )
            if tuple(final_objects) != cas.objects or final_total != cas.total_bytes:
                raise IntegrityFailure("staged CAS changed before the end of collection")
            _verify_directory_identity(target, cas.target_file_identity, "maintenance CAS target")
            _verify_joint_staging(staging_path, staging_file_identity)
        if publish_spec is not None:
            if initial_barrier_transaction is None:
                raise IntegrityFailure(
                    "personal publication requires an active barrier transaction"
                )
            publication = _publish_personal_recovery_set_in_closed_scope(
                c,
                expected=expected,
                expected_revision=expected_revision,
                expected_barrier_transaction=initial_barrier_transaction,
                staging=staging_path,
                staging_file_identity=staging_file_identity,
                database=database,
                cas=cas,
                inventories=inventories,
                coordination=coordination,
                closure=closure,
                publish_spec=publish_spec,
                source_admission_timezone=source_admission_timezone,
            )
        capture = _ClosedPersonalSourceCapture(
            database=database,
            cas=cas,
            inventories=inventories,
            coordination=coordination,
            staging_file_identity=staging_file_identity,
            closure=closure,
            learning_owner_origins=(
                None
                if closure is None
                else cast(dict[str, Any] | None, closure.document.get("learning_owner_origins"))
            ),
            owner_evidence_segments=(
                None
                if closure is None
                else cast(
                    dict[str, Any] | None,
                    closure.document.get("owner_evidence_segments"),
                )
            ),
        )
    if publish_spec is not None:
        if publication is None:
            raise IntegrityFailure("personal RecoverySet publication did not complete")
        return publication
    if capture is None:
        raise IntegrityFailure("closed personal source capture did not complete")
    return capture


def _capture_closed_personal_source(
    engine: Engine,
    files: MaintenanceFiles,
    digest: str,
    expected: GateSnapshot,
    source_reader: Callable[[], AbstractContextManager[psycopg.Connection[Any]]] | None = None,
    *,
    staging: str | Path,
    staging_file_identity: str,
    expected_reader_role: str,
    expected_revision: str,
    database_byte_limit: int,
    cas_byte_limit: int,
    binary: str | os.PathLike[str],
    password: str,
    ca_file: str | os.PathLike[str],
    certificate_file: str | os.PathLike[str],
    private_key_file: str | os.PathLike[str],
    timeout: float,
    base_environment: Mapping[str, str] | None = None,
    closure_mode: str = CLOSURE_MODE_LEGACY,
    source_owner_reader: Callable[[], AbstractContextManager[Connection]] | None = None,
    source_admission_timezone: str | None = None,
) -> _ClosedPersonalSourceCapture:
    """Preserve the staged-only capture entry; publication is a separate call."""
    result = _collect_closed_personal_source(
        engine,
        files,
        digest,
        expected,
        source_reader,
        staging=staging,
        staging_file_identity=staging_file_identity,
        expected_reader_role=expected_reader_role,
        expected_revision=expected_revision,
        database_byte_limit=database_byte_limit,
        cas_byte_limit=cas_byte_limit,
        binary=binary,
        password=password,
        ca_file=ca_file,
        certificate_file=certificate_file,
        private_key_file=private_key_file,
        timeout=timeout,
        base_environment=base_environment,
        closure_mode=closure_mode,
        source_owner_reader=source_owner_reader,
        source_admission_timezone=source_admission_timezone,
    )
    if not isinstance(result, _ClosedPersonalSourceCapture):
        raise IntegrityFailure("staged capture did not return the staged-only result")
    return result


def _publish_closed_personal_recovery_set(
    engine: Engine,
    files: MaintenanceFiles,
    digest: str,
    expected: GateSnapshot,
    source_owner_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    staging: str | Path,
    staging_file_identity: str,
    expected_reader_role: str,
    expected_revision: str,
    database_byte_limit: int,
    cas_byte_limit: int,
    binary: str | os.PathLike[str],
    password: str,
    ca_file: str | os.PathLike[str],
    certificate_file: str | os.PathLike[str],
    private_key_file: str | os.PathLike[str],
    timeout: float,
    publish_spec: _PersonalPublicationSpec,
    base_environment: Mapping[str, str] | None = None,
    source_admission_timezone: str | None = None,
) -> PersonalRecoveryPublication:
    """Publish one complete personal set only after every readback succeeds."""
    if not isinstance(publish_spec, _PersonalPublicationSpec):
        raise ContractError("personal publication requires a validated publication spec")
    if not callable(source_owner_reader):
        raise ContractError("personal RecoverySet publication requires explicit Owner mode")
    result = _collect_closed_personal_source(
        engine,
        files,
        digest,
        expected,
        None,
        staging=staging,
        staging_file_identity=staging_file_identity,
        expected_reader_role=expected_reader_role,
        expected_revision=expected_revision,
        database_byte_limit=database_byte_limit,
        cas_byte_limit=cas_byte_limit,
        binary=binary,
        password=password,
        ca_file=ca_file,
        certificate_file=certificate_file,
        private_key_file=private_key_file,
        timeout=timeout,
        base_environment=base_environment,
        closure_mode=CLOSURE_MODE_LEARNING_V2,
        source_owner_reader=source_owner_reader,
        source_admission_timezone=source_admission_timezone,
        publish_spec=publish_spec,
    )
    if not isinstance(result, PersonalRecoveryPublication):
        raise IntegrityFailure("personal RecoverySet publication did not return a receipt")
    return result


def _walk_nested(
    value: Any,
    *,
    schema: str,
    table: str,
    column: str,
    key_path: tuple[str, ...],
    inventory: Mapping[str, CASObject],
    references: list[dict[str, str]],
    extra_paths: frozenset[tuple[str, ...]] = frozenset(),
) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            registered = (*key_path, key) in extra_paths
            valid_key = isinstance(item, str) and CAS_KEY.fullmatch(item) is not None
            if registered and not valid_key and not (key == "supersedes_key" and item is None):
                raise ContractError("registered nested CAS reference contains an invalid key")
            if valid_key:
                if key not in NESTED_CAS_KEYS and not registered:
                    raise ContractError("unknown nested CAS reference member")
                if item not in inventory:
                    raise IntegrityFailure("nested CAS reference is missing")
                references.append(
                    {
                        "schema": schema,
                        "table": table,
                        "column": column,
                        "member": ".".join((*key_path, key)),
                        "key": item,
                    }
                )
            else:
                _walk_nested(
                    item,
                    schema=schema,
                    table=table,
                    column=column,
                    key_path=(*key_path, key),
                    inventory=inventory,
                    references=references,
                    extra_paths=extra_paths,
                )
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str) and CAS_KEY.fullmatch(item) is not None:
                raise ContractError("bare list CAS reference is unknown structure")
            _walk_nested(
                item,
                schema=schema,
                table=table,
                column=column,
                key_path=key_path,
                inventory=inventory,
                references=references,
            )


def _cas_bytes(cas_path: Path, key: str) -> bytes:
    path = cas_object_path(cas_path, key)
    if not path.is_file() or path.is_symlink() or path.is_junction():
        raise IntegrityFailure("CAS object is missing")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != key.rsplit("/", 1)[-1]:
        raise IntegrityFailure("CAS object hash mismatch")
    return content


def _known_versions(connection: Any, ids: Sequence[str]) -> dict[str, set[str]]:
    known: dict[str, set[str]] = {}
    if not ids:
        return known
    for table, id_column, version_column in REF_TABLE_REGISTRY:
        exists = connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()
        if exists is None or exists[0] is None:
            continue
        identifier = sql.SQL("{}").format(sql.Identifier(*table.split(".", 1)))
        if version_column:
            statement = sql.SQL("SELECT {}, {} FROM {} WHERE {} = ANY(%s)").format(
                sql.Identifier(id_column),
                sql.Identifier(version_column),
                identifier,
                sql.Identifier(id_column),
            )
            rows = connection.execute(statement, (list(ids),)).fetchall()
            for row in rows:
                known.setdefault(str(row[0]), set()).add(str(row[1]))
        else:
            statement = sql.SQL("SELECT {} FROM {} WHERE {} = ANY(%s)").format(
                sql.Identifier(id_column), identifier, sql.Identifier(id_column)
            )
            for row in connection.execute(statement, (list(ids),)).fetchall():
                known.setdefault(str(row[0]), set()).add("1")
    return known


def _resolve_typed_refs(connection: Any, references: Sequence[tuple[str, str]]) -> int:
    candidates: set[str] = set()
    for object_id, _version in references:
        candidates.add(object_id)
        base = REF_SUFFIX.sub("", object_id)
        if base != object_id:
            candidates.add(base)
    known = _known_versions(connection, sorted(candidates))
    for object_id, version in references:
        base = REF_SUFFIX.sub("", object_id)
        exact_versions = known.get(object_id, set())
        if exact_versions:
            if version not in exact_versions:
                raise IntegrityFailure(
                    f"typed reference version does not exist: {object_id}@{version} "
                    f"known={sorted(exact_versions)}"
                )
            continue
        if base != object_id:
            base_versions = known.get(base, set())
            if not base_versions:
                raise IntegrityFailure("typed reference member parent does not exist")
            if version not in base_versions:
                raise IntegrityFailure(
                    f"typed reference version does not exist: {base}@{version} "
                    f"known={sorted(base_versions)}"
                )
            _verify_member_ref(connection, object_id, base, version)
            continue
        if (
            base.startswith(LOGICAL_REF_PREFIXES)
            or SYMBOL_REF.fullmatch(base) is not None
            or base in LOGICAL_REF_FAMILIES
        ):
            continue
        raise IntegrityFailure(f"typed reference object does not exist: {base}@{version}")
    return len(references)


def _schema_for(
    column: tuple[str, str, str] | None,
) -> dict[str, Any] | None:
    if column is None:
        return None
    return CAS_CONTENT_SCHEMAS.get(column)


def _validate_snapshot_shape(column: tuple[str, str, str], content: Any) -> None:
    schema = CAS_CONTENT_SCHEMAS[column]
    if not isinstance(content, dict):
        raise IntegrityFailure("referenced snapshot is not a JSON object")
    missing = set(schema["required"]) - set(content)
    if missing:
        raise IntegrityFailure(
            f"referenced snapshot is missing required members: {column} {sorted(missing)}"
        )
    contract = schema.get("contract")
    if contract is not None and content.get("contract_version") != contract:
        raise IntegrityFailure("referenced snapshot contract version mismatch")
    if column == ("model", "runs", "snapshot_ref"):
        from trading_system.model.application import (
            Command,
            RoutingConfig,
        )
        from trading_system.model.application import (
            canonical as model_canonical,
        )
        from trading_system.model.application import (
            snapshot as model_snapshot,
        )

        command = Command.model_validate(content["command"])
        routing = RoutingConfig.model_validate_json(model_canonical(content["routing"]))
        if model_snapshot(command, routing) != content:
            raise IntegrityFailure("model snapshot is not canonical")
    if column == ("approval", "displays", "content_key"):
        text = content.get("text")
        if not isinstance(text, str):
            raise IntegrityFailure("display text is missing")
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != content.get("display_hash"):
            raise IntegrityFailure("display self hash mismatch")
    if column == ("research", "snapshots", "content_key"):
        model = content.get("model")
        if not isinstance(content.get("method"), str) or not isinstance(model, dict):
            raise IntegrityFailure("research snapshot method/model is incomplete")
        if not {
            "snapshot_ref",
            "snapshot_hash",
            "model_request_id",
            "call_id",
            "input",
            "response",
        } <= set(model):
            raise IntegrityFailure("research snapshot model members are incomplete")
        if not isinstance(model.get("input"), dict) or not isinstance(model.get("response"), str):
            raise IntegrityFailure("research snapshot model input/response is invalid")
    if column == ("pcr", "snapshots", "content_key"):
        pcr_command = content.get("command")
        candidate = content.get("candidate")
        market = content.get("market")
        policy = content.get("policy")
        state = content.get("state")
        if not (
            isinstance(pcr_command, dict)
            and isinstance(candidate, dict)
            and isinstance(market, dict)
            and isinstance(policy, dict)
            and isinstance(state, dict)
        ):
            raise IntegrityFailure("pcr snapshot members are incomplete")
        if not {
            "contract_version",
            "candidate_ref",
            "market_ref",
            "state_ref",
            "plan_id",
            "method",
            "expected_base_version",
            "policy_snapshot_ref",
            "as_of",
        } <= set(pcr_command):
            raise IntegrityFailure("pcr snapshot command is incomplete")
        if not {"candidate_ref", "decision_ref"} <= set(candidate):
            raise IntegrityFailure("pcr snapshot candidate is incomplete")
        if not {"snapshot", "snapshot_ref"} <= set(market):
            raise IntegrityFailure("pcr snapshot market is incomplete")
        if not {"policy_snapshot_ref", "policy_version_ref"} <= set(policy):
            raise IntegrityFailure("pcr snapshot policy is incomplete")
        if not {"state_ref", "portfolio_run_id", "ledger_event_ids"} <= set(state):
            raise IntegrityFailure("pcr snapshot state is incomplete")
    if column == ("decision", "snapshots", "content_key"):
        decision_command = content.get("command")
        thesis = content.get("thesis")
        policy = content.get("policy")
        if not (
            isinstance(decision_command, dict)
            and isinstance(thesis, dict)
            and isinstance(policy, dict)
        ):
            raise IntegrityFailure("decision snapshot members are incomplete")
        if not {"candidate", "decision_id", "thesis_ref"} <= set(decision_command):
            raise IntegrityFailure("decision snapshot command is incomplete")
        if not {"assessment_ref", "contract_version", "hypothesis"} <= set(thesis):
            raise IntegrityFailure("decision snapshot thesis is incomplete")
        if not {"method", "policy_snapshot_ref", "policy_version"} <= set(policy):
            raise IntegrityFailure("decision snapshot policy is incomplete")
    if column == ("thesis", "snapshots", "content_key"):
        thesis_command = content.get("command")
        inspection = content.get("inspection")
        if not (isinstance(thesis_command, dict) and isinstance(inspection, dict)):
            raise IntegrityFailure("thesis snapshot members are incomplete")
        if not {
            "assessment_ref",
            "basis_refs",
            "hypothesis",
            "thesis_id",
        } <= set(thesis_command):
            raise IntegrityFailure("thesis snapshot command is incomplete")
        if not {"actual_consumption", "assessment_ref", "authority"} <= set(inspection):
            raise IntegrityFailure("thesis snapshot inspection is incomplete")
    if column == ("thesis", "valuation_inputs", "content_key"):
        if not isinstance(content.get("command"), dict):
            raise IntegrityFailure("valuation input command is incomplete")
    if column == ("de", "market_versions", "record_key"):
        if not isinstance(content.get("data"), dict) or not isinstance(
            content.get("provenance"), dict
        ):
            raise IntegrityFailure("market record data/provenance is incomplete")
    if column == ("de", "opening_observations", "record_key"):
        for member in ("instrument_ref", "rule_ref", "calendar_ref"):
            ref = content.get(member)
            if not isinstance(ref, dict) or set(ref) != {"object_id", "version"}:
                raise IntegrityFailure("opening observation typed ref is incomplete")
    if column == ("governance", "contexts", "content_key"):
        ref = content.get("subject_ref")
        if not isinstance(ref, dict) or set(ref) != {"object_id", "version"}:
            raise IntegrityFailure("governance context subject ref is incomplete")
    if column == ("governance", "snapshots", "content_key"):
        parameter_key = content.get("parameter_key")
        parameter_hash = content.get("parameter_hash")
        if not isinstance(parameter_key, str) or not isinstance(parameter_hash, str):
            raise IntegrityFailure("governance snapshot parameter fields are incomplete")


def _validate_snapshot_row(
    connection: Any,
    column: tuple[str, str, str],
    content: Any,
    key: str,
    inventory: Mapping[str, CASObject],
) -> None:
    if connection is None:
        return
    if column == ("model", "runs", "snapshot_ref"):
        rows = connection.execute(
            "SELECT snapshot_hash FROM model.runs WHERE snapshot_ref=%s", (key,)
        ).fetchall()
        if not rows or any(str(row[0]) != inventory[key].sha256 for row in rows):
            raise IntegrityFailure("model run snapshot binding mismatch")
    if column == ("research", "snapshots", "content_key"):
        rows = connection.execute(
            "SELECT model_request_id FROM research.snapshots WHERE content_key=%s",
            (key,),
        ).fetchall()
        if not rows:
            raise IntegrityFailure("research snapshot row is missing")
        model = content["model"]
        for row in rows:
            if model.get("model_request_id") != str(row[0]):
                raise IntegrityFailure("research snapshot model request mismatch")
            model_row = connection.execute(
                "SELECT snapshot_ref, snapshot_hash FROM model.runs WHERE id=%s",
                (row[0],),
            ).fetchone()
            if (
                model_row is None
                or model.get("snapshot_ref") != str(model_row[0])
                or model.get("snapshot_hash") != str(model_row[1])
            ):
                raise IntegrityFailure("research snapshot model content mismatch")
    if column == ("pcr", "snapshots", "content_key"):
        # A frozen input snapshot is legal before any Plan row exists.  The
        # authoritative input rebuild and plan output binding are checked by
        # validate_owner_history with the real Owner stores.
        rows = connection.execute(
            """
            SELECT p.id
            FROM pcr.plans p JOIN pcr.snapshots s ON s.id=p.snapshot_id
            WHERE s.content_key=%s
            """,
            (key,),
        ).fetchall()
        for row in rows:
            if content["command"].get("plan_id") != str(row[0]):
                raise IntegrityFailure("pcr snapshot plan binding mismatch")
    if column == ("decision", "snapshots", "content_key"):
        rows = connection.execute(
            "SELECT decision_id FROM decision.snapshots WHERE content_key=%s", (key,)
        ).fetchall()
        if not rows or any(content["command"].get("decision_id") != str(row[0]) for row in rows):
            raise IntegrityFailure("decision snapshot identity mismatch")
    if column == ("thesis", "snapshots", "content_key"):
        rows = connection.execute(
            "SELECT thesis_id FROM thesis.snapshots WHERE content_key=%s", (key,)
        ).fetchall()
        if not rows or any(content["command"].get("thesis_id") != str(row[0]) for row in rows):
            raise IntegrityFailure("thesis snapshot identity mismatch")
    if column == ("approval", "displays", "content_key"):
        rows = connection.execute(
            "SELECT display_hash, plan_hash FROM approval.displays WHERE content_key=%s",
            (key,),
        ).fetchall()
        if not rows or any(
            str(row[0]) != content.get("display_hash") or str(row[1]) != content.get("plan_hash")
            for row in rows
        ):
            raise IntegrityFailure("display row binding mismatch")
    if column == ("de", "market_versions", "record_key"):
        rows = connection.execute(
            "SELECT content FROM de.market_versions WHERE record_key=%s", (key,)
        ).fetchall()
        if not rows or any(row[0] != content for row in rows):
            raise IntegrityFailure("market record row content mismatch")
    if column == ("governance", "versions", "parameter_key"):
        rows = connection.execute(
            "SELECT family, method FROM governance.versions WHERE parameter_key=%s", (key,)
        ).fetchall()
        if not rows:
            raise IntegrityFailure("governance parameter row is missing")
        for family, method in rows:
            required = GOVERNANCE_PARAMETER_REQUIRED.get(str(family))
            if required is None or not required <= set(content):
                raise IntegrityFailure("governance parameter members are incomplete")
            extra = GOVERNANCE_METHOD_REQUIRED.get(str(method))
            if extra is not None and not extra <= set(content):
                raise IntegrityFailure("governance method members are incomplete")
    if column == ("governance", "snapshots", "content_key"):
        parameter_key = content.get("parameter_key")
        parameter_hash = content.get("parameter_hash")
        if not isinstance(parameter_key, str) or parameter_key not in inventory:
            raise IntegrityFailure("governance snapshot parameter object is missing")
        if inventory[parameter_key].sha256 != parameter_hash:
            raise IntegrityFailure("governance snapshot parameter hash mismatch")


def _validate_typed_object(
    connection: Any,
    column: tuple[str, str, str],
    content: Any,
    raw: bytes,
    key: str,
    inventory: Mapping[str, CASObject],
) -> None:
    schema = CAS_CONTENT_SCHEMAS[column]
    kind = schema["kind"]
    if kind == "pdf":
        if not raw.startswith(b"%PDF-") or not raw.rstrip().endswith(b"%%EOF"):
            raise IntegrityFailure("referenced PDF envelope is invalid")
        return
    if kind == "text":
        if not raw.strip():
            raise IntegrityFailure("referenced text object is empty")
        return
    _validate_snapshot_shape(column, content)
    _validate_snapshot_row(connection, column, content, key, inventory)


def _collect_cas_json(
    value: Any,
    *,
    inventory: Mapping[str, CASObject],
    typed_refs: list[tuple[str, str]],
    nested_keys: list[str],
) -> None:
    if isinstance(value, dict):
        if set(value) == {"object_id", "version"} and isinstance(value["object_id"], str):
            typed_refs.append((value["object_id"], str(value["version"])))
            return
        for member, item in value.items():
            if isinstance(item, str) and CAS_KEY.fullmatch(item) is not None:
                if member not in NESTED_CAS_KEYS:
                    raise ContractError("unknown nested CAS reference member")
                if item not in inventory:
                    raise IntegrityFailure("nested CAS reference is missing")
                nested_keys.append(item)
            else:
                _collect_cas_json(
                    item,
                    inventory=inventory,
                    typed_refs=typed_refs,
                    nested_keys=nested_keys,
                )
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str) and CAS_KEY.fullmatch(item) is not None:
                raise ContractError("bare list CAS reference is unknown structure")
            _collect_cas_json(
                item,
                inventory=inventory,
                typed_refs=typed_refs,
                nested_keys=nested_keys,
            )


def _verify_member_ref(connection: Any, object_id: str, base: str, version: str) -> None:
    claim = re.search(r":claim:(\d+)\Z", object_id)
    if claim is not None:
        row = connection.execute(
            "SELECT content FROM research.assessments WHERE id=%s", (base,)
        ).fetchone()
        if row is None or version != "1":
            raise IntegrityFailure("claim member parent is missing")
        claims = row[0].get("claims") if isinstance(row[0], dict) else None
        if not isinstance(claims, list) or int(claim.group(1)) >= len(claims):
            raise IntegrityFailure("claim member does not exist")
        return
    request = re.search(r":request:(\d+)\Z", object_id)
    if request is not None:
        row = connection.execute(
            "SELECT content FROM research.assessments WHERE id=%s", (base,)
        ).fetchone()
        if row is None or version != "1":
            raise IntegrityFailure("request member parent is missing")
        requests = row[0].get("requests") if isinstance(row[0], dict) else None
        if not isinstance(requests, list) or int(request.group(1)) >= len(requests):
            raise IntegrityFailure("request member does not exist")
        return
    if object_id.endswith(":proposal"):
        row = connection.execute(
            "SELECT 1 FROM decision.proposals WHERE decision_id=%s", (base,)
        ).fetchone()
        if row is None or version != "1":
            raise IntegrityFailure("proposal member does not exist")
        return
    raise ContractError("unknown typed reference suffix")


def validate_cas_contents(
    connection: Any,
    cas_path: Path,
    inventory: Mapping[str, CASObject],
    references: Sequence[Mapping[str, str]],
) -> dict[str, Any]:
    columns_by_key: dict[str, set[tuple[str, str, str]]] = {}
    for item in references:
        if item.get("member"):
            continue
        column = (item["schema"], item["table"], item["column"])
        if column not in CAS_CONTENT_SCHEMAS:
            raise ContractError("unknown referenced CAS structure")
        columns_by_key.setdefault(item["key"], set()).add(column)
    parsed: dict[str, tuple[bytes, Any]] = {}
    typed_refs: list[tuple[str, str]] = []
    visited: set[str] = set()

    def scan(key: str) -> None:
        if key in visited:
            return
        visited.add(key)
        raw = _cas_bytes(cas_path, key)
        try:
            content: Any = json.loads(raw)
        except UnicodeDecodeError, json.JSONDecodeError:
            parsed[key] = (raw, None)
            return
        parsed[key] = (raw, content)
        nested: list[str] = []
        _collect_cas_json(
            content,
            inventory=inventory,
            typed_refs=typed_refs,
            nested_keys=nested,
        )
        for child in nested:
            scan(child)

    for key in sorted(inventory):
        scan(key)
    for key, columns in columns_by_key.items():
        raw, content = parsed[key]
        for column in columns:
            _validate_typed_object(connection, column, content, raw, key, inventory)
    typed_count = _resolve_typed_refs(connection, typed_refs)
    return {
        "objects": len(visited),
        "typed_refs": typed_count,
        "typed_objects": len({item[0] for item in typed_refs}),
        "content_sha256": canonical_digest(
            {
                "objects": sorted(visited),
                "columns": [
                    {"key": key, "column": list(column)}
                    for key, columns in sorted(columns_by_key.items())
                    for column in sorted(columns)
                ],
            }
        ),
    }


def reference_closure(
    connection: Any,
    inventory: Mapping[str, CASObject],
    cas_path: Path | None = None,
    *,
    closure_mode: str = CLOSURE_MODE_LEGACY,
) -> dict[str, Any]:
    """Bind CAS objects to frozen database references.

    The default mode keeps the original 0023 registry.  The explicit Learning
    v2 mode additionally recognizes ``learning.inputs.content_key`` and
    ``learning.horizons.horizon_key`` only when the same snapshot reports a
    0025/0026 revision.  It does not follow the predecessor lineage or the
    internal Plan/State/Market typed references inside a Learning CAS
    original: ``maintenance_recovery_checks.verify_learning_owner_origins``
    covers that separate segment through the original Owner readers.  This
    SQL closure alone is therefore not a complete RecoverySet proof.
    """
    from trading_system.platform.recovery_contracts import CAS_COMPANION_HASH

    if closure_mode == CLOSURE_MODE_LEGACY:
        learning_v2 = False
        revision: str | None = None
    elif closure_mode == CLOSURE_MODE_LEARNING_V2:
        if cas_path is not None:
            raise ContractError("Learning v2 closure currently supports SQL references only")
        for key, member in inventory.items():
            if key != member.key or key != f"sha256/{member.sha256[:2]}/{member.sha256}":
                raise IntegrityFailure("Learning v2 CAS inventory key and digest disagree")
        if connection.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
            raise ContractError("Learning v2 closure requires an active read-only snapshot")
        isolation, read_only = connection.execute(
            "SELECT pg_catalog.current_setting('transaction_isolation'), "
            "pg_catalog.current_setting('transaction_read_only')"
        ).fetchone()
        if (isolation, read_only) != ("repeatable read", "on"):
            raise ContractError("Learning v2 closure requires a repeatable-read read-only snapshot")
        learning_v2 = True
        observed = [
            str(row[0])
            for row in connection.execute(
                "SELECT version_num FROM public.alembic_version"
            ).fetchall()
        ]
        if len(observed) != 1 or observed[0] not in LEARNING_CLOSURE_REVISIONS:
            raise ContractError(
                f"Learning v2 closure requires one 0025/0026 revision; observed {observed!r}"
            )
        if connection.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_class AS relation "
            "JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid=relation.relnamespace "
            "WHERE namespace.nspname='learning' AND relation.relname IN "
            "('inputs','results','horizons') AND pg_catalog.row_security_active(relation.oid))"
        ).fetchone()[0]:
            raise ContractError("Learning v2 closure cannot observe all Learning rows")
        revision = observed[0]
    else:
        raise ContractError(f"unknown closure mode: {closure_mode!r}")

    columns = CAS_REFERENCE_COLUMNS + (LEARNING_CAS_REFERENCE_COLUMNS if learning_v2 else ())
    companions = dict(CAS_COMPANION_HASH)
    if learning_v2:
        companions.update(LEARNING_CAS_COMPANION_HASH)

    references: list[dict[str, str]] = []
    registered = set(columns)
    for schema, table, column in columns:
        identifier = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
        companion = companions.get((schema, table, column))
        select_columns = [sql.Identifier(column)]
        if companion is not None:
            select_columns.append(sql.Identifier(companion))
        if (schema, table, column) == ("de", "raw_artifacts", "storage_key"):
            select_columns.extend([sql.Identifier("sha256"), sql.Identifier("byte_length")])
        statement = sql.SQL("SELECT {} FROM {}").format(
            sql.SQL(", ").join(select_columns), identifier
        )
        for row in connection.execute(statement).fetchall():
            key = str(row[0])
            if CAS_KEY.fullmatch(key) is None:
                raise ContractError("registered CAS column contains an invalid key")
            item = inventory.get(key)
            if item is None:
                raise IntegrityFailure("registered CAS reference is missing")
            if companion is not None and str(row[1]) != item.sha256:
                raise IntegrityFailure("CAS companion hash mismatch")
            if (schema, table, column) == ("de", "raw_artifacts", "storage_key"):
                if str(row[2]) != item.sha256 or int(row[3]) != item.size:
                    raise IntegrityFailure("raw artifact identity mismatch")
            references.append(
                {
                    "schema": schema,
                    "table": table,
                    "column": column,
                    "member": "",
                    "key": key,
                }
            )

    # Detect a CAS-shaped value in any unregistered text column.  This is a
    # secondary detector; the explicit column registry above is authoritative.
    text_columns = connection.execute(
        """
        SELECT table_schema, table_name, column_name
        FROM information_schema.columns
        WHERE table_schema NOT IN ('pg_catalog','information_schema')
          AND data_type IN ('text','character varying','character')
        ORDER BY table_schema, table_name, column_name
        """
    ).fetchall()
    for schema, table, column in text_columns:
        if (str(schema), str(table), str(column)) in registered:
            continue
        identifier = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
        values = connection.execute(
            sql.SQL("SELECT DISTINCT {} FROM {} WHERE {} LIKE %s").format(
                sql.Identifier(column), identifier, sql.Identifier(column)
            ),
            ("sha256/%",),
        ).fetchall()
        for value in values:
            if CAS_KEY.fullmatch(str(value[0])) is not None:
                raise ContractError("CAS reference exists in an unregistered column")

    nested_references: list[dict[str, str]] = []
    json_columns = connection.execute(
        """
        SELECT table_schema, table_name, column_name
        FROM information_schema.columns
        WHERE table_schema NOT IN ('pg_catalog','information_schema')
          AND data_type IN ('jsonb','json')
        ORDER BY table_schema, table_name, column_name
        """
    ).fetchall()
    if learning_v2 and not LEARNING_NESTED_CAS_KEYS.keys() <= set(json_columns):
        raise ContractError("Learning v2 closure requires visible registered JSON columns")
    for schema, table, column in json_columns:
        identifier = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
        rows = connection.execute(
            sql.SQL("SELECT {} FROM {} WHERE {} IS NOT NULL").format(
                sql.Identifier(column), identifier, sql.Identifier(column)
            )
        ).fetchall()
        extra_paths = (
            LEARNING_NESTED_CAS_KEYS.get((str(schema), str(table), str(column)), frozenset())
            if learning_v2
            else frozenset()
        )
        for row in rows:
            _walk_nested(
                row[0],
                schema=str(schema),
                table=str(table),
                column=str(column),
                key_path=(),
                inventory=inventory,
                references=nested_references,
                extra_paths=extra_paths,
            )

    unique_references = {
        (
            item["schema"],
            item["table"],
            item["column"],
            item["member"],
            item["key"],
        ): item
        for item in references
    }
    unique_nested = {
        (
            item["schema"],
            item["table"],
            item["column"],
            item["member"],
            item["key"],
        ): item
        for item in nested_references
    }
    all_references = [unique_references[key] for key in sorted(unique_references)] + [
        unique_nested[key] for key in sorted(unique_nested)
    ]
    referenced = {item["key"] for item in all_references}
    unreferenced = sorted(set(inventory) - referenced)
    cas_content = (
        validate_cas_contents(connection, cas_path, inventory, all_references)
        if cas_path is not None
        else {
            "objects": 0,
            "typed_refs": 0,
            "typed_objects": 0,
            "content_sha256": canonical_digest({"skipped": True}),
        }
    )
    document = {
        "references": [unique_references[key] for key in sorted(unique_references)],
        "nested_references": [unique_nested[key] for key in sorted(unique_nested)],
        "object_count": len(inventory),
        "referenced_count": len(referenced),
        "unreferenced_count": len(unreferenced),
        "unreferenced": unreferenced,
        "cas_content": cas_content,
    }
    if learning_v2:
        document["closure_mode"] = CLOSURE_MODE_LEARNING_V2
        document["schema_revision"] = revision
        document["coverage"] = {
            "scope": "SQL_CAS_REFERENCES_ONLY",
            "cas_origin_typed_chain": "NOT_COVERED",
            "owner_origin_segment": "REQUIRED_SEPARATELY",
            "complete_recovery_set": False,
        }
    document["closure_sha256"] = canonical_digest(document)
    return document


def owner_rebuild(spec: ConnectionSpec) -> list[dict[str, Any]]:
    url = URL.create(
        "postgresql+psycopg",
        username=spec.user,
        password=spec.password,
        host=spec.host,
        port=spec.port,
        database=spec.database,
    )
    engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})
    result: list[dict[str, Any]] = []
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT run_id, version FROM portfolio.accounting_states "
                    "ORDER BY run_id, version"
                )
            ).all()
            for run_id, version in rows:
                value = read_state(connection, {"object_id": run_id, "version": version})
                result.append(
                    {
                        "run_id": str(run_id),
                        "version": int(version),
                        "state_sha256": canonical_digest(value),
                    }
                )
    finally:
        engine.dispose()
    return result


def validate_owner_history(spec: ConnectionSpec, cas_path: Path) -> dict[str, int]:
    """Reuse the formal Owner historical `_load` for every owned snapshot.

    The composition root builds the real Research/Thesis/Decision/PC&R stores;
    each `_load` re-resolves authoritative members and compares the exact
    frozen bytes.  PC&R input snapshots are validated even when no Plan row
    exists yet, so a legal frozen-but-unpublished input is not called corrupt.
    """
    import io

    from trading_system.platform.cas import LocalCAS
    from trading_system.platform.clock import SystemClock
    from trading_system.platform.observability import StructuredLogger
    from trading_system.platform.secrets import SecretRedactor
    from trading_system.thesis_cli import build_plan_store

    url = URL.create(
        "postgresql+psycopg",
        username=spec.user,
        password=spec.password,
        host=spec.host,
        port=spec.port,
        database=spec.database,
    )
    engine = create_engine(
        url,
        hide_parameters=True,
        connect_args={"connect_timeout": 5, "options": "-c role=ts_test"},
    )
    try:
        cas = LocalCAS(cas_path)
        redactor = SecretRedactor()
        clock = SystemClock()
        logger = StructuredLogger(io.StringIO(), clock, redactor)
        plans = build_plan_store(engine, cas, clock, logger, redactor)
        decision = cast(Any, plans.candidates)
        thesis = cast(Any, decision.theses)
        research = cast(Any, thesis.assessments)
        counts: dict[str, int] = {}
        with engine.connect() as connection:
            for name, store, table in (
                ("research", research, "research.snapshots"),
                ("thesis", thesis, "thesis.snapshots"),
                ("decision", decision, "decision.snapshots"),
            ):
                ids = [
                    str(row[0])
                    for row in connection.execute(text(f"SELECT id FROM {table} ORDER BY id")).all()
                ]
                for snapshot_id in ids:
                    try:
                        store._load(  # noqa: SLF001 - Owner historical read-only load
                            connection,
                            {
                                "input_snapshot_ref": {
                                    "object_id": snapshot_id,
                                    "version": "1",
                                }
                            },
                            historical=True,
                        )
                    except (KeyError, ValueError) as exc:
                        raise IntegrityFailure(f"owner history {name} snapshot mismatch") from exc
                counts[name] = len(ids)
            snapshot_ids = [
                str(row[0])
                for row in connection.execute(
                    text("SELECT id FROM pcr.snapshots ORDER BY id")
                ).all()
            ]
            frozen_by_id: dict[str, dict[str, Any]] = {}
            for snapshot_id in snapshot_ids:
                try:
                    _, frozen = plans._load(  # noqa: SLF001 - Owner historical load
                        connection,
                        {
                            "input_snapshot_ref": {
                                "object_id": snapshot_id,
                                "version": "1",
                            }
                        },
                        historical=True,
                    )
                except (KeyError, ValueError) as exc:
                    raise IntegrityFailure("owner history pcr snapshot mismatch") from exc
                frozen_by_id[snapshot_id] = frozen
            counts["pcr"] = len(snapshot_ids)
            plan_rows = connection.execute(
                text(
                    """
                    SELECT p.id, p.snapshot_id, p.run_id, p.request_id,
                           p.attempt_id, p.generated_at, p.content,
                           p.completion_id, pub.completion_id
                    FROM pcr.plans p
                    LEFT JOIN pcr.publications pub ON pub.plan_id=p.id
                    ORDER BY p.id
                    """
                )
            ).all()
            for row in plan_rows:
                snapshot_id = str(row[1])
                snapshot_frozen = frozen_by_id.get(snapshot_id)
                if snapshot_frozen is None:
                    raise IntegrityFailure("pcr plan snapshot is missing")
                try:
                    expected = plans._content(  # noqa: SLF001 - Owner reconstructor
                        snapshot_id,
                        snapshot_frozen,
                        str(row[2]),
                        str(row[3]),
                        str(row[4]),
                        row[5],
                    )
                except (KeyError, ValueError) as exc:
                    raise IntegrityFailure("pcr snapshot frozen combination mismatch") from exc
                if row[6] != expected:
                    raise IntegrityFailure("pcr snapshot frozen combination mismatch")
                if row[8] is not None and str(row[8]) != str(row[7]):
                    raise IntegrityFailure("pcr publication completion mismatch")
        return counts
    finally:
        engine.dispose()


def _write_artifact(directory: Path, name: str, value: Any) -> str:
    path = directory / name
    write_json_new(path, value if isinstance(value, Mapping) else {"value": value})
    return file_sha256(path)


def _stage_log(
    run_dir: Path,
    identity: str,
    name: str,
    action: Callable[[], dict[str, Any]],
    *,
    passwords: Sequence[str],
) -> StageResult:
    started = _now()
    directory = evidence_dir(run_dir, identity)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_path = directory / f"{name}.log"
    _write_log(
        log_path,
        [{"stage": name, "event": "START", "at": _iso(started)}],
    )
    summary: dict[str, Any] = {}
    error_category: str | None = None
    try:
        summary = action()
        exit_code = 0
    except BaseException as exc:
        error_category = getattr(exc, "category", type(exc).__name__)
        exit_code = 1
        ended = _now()
        failure_summary = {"failure": error_category}
        _write_log(
            log_path,
            [
                {"stage": name, "event": "START", "at": _iso(started)},
                {
                    "stage": name,
                    "event": "END",
                    "at": _iso(ended),
                    "exit_code": exit_code,
                    "error_category": error_category,
                    "summary": {
                        "detail": _redact(str(exc), passwords),
                        **failure_summary,
                    },
                },
            ],
        )
        try:
            cast(Any, exc).stage_record = StageRecord(
                name=name,
                started_at=started,
                ended_at=ended,
                exit_code=exit_code,
                error_category=error_category,
                evidence_sha256=file_sha256(log_path),
                summary=failure_summary,
            )
        except Exception:
            pass
        raise
    finally:
        if error_category is None:
            ended = _now()
            _write_log(
                log_path,
                [
                    {"stage": name, "event": "START", "at": _iso(started)},
                    {
                        "stage": name,
                        "event": "END",
                        "at": _iso(ended),
                        "exit_code": exit_code,
                        "error_category": None,
                        "summary": summary,
                    },
                ],
            )
    ended = _now()
    return StageResult(
        StageRecord(
            name=name,
            started_at=started,
            ended_at=ended,
            exit_code=exit_code,
            error_category=None,
            evidence_sha256=file_sha256(log_path),
            summary=summary,
        ),
        summary,
    )


def _mark_boundary(
    run_dir: Path,
    identity: str,
    boundary: str,
    summary: Mapping[str, Any],
) -> None:
    if boundary not in BOUNDARIES:
        raise ContractError("unknown fault boundary")
    directory = evidence_dir(run_dir, identity)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_json_new(
        directory / f"boundary-{boundary}-{uuid4()}.json",
        {
            "boundary": boundary,
            "pid": os.getpid(),
            "reached_at": _iso(_now()),
            "summary": dict(summary),
        },
    )


def _fault(
    fault: str | None,
    boundary: str,
    run_dir: Path,
    identity: str,
    summary: Mapping[str, Any],
    exit_fn: Callable[[int], Any],
) -> None:
    if fault != boundary:
        return
    _mark_boundary(run_dir, identity, boundary, summary)
    exit_fn(17)


# Only members whose names are already fixed by the layout are read. The
# personal manifest has no artifact-name map; its coordination evidence member
# is the single fixed name below rather than a caller-supplied path.
_PERSONAL_SET_ARTIFACTS = tuple(
    (name, field) for name, _, field in _PERSONAL_INVENTORY_ARTIFACTS
) + (("closure.json", "closure_sha256"),)


@dataclass(frozen=True)
class PersonalRecoveryReadback:
    manifest: PersonalRecoveryManifest
    set_path: Path
    manifest_path: Path
    manifest_file_sha256: str
    database_path: Path
    cas_path: Path
    artifact_paths: dict[str, Path]
    coordination_path: Path
    coordination_evidence: PersonalCoordinationEvidence
    cas_objects: tuple[CASObject, ...]
    cas_total_bytes: int


def _personal_member_file(root: Path, name: str) -> Path:
    path = root / name
    if path.is_symlink() or path.is_junction() or not is_regular_file(path):
        raise IntegrityFailure(f"personal RecoverySet member {name} is missing")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise IntegrityFailure(f"personal RecoverySet member {name} is missing") from exc
    if resolved.parent != root:
        raise PathError(f"personal RecoverySet member {name} escapes the set")
    return resolved


def _personal_member_directory(root: Path, name: str) -> Path:
    path = root / name
    if path.is_symlink() or path.is_junction() or not path.is_dir():
        raise PathError(f"personal RecoverySet member {name} is missing")
    resolved = ensure_no_symlink(path, f"personal RecoverySet member {name}")
    if resolved.parent != root or not resolved.is_dir():
        raise PathError(f"personal RecoverySet member {name} escapes the set")
    return resolved


def read_personal_recovery_set(
    set_path: str | Path,
    *,
    expected_manifest_sha256: str,
    expected_resource: ResourceIdentity,
    expected_revision: str,
) -> PersonalRecoveryReadback:
    """Byte-check one already-admitted `t18p.recovery-set@1` directory.

    This reads only the fixed members below the supplied set directory. It does
    not discover sets, create a completion marker, sign anything, or treat a
    successful read as RecoverySet admission, restore, or Owner verification.

    ``expected_manifest_sha256`` is the independent copy of the typed canonical
    ``manifest.manifest_sha256``. It is checked after the embedded digest and
    before any other member is opened. The fixed ``coordination.json`` member
    binds the CLOSED boundary and collection interval to the manifest source,
    and its raw bytes must match ``manifest.coordination_evidence_sha256``.
    A correct read of that member does not prove the coordination lock was
    held, that the completion marker exists, or that approval was granted.
    The five fixed artifact names map to ``structure_sha256`` (schema.json),
    ``content_sha256`` (content.json), ``roles_sha256`` (permissions.json),
    ``sequences_sha256`` (sequences.json), and ``closure_sha256``
    (closure.json); each expected value is the member's raw file SHA-256.
    """
    return _read_personal_recovery_set(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=expected_resource,
        expected_revision=expected_revision,
        verify_closure_file=True,
    )


def read_completed_personal_recovery_set(
    set_path: str | Path,
    *,
    expected_manifest_sha256: str,
    expected_resource: ResourceIdentity,
    expected_revision: str,
) -> tuple[PersonalRecoveryReadback, PersonalRecoveryCompletion]:
    """Read a fully published set; a staged-only set is incomplete by contract."""
    if not isinstance(expected_manifest_sha256, str) or (
        re.fullmatch(r"[0-9a-f]{64}", expected_manifest_sha256) is None
    ):
        raise ContractError("expected manifest digest is invalid")
    if not isinstance(expected_resource, ResourceIdentity) or not expected_revision:
        raise ContractError("personal RecoverySet requires an independent source binding")
    candidate = Path(set_path)
    if not candidate.is_absolute():
        raise PathError("personal RecoverySet path must be absolute")
    root = ensure_no_symlink(candidate, "personal RecoverySet")
    if not root.is_dir():
        raise PathError("personal RecoverySet must be a directory")
    completion_candidate = root / "completion.json"
    if completion_candidate.is_symlink() or completion_candidate.is_junction():
        raise ContractError("personal completion marker must not be a link")
    if not completion_candidate.exists():
        raise IncompleteSetError("personal RecoverySet completion marker is missing")
    readback = read_personal_recovery_set(
        root,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=expected_resource,
        expected_revision=expected_revision,
    )
    completion = load_personal_completion(
        _personal_member_file(readback.set_path, "completion.json"),
        manifest=readback.manifest,
        expected_manifest_file_sha256=readback.manifest_file_sha256,
    )
    return readback, completion


def _read_personal_recovery_set(
    set_path: str | Path,
    *,
    expected_manifest_sha256: str,
    expected_resource: ResourceIdentity,
    expected_revision: str,
    verify_closure_file: bool,
) -> PersonalRecoveryReadback:
    if (
        not isinstance(expected_manifest_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_manifest_sha256) is None
    ):
        raise ContractError("expected manifest digest is invalid")
    if not isinstance(expected_resource, ResourceIdentity) or not expected_revision:
        raise ContractError("personal RecoverySet requires an independent source binding")
    candidate = Path(set_path)
    if not candidate.is_absolute():
        raise PathError("personal RecoverySet path must be absolute")
    root = ensure_no_symlink(candidate, "personal RecoverySet")
    if not root.is_dir():
        raise PathError("personal RecoverySet must be a directory")

    manifest_path = _personal_member_file(root, "manifest.json")
    manifest = load_personal_manifest(
        manifest_path,
        expected_resource=expected_resource,
        expected_revision=expected_revision,
    )
    canonical = canonical_bytes(manifest.model_dump(mode="json"))
    with manifest_path.open("rb") as stream:
        raw = stream.read(len(canonical) + 2)
    if raw not in (canonical, canonical + b"\n"):
        raise IntegrityFailure("personal RecoverySet manifest is not canonical")
    if manifest.manifest_sha256 != expected_manifest_sha256:
        raise IntegrityFailure("personal RecoverySet manifest digest does not match")
    manifest_file_sha256 = hashlib.sha256(raw).hexdigest()

    coordination_path = _personal_member_file(root, PERSONAL_COORDINATION_MEMBER)
    coordination = load_personal_coordination(
        coordination_path,
        expected_sha256=manifest.coordination_evidence_sha256,
    )
    source = manifest.source
    if coordination.resource != source.resource:
        raise IntegrityFailure("coordination resource does not match the manifest source")
    if coordination.state != source.state:
        raise IntegrityFailure("coordination state does not match the manifest source")
    if coordination.epoch != source.epoch:
        raise IntegrityFailure("coordination epoch does not match the manifest source")
    if coordination.operation_id != source.operation_id:
        raise IntegrityFailure("coordination operation does not match the manifest source")
    if coordination.closed_at != source.closed_at:
        raise IntegrityFailure("coordination closed_at does not match the manifest source")
    if coordination.ended_at > manifest.created_at:
        raise IntegrityFailure("coordination collection ends after manifest creation")

    artifact_paths: dict[str, Path] = {}
    for name, field in _PERSONAL_SET_ARTIFACTS:
        path = _personal_member_file(root, name)
        if (name != "closure.json" or verify_closure_file) and (
            file_sha256(path) != getattr(manifest, field)
        ):
            raise IntegrityFailure(f"personal RecoverySet {name} digest mismatch")
        artifact_paths[name] = path

    database_path = _personal_member_file(root, "db.dump")
    if database_path.stat().st_size != manifest.database.size:
        raise IntegrityFailure("personal RecoverySet dump size mismatch")
    if file_sha256(database_path) != manifest.database.sha256:
        raise IntegrityFailure("personal RecoverySet dump digest mismatch")

    cas_path = _personal_member_directory(root, "cas")
    cas_objects, cas_total = _cas_inventory(cas_path, strict=True)
    if cas_objects != list(manifest.cas.objects):
        raise IntegrityFailure("personal RecoverySet CAS inventory mismatch")
    if cas_total != manifest.cas.total_bytes:
        raise IntegrityFailure("personal RecoverySet CAS total size mismatch")
    if _cas_inventory_digest(cas_objects) != manifest.cas.inventory_sha256:
        raise IntegrityFailure("personal RecoverySet CAS digest mismatch")
    if len(cas_objects) != manifest.cas.object_count:
        raise IntegrityFailure("personal RecoverySet CAS object count mismatch")

    return PersonalRecoveryReadback(
        manifest=manifest,
        set_path=root,
        manifest_path=manifest_path,
        manifest_file_sha256=manifest_file_sha256,
        database_path=database_path,
        cas_path=cas_path,
        artifact_paths=artifact_paths,
        coordination_path=coordination_path,
        coordination_evidence=coordination,
        cas_objects=tuple(cas_objects),
        cas_total_bytes=cas_total,
    )


_OWNER_CLOSURE_REQUIRED_KEYS = frozenset(
    {
        "references",
        "nested_references",
        "object_count",
        "referenced_count",
        "unreferenced_count",
        "unreferenced",
        "cas_content",
        "closure_mode",
        "schema_revision",
        "coverage",
        "sql_closure_sha256",
        "owner_evidence_segments",
        "learning_owner_origins",
        "staged_cas_binding",
        "closure_sha256",
    }
)
_OWNER_CLOSURE_SEGMENT_KEYS = frozenset(
    {
        "segment_version",
        "segment_type",
        "verifier",
        "integrity_type",
        "schema_revision",
        "counts",
        "recorded_count",
        "empty",
        "segment_sha256",
        "sql_closure_sha256",
        "source_cas_inventory_sha256",
        "staged_cas_inventory_sha256",
        "coverage",
        "evidence_segment_sha256",
    }
)
_OWNER_CLOSURE_SCHEDULER_KEYS = frozenset({"bundle_version", "source_admission_timezone"})
_OWNER_CLOSURE_ORIGIN_KEYS = frozenset(
    {
        "segment_version",
        "schema_revision",
        "origin_count",
        "empty",
        "origins_sha256",
        "origins",
        "sql_closure_sha256",
        "source_cas_inventory_sha256",
        "staged_cas_inventory_sha256",
        "coverage",
        "owner_segment_sha256",
    }
)
_OWNER_CLOSURE_BINDING_KEYS = frozenset(
    {
        "binding_version",
        "closure_mode",
        "schema_revision",
        "source",
        "staged",
        "coverage",
    }
)
_OWNER_CLOSURE_BINDING_SIDE_KEYS = frozenset(
    {"file_identity", "object_count", "total_bytes", "inventory_sha256"}
)


def _owner_closure_hash(value: Any, message: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise IntegrityFailure(message)
    return value


def _owner_closure_document(raw: bytes) -> dict[str, Any]:
    """Parse the already-read bytes and reject duplicate JSON keys."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ContractError("personal closure contains duplicate keys")
            result[key] = value
        return result

    try:
        value: Any = json.loads(raw, object_pairs_hook=unique)
    except UnicodeDecodeError, json.JSONDecodeError:
        raise ContractError("personal closure is not valid UTF-8 JSON") from None
    if not isinstance(value, dict):
        raise ContractError("personal closure must be a JSON object")
    return cast(dict[str, Any], value)


def _owner_closure_binding_side(value: Any, label: str) -> tuple[int, int, str, str]:
    if not isinstance(value, Mapping) or set(value) != _OWNER_CLOSURE_BINDING_SIDE_KEYS:
        raise IntegrityFailure(f"Owner closure {label} CAS binding is malformed")
    identity = value["file_identity"]
    object_count = value["object_count"]
    total_bytes = value["total_bytes"]
    if (
        not isinstance(identity, str)
        or not identity
        or type(object_count) is not int
        or object_count < 0
        or type(total_bytes) is not int
        or total_bytes < 0
    ):
        raise IntegrityFailure(f"Owner closure {label} CAS binding is malformed")
    inventory_sha256 = _owner_closure_hash(
        value["inventory_sha256"], f"Owner closure {label} CAS digest is invalid"
    )
    return object_count, total_bytes, inventory_sha256, identity


def _owner_closure_origins(
    document: Mapping[str, Any],
    manifest: PersonalRecoveryManifest,
    *,
    sql_closure_sha256: str,
    source_cas_inventory_sha256: str,
    revision: str,
) -> str:
    """Check the learning-origins segment and return its derived digest.

    The existing post-copy binding primitive is rerun without its own derived
    field, and the complete result must equal the stored segment.
    """
    origins_document = document.get("learning_owner_origins")
    if (
        not isinstance(origins_document, Mapping)
        or set(origins_document) != _OWNER_CLOSURE_ORIGIN_KEYS
    ):
        raise IntegrityFailure("Learning Owner origin segment is not the bounded profile")
    rows = origins_document["origins"]
    if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
        raise IntegrityFailure("Learning Owner origin segment rows are malformed")
    object_keys = {item.key for item in manifest.cas.objects}
    for row in rows:
        if set(row) != {"horizon_key", "plan_ref", "state_ref", "market_ref"}:
            raise IntegrityFailure("Learning Owner origin segment rows are malformed")
        if any(not isinstance(value, str) or not value for value in row.values()):
            raise IntegrityFailure("Learning Owner origin segment rows are malformed")
        if row["horizon_key"] not in object_keys:
            raise IntegrityFailure("Learning Owner horizon is outside the manifest CAS inventory")
    candidate = dict(origins_document)
    candidate.pop("owner_segment_sha256")
    rebound = _bind_learning_owner_origins_to_staged_cas(
        candidate,
        expected_revision=revision,
        sql_closure_sha256=sql_closure_sha256,
        source_cas_inventory_sha256=source_cas_inventory_sha256,
        staged_cas_inventory_sha256=manifest.cas.inventory_sha256,
    )
    if rebound != dict(origins_document):
        raise IntegrityFailure("Learning Owner origin segment does not bind the staged CAS")
    return _owner_closure_hash(
        rebound["owner_segment_sha256"],
        "Learning Owner origin segment digest is invalid",
    )


def _owner_closure_segment_expectation(
    name: str,
    segment: Any,
    *,
    revision: str,
    sql_closure_sha256: str,
    source_cas_inventory_sha256: str,
    staged_cas_inventory_sha256: str,
    expected_source_timezone: str | None,
) -> PersonalOwnerEvidenceExpectation:
    """Check one bounded Owner segment and return its typed comparison digest.

    The existing post-copy binding primitive is rerun from its pre-binding
    coverage value without its own derived field, and the complete result must
    equal the stored segment.
    """
    scheduler = name == _SCHEDULER_EVIDENCE_SEGMENT
    expected_keys = _OWNER_CLOSURE_SEGMENT_KEYS | (
        _OWNER_CLOSURE_SCHEDULER_KEYS if scheduler else frozenset()
    )
    if not isinstance(segment, Mapping) or set(segment) != expected_keys:
        raise IntegrityFailure(f"{name} segment is not the bounded Owner profile")
    candidate = dict(segment)
    candidate.pop("evidence_segment_sha256")
    coverage = candidate["coverage"]
    if not isinstance(coverage, Mapping):
        raise IntegrityFailure(f"{name} segment coverage is not bounded")
    candidate["coverage"] = {
        **dict(coverage),
        "staged_cas": "PENDING_COPY_BINDING",
    }
    rebound = _bind_owner_evidence_segment_to_staged_cas(
        candidate,
        expected_name=name,
        expected_revision=revision,
        sql_closure_sha256=sql_closure_sha256,
        source_cas_inventory_sha256=source_cas_inventory_sha256,
        staged_cas_inventory_sha256=staged_cas_inventory_sha256,
    )
    if rebound != dict(segment):
        raise IntegrityFailure(f"{name} segment does not bind the staged CAS or derived digest")
    source_timezone: str | None = None
    if scheduler:
        timezone_key = segment["source_admission_timezone"]
        if timezone_key != expected_source_timezone:
            raise IntegrityFailure(
                f"{name} source admission timezone differs from the independent expectation"
            )
        source_timezone = timezone_key
    counts = segment["counts"]
    recorded_count = segment["recorded_count"]
    _owner_closure_hash(segment["segment_sha256"], f"{name} segment digest is invalid")
    evidence_segment_sha256 = _owner_closure_hash(
        segment["evidence_segment_sha256"], f"{name} segment derived digest is invalid"
    )
    return PersonalOwnerEvidenceExpectation(
        segment_type=name,
        verifier=segment["verifier"],
        integrity_type=segment["integrity_type"],
        schema_revision=cast(Literal["0025_learning_review", "0026_scheduler"], revision),
        counts=dict(counts),
        recorded_count=recorded_count,
        empty=segment["empty"],
        segment_sha256=segment["segment_sha256"],
        evidence_segment_sha256=evidence_segment_sha256,
        source_admission_timezone=source_timezone,
    )


def _owner_closure_expected_timezone(value: str | ZoneInfo | None, revision: str) -> str | None:
    if value is None:
        if revision == _SCHEDULER_REVISION:
            raise ContractError(
                "0026 Owner closure requires the expected source admission timezone"
            )
        return None
    key = value.key if isinstance(value, ZoneInfo) else value
    if not isinstance(key, str) or not key:
        raise ContractError("expected Owner source timezone is not a valid IANA zone")
    try:
        ZoneInfo(key)
    except ValueError, ZoneInfoNotFoundError:
        raise ContractError("expected Owner source timezone is not a valid IANA zone") from None
    if revision != _SCHEDULER_REVISION:
        raise ContractError("expected Owner source timezone applies only to 0026")
    return key


def read_personal_owner_closure(
    set_path: str | Path,
    *,
    expected_manifest_sha256: str,
    expected_resource: ResourceIdentity,
    expected_revision: str,
    expected_source_timezone: str | ZoneInfo | None = None,
) -> PersonalOwnerClosureExpectation:
    """Read bounded Owner digests from an independently pinned RecoverySet.

    The function performs exactly one bounded read of the fixed ``closure.json``
    member and compares those same bytes with ``manifest.closure_sha256``.
    It then checks the closure self-digest, the fixed 0025 three-segment or 0026
    four-segment set, the exact staged CAS inventory and SQL closure binding,
    each segment verifier/type/count/derived digest and its bounded coverage,
    and the 0026 source admission timezone against the caller's independent
    expectation.

    The returned value is only a typed comparison target for a later target
    recomputation. The manifest's ``coordination.json`` still binds only the
    CLOSED boundary and collection interval; this read does not prove the lock
    was held, that a completion marker or approval exists, that restore or
    Owner verification passed, or any Authority/P3 status.
    """
    readback = _read_personal_recovery_set(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=expected_resource,
        expected_revision=expected_revision,
        verify_closure_file=False,
    )
    manifest = readback.manifest
    revision = manifest.source.revision
    timezone_key = _owner_closure_expected_timezone(expected_source_timezone, revision)
    closure_path = _personal_member_file(readback.set_path, "closure.json")
    try:
        with closure_path.open("rb") as stream:
            raw = stream.read(MAX_DOCUMENT_BYTES + 1)
    except OSError:
        raise IntegrityFailure("personal closure cannot be read") from None
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ContractError("personal closure is too large")
    if hashlib.sha256(raw).hexdigest() != manifest.closure_sha256:
        raise IntegrityFailure("personal closure digest does not match the manifest")
    document = _owner_closure_document(raw)
    canonical = canonical_bytes(document)
    if raw not in (canonical, canonical + b"\n"):
        raise IntegrityFailure("personal closure is not canonical")
    if set(document) != _OWNER_CLOSURE_REQUIRED_KEYS:
        raise IntegrityFailure("personal closure member set is not the bounded Owner profile")
    closure_document_sha256 = _owner_closure_hash(
        document["closure_sha256"], "personal closure digest is invalid"
    )
    without_closure_digest = {
        key: value for key, value in document.items() if key != "closure_sha256"
    }
    if canonical_digest(without_closure_digest) != closure_document_sha256:
        raise IntegrityFailure("personal closure self-digest is inconsistent")
    if document["closure_mode"] != CLOSURE_MODE_LEARNING_V2:
        raise IntegrityFailure("personal closure is not in the Learning v2 mode")
    if document["schema_revision"] != revision or revision not in LEARNING_CLOSURE_REVISIONS:
        raise IntegrityFailure("personal closure schema revision does not match the source")
    sql_closure_sha256 = _owner_closure_hash(
        document["sql_closure_sha256"], "personal closure SQL digest is invalid"
    )
    sql_closure = {
        key: value
        for key, value in without_closure_digest.items()
        if key
        not in {
            "sql_closure_sha256",
            "staged_cas_binding",
            "owner_evidence_segments",
            "learning_owner_origins",
        }
    }
    if canonical_digest(sql_closure) != sql_closure_sha256:
        raise IntegrityFailure("personal closure SQL digest does not match the SQL evidence")
    coverage = document["coverage"]
    if (
        not isinstance(coverage, Mapping)
        or coverage.get("scope") != "SQL_CAS_REFERENCES_ONLY"
        or coverage.get("cas_origin_typed_chain") != "NOT_COVERED"
        or coverage.get("owner_origin_segment") != "REQUIRED_SEPARATELY"
        or coverage.get("complete_recovery_set") is not False
    ):
        raise IntegrityFailure("personal closure SQL coverage is not bounded")

    object_count = document["object_count"]
    referenced_count = document["referenced_count"]
    unreferenced_count = document["unreferenced_count"]
    if (
        type(object_count) is not int
        or type(referenced_count) is not int
        or type(unreferenced_count) is not int
        or object_count < 0
        or referenced_count < 0
        or unreferenced_count < 0
        or object_count != manifest.cas.object_count
        or referenced_count + unreferenced_count != object_count
    ):
        raise IntegrityFailure("personal closure reference counts do not match the manifest CAS")
    inventory_keys = {item.key for item in manifest.cas.objects}
    references = document["references"]
    nested_references = document["nested_references"]
    if not isinstance(references, list) or not isinstance(nested_references, list):
        raise IntegrityFailure("personal closure reference rows are malformed")
    referenced_keys: set[str] = set()
    for reference in (*references, *nested_references):
        if not isinstance(reference, Mapping) or set(reference) != {
            "schema",
            "table",
            "column",
            "member",
            "key",
        }:
            raise IntegrityFailure("personal closure reference rows are malformed")
        if any(
            not isinstance(reference[field], str)
            for field in ("schema", "table", "column", "member")
        ):
            raise IntegrityFailure("personal closure reference rows are malformed")
        key = reference["key"]
        if not isinstance(key, str) or key not in inventory_keys:
            raise IntegrityFailure("personal closure reference is not in the copied CAS inventory")
        referenced_keys.add(key)
    if len(referenced_keys) != referenced_count:
        raise IntegrityFailure("personal closure reference count is inconsistent")
    unreferenced = document["unreferenced"]
    if (
        not isinstance(unreferenced, list)
        or any(not isinstance(key, str) or key not in inventory_keys for key in unreferenced)
        or len(set(unreferenced)) != len(unreferenced)
        or set(unreferenced) != inventory_keys - referenced_keys
        or len(unreferenced) != unreferenced_count
    ):
        raise IntegrityFailure(
            "personal closure unreferenced set does not match the copied CAS inventory"
        )

    binding = document["staged_cas_binding"]
    if not isinstance(binding, Mapping) or set(binding) != _OWNER_CLOSURE_BINDING_KEYS:
        raise IntegrityFailure("Owner closure staged CAS binding is malformed")
    if binding["binding_version"] != "t18p.staged-cas-closure@1":
        raise IntegrityFailure("Owner closure staged CAS binding version is unknown")
    if binding["closure_mode"] != CLOSURE_MODE_LEARNING_V2:
        raise IntegrityFailure("Owner closure staged CAS binding mode is inconsistent")
    if binding["schema_revision"] != revision:
        raise IntegrityFailure("Owner closure staged CAS binding revision differs")
    source_count, source_total, source_inventory, source_identity = _owner_closure_binding_side(
        binding["source"], "source"
    )
    staged_count, staged_total, staged_inventory, _ = _owner_closure_binding_side(
        binding["staged"], "staged"
    )
    if (
        staged_count != manifest.cas.object_count
        or staged_total != manifest.cas.total_bytes
        or staged_inventory != manifest.cas.inventory_sha256
    ):
        raise IntegrityFailure("Owner closure staged CAS inventory does not match the manifest")
    if (source_count, source_total, source_inventory) != (
        staged_count,
        staged_total,
        staged_inventory,
    ):
        raise IntegrityFailure("Owner closure source and staged CAS inventories differ")
    if source_identity != manifest.source.resource.cas.file_identity:
        raise IntegrityFailure("Owner closure source CAS identity does not match the manifest")
    binding_coverage = binding["coverage"]
    if (
        not isinstance(binding_coverage, Mapping)
        or binding_coverage.get("scope") != "SQL_CAS_REFERENCES_ONLY"
        or binding_coverage.get("owner_originals") != "REQUIRED_SEPARATELY"
        or binding_coverage.get("owner_originals_overwritten") is not False
        or binding_coverage.get("authority_directory") != "REQUIRED_SEPARATELY"
        or binding_coverage.get("complete_recovery_set") is not False
        or binding_coverage.get("completion_marker") is not False
        or binding_coverage.get("prior_real_collections") != "NOT_MODIFIED"
        or binding_coverage.get("owner_evidence_segments") != "EXACT_OWNER_READS_BOUND"
    ):
        raise IntegrityFailure("Owner closure staged CAS binding coverage is not bounded")
    origins_sha256 = _owner_closure_origins(
        document,
        manifest,
        sql_closure_sha256=sql_closure_sha256,
        source_cas_inventory_sha256=source_inventory,
        revision=revision,
    )
    if binding_coverage.get("learning_horizon_owner_segment") != "EXACT_OWNER_READS_BOUND":
        raise IntegrityFailure("Owner closure origin coverage is not bounded")

    segment_names = _owner_evidence_segment_names(revision)
    segments = document["owner_evidence_segments"]
    if not isinstance(segments, Mapping) or set(segments) != set(segment_names):
        raise IntegrityFailure(
            "personal Owner evidence segment set does not match the schema revision"
        )
    expectations = {
        name: _owner_closure_segment_expectation(
            name,
            segments[name],
            revision=revision,
            sql_closure_sha256=sql_closure_sha256,
            source_cas_inventory_sha256=source_inventory,
            staged_cas_inventory_sha256=staged_inventory,
            expected_source_timezone=timezone_key,
        )
        for name in segment_names
    }
    expectation = PersonalOwnerClosureExpectation(
        expectation_version=PERSONAL_OWNER_CLOSURE_EXPECTATION_VERSION,
        schema_revision=revision,
        source_manifest_sha256=manifest.manifest_sha256,
        closure_file_sha256=manifest.closure_sha256,
        closure_document_sha256=closure_document_sha256,
        sql_closure_sha256=sql_closure_sha256,
        source_cas_inventory_sha256=source_inventory,
        staged_cas_inventory_sha256=staged_inventory,
        object_count=object_count,
        referenced_count=referenced_count,
        unreferenced_count=unreferenced_count,
        owner_evidence_segments=expectations,
        learning_owner_origins_sha256=origins_sha256,
        expectation_sha256="0" * 64,
    )
    return expectation.model_copy(
        update={"expectation_sha256": document_digest(expectation, exclude="expectation_sha256")}
    )


def _verify_closed_personal_owner_target(
    operator_engine: Engine,
    files: MaintenanceFiles,
    lock_digest: str,
    expected: GateSnapshot,
    target_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    expected_target_role: str,
    expected_source_timezone: str | ZoneInfo | None = None,
) -> PersonalOwnerClosureComparison:
    """Compare a restored target only inside its CLOSED and drained boundary."""
    validate_personal_target_separation(source_resource, expected.resource)
    with hold_closed_collection_snapshot(operator_engine, files, lock_digest, expected):
        with target_reader() as connection:
            comparison = _compare_personal_owner_closure_on_target(
                connection,
                set_path=set_path,
                expected_manifest_sha256=expected_manifest_sha256,
                source_resource=source_resource,
                expected_revision=expected_revision,
                target_resource=expected.resource,
                expected_target_role=expected_target_role,
                expected_target_database_oid=expected.resource.database.oid,
                expected_source_timezone=expected_source_timezone,
            )
    return comparison


def _compare_personal_owner_closure_on_target(
    connection: Connection,
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    target_resource: ResourceIdentity,
    expected_target_role: str,
    expected_target_database_oid: int,
    expected_source_timezone: str | ZoneInfo | None = None,
) -> PersonalOwnerClosureComparison:
    """Recompute bounded Owner evidence on one admitted target and compare it.

    This private entry derives its comparison target by calling
    ``read_personal_owner_closure`` with the caller's independently pinned
    source set, manifest digest, source resource, revision and explicit 0026
    source timezone.  It accepts no caller-constructed expectation.

    The enclosing CLOSED verification holds the target coordination barriers and
    checks drain before opening and after closing the reader. This is required
    because CAS and sequence state are outside the database row snapshot. It
    supplies one open SQLAlchemy ``Connection`` whose exact psycopg driver is
    in the same active REPEATABLE READ, READ ONLY transaction.  The target is
    identified by its actual role, database oid, cluster system identifier and
    PGDATA through the restored-target identity path, not by the empty-target
    admission function.  The target CAS root must match its admitted physical
    identity; its inventory is read from disk and bound to the target SQL
    closure.

    ``reference_closure(..., closure_mode=learning-v2)``, the existing
    same-transaction Learning Owner origin read, ``_run_owner_evidence_segments``
    and the existing evidence rebinding primitives all run on that one target
    snapshot.  Each target SQL, CAS and Owner digest is compared with the source
    expectation.  The source CAS physical file identity is never compared with
    the target file identity; only the content inventories must agree.

    This function opens no connection, begins or commits no transaction, writes
    no file, manifest, completion marker or authorization, and makes no
    Authority/P3 claim.  A mismatch raises ``IntegrityFailure``.
    """
    if not isinstance(source_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if not isinstance(target_resource, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    if not isinstance(expected_target_role, str) or not expected_target_role.strip():
        raise ContractError("a caller-designated target reader role is required")
    if expected_target_role == target_resource.database.app_role:
        raise ContractError("the target reader identity cannot be the application role")
    if (
        isinstance(expected_target_database_oid, bool)
        or not isinstance(expected_target_database_oid, int)
        or expected_target_database_oid <= 0
        or expected_target_database_oid != target_resource.database.oid
    ):
        raise ContractError("the target database oid must match the admitted resource")

    expectation = read_personal_owner_closure(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=source_resource,
        expected_revision=expected_revision,
        expected_source_timezone=expected_source_timezone,
    )
    if expectation.schema_revision != expected_revision:
        raise IntegrityFailure("source Owner expectation revision differs from the request")
    if expectation.source_manifest_sha256 != expected_manifest_sha256:
        raise IntegrityFailure("source Owner expectation manifest differs from the request")
    timezone_key = _owner_closure_expected_timezone(expected_source_timezone, expected_revision)
    source_admission_zone = ZoneInfo(timezone_key) if timezone_key is not None else None

    validate_personal_target_separation(source_resource, target_resource)

    driver = _owner_mode_driver(connection)
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    owner_transaction = _owner_capture_transaction_identity(connection, driver)
    transaction_identity = (
        owner_transaction.backend_pid,
        owner_transaction.virtual_transaction,
        owner_transaction.current_role,
        owner_transaction.session_role,
    )
    identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during target identity")
    driver.execute("SET LOCAL row_security = off")
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security=off is not effective")

    try:
        target_cas = verify_maintenance_cas(target_resource.cas)
    except (OSError, ValueError) as exc:
        raise IntegrityFailure(
            "personal target CAS identity differs from the admitted resource"
        ) from exc
    _verify_directory_identity(
        target_cas.root, target_resource.cas.file_identity, "personal target CAS"
    )
    objects, total_bytes = _cas_inventory(target_cas.root, strict=True)
    inventory_sha256 = _cas_inventory_digest(objects)
    _verify_directory_identity(
        target_cas.root, target_resource.cas.file_identity, "personal target CAS"
    )
    target_cas = LocalCAS(
        target_cas.root,
        read_sizes={item.key: item.size for item in objects},
    )
    if len(objects) != expectation.object_count:
        raise IntegrityFailure(
            "personal target CAS object count differs from the source expectation"
        )
    if inventory_sha256 != expectation.staged_cas_inventory_sha256:
        raise IntegrityFailure(
            "personal target CAS inventory digest differs from the source expectation"
        )

    target_sql = reference_closure(
        driver,
        {item.key: item for item in objects},
        closure_mode=CLOSURE_MODE_LEARNING_V2,
    )
    target_sql_sha256 = target_sql.get("closure_sha256")
    if (
        not isinstance(target_sql_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", target_sql_sha256) is None
    ):
        raise IntegrityFailure("personal target SQL closure digest is invalid")
    if target_sql.get("closure_mode") != CLOSURE_MODE_LEARNING_V2:
        raise IntegrityFailure("personal target SQL closure mode is not the Learning v2 mode")
    if target_sql.get("schema_revision") != expected_revision:
        raise IntegrityFailure("personal target SQL closure revision differs from the source")
    if target_sql.get("object_count") != len(objects):
        raise IntegrityFailure("personal target SQL closure object count differs from its CAS")
    if target_sql.get("referenced_count") != expectation.referenced_count:
        raise IntegrityFailure(
            "personal target SQL closure referenced count differs from the source expectation"
        )
    if target_sql.get("unreferenced_count") != expectation.unreferenced_count:
        raise IntegrityFailure(
            "personal target SQL closure unreferenced count differs from the source expectation"
        )
    if target_sql_sha256 != expectation.sql_closure_sha256:
        raise IntegrityFailure(
            "personal target SQL closure digest differs from the source expectation"
        )

    try:
        origins = verify_learning_owner_origins(
            connection,
            target_cas,
            _learning_owner_readers(target_cas),
            expected_driver=driver,
            expected_transaction=owner_transaction,
        )
    except (LearningHorizonIntegrityError, LearningOwnerOriginIntegrityError) as exc:
        raise IntegrityFailure(f"target Learning Owner origin segment failed: {exc}") from exc
    origin_segment = _learning_owner_origin_segment(
        origins,
        expected_revision=expected_revision,
        sql_closure_sha256=target_sql_sha256,
        source_cas_inventory_sha256=inventory_sha256,
    )
    origin_bound = _bind_learning_owner_origins_to_staged_cas(
        origin_segment,
        expected_revision=expected_revision,
        sql_closure_sha256=target_sql_sha256,
        source_cas_inventory_sha256=inventory_sha256,
        staged_cas_inventory_sha256=inventory_sha256,
    )
    if origin_bound["owner_segment_sha256"] != expectation.learning_owner_origins_sha256:
        raise IntegrityFailure(
            "personal target Learning Owner origin digest differs from the source expectation"
        )

    segments = _run_owner_evidence_segments(
        connection,
        driver,
        target_cas,
        cas_identity=target_resource.cas,
        transaction_identity=transaction_identity,
        owner_transaction_identity=owner_transaction,
        expected_revision=expected_revision,
        sql_closure_sha256=target_sql_sha256,
        source_cas_inventory_sha256=inventory_sha256,
        source_admission_timezone=source_admission_zone,
    )
    segment_names = _owner_evidence_segment_names(expected_revision)
    if set(segments) != set(segment_names):
        raise IntegrityFailure("personal target Owner evidence segment set differs from the source")

    target_segments: dict[str, PersonalOwnerEvidenceExpectation] = {}
    for name in segment_names:
        rebound = _bind_owner_evidence_segment_to_staged_cas(
            segments[name],
            expected_name=name,
            expected_revision=expected_revision,
            sql_closure_sha256=target_sql_sha256,
            source_cas_inventory_sha256=inventory_sha256,
            staged_cas_inventory_sha256=inventory_sha256,
        )
        target_segment = _owner_closure_segment_expectation(
            name,
            rebound,
            revision=expected_revision,
            sql_closure_sha256=target_sql_sha256,
            source_cas_inventory_sha256=inventory_sha256,
            staged_cas_inventory_sha256=inventory_sha256,
            expected_source_timezone=timezone_key,
        )
        if target_segment != expectation.owner_evidence_segments[name]:
            raise IntegrityFailure(
                f"personal target {name} evidence differs from the source expectation"
            )
        target_segments[name] = target_segment

    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during Owner recomputation")
    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != identity:
        raise IntegrityFailure("personal target identity changed during Owner recomputation")
    _verify_directory_identity(
        target_cas.root, target_resource.cas.file_identity, "personal target CAS"
    )
    final_objects, final_total = _cas_inventory(target_cas.root, strict=True)
    _verify_directory_identity(
        target_cas.root, target_resource.cas.file_identity, "personal target CAS"
    )
    if (
        final_objects != objects
        or final_total != total_bytes
        or _cas_inventory_digest(final_objects) != inventory_sha256
    ):
        raise IntegrityFailure("personal target CAS changed during Owner recomputation")
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security changed during Owner recomputation")
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during final recheck")

    comparison = PersonalOwnerClosureComparison(
        comparison_version=PERSONAL_OWNER_CLOSURE_COMPARISON_VERSION,
        schema_revision=expected_revision,
        source_manifest_sha256=expectation.source_manifest_sha256,
        expectation_sha256=expectation.expectation_sha256,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=identity["database_oid"],
        target_cluster_system_identifier=identity["system_identifier"],
        target_cas_file_identity=target_resource.cas.file_identity,
        target_cas_object_count=len(objects),
        target_cas_total_bytes=total_bytes,
        target_cas_inventory_sha256=inventory_sha256,
        target_sql_closure_sha256=target_sql_sha256,
        learning_owner_origins_sha256=origin_bound["owner_segment_sha256"],
        owner_evidence_segments=target_segments,
        matched_segment_names=segment_names,
        comparison_sha256="0" * 64,
    )
    return comparison.model_copy(
        update={"comparison_sha256": document_digest(comparison, exclude="comparison_sha256")}
    )


# The active gate is re-bound to the restored resource. Original event rows
# remain required. An appended event or other history mapping needs a separate
# proof before it can be accepted instead of exact table equality.
_PERSONAL_TARGET_REBOUND_GATE: Literal["platform.maintenance_gate"] = "platform.maintenance_gate"
_PERSONAL_MAINTENANCE_EVENTS: Literal["platform.maintenance_events"] = "platform.maintenance_events"
_PERSONAL_REQUIRED_MAINTENANCE_TABLES = frozenset(
    {_PERSONAL_TARGET_REBOUND_GATE, _PERSONAL_MAINTENANCE_EVENTS}
)


@dataclass(frozen=True)
class _PersonalStableContentExpectation:
    """One bounded read of the fixed source `content.json` member."""

    manifest_sha256: str
    content_sha256: str
    revision: Literal["0025_learning_review", "0026_scheduler"]
    tables: dict[str, dict[str, Any]]


def _read_bounded_personal_set_member(root: Path, name: str, label: str) -> tuple[Path, bytes]:
    path = _personal_member_file(root, name)
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_DOCUMENT_BYTES + 1)
    except OSError as exc:
        raise IntegrityFailure(f"{label} cannot be read") from exc
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ContractError(f"{label} is too large")
    return path, raw


def _reject_personal_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant is not allowed: {value}")


def _parse_personal_set_document(raw: bytes, label: str) -> Any:
    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        document: dict[str, Any] = {}
        for key, value in pairs:
            if key in document:
                raise ValueError(f"duplicate JSON member: {key}")
            document[key] = value
        return document

    try:
        value = json.loads(
            raw,
            object_pairs_hook=unique_pairs,
            parse_constant=_reject_personal_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ContractError(f"{label} is not valid UTF-8 JSON") from exc
    try:
        canonical = canonical_bytes(value)
    except (TypeError, ValueError) as exc:
        raise ContractError(f"{label} contains non-canonical JSON values") from exc
    if raw not in (canonical, canonical + b"\n"):
        raise IntegrityFailure(f"{label} is not canonical")
    return value


def _validate_personal_content_tables(value: Any, label: str) -> dict[str, dict[str, Any]]:
    if not isinstance(value, Mapping):
        raise IntegrityFailure(f"{label} must be a JSON object")
    tables: dict[str, dict[str, Any]] = {}
    for name, entry in value.items():
        if not isinstance(name, str) or not name or "." not in name:
            raise IntegrityFailure(f"{label} contains an invalid table name")
        if not isinstance(entry, Mapping) or set(entry) != {"count", "sha256"}:
            raise IntegrityFailure(f"{label} table {name} has an invalid shape")
        count = entry["count"]
        digest = entry["sha256"]
        if type(count) is not int or count < 0:
            raise IntegrityFailure(f"{label} table {name} has an invalid row count")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise IntegrityFailure(f"{label} table {name} has an invalid digest")
        tables[name] = {"count": count, "sha256": digest}
    return tables


def _personal_structure_tables(value: Any, label: str) -> frozenset[str]:
    if not isinstance(value, Mapping):
        raise IntegrityFailure(f"{label} must be a JSON object")
    relations = value.get("relations")
    if not isinstance(relations, list):
        raise IntegrityFailure(f"{label} has no relation inventory")
    tables: set[str] = set()
    for relation in relations:
        if not isinstance(relation, Mapping):
            raise IntegrityFailure(f"{label} relation inventory is malformed")
        schema = relation.get("schema")
        name = relation.get("name")
        kind = relation.get("kind")
        if (
            not isinstance(schema, str)
            or not schema
            or not isinstance(name, str)
            or not name
            or not isinstance(kind, str)
        ):
            raise IntegrityFailure(f"{label} relation inventory is malformed")
        if kind not in {"r", "p"}:
            continue
        key = f"{schema}.{name}"
        if key in tables:
            raise IntegrityFailure(f"{label} relation inventory contains duplicate {key}")
        tables.add(key)
    return frozenset(tables)


def _read_personal_stable_content(
    set_path: str | Path,
    *,
    expected_manifest_sha256: str,
    expected_resource: ResourceIdentity,
    expected_revision: str,
) -> _PersonalStableContentExpectation:
    """Read one pinned source `content.json` and prove its table coverage.

    The manifest, structure and content members are read from the same fixed
    set directory. The manifest digest must match the caller's independent pin
    and its source resource/revision must match the requested source. The
    content file is opened exactly once; the same bytes produce its SHA-256 and
    its parsed document. Its table set must equal the regular/partitioned
    relation set in the pinned `schema.json`, so a self-consistent document
    that silently drops a table is rejected.
    """
    if (
        not isinstance(expected_manifest_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_manifest_sha256) is None
    ):
        raise ContractError("expected manifest digest is invalid")
    if not isinstance(expected_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    candidate = Path(set_path)
    if not candidate.is_absolute():
        raise PathError("personal stable content set path must be absolute")
    root = ensure_no_symlink(candidate, "personal stable content set")
    if not root.is_dir():
        raise PathError("personal stable content set must be a directory")

    _, manifest_raw = _read_bounded_personal_set_member(root, "manifest.json", "personal manifest")
    try:
        manifest = PersonalRecoveryManifest.model_validate_json(manifest_raw)
    except ValidationError as exc:
        raise ContractError("personal manifest does not match the pinned set contract") from exc
    if manifest.manifest_sha256 != document_digest(manifest, exclude="manifest_sha256"):
        raise IntegrityFailure("personal manifest digest mismatch")
    if manifest.manifest_sha256 != expected_manifest_sha256:
        raise IntegrityFailure("personal manifest digest does not match the independent pin")
    if manifest.source.resource != expected_resource:
        raise IntegrityFailure("personal manifest source resource mismatch")
    if manifest.source.revision != expected_revision:
        raise IntegrityFailure("personal manifest source revision mismatch")
    canonical_manifest = canonical_bytes(manifest.model_dump(mode="json"))
    if manifest_raw not in (canonical_manifest, canonical_manifest + b"\n"):
        raise IntegrityFailure("personal manifest is not canonical")

    _, schema_raw = _read_bounded_personal_set_member(root, "schema.json", "personal structure")
    if hashlib.sha256(schema_raw).hexdigest() != manifest.structure_sha256:
        raise IntegrityFailure("personal structure digest does not match the manifest")
    schema_document = _parse_personal_set_document(schema_raw, "personal structure")
    source_tables = _personal_structure_tables(schema_document, "personal structure")

    _, content_raw = _read_bounded_personal_set_member(root, "content.json", "personal content")
    if hashlib.sha256(content_raw).hexdigest() != manifest.content_sha256:
        raise IntegrityFailure("personal content file digest does not match the manifest")
    content_document = _parse_personal_set_document(content_raw, "personal content")
    tables = _validate_personal_content_tables(content_document, "personal content")
    if set(tables) != source_tables:
        missing = sorted(source_tables - set(tables))
        extra = sorted(set(tables) - source_tables)
        raise IntegrityFailure(
            "personal content table coverage differs from the pinned structure "
            f"(missing={missing}, extra={extra})"
        )
    return _PersonalStableContentExpectation(
        manifest_sha256=manifest.manifest_sha256,
        content_sha256=manifest.content_sha256,
        revision=manifest.source.revision,
        tables=tables,
    )


def _verify_personal_target_revision(connection: Any, expected_revision: str) -> None:
    rows = connection.execute("SELECT version_num FROM public.alembic_version").fetchall()
    if len(rows) != 1 or len(rows[0]) != 1:
        raise EnvironmentError("personal target requires exactly one alembic revision")
    observed = rows[0][0]
    if not isinstance(observed, str) or observed != expected_revision:
        raise EnvironmentError("personal target revision differs from the designated revision")


def _apply_personal_source_output_settings(connection: Any) -> None:
    """Apply the exact JSON output settings used to write source `content.json`."""
    for command, _ in (*_PERSONAL_OUTPUT_CONTEXT, *_PERSONAL_OUTPUT_FORMAT):
        connection.execute(command)


def _verify_personal_source_output_settings(connection: Any) -> None:
    row = connection.execute(
        "SELECT current_setting('search_path'), current_setting('row_security'), "
        "current_setting('TimeZone'), current_setting('DateStyle'), "
        "current_setting('IntervalStyle'), current_setting('extra_float_digits'), "
        "current_setting('bytea_output'), current_setting('client_encoding')"
    ).fetchone()
    expected = tuple(value for _, value in (*_PERSONAL_OUTPUT_CONTEXT, *_PERSONAL_OUTPUT_FORMAT))
    if row is None or len(row) != len(expected):
        raise IntegrityFailure("personal target JSON output settings are unavailable")
    observed = tuple(str(value) for value in row)
    if observed != expected:
        raise IntegrityFailure("personal target JSON output settings differ from the source")


@dataclass(frozen=True)
class _MaintenanceEventBinding:
    event_seq: int
    resource_incarnation: str
    gate_contract: str
    prev_event_hash: str | None
    event_hash: str


def _maintenance_event_bindings(connection: Any) -> tuple[_MaintenanceEventBinding, ...]:
    table = connection.execute("""
        SELECT relation.relkind = 'r' AND relation.relpersistence = 'p'
               AND NOT relation.relispartition
               AND NOT EXISTS (
                   SELECT 1 FROM pg_catalog.pg_inherits AS inheritance
                   WHERE relation.oid IN (inheritance.inhrelid, inheritance.inhparent)
               )
          FROM pg_catalog.pg_class AS relation
          JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
         WHERE namespace.nspname = 'platform' AND relation.relname = 'maintenance_events'
        """).fetchone()
    if table is None or len(table) != 1 or table[0] is not True:
        raise IntegrityFailure("maintenance events must be a standalone permanent table")
    rows = connection.execute(
        """
        SELECT e.event_seq, e.resource_incarnation::text, e.gate_contract,
               e.prev_event_hash, e.event_hash,
               e.event_hash = pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
                   (pg_catalog.to_jsonb(e) - 'event_hash')::text, 'UTF8'
               )), 'hex')
          FROM ONLY platform.maintenance_events AS e
         ORDER BY e.event_seq
        """
    ).fetchall()
    bindings: list[_MaintenanceEventBinding] = []
    previous_seq = 0
    previous_hash: str | None = None
    for index, row in enumerate(rows):
        values = tuple(row)
        if len(values) != 6:
            raise IntegrityFailure("maintenance event binding shape is invalid")
        event_seq, incarnation, gate_contract, prev_hash, event_hash, verified_hash = values
        if (
            type(event_seq) is not int
            or event_seq <= previous_seq
            or not isinstance(incarnation, str)
            or not incarnation
            or gate_contract != "t18.personal-maintenance@2"
            or not isinstance(event_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", event_hash) is None
        ):
            raise IntegrityFailure("maintenance event sequence binding is invalid")
        if verified_hash is not True:
            raise IntegrityFailure("maintenance event row hash does not match its content")
        if index == 0:
            if prev_hash is not None:
                raise IntegrityFailure("first maintenance event has a predecessor")
        elif (
            not isinstance(prev_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", prev_hash) is None
            or prev_hash != previous_hash
        ):
            raise IntegrityFailure("maintenance event hash chain is not continuous")
        bindings.append(
            _MaintenanceEventBinding(
                event_seq=event_seq,
                resource_incarnation=incarnation,
                gate_contract=gate_contract,
                prev_event_hash=prev_hash,
                event_hash=event_hash,
            )
        )
        previous_seq = event_seq
        previous_hash = event_hash
    return tuple(bindings)


def _maintenance_events_prefix_digest(connection: Any, count: int) -> str:
    """Hash the first ``count`` events exactly as source ``table_content`` did."""
    if type(count) is not int or count <= 0:
        raise ContractError("maintenance history prefix count must be positive")
    digest = hashlib.sha256()
    digest.update(f"{count}\n".encode())
    query = sql.SQL(
        "COPY (SELECT pg_catalog.row_to_json(t)::text "
        "FROM (SELECT * FROM ONLY platform.maintenance_events "
        "ORDER BY event_seq LIMIT {}) AS t "
        'ORDER BY (pg_catalog.row_to_json(t)::text) COLLATE "C") TO STDOUT'
    ).format(sql.Literal(count))
    with connection.cursor().copy(query) as copy:
        for chunk in copy:
            digest.update(bytes(chunk))
    return digest.hexdigest()


def _read_personal_maintenance_history_on_target(
    connection: Connection,
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    target_resource: ResourceIdentity,
    expected_target_role: str,
    expected_target_database_oid: int,
) -> PersonalMaintenanceHistoryReadback:
    """Read the original maintenance-event prefix without accepting a new generation.

    The independent source pin is the fixed ``content.json`` member. Its
    ``platform.maintenance_events`` count and full-row digest are compared with
    the target's first count rows in event_seq order. The source event rows
    must retain their original event_seq values and source resource
    incarnation. Any appended rows are checked separately for a later
    event_seq, target resource incarnation and recomputed row hashes whose
    predecessor links continue from the original tail.

    The appended rows' state machine, the target gate, other tables, sequences,
    Owner rebuild, Authority and a complete RecoverySet are not verified. This
    function therefore returns bounded evidence, not a full history or
    RecoverySet PASS.

    The enclosing CLOSED verification supplies one open SQLAlchemy
    ``Connection`` whose exact psycopg driver is in a REPEATABLE READ, READ ONLY
    transaction. This function opens no connection, writes no file or database
    row, and does not call ``_read_history``.
    """
    if not isinstance(source_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if not isinstance(target_resource, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    if not isinstance(expected_target_role, str) or not expected_target_role.strip():
        raise ContractError("a caller-designated target reader role is required")
    if expected_target_role == target_resource.database.app_role:
        raise ContractError("the target reader identity cannot be the application role")
    if (
        isinstance(expected_target_database_oid, bool)
        or not isinstance(expected_target_database_oid, int)
        or expected_target_database_oid <= 0
        or expected_target_database_oid != target_resource.database.oid
    ):
        raise ContractError("the target database oid must match the admitted resource")

    expectation = _read_personal_stable_content(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=source_resource,
        expected_revision=expected_revision,
    )
    source_history = expectation.tables.get(_PERSONAL_MAINTENANCE_EVENTS)
    if source_history is None:
        raise IntegrityFailure("source content has no maintenance event inventory")
    source_count = source_history["count"]
    if type(source_count) is not int or source_count <= 0:
        raise IntegrityFailure("source maintenance event history is empty")

    validate_personal_target_separation(source_resource, target_resource)
    driver = _owner_mode_driver(connection)
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    owner_transaction = _owner_capture_transaction_identity(connection, driver)
    identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during target identity")

    _apply_personal_source_output_settings(driver)
    _verify_personal_source_output_settings(driver)
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security=off is not effective")
    _verify_personal_target_revision(driver, expected_revision)
    _require_supported_personal_data_objects(driver, location="target")

    bindings = _maintenance_event_bindings(driver)
    if len(bindings) < source_count:
        raise IntegrityFailure("target maintenance history has fewer events than the pinned source")
    original = bindings[:source_count]
    appended = bindings[source_count:]
    if {event.resource_incarnation for event in original} != {source_resource.incarnation}:
        raise IntegrityFailure(
            "original maintenance events are not bound to the source resource incarnation"
        )
    if appended and {event.resource_incarnation for event in appended} != {
        target_resource.incarnation
    }:
        raise IntegrityFailure(
            "appended maintenance events are not bound to the target resource incarnation"
        )
    observed_original_sha256 = _maintenance_events_prefix_digest(driver, source_count)
    if observed_original_sha256 != source_history["sha256"]:
        raise IntegrityFailure(
            "target original maintenance event prefix differs from the pinned source"
        )

    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security changed during history readback")
    _verify_personal_source_output_settings(driver)
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during history readback")
    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != identity:
        raise IntegrityFailure("personal target identity changed during history readback")
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during final recheck")

    readback = PersonalMaintenanceHistoryReadback(
        readback_version=PERSONAL_MAINTENANCE_HISTORY_READBACK_VERSION,
        source_manifest_sha256=expectation.manifest_sha256,
        content_file_sha256=expectation.content_sha256,
        source_resource_incarnation=source_resource.incarnation,
        target_resource_incarnation=target_resource.incarnation,
        source_event_count=source_count,
        target_event_count=len(bindings),
        appended_event_count=len(appended),
        original_first_event_seq=original[0].event_seq,
        original_last_event_seq=original[-1].event_seq,
        appended_first_event_seq=appended[0].event_seq if appended else None,
        appended_last_event_seq=appended[-1].event_seq if appended else None,
        original_tail_event_hash=original[-1].event_hash,
        appended_tail_event_hash=appended[-1].event_hash if appended else None,
        source_events_sha256=source_history["sha256"],
        observed_original_sha256=observed_original_sha256,
        coverage=PersonalMaintenanceHistoryCoverage(
            original_rows="EXACT_COUNT_AND_FULL_ROW_SHA256",
            original_event_sequence="EXACT_ORDERED_PREFIX",
            appended_sequence="COLLISION_AND_ORDER_CHECKED",
            appended_resource_incarnation="TARGET_ONLY",
            appended_hash_chain="ROW_DIGESTS_LINKED_TO_ORIGINAL_TAIL",
            appended_state_machine="NOT_VERIFIED",
            target_gate="NOT_COVERED",
            other_tables="NOT_COVERED",
            sequences="NOT_VERIFIED",
            complete_recovery_set=False,
        ),
        readback_sha256="0" * 64,
    )
    return readback.model_copy(
        update={"readback_sha256": document_digest(readback, exclude="readback_sha256")}
    )


def _compare_personal_stable_content_on_target(
    connection: Connection,
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    target_resource: ResourceIdentity,
    expected_target_role: str,
    expected_target_database_oid: int,
) -> PersonalStableContentComparison:
    """Compare complete target table rows with one pinned source `content.json`.

    This private entry derives its comparison target by calling
    ``_read_personal_stable_content`` with the caller's independently pinned
    source set, manifest digest, source resource and revision. It accepts no
    caller-constructed content document.

    The enclosing CLOSED verification must hold the target coordination
    barriers and drain; this function supplies one open SQLAlchemy
    ``Connection`` whose exact psycopg driver is in the same active REPEATABLE
    READ, READ ONLY transaction. The target is identified by its actual role,
    database oid, cluster system identifier and PGDATA. The same source JSON
    output settings are applied and verified before ``content_inventory``
    runs, so timestamps, floats, bytea and identifier output remain byte
    comparable.

    The comparison includes regular/partitioned business tables and all
    maintenance events. Only the active gate row is re-bound; both maintenance
    tables must exist. An appended event requires a separate retained-history
    mapping, so until then a different table set, count or digest is rejected.

    This function opens no connection, begins or commits no transaction, writes
    no file, manifest, completion marker or authorization, and makes no
    structure, permission, sequence, Owner rebuild, Authority or P3 claim.
    """
    if not isinstance(source_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if not isinstance(target_resource, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    if not isinstance(expected_target_role, str) or not expected_target_role.strip():
        raise ContractError("a caller-designated target reader role is required")
    if expected_target_role == target_resource.database.app_role:
        raise ContractError("the target reader identity cannot be the application role")
    if (
        isinstance(expected_target_database_oid, bool)
        or not isinstance(expected_target_database_oid, int)
        or expected_target_database_oid <= 0
        or expected_target_database_oid != target_resource.database.oid
    ):
        raise ContractError("the target database oid must match the admitted resource")

    expectation = _read_personal_stable_content(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=source_resource,
        expected_revision=expected_revision,
    )
    if expectation.revision != expected_revision:
        raise IntegrityFailure("source content revision differs from the request")
    if expectation.manifest_sha256 != expected_manifest_sha256:
        raise IntegrityFailure("source content manifest differs from the request")

    validate_personal_target_separation(source_resource, target_resource)

    driver = _owner_mode_driver(connection)
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    owner_transaction = _owner_capture_transaction_identity(connection, driver)
    identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during target identity")

    _apply_personal_source_output_settings(driver)
    _verify_personal_source_output_settings(driver)
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security=off is not effective")
    _verify_personal_target_revision(driver, expected_revision)
    _require_supported_personal_data_objects(driver, location="target")

    target_tables = _validate_personal_content_tables(
        content_inventory(driver), "personal target content"
    )
    for name in sorted(_PERSONAL_REQUIRED_MAINTENANCE_TABLES):
        if name not in expectation.tables or name not in target_tables:
            raise IntegrityFailure(
                "personal target is missing required maintenance inventory "
                f"for {name}: source_present={name in expectation.tables} "
                f"target_present={name in target_tables}"
            )

    source_compared = {
        name: entry
        for name, entry in expectation.tables.items()
        if name != _PERSONAL_TARGET_REBOUND_GATE
    }
    target_compared = {
        name: entry
        for name, entry in target_tables.items()
        if name != _PERSONAL_TARGET_REBOUND_GATE
    }
    missing = sorted(set(source_compared) - set(target_compared))
    extra = sorted(set(target_compared) - set(source_compared))
    if missing or extra:
        raise IntegrityFailure(
            f"personal target stable content table set differs (missing={missing}, extra={extra})"
        )
    for name in sorted(source_compared):
        if source_compared[name] != target_compared[name]:
            raise IntegrityFailure(f"personal target stable table content differs: {name}")

    compared_names = tuple(sorted(source_compared))
    compared_content_sha256 = canonical_digest(
        {name: source_compared[name] for name in compared_names}
    )
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security changed during content comparison")
    _verify_personal_source_output_settings(driver)
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during content comparison")
    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != identity:
        raise IntegrityFailure("personal target identity changed during content comparison")
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during final recheck")

    comparison = PersonalStableContentComparison(
        comparison_version=PERSONAL_STABLE_CONTENT_COMPARISON_VERSION,
        schema_revision=expectation.revision,
        source_manifest_sha256=expectation.manifest_sha256,
        content_file_sha256=expectation.content_sha256,
        source_resource_incarnation=source_resource.incarnation,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=identity["database_oid"],
        target_cluster_system_identifier=identity["system_identifier"],
        compared_table_count=len(compared_names),
        compared_tables=compared_names,
        not_compared_tables=(_PERSONAL_TARGET_REBOUND_GATE,),
        compared_content_sha256=compared_content_sha256,
        coverage=PersonalStableContentCoverage(
            scope="STABLE_TABLE_CONTENT_ONLY",
            structure="NOT_COVERED",
            permissions="NOT_COVERED",
            sequences="NOT_COVERED",
            owner_rebuild="NOT_COVERED",
            authority="NOT_COVERED",
            complete_recovery_set=False,
        ),
        comparison_sha256="0" * 64,
    )
    return comparison.model_copy(
        update={"comparison_sha256": document_digest(comparison, exclude="comparison_sha256")}
    )


def _verify_closed_personal_stable_content_target(
    operator_engine: Engine,
    files: MaintenanceFiles,
    lock_digest: str,
    expected: GateSnapshot,
    target_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    expected_target_role: str,
) -> PersonalStableContentComparison:
    """Compare stable table content only inside a restored target's CLOSED boundary."""
    if not isinstance(expected, GateSnapshot) or expected.state != "CLOSED":
        raise ContractError("stable content comparison requires an admitted CLOSED snapshot")
    validate_personal_target_separation(source_resource, expected.resource)
    with hold_closed_collection_snapshot(operator_engine, files, lock_digest, expected):
        with target_reader() as connection:
            comparison = _compare_personal_stable_content_on_target(
                connection,
                set_path=set_path,
                expected_manifest_sha256=expected_manifest_sha256,
                source_resource=source_resource,
                expected_revision=expected_revision,
                target_resource=expected.resource,
                expected_target_role=expected_target_role,
                expected_target_database_oid=expected.resource.database.oid,
            )
    return comparison


_PERSONAL_STRUCTURE_SECTIONS: dict[str, tuple[str, ...]] = {
    "schemas": ("schema", "owner", "acl"),
    "relations": ("schema", "name", "kind", "owner", "acl", "persistence"),
    "columns": (
        "schema",
        "relation",
        "ordinal",
        "name",
        "data_type",
        "not_null",
        "default_expression",
        "identity",
        "generated",
        "collation",
    ),
    "constraints": (
        "schema",
        "relation",
        "name",
        "kind",
        "definition",
        "deferrable",
        "deferred",
        "validated",
    ),
    "indexes": ("schema", "relation", "name", "definition", "is_unique", "is_primary", "is_valid"),
    "triggers": ("schema", "relation", "name", "definition", "enabled"),
    "routines": (
        "schema",
        "name",
        "arguments",
        "definition",
        "language",
        "security_definer",
        "owner",
        "acl",
    ),
    "views": ("schema", "name", "definition"),
    "types": (
        "schema",
        "name",
        "kind",
        "category",
        "relation_schema",
        "relation_name",
        "relation_kind",
        "owner",
        "acl",
    ),
    "sequence_definitions": _SEQUENCE_DEFINITION_KEYS,
}
_PERSONAL_STRUCTURE_EXTENSION_KEYS = ("name", "version", "owner", "schema")
_PERSONAL_STRUCTURE_IDENTITIES: dict[str, tuple[str, ...]] = {
    "schemas": ("schema",),
    "relations": ("schema", "name"),
    "columns": ("schema", "relation", "ordinal"),
    "constraints": ("schema", "relation", "name"),
    "indexes": ("schema", "relation", "name"),
    "triggers": ("schema", "relation", "name"),
    "routines": ("schema", "name", "arguments"),
    "views": ("schema", "name"),
    "types": ("schema", "name"),
    "sequence_definitions": ("schema", "name"),
    "extensions": ("name",),
}
_PERSONAL_SEQUENCE_OWNERSHIP_KEYS: tuple[str, ...] = (
    "owned_by_schema",
    "owned_by_relation",
    "owned_by_column",
    "owned_by_column_ordinal",
    "ownership_dependency_type",
)


_PERSONAL_STRUCTURE_FIELD_TYPES: dict[str, dict[str, str]] = {
    "schemas": {
        "schema": "nonempty_str",
        "owner": "nonempty_str",
        "acl": "str_or_none",
    },
    "relations": {
        "schema": "nonempty_str",
        "name": "nonempty_str",
        "kind": "nonempty_str",
        "owner": "nonempty_str",
        "acl": "str_or_none",
        "persistence": "nonempty_str",
    },
    "columns": {
        "schema": "nonempty_str",
        "relation": "nonempty_str",
        "ordinal": "pos_int",
        "name": "nonempty_str",
        "data_type": "nonempty_str",
        "not_null": "bool",
        "default_expression": "str_or_none",
        "identity": "str",
        "generated": "str",
        "collation": "str_or_none",
    },
    "constraints": {
        "schema": "nonempty_str",
        "relation": "nonempty_str",
        "name": "nonempty_str",
        "kind": "nonempty_str",
        "definition": "nonempty_str",
        "deferrable": "bool",
        "deferred": "bool",
        "validated": "bool",
    },
    "indexes": {
        "schema": "nonempty_str",
        "relation": "nonempty_str",
        "name": "nonempty_str",
        "definition": "nonempty_str",
        "is_unique": "bool",
        "is_primary": "bool",
        "is_valid": "bool",
    },
    "triggers": {
        "schema": "nonempty_str",
        "relation": "nonempty_str",
        "name": "nonempty_str",
        "definition": "nonempty_str",
        "enabled": "nonempty_str",
    },
    "routines": {
        "schema": "nonempty_str",
        "name": "nonempty_str",
        "arguments": "str",
        "definition": "nonempty_str",
        "language": "nonempty_str",
        "security_definer": "bool",
        "owner": "nonempty_str",
        "acl": "str_or_none",
    },
    "views": {
        "schema": "nonempty_str",
        "name": "nonempty_str",
        "definition": "nonempty_str",
    },
    "types": {
        "schema": "nonempty_str",
        "name": "nonempty_str",
        "kind": "nonempty_str",
        "category": "nonempty_str",
        "relation_schema": "str_or_none",
        "relation_name": "str_or_none",
        "relation_kind": "str_or_none",
        "owner": "nonempty_str",
        "acl": "str_or_none",
    },
    "extensions": {
        "name": "nonempty_str",
        "version": "nonempty_str",
        "owner": "nonempty_str",
        "schema": "nonempty_str",
    },
}


def _validate_structure_field_value(
    section: str, field_name: str, value: Any, kind: str, label: str
) -> None:
    """Enforce exact Python runtime types before hashing or comparing entries."""
    if kind == "nonempty_str":
        if type(value) is not str or not value:
            raise IntegrityFailure(f"{label} {section}.{field_name} must be a non-empty string")
    elif kind == "str":
        if type(value) is not str:
            raise IntegrityFailure(f"{label} {section}.{field_name} must be a string")
    elif kind == "str_or_none":
        if value is not None and type(value) is not str:
            raise IntegrityFailure(f"{label} {section}.{field_name} must be a string or null")
    elif kind == "pos_int":
        if type(value) is not int or value <= 0:
            raise IntegrityFailure(f"{label} {section}.{field_name} must be a positive integer")
    elif kind == "bool":
        if type(value) is not bool:
            raise IntegrityFailure(f"{label} {section}.{field_name} must be a boolean")
    else:
        raise AssertionError(f"unknown structure field type spec: {kind}")


def _validate_sequence_definitions(
    structure: Mapping[str, list[dict[str, Any]]], label: str
) -> None:
    """Type-check every sequence definition and its cross-section references."""
    definitions = structure["sequence_definitions"]
    relations = structure["relations"]
    table_relation_keys = {
        (str(entry["schema"]), str(entry["name"]))
        for entry in relations
        if entry["kind"] in ("r", "p")
    }
    sequence_relation_keys = {
        (str(entry["schema"]), str(entry["name"])) for entry in relations if entry["kind"] == "S"
    }
    columns = {
        (str(entry["schema"]), str(entry["relation"]), entry["ordinal"]): entry
        for entry in structure["columns"]
    }
    definition_keys: set[tuple[str, str]] = set()
    for entry in definitions:
        key = (entry["schema"], entry["name"])
        if any(type(entry[name]) is not str or not entry[name] for name in ("schema", "name")):
            raise IntegrityFailure(f"{label} sequence definition identity is invalid")
        if key in definition_keys:
            raise IntegrityFailure(f"{label} sequence definitions contain a duplicate identity")
        definition_keys.add(key)
        if type(entry["data_type"]) is not str or entry["data_type"] not in _SEQUENCE_DATA_TYPES:
            raise IntegrityFailure(f"{label} sequence {key} has an invalid data type")
        for name in ("start_value", "increment_by", "min_value", "max_value", "cache_size"):
            if type(entry[name]) is not int:
                raise IntegrityFailure(f"{label} sequence {key} has a non-integer parameter")
        if type(entry["cycle"]) is not bool:
            raise IntegrityFailure(f"{label} sequence {key} has a non-boolean cycle flag")
        if (
            entry["increment_by"] == 0
            or entry["cache_size"] < 1
            or entry["min_value"] > entry["max_value"]
            or not (entry["min_value"] <= entry["start_value"] <= entry["max_value"])
        ):
            raise IntegrityFailure(f"{label} sequence {key} has out-of-range parameters")

        owned_values = [entry[name] for name in _PERSONAL_SEQUENCE_OWNERSHIP_KEYS]
        if all(value is None for value in owned_values):
            continue
        if any(value is None for value in owned_values):
            raise IntegrityFailure(f"{label} sequence {key} has a partial ownership reference")
        if any(
            type(entry[name]) is not str or not entry[name]
            for name in ("owned_by_schema", "owned_by_relation", "owned_by_column")
        ):
            raise IntegrityFailure(f"{label} sequence {key} has an invalid ownership identity")
        ordinal = entry["owned_by_column_ordinal"]
        if type(ordinal) is not int or ordinal <= 0:
            raise IntegrityFailure(f"{label} sequence {key} has an invalid ownership ordinal")
        if entry["ownership_dependency_type"] not in ("a", "i"):
            raise IntegrityFailure(f"{label} sequence {key} has an invalid dependency type")
        owning_relation = (entry["owned_by_schema"], entry["owned_by_relation"])
        if owning_relation not in table_relation_keys:
            raise IntegrityFailure(f"{label} sequence {key} references an unknown table relation")
        owning_column = columns.get((entry["owned_by_schema"], entry["owned_by_relation"], ordinal))
        if owning_column is None or owning_column["name"] != entry["owned_by_column"]:
            raise IntegrityFailure(f"{label} sequence {key} references an unknown column")

    if definition_keys != sequence_relation_keys:
        raise IntegrityFailure(
            f"{label} sequence definitions do not match the relations of kind 'S'"
        )


def _validate_personal_structure_document(
    value: Any, label: str
) -> dict[str, list[dict[str, Any]]]:
    """Require every real `schema_inventory` section and entry shape.

    A canonical document that silently drops a section, a constraint, an index
    or a trigger definition is rejected before it can become a comparison
    target. Per-section identity keys must also be unique.
    """
    if not isinstance(value, Mapping):
        raise IntegrityFailure(f"{label} must be a JSON object")
    sections = set(value)
    expected_sections = set(_PERSONAL_STRUCTURE_SECTIONS)
    if sections != expected_sections and sections != expected_sections | {"extensions"}:
        missing = sorted(expected_sections - sections)
        extra = sorted(sections - expected_sections - {"extensions"})
        raise IntegrityFailure(
            f"{label} sections are incomplete or unknown (missing={missing}, extra={extra})"
        )
    normalized: dict[str, list[dict[str, Any]]] = {}
    for section in sorted(sections):
        entries = value[section]
        if not isinstance(entries, list):
            raise IntegrityFailure(f"{label} {section} section is not a list")
        required = (
            _PERSONAL_STRUCTURE_EXTENSION_KEYS
            if section == "extensions"
            else _PERSONAL_STRUCTURE_SECTIONS[section]
        )
        identity = _PERSONAL_STRUCTURE_IDENTITIES[section]
        seen: set[tuple[Any, ...]] = set()
        section_entries: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, Mapping) or set(entry) != set(required):
                raise IntegrityFailure(f"{label} {section} entry shape is invalid")
            entry_document = {name: entry[name] for name in required}
            if section == "sequence_definitions":
                for name in identity:
                    _validate_structure_field_value(
                        section, name, entry_document[name], "nonempty_str", label
                    )
            else:
                field_types = _PERSONAL_STRUCTURE_FIELD_TYPES[section]
                for name in required:
                    _validate_structure_field_value(
                        section, name, entry_document[name], field_types[name], label
                    )
            key = tuple(entry_document[name] for name in identity)
            if key in seen:
                raise IntegrityFailure(f"{label} {section} contains a duplicate identity")
            seen.add(key)
            section_entries.append(entry_document)
        normalized[section] = section_entries
    _validate_sequence_definitions(normalized, label)
    return normalized


def _validate_personal_sequence_document(value: Any, label: str) -> dict[str, dict[str, Any]]:
    """Require the exact `sequence_inventory` shape with typed state values."""
    if not isinstance(value, Mapping):
        raise IntegrityFailure(f"{label} must be a JSON object")
    sequences: dict[str, dict[str, Any]] = {}
    for name, entry in value.items():
        if not isinstance(name, str) or "." not in name:
            raise IntegrityFailure(f"{label} contains an invalid sequence name")
        if not isinstance(entry, Mapping) or set(entry) != {"last_value", "is_called"}:
            raise IntegrityFailure(f"{label} sequence {name} has an invalid shape")
        last_value = entry["last_value"]
        is_called = entry["is_called"]
        if type(last_value) is not int or type(is_called) is not bool:
            raise IntegrityFailure(f"{label} sequence {name} has invalid state values")
        sequences[name] = {"last_value": last_value, "is_called": is_called}
    return sequences


def _require_sequence_name_coverage(
    structure: Mapping[str, list[dict[str, Any]]],
    sequences: Mapping[str, Mapping[str, Any]],
    label: str,
) -> None:
    """Require the structure definitions and sequence states to name one set."""
    definitions = {
        f"{entry['schema']}.{entry['name']}" for entry in structure["sequence_definitions"]
    }
    names = set(sequences)
    if definitions != names:
        raise IntegrityFailure(
            f"{label} sequence names differ "
            f"(definitions missing={sorted(definitions - names)}, "
            f"sequences missing={sorted(names - definitions)})"
        )


@dataclass(frozen=True)
class _PersonalStructureSequenceExpectation:
    """One bounded read of the fixed source `schema.json` and `sequences.json`."""

    manifest_sha256: str
    structure_sha256: str
    sequences_sha256: str
    revision: Literal["0025_learning_review", "0026_scheduler"]
    structure: dict[str, list[dict[str, Any]]]
    sequences: dict[str, dict[str, Any]]


def _read_personal_structure_sequences(
    set_path: str | Path,
    *,
    expected_manifest_sha256: str,
    expected_resource: ResourceIdentity,
    expected_revision: str,
) -> _PersonalStructureSequenceExpectation:
    """Read one pinned source structure/sequence pair, one bounded read each.

    The manifest digest must match the caller's independent pin, and its source
    resource and revision must match the request. `schema.json` and
    `sequences.json` are each opened exactly once; the same bytes produce the
    file digest and the parsed document. Section coverage, entry shapes and
    per-section identity uniqueness are checked before comparison.
    """
    if (
        not isinstance(expected_manifest_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_manifest_sha256) is None
    ):
        raise ContractError("expected manifest digest is invalid")
    if not isinstance(expected_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    candidate = Path(set_path)
    if not candidate.is_absolute():
        raise PathError("personal structure/sequence set path must be absolute")
    root = ensure_no_symlink(candidate, "personal structure/sequence set")
    if not root.is_dir():
        raise PathError("personal structure/sequence set must be a directory")

    _, manifest_raw = _read_bounded_personal_set_member(root, "manifest.json", "personal manifest")
    try:
        manifest = PersonalRecoveryManifest.model_validate_json(manifest_raw)
    except ValidationError as exc:
        raise ContractError("personal manifest does not match the pinned set contract") from exc
    if manifest.manifest_sha256 != document_digest(manifest, exclude="manifest_sha256"):
        raise IntegrityFailure("personal manifest digest mismatch")
    if manifest.manifest_sha256 != expected_manifest_sha256:
        raise IntegrityFailure("personal manifest digest does not match the independent pin")
    if manifest.source.resource != expected_resource:
        raise IntegrityFailure("personal manifest source resource mismatch")
    if manifest.source.revision != expected_revision:
        raise IntegrityFailure("personal manifest source revision mismatch")
    canonical_manifest = canonical_bytes(manifest.model_dump(mode="json"))
    if manifest_raw not in (canonical_manifest, canonical_manifest + b"\n"):
        raise IntegrityFailure("personal manifest is not canonical")

    _, structure_raw = _read_bounded_personal_set_member(root, "schema.json", "personal structure")
    if hashlib.sha256(structure_raw).hexdigest() != manifest.structure_sha256:
        raise IntegrityFailure("personal structure file digest does not match the manifest")
    structure_document = _parse_personal_set_document(structure_raw, "personal structure")
    structure = _validate_personal_structure_document(structure_document, "personal structure")

    _, sequences_raw = _read_bounded_personal_set_member(
        root, "sequences.json", "personal sequences"
    )
    if hashlib.sha256(sequences_raw).hexdigest() != manifest.sequences_sha256:
        raise IntegrityFailure("personal sequences file digest does not match the manifest")
    sequences_document = _parse_personal_set_document(sequences_raw, "personal sequences")
    sequences = _validate_personal_sequence_document(sequences_document, "personal sequences")
    _require_sequence_name_coverage(structure, sequences, "personal structure/sequence set")

    return _PersonalStructureSequenceExpectation(
        manifest_sha256=manifest.manifest_sha256,
        structure_sha256=manifest.structure_sha256,
        sequences_sha256=manifest.sequences_sha256,
        revision=manifest.source.revision,
        structure=structure,
        sequences=sequences,
    )


def _personal_structure_difference(
    source: Mapping[str, list[dict[str, Any]]],
    target: Mapping[str, list[dict[str, Any]]],
) -> str | None:
    """Describe the first structure section that is not exactly equal."""
    source_sections = set(source)
    target_sections = set(target)
    if source_sections != target_sections:
        return (
            "sections "
            f"missing={sorted(source_sections - target_sections)} "
            f"extra={sorted(target_sections - source_sections)}"
        )
    for section in sorted(source_sections):
        identity = _PERSONAL_STRUCTURE_IDENTITIES[section]
        source_entries = source[section]
        target_entries = target[section]
        source_by_key = {tuple(entry[name] for name in identity): entry for entry in source_entries}
        target_by_key = {tuple(entry[name] for name in identity): entry for entry in target_entries}
        missing = sorted(source_by_key.keys() - target_by_key.keys(), key=repr)
        extra = sorted(target_by_key.keys() - source_by_key.keys(), key=repr)
        changed = sorted(
            (
                key
                for key in source_by_key.keys() & target_by_key.keys()
                if source_by_key[key] != target_by_key[key]
            ),
            key=repr,
        )
        if missing or extra or changed or source_entries != target_entries:
            detail = f"{section} missing={missing} extra={extra} changed={changed}"
            if not missing and not extra and not changed:
                detail += " order differs"
            return detail
    return None


def _personal_sequence_difference(
    source: Mapping[str, Mapping[str, Any]],
    target: Mapping[str, Mapping[str, Any]],
) -> str | None:
    """Require every sequence name and ``last_value``/``is_called`` to match."""
    missing = sorted(set(source) - set(target))
    extra = sorted(set(target) - set(source))
    changed = sorted(name for name in set(source) & set(target) if source[name] != target[name])
    if not missing and not extra and not changed:
        return None
    detail = f"sequence inventory differs (missing={missing}, extra={extra}, changed={changed})"
    if missing or extra:
        detail += (
            "; every sequence must match exactly and a new-generation sequence"
            " requires an independent mapping proof"
        )
    return detail


def _compare_personal_structure_sequences_on_target(
    connection: Connection,
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    target_resource: ResourceIdentity,
    expected_target_role: str,
    expected_target_database_oid: int,
) -> PersonalStructureSequenceComparison:
    """Exact-compare target structure and sequence state with a pinned source.

    This private entry derives its comparison target by calling
    ``_read_personal_structure_sequences`` with the caller's independently
    pinned source set, manifest digest, source resource and revision. It
    accepts no caller-constructed structure or sequence document.

    The enclosing CLOSED verification holds the target coordination barriers
    and drains; this function supplies one open SQLAlchemy ``Connection`` whose
    exact psycopg driver is in the same active REPEATABLE READ, READ ONLY
    transaction. The target is identified by its actual role, database oid,
    cluster system identifier and PGDATA. The same source JSON output settings
    are applied and verified before the inventories run.

    ``schema_inventory(..., t18p_tls_overlay=True,
    include_sequence_definitions=True)`` and ``sequence_inventory`` are
    compared exactly, including constraints, indexes, triggers, routines,
    views, definitions, sequence parameters/ownership and every sequence's
    ``last_value``/``is_called``.
    ``nextval`` is never called, so next allocation is not claimed. A target
    sequence added for an unimplemented generation is rejected; it requires a
    separate mapping proof and is never ignored as a platform exception.
    Embedded ``acl`` fields are compared only as part of the pinned structure
    inventory; this is not an independent ``permissions.json`` acceptance and
    makes no generation, gate-rebind or history decision.

    This function opens no connection, begins or commits no transaction, writes
    no file, manifest, completion marker or authorization, and makes no
    permission, Owner rebuild, Authority or P3 claim.
    """
    if not isinstance(source_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if not isinstance(target_resource, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    if not isinstance(expected_target_role, str) or not expected_target_role.strip():
        raise ContractError("a caller-designated target reader role is required")
    if expected_target_role == target_resource.database.app_role:
        raise ContractError("the target reader identity cannot be the application role")
    if (
        isinstance(expected_target_database_oid, bool)
        or not isinstance(expected_target_database_oid, int)
        or expected_target_database_oid <= 0
        or expected_target_database_oid != target_resource.database.oid
    ):
        raise ContractError("the target database oid must match the admitted resource")

    expectation = _read_personal_structure_sequences(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=source_resource,
        expected_revision=expected_revision,
    )
    if expectation.revision != expected_revision:
        raise IntegrityFailure("source structure/sequence revision differs from the request")
    if expectation.manifest_sha256 != expected_manifest_sha256:
        raise IntegrityFailure("source structure/sequence manifest differs from the request")

    validate_personal_target_separation(source_resource, target_resource)

    driver = _owner_mode_driver(connection)
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    owner_transaction = _owner_capture_transaction_identity(connection, driver)
    identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during target identity")

    _apply_personal_source_output_settings(driver)
    _verify_personal_source_output_settings(driver)
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security=off is not effective")
    _verify_personal_target_revision(driver, expected_revision)
    _require_supported_personal_data_objects(driver, location="target")

    target_structure = _validate_personal_structure_document(
        schema_inventory(driver, t18p_tls_overlay=True, include_sequence_definitions=True),
        "personal target structure",
    )
    target_sequences = _validate_personal_sequence_document(
        sequence_inventory(driver), "personal target sequences"
    )
    structure_difference = _personal_structure_difference(expectation.structure, target_structure)
    if structure_difference is not None:
        raise IntegrityFailure(f"personal target structure differs: {structure_difference}")
    sequence_difference = _personal_sequence_difference(expectation.sequences, target_sequences)
    if sequence_difference is not None:
        raise IntegrityFailure(f"personal target {sequence_difference}")
    _require_sequence_name_coverage(
        target_structure, target_sequences, "personal target structure/sequence"
    )
    if canonical_bytes(expectation.structure) != canonical_bytes(target_structure):
        raise IntegrityFailure("personal target structure canonical bytes differ from source")
    if canonical_bytes(expectation.sequences) != canonical_bytes(target_sequences):
        raise IntegrityFailure("personal target sequence canonical bytes differ from source")

    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security changed during comparison")
    _verify_personal_source_output_settings(driver)
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during comparison")
    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != identity:
        raise IntegrityFailure("personal target identity changed during comparison")
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during final recheck")

    comparison = PersonalStructureSequenceComparison(
        comparison_version=PERSONAL_STRUCTURE_SEQUENCE_COMPARISON_VERSION,
        schema_revision=expectation.revision,
        source_manifest_sha256=expectation.manifest_sha256,
        structure_file_sha256=expectation.structure_sha256,
        sequences_file_sha256=expectation.sequences_sha256,
        source_resource_incarnation=source_resource.incarnation,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=identity["database_oid"],
        target_cluster_system_identifier=identity["system_identifier"],
        structure_sha256=canonical_digest(target_structure),
        sequence_sha256=canonical_digest(target_sequences),
        structure_relation_count=len(target_structure["relations"]),
        structure_constraint_count=len(target_structure["constraints"]),
        structure_index_count=len(target_structure["indexes"]),
        structure_trigger_count=len(target_structure["triggers"]),
        sequence_count=len(target_sequences),
        sequence_definition_count=len(target_structure["sequence_definitions"]),
        sequence_names=tuple(sorted(target_sequences)),
        coverage=PersonalStructureSequenceCoverage(
            scope="STRUCTURE_AND_SEQUENCE_EXACT",
            structure="EXACT_FULL_INVENTORY",
            sequence_definitions="EXACT_PARAMETERS_AND_OWNED_BY_DEPENDENCY",
            sequences="EXACT_LAST_VALUE_AND_IS_CALLED",
            next_allocation="NOT_VERIFIED_NO_NEXTVAL",
            permissions="NOT_COVERED",
            owner_rebuild="NOT_COVERED",
            authority="NOT_COVERED",
            complete_recovery_set=False,
        ),
        comparison_sha256="0" * 64,
    )
    return comparison.model_copy(
        update={"comparison_sha256": document_digest(comparison, exclude="comparison_sha256")}
    )


def _verify_closed_personal_structure_sequences_target(
    operator_engine: Engine,
    files: MaintenanceFiles,
    lock_digest: str,
    expected: GateSnapshot,
    target_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    expected_target_role: str,
) -> PersonalStructureSequenceComparison:
    """Compare structure and sequences only inside a restored target's CLOSED boundary."""
    if not isinstance(expected, GateSnapshot) or expected.state != "CLOSED":
        raise ContractError("structure/sequence comparison requires an admitted CLOSED snapshot")
    validate_personal_target_separation(source_resource, expected.resource)
    with hold_closed_collection_snapshot(operator_engine, files, lock_digest, expected):
        with target_reader() as connection:
            comparison = _compare_personal_structure_sequences_on_target(
                connection,
                set_path=set_path,
                expected_manifest_sha256=expected_manifest_sha256,
                source_resource=source_resource,
                expected_revision=expected_revision,
                target_resource=expected.resource,
                expected_target_role=expected_target_role,
                expected_target_database_oid=expected.resource.database.oid,
            )
    return comparison


_PERSONAL_PERMISSION_SECTIONS: dict[str, tuple[str, ...]] = {
    "database": ("database", "owner", "acl"),
    "schemas": ("schema", "owner", "acl"),
    "relations": ("schema", "name", "kind", "owner", "acl"),
    "routines": ("schema", "name", "arguments", "owner", "acl"),
    "default_acls": ("owner", "schema", "object_type", "acl"),
}
_PERSONAL_PERMISSION_IDENTITIES: dict[str, tuple[str, ...]] = {
    "database": ("database",),
    "schemas": ("schema",),
    "relations": ("schema", "name"),
    "routines": ("schema", "name", "arguments"),
    "default_acls": ("owner", "schema", "object_type"),
}
_PERSONAL_PERMISSION_FIELD_TYPES: dict[str, dict[str, str]] = {
    "database": {
        "database": "nonempty_str",
        "owner": "nonempty_str",
        "acl": "str_or_none",
    },
    "schemas": {
        "schema": "nonempty_str",
        "owner": "nonempty_str",
        "acl": "str_or_none",
    },
    "relations": {
        "schema": "nonempty_str",
        "name": "nonempty_str",
        "kind": "relation_kind",
        "owner": "nonempty_str",
        "acl": "str_or_none",
    },
    "routines": {
        "schema": "nonempty_str",
        "name": "nonempty_str",
        "arguments": "str",
        "owner": "nonempty_str",
        "acl": "str_or_none",
    },
    "default_acls": {
        "owner": "nonempty_str",
        "schema": "optional_nonempty_str",
        "object_type": "default_acl_object_type",
        "acl": "str_or_none",
    },
}


def _validate_personal_permission_field_value(
    section: str, field_name: str, value: Any, kind: str, label: str
) -> None:
    """Enforce exact Python runtime types before identity hashing or comparison."""
    if kind == "nonempty_str":
        if type(value) is not str or not value:
            raise IntegrityFailure(f"{label} {section}.{field_name} must be a non-empty string")
    elif kind == "str":
        if type(value) is not str:
            raise IntegrityFailure(f"{label} {section}.{field_name} must be a string")
    elif kind == "str_or_none":
        if value is not None and type(value) is not str:
            raise IntegrityFailure(f"{label} {section}.{field_name} must be a string or null")
    elif kind == "optional_nonempty_str":
        if value is not None and (type(value) is not str or not value):
            raise IntegrityFailure(
                f"{label} {section}.{field_name} must be a non-empty string or null"
            )
    elif kind == "relation_kind":
        if type(value) is not str or value not in ("r", "p", "v", "m", "S"):
            raise IntegrityFailure(f"{label} {section}.{field_name} is not a supported kind")
    elif kind == "default_acl_object_type":
        if type(value) is not str or value not in ("r", "S", "f", "T", "n"):
            raise IntegrityFailure(
                f"{label} {section}.{field_name} is not a supported default ACL object type"
            )
    else:
        raise AssertionError(f"unknown permission field type spec: {kind}")


def _validate_personal_permissions_document(
    value: Any, label: str, *, expected_database_name: str
) -> dict[str, list[dict[str, Any]]]:
    """Require every real `permission_inventory` section and entry shape.

    A canonical document that silently drops a section or row, changes a
    runtime type, or repeats an identity is rejected before comparison.
    Identities are built only after every field type is checked, so an
    unhashable JSON value cannot leak ``TypeError``.
    """
    if not isinstance(value, Mapping):
        raise IntegrityFailure(f"{label} must be a JSON object")
    sections = set(value)
    expected_sections = set(_PERSONAL_PERMISSION_SECTIONS)
    if sections != expected_sections:
        missing = sorted(expected_sections - sections)
        extra = sorted(sections - expected_sections)
        raise IntegrityFailure(
            f"{label} sections are incomplete or unknown (missing={missing}, extra={extra})"
        )
    normalized: dict[str, list[dict[str, Any]]] = {}
    for section in _PERSONAL_PERMISSION_SECTIONS:
        entries = value[section]
        if not isinstance(entries, list):
            raise IntegrityFailure(f"{label} {section} section is not a list")
        if section == "database" and len(entries) != 1:
            raise IntegrityFailure(f"{label} database section must contain exactly one row")
        required = _PERSONAL_PERMISSION_SECTIONS[section]
        identity = _PERSONAL_PERMISSION_IDENTITIES[section]
        seen: set[tuple[Any, ...]] = set()
        section_entries: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, Mapping) or set(entry) != set(required):
                raise IntegrityFailure(f"{label} {section} entry shape is invalid")
            entry_document = {name: entry[name] for name in required}
            field_types = _PERSONAL_PERMISSION_FIELD_TYPES[section]
            for name in required:
                _validate_personal_permission_field_value(
                    section, name, entry_document[name], field_types[name], label
                )
            if section == "database" and entry_document["database"] != expected_database_name:
                raise IntegrityFailure(f"{label} database name differs from the expected database")
            key = tuple(entry_document[name] for name in identity)
            if key in seen:
                raise IntegrityFailure(f"{label} {section} contains a duplicate identity")
            seen.add(key)
            section_entries.append(entry_document)
        normalized[section] = section_entries
    return normalized


@dataclass(frozen=True)
class _PersonalPermissionsExpectation:
    """One bounded read of the fixed source `permissions.json` member."""

    manifest_sha256: str
    permissions_sha256: str
    revision: Literal["0025_learning_review", "0026_scheduler"]
    permissions: dict[str, list[dict[str, Any]]]


def _read_personal_permissions(
    set_path: str | Path,
    *,
    expected_manifest_sha256: str,
    expected_resource: ResourceIdentity,
    expected_revision: str,
) -> _PersonalPermissionsExpectation:
    """Read one pinned source permissions member, one bounded read each.

    The manifest digest must match the caller's independent pin, and its source
    resource and revision must match the request. `permissions.json` is opened
    exactly once; the same bytes produce both the file digest and the parsed
    document. Its digest must match the manifest's independently bound
    ``roles_sha256``.
    """
    if (
        not isinstance(expected_manifest_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_manifest_sha256) is None
    ):
        raise ContractError("expected manifest digest is invalid")
    if not isinstance(expected_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    candidate = Path(set_path)
    if not candidate.is_absolute():
        raise PathError("personal permissions set path must be absolute")
    root = ensure_no_symlink(candidate, "personal permissions set")
    if not root.is_dir():
        raise PathError("personal permissions set must be a directory")

    _, manifest_raw = _read_bounded_personal_set_member(root, "manifest.json", "personal manifest")
    try:
        manifest = PersonalRecoveryManifest.model_validate_json(manifest_raw)
    except ValidationError as exc:
        raise ContractError("personal manifest does not match the pinned set contract") from exc
    if manifest.manifest_sha256 != document_digest(manifest, exclude="manifest_sha256"):
        raise IntegrityFailure("personal manifest digest mismatch")
    if manifest.manifest_sha256 != expected_manifest_sha256:
        raise IntegrityFailure("personal manifest digest does not match the independent pin")
    if manifest.source.resource != expected_resource:
        raise IntegrityFailure("personal manifest source resource mismatch")
    if manifest.source.revision != expected_revision:
        raise IntegrityFailure("personal manifest source revision mismatch")
    canonical_manifest = canonical_bytes(manifest.model_dump(mode="json"))
    if manifest_raw not in (canonical_manifest, canonical_manifest + b"\n"):
        raise IntegrityFailure("personal manifest is not canonical")

    _, permissions_raw = _read_bounded_personal_set_member(
        root, "permissions.json", "personal permissions"
    )
    permissions_sha256 = hashlib.sha256(permissions_raw).hexdigest()
    if permissions_sha256 != manifest.roles_sha256:
        raise IntegrityFailure("personal permissions file digest does not match the manifest")
    permissions_document = _parse_personal_set_document(permissions_raw, "personal permissions")
    permissions = _validate_personal_permissions_document(
        permissions_document,
        "personal permissions",
        expected_database_name=expected_resource.database.name,
    )
    return _PersonalPermissionsExpectation(
        manifest_sha256=manifest.manifest_sha256,
        permissions_sha256=permissions_sha256,
        revision=manifest.source.revision,
        permissions=permissions,
    )


def _personal_permissions_difference(
    source: Mapping[str, list[dict[str, Any]]],
    target: Mapping[str, list[dict[str, Any]]],
) -> str | None:
    """Describe the first permissions section that is not exactly equal."""
    source_sections = set(source)
    target_sections = set(target)
    if source_sections != target_sections:
        return (
            "sections "
            f"missing={sorted(source_sections - target_sections)} "
            f"extra={sorted(target_sections - source_sections)}"
        )
    for section in _PERSONAL_PERMISSION_SECTIONS:
        identity = _PERSONAL_PERMISSION_IDENTITIES[section]
        source_entries = source[section]
        target_entries = target[section]
        source_by_key = {tuple(entry[name] for name in identity): entry for entry in source_entries}
        target_by_key = {tuple(entry[name] for name in identity): entry for entry in target_entries}
        missing = sorted(source_by_key.keys() - target_by_key.keys(), key=repr)
        extra = sorted(target_by_key.keys() - source_by_key.keys(), key=repr)
        changed = sorted(
            (
                key
                for key in source_by_key.keys() & target_by_key.keys()
                if source_by_key[key] != target_by_key[key]
            ),
            key=repr,
        )
        if missing or extra or changed or source_entries != target_entries:
            detail = f"{section} missing={missing} extra={extra} changed={changed}"
            if not missing and not extra and not changed:
                detail += " order differs"
            return detail
    return None


def _compare_personal_permissions_on_target(
    connection: Connection,
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    target_resource: ResourceIdentity,
    expected_target_role: str,
    expected_target_database_oid: int,
) -> PersonalPermissionsComparison:
    """Exact-compare target object permissions with a pinned source set.

    This private entry derives its comparison target by calling
    ``_read_personal_permissions`` with the caller's independently pinned
    source set, manifest digest, source resource and revision. It accepts no
    caller-constructed permissions document.

    The enclosing CLOSED verification holds the target coordination barriers
    and drains; this function supplies one open SQLAlchemy ``Connection`` whose
    exact psycopg driver is in the same active REPEATABLE READ, READ ONLY
    transaction. ``permission_inventory`` is called with
    ``normalize_legacy_database_acl=False`` so a legacy database grant cannot
    be hidden by normalization. Known schema checks run before that inventory
    so its ``LIKE`` patterns cannot skip an unknown schema.

    This function opens no connection, begins or commits no transaction, writes
    no file, manifest, completion marker or authorization, and makes no
    cluster-role, Owner rebuild, Authority or P3 claim.
    """
    if not isinstance(source_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if not isinstance(target_resource, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    if not isinstance(expected_target_role, str) or not expected_target_role.strip():
        raise ContractError("a caller-designated target reader role is required")
    if expected_target_role == target_resource.database.app_role:
        raise ContractError("the target reader identity cannot be the application role")
    if (
        isinstance(expected_target_database_oid, bool)
        or not isinstance(expected_target_database_oid, int)
        or expected_target_database_oid <= 0
        or expected_target_database_oid != target_resource.database.oid
    ):
        raise ContractError("the target database oid must match the admitted resource")

    expectation = _read_personal_permissions(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=source_resource,
        expected_revision=expected_revision,
    )
    if expectation.revision != expected_revision:
        raise IntegrityFailure("source permissions revision differs from the request")
    if expectation.manifest_sha256 != expected_manifest_sha256:
        raise IntegrityFailure("source permissions manifest differs from the request")

    validate_personal_target_separation(source_resource, target_resource)

    driver = _owner_mode_driver(connection)
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    owner_transaction = _owner_capture_transaction_identity(connection, driver)
    identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during target identity")

    _apply_personal_source_output_settings(driver)
    _verify_personal_source_output_settings(driver)
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security=off is not effective")
    _verify_personal_target_revision(driver, expected_revision)
    _check_known_schemas(driver, t18p_tls_overlay=True)
    _require_supported_personal_data_objects(driver, location="target")

    target_permissions = _validate_personal_permissions_document(
        permission_inventory(driver, normalize_legacy_database_acl=False),
        "personal target permissions",
        expected_database_name=target_resource.database.name,
    )
    permissions_difference = _personal_permissions_difference(
        expectation.permissions, target_permissions
    )
    if permissions_difference is not None:
        raise IntegrityFailure(f"personal target permissions differ: {permissions_difference}")
    if canonical_bytes(expectation.permissions) != canonical_bytes(target_permissions):
        raise IntegrityFailure("personal target permissions canonical bytes differ from source")

    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("personal target row_security changed during comparison")
    _verify_personal_source_output_settings(driver)
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during comparison")
    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != identity:
        raise IntegrityFailure("personal target identity changed during comparison")
    if _owner_capture_transaction_identity(connection, driver) != owner_transaction:
        raise IntegrityFailure("personal target transaction changed during final recheck")

    comparison = PersonalPermissionsComparison(
        comparison_version=PERSONAL_PERMISSIONS_COMPARISON_VERSION,
        schema_revision=expectation.revision,
        source_manifest_sha256=expectation.manifest_sha256,
        permissions_file_sha256=expectation.permissions_sha256,
        source_resource_incarnation=source_resource.incarnation,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=identity["database_oid"],
        target_cluster_system_identifier=identity["system_identifier"],
        permissions_sha256=canonical_digest(target_permissions),
        database_count=1,
        schema_count=len(target_permissions["schemas"]),
        relation_count=len(target_permissions["relations"]),
        routine_count=len(target_permissions["routines"]),
        default_acl_count=len(target_permissions["default_acls"]),
        coverage=PersonalPermissionsCoverage(
            scope="PERMISSIONS_EXACT",
            object_acls="EXACT_DATABASE_SCHEMA_RELATION_ROUTINE_DEFAULT_ACLS",
            legacy_acl_normalization="DISABLED_EXACT_RAW_ACL",
            cluster_roles_and_memberships="NOT_COVERED_SEPARATE_ROLE_CHECK",
            structure_and_sequences="NOT_COVERED",
            owner_rebuild="NOT_COVERED",
            authority="NOT_COVERED",
            complete_recovery_set=False,
        ),
        comparison_sha256="0" * 64,
    )
    return comparison.model_copy(
        update={"comparison_sha256": document_digest(comparison, exclude="comparison_sha256")}
    )


def _verify_closed_personal_permissions_target(
    operator_engine: Engine,
    files: MaintenanceFiles,
    lock_digest: str,
    expected: GateSnapshot,
    target_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    expected_target_role: str,
) -> PersonalPermissionsComparison:
    """Compare permissions only inside a restored target's CLOSED boundary."""
    if not isinstance(expected, GateSnapshot) or expected.state != "CLOSED":
        raise ContractError("permissions comparison requires an admitted CLOSED snapshot")
    validate_personal_target_separation(source_resource, expected.resource)
    with hold_closed_collection_snapshot(operator_engine, files, lock_digest, expected):
        with target_reader() as connection:
            comparison = _compare_personal_permissions_on_target(
                connection,
                set_path=set_path,
                expected_manifest_sha256=expected_manifest_sha256,
                source_resource=source_resource,
                expected_revision=expected_revision,
                target_resource=expected.resource,
                expected_target_role=expected_target_role,
                expected_target_database_oid=expected.resource.database.oid,
            )
    return comparison


def _validate_personal_target_verification_inputs(
    *,
    source_resource: ResourceIdentity,
    target_resource: ResourceIdentity,
    expected_revision: str,
    expected_target_role: str,
    expected_target_database_oid: int,
    expected_source_timezone: str | ZoneInfo | None,
) -> None:
    if not isinstance(source_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if not isinstance(target_resource, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    if not isinstance(expected_target_role, str) or not expected_target_role.strip():
        raise ContractError("a caller-designated target reader role is required")
    if expected_target_role in {target_resource.database.app_role, "t18p_session"}:
        raise ContractError("the target reader identity cannot be an application writer role")
    if (
        isinstance(expected_target_database_oid, bool)
        or not isinstance(expected_target_database_oid, int)
        or expected_target_database_oid <= 0
        or expected_target_database_oid != target_resource.database.oid
    ):
        raise ContractError("the target database oid must match the admitted resource")
    _owner_closure_expected_timezone(expected_source_timezone, expected_revision)
    validate_personal_target_separation(source_resource, target_resource)


def _verify_personal_recovery_on_target(
    connection: Connection,
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    target_resource: ResourceIdentity,
    expected_target_role: str,
    expected_target_database_oid: int,
    expected_source_timezone: str | ZoneInfo | None = None,
) -> PersonalTargetVerificationReceipt:
    """Verify five exact components on one active target snapshot.

    A completed source set is required before any target database call. The
    caller supplies one open SQLAlchemy ``Connection`` whose exact psycopg
    driver is already in a REPEATABLE READ, READ ONLY transaction; no
    caller-constructed sub-receipt or source document is accepted.

    The five private comparisons run in a fixed order on that one connection.
    After each step and again at the end, the same backend, virtual
    transaction, roles, database oid, cluster system identifier, PGDATA and
    source set directory identity are rechecked. The manifest and completion
    marker bytes are re-verified at the end so a source set replaced, mutated
    or revoked during verification cannot produce a receipt.

    This function opens, begins and commits no transaction, writes no file or
    database row, and makes no cluster-role, next-allocation, generation
    state-machine, Authority or P3 claim.
    """
    _validate_personal_target_verification_inputs(
        source_resource=source_resource,
        target_resource=target_resource,
        expected_revision=expected_revision,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
        expected_source_timezone=expected_source_timezone,
    )

    readback, completion = read_completed_personal_recovery_set(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=source_resource,
        expected_revision=expected_revision,
    )
    initial_set_identity = _directory_file_identity(readback.set_path)
    _, initial_manifest_raw = _read_bounded_personal_set_member(
        readback.set_path, "manifest.json", "personal RecoverySet manifest"
    )
    if hashlib.sha256(initial_manifest_raw).hexdigest() != readback.manifest_file_sha256:
        raise IntegrityFailure("personal source manifest changed during initial read")
    _, initial_completion_raw = _read_bounded_personal_set_member(
        readback.set_path, "completion.json", "personal completion marker"
    )
    initial_completion_file_sha256 = hashlib.sha256(initial_completion_raw).hexdigest()
    if (
        load_personal_completion(
            _personal_member_file(readback.set_path, "completion.json"),
            manifest=readback.manifest,
            expected_manifest_file_sha256=readback.manifest_file_sha256,
            expected_completion_file_sha256=initial_completion_file_sha256,
        )
        != completion
    ):
        raise IntegrityFailure("personal source completion marker changed during initial read")
    _verify_directory_identity(
        readback.set_path, initial_set_identity, "personal source RecoverySet"
    )

    driver = _owner_mode_driver(connection)
    if isinstance(driver, psycopg.Connection) and (
        driver.autocommit or driver.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS
    ):
        raise IntegrityFailure(
            "personal target verification requires an active explicit transaction"
        )
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    initial_transaction = _owner_capture_transaction_identity(connection, driver)
    initial_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )

    def recheck(label: str) -> None:
        _verify_directory_identity(
            readback.set_path, initial_set_identity, "personal source RecoverySet"
        )
        if _owner_capture_transaction_identity(connection, driver) != initial_transaction:
            raise IntegrityFailure(f"personal target transaction changed after {label}")
        if (
            _personal_target_identity(
                driver,
                expected=target_resource,
                expected_role=expected_target_role,
                expected_database_oid=expected_target_database_oid,
            )
            != initial_identity
        ):
            raise IntegrityFailure(f"personal target identity changed after {label}")

    structure_sequence = _compare_personal_structure_sequences_on_target(
        connection,
        set_path=readback.set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        source_resource=source_resource,
        expected_revision=expected_revision,
        target_resource=target_resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
    )
    recheck("structure/sequence comparison")

    permissions = _compare_personal_permissions_on_target(
        connection,
        set_path=readback.set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        source_resource=source_resource,
        expected_revision=expected_revision,
        target_resource=target_resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
    )
    recheck("permissions comparison")

    stable_content = _compare_personal_stable_content_on_target(
        connection,
        set_path=readback.set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        source_resource=source_resource,
        expected_revision=expected_revision,
        target_resource=target_resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
    )
    recheck("stable content comparison")

    maintenance_history = _read_personal_maintenance_history_on_target(
        connection,
        set_path=readback.set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        source_resource=source_resource,
        expected_revision=expected_revision,
        target_resource=target_resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
    )
    recheck("maintenance history readback")

    owner_closure = _compare_personal_owner_closure_on_target(
        connection,
        set_path=readback.set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        source_resource=source_resource,
        expected_revision=expected_revision,
        target_resource=target_resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
        expected_source_timezone=expected_source_timezone,
    )
    recheck("Owner closure comparison")

    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != initial_identity:
        raise IntegrityFailure("personal target identity changed during verification")
    if _owner_capture_transaction_identity(connection, driver) != initial_transaction:
        raise IntegrityFailure("personal target transaction changed during final recheck")
    _verify_directory_identity(
        readback.set_path, initial_set_identity, "personal source RecoverySet"
    )
    _, final_manifest_raw = _read_bounded_personal_set_member(
        readback.set_path, "manifest.json", "personal RecoverySet manifest"
    )
    if hashlib.sha256(final_manifest_raw).hexdigest() != readback.manifest_file_sha256:
        raise IntegrityFailure("personal source manifest changed during verification")
    final_completion = load_personal_completion(
        _personal_member_file(readback.set_path, "completion.json"),
        manifest=readback.manifest,
        expected_manifest_file_sha256=readback.manifest_file_sha256,
        expected_completion_file_sha256=initial_completion_file_sha256,
    )
    if final_completion != completion:
        raise IntegrityFailure("personal source completion marker changed during verification")
    _verify_directory_identity(
        readback.set_path, initial_set_identity, "personal source RecoverySet"
    )

    revision = cast(Literal["0025_learning_review", "0026_scheduler"], expected_revision)
    coverage = PersonalTargetVerificationCoverage(
        scope="CLOSED_TARGET_FIVE_COMPONENT_READBACK",
        source_set_completed=True,
        structure_and_sequences="EXACT_V2_PARAMETERS_OWNERSHIP_AND_STATE",
        permissions="EXACT_OBJECT_ACLS_RAW",
        stable_content="EXACT_NON_GATE_TABLES",
        retained_maintenance_history="EXACT_PREFIX_AND_HASH_CHAIN",
        owner_closure="EXACT_BOUNDED_OWNER_SEGMENTS",
        cluster_roles_and_memberships="NOT_COVERED_SEPARATE_ROLE_CHECK",
        next_allocation="NOT_VERIFIED_NO_NEXTVAL",
        new_generation_state_machine="NOT_VERIFIED",
        full_authority_directory="NOT_COVERED",
        p3="NOT_RUN",
    )
    draft = PersonalTargetVerificationReceipt.model_construct(
        verification_version=PERSONAL_TARGET_VERIFICATION_VERSION,
        schema_revision=revision,
        set_id=readback.manifest.set_id,
        run_id=readback.manifest.run_id,
        source_manifest_sha256=readback.manifest.manifest_sha256,
        source_manifest_file_sha256=readback.manifest_file_sha256,
        source_completion_sha256=completion.completion_sha256,
        source_resource_incarnation=source_resource.incarnation,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=final_identity["database_oid"],
        target_cluster_system_identifier=final_identity["system_identifier"],
        structure_sequence=structure_sequence,
        permissions=permissions,
        stable_content=stable_content,
        maintenance_history=maintenance_history,
        owner_closure=owner_closure,
        coverage=coverage,
        verification_sha256="0" * 64,
    )
    return PersonalTargetVerificationReceipt(
        verification_version=PERSONAL_TARGET_VERIFICATION_VERSION,
        schema_revision=revision,
        set_id=readback.manifest.set_id,
        run_id=readback.manifest.run_id,
        source_manifest_sha256=readback.manifest.manifest_sha256,
        source_manifest_file_sha256=readback.manifest_file_sha256,
        source_completion_sha256=completion.completion_sha256,
        source_resource_incarnation=source_resource.incarnation,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=final_identity["database_oid"],
        target_cluster_system_identifier=final_identity["system_identifier"],
        structure_sequence=structure_sequence,
        permissions=permissions,
        stable_content=stable_content,
        maintenance_history=maintenance_history,
        owner_closure=owner_closure,
        coverage=coverage,
        verification_sha256=document_digest(draft, exclude="verification_sha256"),
    )


def _verify_closed_personal_recovery_target(
    operator_engine: Engine,
    files: MaintenanceFiles,
    lock_digest: str,
    expected: GateSnapshot,
    target_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    set_path: str | Path,
    expected_manifest_sha256: str,
    source_resource: ResourceIdentity,
    expected_revision: str,
    expected_target_role: str,
    expected_source_timezone: str | ZoneInfo | None = None,
) -> PersonalTargetVerificationReceipt:
    """Verify all five components inside one restored target's CLOSED boundary."""
    if not isinstance(expected, GateSnapshot) or expected.state != "CLOSED":
        raise ContractError("unified target verification requires an admitted CLOSED snapshot")
    if not callable(target_reader):
        raise ContractError("a target reader context manager is required")
    _validate_personal_target_verification_inputs(
        source_resource=source_resource,
        target_resource=expected.resource,
        expected_revision=expected_revision,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected.resource.database.oid,
        expected_source_timezone=expected_source_timezone,
    )
    read_completed_personal_recovery_set(
        set_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_resource=source_resource,
        expected_revision=expected_revision,
    )
    with hold_closed_collection_snapshot(operator_engine, files, lock_digest, expected):
        with target_reader() as connection:
            receipt = _verify_personal_recovery_on_target(
                connection,
                set_path=set_path,
                expected_manifest_sha256=expected_manifest_sha256,
                source_resource=source_resource,
                expected_revision=expected_revision,
                target_resource=expected.resource,
                expected_target_role=expected_target_role,
                expected_target_database_oid=expected.resource.database.oid,
                expected_source_timezone=expected_source_timezone,
            )
        if not connection.closed:
            raise IntegrityFailure(
                "personal target verification connection stayed open after reader exit"
            )
    return receipt


_PERSONAL_CLUSTER_ROLES = (
    "t18p_gate_owner",
    "t18p_observer",
    "t18p_operator",
    "t18p_session",
    "ts_test",
)
_PERSONAL_CLUSTER_ROLE_BOOLEANS = (
    "rolcanlogin",
    "rolsuper",
    "rolcreaterole",
    "rolcreatedb",
    "rolreplication",
    "rolbypassrls",
)
_PERSONAL_MAINTENANCE_EVENT_SEQUENCE = "platform.maintenance_events_event_seq_seq"


_PERSONAL_TARGET_READER_PREDEFINED_ROLES = frozenset(
    {
        "pg_read_all_data",
        "pg_read_all_settings",
    }
)
_PERSONAL_TARGET_DISALLOWED_READER_ROLES = frozenset(
    {
        "t18p_gate_owner",
        "t18p_observer",
        "t18p_operator",
        "t18p_session",
    }
)


def _validate_personal_roles_sequence_target_inputs(
    *,
    target_resource: ResourceIdentity,
    expected_target_role: str,
    expected_target_database_oid: int,
) -> None:
    """Reject every invalid target input before a lock or database call."""
    if not isinstance(target_resource, ResourceIdentity):
        raise ContractError("a pinned target resource identity is required")
    if target_resource.database.name != TEST_DATABASE:
        raise ContractError("the target resource is not the dedicated TEST database")
    if target_resource.database.app_role != EXPECTED_ROLE:
        raise ContractError("the target resource does not use the expected application role")
    if (target_resource.cluster.host, target_resource.cluster.port) != (
        TEST_HOST,
        PERSONAL_TARGET_PORT,
    ):
        raise ContractError("the target resource is not the approved P3 endpoint")
    if PureWindowsPath(target_resource.cluster.data_directory) != PERSONAL_TARGET_PGDATA:
        raise ContractError("the target resource data directory is not the approved P3 PGDATA")
    if PureWindowsPath(target_resource.cas.root) != PERSONAL_TARGET_CAS_ROOT:
        raise ContractError("the target resource CAS root is not the approved P3 CAS root")
    if (
        not isinstance(expected_target_role, str)
        or not expected_target_role.strip()
        or expected_target_role != expected_target_role.strip()
    ):
        raise ContractError("a caller-designated target reader role is required")
    if expected_target_role.startswith("pg_"):
        raise ContractError("the target reader role cannot be a reserved pg_ role")
    if expected_target_role in {target_resource.database.app_role, "t18p_session"}:
        raise ContractError("the target reader identity cannot be an application writer role")
    if expected_target_role in _PERSONAL_TARGET_DISALLOWED_READER_ROLES:
        raise ContractError(
            "the target reader identity must be ts_bootstrap_admin or a dedicated read-only role"
        )
    if (
        isinstance(expected_target_database_oid, bool)
        or not isinstance(expected_target_database_oid, int)
        or expected_target_database_oid <= 0
        or expected_target_database_oid != target_resource.database.oid
    ):
        raise ContractError("the target database oid must match the admitted resource")


_PERSONAL_PG_SEQUENCE_BOUNDS: dict[str, tuple[int, int]] = {
    "smallint": (-32768, 32767),
    "integer": (-2147483648, 2147483647),
    "bigint": (-9223372036854775808, 9223372036854775807),
}


def _verify_personal_cluster_roles_on_target(
    connection: Connection,
    *,
    target_resource: ResourceIdentity,
    expected_target_role: str,
    expected_target_database_oid: int,
) -> PersonalClusterRolesVerification:
    """Verify the closed target cluster role catalog and one-way membership.

    The caller supplies one open SQLAlchemy connection whose exact psycopg
    driver is already in a REPEATABLE READ, READ ONLY transaction. Every
    non-``pg_`` role on the cluster and every ``pg_auth_members`` edge touching
    any non-``pg_`` role is inspected. This function opens, begins and commits
    no transaction, writes no file or database object, and never evaluates a
    sequence next value.
    """
    _validate_personal_roles_sequence_target_inputs(
        target_resource=target_resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
    )

    driver = _owner_mode_driver(connection)
    if isinstance(driver, psycopg.Connection) and (
        driver.autocommit or driver.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS
    ):
        raise IntegrityFailure("cluster roles verification requires an active transaction")
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    initial_transaction = _owner_capture_transaction_identity(connection, driver)
    initial_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )

    driver.execute("SET LOCAL search_path = pg_catalog, pg_temp")
    role_rows = _table_rows(
        driver,
        """
        SELECT rolname, rolcanlogin, rolsuper, rolcreaterole,
               rolcreatedb, rolreplication, rolbypassrls
        FROM pg_catalog.pg_roles
        WHERE NOT pg_catalog.starts_with(rolname, 'pg_')
        ORDER BY rolname
        """,
    )
    roles: list[dict[str, Any]] = []
    for row in role_rows:
        role_name = row["rolname"]
        if type(role_name) is not str or not role_name or role_name.startswith("pg_"):
            raise IntegrityFailure("cluster role name is invalid")
        for field in _PERSONAL_CLUSTER_ROLE_BOOLEANS:
            if type(row[field]) is not bool:
                raise IntegrityFailure(f"cluster role {field} is not a boolean")
        roles.append(
            {
                "rolname": role_name,
                "rolcanlogin": row["rolcanlogin"],
                "rolsuper": row["rolsuper"],
                "rolcreaterole": row["rolcreaterole"],
                "rolcreatedb": row["rolcreatedb"],
                "rolreplication": row["rolreplication"],
                "rolbypassrls": row["rolbypassrls"],
            }
        )
    roles.sort(key=lambda item: item["rolname"])
    role_names = [row["rolname"] for row in roles]
    expected_role_set = set(_PERSONAL_CLUSTER_ROLES) | {ADMIN_ROLE}
    if expected_target_role not in expected_role_set:
        expected_role_set.add(expected_target_role)
    expected_sorted_roles = tuple(sorted(expected_role_set))
    if len(set(role_names)) != len(role_names) or tuple(role_names) != expected_sorted_roles:
        raise IntegrityFailure(
            "cluster role catalog is missing required roles or contains unexpected roles"
        )
    roles_by_name = {role["rolname"]: role for role in roles}
    admin_role = roles_by_name[ADMIN_ROLE]
    if not admin_role["rolcanlogin"] or not admin_role["rolsuper"]:
        raise IntegrityFailure("bootstrap admin role does not match the expected cluster posture")
    for role_name in expected_sorted_roles:
        if role_name == ADMIN_ROLE:
            continue
        role = roles_by_name[role_name]
        if any(
            role[field]
            for field in (
                "rolsuper",
                "rolcreaterole",
                "rolcreatedb",
                "rolreplication",
                "rolbypassrls",
            )
        ):
            raise IntegrityFailure("cluster role has privileged attributes")
    for role_name in ("ts_test", "t18p_session", "t18p_gate_owner"):
        if roles_by_name[role_name]["rolcanlogin"]:
            raise IntegrityFailure("writer and gate owner roles must be NOLOGIN")
    for role_name in ("t18p_observer", "t18p_operator"):
        if not roles_by_name[role_name]["rolcanlogin"]:
            raise IntegrityFailure("observer and operator roles must be LOGIN")
    if expected_target_role not in ("t18p_observer", "t18p_operator", ADMIN_ROLE):
        if not roles_by_name[expected_target_role]["rolcanlogin"]:
            raise IntegrityFailure("target reader role must be LOGIN")

    membership_rows = _table_rows(
        driver,
        """
        SELECT r.rolname AS role_name, mem.rolname AS member_name,
               m.admin_option, m.inherit_option, m.set_option
        FROM pg_catalog.pg_auth_members m
        JOIN pg_catalog.pg_roles r ON r.oid = m.roleid
        JOIN pg_catalog.pg_roles mem ON mem.oid = m.member
        WHERE NOT pg_catalog.starts_with(r.rolname, 'pg_')
           OR NOT pg_catalog.starts_with(mem.rolname, 'pg_')
        ORDER BY r.rolname, mem.rolname, m.admin_option,
                 m.inherit_option, m.set_option
        """,
    )
    memberships: list[tuple[str, str, bool, bool, bool]] = []
    for row in membership_rows:
        role_name = row["role_name"]
        member_name = row["member_name"]
        if type(role_name) is not str or type(member_name) is not str:
            raise IntegrityFailure("cluster membership names are not strings")
        for field in ("admin_option", "inherit_option", "set_option"):
            if type(row[field]) is not bool:
                raise IntegrityFailure(f"cluster membership {field} is not a boolean")
        memberships.append(
            (
                role_name,
                member_name,
                row["admin_option"],
                row["inherit_option"],
                row["set_option"],
            )
        )
    memberships.sort()
    base_membership = ("t18p_session", "t18p_gate_owner", False, True, False)
    if len(set(memberships)) != len(memberships) or base_membership not in memberships:
        raise IntegrityFailure("target cluster memberships are not the exact closed allowlist")
    extra_memberships = [edge for edge in memberships if edge != base_membership]
    if expected_target_role == ADMIN_ROLE:
        if extra_memberships:
            raise IntegrityFailure("target cluster memberships are not the exact closed allowlist")
    else:
        allowed_extra = {
            (predefined, expected_target_role, False, True, False)
            for predefined in _PERSONAL_TARGET_READER_PREDEFINED_ROLES
        }
        if any(edge not in allowed_extra for edge in extra_memberships):
            raise IntegrityFailure("target cluster memberships are not the exact closed allowlist")

    if _owner_capture_transaction_identity(connection, driver) != initial_transaction:
        raise IntegrityFailure("personal target transaction changed during role verification")
    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != initial_identity:
        raise IntegrityFailure("personal target identity changed during role verification")

    normalized_memberships = [
        {
            "role_name": role_name,
            "member_name": member_name,
            "admin_option": admin_option,
            "inherit_option": inherit_option,
            "set_option": set_option,
        }
        for role_name, member_name, admin_option, inherit_option, set_option in memberships
    ]
    coverage = PersonalClusterRolesCoverage(
        scope="CLOSED_TARGET_CLUSTER_ROLES_AND_MEMBERSHIPS",
        required_roles="EXACT_ATTRIBUTES_AND_NOLOGIN_ISOLATION",
        role_memberships="EXACT_CLOSED_ALLOWLIST_CHECKED",
        object_acls="NOT_COVERED_SEPARATE_PERMISSIONS_CHECK",
        next_allocation="NOT_VERIFIED_NO_NEXTVAL",
        p3="NOT_RUN",
    )
    draft = PersonalClusterRolesVerification.model_construct(
        verification_version=PERSONAL_CLUSTER_ROLES_VERIFICATION_VERSION,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=final_identity["database_oid"],
        target_cluster_system_identifier=final_identity["system_identifier"],
        checked_roles=expected_sorted_roles,
        observed_memberships=tuple(memberships),
        roles_snapshot_sha256=canonical_digest(
            {"roles": roles, "memberships": normalized_memberships}
        ),
        coverage=coverage,
        verification_sha256="0" * 64,
    )
    return PersonalClusterRolesVerification(
        verification_version=PERSONAL_CLUSTER_ROLES_VERIFICATION_VERSION,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=final_identity["database_oid"],
        target_cluster_system_identifier=final_identity["system_identifier"],
        checked_roles=expected_sorted_roles,
        observed_memberships=tuple(memberships),
        roles_snapshot_sha256=draft.roles_snapshot_sha256,
        coverage=coverage,
        verification_sha256=document_digest(draft, exclude="verification_sha256"),
    )


def _verify_closed_personal_cluster_roles_target(
    operator_engine: Engine,
    files: MaintenanceFiles,
    lock_digest: str,
    expected: GateSnapshot,
    target_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    expected_target_role: str,
) -> PersonalClusterRolesVerification:
    """Verify target roles only inside a restored target's CLOSED boundary."""
    if not isinstance(expected, GateSnapshot) or expected.state != "CLOSED":
        raise ContractError("cluster roles verification requires an admitted CLOSED snapshot")
    if not callable(target_reader):
        raise ContractError("a target reader context manager is required")
    _validate_personal_roles_sequence_target_inputs(
        target_resource=expected.resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected.resource.database.oid,
    )
    with hold_closed_collection_snapshot(operator_engine, files, lock_digest, expected):
        with target_reader() as connection:
            verification = _verify_personal_cluster_roles_on_target(
                connection,
                target_resource=expected.resource,
                expected_target_role=expected_target_role,
                expected_target_database_oid=expected.resource.database.oid,
            )
        if not connection.closed:
            raise IntegrityFailure(
                "cluster roles verification connection stayed open after reader exit"
            )
    return verification


def _verify_personal_sequence_allocation_readiness_on_target(
    connection: Connection,
    *,
    target_resource: ResourceIdentity,
    expected_revision: str,
    expected_target_role: str,
    expected_target_database_oid: int,
    expected_maintenance_tail_seq: int,
) -> PersonalSequenceReadinessReceipt:
    """Read sequence definitions and next values without ever allocating.

    The caller supplies one open SQLAlchemy connection whose exact psycopg
    driver is already in a REPEATABLE READ, READ ONLY transaction. Every
    statement is a catalog read or a bounded aggregate read with
    ``search_path = pg_catalog, pg_temp`` and ``row_security = off``. This
    function never executes ``nextval`` or ``setval``, writes no file or
    database object, and makes no P3 or release claim.
    """
    _validate_personal_roles_sequence_target_inputs(
        target_resource=target_resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
    )
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    if (
        isinstance(expected_maintenance_tail_seq, bool)
        or not isinstance(expected_maintenance_tail_seq, int)
        or expected_maintenance_tail_seq <= 0
    ):
        raise ContractError("a positive maintenance event tail sequence is required")

    driver = _owner_mode_driver(connection)
    if isinstance(driver, psycopg.Connection) and (
        driver.autocommit or driver.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS
    ):
        raise IntegrityFailure("sequence readiness requires an active transaction")
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    initial_transaction = _owner_capture_transaction_identity(connection, driver)
    initial_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )

    driver.execute("SET LOCAL search_path = pg_catalog, pg_temp")
    driver.execute("SET LOCAL row_security = off")
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("sequence readiness requires row_security = off")
    _check_known_schemas(driver, t18p_tls_overlay=True)
    _verify_personal_target_revision(driver, expected_revision)
    _require_supported_personal_data_objects(driver, location="target")

    definitions = _sequence_definitions(driver)
    inventory = sequence_inventory(driver)
    definition_names = {f"{row['schema']}.{row['name']}" for row in definitions}
    if len(definitions) != len(definition_names):
        raise IntegrityFailure("sequence definitions contain duplicate sequence names")
    inventory_names = set(inventory)
    if not definition_names or definition_names != inventory_names:
        raise IntegrityFailure("sequence definitions and inventory do not match")
    if _PERSONAL_MAINTENANCE_EVENT_SEQUENCE not in definition_names:
        raise IntegrityFailure("maintenance event sequence is missing")

    entries: list[PersonalSequenceReadinessEntry] = []
    maintenance_next: int | None = None
    for definition in sorted(definitions, key=lambda row: f"{row['schema']}.{row['name']}"):
        schema = definition["schema"]
        name = definition["name"]
        sequence_name = f"{schema}.{name}"
        if type(schema) is not str or type(name) is not str or not schema or not name:
            raise IntegrityFailure("sequence definition identity is not a string")
        if definition["cycle"] is not False:
            raise IntegrityFailure(f"sequence {sequence_name} cycles")
        for field in (
            "start_value",
            "increment_by",
            "min_value",
            "max_value",
            "cache_size",
        ):
            if type(definition[field]) is not int:
                raise IntegrityFailure(f"sequence {sequence_name} {field} is not an integer")
        increment_by = definition["increment_by"]
        min_value = definition["min_value"]
        max_value = definition["max_value"]
        if increment_by == 0:
            raise IntegrityFailure(f"sequence {sequence_name} increment is zero")
        if min_value > max_value:
            raise IntegrityFailure(f"sequence {sequence_name} bounds are inverted")
        data_type = definition["data_type"]
        if data_type not in _PERSONAL_PG_SEQUENCE_BOUNDS:
            raise IntegrityFailure(f"sequence {sequence_name} data type is invalid")
        type_min, type_max = _PERSONAL_PG_SEQUENCE_BOUNDS[data_type]
        if not type_min <= increment_by <= type_max:
            raise IntegrityFailure(f"sequence {sequence_name} increment exceeds {data_type} range")
        if not type_min <= min_value <= max_value <= type_max:
            raise IntegrityFailure(f"sequence {sequence_name} bounds exceed {data_type} range")

        state = inventory[sequence_name]
        if not isinstance(state, dict) or set(state) != {"last_value", "is_called"}:
            raise IntegrityFailure(f"sequence {sequence_name} state is invalid")
        last_value = state["last_value"]
        is_called = state["is_called"]
        if last_value is not None and type(last_value) is not int:
            raise IntegrityFailure(f"sequence {sequence_name} last value is not an integer")
        if last_value is not None and not type_min <= last_value <= type_max:
            raise IntegrityFailure(f"sequence {sequence_name} last value exceeds {data_type} range")
        if type(is_called) is not bool:
            raise IntegrityFailure(f"sequence {sequence_name} is_called is not a boolean")
        if is_called:
            if last_value is None:
                raise IntegrityFailure(f"sequence {sequence_name} is called without a last value")
            expected_next_value = last_value + increment_by
        else:
            expected_next_value = definition["start_value"] if last_value is None else last_value
        if not min_value <= expected_next_value <= max_value:
            raise IntegrityFailure(f"sequence {sequence_name} next value is outside its bounds")

        owned_schema = definition["owned_by_schema"]
        owned_relation = definition["owned_by_relation"]
        owned_column = definition["owned_by_column"]
        ownership = (owned_schema, owned_relation, owned_column)
        if any(value is None for value in ownership) and any(
            value is not None for value in ownership
        ):
            raise IntegrityFailure(f"sequence {sequence_name} ownership is incomplete")
        owned_by_table: str | None = None
        observed_column_extreme: int | None = None
        if owned_schema is not None:
            if (
                type(owned_schema) is not str
                or type(owned_relation) is not str
                or type(owned_column) is not str
                or not owned_schema
                or not owned_relation
                or not owned_column
            ):
                raise IntegrityFailure(f"sequence {sequence_name} ownership is not a string")
            relation_rows = driver.execute(
                """
                SELECT c.oid, c.relkind, c.relpersistence, c.relispartition,
                       c.relrowsecurity, c.relforcerowsecurity,
                       EXISTS (
                           SELECT 1 FROM pg_catalog.pg_inherits AS i
                           WHERE i.inhrelid = c.oid OR i.inhparent = c.oid
                       ) AS has_inheritance
                FROM pg_catalog.pg_class AS c
                JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s
                """,
                (owned_schema, owned_relation),
            ).fetchall()
            if len(relation_rows) != 1 or len(relation_rows[0]) != 7:
                raise IntegrityFailure(f"sequence {sequence_name} owning relation is missing")
            (
                relation_oid,
                relation_kind,
                relation_persistence,
                relation_is_partition,
                relation_rls,
                relation_force_rls,
                has_inheritance,
            ) = relation_rows[0]
            if relation_kind not in ("r", "p") or relation_persistence != "p":
                raise IntegrityFailure(
                    f"sequence {sequence_name} owning relation is not a persistent table"
                )
            if relation_rls is not False or relation_force_rls is not False:
                raise IntegrityFailure(
                    f"sequence {sequence_name} owning relation has row-level security enabled"
                )
            if relation_kind == "r":
                if relation_is_partition is not False or has_inheritance is not False:
                    raise IntegrityFailure(
                        f"sequence {sequence_name} owning table participates in inheritance"
                    )
            else:
                if sequence_name == _PERSONAL_MAINTENANCE_EVENT_SEQUENCE:
                    raise IntegrityFailure(
                        "maintenance event sequence owning table cannot be partitioned"
                    )
                bad_partitions = driver.execute(
                    """
                    WITH RECURSIVE parts(oid) AS (
                        SELECT i.inhrelid FROM pg_catalog.pg_inherits AS i
                        WHERE i.inhparent = %s
                        UNION ALL
                        SELECT i.inhrelid FROM pg_catalog.pg_inherits AS i
                        JOIN parts AS p ON i.inhparent = p.oid
                    )
                    SELECT c.relkind, c.relpersistence, c.relrowsecurity, c.relforcerowsecurity
                    FROM parts AS p
                    JOIN pg_catalog.pg_class AS c ON c.oid = p.oid
                    WHERE c.relkind NOT IN ('r', 'p')
                       OR c.relpersistence <> 'p'
                       OR c.relrowsecurity
                       OR c.relforcerowsecurity
                    """,
                    (relation_oid,),
                ).fetchall()
                if bad_partitions:
                    raise IntegrityFailure(
                        f"sequence {sequence_name} partitioned owning table has unsupported leaves"
                    )
            aggregate = "pg_catalog.max" if increment_by > 0 else "pg_catalog.min"
            from_clause = (
                "SELECT {}({}) FROM ONLY {}.{}"
                if relation_kind == "r"
                else "SELECT {}({}) FROM {}.{}"
            )
            extreme_row = driver.execute(
                sql.SQL(from_clause).format(
                    sql.SQL(aggregate),
                    sql.Identifier(owned_column),
                    sql.Identifier(owned_schema),
                    sql.Identifier(owned_relation),
                )
            ).fetchone()
            if extreme_row is None or len(extreme_row) != 1:
                raise IntegrityFailure(f"sequence {sequence_name} column extreme is unavailable")
            observed_column_extreme = extreme_row[0]
            if observed_column_extreme is not None and type(observed_column_extreme) is not int:
                raise IntegrityFailure(f"sequence {sequence_name} column extreme is not an integer")
            if observed_column_extreme is not None:
                if not type_min <= observed_column_extreme <= type_max:
                    raise IntegrityFailure(
                        f"sequence {sequence_name} column extreme exceeds {data_type} range"
                    )
                if increment_by > 0 and expected_next_value <= observed_column_extreme:
                    raise IntegrityFailure(
                        f"sequence {sequence_name} next value collides with the column maximum"
                    )
                if increment_by < 0 and expected_next_value >= observed_column_extreme:
                    raise IntegrityFailure(
                        f"sequence {sequence_name} next value collides with the column minimum"
                    )
            owned_by_table = f"{owned_schema}.{owned_relation}"

        if sequence_name == _PERSONAL_MAINTENANCE_EVENT_SEQUENCE:
            if owned_by_table != "platform.maintenance_events" or owned_column != "event_seq":
                raise IntegrityFailure("maintenance event sequence ownership is not exact")
            if increment_by <= 0:
                raise IntegrityFailure("maintenance event sequence is not ascending")
            if observed_column_extreme != expected_maintenance_tail_seq:
                raise IntegrityFailure("maintenance event column extreme differs from the tail")
            if expected_next_value <= expected_maintenance_tail_seq:
                raise IntegrityFailure("maintenance event next value does not exceed the tail")
            maintenance_next = expected_next_value

        entries.append(
            PersonalSequenceReadinessEntry(
                sequence_name=sequence_name,
                data_type=cast(Literal["smallint", "integer", "bigint"], data_type),
                increment_by=increment_by,
                min_value=min_value,
                max_value=max_value,
                cycle=False,
                last_value=last_value,
                is_called=is_called,
                expected_next_value=expected_next_value,
                owned_by_table=owned_by_table,
                owned_by_column=owned_column,
                observed_column_extreme=observed_column_extreme,
            )
        )

    if maintenance_next is None:
        raise IntegrityFailure("maintenance event sequence readiness is unavailable")
    if _personal_row_security(driver) != "off":
        raise IntegrityFailure("sequence readiness row_security drifted during readback")
    if _owner_capture_transaction_identity(connection, driver) != initial_transaction:
        raise IntegrityFailure("personal target transaction changed during sequence readiness")
    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != initial_identity:
        raise IntegrityFailure("personal target identity changed during sequence readiness")

    revision = cast(Literal["0025_learning_review", "0026_scheduler"], expected_revision)
    coverage = PersonalSequenceReadinessCoverage(
        scope="CLOSED_TARGET_SEQUENCE_ALLOCATION_READINESS",
        definition_and_bounds="EXACT_NEXT_VALUE_WITHIN_MIN_MAX",
        owned_column_headroom="STRICT_NEXT_GT_TABLE_MAX_OR_LT_MIN",
        maintenance_event_seq_headroom="EXACT_NEXT_GT_TAIL_SEQ",
        nextval_executed=False,
        p3="NOT_RUN",
    )
    draft = PersonalSequenceReadinessReceipt.model_construct(
        readiness_version=PERSONAL_SEQUENCE_READINESS_VERSION,
        schema_revision=revision,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=final_identity["database_oid"],
        target_cluster_system_identifier=final_identity["system_identifier"],
        sequence_count=len(entries),
        sequences=tuple(entries),
        maintenance_events_tail_seq=expected_maintenance_tail_seq,
        maintenance_events_next_seq=maintenance_next,
        coverage=coverage,
        readiness_sha256="0" * 64,
    )
    return PersonalSequenceReadinessReceipt(
        readiness_version=PERSONAL_SEQUENCE_READINESS_VERSION,
        schema_revision=revision,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=final_identity["database_oid"],
        target_cluster_system_identifier=final_identity["system_identifier"],
        sequence_count=len(entries),
        sequences=tuple(entries),
        maintenance_events_tail_seq=expected_maintenance_tail_seq,
        maintenance_events_next_seq=maintenance_next,
        coverage=coverage,
        readiness_sha256=document_digest(draft, exclude="readiness_sha256"),
    )


def _verify_closed_personal_sequence_allocation_readiness_target(
    operator_engine: Engine,
    files: MaintenanceFiles,
    lock_digest: str,
    expected: GateSnapshot,
    target_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    expected_revision: str,
    expected_target_role: str,
    expected_maintenance_tail_seq: int,
) -> PersonalSequenceReadinessReceipt:
    """Read sequence readiness only inside a restored target's CLOSED boundary."""
    if not isinstance(expected, GateSnapshot) or expected.state != "CLOSED":
        raise ContractError("sequence readiness requires an admitted CLOSED snapshot")
    if not callable(target_reader):
        raise ContractError("a target reader context manager is required")
    _validate_personal_roles_sequence_target_inputs(
        target_resource=expected.resource,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected.resource.database.oid,
    )
    if expected_revision not in LEARNING_CLOSURE_REVISIONS:
        raise ContractError("a supported 0025/0026 revision is required")
    if (
        isinstance(expected_maintenance_tail_seq, bool)
        or not isinstance(expected_maintenance_tail_seq, int)
        or expected_maintenance_tail_seq <= 0
    ):
        raise ContractError("a positive maintenance event tail sequence is required")
    with hold_closed_collection_snapshot(operator_engine, files, lock_digest, expected):
        with target_reader() as connection:
            readiness = _verify_personal_sequence_allocation_readiness_on_target(
                connection,
                target_resource=expected.resource,
                expected_revision=expected_revision,
                expected_target_role=expected_target_role,
                expected_target_database_oid=expected.resource.database.oid,
                expected_maintenance_tail_seq=expected_maintenance_tail_seq,
            )
        if not connection.closed:
            raise IntegrityFailure("sequence readiness connection stayed open after reader exit")
    return readiness


_REBIND_SQL_ROLE_CHANGE = re.compile(r"\b(?:CREATE|ALTER|DROP)\s+ROLE\b|\bSET\s+ROLE\b", re.I)
_REBIND_SQL_DEFAULT_PRIVS = re.compile(r"\bALTER\s+DEFAULT\s+PRIVILEGES\b", re.I)
_REBIND_SQL_GRANT = re.compile(r"(?:^|;)\s*GRANT\s+[^;]*;", re.I | re.MULTILINE)
_REBIND_SQL_GRANT_PUBLIC = re.compile(r"\bGRANT\b[^;]*\bTO\s+PUBLIC\b", re.I | re.DOTALL)
_REBIND_SQL_HISTORY_MUTATION = re.compile(
    r"\b(?:UPDATE|DELETE\s+FROM)\s+platform\.maintenance_events\b"
    r"|\bDELETE\s+FROM\s+platform\.maintenance_gate\b|\bTRUNCATE\b",
    re.I,
)
_REBIND_SQL_GATE_ALTER = re.compile(r"\bALTER\s+TABLE\s+platform\.maintenance_gate\b", re.I)
_REBIND_SQL_CREATE_RESOURCE = re.compile(r"\bCREATE\s+(?:TABLE|DATABASE)\b", re.I)
_REBIND_SQL_DISABLE_TRIGGER = re.compile(
    r"\bDISABLE\s+TRIGGER\b|\bsession_replication_role\b", re.I
)
_REBIND_SQL_DROP_OBJECT = re.compile(r"\bDROP\s+(?:TRIGGER|TABLE|SCHEMA|DATABASE|FUNCTION)\b", re.I)
_REBIND_SQL_LEGACY_EDGE = re.compile(r"\(\s*'CLOSED'\s*,\s*'OPEN'\s*\)", re.I)
_REBIND_SQL_KNOWN_GRANTS = frozenset(
    {
        (
            "GRANT EXECUTE ON FUNCTION platform.session_begin_v2"
            "(jsonb, bigint, text, uuid, jsonb) TO t18p_session"
        ),
        "GRANT EXECUTE ON FUNCTION platform.maintenance_cluster_identity_v2() TO t18p_gate_owner",
    }
)


def _strip_sql_line_comments(sql: str) -> str:
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _qualify_rebind_sql_asset(expected_sha256: str) -> tuple[str, str]:
    """Read, digest-pin, and statically qualify maintenance_rebind_v2.sql."""
    if (
        not isinstance(expected_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None
    ):
        raise ContractError("expected rebind SQL digest is invalid")
    path = Path(__file__).with_name("maintenance_rebind_v2.sql")
    if path.is_symlink() or path.is_junction():
        raise ContractError("maintenance_rebind_v2.sql must not be a link")
    ensure_no_symlink(path, "maintenance_rebind_v2.sql")
    if not is_regular_file(path):
        raise ContractError("maintenance_rebind_v2.sql must be a regular file")
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_DOCUMENT_BYTES + 1)
    except OSError as exc:
        raise IntegrityFailure("maintenance_rebind_v2.sql cannot be read") from exc
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ContractError("maintenance_rebind_v2.sql exceeds size limit")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise IntegrityFailure("maintenance_rebind_v2.sql digest does not match the trusted pin")
    try:
        sql = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContractError("maintenance_rebind_v2.sql is not valid UTF-8") from exc
    uncommented = _strip_sql_line_comments(sql)
    if _REBIND_SQL_ROLE_CHANGE.search(uncommented):
        raise ContractError("rebind SQL cannot create, alter, drop, or assume roles")
    if _REBIND_SQL_DEFAULT_PRIVS.search(uncommented):
        raise ContractError("rebind SQL cannot alter default privileges")
    if _REBIND_SQL_GRANT_PUBLIC.search(uncommented):
        raise ContractError("rebind SQL cannot grant privileges to PUBLIC")
    for statement in _REBIND_SQL_GRANT.findall(uncommented):
        normalized = " ".join(statement.lstrip(";").split()).rstrip(";")
        if normalized not in _REBIND_SQL_KNOWN_GRANTS:
            raise ContractError("rebind SQL contains an unexpected GRANT statement")
    if _REBIND_SQL_HISTORY_MUTATION.search(uncommented):
        raise ContractError("rebind SQL cannot mutate maintenance history or delete the gate")
    if _REBIND_SQL_GATE_ALTER.search(uncommented):
        raise ContractError("rebind SQL cannot alter platform.maintenance_gate")
    if _REBIND_SQL_CREATE_RESOURCE.search(uncommented):
        raise ContractError("rebind SQL cannot create tables or databases")
    if _REBIND_SQL_DISABLE_TRIGGER.search(uncommented):
        raise ContractError("rebind SQL cannot disable triggers or alter replication role")
    if _REBIND_SQL_DROP_OBJECT.search(uncommented):
        raise ContractError(
            "rebind SQL cannot drop triggers, tables, schemas, databases, or functions"
        )
    if _REBIND_SQL_LEGACY_EDGE.search(uncommented):
        raise ContractError("rebind SQL cannot reintroduce the historical CLOSED -> OPEN edge")
    for required in (
        "inet_server_port() IS DISTINCT FROM 63372",
        "cluster_doc->>'port' IS DISTINCT FROM '63372'",
        "CREATE UNIQUE INDEX maintenance_event_rebind",
        "'RESTORE_REBIND'",
        "CREATE FUNCTION platform.maintenance_rebind_target_v2(",
        "LANGUAGE plpgsql SECURITY INVOKER",
        "maintenance_release_v2.sql prerequisite is not installed",
    ):
        if required not in uncommented:
            raise ContractError(f"rebind SQL is missing required guard: {required}")
    rebind_body_start = uncommented.index("CREATE FUNCTION platform.maintenance_rebind_target_v2(")
    rebind_body_end = uncommented.index("$fn$;", rebind_body_start)
    if re.search(r"\bSECURITY\s+DEFINER\b", uncommented[rebind_body_start:rebind_body_end], re.I):
        raise ContractError("maintenance_rebind_target_v2 must remain SECURITY INVOKER")
    return sql, digest


def _validate_personal_generation_pairing_inputs(
    *,
    verification_receipt: PersonalTargetVerificationReceipt,
    restore_intent: PersonalTargetCreationIntent,
    source_resource: ResourceIdentity,
    target_resource: ResourceIdentity,
    restore_operation_id: str,
    expected_target_role: str,
    expected_target_database_oid: int,
    expected_rebind_sql_sha256: str,
    verified_principal: str,
) -> tuple[PersonalTargetVerificationReceipt, PersonalTargetCreationIntent, str]:
    if not isinstance(verification_receipt, PersonalTargetVerificationReceipt):
        raise ContractError("a verified PersonalTargetVerificationReceipt is required")
    try:
        validated_receipt = PersonalTargetVerificationReceipt.model_validate(
            verification_receipt.model_dump(mode="python")
        )
    except ValidationError as exc:
        raise IntegrityFailure("pre-pairing target verification receipt failed validation") from exc
    if not isinstance(restore_intent, PersonalTargetCreationIntent):
        raise ContractError("an explicit PersonalTargetCreationIntent is required")
    try:
        validated_intent = PersonalTargetCreationIntent.model_validate_json(
            restore_intent.model_dump_json()
        )
    except ValidationError as exc:
        raise IntegrityFailure("target restore intent failed validation") from exc
    if validated_intent.intent_sha256 != document_digest(validated_intent, exclude="intent_sha256"):
        raise IntegrityFailure("target restore intent self-digest mismatch")
    if not isinstance(source_resource, ResourceIdentity):
        raise ContractError("a pinned source resource identity is required")
    if not isinstance(target_resource, ResourceIdentity):
        raise ContractError("an admitted target resource identity is required")
    validate_personal_target_separation(source_resource, target_resource)
    _verify_personal_target_draft(validated_intent, target_resource)
    if (
        validated_intent.source_manifest_sha256 != validated_receipt.source_manifest_sha256
        or validated_intent.source.resource != source_resource
        or validated_intent.source.revision != validated_receipt.schema_revision
    ):
        raise IntegrityFailure(
            "target restore intent does not match the pinned source and verification receipt"
        )
    if (
        validated_receipt.source_resource_incarnation != source_resource.incarnation
        or validated_receipt.target_resource_incarnation != target_resource.incarnation
        or validated_receipt.target_database_oid != target_resource.database.oid
        or validated_receipt.target_cluster_system_identifier
        != target_resource.cluster.system_identifier
    ):
        raise IntegrityFailure(
            "pre-pairing verification receipt does not match the pinned source and target"
        )
    if (
        not isinstance(restore_operation_id, str)
        or UUID_TEXT.fullmatch(restore_operation_id) is None
    ):
        raise ContractError("a valid restore operation_id UUID is required")
    if not isinstance(expected_target_role, str) or not expected_target_role.strip():
        raise ContractError("a caller-designated target reader role is required")
    if expected_target_role in {target_resource.database.app_role, "t18p_session"}:
        raise ContractError("the target reader identity cannot be an application writer role")
    if (
        isinstance(expected_target_database_oid, bool)
        or not isinstance(expected_target_database_oid, int)
        or expected_target_database_oid <= 0
        or expected_target_database_oid != target_resource.database.oid
    ):
        raise ContractError("the target database oid must match the admitted resource")
    if (
        not isinstance(verified_principal, str)
        or re.fullmatch(r"S-1-([0-9]+-)+[0-9]+", verified_principal) is None
    ):
        raise ContractError("verified principal must be a Windows SID")
    _, rebind_sql_digest = _qualify_rebind_sql_asset(expected_rebind_sql_sha256)
    return validated_receipt, validated_intent, rebind_sql_digest


def _verify_paired_personal_target_generation(
    connection: Connection,
    *,
    verification_receipt: PersonalTargetVerificationReceipt,
    restore_intent: PersonalTargetCreationIntent,
    source_resource: ResourceIdentity,
    target_resource: ResourceIdentity,
    restore_operation_id: str,
    expected_target_role: str,
    expected_target_database_oid: int,
    expected_rebind_sql_sha256: str,
    verified_principal: str,
) -> PersonalGenerationPairingReceipt:
    """Verify a paired restored target's new CLOSED generation and retained prefix.

    Runs read-only inside one caller-supplied REPEATABLE READ, READ ONLY target
    transaction. Proves via production ``_read_history`` that the full cross-
    generation hash chain is intact, the retained source history prefix matches
    the pre-pairing verification receipt, exactly one controlled RESTORE_REBIND
    event binds the new target incarnation to CLOSED / epoch 0 / session NONE,
    and no gate/history tampering occurred.
    """
    validated_receipt, validated_intent, rebind_sql_digest = (
        _validate_personal_generation_pairing_inputs(
            verification_receipt=verification_receipt,
            restore_intent=restore_intent,
            source_resource=source_resource,
            target_resource=target_resource,
            restore_operation_id=restore_operation_id,
            expected_target_role=expected_target_role,
            expected_target_database_oid=expected_target_database_oid,
            expected_rebind_sql_sha256=expected_rebind_sql_sha256,
            verified_principal=verified_principal,
        )
    )

    driver = _owner_mode_driver(connection)
    if isinstance(driver, psycopg.Connection) and (
        driver.autocommit or driver.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS
    ):
        raise IntegrityFailure("paired target verification requires an active explicit transaction")
    read_only, isolation = _personal_target_transaction(driver)
    if read_only != "on" or isolation != "repeatable read":
        raise ContractError("a repeatable-read read-only target transaction is required")
    initial_transaction = _owner_capture_transaction_identity(connection, driver)
    initial_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )

    connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    try:
        gate, events = _read_history(connection, target_resource)
    except ValueError as exc:
        raise IntegrityFailure(f"paired target maintenance history failed: {exc}") from exc

    if (
        gate.gate_contract != GATE_CONTRACT
        or gate.state != "CLOSED"
        or gate.epoch != 0
        or gate.resource != target_resource
        or gate.operation_id != restore_operation_id
        or gate.from_release_hash is not None
        or gate.to_release_hash is not None
        or gate.last_verified_hash != validated_receipt.verification_sha256
        or gate.runtime_session.state != "NONE"
    ):
        raise IntegrityFailure("paired target gate does not match expected CLOSED epoch 0 state")

    source_history = validated_receipt.maintenance_history
    if source_history.appended_event_count != 0:
        raise IntegrityFailure("pre-pairing verification receipt must have zero appended events")
    expected_prefix_count = source_history.source_event_count
    if len(events) != expected_prefix_count + 1:
        raise IntegrityFailure(
            "paired target history must contain exactly the retained prefix plus one RESTORE_REBIND"
        )
    prefix = events[:expected_prefix_count]
    if any(event["resource_key"] != source_resource.incarnation for event in prefix):
        raise IntegrityFailure("retained source history prefix contains a non-source incarnation")
    if (
        prefix[0]["event_seq"] != source_history.original_first_event_seq
        or prefix[-1]["event_seq"] != source_history.original_last_event_seq
        or prefix[-1]["event_hash"] != source_history.original_tail_event_hash
    ):
        raise IntegrityFailure("retained source history prefix does not match pre-pairing receipt")

    rebind = events[-1]
    if (
        rebind["event_kind"] != "RESTORE_REBIND"
        or rebind["result"] != "APPLIED"
        or rebind["resource_key"] != target_resource.incarnation
        or rebind["prev_event_hash"] != source_history.original_tail_event_hash
        or rebind["event_seq"] <= source_history.original_last_event_seq
        or rebind["from_state"] != "CLOSED"
        or rebind["to_state"] != "CLOSED"
        or rebind["expected_epoch"] != 0
        or rebind["actual_epoch"] != 0
        or rebind["operation_key"] != restore_operation_id
        or rebind.get("release_hash") is not None
        or rebind.get("authorization_id") is not None
        or rebind.get("evidence_sha256") != validated_receipt.verification_sha256
        or rebind.get("log_sha256") != validated_intent.intent_sha256
        or rebind.get("actor") != verified_principal
    ):
        raise IntegrityFailure("RESTORE_REBIND boundary event does not match pinned pairing inputs")

    if _owner_capture_transaction_identity(connection, driver) != initial_transaction:
        raise IntegrityFailure("paired target transaction changed during verification")
    final_identity = _personal_target_identity(
        driver,
        expected=target_resource,
        expected_role=expected_target_role,
        expected_database_oid=expected_target_database_oid,
    )
    if final_identity != initial_identity:
        raise IntegrityFailure("paired target identity changed during verification")

    coverage = PersonalGenerationPairingCoverage(
        scope="CONTROLLED_TARGET_GENERATION_PAIRING",
        prior_history_preserved="IMMUTABLE_PREFIX_AND_CONTINUOUS_HASH_CHAIN",
        new_generation_gate="CLOSED_EPOCH_ZERO_SESSION_NONE",
        appended_state_machine="VERIFIED_RESTORE_REBIND_BOUNDARY",
        target_verification_bound=True,
        restore_intent_bound=True,
        next_allocation="NOT_VERIFIED_NO_NEXTVAL",
        release_or_open="NOT_AUTHORIZED",
        p3="NOT_RUN",
    )
    draft = PersonalGenerationPairingReceipt.model_construct(
        pairing_version=PERSONAL_GENERATION_PAIRING_VERSION,
        schema_revision=validated_receipt.schema_revision,
        restore_operation_id=restore_operation_id,
        source_resource_incarnation=source_resource.incarnation,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=final_identity["database_oid"],
        target_cluster_system_identifier=final_identity["system_identifier"],
        source_manifest_sha256=validated_receipt.source_manifest_sha256,
        verification_receipt_sha256=validated_receipt.verification_sha256,
        restore_intent_sha256=validated_intent.intent_sha256,
        source_event_count=source_history.source_event_count,
        source_tail_event_seq=source_history.original_last_event_seq,
        source_tail_event_hash=source_history.original_tail_event_hash,
        rebind_event_seq=rebind["event_seq"],
        rebind_event_hash=str(rebind["event_hash"]),
        target_gate_state="CLOSED",
        target_gate_epoch=0,
        target_runtime_session_state="NONE",
        rebind_sql_sha256=rebind_sql_digest,
        verified_principal=verified_principal,
        coverage=coverage,
        pairing_sha256="0" * 64,
    )
    return PersonalGenerationPairingReceipt(
        pairing_version=PERSONAL_GENERATION_PAIRING_VERSION,
        schema_revision=validated_receipt.schema_revision,
        restore_operation_id=restore_operation_id,
        source_resource_incarnation=source_resource.incarnation,
        target_resource_incarnation=target_resource.incarnation,
        target_database_oid=final_identity["database_oid"],
        target_cluster_system_identifier=final_identity["system_identifier"],
        source_manifest_sha256=validated_receipt.source_manifest_sha256,
        verification_receipt_sha256=validated_receipt.verification_sha256,
        restore_intent_sha256=validated_intent.intent_sha256,
        source_event_count=source_history.source_event_count,
        source_tail_event_seq=source_history.original_last_event_seq,
        source_tail_event_hash=source_history.original_tail_event_hash,
        rebind_event_seq=rebind["event_seq"],
        rebind_event_hash=str(rebind["event_hash"]),
        target_gate_state="CLOSED",
        target_gate_epoch=0,
        target_runtime_session_state="NONE",
        rebind_sql_sha256=rebind_sql_digest,
        verified_principal=verified_principal,
        coverage=coverage,
        pairing_sha256=document_digest(draft, exclude="pairing_sha256"),
    )


def _verify_closed_paired_personal_target_generation(
    operator_engine: Engine,
    files: MaintenanceFiles,
    lock_digest: str,
    expected: GateSnapshot,
    target_reader: Callable[[], AbstractContextManager[Connection]],
    *,
    verification_receipt: PersonalTargetVerificationReceipt,
    restore_intent: PersonalTargetCreationIntent,
    source_resource: ResourceIdentity,
    restore_operation_id: str,
    expected_target_role: str,
    expected_rebind_sql_sha256: str,
    verified_principal: str,
) -> PersonalGenerationPairingReceipt:
    """Verify a paired restored target inside its new CLOSED epoch 0 boundary."""
    if (
        not isinstance(expected, GateSnapshot)
        or expected.state != "CLOSED"
        or expected.epoch != 0
        or expected.runtime_session.state != "NONE"
    ):
        raise ContractError(
            "paired target verification requires an admitted CLOSED epoch 0 NONE snapshot"
        )
    if not callable(target_reader):
        raise ContractError("a target reader context manager is required")
    validated_receipt, _, _ = _validate_personal_generation_pairing_inputs(
        verification_receipt=verification_receipt,
        restore_intent=restore_intent,
        source_resource=source_resource,
        target_resource=expected.resource,
        restore_operation_id=restore_operation_id,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected.resource.database.oid,
        expected_rebind_sql_sha256=expected_rebind_sql_sha256,
        verified_principal=verified_principal,
    )
    if (
        expected.operation_id != restore_operation_id
        or expected.from_release_hash is not None
        or expected.to_release_hash is not None
        or expected.last_verified_hash != validated_receipt.verification_sha256
    ):
        raise ContractError(
            "expected paired target gate does not match the pinned operation or verification"
        )
    with hold_closed_collection_snapshot(operator_engine, files, lock_digest, expected):
        with target_reader() as connection:
            receipt = _verify_paired_personal_target_generation(
                connection,
                verification_receipt=verification_receipt,
                restore_intent=restore_intent,
                source_resource=source_resource,
                target_resource=expected.resource,
                restore_operation_id=restore_operation_id,
                expected_target_role=expected_target_role,
                expected_target_database_oid=expected.resource.database.oid,
                expected_rebind_sql_sha256=expected_rebind_sql_sha256,
                verified_principal=verified_principal,
            )
        if not connection.closed:
            raise IntegrityFailure(
                "paired target verification connection stayed open after reader exit"
            )
    return receipt


def _verify_set_members(set_path: Path, manifest: Any) -> None:
    for name, expected in manifest.artifacts.items():
        path = set_path / name
        if path.is_symlink() or not path.is_file():
            raise IntegrityFailure("RecoverySet artifact is missing")
        if file_sha256(path) != expected:
            raise IntegrityFailure("RecoverySet artifact digest mismatch")
    database = set_path / manifest.database.file
    if database.is_symlink() or not database.is_file():
        raise IntegrityFailure("RecoverySet dump is missing")
    if file_sha256(database) != manifest.database.sha256:
        raise IntegrityFailure("RecoverySet dump digest mismatch")
    if database.stat().st_size != manifest.database.size:
        raise IntegrityFailure("RecoverySet dump size mismatch")
    cas_objects, total = _cas_inventory(set_path / "cas")
    if cas_objects != manifest.cas.objects or total != manifest.cas.total_bytes:
        raise IntegrityFailure("RecoverySet CAS inventory mismatch")
    if _cas_inventory_digest(cas_objects) != manifest.cas.inventory_sha256:
        raise IntegrityFailure("RecoverySet CAS digest mismatch")


def backup(
    run_dir_value: str | Path,
    set_id: str,
    *,
    fault: str | None = None,
    exit_fn: Callable[[int], Any] = os._exit,
    environ: Mapping[str, str] | None = None,
    runtime_budget: int = AUTHORIZED_RUNTIME_STOP_BYTES,
    round_budget: int = MAX_ROUND_BYTES,
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    operation_id = str(uuid4())
    try:
        code_sha = git_head()
    except Exception:
        code_sha = "0" * 40
    try:
        if runtime_budget > AUTHORIZED_RUNTIME_STOP_BYTES or round_budget > MAX_ROUND_BYTES:
            raise ContractError("budget cannot exceed the authorized hard limit")
        return _backup_impl(
            run_dir,
            set_id,
            operation_id=operation_id,
            fault=fault,
            exit_fn=exit_fn,
            environ=environ,
            runtime_budget=runtime_budget,
            round_budget=round_budget,
        )
    except RecoveryError as exc:
        exc.operation_id = operation_id
        _record_rejection(
            run_dir,
            operation_id,
            "BACKUP",
            exc,
            code_sha=code_sha,
            set_id=set_id,
        )
        raise
    except Exception as exc:
        _record_rejection(
            run_dir,
            operation_id,
            "BACKUP",
            exc,
            code_sha=code_sha,
            set_id=set_id,
        )
        raise


def _backup_impl(
    run_dir: Path,
    set_id: str,
    *,
    operation_id: str,
    fault: str | None,
    exit_fn: Callable[[int], Any],
    environ: Mapping[str, str] | None,
    runtime_budget: int,
    round_budget: int,
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    owner = source_dir(run_dir)
    source_port, _ = fixed_ports_for_platform()
    source = _owner_target(
        run_dir,
        owner=owner,
        fixed_port=source_port,
    )
    receipt = _verify_creation(source, run_dir, owner_kind="source", case_id=None)
    code_sha = git_head()
    set_path = set_dir(run_dir, set_id)
    if set_path.exists() or set_path.is_symlink():
        raise ContractError("RecoverySet path must be new")
    set_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    set_path.mkdir(mode=0o700)
    usage = directory_usage(root)
    if usage > runtime_budget:
        raise ContractError("runtime budget exceeded")
    cas_source = cas_root(source.storage_root)
    isolation: dict[str, Any] | None = None
    stages: list[StageRecord] = []
    passwords: tuple[str, ...] = (source.spec.password, source.admin.password)
    try:
        with _connect(source.admin) as admin:
            identity_stage = _stage_log(
                run_dir,
                operation_id,
                "IDENTITY",
                lambda: _identity_stage(source, code_sha, round_budget),
                passwords=passwords,
            )
            stages.append(identity_stage.record)
            _verify_creation_on(admin, source, receipt)
            stop_stage = _stage_log(
                run_dir,
                operation_id,
                "STOP_WRITE",
                lambda: _stop_write(admin),
                passwords=passwords,
            )
            stages.append(stop_stage.record)
            isolation_stage = _stage_log(
                run_dir,
                operation_id,
                "CAS_ISOLATION",
                lambda: isolate_cas(cas_source),
                passwords=passwords,
            )
            isolation = isolation_stage.summary
            stages.append(isolation_stage.record)
            objects, total = _cas_inventory(cas_source)
            db_size = int(identity_stage.summary["database_bytes"])
            check_round_budget(db_size, budget=round_budget)
            check_round_budget(total, budget=round_budget)
            if (
                usage + db_size * BACKUP_GROWTH_FACTOR + total * 2 + BACKUP_FIXED_OVERHEAD
                > runtime_budget
            ):
                raise ContractError("runtime budget cannot reserve the backup")
            _verify_creation_on(admin, source, receipt)
            with _connect(source.admin_db) as app_admin:
                _verify_creation_on(app_admin, source, receipt)
                backup_password = _create_read_role(admin, app_admin, BACKUP_ROLE)
            _write_control(
                run_dir,
                f"backup-role-{operation_id}.json",
                {
                    "role": BACKUP_ROLE,
                    "password": backup_password,
                    "host": source.spec.host,
                    "port": source.spec.port,
                    "database": source.spec.database,
                },
            )
        backup_spec = ConnectionSpec(
            host=source.spec.host,
            port=source.spec.port,
            user=BACKUP_ROLE,
            password=backup_password,
            database=EXPECTED_DATABASE,
        )
        passwords = (backup_password, source.admin.password, source.spec.password)
        with _connect(backup_spec, autocommit=False) as read_connection:
            read_connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            schema = schema_inventory(read_connection)
            content = content_inventory(read_connection)
            sequences = sequence_inventory(read_connection)
            permissions = permission_inventory(read_connection)
        schema_path = set_path / "schema.json"
        content_path = set_path / "content.json"
        sequences_path = set_path / "sequences.json"
        permissions_path = set_path / "permissions.json"
        write_json_new(schema_path, schema)
        write_json_new(content_path, content)
        write_json_new(sequences_path, sequences)
        write_json_new(permissions_path, permissions)
        binary = pg_bin(values)
        dump_temporary = set_path / "db.dump.tmp"
        dump_stage = _stage_log(
            run_dir,
            operation_id,
            "DB_DUMP",
            lambda: _dump_stage(
                binary,
                source,
                backup_password,
                dump_temporary,
                set_path,
                evidence_dir(run_dir, operation_id) / "pg_dump.log",
                fault=fault,
                run_dir=run_dir,
                operation_id=operation_id,
                exit_fn=exit_fn,
                round_budget=round_budget,
            ),
            passwords=passwords,
        )
        stages.append(dump_stage.record)
        _fault(fault, "AFTER_DUMP", run_dir, operation_id, dump_stage.summary, exit_fn)
        dump_size = int(dump_stage.summary["size"])
        if usage + dump_size + total * 2 + BACKUP_FIXED_OVERHEAD > runtime_budget:
            raise ContractError("runtime budget exceeded after dump")
        if directory_usage(root) + total * 2 + BACKUP_FIXED_OVERHEAD > runtime_budget:
            raise ContractError("runtime budget cannot reserve CAS copy")
        cas_stage = _stage_log(
            run_dir,
            operation_id,
            "CAS_COPY",
            lambda: _cas_copy_stage(
                cas_source,
                set_path / "cas",
                objects,
                fault=fault,
                run_dir=run_dir,
                operation_id=operation_id,
                exit_fn=exit_fn,
            ),
            passwords=passwords,
        )
        stages.append(cas_stage.record)
        _fault(fault, "AFTER_CAS_COPY", run_dir, operation_id, cas_stage.summary, exit_fn)
        closure_path = set_path / "closure.json"
        rebuild_path = set_path / "owner-rebuild.json"

        def _closure_action() -> dict[str, Any]:
            with _connect(backup_spec) as closure_connection:
                closure = reference_closure(
                    closure_connection,
                    {item.key: item for item in objects},
                    set_path / "cas",
                )
            rebuild = owner_rebuild(backup_spec)
            owner_history = validate_owner_history(source.admin_db, cas_source)
            write_json_new(closure_path, closure)
            write_json_new(rebuild_path, {"states": rebuild})
            return {
                "references": closure["referenced_count"],
                "unreferenced": closure["unreferenced_count"],
                "owner_states": len(rebuild),
                "owner_history": owner_history,
                "schema_sha256": canonical_digest(schema),
            }

        closure_stage = _stage_log(
            run_dir,
            operation_id,
            "CLOSURE",
            _closure_action,
            passwords=passwords,
        )
        stages.append(closure_stage.record)
        closure = read_json_document(closure_path)
        rebuild = read_json_document(rebuild_path)["states"]
        stability_stage = _stage_log(
            run_dir,
            operation_id,
            "STABILITY",
            lambda: _stability_stage(
                backup_spec,
                cas_source,
                content,
                objects,
                schema,
                sequences,
                permissions,
            ),
            passwords=passwords,
        )
        stages.append(stability_stage.record)
        dump_path = set_path / "db.dump"
        artifacts = {
            "schema.json": file_sha256(schema_path),
            "content.json": file_sha256(content_path),
            "sequences.json": file_sha256(sequences_path),
            "permissions.json": file_sha256(permissions_path),
            "closure.json": file_sha256(closure_path),
            "owner-rebuild.json": file_sha256(rebuild_path),
        }
        with _connect(source.admin_db) as identity_connection:
            identity = _identity_document(
                identity_connection,
                source,
                expected_user=ADMIN_ROLE,
                code_sha=code_sha,
                revision=_revision(identity_connection),
            )
        manifest = _manifest(
            set_id=set_id,
            run_dir=run_dir,
            operation_id=operation_id,
            code_sha=code_sha,
            identity=identity,
            dump_path=dump_path,
            cas_objects=objects,
            cas_total=total,
            artifacts=artifacts,
            schema=schema,
            content=content,
            sequences=sequences,
            permissions=permissions,
            closure=closure,
            rebuild=rebuild,
            stages=stages,
        )
        manifest_path = set_path / "manifest.json"
        write_json_new(manifest_path, manifest)
        if directory_usage(root) + 8 * 1024 * 1024 > runtime_budget:
            raise ContractError("runtime budget exceeded before publication")
        publish_stage = _stage_log(
            run_dir,
            operation_id,
            "PUBLISH",
            lambda: _publish_check(set_path, manifest),
            passwords=passwords,
        )
        _fault(
            fault,
            "BEFORE_COMPLETION",
            run_dir,
            operation_id,
            {
                "set_id": set_id,
                "manifest_sha256": manifest.manifest_sha256,
            },
            exit_fn,
        )
        _write_completion(set_path, manifest, operation_id, publish_stage.record)
        return {
            "ok": True,
            "operation": "BACKUP",
            "set_id": set_id,
            "operation_id": operation_id,
            "manifest_sha256": manifest.manifest_sha256,
            "publish_stage": publish_stage.record.model_dump(mode="json"),
        }
    finally:
        if isolation is not None:
            try:
                restore_cas_isolation(cas_source, isolation)
            except Exception:
                pass


def _identity_stage(source: SourceTarget, code_sha: str, round_budget: int) -> dict[str, Any]:
    with _connect(source.admin_db) as connection:
        identity = _identity_document(
            connection,
            source,
            expected_user=ADMIN_ROLE,
            code_sha=code_sha,
            revision=_revision(connection),
        )
        size = int(connection.execute("SELECT pg_database_size(current_database())").fetchone()[0])
    if identity.revision != SCHEMA_REVISION:
        raise EnvironmentError("source is not at the frozen schema head")
    check_round_budget(size, budget=round_budget)
    return {**identity.model_dump(mode="json"), "database_bytes": size}


def _dump_stage(
    binary: Path,
    source: SourceTarget,
    backup_password: str,
    temporary: Path,
    set_path: Path,
    log_path: Path,
    *,
    fault: str | None,
    run_dir: Path,
    operation_id: str,
    exit_fn: Callable[[int], Any],
    round_budget: int,
) -> dict[str, Any]:
    executable = "pg_dump.exe" if os.name == "nt" else "pg_dump"
    final = set_path / "db.dump"
    args = [
        str(binary / executable),
        "--format=custom",
        "--file",
        str(temporary),
        "--no-password",
        "--host",
        source.spec.host,
        "--port",
        str(source.spec.port),
        "--username",
        BACKUP_ROLE,
        "--dbname",
        source.spec.database,
    ]
    if fault == "DURING_DUMP":
        with _connect(source.admin_db, autocommit=True) as progress_connection:
            progress_connection.execute("SET statement_timeout = '2s'")
            _prepare_progress_probe(progress_connection, "t18a-pg-dump")
            code = _run_tool_in_progress(
                args,
                environment=os.environ,
                log_path=log_path,
                passwords=(backup_password,),
                read_only=True,
                application_name="t18a-pg-dump",
                fault=fault,
                boundary="DURING_DUMP",
                run_dir=run_dir,
                operation_id=operation_id,
                exit_fn=exit_fn,
                sync_label="lock_wait",
                progress=lambda: _progress_probe(progress_connection),
            )
    else:
        code = _run_tool(
            args,
            environment=os.environ,
            log_path=log_path,
            passwords=(backup_password,),
            read_only=True,
            application_name="t18a-pg-dump",
        )
    if code != 0 or not temporary.is_file():
        raise ToolFailure("pg_dump failed")
    descriptor = os.open(temporary, os.O_RDWR)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    digest = file_sha256(temporary)
    size = temporary.stat().st_size
    os.replace(temporary, final)
    return {"file": final.name, "sha256": digest, "size": size, "returncode": code}


def _cas_copy_stage(
    source_root: Path,
    destination: Path,
    objects: Sequence[CASObject],
    *,
    fault: str | None = None,
    run_dir: Path | None = None,
    operation_id: str | None = None,
    exit_fn: Callable[[int], Any] | None = None,
) -> dict[str, Any]:
    inventory = _copy_cas(
        source_root,
        destination,
        objects,
        fault=fault,
        run_dir=run_dir,
        operation_id=operation_id,
        exit_fn=exit_fn,
    )
    return {
        "object_count": len(objects),
        "total_bytes": sum(item.size for item in objects),
        "inventory_sha256": inventory,
    }


def _stability_stage(
    spec: ConnectionSpec,
    cas_source: Path,
    content: Mapping[str, Any],
    objects: Sequence[CASObject],
    schema: Mapping[str, Any],
    sequences: Mapping[str, Any],
    permissions: Mapping[str, Any],
) -> dict[str, Any]:
    current_objects, total = _cas_inventory(cas_source)
    if current_objects != list(objects):
        raise IntegrityFailure("source CAS changed during backup")
    with _connect(spec, autocommit=False) as connection:
        connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if schema_inventory(connection) != schema:
            raise IntegrityFailure("source schema changed during backup")
        if content_inventory(connection) != content:
            raise IntegrityFailure("source content changed during backup")
        if sequence_inventory(connection) != sequences:
            raise IntegrityFailure("source sequence state changed during backup")
        if permission_inventory(connection) != permissions:
            raise IntegrityFailure("source permissions changed during backup")
    return {"cas_objects": len(current_objects), "cas_bytes": total, "stable": True}


def _manifest(
    *,
    set_id: str,
    run_dir: Path,
    operation_id: str,
    code_sha: str,
    identity: SourceIdentity,
    dump_path: Path,
    cas_objects: Sequence[CASObject],
    cas_total: int,
    artifacts: Mapping[str, str],
    schema: Mapping[str, Any],
    content: Mapping[str, Any],
    sequences: Mapping[str, Any],
    permissions: Mapping[str, Any],
    closure: Mapping[str, Any],
    rebuild: Sequence[Mapping[str, Any]],
    stages: Sequence[StageRecord],
) -> Any:
    from trading_system.platform.recovery_contracts import RecoveryManifest

    manifest = RecoveryManifest(
        recovery_set_version=RECOVERY_SET_VERSION,
        set_id=set_id,
        run_id=run_dir.name,
        operation_id=operation_id,
        created_at=_now(),
        code_sha=code_sha,
        source=identity,
        database=DatabaseArtifact(
            file=dump_path.name,
            format="custom",
            sha256=file_sha256(dump_path),
            size=dump_path.stat().st_size,
        ),
        cas=CASInventory(
            object_count=len(cas_objects),
            total_bytes=cas_total,
            inventory_sha256=_cas_inventory_digest(cas_objects),
            objects=list(cas_objects),
        ),
        artifacts=dict(artifacts),
        schema_sha256=canonical_digest(schema),
        content_sha256=canonical_digest(content),
        sequences_sha256=canonical_digest(sequences),
        permissions_sha256=canonical_digest(permissions),
        closure_sha256=str(closure["closure_sha256"]),
        owner_rebuild_sha256=canonical_digest(list(rebuild)),
        reference_count=int(closure["referenced_count"]),
        table_count=len(content),
        stages=list(stages),
        manifest_sha256="0" * 64,
    )
    digest = document_digest(manifest, exclude="manifest_sha256")
    return manifest.model_copy(update={"manifest_sha256": digest})


def _publish_check(set_path: Path, manifest: Any) -> dict[str, Any]:
    _verify_set_members(set_path, manifest)
    return {
        "set_id": manifest.set_id,
        "manifest_sha256": manifest.manifest_sha256,
        "completed": True,
    }


def _write_completion(
    set_path: Path,
    manifest: Any,
    operation_id: str,
    publish_stage: StageRecord,
) -> None:
    from trading_system.platform.recovery_contracts import CompletionMarker

    marker = CompletionMarker(
        recovery_set_version=RECOVERY_SET_VERSION,
        set_id=manifest.set_id,
        operation_id=operation_id,
        manifest_sha256=manifest.manifest_sha256,
        completed_at=_now(),
        publish_stage=publish_stage,
    )
    write_json_new(set_path / "completion.json", marker)


def _record_rejection(
    run_dir: Path,
    operation_id: str,
    operation: str,
    exc: BaseException,
    *,
    code_sha: str,
    set_id: str | None = None,
    case_id: str | None = None,
    stage: str | None = None,
) -> None:
    try:
        directory = evidence_dir(run_dir, operation_id)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        record = getattr(exc, "stage_record", None)
        if not isinstance(record, StageRecord):
            started = _now()
            ended = _now()
            category = getattr(exc, "category", type(exc).__name__)
            log_path = directory / "REJECTION.log"
            _write_log(
                log_path,
                [
                    {"stage": "REJECTION", "event": "START", "at": _iso(started)},
                    {
                        "stage": "REJECTION",
                        "event": "END",
                        "at": _iso(ended),
                        "exit_code": 1,
                        "error_category": category,
                        "summary": {"failure": category},
                    },
                ],
            )
            record = StageRecord(
                name="REJECTION",
                started_at=started,
                ended_at=ended,
                exit_code=1,
                error_category=category,
                evidence_sha256=file_sha256(log_path),
                summary={"failure": category},
            )
        if stage is None:
            stage = record.name
        write_json_new(
            directory / "rejection.json",
            {
                "rejection_version": "t18a.rejection@1",
                "operation": operation,
                "operation_id": operation_id,
                "run_id": run_dir.name,
                "set_id": set_id,
                "case_id": case_id,
                "stage": stage,
                "stage_started_at": record.started_at.isoformat(),
                "stage_ended_at": record.ended_at.isoformat(),
                "stage_exit_code": record.exit_code,
                "stage_error_category": record.error_category,
                "stage_evidence_sha256": record.evidence_sha256,
                "log_reference": f"{record.name}.log",
                "code_sha": code_sha,
                "at": _iso(_now()),
                "category": getattr(exc, "category", type(exc).__name__),
                "error_type": type(exc).__name__,
            },
        )
    except Exception:
        # A safe evidence location may be unavailable; never mask the original failure.
        pass


def restore(
    run_dir_value: str | Path,
    set_id: str,
    case_id: str,
    *,
    fault: str | None = None,
    exit_fn: Callable[[int], Any] = os._exit,
    environ: Mapping[str, str] | None = None,
    runtime_budget: int = AUTHORIZED_RUNTIME_STOP_BYTES,
    round_budget: int = MAX_ROUND_BYTES,
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    operation_id = str(uuid4())
    try:
        code_sha = git_head()
    except Exception:
        code_sha = "0" * 40
    try:
        if runtime_budget > AUTHORIZED_RUNTIME_STOP_BYTES or round_budget > MAX_ROUND_BYTES:
            raise ContractError("budget cannot exceed the authorized hard limit")
        return _restore_impl(
            run_dir,
            set_id,
            case_id,
            operation_id=operation_id,
            fault=fault,
            exit_fn=exit_fn,
            environ=environ,
            runtime_budget=runtime_budget,
            round_budget=round_budget,
        )
    except RecoveryError as exc:
        exc.operation_id = operation_id
        _record_rejection(
            run_dir,
            operation_id,
            "RESTORE",
            exc,
            code_sha=code_sha,
            set_id=set_id,
            case_id=case_id,
        )
        raise
    except Exception as exc:
        _record_rejection(
            run_dir,
            operation_id,
            "RESTORE",
            exc,
            code_sha=code_sha,
            set_id=set_id,
            case_id=case_id,
        )
        raise


def _restore_impl(
    run_dir: Path,
    set_id: str,
    case_id: str,
    *,
    operation_id: str,
    fault: str | None,
    exit_fn: Callable[[int], Any],
    environ: Mapping[str, str] | None,
    runtime_budget: int,
    round_budget: int,
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    set_path = set_dir(run_dir, set_id)
    manifest = load_manifest(set_path / "manifest.json")
    if manifest.set_id != set_id or manifest.run_id != run_dir.name:
        raise ContractError("RecoverySet identity does not match its directory")
    load_completion(set_path / "completion.json", manifest)
    _verify_set_members(set_path, manifest)
    check_round_budget(manifest.source.database_bytes, budget=round_budget)
    check_round_budget(manifest.cas.total_bytes, budget=round_budget)
    usage = directory_usage(root)
    source_db_bytes = max(manifest.source.database_bytes, manifest.database.size * 4)
    reserve = (
        source_db_bytes * RESTORE_GROWTH_FACTOR
        + manifest.cas.total_bytes * RESTORE_CAS_FACTOR
        + RESTORE_FIXED_OVERHEAD
    )
    if usage + reserve > runtime_budget:
        raise ContractError("runtime budget cannot reserve the restore")
    target = target_dir(run_dir, case_id)
    if not target.is_dir():
        raise ContractError("target case must be a provisioned new cluster")
    attempt_marker = target / "restore-started.json"
    if attempt_marker.exists() or attempt_marker.is_symlink():
        raise ContractError("target case was already attempted")
    write_json_new(
        attempt_marker,
        {
            "set_id": set_id,
            "case_id": case_id,
            "started_at": _iso(_now()),
            "pid": os.getpid(),
        },
    )
    _, target_port = fixed_ports_for_platform()
    target_spec = _owner_target(
        run_dir,
        owner=target,
        fixed_port=target_port,
    )
    receipt = _verify_creation(target_spec, run_dir, owner_kind="target", case_id=case_id)
    stages: list[StageRecord] = []
    passwords = (target_spec.spec.password, target_spec.admin.password)
    binary = pg_bin(values)
    with _connect(target_spec.admin) as admin:
        _verify_creation_on(admin, target_spec, receipt)
        with _connect(target_spec.admin_db) as admin_db:
            target_identity = _identity_document(
                admin_db,
                target_spec,
                expected_user=ADMIN_ROLE,
                code_sha=git_head(),
                revision="",
            )
            if (
                target_identity.system_identifier == manifest.source.system_identifier
                or target_identity.data_directory == manifest.source.data_directory
            ):
                raise ContractError("target cluster must differ from the source")
            if target_identity.port == manifest.source.port:
                raise ContractError("target port must differ from the source")
            # Lock the application role and prove no existing session or CAS
            # object can survive into the restored database.
            admin.execute("ALTER ROLE ts_test NOLOGIN")
            locked = admin.execute(
                "SELECT rolcanlogin FROM pg_roles WHERE rolname='ts_test'"
            ).fetchone()
            if locked != (False,):
                raise IntegrityFailure("target application role can still log in")
            _require_no_other_sessions(admin, {_backend_pid(admin), _backend_pid(admin_db)})
            _require_empty_target(admin_db)
            _require_empty_target_cas(target_spec.storage_root)
        validation = _stage_log(
            run_dir,
            operation_id,
            "SET_VALIDATION",
            lambda: {
                "manifest_sha256": manifest.manifest_sha256,
                "set_id": manifest.set_id,
                "artifacts": len(manifest.artifacts),
            },
            passwords=passwords,
        )
        stages.append(validation.record)
        target_stage = _stage_log(
            run_dir,
            operation_id,
            "TARGET_VALIDATION",
            lambda: {
                "system_identifier": target_identity.system_identifier,
                "database": target_identity.database,
                "port": target_identity.port,
                "empty": True,
                "nologin": True,
                "other_sessions": 0,
                "empty_cas": True,
            },
            passwords=passwords,
        )
        stages.append(target_stage.record)
        with _connect(target_spec.admin_db) as check:
            _verify_creation_on(check, target_spec, receipt)
        restore_stage = _stage_log(
            run_dir,
            operation_id,
            "DB_RESTORE",
            lambda: _restore_db_stage(
                binary,
                target_spec,
                manifest,
                set_path,
                target_spec.admin.password,
                evidence_dir(run_dir, operation_id) / "pg_restore.log",
                fault=fault,
                run_dir=run_dir,
                operation_id=operation_id,
                exit_fn=exit_fn,
            ),
            passwords=passwords,
        )
        stages.append(restore_stage.record)
        _fault(fault, "AFTER_RESTORE_DB", run_dir, operation_id, restore_stage.summary, exit_fn)
        cas_stage = _stage_log(
            run_dir,
            operation_id,
            "CAS_RESTORE",
            lambda: _restore_cas_stage(set_path, cas_root(target_spec.storage_root), manifest),
            passwords=passwords,
        )
        stages.append(cas_stage.record)
        _verify_creation_on(admin, target_spec, receipt)
        with _connect(target_spec.admin_db) as app_admin:
            _verify_creation_on(app_admin, target_spec, receipt)
            verify_password = _create_read_role(admin, app_admin, VERIFY_ROLE)
        _write_control(
            target,
            f"verify-role-{operation_id}.json",
            {
                "role": VERIFY_ROLE,
                "password": verify_password,
                "host": target_spec.spec.host,
                "port": target_spec.spec.port,
                "database": target_spec.spec.database,
            },
        )
        locked = admin.execute(
            "SELECT rolcanlogin FROM pg_roles WHERE rolname='ts_test'"
        ).fetchone()
        if locked != (False,):
            raise IntegrityFailure("restored application role can still log in")
        _require_no_other_sessions(admin, {_backend_pid(admin)})
        role_stage = _stage_log(
            run_dir,
            operation_id,
            "ROLE_LOCK",
            lambda: {"ts_test_nologin": True, "verify_read_only": True},
            passwords=passwords,
        )
        stages.append(role_stage.record)
        with _connect(target_spec.admin_db) as admin_db:
            restored_identity = _identity_document(
                admin_db,
                target_spec,
                expected_user=ADMIN_ROLE,
                code_sha=git_head(),
                revision=_revision(admin_db),
            )
            target_db_size = int(
                admin_db.execute("SELECT pg_database_size(current_database())").fetchone()[0]
            )
            _, target_cas_total = _cas_inventory(cas_root(target_spec.storage_root))
            check_round_budget(target_db_size, budget=round_budget)
            check_round_budget(target_cas_total, budget=round_budget)
            if directory_usage(root) > runtime_budget:
                raise ContractError("runtime budget exceeded after restore")
    if restored_identity.revision != manifest.source.revision:
        raise IntegrityFailure("restored schema revision differs from the source")
    verify_spec = ConnectionSpec(
        host=target_spec.spec.host,
        port=target_spec.spec.port,
        user=VERIFY_ROLE,
        password=verify_password,
        database=EXPECTED_DATABASE,
    )
    source_schema = read_json_document(set_path / "schema.json")
    source_content = read_json_document(set_path / "content.json")
    source_sequences = read_json_document(set_path / "sequences.json")
    source_permissions = read_json_document(set_path / "permissions.json")
    source_closure = read_json_document(set_path / "closure.json")
    source_rebuild = read_json_document(set_path / "owner-rebuild.json")["states"]
    with _connect(verify_spec, autocommit=False) as connection:
        connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        schema_stage = _stage_log(
            run_dir,
            operation_id,
            "VERIFY_SCHEMA",
            lambda: _compare(
                "schema", schema_inventory(connection), source_schema, manifest.schema_sha256
            ),
            passwords=passwords,
        )
        stages.append(schema_stage.record)
        _fault(fault, "DURING_VERIFY", run_dir, operation_id, schema_stage.summary, exit_fn)
        content_stage = _stage_log(
            run_dir,
            operation_id,
            "VERIFY_CONTENT",
            lambda: _compare(
                "content", content_inventory(connection), source_content, manifest.content_sha256
            ),
            passwords=passwords,
        )
        stages.append(content_stage.record)
        sequence_stage = _stage_log(
            run_dir,
            operation_id,
            "VERIFY_SEQUENCES",
            lambda: _compare(
                "sequences",
                sequence_inventory(connection),
                source_sequences,
                manifest.sequences_sha256,
            ),
            passwords=passwords,
        )
        stages.append(sequence_stage.record)
        permission_stage = _stage_log(
            run_dir,
            operation_id,
            "VERIFY_PERMISSIONS",
            lambda: _compare(
                "permissions",
                permission_inventory(connection),
                source_permissions,
                manifest.permissions_sha256,
            ),
            passwords=passwords,
        )
        stages.append(permission_stage.record)
        closure_capture: dict[str, Any] = {}
        closure_stage = _stage_log(
            run_dir,
            operation_id,
            "VERIFY_CAS_CLOSURE",
            lambda: _verify_cas_closure_action(
                connection,
                target_spec.storage_root,
                source_closure,
                manifest,
                capture=closure_capture,
            ),
            passwords=passwords,
        )
        stages.append(closure_stage.record)
        target_cas = closure_capture["target_cas"]
        target_total = closure_capture["target_total"]

    def _rebuild_action() -> dict[str, Any]:
        rebuild = owner_rebuild(verify_spec)
        owner_history = validate_owner_history(
            target_spec.admin_db, cas_root(target_spec.storage_root)
        )
        return {
            **_compare_rebuild(rebuild, source_rebuild),
            "owner_history": owner_history,
        }

    rebuild_stage = _stage_log(
        run_dir,
        operation_id,
        "OWNER_REBUILD",
        _rebuild_action,
        passwords=passwords,
    )
    stages.append(rebuild_stage.record)
    verification = {
        "schema_sha256": manifest.schema_sha256,
        "content_sha256": manifest.content_sha256,
        "sequences_sha256": manifest.sequences_sha256,
        "permissions_sha256": manifest.permissions_sha256,
        "closure_sha256": manifest.closure_sha256,
        "owner_rebuild_sha256": manifest.owner_rebuild_sha256,
    }
    receipt_path = target / "restore-receipt.json"
    _fault(
        fault,
        "BEFORE_RECEIPT",
        run_dir,
        operation_id,
        {"set_id": set_id, "case_id": case_id},
        exit_fn,
    )
    publish_stage = _stage_log(
        run_dir,
        operation_id,
        "PUBLISH",
        lambda: {"prepared": True, "case_id": case_id},
        passwords=passwords,
    )
    _publish_receipt(
        receipt_path,
        operation_id,
        manifest,
        case_id,
        restored_identity,
        verification,
        target_cas,
        target_total,
        [*stages, publish_stage.record],
    )
    return {
        "ok": True,
        "operation": "RESTORE",
        "set_id": set_id,
        "case_id": case_id,
        "manifest_sha256": manifest.manifest_sha256,
        "receipt": str(receipt_path),
        "publish_stage": publish_stage.record.model_dump(mode="json"),
    }


def _backend_pid(connection: Any) -> int:
    row = connection.execute("SELECT pg_backend_pid()").fetchone()
    if row is None:
        raise IntegrityFailure("database backend identity is unavailable")
    return int(row[0])


def _require_no_other_sessions(admin: Any, allowed_pids: set[int]) -> None:
    rows = admin.execute(
        """
        SELECT pid, usename, state FROM pg_stat_activity
        WHERE backend_type='client backend'
          AND NOT (pid = ANY(%s))
        """,
        (sorted(allowed_pids),),
    ).fetchall()
    if rows:
        raise SessionFailure("target has an existing client session")
    prepared = admin.execute("SELECT count(*) FROM pg_prepared_xacts").fetchone()
    if prepared != (0,):
        raise SessionFailure("target has a prepared transaction")


def _require_empty_target(admin: Any) -> None:
    schemas = admin.execute(
        """
        SELECT nspname FROM pg_namespace
        WHERE nspname NOT IN ('pg_catalog','information_schema','public')
          AND nspname NOT LIKE 'pg_toast%' AND nspname NOT LIKE 'pg_temp%'
        """
    ).fetchall()
    if schemas:
        raise ContractError("target has a non-default schema")
    relations = admin.execute(
        """
        SELECT c.relname FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','S','f','c')
        """
    ).fetchall()
    if relations:
        raise ContractError("target database has application relations")
    routines = admin.execute(
        """
        SELECT p.proname FROM pg_proc p
        JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public'
        """
    ).fetchall()
    if routines:
        raise ContractError("target database has application functions")
    types = admin.execute(
        """
        SELECT t.typname FROM pg_type t
        JOIN pg_namespace n ON n.oid=t.typnamespace
        WHERE n.nspname='public' AND t.typelem=0
          AND t.typtype IN ('b','c','d','e','r','m')
        """
    ).fetchall()
    if types:
        raise ContractError("target database has application types")
    extensions = admin.execute(
        "SELECT extname FROM pg_extension WHERE extname <> 'plpgsql'"
    ).fetchall()
    if extensions:
        raise ContractError("target database has a non-default extension")
    default_acls = admin.execute("SELECT count(*) FROM pg_default_acl").fetchone()
    if default_acls != (0,):
        raise ContractError("target database has default privileges")
    if admin.execute("SELECT count(*) FROM pg_prepared_xacts").fetchone() != (0,):
        raise ContractError("target has a prepared transaction")


def _require_empty_target_cas(storage_root: Path) -> None:
    cas = cas_root(storage_root)
    if cas.exists() or cas.is_symlink():
        if cas.is_symlink() or cas.is_junction():
            raise ContractError("target CAS root cannot be a link")
        if any(cas.iterdir()):
            raise ContractError("target CAS root is not empty")


def _restore_db_stage(
    binary: Path,
    target: SourceTarget,
    manifest: Any,
    set_path: Path,
    admin_password: str,
    log_path: Path,
    *,
    fault: str | None,
    run_dir: Path,
    operation_id: str,
    exit_fn: Callable[[int], Any],
) -> dict[str, Any]:
    executable = "pg_restore.exe" if os.name == "nt" else "pg_restore"
    args = [
        str(binary / executable),
        "--single-transaction",
        "--exit-on-error",
        "--no-password",
        "--host",
        target.spec.host,
        "--port",
        str(target.spec.port),
        "--username",
        ADMIN_ROLE,
        "--dbname",
        target.spec.database,
        str(set_path / manifest.database.file),
    ]
    if fault == "DURING_RESTORE_DB":
        with _connect(target.admin_db, autocommit=True) as progress_connection:
            progress_connection.execute("SET statement_timeout = '2s'")
            _prepare_progress_probe(progress_connection, "t18a-pg-restore")
            code = _run_tool_in_progress(
                args,
                environment=os.environ,
                log_path=log_path,
                passwords=(admin_password, target.spec.password),
                read_only=False,
                application_name="t18a-pg-restore",
                fault=fault,
                boundary="DURING_RESTORE_DB",
                run_dir=run_dir,
                operation_id=operation_id,
                exit_fn=exit_fn,
                sync_label="catalog_lock_wait",
                progress=lambda: _progress_probe(progress_connection),
            )
    else:
        code = _run_tool(
            args,
            environment=os.environ,
            log_path=log_path,
            passwords=(admin_password, target.spec.password),
            read_only=False,
            application_name="t18a-pg-restore",
        )
    if code != 0:
        raise ToolFailure("pg_restore failed")
    with _connect(target.admin_db) as admin:
        revision = _revision(admin)
    if revision != manifest.source.revision:
        raise IntegrityFailure("restored schema revision mismatch")
    return {"returncode": code, "revision": revision}


def _restore_cas_stage(set_path: Path, destination: Path, manifest: Any) -> dict[str, Any]:
    if destination.exists() and any(destination.iterdir()):
        raise ContractError("target CAS root is not empty")
    digest = _copy_cas(set_path / "cas", destination, manifest.cas.objects)
    return {
        "object_count": manifest.cas.object_count,
        "total_bytes": manifest.cas.total_bytes,
        "inventory_sha256": digest,
    }


def _compare(
    name: str, target: Mapping[str, Any], source: Mapping[str, Any], expected: str
) -> dict[str, Any]:
    if canonical_digest(target) != expected or dict(target) != dict(source):
        raise VerificationFailure(f"{name} differs from the RecoverySet")
    return {"name": name, "sha256": expected, "equal": True}


def _verify_cas_closure_action(
    connection: Any,
    storage_root: Path,
    source_closure: Mapping[str, Any],
    manifest: Any,
    *,
    capture: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cas_path = cas_root(storage_root)
    target_cas, target_total = _cas_inventory(cas_path)
    if capture is not None:
        capture["target_cas"] = target_cas
        capture["target_total"] = target_total
    target_closure = reference_closure(
        connection,
        {item.key: item for item in target_cas},
        cas_path,
    )
    return _compare_closure(target_closure, source_closure, target_cas, manifest, target_total)


def _compare_closure(
    target_closure: Mapping[str, Any],
    source_closure: Mapping[str, Any],
    target_cas: Sequence[CASObject],
    manifest: Any,
    target_total: int,
) -> dict[str, Any]:
    if target_cas != manifest.cas.objects or target_total != manifest.cas.total_bytes:
        raise VerificationFailure("target CAS inventory differs from the set")
    if target_closure != source_closure:
        raise VerificationFailure("target reference closure differs from the set")
    return {
        "references": target_closure["referenced_count"],
        "objects": len(target_cas),
        "equal": True,
    }


def _compare_rebuild(
    target: Sequence[Mapping[str, Any]], source: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    if list(target) != list(source):
        raise VerificationFailure("Owner State rebuild differs from the source")
    return {"states": len(target), "equal": True}


def _publish_receipt(
    path: Path,
    operation_id: str,
    manifest: Any,
    case_id: str,
    target: SourceIdentity,
    verification: Mapping[str, str],
    cas_objects: Sequence[CASObject],
    cas_total: int,
    stages: Sequence[StageRecord],
) -> dict[str, Any]:
    from trading_system.platform.recovery_contracts import RestoreReceipt

    receipt = RestoreReceipt(
        receipt_version=RESTORE_RECEIPT_VERSION,
        operation_id=operation_id,
        set_id=manifest.set_id,
        case_id=case_id,
        run_id=manifest.run_id,
        restored_at=_now(),
        manifest_sha256=manifest.manifest_sha256,
        target=target,
        verification_sha256=canonical_digest(dict(verification)),
        cas_sha256=_cas_inventory_digest(cas_objects),
        owner_rebuild_sha256=verification["owner_rebuild_sha256"],
        stages=list(stages),
        receipt_sha256="0" * 64,
    )
    digest = document_digest(receipt, exclude="receipt_sha256")
    receipt = receipt.model_copy(update={"receipt_sha256": digest})
    write_json_new(path, receipt)
    return {
        "set_id": manifest.set_id,
        "case_id": case_id,
        "receipt_sha256": digest,
        "cas_bytes": cas_total,
    }


class _VerifyAudit:
    def __init__(
        self, run_dir: Path, set_id: str, case_id: str, operation_id: str, code_sha: str
    ) -> None:
        self.run_dir = run_dir
        self.set_id = set_id
        self.case_id = case_id
        self.operation_id = operation_id
        self.code_sha = code_sha
        self.started = _now()
        self.stages: list[StageRecord] = []
        self.logs: dict[str, str] = {}
        self.manifest_sha256 = "0" * 64
        self.finished = False

    def stage(self, name: str, action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            result = _stage_log(self.run_dir, self.operation_id, name, action, passwords=())
        except Exception as exc:
            record = getattr(exc, "stage_record", None)
            if isinstance(record, StageRecord):
                self.stages.append(record)
                self.logs[name] = str(evidence_dir(self.run_dir, self.operation_id) / f"{name}.log")
            raise
        self.stages.append(result.record)
        self.logs[name] = str(evidence_dir(self.run_dir, self.operation_id) / f"{name}.log")
        return result.summary

    def finish(self, status: str, failure: str | None) -> str:
        if self.finished:
            raise ContractError("verify receipt already published")
        self.finished = True
        receipt = VerifyReceipt(
            receipt_version="t18a.verify-receipt@1",
            operation_id=self.operation_id,
            set_id=self.set_id,
            case_id=self.case_id,
            run_id=self.run_dir.name,
            started_at=self.started,
            ended_at=_now(),
            status=cast(Any, status),
            failure_category=failure,
            manifest_sha256=self.manifest_sha256,
            code_sha=self.code_sha,
            stages=self.stages,
            logs=self.logs,
            receipt_sha256="0" * 64,
        )
        digest = document_digest(receipt, exclude="receipt_sha256")
        receipt = receipt.model_copy(update={"receipt_sha256": digest})
        path = evidence_dir(self.run_dir, self.operation_id) / "verify-receipt.json"
        write_json_new(path, receipt)
        return str(path)


def verify(
    run_dir_value: str | Path,
    set_id: str,
    case_id: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    operation_id = str(uuid4())
    try:
        code_sha = git_head()
    except Exception:
        code_sha = "0" * 40
    audit = _VerifyAudit(run_dir, set_id, case_id, operation_id, code_sha)
    try:
        return _verify_impl(run_dir, set_id, case_id, audit)
    except RecoveryError as exc:
        exc.operation_id = operation_id
        try:
            audit.finish("FAILED", exc.category)
        except Exception:
            pass
        _record_rejection(
            run_dir,
            operation_id,
            "VERIFY",
            exc,
            code_sha=audit.code_sha,
            set_id=set_id,
            case_id=case_id,
        )
        raise
    except Exception as exc:
        category = getattr(exc, "category", "RECOVERY_UNEXPECTED")
        try:
            audit.finish("FAILED", category)
        except Exception:
            pass
        _record_rejection(
            run_dir,
            operation_id,
            "VERIFY",
            exc,
            code_sha=audit.code_sha,
            set_id=set_id,
            case_id=case_id,
        )
        raise


def _verify_impl(run_dir: Path, set_id: str, case_id: str, audit: _VerifyAudit) -> dict[str, Any]:
    set_path = set_dir(run_dir, set_id)
    state: dict[str, Any] = {}

    def load_set() -> dict[str, Any]:
        manifest = load_manifest(set_path / "manifest.json")
        if manifest.set_id != set_id or manifest.run_id != run_dir.name:
            raise ContractError("RecoverySet identity does not match its directory")
        load_completion(set_path / "completion.json", manifest)
        _verify_set_members(set_path, manifest)
        state["manifest"] = manifest
        audit.manifest_sha256 = manifest.manifest_sha256
        return {
            "manifest_sha256": manifest.manifest_sha256,
            "set_id": set_id,
            "artifacts": len(manifest.artifacts),
        }

    audit.stage("SET_VALIDATION", load_set)
    manifest = cast(Any, state["manifest"])
    target = target_dir(run_dir, case_id)

    def load_target() -> dict[str, Any]:
        receipt = load_restore_receipt(target / "restore-receipt.json", manifest, case_id)
        target_spec = _owner_target(run_dir, owner=target, fixed_port=fixed_ports_for_platform()[1])
        _verify_creation(
            target_spec,
            run_dir,
            owner_kind="target",
            case_id=case_id,
            allow_revision_change=True,
        )
        admin_password = _admin_password(target)
        admin_db = ConnectionSpec(
            host=target_spec.spec.host,
            port=target_spec.spec.port,
            user=ADMIN_ROLE,
            password=admin_password,
            database=EXPECTED_DATABASE,
        )
        admin_maint = ConnectionSpec(
            host=target_spec.spec.host,
            port=target_spec.spec.port,
            user=ADMIN_ROLE,
            password=admin_password,
            database="postgres",
        )
        with _connect(admin_db) as connection, _connect(admin_maint) as admin:
            actual = _server_identity(connection, target_spec.cluster_dir, ADMIN_ROLE)
            revision = _revision(connection)
            login = connection.execute(
                "SELECT rolcanlogin FROM pg_roles WHERE rolname='ts_test'"
            ).fetchone()
            _verify_read_only_role(admin, connection, VERIFY_ROLE)
        if (
            receipt.target.system_identifier != actual["system_identifier"]
            or receipt.target.revision != revision
        ):
            raise VerificationFailure("target cluster identity changed")
        if login != (False,):
            raise VerificationFailure("restored application role can still log in")
        candidates = sorted((target / "control").glob("verify-role-*.json"))
        if not candidates:
            raise VerificationFailure("verify role control file is missing")
        role_values = read_json_document(candidates[-1])
        state["receipt"] = receipt
        state["target_spec"] = target_spec
        state["verify_spec"] = ConnectionSpec(
            host=str(role_values["host"]),
            port=int(role_values["port"]),
            user=str(role_values["role"]),
            password=str(role_values["password"]),
            database=str(role_values["database"]),
        )
        return {
            "system_identifier": actual["system_identifier"],
            "revision": revision,
            "nologin": True,
            "role": VERIFY_ROLE,
            "read_only": True,
        }

    audit.stage("TARGET_VALIDATION", load_target)
    target_spec = cast(SourceTarget, state["target_spec"])
    verify_spec = cast(ConnectionSpec, state["verify_spec"])
    receipt = cast(Any, state["receipt"])

    def verify_state() -> dict[str, Any]:
        with _connect(verify_spec, autocommit=False) as connection:
            connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            schema = schema_inventory(connection)
            content = content_inventory(connection)
            sequences = sequence_inventory(connection)
            permissions = permission_inventory(connection)
            cas_objects, total = _cas_inventory(cas_root(target_spec.storage_root))
            closure = reference_closure(
                connection,
                {item.key: item for item in cas_objects},
                cas_root(target_spec.storage_root),
            )
        _compare(
            "schema",
            schema,
            read_json_document(set_path / "schema.json"),
            manifest.schema_sha256,
        )
        _compare(
            "content",
            content,
            read_json_document(set_path / "content.json"),
            manifest.content_sha256,
        )
        _compare(
            "sequences",
            sequences,
            read_json_document(set_path / "sequences.json"),
            manifest.sequences_sha256,
        )
        _compare(
            "permissions",
            permissions,
            read_json_document(set_path / "permissions.json"),
            manifest.permissions_sha256,
        )
        _compare_closure(
            closure,
            read_json_document(set_path / "closure.json"),
            cas_objects,
            manifest,
            total,
        )
        state["cas_objects"] = cas_objects
        return {
            "schema_sha256": manifest.schema_sha256,
            "content_sha256": manifest.content_sha256,
            "sequences_sha256": manifest.sequences_sha256,
            "permissions_sha256": manifest.permissions_sha256,
            "closure_sha256": manifest.closure_sha256,
            "cas_objects": len(cas_objects),
        }

    audit.stage("VERIFY_STATE", verify_state)

    def verify_rebuild() -> dict[str, Any]:
        rebuild = owner_rebuild(verify_spec)
        _compare_rebuild(rebuild, read_json_document(set_path / "owner-rebuild.json")["states"])
        owner_history = validate_owner_history(
            target_spec.admin_db, cas_root(target_spec.storage_root)
        )
        state["states"] = len(rebuild)
        return {
            "states": len(rebuild),
            "equal": True,
            "owner_history": owner_history,
        }

    audit.stage("OWNER_REBUILD", verify_rebuild)
    receipt_path = audit.finish("PASSED", None)
    return {
        "ok": True,
        "operation": "VERIFY",
        "operation_id": audit.operation_id,
        "set_id": set_id,
        "case_id": case_id,
        "manifest_sha256": manifest.manifest_sha256,
        "receipt_sha256": receipt.receipt_sha256,
        "states": int(state["states"]),
        "cas_objects": len(cast(Sequence[CASObject], state["cas_objects"])),
        "verify_receipt": receipt_path,
    }


def status(
    run_dir_value: str | Path,
    set_id: str,
    case_id: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    set_path = set_dir(run_dir, set_id)
    result: dict[str, Any] = {
        "run_id": run_dir.name,
        "set_id": set_id,
        "set_exists": set_path.is_dir(),
        "completion": False,
        "manifest": False,
    }
    if (set_path / "manifest.json").is_file():
        manifest = load_manifest(set_path / "manifest.json")
        result["manifest"] = True
        result["manifest_sha256"] = manifest.manifest_sha256
        result["cas_objects"] = manifest.cas.object_count
        result["database_bytes"] = manifest.database.size
        result["reference_count"] = manifest.reference_count
        if (set_path / "completion.json").is_file():
            load_completion(set_path / "completion.json", manifest)
            result["completion"] = True
    if case_id is not None:
        target = target_dir(run_dir, case_id)
        result["case_exists"] = target.is_dir()
        result["receipt"] = (target / "restore-receipt.json").is_file()
    return result


__all__ = [
    "backup",
    "content_inventory",
    "isolate_cas",
    "owner_rebuild",
    "permission_inventory",
    "pg_bin",
    "provision_owner",
    "reference_closure",
    "restore",
    "restore_cas_isolation",
    "schema_inventory",
    "sequence_inventory",
    "status",
    "verify",
]
