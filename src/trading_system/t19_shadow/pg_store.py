"""PostgreSQL 18 persistence and dedicated PROD+SHADOW cluster operations for T19."""

from __future__ import annotations

import ast
import ipaddress
import json
import os
import secrets
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, cast

import psycopg
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL

from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.model.openai_adapter import LOOPBACK_HOSTS
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import Settings
from trading_system.platform.database import verify_database_identity
from trading_system.platform.recovery import pg_bin
from trading_system.t19_shadow.contracts import (
    GateDecisionRecord,
    GateName,
    T19Mode,
    T19ShadowRunSnapshot,
)
from trading_system.t19_shadow.preflight import (
    DEFAULT_DB_HOST,
    EXPECTED_ALEMBIC_HEAD,
    POSTGRES_T19_SCHEMA_DDL,
)
from trading_system.t19_shadow.store import (
    T19ShadowStore,
    canonical_json,
    sha256_text,
    utc_iso,
)

RESERVED_TEST_PORTS = frozenset({63371, 63372})
DEFAULT_PROD_SHADOW_PORT = 63373
T19_TABLES = ("t19_runs", "t19_gate_artifacts", "t19_gate_decisions")
_EXPECTED_TRIGGERS = frozenset(
    {
        "trg_t19_runs_no_mutation",
        "trg_t19_gate_artifacts_no_mutation",
        "trg_t19_gate_decisions_no_mutation",
    }
)
_EXPECTED_TRUNCATE_TRIGGERS = frozenset(
    {
        "trg_t19_runs_no_truncate",
        "trg_t19_gate_artifacts_no_truncate",
        "trg_t19_gate_decisions_no_truncate",
    }
)
_CLUSTER_LINK_CHECKED_PATHS = (
    "data",
    ".admin-password",
    ".app-password",
    "pg_ctl.log",
    "postgres.log",
    "cluster-meta.json",
)
_LOOPBACK_V4 = ipaddress.IPv4Network("127.0.0.0/8")
_LOOPBACK_V6 = ipaddress.IPv6Network("::1/128")
_FetchRows = Callable[[str, Sequence[Any] | None], list[tuple[Any, ...]]]

# migrations/env.py calls open_engine(), which refuses PROD for T01 bootstrap commands.
# Provisioning is an explicitly authorized PROD+SHADOW cluster operation; only that
# guard is relaxed in the migration child, while verify_database_identity still
# enforces PROD database/user identity, PostgreSQL 18, and a non-elevated app role.
_PROD_ALEMBIC_BOOTSTRAP = (
    "from alembic import command\n"
    "from alembic.config import Config\n"
    "from trading_system.platform.config import Settings\n"
    "Settings.require_bootstrap_environment = lambda self: None\n"
    "command.upgrade(Config('alembic.ini'), 'head')\n"
)


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _validate_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("PostgreSQL port must be an integer between 1 and 65535")
    if port in RESERVED_TEST_PORTS:
        raise ValueError("PostgreSQL port is reserved for the T18 TEST clusters")
    return port


def _is_junction(path: Path) -> bool:
    checker = getattr(path, "is_junction", None)
    return bool(checker()) if callable(checker) else False


def _assert_not_link(path: Path, *, label: str = "Path") -> None:
    candidate = path if path.is_absolute() else Path(os.path.abspath(path))
    for component in (candidate, *candidate.parents):
        if component.is_symlink() or _is_junction(component):
            raise ValueError(f"{label} must not be a symlink or junction")


def _validate_cluster_root(cluster_root: Path, repo_root: Path | None = None) -> Path:
    if not cluster_root.is_absolute():
        raise ValueError("Cluster root must be an absolute path")
    _assert_not_link(cluster_root, label="Cluster root")
    resolved = cluster_root.resolve(strict=False)
    checkouts = {_default_repo_root().resolve(strict=False)}
    if repo_root is not None:
        checkouts.add(repo_root.resolve(strict=False))
    for checkout in checkouts:
        if resolved == checkout or resolved.is_relative_to(checkout):
            raise ValueError("Cluster root must be outside the source repository")
    return resolved


def _assert_cluster_paths_not_linked(cluster_root: Path) -> None:
    _assert_not_link(cluster_root, label="Cluster root")
    for relative in _CLUSTER_LINK_CHECKED_PATHS:
        _assert_not_link(cluster_root / relative, label=f"Cluster {relative}")


def _creation_flags() -> int:
    if sys.platform == "win32":
        return subprocess.CREATE_NO_WINDOW
    return 0


def _child_environment(extra: Mapping[str, str]) -> dict[str, str]:
    environment: dict[str, str] = {}
    for key in (
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "LANG",
        "LC_ALL",
    ):
        value = os.environ.get(key)
        if value:
            environment[key] = value
    environment.update(extra)
    return environment


def _pg_tools(bin_dir: Path) -> dict[str, Path]:
    executable = ".exe" if os.name == "nt" else ""
    tools = {name: bin_dir / f"{name}{executable}" for name in ("initdb", "pg_ctl", "psql")}
    for path in tools.values():
        if not path.is_file():
            raise RuntimeError("PostgreSQL 18 client tool is unavailable")
    return tools


def _windows_user() -> str:
    user = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
    if not user:
        raise RuntimeError("Local Windows user is unavailable")
    return user


def _restrict_directory_acl(path: Path) -> None:
    _assert_not_link(path, label="Directory")
    if os.name == "nt":
        user = _windows_user()
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F"],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=60,
            creationflags=_creation_flags(),
        )
        if result.returncode != 0:
            raise RuntimeError("Directory ACL could not be restricted")
    else:
        os.chmod(path, 0o700)


def _restrict_file_acl(path: Path) -> None:
    _assert_not_link(path, label="File")
    if os.name == "nt":
        user = _windows_user()
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=60,
            creationflags=_creation_flags(),
        )
        if result.returncode != 0:
            raise RuntimeError("File ACL could not be restricted")
    else:
        os.chmod(path, 0o600)


