"""Deterministic expectation-gap and reverse-valuation engine for research audits.

This module is a pure standard-library port of the IDEA-005 research engine.
It performs no I/O, network access, database access, or wall-clock reads.
Every threshold and model parameter is injected explicitly and remains
``PROPOSED`` / uncalibrated; results are research candidates, not investment
proofs or authority-bearing decisions.
"""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import Enum, StrEnum
from typing import Any

__all__ = [
    "ActualEPS",
    "ActualMetric",
    "ConsensusSnapshot",
    "DcfInputs",
    "DedupeResult",
    "EntityKind",
    "EpsBasis",
    "EventDayMapping",
    "EventStudyConfig",
    "EventStudyResult",
    "ForecastRevisionResult",
    "ForecastVintage",
    "FrozenComparison",
    "FrozenForecast",
    "GridResult",
    "Idea005Config",
    "Identity",
    "ImpliedResult",
    "InputContractError",
    "IntervalComparison",
    "Precision",
    "QuarterlyEPS",
    "ReturnPoint",
    "SueResult",
    "SurpriseResult",
    "ValuationPoint",
    "assert_no_single_market_expectation",
    "balanced_accuracy",
    "brier_score",
    "build_expectation_gap",
    "compare_frozen_forecast",
    "compare_independent_interval",
    "consensus_snapshot",
    "dcf_applicability",
    "dedupe_frozen_forecasts",
    "eps_surprise_cons",
    "equity_value_per_share",
    "event_study",
    "forecast_error_metrics",
    "forecast_revision",
    "implied_discount_rate",
    "implied_growth",
    "implied_risk_premium",
    "k_from_capm",
    "k_from_rf_plus_premium",
    "map_disclosure_to_event_day",
    "pit_usability",
    "reverse_dcf_scenarios",
    "sensitivity_grid",
    "sue_seasonal",
    "validate_expectation_gap",
]

SCHEMA_ID = "idea.expectation-gap@0.1"
METHOD_REF = "idea005.method@0.1"
ENGINE_VERSION = "0.1.0"
GOVERNANCE_STATUS = "PROPOSED"
FORMAL_PROOF = False
INVESTMENT_VALUE = "UNKNOWN"
CALIBRATION_STATUS = "V1_CANDIDATE_UNCALIBRATED"


class InputContractError(ValueError):
    """Raised when inputs cannot be verified without silent repair."""


class EpsBasis(StrEnum):
    BASIC = "BASIC"
    DILUTED = "DILUTED"
    UNKNOWN = "UNKNOWN"


class EntityKind(StrEnum):
    STOCK = "STOCK"
    ETF = "ETF"
    FINANCIAL = "FINANCIAL"
    INDEX = "INDEX"
    OTHER = "OTHER"


class Identity(StrEnum):
    ANALYST = "ANALYST"
    SELF_FORECAST = "SELF_FORECAST"
    COMPANY_GUIDANCE = "COMPANY_GUIDANCE"


class Precision(StrEnum):
    DATETIME = "DATETIME"
    DATE = "DATE"


_PERIOD_BASES = {"FY", "SINGLE_QUARTER", "CUMULATIVE"}


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputContractError(f"{name} must be a finite number, got {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise InputContractError(f"{name} must be finite, got {value!r}")
    return result


def _positive(value: Any, name: str) -> float:
    result = _finite(value, name)
    if result <= 0:
        raise InputContractError(f"{name} must be > 0, got {result!r}")
    return result


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputContractError(f"{name} must be a non-empty string")
    return value.strip()


def _enum_text(value: Any, enum_cls: type[Enum], name: str) -> str:
    if isinstance(value, enum_cls):
        return str(value.value)
    try:
        return str(enum_cls(str(value).strip().upper()).value)
    except ValueError as exc:
        allowed = ", ".join(str(item.value) for item in enum_cls)
        raise InputContractError(f"{name} must be one of {allowed}; got {value!r}") from exc


def _as_datetime(value: Any, name: str) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    raise InputContractError(f"{name} must be a date or datetime")


def _as_date(value: Any, name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise InputContractError(f"{name} must be a date or datetime")


def _period_basis(value: str) -> str:
    normalized = _text(value, "period_basis").upper()
    if normalized not in _PERIOD_BASES:
        raise InputContractError(
            f"period_basis must be one of {sorted(_PERIOD_BASES)}; got {value!r}"
        )
    return normalized


def pit_usability(
    timestamp: datetime | date,
    precision: str | Precision,
    cutoff: datetime | date,
) -> tuple[bool, str | None]:
    """Return ``(usable, reason)`` for a conservative PIT availability check."""

    ts = _as_datetime(timestamp, "timestamp")
    cut = _as_datetime(cutoff, "cutoff")
    prec = _enum_text(precision, Precision, "precision")
    if prec == Precision.DATE.value:
        if ts.date() < cut.date():
            return True, None
        if ts.date() == cut.date():
            return False, "SAME_DAY_DATE_PRECISION"
        return False, "AFTER_CUTOFF"
    if ts <= cut:
        return True, None
    return False, "AFTER_CUTOFF"


def _to_jsonable(value: Any) -> Any:
    if hasattr(value, "as_dict") and callable(value.as_dict):
        return _to_jsonable(value.as_dict())
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


@dataclass(frozen=True)
class Idea005Config:
    """Uncalibrated research parameters. No value here is approved policy."""

    min_consensus_sample: int = 3
    dispersion_method: str = "SAMPLE_STD"
    require_analyst_id_for_revision: bool = True
    sue_history_k: int = 4
    sue_min_history: int = 4
    mape_min_abs_eps: float = 0.01
    dcf_rel_tol: float = 0.01
    dcf_root_tol: float = 1e-8
    dcf_scan_points: int = 200
    event_min_estimation_obs: int = 60
    event_min_event_obs: int = 1

    def __post_init__(self) -> None:
        if self.min_consensus_sample < 2:
            raise InputContractError("min_consensus_sample must be >= 2")
        if self.dispersion_method.upper() != "SAMPLE_STD":
            raise InputContractError("only SAMPLE_STD dispersion is supported in v0.1")
        if self.sue_history_k < 2:
            raise InputContractError("sue_history_k must be >= 2")
        if not (2 <= self.sue_min_history <= self.sue_history_k):
            raise InputContractError("sue_min_history must be in [2, sue_history_k]")
        _positive(self.mape_min_abs_eps, "mape_min_abs_eps")
        _positive(self.dcf_rel_tol, "dcf_rel_tol")
        _positive(self.dcf_root_tol, "dcf_root_tol")
        if self.dcf_scan_points < 8:
            raise InputContractError("dcf_scan_points must be >= 8")
        if self.event_min_estimation_obs < 2:
            raise InputContractError("event_min_estimation_obs must be >= 2")
        if self.event_min_event_obs < 1:
            raise InputContractError("event_min_event_obs must be >= 1")

    @property
    def normalized_dispersion_method(self) -> str:
        return self.dispersion_method.upper()


@dataclass(frozen=True)
class ForecastVintage:
    """One analyst/source EPS forecast for one target period and vintage."""

    analyst_id: str | None
    source_id: str
    target_fiscal_year: int
    target_period: str
    currency: str
    eps_basis: str
    eps: float
    issued_at: datetime
    period_basis: str = "FY"
    issued_precision: str = "DATETIME"
    org: str | None = None
    source_ref: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_id", _text(self.source_id, "source_id"))
        object.__setattr__(
            self,
            "target_period",
            _text(self.target_period, "target_period").upper(),
        )
        object.__setattr__(self, "currency", _text(self.currency, "currency").upper())
        object.__setattr__(
            self,
            "eps_basis",
            _enum_text(self.eps_basis, EpsBasis, "eps_basis"),
        )
        object.__setattr__(self, "period_basis", _period_basis(self.period_basis))
        object.__setattr__(
            self,
            "issued_precision",
            _enum_text(self.issued_precision, Precision, "issued_precision"),
        )
        object.__setattr__(self, "eps", _finite(self.eps, "eps"))
        object.__setattr__(self, "issued_at", _as_datetime(self.issued_at, "issued_at"))
        if isinstance(self.target_fiscal_year, bool) or not isinstance(
            self.target_fiscal_year, int
        ):
            raise InputContractError("target_fiscal_year must be an integer")
        if self.analyst_id is not None:
            object.__setattr__(self, "analyst_id", _text(self.analyst_id, "analyst_id"))


@dataclass(frozen=True)
class ActualEPS:
    """One reported EPS value with its disclosure timestamp and basis."""

    fiscal_year: int
    period: str
    currency: str
    eps_basis: str
    value: float
    published_at: datetime
    period_basis: str = "FY"
    published_precision: str = "DATETIME"
    source_ref: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "period", _text(self.period, "period").upper())
        object.__setattr__(self, "currency", _text(self.currency, "currency").upper())
        object.__setattr__(
            self,
            "eps_basis",
            _enum_text(self.eps_basis, EpsBasis, "eps_basis"),
        )
        object.__setattr__(self, "period_basis", _period_basis(self.period_basis))
        object.__setattr__(
            self,
            "published_precision",
            _enum_text(self.published_precision, Precision, "published_precision"),
        )
        object.__setattr__(self, "value", _finite(self.value, "value"))
        object.__setattr__(
            self,
            "published_at",
            _as_datetime(self.published_at, "published_at"),
        )
        if isinstance(self.fiscal_year, bool) or not isinstance(self.fiscal_year, int):
            raise InputContractError("fiscal_year must be an integer")


@dataclass(frozen=True)
class ConsensusSnapshot:
    status: str
    target_fiscal_year: int
    target_period: str
    period_basis: str
    currency: str
    eps_basis: str
    cutoff: datetime
    median: float | None
    dispersion: float | None
    dispersion_method: str
    n_raw: int
    n_unique: int
    n_used: int
    n_future_excluded: int
    n_same_day_pit_blocked: int
    n_unidentified_analyst: int
    reason: str | None
    members: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "target_fiscal_year": self.target_fiscal_year,
            "target_period": self.target_period,
            "period_basis": self.period_basis,
            "currency": self.currency,
            "eps_basis": self.eps_basis,
            "cutoff": self.cutoff.isoformat(),
            "median": self.median,
            "dispersion": self.dispersion,
            "dispersion_method": self.dispersion_method,
            "n_raw": self.n_raw,
            "n_unique": self.n_unique,
            "n_used": self.n_used,
            "n_future_excluded": self.n_future_excluded,
            "n_same_day_pit_blocked": self.n_same_day_pit_blocked,
            "n_unidentified_analyst": self.n_unidentified_analyst,
            "reason": self.reason,
            "members": list(self.members),
        }


