"""Module 1: Market Trend, Three-Color Regime Dashboard, and Sector Rotation Radar.

Ported from IDEA-007 (market dashboard & regime/style/bottoming) and IDEA-006
(30-sector mainline radar, 4-pilot sector lifecycle, top stagnation / tail ebb
warnings, and 3-scenario daily playbooks).

Governance boundary:
- status=PROPOSED, authority=False, investment_value=UNKNOWN
- param_status=V1_1_CANDIDATE_UNCALIBRATED
- Pure Python stdlib; zero new third-party dependencies; zero trade execution.
"""

from trading_system.market_radar import (
    industry_supply,
    industry_supply_v2,
    macro_cycle,
    macro_fetch,
    macro_storyline,
    market_dashboard,
    market_engine,
    policy_scenarios,
    providers,
    sector_engine,
    sector_radar,
)
from trading_system.market_radar.industry_supply import (
    build_discipline_hooks,
    check_evidence_conflict,
    compute_countdown,
    evaluate_dual_axis,
    get_adapter,
    load_financial_proxy,
    load_industry_anchor_events,
    load_industry_supply_ledger,
)
from trading_system.market_radar.macro_cycle import (
    build_context,
    evaluate_market_cycle,
    load_macro_cycle_config,
    load_macro_policy_ledger,
    synthesize_dual_clock,
)
from trading_system.market_radar.macro_storyline import (
    evaluate_macro_policy_context,
    load_macro_storylines_from_sqlite,
    load_macro_storylines_from_workbench,
    load_user_policy_anchors,
)
from trading_system.market_radar.market_dashboard import load_market_config
from trading_system.market_radar.policy_scenarios import (
    ActorConstraint,
    ClaimBasis,
    Direction,
    EconomicClaim,
    ExecutionGate,
    Exposure,
    GateAssessment,
    GateType,
    ImplementationAssessment,
    JurisdictionProcess,
    OfficialRef,
    PolicyScenarioSet,
    PolicyState,
    PolicyVersion,
    Precision,
    build_policy_scenarios,
    to_jsonable,
)
from trading_system.market_radar.providers import (
    MarketBreadthProvider,
    MarketIndexProvider,
    SectorSeriesProvider,
    find_suspicious_unadjusted_jumps,
)
from trading_system.market_radar.sector_radar import (
    load_pilot_proxies,
    load_sector_config,
)

__all__ = [
    "ActorConstraint",
    "ClaimBasis",
    "Direction",
    "EconomicClaim",
    "ExecutionGate",
    "Exposure",
    "GateAssessment",
    "GateType",
    "ImplementationAssessment",
    "JurisdictionProcess",
    "MarketBreadthProvider",
    "MarketIndexProvider",
    "OfficialRef",
    "PolicyScenarioSet",
    "PolicyState",
    "PolicyVersion",
    "Precision",
    "SectorSeriesProvider",
    "build_context",
    "build_discipline_hooks",
    "build_policy_scenarios",
    "check_evidence_conflict",
    "compute_countdown",
    "evaluate_dual_axis",
    "evaluate_macro_policy_context",
    "evaluate_market_cycle",
    "find_suspicious_unadjusted_jumps",
    "get_adapter",
    "industry_supply",
    "industry_supply_v2",
    "load_financial_proxy",
    "load_industry_anchor_events",
    "load_industry_supply_ledger",
    "load_macro_cycle_config",
    "load_macro_policy_ledger",
    "load_macro_storylines_from_sqlite",
    "load_macro_storylines_from_workbench",
    "load_market_config",
    "load_pilot_proxies",
    "load_sector_config",
    "load_user_policy_anchors",
    "macro_cycle",
    "macro_fetch",
    "macro_storyline",
    "market_dashboard",
    "market_engine",
    "policy_scenarios",
    "providers",
    "sector_engine",
    "sector_radar",
    "synthesize_dual_clock",
    "to_jsonable",
]
