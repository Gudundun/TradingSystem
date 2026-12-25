"""Deterministic V1 one-click stock diagnosis engine (L1-L8).

Pure rule-based computation: this module never performs network I/O, never calls
an LLM, never reads a clock beyond the report ``created_at`` metadata, and never
connects to a broker.  Every input is point-in-time truncated to ``as_of_date``
before any layer metric is computed.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from trading_system.market_radar.macro_storyline import evaluate_macro_policy_context
from trading_system.research_audit.discipline_gate import (
    build_macro_cycle_context,
    evaluate_pre_trade_plan,
    load_discipline_rules,
)
from trading_system.research_audit.expectation_ports import ContextAnchorPort
from trading_system.screening.tech_patterns import detect_patterns
from trading_system.shadow_lab.etf_universe import (
    classify_etf_category,
    load_shadow_lab_rules,
    normalize_date_iso,
)
from trading_system.short_term.tdx_indicators import ShortTermBar, is_one_word_limit_lock
from trading_system.short_term.timing_synthesizer import evaluate_stock_timing
from trading_system.stock_diagnosis.contracts import (
    DIAGNOSIS_LAYER_ORDER,
    ENGINE_VERSION,
    SCHEMA_VERSION,
    AssetType,
    ConflictSeverity,
    CrossLayerConflict,
    DiagnosisInputBundle,
    DiagnosisReport,
    EvidenceItem,
    LayerResult,
    LayerStatus,
    OverallStance,
    compute_deterministic_sha256,
    default_governance,
)
from trading_system.stock_diagnosis.f10_fetcher import map_em2016_to_tdx30, top_main_products
from trading_system.stock_diagnosis.thresholds import load_diagnosis_thresholds
from trading_system.stock_diagnosis.v2_evaluators import (
    evaluate_expectation_v2_for_l4,
    evaluate_ondemand_fundamentals,
    evaluate_supply_risks,
)

_ENGINE_THRESHOLDS: dict[str, Any] = cast(dict[str, Any], load_diagnosis_thresholds()["engine"])
MIN_BARS_FOR_TIMING = int(_ENGINE_THRESHOLDS["MIN_BARS_FOR_TIMING"])
ETF_MIN_AVG20_AMOUNT_FALLBACK = float(_ENGINE_THRESHOLDS["ETF_MIN_AVG20_AMOUNT_FALLBACK"])
CHASE_BIAS_WARN_THRESHOLD = float(_ENGINE_THRESHOLDS["CHASE_BIAS_WARN_THRESHOLD"])
CHASE_BIAS_BLOCK_THRESHOLD = float(_ENGINE_THRESHOLDS["CHASE_BIAS_BLOCK_THRESHOLD"])
RECENT_SIGNAL_WINDOW = int(_ENGINE_THRESHOLDS["RECENT_SIGNAL_WINDOW"])

_STAGE_CN: dict[str, str] = {
    "FREEZE": "冰点",
    "REPAIR": "修复",
    "FERMENT": "发酵",
    "CLIMAX": "高潮",
    "EBB": "退潮",
    "UNKNOWN": "未知",
}
_STAGE_VALUES = frozenset({"FREEZE", "REPAIR", "FERMENT", "CLIMAX", "EBB"})

_OVERALL_STANCE_CN: dict[str, str] = {
    "FAVORABLE_RESEARCH_SETUP": "研究观察偏积极（非投资建议）",
    "CAUTIOUS_WATCH": "谨慎观察",
    "CONFLICT_OR_RISK_DOMINANT": "冲突/风险主导",
    "INSUFFICIENT_EVIDENCE": "证据不足",
}

_RED_KEYWORD_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("减持", ("减持",)),
    ("立案", ("立案",)),
    ("问询", ("问询",)),
    ("诉讼", ("诉讼",)),
    ("退市", ("退市",)),
    ("预亏", ("预亏", "亏损")),
    ("商誉减值", ("商誉减值",)),
    ("违规担保", ("违规担保",)),
    ("冻结", ("冻结",)),
)
_ST_PATTERN = re.compile(r"(?<![A-Za-z])\*?ST(?![A-Za-z])", re.IGNORECASE)
_POSITIVE_KEYWORD_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("业绩预增", ("业绩预增", "预增")),
    ("回购", ("回购",)),
    ("增持", ("增持",)),
    ("重大合同", ("重大合同", "重大订单")),
    ("中标", ("中标",)),
    ("获批", ("获批", "批准上市", "获得注册")),
)
_PATTERN_TO_SETUP: dict[str, str] = {
    "UPTREND_PULLBACK": "UPTREND_PULLBACK",
    "UPTREND_RECLAIM_2D": "UPTREND_PULLBACK",
    "DOWNTREND_BREAKOUT": "DOWNTREND_BREAKOUT",
    "DOWNTREND_CONFIRM": "DOWNTREND_BREAKOUT",
    "DOWNTREND_PULLBACK_BUY": "DOWNTREND_BREAKOUT",
    "BIG_YANG_HOLD": "BIG_YANG_HOLD",
    "PLATFORM_BREAKOUT": "PLATFORM_BREAKOUT",
    "BREAKAWAY_GAP": "BREAKAWAY_GAP",
    "INVERTED_HAMMER_CONFIRM": "INVERTED_HAMMER_CONFIRM",
    "CUP_AND_HANDLE_BREAKOUT": "PLATFORM_BREAKOUT",
}


# --------------------------------------------------------------------------- #
# Small typed helpers
# --------------------------------------------------------------------------- #
class EvidenceCollector:
    """Collects layer evidences and maintains the flat ``ref_id`` registry."""

    def __init__(self) -> None:
        self.registry: dict[str, EvidenceItem] = {}

    def add(
        self,
        *,
        ref_id: str,
        label: str,
        value: Any,
        source: str,
        as_of: str | None = None,
        note: str = "",
    ) -> EvidenceItem:
        item = EvidenceItem(
            ref_id=ref_id, label=label, value=value, source=source, as_of=as_of, note=note
        )
        self.registry[ref_id] = item
        return item


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(cast(Mapping[str, Any], value))
    return {}


def _first(mapping: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return default


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        result = float(value)
        return result if math.isfinite(result) else None
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace("%", "")
        if not text:
            return None
        try:
            result = float(text)
        except ValueError:
            return None
        return result if math.isfinite(result) else None
    return None


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


def _norm_date(value: Any) -> str | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return normalize_date_iso(text)
    except ValueError:
        pass
    candidate = text[:10]
    try:
        return date.fromisoformat(candidate).isoformat()
    except ValueError:
        return None


def _detect_asset_type(code: str, provided: AssetType | None, name: str) -> AssetType:
    if provided in ("STOCK", "ETF"):
        return provided
    digits = "".join(ch for ch in code if ch.isdigit())
    if len(digits) >= 6:
        six = digits[:6]
        if six.startswith("159") or six[:2] in {"51", "56", "58"}:
            return "ETF"
    if "ETF" in name.upper():
        return "ETF"
    return "STOCK"


# --------------------------------------------------------------------------- #
# V3 macro policy storyline / policy scenario context
# --------------------------------------------------------------------------- #
def _policy_industry_hints(bundle: DiagnosisInputBundle) -> tuple[str | None, str | None]:
    quote = _mapping(bundle.quote_snapshot)
    industry_raw = _first(quote, "industry", "sector", "industry_name")
    if industry_raw is None:
        industry_raw = _first(
            _mapping(bundle.screening_v4_stock), "industry", "sector", "industry_name"
        )
    industry = str(industry_raw).strip() if industry_raw is not None else None
    pilot_supply_sector: str | None = None
    profile = _mapping(_mapping(bundle.ondemand_f10).get("company_profile"))
    if profile:
        em2016_raw = _first(profile, "em2016", "EM2016")
        em2016 = str(em2016_raw).strip() if em2016_raw is not None else None
        mapped_industry, mapped_pilot = map_em2016_to_tdx30(em2016)
        if mapped_industry is None:
            fallback_industry = profile.get("tdx30_industry")
            if isinstance(fallback_industry, str) and fallback_industry.strip():
                mapped_industry = fallback_industry.strip()
        if mapped_pilot is None:
            fallback_pilot = profile.get("pilot_supply_industry")
            if isinstance(fallback_pilot, str) and fallback_pilot.strip():
                mapped_pilot = fallback_pilot.strip()
        if not industry and mapped_industry:
            industry = mapped_industry
        pilot_supply_sector = mapped_pilot
    return industry, pilot_supply_sector


def _build_policy_context(
    bundle: DiagnosisInputBundle, as_of_date: str, code: str
) -> dict[str, Any] | None:
    if bundle.macro_policy_storylines is None and bundle.user_policy_anchors is None:
        return None
    industry, pilot_supply_sector = _policy_industry_hints(bundle)
    return evaluate_macro_policy_context(
        bundle.macro_policy_storylines,
        as_of_date,
        code=code,
        industry=industry,
        pilot_supply_sector=pilot_supply_sector,
        extra_anchors=bundle.user_policy_anchors,
    )


def _compact_policy_context(context: Mapping[str, Any]) -> dict[str, Any]:
    storylines: list[dict[str, Any]] = []
    for item in cast(list[Any], context.get("storylines") or []):
        if not isinstance(item, Mapping):
            continue
        row = cast(Mapping[str, Any], item)
        storylines.append(
            {
                "storyline_id": row.get("storyline_id"),
                "title": row.get("title"),
                "category": row.get("category"),
                "category_zh": row.get("category_zh"),
                "regime_stage": row.get("regime_stage"),
                "regime_stage_zh": row.get("regime_stage_zh"),
                "transmission_direction": "UNKNOWN",
                "policy_id": row.get("policy_id"),
                "policy_state_at_cutoff": row.get("policy_state_at_cutoff"),
                "declared_state": row.get("declared_state"),
                "implementation_assessment": row.get("implementation_assessment"),
                "transition_validation": row.get("transition_validation"),
                "three_clocks": row.get("three_clocks"),
                "implementation_gates": row.get("implementation_gates"),
                "inevitability": row.get("inevitability"),
                "scenario_branches": row.get("scenario_branches"),
                "has_pending_enacting_rule": row.get("has_pending_enacting_rule"),
                "pending_enacting_rule_count": len(
                    cast(list[Any], row.get("pending_enacting_rules") or [])
                ),
                "pit_rejected_versions": row.get("pit_rejected_versions"),
                "invalid_versions": row.get("invalid_versions"),
                "target_match": row.get("target_match"),
            }
        )
    policy_scenarios = _mapping(context.get("policy_scenarios"))
    return {
        "status": context.get("status", "PROPOSED"),
        "authority": False,
        "investment_value": "UNKNOWN",
        "conclude_alone_allowed": False,
        "advisory_only": True,
        "as_of_date": context.get("as_of_date"),
        "source_available": context.get("source_available"),
        "source_kind": context.get("source_kind"),
        "source_path": context.get("source_path"),
        "source_schema": context.get("source_schema"),
        "source_coverage_gaps": list(cast(list[Any], context.get("source_coverage_gaps") or [])),
        "pit_normalization_notes": list(
            cast(list[Any], context.get("pit_normalization_notes") or [])
        ),
        "three_clocks": context.get("three_clocks", {}),
        "storylines": storylines,
        "pending_enacting_rule_storylines": list(
            cast(list[Any], context.get("pending_enacting_rule_storylines") or [])
        ),
        "policy_count": len(cast(list[Any], policy_scenarios.get("policies") or [])),
        "pit_rejected_version_count": len(
            cast(list[Any], policy_scenarios.get("pit_rejected_versions") or [])
        ),
        "target_matched": bool(_mapping(context.get("target_exposure")).get("matched")),
        "signals": list(cast(list[Any], context.get("signals") or [])),
        "warnings": list(cast(list[Any], context.get("warnings") or [])),
        "unknowns": list(cast(list[Any], context.get("unknowns") or [])),
        "governance": dict(_mapping(context.get("governance"))),
    }


def _apply_l3_policy_overlay(
    layer: LayerResult,
    policy_context: Mapping[str, Any] | None,
    as_of_date: str,
    collector: EvidenceCollector,
) -> LayerResult:
    if policy_context is None:
        return layer
    exposure = dict(_mapping(policy_context.get("target_exposure")))
    exposure.setdefault("zero_hit_not_risk_free", True)
    exposure.setdefault(
        "zero_hit_note",
        "未命中 ≠ 无风险：只有少数关键规则抓取了官方正文，matched=0 绝不等同于“无风险”。",
    )
    exposure["supply_stage_override"] = False
    anchors = dict(_mapping(policy_context.get("user_policy_anchors")))
    anchors["auto_trim"] = False
    anchors["auto_sell"] = False
    anchors["supply_stage_override"] = False
    layer.metrics["macro_policy_exposure"] = exposure
    layer.metrics["user_policy_anchors"] = anchors

    if bool(exposure.get("matched")):
        matched_rows = [
            cast(Mapping[str, Any], item)
            for item in cast(list[Any], exposure.get("matched_storylines") or [])
            if isinstance(item, Mapping)
        ]
        story_ids = [str(item.get("storyline_id")) for item in matched_rows]
        layer.signals.append(
            f"命中宏观政策故事线映射/公司侧核验：{'、'.join(story_ids) or '已命中'}；"
            "传导方向 UNKNOWN，企业敞口未量化，不覆盖 supply_stage。"
        )
    matched_active = [
        cast(Mapping[str, Any], item)
        for item in cast(list[Any], anchors.get("matched_active") or [])
        if isinstance(item, Mapping)
    ]
    if matched_active:
        ids = "、".join(str(item.get("event_id")) for item in matched_active)
        layer.signals.append(f"命中 PIT 活跃用户事件锚：{ids}（仅提示，不覆盖 supply_stage）。")
    for warning in cast(list[Any], exposure.get("warnings") or []):
        text = str(warning)
        if text and text not in layer.warnings:
            layer.warnings.append(text)
    zero_hit_note = str(exposure.get("zero_hit_note") or "")
    if zero_hit_note and zero_hit_note not in layer.warnings:
        layer.warnings.append(zero_hit_note)
    if bool(anchors.get("matched_active_bearish")):
        layer.warnings.append(
            "PIT 活跃偏空用户事件锚命中所属行业：仅提示人工复核，"
            "不覆盖 supply_stage，不自动减仓/卖出。"
        )
    for unknown in cast(list[Any], exposure.get("unknowns") or []):
        text = str(unknown)
        if text and text not in layer.unknowns:
            layer.unknowns.append(text)

    layer.evidences = [
        *layer.evidences,
        collector.add(
            ref_id="L3.policy.exposure",
            label="宏观政策暴露评估（IDEA-002 M3 / IDEA-010）",
            value={
                "matched": exposure.get("matched"),
                "policy_mapping_active": exposure.get("policy_mapping_active"),
                "storyline_mapping_hit": exposure.get("storyline_mapping_hit"),
                "screening_direct_hit": exposure.get("screening_direct_hit"),
                "a_share_check_matched": exposure.get("a_share_check_matched"),
                "matched_storylines": exposure.get("matched_storylines"),
                "zero_hit_count": exposure.get("zero_hit_count"),
                "zero_hit_not_risk_free": True,
                "zero_hit_note": exposure.get("zero_hit_note"),
                "exposure_share": "UNKNOWN",
                "supply_stage_override": False,
                "warnings": exposure.get("warnings"),
            },
            source="IDEA-002 M3 macro_storylines + IDEA-010 exposure",
            as_of=as_of_date,
            note="未命中 ≠ 无风险；敞口不编造利润影响数；不覆盖 supply_stage",
        ),
        collector.add(
            ref_id="L3.policy.user_anchors",
            label="IDEA-006 用户真实事件锚（PIT）",
            value={
                "as_of_date": anchors.get("as_of_date"),
                "matched_active_count": anchors.get("matched_active_count"),
                "matched_blocked_count": anchors.get("matched_blocked_count"),
                "matched_active": anchors.get("matched_active"),
                "matched_blocked": anchors.get("matched_blocked"),
                "matched_active_bearish": anchors.get("matched_active_bearish"),
                "auto_trim": False,
                "auto_sell": False,
                "supply_stage_override": False,
            },
            source="IDEA-006 user_anchor_events (read-only PIT adapter)",
            as_of=as_of_date,
            note="人工录入锚仅提示；不覆盖 supply_stage，不自动减仓/卖出",
        ),
    ]
    return layer


# --------------------------------------------------------------------------- #
# PIT preparation
# --------------------------------------------------------------------------- #
def _prepare_bars(
    raw_bars: Sequence[Mapping[str, Any]], as_of_date: str
) -> tuple[list[dict[str, Any]], int, int]:
    """Filter daily bars to ``bar_date <= as_of_date`` and return typed copies."""

    kept: list[dict[str, Any]] = []
    excluded = 0
    invalid = 0
    for raw in raw_bars:
        if not isinstance(raw, Mapping):
            invalid += 1
            continue
        bar_date = None
        for key in ("trade_date", "date", "time"):
            if raw.get(key) is not None:
                bar_date = _norm_date(raw.get(key))
                if bar_date is not None:
                    break
        if bar_date is None:
            invalid += 1
            continue
        if bar_date > as_of_date:
            excluded += 1
            continue
        copy_bar = dict(raw)
        copy_bar["trade_date"] = bar_date
        kept.append(copy_bar)
    kept.sort(key=lambda item: str(item.get("trade_date", "")))
    return kept, excluded, invalid


def _bar_price(bar: Mapping[str, Any], field: str) -> float | None:
    hfq = _to_float(bar.get(f"hfq_{field}"))
    if hfq is not None:
        return hfq
    return _to_float(bar.get(field))


def _normalize_bars(bars: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Build clean OHLCV dicts suitable for both Ch5 patterns and MyTT timing."""

    out: list[dict[str, Any]] = []
    invalid = 0
    for bar in bars:
        open_p = _bar_price(bar, "open")
        high_p = _bar_price(bar, "high")
        low_p = _bar_price(bar, "low")
        close_p = _bar_price(bar, "close")
        volume = _to_float(bar.get("volume"))
        amount = _to_float(bar.get("amount"))
        if (
            open_p is None
            or high_p is None
            or low_p is None
            or close_p is None
            or volume is None
            or open_p <= 0
            or high_p <= 0
            or low_p <= 0
            or close_p <= 0
            or low_p > high_p
            or not (low_p <= open_p <= high_p)
            or not (low_p <= close_p <= high_p)
            or volume < 0
            or (amount is not None and amount < 0)
        ):
            invalid += 1
            continue
        clean: dict[str, Any] = {
            "trade_date": str(bar.get("trade_date")),
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": volume,
        }
        if amount is not None:
            clean["amount"] = amount
        for flag_key in (
            "one_word_lock_flag",
            "limit_up_flag",
            "limit_down_flag",
            "tech_distortion_flag",
        ):
            if bar.get(flag_key) is not None:
                clean[flag_key] = bar.get(flag_key)
        out.append(clean)
    return out, invalid


