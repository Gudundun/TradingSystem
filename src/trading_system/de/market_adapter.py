"""Explicit TEST adapter; never presented as a selected real supplier."""

from datetime import date

from trading_system.de.market_contracts import DailyBar, MarketRecord


class SyntheticDailyMarketData:
    def __init__(self, records: tuple[MarketRecord, ...]) -> None:
        self.records = records

    def daily(self, symbol: str, day: date) -> MarketRecord:
        found = [
            r
            for r in self.records
            if isinstance(r.data, DailyBar) and r.data.symbol == symbol and r.data.trade_date == day
        ]
        if len(found) != 1:
            raise ValueError("Explicit exact synthetic bar required; absent is not suspension")
        return found[0]