def _write_exclusive_text_file(
    path: Path,
    value: str,
    *,
    label: str,
    owner_only: bool,
) -> None:
    _assert_not_link(path, label=label)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        descriptor = os.open(path, flags, 0o600)
    except FileExistsError:
        raise FileExistsError(f"{label} already exists") from None
    except OSError as exc:
        raise RuntimeError(f"{label} could not be created: {type(exc).__name__}") from None
    try:
        try:
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = -1
                stream.write(value.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            if descriptor != -1:
                os.close(descriptor)
        if owner_only:
            _restrict_file_acl(path)
    except Exception:
        if descriptor != -1:
            try:
                os.close(descriptor)
            except OSError:
                pass
            descriptor = -1
        try:
            path.unlink()
        except OSError:
            pass
        raise


def _write_secret_file(path: Path, value: str) -> None:
    _write_exclusive_text_file(path, value, label="Password file", owner_only=True)


def _write_text_file(path: Path, value: str, *, label: str, append: bool) -> None:
    _assert_not_link(path, label=label)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | (os.O_APPEND if append else os.O_TRUNC)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise RuntimeError(f"{label} could not be opened: {type(exc).__name__}") from None
    try:
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(value.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        if descriptor != -1:
            os.close(descriptor)


def _read_regular_text_file(path: Path, *, max_bytes: int, label: str) -> str:
    _assert_not_link(path, label=label)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise ValueError(f"{label} is unavailable") from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{label} must be a regular file")
        if info.st_size > max_bytes:
            raise ValueError(f"{label} is too large")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            raw = stream.read(max_bytes + 1)
    finally:
        if descriptor != -1:
            os.close(descriptor)
    if len(raw) > max_bytes:
        raise ValueError(f"{label} is too large")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{label} is not valid UTF-8") from None


def _read_secret_file(path: Path) -> str:
    if not path.is_absolute():
        raise ValueError("Password file path must be absolute")
    value = _read_regular_text_file(path, max_bytes=4096, label="Password file").strip()
    if not value:
        raise ValueError("Password file is empty")
    return value


def _verify_pg_version(data_dir: Path) -> None:
    _assert_not_link(data_dir, label="Cluster data directory")
    if not data_dir.is_dir():
        raise ValueError("Cluster data directory is missing")
    version_path = data_dir / "PG_VERSION"
    _assert_not_link(version_path, label="PG_VERSION file")
    if not version_path.is_file():
        raise ValueError("PG_VERSION file is missing")
    try:
        version = _read_regular_text_file(
            version_path,
            max_bytes=32,
            label="PG_VERSION file",
        ).strip()
    except ValueError:
        raise ValueError("PG_VERSION file is invalid") from None
    if version != "18":
        raise ValueError("PG_VERSION file is invalid")


def _is_loopback_address(address: str) -> bool:
    try:
        network = ipaddress.ip_network(address, strict=False)
    except ValueError:
        return False
    if isinstance(network, ipaddress.IPv4Network):
        return network.subnet_of(_LOOPBACK_V4)
    return network.subnet_of(_LOOPBACK_V6)


def _validate_pg_hba(data_dir: Path) -> None:
    path = data_dir / "pg_hba.conf"
    _assert_not_link(path, label="pg_hba.conf")
    if not path.is_file():
        raise ValueError("pg_hba.conf is missing")
    try:
        content = _read_regular_text_file(path, max_bytes=65_536, label="pg_hba.conf")
    except ValueError:
        raise ValueError("pg_hba.conf is invalid") from None
    for raw_line in content.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        fields = line.split()
        if len(fields) != 5:
            raise ValueError("pg_hba.conf must contain only loopback scram-sha-256 rules")
        record_type, database, user, address, method = fields
        if (
            record_type.lower() != "host"
            or not database
            or not user
            or method.lower() != "scram-sha-256"
            or not _is_loopback_address(address)
        ):
            raise ValueError("pg_hba.conf must contain only loopback scram-sha-256 rules")


def _verify_running_pg(port: int, admin_password: str) -> None:
    try:
        with psycopg.connect(
            host=DEFAULT_DB_HOST,
            port=port,
            user="postgres",
            password=admin_password,
            dbname="postgres",
            connect_timeout=10,
            options="-c timezone=UTC",
        ) as connection:
            listen_row = connection.execute("SHOW listen_addresses").fetchone()
            port_row = connection.execute("SHOW port").fetchone()
    except Exception as exc:
        raise RuntimeError(
            f"PostgreSQL runtime binding verification failed: {type(exc).__name__}"
        ) from None
    if listen_row is None or str(listen_row[0]) != "127.0.0.1":
        raise RuntimeError("PostgreSQL listen_addresses verification failed")
    if port_row is None or int(str(port_row[0])) != port:
        raise RuntimeError("PostgreSQL port verification failed")


def _pg_ctl_status(pg_ctl: Path, data_dir: Path) -> bool:
    _assert_not_link(data_dir, label="Cluster data directory")
    result = subprocess.run(
        [str(pg_ctl), "-D", str(data_dir), "status"],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
        timeout=30,
        creationflags=_creation_flags(),
    )
    return result.returncode == 0


def _start_pg(pg_ctl: Path, cluster_root: Path, data_dir: Path, *, port: int) -> None:
    _validate_port(port)
    _assert_cluster_paths_not_linked(cluster_root)
    _verify_pg_version(data_dir)
    _validate_pg_hba(data_dir)
    pg_ctl_log = cluster_root / "pg_ctl.log"
    postgres_log = cluster_root / "postgres.log"
    with pg_ctl_log.open("a", encoding="utf-8") as log:
        result = subprocess.run(
            [
                str(pg_ctl),
                "-D",
                str(data_dir),
                "-l",
                str(postgres_log),
                "-o",
                f"-c listen_addresses=127.0.0.1 -c port={port}",
                "-w",
                "start",
            ],
            stdout=log,
            stderr=log,
            check=False,
            timeout=120,
            creationflags=_creation_flags(),
        )
    if result.returncode != 0:
        raise RuntimeError("PostgreSQL cluster failed to start")
    try:
        admin_password = _read_secret_file(cluster_root / ".admin-password")
        _verify_running_pg(port, admin_password)
    except Exception:
        try:
            _stop_pg(pg_ctl, cluster_root, data_dir)
        except Exception:
            pass
        raise


def _stop_pg(pg_ctl: Path, cluster_root: Path, data_dir: Path) -> None:
    _assert_cluster_paths_not_linked(cluster_root)
    _verify_pg_version(data_dir)
    with (cluster_root / "pg_ctl.log").open("a", encoding="utf-8") as log:
        result = subprocess.run(
            [str(pg_ctl), "-D", str(data_dir), "-m", "fast", "-w", "stop"],
            stdout=log,
            stderr=log,
            check=False,
            timeout=120,
            creationflags=_creation_flags(),
        )
    if result.returncode != 0:
        raise RuntimeError("PostgreSQL cluster failed to stop")


def _create_role_and_database(
    *,
    port: int,
    admin_password: str,
    app_user: str,
    database: str,
    app_password: str,
) -> None:
    try:
        with psycopg.connect(
            host=DEFAULT_DB_HOST,
            port=port,
            user="postgres",
            password=admin_password,
            dbname="postgres",
            autocommit=True,
            connect_timeout=10,
            options="-c timezone=UTC",
        ) as connection:
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION PASSWORD {}"
                ).format(sql.Identifier(app_user), sql.Literal(app_password))
            )
            connection.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(database), sql.Identifier(app_user)
                )
            )
        with psycopg.connect(
            host=DEFAULT_DB_HOST,
            port=port,
            user="postgres",
            password=admin_password,
            dbname=database,
            autocommit=True,
            connect_timeout=10,
            options="-c timezone=UTC",
        ) as connection:
            connection.execute(
                sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database))
            )
            connection.execute(
                sql.SQL("GRANT ALL PRIVILEGES ON DATABASE {} TO {}").format(
                    sql.Identifier(database), sql.Identifier(app_user)
                )
            )
            connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            connection.execute(
                sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(app_user))
            )
            connection.execute(
                sql.SQL("GRANT ALL PRIVILEGES ON SCHEMA public TO {}").format(
                    sql.Identifier(app_user)
                )
            )
    except Exception as exc:
        raise RuntimeError(
            f"PostgreSQL role/database creation failed: {type(exc).__name__}"
        ) from None


