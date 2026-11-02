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
import secrets
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import psycopg
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from trading_system.platform.recovery_contracts import (
    ADMIN_ROLE,
    BACKUP_ROLE,
    BOUNDARIES,
    CAS_KEY,
    CAS_REFERENCE_COLUMNS,
    EXPECTED_DATABASE,
    EXPECTED_ROLE,
    NESTED_CAS_KEYS,
    RECOVERY_SET_VERSION,
    RESTORE_RECEIPT_VERSION,
    SCHEMA_REVISION,
    SOURCE_ROOT,
    VERIFY_ROLE,
    CASInventory,
    CASObject,
    ContractError,
    DatabaseArtifact,
    EnvironmentError,
    IntegrityFailure,
    IsolationFailure,
    SessionFailure,
    SourceIdentity,
    StageRecord,
    ToolFailure,
    VerificationFailure,
    authorized_runtime_root,
    canonical_bytes,
    canonical_digest,
    cas_object_path,
    cas_root,
    check_round_budget,
    check_runtime_budget,
    control_dir,
    document_digest,
    evidence_dir,
    file_sha256,
    fixed_ports_for_platform,
    load_completion,
    load_manifest,
    load_restore_receipt,
    read_json_document,
    set_dir,
    source_dir,
    target_dir,
    validate_owner_environment,
    validate_run_dir,
    write_json_new,
)
from trading_system.portfolio.ledger.infrastructure import read_state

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


def _tool_environment(base: Mapping[str, str], password: str, *, read_only: bool) -> dict[str, str]:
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
            "PGAPPNAME": "t18a-recovery",
        }
    )
    if read_only:
        environment["PGOPTIONS"] = "-c default_transaction_read_only=on"
    return environment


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
) -> int:
    result = subprocess.run(
        list(args),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
        env=_tool_environment(environment, passwords[0] if passwords else "", read_only=read_only),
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


def _owner_target(
    run_dir: Path, *, owner: Path, fixed_port: int | None, cluster_dir: Path
) -> SourceTarget:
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
        cluster_dir=cluster_dir,
    )


