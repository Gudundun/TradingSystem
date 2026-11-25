"""Explicit existing-TEST composition root; no provisioning, migrations or model calls."""

import argparse
import json
import sys
from pathlib import Path
from typing import cast

from sqlalchemy import Engine, text

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.decision.infrastructure import DecisionStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.learning.contracts import EvaluationHorizon, ReviewCommand
from trading_system.learning.infrastructure import OwnerFacts, ReviewArtifacts
from trading_system.model.infrastructure import GatewayCapability
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.portfolio.ledger.infrastructure import AccountingStore
from trading_system.research.infrastructure import ResearchStore
from trading_system.thesis.infrastructure import ThesisStore
from trading_system.thesis_cli import build_plan_store


def build_review(
    engine: Engine, cas: LocalCAS, clock: SystemClock, redactor: SecretRedactor
) -> ReviewArtifacts:
    plans = build_plan_store(
        engine, cas, clock, StructuredLogger(sys.stderr, clock, redactor), redactor
    )
    decisions = cast(DecisionStore, plans.candidates)
    theses = cast(ThesisStore, decisions.theses)
    research = cast(ResearchStore, theses.assessments)
    models = cast(GatewayCapability, research.models)
    market = MarketCapability(cas, "TEST")
    states = PortfolioStore(engine, "TEST")
    approvals = ApprovalStore(
        engine,
        cas,
        "TEST",
        plans,
        ApprovalPolicyStore(engine, cas, "TEST", redactor),
        redactor,
        calendars=market,
    )
    fills = FillStore(
        engine,
        "TEST",
        approvals,
        OpeningStore(engine, cas, "TEST"),
        ExecutionPolicyStore(engine, cas, "TEST", redactor),
        redactor,
    )
    bookings = AccountingStore(engine, "TEST", fills, market, redactor, states, plans)
    return ReviewArtifacts(
        "TEST",
        cas,
        clock,
        OwnerFacts(plans, states, decisions, theses, research, models, fills, bookings, market),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("declare", "review", "read", "propose"))
    parser.add_argument("--input-file", type=Path)
    parser.add_argument("--review-key")
    parser.add_argument("--kind")
    parser.add_argument("--reason")
    args = parser.parse_args()
    if args.operation in {"declare", "review"} and args.input_file is None:
        parser.error("--input-file required")
    if args.operation in {"read", "propose"} and args.review_key is None:
        parser.error("--review-key required")
    if args.operation == "propose" and (args.kind is None or args.reason is None):
        parser.error("--kind and --reason required")
    engine = None
    try:
        settings = load_settings()
        if settings.environment.value != "TEST":
            raise ValueError("Explicit existing TEST environment required")
        secrets = EnvironmentSecrets()
        redactor = SecretRedactor((secrets.get("TS_DB_PASSWORD"),))
        raw = args.input_file.read_bytes() if args.input_file else b""
        for content in (raw.decode(), args.reason or ""):
            if redactor.redact(content) != content:
                raise ValueError("Sensitive input refused")
        engine = open_engine(settings, secrets)
        with engine.connect() as connection:
            verify_database(connection, settings)
        service = build_review(
            engine, LocalCAS(settings.storage_path / "objects"), SystemClock(), redactor
        )
        with engine.begin() as connection:
            # Existing historical Owner readers also acquire shared lifecycle
            # locks. PostgreSQL READ ONLY rejects those SELECT ... FOR SHARE
            # statements. Use a consistent transaction without invoking writes.
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            if args.operation == "declare":
                key = service.declare(connection, EvaluationHorizon.model_validate_json(raw))
            elif args.operation == "review":
                key = service.review(connection, ReviewCommand.model_validate_json(raw))
            elif args.operation == "read":
                result = service.read_review(args.review_key)
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "review_key": args.review_key,
                            "maturity": result["maturity"],
                            "outcome": result["outcome"],
                            "publication_status": result["publication_status"],
                        }
                    )
                )
                return 0
            else:
                key = service.propose(args.review_key, kind=args.kind, reason=args.reason)
        print(json.dumps({"ok": True, "artifact_key": key, "production_activation": False}))
        return 0
    except Exception as exc:
        # Raw DB exceptions and input content may contain secrets; emit category only.
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": "T22_REVIEW_FAILED",
                    "error_type": type(exc).__name__,
                }
            )
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