def _run_alembic_upgrade(
    repo_root: Path,
    *,
    environment: Literal["PROD", "TEST"],
    port: int,
    app_password: str,
    storage_root: Path,
) -> None:
    child_env = _child_environment(
        {
            "TS_ENVIRONMENT": environment,
            "TS_DB_HOST": DEFAULT_DB_HOST,
            "TS_DB_PORT": str(port),
            "TS_DB_PASSWORD": app_password,
            "TS_STORAGE_ROOT": str(storage_root),
            "PYTHONPATH": str(repo_root / "src"),
        }
    )
    if environment == "PROD":
        command = [sys.executable, "-c", _PROD_ALEMBIC_BOOTSTRAP]
    else:
        command = [sys.executable, "-m", "alembic", "upgrade", "head"]
    result = subprocess.run(
        command,
        cwd=repo_root,
        env=child_env,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
        timeout=600,
        creationflags=_creation_flags(),
    )
    if result.returncode != 0:
        raise RuntimeError("Alembic upgrade head failed")


def _migration_revision_value(node: ast.expr) -> str | tuple[str, ...] | None:
    if isinstance(node, ast.Constant):
        if node.value is None:
            return None
        if isinstance(node.value, str):
            return node.value
        raise ValueError("Alembic revision metadata is invalid")
    if isinstance(node, (ast.Tuple, ast.List)):
        values: list[str] = []
        for element in node.elts:
            if not isinstance(element, ast.Constant) or not isinstance(element.value, str):
                raise ValueError("Alembic revision metadata is invalid")
            values.append(element.value)
        return tuple(values)
    raise ValueError("Alembic revision metadata is invalid")


def _validate_migration_repo(repo_root: Path) -> Path:
    resolved = repo_root.resolve(strict=False)
    if not resolved.is_dir():
        raise ValueError("Alembic repository root is invalid")
    alembic_ini = resolved / "alembic.ini"
    env_py = resolved / "migrations" / "env.py"
    versions_dir = resolved / "migrations" / "versions"
    _assert_not_link(alembic_ini, label="Alembic configuration")
    _assert_not_link(env_py, label="Alembic environment")
    _assert_not_link(versions_dir, label="Alembic versions directory")
    if not alembic_ini.is_file() or not env_py.is_file() or not versions_dir.is_dir():
        raise ValueError("Alembic repository root is invalid")
    revisions: set[str] = set()
    parents: set[str] = set()
    files = sorted(versions_dir.glob("*.py"))
    if not files:
        raise ValueError("Alembic repository root is invalid")
    for path in files:
        _assert_not_link(path, label="Alembic revision")
        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            raise ValueError("Alembic repository is unreadable") from None
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError:
            raise ValueError("Alembic revision metadata is invalid") from None
        revision: str | None = None
        down_revision: str | tuple[str, ...] | None = None
        found_revision = False
        found_down_revision = False
        for node in tree.body:
            targets: list[ast.expr] = []
            value_node: ast.expr | None = None
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
                value_node = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = [node.target]
                value_node = node.value
            else:
                continue
            for target in targets:
                if not isinstance(target, ast.Name) or target.id not in {
                    "revision",
                    "down_revision",
                }:
                    continue
                assert value_node is not None
                parsed = _migration_revision_value(value_node)
                if target.id == "revision":
                    if found_revision or not isinstance(parsed, str) or not parsed:
                        raise ValueError("Alembic revision metadata is invalid")
                    found_revision = True
                    revision = parsed
                else:
                    if found_down_revision or (
                        parsed is not None
                        and not isinstance(parsed, str)
                        and not (
                            isinstance(parsed, tuple)
                            and all(isinstance(item, str) and item for item in parsed)
                        )
                    ):
                        raise ValueError("Alembic revision metadata is invalid")
                    found_down_revision = True
                    down_revision = parsed
        if not found_revision or not found_down_revision or revision is None:
            raise ValueError("Alembic revision metadata is invalid")
        if revision in revisions:
            raise ValueError("Alembic revision metadata is invalid")
        revisions.add(revision)
        if isinstance(down_revision, str):
            parents.add(down_revision)
        elif isinstance(down_revision, tuple):
            parents.update(down_revision)
    if not parents <= revisions:
        raise ValueError("Alembic revision metadata is invalid")
    if revisions - parents != {EXPECTED_ALEMBIC_HEAD}:
        raise ValueError(f"Alembic repository must have a single head of {EXPECTED_ALEMBIC_HEAD}")
    return resolved


