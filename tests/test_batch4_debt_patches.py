"""Batch 4 · PR-B4-2 regression tests: diagnosis thresholds + custom research equity.

Covers:
  1. ``v1_diagnosis_thresholds.json`` exists with full governance flags, all 28
     externalized thresholds match the previous hard-coded defaults exactly,
     LF-normalised hash is stable, loader cache is read-only/defensive, and a
     custom override file drives module constants after reload.
  2. ``compute_risk_block`` / ``analyze_m25`` accept optional
     ``account_equity_yuan``: 500,000 yuan scales the 1% risk ruler and the 20%
     initial-position cap 5x, still floors to 100-share/unit lots, keeps ETF
     ``份`` vs stock ``股``, keeps the 100,000 yuan default when ``None``, and
     raises ``ValueError`` for 0 / negative / NaN / inf / bool.
  3. ``wyckoff_adapter.build_risk_ruler_reference`` (and
     ``_build_risk_ruler_reference``) pass ``account_equity_yuan`` through,
     read equity from ``risk.sizing`` when present, preserve ``股``/``份`` and
     ``live_execution_blocked=True``, and emit zero banned actor phrases.
"""

from __future__ import annotations

import importlib
import json
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.research_audit import wyckoff_adapter as wa
from trading_system.research_audit.wyckoff_adapter import (
    _build_risk_ruler_reference,
    build_risk_ruler_reference,
)
from trading_system.stock_diagnosis import (
    DEFAULT_DIAGNOSIS_THRESHOLDS_PATH,
    load_diagnosis_thresholds,
    v2_evaluators,
)
from trading_system.stock_diagnosis import engine as diagnosis_engine
from trading_system.stock_diagnosis import thresholds as diagnosis_thresholds
from trading_system.supply_demand import (
    WyckoffBar,
    analyze_m25,
    compute_risk_block,
    load_books_config,
)
from trading_system.supply_demand.governance import (
    BANNED_ACTOR_PHRASES,
    assert_no_unsourced_actor_claims,
)

EXPECTED_DIAGNOSIS_CONFIG_LF_SHA_SHORT = "9fed56abc49d"

EXPECTED_ENGINE_THRESHOLDS: dict[str, int | float] = {
    "MIN_BARS_FOR_TIMING": 20,
    "ETF_MIN_AVG20_AMOUNT_FALLBACK": 50_000_000.0,
    "CHASE_BIAS_WARN_THRESHOLD": 0.15,
    "CHASE_BIAS_BLOCK_THRESHOLD": 0.25,
    "RECENT_SIGNAL_WINDOW": 20,
}

EXPECTED_V2_THRESHOLDS: dict[str, int | float] = {
    "V2_GOODWILL_BLOCK_RATIO": 0.40,
    "V2_GOODWILL_WARN_RATIO": 0.25,
    "V2_HIGH_DEBT_RATIO_PCT": 75.0,
    "V2_LOW_PE_TRAP_MAX_PE": 15.0,
    "V2_CASH_QUALITY_MIN": 0.8,
    "V2_SEVERE_CASH_QUALITY": 0.3,
    "V2_ADJUSTED_PROFIT_COLLAPSE_YOY": -0.5,
    "V2_BANK_NPL_WARN_PCT": 2.0,
    "V2_BANK_NPL_BLOCK_PCT": 3.0,
    "V2_BANK_PROVISION_WARN_PCT": 150.0,
    "V2_BANK_PROVISION_BLOCK_PCT": 120.0,
    "V2_BANK_CORE_TIER1_WARN_PCT": 8.5,
    "V2_BANK_CORE_TIER1_BLOCK_PCT": 7.5,
    "V2_HOLDER_WINDOW_DAYS": 90,
    "V2_HOLDER_MAJOR_REDUCTION_RATIO_PCT": 1.0,
    "V2_FORECAST_WINDOW_DAYS": 120,
    "V2_UNLOCK_HORIZON_DAYS": 90,
    "V2_UNLOCK_NEAR_TERM_DAYS": 30,
    "V2_UNLOCK_LARGE_TOTAL_SHARES_RATIO": 5.0,
    "V2_UNLOCK_LARGE_FREE_RATIO": 10.0,
    "V2_PLEDGE_BLOCK_RATIO": 50.0,
    "V2_PLEDGE_WARN_RATIO": 30.0,
    "V2_UNLOCK_PIT_TOLERANCE_DAYS": 7,
}


