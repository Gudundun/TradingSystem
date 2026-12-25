"""Supply/demand verification: Wyckoff M2A/M2.5 engines and hard-supply M2B store.

Incremental research evidence layer ported from IDEA-008:

- ``wyckoff_base``: pure offline, deterministic, strictly causal HFQ Wyckoff
  volume-price engine (Weis waves, rolling VSA residuals, Spring/UTAD/SOS/LPS,
  one-word limit-lock isolation, coexisting hypotheses).
- ``wyckoff_m25``: four-book fusion engine (SOT / 50% principle, Spring tiers
  and bear trap, 1-3 bar crisis management, bottom/distribution behaviors, VPA
  2x2 quadrant split by bar direction, causal 60-day VAP HVN support/resistance,
  five-position scorecard, 3:1 reward/risk and 1% risk ruler, hard-supply
  deadband arbitration).
- ``hard_supply_store``: independent SQLite store with strict PIT queries for
  SSE/SZSE ETF shares, Eastmoney margin (T-1), holder numbers, unlock calendar
  and insider changes, plus the polite injectable network collector.
- ``relative_strength``: pure offline four-dimension comparative relative
  strength kernel shared by sector indices and HFQ individual stocks (downside
  resilience -> lead speed -> upside elasticity -> RS structure), with
  resonance confidence multipliers, peer ranking and dual-layer labels.

Governance boundary: every output stays ``status=PROPOSED``, ``authority=False``,
``investment_value=UNKNOWN``, ``live_execution_blocked=True`` and
``broker_connected=False``; no live trading, no broker connection, no
investment advice.  Pure Python stdlib; zero new third-party dependencies.
"""

from __future__ import annotations

from trading_system.supply_demand import (
    config_paths,
    governance,
    hard_supply_store,
    relative_strength,
    wyckoff_base,
    wyckoff_m25,
)
from trading_system.supply_demand.config_paths import (
    CONFIG_DIR,
    DEFAULT_HARD_SUPPLY_RULES_PATH,
    DEFAULT_RELATIVE_STRENGTH_RULES_PATH,
    DEFAULT_WYCKOFF_BOOKS_RULES_PATH,
    DEFAULT_WYCKOFF_SUPPLY_RULES_PATH,
    lf_normalize,
    lf_sha256_bytes,
    lf_sha256_file,
    lf_sha256_short,
)
from trading_system.supply_demand.governance import (
    BANNED_ACTOR_PHRASES,
    assert_no_unsourced_actor_claims,
    find_unsourced_actor_claims,
    to_jsonable,
)
from trading_system.supply_demand.hard_supply_store import (
    REQUIRED_TABLES,
    FetchError,
    JsonFetcher,
    PoliteFetcher,
    build_cross_validation_payload,
    build_tasks,
    connect,
    create_schema,
    cross_validate_card,
    etf_hard_supply_snapshot,
    etf_share_summary,
    extract_m2a_dimension,
    insider_summary,
    latest_holder_num,
    lift_summary,
    load_hard_supply_config,
    load_idea002_counts,
    load_idea009_raw_close_map,
    margin_summary,
    parse_em_holder,
    parse_em_insider,
    parse_em_lift,
    parse_em_margin,
    parse_sse_shares,
    parse_szse_nav,
    parse_szse_share,
    run_sync,
    stock_hard_supply_snapshot,
    upsert_etf_nav,
    upsert_holder_num,
    upsert_insider,
    upsert_lift,
    upsert_margin,
    upsert_sse_shares,
)
from trading_system.supply_demand.relative_strength import (
    DIM_KEYS,
    DIM_LABELS_CN,
    GOVERNANCE_LABELS,
    analyze_relative_strength,
    classify_stage,
    combine_sector_and_stock_rs,
    compute_composite,
    is_low_activity_stock,
    load_relative_strength_config,
    normalize_bars,
    rank_peer_group,
    validate_price_basis,
    validate_relative_strength_config,
)
from trading_system.supply_demand.wyckoff_base import (
    CAUSE_CN,
    EVENT_CN,
    STATE_CN,
    VSA_STATUS_CN,
    WAVE_DIR_CN,
    WyckoffBar,
    WyckoffConfig,
    analyze,
    clv,
)
from trading_system.supply_demand.wyckoff_base import (
    load_config as load_wyckoff_config,
)
from trading_system.supply_demand.wyckoff_m25 import (
    M25_EVENT_CN,
    POSITION_CN,
    SIDE_LABEL_CN,
    SPRING_CODES,
    TRADABLE_SPRING_CODES,
    VPA_QUADRANT_CN,
    analyze_m25,
    apply_hard_supply_overlay,
    classify_deadband,
    compute_risk_block,
    compute_vap,
    etf_deadband,
    holder_deadband,
    margin_deadband,
)
from trading_system.supply_demand.wyckoff_m25 import (
    load_config as load_books_config,
)

