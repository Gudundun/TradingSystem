"""Unit tests for MarketFeedSyncService: bootstrap, multi-day catch-up, fallback, crash resume."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from trading_system.de.market_feed.store import MarketFeedStore
from trading_system.de.market_feed.sync_service import MarketFeedSyncService
from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    AdapterFetchError,
    FeedAdjustFactor,
    FeedCalendarDay,
    FeedDailyBar,
    FeedIntradayBar,
    FeedQuoteSnapshot,
    FeedTradingCalendar,
    InstrumentType,
    ProviderId,
    parse_symbol,
)
from trading_system.platform.cas import LocalCAS
from trading_system.research.market_query import ResearchMarketReader

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=SHANGHAI_TZ)


def _mk_bar(
    symbol: str,
    day: date,
    close: str,
    provider: ProviderId,
    *,
    volume: str = "1000000",
    amount: str | None = "10000000.00",
) -> FeedDailyBar:
    info = parse_symbol(symbol)
    px = Decimal(close)
    return FeedDailyBar(
        symbol=info.canonical,
        exchange=info.exchange,
        instrument_type=info.instrument_type,
        trade_date=day,
        market_at=datetime(day.year, day.month, day.day, 15, 0, tzinfo=SHANGHAI_TZ),
        status="TRADED",
        open=px,
        high=px + Decimal("0.50"),
        low=px - Decimal("0.50"),
        close=px,
        volume=Decimal(volume),
        amount=Decimal(amount) if amount is not None else None,
        provider=provider,
        source_locator=f"{provider}:{info.canonical}:{day.isoformat()}",
        fetched_at=NOW,
    )


class _FakeCalendarAdapter:
    provider: ProviderId = "szse_calendar"

    def __init__(self, closed_days: set[date]) -> None:
        self.closed_days = closed_days

    def fetch_calendar(self, start_date: date, end_date: date) -> tuple[FeedTradingCalendar, bytes]:
        days: list[FeedCalendarDay] = []
        cur = start_date
        while cur <= end_date:
            days.append(
                FeedCalendarDay(
                    day=cur,
                    status="CLOSED" if cur in self.closed_days else "OPEN",
                    provider=self.provider,
                    source_locator="fake-szse",
                    fetched_at=NOW,
                )
            )
            cur += timedelta(days=1)
        return (
            FeedTradingCalendar(start=start_date, end=end_date, days=tuple(days)),
            b'{"calendar":"fake"}',
        )


class _FakeDailyAdapter:
    def __init__(
        self,
        provider: ProviderId,
        data: dict[str, list[FeedDailyBar]],
        *,
        fail_symbols: dict[str, AdapterFetchError] | None = None,
    ) -> None:
        self.provider = provider
        self.data = data
        self.fail_symbols = fail_symbols or {}
        self.calls: list[tuple[str, date, date]] = []

    def fetch_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedDailyBar, ...], bytes]:
        _ = instrument_type
        canon = parse_symbol(symbol).canonical
        self.calls.append((canon, start_date, end_date))
        if canon in self.fail_symbols:
            raise self.fail_symbols[canon]
        bars = tuple(b for b in self.data.get(canon, []) if start_date <= b.trade_date <= end_date)
        return bars, f"raw:{self.provider}:{canon}:{start_date}:{end_date}".encode()


class _FakeFactorAdapter:
    provider: ProviderId = "baostock"

    def fetch_adjust_factors(
        self, symbol: str, start_date: date, end_date: date
    ) -> tuple[tuple[FeedAdjustFactor, ...], bytes]:
        _ = start_date, end_date
        canon = parse_symbol(symbol).canonical
        return (
            (
                FeedAdjustFactor(
                    symbol=canon,
                    ex_dividend_date=date(2026, 7, 31),
                    fore_adjust_factor=Decimal("1.000000"),
                    back_adjust_factor=Decimal("3.162363"),
                    adjust_factor=Decimal("1.000000"),
                    provider="baostock",
                    source_locator="fake-af",
                    fetched_at=NOW,
                ),
            ),
            b"af-raw",
        )


class _FakeSnapshotAdapter:
    provider: ProviderId = "tencent_quote"

    def fetch_snapshots(
        self, symbols: Sequence[str]
    ) -> tuple[tuple[FeedQuoteSnapshot, ...], bytes]:
        snaps = tuple(
            FeedQuoteSnapshot(
                symbol=parse_symbol(s).canonical,
                name="TEST",
                last_price=Decimal("72.20"),
                quote_at=datetime(2026, 12, 4, 15, 0, tzinfo=SHANGHAI_TZ),
                fetched_at=NOW,
                provider="tencent_quote",
                source_locator=f"qt:{s}",
            )
            for s in symbols
        )
        return snaps, b"snap-raw"


class _FakeIntradayAdapter:
    provider: ProviderId = "baostock"

    def fetch_5m_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedIntradayBar, ...], bytes]:
        _ = end_date, instrument_type
        info = parse_symbol(symbol)
        return (
            (
                FeedIntradayBar(
                    symbol=info.canonical,
                    exchange=info.exchange,
                    instrument_type=info.instrument_type,
                    trade_date=start_date,
                    bar_end_at=datetime(
                        start_date.year, start_date.month, start_date.day, 15, 0, tzinfo=SHANGHAI_TZ
                    ),
                    open=Decimal("72.40"),
                    high=Decimal("72.50"),
                    low=Decimal("72.10"),
                    close=Decimal("72.20"),
                    volume=Decimal("500000"),
                    amount=Decimal("36100000.00"),
                    provider="baostock",
                    source_locator="fake-5m",
                    fetched_at=NOW,
                ),
            ),
            b"5m-raw",
        )


def test_bootstrap_tdx_then_online_catchup_and_idempotent_rerun(tmp_path: Path) -> None:
    store = MarketFeedStore(tmp_path / "mf" / "feed.sqlite", LocalCAS(tmp_path / "objects"))
    closed = {date(2026, 12, 5), date(2026, 12, 6)}
    cal = _FakeCalendarAdapter(closed)

    # TDX local covers Dec 1..2; PC was offline Dec 3..4; Baostock & Sina fill Dec 3..4.
    tdx = _FakeDailyAdapter(
        "tdx_local",
        {
            "002594.SZ": [
                _mk_bar("002594.SZ", date(2026, 12, 1), "10.00", "tdx_local"),
                _mk_bar("002594.SZ", date(2026, 12, 2), "10.10", "tdx_local"),
            ]
        },
    )
    bs = _FakeDailyAdapter(
        "baostock",
        {
            "002594.SZ": [
                _mk_bar("002594.SZ", date(2026, 12, 3), "10.20", "baostock"),
                _mk_bar("002594.SZ", date(2026, 12, 4), "10.30", "baostock"),
            ]
        },
    )
    sina = _FakeDailyAdapter(
        "akshare_sina",
        {
            "002594.SZ": [
                _mk_bar("002594.SZ", date(2026, 12, 3), "10.20", "akshare_sina", amount=None),
                _mk_bar("002594.SZ", date(2026, 12, 4), "10.30", "akshare_sina", amount=None),
            ]
        },
    )

    svc = MarketFeedSyncService(
        store,
        calendar_adapter=cal,
        online_adapters=(bs, sina),
        tdx_local_adapter=tdx,
        cross_check_adapter=sina,
        adjust_factor_adapter=_FakeFactorAdapter(),
        snapshot_adapter=_FakeSnapshotAdapter(),
        intraday_adapters=(_FakeIntradayAdapter(),),
        clock=lambda: NOW,
    )

    r1 = svc.sync_symbols(["002594.SZ"], date(2026, 12, 1), date(2026, 12, 6), mode="BOOTSTRAP")
    assert r1.symbols_succeeded == ("002594.SZ",)
    assert r1.missing_days_detected["002594.SZ"] == (date(2026, 12, 3), date(2026, 12, 4))
    assert r1.bars_inserted == 4
    assert r1.factors_inserted == 1
    assert r1.conflicts_recorded == 0

    reader = ResearchMarketReader(store)
    freshness = reader.freshness_status("002594.SZ", date(2026, 12, 1), date(2026, 12, 6))
    assert freshness.status == "COMPLETE"
    bars = reader.daily_bars("002594.SZ", date(2026, 12, 1), date(2026, 12, 6))
    assert len(bars) == 4
    assert bars[-1].quality_flag == "VERIFIED"

    # Re-running CATCH_UP detects 0 missing days and inserts 0 duplicates!
    r2 = svc.sync_symbols(["002594.SZ"], date(2026, 12, 1), date(2026, 12, 6), mode="CATCH_UP")
    assert r2.missing_days_detected["002594.SZ"] == ()
    assert r2.bars_inserted == 0

    snaps = svc.sync_snapshots(["002594.SZ"])
    assert len(snaps) == 1
    bars_5m = svc.sync_5m_bars("002594.SZ", date(2026, 12, 4), date(2026, 12, 4))
    assert len(bars_5m) == 1


def test_provider_fallback_conflict_isolation_and_checkpoint_resume(tmp_path: Path) -> None:
    store = MarketFeedStore(tmp_path / "mf" / "feed.sqlite", LocalCAS(tmp_path / "objects"))
    cal = _FakeCalendarAdapter(set())

    # Baostock times out on 600519.SH -> falls back to Sina;
    # On 002594.SZ, Baostock & Sina disagree on close -> isolated!
    bs = _FakeDailyAdapter(
        "baostock",
        {"002594.SZ": [_mk_bar("002594.SZ", date(2026, 12, 4), "72.20", "baostock")]},
        fail_symbols={
            "600519.SH": AdapterFetchError("baostock", "TIMEOUT", "simulated timeout"),
            "510300.SH": AdapterFetchError("baostock", "NETWORK", "simulated drop"),
        },
    )
    sina = _FakeDailyAdapter(
        "akshare_sina",
        {
            "002594.SZ": [
                _mk_bar("002594.SZ", date(2026, 12, 4), "72.99", "akshare_sina", amount=None)
            ],
            "600519.SH": [
                _mk_bar("600519.SH", date(2026, 12, 4), "1513.00", "akshare_sina", amount=None)
            ],
        },
        fail_symbols={
            "510300.SH": AdapterFetchError("akshare_sina", "RATE_LIMIT", "simulated 429"),
        },
    )

    svc = MarketFeedSyncService(
        store,
        calendar_adapter=cal,
        online_adapters=(bs, sina),
        cross_check_adapter=sina,
        clock=lambda: NOW,
    )

    # First run: 002594.SZ conflicts & is isolated; 600519.SH falls back to Sina; 510300.SH fails.
    r1 = svc.sync_symbols(
        ["002594.SZ", "600519.SH", "510300.SH"],
        date(2026, 12, 4),
        date(2026, 12, 4),
        run_id="resume-run-1",
    )
    assert set(r1.symbols_succeeded) == {"002594.SZ", "600519.SH"}
    assert "510300.SH" in r1.symbols_failed
    assert any("fallback_to=akshare_sina" in ev for ev in r1.fallback_events)
    assert r1.conflicts_recorded >= 1

    reader = ResearchMarketReader(store)
    # Conflicting 002594.SZ bar is excluded from clean daily_bars!
    assert reader.daily_bars("002594.SZ", date(2026, 12, 4), date(2026, 12, 4)) == ()
    assert len(reader.daily_bars("600519.SH", date(2026, 12, 4), date(2026, 12, 4))) == 1

    # Recover network for 510300.SH and resume same run_id: already-succeeded symbols skipped!
    bs.fail_symbols.pop("510300.SH")
    bs.data["510300.SH"] = [
        _mk_bar("510300.SH", date(2026, 12, 4), "4.080", "baostock", amount="4080000.00")
    ]
    bs.calls.clear()
    r2 = svc.sync_symbols(
        ["002594.SZ", "600519.SH", "510300.SH"],
        date(2026, 12, 4),
        date(2026, 12, 4),
        run_id="resume-run-1",
    )
    assert r2.resumed_from_checkpoint is True
    assert r2.symbols_failed == {}
    assert [c[0] for c in bs.calls] == ["510300.SH"]

    # P2-3: both attempt receipts for resume-run-1 were persisted in append-only sync_runs.
    import sqlite3

    with sqlite3.connect(store.db_path) as conn:
        run_count = conn.execute(
            "SELECT COUNT(*) FROM market_feed_sync_runs WHERE run_id='resume-run-1'"
        ).fetchone()[0]
    assert run_count == 2


def test_p1_5_empty_primary_bars_triggers_fallback_to_sina(tmp_path: Path) -> None:
    store = MarketFeedStore(tmp_path / "mf" / "feed.sqlite", LocalCAS(tmp_path / "objects"))
    cal = _FakeCalendarAdapter(set())
    bs_empty = _FakeDailyAdapter("baostock", {})
    sina = _FakeDailyAdapter(
        "akshare_sina",
        {
            "899050.BJ": [
                _mk_bar("899050.BJ", date(2026, 12, 4), "1000.00", "akshare_sina", amount=None)
            ]
        },
    )
    svc = MarketFeedSyncService(
        store,
        calendar_adapter=cal,
        online_adapters=(bs_empty, sina),
        cross_check_adapter=sina,
        clock=lambda: NOW,
    )
    report = svc.sync_symbols(["899050.BJ"], date(2026, 12, 4), date(2026, 12, 4))
    assert report.symbols_succeeded == ("899050.BJ",)
    assert any("fallback_to=akshare_sina" in ev for ev in report.fallback_events)
    assert len(store.query_daily_bars("899050.BJ", date(2026, 12, 4), date(2026, 12, 4))) == 1
