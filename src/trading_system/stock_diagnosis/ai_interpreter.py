"""Optional AI plain-language interpreter with hard citation verification.

The AI layer is strictly additive: it receives only the frozen L1-L7 summary,
the flat ``evidence_registry`` whitelist, and optional announcement snippets.
Every fact/number it states must cite an existing ``ref_id`` or announcement id.
Any unverifiable reference or mismatched value is marked ``UNVERIFIED``.
The AI output can never override deterministic rule results and has no
authority (``authority=False`` / ``cannot_override_rules=True``).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping, Sequence
from typing import Any, cast

from trading_system.model.openai_adapter import (
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
    extract_json_object,
)
from trading_system.stock_diagnosis.contracts import (
    AI_INTERPRETATION_SCHEMA,
    canonical_json,
)

DEFAULT_AI_MODEL = "workbuddy/deepseek-v4.1-flash"
DEFAULT_AI_BASE_URL = "http://127.0.0.1:3425/v1"

_NUMBER_PATTERN = re.compile(r"[-+]?\d+(?:\.\d+)?")

_SYSTEM_PROMPT = """你是 TradingSystem V1 一键诊股的“纯语言解读员”。
硬性规则：
1. 你只能依据用户消息中的冻结诊断报告（L1-L7 摘要、conflicts、rule_summary、
   evidence_registry 白名单、公告片段）进行解释，不得引入外部知识或臆测数据。
2. 输出必须是严格 JSON 对象，不要输出 Markdown 代码围栏或额外解释文字。
3. 每条结论、每个数字都必须在 evidence_ref 字段引用 evidence_registry 白名单中
   真实存在的 ref_id，或引用公告 ID（形如 ann-1 / L5.ann.ann-1）。
4. 若某项数据缺失或无法确认，必须写入 data_gaps，不得编造。
5. 不得使用“强烈买入”“推荐购买”“必涨”等投顾措辞；只能做研究性描述与风险提示。
6. 你不能推翻或覆盖规则引擎的 status/overall_stance，也不能给出可执行下单指令。
7. JSON 结构必须包含以下键：
   - plain_summary: string（通俗中文总结）
   - cited_facts: array of {claim: string, evidence_ref: string, cited_value?: string|number}
   - announcement_digest: array of {announcement_id: string, summary: string, evidence_ref: string}
   - bull_bear_divergence: array of {side: "BULL"|"BEAR", point: string,
     evidence_ref: string, cited_value?: string|number}
   - watch_and_invalidation_notes: array of string（关键观察条件与失效提醒）
   - human_verification_questions: array of string（最多 3 条最值得人工核验的问题，
     优先针对缺失/UNKNOWN 项）
   - data_gaps: array of string
   - caveats: array of string
