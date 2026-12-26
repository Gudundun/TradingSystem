"""Industry-agnostic rubric models and deterministic JSON template loading.

The module is the only part of ``thematic_research`` that reads files.  It
reads static JSON rubric templates and never accesses the network, a database,
or the system clock.  All rubric packs remain ``PROPOSED`` research candidates
until separately calibrated and approved.
"""

from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

RUBRIC_SCHEMA = "thematic.rubric@1"
DIAGNOSIS_REPORT_SCHEMA = "thematic.diagnosis@1"

STATUS_PROPOSED = "PROPOSED"
INVESTMENT_VALUE_UNKNOWN = "UNKNOWN"
CALIBRATION_V1_CANDIDATE = "V1_CANDIDATE_UNCALIBRATED"
SEED_VERIFICATION_STATUS = "SEED_EXAMPLE_NEEDS_VERIFY"

VALID_RED_FLAG_SEVERITIES = frozenset({"VETO_CAP_C", "VETO_CAP_A", "WARN"})
VALID_VALUATION_MODES = frozenset({"core_business_pe", "peg", "pb_roe", "dividend_yield", "custom"})
VALID_ANNOUNCEMENT_TONES = frozenset({"green", "red", "blue"})

_RUBRIC_ID_PATTERN = re.compile(r"^[a-z0-9_-]+$")
_BUILTIN_RUBRIC_DIR = Path(__file__).resolve().parent / "configs" / "theme_rubrics"


def _require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{path} must be a JSON object")
    return cast(Mapping[str, Any], value)


def _require_object(raw: Mapping[str, Any], key: str, path: str) -> Mapping[str, Any]:
    if key not in raw:
        raise ValueError(f"{path}.{key} is required")
    return _require_mapping(raw[key], f"{path}.{key}")


def _optional_object(raw: Mapping[str, Any], key: str, path: str) -> Mapping[str, Any]:
    value = raw.get(key)
    if value is None:
        return {}
    return _require_mapping(value, f"{path}.{key}")


def _require_str(
    raw: Mapping[str, Any],
    key: str,
    path: str,
    *,
    allow_empty: bool = False,
) -> str:
    value = raw.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{path}.{key} must be a string")
    result = value.strip()
    if not allow_empty and not result:
        raise ValueError(f"{path}.{key} must be non-empty")
    return result


def _optional_str(
    raw: Mapping[str, Any],
    key: str,
    path: str,
    default: str = "",
) -> str:
    value = raw.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{path}.{key} must be a string")
    return value.strip()


def _require_number(raw: Mapping[str, Any], key: str, path: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{path}.{key} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{path}.{key} must be a finite number")
    return result


def _optional_number(raw: Mapping[str, Any], key: str, path: str) -> float | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{path}.{key} must be a finite number or null")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{path}.{key} must be a finite number or null")
    return result


def _object_sequence(raw: Mapping[str, Any], key: str, path: str) -> tuple[Mapping[str, Any], ...]:
    value = raw.get(key, [])
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{path}.{key} must be an array of objects")
    return tuple(
        _require_mapping(item, f"{path}.{key}[{index}]") for index, item in enumerate(value)
    )


def _string_tuple(
    raw: Mapping[str, Any],
    key: str,
    path: str,
    *,
    allow_empty: bool = True,
) -> tuple[str, ...]:
    value = raw.get(key, [])
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{path}.{key} must be an array of strings")
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{path}.{key}[{index}] must be a non-empty string")
        result.append(item.strip())
    if not allow_empty and not result:
        raise ValueError(f"{path}.{key} must contain at least one item")
    return tuple(result)


@dataclass(frozen=True)
class PricingAnchor:
    id: str
    title: str
    statement: str

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "statement": self.statement}


@dataclass(frozen=True)
class AntiCocoonMetric:
    id: str
    name: str
    description: str
    verification_method: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "verification_method": self.verification_method,
        }


@dataclass(frozen=True)
class GlobalBenchmark:
    id: str
    name: str
    country: str
    positioning: str
    strengths: tuple[str, ...]
    bottlenecks: tuple[str, ...]
    as_of_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "country": self.country,
            "positioning": self.positioning,
            "strengths": list(self.strengths),
            "bottlenecks": list(self.bottlenecks),
            "as_of_note": self.as_of_note,
        }


@dataclass(frozen=True)
class CampDef:
    id: str
    name: str
    description: str
    action_bias: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "action_bias": self.action_bias,
        }


