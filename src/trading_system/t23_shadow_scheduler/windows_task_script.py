"""Reviewable Windows Task Scheduler scripts; generation never registers a task."""

from __future__ import annotations

import re
from pathlib import Path

_TIME_PATTERN = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


def _ps_literal(value: str | Path) -> str:
    text = str(value)
    if "\x00" in text or "\r" in text or "\n" in text:
        raise ValueError("PowerShell literal cannot contain NUL or newline characters")
    return "'" + text.replace("'", "''") + "'"


def _require_absolute(path: Path, label: str) -> Path:
    if not path.is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    return path


def render_windows_task_scripts(
    *,
    python_exe: Path,
    repo_root: Path,
    pg_cluster_dir: Path,
    storage_root: Path,
    task_name: str = "TradingSystem_T23_ProdShadow_Daily",
    trigger_time: str = "15:30",
) -> dict[str, str]:
    """Render install/uninstall scripts without invoking a shell or Task Scheduler."""

    python_path = _require_absolute(python_exe, "python_exe")
    repo_path = _require_absolute(repo_root, "repo_root")
    cluster_path = _require_absolute(pg_cluster_dir, "pg_cluster_dir")
    storage_path = _require_absolute(storage_root, "storage_root")
    if not task_name.strip() or any(char in task_name for char in "\r\n\x00"):
        raise ValueError("task_name must be a non-empty single-line value")
    if _TIME_PATTERN.fullmatch(trigger_time) is None:
        raise ValueError("trigger_time must use HH:MM in 24-hour time")

    install_script = f"""\
# TradingSystem T23 production-shadow daily task installer.
# REVIEW ONLY. TradingSystem generated this text and did NOT run it.
# A human operator must review this file and run it manually with
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File
#   .\\install_t23_daily_task.ps1 -ConfirmRegister
# This task only calls T23 SHADOW monitoring. It never connects a broker or places orders.
param(
    [switch]$ConfirmRegister,
    [switch]$RunDaily
)

$ErrorActionPreference = 'Stop'
$PythonExe = {_ps_literal(python_path)}
$RepoRoot = {_ps_literal(repo_path)}
$PgClusterDir = {_ps_literal(cluster_path)}
$StorageRoot = {_ps_literal(storage_path)}
$TaskName = {_ps_literal(task_name)}
$TriggerTime = {_ps_literal(trigger_time)}

function Invoke-T23DailyTick {{
    $env:PYTHONPATH = Join-Path $RepoRoot 'src'
    $env:TS_T23_TRIGGER_SOURCE = 'TASK_SCHEDULER'
    Set-Location -LiteralPath $RepoRoot
    & $PythonExe -m trading_system.cli t23-shadow-tick `
        --store-backend postgres `
        --pg-cluster-dir $PgClusterDir `
        --storage-root $StorageRoot
    if ($LASTEXITCODE -ne 0) {{
        exit $LASTEXITCODE
    }}
}}

if ($RunDaily) {{
    Invoke-T23DailyTick
    exit 0
}}

if (-not $ConfirmRegister) {{
    Write-Host 'Manual review required: rerun this script with -ConfirmRegister to create the task.'
    exit 2
}}

# The installed action invokes this same script in -RunDaily mode.
# Keep this script at its current path after registration.
$TaskArguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass '
$TaskArguments = $TaskArguments + '-File "' + $PSCommandPath + '" -RunDaily'
$TaskCommand = 'powershell.exe ' + $TaskArguments
& schtasks.exe /Create /TN $TaskName /SC DAILY /ST $TriggerTime /TR $TaskCommand /F
if ($LASTEXITCODE -ne 0) {{
    exit $LASTEXITCODE
}}
Write-Host 'T23 daily shadow task registered. It remains SHADOW-only and broker-disconnected.'
exit 0
"""

    uninstall_script = f"""\
# TradingSystem T23 production-shadow daily task uninstaller.
# REVIEW ONLY. TradingSystem generated this text and did NOT run it.
# A human operator must review this file and run it manually with
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File
#   .\\uninstall_t23_daily_task.ps1 -ConfirmRemove
# Removing this task does not delete any T23 append-only audit records.
param(
    [switch]$ConfirmRemove
)

$ErrorActionPreference = 'Stop'
$TaskName = {_ps_literal(task_name)}

if (-not $ConfirmRemove) {{
    Write-Host 'Manual review required: rerun this script with -ConfirmRemove to delete the task.'
    exit 2
}}

& schtasks.exe /Query /TN $TaskName *> $null
if ($LASTEXITCODE -ne 0) {{
    Write-Host 'T23 daily shadow task is not registered; nothing to remove.'
    exit 0
}}

& schtasks.exe /Delete /TN $TaskName /F
if ($LASTEXITCODE -ne 0) {{
    exit $LASTEXITCODE
}}
Write-Host 'T23 daily shadow task removed. Audit records were not modified.'
exit 0
"""
    return {
        "install_t23_daily_task.ps1": install_script,
        "uninstall_t23_daily_task.ps1": uninstall_script,
    }


def export_windows_task_scripts(
    output_dir: Path,
    *,
    python_exe: Path,
    repo_root: Path,
    pg_cluster_dir: Path,
    storage_root: Path,
    task_name: str = "TradingSystem_T23_ProdShadow_Daily",
    trigger_time: str = "15:30",
) -> dict[str, str]:
    """Write reviewable scripts as UTF-8 with BOM and return their file paths."""

    scripts = render_windows_task_scripts(
        python_exe=python_exe,
        repo_root=repo_root,
        pg_cluster_dir=pg_cluster_dir,
        storage_root=storage_root,
        task_name=task_name,
        trigger_time=trigger_time,
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    exported: dict[str, str] = {}
    for filename, content in scripts.items():
        path = output_dir / filename
        path.write_text(content, encoding="utf-8-sig", newline="\r\n")
        exported[filename] = str(path)
    return exported
