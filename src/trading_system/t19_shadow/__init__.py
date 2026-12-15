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
from trading_system.t19_shadow.pg_store import (
    DEFAULT_PROD_SHADOW_PORT,
    RESERVED_TEST_PORTS,
    PostgresT19ShadowStore,
    open_pg_store_from_cluster,
    prod_shadow_cluster_status,
    provision_prod_shadow_cluster,
    start_prod_shadow_cluster,
    stop_prod_shadow_cluster,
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
    "DEFAULT_PROD_SHADOW_PORT",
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
    "PostgresT19ShadowStore",
    "RESERVED_TEST_PORTS",
    "RunStatus",
    "T19Mode",
    "T19ProdPreflightReport",
    "T19ShadowRunSnapshot",
    "T19StoreProtocol",
    "ValuationPolicyAnchors",
    "build_formal_gate3_bundle",
    "compute_multi_scenario_valuation",
    "open_pg_store_from_cluster",
    "prod_shadow_cluster_status",
    "provision_prod_shadow_cluster",
    "run_t19_prod_preflight",
    "start_prod_shadow_cluster",
    "stop_prod_shadow_cluster",
]