@dataclass(frozen=True)
class HardMetricField:
    key: str
    label: str
    description: str
    unit: str = ""
    verification_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "unit": self.unit,
            "verification_hint": self.verification_hint,
        }


@dataclass(frozen=True)
class ValuationAnchorSpec:
    mode: str
    safe_pe_max: float | None
    moderate_pe_max: float | None
    description: str = ""
    safe_dividend_yield_pct: float | None = None
    moderate_dividend_yield_pct: float | None = None
    safe_peg_max: float | None = None
    moderate_peg_max: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "safe_pe_max": self.safe_pe_max,
            "moderate_pe_max": self.moderate_pe_max,
            "description": self.description,
            "safe_dividend_yield_pct": self.safe_dividend_yield_pct,
            "moderate_dividend_yield_pct": self.moderate_dividend_yield_pct,
            "safe_peg_max": self.safe_peg_max,
            "moderate_peg_max": self.moderate_peg_max,
        }


@dataclass(frozen=True)
class DimensionDef:
    id: str
    name: str
    weight: float
    description: str
    high_standard: str
    medium_standard: str
    low_standard: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "weight": self.weight,
            "description": self.description,
            "high_standard": self.high_standard,
            "medium_standard": self.medium_standard,
            "low_standard": self.low_standard,
        }


@dataclass(frozen=True)
class RatingBands:
    s_min: float
    a_min: float
    s_label: str = "S级 - 核心压舱石"
    a_label: str = "A级 - 弹性跟随"
    c_label: str = "C级 - 高危/低确定性"

    def to_dict(self) -> dict[str, Any]:
        return {
            "s_min": self.s_min,
            "a_min": self.a_min,
            "s_label": self.s_label,
            "a_label": self.a_label,
            "c_label": self.c_label,
        }


@dataclass(frozen=True)
class RedFlagDef:
    id: str
    name: str
    severity: str
    description: str
    warning_signs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "severity": self.severity,
            "description": self.description,
            "warning_signs": list(self.warning_signs),
        }


@dataclass(frozen=True)
class AnnouncementRule:
    id: str
    category: str
    tone: str
    description: str
    keywords: tuple[str, ...]
    exclude_keywords: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "tone": self.tone,
            "description": self.description,
            "keywords": list(self.keywords),
            "exclude_keywords": list(self.exclude_keywords),
        }


@dataclass(frozen=True)
class SopPhase:
    id: str
    name: str
    timing: str
    objective: str
    actions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "timing": self.timing,
            "objective": self.objective,
            "actions": list(self.actions),
        }


@dataclass(frozen=True)
class RubricPack:
    schema: str
    status: str
    authority: bool
    investment_value: str
    calibration_status: str
    rubric_id: str
    ui_theme_id: str
    name: str
    version: str
    industry_archetype: str
    applicable_stage: str
    pricing_anchors: tuple[PricingAnchor, ...]
    anti_cocoon_metrics: tuple[AntiCocoonMetric, ...]
    global_benchmarks: tuple[GlobalBenchmark, ...]
    camps: tuple[CampDef, ...]
    hard_metric_fields: tuple[HardMetricField, ...]
    valuation_anchor: ValuationAnchorSpec
    dimensions: tuple[DimensionDef, ...]
    rating_bands: RatingBands
    red_flags: tuple[RedFlagDef, ...]
    announcement_rules: tuple[AnnouncementRule, ...]
    sop_phases: tuple[SopPhase, ...]
    seed_cards: tuple[Mapping[str, Any], ...] = ()
    source_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "status": self.status,
            "authority": self.authority,
            "investment_value": self.investment_value,
            "calibration_status": self.calibration_status,
            "rubric_id": self.rubric_id,
            "ui_theme_id": self.ui_theme_id,
            "name": self.name,
            "version": self.version,
            "industry_archetype": self.industry_archetype,
            "applicable_stage": self.applicable_stage,
            "pricing_anchors": [item.to_dict() for item in self.pricing_anchors],
            "anti_cocoon_metrics": [item.to_dict() for item in self.anti_cocoon_metrics],
            "global_benchmarks": [item.to_dict() for item in self.global_benchmarks],
            "camps": [item.to_dict() for item in self.camps],
            "hard_metric_fields": [item.to_dict() for item in self.hard_metric_fields],
            "valuation_anchor": self.valuation_anchor.to_dict(),
            "dimensions": [item.to_dict() for item in self.dimensions],
            "rating_bands": self.rating_bands.to_dict(),
            "red_flags": [item.to_dict() for item in self.red_flags],
            "announcement_rules": [item.to_dict() for item in self.announcement_rules],
            "sop_phases": [item.to_dict() for item in self.sop_phases],
            "seed_cards": cast(list[Any], copy.deepcopy([dict(card) for card in self.seed_cards])),
            "source_note": self.source_note,
        }


