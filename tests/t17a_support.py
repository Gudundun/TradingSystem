"""T17-A TEST runtime support: one explicit, disposable PostgreSQL cluster.

This module never falls back to the shared T04/T05 provider. A cluster is
created only below the already-authorized task runtime root, always with
``--test-only``, and only its own ``pg_ctl`` process is stopped by the fixture.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

SOURCE_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = Path(r"D:\TradingSystem_Development\T17-A-runtime-20261031")
EXPECTED_DATABASE = "ai_investment_test"
EXPECTED_ROLE = "ts_test"


class ClusterError(RuntimeError):
    """The cluster cannot be created or identified without widening TEST scope."""


def _protected_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    return dict(os.environ if environ is None else environ)


def _runner_temp(environment: Mapping[str, str]) -> Path:
    raw = environment.get("RUNNER_TEMP")
    if raw is None or not raw.strip():
        raise ClusterError("RUNNER_TEMP is required")
    root = Path(raw)
    if not root.is_absolute():
        raise ClusterError("RUNNER_TEMP must be absolute")
    if root.is_symlink() or root.is_junction():
        raise ClusterError("RUNNER_TEMP cannot be a link")
    try:
        resolved = root.resolve(strict=True)
    except OSError as exc:
        raise ClusterError("RUNNER_TEMP must exist") from exc
    if not resolved.is_dir():
        raise ClusterError("RUNNER_TEMP must be a directory")
    return resolved


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _authorized_runtime_root(environment: Mapping[str, str], platform: str | None = None) -> Path:
    """Accept only the fixed Windows root or an explicit safe CI root on Linux."""
    root = _runner_temp(environment)
    current = os.name if platform is None else platform
    if current == "nt":
        authorized = RUNTIME_ROOT.resolve(strict=True)
        if root != authorized:
            raise ClusterError("RUNNER_TEMP must be the authorized T17-A runtime root")
    elif current == "posix":
        _check_source_separation(root)
    else:
        raise ClusterError("Unsupported platform for T17-A runtime root")
    return root


def _check_source_separation(root: Path) -> None:
    source = SOURCE_ROOT.resolve()
    if _inside(root, source) or _inside(source, root):
        raise ClusterError("T17-A runtime and source checkout must be separate")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def pg_bin(environment: Mapping[str, str]) -> Path:
    """Resolve the real PG18 tools; never silently choose a different major."""
    explicit = environment.get("TS_T05_PG_BIN")
    if explicit:
        path = Path(explicit)
    else:
        path = (
            Path.home() / ".local/share/tradingsystem-t01/binaries/pgsql/bin"
            if os.name == "nt"
            else Path("/usr/lib/postgresql/18/bin")
        )
    if not path.is_absolute() or not path.is_dir():
        raise ClusterError("PG18 bin directory unavailable")
    executable = "postgres.exe" if os.name == "nt" else "postgres"
    try:
        result = subprocess.run(
            [str(path / executable), "--version"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClusterError("PG18 tools cannot be executed") from exc
    if "PostgreSQL) 18." not in result.stdout:
        raise ClusterError("PostgreSQL 18 is required")
    return path


def _safe_process(args: list[str], environment: Mapping[str, str]) -> str:
    result = subprocess.run(
        args,
        env=dict(environment),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    password = environment.get("TS_DB_PASSWORD", "")
    output = result.stdout + result.stderr
    if password and password in output:
        raise ClusterError("Protected runtime value appeared in process output")
    if result.returncode:
        raise ClusterError("Runtime command failed: " + " ".join(Path(arg).name for arg in args))
    return output


def migrate(environment: Mapping[str, str], revision: str = "head") -> None:
    """Run the project migration entry point in this explicitly seeded environment."""
    _safe_process(
        [sys.executable, "-m", "alembic", "upgrade", revision],
        environment,
    )


def _load_environment(root: Path) -> dict[str, str]:
    path = root / ".test.env"
    if not path.is_file() or path.is_symlink():
        raise ClusterError("Provisioner did not create the private TEST environment")
    values = dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())
    if values.get("TS_ENVIRONMENT") != "TEST":
        raise ClusterError("Only TEST environment is permitted")
    if values.get("TS_STORAGE_ROOT") and not _inside(
        Path(values["TS_STORAGE_ROOT"]).resolve(), root
    ):
        raise ClusterError("Storage root must remain inside the new cluster directory")
    return values


def _health(environment: Mapping[str, str]) -> None:
    code = """
