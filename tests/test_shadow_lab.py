"""Offline unit tests for the shadow lab engine (no network, no real broker)."""

from __future__ import annotations

import json
import struct
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.shadow_lab import (
    STRAT_HYBRID_RIGHT_SIDE,
    STRAT_MAINLINE_ETF,
    build_etf_universe,
    classify_etf_category,
    create_initial_strategy_state,
    create_order,
    evaluate_candidates,
    evaluate_position_exits,
    load_shadow_lab_rules,
    mark_to_market,
    match_etfs_for_theme,
    parse_tdx_tnf_names,
    read_day_bars_pit,
    replay_shadow_lab_from_tdx,
    run_shadow_lab_day,
    settle_pending_orders_for_date,
)

_DAY_STRUCT = struct.Struct("<IIIIIfII")


def _write_day(
    path: Path,
    bars: list[dict[str, Any]],
    *,
    divisor: int,
) -> None:
    payload = bytearray()
    for bar in bars:
        day_int = int(str(bar["date"]).replace("-", ""))
        payload += _DAY_STRUCT.pack(
            day_int,
            int(round(float(bar["open"]) * divisor)),
            int(round(float(bar["high"]) * divisor)),
            int(round(float(bar["low"]) * divisor)),
            int(round(float(bar["close"]) * divisor)),
            float(bar.get("amount", 200_000_000.0)),
            int(round(float(bar.get("volume", 1_000_000.0)))),
            0,
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(payload))


def _write_tnf(path: Path, entries: list[tuple[str, str]]) -> None:
    payload = bytearray(b"\x00" * 50)
    for code, name in entries:
        record = bytearray(360)
        record[0:6] = code.encode("ascii")
        raw_name = name.encode("gbk")[:24]
        record[31 : 31 + len(raw_name)] = raw_name
        payload += record
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(payload))


def _weekdays(count: int, start: str = "2026-01-05") -> list[str]:
    current = date.fromisoformat(start)
    result: list[str] = []
    while len(result) < count:
        if current.weekday() < 5:
            result.append(current.isoformat())
        current += timedelta(days=1)
    return result


