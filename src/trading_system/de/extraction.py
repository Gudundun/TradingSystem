"""Narrow, deterministic text-PDF extraction. No filesystem, DB or model calls."""

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from trading_system.de.pdf_adapter import read_pdf_pages

EXTRACTOR = "byd-text-pdf@1"
LABELS = {
    "revenue": ("营业收入",),
    "net_profit": ("归属于上市公司股东的净利润", "归母净利润"),
    "adjusted_profit": ("归属于上市公司股东的扣除非经常性损益的净利润", "扣非净利润"),
    "operating_cashflow": ("经营活动产生的现金流量净额", "经营现金流"),
}


def content_hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def cell(token: str) -> dict[str, Any]:
    states = {
        "未披露": "UNDISCLOSED",
        "NULL": "NULL",
        "未知": "UNKNOWN",
        "不适用": "NOT_APPLICABLE",
    }
    if token in states:
        return {"state": states[token], "value": None, "raw": token}
    try:
        if not re.fullmatch(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?", token):
            raise InvalidOperation
        value = Decimal(token.replace(",", "").removesuffix("%"))
        if not value.is_finite():
            raise InvalidOperation
        return {"state": "VALUE", "value": str(value), "raw": token}
    except InvalidOperation:
        return {"state": "FAILED", "value": None, "raw": token}


def extract_pdf(content: bytes, *, version: str = EXTRACTOR) -> dict[str, Any]:
    """Fail closed on unsupported/missing/ambiguous rows; retain exact page text spans.

    Supported table: explicit current/prior-period/YoY header and one complete
    whitespace-separated metric row. Multi-line/wrapped tables need a future
    extractor version; they are never guessed or filled by operator JSON.
    """
    if version not in {EXTRACTOR, "byd-text-pdf@2"}:
        raise ValueError("Unsupported extractor version")
    result: dict[str, Any] = {"extractor": version, "pages": [], "fields": {}, "errors": []}
    try:
        pages = read_pdf_pages(content)
    except Exception:
        result["errors"] = ["PDF_PARSE_FAILED"]
        result["validation"] = "FAIL"
        return result
    result["pages"] = pages
    joined = "\n".join(pages)
    identity = all(
        re.search(t, joined)
        for t in (r"(?<!\d)002594(?!\d)", r"(?<!\d)2026-019(?!\d)", "2026年第一季度报告")
    )
    # Column order is semantic: seeing the same words in a reversed header
    # must never relabel prior-period amounts as current-period amounts.
    headers = [
        line
        for page in pages
        for line in page.splitlines()
        if "本报告期" in line and "上年同期" in line
    ]
    period_ok = bool(headers) and all(
        re.fullmatch(r"\s*本报告期\s+上年同期\s+同比\s*", line) for line in headers
    )
    result["period_headers"] = headers
    if not identity:
        result["errors"].append("DOCUMENT_IDENTITY")
    if not period_ok:
        result["errors"].append("PERIOD_HEADER")
    for key, labels in LABELS.items():
        matches: list[dict[str, Any]] = []
        for page_number, page in enumerate(pages, 1):
            offset = 0
            for line in page.splitlines(keepends=True):
                clean = line.strip()
                for label in labels:
                    if clean.startswith(label):
                        rest = clean[len(label) :].strip()
                        unit_match = re.match(r"[（(](元|万元|百万元|亿元)[）)]\s*(.*)", rest)
                        unit = unit_match[1] if unit_match else None
                        tokens = (unit_match[2] if unit_match else rest).split()
                        values = [cell(t) for t in tokens] if len(tokens) == 3 else []
                        matches.append(
                            {
                                "original_name": label,
                                "unit": unit,
                                "current_period": "2026Q1",
                                "prior_period": "2025Q1",
                                "cells": values,
                                "page": page_number,
                                "start": offset,
                                "end": offset + len(line),
                                "quote": line,
                                "state": "EXTRACTED" if unit and len(values) == 3 else "FAILED",
                            }
                        )
                offset += len(line)
        if len(matches) == 1:
            result["fields"][key] = matches[0]
            if matches[0]["state"] == "FAILED" or any(
                c["state"] == "FAILED" for c in matches[0]["cells"]
            ):
                result["errors"].append(key + ":ROW_FORMAT")
            elif matches[0]["cells"][2]["state"] == "VALUE" and not (
                matches[0]["cells"][2]["raw"].endswith("%")
            ):
                result["errors"].append(key + ":YOY_UNIT")
            if any(c["raw"].endswith("%") for c in matches[0]["cells"][:2]):
                result["errors"].append(key + ":AMOUNT_UNIT")
        else:
            result["fields"][key] = {
                "state": "MISSING" if not matches else "AMBIGUOUS",
                "matches": matches,
            }
            result["errors"].append(key + ":MISSING_OR_AMBIGUOUS")
    patterns = {
        "report_explanation": r"报告说明[：:]([^\n]+)",
        "unaudited": r"(本报告未经审计|本报告已经审计)",
    }
    if version == "byd-text-pdf@2":
        # Explicit document-wide monetary currency only; unit never implies currency.
        patterns["currency"] = r"(?m)^金额币种[：:]([^\n]*)$"
    for key, pattern in patterns.items():
        found = []
        for number, page in enumerate(pages, 1):
            for match in re.finditer(pattern, page):
                found.append(
                    {
                        "page": number,
                        "start": match.start(),
                        "end": match.end(),
                        "quote": match[0],
                        "value": match[1]
                        if key in {"report_explanation", "currency"}
                        else match[0] == "本报告未经审计",
                        "state": "VALUE",
                    }
                )
        result["fields"][key] = found[0] if len(found) == 1 else {"state": "MISSING_OR_AMBIGUOUS"}
        if key == "currency":
            # Optional metadata never manufactures a code or invalidates other
            # verified financial facts. Its own gap blocks numerical valuation.
            if len(found) != 1:
                result["fields"][key]["matches"] = found
            elif not re.fullmatch(r"[A-Z]{3}", str(found[0]["value"])):
                result["fields"][key].update(state="UNKNOWN", value=None)
        elif len(found) != 1:
            result["errors"].append(key + ":MISSING_OR_AMBIGUOUS")
    result["validation"] = "FAIL" if result["errors"] else "PASS"
    return result