def validate_rubric_dict(raw: Mapping[str, Any]) -> RubricPack:
    """Validate and materialise a rubric JSON object into frozen models."""

    data = _require_mapping(raw, "rubric")
    if data.get("schema") != RUBRIC_SCHEMA:
        raise ValueError(f"rubric.schema must be {RUBRIC_SCHEMA!r}")
    if data.get("status") != STATUS_PROPOSED:
        raise ValueError("rubric.status must be 'PROPOSED'")
    if data.get("authority") is not False:
        raise ValueError("rubric.authority must be false")
    if data.get("investment_value") != INVESTMENT_VALUE_UNKNOWN:
        raise ValueError("rubric.investment_value must be 'UNKNOWN'")
    if data.get("calibration_status") != CALIBRATION_V1_CANDIDATE:
        raise ValueError(f"rubric.calibration_status must be {CALIBRATION_V1_CANDIDATE!r}")

    rubric_id = _require_str(data, "rubric_id", "rubric")
    if not _RUBRIC_ID_PATTERN.fullmatch(rubric_id):
        raise ValueError("rubric.rubric_id must match [a-z0-9_-]+")

    pricing_anchors: list[PricingAnchor] = []
    for index, item in enumerate(_object_sequence(data, "pricing_anchors", "rubric")):
        path = f"rubric.pricing_anchors[{index}]"
        pricing_anchors.append(
            PricingAnchor(
                id=_require_str(item, "id", path),
                title=_require_str(item, "title", path),
                statement=_require_str(item, "statement", path),
            )
        )

    anti_cocoon_metrics: list[AntiCocoonMetric] = []
    for index, item in enumerate(_object_sequence(data, "anti_cocoon_metrics", "rubric")):
        path = f"rubric.anti_cocoon_metrics[{index}]"
        anti_cocoon_metrics.append(
            AntiCocoonMetric(
                id=_require_str(item, "id", path),
                name=_require_str(item, "name", path),
                description=_require_str(item, "description", path),
                verification_method=_optional_str(item, "verification_method", path),
            )
        )

    global_benchmarks: list[GlobalBenchmark] = []
    for index, item in enumerate(_object_sequence(data, "global_benchmarks", "rubric")):
        path = f"rubric.global_benchmarks[{index}]"
        global_benchmarks.append(
            GlobalBenchmark(
                id=_require_str(item, "id", path),
                name=_require_str(item, "name", path),
                country=_require_str(item, "country", path),
                positioning=_require_str(item, "positioning", path),
                strengths=_string_tuple(item, "strengths", path, allow_empty=True),
                bottlenecks=_string_tuple(item, "bottlenecks", path, allow_empty=True),
                as_of_note=_require_str(item, "as_of_note", path),
            )
        )

    camps: list[CampDef] = []
    camp_ids: set[str] = set()
    for index, item in enumerate(_object_sequence(data, "camps", "rubric")):
        path = f"rubric.camps[{index}]"
        camp = CampDef(
            id=_require_str(item, "id", path),
            name=_require_str(item, "name", path),
            description=_require_str(item, "description", path),
            action_bias=_optional_str(item, "action_bias", path),
        )
        if camp.id in camp_ids:
            raise ValueError(f"Duplicate camp id: {camp.id!r}")
        camp_ids.add(camp.id)
        camps.append(camp)

    hard_metric_fields: list[HardMetricField] = []
    hard_metric_keys: set[str] = set()
    for index, item in enumerate(_object_sequence(data, "hard_metric_fields", "rubric")):
        path = f"rubric.hard_metric_fields[{index}]"
        field = HardMetricField(
            key=_require_str(item, "key", path),
            label=_require_str(item, "label", path),
            description=_require_str(item, "description", path),
            unit=_optional_str(item, "unit", path),
            verification_hint=_optional_str(item, "verification_hint", path),
        )
        if field.key in hard_metric_keys:
            raise ValueError(f"Duplicate hard metric key: {field.key!r}")
        hard_metric_keys.add(field.key)
        hard_metric_fields.append(field)

    anchor_raw = _require_object(data, "valuation_anchor", "rubric")
    anchor_mode = _require_str(anchor_raw, "mode", "rubric.valuation_anchor")
    if anchor_mode not in VALID_VALUATION_MODES:
        allowed = ", ".join(sorted(VALID_VALUATION_MODES))
        raise ValueError(f"rubric.valuation_anchor.mode must be one of: {allowed}")
    safe_pe_max = _optional_number(anchor_raw, "safe_pe_max", "rubric.valuation_anchor")
    moderate_pe_max = _optional_number(anchor_raw, "moderate_pe_max", "rubric.valuation_anchor")
    if safe_pe_max is not None and safe_pe_max <= 0:
        raise ValueError("rubric.valuation_anchor.safe_pe_max must be positive")
    if moderate_pe_max is not None and moderate_pe_max <= 0:
        raise ValueError("rubric.valuation_anchor.moderate_pe_max must be positive")
    if safe_pe_max is not None and moderate_pe_max is not None and safe_pe_max > moderate_pe_max:
        raise ValueError("rubric.valuation_anchor.safe_pe_max must not exceed moderate_pe_max")
    if anchor_mode == "core_business_pe" and (safe_pe_max is None or moderate_pe_max is None):
        raise ValueError("core_business_pe requires safe_pe_max and moderate_pe_max")
    safe_dividend_yield_pct = _optional_number(
        anchor_raw, "safe_dividend_yield_pct", "rubric.valuation_anchor"
    )
    moderate_dividend_yield_pct = _optional_number(
        anchor_raw, "moderate_dividend_yield_pct", "rubric.valuation_anchor"
    )
    if safe_dividend_yield_pct is not None and safe_dividend_yield_pct <= 0:
        raise ValueError("rubric.valuation_anchor.safe_dividend_yield_pct must be positive")
    if moderate_dividend_yield_pct is not None and moderate_dividend_yield_pct <= 0:
        raise ValueError("rubric.valuation_anchor.moderate_dividend_yield_pct must be positive")
    if (
        safe_dividend_yield_pct is not None
        and moderate_dividend_yield_pct is not None
        and moderate_dividend_yield_pct > safe_dividend_yield_pct
    ):
        raise ValueError(
            "rubric.valuation_anchor.moderate_dividend_yield_pct must not exceed "
            "safe_dividend_yield_pct"
        )
    safe_peg_max = _optional_number(anchor_raw, "safe_peg_max", "rubric.valuation_anchor")
    moderate_peg_max = _optional_number(anchor_raw, "moderate_peg_max", "rubric.valuation_anchor")
    if safe_peg_max is not None and safe_peg_max <= 0:
        raise ValueError("rubric.valuation_anchor.safe_peg_max must be positive")
    if moderate_peg_max is not None and moderate_peg_max <= 0:
        raise ValueError("rubric.valuation_anchor.moderate_peg_max must be positive")
    if (
        safe_peg_max is not None
        and moderate_peg_max is not None
        and safe_peg_max > moderate_peg_max
    ):
        raise ValueError("rubric.valuation_anchor.safe_peg_max must not exceed moderate_peg_max")
    valuation_anchor = ValuationAnchorSpec(
        mode=anchor_mode,
        safe_pe_max=safe_pe_max,
        moderate_pe_max=moderate_pe_max,
        description=_optional_str(anchor_raw, "description", "rubric.valuation_anchor"),
        safe_dividend_yield_pct=safe_dividend_yield_pct,
        moderate_dividend_yield_pct=moderate_dividend_yield_pct,
        safe_peg_max=safe_peg_max,
        moderate_peg_max=moderate_peg_max,
    )

    raw_dimensions = _object_sequence(data, "dimensions", "rubric")
    if len(raw_dimensions) < 2:
        raise ValueError("rubric.dimensions must contain at least 2 dimensions")
    dimensions: list[DimensionDef] = []
    dimension_ids: set[str] = set()
    for index, item in enumerate(raw_dimensions):
        path = f"rubric.dimensions[{index}]"
        dimension = DimensionDef(
            id=_require_str(item, "id", path),
            name=_require_str(item, "name", path),
            weight=_require_number(item, "weight", path),
            description=_optional_str(item, "description", path),
            high_standard=_optional_str(item, "high_standard", path),
            medium_standard=_optional_str(item, "medium_standard", path),
            low_standard=_optional_str(item, "low_standard", path),
        )
        if dimension.weight <= 0:
            raise ValueError(f"{path}.weight must be positive")
        if dimension.id in dimension_ids:
            raise ValueError(f"Duplicate dimension id: {dimension.id!r}")
        dimension_ids.add(dimension.id)
        dimensions.append(dimension)
    weight_total = math.fsum(dimension.weight for dimension in dimensions)
    if abs(weight_total - 100.0) > 1e-6:
        raise ValueError(f"rubric.dimensions weights must sum to 100.0 (got {weight_total:g})")

    rating_raw = _optional_object(data, "rating_bands", "rubric")
    if rating_raw:
        rating_bands = RatingBands(
            s_min=_require_number(rating_raw, "s_min", "rubric.rating_bands"),
            a_min=_require_number(rating_raw, "a_min", "rubric.rating_bands"),
            s_label=_optional_str(rating_raw, "s_label", "rubric.rating_bands", "S级 - 核心压舱石"),
            a_label=_optional_str(rating_raw, "a_label", "rubric.rating_bands", "A级 - 弹性跟随"),
            c_label=_optional_str(
                rating_raw, "c_label", "rubric.rating_bands", "C级 - 高危/低确定性"
            ),
        )
    else:
        rating_bands = RatingBands(s_min=80.0, a_min=60.0)
    if not (0.0 <= rating_bands.a_min < rating_bands.s_min <= 100.0):
        raise ValueError("rubric.rating_bands must satisfy 0 <= a_min < s_min <= 100")

    red_flags: list[RedFlagDef] = []
    red_flag_ids: set[str] = set()
    for index, item in enumerate(_object_sequence(data, "red_flags", "rubric")):
        path = f"rubric.red_flags[{index}]"
        red_flag = RedFlagDef(
            id=_require_str(item, "id", path),
            name=_require_str(item, "name", path),
            severity=_require_str(item, "severity", path),
            description=_require_str(item, "description", path),
            warning_signs=_string_tuple(item, "warning_signs", path, allow_empty=True),
        )
        if red_flag.severity not in VALID_RED_FLAG_SEVERITIES:
            raise ValueError(f"{path}.severity must be one of {sorted(VALID_RED_FLAG_SEVERITIES)}")
        if red_flag.id in red_flag_ids:
            raise ValueError(f"Duplicate red flag id: {red_flag.id!r}")
        red_flag_ids.add(red_flag.id)
        red_flags.append(red_flag)

    announcement_rules: list[AnnouncementRule] = []
    rule_ids: set[str] = set()
    for index, item in enumerate(_object_sequence(data, "announcement_rules", "rubric")):
        path = f"rubric.announcement_rules[{index}]"
        rule = AnnouncementRule(
            id=_require_str(item, "id", path),
            category=_require_str(item, "category", path),
            tone=_require_str(item, "tone", path),
            description=_require_str(item, "description", path),
            keywords=_string_tuple(item, "keywords", path, allow_empty=False),
            exclude_keywords=_string_tuple(item, "exclude_keywords", path, allow_empty=True),
        )
        if rule.tone not in VALID_ANNOUNCEMENT_TONES:
            raise ValueError(f"{path}.tone must be one of {sorted(VALID_ANNOUNCEMENT_TONES)}")
        if rule.id in rule_ids:
            raise ValueError(f"Duplicate announcement rule id: {rule.id!r}")
        rule_ids.add(rule.id)
        announcement_rules.append(rule)

    sop_phases: list[SopPhase] = []
    sop_ids: set[str] = set()
    for index, item in enumerate(_object_sequence(data, "sop_phases", "rubric")):
        path = f"rubric.sop_phases[{index}]"
        phase = SopPhase(
            id=_require_str(item, "id", path),
            name=_require_str(item, "name", path),
            timing=_require_str(item, "timing", path),
            objective=_optional_str(item, "objective", path),
            actions=_string_tuple(item, "actions", path, allow_empty=True),
        )
        if phase.id in sop_ids:
            raise ValueError(f"Duplicate SOP phase id: {phase.id!r}")
        sop_ids.add(phase.id)
        sop_phases.append(phase)

    raw_seed_cards = data.get("seed_cards", [])
    if isinstance(raw_seed_cards, (str, bytes)) or not isinstance(raw_seed_cards, Sequence):
        raise ValueError("rubric.seed_cards must be an array of objects")
    seed_cards: list[Mapping[str, Any]] = []
    for index, item in enumerate(raw_seed_cards):
        path = f"rubric.seed_cards[{index}]"
        card = _require_mapping(item, path)
        if card.get("is_seed_example") is not True:
            raise ValueError(f"{path}.is_seed_example must be true")
        if card.get("verification_status") != SEED_VERIFICATION_STATUS:
            raise ValueError(f"{path}.verification_status must be {SEED_VERIFICATION_STATUS!r}")
        seed_cards.append(cast(Mapping[str, Any], copy.deepcopy(dict(card))))

    return RubricPack(
        schema=RUBRIC_SCHEMA,
        status=STATUS_PROPOSED,
        authority=False,
        investment_value=INVESTMENT_VALUE_UNKNOWN,
        calibration_status=CALIBRATION_V1_CANDIDATE,
        rubric_id=rubric_id,
        ui_theme_id=_optional_str(data, "ui_theme_id", "rubric", rubric_id),
        name=_optional_str(data, "name", "rubric", rubric_id) or rubric_id,
        version=_optional_str(data, "version", "rubric", "1.0") or "1.0",
        industry_archetype=_optional_str(data, "industry_archetype", "rubric", "custom")
        or "custom",
        applicable_stage=_optional_str(data, "applicable_stage", "rubric", "UNSPECIFIED")
        or "UNSPECIFIED",
        pricing_anchors=tuple(pricing_anchors),
        anti_cocoon_metrics=tuple(anti_cocoon_metrics),
        global_benchmarks=tuple(global_benchmarks),
        camps=tuple(camps),
        hard_metric_fields=tuple(hard_metric_fields),
        valuation_anchor=valuation_anchor,
        dimensions=tuple(dimensions),
        rating_bands=rating_bands,
        red_flags=tuple(red_flags),
        announcement_rules=tuple(announcement_rules),
        sop_phases=tuple(sop_phases),
        seed_cards=tuple(seed_cards),
        source_note=_optional_str(data, "source_note", "rubric"),
    )


