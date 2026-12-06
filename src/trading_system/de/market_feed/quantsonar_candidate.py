"""Explicit QuantSonar candidate extension point.

QuantSonar is registered as a research candidate only; it is not wired to a
live endpoint and every fetch fails loudly instead of returning synthetic data.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal, NoReturn

from trading_system.de.market_feed_contracts import (
    AdapterFetchError,
    FeedAdjustFactor,
    FeedDailyBar,
    FeedIntradayBar,
    FeedQuoteSnapshot,
    FeedTradingCalendar,
    InstrumentType,
    ProviderId,
)


@dataclass(frozen=True)
class QuantSonarCandidate:
    """Frozen descriptor for the not-yet-connected candidate source."""

    provider: ProviderId = "quantsonar_candidate"
    name: str = "QuantSonar"
    status: Literal["CANDIDATE"] = "CANDIDATE"
    note: str = "Candidate research source; no verified live endpoint configured"


QUANTSONAR_CANDIDATE = QuantSonarCandidate()


def _unavailable() -> NoReturn:
    raise AdapterFetchError(
        "quantsonar_candidate",
        "NOT_FOUND",
        "QuantSonar is registered as a candidate research source and not yet wired "
        "to a live endpoint",
    )


class QuantSonarCandidateAdapter:
    """Type-checked candidate stub; every capability raises a typed error."""

    provider: ProviderId = "quantsonar_candidate"
    descriptor = QUANTSONAR_CANDIDATE

    def fetch_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedDailyBar, ...], bytes]:
        _unavailable()

    def fetch_adjust_factors(
        self, symbol: str, start_date: date, end_date: date
    ) -> tuple[tuple[FeedAdjustFactor, ...], bytes]:
        _unavailable()

    def fetch_snapshots(
        self, symbols: Sequence[str]
    ) -> tuple[tuple[FeedQuoteSnapshot, ...], bytes]:
        _unavailable()

    def fetch_calendar(self, start_date: date, end_date: date) -> tuple[FeedTradingCalendar, bytes]:
        _unavailable()

    def fetch_5m_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedIntradayBar, ...], bytes]:
        _unavailable()
