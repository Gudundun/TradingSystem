"""Mainline Module 3C acceptance tests (ported from IDEA-009 M3 + Stage 2).

All fixtures are built in memory from trimmed offline snapshots, so the suite
never reads the external IDEA_Research workspace on Linux CI.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest

from trading_system.research_audit import discipline_gate as gate

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "src" / "trading_system" / "research_audit" / "discipline_gate.py"


def _macro_record(
    day: str,
    zone: str = "NEUTRAL_ZONE",
    regime: str = "STRUCTURAL_SWING_REGIME",
    *,
    fast_bias: str = "BEAR_BIAS",
    blunting: bool = False,
    pe: float = 13.2103,
    pb: float = 1.3703,
    cn10: float = 1.501,
    erp: float = 6.0689,
    rzy: float = 2.483,
) -> dict[str, Any]:
    return {
        "date": day,
        "slow_clock_zone": zone,
        "erp_blunting_flag": blunting,
        "erp_blunting_label": None,
        "pe_ttm": pe,
        "pb": pb,
        "cn_10y": cn10,
        "erp_earnings": erp,
        "rzyezb_pct": rzy,
        "fast_clock": {"trend_bias": fast_bias, "coverage": "PARTIAL_PRICE_ONLY"},
        "dual_clock": {"regime": regime, "slow_zone": zone},
    }


_KEY_STOCKS: dict[str, dict[str, Any]] = {
    "600309.SH": {
        "code": "600309.SH",
        "name": "万华化学",
        "industry": "化工",
        "v3_quadrant": "Q1_DOUBLE_STRONG",
        "v3_fundamental_status": "FUND_STRONG",
        "v3_price": {"hfq_close": "2232.0978"},
        "valuation": {"raw_close": "70.18"},
        "technical_snapshot": {
            "close": "2232.0978",
            "ma20": "2204.0691",
            "ma20_slope": "0.0026",
            "close_above_ma20": True,
            "ma_bull_alignment": True,
            "vol_ratio_5_20": "0.8388",
            "ret_5d": "0.0185",
        },
        "valuation_guards": {
            "pe_ttm": "11.55",
            "peg": "0.17",
            "low_pe_declining_trap": False,
            "small_cap_loss_red_flag": False,
            "st_redline_reject": False,
            "ch4_flags": [],
            "earnings_trend_status": "EARNINGS_TREND_UP",
        },
        "sector_prosperity": {
            "status": "PASS",
            "stage": "盘整/未知",
            "top_stagnation": False,
            "tail_ebb_warning": False,
            "sector_above_ma20": True,
        },
        "ch5_patterns": {
            "recent_signals_15d": [
                {
                    "trade_date": "2026-12-14",
                    "pattern_id": "UPTREND_PULLBACK",
                    "signal_type": "BUY_SETUP",
                    "direction": "BULL",
                    "stop_price": 2200.3387,
                },
                {
                    "trade_date": "2026-12-10",
                    "pattern_id": "UPTREND_RECLAIM_2D",
                    "signal_type": "CONFIRM",
                    "direction": "BULL",
                    "stop_price": 2196.2817,
                },
                {
                    "trade_date": "2026-12-04",
                    "pattern_id": "UPTREND_BREAK_HALF",
                    "signal_type": "WARN",
                    "direction": "BEAR",
                    "stop_price": 2188.1678,
                },
            ],
            "latest_bull_signal": {
                "trade_date": "2026-12-14",
                "pattern_id": "UPTREND_PULLBACK",
                "signal_type": "BUY_SETUP",
                "stop_price": 2200.3387,
            },
            "has_active_uptrend_break_10d": False,
            "has_negative_vol_top_15d": False,
            "recommended_stop_price_hfq": "2200.3387",
            "stop_price_source": "CH5:UPTREND_PULLBACK@2026-12-14",
        },
        "buy_checklist": {
            "tier": "READY_6_OF_6",
            "pass_count": 6,
            "fail_count": 0,
            "unknown_count": 0,
        },
        "five_dim_resonance": {"verdict": "FOCUS_GE4_UP", "up_count": 4, "down_count": 0},
        "v3_bank_risk": None,
    },
    "002371.SZ": {
        "code": "002371.SZ",
        "name": "北方华创",
        "industry": "半导体",
        "v3_quadrant": "Q2_FUND_STRONG_PV_PULLBACK",
        "v3_fundamental_status": "FUND_STRONG",
        "v3_price": {"hfq_close": "3543.8517"},
        "valuation": {"raw_close": "557.7"},
        "technical_snapshot": {
            "close": "3543.8517",
            "ma20": "3461.2617",
            "ma20_slope": "-0.0085",
            "close_above_ma20": True,
            "ma_bull_alignment": False,
            "vol_ratio_5_20": "1.0372",
            "ret_5d": "0.0365",
        },
        "valuation_guards": {
            "pe_ttm": "70.19",
            "peg": None,
            "low_pe_declining_trap": False,
            "small_cap_loss_red_flag": False,
            "st_redline_reject": False,
            "ch4_flags": [],
            "earnings_trend_status": "EARNINGS_TREND_UP",
        },
        "sector_prosperity": {
            "status": "PASS",
            "stage": "未知/未知",
            "top_stagnation": False,
            "tail_ebb_warning": False,
            "sector_above_ma20": True,
        },
        "ch5_patterns": {
            "recent_signals_15d": [],
            "latest_bull_signal": None,
            "has_active_uptrend_break_10d": False,
            "has_negative_vol_top_15d": False,
            "recommended_stop_price_hfq": "3461.2617",
            "stop_price_source": "CH7_2_MA20_FALLBACK",
        },
        "buy_checklist": {
            "tier": "NO_TOUCH",
            "pass_count": 4,
            "fail_count": 2,
            "unknown_count": 0,
        },
        "five_dim_resonance": {"verdict": "TRIAL_GE3_UP", "up_count": 3, "down_count": 0},
        "v3_bank_risk": None,
    },
    "601138.SH": {
        "code": "601138.SH",
        "name": "工业富联",
        "industry": "通信",
        "v3_quadrant": "Q4_RISK_FLAG",
        "v3_fundamental_status": "FUND_RISK",
        "v3_price": {"hfq_close": "40.8439"},
        "valuation": {"raw_close": "37.02"},
        "technical_snapshot": {
            "close": "40.8439",
            "ma20": "43.7948",
            "ma20_slope": "-0.0171",
            "close_above_ma20": False,
            "ma_bull_alignment": False,
            "vol_ratio_5_20": "0.7757",
            "ret_5d": "-0.0396",
        },
        "valuation_guards": {
            "pe_ttm": "13.82",
            "peg": "0.17",
            "low_pe_declining_trap": False,
            "small_cap_loss_red_flag": False,
            "st_redline_reject": False,
            "ch4_flags": [],
            "earnings_trend_status": "EARNINGS_TREND_UP",
        },
        "sector_prosperity": {
            "status": "PASS",
            "stage": "未知/未知",
            "top_stagnation": False,
            "tail_ebb_warning": False,
            "sector_above_ma20": True,
        },
        "ch5_patterns": {
            "recent_signals_15d": [
                {
                    "trade_date": "2026-12-04",
                    "pattern_id": "DOWNTREND_PULLBACK_BUY",
                    "signal_type": "BUY_SETUP",
                    "direction": "BULL",
                    "stop_price": 44.695,
                },
                {
                    "trade_date": "2026-11-30",
                    "pattern_id": "DOWNTREND_CONFIRM",
                    "signal_type": "CONFIRM",
                    "direction": "BULL",
                    "stop_price": 45.799,
                },
                {
                    "trade_date": "2026-11-27",
                    "pattern_id": "DOWNTREND_BREAKOUT",
                    "signal_type": "BUY_SETUP",
                    "direction": "BULL",
                    "stop_price": 46.075,
                },
            ],
            "latest_bull_signal": {
                "trade_date": "2026-12-04",
                "pattern_id": "DOWNTREND_PULLBACK_BUY",
                "signal_type": "BUY_SETUP",
                "stop_price": 44.695,
            },
            "has_active_uptrend_break_10d": False,
            "has_negative_vol_top_15d": False,
            "recommended_stop_price_hfq": "44.6950",
            "stop_price_source": "CH5:DOWNTREND_PULLBACK_BUY@2026-12-04",
        },
        "buy_checklist": {
            "tier": "NO_TOUCH",
            "pass_count": 3,
            "fail_count": 3,
            "unknown_count": 0,
        },
        "five_dim_resonance": {
            "verdict": "EXIT_WARN_GE3_DOWN",
            "up_count": 1,
            "down_count": 3,
        },
        "v3_bank_risk": None,
    },
    "601818.SH": {
        "code": "601818.SH",
        "name": "光大银行",
        "industry": "银行",
        "v3_quadrant": "Q4_RISK_FLAG",
        "v3_fundamental_status": "FUND_RISK",
        "v3_price": {"hfq_close": "5.8398"},
        "valuation": {"raw_close": "3.23"},
        "technical_snapshot": {
            "close": "5.8398",
            "ma20": "5.8572",
            "ma20_slope": "0.0005",
            "close_above_ma20": False,
            "ma_bull_alignment": False,
            "vol_ratio_5_20": "1.4209",
            "ret_5d": "0.0041",
        },
        "valuation_guards": {
            "pe_ttm": "6.34",
            "peg": None,
            "low_pe_declining_trap": True,
            "small_cap_loss_red_flag": False,
            "st_redline_reject": False,
            "ch4_flags": ["LOW_PE_DECLINING_EARNINGS_TRAP"],
            "earnings_trend_status": "EARNINGS_TREND_NOT_UP",
        },
        "sector_prosperity": {
            "status": "PASS",
            "stage": "盘整/未知",
            "top_stagnation": False,
            "tail_ebb_warning": False,
            "sector_above_ma20": False,
        },
        "ch5_patterns": {
            "recent_signals_15d": [
                {
                    "trade_date": "2026-12-15",
                    "pattern_id": "DOWNTREND_PULLBACK_BUY",
                    "signal_type": "BUY_SETUP",
                    "direction": "BULL",
                    "stop_price": 5.811,
                },
                {
                    "trade_date": "2026-12-10",
                    "pattern_id": "DOWNTREND_CONFIRM",
                    "signal_type": "CONFIRM",
                    "direction": "BULL",
                    "stop_price": 5.8115,
                },
                {
                    "trade_date": "2026-12-07",
                    "pattern_id": "UPTREND_BREAK_CLEAR",
                    "signal_type": "EXIT",
                    "direction": "BEAR",
                    "stop_price": 6.016,
                },
            ],
            "latest_bull_signal": {
                "trade_date": "2026-12-15",
                "pattern_id": "DOWNTREND_PULLBACK_BUY",
                "signal_type": "BUY_SETUP",
                "stop_price": 5.811,
            },
            "has_active_uptrend_break_10d": True,
            "has_negative_vol_top_15d": False,
            "recommended_stop_price_hfq": "5.8110",
            "stop_price_source": "CH5:DOWNTREND_PULLBACK_BUY@2026-12-15",
        },
        "buy_checklist": {
            "tier": "NO_TOUCH",
            "pass_count": 2,
            "fail_count": 4,
            "unknown_count": 0,
        },
        "five_dim_resonance": {
            "verdict": "EXIT_WARN_GE3_DOWN",
            "up_count": 1,
            "down_count": 3,
        },
        "v3_bank_risk": {
            "status": "BANK_RISK_FLAG",
            "risk_flags": ["PROVISION_BELOW_REG_FLOOR(143.67%<150.0%)"],
            "warnings": ["NPL_RATIO_ELEVATED(1.54%>1.5%)", "NPL_YOY_JUMP(+0.28pp)"],
            "metrics": {
                "npl_ratio_pct": "1.54",
                "npl_yoy_delta_pp": "0.28",
                "provision_coverage_pct": "143.67",
            },
        },
    },
    "600036.SH": {
        "code": "600036.SH",
        "name": "招商银行",
        "industry": "银行",
        "v3_quadrant": "Q2_FUND_STRONG_PV_PULLBACK",
        "v3_fundamental_status": "FUND_STRONG",
        "v3_price": {"hfq_close": "225.0696"},
        "valuation": {"raw_close": "42.3"},
        "technical_snapshot": {
            "close": "225.0696",
            "ma20": "227.4377",
            "ma20_slope": "-0.0021",
            "close_above_ma20": False,
            "ma_bull_alignment": False,
            "vol_ratio_5_20": "0.8751",
            "ret_5d": "-0.0030",
        },
        "valuation_guards": {
            "pe_ttm": "6.98",
            "peg": None,
            "low_pe_declining_trap": False,
            "small_cap_loss_red_flag": False,
            "st_redline_reject": False,
            "ch4_flags": [],
            "earnings_trend_status": "EARNINGS_TREND_UP",
        },
        "sector_prosperity": {
            "status": "PASS",
            "stage": "盘整/未知",
            "top_stagnation": False,
            "tail_ebb_warning": False,
            "sector_above_ma20": False,
        },
        "ch5_patterns": {
            "recent_signals_15d": [
                {
                    "trade_date": "2026-12-14",
                    "pattern_id": "UPTREND_PULLBACK",
                    "signal_type": "BUY_SETUP",
                    "direction": "BULL",
                    "stop_price": 224.9845,
                },
                {
                    "trade_date": "2026-12-04",
                    "pattern_id": "UPTREND_BREAK_CLEAR",
                    "signal_type": "EXIT",
                    "direction": "BEAR",
                    "stop_price": 235.0935,
                },
            ],
            "latest_bull_signal": {
                "trade_date": "2026-12-14",
                "pattern_id": "UPTREND_PULLBACK",
                "signal_type": "BUY_SETUP",
                "stop_price": 224.9845,
            },
            "has_active_uptrend_break_10d": True,
            "has_negative_vol_top_15d": False,
            "recommended_stop_price_hfq": "224.9845",
            "stop_price_source": "CH5:UPTREND_PULLBACK@2026-12-14",
        },
        "buy_checklist": {
            "tier": "NO_TOUCH",
            "pass_count": 4,
            "fail_count": 2,
            "unknown_count": 0,
        },
        "five_dim_resonance": {
            "verdict": "WAIT_NO_RESONANCE",
            "up_count": 1,
            "down_count": 2,
        },
        "v3_bank_risk": {
            "status": "BANK_PASS",
            "risk_flags": [],
            "warnings": [],
            "metrics": {"provision_coverage_pct": "389.39"},
        },
    },
}

_GENERIC_STOCKS: list[tuple[str, str, str, bool]] = [
    ("000063.SZ", "中兴通讯", "通信", True),
    ("002048.SZ", "宁波华翔", "汽车", True),
    ("002156.SZ", "通富微电", "半导体", True),
    ("002281.SZ", "光迅科技", "通信", True),
    ("002463.SZ", "沪电股份", "通信", False),
    ("002493.SZ", "荣盛石化", "化工", True),
    ("002594.SZ", "比亚迪", "汽车", True),
    ("002648.SZ", "卫星化学", "化工", True),
    ("300308.SZ", "中际旭创", "通信", False),
    ("300394.SZ", "天孚通信", "通信", True),
    ("300502.SZ", "新易盛", "通信", False),
    ("300661.SZ", "圣邦股份", "半导体", False),
    ("600000.SH", "浦发银行", "银行", False),
    ("600015.SH", "华夏银行", "银行", True),
    ("600016.SH", "民生银行", "银行", False),
    ("600346.SH", "恒力石化", "化工", True),
    ("600426.SH", "华鲁恒升", "化工", True),
    ("600486.SH", "扬农化工", "化工", True),
    ("600498.SH", "烽火通信", "通信", True),
    ("600989.SH", "宝丰能源", "化工", True),
    ("601166.SH", "兴业银行", "银行", False),
    ("601233.SH", "桐昆股份", "化工", True),
    ("601288.SH", "农业银行", "银行", False),
    ("601398.SH", "工商银行", "银行", False),
    ("603501.SH", "韦尔股份（豪威集团）", "半导体", False),
    ("603893.SH", "瑞芯微", "半导体", True),
    ("603986.SH", "兆易创新", "半导体", False),
    ("688008.SH", "澜起科技", "半导体", False),
    ("688256.SH", "寒武纪", "半导体", False),
]


def _build_v4() -> dict[str, Any]:
    stocks: dict[str, Any] = copy.deepcopy(_KEY_STOCKS)
    for code, name, industry, above_ma20 in _GENERIC_STOCKS:
        ma20 = 98.0 if above_ma20 else 102.0
        stocks[code] = {
            "code": code,
            "name": name,
            "industry": industry,
            "v3_quadrant": "Q2_FUND_STRONG_PV_PULLBACK",
            "v3_fundamental_status": "FUND_STRONG",
            "v3_price": {"hfq_close": "100.0"},
            "valuation": {"raw_close": "50.0"},
            "technical_snapshot": {
                "close": "100.0",
                "ma20": str(ma20),
                "ma20_slope": "0.0026",
                "close_above_ma20": above_ma20,
                "ma_bull_alignment": above_ma20,
                "vol_ratio_5_20": "0.9",
                "ret_5d": "0.0",
            },
            "valuation_guards": {
                "pe_ttm": "10.0",
                "peg": "1.0",
                "low_pe_declining_trap": False,
                "small_cap_loss_red_flag": False,
                "st_redline_reject": False,
                "ch4_flags": [],
                "earnings_trend_status": "EARNINGS_TREND_UP",
            },
            "sector_prosperity": {
                "status": "PASS",
                "stage": "盘整/未知",
                "top_stagnation": False,
                "tail_ebb_warning": False,
                "sector_above_ma20": above_ma20,
            },
            "ch5_patterns": {
                "recent_signals_15d": [],
                "latest_bull_signal": None,
                "has_active_uptrend_break_10d": False,
                "has_negative_vol_top_15d": False,
                "recommended_stop_price_hfq": str(ma20),
                "stop_price_source": "CH7_2_MA20_FALLBACK",
            },
            "buy_checklist": {
                "tier": "NO_TOUCH",
                "pass_count": 3,
                "fail_count": 3,
                "unknown_count": 0,
            },
            "five_dim_resonance": {
                "verdict": "WAIT_NO_RESONANCE",
                "up_count": 1,
                "down_count": 1,
            },
            "v3_bank_risk": None,
        }
    return {"as_of_date": "2026-12-15", "stocks": stocks}


def _build_d7() -> dict[str, Any]:
    indices: dict[str, Any] = {}
    for code in ("000001.SH", "000300.SH", "399006.SZ"):
        indices[code] = {
            "status": "PARTIAL_PRICE_ONLY",
            "close": 4000.0,
            "ma20": 4010.0,
            "trend": {"state": "BEAR_BIAS"},
            "ladder": {"layer": "BELOW_MA60"},
            "breakdown": {"state": "NONE"},
            "amount_available": False,
        }
    return {
        "latest_full": {
            "date": "2026-09-29",
            "three_lights": {
                "volume": {"light": "YELLOW"},
                "leadership": {"light": "YELLOW"},
                "profit": {"light": "RED"},
            },
            "tradability": {"rating": "NEUTRAL"},
        },
        "latest_extension": {
            "date": "2026-12-14",
            "extension_start": "2026-09-30",
            "indices": indices,
            "lights_status": "TDX_FROZEN_AT_2026-09-29",
            "lights_reason": "TDX 成交额/宽度数据冻结于 2026-09-29。",
        },
    }


def _build_d6() -> dict[str, Any]:
    pilots: list[dict[str, Any]] = []
    for industry, theme in (
        ("半导体", "科技成长"),
        ("银行", "金融防守"),
        ("化工", "强周期代表"),
        ("通信", "AI 算力与通信"),
    ):
        pilots.append(
            {
                "industry": industry,
                "theme": theme,
                "latest_date": "2026-12-14",
                "period": "2024-2026",
                "claim_scope": "PRICE_AND_PROXY_ONLY",
                "amount_status": "UNKNOWN",
                "engine_stage_candidates": [],
                "proxy_four_state": {},
                "top_stagnation": {"triggered": False, "reasons": []},
                "tail_ebb": {
                    "tail_ebb_warning": False,
                    "sector_above_ma20": industry != "银行",
                },
            }
        )
    return {
        "latest_2026_12_14": {
            "date": "2026-12-14",
            "claim_scope": "PRICE_AND_PROXY_ONLY",
            "amount_status": "UNKNOWN",
            "pilots": pilots,
        }
    }


def _build_d5() -> dict[str, Any]:
    return {
        "cutoff": "2026-12-15T00:00:00",
        "stocks": {
            code: {
                "multiples": {},
                "branch_c": {},
                "valuation_premises": {},
            }
            for code in ("002594.SZ", "002371.SZ", "600036.SH", "002463.SZ", "002048.SZ")
        },
    }


@pytest.fixture(scope="module")
def rules() -> dict[str, Any]:
    return gate.load_discipline_rules()


@pytest.fixture(scope="module")
def ledger() -> dict[str, Any]:
    return gate.load_sample_holdings_ledger()


@pytest.fixture(scope="module")
def v4() -> dict[str, Any]:
    return _build_v4()


@pytest.fixture(scope="module")
def d7() -> dict[str, Any]:
    return _build_d7()


@pytest.fixture(scope="module")
def macro() -> dict[str, Any]:
    return {
        "records": [
            _macro_record("2026-12-14"),
            _macro_record("2026-12-15"),
            _macro_record("2026-12-16"),
            _macro_record("2026-12-17"),
        ]
    }


@pytest.fixture(scope="module")
def d6() -> dict[str, Any]:
    return _build_d6()


@pytest.fixture(scope="module")
def d5() -> dict[str, Any]:
    return _build_d5()


@pytest.fixture(scope="module")
def payload(
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    d5: dict[str, Any],
    rules: dict[str, Any],
    ledger: dict[str, Any],
    macro: dict[str, Any],
) -> dict[str, Any]:
    return gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
        macro_cycle_payload=macro,
    )


def _stock(v4: dict[str, Any], code: str = "600309.SH") -> dict[str, Any]:
    return gate.normalize_stock(v4["stocks"][code])


def _base_plan(**overrides: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "code": "600309.SH",
        "name": "万华化学",
        "as_of_date": "2026-12-15",
        "setup_type": "UPTREND_PULLBACK",
        "anchors": {"pattern_stop_price": 2200.0},
        "position_pct": 0.20,
        "proposed_total_position_pct": 0.20,
        "take_profit_method": "TARGET_LADDER",
        "entry_price_hfq": 2232.0,
        "uses_leverage_or_debt": False,
        "news_only": False,
        "chart_confirmed": True,
        "emotion_cycle_stage": "LOW_RANGE",
        "is_mainline": True,
        "reasons": [
            {"text": "六项清单全部通过且行业景气向上", "evidence_type": "FUNDAMENTAL"},
            {"text": "价格站上MA20且均线多头排列", "evidence_type": "TECHNICAL"},
            {"text": "同行业估值低于历史中位数", "evidence_type": "VALUATION"},
        ],
    }
    plan.update(overrides)
    return plan


GOOD_MARKET: dict[str, Any] = {"has_quote_verified": True, "honesty_note": "test"}


def test_packaged_configs_load_without_external_research_paths() -> None:
    config_dir = Path(gate.__file__).resolve().parent / "configs"
    assert gate.DISCIPLINE_RULES_PATH == config_dir / "v1_discipline_rules.json"
    assert gate.SAMPLE_HOLDINGS_LEDGER_PATH == config_dir / "sample_holdings_ledger.json"
    assert gate.load_discipline_rules()["status"] == "PROPOSED"
    assert (
        gate.load_sample_holdings_ledger()["demo_flag"]
        == "SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT"
    )
    source_text = MODULE_PATH.read_text(encoding="utf-8")
    assert "IDEA_Research" not in source_text
    assert "E:/" not in source_text


def test_base_plan_is_approved_for_human_sign(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    result = gate.evaluate_pre_trade_plan(_base_plan(), rules, _stock(v4), GOOD_MARKET, None)
    assert result["verdict"] == "PLAN_APPROVED_FOR_HUMAN_SIGN"
    assert all(item["status"] == "PASS" for item in result["checklist_8"])


def test_redline_no_st(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    stock = _stock(v4)
    stock["name"] = "*ST测试"
    result = gate.evaluate_pre_trade_plan(
        _base_plan(name="*ST测试"), rules, stock, GOOD_MARKET, None
    )
    assert "NO_ST" in result["redlines"]["blocked_ids"]
    assert result["verdict"] == "PLAN_BLOCKED_BY_REDLINE"


def test_redline_no_mid_downtrend_catch(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    stock = _stock(v4)
    stock["close_above_ma20"] = False
    stock["ch5_recent_sorted"] = []
    stock["has_active_uptrend_break_10d"] = False
    result = gate.evaluate_pre_trade_plan(_base_plan(), rules, stock, GOOD_MARKET, None)
    assert "NO_MID_DOWNTREND_CATCH" in result["redlines"]["blocked_ids"]

    stock2 = copy.deepcopy(stock)
    stock2["ch5_recent_sorted"] = [
        {
            "trade_date": "2026-12-10",
            "pattern_id": "DOWNTREND_CONFIRM",
            "signal_type": "CONFIRM",
            "direction": "BULL",
            "stop_price": 2100.0,
        }
    ]
    result2 = gate.evaluate_pre_trade_plan(_base_plan(), rules, stock2, GOOD_MARKET, None)
    assert "NO_MID_DOWNTREND_CATCH" not in result2["redlines"]["blocked_ids"]


def test_redline_no_full_position_and_batching_plan(
    rules: dict[str, Any], v4: dict[str, Any]
) -> None:
    result = gate.evaluate_pre_trade_plan(
        _base_plan(position_pct=0.25), rules, _stock(v4), GOOD_MARKET, None
    )
    assert "NO_FULL_POSITION" in result["redlines"]["blocked_ids"]
    assert result["redlines"]["batching_plan"]
    result2 = gate.evaluate_pre_trade_plan(
        _base_plan(position_pct=0.20, proposed_total_position_pct=0.95),
        rules,
        _stock(v4),
        GOOD_MARKET,
        None,
    )
    assert "NO_FULL_POSITION" in result2["redlines"]["blocked_ids"]


def test_redline_no_chase_acceleration(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    stock = _stock(v4)
    stock["bias_ma20"] = 0.30
    result = gate.evaluate_pre_trade_plan(_base_plan(), rules, stock, GOOD_MARKET, None)
    assert "NO_CHASE_ACCELERATION" in result["redlines"]["blocked_ids"]


def test_redline_discipline_plan_required(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    result = gate.evaluate_pre_trade_plan(
        _base_plan(take_profit_method=None), rules, _stock(v4), GOOD_MARKET, None
    )
    assert "DISCIPLINE_PLAN_REQUIRED" in result["redlines"]["blocked_ids"]
    result2 = gate.evaluate_pre_trade_plan(
        _base_plan(setup_type=None), rules, _stock(v4), GOOD_MARKET, None
    )
    assert "DISCIPLINE_PLAN_REQUIRED" in result2["redlines"]["blocked_ids"]


def test_redline_no_leverage(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    result = gate.evaluate_pre_trade_plan(
        _base_plan(uses_leverage_or_debt=True), rules, _stock(v4), GOOD_MARKET, None
    )
    assert "NO_LEVERAGE_BORROWED_MONEY" in result["redlines"]["blocked_ids"]


def test_redline_no_rumor_without_chart(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    result = gate.evaluate_pre_trade_plan(
        _base_plan(news_only=True, chart_confirmed=False),
        rules,
        _stock(v4),
        GOOD_MARKET,
        None,
    )
    assert "NO_RUMOR_WITHOUT_CHART" in result["redlines"]["blocked_ids"]
    result2 = gate.evaluate_pre_trade_plan(
        _base_plan(news_only=True, chart_confirmed=True),
        rules,
        _stock(v4),
        GOOD_MARKET,
        None,
    )
    assert "NO_RUMOR_WITHOUT_CHART" not in result2["redlines"]["blocked_ids"]


def test_vague_reasons_are_rejected(rules: dict[str, Any]) -> None:
    audit = gate.audit_reasons(
        [
            {"text": "看好长期", "evidence_type": "FUNDAMENTAL"},
            {"text": "听说要涨", "evidence_type": "FUNDAMENTAL"},
            {"text": "感觉会涨", "evidence_type": "TECHNICAL"},
        ],
        rules,
    )
    assert audit["passed"] is False
    assert audit["vague_detected"] is True
    assert all(not r["valid"] for r in audit["reasons"])
    assert any("REASON_TOO_VAGUE" in r["issues"] for r in audit["reasons"])


def test_three_substantive_reasons_pass(rules: dict[str, Any]) -> None:
    audit = gate.audit_reasons(
        [
            {"text": "六项清单全部通过且行业景气向上", "evidence_type": "FUNDAMENTAL"},
            {"text": "价格站上MA20且均线多头排列", "evidence_type": "TECHNICAL"},
            {"text": "同行业估值低于历史中位数", "evidence_type": "VALUATION"},
        ],
        rules,
    )
    assert audit["passed"] is True
    assert audit["valid_count"] == 3


def test_fewer_than_three_reasons_fails(rules: dict[str, Any]) -> None:
    audit = gate.audit_reasons(
        [{"text": "六项清单全部通过且行业景气向上", "evidence_type": "FUNDAMENTAL"}],
        rules,
    )
    assert audit["passed"] is False


_ANCHORS: dict[str, dict[str, float]] = {
    "UPTREND_PULLBACK": {"pattern_stop_price": 2200.3387},
    "DOWNTREND_BREAKOUT": {"pattern_stop_price": 2150.0},
    "BIG_YANG_HOLD": {"big_yang_midpoint": 2100.0},
    "PLATFORM_BREAKOUT": {"platform_top": 2050.0},
    "BREAKAWAY_GAP": {"gap_bottom": 2080.0},
    "INVERTED_HAMMER_CONFIRM": {"inverted_hammer_low": 2020.0},
    "BOX_BREAKOUT": {"box_lower": 2000.0},
    "MA20_GENERIC": {"ma20": 2204.0691},
}


@pytest.mark.parametrize("setup_type", sorted(_ANCHORS))
def test_eight_setup_stop_calculation_and_conversion(
    rules: dict[str, Any], v4: dict[str, Any], setup_type: str
) -> None:
    stock = _stock(v4)
    anchors = _ANCHORS[setup_type]
    result = gate.compute_stop_plan(setup_type, stock, rules, anchors=anchors)
    assert result["status"] == "OK"
    expected_hfq = round(float(next(iter(anchors.values()))), 4)
    assert result["stop_price_hfq"] == expected_hfq
    ratio = stock["raw_close"] / stock["hfq_close"]
    assert result["stop_price_raw_ref"] == round(expected_hfq * ratio, 4)
    assert result["conversion_method"] == "SAME_DAY_RAW_OVER_HFQ_RATIO"
    assert result["same_day_ratio_raw_over_hfq"] == round(ratio, 8)
    assert result["stop_distance_pct"] == round(expected_hfq / stock["hfq_close"] - 1.0, 6)


def test_missing_anchor_falls_back_to_ma20(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    stock = _stock(v4)
    result = gate.compute_stop_plan("UPTREND_PULLBACK", stock, rules, anchors={})
    assert result["status"] == "OK"
    assert result["fallback_used"] is True
    assert result["stop_price_hfq"] == round(stock["ma20_hfq"], 4)


def test_demo_holdings_cover_three_verdicts(payload: dict[str, Any]) -> None:
    holdings = {h["code"]: h for h in payload["holdings_audit"]["holdings"]}
    assert holdings["600309.SH"]["verdict"] == "HOLD_HEALTHY"
    assert holdings["002371.SZ"]["verdict"] == "TRIM_HALF_WARN"
    assert holdings["601138.SH"]["verdict"] == "EXIT_TRIGGERED"
    assert holdings["601818.SH"]["verdict"] == "EXIT_TRIGGERED"
    counts = payload["holdings_audit"]["summary"]["verdict_counts"]
    assert counts["HOLD_HEALTHY"] >= 1
    assert counts["TRIM_HALF_WARN"] >= 1
    assert counts["EXIT_TRIGGERED"] >= 2


def test_healthy_holding_has_zero_triggers(payload: dict[str, Any]) -> None:
    holding = next(x for x in payload["holdings_audit"]["holdings"] if x["code"] == "600309.SH")
    assert holding["triggered_ids"] == []
    assert all(not t["triggered"] for t in holding["triggers"])


def test_exit_holdings_have_expected_triggers(payload: dict[str, Any]) -> None:
    by_code = {h["code"]: h for h in payload["holdings_audit"]["holdings"]}
    assert "S2_HARD_STOP_BREACHED" in by_code["601138.SH"]["triggered_ids"]
    assert "S6_FIVE_DIM_GE3_DOWN" in by_code["601138.SH"]["triggered_ids"]
    assert "S5_LOGIC_FUNDAMENTAL_BREAK" in by_code["601818.SH"]["triggered_ids"]
    assert "S6_FIVE_DIM_GE3_DOWN" in by_code["601818.SH"]["triggered_ids"]


def test_holdings_stop_conversion_uses_same_day_ratio(payload: dict[str, Any]) -> None:
    for holding in payload["holdings_audit"]["holdings"]:
        ratio = holding["raw_close"] / holding["hfq_close"]
        assert holding["same_day_ratio_raw_over_hfq"] == round(ratio, 8)
        assert holding["locked_stop_price_raw_ref"] == round(
            holding["locked_stop_price_hfq"] * ratio, 4
        )
        assert holding["suggested_trailing_stop_raw_ref"] == round(
            holding["suggested_trailing_stop_hfq"] * ratio, 4
        )
        assert holding["conversion_method"] == "SAME_DAY_RAW_OVER_HFQ_RATIO"


def _single_holding_ledger(code: str, **overrides: Any) -> dict[str, Any]:
    holding: dict[str, Any] = {
        "holding_id": "TEST-H001",
        "synthetic_demo": True,
        "demo_flag": "SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT",
        "code": code,
        "name": "test",
        "entry_date": "2026-11-01",
        "entry_price_hfq": 100.0,
        "locked_stop_price_hfq": 50.0,
        "first_target_price_hfq": 9999.0,
        "highest_hfq_since_entry": 100.0,
        "position_pct": 0.2,
        "take_profit_method": "TARGET_LADDER",
    }
    holding.update(overrides)
    return {"holdings": [holding]}


def test_s3_top_pattern_triggers_trim(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    v4_mod = copy.deepcopy(v4)
    v4_mod["stocks"]["600309.SH"]["ch5_patterns"]["recent_signals_15d"] = [
        {
            "trade_date": "2026-12-14",
            "pattern_id": "SHOOTING_STAR_TOP",
            "signal_type": "WARN",
            "direction": "BEAR",
            "stop_price": 2200.0,
        }
    ]
    result = gate.audit_holdings_post_close(
        _single_holding_ledger("600309.SH"),
        v4_mod,
        rules,
        gate.build_market_context(d7),
        gate.build_sector_context(d6),
    )
    holding = result["holdings"][0]
    assert "S3_TOP_PATTERN" in holding["triggered_ids"]
    assert holding["verdict"] == "TRIM_HALF_WARN"


def test_s7_sector_warning_and_market_breakdown(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    d6_mod = copy.deepcopy(d6)
    for pilot in d6_mod["latest_2026_12_14"]["pilots"]:
        if pilot["industry"] == "化工":
            pilot["top_stagnation"] = {"triggered": True, "reasons": ["TEST"]}
    result = gate.audit_holdings_post_close(
        _single_holding_ledger("600309.SH"),
        v4,
        rules,
        gate.build_market_context(d7),
        gate.build_sector_context(d6_mod),
    )
    holding = result["holdings"][0]
    assert "S7_SECTOR_OR_MARKET_WARNING" in holding["triggered_ids"]
    assert holding["verdict"] == "TRIM_HALF_WARN"

    d7_mod = copy.deepcopy(d7)
    for node in d7_mod["latest_extension"]["indices"].values():
        node["breakdown"]["state"] = "CONFIRMED"
    result2 = gate.audit_holdings_post_close(
        _single_holding_ledger("600309.SH"),
        v4,
        rules,
        gate.build_market_context(d7_mod),
        gate.build_sector_context(d6),
    )
    holding2 = result2["holdings"][0]
    assert "S7_SECTOR_OR_MARKET_WARNING" in holding2["triggered_ids"]
    assert holding2["verdict"] == "EXIT_TRIGGERED"


def test_s4_trailing_stop_breach_is_exit(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    result = gate.audit_holdings_post_close(
        _single_holding_ledger(
            "600309.SH",
            locked_stop_price_hfq=1000.0,
            highest_hfq_since_entry=2600.0,
        ),
        v4,
        rules,
        gate.build_market_context(d7),
        gate.build_sector_context(d6),
    )
    holding = result["holdings"][0]
    assert "S4_TRAILING_OR_TARGET" in holding["triggered_ids"]
    assert holding["verdict"] == "EXIT_TRIGGERED"


def test_s5_bank_warning_is_trim_not_exit(
    rules: dict[str, Any], v4: dict[str, Any], d7: dict[str, Any], d6: dict[str, Any]
) -> None:
    v4_mod = copy.deepcopy(v4)
    stock = v4_mod["stocks"]["600036.SH"]
    stock["v3_bank_risk"] = {
        "status": "BANK_WARN",
        "risk_flags": [],
        "warnings": ["NIM_COMPRESSED(1.28%<1.4%)"],
        "metrics": {},
    }
    stock["technical_snapshot"]["close_above_ma20"] = True
    stock["ch5_patterns"]["has_active_uptrend_break_10d"] = False
    stock["ch5_patterns"]["recent_signals_15d"] = []
    stock["five_dim_resonance"]["down_count"] = 0
    stock["valuation_guards"]["low_pe_declining_trap"] = False
    stock["v3_fundamental_status"] = "FUND_STRONG"
    result = gate.audit_holdings_post_close(
        _single_holding_ledger("600036.SH"),
        v4_mod,
        rules,
        gate.build_market_context(d7),
        gate.build_sector_context(d6),
    )
    holding = result["holdings"][0]
    assert "S5_LOGIC_FUNDAMENTAL_BREAK" in holding["triggered_ids"]
    assert holding["verdict"] == "TRIM_HALF_WARN"


def test_missing_upstream_is_unknown_not_pass(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    market = gate.build_market_context(None)
    sector = gate.build_sector_context(None)
    assert market["status"] == "UNKNOWN"
    assert market["has_quote_verified"] is None
    assert sector["status"] == "UNKNOWN"
    result = gate.evaluate_pre_trade_plan(_base_plan(), rules, _stock(v4), market, sector)
    item = next(i for i in result["checklist_8"] if i["id"] == "1_market_has_quote")
    assert item["status"] == "UNKNOWN"
    assert result["verdict"] != "PLAN_APPROVED_FOR_HUMAN_SIGN"


def test_real_market_extension_lights_are_honestly_unknown(d7: dict[str, Any]) -> None:
    market = gate.build_market_context(d7)
    assert market["lights_status"] == "TDX_FROZEN_AT_2026-09-29"
    assert market["extension_three_lights"] == {
        "volume": "UNKNOWN",
        "leadership": "UNKNOWN",
        "profit": "UNKNOWN",
    }
    assert market["stale_latest_full_date"] == "2026-09-29"
    assert market["has_quote_verified"] is None


def test_non_pilot_valuation_band_label(d5: dict[str, Any]) -> None:
    assert gate.valuation_band_for("000063.SZ", d5)["status"] == "VALUATION_BAND_NOT_IN_PILOT"
    assert gate.valuation_band_for("002594.SZ", d5)["status"] == "IN_PILOT"
    assert gate.valuation_band_for("000063.SZ", None)["status"] == "UNKNOWN"


def test_sector_unknown_for_uncovered_industry(d6: dict[str, Any]) -> None:
    ctx = gate.build_sector_context(d6)
    assert gate.sector_for_industry(ctx, "汽车")["status"] == "UNKNOWN"
    assert gate.sector_for_industry(ctx, "化工")["status"] == "LOADED"


def test_mindset_mapping_and_weekend_review(rules: dict[str, Any]) -> None:
    assert len(rules["mindset_scenarios"]) == 7
    assert gate.select_mindset_scenarios("HOLD_HEALTHY") == ["ITCHY_HANDS"]
    assert gate.select_mindset_scenarios("TRIM_HALF_WARN") == ["SOLD_TOO_EARLY"]
    exit_cards = gate.select_mindset_scenarios("EXIT_TRIGGERED", ["S2_HARD_STOP_BREACHED"])
    assert "TRAPPED" in exit_cards and "STOPPED_THEN_REBOUND" in exit_cards
    assert sum(int(s["minutes"]) for s in rules["weekend_review_10min"]) == 10


def test_holdings_attach_mindset_cards(payload: dict[str, Any]) -> None:
    for holding in payload["holdings_audit"]["holdings"]:
        assert holding["mindset_cards"], holding["code"]


def test_precheck_34_distribution(payload: dict[str, Any]) -> None:
    summary = payload["pre_trade_precheck"]["summary"]
    assert summary["total"] == 34
    assert summary["redline_passed"] + summary["redline_blocked"] == 34
    assert summary["blocked_by_redline"].get("NO_MID_DOWNTREND_CATCH") == 16
    assert summary["valuation_band_counts"] == {
        "IN_PILOT": 5,
        "VALUATION_BAND_NOT_IN_PILOT": 29,
    }
    rows = payload["pre_trade_precheck"]["stocks"]
    assert all(row["stop_plan"]["status"] == "OK" for row in rows)
    assert all(
        row["stop_plan"]["conversion_method"] == "SAME_DAY_RAW_OVER_HFQ_RATIO" for row in rows
    )


def test_governance_contract(payload: dict[str, Any]) -> None:
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert payload["live_execution_blocked"] is True
    assert (
        payload["holdings_audit"]["summary"]["demo_flag"]
        == "SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT"
    )
    assert all(h["synthetic_demo"] is True for h in payload["holdings_audit"]["holdings"])


def test_module_and_runner_have_no_network_imports() -> None:
    banned = ("urllib", "requests", "httpx", "http.client", "socket", "baostock")
    text = MODULE_PATH.read_text(encoding="utf-8")
    for token in banned:
        assert f"import {token}" not in text
        assert f"from {token}" not in text


def test_build_workbench_makes_no_socket_calls(
    monkeypatch: pytest.MonkeyPatch,
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    d5: dict[str, Any],
    rules: dict[str, Any],
    ledger: dict[str, Any],
) -> None:
    import socket

    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("network call attempted")

    monkeypatch.setattr(socket, "socket", boom)
    result = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
    )
    assert result["status"] == "PROPOSED"


def test_html_has_no_external_links_and_three_tabs(payload: dict[str, Any]) -> None:
    html = gate.render_html(payload)
    assert "http://" not in html
    assert "https://" not in html
    assert "<link" not in html.lower()
    assert re.search(r"\ssrc\s*=", html) is None
    assert "fetch(" not in html
    assert "XMLHttpRequest" not in html
    assert "__DATA__" not in html
    assert 'data-tab="pre"' in html
    assert 'data-tab="hold"' in html
    assert 'data-tab="mind"' in html
    assert "SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT" in html


def test_payload_is_json_serializable(payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "idea009.discipline-gate-workbench@0.1" in encoded


def test_package_d_industry_supply_hook_advisory_vs_signed_off(
    v4: dict[str, Any], rules: dict[str, Any], ledger: dict[str, Any]
) -> None:
    wanhua_only: dict[str, Any] = {
        "holdings": [h for h in ledger["holdings"] if h["code"] == "600309.SH"]
    }
    seed_supply: dict[str, Any] = {
        "as_of_date": "2026-12-15",
        "discipline_hooks_by_industry": {
            "化工": {
                "industry": "化工",
                "supply_exit_warn": True,
                "supply_warn_reasons": ["COUNTDOWN_PRE_PRICING_EXIT_WINDOW"],
                "adapter_mode": "MANUAL_LEDGER_PENDING_IDEA002",
                "conclude_alone_allowed": False,
                "resonance_state": "SUPPLY_CONFLICT_REVIEW",
                "human_signed_off": False,
            }
        },
        "industries": {"化工": {"supply_stage": "APPROACHING_BALANCE"}},
    }
    res_seed = gate.audit_holdings_post_close(
        wanhua_only, v4, rules, None, None, None, industry_supply_payload=seed_supply
    )
    holding_seed = res_seed["holdings"][0]
    assert holding_seed["verdict"] == "HOLD_HEALTHY"
    checklist_seed = next(
        c for c in holding_seed["post_close_checklist"] if c["id"] == "4_supply_demand_not_balanced"
    )
    assert checklist_seed["status"] == "ADVISORY_PENDING_HUMAN_SIGNOFF"

    signed_supply = copy.deepcopy(seed_supply)
    signed_supply["discipline_hooks_by_industry"]["化工"]["human_signed_off"] = True
    res_signed = gate.audit_holdings_post_close(
        wanhua_only, v4, rules, None, None, None, industry_supply_payload=signed_supply
    )
    holding_signed = res_signed["holdings"][0]
    assert holding_signed["verdict"] == "TRIM_HALF_WARN"
    assert "S5_INDUSTRY_SUPPLY_BALANCE_WARN" in holding_signed["triggered_ids"]
    checklist_signed = next(
        c
        for c in holding_signed["post_close_checklist"]
        if c["id"] == "4_supply_demand_not_balanced"
    )
    assert checklist_signed["status"] == "FAIL"

    res_none = gate.audit_holdings_post_close(
        wanhua_only, v4, rules, None, None, None, industry_supply_payload=None
    )
    checklist_none = next(
        c
        for c in res_none["holdings"][0]["post_close_checklist"]
        if c["id"] == "4_supply_demand_not_balanced"
    )
    assert checklist_none["status"] == "UNKNOWN"


def test_macro_cycle_strict_pit_cutoff_ignores_future(
    rules: dict[str, Any], macro: dict[str, Any]
) -> None:
    ctx = gate.build_macro_cycle_context(macro, "2026-12-15", rules)
    assert ctx["status"] == "OK"
    assert ctx["selected_record_date"] == "2026-12-15"
    assert ctx["lookahead_excluded_count"] == 2
    assert ctx["slow_clock_zone"] == "NEUTRAL_ZONE"
    assert ctx["dual_clock_regime"] == "STRUCTURAL_SWING_REGIME"
    assert ctx["cap_tightened"] is False
    assert ctx["effective_total_position_max_pct"] == 0.90

    synthetic: dict[str, Any] = {
        "records": [
            _macro_record("2026-12-14"),
            _macro_record("2026-12-15"),
            _macro_record(
                "2026-12-16",
                zone="OVERHEATED_ALERT_ZONE",
                regime="CYCLE_TOP_RISK_ALERT",
            ),
        ]
    }
    first = gate.build_macro_cycle_context(synthetic, "2026-12-15", rules)
    assert first["selected_record_date"] == "2026-12-15"
    assert first["cap_tightened"] is False

    mutated = copy.deepcopy(synthetic)
    mutated["records"][2]["slow_clock_zone"] = "DEEP_VALUE_ZONE"
    mutated["records"][2]["dual_clock"]["regime"] = "CYCLE_BOTTOM_RESONANCE"
    second = gate.build_macro_cycle_context(mutated, "2026-12-15", rules)
    assert second == first

    third = gate.build_macro_cycle_context(mutated, "2026-12-16", rules)
    assert third["selected_record_date"] == "2026-12-16"
    assert third["slow_clock_zone"] == "DEEP_VALUE_ZONE"


def test_overheated_zone_and_cycle_top_tighten_cap_to_60_and_warn(
    rules: dict[str, Any], v4: dict[str, Any], ledger: dict[str, Any]
) -> None:
    cases = (
        ("OVERHEATED_ALERT_ZONE", "STRUCTURAL_SWING_REGIME"),
        ("NEUTRAL_ZONE", "CYCLE_TOP_RISK_ALERT"),
    )
    for zone, regime in cases:
        macro_hot: dict[str, Any] = {
            "records": [_macro_record("2026-12-15", zone=zone, regime=regime)]
        }
        market_ctx = gate.build_market_context(
            None, macro_payload=macro_hot, as_of_date="2026-12-15", rules=rules
        )
        assert market_ctx["macro_cycle"]["cap_tightened"] is True
        assert market_ctx["macro_cycle"]["effective_total_position_max_pct"] == 0.60
        plan = _base_plan(proposed_total_position_pct=0.70)
        res = gate.evaluate_pre_trade_plan(plan, rules, _stock(v4), market_ctx, None)
        cap = res["macro_position_cap"]
        assert cap["cap_tightened"] is True
        assert cap["effective_total_position_max_pct"] == 0.60
        assert cap["exceeds_cap"] is True
        assert cap["warn_code"] == "MACRO_CYCLE_TOP_CAP_WARN"
        assert "MACRO_CYCLE_TOP_CAP_WARN" in [w["code"] for w in res["warnings"]]
        assert "NO_FULL_POSITION" not in res["redlines"]["blocked_ids"]
        res_over = gate.evaluate_pre_trade_plan(
            _base_plan(position_pct=0.20, proposed_total_position_pct=0.95),
            rules,
            _stock(v4),
            market_ctx,
            None,
        )
        assert "NO_FULL_POSITION" in res_over["redlines"]["blocked_ids"]

    macro_hot = {
        "records": [
            _macro_record(
                "2026-12-15",
                zone="OVERHEATED_ALERT_ZONE",
                regime="CYCLE_TOP_RISK_ALERT",
            )
        ]
    }
    market_hot = gate.build_market_context(
        None, macro_payload=macro_hot, as_of_date="2026-12-15", rules=rules
    )
    res_h = gate.audit_holdings_post_close(ledger, v4, rules, market_hot, None, None)
    summary = res_h["summary"]
    assert summary["portfolio_total_position_pct"] == 0.8
    assert summary["macro_position_cap"]["cap_tightened"] is True
    assert summary["macro_position_cap"]["effective_total_position_max_pct"] == 0.60
    assert summary["macro_position_cap"]["warn_code"] == "MACRO_CYCLE_TOP_CAP_WARN"
    assert summary["warnings"]
    assert res_h["holdings"][0]["macro_position_cap"]["effective_total_position_max_pct"] == 0.60


def test_left_value_wait_right_and_bottom_resonance_notes(rules: dict[str, Any]) -> None:
    macro_left: dict[str, Any] = {
        "records": [
            _macro_record("2026-12-15", zone="DEEP_VALUE_ZONE", regime="LEFT_VALUE_WAIT_RIGHT")
        ]
    }
    ctx = gate.build_macro_cycle_context(macro_left, "2026-12-15", rules)
    assert ctx["left_value_wait_right_alert"] is True
    assert "防左侧过早满仓" in ctx["left_value_wait_right_note"]
    assert "右侧红线" in ctx["left_value_wait_right_note"]
    assert ctx["cap_tightened"] is False

    macro_bottom: dict[str, Any] = {
        "records": [
            _macro_record("2026-12-15", zone="DEEP_VALUE_ZONE", regime="CYCLE_BOTTOM_RESONANCE")
        ]
    }
    ctx2 = gate.build_macro_cycle_context(macro_bottom, "2026-12-15", rules)
    assert ctx2["bottom_resonance_alert"] is True
    assert "共振" in ctx2["bottom_resonance_note"]

    macro_def: dict[str, Any] = {
        "records": [
            _macro_record(
                "2026-12-15",
                zone="DEEP_VALUE_ZONE",
                regime="STRUCTURAL_SWING_REGIME",
                fast_bias="BEAR_BIAS",
            )
        ]
    }
    ctx3 = gate.build_macro_cycle_context(macro_def, "2026-12-15", rules)
    assert ctx3["left_value_wait_right_alert"] is True


def test_macro_cycle_missing_degrades_gracefully(
    rules: dict[str, Any],
    v4: dict[str, Any],
    d7: dict[str, Any],
    d6: dict[str, Any],
    d5: dict[str, Any],
    ledger: dict[str, Any],
) -> None:
    ctx = gate.build_macro_cycle_context(None, "2026-12-15", rules)
    assert ctx["status"] == "UNKNOWN"
    assert ctx["effective_total_position_max_pct"] == 0.90
    assert ctx["cap_tightened"] is False
    assert ctx["reason"] == "IDEA007_MACRO_INPUT_MISSING"

    no_records = {"records": [_macro_record("2026-12-20")]}
    ctx2 = gate.build_macro_cycle_context(no_records, "2026-12-15", rules)
    assert ctx2["status"] == "UNKNOWN"
    assert ctx2["reason"] == "NO_RECORD_ON_OR_BEFORE_AS_OF_DATE"

    payload_no_macro = gate.build_workbench(
        v4_payload=v4,
        market_payload=d7,
        sector_payload=d6,
        valuation_payload=d5,
        rules=rules,
        ledger=ledger,
    )
    assert payload_no_macro["market_context"]["macro_cycle"]["status"] == "UNKNOWN"
    assert payload_no_macro["pre_trade_precheck"]["summary"]["redline_passed"] == 18
    assert payload_no_macro["holdings_audit"]["summary"]["verdict_counts"] == {
        "HOLD_HEALTHY": 1,
        "TRIM_HALF_WARN": 1,
        "EXIT_TRIGGERED": 2,
    }


def test_opportunity_cost_check_and_sell_vs_stop_distinction(payload: dict[str, Any]) -> None:
    holdings = {h["code"]: h for h in payload["holdings_audit"]["holdings"]}
    for holding in holdings.values():
        occ = holding["opportunity_cost_check"]
        assert occ["question"] == "如果我现在空仓，按今日价格与基本面逻辑，还愿意买入它吗？"
        assert "情绪化割肉" in occ["sell_vs_stop_distinction"]
        assert "规则化止损" in occ["sell_vs_stop_distinction"]

    healthy = holdings["600309.SH"]["opportunity_cost_check"]
    assert healthy["rule_based_exit"] is False
    assert healthy["emotional_sell_warning"] is True
    assert "情绪化割肉" in healthy["guidance"]

    exit_h = holdings["601138.SH"]["opportunity_cost_check"]
    assert exit_h["rule_based_exit"] is True
    assert exit_h["hard_exit_triggered"] is True
    assert "规则化止损" in exit_h["guidance"]
    assert "不是情绪化割肉" in exit_h["guidance"]

    trim_h = holdings["002371.SZ"]["opportunity_cost_check"]
    assert trim_h["rule_based_exit"] is True
    assert "减半" in trim_h["guidance"]


def test_fear_bias_reverse_reminders(rules: dict[str, Any], v4: dict[str, Any]) -> None:
    high = gate.evaluate_fear_bias(
        "FEAR_MISSING_OUT",
        bias_ma20=0.20,
        slow_clock_zone="OVERHEATED_ALERT_ZONE",
        rules=rules,
    )
    assert high["label"] == "恐惧踏空"
    assert "踏空焦虑" in high["reminders"][0]
    assert "追高" in high["reminders"][0]

    deep = gate.evaluate_fear_bias(
        "FEAR_BEING_TRAPPED", slow_clock_zone="DEEP_VALUE_ZONE", rules=rules
    )
    assert deep["label"] == "恐惧套牢"
    assert "情绪化割" in deep["reminders"][0]
    assert "低位" in deep["reminders"][0]

    unrated = gate.evaluate_fear_bias("UNRATED", rules=rules)
    assert unrated["label"] == "未自评"
    assert "未完成情绪自评" in unrated["reminders"][0]

    rule_based = gate.evaluate_fear_bias("FEAR_BEING_TRAPPED", rule_based_exit=True, rules=rules)
    assert "规则化" in rule_based["reminders"][0]

    res = gate.evaluate_pre_trade_plan(
        _base_plan(fear_bias="FEAR_MISSING_OUT"),
        rules,
        _stock(v4),
        GOOD_MARKET,
        None,
    )
    assert res["fear_bias_check"]["fear_bias"] == "FEAR_MISSING_OUT"
    assert res["fear_bias_check"]["label"] == "恐惧踏空"


def test_html_macro_slow_clock_zero_external_and_no_stop_weakening(
    payload: dict[str, Any],
) -> None:
    html = gate.render_html(payload)
    assert "http://" not in html
    assert "https://" not in html
    assert "<link" not in html.lower()
    assert re.search(r"\ssrc\s*=", html) is None
    assert "fetch(" not in html
    assert "XMLHttpRequest" not in html
    assert "慢时钟" in html
    assert "总仓位上限" in html
    assert "中性区" in html
    assert "结构性摆动" in html
    assert "机会成本" in html
    assert "恐惧踏空" in html
    assert "恐惧套牢" in html

    markdown = gate.render_markdown(payload)
    assert "慢时钟" in markdown
    assert "机会成本自检" in markdown

    holdings = {h["code"]: h for h in payload["holdings_audit"]["holdings"]}
    assert holdings["600309.SH"]["verdict"] == "HOLD_HEALTHY"
    assert holdings["600309.SH"]["locked_stop_price_hfq"] == 2000.0
    assert holdings["601138.SH"]["verdict"] == "EXIT_TRIGGERED"
    assert "S2_HARD_STOP_BREACHED" in holdings["601138.SH"]["triggered_ids"]
    assert "S6_FIVE_DIM_GE3_DOWN" in holdings["601818.SH"]["triggered_ids"]
    assert payload["pre_trade_precheck"]["summary"]["redline_passed"] == 18
    assert payload["pre_trade_precheck"]["summary"]["redline_blocked"] == 16
    macro_ctx = payload["market_context"]["macro_cycle"]
    assert macro_ctx["status"] == "OK"
    assert macro_ctx["effective_total_position_max_pct"] == 0.90
    assert macro_ctx["selected_record_date"] == "2026-12-15"
