"""T09 TEST composition root, recording declarations without valuation/model execution."""

import argparse
import json
import os
import sys
from pathlib import Path
from threading import Event

from sqlalchemy import Engine, text

from trading_system.approval.authorization.infrastructure import ApprovalStore
from trading_system.de.application import CorporateActionStore
from trading_system.de.market.infrastructure import MarketCapability
from trading_system.de.opening.infrastructure import OpeningStore
from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.decision.contracts import DEFINITION as DECISION_DEFINITION
from trading_system.decision.contracts import OPERATION as DECISION_OPERATION
from trading_system.decision.infrastructure import DecisionStore
from trading_system.execution.fill.infrastructure import FillStore
from trading_system.governance.approval.infrastructure import ApprovalPolicyStore
from trading_system.governance.contracts import METHOD as POLICY_METHOD
from trading_system.governance.evaluator import evaluate_scope
from trading_system.governance.execution.infrastructure import ExecutionPolicyStore
from trading_system.governance.infrastructure import GovernanceStore
from trading_system.governance.portfolio.infrastructure import PortfolioPolicyStore
from trading_system.model.infrastructure import GatewayCapability
from trading_system.pcr.contracts import DEFINITION as PCR_DEFINITION
from trading_system.pcr.contracts import OPERATION as PCR_OPERATION
from trading_system.pcr.infrastructure import PlanStore
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor
from trading_system.portfolio.application import GuardedCorporateActionWrite
from trading_system.portfolio.infrastructure import PortfolioStore
from trading_system.portfolio.planning.infrastructure import PlanningStore
from trading_system.research.infrastructure import ResearchStore
from trading_system.thesis.contracts import DEFINITION, OPERATION
from trading_system.thesis.infrastructure import ThesisStore
from trading_system.thesis.valuation_contracts import BRANCH_OPERATION, EXEC_OPERATION
from trading_system.thesis.valuation_store.infrastructure import ValuationStore
from trading_system.workflow.application import Runtime
from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


def build_plan_store(
    engine: Engine,
    cas: LocalCAS,
    clock: SystemClock,
    logger: StructuredLogger,
    redactor: SecretRedactor,
) -> PlanStore:
    """Shared composition of the existing Owner adapters, also used by Approval CLI."""
    governance = GovernanceStore(engine, cas, "TEST", {POLICY_METHOD: evaluate_scope}, redactor)
    research = ResearchStore(
        engine,
        cas,
        "TEST",
        VerifiedCapability(cas, "TEST"),
        governance,
        GatewayCapability(engine, cas, "TEST", clock, logger, redactor),
        redactor,
    )
    thesis = ThesisStore(engine, cas, "TEST", research, governance, redactor)
    decision = DecisionStore(
        engine, cas, "TEST", thesis, ValuationStore(thesis, "FINALIZE"), governance, redactor
    )
    market = MarketCapability(cas, "TEST")
    portfolio = PortfolioStore(engine, "TEST")
    with engine.connect() as c:
        facts, holds = c.execute(
            text("""SELECT to_regclass('de.t24_corporate_action_publications'),
                           to_regclass('platform.fill_delivery_holds')""")
        ).one()
    profile = os.getenv("TS_T24_COMPANY_ACTION_PROFILE")
    if profile not in {None, "t24.company-actions@1"}:
        raise ValueError("Unknown SYNTHETIC TEST company-action profile")
    if profile is not None and (facts is None or holds is None):
        raise ValueError("Required SYNTHETIC TEST company-action schema is missing")
    if (facts is None) != (holds is None):
        raise ValueError("Incomplete SYNTHETIC TEST company-action schema")
    guard = (
        None
        if facts is None
        else GuardedCorporateActionWrite(
            CorporateActionStore(cas, market, "TEST"), portfolio.corporate_action_ledger
        )
    )
    plans = PlanStore(
        engine,
        cas,
        "TEST",
        decision,
        market,
        portfolio,
        PortfolioPolicyStore(engine, cas, "TEST", redactor),
        redactor,
        corporate_actions=guard,
    )

    policies = ExecutionPolicyStore(engine, cas, "TEST", redactor)
    approvals = ApprovalStore(
        engine,
        cas,
        "TEST",
        plans,
        ApprovalPolicyStore(engine, cas, "TEST", redactor),
        redactor,
        calendars=MarketCapability(cas, "TEST"),
    )
    fills = FillStore(
        engine,
        "TEST",
        approvals,
        OpeningStore(engine, cas, "TEST"),
        policies,
        redactor,
        corporate_actions=guard,
    )
    plans.planning = PlanningStore(engine, plans.states, plans.markets, fills)
    plans.execution_policies = policies
    return plans


