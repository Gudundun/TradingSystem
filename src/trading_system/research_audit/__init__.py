"""Module 3: Reverse Valuation / Expectation Gap (IDEA-005) and IDEA-009 audit gates.

Incrementally complements PR #54 static valuation and Gate 2 research with:
- Module 3A (expectation_engine / expectation_workbench): continuous reverse-valuation
  feasibility bands (two-stage DCF for non-financials, PB-ROE for banks/financials),
  seasonal SUE & post-announcement [-1, +5] CAR event studies, and non-breaking overlay
  helper ``attach_expectation_overlay``.
- Module 3B (thesis_audit_engine / thesis_audit_workbench): deterministic argument-graph
  audit separating FACT / ASSUMPTION / INFERENCE / QUESTION, blocking unsourced claims,
  circular reasoning, duplicate sources, and PIT violations, ranking Top VOI follow-up
  questions, plus ``audit_gate2_research_proposal`` for Gate 2 -> Gate 3 gating.
- Module 3C (discipline_gate): pre-trade redlines, eight buy-setup stop conversions,
  post-close holdings audit, slow-clock position caps, and mindset guardrails.
- Module 3D (multi_timeframe): read-only Adaptive Multi-Timeframe Horizon V1.1
  (strictly causal daily -> weekly/monthly aggregation, Weinstein weekly stage,
  four-profile horizon routing, anti-self-deception and hard-stop guardrails).

Governance boundary:
- status=PROPOSED, authority=False, formal_proof=False, investment_value=UNKNOWN
- Pure Python stdlib; zero new third-party dependencies; zero trade execution.
"""

from trading_system.research_audit import (
    discipline_gate,
    expectation_engine,
    expectation_workbench,
    multi_timeframe,
    thesis_audit_engine,
    thesis_audit_workbench,
    wyckoff_adapter,
)
from trading_system.research_audit.discipline_gate import (
    audit_holdings_post_close,
    audit_reasons,
    batch_preline_34,
    build_macro_cycle_context,
    build_market_context,
    build_sector_context,
    build_workbench,
    check_redlines,
    compute_stop_plan,
    evaluate_fear_bias,
    evaluate_pre_trade_plan,
    load_discipline_rules,
    load_sample_holdings_ledger,
    render_html,
    render_markdown,
)
from trading_system.research_audit.expectation_workbench import (
    attach_expectation_overlay,
    load_expectation_config,
)
from trading_system.research_audit.multi_timeframe import (
    FIXED_GUARDRAIL_NOTE_CN,
    FORBIDDEN_WORDS,
    GOVERNANCE_LABELS,
    PROFILE_ORDER,
    RULES_PATH,
    aggregate_monthly_bars_causal,
    aggregate_weekly_bars_causal,
    compare_exit_runs,
    compare_v10_vs_v11,
    evaluate_daily_signal,
    evaluate_timeframe_stance,
    load_rules,
    normalize_daily_bars,
    route_horizon_profile,
    simulate_daily_vs_adaptive_exit,
    simulate_daily_vs_adaptive_walk_forward,
)
from trading_system.research_audit.thesis_audit_workbench import (
    adapt_upstream_payloads,
    audit_gate2_research_proposal,
)
from trading_system.research_audit.wyckoff_adapter import (
    DIM4_NAME,
    RELATIVE_STRENGTH_UNKNOWN_LINE_CN,
    WYCKOFF_CARD_BOUNDARY_CN,
    build_risk_ruler_reference,
    build_vap_support_reference,
    build_wyckoff_supply_card,
    normalize_relative_strength_summary,
    resolve_relative_strength_summary,
    resolve_wyckoff_supply,
)

__all__ = [
    "DIM4_NAME",
    "FIXED_GUARDRAIL_NOTE_CN",
    "FORBIDDEN_WORDS",
    "GOVERNANCE_LABELS",
    "PROFILE_ORDER",
    "RELATIVE_STRENGTH_UNKNOWN_LINE_CN",
    "RULES_PATH",
    "WYCKOFF_CARD_BOUNDARY_CN",
    "adapt_upstream_payloads",
    "aggregate_monthly_bars_causal",
    "aggregate_weekly_bars_causal",
    "attach_expectation_overlay",
    "audit_holdings_post_close",
    "audit_gate2_research_proposal",
    "audit_reasons",
    "batch_preline_34",
    "build_macro_cycle_context",
    "build_market_context",
    "build_risk_ruler_reference",
    "build_sector_context",
    "build_vap_support_reference",
    "build_workbench",
    "build_wyckoff_supply_card",
    "check_redlines",
    "compare_exit_runs",
    "compare_v10_vs_v11",
    "compute_stop_plan",
    "discipline_gate",
    "evaluate_daily_signal",
    "evaluate_fear_bias",
    "evaluate_pre_trade_plan",
    "evaluate_timeframe_stance",
    "expectation_engine",
    "expectation_workbench",
    "load_discipline_rules",
    "load_expectation_config",
    "load_rules",
    "load_sample_holdings_ledger",
    "multi_timeframe",
    "normalize_daily_bars",
    "normalize_relative_strength_summary",
    "render_html",
    "render_markdown",
    "resolve_relative_strength_summary",
    "resolve_wyckoff_supply",
    "route_horizon_profile",
    "simulate_daily_vs_adaptive_exit",
    "simulate_daily_vs_adaptive_walk_forward",
    "thesis_audit_engine",
    "thesis_audit_workbench",
    "wyckoff_adapter",
]
