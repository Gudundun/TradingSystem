"""Bounded T18-A TEST RecoverySet CLI; fixed JSON and category-only failures."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from trading_system.platform.recovery import (
    backup,
    provision_owner,
    record_creation_receipt,
    restore,
    status,
    verify,
)
from trading_system.platform.recovery_contracts import RecoveryError


def _required(parser: argparse.ArgumentParser, value: str | None, name: str) -> str:
    if value is None or not value:
        parser.error(f"{name} is required")
    return value


def recovery_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    run_dir = Path(_required(parser, getattr(args, "run_dir", None), "--run-dir"))
    set_id = getattr(args, "set_id", None)
    case_id = getattr(args, "case_id", None)
    try:
        value: dict[str, Any]
        if args.command == "recovery-provision":
            owner_kind = getattr(args, "owner_kind", None)
            if owner_kind not in {"source", "target"}:
                parser.error("--owner-kind source|target is required")
            if owner_kind == "target" and not case_id:
                parser.error("--case-id is required for a target")
            value = provision_owner(
                run_dir,
                owner_kind,
                case_id,
                pg_bin_path=getattr(args, "pg_bin", None),
                port=getattr(args, "port", None),
            )
        elif args.command == "recovery-register":
            owner_kind = getattr(args, "owner_kind", None)
            if owner_kind not in {"source", "target"}:
                parser.error("--owner-kind source|target is required")
            if owner_kind == "target" and not case_id:
                parser.error("--case-id is required for a target")
            value = record_creation_receipt(run_dir, owner_kind, case_id)
        elif args.command == "recovery-backup":
            value = backup(run_dir, _required(parser, set_id, "--set-id"))
        elif args.command == "recovery-restore":
            value = restore(
                run_dir,
                _required(parser, set_id, "--set-id"),
                _required(parser, case_id, "--case-id"),
            )
        elif args.command == "recovery-verify":
            value = verify(
                run_dir,
                _required(parser, set_id, "--set-id"),
                _required(parser, case_id, "--case-id"),
            )
        elif args.command == "recovery-status":
            value = status(run_dir, _required(parser, set_id, "--set-id"), case_id)
        else:
            parser.error("unknown recovery command")
    except RecoveryError as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "operation": args.command,
                    "failure_category": exc.category,
                    "error_type": type(exc).__name__,
                    "operation_id": exc.operation_id,
                },
                sort_keys=True,
            )
        )
        return 1
    except Exception as exc:
        # Never echo driver text, SQL, paths or credentials from an unexpected failure.
        print(
            json.dumps(
                {
                    "ok": False,
                    "operation": args.command,
                    "failure_category": "RECOVERY_UNEXPECTED",
                    "error_type": type(exc).__name__,
                },
                sort_keys=True,
            )
        )
        return 1
    print(json.dumps(value, sort_keys=True, default=str))
    return 0


__all__ = ["recovery_command"]
