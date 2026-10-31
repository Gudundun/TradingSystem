"""Create a NEW loopback-only, user-owned PostgreSQL 18 DEV/TEST instance.

Never attach to or modify an existing cluster. No OS service or admin elevation.
Secrets are generated privately under a restricted external runtime directory.
"""

import argparse
import getpass
import os
import secrets
import subprocess
import sys
from pathlib import Path

import psycopg
from psycopg import sql
from pydantic import SecretStr

from trading_system.platform.secrets import SecretRedactor


def startup_diagnostics(root: Path, passwords: tuple[str, ...], detail: str = "") -> None:
    """Only called before role creation; never print credential files or raw errors."""
    redactor = SecretRedactor(tuple(SecretStr(value) for value in passwords))
    if detail:
        print(redactor.redact(detail))
    for name in ("pg_ctl.log", "postgres.log"):
        file = root / name
        if file.is_file():
            tail = "\n".join(file.read_text(encoding="utf-8", errors="replace").splitlines()[-30:])
            print(f"POSTGRES_STARTUP_DIAGNOSTIC {name}")
            print(redactor.redact(tail))


def provision(bin_dir: Path, root: Path, port: int, *, test_only: bool = False) -> None:
    root = root.resolve()
    checkout = Path(__file__).resolve().parents[1]
    if root == checkout or checkout in root.parents:
        raise ValueError("Runtime must be outside source checkout")
    if root.exists():
        raise ValueError("Refusing existing runtime root; use a new empty path")
    root.mkdir(parents=True, mode=0o700)
    if os.name == "nt":
        subprocess.run(
            ["icacls", str(root), "/inheritance:r", "/grant:r", f"{getpass.getuser()}:(OI)(CI)F"],
            check=True,
            capture_output=True,
        )
    executable = ".exe" if os.name == "nt" else ""
    admin_password = secrets.token_urlsafe(36)
    environments = ("test",) if test_only else ("dev", "test")
    credentials = {env: secrets.token_urlsafe(36) for env in environments}
    admin_file = root / ".admin-password"
    admin_file.write_text(admin_password, encoding="utf-8")
    admin_file.chmod(0o600)
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW
    else:
        flags = 0
    initialized = subprocess.run(
        [
            str(bin_dir / f"initdb{executable}"),
            "-D",
            str(root / "cluster"),
            "-U",
            "ts_bootstrap_admin",
            "--pwfile",
            str(admin_file),
            "--auth=scram-sha-256",
            "--encoding=UTF8",
            "--locale=C",
        ],
        check=False,
        capture_output=True,
        creationflags=flags,
    )
    protected = (admin_password, *credentials.values())
    if initialized.returncode:
        startup_diagnostics(
            root,
            protected,
            (initialized.stdout + initialized.stderr).decode("utf-8", errors="replace"),
        )
        raise RuntimeError("PostgreSQL initdb failed")
    with (root / "cluster" / "postgresql.conf").open("a", encoding="utf-8") as stream:
        # All bootstrap clients use loopback TCP. Distribution builds may default
        # Unix sockets to a system-owned directory unavailable to an ordinary user.
        stream.write(
            f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n"
        )
    # Windows server descendants inherit PIPE handles after pg_ctl exits.
    # A file prevents communicate() waiting forever for their inherited handles.
    with (root / "pg_ctl.log").open("w", encoding="utf-8") as control_log:
        started = subprocess.run(
            [
                str(bin_dir / f"pg_ctl{executable}"),
                "-D",
                str(root / "cluster"),
                "-l",
                str(root / "postgres.log"),
                "-w",
                "start",
            ],
            check=False,
            stdout=control_log,
            stderr=control_log,
            creationflags=flags,
        )
    if started.returncode:
        startup_diagnostics(root, protected)
        raise RuntimeError("PostgreSQL pg_ctl start failed")
    with psycopg.connect(
        host="127.0.0.1",
        port=port,
        user="ts_bootstrap_admin",
        password=admin_password,
        dbname="postgres",
        autocommit=True,
    ) as connection:
        if connection.execute("SHOW unix_socket_directories").fetchone() != ("",):
            raise ValueError("Bootstrap requires loopback TCP without Unix sockets")
        for env, password in credentials.items():
            role = f"ts_{env}"
            database = f"ai_investment_{env}"
            connection.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role),
                    sql.Literal(password),
                )
            )
            connection.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(database),
                    sql.Identifier(role),
                )
            )
            connection.execute(
                sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(database),
                )
            )
            connection.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(database),
                    sql.Identifier(role),
                )
            )
            file = root / f".{env}.env"
            file.write_text(
                f"TS_ENVIRONMENT={env.upper()}\nTS_DB_HOST=127.0.0.1\nTS_DB_PORT={port}\n"
                f"TS_DB_PASSWORD={password}\nTS_STORAGE_ROOT={root / 'storage'}\n",
                encoding="utf-8",
            )
            file.chmod(0o600)
        # Block public access to all maintenance DBs too.
        for database in ("postgres", "template1"):
            connection.execute(
                sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(database),
                )
            )
    if test_only:
        # Do not create DEV and then remove it: this mode never provisions it.
        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            user="ts_bootstrap_admin",
            password=admin_password,
            dbname="postgres",
            autocommit=True,
        ) as connection:
            no_dev_db = connection.execute(
                "SELECT count(*) FROM pg_database WHERE datname='ai_investment_dev'"
            ).fetchone() == (0,)
            no_dev_role = connection.execute(
                "SELECT count(*) FROM pg_roles WHERE rolname='ts_dev'"
            ).fetchone() == (0,)
            if not no_dev_db or not no_dev_role:
                raise ValueError("TEST-only isolation verification failed")
        print("PostgreSQL TEST provisioned; DEV database and role absent")
        return
    for env, password in credentials.items():
        other = "test" if env == "dev" else "dev"
        try:
            with psycopg.connect(
                host="127.0.0.1",
                port=port,
                user=f"ts_{env}",
                password=password,
                dbname=f"ai_investment_{other}",
                connect_timeout=3,
            ):
                raise ValueError("Cross-environment connection was unexpectedly allowed")
        except psycopg.OperationalError as exc:
            # libpq connection failures may not expose a structured SQLSTATE.
            # Locale C is fixed at initdb; inspect the message without printing it.
            if exc.sqlstate != "42501" and "permission denied for database" not in str(exc):
                raise ValueError("Cross-environment refusal could not be verified") from None
    print("PostgreSQL DEV/TEST provisioned; DEV->TEST and TEST->DEV denied by PostgreSQL")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=55432)
    parser.add_argument("--test-only", action="store_true")
    args = parser.parse_args()
    try:
        provision(args.bin_dir.resolve(), args.root, args.port, test_only=args.test_only)
    except Exception as exc:
        # Never echo driver exceptions/SQL containing generated credentials.
        raise SystemExit(f"Provisioning failed: {type(exc).__name__}; runtime preserved") from None


if __name__ == "__main__":
    main()