8. 只输出一个 JSON 对象，不要包含注释。"""

_ANNOUNCEMENT_ID_KEYS = ("announcement_id", "id")
_REF_KEYS = ("evidence_ref", "ref_id", "evidence")
_CLAIM_KEYS = ("claim", "statement", "text", "conclusion", "point", "summary")
_VALUE_KEYS = ("cited_value", "value", "number", "metric_value")


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(cast(Mapping[str, Any], value))
    return {}


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _announcement_ids(raw_announcements: Sequence[Mapping[str, Any]] | None) -> dict[str, str]:
    ids: dict[str, str] = {}
    if not raw_announcements:
        return ids
    for index, raw in enumerate(raw_announcements):
        if not isinstance(raw, Mapping):
            continue
        ann_id = _first(raw, *_ANNOUNCEMENT_ID_KEYS)
        ann_id_text = str(ann_id).strip() if ann_id is not None else f"ann-{index + 1}"
        if not ann_id_text:
            ann_id_text = f"ann-{index + 1}"
        title = str(_first(raw, "title", "summary", "name") or "")
        ids[ann_id_text] = title
        ids[f"L5.ann.{ann_id_text}"] = title
    return ids


def _trim_metric_value(value: Any) -> Any:
    if isinstance(value, bool | int | float | str) or value is None:
        return value
    try:
        blob = canonical_json(value)
    except TypeError, ValueError:
        return str(value)
    if len(blob) <= 600:
        return value
    if isinstance(value, list):
        return {"_truncated_list_len": len(value)}
    if isinstance(value, Mapping):
        return {"_truncated_mapping_keys": sorted(str(key) for key in value.keys())[:20]}
    return blob[:600]


def _compact_layer(layer: Mapping[str, Any]) -> dict[str, Any]:
    metrics = _mapping(layer.get("metrics"))
    compact_metrics = {str(key): _trim_metric_value(value) for key, value in metrics.items()}
    return {
        "layer_id": layer.get("layer_id"),
        "title": layer.get("title"),
        "status": layer.get("status"),
        "summary": layer.get("summary"),
        "coverage": layer.get("coverage"),
        "signals": list(cast(list[Any], layer.get("signals") or []))[:8],
        "warnings": list(cast(list[Any], layer.get("warnings") or []))[:8],
        "unknowns": list(cast(list[Any], layer.get("unknowns") or []))[:8],
        "metrics": compact_metrics,
    }


def _announcement_snippets(
    raw_announcements: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    snippets: list[dict[str, Any]] = []
    if not raw_announcements:
        return snippets
    for index, raw in enumerate(raw_announcements[:30]):
        if not isinstance(raw, Mapping):
            continue
        ann_id = _first(raw, *_ANNOUNCEMENT_ID_KEYS)
        ann_id_text = str(ann_id).strip() if ann_id is not None else f"ann-{index + 1}"
        if not ann_id_text:
            ann_id_text = f"ann-{index + 1}"
        snippets.append(
            {
                "announcement_id": ann_id_text,
                "title": str(_first(raw, "title", "summary", "name") or "")[:200],
                "date": raw.get("date") or raw.get("publish_date"),
                "source": raw.get("source"),
            }
        )
    return snippets


def build_ai_interpretation_prompt(
    report_dict: Mapping[str, Any],
    raw_announcements: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[str, str]:
    """Build the deterministic (system, user) prompt pair for the AI interpreter."""

    layers_raw = report_dict.get("layers")
    layers = [
        _compact_layer(cast(Mapping[str, Any], item))
        for item in (layers_raw if isinstance(layers_raw, list) else [])
        if isinstance(item, Mapping)
    ]
    registry = _mapping(report_dict.get("evidence_registry"))
    whitelist = [
        {
            "ref_id": ref_id,
            "label": item.get("label"),
            "value": _trim_metric_value(item.get("value")),
            "source": item.get("source"),
            "as_of": item.get("as_of"),
            "note": item.get("note"),
        }
        for ref_id, item in sorted(registry.items())
        if isinstance(item, Mapping)
    ]
    snapshot = {
        "schema": report_dict.get("schema"),
        "diag_run_id": report_dict.get("diag_run_id"),
        "as_of_date": report_dict.get("as_of_date"),
        "code": report_dict.get("code"),
        "name": report_dict.get("name"),
        "asset_type": report_dict.get("asset_type"),
        "price_basis": report_dict.get("price_basis"),
        "governance": report_dict.get("governance"),
        "deterministic_sha256": report_dict.get("deterministic_sha256"),
        "layers": layers,
        "conflicts": report_dict.get("conflicts"),
        "rule_summary": report_dict.get("summary"),
        "evidence_registry_whitelist": whitelist,
        "announcements": _announcement_snippets(raw_announcements),
    }
    user_prompt = (
        "请基于以下冻结诊断报告输出严格 JSON 解读"
        "（只允许引用 evidence_registry_whitelist 中的 ref_id "
        "或 announcements 中的 announcement_id）：\n"
        + json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2, default=str)
    )
    return _SYSTEM_PROMPT, user_prompt


def _numeric_tokens(value: Any) -> list[float]:
    numbers: list[float] = []

    def visit(item: Any) -> None:
        if isinstance(item, bool) or item is None:
            return
        if isinstance(item, int | float):
            numbers.append(float(item))
            return
        if isinstance(item, str):
            for match in _NUMBER_PATTERN.findall(item.replace(",", "")):
                try:
                    numbers.append(float(match))
                except ValueError:
                    continue
            return
        if isinstance(item, Mapping):
            for key, child in cast(Mapping[str, Any], item).items():
                if isinstance(key, str) and key.startswith("L"):
                    continue
                visit(child)
            return
        if isinstance(item, list | tuple):
            for child in cast(Sequence[Any], item):
                visit(child)

    visit(value)
    return numbers


def _string_tokens(value: Any) -> list[str]:
    tokens: list[str] = []

    def visit(item: Any) -> None:
        if isinstance(item, str):
            text = item.strip()
            if text:
                tokens.append(text.casefold())
            return
        if isinstance(item, Mapping):
            for key, child in cast(Mapping[str, Any], item).items():
                if isinstance(key, str) and key.startswith("L"):
                    continue
                visit(child)
            return
        if isinstance(item, list | tuple):
            for child in cast(Sequence[Any], item):
                visit(child)

    visit(value)
    return tokens


def _numbers_match(cited: float, candidates: Sequence[float]) -> bool:
    for candidate in candidates:
        tolerance = max(0.011, abs(candidate) * 0.001)
        if abs(cited - candidate) <= tolerance:
            return True
    return False


def _verify_value_against_evidence(cited: Any, evidence_value: Any) -> tuple[bool, str]:
    cited_numbers = _numeric_tokens(cited)
    if cited_numbers:
        candidates = _numeric_tokens(evidence_value)
        if not candidates:
            return False, "EVIDENCE_HAS_NO_NUMERIC_VALUE"
        for number in cited_numbers:
            if not _numbers_match(number, candidates):
                return False, f"VALUE_MISMATCH:{number}"
        return True, "OK"
    cited_text = str(cited).strip().casefold()
    if not cited_text:
        return False, "EMPTY_CITED_VALUE"
    string_tokens = _string_tokens(evidence_value)
    if cited_text in string_tokens:
        return True, "OK"
    for token in string_tokens:
        if cited_text in token or token in cited_text:
            return True, "OK"
    return False, "VALUE_MISMATCH"


def verify_ai_citations(
    parsed: Mapping[str, Any],
    report_dict: Mapping[str, Any],
    raw_announcements: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Hard citation check over cited_facts / announcement_digest / bull_bear_divergence."""

    registry = _mapping(report_dict.get("evidence_registry"))
    ann_ids = _announcement_ids(raw_announcements)
    checks: list[dict[str, Any]] = []

    def verify_entry(section: str, index: int, entry: Any) -> None:
        if not isinstance(entry, Mapping):
            checks.append(
                {
                    "section": section,
                    "index": index,
                    "evidence_ref": None,
                    "claim": "",
                    "status": "UNVERIFIED",
                    "reason": "ENTRY_NOT_OBJECT",
                }
            )
            return
        row = cast(Mapping[str, Any], entry)
        ref_raw = _first(row, *_REF_KEYS)
        ref_id = str(ref_raw).strip() if ref_raw is not None else None
        claim = str(_first(row, *_CLAIM_KEYS) or "")
        cited_value = _first(row, *_VALUE_KEYS)
        cited_present = cited_value is not None

        if not ref_id:
            checks.append(
                {
                    "section": section,
                    "index": index,
                    "evidence_ref": None,
                    "claim": claim,
                    "status": "UNVERIFIED",
                    "reason": "MISSING_EVIDENCE_REF",
                }
            )
            return
        if ref_id in registry:
            evidence_item = _mapping(registry[ref_id])
            if cited_present:
                ok, reason = _verify_value_against_evidence(cited_value, evidence_item.get("value"))
                status = "VERIFIED" if ok else "UNVERIFIED"
                checks.append(
                    {
                        "section": section,
                        "index": index,
                        "evidence_ref": ref_id,
                        "claim": claim,
                        "cited_value": cited_value,
                        "status": status,
                        "reason": reason,
                    }
                )
            else:
                checks.append(
                    {
                        "section": section,
                        "index": index,
                        "evidence_ref": ref_id,
                        "claim": claim,
                        "status": "VERIFIED",
                        "reason": "REF_EXISTS",
                    }
                )
            return
        if ref_id in ann_ids:
            checks.append(
                {
                    "section": section,
                    "index": index,
                    "evidence_ref": ref_id,
                    "claim": claim,
                    "status": "VERIFIED",
                    "reason": "ANNOUNCEMENT_REF_EXISTS",
                }
            )
            return
        checks.append(
            {
                "section": section,
                "index": index,
                "evidence_ref": ref_id,
                "claim": claim,
                "status": "UNVERIFIED",
                "reason": "UNKNOWN_REF_ID",
            }
        )

    for section in ("cited_facts", "announcement_digest", "bull_bear_divergence"):
        raw_section = parsed.get(section)
        if not isinstance(raw_section, list):
            continue
        for index, entry in enumerate(raw_section):
            verify_entry(section, index, entry)
            if (
                section == "announcement_digest"
                and isinstance(entry, Mapping)
                and checks
                and checks[-1]["status"] == "VERIFIED"
            ):
                row = cast(Mapping[str, Any], entry)
                ann_id_raw = _first(row, *_ANNOUNCEMENT_ID_KEYS)
                ann_id = str(ann_id_raw).strip() if ann_id_raw is not None else None
                if ann_id and ann_id not in ann_ids:
                    checks[-1] = {
                        **checks[-1],
                        "status": "UNVERIFIED",
                        "reason": "UNKNOWN_ANNOUNCEMENT_ID",
                    }

    verified_count = sum(1 for item in checks if item["status"] == "VERIFIED")
    unverified_count = sum(1 for item in checks if item["status"] == "UNVERIFIED")
    total = len(checks)
    pass_rate = (verified_count / total) if total else 0.0
    return {
        "checks": checks,
        "verified_count": verified_count,
        "unverified_count": unverified_count,
        "citation_pass_rate": round(pass_rate, 4),
        "all_verified": total > 0 and unverified_count == 0,
        "unverified_items": [item for item in checks if item["status"] == "UNVERIFIED"],
    }


