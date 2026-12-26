"""Deterministic title structural classifier & 6-state source provenance grader.

Pure functions with zero network and zero LLM calls. Structural classification
reads only announcement titles; it never judges bullish/bearish impact and never
back-propagates post-event stock returns into event importance.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from trading_system.event_price_loop.models import (
    CATALYST_CLASS_CN,
    SOURCE_ORIGIN_CN,
    SourceOrigin,
)

DEFAULT_RULES_PATH: Final[Path] = (
    Path(__file__).resolve().parent / "configs" / "v1_m35_enrichment_rules.json"
)


def load_m35_rules(rules_path: Path | None = None) -> dict[str, Any]:
    path = rules_path or DEFAULT_RULES_PATH
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError(f"Invalid M3.5 rules JSON at {path}")
    return parsed


def stable_event_id(code: str, published_date: str, title: str, source_system: str = "") -> str:
    """Compute deterministic idempotent event ID for append-only deduplication."""

    norm_title = " ".join(str(title or "").strip().split())
    body = f"{code.strip().upper()}|{published_date.strip()[:10]}|{norm_title}|{source_system}"
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return f"epl_{digest}"


def classify_announcement_title(
    title: str,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Structurally classify an announcement title (procedural -> hard -> scheduled -> routine)."""

    cfg = rules if rules is not None else load_m35_rules()
    text = str(title or "").strip()
    cls_cfg = cfg["classification"]
    tier_enum = cfg["tier_enum"]
    tier_map = cls_cfg["tier_mapping"]

    for pat in cls_cfg.get("procedural_routine_patterns") or ():
        if pat and pat in text:
            tier = str(tier_map["routine"])
            return {
                "tier": tier,
                "tier_cn": str(tier_enum[tier]),
                "catalyst_class": "ROUTINE",
                "catalyst_class_cn": CATALYST_CLASS_CN["ROUTINE"],
                "action_tag": "GOVERNANCE_ROUTINE",
                "action_label_cn": "常规治理/程序性公告",
                "matched_keyword": str(pat),
            }

    for rule in cls_cfg.get("hard_event_rules") or ():
        for kw in rule.get("keywords") or ():
            if kw and kw in text:
                tier = str(tier_map["hard_event"])
                return {
                    "tier": tier,
                    "tier_cn": str(tier_enum[tier]),
                    "catalyst_class": "HARD_EVENT",
                    "catalyst_class_cn": CATALYST_CLASS_CN["HARD_EVENT"],
                    "action_tag": str(rule["action"]),
                    "action_label_cn": str(rule.get("label_cn") or rule["action"]),
                    "matched_keyword": str(kw),
                }

    for rule in cls_cfg.get("scheduled_disclosure_rules") or ():
        for kw in rule.get("keywords") or ():
            if kw and kw in text:
                tier = str(tier_map["scheduled_disclosure"])
                return {
                    "tier": tier,
                    "tier_cn": str(tier_enum[tier]),
                    "catalyst_class": "SCHEDULED_DISCLOSURE",
                    "catalyst_class_cn": CATALYST_CLASS_CN["SCHEDULED_DISCLOSURE"],
                    "action_tag": str(rule["action"]),
                    "action_label_cn": str(rule.get("label_cn") or rule["action"]),
                    "matched_keyword": str(kw),
                }

    for pat in cls_cfg.get("routine_fallback_patterns") or ():
        if pat and pat in text:
            tier = str(tier_map["routine"])
            return {
                "tier": tier,
                "tier_cn": str(tier_enum[tier]),
                "catalyst_class": "ROUTINE",
                "catalyst_class_cn": CATALYST_CLASS_CN["ROUTINE"],
                "action_tag": "GOVERNANCE_ROUTINE",
                "action_label_cn": "常规治理/程序性公告",
                "matched_keyword": str(pat),
            }

    tier = str(tier_map["unclassified"])
    return {
        "tier": tier,
        "tier_cn": str(tier_enum[tier]),
        "catalyst_class": "UNCLASSIFIED",
        "catalyst_class_cn": CATALYST_CLASS_CN["UNCLASSIFIED"],
        "action_tag": str(cls_cfg.get("default_action") or "OTHER_UNCLASSIFIED"),
        "action_label_cn": "未分类",
        "matched_keyword": None,
    }


