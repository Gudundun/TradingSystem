"""Market feed sync orchestrator: bootstrap, multi-day catch-up, fallback, and crash recovery.

Owned by D&E. Orchestrates pluggable adapters (TDX local, Baostock, Sina,
Tencent, SZSE calendar) against the append-only ``MarketFeedStore`` with:
- Automatic multi-day PC-offline catch-up driven by official trading calendar.
- Ordered provider fallback on network/timeout/rate-limit/empty-data errors.
- Cross-source reconciliation and malformed/conflicting bar isolation.
- Per-symbol checkpoint persistence for crash/interrupt resumption.
- Idempotent re-execution with zero duplicate rows.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Literal
from uuid import uuid4

from trading_system.de.market_feed.reconciler import reconcile_daily_bars
from trading_system.de.market_feed.store import MarketFeedStore
from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    AdapterFetchError,
    AdjustFactorAdapter,
    DailyBarAdapter,
    FeedDailyBar,
    FeedIntradayBar,
    FeedQuoteSnapshot,
    FeedTradingCalendar,
    IntradayBarAdapter,
    QuoteSnapshotAdapter,
    ReconciliationOutcome,
    SyncRunReport,
    TradingCalendarAdapter,
    parse_symbol,
)

ReconcileFn = Callable[
    [str, Sequence[FeedDailyBar], Sequence[FeedDailyBar], datetime, date | None],
    ReconciliationOutcome,
]


def _default_now() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def _default_reconcile(
    symbol: str,
    primary_bars: Sequence[FeedDailyBar],
    secondary_bars: Sequence[FeedDailyBar],
    detected_at: datetime,
    today: date | None,
) -> ReconciliationOutcome:
    return reconcile_daily_bars(
        symbol,
        primary_bars,
        secondary_bars,
        detected_at=detected_at,
        today=today,
    )


class MarketFeedSyncService:
    """Coordinates history bootstrap, incremental/offline catch-up, fallback, and snapshots."""

    def __init__(
        self,
        store: MarketFeedStore,
        *,
        calendar_adapter: TradingCalendarAdapter,
        online_adapters: Sequence[DailyBarAdapter],
        tdx_local_adapter: DailyBarAdapter | None = None,
        cross_check_adapter: DailyBarAdapter | None = None,
        adjust_factor_adapter: AdjustFactorAdapter | None = None,
        snapshot_adapter: QuoteSnapshotAdapter | None = None,
        intraday_adapters: Sequence[IntradayBarAdapter] = (),
        reconcile_fn: ReconcileFn = _default_reconcile,
        clock: Callable[[], datetime] = _default_now,
    ) -> None:
        self.store = store
        self.calendar_adapter = calendar_adapter
        self.online_adapters = tuple(online_adapters)
        self.tdx_local_adapter = tdx_local_adapter
        self.cross_check_adapter = cross_check_adapter
        self.adjust_factor_adapter = adjust_factor_adapter
        self.snapshot_adapter = snapshot_adapter
        self.intraday_adapters = tuple(intraday_adapters)
        self.reconcile_fn = reconcile_fn
        self.clock = clock

    def sync_calendar(self, start_date: date, end_date: date) -> FeedTradingCalendar:
        calendar, raw_bytes = self.calendar_adapter.fetch_calendar(start_date, end_date)
        self.store.put_calendar(calendar, raw_bytes=raw_bytes)
        return calendar

    def _ensure_calendar(self, start_date: date, end_date: date) -> FeedTradingCalendar:
        try:
            return self.store.query_calendar(start_date, end_date)
        except ValueError:
            return self.sync_calendar(start_date, end_date)

    def _fetch_with_fallback(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        fallback_events: list[str],
    ) -> tuple[tuple[FeedDailyBar, ...], bytes, str]:
        if not self.online_adapters:
            raise RuntimeError("No online daily bar adapters configured")
        errors: list[str] = []
        for idx, adapter in enumerate(self.online_adapters):
            try:
                bars, raw = adapter.fetch_daily_bars(symbol, start_date, end_date)
                if not bars:
                    raise AdapterFetchError(
                        adapter.provider,
                        "EMPTY_DATA",
                        f"{adapter.provider} returned empty daily bars for {symbol}",
                    )
                if idx > 0:
                    fallback_events.append(
                        f"{symbol}:{start_date}..{end_date}:fallback_to={adapter.provider}"
                    )
                return bars, raw, adapter.provider
            except AdapterFetchError as exc:
                errors.append(f"{adapter.provider}({exc.category}):{exc}")
                fallback_events.append(f"{symbol}:{adapter.provider}_failed:{exc.category}")
            except Exception as exc:
                errors.append(f"{adapter.provider}({type(exc).__name__}):{exc}")
                fallback_events.append(f"{symbol}:{adapter.provider}_failed:{type(exc).__name__}")
        raise RuntimeError(f"All online adapters failed for {symbol}: {'; '.join(errors)}")

    def _reconcile_and_store(
        self,
        symbol: str,
        primary_bars: Sequence[FeedDailyBar],
        primary_raw: bytes,
        start_date: date,
        end_date: date,
        *,
        cross_check: bool,
        fallback_events: list[str],
        today: date,
    ) -> tuple[int, int, int, int]:
        primary_raw_key = self.store.stage_raw(primary_raw) if primary_raw else None
        tagged_primary = tuple(
            b.model_copy(update={"raw_cas_key": primary_raw_key})
            if primary_raw_key is not None and b.raw_cas_key is None
            else b
            for b in primary_bars
        )
        secondary_bars: tuple[FeedDailyBar, ...] = ()
        if cross_check and self.cross_check_adapter is not None and tagged_primary:
            primary_providers = {b.provider for b in tagged_primary}
            if primary_providers != {self.cross_check_adapter.provider}:
                try:
                    sec_bars, sec_raw = self.cross_check_adapter.fetch_daily_bars(
                        symbol, start_date, end_date
                    )
                    sec_key = self.store.stage_raw(sec_raw) if sec_raw else None
                    secondary_bars = tuple(
                        b.model_copy(update={"raw_cas_key": sec_key})
                        if sec_key is not None and b.raw_cas_key is None
                        else b
                        for b in sec_bars
                    )
                except Exception as exc:
                    fallback_events.append(
                        f"{symbol}:cross_check_{self.cross_check_adapter.provider}_skipped:{type(exc).__name__}"
                    )

        outcome = self.reconcile_fn(symbol, tagged_primary, secondary_bars, self.clock(), today)
        ins_a, ded_a, rev_a = self.store.put_daily_bars(outcome.accepted_bars)
        ins_i, ded_i, rev_i = self.store.put_daily_bars(outcome.isolated_bars)
        conf_n = self.store.put_conflicts(outcome.conflicts)
        return ins_a + ins_i, ded_a + ded_i, rev_a + rev_i, conf_n

    def sync_symbols(
        self,
        symbols: Sequence[str],
        start_date: date,
        end_date: date,
        *,
        mode: Literal["BOOTSTRAP", "INCREMENTAL", "CATCH_UP"] = "CATCH_UP",
        cross_check: bool = True,
        include_factors: bool = True,
        run_id: str | None = None,
    ) -> SyncRunReport:
        """Run bootstrap, incremental update, or multi-day offline catch-up with checkpointing."""
        started = self.clock()
        today = started.astimezone(SHANGHAI_TZ).date()
        active_run_id = run_id or f"sync-{uuid4().hex[:12]}"
        canonical_symbols = tuple(parse_symbol(s).canonical for s in symbols)
        already_done = self.store.load_succeeded_checkpoints(active_run_id)
        resumed = bool(already_done)

        calendar = self._ensure_calendar(start_date, end_date)
        open_days_all = calendar.open_days(start_date, end_date)

        succeeded: list[str] = []
        failed: dict[str, str] = {}
        missing_map: dict[str, tuple[date, ...]] = {}
        fallback_events: list[str] = []
        total_ins = 0
        total_ded = 0
        total_rev = 0
        total_conf = 0
        total_fac = 0

        for sym in canonical_symbols:
            if sym in already_done:
                succeeded.append(sym)
                missing_map[sym] = ()
                continue
            self.store.set_checkpoint(active_run_id, sym, "PENDING", updated_at=self.clock())
            try:
                # Step 1 (BOOTSTRAP): fast read-only local TDX history import first.
                if mode == "BOOTSTRAP" and self.tdx_local_adapter is not None:
                    try:
                        tdx_bars, tdx_raw = self.tdx_local_adapter.fetch_daily_bars(
                            sym, start_date, end_date
                        )
                        if tdx_bars:
                            ins, ded, rev, conf = self._reconcile_and_store(
                                sym,
                                tdx_bars,
                                tdx_raw,
                                start_date,
                                end_date,
                                cross_check=False,
                                fallback_events=fallback_events,
                                today=today,
                            )
                            total_ins += ins
                            total_ded += ded
                            total_rev += rev
                            total_conf += conf
                    except AdapterFetchError as exc:
                        fallback_events.append(f"{sym}:tdx_local_skipped:{exc.category}")

                # Step 2: compute exact missing open trading days from official calendar.
                missing = self.store.query_missing_open_days(sym, start_date, end_date)
                missing_map[sym] = missing

                # Step 3: fetch only missing range (or full window if bootstrap/missing).
                if missing:
                    fetch_lo = missing[0]
                    fetch_hi = missing[-1]
                    bars, raw, _prov = self._fetch_with_fallback(
                        sym, fetch_lo, fetch_hi, fallback_events
                    )
                    ins, ded, rev, conf = self._reconcile_and_store(
                        sym,
                        bars,
                        raw,
                        fetch_lo,
                        fetch_hi,
                        cross_check=cross_check,
                        fallback_events=fallback_events,
                        today=today,
                    )
                    total_ins += ins
                    total_ded += ded
                    total_rev += rev
                    total_conf += conf
                elif cross_check and open_days_all and mode == "BOOTSTRAP":
                    # Even when TDX covered the whole window, cross-verify latest 10 open days.
                    verify_lo = open_days_all[-min(10, len(open_days_all))]
                    verify_hi = open_days_all[-1]
                    bars, raw, _prov = self._fetch_with_fallback(
                        sym, verify_lo, verify_hi, fallback_events
                    )
                    ins, ded, rev, conf = self._reconcile_and_store(
                        sym,
                        bars,
                        raw,
                        verify_lo,
                        verify_hi,
                        cross_check=True,
                        fallback_events=fallback_events,
                        today=today,
                    )
                    total_ins += ins
                    total_ded += ded
                    total_rev += rev
                    total_conf += conf

                # Step 4: pull adjust factors for equities/ETFs when adapter present.
                if include_factors and self.adjust_factor_adapter is not None:
                    info = parse_symbol(sym)
                    if info.instrument_type != "INDEX":
                        try:
                            factors, f_raw = self.adjust_factor_adapter.fetch_adjust_factors(
                                sym, date(2015, 1, 1), end_date
                            )
                            if factors:
                                f_ins, _f_ded = self.store.put_adjust_factors(
                                    factors, raw_bytes=f_raw
                                )
                                total_fac += f_ins
                        except Exception as exc:
                            fallback_events.append(
                                f"{sym}:adjust_factor_skipped:{type(exc).__name__}"
                            )

                self.store.set_checkpoint(active_run_id, sym, "SUCCEEDED", updated_at=self.clock())
                succeeded.append(sym)
            except Exception as exc:
                self.store.set_checkpoint(
                    active_run_id,
                    sym,
                    "FAILED",
                    error_message=str(exc),
                    updated_at=self.clock(),
                )
                failed[sym] = str(exc)

        report = SyncRunReport(
            run_id=active_run_id,
            mode=mode,
            started_at=started,
            completed_at=self.clock(),
            symbols_requested=canonical_symbols,
            symbols_succeeded=tuple(succeeded),
            symbols_failed=failed,
            missing_days_detected=missing_map,
            bars_inserted=total_ins,
            bars_deduplicated=total_ded,
            bars_revised=total_rev,
            conflicts_recorded=total_conf,
            factors_inserted=total_fac,
            fallback_events=tuple(fallback_events),
            resumed_from_checkpoint=resumed,
        )
        self.store.put_sync_run(report)
        return report

    def sync_snapshots(self, symbols: Sequence[str]) -> tuple[FeedQuoteSnapshot, ...]:
        if self.snapshot_adapter is None:
            raise RuntimeError("No intraday snapshot adapter configured")
        snapshots, raw_bytes = self.snapshot_adapter.fetch_snapshots(symbols)
        if snapshots:
            self.store.put_snapshots(snapshots, raw_bytes=raw_bytes)
        return snapshots

    def sync_5m_bars(
        self, symbol: str, start_date: date, end_date: date
    ) -> tuple[FeedIntradayBar, ...]:
        """Lightweight 5-minute K-line extension entry (no minute scheduler)."""
        if not self.intraday_adapters:
            raise RuntimeError("No 5-minute intraday adapters configured")
        canon = parse_symbol(symbol).canonical
        errors: list[str] = []
        for adapter in self.intraday_adapters:
            try:
                bars, raw_bytes = adapter.fetch_5m_bars(canon, start_date, end_date)
                if not bars:
                    raise AdapterFetchError(
                        adapter.provider,
                        "EMPTY_DATA",
                        f"{adapter.provider} returned empty 5m bars for {canon}",
                    )
                self.store.put_5m_bars(bars, raw_bytes=raw_bytes)
                return bars
            except Exception as exc:
                errors.append(f"{adapter.provider}:{exc}")
        raise RuntimeError(f"All 5m adapters failed for {canon}: {'; '.join(errors)}")
