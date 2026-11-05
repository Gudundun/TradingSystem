"""T18-A dedicated TEST runtime support: new clusters, real Owner data, no cleanup.

Every cluster is created below the fixed authorized runtime root with
``provision_postgres.py --test-only``.  Source data is produced only through
real Owner capabilities; this module never inserts Ledger/State rows itself.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL

from tests.test_nonzero_replanning_integration import Chain
from tests.test_pcr_integration import Harness as PlanHarness
from tests.test_research_integration import ACTOR, BUDGET, ResearchHarness
from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.approval.wait.infrastructure import WaitStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.approval_policy import METHOD as APPROVAL_METHOD
from trading_system.governance.approval_policy import ApprovalParameters
from trading_system.platform.cas import LocalCAS
from trading_system.platform.local_operator import local_principal
from trading_system.platform.recovery_contracts import (
    ADMIN_ROLE,
    EXPECTED_DATABASE,
    EXPECTED_ROLE,
    ensure_runtime_root,
    new_run_dir,
    source_dir,
    target_dir,
)
from trading_system.portfolio.accounting_contracts import DEFINITION as ACCOUNTING_DEF
from trading_system.portfolio.accounting_contracts import OPERATION as ACCOUNTING_OP
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.fill_delivery.infrastructure import FillDeliveryStore
from trading_system.workflow.infrastructure import PostgresRuntime

SOURCE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PG_BIN = (
    Path.home() / ".local/share/tradingsystem-t01/binaries/pgsql/bin"
    if os.name == "nt"
    else Path("/usr/lib/postgresql/18/bin")
)


class SupportError(RuntimeError):
    """The TEST runtime could not be created without widening the contract."""


def runtime_root() -> Path:
    return ensure_runtime_root(dict(os.environ))


def new_run() -> Path:
    return new_run_dir(runtime_root(), str(uuid4()))


def pg_bin() -> Path:
    raw = os.environ.get("TS_T05_PG_BIN")
    path = Path(raw) if raw else DEFAULT_PG_BIN
    if not path.is_absolute() or not path.is_dir():
        raise SupportError("PostgreSQL 18 bin directory is unavailable")
    executable = "postgres.exe" if os.name == "nt" else "postgres"
    result = subprocess.run(
        [str(path / executable), "--version"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if result.returncode or "PostgreSQL) 18." not in result.stdout:
        raise SupportError("PostgreSQL 18 is required")
    return path


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def port_free(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise SupportError(f"authorized port {port} is already in use") from exc


def _child_environment(injected: Mapping[str, str]) -> dict[str, str]:
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith(("TS_", "PG"))
    }
    environment.update(injected)
    environment["PYTEST_ADDOPTS"] = ""
    return environment


def provision(owner: Path, *, port: int | None, migrate: bool) -> dict[str, str]:
    """Create exactly one new TEST cluster through the supported CLI path."""
    if owner.exists():
        raise SupportError("owner directory must be new")
    from trading_system.platform.recovery import provision_owner

    if owner.name == "source":
        run_dir, kind, case_id = owner.parent, "source", None
    elif owner.parent.name == "targets":
        run_dir, kind, case_id = owner.parent.parent, "target", owner.name
    else:
        raise SupportError("owner directory is outside the T18-A layout")
    provision_owner(
        run_dir,
        kind,
        case_id,
        pg_bin_path=pg_bin(),
        port=port,
        migrate=migrate,
    )
    return dict(
        line.split("=", 1)
        for line in (owner / ".test.env").read_text(encoding="utf-8").splitlines()
    )


def stop_cluster(owner: Path, values: Mapping[str, str]) -> None:
    if not (owner / "cluster" / "postmaster.pid").is_file():
        return
    binary = pg_bin()
    executable = "pg_ctl.exe" if os.name == "nt" else "pg_ctl"
    environment = _child_environment(
        {**values, "TS_T05_ADMIN_PASSWORD_FILE": str(owner / ".admin-password")}
    )
    result = subprocess.run(
        [str(binary / executable), "-D", str(owner / "cluster"), "-m", "fast", "-w", "stop"],
        cwd=SOURCE_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if result.returncode:
        raise SupportError("TEST cluster could not be stopped")


def engine_for(values: Mapping[str, str], *, user: str = EXPECTED_ROLE) -> Engine:
    url = URL.create(
        "postgresql+psycopg",
        username=user,
        password=values["TS_DB_PASSWORD"],
        host=values["TS_DB_HOST"],
        port=int(values["TS_DB_PORT"]),
        database=EXPECTED_DATABASE,
    )
    return create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})


@contextmanager
def applied_environment(values: Mapping[str, str]) -> Iterator[None]:
    saved: dict[str, str | None] = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            os.environ[key] = value
        yield
    finally:
        for key, saved_value in saved.items():
            if saved_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = saved_value


def waiting_case(research: ResearchHarness) -> dict[str, Any]:
    plans = PlanHarness(research)
    command, _ = plans.command()
    plan = plans.finish(plans.admit(command))
    policy_store = ApprovalPolicyStore(research.engine, research.cas, "TEST", research.redactor)
    approvals = ApprovalStore(
        research.engine,
        research.cas,
        "TEST",
        plans.cap,
        policy_store,
        research.redactor,
    )
    version = str(uuid4())
    policy_store.register(
        version,
        ApprovalParameters.model_validate(
            {
                "provenance": "SYNTHETIC_TEST",
                "declaration": "ADOPTED_T13_TEST_PERMISSIONS_NOT_REAL_AUTHORITY",
                "local_principal": local_principal(),
                "auto_allowlist": (),
            }
        ),
        method=APPROVAL_METHOD,
        **ACTOR,
    )
    policy_store.approve_test(version, **ACTOR)
    head = policy_store.head()
    assert head is not None
    policy = policy_store.activate_test(version, expected_generation=head.generation, **ACTOR)
    display = approvals.displays.display(plan["plan_ref"], lambda _value: None)["display_ref"]
    wait = {
        "contract_version": "approval.human-wait@1",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "wait_id": str(uuid4()),
        "path": "HUMAN",
        "approval_contract_version": "approval.decide@1",
        "plan_ref": plan["plan_ref"],
        "action_ref": plan["actions"][0]["action_ref"],
        "state_ref": plan["state_ref"],
        "policy_snapshot_ref": policy,
        "display_ref": display,
    }
    store = WaitStore(approvals)
    status = store.submit(wait)
    if status["state"] != "WAITING":
        raise SupportError("synthetic wait did not remain WAITING")
    return {"wait_id": wait["wait_id"], "plan_ref": plan["plan_ref"]}


def delivery_store(research: ResearchHarness, chain: Chain) -> FillDeliveryStore:
    runtime = PostgresRuntime(
        research.engine,
        "TEST",
        definitions=frozenset({ACCOUNTING_DEF}),
        fixed_test_time=True,
        capabilities={ACCOUNTING_OP: chain.accounting},
    )
    return FillDeliveryStore(research.engine, "TEST", chain.fills, chain.accounting, runtime)


def generate_source(values: Mapping[str, str], run: Path) -> dict[str, Any]:
    """Create Genesis, two BUYs, WAITING, deliveries and one non-terminal Attempt."""
    engine = engine_for(values)
    cas = LocalCAS(Path(values["TS_STORAGE_ROOT"]) / "test" / "objects")
    patcher = pytest.MonkeyPatch()
    try:
        with applied_environment(values):
            research = ResearchHarness(engine, cas)
            chain = Chain(research, patcher, "AUTO")
            fills: list[dict[str, Any]] = []
            states: list[dict[str, Any]] = []
            chain.new_plan(0, 0)
            chain.approve()
            fill = chain.buy()
            fills.append(fill)
            states.append(chain.book(fill, 0)["state"])
            chain.new_plan(1, 1)
            chain.approve()
            fill = chain.buy()
            fills.append(fill)
            states.append(chain.book(fill, 1)["state"])

            waits = waiting_case(research)

            deliveries = delivery_store(research, chain)
            policy = ExecutionPolicy(3, 600, 30, 0)
            acked_id = deliveries.intake(str(fills[0]["completion_id"]), policy, chain.now)
            acked = deliveries.advance(acked_id, chain.now + timedelta(seconds=1))
            pending_id = deliveries.intake(
                str(fills[1]["completion_id"]), policy, chain.now + timedelta(seconds=2)
            )
            if acked["state"] != "ACKED":
                raise SupportError("synthetic delivery was not acknowledged")

            runtime = PostgresRuntime(engine, "TEST")
            unknown = runtime.admit(str(uuid4()), 7, ExecutionPolicy(2, 600, 60, 0), chain.now)
            claim = runtime.claim(unknown, chain.now)
            if claim is None:
                raise SupportError("synthetic Attempt could not be claimed")

            with engine.connect() as connection:
                summary = {
                    "waiting": connection.scalar(
                        text(
                            "SELECT count(*) FROM approval.wait_requests w "
                            "WHERE NOT EXISTS (SELECT 1 FROM approval.wait_closures c "
                            "WHERE c.wait_id=w.id)"
                        )
                    ),
                    "running_attempts": connection.scalar(
                        text("SELECT count(*) FROM workflow.attempts WHERE state='RUNNING'")
                    ),
                    "fills": connection.scalar(text("SELECT count(*) FROM execution.fills")),
                    "deliveries": connection.scalar(
                        text("SELECT count(*) FROM platform.fill_deliveries")
                    ),
                    "acks": connection.scalar(
                        text("SELECT count(*) FROM platform.fill_delivery_acks")
                    ),
                    "accounting_states": connection.scalar(
                        text("SELECT count(*) FROM portfolio.accounting_states")
                    ),
                }
            if int(summary["waiting"] or 0) < 1 or int(summary["running_attempts"] or 0) < 1:
                raise SupportError("required WAITING/Attempt state was not generated")
            if int(summary["fills"] or 0) != 2 or int(summary["acks"] or 0) != 1:
                raise SupportError("synthetic Fill/delivery counts are unexpected")
            return {
                **summary,
                "wait_id": waits["wait_id"],
                "acked_delivery": acked_id,
                "pending_delivery": pending_id,
                "fills": [str(item["completion_id"]) for item in fills],
                "states": [state["state_ref"] for state in states],
                "run_dir": str(run),
                "port": values["TS_DB_PORT"],
            }
    finally:
        patcher.undo()
        engine.dispose()


@dataclass(frozen=True)
class StartedWorker:
    process: subprocess.Popen[str]
    directory: Path
    result_path: Path


def start_worker(
    run: Path,
    *,
    operation: str,
    set_id: str,
    case_id: str | None = None,
    fault: str = "NONE",
    label: str,
) -> StartedWorker:
    directory = run / "evidence" / str(uuid4())
    directory.mkdir(mode=0o700, parents=True)
    packet = directory / f"packet-{label}.json"
    receipt = directory / f"result-{label}.json"
    packet.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "operation": operation,
                "run_dir": str(run),
                "set_id": set_id,
                "case_id": case_id,
                "fault": fault,
                "receipt_path": str(receipt),
            }
        ),
        encoding="utf-8",
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.t18a_worker", "--packet", str(packet)],
        cwd=SOURCE_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return StartedWorker(process, directory, receipt)


def finish_worker(
    started: StartedWorker, *, timeout: float = 1800
) -> subprocess.CompletedProcess[str]:
    try:
        stdout, stderr = started.process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        started.process.kill()
        started.process.communicate(timeout=30)
        raise SupportError("worker did not finish within the bounded wait") from None
    result = subprocess.CompletedProcess(
        started.process.args, started.process.returncode, stdout, stderr
    )
    (started.directory / "process.json").write_text(
        json.dumps(
            {
                "exit": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "receipt": str(started.result_path),
            }
        ),
        encoding="utf-8",
    )
    return result


def wait_sync_ready(run: Path, boundary: str, timeout: float = 120.0) -> Path:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for path in (run / "evidence").rglob("sync-ready.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except OSError, ValueError:
                continue
            if value.get("boundary") == boundary:
                return path.parent
        time.sleep(0.05)
    raise SupportError("worker did not reach the test lock handshake")


def release_sync(directory: Path) -> None:
    (directory / "sync-go.json").write_text("{}", encoding="utf-8")


def worker_run(
    run: Path,
    *,
    operation: str,
    set_id: str,
    case_id: str | None = None,
    fault: str = "NONE",
    label: str,
) -> subprocess.CompletedProcess[str]:
    directory = run / "evidence" / str(uuid4())
    directory.mkdir(mode=0o700, parents=True)
    packet = directory / f"packet-{label}.json"
    receipt = directory / f"result-{label}.json"
    packet.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "operation": operation,
                "run_dir": str(run),
                "set_id": set_id,
                "case_id": case_id,
                "fault": fault,
                "receipt_path": str(receipt),
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "tests.t18a_worker", "--packet", str(packet)],
        cwd=SOURCE_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=1800,
    )
    (directory / f"process-{label}.json").write_text(
        json.dumps(
            {
                "exit": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "packet": str(packet),
                "receipt": str(receipt),
            }
        ),
        encoding="utf-8",
    )
    return result


def cli_run(
    *arguments: str, environment: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    executable = Path(sys.executable).parent / ("system.exe" if os.name == "nt" else "system")
    if not executable.is_file():
        raise SupportError("installed system entry point is unavailable")
    return subprocess.run(
        [str(executable), *arguments],
        cwd=SOURCE_ROOT,
        env=dict(os.environ if environment is None else environment),
        capture_output=True,
        text=True,
        check=False,
        timeout=1800,
    )


def latest_rejection(run: Path) -> Path | None:
    files = sorted(
        (run / "evidence").rglob("rejection.json"),
        key=lambda path: path.stat().st_mtime,
    )
    return files[-1] if files else None


def latest_child_start(run: Path, boundary: str) -> dict[str, Any] | None:
    """Return the newest child identity written by this run's fault worker."""
    files = sorted(
        (run / "evidence").rglob("child-start.json"),
        key=lambda path: path.stat().st_mtime,
    )
    for path in reversed(files):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        except ValueError:
            continue
        if value.get("boundary") == boundary:
            return dict(value)
    return None


