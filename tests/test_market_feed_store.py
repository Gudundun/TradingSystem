"""Tests for append-only MarketFeedStore, LocalCAS evidence, and ResearchMarketReader."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading_system.de.market_feed.store import MarketFeedStore
from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    BarStatus,
    ExchangeCode,
    FeedAdjustFactor,
    FeedCalendarDay,
    FeedDailyBar,
    FeedIntradayBar,
    FeedQuoteSnapshot,
    FeedTradingCalendar,
    InstrumentType,
    ProviderId,
    QualityFlag,
    ReconciliationConflict,
)
from trading_system.platform.cas import LocalCAS
from trading_system.research.market_query import ResearchMarketReader


def _bar(
    symbol: str = "002594.SZ",
    day: date = date(2026, 12, 4),
    close: str = "72.20",
    volume: str = "34075815",
    amount: str | None = "2480782403.98",
    provider: ProviderId = "baostock",
    quality_flag: QualityFlag = "SINGLE_SOURCE",
    fetched_at: datetime | None = None,
    status: BarStatus = "TRADED",
) -> FeedDailyBar:
    ts = fetched_at or datetime(2026, 12, 4, 16, 0, tzinfo=SHANGHAI_TZ)
    exch: ExchangeCode = (
        "SH" if symbol.endswith(".SH") else ("BJ" if symbol.endswith(".BJ") else "SZ")
    )
    inst_type: InstrumentType = "ETF" if symbol.startswith(("51", "15")) else "STOCK"
    if status == "TRADED":
        return FeedDailyBar(
            symbol=symbol,
            exchange=exch,
            instrument_type=inst_type,
            trade_date=day,
            market_at=datetime(day.year, day.month, day.day, 15, 0, tzinfo=SHANGHAI_TZ),
            status="TRADED",
            open=Decimal("73.20"),
            high=Decimal("73.93"),
            low=Decimal("72.02"),
            close=Decimal(close),
            volume=Decimal(volume),
            amount=Decimal(amount) if amount is not None else None,
            provider=provider,
            source_locator=f"{provider}:{symbol}:{day.isoformat()}",
            fetched_at=ts,
            quality_flag=quality_flag,
        )
    return FeedDailyBar(
        symbol=symbol,
        exchange=exch,
        instrument_type=inst_type,
        trade_date=day,
        market_at=datetime(day.year, day.month, day.day, 15, 0, tzinfo=SHANGHAI_TZ),
        status="SUSPENDED",
        status_reason="baostock tradestatus=0",
        provider=provider,
        source_locator=f"{provider}:{symbol}:{day.isoformat()}",
        fetched_at=ts,
        quality_flag="SUSPENDED",
    )


def _store(tmp_path: Path) -> MarketFeedStore:
    cas = LocalCAS(tmp_path / "objects")
    return MarketFeedStore(tmp_path / "market_feed" / "feed.sqlite", cas)


def test_append_only_triggers_forbid_update_and_delete(tmp_path: Path) -> None:
    store = _store(tmp_path)
    inserted, dedup, revised = store.put_daily_bars([_bar()], raw_bytes=b"raw-day-1")
    assert (inserted, dedup, revised) == (1, 0, 0)

    conn = sqlite3.connect(store.db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            conn.execute("UPDATE market_feed_bars SET quality_flag='VERIFIED'")
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            conn.execute("DELETE FROM market_feed_bars")
    finally:
        conn.close()


def test_idempotent_dedup_and_pit_revision_history(tmp_path: Path) -> None:
    store = _store(tmp_path)
    t1 = datetime(2026, 12, 4, 16, 0, tzinfo=SHANGHAI_TZ)
    t2 = datetime(2026, 12, 5, 9, 0, tzinfo=SHANGHAI_TZ)

    b1 = _bar(close="72.20", fetched_at=t1)
    assert store.put_daily_bars([b1], raw_bytes=b"v1") == (1, 0, 0)
    # Re-ingesting identical facts with later fetched_at deduplicates cleanly.
    b1_dup = _bar(close="72.20", fetched_at=t2)
    assert store.put_daily_bars([b1_dup], raw_bytes=b"v1-again") == (0, 1, 0)

    # Revised fact appends v2 without overwriting v1; PIT replay still sees v1 at t1.
    b2 = _bar(close="72.25", fetched_at=t2)
    assert store.put_daily_bars([b2], raw_bytes=b"v2") == (0, 0, 1)

    history = store.query_bar_history("002594.SZ", date(2026, 12, 4))
    assert [b.close for b in history] == [Decimal("72.20"), Decimal("72.25")]
    assert history[0].raw_cas_key is not None
    assert store.cas.read(history[0].raw_cas_key) == b"v1"

    pit_at_t1 = store.query_daily_bars(
        "002594.SZ", date(2026, 12, 4), date(2026, 12, 4), as_of_fetched_at=t1
    )
    assert len(pit_at_t1) == 1
    assert pit_at_t1[0].close == Decimal("72.20")

    latest = store.query_daily_bars("002594.SZ", date(2026, 12, 4), date(2026, 12, 4))
    assert latest[0].close == Decimal("72.25")


def test_isolated_conflict_excluded_and_missing_days_detected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    t1 = datetime(2026, 12, 6, 10, 0, tzinfo=SHANGHAI_TZ)
    cal = FeedTradingCalendar(
        start=date(2026, 12, 1),
        end=date(2026, 12, 6),
        days=(
            FeedCalendarDay(
                day=date(2026, 12, 1),
                status="OPEN",
                provider="szse_calendar",
                source_locator="szse",
                fetched_at=t1,
            ),
            FeedCalendarDay(
                day=date(2026, 12, 2),
                status="OPEN",
                provider="szse_calendar",
                source_locator="szse",
                fetched_at=t1,
            ),
            FeedCalendarDay(
                day=date(2026, 12, 3),
                status="OPEN",
                provider="szse_calendar",
                source_locator="szse",
                fetched_at=t1,
            ),
            FeedCalendarDay(
                day=date(2026, 12, 4),
                status="OPEN",
                provider="szse_calendar",
                source_locator="szse",
                fetched_at=t1,
            ),
            FeedCalendarDay(
                day=date(2026, 12, 5),
                status="CLOSED",
                provider="szse_calendar",
                source_locator="szse",
                fetched_at=t1,
            ),
            FeedCalendarDay(
                day=date(2026, 12, 6),
                status="CLOSED",
                provider="szse_calendar",
                source_locator="szse",
                fetched_at=t1,
            ),
        ),
    )
    store.put_calendar(cal, raw_bytes=b"cal-2026-12")
    assert cal.to_t05_calendar("SZSE").session(date(2026, 12, 5)).status == "CLOSED"

    # Insert Dec 1 normal + Dec 2 CONFLICT_ISOLATED; Dec 3 & Dec 4 missing (PC powered off).
    store.put_daily_bars(
        [
            _bar(day=date(2026, 12, 1), quality_flag="VERIFIED"),
            _bar(day=date(2026, 12, 2), quality_flag="CONFLICT_ISOLATED"),
        ],
        raw_bytes=b"bars",
    )
    store.put_conflicts(
        [
            ReconciliationConflict(
                symbol="002594.SZ",
                trade_date=date(2026, 12, 2),
                field_name="close",
                primary_provider="baostock",
                primary_value="73.85",
                secondary_provider="akshare_sina",
                secondary_value="74.10",
                tolerance="0",
                severity="CONFLICT",
                reason="OHLC_MISMATCH",
                detected_at=t1,
            )
        ]
    )

    reader = ResearchMarketReader(store)
    freshness = reader.freshness_status("002594.SZ", date(2026, 12, 1), date(2026, 12, 6))
    assert freshness.status == "INCOMPLETE"
    assert freshness.bar_count == 1
    assert freshness.conflict_count == 1
    assert freshness.missing_open_days == (
        date(2026, 12, 2),
        date(2026, 12, 3),
        date(2026, 12, 4),
    )


def test_research_reader_adjusted_bars_and_t05_bridge_and_5m_store(tmp_path: Path) -> None:
    store = _store(tmp_path)
    t1 = datetime(2026, 12, 6, 10, 0, tzinfo=SHANGHAI_TZ)
    bar_2025 = FeedDailyBar(
        symbol="002594.SZ",
        exchange="SZ",
        instrument_type="STOCK",
        trade_date=date(2025, 1, 2),
        market_at=datetime(2025, 1, 2, 15, 0, tzinfo=SHANGHAI_TZ),
        status="TRADED",
        open=Decimal("283.0000"),
        high=Decimal("283.0800"),
        low=Decimal("269.4200"),
        close=Decimal("271.1000"),
        volume=Decimal("16878404"),
        amount=Decimal("4624073917.86"),
        provider="baostock",
        source_locator="bs:002594",
        fetched_at=t1,
        quality_flag="VERIFIED",
    )
    store.put_daily_bars([bar_2025], raw_bytes=b"byd-2025")
    store.put_adjust_factors(
        [
            FeedAdjustFactor(
                symbol="002594.SZ",
                ex_dividend_date=date(2024, 7, 29),
                fore_adjust_factor=Decimal("0.328174"),
                back_adjust_factor=Decimal("1.037805"),
                adjust_factor=Decimal("1.037805"),
                provider="baostock",
                source_locator="bs:af",
                fetched_at=t1,
            ),
            FeedAdjustFactor(
                symbol="002594.SZ",
                ex_dividend_date=date(2026, 7, 31),
                fore_adjust_factor=Decimal("1.000000"),
                back_adjust_factor=Decimal("3.162363"),
                adjust_factor=Decimal("1.000000"),
                provider="baostock",
                source_locator="bs:af",
                fetched_at=t1,
            ),
        ],
        raw_bytes=b"af-byd",
    )
    store.put_snapshots(
        [
            FeedQuoteSnapshot(
                symbol="002594.SZ",
                name="比亚迪",
                last_price=Decimal("72.20"),
                quote_at=datetime(2026, 12, 4, 15, 0, tzinfo=SHANGHAI_TZ),
                fetched_at=t1,
                provider="tencent_quote",
                source_locator="qt:sz002594",
            )
        ],
        raw_bytes=b"snap-byd",
    )
    store.put_5m_bars(
        [
            FeedIntradayBar(
                symbol="002594.SZ",
                exchange="SZ",
                instrument_type="STOCK",
                trade_date=date(2026, 12, 4),
                bar_end_at=datetime(2026, 12, 4, 15, 0, tzinfo=SHANGHAI_TZ),
                open=Decimal("72.40"),
                high=Decimal("72.49"),
                low=Decimal("72.20"),
                close=Decimal("72.20"),
                volume=Decimal("1038300"),
                amount=Decimal("75120388.22"),
                provider="baostock",
                source_locator="bs:5m",
                fetched_at=t1,
            )
        ],
        raw_bytes=b"5m-byd",
    )

    reader = ResearchMarketReader(store)
    qfq = reader.adjusted_bars("002594.SZ", date(2025, 1, 1), date(2025, 1, 5), mode="QFQ")
    assert len(qfq) == 1
    assert qfq[0].price_basis == "ADJUSTED_DERIVED"
    assert qfq[0].open == Decimal("92.8732")
    assert qfq[0].close == Decimal("88.9680")
    # Stored bar remains untouched UNADJUSTED!
    raw = reader.daily_bars("002594.SZ", date(2025, 1, 1), date(2025, 1, 5))
    assert raw[0].price_basis == "UNADJUSTED"
    assert raw[0].close == Decimal("271.1000")

    t05_bar = reader.t05_daily_bar("002594.SZ", date(2025, 1, 2))
    assert t05_bar is not None
    assert t05_bar.symbol == "002594.SZ"
    assert t05_bar.close == Decimal("271.1000")

    snap = reader.latest_snapshot("002594.SZ")
    assert snap is not None and snap.last_price == Decimal("72.20")
    assert len(store.query_5m_bars("002594.SZ", date(2026, 12, 4), date(2026, 12, 4))) == 1


def test_checkpoints_enable_crash_resume(tmp_path: Path) -> None:
    store = _store(tmp_path)
    now = datetime(2026, 12, 6, 10, 0, tzinfo=SHANGHAI_TZ)
    store.set_checkpoint("run-1", "002594.SZ", "SUCCEEDED", updated_at=now)
    store.set_checkpoint("run-1", "600519.SH", "FAILED", error_message="timeout", updated_at=now)
    assert store.load_succeeded_checkpoints("run-1") == frozenset({"002594.SZ"})


def test_p1_1_dedup_ignores_source_locator_window_changes(tmp_path: Path) -> None:
    store = _store(tmp_path)
    t1 = datetime(2026, 12, 4, 16, 0, tzinfo=SHANGHAI_TZ)
    t2 = datetime(2026, 12, 5, 16, 0, tzinfo=SHANGHAI_TZ)
    bar_win1 = _bar(fetched_at=t1).model_copy(
        update={"source_locator": "baostock:history:sz.002594:2026-12-01:2026-12-04"}
    )
    bar_win2 = _bar(fetched_at=t2).model_copy(
        update={"source_locator": "baostock:history:sz.002594:2026-11-01:2026-12-05"}
    )
    assert store.put_daily_bars([bar_win1], raw_bytes=b"w1") == (1, 0, 0)
    assert store.put_daily_bars([bar_win2], raw_bytes=b"w2") == (0, 1, 0)

    fac1 = FeedAdjustFactor(
        symbol="002594.SZ",
        ex_dividend_date=date(2026, 7, 31),
        fore_adjust_factor=Decimal("1.000000"),
        back_adjust_factor=Decimal("3.162363"),
        adjust_factor=Decimal("1.000000"),
        provider="baostock",
        source_locator="baostock:adjust-factor:sz.002594:2015-01-01:2026-12-04",
        fetched_at=t1,
    )
    fac2 = fac1.model_copy(
        update={
            "source_locator": "baostock:adjust-factor:sz.002594:2015-01-01:2026-12-05",
            "fetched_at": t2,
        }
    )
    assert store.put_adjust_factors([fac1], raw_bytes=b"f1") == (1, 0)
    assert store.put_adjust_factors([fac2], raw_bytes=b"f2") == (0, 1)


def test_p1_2_conflict_isolated_revision_never_resurrects_v1_or_unverified_tdx(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    t1 = datetime(2026, 12, 4, 16, 0, tzinfo=SHANGHAI_TZ)
    t2 = datetime(2026, 12, 5, 10, 0, tzinfo=SHANGHAI_TZ)

    # TDX unverified + Baostock v1 SINGLE_SOURCE at t1
    store.put_daily_bars(
        [
            _bar(provider="tdx_local", quality_flag="DEGRADED_AMOUNT_PRECISION", fetched_at=t1),
            _bar(provider="baostock", quality_flag="SINGLE_SOURCE", fetched_at=t1),
        ],
        raw_bytes=b"t1",
    )
    # Baostock v2 CONFLICT_ISOLATED at t2
    store.put_daily_bars(
        [_bar(provider="baostock", quality_flag="CONFLICT_ISOLATED", fetched_at=t2)],
        raw_bytes=b"t2",
    )

    # Latest clean query must exclude the conflicted date (neither v1 nor unverified TDX).
    assert store.query_daily_bars("002594.SZ", date(2026, 12, 4), date(2026, 12, 4)) == ()
    # PIT replay at t1 (before conflict was detected) still sees v1 cleanly.
    pit_t1 = store.query_daily_bars(
        "002594.SZ", date(2026, 12, 4), date(2026, 12, 4), as_of_fetched_at=t1
    )
    assert len(pit_t1) == 1
    assert pit_t1[0].provider == "baostock"
    assert pit_t1[0].quality_flag == "SINGLE_SOURCE"


def test_p1_3_and_p2_5_pit_adjusted_bars_no_lookahead_and_naive_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    t_2025 = datetime(2025, 2, 1, 16, 0, tzinfo=SHANGHAI_TZ)
    t_2026 = datetime(2026, 12, 6, 10, 0, tzinfo=SHANGHAI_TZ)
    store.put_daily_bars(
        [
            FeedDailyBar(
                symbol="002594.SZ",
                exchange="SZ",
                instrument_type="STOCK",
                trade_date=date(2025, 1, 2),
                market_at=datetime(2025, 1, 2, 15, 0, tzinfo=SHANGHAI_TZ),
                status="TRADED",
                open=Decimal("283.0000"),
                high=Decimal("283.0800"),
                low=Decimal("269.4200"),
                close=Decimal("271.1000"),
                volume=Decimal("16878404"),
                amount=Decimal("4624073917.86"),
                provider="baostock",
                source_locator="bs:2025",
                fetched_at=t_2025,
                quality_flag="VERIFIED",
            )
        ],
        raw_bytes=b"b2025",
    )
    store.put_adjust_factors(
        [
            FeedAdjustFactor(
                symbol="002594.SZ",
                ex_dividend_date=date(2024, 7, 29),
                fore_adjust_factor=Decimal("0.328174"),
                back_adjust_factor=Decimal("1.037805"),
                adjust_factor=Decimal("1.037805"),
                provider="baostock",
                source_locator="f2024",
                fetched_at=t_2025,
            ),
            FeedAdjustFactor(
                symbol="002594.SZ",
                ex_dividend_date=date(2026, 7, 31),
                fore_adjust_factor=Decimal("1.000000"),
                back_adjust_factor=Decimal("3.162363"),
                adjust_factor=Decimal("1.000000"),
                provider="baostock",
                source_locator="f2026",
                fetched_at=t_2026,
            ),
        ],
        raw_bytes=b"af",
    )

    reader = ResearchMarketReader(store)
    # PIT QFQ as_of 2025-02-01 must anchor to 2024-07-29 (factor=1.0), NOT 2026 split!
    pit_qfq = reader.adjusted_bars(
        "002594.SZ", date(2025, 1, 1), date(2025, 1, 31), mode="QFQ", as_of=t_2025
    )
    assert len(pit_qfq) == 1
    assert pit_qfq[0].close == Decimal("271.1000")

    # Naive datetime must be rejected deterministically.
    with pytest.raises(ValueError, match="Timezone-aware"):
        store.query_daily_bars(
            "002594.SZ",
            date(2025, 1, 1),
            date(2025, 1, 31),
            as_of_fetched_at=datetime(2025, 2, 1, 16, 0),
        )


def test_p2_4_freshness_separates_hard_conflicts_and_warnings(tmp_path: Path) -> None:
    store = _store(tmp_path)
    t1 = datetime(2026, 12, 6, 10, 0, tzinfo=SHANGHAI_TZ)
    store.put_calendar(
        FeedTradingCalendar(
            start=date(2026, 12, 4),
            end=date(2026, 12, 4),
            days=(
                FeedCalendarDay(
                    day=date(2026, 12, 4),
                    status="OPEN",
                    provider="szse_calendar",
                    source_locator="szse",
                    fetched_at=t1,
                ),
            ),
        ),
        raw_bytes=b"cal",
    )
    store.put_daily_bars([_bar(day=date(2026, 12, 4), quality_flag="VERIFIED")], raw_bytes=b"b")
    store.put_conflicts(
        [
            ReconciliationConflict(
                symbol="002594.SZ",
                trade_date=date(2026, 12, 4),
                field_name="volume",
                primary_provider="tdx_local",
                primary_value="100",
                secondary_provider="baostock",
                secondary_value="101",
                tolerance="abs<=2",
                severity="WARNING",
                reason="VOLUME_DELTA_WITHIN_TOLERANCE",
                detected_at=t1,
            )
        ]
    )
    report = ResearchMarketReader(store).freshness_status(
        "002594.SZ", date(2026, 12, 4), date(2026, 12, 4)
    )
    assert report.status == "COMPLETE"
    assert report.conflict_count == 0
    assert report.warning_count == 1
