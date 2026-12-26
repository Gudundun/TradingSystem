"""Zero-dependency ADR-008 signal contracts, parameter bounds, and aggregation."""

from __future__ import annotations

from trading_system.signal_contracts.adapters import (
    CORE_PARAMETER_SPECS,
    adapt_multi_timeframe,
    adapt_relative_strength,
    adapt_wyckoff_m25,
)
from trading_system.signal_contracts.aggregator import (
    AGGREGATED_SIGNAL_SCHEMA,
    AggregatedSignalResult,
    aggregate_signal_vectors,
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
    "PARAMETER_SPEC_SCHEMA",
    "SIGNAL_VECTOR_SCHEMA",
    "AggregatedSignalResult",
    "ConflictStatus",
    "ConstitutionalParameterError",
    "MarketRegime",
    "ModuleSignalVector",
    "ParameterSpec",
    "adapt_multi_timeframe",
    "adapt_relative_strength",
    "adapt_wyckoff_m25",
    "aggregate_signal_vectors",
    "clamp",
    "piecewise_linear_ramp",
]
