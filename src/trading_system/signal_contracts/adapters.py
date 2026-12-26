"""Pure adapters translating core engine payloads into ``ModuleSignalVector``.

Each adapter is strictly deterministic, offline, PIT-safe, and non-invasive:
it reads existing engine output dictionaries without mutating them and emits a
standardized ADR-008 L2 five-tuple ``(gate, score, confidence, coverage, regime)``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from trading_system.signal_contracts.models import (
    MarketRegime,
    ModuleSignalVector,
    ParameterSpec,
    clamp,
    piecewise_linear_ramp,
)

# ---------------------------------------------------------------------------
# Reference constitutional & tunable parameter registry (ADR-008 L1)
# ---------------------------------------------------------------------------

CORE_PARAMETER_SPECS: tuple[ParameterSpec, ...] = (
    # Constitutional frozen bounds (NEVER mutable by any optimizer)
    ParameterSpec(
        name="discipline.max_single_position_weight",
        prior_value=0.20,
        mutable=False,
        unit="ratio",
        description_cn="单票仓位上限 20%（用户确认宪法级风控红线，永久锁死）",
    ),
    ParameterSpec(
        name="discipline.new_position_hard_stop_pct",
        prior_value=-0.10,
        mutable=False,
        unit="ratio",
        description_cn="新开仓硬止损 -10%（用户确认宪法级风控红线，永久锁死）",
    ),
    # Bounded tunable research knobs (require M3+ & 5 promotion gates before change)
    ParameterSpec(
        name="relative_strength.neutral_center_score",
        prior_value=50.0,
        mutable=True,
        min_bound=40.0,
        max_bound=60.0,
        unit="score_0_100",
        description_cn="相对强弱综合分中性中心值",
    ),
    ParameterSpec(
        name="relative_strength.bullish_saturation_score",
        prior_value=85.0,
        mutable=True,
        min_bound=70.0,
        max_bound=95.0,
        unit="score_0_100",
        description_cn="相对强弱综合分满格看多饱和值",
    ),
    ParameterSpec(
        name="diagnosis.chase_bias_warn_threshold",
        prior_value=0.15,
        mutable=True,
        min_bound=0.10,
        max_bound=0.22,
        unit="ratio",
        description_cn="MA20 乖离追高警戒阈值",
    ),
)

_WYCKOFF_POSITION_BASE_SCORE: dict[int, float] = {
    1: 0.50,  # 位置 1（短期向上）
    2: 0.85,  # 位置 2（中长期向上最佳候选）
    3: -0.50,  # 位置 3（短期向下回避）
    4: -0.85,  # 位置 4（中长期向下回避）
    5: 0.0,  # 位置 5（中立不交易）
}

_WYCKOFF_SIDE_ADJUST: dict[str, float] = {
    "LEFT_SIDE_NO_BOTTOM_FISHING": -0.15,
    "RIGHT_SIDE_TESTED": 0.10,
    "TREND_CONTINUATION": 0.10,
    "HIGH_DISTRIBUTION_WATCH": -0.15,
}

_MTF_DIVERGENCE_SCORE: dict[str, float] = {
    "ALL_ALIGNED_INTACT": 0.80,
    "TACTICAL_DAILY_INTACT": 0.55,
    "DAILY_BREAK_WEEKLY_MONTHLY_INTACT": 0.25,
    "DAILY_BREAK_WEEKLY_INTACT": 0.20,
    "DAILY_BREAK_WEEKLY_INTACT_HIGH_GAIN_SPLIT": -0.25,
    "TACTICAL_DAILY_SINGLE_DAY_WARNING": -0.35,
    "TACTICAL_DAILY_BREAKDOWN": -0.80,
    "MAJOR_TIMEFRAME_BREAKDOWN": -0.90,
}


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coerce_regime(regime: MarketRegime | str) -> MarketRegime:
    if isinstance(regime, MarketRegime):
        return regime
    try:
        return MarketRegime(str(regime).strip().upper())
    except ValueError:
        return MarketRegime.UNKNOWN


def adapt_relative_strength(
    payload: Mapping[str, Any],
    *,
    regime: MarketRegime | str = MarketRegime.UNKNOWN,
    config_version: str = "v1_relative_strength_rules",
) -> ModuleSignalVector:
    """Convert ``supply_demand.relative_strength.analyze_relative_strength`` output."""

    symbol = str(payload.get("symbol") or "")
    as_of = str(payload["as_of"]) if payload.get("as_of") is not None else None
    resolved_regime = _coerce_regime(regime)

    bars_aligned = int(payload.get("bars_aligned") or 0)
    if bool(payload.get("insufficient_data")) or bars_aligned <= 0:
        return ModuleSignalVector(
            module_id="relative_strength",
            symbol=symbol,
            as_of=as_of,
            gate=1,
            score=0.0,
            confidence=0.0,
            coverage=0.0,
            regime=resolved_regime,
            config_version=config_version,
            param_status="V1_CANDIDATE_UNCALIBRATED",
            evidence_note_cn="相对强弱对齐样本不足，数据完备度记 0（不参与投票）。",
        )

    composite_score = _safe_float(payload.get("composite_score"))
    ramp_score = piecewise_linear_ramp(composite_score, center=50.0, saturation=85.0)
    if ramp_score is None:
        return ModuleSignalVector(
            module_id="relative_strength",
            symbol=symbol,
            as_of=as_of,
            gate=1,
            score=0.0,
            confidence=0.0,
            coverage=0.0,
            regime=resolved_regime,
            config_version=config_version,
            param_status="V1_CANDIDATE_UNCALIBRATED",
            evidence_note_cn="相对强弱综合分缺失，数据完备度记 0。",
        )

    score = ramp_score
    low_activity = bool(payload.get("low_activity_flag"))
    if low_activity and score > 0.25:
        score = 0.25

    dimensions = payload.get("dimensions")
    valid_dims = 0
    if isinstance(dimensions, Mapping):
        for dim_val in dimensions.values():
            if isinstance(dim_val, Mapping) and _safe_float(dim_val.get("score")) is not None:
                valid_dims += 1
    dim_cov = clamp(valid_dims / 4.0, 0.0, 1.0) if isinstance(dimensions, Mapping) else 1.0
    bar_cov = clamp(bars_aligned / 60.0, 0.0, 1.0)
    coverage = round(dim_cov * bar_cov, 6)

    satisfied = int(payload.get("satisfied_dims_count") or 0)
    one_word_recent = int(payload.get("one_word_days_count") or 0)
    base_conf = 0.45 + 0.12 * clamp(float(satisfied), 0.0, 4.0)
    if low_activity:
        base_conf *= 0.65
    if one_word_recent > 0:
        base_conf *= max(0.5, 1.0 - 0.08 * min(one_word_recent, 5))
    confidence = round(clamp(base_conf, 0.15, 1.0), 6)

    stage_cn = str(payload.get("rs_stage_cn") or payload.get("rs_stage") or "")
    note = f"相对强弱综合分={composite_score:.1f}，阶段={stage_cn or 'UNKNOWN'}"
    if low_activity:
        note += "（低活跃流动性保守封顶）"

    return ModuleSignalVector(
        module_id="relative_strength",
        symbol=symbol,
        as_of=as_of,
        gate=1,
        score=score,
        confidence=confidence,
        coverage=coverage,
        regime=resolved_regime,
        config_version=config_version,
        param_status="V1_CANDIDATE_UNCALIBRATED",
        evidence_note_cn=note,
    )


def adapt_wyckoff_m25(
    payload: Mapping[str, Any],
    *,
    regime: MarketRegime | str = MarketRegime.UNKNOWN,
) -> ModuleSignalVector:
    """Convert ``supply_demand.wyckoff_m25.analyze_m25`` output into 5-tuple."""

    symbol = str(payload.get("symbol") or "")
    as_of = str(payload["as_of"]) if payload.get("as_of") is not None else None
    config_ref = str(payload.get("config_ref") or "v2_wyckoff_books_rules")
    resolved_regime = _coerce_regime(regime)

    bar_count = int(payload.get("bar_count") or 0)
    latest = payload.get("latest")
    if not isinstance(latest, Mapping) or bar_count < 20:
        return ModuleSignalVector(
            module_id="wyckoff_m25",
            symbol=symbol,
            as_of=as_of,
            gate=1,
            score=0.0,
            confidence=0.0,
            coverage=0.0,
            regime=resolved_regime,
            config_version=config_ref,
            param_status="V2_BOOKS_CANDIDATE_UNCALIBRATED",
            evidence_note_cn="威科夫日线样本不足 20 根，数据完备度记 0（不参与投票）。",
        )

    pos_raw = latest.get("position")
    pos_code: int | None = None
    if isinstance(pos_raw, Mapping):
        raw_num = pos_raw.get("position")
        if isinstance(raw_num, int) and not isinstance(raw_num, bool):
            pos_code = raw_num
    elif isinstance(pos_raw, int) and not isinstance(pos_raw, bool):
        pos_code = pos_raw

    if pos_code not in _WYCKOFF_POSITION_BASE_SCORE:
        return ModuleSignalVector(
            module_id="wyckoff_m25",
            symbol=symbol,
            as_of=as_of,
            gate=1,
            score=0.0,
            confidence=0.0,
            coverage=0.0,
            regime=resolved_regime,
            config_version=config_ref,
            param_status="V2_BOOKS_CANDIDATE_UNCALIBRATED",
            evidence_note_cn="威科夫五位置判定缺失，数据完备度记 0。",
        )

    base_score = _WYCKOFF_POSITION_BASE_SCORE[pos_code]
    side_code = str(latest.get("side_code") or "")
    adjust = _WYCKOFF_SIDE_ADJUST.get(side_code, 0.0)
    # Keep neutral position 5 strictly centered unless distribution/left-side caution applies
    if pos_code == 5 and adjust > 0:
        adjust = 0.0
    score = round(clamp(base_score + adjust, -1.0, 1.0), 6)

    coverage = round(clamp(bar_count / 60.0, 0.35, 1.0), 6)
    quality_raw = payload.get("quality")
    quality: Mapping[str, Any] = quality_raw if isinstance(quality_raw, Mapping) else {}
    distorted = int(quality.get("distorted_bars_count") or 0)
    confidence = 0.80 if pos_code in (2, 4) else (0.65 if pos_code in (1, 3) else 0.45)
    if distorted > 0:
        confidence *= max(0.5, 1.0 - 0.06 * min(distorted, 5))
    confidence = round(clamp(confidence, 0.20, 1.0), 6)

    side_label = str(latest.get("side_label") or side_code or "UNKNOWN")
    note = f"威科夫位置={pos_code}，侧别={side_label}，样本={bar_count}根"

    return ModuleSignalVector(
        module_id="wyckoff_m25",
        symbol=symbol,
        as_of=as_of,
        gate=1,
        score=score,
        confidence=confidence,
        coverage=coverage,
        regime=resolved_regime,
        config_version=config_ref,
        param_status="V2_BOOKS_CANDIDATE_UNCALIBRATED",
        evidence_note_cn=note,
    )


def adapt_multi_timeframe(
    stance_payload: Mapping[str, Any],
    route_payload: Mapping[str, Any] | None = None,
    *,
    symbol: str = "",
    regime: MarketRegime | str = MarketRegime.UNKNOWN,
    config_version: str = "v1_multi_timeframe_rules",
) -> ModuleSignalVector:
    """Convert ``research_audit.multi_timeframe`` stance (+ optional route) output."""

    as_of = str(stance_payload["as_of"]) if stance_payload.get("as_of") is not None else None
    resolved_regime = _coerce_regime(regime)

    veto_reasons: list[str] = []
    gate = 1
    if isinstance(route_payload, Mapping) and bool(route_payload.get("hard_stop_red_alert")):
        gate = 0
        veto_reasons.append("MULTI_TIMEFRAME_HARD_STOP_RED_ALERT")

    div_status = str(stance_payload.get("divergence_status") or "").strip()
    if not div_status:
        return ModuleSignalVector(
            module_id="multi_timeframe",
            symbol=symbol,
            as_of=as_of,
            gate=gate,
            score=0.0,
            confidence=0.0,
            coverage=0.0,
            regime=resolved_regime,
            config_version=config_version,
            param_status="V1_CANDIDATE_UNCALIBRATED",
            veto_reasons=tuple(veto_reasons),
            evidence_note_cn="多周期主视角状态缺失，数据完备度记 0。",
        )

    score = _MTF_DIVERGENCE_SCORE.get(div_status, 0.0)
    if bool(stance_payload.get("primary_broken_confirmed")) and score > -0.75:
        score = -0.80

    daily_sig = stance_payload.get("daily_signal")
    weekly_sig = stance_payload.get("weekly_signal")
    monthly_sig = stance_payload.get("monthly_signal")

    cov_parts = 0.0
    if isinstance(daily_sig, Mapping) and daily_sig:
        cov_parts += 0.45
    if isinstance(weekly_sig, Mapping) and int(weekly_sig.get("confirmed_count") or 0) > 0:
        cov_parts += 0.35
    if isinstance(monthly_sig, Mapping) and bool(monthly_sig.get("monthly_ma10_available")):
        cov_parts += 0.20
    coverage = round(clamp(cov_parts, 0.0, 1.0), 6)

    if div_status in (
        "ALL_ALIGNED_INTACT",
        "MAJOR_TIMEFRAME_BREAKDOWN",
        "TACTICAL_DAILY_BREAKDOWN",
    ):
        confidence = 0.85
    elif div_status in ("TACTICAL_DAILY_INTACT", "DAILY_BREAK_WEEKLY_INTACT_HIGH_GAIN_SPLIT"):
        confidence = 0.70
    else:
        confidence = 0.55
    if gate == 0:
        confidence = 1.0

    profile_cn = str(stance_payload.get("profile_cn") or stance_payload.get("profile") or "")
    note = f"多周期主视角={profile_cn}，状态={div_status}"
    if gate == 0:
        note += "（触发硬止损红警一票否决）"

    return ModuleSignalVector(
        module_id="multi_timeframe",
        symbol=symbol,
        as_of=as_of,
        gate=gate,
        score=round(clamp(score, -1.0, 1.0), 6),
        confidence=round(confidence, 6),
        coverage=coverage,
        regime=resolved_regime,
        config_version=config_version,
        param_status="V1_CANDIDATE_UNCALIBRATED",
        veto_reasons=tuple(veto_reasons),
        evidence_note_cn=note,
    )