def wait_child_start(run: Path, boundary: str, timeout: float = 120.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = latest_child_start(run, boundary)
        if value is not None:
            return value
        time.sleep(0.05)
    raise SupportError("fault child identity was not written within the bounded wait")


def read_child_start(directory: Path) -> dict[str, Any] | None:
    """Read and shape-check the child identity in this operation's evidence."""
    path = directory / "child-start.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    child_pid = value.get("child_pid")
    token = value.get("child_start_token")
    tool = value.get("tool")
    if (
        not isinstance(child_pid, int)
        or not isinstance(token, str)
        or not token
        or not isinstance(tool, str)
        or not tool
    ):
        return None
    return dict(value)


def owned_child_identity(
    marker: Mapping[str, Any] | None, sync_directory: Path
) -> dict[str, Any] | None:
    """Prefer a complete marker, but never trust a corrupt one for cleanup."""
    if isinstance(marker, Mapping):
        summary = marker.get("summary")
        if isinstance(summary, Mapping):
            child_pid = summary.get("child_pid")
            token = summary.get("child_start_token")
            tool = summary.get("tool")
            if (
                isinstance(child_pid, int)
                and isinstance(token, str)
                and token
                and isinstance(tool, str)
                and tool
            ):
                return {
                    "child_pid": child_pid,
                    "child_start_token": token,
                    "tool": tool,
                }
    return read_child_start(sync_directory)


def latest_verify_receipt(run: Path) -> Path | None:
    files = sorted(
        (run / "evidence").rglob("verify-receipt.json"),
        key=lambda path: path.stat().st_mtime,
    )
    return files[-1] if files else None


def boundary_files(run: Path, *, operation_id: str | None = None) -> list[Path]:
    directory = run / "evidence"
    if not directory.is_dir():
        return []
    files = sorted(directory.rglob("boundary-*.json"))
    if operation_id is None:
        return files
    return [path for path in files if operation_id in str(path)]


def directories(run: Path, name: str) -> list[Path]:
    path = run / name
    if not path.is_dir():
        return []
    return sorted(item for item in path.iterdir() if item.is_dir())


def source_environment(run: Path) -> dict[str, str]:
    path = source_dir(run) / ".test.env"
    if path.is_file():
        return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())
    return dict(
        line.split("=", 1)
        for line in (source_dir(run) / "test.env").read_text(encoding="utf-8").splitlines()
    )


