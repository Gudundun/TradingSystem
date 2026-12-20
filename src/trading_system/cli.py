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
            "monitoring-observe",
            "replay-submit",
            "replay-status",
            "replay-resume",
            "monitoring-run",
            "monitoring-submit",
            "monitoring-status",
            "monitoring-resume",
            "scheduler-tick",
            "reevaluation-submit",
            "reevaluation-status",
            "reevaluation-resume",
            "execution-policy",
            "execution-assess",
            "execution-status",
            "execution-resume",
            "approval-display",
            "approval-display-status",
            "approval-policy",
            "approval-target-policy",
            "approval-replanning-policy",
            "approval-human",
            "approval-auto",
            "approval-status",
            "approval-resume",
            "approval-check",
            "approval-revoke",
            "approval-audit",
            "approval-wait-submit",
            "approval-wait-status",
            "approval-wait-dispose",
            "approval-wait-cancel",
            "execution-fill",
            "execution-fill-status",
            "execution-fill-resume",
            "execution-opening-submit",
            "portfolio-genesis",
            "portfolio-planning",
            "portfolio-accounting",
            "portfolio-accounting-status",
            "portfolio-accounting-rebuild",
            "portfolio-accounting-resume",
            "portfolio-status",
            "portfolio-resume",
            "portfolio-rebuild",
            "fill-delivery-submit",
            "fill-delivery-status",
            "fill-delivery-resume",
            "pcr-submit",
            "pcr-status",
            "pcr-resume",
            "decision-submit",
            "decision-status",
            "decision-resume",
            "research-prepare",
            "thesis-submit",
            "thesis-status",
            "thesis-resume",
            "valuation-submit",
            "valuation-status",
            "valuation-resume",
            "valuation-finalize",
            "valuation-finalize-status",
            "valuation-finalize-resume",
            "research-submit",
            "research-status",
            "research-resume",
            "model-submit",
            "model-status",
            "model-resume",
            "market-submit",
            "market-status",
            "market-resume",
            "market-feed-bootstrap",
            "market-feed-sync",
            "market-feed-query",
            "market-feed-snapshot",
            "market-feed-calendar",
            "financial-submit",
            "financial-status",
            "financial-resume",
            "evidence-submit",
            "evidence-status",
            "evidence-resume",
            "workflow-test",
            "workflow-resume",
            "workflow-status",
            "workflow-recover",
            "workflow-deliver",
            "recovery-provision",
            "recovery-register",
            "recovery-backup",
            "recovery-restore",
            "recovery-verify",
            "recovery-status",
            "t19-shadow-start",
            "t19-shadow-list",
            "t19-shadow-status",
            "t19-shadow-gate",
            "t19-prod-preflight",
            "t19-prod-pg-provision",
            "t19-prod-pg-start",
            "t19-prod-pg-stop",
            "t19-prod-pg-status",
            "t23-shadow-provision",
            "t23-shadow-register",
            "t23-shadow-status",
            "t23-shadow-tick",
            "t23-shadow-pause",
            "t23-shadow-resume",
            "t23-shadow-export-task-scripts",
            "t24-v1-acceptance-check",
        ],
    )
    parser.add_argument("--key")
    parser.add_argument("--value", type=int)
    parser.add_argument("--run-id")
    parser.add_argument("--event-id")
    parser.add_argument("--delivery-id")
    parser.add_argument("--max-attempts", type=int)
    parser.add_argument("--elapsed-seconds", type=float)
    parser.add_argument("--lease-seconds", type=float)
    parser.add_argument("--backoff-seconds", type=float)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--pdf")
    parser.add_argument("--manifest")
    parser.add_argument("--usage-basis")
    parser.add_argument("--maintenance-profile")
    parser.add_argument("--command-file")
    parser.add_argument("--producer-registry")
    parser.add_argument("--scheduler-mode", choices=["register", "tick", "startup", "reconcile"])
    parser.add_argument("--scheduler-steps", type=int)
    parser.add_argument("--availability-basis")
    parser.add_argument("--run-dir")
    parser.add_argument("--set-id")
    parser.add_argument("--case-id")
    parser.add_argument("--owner-kind", choices=["source", "target"])
    parser.add_argument("--pg-bin")
    parser.add_argument("--port", type=int)
    parser.add_argument("--symbols")
    parser.add_argument("--symbol")
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--tdx-dir")
    parser.add_argument("--adjust", choices=["UNADJUSTED", "QFQ", "HFQ"])
    parser.add_argument("--as-of")
    parser.add_argument("--no-cross-check", action="store_true")
    parser.add_argument("--initial-cash")
    parser.add_argument("--price")
    parser.add_argument("--price-date")
    parser.add_argument("--storage-root")
    parser.add_argument(
        "--gate",
        choices=[
            "GATE_1_EVIDENCE",
            "GATE_2_RESEARCH",
            "GATE_3_DECISION_PLAN",
            "GATE_4_ACTION_LEDGER",
        ],
    )
    parser.add_argument("--verdict", choices=["APPROVE", "REJECT"])
    parser.add_argument("--reviewer")
    parser.add_argument("--notes")
    parser.add_argument("--llm-base-url")
    parser.add_argument("--llm-model")
    parser.add_argument("--override-action", choices=["BUY", "HOLD", "WATCH"])
    parser.add_argument("--override-shares", type=int)
    parser.add_argument("--db-host")
    parser.add_argument("--probe-live", action="store_true")
    parser.add_argument("--store-backend", choices=["sqlite", "postgres"])
    parser.add_argument("--pg-cluster-dir")
    parser.add_argument("--confirm-prod-shadow-provision", action="store_true")
    parser.add_argument("--schedule-id")
    parser.add_argument("--due-time")
    parser.add_argument(
        "--catch-up-policy",
        choices=["RUN_LATEST", "RUN_ALL", "SKIP", "RECONCILE"],
    )
    parser.add_argument("--catch-up-days", type=int)
    parser.add_argument("--operator")
    parser.add_argument("--reason")
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output-dir")
    parser.add_argument("--skip-pg-probe", action="store_true")
    args = parser.parse_args()
    if args.maintenance_profile and args.command not in {
        "evidence-submit",
        "evidence-resume",
        "portfolio-genesis",
        "portfolio-resume",
        "portfolio-accounting",
        "portfolio-accounting-resume",
        "execution-assess",
        "execution-resume",
    }:
        parser.error("This command does not support T18 maintenance admission")
    if args.command.startswith(("monitoring-", "replay-")) or args.command == "scheduler-tick":
        from trading_system.monitoring_cli import monitoring_command

        return monitoring_command(args, parser)
    if args.command.startswith("reevaluation-"):
        from trading_system.reevaluation_cli import reevaluation_command

        return reevaluation_command(args, parser)
    if args.command.startswith("execution-"):
        from trading_system.execution_cli import execution_command

        return execution_command(args, parser)
    if args.command.startswith("approval-"):
        from trading_system.approval_cli import approval_command

        return approval_command(args, parser)
    if args.command == "portfolio-planning":
        from trading_system.replanning_cli import planning_command

        return planning_command(args, parser)
    if args.command.startswith("portfolio-accounting"):
        from trading_system.accounting_cli import accounting_command

        return accounting_command(args, parser)
    if args.command.startswith("fill-delivery-"):
        from trading_system.fill_delivery_cli import fill_delivery_command

        return fill_delivery_command(args, parser)
    if args.command.startswith("portfolio-"):
        from trading_system.portfolio_cli import portfolio_command

        return portfolio_command(args, parser)
    if args.command.startswith(("thesis-", "valuation-", "decision-", "pcr-")):
        from trading_system.thesis_cli import thesis_command

        return thesis_command(args, parser)
    if args.command.startswith("research-"):
        from trading_system.research_cli import research_command

        return research_command(args, parser)
    if args.command.startswith("model-"):
        from trading_system.model_cli import model_command

        return model_command(args, parser)
    if args.command.startswith("market-feed-"):
        from trading_system.market_feed_cli import market_feed_command

        return market_feed_command(args, parser)
    if args.command.startswith("market-"):
        from trading_system.market_cli import market_command

        return market_command(args, parser)
    if args.command.startswith("financial-"):
        from trading_system.financial_cli import financial_command

        return financial_command(args, parser)
    if args.command.startswith("evidence-"):
        return evidence_command(args, parser)
    if args.command.startswith(("t19-shadow-", "t19-prod-")):
        from trading_system.t19_shadow_cli import t19_shadow_command

        return t19_shadow_command(args, parser)
    if args.command.startswith("t23-shadow-"):
        from trading_system.t23_shadow_cli import t23_shadow_command

        return t23_shadow_command(args, parser)
    if args.command == "t24-v1-acceptance-check":
        from trading_system.t24_acceptance_cli import t24_acceptance_command

        return t24_acceptance_command(args, parser)
    if args.command.startswith("recovery-"):
        from trading_system.recovery_cli import recovery_command

        return recovery_command(args, parser)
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


