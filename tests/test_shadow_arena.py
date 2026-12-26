"""Tests for ADR-008 Option 3 Multi-Track Shadow Arena (Champion + Benchmark + Challengers)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from trading_system.shadow_lab.arena import (
    ArenaTrackSpec,
    create_initial_arena_state,
    evaluate_arena_standings,
    list_arena_tracks,
    run_arena_day,
)

FORBIDDEN_ANTHROPOMORPHIC_WORDS = (
    "\u4e3b\u529b",
    "\u5e84\u5bb6",
    "\u673a\u6784\u5efa\u4ed3",
    "\u673a\u6784\u5438\u7b79",
    "\u6563\u6237\u6050\u614c",
    "\u4e3b\u529b\u75d5\u8ff9",
    "\u4e3b\u529b\u51fa\u8d27",
    "\u5e84\u5bb6\u51fa\u8d27",
)


def _sample_market_inputs(price: float, *, defensive: bool = False) -> dict[str, Any]:
    return {
        "market_context": {
            "tradability": "DEFENSIVE" if defensive else "ACTIVE",
            "red_lights": 2 if defensive else 0,
            "green_lights": 0 if defensive else 3,
            "sentiment": "EBB" if defensive else "MAIN_UP",
            "macro_cap": 0.4 if defensive else 0.8,
        },
        "mainlines": [
            {"name": "算力", "stage": "MAIN_UP", "heat": 6.5, "keywords": ["算力", "通信", "AI"]}
        ],
        "news_items": [],
        "etf_universe_items": [
            {
                "code": "510300.SH",
                "name": "沪深300ETF",
                "category": "BROAD_INDEX",
                "category_cn": "宽基",
                "close": price,
                "pct_1d": 0.8,
                "ma5": price * 0.99,
                "ma20": price * 0.97,
                "above_ma20": True,
                "dist_ma20_pct": 3.0,
                "ret_5d": 2.0,
                "avg20_amount": 3e9,
                "trend_score": 76.0,
                "vol_ratio_5_20": 1.25,
                "recent_10d_low": price * 0.95,
                "theme_tags": ["沪深300", "红利"],
            },
            {
                "code": "515880.SH",
                "name": "通信ETF",
                "category": "THEME",
                "category_cn": "主题",
                "close": price * 1.2,
                "pct_1d": 1.6,
                "ma5": price * 1.18,
                "ma20": price * 1.10,
                "above_ma20": True,
                "dist_ma20_pct": 9.1,
                "ret_5d": 4.5,
                "avg20_amount": 1.2e9,
                "trend_score": 84.0,
                "vol_ratio_5_20": 1.4,
                "recent_10d_low": price * 1.12,
                "theme_tags": ["通信", "算力"],
            },
        ],
        "stock_candidates": [
            {
                "code": "600001.SH",
                "name": "算力龙头",
                "close": price * 5.0,
                "pct_1d": 2.2,
                "ma5": price * 4.9,
                "ma10": price * 4.8,
                "ma20": price * 4.65,
                "above_ma20": True,
                "dist_ma20_pct": 7.5,
                "avg20_amount": 8e8,
                "trend_score": 82.0,
                "vol_ratio_5_20": 1.35,
                "recent_10d_low": price * 4.75,
                "cohort_role": "LEADER",
                "mainline": "算力",
                "macd_bullish": True,
                "breakout": True,
            }
        ],
        "bars_today": {
            "510300.SH": {
                "open": price,
                "high": price * 1.01,
                "low": price * 0.99,
                "close": price,
                "prev_close": price * 0.992,
                "ma20": price * 0.97,
            },
            "515880.SH": {
                "open": price * 1.2,
                "high": price * 1.22,
                "low": price * 1.18,
                "close": price * 1.2,
                "prev_close": price * 1.18,
                "ma20": price * 1.10,
            },
            "600001.SH": {
                "open": price * 5.0,
                "high": price * 5.1,
                "low": price * 4.9,
                "close": price * 5.0,
                "prev_close": price * 4.9,
                "ma20": price * 4.65,
            },
        },
        "benchmark_close": 3900.0 * (price / 4.0),
    }


def test_arena_tracks_config_and_parallel_execution() -> None:
    tracks = list_arena_tracks()
    assert len(tracks) == 5
    roles = [t.role for t in tracks]
    assert roles.count("CHAMPION") == 1
    assert roles.count("BENCHMARK") == 1
    assert roles.count("CHALLENGER") == 3
    assert all(isinstance(t, ArenaTrackSpec) for t in tracks)

    state = create_initial_arena_state()
    assert state["real_money"] is False
    assert state["authority"] is False
    assert state["live_execution_blocked"] is True
    assert state["broker_connected"] is False
    assert state["human_signoff_required"] is True

    # Run 5 trading days across offensive -> defensive shift
    d = date(2026, 12, 21)
    for idx in range(5):
        trade_d = (d + timedelta(days=idx)).isoformat()
        inputs = _sample_market_inputs(4.0 + idx * 0.05, defensive=(idx >= 3))
        state, summary = run_arena_day(state, trade_date=trade_d, **inputs)
        assert summary["ok"] is True
        assert summary["track_count"] == 5

    # Idempotent re-run on same date skips cleanly
    same_day_inputs = _sample_market_inputs(4.2, defensive=True)
    state, re_run = run_arena_day(state, trade_date="2026-12-25", **same_day_inputs)
    assert all(item.get("skipped") is True for item in re_run["track_results"])

    standings = evaluate_arena_standings(state)
    assert len(standings["leaderboard"]) == 5
    for row in standings["leaderboard"]:
        assert row["promotion_gate"]["human_signoff_required"] is True
        assert row["promotion_gate"]["auto_promote_blocked"] is True
        if row["role"] == "CHALLENGER":
            # Only 5 days -> must be ACCUMULATING_SAMPLES, never promoted early
            assert row["promotion_gate"]["status"] == "ACCUMULATING_SAMPLES"
            assert len(row["regimes_observed"]) == 2


def test_arena_files_zero_forbidden_words() -> None:
    base = Path(__file__).resolve().parents[1] / "src" / "trading_system" / "shadow_lab"
    for target in (base / "arena.py", base / "configs" / "v1_arena_tracks.json"):
        text = target.read_text(encoding="utf-8")
        hits = [w for w in FORBIDDEN_ANTHROPOMORPHIC_WORDS if w in text]
        assert not hits, f"Forbidden words in {target.name}: {hits}"
