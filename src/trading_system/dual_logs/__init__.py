"""ADR-008 Dual-Log Foundation: physically separated append-only ledgers.

Strictly separates two independent, append-only stores:
1. ``investment_time_capsule``: PIT-frozen daily regime, 6-judge signal vectors,
   conflict flags, shadow/manual actions (including watched-not-bought and
   vetoed candidates), and strictly forward-only 20/60 trading-day outcome
   backfills with post-mortem judge adjudication.
2. ``engineering_ops_health``: 18:35 pipeline run telemetry (timings, warnings,
   degradations) and pre-push quality gate runs (CI hygiene, cycle counts,
   forbidden-word scans, module bloat tracking).
"""

from trading_system.dual_logs.backfill import (
    DEFAULT_HORIZONS,
    adjudicate_judges_for_outcome,
    run_outcome_backfill,
)
from trading_system.dual_logs.models import (
    DUAL_LOGS_GOVERNANCE_FLAGS,
    ENGINEERING_LOG_ROOT_NAME,
    INVESTMENT_LOG_ROOT_NAME,
    DecisionActionEntry,
    InvestmentTimeCapsuleRecord,
    OutcomeBackfillEntry,
    PipelineRunHealthEntry,
    QualityGateHealthEntry,
    RegimeTransitionResult,
    WatchNotBoughtEntry,
    determine_buffered_regime,
)
from trading_system.dual_logs.storage import (
    DualLogStore,
    verify_jsonl_chain,
)

__all__ = [
    "DEFAULT_HORIZONS",
    "DUAL_LOGS_GOVERNANCE_FLAGS",
    "ENGINEERING_LOG_ROOT_NAME",
    "INVESTMENT_LOG_ROOT_NAME",
    "DecisionActionEntry",
    "DualLogStore",
    "InvestmentTimeCapsuleRecord",
    "OutcomeBackfillEntry",
    "PipelineRunHealthEntry",
    "QualityGateHealthEntry",
    "RegimeTransitionResult",
    "WatchNotBoughtEntry",
    "adjudicate_judges_for_outcome",
    "determine_buffered_regime",
    "run_outcome_backfill",
    "verify_jsonl_chain",
]
