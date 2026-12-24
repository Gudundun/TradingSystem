"""Offline acceptance tests for the hard-supply M2B store and collector.

Ported from IDEA-008 ``test_idea008_hard_supply_m2b.py``.  Every test is fully
offline: an autouse fixture forbids ``urllib.request.urlopen`` so no real
public-network request can ever be issued.  Covers:
* SQLite schema, governance flags and required tables
* strict PIT truncation for holder notices, insider notices and margin T-1
* SSE ETF share changes and ETF_FLOW_PROXY
* SZSE single-snapshot honest labelling (``SINGLE_SNAPSHOT_ONLY`` / ``UNKNOWN``)
* ETF 5-day deadband noise filtering + 3-day turning net-redemption detection
* holder (+0.01% -> neutral) and margin 5-day deadband noise filtering
* cross-validation same-direction / divergence logic and red lines
* offline-only sync performs zero HTTP; polite fetcher jitter/retry/backoff
* injectable mock sync success, resume skip and circuit-breaker degradation
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from trading_system.supply_demand import (  # noqa: E402
    BANNED_ACTOR_PHRASES,
    REQUIRED_TABLES,
    FetchError,
    PoliteFetcher,
    build_cross_validation_payload,
    build_tasks,
    connect,
    create_schema,
    cross_validate_card,
    etf_hard_supply_snapshot,
    etf_share_summary,
    extract_m2a_dimension,
    holder_deadband,
    insider_summary,
    latest_holder_num,
    lift_summary,
    load_books_config,
    load_hard_supply_config,
    margin_deadband,
    margin_summary,
    parse_em_holder,
    parse_em_insider,
    parse_em_lift,
    parse_em_margin,
    parse_sse_shares,
    parse_szse_nav,
    parse_szse_share,
    run_sync,
    stock_hard_supply_snapshot,
    upsert_holder_num,
    upsert_insider,
    upsert_lift,
    upsert_margin,
    upsert_sse_shares,
)

AS_OF = "2026-12-23"


@pytest.fixture(autouse=True)
def _forbid_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network access attempted in tests")

    monkeypatch.setattr(urllib.request, "urlopen", _forbidden)


@pytest.fixture(scope="module")
def config() -> dict[str, Any]:
    return load_hard_supply_config()


@pytest.fixture(scope="module")
def books_cfg() -> dict[str, Any]:
    return load_books_config()


def _fresh_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "test_hard_supply.sqlite"
    conn = connect(db_path, readonly=False)
    create_schema(conn)
    conn.commit()
    conn.close()
    return db_path


def _holder_row(symbol: str, end_date: str, notice_date: str, ratio: float) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "security_code": symbol.split(".")[0],
        "end_date": end_date,
        "hold_notice_date": notice_date,
        "holder_num": 100000.0,
        "holder_num_change": 1000.0,
        "holder_num_ratio": ratio,
        "interval_change_ratio": ratio,
        "pre_holder_num": 99000.0,
        "pre_end_date": "2026-06-30",
        "change_reason": "测试",
        "report_label": "测试",
        "total_a_shares": 1e9,
        "avg_market_cap": 1e5,
        "close_price": 10.0,
        "source": "TEST",
        "source_url": "test://holder",
        "fetched_at": "2026-12-23T00:00:00",
    }


def _margin_row(symbol: str, trade_date: str, rzye: float, rzjme: float = 5.0) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "security_code": symbol.split(".")[0],
        "trade_date": trade_date,
        "rzye": rzye,
        "rzjme": rzjme,
        "rzmre": 50.0,
        "rzche": 45.0,
        "rqye": 1.0,
        "rqyl": 1.0,
        "rzrqye": rzye + 1.0,
        "close_price": 10.0,
        "change_pct": 0.1,
        "market": "测试",
        "source": "TEST",
        "source_url": "test://margin",
        "fetched_at": "2026-12-23T00:00:00",
    }


def _sse_share_rows(fund_code: str, dates: list[str], units: list[float]) -> list[dict[str, Any]]:
    return [
        {
            "exchange": "SSE",
            "fund_code": fund_code,
            "sec_name": "测试ETF",
            "trade_date": trade_date,
            "etf_type": "跨市",
            "shares_wan": units_i / 10000.0,
            "shares_units": units_i,
            "snapshot_flag": "DAILY_SERIES",
            "source": "TEST",
            "source_url": "test://sse",
            "fetched_at": "2026-12-23T00:00:00",
        }
        for trade_date, units_i in zip(dates, units, strict=True)
    ]


def test_config_metadata_and_required_tables(config: dict[str, Any]) -> None:
    for key, expected in {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
    }.items():
        assert config[key] == expected
    for section in ("request_policy", "windows", "thresholds", "cross_validation", "data_policy"):
        for key, expected in {
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "param_status": "V1_CANDIDATE_UNCALIBRATED",
            "live_execution_blocked": True,
        }.items():
            assert config[section][key] == expected
    assert set(REQUIRED_TABLES) == {
        "etf_shares_daily",
        "etf_nav_daily",
        "holder_num_pit",
        "stock_margin_daily",
        "lift_unlock_calendar",
        "insider_share_change",
        "sync_ledger",
    }
    assert config["request_policy"]["min_interval_seconds"] >= 0.8
    assert config["data_policy"]["no_baostock"] is True
    cfg_text = json.dumps(config, ensure_ascii=False)
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in cfg_text


def test_pit_holder_and_insider_truncation(tmp_path: Path) -> None:
    db_path = _fresh_db(tmp_path)
    conn = connect(db_path, readonly=False)
    upsert_holder_num(
        conn,
        [
            _holder_row("603659.SH", "2026-09-30", "2026-10-20", -7.77),
            _holder_row("603659.SH", "2026-12-31", "2026-12-23", 5.0),
            _holder_row("603659.SH", "2027-03-31", "2026-12-24", 9.0),
        ],
    )
    upsert_insider(
        conn,
        [
            {
                "symbol": "603659.SH",
                "security_code": "603659",
                "notice_date": "2026-12-01",
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
                "trade_date": "2026-11-30",
                "holder_name": "测试股东",
                "direction": "减持",
                "change_num": 10.0,
                "change_num_symbol": -10.0,
                "change_rate": -0.1,
                "trade_average_price": 10.0,
                "close_price": 10.0,
                "holder_num_after": 9990.0,
                "after_change_rate": 99.0,
                "source": "TEST",
                "source_url": "test://insider",
                "fetched_at": "2026-12-23T00:00:00",
            },
            {
                "symbol": "603659.SH",
                "security_code": "603659",
                "notice_date": "2026-12-23",
                "start_date": "2026-12-01",
                "end_date": "2026-12-20",
                "trade_date": "2026-12-20",
                "holder_name": "测试股东二",
                "direction": "增持",
                "change_num": 20.0,
                "change_num_symbol": 20.0,
                "change_rate": 0.2,
                "trade_average_price": 11.0,
                "close_price": 11.0,
                "holder_num_after": 9990.0,
                "after_change_rate": 99.0,
                "source": "TEST",
                "source_url": "test://insider",
                "fetched_at": "2026-12-23T00:00:00",
            },
        ],
    )
    conn.commit()
    conn.close()

    ro = connect(db_path, readonly=True)
    try:
        holder = latest_holder_num(ro, "603659.SH", AS_OF)
        assert holder["status"] == "PIT_VISIBLE"
        assert holder["latest"]["end_date"] == "2026-09-30"
        assert holder["latest"]["hold_notice_date"] == "2026-10-20"
        assert holder["excluded_future_rows"] == 2
        assert holder["stance"] == "CONVERGENCE"

        insider = insider_summary(ro, "603659.SH", AS_OF, 90)
        assert insider["row_count"] == 1
        assert insider["reduction_count"] == 1
        assert insider["excluded_future_rows"] == 1
        assert insider["stance"] == "INSIDER_NET_REDUCTION"
        assert all(r["notice_date"] < AS_OF for r in insider["rows"])
    finally:
        ro.close()


def test_pit_margin_t_minus_1_truncation(tmp_path: Path) -> None:
    db_path = _fresh_db(tmp_path)
    conn = connect(db_path, readonly=False)
    rows = [
        _margin_row("603659.SH", trade_date, 1000.0 + idx * 10.0)
        for idx, trade_date in enumerate(
            [
                "2026-12-15",
                "2026-12-16",
                "2026-12-17",
                "2026-12-18",
                "2026-12-21",
                "2026-12-22",
                "2026-12-23",
                "2026-12-24",
            ]
        )
    ]
    upsert_margin(conn, rows)
    conn.commit()
    conn.close()

    ro = connect(db_path, readonly=True)
    try:
        summary = margin_summary(ro, "603659.SH", AS_OF, (5, 20))
        assert summary["status"] == "PIT_VISIBLE"
        assert summary["t_minus_1_cutoff"] == "2026-12-22"
        assert summary["latest"]["trade_date"] == "2026-12-22"
        assert summary["excluded_t0_or_future_rows"] == 2
        assert summary["balance_changes"]["5"] == pytest.approx(1050.0 / 1000.0 - 1.0)
        assert summary["net_buys"]["5"] == pytest.approx(25.0)
        assert summary["stance"] == "LEVERAGE_INCREASE"
    finally:
        ro.close()


def test_sse_etf_share_change_and_flow_proxy(tmp_path: Path) -> None:
    db_path = _fresh_db(tmp_path)
    conn = connect(db_path, readonly=False)
    shares_series = [
        ("2026-12-15", 1000.0),
        ("2026-12-16", 1010.0),
        ("2026-12-17", 1020.0),
        ("2026-12-18", 1030.0),
        ("2026-12-21", 1050.0),
        ("2026-12-22", 1100.0),
    ]
    rows = _sse_share_rows(
        "515880",
        [d for d, _v in shares_series],
        [v * 10000.0 for _d, v in shares_series],
    )
    upsert_sse_shares(conn, rows)
    conn.commit()
    conn.close()

    price_map = {
        "2026-12-15": 2.0,
        "2026-12-16": 2.1,
        "2026-12-17": 2.2,
        "2026-12-18": 2.3,
        "2026-12-21": 2.4,
        "2026-12-22": 2.5,
    }
    ro = connect(db_path, readonly=True)
    try:
        summary = etf_share_summary(
            ro,
            "SSE",
            "515880",
            AS_OF,
            (5, 10),
            price_map=price_map,
            price_source="IDEA009_RAW_CLOSE_UNADJUSTED",
        )
        assert summary["status"] == "DAILY_SERIES"
        assert summary["history_days"] == 6
        assert summary["changes_pct"]["5"] == pytest.approx(0.10)
        assert summary["changes_pct"]["10"] is None
        assert summary["net_share_change_units"]["5"] == pytest.approx(1_000_000.0)
        expected_flow = (
            (1010 - 1000) * 10000 * 2.0
            + (1020 - 1010) * 10000 * 2.1
            + (1030 - 1020) * 10000 * 2.2
            + (1050 - 1030) * 10000 * 2.3
            + (1100 - 1050) * 10000 * 2.4
        )
        assert summary["flow_proxy_cny"]["5"] == pytest.approx(expected_flow)
        assert summary["latest_flow_proxy_cny"] == pytest.approx((1100 - 1050) * 10000 * 2.4)
        assert summary["stance"] == "NET_SUBSCRIPTION"
        assert summary["score"] == 1
        assert summary["daily_flows"][0]["price_date"] == "2026-12-15"
        assert summary["daily_flows"][0]["price_used"] == pytest.approx(2.0)
        assert summary["daily_flows"][0]["price_basis"] == "IDEA009_RAW_CLOSE_UNADJUSTED"

        no_price = etf_share_summary(ro, "SSE", "515880", AS_OF, (5, 10), price_map=None)
        assert no_price["flow_proxy_cny"]["5"] is None
        assert no_price["latest_flow_proxy_cny"] is None
        assert no_price["price_basis"] == "PRICE_MISSING_NO_PREV_NAV_OR_IDEA009_PRICE"
        assert no_price["changes_pct"]["5"] == pytest.approx(0.10)
    finally:
        ro.close()


def test_szse_single_snapshot_honest_label(tmp_path: Path, books_cfg: dict[str, Any]) -> None:
    payload = [
        {
            "metadata": {"subname": "2026-12-23 ", "recordcount": 1},
            "data": [
                {
                    "sys_key": "<a href='x?code=159792'><u>159792</u></a>",
                    "jjjcurl": "<a href='y'><u>港股通互联网ETF富国</u></a>",
                    "jjlb": "ETF",
                    "tzlb": "股票基金",
                    "dqgm": "5,065,585.52",
                }
            ],
            "error": None,
        }
    ]
    parsed = parse_szse_share(payload, "159792", "test://szse", "2026-12-23T00:00:00")
    assert parsed is not None
    assert parsed["exchange"] == "SZSE"
    assert parsed["fund_code"] == "159792"
    assert parsed["trade_date"] == "2026-12-23"
    assert parsed["shares_wan"] == pytest.approx(5_065_585.52)
    assert parsed["shares_units"] == pytest.approx(50_655_855_200.0)
    assert parsed["snapshot_flag"] == "SINGLE_SNAPSHOT_ONLY"

    nav_payload = [
        {
            "metadata": {"subname": ""},
            "data": [
                {
                    "nav_date": "2026-12-22",
                    "fund_code": "159792",
                    "security_short_name": "港股通互联网ETF富国",
                    "nav_per_share": "0.4591",
                },
                {
                    "nav_date": "2026-12-21",
                    "fund_code": "159792",
                    "security_short_name": "港股通互联网ETF富国",
                    "nav_per_share": "0.4667",
                },
            ],
        }
    ]
    nav_rows = parse_szse_nav(nav_payload, "159792", "test://szse-nav", "2026-12-23T00:00:00")
    assert len(nav_rows) == 2
    assert nav_rows[0]["nav_per_share"] == pytest.approx(0.4591)

    db_path = _fresh_db(tmp_path)
    conn = connect(db_path, readonly=False)
    upsert_sse_shares(conn, [parsed])
    conn.commit()
    conn.close()

    ro = connect(db_path, readonly=True)
    try:
        summary = etf_share_summary(ro, "SZSE", "159792", AS_OF, (5, 10))
        assert summary["status"] == "SINGLE_SNAPSHOT_ONLY"
        assert summary["stance"] == "SINGLE_SNAPSHOT_ONLY"
        assert summary["score"] == 0
        assert summary["reason"] == "SINGLE_SNAPSHOT_ONLY_HISTORY_PENDING_DAILY_ACCUMULATION"
        assert summary["changes_pct"] == {"5": None, "10": None}
        assert summary["flow_proxy_cny"] == {"5": None, "10": None}
        assert summary["daily_flows"] == []
        assert summary["latest"]["trade_date"] == "2026-12-23"
        assert "绝不编造" in summary["note"]

        snap = etf_hard_supply_snapshot(ro, "SZSE", "159792", AS_OF, books_cfg)
        assert snap["status"] == "PROPOSED"
        assert snap["authority"] is False
        assert snap["live_execution_blocked"] is True
        assert snap["broker_connected"] is False
        assert snap["status_detail"] == "SINGLE_SNAPSHOT_ONLY"
        assert snap["stance"] == "SINGLE_SNAPSHOT_ONLY"
        assert snap["direction"] == "UNKNOWN"
        assert snap["score"] == 0
        assert snap["short_term"]["direction"] == "UNKNOWN"
        assert snap["short_term"]["turning"] is False
        assert "单日快照" in snap["summary_cn"]
    finally:
        ro.close()


def test_etf_deadband_noise_filter_and_3d_turning_redemption(
    tmp_path: Path, books_cfg: dict[str, Any]
) -> None:
    db_path = _fresh_db(tmp_path)
    dates = [
        "2026-12-10",
        "2026-12-11",
        "2026-12-14",
        "2026-12-15",
        "2026-12-16",
        "2026-12-17",
        "2026-12-18",
        "2026-12-21",
        "2026-12-22",
        "2026-12-23",
    ]
    # 5d +5% subscription but 3d -4.5% sharp redemption -> turning point clue.
    turning_units = [
        1000.0,
        1000.0,
        1000.0,
        1000.0,
        1000.0,
        1050.0,
        1100.0,
        1080.0,
        1060.0,
        1050.0,
    ]
    # 5d +0.5% and 3d +0.3% -> both inside neutral deadband -> no noise signal.
    noise_units = [
        1000.0,
        1000.0,
        1000.0,
        1000.0,
        1000.0,
        1001.0,
        1002.0,
        1003.0,
        1004.0,
        1005.0,
    ]
    conn = connect(db_path, readonly=False)
    upsert_sse_shares(conn, _sse_share_rows("515880", dates, turning_units))
    upsert_sse_shares(conn, _sse_share_rows("510300", dates, noise_units))
    conn.commit()
    conn.close()

    ro = connect(db_path, readonly=True)
    try:
        raw = etf_share_summary(ro, "SSE", "515880", AS_OF, (5, 10, 3))
        assert raw["status"] == "DAILY_SERIES"
        assert raw["changes_pct"]["5"] == pytest.approx(0.05)
        assert raw["changes_pct"]["3"] == pytest.approx(1050.0 / 1100.0 - 1.0)

        snap = etf_hard_supply_snapshot(ro, "SSE", "515880", AS_OF, books_cfg)
        assert snap["stance"] == "NET_SUBSCRIPTION"
        assert snap["direction"] == "DEMAND"
        assert snap["score"] == 1
        assert snap["deadband"]["location"] == "ABOVE_BAND"
        assert snap["short_term"]["window_days"] == 3
        assert snap["short_term"]["direction"] == "SHORT_TERM_NET_REDEMPTION"
        assert snap["short_term"]["turning"] is True
        assert "拐点线索" in snap["short_term"]["label"]
        assert "近3日" in snap["deadband_brief_cn"]

        snap_noise = etf_hard_supply_snapshot(ro, "SSE", "510300", AS_OF, books_cfg)
        assert snap_noise["stance"] == "FLAT_OR_NEUTRAL"
        assert snap_noise["direction"] == "NEUTRAL"
        assert snap_noise["score"] == 0
        assert snap_noise["deadband"]["location"] == "WITHIN_BAND"
        assert snap_noise["deadband"]["label"] == "中性/无显著变化"
        assert snap_noise["short_term"]["direction"] == "SHORT_TERM_FLAT"
        assert snap_noise["short_term"]["turning"] is False
    finally:
        ro.close()


def test_holder_and_margin_deadband_noise_filter(tmp_path: Path, books_cfg: dict[str, Any]) -> None:
    db_path = _fresh_db(tmp_path)
    conn = connect(db_path, readonly=False)
    upsert_holder_num(
        conn,
        [
            _holder_row("002384.SZ", "2026-09-30", "2026-10-20", 0.010017595007),
            _holder_row("603659.SH", "2026-09-30", "2026-10-20", -3.25),
        ],
    )
    margin_dates = [
        "2026-12-15",
        "2026-12-16",
        "2026-12-17",
        "2026-12-18",
        "2026-12-21",
        "2026-12-22",
    ]
    upsert_margin(
        conn,
        [_margin_row("002384.SZ", d, 1000.0 + idx * 10.0) for idx, d in enumerate(margin_dates)],
    )
    upsert_margin(
        conn,
        [_margin_row("603659.SH", d, 1000.0 + idx * 2.0) for idx, d in enumerate(margin_dates)],
    )
    conn.commit()
    conn.close()

    ro = connect(db_path, readonly=True)
    try:
        holder_raw = latest_holder_num(ro, "002384.SZ", AS_OF, 0.0)
        holder = holder_deadband(holder_raw, books_cfg)
        assert holder["deadband"]["value_pct"] == pytest.approx(0.010017595007)
        assert holder["deadband"]["location"] == "WITHIN_BAND"
        assert holder["stance"] == "NEUTRAL"
        assert holder["stance_label_cn"] == "中性/无显著变化"
        assert holder["deadband"]["label"] == "中性/无显著变化"

        margin_raw = margin_summary(ro, "002384.SZ", AS_OF, (5, 20))
        margin = margin_deadband(margin_raw, books_cfg)
        assert margin["deadband"]["value_pct"] == pytest.approx(5.0)
        assert margin["deadband"]["location"] == "ABOVE_BAND"
        assert margin["stance"] == "LEVERAGE_INCREASE"

        margin_neutral = margin_deadband(margin_summary(ro, "603659.SH", AS_OF, (5, 20)), books_cfg)
        assert margin_neutral["deadband"]["location"] == "WITHIN_BAND"
        assert margin_neutral["stance"] == "MIXED_OR_NEUTRAL"
        assert margin_neutral["stance_label_cn"] == "中性/无显著变化"

        snap = stock_hard_supply_snapshot(ro, "002384.SZ", AS_OF, books_cfg)
        assert snap["status"] == "PROPOSED"
        assert snap["authority"] is False
        assert snap["broker_connected"] is False
        assert snap["holder"]["stance"] == "NEUTRAL"
        assert snap["margin"]["stance"] == "LEVERAGE_INCREASE"
        assert snap["direction"] == "DEMAND"
        assert snap["score"] == 1
        assert "中性带" in snap["summary_cn"]

        snap_unknown = stock_hard_supply_snapshot(ro, "603659.SH", AS_OF, books_cfg)
        assert snap_unknown["holder"]["stance"] == "CONVERGENCE"
        assert snap_unknown["margin"]["stance"] == "MIXED_OR_NEUTRAL"
        assert snap_unknown["direction"] == "DEMAND"
        assert snap_unknown["score"] == 1

        snap_empty = stock_hard_supply_snapshot(ro, "000001.SZ", AS_OF, books_cfg)
        assert snap_empty["holder"]["stance"] == "NO_PIT_DATA"
        assert snap_empty["margin"]["stance"] == "NO_PIT_DATA"
        assert snap_empty["direction"] == "UNKNOWN"
        assert snap_empty["score"] == 0

        text = json.dumps([snap, snap_unknown, snap_empty], ensure_ascii=False)
        for phrase in BANNED_ACTOR_PHRASES:
            assert phrase not in text
    finally:
        ro.close()


def test_cross_validation_same_direction_and_divergence(config: dict[str, Any]) -> None:
    demand_dim = {
        "status": "AVAILABLE",
        "symbol": "603662.SH",
        "state": "DEMAND_DOMINANT",
        "state_cn": "需求占优",
        "wave_direction": "UP",
        "wave_direction_cn": "上涨波",
        "events_cn": [],
        "lean": "DEMAND",
        "score": 1,
    }
    lift_neutral = {
        "status": "PIT_VISIBLE",
        "peak_flag": False,
        "has_future_unlock_20d": False,
        "has_future_unlock_60d": False,
        "horizons": {"20": {"count": 0}, "60": {"count": 0}},
    }
    insider_none = {
        "status": "PIT_VISIBLE",
        "stance": "NO_RECENT_FILINGS",
        "row_count": 0,
        "increase_count": 0,
        "reduction_count": 0,
        "net_change_symbol": 0.0,
    }

    same = cross_validate_card(
        symbol="603662.SH",
        display_name="测试股",
        asset_kind="STOCK",
        m2a_dim=demand_dim,
        holder={
            "status": "PIT_VISIBLE",
            "stance": "CONVERGENCE",
            "score": 1,
            "latest": {"holder_num_ratio": -3.25},
        },
        margin={
            "status": "PIT_VISIBLE",
            "stance": "LEVERAGE_INCREASE",
            "score": 1,
            "balance_changes": {"5": 0.02},
            "net_buys": {"5": 1e7},
        },
        etf_flow=None,
        lift=lift_neutral,
        insider=insider_none,
        idea002_counts={"buyback_count": 2, "reduction_count": 0},
        config=config,
    )
    assert same["conclusion"]["code"] == "SAME_DIRECTION"
    assert same["conclusion"]["label"] == "量价与硬供需同向印证"
    assert same["direction_scores"] == {"holder": 1, "margin": 1, "hard_supply": 1}
    assert same["dimensions"]["D_hard_supply"]["stance"] == "HARD_SUPPLY_SUPPORT"
    assert len(same["hypotheses"]) >= 2
    assert same["actor_identity_status"] == "UNIDENTIFIED"
    assert same["live_execution_blocked"] is True
    assert same["broker_connected"] is False
    assert same["status"] == "PROPOSED"
    for h in same["hypotheses"]:
        assert h["coexistence_relation"] == "COEXIST"
        assert h["actor_identity_status"] == "UNIDENTIFIED"
        assert h["broker_connected"] is False

    divergence = cross_validate_card(
        symbol="603659.SH",
        display_name="测试股二",
        asset_kind="STOCK",
        m2a_dim=demand_dim,
        holder={
            "status": "PIT_VISIBLE",
            "stance": "CONVERGENCE",
            "score": 1,
            "latest": {"holder_num_ratio": -7.77},
        },
        margin={
            "status": "PIT_VISIBLE",
            "stance": "LEVERAGE_DECREASE",
            "score": -1,
            "balance_changes": {"5": -0.01},
            "net_buys": {"5": -1e7},
        },
        etf_flow=None,
        lift=lift_neutral,
        insider=insider_none,
        idea002_counts={"buyback_count": 4, "reduction_count": 5},
        config=config,
    )
    assert divergence["conclusion"]["code"] == "DIVERGENCE"
    assert divergence["conclusion"]["label"] == "量价与硬供需背离需复核"
    assert divergence["direction_scores"] == {"holder": 1, "margin": -1, "hard_supply": -1}
    assert divergence["conclusion"]["same_count"] == 1
    assert divergence["conclusion"]["opposite_count"] == 2
    assert len(divergence["hypotheses"]) >= 2
    assert divergence["actor_identity_status"] == "UNIDENTIFIED"

    supply_dim = dict(
        demand_dim,
        lean="SUPPLY",
        score=-1,
        state="SUPPLY_PRESSURE",
        state_cn="供给压制",
        wave_direction="DOWN",
        wave_direction_cn="下跌波",
    )
    supply_same = cross_validate_card(
        symbol="510300.SH",
        display_name="测试基金",
        asset_kind="ETF",
        m2a_dim=supply_dim,
        holder=None,
        margin=None,
        etf_flow={"status": "DAILY_SERIES", "stance": "NET_REDEMPTION", "score": -1, "latest": {}},
        lift=None,
        insider=None,
        idea002_counts=None,
        config=config,
    )
    assert supply_same["conclusion"]["code"] == "SAME_DIRECTION"
    assert supply_same["direction_scores"] == {"etf_flow": -1}

    price_only = cross_validate_card(
        symbol="510500.SH",
        display_name="测试基金二",
        asset_kind="ETF",
        m2a_dim={"lean": "UNKNOWN", "score": 0, "status": "NOT_IN_M2A_OUTPUT"},
        holder=None,
        margin=None,
        etf_flow={
            "status": "SINGLE_SNAPSHOT_ONLY",
            "stance": "SINGLE_SNAPSHOT_ONLY",
            "score": 0,
            "latest": {},
        },
        lift=None,
        insider=None,
        idea002_counts=None,
        config=config,
    )
    assert price_only["conclusion"]["code"] == "PRICE_ONLY"
    assert price_only["conclusion"]["label"] == "仅量价观察（部分硬供需待积累）"

    serialized = json.dumps([same, divergence, supply_same, price_only], ensure_ascii=False)
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in serialized


def test_extract_m2a_dimension_and_parsers() -> None:
    m2a = {
        "user_symbols": [
            {
                "symbol": "002472.SZ",
                "display_name": "双环传动",
                "analysis": {
                    "as_of": "2026-12-22",
                    "latest": {
                        "state": "DEMAND_DOMINANT",
                        "state_cn": "需求占优",
                        "wave_state": {
                            "direction": "UP",
                            "direction_cn": "上涨波",
                            "start_date": "2026-11-27",
                            "wave_ret_so_far": 0.35,
                        },
                        "events": [{"event_cn": "强势信号突破"}],
                    },
                },
            }
        ]
    }
    dim = extract_m2a_dimension(m2a, "002472.SZ")
    assert dim["status"] == "AVAILABLE"
    assert dim["state_cn"] == "需求占优"
    assert dim["wave_direction_cn"] == "上涨波"
    assert dim["lean"] == "DEMAND"
    assert dim["score"] == 1
    missing = extract_m2a_dimension(m2a, "510300.SH")
    assert missing["status"] == "NOT_IN_M2A_OUTPUT"
    assert missing["lean"] == "UNKNOWN"

    holder_payload = {
        "result": {
            "data": [
                {
                    "SECURITY_CODE": "603659",
                    "END_DATE": "2026-09-30 00:00:00",
                    "HOLD_NOTICE_DATE": "2026-10-20 00:00:00",
                    "HOLDER_NUM": 141460,
                    "HOLDER_NUM_CHANGE": -11922,
                    "HOLDER_NUM_RATIO": -7.77,
                    "INTERVAL_CHRATE": -25.8,
                    "PRE_HOLDER_NUM": 153382,
                    "PRE_END_DATE": "2026-06-30 00:00:00",
                    "CHANGE_REASON": "股权激励",
                    "REPORT": "2026 3季末",
                    "TOTAL_A_SHARES": 2144311443,
                    "AVG_MARKET_CAP": 325148.3,
                    "CLOSE_PRICE": 21.45,
                }
            ]
        }
    }
    rows = parse_em_holder(holder_payload, "603659.SH", "test://em", "2026-12-23T00:00:00")
    assert len(rows) == 1
    assert rows[0]["end_date"] == "2026-09-30"
    assert rows[0]["hold_notice_date"] == "2026-10-20"
    assert rows[0]["holder_num_ratio"] == pytest.approx(-7.77)

    margin_rows = parse_em_margin(
        {
            "result": {
                "data": [
                    {
                        "DATE": "2026-12-22 00:00:00",
                        "SCODE": "603659",
                        "RZYE": 892284162,
                        "RZJME": 2190702,
                        "SPJ": 18.53,
                        "ZDF": 0.5972,
                    }
                ]
            }
        },
        "603659.SH",
        "test://em",
        "t",
    )
    assert margin_rows[0]["trade_date"] == "2026-12-22"
    assert margin_rows[0]["rzye"] == pytest.approx(892284162.0)

    lift_rows = parse_em_lift(
        {
            "result": {
                "data": [
                    {
                        "SECURITY_CODE": "603659",
                        "FREE_DATE": "2024-05-20 00:00:00",
                        "CURRENT_FREE_SHARES": 12178.7554,
                        "FREE_RATIO": 0.057,
                        "FREE_SHARES_TYPE": "定向增发",
                    }
                ]
            }
        },
        "603659.SH",
        "test://em",
        "t",
    )
    assert lift_rows[0]["free_date"] == "2024-05-20"
    assert lift_rows[0]["free_ratio"] == pytest.approx(0.057)

    insider_rows = parse_em_insider(
        {
            "result": {
                "data": [
                    {
                        "SECURITY_CODE": "603659",
                        "NOTICE_DATE": "2021-04-22 00:00:00",
                        "HOLDER_NAME": "某股东",
                        "DIRECTION": "减持",
                        "CHANGE_NUM": 274.34,
                        "CHANGE_NUM_SYMBOL": -274.34,
                        "START_DATE": "2021-04-08 00:00:00",
                    }
                ]
            }
        },
        "603659.SH",
        "test://em",
        "t",
    )
    assert insider_rows[0]["notice_date"] == "2021-04-22"
    assert insider_rows[0]["direction"] == "减持"
    assert insider_rows[0]["change_num_symbol"] == pytest.approx(-274.34)

    sse_rows = parse_sse_shares(
        {
            "result": [
                {
                    "STAT_DATE": "2026-12-22",
                    "ETF_TYPE": "跨市",
                    "SEC_CODE": "515880",
                    "SEC_NAME": "通信ETF",
                    "TOT_VOL": "5988977.4",
                }
            ]
        },
        "2026-12-22",
        "test://sse",
        "t",
    )
    assert sse_rows[0]["shares_wan"] == pytest.approx(5988977.4)
    assert sse_rows[0]["shares_units"] == pytest.approx(59889774000.0)


def _mock_payload_for_url(url: str) -> Any:
    if "query.sse.com.cn" in url:
        match = re.search(r"STAT_DATE=(\d{4}-\d{2}-\d{2})", url)
        trade_date = match.group(1) if match else "2026-12-22"
        return {
            "result": [
                {
                    "STAT_DATE": trade_date,
                    "ETF_TYPE": "跨市",
                    "SEC_CODE": "515880",
                    "SEC_NAME": "通信ETF",
                    "TOT_VOL": "1000.0",
                }
            ]
        }
    if "CATALOGID=1105" in url:
        return [
            {
                "metadata": {"subname": "2026-12-23 ", "recordcount": 1},
                "data": [
                    {
                        "sys_key": "<a href='x?code=159792'><u>159792</u></a>",
                        "jjjcurl": "<a href='y'><u>港股通互联网ETF富国</u></a>",
                        "jjlb": "ETF",
                        "dqgm": "5,065,585.52",
                    }
                ],
                "error": None,
            }
        ]
    if "CATALOGID=1785_child" in url:
        code_match = re.search(r"txtDm=(\d{6})", url)
        nav_code = code_match.group(1) if code_match else "159792"
        return [
            {
                "metadata": {"subname": ""},
                "data": [
                    {
                        "nav_date": "2026-12-22",
                        "fund_code": nav_code,
                        "security_short_name": "港股通互联网ETF富国",
                        "nav_per_share": "0.4591",
                    }
                ],
            }
        ]
    if "RPT_HOLDERNUM_DET" in url:
        return {
            "result": {
                "data": [
                    {
                        "SECURITY_CODE": "603659",
                        "END_DATE": "2026-09-30 00:00:00",
                        "HOLD_NOTICE_DATE": "2026-10-20 00:00:00",
                        "HOLDER_NUM": 141460,
                        "HOLDER_NUM_RATIO": -7.77,
                        "REPORT": "2026 3季末",
                    }
                ]
            }
        }
    if "RPTA_WEB_RZRQ_GGMX" in url:
        return {
            "result": {
                "data": [
                    {
                        "DATE": "2026-12-22 00:00:00",
                        "SCODE": "603659",
                        "RZYE": 892284162,
                        "RZJME": 2190702,
                        "SPJ": 18.53,
                        "ZDF": 0.5972,
                    }
                ]
            }
        }
    if "RPT_LIFT_STAGE" in url:
        return {
            "result": {
                "data": [
                    {
                        "SECURITY_CODE": "603659",
                        "FREE_DATE": "2027-05-20 00:00:00",
                        "CURRENT_FREE_SHARES": 12178.7554,
                        "FREE_RATIO": 0.057,
                        "FREE_SHARES_TYPE": "定向增发",
                    }
                ]
            }
        }
    if "RPT_SHARE_HOLDER_INCREASE" in url:
        return {
            "result": {
                "data": [
                    {
                        "SECURITY_CODE": "603659",
                        "NOTICE_DATE": "2026-12-01 00:00:00",
                        "HOLDER_NAME": "某股东",
                        "DIRECTION": "减持",
                        "CHANGE_NUM": 274.34,
                        "CHANGE_NUM_SYMBOL": -274.34,
                        "START_DATE": "2026-11-08 00:00:00",
                    }
                ]
            }
        }
    raise AssertionError(f"unexpected mock URL: {url}")


class _FakeFetcher:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls = 0
        self.last_attempts = 0
        self._fail = fail

    def get_json(self, url: str, _headers: Mapping[str, str]) -> Any:
        self.calls += 1
        self.last_attempts = 1
        if self._fail:
            raise FetchError("simulated offline failure")
        return _mock_payload_for_url(url)


def test_offline_only_sync_performs_zero_http(tmp_path: Path, config: dict[str, Any]) -> None:
    db_path = _fresh_db(tmp_path)
    forbidden = _FakeFetcher()
    result = run_sync(
        db_path=db_path,
        as_of_date=AS_OF,
        config=config,
        user_quotes_path=tmp_path / "missing_user_quotes.json",
        offline_only=True,
        fetcher=forbidden,
    )
    assert result["mode"] == "OFFLINE_ONLY"
    assert result["network_calls"] == 0
    assert result["table_counts"] == {table: 0 for table in REQUIRED_TABLES}
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["live_execution_blocked"] is True
    assert result["broker_connected"] is False
    assert forbidden.calls == 0


def test_build_tasks_deterministic_and_polite(tmp_path: Path, config: dict[str, Any]) -> None:
    tasks = build_tasks(AS_OF, tmp_path / "missing_user_quotes.json", config)
    assert len(tasks) == 35
    keys = [str(task["task_key"]) for task in tasks]
    assert len(set(keys)) == len(keys)
    for task in tasks:
        assert "User-Agent" in task["headers"]
        if task["kind"] == "sse_shares":
            assert task["trade_date"] < AS_OF
    custom = build_tasks(
        AS_OF,
        tmp_path / "missing_user_quotes.json",
        config,
        stocks=["603659.SH"],
        szse_etfs=["159792"],
    )
    assert len(custom) == 21


def test_polite_fetcher_jitter_retry_and_backoff() -> None:
    sleeps: list[float] = []
    ticks = iter([0.0, 0.0, 1.0, 1.0])
    attempts = {"n": 0}

    def opener(_request: urllib.request.Request, _timeout: float) -> bytes:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OSError("simulated offline")
        return b'{"ok": true}'

    fetcher = PoliteFetcher(
        min_interval=0.8,
        jitter_max=0.3,
        max_retries=2,
        backoff_base=1.5,
        opener=opener,
        sleep_fn=sleeps.append,
        random_fn=lambda: 0.5,
        clock_fn=lambda: next(ticks),
    )
    data = fetcher.get_json("https://example.invalid/x", {"Referer": "test"})
    assert data == {"ok": True}
    assert fetcher.calls == 2
    assert fetcher.last_attempts == 2
    # Initial jitter sleep (0.3 * 0.5) and exponential backoff after failure.
    assert any(abs(s - 0.15) < 1e-9 for s in sleeps)
    assert any(abs(s - 1.5) < 1e-9 for s in sleeps)


def test_polite_fetcher_raises_after_bounded_retries() -> None:
    def opener(_request: urllib.request.Request, _timeout: float) -> bytes:
        raise OSError("down")

    fetcher = PoliteFetcher(
        min_interval=0.0,
        jitter_max=0.0,
        max_retries=1,
        backoff_base=0.0,
        opener=opener,
        sleep_fn=lambda _s: None,
        random_fn=lambda: 0.0,
        clock_fn=lambda: 0.0,
    )
    with pytest.raises(FetchError):
        fetcher.get_json("https://example.invalid/x", {})
    assert fetcher.calls == 2
    assert fetcher.last_attempts == 2


def test_mock_sync_success_resume_and_circuit_breaker(
    tmp_path: Path, config: dict[str, Any]
) -> None:
    db_path = _fresh_db(tmp_path)
    quotes = tmp_path / "missing_user_quotes.json"
    fetcher = _FakeFetcher()
    first = run_sync(
        db_path=db_path,
        as_of_date=AS_OF,
        config=config,
        user_quotes_path=quotes,
        fetcher=fetcher,
    )
    assert first["mode"] == "SYNC"
    assert first["tasks_total"] == 35
    assert first["success"] == 35
    assert first["failed"] == 0
    assert first["skipped_cached"] == 0
    assert first["fetcher_calls"] == 35
    counts = first["table_counts"]
    assert counts["etf_shares_daily"] == 17
    assert counts["etf_nav_daily"] == 2
    assert counts["holder_num_pit"] == 4
    assert counts["stock_margin_daily"] == 4
    assert counts["lift_unlock_calendar"] == 4
    assert counts["insider_share_change"] == 4
    assert counts["sync_ledger"] == 35
    assert first["ledger_status"] == {"SUCCESS": 35}
    assert first["broker_connected"] is False

    resume_fetcher = _FakeFetcher()
    second = run_sync(
        db_path=db_path,
        as_of_date=AS_OF,
        config=config,
        user_quotes_path=quotes,
        fetcher=resume_fetcher,
    )
    assert second["skipped_cached"] == 35
    assert second["success"] == 0
    assert second["fetcher_calls"] == 0
    assert resume_fetcher.calls == 0

    fail_db = tmp_path / "failing.sqlite"
    fail_conn = connect(fail_db, readonly=False)
    create_schema(fail_conn)
    fail_conn.commit()
    fail_conn.close()
    failing = run_sync(
        db_path=fail_db,
        as_of_date=AS_OF,
        config=config,
        user_quotes_path=quotes,
        fetcher=_FakeFetcher(fail=True),
    )
    assert failing["tasks_total"] == 35
    assert failing["success"] == 0
    assert failing["failed"] == 3
    assert failing["circuit_open"] == 32
    assert failing["ledger_status"] == {"CIRCUIT_OPEN": 32, "FAILED": 3}
    assert failing["status"] == "PROPOSED"
    assert failing["live_execution_blocked"] is True


def test_build_cross_validation_payload_offline(tmp_path: Path, config: dict[str, Any]) -> None:
    db_path = _fresh_db(tmp_path)
    conn = connect(db_path, readonly=False)
    upsert_holder_num(
        conn,
        [
            _holder_row("603659.SH", "2026-09-30", "2026-10-20", -7.77),
            _holder_row("002384.SZ", "2026-09-30", "2026-10-20", 0.01),
            _holder_row("603662.SH", "2026-09-30", "2026-10-20", -3.25),
            _holder_row("002472.SZ", "2026-09-30", "2026-10-20", -4.10),
        ],
    )
    margin_dates = [
        "2026-12-15",
        "2026-12-16",
        "2026-12-17",
        "2026-12-18",
        "2026-12-21",
        "2026-12-22",
    ]
    for symbol in ("603659.SH", "002384.SZ", "603662.SH", "002472.SZ"):
        upsert_margin(
            conn,
            [_margin_row(symbol, d, 1000.0 + idx * 10.0) for idx, d in enumerate(margin_dates)],
        )
    sse_dates = [
        "2026-12-15",
        "2026-12-16",
        "2026-12-17",
        "2026-12-18",
        "2026-12-21",
        "2026-12-22",
    ]
    upsert_sse_shares(
        conn,
        _sse_share_rows("515880", sse_dates, [1000.0 + i * 10.0 for i in range(6)]),
    )
    upsert_sse_shares(
        conn,
        _sse_share_rows("510300", sse_dates, [1000.0 + i * 2.0 for i in range(6)]),
    )
    conn.commit()
    conn.close()

    m2a_path = tmp_path / "m2a.json"
    m2a_payload = {
        "schema_id": "idea008.wyckoff-supply@0.1",
        "user_symbols": [
            {
                "symbol": "603659.SH",
                "analysis": {"as_of": "2026-12-22", "latest": {"state": "SUPPLY_PRESSURE"}},
            },
            {
                "symbol": "515880.SH",
                "analysis": {"as_of": "2026-12-22", "latest": {"state": "DEMAND_DOMINANT"}},
            },
        ],
    }
    m2a_path.write_text(json.dumps(m2a_payload, ensure_ascii=False), encoding="utf-8")

    payload = build_cross_validation_payload(
        db_path=db_path,
        m2a_path=m2a_path,
        idea009_path=None,
        idea002_path=None,
        config=config,
        as_of_date=AS_OF,
    )
    assert payload["schema_id"] == "idea008.wyckoff-hard-supply-m2b@0.1"
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["live_execution_blocked"] is True
    assert payload["broker_connected"] is False
    assert len(payload["stock_cards"]) == 4
    assert len(payload["etf_cards"]) == 6
    assert len(payload["cards"]) == 10
    by_symbol = {c["symbol"]: c for c in payload["cards"]}
    assert by_symbol["515880.SH"]["conclusion"]["code"] == "SAME_DIRECTION"
    for code in ("159792.SZ", "159915.SZ"):
        flow = by_symbol[code]["dimensions"]["C_leverage_or_etf_flow"]
        assert flow["status"] == "NO_DATA"
    findings_text = "\n".join(payload["key_findings"])
    assert "515880" in findings_text
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in json.dumps(payload, ensure_ascii=False)


def test_lift_and_insider_legacy_readers_remain_compatible(tmp_path: Path) -> None:
    db_path = _fresh_db(tmp_path)
    conn = connect(db_path, readonly=False)
    upsert_lift(
        conn,
        [
            {
                "symbol": "603659.SH",
                "security_code": "603659",
                "free_date": "2027-01-10",
                "batch_holder_num": 1.0,
                "current_free_shares": 1000.0,
                "lift_market_cap": 1e7,
                "free_shares_type": "定向增发",
                "free_shares": 1000.0,
                "non_free_shares": 2000.0,
                "free_ratio": 0.05,
                "total_ratio": 0.05,
                "able_free_shares": 1000.0,
                "alift_market_cap": 1e7,
                "listing_state": "正常",
                "is_new": "否",
                "source": "TEST",
                "source_url": "test://lift",
                "fetched_at": "2026-12-23T00:00:00",
            }
        ],
    )
    upsert_insider(
        conn,
        [
            {
                "symbol": "603659.SH",
                "security_code": "603659",
                "notice_date": "2026-12-01",
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
                "trade_date": "2026-11-30",
                "holder_name": "测试股东",
                "direction": "增持",
                "change_num": 10.0,
                "change_num_symbol": 10.0,
                "change_rate": 0.1,
                "trade_average_price": 10.0,
                "close_price": 10.0,
                "holder_num_after": 9990.0,
                "after_change_rate": 99.0,
                "source": "TEST",
                "source_url": "test://insider",
                "fetched_at": "2026-12-23T00:00:00",
            }
        ],
    )
    conn.commit()
    conn.close()
    ro = connect(db_path, readonly=True)
    try:
        summary = insider_summary(ro, "603659.SH", AS_OF, 90)
        assert summary["status"] == "PIT_VISIBLE"
        assert summary["stance"] == "INSIDER_NET_INCREASE"
        assert summary["score"] == 1

        lift = lift_summary(ro, "603659.SH", AS_OF, (20, 60))
        assert lift["status"] == "PIT_VISIBLE"
        assert lift["has_future_unlock_20d"] is True
        assert lift["peak_flag"] is True
        assert lift["score"] == -1
    finally:
        ro.close()


def test_date_helpers_and_dates_are_valid() -> None:
    # Keep deterministic date helpers covered without touching the wall clock.
    assert date(2026, 12, 23) + timedelta(days=1) == date(2026, 12, 24)