def target_environment(run: Path, case_id: str) -> dict[str, str]:
    owner = target_dir(run, case_id)
    path = owner / ".test.env" if (owner / ".test.env").is_file() else owner / "test.env"
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())


def admin_password(owner: Path) -> str:
    return (owner / ".admin-password").read_text(encoding="utf-8").strip()


def make_junction(link: Path, target: Path) -> None:
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if result.returncode:
            raise SupportError("junction could not be created")
    else:
        os.symlink(target, link, target_is_directory=True)


@contextmanager
def external_lock(
    values: Mapping[str, str],
    owner: Path,
    statements: list[str],
) -> Iterator[None]:
    """Hold a real lock in the test parent across the worker lifetime."""
    connection = psycopg.connect(
        host=values["TS_DB_HOST"],
        port=int(values["TS_DB_PORT"]),
        user="ts_bootstrap_admin",
        password=admin_password(owner),
        dbname=EXPECTED_DATABASE,
        autocommit=False,
        application_name="t18a-test-lock",
    )
    try:
        connection.execute("BEGIN")
        for statement in statements:
            connection.execute(statement)
        yield
    finally:
        connection.rollback()
        connection.close()


def _parse_proc_stat(raw: str) -> tuple[str, str] | None:
    """Return (PRESENT|EXITED, starttime) from a Linux /proc stat line."""
    try:
        fields = raw.rsplit(")", 1)[1].split()
    except IndexError:
        return None
    if len(fields) <= 19:
        return None
    state = fields[0]
    token = fields[19]
    if state in {"Z", "X", "x"}:
        return ("EXITED", token)
    return ("PRESENT", token)