def _trend_bars(
    dates: list[str],
    *,
    start_price: float = 10.0,
    daily_pct: float = 0.3,
    amount: float = 200_000_000.0,
    volume: float = 1_000_000.0,
    precision: int = 3,
    override_pct: dict[int, float] | None = None,
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    close = start_price
    prev_close = start_price
    for index, day in enumerate(dates):
        pct = daily_pct
        if override_pct and index in override_pct:
            pct = override_pct[index]
        open_price = prev_close
        close = round(prev_close * (1.0 + pct / 100.0), precision)
        high = round(max(open_price, close) * 1.005, precision)
        low = round(min(open_price, close) * 0.995, precision)
        bars.append(
            {
                "date": day,
                "open": round(open_price, precision),
                "high": high,
                "low": low,
                "close": close,
                "amount": amount,
                "volume": volume,
            }
        )
        prev_close = close
    return bars


def _make_context(**overrides: Any) -> dict[str, Any]:
    context: dict[str, Any] = {
        "sentiment": "MAIN_UP",
        "tradability": "NORMAL",
        "red_lights": 0,
        "macro_cap": 1.0,
    }
    context.update(overrides)
    return context


def _make_etf_item(**overrides: Any) -> dict[str, Any]:
    close = 4.0
    ma20 = 3.85
    item: dict[str, Any] = {
        "code": "510300.SH",
        "name": "沪深300ETF华泰",
        "instrument_type": "ETF",
        "category": "BROAD_INDEX",
        "category_cn": "宽基",
        "theme_tags": ["沪深300"],
        "settlement_rule": "T+1",
        "trade_date": "2026-03-02",
        "close": close,
        "pct_1d": 1.0,
        "ret_5d": 2.0,
        "ret_20d": 4.0,
        "ma5": 3.95,
        "ma20": ma20,
        "ma60": 3.7,
        "above_ma20": True,
        "dist_ma20_pct": round((close / ma20 - 1.0) * 100.0, 4),
        "avg20_amount": 500_000_000.0,
        "avg20_amount_yi": 5.0,
        "vol_ratio_5_20": 1.2,
        "recent_10d_low": 3.8,
        "trend_score": 75.0,
    }
    item.update(overrides)
    return item


def _make_stock_candidate(**overrides: Any) -> dict[str, Any]:
    close = 20.0
    ma20 = 18.5
    candidate: dict[str, Any] = {
        "code": "600000.SH",
        "name": "浦发银行",
        "instrument_type": "STOCK",
        "close": close,
        "pct_1d": 2.0,
        "ret_5d": 4.0,
        "ret_20d": 18.0,
        "avg20_amount": 300_000_000.0,
        "ma5": 19.7,
        "ma10": 19.2,
        "ma20": ma20,
        "ma60": 17.5,
        "above_ma20": True,
        "dist_ma20_pct": round((close / ma20 - 1.0) * 100.0, 4),
        "recent_10d_low": 19.25,
        "vol_ratio_5_20": 1.3,
        "cohort_role": "LEADER",
        "mainline": "人工智能",
        "is_st": False,
        "limit_up_locked": False,
        "breakout": False,
        "pullback_healthy": False,
        "macd_bullish": True,
        "chan_bullish": False,
    }
    candidate.update(overrides)
    return candidate


def _inject_position(state: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    position: dict[str, Any] = {
        "code": "510300.SH",
        "name": "沪深300ETF华泰",
        "instrument_type": "ETF",
        "category": "BROAD_INDEX",
        "mainline": "",
        "entry_date": "2026-03-02",
        "entry_price": 4.0,
        "entry_fee": 5.0,
        "quantity": 1000,
        "stop_price": 3.72,
        "peak_price": 4.0,
        "last_price": 4.0,
        "market_value": 4000.0,
        "unrealized_pnl": 0.0,
        "unrealized_pnl_pct": 0.0,
        "order_id": "ORD-TEST",
    }
    position.update(overrides)
    state["positions"][position["code"]] = position
    state["cash"] = round(state["cash"] - position["entry_price"] * position["quantity"], 2)
    return position


# ---------------------------------------------------------------------------
# Config / governance
# ---------------------------------------------------------------------------


def test_config_governance_redlines_and_risk_defaults() -> None:
    cfg = load_shadow_lab_rules()
    assert cfg["schema"] == "ts.shadow_lab_rules@1.0"
    assert cfg["status"] == "PROPOSED"
    assert cfg["authority"] is False
    assert cfg["investment_value"] == "UNKNOWN"
    assert cfg["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert cfg["mode"] == "SHADOW_AUTONOMOUS_SIM"
    assert cfg["broker_connected"] is False
    assert cfg["real_money"] is False
    assert cfg["live_execution_blocked"] is True
    risk = cfg["risk"]
    assert risk["initial_cash"] == 1_000_000.0
    assert risk["max_single_stock_weight"] == 0.15
    assert risk["max_single_etf_weight"] == 0.25
    assert risk["max_positions"] == 5
    assert risk["min_etf_avg20_amount"] == 50_000_000.0
    assert risk["min_stock_avg20_amount"] == 100_000_000.0
    assert risk["slippage_bps"] == 10.0
    assert risk["commission_rate"] == 0.00025
    assert risk["min_commission_yuan"] == 5.0
    assert risk["stamp_duty_sell_stock"] == 0.0005
    assert risk["buy_limit_buffer_pct"] == 0.03
    for concept in (
        "人工智能",
        "算力",
        "光模块",
        "半导体",
        "芯片",
        "机器人",
        "减速器",
        "军工",
        "医药",
        "创新药",
        "化工",
        "银行",
        "红利",
        "黄金",
        "港股",
        "纳指",
        "跨境支付",
        "新能源",
        "光伏",
        "锂电",
        "券商",
        "消费",
        "电力",
        "有色",
    ):
        assert concept in cfg["concept_to_etf_keywords"]
        assert cfg["concept_to_etf_keywords"][concept]


def test_config_rejects_tampered_governance() -> None:
    cfg = load_shadow_lab_rules()
    cfg["authority"] = True
    with pytest.raises(ValueError):
        load_shadow_lab_rules(cfg)


# ---------------------------------------------------------------------------
# ETF universe / names / PIT reader
# ---------------------------------------------------------------------------


def test_parse_tdx_tnf_names_synthetic_and_missing(tmp_path: Path) -> None:
    hq = tmp_path / "hq_cache"
    _write_tnf(
        hq / "shs.tnf",
        [("510300", "沪深300ETF华泰柏瑞"), ("513050", "中概互联网ETF")],
    )
    _write_tnf(hq / "szs.tnf", [("159915", "创业板ETF易方达")])
    names = parse_tdx_tnf_names(hq)
    assert names["510300.SH"] == "沪深300ETF华泰柏瑞"
    assert names["513050.SH"] == "中概互联网ETF"
    assert names["159915.SZ"] == "创业板ETF易方达"
    assert parse_tdx_tnf_names(tmp_path / "missing") == {}


@pytest.mark.parametrize(
    ("name", "expected_category", "expected_settlement"),
    [
        ("沪深300ETF华泰柏瑞", "BROAD_INDEX", "T+1"),
        ("银行ETF南方", "INDUSTRY", "T+1"),
        ("芯片ETF华夏", "THEME", "T+1"),
        ("恒生科技ETF", "CROSS_BORDER", "T+0_MARKET_SIM_T+1_CONSERVATIVE"),
        ("黄金ETF华安", "COMMODITY", "T+0_MARKET_SIM_T+1_CONSERVATIVE"),
    ],
)
def test_classify_etf_category_five_types(
    name: str, expected_category: str, expected_settlement: str
) -> None:
    result = classify_etf_category("510000.SH", name)
    assert result["category"] == expected_category
    assert result["settlement_rule"] == expected_settlement
    assert isinstance(result["theme_tags"], list)
    assert result["category_cn"]


def test_classify_etf_category_cross_border_priority_and_fallback() -> None:
    result = classify_etf_category("513180.SH", "恒生科技ETF")
    assert result["category"] == "CROSS_BORDER"
    assert "恒生" in result["theme_tags"]
    fallback = classify_etf_category("511580.SH", "未知标的ETF")
    assert fallback["category"] == "BROAD_INDEX"
    assert fallback["settlement_rule"] == "T+1"


def test_read_day_bars_pit_etf_vs_stock_divisor(tmp_path: Path) -> None:
    dates = _weekdays(4)
    bars = _trend_bars(dates, start_price=10.0, daily_pct=1.0)
    etf_path = tmp_path / "sh510300.day"
    stock_path = tmp_path / "sh600000.day"
    _write_day(etf_path, bars, divisor=1000)
    _write_day(stock_path, bars, divisor=100)
    etf_bars = read_day_bars_pit(etf_path, divisor=1000)
    stock_bars = read_day_bars_pit(stock_path, divisor=100)
    assert len(etf_bars) == 4
    assert etf_bars[-1]["close"] == pytest.approx(bars[-1]["close"], abs=0.001)
    assert stock_bars[-1]["close"] == pytest.approx(bars[-1]["close"], abs=0.01)
    assert etf_bars[-1]["close"] == pytest.approx(10.0 * 1.01**4, abs=0.002)
    assert etf_bars[0]["trade_date"] == dates[0]


def test_read_day_bars_pit_future_cutoff_and_limit(tmp_path: Path) -> None:
    dates = _weekdays(10)
    bars = _trend_bars(dates, start_price=10.0, daily_pct=0.5)
    path = tmp_path / "sh510300.day"
    _write_day(path, bars, divisor=1000)
    cutoff = read_day_bars_pit(path, divisor=1000, as_of_date=dates[4])
    assert len(cutoff) == 5
    assert cutoff[-1]["trade_date"] == dates[4]
    limited = read_day_bars_pit(path, divisor=1000, limit=3)
    assert [bar["trade_date"] for bar in limited] == dates[-3:]
    assert read_day_bars_pit(tmp_path / "missing.day", divisor=1000) == []


def test_read_day_bars_pit_skips_suspension_zero_records(tmp_path: Path) -> None:
    dates = _weekdays(3)
    bars = _trend_bars(dates, start_price=10.0, daily_pct=0.5)
    bars[1] = {"date": dates[1], "open": 0, "high": 0, "low": 0, "close": 0}
    path = tmp_path / "sh510300.day"
    _write_day(path, bars, divisor=1000)
    loaded = read_day_bars_pit(path, divisor=1000)
    assert [bar["trade_date"] for bar in loaded] == [dates[0], dates[2]]


def test_build_etf_universe_filters_and_fields(tmp_path: Path) -> None:
    dates = _weekdays(30)
    tdx = tmp_path
    _write_tnf(
        tdx / "T0002" / "hq_cache" / "shs.tnf",
        [("510300", "沪深300ETF"), ("518880", "黄金ETF"), ("512930", "AI人工智能ETF")],
    )
    _write_day(tdx / "vipdoc/sh/lday/sh510300.day", _trend_bars(dates), divisor=1000)
    _write_day(tdx / "vipdoc/sh/lday/sh518880.day", _trend_bars(dates), divisor=1000)
    _write_day(
        tdx / "vipdoc/sh/lday/sh512930.day",
        _trend_bars(dates, amount=10_000_000.0),
        divisor=1000,
    )
    # Stale ETF: last bar 40 days before the as_of trading date.
    stale_dates = _weekdays(25, start="2025-11-03")
    _write_day(tdx / "vipdoc/sh/lday/sh515000.day", _trend_bars(stale_dates), divisor=1000)
    universe = build_etf_universe(tdx, as_of_date=dates[-1])
    assert universe["governance"]["authority"] is False
    assert universe["governance"]["live_execution_blocked"] is True
    assert universe["as_of_date"] == dates[-1]
    assert universe["total_scanned"] == 4
    assert universe["liquid_count"] == 2
    codes = {item["code"] for item in universe["items"]}
    assert codes == {"510300.SH", "518880.SH"}
    item = next(entry for entry in universe["items"] if entry["code"] == "510300.SH")
    for key in (
        "trade_date",
        "close",
        "pct_1d",
        "ret_5d",
        "ret_20d",
        "ma5",
        "ma20",
        "ma60",
        "above_ma20",
        "dist_ma20_pct",
        "avg20_amount",
        "vol_ratio_5_20",
        "recent_10d_low",
        "trend_score",
    ):
        assert key in item
    assert item["trade_date"] == dates[-1]
    assert item["above_ma20"] is True
    assert item["settlement_rule"] == "T+1"
    assert universe["category_counts"]["COMMODITY"] == 1
    assert universe["category_counts"]["BROAD_INDEX"] == 1


def test_build_etf_universe_category_query_limit_and_sz(tmp_path: Path) -> None:
    dates = _weekdays(30)
    tdx = tmp_path
    _write_tnf(
        tdx / "T0002" / "hq_cache" / "szs.tnf",
        [("159915", "创业板ETF"), ("159869", "游戏ETF")],
    )
    _write_day(tdx / "vipdoc/sz/lday/sz159915.day", _trend_bars(dates), divisor=1000)
    _write_day(
        tdx / "vipdoc/sz/lday/sz159869.day",
        _trend_bars(dates, daily_pct=0.5),
        divisor=1000,
    )
    all_items = build_etf_universe(tdx, as_of_date=dates[-1])
    assert {item["code"] for item in all_items["items"]} == {"159915.SZ", "159869.SZ"}
    only_theme = build_etf_universe(tdx, as_of_date=dates[-1], category="THEME")
    assert [item["code"] for item in only_theme["items"]] == ["159869.SZ"]
    queried = build_etf_universe(tdx, as_of_date=dates[-1], query="创业板")
    assert [item["code"] for item in queried["items"]] == ["159915.SZ"]
    limited = build_etf_universe(tdx, as_of_date=dates[-1], limit=1)
    assert len(limited["items"]) == 1


def test_match_etfs_for_theme() -> None:
    items = [
        _make_etf_item(
            code="512930.SH",
            name="AI人工智能ETF",
            category="THEME",
            theme_tags=["人工智能", "AI"],
            trend_score=80.0,
        ),
        _make_etf_item(
            code="515070.SH",
            name="人工智能ETF华夏",
            category="THEME",
            theme_tags=["人工智能"],
            trend_score=70.0,
        ),
        _make_etf_item(code="510300.SH", name="沪深300ETF", theme_tags=["沪深300"]),
        _make_etf_item(
            code="588790.SH",
            name="科创AIETF",
            category="THEME",
            theme_tags=["人工智能", "AI"],
            trend_score=60.0,
        ),
    ]
    matched = match_etfs_for_theme("人工智能", items, top_n=3)
    assert len(matched) == 3
    assert matched[0]["code"] == "512930.SH"
    assert {entry["code"] for entry in matched} == {"512930.SH", "515070.SH", "588790.SH"}
    assert all(entry["matched_keywords"] for entry in matched)
    assert matched[0]["match_score"] >= matched[1]["match_score"] >= matched[2]["match_score"]


# ---------------------------------------------------------------------------
# Strategies / candidate evaluation
# ---------------------------------------------------------------------------


def test_strategy_a_buy_candidate_and_stop_formula() -> None:
    item = _make_etf_item()
    evaluations = evaluate_candidates(
        strategy_id=STRAT_MAINLINE_ETF,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[{"name": "沪深300", "stage": "MAIN_UP", "heat": 3.0}],
        news_items=[],
        etf_universe_items=[item],
        stock_candidates=[],
        positions={},
    )
    assert len(evaluations) == 1
    evaluation = evaluations[0]
    assert evaluation["verdict"] == "BUY_CANDIDATE"
    assert evaluation["reject_reasons"] == []
    expected_stop = round(min(item["recent_10d_low"] * 0.985, item["close"] * 0.93), 3)
    assert evaluation["proposed_stop_price"] == pytest.approx(expected_stop, abs=1e-4)
    assert evaluation["risk_reward_ratio"] > 0
    assert evaluation["score"] > 0
    assert "站上MA20" in evaluation["technical_signals"]


def test_strategy_a_rejects_overextended_below_ma_and_limit_up() -> None:
    overextended = _make_etf_item(code="512930.SH", dist_ma20_pct=12.5, ma20=3.55)
    below_ma = _make_etf_item(code="518880.SH", above_ma20=False)
    limit_up = _make_etf_item(code="159915.SZ", pct_1d=9.9)
    weak_ma5 = _make_etf_item(code="515070.SH", ma5=3.7, ma20=3.85)
    evaluations = evaluate_candidates(
        strategy_id=STRAT_MAINLINE_ETF,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[overextended, below_ma, limit_up, weak_ma5],
        stock_candidates=[],
        positions={},
    )
    by_code = {item["code"]: item for item in evaluations}
    assert by_code["512930.SH"]["verdict"] == "REJECTED"
    assert any("严防追高" in reason for reason in by_code["512930.SH"]["reject_reasons"])
    assert by_code["518880.SH"]["verdict"] == "REJECTED"
    assert any("MA20" in reason for reason in by_code["518880.SH"]["reject_reasons"])
    assert by_code["159915.SZ"]["verdict"] == "REJECTED"
    assert any("涨停" in reason for reason in by_code["159915.SZ"]["reject_reasons"])
    assert by_code["515070.SH"]["verdict"] == "REJECTED"
    assert any("MA5" in reason for reason in by_code["515070.SH"]["reject_reasons"])


def test_strategy_a_rejects_stocks_and_marks_already_held() -> None:
    held_item = _make_etf_item()
    stock = _make_stock_candidate()
    evaluations = evaluate_candidates(
        strategy_id=STRAT_MAINLINE_ETF,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[held_item],
        stock_candidates=[stock],
        positions={"510300.SH": {"entry_date": "2026-03-01"}},
    )
    by_code = {item["code"]: item for item in evaluations}
    assert by_code["510300.SH"]["verdict"] == "ALREADY_HELD"
    assert any("已持有" in reason for reason in by_code["510300.SH"]["reject_reasons"])
    assert by_code["600000.SH"]["verdict"] == "REJECTED"
    assert any("仅允许ETF" in reason for reason in by_code["600000.SH"]["reject_reasons"])


def test_strategy_a_defensive_allows_only_defensive_etfs() -> None:
    commodity = _make_etf_item(
        code="518880.SH",
        name="黄金ETF",
        category="COMMODITY",
        category_cn="商品",
        theme_tags=["黄金"],
    )
    dividend = _make_etf_item(
        code="515450.SH",
        name="红利低波50ETF",
        category="BROAD_INDEX",
        category_cn="宽基",
        theme_tags=["红利", "低波"],
    )
    theme = _make_etf_item(
        code="512930.SH",
        name="AI人工智能ETF",
        category="THEME",
        category_cn="主题",
        theme_tags=["人工智能"],
    )
    evaluations = evaluate_candidates(
        strategy_id=STRAT_MAINLINE_ETF,
        trade_date="2026-03-02",
        market_context=_make_context(red_lights=2, tradability="DEFENSIVE"),
        mainlines=[],
        news_items=[],
        etf_universe_items=[commodity, dividend, theme],
        stock_candidates=[],
        positions={},
    )
    by_code = {item["code"]: item for item in evaluations}
    assert by_code["518880.SH"]["verdict"] == "BUY_CANDIDATE"
    assert by_code["515450.SH"]["verdict"] == "BUY_CANDIDATE"
    assert by_code["512930.SH"]["verdict"] == "REJECTED"
    assert any("防守期" in reason for reason in by_code["512930.SH"]["reject_reasons"])


def test_strategy_b_stock_buy_candidate_and_stop_formula() -> None:
    stock = _make_stock_candidate()
    evaluations = evaluate_candidates(
        strategy_id=STRAT_HYBRID_RIGHT_SIDE,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[{"name": "人工智能", "stage": "MAIN_UP", "heat": 4.0}],
        news_items=[{"title": "人工智能政策加码", "related_codes": ["600000.SH"]}],
        etf_universe_items=[],
        stock_candidates=[stock],
        positions={},
    )
    assert len(evaluations) == 1
    evaluation = evaluations[0]
    assert evaluation["verdict"] == "BUY_CANDIDATE"
    assert evaluation["reject_reasons"] == []
    assert evaluation["category_cn"] == "个股"
    expected_stop = round(
        max(min(stock["recent_10d_low"] * 0.98, stock["close"] * 0.92), stock["close"] * 0.89),
        2,
    )
    assert evaluation["proposed_stop_price"] == pytest.approx(expected_stop, abs=1e-4)
    assert evaluation["risk_reward_ratio"] >= 1.8
    assert evaluation["catalyst_headlines"] == ["人工智能政策加码"]
    assert "均线多头排列" in evaluation["technical_signals"]
    assert "MACD偏多" in evaluation["technical_signals"]


@pytest.mark.parametrize(
    ("context", "expected_reason_fragment"),
    [
        (_make_context(sentiment="EBB"), "禁止个股新开仓"),
        (_make_context(sentiment="CLIMAX"), "禁止个股新开仓"),
        (_make_context(red_lights=2, tradability="DEFENSIVE"), "禁止个股新开仓"),
        (_make_context(sentiment="EBB", tradability="DEFENSIVE"), "禁止个股新开仓"),
    ],
)
def test_strategy_b_blocks_stocks_in_weak_market(
    context: dict[str, Any], expected_reason_fragment: str
) -> None:
    stock = _make_stock_candidate()
    evaluations = evaluate_candidates(
        strategy_id=STRAT_HYBRID_RIGHT_SIDE,
        trade_date="2026-03-02",
        market_context=context,
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[stock],
        positions={},
    )
    assert evaluations[0]["verdict"] == "REJECTED"
    assert any(expected_reason_fragment in reason for reason in evaluations[0]["reject_reasons"])


def test_strategy_b_rejects_st_illiquid_follower_and_limit_locked() -> None:
    candidates = [
        _make_stock_candidate(code="600001.SH", name="ST风险股", is_st=True),
        _make_stock_candidate(code="600002.SH", avg20_amount=30_000_000.0),
        _make_stock_candidate(code="600003.SH", cohort_role="FOLLOWER"),
        _make_stock_candidate(code="600004.SH", pct_1d=10.0, limit_up_locked=True),
        _make_stock_candidate(code="600005.SH", above_ma20=False),
        _make_stock_candidate(code="600006.SH", dist_ma20_pct=15.0),
        _make_stock_candidate(
            code="600007.SH", ma5=19.0, ma10=19.5, macd_bullish=False, chan_bullish=False
        ),
        _make_stock_candidate(code="600008.SH", ma5=19.0, ma10=19.5, ma20=18.5, macd_bullish=False),
    ]
    # The last candidate still has no right-side trigger and no clean bullish stack.
    evaluations = evaluate_candidates(
        strategy_id=STRAT_HYBRID_RIGHT_SIDE,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=candidates,
        positions={},
    )
    by_code = {item["code"]: item for item in evaluations}
    assert any("ST" in reason for reason in by_code["600001.SH"]["reject_reasons"])
    assert any("流动性" in reason for reason in by_code["600002.SH"]["reject_reasons"])
    assert any("集团军" in reason for reason in by_code["600003.SH"]["reject_reasons"])
    assert any("涨停锁死" in reason for reason in by_code["600004.SH"]["reject_reasons"])
    assert any("MA20" in reason for reason in by_code["600005.SH"]["reject_reasons"])
    assert any("严防追高" in reason for reason in by_code["600006.SH"]["reject_reasons"])
    assert any("右侧技术触发" in reason for reason in by_code["600007.SH"]["reject_reasons"])
    for candidate in candidates:
        assert by_code[candidate["code"]]["verdict"] == "REJECTED"


def test_strategy_b_rejects_low_risk_reward_stock() -> None:
    # recent low far below close pushes stop to close * 0.89 => rr < 1.8.
    stock = _make_stock_candidate(recent_10d_low=18.0, close=20.0)
    evaluations = evaluate_candidates(
        strategy_id=STRAT_HYBRID_RIGHT_SIDE,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[stock],
        positions={},
    )
    evaluation = evaluations[0]
    assert evaluation["verdict"] == "REJECTED"
    assert evaluation["proposed_stop_price"] == pytest.approx(17.8, abs=1e-4)
    assert evaluation["risk_reward_ratio"] < 1.8
    assert any("盈亏比" in reason for reason in evaluation["reject_reasons"])


def test_strategy_b_allows_defensive_etf_in_ebb_but_blocks_theme_etf() -> None:
    commodity = _make_etf_item(
        code="518880.SH",
        name="黄金ETF",
        category="COMMODITY",
        category_cn="商品",
        theme_tags=["黄金"],
    )
    theme = _make_etf_item(
        code="512930.SH",
        name="AI人工智能ETF",
        category="THEME",
        category_cn="主题",
        theme_tags=["人工智能"],
    )
    evaluations = evaluate_candidates(
        strategy_id=STRAT_HYBRID_RIGHT_SIDE,
        trade_date="2026-03-02",
        market_context=_make_context(sentiment="EBB", tradability="DEFENSIVE"),
        mainlines=[],
        news_items=[],
        etf_universe_items=[commodity, theme],
        stock_candidates=[],
        positions={},
    )
    by_code = {item["code"]: item for item in evaluations}
    assert by_code["518880.SH"]["verdict"] == "BUY_CANDIDATE"
    assert by_code["512930.SH"]["verdict"] == "REJECTED"


def test_evaluate_candidates_outputs_every_candidate_with_required_keys() -> None:
    etf_items = [
        _make_etf_item(code="510300.SH"),
        _make_etf_item(code="518880.SH", name="黄金ETF", category="COMMODITY"),
    ]
    stocks = [
        _make_stock_candidate(code="600000.SH"),
        _make_stock_candidate(code="600001.SH", name="ST测试", is_st=True),
        _make_stock_candidate(code="600002.SH", cohort_role="FOLLOWER"),
    ]
    evaluations = evaluate_candidates(
        strategy_id=STRAT_HYBRID_RIGHT_SIDE,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[{"name": "人工智能", "stage": "MAIN_UP", "heat": 5.0}],
        news_items=[
            {"title": "AI 算力订单落地", "related_themes": ["人工智能"]},
            {"title": "沪深300资金流入", "related_codes": ["510300.SH"]},
        ],
        etf_universe_items=etf_items,
        stock_candidates=stocks,
        positions={},
    )
    assert len(evaluations) == 5
    required_keys = {
        "code",
        "name",
        "instrument_type",
        "category_cn",
        "source_reason",
        "close",
        "pct_1d",
        "dist_ma20_pct",
        "avg20_amount_yi",
        "technical_signals",
        "catalyst_headlines",
        "score",
        "verdict",
        "reject_reasons",
        "proposed_stop_price",
        "risk_reward_ratio",
    }
    for evaluation in evaluations:
        assert required_keys.issubset(evaluation.keys())
        assert evaluation["verdict"] in {"BUY_CANDIDATE", "REJECTED", "ALREADY_HELD"}
        if evaluation["verdict"] == "REJECTED":
            assert evaluation["reject_reasons"]
            assert any(
                any("\u4e00" <= char <= "\u9fff" for char in reason)
                for reason in evaluation["reject_reasons"]
            )
    by_code = {item["code"]: item for item in evaluations}
    assert by_code["600000.SH"]["catalyst_headlines"] == ["AI 算力订单落地"]
    assert by_code["510300.SH"]["catalyst_headlines"] == ["沪深300资金流入"]


# ---------------------------------------------------------------------------
# Position exit inspection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("position_overrides", "bar_overrides", "expected_fragment"),
    [
        ({"stop_price": 4.2}, {"close": 4.1, "ma20": 3.9}, "硬止损"),
        ({"stop_price": 3.5}, {"close": 3.8, "ma20": 4.0}, "跌破MA20"),
        ({"stop_price": 3.2, "peak_price": 4.8}, {"close": 4.4, "ma20": 4.0}, "高位回撤止盈"),
    ],
)
def test_evaluate_position_exits_triggers(
    position_overrides: dict[str, Any],
    bar_overrides: dict[str, Any],
    expected_fragment: str,
) -> None:
    position = _inject_position(create_deep_state(), **position_overrides)
    positions = {position["code"]: position}
    bar = {"open": 4.0, "high": 4.05, "low": 3.9, "close": 4.0, "ma20": 3.9}
    bar.update(bar_overrides)
    results = evaluate_position_exits(
        trade_date="2026-03-05",
        positions=positions,
        bars_today={position["code"]: bar},
        market_context=_make_context(),
        mainlines=[],
    )
    assert len(results) == 1
    assert results[0]["action"] == "SELL"
    assert results[0]["t_plus_1_locked"] is False
    assert any(expected_fragment in reason for reason in results[0]["reasons"])


def test_evaluate_position_exits_mainline_retreat_and_healthy_hold() -> None:
    position = _inject_position(create_deep_state(), mainline="人工智能")
    positions = {position["code"]: position}
    bars = {position["code"]: {"open": 4.0, "high": 4.05, "low": 3.95, "close": 4.02, "ma20": 3.8}}
    weak = evaluate_position_exits(
        trade_date="2026-03-05",
        positions=positions,
        bars_today=bars,
        market_context=_make_context(),
        mainlines=[{"name": "人工智能", "stage": "RETREAT", "heat": -2.0}],
    )
    assert weak[0]["action"] == "SELL"
    assert any("主线退潮" in reason for reason in weak[0]["reasons"])
    healthy = evaluate_position_exits(
        trade_date="2026-03-05",
        positions=positions,
        bars_today=bars,
        market_context=_make_context(),
        mainlines=[{"name": "人工智能", "stage": "MAIN_UP", "heat": 4.0}],
    )
    assert healthy[0]["action"] == "HOLD"
    assert any("趋势完好" in reason for reason in healthy[0]["reasons"])


def test_evaluate_position_exits_t_plus_1_locked() -> None:
    position = _inject_position(create_deep_state(), entry_date="2026-03-05", stop_price=4.5)
    results = evaluate_position_exits(
        trade_date="2026-03-05",
        positions={position["code"]: position},
        bars_today={position["code"]: {"close": 4.0, "ma20": 4.2}},
        market_context=_make_context(),
        mainlines=[],
    )
    assert results[0]["t_plus_1_locked"] is True
    assert results[0]["action"] == "HOLD"
    assert any("T+1" in reason for reason in results[0]["reasons"])
    assert any("次日" in reason for reason in results[0]["reasons"])


def create_deep_state() -> dict[str, Any]:
    return create_initial_strategy_state(STRAT_MAINLINE_ETF)


# ---------------------------------------------------------------------------
# Broker simulator
# ---------------------------------------------------------------------------


def test_create_initial_strategy_state() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF, created_at="2026-03-02T00:00:00Z")
    assert state["cash"] == 1_000_000.0
    assert state["initial_cash"] == 1_000_000.0
    assert state["positions"] == {}
    assert state["pending_orders"] == []
    assert state["trades"] == []
    assert state["equity_curve"] == []
    assert state["decision_log"] == []
    assert state["last_run_date"] is None
    assert state["governance"]["authority"] is False
    assert state["governance"]["live_execution_blocked"] is True
    assert state["governance"]["broker_connected"] is False


def test_broker_no_same_day_fill_and_t_plus_1_fill_next_day() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    order = create_order(
        state,
        side="BUY",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-02",
        limit_price=4.12,
        stop_price=3.72,
        reason="测试买入",
    )
    bar = {"open": 4.0, "high": 4.05, "low": 3.98, "close": 4.02, "prev_close": 4.0}
    same_day = settle_pending_orders_for_date(state, "2026-03-02", {"510300.SH": bar})
    assert same_day == []
    assert order["status"] == "PENDING"
    assert state["positions"] == {}
    next_day = settle_pending_orders_for_date(state, "2026-03-03", {"510300.SH": bar})
    assert len(next_day) == 1
    receipt = next_day[0]
    assert receipt["status"] == "FILLED"
    assert receipt["filled_price"] == pytest.approx(4.004, abs=1e-6)
    assert receipt["commission"] == pytest.approx(0.4, abs=0.01)
    assert "买入成交" in receipt["message"]
    position = state["positions"]["510300.SH"]
    assert position["entry_date"] == "2026-03-03"
    assert position["entry_price"] == pytest.approx(4.004, abs=1e-6)
    assert position["quantity"] == 1000
    assert state["cash"] == pytest.approx(1_000_000.0 - 4004.0 - 0.4, abs=0.01)
    assert len(state["trades"]) == 1
    assert state["trades"][0]["side"] == "BUY"


def test_broker_buy_limit_up_one_word_and_gap_up() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    create_order(
        state,
        side="BUY",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-02",
        limit_price=4.4,
    )
    limit_up_bar = {"open": 4.4, "high": 4.4, "low": 4.4, "close": 4.4, "prev_close": 4.0}
    receipts = settle_pending_orders_for_date(state, "2026-03-03", {"510300.SH": limit_up_bar})
    assert receipts[0]["status"] == "UNFILLED_LIMIT_UP"
    assert "一字涨停" in receipts[0]["message"]
    assert state["positions"] == {}

    gem_state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    create_order(
        gem_state,
        side="BUY",
        code="300750.SZ",
        name="某创业板ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-02",
        limit_price=5.0,
    )
    # A +10% one-word bar is NOT limit-up for ChiNext (20% band); it must fill.
    ten_pct_bar = {"open": 4.4, "high": 4.4, "low": 4.4, "close": 4.4, "prev_close": 4.0}
    gem_receipts = settle_pending_orders_for_date(
        gem_state, "2026-03-03", {"300750.SZ": ten_pct_bar}
    )
    assert gem_receipts[0]["status"] == "FILLED"

    gap_state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    create_order(
        gap_state,
        side="BUY",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-02",
        limit_price=4.12,
    )
    gap_bar = {"open": 4.2, "high": 4.25, "low": 4.15, "close": 4.22, "prev_close": 4.0}
    gap_receipts = settle_pending_orders_for_date(gap_state, "2026-03-03", {"510300.SH": gap_bar})
    assert gap_receipts[0]["status"] == "UNFILLED_GAP_UP"
    assert "放弃追高" in gap_receipts[0]["message"]


def test_broker_buy_open_above_limit_but_low_touches_fills_at_limit() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    create_order(
        state,
        side="BUY",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-02",
        limit_price=4.12,
    )
    bar = {"open": 4.2, "high": 4.25, "low": 4.05, "close": 4.1, "prev_close": 4.0}
    receipts = settle_pending_orders_for_date(state, "2026-03-03", {"510300.SH": bar})
    assert receipts[0]["status"] == "FILLED"
    assert receipts[0]["filled_price"] == pytest.approx(4.12, abs=1e-6)


def test_broker_suspended_order_defers_then_fills_next_day() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    order = create_order(
        state,
        side="BUY",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-02",
        limit_price=4.2,
    )
    receipts = settle_pending_orders_for_date(state, "2026-03-03", {})
    assert receipts[0]["status"] == "DEFERRED_SUSPENDED"
    assert order["status"] == "DEFERRED_SUSPENDED"
    assert "顺延" in receipts[0]["message"]
    bar = {"open": 4.0, "high": 4.05, "low": 3.98, "close": 4.02, "prev_close": 4.0}
    receipts2 = settle_pending_orders_for_date(state, "2026-03-04", {"510300.SH": bar})
    assert receipts2[0]["status"] == "FILLED"
    assert len(state["positions"]) == 1


def test_broker_sell_limit_down_defers_then_fills() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    _inject_position(state, entry_date="2026-03-02")
    order = create_order(
        state,
        side="SELL",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-03",
        reason="止损",
    )
    limit_down_bar = {"open": 3.6, "high": 3.6, "low": 3.6, "close": 3.6, "prev_close": 4.0}
    receipts = settle_pending_orders_for_date(state, "2026-03-04", {"510300.SH": limit_down_bar})
    assert receipts[0]["status"] == "DEFERRED_LIMIT_DOWN"
    assert order["status"] == "DEFERRED_LIMIT_DOWN"
    assert "顺延" in receipts[0]["message"]
    assert "510300.SH" in state["positions"]
    next_bar = {"open": 3.5, "high": 3.55, "low": 3.4, "close": 3.45, "prev_close": 3.6}
    receipts2 = settle_pending_orders_for_date(state, "2026-03-05", {"510300.SH": next_bar})
    assert receipts2[0]["status"] == "FILLED"
    assert "510300.SH" not in state["positions"]
    sell_trade = state["trades"][-1]
    assert sell_trade["side"] == "SELL"
    assert sell_trade["outcome"] == "LOSS"
    assert sell_trade["holding_days"] == 3
    assert sell_trade["stamp_duty"] == 0.0


def test_broker_sell_blocked_by_t_plus_1() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    _inject_position(state, entry_date="2026-03-04")
    create_order(
        state,
        side="SELL",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-03",
        reason="异常提前卖单",
    )
    bar = {"open": 4.0, "high": 4.05, "low": 3.98, "close": 4.02, "prev_close": 4.0}
    receipts = settle_pending_orders_for_date(state, "2026-03-04", {"510300.SH": bar})
    assert receipts[0]["status"] == "BLOCKED_T_PLUS_1"
    assert "T+1" in receipts[0]["message"]
    assert "510300.SH" in state["positions"]


def test_broker_stamp_duty_stock_vs_etf_and_win_outcome() -> None:
    stock_state = create_initial_strategy_state(STRAT_HYBRID_RIGHT_SIDE)
    _inject_position(
        stock_state,
        code="600000.SH",
        name="浦发银行",
        instrument_type="STOCK",
        entry_date="2026-03-02",
        entry_price=10.0,
        entry_fee=5.0,
        quantity=1000,
        stop_price=9.2,
    )
    create_order(
        stock_state,
        side="SELL",
        code="600000.SH",
        name="浦发银行",
        instrument_type="STOCK",
        quantity=1000,
        created_date="2026-03-04",
        reason="止盈",
    )
    bar = {"open": 11.0, "high": 11.2, "low": 10.8, "close": 11.1, "prev_close": 10.5}
    receipts = settle_pending_orders_for_date(stock_state, "2026-03-05", {"600000.SH": bar})
    assert receipts[0]["status"] == "FILLED"
    sell_trade = stock_state["trades"][-1]
    expected_price = round(11.0 * 0.999, 2)
    expected_amount = expected_price * 1000
    assert sell_trade["price"] == pytest.approx(expected_price, abs=1e-6)
    assert sell_trade["stamp_duty"] == pytest.approx(round(expected_amount * 0.0005, 2), abs=0.01)
    assert sell_trade["commission"] == pytest.approx(
        round(max(5.0, expected_amount * 0.00025), 2), abs=0.01
    )
    expected_pnl = expected_amount - sell_trade["commission"] - sell_trade["stamp_duty"]
    expected_pnl -= 10.0 * 1000 + 5.0
    assert sell_trade["realized_pnl"] == pytest.approx(expected_pnl, abs=0.02)
    assert sell_trade["outcome"] == "WIN"
    assert sell_trade["realized_pnl_pct"] > 0

    etf_state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    _inject_position(etf_state, entry_date="2026-03-02", entry_price=4.0, quantity=1000)
    create_order(
        etf_state,
        side="SELL",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-03-04",
        reason="止盈",
    )
    etf_bar = {"open": 4.4, "high": 4.45, "low": 4.35, "close": 4.42, "prev_close": 4.3}
    settle_pending_orders_for_date(etf_state, "2026-03-05", {"510300.SH": etf_bar})
    etf_trade = etf_state["trades"][-1]
    assert etf_trade["stamp_duty"] == 0.0
    assert etf_trade["outcome"] == "WIN"


def test_broker_commision_minimum_and_large_order_rate() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    create_order(
        state,
        side="BUY",
        code="510300.SH",
        name="沪深300ETF",
        instrument_type="ETF",
        quantity=100_000,
        created_date="2026-03-02",
        limit_price=4.2,
    )
    bar = {"open": 4.0, "high": 4.1, "low": 3.99, "close": 4.05, "prev_close": 4.0}
    receipts = settle_pending_orders_for_date(state, "2026-03-03", {"510300.SH": bar})
    assert receipts[0]["status"] == "FILLED"
    amount = receipts[0]["amount"]
    assert amount > 400_000
    assert receipts[0]["commission"] == pytest.approx(round(amount * 0.0001, 2), abs=0.01)

    stock_state = create_initial_strategy_state(STRAT_HYBRID_RIGHT_SIDE)
    create_order(
        stock_state,
        side="BUY",
        code="600519.SH",
        name="测试股票",
        instrument_type="STOCK",
        quantity=100,
        created_date="2026-03-02",
        limit_price=25.0,
    )
    stk_bar = {"open": 20.0, "high": 21.0, "low": 19.5, "close": 20.5, "prev_close": 20.0}
    stk_receipts = settle_pending_orders_for_date(stock_state, "2026-03-03", {"600519.SH": stk_bar})
    assert stk_receipts[0]["status"] == "FILLED"
    assert stk_receipts[0]["commission"] == 5.0


def test_mark_to_market_equity_drawdown_and_idempotent_curve() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    _inject_position(state, entry_date="2026-03-02", entry_price=4.0, quantity=1000)
    bar_up = {"open": 4.0, "high": 4.3, "low": 3.95, "close": 4.2, "prev_close": 4.0}
    mark_to_market(state, "2026-03-03", {"510300.SH": bar_up}, benchmark_close=3100.0)
    position = state["positions"]["510300.SH"]
    assert position["last_price"] == pytest.approx(4.2)
    assert position["peak_price"] == pytest.approx(4.3)
    assert position["unrealized_pnl"] == pytest.approx(200.0, abs=0.01)
    point = state["equity_curve"][-1]
    assert point["equity"] == pytest.approx(state["cash"] + 4200.0, abs=0.01)
    assert point["benchmark_close"] == pytest.approx(3100.0)
    assert point["drawdown_pct"] == 0.0
    # Re-marking the same date is idempotent (replaces the point, no duplicate).
    mark_to_market(state, "2026-03-03", {"510300.SH": bar_up}, benchmark_close=3100.0)
    assert len(state["equity_curve"]) == 1
    bar_down = {"open": 4.0, "high": 4.05, "low": 3.7, "close": 3.75, "prev_close": 4.2}
    mark_to_market(state, "2026-03-04", {"510300.SH": bar_down}, benchmark_close=3050.0)
    assert len(state["equity_curve"]) == 2
    assert state["max_drawdown_pct"] < 0
    assert state["max_drawdown_pct"] == pytest.approx(
        (state["equity_curve"][-1]["equity"] / state["peak_equity"] - 1.0) * 100.0, abs=0.01
    )


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


def test_engine_idempotent_and_force_rerun() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    item = _make_etf_item()
    kwargs: dict[str, Any] = {
        "trade_date": "2026-03-02",
        "market_context": _make_context(),
        "mainlines": [],
        "news_items": [],
        "etf_universe_items": [item],
        "stock_candidates": [],
        "bars_today": {},
    }
    state, summary = run_shadow_lab_day(state, **kwargs)
    assert summary["skipped"] is False
    assert summary["action_summary"] == "BUY_PLANNED"
    assert len(state["decision_log"]) == 1
    assert state["last_run_date"] == "2026-03-02"
    state, skipped = run_shadow_lab_day(state, **kwargs)
    assert skipped["skipped"] is True
    assert skipped["reason"] == "ALREADY_RUN_FOR_DATE"
    assert len(state["decision_log"]) == 1
    state, forced = run_shadow_lab_day(state, force=True, **kwargs)
    assert forced["skipped"] is False
    assert len(state["decision_log"]) == 2
    buy_orders = [order for order in state["pending_orders"] if order["side"] == "BUY"]
    assert len(buy_orders) == 1


def test_engine_end_to_end_buy_settle_and_no_action() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    item = _make_etf_item()
    state, day1 = run_shadow_lab_day(
        state,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[item],
        stock_candidates=[],
        bars_today={},
    )
    assert day1["action_summary"] == "BUY_PLANNED"
    order = day1["buy_orders_created"][0]
    assert order["limit_price"] == pytest.approx(round(4.0 * 1.03, 3))
    bar = {
        "open": 4.0,
        "high": 4.08,
        "low": 3.98,
        "close": 4.05,
        "prev_close": 4.0,
        "ma20": 3.86,
    }
    state, day2 = run_shadow_lab_day(
        state,
        trade_date="2026-03-03",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[_make_etf_item(trade_date="2026-03-03", close=4.05)],
        stock_candidates=[],
        bars_today={"510300.SH": bar},
        benchmark_close=3200.0,
    )
    assert day2["filled_order_count"] == 1
    assert "510300.SH" in state["positions"]
    assert state["positions"]["510300.SH"]["entry_date"] == "2026-03-03"
    assert len(state["equity_curve"]) == 2
    assert day2["decision_log_index"] == 1
    assert len(state["decision_log"][1]["settlements"]) == 1
    assert state["decision_log"][1]["candidate_evaluations"][0]["verdict"] == "ALREADY_HELD"

    empty_state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    empty_state, summary = run_shadow_lab_day(
        empty_state,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[],
        bars_today={},
    )
    assert summary["action_summary"] == "NO_ACTION"
    assert summary["no_action_reason"]
    assert empty_state["pending_orders"] == []
    assert empty_state["decision_log"][0]["action_summary"] == "NO_ACTION"


def test_engine_gate_block_produces_no_action() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    state, summary = run_shadow_lab_day(
        state,
        trade_date="2026-03-02",
        market_context=_make_context(red_lights=4, tradability="HALT"),
        mainlines=[],
        news_items=[],
        etf_universe_items=[_make_etf_item()],
        stock_candidates=[],
        bars_today={},
    )
    assert summary["action_summary"] == "NO_ACTION"
    assert summary["gate"]["allow_new_positions"] is False
    assert "闸门" in summary["no_action_reason"] or "停摆" in summary["no_action_reason"]
    assert state["pending_orders"] == []
    # Candidates were still evaluated transparently for the decision log.
    assert summary["candidate_count"] == 1
    assert len(state["decision_log"][0]["candidate_evaluations"]) == 1


def test_engine_exit_creates_next_day_sell_and_settles() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    item = _make_etf_item()
    state, _ = run_shadow_lab_day(
        state,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[item],
        stock_candidates=[],
        bars_today={},
    )
    buy_bar = {
        "open": 4.0,
        "high": 4.08,
        "low": 3.98,
        "close": 4.02,
        "prev_close": 4.0,
        "ma20": 3.85,
    }
    state, _ = run_shadow_lab_day(
        state,
        trade_date="2026-03-03",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[],
        bars_today={"510300.SH": buy_bar},
    )
    assert "510300.SH" in state["positions"]
    stop_price = state["positions"]["510300.SH"]["stop_price"]
    crash_close = round(stop_price - 0.05, 3)
    crash_bar = {
        "open": stop_price,
        "high": stop_price,
        "low": crash_close,
        "close": crash_close,
        "prev_close": 4.02,
        "ma20": 3.9,
    }
    state, day3 = run_shadow_lab_day(
        state,
        trade_date="2026-03-04",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[],
        bars_today={"510300.SH": crash_bar},
    )
    assert day3["action_summary"] == "SELL_PLANNED"
    assert len(day3["sell_orders_created"]) == 1
    assert "510300.SH" in state["positions"]
    sell_order = next(order for order in state["pending_orders"] if order["side"] == "SELL")
    assert sell_order["created_date"] == "2026-03-04"
    assert sell_order["status"] == "PENDING"
    exit_check = state["decision_log"][-1]["exit_checks"][0]
    assert exit_check["action"] == "SELL"
    assert exit_check["t_plus_1_locked"] is False
    assert any("止损" in reason or "MA20" in reason for reason in exit_check["reasons"])
    # Same-day sell order must not fill on 2026-03-04; it settles on 2026-03-05.
    assert sell_order["status"] == "PENDING"
    settle_bar = {
        "open": crash_close,
        "high": crash_close + 0.02,
        "low": crash_close - 0.02,
        "close": crash_close,
        "prev_close": crash_close,
        "ma20": 3.88,
    }
    state, day4 = run_shadow_lab_day(
        state,
        trade_date="2026-03-05",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[],
        bars_today={"510300.SH": settle_bar},
    )
    assert day4["filled_order_count"] == 1
    assert "510300.SH" not in state["positions"]
    sell_trades = [trade for trade in state["trades"] if trade["side"] == "SELL"]
    assert len(sell_trades) == 1
    assert sell_trades[0]["outcome"] == "LOSS"
    assert sell_trades[0]["holding_days"] == 2


def test_engine_position_limit_and_weight_caps() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    items = [
        _make_etf_item(
            code=f"510{300 + index}.SH",
            name=f"测试ETF{index}",
            close=round(4.0 + index * 0.1, 3),
            ma20=round(3.85 + index * 0.1, 3),
            ma5=round(3.95 + index * 0.1, 3),
            recent_10d_low=round(3.8 + index * 0.1, 3),
        )
        for index in range(8)
    ]
    state, summary = run_shadow_lab_day(
        state,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=items,
        stock_candidates=[],
        bars_today={},
    )
    assert len(summary["buy_orders_created"]) <= 5
    orders = state["pending_orders"]
    assert 4 <= len(orders) <= 5
    equity = 1_000_000.0
    for order in orders:
        value = order["quantity"] * order["reference_price"]
        assert order["quantity"] % 100 == 0
        assert value <= equity * 0.25 + order["reference_price"] * 100 + 0.01
    total_value = sum(order["quantity"] * order["reference_price"] for order in orders)
    assert total_value <= equity * 1.0 + 0.01


def test_engine_strategy_b_prefers_stock_and_uses_smaller_stock_cap() -> None:
    state = create_initial_strategy_state(STRAT_HYBRID_RIGHT_SIDE)
    stock = _make_stock_candidate()
    item = _make_etf_item(code="512930.SH", category="THEME", category_cn="主题")
    state, summary = run_shadow_lab_day(
        state,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[{"name": "人工智能", "stage": "MAIN_UP", "heat": 4.0}],
        news_items=[],
        etf_universe_items=[item],
        stock_candidates=[stock],
        bars_today={},
    )
    orders = state["pending_orders"]
    assert [order["code"] for order in orders][0] == "600000.SH"
    stock_order = next(order for order in orders if order["code"] == "600000.SH")
    value = stock_order["quantity"] * stock_order["reference_price"]
    assert value <= 1_000_000.0 * 0.15 + stock["close"] * 100
    assert summary["action_summary"] == "BUY_PLANNED"


def test_engine_defensive_cap_limits_total_exposure() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    commodity = _make_etf_item(
        code="518880.SH",
        name="黄金ETF",
        category="COMMODITY",
        category_cn="商品",
        theme_tags=["黄金"],
        trend_score=90.0,
    )
    dividend = _make_etf_item(
        code="515450.SH",
        name="红利低波50ETF",
        category="BROAD_INDEX",
        category_cn="宽基",
        theme_tags=["红利", "低波"],
        trend_score=80.0,
    )
    theme = _make_etf_item(
        code="512930.SH",
        name="AI人工智能ETF",
        category="THEME",
        category_cn="主题",
        theme_tags=["人工智能"],
        trend_score=95.0,
    )
    state, summary = run_shadow_lab_day(
        state,
        trade_date="2026-03-02",
        market_context=_make_context(
            red_lights=2, tradability="DEFENSIVE", sentiment="EBB", macro_cap=1.0
        ),
        mainlines=[],
        news_items=[],
        etf_universe_items=[commodity, dividend, theme],
        stock_candidates=[],
        bars_today={},
    )
    orders = state["pending_orders"]
    assert {order["code"] for order in orders} == {"518880.SH", "515450.SH"}
    total_value = sum(order["quantity"] * order["reference_price"] for order in orders)
    assert total_value <= 1_000_000.0 * 0.30 + 1e-6
    assert total_value > 1_000_000.0 * 0.20
    assert summary["buy_candidate_count"] == 2


# ---------------------------------------------------------------------------
# Offline replay
# ---------------------------------------------------------------------------


def _build_replay_fixture(tdx_dir: Path, *, truncate_at: str | None = None) -> None:
    all_dates = _weekdays(60, start="2026-01-05")
    dates = [day for day in all_dates if truncate_at is None or day <= truncate_at]
    override_index = {index: -2.5 for index in range(45, len(dates))}
    override_asset = {45: -7.0}
    for index in range(46, len(dates)):
        override_asset[index] = -3.0

    def asset_overrides(start_trend: int, end_trend: int) -> dict[int, float]:
        result: dict[int, float] = {}
        for idx in range(len(dates)):
            if idx < 20:
                result[idx] = 0.05
            elif idx < 45:
                result[idx] = 0.25 if start_trend == 0 else 0.3
            elif idx == 45:
                result[idx] = override_asset[45]
            else:
                result[idx] = override_asset[index]
        return result

    index_bars = _trend_bars(
        dates,
        start_price=3000.0,
        daily_pct=0.05,
        precision=2,
        amount=1e11,
        override_pct=override_index,
    )
    etf_bars = _trend_bars(
        dates,
        start_price=10.0,
        daily_pct=0.05,
        precision=3,
        override_pct=asset_overrides(0, 0),
    )
    stock_bars = _trend_bars(
        dates,
        start_price=10.0,
        daily_pct=0.05,
        precision=2,
        override_pct=asset_overrides(1, 1),
    )
    _write_day(tdx_dir / "vipdoc/sh/lday/sh000001.day", index_bars, divisor=100)
    _write_day(tdx_dir / "vipdoc/sh/lday/sh510300.day", etf_bars, divisor=1000)
    _write_day(tdx_dir / "vipdoc/sh/lday/sh600000.day", stock_bars, divisor=100)
    _write_tnf(
        tdx_dir / "T0002/hq_cache/shs.tnf",
        [("510300", "沪深300ETF"), ("600000", "浦发银行")],
    )
    block_text = "#GN_人工智能,2,880001\n1#600000,\n"
    block_path = tdx_dir / "T0002/hq_cache/infoharbor_block.dat"
    block_path.write_text(block_text, encoding="gb18030")


def test_replay_end_to_end_and_governance(tmp_path: Path) -> None:
    tdx_dir = tmp_path / "tdx"
    _build_replay_fixture(tdx_dir)
    dates = _weekdays(60, start="2026-01-05")
    result = replay_shadow_lab_from_tdx(
        tdx_dir=tdx_dir,
        start_date=dates[35],
        end_date=dates[-1],
    )
    assert result["governance"]["authority"] is False
    assert result["governance"]["live_execution_blocked"] is True
    assert result["governance"]["real_money"] is False
    assert result["trading_days"] == len(dates) - 35
    verification = result["verification"]
    assert verification["lookahead_guard"] == "STRICT_PIT_AS_OF_CUTOFF"
    assert verification["has_buy"] is True
    assert verification["has_sell"] is True
    assert verification["has_no_action_day"] is True
    assert verification["decision_log_days_match"] is True
    assert verification["end_to_end_ok"] is True
    for strategy_id in (STRAT_MAINLINE_ETF, STRAT_HYBRID_RIGHT_SIDE):
        strategy = result["strategies"][strategy_id]
        state = strategy["state"]
        assert len(state["decision_log"]) == len(dates) - 35
        assert state["decision_log"][0]["date"] == dates[35]
        assert strategy["summary"]["decision_log_days"] == len(dates) - 35
        for log_entry in state["decision_log"]:
            assert "candidate_evaluations" in log_entry
            assert "exit_checks" in log_entry
            assert "settlements" in log_entry
            assert log_entry["action_summary"] in {
                "NO_ACTION",
                "BUY_PLANNED",
                "SELL_PLANNED",
                "REBALANCE_PLANNED",
            }
    # No order may ever be filled on the same date it was created (T -> T+1).
    for strategy_id in (STRAT_MAINLINE_ETF, STRAT_HYBRID_RIGHT_SIDE):
        state = result["strategies"][strategy_id]["state"]
        created_by_id = {order["order_id"]: order for order in state["pending_orders"]}
        for trade in state["trades"]:
            order = created_by_id[trade["order_id"]]
            assert order["created_date"] < trade["trade_date"]


def test_replay_is_point_in_time_future_independent(tmp_path: Path) -> None:
    dates = _weekdays(60, start="2026-01-05")
    full_dir = tmp_path / "full"
    truncated_dir = tmp_path / "truncated"
    _build_replay_fixture(full_dir)
    _build_replay_fixture(truncated_dir, truncate_at=dates[-1])
    full = replay_shadow_lab_from_tdx(
        tdx_dir=full_dir,
        start_date=dates[35],
        end_date=dates[-1],
    )
    truncated = replay_shadow_lab_from_tdx(
        tdx_dir=truncated_dir,
        start_date=dates[35],
        end_date=dates[-1],
    )
    assert full["verification"] == truncated["verification"]
    for strategy_id in (STRAT_MAINLINE_ETF, STRAT_HYBRID_RIGHT_SIDE):
        full_state = full["strategies"][strategy_id]["state"]
        truncated_state = truncated["strategies"][strategy_id]["state"]
        assert full_state["trades"] == truncated_state["trades"]
        assert full_state["equity_curve"] == truncated_state["equity_curve"]
        assert full_state["decision_log"] == truncated_state["decision_log"]


def test_replay_ignores_future_bars_after_start(tmp_path: Path) -> None:
    # Bars after end_date must never influence metrics: build a variant where
    # future days are replaced by extreme moves and compare the replay window.
    dates = _weekdays(60, start="2026-01-05")
    normal_dir = tmp_path / "normal"
    _build_replay_fixture(normal_dir)
    future_dir = tmp_path / "future"
    _build_replay_fixture(future_dir, truncate_at=dates[-1])
    # Append wild future bars beyond end_date into the truncated fixture.
    all_dates = _weekdays(70, start="2026-01-05")
    extra_dates = [day for day in all_dates if day > dates[-1]][:10]
    existing = read_day_bars_pit(future_dir / "vipdoc/sh/lday/sh000001.day", divisor=100)
    last_close = float(existing[-1]["close"])
    extra_index = _trend_bars(
        extra_dates,
        start_price=last_close,
        daily_pct=9.0,
        precision=2,
        amount=1e11,
    )
    existing_as_input = [
        {
            "date": bar["trade_date"],
            "open": bar["open"],
            "high": bar["high"],
            "low": bar["low"],
            "close": bar["close"],
            "amount": bar["amount"],
            "volume": bar["volume"],
        }
        for bar in existing
    ]
    _write_day(
        future_dir / "vipdoc/sh/lday/sh000001.day",
        existing_as_input + extra_index,
        divisor=100,
    )
    normal = replay_shadow_lab_from_tdx(
        tdx_dir=normal_dir, start_date=dates[35], end_date=dates[-1]
    )
    future = replay_shadow_lab_from_tdx(
        tdx_dir=future_dir, start_date=dates[35], end_date=dates[-1]
    )
    assert normal["verification"] == future["verification"]
    for strategy_id in (STRAT_MAINLINE_ETF, STRAT_HYBRID_RIGHT_SIDE):
        assert (
            normal["strategies"][strategy_id]["state"]["trades"]
            == future["strategies"][strategy_id]["state"]["trades"]
        )
        assert (
            normal["strategies"][strategy_id]["state"]["equity_curve"]
            == future["strategies"][strategy_id]["state"]["equity_curve"]
        )


def test_replay_rejects_bad_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        replay_shadow_lab_from_tdx(tdx_dir=tmp_path, start_date="2026-03-10", end_date="2026-03-01")
    with pytest.raises(ValueError):
        replay_shadow_lab_from_tdx(
            tdx_dir=tmp_path,
            start_date="2026-03-01",
            end_date="2026-03-10",
            strategy_ids=["UNKNOWN"],
        )


def test_json_serializable_payloads(tmp_path: Path) -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    state, _summary = run_shadow_lab_day(
        state,
        trade_date="2026-03-02",
        market_context=_make_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[_make_etf_item()],
        stock_candidates=[_make_stock_candidate()],
        bars_today={},
    )
    json.dumps(state)  # must not raise
    tdx_dir = tmp_path / "tdx"
    _build_replay_fixture(tdx_dir)
    dates = _weekdays(60, start="2026-01-05")
    replay = replay_shadow_lab_from_tdx(tdx_dir=tdx_dir, start_date=dates[35], end_date=dates[-1])
    json.dumps(replay)


def test_buy_fill_preserves_order_reason_on_position_even_without_mainline() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    create_order(
        state,
        side="BUY",
        code="561580.SH",
        name="央企红利ETF华泰",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-12-23",
        limit_price=1.35,
        stop_price=1.21,
        reason="策略评分 73.2；站上MA20；5日动量向上；防御属性",
        category="BROAD_INDEX",
        mainline="",
    )
    receipts = settle_pending_orders_for_date(
        state,
        "2026-12-24",
        {"561580.SH": {"open": 1.30, "high": 1.31, "low": 1.29, "close": 1.305}},
    )
    assert receipts[0]["status"] == "FILLED"
    pos = state["positions"]["561580.SH"]
    assert pos["mainline"] == ""
    assert pos["entry_reason"] == "策略评分 73.2；站上MA20；5日动量向上；防御属性"
