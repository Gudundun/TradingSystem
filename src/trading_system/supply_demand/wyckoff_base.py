"""IDEA-008 Milestone 2A — pure HFQ, strictly causal Wyckoff supply/demand engine.

This module is a deterministic, dependency-free (stdlib only) implementation of
four auditable primitives requested by the M2A task:

1. Demand/supply pressure and volume efficiency (CLV, RVOL, up/down volume
   ratios, CLV-weighted net pressure, up/down efficiency).
2. Causal Weis Wave segmentation (no ZigZag repaint; close-extreme pivots;
   reversal confirmed only with ``<= t`` data and ``k * ATR20``).
3. Effort-vs-result / rolling 60-day VSA OLS residual and three VSA events.
4. Causal 20-day prior support/resistance, box compression / cause score,
   Spring / UTAD / SOS / LPS events, state classification and at least two
   coexisting hypotheses.

All thresholds and windows are loaded from ``configs/v1_wyckoff_supply_rules.json``.
All calculations use HFQ (后复权) bars only.  No I/O, network, wall clock or
randomness is used inside :func:`analyze`.

Red lines inherited from ``008-spec@0.2``:
* ``actor_identity_status`` is always ``UNIDENTIFIED``; no price/volume-derived
  personified or psychological assertions are emitted.
* Every result is ``status="PROPOSED"``, ``authority=False``,
  ``investment_value="UNKNOWN"``, ``param_status="V1_CANDIDATE_UNCALIBRATED"``
  and ``live_execution_blocked=True``.
* One-word limit-lock bars (``H == L`` or explicit distortion flag) are marked
  ``DISTORTED_BY_LIMIT_LOCK``, are excluded from VSA/structure event detection
  and do not trigger a Weis Wave reversal; CLV is ``UNDEFINED`` for ``H == L``.

Prefix invariance
-----------------
``analyze(bars, config, as_of=t)`` first truncates the input to bars with
``trade_date <= t`` and then runs a single forward pass.  Every daily record is
built only from bars at or before that day; no later bar is read.  Frozen waves
are never mutated.  Therefore the prefix output at ``<= t`` is identical whether
future bars are absent, present, or tampered with.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

from trading_system.supply_demand.config_paths import DEFAULT_WYCKOFF_SUPPLY_RULES_PATH
from trading_system.supply_demand.governance import (
    OUTPUT_META_V1,
    assert_no_unsourced_actor_claims,
    to_jsonable,
)

__all__ = [
    "CAUSE_CN",
    "ENGINE_VERSION",
    "EVENT_CN",
    "STATE_CN",
    "VSA_STATUS_CN",
    "WAVE_DIR_CN",
    "WyckoffBar",
    "WyckoffConfig",
    "analyze",
    "clv",
    "load_config",
]

ENGINE_VERSION = "idea008.wyckoff-supply-engine@0.1"

STATE_CN: dict[str, str] = {
    "DEMAND_DOMINANT": "需求占优",
    "ABSORPTION_WATCH": "吸收观察",
    "EQUILIBRIUM": "供需均衡",
    "SUPPLY_PRESSURE": "供给压制",
    "DISTRIBUTION_WARN": "派发预警",
    "UNKNOWN": "数据不足",
}

EVENT_CN: dict[str, str] = {
    "WAVE_DEMAND_EXHAUSTION": "上涨波需求枯竭",
    "WAVE_SUPPLY_EXHAUSTION": "下跌波供给枯竭",
    "EFFORT_NO_RESULT_SUPPLY_WARN": "放量滞涨供给警示",
    "EFFORT_ABSORPTION_DEMAND_WATCH": "放量下影吸收观察",
    "NO_SUPPLY_TEST": "缩量无供给测试",
    "SPRING_CANDIDATE": "弹簧效应候选",
    "UTAD_CANDIDATE": "上冲回落候选",
    "SOS_BREAKOUT": "强势信号突破",
    "LPS_PULLBACK_WATCH": "最后支撑点回踩观察",
}

WAVE_DIR_CN: dict[str, str] = {"UP": "上涨波", "DOWN": "下跌波"}

CAUSE_CN: dict[str, str] = {
    "CAUSE_INSUFFICIENT": "数据不足",
    "CAUSE_NONE": "无明显压缩",
    "CAUSE_BUILDING": "蓄势初期",
    "CAUSE_MODERATE": "蓄势中等",
    "CAUSE_STRONG": "蓄势充分",
}

VSA_STATUS_CN: dict[str, str] = {
    "COMPUTED": "已计算",
    "INSUFFICIENT_HISTORY": "历史不足",
    "UNDEFINED": "无法定义",
    "DISTORTED_BY_LIMIT_LOCK": "一字板锁死失真",
    "MISSING": "缺失",
}

DISTORTION_CN: dict[str, str] = {
    "CLEAN": "无失真",
    "LIMIT_HIT_CAUTION": "涨跌停警示",
    "DISTORTED_BY_LIMIT_LOCK": "一字板锁死失真",
}

_METRIC_CN: dict[str, str] = {
    "clv": "收盘位置",
    "rvol_20": "相对量比",
    "up_down_vol_ratio_10": "10日上涨/下跌量比",
    "up_down_vol_ratio_20": "20日上涨/下跌量比",
    "clv_net_pressure_10": "10日收盘位置净压力",
    "clv_net_pressure_20": "20日收盘位置净压力",
    "up_vs_down_efficiency_20": "20日涨跌效率比",
}

_REQUIRED_META = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
}

_HFQ_BASES = frozenset({"HFQ", "HFQ_FALLBACK_TO_DAY_RATIO_1"})
_HL_EPS = 1e-9


def _check_meta(data: Mapping[str, Any], where: str) -> None:
    for key, expected in _REQUIRED_META.items():
        if key not in data:
            raise ValueError(f"{where}: missing required metadata {key!r}")
        if data[key] != expected:
            raise ValueError(f"{where}: {key!r} must be {expected!r}, got {data[key]!r}")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class WindowsConfig:
    rvol_window: int
    rvol_basis: str
    flow_windows: tuple[int, ...]
    flow_basis: str
    efficiency_window: int
    efficiency_basis: str
    atr_window: int
    atr_basis: str
    vsa_window: int
    vsa_min_samples: int
    prior_box_window: int

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WindowsConfig:
        _check_meta(data, "windows")
        windows = tuple(int(x) for x in data["flow_windows"])
        if not windows or any(w < 1 for w in windows):
            raise ValueError("windows.flow_windows must be positive integers")
        cfg = cls(
            rvol_window=int(data["rvol_window"]),
            rvol_basis=str(data["rvol_basis"]),
            flow_windows=windows,
            flow_basis=str(data["flow_basis"]),
            efficiency_window=int(data["efficiency_window"]),
            efficiency_basis=str(data["efficiency_basis"]),
            atr_window=int(data["atr_window"]),
            atr_basis=str(data["atr_basis"]),
            vsa_window=int(data["vsa_window"]),
            vsa_min_samples=int(data["vsa_min_samples"]),
            prior_box_window=int(data["prior_box_window"]),
        )
        if cfg.rvol_basis != "PRIOR_EXCLUDING_CURRENT":
            raise ValueError("windows.rvol_basis must be PRIOR_EXCLUDING_CURRENT")
        if cfg.flow_basis != "INCLUDING_CURRENT":
            raise ValueError("windows.flow_basis must be INCLUDING_CURRENT")
        if cfg.efficiency_basis != "ABS_BODY_PCT_OVER_PREV_CLOSE":
            raise ValueError("windows.efficiency_basis must be ABS_BODY_PCT_OVER_PREV_CLOSE")
        if cfg.atr_basis != "SMA_TRUE_RANGE_INCLUDING_CURRENT":
            raise ValueError("windows.atr_basis must be SMA_TRUE_RANGE_INCLUDING_CURRENT")
        if cfg.atr_window < 1 or cfg.rvol_window < 1 or cfg.efficiency_window < 1:
            raise ValueError("window lengths must be >= 1")
        if cfg.vsa_window < cfg.vsa_min_samples or cfg.vsa_min_samples < 2:
            raise ValueError("vsa_window must be >= vsa_min_samples >= 2")
        if cfg.prior_box_window < 1:
            raise ValueError("prior_box_window must be >= 1")
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "rvol_window": self.rvol_window,
            "rvol_basis": self.rvol_basis,
            "flow_windows": list(self.flow_windows),
            "flow_basis": self.flow_basis,
            "efficiency_window": self.efficiency_window,
            "efficiency_basis": self.efficiency_basis,
            "atr_window": self.atr_window,
            "atr_basis": self.atr_basis,
            "vsa_window": self.vsa_window,
            "vsa_min_samples": self.vsa_min_samples,
            "prior_box_window": self.prior_box_window,
        }


@dataclass(frozen=True)
class PressureConfig:
    clv_net_pressure_n: str
    efficiency_basis: str
    min_direction_days: int

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PressureConfig:
        _check_meta(data, "pressure")
        cfg = cls(
            clv_net_pressure_n=str(data["clv_net_pressure_n"]),
            efficiency_basis=str(data["efficiency_basis"]),
            min_direction_days=int(data["min_direction_days"]),
        )
        if cfg.clv_net_pressure_n != "VALID_DAYS":
            raise ValueError("pressure.clv_net_pressure_n must be VALID_DAYS")
        if cfg.efficiency_basis != "ABS_BODY_PCT_OVER_PREV_CLOSE":
            raise ValueError("pressure.efficiency_basis must be ABS_BODY_PCT_OVER_PREV_CLOSE")
        if cfg.min_direction_days < 1:
            raise ValueError("pressure.min_direction_days must be >= 1")
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "clv_net_pressure_n": self.clv_net_pressure_n,
            "efficiency_basis": self.efficiency_basis,
            "min_direction_days": self.min_direction_days,
        }


@dataclass(frozen=True)
class WeisWaveConfig:
    segment_basis: str
    extreme_basis: str
    initial_direction_basis: str
    reversal_k_atr: float
    volume_contraction_ratio: float
    supply_exhaustion_low_proximity: float
    demand_exhaustion_new_high_tolerance: float
    effort_efficiency_baseline_window: int
    min_wave_bars: int

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WeisWaveConfig:
        _check_meta(data, "weis_wave")
        cfg = cls(
            segment_basis=str(data["segment_basis"]),
            extreme_basis=str(data["extreme_basis"]),
            initial_direction_basis=str(data["initial_direction_basis"]),
            reversal_k_atr=float(data["reversal_k_atr"]),
            volume_contraction_ratio=float(data["volume_contraction_ratio"]),
            supply_exhaustion_low_proximity=float(data["supply_exhaustion_low_proximity"]),
            demand_exhaustion_new_high_tolerance=float(
                data["demand_exhaustion_new_high_tolerance"]
            ),
            effort_efficiency_baseline_window=int(data["effort_efficiency_baseline_window"]),
            min_wave_bars=int(data["min_wave_bars"]),
        )
        if cfg.segment_basis != "NON_OVERLAPPING_CLOSE_EXTREME":
            raise ValueError("weis_wave.segment_basis must be NON_OVERLAPPING_CLOSE_EXTREME")
        if cfg.extreme_basis != "CLOSE":
            raise ValueError("weis_wave.extreme_basis must be CLOSE")
        if cfg.initial_direction_basis != "FIRST_TWO_CLOSES":
            raise ValueError("weis_wave.initial_direction_basis must be FIRST_TWO_CLOSES")
        if cfg.reversal_k_atr <= 0:
            raise ValueError("weis_wave.reversal_k_atr must be > 0")
        if not (0.0 < cfg.volume_contraction_ratio <= 1.0):
            raise ValueError("weis_wave.volume_contraction_ratio must be in (0,1]")
        if cfg.supply_exhaustion_low_proximity < 0:
            raise ValueError("weis_wave.supply_exhaustion_low_proximity must be >= 0")
        if cfg.effort_efficiency_baseline_window < 1:
            raise ValueError("weis_wave.effort_efficiency_baseline_window must be >= 1")
        if cfg.min_wave_bars < 1:
            raise ValueError("weis_wave.min_wave_bars must be >= 1")
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_basis": self.segment_basis,
            "extreme_basis": self.extreme_basis,
            "initial_direction_basis": self.initial_direction_basis,
            "reversal_k_atr": self.reversal_k_atr,
            "volume_contraction_ratio": self.volume_contraction_ratio,
            "supply_exhaustion_low_proximity": self.supply_exhaustion_low_proximity,
            "demand_exhaustion_new_high_tolerance": self.demand_exhaustion_new_high_tolerance,
            "effort_efficiency_baseline_window": self.effort_efficiency_baseline_window,
            "min_wave_bars": self.min_wave_bars,
        }


@dataclass(frozen=True)
class VsaConfig:
    include_current_in_regression: bool
    exclude_limit_lock_from_fit: bool
    residual_std_ddof: int
    require_computed_vsa_for_events: bool
    supply_rvol_min: float
    supply_clv_max: float
    supply_low_result_z_max: float
    supply_upper_shadow_min: float
    absorption_rvol_min: float
    absorption_clv_min: float
    absorption_low_zone_drawdown_min: float
    absorption_near_low_tolerance: float
    no_supply_rvol_max: float
    no_supply_range_atr_max: float
    no_supply_clv_min: float

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VsaConfig:
        _check_meta(data, "vsa")
        cfg = cls(
            include_current_in_regression=bool(data["include_current_in_regression"]),
            exclude_limit_lock_from_fit=bool(data["exclude_limit_lock_from_fit"]),
            residual_std_ddof=int(data["residual_std_ddof"]),
            require_computed_vsa_for_events=bool(data["require_computed_vsa_for_events"]),
            supply_rvol_min=float(data["supply_rvol_min"]),
            supply_clv_max=float(data["supply_clv_max"]),
            supply_low_result_z_max=float(data["supply_low_result_z_max"]),
            supply_upper_shadow_min=float(data["supply_upper_shadow_min"]),
            absorption_rvol_min=float(data["absorption_rvol_min"]),
            absorption_clv_min=float(data["absorption_clv_min"]),
            absorption_low_zone_drawdown_min=float(data["absorption_low_zone_drawdown_min"]),
            absorption_near_low_tolerance=float(data["absorption_near_low_tolerance"]),
            no_supply_rvol_max=float(data["no_supply_rvol_max"]),
            no_supply_range_atr_max=float(data["no_supply_range_atr_max"]),
            no_supply_clv_min=float(data["no_supply_clv_min"]),
        )
        if cfg.residual_std_ddof not in (0, 1):
            raise ValueError("vsa.residual_std_ddof must be 0 or 1")
        if not cfg.include_current_in_regression:
            raise ValueError("vsa.include_current_in_regression must be true")
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "include_current_in_regression": self.include_current_in_regression,
            "exclude_limit_lock_from_fit": self.exclude_limit_lock_from_fit,
            "residual_std_ddof": self.residual_std_ddof,
            "require_computed_vsa_for_events": self.require_computed_vsa_for_events,
            "supply_rvol_min": self.supply_rvol_min,
            "supply_clv_max": self.supply_clv_max,
            "supply_low_result_z_max": self.supply_low_result_z_max,
            "supply_upper_shadow_min": self.supply_upper_shadow_min,
            "absorption_rvol_min": self.absorption_rvol_min,
            "absorption_clv_min": self.absorption_clv_min,
            "absorption_low_zone_drawdown_min": self.absorption_low_zone_drawdown_min,
            "absorption_near_low_tolerance": self.absorption_near_low_tolerance,
            "no_supply_rvol_max": self.no_supply_rvol_max,
            "no_supply_range_atr_max": self.no_supply_range_atr_max,
            "no_supply_clv_min": self.no_supply_clv_min,
        }


@dataclass(frozen=True)
class RangeConfig:
    spring_clv_min: float
    utad_clv_max: float
    sos_rvol_min: float
    sos_clv_min: float
    sos_min_range_atr: float
    sos_break_margin_pct: float
    lps_window_days: int
    lps_touch_tolerance: float
    lps_max_rvol: float
    lps_require_close_above_support: bool
    cause_max_box_width_pct: float
    cause_min_history_bars: int
    cause_building_min_days: int
    cause_moderate_min_days: int
    cause_strong_min_days: int

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RangeConfig:
        _check_meta(data, "range")
        cfg = cls(
            spring_clv_min=float(data["spring_clv_min"]),
            utad_clv_max=float(data["utad_clv_max"]),
            sos_rvol_min=float(data["sos_rvol_min"]),
            sos_clv_min=float(data["sos_clv_min"]),
            sos_min_range_atr=float(data["sos_min_range_atr"]),
            sos_break_margin_pct=float(data["sos_break_margin_pct"]),
            lps_window_days=int(data["lps_window_days"]),
            lps_touch_tolerance=float(data["lps_touch_tolerance"]),
            lps_max_rvol=float(data["lps_max_rvol"]),
            lps_require_close_above_support=bool(data["lps_require_close_above_support"]),
            cause_max_box_width_pct=float(data["cause_max_box_width_pct"]),
            cause_min_history_bars=int(data["cause_min_history_bars"]),
            cause_building_min_days=int(data["cause_building_min_days"]),
            cause_moderate_min_days=int(data["cause_moderate_min_days"]),
            cause_strong_min_days=int(data["cause_strong_min_days"]),
        )
        if not (
            0
            < cfg.cause_building_min_days
            <= cfg.cause_moderate_min_days
            <= cfg.cause_strong_min_days
        ):
            raise ValueError("cause day thresholds must satisfy 0 < building <= moderate <= strong")
        if cfg.lps_window_days < 1 or cfg.cause_min_history_bars < 1:
            raise ValueError("range windows must be >= 1")
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "spring_clv_min": self.spring_clv_min,
            "utad_clv_max": self.utad_clv_max,
            "sos_rvol_min": self.sos_rvol_min,
            "sos_clv_min": self.sos_clv_min,
            "sos_min_range_atr": self.sos_min_range_atr,
            "sos_break_margin_pct": self.sos_break_margin_pct,
            "lps_window_days": self.lps_window_days,
            "lps_touch_tolerance": self.lps_touch_tolerance,
            "lps_max_rvol": self.lps_max_rvol,
            "lps_require_close_above_support": self.lps_require_close_above_support,
            "cause_max_box_width_pct": self.cause_max_box_width_pct,
            "cause_min_history_bars": self.cause_min_history_bars,
            "cause_building_min_days": self.cause_building_min_days,
            "cause_moderate_min_days": self.cause_moderate_min_days,
            "cause_strong_min_days": self.cause_strong_min_days,
        }


@dataclass(frozen=True)
class StateRulesConfig:
    state_min_bars: int
    demand_pressure_min: float
    supply_pressure_max: float
    demand_updown_min: float
    supply_updown_max: float
    demand_efficiency_min: float
    supply_efficiency_max: float
    distribution_pressure_max: float
    distribution_updown_max: float
    absorption_pressure_min: float
    strong_demand_pressure_min: float
    demand_score_dominant_min: int
    supply_score_pressure_min: int
    conflict_score_min: int
    supply_score_min_with_pressure: int
    absorption_demand_score_min: int
    demand_events: tuple[str, ...]
    strong_demand_events: tuple[str, ...]
    absorption_events: tuple[str, ...]
    distribution_events: tuple[str, ...]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StateRulesConfig:
        _check_meta(data, "state_rules")
        cfg = cls(
            state_min_bars=int(data["state_min_bars"]),
            demand_pressure_min=float(data["demand_pressure_min"]),
            supply_pressure_max=float(data["supply_pressure_max"]),
            demand_updown_min=float(data["demand_updown_min"]),
            supply_updown_max=float(data["supply_updown_max"]),
            demand_efficiency_min=float(data["demand_efficiency_min"]),
            supply_efficiency_max=float(data["supply_efficiency_max"]),
            distribution_pressure_max=float(data["distribution_pressure_max"]),
            distribution_updown_max=float(data["distribution_updown_max"]),
            absorption_pressure_min=float(data["absorption_pressure_min"]),
            strong_demand_pressure_min=float(data["strong_demand_pressure_min"]),
            demand_score_dominant_min=int(data["demand_score_dominant_min"]),
            supply_score_pressure_min=int(data["supply_score_pressure_min"]),
            conflict_score_min=int(data["conflict_score_min"]),
            supply_score_min_with_pressure=int(data["supply_score_min_with_pressure"]),
            absorption_demand_score_min=int(data["absorption_demand_score_min"]),
            demand_events=tuple(str(x) for x in data["demand_events"]),
            strong_demand_events=tuple(str(x) for x in data["strong_demand_events"]),
            absorption_events=tuple(str(x) for x in data["absorption_events"]),
            distribution_events=tuple(str(x) for x in data["distribution_events"]),
        )
        if cfg.state_min_bars < 1:
            raise ValueError("state_rules.state_min_bars must be >= 1")
        for event in (
            cfg.demand_events
            + cfg.strong_demand_events
            + cfg.absorption_events
            + cfg.distribution_events
        ):
            if event not in EVENT_CN:
                raise ValueError(f"state_rules references unknown event {event!r}")
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_min_bars": self.state_min_bars,
            "demand_pressure_min": self.demand_pressure_min,
            "supply_pressure_max": self.supply_pressure_max,
            "demand_updown_min": self.demand_updown_min,
            "supply_updown_max": self.supply_updown_max,
            "demand_efficiency_min": self.demand_efficiency_min,
            "supply_efficiency_max": self.supply_efficiency_max,
            "distribution_pressure_max": self.distribution_pressure_max,
            "distribution_updown_max": self.distribution_updown_max,
            "absorption_pressure_min": self.absorption_pressure_min,
            "strong_demand_pressure_min": self.strong_demand_pressure_min,
            "demand_score_dominant_min": self.demand_score_dominant_min,
            "supply_score_pressure_min": self.supply_score_pressure_min,
            "conflict_score_min": self.conflict_score_min,
            "supply_score_min_with_pressure": self.supply_score_min_with_pressure,
            "absorption_demand_score_min": self.absorption_demand_score_min,
            "demand_events": list(self.demand_events),
            "strong_demand_events": list(self.strong_demand_events),
            "absorption_events": list(self.absorption_events),
            "distribution_events": list(self.distribution_events),
        }


@dataclass(frozen=True)
class HypothesesConfig:
    min_hypotheses: int
    review_horizons_trading_days: tuple[int, ...]
    actor_identity_status: str
    default_coexistence_relation: str

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HypothesesConfig:
        _check_meta(data, "hypotheses")
        cfg = cls(
            min_hypotheses=int(data["min_hypotheses"]),
            review_horizons_trading_days=tuple(
                int(x) for x in data["review_horizons_trading_days"]
            ),
            actor_identity_status=str(data["actor_identity_status"]),
            default_coexistence_relation=str(data["default_coexistence_relation"]),
        )
        if cfg.min_hypotheses < 2:
            raise ValueError("hypotheses.min_hypotheses must be >= 2")
        if cfg.actor_identity_status != "UNIDENTIFIED":
            raise ValueError("hypotheses.actor_identity_status must be UNIDENTIFIED")
        if cfg.default_coexistence_relation != "COEXIST":
            raise ValueError("hypotheses.default_coexistence_relation must be COEXIST")
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_hypotheses": self.min_hypotheses,
            "review_horizons_trading_days": list(self.review_horizons_trading_days),
            "actor_identity_status": self.actor_identity_status,
            "default_coexistence_relation": self.default_coexistence_relation,
        }


@dataclass(frozen=True)
class WyckoffConfig:
    schema_id: str
    version: str
    price_basis: str
    numeric_epsilon: float
    windows: WindowsConfig
    pressure: PressureConfig
    weis_wave: WeisWaveConfig
    vsa: VsaConfig
    range: RangeConfig
    state_rules: StateRulesConfig
    hypotheses: HypothesesConfig
    notes: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WyckoffConfig:
        _check_meta(data, "config")
        if data.get("price_basis") != "HFQ":
            raise ValueError("config.price_basis must be HFQ")
        eps = float(data["numeric_epsilon"])
        if not (math.isfinite(eps) and eps > 0):
            raise ValueError("config.numeric_epsilon must be finite and > 0")
        return cls(
            schema_id=str(data["schema_id"]),
            version=str(data["version"]),
            price_basis="HFQ",
            numeric_epsilon=eps,
            windows=WindowsConfig.from_dict(data["windows"]),
            pressure=PressureConfig.from_dict(data["pressure"]),
            weis_wave=WeisWaveConfig.from_dict(data["weis_wave"]),
            vsa=VsaConfig.from_dict(data["vsa"]),
            range=RangeConfig.from_dict(data["range"]),
            state_rules=StateRulesConfig.from_dict(data["state_rules"]),
            hypotheses=HypothesesConfig.from_dict(data["hypotheses"]),
            notes=str(data.get("notes", "")),
        )

    @classmethod
    def from_json_file(cls, path: str | Path) -> WyckoffConfig:
        with Path(path).open("r", encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_id": self.schema_id,
            "version": self.version,
            "price_basis": self.price_basis,
            "numeric_epsilon": self.numeric_epsilon,
            "notes": self.notes,
            "windows": self.windows.to_dict(),
            "pressure": self.pressure.to_dict(),
            "weis_wave": self.weis_wave.to_dict(),
            "vsa": self.vsa.to_dict(),
            "range": self.range.to_dict(),
            "state_rules": self.state_rules.to_dict(),
            "hypotheses": self.hypotheses.to_dict(),
            **OUTPUT_META_V1,
        }


def load_config(path: str | Path | None = None) -> WyckoffConfig:
    if path is None:
        path = DEFAULT_WYCKOFF_SUPPLY_RULES_PATH
    return WyckoffConfig.from_json_file(path)


# ---------------------------------------------------------------------------
# Bars
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class WyckoffBar:
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float | None = None
    price_basis: str = "HFQ"
    one_word_lock_flag: bool = False
    limit_up_flag: bool = False
    limit_down_flag: bool = False
    tech_distortion_flag: str = "CLEAN"

    def __post_init__(self) -> None:
        for name in ("open", "high", "low", "close"):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"bar {self.trade_date}: {name} must be finite and > 0")
        if self.high < self.low:
            raise ValueError(f"bar {self.trade_date}: high < low")
        if not math.isfinite(self.volume) or self.volume < 0:
            raise ValueError(f"bar {self.trade_date}: volume must be finite and >= 0")
        if self.amount is not None and (not math.isfinite(self.amount) or self.amount < 0):
            raise ValueError(f"bar {self.trade_date}: amount must be finite and >= 0")
        if self.price_basis not in _HFQ_BASES:
            raise ValueError(
                f"bar {self.trade_date}: price_basis must be HFQ "
                f"(got {self.price_basis!r}); raw series is forbidden"
            )

    @property
    def is_limit_lock(self) -> bool:
        return bool(
            self.one_word_lock_flag
            or self.tech_distortion_flag == "DISTORTED_BY_LIMIT_LOCK"
            or abs(self.high - self.low) <= _HL_EPS
        )

    @property
    def distortion_flag(self) -> str:
        if self.is_limit_lock:
            return "DISTORTED_BY_LIMIT_LOCK"
        if self.tech_distortion_flag and self.tech_distortion_flag != "CLEAN":
            return self.tech_distortion_flag
        return "CLEAN"


# ---------------------------------------------------------------------------
# Basic helpers
# ---------------------------------------------------------------------------
def _finite(value: float | None) -> bool:
    return value is not None and math.isfinite(value)


def _div(numerator: float | None, denominator: float | None, eps: float) -> float | None:
    if numerator is None or denominator is None:
        return None
    if not math.isfinite(numerator) or not math.isfinite(denominator):
        return None
    if abs(denominator) <= eps:
        return None
    return numerator / denominator


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def clv(bar: WyckoffBar) -> float | None:
    """CLV = (2*close - high - low) / (high - low); None for H == L."""
    span = bar.high - bar.low
    if abs(span) <= _HL_EPS:
        return None
    return (2.0 * bar.close - bar.high - bar.low) / span


def _compute_atr(bars: Sequence[WyckoffBar], window: int) -> list[float | None]:
    n = len(bars)
    trs: list[float] = []
    for i, bar in enumerate(bars):
        if i == 0:
            tr = bar.high - bar.low
        else:
            prev_close = bars[i - 1].close
            tr = max(
                bar.high - bar.low,
                abs(bar.high - prev_close),
                abs(bar.low - prev_close),
            )
        trs.append(tr)
    atr: list[float | None] = [None] * n
    for i in range(n):
        if i + 1 >= window:
            atr[i] = sum(trs[i - window + 1 : i + 1]) / window
    return atr


def _compute_rvol(bars: Sequence[WyckoffBar], window: int, eps: float) -> list[float | None]:
    """RVOL with strictly prior window: vol[t] / mean(vol[t-window:t])."""
    n = len(bars)
    out: list[float | None] = [None] * n
    for i in range(window, n):
        prior = [bars[j].volume for j in range(i - window, i)]
        base = sum(prior) / window
        if base > eps:
            out[i] = bars[i].volume / base
    return out


def _up_down_vol_ratio(
    bars: Sequence[WyckoffBar], i: int, window: int, min_days: int, eps: float
) -> dict[str, Any]:
    metric = f"up_down_vol_ratio_{window}"
    if i < window:
        return {
            "metric_id": metric,
            "value": None,
            "status": "INSUFFICIENT_HISTORY",
            "up_vol": None,
            "down_vol": None,
            "up_days": 0,
            "down_days": 0,
            "flat_days": 0,
        }
    up_vol = 0.0
    down_vol = 0.0
    up_days = 0
    down_days = 0
    flat_days = 0
    for k in range(i - window + 1, i + 1):
        prev_close = bars[k - 1].close
        ret = bars[k].close / prev_close - 1.0
        if ret > 0:
            up_vol += bars[k].volume
            up_days += 1
        elif ret < 0:
            down_vol += bars[k].volume
            down_days += 1
        else:
            flat_days += 1
    detail = {
        "window": window,
        "up_vol": up_vol,
        "down_vol": down_vol,
        "up_days": up_days,
        "down_days": down_days,
        "flat_days": flat_days,
    }
    if up_days < min_days or down_days < min_days:
        return {
            "metric_id": metric,
            "value": None,
            "status": "UNDEFINED",
            "reason": "INSUFFICIENT_UP_OR_DOWN_DAYS",
            **detail,
        }
    if abs(down_vol) <= eps:
        return {
            "metric_id": metric,
            "value": None,
            "status": "UNDEFINED",
            "reason": "DOWN_VOLUME_ZERO",
            **detail,
        }
    return {"metric_id": metric, "value": up_vol / down_vol, "status": "COMPUTED", **detail}


def _clv_net_pressure(
    clvs: Sequence[float | None],
    rvols: Sequence[float | None],
    i: int,
    window: int,
    rvol_window: int,
    eps: float,
) -> dict[str, Any]:
    metric = f"clv_net_pressure_{window}"
    if i < rvol_window + window - 1:
        return {
            "metric_id": metric,
            "value": None,
            "status": "INSUFFICIENT_HISTORY",
            "n_valid": 0,
            "excluded": 0,
        }
    total = 0.0
    n_valid = 0
    excluded = 0
    for k in range(i - window + 1, i + 1):
        c = clvs[k]
        r = rvols[k]
        if c is None or r is None:
            excluded += 1
            continue
        total += r * c
        n_valid += 1
    detail = {"window": window, "n_valid": n_valid, "excluded": excluded, "n_basis": "VALID_DAYS"}
    if n_valid == 0:
        return {
            "metric_id": metric,
            "value": None,
            "status": "UNDEFINED",
            "reason": "NO_VALID_DAYS",
            **detail,
        }
    return {"metric_id": metric, "value": total / n_valid, "status": "COMPUTED", **detail}


def _up_down_efficiency(
    bars: Sequence[WyckoffBar],
    rvols: Sequence[float | None],
    i: int,
    window: int,
    rvol_window: int,
    min_days: int,
    eps: float,
) -> dict[str, Any]:
    metric = f"up_vs_down_efficiency_{window}"
    if i < rvol_window + window - 1:
        return {
            "metric_id": metric,
            "value": None,
            "status": "INSUFFICIENT_HISTORY",
            "up_days": 0,
            "down_days": 0,
        }
    up_body_sum = 0.0
    up_rvol_sum = 0.0
    up_days = 0
    down_body_sum = 0.0
    down_rvol_sum = 0.0
    down_days = 0
    for k in range(i - window + 1, i + 1):
        prev_close = bars[k - 1].close
        ret = bars[k].close / prev_close - 1.0
        if ret == 0:
            continue
        r = rvols[k]
        if r is None:
            continue
        body = abs(bars[k].close - bars[k].open) / prev_close
        if ret > 0:
            up_body_sum += body
            up_rvol_sum += r
            up_days += 1
        else:
            down_body_sum += body
            down_rvol_sum += r
            down_days += 1
    detail = {
        "window": window,
        "up_days": up_days,
        "down_days": down_days,
        "up_body_sum": up_body_sum,
        "up_rvol_sum": up_rvol_sum,
        "down_body_sum": down_body_sum,
        "down_rvol_sum": down_rvol_sum,
        "basis": "ABS_BODY_PCT_OVER_PREV_CLOSE_DIV_MEAN_RVOL",
    }
    if up_days < min_days or down_days < min_days:
        return {
            "metric_id": metric,
            "value": None,
            "status": "UNDEFINED",
            "reason": "INSUFFICIENT_UP_OR_DOWN_DAYS",
            **detail,
        }
    if abs(up_rvol_sum) <= eps or abs(down_rvol_sum) <= eps:
        return {
            "metric_id": metric,
            "value": None,
            "status": "UNDEFINED",
            "reason": "RVOL_SUM_ZERO",
            **detail,
        }
    up_eff = up_body_sum / up_rvol_sum
    down_eff = down_body_sum / down_rvol_sum
    detail["up_efficiency"] = up_eff
    detail["down_efficiency"] = down_eff
    if abs(down_eff) <= eps:
        return {
            "metric_id": metric,
            "value": None,
            "status": "UNDEFINED",
            "reason": "DOWN_EFFICIENCY_ZERO",
            **detail,
        }
    return {"metric_id": metric, "value": up_eff / down_eff, "status": "COMPUTED", **detail}


# ---------------------------------------------------------------------------
# VSA regression
# ---------------------------------------------------------------------------
def _vsa_day(
    bars: Sequence[WyckoffBar],
    clvs: Sequence[float | None],
    rvols: Sequence[float | None],
    atrs: Sequence[float | None],
    i: int,
    prior_high: float | None,
    prior_low: float | None,
    config: WyckoffConfig,
) -> dict[str, Any]:
    eps = config.numeric_epsilon
    c = config.windows
    vsa_c = config.vsa
    bar = bars[i]
    metric: dict[str, Any] = {"vsa_z": None, "status": "MISSING", "reason": None}
    events: list[dict[str, Any]] = []

    if bar.is_limit_lock:
        return {
            "vsa_z_metric": {
                **metric,
                "status": "DISTORTED_BY_LIMIT_LOCK",
                "reason": "limit_lock_bar_excluded",
            },
            "vsa_events": events,
            "vsa_diagnostics": {"n_samples": 0, "excluded_limit_lock": True},
        }

    start = (
        max(0, i - c.vsa_window + 1)
        if vsa_c.include_current_in_regression
        else max(0, i - c.vsa_window)
    )
    end = i + 1 if vsa_c.include_current_in_regression else i
    samples: list[tuple[int, float, float]] = []
    for k in range(start, end):
        if bars[k].is_limit_lock and vsa_c.exclude_limit_lock_from_fit:
            continue
        r = rvols[k]
        a = atrs[k]
        if r is None or r <= eps or a is None or a <= eps:
            continue
        x = math.log(r)
        y = (bars[k].high - bars[k].low) / a
        samples.append((k, x, y))

    current = next((item for item in samples if item[0] == i), None)
    if current is None or len(samples) < c.vsa_min_samples:
        return {
            "vsa_z_metric": {
                "vsa_z": None,
                "status": "INSUFFICIENT_HISTORY",
                "reason": f"valid_samples={len(samples)} < min_samples={c.vsa_min_samples}",
            },
            "vsa_events": events,
            "vsa_diagnostics": {
                "n_samples": len(samples),
                "excluded_limit_lock": False,
                "window_start": start,
                "window_end": end - 1,
            },
        }

    xs = [s[1] for s in samples]
    ys = [s[2] for s in samples]
    x_mean = sum(xs) / len(xs)
    y_mean = sum(ys) / len(ys)
    sxx = sum((x - x_mean) ** 2 for x in xs)
    sxy = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys, strict=True))
    if abs(sxx) <= eps:
        return {
            "vsa_z_metric": {"vsa_z": None, "status": "UNDEFINED", "reason": "ZERO_X_VARIANCE"},
            "vsa_events": events,
            "vsa_diagnostics": {"n_samples": len(samples), "excluded_limit_lock": False},
        }
    slope = sxy / sxx
    intercept = y_mean - slope * x_mean
    residuals = [y - (intercept + slope * x) for x, y in zip(xs, ys, strict=True)]
    dof = len(residuals) - vsa_c.residual_std_ddof
    if dof <= 0:
        return {
            "vsa_z_metric": {"vsa_z": None, "status": "UNDEFINED", "reason": "INSUFFICIENT_DOF"},
            "vsa_events": events,
            "vsa_diagnostics": {"n_samples": len(samples), "excluded_limit_lock": False},
        }
    std = math.sqrt(sum(r * r for r in residuals) / dof)
    if std <= eps:
        return {
            "vsa_z_metric": {"vsa_z": None, "status": "UNDEFINED", "reason": "ZERO_RESIDUAL_STD"},
            "vsa_events": events,
            "vsa_diagnostics": {"n_samples": len(samples), "excluded_limit_lock": False},
        }
    x_i, y_i = current[1], current[2]
    expected = intercept + slope * x_i
    residual = y_i - expected
    vsa_z = residual / std
    status = "COMPUTED"
    diagnostic = {
        "n_samples": len(samples),
        "slope": slope,
        "intercept": intercept,
        "expected_range_atr": expected,
        "residual": residual,
        "residual_std": std,
        "vsa_z": vsa_z,
        "excluded_limit_lock": False,
        "window_start": start,
        "window_end": end - 1,
    }
    metric = {"vsa_z": vsa_z, "status": status, "reason": None}

    if vsa_c.require_computed_vsa_for_events and status != "COMPUTED":
        return {"vsa_z_metric": metric, "vsa_events": events, "vsa_diagnostics": diagnostic}

    clv_i = clvs[i]
    rvol_i = rvols[i]
    atr_i = atrs[i]
    if clv_i is None or rvol_i is None or atr_i is None or atr_i <= eps:
        return {"vsa_z_metric": metric, "vsa_events": events, "vsa_diagnostics": diagnostic}
    span = bar.high - bar.low
    range_atr = span / atr_i if span > 0 else None
    upper_shadow = (bar.high - max(bar.open, bar.close)) / span if span > 0 else None
    lower_shadow = (min(bar.open, bar.close) - bar.low) / span if span > 0 else None
    common = {
        "date": bar.trade_date.isoformat(),
        "rvol": rvol_i,
        "clv": clv_i,
        "range_atr": range_atr,
        "upper_shadow_ratio": upper_shadow,
        "lower_shadow_ratio": lower_shadow,
        "vsa_z": vsa_z,
    }
    if vsa_c.require_computed_vsa_for_events and status != "COMPUTED":
        pass
    else:
        # 1) Effort without result / supply warning
        if (
            rvol_i >= vsa_c.supply_rvol_min
            and clv_i < vsa_c.supply_clv_max
            and (
                vsa_z <= vsa_c.supply_low_result_z_max
                or (upper_shadow is not None and upper_shadow >= vsa_c.supply_upper_shadow_min)
            )
        ):
            events.append(
                {
                    "event_code": "EFFORT_NO_RESULT_SUPPLY_WARN",
                    "event_cn": EVENT_CN["EFFORT_NO_RESULT_SUPPLY_WARN"],
                    "category": "VSA",
                    "factors": {
                        **common,
                        "supply_rvol_min": vsa_c.supply_rvol_min,
                        "supply_clv_max": vsa_c.supply_clv_max,
                        "supply_low_result_z_max": vsa_c.supply_low_result_z_max,
                        "supply_upper_shadow_min": vsa_c.supply_upper_shadow_min,
                    },
                }
            )
        # 2) Low-position absorption watch
        low_zone = False
        if prior_high is not None and prior_high > eps:
            drawdown = bar.close / prior_high - 1.0
            low_zone = drawdown <= -vsa_c.absorption_low_zone_drawdown_min
        if not low_zone and prior_low is not None and prior_low > eps:
            low_zone = bar.close <= prior_low * (1.0 + vsa_c.absorption_near_low_tolerance)
        if rvol_i >= vsa_c.absorption_rvol_min and clv_i > vsa_c.absorption_clv_min and low_zone:
            events.append(
                {
                    "event_code": "EFFORT_ABSORPTION_DEMAND_WATCH",
                    "event_cn": EVENT_CN["EFFORT_ABSORPTION_DEMAND_WATCH"],
                    "category": "VSA",
                    "factors": {
                        **common,
                        "prior_high": prior_high,
                        "prior_low": prior_low,
                        "low_zone": low_zone,
                        "absorption_rvol_min": vsa_c.absorption_rvol_min,
                        "absorption_clv_min": vsa_c.absorption_clv_min,
                    },
                }
            )
        # 3) No supply test
        if (
            range_atr is not None
            and rvol_i < vsa_c.no_supply_rvol_max
            and range_atr < vsa_c.no_supply_range_atr_max
            and clv_i >= vsa_c.no_supply_clv_min
        ):
            events.append(
                {
                    "event_code": "NO_SUPPLY_TEST",
                    "event_cn": EVENT_CN["NO_SUPPLY_TEST"],
                    "category": "VSA",
                    "factors": {
                        **common,
                        "no_supply_rvol_max": vsa_c.no_supply_rvol_max,
                        "no_supply_range_atr_max": vsa_c.no_supply_range_atr_max,
                        "no_supply_clv_min": vsa_c.no_supply_clv_min,
                    },
                }
            )
    return {"vsa_z_metric": metric, "vsa_events": events, "vsa_diagnostics": diagnostic}


# ---------------------------------------------------------------------------
# Hypotheses
# ---------------------------------------------------------------------------
def _metric_value_text(metric: dict[str, Any], decimals: int = 4) -> str:
    value = metric.get("value")
    if value is None:
        return f"{metric.get('status') or 'UNKNOWN'}"
    return f"{value:.{decimals}f}"


def _latest_evidence(latest: dict[str, Any], config: WyckoffConfig) -> dict[str, Any]:
    pressure = latest.get("pressure", {})
    events = latest.get("event_codes", [])
    sr = config.state_rules
    p20 = pressure.get("clv_net_pressure_20", {})
    ud20 = pressure.get("up_down_vol_ratio_20", {})
    eff20 = pressure.get("up_vs_down_efficiency_20", {})
    demand_facts: list[str] = []
    supply_facts: list[str] = []
    unknown_facts: list[str] = []
    if p20.get("value") is not None and p20["value"] >= sr.demand_pressure_min:
        demand_facts.append(f"20日收盘位置净压力 {p20['value']:.4f} ≥ {sr.demand_pressure_min:.2f}")
    if ud20.get("value") is not None and ud20["value"] >= sr.demand_updown_min:
        demand_facts.append(f"20日上涨/下跌量比 {ud20['value']:.4f} ≥ {sr.demand_updown_min:.2f}")
    if eff20.get("value") is not None and eff20["value"] >= sr.demand_efficiency_min:
        demand_facts.append(f"20日涨跌效率比 {eff20['value']:.4f} ≥ {sr.demand_efficiency_min:.2f}")
    if p20.get("value") is not None and p20["value"] <= sr.supply_pressure_max:
        supply_facts.append(f"20日收盘位置净压力 {p20['value']:.4f} ≤ {sr.supply_pressure_max:.2f}")
    if ud20.get("value") is not None and ud20["value"] <= sr.supply_updown_max:
        supply_facts.append(f"20日上涨/下跌量比 {ud20['value']:.4f} ≤ {sr.supply_updown_max:.2f}")
    if eff20.get("value") is not None and eff20["value"] <= sr.supply_efficiency_max:
        supply_facts.append(f"20日涨跌效率比 {eff20['value']:.4f} ≤ {sr.supply_efficiency_max:.2f}")
    for code in events:
        cn = EVENT_CN.get(code, code)
        if code in sr.demand_events:
            demand_facts.append(f"出现事件：{cn}")
        if code in sr.distribution_events:
            supply_facts.append(f"出现事件：{cn}")
    for key in (
        "clv",
        "rvol_20",
        "up_down_vol_ratio_10",
        "up_down_vol_ratio_20",
        "clv_net_pressure_10",
        "clv_net_pressure_20",
        "up_vs_down_efficiency_20",
    ):
        if key in pressure:
            m = pressure[key]
        else:
            m = latest.get("base", {}).get(key, {})
        if m.get("status") != "COMPUTED":
            unknown_facts.append(
                f"{_METRIC_CN.get(key, key)}为{VSA_STATUS_CN.get(m.get('status'), m.get('status'))}"
            )
    vsa = latest.get("vsa", {})
    if vsa.get("status") != "COMPUTED":
        unknown_facts.append(
            f"量价异常回归为{VSA_STATUS_CN.get(vsa.get('status'), vsa.get('status'))}"
        )
    if latest.get("wave_state") is None:
        unknown_facts.append("威斯波浪尚未初始化")
    return {
        "demand_facts": demand_facts,
        "supply_facts": supply_facts,
        "unknown_facts": unknown_facts,
        "events": list(events),
        "state": latest.get("state"),
    }


def _make_hypothesis(
    *,
    hypothesis_id: str,
    label: str,
    statement: str,
    config: WyckoffConfig,
    support: Sequence[str],
    counter: Sequence[str],
    unknown: Sequence[str],
    discriminating: Sequence[str],
    falsifiers: Sequence[str],
) -> dict[str, Any]:
    assert_no_unsourced_actor_claims(statement)
    assert_no_unsourced_actor_claims(label)
    return {
        "hypothesis_id": hypothesis_id,
        "label": label,
        "statement": statement,
        "coexistence_relation": config.hypotheses.default_coexistence_relation,
        "support_candidates": list(support),
        "counter_candidates": list(counter),
        "unknown_candidates": list(unknown),
        "discriminating_evidence": list(discriminating),
        "falsifiers": list(falsifiers),
        "review_dates": [],
        "review_dates_status": "NOT_YET_OBSERVED",
        "review_horizons_trading_days": list(config.hypotheses.review_horizons_trading_days),
        "actor_identity_status": "UNIDENTIFIED",
        "actor_identity_evidence_refs": [],
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
        "broker_connected": False,
    }


def build_hypotheses(latest: dict[str, Any], config: WyckoffConfig) -> list[dict[str, Any]]:
    """Build at least two coexisting hypotheses for the latest state."""
    ev = _latest_evidence(latest, config)
    state = ev["state"]
    demand = ev["demand_facts"]
    supply = ev["supply_facts"]
    unknown = ev["unknown_facts"]
    distortion = latest.get("distortion_flag", "CLEAN")

    def _nonempty(items: Sequence[str], fallback: str) -> list[str]:
        return list(items) if items else [fallback]

    hypotheses: list[dict[str, Any]] = []
    if state in {"DEMAND_DOMINANT", "ABSORPTION_WATCH"}:
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-DEMAND-CONTINUATION",
                label="持续需求／吸收延续",
                statement="当前量价组合可由持续需求或低位吸收延续解释；需要后续缩量回踩承接与量能结构确认。",
                config=config,
                support=_nonempty(demand, "需求侧指标未形成强确认，仅保留观察"),
                counter=supply,
                unknown=unknown,
                discriminating=[
                    "后续回踩是否缩量并守住突破支撑",
                    "上涨波量能是否继续高于前一上涨波",
                    "是否出现新的上冲回落或放量滞涨",
                ],
                falsifiers=[
                    "价格跌回突破支撑下方且放量",
                    "出现上冲回落且20日收盘位置净压力转负",
                ],
            )
        )
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-ATTENTION-PULSE",
                label="短线注意力脉冲／放量后衰减",
                statement="当前放量或高收盘位置也可能只是短线注意力脉冲；需要观察热度衰退后的成交与价格路径。",
                config=config,
                support=_nonempty(
                    [f for f in demand if "量比" in f or "效率" in f],
                    "短线量价强度尚未形成可持续需求证据",
                ),
                counter=demand + supply,
                unknown=unknown,
                discriminating=[
                    "5/10/20日成交额与相对量是否快速回落",
                    "回踩低点是否逐级抬高",
                    "是否出现独立披露或持续扩散",
                ],
                falsifiers=[
                    "热度衰退后价格结构继续改善",
                    "成交萎缩后仍持续创出新高",
                ],
            )
        )
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-SUPPLY-REBALANCE",
                label="供给压制／供需再平衡",
                statement="当前形态也可能反映潜在供给释放或供需再平衡；需要核对供给事件与后续量价确认。",
                config=config,
                support=_nonempty(supply, "尚未观察到明确的供给警示事件"),
                counter=demand,
                unknown=unknown,
                discriminating=[
                    "是否出现上冲回落或放量滞涨",
                    "下跌波累计量是否放大",
                    "公开供给事件与成交量结构是否一致",
                ],
                falsifiers=[
                    "需求指标持续改善且无供给警示",
                    "价格站稳支撑并放量突破前高",
                ],
            )
        )
    elif state in {"SUPPLY_PRESSURE", "DISTRIBUTION_WARN"}:
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-SUPPLY-PRESSURE",
                label="供给压制／派发风险",
                statement="当前量价组合可由供给压制或派发风险解释；需要观察反弹是否缩量受阻与下跌波量能。",
                config=config,
                support=_nonempty(supply, "供给侧指标尚未形成强确认，仅保留观察"),
                counter=demand,
                unknown=unknown,
                discriminating=[
                    "反弹是否在前期阻力附近缩量受阻",
                    "下跌波累计量是否较前一浪放大",
                    "是否出现新的上冲回落或放量滞涨",
                ],
                falsifiers=[
                    "价格放量站回阻力上方且净压力转正",
                    "出现弹簧效应或缩量无供给测试",
                ],
            )
        )
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-ABSORPTION-RECOVERY",
                label="低位吸收／超跌修复",
                statement="当前回落也可能是低位吸收或超跌修复过程；需要后续缩量回踩与再次上行成交确认。",
                config=config,
                support=_nonempty(demand, "需求侧尚未出现明确吸收或弹簧信号"),
                counter=supply,
                unknown=unknown,
                discriminating=[
                    "是否出现放量下影吸收或弹簧效应",
                    "再次上行成交是否温和放大",
                    "价格低点是否守住",
                ],
                falsifiers=[
                    "放量跌破前低且下跌波量能放大",
                    "上冲回落持续且净压力维持负值",
                ],
            )
        )
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-DATA-DISTORTION",
                label="数据失真／流动性缺口",
                statement="当前信号也可能受一字板锁死或流动性缺口影响；需要剔除失真日后重新核对。",
                config=config,
                support=[f"最新失真标记：{DISTORTION_CN.get(distortion, distortion)}"]
                + (["存在历史不足项"] if unknown else []),
                counter=demand + supply,
                unknown=unknown,
                discriminating=[
                    "剔除一字板锁死日后信号是否仍成立",
                    "成交额与换手是否恢复正常",
                    "复权序列与原始序列是否一致",
                ],
                falsifiers=[
                    "剔除失真日后仍出现同方向强信号",
                    "数据质量恢复且指标方向一致",
                ],
            )
        )
    elif state == "EQUILIBRIUM":
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-RANGE-ACCUMULATION",
                label="区间蓄势／向上准备",
                statement="当前供需均衡可能对应区间蓄势向上；需要放量突破阻力或缩量回踩支撑确认。",
                config=config,
                support=_nonempty(demand, "区间内尚未出现明确需求突破"),
                counter=supply,
                unknown=unknown,
                discriminating=[
                    "是否放量站上20日阻力",
                    "区间压缩持续日数是否继续增加",
                    "回踩是否缩量且不破支撑",
                ],
                falsifiers=[
                    "放量跌破20日支撑",
                    "区间内出现上冲回落且净压力转负",
                ],
            )
        )
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-RANGE-DISTRIBUTION",
                label="区间派发／向下准备",
                statement="当前供需均衡也可能是区间派发向下；需要观察上冲回落与下跌波量能。",
                config=config,
                support=_nonempty(supply, "区间内尚未出现明确供给警示"),
                counter=demand,
                unknown=unknown,
                discriminating=[
                    "是否在20日阻力附近出现上冲回落",
                    "下跌日成交量是否放大",
                    "20日收盘位置净压力是否转负",
                ],
                falsifiers=[
                    "放量站上20日阻力且净压力转正",
                    "出现缩量无供给测试并持续走高",
                ],
            )
        )
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-EQUILIBRIUM-NOISE",
                label="无方向噪音／等待确认",
                statement="当前指标可能仍属区间噪音；在出现明确突破或供给事件前保持中性观察。",
                config=config,
                support=["需求与供给评分均未形成强确认"],
                counter=demand + supply,
                unknown=unknown,
                discriminating=[
                    "是否出现放量突破或跌破",
                    "区间压缩是否持续",
                    "是否出现新的供应或需求事件",
                ],
                falsifiers=[
                    "出现放量单边突破并伴随净压力同向变化",
                    "区间压缩被有效突破",
                ],
            )
        )
    else:
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-INSUFFICIENT-HISTORY",
                label="数据不足／暂不判断",
                statement="当前数据不足或最新交易日失真，无法形成可靠的供需结论；需要补充历史或剔除失真日。",
                config=config,
                support=_nonempty(
                    unknown
                    + (
                        [f"最新失真标记：{DISTORTION_CN.get(distortion, distortion)}"]
                        if distortion != "CLEAN"
                        else []
                    ),
                    "数据不足",
                ),
                counter=demand + supply,
                unknown=unknown,
                discriminating=[
                    "等待至少20个交易日的滚动窗口完成",
                    "剔除一字板锁死后重新计算",
                    "核对复权序列完整性",
                ],
                falsifiers=[
                    "数据窗口完整且关键指标均为已计算",
                    "失真日剔除后仍无法形成方向性结论",
                ],
            )
        )
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id="WYCK-CAUTIOUS-EQUILIBRIUM",
                label="暂按区间均衡处理",
                statement="在数据不足期间，暂按区间均衡处理，不根据不完整指标放大解释。",
                config=config,
                support=["已有指标未形成稳定的方向性优势"],
                counter=demand + supply,
                unknown=unknown,
                discriminating=[
                    "后续是否出现有效突破或跌破",
                    "关键指标是否逐步变为已计算",
                ],
                falsifiers=[
                    "有效窗口完成后出现明确需求或供给状态",
                ],
            )
        )
    # Ensure minimum count
    while len(hypotheses) < config.hypotheses.min_hypotheses:
        hypotheses.append(
            _make_hypothesis(
                hypothesis_id=f"WYCK-ADDITIONAL-{len(hypotheses) + 1}",
                label="补充竞争解释",
                statement="补充保留的竞争解释；需要更多证据区分。",
                config=config,
                support=["现有证据不足以排除其他解释"],
                counter=[],
                unknown=unknown,
                discriminating=["后续量价与供给事件"],
                falsifiers=["出现方向一致的强信号"],
            )
        )
    for h in hypotheses:
        assert_no_unsourced_actor_claims(json.dumps(h, ensure_ascii=False))
    return hypotheses


# ---------------------------------------------------------------------------
# Main analyzer
# ---------------------------------------------------------------------------
def analyze(
    bars: Sequence[WyckoffBar],
    config: WyckoffConfig,
    *,
    as_of: date | None = None,
    symbol: str | None = None,
    name: str | None = None,
    asset_kind: str = "UNKNOWN",
    config_ref: str | None = None,
    series_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the full strictly causal Wyckoff supply analysis.

    ``as_of`` truncates the input before any computation.  When it is None the
    full input is used.  All bars must carry an HFQ price basis.
    """
    if not bars:
        raise ValueError("at least one bar is required")
    used_bars = [b for b in bars if as_of is None or b.trade_date <= as_of]
    if not used_bars:
        raise ValueError("no bars at or before as_of")
    dates = [b.trade_date for b in used_bars]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        raise ValueError("bars must be sorted by unique trade_date")
    for b in used_bars:
        if b.price_basis not in _HFQ_BASES:
            raise ValueError("HFQ price basis is required")

    n = len(used_bars)
    eps = config.numeric_epsilon
    c = config.windows
    p_cfg = config.pressure
    w_cfg = config.weis_wave
    r_cfg = config.range
    sr = config.state_rules

    # Pre-compute causal arrays (each position depends only on bars <= i).
    clvs = [clv(b) for b in used_bars]
    atrs = _compute_atr(used_bars, c.atr_window)
    rvols = _compute_rvol(used_bars, c.rvol_window, eps)

    # Wave state
    wave_direction: str | None = None
    wave_start_index: int | None = None
    wave_extreme_close: float | None = None
    wave_extreme_index: int | None = None
    frozen_waves: list[dict[str, Any]] = []
    last_wave_by_direction: dict[str, dict[str, Any]] = {}
    wave_id_counter = 0

    # Structure state
    last_sos: dict[str, Any] | None = None
    lps_emitted_for_sos_index: int | None = None
    compression_streak = 0

    daily: list[dict[str, Any]] = []
    all_signals: list[dict[str, Any]] = []

    def _make_wave_record(
        direction: str, start_index: int, end_index: int, confirmed_at: date
    ) -> dict[str, Any]:
        nonlocal wave_id_counter
        wave_id_counter += 1
        start_close = used_bars[start_index].close
        end_close = used_bars[end_index].close
        wave_ret = end_close / start_close - 1.0
        wave_vol = sum(used_bars[k].volume for k in range(start_index, end_index + 1))
        base_window = w_cfg.effort_efficiency_baseline_window
        if start_index >= base_window:
            baseline_vol = _mean(
                [used_bars[k].volume for k in range(start_index - base_window, start_index)]
            )
            baseline_basis = "PRIOR_WINDOW_BEFORE_START"
        else:
            baseline_vol = _mean([used_bars[k].volume for k in range(start_index, end_index + 1)])
            baseline_basis = "WAVE_MEAN_FALLBACK_NO_PRIOR_WINDOW"
        effort = None
        if baseline_vol is not None and baseline_vol > eps and wave_vol > eps:
            effort = abs(wave_ret) / (wave_vol / baseline_vol)
        return {
            "wave_id": f"W{wave_id_counter}",
            "direction": direction,
            "direction_cn": WAVE_DIR_CN[direction],
            "start_date": used_bars[start_index].trade_date.isoformat(),
            "end_date": used_bars[end_index].trade_date.isoformat(),
            "start_index": start_index,
            "end_index": end_index,
            "bars": end_index - start_index + 1,
            "start_close": start_close,
            "end_close": end_close,
            "wave_ret": wave_ret,
            "wave_vol": wave_vol,
            "effort_efficiency": effort,
            "baseline_vol": baseline_vol,
            "baseline_basis": baseline_basis,
            "confirmed_at": confirmed_at.isoformat(),
            "confirmed_at_index": None,
            "frozen": True,
        }

    for i in range(n):
        bar = used_bars[i]
        prior_window = c.prior_box_window
        atr_i: float | None = atrs[i]
        prior_high: float | None = None
        prior_low: float | None = None
        if i >= prior_window:
            prior_bars = used_bars[i - prior_window : i]
            prior_high = max(b.high for b in prior_bars)
            prior_low = min(b.low for b in prior_bars)

        box_width_pct: float | None = None
        box_width_atr: float | None = None
        if prior_high is not None and prior_low is not None and prior_low > eps:
            box_width_pct = (prior_high - prior_low) / prior_low
            if atr_i is not None and atr_i > eps:
                box_width_atr = (prior_high - prior_low) / atr_i
        compressed = box_width_pct is not None and box_width_pct <= r_cfg.cause_max_box_width_pct
        if compressed:
            compression_streak += 1
        else:
            compression_streak = 0
        if i < r_cfg.cause_min_history_bars or box_width_pct is None:
            cause_label = "CAUSE_INSUFFICIENT"
        elif compression_streak < r_cfg.cause_building_min_days:
            cause_label = "CAUSE_NONE"
        elif compression_streak < r_cfg.cause_moderate_min_days:
            cause_label = "CAUSE_BUILDING"
        elif compression_streak < r_cfg.cause_strong_min_days:
            cause_label = "CAUSE_MODERATE"
        else:
            cause_label = "CAUSE_STRONG"

        base: dict[str, Any] = {
            "clv": {
                "value": clvs[i],
                "status": "COMPUTED" if clvs[i] is not None else "UNDEFINED",
                "reason": None if clvs[i] is not None else "H_EQ_L",
            },
            "rvol_20": {
                "value": rvols[i],
                "status": "COMPUTED" if rvols[i] is not None else "INSUFFICIENT_HISTORY",
            },
            "atr_20": {
                "value": atr_i,
                "status": "COMPUTED" if atr_i is not None else "INSUFFICIENT_HISTORY",
            },
            "range_atr_20": {
                "value": None if atr_i is None or atr_i <= eps else (bar.high - bar.low) / atr_i,
                "status": "COMPUTED"
                if atr_i is not None and atr_i > eps
                else "INSUFFICIENT_HISTORY",
            },
            "upper_shadow_ratio": {
                "value": None
                if abs(bar.high - bar.low) <= _HL_EPS
                else (bar.high - max(bar.open, bar.close)) / (bar.high - bar.low),
                "status": "COMPUTED" if abs(bar.high - bar.low) > _HL_EPS else "UNDEFINED",
            },
            "lower_shadow_ratio": {
                "value": None
                if abs(bar.high - bar.low) <= _HL_EPS
                else (min(bar.open, bar.close) - bar.low) / (bar.high - bar.low),
                "status": "COMPUTED" if abs(bar.high - bar.low) > _HL_EPS else "UNDEFINED",
            },
        }

        up_down: dict[str, Any] = {}
        clv_pressure: dict[str, Any] = {}
        for w in c.flow_windows:
            up_down[f"up_down_vol_ratio_{w}"] = _up_down_vol_ratio(
                used_bars, i, w, p_cfg.min_direction_days, eps
            )
            clv_pressure[f"clv_net_pressure_{w}"] = _clv_net_pressure(
                clvs, rvols, i, w, c.rvol_window, eps
            )
        efficiency = _up_down_efficiency(
            used_bars,
            rvols,
            i,
            c.efficiency_window,
            c.rvol_window,
            p_cfg.min_direction_days,
            eps,
        )
        pressure: dict[str, Any] = {}
        pressure.update(up_down)
        pressure.update(clv_pressure)
        pressure["up_vs_down_efficiency_20"] = efficiency

        # VSA
        vsa_result = _vsa_day(used_bars, clvs, rvols, atrs, i, prior_high, prior_low, config)
        vsa_events = vsa_result["vsa_events"]

        # Structure events
        structure_events: list[dict[str, Any]] = []
        if not bar.is_limit_lock and prior_high is not None and prior_low is not None:
            clv_i = clvs[i]
            rvol_i = rvols[i]
            range_atr = base["range_atr_20"]["value"]
            if clv_i is not None:
                if bar.low < prior_low and bar.close > prior_low and clv_i >= r_cfg.spring_clv_min:
                    structure_events.append(
                        {
                            "event_code": "SPRING_CANDIDATE",
                            "event_cn": EVENT_CN["SPRING_CANDIDATE"],
                            "category": "STRUCTURE",
                            "factors": {
                                "prior_low": prior_low,
                                "low": bar.low,
                                "close": bar.close,
                                "clv": clv_i,
                                "spring_clv_min": r_cfg.spring_clv_min,
                            },
                        }
                    )
                if bar.high > prior_high and bar.close < prior_high and clv_i <= r_cfg.utad_clv_max:
                    structure_events.append(
                        {
                            "event_code": "UTAD_CANDIDATE",
                            "event_cn": EVENT_CN["UTAD_CANDIDATE"],
                            "category": "STRUCTURE",
                            "factors": {
                                "prior_high": prior_high,
                                "high": bar.high,
                                "close": bar.close,
                                "clv": clv_i,
                                "utad_clv_max": r_cfg.utad_clv_max,
                            },
                        }
                    )
                if (
                    bar.close > prior_high * (1.0 + r_cfg.sos_break_margin_pct)
                    and clv_i >= r_cfg.sos_clv_min
                    and rvol_i is not None
                    and rvol_i >= r_cfg.sos_rvol_min
                    and range_atr is not None
                    and range_atr >= r_cfg.sos_min_range_atr
                ):
                    structure_events.append(
                        {
                            "event_code": "SOS_BREAKOUT",
                            "event_cn": EVENT_CN["SOS_BREAKOUT"],
                            "category": "STRUCTURE",
                            "factors": {
                                "prior_high": prior_high,
                                "close": bar.close,
                                "clv": clv_i,
                                "rvol": rvol_i,
                                "range_atr": range_atr,
                                "sos_rvol_min": r_cfg.sos_rvol_min,
                                "sos_clv_min": r_cfg.sos_clv_min,
                                "sos_min_range_atr": r_cfg.sos_min_range_atr,
                            },
                        }
                    )
                    last_sos = {
                        "index": i,
                        "date": bar.trade_date.isoformat(),
                        "level": prior_high,
                    }
                    lps_emitted_for_sos_index = None
            if last_sos is not None and i > last_sos["index"]:
                if i - last_sos["index"] <= r_cfg.lps_window_days:
                    support = last_sos["level"]
                    if r_cfg.lps_require_close_above_support and bar.close < support:
                        last_sos = None
                        lps_emitted_for_sos_index = None
                    elif (
                        last_sos is not None
                        and lps_emitted_for_sos_index != last_sos["index"]
                        and bar.low <= support * (1.0 + r_cfg.lps_touch_tolerance)
                        and rvol_i is not None
                        and rvol_i <= r_cfg.lps_max_rvol
                        and (not r_cfg.lps_require_close_above_support or bar.close >= support)
                    ):
                        structure_events.append(
                            {
                                "event_code": "LPS_PULLBACK_WATCH",
                                "event_cn": EVENT_CN["LPS_PULLBACK_WATCH"],
                                "category": "STRUCTURE",
                                "factors": {
                                    "sos_date": last_sos["date"],
                                    "support": support,
                                    "low": bar.low,
                                    "close": bar.close,
                                    "rvol": rvol_i,
                                    "lps_touch_tolerance": r_cfg.lps_touch_tolerance,
                                    "lps_max_rvol": r_cfg.lps_max_rvol,
                                },
                            }
                        )
                        lps_emitted_for_sos_index = last_sos["index"]
                else:
                    last_sos = None
                    lps_emitted_for_sos_index = None

        # Weis Wave update (strictly causal)
        waves_confirmed_today: list[dict[str, Any]] = []
        wave_signals_today: list[dict[str, Any]] = []
        if i == 1 and wave_direction is None:
            wave_direction = "UP" if used_bars[1].close >= used_bars[0].close else "DOWN"
            wave_start_index = 0
            if wave_direction == "UP":
                if used_bars[1].close >= used_bars[0].close:
                    wave_extreme_close = used_bars[1].close
                    wave_extreme_index = 1
                else:  # pragma: no cover
                    wave_extreme_close = used_bars[0].close
                    wave_extreme_index = 0
            else:
                if used_bars[1].close < used_bars[0].close:
                    wave_extreme_close = used_bars[1].close
                    wave_extreme_index = 1
                else:  # pragma: no cover
                    wave_extreme_close = used_bars[0].close
                    wave_extreme_index = 0
        elif (
            i >= 1
            and wave_direction is not None
            and wave_start_index is not None
            and wave_extreme_close is not None
            and wave_extreme_index is not None
        ):
            # update extreme with current close
            if wave_direction == "UP" and bar.close > wave_extreme_close:
                wave_extreme_close = bar.close
                wave_extreme_index = i
            elif wave_direction == "DOWN" and bar.close < wave_extreme_close:
                wave_extreme_close = bar.close
                wave_extreme_index = i
            can_trigger = (
                atr_i is not None
                and atr_i > eps
                and wave_extreme_index < i
                and not bar.is_limit_lock
            )
            # one-word limit-lock bars do not trigger a wave reversal by policy
            if bar.is_limit_lock:
                can_trigger = False
            if can_trigger:
                adverse = (
                    wave_extreme_close - bar.close
                    if wave_direction == "UP"
                    else bar.close - wave_extreme_close
                )
                if atr_i is not None and adverse >= w_cfg.reversal_k_atr * atr_i and adverse > 0:
                    frozen = _make_wave_record(
                        wave_direction,
                        wave_start_index,
                        wave_extreme_index,
                        bar.trade_date,
                    )
                    frozen["confirmed_at_index"] = i
                    # check divergence against previous same-direction wave
                    prev_same = last_wave_by_direction.get(wave_direction)
                    signal_code: str | None = None
                    signal_detail: dict[str, Any] | None = None
                    if prev_same is not None and frozen["bars"] >= w_cfg.min_wave_bars:
                        if wave_direction == "UP":
                            new_high = frozen["end_close"] > prev_same["end_close"] * (
                                1.0 + w_cfg.demand_exhaustion_new_high_tolerance
                            )
                            vol_contract = (
                                frozen["wave_vol"]
                                <= prev_same["wave_vol"] * w_cfg.volume_contraction_ratio
                            )
                            if new_high and vol_contract:
                                signal_code = "WAVE_DEMAND_EXHAUSTION"
                                signal_detail = {
                                    "new_high": new_high,
                                    "volume_contraction": vol_contract,
                                    "previous_wave_vol": prev_same["wave_vol"],
                                    "current_wave_vol": frozen["wave_vol"],
                                    "volume_ratio": frozen["wave_vol"] / prev_same["wave_vol"]
                                    if prev_same["wave_vol"] > eps
                                    else None,
                                    "previous_extreme": prev_same["end_close"],
                                    "current_extreme": frozen["end_close"],
                                }
                        else:
                            near_prev_low = (
                                abs(frozen["end_close"] / prev_same["end_close"] - 1.0)
                                <= w_cfg.supply_exhaustion_low_proximity
                            )
                            vol_contract = (
                                frozen["wave_vol"]
                                <= prev_same["wave_vol"] * w_cfg.volume_contraction_ratio
                            )
                            if near_prev_low and vol_contract:
                                signal_code = "WAVE_SUPPLY_EXHAUSTION"
                                signal_detail = {
                                    "near_previous_low": near_prev_low,
                                    "volume_contraction": vol_contract,
                                    "previous_wave_vol": prev_same["wave_vol"],
                                    "current_wave_vol": frozen["wave_vol"],
                                    "volume_ratio": frozen["wave_vol"] / prev_same["wave_vol"]
                                    if prev_same["wave_vol"] > eps
                                    else None,
                                    "previous_extreme": prev_same["end_close"],
                                    "current_extreme": frozen["end_close"],
                                }
                    if signal_code is not None:
                        frozen["signal"] = signal_code
                        frozen["signal_cn"] = EVENT_CN[signal_code]
                        sig = {
                            "event_code": signal_code,
                            "event_cn": EVENT_CN[signal_code],
                            "category": "WEIS_WAVE",
                            "date": bar.trade_date.isoformat(),
                            "confirmed_at": bar.trade_date.isoformat(),
                            "wave_id": frozen["wave_id"],
                            "direction": frozen["direction"],
                            "factors": signal_detail or {},
                        }
                        wave_signals_today.append(sig)
                    else:
                        frozen["signal"] = None
                        frozen["signal_cn"] = None
                    frozen_waves.append(frozen)
                    waves_confirmed_today.append(frozen)
                    last_wave_by_direction[wave_direction] = frozen
                    # start new wave at extreme_index + 1
                    new_direction = "DOWN" if wave_direction == "UP" else "UP"
                    new_start = wave_extreme_index + 1
                    new_extreme = None
                    new_extreme_index = None
                    for j in range(new_start, i + 1):
                        cj = used_bars[j].close
                        if new_direction == "UP":
                            if new_extreme is None or cj > new_extreme:
                                new_extreme = cj
                                new_extreme_index = j
                        else:
                            if new_extreme is None or cj < new_extreme:
                                new_extreme = cj
                                new_extreme_index = j
                    wave_direction = new_direction
                    wave_start_index = new_start
                    wave_extreme_close = new_extreme
                    wave_extreme_index = new_extreme_index

        # Current wave snapshot
        current_wave: dict[str, Any] | None = None
        if (
            wave_direction is not None
            and wave_start_index is not None
            and wave_extreme_close is not None
            and wave_extreme_index is not None
        ):
            current_wave = {
                "direction": wave_direction,
                "direction_cn": WAVE_DIR_CN[wave_direction],
                "start_date": used_bars[wave_start_index].trade_date.isoformat(),
                "start_index": wave_start_index,
                "extreme_close": wave_extreme_close,
                "extreme_date": used_bars[wave_extreme_index].trade_date.isoformat(),
                "extreme_index": wave_extreme_index,
                "bars_so_far": i - wave_start_index + 1,
                "wave_vol_so_far": sum(used_bars[k].volume for k in range(wave_start_index, i + 1)),
                "wave_ret_so_far": wave_extreme_close / used_bars[wave_start_index].close - 1.0,
                "frozen": False,
                "confirmed_at": None,
            }

        # Combine events
        all_day_events: list[dict[str, Any]] = []
        for ev in structure_events + vsa_events + wave_signals_today:
            ev = dict(ev)
            ev.setdefault("date", bar.trade_date.isoformat())
            ev["status"] = "PROPOSED"
            ev["authority"] = False
            ev["investment_value"] = "UNKNOWN"
            ev["param_status"] = "V1_CANDIDATE_UNCALIBRATED"
            ev["live_execution_blocked"] = True
            ev["broker_connected"] = False
            all_day_events.append(ev)
        event_codes = [e["event_code"] for e in all_day_events]

        # State classification
        state = "UNKNOWN"
        state_reason = ""
        if bar.is_limit_lock:
            state = "UNKNOWN"
            state_reason = "DISTORTED_BY_LIMIT_LOCK"
        elif i + 1 < sr.state_min_bars:
            state = "UNKNOWN"
            state_reason = "INSUFFICIENT_HISTORY"
        else:
            p20 = clv_pressure.get("clv_net_pressure_20", {})
            ud20 = up_down.get("up_down_vol_ratio_20", {})
            e20 = efficiency
            p20_val = p20.get("value")
            ud20_val = ud20.get("value")
            e20_val = e20.get("value")
            if p20_val is None or ud20_val is None or e20_val is None:
                state = "UNKNOWN"
                state_reason = "INSUFFICIENT_HISTORY"
            else:
                demand_score = (
                    int(p20_val >= sr.demand_pressure_min)
                    + int(ud20_val >= sr.demand_updown_min)
                    + int(e20_val >= sr.demand_efficiency_min)
                )
                supply_score = (
                    int(p20_val <= sr.supply_pressure_max)
                    + int(ud20_val <= sr.supply_updown_max)
                    + int(e20_val <= sr.supply_efficiency_max)
                )
                has_dist = any(code in sr.distribution_events for code in event_codes)
                has_strong_demand = any(code in sr.strong_demand_events for code in event_codes)
                has_absorption = any(code in sr.absorption_events for code in event_codes)
                dist_condition = has_dist and (
                    p20_val <= sr.distribution_pressure_max
                    or ud20_val <= sr.distribution_updown_max
                )
                if dist_condition:
                    state = "DISTRIBUTION_WARN"
                    state_reason = f"distribution_event + p20={p20_val:.3f}, ud20={ud20_val:.3f}"
                elif (
                    demand_score >= sr.conflict_score_min and supply_score >= sr.conflict_score_min
                ):
                    state = "EQUILIBRIUM"
                    state_reason = "demand_supply_conflict"
                elif has_strong_demand and (
                    p20_val >= sr.strong_demand_pressure_min
                    or demand_score >= sr.demand_score_dominant_min
                ):
                    state = "DEMAND_DOMINANT"
                    state_reason = (
                        f"strong_demand_event + p20={p20_val:.3f}, demand_score={demand_score}"
                    )
                elif demand_score >= sr.demand_score_dominant_min and supply_score == 0:
                    state = "DEMAND_DOMINANT"
                    state_reason = f"demand_score={demand_score}, supply_score=0"
                elif supply_score >= sr.supply_score_pressure_min or (
                    supply_score >= sr.supply_score_min_with_pressure
                    and p20_val <= sr.supply_pressure_max
                ):
                    state = "SUPPLY_PRESSURE"
                    state_reason = f"supply_score={supply_score}, p20={p20_val:.3f}"
                elif has_absorption or (
                    p20_val >= sr.absorption_pressure_min
                    and demand_score >= sr.absorption_demand_score_min
                ):
                    state = "ABSORPTION_WATCH"
                    state_reason = (
                        f"absorption_event={has_absorption}, p20={p20_val:.3f}, "
                        f"demand_score={demand_score}"
                    )
                else:
                    state = "EQUILIBRIUM"
                    state_reason = f"p20={p20_val:.3f}, ud20={ud20_val:.3f}, eff20={e20_val:.3f}"

        day_record: dict[str, Any] = {
            "as_of": bar.trade_date.isoformat(),
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume,
            "price_basis": bar.price_basis,
            "distortion_flag": bar.distortion_flag,
            "distorted_by_limit_lock": bar.is_limit_lock,
            "base": base,
            "pressure": pressure,
            "vsa": {
                "path": "ROLLING_OLS_LOG_RVOL_TO_RANGE_ATR",
                "window": c.vsa_window,
                "vsa_z": vsa_result["vsa_z_metric"],
                "status": vsa_result["vsa_z_metric"]["status"],
                "status_cn": VSA_STATUS_CN.get(vsa_result["vsa_z_metric"]["status"], "未知"),
                "events": vsa_events,
                "diagnostics": vsa_result["vsa_diagnostics"],
            },
            "structure": {
                "prior_high_20": prior_high,
                "prior_low_20": prior_low,
                "box_width_pct": box_width_pct,
                "box_width_atr": box_width_atr,
                "box_compressed": compressed,
                "compression_streak_days": compression_streak,
                "cause_score_label": cause_label,
                "cause_score_cn": CAUSE_CN[cause_label],
                "events": structure_events,
            },
            "wave_state": current_wave,
            "waves_confirmed_today": waves_confirmed_today,
            "wave_signals_today": wave_signals_today,
            "events": all_day_events,
            "event_codes": event_codes,
            "state": state,
            "state_cn": STATE_CN[state],
            "state_reason": state_reason,
        }
        daily.append(day_record)
        all_signals.extend(all_day_events)

    latest = daily[-1]
    hypotheses = build_hypotheses(latest, config)
    bases = sorted({b.price_basis for b in used_bars})
    result_basis = bases[0] if len(bases) == 1 else "MIXED_HFQ_BASES"
    result: dict[str, Any] = {
        "schema_id": "idea008.wyckoff-supply@0.1",
        "engine_version": ENGINE_VERSION,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
        "broker_connected": False,
        "symbol": symbol,
        "name": name,
        "asset_kind": asset_kind,
        "price_basis": result_basis,
        "price_basis_set": bases,
        "as_of": latest["as_of"],
        "first_date": daily[0]["as_of"],
        "bar_count": n,
        "config_ref": config_ref,
        "config": config.to_dict(),
        "series_metadata": dict(series_metadata or {}),
        "daily": daily,
        "latest": latest,
        "waves_frozen": frozen_waves,
        "current_wave": latest["wave_state"],
        "signals": all_signals,
        "state_distribution": _count_by(daily, "state"),
        "event_counts": _count_events(all_signals),
        "actor_identity_status": "UNIDENTIFIED",
        "actor_identity_evidence_refs": [],
        "actor_identity_reason": "NO_DISCLOSURE_EVIDENCE",
        "hypotheses": hypotheses,
        "quality": {
            "causal_prefix_safe": True,
            "hfq_only": True,
            "distorted_bars_count": sum(1 for d in daily if d["distorted_by_limit_lock"]),
            "vsa_insufficient_days": sum(
                1 for d in daily if d["vsa"]["status"] == "INSUFFICIENT_HISTORY"
            ),
            "empirical_validation": "NOTRUN",
            "calibration_status": "UNCALIBRATED",
        },
    }
    assert_no_unsourced_actor_claims(json.dumps(result, ensure_ascii=False))
    return cast(dict[str, Any], to_jsonable(result))


def _count_by(rows: Sequence[dict[str, Any]], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key))
        out[value] = out.get(value, 0) + 1
    return out


def _count_events(signals: Sequence[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for sig in signals:
        code = str(sig.get("event_code"))
        out[code] = out.get(code, 0) + 1
    return out