def _posix_process_identity(
    pid: int, proc_root: Path = Path("/proc")
) -> tuple[str, str | None, str | None] | None:
    proc = proc_root / str(pid)
    if not proc.exists():
        return ("ABSENT", None, None)
    try:
        name = (proc / "comm").read_text(encoding="utf-8").strip().lower()
        raw = (proc / "stat").read_text(encoding="utf-8")
    except FileNotFoundError:
        return ("ABSENT", None, None)
    except OSError:
        return None
    parsed = _parse_proc_stat(raw)
    if parsed is None:
        return None
    state, token = parsed
    return (state, name, token)


def process_identity(pid: int) -> tuple[str, str | None, str | None] | None:
    """Return PRESENT, EXITED (zombie/dead), ABSENT, or None when unknown.

    EXITED means the process cannot execute again but may not yet be reaped.
    None means the identity query failed, timed out, or was unparseable.
    Callers must treat it as UNKNOWN, not as a confirmed exit.
    """
    if os.name == "nt":
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "try { $p=Get-CimInstance Win32_Process -Filter "
                f"'ProcessId={pid}' -ErrorAction Stop; if ($p) "
                "{ 'PRESENT|' + $p.Name + '|' + "
                "([datetime]$p.CreationDate).ToUniversalTime().Ticks } "
                "else { 'ABSENT' } } "
                "catch { 'ERROR|' + $_.Exception.GetType().Name }",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if result.returncode != 0:
            return None
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if not lines:
            return None
        line = lines[-1]
        if line.startswith("ERROR|"):
            return None
        if line == "ABSENT":
            if result.stderr.strip():
                return None
            return ("ABSENT", None, None)
        parts = line.split("|", 2)
        if len(parts) != 3 or parts[0] != "PRESENT" or not parts[2].isdigit():
            return None
        return ("PRESENT", parts[1].lower(), parts[2])
    return _posix_process_identity(pid)


