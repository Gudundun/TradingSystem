"""Unit tests for the V2 on-demand F10 / supply risk / diag_v2.0 engine."""

from __future__ import annotations

import gzip
import json
import sqlite3
import urllib.error
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any, cast

import pytest

from trading_system.screening.ch4_screening import load_pit_facts
from trading_system.stock_diagnosis import (
    EM2016_TO_TDX30_V1,
    ENGINE_VERSION,
    PILOT_SUPPLY_INDUSTRIES,
    SCHEMA_VERSION,
    TDX30_INDUSTRIES,
    DiagnosisInputBundle,
    EastmoneyF10Fetcher,
    StockF10Cache,
    compare_diagnosis_dicts,
    evaluate_ondemand_fundamentals,
    evaluate_supply_risks,
    map_em2016_to_tdx30,
    run_stock_diagnosis,
    to_emweb_code,
    to_secucode,
    top_main_products,
)


# --------------------------------------------------------------------------- #
# Mock Eastmoney HTTP transport
# --------------------------------------------------------------------------- #
def _dc_payload(
    rows: list[dict[str, Any]] | None,
    *,
    code: int = 0,
    message: str = "ok",
) -> bytes:
    payload: dict[str, Any] = {
        "result": {"data": rows} if rows is not None else None,
        "success": code == 0,
        "code": code,
        "message": message,
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class _MockEastmoneyHttp:
    """Deterministic URL router standing in for Eastmoney endpoints."""

    def __init__(
        self,
        *,
        em2016: str = "白酒",
        industry_csrc1: str = "酒、饮料和精制茶制造业",
        is_bank: bool = False,
        gzip_emweb: bool = True,
        unlock_code: int = 0,
        forecast_code: int = 0,
    ) -> None:
        self.em2016 = em2016
        self.industry_csrc1 = industry_csrc1
        self.is_bank = is_bank
        self.gzip_emweb = gzip_emweb
        self.unlock_code = unlock_code
        self.forecast_code = forecast_code
        self.urls: list[str] = []

    def __call__(self, url: str, timeout_s: float) -> bytes:
        del timeout_s
        self.urls.append(url)
        if "RPT_F10_BASIC_ORGINFO" in url:
            return _dc_payload(
                [
                    {
                        "ORG_NAME": "测试股份有限公司",
                        "EM2016": self.em2016,
                        "INDUSTRYCSRC1": self.industry_csrc1,
                        "MAIN_BUSINESS": "高端装备与核心材料研发、生产和销售",
                        "BUSINESS_SCOPE": "技术开发、制造、销售",
                        "ORG_PROFILE": "公司简介示例",
                        "PROVINCE": "广东",
                        "REG_CAPITAL": 1000000000,
                        "LISTING_DATE": "2010-05-18 00:00:00",
                    }
                ]
            )
        if "RPT_F10_FINANCE_MAINFINADATA" in url:
            if "NONPERLOAN" in url:
                return _dc_payload(
                    [
                        {
                            "SECUCODE": "600036.SH",
                            "REPORT_DATE": "2025-09-30 00:00:00",
                            "NOTICE_DATE": "2025-10-30 00:00:00",
                            "NONPERLOAN": 0.95,
                            "NON_PERFORMING_LOAN": 0.95,
                            "BLDKBBL": 430.0,
                            "LOAN_PROVISION_RATIO": 4.1,
                            "NET_INTEREST_MARGIN": 2.1,
                            "NET_INTEREST_SPREAD": 1.9,
                            "HXYJBCZL": 11.2,
                            "FIRST_ADEQUACY_RATIO": 13.0,
                            "NEWCAPITALADER": 15.0,
                            "LTDRR": 78.0,
                        }
                    ]
                )
            return _dc_payload(
                [
                    {
                        "SECUCODE": "600519.SH",
                        "SECURITY_NAME_ABBR": "测试白酒",
                        "REPORT_DATE": "2025-09-30 00:00:00",
                        "REPORT_TYPE": "3",
                        "REPORT_DATE_NAME": "2025三季报",
                        "NOTICE_DATE": "2025-10-30 00:00:00",
                        "UPDATE_DATE": "2025-10-30 00:00:00",
                        "TOTALOPERATEREVE": 1400000000,
                        "PARENTNETPROFIT": 300000000,
                        "KCFJCXSYJLR": 290000000,
                        "EPSJB": 3.0,
                        "BPS": 20.0,
                        "ROEJQ": 13.5,
                        "XSMLL": 36.0,
                        "ZCFZL": 31.0,
                        "MGJYXJJE": 3.3,
                        "TOTAL_SHARE": 100000000,
                        "TOTALOPERATEREVETZ": 16.0,
                        "PARENTNETPROFITTZ": 15.0,
                        "KCFJCXSYJLRTZ": 15.0,
                    }
                ]
            )
        if "GBALANCE" in url or "BBALANCE" in url:
            return _dc_payload(
                [
                    {
                        "REPORT_DATE": "2025-09-30",
                        "REPORT_TYPE": "3",
                        "NOTICE_DATE": "2025-10-30",
                        "GOODWILL": 10000000,
                        "TOTAL_ASSETS": 1000000000,
                        "TOTAL_LIABILITIES": 310000000,
                        "TOTAL_PARENT_EQUITY": 690000000,
                        "TOTAL_EQUITY": 690000000,
                        "MONETARYFUNDS": 200000000,
                        "INVENTORY": 150000000,
                        "NOTE_ACCOUNTS_RECE": 120000000,
                        "LOAN_ADVANCE": 500000000,
                        "ACCEPT_DEPOSIT": 700000000,
                    }
                ]
            )
        if "GINCOME" in url or "BINCOME" in url:
            return _dc_payload(
                [
                    {
                        "REPORT_DATE": "2025-09-30",
                        "REPORT_TYPE": "3",
                        "NOTICE_DATE": "2025-10-30",
                        "OPERATE_INCOME": 1400000000,
                        "TOTAL_OPERATE_INCOME": 1400000000,
                        "OPERATE_COST": 900000000,
                        "INTEREST_NI": 60000000,
                        "FEE_COMMISSION_NI": 20000000,
                        "PARENT_NETPROFIT": 300000000,
                        "NETPROFIT": 310000000,
                        "BASIC_EPS": 3.0,
                    }
                ]
            )
        if "GCASHFLOW" in url or "BCASHFLOW" in url:
            return _dc_payload(
                [
                    {
                        "REPORT_DATE": "2025-09-30",
                        "REPORT_TYPE": "3",
                        "NOTICE_DATE": "2025-10-30",
                        "NETCASH_OPERATE": 330000000,
                        "NETCASH_INVEST": -100000000,
                        "NETCASH_FINANCE": 50000000,
                        "END_CCE": 400000000,
                        "CONSTRUCT_LONG_ASSET": 80000000,
                    }
                ]
            )
        if "PageAjax" in url:
            payload = {
                "zygcfx": [
                    {
                        "REPORT_DATE": "2025-06-30",
                        "MAINOP_TYPE": "按产品分类",
                        "ITEM_NAME": "高端装备",
                        "MAIN_BUSINESS_INCOME": 800000000,
                        "MBI_RATIO": 57.1,
                        "GROSS_RPOFIT_RATIO": 40.0,
                        "RANK": 1,
                    },
                    {
                        "REPORT_DATE": "2025-06-30",
                        "MAINOP_TYPE": "按产品分类",
                        "ITEM_NAME": "核心材料",
                        "MAIN_BUSINESS_INCOME": 600000000,
                        "MBI_RATIO": 42.9,
                        "GROSS_RPOFIT_RATIO": 32.0,
                        "RANK": 2,
                    },
                ],
                "jyps": [
                    {
                        "REPORT_DATE": "2025-06-30",
                        "BUSINESS_REVIEW": "主营业务稳步增长，产能利用率提升。",
                    }
                ],
            }
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            return gzip.compress(raw) if self.gzip_emweb else raw
        if "RPT_LIFT_STAGE" in url:
            if self.unlock_code != 0:
                return _dc_payload(None, code=self.unlock_code, message="EMPTY_OR_SCHEMA")
            return _dc_payload(
                [
                    {
                        "FREE_DATE": "2026-04-01 00:00:00",
                        "TOTALSHARES_RATIO": 8.0,
                        "FREE_RATIO": 12.0,
                        "LIFT_NUM": 1000000,
                        "HOLDER_NAME": "控股股东",
                    }
                ]
            )
        if "RPT_SHARE_HOLDER_INCREASE" in url:
            return _dc_payload(
                [
                    {
                        "NOTICE_DATE": "2026-03-01 00:00:00",
                        "DIRECTION": "减持",
                        "HOLDER_NAME": "某股东",
                        "CHANGE_SHARES": 100000,
                        "CHANGE_RATIO": 2.5,
                    }
                ]
            )
        if "RPT_CSDC_LIST" in url:
            return _dc_payload(
                [{"TRADE_DATE": "2026-03-15", "PLEDGE_RATIO": 55.0, "PLEDGE_SHARES": 5000000}]
            )
        if "RPT_PUBLIC_OP_NEWPREDICT" in url:
            if self.forecast_code != 0:
                return _dc_payload(None, code=self.forecast_code, message="SCHEMA_ERROR")
            return _dc_payload(
                [
                    {
                        "NOTICE_DATE": "2026-03-10",
                        "REPORT_DATE": "2026-03-31",
                        "FORECAST_TYPE": "首亏",
                        "PREDICT_CONTENT": "预计首亏",
                    }
                ]
            )
        raise AssertionError(f"unexpected URL: {url}")


def _fetch_bundle(
    code: str = "600519",
    *,
    em2016: str = "白酒",
    industry_csrc1: str = "酒、饮料和精制茶制造业",
    is_bank: bool = False,
    gzip_emweb: bool = True,
    unlock_code: int = 0,
    forecast_code: int = 0,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    mock = _MockEastmoneyHttp(
        em2016=em2016,
        industry_csrc1=industry_csrc1,
        is_bank=is_bank,
        gzip_emweb=gzip_emweb,
        unlock_code=unlock_code,
        forecast_code=forecast_code,
    )
    fetcher = EastmoneyF10Fetcher(
        http_get=mock,
        min_interval_s=0.0,
        sleep_fn=lambda _seconds: None,
    )
    bundle = fetcher.fetch(code, now=now or datetime(2026, 3, 20, 10, 0, tzinfo=UTC))
    return bundle, mock.urls


# --------------------------------------------------------------------------- #
# 1. f10_fetcher
# --------------------------------------------------------------------------- #
def test_code_conversion_and_industry_mapping() -> None:
    assert to_secucode("600519") == "600519.SH"
    assert to_secucode("688981") == "688981.SH"
    assert to_secucode("002371") == "002371.SZ"
    assert to_secucode("300750") == "300750.SZ"
    assert to_secucode("830799") == "830799.BJ"
    assert to_secucode("920001") == "920001.BJ"
    assert to_secucode("12345") is None
    assert to_emweb_code("600519") == "SH600519"
    assert to_emweb_code("002371") == "SZ002371"
    assert to_emweb_code("920001") == "BJ920001"

    assert set(EM2016_TO_TDX30_V1.values()) <= set(TDX30_INDUSTRIES)
    assert len(TDX30_INDUSTRIES) == 30
    assert map_em2016_to_tdx30("半导体") == ("电子", "半导体")
    assert map_em2016_to_tdx30("集成电路") == ("电子", "半导体")
    assert map_em2016_to_tdx30("通信设备") == ("通信", "通信")
    assert map_em2016_to_tdx30("化学制品") == ("化工", "化工")
    assert map_em2016_to_tdx30("银行") == ("银行", "银行")
    assert map_em2016_to_tdx30("白酒") == ("食品饮料", None)
    assert map_em2016_to_tdx30("证券") == ("非银金融", None)
    assert map_em2016_to_tdx30("未知神秘行业") == (None, None)
    assert map_em2016_to_tdx30(None) == (None, None)
    assert set(PILOT_SUPPLY_INDUSTRIES) == {"通信", "半导体", "化工", "银行"}


def test_fetcher_non_financial_templates_and_whitelist() -> None:
    bundle, urls = _fetch_bundle("600519")
    assert bundle["secucode"] == "600519.SH"
    assert bundle["emweb_code"] == "SH600519"
    assert bundle["is_bank"] is False
    assert bundle["observed_at"] == "2026-03-20"
    statuses = bundle["endpoint_status"]
    for endpoint in (
        "company_profile",
        "main_indicators",
        "balance_sheet",
        "income_statement",
        "cashflow_statement",
        "main_business",
        "unlocks",
        "holder_changes",
        "pledges",
        "forecasts",
    ):
        assert statuses[endpoint]["status"] == "OK", endpoint
    assert statuses["bank_indicators"]["status"] == "SKIPPED_NOT_BANK"

    profile = bundle["company_profile"]
    assert profile["em2016"] == "白酒"
    assert profile["tdx30_industry"] == "食品饮料"
    assert profile["pilot_supply_industry"] is None
    assert profile["listing_date"] == "2010-05-18"
    assert profile["is_bank"] is False

    main_row = bundle["main_indicators"][0]
    assert main_row["report_date"] == "2025-09-30"
    assert main_row["notice_date"] == "2025-10-30"
    assert main_row["report_type"] == "三季报"
    assert main_row["revenue_yoy"] == pytest.approx(0.16)
    assert main_row["net_profit_adjusted_yoy"] == pytest.approx(0.15)
    assert main_row["net_profit_adjusted"] == pytest.approx(290000000.0)
    assert main_row["total_shares"] == pytest.approx(100000000.0)

    assert bundle["balance_sheet"][0]["goodwill"] == pytest.approx(10000000.0)
    assert bundle["income_statement"][0]["operating_revenue"] == pytest.approx(1400000000.0)
    assert bundle["cashflow_statement"][0]["operating_cashflow"] == pytest.approx(330000000.0)

    # emweb gzip auto-decompressed
    main_business = bundle["main_business"]
    assert len(main_business["items"]) == 2
    assert main_business["items"][0]["item_name"] == "高端装备"
    assert main_business["latest_commentary_text"] == "主营业务稳步增长，产能利用率提升。"
    top = top_main_products(main_business, limit=1)
    assert len(top) == 1
    assert top[0]["item_name"] == "高端装备"
    assert top[0]["ratio"] == pytest.approx(57.1)

    # standard_facts compatible with IDEA-001 accounts
    facts = {(row["standard_account"], row["report_date"]): row for row in bundle["standard_facts"]}
    assert facts[("net_profit_adjusted", "2025-09-30")]["status"] == "MAPPED"
    assert facts[("net_profit_adjusted", "2025-09-30")]["value_text"] == "290000000.0"
    assert ("total_assets", "2025-09-30") in facts
    assert ("operating_revenue", "2025-09-30") in facts
    assert ("operating_cashflow", "2025-09-30") in facts

    supply = bundle["supply_events"]
    assert supply["unlocks"]["pit_mode"] == "PIT_LIMITED_NO_ANNOUNCE_DATE"
    assert supply["holder_changes"]["pit_mode"] == "PIT_STRICT_NOTICE_DATE"
    assert supply["pledges"]["pit_mode"] == "PIT_LIMITED_NO_ANNOUNCE_DATE"
    assert supply["forecasts"]["pit_mode"] == "PIT_STRICT_NOTICE_DATE"
    assert supply["holder_changes"]["rows"][0]["notice_date"] == "2026-03-01"
    assert supply["unlocks"]["rows"][0]["free_date"] == "2026-04-01"
    assert supply["pledges"]["rows"][0]["trade_date"] == "2026-03-15"
    assert supply["forecasts"]["rows"][0]["forecast_type"] == "首亏"

    # Template and sty whitelist assertions
    balance_urls = [u for u in urls if "BALANCE" in u]
    income_urls = [u for u in urls if "INCOME" in u]
    assert balance_urls and all("GBALANCE" in u for u in balance_urls)
    assert all("TOTAL_SHARE" not in u for u in balance_urls)
    assert income_urls and all("GINCOME" in u for u in income_urls)
    assert all("KCFJCXSYJLR" not in u for u in income_urls)
    assert any("GCASHFLOW" in u for u in urls)
    main_url = next(u for u in urls if "MAINFINADATA" in u and "NONPERLOAN" not in u)
    assert "KCFJCXSYJLR" in main_url
    assert "TOTAL_SHARE" in main_url
    assert not any("BBALANCE" in u or "BINCOME" in u or "BCASHFLOW" in u for u in urls)


def test_fetcher_bank_template_switches_to_bank_statements() -> None:
    bundle, urls = _fetch_bundle(
        "600036",
        em2016="银行",
        industry_csrc1="货币金融服务",
        is_bank=True,
    )
    assert bundle["secucode"] == "600036.SH"
    assert bundle["is_bank"] is True
    assert bundle["company_profile"]["is_bank"] is True
    assert bundle["company_profile"]["tdx30_industry"] == "银行"
    assert bundle["company_profile"]["pilot_supply_industry"] == "银行"
    assert bundle["endpoint_status"]["bank_indicators"]["status"] == "OK"
    assert len(bundle["bank_indicators"]) == 1
    bank_row = bundle["bank_indicators"][0]
    assert bank_row["non_performing_loan_ratio"] == pytest.approx(0.95)
    assert bank_row["provision_coverage_ratio"] == pytest.approx(430.0)
    assert bank_row["core_tier1_capital_ratio"] == pytest.approx(11.2)
    assert bank_row["net_interest_margin"] == pytest.approx(2.1)

    assert any("BBALANCE" in u for u in urls)
    assert any("BINCOME" in u for u in urls)
    assert any("BCASHFLOW" in u for u in urls)
    assert not any(("GBALANCE" in u or "GINCOME" in u or "GCASHFLOW" in u) for u in urls)
    bank_sty_url = next(u for u in urls if "MAINFINADATA" in u and "NONPERLOAN" in u)
    assert "HXYJBCZL" in bank_sty_url
    assert "BLDKBBL" in bank_sty_url


def test_fetcher_business_codes_9201_empty_and_9501_schema_error() -> None:
    bundle, urls = _fetch_bundle("600519", unlock_code=9201, forecast_code=9501)
    statuses = bundle["endpoint_status"]
    assert statuses["unlocks"]["status"] == "EMPTY"
    assert statuses["unlocks"]["business_code"] == 9201
    assert bundle["supply_events"]["unlocks"]["rows"] == []
    assert bundle["supply_events"]["unlocks"]["endpoint_status"] == "EMPTY"

    assert statuses["forecasts"]["status"] == "SCHEMA_ERROR"
    assert statuses["forecasts"]["business_code"] == 9501
    assert bundle["supply_events"]["forecasts"]["rows"] == []
    assert bundle["supply_events"]["forecasts"]["endpoint_status"] == "SCHEMA_ERROR"
    # 9501 is never retried
    assert sum(1 for u in urls if "RPT_PUBLIC_OP_NEWPREDICT" in u) == 1
    assert any("forecasts SCHEMA_ERROR" in warning for warning in bundle["warnings"])


def test_fetcher_retries_429_with_backoff() -> None:
    mock = _MockEastmoneyHttp()
    calls = {"count": 0}
    sleeps: list[float] = []

    def flaky_get(url: str, timeout_s: float) -> bytes:
        calls["count"] += 1
        if calls["count"] == 1:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", Message(), None)
        return mock(url, timeout_s)

    fetcher = EastmoneyF10Fetcher(
        http_get=flaky_get,
        min_interval_s=0.0,
        max_retries=1,
        backoff_base_s=0.25,
        sleep_fn=sleeps.append,
    )
    bundle = fetcher.fetch("600519", now=datetime(2026, 3, 20, 10, 0, tzinfo=UTC))
    assert bundle["endpoint_status"]["company_profile"]["status"] == "OK"
    assert sleeps == [0.25]
    assert calls["count"] >= 2


# --------------------------------------------------------------------------- #
# 2. f10_cache
# --------------------------------------------------------------------------- #
class _StubFetcher(EastmoneyF10Fetcher):
    def __init__(self, bundle: dict[str, Any]) -> None:
        super().__init__(http_get=lambda _url, _timeout: b"{}", min_interval_s=0.0)
        self.bundle = bundle
        self.calls = 0

    def fetch(self, code: str, *, now: datetime | None = None) -> dict[str, Any]:
        del code, now
        self.calls += 1
        return cast(dict[str, Any], json.loads(json.dumps(self.bundle, ensure_ascii=False)))


def test_cache_write_read_ttl_and_standard_facts_compat(tmp_path: Path) -> None:
    bundle, _urls = _fetch_bundle("600519")
    db_path = tmp_path / "f10_cache.sqlite"
    now_holder = [datetime(2026, 3, 20, 12, 0, tzinfo=UTC)]
    cache = StockF10Cache(db_path, now_fn=lambda: now_holder[0])
    cache.save_bundle(bundle)

    conn = sqlite3.connect(str(db_path))
    try:
        for table in (
            "raw_rows",
            "standard_facts",
            "company_profile",
            "main_business",
            "supply_events",
            "fetch_meta",
        ):
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert count > 0, table
        # IDEA-001 compatible standard_facts query works against the cache DB
        conn.row_factory = sqlite3.Row
        pit_facts = load_pit_facts(conn, "600519.SH", "2026-01-01")
        assert "2025-09-30" in pit_facts
        assert pit_facts["2025-09-30"]["net_profit_adjusted"] is not None
        assert float(pit_facts["2025-09-30"]["net_profit_adjusted"]) == pytest.approx(290000000.0)
    finally:
        conn.close()

    cached = cache.get_cached_bundle("600519")
    assert cached is not None
    assert cached["cache_status"] == "REUSED"
    assert cached["secucode"] == "600519.SH"
    assert len(cached["main_indicators"]) == 1
    assert cached["company_profile"]["em2016"] == "白酒"
    assert cached["main_business"]["items"][0]["item_name"] == "高端装备"
    assert len(cached["standard_facts"]) == len(bundle["standard_facts"])
    assert cached["supply_events"]["unlocks"]["pit_mode"] == "PIT_LIMITED_NO_ANNOUNCE_DATE"

    # 25 hours later: financial/supply TTL (24h) expired even though profile TTL (7d) holds
    now_holder[0] = datetime(2026, 3, 21, 13, 0, tzinfo=UTC)
    assert cache.get_cached_bundle("600519") is None
    cache.close()


def test_cache_get_or_fetch_reuse_refresh_and_offline_miss(tmp_path: Path) -> None:
    bundle, _urls = _fetch_bundle("600519")
    db_path = tmp_path / "cache.sqlite"
    now_holder = [datetime(2026, 3, 20, 12, 0, tzinfo=UTC)]
    cache = StockF10Cache(db_path, now_fn=lambda: now_holder[0])
    stub = _StubFetcher(bundle)

    first = cache.get_or_fetch("600519", fetcher=stub)
    assert first["cache_status"] == "FETCHED"
    assert stub.calls == 1

    second = cache.get_or_fetch("600519", fetcher=stub)
    assert second["cache_status"] == "REUSED"
    assert stub.calls == 1

    forced = cache.get_or_fetch("600519", force_refresh=True, fetcher=stub)
    assert forced["cache_status"] == "FETCHED"
    assert stub.calls == 2

    now_holder[0] = datetime(2026, 3, 21, 13, 0, tzinfo=UTC)
    expired = cache.get_or_fetch("600519", fetcher=stub)
    assert expired["cache_status"] == "FETCHED"
    assert stub.calls == 3

    empty_cache = StockF10Cache(tmp_path / "empty.sqlite")
    offline = empty_cache.get_or_fetch("600519", allow_network=False)
    assert offline["cache_status"] == "OFFLINE_CACHE_MISS"
    assert offline["company_profile"] is None
    assert offline["main_indicators"] == []
    assert offline["endpoint_status"]["company_profile"]["status"] == "OFFLINE_CACHE_MISS"
    assert offline["supply_events"]["unlocks"]["endpoint_status"] == "OFFLINE_CACHE_MISS"
    cache.close()
    empty_cache.close()


# --------------------------------------------------------------------------- #
# 3. v2_evaluators
# --------------------------------------------------------------------------- #
def _main_row(
    report_date: str,
    report_type: str,
    notice_date: str | None,
    *,
    parent_np: float,
    adjusted: float,
    eps: float,
    bps: float,
    roe: float = 13.0,
    gross: float = 35.0,
    debt: float = 30.0,
    cash_ps: float = 3.3,
    revenue: float = 1400.0,
    rev_yoy: float = 0.15,
    parent_yoy: float = 0.15,
    adj_yoy: float = 0.15,
    shares: float = 100.0,
) -> dict[str, Any]:
    return {
        "report_date": report_date,
        "report_type": report_type,
        "notice_date": notice_date,
        "revenue": revenue,
        "revenue_yoy": rev_yoy,
        "parent_net_profit": parent_np,
        "parent_net_profit_yoy": parent_yoy,
        "net_profit_adjusted": adjusted,
        "net_profit_adjusted_yoy": adj_yoy,
        "eps_basic": eps,
        "bps": bps,
        "roe_weighted": roe,
        "gross_margin": gross,
        "debt_ratio": debt,
        "cash_per_share": cash_ps,
        "total_shares": shares,
    }


def _balance_row(
    report_date: str,
    notice_date: str | None,
    *,
    goodwill: float | None,
    total_assets: float = 1000.0,
    total_liabilities: float = 310.0,
    equity_parent: float = 690.0,
    equity_total: float = 690.0,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "report_date": report_date,
        "notice_date": notice_date,
        "total_assets": total_assets,
        "total_liabilities": total_liabilities,
        "equity_parent": equity_parent,
        "equity_total": equity_total,
    }
    if goodwill is not None:
        row["goodwill"] = goodwill
    return row


def _healthy_bundle(
    *,
    as_of_date: str,
    observed_at: str | None = None,
    em2016: str = "半导体",
) -> dict[str, Any]:
    observed = observed_at if observed_at is not None else as_of_date
    return {
        "schema": "stock.diagnosis.f10_bundle@1",
        "code": "002371",
        "secucode": "002371.SZ",
        "fetched_at": f"{observed}T10:00:00+00:00",
        "observed_at": observed,
        "is_bank": False,
        "company_profile": {
            "em2016": em2016,
            "industry_csrc1": "专用设备制造业",
            "main_business": "半导体装备研发制造",
            "province": "北京",
            "listing_date": "2010-03-16",
            "is_bank": False,
        },
        "main_business": {
            "items": [
                {
                    "report_date": "2025-06-30",
                    "mainop_type": "按产品分类",
                    "item_name": "半导体装备",
                    "income": 800.0,
                    "ratio": 60.0,
                    "gross_profit_ratio": 42.0,
                    "rank": 1,
                }
            ],
            "latest_commentary": None,
            "latest_commentary_text": "装备订单增长。",
        },
        "main_indicators": [
            _main_row(
                "2024-09-30",
                "三季报",
                "2024-10-30",
                parent_np=280.0,
                adjusted=260.0,
                eps=2.8,
                bps=18.0,
            ),
            _main_row(
                "2024-12-31",
                "年报",
                "2025-04-20",
                parent_np=320.0,
                adjusted=300.0,
                eps=3.2,
                bps=19.0,
            ),
            _main_row(
                "2025-09-30",
                "三季报",
                "2025-10-30",
                parent_np=300.0,
                adjusted=290.0,
                eps=3.0,
                bps=20.0,
            ),
        ],
        "bank_indicators": [],
        "balance_sheet": [_balance_row("2025-09-30", "2025-10-30", goodwill=10.0)],
        "income_statement": [],
        "cashflow_statement": [],
        "standard_facts": [],
        "supply_events": {
            "unlocks": {
                "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
                "rows": [],
                "endpoint_status": "EMPTY",
                "observed_at": observed,
            },
            "holder_changes": {
                "pit_mode": "PIT_STRICT_NOTICE_DATE",
                "rows": [],
                "endpoint_status": "EMPTY",
            },
            "pledges": {
                "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
                "rows": [],
                "endpoint_status": "EMPTY",
            },
            "forecasts": {
                "pit_mode": "PIT_STRICT_NOTICE_DATE",
                "rows": [],
                "endpoint_status": "EMPTY",
            },
        },
        "warnings": [],
    }


def test_ondemand_fundamentals_strict_pit_same_day_and_future_excluded() -> None:
    bundle = _healthy_bundle(as_of_date="2025-10-30")
    bundle["main_indicators"].append(
        _main_row(
            "2025-12-31",
            "年报",
            "2026-01-20",
            parent_np=999.0,
            adjusted=999.0,
            eps=9.9,
            bps=30.0,
        )
    )
    bundle["main_indicators"].append(
        _main_row(
            "2025-06-30",
            "中报",
            None,
            parent_np=500.0,
            adjusted=500.0,
            eps=5.0,
            bps=25.0,
        )
    )

    # as_of_date == notice_date of the 2025-09-30 report: same-day excluded
    same_day = evaluate_ondemand_fundamentals(bundle, as_of_date="2025-10-30", last_close=34.0)
    assert same_day["metrics"]["report_date"] == "2024-12-31"
    stats = same_day["pit_stats"]["main_indicators"]
    assert stats["excluded_same_day_or_future"] == 2
    assert stats["excluded_missing_notice_date"] == 1
    assert stats["kept"] == 2

    # one day later the 2025-09-30 report becomes usable, future/missing still excluded
    next_day = evaluate_ondemand_fundamentals(bundle, as_of_date="2025-10-31", last_close=34.0)
    assert next_day["metrics"]["report_date"] == "2025-09-30"
    assert next_day["metrics"]["notice_date"] == "2025-10-30"
    assert next_day["pit_stats"]["main_indicators"]["excluded_same_day_or_future"] == 1
    assert next_day["pit_stats"]["main_indicators"]["excluded_missing_notice_date"] == 1
    assert next_day["metrics"]["net_profit_adjusted"] == pytest.approx(290.0)


def test_ondemand_fundamentals_goodwill_none_never_coerced_to_zero() -> None:
    bundle = _healthy_bundle(as_of_date="2026-03-20")
    bundle["balance_sheet"] = [_balance_row("2025-09-30", "2025-10-30", goodwill=None)]
    result = evaluate_ondemand_fundamentals(bundle, as_of_date="2026-03-20", last_close=34.0)
    metrics = result["metrics"]
    assert metrics["goodwill"] is None
    assert metrics["goodwill_status"] == "NO_GOODWILL_OR_NOT_DISCLOSED"
    assert metrics["goodwill_to_equity_ratio"] is None

    supply = evaluate_supply_risks(
        bundle,
        as_of_date="2026-03-20",
        goodwill_ratio=metrics["goodwill_to_equity_ratio"],
        goodwill_status=metrics["goodwill_status"],
    )
    codes = [flag["code"] for flag in supply["red_flags"] + supply["warnings"]]
    assert "HIGH_GOODWILL_RATIO" not in codes
    assert "ELEVATED_GOODWILL_RATIO" not in codes
    assert supply["metrics"]["goodwill"]["risk_status"] == "NO_GOODWILL_OR_NOT_DISCLOSED"
    assert any("不补 0" in note for note in supply["pit_notes"])


def test_ondemand_fundamentals_reverse_valuation_branch_a_and_b() -> None:
    bundle = _healthy_bundle(as_of_date="2026-03-20")
    result = evaluate_ondemand_fundamentals(bundle, as_of_date="2026-03-20", last_close=34.0)
    metrics = result["metrics"]
    # TTM = 300 + 320 - 280 = 340; shares 100 -> eps 3.4; market cap 3400
    assert metrics["ttm_parent_net_profit"] == pytest.approx(340.0)
    assert metrics["ttm_eps"] == pytest.approx(3.4)
    assert metrics["pe_ttm"] == pytest.approx(10.0)
    assert metrics["pb"] == pytest.approx(34.0 / 20.0)
    assert metrics["pe_status"] == "COMPUTED"

    rv = result["reverse_valuation"]
    assert rv["branch_a"]["status"] == "NOT_TESTABLE"
    assert rv["branch_a"]["reason"] == "NO_FREE_HISTORICAL_CONSENSUS"
    branch_b = rv["branch_b"]
    assert branch_b["method"] == "TWO_STAGE_REVERSE_GRID"
    assert branch_b["status"] in {"FEASIBLE_BAND", "PARTIAL_BAND"}
    assert isinstance(branch_b["implied_g5_range"], list)
    assert len(branch_b["implied_g5_range"]) == 2
    assert branch_b["n_feasible_k"] >= 1
    assert result["status"] == "PASS"

    # Insufficient quarters degrades gracefully without crashing
    short_bundle = _healthy_bundle(as_of_date="2026-03-20")
    short_bundle["main_indicators"] = [short_bundle["main_indicators"][2]]
    short_result = evaluate_ondemand_fundamentals(
        short_bundle, as_of_date="2026-03-20", last_close=34.0
    )
    assert short_result["reverse_valuation"]["branch_a"]["status"] == "NOT_TESTABLE"
    assert short_result["reverse_valuation"]["branch_b"]["status"] == "INSUFFICIENT_QUARTERS"
    assert short_result["metrics"]["pe_status"] == "INSUFFICIENT_QUARTERS"


def test_ondemand_fundamentals_bank_special_checks() -> None:
    bundle: dict[str, Any] = {
        "code": "600036",
        "secucode": "600036.SH",
        "is_bank": True,
        "company_profile": {"em2016": "银行", "is_bank": True},
        "main_indicators": [
            _main_row(
                "2025-09-30",
                "三季报",
                "2025-10-30",
                parent_np=300.0,
                adjusted=290.0,
                eps=3.0,
                bps=20.0,
                roe=14.0,
                gross=0.0,
                debt=92.0,
                cash_ps=-1.0,
            )
        ],
        "bank_indicators": [
            {
                "report_date": "2025-09-30",
                "notice_date": "2025-10-30",
                "non_performing_loan_ratio": 0.95,
                "provision_coverage_ratio": 430.0,
                "core_tier1_capital_ratio": 11.2,
                "net_interest_margin": 2.1,
                "capital_adequacy_ratio": 15.0,
            }
        ],
        "balance_sheet": [
            _balance_row(
                "2025-09-30",
                "2025-10-30",
                goodwill=0.0,
                total_assets=1000.0,
                total_liabilities=920.0,
                equity_parent=80.0,
                equity_total=80.0,
            )
        ],
        "income_statement": [],
        "cashflow_statement": [],
        "supply_events": {},
        "standard_facts": [],
    }
    result = evaluate_ondemand_fundamentals(bundle, as_of_date="2026-03-20", last_close=20.0)
    checks = {check["check_id"]: check["status"] for check in result["checks"]}
    assert checks["BANK_RISK_CHECK"] == "PASS"
    assert checks["HIGH_LEVERAGE_CHECK"] == "NA"
    assert checks["CASHFLOW_DIVERGENCE_CHECK"] == "NA"
    assert result["metrics"]["cash_quality_status"] == "BANK_EXEMPT"
    assert result["metrics"]["bank_metrics"]["non_performing_loan_ratio"] == pytest.approx(0.95)
    assert result["status"] == "PASS"
    branch_b = result["reverse_valuation"]["branch_b"]
    assert branch_b["method"] == "PB_ROE_REVERSE"
    assert branch_b["status"] == "COMPUTED"
    assert result["reverse_valuation"]["branch_a"]["status"] == "NOT_TESTABLE"

    # High NPL triggers BLOCK red flag
    bundle["bank_indicators"][0]["non_performing_loan_ratio"] = 3.5
    risky = evaluate_ondemand_fundamentals(bundle, as_of_date="2026-03-20", last_close=20.0)
    assert risky["status"] == "BLOCK"
    assert any(flag["code"] == "BANK_HIGH_RISK" for flag in risky["red_flags"])


def test_supply_risks_unlock_historical_pit_skip_and_empty_vs_error() -> None:
    as_of = "2026-12-23"
    bundle = _healthy_bundle(as_of_date=as_of, observed_at=as_of)
    bundle["supply_events"]["unlocks"] = {
        "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
        "rows": [
            {
                "free_date": "2026-12-30",
                "total_shares_ratio": 8.0,
                "free_ratio": 12.0,
                "lift_shares": 1000000.0,
                "holder_name": "控股股东",
            }
        ],
        "endpoint_status": "OK",
        "observed_at": as_of,
    }
    current = evaluate_supply_risks(bundle, as_of_date=as_of)
    assert current["metrics"]["unlocks"]["event_status"] == "HAS_EVENTS"
    assert any(flag["code"] == "LARGE_UNLOCK_NEAR_TERM" for flag in current["red_flags"])
    assert current["status"] == "BLOCK"

    # Historical backtest date earlier than observed_at by > 7 days: must skip, never fake PIT
    historical = evaluate_supply_risks(bundle, as_of_date="2026-06-01")
    assert (
        historical["metrics"]["unlocks"]["event_status"]
        == "SKIPPED_HISTORICAL_PIT_NO_ANNOUNCE_DATE"
    )
    assert not any(flag["code"] == "LARGE_UNLOCK_NEAR_TERM" for flag in historical["red_flags"])
    assert any(
        "SKIPPED_HISTORICAL_PIT_NO_ANNOUNCE_DATE" in note for note in historical["pit_notes"]
    )
    assert historical["metrics"]["unlocks"]["upcoming"] == []

    # EMPTY vs FETCH_ERROR distinction
    bundle["supply_events"]["unlocks"] = {
        "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
        "rows": [],
        "endpoint_status": "EMPTY",
        "observed_at": as_of,
    }
    empty = evaluate_supply_risks(bundle, as_of_date=as_of)
    assert empty["metrics"]["unlocks"]["event_status"] == "EMPTY"
    assert not any(flag["code"].startswith("LARGE_UNLOCK") for flag in empty["red_flags"])

    bundle["supply_events"]["unlocks"] = {
        "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
        "rows": [],
        "endpoint_status": "ERROR",
        "observed_at": as_of,
    }
    failed = evaluate_supply_risks(bundle, as_of_date=as_of)
    assert failed["metrics"]["unlocks"]["event_status"] == "FETCH_ERROR"
    assert any("unlocks 抓取失败" in gap for gap in failed["data_gaps"])


def test_supply_risks_pit_strict_holder_and_forecast_filters() -> None:
    as_of = "2026-12-23"
    bundle = _healthy_bundle(as_of_date=as_of, observed_at=as_of)
    bundle["supply_events"]["holder_changes"] = {
        "pit_mode": "PIT_STRICT_NOTICE_DATE",
        "rows": [
            # same-day notice must be excluded
            {
                "notice_date": as_of,
                "direction": "减持",
                "holder_name": "当日公告",
                "change_ratio": 5.0,
            },
            # future notice excluded
            {
                "notice_date": "2026-12-30",
                "direction": "减持",
                "holder_name": "未来公告",
                "change_ratio": 5.0,
            },
            # valid recent reduction within 90 days
            {
                "notice_date": "2026-12-01",
                "direction": "减持",
                "holder_name": "有效减持",
                "change_ratio": 2.5,
            },
        ],
        "endpoint_status": "OK",
    }
    bundle["supply_events"]["forecasts"] = {
        "pit_mode": "PIT_STRICT_NOTICE_DATE",
        "rows": [
            {
                "notice_date": as_of,
                "report_date": "2026-12-31",
                "forecast_type": "首亏",
                "forecast_content": "当日公告不应生效",
            },
            {
                "notice_date": "2026-12-10",
                "report_date": "2026-12-31",
                "forecast_type": "预减",
                "forecast_content": "预计净利润下滑",
            },
        ],
        "endpoint_status": "OK",
    }
    result = evaluate_supply_risks(bundle, as_of_date=as_of)
    reduction_flags = [
        flag for flag in result["red_flags"] if flag["code"] == "MAJOR_HOLDER_REDUCTION"
    ]
    assert len(reduction_flags) == 1
    assert reduction_flags[0]["value"] == pytest.approx(2.5)
    assert result["metrics"]["holder_changes"]["pit_stats"]["excluded_same_day_or_future"] == 2
    assert result["metrics"]["forecasts"]["latest_notice_date"] == "2026-12-10"
    assert result["metrics"]["forecasts"]["tone"] == "NEGATIVE_DECLINE"
    assert any(flag["code"] == "EARNINGS_FORECAST_DECLINE" for flag in result["warnings"])
    assert not any(flag["code"] == "NEGATIVE_EARNINGS_FORECAST" for flag in result["red_flags"])
    assert any("增减持" in note and "严格 PIT" in note for note in result["pit_notes"])


# --------------------------------------------------------------------------- #
# 4. engine end-to-end V2
# --------------------------------------------------------------------------- #
def _next_weekday_day(current: date) -> date:
    current += timedelta(days=1)
    while current.weekday() >= 5:
        current += timedelta(days=1)
    return current


def _breakout_bars(start: str = "2026-01-05", box_days: int = 55) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    current = date.fromisoformat(start)
    while current.weekday() >= 5:
        current += timedelta(days=1)
    for index in range(box_days):
        close = 10.0 + (0.05 if index % 2 == 0 else -0.05)
        bars.append(
            {
                "trade_date": current.isoformat(),
                "open": 10.0,
                "high": 10.15,
                "low": 9.85,
                "close": close,
                "volume": 1000.0,
                "amount": 10_000_000.0,
            }
        )
        current = _next_weekday_day(current)
    bars.append(
        {
            "trade_date": current.isoformat(),
            "open": 10.2,
            "high": 10.9,
            "low": 10.15,
            "close": 10.8,
            "volume": 4000.0,
            "amount": 43_200_000.0,
        }
    )
    return bars


def _risk_bundle(as_of_date: str) -> dict[str, Any]:
    bundle = _healthy_bundle(as_of_date=as_of_date, observed_at=as_of_date)
    bundle["main_indicators"] = [
        _main_row(
            "2024-09-30",
            "三季报",
            "2024-10-30",
            parent_np=280.0,
            adjusted=260.0,
            eps=2.8,
            bps=18.0,
        ),
        _main_row(
            "2024-12-31",
            "年报",
            "2025-04-20",
            parent_np=320.0,
            adjusted=300.0,
            eps=3.2,
            bps=19.0,
        ),
        _main_row(
            "2025-06-30",
            "中报",
            "2025-08-25",
            parent_np=-20.0,
            adjusted=-30.0,
            eps=-0.2,
            bps=18.0,
            roe=-2.0,
            gross=8.0,
            debt=78.0,
            cash_ps=-0.4,
            rev_yoy=-0.3,
            parent_yoy=-1.1,
            adj_yoy=-1.2,
        ),
        _main_row(
            "2025-09-30",
            "三季报",
            "2025-10-30",
            parent_np=-40.0,
            adjusted=-50.0,
            eps=-0.4,
            bps=17.0,
            roe=-5.0,
            gross=5.0,
            debt=80.0,
            cash_ps=-0.5,
            rev_yoy=-0.4,
            parent_yoy=-1.2,
            adj_yoy=-1.3,
        ),
    ]
    bundle["balance_sheet"] = [
        _balance_row(
            "2025-09-30",
            "2025-10-30",
            goodwill=100.0,
            total_assets=1000.0,
            total_liabilities=800.0,
            equity_parent=200.0,
            equity_total=200.0,
        )
    ]
    as_of_obj = date.fromisoformat(as_of_date)
    bundle["supply_events"] = {
        "unlocks": {
            "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
            "rows": [
                {
                    "free_date": (as_of_obj + timedelta(days=15)).isoformat(),
                    "total_shares_ratio": 8.0,
                    "free_ratio": 12.0,
                    "lift_shares": 1000000.0,
                    "holder_name": "控股股东",
                }
            ],
            "endpoint_status": "OK",
            "observed_at": as_of_date,
        },
        "holder_changes": {
            "pit_mode": "PIT_STRICT_NOTICE_DATE",
            "rows": [
                {
                    "notice_date": (as_of_obj - timedelta(days=10)).isoformat(),
                    "direction": "减持",
                    "holder_name": "某股东",
                    "change_ratio": 2.5,
                }
            ],
            "endpoint_status": "OK",
        },
        "pledges": {
            "pit_mode": "PIT_LIMITED_NO_ANNOUNCE_DATE",
            "rows": [
                {
                    "trade_date": (as_of_obj - timedelta(days=3)).isoformat(),
                    "pledge_ratio": 55.0,
                }
            ],
            "endpoint_status": "OK",
        },
        "forecasts": {
            "pit_mode": "PIT_STRICT_NOTICE_DATE",
            "rows": [
                {
                    "notice_date": (as_of_obj - timedelta(days=5)).isoformat(),
                    "report_date": (as_of_obj + timedelta(days=10)).isoformat(),
                    "forecast_type": "首亏",
                    "forecast_content": "预计首亏",
                }
            ],
            "endpoint_status": "OK",
        },
    }
    return bundle


def _layer(report: dict[str, Any], layer_id: str) -> dict[str, Any]:
    for layer in report["layers"]:
        if layer["layer_id"] == layer_id:
            return dict(layer)
    raise AssertionError(f"layer {layer_id} missing")


def test_engine_v2_pool_outside_upgrade_and_l3_mapping() -> None:
    bars = _breakout_bars()
    as_of = str(bars[-1]["trade_date"])
    f10 = _healthy_bundle(as_of_date=as_of)
    bundle = DiagnosisInputBundle(
        code="002371",
        canonical="002371.SZ",
        name="测试半导体",
        as_of_date=as_of,
        daily_bars=bars,
        quote_snapshot={
            "pe_ttm": 40.0,
            "pb": 3.2,
            "market_cap": 8_000_000_000.0,
            "turnover_rate": 3.5,
        },
        sector_radar={
            "industries": [
                {"name": "电子", "rank": 5, "stage": "主升", "score": 85.0},
                {"name": "食品饮料", "rank": 18, "stage": "分歧", "score": 55.0},
            ]
        },
        industry_supply={"industries": {"半导体": {"stage": "供需紧张", "note": "试点行业"}}},
        ondemand_f10=f10,
    )
    report = run_stock_diagnosis(bundle).to_dict()
    assert report["engine_version"] == ENGINE_VERSION == "diag_v2.0"
    assert report["schema"] == SCHEMA_VERSION

    l3 = _layer(report, "L3")
    assert l3["metrics"]["industry"] == "电子"
    assert l3["metrics"]["industry_source"] == "ONDEMAND_F10_EM2016_MAP"
    assert l3["metrics"]["tdx30_industry_mapped"] == "电子"
    assert l3["metrics"]["pilot_supply_industry"] == "半导体"
    assert l3["metrics"]["industry_supply_status"] == "COVERED"
    assert l3["metrics"]["industry_supply_industry"] == "半导体"
    assert l3["metrics"]["sector_rank"] == 5.0
    profile_metrics = l3["metrics"]["company_profile"]
    assert profile_metrics["em2016"] == "半导体"
    assert profile_metrics["province"] == "北京"
    assert "半导体装备" in profile_metrics["main_business_summary"]
    top_products = l3["metrics"]["main_business_top_products"]
    assert len(top_products) == 1
    assert top_products[0]["item_name"] == "半导体装备"
    assert top_products[0]["ratio"] == pytest.approx(60.0)
    assert l3["status"] == "PASS"
    assert "L3.stock.company_profile" in report["evidence_registry"]
    for ref in ("L3.stock.company_profile", "L4.stock.ondemand_f10", "L5.supply.unlocks"):
        assert ref in report["evidence_registry"]

    l4 = _layer(report, "L4")
    assert l4["coverage"] == "ONDEMAND_F10_FULL"
    assert l4["status"] == "PASS"
    assert l4["metrics"]["valuation"]["pe_ttm"] == pytest.approx(1080.0 / 340.0, rel=1e-3)
    assert l4["metrics"]["valuation"]["source"] == "ONDEMAND_F10"
    assert l4["metrics"]["reverse_valuation"]["branch_a_status"] == "NOT_TESTABLE"
    assert l4["metrics"]["reverse_valuation"]["branch_b_status"] in {
        "FEASIBLE_BAND",
        "PARTIAL_BAND",
        "NO_SOLUTION",
    }
    assert l4["metrics"]["ondemand_fundamentals"]["has_pit_financials"] is True
    assert any("ONDEMAND_F10_FULL" in item for item in l4["unknowns"])
    assert any(
        "NOT_TESTABLE" in item and "NO_FREE_HISTORICAL_CONSENSUS" in item for item in l4["unknowns"]
    )

    l5 = _layer(report, "L5")
    assert l5["status"] == "PASS"
    assert l5["metrics"]["supply"]["status"] == "PASS"
    assert l5["metrics"]["supply"]["red_flags"] == []

    # deterministic hash reproducible for identical V2 input
    second = run_stock_diagnosis(bundle).to_dict()
    assert second["deterministic_sha256"] == report["deterministic_sha256"]


def test_engine_v2_risk_bundle_l5_supply_and_l7_conflicts() -> None:
    bars = _breakout_bars()
    as_of = str(bars[-1]["trade_date"])
    f10 = _risk_bundle(as_of)
    bundle = DiagnosisInputBundle(
        code="002371",
        canonical="002371.SZ",
        name="测试风险股",
        as_of_date=as_of,
        daily_bars=bars,
        quote_snapshot={"pe_ttm": 12.0, "pb": 1.1},
        ondemand_f10=f10,
    )
    report = run_stock_diagnosis(bundle).to_dict()

    l4 = _layer(report, "L4")
    assert l4["coverage"] == "ONDEMAND_F10_FULL"
    assert l4["status"] == "BLOCK"
    od = l4["metrics"]["ondemand_fundamentals"]
    red_codes = [flag["code"] for flag in od["red_flags"]]
    assert "CONSECUTIVE_ADJUSTED_LOSS" in red_codes
    assert l4["metrics"]["reverse_valuation"]["branch_a_status"] == "NOT_TESTABLE"
    assert l4["metrics"]["ondemand_fundamentals"]["metrics"]["goodwill_to_equity_ratio"] == (
        pytest.approx(0.5)
    )

    l5 = _layer(report, "L5")
    assert l5["status"] == "BLOCK"
    supply = l5["metrics"]["supply"]
    assert supply["status"] == "BLOCK"
    supply_codes = [flag["code"] for flag in supply["red_flags"]]
    for code in (
        "LARGE_UNLOCK_NEAR_TERM",
        "MAJOR_HOLDER_REDUCTION",
        "HIGH_PLEDGE_RATIO",
        "NEGATIVE_EARNINGS_FORECAST",
        "HIGH_GOODWILL_RATIO",
    ):
        assert code in supply_codes, code
    assert supply["metrics"]["unlocks"]["pit_mode"] == "PIT_LIMITED_NO_ANNOUNCE_DATE"
    assert supply["metrics"]["holder_changes"]["pit_mode"] == "PIT_STRICT_NOTICE_DATE"
    assert supply["metrics"]["pledges"]["pit_mode"] == "PIT_LIMITED_NO_ANNOUNCE_DATE"
    assert supply["metrics"]["forecasts"]["pit_mode"] == "PIT_STRICT_NOTICE_DATE"
    for ref in (
        "L5.supply.unlocks",
        "L5.supply.holder_changes",
        "L5.supply.pledges",
        "L5.supply.forecasts",
        "L5.supply.goodwill",
    ):
        assert ref in report["evidence_registry"]

    l6 = _layer(report, "L6")
    assert l6["status"] == "PASS"
    assert "PLATFORM_BREAKOUT" in {
        item["pattern_id"] for item in l6["metrics"]["recent_pattern_signals"]
    }

    conflicts = {item["conflict_id"]: item for item in report["conflicts"]}
    assert "CONFLICT_L6_L5_SUPPLY_RISK" in conflicts
    assert conflicts["CONFLICT_L6_L5_SUPPLY_RISK"]["severity"] == "HIGH"
    assert set(conflicts["CONFLICT_L6_L5_SUPPLY_RISK"]["layers"]) == {"L6", "L5"}
    assert "CONFLICT_L6_L4_FINANCIAL_TRAP" in conflicts
    assert conflicts["CONFLICT_L6_L4_FINANCIAL_TRAP"]["severity"] == "HIGH"
    assert set(conflicts["CONFLICT_L6_L4_FINANCIAL_TRAP"]["layers"]) == {"L6", "L4"}
    for conflict in conflicts.values():
        for ref in conflict["evidence_refs"]:
            assert ref in report["evidence_registry"]
    assert _layer(report, "L7")["status"] == "BLOCK"
    assert report["summary"]["overall_stance"] == "CONFLICT_OR_RISK_DOMINANT"


def test_engine_v1_vs_v2_compare_diagnosis_dicts() -> None:
    bars = _breakout_bars()
    as_of = str(bars[-1]["trade_date"])
    quote = {
        "pe_ttm": 40.0,
        "pb": 3.2,
        "market_cap": 8_000_000_000.0,
        "turnover_rate": 3.5,
    }
    v1_bundle = DiagnosisInputBundle(
        code="002371",
        canonical="002371.SZ",
        name="测试半导体",
        as_of_date=as_of,
        daily_bars=bars,
        quote_snapshot=quote,
    )
    v2_bundle = DiagnosisInputBundle(
        code="002371",
        canonical="002371.SZ",
        name="测试半导体",
        as_of_date=as_of,
        daily_bars=bars,
        quote_snapshot=quote,
        ondemand_f10=_healthy_bundle(as_of_date=as_of),
    )
    v1 = run_stock_diagnosis(v1_bundle).to_dict()
    v2 = run_stock_diagnosis(v2_bundle).to_dict()
    assert _layer(v1, "L4")["coverage"] == "PARTIAL_QUOTE_ONLY"
    assert _layer(v1, "L4")["status"] == "WARN"
    assert _layer(v2, "L4")["coverage"] == "ONDEMAND_F10_FULL"
    assert _layer(v2, "L4")["status"] == "PASS"

    comparison = compare_diagnosis_dicts(v1, v2)
    assert comparison["changed"] is True
    assert comparison["code_match"] is True
    assert comparison["engine_version_a"] == ENGINE_VERSION
    assert comparison["engine_version_b"] == ENGINE_VERSION
    assert comparison["metric_deltas"]["L4.coverage"] == {
        "a": "PARTIAL_QUOTE_ONLY",
        "b": "ONDEMAND_F10_FULL",
        "delta": None,
    }
    assert "L4.ondemand_fundamentals" in comparison["added_metrics"]
    status_by_layer = {row["layer_id"]: row for row in comparison["layer_status_changes"]}
    assert status_by_layer["L4"]["status_a"] == "WARN"
    assert status_by_layer["L4"]["status_b"] == "PASS"
    assert status_by_layer["L4"]["changed"] is True
    assert comparison["new_conflicts"] == []


def test_engine_v2_cache_reuse_and_offline_bundle_do_not_crash(tmp_path: Path) -> None:
    bars = _breakout_bars()
    as_of = str(bars[-1]["trade_date"])
    offline_cache = StockF10Cache(tmp_path / "offline.sqlite")
    offline = offline_cache.get_or_fetch("002371", allow_network=False)
    offline_cache.close()
    assert offline["cache_status"] == "OFFLINE_CACHE_MISS"
    bundle = DiagnosisInputBundle(
        code="002371",
        canonical="002371.SZ",
        name="离线测试",
        as_of_date=as_of,
        daily_bars=bars,
        quote_snapshot={"pe_ttm": 40.0, "pb": 3.2},
        ondemand_f10=offline,
    )
    report = run_stock_diagnosis(bundle).to_dict()
    l4 = _layer(report, "L4")
    assert l4["coverage"] == "PARTIAL_QUOTE_ONLY"
    assert any("按需 F10 无可用 PIT 财务数据" in item for item in l4["unknowns"])
    assert _layer(report, "L5")["status"] == "UNKNOWN"


def test_f10_hyphenated_em2016_mapping_and_url_encoding() -> None:
    assert map_em2016_to_tdx30("食品饮料-饮料-白酒") == ("食品饮料", None)
    assert map_em2016_to_tdx30("金融-银行-股份制与城商行") == ("银行", "银行")
    assert map_em2016_to_tdx30("电子-半导体-数字芯片设计") == ("电子", "半导体")
    assert map_em2016_to_tdx30("未知-未知-不存在分类") == (None, None)

    url = EastmoneyF10Fetcher._securities_url(
        "RPT_F10_FINANCE_MAINFINADATA", "SECUCODE", "600519.SH", 4
    )
    assert "filter=(SECUCODE=%22600519.SH%22)" in url
    assert '"' not in url
