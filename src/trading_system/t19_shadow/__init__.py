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

__all__ = [
    "GATE_ORDER",
    "Gate1EvidencePayload",
    "Gate2ResearchPayload",
    "Gate3DecisionPlanPayload",
    "Gate4ActionLedgerPayload",
    "GateDecisionRecord",
    "GateName",
    "GateVerdict",
    "RunStatus",
    "T19Mode",
    "T19ShadowRunSnapshot",
]
