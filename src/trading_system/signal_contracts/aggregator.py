"""ADR-008 L3 gated regime-conditional signal aggregation and conflict radar."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from trading_system.signal_contracts.models import (
    GOVERNANCE_FLAGS,
    ConflictStatus,
    MarketRegime,
    ModuleSignalVector,
)

AGGREGATED_SIGNAL_SCHEMA = "ts.signal_contracts.aggregated_signal@1.0"


@dataclass(frozen=True)
class AggregatedSignalResult:
    """White-box system aggregation result with hard veto & disagreement radar."""

    symbol: str
    as_of: str | None
    regime: MarketRegime
    system_gate: int
    system_score: float
    disagreement_variance: float
    disagreement_std: float
    effective_coverage: float
    conflict_status: ConflictStatus
    effective_weights: dict[str, float]
    veto_modules: tuple[str, ...]
    veto_reasons: tuple[str, ...]
    module_vectors: tuple[ModuleSignalVector, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": AGGREGATED_SIGNAL_SCHEMA,
            **GOVERNANCE_FLAGS,
            "symbol": self.symbol,
            "as_of": self.as_of,
            "regime": self.regime.value,
            "system_gate": self.system_gate,
            "system_score": self.system_score,
            "disagreement_variance": self.disagreement_variance,
            "disagreement_std": self.disagreement_std,
            "effective_coverage": self.effective_coverage,
            "conflict_status": self.conflict_status.value,
            "effective_weights": dict(self.effective_weights),
            "veto_modules": list(self.veto_modules),
            "veto_reasons": list(self.veto_reasons),
            "module_vectors": [v.to_dict() for v in self.module_vectors],
        }


def aggregate_signal_vectors(
    vectors: Sequence[ModuleSignalVector],
    *,
    regime: MarketRegime = MarketRegime.UNKNOWN,
    base_weights: Mapping[str, float] | None = None,
    conflict_variance_threshold: float = 0.25,
    mild_divergence_threshold: float = 0.10,
    min_effective_coverage: float = 0.15,
    epsilon: float = 1e-9,
) -> AggregatedSignalResult:
    """Aggregate standardized module vectors per ADR-008 L3 equations.

    1. Hard veto gate product: ``G_sys = prod(g_m)``.  Any ``g_m == 0`` forces
       ``system_gate = 0``, ``system_score = 0.0``, and ``VETOED``.
    2. Coverage-adaptive effective weights:
       ``w_tilde_m = (w_m(R) * c_m * kappa_m) / (sum_k(w_k(R) * c_k * kappa_k) + eps)``.
       Missing-data modules (``kappa_m == 0``) automatically yield zero weight
       instead of injecting a fake ``0.0`` directional vote.
    3. Disagreement radar:
       ``D_sys = sum_m w_tilde_m * (s_m - s_bar)^2``.
       High disagreement triggers ``CONFLICT_WAIT`` even when ``s_bar ~= 0``.
    """

    vec_tuple = tuple(vectors)
    if not vec_tuple:
        return AggregatedSignalResult(
            symbol="",
            as_of=None,
            regime=regime,
            system_gate=1,
            system_score=0.0,
            disagreement_variance=0.0,
            disagreement_std=0.0,
            effective_coverage=0.0,
            conflict_status=ConflictStatus.INSUFFICIENT_COVERAGE,
            effective_weights={},
            veto_modules=(),
            veto_reasons=(),
            module_vectors=(),
        )

    seen_ids: set[str] = set()
    for vec in vec_tuple:
        if vec.module_id in seen_ids:
            raise ValueError(f"Duplicate module_id in aggregation: {vec.module_id!r}")
        seen_ids.add(vec.module_id)

    symbol = vec_tuple[0].symbol
    as_of_dates = [v.as_of for v in vec_tuple if v.as_of]
    as_of = max(as_of_dates) if as_of_dates else None

    nominal_weights: dict[str, float] = {}
    for vec in vec_tuple:
        raw_w = 1.0 if base_weights is None else float(base_weights.get(vec.module_id, 0.0))
        if not math.isfinite(raw_w) or raw_w < 0.0:
            raise ValueError(f"Base weight for {vec.module_id!r} must be finite >= 0, got {raw_w}")
        nominal_weights[vec.module_id] = raw_w

    nominal_total = sum(nominal_weights.values())
    raw_active: dict[str, float] = {
        v.module_id: nominal_weights[v.module_id] * v.confidence * v.coverage
        for v in vec_tuple
    }
    active_total = sum(raw_active.values())

    effective_coverage = (
        sum(nominal_weights[v.module_id] * v.coverage for v in vec_tuple) / nominal_total
        if nominal_total > epsilon
        else 0.0
    )

    if active_total > epsilon:
        denom = active_total + epsilon
        eff_weights = {
            v.module_id: round(raw_active[v.module_id] / denom, 6) for v in vec_tuple
        }
        # Re-normalize exact unrounded weights for variance & mean precision
        unrounded = {v.module_id: raw_active[v.module_id] / active_total for v in vec_tuple}
        mean_score = sum(unrounded[v.module_id] * v.score for v in vec_tuple)
        disagreement_var = sum(
            unrounded[v.module_id] * ((v.score - mean_score) ** 2) for v in vec_tuple
        )
    else:
        eff_weights = {v.module_id: 0.0 for v in vec_tuple}
        mean_score = 0.0
        disagreement_var = 0.0

    veto_modules = tuple(v.module_id for v in vec_tuple if v.gate == 0)
    veto_reasons = tuple(
        reason
        for v in vec_tuple
        if v.gate == 0
        for reason in (v.veto_reasons or (f"{v.module_id}:HARD_VETO",))
    )
    system_gate = 0 if veto_modules else 1

    if system_gate == 0:
        conflict_status = ConflictStatus.VETOED
        final_score = 0.0
    elif active_total <= epsilon or effective_coverage < min_effective_coverage:
        conflict_status = ConflictStatus.INSUFFICIENT_COVERAGE
        final_score = 0.0
    elif disagreement_var >= conflict_variance_threshold:
        conflict_status = ConflictStatus.CONFLICT_WAIT
        final_score = mean_score
    elif disagreement_var >= mild_divergence_threshold:
        conflict_status = ConflictStatus.MILD_DIVERGENCE
        final_score = mean_score
    else:
        conflict_status = ConflictStatus.ALIGNED
        final_score = mean_score

    return AggregatedSignalResult(
        symbol=symbol,
        as_of=as_of,
        regime=regime,
        system_gate=system_gate,
        system_score=round(max(-1.0, min(1.0, final_score)), 6),
        disagreement_variance=round(max(0.0, disagreement_var), 6),
        disagreement_std=round(math.sqrt(max(0.0, disagreement_var)), 6),
        effective_coverage=round(max(0.0, min(1.0, effective_coverage)), 6),
        conflict_status=conflict_status,
        effective_weights=eff_weights,
        veto_modules=veto_modules,
        veto_reasons=veto_reasons,
        module_vectors=vec_tuple,
    )