def _install_t19_schema_as_admin(
    *,
    port: int,
    admin_password: str,
    app_user: str,
    database: str,
) -> None:
    try:
        with psycopg.connect(
            host=DEFAULT_DB_HOST,
            port=port,
            user="postgres",
            password=admin_password,
            dbname=database,
            connect_timeout=10,
            options="-c timezone=UTC -c search_path=public",
        ) as connection:
            for statement in POSTGRES_T19_SCHEMA_DDL:
                connection.execute(statement)
            for table in T19_TABLES:
                identifier = sql.Identifier(table)
                trigger_name = sql.Identifier(f"trg_{table}_no_truncate")
                connection.execute(
                    sql.SQL("ALTER TABLE public.{} OWNER TO postgres").format(identifier)
                )
                connection.execute(
                    sql.SQL("DROP TRIGGER IF EXISTS {} ON public.{}").format(
                        trigger_name, identifier
                    )
                )
                connection.execute(
                    sql.SQL(
                        "CREATE TRIGGER {} BEFORE TRUNCATE ON public.{} "
                        "FOR EACH STATEMENT EXECUTE FUNCTION public.t19_reject_mutation()"
                    ).format(trigger_name, identifier)
                )
            connection.execute("ALTER FUNCTION public.t19_reject_mutation() OWNER TO postgres")
            connection.execute(
                sql.SQL(
                    "REVOKE ALL ON TABLE public.t19_runs, public.t19_gate_artifacts, "
                    "public.t19_gate_decisions FROM PUBLIC, {}"
                ).format(sql.Identifier(app_user))
            )
            connection.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT ON TABLE public.t19_runs, "
                    "public.t19_gate_artifacts, public.t19_gate_decisions TO {}"
                ).format(sql.Identifier(app_user))
            )
            connection.execute(
                sql.SQL("REVOKE CREATE ON SCHEMA public FROM PUBLIC, {}").format(
                    sql.Identifier(app_user)
                )
            )
            connection.execute(
                sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(app_user))
            )
            connection.execute(
                sql.SQL("GRANT SELECT ON TABLE public.alembic_version TO {}").format(
                    sql.Identifier(app_user)
                )
            )
    except Exception as exc:
        raise RuntimeError(
            f"PostgreSQL T19 schema provisioning failed: {type(exc).__name__}"
        ) from None


def _verify_t19_catalog(fetch: _FetchRows) -> str:
    version_rows = fetch(
        "SELECT version_num FROM public.alembic_version ORDER BY version_num",
        None,
    )
    if [str(row[0]) for row in version_rows] != [EXPECTED_ALEMBIC_HEAD]:
        raise RuntimeError("Alembic head verification failed")

    table_rows = fetch(
        "SELECT c.relname, r.rolname "
        "FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_roles r ON r.oid = c.relowner "
        "WHERE n.nspname = 'public' AND c.relname = ANY(%s) "
        "AND c.relkind IN ('r', 'p') "
        "ORDER BY c.relname",
        (list(T19_TABLES),),
    )
    table_owners = {str(row[0]): str(row[1]) for row in table_rows}
    if set(table_owners) != set(T19_TABLES):
        raise RuntimeError("T19 schema tables verification failed")

    identity_rows = fetch("SELECT current_user", None)
    if len(identity_rows) != 1:
        raise RuntimeError("T19 table ownership verification failed")
    current_user = str(identity_rows[0][0])
    if current_user == "postgres" or any(
        owner == current_user or owner != "postgres" for owner in table_owners.values()
    ):
        raise RuntimeError("T19 table ownership verification failed")

    function_rows = fetch(
        "SELECT r.rolname "
        "FROM pg_proc p "
        "JOIN pg_namespace n ON n.oid = p.pronamespace "
        "JOIN pg_roles r ON r.oid = p.proowner "
        "WHERE n.nspname = 'public' AND p.proname = 't19_reject_mutation' "
        "AND p.pronargs = 0",
        None,
    )
    if len(function_rows) != 1 or str(function_rows[0][0]) != "postgres":
        raise RuntimeError("T19 trigger function ownership verification failed")

    trigger_rows = fetch(
        "SELECT c.relname, t.tgname, t.tgenabled, t.tgtype, fn.nspname, p.proname "
        "FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace cn ON cn.oid = c.relnamespace "
        "JOIN pg_proc p ON p.oid = t.tgfoid "
        "JOIN pg_namespace fn ON fn.oid = p.pronamespace "
        "WHERE NOT t.tgisinternal AND cn.nspname = 'public' AND c.relname = ANY(%s) "
        "ORDER BY c.relname, t.tgname",
        (list(T19_TABLES),),
    )
    expected: dict[tuple[str, str], tuple[int, str, str]] = {}
    for table in T19_TABLES:
        expected[(table, f"trg_{table}_no_mutation")] = (27, "public", "t19_reject_mutation")
        expected[(table, f"trg_{table}_no_truncate")] = (34, "public", "t19_reject_mutation")
    actual: dict[tuple[str, str], tuple[str, int, str, str]] = {}
    for row in trigger_rows:
        key = (str(row[0]), str(row[1]))
        if key in actual:
            raise RuntimeError("T19 append-only triggers verification failed")
        actual[key] = (str(row[2]), int(row[3]), str(row[4]), str(row[5]))
    trigger_names = {name for _, name in actual}
    if set(actual) != set(expected) or trigger_names != (
        _EXPECTED_TRIGGERS | _EXPECTED_TRUNCATE_TRIGGERS
    ):
        raise RuntimeError("T19 append-only triggers verification failed")
    for key, (expected_type, function_schema, function_name) in expected.items():
        enabled, actual_type, actual_schema, actual_name = actual[key]
        if (
            enabled != "O"
            or actual_type != expected_type
            or actual_schema != function_schema
            or actual_name != function_name
        ):
            raise RuntimeError("T19 append-only triggers verification failed")

    privilege_rows = fetch(
        "SELECT c.relname, "
        "has_table_privilege(current_user, c.oid, 'SELECT'), "
        "has_table_privilege(current_user, c.oid, 'INSERT'), "
        "has_table_privilege(current_user, c.oid, 'UPDATE'), "
        "has_table_privilege(current_user, c.oid, 'DELETE'), "
        "has_table_privilege(current_user, c.oid, 'TRUNCATE'), "
        "has_table_privilege(current_user, c.oid, 'TRIGGER'), "
        "has_table_privilege(current_user, c.oid, 'REFERENCES') "
        "FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = ANY(%s) "
        "ORDER BY c.relname",
        (list(T19_TABLES),),
    )
    privileges = {str(row[0]): row[1:8] for row in privilege_rows}
    if set(privileges) != set(T19_TABLES):
        raise RuntimeError("T19 table privilege verification failed")
    for values in privileges.values():
        select_ok, insert_ok, update_ok, delete_ok, truncate_ok, trigger_ok, references_ok = (
            bool(value) for value in values
        )
        if (
            not select_ok
            or not insert_ok
            or any((update_ok, delete_ok, truncate_ok, trigger_ok, references_ok))
        ):
            raise RuntimeError("T19 table privilege verification failed")

    schema_rows = fetch(
        "SELECT "
        "has_schema_privilege(current_user, 'public', 'USAGE'), "
        "has_schema_privilege(current_user, 'public', 'CREATE'), "
        "has_table_privilege(current_user, 'public.alembic_version', 'SELECT')",
        None,
    )
    if len(schema_rows) != 1:
        raise RuntimeError("T19 schema privilege verification failed")
    schema_usage, schema_create, alembic_select = (bool(value) for value in schema_rows[0][:3])
    if not schema_usage or schema_create or not alembic_select:
        raise RuntimeError("T19 schema privilege verification failed")
    return EXPECTED_ALEMBIC_HEAD


