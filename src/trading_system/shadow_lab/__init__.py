"""Shadow lab: ETF universe, transparent strategies, T+1 broker simulator and engine.

Virtual-money research only.  No broker connection, no real orders; every
payload carries the governance red lines (``authority=false``,
``investment_value=UNKNOWN``, ``live_execution_blocked=true``).
"""

from __future__ import annotations

from trading_system.shadow_lab.arena import (
    ArenaTrackSpec,
    create_initial_arena_state,
    evaluate_arena_standings,
    list_arena_tracks,
    load_arena_config,
    run_arena_day,
)
from trading_system.shadow_lab.broker_sim import (
    apply_corporate_actions_for_date,
    create_initial_strategy_state,
    create_order,
    mark_to_market,
    settle_pending_orders_for_date,
)
from trading_system.shadow_lab.engine import (
    replay_shadow_lab_from_tdx,
    run_shadow_lab_day,
)
from trading_system.shadow_lab.etf_universe import (
    build_etf_universe,
    build_etf_universe_from_bars,
    classify_etf_category,
    compute_bar_metrics,
    load_shadow_lab_rules,
    match_etfs_for_theme,
    parse_tdx_tnf_names,
    read_day_bars_pit,
)
from trading_system.shadow_lab.strategies import (
    STRAT_HYBRID_RIGHT_SIDE,
    STRAT_MAINLINE_ETF,
    StrategySpec,
    evaluate_candidates,
    evaluate_position_exits,
    get_strategy_spec,
    list_strategies,
)

__all__ = [
    "ArenaTrackSpec",
    "STRAT_HYBRID_RIGHT_SIDE",
    "STRAT_MAINLINE_ETF",
    "StrategySpec",
    "apply_corporate_actions_for_date",
    "build_etf_universe",
    "build_etf_universe_from_bars",
    "classify_etf_category",
    "compute_bar_metrics",
    "create_initial_arena_state",
    "create_initial_strategy_state",
    "create_order",
    "evaluate_arena_standings",
    "evaluate_candidates",
    "evaluate_position_exits",
    "get_strategy_spec",
    "list_arena_tracks",
    "list_strategies",
    "load_arena_config",
    "load_shadow_lab_rules",
    "mark_to_market",
    "match_etfs_for_theme",
    "parse_tdx_tnf_names",
    "read_day_bars_pit",
    "replay_shadow_lab_from_tdx",
    "run_arena_day",
    "run_shadow_lab_day",
    "settle_pending_orders_for_date",
]
