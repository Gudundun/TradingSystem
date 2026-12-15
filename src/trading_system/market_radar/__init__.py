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
    market_dashboard,
    market_engine,
    providers,
    sector_engine,
    sector_radar,
)
from trading_system.market_radar.market_dashboard import load_market_config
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
    "MarketBreadthProvider",
    "MarketIndexProvider",
    "SectorSeriesProvider",
    "find_suspicious_unadjusted_jumps",
    "load_market_config",
    "load_pilot_proxies",
    "load_sector_config",
    "market_dashboard",
    "market_engine",
    "providers",
    "sector_engine",
    "sector_radar",
]
