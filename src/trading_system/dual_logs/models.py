"""Data contracts and buffered 3-tier regime classifier for the dual-log stores.

Governance red lines are embedded on every serialized payload:
``status="PROPOSED"``, ``authority=False``, ``investment_value="UNKNOWN"``,
``live_execution_blocked=True``, ``broker_connected=False``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from trading_system.signal_contracts.models import GOVERNANCE_FLAGS, MarketRegime

DUAL_LOGS_GOVERNANCE_FLAGS: Final[dict[str, Any]] = dict(GOVERNANCE_FLAGS)

INVESTMENT_LOG_ROOT_NAME: Final[str] = "investment_time_capsule"
ENGINEERING_LOG_ROOT_NAME: Final[str] = "engineering_ops_health"

CAPSULE_SCHEMA: Final[str] = "ts.dual_logs.investment_time_capsule@1.0"
WATCH_SCHEMA: Final[str] = "ts.dual_logs.watched_not_bought@1.0"
OUTCOME_SCHEMA: Final[str] = "ts.dual_logs.outcome_backfill@1.0"
PIPELINE_HEALTH_SCHEMA: Final[str] = "ts.dual_logs.pipeline_run_health@1.0"
QUALITY_GATE_SCHEMA: Final[str] = "ts.dual_logs.quality_gate_health@1.0"

ActionKind = Literal[
    "BOUGHT",
    "SOLD",
    "WATCHED_NOT_BOUGHT",
    "VETOED_BLOCKED",
    "NO_ACTION",
]

RegimeTier = Literal["OFFENSIVE", "CONSOLIDATION", "DEFENSIVE"]

_VALID_REGIME_TIERS: Final[frozenset[str]] = frozenset({"OFFENSIVE", "CONSOLIDATION", "DEFENSIVE"})


def _normalize_regime_tier(raw: str | MarketRegime | None) -> RegimeTier:
    if isinstance(raw, MarketRegime):
        text = raw.value
    else:
        text = str(raw or "").strip().upper()
    if text in _VALID_REGIME_TIERS:
        return text  # type: ignore[return-value]
    return "CONSOLIDATION"


def classify_raw_regime_from_context(market_context: Mapping[str, Any]) -> RegimeTier:
    """Map daily PIT market context to a raw 3-tier regime (no lookahead)."""

    tradability = str(market_context.get("tradability") or "").strip().upper()
    sentiment = str(market_context.get("sentiment") or "").strip().upper()
    red_lights_raw = market_context.get("red_lights")
    green_lights_raw = market_context.get("green_lights")
    red_lights = int(red_lights_raw) if isinstance(red_lights_raw, int | float) else 0
    green_lights = int(green_lights_raw) if isinstance(green_lights_raw, int | float) else 0

    if (
        tradability in {"DEFENSIVE", "CASH_FIRST", "HALT"}
        or red_lights >= 2
        or market_context.get("no_new_positions") is True
        or market_context.get("gate_blocked") is True
    ):
        return "DEFENSIVE"
    if (
        tradability in {"ACTIVE", "OFFENSIVE"}
        or (green_lights >= 2 and red_lights == 0)
        or (sentiment in {"MAIN_UP", "FERMENT"} and red_lights == 0 and tradability == "NORMAL")
    ):
        return "OFFENSIVE"
    return "CONSOLIDATION"


@dataclass(frozen=True)
class RegimeTransitionResult:
    """Slow-buffered 3-tier market regime state (prefer sluggish over twitchy)."""

    raw_regime: RegimeTier
    confirmed_regime: RegimeTier
    pending_regime: RegimeTier | None
    pending_streak: int
    confirm_days_required: int
    switched_today: bool
    note_cn: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_regime": self.raw_regime,
            "confirmed_regime": self.confirmed_regime,
            "pending_regime": self.pending_regime,
            "pending_streak": self.pending_streak,
            "confirm_days_required": self.confirm_days_required,
            "switched_today": self.switched_today,
            "note_cn": self.note_cn,
        }


def determine_buffered_regime(
    market_context: Mapping[str, Any],
    *,
    previous_state: Mapping[str, Any] | None = None,
    confirm_days: int = 3,
    fast_defensive_days: int = 2,
) -> RegimeTransitionResult:
    """Apply sluggish confirmation buffering to 3-tier market regime switching.

    - Switching into ``DEFENSIVE`` uses ``fast_defensive_days`` (default 2) so
      drawdown protection reacts slightly sooner than offensive re-entry,
      while still rejecting 1-day whipsaw noise.
    - Switching into ``OFFENSIVE`` or ``CONSOLIDATION`` requires ``confirm_days``
      (default 3) consecutive trading days of consistent raw signal.
    """

    req_normal = max(1, int(confirm_days))
    req_def = max(1, min(req_normal, int(fast_defensive_days)))
    raw = classify_raw_regime_from_context(market_context)

    if not previous_state or not previous_state.get("confirmed_regime"):
        return RegimeTransitionResult(
            raw_regime=raw,
            confirmed_regime=raw,
            pending_regime=None,
            pending_streak=0,
            confirm_days_required=req_normal,
            switched_today=False,
            note_cn=f"初始化市场世道为 {raw}（后续切换需连续确认缓冲）。",
        )

    prev_confirmed = _normalize_regime_tier(str(previous_state.get("confirmed_regime")))
    prev_pending_raw = previous_state.get("pending_regime")
    prev_pending = _normalize_regime_tier(str(prev_pending_raw)) if prev_pending_raw else None
    prev_streak = int(previous_state.get("pending_streak") or 0)

    if raw == prev_confirmed:
        return RegimeTransitionResult(
            raw_regime=raw,
            confirmed_regime=prev_confirmed,
            pending_regime=None,
            pending_streak=0,
            confirm_days_required=req_normal,
            switched_today=False,
            note_cn=f"维持确认世道 {prev_confirmed}，当日信号一致。",
        )

    required = req_def if raw == "DEFENSIVE" else req_normal
    streak = (prev_streak + 1) if prev_pending == raw else 1
    if streak >= required:
        return RegimeTransitionResult(
            raw_regime=raw,
            confirmed_regime=raw,
            pending_regime=None,
            pending_streak=0,
            confirm_days_required=required,
            switched_today=True,
            note_cn=f"连续 {streak} 个交易日确认，世道由 {prev_confirmed} 切换为 {raw}。",
        )

    return RegimeTransitionResult(
        raw_regime=raw,
        confirmed_regime=prev_confirmed,
        pending_regime=raw,
        pending_streak=streak,
        confirm_days_required=required,
        switched_today=False,
        note_cn=(
            f"当日原始信号为 {raw}（缓冲确认 {streak}/{required} 天），"
            f"宁钝勿敏，暂维持 {prev_confirmed}。"
        ),
    )


@dataclass(frozen=True)
class DecisionActionEntry:
    """Single frozen decision or non-action record inside a daily capsule."""

    symbol: str
    name: str
    actor: str
    action: ActionKind
    reason_cn: str
    price_at_decision: float | None = None
    system_score: float | None = None
    conflict_status: str = "UNKNOWN"
    veto_reasons: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "actor": self.actor,
            "action": self.action,
            "reason_cn": self.reason_cn,
            "price_at_decision": self.price_at_decision,
            "system_score": self.system_score,
            "conflict_status": self.conflict_status,
            "veto_reasons": list(self.veto_reasons),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class InvestmentTimeCapsuleRecord:
    """Daily PIT-frozen investment research & decision capsule (Store A)."""

    capsule_id: str
    trade_date: str
    frozen_at: str
    regime_state: RegimeTransitionResult
    market_context: Mapping[str, Any]
    pit_facts: Mapping[str, Any]
    judge_aggregations: Sequence[Mapping[str, Any]]
    decision_actions: Sequence[DecisionActionEntry]
    conflict_watchlist: Sequence[Mapping[str, Any]] = ()
    shadow_arena_summary: Mapping[str, Any] | None = None
    notes_cn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": CAPSULE_SCHEMA,
            "ledger_domain": INVESTMENT_LOG_ROOT_NAME,
            **DUAL_LOGS_GOVERNANCE_FLAGS,
            "capsule_id": self.capsule_id,
            "trade_date": self.trade_date,
            "frozen_at": self.frozen_at,
            "regime_state": self.regime_state.to_dict(),
            "market_context": dict(self.market_context),
            "pit_facts": dict(self.pit_facts),
            "judge_aggregations": [dict(item) for item in self.judge_aggregations],
            "decision_actions": [item.to_dict() for item in self.decision_actions],
            "conflict_watchlist": [dict(item) for item in self.conflict_watchlist],
            "shadow_arena_summary": (
                dict(self.shadow_arena_summary) if self.shadow_arena_summary is not None else None
            ),
            "notes_cn": self.notes_cn,
        }


@dataclass(frozen=True)
class WatchNotBoughtEntry:
    """Explicit record of a researched-but-not-bought or blocked candidate."""

    record_id: str
    trade_date: str
    recorded_at: str
    symbol: str
    name: str
    actor: str
    action: Literal["WATCHED_NOT_BOUGHT", "VETOED_BLOCKED"]
    reason_cn: str
    price_at_decision: float | None = None
    regime: RegimeTier = "CONSOLIDATION"
    judge_summary: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": WATCH_SCHEMA,
            "ledger_domain": INVESTMENT_LOG_ROOT_NAME,
            **DUAL_LOGS_GOVERNANCE_FLAGS,
            "record_id": self.record_id,
            "trade_date": self.trade_date,
            "recorded_at": self.recorded_at,
            "symbol": self.symbol,
            "name": self.name,
            "actor": self.actor,
            "action": self.action,
            "reason_cn": self.reason_cn,
            "price_at_decision": self.price_at_decision,
            "regime": self.regime,
            "judge_summary": dict(self.judge_summary),
        }


@dataclass(frozen=True)
class OutcomeBackfillEntry:
    """Append-only 20/60 trading-day forward outcome + post-mortem adjudication."""

    backfill_id: str
    capsule_id: str
    symbol: str
    name: str
    action: str
    decision_date: str
    horizon_days: int
    evaluated_end_date: str
    backfilled_at: str
    entry_close: float
    end_close: float
    forward_return_pct: float
    benchmark_return_pct: float | None
    excess_return_pct: float | None
    max_drawdown_pct: float
    max_runup_pct: float
    conflict_status: str
    judge_adjudication: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": OUTCOME_SCHEMA,
            "ledger_domain": INVESTMENT_LOG_ROOT_NAME,
            **DUAL_LOGS_GOVERNANCE_FLAGS,
            "backfill_id": self.backfill_id,
            "capsule_id": self.capsule_id,
            "symbol": self.symbol,
            "name": self.name,
            "action": self.action,
            "decision_date": self.decision_date,
            "horizon_days": self.horizon_days,
            "evaluated_end_date": self.evaluated_end_date,
            "backfilled_at": self.backfilled_at,
            "entry_close": round(self.entry_close, 4),
            "end_close": round(self.end_close, 4),
            "forward_return_pct": round(self.forward_return_pct, 4),
            "benchmark_return_pct": (
                round(self.benchmark_return_pct, 4)
                if self.benchmark_return_pct is not None
                else None
            ),
            "excess_return_pct": (
                round(self.excess_return_pct, 4) if self.excess_return_pct is not None else None
            ),
            "max_drawdown_pct": round(self.max_drawdown_pct, 4),
            "max_runup_pct": round(self.max_runup_pct, 4),
            "conflict_status": self.conflict_status,
            "judge_adjudication": dict(self.judge_adjudication),
        }


@dataclass(frozen=True)
class PipelineRunHealthEntry:
    """Append-only 18:35 (or manual) pipeline operational telemetry (Store B)."""

    run_id: str
    recorded_at: str
    trade_date: str | None
    trigger: str
    overall_ok: bool
    degraded: bool
    elapsed_seconds: float | None
    step_statuses: Mapping[str, Mapping[str, Any]]
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    metrics: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PIPELINE_HEALTH_SCHEMA,
            "ledger_domain": ENGINEERING_LOG_ROOT_NAME,
            **DUAL_LOGS_GOVERNANCE_FLAGS,
            "run_id": self.run_id,
            "recorded_at": self.recorded_at,
            "trade_date": self.trade_date,
            "trigger": self.trigger,
            "overall_ok": self.overall_ok,
            "degraded": self.degraded,
            "elapsed_seconds": self.elapsed_seconds,
            "step_statuses": {k: dict(v) for k, v in self.step_statuses.items()},
            "warnings": list(self.warnings),
            "errors": list(self.errors),
            "metrics": dict(self.metrics),
        }


@dataclass(frozen=True)
class QualityGateHealthEntry:
    """Append-only pre-push quality gate and repo hygiene telemetry (Store B)."""

    gate_run_id: str
    recorded_at: str
    repo_root: str
    git_branch: str
    git_head: str
    passed: bool
    total_elapsed_seconds: float
    checks: Sequence[Mapping[str, Any]]
    failure_categories: tuple[str, ...] = ()
    architecture_metrics: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": QUALITY_GATE_SCHEMA,
            "ledger_domain": ENGINEERING_LOG_ROOT_NAME,
            **DUAL_LOGS_GOVERNANCE_FLAGS,
            "gate_run_id": self.gate_run_id,
            "recorded_at": self.recorded_at,
            "repo_root": self.repo_root,
            "git_branch": self.git_branch,
            "git_head": self.git_head,
            "passed": self.passed,
            "total_elapsed_seconds": round(self.total_elapsed_seconds, 3),
            "checks": [dict(c) for c in self.checks],
            "failure_categories": list(self.failure_categories),
            "architecture_metrics": dict(self.architecture_metrics),
        }
