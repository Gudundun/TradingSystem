"""Explicit Portfolio planning read projection; no new business intent or approval."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.thesis_cli import build_plan_store


def planning_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command_file is None:
        parser.error("Explicit planning command file required")
    engine = None
    clock, secrets = SystemClock(), EnvironmentSecrets()
    started, trace = perf_counter(), str(uuid4())
    logger = StructuredLogger(sys.stderr, clock, SecretRedactor())
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("SYNTHETIC TEST SHADOW only")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        plans = build_plan_store(
            engine, LocalCAS(settings.storage_path / "objects"), clock, logger, redactor
        )
        value = json.loads(Path(args.command_file).read_bytes())
        if set(value) != {"state_ref", "market_ref", "as_of"}:
            raise ValueError("Exact State/Market and explicit cutoff required")
        assert plans.planning is not None
        ref = plans.planning.create(
            value["state_ref"], value["market_ref"], datetime.fromisoformat(value["as_of"])
        )
        print(json.dumps({"planning_snapshot_ref": ref, "execution_authority": False}))
        return 0
    except Exception:
        logger.emit(
            "portfolio",
            "portfolio-planning",
            TraceContext(trace),
            failure_category="PLANNING_COMMAND_FAILED",
            duration=perf_counter() - started,
        )
        print(
            json.dumps(
                {"ok": False, "failure_category": "PLANNING_COMMAND_FAILED", "trace_id": trace}
            )
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()
