"""Configuration loading and governance validation for the mainline radar."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from trading_system.market_radar.sector_engine import STAGE_LABELS

SCHEMA = "ts.mainline_radar_rules@1.0"
STATUS = "PROPOSED"
AUTHORITY = False
INVESTMENT_VALUE = "UNKNOWN"
PARAM_STATUS = "V1_CANDIDATE_UNCALIBRATED"
LIVE_EXECUTION_BLOCKED = True

VALID_GRADES = frozenset({"MAINLINE_CANDIDATE", "ROTATION_BRANCH_CANDIDATE"})
REGIME_NAMES = ("FAVORABLE", "NEUTRAL", "DEFENSIVE", "UNKNOWN")
TRACK_NAMES = ("SHORT_MEDIUM_THEME", "MEDIUM_TREND", "LONG_CYCLE_INCUBATION")
SCALE_KEYS = (
    "duration_scale",
    "drawdown_tolerance_scale",
    "volume_expansion_scale",
    "min_persistence_days_scale",
)

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_MAINLINE_RADAR_CONFIG_PATH = _CONFIG_DIR / "v1_mainline_radar.json"

_GOVERNANCE: dict[str, object] = {
    "schema": SCHEMA,
    "status": STATUS,
    "authority": AUTHORITY,
    "investment_value": INVESTMENT_VALUE,
    "param_status": PARAM_STATUS,
    "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
}


def _as_mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return cast(Mapping[str, Any], value)


def _finite_number(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if positive and number <= 0:
        raise ValueError(f"{name} must be > 0")
    return number


def _text_items(value: object, name: str) -> tuple[str, ...]:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"{name} must not be empty")
        return (text,)
    if isinstance(value, list | tuple):
        items: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{name} must contain non-empty strings")
            items.append(item.strip())
        if not items:
            raise ValueError(f"{name} must not be empty")
        return tuple(items)
    raise ValueError(f"{name} must be a string or list of strings")


def validate_mainline_radar_config(raw: Mapping[str, Any]) -> None:
    """Enforce governance red lines and the required externalized parameter sections."""
    for key, expected in _GOVERNANCE.items():
        if raw.get(key) != expected:
            raise ValueError(f"mainline radar rules must keep {key}={expected!r}")

    regimes = _as_mapping(raw.get("regime_adaptive_params"), "regime_adaptive_params")
    for regime in REGIME_NAMES:
        block = _as_mapping(regimes.get(regime), f"regime_adaptive_params.{regime}")
        for scale_key in SCALE_KEYS:
            _finite_number(
                block.get(scale_key),
                f"regime_adaptive_params.{regime}.{scale_key}",
                positive=True,
            )
        if block.get("max_grade") not in VALID_GRADES:
            raise ValueError(f"invalid max_grade for regime {regime}")
    neutral = _as_mapping(regimes["NEUTRAL"], "regime_adaptive_params.NEUTRAL")
    unknown = _as_mapping(regimes["UNKNOWN"], "regime_adaptive_params.UNKNOWN")
    for scale_key in SCALE_KEYS:
        if float(unknown[scale_key]) != float(neutral[scale_key]):
            raise ValueError(f"UNKNOWN regime must fall back to NEUTRAL {scale_key}")
    if unknown.get("fallback_from_unknown") is not True:
        raise ValueError("UNKNOWN regime must keep fallback_from_unknown=true")

    tracks = _as_mapping(raw.get("tracks"), "tracks")
    for track in TRACK_NAMES:
        block = _as_mapping(tracks.get(track), f"tracks.{track}")
        if not block:
            raise ValueError(f"tracks.{track} must not be empty")
        for key, value in block.items():
            if isinstance(value, bool):
                continue
            _finite_number(value, f"tracks.{track}.{key}", positive=True)

    stage_conditions = _as_mapping(raw.get("stage_watch_conditions"), "stage_watch_conditions")
    for label in STAGE_LABELS:
        block = _as_mapping(stage_conditions.get(label), f"stage_watch_conditions.{label}")
        _text_items(
            block.get("watch_conditions_cn"),
            f"stage_watch_conditions.{label}.watch_conditions_cn",
        )
        _text_items(
            block.get("counter_evidence_cn"),
            f"stage_watch_conditions.{label}.counter_evidence_cn",
        )

    role_rules = _as_mapping(raw.get("role_classification"), "role_classification")
    for key in (
        "mid_army_min_avg_amount",
        "mid_army_avg_amount_days",
        "mid_army_ma_tolerance",
        "mid_army_steady_share",
        "mid_army_max_count",
        "laggard_lag_days",
        "laggard_min_underperformance",
        "one_word_lock_threshold",
        "one_word_lock_max_range",
        "limit_up_like_threshold",
        "active_breakout_gain_threshold",
        "breakout_volume_ratio",
    ):
        _finite_number(role_rules.get(key), f"role_classification.{key}", positive=True)
    if not isinstance(role_rules.get("laggard_warning_cn"), str):
        raise ValueError("role_classification.laggard_warning_cn must be a string")
    if role_rules.get("role_status") != "PROPOSED":
        raise ValueError("role_classification.role_status must remain PROPOSED")
    if role_rules.get("proxy_note") != "VOLUME_PRICE_PROXY_NO_L2":
        raise ValueError("role_classification.proxy_note must remain VOLUME_PRICE_PROXY_NO_L2")

    block_filters = _as_mapping(raw.get("block_filters"), "block_filters")
    min_members = _finite_number(
        block_filters.get("min_members"), "block_filters.min_members", positive=True
    )
    max_members = _finite_number(
        block_filters.get("max_members"), "block_filters.max_members", positive=True
    )
    if min_members > max_members:
        raise ValueError("block_filters.min_members must be <= max_members")
    excluded = block_filters.get("excluded_name_tokens")
    if not isinstance(excluded, list | tuple) or not excluded:
        raise ValueError("block_filters.excluded_name_tokens must be a non-empty list")
    for token in excluded:
        if not isinstance(token, str) or not token.strip():
            raise ValueError("block_filters.excluded_name_tokens must contain strings")

    for section_name in ("lifecycle_params", "branch_params"):
        section = _as_mapping(raw.get(section_name), section_name)
        if not section:
            raise ValueError(f"{section_name} must not be empty")
        for key, value in section.items():
            _finite_number(value, f"{section_name}.{key}")


def load_mainline_radar_config(
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Load the bundled or supplied JSON config and fail closed on red-line changes."""
    config_path = Path(path) if path is not None else DEFAULT_MAINLINE_RADAR_CONFIG_PATH
    raw: object = json.loads(config_path.read_text(encoding="utf-8"))
    mapping = _as_mapping(raw, config_path.name)
    config = {str(key): value for key, value in mapping.items()}
    validate_mainline_radar_config(config)
    return config


def resolve_config(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return a validated copy of the supplied config or load the bundled config."""
    if config is None:
        return load_mainline_radar_config()
    validate_mainline_radar_config(config)
    return {str(key): value for key, value in config.items()}


def required_section(config: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """Return a required mapping section with a clear error if absent."""
    return _as_mapping(config.get(name), name)


def stage_conditions_from_config(
    config: Mapping[str, Any], label: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return normalized Chinese watch conditions and counter evidence for one stage."""
    section = required_section(config, "stage_watch_conditions")
    block = _as_mapping(section.get(label), f"stage_watch_conditions.{label}")
    watch = _text_items(
        block.get("watch_conditions_cn"),
        f"stage_watch_conditions.{label}.watch_conditions_cn",
    )
    counter = _text_items(
        block.get("counter_evidence_cn"),
        f"stage_watch_conditions.{label}.counter_evidence_cn",
    )
    return watch, counter
