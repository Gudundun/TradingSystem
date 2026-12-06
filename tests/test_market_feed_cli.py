"""Offline CLI tests for market-feed-* commands (using isolated temp storage)."""

from __future__ import annotations

import json
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from trading_system.cli import main
from trading_system.de.market_feed.store import MarketFeedStore
from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    FeedAdjustFactor,
    FeedCalendarDay,
    FeedDailyBar,
    FeedTradingCalendar,
)
from trading_system.platform.cas import LocalCAS


def test_cli_market_feed_query_unadjusted_and_qfq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TS_ENVIRONMENT", "TEST")
    monkeypatch.setenv("TS_STORAGE_ROOT", str(tmp_path))

    store = MarketFeedStore(
        tmp_path / "test" / "market_feed" / "market_feed.sqlite",
        LocalCAS(tmp_path / "test" / "objects"),
    )
    now = datetime(2026, 12, 6, 12, 0, tzinfo=SHANGHAI_TZ)
    store.put_calendar(
        FeedTradingCalendar(
            start=date(2025, 1, 2),
            end=date(2025, 1, 2),
            days=(
                FeedCalendarDay(
                    day=date(2025, 1, 2),
                    status="OPEN",
                    provider="szse_calendar",
                    source_locator="test",
                    fetched_at=now,
                ),
            ),
        ),
        raw_bytes=b"cal",
    )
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
                source_locator="test",
                fetched_at=now,
                quality_flag="VERIFIED",
            )
        ],
        raw_bytes=b"bar",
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
                source_locator="test",
                fetched_at=now,
            )
        ],
        raw_bytes=b"af",
    )

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "market-feed-query",
            "--symbol",
            "002594.SZ",
            "--start-date",
            "2025-01-02",
            "--end-date",
            "2025-01-02",
            "--adjust",
            "QFQ",
        ],
    )
    rc = main()
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["symbol"] == "002594.SZ"
    assert payload["adjust"] == "QFQ"
    assert payload["freshness"]["status"] == "COMPLETE"
    assert payload["count"] == 1
    assert payload["bars"][0]["close"] == "88.9680"
    assert payload["bars"][0]["price_basis"] == "ADJUSTED_DERIVED"


def test_cli_rejects_prod_inside_repo_naive_as_of_and_missing_tdx_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. PROD environment refused
    monkeypatch.setenv("TS_ENVIRONMENT", "PROD")
    monkeypatch.setenv("TS_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["system", "market-feed-query", "--symbol", "002594.SZ"])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # 2. Storage root inside repository checkout refused
    monkeypatch.setenv("TS_ENVIRONMENT", "TEST")
    monkeypatch.setenv("TS_STORAGE_ROOT", str(Path(__file__).resolve().parents[1] / "tmp_bad"))
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # 3. Naive --as-of refused
    monkeypatch.setenv("TS_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "market-feed-query",
            "--symbol",
            "002594.SZ",
            "--as-of",
            "2026-12-04T15:00:00",
        ],
    )
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # 4. Nonexistent --tdx-dir fails fast
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "market-feed-bootstrap",
            "--symbols",
            "002594.SZ",
            "--tdx-dir",
            str(tmp_path / "does_not_exist"),
        ],
    )
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