def process_name(pid: int) -> str | None:
    state = process_identity(pid)
    return state[1] if state is not None and state[0] == "PRESENT" else None


def process_start_token(pid: int) -> str | None:
    state = process_identity(pid)
    return state[2] if state is not None and state[0] == "PRESENT" else None


def terminate_child(pid: int, expected_name: str, start_token: str | None = None) -> bool:
    state = process_identity(pid)
    if state is None or state[0] != "PRESENT" or state[1] is None:
        return False
    if expected_name.lower() not in state[1]:
        return False
    if start_token is not None and state[2] != start_token:
        return False
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    else:
        import signal

        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    return True


def terminate_and_wait(
    pid: int,
    expected_name: str,
    start_token: str | None = None,
    timeout: float = 30.0,
) -> bool:
    """Terminate only a confirmed child, then prove it is gone.

    CONFIRMED_GONE and DIFFERENT_LIFECYCLE are safe terminal answers.  An
    unknown identity query raises instead of returning a false success.
    """
    try:
        state = process_identity(pid)
    except Exception as exc:
        raise SupportError("process identity query failed") from exc
    if state is None:
        raise SupportError("process identity is unknown")
    if state[0] in {"ABSENT", "EXITED"}:
        return True
    if state[1] is None or expected_name.lower() not in state[1]:
        return True
    if start_token is not None:
        if state[2] is None:
            raise SupportError("process lifecycle token is unknown")
        if state[2] != start_token:
            return True
    if not terminate_child(pid, expected_name, start_token):
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            current = process_identity(pid)
        except Exception as exc:
            raise SupportError("process identity query failed") from exc
        if current is None:
            raise SupportError("process identity became unknown")
        if current[0] in {"ABSENT", "EXITED"}:
            return True
        if current[1] is None or expected_name.lower() not in current[1]:
            return True
        if start_token is not None and current[2] != start_token:
            return True
        time.sleep(0.05)
    raise SupportError("terminated child did not exit within the bounded wait")