def classify_source_state(
    *,
    official_hard_count: int,
    official_total: int,
    media_hits: int,
    media_covered: bool,
    official_covered: bool,
    fetch_status: str,
    user_supplied_count: int = 0,
) -> tuple[SourceOrigin, str]:
    """Return ``(SourceOrigin, chinese_note)`` strictly within the 6-state enum."""

    if official_hard_count > 0:
        return (
            SourceOrigin.SYSTEM_FETCHED_OFFICIAL,
            "窗口内查到实质性事件公告，官方原件可作事件证据（仍需人工核对正文）。",
        )
    if user_supplied_count > 0:
        return (
            SourceOrigin.USER_SUPPLIED_UNVERIFIED,
            "仅有用户人工补充喂料，尚未经官方源系统核验。",
        )
    if media_hits > 0:
        return (
            SourceOrigin.SYSTEM_FETCHED_MEDIA,
            "官方公告未见硬事件；本地每日快讯归档在该窗口命中相关快讯。",
        )
    if not official_covered:
        if fetch_status == "FETCH_ERROR_RETRYABLE":
            return (
                SourceOrigin.NOT_COLLECTED_YET,
                "抓取失败（可重试），该日期窗尚未查证，不能下结论。",
            )
        return (
            SourceOrigin.NOT_COLLECTED_YET,
            "离线模式且本地无缓存，该日期窗尚未查证，不能下结论。",
        )
    if media_covered:
        return (
            SourceOrigin.NO_PUBLIC_CATALYST_FOUND,
            "官方公告与每日快讯双源均覆盖该日期窗，均未发现公开催化（0 命中）。",
        )
    if official_total > 0:
        return (
            SourceOrigin.OFFICIAL_FILING_NONE_NEED_HUMAN_NEWS_CHECK,
            "官方公告已查清：窗口内仅见常规/定期公告，无实质性事件公告；"
            "每日快讯归档未覆盖该历史日期窗，需人工补查媒体新闻线索。",
        )
    return (
        SourceOrigin.OFFICIAL_FILING_NONE_NEED_HUMAN_NEWS_CHECK,
        "官方公告已查清：窗口内 0 条；每日快讯归档未覆盖该历史日期窗，需人工补查媒体新闻线索。",
    )


def build_conclusion_zh(
    *,
    evidence_status: SourceOrigin,
    window_start: str,
    window_end: str,
    hard_count: int,
    scheduled_count: int,
    routine_count: int,
    media_count: int,
    sample_titles: Sequence[str] = (),
) -> str:
    """Build a plain-Chinese audit conclusion matching the 6-state provenance enum."""

    label = SOURCE_ORIGIN_CN[evidence_status.value]
    prefix = f"[{label}] 窗口 {window_start} ~ {window_end}："
    if evidence_status is SourceOrigin.SYSTEM_FETCHED_OFFICIAL:
        sample = f"（例：{sample_titles[0][:40]}）" if sample_titles else ""
        return (
            f"{prefix}命中 {hard_count} 条实质性官方硬事件"
            f"（另有计划性披露 {scheduled_count} 条、常规治理 {routine_count} 条）{sample}。"
        )
    if evidence_status is SourceOrigin.SYSTEM_FETCHED_MEDIA:
        return f"{prefix}官方无硬事件，本地严 PIT 快讯归档命中 {media_count} 条相关催化。"
    if evidence_status is SourceOrigin.NO_PUBLIC_CATALYST_FOUND:
        return f"{prefix}官方公告与每日快讯双源均已覆盖且 0 命中，属无公开催化样本。"
    if evidence_status is SourceOrigin.OFFICIAL_FILING_NONE_NEED_HUMAN_NEWS_CHECK:
        other_cnt = scheduled_count + routine_count
        return (
            f"{prefix}官方公告查清 0 条实质硬事件（常规/定期 {other_cnt} 条），"
            "历史窗超出每日快讯覆盖，需求单保持 OPEN 待人工补录新闻线索。"
        )
    if evidence_status is SourceOrigin.USER_SUPPLIED_UNVERIFIED:
        return f"{prefix}存在人工补充线索，待结合官方原件核验。"
    return f"{prefix}本地暂无缓存且未联网抓取，保持尚未查证状态，不作推测。"
