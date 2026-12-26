"""ADR-008 L1/L2 mathematical state contracts for white-box modular evaluation.

Zero dependencies on other ``trading_system`` packages so every domain engine
can import downward from ``signal_contracts`` with strictly zero cycles.

Governance boundary: all outputs remain ``status="PROPOSED"``,
``authority=False``, ``investment_value="UNKNOWN"``,
``live_execution_blocked=True``, and ``broker_connected=False``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

SIGNAL_VECTOR_SCHEMA = "ts.signal_contracts.module_signal_vector@1.0"
PARAMETER_SPEC_SCHEMA = "ts.signal_contracts.parameter_spec@1.0"

GOVERNANCE_FLAGS: MappingProxyType[str, Any] = MappingProxyType(
    {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "live_execution_blocked": True,
        "broker_connected": False,
    }
)


class ConstitutionalParameterError(ValueError):
    """Raised when an optimizer attempts to mutate a frozen constitutional bound."""


class MarketRegime(StrEnum):
    """Standardized market/style regime tags for regime-conditional weighting."""

    OFFENSIVE = "OFFENSIVE"
    CONSOLIDATION = "CONSOLIDATION"
    DEFENSIVE = "DEFENSIVE"
    UNKNOWN = "UNKNOWN"


class ConflictStatus(StrEnum):
    """System-level arbitration outcome from cross-module aggregation."""

    ALIGNED = "ALIGNED"
    MILD_DIVERGENCE = "MILD_DIVERGENCE"
    CONFLICT_WAIT = "CONFLICT_WAIT"
    VETOED = "VETOED"
    INSUFFICIENT_COVERAGE = "INSUFFICIENT_COVERAGE"


def _require_finite_float(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite real number, got {type(value).__name__}")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return num


def clamp(value: float, lower: float, upper: float) -> float:
    """Clamp ``value`` into ``[lower, upper]``."""

    if lower > upper:
        raise ValueError(f"clamp requires lower <= upper, got [{lower}, {upper}]")
    if value < lower:
        return lower
    if value > upper:
        return upper
    return value


def piecewise_linear_ramp(
    value: float | None,
    *,
    center: float,
    saturation: float,
) -> float | None:
    """ADR-008 L1 bounded piecewise-linear ramp: ``clip((x - a) / (b - a), -1, 1)``.

    Strictly honors Invariant #5 (``UNKNOWN != 0``): returns ``None`` when
    ``value`` is missing or non-finite.  Supports both ascending
    (``saturation > center``) and descending (``saturation < center``) ramps.
    """

    if value is None or isinstance(value, bool):
        return None
    x = float(value)
    if not math.isfinite(x):
        return None
    a = _require_finite_float("center", center)
    b = _require_finite_float("saturation", saturation)
    span = b - a
    if abs(span) < 1e-12:
        raise ValueError("center and saturation must differ")
    return round(clamp((x - a) / span, -1.0, 1.0), 6)


@dataclass(frozen=True)
class ParameterSpec:
    """Metadata specification separating frozen risk bounds from tunable params."""

    name: str
    prior_value: float
    mutable: bool
    min_bound: float | None = None
    max_bound: float | None = None
    unit: str = ""
    description_cn: str = ""

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("ParameterSpec.name must be non-empty")
        prior = _require_finite_float("prior_value", self.prior_value)
        object.__setattr__(self, "prior_value", prior)
        if not isinstance(self.mutable, bool):
            raise TypeError("ParameterSpec.mutable must be bool")
        if self.mutable:
            if self.min_bound is None or self.max_bound is None:
                raise ValueError(
                    f"Tunable parameter {self.name!r} must declare finite min_bound and max_bound"
                )
            lo = _require_finite_float("min_bound", self.min_bound)
            hi = _require_finite_float("max_bound", self.max_bound)
            if lo >= hi:
                raise ValueError(
                    f"Tunable parameter {self.name!r} requires min_bound < max_bound"
                )
            if not (lo <= prior <= hi):
                raise ValueError(
                    f"Tunable parameter {self.name!r} prior_value {prior} outside [{lo}, {hi}]"
                )
            object.__setattr__(self, "min_bound", lo)
            object.__setattr__(self, "max_bound", hi)

    def validate_candidate(self, candidate_value: float) -> float:
        """Validate a candidate parameter value against constitutional & physical bounds."""

        val = _require_finite_float("candidate_value", candidate_value)
        if not self.mutable:
            if abs(val - self.prior_value) > 1e-12:
                raise ConstitutionalParameterError(
                    f"Parameter {self.name!r} is constitutionally frozen "
                    f"(prior={self.prior_value}, attempted={val})"
                )
            return self.prior_value
        assert self.min_bound is not None and self.max_bound is not None
        if val < self.min_bound or val > self.max_bound:
            raise ValueError(
                f"Candidate {val} for {self.name!r} outside physical bounds "
                f"[{self.min_bound}, {self.max_bound}]"
            )
        return val

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PARAMETER_SPEC_SCHEMA,
            "name": self.name,
            "prior_value": self.prior_value,
            "mutable": self.mutable,
            "min_bound": self.min_bound,
            "max_bound": self.max_bound,
            "unit": self.unit,
            "description_cn": self.description_cn,
        }


@dataclass(frozen=True)
class ModuleSignalVector:
    """ADR-008 L2 standardized 5-tuple module output ``(g, s, c, kappa, r)``.

    - ``gate`` (g): ``0`` = hard veto block, ``1`` = pass.
    - ``score`` (s): standardized directional intensity in ``[-1.0, +1.0]``.
    - ``confidence`` (c): internal signal conviction in ``[0.0, 1.0]``.
    - ``coverage`` (kappa): input data completeness in ``[0.0, 1.0]``
      (``0.0`` represents missing data, strictly distinct from a neutral score).
    - ``regime`` (r): market/style regime tag.
    """

    module_id: str
    symbol: str
    as_of: str | None
    gate: int
    score: float
    confidence: float
    coverage: float
    regime: MarketRegime = MarketRegime.UNKNOWN
    config_version: str = "v1_uncalibrated"
    param_status: str = "V1_CANDIDATE_UNCALIBRATED"
    veto_reasons: tuple[str, ...] = ()
    evidence_note_cn: str = ""

    def __post_init__(self) -> None:
        if not self.module_id.strip():
            raise ValueError("module_id must be non-empty")
        if isinstance(self.gate, bool) or self.gate not in (0, 1):
            raise ValueError(f"gate must be integer 0 or 1, got {self.gate!r}")
        score = _require_finite_float("score", self.score)
        confidence = _require_finite_float("confidence", self.confidence)
        coverage = _require_finite_float("coverage", self.coverage)
        if not (-1.0 <= score <= 1.0):
            raise ValueError(f"score must be within [-1.0, 1.0], got {score}")
        if not (0.0 <= confidence <= 1.0):
            raise ValueError(f"confidence must be within [0.0, 1.0], got {confidence}")
        if not (0.0 <= coverage <= 1.0):
            raise ValueError(f"coverage must be within [0.0, 1.0], got {coverage}")
        regime = (
            self.regime
            if isinstance(self.regime, MarketRegime)
            else MarketRegime(str(self.regime).strip().upper())
        )
        object.__setattr__(self, "score", round(score, 6))
        object.__setattr__(self, "confidence", round(confidence, 6))
        object.__setattr__(self, "coverage", round(coverage, 6))
        object.__setattr__(self, "regime", regime)
        object.__setattr__(self, "veto_reasons", tuple(str(r) for r in self.veto_reasons))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SIGNAL_VECTOR_SCHEMA,
            **GOVERNANCE_FLAGS,
            "module_id": self.module_id,
            "symbol": self.symbol,
            "as_of": self.as_of,
            "gate": self.gate,
            "score": self.score,
            "confidence": self.confidence,
            "coverage": self.coverage,
            "regime": self.regime.value,
            "config_version": self.config_version,
            "param_status": self.param_status,
            "veto_reasons": list(self.veto_reasons),
            "evidence_note_cn": self.evidence_note_cn,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ModuleSignalVector:
        raw_regime = str(data.get("regime", MarketRegime.UNKNOWN.value)).strip().upper()
        try:
            regime = MarketRegime(raw_regime)
        except ValueError:
            regime = MarketRegime.UNKNOWN
        raw_vetoes = data.get("veto_reasons") or ()
        return cls(
            module_id=str(data["module_id"]),
            symbol=str(data.get("symbol", "")),
            as_of=str(data["as_of"]) if data.get("as_of") is not None else None,
            gate=int(data["gate"]),
            score=float(data["score"]),
            confidence=float(data["confidence"]),
            coverage=float(data["coverage"]),
            regime=regime,
            config_version=str(data.get("config_version", "v1_uncalibrated")),
            param_status=str(data.get("param_status", "V1_CANDIDATE_UNCALIBRATED")),
            veto_reasons=tuple(str(item) for item in raw_vetoes),
            evidence_note_cn=str(data.get("evidence_note_cn", "")),
        )