class BackendProbe:
    """Reusable prepared probe that stays safe under a parent catalog lock."""

    def __init__(self, values: Mapping[str, str], owner: Path, application_name: str) -> None:
        if application_name not in {"t18a-pg-dump", "t18a-pg-restore"}:
            raise SupportError("unknown probe application name")
        self.application_name = application_name
        self.connection = psycopg.connect(
            host=values["TS_DB_HOST"],
            port=int(values["TS_DB_PORT"]),
            user=ADMIN_ROLE,
            password=admin_password(owner),
            dbname=EXPECTED_DATABASE,
            autocommit=True,
            application_name="t18a-backend-probe",
            connect_timeout=5,
        )
        datid_row = self.connection.execute(
            "SELECT oid FROM pg_database WHERE datname = current_database()"
        ).fetchone()
        if datid_row is None:
            raise SupportError("current database identity is unavailable")
        self.datid = int(datid_row[0])
        self.connection.execute("SET statement_timeout = '10s'")
        self.connection.execute(
            "PREPARE t18a_backend_probe AS SELECT 1 FROM pg_stat_get_activity(NULL) "
            f"WHERE application_name = '{application_name}'"
        )
        self.connection.execute(
            "PREPARE t18a_backend_identity AS SELECT pid, datid, "
            "backend_start, xact_start, application_name "
            "FROM pg_stat_get_activity(NULL) "
            f"WHERE application_name = '{application_name}'"
        )
        self.connection.execute(
            "PREPARE t18a_terminate AS SELECT pg_terminate_backend($1::int, 5000)"
        )

    def present(self) -> bool:
        try:
            return self.connection.execute("EXECUTE t18a_backend_probe").fetchone() is not None
        except Exception as exc:
            raise SupportError("backend probe failed") from exc

    def identities(self) -> list[dict[str, Any]]:
        try:
            cursor = self.connection.execute("EXECUTE t18a_backend_identity")
            columns = [description.name for description in (cursor.description or [])]
            return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
        except Exception as exc:
            raise SupportError("backend identity probe failed") from exc

    def backend_pid(self) -> int | None:
        rows = self.identities()
        if not rows:
            return None
        if len(rows) != 1:
            raise SupportError("backend identity is ambiguous")
        return int(rows[0]["pid"])

    @staticmethod
    def _time(value: Any) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        return datetime.fromisoformat(str(value))

    def terminate(
        self,
        backend_pid: int | None = None,
        backend_start: str | None = None,
        xact_start: str | None = None,
    ) -> bool:
        rows = self.identities()
        if not rows:
            return True
        if backend_pid is None:
            if len(rows) != 1:
                raise SupportError("backend identity is ambiguous")
            row = rows[0]
        else:
            matched = [row for row in rows if int(row["pid"]) == backend_pid]
            if not matched:
                return True
            if len(matched) != 1:
                raise SupportError("backend identity is ambiguous")
            row = matched[0]
        if int(row["datid"]) != self.datid or str(row["application_name"]) != self.application_name:
            raise SupportError("backend database/application identity mismatch")
        if backend_start is not None:
            expected = self._time(backend_start)
            actual = self._time(row["backend_start"])
            if expected is None or actual is None or actual != expected:
                raise SupportError("backend lifecycle identity mismatch")
        if xact_start is not None:
            expected = self._time(xact_start)
            actual = self._time(row["xact_start"])
            if expected is None or actual is None or actual != expected:
                raise SupportError("backend transaction identity mismatch")
        try:
            result = self.connection.execute(
                f"EXECUTE t18a_terminate ({int(row['pid'])})"
            ).fetchone()
        except Exception as exc:
            raise SupportError("backend termination failed") from exc
        return bool(result is not None and result[0])

    def wait_absent(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.present():
                return
            time.sleep(0.05)
        raise SupportError("backend remained present before lock release")

    def close(self) -> None:
        self.connection.close()


@contextmanager
def backend_probe(
    values: Mapping[str, str], owner: Path, application_name: str
) -> Iterator[BackendProbe]:
    probe = BackendProbe(values, owner, application_name)
    try:
        yield probe
    finally:
        probe.close()


def terminate_application_backend(
    values: Mapping[str, str], owner: Path, application_name: str
) -> None:
    """Terminate exactly one current backend of this operation's application."""
    engine = admin_engine(values, owner)
    try:
        with engine.connect() as connection:
            connection.execute(text("SET statement_timeout = '5s'"))
            rows = connection.execute(
                text(
                    "SELECT pid FROM pg_stat_activity "
                    "WHERE application_name=:name AND datname=current_database()"
                ),
                {"name": application_name},
            ).fetchall()
        if len(rows) != 1:
            raise SupportError("application backend identity is not unique")
        pid = int(rows[0][0])
        with engine.connect() as connection:
            connection.execute(text("SET statement_timeout = '10s'"))
            connection.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid})
    finally:
        engine.dispose()


