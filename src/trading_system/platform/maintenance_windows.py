"""Observe only the Windows processes recorded by the maintenance protocol."""

import json
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta

from trading_system.platform.maintenance_contracts import ProcessIdentity, RootIdentity

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$pids = @(__PIDS__)
$predicate = ($pids | ForEach-Object { 'ProcessId=' + $_ }) -join ' OR '
$records = @(
    Get-CimInstance -ClassName Win32_Process -Filter $predicate | ForEach-Object {
        $process = $_
        $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid
        if ($owner.ReturnValue -ne 0 -or -not $owner.Sid -or -not $process.CreationDate) {
            throw 'Cannot confirm Windows process identity'
        }
        @{
            pid = $process.ProcessId
            parent = $process.ParentProcessId
            started_at = $process.CreationDate.ToUniversalTime().ToString('o')
            sid = $owner.Sid
        }
    }
)
@{ principal = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
   records = $records } | ConvertTo-Json -Compress -Depth 4
"""


@dataclass(frozen=True)
class _WindowsProcess:
    pid: int
    parent: int
    started_at: datetime
    sid: str


def _observe(pids: tuple[int, ...]) -> tuple[str, dict[int, _WindowsProcess]]:
    if os.name != "nt" or not pids or any(type(pid) is not int or pid <= 0 for pid in pids):
        raise ValueError("Windows requires explicit positive process IDs")
    command = _SCRIPT.replace("__PIDS__", ",".join(map(str, pids)))
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        value = json.loads(result.stdout)
        principal = value["principal"]
        records = {}
        for row in value["records"]:
            process = _WindowsProcess(
                row["pid"], row["parent"], datetime.fromisoformat(row["started_at"]), row["sid"]
            )
            if (
                process.pid not in pids
                or process.pid in records
                or process.started_at.utcoffset() != timedelta(0)
                or not isinstance(process.sid, str)
                or not process.sid
            ):
                raise ValueError("Invalid Windows process observation")
            records[process.pid] = process
        if not isinstance(principal, str) or not principal:
            raise ValueError("Missing Windows observer SID")
        return principal, records
    except subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError:
        raise ValueError("Windows process observation is unavailable") from None


def observe_windows_root(code_sha: str, worker_pids: tuple[int, ...] = ()) -> RootIdentity:
    """Bind the current root and explicitly registered direct writers to Windows facts."""
    pid = os.getpid()
    principal, observed = _observe((pid, *worker_pids))
    root = observed.get(pid)
    if root is None or root.sid != principal:
        raise ValueError("Windows root does not match the observer SID")
    workers = []
    for worker_pid in worker_pids:
        worker = observed.get(worker_pid)
        if (
            worker is None
            or worker.parent != pid
            or worker.started_at < root.started_at
            or worker.sid != principal
        ):
            raise ValueError("Registered writer is not an observed direct child of the root")
        workers.append(
            ProcessIdentity(
                pid=worker_pid, started_at=worker.started_at, principal=principal, code_sha=code_sha
            )
        )
    return RootIdentity(
        pid=pid,
        started_at=root.started_at,
        principal=principal,
        code_sha=code_sha,
        workers=tuple(workers),
    )


def verify_windows_root(root: RootIdentity) -> None:
    if observe_windows_root(root.code_sha, tuple(worker.pid for worker in root.workers)) != root:
        raise ValueError("Windows root and registered writers differ from the recorded group")


def verify_windows_writer(root: RootIdentity, writer: ProcessIdentity) -> None:
    """Verify the live registered generation of both the caller and its root."""
    if writer.pid != os.getpid():
        raise ValueError("Maintenance writer is not the calling Windows process")
    principal, observed = _observe(tuple({root.pid, writer.pid}))
    root_now, writer_now = observed.get(root.pid), observed.get(writer.pid)
    if (
        root_now is None
        or writer_now is None
        or principal != root.principal
        or root_now.sid != principal
        or writer_now.sid != principal
        or writer.principal != principal
        or root_now.started_at != root.started_at
        or writer_now.started_at != writer.started_at
        or writer.code_sha != root.code_sha
        or (
            writer.pid != root.pid and (writer not in root.workers or writer_now.parent != root.pid)
        )
    ):
        raise ValueError("Maintenance writer or root no longer matches its registered generation")


def windows_processes_ended(processes: tuple[ProcessIdentity, ...]) -> bool:
    """Check departure by PID plus creation time. Unreadable observations raise."""
    if not processes:
        return True
    _, observed = _observe(tuple(process.pid for process in processes))
    return all(
        process.pid not in observed or observed[process.pid].started_at != process.started_at
        for process in processes
    )
