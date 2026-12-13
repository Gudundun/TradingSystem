"""CLI composition root for free A-share market feed ingestion and queries.

Keeps existing T05 ``market-submit / market-status / market-resume`` commands
in ``market_cli.py`` completely untouched. All runtime state is written strictly
under ``settings.storage_path`` (never inside the repository checkout).
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from trading_system.de.market_contracts import aware
from trading_system.de.market_feed.baostock_adapter import BaostockAdapter
from trading_system.de.market_feed.calendar_adapter import OfficialCalendarAdapter
from trading_system.de.market_feed.sina_adapter import SinaDailyAdapter
from trading_system.de.market_feed.store import MarketFeedStore
from trading_system.de.market_feed.sync_service import MarketFeedSyncService
from trading_system.de.market_feed.tdx_local import TdxLocalAdapter
from trading_system.de.market_feed.tencent_adapter import (
    TencentDailyAdapter,
    TencentQuoteAdapter,
)
from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    IntradayBarAdapter,
    parse_symbol,
)
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import Settings, load_settings
from trading_system.research.market_query import ResearchMarketReader


def build_store(settings: Settings) -> MarketFeedStore:
    cas = LocalCAS(settings.storage_path / "objects")
    return MarketFeedStore(settings.storage_path / "market_feed" / "market_feed.sqlite", cas)


def build_sync_service(
    store: MarketFeedStore,
    *,
    tdx_dir: Path | None = None,
) -> MarketFeedSyncService:
    baostock = BaostockAdapter()
    sina = SinaDailyAdapter()
    tencent_daily = TencentDailyAdapter()
    tencent_quote = TencentQuoteAdapter()
    calendar = OfficialCalendarAdapter(baostock=baostock)
    tdx_adapter: TdxLocalAdapter | None = None
    if tdx_dir is not None:
        if not tdx_dir.is_dir():
            raise ValueError(
                f"Configured --tdx-dir does not exist or is not a directory: {tdx_dir}"
            )
        tdx_adapter = TdxLocalAdapter(tdx_dir)
    intraday: list[IntradayBarAdapter] = []
    if tdx_adapter is not None:
        intraday.append(tdx_adapter)
    intraday.extend((baostock, sina))
    return MarketFeedSyncService(
        store,
        calendar_adapter=calendar,
        online_adapters=(baostock, sina, tencent_daily),
        tdx_local_adapter=tdx_adapter,
        cross_check_adapter=sina,
        adjust_factor_adapter=baostock,
        snapshot_adapter=tencent_quote,
        intraday_adapters=tuple(intraday),
    )


def _parse_symbols(raw: str | None, parser: argparse.ArgumentParser) -> tuple[str, ...]:
    if not raw:
        parser.error("--symbols is required (comma-separated, e.g. 002594.SZ,510300.SH)")
    items = [part.strip() for part in raw.split(",") if part.strip()]
    if not items:
        parser.error("--symbols must contain at least one symbol")
    return tuple(parse_symbol(item).canonical for item in items)


def _parse_date(raw: str | None, fallback: date) -> date:
    return date.fromisoformat(raw) if raw else fallback


def market_feed_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        settings = load_settings()
        settings.require_bootstrap_environment()
        store = build_store(settings)
        today = datetime.now(SHANGHAI_TZ).date()

        if args.command in {"market-feed-bootstrap", "market-feed-sync"}:
            symbols = _parse_symbols(args.symbols, parser)
            start_d = _parse_date(args.start_date, date(today.year - 1, 1, 1))
            end_d = _parse_date(args.end_date, today)
            tdx_path = Path(args.tdx_dir) if args.tdx_dir else None
            svc = build_sync_service(store, tdx_dir=tdx_path)
            mode: Literal["BOOTSTRAP", "CATCH_UP"] = (
                "BOOTSTRAP" if args.command == "market-feed-bootstrap" else "CATCH_UP"
            )
            report = svc.sync_symbols(
                symbols,
                start_d,
                end_d,
                mode=mode,
                cross_check=not bool(args.no_cross_check),
                run_id=args.run_id,
            )
            print(json.dumps(report.model_dump(mode="json"), ensure_ascii=False))
            return 0 if not report.symbols_failed else 2

        if args.command == "market-feed-query":
            if not args.symbol:
                parser.error("market-feed-query requires --symbol")
            canon = parse_symbol(args.symbol).canonical
            start_d = _parse_date(args.start_date, date(today.year, 1, 1))
            end_d = _parse_date(args.end_date, today)
            as_of = aware(datetime.fromisoformat(args.as_of)) if args.as_of else None
            reader = ResearchMarketReader(store)
            if args.adjust in {"QFQ", "HFQ"}:
                bars = reader.adjusted_bars(canon, start_d, end_d, mode=args.adjust, as_of=as_of)
            else:
                bars = reader.daily_bars(canon, start_d, end_d, as_of=as_of)
            freshness = reader.freshness_status(canon, start_d, end_d, as_of=as_of)
            payload: dict[str, Any] = {
                "symbol": canon,
                "adjust": args.adjust or "UNADJUSTED",
                "freshness": freshness.model_dump(mode="json"),
                "count": len(bars),
                "bars": [b.model_dump(mode="json") for b in bars],
            }
            print(json.dumps(payload, ensure_ascii=False))
            return 0

        if args.command == "market-feed-snapshot":
            symbols = _parse_symbols(args.symbols, parser)
            svc = build_sync_service(store)
            snaps = svc.sync_snapshots(symbols)
            print(
                json.dumps(
                    {"count": len(snaps), "snapshots": [s.model_dump(mode="json") for s in snaps]},
                    ensure_ascii=False,
                )
            )
            return 0

        if args.command == "market-feed-calendar":
            start_d = _parse_date(args.start_date, date(today.year, 1, 1))
            end_d = _parse_date(args.end_date, date(today.year, 12, 31))
            svc = build_sync_service(store)
            cal = svc.sync_calendar(start_d, end_d)
            open_days = cal.open_days(start_d, end_d)
            print(
                json.dumps(
                    {
                        "start": cal.start.isoformat(),
                        "end": cal.end.isoformat(),
                        "total_days": len(cal.days),
                        "open_days": len(open_days),
                        "first_open": open_days[0].isoformat() if open_days else None,
                        "last_open": open_days[-1].isoformat() if open_days else None,
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        parser.error(f"Unsupported market-feed command: {args.command}")
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "failure_category": type(exc).__name__, "message": str(exc)},
                ensure_ascii=False,
            )
        )
        return 1
