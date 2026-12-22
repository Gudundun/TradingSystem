"""Market-regime classification and transparent adaptive parameter resolution."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from trading_system.mainline_radar.config import (
    required_section,
    resolve_config,
)

RegimeName = str


@dataclass(frozen=True)
class MarketRegimeContext:
    """Daily market inputs. Light fields follow GREEN/YELLOW/RED/UNKNOWN labels."""

    trade_date: date
    tradability: str | None = None
    volume_light: str | None = None
    leadership_light: str | None = None
    profit_light: str | None = None
    sentiment_stage: str | None = None
    csi300_ret_1d: float | None = None
    is_crash_day: bool | None = None


@dataclass(frozen=True)
class EffectiveRadarParams:
    """Adaptive parameters plus a receipt showing every base-to-effective change."""

    regime: RegimeName
    fallback_from_unknown: bool
    duration_scale: float
    drawdown_tolerance_scale: float
    volume_expansion_scale: float
    min_persistence_days_scale: float
    max_grade: str
    tracks: Mapping[str, Mapping[str, float | int | bool]]
    role_classification: Mapping[str, float | int | str | bool]
    lifecycle_params: Mapping[str, float | int]
    branch_params: Mapping[str, float | int]
    adaptation_receipt: Mapping[str, Any]


def _normalise_light(value: str | None) -> str:
    if value is None:
        return "UNKNOWN"
    upper = value.strip().upper()
    return upper if upper in {"GREEN", "YELLOW", "RED", "UNKNOWN"} else "UNKNOWN"


def _normalise_tradability(value: str | None) -> str:
    if value is None:
        return "UNKNOWN"
    upper = value.strip().upper()
    return upper if upper in {"ACTIVE", "NEUTRAL", "DEFENSIVE"} else "UNKNOWN"


def _normalise_stage(value: str | None) -> str:
    if value is None:
        return "UNKNOWN"
    upper = value.strip().upper()
    return upper if upper in {"FREEZE", "REPAIR", "FERMENT", "CLIMAX", "EBB"} else "UNKNOWN"


def _finite_or_none(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return float(value)


def classify_market_regime(ctx: MarketRegimeContext) -> RegimeName:
    """Classify market environment conservatively; missing evidence becomes UNKNOWN."""
    tradability = _normalise_tradability(ctx.tradability)
    lights = (
        _normalise_light(ctx.volume_light),
        _normalise_light(ctx.leadership_light),
        _normalise_light(ctx.profit_light),
    )
    green_count = sum(light == "GREEN" for light in lights)
    red_count = sum(light == "RED" for light in lights)
    known_light_count = sum(light != "UNKNOWN" for light in lights)
    stage = _normalise_stage(ctx.sentiment_stage)
    csi_ret = _finite_or_none(ctx.csi300_ret_1d)
    crash = ctx.is_crash_day is True

    if crash or tradability == "DEFENSIVE":
        return "DEFENSIVE"
    if red_count >= 2:
        return "DEFENSIVE"
    if csi_ret is not None and csi_ret <= -0.02:
        return "DEFENSIVE"
    if stage in {"EBB", "FREEZE"}:
        return "DEFENSIVE"

    if csi_ret is not None and csi_ret >= 0:
        if (
            tradability == "ACTIVE"
            and red_count == 0
            and green_count >= 2
            and stage not in {"EBB", "FREEZE"}
            and ctx.is_crash_day is not True
        ):
            return "FAVORABLE"

    evidence_available = (
        tradability != "UNKNOWN"
        or known_light_count >= 2
        or csi_ret is not None
        or stage != "UNKNOWN"
        or ctx.is_crash_day is False
    )
    if not evidence_available:
        return "UNKNOWN"
    return "NEUTRAL"


def _number(mapping: Mapping[str, Any], key: str, *, default: float | None = None) -> float:
    value = mapping.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"parameter {key!r} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"parameter {key!r} must be finite")
    return number


def _boolean(mapping: Mapping[str, Any], key: str) -> bool:
    value = mapping.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"parameter {key!r} must be boolean")
    return value


def _effective_tracks(
    tracks: Mapping[str, Any],
    volume_scale: float,
    duration_scale: float,
    persistence_scale: float,
) -> tuple[dict[str, dict[str, float | int | bool]], list[dict[str, object]]]:
    out: dict[str, dict[str, float | int | bool]] = {}
    changes: list[dict[str, object]] = []
    for track_name, raw_track in tracks.items():
        track = {str(key): value for key, value in raw_track.items()}
        effective: dict[str, float | int | bool] = {}
        for key, value in track.items():
            if isinstance(value, bool):
                effective[key] = value
            elif isinstance(value, int | float):
                effective[key] = float(value) if isinstance(value, float) else int(value)
            else:
                raise ValueError(f"unsupported track parameter {track_name}.{key}")

        if track_name in {"SHORT_MEDIUM_THEME", "LONG_CYCLE_INCUBATION"}:
            key = "min_amount_rel_5_20"
            if key in effective:
                base = float(effective[key])
                modern = round(base * volume_scale, 6)
                effective[key] = modern
                changes.append(
                    {
                        "parameter": f"tracks.{track_name}.{key}",
                        "base": base,
                        "effective": modern,
                    }
                )
        if track_name == "MEDIUM_TREND" and "min_persistence_days" in effective:
            base = float(effective["min_persistence_days"])
            modern_int = max(1, int(math.ceil(base * duration_scale * persistence_scale)))
            effective["min_persistence_days"] = modern_int
            changes.append(
                {
                    "parameter": f"tracks.{track_name}.min_persistence_days",
                    "base": base,
                    "effective": modern_int,
                }
            )
        out[track_name] = effective
    return out, changes


def _effective_lifecycle(
    params: Mapping[str, Any],
    *,
    duration_scale: float,
    drawdown_scale: float,
    volume_scale: float,
    persistence_scale: float,
    changes: list[dict[str, object]],
) -> dict[str, float | int]:
    out: dict[str, float | int] = {}
    for key, value in params.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"unsupported lifecycle parameter {key}")
        out[str(key)] = float(value) if isinstance(value, float) else int(value)

    adjustments: list[tuple[str, str]] = [
        ("start_min_amount_rel", "multiply"),
        ("climax_min_amount_rel", "multiply"),
        ("divergence_min_drawdown", "multiply"),
        ("ebb_min_drawdown", "multiply"),
        ("repair_min_volume_ratio", "multiply"),
        ("ebb_confirm_days", "duration"),
        ("repair_min_washout_days", "duration"),
    ]
    for key, mode in adjustments:
        if key not in out:
            continue
        base = float(out[key])
        if mode == "duration":
            effective: float | int = max(
                1, int(math.ceil(base * duration_scale * persistence_scale))
            )
        elif key in {
            "start_min_amount_rel",
            "climax_min_amount_rel",
            "repair_min_volume_ratio",
        }:
            effective = round(base * volume_scale, 6)
        else:
            effective = round(base * drawdown_scale, 6)
        out[key] = effective
        changes.append(
            {
                "parameter": f"lifecycle_params.{key}",
                "base": base,
                "effective": effective,
            }
        )
    return out


def _effective_branches(
    params: Mapping[str, Any],
    *,
    duration_scale: float,
    drawdown_scale: float,
    volume_scale: float,
    persistence_scale: float,
    changes: list[dict[str, object]],
) -> dict[str, float | int]:
    out: dict[str, float | int] = {}
    for key, value in params.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"unsupported branch parameter {key}")
        out[str(key)] = float(value) if isinstance(value, float) else int(value)

    if "direct_gap_base_volume_ratio" in out:
        base = float(out["direct_gap_base_volume_ratio"])
        out["direct_gap_required_volume_ratio"] = round(base * volume_scale, 6)
        changes.append(
            {
                "parameter": "branch_params.direct_gap_required_volume_ratio",
                "base": base,
                "effective": out["direct_gap_required_volume_ratio"],
            }
        )
    if "false_start_max_days" in out:
        base = float(out["false_start_max_days"])
        out["false_start_max_days"] = max(1, int(round(base * duration_scale)))
        changes.append(
            {
                "parameter": "branch_params.false_start_max_days",
                "base": base,
                "effective": out["false_start_max_days"],
            }
        )
    if "false_start_drawdown_base" in out:
        base = float(out["false_start_drawdown_base"])
        out["false_start_drawdown_trigger"] = round(base * drawdown_scale, 6)
        changes.append(
            {
                "parameter": "branch_params.false_start_drawdown_trigger",
                "base": base,
                "effective": out["false_start_drawdown_trigger"],
            }
        )
    if "high_sideways_base_min_days" in out:
        base_min = float(out["high_sideways_base_min_days"])
        effective_min = max(1, int(round(base_min * duration_scale)))
        out["high_sideways_min_days"] = effective_min
        changes.append(
            {
                "parameter": "branch_params.high_sideways_min_days",
                "base": base_min,
                "effective": effective_min,
            }
        )
    if "high_sideways_base_max_days" in out:
        base_max = float(out["high_sideways_base_max_days"])
        effective_max = max(1, int(round(base_max * duration_scale)))
        out["high_sideways_max_days"] = effective_max
        changes.append(
            {
                "parameter": "branch_params.high_sideways_max_days",
                "base": base_max,
                "effective": effective_max,
            }
        )
    if "high_sideways_pullback_base" in out:
        base = float(out["high_sideways_pullback_base"])
        out["high_sideways_pullback_tolerance"] = round(base * drawdown_scale, 6)
        changes.append(
            {
                "parameter": "branch_params.high_sideways_pullback_tolerance",
                "base": base,
                "effective": out["high_sideways_pullback_tolerance"],
            }
        )
    if "wave2_base_volume_ratio" in out:
        base = float(out["wave2_base_volume_ratio"])
        out["wave2_required_volume_ratio"] = round(base * volume_scale, 6)
        changes.append(
            {
                "parameter": "branch_params.wave2_required_volume_ratio",
                "base": base,
                "effective": out["wave2_required_volume_ratio"],
            }
        )
    if "wave2_min_washout_base_days" in out:
        base = float(out["wave2_min_washout_base_days"])
        effective_days = max(1, int(math.ceil(base * duration_scale * persistence_scale)))
        out["wave2_min_washout_days"] = effective_days
        changes.append(
            {
                "parameter": "branch_params.wave2_min_washout_days",
                "base": base,
                "effective": effective_days,
            }
        )
    return out


def resolve_effective_params(
    config: Mapping[str, Any] | None, ctx: MarketRegimeContext
) -> EffectiveRadarParams:
    """Resolve regime-scaled parameters with a complete adaptation receipt."""
    cfg = resolve_config(config)
    regime = classify_market_regime(ctx)
    adaptive = required_section(cfg, "regime_adaptive_params")
    raw_block = adaptive.get(regime)
    if not isinstance(raw_block, Mapping):
        raw_block = adaptive["NEUTRAL"]
    block = {str(key): value for key, value in raw_block.items()}
    fallback = regime == "UNKNOWN" or bool(block.get("fallback_from_unknown", False))

    duration_scale = _number(block, "duration_scale")
    drawdown_scale = _number(block, "drawdown_tolerance_scale")
    volume_scale = _number(block, "volume_expansion_scale")
    persistence_scale = _number(block, "min_persistence_days_scale")
    max_grade = str(block.get("max_grade", "ROTATION_BRANCH_CANDIDATE"))

    changes: list[dict[str, object]] = []
    raw_tracks = required_section(cfg, "tracks")
    tracks_typed: dict[str, dict[str, Any]] = {}
    for track_name, track_value in raw_tracks.items():
        if not isinstance(track_value, Mapping):
            raise ValueError(f"tracks.{track_name} must be a mapping")
        tracks_typed[str(track_name)] = {str(key): value for key, value in track_value.items()}
    effective_tracks, track_changes = _effective_tracks(
        tracks_typed, volume_scale, duration_scale, persistence_scale
    )
    changes.extend(track_changes)

    lifecycle = _effective_lifecycle(
        required_section(cfg, "lifecycle_params"),
        duration_scale=duration_scale,
        drawdown_scale=drawdown_scale,
        volume_scale=volume_scale,
        persistence_scale=persistence_scale,
        changes=changes,
    )
    branches = _effective_branches(
        required_section(cfg, "branch_params"),
        duration_scale=duration_scale,
        drawdown_scale=drawdown_scale,
        volume_scale=volume_scale,
        persistence_scale=persistence_scale,
        changes=changes,
    )

    role_raw = required_section(cfg, "role_classification")
    role_typed: dict[str, float | int | str | bool] = {}
    for key, value in role_raw.items():
        if isinstance(value, bool):
            role_typed[str(key)] = value
        elif isinstance(value, int | float):
            role_typed[str(key)] = value
        elif isinstance(value, str):
            role_typed[str(key)] = value
        else:
            raise ValueError(f"unsupported role_classification.{key}")

    receipt: dict[str, Any] = {
        "regime": regime,
        "fallback_from_unknown": fallback,
        "duration_scale": duration_scale,
        "drawdown_tolerance_scale": drawdown_scale,
        "volume_expansion_scale": volume_scale,
        "min_persistence_days_scale": persistence_scale,
        "max_grade": max_grade,
        "base_to_effective": changes,
        "classification_inputs": {
            "trade_date": ctx.trade_date.isoformat(),
            "tradability": ctx.tradability,
            "volume_light": ctx.volume_light,
            "leadership_light": ctx.leadership_light,
            "profit_light": ctx.profit_light,
            "sentiment_stage": ctx.sentiment_stage,
            "csi300_ret_1d": ctx.csi300_ret_1d,
            "is_crash_day": ctx.is_crash_day,
        },
    }
    return EffectiveRadarParams(
        regime=regime,
        fallback_from_unknown=fallback,
        duration_scale=duration_scale,
        drawdown_tolerance_scale=drawdown_scale,
        volume_expansion_scale=volume_scale,
        min_persistence_days_scale=persistence_scale,
        max_grade=max_grade,
        tracks=effective_tracks,
        role_classification=role_typed,
        lifecycle_params=lifecycle,
        branch_params=branches,
        adaptation_receipt=receipt,
    )