def _load_json_object(path: Path) -> Mapping[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unable to load rubric JSON {path}: {exc}") from exc
    return _require_mapping(loaded, str(path))


def _iter_rubric_paths(extra_dirs: Sequence[Path] | None) -> Iterator[Path]:
    directories: list[Path] = [_BUILTIN_RUBRIC_DIR]
    if extra_dirs:
        directories.extend(Path(directory) for directory in extra_dirs)
    seen_paths: set[Path] = set()
    for directory in directories:
        if not directory.exists() or not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json"), key=lambda candidate: candidate.name):
            resolved = path.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            yield path


def list_rubrics(extra_dirs: Sequence[Path] | None = None) -> list[dict[str, Any]]:
    """Return deterministic summaries for built-in and extended rubric files."""

    summaries: dict[str, dict[str, Any]] = {}
    for path in _iter_rubric_paths(extra_dirs):
        pack = validate_rubric_dict(_load_json_object(path))
        if pack.rubric_id in summaries:
            continue
        summaries[pack.rubric_id] = {
            "rubric_id": pack.rubric_id,
            "ui_theme_id": pack.ui_theme_id,
            "name": pack.name,
            "version": pack.version,
            "industry_archetype": pack.industry_archetype,
            "applicable_stage": pack.applicable_stage,
            "dimension_count": len(pack.dimensions),
            "red_flag_count": len(pack.red_flags),
            "seed_card_count": len(pack.seed_cards),
            "status": pack.status,
            "calibration_status": pack.calibration_status,
        }
    return [summaries[key] for key in sorted(summaries)]


def load_rubric(rubric_id: str, extra_dirs: Sequence[Path] | None = None) -> RubricPack:
    """Load a rubric by id, rejecting any id that is not path-safe."""

    if not isinstance(rubric_id, str) or not _RUBRIC_ID_PATTERN.fullmatch(rubric_id):
        raise ValueError("rubric_id must match [a-z0-9_-]+")
    for path in _iter_rubric_paths(extra_dirs):
        data = _load_json_object(path)
        if data.get("rubric_id") != rubric_id:
            continue
        pack = validate_rubric_dict(data)
        if pack.rubric_id != rubric_id:
            raise ValueError(f"Rubric id mismatch in {path}")
        return pack
    raise FileNotFoundError(f"Rubric not found: {rubric_id}")


__all__ = [
    "AntiCocoonMetric",
    "AnnouncementRule",
    "CALIBRATION_V1_CANDIDATE",
    "CampDef",
    "DIAGNOSIS_REPORT_SCHEMA",
    "DimensionDef",
    "GlobalBenchmark",
    "HardMetricField",
    "PricingAnchor",
    "RUBRIC_SCHEMA",
    "RatingBands",
    "RedFlagDef",
    "RubricPack",
    "SopPhase",
    "ValuationAnchorSpec",
    "list_rubrics",
    "load_rubric",
    "validate_rubric_dict",
]
