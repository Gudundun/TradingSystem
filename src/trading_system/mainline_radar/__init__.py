"""Offline active mainline-radar package (PROPOSED, research-only)."""

from trading_system.mainline_radar.cohort_roles import evaluate_cohort_and_roles
from trading_system.mainline_radar.config import (
    AUTHORITY,
    INVESTMENT_VALUE,
    LIVE_EXECUTION_BLOCKED,
    PARAM_STATUS,
    SCHEMA,
    STATUS,
    load_mainline_radar_config,
    resolve_config,
    validate_mainline_radar_config,
)
from trading_system.mainline_radar.lifecycle_branches import (
    BRANCH_IDS,
    CATALYST_HOOK_STATUS,
    BranchContext,
    BranchRegistry,
    BranchRule,
    BranchSignal,
    build_default_branch_registry,
    evaluate_mainline_lifecycle,
)
from trading_system.mainline_radar.regime_adapter import (
    EffectiveRadarParams,
    MarketRegimeContext,
    classify_market_regime,
    resolve_effective_params,
)
from trading_system.mainline_radar.scanner import (
    NEWS_CATALYST,
    replay_mainline_history,
    scan_mainlines_on_date,
)
from trading_system.mainline_radar.tdx_blocks import (
    MEMBERSHIP_POLICY_BACKCAST,
    DailyBar,
    TdxBlock,
    filter_research_blocks,
    parse_infoharbor_block_dat,
    parse_infoharbor_blocks,
    read_infoharbor_blocks,
    read_tdx_day_bars,
    truncate_bars,
)

__all__ = [
    "AUTHORITY",
    "BRANCH_IDS",
    "CATALYST_HOOK_STATUS",
    "INVESTMENT_VALUE",
    "LIVE_EXECUTION_BLOCKED",
    "MEMBERSHIP_POLICY_BACKCAST",
    "NEWS_CATALYST",
    "PARAM_STATUS",
    "SCHEMA",
    "STATUS",
    "BranchContext",
    "BranchRegistry",
    "BranchRule",
    "BranchSignal",
    "DailyBar",
    "EffectiveRadarParams",
    "MarketRegimeContext",
    "TdxBlock",
    "build_default_branch_registry",
    "classify_market_regime",
    "evaluate_cohort_and_roles",
    "evaluate_mainline_lifecycle",
    "filter_research_blocks",
    "load_mainline_radar_config",
    "parse_infoharbor_block_dat",
    "parse_infoharbor_blocks",
    "read_infoharbor_blocks",
    "read_tdx_day_bars",
    "replay_mainline_history",
    "resolve_config",
    "resolve_effective_params",
    "scan_mainlines_on_date",
    "truncate_bars",
    "validate_mainline_radar_config",
]