def _server_identity(
    connection: Any, expected_data_directory: Path, expected_user: str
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
    if database != EXPECTED_DATABASE:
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
    modes: dict[str, int] = {}
    for directory, names, files in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in names:
            candidate = base / name
            if candidate.is_symlink() or candidate.is_junction():
                raise IsolationFailure("CAS link is forbidden")
            modes[str(candidate.relative_to(root))] = candidate.stat().st_mode & 0o7777
        for name in files:
            candidate = base / name
            if candidate.is_symlink() or candidate.is_junction():
                raise IsolationFailure("CAS link is forbidden")
            modes[str(candidate.relative_to(root))] = candidate.stat().st_mode & 0o7777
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


def _cas_inventory(root: Path) -> tuple[list[CASObject], int]:
    if not root.exists():
        return [], 0
    objects: list[CASObject] = []
    total = 0
    for directory, names, files in os.walk(root, followlinks=False):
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
            digest = file_sha256(candidate)
            size = candidate.stat().st_size
            if relative.rsplit("/", 1)[-1] != digest:
                raise IntegrityFailure("CAS object digest mismatch")
            objects.append(CASObject(key=relative, sha256=digest, size=size))
            total += size
    objects.sort(key=lambda item: item.key)
    return objects, total


def _cas_inventory_digest(objects: Sequence[CASObject]) -> str:
    return canonical_digest([item.model_dump(mode="json") for item in objects])


def _copy_cas(source_root: Path, destination: Path, objects: Sequence[CASObject]) -> str:
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    for item in objects:
        source = cas_object_path(source_root, item.key)
        target = cas_object_path(destination, item.key)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        digest = hashlib.sha256()
        size = 0
        with os.fdopen(descriptor, "wb") as output, source.open("rb") as input_stream:
            while chunk := input_stream.read(1024 * 1024):
                digest.update(chunk)
                output.write(chunk)
                size += len(chunk)
            output.flush()
            os.fsync(output.fileno())
        if digest.hexdigest() != item.sha256 or size != item.size:
            raise IntegrityFailure("CAS copy mismatch")
        os.chmod(target, 0o400)
    copied, total = _cas_inventory(destination)
    if copied != list(objects) or total != sum(item.size for item in objects):
        raise IntegrityFailure("CAS copy inventory mismatch")
    return _cas_inventory_digest(copied)


def _create_read_role(admin: Any, app_admin: Any, role: str) -> str:
    password = secrets.token_urlsafe(36)
    exists = admin.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone()
    if exists is None:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
    else:
        admin.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
        )
    admin.execute(
        sql.SQL(
            "ALTER ROLE {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
        ).format(sql.Identifier(role))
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
    attributes = admin.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
        "FROM pg_roles WHERE rolname=%s",
        (role,),
    ).fetchone()
    if attributes != (False, False, False, False, False):
        raise IntegrityFailure("read-only role has elevated attributes")
    write_allowed = app_admin.execute(
        "SELECT has_table_privilege(%s, 'de.raw_artifacts', 'INSERT')",
        (role,),
    ).fetchone()
    if write_allowed is not None and write_allowed[0]:
        raise IntegrityFailure("read-only role can write application data")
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
          AND nspname NOT LIKE 'pg_toast%' AND nspname NOT LIKE 'pg_temp%'
        ORDER BY nspname
        """
    ).fetchall()
    return [str(row[0]) for row in rows]


def _check_known_schemas(connection: Any) -> None:
    from trading_system.platform.recovery_contracts import ALLOWED_EXTRA_SCHEMA, DOMAIN_SCHEMAS

    for schema in _user_schemas(connection):
        if schema not in DOMAIN_SCHEMAS and schema != ALLOWED_EXTRA_SCHEMA:
            raise ContractError("unknown user schema")
    public_objects = connection.execute(
        """
        SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','S')
        ORDER BY c.relname
        """
    ).fetchall()
    if any(str(row[0]) != "alembic_version" for row in public_objects):
        raise ContractError("public schema contains unknown objects")


def schema_inventory(connection: Any) -> dict[str, Any]:
    _check_known_schemas(connection)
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
          AND c.relkind IN ('r','p','v','m','S')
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
          AND c.relkind IN ('r','p','v','m')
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
    return {
        "schemas": schemas,
        "relations": relations,
        "columns": columns,
        "constraints": constraints,
        "indexes": indexes,
        "triggers": triggers,
        "routines": routines,
        "views": views,
    }


def _acl_without_runtime_roles(value: Any) -> str | None:
    """Ignore the per-side read-only recovery role, not source authority ACLs."""
    if value is None:
        return None
    text_value = str(value).strip()
    if not (text_value.startswith("{") and text_value.endswith("}")):
        return text_value
    entries = [
        entry
        for entry in text_value[1:-1].split(",")
        if entry and not entry.startswith((BACKUP_ROLE + "=", VERIFY_ROLE + "="))
    ]
    return "{" + ",".join(entries) + "}"


def _normalized_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            key: _acl_without_runtime_roles(value) if key == "acl" else value
            for key, value in row.items()
        }
        for row in rows
    ]


def permission_inventory(connection: Any) -> dict[str, Any]:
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
        ORDER BY n.nspname NULLS FIRST, d.defaclobjtype
        """,
    )
    return {
        "database": _normalized_rows(database),
        "schemas": _normalized_rows(schemas),
        "relations": _normalized_rows(relations),
        "routines": _normalized_rows(routines),
        "default_acls": _normalized_rows(default_acls),
    }