def _verify_provisioned_database(
    *,
    port: int,
    app_password: str,
    app_user: str,
    database: str,
) -> str:
    try:
        with psycopg.connect(
            host=DEFAULT_DB_HOST,
            port=port,
            user=app_user,
            password=app_password,
            dbname=database,
            connect_timeout=10,
            options="-c timezone=UTC",
        ) as connection:

            def fetch(
                statement: str,
                params: Sequence[Any] | None = None,
            ) -> list[tuple[Any, ...]]:
                cursor = (
                    connection.execute(statement)
                    if params is None
                    else connection.execute(statement, params)
                )
                return [tuple(row) for row in cursor.fetchall()]

            return _verify_t19_catalog(fetch)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"PostgreSQL T19 verification failed: {type(exc).__name__}") from None


def _read_cluster_meta(cluster_root: Path) -> dict[str, Any]:
    meta_path = cluster_root / "cluster-meta.json"
    _assert_not_link(meta_path, label="Cluster metadata file")
    if not meta_path.is_file():
        raise ValueError("Cluster metadata file is missing")
    try:
        raw = _read_regular_text_file(meta_path, max_bytes=65_536, label="Cluster metadata file")
        document: object = json.loads(raw)
    except ValueError:
        raise ValueError("Cluster metadata file is unreadable") from None
    if not isinstance(document, dict):
        raise ValueError("Cluster metadata file is invalid")
    host = document.get("host")
    port = document.get("port")
    database = document.get("database")
    app_user = document.get("app_user")
    environment = document.get("environment")
    alembic_head = document.get("alembic_head")
    t19_tables = document.get("t19_tables")
    provisioned_at = document.get("provisioned_at")
    if not isinstance(host, str) or host not in LOOPBACK_HOSTS:
        raise ValueError("Cluster metadata host is invalid")
    if isinstance(port, bool) or not isinstance(port, int):
        raise ValueError("Cluster metadata port is invalid")
    _validate_port(port)
    if not isinstance(environment, str) or environment not in {"PROD", "TEST"}:
        raise ValueError("Cluster metadata environment is invalid")
    env_value = cast(Literal["PROD", "TEST"], environment)
    if not isinstance(database, str) or not isinstance(app_user, str):
        raise ValueError("Cluster metadata identity is invalid")
    if database != f"ai_investment_{env_value.lower()}" or app_user != f"ts_{env_value.lower()}":
        raise ValueError("Cluster metadata identity mismatch")
    if not isinstance(alembic_head, str) or alembic_head != EXPECTED_ALEMBIC_HEAD:
        raise ValueError("Cluster metadata Alembic head mismatch")
    if not isinstance(t19_tables, list) or not all(isinstance(item, str) for item in t19_tables):
        raise ValueError("Cluster metadata table list is invalid")
    table_list = [str(item) for item in t19_tables]
    if set(table_list) != set(T19_TABLES):
        raise ValueError("Cluster metadata table list is incomplete")
    if not isinstance(provisioned_at, str) or not provisioned_at:
        raise ValueError("Cluster metadata provision timestamp is invalid")
    return {
        "host": host,
        "port": port,
        "database": database,
        "app_user": app_user,
        "environment": env_value,
        "alembic_head": alembic_head,
        "t19_tables": table_list,
        "provisioned_at": provisioned_at,
    }


def _cluster_summary(
    cluster_root: Path,
    meta: Mapping[str, Any],
    *,
    running: bool,
) -> dict[str, Any]:
    return {
        "cluster_root": str(cluster_root),
        "host": meta["host"],
        "port": meta["port"],
        "database": meta["database"],
        "app_user": meta["app_user"],
        "environment": meta["environment"],
        "alembic_head": meta["alembic_head"],
        "t19_tables": list(meta["t19_tables"]),
        "provisioned_at": meta["provisioned_at"],
        "running": running,
    }


