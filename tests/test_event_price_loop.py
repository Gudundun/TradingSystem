"""Offline unit tests for E5 ``trading_system.event_price_loop`` (zero network)."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.event_price_loop import (
    SOURCE_ORIGIN_CN,
    FetchPolicy,
    PoliteHttpClient,
    SourceOrigin,
    classify_announcement_title,
    classify_source_state,
    connect_sqlite_readonly,
    consume_symbol_window,
    evaluate_seed_price_feedback,
    extract_event_window_seeds,
    merge_append_only_events,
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


def test_title_classifier_separates_hard_scheduled_and_procedural_routine() -> None:
    hard = classify_announcement_title("关于拟签署重大资产重组框架协议暨复牌的公告")
    assert hard["catalyst_class"] == "HARD_EVENT"
    assert hard["tier"] == "SUBSTANTIVE"

    # Procedural meeting notice must NEVER be misclassified as hard event even if it mentions重组
    procedural = classify_announcement_title("关于召开审议重大资产重组事项股东大会的通知")
    assert procedural["catalyst_class"] == "ROUTINE"
    assert procedural["tier"] == "ROUTINE"

    scheduled = classify_announcement_title("2026年半年度报告摘要")
    assert scheduled["catalyst_class"] == "SCHEDULED_DISCLOSURE"
    assert scheduled["tier"] == "SUBSTANTIVE"

    legal = classify_announcement_title("北京某律师事务所关于股权激励计划的法律意见书")
    assert legal["catalyst_class"] == "ROUTINE"


def test_six_state_source_enum_completeness_and_honesty() -> None:
    assert len(SourceOrigin) == 6
    assert set(SOURCE_ORIGIN_CN.keys()) == {item.value for item in SourceOrigin}

    s1, _ = classify_source_state(
        official_hard_count=1,
        official_total=3,
        media_hits=0,
        media_covered=False,
        official_covered=True,
        fetch_status="FETCHED_OK",
    )
    assert s1 is SourceOrigin.SYSTEM_FETCHED_OFFICIAL

    s2, _ = classify_source_state(
        official_hard_count=0,
        official_total=0,
        media_hits=2,
        media_covered=True,
        official_covered=True,
        fetch_status="FETCHED_OK",
    )
    assert s2 is SourceOrigin.SYSTEM_FETCHED_MEDIA

    s3, _ = classify_source_state(
        official_hard_count=0,
        official_total=0,
        media_hits=0,
        media_covered=False,
        official_covered=False,
        fetch_status="OFFLINE_NOT_FETCHED",
        user_supplied_count=1,
    )
    assert s3 is SourceOrigin.USER_SUPPLIED_UNVERIFIED

    s4, _ = classify_source_state(
        official_hard_count=0,
        official_total=0,
        media_hits=0,
        media_covered=False,
        official_covered=False,
        fetch_status="FETCH_ERROR_RETRYABLE",
    )
    assert s4 is SourceOrigin.NOT_COLLECTED_YET

    s5, _ = classify_source_state(
        official_hard_count=0,
        official_total=0,
        media_hits=0,
        media_covered=True,
        official_covered=True,
        fetch_status="FETCHED_OK",
    )
    assert s5 is SourceOrigin.NO_PUBLIC_CATALYST_FOUND

    s6, _ = classify_source_state(
        official_hard_count=0,
        official_total=1,
        media_hits=0,
        media_covered=False,
        official_covered=True,
        fetch_status="FETCHED_OK",
    )
    assert s6 is SourceOrigin.OFFICIAL_FILING_NONE_NEED_HUMAN_NEWS_CHECK


def test_reverse_consumer_strict_pit_idempotent_append_and_polite_client() -> None:
    sleeps: list[float] = []
    calls = 0

    def _fake_post(_url: str, _body: bytes, timeout: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        assert timeout <= 15.0
        return {
            "announcements": [
                {
                    "secName": "测试股份",
                    "announcementTitle": "2026年度业绩预增公告",
                    "published_date": "2026-08-12",
                    "adjunctUrl": "finalpage/2026-08-12/123.pdf",
                },
                {
                    "secName": "测试股份",
                    "announcementTitle": "未来穿越公告（应被 PIT 截断）",
                    "published_date": "2026-08-25",
                    "adjunctUrl": "finalpage/2026-08-25/999.pdf",
                },
            ],
            "hasMore": False,
        }

    policy = FetchPolicy.from_config({"delay_s": 0.1, "timeout_s": 99.0})
    assert policy.delay_s >= 0.40
    assert policy.timeout_s <= 15.0
    client = PoliteHttpClient(policy, _fake_post, sleep_fn=sleeps.append, rng_fn=lambda: 0.0)

    res = consume_symbol_window(
        code="300502.SZ",
        name="新易盛",
        window_start="2026-08-01",
        window_end="2026-08-30",
        as_of_date="2026-08-15",
        allow_live_fetch=True,
        http_client=client,
    )
    assert calls == 1
    assert res.evidence_status is SourceOrigin.SYSTEM_FETCHED_OFFICIAL
    assert len(res.hard_events) == 1
    assert res.hard_events[0].published_date == "2026-08-12"

    # Official 0 filings keeps request_status OPEN (never auto-closes)
    empty_res = consume_symbol_window(
        code="600410.SH",
        name="华胜天成",
        window_start="2026-08-01",
        window_end="2026-08-15",
        as_of_date="2026-08-15",
        official_archive_covered=True,
        media_archive_covered=False,
        allow_live_fetch=False,
    )
    assert empty_res.evidence_status is SourceOrigin.OFFICIAL_FILING_NONE_NEED_HUMAN_NEWS_CHECK
    assert empty_res.request_status == "OPEN"

    # Idempotent append-only merge
    ev_dicts = [e.to_dict() for e in res.hard_events]
    m1, added1 = merge_append_only_events([], ev_dicts)
    m2, added2 = merge_append_only_events(m1, ev_dicts)
    assert added1 == 1
    assert added2 == 0
    assert len(m2) == 1


def test_forward_seeds_dedupe_and_orthogonal_price_feedback() -> None:
    seeds = extract_event_window_seeds(
        official_filings=[
            {
                "code": "300502.SZ",
                "name": "新易盛",
                "title": "关于签订重大合同的公告",
                "published_date": "2026-06-05",
            },
            {
                "code": "300502.SZ",
                "name": "新易盛",
                "title": "关于召开年度股东大会的通知",
                "published_date": "2026-06-06",
            },
        ],
        media_items=[
            {
                "code": "300502.SZ",
                "name": "新易盛",
                "title": "关于签订重大合同的公告",
                "published_date": "2026-06-05",
            },
            {
                "code": "600410.SH",
                "name": "华胜天成",
                "title": "公司中标算力中心项目订单",
                "published_date": "2026-06-25",
            },
        ],
        as_of_date="2026-06-26",
    )
    # Routine meeting filtered out; duplicate title kept as official
    assert len(seeds) == 2
    by_code = {s.code: s for s in seeds}
    assert by_code["300502.SZ"].source_origin is SourceOrigin.SYSTEM_FETCHED_OFFICIAL
    assert by_code["600410.SH"].source_origin is SourceOrigin.SYSTEM_FETCHED_MEDIA

    # Build 40 synthetic bars for 300502.SZ (rally +25% over 20d)
    bars: list[dict[str, Any]] = []
    cur = date(2026, 5, 25)
    idx = 0
    while len(bars) < 40:
        if cur.weekday() < 5:
            px = 100.0 + idx * 1.2
            bars.append({"date": cur.isoformat(), "close": px, "high": px * 1.02})
            idx += 1
        cur += timedelta(days=1)

    fb_leader = evaluate_seed_price_feedback(by_code["300502.SZ"], bars)
    assert fb_leader.feedback_status == "LEADER_FOLLOW_THROUGH"
    assert fb_leader.post_20d_return_pct is not None and fb_leader.post_20d_return_pct >= 15.0

    # Short forward window (< 20 bars) must honestly report SHORT_FORWARD_WINDOW_LIVE
    fb_short = evaluate_seed_price_feedback(by_code["600410.SH"], bars[:25])
    assert fb_short.feedback_status == "SHORT_FORWARD_WINDOW_LIVE"


def test_readonly_sqlite_blocks_writes(tmp_path: Path) -> None:
    db = tmp_path / "sample.sqlite"
    with sqlite3.connect(db) as rw:
        rw.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        rw.execute("INSERT INTO t VALUES (1)")
    conn = connect_sqlite_readonly(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO t VALUES (2)")
    finally:
        conn.close()


def test_event_price_loop_zero_forbidden_words() -> None:
    pkg_dir = Path(__file__).resolve().parents[1] / "src" / "trading_system" / "event_price_loop"
    for path in sorted(pkg_dir.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".json"}:
            text = path.read_text(encoding="utf-8")
            hits = [w for w in FORBIDDEN_ANTHROPOMORPHIC_WORDS if w in text]
            assert not hits, f"Forbidden words in {path.name}: {hits}"
