"""Tests for deterministic T19 multi-scenario valuation and historical price context."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from trading_system.de.market_feed_contracts import FeedDailyBar
from trading_system.t19_shadow import valuation as valuation_module
from trading_system.t19_shadow.contracts import Gate1EvidencePayload, MarketPriceEvidence
from trading_system.t19_shadow.valuation import (
    ValuationPolicyAnchors,
    compute_historical_price_context,
    compute_multi_scenario_valuation,
    default_history_resolver,
)

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_FLOW_HEADERS = [
    "本报告期",
    "本报告期比上年同期增减",
    "年初至报告期末",
    "年初至报告期末比上年同期增减",
]
_BALANCE_HEADERS = ["本报告期末", "上年度末", "本报告期末比上年度末增减"]
_Q1_HEADERS = ["本报告期", "上年同期", "本报告期比上年同期增减"]


def _cell(value: str, raw: str | None = None) -> dict[str, str]:
    return {"state": "VALUE", "value": value, "raw": value if raw is None else raw}


def _flow_metric(
    *,
    label: str,
    unit: str,
    current: str,
    ytd: str,
    prior: str = "9000000000.00",
) -> dict[str, Any]:
    current_cell = _cell(current)
    ytd_cell = _cell(ytd)
    return {
        "label": label,
        "unit": unit,
        "section": "FLOW",
        "column_headers": list(_FLOW_HEADERS),
        "cells": [current_cell, _cell("10.00%"), ytd_cell, _cell("5.00%")],
        "current": current_cell,
        "prior_or_yoy": _cell("10.00%"),
        "ytd": ytd_cell,
        "ytd_yoy": _cell("5.00%"),
        "page": 2,
        "quote": f"{label} {prior}",
    }


def _q1_metric(*, label: str, unit: str, current: str, prior: str) -> dict[str, Any]:
    current_cell = _cell(current)
    prior_cell = _cell(prior)
    return {
        "label": label,
        "unit": unit,
        "section": "FLOW",
        "column_headers": list(_Q1_HEADERS),
        "cells": [current_cell, prior_cell, _cell("10.00%")],
        "current": current_cell,
        "prior_or_yoy": prior_cell,
        "ytd": None,
        "ytd_yoy": _cell("10.00%"),
        "page": 1,
        "quote": f"{label} {current}",
    }


def _balance_metric(
    *,
    label: str,
    unit: str,
    current: str,
    prior: str,
) -> dict[str, Any]:
    current_cell = _cell(current)
    prior_cell = _cell(prior)
    return {
        "label": label,
        "unit": unit,
        "section": "BALANCE_SHEET",
        "column_headers": list(_BALANCE_HEADERS),
        "cells": [current_cell, prior_cell, _cell("8.03%")],
        "current": current_cell,
        "prior_or_yoy": prior_cell,
        "ytd": None,
        "ytd_yoy": _cell("8.03%"),
        "page": 2,
        "quote": f"{label} {current}",
    }


def _byd_q3_metrics() -> dict[str, dict[str, Any]]:
    return {
        "revenue": _flow_metric(
            label="营业收入",
            unit="元",
            current="221488251000.00",
            ytd="566303672000.00",
        ),
        "net_profit": _flow_metric(
            label="归属于上市公司股东的净利润",
            unit="元",
            current="10019570000.00",
            ytd="22344978000.00",
        ),
        "basic_eps": _flow_metric(
            label="基本每股收益",
            unit="元/股",
            current="1.10",
            ytd="2.45",
            prior="1.0317",
        ),
        "equity": _balance_metric(
            label="归属于上市公司股东的所有者权益",
            unit="元",
            current="266053519000.00",
            prior="246274606000.00",
        ),
    }


def _q1_metrics() -> dict[str, dict[str, Any]]:
    return {
        "net_profit": _q1_metric(
            label="归属于上市公司股东的净利润",
            unit="元",
            current="10000000000.00",
            prior="9000000000.00",
        ),
        "basic_eps": _q1_metric(
            label="基本每股收益",
            unit="元/股",
            current="1.00",
            prior="0.90",
        ),
        "equity": _balance_metric(
            label="归属于上市公司股东的所有者权益",
            unit="元",
            current="50000000000.00",
            prior="45000000000.00",
        ),
    }


def _make_gate1(
    *,
    report_period: str = "2026Q3",
    layout: str = "Q3_FOUR_COL",
    metrics: dict[str, dict[str, Any]] | None = None,
    price: str = "77.15",
    price_date: str = "2026-10-31",
    unaudited: bool = True,
) -> Gate1EvidencePayload:
    return Gate1EvidencePayload(
        symbol="002594.SZ",
        pdf_filename="BYD_2026Q3.pdf",
        pdf_sha256="a" * 64,
        pdf_cas_key="test-cas-key",
        extractor="test_extractor",
        page_count=2,
        security_code="002594",
        security_name="比亚迪",
        announcement_no="2026-045",
        report_period=report_period,
        report_title=f"{report_period} 报告",
        unaudited=unaudited,
        unaudited_quote="□是 否" if unaudited else "是 □否",
        currency="CNY",
        currency_source="explicit",
        layout=layout,
        period_header="本报告期 年初至报告期末",
        metrics=_byd_q3_metrics() if metrics is None else metrics,
        market_price=MarketPriceEvidence(
            symbol="002594.SZ",
            price_cny=price,
            price_date=price_date,
            source="manual_verified_quote",
            observed_at=datetime(2026, 10, 31, 7, 0, tzinfo=UTC),
        ),
        pit_cutoff_at=datetime(2026, 10, 31, 8, 0, tzinfo=UTC),
    )


def _bar(
    trade_date: date,
    close: str,
    *,
    high: str | None = None,
    low: str | None = None,
) -> FeedDailyBar:
    close_decimal = Decimal(close)
    high_decimal = close_decimal if high is None else Decimal(high)
    low_decimal = close_decimal if low is None else Decimal(low)
    return FeedDailyBar(
        symbol="002594.SZ",
        exchange="SZ",
        instrument_type="STOCK",
        trade_date=trade_date,
        market_at=datetime(
            trade_date.year,
            trade_date.month,
            trade_date.day,
            15,
            0,
            tzinfo=_SHANGHAI_TZ,
        ),
        status="TRADED",
        open=close_decimal,
        high=high_decimal,
        low=low_decimal,
        close=close_decimal,
        volume=Decimal("1000"),
        amount=None,
        provider="tencent_kline",
        source_locator="test://kline",
        fetched_at=datetime(
            trade_date.year,
            trade_date.month,
            trade_date.day,
            8,
            0,
            tzinfo=UTC,
        ),
    )


def test_byd_2026_q3_valuation_exact_numbers() -> None:
    payload = compute_multi_scenario_valuation(_make_gate1())

    assert payload.schema_version == "t19.valuation@1"
    assert payload.symbol == "002594.SZ"
    assert payload.reference_price_cny == "77.15"
    assert payload.price_date == "2026-10-31"
    assert payload.price_context.bars_count == 0
    assert payload.price_context.high_52w_cny is None
    assert payload.price_context.ma20_cny is None

    multiples = payload.multiples
    assert multiples.report_period == "2026Q3"
    assert multiples.annualization_factor == "1.3333"
    assert "4/3" in multiples.annualization_method
    assert multiples.implied_total_shares == "9120399183.67"
    assert multiples.implied_market_cap_cny == "703638797020.41"
    assert multiples.annualized_net_profit_cny == "29793304000.00"
    assert multiples.reported_equity_cny == "266053519000.00"
    assert multiples.bvps_cny == "29.17"
    assert multiples.estimated_annualized_pe == "23.62"
    assert multiples.reported_pb == "2.64"

    scenarios = {scenario.name: scenario for scenario in payload.scenarios}
    assert tuple(scenarios) == ("BEAR", "BASE", "BULL")
    assert scenarios["BEAR"].implied_price_cny == "41.02"
    assert scenarios["BEAR"].upside_pct == "-46.83"
    assert scenarios["BEAR"].margin_of_safety_pct == "-88.07"
    assert scenarios["BASE"].implied_price_cny == "57.03"
    assert scenarios["BASE"].upside_pct == "-26.08"
    assert scenarios["BASE"].margin_of_safety_pct == "-35.28"
    assert scenarios["BULL"].implied_price_cny == "78.13"
    assert scenarios["BULL"].upside_pct == "1.26"
    assert scenarios["BULL"].margin_of_safety_pct == "1.25"
    assert Decimal(scenarios["BEAR"].target_pe) == Decimal("12.0")
    assert Decimal(scenarios["BASE"].target_pe) == Decimal("16.0")
    assert Decimal(scenarios["BULL"].target_pe) == Decimal("22.0")
    assert Decimal(scenarios["BEAR"].target_pb) == Decimal("1.5")
    assert Decimal(scenarios["BASE"].target_pb) == Decimal("2.2")
    assert Decimal(scenarios["BULL"].target_pb) == Decimal("3.0")
    assert "加权" in scenarios["BASE"].basis

    assert payload.valuation_zone == "EXPENSIVE"
    assert payload.safety_margin_vs_base_pct == "-35.28"
    assert "季度年化未做季节性调整" in payload.data_caveats
    assert "总股本由归母净利/基本每股收益反推" in payload.data_caveats
    assert "财报未经审计" in payload.data_caveats


def test_valuation_zone_fair_when_base_is_within_thresholds() -> None:
    payload = compute_multi_scenario_valuation(
        _make_gate1(),
        anchors=ValuationPolicyAnchors(expensive_premium_pct=Decimal("30.00")),
    )
    assert payload.valuation_zone == "FAIR"
    assert payload.safety_margin_vs_base_pct == "-35.28"


def test_q1_three_column_layout_uses_current_column_and_factor_four() -> None:
    gate1 = _make_gate1(
        report_period="2026Q1",
        layout="Q1_THREE_COL",
        metrics=_q1_metrics(),
        price="20.00",
        price_date="2026-04-30",
    )
    payload = compute_multi_scenario_valuation(gate1)

    assert payload.multiples.annualization_factor == "4"
    assert payload.multiples.implied_total_shares == "10000000000.00"
    assert payload.multiples.implied_market_cap_cny == "200000000000.00"
    assert payload.multiples.annualized_net_profit_cny == "40000000000.00"
    assert payload.multiples.bvps_cny == "5.00"
    assert payload.multiples.estimated_annualized_pe == "5.00"
    assert payload.multiples.reported_pb == "4.00"

    scenarios = {scenario.name: scenario for scenario in payload.scenarios}
    assert scenarios["BEAR"].implied_price_cny == "31.80"
    assert scenarios["BEAR"].upside_pct == "59.00"
    assert scenarios["BEAR"].margin_of_safety_pct == "37.11"
    assert scenarios["BASE"].implied_price_cny == "42.80"
    assert scenarios["BASE"].upside_pct == "114.00"
    assert scenarios["BASE"].margin_of_safety_pct == "53.27"
    assert scenarios["BULL"].implied_price_cny == "58.80"
    assert scenarios["BULL"].upside_pct == "194.00"
    assert scenarios["BULL"].margin_of_safety_pct == "65.99"
    assert payload.valuation_zone == "UNDERVALUED"
    assert payload.safety_margin_vs_base_pct == "53.27"


def test_loss_making_company_falls_back_to_pb_only() -> None:
    metrics = {
        "net_profit": _flow_metric(
            label="归属于上市公司股东的净利润",
            unit="元",
            current="-300000000.00",
            ytd="-1000000000.00",
        ),
        "basic_eps": _flow_metric(
            label="基本每股收益",
            unit="元/股",
            current="-0.15",
            ytd="-0.50",
            prior="-0.10",
        ),
        "equity": _balance_metric(
            label="归属于上市公司股东的所有者权益",
            unit="元",
            current="20000000000.00",
            prior="19000000000.00",
        ),
    }
    gate1 = _make_gate1(metrics=metrics, price="8.00")
    payload = compute_multi_scenario_valuation(gate1)

    assert payload.multiples.implied_total_shares == "2000000000.00"
    assert payload.multiples.implied_market_cap_cny == "16000000000.00"
    assert payload.multiples.annualized_net_profit_cny == "-1333333333.33"
    assert payload.multiples.estimated_annualized_pe is None
    assert payload.multiples.reported_pb == "0.80"
    assert payload.multiples.bvps_cny == "10.00"

    scenarios = {scenario.name: scenario for scenario in payload.scenarios}
    assert scenarios["BEAR"].implied_price_cny == "15.00"
    assert scenarios["BASE"].implied_price_cny == "22.00"
    assert scenarios["BULL"].implied_price_cny == "30.00"
    assert all(scenario.basis == "PE 不可用，回退纯 PB 估值" for scenario in payload.scenarios)
    assert payload.valuation_zone == "UNDERVALUED"
    assert any("归母净利润非正" in caveat and "PB" in caveat for caveat in payload.data_caveats)


def test_missing_eps_and_equity_is_indeterminate() -> None:
    metrics = {
        "net_profit": _flow_metric(
            label="归属于上市公司股东的净利润",
            unit="元",
            current="10000000000.00",
            ytd="20000000000.00",
        ),
    }
    gate1 = _make_gate1(metrics=metrics, price="10.00")
    payload = compute_multi_scenario_valuation(gate1)

    assert payload.multiples.implied_total_shares is None
    assert payload.multiples.implied_market_cap_cny is None
    assert payload.multiples.bvps_cny is None
    assert payload.multiples.estimated_annualized_pe is None
    assert payload.multiples.reported_pb is None
    assert all(scenario.implied_price_cny is None for scenario in payload.scenarios)
    assert all(scenario.upside_pct is None for scenario in payload.scenarios)
    assert all(scenario.margin_of_safety_pct is None for scenario in payload.scenarios)
    assert payload.valuation_zone == "INDETERMINATE"
    assert payload.safety_margin_vs_base_pct is None
    assert "缺少基本每股收益" in payload.data_caveats
    assert "缺少归母权益，PB 不可用" in payload.data_caveats
    assert "PE 与 PB 均不可用，估值区间为 INDETERMINATE" in payload.data_caveats


def test_legacy_metrics_without_cells_or_column_headers() -> None:
    metrics: dict[str, dict[str, Any]] = {
        "net_profit": {
            "current": "10019570000.00",
            "ytd": {"value": "22344978000.00", "raw": "22,344,978,000.00"},
        },
        "basic_eps": {"current": "1.10", "ytd": "2.45"},
        "equity": {"current": {"value": "266053519000.00"}},
    }
    gate1 = _make_gate1(metrics=metrics)
    payload = compute_multi_scenario_valuation(gate1)

    assert payload.multiples.annualization_factor == "1.3333"
    assert payload.multiples.implied_total_shares == "9120399183.67"
    assert payload.multiples.implied_market_cap_cny == "703638797020.41"
    assert payload.multiples.annualized_net_profit_cny == "29793304000.00"
    assert payload.multiples.bvps_cny == "29.17"
    assert payload.multiples.estimated_annualized_pe == "23.62"
    assert payload.multiples.reported_pb == "2.64"
    scenarios = {scenario.name: scenario for scenario in payload.scenarios}
    assert scenarios["BASE"].implied_price_cny == "57.03"
    assert payload.valuation_zone == "EXPENSIVE"


def test_pit_filtering_excludes_future_bars_and_deduplicates_dates() -> None:
    start = date(2026, 6, 1)
    dates = [start + timedelta(days=index) for index in range(20)]
    as_of_date = dates[-1]
    bars = [
        _bar(
            trade_date,
            str(10 + index),
            high=str(11 + index),
            low=str(9 + index),
        )
        for index, trade_date in enumerate(dates)
    ]
    bars.reverse()
    bars.append(_bar(dates[5], "15.00", high="16.00", low="14.00"))
    future_one = _bar(as_of_date + timedelta(days=1), "999.00", high="1000.00", low="998.00")
    future_two = _bar(as_of_date + timedelta(days=2), "888.00", high="900.00", low="800.00")
    bars.extend([future_one, future_two])

    context = compute_historical_price_context(
        bars,
        Decimal("19.50"),
        as_of_date,
        source="test_history",
    )

    assert context.bars_count == 20
    assert context.pit_filtered_count == 2
    assert context.lookback_start_date == dates[0].isoformat()
    assert context.lookback_end_date == as_of_date.isoformat()
    assert context.high_52w_cny == "30.00"
    assert context.low_52w_cny == "9.00"
    assert context.price_percentile_52w == "50.00"
    assert context.drawdown_from_high_pct == "-35.00"
    assert context.ma20_cny == "19.50"
    assert context.ma60_cny is None
    assert context.ma250_cny is None
    assert context.source == "test_history"

    gate1 = _make_gate1(
        report_period="2026Q3",
        price="19.50",
        price_date=as_of_date.isoformat(),
    )
    payload = compute_multi_scenario_valuation(
        gate1,
        bars,
        history_source="test_history",
    )
    assert payload.price_context.pit_filtered_count == 2
    assert payload.price_context.high_52w_cny == "30.00"
    assert payload.price_context.ma20_cny == "19.50"

    empty = compute_historical_price_context([], Decimal("19.50"), as_of_date, source="none")
    assert empty.bars_count == 0
    assert empty.lookback_start_date is None
    assert empty.lookback_end_date is None
    assert empty.high_52w_cny is None
    assert empty.low_52w_cny is None
    assert empty.price_percentile_52w is None
    assert empty.drawdown_from_high_pct is None
    assert empty.ma20_cny is None
    assert empty.ma60_cny is None
    assert empty.ma250_cny is None
    assert empty.pit_filtered_count == 0


def test_default_history_resolver_degrades_offline_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, date] = {}

    class _OfflineAdapter:
        def fetch_daily_bars(
            self,
            symbol: str,
            start_date: date,
            end_date: date,
        ) -> tuple[tuple[FeedDailyBar, ...], bytes]:
            captured["start"] = start_date
            captured["end"] = end_date
            raise RuntimeError(f"offline:{symbol}")

    monkeypatch.setattr(valuation_module, "TencentDailyAdapter", _OfflineAdapter)
    bars, source = default_history_resolver("002594.SZ", date(2026, 6, 20))

    assert bars == ()
    assert source == "unavailable:RuntimeError"
    assert captured["end"] == date(2026, 6, 20)
    assert (captured["end"] - captured["start"]).days == 400