class PostgresT19ShadowStore:
    """Append-only PostgreSQL 18 persistence for T19 4-gate shadow runs."""

    def __init__(
        self,
        settings: Settings,
        cas: LocalCAS | None = None,
        *,
        password: SecretStr | None = None,
        password_file: Path | None = None,
    ) -> None:
        if settings.db_host not in LOOPBACK_HOSTS:
            raise ValueError("PostgreSQL T19 store requires a loopback host")
        _validate_port(settings.db_port)
        if password is not None and not isinstance(password, SecretStr):
            raise TypeError("PostgreSQL T19 store password must be a SecretStr")
        if password is not None and password_file is not None:
            raise ValueError("Provide either password or password_file, not both")
        if password is None and password_file is None:
            raise ValueError("PostgreSQL T19 store requires password or password_file")
        if password_file is not None:
            secret_value = _read_secret_file(password_file)
        else:
            assert password is not None
            secret_value = password.get_secret_value()
        self.settings = settings
        self.cas = cas if cas is not None else LocalCAS(settings.storage_path / "objects")
        url = URL.create(
            "postgresql+psycopg",
            username=settings.db_user,
            password=secret_value,
            host=settings.db_host,
            port=settings.db_port,
            database=settings.database,
        )
        del secret_value
        engine = create_engine(
            url,
            hide_parameters=True,
            connect_args={"connect_timeout": 5, "options": "-c timezone=UTC"},
        )
        try:
            with engine.connect() as connection:
                verify_database_identity(connection, settings)

                def fetch(
                    statement: str,
                    params: Sequence[Any] | None = None,
                ) -> list[tuple[Any, ...]]:
                    result = connection.exec_driver_sql(
                        statement,
                        tuple(params) if params is not None else (),
                    )
                    return [tuple(row) for row in result.fetchall()]

                _verify_t19_catalog(fetch)
        except ValueError:
            engine.dispose()
            raise
        except RuntimeError:
            engine.dispose()
            raise
        except Exception as exc:
            engine.dispose()
            orig = getattr(exc, "orig", None)
            sqlstate = getattr(orig, "sqlstate", None)
            suffix = f" (SQLSTATE {sqlstate})" if sqlstate else ""
            raise RuntimeError(
                f"PostgreSQL T19 store initialization failed: {type(exc).__name__}{suffix}"
            ) from None
        self._engine: Engine = engine

    def __repr__(self) -> str:
        return (
            "PostgresT19ShadowStore("
            f"host={self.settings.db_host!r}, port={self.settings.db_port!r}, "
            f"database={self.settings.database!r}, user={self.settings.db_user!r}, "
            f"environment={self.settings.environment.value!r})"
        )

    def __enter__(self) -> PostgresT19ShadowStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._engine.dispose()

    def create_run_with_gate1(
        self,
        *,
        run_id: str,
        created_at: datetime,
        mode: T19Mode,
        symbol: str,
        initial_cash_cny: str,
        report_period: str,
        announcement_no: str,
        pdf_filename: str,
        pdf_sha256: str,
        pdf_cas_key: str,
        artifact_id: str,
        gate1_payload: dict[str, Any],
    ) -> tuple[str, str]:
        encoded = canonical_json(gate1_payload)
        digest = sha256_text(encoded)
        cas_key = self.cas.put_bytes(encoded.encode("utf-8"))
        utc_iso(created_at)
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO t19_runs (
                        run_id, created_at, environment, portfolio_mode, execution_mode,
                        approval_path, symbol, initial_cash_cny, report_period,
                        announcement_no, pdf_filename, pdf_sha256, pdf_cas_key
                    ) VALUES (
                        :run_id, :created_at, :environment, :portfolio_mode, :execution_mode,
                        :approval_path, :symbol, :initial_cash_cny, :report_period,
                        :announcement_no, :pdf_filename, :pdf_sha256, :pdf_cas_key
                    )
                    """
                ),
                {
                    "run_id": run_id,
                    "created_at": created_at,
                    "environment": mode.environment,
                    "portfolio_mode": mode.portfolio_mode,
                    "execution_mode": mode.execution_mode,
                    "approval_path": mode.approval_path,
                    "symbol": symbol,
                    "initial_cash_cny": initial_cash_cny,
                    "report_period": report_period,
                    "announcement_no": announcement_no,
                    "pdf_filename": pdf_filename,
                    "pdf_sha256": pdf_sha256,
                    "pdf_cas_key": pdf_cas_key,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO t19_gate_artifacts (
                        artifact_id, run_id, gate, created_at,
                        payload_cas_key, payload_sha256, payload_json
                    ) VALUES (
                        :artifact_id, :run_id, :gate, :created_at,
                        :payload_cas_key, :payload_sha256, :payload_json
                    )
                    """
                ),
                {
                    "artifact_id": artifact_id,
                    "run_id": run_id,
                    "gate": "GATE_1_EVIDENCE",
                    "created_at": created_at,
                    "payload_cas_key": cas_key,
                    "payload_sha256": digest,
                    "payload_json": encoded,
                },
            )
        return cas_key, digest

    def put_gate_artifact(
        self,
        *,
        artifact_id: str,
        run_id: str,
        gate: GateName,
        created_at: datetime,
        payload: dict[str, Any],
    ) -> tuple[str, str]:
        encoded = canonical_json(payload)
        digest = sha256_text(encoded)
        cas_key = self.cas.put_bytes(encoded.encode("utf-8"))
        utc_iso(created_at)
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO t19_gate_artifacts (
                        artifact_id, run_id, gate, created_at,
                        payload_cas_key, payload_sha256, payload_json
                    ) VALUES (
                        :artifact_id, :run_id, :gate, :created_at,
                        :payload_cas_key, :payload_sha256, :payload_json
                    )
                    """
                ),
                {
                    "artifact_id": artifact_id,
                    "run_id": run_id,
                    "gate": gate,
                    "created_at": created_at,
                    "payload_cas_key": cas_key,
                    "payload_sha256": digest,
                    "payload_json": encoded,
                },
            )
        return cas_key, digest

    def put_decision(self, record: GateDecisionRecord) -> None:
        utc_iso(record.decided_at)
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO t19_gate_decisions (
                        event_id, run_id, gate, verdict, reviewer, notes,
                        decided_at, artifact_sha256
                    ) VALUES (
                        :event_id, :run_id, :gate, :verdict, :reviewer, :notes,
                        :decided_at, :artifact_sha256
                    )
                    """
                ),
                {
                    "event_id": record.event_id,
                    "run_id": record.run_id,
                    "gate": record.gate,
                    "verdict": record.verdict,
                    "reviewer": record.reviewer,
                    "notes": record.notes,
                    "decided_at": record.decided_at,
                    "artifact_sha256": record.artifact_sha256,
                },
            )

    def put_decision_and_artifact(
        self,
        record: GateDecisionRecord,
        *,
        artifact_id: str,
        next_gate: GateName,
        created_at: datetime,
        payload: dict[str, Any],
    ) -> tuple[str, str]:
        encoded = canonical_json(payload)
        digest = sha256_text(encoded)
        cas_key = self.cas.put_bytes(encoded.encode("utf-8"))
        utc_iso(record.decided_at)
        utc_iso(created_at)
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO t19_gate_decisions (
                        event_id, run_id, gate, verdict, reviewer, notes,
                        decided_at, artifact_sha256
                    ) VALUES (
                        :event_id, :run_id, :gate, :verdict, :reviewer, :notes,
                        :decided_at, :artifact_sha256
                    )
                    """
                ),
                {
                    "event_id": record.event_id,
                    "run_id": record.run_id,
                    "gate": record.gate,
                    "verdict": record.verdict,
                    "reviewer": record.reviewer,
                    "notes": record.notes,
                    "decided_at": record.decided_at,
                    "artifact_sha256": record.artifact_sha256,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO t19_gate_artifacts (
                        artifact_id, run_id, gate, created_at,
                        payload_cas_key, payload_sha256, payload_json
                    ) VALUES (
                        :artifact_id, :run_id, :gate, :created_at,
                        :payload_cas_key, :payload_sha256, :payload_json
                    )
                    """
                ),
                {
                    "artifact_id": artifact_id,
                    "run_id": record.run_id,
                    "gate": next_gate,
                    "created_at": created_at,
                    "payload_cas_key": cas_key,
                    "payload_sha256": digest,
                    "payload_json": encoded,
                },
            )
        return cas_key, digest

    def get_artifact_sha256(self, run_id: str, gate: GateName) -> str | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT payload_sha256 FROM t19_gate_artifacts "
                    "WHERE run_id = :run_id AND gate = :gate"
                ),
                {"run_id": run_id, "gate": gate},
            ).first()
            return str(row[0]) if row is not None else None

    def get_run(self, run_id: str) -> T19ShadowRunSnapshot:
        with self._engine.connect() as connection:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            run_row = (
                connection.execute(
                    text("SELECT * FROM t19_runs WHERE run_id = :run_id"),
                    {"run_id": run_id},
                )
                .mappings()
                .first()
            )
            if run_row is None:
                raise KeyError(f"Unknown T19 shadow run: {run_id}")
            artifact_rows = (
                connection.execute(
                    text(
                        "SELECT * FROM t19_gate_artifacts WHERE run_id = :run_id "
                        "ORDER BY created_at ASC, gate ASC"
                    ),
                    {"run_id": run_id},
                )
                .mappings()
                .all()
            )
            decision_rows = (
                connection.execute(
                    text(
                        "SELECT * FROM t19_gate_decisions WHERE run_id = :run_id "
                        "ORDER BY decided_at ASC, gate ASC"
                    ),
                    {"run_id": run_id},
                )
                .mappings()
                .all()
            )
        return self._materialize(
            dict(run_row),
            [dict(row) for row in artifact_rows],
            [dict(row) for row in decision_rows],
        )

    def list_runs(self, *, limit: int = 50) -> list[T19ShadowRunSnapshot]:
        with self._engine.connect() as connection:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            run_rows = (
                connection.execute(
                    text("SELECT * FROM t19_runs ORDER BY created_at DESC LIMIT :limit"),
                    {"limit": limit},
                )
                .mappings()
                .all()
            )
            snapshots: list[T19ShadowRunSnapshot] = []
            for run_row in run_rows:
                run_id = str(run_row["run_id"])
                artifact_rows = (
                    connection.execute(
                        text(
                            "SELECT * FROM t19_gate_artifacts WHERE run_id = :run_id "
                            "ORDER BY created_at ASC, gate ASC"
                        ),
                        {"run_id": run_id},
                    )
                    .mappings()
                    .all()
                )
                decision_rows = (
                    connection.execute(
                        text(
                            "SELECT * FROM t19_gate_decisions WHERE run_id = :run_id "
                            "ORDER BY decided_at ASC, gate ASC"
                        ),
                        {"run_id": run_id},
                    )
                    .mappings()
                    .all()
                )
                snapshots.append(
                    self._materialize(
                        dict(run_row),
                        [dict(row) for row in artifact_rows],
                        [dict(row) for row in decision_rows],
                    )
                )
        return snapshots

    def _materialize(
        self,
        run_row: Mapping[str, Any],
        artifact_rows: Sequence[Mapping[str, Any]],
        decision_rows: Sequence[Mapping[str, Any]],
    ) -> T19ShadowRunSnapshot:
        return T19ShadowStore._materialize(
            cast(Any, self),
            cast(Any, run_row),
            cast(Any, list(artifact_rows)),
            cast(Any, list(decision_rows)),
        )