def evidence_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Composition root: installs explicit D&E and Workflow infrastructure adapters."""
    import json
    from collections.abc import Iterator
    from contextlib import contextmanager
    from pathlib import Path
    from threading import Event
    from typing import Any

    from sqlalchemy import Connection, text

    from trading_system.de.contracts import DEFINITION, OPERATION
    from trading_system.de.infrastructure import EvidenceCapability, EvidenceStagingCAS, stage
    from trading_system.maintenance_evidence import (
        EvidenceMaintenanceProfile,
        evidence_write_permit,
        run_managed_evidence,
    )
    from trading_system.platform.cas import LocalCAS
    from trading_system.platform.database import (
        open_engine,
        verify_database,
        verify_database_identity,
    )
    from trading_system.platform.maintenance_cas import MaintenanceCAS
    from trading_system.platform.maintenance_io import MaintenanceFiles
    from trading_system.platform.maintenance_lifecycle import ActiveSession, SessionOutcomeUnknown
    from trading_system.workflow.application import Runtime
    from trading_system.workflow.contracts import ExecutionPolicy
    from trading_system.workflow.infrastructure import DEFINITION as TEST_DEFINITION
    from trading_system.workflow.infrastructure import PostgresRuntime

    if args.command == "evidence-submit" and any(
        x is None
        for x in (
            args.pdf,
            args.manifest,
            args.usage_basis,
            args.key,
            args.max_attempts,
            args.elapsed_seconds,
            args.lease_seconds,
            args.backoff_seconds,
        )
    ):
        parser.error(
            "evidence-submit requires pdf, manifest, usage-basis, key and execution budget"
        )
    if args.command != "evidence-submit" and args.run_id is None:
        parser.error("--run-id is required")
    if args.command != "evidence-status" and (args.limit is None or args.limit < 1):
        parser.error("--limit must be explicit and positive")
    started = perf_counter()
    clock = SystemClock()
    secrets = EnvironmentSecrets()
    try:
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
    except ValueError:
        redactor = SecretRedactor()
    logger = StructuredLogger(sys.stderr, clock, redactor)
    trace = str(uuid4())
    engine = None
    run_id = args.run_id
    runtime = None
    try:
        settings = load_settings()
        engine = open_engine(settings, secrets)
        profile_path = getattr(args, "maintenance_profile", None)
        profile = (
            EvidenceMaintenanceProfile.model_validate_json(Path(profile_path).read_bytes())
            if profile_path
            else None
        )
        with engine.connect() as connection:
            if profile is None:
                verify_database(connection, settings)
            else:
                verify_database_identity(connection, settings)
        app_engine = engine

        def execute(
            session: ActiveSession | None = None, files: MaintenanceFiles | None = None
        ) -> dict[str, Any]:
            nonlocal run_id, runtime

            @contextmanager
            def transaction() -> Iterator[Connection]:
                if profile is None or session is None:
                    raise ValueError("Managed evidence transaction needs a verified session")
                with evidence_write_permit(app_engine, profile, session) as permit:
                    yield permit.connection

            capability = EvidenceCapability(
                LocalCAS(settings.storage_path / "objects"), settings.environment.value
            )
            store = PostgresRuntime(
                app_engine,
                settings.environment.value,
                definitions=frozenset({TEST_DEFINITION, DEFINITION}),
                capabilities={OPERATION: capability},
                write_transaction=transaction if profile is not None else None,
            )
            if args.command == "evidence-submit":

                def stage_input(cas: EvidenceStagingCAS) -> dict[str, Any]:
                    return stage(
                        cas,
                        Path(args.pdf),
                        Path(args.manifest),
                        Path(args.usage_basis),
                        settings.environment.value,
                        require_fixture=profile is not None,
                    )

                if profile is None:
                    inputs = stage_input(capability.cas)
                else:
                    if session is None or files is None:
                        raise ValueError("Managed evidence staging needs a verified session")
                    with evidence_write_permit(app_engine, profile, session) as permit:
                        inputs = stage_input(MaintenanceCAS(files, profile.control_digest, permit))
                run_id = store.admit_operation(
                    args.key,
                    DEFINITION,
                    OPERATION,
                    inputs,
                    ExecutionPolicy(
                        args.max_attempts,
                        args.elapsed_seconds,
                        args.lease_seconds,
                        args.backoff_seconds,
                    ),
                    clock.now(),
                )
            if args.command != "evidence-status":
                if store.status(run_id)["definition"] != DEFINITION:
                    raise ValueError("Evidence commands require the exact T03 definition")
                if profile is not None:
                    with transaction() as connection:
                        fixture = connection.scalar(
                            text("""
                                SELECT specification #>> '{inputs,submission,fixture}'
                                  FROM workflow.runs WHERE id=:run
                            """),
                            {"run": run_id},
                        )
                    if fixture != "true":
                        raise ValueError("Managed evidence recovery requires a synthetic fixture")
                runtime = Runtime(store)
                for _ in range(args.limit):
                    if profile is None:
                        if runtime.tick(run_id, clock.now(), Event()) is None:
                            break
                    else:
                        if store.recover(clock.now(), run_id=run_id):
                            raise ValueError("Managed evidence reconciliation remains blocked")
                        claim = store.claim(run_id, clock.now())
                        runtime.active_claim = claim
                        if claim is None:
                            break
                        store.publish(claim, clock.now())
                        store.complete(claim, clock.now())
            status = store.status(run_id)
            if status["definition"] != DEFINITION:
                raise ValueError("Evidence commands require the exact T03 definition")
            if profile is not None and (
                status["blocked_reason"] is not None
                or status["state"] == "RUNNING"
                or any(request["state"] == "RUNNING" for request in status["requests"])
            ):
                raise ValueError("Managed evidence has an unresolved publication attempt")
            return {**status, **capability.inspect(app_engine, run_id)}

        if profile is None:
            output = execute()
        else:
            output = run_managed_evidence(app_engine, settings, secrets, profile, execute)
        print(json.dumps(output, default=str))
        logger.emit(
            "de",
            args.command,
            TraceContext(trace, run_id),
            duration=perf_counter() - started,
            details={"phase": "COMMAND_COMPLETED"},
        )
        return 0 if output["state"] == "SUCCEEDED" else 2
    except Exception as exc:
        claim = runtime.active_claim if runtime is not None else None
        logger.emit(
            "de",
            args.command,
            TraceContext(
                trace,
                run_id,
                claim.request_id if claim else None,
                claim.attempt_id if claim else None,
            ),
            failure_category=type(exc).__name__,
            duration=perf_counter() - started,
        )
        failure = {"ok": False, "run_id": run_id, "failure_category": type(exc).__name__}
        if isinstance(exc, SessionOutcomeUnknown):
            failure["maintenance_phase"] = exc.phase
            failure["maintenance_nonce"] = exc.nonce
        print(json.dumps(failure))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
