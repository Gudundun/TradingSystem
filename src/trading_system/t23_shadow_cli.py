"""CLI composition root for T23 automated production-shadow scheduling."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Literal, cast

from trading_system.platform.config import load_settings
from trading_system.t23_shadow_scheduler.contracts import CatchUpPolicy
from trading_system.t23_shadow_scheduler.engine import T23ShadowSchedulerEngine
from trading_system.t23_shadow_scheduler.pg_store import (
    open_t23_pg_store_from_cluster,
    provision_t23_tables,
)
from trading_system.t23_shadow_scheduler.store import (
    SqliteT23ScheduleStore,
    T23ScheduleStore,
)
from trading_system.t23_shadow_scheduler.windows_task_script import (
    export_windows_task_scripts,
)


def _resolve_store_backend(args: argparse.Namespace) -> Literal["sqlite", "postgres"]:
    raw = getattr(args, "store_backend", None) or os.environ.get("TS_T23_STORE_BACKEND")
    value = (raw or "sqlite").strip().lower()
    if value == "sqlite":
        return "sqlite"
    if value == "postgres":
        return "postgres"
    raise ValueError("Unsupported T23 store backend")


def _resolve_pg_cluster_dir(args: argparse.Namespace) -> Path:
    raw = getattr(args, "pg_cluster_dir", None) or os.environ.get("TS_T23_PG_CLUSTER_DIR")
    if not raw:
        raise ValueError("PostgreSQL T23 store requires --pg-cluster-dir or TS_T23_PG_CLUSTER_DIR")
    return Path(str(raw))


def _settings_storage_root(args: argparse.Namespace) -> tuple[Path, Path]:
    settings = (
        load_settings(storage_root=Path(str(args.storage_root)))
        if getattr(args, "storage_root", None)
        else load_settings()
    )
    return settings.storage_root, settings.storage_path


def _build_engine(args: argparse.Namespace) -> T23ShadowSchedulerEngine:
    storage_root, storage_path = _settings_storage_root(args)
    if _resolve_store_backend(args) == "postgres":
        store: T23ScheduleStore = open_t23_pg_store_from_cluster(
            _resolve_pg_cluster_dir(args),
            storage_root,
        )
        return T23ShadowSchedulerEngine(store)
    sqlite_store = SqliteT23ScheduleStore(
        storage_path / "t23_shadow" / "t23_scheduler.sqlite",
        t19_db_path=storage_path / "t19_shadow" / "t19_shadow.sqlite",
    )
    return T23ShadowSchedulerEngine(sqlite_store)


def _parse_symbols(raw: str | None) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return ("002594.SZ",)
    values = tuple(item for item in re.split(r"[\s,;]+", raw.strip()) if item)
    if not values:
        raise ValueError("--symbols must contain at least one security code")
    return values


def _schedule_id_for_state_change(
    args: argparse.Namespace,
    engine: T23ShadowSchedulerEngine,
    parser: argparse.ArgumentParser,
) -> str:
    if args.schedule_id:
        return str(args.schedule_id)
    latest = engine.store.get_latest_schedule()
    if latest is None:
        parser.error("No T23 schedule exists; pass --schedule-id after registering one")
    return latest.schedule_id


def _close_engine(engine: T23ShadowSchedulerEngine | None) -> None:
    if engine is None:
        return
    close_store = getattr(engine.store, "close", None)
    if callable(close_store):
        close_store()


def t23_shadow_command(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
) -> int:
    engine: T23ShadowSchedulerEngine | None = None
    try:
        if args.command == "t23-shadow-provision":
            summary = provision_t23_tables(_resolve_pg_cluster_dir(args))
            print(json.dumps(summary, ensure_ascii=False))
            return 0

        if args.command == "t23-shadow-export-task-scripts":
            if not args.output_dir:
                parser.error("t23-shadow-export-task-scripts requires --output-dir")
            storage_root, _storage_path = _settings_storage_root(args)
            repo_root = Path(__file__).resolve().parents[2]
            exported = export_windows_task_scripts(
                Path(str(args.output_dir)),
                python_exe=Path(sys.executable),
                repo_root=repo_root,
                pg_cluster_dir=_resolve_pg_cluster_dir(args),
                storage_root=storage_root,
                trigger_time=str(args.due_time) if args.due_time else "15:30",
            )
            print(
                json.dumps(
                    {"ok": True, "scripts": exported},
                    ensure_ascii=False,
                )
            )
            return 0

        engine = _build_engine(args)
        if args.command == "t23-shadow-register":
            policy = cast(CatchUpPolicy, args.catch_up_policy or "RUN_LATEST")
            schedule = engine.register_schedule(
                symbols=_parse_symbols(args.symbols),
                local_due_time=str(args.due_time or "15:30"),
                catch_up_days=(int(args.catch_up_days) if args.catch_up_days is not None else 7),
                catch_up_policy=policy,
                operator=str(args.operator or "tanghulu"),
                notes=str(args.notes or ""),
            )
            print(
                json.dumps(
                    {"ok": True, "schedule": schedule.model_dump(mode="json")},
                    ensure_ascii=False,
                )
            )
            return 0

        if args.command == "t23-shadow-status":
            snapshot = engine.status(str(args.schedule_id) if args.schedule_id else None)
            print(
                json.dumps(
                    {"ok": True, "status": snapshot.model_dump(mode="json")},
                    ensure_ascii=False,
                )
            )
            return 0

        if args.command == "t23-shadow-tick":
            env_trigger = os.environ.get("TS_T23_TRIGGER_SOURCE", "").strip().upper()
            trigger_source: Literal[
                "WORKBENCH_AUTO",
                "MANUAL_TICK",
                "TASK_SCHEDULER",
                "CLI",
            ] = "TASK_SCHEDULER" if env_trigger == "TASK_SCHEDULER" else "CLI"
            runs = engine.tick(
                str(args.schedule_id) if args.schedule_id else None,
                trigger_source=trigger_source,
                force_manual=bool(args.manual),
                dry_run=bool(args.dry_run),
                notes=str(args.notes or ""),
            )
            print(
                json.dumps(
                    {
                        "ok": True,
                        "runs": [record.model_dump(mode="json") for record in runs],
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        if args.command in {"t23-shadow-pause", "t23-shadow-resume"}:
            schedule_id = _schedule_id_for_state_change(args, engine, parser)
            state: Literal["ACTIVE", "PAUSED"] = (
                "PAUSED" if args.command == "t23-shadow-pause" else "ACTIVE"
            )
            event = engine.set_schedule_state(
                schedule_id,
                state,
                operator=str(args.operator or "tanghulu"),
                reason=str(
                    args.reason
                    or ("Paused by operator" if state == "PAUSED" else "Resumed by operator")
                ),
            )
            print(
                json.dumps(
                    {"ok": True, "event": event.model_dump(mode="json")},
                    ensure_ascii=False,
                )
            )
            return 0

        parser.error(f"Unknown T23 shadow command: {args.command}")
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": type(exc).__name__,
                    "message": str(exc),
                },
                ensure_ascii=False,
            )
        )
        return 1
    finally:
        _close_engine(engine)
    return 1
