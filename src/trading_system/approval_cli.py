"""TEST approval display entry point; no approval action or signing while policy is pending."""

import argparse
import io
import json
import sys
from pathlib import Path

from trading_system.approval.infrastructure import DisplayStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.thesis_cli import build_plan_store


def approval_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command_file is None:
        parser.error("Explicit --command-file with exact plan_ref or display_ref required")
    engine = None
    clock, secrets = SystemClock(), EnvironmentSecrets()
    redactor = SecretRedactor()
    logger = StructuredLogger(sys.stderr, clock, redactor)
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("Synthetic TEST required")
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        logger = StructuredLogger(sys.stderr, clock, redactor)
        engine = open_engine(settings, secrets)
        with engine.connect() as c:
            verify_database(c, settings)
        cas = LocalCAS(settings.storage_path / "objects")
        cap = DisplayStore(
            engine, cas, "TEST", build_plan_store(engine, cas, clock, logger, redactor), redactor
        )
        value = json.loads(Path(args.command_file).read_bytes())
        if args.command == "approval-display":
            if set(value) != {"plan_ref"}:
                raise ValueError("Only exact Plan ref accepted")

            def emit(output: str) -> None:
                # Record the exact text without an unbound extra newline.
                if not isinstance(sys.stdout, io.TextIOWrapper):
                    raise ValueError("Verifiable UTF-8 CLI stream required")
                sys.stdout.reconfigure(encoding="utf-8", newline="\n")
                sys.stdout.write(output)
                sys.stdout.flush()

            result = cap.display(value["plan_ref"], emit)
            print("\n" + json.dumps({"receipt": result}, ensure_ascii=True), flush=True)
        else:
            if set(value) != {"display_ref"} or value["display_ref"]["version"] != "1":
                raise ValueError("Exact display ref required")
            print(json.dumps(cap.read(value["display_ref"]["object_id"]), ensure_ascii=True))
        return 0
    except Exception:
        logger.emit(
            "approval",
            args.command,
            TraceContext("approval-cli"),
            failure_category="APPROVAL_DISPLAY_FAILED",
        )
        print(json.dumps({"ok": False, "failure_category": "APPROVAL_DISPLAY_FAILED"}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