# ---------------------------------------------------------------------------
# 1. Externalized stock_diagnosis thresholds
# ---------------------------------------------------------------------------


def test_thresholds_config_exists_governance_and_exact_28_defaults() -> None:
    assert DEFAULT_DIAGNOSIS_THRESHOLDS_PATH.exists()
    assert DEFAULT_DIAGNOSIS_THRESHOLDS_PATH.name == "v1_diagnosis_thresholds.json"
    raw: Any = json.loads(DEFAULT_DIAGNOSIS_THRESHOLDS_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    config: dict[str, Any] = raw
    assert config["schema"] == "trading_system.stock_diagnosis.thresholds@0.1"
    assert config["config_id"] == "v1_diagnosis_thresholds"
    assert config["status"] == "PROPOSED"
    assert config["authority"] is False
    assert config["investment_value"] == "UNKNOWN"
    assert config["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert config["live_execution_blocked"] is True
    assert config["broker_connected"] is False
    assert diagnosis_thresholds.GOVERNANCE_LABELS == {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "live_execution_blocked": True,
        "broker_connected": False,
    }
    engine_cfg: dict[str, Any] = config["engine"]
    v2_cfg: dict[str, Any] = config["v2_evaluators"]
    assert len(engine_cfg) == 5
    assert len(v2_cfg) == 23
    assert set(engine_cfg) == set(EXPECTED_ENGINE_THRESHOLDS)
    assert set(v2_cfg) == set(EXPECTED_V2_THRESHOLDS)
    for group_key, cn_key, expected in (
        ("engine", "engine_cn", EXPECTED_ENGINE_THRESHOLDS),
        ("v2_evaluators", "v2_evaluators_cn", EXPECTED_V2_THRESHOLDS),
    ):
        group: dict[str, Any] = config[group_key]
        descriptions: dict[str, Any] = config[cn_key]
        assert set(descriptions) == set(expected)
        for key, expected_value in expected.items():
            assert isinstance(descriptions[key], str) and descriptions[key].strip()
            actual = group[key]
            assert type(actual) is type(expected_value)
            assert actual == expected_value


def test_module_constants_match_config_and_stay_backward_compatible() -> None:
    for key, expected_value in EXPECTED_ENGINE_THRESHOLDS.items():
        assert getattr(diagnosis_engine, key) == expected_value
    for key, expected_value in EXPECTED_V2_THRESHOLDS.items():
        assert getattr(v2_evaluators, key) == expected_value
    assert v2_evaluators.V2_PARAM_STATUS == "V1_CANDIDATE_UNCALIBRATED"
    assert diagnosis_engine.MIN_BARS_FOR_TIMING == 20
    assert diagnosis_engine.ETF_MIN_AVG20_AMOUNT_FALLBACK == 50_000_000.0
    assert diagnosis_engine.CHASE_BIAS_WARN_THRESHOLD == 0.15
    assert diagnosis_engine.CHASE_BIAS_BLOCK_THRESHOLD == 0.25
    assert diagnosis_engine.RECENT_SIGNAL_WINDOW == 20
    assert v2_evaluators.V2_GOODWILL_BLOCK_RATIO == 0.40
    assert v2_evaluators.V2_GOODWILL_WARN_RATIO == 0.25
    assert v2_evaluators.V2_HIGH_DEBT_RATIO_PCT == 75.0
    assert v2_evaluators.V2_LOW_PE_TRAP_MAX_PE == 15.0
    assert v2_evaluators.V2_CASH_QUALITY_MIN == 0.8
    assert v2_evaluators.V2_SEVERE_CASH_QUALITY == 0.3
    assert v2_evaluators.V2_ADJUSTED_PROFIT_COLLAPSE_YOY == -0.5
    assert v2_evaluators.V2_BANK_NPL_WARN_PCT == 2.0
    assert v2_evaluators.V2_BANK_NPL_BLOCK_PCT == 3.0
    assert v2_evaluators.V2_BANK_PROVISION_WARN_PCT == 150.0
    assert v2_evaluators.V2_BANK_PROVISION_BLOCK_PCT == 120.0
    assert v2_evaluators.V2_BANK_CORE_TIER1_WARN_PCT == 8.5
    assert v2_evaluators.V2_BANK_CORE_TIER1_BLOCK_PCT == 7.5
    assert v2_evaluators.V2_HOLDER_WINDOW_DAYS == 90
    assert v2_evaluators.V2_HOLDER_MAJOR_REDUCTION_RATIO_PCT == 1.0
    assert v2_evaluators.V2_FORECAST_WINDOW_DAYS == 120
    assert v2_evaluators.V2_UNLOCK_HORIZON_DAYS == 90
    assert v2_evaluators.V2_UNLOCK_NEAR_TERM_DAYS == 30
    assert v2_evaluators.V2_UNLOCK_LARGE_TOTAL_SHARES_RATIO == 5.0
    assert v2_evaluators.V2_UNLOCK_LARGE_FREE_RATIO == 10.0
    assert v2_evaluators.V2_PLEDGE_BLOCK_RATIO == 50.0
    assert v2_evaluators.V2_PLEDGE_WARN_RATIO == 30.0
    assert v2_evaluators.V2_UNLOCK_PIT_TOLERANCE_DAYS == 7


def test_thresholds_lf_hash_readonly_cache_and_defensive_copy() -> None:
    assert (
        diagnosis_thresholds.lf_sha256_short(DEFAULT_DIAGNOSIS_THRESHOLDS_PATH)
        == EXPECTED_DIAGNOSIS_CONFIG_LF_SHA_SHORT
    )
    raw_bytes = DEFAULT_DIAGNOSIS_THRESHOLDS_PATH.read_bytes()
    crlf_bytes = raw_bytes.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    assert diagnosis_thresholds.lf_sha256_bytes(crlf_bytes) == diagnosis_thresholds.lf_sha256_file(
        DEFAULT_DIAGNOSIS_THRESHOLDS_PATH
    )
    first = load_diagnosis_thresholds()
    second = load_diagnosis_thresholds()
    assert first == second
    assert first is not second
    assert first["engine"] is not second["engine"]
    first["engine"]["MIN_BARS_FOR_TIMING"] = 999
    assert load_diagnosis_thresholds()["engine"]["MIN_BARS_FOR_TIMING"] == 20


def test_custom_threshold_file_override_drives_module_constants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = load_diagnosis_thresholds()
    config["engine"]["MIN_BARS_FOR_TIMING"] = 30
    config["v2_evaluators"]["V2_GOODWILL_WARN_RATIO"] = 0.30
    custom_path = tmp_path / "custom_diagnosis_thresholds.json"
    custom_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    custom = load_diagnosis_thresholds(custom_path)
    assert custom["engine"]["MIN_BARS_FOR_TIMING"] == 30
    assert custom["v2_evaluators"]["V2_GOODWILL_WARN_RATIO"] == 0.30
    # The bundled default remains untouched.
    assert load_diagnosis_thresholds()["engine"]["MIN_BARS_FOR_TIMING"] == 20

    monkeypatch.setattr(diagnosis_thresholds, "DEFAULT_DIAGNOSIS_THRESHOLDS_PATH", custom_path)
    try:
        importlib.reload(diagnosis_engine)
        importlib.reload(v2_evaluators)
        assert diagnosis_engine.MIN_BARS_FOR_TIMING == 30
        assert v2_evaluators.V2_GOODWILL_WARN_RATIO == 0.30
        assert v2_evaluators.V2_GOODWILL_BLOCK_RATIO == 0.40
    finally:
        monkeypatch.setattr(
            diagnosis_thresholds,
            "DEFAULT_DIAGNOSIS_THRESHOLDS_PATH",
            DEFAULT_DIAGNOSIS_THRESHOLDS_PATH,
        )
        importlib.reload(diagnosis_engine)
        importlib.reload(v2_evaluators)
    assert diagnosis_engine.MIN_BARS_FOR_TIMING == 20
    assert v2_evaluators.V2_GOODWILL_WARN_RATIO == 0.25


# ---------------------------------------------------------------------------
# 2. Custom research equity (account_equity_yuan)
# ---------------------------------------------------------------------------


def _stock_risk(**kwargs: Any) -> dict[str, Any]:
    return compute_risk_block(
        entry_raw=20.0,
        raw_ratio=1.0,
        support_hvn_raw=19.0,
        prior_low_20_raw=None,
        resistance_hvn_raw=30.0,
        prior_high_60_raw=None,
        is_new_high_60=False,
        has_60d_window=True,
        config=load_books_config(),
        **kwargs,
    )


def test_compute_risk_block_default_equity_unchanged() -> None:
    rb = _stock_risk()
    sizing = rb["sizing"]
    assert sizing["account_equity_yuan"] == 100000.0
    assert sizing["total_capital_cny"] == 100000.0
    assert sizing["account_equity_source"] == "CONFIG_DEFAULT_TOTAL_CAPITAL"
    assert sizing["risk_amount_cny"] == pytest.approx(1000.0)
    assert sizing["initial_cap_amount_cny"] == pytest.approx(20000.0)
    assert sizing["risk_ruler_shares_lot"] == 700
    assert sizing["initial_cap_shares_lot"] == 1000
    assert sizing["total_cap_shares_lot"] == 4500
    assert sizing["recommended_shares_lot"] == 700
    assert sizing["binding_constraint"] == "RISK_RULER_1PCT"
    assert sizing["share_unit"] == "股"

    explicit_default = _stock_risk(account_equity_yuan=100000.0)
    explicit_sizing = explicit_default["sizing"]
    assert explicit_sizing["account_equity_yuan"] == 100000.0
    assert explicit_sizing["account_equity_source"] == "CALLER_ACCOUNT_EQUITY"
    assert explicit_sizing["risk_ruler_shares_lot"] == sizing["risk_ruler_shares_lot"]
    assert explicit_sizing["initial_cap_shares_lot"] == sizing["initial_cap_shares_lot"]
    assert explicit_sizing["recommended_shares_lot"] == sizing["recommended_shares_lot"]


def test_compute_risk_block_custom_equity_scales_1pct_and_20pct_cap() -> None:
    rb = _stock_risk(account_equity_yuan=500000.0)
    sizing = rb["sizing"]
    assert sizing["account_equity_yuan"] == 500000.0
    assert sizing["total_capital_cny"] == 500000.0
    assert sizing["account_equity_source"] == "CALLER_ACCOUNT_EQUITY"
    assert sizing["risk_amount_cny"] == pytest.approx(5000.0)
    assert sizing["initial_cap_amount_cny"] == pytest.approx(100000.0)
    assert sizing["total_cap_amount_cny"] == pytest.approx(450000.0)
    assert rb["stop_raw"] == pytest.approx(18.62)
    assert sizing["per_share_risk_raw"] == pytest.approx(1.38)
    # 1% risk budget 5000 / per-share risk 1.38 = 3623.19 -> floored to 3600 shares.
    assert sizing["risk_ruler_shares_lot"] == 3600
    assert sizing["initial_cap_shares_lot"] == 5000
    assert sizing["total_cap_shares_lot"] == 22500
    assert sizing["recommended_shares_lot"] == 3600
    assert sizing["recommended_shares_lot"] % 100 == 0
    assert sizing["recommended_shares_lot"] == (
        math.floor(5000.0 / (20.0 - rb["stop_raw"]) / 100) * 100
    )
    assert sizing["binding_constraint"] == "RISK_RULER_1PCT"
    assert sizing["share_unit"] == "股"
    assert rb["share_unit"] == "股"
    assert "100 股/份" in sizing["share_unit_note"]


def test_compute_risk_block_custom_equity_keeps_etf_fen_unit() -> None:
    rb = compute_risk_block(
        entry_raw=2.5,
        raw_ratio=1.0,
        support_hvn_raw=2.4,
        prior_low_20_raw=None,
        resistance_hvn_raw=3.0,
        prior_high_60_raw=None,
        is_new_high_60=False,
        has_60d_window=True,
        config=load_books_config(),
        asset_kind="ETF",
        account_equity_yuan=500000.0,
    )
    sizing = rb["sizing"]
    assert rb["share_unit"] == "份"
    assert sizing["share_unit"] == "份"
    assert sizing["account_equity_yuan"] == 500000.0
    assert sizing["risk_amount_cny"] == pytest.approx(5000.0)
    assert sizing["initial_cap_amount_cny"] == pytest.approx(100000.0)
    assert sizing["risk_ruler_shares_lot"] == 33700
    assert sizing["initial_cap_shares_lot"] == 40000
    assert sizing["recommended_shares_lot"] == 33700
    assert sizing["recommended_shares_lot"] % 100 == 0
    assert sizing["binding_constraint"] == "RISK_RULER_1PCT"


@pytest.mark.parametrize(
    "bad_equity",
    [0.0, 0, -1.0, -0.01, float("nan"), float("inf"), float("-inf"), True],
)
def test_compute_risk_block_rejects_invalid_equity(bad_equity: Any) -> None:
    with pytest.raises(ValueError, match="account_equity_yuan"):
        _stock_risk(account_equity_yuan=bad_equity)


def _m25_bars() -> list[WyckoffBar]:
    days: list[date] = []
    cursor = date(2024, 1, 1)
    while len(days) < 70:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    bars: list[WyckoffBar] = []
    for index, day in enumerate(days):
        if index < 55:
            close = 10.0 + (0.01 if index % 3 == 0 else (-0.01 if index % 3 == 1 else 0.0))
        else:
            close = 10.0 + 0.08 * (index - 54)
        bars.append(
            WyckoffBar(
                trade_date=day,
                open=close,
                high=close + 0.1,
                low=close - 0.1,
                close=close,
                volume=1000.0,
            )
        )
    return bars


def test_analyze_m25_custom_equity_scales_sizing_and_default_unchanged() -> None:
    bars = _m25_bars()
    raw_map = {bar.trade_date.isoformat(): bar.close for bar in bars}
    cfg = load_books_config()
    default = analyze_m25(bars, cfg, raw_close_by_date=raw_map)
    custom = analyze_m25(bars, cfg, raw_close_by_date=raw_map, account_equity_yuan=500000.0)
    default_sizing = default["latest"]["risk"]["sizing"]
    custom_sizing = custom["latest"]["risk"]["sizing"]
    assert default["latest"]["risk"]["status"] == "OK"
    assert custom["latest"]["risk"]["status"] == "OK"
    assert default_sizing["account_equity_yuan"] == 100000.0
    assert default_sizing["account_equity_source"] == "CONFIG_DEFAULT_TOTAL_CAPITAL"
    assert default_sizing["recommended_shares_lot"] == 600
    assert custom_sizing["account_equity_yuan"] == 500000.0
    assert custom_sizing["account_equity_source"] == "CALLER_ACCOUNT_EQUITY"
    assert custom_sizing["risk_amount_cny"] == pytest.approx(
        default_sizing["risk_amount_cny"] * 5.0
    )
    assert custom_sizing["initial_cap_amount_cny"] == pytest.approx(
        default_sizing["initial_cap_amount_cny"] * 5.0
    )
    assert custom_sizing["total_cap_amount_cny"] == pytest.approx(
        default_sizing["total_cap_amount_cny"] * 5.0
    )
    assert custom_sizing["risk_ruler_shares_lot"] == 3400
    assert custom_sizing["initial_cap_shares_lot"] == 8900
    assert custom_sizing["recommended_shares_lot"] == 3400
    assert custom_sizing["recommended_shares_lot"] % 100 == 0
    assert custom_sizing["share_unit"] == "股"
    assert custom["latest"]["risk"]["stop_raw"] == default["latest"]["risk"]["stop_raw"]
    assert custom["latest"]["risk"]["reward_risk_ratio"] == pytest.approx(
        default["latest"]["risk"]["reward_risk_ratio"]
    )


@pytest.mark.parametrize(
    "bad_equity",
    [0.0, -5.0, float("nan"), float("inf"), float("-inf")],
)
def test_analyze_m25_rejects_invalid_equity(bad_equity: float) -> None:
    with pytest.raises(ValueError, match="account_equity_yuan"):
        analyze_m25(_m25_bars(), load_books_config(), account_equity_yuan=bad_equity)


# ---------------------------------------------------------------------------
# 3. Adapter pass-through, units, governance and zero banned phrases
# ---------------------------------------------------------------------------


def _risk_ws(asset_kind: str = "STOCK", **risk_kwargs: Any) -> dict[str, Any]:
    cfg = load_books_config()
    if asset_kind == "ETF":
        risk = compute_risk_block(
            entry_raw=2.5,
            raw_ratio=1.0,
            support_hvn_raw=2.4,
            prior_low_20_raw=None,
            resistance_hvn_raw=3.0,
            prior_high_60_raw=None,
            is_new_high_60=False,
            has_60d_window=True,
            config=cfg,
            asset_kind="ETF",
            **risk_kwargs,
        )
    else:
        risk = compute_risk_block(
            entry_raw=20.0,
            raw_ratio=1.0,
            support_hvn_raw=19.0,
            prior_low_20_raw=None,
            resistance_hvn_raw=30.0,
            prior_high_60_raw=None,
            is_new_high_60=False,
            has_60d_window=True,
            config=cfg,
            **risk_kwargs,
        )
    return {"asset_kind": asset_kind, "risk": risk}


def _assert_governance(out: dict[str, Any]) -> None:
    assert out["authority"] is False
    assert out["investment_value"] == "UNKNOWN"
    assert out["live_execution_blocked"] is True
    assert out["broker_connected"] is False
    governance = out["governance"]
    assert governance["status"] == "PROPOSED"
    assert governance["authority"] is False
    assert governance["investment_value"] == "UNKNOWN"
    assert governance["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert governance["live_execution_blocked"] is True
    assert governance["broker_connected"] is False


def test_adapter_risk_ruler_reads_sizing_equity_and_passes_override() -> None:
    default_ws = _risk_ws()
    default_ruler = build_risk_ruler_reference(default_ws)
    assert default_ruler["account_equity_yuan"] == 100000.0
    assert default_ruler["account_equity_display"] == "100000.00 元"
    assert default_ruler["account_equity_source"] == "SIZING_ACCOUNT_EQUITY"
    assert default_ruler["risk_budget_cny"] == pytest.approx(1000.0)
    assert default_ruler["initial_cap_amount_cny"] == pytest.approx(20000.0)
    assert default_ruler["risk_ruler_shares_lot"] == 700
    assert default_ruler["recommended_shares_lot"] == 700
    assert default_ruler["recommended_display"] == "700 股"
    assert default_ruler["share_unit"] == "股"
    _assert_governance(default_ruler)

    override_ruler = build_risk_ruler_reference(default_ws, account_equity_yuan=500000.0)
    assert override_ruler["account_equity_yuan"] == 500000.0
    assert override_ruler["account_equity_display"] == "500000.00 元"
    assert override_ruler["account_equity_source"] == "CALLER_ACCOUNT_EQUITY"
    assert override_ruler["risk_budget_cny"] == pytest.approx(5000.0)
    assert override_ruler["initial_cap_amount_cny"] == pytest.approx(100000.0)
    assert override_ruler["risk_ruler_shares_lot"] == 3600
    assert override_ruler["initial_cap_shares_lot"] == 5000
    assert override_ruler["recommended_shares_lot"] == 3600
    assert override_ruler["recommended_display"] == "3600 股"
    assert override_ruler["risk_ruler_display"] == "3600 股"
    assert override_ruler["binding_constraint"] == "RISK_RULER_1PCT"
    assert override_ruler["live_execution_blocked"] is True
    _assert_governance(override_ruler)
    blob = json.dumps(override_ruler, ensure_ascii=False)
    assert "3600 股" in blob
    assert "3600 手" not in blob

    direct_ruler = _build_risk_ruler_reference(
        {"risk": default_ws["risk"]}, "STOCK", account_equity_yuan=500000.0
    )
    assert direct_ruler["account_equity_yuan"] == 500000.0
    assert direct_ruler["recommended_shares_lot"] == 3600
    assert direct_ruler["recommended_display"] == "3600 股"
    _assert_governance(direct_ruler)

    sizing_ws = _risk_ws(account_equity_yuan=500000.0)
    sizing_ruler = build_risk_ruler_reference(sizing_ws)
    assert sizing_ruler["account_equity_yuan"] == 500000.0
    assert sizing_ruler["account_equity_source"] == "SIZING_ACCOUNT_EQUITY"
    assert sizing_ruler["risk_ruler_shares_lot"] == 3600
    assert sizing_ruler["recommended_shares_lot"] == 3600
    assert sizing_ruler["risk_budget_cny"] == pytest.approx(5000.0)
    assert sizing_ruler["initial_cap_amount_cny"] == pytest.approx(100000.0)
    _assert_governance(sizing_ruler)

    existing_ws = {"asset_kind": "STOCK", "risk_ruler_reference": default_ruler}
    rescaled = build_risk_ruler_reference(existing_ws, account_equity_yuan=500000.0)
    assert rescaled["account_equity_yuan"] == 500000.0
    assert rescaled["account_equity_source"] == "CALLER_ACCOUNT_EQUITY"
    assert rescaled["risk_ruler_shares_lot"] == 3600
    assert rescaled["recommended_shares_lot"] == 3600
    assert rescaled["recommended_display"] == "3600 股"
    assert rescaled["risk_budget_cny"] == pytest.approx(5000.0)
    _assert_governance(rescaled)


def test_adapter_risk_ruler_etf_uses_fen_and_missing_risk_is_honest() -> None:
    etf_ws = _risk_ws("ETF")
    etf_default = build_risk_ruler_reference(etf_ws)
    assert etf_default["share_unit"] == "份"
    assert etf_default["recommended_shares_lot"] == 6700
    assert etf_default["recommended_display"] == "6700 份"
    assert etf_default["account_equity_yuan"] == 100000.0
    _assert_governance(etf_default)

    etf_custom = build_risk_ruler_reference(etf_ws, account_equity_yuan=500000.0)
    assert etf_custom["share_unit"] == "份"
    assert etf_custom["account_equity_yuan"] == 500000.0
    assert etf_custom["account_equity_source"] == "CALLER_ACCOUNT_EQUITY"
    assert etf_custom["risk_ruler_shares_lot"] == 33700
    assert etf_custom["initial_cap_shares_lot"] == 40000
    assert etf_custom["recommended_shares_lot"] == 33700
    assert etf_custom["recommended_display"] == "33700 份"
    assert etf_custom["risk_ruler_display"] == "33700 份"
    assert etf_custom["initial_cap_display"] == "40000 份"
    assert etf_custom["risk_budget_cny"] == pytest.approx(5000.0)
    assert etf_custom["initial_cap_amount_cny"] == pytest.approx(100000.0)
    _assert_governance(etf_custom)
    blob = json.dumps(etf_custom, ensure_ascii=False)
    assert "33700 份" in blob
    assert "33700 手" not in blob
    for key in ("risk_ruler_display", "initial_cap_display", "recommended_display"):
        assert str(etf_custom[key]).endswith("份")

    missing = build_risk_ruler_reference({"asset_kind": "ETF"}, account_equity_yuan=500000.0)
    assert missing["status"] == "UNKNOWN"
    assert missing["share_unit"] == "份"
    assert missing["account_equity_yuan"] == 500000.0
    assert missing["account_equity_source"] == "CALLER_ACCOUNT_EQUITY"
    assert missing["recommended_shares_lot"] is None
    _assert_governance(missing)


@pytest.mark.parametrize(
    "bad_equity",
    [0.0, 0, -1.0, float("nan"), float("inf"), float("-inf"), True],
)
def test_adapter_risk_ruler_rejects_invalid_equity(bad_equity: Any) -> None:
    ws = _risk_ws()
    with pytest.raises(ValueError, match="account_equity_yuan"):
        build_risk_ruler_reference(ws, account_equity_yuan=bad_equity)
    with pytest.raises(ValueError, match="account_equity_yuan"):
        _build_risk_ruler_reference({"risk": ws["risk"]}, "STOCK", account_equity_yuan=bad_equity)


def test_new_outputs_config_and_source_have_zero_banned_actor_phrases() -> None:
    outputs = [
        build_risk_ruler_reference(_risk_ws()),
        build_risk_ruler_reference(_risk_ws(), account_equity_yuan=500000.0),
        build_risk_ruler_reference(_risk_ws("ETF"), account_equity_yuan=500000.0),
        build_risk_ruler_reference({"asset_kind": "STOCK"}, account_equity_yuan=500000.0),
    ]
    blob = json.dumps(outputs, ensure_ascii=False)
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in blob
    assert_no_unsourced_actor_claims(blob)
    for path in (
        DEFAULT_DIAGNOSIS_THRESHOLDS_PATH,
        Path(diagnosis_thresholds.__file__),
        Path(wa.__file__),
    ):
        text = path.read_text(encoding="utf-8")
        for phrase in BANNED_ACTOR_PHRASES:
            assert phrase not in text
