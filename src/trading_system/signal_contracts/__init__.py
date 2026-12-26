"""Zero-dependency ADR-008 signal contracts, parameter bounds, aggregation, and evaluation."""

from __future__ import annotations

from trading_system.signal_contracts.adapters import (
    CORE_PARAMETER_SPECS,
    adapt_discipline_gate,
    adapt_expectation_v2,
    adapt_industry_supply_v2,
    adapt_multi_timeframe,
    adapt_relative_strength,
    adapt_wyckoff_m25,
)
from trading_system.signal_contracts.aggregator import (
    AGGREGATED_SIGNAL_SCHEMA,
    AggregatedSignalResult,
    aggregate_signal_vectors,
)
from trading_system.signal_contracts.evaluator import (
    MODULE_SCORECARD_SCHEMA,
    SYSTEM_ABLATION_SCHEMA,
    AblationEntry,
    ModuleScorecard,
    SignalObservation,
    SystemAblationReport,
    compute_icir,
    evaluate_module_scorecard,
    evaluate_system_ablation,
    spearman_rank_ic,
)
from trading_system.signal_contracts.models import (
    GOVERNANCE_FLAGS,
    PARAMETER_SPEC_SCHEMA,
    SIGNAL_VECTOR_SCHEMA,
    ConflictStatus,
    ConstitutionalParameterError,
    MarketRegime,
    ModuleSignalVector,
    ParameterSpec,
    clamp,
    piecewise_linear_ramp,
)

__all__ = [
    "AGGREGATED_SIGNAL_SCHEMA",
    "CORE_PARAMETER_SPECS",
    "GOVERNANCE_FLAGS",
    "MODULE_SCORECARD_SCHEMA",
    "PARAMETER_SPEC_SCHEMA",
    "SIGNAL_VECTOR_SCHEMA",
    "SYSTEM_ABLATION_SCHEMA",
    "AblationEntry",
    "AggregatedSignalResult",
    "ConflictStatus",
    "ConstitutionalParameterError",
    "MarketRegime",
    "ModuleScorecard",
    "ModuleSignalVector",
    "ParameterSpec",
    "SignalObservation",
    "SystemAblationReport",
    "adapt_discipline_gate",
    "adapt_expectation_v2",
    "adapt_industry_supply_v2",
    "adapt_multi_timeframe",
    "adapt_relative_strength",
    "adapt_wyckoff_m25",
    "aggregate_signal_vectors",
    "clamp",
    "compute_icir",
    "evaluate_module_scorecard",
    "evaluate_system_ablation",
    "piecewise_linear_ramp",
    "spearman_rank_ic",
]