def backend_state(values: Mapping[str, str], owner: Path, backend_pid: int) -> tuple[int, int, int]:
    """Return (matching backend count, prepared xacts, locks) after a fault."""
    engine = admin_engine(values, owner)
    try:
        with engine.connect() as connection:
            connection.execute(text("SET statement_timeout = '2s'"))
            present = int(
                connection.scalar(
                    text("SELECT count(*) FROM pg_stat_activity WHERE pid=:pid"),
                    {"pid": backend_pid},
                )
            )
            prepared = int(connection.scalar(text("SELECT count(*) FROM pg_prepared_xacts")))
            locks = int(
                connection.scalar(
                    text("SELECT count(*) FROM pg_locks WHERE pid=:pid"),
                    {"pid": backend_pid},
                )
            )
            return present, prepared, locks
    finally:
        engine.dispose()


def wait_backend_gone(
    values: Mapping[str, str],
    owner: Path,
    backend_pid: int,
    timeout: float = 30.0,
) -> tuple[int, int, int]:
    """Wait boundedly for the owned backend, its locks and prepared xacts to end."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = backend_state(values, owner, backend_pid)
        if state == (0, 0, 0):
            return state
        time.sleep(0.05)
    raise SupportError("backend did not reach its final state within the bounded wait")


def wait_application_backend_gone(
    values: Mapping[str, str],
    owner: Path,
    application_name: str,
    timeout: float = 30.0,
) -> int:
    """Wait boundedly until no backend of this operation's application remains."""
    engine = admin_engine(values, owner)
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with engine.connect() as connection:
                connection.execute(text("SET statement_timeout = '2s'"))
                count = int(
                    connection.scalar(
                        text("SELECT count(*) FROM pg_stat_activity WHERE application_name=:name"),
                        {"name": application_name},
                    )
                )
            if count == 0:
                return count
            time.sleep(0.05)
        raise SupportError("application backend did not disappear within the bounded wait")
    finally:
        engine.dispose()


def login_denied(values: Mapping[str, str]) -> bool:
    try:
        with psycopg.connect(
            host=values["TS_DB_HOST"],
            port=int(values["TS_DB_PORT"]),
            user=EXPECTED_ROLE,
            password=values["TS_DB_PASSWORD"],
            dbname=EXPECTED_DATABASE,
            connect_timeout=3,
        ):
            return False
    except psycopg.OperationalError:
        return True


def relation_exists(values: Mapping[str, str], owner: Path, name: str) -> bool:
    engine = admin_engine(values, owner)
    try:
        with engine.connect() as connection:
            return connection.scalar(text("SELECT to_regclass(:name)"), {"name": name}) is not None
    finally:
        engine.dispose()


def admin_engine(values: Mapping[str, str], owner: Path) -> Engine:
    url = URL.create(
        "postgresql+psycopg",
        username=ADMIN_ROLE,
        password=admin_password(owner),
        host=values["TS_DB_HOST"],
        port=int(values["TS_DB_PORT"]),
        database=EXPECTED_DATABASE,
    )
    return create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})


def verify_credentials(target: Path) -> dict[str, str]:
    files = sorted((target / "control").glob("verify-role-*.json"))
    if not files:
        raise SupportError("verify role control file is missing")
    return dict(json.loads(files[-1].read_text(encoding="utf-8")))