__all__ = [
    "BANNED_ACTOR_PHRASES",
    "CAUSE_CN",
    "CONFIG_DIR",
    "DEFAULT_HARD_SUPPLY_RULES_PATH",
    "DEFAULT_RELATIVE_STRENGTH_RULES_PATH",
    "DEFAULT_WYCKOFF_BOOKS_RULES_PATH",
    "DEFAULT_WYCKOFF_SUPPLY_RULES_PATH",
    "DIM_KEYS",
    "DIM_LABELS_CN",
    "EVENT_CN",
    "GOVERNANCE_LABELS",
    "M25_EVENT_CN",
    "POSITION_CN",
    "REQUIRED_TABLES",
    "SIDE_LABEL_CN",
    "SPRING_CODES",
    "STATE_CN",
    "TRADABLE_SPRING_CODES",
    "VPA_QUADRANT_CN",
    "VSA_STATUS_CN",
    "WAVE_DIR_CN",
    "FetchError",
    "JsonFetcher",
    "PoliteFetcher",
    "WyckoffBar",
    "WyckoffConfig",
    "analyze",
    "analyze_m25",
    "analyze_relative_strength",
    "apply_hard_supply_overlay",
    "assert_no_unsourced_actor_claims",
    "build_cross_validation_payload",
    "build_tasks",
    "classify_deadband",
    "classify_stage",
    "clv",
    "combine_sector_and_stock_rs",
    "compute_composite",
    "compute_risk_block",
    "compute_vap",
    "config_paths",
    "connect",
    "create_schema",
    "cross_validate_card",
    "etf_deadband",
    "etf_hard_supply_snapshot",
    "etf_share_summary",
    "extract_m2a_dimension",
    "find_unsourced_actor_claims",
    "governance",
    "hard_supply_store",
    "holder_deadband",
    "insider_summary",
    "is_low_activity_stock",
    "latest_holder_num",
    "lf_normalize",
    "lf_sha256_bytes",
    "lf_sha256_file",
    "lf_sha256_short",
    "lift_summary",
    "load_books_config",
    "load_hard_supply_config",
    "load_idea002_counts",
    "load_idea009_raw_close_map",
    "load_relative_strength_config",
    "load_wyckoff_config",
    "margin_deadband",
    "margin_summary",
    "normalize_bars",
    "parse_em_holder",
    "parse_em_insider",
    "parse_em_lift",
    "parse_em_margin",
    "parse_sse_shares",
    "parse_szse_nav",
    "parse_szse_share",
    "rank_peer_group",
    "relative_strength",
    "run_sync",
    "stock_hard_supply_snapshot",
    "to_jsonable",
    "upsert_etf_nav",
    "upsert_holder_num",
    "upsert_insider",
    "upsert_lift",
    "upsert_margin",
    "upsert_sse_shares",
    "validate_price_basis",
    "validate_relative_strength_config",
    "wyckoff_base",
    "wyckoff_m25",
]