def _collect_members(
    vintages: Sequence[ForecastVintage],
    *,
    target_fiscal_year: int,
    target_period: str,
    period_basis: str,
    currency: str,
    eps_basis: str,
    cutoff: datetime,
    config: Idea005Config,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Filter vintages to the target and keep the latest pre-cutoff per identity."""

    if eps_basis == EpsBasis.UNKNOWN.value:
        raise InputContractError("eps_basis=UNKNOWN cannot be verified; refuse to compute")
    if currency == "UNKNOWN":
        raise InputContractError("currency=UNKNOWN cannot be verified; refuse to compute")
    if not isinstance(target_fiscal_year, int) or isinstance(target_fiscal_year, bool):
        raise InputContractError("target_fiscal_year must be an integer")
    period = _text(target_period, "target_period").upper()
    basis = _period_basis(period_basis)
    currency = _text(currency, "currency").upper()

    latest: dict[str, dict[str, Any]] = {}
    stats = {
        "n_raw": 0,
        "n_future_excluded": 0,
        "n_same_day_pit_blocked": 0,
        "n_unidentified_analyst": 0,
        "n_target_mismatch_ignored": 0,
    }
    for vintage in vintages:
        if not isinstance(vintage, ForecastVintage):
            raise InputContractError("vintages must contain ForecastVintage objects")
        if vintage.target_fiscal_year != target_fiscal_year or vintage.target_period != period:
            stats["n_target_mismatch_ignored"] += 1
            continue
        if vintage.currency != currency:
            raise InputContractError(
                f"currency mismatch: vintage {vintage.source_id} is "
                f"{vintage.currency}, expected {currency}"
            )
        if vintage.period_basis != basis:
            raise InputContractError(
                f"period_basis mismatch: vintage {vintage.source_id} is "
                f"{vintage.period_basis}, expected {basis}"
            )
        if vintage.eps_basis != eps_basis:
            raise InputContractError(
                f"EPS basis mismatch: vintage {vintage.source_id} is "
                f"{vintage.eps_basis}, expected {eps_basis}"
            )
        usable, reason = pit_usability(vintage.issued_at, vintage.issued_precision, cutoff)
        if not usable:
            if reason == "SAME_DAY_DATE_PRECISION":
                stats["n_same_day_pit_blocked"] += 1
            else:
                stats["n_future_excluded"] += 1
            continue
        stats["n_raw"] += 1
        identity = (
            f"ANALYST:{vintage.analyst_id}" if vintage.analyst_id else f"SOURCE:{vintage.source_id}"
        )
        if not vintage.analyst_id:
            stats["n_unidentified_analyst"] += 1
        member = {
            "identity": identity,
            "analyst_id": vintage.analyst_id,
            "source_id": vintage.source_id,
            "org": vintage.org,
            "eps": vintage.eps,
            "issued_at": vintage.issued_at.isoformat(),
            "issued_precision": vintage.issued_precision,
            "source_ref": vintage.source_ref,
        }
        previous = latest.get(identity)
        if previous is None:
            latest[identity] = member
            continue
        previous_at = datetime.fromisoformat(previous["issued_at"])
        if vintage.issued_at > previous_at:
            latest[identity] = member
        elif vintage.issued_at == previous_at and not math.isclose(
            vintage.eps,
            float(previous["eps"]),
            rel_tol=0.0,
            abs_tol=1e-12,
        ):
            raise InputContractError(
                f"ambiguous latest vintage for {identity}: same timestamp, different EPS"
            )
    members = sorted(
        latest.values(),
        key=lambda item: (str(item["identity"]), str(item["issued_at"])),
    )
    return members, stats


def consensus_snapshot(
    vintages: Sequence[ForecastVintage],
    *,
    target_fiscal_year: int,
    target_period: str,
    currency: str,
    eps_basis: str,
    cutoff: datetime,
    period_basis: str = "FY",
    config: Idea005Config | None = None,
) -> ConsensusSnapshot:
    """Build the prior-consensus snapshot known at ``cutoff``."""

    cfg = config or Idea005Config()
    cutoff = _as_datetime(cutoff, "cutoff")
    basis = _period_basis(period_basis)
    currency_norm = _text(currency, "currency").upper()
    eps_basis_norm = _enum_text(eps_basis, EpsBasis, "eps_basis")
    period = _text(target_period, "target_period").upper()

    members, stats = _collect_members(
        vintages,
        target_fiscal_year=target_fiscal_year,
        target_period=period,
        period_basis=basis,
        currency=currency_norm,
        eps_basis=eps_basis_norm,
        cutoff=cutoff,
        config=cfg,
    )
    n_unique = len(members)
    if n_unique == 0:
        if stats["n_same_day_pit_blocked"] > 0:
            empty_reason = "ONLY_SAME_DAY_DATE_PRECISION"
        elif stats["n_future_excluded"] > 0:
            empty_reason = "NO_PRE_CUTOFF_VINTAGE"
        elif stats["n_target_mismatch_ignored"] > 0:
            empty_reason = "NO_VINTAGE_FOR_TARGET_PERIOD"
        else:
            empty_reason = "NO_VINTAGE"
        return ConsensusSnapshot(
            status="NOT_TESTABLE",
            target_fiscal_year=target_fiscal_year,
            target_period=period,
            period_basis=basis,
            currency=currency_norm,
            eps_basis=eps_basis_norm,
            cutoff=cutoff,
            median=None,
            dispersion=None,
            dispersion_method=cfg.normalized_dispersion_method,
            n_raw=stats["n_raw"],
            n_unique=0,
            n_used=0,
            n_future_excluded=stats["n_future_excluded"],
            n_same_day_pit_blocked=stats["n_same_day_pit_blocked"],
            n_unidentified_analyst=stats["n_unidentified_analyst"],
            reason=empty_reason,
            members=(),
        )

    values = [float(member["eps"]) for member in members]
    median = statistics.median(values)
    dispersion = statistics.stdev(values) if n_unique >= 2 else None
    if n_unique < cfg.min_consensus_sample:
        status = "UNKNOWN"
        reason: str | None = "INSUFFICIENT_SAMPLE"
    elif dispersion is None:
        status = "UNKNOWN"
        reason = "DISPERSION_UNDEFINED"
    elif dispersion == 0.0:
        status = "UNDEFINED"
        reason = "ZERO_DISPERSION"
    else:
        status = "COMPUTED"
        reason = None
    return ConsensusSnapshot(
        status=status,
        target_fiscal_year=target_fiscal_year,
        target_period=period,
        period_basis=basis,
        currency=currency_norm,
        eps_basis=eps_basis_norm,
        cutoff=cutoff,
        median=median,
        dispersion=dispersion,
        dispersion_method=cfg.normalized_dispersion_method,
        n_raw=stats["n_raw"],
        n_unique=n_unique,
        n_used=n_unique,
        n_future_excluded=stats["n_future_excluded"],
        n_same_day_pit_blocked=stats["n_same_day_pit_blocked"],
        n_unidentified_analyst=stats["n_unidentified_analyst"],
        reason=reason,
        members=tuple(members),
    )


@dataclass(frozen=True)
class SurpriseResult:
    status: str
    standardized_surprise: float | None
    raw_eps_diff: float | None
    median_forecast: float | None
    dispersion: float | None
    n_used: int
    actual_value: float
    sign: str | None
    reason: str | None
    consensus_status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "standardized_surprise": self.standardized_surprise,
            "raw_eps_diff": self.raw_eps_diff,
            "median_forecast": self.median_forecast,
            "dispersion": self.dispersion,
            "n_used": self.n_used,
            "actual_value": self.actual_value,
            "sign": self.sign,
            "reason": self.reason,
            "consensus_status": self.consensus_status,
            "metric_id": "EPS_SURPRISE_CONS",
        }


def eps_surprise_cons(
    actual: ActualEPS,
    consensus: ConsensusSnapshot,
    *,
    cutoff: datetime,
    config: Idea005Config | None = None,
) -> SurpriseResult:
    """``(actual - median forecast) / dispersion`` with strict PIT and basis checks."""

    cfg = config or Idea005Config()
    _ = cfg
    cutoff = _as_datetime(cutoff, "cutoff")
    if not isinstance(actual, ActualEPS):
        raise InputContractError("actual must be an ActualEPS")
    if not isinstance(consensus, ConsensusSnapshot):
        raise InputContractError("consensus must be a ConsensusSnapshot")
    if actual.fiscal_year != consensus.target_fiscal_year:
        raise InputContractError("fiscal year mismatch between actual and consensus")
    if actual.period.upper() != consensus.target_period:
        raise InputContractError("target period mismatch between actual and consensus")
    if actual.period_basis != consensus.period_basis:
        raise InputContractError("period basis mismatch between actual and consensus")
    if actual.currency != consensus.currency:
        raise InputContractError("currency mismatch between actual and consensus")
    if actual.eps_basis != consensus.eps_basis:
        raise InputContractError("EPS basis mismatch between actual and consensus")

    usable, reason = pit_usability(actual.published_at, actual.published_precision, cutoff)
    if not usable:
        return SurpriseResult(
            status="PIT_BLOCKED",
            standardized_surprise=None,
            raw_eps_diff=None,
            median_forecast=consensus.median,
            dispersion=consensus.dispersion,
            n_used=consensus.n_used,
            actual_value=actual.value,
            sign=None,
            reason=reason,
            consensus_status=consensus.status,
        )

    if consensus.status == "NOT_TESTABLE" or consensus.median is None:
        return SurpriseResult(
            status="NOT_TESTABLE",
            standardized_surprise=None,
            raw_eps_diff=None,
            median_forecast=None,
            dispersion=None,
            n_used=0,
            actual_value=actual.value,
            sign=None,
            reason=consensus.reason or "NO_PRIOR_CONSENSUS",
            consensus_status=consensus.status,
        )

    raw_diff = actual.value - consensus.median
    sign = "POSITIVE" if raw_diff > 0 else "NEGATIVE" if raw_diff < 0 else "ZERO"
    if consensus.status == "COMPUTED":
        assert consensus.dispersion is not None
        standardized: float | None = raw_diff / consensus.dispersion
        status = "COMPUTED"
        result_reason: str | None = None
    elif consensus.status == "UNDEFINED":
        standardized = None
        status = "UNDEFINED"
        result_reason = consensus.reason or "ZERO_DISPERSION"
    else:
        standardized = None
        status = "UNKNOWN"
        result_reason = consensus.reason or "INSUFFICIENT_SAMPLE"
    return SurpriseResult(
        status=status,
        standardized_surprise=standardized,
        raw_eps_diff=raw_diff,
        median_forecast=consensus.median,
        dispersion=consensus.dispersion,
        n_used=consensus.n_used,
        actual_value=actual.value,
        sign=sign,
        reason=result_reason,
        consensus_status=consensus.status,
    )


@dataclass(frozen=True)
class ForecastRevisionResult:
    status: str
    prev_cutoff: datetime
    curr_cutoff: datetime
    prev_mean: float | None
    curr_mean: float | None
    total_change: float | None
    matched_n: int
    matched_revision_mean: float | None
    matched_revision_median: float | None
    matched_contribution: float | None
    entrant_n: int
    entrant_contribution: float | None
    exit_n: int
    exit_contribution: float | None
    composition_contribution: float | None
    composition_share: float | None
    decomposition_residual: float | None
    identity_status: str
    reason: str | None
    per_analyst: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "prev_cutoff": self.prev_cutoff.isoformat(),
            "curr_cutoff": self.curr_cutoff.isoformat(),
            "prev_mean": self.prev_mean,
            "curr_mean": self.curr_mean,
            "total_change": self.total_change,
            "matched_n": self.matched_n,
            "matched_revision_mean": self.matched_revision_mean,
            "matched_revision_median": self.matched_revision_median,
            "matched_contribution": self.matched_contribution,
            "entrant_n": self.entrant_n,
            "entrant_contribution": self.entrant_contribution,
            "exit_n": self.exit_n,
            "exit_contribution": self.exit_contribution,
            "composition_contribution": self.composition_contribution,
            "composition_share": self.composition_share,
            "decomposition_residual": self.decomposition_residual,
            "identity_status": self.identity_status,
            "reason": self.reason,
            "per_analyst": list(self.per_analyst),
            "metric_id": "FORECAST_REVISION",
        }


def forecast_revision(
    prev_vintages: Sequence[ForecastVintage],
    curr_vintages: Sequence[ForecastVintage],
    *,
    target_fiscal_year: int,
    target_period: str,
    currency: str,
    eps_basis: str,
    prev_cutoff: datetime,
    curr_cutoff: datetime,
    period_basis: str = "FY",
    config: Idea005Config | None = None,
) -> ForecastRevisionResult:
    """Decompose consensus mean change into matched, entry and exit parts."""

    cfg = config or Idea005Config()
    prev_cutoff = _as_datetime(prev_cutoff, "prev_cutoff")
    curr_cutoff = _as_datetime(curr_cutoff, "curr_cutoff")
    if curr_cutoff <= prev_cutoff:
        raise InputContractError("curr_cutoff must be after prev_cutoff")
    basis = _period_basis(period_basis)
    currency_norm = _text(currency, "currency").upper()
    eps_basis_norm = _enum_text(eps_basis, EpsBasis, "eps_basis")
    period = _text(target_period, "target_period").upper()

    prev_members, prev_stats = _collect_members(
        prev_vintages,
        target_fiscal_year=target_fiscal_year,
        target_period=period,
        period_basis=basis,
        currency=currency_norm,
        eps_basis=eps_basis_norm,
        cutoff=prev_cutoff,
        config=cfg,
    )
    curr_members, curr_stats = _collect_members(
        curr_vintages,
        target_fiscal_year=target_fiscal_year,
        target_period=period,
        period_basis=basis,
        currency=currency_norm,
        eps_basis=eps_basis_norm,
        cutoff=curr_cutoff,
        config=cfg,
    )
    identity_status = "MATCHED_BY_ANALYST_ID"
    if prev_stats["n_unidentified_analyst"] or curr_stats["n_unidentified_analyst"]:
        identity_status = "UNKNOWN_IDENTITY_PRESENT"
    if cfg.require_analyst_id_for_revision and identity_status != "MATCHED_BY_ANALYST_ID":
        return ForecastRevisionResult(
            status="UNKNOWN",
            prev_cutoff=prev_cutoff,
            curr_cutoff=curr_cutoff,
            prev_mean=None,
            curr_mean=None,
            total_change=None,
            matched_n=0,
            matched_revision_mean=None,
            matched_revision_median=None,
            matched_contribution=None,
            entrant_n=0,
            entrant_contribution=None,
            exit_n=0,
            exit_contribution=None,
            composition_contribution=None,
            composition_share=None,
            decomposition_residual=None,
            identity_status=identity_status,
            reason="ANALYST_IDENTITY_MISSING",
            per_analyst=(),
        )

    if not prev_members or not curr_members:
        return ForecastRevisionResult(
            status="NOT_TESTABLE",
            prev_cutoff=prev_cutoff,
            curr_cutoff=curr_cutoff,
            prev_mean=None,
            curr_mean=None,
            total_change=None,
            matched_n=0,
            matched_revision_mean=None,
            matched_revision_median=None,
            matched_contribution=None,
            entrant_n=0,
            entrant_contribution=None,
            exit_n=0,
            exit_contribution=None,
            composition_contribution=None,
            composition_share=None,
            decomposition_residual=None,
            identity_status=identity_status,
            reason=("NO_PRE_CUTOFF_VINTAGE" if not prev_members else "NO_CURRENT_VINTAGE"),
            per_analyst=(),
        )

    prev_map = {str(member["identity"]): float(member["eps"]) for member in prev_members}
    curr_map = {str(member["identity"]): float(member["eps"]) for member in curr_members}
    prev_mean = statistics.fmean(prev_map.values())
    curr_mean = statistics.fmean(curr_map.values())
    total_change = curr_mean - prev_mean

    matched_ids = sorted(set(prev_map) & set(curr_map))
    entrant_ids = sorted(set(curr_map) - set(prev_map))
    exit_ids = sorted(set(prev_map) - set(curr_map))
    n_c = len(curr_map)
    n_m = len(matched_ids)
    n_e = len(entrant_ids)
    n_x = len(exit_ids)

    diffs = [curr_map[key] - prev_map[key] for key in matched_ids]
    matched_revision_mean = statistics.fmean(diffs) if diffs else None
    matched_revision_median = statistics.median(diffs) if diffs else None
    matched_contribution = (
        (n_m / n_c) * matched_revision_mean if matched_revision_mean is not None else 0.0
    )

    entrant_contribution = 0.0
    if entrant_ids:
        entrant_mean = statistics.fmean(curr_map[key] for key in entrant_ids)
        entrant_contribution = (n_e / n_c) * (entrant_mean - prev_mean)
    exit_contribution = 0.0
    if exit_ids:
        exit_mean = statistics.fmean(prev_map[key] for key in exit_ids)
        exit_contribution = (n_x / n_c) * (prev_mean - exit_mean)

    composition_contribution = entrant_contribution + exit_contribution
    residual = total_change - (matched_contribution + composition_contribution)
    composition_share = (
        abs(composition_contribution) / abs(total_change) if total_change != 0 else None
    )
    per_analyst: list[dict[str, Any]] = []
    for key in matched_ids:
        per_analyst.append(
            {
                "identity": key,
                "prev_eps": prev_map[key],
                "curr_eps": curr_map[key],
                "revision": curr_map[key] - prev_map[key],
                "role": "MATCHED",
            }
        )
    for key in entrant_ids:
        per_analyst.append(
            {
                "identity": key,
                "prev_eps": None,
                "curr_eps": curr_map[key],
                "revision": None,
                "role": "ENTRANT",
            }
        )
    for key in exit_ids:
        per_analyst.append(
            {
                "identity": key,
                "prev_eps": prev_map[key],
                "curr_eps": None,
                "revision": None,
                "role": "EXIT",
            }
        )
    return ForecastRevisionResult(
        status="COMPUTED",
        prev_cutoff=prev_cutoff,
        curr_cutoff=curr_cutoff,
        prev_mean=prev_mean,
        curr_mean=curr_mean,
        total_change=total_change,
        matched_n=n_m,
        matched_revision_mean=matched_revision_mean,
        matched_revision_median=matched_revision_median,
        matched_contribution=matched_contribution,
        entrant_n=n_e,
        entrant_contribution=entrant_contribution,
        exit_n=n_x,
        exit_contribution=exit_contribution,
        composition_contribution=composition_contribution,
        composition_share=composition_share,
        decomposition_residual=residual,
        identity_status=identity_status,
        reason=None,
        per_analyst=tuple(per_analyst),
    )


@dataclass(frozen=True)
class QuarterlyEPS:
    fiscal_year: int
    fiscal_quarter: int
    value: float
    published_at: datetime
    currency: str
    published_precision: str = "DATETIME"
    is_single_quarter: bool = True
    source_ref: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.fiscal_year, bool) or not isinstance(self.fiscal_year, int):
            raise InputContractError("fiscal_year must be an integer")
        if self.fiscal_quarter not in (1, 2, 3, 4):
            raise InputContractError("fiscal_quarter must be 1..4")
        object.__setattr__(self, "value", _finite(self.value, "value"))
        object.__setattr__(
            self,
            "published_at",
            _as_datetime(self.published_at, "published_at"),
        )
        object.__setattr__(self, "currency", _text(self.currency, "currency").upper())
        object.__setattr__(
            self,
            "published_precision",
            _enum_text(self.published_precision, Precision, "published_precision"),
        )
        if not isinstance(self.is_single_quarter, bool):
            raise InputContractError("is_single_quarter must be boolean")


@dataclass(frozen=True)
class SueResult:
    status: str
    value: float | None
    current_diff: float | None
    historical_std: float | None
    n_history: int
    reason: str | None
    metric_id: str = "SUE_SEASONAL"
    is_consensus_sue: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "value": self.value,
            "current_diff": self.current_diff,
            "historical_std": self.historical_std,
            "n_history": self.n_history,
            "reason": self.reason,
            "metric_id": self.metric_id,
            "is_consensus_sue": self.is_consensus_sue,
        }


def _quarter_index(fiscal_year: int, fiscal_quarter: int) -> int:
    return fiscal_year * 4 + (fiscal_quarter - 1)


def sue_seasonal(
    series: Sequence[QuarterlyEPS],
    *,
    current_fiscal_year: int,
    current_fiscal_quarter: int,
    cutoff: datetime,
    config: Idea005Config | None = None,
) -> SueResult:
    """Seasonal random-walk SUE, explicitly not a consensus SUE."""

    cfg = config or Idea005Config()
    cutoff = _as_datetime(cutoff, "cutoff")
    points: dict[int, QuarterlyEPS] = {}
    for point in series:
        if not isinstance(point, QuarterlyEPS):
            raise InputContractError("series must contain QuarterlyEPS objects")
        if not point.is_single_quarter:
            raise InputContractError(
                "SUE_SEASONAL requires single-quarter EPS; cumulative values are refused"
            )
        index = _quarter_index(point.fiscal_year, point.fiscal_quarter)
        if index in points:
            raise InputContractError(
                f"duplicate quarterly EPS for {point.fiscal_year}Q{point.fiscal_quarter}"
            )
        points[index] = point
    if not points:
        return SueResult(
            status="NOT_TESTABLE",
            value=None,
            current_diff=None,
            historical_std=None,
            n_history=0,
            reason="NO_DATA",
        )

    currencies = {point.currency for point in points.values()}
    if len(currencies) != 1:
        raise InputContractError("currency mismatch inside quarterly EPS series")

    current_index = _quarter_index(current_fiscal_year, current_fiscal_quarter)
    current_point = points.get(current_index)
    if current_point is None:
        return SueResult(
            status="NOT_TESTABLE",
            value=None,
            current_diff=None,
            historical_std=None,
            n_history=0,
            reason="CURRENT_QUARTER_MISSING",
        )
    usable, reason = pit_usability(
        current_point.published_at,
        current_point.published_precision,
        cutoff,
    )
    if not usable:
        return SueResult(
            status="PIT_BLOCKED",
            value=None,
            current_diff=None,
            historical_std=None,
            n_history=0,
            reason=reason,
        )

    def seasonal_diff(index: int) -> tuple[float | None, str | None]:
        now = points.get(index)
        prior = points.get(index - 4)
        if now is None:
            return None, "MISSING_CURRENT_QUARTER"
        if prior is None:
            return None, "MISSING_YEAR_AGO_QUARTER"
        ok_now, reason_now = pit_usability(
            now.published_at,
            now.published_precision,
            cutoff,
        )
        if not ok_now:
            return None, reason_now
        ok_prior, reason_prior = pit_usability(
            prior.published_at,
            prior.published_precision,
            cutoff,
        )
        if not ok_prior:
            return None, reason_prior
        return now.value - prior.value, None

    current_diff, current_reason = seasonal_diff(current_index)
    if current_diff is None:
        return SueResult(
            status="NOT_TESTABLE",
            value=None,
            current_diff=None,
            historical_std=None,
            n_history=0,
            reason=current_reason,
        )

    historical: list[float] = []
    for step in range(1, cfg.sue_history_k + 1):
        diff, _ = seasonal_diff(current_index - step)
        if diff is not None:
            historical.append(diff)
    n_history = len(historical)
    if n_history < cfg.sue_min_history:
        return SueResult(
            status="UNKNOWN",
            value=None,
            current_diff=current_diff,
            historical_std=None,
            n_history=n_history,
            reason="INSUFFICIENT_HISTORY",
        )
    std = statistics.stdev(historical)
    if std == 0.0:
        return SueResult(
            status="UNDEFINED",
            value=None,
            current_diff=current_diff,
            historical_std=0.0,
            n_history=n_history,
            reason="ZERO_HISTORICAL_STD",
        )
    return SueResult(
        status="COMPUTED",
        value=current_diff / std,
        current_diff=current_diff,
        historical_std=std,
        n_history=n_history,
        reason=None,
    )


@dataclass(frozen=True)
class FrozenForecast:
    forecast_id: str
    identity: str
    target_fiscal_year: int
    target_period: str
    metric: str
    currency: str
    basis: str
    frozen_at: datetime
    source_ref: str
    point_value: float | None = None
    low_value: float | None = None
    high_value: float | None = None
    frozen_precision: str = "DATETIME"
    period_basis: str = "FY"
    independent_source_id: str | None = None
    copied_from: str | None = None
    content_fingerprint: str | None = None
    notes: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "forecast_id", _text(self.forecast_id, "forecast_id"))
        object.__setattr__(self, "identity", _enum_text(self.identity, Identity, "identity"))
        if self.identity == Identity.ANALYST.value:
            raise InputContractError(
                "FrozenForecast identity must be SELF_FORECAST or COMPANY_GUIDANCE"
            )
        object.__setattr__(
            self,
            "target_period",
            _text(self.target_period, "target_period").upper(),
        )
        object.__setattr__(self, "metric", _text(self.metric, "metric").upper())
        object.__setattr__(self, "currency", _text(self.currency, "currency").upper())
        object.__setattr__(self, "basis", _text(self.basis, "basis").upper())
        object.__setattr__(self, "period_basis", _period_basis(self.period_basis))
        object.__setattr__(
            self,
            "frozen_precision",
            _enum_text(self.frozen_precision, Precision, "frozen_precision"),
        )
        object.__setattr__(self, "frozen_at", _as_datetime(self.frozen_at, "frozen_at"))
        object.__setattr__(self, "source_ref", _text(self.source_ref, "source_ref"))
        if isinstance(self.target_fiscal_year, bool) or not isinstance(
            self.target_fiscal_year, int
        ):
            raise InputContractError("target_fiscal_year must be an integer")
        has_point = self.point_value is not None
        has_range = self.low_value is not None or self.high_value is not None
        if has_point and has_range:
            raise InputContractError("supply either point_value or low/high, not both")
        if not has_point and not has_range:
            raise InputContractError("supply point_value or low/high")
        if has_point:
            object.__setattr__(self, "point_value", _finite(self.point_value, "point_value"))
        else:
            if self.low_value is None or self.high_value is None:
                raise InputContractError("both low_value and high_value are required for a range")
            low = _finite(self.low_value, "low_value")
            high = _finite(self.high_value, "high_value")
            if low > high:
                raise InputContractError("low_value must be <= high_value")
            object.__setattr__(self, "low_value", low)
            object.__setattr__(self, "high_value", high)

    @property
    def is_range(self) -> bool:
        return self.point_value is None


@dataclass(frozen=True)
class ActualMetric:
    fiscal_year: int
    period: str
    metric: str
    currency: str
    basis: str
    value: float
    published_at: datetime
    period_basis: str = "FY"
    published_precision: str = "DATETIME"
    source_ref: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.fiscal_year, bool) or not isinstance(self.fiscal_year, int):
            raise InputContractError("fiscal_year must be an integer")
        object.__setattr__(self, "period", _text(self.period, "period").upper())
        object.__setattr__(self, "metric", _text(self.metric, "metric").upper())
        object.__setattr__(self, "currency", _text(self.currency, "currency").upper())
        object.__setattr__(self, "basis", _text(self.basis, "basis").upper())
        object.__setattr__(self, "period_basis", _period_basis(self.period_basis))
        object.__setattr__(self, "value", _finite(self.value, "value"))
        object.__setattr__(
            self,
            "published_at",
            _as_datetime(self.published_at, "published_at"),
        )
        object.__setattr__(
            self,
            "published_precision",
            _enum_text(self.published_precision, Precision, "published_precision"),
        )


@dataclass(frozen=True)
class FrozenComparison:
    status: str
    identity: str
    forecast_id: str
    target_fiscal_year: int
    target_period: str
    metric: str
    forecast_point: float | None
    forecast_low: float | None
    forecast_high: float | None
    actual_value: float | None
    signed_error: float | None
    absolute_error: float | None
    range_position: str | None
    distance_to_range: float | None
    consensus_gap: float | None
    consensus_status: str | None
    consensus_midpoint_used: bool
    is_independent: bool
    reason: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "identity": self.identity,
            "forecast_id": self.forecast_id,
            "target_fiscal_year": self.target_fiscal_year,
            "target_period": self.target_period,
            "metric": self.metric,
            "forecast_point": self.forecast_point,
            "forecast_low": self.forecast_low,
            "forecast_high": self.forecast_high,
            "actual_value": self.actual_value,
            "signed_error": self.signed_error,
            "absolute_error": self.absolute_error,
            "range_position": self.range_position,
            "distance_to_range": self.distance_to_range,
            "consensus_gap": self.consensus_gap,
            "consensus_status": self.consensus_status,
            "consensus_midpoint_used": self.consensus_midpoint_used,
            "is_independent": self.is_independent,
            "reason": self.reason,
            "branch": "SELF_OR_GUIDANCE_NOT_CONSENSUS",
        }


def compare_frozen_forecast(
    forecast: FrozenForecast,
    actual: ActualMetric,
    *,
    cutoff: datetime,
    consensus: ConsensusSnapshot | None = None,
    config: Idea005Config | None = None,
) -> FrozenComparison:
    """Compare a pre-cutoff frozen forecast or guidance range with actual."""

    cfg = config or Idea005Config()
    _ = cfg
    cutoff = _as_datetime(cutoff, "cutoff")
    if not isinstance(forecast, FrozenForecast):
        raise InputContractError("forecast must be a FrozenForecast")
    if not isinstance(actual, ActualMetric):
        raise InputContractError("actual must be an ActualMetric")
    if forecast.target_fiscal_year != actual.fiscal_year:
        raise InputContractError("fiscal year mismatch between forecast and actual")
    if forecast.target_period != actual.period:
        raise InputContractError("target period mismatch between forecast and actual")
    if forecast.period_basis != actual.period_basis:
        raise InputContractError("period basis mismatch between forecast and actual")
    if forecast.metric != actual.metric:
        raise InputContractError("metric mismatch between forecast and actual")
    if forecast.currency != actual.currency:
        raise InputContractError("currency mismatch between forecast and actual")
    if forecast.basis != actual.basis:
        raise InputContractError("basis mismatch between forecast and actual")

    usable, reason = pit_usability(forecast.frozen_at, forecast.frozen_precision, cutoff)
    if not usable:
        return FrozenComparison(
            status="PIT_BLOCKED",
            identity=forecast.identity,
            forecast_id=forecast.forecast_id,
            target_fiscal_year=forecast.target_fiscal_year,
            target_period=forecast.target_period,
            metric=forecast.metric,
            forecast_point=forecast.point_value,
            forecast_low=forecast.low_value,
            forecast_high=forecast.high_value,
            actual_value=None,
            signed_error=None,
            absolute_error=None,
            range_position=None,
            distance_to_range=None,
            consensus_gap=None,
            consensus_status=None,
            consensus_midpoint_used=False,
            is_independent=forecast.copied_from is None,
            reason=reason,
        )
    usable_actual, reason_actual = pit_usability(
        actual.published_at,
        actual.published_precision,
        cutoff,
    )
    if not usable_actual:
        return FrozenComparison(
            status="PIT_BLOCKED",
            identity=forecast.identity,
            forecast_id=forecast.forecast_id,
            target_fiscal_year=forecast.target_fiscal_year,
            target_period=forecast.target_period,
            metric=forecast.metric,
            forecast_point=forecast.point_value,
            forecast_low=forecast.low_value,
            forecast_high=forecast.high_value,
            actual_value=actual.value,
            signed_error=None,
            absolute_error=None,
            range_position=None,
            distance_to_range=None,
            consensus_gap=None,
            consensus_status=None,
            consensus_midpoint_used=False,
            is_independent=forecast.copied_from is None,
            reason=reason_actual,
        )

    signed_error: float | None = None
    absolute_error: float | None = None
    range_position: str | None = None
    distance_to_range: float | None = None
    midpoint_used = False
    if forecast.point_value is not None:
        signed_error = forecast.point_value - actual.value
        absolute_error = abs(signed_error)
        forecast_midpoint = forecast.point_value
    else:
        assert forecast.low_value is not None and forecast.high_value is not None
        forecast_midpoint = (forecast.low_value + forecast.high_value) / 2.0
        midpoint_used = True
        signed_error = forecast_midpoint - actual.value
        absolute_error = abs(signed_error)
        if actual.value < forecast.low_value:
            range_position = "BELOW_RANGE"
            distance_to_range = forecast.low_value - actual.value
        elif actual.value > forecast.high_value:
            range_position = "ABOVE_RANGE"
            distance_to_range = actual.value - forecast.high_value
        else:
            range_position = "IN_RANGE"
            distance_to_range = 0.0

    consensus_gap: float | None = None
    consensus_status: str | None = None
    if consensus is not None:
        if not isinstance(consensus, ConsensusSnapshot):
            raise InputContractError("consensus must be a ConsensusSnapshot")
        if forecast.metric == "EPS":
            if (
                forecast.target_fiscal_year != consensus.target_fiscal_year
                or forecast.target_period != consensus.target_period
                or forecast.period_basis != consensus.period_basis
                or forecast.currency != consensus.currency
                or forecast.basis != consensus.eps_basis
            ):
                raise InputContractError("forecast/consensus target or basis mismatch")
            consensus_status = consensus.status
            if consensus.median is not None:
                consensus_gap = forecast_midpoint - consensus.median
        else:
            consensus_status = "NOT_APPLICABLE_NON_EPS_METRIC"
    return FrozenComparison(
        status="COMPUTED",
        identity=forecast.identity,
        forecast_id=forecast.forecast_id,
        target_fiscal_year=forecast.target_fiscal_year,
        target_period=forecast.target_period,
        metric=forecast.metric,
        forecast_point=forecast.point_value,
        forecast_low=forecast.low_value,
        forecast_high=forecast.high_value,
        actual_value=actual.value,
        signed_error=signed_error,
        absolute_error=absolute_error,
        range_position=range_position,
        distance_to_range=distance_to_range,
        consensus_gap=consensus_gap,
        consensus_status=consensus_status,
        consensus_midpoint_used=midpoint_used,
        is_independent=forecast.copied_from is None,
        reason=None,
    )


@dataclass(frozen=True)
class DedupeResult:
    n_raw: int
    n_independent: int
    groups: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "n_raw": self.n_raw,
            "n_independent": self.n_independent,
            "groups": list(self.groups),
            "note": "reports copying one guidance item do not add independent support",
        }


def dedupe_frozen_forecasts(forecasts: Sequence[FrozenForecast]) -> DedupeResult:
    """Group copied guidance/report items so they count as one independent source."""

    groups: dict[str, list[FrozenForecast]] = {}
    for forecast in forecasts:
        if not isinstance(forecast, FrozenForecast):
            raise InputContractError("forecasts must contain FrozenForecast objects")
        if forecast.copied_from:
            key = f"COPIED_FROM:{forecast.copied_from}"
        elif forecast.independent_source_id:
            key = f"SOURCE:{forecast.independent_source_id}"
        elif forecast.identity == Identity.COMPANY_GUIDANCE.value and forecast.content_fingerprint:
            key = f"FINGERPRINT:{forecast.content_fingerprint}"
        else:
            key = f"FORECAST:{forecast.forecast_id}"
        groups.setdefault(key, []).append(forecast)

    group_payload = []
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda item: (item.frozen_at, item.forecast_id))
        canonical = members[0]
        group_payload.append(
            {
                "group_key": key,
                "n_members": len(members),
                "canonical_forecast_id": canonical.forecast_id,
                "member_forecast_ids": [item.forecast_id for item in members],
                "identity": canonical.identity,
                "duplicate_members": max(0, len(members) - 1),
            }
        )
    return DedupeResult(
        n_raw=len(forecasts),
        n_independent=len(groups),
        groups=tuple(group_payload),
    )


@dataclass(frozen=True)
class DcfInputs:
    entity_kind: str
    fcfe: tuple[float, ...]
    diluted_shares: float
    price: float
    currency: str
    as_of: date | datetime
    discount_rate: float | None = None
    terminal_growth: float | None = None
    risk_free_rate: float | None = None
    beta: float | None = None
    equity_risk_premium: float | None = None
    terminal_method: str = "GORDON"
    label: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "entity_kind",
            _enum_text(self.entity_kind, EntityKind, "entity_kind"),
        )
        if not isinstance(self.fcfe, tuple):
            object.__setattr__(self, "fcfe", tuple(self.fcfe))
        if not self.fcfe:
            raise InputContractError("fcfe must contain at least one year")
        object.__setattr__(self, "fcfe", tuple(_finite(item, "fcfe") for item in self.fcfe))
        object.__setattr__(
            self,
            "diluted_shares",
            _positive(self.diluted_shares, "diluted_shares"),
        )
        object.__setattr__(self, "price", _positive(self.price, "price"))
        object.__setattr__(self, "currency", _text(self.currency, "currency").upper())
        object.__setattr__(self, "as_of", self.as_of)
        object.__setattr__(
            self,
            "terminal_method",
            _text(self.terminal_method, "terminal_method").upper(),
        )
        if self.terminal_method != "GORDON":
            raise InputContractError("only GORDON terminal value is supported in v0.1")
        for name in (
            "discount_rate",
            "terminal_growth",
            "risk_free_rate",
            "beta",
            "equity_risk_premium",
        ):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _finite(value, name))


@dataclass(frozen=True)
class ValuationPoint:
    status: str
    value_per_share: float | None
    equity_value: float | None
    pv_explicit: float | None
    pv_terminal: float | None
    terminal_growth: float
    discount_rate: float
    negative_fcfe: bool
    reason: str | None
    flags: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "value_per_share": self.value_per_share,
            "equity_value": self.equity_value,
            "pv_explicit": self.pv_explicit,
            "pv_terminal": self.pv_terminal,
            "terminal_growth": self.terminal_growth,
            "discount_rate": self.discount_rate,
            "negative_fcfe": self.negative_fcfe,
            "reason": self.reason,
            "flags": list(self.flags),
        }


def dcf_applicability(inputs: DcfInputs) -> tuple[bool, str | None]:
    if not isinstance(inputs, DcfInputs):
        raise InputContractError("inputs must be DcfInputs")
    if inputs.entity_kind == EntityKind.ETF.value:
        return False, "ETF_COMPANY_DCF_NOT_APPLICABLE"
    if inputs.entity_kind == EntityKind.FINANCIAL.value:
        return False, "FINANCIAL_FIRM_FCFE_NOT_APPLICABLE"
    if inputs.entity_kind == EntityKind.INDEX.value:
        return False, "INDEX_COMPANY_DCF_NOT_APPLICABLE"
    return True, None


def _valuation_core(
    inputs: DcfInputs,
    *,
    terminal_growth: float,
    discount_rate: float,
) -> ValuationPoint:
    applicable, reason = dcf_applicability(inputs)
    if not applicable:
        return ValuationPoint(
            status="NOT_APPLICABLE",
            value_per_share=None,
            equity_value=None,
            pv_explicit=None,
            pv_terminal=None,
            terminal_growth=terminal_growth,
            discount_rate=discount_rate,
            negative_fcfe=any(item < 0 for item in inputs.fcfe),
            reason=reason,
            flags=("NOT_APPLICABLE",),
        )
    g = _finite(terminal_growth, "terminal_growth")
    k = _finite(discount_rate, "discount_rate")
    if k <= 0:
        return ValuationPoint(
            status="UNDEFINED",
            value_per_share=None,
            equity_value=None,
            pv_explicit=None,
            pv_terminal=None,
            terminal_growth=g,
            discount_rate=k,
            negative_fcfe=any(item < 0 for item in inputs.fcfe),
            reason="DISCOUNT_RATE_NOT_POSITIVE",
            flags=("UNDEFINED",),
        )
    if g <= -1.0:
        return ValuationPoint(
            status="UNDEFINED",
            value_per_share=None,
            equity_value=None,
            pv_explicit=None,
            pv_terminal=None,
            terminal_growth=g,
            discount_rate=k,
            negative_fcfe=any(item < 0 for item in inputs.fcfe),
            reason="GROWTH_RATE_NOT_ABOVE_NEGATIVE_ONE",
            flags=("UNDEFINED",),
        )
    if g >= k:
        return ValuationPoint(
            status="UNDEFINED",
            value_per_share=None,
            equity_value=None,
            pv_explicit=None,
            pv_terminal=None,
            terminal_growth=g,
            discount_rate=k,
            negative_fcfe=any(item < 0 for item in inputs.fcfe),
            reason="TERMINAL_GROWTH_NOT_LESS_THAN_DISCOUNT_RATE",
            flags=("UNDEFINED",),
        )
    horizon = len(inputs.fcfe)
    pv_explicit = sum(inputs.fcfe[year] / ((1.0 + k) ** (year + 1)) for year in range(horizon))
    terminal_value = inputs.fcfe[-1] * (1.0 + g) / (k - g)
    pv_terminal = terminal_value / ((1.0 + k) ** horizon)
    equity_value = pv_explicit + pv_terminal
    flags: list[str] = []
    if any(item < 0 for item in inputs.fcfe):
        flags.append("NEGATIVE_FCFE")
    if inputs.fcfe[-1] < 0:
        flags.append("NEGATIVE_TERMINAL_FCFE")
    if equity_value < 0:
        flags.append("NEGATIVE_EQUITY_VALUE")
    return ValuationPoint(
        status="COMPUTED",
        value_per_share=equity_value / inputs.diluted_shares,
        equity_value=equity_value,
        pv_explicit=pv_explicit,
        pv_terminal=pv_terminal,
        terminal_growth=g,
        discount_rate=k,
        negative_fcfe=any(item < 0 for item in inputs.fcfe),
        reason=None,
        flags=tuple(flags),
    )


def equity_value_per_share(
    inputs: DcfInputs,
    *,
    terminal_growth: float,
    discount_rate: float,
) -> ValuationPoint:
    """Per-share equity value for one explicit ``(g, k)`` pair."""

    return _valuation_core(
        inputs,
        terminal_growth=terminal_growth,
        discount_rate=discount_rate,
    )


@dataclass(frozen=True)
class ImpliedResult:
    status: str
    roots: tuple[float, ...]
    value: float | None
    conditional_on: dict[str, Any]
    monotonicity: str | None
    reason: str | None
    flags: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "roots": list(self.roots),
            "value": self.value,
            "conditional_on": self.conditional_on,
            "monotonicity": self.monotonicity,
            "reason": self.reason,
            "flags": list(self.flags),
            "unique_market_expectation": None,
            "note": (
                "a solved root is conditional on fixed inputs; "
                "it is not a unique market expectation"
            ),
        }


def _scan_roots(
    function: Callable[[float], float],
    x_min: float,
    x_max: float,
    *,
    points: int,
    tol: float,
) -> tuple[list[float], list[tuple[float, float]]]:
    """Scan a bracket for sign changes and bisect each one."""

    if not x_max > x_min:
        raise InputContractError("root bracket must have x_max > x_min")
    xs = [x_min + (x_max - x_min) * i / points for i in range(points + 1)]
    values = [function(x) for x in xs]
    brackets: list[tuple[float, float]] = []
    roots: list[float] = []
    for index in range(points):
        left, right = xs[index], xs[index + 1]
        f_left, f_right = values[index], values[index + 1]
        if f_left == 0.0:
            if not roots or not math.isclose(
                roots[-1],
                left,
                rel_tol=0.0,
                abs_tol=tol * 10,
            ):
                roots.append(left)
            continue
        if f_left * f_right < 0.0:
            brackets.append((left, right))
            a, b = left, right
            fa, fb = f_left, f_right
            for _ in range(200):
                mid = (a + b) / 2.0
                fm = function(mid)
                if abs(fm) <= tol or (b - a) <= tol:
                    break
                if fa * fm <= 0.0:
                    b, fb = mid, fm
                else:
                    a, fa = mid, fm
            _ = fb
            roots.append((a + b) / 2.0)
        elif f_right == 0.0:
            if not roots or not math.isclose(
                roots[-1],
                right,
                rel_tol=0.0,
                abs_tol=tol * 10,
            ):
                roots.append(right)
    roots = sorted(roots)
    deduped: list[float] = []
    for root in roots:
        if not deduped or not math.isclose(
            root,
            deduped[-1],
            rel_tol=0.0,
            abs_tol=tol * 10,
        ):
            deduped.append(root)
    return deduped, brackets


def implied_growth(
    inputs: DcfInputs,
    *,
    discount_rate: float,
    g_min: float,
    g_max: float,
    config: Idea005Config | None = None,
) -> ImpliedResult:
    """Solve for ``g`` at a fixed discount rate, conditional and non-unique aware."""

    cfg = config or Idea005Config()
    applicable, reason = dcf_applicability(inputs)
    if not applicable:
        return ImpliedResult(
            status="NOT_APPLICABLE",
            roots=(),
            value=None,
            conditional_on={"discount_rate": discount_rate},
            monotonicity=None,
            reason=reason,
            flags=("NOT_APPLICABLE",),
        )
    k = _finite(discount_rate, "discount_rate")
    if k <= 0:
        return ImpliedResult(
            "UNDEFINED",
            (),
            None,
            {"discount_rate": k},
            None,
            "DISCOUNT_RATE_NOT_POSITIVE",
            ("UNDEFINED",),
        )
    g_low = _finite(g_min, "g_min")
    g_high = _finite(g_max, "g_max")
    if g_low >= g_high:
        raise InputContractError("g_min must be < g_max")
    if g_low <= -1.0:
        return ImpliedResult(
            status="UNDEFINED",
            roots=(),
            value=None,
            conditional_on={"discount_rate": k, "g_min": g_low, "g_max": g_high},
            monotonicity=None,
            reason="GROWTH_BOUND_NOT_ABOVE_NEGATIVE_ONE",
            flags=("UNDEFINED",),
        )
    if g_high >= k:
        return ImpliedResult(
            status="UNDEFINED",
            roots=(),
            value=None,
            conditional_on={"discount_rate": k, "g_min": g_low, "g_max": g_high},
            monotonicity=None,
            reason="GROWTH_BOUND_NOT_BELOW_DISCOUNT_RATE",
            flags=("UNDEFINED",),
        )
    if inputs.fcfe[-1] == 0.0:
        point = _valuation_core(inputs, terminal_growth=g_low, discount_rate=k)
        if point.value_per_share is not None and math.isclose(
            point.value_per_share,
            inputs.price,
            rel_tol=cfg.dcf_rel_tol,
            abs_tol=0.0,
        ):
            return ImpliedResult(
                status="UNDEFINED",
                roots=(),
                value=None,
                conditional_on={"discount_rate": k},
                monotonicity="FLAT",
                reason="FLAT_IN_GROWTH_ALL_G",
                flags=("NO_UNIQUE_SOLUTION",),
            )
        return ImpliedResult(
            status="NO_SOLUTION",
            roots=(),
            value=None,
            conditional_on={"discount_rate": k},
            monotonicity="FLAT",
            reason="TERMINAL_FCFE_ZERO",
            flags=(),
        )

    def objective(g: float) -> float:
        point = _valuation_core(inputs, terminal_growth=g, discount_rate=k)
        assert point.value_per_share is not None
        return point.value_per_share - inputs.price

    roots, _ = _scan_roots(
        objective,
        g_low,
        g_high,
        points=cfg.dcf_scan_points,
        tol=cfg.dcf_root_tol,
    )
    monotonicity = "INCREASING" if inputs.fcfe[-1] > 0 else "DECREASING"
    conditional = {
        "discount_rate": k,
        "g_min": g_low,
        "g_max": g_high,
        "price": inputs.price,
        "diluted_shares": inputs.diluted_shares,
        "fcfe": list(inputs.fcfe),
        "terminal_method": inputs.terminal_method,
    }
    if len(roots) > 1:
        return ImpliedResult(
            status="MULTIPLE_SOLUTIONS",
            roots=tuple(roots),
            value=None,
            conditional_on=conditional,
            monotonicity=monotonicity,
            reason="MULTIPLE_GROWTH_ROOTS",
            flags=("MULTIPLE_SOLUTIONS",),
        )
    if len(roots) == 1:
        return ImpliedResult(
            status="SOLVED_CONDITIONAL",
            roots=(roots[0],),
            value=roots[0],
            conditional_on=conditional,
            monotonicity=monotonicity,
            reason=None,
            flags=(),
        )
    return ImpliedResult(
        status="NO_SOLUTION",
        roots=(),
        value=None,
        conditional_on=conditional,
        monotonicity=monotonicity,
        reason="PRICE_OUTSIDE_VALUE_RANGE",
        flags=(),
    )


def implied_discount_rate(
    inputs: DcfInputs,
    *,
    terminal_growth: float,
    k_min: float,
    k_max: float,
    config: Idea005Config | None = None,
) -> ImpliedResult:
    """Solve for ``k`` at fixed growth; mixed-sign FCFE can give multiple roots."""

    cfg = config or Idea005Config()
    applicable, reason = dcf_applicability(inputs)
    if not applicable:
        return ImpliedResult(
            status="NOT_APPLICABLE",
            roots=(),
            value=None,
            conditional_on={"terminal_growth": terminal_growth},
            monotonicity=None,
            reason=reason,
            flags=("NOT_APPLICABLE",),
        )
    g = _finite(terminal_growth, "terminal_growth")
    low = _finite(k_min, "k_min")
    high = _finite(k_max, "k_max")
    if low >= high:
        raise InputContractError("k_min must be < k_max")
    if g <= -1.0:
        return ImpliedResult(
            status="UNDEFINED",
            roots=(),
            value=None,
            conditional_on={"terminal_growth": g, "k_min": low, "k_max": high},
            monotonicity=None,
            reason="GROWTH_RATE_NOT_ABOVE_NEGATIVE_ONE",
            flags=("UNDEFINED",),
        )
    if low <= g:
        return ImpliedResult(
            status="UNDEFINED",
            roots=(),
            value=None,
            conditional_on={"terminal_growth": g, "k_min": low, "k_max": high},
            monotonicity=None,
            reason="DISCOUNT_RATE_BOUND_NOT_ABOVE_GROWTH",
            flags=("UNDEFINED",),
        )

    def objective(k: float) -> float:
        point = _valuation_core(inputs, terminal_growth=g, discount_rate=k)
        assert point.value_per_share is not None
        return point.value_per_share - inputs.price

    roots, _ = _scan_roots(
        objective,
        low,
        high,
        points=cfg.dcf_scan_points,
        tol=cfg.dcf_root_tol,
    )
    conditional = {
        "terminal_growth": g,
        "k_min": low,
        "k_max": high,
        "price": inputs.price,
        "diluted_shares": inputs.diluted_shares,
        "fcfe": list(inputs.fcfe),
        "terminal_method": inputs.terminal_method,
    }
    if len(roots) > 1:
        return ImpliedResult(
            status="MULTIPLE_SOLUTIONS",
            roots=tuple(roots),
            value=None,
            conditional_on=conditional,
            monotonicity="NON_MONOTONIC",
            reason="MULTIPLE_DISCOUNT_RATE_ROOTS",
            flags=("MULTIPLE_SOLUTIONS",),
        )
    if len(roots) == 1:
        return ImpliedResult(
            status="SOLVED_CONDITIONAL",
            roots=(roots[0],),
            value=roots[0],
            conditional_on=conditional,
            monotonicity=(
                "NON_MONOTONIC" if any(item < 0 for item in inputs.fcfe) else "DECREASING"
            ),
            reason=None,
            flags=(),
        )
    return ImpliedResult(
        status="NO_SOLUTION",
        roots=(),
        value=None,
        conditional_on=conditional,
        monotonicity=("NON_MONOTONIC" if any(item < 0 for item in inputs.fcfe) else "DECREASING"),
        reason="PRICE_OUTSIDE_VALUE_RANGE",
        flags=(),
    )


def implied_risk_premium(inputs: DcfInputs, discount_rate: float) -> dict[str, Any]:
    """Translate an implied discount rate into risk-premium terms when possible."""

    k = _finite(discount_rate, "discount_rate")
    if inputs.risk_free_rate is None:
        return {
            "status": "UNKNOWN",
            "discount_rate": k,
            "risk_free_rate": None,
            "risk_premium": None,
            "implied_equity_risk_premium": None,
            "reason": "RISK_FREE_RATE_NOT_PROVIDED",
        }
    premium = k - inputs.risk_free_rate
    erp = None
    if inputs.beta is not None and inputs.beta != 0:
        erp = premium / inputs.beta
    return {
        "status": "COMPUTED",
        "discount_rate": k,
        "risk_free_rate": inputs.risk_free_rate,
        "risk_premium": premium,
        "implied_equity_risk_premium": erp,
        "reason": None if erp is not None else "BETA_NOT_PROVIDED",
    }


@dataclass(frozen=True)
class GridResult:
    status: str
    components: tuple[dict[str, Any], ...]
    implied_g_range: tuple[float, float] | None
    implied_k_range: tuple[float, float] | None
    implied_risk_premium_range: tuple[float, float] | None
    n_feasible: int
    n_total: int
    rel_tol: float
    reason: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "components": list(self.components),
            "implied_g_range": (list(self.implied_g_range) if self.implied_g_range else None),
            "implied_k_range": (list(self.implied_k_range) if self.implied_k_range else None),
            "implied_risk_premium_range": (
                list(self.implied_risk_premium_range) if self.implied_risk_premium_range else None
            ),
            "n_feasible": self.n_feasible,
            "n_total": self.n_total,
            "rel_tol": self.rel_tol,
            "reason": self.reason,
            "unique_implied_growth": None,
            "unique_market_expectation": None,
            "note": (
                "the feasible set is a set of model-consistent assumptions, "
                "not a unique market expectation"
            ),
        }


def sensitivity_grid(
    inputs: DcfInputs,
    *,
    g_values: Sequence[float],
    k_values: Sequence[float],
    rel_tol: float | None = None,
    price: float | None = None,
    config: Idea005Config | None = None,
) -> GridResult:
    """Two-dimensional ``(growth, discount rate)`` feasible set at a given price."""

    cfg = config or Idea005Config()
    tolerance = cfg.dcf_rel_tol if rel_tol is None else _positive(rel_tol, "rel_tol")
    target_price = inputs.price if price is None else _positive(price, "price")
    applicable, reason = dcf_applicability(inputs)
    if not applicable:
        return GridResult(
            status="NOT_APPLICABLE",
            components=(),
            implied_g_range=None,
            implied_k_range=None,
            implied_risk_premium_range=None,
            n_feasible=0,
            n_total=0,
            rel_tol=tolerance,
            reason=reason,
        )
    gs = sorted({_finite(item, "g_values") for item in g_values})
    ks = sorted({_finite(item, "k_values") for item in k_values})
    if not gs or not ks:
        raise InputContractError("g_values and k_values must be non-empty")
    if len(gs) < 2 or len(ks) < 2:
        raise InputContractError("provide at least two distinct growth and discount-rate values")

    feasible: set[tuple[int, int]] = set()
    values: dict[tuple[int, int], float] = {}
    n_total = 0
    for i, k in enumerate(ks):
        for j, g in enumerate(gs):
            if g >= k or g <= -1.0 or k <= 0.0:
                continue
            n_total += 1
            point = _valuation_core(inputs, terminal_growth=g, discount_rate=k)
            if point.status != "COMPUTED" or point.value_per_share is None:
                continue
            values[(i, j)] = point.value_per_share
            if abs(point.value_per_share / target_price - 1.0) <= tolerance:
                feasible.add((i, j))

    if not feasible:
        return GridResult(
            status="NO_SOLUTION",
            components=(),
            implied_g_range=None,
            implied_k_range=None,
            implied_risk_premium_range=None,
            n_feasible=0,
            n_total=n_total,
            rel_tol=tolerance,
            reason="NO_CELL_WITHIN_TOLERANCE",
        )

    components: list[dict[str, Any]] = []
    remaining = set(feasible)
    while remaining:
        start = min(remaining)
        stack = [start]
        remaining.remove(start)
        cells: list[tuple[int, int]] = []
        while stack:
            i, j = stack.pop()
            cells.append((i, j))
            for neighbor in (
                (i - 1, j - 1),
                (i - 1, j),
                (i - 1, j + 1),
                (i, j - 1),
                (i, j + 1),
                (i + 1, j - 1),
                (i + 1, j),
                (i + 1, j + 1),
            ):
                if neighbor in remaining:
                    remaining.remove(neighbor)
                    stack.append(neighbor)
        cell_gs = [gs[j] for i, j in cells]
        cell_ks = [ks[i] for i, j in cells]
        component: dict[str, Any] = {
            "n_cells": len(cells),
            "g_min": min(cell_gs),
            "g_max": max(cell_gs),
            "k_min": min(cell_ks),
            "k_max": max(cell_ks),
            "g_center": statistics.fmean(cell_gs),
            "k_center": statistics.fmean(cell_ks),
            "cells": [
                {
                    "g": gs[j],
                    "k": ks[i],
                    "value_per_share": values[(i, j)],
                }
                for i, j in sorted(cells)
            ],
        }
        if inputs.risk_free_rate is not None:
            component["risk_premium_min"] = component["k_min"] - inputs.risk_free_rate
            component["risk_premium_max"] = component["k_max"] - inputs.risk_free_rate
        components.append(component)

    components.sort(key=lambda item: (float(item["k_min"]), float(item["g_min"])))
    all_g = [gs[j] for _, j in feasible]
    all_k = [ks[i] for i, _ in feasible]
    rp_range = None
    if inputs.risk_free_rate is not None:
        rp_range = (
            min(all_k) - inputs.risk_free_rate,
            max(all_k) - inputs.risk_free_rate,
        )
    return GridResult(
        status="UNIQUE_REGION" if len(components) == 1 else "MULTIPLE_REGIONS",
        components=tuple(components),
        implied_g_range=(min(all_g), max(all_g)),
        implied_k_range=(min(all_k), max(all_k)),
        implied_risk_premium_range=rp_range,
        n_feasible=len(feasible),
        n_total=n_total,
        rel_tol=tolerance,
        reason=(None if len(components) == 1 else "MULTIPLE_DISCONNECTED_FEASIBLE_REGIONS"),
    )


@dataclass(frozen=True)
class IntervalComparison:
    status: str
    overlap: bool | None
    independent_interval: tuple[float, float]
    implied_intervals: tuple[tuple[float, float], ...]
    reason: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "overlap": self.overlap,
            "independent_interval": list(self.independent_interval),
            "implied_intervals": [list(item) for item in self.implied_intervals],
            "reason": self.reason,
            "note": (
                "overlap means the independent scenario and the price-implied set "
                "are not distinguishable; it is not a mispricing verdict"
            ),
        }


def compare_independent_interval(
    grid: GridResult,
    *,
    independent_low: float,
    independent_high: float,
) -> IntervalComparison:
    """Compare an independent growth interval with the implied feasible set."""

    if not isinstance(grid, GridResult):
        raise InputContractError("grid must be a GridResult")
    low = _finite(independent_low, "independent_low")
    high = _finite(independent_high, "independent_high")
    if low > high:
        raise InputContractError("independent_low must be <= independent_high")
    if grid.status == "NOT_APPLICABLE":
        return IntervalComparison(
            "NOT_APPLICABLE",
            None,
            (low, high),
            (),
            grid.reason,
        )
    if grid.status == "NO_SOLUTION":
        return IntervalComparison(
            "NO_IMPLIED_SET",
            None,
            (low, high),
            (),
            "NO_FEASIBLE_CELL",
        )
    if grid.status not in ("UNIQUE_REGION", "MULTIPLE_REGIONS"):
        return IntervalComparison(grid.status, None, (low, high), (), "NO_IMPLIED_SET")
    intervals = tuple(
        (float(component["g_min"]), float(component["g_max"])) for component in grid.components
    )
    overlap = any(not (high < start or low > end) for start, end in intervals)
    if overlap:
        return IntervalComparison(
            "OVERLAPPING_INCONCLUSIVE",
            True,
            (low, high),
            intervals,
            "INDEPENDENT_AND_IMPLIED_INTERVALS_OVERLAP",
        )
    return IntervalComparison(
        "DIVERGENT_NOT_MISPRICING_PROOF",
        False,
        (low, high),
        intervals,
        "intervals are disjoint, but risk-premium and model error are not identified",
    )


def reverse_dcf_scenarios(
    inputs: DcfInputs,
    *,
    g_values: Sequence[float],
    k_values: Sequence[float],
    independent_growth_interval: tuple[float, float] | None = None,
    rel_tol: float | None = None,
    price: float | None = None,
    config: Idea005Config | None = None,
) -> dict[str, Any]:
    """Always return the two-dimensional feasible set plus conditional 1-D roots."""

    cfg = config or Idea005Config()
    grid = sensitivity_grid(
        inputs,
        g_values=g_values,
        k_values=k_values,
        rel_tol=rel_tol,
        price=price,
        config=cfg,
    )
    conditional_growth = None
    if inputs.discount_rate is not None:
        conditional_growth = implied_growth(
            inputs,
            discount_rate=inputs.discount_rate,
            g_min=min(g_values),
            g_max=max(g_values),
            config=cfg,
        ).as_dict()
    conditional_discount = None
    if inputs.terminal_growth is not None:
        conditional_discount = implied_discount_rate(
            inputs,
            terminal_growth=inputs.terminal_growth,
            k_min=min(k_values),
            k_max=max(k_values),
            config=cfg,
        ).as_dict()
    comparison = None
    if independent_growth_interval is not None:
        low, high = independent_growth_interval
        comparison = compare_independent_interval(
            grid,
            independent_low=low,
            independent_high=high,
        ).as_dict()
    return {
        "status": grid.status,
        "feasible_set": grid.as_dict(),
        "conditional_implied_growth": conditional_growth,
        "conditional_implied_discount_rate": conditional_discount,
        "independent_interval_comparison": comparison,
        "risk_premium_range": (
            list(grid.implied_risk_premium_range) if grid.implied_risk_premium_range else None
        ),
        "unique_market_expectation": None,
        "note": (
            "the two-dimensional feasible set is the primary output; a conditional root "
            "is not a unique market expectation"
        ),
    }


def k_from_capm(risk_free_rate: float, beta: float, equity_risk_premium: float) -> float:
    rf = _finite(risk_free_rate, "risk_free_rate")
    b = _finite(beta, "beta")
    erp = _finite(equity_risk_premium, "equity_risk_premium")
    return rf + b * erp


def k_from_rf_plus_premium(risk_free_rate: float, risk_premium: float) -> float:
    return _finite(risk_free_rate, "risk_free_rate") + _finite(
        risk_premium,
        "risk_premium",
    )


@dataclass(frozen=True)
class ReturnPoint:
    day: date
    ret: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "day", _as_date(self.day, "day"))
        object.__setattr__(self, "ret", _finite(self.ret, "ret"))


@dataclass(frozen=True)
class EventStudyConfig:
    estimation_start: int = -120
    estimation_end: int = -21
    event_start: int = -1
    event_end: int = 1
    min_estimation_obs: int = 60
    min_event_obs: int = 1

    def __post_init__(self) -> None:
        if self.estimation_start >= self.estimation_end:
            raise InputContractError("estimation_start must be < estimation_end")
        if self.event_start > self.event_end:
            raise InputContractError("event_start must be <= event_end")
        if self.estimation_end >= self.event_start:
            raise InputContractError("estimation window must end before the event window starts")
        if self.min_estimation_obs < 2:
            raise InputContractError("min_estimation_obs must be >= 2")
        if self.min_event_obs < 1:
            raise InputContractError("min_event_obs must be >= 1")


@dataclass(frozen=True)
class EventDayMapping:
    status: str
    event_day: date | None
    reason: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "event_day": self.event_day.isoformat() if self.event_day else None,
            "reason": self.reason,
        }


def map_disclosure_to_event_day(
    disclosed_at: datetime | date,
    precision: str | Precision,
    trading_days: Sequence[date],
    *,
    close_time: time = time(15, 0),
) -> EventDayMapping:
    """Map a disclosure to the first trading day on which it could be traded."""

    ts = _as_datetime(disclosed_at, "disclosed_at")
    prec = _enum_text(precision, Precision, "precision")
    days = sorted({_as_date(item, "trading_day") for item in trading_days})
    if not days:
        return EventDayMapping("NOT_YET_OBSERVED", None, "NO_TRADING_DAYS")
    if prec == Precision.DATE.value:
        for day in days:
            if day > ts.date():
                return EventDayMapping(
                    "DATE_CONSERVATIVE_NEXT_DAY",
                    day,
                    "DATE_PRECISION_CANNOT_PROVE_SAME_DAY",
                )
        return EventDayMapping(
            "NOT_YET_OBSERVED",
            None,
            "NO_TRADING_DAY_AFTER_DISCLOSURE",
        )
    if ts.date() in days and ts.time() <= close_time:
        return EventDayMapping("SAME_DAY", ts.date(), None)
    for day in days:
        if day > ts.date():
            return EventDayMapping(
                "NEXT_DAY_AFTER_CLOSE",
                day,
                "DISCLOSED_AFTER_CLOSE_OR_NON_TRADING_DAY",
            )
    return EventDayMapping(
        "NOT_YET_OBSERVED",
        None,
        "NO_TRADING_DAY_AFTER_DISCLOSURE",
    )


@dataclass(frozen=True)
class EventStudyResult:
    status: str
    alpha: float | None
    beta: float | None
    n_estimation: int
    n_event: int
    ar: tuple[dict[str, Any], ...]
    car: float | None
    missing_estimation: int
    missing_event: int
    reason: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "alpha": self.alpha,
            "beta": self.beta,
            "n_estimation": self.n_estimation,
            "n_event": self.n_event,
            "ar": list(self.ar),
            "car": self.car,
            "missing_estimation": self.missing_estimation,
            "missing_event": self.missing_event,
            "reason": self.reason,
            "metric_id": "AR_CAR",
        }


def _returns_map(
    data: Mapping[date, float] | Sequence[ReturnPoint],
) -> dict[date, float]:
    if isinstance(data, Mapping):
        result: dict[date, float] = {}
        for key, value in data.items():
            day = _as_date(key, "return day")
            if day in result:
                raise InputContractError(f"duplicate return for {day}")
            result[day] = _finite(value, "return")
        return result
    result = {}
    for point in data:
        if not isinstance(point, ReturnPoint):
            raise InputContractError("return series must contain ReturnPoint objects")
        if point.day in result:
            raise InputContractError(f"duplicate return for {point.day}")
        result[point.day] = point.ret
    return result


def event_study(
    stock_returns: Mapping[date, float] | Sequence[ReturnPoint],
    market_returns: Mapping[date, float] | Sequence[ReturnPoint],
    event_day: date,
    *,
    config: EventStudyConfig | None = None,
) -> EventStudyResult:
    """Market-model AR/CAR with a strict no-lookahead window separation."""

    cfg = config or EventStudyConfig()
    stock = _returns_map(stock_returns)
    market = _returns_map(market_returns)
    day = _as_date(event_day, "event_day")
    days = sorted(stock)
    if day not in stock:
        later = [item for item in days if item > day]
        if not later:
            return EventStudyResult(
                "NOT_YET_OBSERVED",
                None,
                None,
                0,
                0,
                (),
                None,
                0,
                0,
                "EVENT_DAY_NOT_IN_RETURN_SERIES",
            )
        day = later[0]
    event_index = days.index(day)

    pairs: list[tuple[float, float]] = []
    missing_estimation = 0
    for offset in range(cfg.estimation_start, cfg.estimation_end + 1):
        index = event_index + offset
        if index < 0 or index >= len(days):
            missing_estimation += 1
            continue
        current_day = days[index]
        if current_day not in market:
            missing_estimation += 1
            continue
        pairs.append((market[current_day], stock[current_day]))
    n_estimation = len(pairs)
    if n_estimation < cfg.min_estimation_obs:
        return EventStudyResult(
            "UNKNOWN",
            None,
            None,
            n_estimation,
            0,
            (),
            None,
            missing_estimation,
            0,
            "INSUFFICIENT_ESTIMATION_OBSERVATIONS",
        )
    mean_market = statistics.fmean(item[0] for item in pairs)
    mean_stock = statistics.fmean(item[1] for item in pairs)
    covariance = sum(
        (market_ret - mean_market) * (stock_ret - mean_stock) for market_ret, stock_ret in pairs
    ) / (n_estimation - 1)
    variance = sum((market_ret - mean_market) ** 2 for market_ret, _ in pairs) / (n_estimation - 1)
    if variance == 0.0:
        return EventStudyResult(
            "UNKNOWN",
            None,
            None,
            n_estimation,
            0,
            (),
            None,
            missing_estimation,
            0,
            "ZERO_MARKET_VARIANCE",
        )
    beta = covariance / variance
    alpha = mean_stock - beta * mean_market

    ar_rows: list[dict[str, Any]] = []
    missing_event = 0
    missing_after_end = 0
    for offset in range(cfg.event_start, cfg.event_end + 1):
        index = event_index + offset
        if index < 0 or index >= len(days):
            missing_event += 1
            if index >= len(days):
                missing_after_end += 1
            continue
        current_day = days[index]
        if current_day not in market:
            missing_event += 1
            continue
        expected = alpha + beta * market[current_day]
        abnormal = stock[current_day] - expected
        ar_rows.append(
            {
                "day": current_day.isoformat(),
                "offset": offset,
                "stock_return": stock[current_day],
                "market_return": market[current_day],
                "expected_return": expected,
                "ar": abnormal,
            }
        )
    n_event = len(ar_rows)
    if n_event < cfg.min_event_obs:
        return EventStudyResult(
            "UNKNOWN",
            alpha,
            beta,
            n_estimation,
            n_event,
            tuple(ar_rows),
            None,
            missing_estimation,
            missing_event,
            "INSUFFICIENT_EVENT_OBSERVATIONS",
        )
    car = sum(row["ar"] for row in ar_rows)
    if missing_event == 0:
        status = "COMPUTED"
        reason: str | None = None
    elif missing_after_end:
        status = "RIGHT_CENSORED"
        reason = "EVENT_WINDOW_EXTENDS_BEYOND_AVAILABLE_DATA"
    else:
        status = "PARTIAL"
        reason = "SOME_EVENT_WINDOW_DAYS_MISSING"
    return EventStudyResult(
        status=status,
        alpha=alpha,
        beta=beta,
        n_estimation=n_estimation,
        n_event=n_event,
        ar=tuple(ar_rows),
        car=car,
        missing_estimation=missing_estimation,
        missing_event=missing_event,
        reason=reason,
    )


def forecast_error_metrics(
    actuals: Sequence[float],
    forecasts: Sequence[float],
    *,
    mape_min_abs: float = 0.01,
) -> dict[str, Any]:
    """MAE, signed bias, RMSE and a guarded MAPE."""

    if len(actuals) != len(forecasts):
        raise InputContractError("actuals and forecasts must have the same length")
    if not actuals:
        raise InputContractError("at least one observation is required")
    floor = _positive(mape_min_abs, "mape_min_abs")
    actual_values = [_finite(item, "actual") for item in actuals]
    forecast_values = [_finite(item, "forecast") for item in forecasts]
    errors = [
        forecast - actual for actual, forecast in zip(actual_values, forecast_values, strict=True)
    ]
    n = len(errors)
    mae = sum(abs(item) for item in errors) / n
    bias = sum(errors) / n
    rmse = math.sqrt(sum(item * item for item in errors) / n)
    if all(item > floor for item in actual_values):
        mape: float | None = (
            sum(abs(error) / actual for error, actual in zip(errors, actual_values, strict=True))
            / n
        )
        mape_status = "COMPUTED"
        mape_reason: str | None = None
    else:
        mape = None
        mape_status = "UNDEFINED_NEAR_ZERO_OR_NEGATIVE"
        mape_reason = (
            "EPS at or below the floor (or non-positive) makes percentage error meaningless"
        )
    return {
        "n": n,
        "mae": mae,
        "signed_bias": bias,
        "rmse": rmse,
        "mape": mape,
        "mape_status": mape_status,
        "mape_reason": mape_reason,
        "mape_min_abs": floor,
        "min_abs_actual": min(abs(item) for item in actual_values),
    }


def balanced_accuracy(
    predicted: Sequence[int],
    actual: Sequence[int],
) -> dict[str, Any]:
    if len(predicted) != len(actual):
        raise InputContractError("predicted and actual must have the same length")
    if not predicted:
        raise InputContractError("at least one observation is required")
    labels = set(predicted) | set(actual)
    if not labels.issubset({0, 1}):
        raise InputContractError("balanced_accuracy supports binary labels 0/1")
    positives = sum(1 for item in actual if item == 1)
    negatives = sum(1 for item in actual if item == 0)
    if positives == 0 or negatives == 0:
        return {
            "status": "UNKNOWN",
            "balanced_accuracy": None,
            "reason": "ONE_CLASS_ABSENT",
            "n": len(actual),
        }
    sensitivity = (
        sum(1 for p, a in zip(predicted, actual, strict=True) if a == 1 and p == 1) / positives
    )
    specificity = (
        sum(1 for p, a in zip(predicted, actual, strict=True) if a == 0 and p == 0) / negatives
    )
    return {
        "status": "COMPUTED",
        "balanced_accuracy": (sensitivity + specificity) / 2.0,
        "sensitivity": sensitivity,
        "specificity": specificity,
        "n": len(actual),
        "reason": None,
    }


def brier_score(
    probabilities: Sequence[float],
    outcomes: Sequence[int],
) -> dict[str, Any]:
    if len(probabilities) != len(outcomes):
        raise InputContractError("probabilities and outcomes must have the same length")
    if not probabilities:
        raise InputContractError("at least one observation is required")
    if any(item not in (0, 1) for item in outcomes):
        raise InputContractError("outcomes must be binary 0/1")
    probs = [_finite(item, "probability") for item in probabilities]
    if any(item < 0.0 or item > 1.0 for item in probs):
        raise InputContractError("probabilities must be in [0, 1]")
    score = sum((prob - outcome) ** 2 for prob, outcome in zip(probs, outcomes, strict=True)) / len(
        probs
    )
    return {"status": "COMPUTED", "brier": score, "n": len(probs)}


def build_expectation_gap(
    *,
    bundle_id: str,
    entity_refs: Sequence[Mapping[str, Any]],
    cutoff: datetime,
    branches: Mapping[str, Any],
    unknowns: Sequence[str] = (),
    vintage_refs: Sequence[Mapping[str, Any]] = (),
    method_ref: str = METHOD_REF,
    config_ref: str = "UNCALIBRATED",
    generated_at: datetime | None = None,
    research_mode: str = "CURRENT_OBSERVATION",
    revision: int = 1,
    supersedes_ref: str | None = None,
    fixture: bool = False,
    valid_until: datetime | None = None,
) -> dict[str, Any]:
    """Assemble the candidate expectation-gap payload with governance flags."""

    branch_names = (
        "consensus",
        "self_forecast",
        "company_guidance",
        "implied_valuation",
        "event_study",
    )
    normalized_branches: dict[str, Any] = {}
    for name in branch_names:
        if name in branches:
            normalized_branches[name] = _to_jsonable(branches[name])
        else:
            normalized_branches[name] = {
                "status": "NOTRUN",
                "value": None,
                "reason": "BRANCH_NOT_PROVIDED",
            }
    unknown_list = [str(item) for item in unknowns]
    implied = normalized_branches.get("implied_valuation") or {}
    if isinstance(implied, Mapping) and implied.get("status") == "MULTIPLE_REGIONS":
        unknown_list.append("价格隐含增长存在多个不相连的可行区域，不能给出唯一市场预期")
    if isinstance(implied, Mapping) and implied.get("status") == "NO_SOLUTION":
        unknown_list.append("当前模型参数与价格不一致，未找到可行隐含增长")
    sensitivity = None
    if isinstance(implied, Mapping):
        if "feasible_set" in implied:
            sensitivity = implied.get("feasible_set")
        elif "components" in implied:
            sensitivity = {
                "components": implied.get("components"),
                "implied_g_range": implied.get("implied_g_range"),
                "implied_k_range": implied.get("implied_k_range"),
                "implied_risk_premium_range": implied.get("implied_risk_premium_range"),
                "status": implied.get("status"),
            }
    return {
        "schema_id": SCHEMA_ID,
        "schema_version": "0.1",
        "status": GOVERNANCE_STATUS,
        "authority": False,
        "formal_proof": FORMAL_PROOF,
        "owner": "RESEARCH_CANDIDATE",
        "applicability": "INDEPENDENT_RESEARCH_ONLY",
        "investment_value": INVESTMENT_VALUE,
        "calibration_status": CALIBRATION_STATUS,
        "bundle_id": _text(bundle_id, "bundle_id"),
        "revision": int(revision),
        "supersedes_ref": supersedes_ref,
        "cutoff": _as_datetime(cutoff, "cutoff").isoformat(),
        "generated_at": generated_at.isoformat() if generated_at else None,
        "research_mode": research_mode,
        "fixture": bool(fixture),
        "entity_refs": _to_jsonable(list(entity_refs)),
        "method_ref": method_ref,
        "config_ref": config_ref,
        "engine_version": ENGINE_VERSION,
        "consensus": normalized_branches["consensus"],
        "self_forecast": normalized_branches["self_forecast"],
        "company_guidance": normalized_branches["company_guidance"],
        "implied_branches": normalized_branches["implied_valuation"],
        "vintage_refs": _to_jsonable(list(vintage_refs)),
        "sensitivity": sensitivity,
        "event_study": normalized_branches["event_study"],
        "branches": normalized_branches,
        "unknowns": unknown_list,
        "quality": {
            "real_strict_pit": "UNKNOWN",
            "empirical_validation": "NOTRUN",
            "calibration": "UNCALIBRATED",
            "method_ref": method_ref,
        },
        "valid_until": valid_until.isoformat() if valid_until else None,
    }


def validate_expectation_gap(payload: Mapping[str, Any]) -> list[str]:
    """Return protocol violations; an empty list means the candidate is valid."""

    violations: list[str] = []
    if not isinstance(payload, Mapping):
        return ["payload must be a mapping"]
    required = (
        "schema_id",
        "status",
        "authority",
        "formal_proof",
        "investment_value",
        "bundle_id",
        "cutoff",
        "consensus",
        "self_forecast",
        "implied_branches",
        "vintage_refs",
        "sensitivity",
        "branches",
        "unknowns",
    )
    for key in required:
        if key not in payload:
            violations.append(f"missing required field: {key}")
    if payload.get("schema_id") != SCHEMA_ID:
        violations.append(f"schema_id must be {SCHEMA_ID}")
    if payload.get("status") != GOVERNANCE_STATUS:
        violations.append(f"status must be {GOVERNANCE_STATUS}")
    if payload.get("authority") is not False:
        violations.append("authority must be False")
    if payload.get("formal_proof") is not False:
        violations.append("formal_proof must be False")
    if payload.get("investment_value") != INVESTMENT_VALUE:
        violations.append(f"investment_value must be {INVESTMENT_VALUE}")
    if payload.get("market_expectation") is not None:
        violations.append("a single market_expectation value is forbidden")
    branches = payload.get("branches")
    if not isinstance(branches, Mapping):
        violations.append("branches must be a mapping")
    else:
        for name in (
            "consensus",
            "self_forecast",
            "company_guidance",
            "implied_valuation",
        ):
            if name not in branches:
                violations.append(f"missing required branch: {name}")
        non_value_statuses = {
            "NOT_TESTABLE",
            "UNKNOWN",
            "UNDEFINED",
            "NOT_APPLICABLE",
            "PIT_BLOCKED",
            "NO_SOLUTION",
            "NO_IMPLIED_SET",
            "NOTRUN",
        }
        for name, branch in branches.items():
            if not isinstance(branch, Mapping):
                violations.append(f"branch {name} must be a mapping")
                continue
            if branch.get("status") in non_value_statuses:
                for key in (
                    "value",
                    "standardized_surprise",
                    "car",
                    "implied_growth",
                    "unique_implied_growth",
                ):
                    if key in branch and branch[key] is not None:
                        violations.append(
                            f"branch {name} status {branch.get('status')} must not carry {key}"
                        )
        implied = branches.get("implied_valuation")
        if isinstance(implied, Mapping) and implied.get("status") == "MULTIPLE_REGIONS":
            if implied.get("unique_implied_growth") is not None:
                violations.append("multiple implied regions must not emit a unique implied growth")
            if implied.get("unique_market_expectation") is not None:
                violations.append(
                    "multiple implied regions must not emit a unique market expectation"
                )
    try:
        json.dumps(payload)
    except (TypeError, ValueError) as exc:
        violations.append(f"payload is not JSON serializable: {exc}")
    return violations


def assert_no_single_market_expectation(payload: Mapping[str, Any]) -> None:
    violations = validate_expectation_gap(payload)
    if violations:
        raise InputContractError("; ".join(violations))
