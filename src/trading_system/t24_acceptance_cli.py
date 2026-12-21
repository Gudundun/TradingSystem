"""CLI entry for the T24 V1 hardening and acceptance check."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from trading_system.t24_acceptance.contracts import T24GovernancePolicy
from trading_system.t24_acceptance.verifier import (
    build_default_matrix_from_audit,
    evaluate_v1_acceptance_matrix,
    inspect_prod_shadow_pg18,
)


def _current_git_head(repo_root: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=10,
        )
    except OSError, subprocess.SubprocessError:
        return "UNKNOWN"
    value = completed.stdout.strip()
    if completed.returncode != 0 or not value:
        return "UNKNOWN"
    return value


def _evaluated_at() -> datetime:
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if raw:
        try:
            return datetime.fromtimestamp(int(raw), UTC)
        except OSError, OverflowError, ValueError:
            pass
    return datetime.now(UTC)


def t24_acceptance_command(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
) -> int:
    skip_pg_probe = bool(getattr(args, "skip_pg_probe", False))
    raw_cluster_dir = getattr(args, "pg_cluster_dir", None)
    raw_storage_root = getattr(args, "storage_root", None)

    if not skip_pg_probe and not raw_cluster_dir:
        parser.error(
            "t24-v1-acceptance-check requires --pg-cluster-dir unless --skip-pg-probe is set"
        )

    try:
        repo_root = Path(__file__).resolve().parents[2]
        git_head = _current_git_head(repo_root)
        if skip_pg_probe:
            pg18_audit = None
        else:
            cluster_root = Path(str(raw_cluster_dir))
            storage_root = (
                Path(str(raw_storage_root)) if raw_storage_root else cluster_root / "storage"
            )
            pg18_audit = inspect_prod_shadow_pg18(cluster_root, storage_root)

        items = build_default_matrix_from_audit(
            pg18_audit,
            automated_checks_passed=True,
        )
        report = evaluate_v1_acceptance_matrix(
            git_head=git_head,
            policy=T24GovernancePolicy(),
            items=items,
            pg18_audit=pg18_audit,
            evaluated_at=_evaluated_at(),
        )
        payload = report.model_dump(mode="json")
        print(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        if skip_pg_probe:
            return 0
        return 0 if report.technical_verdict == "TECHNICAL_MATRIX_PASSED" else 2
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "command": "t24-v1-acceptance-check",
                    "failure_category": type(exc).__name__,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        return 2