def _pit_filter_records(
    raw_records: Sequence[Mapping[str, Any]],
    as_of_date: str,
    *,
    date_keys: tuple[str, ...],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    kept: list[dict[str, Any]] = []
    excluded = 0
    missing = 0
    invalid = 0
    for index, raw in enumerate(raw_records):
        if not isinstance(raw, Mapping):
            invalid += 1
            continue
        record = dict(raw)
        resolved_date: str | None = None
        for key in date_keys:
            if raw.get(key) is not None:
                resolved_date = _norm_date(raw.get(key))
                if resolved_date is not None:
                    break
        if resolved_date is not None and resolved_date > as_of_date:
            excluded += 1
            continue
        record["_resolved_date"] = resolved_date
        record["_index"] = index
        if resolved_date is None:
            missing += 1
        kept.append(record)
    stats = {
        "total": len(raw_records),
        "kept": len(kept),
        "excluded_future": excluded,
        "date_missing": missing,
        "invalid": invalid,
    }
    return kept, stats


def _pit_filter_announcements(
    raw: Sequence[Mapping[str, Any]], as_of_date: str
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    kept, stats = _pit_filter_records(
        raw,
        as_of_date,
        date_keys=("date", "publish_date", "announcement_date", "published_at"),
    )
    normalized: list[dict[str, Any]] = []
    for record in kept:
        index = int(record.get("_index", 0))
        ann_id = _first(record, "id", "announcement_id")
        ann_id_text = str(ann_id).strip() if ann_id is not None else f"ann-{index + 1}"
        if not ann_id_text:
            ann_id_text = f"ann-{index + 1}"
        normalized.append(
            {
                "announcement_id": ann_id_text,
                "title": str(_first(record, "title", default="") or ""),
                "date": record.get("_resolved_date"),
                "date_missing": record.get("_resolved_date") is None,
                "source": _first(record, "source", "src"),
                "pdf_url": _first(record, "pdf_url", "pdfUrl"),
            }
        )
    return normalized, stats


# --------------------------------------------------------------------------- #
# L1 天时 · 宏观与政策环境
# --------------------------------------------------------------------------- #
def _resolve_macro_context(
    macro_cycle: Mapping[str, Any] | None, as_of_date: str, rules: Mapping[str, Any]
) -> tuple[dict[str, Any], bool]:
    """Return normalized macro context and whether data was actually provided."""

    if not macro_cycle:
        ctx = build_macro_cycle_context(None, as_of_date, rules)
        return ctx, False
    raw = _mapping(macro_cycle)
    if raw.get("records"):
        ctx = build_macro_cycle_context(raw, as_of_date, rules)
        return ctx, ctx.get("status") == "OK"
    base = build_macro_cycle_context(None, as_of_date, rules)
    merged = dict(base)
    merged.update(raw)
    meaningful = bool(raw)
    if raw.get("status") is None:
        merged["status"] = "OK" if meaningful else "UNKNOWN"
    default_cap = float(base.get("default_total_position_max_pct", 0.90))
    hot_cap = float(base.get("overheated_total_position_max_pct", 0.60))
    if "effective_total_position_max_pct" not in raw:
        total_cap = _to_float(raw.get("total_position_max_pct"))
        if total_cap is not None:
            merged["effective_total_position_max_pct"] = total_cap
        elif bool(raw.get("cap_tightened")):
            merged["effective_total_position_max_pct"] = hot_cap
        else:
            merged["effective_total_position_max_pct"] = default_cap
    effective = float(merged.get("effective_total_position_max_pct", default_cap))
    if "cap_tightened" not in raw:
        merged["cap_tightened"] = effective < default_cap - 1e-9
    merged["cap_tightened"] = bool(merged.get("cap_tightened"))
    merged["reason"] = "DIRECT_MACRO_CONTEXT"
    merged["lookahead_excluded_count"] = int(_to_float(raw.get("lookahead_excluded_count")) or 0)
    return merged, meaningful


def _build_l1(
    bundle: DiagnosisInputBundle,
    as_of_date: str,
    collector: EvidenceCollector,
    policy_context: Mapping[str, Any] | None = None,
) -> tuple[LayerResult, dict[str, Any]]:
    rules = load_discipline_rules()
    raw_macro = _mapping(bundle.macro_cycle)
    resolved, provided = _resolve_macro_context(bundle.macro_cycle, as_of_date, rules)

    status_raw = str(resolved.get("status", "UNKNOWN"))
    slow_zone = str(resolved.get("slow_clock_zone", "UNKNOWN"))
    slow_zone_cn = str(resolved.get("slow_clock_zone_cn", "未知"))
    dual_regime = str(resolved.get("dual_clock_regime", "UNKNOWN"))
    dual_regime_cn = str(resolved.get("dual_clock_regime_cn", "未知"))
    cap_tightened = bool(resolved.get("cap_tightened"))
    effective_cap = float(
        _to_float(resolved.get("effective_total_position_max_pct"))
        or _to_float(resolved.get("default_total_position_max_pct"))
        or 0.90
    )
    default_cap = float(_to_float(resolved.get("default_total_position_max_pct")) or 0.90)
    hot_cap = float(_to_float(resolved.get("overheated_total_position_max_pct")) or 0.60)
    erp_blunting = resolved.get("erp_blunting_flag")
    erp_blunting_label = resolved.get("erp_blunting_label")

    policy_conclusion = _first(
        raw_macro,
        "policy_conclusion",
        "policy_stance",
        "policy_decision",
        "policy_summary",
    )
    policy_signoff = _first(raw_macro, "policy_signoff", "policy_ledger", "policy_owner_signoff")
    if policy_conclusion is None and isinstance(policy_signoff, Mapping):
        policy_conclusion = _first(
            cast(Mapping[str, Any], policy_signoff), "conclusion", "stance", "decision"
        )
    policy_negative = False
    hard_policy = False
    if isinstance(policy_conclusion, str):
        cleaned_policy = policy_conclusion
        for negated in (
            "未收紧",
            "不收紧",
            "未暂停",
            "不暂停",
            "未禁止",
            "不禁止",
            "未回避",
            "未清仓",
            "无需收紧",
        ):
            cleaned_policy = cleaned_policy.replace(negated, "")
        policy_negative = any(
            token in cleaned_policy
            for token in ("禁止", "暂停", "回避", "收紧", "清仓", "严控", "风险警戒")
        )
        hard_policy = any(token in cleaned_policy for token in ("禁止", "暂停", "清仓"))
    block_new_positions = bool(raw_macro.get("block_new_positions"))
    hard_block = block_new_positions or hard_policy

    zone_upper = slow_zone.upper()
    zone_defensive = any(
        token in zone_upper for token in ("OVERHEAT", "TOP", "RISK", "RED", "TIGHT", "DEFENSIVE")
    ) or any(token in slow_zone_cn for token in ("过热", "顶部", "风险", "警戒", "防守"))
    erp_flags = bool(erp_blunting) or (
        isinstance(erp_blunting_label, str)
        and any(token in erp_blunting_label for token in ("钝化", "警戒", "顶部", "风险"))
    )
    defensive = cap_tightened or zone_defensive or erp_flags or policy_negative

    signals: list[str] = []
    warnings: list[str] = []
    unknowns: list[str] = []
    if not provided or status_raw != "OK":
        status: LayerStatus = "UNKNOWN"
        unknowns.append(
            "未提供 IDEA-007 慢时钟宏观记录，L1 天时保持 UNKNOWN，仓位上限按纪律默认值。"
        )
        summary = "宏观慢时钟数据缺失，天时层不臆测，维持默认仓位护栏。"
    else:
        signals.append(f"慢时钟状态：{slow_zone}（{slow_zone_cn}）")
        signals.append(f"2×2 双时钟状态：{dual_regime}（{dual_regime_cn}）")
        signals.append(f"建议总仓位上限：{int(round(effective_cap * 100))}%")
        if isinstance(policy_conclusion, str) and policy_conclusion:
            signals.append(f"政策台账结论：{policy_conclusion}")
        if hard_block:
            status = "BLOCK"
            warnings.append("宏观/政策台账给出禁止或暂停新开仓结论，L1 硬拦截。")
        elif defensive:
            status = "WARN"
            warnings.append(
                "慢时钟/政策处于防守或过热警戒，"
                f"总仓位上限收紧至 {int(round(effective_cap * 100))}%。"
            )
        else:
            status = "PASS"
        if not policy_conclusion and not policy_signoff:
            unknowns.append(
                "宏观政策人工签认台账未提供结论（未见 policy_conclusion/policy_signoff）。"
            )
        summary = (
            f"慢时钟 {slow_zone_cn}（{slow_zone}），双时钟 {dual_regime_cn}，"
            f"建议总仓位上限 {int(round(effective_cap * 100))}%"
            + ("，仓位护栏已收紧。" if cap_tightened else "。")
        )

    metrics: dict[str, Any] = {
        "macro_status": status_raw,
        "slow_clock_zone": slow_zone,
        "slow_clock_zone_cn": slow_zone_cn,
        "dual_clock_regime": dual_regime,
        "dual_clock_regime_cn": dual_regime_cn,
        "cap_tightened": cap_tightened,
        "effective_total_position_max_pct": round(effective_cap, 4),
        "default_total_position_max_pct": round(default_cap, 4),
        "overheated_total_position_max_pct": round(hot_cap, 4),
        "erp_blunting_flag": erp_blunting,
        "erp_blunting_label": erp_blunting_label,
        "pe_ttm": resolved.get("pe_ttm"),
        "pb": resolved.get("pb"),
        "cn_10y": resolved.get("cn_10y"),
        "erp_earnings": resolved.get("erp_earnings"),
        "rzyezb_pct": resolved.get("rzyezb_pct"),
        "fast_trend_bias": resolved.get("fast_trend_bias"),
        "cap_reason": resolved.get("cap_reason"),
        "cap_reason_cn": resolved.get("cap_reason_cn"),
        "policy_conclusion": policy_conclusion,
        "policy_signoff_provided": policy_signoff is not None,
        "selected_record_date": resolved.get("selected_record_date"),
        "lookahead_excluded_count": resolved.get("lookahead_excluded_count", 0),
        "defensive": defensive,
        "hard_block": hard_block,
    }

    evidences: list[EvidenceItem] = [
        collector.add(
            ref_id="L1.macro.slow_clock",
            label="慢时钟状态",
            value={"slow_clock_zone": slow_zone, "dual_clock_regime": dual_regime},
            source="IDEA-007/慢时钟宏观周期",
            as_of=resolved.get("selected_record_date") or as_of_date,
            note="严格按 date <= as_of_date 读取最新慢时钟记录",
        ),
        collector.add(
            ref_id="L1.macro.position_cap",
            label="建议总仓位上限",
            value={
                "effective_total_position_max_pct": round(effective_cap, 4),
                "cap_tightened": cap_tightened,
            },
            source="2×2 双时钟仓位护栏",
            as_of=as_of_date,
            note=str(resolved.get("cap_reason_cn") or ""),
        ),
    ]
    if policy_conclusion is not None:
        evidences.append(
            collector.add(
                ref_id="L1.policy.conclusion",
                label="宏观政策人工签认结论",
                value=policy_conclusion,
                source="宏观政策人工签认台账",
                as_of=as_of_date,
                note="人工签认为准，AI 不替代人工签名",
            )
        )

    theory_basis = ["IDEA-007 慢时钟理论", "2×2 双时钟仓位护栏", "宏观政策人工签认台账"]
    if policy_context is not None:
        compact_context = _compact_policy_context(policy_context)
        metrics["policy_scenarios"] = _mapping(policy_context.get("policy_scenarios"))
        metrics["policy_three_clocks"] = _mapping(policy_context.get("three_clocks"))
        metrics["macro_storyline_context"] = compact_context
        signals.extend(str(item) for item in cast(list[Any], policy_context.get("signals") or []))
        warnings.extend(str(item) for item in cast(list[Any], policy_context.get("warnings") or []))
        unknowns.extend(str(item) for item in cast(list[Any], policy_context.get("unknowns") or []))
        evidences.append(
            collector.add(
                ref_id="L1.policy.storylines",
                label="IDEA-002 M3 宏观政策原件与故事线",
                value=compact_context,
                source="IDEA-002 M3 macro_storylines 只读加载",
                as_of=as_of_date,
                note="严格三层证据隔离与 PIT；仅只读证据叠加，不覆盖慢时钟状态",
            )
        )
        evidences.append(
            collector.add(
                ref_id="L1.policy.scenarios",
                label="IDEA-010 政策三时钟与政治经济情景",
                value=metrics["policy_scenarios"],
                source="IDEA-010 deterministic policy scenario engine",
                as_of=as_of_date,
                note="情景分支概率恒为 UNCALIBRATED，不宣称必然实施",
            )
        )
        theory_basis.extend(
            ["IDEA-002 M3 宏观政策原件与故事线", "IDEA-010 政策三时钟与政治经济情景"]
        )

    layer = LayerResult(
        layer_id="L1",
        title="天时 · 宏观与政策环境",
        status=status,
        summary=summary,
        theory_basis=theory_basis,
        source_modules=[
            "research_audit.discipline_gate.build_macro_cycle_context",
            "stock_diagnosis.engine._build_l1",
        ],
        metrics=metrics,
        signals=signals,
        warnings=warnings,
        evidences=evidences,
        unknowns=unknowns,
        coverage="MACRO_CYCLE_CONTEXT" if provided else "NO_MACRO_DATA",
    )
    state: dict[str, Any] = {
        "resolved_macro": resolved,
        "effective_cap": effective_cap,
        "defensive": defensive,
        "status": status,
    }
    return layer, state


# --------------------------------------------------------------------------- #
# L2 大势 · 市场趋势与短线情绪
# --------------------------------------------------------------------------- #
def _light_color(value: Any) -> str:
    if isinstance(value, bool):
        return "GREEN" if value else "RED"
    if isinstance(value, str):
        upper = value.strip().upper()
        if any(token in upper for token in ("RED", "红灯", "红")) or "红" in value:
            return "RED"
        if any(token in upper for token in ("YELLOW", "AMBER", "黄")) or "黄" in value:
            return "YELLOW"
        if any(token in upper for token in ("GREEN", "绿")) or "绿" in value:
            return "GREEN"
        return "UNKNOWN"
    if isinstance(value, Mapping):
        inner = cast(Mapping[str, Any], value)
        for key in ("light", "color", "status", "signal", "value"):
            if key in inner:
                color = _light_color(inner[key])
                if color != "UNKNOWN":
                    return color
    return "UNKNOWN"


def _extract_lights(dashboard: Mapping[str, Any]) -> dict[str, str]:
    raw = _first(dashboard, "three_lights", "lights", "traffic_lights")
    lights: dict[str, str] = {}
    if isinstance(raw, Mapping):
        for key, value in cast(Mapping[str, Any], raw).items():
            lights[str(key)] = _light_color(value)
    elif isinstance(raw, list | tuple):
        for index, item in enumerate(cast(Sequence[Any], raw)):
            if isinstance(item, Mapping):
                row = cast(Mapping[str, Any], item)
                name = _first(row, "name", "key", "label")
                lights[str(name or f"light_{index}")] = _light_color(row)
            else:
                lights[f"light_{index}"] = _light_color(item)
    top_light = _first(dashboard, "market_light", "light", "traffic_light")
    if top_light is not None and not lights:
        lights["market"] = _light_color(top_light)
    return lights


def _extract_tradability(dashboard: Mapping[str, Any]) -> bool | str | None:
    raw = _first(dashboard, "tradable", "is_tradable", "can_trade", "tradability_ok")
    if raw is None:
        raw = dashboard.get("tradability")
    if isinstance(raw, Mapping):
        inner = cast(Mapping[str, Any], raw)
        return _extract_tradability({"tradable": _first(inner, "state", "value", "status")})
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        upper = raw.strip().upper()
        if any(token in upper for token in ("NOT_TRADABLE", "NO_TRADE", "FORBIDDEN", "FALSE")):
            return False
        if any(token in upper for token in ("CAUTION", "RESTRICT", "WATCH")):
            return "CAUTION"
        if raw.strip() in {"不可交易", "禁止交易", "不可"}:
            return False
        if raw.strip() in {"谨慎", "观察"}:
            return "CAUTION"
        if any(token in upper for token in ("TRADABLE", "TRUE", "YES", "OPEN")) or "可交易" in raw:
            return True
    return None


def _build_l2(
    bundle: DiagnosisInputBundle,
    as_of_date: str,
    collector: EvidenceCollector,
) -> tuple[LayerResult, dict[str, Any]]:
    dashboard = _mapping(bundle.market_dashboard)
    sentiment = _mapping(bundle.sentiment)
    if not sentiment:
        sentiment = _mapping(dashboard.get("sentiment"))
    has_dashboard = bool(dashboard)
    has_sentiment = bool(sentiment)

    lights = _extract_lights(dashboard)
    tradability = _extract_tradability(dashboard)
    style = _first(dashboard, "style", "market_style")
    breadth = _first(dashboard, "breadth", "advance_ratio", "up_ratio", "advance_decline")

    stage_raw = _first(sentiment, "stage", "emotion_stage", "phase", "cycle_stage", "current_stage")
    stage = str(stage_raw).strip().upper() if stage_raw is not None else "UNKNOWN"
    if stage not in _STAGE_VALUES:
        stage = "UNKNOWN"
    limit_up_count = _to_float(_first(sentiment, "limit_up_count", "zt_count", "limit_up"))
    limit_down_count = _to_float(_first(sentiment, "limit_down_count", "dt_count", "limit_down"))
    broken_board_rate = _to_float(
        _first(sentiment, "broken_board_rate", "zhaban_rate", "open_board_rate")
    )

    light_values = list(lights.values())
    red_light = "RED" in light_values
    yellow_light = "YELLOW" in light_values
    green_light = "GREEN" in light_values and not red_light and not yellow_light

    signals: list[str] = []
    warnings: list[str] = []
    unknowns: list[str] = []
    if not has_dashboard and not has_sentiment:
        status: LayerStatus = "UNKNOWN"
        unknowns.append("未提供 market_dashboard / sentiment，L2 大势与短线情绪保持 UNKNOWN。")
        summary = "大盘趋势与短线情绪数据缺失，大势层保持 UNKNOWN。"
    else:
        if lights:
            signals.append(
                "大盘三色灯："
                + "、".join(f"{key}={value}" for key, value in sorted(lights.items()))
            )
        if tradability is not None:
            label = (
                "可交易"
                if tradability is True
                else "谨慎"
                if tradability == "CAUTION"
                else "不可交易"
            )
            signals.append(f"可交易性：{label}")
        if style is not None:
            signals.append(f"市场风格：{style}")
        if stage != "UNKNOWN":
            signals.append(f"短线情绪阶段：{stage}（{_STAGE_CN.get(stage, '未知')}）")
        if limit_up_count is not None or limit_down_count is not None:
            signals.append(
                f"涨停/跌停家数：{int(limit_up_count or 0)}/{int(limit_down_count or 0)}"
            )
        if has_dashboard and not lights and tradability is None:
            unknowns.append("大盘面板缺少三色灯与可交易性字段。")
        if not has_sentiment or stage == "UNKNOWN":
            unknowns.append("短线情绪阶段未知（缺失 stage 或取值不在五阶段集合内）。")

        if red_light or tradability is False:
            status = "BLOCK"
            if red_light:
                warnings.append("大盘三色灯出现红灯，大势环境触发防守拦截。")
            if tradability is False:
                warnings.append("市场面板标记为不可交易。")
        elif yellow_light or tradability == "CAUTION" or stage in {"FREEZE", "EBB", "CLIMAX"}:
            status = "WARN"
            if yellow_light:
                warnings.append("大盘三色灯出现黄灯，仅适合谨慎观察。")
            if stage == "EBB":
                warnings.append("短线情绪处于退潮（EBB），追高回撤风险上升。")
            elif stage == "FREEZE":
                warnings.append("短线情绪处于冰点（FREEZE），等待企稳确认。")
            elif stage == "CLIMAX":
                warnings.append("短线情绪处于高潮（CLIMAX），防范一致兑现。")
        elif green_light or tradability is True:
            status = "PASS"
        elif lights or stage in _STAGE_VALUES:
            status = "WARN" if not green_light and lights else "PASS"
        else:
            status = "UNKNOWN"
            unknowns.append("大盘面板存在但无法解析出明确方向。")

        summary = (
            "三色灯 "
            f"{'红' if red_light else '黄' if yellow_light else '绿' if green_light else '未知'}，"
            f"可交易性 {tradability}，短线情绪 {stage}（{_STAGE_CN.get(stage, '未知')}）。"
        )

    metrics: dict[str, Any] = {
        "three_lights": lights,
        "red_light": red_light,
        "yellow_light": yellow_light,
        "green_light": green_light,
        "tradable": tradability,
        "style": style,
        "breadth": breadth,
        "sentiment_stage": stage,
        "sentiment_stage_cn": _STAGE_CN.get(stage, "未知"),
        "limit_up_count": None if limit_up_count is None else int(limit_up_count),
        "limit_down_count": None if limit_down_count is None else int(limit_down_count),
        "broken_board_rate": broken_board_rate,
    }

    evidences: list[EvidenceItem] = [
        collector.add(
            ref_id="L2.market.lights",
            label="大盘三色灯与可交易性",
            value={"lights": lights, "tradable": tradability, "style": style},
            source="IDEA-007/市场面板",
            as_of=as_of_date,
        ),
        collector.add(
            ref_id="L2.sentiment.stage",
            label="短线情绪阶段",
            value={"stage": stage, "stage_cn": _STAGE_CN.get(stage, "未知")},
            source="短线五阶段情绪周期",
            as_of=as_of_date,
        ),
    ]

    layer = LayerResult(
        layer_id="L2",
        title="大势 · 市场趋势与短线情绪",
        status=status,
        summary=summary,
        theory_basis=["IDEA-007 快时钟三色灯/宽度/风格", "短线五阶段情绪周期"],
        source_modules=[
            "stock_diagnosis.engine._build_l2",
            "short_term.sentiment_cycle",
        ],
        metrics=metrics,
        signals=signals,
        warnings=warnings,
        evidences=evidences,
        unknowns=unknowns,
        coverage="DASHBOARD_AND_SENTIMENT"
        if has_dashboard and has_sentiment
        else "PARTIAL_DASHBOARD"
        if has_dashboard or has_sentiment
        else "NO_MARKET_DATA",
    )
    state: dict[str, Any] = {
        "status": status,
        "red_light": red_light,
        "sentiment_stage": stage,
        "tradable": tradability,
    }
    return layer, state


# --------------------------------------------------------------------------- #
# L3 地利 · 行业、概念与主线定位
# --------------------------------------------------------------------------- #
def _block_names(blocks: Sequence[Any] | None) -> list[str]:
    names: list[str] = []
    if not blocks:
        return names
    for item in blocks:
        if isinstance(item, str):
            if item.strip():
                names.append(item.strip())
        elif isinstance(item, Mapping):
            row = cast(Mapping[str, Any], item)
            name = _first(row, "name", "block_name", "concept", "board_name", "industry")
            if name is None:
                name = row.get("code")
            if name is not None and str(name).strip():
                names.append(str(name).strip())
    return list(dict.fromkeys(names))


def _find_mainline_hit(
    scan: Mapping[str, Any] | None, code: str, canonical: str
) -> dict[str, Any] | None:
    if not scan:
        return None
    rows: list[Mapping[str, Any]] = []
    for key in ("hits", "matches", "entries", "records", "results"):
        block = scan.get(key)
        if isinstance(block, list):
            for item in block:
                if isinstance(item, Mapping):
                    rows.append(cast(Mapping[str, Any], item))
    stocks = scan.get("stocks")
    if isinstance(stocks, Mapping):
        mapping = cast(Mapping[str, Any], stocks)
        for key in (code, canonical):
            if key in mapping and isinstance(mapping[key], Mapping):
                rows.append(cast(Mapping[str, Any], mapping[key]))
    elif isinstance(stocks, list):
        for item in stocks:
            if isinstance(item, Mapping):
                rows.append(cast(Mapping[str, Any], item))
    if isinstance(scan.get("entries"), Mapping):
        mapping = cast(Mapping[str, Any], scan["entries"])
        for key in (code, canonical):
            if key in mapping and isinstance(mapping[key], Mapping):
                rows.append(cast(Mapping[str, Any], mapping[key]))
    for key in (code, canonical):
        candidate = scan.get(key)
        if isinstance(candidate, Mapping):
            rows.append(cast(Mapping[str, Any], candidate))
    if _first(scan, "role", "mainline_role") is not None:
        rows.append(scan)

    code_set = {code, canonical}
    for row in rows:
        row_code = str(_first(row, "code", "stock_code", "symbol", default=""))
        row_canonical = str(_first(row, "canonical", "symbol", default=""))
        if row_code in code_set or row_canonical in code_set or row is scan:
            return dict(row)
    return None


def _role_class(role: str | None) -> str:
    if not role:
        return "UNKNOWN"
    text = str(role).strip().upper()
    if (
        role.strip().startswith("龙一")
        or "龙头" in role
        or "DRAGON_ONE" in text
        or "LEADER" in text
    ):
        return "DRAGON_ONE"
    if "中军" in role or "CORE" in text:
        return "CORE"
    if role.strip().startswith("龙二") or "DRAGON_TWO" in text:
        return "DRAGON_TWO"
    if any(token in role for token in ("后排", "跟风", "补涨", "杂毛")) or "TAIL" in text:
        return "TAIL"
    return "OTHER"


def _radar_rows(radar: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not radar:
        return []
    rows: list[dict[str, Any]] = []
    for key in ("industries", "rankings", "ranking", "sectors", "rows", "items", "list"):
        block = radar.get(key)
        if isinstance(block, list):
            for item in block:
                if isinstance(item, Mapping):
                    rows.append(dict(cast(Mapping[str, Any], item)))
                elif isinstance(item, str):
                    rows.append({"name": item})
    if not rows:
        for key, value in radar.items():
            if isinstance(value, Mapping):
                row = dict(cast(Mapping[str, Any], value))
                row.setdefault("name", key)
                rows.append(row)
    return rows


def _find_sector_row(
    radar: Mapping[str, Any] | None, industry: str | None, code: str
) -> tuple[dict[str, Any] | None, int]:
    rows = _radar_rows(radar)
    if not rows:
        return None, 0
    for row in rows:
        row_code = str(_first(row, "stock_code", "code", default=""))
        if row_code and row_code == code:
            return row, len(rows)
    if industry:
        for row in rows:
            name = _first(row, "name", "industry", "sector", "industry_name")
            if name is not None and str(name).strip() == industry.strip():
                return row, len(rows)
        if radar is not None:
            direct = radar.get(industry)
            if isinstance(direct, Mapping):
                return dict(cast(Mapping[str, Any], direct)), len(rows)
    return None, len(rows)


def _find_supply_row(
    supply: Mapping[str, Any] | None, industry: str | None
) -> tuple[dict[str, Any] | None, str]:
    if not supply:
        return None, "NOT_COVERED_YET"
    if industry:
        for key in ("industries", "covered", "by_industry", "supply"):
            block = supply.get(key)
            if isinstance(block, Mapping):
                mapping = cast(Mapping[str, Any], block)
                if industry in mapping:
                    value = mapping[industry]
                    row = dict(cast(Mapping[str, Any], value)) if isinstance(value, Mapping) else {}
                    return row, "COVERED"
        direct = supply.get(industry)
        if isinstance(direct, Mapping):
            return dict(cast(Mapping[str, Any], direct)), "COVERED"
        covered = supply.get("covered_industries")
        if isinstance(covered, list) and industry in covered:
            return {"covered": True}, "COVERED"
    return None, "NOT_COVERED_YET"


def _collect_theme_targets(bundle: DiagnosisInputBundle) -> list[str]:
    targets: list[str] = list(_block_names(bundle.matched_blocks))
    scan = _mapping(bundle.mainline_scan)
    for key in ("mainlines", "themes", "hits", "entries", "records", "matches"):
        block = scan.get(key)
        if isinstance(block, list):
            for item in block:
                if isinstance(item, Mapping):
                    row = cast(Mapping[str, Any], item)
                    name = _first(row, "mainline", "theme", "name", "sector", "board", "concept")
                    if name is not None and str(name).strip():
                        targets.append(str(name).strip())
                elif isinstance(item, str) and item.strip():
                    targets.append(item.strip())
    radar = _mapping(bundle.sector_radar)
    for key in ("hot_industries", "top", "top_industries"):
        block = radar.get(key)
        if isinstance(block, list):
            for item in block:
                if isinstance(item, Mapping):
                    name = _first(cast(Mapping[str, Any], item), "name", "industry", "sector")
                else:
                    name = item
                if name is not None and str(name).strip():
                    targets.append(str(name).strip())
    for row in _radar_rows(radar):
        rank = _to_float(_first(row, "rank", "ranking", "position"))
        name = _first(row, "name", "industry", "sector", "industry_name")
        if name is not None and (rank is None or rank <= 10):
            targets.append(str(name).strip())
    return list(dict.fromkeys(targets))


def _build_l3(
    bundle: DiagnosisInputBundle,
    asset_type: AssetType,
    as_of_date: str,
    collector: EvidenceCollector,
    *,
    code: str,
    name: str,
    policy_context: Mapping[str, Any] | None = None,
) -> tuple[LayerResult, dict[str, Any]]:
    quote = _mapping(bundle.quote_snapshot)
    industry_raw = _first(quote, "industry", "sector", "industry_name")
    if industry_raw is None:
        industry_raw = _first(
            _mapping(bundle.screening_v4_stock), "industry", "sector", "industry_name"
        )
    industry_explicit = str(industry_raw).strip() if industry_raw is not None else None
    industry = industry_explicit
    ondemand = _mapping(bundle.ondemand_f10)
    profile = _mapping(ondemand.get("company_profile"))
    em2016_raw = _first(profile, "em2016", "EM2016")
    em2016 = str(em2016_raw).strip() if em2016_raw is not None else None
    tdx_industry_mapped: str | None = None
    pilot_supply_industry: str | None = None
    if profile:
        tdx_industry_mapped, pilot_supply_industry = map_em2016_to_tdx30(em2016)
        if tdx_industry_mapped is None:
            mapped_fallback = profile.get("tdx30_industry")
            if isinstance(mapped_fallback, str) and mapped_fallback.strip():
                tdx_industry_mapped = mapped_fallback.strip()
        if pilot_supply_industry is None:
            pilot_fallback = profile.get("pilot_supply_industry")
            if isinstance(pilot_fallback, str) and pilot_fallback.strip():
                pilot_supply_industry = pilot_fallback.strip()
        if not industry and tdx_industry_mapped:
            industry = tdx_industry_mapped
    industry_source: str | None
    if industry_explicit:
        industry_source = "EXPLICIT"
    elif industry:
        industry_source = "ONDEMAND_F10_EM2016_MAP"
    else:
        industry_source = None
    profile_summary: dict[str, Any] | None = None
    top_products: list[dict[str, Any]] = []
    if profile:
        main_biz_raw = _first(profile, "main_business", "MAIN_BUSINESS")
        main_biz = str(main_biz_raw).strip() if main_biz_raw is not None else ""
        profile_summary = {
            "org_name": _first(profile, "org_name", "ORG_NAME"),
            "em2016": em2016,
            "industry_csrc1": _first(profile, "industry_csrc1", "INDUSTRYCSRC1"),
            "province": _first(profile, "province", "PROVINCE"),
            "listing_date": _first(profile, "listing_date", "LISTING_DATE"),
            "reg_capital": profile.get("reg_capital"),
            "main_business_summary": main_biz[:200],
            "tdx30_industry_mapped": tdx_industry_mapped,
            "pilot_supply_industry": pilot_supply_industry,
        }
        main_business_map = _mapping(ondemand.get("main_business"))
        top_products = top_main_products(main_business_map, limit=5)
        commentary_raw = main_business_map.get("latest_commentary_text")
        if isinstance(commentary_raw, str) and commentary_raw.strip():
            profile_summary["latest_commentary_summary"] = commentary_raw.strip()[:200]

    signals: list[str] = []
    warnings: list[str] = []
    unknowns: list[str] = []

    if asset_type == "ETF":
        classification = classify_etf_category(code, name or str(_first(quote, "name", default="")))
        category = str(classification.get("category", "BROAD_INDEX"))
        category_cn = str(classification.get("category_cn", category))
        settlement_rule = str(classification.get("settlement_rule", "T+1"))
        theme_tags = [str(tag) for tag in cast(list[Any], classification.get("theme_tags", []))]
        targets = _collect_theme_targets(bundle)
        keywords = [category_cn, *theme_tags, name]
        matched_targets = sorted(
            {
                target
                for target in targets
                for keyword in keywords
                if keyword and len(keyword) >= 2 and (keyword in target or target in keyword)
            }
        )
        has_match_data = bool(targets)
        matched = bool(matched_targets)
        if matched:
            signals.append(f"ETF 匹配主线/行业雷达：{'、'.join(matched_targets[:5])}")
        signals.append(f"ETF 分类：{category_cn}（{category}），交易结算属性 {settlement_rule}")
        if has_match_data and not matched:
            status: LayerStatus = "WARN"
            warnings.append("ETF 未匹配到当前主线或行业雷达强势方向。")
            unknowns.append("ETF 与主线/行业雷达未形成共振。")
        elif has_match_data:
            status = "PASS"
        else:
            status = "PASS"
            unknowns.append("未提供主线/行业雷达数据，ETF 仅完成分类与交易属性识别。")
        metrics: dict[str, Any] = {
            "etf_category": category,
            "etf_category_cn": category_cn,
            "settlement_rule": settlement_rule,
            "theme_tags": theme_tags,
            "mainline_or_radar_match": matched,
            "matched_targets": matched_targets,
            "mainline_roles": "N/A (ETF)",
        }
        evidences = [
            collector.add(
                ref_id="L3.etf.classification",
                label="ETF 5 大类分类与结算属性",
                value={
                    "category": category,
                    "category_cn": category_cn,
                    "settlement_rule": settlement_rule,
                    "theme_tags": theme_tags,
                },
                source="shadow_lab.etf_universe.classify_etf_category",
                as_of=as_of_date,
            )
        ]
        summary = f"ETF 归类为 {category_cn}（{category}），结算属性 {settlement_rule}，" + (
            f"匹配主线/行业标签：{'、'.join(matched_targets[:5])}。"
            if matched
            else "暂未匹配主线共振。"
        )
        layer = LayerResult(
            layer_id="L3",
            title="地利 · 行业、概念与主线定位",
            status=status,
            summary=summary,
            theory_basis=["IDEA-006 板块七阶段生命周期/30行业轮动", "主线雷达双共振与集团军角色"],
            source_modules=[
                "shadow_lab.etf_universe.classify_etf_category",
                "stock_diagnosis.engine._build_l3",
            ],
            metrics=metrics,
            signals=signals,
            warnings=warnings,
            evidences=evidences,
            unknowns=unknowns,
            coverage="ETF_CLASSIFICATION_AND_RADAR",
        )
        layer = _apply_l3_policy_overlay(layer, policy_context, as_of_date, collector)
        return layer, {
            "etf_category": category,
            "etf_settlement_rule": settlement_rule,
            "mainline_hit": matched,
        }

    # STOCK path
    block_names = _block_names(bundle.matched_blocks)
    mainline_hit = _find_mainline_hit(bundle.mainline_scan, code, bundle.canonical or code)
    role_raw: str | None = None
    mainline_name: str | None = None
    if mainline_hit is not None:
        role_value = _first(mainline_hit, "role", "group_role", "mainline_role", "tier", "position")
        role_raw = str(role_value).strip() if role_value is not None else None
        name_value = _first(mainline_hit, "mainline", "theme", "sector", "name", "board", "concept")
        mainline_name = str(name_value).strip() if name_value is not None else None
    role_class = _role_class(role_raw)
    mainline_hit_flag = mainline_hit is not None

    sector_row, sector_total = _find_sector_row(bundle.sector_radar, industry, code)
    sector_rank = (
        _to_float(_first(sector_row, "rank", "ranking", "position")) if sector_row else None
    )
    sector_stage = (
        _first(sector_row, "stage", "lifecycle_stage", "cycle_stage", "phase")
        if sector_row
        else None
    )
    sector_score = _to_float(_first(sector_row, "score", "strength")) if sector_row else None
    supply_industry = industry
    supply_row, supply_status = _find_supply_row(bundle.industry_supply, supply_industry)
    if (
        supply_status != "COVERED"
        and pilot_supply_industry
        and pilot_supply_industry != supply_industry
    ):
        pilot_row, pilot_status = _find_supply_row(bundle.industry_supply, pilot_supply_industry)
        if pilot_status == "COVERED":
            supply_row, supply_status = pilot_row, pilot_status
            supply_industry = pilot_supply_industry

    positives: list[str] = []
    negatives: list[str] = []
    if profile:
        if tdx_industry_mapped:
            pilot_text = (
                f"，4 试点供需行业 {pilot_supply_industry}" if pilot_supply_industry else ""
            )
            signals.append(
                f"按需 F10 公司画像：东财三级行业 {em2016 or '未知'} → 30 行业 "
                f"{tdx_industry_mapped}{pilot_text}"
            )
        else:
            signals.append(
                f"按需 F10 公司画像：东财三级行业 {em2016 or '未知'}"
                "（EM2016_TO_TDX30_V1 未映射，不猜测）"
            )
        if profile_summary and profile_summary.get("main_business_summary"):
            signals.append(f"主营业务摘要：{str(profile_summary['main_business_summary'])[:60]}")
        if top_products:
            parts: list[str] = []
            for item in top_products:
                ratio_value = item.get("ratio")
                ratio_text = f"{ratio_value}%" if ratio_value is not None else "占比未知"
                parts.append(f"{item.get('item_name')}({ratio_text})")
            signals.append("主营产品前5：" + "、".join(parts))
    if block_names:
        signals.append(f"命中概念/板块：{'、'.join(block_names[:8])}")
        positives.append("BLOCKS_MATCHED")
    if mainline_hit_flag:
        signals.append(f"主线命中：{mainline_name or '主线'}，集团军角色 {role_raw or '未标注'}")
        if role_class in {"DRAGON_ONE", "CORE", "DRAGON_TWO"}:
            positives.append(f"MAINLINE_{role_class}")
        elif role_class == "TAIL":
            negatives.append("MAINLINE_TAIL_ROLE")
            warnings.append("主线角色为后排/跟风，缺乏集团军核心地位。")
        else:
            positives.append("MAINLINE_HIT")
    elif bundle.mainline_scan:
        negatives.append("MAINLINE_MISS")
        warnings.append("未命中当前主线扫描（无主线共振）。")
        signals.append("主线扫描未命中该标的。")
    else:
        unknowns.append("未提供 mainline_scan，无法判断主线命中与龙一/中军/龙二/后排角色。")

    if sector_row is not None:
        if sector_rank is not None:
            signals.append(
                f"所属行业 {industry or _first(sector_row, 'name', default='未知')} "
                f"排名 {int(sector_rank)}/{sector_total or 30}"
            )
            if sector_rank <= 10:
                positives.append("SECTOR_TOP10")
            elif sector_rank > 20:
                negatives.append("SECTOR_WEAK_RANK")
                warnings.append(f"所属 30 行业排名靠后（{int(sector_rank)}），行业轮动偏弱。")
        if sector_stage is not None:
            signals.append(f"板块生命周期阶段：{sector_stage}")
            stage_text = str(sector_stage)
            if any(token in stage_text for token in ("退潮", "衰退", "下行", "EBB", "DECLINE")):
                negatives.append("SECTOR_EBB")
                warnings.append(f"板块生命周期处于 {stage_text}，需防范轮动退潮。")
        if sector_score is not None:
            signals.append(f"板块强度评分：{sector_score}")
    else:
        if bundle.sector_radar:
            unknowns.append("行业雷达未找到该股所属行业的排名或生命周期数据。")
        else:
            unknowns.append("未提供 sector_radar，无法评估 30 行业轮动排名与板块七阶段。")

    if supply_status == "COVERED":
        signals.append(f"产业供需三段论覆盖：{industry or '所属行业'}")
        positives.append("SUPPLY_COVERED")
    else:
        unknowns.append(f"产业供需三段论覆盖状态：{supply_status}（仅 4 试点行业）。")

    if not bundle.sector_radar and not bundle.mainline_scan and not block_names:
        status = "UNKNOWN"
        summary = "未提供行业/概念/主线数据，地利层保持 UNKNOWN。"
    elif negatives:
        status = "WARN"
        summary = (
            f"板块概念 {len(block_names)} 个；主线角色 {role_raw or '未命中'}；"
            f"行业排名 {sector_rank if sector_rank is not None else '未知'}；存在板块/主线偏弱项。"
        )
    elif positives:
        status = "PASS"
        summary = (
            f"板块概念 {len(block_names)} 个；主线角色 {role_raw or '未命中'}；"
            f"行业排名 {sector_rank if sector_rank is not None else '未知'}；"
            f"产业供需 {supply_status}。"
        )
    else:
        status = "WARN"
        warnings.append("地利层数据存在但未形成明确主线或板块共振。")
        summary = "地利层信息有限，未形成明确主线/板块共振。"

    metrics = {
        "matched_blocks": block_names,
        "mainline_hit": mainline_hit_flag,
        "mainline_name": mainline_name,
        "mainline_role": role_raw,
        "mainline_role_class": role_class,
        "industry": industry,
        "industry_source": industry_source,
        "em2016": em2016,
        "tdx30_industry_mapped": tdx_industry_mapped,
        "pilot_supply_industry": pilot_supply_industry,
        "sector_rank": sector_rank,
        "sector_total": sector_total or (30 if sector_row is not None else None),
        "sector_stage": sector_stage,
        "sector_score": sector_score,
        "industry_supply_status": supply_status,
        "industry_supply_industry": supply_industry,
        "industry_supply": supply_row,
        "company_profile": profile_summary,
        "main_business_top_products": top_products,
    }
    evidences = [
        collector.add(
            ref_id="L3.stock.blocks",
            label="命中概念/板块列表",
            value=block_names,
            source="matched_blocks",
            as_of=as_of_date,
        ),
        collector.add(
            ref_id="L3.stock.mainline",
            label="主线命中与集团军角色",
            value={
                "hit": mainline_hit_flag,
                "mainline": mainline_name,
                "role": role_raw,
                "role_class": role_class,
            },
            source="主线雷达双共振与集团军角色",
            as_of=as_of_date,
        ),
        collector.add(
            ref_id="L3.stock.sector",
            label="30 行业排名与板块生命周期",
            value={
                "industry": industry,
                "rank": sector_rank,
                "total": sector_total or (30 if sector_row is not None else None),
                "stage": sector_stage,
                "score": sector_score,
            },
            source="IDEA-006 板块七阶段生命周期/30行业轮动",
            as_of=as_of_date,
        ),
        collector.add(
            ref_id="L3.stock.industry_supply",
            label="产业供需三段论覆盖状态",
            value={"status": supply_status, "industry": industry, "detail": supply_row},
            source="IDEA-006 产业供需三段论",
            as_of=as_of_date,
            note="非 4 试点行业诚实标 NOT_COVERED_YET",
        ),
    ]
    if profile:
        evidences.append(
            collector.add(
                ref_id="L3.stock.company_profile",
                label="按需 F10 公司画像与主营构成",
                value={
                    "company_profile": profile_summary,
                    "main_business_top_products": top_products,
                },
                source="eastmoney.f10 (RPT_F10_BASIC_ORGINFO + emweb BusinessAnalysis)",
                as_of=as_of_date,
                note="EM2016_TO_TDX30_V1 显式映射；未映射返回 None，不猜测",
            )
        )
    layer = LayerResult(
        layer_id="L3",
        title="地利 · 行业、概念与主线定位",
        status=status,
        summary=summary,
        theory_basis=[
            "IDEA-006 板块七阶段生命周期/30行业轮动/产业供需三段论",
            "主线雷达双共振与集团军角色",
        ],
        source_modules=["stock_diagnosis.engine._build_l3", "mainline_radar"],
        metrics=metrics,
        signals=signals,
        warnings=warnings,
        evidences=evidences,
        unknowns=unknowns,
        coverage="MAINLINE_AND_SECTOR"
        if (bundle.sector_radar or bundle.mainline_scan)
        else "PARTIAL",
    )
    layer = _apply_l3_policy_overlay(layer, policy_context, as_of_date, collector)
    return layer, {
        "mainline_hit": mainline_hit_flag,
        "mainline_role_class": role_class,
        "sector_rank": sector_rank,
    }


# --------------------------------------------------------------------------- #
# L4 基本面与估值预期差 / ETF 结构与流动性体检
# --------------------------------------------------------------------------- #
_L4_FINANCIAL_TRAP_CODES: frozenset[str] = frozenset(
    {
        "CONSECUTIVE_ADJUSTED_LOSS",
        "SEVERE_CASHFLOW_DIVERGENCE",
        "PERSISTENT_CASHFLOW_DIVERGENCE",
        "BANK_HIGH_RISK",
    }
)


def _format_flag(flag: Mapping[str, Any], prefix: str) -> str:
    label = str(flag.get("label") or flag.get("code") or "风险")
    detail = str(flag.get("detail") or "")
    return f"{prefix}{label}：{detail}" if detail else f"{prefix}{label}"


def _ondemand_reverse_block(ondemand_result: Mapping[str, Any]) -> dict[str, Any]:
    rv = _mapping(ondemand_result.get("reverse_valuation"))
    branch_a = _mapping(rv.get("branch_a"))
    branch_b = _mapping(rv.get("branch_b"))
    return {
        "branch_a_status": str(branch_a.get("status") or "NOT_TESTABLE"),
        "branch_a_note": "IDEA-005 反向估值 Branch A 始终标 NOT_TESTABLE（未校准/不可测）",
        "branch_a": branch_a,
        "branch_b_status": str(branch_b.get("status") or "UNKNOWN"),
        "branch_b": branch_b,
        "feasible_band": branch_b.get("implied_g5_range"),
        "detail": branch_b,
    }


def _append_ondemand_messages(
    ondemand_result: Mapping[str, Any],
    *,
    signals: list[str],
    warnings: list[str],
    unknowns: list[str],
) -> None:
    fm = _mapping(ondemand_result.get("metrics"))
    signals.append(
        f"按需 F10 最新合规期 {fm.get('report_date') or '未知'}："
        f"营收 {fm.get('revenue')}，归母净利 {fm.get('parent_net_profit')}，"
        f"PE(TTM) {fm.get('pe_ttm')}，PB {fm.get('pb')}"
    )
    if fm.get("goodwill_status") == "NO_GOODWILL_OR_NOT_DISCLOSED":
        signals.append("商誉字段缺失或未披露（NO_GOODWILL_OR_NOT_DISCLOSED，绝不补 0）")
    elif fm.get("goodwill_to_equity_ratio") is not None:
        ratio = _to_float(fm.get("goodwill_to_equity_ratio"))
        if ratio is not None:
            signals.append(f"商誉/净资产 {ratio * 100:.2f}%")
    if fm.get("cash_quality_status") == "BANK_EXEMPT":
        signals.append("银行/非银金融：资产负债率/毛利率/现金含金量按 IDEA-001 规则豁免")
    for flag in cast(list[Any], ondemand_result.get("red_flags") or []):
        if isinstance(flag, Mapping):
            warnings.append(_format_flag(cast(Mapping[str, Any], flag), "财报排雷红旗："))
    for flag in cast(list[Any], ondemand_result.get("warnings") or []):
        if isinstance(flag, Mapping):
            warnings.append(_format_flag(cast(Mapping[str, Any], flag), "财报排雷黄旗："))
    for flag in cast(list[Any], ondemand_result.get("positives") or []):
        if isinstance(flag, Mapping):
            signals.append(_format_flag(cast(Mapping[str, Any], flag), "财报正向："))
    for note in cast(list[Any], ondemand_result.get("notes") or []):
        unknowns.append(str(note))


def _build_l4_stock(
    bundle: DiagnosisInputBundle,
    as_of_date: str,
    collector: EvidenceCollector,
    *,
    code: str,
    name: str,
    bars: Sequence[Mapping[str, Any]] = (),
    expectation_v2_block: Mapping[str, Any] | None = None,
) -> tuple[LayerResult, dict[str, Any]]:
    s4 = _mapping(bundle.screening_v4_stock)
    vstock = _mapping(bundle.valuation_stock)
    quote = _mapping(bundle.quote_snapshot)
    deep = bool(s4) or bool(vstock)
    ondemand = _mapping(bundle.ondemand_f10)

    signals: list[str] = []
    warnings: list[str] = []
    unknowns: list[str] = []

    ondemand_result: dict[str, Any] | None = None
    ondemand_error: str | None = None
    if ondemand:
        last_close_hint = _to_float(bars[-1].get("close")) if bars else None
        if last_close_hint is None:
            last_close_hint = _to_float(_first(quote, "close", "last_close", "price", "raw_close"))
        try:
            ondemand_result = evaluate_ondemand_fundamentals(
                ondemand,
                as_of_date=as_of_date,
                last_close=last_close_hint,
                daily_bars=bars,
            )
        except Exception as exc:  # noqa: BLE001 - defensive degradation
            ondemand_error = f"{type(exc).__name__}: {exc}"
            ondemand_result = None
    if ondemand_error:
        unknowns.append(f"按需 F10 财报评估降级：{ondemand_error}")

    if deep:
        v3_quadrant = _first(s4, "v3_quadrant", "quadrant") or _first(
            vstock, "v3_quadrant", "quadrant"
        )
        buy_checklist = _first(s4, "buy_checklist") or _first(vstock, "buy_checklist")
        five_dim = _first(s4, "five_dim_resonance") or _first(vstock, "five_dim_resonance")
        earnings_gaps = _first(s4, "earnings_gaps", "expectation_gaps") or _first(
            vstock, "earnings_gaps", "expectation_gaps"
        )
        crash_resilience = _first(s4, "crash_resilience") or _first(vstock, "crash_resilience")
        valuation_raw = _first(vstock, "valuation") or _first(s4, "valuation")
        if isinstance(valuation_raw, Mapping):
            valuation_block: Any = dict(cast(Mapping[str, Any], valuation_raw))
        elif vstock:
            valuation_block = {
                key: vstock[key]
                for key in ("pe_ttm", "pb", "peg", "market_cap", "raw_close", "price")
                if key in vstock
            }
        else:
            valuation_block = _first(s4, "valuation")

        reverse_raw = _first(
            s4, "reverse_valuation", "valuation_band", "expectation_band"
        ) or _first(vstock, "reverse_valuation", "valuation_band", "expectation_band")
        reverse_block: dict[str, Any] = {
            "branch_a_status": "NOT_TESTABLE",
            "branch_a_note": "IDEA-005 反向估值 Branch A 始终标 NOT_TESTABLE（未校准/不可测）",
            "branch_b_status": "NOT_PROVIDED",
            "feasible_band": None,
        }
        if isinstance(reverse_raw, Mapping):
            reverse_map = cast(Mapping[str, Any], reverse_raw)
            reverse_block["branch_b_status"] = (
                _first(reverse_map, "branch_b_status", "status") or "PROVIDED"
            )
            reverse_block["feasible_band"] = _first(
                reverse_map, "feasible_band", "implied_g5_range", "band"
            )
            reverse_block["detail"] = dict(reverse_map)
        elif reverse_raw is not None:
            reverse_block["branch_b_status"] = "PROVIDED"
            reverse_block["feasible_band"] = reverse_raw

        guards = _mapping(s4.get("valuation_guards")) or _mapping(vstock.get("valuation_guards"))
        st_flag = ("ST" in name.upper()) or bool(
            s4.get("st_redline_reject") or guards.get("st_redline_reject")
        )
        low_pe_trap = bool(guards.get("low_pe_declining_trap") or s4.get("low_pe_declining_trap"))
        small_cap_loss = bool(
            guards.get("small_cap_loss_red_flag") or s4.get("small_cap_loss_red_flag")
        )
        ch4_flags = list(cast(list[Any], guards.get("ch4_flags") or s4.get("ch4_flags") or []))

        quadrant_text = str(v3_quadrant).upper() if v3_quadrant is not None else None
        quadrant_bad = quadrant_text is not None and any(
            token in quadrant_text for token in ("AVOID", "D", "RISK", "排雷", "回避")
        )
        checklist_fail = False
        if isinstance(buy_checklist, Mapping):
            checklist_map = cast(Mapping[str, Any], buy_checklist)
            fail_count = _to_float(checklist_map.get("fail_count"))
            tier = str(_first(checklist_map, "tier", "status", default="")).upper()
            checklist_fail = bool(
                (fail_count is not None and fail_count > 0) or tier in {"D", "FAIL"}
            )

        if v3_quadrant is not None:
            signals.append(f"V4 排雷象限：{v3_quadrant}")
        if isinstance(buy_checklist, Mapping):
            bmap = cast(Mapping[str, Any], buy_checklist)
            signals.append(
                f"买入清单：tier={_first(bmap, 'tier', 'status', default='未知')}，"
                f"pass={bmap.get('pass_count')}，fail={bmap.get('fail_count')}"
            )
        if isinstance(five_dim, Mapping):
            fmap = cast(Mapping[str, Any], five_dim)
            signals.append(f"五维共振：{_first(fmap, 'verdict', 'status', default='已提供')}")
        if earnings_gaps is not None:
            gap_count = len(earnings_gaps) if isinstance(earnings_gaps, list) else None
            signals.append(f"预期差事件：{gap_count if gap_count is not None else '已提供'}")
        if isinstance(crash_resilience, Mapping):
            cmap = cast(Mapping[str, Any], crash_resilience)
            signals.append(f"抗跌体检：{_first(cmap, 'status', 'verdict', default='已提供')}")

        if st_flag:
            status: LayerStatus = "BLOCK"
            warnings.append("标的名称或排雷标记触发 ST 硬拦截。")
        elif low_pe_trap or small_cap_loss or ch4_flags or quadrant_bad or checklist_fail:
            status = "WARN"
            if low_pe_trap:
                warnings.append("低 PE 衰退陷阱标记为真。")
            if small_cap_loss:
                warnings.append("小市值亏损红旗标记为真。")
            if ch4_flags:
                warnings.append(f"Ch4 排雷标记：{ch4_flags}")
            if quadrant_bad:
                warnings.append(f"V4 排雷象限偏弱：{v3_quadrant}")
            if checklist_fail:
                warnings.append("V4 买入清单存在未通过项或 tier 偏低。")
        else:
            status = "PASS"

        if ondemand_result is not None:
            if reverse_block["branch_b_status"] == "NOT_PROVIDED":
                od_reverse = _ondemand_reverse_block(ondemand_result)
                reverse_block["branch_b_status"] = od_reverse["branch_b_status"]
                reverse_block["feasible_band"] = od_reverse["feasible_band"]
                reverse_block["detail"] = od_reverse["detail"]
                reverse_block["branch_b"] = od_reverse["branch_b"]
            od_status = str(ondemand_result.get("status") or "UNKNOWN")
            if od_status == "BLOCK":
                status = "BLOCK"
                warnings.append("按需 F10 财报深度排雷触发拦截。")
            elif od_status == "WARN" and status == "PASS":
                status = "WARN"
            _append_ondemand_messages(
                ondemand_result, signals=signals, warnings=warnings, unknowns=unknowns
            )
            signals.append("深度池已叠加按需 F10 补充体检（主营构成/商誉/反向估值 Branch B）。")

        for label, value in (
            ("v3_quadrant", v3_quadrant),
            ("buy_checklist", buy_checklist),
            ("five_dim_resonance", five_dim),
            ("earnings_gaps", earnings_gaps),
            ("crash_resilience", crash_resilience),
            ("valuation", valuation_block),
        ):
            if value is None:
                unknowns.append(f"深度池缺少 {label} 数据。")
        if reverse_block["branch_b_status"] == "NOT_PROVIDED":
            unknowns.append("IDEA-005 反向估值 Branch B 未提供（Branch A 固定 NOT_TESTABLE）。")

        coverage = "DEEP_POOL_V4_ZONE"
        summary = (
            f"深度池覆盖：V4 象限 {v3_quadrant or '未知'}，买入清单 "
            f"{'已提供' if buy_checklist else '缺失'}，"
            f"五维共振 {'已提供' if five_dim else '缺失'}，"
            f"反向估值 Branch A=NOT_TESTABLE。"
        )
    else:
        pe = _first(quote, "pe_ttm", "pe", "pe_ratio")
        pb = _first(quote, "pb", "pb_ratio")
        market_cap = _first(quote, "market_cap", "total_market_cap", "total_mv")
        turnover = _first(quote, "turnover_rate", "turnover")
        has_quote_valuation = any(value is not None for value in (pe, pb, market_cap, turnover))
        v3_quadrant = None
        buy_checklist = None
        five_dim = None
        earnings_gaps = None
        crash_resilience = None
        valuation_block = {
            "pe_ttm": pe,
            "pb": pb,
            "market_cap": market_cap,
            "turnover_rate": turnover,
        }
        reverse_block = {
            "branch_a_status": "NOT_TESTABLE",
            "branch_a_note": "IDEA-005 反向估值 Branch A 始终标 NOT_TESTABLE（未校准/不可测）",
            "branch_b_status": "NOT_PROVIDED",
            "feasible_band": None,
        }
        ondemand_full = ondemand_result is not None and bool(
            ondemand_result.get("has_pit_financials")
        )
        if ondemand_full and ondemand_result is not None:
            fm = _mapping(ondemand_result.get("metrics"))
            pe_val = fm.get("pe_ttm")
            pb_val = fm.get("pb")
            mc_val = (
                fm.get("market_cap")
                if fm.get("market_cap") is not None
                else _first(quote, "market_cap", "total_market_cap", "total_mv")
            )
            valuation_block = {
                "pe_ttm": pe_val,
                "pb": pb_val,
                "market_cap": mc_val,
                "turnover_rate": turnover,
                "pe_status": fm.get("pe_status"),
                "pb_status": fm.get("pb_status"),
                "source": "ONDEMAND_F10",
            }
            reverse_block = _ondemand_reverse_block(ondemand_result)
            od_status = str(ondemand_result.get("status") or "UNKNOWN")
            status = (
                cast(LayerStatus, od_status) if od_status in {"PASS", "WARN", "BLOCK"} else "WARN"
            )
            coverage = "ONDEMAND_F10_FULL"
            _append_ondemand_messages(
                ondemand_result, signals=signals, warnings=warnings, unknowns=unknowns
            )
            unknowns.append("非 34 股深度池，已由按需 F10 财报补齐（ONDEMAND_F10_FULL）。")
            unknowns.append(
                "IDEA-005 反向估值 Branch A 外部一致预期恒为 "
                "NOT_TESTABLE / NO_FREE_HISTORICAL_CONSENSUS。"
            )
            signals.append(
                f"确定性估值：PE(TTM)={pe_val if pe_val is not None else '未知'}，"
                f"PB={pb_val if pb_val is not None else '未知'}，"
                f"市值={mc_val if mc_val is not None else '未知'}"
            )
            summary = (
                f"按需 F10 覆盖（ONDEMAND_F10_FULL）：最新合规报告期 "
                f"{fm.get('report_date') or '未知'}，营收 {fm.get('revenue')}，"
                f"归母净利 {fm.get('parent_net_profit')}，"
                f"PE(TTM) {fm.get('pe_ttm')}，PB {fm.get('pb')}，"
                "反向估值 Branch A=NOT_TESTABLE。"
            )
        else:
            unknowns.append("非 34 股深度财报池，待 V2 按需财报补齐")
            if ondemand_result is not None:
                unknowns.append("按需 F10 无可用 PIT 财务数据，L4 保持行情快照覆盖。")
            has_quote_valuation = any(value is not None for value in (pe, pb, market_cap, turnover))
            if has_quote_valuation:
                status = "WARN"
                coverage = "PARTIAL_QUOTE_ONLY"
                warnings.append("仅有行情快照估值字段，未覆盖深度财报与排雷池。")
                signals.append(
                    f"行情快照：PE={pe if pe is not None else '未知'}，"
                    f"PB={pb if pb is not None else '未知'}，"
                    f"市值={market_cap if market_cap is not None else '未知'}，"
                    f"换手={turnover if turnover is not None else '未知'}"
                )
                summary = "非 34 股深度池，仅提取行情快照 PE/PB/市值/换手，基本面覆盖有限。"
            else:
                status = "UNKNOWN"
                coverage = "NO_FUNDAMENTAL_DATA"
                unknowns.append("未提供深度池财报数据，也未提供行情快照估值字段。")
                summary = "无基本面或估值数据，L4 保持 UNKNOWN。"

    ondemand_metrics_block: dict[str, Any] | None = None
    if ondemand_result is not None:
        ondemand_metrics_block = {
            "status": ondemand_result.get("status"),
            "is_bank": ondemand_result.get("is_bank"),
            "has_pit_financials": ondemand_result.get("has_pit_financials"),
            "metrics": _mapping(ondemand_result.get("metrics")),
            "checks": ondemand_result.get("checks"),
            "red_flags": ondemand_result.get("red_flags"),
            "warnings": ondemand_result.get("warnings"),
            "positives": ondemand_result.get("positives"),
            "pit_stats": ondemand_result.get("pit_stats"),
            "reverse_valuation": ondemand_result.get("reverse_valuation"),
            "sue": ondemand_result.get("sue"),
        }

    metrics = {
        "coverage": coverage,
        "v3_quadrant": v3_quadrant,
        "buy_checklist": buy_checklist,
        "five_dim_resonance": five_dim,
        "earnings_gaps": earnings_gaps,
        "crash_resilience": crash_resilience,
        "valuation": valuation_block,
        "reverse_valuation": reverse_block,
    }
    main_business_top_products: list[dict[str, Any]] = []
    if ondemand:
        od_profile = _mapping(ondemand.get("company_profile"))
        main_business_top_products = top_main_products(
            _mapping(ondemand.get("main_business")), limit=5
        )
        if od_profile:
            metrics["company_profile"] = {
                "org_name": _first(od_profile, "org_name", "ORG_NAME"),
                "em2016": _first(od_profile, "em2016", "EM2016"),
                "industry_csrc1": _first(od_profile, "industry_csrc1", "INDUSTRYCSRC1"),
                "province": _first(od_profile, "province", "PROVINCE"),
                "listing_date": _first(od_profile, "listing_date", "LISTING_DATE"),
            }
        metrics["main_business_top_products"] = main_business_top_products
    if ondemand_metrics_block is not None:
        metrics["ondemand_fundamentals"] = ondemand_metrics_block
    if expectation_v2_block is not None:
        metrics["expectation_v2"] = dict(expectation_v2_block)
    evidences = [
        collector.add(
            ref_id="L4.stock.fundamentals",
            label="基本面与排雷象限",
            value={
                "coverage": coverage,
                "v3_quadrant": v3_quadrant,
                "five_dim_resonance": five_dim,
                "crash_resilience": crash_resilience,
            },
            source="IDEA-001 财报标准化与V4排雷",
            as_of=as_of_date,
        ),
        collector.add(
            ref_id="L4.stock.valuation",
            label="估值与反向估值预期差",
            value={"valuation": valuation_block, "reverse_valuation": reverse_block},
            source="IDEA-005 反向估值与预期差",
            as_of=as_of_date,
            note="Branch A 固定 NOT_TESTABLE",
        ),
    ]
    if ondemand_metrics_block is not None:
        od_metrics = _mapping(ondemand_metrics_block.get("metrics"))
        od_reverse = _mapping(ondemand_metrics_block.get("reverse_valuation"))
        evidences.append(
            collector.add(
                ref_id="L4.stock.ondemand_f10",
                label="按需 F10 财报体检与反向估值",
                value={
                    "status": ondemand_metrics_block.get("status"),
                    "report_date": od_metrics.get("report_date"),
                    "notice_date": od_metrics.get("notice_date"),
                    "pe_ttm": od_metrics.get("pe_ttm"),
                    "pb": od_metrics.get("pb"),
                    "goodwill_status": od_metrics.get("goodwill_status"),
                    "goodwill_to_equity_ratio": od_metrics.get("goodwill_to_equity_ratio"),
                    "reverse_branch_a_status": _mapping(od_reverse.get("branch_a")).get("status"),
                    "reverse_branch_b_status": _mapping(od_reverse.get("branch_b")).get("status"),
                    "company_profile": metrics.get("company_profile"),
                    "main_business_top_products": main_business_top_products,
                },
                source="eastmoney.f10 (按需拉取，严格 PIT)",
                as_of=as_of_date,
                note="Branch A 外部一致预期恒 NOT_TESTABLE；Branch B 为研究脚手架",
            )
        )
    if expectation_v2_block is not None:
        evidences.append(
            collector.add(
                ref_id="L4.stock.expectation_v2",
                label="IDEA-005 V2 全市场预期差与反向估值（只读可扩展区块）",
                value=dict(expectation_v2_block),
                source="research_audit.expectation_v2",
                as_of=as_of_date,
                note="只读区块；不改变 L4 原有 status 与既有 metrics 键",
            )
        )
    layer = LayerResult(
        layer_id="L4",
        title="基本面与估值预期差",
        status=status,
        summary=summary,
        theory_basis=["IDEA-001 财报标准化与V4排雷", "IDEA-005 反向估值与预期差"],
        source_modules=["stock_diagnosis.engine._build_l4_stock"],
        metrics=metrics,
        signals=signals,
        warnings=warnings,
        evidences=evidences,
        unknowns=unknowns,
        coverage=coverage,
    )
    od_metrics_state = (
        _mapping(ondemand_result.get("metrics")) if ondemand_result is not None else {}
    )
    trap_codes: list[str] = []
    if ondemand_result is not None:
        for flag in cast(list[Any], ondemand_result.get("red_flags") or []):
            if isinstance(flag, Mapping):
                flag_code = str(cast(Mapping[str, Any], flag).get("code") or "")
                if flag_code in _L4_FINANCIAL_TRAP_CODES:
                    trap_codes.append(flag_code)
    return layer, {
        "liquidity_insufficient": False,
        "coverage": coverage,
        "financial_trap_codes": trap_codes,
        "ondemand_status": (ondemand_result.get("status") if ondemand_result is not None else None),
        "goodwill_to_equity_ratio": od_metrics_state.get("goodwill_to_equity_ratio"),
        "goodwill_status": od_metrics_state.get("goodwill_status") or "UNKNOWN",
    }


def _build_l4_etf(
    bundle: DiagnosisInputBundle,
    as_of_date: str,
    collector: EvidenceCollector,
    *,
    code: str,
    name: str,
    bars: Sequence[Mapping[str, Any]],
    expectation_v2_block: Mapping[str, Any] | None = None,
) -> tuple[LayerResult, dict[str, Any]]:
    rules = load_shadow_lab_rules()
    risk = _mapping(rules.get("risk"))
    threshold = float(_to_float(risk.get("min_etf_avg20_amount")) or ETF_MIN_AVG20_AMOUNT_FALLBACK)
    etf_info = _mapping(bundle.etf_info)
    quote = _mapping(bundle.quote_snapshot)
    etf_name = str(
        _first(etf_info, "name", default="") or name or _first(quote, "name", default="")
    )
    classification = classify_etf_category(code, etf_name)
    category = str(classification.get("category", "BROAD_INDEX"))
    category_cn = str(classification.get("category_cn", category))
    settlement_rule = str(classification.get("settlement_rule", "T+1"))
    t_plus_label = "T+0/T+1" if "T+0" in settlement_rule else "T+1"

    signals: list[str] = []
    warnings: list[str] = []
    unknowns: list[str] = []

    amount_window: list[float] = []
    estimated_amount_days = 0
    for bar in bars[-20:]:
        amount = _to_float(bar.get("amount"))
        if amount is None:
            close_p = _to_float(bar.get("close")) or 0.0
            volume = _to_float(bar.get("volume")) or 0.0
            amount = close_p * volume
            estimated_amount_days += 1
        amount_window.append(amount)
    avg20_amount = sum(amount_window) / len(amount_window) if amount_window else None
    listed_days = len(bars)
    listing_date = _first(etf_info, "listing_date", "launch_date", "inception_date")

    if avg20_amount is None:
        avg20_amount = _to_float(
            _first(etf_info, "avg20_amount", "average_amount_20d") or quote.get("avg20_amount")
        )
        if avg20_amount is not None:
            signals.append(f"20 日均成交额来自提供的快照字段：{round(avg20_amount, 2)} 元")
    if avg20_amount is not None:
        signals.append(
            f"20 日均成交额 {round(avg20_amount, 2)} 元（门槛 {int(threshold)} 元，"
            f"{'达标' if avg20_amount >= threshold else '未达标'}）"
        )
    signals.append(f"上市/可交易样本交易日数：{listed_days}")
    signals.append(f"ETF 5 大类：{category_cn}（{category}），结算属性 {t_plus_label}")
    if listing_date is not None:
        signals.append(f"ETF 上市日：{listing_date}")

    liquidity_insufficient = avg20_amount is not None and avg20_amount < threshold
    if listed_days == 0:
        status: LayerStatus = "UNKNOWN"
        unknowns.append("无可用 ETF 日线数据，无法计算 20 日均成交额与上市交易日数。")
    elif liquidity_insufficient:
        status = "BLOCK"
        warnings.append(
            f"ETF 20 日均成交额 {round(avg20_amount or 0, 2)} 元"
            f"低于 {int(threshold)} 元门槛，流动性不足。"
        )
    elif listed_days < MIN_BARS_FOR_TIMING or avg20_amount is None:
        status = "WARN"
        warnings.append("ETF 日线样本不足 20 个交易日或缺少成交额数据，流动性结论有限。")
    else:
        status = "PASS"

    if estimated_amount_days > 0:
        unknowns.append("部分日线缺少成交额字段，已用 close×volume 估算并如实标注。")
    if listing_date is None:
        unknowns.append("etf_info 未提供上市日期，上市交易日数按可用日线样本数统计。")

    metrics: dict[str, Any] = {
        "coverage": "ETF_LIQUIDITY_CHECK",
        "etf_category": category,
        "etf_category_cn": category_cn,
        "settlement_rule": settlement_rule,
        "t_plus_label": t_plus_label,
        "theme_tags": list(cast(list[Any], classification.get("theme_tags", []))),
        "avg20_amount": _round(avg20_amount, 2),
        "min_avg20_amount_threshold": threshold,
        "avg20_amount_pass": (avg20_amount is not None and avg20_amount >= threshold),
        "listed_trading_days": listed_days,
        "listing_date": listing_date,
        "amount_estimated_days": estimated_amount_days,
        "financial_statements": "N/A (ETF)",
        "v3_quadrant": "N/A (ETF)",
        "buy_checklist": "N/A (ETF)",
        "five_dim_resonance": "N/A (ETF)",
        "earnings_gaps": "N/A (ETF)",
        "crash_resilience": "N/A (ETF)",
        "reverse_valuation": "N/A (ETF)",
    }
    evidences = [
        collector.add(
            ref_id="L4.etf.avg20_amount",
            label="ETF 20 日均成交额与门槛",
            value={
                "avg20_amount": _round(avg20_amount, 2),
                "threshold": threshold,
                "pass": avg20_amount is not None and avg20_amount >= threshold,
            },
            source="日线成交额/etf_info",
            as_of=as_of_date,
            note="门槛沿用 shadow_lab min_etf_avg20_amount",
        ),
        collector.add(
            ref_id="L4.etf.classification",
            label="ETF 5 大类与 T+0/T+1 属性",
            value={
                "category": category,
                "category_cn": category_cn,
                "settlement_rule": settlement_rule,
                "t_plus_label": t_plus_label,
                "listed_trading_days": listed_days,
            },
            source="shadow_lab.etf_universe.classify_etf_category",
            as_of=as_of_date,
        ),
    ]
    if expectation_v2_block is not None:
        metrics["expectation_v2"] = dict(expectation_v2_block)
        evidences.append(
            collector.add(
                ref_id="L4.etf.expectation_v2",
                label="IDEA-005 V2 全市场预期差与反向估值（ETF 只读护栏卡）",
                value=dict(expectation_v2_block),
                source="research_audit.expectation_v2",
                as_of=as_of_date,
                note="ETF 护栏 DCF_NOT_APPLICABLE_ETF；不改变 L4 原有 status 与既有 metrics 键",
            )
        )
    summary = (
        f"ETF 流动性体检：20 日均成交额 {avg20_amount if avg20_amount is not None else '未知'} 元"
        f"（门槛 {int(threshold)}），样本 {listed_days} 个交易日，{category_cn}，{t_plus_label}；"
        "个股财报项 N/A (ETF)。"
    )
    layer = LayerResult(
        layer_id="L4",
        title="ETF 结构与流动性体检",
        status=status,
        summary=summary,
        theory_basis=["ETF 5 大类分类与 T+0/T+1 规则", "ETF 20 日均成交额流动性门槛"],
        source_modules=[
            "shadow_lab.etf_universe.classify_etf_category",
            "stock_diagnosis.engine._build_l4_etf",
        ],
        metrics=metrics,
        signals=signals,
        warnings=warnings,
        evidences=evidences,
        unknowns=unknowns,
        coverage="ETF_LIQUIDITY_CHECK",
    )
    return layer, {
        "liquidity_insufficient": liquidity_insufficient,
        "avg20_amount": avg20_amount,
        "threshold": threshold,
        "coverage": "ETF_LIQUIDITY_CHECK",
    }


# --------------------------------------------------------------------------- #
# L5 催化与排雷 · 公告、事件与资金异动
# --------------------------------------------------------------------------- #
def _scan_announcement_title(title: str) -> tuple[list[str], list[str]]:
    lowered = title.casefold()
    red: list[str] = []
    for label, keywords in _RED_KEYWORD_SPECS:
        if any(keyword.casefold() in lowered for keyword in keywords):
            red.append(label)
    if _ST_PATTERN.search(title):
        red.append("ST")
    positive: list[str] = []
    for label, keywords in _POSITIVE_KEYWORD_SPECS:
        if any(keyword.casefold() in lowered for keyword in keywords):
            positive.append(label)
    return red, positive


def _tone_of(record: Mapping[str, Any]) -> str:
    raw = _first(record, "direction", "tone", "sentiment", "bias")
    if raw is None:
        return "NEUTRAL"
    text = str(raw).strip().upper()
    if any(token in text for token in ("NEG", "BEAR", "利空", "看空", "负")):
        return "NEGATIVE"
    if any(token in text for token in ("POS", "BULL", "利好", "看多", "正")):
        return "POSITIVE"
    return "NEUTRAL"


def _build_l5(
    bundle: DiagnosisInputBundle,
    asset_type: AssetType,
    as_of_date: str,
    collector: EvidenceCollector,
    *,
    announcements: Sequence[Mapping[str, Any]],
    announcement_stats: Mapping[str, int],
    news_items: Sequence[Mapping[str, Any]],
    news_stats: Mapping[str, int],
    l4_state: Mapping[str, Any] | None = None,
) -> tuple[LayerResult, dict[str, Any]]:
    signals: list[str] = []
    warnings: list[str] = []
    unknowns: list[str] = []

    news_tone_counts = {"POSITIVE": 0, "NEGATIVE": 0, "NEUTRAL": 0}
    news_summaries: list[dict[str, Any]] = []
    for record in news_items[:10]:
        tone = _tone_of(record)
        news_tone_counts[tone] = news_tone_counts.get(tone, 0) + 1
        news_summaries.append(
            {
                "title": str(_first(record, "title", "summary", "name", default="") or ""),
                "date": record.get("_resolved_date"),
                "date_missing": record.get("_resolved_date") is None,
                "tone": tone,
                "source": _first(record, "source", "media"),
            }
        )

    if asset_type == "ETF":
        if news_summaries:
            signals.append(
                "关联主线新闻催化：" + f"利好 {news_tone_counts['POSITIVE']} / "
                f"利空 {news_tone_counts['NEGATIVE']} / 中性 {news_tone_counts['NEUTRAL']}"
            )
        if news_tone_counts["NEGATIVE"] > 0:
            status: LayerStatus = "WARN"
            warnings.append("关联主线新闻出现利空信号。")
        elif news_tone_counts["POSITIVE"] > 0:
            status = "PASS"
        elif news_stats.get("total", 0) > 0:
            status = "PASS"
            signals.append("关联主线新闻无明确正负向。")
        else:
            status = "UNKNOWN"
            unknowns.append("未提供关联主线新闻催化数据。")
        if news_stats.get("date_missing", 0) > 0:
            unknowns.append(f"{news_stats['date_missing']} 条新闻缺少发布日期，无法确认 PIT 边界。")
        metrics: dict[str, Any] = {
            "announcements": "N/A (ETF)",
            "lhb_records": "N/A (ETF)",
            "announcement_red_hits": [],
            "announcement_positive_hits": [],
            "news_tone_counts": news_tone_counts,
            "news_catalysts": news_summaries,
            "news_stats": dict(news_stats),
            "announcement_stats": dict(announcement_stats),
        }
        evidences = [
            collector.add(
                ref_id="L5.etf.news_catalysts",
                label="ETF 关联主线新闻催化",
                value={"tone_counts": news_tone_counts, "items": news_summaries[:5]},
                source="news_catalysts",
                as_of=as_of_date,
            ),
            collector.add(
                ref_id="L5.etf.announcements_lhb",
                label="公告与龙虎榜（ETF 不适用）",
                value={"announcements": "N/A (ETF)", "lhb_records": "N/A (ETF)"},
                source="stock_diagnosis.engine._build_l5",
                as_of=as_of_date,
            ),
        ]
        summary = (
            f"ETF 无个股公告/龙虎榜（N/A (ETF)）；关联新闻利好 {news_tone_counts['POSITIVE']} / "
            f"利空 {news_tone_counts['NEGATIVE']}。"
        )
        layer = LayerResult(
            layer_id="L5",
            title="催化与排雷 · 公告、事件与资金异动",
            status=status,
            summary=summary,
            theory_basis=["IDEA-002 重大事件识别与分层", "公告红旗关键词排雷", "龙虎榜资金跟踪"],
            source_modules=["stock_diagnosis.engine._build_l5"],
            metrics=metrics,
            signals=signals,
            warnings=warnings,
            evidences=evidences,
            unknowns=unknowns,
            coverage="ETF_NEWS_ONLY",
        )
        return layer, {
            "red_hits": [],
            "positive_hits": [],
            "news_negative": news_tone_counts["NEGATIVE"],
        }

    # STOCK path: deterministic red/positive keyword scan
    l4_state_map = _mapping(l4_state)
    ondemand = _mapping(bundle.ondemand_f10)
    supply_result: dict[str, Any] | None = None
    supply_error: str | None = None
    if ondemand:
        goodwill_ratio = _to_float(l4_state_map.get("goodwill_to_equity_ratio"))
        goodwill_status = str(l4_state_map.get("goodwill_status") or "UNKNOWN")
        try:
            supply_result = evaluate_supply_risks(
                ondemand,
                as_of_date=as_of_date,
                goodwill_ratio=goodwill_ratio,
                goodwill_status=goodwill_status,
            )
        except Exception as exc:  # noqa: BLE001 - defensive degradation
            supply_error = f"{type(exc).__name__}: {exc}"
            supply_result = None
    if supply_error:
        unknowns.append(f"按需 F10 供给排雷评估降级：{supply_error}")
    supply_red_flags: list[dict[str, Any]] = []
    supply_warnings: list[dict[str, Any]] = []
    supply_positives: list[dict[str, Any]] = []
    supply_status: str | None = None
    supply_pit_notes: list[str] = []
    supply_evidence_items: list[EvidenceItem] = []
    if supply_result is not None:
        supply_status = str(supply_result.get("status") or "UNKNOWN")
        supply_red_flags = [
            dict(cast(Mapping[str, Any], flag))
            for flag in cast(list[Any], supply_result.get("red_flags") or [])
            if isinstance(flag, Mapping)
        ]
        supply_warnings = [
            dict(cast(Mapping[str, Any], flag))
            for flag in cast(list[Any], supply_result.get("warnings") or [])
            if isinstance(flag, Mapping)
        ]
        supply_positives = [
            dict(cast(Mapping[str, Any], flag))
            for flag in cast(list[Any], supply_result.get("positives") or [])
            if isinstance(flag, Mapping)
        ]
        supply_pit_notes = [
            str(note) for note in cast(list[Any], supply_result.get("pit_notes") or [])
        ]
        for flag in supply_red_flags:
            warnings.append(_format_flag(flag, "供给排雷红旗："))
        for flag in supply_warnings:
            warnings.append(_format_flag(flag, "供给排雷黄旗："))
        for flag in supply_positives:
            signals.append(_format_flag(flag, "供给排雷正向："))
        signals.append(
            f"按需 F10 供给排雷状态 {supply_status}：红旗 {len(supply_red_flags)} / "
            f"黄旗 {len(supply_warnings)} / 正向 {len(supply_positives)}"
        )
        for item in cast(list[Any], supply_result.get("evidences") or []):
            if not isinstance(item, Mapping):
                continue
            ev_map = cast(Mapping[str, Any], item)
            ref_id = str(ev_map.get("ref_id") or "")
            if not ref_id:
                continue
            supply_evidence_items.append(
                collector.add(
                    ref_id=ref_id,
                    label=str(ev_map.get("label") or ref_id),
                    value=ev_map.get("value"),
                    source=str(ev_map.get("source") or "eastmoney.f10"),
                    as_of=ev_map.get("as_of") or as_of_date,
                    note=str(ev_map.get("note") or ""),
                )
            )
        if supply_pit_notes:
            unknowns.append(
                "供给事件 PIT 说明（严格公告日 vs 无公告日 PIT_LIMITED_NO_ANNOUNCE_DATE）："
                + "；".join(supply_pit_notes[:4])
            )

    red_hits: list[dict[str, Any]] = []
    positive_hits: list[dict[str, Any]] = []
    for ann in announcements:
        title = str(ann.get("title", ""))
        red_words, positive_words = _scan_announcement_title(title)
        ann_id = str(ann.get("announcement_id", ""))
        if red_words:
            red_hits.append(
                {
                    "announcement_id": ann_id,
                    "title": title,
                    "date": ann.get("date"),
                    "date_missing": bool(ann.get("date_missing")),
                    "keywords": red_words,
                    "auto_red_flag": False,
                    "requires_manual_confirmation": True,
                    "source": ann.get("source"),
                }
            )
            collector.add(
                ref_id=f"L5.ann.{ann_id}",
                label=f"公告红旗：{title[:40]}",
                value={
                    "announcement_id": ann_id,
                    "title": title,
                    "date": ann.get("date"),
                    "keywords": red_words,
                    "tone": "RED_FLAG_MANUAL_REVIEW",
                },
                source="thematic_research.announcement_scanner 对齐的确定性关键词扫描",
                as_of=str(ann.get("date")) if ann.get("date") else None,
                note="仅作人工核对提示，不自动勾选红旗",
            )
        if positive_words:
            positive_hits.append(
                {
                    "announcement_id": ann_id,
                    "title": title,
                    "date": ann.get("date"),
                    "date_missing": bool(ann.get("date_missing")),
                    "keywords": positive_words,
                    "source": ann.get("source"),
                }
            )
            collector.add(
                ref_id=f"L5.ann.{ann_id}",
                label=f"公告正向催化：{title[:40]}",
                value={
                    "announcement_id": ann_id,
                    "title": title,
                    "date": ann.get("date"),
                    "keywords": positive_words,
                    "tone": "POSITIVE_CATALYST",
                },
                source="thematic_research.announcement_scanner 对齐的确定性关键词扫描",
                as_of=str(ann.get("date")) if ann.get("date") else None,
            )

    # 龙虎榜近 30 日
    as_of_date_obj = date.fromisoformat(as_of_date)
    window_start = (as_of_date_obj - timedelta(days=30)).isoformat()
    lhb_kept, lhb_stats = _pit_filter_records(
        bundle.lhb_records,
        as_of_date,
        date_keys=("date", "trade_date", "list_date"),
    )
    lhb_recent: list[dict[str, Any]] = []
    net_buy_total = 0.0
    net_buy_days = 0
    for record in lhb_kept:
        rec_date = record.get("_resolved_date")
        if rec_date is None or rec_date < window_start:
            continue
        net_amount = _to_float(_first(record, "net_buy_amount", "net_amount", "net_buy", "buy_net"))
        if net_amount is not None:
            net_buy_total += net_amount
            net_buy_days += 1
        lhb_recent.append(
            {
                "date": rec_date,
                "reason": _first(record, "reason", "explanation", "type"),
                "net_buy_amount": net_amount,
                "buy_amount": _to_float(_first(record, "buy_amount", "buy")),
                "sell_amount": _to_float(_first(record, "sell_amount", "sell")),
            }
        )
    lhb_recent.sort(key=lambda row: str(row.get("date", "")), reverse=True)
    lhb_recent = lhb_recent[:10]

    if announcements:
        signals.append(
            f"公告扫描：{announcement_stats.get('kept', 0)} 条（PIT 截断剔除未来 "
            f"{announcement_stats.get('excluded_future', 0)} 条），"
            f"红旗 {len(red_hits)} 条，正向 {len(positive_hits)} 条"
        )
    if positive_hits:
        signals.append(
            "正向催化词命中："
            + "；".join(
                f"{hit['announcement_id']}({','.join(cast(list[str], hit['keywords']))})"
                for hit in positive_hits[:5]
            )
        )
    if red_hits:
        signals.append(
            "红旗词命中（需人工核对原文）："
            + "；".join(
                f"{hit['announcement_id']}({','.join(cast(list[str], hit['keywords']))})"
                for hit in red_hits[:5]
            )
        )
    if lhb_recent:
        signals.append(
            f"近 30 日龙虎榜上榜 {len(lhb_recent)} 条，合计净买入 {round(net_buy_total, 2)} 元"
            if net_buy_days
            else f"近 30 日龙虎榜上榜 {len(lhb_recent)} 条"
        )
    if news_summaries:
        signals.append(
            f"催化新闻 {len(news_summaries)} 条："
            f"利好 {news_tone_counts['POSITIVE']} / 利空 {news_tone_counts['NEGATIVE']}"
        )

    if announcement_stats.get("date_missing", 0) > 0:
        unknowns.append(
            f"{announcement_stats['date_missing']} 条公告缺少发布日期，"
            "已如实标注且无法确认严格 PIT。"
        )
    if news_stats.get("date_missing", 0) > 0:
        unknowns.append(f"{news_stats['date_missing']} 条催化新闻缺少发布日期，已如实标注。")
    if not announcements and not bundle.lhb_records and not news_items:
        unknowns.append("未提供公告、龙虎榜与催化新闻数据。")

    if red_hits or supply_status == "BLOCK":
        status = "BLOCK"
        if red_hits:
            warnings.append(
                f"公告标题命中红旗关键词 {len(red_hits)} 条，需人工核对公告原文，不自动勾选红旗。"
            )
        if supply_status == "BLOCK":
            warnings.append("按需 F10 供给排雷触发红旗拦截（解禁/减持/质押/商誉/业绩预告）。")
    elif news_tone_counts["NEGATIVE"] > 0 or supply_status == "WARN":
        status = "WARN"
        if news_tone_counts["NEGATIVE"] > 0:
            warnings.append("催化新闻存在利空信号。")
        if supply_status == "WARN":
            warnings.append("按需 F10 供给排雷触发黄旗警戒。")
    elif positive_hits or news_tone_counts["POSITIVE"] > 0 or supply_status == "PASS":
        status = "PASS"
    elif announcements or news_items or lhb_recent:
        status = "PASS"
    else:
        status = "UNKNOWN"

    metrics = {
        "announcements_scanned": announcement_stats.get("kept", 0),
        "announcement_stats": dict(announcement_stats),
        "announcement_red_hits": red_hits,
        "announcement_positive_hits": positive_hits,
        "lhb_records_recent": lhb_recent,
        "lhb_net_buy_total": round(net_buy_total, 2) if net_buy_days else None,
        "lhb_stats": lhb_stats,
        "news_tone_counts": news_tone_counts,
        "news_catalysts": news_summaries,
        "news_stats": dict(news_stats),
    }
    if supply_result is not None:
        metrics["supply"] = {
            "status": supply_status,
            "red_flags": supply_red_flags,
            "warnings": supply_warnings,
            "positives": supply_positives,
            "metrics": supply_result.get("metrics"),
            "pit_notes": supply_pit_notes,
            "data_gaps": list(cast(list[Any], supply_result.get("data_gaps") or [])),
        }
    evidences = [
        collector.add(
            ref_id="L5.announcements.summary",
            label="公告红旗/正向催化扫描汇总",
            value={
                "scanned": announcement_stats.get("kept", 0),
                "red_count": len(red_hits),
                "positive_count": len(positive_hits),
                "red_keywords_hit": [hit["keywords"] for hit in red_hits],
            },
            source="thematic_research.announcement_scanner 对齐的确定性关键词扫描",
            as_of=as_of_date,
        ),
        collector.add(
            ref_id="L5.lhb.recent",
            label="近 30 日龙虎榜资金异动",
            value={
                "count": len(lhb_recent),
                "net_buy_total": round(net_buy_total, 2) if net_buy_days else None,
            },
            source="lhb_records",
            as_of=as_of_date,
        ),
        collector.add(
            ref_id="L5.news.catalysts",
            label="关联催化新闻",
            value={"tone_counts": news_tone_counts, "items": news_summaries[:5]},
            source="news_catalysts",
            as_of=as_of_date,
        ),
    ]
    evidences.extend(supply_evidence_items)
    summary = (
        f"PIT 后公告 {announcement_stats.get('kept', 0)} 条：红旗 {len(red_hits)} 条、"
        f"正向 {len(positive_hits)} 条；近 30 日龙虎榜 {len(lhb_recent)} 条；"
        f"新闻利好 {news_tone_counts['POSITIVE']} / 利空 {news_tone_counts['NEGATIVE']}。"
    )
    if supply_result is not None:
        summary += (
            f" 按需 F10 供给排雷 {supply_status}（红旗 {len(supply_red_flags)} / "
            f"黄旗 {len(supply_warnings)}）。"
        )
    if announcements:
        coverage = "ANNOUNCEMENT_LHB_NEWS"
    elif supply_result is not None:
        coverage = "ONDEMAND_SUPPLY_SCAN"
    else:
        coverage = "PARTIAL_NO_ANNOUNCEMENTS"
    layer = LayerResult(
        layer_id="L5",
        title="催化与排雷 · 公告、事件与资金异动",
        status=status,
        summary=summary,
        theory_basis=["IDEA-002 重大事件识别与分层", "公告红旗关键词排雷", "龙虎榜资金跟踪"],
        source_modules=[
            "thematic_research.announcement_scanner",
            "stock_diagnosis.engine._build_l5",
        ],
        metrics=metrics,
        signals=signals,
        warnings=warnings,
        evidences=evidences,
        unknowns=unknowns,
        coverage=coverage,
    )
    supply_pit_limited = bool(supply_result is not None and supply_pit_notes)
    return layer, {
        "red_hits": red_hits,
        "positive_hits": positive_hits,
        "news_negative": news_tone_counts["NEGATIVE"],
        "supply_status": supply_status,
        "supply_red_flags": supply_red_flags,
        "supply_warnings": supply_warnings,
        "supply_pit_limited": supply_pit_limited,
    }


# --------------------------------------------------------------------------- #
# L6 技术面与择时
# --------------------------------------------------------------------------- #
def _simple_atr(bars: Sequence[Mapping[str, Any]], n: int = 14) -> float | None:
    if len(bars) < 2:
        return None
    true_ranges: list[float] = []
    for index in range(1, len(bars)):
        high_p = float(bars[index]["high"])
        low_p = float(bars[index]["low"])
        prev_close = float(bars[index - 1]["close"])
        tr = max(high_p - low_p, abs(high_p - prev_close), abs(low_p - prev_close))
        true_ranges.append(tr)
    if not true_ranges:
        return None
    window = true_ranges[-n:]
    return sum(window) / len(window)


def _last_bar_locked(bar: Mapping[str, Any]) -> bool:
    if bool(bar.get("one_word_lock_flag")):
        return True
    high_p = _to_float(bar.get("high"))
    low_p = _to_float(bar.get("low"))
    open_p = _to_float(bar.get("open"))
    close_p = _to_float(bar.get("close"))
    if (
        high_p is not None
        and low_p is not None
        and open_p is not None
        and close_p is not None
        and high_p == low_p == open_p == close_p
    ):
        return True
    limit_flag = bar.get("limit_up_flag") or bar.get("limit_down_flag")
    if limit_flag:
        try:
            return bool(
                is_one_word_limit_lock(
                    ShortTermBar(
                        trade_date=str(bar.get("trade_date")),
                        open=float(open_p or 0.0),
                        high=float(high_p or 0.0),
                        low=float(low_p or 0.0),
                        close=float(close_p or 0.0),
                        volume=float(_to_float(bar.get("volume")) or 0.0),
                    )
                )
            )
        except ValueError:
            return False
    return False


def _build_l6(
    bundle: DiagnosisInputBundle,
    as_of_date: str,
    collector: EvidenceCollector,
    *,
    code: str,
    sentiment_stage: str,
    timing_bars: Sequence[dict[str, Any]],
    excluded_bars: int,
    invalid_bars: int,
) -> tuple[LayerResult, dict[str, Any]]:
    signals: list[str] = []
    warnings: list[str] = []
    unknowns: list[str] = []
    price_basis = bundle.price_basis or "TDX_UNADJUSTED"
    n_bars = len(timing_bars)

    pattern_signals: list[dict[str, Any]] = []
    patterns_error: str | None = None
    patterns_ran = False
    if n_bars > 0:
        try:
            pattern_signals = detect_patterns(timing_bars, case_id=code)
            patterns_ran = True
        except Exception as exc:  # noqa: BLE001 - defensive degradation for arbitrary input
            patterns_error = f"{type(exc).__name__}: {exc}"
            warnings.append("Ch5 技术形态检测执行失败，已降级。")

    timing_payload: dict[str, Any] | None = None
    timing_error: str | None = None
    if n_bars > 0:
        try:
            timing_payload = evaluate_stock_timing(
                code,
                timing_bars,
                sentiment_stage=sentiment_stage if sentiment_stage != "UNKNOWN" else None,
            )
        except Exception as exc:  # noqa: BLE001
            timing_error = f"{type(exc).__name__}: {exc}"
            warnings.append("通达信/缠论择时执行失败，已降级。")

    recent_dates = {str(bar["trade_date"]) for bar in timing_bars[-RECENT_SIGNAL_WINDOW:]}
    recent_patterns = [
        item
        for item in pattern_signals
        if str(item.get("trade_date", "")) in recent_dates
        and str(item.get("trade_date", "")) <= as_of_date
    ]
    recent_patterns.sort(
        key=lambda item: (str(item.get("trade_date", "")), str(item.get("pattern_id", "")))
    )

    def _sig_type(item: Mapping[str, Any]) -> str:
        return str(item.get("signal_type", ""))

    def _direction(item: Mapping[str, Any]) -> str:
        return str(item.get("direction", ""))

    bull_setups = [
        item
        for item in recent_patterns
        if _direction(item) == "BULL" and _sig_type(item) in {"BUY_SETUP", "CONFIRM"}
    ]
    bull_watch = [
        item
        for item in recent_patterns
        if _direction(item) == "BULL" and _sig_type(item) == "WATCH"
    ]
    bear_signals = [
        item
        for item in recent_patterns
        if _direction(item) == "BEAR" and _sig_type(item) in {"WARN", "EXIT"}
    ]
    latest_bull = bull_setups[-1] if bull_setups else None
    latest_bear = bear_signals[-1] if bear_signals else None

    latest_indicators: dict[str, Any] = {}
    timing_signals: list[dict[str, Any]] = []
    recent_bsps: list[dict[str, Any]] = []
    zhongshu_count: int | None = None
    bi_count: int | None = None
    if isinstance(timing_payload, Mapping):
        raw_latest = timing_payload.get("latest_indicators")
        if isinstance(raw_latest, Mapping):
            latest_indicators = dict(cast(Mapping[str, Any], raw_latest))
        raw_signals = timing_payload.get("signals")
        if isinstance(raw_signals, list):
            timing_signals = [
                dict(cast(Mapping[str, Any], item))
                for item in raw_signals
                if isinstance(item, Mapping)
            ]
        chan = timing_payload.get("chan")
        if isinstance(chan, Mapping):
            chan_map = cast(Mapping[str, Any], chan)
            raw_bsps = chan_map.get("bsps")
            if isinstance(raw_bsps, list):
                for item in raw_bsps:
                    if not isinstance(item, Mapping):
                        continue
                    bsp = cast(Mapping[str, Any], item)
                    trade_date = str(bsp.get("trade_date", ""))
                    confirm_date = str(bsp.get("confirm_date", ""))
                    if trade_date in recent_dates or confirm_date in recent_dates:
                        recent_bsps.append(dict(bsp))
            raw_zs = chan_map.get("zhongshus")
            if isinstance(raw_zs, list):
                zhongshu_count = len(raw_zs)
            raw_bis = chan_map.get("bis")
            if isinstance(raw_bis, list):
                bi_count = len(raw_bis)

    for item in recent_patterns:
        signals.append(
            f"{item.get('trade_date')} {item.get('pattern_cn')}（{item.get('pattern_id')}）: "
            f"{item.get('reason_cn')}"
        )
    for item in timing_signals[:8]:
        if isinstance(item, Mapping):
            signals.append(
                f"{item.get('trade_date')} 短线信号 "
                f"{item.get('signal_cn', item.get('signal_id', ''))} "
                f"({item.get('direction', '')})"
            )
    if recent_bsps:
        latest_bsp = recent_bsps[-1]
        signals.append(
            f"缠论结构点：{latest_bsp.get('signal_cn', latest_bsp.get('bsp_type', ''))} "
            f"({latest_bsp.get('direction', '')}, {latest_bsp.get('trade_date', '')})"
        )

    if n_bars == 0:
        status: LayerStatus = "UNKNOWN"
        unknowns.append("无可用日线 K 线，L6 技术面保持 UNKNOWN。")
    elif n_bars < MIN_BARS_FOR_TIMING:
        status = "UNKNOWN"
        unknowns.append(
            f"可用 K 线仅 {n_bars} 根，少于最少 {MIN_BARS_FOR_TIMING} 根，"
            "技术面优雅降级为 UNKNOWN。"
        )
    else:
        bear_dominant = len(bear_signals) > 0 and len(bear_signals) >= len(bull_setups)
        closes = [float(bar["close"]) for bar in timing_bars]
        status_close = closes[-1]
        status_ma20 = _to_float(latest_indicators.get("ma20"))
        if status_ma20 is None and len(closes) >= 20:
            status_ma20 = sum(closes[-20:]) / 20.0
        bias20 = (status_close / status_ma20 - 1.0) if status_ma20 else None
        last_locked = _last_bar_locked(timing_bars[-1])
        if last_locked:
            warnings.append("最后一根 K 线为一字涨停/跌停锁死（量价失真），技术信号需降权。")
        if bear_dominant:
            status = "WARN"
            warnings.append(f"近 20 日偏空/破位信号 {len(bear_signals)} 条，压制做多信号。")
        elif last_locked:
            status = "WARN"
        elif bias20 is not None and bias20 >= CHASE_BIAS_BLOCK_THRESHOLD:
            status = "WARN"
            warnings.append(f"MA20 乖离 {bias20 * 100:.1f}% 进入加速追高警戒区。")
        elif bull_setups:
            status = "PASS"
        elif patterns_ran or isinstance(timing_payload, Mapping):
            status = "PASS"
        else:
            status = "UNKNOWN"
            unknowns.append("形态与择时引擎均未能产出结果。")

    closes_all = [float(bar["close"]) for bar in timing_bars] if timing_bars else []
    highs_all = [float(bar["high"]) for bar in timing_bars] if timing_bars else []
    lows_all = [float(bar["low"]) for bar in timing_bars] if timing_bars else []
    close_now = closes_all[-1] if closes_all else None
    ma20_value = _to_float(latest_indicators.get("ma20"))
    if ma20_value is None and len(closes_all) >= 20:
        ma20_value = sum(closes_all[-20:]) / 20.0
    ma5_value = _to_float(latest_indicators.get("ma5"))
    if ma5_value is None and len(closes_all) >= 5:
        ma5_value = sum(closes_all[-5:]) / 5.0
    ma10_value = _to_float(latest_indicators.get("ma10"))
    if ma10_value is None and len(closes_all) >= 10:
        ma10_value = sum(closes_all[-10:]) / 10.0
    ma60_value = _to_float(latest_indicators.get("ma60"))
    if ma60_value is None and len(closes_all) >= 60:
        ma60_value = sum(closes_all[-60:]) / 60.0
    atr_value = _to_float(latest_indicators.get("atr"))
    if atr_value is None:
        atr_value = _simple_atr(timing_bars)
    bias20 = (close_now / ma20_value - 1.0) if close_now and ma20_value else None
    support_20 = (
        min(lows_all[-20:]) if len(lows_all) >= 20 else (min(lows_all) if lows_all else None)
    )
    resistance_20 = (
        max(highs_all[-20:]) if len(highs_all) >= 20 else (max(highs_all) if highs_all else None)
    )
    support_60 = (
        min(lows_all[-60:]) if len(lows_all) >= 60 else (min(lows_all) if lows_all else None)
    )
    resistance_60 = (
        max(highs_all[-60:]) if len(highs_all) >= 60 else (max(highs_all) if highs_all else None)
    )
    last_bar = timing_bars[-1] if timing_bars else {}
    last_locked = _last_bar_locked(last_bar) if timing_bars else False
    atr_pct = (atr_value / close_now) if (atr_value is not None and close_now) else None

    if price_basis.upper() != "HFQ":
        warnings.append(
            f"价格口径为 {price_basis}（非 HFQ 后复权），技术形态与指标结果需结合复权口径解读。"
        )
    if excluded_bars > 0:
        unknowns.append(
            f"严格 PIT 截断：排除 {excluded_bars} 根晚于 as_of_date 的未来 K 线（未进入任何计算）。"
        )
    if invalid_bars > 0:
        unknowns.append(f"{invalid_bars} 根 K 线日期缺失或无有效 OHLC，已跳过。")
    if patterns_error:
        unknowns.append(f"Ch5 形态检测降级原因：{patterns_error}")
    if timing_error:
        unknowns.append(f"MyTT/缠论择时降级原因：{timing_error}")

    pattern_counts: dict[str, int] = {}
    for item in recent_patterns:
        pid = str(item.get("pattern_id", ""))
        pattern_counts[pid] = pattern_counts.get(pid, 0) + 1

    metrics: dict[str, Any] = {
        "bars_count": n_bars,
        "first_bar_date": timing_bars[0]["trade_date"] if timing_bars else None,
        "last_bar_date": timing_bars[-1]["trade_date"] if timing_bars else None,
        "price_basis": price_basis,
        "pit_excluded_bars": excluded_bars,
        "invalid_bars": invalid_bars,
        "last_close": _round(close_now, 4),
        "ma5": _round(ma5_value, 4),
        "ma10": _round(ma10_value, 4),
        "ma20": _round(ma20_value, 4),
        "ma60": _round(ma60_value, 4),
        "bias_ma20": _round(bias20, 6),
        "atr14": _round(atr_value, 4),
        "atr_pct": _round(atr_pct, 6),
        "support_20d": _round(support_20, 4),
        "resistance_20d": _round(resistance_20, 4),
        "support_60d": _round(support_60, 4),
        "resistance_60d": _round(resistance_60, 4),
        "one_word_lock": last_locked,
        "limit_up_flag": last_bar.get("limit_up_flag"),
        "limit_down_flag": last_bar.get("limit_down_flag"),
        "patterns_ran": patterns_ran,
        "patterns_total_signals": len(pattern_signals),
        "recent_pattern_signals": recent_patterns[:30],
        "recent_pattern_counts": pattern_counts,
        "bull_setup_count": len(bull_setups),
        "bull_watch_count": len(bull_watch),
        "bear_signal_count": len(bear_signals),
        "latest_bull_signal": latest_bull,
        "latest_bear_signal": latest_bear,
        "timing_available": isinstance(timing_payload, Mapping),
        "latest_indicators": {
            key: latest_indicators.get(key)
            for key in (
                "trade_date",
                "close",
                "ma5",
                "ma10",
                "ma20",
                "ma60",
                "macd_hist",
                "rsi6",
                "rsi14",
                "kdj_k",
                "kdj_d",
                "kdj_j",
                "boll_bandwidth_pct",
                "bias6",
                "bias12",
                "bias24",
                "atr",
                "vol_ratio",
            )
            if key in latest_indicators
        },
        "timing_signal_count": len(timing_signals),
        "timing_signals_recent": timing_signals[:15],
        "chan_bsp_count": len(recent_bsps),
        "chan_bsps_recent": recent_bsps[-10:],
        "chan_zhongshu_count": zhongshu_count,
        "chan_bi_count": bi_count,
        "sentiment_stage_used": sentiment_stage,
    }

    evidence_refs_before = set(collector.registry)
    if close_now is not None:
        collector.add(
            ref_id="L6.price.close",
            label="最新收盘价",
            value=_round(close_now, 4),
            source=f"日线（PIT <= {as_of_date}）",
            as_of=str(timing_bars[-1]["trade_date"]),
            note=f"price_basis={price_basis}",
        )
    collector.add(
        ref_id="L6.tech.levels",
        label="MA20 乖离与支撑压力",
        value={
            "ma20": _round(ma20_value, 4),
            "bias_ma20": _round(bias20, 6),
            "support_20d": _round(support_20, 4),
            "resistance_20d": _round(resistance_20, 4),
            "support_60d": _round(support_60, 4),
            "resistance_60d": _round(resistance_60, 4),
        },
        source="short_term.tdx_indicators (PIT)",
        as_of=str(timing_bars[-1]["trade_date"]) if timing_bars else as_of_date,
    )
    collector.add(
        ref_id="L6.tech.atr14",
        label="ATR14 波动",
        value={"atr14": _round(atr_value, 4), "atr_pct": _round(atr_pct, 6)},
        source="short_term.tdx_indicators",
        as_of=str(timing_bars[-1]["trade_date"]) if timing_bars else as_of_date,
    )
    collector.add(
        ref_id="L6.tech.pattern_recent",
        label="近 20 日 Ch5 技术形态信号",
        value=[
            {
                "trade_date": item.get("trade_date"),
                "pattern_id": item.get("pattern_id"),
                "pattern_cn": item.get("pattern_cn"),
                "signal_type": item.get("signal_type"),
                "direction": item.get("direction"),
                "ref_price": item.get("ref_price"),
                "stop_price": item.get("stop_price"),
            }
            for item in recent_patterns[:10]
        ],
        source="screening.tech_patterns.detect_patterns",
        as_of=str(timing_bars[-1]["trade_date"]) if timing_bars else as_of_date,
    )
    collector.add(
        ref_id="L6.tech.timing_signals",
        label="短线指标/缠论择时摘要",
        value={
            "timing_available": isinstance(timing_payload, Mapping),
            "timing_signal_count": len(timing_signals),
            "recent_bsp_count": len(recent_bsps),
            "latest_bsp": recent_bsps[-1] if recent_bsps else None,
        },
        source="short_term.timing_synthesizer.evaluate_stock_timing",
        as_of=str(timing_bars[-1]["trade_date"]) if timing_bars else as_of_date,
    )
    collector.add(
        ref_id="L6.tech.pit_bar_count",
        label="PIT 有效 K 线数量",
        value={"bars_count": n_bars, "excluded_future": excluded_bars},
        source="stock_diagnosis.engine PIT 截断",
        as_of=as_of_date,
    )

    summary = (
        f"{n_bars} 根 PIT 日线（{price_basis}），收盘 {metrics['last_close']}，"
        f"MA20 {metrics['ma20']}，乖离 "
        f"{(f'{bias20 * 100:.1f}%' if bias20 is not None else '未知')}；"
        f"近 20 日形态偏多 {len(bull_setups)} / 偏空 {len(bear_signals)}；"
        f"择时{'可用' if isinstance(timing_payload, Mapping) else '不可用'}。"
    )
    layer = LayerResult(
        layer_id="L6",
        title="技术面与择时",
        status=status,
        summary=summary,
        theory_basis=[
            "IDEA-012 / 《趋势天哥》Ch5 八大技术形态族",
            "通达信 MyTT 指标",
            "严格 PIT 因果缠论",
        ],
        source_modules=[
            "screening.tech_patterns.detect_patterns",
            "short_term.timing_synthesizer.evaluate_stock_timing",
            "short_term.tdx_indicators",
            "short_term.chan_structure",
        ],
        metrics=metrics,
        signals=signals,
        warnings=warnings,
        evidences=[
            item
            for ref_id, item in collector.registry.items()
            if ref_id not in evidence_refs_before
        ],
        unknowns=unknowns,
        coverage="CH5_MYTT_CHAN"
        if isinstance(timing_payload, Mapping) and patterns_ran
        else "PARTIAL_TECH",
    )
    state: dict[str, Any] = {
        "status": status,
        "last_close": close_now,
        "ma20": ma20_value,
        "atr14": atr_value,
        "bias_ma20": bias20,
        "support_20d": support_20,
        "support_60d": support_60,
        "resistance_20d": resistance_20,
        "resistance_60d": resistance_60,
        "recent_patterns": recent_patterns,
        "bull_setups": bull_setups,
        "bear_signals": bear_signals,
        "latest_bull_signal": latest_bull,
        "latest_bear_signal": latest_bear,
        "one_word_lock": last_locked,
        "active_uptrend_break": any(
            str(item.get("pattern_id", ""))
            in {
                "UPTREND_BREAK_HALF",
                "UPTREND_LIMIT_DOWN_EXIT",
                "UPTREND_BREAK_CLEAR",
                "BIG_YANG_FAIL",
                "DOUBLE_TOP_NECK_BREAK",
            }
            for item in recent_patterns
        ),
        "timing_available": isinstance(timing_payload, Mapping),
    }
    return layer, state


# --------------------------------------------------------------------------- #
# L7 风控闸门与跨层冲突审计
# --------------------------------------------------------------------------- #
def _scope_status(scope: Mapping[str, Any] | None) -> tuple[bool, str]:
    if not scope:
        return False, "NOT_PROVIDED"
    allowed = _first(scope, "allowed", "in_scope", "passed", "eligible", "ok")
    decision_raw = _first(scope, "decision", "status", "verdict", "result", default="")
    decision = str(decision_raw).upper()
    blocked_tokens = ("BLOCK", "REJECT", "OUT_OF_SCOPE", "DENY", "拦截", "禁止", "范围外")
    blocked = (
        scope.get("blocked") is True
        or allowed is False
        or any(token in decision for token in blocked_tokens)
    )
    reason = str(
        _first(scope, "reason", "detail", "message", "note", default=decision_raw or "已提供")
    )
    return blocked, reason


def _build_l7(
    bundle: DiagnosisInputBundle,
    asset_type: AssetType,
    as_of_date: str,
    collector: EvidenceCollector,
    *,
    code: str,
    canonical: str,
    name: str,
    l1_state: Mapping[str, Any],
    l2_state: Mapping[str, Any],
    l4_state: Mapping[str, Any],
    l5_state: Mapping[str, Any],
    l6_state: Mapping[str, Any],
    layers_by_id: Mapping[str, LayerResult],
    policy_context: Mapping[str, Any] | None = None,
) -> tuple[LayerResult, list[CrossLayerConflict], dict[str, Any]]:
    rules = load_discipline_rules()
    l7_evidence_refs_before = set(collector.registry)
    position_rules = _mapping(rules.get("position_rules"))
    discipline_total_cap = float(_to_float(position_rules.get("total_position_max_pct")) or 0.90)
    first_entry_cap = float(_to_float(position_rules.get("first_entry_max_pct")) or 0.20)
    macro_cap = float(_to_float(l1_state.get("effective_cap")) or discipline_total_cap)
    suggested_total_cap = min(macro_cap, discipline_total_cap)
    suggested_first_entry_cap = min(first_entry_cap, suggested_total_cap)

    conflicts: list[CrossLayerConflict] = []
    warnings: list[str] = []
    signals: list[str] = []
    unknowns: list[str] = []

    l6_buy_present = bool(l6_state.get("bull_setups"))
    l2_red = bool(l2_state.get("red_light"))
    l2_status = str(l2_state.get("status", "UNKNOWN"))
    sentiment_stage = str(l2_state.get("sentiment_stage", "UNKNOWN"))
    l1_defensive = bool(l1_state.get("defensive"))
    l1_status = str(l1_state.get("status", "UNKNOWN"))
    bias20 = _to_float(l6_state.get("bias_ma20"))
    l5_red_hits = list(cast(list[Any], l5_state.get("red_hits") or []))
    l6_ref = "L6.tech.pattern_recent"
    l6_refs = [l6_ref] if l6_ref in collector.registry else []
    l2_refs: list[str] = [
        ref for ref in ("L2.market.lights", "L2.sentiment.stage") if ref in collector.registry
    ]
    l1_refs: list[str] = [
        ref for ref in ("L1.macro.position_cap", "L1.macro.slow_clock") if ref in collector.registry
    ]

    # 1. L6 个股技术买点 vs L2 大盘红灯/不可交易/退潮
    if l6_buy_present and (l2_red or l2_status == "BLOCK" or sentiment_stage in {"EBB", "FREEZE"}):
        severity: ConflictSeverity = "HIGH" if (l2_red or l2_status == "BLOCK") else "MEDIUM"
        latest_bull = _mapping(l6_state.get("latest_bull_signal"))
        detail = (
            f"L6 近 20 日出现技术买点 "
            f"{latest_bull.get('pattern_cn', latest_bull.get('pattern_id', ''))}"
            f"（{latest_bull.get('trade_date', '')}），但 L2 大盘环境为 "
            f"{'红灯' if l2_red else l2_status}/{sentiment_stage}"
            f"（可交易性={l2_state.get('tradable')}）。"
        )
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_L6_L2_MARKET_HEADWIND",
                severity=severity,
                layers=["L6", "L2"],
                title="个股技术买点与大盘环境冲突",
                detail=detail,
                evidence_refs=l6_refs + l2_refs,
            )
        )

    # 2. L6 买点 vs L5 公告红旗
    if l6_buy_present and l5_red_hits:
        first_red = _mapping(l5_red_hits[0])
        ann_ref = f"L5.ann.{first_red.get('announcement_id', '')}"
        refs = l6_refs + ([ann_ref] if ann_ref in collector.registry else [])
        refs.append("L5.announcements.summary")
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_L6_L5_ANNOUNCEMENT_REDFLAG",
                severity="HIGH",
                layers=["L6", "L5"],
                title="技术买点与公告红旗冲突",
                detail=(
                    f"L6 技术买点与 L5 公告红旗（{first_red.get('announcement_id')}："
                    f"{','.join(cast(list[str], first_red.get('keywords', [])))}）"
                    "同向出现，须人工核对公告原文。"
                ),
                evidence_refs=[ref for ref in refs if ref in collector.registry],
            )
        )

    # 3. L6 高乖离追高 vs L1 慢时钟防守
    if (
        bias20 is not None
        and bias20 >= CHASE_BIAS_WARN_THRESHOLD
        and (l1_defensive or l1_status in {"WARN", "BLOCK"})
    ):
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_L6_L1_CHASE_VS_DEFENSE",
                severity="HIGH" if bias20 >= CHASE_BIAS_BLOCK_THRESHOLD else "MEDIUM",
                layers=["L6", "L1"],
                title="L6 高乖离追高风险与 L1 慢时钟防守冲突",
                detail=(
                    f"L6 MA20 乖离 {bias20 * 100:.1f}% 处于追高警戒区，同时 L1 处于防守/收紧状态"
                    f"（仓位上限 {int(macro_cap * 100)}%）。"
                ),
                evidence_refs=(
                    [ref for ref in ("L6.tech.levels",) if ref in collector.registry] + l1_refs
                ),
            )
        )

    # 4. L6 买点 vs L1 慢时钟仓位护栏
    if l6_buy_present and l1_defensive:
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_L6_L1_MACRO_CAP",
                severity="MEDIUM",
                layers=["L6", "L1"],
                title="L6 买点与 L1 慢时钟仓位护栏冲突",
                detail=(
                    f"L6 出现技术买点，但 L1 慢时钟/政策处于防守状态，建议总仓位上限收紧至 "
                    f"{int(macro_cap * 100)}%。"
                ),
                evidence_refs=l6_refs + l1_refs,
            )
        )

    # 5. L6 买点 vs L5 结构化供给风险（按需 F10 解禁/减持/质押/商誉/业绩预告）
    supply_red = [
        cast(Mapping[str, Any], flag)
        for flag in cast(list[Any], l5_state.get("supply_red_flags") or [])
        if isinstance(flag, Mapping)
    ]
    supply_warn = [
        cast(Mapping[str, Any], flag)
        for flag in cast(list[Any], l5_state.get("supply_warnings") or [])
        if isinstance(flag, Mapping)
    ]
    if l6_buy_present and (supply_red or supply_warn):
        supply_codes = [str(flag.get("code")) for flag in [*supply_red, *supply_warn]]
        supply_refs: list[str] = [
            ref
            for ref in (
                "L5.supply.unlocks",
                "L5.supply.holder_changes",
                "L5.supply.pledges",
                "L5.supply.forecasts",
                "L5.supply.goodwill",
            )
            if ref in collector.registry
        ]
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_L6_L5_SUPPLY_RISK",
                severity="HIGH" if supply_red else "MEDIUM",
                layers=["L6", "L5"],
                title="技术买点与 L5 结构化供给风险冲突",
                detail=(
                    f"L6 近 20 日出现技术买点，但 L5 按需 F10 供给排雷检出："
                    f"{', '.join(supply_codes)}（红旗 {len(supply_red)} / "
                    f"黄旗 {len(supply_warn)}）。"
                ),
                evidence_refs=l6_refs + supply_refs,
            )
        )

    # 6. L6 买点 vs L4 财报深度排雷（连续亏损/现金流严重背离/银行高风险）
    trap_codes = [
        str(item)
        for item in cast(list[Any], l4_state.get("financial_trap_codes") or [])
        if item is not None
    ]
    ondemand_status = str(l4_state.get("ondemand_status") or "")
    if l6_buy_present and (trap_codes or ondemand_status == "BLOCK"):
        l4_refs: list[str] = [
            ref
            for ref in ("L4.stock.fundamentals", "L4.stock.ondemand_f10")
            if ref in collector.registry
        ]
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_L6_L4_FINANCIAL_TRAP",
                severity="HIGH" if trap_codes else "MEDIUM",
                layers=["L6", "L4"],
                title="技术买点与 L4 财报深度排雷冲突",
                detail=(
                    f"L6 出现技术买点，但 L4 按需 F10 财报排雷状态 "
                    f"{ondemand_status or 'UNKNOWN'}"
                    + (f"，触发：{', '.join(trap_codes)}" if trap_codes else "")
                    + "。"
                ),
                evidence_refs=l6_refs + l4_refs,
            )
        )

    # 7. ETF 流动性不足
    if asset_type == "ETF" and bool(l4_state.get("liquidity_insufficient")):
        avg20 = _to_float(l4_state.get("avg20_amount"))
        threshold = _to_float(l4_state.get("threshold"))
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_L4_ETF_LIQUIDITY",
                severity="HIGH",
                layers=["L4", "L7"],
                title="ETF 流动性不足门槛",
                detail=(
                    f"ETF 20 日均成交额 {avg20} 元低于门槛 {threshold} 元，"
                    "触发影子实验室 ETF 流动性准入拦截。"
                ),
                evidence_refs=[
                    ref
                    for ref in ("L4.etf.avg20_amount", "L4.etf.classification")
                    if ref in collector.registry
                ],
            )
        )

    # 6. T07 scope check
    scope_blocked, scope_detail = _scope_status(bundle.scope_check)
    if scope_blocked:
        if "L7.scope_check" not in collector.registry:
            collector.add(
                ref_id="L7.scope_check",
                label="T07 投资范围校验",
                value={
                    "blocked": True,
                    "detail": scope_detail,
                    "raw": dict(bundle.scope_check or {}),
                },
                source="T07 投资范围校验",
                as_of=as_of_date,
            )
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_T07_SCOPE_BLOCKED",
                severity="HIGH",
                layers=["L7"],
                title="T07 投资范围校验拦截",
                detail=f"T07 范围校验返回拦截：{scope_detail}",
                evidence_refs=["L7.scope_check"],
            )
        )

    # 7. ST hard redline
    st_name = "ST" in name.upper()
    if st_name:
        conflicts.append(
            CrossLayerConflict(
                conflict_id="CONFLICT_L7_REDLINE_NO_ST",
                severity="HIGH",
                layers=["L7", "L4"],
                title="ST 风险警示股触发不碰 ST 红线",
                detail=f"标的名称 {name!r} 含 ST，触发 IDEA-009 第 1 条红线 NO_ST。",
                evidence_refs=[
                    ref
                    for ref in ("L4.stock.fundamentals", "L6.price.close")
                    if ref in collector.registry
                ],
            )
        )

    # 7b. V3 macro policy storyline / user anchor advisory flags (never auto block)
    policy_advisory_flags: list[dict[str, Any]] = []
    if policy_context is not None:
        pending_ids = [
            str(item)
            for item in cast(
                list[Any], policy_context.get("pending_enacting_rule_storylines") or []
            )
        ]
        target_exposure = _mapping(policy_context.get("target_exposure"))
        anchors_info = _mapping(policy_context.get("user_policy_anchors"))
        zero_hit_count = int(_to_float(target_exposure.get("zero_hit_count")) or 0)
        if pending_ids:
            policy_advisory_flags.append(
                {
                    "flag_id": "MACRO_STORYLINE_PENDING_RULE",
                    "detail": (
                        "存在待刊登执行细则的宏观政策故事线："
                        f"{'、'.join(pending_ids)}（PENDING_ENACTING_RULE，"
                        "L2 线索不得充当 L1 已实施证据）"
                    ),
                    "storyline_ids": pending_ids,
                    "advisory_status": "ADVISORY_PENDING_HUMAN_SIGNOFF",
                    "auto_trim": False,
                    "auto_sell": False,
                    "conclude_alone_allowed": False,
                }
            )
        if zero_hit_count > 0:
            policy_advisory_flags.append(
                {
                    "flag_id": "MACRO_SCREENING_ZERO_HIT_NOT_RISK_FREE",
                    "detail": (
                        f"L1 官方原件实体筛查零命中 {zero_hit_count} 条；"
                        "未命中 ≠ 无风险（仅覆盖少数关键规则抓取正文），需人工持续跟踪。"
                    ),
                    "zero_hit_count": zero_hit_count,
                    "advisory_status": "ADVISORY_PENDING_HUMAN_SIGNOFF",
                    "auto_trim": False,
                    "auto_sell": False,
                    "conclude_alone_allowed": False,
                }
            )
        policy_advisory_flags.append(
            {
                "flag_id": "MACRO_EXPOSURE_UNQUANTIFIED",
                "detail": (
                    "缺乏 affected_amount/total_amount 与币种/报告期，"
                    "企业政策敞口占比保持 UNKNOWN，不编造利润影响数，不覆盖 supply_stage。"
                ),
                "exposure_share": "UNKNOWN",
                "advisory_status": "ADVISORY_PENDING_HUMAN_SIGNOFF",
                "auto_trim": False,
                "auto_sell": False,
                "conclude_alone_allowed": False,
            }
        )
        if bool(anchors_info.get("matched_active_bearish")):
            bearish_ids = [
                str(item.get("event_id"))
                for item in cast(list[Any], anchors_info.get("matched_active") or [])
                if isinstance(item, Mapping)
                and str(cast(Mapping[str, Any], item).get("transmission_direction")).upper()
                == "BEARISH"
            ]
            policy_advisory_flags.append(
                {
                    "flag_id": "USER_ANCHOR_SUPPLY_CONFLICT_REVIEW",
                    "detail": (
                        "PIT 活跃偏空用户事件锚命中所属行业："
                        f"{'、'.join(bearish_ids) or '已命中'}；"
                        "仅提示人工复核，不覆盖 supply_stage，不自动减仓/卖出。"
                    ),
                    "event_ids": bearish_ids,
                    "advisory_status": "ADVISORY_PENDING_HUMAN_SIGNOFF",
                    "auto_trim": False,
                    "auto_sell": False,
                    "conclude_alone_allowed": False,
                }
            )

        l3_layer = layers_by_id.get("L3")
        l3_exposure = _mapping(l3_layer.metrics.get("macro_policy_exposure")) if l3_layer else {}
        l3_anchors = _mapping(l3_layer.metrics.get("user_policy_anchors")) if l3_layer else {}
        mapping_active = bool(l3_exposure.get("policy_mapping_active"))
        bearish_active = bool(l3_anchors.get("matched_active_bearish"))
        if l6_buy_present and (mapping_active or bearish_active):
            policy_refs = list(l6_refs)
            for ref in (
                "L3.policy.exposure",
                "L3.policy.user_anchors",
                "L1.policy.storylines",
                "L1.policy.scenarios",
            ):
                if ref in collector.registry and ref not in policy_refs:
                    policy_refs.append(ref)
            bases: list[str] = []
            if mapping_active:
                bases.append("L3 命中活跃政策故事线映射/官方原件筛查")
            if bearish_active:
                bases.append("L3 命中 PIT 活跃偏空用户事件锚")
            conflicts.append(
                CrossLayerConflict(
                    conflict_id="CONFLICT_L6_L1_POLICY_EXPOSURE_REVIEW",
                    severity="MEDIUM",
                    layers=["L6", "L1"],
                    title="L6 技术买点与宏观政策暴露/用户事件锚需人工复核",
                    detail=(
                        f"L6 出现技术买点，同时 {'；'.join(bases)}。"
                        "政策传导方向保持 UNKNOWN、敞口未量化，需人工复核政策传导与敞口"
                        "（仅提示，不自动阻断、不自动卖出）。"
                    ),
                    evidence_refs=policy_refs,
                )
            )
        if policy_advisory_flags:
            warnings.append(
                "宏观政策/用户事件锚提示项（ADVISORY_PENDING_HUMAN_SIGNOFF）："
                + "；".join(str(flag["flag_id"]) for flag in policy_advisory_flags)
                + "（仅人工复核提示，不自动阻断或自动卖出）。"
            )

    # Reference stop levels from L6
    close_now = _to_float(l6_state.get("last_close"))
    ma20_value = _to_float(l6_state.get("ma20"))
    atr_value = _to_float(l6_state.get("atr14"))
    support_20 = _to_float(l6_state.get("support_20d"))
    stop_references: dict[str, Any] = {
        "near_20d_low": {
            "price": _round(support_20, 4),
            "basis": "近 20 日最低价",
        },
        "ma20": {
            "price": _round(ma20_value, 4),
            "basis": "MA20 生命线",
        },
        "two_atr": {
            "price": _round(
                (close_now - 2.0 * atr_value) if (close_now and atr_value) else None, 4
            ),
            "basis": "收盘价 - 2×ATR14",
        },
    }

    # Discipline gate integration
    plan_provided = bundle.trade_plan is not None
    precheck = bundle.discipline_precheck_stock
    discipline_result: dict[str, Any] | None = None
    discipline_error: str | None = None
    precheck_summary: dict[str, Any] | None = None
    blocked_ids: list[str] = []

    if plan_provided and bundle.trade_plan is not None:
        plan = bundle.trade_plan
        latest_bull = _mapping(l6_state.get("latest_bull_signal"))
        inferred_setup = None
        latest_pid = latest_bull.get("pattern_id")
        if isinstance(latest_pid, str):
            inferred_setup = _PATTERN_TO_SETUP.get(latest_pid, latest_pid)
        setup_type = plan.setup_type or inferred_setup or "MA20_GENERIC"
        anchors: dict[str, Any] = {"ma20": ma20_value}
        latest_stop = _to_float(latest_bull.get("stop_price"))
        if latest_stop is not None:
            anchors["pattern_stop_price"] = latest_stop
        plan_payload: dict[str, Any] = {
            "code": code,
            "name": name,
            "as_of_date": as_of_date,
            "position_pct": plan.position_pct,
            "proposed_total_position_pct": plan.proposed_total_position_pct,
            "setup_type": setup_type,
            "take_profit_method": plan.take_profit_method,
            "entry_price_hfq": plan.planned_buy_price,
            "stop_price_hfq": plan.stop_loss_price,
            "anchors": anchors,
            "reasons": plan.reasons,
            "uses_leverage_or_debt": plan.uses_leverage_or_debt,
            "news_only": plan.news_only,
            "chart_confirmed": plan.chart_confirmed,
            "fear_bias": plan.fear_bias,
        }
        stock_norm: dict[str, Any] = {
            "code": code,
            "name": name,
            "raw_close": close_now,
            "hfq_close": close_now,
            "ma20_hfq": ma20_value,
            "close_above_ma20": bool(close_now and ma20_value and close_now >= ma20_value),
            "bias_ma20": bias20,
            "has_active_uptrend_break_10d": bool(l6_state.get("active_uptrend_break")),
            "st_redline_reject": st_name,
            "ch5_recent_sorted": list(
                sorted(
                    cast(list[dict[str, Any]], l6_state.get("recent_patterns") or []),
                    key=lambda item: str(item.get("trade_date", "")),
                    reverse=True,
                )
            ),
            "latest_bull_signal": l6_state.get("latest_bull_signal"),
            "latest_bear_signal": l6_state.get("latest_bear_signal"),
        }
        market_ctx = {
            "macro_cycle": dict(cast(Mapping[str, Any], l1_state.get("resolved_macro") or {}))
        }
        sector_ctx = {
            "status": "UNKNOWN"
            if layers_by_id["L3"].status == "UNKNOWN"
            else layers_by_id["L3"].status,
        }
        try:
            discipline_result = evaluate_pre_trade_plan(
                plan_payload, rules, stock_norm, market_ctx, sector_ctx
            )
            redlines = _mapping(discipline_result.get("redlines"))
            blocked_ids = [str(item) for item in cast(list[Any], redlines.get("blocked_ids") or [])]
        except Exception as exc:  # noqa: BLE001
            discipline_error = f"{type(exc).__name__}: {exc}"
            warnings.append("IDEA-009 纪律闸门执行失败，已降级。")

    if isinstance(precheck, Mapping):
        pre = dict(precheck)
        pre_verdict = _first(pre, "verdict", "decision", "status")
        pre_blocked = _first(pre, "blocked_ids")
        if pre_blocked is None:
            pre_redlines = _mapping(pre.get("redlines"))
            pre_blocked = pre_redlines.get("blocked_ids")
        pre_blocked_list = [
            str(item) for item in cast(list[Any], pre_blocked or []) if item is not None
        ]
        if not blocked_ids:
            blocked_ids = pre_blocked_list
        precheck_summary = {
            "verdict": pre_verdict,
            "blocked_ids": pre_blocked_list,
            "stop_plan": pre.get("stop_plan"),
            "macro_position_cap": pre.get("macro_position_cap"),
            "raw_keys": sorted(pre.keys()),
        }
        collector.add(
            ref_id="L7.discipline_precheck",
            label="既有纪律预检结果",
            value=precheck_summary,
            source="discipline_precheck_stock",
            as_of=as_of_date,
        )

    if discipline_result is not None:
        collector.add(
            ref_id="L7.discipline.verdict",
            label="IDEA-009 七红线预检结论",
            value={
                "verdict": discipline_result.get("verdict"),
                "blocked_ids": blocked_ids,
                "stop_plan_status": _mapping(discipline_result.get("stop_plan")).get("status"),
                "stop_price_hfq": _mapping(discipline_result.get("stop_plan")).get(
                    "stop_price_hfq"
                ),
            },
            source="research_audit.discipline_gate.evaluate_pre_trade_plan",
            as_of=as_of_date,
        )
    if (
        bundle.scope_check is not None
        and not scope_blocked
        and "L7.scope_check" not in collector.registry
    ):
        collector.add(
            ref_id="L7.scope_check",
            label="T07 投资范围校验",
            value={"blocked": False, "detail": scope_detail},
            source="T07 投资范围校验",
            as_of=as_of_date,
        )
    collector.add(
        ref_id="L7.position_cap",
        label="建议仓位上限（慢时钟与纪律较严者）",
        value={
            "macro_effective_cap": macro_cap,
            "discipline_total_cap": discipline_total_cap,
            "suggested_total_position_cap": suggested_total_cap,
            "suggested_first_entry_cap": suggested_first_entry_cap,
        },
        source="2×2 双时钟仓位护栏 + IDEA-009 position_rules",
        as_of=as_of_date,
    )
    collector.add(
        ref_id="L7.stop_references",
        label="参考止损位与依据",
        value=stop_references,
        source="L6 技术位（近20日低点/MA20/2×ATR）",
        as_of=as_of_date,
    )

    high_conflicts = [item for item in conflicts if item.severity == "HIGH"]
    pre_verdict_text = str((precheck_summary or {}).get("verdict") or "").upper()
    plan_verdict_raw = discipline_result.get("verdict") if discipline_result else None
    plan_verdict = str(plan_verdict_raw) if plan_verdict_raw is not None else None

    hard_block = (
        scope_blocked
        or st_name
        or bool(high_conflicts)
        or bool(blocked_ids)
        or "BLOCK" in pre_verdict_text
    )
    if hard_block:
        status: LayerStatus = "BLOCK"
        if blocked_ids:
            warnings.append(f"纪律红线触发：{', '.join(blocked_ids)}")
        if high_conflicts:
            warnings.append(f"存在 {len(high_conflicts)} 条高风险跨层冲突。")
    elif conflicts or (plan_verdict is not None and plan_verdict != "PLAN_APPROVED_FOR_HUMAN_SIGN"):
        status = "WARN"
        if plan_verdict is not None:
            warnings.append(f"交易计划纪律预检结论：{plan_verdict}（需人工复核或修订计划）。")
    else:
        status = "PASS"

    if not plan_provided:
        unknowns.append("未提供 TradePlanInput，七红线逐条预检未执行（仅做跨层冲突扫描）。")
    if discipline_error:
        unknowns.append(f"IDEA-009 纪律闸门降级原因：{discipline_error}")

    if conflicts:
        signals.append(
            "跨层冲突：" + "；".join(f"{item.conflict_id}({item.severity})" for item in conflicts)
        )
    signals.append(
        f"建议总仓位上限 {int(round(suggested_total_cap * 100))}%"
        f"（慢时钟 {int(round(macro_cap * 100))}% "
        f"与纪律 {int(round(discipline_total_cap * 100))}% 取较严者），"
        f"首仓上限 {int(round(suggested_first_entry_cap * 100))}%。"
    )
    if precheck_summary:
        signals.append(f"既有纪律预检结论：{precheck_summary.get('verdict')}")

    metrics: dict[str, Any] = {
        "conflict_count": len(conflicts),
        "high_conflict_count": len(high_conflicts),
        "conflicts": [item.to_dict() for item in conflicts],
        "plan_provided": plan_provided,
        "stop_references": stop_references,
        "suggested_total_position_cap": round(suggested_total_cap, 4),
        "suggested_first_entry_cap": round(suggested_first_entry_cap, 4),
        "macro_effective_cap": round(macro_cap, 4),
        "discipline_total_cap": round(discipline_total_cap, 4),
        "discipline_verdict": plan_verdict,
        "discipline_blocked_ids": blocked_ids,
        "discipline_redlines": (
            _mapping(discipline_result.get("redlines")).get("results")
            if discipline_result
            else None
        ),
        "discipline_stop_plan": discipline_result.get("stop_plan") if discipline_result else None,
        "discipline_macro_position_cap": (
            discipline_result.get("macro_position_cap") if discipline_result else None
        ),
        "discipline_precheck": precheck_summary,
        "scope_blocked": scope_blocked,
        "scope_detail": scope_detail,
        "st_name": st_name,
        "policy_advisory_flags": policy_advisory_flags,
        "policy_context_provided": policy_context is not None,
    }

    summary = (
        f"跨层冲突 {len(conflicts)} 条（高风险 {len(high_conflicts)}），"
        f"建议总仓位上限 {int(round(suggested_total_cap * 100))}%，"
        + (
            f"七红线预检={plan_verdict}，拦截={blocked_ids}。"
            if plan_provided
            else "未提供交易计划。"
        )
    )
    layer = LayerResult(
        layer_id="L7",
        title="风控闸门与跨层冲突审计",
        status=status,
        summary=summary,
        theory_basis=["IDEA-009 买前七红线与止损换算", "证据约束论证图守门员", "T07 投资范围校验"],
        source_modules=[
            "research_audit.discipline_gate.evaluate_pre_trade_plan",
            "research_audit.thesis_audit_engine",
            "stock_diagnosis.engine._build_l7",
        ],
        metrics=metrics,
        signals=signals,
        warnings=warnings,
        evidences=[
            item
            for ref_id, item in collector.registry.items()
            if ref_id not in l7_evidence_refs_before
        ],
        unknowns=unknowns,
        coverage="FULL_PLAN_AUDIT" if plan_provided else "CONFLICTS_ONLY",
    )
    return (
        layer,
        conflicts,
        {
            "stop_references": stop_references,
            "suggested_total_cap": suggested_total_cap,
            "conflicts": [item.to_dict() for item in conflicts],
        },
    )


