"""Module 3: Reverse Valuation / Expectation Gap (IDEA-005) and Thesis Audit Gate (IDEA-009).

Incrementally complements PR #54 static valuation and Gate 2 research with:
- Module 3A (expectation_engine / expectation_workbench): continuous reverse-valuation
  feasibility bands (two-stage DCF for non-financials, PB-ROE for banks/financials),
  seasonal SUE & post-announcement [-1, +5] CAR event studies, and non-breaking overlay
  helper ``attach_expectation_overlay``.
- Module 3B (thesis_audit_engine / thesis_audit_workbench): deterministic argument-graph
  audit separating FACT / ASSUMPTION / INFERENCE / QUESTION, blocking unsourced claims,
  circular reasoning, duplicate sources, and PIT violations, ranking Top VOI follow-up
  questions, plus ``audit_gate2_research_proposal`` for Gate 2 -> Gate 3 gating.

Governance boundary:
- status=PROPOSED, authority=False, formal_proof=False, investment_value=UNKNOWN
- Pure Python stdlib; zero new third-party dependencies; zero trade execution.
"""

from trading_system.research_audit import (
    expectation_engine,
    expectation_workbench,
    thesis_audit_engine,
    thesis_audit_workbench,
)
from trading_system.research_audit.expectation_workbench import (
    attach_expectation_overlay,
    load_expectation_config,
)
from trading_system.research_audit.thesis_audit_workbench import (
    adapt_upstream_payloads,
    audit_gate2_research_proposal,
)

__all__ = [
    "adapt_upstream_payloads",
    "attach_expectation_overlay",
    "audit_gate2_research_proposal",
    "expectation_engine",
    "expectation_workbench",
    "load_expectation_config",
    "thesis_audit_engine",
    "thesis_audit_workbench",
]
