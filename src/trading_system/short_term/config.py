"""Governance validation and configuration loading for short-term analysis."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SCHEMA = "ts.short_term_rules@1.0"
STATUS = "PROPOSED"
AUTHORITY = False
INVESTMENT_VALUE = "UNKNOWN"
PARAM_STATUS = "V1_CANDIDATE_UNCALIBRATED"
LIVE_EXECUTION_BLOCKED = True

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_SHORT_TERM_RULES_PATH = _CONFIG_DIR / "v1_short_term_rules.json"

_TDX_KEYS = frozenset(
    {
        "macd_fast",
        "macd_slow",
        "macd_signal",
        "rsi_short",
        "rsi_long",
        "kdj_n",
        "kdj_m1",
        "kdj_m2",
        "boll_n",
        "boll_k",
        "bias_short",
        "bias_mid",
        "bias_long",
        "atr_n",
        "vol_ma",
        "squeeze_bandwidth_pct",
        "limit_lock_eps",
    }
)
_CHAN_KEYS = frozenset(
    {
        "min_bi_bars",
        "strict_bi",
        "divergence_area_ratio",
        "fractal_window",
        "zhongshu_min_bis",
    }
)
_SIGNAL_KEYS = frozenset(
    {
        "swing_window",
        "boll_breakout_lookback",
        "boll_breakout_volume_ratio",
        "pullback_touch_tolerance",
        "pullback_shrink_ratio",
        "pullback_volume_days",
        "limit_lock_memory_days",
        "high_vol_ratio",
        "high_position_lookback",
        "stagnation_max_gain",
        "long_upper_shadow_min",
        "rsi_oversold",
        "rsi_rebound_delta",
        "bias6_overbought",
        "fvg_lookback",
        "fvg_tolerance",
    }
)


def validate_short_term_rules(raw: Mapping[str, Any]) -> None:
    """Enforce the non-overridable governance fields on a rules mapping."""
    if raw.get("schema") != SCHEMA:
        raise ValueError(f"short-term rules must keep schema={SCHEMA}")
    if raw.get("status") != STATUS:
        raise ValueError(f"short-term rules must keep status={STATUS}")
    if raw.get("authority") is not AUTHORITY:
        raise ValueError("short-term rules must enforce authority=false")
    if raw.get("investment_value") != INVESTMENT_VALUE:
        raise ValueError("short-term rules must keep investment_value=UNKNOWN")
    if raw.get("param_status") != PARAM_STATUS:
        raise ValueError(f"short-term rules must keep param_status={PARAM_STATUS}")
    if raw.get("live_execution_blocked") is not LIVE_EXECUTION_BLOCKED:
        raise ValueError("short-term rules must enforce live_execution_blocked=true")


def load_short_term_rules(path: Path | str | None = None) -> dict[str, Any]:
    """Load the bundled or supplied rules and enforce governance red lines."""
    config_path = Path(path) if path is not None else DEFAULT_SHORT_TERM_RULES_PATH
    raw: object = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"short-term rules {config_path.name} must be a JSON object")
    rules = {str(key): value for key, value in raw.items()}
    validate_short_term_rules(rules)
    return rules


def load_runtime_rules(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Load defaults and overlay allow-listed runtime parameter sections.

    Any attempt to supply a different governance value fails closed. Callers
    may tune indicator, signal, and Chan numeric parameters for bounded
    experiments; output governance remains pinned to the bundled rules.
    """
    rules = load_short_term_rules()
    if config is None:
        return rules

    expected_governance: dict[str, object] = {
        "schema": SCHEMA,
        "status": STATUS,
        "authority": AUTHORITY,
        "investment_value": INVESTMENT_VALUE,
        "param_status": PARAM_STATUS,
        "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
    }
    allowed_sections = {
        "tdx_indicator_params",
        "signal_params",
        "chan_params",
        "sentiment_rules",
        *expected_governance,
    }
    for key in config:
        if key not in allowed_sections:
            raise ValueError(f"unsupported runtime config section: {key}")
        if key in expected_governance and config[key] != expected_governance[key]:
            raise ValueError(f"runtime config cannot override governance field {key}")

    for section, allowed_keys in (
        ("tdx_indicator_params", _TDX_KEYS),
        ("signal_params", _SIGNAL_KEYS),
        ("chan_params", _CHAN_KEYS),
    ):
        override = config.get(section)
        if override is None:
            continue
        if not isinstance(override, Mapping):
            raise ValueError(f"{section} override must be a mapping")
        section_rules = rules.get(section)
        if not isinstance(section_rules, dict):
            raise ValueError(f"bundled rules missing section {section}")
        for key, value in override.items():
            if key not in allowed_keys:
                raise ValueError(f"unsupported parameter override: {section}.{key}")
            if isinstance(value, bool):
                if key != "strict_bi":
                    raise ValueError(f"{section}.{key} must be numeric")
                section_rules[key] = value
            elif isinstance(value, int | float):
                if not math.isfinite(float(value)):
                    raise ValueError(f"{section}.{key} must be finite")
                section_rules[key] = value
            else:
                raise ValueError(f"{section}.{key} must be numeric or boolean")
    return rules


def parameter_section(
    config: Mapping[str, Any] | None,
    section: str,
    defaults: Mapping[str, Any],
) -> dict[str, Any]:
    """Resolve a parameter mapping from full rules or a direct section mapping."""
    if config is None:
        return {str(key): value for key, value in defaults.items()}
    nested = config.get(section)
    source: Mapping[str, Any] = nested if isinstance(nested, Mapping) else config
    merged = {str(key): value for key, value in defaults.items()}
    merged.update({str(key): value for key, value in source.items()})
    return merged
