"""Deterministic CNINFO-style announcement keyword scanner.

The scanner only matches pre-fetched announcement titles against rules defined
by the rubric.  It never fetches announcements, reads a clock, or toggles a
red flag automatically; red matches are surfaced as manual-review hints.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from trading_system.thematic_research.rubric import (
    CALIBRATION_V1_CANDIDATE,
    DIAGNOSIS_REPORT_SCHEMA,
    INVESTMENT_VALUE_UNKNOWN,
    STATUS_PROPOSED,
    RubricPack,
)


def _governance() -> dict[str, Any]:
    return {
        "schema": DIAGNOSIS_REPORT_SCHEMA,
        "status": STATUS_PROPOSED,
        "authority": False,
        "investment_value": INVESTMENT_VALUE_UNKNOWN,
        "calibration_status": CALIBRATION_V1_CANDIDATE,
    }


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return str(value)


def _announcement_id(raw: Mapping[str, Any], index: int) -> str:
    value = raw.get("id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    if value is not None and not isinstance(value, (Mapping, list, tuple)):
        text = str(value).strip()
        if text:
            return text
    return f"ann-{index + 1}"


def scan_announcements(
    rubric: RubricPack,
    announcements: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Scan announcement titles and return rule matches plus manual hints."""

    counts_by_tone: dict[str, int] = {"green": 0, "red": 0, "blue": 0}
    counts_by_category: dict[str, int] = {}
    highlights: list[dict[str, Any]] = []
    red_flag_hints: list[dict[str, Any]] = []

    for index, raw_value in enumerate(announcements):
        if not isinstance(raw_value, Mapping):
            raise ValueError(f"announcements[{index}] must be an object")
        raw = raw_value
        announcement_id = _announcement_id(raw, index)
        title_value = raw.get("title")
        title = title_value.strip() if isinstance(title_value, str) else ""
        title_folded = title.casefold()
        date_value = _optional_string(raw.get("date"))
        source_value = _optional_string(raw.get("source"))
        pdf_url = _optional_string(raw.get("pdf_url"))
        if pdf_url is None:
            pdf_url = _optional_string(raw.get("pdfUrl"))

        matched_rules = []
        for rule in rubric.announcement_rules:
            if any(
                term.casefold() in title_folded for term in rule.exclude_keywords
            ):
                continue
            if any(keyword.casefold() in title_folded for keyword in rule.keywords):
                matched_rules.append(rule)

        if not matched_rules:
            continue

        tones = list(dict.fromkeys(rule.tone for rule in matched_rules))
        if "red" in tones:
            tone = "red"
        elif "green" in tones:
            tone = "green"
        else:
            tone = "blue"
        categories = list(dict.fromkeys(rule.category for rule in matched_rules))
        counts_by_tone[tone] += 1
        for category in categories:
            counts_by_category[category] = counts_by_category.get(category, 0) + 1

        highlights.append(
            {
                "id": announcement_id,
                "title": title,
                "date": date_value,
                "source": source_value,
                "pdf_url": pdf_url,
                "matched_rules": [rule.id for rule in matched_rules],
                "matched_categories": categories,
                "tones": tones,
                "tone": tone,
            }
        )

        for rule in matched_rules:
            if rule.tone != "red":
                continue
            red_flag_hints.append(
                {
                    "announcement_id": announcement_id,
                    "title": title,
                    "date": date_value,
                    "rule_id": rule.id,
                    "category": rule.category,
                    "hint": (
                        f"公告标题命中红色规则「{rule.description}」；"
                        "请人工核对公告原文、金额、对象与时间，勿自动勾选红旗。"
                    ),
                    "pdf_url": pdf_url,
                    "auto_red_flag": False,
                    "requires_manual_confirmation": True,
                }
            )

    return {
        "schema": DIAGNOSIS_REPORT_SCHEMA,
        "status": STATUS_PROPOSED,
        "authority": False,
        "investment_value": INVESTMENT_VALUE_UNKNOWN,
        "calibration_status": CALIBRATION_V1_CANDIDATE,
        "governance": _governance(),
        "rubric_id": rubric.rubric_id,
        "rubric_version": rubric.version,
        "total_scanned": len(announcements),
        "matched_count": len(highlights),
        "counts_by_tone": counts_by_tone,
        "counts_by_category": {
            key: counts_by_category[key] for key in sorted(counts_by_category)
        },
        "highlights": highlights,
        "red_flag_hints": red_flag_hints,
    }


__all__ = ["scan_announcements"]
