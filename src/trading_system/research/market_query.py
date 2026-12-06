"""Unified read-only market query facade for Research modules.

Consumes D&E strictly through ``trading_system.de.application`` public contracts
and ``MarketFeedQueryPort``, never importing D&E infrastructure or external SDKs.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from trading_system.de.application import (
    DailyBar,
    FeedDailyBar,
    FeedQuoteSnapshot,
    MarketFeedQueryPort,
    ReconciliationConflict,
    compute_adjusted_series,
    parse_symbol,
)

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


class MarketFreshnessReport(BaseModel):
    """Explicit data coverage & freshness summary for Research consumers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    start_date: date
    end_date: date
    status: Literal["COMPLETE", "INCOMPLETE", "NO_CALENDAR"]
    bar_count: int = Field(ge=0)
    latest_trade_date: date | None
    missing_open_days: tuple[date, ...]
    conflict_count: int = Field(ge=0)
    warning_count: int = Field(default=0, ge=0)


class ResearchMarketReader:
    """Read-only Research query facade over D&E's MarketFeedQueryPort."""

    def __init__(self, port: MarketFeedQueryPort) -> None:
        self._port = port

    def daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        as_of: datetime | None = None,
    ) -> tuple[FeedDailyBar, ...]:
        canon = parse_symbol(symbol).canonical
        return self._port.query_daily_bars(
            canon, start_date, end_date, as_of_fetched_at=as_of, include_isolated=False
        )

    def adjusted_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        mode: Literal["QFQ", "HFQ"] = "QFQ",
        as_of: datetime | None = None,
    ) -> tuple[FeedDailyBar, ...]:
        """Compute deterministic QFQ/HFQ view on read without mutating raw unadjusted history."""
        canon = parse_symbol(symbol).canonical
        raw_bars = self.daily_bars(canon, start_date, end_date, as_of=as_of)
        as_of_date = as_of.astimezone(_SHANGHAI_TZ).date() if as_of is not None else None
        factors = self._port.query_adjust_factors(
            canon,
            end_date=as_of_date,
            as_of_fetched_at=as_of,
        )
        return compute_adjusted_series(raw_bars, factors, mode=mode, as_of_date=as_of_date)

    def freshness_status(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        as_of: datetime | None = None,
    ) -> MarketFreshnessReport:
        canon = parse_symbol(symbol).canonical
        bars = self.daily_bars(canon, start_date, end_date, as_of=as_of)
        hard_conflicts = self._port.query_conflicts(
            canon, start_date=start_date, end_date=end_date, severity="CONFLICT", limit=None
        )
        warnings = self._port.query_conflicts(
            canon, start_date=start_date, end_date=end_date, severity="WARNING", limit=None
        )
        try:
            if as_of is None:
                missing = self._port.query_missing_open_days(canon, start_date, end_date)
            else:
                calendar = self._port.query_calendar(start_date, end_date)
                open_days = set(calendar.open_days(start_date, end_date))
                present = {b.trade_date for b in bars}
                missing = tuple(sorted(open_days - present))
            status: Literal["COMPLETE", "INCOMPLETE", "NO_CALENDAR"] = (
                "COMPLETE" if not missing else "INCOMPLETE"
            )
        except ValueError:
            missing = ()
            status = "NO_CALENDAR"
        return MarketFreshnessReport(
            symbol=canon,
            start_date=start_date,
            end_date=end_date,
            status=status,
            bar_count=len(bars),
            latest_trade_date=bars[-1].trade_date if bars else None,
            missing_open_days=missing,
            conflict_count=len(hard_conflicts),
            warning_count=len(warnings),
        )

    def latest_snapshot(self, symbol: str) -> FeedQuoteSnapshot | None:
        return self._port.query_latest_snapshot(parse_symbol(symbol).canonical)

    def conflicts(
        self, symbol: str | None = None, *, limit: int = 100
    ) -> tuple[ReconciliationConflict, ...]:
        return self._port.query_conflicts(symbol, limit=limit)

    def t05_daily_bar(
        self, symbol: str, trade_date: date, *, as_of: datetime | None = None
    ) -> DailyBar | None:
        """Project a verified unadjusted bar into T05's DailyBar contract when supported."""
        bars = self.daily_bars(symbol, trade_date, trade_date, as_of=as_of)
        if not bars:
            return None
        return bars[0].to_t05_daily_bar_if_supported()