def _table_list(connection: Any) -> list[tuple[str, str]]:
    rows = connection.execute(
        """
        SELECT n.nspname, c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN ('r','p')
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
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


def _walk_nested(
    value: Any,
    *,
    schema: str,
    table: str,
    column: str,
    key_path: tuple[str, ...],
    inventory: Mapping[str, CASObject],
    references: list[dict[str, str]],
) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, str) and CAS_KEY.fullmatch(item) is not None:
                if key not in NESTED_CAS_KEYS:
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


def reference_closure(connection: Any, inventory: Mapping[str, CASObject]) -> dict[str, Any]:
    from trading_system.platform.recovery_contracts import CAS_COMPANION_HASH

    references: list[dict[str, str]] = []
    registered = {(schema, table, column) for schema, table, column in CAS_REFERENCE_COLUMNS}
    for schema, table, column in CAS_REFERENCE_COLUMNS:
        identifier = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
        companion = CAS_COMPANION_HASH.get((schema, table, column))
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
    for schema, table, column in json_columns:
        identifier = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
        rows = connection.execute(
            sql.SQL("SELECT {} FROM {} WHERE {} IS NOT NULL").format(
                sql.Identifier(column), identifier, sql.Identifier(column)
            )
        ).fetchall()
        for row in rows:
            _walk_nested(
                row[0],
                schema=str(schema),
                table=str(table),
                column=str(column),
                key_path=(),
                inventory=inventory,
                references=nested_references,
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
    document = {
        "references": [unique_references[key] for key in sorted(unique_references)],
        "nested_references": [unique_nested[key] for key in sorted(unique_nested)],
        "object_count": len(inventory),
        "referenced_count": len(referenced),
        "unreferenced_count": len(unreferenced),
        "unreferenced": unreferenced,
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
        _write_log(
            log_path,
            [
                {"stage": name, "event": "START", "at": _iso(started)},
                {
                    "stage": name,
                    "event": "END",
                    "at": _iso(_now()),
                    "exit_code": exit_code,
                    "error_category": error_category,
                    "summary": {"detail": _redact(str(exc), passwords)},
                },
            ],
        )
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
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    owner = source_dir(run_dir)
    source_port, _ = fixed_ports_for_platform()
    source = _owner_target(
        run_dir,
        owner=owner,
        fixed_port=source_port,
        cluster_dir=(owner / "cluster").resolve(strict=True),
    )
    code_sha = git_head()
    operation_id = str(uuid4())
    set_path = set_dir(run_dir, set_id)
    if set_path.exists() or set_path.is_symlink():
        raise ContractError("RecoverySet path must be new")
    set_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    set_path.mkdir(mode=0o700)
    check_runtime_budget(root)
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
                lambda: _identity_stage(source, code_sha),
                passwords=passwords,
            )
            stages.append(identity_stage.record)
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
            with _connect(source.admin_db) as app_admin:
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
            ),
            passwords=passwords,
        )
        stages.append(dump_stage.record)
        _fault(fault, "AFTER_DUMP", run_dir, operation_id, dump_stage.summary, exit_fn)
        objects, total = _cas_inventory(cas_source)
        check_round_budget(int(dump_stage.summary["size"]) + total)
        cas_stage = _stage_log(
            run_dir,
            operation_id,
            "CAS_COPY",
            lambda: _cas_copy_stage(cas_source, set_path / "cas", objects),
            passwords=passwords,
        )
        stages.append(cas_stage.record)
        _fault(fault, "AFTER_CAS_COPY", run_dir, operation_id, cas_stage.summary, exit_fn)
        with _connect(backup_spec) as closure_connection:
            closure = reference_closure(closure_connection, {item.key: item for item in objects})
        closure_path = set_path / "closure.json"
        write_json_new(closure_path, closure)
        rebuild = owner_rebuild(backup_spec)
        rebuild_path = set_path / "owner-rebuild.json"
        write_json_new(rebuild_path, {"states": rebuild})
        closure_stage = _stage_log(
            run_dir,
            operation_id,
            "CLOSURE",
            lambda: {
                "references": closure["referenced_count"],
                "unreferenced": closure["unreferenced_count"],
                "owner_states": len(rebuild),
                "schema_sha256": canonical_digest(schema),
            },
            passwords=passwords,
        )
        stages.append(closure_stage.record)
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


def _identity_stage(source: SourceTarget, code_sha: str) -> dict[str, Any]:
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
    check_round_budget(size)
    return {**identity.model_dump(mode="json"), "database_bytes": size}


def _dump_stage(
    binary: Path,
    source: SourceTarget,
    backup_password: str,
    temporary: Path,
    set_path: Path,
    log_path: Path,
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
    code = _run_tool(
        args,
        environment=os.environ,
        log_path=log_path,
        passwords=(backup_password,),
        read_only=True,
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
    check_round_budget(size)
    os.replace(temporary, final)
    return {"file": final.name, "sha256": digest, "size": size, "returncode": code}


def _cas_copy_stage(
    source_root: Path, destination: Path, objects: Sequence[CASObject]
) -> dict[str, Any]:
    inventory = _copy_cas(source_root, destination, objects)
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


def restore(
    run_dir_value: str | Path,
    set_id: str,
    case_id: str,
    *,
    fault: str | None = None,
    exit_fn: Callable[[int], Any] = os._exit,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    values = os.environ if environ is None else environ
    root = authorized_runtime_root(values)
    run_dir = validate_run_dir(Path(run_dir_value), root)
    set_path = set_dir(run_dir, set_id)
    manifest = load_manifest(set_path / "manifest.json")
    if manifest.set_id != set_id or manifest.run_id != run_dir.name:
        raise ContractError("RecoverySet identity does not match its directory")
    load_completion(set_path / "completion.json", manifest)
    _verify_set_members(set_path, manifest)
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
        cluster_dir=(target / "cluster").resolve(strict=True),
    )
    operation_id = str(uuid4())
    stages: list[StageRecord] = []
    passwords = (target_spec.spec.password, target_spec.admin.password)
    binary = pg_bin(values)
    with _connect(target_spec.admin) as admin:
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
            _require_empty_target(admin_db)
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
            },
            passwords=passwords,
        )
        stages.append(target_stage.record)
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
        with _connect(target_spec.admin_db) as app_admin:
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
        admin.execute("ALTER ROLE ts_test NOLOGIN")
        locked = admin.execute(
            "SELECT rolcanlogin FROM pg_roles WHERE rolname='ts_test'"
        ).fetchone()
        if locked != (False,):
            raise IntegrityFailure("restored application role can still log in")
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
        target_cas, target_total = _cas_inventory(cas_root(target_spec.storage_root))
        target_closure = reference_closure(connection, {item.key: item for item in target_cas})
        closure_stage = _stage_log(
            run_dir,
            operation_id,
            "VERIFY_CAS_CLOSURE",
            lambda: _compare_closure(
                target_closure, source_closure, target_cas, manifest, target_total
            ),
            passwords=passwords,
        )
        stages.append(closure_stage.record)
    rebuild = owner_rebuild(verify_spec)
    rebuild_stage = _stage_log(
        run_dir,
        operation_id,
        "OWNER_REBUILD",
        lambda: _compare_rebuild(rebuild, source_rebuild),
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


def _require_empty_target(admin: Any) -> None:
    rows = admin.execute(
        """
        SELECT n.nspname, c.relname FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN ('r','p','v','m','S')
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND n.nspname NOT LIKE 'pg_toast%' AND n.nspname NOT LIKE 'pg_temp%'
        """
    ).fetchall()
    if rows:
        raise ContractError("target database is not empty")
    revision = admin.execute("SELECT to_regclass('public.alembic_version')").fetchone()
    if revision is not None and revision[0] is not None:
        raise ContractError("target contains a migration revision")
    if admin.execute("SELECT count(*) FROM pg_prepared_xacts").fetchone() != (0,):
        raise ContractError("target has a prepared transaction")


def _restore_db_stage(
    binary: Path,
    target: SourceTarget,
    manifest: Any,
    set_path: Path,
    admin_password: str,
    log_path: Path,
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
    code = _run_tool(
        args,
        environment=os.environ,
        log_path=log_path,
        passwords=(admin_password, target.spec.password),
        read_only=False,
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
    set_path = set_dir(run_dir, set_id)
    manifest = load_manifest(set_path / "manifest.json")
    if manifest.set_id != set_id or manifest.run_id != run_dir.name:
        raise ContractError("RecoverySet identity does not match its directory")
    load_completion(set_path / "completion.json", manifest)
    _verify_set_members(set_path, manifest)
    target = target_dir(run_dir, case_id)
    receipt = load_restore_receipt(target / "restore-receipt.json", manifest, case_id)
    env_values, storage = validate_owner_environment(
        target,
        fixed_port=fixed_ports_for_platform()[1],
        expected_storage_parent=target,
    )
    admin_password = _admin_password(target)
    admin_db = ConnectionSpec(
        host=env_values["TS_DB_HOST"],
        port=int(env_values["TS_DB_PORT"]),
        user=ADMIN_ROLE,
        password=admin_password,
        database=EXPECTED_DATABASE,
    )
    with _connect(admin_db) as connection:
        actual = _server_identity(connection, target / "cluster", ADMIN_ROLE)
        revision = _revision(connection)
        login = connection.execute(
            "SELECT rolcanlogin FROM pg_roles WHERE rolname='ts_test'"
        ).fetchone()
        attributes = connection.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
            "FROM pg_roles WHERE rolname=%s",
            (VERIFY_ROLE,),
        ).fetchone()
    if (
        receipt.target.system_identifier != actual["system_identifier"]
        or receipt.target.revision != revision
    ):
        raise VerificationFailure("target cluster identity changed")
    if login != (False,):
        raise VerificationFailure("restored application role can still log in")
    if attributes != (False, False, False, False, False):
        raise VerificationFailure("verification role has elevated attributes")
    candidates = sorted((target / "control").glob("verify-role-*.json"))
    if not candidates:
        raise VerificationFailure("verify role control file is missing")
    role_values = read_json_document(candidates[-1])
    verify_spec = ConnectionSpec(
        host=str(role_values["host"]),
        port=int(role_values["port"]),
        user=str(role_values["role"]),
        password=str(role_values["password"]),
        database=str(role_values["database"]),
    )
    with _connect(verify_spec, autocommit=False) as connection:
        connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        schema = schema_inventory(connection)
        content = content_inventory(connection)
        sequences = sequence_inventory(connection)
        permissions = permission_inventory(connection)
        cas_objects, total = _cas_inventory(cas_root(Path(env_values["TS_STORAGE_ROOT"])))
        closure = reference_closure(connection, {item.key: item for item in cas_objects})
    _compare("schema", schema, read_json_document(set_path / "schema.json"), manifest.schema_sha256)
    _compare(
        "content", content, read_json_document(set_path / "content.json"), manifest.content_sha256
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
    rebuild = owner_rebuild(verify_spec)
    _compare_rebuild(rebuild, read_json_document(set_path / "owner-rebuild.json")["states"])
    return {
        "ok": True,
        "operation": "VERIFY",
        "set_id": set_id,
        "case_id": case_id,
        "manifest_sha256": manifest.manifest_sha256,
        "receipt_sha256": receipt.receipt_sha256,
        "states": len(rebuild),
        "cas_objects": len(cas_objects),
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
    "reference_closure",
    "restore",
    "restore_cas_isolation",
    "schema_inventory",
    "sequence_inventory",
    "status",
    "verify",
]