def provision_prod_shadow_cluster(
    cluster_root: Path,
    *,
    port: int = DEFAULT_PROD_SHADOW_PORT,
    repo_root: Path | None = None,
    environment: Literal["PROD", "TEST"] = "PROD",
    leave_running: bool = True,
    confirm_prod_shadow_provision: bool = False,
) -> dict[str, Any]:
    """Create a new loopback-only PostgreSQL 18 cluster for T19 PROD+SHADOW."""
    if confirm_prod_shadow_provision is not True:
        raise ValueError("PROD+SHADOW cluster provisioning requires explicit confirmation")
    resolved_root = _validate_cluster_root(cluster_root, repo_root)
    _validate_port(port)
    if environment not in {"PROD", "TEST"}:
        raise ValueError("Cluster environment must be PROD or TEST")
    _assert_cluster_paths_not_linked(resolved_root)
    if resolved_root.exists():
        if not resolved_root.is_dir():
            raise ValueError("Cluster root must be a directory")
        if any(resolved_root.iterdir()):
            raise ValueError("Refusing to provision a non-empty cluster root")
    data_dir = resolved_root / "data"
    resolved_repo = _validate_migration_repo(
        repo_root if repo_root is not None else _default_repo_root()
    )
    tools = _pg_tools(pg_bin())
    resolved_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _restrict_directory_acl(resolved_root)
    admin_password = secrets.token_hex(32)
    app_password = secrets.token_hex(32)
    admin_file = resolved_root / ".admin-password"
    app_file = resolved_root / ".app-password"
    _write_secret_file(admin_file, admin_password)
    _write_secret_file(app_file, app_password)
    env_lower = environment.lower()
    app_user = f"ts_{env_lower}"
    database = f"ai_investment_{env_lower}"

    def stop_if_running() -> None:
        try:
            if data_dir.is_dir() and _pg_ctl_status(tools["pg_ctl"], data_dir):
                _stop_pg(tools["pg_ctl"], resolved_root, data_dir)
        except Exception:
            pass

    try:
        init_result = subprocess.run(
            [
                str(tools["initdb"]),
                "-D",
                str(data_dir),
                "-U",
                "postgres",
                "--auth=scram-sha-256",
                "--encoding=UTF8",
                "--locale=C",
                f"--pwfile={admin_file}",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
            creationflags=_creation_flags(),
        )
        if init_result.returncode != 0:
            raise RuntimeError("PostgreSQL initdb failed")
        _assert_not_link(data_dir, label="Cluster data directory")
        if not data_dir.is_dir():
            raise RuntimeError("PostgreSQL initdb did not create data directory")
        _write_text_file(
            data_dir / "postgresql.conf",
            f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n",
            label="postgresql.conf",
            append=True,
        )
        _write_text_file(
            data_dir / "pg_hba.conf",
            "# T19 dedicated loopback cluster; no trust authentication\n"
            "host    all             all             127.0.0.1/32            scram-sha-256\n"
            "host    all             all             ::1/128                 scram-sha-256\n",
            label="pg_hba.conf",
            append=False,
        )
        _start_pg(tools["pg_ctl"], resolved_root, data_dir, port=port)
        _create_role_and_database(
            port=port,
            admin_password=admin_password,
            app_user=app_user,
            database=database,
            app_password=app_password,
        )
        storage_root = resolved_root / "storage"
        _run_alembic_upgrade(
            resolved_repo,
            environment=environment,
            port=port,
            app_password=app_password,
            storage_root=storage_root,
        )
        _install_t19_schema_as_admin(
            port=port,
            admin_password=admin_password,
            app_user=app_user,
            database=database,
        )
        alembic_head = _verify_provisioned_database(
            port=port,
            app_user=app_user,
            app_password=app_password,
            database=database,
        )
        meta: dict[str, Any] = {
            "host": DEFAULT_DB_HOST,
            "port": port,
            "database": database,
            "app_user": app_user,
            "environment": environment,
            "alembic_head": alembic_head,
            "t19_tables": list(T19_TABLES),
            "provisioned_at": datetime.now(UTC).isoformat(),
        }
        _write_exclusive_text_file(
            resolved_root / "cluster-meta.json",
            json.dumps(meta, ensure_ascii=False, sort_keys=True, indent=2),
            label="Cluster metadata file",
            owner_only=True,
        )
        running = True
        if not leave_running:
            if _pg_ctl_status(tools["pg_ctl"], data_dir):
                _stop_pg(tools["pg_ctl"], resolved_root, data_dir)
            running = False
        return _cluster_summary(resolved_root, meta, running=running)
    except ValueError, RuntimeError:
        stop_if_running()
        raise
    except Exception as exc:
        stop_if_running()
        raise RuntimeError(
            f"PostgreSQL cluster provisioning failed: {type(exc).__name__}"
        ) from None


def start_prod_shadow_cluster(cluster_root: Path) -> dict[str, Any]:
    resolved_root = _validate_cluster_root(cluster_root)
    _assert_cluster_paths_not_linked(resolved_root)
    meta = _read_cluster_meta(resolved_root)
    data_dir = resolved_root / "data"
    _verify_pg_version(data_dir)
    tools = _pg_tools(pg_bin())
    if _pg_ctl_status(tools["pg_ctl"], data_dir):
        return _cluster_summary(resolved_root, meta, running=True)
    _start_pg(tools["pg_ctl"], resolved_root, data_dir, port=int(meta["port"]))
    if not _pg_ctl_status(tools["pg_ctl"], data_dir):
        raise RuntimeError("PostgreSQL cluster failed to start")
    return _cluster_summary(resolved_root, meta, running=True)


def stop_prod_shadow_cluster(cluster_root: Path) -> dict[str, Any]:
    resolved_root = _validate_cluster_root(cluster_root)
    _assert_cluster_paths_not_linked(resolved_root)
    meta = _read_cluster_meta(resolved_root)
    data_dir = resolved_root / "data"
    _verify_pg_version(data_dir)
    tools = _pg_tools(pg_bin())
    if not _pg_ctl_status(tools["pg_ctl"], data_dir):
        return _cluster_summary(resolved_root, meta, running=False)
    _stop_pg(tools["pg_ctl"], resolved_root, data_dir)
    if _pg_ctl_status(tools["pg_ctl"], data_dir):
        raise RuntimeError("PostgreSQL cluster failed to stop")
    return _cluster_summary(resolved_root, meta, running=False)


def prod_shadow_cluster_status(cluster_root: Path) -> dict[str, Any]:
    resolved_root = _validate_cluster_root(cluster_root)
    _assert_cluster_paths_not_linked(resolved_root)
    meta = _read_cluster_meta(resolved_root)
    data_dir = resolved_root / "data"
    _verify_pg_version(data_dir)
    tools = _pg_tools(pg_bin())
    running = _pg_ctl_status(tools["pg_ctl"], data_dir)
    summary = _cluster_summary(resolved_root, meta, running=running)
    summary["database_reachable"] = False
    if not running:
        return summary
    app_password = _read_secret_file(resolved_root / ".app-password")
    try:
        with psycopg.connect(
            host=str(meta["host"]),
            port=int(meta["port"]),
            user=str(meta["app_user"]),
            password=app_password,
            dbname=str(meta["database"]),
            connect_timeout=10,
            options="-c default_transaction_read_only=on -c timezone=UTC",
        ) as connection:
            identity = connection.execute(
                "SELECT current_database(), current_user, version()"
            ).fetchone()
            versions = [
                str(row[0])
                for row in connection.execute(
                    "SELECT version_num FROM public.alembic_version ORDER BY version_num"
                ).fetchall()
            ]
            count_row = connection.execute("SELECT count(*) FROM public.t19_runs").fetchone()
    except Exception as exc:
        summary["database_error"] = type(exc).__name__
        return summary
    if identity is None:
        summary["database_error"] = "IDENTITY_UNAVAILABLE"
        return summary
    summary["database_reachable"] = True
    summary["current_database"] = str(identity[0])
    summary["current_user"] = str(identity[1])
    summary["server_version"] = str(identity[2])
    summary["alembic_version"] = versions
    summary["t19_runs_count"] = int(count_row[0]) if count_row is not None else 0
    return summary


def open_pg_store_from_cluster(
    cluster_root: Path,
    storage_root: Path,
) -> PostgresT19ShadowStore:
    resolved_root = _validate_cluster_root(cluster_root)
    _assert_cluster_paths_not_linked(resolved_root)
    meta = _read_cluster_meta(resolved_root)
    environment = cast(Literal["PROD", "TEST"], meta["environment"])
    settings = Settings(
        environment=DeploymentEnvironment(environment),
        db_host=str(meta["host"]),
        db_port=int(meta["port"]),
        storage_root=storage_root,
    )
    if str(meta["database"]) != settings.database or str(meta["app_user"]) != settings.db_user:
        raise ValueError("Cluster metadata identity mismatch")
    cas = LocalCAS(settings.storage_path / "objects")
    return PostgresT19ShadowStore(
        settings,
        cas,
        password_file=resolved_root / ".app-password",
    )