def copy_set(run: Path, source_set: str, new_set: str) -> Path:
    import shutil

    source = run / "sets" / source_set
    target = run / "sets" / new_set
    if target.exists():
        raise SupportError("copied set path must be new")
    shutil.copytree(source, target)
    return target


def clone_set(run: Path, source_set: str, new_set: str) -> Path:
    """Copy a set and bind the copy to its own new set identity."""
    from trading_system.platform.recovery_contracts import (
        CompletionMarker,
        document_digest,
        load_completion,
        load_manifest,
        write_json_new,
    )

    target = copy_set(run, source_set, new_set)
    manifest = load_manifest(target / "manifest.json")
    completion = load_completion(target / "completion.json", manifest)
    updated = manifest.model_copy(update={"set_id": new_set, "manifest_sha256": "0" * 64})
    updated = updated.model_copy(
        update={"manifest_sha256": document_digest(updated, exclude="manifest_sha256")}
    )
    (target / "manifest.json").unlink()
    write_json_new(target / "manifest.json", updated)
    new_completion = CompletionMarker(
        recovery_set_version="t18a.recovery-set@1",
        set_id=new_set,
        operation_id=completion.operation_id,
        manifest_sha256=updated.manifest_sha256,
        completed_at=completion.completed_at,
        publish_stage=completion.publish_stage,
    )
    (target / "completion.json").unlink()
    write_json_new(target / "completion.json", new_completion)
    return target


def clear_source_isolation(run: Path) -> None:
    """Test-only recovery of source CAS write access after a hard-exit fault."""
    root = source_dir(run) / "storage" / "test" / "objects"
    if os.name == "nt":
        user = os.environ.get("USERNAME") or os.environ.get("USER")
        if not user:
            raise SupportError("local OS user is unavailable")
        subprocess.run(
            ["icacls", str(root), "/remove:d", user, "/T", "/C", "/Q"],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    else:
        for path in [root, *root.rglob("*")]:
            if path.is_dir():
                path.chmod(path.stat().st_mode | 0o200)
            elif path.is_file():
                path.chmod(path.stat().st_mode | 0o200)


def secrets_for_run(run: Path) -> list[str]:
    values: list[str] = []
    for path in (source_dir(run) / ".test.env", source_dir(run) / "test.env"):
        if path.is_file():
            values.extend(
                line.split("=", 1)[1]
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.startswith("TS_DB_PASSWORD=")
            )
    files: list[Path] = [source_dir(run) / ".admin-password"]
    if (run / "control").is_dir():
        files.extend(sorted((run / "control").glob("*.json")))
    if (run / "targets").is_dir():
        files.extend(sorted((run / "targets").glob("*/control/*.json")))
        files.extend(sorted((run / "targets").glob("*/.admin-password")))
    for path in files:
        if path.is_file():
            if path.suffix == ".json":
                value = json.loads(path.read_text(encoding="utf-8")).get("password")
                if value:
                    values.append(str(value))
            else:
                value = path.read_text(encoding="utf-8").strip()
                if value:
                    values.append(value)
    return values


def database_identity(values: Mapping[str, str]) -> tuple[str, str, str]:
    engine = engine_for(values)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT current_database(), current_user, "
                    "(SELECT system_identifier::text FROM pg_control_system())"
                )
            ).one()
            return str(row[0]), str(row[1]), str(row[2])
    finally:
        engine.dispose()


__all__ = [
    "ACTOR",
    "ADMIN_ROLE",
    "BUDGET",
    "DEFAULT_PG_BIN",
    "EXPECTED_DATABASE",
    "EXPECTED_ROLE",
    "SOURCE_ROOT",
    "SupportError",
    "admin_password",
    "applied_environment",
    "BackendProbe",
    "backend_probe",
    "backend_state",
    "boundary_files",
    "cli_run",
    "database_identity",
    "delivery_store",
    "directories",
    "engine_for",
    "free_port",
    "generate_source",
    "latest_child_start",
    "new_run",
    "owned_child_identity",
    "pg_bin",
    "port_free",
    "process_identity",
    "process_start_token",
    "provision",
    "read_child_start",
    "runtime_root",
    "source_environment",
    "stop_cluster",
    "target_environment",
    "terminate_application_backend",
    "wait_application_backend_gone",
    "wait_backend_gone",
    "wait_child_start",
    "worker_run",
]
