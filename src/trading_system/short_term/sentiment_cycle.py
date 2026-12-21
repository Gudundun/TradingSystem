"""A-share short-term sentiment cycle engine (2A), deterministic and offline."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from trading_system.short_term.config import (
    AUTHORITY,
    INVESTMENT_VALUE,
    LIVE_EXECUTION_BLOCKED,
    PARAM_STATUS,
    STATUS,
    load_runtime_rules,
)

SentimentStage = Literal["FREEZE", "REPAIR", "FERMENT", "CLIMAX", "EBB", "UNKNOWN"]
_VALID_STAGES = frozenset({"FREEZE", "REPAIR", "FERMENT", "CLIMAX", "EBB", "UNKNOWN"})


@dataclass(frozen=True, slots=True)
class DailySentimentInput:
    """One day's breadth, limit-board, and optional promotion evidence.

    ``limit_up_codes`` is keyed by the streak length reached on that day, e.g.
    ``{1: ("600001",), 2: ("000001",)}``. This makes next-day 1-to-2 and
    2-to-3 promotion rates exact intersections of real code sets. Missing code
    history is represented as ``None`` rather than inferred from counts.
    """

    trade_date: str = ""
    limit_up_count: int | None = None
    limit_down_count: int | None = None
    broken_count: int | None = None
    max_streak: int | None = None
    streak_breakdown: Mapping[int, int] | None = None
    advancers: int | None = None
    decliners: int | None = None
    turnover_yi: float | None = None
    prev_limit_up_avg_return_pct: float | None = None
    limit_up_codes: Mapping[int, Collection[str]] | None = None


def _optional_nonnegative_int(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _optional_nonnegative_float(value: object, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be numeric")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{name} must be finite and non-negative")
    return numeric


def _optional_finite_float(value: object, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be numeric")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite")
    return numeric


def _parse_streak_breakdown(value: object) -> dict[int, int] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("streak_breakdown must be a mapping")
    parsed: dict[int, int] = {}
    for raw_key, raw_count in value.items():
        try:
            streak = int(str(raw_key))
        except ValueError as exc:
            raise ValueError("streak_breakdown keys must be integers") from exc
        if streak < 1:
            raise ValueError("streak_breakdown keys must be >= 1")
        count = _optional_nonnegative_int(raw_count, "streak_breakdown value")
        if count is None:
            raise ValueError("streak_breakdown counts may not be null")
        parsed[streak] = count
    return parsed


def _parse_limit_up_codes(
    value: object,
) -> dict[int, frozenset[str]] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        # A flat code list cannot identify prior board counts, so it stays UNKNOWN.
        return None
    parsed: dict[int, frozenset[str]] = {}
    for raw_streak, raw_codes in value.items():
        try:
            streak = int(str(raw_streak))
        except ValueError as exc:
            raise ValueError("limit_up_codes keys must be integer streak lengths") from exc
        if streak < 1:
            raise ValueError("limit_up_codes streak keys must be >= 1")
        if isinstance(raw_codes, str) or not isinstance(raw_codes, Collection):
            raise ValueError("limit_up_codes values must be collections of stock codes")
        codes = frozenset(str(code) for code in raw_codes if str(code).strip())
        parsed[streak] = codes
    return parsed


def _coerce_snapshot(
    snapshot: DailySentimentInput | Mapping[str, Any], index: int
) -> DailySentimentInput:
    if isinstance(snapshot, DailySentimentInput):
        return snapshot
    if not isinstance(snapshot, Mapping):
        raise ValueError(f"snapshot {index} must be DailySentimentInput or mapping")
    raw_date: object = snapshot.get("trade_date")
    if raw_date is None:
        raw_date = snapshot.get("date")
    if raw_date is None:
        raw_date = snapshot.get("time")
    trade_date = "" if raw_date is None else str(raw_date)
    codes = _parse_limit_up_codes(snapshot.get("limit_up_codes"))
    return DailySentimentInput(
        trade_date=trade_date,
        limit_up_count=_optional_nonnegative_int(snapshot.get("limit_up_count"), "limit_up_count"),
        limit_down_count=_optional_nonnegative_int(
            snapshot.get("limit_down_count"), "limit_down_count"
        ),
        broken_count=_optional_nonnegative_int(snapshot.get("broken_count"), "broken_count"),
        max_streak=_optional_nonnegative_int(snapshot.get("max_streak"), "max_streak"),
        streak_breakdown=_parse_streak_breakdown(snapshot.get("streak_breakdown")),
        advancers=_optional_nonnegative_int(snapshot.get("advancers"), "advancers"),
        decliners=_optional_nonnegative_int(snapshot.get("decliners"), "decliners"),
        turnover_yi=_optional_nonnegative_float(snapshot.get("turnover_yi"), "turnover_yi"),
        prev_limit_up_avg_return_pct=_optional_finite_float(
            snapshot.get("prev_limit_up_avg_return_pct"),
            "prev_limit_up_avg_return_pct",
        ),
        limit_up_codes=codes,
    )


def _normalize_limit_up_codes(
    value: Mapping[int, Collection[str]] | None,
) -> dict[int, frozenset[str]] | None:
    if value is None:
        return None
    parsed: dict[int, frozenset[str]] = {}
    for raw_streak, raw_codes in value.items():
        streak = int(raw_streak)
        parsed[streak] = frozenset(str(code) for code in raw_codes if str(code).strip())
    return parsed


def _promotion(
    current: dict[int, frozenset[str]] | None,
    previous: dict[int, frozenset[str]] | None,
) -> dict[str, Any]:
    if current is None or previous is None:
        return {
            "status": "UNKNOWN",
            "one_to_two_pct": None,
            "two_to_three_pct": None,
            "one_to_two_promoted_count": None,
            "one_to_two_base_count": None,
            "two_to_three_promoted_count": None,
            "two_to_three_base_count": None,
        }

    one_base = previous.get(1, frozenset())
    two_base = previous.get(2, frozenset())
    current_two = current.get(2, frozenset())
    current_three = current.get(3, frozenset())
    one_promoted = len(one_base & current_two)
    two_promoted = len(two_base & current_three)
    one_pct = one_promoted / len(one_base) * 100.0 if one_base else None
    two_pct = two_promoted / len(two_base) * 100.0 if two_base else None
    status = (
        "AVAILABLE"
        if one_pct is not None and two_pct is not None
        else "PARTIAL"
        if one_pct is not None or two_pct is not None
        else "UNKNOWN"
    )
    return {
        "status": status,
        "one_to_two_pct": None if one_pct is None else round(one_pct, 6),
        "two_to_three_pct": None if two_pct is None else round(two_pct, 6),
        "one_to_two_promoted_count": one_promoted,
        "one_to_two_base_count": len(one_base),
        "two_to_three_promoted_count": two_promoted,
        "two_to_three_base_count": len(two_base),
    }


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return min(max(value, low), high)


def _number(value: object, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    numeric = float(value)
    return numeric if math.isfinite(numeric) else default


def evaluate_sentiment_cycle(
    snapshots: Sequence[DailySentimentInput | Mapping[str, Any]],
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate daily sentiment, promotion truth, and the five-stage cycle."""
    rules = load_runtime_rules(config)
    raw_sentiment = rules.get("sentiment_rules")
    if not isinstance(raw_sentiment, Mapping):
        raise ValueError("rules missing sentiment_rules mapping")
    weights = raw_sentiment.get("metric_weights")
    model = raw_sentiment.get("temperature_model")
    thresholds = raw_sentiment.get("stage_thresholds")
    labels = raw_sentiment.get("stage_labels_cn")
    descriptions = raw_sentiment.get("stage_descriptions_cn")
    guidance_map = raw_sentiment.get("timing_guidance_cn")
    if not all(
        isinstance(section, Mapping)
        for section in (weights, model, thresholds, labels, descriptions, guidance_map)
    ):
        raise ValueError("sentiment_rules is missing required sections")
    weights_map = cast("Mapping[str, Any]", weights)
    model_map = cast("Mapping[str, Any]", model)
    thresholds_map = cast("Mapping[str, Any]", thresholds)
    labels_map = cast("Mapping[str, Any]", labels)
    descriptions_map = cast("Mapping[str, Any]", descriptions)
    guidance_section = cast("Mapping[str, Any]", guidance_map)

    weight_values = {
        "seal_rate": _number(weights_map.get("seal_rate"), 0.20),
        "broken_rate": _number(weights_map.get("broken_rate"), 0.20),
        "limit_ratio": _number(weights_map.get("limit_ratio"), 0.20),
        "max_streak": _number(weights_map.get("max_streak"), 0.15),
        "prev_limit_up_avg_return_pct": _number(
            weights_map.get("prev_limit_up_avg_return_pct"), 0.25
        ),
    }
    max_streak_ref = _number(model_map.get("max_streak_reference"), 7.0)
    limit_ratio_ref = _number(model_map.get("limit_ratio_reference"), 5.0)
    premium_floor = _number(model_map.get("premium_floor_pct"), -5.0)
    premium_ceiling = _number(model_map.get("premium_ceiling_pct"), 7.0)
    min_weight = _number(model_map.get("min_available_weight"), 0.60)
    min_components = int(_number(model_map.get("min_available_components"), 3.0))
    premium_span = max(premium_ceiling - premium_floor, 1e-9)

    normalized = [_coerce_snapshot(item, index) for index, item in enumerate(snapshots)]
    evaluated: list[dict[str, Any]] = []
    previous_valid: dict[str, Any] | None = None

    for index, snapshot in enumerate(normalized):
        limit_up = snapshot.limit_up_count
        limit_down = snapshot.limit_down_count
        broken = snapshot.broken_count
        max_streak = snapshot.max_streak
        seal_rate: float | None = None
        broken_rate: float | None = None
        if limit_up is not None and broken is not None:
            sealed_total = limit_up + broken
            if sealed_total > 0:
                seal_rate = limit_up / sealed_total
                broken_rate = broken / sealed_total

        ratio: float | None = None
        scores: dict[str, float] = {}
        component_status: dict[str, str] = {
            "seal_rate": "UNKNOWN",
            "broken_rate": "UNKNOWN",
            "limit_ratio": "UNKNOWN",
            "max_streak": "UNKNOWN",
            "prev_limit_up_avg_return_pct": "UNKNOWN",
        }
        if seal_rate is not None:
            scores["seal_rate"] = _clamp(seal_rate) * 100.0
            component_status["seal_rate"] = "AVAILABLE"
        if broken_rate is not None:
            scores["broken_rate"] = _clamp(1.0 - broken_rate) * 100.0
            component_status["broken_rate"] = "AVAILABLE"
        if limit_up is not None and limit_down is not None:
            if limit_down > 0:
                ratio = limit_up / limit_down
                scores["limit_ratio"] = _clamp(ratio / max(limit_ratio_ref, 1e-9)) * 100.0
                component_status["limit_ratio"] = "AVAILABLE"
            elif limit_up > 0:
                scores["limit_ratio"] = _clamp(limit_up / max(limit_ratio_ref, 1e-9)) * 100.0
                component_status["limit_ratio"] = "AVAILABLE_ZERO_DENOMINATOR"
        if max_streak is not None:
            scores["max_streak"] = _clamp(max_streak / max(max_streak_ref, 1e-9)) * 100.0
            component_status["max_streak"] = "AVAILABLE"
        premium = snapshot.prev_limit_up_avg_return_pct
        if premium is not None:
            scores["prev_limit_up_avg_return_pct"] = (
                _clamp((premium - premium_floor) / premium_span) * 100.0
            )
            component_status["prev_limit_up_avg_return_pct"] = "AVAILABLE"

        available_weight = sum(weight_values[name] for name in scores)
        weighted_score = sum(weight_values[name] * score for name, score in scores.items())
        temperature: float | None = None
        core_complete = all(
            value is not None for value in (limit_up, limit_down, broken, max_streak)
        )
        if (
            core_complete
            and len(scores) >= min_components
            and available_weight >= min_weight
            and available_weight > 0.0
        ):
            temperature = round(weighted_score / available_weight, 2)
        missing_metrics = [name for name, state in component_status.items() if state == "UNKNOWN"]

        normalized_codes = _normalize_limit_up_codes(snapshot.limit_up_codes)
        previous_codes = (
            _normalize_limit_up_codes(normalized[index - 1].limit_up_codes) if index > 0 else None
        )
        promotion = _promotion(normalized_codes, previous_codes)
        promotion["status_by_metric"] = {
            "one_to_two": ("AVAILABLE" if promotion["one_to_two_pct"] is not None else "UNKNOWN"),
            "two_to_three": (
                "AVAILABLE" if promotion["two_to_three_pct"] is not None else "UNKNOWN"
            ),
        }

        stage: SentimentStage = "UNKNOWN"
        if temperature is not None:
            ebb_cfg = thresholds_map.get("EBB")
            ebb_triggered = False
            if previous_valid is not None and isinstance(ebb_cfg, Mapping):
                previous_temperature = previous_valid["temperature_score"]
                previous_seal = previous_valid["metrics"]["seal_rate"]
                current_broken = broken_rate
                ebb_min = _number(ebb_cfg.get("min_temperature"), 30.0)
                ebb_max = _number(ebb_cfg.get("max_temperature"), 85.0)
                temp_drop = _number(ebb_cfg.get("temperature_drop"), 8.0)
                seal_drop = _number(ebb_cfg.get("seal_rate_drop"), 0.12)
                min_broken = _number(ebb_cfg.get("min_broken_rate"), 0.25)
                temperature_dropped = (
                    previous_temperature is not None
                    and previous_temperature - temperature >= temp_drop
                )
                seal_fell = (
                    previous_seal is not None
                    and seal_rate is not None
                    and previous_seal - seal_rate >= seal_drop
                    and current_broken is not None
                    and current_broken >= min_broken
                )
                if ebb_min <= temperature <= ebb_max and (temperature_dropped or seal_fell):
                    ebb_triggered = True
            if ebb_triggered:
                stage = "EBB"
            else:
                freeze_cfg = thresholds_map.get("FREEZE")
                repair_cfg = thresholds_map.get("REPAIR")
                ferment_cfg = thresholds_map.get("FERMENT")
                freeze_max = (
                    _number(freeze_cfg.get("max_temperature"), 25.0)
                    if isinstance(freeze_cfg, Mapping)
                    else 25.0
                )
                repair_max = (
                    _number(repair_cfg.get("max_temperature"), 45.0)
                    if isinstance(repair_cfg, Mapping)
                    else 45.0
                )
                ferment_max = (
                    _number(ferment_cfg.get("max_temperature"), 72.0)
                    if isinstance(ferment_cfg, Mapping)
                    else 72.0
                )
                if temperature < freeze_max:
                    stage = "FREEZE"
                elif temperature < repair_max:
                    stage = "REPAIR"
                elif temperature < ferment_max:
                    stage = "FERMENT"
                else:
                    stage = "CLIMAX"

        stage_guidance = str(guidance_section.get(stage, guidance_section.get("UNKNOWN", "")))
        disclaimer = str(guidance_section.get("disclaimer_cn", ""))
        guidance_text = f"{stage_guidance} {disclaimer}".strip()
        streak_payload = (
            {
                str(streak): count
                for streak, count in sorted((snapshot.streak_breakdown or {}).items())
            }
            if snapshot.streak_breakdown is not None
            else {}
        )
        metrics: dict[str, Any] = {
            "limit_up_count": limit_up,
            "limit_down_count": limit_down,
            "broken_count": broken,
            "max_streak": max_streak,
            "seal_rate": None if seal_rate is None else round(seal_rate, 6),
            "broken_rate": None if broken_rate is None else round(broken_rate, 6),
            "limit_up_down_ratio": None if ratio is None else round(ratio, 4),
            "prev_limit_up_avg_return_pct": premium,
            "advancers": snapshot.advancers,
            "decliners": snapshot.decliners,
            "turnover_yi": snapshot.turnover_yi,
            "streak_breakdown": streak_payload,
            "promotion": promotion,
            "metric_status": component_status,
        }
        day_result: dict[str, Any] = {
            "trade_date": snapshot.trade_date,
            "stage": stage,
            "stage_cn": str(labels_map.get(stage, stage)),
            "temperature_score": temperature,
            "temperature_coverage": round(
                available_weight / max(sum(weight_values.values()), 1e-9),
                4,
            ),
            "metrics": metrics,
            "missing_metrics": missing_metrics,
            "stage_description_cn": str(descriptions_map.get(stage, "")),
            "timing_guidance_cn": guidance_text,
        }
        evaluated.append(day_result)
        if temperature is not None:
            previous_valid = day_result

    if evaluated:
        latest = evaluated[-1]
    else:
        stage = "UNKNOWN"
        latest = {
            "trade_date": "",
            "stage": stage,
            "stage_cn": str(labels_map.get(stage, stage)),
            "temperature_score": None,
            "temperature_coverage": 0.0,
            "metrics": {},
            "missing_metrics": list(weight_values),
            "stage_description_cn": str(descriptions_map.get(stage, "")),
            "timing_guidance_cn": (
                f"{guidance_section.get(stage, '')} {guidance_section.get('disclaimer_cn', '')}"
            ).strip(),
        }

    return {
        "schema": "ts.short_term_sentiment@1.0",
        "status": STATUS,
        "authority": AUTHORITY,
        "investment_value": INVESTMENT_VALUE,
        "param_status": PARAM_STATUS,
        "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
        "stage": latest["stage"],
        "stage_cn": latest["stage_cn"],
        "temperature_score": latest["temperature_score"],
        "temperature_coverage": latest["temperature_coverage"],
        "metrics": latest["metrics"],
        "promotion": latest["metrics"].get("promotion"),
        "missing_metrics": latest["missing_metrics"],
        "stage_description_cn": latest["stage_description_cn"],
        "timing_guidance_cn": latest["timing_guidance_cn"],
        "latest": latest,
        "history": evaluated,
    }
