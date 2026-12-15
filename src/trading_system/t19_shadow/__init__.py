"""T19 PROD+SHADOW+HUMAN four-gate manual golden run orchestration.

This package operates strictly in SHADOW mode (never LIVE, never broker-connected)
and enforces explicit human verification at all four gates:
  1. GATE_1_EVIDENCE
  2. GATE_2_RESEARCH
  3. GATE_3_DECISION_PLAN
  4. GATE_4_ACTION_LEDGER
"""

from trading_system.t19_shadow.contracts import (
    GATE_ORDER,
    Gate1EvidencePayload,
    Gate2ResearchPayload,
    Gate3DecisionPlanPayload,
    Gate4ActionLedgerPayload,
    GateDecisionRecord,
    GateName,
    GateVerdict,
    RunStatus,
    T19Mode,
    T19ShadowRunSnapshot,
)
from trading_system.t19_shadow.governance_plan import (
    FormalGate3DecisionBundle,
    IPSGovernanceConfig,
    PortfolioPositionContext,
    build_formal_gate3_bundle,
)
from trading_system.t19_shadow.preflight import (
    POSTGRES_T19_SCHEMA_DDL,
    T19ProdPreflightReport,
    T19StoreProtocol,
    run_t19_prod_preflight,
)
from trading_system.t19_shadow.valuation import (
    MultiScenarioValuationPayload,
    ValuationPolicyAnchors,
    compute_multi_scenario_valuation,
)

__all__ = [
    "GATE_ORDER",
    "POSTGRES_T19_SCHEMA_DDL",
    "FormalGate3DecisionBundle",
    "Gate1EvidencePayload",
    "Gate2ResearchPayload",
    "Gate3DecisionPlanPayload",
    "Gate4ActionLedgerPayload",
    "GateDecisionRecord",
    "GateName",
    "GateVerdict",
    "IPSGovernanceConfig",
    "MultiScenarioValuationPayload",
    "PortfolioPositionContext",
    "RunStatus",
    "T19Mode",
    "T19ProdPreflightReport",
    "T19ShadowRunSnapshot",
    "T19StoreProtocol",
    "ValuationPolicyAnchors",
    "build_formal_gate3_bundle",
    "compute_multi_scenario_valuation",
    "run_t19_prod_preflight",
]
