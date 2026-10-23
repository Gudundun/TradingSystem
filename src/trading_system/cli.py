import argparse
import sys
from time import perf_counter
from uuid import uuid4

from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.health import check_health
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor


def main() -> int:
    parser = argparse.ArgumentParser(prog="system")
    parser.add_argument(
        "command",
        choices=[
            "health",
            "workflow-test",
            "workflow-resume",
            "workflow-status",
            "workflow-recover",
            "workflow-deliver",
        ],
    )
    parser.add_argument("--key")
    parser.add_argument("--value", type=int)
    parser.add_argument("--run-id")
    parser.add_argument("--max-attempts", type=int)
    parser.add_argument("--elapsed-seconds", type=float)
    parser.add_argument("--lease-seconds", type=float)
    parser.add_argument("--backoff-seconds", type=float)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.command != "health":
        from trading_system.workflow.entrypoint import workflow_command

        return workflow_command(args, parser)
    started = perf_counter()
    secrets = EnvironmentSecrets()
    try:
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
    except ValueError:
        redactor = SecretRedactor()
    logger = StructuredLogger(sys.stdout, SystemClock(), redactor)
    try:
        result = check_health(load_settings(), secrets)
    except Exception as exc:
        result = {
            "ok": False,
            "checks": {
                "configuration": {
                    "ok": False,
                    "failure_category": type(exc).__name__,
                }
            },
        }
    logger.emit(
        "platform",
        "system.health",
        TraceContext(str(uuid4())),
        failure_category=None if result["ok"] else "HEALTH_FAILED",
        duration=perf_counter() - started,
        details=result,
    )
    return 0 if result["ok"] else 1