import json
from trading_system.platform.config import load_settings
from trading_system.platform.health import check_health
from trading_system.platform.secrets import EnvironmentSecrets
print(json.dumps(check_health(load_settings(), EnvironmentSecrets())))
"""
    output = _safe_process([sys.executable, "-c", code], environment)
    value = json.loads(output.splitlines()[-1])
    if not value.get("ok"):
        raise ClusterError("TEST cluster health failed")


def _identity(environment: Mapping[str, str]) -> None:
    code = """
import json
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets
from sqlalchemy import text
settings = load_settings()
engine = open_engine(settings, EnvironmentSecrets())
try:
    with engine.connect() as c:
        rows = c.execute(text("SELECT current_database(),current_user")).one()
        print(json.dumps({"database": rows[0], "role": rows[1]}))
finally:
    engine.dispose()
"""
    output = _safe_process([sys.executable, "-c", code], environment)
    value = json.loads(output.splitlines()[-1])
    if tuple(value.values()) != (EXPECTED_DATABASE, EXPECTED_ROLE):
        raise ClusterError("Provisioned application identity is not TEST")


def _dev_absence(bin_dir: Path, environment: Mapping[str, str], port: str) -> None:
    admin = Path(environment["TS_T05_ADMIN_PASSWORD_FILE"])
    if not admin.is_file() or admin.is_symlink():
        raise ClusterError("Provisioner admin identity file unavailable")
    code = """
import json, sys
import psycopg
password = open(sys.argv[1], encoding="utf-8").read()
with psycopg.connect(host="127.0.0.1", port=int(sys.argv[2]), user="ts_bootstrap_admin",
                     password=password, dbname="postgres") as c:
    print(json.dumps({
        "dev_database": c.execute(
            "SELECT count(*) FROM pg_database WHERE datname='ai_investment_dev'"
        ).fetchone()[0],
        "dev_role": c.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname='ts_dev'"
        ).fetchone()[0],
    }))
"""
    output = _safe_process([sys.executable, "-c", code, str(admin), port], environment)
    value = json.loads(output.splitlines()[-1])
    if value != {"dev_database": 0, "dev_role": 0}:
        raise ClusterError("DEV resources exist in a TEST-only cluster")


def _stop(root: Path, bin_dir: Path, environment: Mapping[str, str]) -> None:
    executable = "pg_ctl.exe" if os.name == "nt" else "pg_ctl"
    _safe_process(
        [str(bin_dir / executable), "-D", str(root / "cluster"), "-m", "fast", "-w", "stop"],
        environment,
    )


def _provision_test_cluster(
    root: Path, bin_dir: Path, environment: Mapping[str, str]
) -> dict[str, str]:
    port = _free_port()
    script = (SOURCE_ROOT / "scripts" / "provision_postgres.py").resolve()
    if not script.is_file() or script.is_symlink():
        raise ClusterError("PostgreSQL TEST provisioner is unavailable")
    _safe_process(
        [
            sys.executable,
            str(script),
            "--root",
            str(root),
            "--port",
            str(port),
            "--bin-dir",
            str(bin_dir),
            "--test-only",
        ],
        environment,
    )
    injected = _load_environment(root)
    child = {
        **environment,
        **injected,
        "RUNNER_TEMP": str(root.parent),
        "TS_T05_ADMIN_PASSWORD_FILE": str(root / ".admin-password"),
        "PYTEST_ADDOPTS": "",
    }
    _identity(child)
    _dev_absence(bin_dir, child, str(port))
    return child


@contextmanager
def cluster(revision: str = "head") -> Iterator[dict[str, str]]:
    """Provision one dedicated TEST cluster, migrate it, and return its full env."""
    environment = _protected_environment()
    parent = _authorized_runtime_root(environment)
    identity = uuid4()
    root = parent / ("cluster-" + str(identity))
    if root.exists():
        raise ClusterError("Refusing an existing cluster path")
    # The existing provisioner requires a non-existent root and creates it
    # exactly once. A random UUID reserves a new path without pre-creating it.
    _check_source_separation(root)
    bin_dir = pg_bin(environment)
    try:
        child = _provision_test_cluster(root, bin_dir, environment)
        migrate(child, revision)
        # The migration compatibility test deliberately stops at 0021 before
        # exercising the new wait migration. Health is required only after the
        # complete head schema has been applied.
        if revision == "head":
            _health(child)
        yield child
    except BaseException:
        # Keep the complete cluster and logs; stop only the process started here.
        if (root / "cluster").is_dir():
            try:
                stop_environment = {
                    **environment,
                    "TS_DB_PASSWORD": "",
                    "TS_T05_ADMIN_PASSWORD_FILE": str(root / ".admin-password"),
                }
                _stop(root, bin_dir, stop_environment)
            except ClusterError:
                pass
        raise
    else:
        _stop(root, bin_dir, child)


__all__ = ["ClusterError", "cluster", "migrate", "pg_bin"]