# --------------------------------------------------------------------------- #
# L8 规则总览
# --------------------------------------------------------------------------- #
def _build_summary(
    *,
    code: str,
    name: str,
    asset_type: AssetType,
    layers: Sequence[LayerResult],
    conflicts: Sequence[CrossLayerConflict],
    l6_state: Mapping[str, Any],
    l7_state: Mapping[str, Any],
) -> dict[str, Any]:
    layer_matrix = [
        {
            "layer_id": layer.layer_id,
            "title": layer.title,
            "status": layer.status,
            "coverage": layer.coverage,
        }
        for layer in layers
    ]
    statuses = {layer.layer_id: layer.status for layer in layers}
    core_statuses = [
        statuses[layer.layer_id]
        for layer in layers
        if layer.layer_id in {"L1", "L2", "L3", "L4", "L5", "L6"}
    ]
    any_block = any(status == "BLOCK" for status in statuses.values())
    any_high_conflict = any(item.severity == "HIGH" for item in conflicts)
    core_known = [status for status in core_statuses if status not in {"UNKNOWN", "NA"}]

    if any_block or any_high_conflict:
        stance: OverallStance = "CONFLICT_OR_RISK_DOMINANT"
    elif len(core_known) < 3 or statuses.get("L6") == "UNKNOWN":
        stance = "INSUFFICIENT_EVIDENCE"
    elif any(status == "WARN" for status in statuses.values()) or any(
        item.severity == "MEDIUM" for item in conflicts
    ):
        stance = "CAUTIOUS_WATCH"
    else:
        stance = "FAVORABLE_RESEARCH_SETUP"

    strengths: list[str] = []
    risks: list[str] = []
    for layer in layers:
        if layer.status == "PASS":
            for signal in layer.signals:
                strengths.append(f"{layer.layer_id}: {signal}")
        elif layer.status in {"WARN", "BLOCK"}:
            for warning in layer.warnings:
                risks.append(f"{layer.layer_id}: {warning}")
            for signal in layer.signals:
                if layer.layer_id == "L6" and layer.status == "WARN":
                    risks.append(f"{layer.layer_id}: {signal}")
    for conflict in conflicts:
        risks.append(f"{conflict.layers}/{conflict.conflict_id}: {conflict.title}")
    strengths = list(dict.fromkeys(strengths))[:12]
    risks = list(dict.fromkeys(risks))[:15]

    watch_conditions: list[str] = []
    ma20_value = l6_state.get("ma20")
    support_20 = l6_state.get("support_20d")
    if ma20_value is not None or support_20 is not None:
        watch_conditions.append(
            f"若收盘跌破 MA20（{_round(_to_float(ma20_value), 4)}）或近 20 日低点"
            f"（{_round(_to_float(support_20), 4)}），技术面转弱需复核诊断。"
        )
    suggested_cap = _to_float(l7_state.get("suggested_total_cap"))
    if suggested_cap is not None:
        watch_conditions.append(
            f"总仓位遵守较严上限：不超过 {int(round(suggested_cap * 100))}%"
            "（慢时钟与纪律规则取较严者）。"
        )
    watch_conditions.append("观察大盘三色灯是否转黄/转红，以及短线情绪是否进入退潮（EBB）。")
    if asset_type == "ETF":
        watch_conditions.append("跟踪 ETF 20 日均成交额是否持续高于 5000 万元流动性门槛。")
    watch_conditions.append(
        "若公告出现减持/立案/问询/诉讼/退市/ST/预亏/商誉减值/违规担保/冻结等红旗词，需人工核对原文。"
    )

    invalidation_draft: list[str] = []
    stop_refs = _mapping(l7_state.get("stop_references"))
    two_atr = _mapping(stop_refs.get("two_atr")).get("price")
    ma20_ref = _mapping(stop_refs.get("ma20")).get("price")
    low_ref = _mapping(stop_refs.get("near_20d_low")).get("price")
    if ma20_ref is not None or low_ref is not None or two_atr is not None:
        invalidation_draft.append(
            f"参考失效条件：收盘跌破 MA20（{ma20_ref}）或近 20 日低点（{low_ref}）；"
            f"若跌破 2×ATR 参考位（{two_atr}）则技术结构视为失效（仅研究用失效草稿，需人工确认）。"
        )
    invalidation_draft.append(
        "若 L1 慢时钟转入过热/顶部警戒或总仓位上限收紧，本诊断结论自动降级复核。"
    )

    missing_evidence: list[str] = []
    for layer in layers:
        for unknown in layer.unknowns:
            missing_evidence.append(f"{layer.layer_id}: {unknown}")
    missing_evidence = list(dict.fromkeys(missing_evidence))[:30]

    headline = (
        f"{name or code}（{code}）{asset_type} 一键诊股：{_OVERALL_STANCE_CN[stance]}；"
        f"技术面={statuses.get('L6', 'UNKNOWN')}，基本面/结构={statuses.get('L4', 'UNKNOWN')}，"
        f"跨层冲突 {len(conflicts)} 项"
        f"（高风险 {sum(1 for c in conflicts if c.severity == 'HIGH')} 项）。"
    )
    return {
        "overall_stance": stance,
        "overall_stance_cn": _OVERALL_STANCE_CN[stance],
        "layer_matrix": layer_matrix,
        "strengths": strengths,
        "risks": risks,
        "watch_conditions": watch_conditions,
        "invalidation_draft": invalidation_draft,
        "missing_evidence": missing_evidence,
        "headline": headline,
    }


