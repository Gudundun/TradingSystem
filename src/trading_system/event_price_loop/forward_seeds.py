"""Forward loop: extract PIT event seeds and evaluate independent price-action feedback.

Hard invariants:
- Event structural rating and realized price-action feedback are strictly separated
  on two orthogonal axes (never use post-event returns to re-score the event).
- Cross-source deduplication prioritizes official filings over archived media.
- Recent seeds without >= 20 forward trading bars are honestly labeled
  ``SHORT_FORWARD_WINDOW_LIVE`` (never fabricate future returns).
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from trading_system.event_price_loop.classifier import (
    classify_announcement_title,
    load_m35_rules,
    stable_event_id,
)
from trading_system.event_price_loop.models import (
    PRICE_FEEDBACK_STATUS_CN,
    EventWindowSeed,
    ForwardPriceFeedback,
    SourceOrigin,
)

BarLoader = Callable[[str], Sequence[Mapping[str, Any]]]


def extract_event_window_seeds(
    *,
    official_filings: Sequence[Mapping[str, Any]] = (),
    media_items: Sequence[Mapping[str, Any]] = (),
    as_of_date: str | None = None,
    rules: Mapping[str, Any] | None = None,
) -> list[EventWindowSeed]:
    """Build deduplicated PIT ``EventWindowSeed`` list (official > media precedence)."""

    cfg = rules if rules is not None else load_m35_rules()
    seed_cfg = cfg.get("forward_seed_rules") or {}
    scan_win = seed_cfg.get("recommended_scan_window") or [-5, 30]
    pre_days = int(scan_win[0]) if len(scan_win) >= 1 else -5
    post_days = int(scan_win[1]) if len(scan_win) >= 2 else 30
    media_kws = tuple(str(k) for k in (seed_cfg.get("media_catalyst_keywords") or ()))

    seeds: list[EventWindowSeed] = []
    seen_keys: set[tuple[str, str, str]] = set()

    # 1. Official filings first (highest provenance precedence)
    for row in official_filings:
        code = str(row.get("code") or "").strip().upper()
        title = str(row.get("title") or "").strip()
        pub = str(row.get("published_date") or row.get("event_date") or "").strip()[:10]
        if not code or not title or not pub:
            continue
        if as_of_date and pub > as_of_date:
            continue
        cls = classify_announcement_title(title, cfg)
        if cls["catalyst_class"] not in {"HARD_EVENT", "SCHEDULED_DISCLOSURE"}:
            continue
        dedupe_key = (code, pub, " ".join(title.split()))
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        src_sys = str(row.get("source_system") or "CNINFO")
        seeds.append(
            EventWindowSeed(
                seed_id=stable_event_id(code, pub, title, src_sys),
                code=code,
                name=str(row.get("name") or code).strip(),
                event_date=pub,
                title=title,
                source_origin=SourceOrigin.SYSTEM_FETCHED_OFFICIAL,
                source_system=src_sys,
                catalyst_class=str(cls["catalyst_class"]),
                action_tag=str(cls["action_tag"]),
                action_label_cn=str(cls["action_label_cn"]),
                scan_window_pre=pre_days,
                scan_window_post=post_days,
                url=str(row.get("url") or ""),
            )
        )

    # 2. Archived PIT media / mainline catalysts
    for row in media_items:
        code = str(row.get("code") or "").strip().upper()
        title = str(row.get("title") or "").strip()
        pub = str(row.get("published_date") or row.get("event_date") or "").strip()[:10]
        if not code or not title or not pub:
            continue
        if as_of_date and pub > as_of_date:
            continue
        if media_kws and not any(kw in title for kw in media_kws):
            continue
        dedupe_key = (code, pub, " ".join(title.split()))
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        cls = classify_announcement_title(title, cfg)
        src_sys = str(row.get("source_system") or "DAILY_DECISION_LOGS")
        seeds.append(
            EventWindowSeed(
                seed_id=stable_event_id(code, pub, title, src_sys),
                code=code,
                name=str(row.get("name") or code).strip(),
                event_date=pub,
                title=title,
                source_origin=SourceOrigin.SYSTEM_FETCHED_MEDIA,
                source_system=src_sys,
                catalyst_class=str(cls["catalyst_class"]),
                action_tag=str(cls["action_tag"]),
                action_label_cn=str(cls["action_label_cn"]),
                scan_window_pre=pre_days,
                scan_window_post=post_days,
                url=str(row.get("url") or ""),
            )
        )

    seeds.sort(key=lambda s: (s.event_date, s.code, s.seed_id), reverse=True)
    return seeds


def _sorted_bars(bars: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[float], list[float]]:
    rows: list[tuple[str, float, float]] = []
    for bar in bars:
        d = str(bar.get("date") or bar.get("trade_date") or "").strip()[:10]
        c = bar.get("close")
        h = bar.get("high", c)
        if not d or not isinstance(c, int | float) or float(c) <= 0:
            continue
        h_val = float(h) if isinstance(h, int | float) and float(h) > 0 else float(c)
        rows.append((d, float(c), h_val))
    rows.sort(key=lambda item: item[0])
    return [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]


def evaluate_seed_price_feedback(
    seed: EventWindowSeed,
    bars: Sequence[Mapping[str, Any]],
    *,
    min_matured_days: int = 20,
) -> ForwardPriceFeedback:
    """Measure independent ``[T-5, T+30]`` price action without altering event rating."""

    dates, closes, highs = _sorted_bars(bars)
    if not dates:
        return ForwardPriceFeedback(
            seed_id=seed.seed_id,
            code=seed.code,
            event_date=seed.event_date,
            latest_bar_date=None,
            forward_bars_available=0,
            feedback_status="MISSING_PRICE_BARS",
            feedback_status_cn=PRICE_FEEDBACK_STATUS_CN["MISSING_PRICE_BARS"],
        )

    # Anchor on the trading day on or immediately before event_date
    anchor_idx = bisect.bisect_right(dates, seed.event_date) - 1
    if anchor_idx < 0:
        anchor_idx = 0
    anchor_close = closes[anchor_idx]
    forward_avail = len(dates) - 1 - anchor_idx

    pre_5d: float | None = None
    if anchor_idx >= 5 and closes[anchor_idx - 5] > 0:
        pre_5d = round((anchor_close / closes[anchor_idx - 5] - 1.0) * 100.0, 2)

    def _ret_at(offset: int) -> float | None:
        idx = anchor_idx + offset
        if idx >= len(dates):
            return None
        return round((closes[idx] / anchor_close - 1.0) * 100.0, 2)

    post_5d = _ret_at(5)
    post_20d = _ret_at(20)
    post_30d = _ret_at(30)

    win_end_idx = min(len(dates) - 1, anchor_idx + 30)
    peak_runup: float | None = None
    max_dd: float | None = None
    if win_end_idx > anchor_idx:
        peak = anchor_close
        best_run = 0.0
        worst_dd = 0.0
        for idx in range(anchor_idx + 1, win_end_idx + 1):
            hi = highs[idx]
            cl = closes[idx]
            run = (hi / anchor_close - 1.0) * 100.0
            if run > best_run:
                best_run = run
            if cl > peak:
                peak = cl
            dd = (cl / peak - 1.0) * 100.0
            if dd < worst_dd:
                worst_dd = dd
        peak_runup = round(best_run, 2)
        max_dd = round(worst_dd, 2)

    if forward_avail < min_matured_days:
        status = "SHORT_FORWARD_WINDOW_LIVE"
    elif post_20d is not None and post_20d >= 15.0:
        status = "LEADER_FOLLOW_THROUGH"
    elif peak_runup is not None and peak_runup >= 10.0 and post_20d is not None and post_20d <= 2.0:
        status = "FALSE_BREAKOUT_FADE"
    elif post_20d is not None and post_20d >= 3.0:
        status = "MODERATE_POSITIVE"
    else:
        status = "WEAK_OR_NEGATIVE"

    return ForwardPriceFeedback(
        seed_id=seed.seed_id,
        code=seed.code,
        event_date=seed.event_date,
        latest_bar_date=dates[-1],
        forward_bars_available=forward_avail,
        feedback_status=status,
        feedback_status_cn=PRICE_FEEDBACK_STATUS_CN[status],
        pre_5d_return_pct=pre_5d,
        post_5d_return_pct=post_5d,
        post_20d_return_pct=post_20d,
        post_30d_return_pct=post_30d,
        peak_runup_pct=peak_runup,
        max_drawdown_pct=max_dd,
        metadata={"anchor_bar_date": dates[anchor_idx]},
    )


def evaluate_seeds_batch(
    seeds: Sequence[EventWindowSeed],
    bar_loader: BarLoader,
    *,
    min_matured_days: int = 20,
) -> list[dict[str, Any]]:
    """Pair each seed with its orthogonal price-action feedback axis."""

    cache: dict[str, Sequence[Mapping[str, Any]]] = {}
    paired: list[dict[str, Any]] = []
    for seed in seeds:
        if seed.code not in cache:
            cache[seed.code] = bar_loader(seed.code)
        fb = evaluate_seed_price_feedback(
            seed,
            cache[seed.code],
            min_matured_days=min_matured_days,
        )
        paired.append(
            {
                "event_axis": seed.to_dict(),
                "price_feedback_axis": fb.to_dict(),
            }
        )
    return paired