def thesis_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    submission = args.command in {
        "thesis-submit",
        "valuation-submit",
        "valuation-finalize",
        "decision-submit",
        "pcr-submit",
    }
    status_only = args.command.endswith("status")
    if submission and any(
        value is None
        for value in (
            args.command_file,
            args.key,
            args.max_attempts,
            args.elapsed_seconds,
            args.lease_seconds,
            args.backoff_seconds,
        )
    ):
        parser.error("thesis-submit requires command-file, key and all execution budgets")
    if not submission and args.run_id is None:
        parser.error("Explicit --run-id required")
    if not status_only and (args.limit is None or args.limit < 1):
        parser.error("Explicit positive --limit required")
    engine = None
    clock, secrets, redactor = SystemClock(), EnvironmentSecrets(), SecretRedactor()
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
        governance = GovernanceStore(engine, cas, "TEST", {POLICY_METHOD: evaluate_scope}, redactor)
        research = ResearchStore(
            engine,
            cas,
            "TEST",
            VerifiedCapability(cas, "TEST"),
            governance,
            GatewayCapability(engine, cas, "TEST", clock, logger, redactor),
            redactor,
        )
        thesis = ThesisStore(engine, cas, "TEST", research, governance, redactor)
        capability: ThesisStore | ValuationStore | DecisionStore | PlanStore = thesis
        definition, operation = DEFINITION, OPERATION
        if args.command.startswith("valuation-"):
            capability = ValuationStore(
                thesis, "FINALIZE" if "finalize" in args.command else "EXECUTE"
            )
            definition = capability.definition
            operation = BRANCH_OPERATION if "finalize" in args.command else EXEC_OPERATION
        elif args.command.startswith("decision-"):
            capability = DecisionStore(
                engine,
                cas,
                "TEST",
                thesis,
                ValuationStore(thesis, "FINALIZE"),
                governance,
                redactor,
            )
            definition, operation = DECISION_DEFINITION, DECISION_OPERATION
        if args.command.startswith("pcr-"):
            capability = build_plan_store(engine, cas, clock, logger, redactor)
            definition, operation = PCR_DEFINITION, PCR_OPERATION
        store = PostgresRuntime(
            engine,
            "TEST",
            definitions=frozenset({definition}),
            capabilities={operation: capability},
        )
        run = args.run_id
        if submission:
            run = store.admit_operation(
                args.key,
                definition,
                operation,
                json.loads(Path(args.command_file).read_bytes()),
                ExecutionPolicy(
                    args.max_attempts,
                    args.elapsed_seconds,
                    args.lease_seconds,
                    args.backoff_seconds,
                ),
                clock.now(),
            )
        if store.status(run)["definition"] != definition:
            raise ValueError("Exact workflow definition required")
        if not status_only:
            for _ in range(args.limit):
                if Runtime(store).tick(run, clock.now(), Event()) is None:
                    break
        status = store.status(run)
        print(json.dumps({**status, "artifacts": capability.inspect(run)}, default=str))
        return 0 if status["state"] == "SUCCEEDED" else 2
    except Exception:
        failure = (
            "PCR_COMMAND_FAILED" if args.command.startswith("pcr-") else "THESIS_COMMAND_FAILED"
        )
        logger.emit(
            "pcr" if args.command.startswith("pcr-") else "thesis",
            args.command,
            TraceContext("thesis-cli", args.run_id),
            failure_category=failure,
        )
        print(json.dumps({"ok": False, "failure_category": failure}))
        return 1
    finally:
        if engine is not None:
            engine.dispose()