# --------------------------------------------------------------------------- #
# Public entry
# --------------------------------------------------------------------------- #
def _v2_price_unadjusted(bundle: DiagnosisInputBundle, as_of_date: str) -> float | None:
    """Resolve an unadjusted last price for the optional IDEA-005 V2 L4 block."""

    quote = _mapping(bundle.quote_snapshot)
    for key in ("close", "last_close", "price", "raw_close"):
        value = _to_float(quote.get(key))
        if value is not None and value > 0:
            return value
    candidates: list[tuple[str, float]] = []
    for bar in bundle.daily_bars:
        if not isinstance(bar, Mapping):
            continue
        day = _norm_date(_first(bar, "trade_date", "date"))
        close_p = _to_float(bar.get("close"))
        if day is not None and close_p is not None and close_p > 0 and day <= as_of_date:
            candidates.append((day, close_p))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[-1][1]


def run_stock_diagnosis(
    bundle: DiagnosisInputBundle,
    *,
    include_expectation_v2: bool = False,
    expectation_v2_payload: Mapping[str, Any] | None = None,
    expectation_v2_context_port: ContextAnchorPort | None = None,
    expectation_v2_journal_entries: Sequence[Mapping[str, Any]] = (),
    expectation_v2_allow_demo_journal: bool = False,
    expectation_v2_hfq_bars: Sequence[Mapping[str, Any]] | None = None,
    expectation_v2_index_bars: Sequence[Mapping[str, Any]] | None = None,
    expectation_v2_dividends: Sequence[Mapping[str, Any]] | None = None,
) -> DiagnosisReport:
    """Run the deterministic 8-layer diagnosis and return an immutable report.

    The optional IDEA-005 V2 expectation-gap block is attached to L4 only when
    ``expectation_v2_payload`` or ``include_expectation_v2=True`` is explicitly
    passed.  Without them every field and ``deterministic_sha256`` is unchanged.
    """

    as_of_date = _norm_date(bundle.as_of_date)
    if as_of_date is None:
        raise ValueError(f"invalid as_of_date: {bundle.as_of_date!r}; expected YYYY-MM-DD")
    code = bundle.code.strip()
    if not code:
        raise ValueError("bundle.code must be non-empty")
    canonical = bundle.canonical.strip() or code
    name = bundle.name.strip()
    asset_type = _detect_asset_type(code, bundle.asset_type, name)

    bars_pit, excluded_bars, invalid_bars = _prepare_bars(bundle.daily_bars, as_of_date)
    timing_bars, invalid_ohlc = _normalize_bars(bars_pit)
    invalid_bars += invalid_ohlc
    announcements_pit, announcement_stats = _pit_filter_announcements(
        bundle.announcements, as_of_date
    )
    news_pit, news_stats = _pit_filter_records(
        bundle.news_catalysts,
        as_of_date,
        date_keys=("date", "published_at", "publish_date", "time"),
    )

    collector = EvidenceCollector()
    policy_context = _build_policy_context(bundle, as_of_date, code)
    expectation_v2_block: dict[str, Any] | None = None
    if expectation_v2_payload is not None:
        if not isinstance(expectation_v2_payload, Mapping):
            raise ValueError("expectation_v2_payload must be a mapping")
        expectation_v2_block = dict(expectation_v2_payload)
    elif include_expectation_v2:
        f10_bundle = _mapping(bundle.ondemand_f10)
        f10_profile = _mapping(f10_bundle.get("company_profile"))
        v2_is_bank = bool(f10_bundle.get("is_bank")) or bool(f10_profile.get("is_bank"))
        v2_quote = _mapping(bundle.quote_snapshot)
        expectation_v2_block = evaluate_expectation_v2_for_l4(
            f10_bundle,
            as_of_date=as_of_date,
            symbol=canonical or code,
            name=name or code,
            asset_type=asset_type,
            is_bank=v2_is_bank if asset_type != "ETF" else False,
            price_unadjusted=_v2_price_unadjusted(bundle, as_of_date),
            pe_ttm=_to_float(_first(v2_quote, "pe_ttm", "pe", "pe_ratio")),
            pb=_to_float(_first(v2_quote, "pb", "pb_ratio")),
            daily_bars=bundle.daily_bars,
            hfq_bars=expectation_v2_hfq_bars,
            index_bars=expectation_v2_index_bars,
            dividends=expectation_v2_dividends,
            context_port=expectation_v2_context_port,
            journal_entries=expectation_v2_journal_entries,
            allow_demo_journal=expectation_v2_allow_demo_journal,
        )

    l1, l1_state = _build_l1(bundle, as_of_date, collector, policy_context)
    l2, l2_state = _build_l2(bundle, as_of_date, collector)
    l3, _l3_state = _build_l3(
        bundle,
        asset_type,
        as_of_date,
        collector,
        code=code,
        name=name,
        policy_context=policy_context,
    )
    if asset_type == "ETF":
        l4, l4_state = _build_l4_etf(
            bundle,
            as_of_date,
            collector,
            code=code,
            name=name,
            bars=timing_bars,
            expectation_v2_block=expectation_v2_block,
        )
    else:
        l4, l4_state = _build_l4_stock(
            bundle,
            as_of_date,
            collector,
            code=code,
            name=name,
            bars=timing_bars,
            expectation_v2_block=expectation_v2_block,
        )
    l5, l5_state = _build_l5(
        bundle,
        asset_type,
        as_of_date,
        collector,
        announcements=announcements_pit,
        announcement_stats=announcement_stats,
        news_items=news_pit,
        news_stats=news_stats,
        l4_state=l4_state,
    )
    l6, l6_state = _build_l6(
        bundle,
        as_of_date,
        collector,
        code=code,
        sentiment_stage=str(l2_state.get("sentiment_stage", "UNKNOWN")),
        timing_bars=timing_bars,
        excluded_bars=excluded_bars,
        invalid_bars=invalid_bars,
    )
    layers_so_far = [l1, l2, l3, l4, l5, l6]
    layers_by_id = {layer.layer_id: layer for layer in layers_so_far}
    l7, conflicts, l7_state = _build_l7(
        bundle,
        asset_type,
        as_of_date,
        collector,
        code=code,
        canonical=canonical,
        name=name,
        l1_state=l1_state,
        l2_state=l2_state,
        l4_state=l4_state,
        l5_state=l5_state,
        l6_state=l6_state,
        layers_by_id=layers_by_id,
        policy_context=policy_context,
    )
    layers = [l1, l2, l3, l4, l5, l6, l7]
    assert [layer.layer_id for layer in layers] == list(DIAGNOSIS_LAYER_ORDER)

    summary = _build_summary(
        code=code,
        name=name,
        asset_type=asset_type,
        layers=layers,
        conflicts=conflicts,
        l6_state=l6_state,
        l7_state=l7_state,
    )

    provenance: dict[str, Any] = dict(bundle.input_provenance)
    provenance.update(
        {
            "as_of_date": as_of_date,
            "price_basis": bundle.price_basis or "TDX_UNADJUSTED",
            "bars_input_count": len(bundle.daily_bars),
            "bars_used_count": len(timing_bars),
            "bars_excluded_future": excluded_bars,
            "bars_invalid": invalid_bars,
            "announcements_stats": announcement_stats,
            "news_stats": news_stats,
            "engine_version": ENGINE_VERSION,
            "schema": SCHEMA_VERSION,
        }
    )
    if policy_context is not None:
        provenance["macro_policy_context_provided"] = True
        provenance["macro_policy_source_kind"] = policy_context.get("source_kind")
        provenance["macro_policy_target_matched"] = bool(
            _mapping(policy_context.get("target_exposure")).get("matched")
        )
    if bundle.ondemand_f10 is not None:
        ondemand_input = _mapping(bundle.ondemand_f10)
        provenance["ondemand_f10_provided"] = True
        provenance["ondemand_f10_secucode"] = ondemand_input.get("secucode")
        provenance["ondemand_f10_is_bank"] = bool(ondemand_input.get("is_bank"))

    report_payload: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "engine_version": ENGINE_VERSION,
        "as_of_date": as_of_date,
        "code": code,
        "canonical": canonical,
        "name": name,
        "asset_type": asset_type,
        "price_basis": bundle.price_basis or "TDX_UNADJUSTED",
        "governance": default_governance(ai_used=False),
        "input_provenance": provenance,
        "layers": [layer.to_dict() for layer in layers],
        "conflicts": [conflict.to_dict() for conflict in conflicts],
        "summary": summary,
        "evidence_registry": {
            ref_id: item.to_dict() for ref_id, item in collector.registry.items()
        },
    }
    sha256 = compute_deterministic_sha256(report_payload)
    safe_code = re.sub(r"[^A-Za-z0-9]", "", code) or "UNK"
    diag_run_id = f"diag_{as_of_date.replace('-', '')}_{safe_code}_{sha256[:10]}"
    created_at = datetime.now(UTC).isoformat(timespec="seconds")

    return DiagnosisReport(
        diag_run_id=diag_run_id,
        schema=SCHEMA_VERSION,
        engine_version=ENGINE_VERSION,
        created_at=created_at,
        as_of_date=as_of_date,
        code=code,
        canonical=canonical,
        name=name,
        asset_type=asset_type,
        price_basis=bundle.price_basis or "TDX_UNADJUSTED",
        governance=default_governance(ai_used=False),
        input_provenance=provenance,
        layers=layers,
        conflicts=conflicts,
        summary=summary,
        evidence_registry=dict(collector.registry),
        deterministic_sha256=sha256,
    )


__all__ = ["run_stock_diagnosis"]
