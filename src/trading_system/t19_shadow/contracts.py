"""Immutable Pydantic contracts for the T19 PROD+SHADOW+HUMAN 4-gate golden run."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)

GateName = Literal[
    "GATE_1_EVIDENCE",
    "GATE_2_RESEARCH",
    "GATE_3_DECISION_PLAN",
    "GATE_4_ACTION_LEDGER",
]
GateVerdict = Literal["APPROVE", "REJECT"]
RunStatus = Literal[
    "AWAITING_GATE_1",
    "AWAITING_GATE_2",
    "AWAITING_GATE_3",
    "AWAITING_GATE_4",
    "PROD_SHADOW_MANUAL_PASSED",
    "REJECTED",
    "FAILED",
]

GATE_ORDER: tuple[GateName, ...] = (
    "GATE_1_EVIDENCE",
    "GATE_2_RESEARCH",
    "GATE_3_DECISION_PLAN",
    "GATE_4_ACTION_LEDGER",
)


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class T19Mode(_Frozen):
    """Execution safety mode: LIVE execution is structurally unrepresentable."""

    environment: Literal["PROD", "TEST", "DEV"]
    portfolio_mode: Literal["SHADOW"] = "SHADOW"
    execution_mode: Literal["SHADOW"] = "SHADOW"
    approval_path: Literal["HUMAN"] = "HUMAN"


class MarketPriceEvidence(_Frozen):
    symbol: str
    price_cny: str
    price_date: str
    source: str
    observed_at: datetime

    @field_validator("observed_at")
    @classmethod
    def _aware_observed_at(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        return value


class Gate1EvidencePayload(_Frozen):
    schema_version: Literal["t19.gate1-evidence@1"] = "t19.gate1-evidence@1"
    symbol: str
    pdf_filename: str
    pdf_sha256: str
    pdf_cas_key: str
    extractor: str
    page_count: int
    security_code: str
    security_name: str
    announcement_no: str
    report_period: str
    report_title: str
    unaudited: bool
    unaudited_quote: str
    currency: str
    currency_source: str
    layout: str
    period_header: str
    metrics: dict[str, dict[str, Any]]
    market_price: MarketPriceEvidence
    pit_cutoff_at: datetime

    @field_validator("pit_cutoff_at")
    @classmethod
    def _aware_cutoff(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("pit_cutoff_at must be timezone-aware")
        return value


class ResearchClaim(_Frozen):
    metric_key: str
    statement: str
    cited_value: str
    page: int
    quote: str


class Gate2ResearchPayload(_Frozen):
    schema_version: Literal["t19.gate2-research@1", "t19.gate2-research@2"] = "t19.gate2-research@1"
    symbol: str
    report_period: str
    thesis_headline: str
    summary: str
    stance: Literal["BULLISH", "NEUTRAL", "CAUTIOUS"]
    suggested_action: Literal["BUY", "HOLD", "WATCH"]
    bullish_points: tuple[str, ...]
    risk_points: tuple[str, ...]
    claims: tuple[ResearchClaim, ...]
    citation_check_passed: bool
    citation_warnings: tuple[str, ...]
    requested_model: str
    actual_provider: str
    actual_model: str | None
    base_url: str
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    cost_source: Literal["UNKNOWN"] = "UNKNOWN"
    latency_ms: int
    prompt_cas_key: str
    response_cas_key: str
    gate1_artifact_sha256: str
    valuation: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _v1_contract_forbids_v2_fields(self) -> Gate2ResearchPayload:
        if self.schema_version == "t19.gate2-research@1" and self.valuation is not None:
            raise ValueError("t19.gate2-research@1 forbids valuation; use t19.gate2-research@2")
        return self

    @model_serializer(mode="wrap")
    def _serialize_preserving_v1(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.schema_version == "t19.gate2-research@1":
            data.pop("valuation", None)
        return data


class Gate3DecisionPlanPayload(_Frozen):
    schema_version: Literal["t19.gate3-decision-plan@1", "t19.gate3-decision-plan@2"] = (
        "t19.gate3-decision-plan@1"
    )
    executable: Literal[False] = False
    human_approval_required: Literal[True] = True
    portfolio_mode: Literal["SHADOW"] = "SHADOW"
    execution_mode: Literal["SHADOW"] = "SHADOW"
    symbol: str
    action: Literal["BUY", "HOLD", "WATCH"]
    target_shares: int = Field(ge=0)
    lot_size: Literal[100] = 100
    reference_price_cny: str
    estimated_notional_cny: str
    estimated_commission_cny: str
    cash_before_cny: str
    cash_after_estimate_cny: str
    position_weight_pct: str
    max_position_pct: str
    risk_outcome: Literal["PASS", "REJECT"]
    risk_checks: tuple[str, ...]
    stop_loss_rule: str
    invalidation_condition: str
    rationale: str
    gate2_artifact_sha256: str
    governance_bundle: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _v1_contract_forbids_v2_fields(self) -> Gate3DecisionPlanPayload:
        if (
            self.schema_version == "t19.gate3-decision-plan@1"
            and self.governance_bundle is not None
        ):
            raise ValueError(
                "t19.gate3-decision-plan@1 forbids governance_bundle; use t19.gate3-decision-plan@2"
            )
        return self

    @model_serializer(mode="wrap")
    def _serialize_preserving_v1(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.schema_version == "t19.gate3-decision-plan@1":
            data.pop("governance_bundle", None)
        return data


class Gate4ActionLedgerPayload(_Frozen):
    schema_version: Literal["t19.gate4-action-ledger@1", "t19.gate4-action-ledger@2"] = (
        "t19.gate4-action-ledger@1"
    )
    portfolio_mode: Literal["SHADOW"] = "SHADOW"
    execution_mode: Literal["SHADOW"] = "SHADOW"
    broker_connected: Literal[False] = False
    shadow_order_id: str
    shadow_fill_id: str
    ledger_event_id: str
    approved_gate3_event_id: str
    symbol: str
    side: Literal["BUY", "NO_TRADE"]
    filled_shares: int = Field(ge=0)
    fill_price_cny: str
    gross_amount_cny: str
    commission_cny: str
    stamp_duty_cny: str
    total_cost_cny: str
    cash_before_cny: str
    cash_after_cny: str
    shares_before: int = Field(ge=0)
    shares_after: int = Field(ge=0)
    avg_cost_cny: str | None
    equity_after_cny: str
    booked_at: datetime
    gate3_artifact_sha256: str
    human_override: dict[str, Any] | None = None

    @field_validator("booked_at")
    @classmethod
    def _aware_booked_at(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("booked_at must be timezone-aware")
        return value

    @model_validator(mode="after")
    def _v1_contract_forbids_v2_fields(self) -> Gate4ActionLedgerPayload:
        if self.schema_version == "t19.gate4-action-ledger@1" and self.human_override is not None:
            raise ValueError(
                "t19.gate4-action-ledger@1 forbids human_override; use t19.gate4-action-ledger@2"
            )
        return self

    @model_serializer(mode="wrap")
    def _serialize_preserving_v1(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if self.schema_version == "t19.gate4-action-ledger@1":
            data.pop("human_override", None)
        return data


class GateDecisionRecord(_Frozen):
    event_id: str
    run_id: str
    gate: GateName
    verdict: GateVerdict
    reviewer: str = Field(min_length=1, max_length=120)
    notes: str = Field(max_length=2000)
    decided_at: datetime
    artifact_sha256: str

    @field_validator("decided_at")
    @classmethod
    def _aware_decided_at(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("decided_at must be timezone-aware")
        return value


class T19ShadowRunSnapshot(_Frozen):
    run_id: str
    created_at: datetime
    updated_at: datetime
    mode: T19Mode
    status: RunStatus
    symbol: str
    initial_cash_cny: str
    report_period: str
    announcement_no: str
    pdf_filename: str
    pdf_sha256: str
    gate1: Gate1EvidencePayload | None = None
    gate2: Gate2ResearchPayload | None = None
    gate3: Gate3DecisionPlanPayload | None = None
    gate4: Gate4ActionLedgerPayload | None = None
    decisions: tuple[GateDecisionRecord, ...] = ()
    final_receipt_sha256: str | None = None
