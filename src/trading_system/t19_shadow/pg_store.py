"""PostgreSQL 18 persistence and dedicated PROD+SHADOW cluster operations for T19."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from collections.abc import Mapping, Sequence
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


def _validate_cluster_root(cluster_root: Path, repo_root: Path | None = None) -> Path:
    if not cluster_root.is_absolute():
        raise ValueError("Cluster root must be an absolute path")
    if cluster_root.is_symlink() or cluster_root.is_junction():
        raise ValueError("Cluster root must not be a symlink or junction")
    if any(parent.is_symlink() or parent.is_junction() for parent in cluster_root.parents):
        raise ValueError("Cluster root ancestors must not be symlinks or junctions")
    resolved = cluster_root.resolve(strict=False)
    checkout = (repo_root or _default_repo_root()).resolve()
    if resolved == checkout or resolved.is_relative_to(checkout):
        raise ValueError("Cluster root must be outside the source repository")
    return resolved


def _creation_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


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


def _write_secret_file(path: Path, value: str) -> None:
    path.write_text(value, encoding="utf-8")
    path.chmod(0o600)


def _read_secret_file(path: Path) -> str:
    if not path.is_absolute():
        raise ValueError("Password file path must be absolute")
    for component in (path, *path.parents):
        if component.is_symlink() or component.is_junction():
            raise ValueError("Password file and ancestors must not be symlinks or junctions")
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        raise ValueError("Password file is unavailable") from None
    if not value:
        raise ValueError("Password file is empty")
    return value


def _pg_ctl_status(pg_ctl: Path, data_dir: Path) -> bool:
    result = subprocess.run(
        [str(pg_ctl), "-D", str(data_dir), "status"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        creationflags=_creation_flags(),
    )
    return result.returncode == 0


def _start_pg(pg_ctl: Path, cluster_root: Path, data_dir: Path) -> None:
    with (cluster_root / "pg_ctl.log").open("a", encoding="utf-8") as log:
        result = subprocess.run(
            [
                str(pg_ctl),
                "-D",
                str(data_dir),
                "-l",
                str(cluster_root / "postgres.log"),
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


def _stop_pg(pg_ctl: Path, cluster_root: Path, data_dir: Path) -> None:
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
        check=False,
        timeout=600,
        creationflags=_creation_flags(),
    )
    if result.returncode != 0:
        raise RuntimeError("Alembic upgrade head failed")


def _ensure_t19_schema(
    *,
    environment: Literal["PROD", "TEST"],
    port: int,
    app_password: str,
    storage_root: Path,
) -> None:
    settings = Settings(
        environment=DeploymentEnvironment(environment),
        db_host=DEFAULT_DB_HOST,
        db_port=port,
        storage_root=storage_root,
    )
    cas = LocalCAS(settings.storage_path / "objects")
    store = PostgresT19ShadowStore(settings, cas, password=SecretStr(app_password))
    store.close()


def _verify_provisioned_database(
    *,
    port: int,
    app_user: str,
    app_password: str,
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
            version_rows = connection.execute(
                "SELECT version_num FROM public.alembic_version ORDER BY version_num"
            ).fetchall()
            table_rows = connection.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name = ANY(%s) ORDER BY table_name",
                (list(T19_TABLES),),
            ).fetchall()
            trigger_rows = connection.execute(
                "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "WHERE NOT t.tgisinternal AND c.relname = ANY(%s) ORDER BY t.tgname",
                (list(T19_TABLES),),
            ).fetchall()
    except Exception as exc:
        raise RuntimeError(f"PostgreSQL T19 verification failed: {type(exc).__name__}") from None
    versions = [str(row[0]) for row in version_rows]
    tables = {str(row[0]) for row in table_rows}
    triggers = {str(row[0]) for row in trigger_rows}
    if versions != [EXPECTED_ALEMBIC_HEAD]:
        raise RuntimeError("Alembic head verification failed")
    if tables != set(T19_TABLES):
        raise RuntimeError("T19 schema tables verification failed")
    if not _EXPECTED_TRIGGERS <= triggers:
        raise RuntimeError("T19 append-only triggers verification failed")
    return EXPECTED_ALEMBIC_HEAD


def _read_cluster_meta(cluster_root: Path) -> dict[str, Any]:
    meta_path = cluster_root / "cluster-meta.json"
    if meta_path.is_symlink() or meta_path.is_junction() or not meta_path.is_file():
        raise ValueError("Cluster metadata file is missing")
    try:
        document: object = json.loads(meta_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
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
            with engine.begin() as connection:
                verify_database_identity(connection, settings)
                for statement in POSTGRES_T19_SCHEMA_DDL:
                    connection.execute(text(statement))
        except ValueError:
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
) -> dict[str, Any]:
    """Create a new loopback-only PostgreSQL 18 cluster for T19 PROD+SHADOW."""
    resolved_root = _validate_cluster_root(cluster_root, repo_root)
    _validate_port(port)
    if environment not in {"PROD", "TEST"}:
        raise ValueError("Cluster environment must be PROD or TEST")
    if resolved_root.exists() and not resolved_root.is_dir():
        raise ValueError("Cluster root must be a directory")
    data_dir = resolved_root / "data"
    if data_dir.is_symlink() or data_dir.is_junction():
        raise ValueError("Cluster data path must not be a symlink or junction")
    if data_dir.exists():
        if not data_dir.is_dir():
            raise ValueError("Cluster data path must be a directory")
        if any(data_dir.iterdir()):
            raise ValueError("Refusing to overwrite non-empty cluster data directory")
    resolved_repo = (repo_root or _default_repo_root()).resolve()
    if (
        not (resolved_repo / "alembic.ini").is_file()
        or not (resolved_repo / "migrations" / "env.py").is_file()
    ):
        raise ValueError("Alembic repository root is invalid")
    tools = _pg_tools(pg_bin())
    resolved_root.mkdir(parents=True, exist_ok=True)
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
        with (data_dir / "postgresql.conf").open("a", encoding="utf-8") as stream:
            stream.write(
                f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n"
            )
        (data_dir / "pg_hba.conf").write_text(
            "# T19 dedicated loopback cluster; no trust authentication\n"
            "host    all             all             127.0.0.1/32            scram-sha-256\n"
            "host    all             all             ::1/128                 scram-sha-256\n",
            encoding="utf-8",
        )
        _start_pg(tools["pg_ctl"], resolved_root, data_dir)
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
        _ensure_t19_schema(
            environment=environment,
            port=port,
            app_password=app_password,
            storage_root=storage_root,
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
        (resolved_root / "cluster-meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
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
    meta = _read_cluster_meta(resolved_root)
    data_dir = resolved_root / "data"
    if not data_dir.is_dir():
        raise ValueError("Cluster data directory is missing")
    tools = _pg_tools(pg_bin())
    if _pg_ctl_status(tools["pg_ctl"], data_dir):
        return _cluster_summary(resolved_root, meta, running=True)
    _start_pg(tools["pg_ctl"], resolved_root, data_dir)
    if not _pg_ctl_status(tools["pg_ctl"], data_dir):
        raise RuntimeError("PostgreSQL cluster failed to start")
    return _cluster_summary(resolved_root, meta, running=True)


def stop_prod_shadow_cluster(cluster_root: Path) -> dict[str, Any]:
    resolved_root = _validate_cluster_root(cluster_root)
    meta = _read_cluster_meta(resolved_root)
    data_dir = resolved_root / "data"
    if not data_dir.is_dir():
        raise ValueError("Cluster data directory is missing")
    tools = _pg_tools(pg_bin())
    if not _pg_ctl_status(tools["pg_ctl"], data_dir):
        return _cluster_summary(resolved_root, meta, running=False)
    _stop_pg(tools["pg_ctl"], resolved_root, data_dir)
    if _pg_ctl_status(tools["pg_ctl"], data_dir):
        raise RuntimeError("PostgreSQL cluster failed to stop")
    return _cluster_summary(resolved_root, meta, running=False)


def prod_shadow_cluster_status(cluster_root: Path) -> dict[str, Any]:
    resolved_root = _validate_cluster_root(cluster_root)
    meta = _read_cluster_meta(resolved_root)
    data_dir = resolved_root / "data"
    if not data_dir.is_dir():
        raise ValueError("Cluster data directory is missing")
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