def _governance() -> dict[str, Any]:
    return {
        "schema": AI_INTERPRETATION_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "live_execution_blocked": True,
        "cannot_override_rules": True,
        "ai_interpretation_only": True,
    }


def _base_result(
    *,
    requested_model: str,
    base_url: str,
    prompt_sha256: str,
    prompt_preview: str,
) -> dict[str, Any]:
    return {
        "available": False,
        "error": None,
        "requested_model": requested_model,
        "actual_provider": None,
        "actual_model": None,
        "model": None,
        "base_url": base_url,
        "prompt_sha256": prompt_sha256,
        "prompt_preview": prompt_preview,
        "raw_response": None,
        "parsed": None,
        "citation_verification": None,
        "latency_ms": 0,
        "provider_latency_ms": None,
        "token_usage": {
            "input_tokens": "UNKNOWN",
            "output_tokens": "UNKNOWN",
            "cached_tokens": "UNKNOWN",
            "provenance": "UNKNOWN",
        },
        "cost_estimate": "UNKNOWN",
        "governance": _governance(),
    }


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def interpret_diagnosis_with_ai(
    report_dict: Mapping[str, Any],
    *,
    raw_announcements: Sequence[Mapping[str, Any]] | None = None,
    provider: Any | None = None,
    model: str = DEFAULT_AI_MODEL,
    base_url: str = DEFAULT_AI_BASE_URL,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    """Call the optional AI interpreter; always degrades gracefully on failure."""

    system_prompt, user_prompt = build_ai_interpretation_prompt(
        report_dict, raw_announcements=raw_announcements
    )
    prompt_blob = canonical_json({"system": system_prompt, "user": user_prompt}).encode("utf-8")
    prompt_sha256 = hashlib.sha256(prompt_blob).hexdigest()
    result = _base_result(
        requested_model=model,
        base_url=base_url,
        prompt_sha256=prompt_sha256,
        prompt_preview=user_prompt[:400],
    )
    started = time.monotonic()

    active_provider: Any = provider
    if active_provider is None:
        try:
            config = OpenAICompatibleConfig(
                model=model,
                base_url=base_url,
                timeout_seconds=max(1.0, min(300.0, float(timeout_s))),
            )
            active_provider = OpenAICompatibleProvider(config)
        except Exception as exc:  # noqa: BLE001 - graceful degradation boundary
            result["error"] = f"PROVIDER_CONFIG_ERROR: {type(exc).__name__}: {exc}"
            result["latency_ms"] = max(0, int((time.monotonic() - started) * 1000))
            return result

    try:
        raw_reply: Any = active_provider.generate_chat(
            system_prompt,
            user_prompt,
            model=model,
            temperature=0.1,
            max_tokens=2048,
            json_mode=True,
        )
    except Exception as exc:  # noqa: BLE001 - graceful degradation boundary
        result["error"] = f"PROVIDER_EXCEPTION: {type(exc).__name__}: {exc}"
        result["latency_ms"] = max(0, int((time.monotonic() - started) * 1000))
        return result

    result["latency_ms"] = max(0, int((time.monotonic() - started) * 1000))
    ok = bool(getattr(raw_reply, "ok", False))
    content_any: Any = getattr(raw_reply, "content", None)
    content = content_any if isinstance(content_any, str) else None
    failure_any: Any = getattr(raw_reply, "failure", None)
    failure = str(failure_any) if failure_any is not None else None
    actual_provider_any: Any = getattr(raw_reply, "actual_provider", None)
    actual_model_any: Any = getattr(raw_reply, "actual_model", None)
    provider_latency = _optional_int(getattr(raw_reply, "latency_ms", None))
    input_tokens = _optional_int(getattr(raw_reply, "input_tokens", None))
    output_tokens = _optional_int(getattr(raw_reply, "output_tokens", None))
    cached_tokens = _optional_int(getattr(raw_reply, "cached_tokens", None))

    result["actual_provider"] = (
        str(actual_provider_any) if isinstance(actual_provider_any, str) else None
    )
    result["actual_model"] = str(actual_model_any) if isinstance(actual_model_any, str) else None
    result["model"] = result["actual_model"] or model
    result["provider_latency_ms"] = provider_latency
    result["token_usage"] = {
        "input_tokens": input_tokens if input_tokens is not None else "UNKNOWN",
        "output_tokens": output_tokens if output_tokens is not None else "UNKNOWN",
        "cached_tokens": cached_tokens if cached_tokens is not None else "UNKNOWN",
        "provenance": "UNKNOWN",
    }

    if not ok or not content:
        result["error"] = failure or "PROVIDER_EMPTY_CONTENT"
        return result

    result["raw_response"] = content
    try:
        parsed = extract_json_object(content)
    except ValueError as exc:
        result["error"] = f"AI_JSON_PARSE_FAILED: {exc}"
        return result

    verification = verify_ai_citations(parsed, report_dict, raw_announcements=raw_announcements)
    result["available"] = True
    result["parsed"] = parsed
    result["citation_verification"] = verification
    return result


__all__ = [
    "DEFAULT_AI_BASE_URL",
    "DEFAULT_AI_MODEL",
    "build_ai_interpretation_prompt",
    "interpret_diagnosis_with_ai",
    "verify_ai_citations",
]
