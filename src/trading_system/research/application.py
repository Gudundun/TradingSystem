"""Research's bounded evidence projection; no IO or model self-verification."""

import json
from datetime import datetime
from typing import Any

from trading_system.research.contracts import CURRENCY_METHOD, METHOD, Proposal

AMOUNTS = frozenset({"revenue", "net_profit", "adjusted_profit", "operating_cashflow"})
SCALARS = frozenset({"unaudited", "report_explanation"})
SLOTS = ("current", "prior", "yoy")


def aware(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Aware time required")
    return result


def check_context(context: dict[str, Any]) -> None:
    if (
        context["owner"] != "de"
        or context["contract_version"] != "de.research-context@1"
        or not context["members"]
        or context["pit_mode"] not in {"SYSTEM_AVAILABLE", "MARKET_AVAILABLE"}
        or aware(context["cutoff_at"]) > aware(context["requested_as_of"])
        or aware(context["requested_as_of"]) > aware(context["created_at"])
    ):
        raise ValueError("Invalid frozen Research Context")
    seen: set[tuple[str, str]] = set()
    for member in context["members"]:
        ref = member["ref"]
        identity = (ref["object_id"], ref["version"])
        if identity in seen or member["content"]["facts"]["fixture"] is not True:
            raise ValueError("Unique synthetic Context members required")
        seen.add(identity)
        if aware(member["available_at"]) > aware(context["cutoff_at"]):
            raise ValueError("Future Context member")


def facts(context: dict[str, Any], *, method: str = METHOD) -> list[dict[str, Any]]:
    """Expose only the T04 financial schema, including source text attribution."""
    check_context(context)
    if method not in {METHOD, CURRENCY_METHOD}:
        raise ValueError("Unsupported exact Research method")
    records = []
    for member in context["members"]:
        for field, row in member["content"]["facts"]["extraction"]["fields"].items():
            scalars = SCALARS | ({"currency"} if method == CURRENCY_METHOD else set())
            if field not in AMOUNTS | scalars:
                continue
            for index, slot in enumerate(SLOTS if field in AMOUNTS else ("value",)):
                cell = row.get("cells", [])[index] if "cells" in row else row
                period = (
                    row.get("prior_period") if slot == "prior" else row.get("current_period")
                ) or "2026Q1"
                unit = "%" if slot == "yoy" else row.get("unit")
                records.append(
                    {
                        "evidence_ref": member["ref"],
                        "field": field,
                        "slot": slot,
                        "period": period,
                        "unit": unit,
                        "state": cell["state"],
                        "value": cell.get("value"),
                        "page": row.get("page"),
                        "start": row.get("start"),
                        "end": row.get("end"),
                        "quote": row.get("quote"),
                    }
                )
    return records


def assess(context: dict[str, Any], response: str, *, method: str = METHOD) -> dict[str, Any]:
    records = facts(context, method=method)
    unknowns: list[dict[str, Any]] = [
        {"reason": "EVIDENCE_GAP", "evidence": r}
        for r in records
        if r["state"] != "VALUE" or r["value"] is None
    ]
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for record in records:
        key = (record["field"], record["slot"], record["period"])
        groups.setdefault(key, []).append(record)
    contradictions = [
        {"reason": "CONTEXT_VALUES_DISAGREE", "evidence": members}
        for members in groups.values()
        if len({json.dumps([r["value"], r["unit"]]) for r in members if r["state"] == "VALUE"}) > 1
    ]
    conflicts = [r for group in contradictions for r in group["evidence"]]
    # Upstream conflicts also forbid promotion; Research never silently resolves them.
    if context.get("conflicts"):
        contradictions.append({"reason": "UPSTREAM_CONTEXT_CONFLICT", "evidence": []})
    claims: list[dict[str, Any]] = []
    requests: list[dict[str, Any]] = []
    try:
        proposal = Proposal.model_validate_json(response)
    except ValueError:
        proposal = None
        unknowns.append({"reason": "MODEL_OUTPUT_INVALID"})
    if proposal is not None:
        for index, candidate in enumerate(proposal.claims):
            selected = next(
                (
                    r
                    for r in records
                    if r["evidence_ref"] == candidate.evidence_ref.model_dump()
                    and r["field"] == candidate.field
                    and r["slot"] == candidate.slot
                ),
                None,
            )
            if (
                selected is None
                or selected["state"] != "VALUE"
                or selected["value"] is None
                or type(selected["value"]) is not type(candidate.value)
                or selected["value"] != candidate.value
            ):
                unknowns.append({"reason": "UNSUPPORTED_CANDIDATE", "candidate_index": index})
            elif selected in conflicts or context.get("conflicts"):
                unknowns.append({"reason": "CONFLICTING_CANDIDATE", "candidate_index": index})
            elif selected not in [c["evidence"] for c in claims]:
                # There is no model-provided assertion string on this authority path.
                claims.append(
                    {
                        "kind": "SOURCE_REPORTED_FACT",
                        "statement": (
                            f"Source reports {selected['field']}/{selected['slot']} "
                            f"for {selected['period']}: {selected['value']} "
                            f"{selected['unit'] or ''}"
                        ),
                        "evidence": selected,
                    }
                )
        for kind, questions in (
            ("ContextExpansionRequest", proposal.missing_facts),
            ("FollowUpResearchRequest", proposal.missing_explanations),
        ):
            requests.extend(
                {"kind": kind, "reason": "MODEL_QUESTION_UNVERIFIED", "question": q}
                for q in questions
                if q.strip()
            )
    if unknowns or contradictions or not claims:
        requests.append(
            {
                "kind": "ContextExpansionRequest",
                "reason": "EVIDENCE_GAPS_OR_CONFLICTS",
                "question": "Resolve recorded evidence gaps/conflicts through Main and D&E",
            }
        )
    evidence_refs = []
    for claim in claims:
        if claim["evidence"]["evidence_ref"] not in evidence_refs:
            evidence_refs.append(claim["evidence"]["evidence_ref"])
    return {
        "owner": "research",
        "contract_version": "research.assessment@2"
        if method == CURRENCY_METHOD
        else "research.assessment@1",
        "method": method,
        "scope": {"instrument": "002594.SZ", "period": "2026Q1"},
        "applicability": "SYNTHETIC_TEST_ONLY",
        "outcome": "INCONCLUSIVE" if not claims or contradictions else "EVIDENCE_RECORDED",
        "validity": "WITH_GAPS" if unknowns or contradictions or not claims else "SUPPORTED",
        "validity_scope": "EXACT_FROZEN_INPUTS_ONLY",
        "confidence": "NOT_ESTIMATED",
        "claims": claims,
        "evidence_refs": evidence_refs,
        "unknowns": unknowns,
        "contradictions": contradictions,
        "requests": requests,
        "real_byd": "UNKNOWN",
        "real_strict_pit": "UNKNOWN",
        "investment_value": "UNKNOWN",
    }
