"""Typed contracts for the V1 one-click stock diagnosis pure engine.

Every payload in this package is research-only: ``status=PROPOSED``,
``authority=False``, ``investment_value=UNKNOWN``, ``live_execution_blocked=True``.
The deterministic SHA-256 is computed over the frozen report payload while
explicitly excluding volatile metadata (``diag_run_id`` / ``created_at``) and
post-hoc sidecar additions (AI interpretations / user annotations).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

SCHEMA_VERSION = "stock.diagnosis@1"
ENGINE_VERSION = "diag_v3.0"

HISTORY_INDEX_SCHEMA = "stock.diagnosis.history_index@1"
ANNOTATIONS_SCHEMA = "stock.diagnosis.annotations@1"
AI_INTERPRETATION_SCHEMA = "stock.diagnosis.ai_interpretation@1"

LayerStatus = Literal["PASS", "WARN", "BLOCK", "UNKNOWN", "NA"]
AssetType = Literal["STOCK", "ETF"]
ConflictSeverity = Literal["HIGH", "MEDIUM", "LOW"]
OverallStance = Literal[
    "FAVORABLE_RESEARCH_SETUP",
    "CAUTIOUS_WATCH",
    "CONFLICT_OR_RISK_DOMINANT",
    "INSUFFICIENT_EVIDENCE",
]

DIAGNOSIS_LAYER_ORDER: tuple[str, ...] = ("L1", "L2", "L3", "L4", "L5", "L6", "L7")

# Keys excluded from the deterministic hash so the same input on the same
# ``as_of_date`` always produces an identical fingerprint.
VOLATILE_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "diag_run_id",
        "created_at",
        "deterministic_sha256",
        "annotations",
        "ai_interpretations",
        "ai_interpretation",
        "integrity_ok",
        "integrity_detail",
    }
)


@dataclass(slots=True)
class EvidenceItem:
    """One traceable evidence record referenced by layers, conflicts and AI output."""

    ref_id: str
    label: str
    value: Any
    source: str
    as_of: str | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref_id": self.ref_id,
            "label": self.label,
            "value": self.value,
            "source": self.source,
            "as_of": self.as_of,
            "note": self.note,
        }


@dataclass(slots=True)
class LayerResult:
    """Deterministic result of one diagnosis layer (L1-L7)."""

    layer_id: str
    title: str
    status: LayerStatus
    summary: str
    theory_basis: list[str]
    source_modules: list[str]
    metrics: dict[str, Any]
    signals: list[str]
    warnings: list[str]
    evidences: list[EvidenceItem]
    unknowns: list[str]
    coverage: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer_id": self.layer_id,
            "title": self.title,
            "status": self.status,
            "summary": self.summary,
            "theory_basis": list(self.theory_basis),
            "source_modules": list(self.source_modules),
            "metrics": self.metrics,
            "signals": list(self.signals),
            "warnings": list(self.warnings),
            "evidences": [item.to_dict() for item in self.evidences],
            "unknowns": list(self.unknowns),
            "coverage": self.coverage,
        }


@dataclass(slots=True)
class CrossLayerConflict:
    """A deterministic conflict detected between layers or with hard guardrails."""

    conflict_id: str
    severity: ConflictSeverity
    layers: list[str]
    title: str
    detail: str
    evidence_refs: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "conflict_id": self.conflict_id,
            "severity": self.severity,
            "layers": list(self.layers),
            "title": self.title,
            "detail": self.detail,
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(slots=True)
class TradePlanInput:
    """Optional user trade plan used by the L7 discipline gate."""

    planned_buy_price: float | None = None
    stop_loss_price: float | None = None
    position_pct: float | None = None
    proposed_total_position_pct: float | None = None
    setup_type: str | None = None
    take_profit_method: str | None = None
    reasons: list[Any] = field(default_factory=list)
    uses_leverage_or_debt: bool = False
    news_only: bool = False
    chart_confirmed: bool | None = None
    fear_bias: str = "UNRATED"


@dataclass(slots=True)
class DiagnosisInputBundle:
    """Pure input data bundle for one diagnosis run (no I/O performed by engine)."""

    code: str
    as_of_date: str
    canonical: str = ""
    name: str = ""
    asset_type: AssetType | None = None
    price_basis: str = "TDX_UNADJUSTED"
    daily_bars: list[dict[str, Any]] = field(default_factory=list)
    quote_snapshot: dict[str, Any] | None = None
    input_provenance: dict[str, Any] = field(default_factory=dict)
    macro_cycle: dict[str, Any] | None = None
    macro_policy_storylines: dict[str, Any] | None = None
    user_policy_anchors: list[dict[str, Any]] | None = None
    market_dashboard: dict[str, Any] | None = None
    sentiment: dict[str, Any] | None = None
    sector_radar: dict[str, Any] | None = None
    industry_supply: dict[str, Any] | None = None
    mainline_scan: dict[str, Any] | None = None
    matched_blocks: list[dict[str, Any]] | None = None
    etf_info: dict[str, Any] | None = None
    screening_v4_stock: dict[str, Any] | None = None
    valuation_stock: dict[str, Any] | None = None
    discipline_precheck_stock: dict[str, Any] | None = None
    announcements: list[dict[str, Any]] = field(default_factory=list)
    lhb_records: list[dict[str, Any]] = field(default_factory=list)
    news_catalysts: list[dict[str, Any]] = field(default_factory=list)
    scope_check: dict[str, Any] | None = None
    trade_plan: TradePlanInput | None = None
    ondemand_f10: dict[str, Any] | None = None


@dataclass(slots=True)
class DiagnosisReport:
    """Frozen diagnosis report: L1-L7 layers, conflicts, L8 rule summary and registry."""

    diag_run_id: str
    schema: str
    engine_version: str
    created_at: str
    as_of_date: str
    code: str
    canonical: str
    name: str
    asset_type: AssetType
    price_basis: str
    governance: dict[str, Any]
    input_provenance: dict[str, Any]
    layers: list[LayerResult]
    conflicts: list[CrossLayerConflict]
    summary: dict[str, Any]
    evidence_registry: dict[str, EvidenceItem]
    deterministic_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "diag_run_id": self.diag_run_id,
            "schema": self.schema,
            "engine_version": self.engine_version,
            "created_at": self.created_at,
            "as_of_date": self.as_of_date,
            "code": self.code,
            "canonical": self.canonical,
            "name": self.name,
            "asset_type": self.asset_type,
            "price_basis": self.price_basis,
            "governance": self.governance,
            "input_provenance": self.input_provenance,
            "layers": [layer.to_dict() for layer in self.layers],
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "summary": self.summary,
            "evidence_registry": {
                ref_id: item.to_dict() for ref_id, item in self.evidence_registry.items()
            },
            "deterministic_sha256": self.deterministic_sha256,
        }


def default_governance(*, ai_used: bool = False) -> dict[str, Any]:
    """Return the mandatory governance red lines for every diagnosis artifact."""

    return {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "live_execution_blocked": True,
        "broker_connected": False,
        "real_money": False,
        "ai_used": ai_used,
    }


def canonical_json(value: Any) -> str:
    """Serialize JSON deterministically (sorted keys, compact separators)."""

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def deterministic_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Strip volatile / post-hoc keys before computing the deterministic hash."""

    return {key: value for key, value in payload.items() if key not in VOLATILE_PAYLOAD_KEYS}


def compute_deterministic_sha256(payload: Mapping[str, Any]) -> str:
    """Return the hex SHA-256 of the frozen deterministic payload."""

    blob = canonical_json(deterministic_payload(payload)).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
