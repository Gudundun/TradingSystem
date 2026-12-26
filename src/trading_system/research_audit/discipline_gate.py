# ruff: noqa: E501
"""IDEA-009 Milestone 3 / Package C discipline gate engine (PROPOSED).

Implements the pure-offline research workbench for:

* Chapter 7.1-7.4 redlines, position sizing, stops and take-profit guardrails;
* Chapter 10.2 pre-trade / holding / sell-trigger checklists;
* Chapter 8.1-8.3 mindset prescriptions and the 10-minute weekend review.

Hard boundaries
---------------
* No network, no database, no wall clock, no Git, no package installation.
* Every payload carries ``status=PROPOSED``, ``authority=False``,
  ``investment_value=UNKNOWN``, ``param_status=V1_CANDIDATE_UNCALIBRATED`` and
  ``live_execution_blocked=True``.
* Missing upstream status is kept as ``UNKNOWN`` with a reason; it is never
  coerced to ``PASS`` or ``0``.
* HFQ stop prices converted to an unadjusted reference use the *same-day*
  ``raw_close / hfq_close`` ratio and keep ``conversion_method =
  "SAME_DAY_RAW_OVER_HFQ_RATIO"``.
* The demo holdings ledger is explicitly marked
  ``SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT``.
* Output is a research candidate and not an investment instruction.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from trading_system.research_audit.wyckoff_adapter import (
    DIM4_NAME,
    WYCKOFF_CARD_BOUNDARY_CN,
    build_risk_ruler_reference,
    build_vap_support_reference,
    build_wyckoff_supply_card,
    normalize_relative_strength_summary,
    resolve_relative_strength_summary,
    resolve_wyckoff_supply,
)
from trading_system.signal_contracts import adapt_discipline_gate

__all__ = [
    "DISCIPLINE_RULES_PATH",
    "GOVERNANCE",
    "SAMPLE_HOLDINGS_LEDGER_PATH",
    "audit_holdings_post_close",
    "audit_reasons",
    "batch_preline_34",
    "build_macro_cycle_context",
    "build_market_context",
    "build_sector_context",
    "build_take_profit_guardrails",
    "build_valuation_context",
    "build_workbench",
    "check_redlines",
    "compute_stop_plan",
    "evaluate_fear_bias",
    "evaluate_pre_trade_plan",
    "load_discipline_rules",
    "load_sample_holdings_ledger",
    "normalize_stock",
    "render_html",
    "render_markdown",
    "select_mindset_scenarios",
    "valuation_band_for",
]

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DISCIPLINE_RULES_PATH = _CONFIG_DIR / "v1_discipline_rules.json"
SAMPLE_HOLDINGS_LEDGER_PATH = _CONFIG_DIR / "sample_holdings_ledger.json"


def _load_json_mapping(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        payload: Any = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON object in {path}")
    return payload


def load_discipline_rules(path: Path | None = None) -> dict[str, Any]:
    """Load discipline rules from the packaged config by default."""

    return _load_json_mapping(path or DISCIPLINE_RULES_PATH)


def load_sample_holdings_ledger(path: Path | None = None) -> dict[str, Any]:
    """Load the synthetic demo holdings ledger from packaged config by default."""

    return _load_json_mapping(path or SAMPLE_HOLDINGS_LEDGER_PATH)


GOVERNANCE: dict[str, Any] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
    "broker_connected": False,
}

_CONFIRMATION_MAX_AGE_DAYS = 10
_VOLUME_BREAK_THRESHOLD = 1.2

_PATTERN_TO_SETUP = {
    "UPTREND_PULLBACK": "UPTREND_PULLBACK",
    "UPTREND_RECLAIM_2D": "UPTREND_PULLBACK",
    "DOWNTREND_BREAKOUT": "DOWNTREND_BREAKOUT",
    "DOWNTREND_CONFIRM": "DOWNTREND_BREAKOUT",
    "DOWNTREND_PULLBACK_BUY": "DOWNTREND_BREAKOUT",
    "BIG_YANG_HOLD": "BIG_YANG_HOLD",
    "CUP_AND_HANDLE_BREAKOUT": "PLATFORM_BREAKOUT",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _f(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _safe_stage(value: Any) -> str:
    """Normalise upstream mojibake / empty stage labels to UNKNOWN."""

    if not value:
        return "UNKNOWN"
    text = str(value)
    if "未知" in text or "盘整" in text:
        return text
    # Garbled bytes such as 'δ֪/δ֪' mean '未知/未知' in the upstream snapshot.
    if not re.search(r"[一-鿿]", text):
        return "UNKNOWN"
    return text


# ---------------------------------------------------------------------------
# Macro slow-clock guard, opportunity cost and fear-bias helpers
# ---------------------------------------------------------------------------

_MACRO_ZONE_CN = {
    "DEEP_VALUE_ZONE": "深度价值区",
    "NEUTRAL_ZONE": "中性区",
    "OVERHEATED_ALERT_ZONE": "过热警戒区",
    "UNKNOWN": "未知",
}

_DUAL_REGIME_CN = {
    "STRUCTURAL_SWING_REGIME": "结构性摆动（慢时钟中性 + 快时钟有效）",
    "LEFT_VALUE_WAIT_RIGHT": "左侧低估·等待右侧确认",
    "CYCLE_BOTTOM_RESONANCE": "周期底部共振",
    "CYCLE_TOP_RISK_ALERT": "周期顶部风险警戒",
    "UNKNOWN": "未知",
}

_FEAR_BIAS_VALUES = ("FEAR_MISSING_OUT", "FEAR_BEING_TRAPPED", "BALANCED", "UNRATED")

_DEFAULT_FEAR_LABELS = {
    "FEAR_MISSING_OUT": "恐惧踏空",
    "FEAR_BEING_TRAPPED": "恐惧套牢",
    "BALANCED": "平稳",
    "UNRATED": "未自评",
}

_DEFAULT_FEAR_REMINDERS = {
    "FEAR_MISSING_OUT_HIGH": "高位/过热环境下自评恐惧踏空：警惕踏空焦虑驱动追高，先等回踩或突破确认，按 20% 首仓分批。",
    "FEAR_MISSING_OUT_NORMAL": "自评恐惧踏空：先确认买点、止损与 3 条理由；宁可踏空也别乱买。",
    "FEAR_BEING_TRAPPED_DEEP_VALUE": "深度价值区自评恐惧套牢：检查是否因恐惧套牢而把好资产情绪化割在低位，区分波动与逻辑破位。",
    "FEAR_BEING_TRAPPED_NORMAL": "自评恐惧套牢：若硬卖出规则未触发，先用机会成本问题复核——如果现在空仓，还愿意按今日价格买入它吗？",
    "FEAR_BEING_TRAPPED_RULE_BASED": "自评恐惧套牢，但当前已触发规则化卖出/减半项：这不是情绪化割肉，按规则执行，避免因不甘心而死扛。",
    "BALANCED": "情绪自评平稳：继续按规则执行，不因单日波动改变计划。",
    "UNRATED": "尚未完成情绪自评：下单/复盘前先标注“恐惧踏空”或“恐惧套牢”。",
}

_DEFAULT_MACRO_GUARD: dict[str, Any] = {
    "default_total_position_max_pct": 0.90,
    "overheated_total_position_max_pct": 0.60,
    "overheated_slow_zones": ["OVERHEATED_ALERT_ZONE"],
    "overheated_dual_regimes": ["CYCLE_TOP_RISK_ALERT"],
    "deep_value_slow_zones": ["DEEP_VALUE_ZONE"],
    "left_value_wait_right_regimes": ["LEFT_VALUE_WAIT_RIGHT"],
    "bottom_resonance_regimes": ["CYCLE_BOTTOM_RESONANCE"],
    "defensive_fast_biases": ["BEAR_BIAS", "DEFENSIVE", "BEAR"],
    "default_cap_note": "慢时钟未触发过热警戒：维持默认总仓位上限 90%。",
    "overheated_cap_note": "慢时钟/双时钟触发过热或周期顶部风险警戒：建议将总仓位上限由 90% 收紧至 60%；不自动改单，也不削弱原有 Ch 7 技术止损与七条红线。",
    "left_value_wait_right_note": "慢时钟处于低估区但快时钟仍偏防守/空头：防左侧过早满仓，继续执行右侧红线（放量突破/站上MA20/五维确认）后再分批。",
    "bottom_resonance_note": "大周期低估 + 右侧确认共振：可按 Ch 7 分批规则（20% 首仓 → 确认加 20% → 趋势站稳再加）逐步参与，仍不追高、不破坏止损。",
    "warn_code": "MACRO_CYCLE_TOP_CAP_WARN",
}


def _macro_guard_cfg(rules: Mapping[str, Any] | None) -> dict[str, Any]:
    cfg = dict(_DEFAULT_MACRO_GUARD)
    if rules and isinstance(rules.get("macro_cycle_guard"), Mapping):
        cfg.update(dict(rules["macro_cycle_guard"]))
    return cfg


# ---------------------------------------------------------------------------
# User-confirmed personal discipline risk policy (2026-12-25)
# ---------------------------------------------------------------------------

_DEFAULT_PERSONAL_RISK_POLICY: dict[str, Any] = {
    "user_confirmed_date": None,
    "single_stock_max_pct": 0.2,
    "new_position_hard_stop_pct": -0.1,
    "legacy_holding_policy": "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP",
    "legacy_no_average_down_on_loss": True,
    "note": "单票仓位上限 20%；新开仓硬止损线 -10%；历史被套旧持仓不回溯强割，严禁浮亏摊平。",
}
_LEGACY_GUARD_NOTE_CN = "历史被套旧持仓不回溯强割，严禁浮亏摊平；后续新开仓严格执行 -10% 硬止损"


def _personal_risk_policy(rules: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalise the user-confirmed personal discipline risk policy."""

    cfg = dict(_DEFAULT_PERSONAL_RISK_POLICY)
    raw = (rules or {}).get("personal_risk_policy")
    if isinstance(raw, Mapping):
        cfg.update(dict(raw))
    single_max = _f(cfg.get("single_stock_max_pct"))
    cfg["single_stock_max_pct"] = 0.2 if single_max is None else single_max
    hard_stop = _f(cfg.get("new_position_hard_stop_pct"))
    cfg["new_position_hard_stop_pct"] = -0.1 if hard_stop is None else hard_stop
    legacy_policy = cfg.get("legacy_holding_policy")
    cfg["legacy_holding_policy"] = (
        str(legacy_policy) if legacy_policy else "LEGACY_HOLDING_EXEMPT_FROM_RETRO_STOP"
    )
    no_average_down = cfg.get("legacy_no_average_down_on_loss")
    cfg["legacy_no_average_down_on_loss"] = (
        no_average_down if isinstance(no_average_down, bool) else True
    )
    return cfg


def _personal_policy_holding_fields(
    *,
    single_stock_max_pct: float,
    single_stock_cap_exceeded: bool,
    is_legacy: bool,
    legacy_policy_code: str,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "single_stock_max_pct": single_stock_max_pct,
        "single_stock_cap_exceeded": single_stock_cap_exceeded,
    }
    if is_legacy:
        fields.update(
            {
                "legacy_holding": True,
                "legacy_holding_policy": legacy_policy_code,
                "add_on_loss_blocked": True,
                "legacy_guard_note_cn": _LEGACY_GUARD_NOTE_CN,
            }
        )
    return fields


def build_macro_cycle_context(
    macro_payload: Mapping[str, Any] | None,
    as_of_date: str | date | None,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read the latest IDEA-007 slow-clock record with strict PIT cutoff.

    Only records with ``date <= as_of_date`` are eligible.  Any record after
    ``as_of_date`` is counted as excluded and never read.  Missing input or no
    eligible record degrades gracefully to ``status=UNKNOWN`` with the default
    90% total-position cap.
    """

    guard = _macro_guard_cfg(rules)
    default_cap = float(guard.get("default_total_position_max_pct", 0.90))
    hot_cap = float(guard.get("overheated_total_position_max_pct", 0.60))
    warn_code = str(guard.get("warn_code", "MACRO_CYCLE_TOP_CAP_WARN"))

    base: dict[str, Any] = {
        "status": "UNKNOWN",
        "strict_pit": True,
        "as_of_date": str(as_of_date) if as_of_date is not None else None,
        "selected_record_date": None,
        "slow_clock_zone": "UNKNOWN",
        "slow_clock_zone_cn": _MACRO_ZONE_CN["UNKNOWN"],
        "dual_clock_regime": "UNKNOWN",
        "dual_clock_regime_cn": _DUAL_REGIME_CN["UNKNOWN"],
        "erp_blunting_flag": None,
        "erp_blunting_label": None,
        "pe_ttm": None,
        "pb": None,
        "cn_10y": None,
        "erp_earnings": None,
        "rzyezb_pct": None,
        "fast_trend_bias": None,
        "fast_coverage": None,
        "cap_tightened": False,
        "effective_total_position_max_pct": default_cap,
        "default_total_position_max_pct": default_cap,
        "overheated_total_position_max_pct": hot_cap,
        "cap_reason": "MACRO_CYCLE_UNKNOWN_DEFAULT_CAP",
        "cap_reason_cn": "慢时钟状态未知，维持默认总仓位上限",
        "advisory_message": guard["default_cap_note"],
        "left_value_wait_right_alert": False,
        "left_value_wait_right_note": None,
        "bottom_resonance_alert": False,
        "bottom_resonance_note": None,
        "warn_code": warn_code,
        "records_considered": 0,
        "lookahead_excluded_count": 0,
        "note": "严格按 date <= as_of_date 读取最新慢时钟记录；缺失或越界数据不偷看。",
    }

    if not macro_payload or not macro_payload.get("records"):
        base["reason"] = "IDEA007_MACRO_INPUT_MISSING"
        return base

    as_of = _parse_date(as_of_date)
    if as_of is None:
        base["reason"] = "AS_OF_DATE_MISSING"
        return base

    eligible: list[tuple[date, Mapping[str, Any]]] = []
    excluded = 0
    for record in macro_payload.get("records") or []:
        record_date = _parse_date(record.get("date"))
        if record_date is None:
            continue
        if record_date <= as_of:
            eligible.append((record_date, record))
        else:
            excluded += 1

    base["lookahead_excluded_count"] = excluded
    if not eligible:
        base["reason"] = "NO_RECORD_ON_OR_BEFORE_AS_OF_DATE"
        return base

    eligible.sort(key=lambda item: item[0])
    selected = eligible[-1][1]
    base["records_considered"] = len(eligible)

    zone = str(selected.get("slow_clock_zone") or "UNKNOWN")
    dual = selected.get("dual_clock") or {}
    regime = str(dual.get("regime") or "UNKNOWN")
    fast = selected.get("fast_clock") or {}
    fast_bias = fast.get("trend_bias")

    hot_zones = set(guard.get("overheated_slow_zones") or ["OVERHEATED_ALERT_ZONE"])
    hot_regimes = set(guard.get("overheated_dual_regimes") or ["CYCLE_TOP_RISK_ALERT"])
    deep_zones = set(guard.get("deep_value_slow_zones") or ["DEEP_VALUE_ZONE"])
    left_regimes = set(guard.get("left_value_wait_right_regimes") or ["LEFT_VALUE_WAIT_RIGHT"])
    bottom_regimes = set(guard.get("bottom_resonance_regimes") or ["CYCLE_BOTTOM_RESONANCE"])
    defensive_biases = set(guard.get("defensive_fast_biases") or ["BEAR_BIAS", "DEFENSIVE", "BEAR"])

    zone_hot = zone in hot_zones
    regime_hot = regime in hot_regimes
    tightened = zone_hot or regime_hot
    if zone_hot and regime_hot:
        cap_reason = "OVERHEATED_ZONE_AND_CYCLE_TOP_RISK_ALERT"
        cap_reason_cn = "慢时钟过热警戒区 + 双时钟周期顶部风险警戒"
    elif zone_hot:
        cap_reason = "OVERHEATED_ALERT_ZONE"
        cap_reason_cn = "慢时钟处于过热警戒区"
    elif regime_hot:
        cap_reason = "CYCLE_TOP_RISK_ALERT"
        cap_reason_cn = "双时钟处于周期顶部风险警戒"
    else:
        cap_reason = "DEFAULT_CAP"
        cap_reason_cn = "未触发过热警戒，维持默认总仓位上限"

    effective = hot_cap if tightened else default_cap
    advisory = guard["overheated_cap_note"] if tightened else guard["default_cap_note"]

    left_alert = regime in left_regimes or (zone in deep_zones and fast_bias in defensive_biases)
    bottom_alert = regime in bottom_regimes

    base.update(
        {
            "status": "OK",
            "selected_record_date": str(selected.get("date")),
            "slow_clock_zone": zone,
            "slow_clock_zone_cn": _MACRO_ZONE_CN.get(zone, "未知"),
            "dual_clock_regime": regime,
            "dual_clock_regime_cn": _DUAL_REGIME_CN.get(regime, "未知"),
            "erp_blunting_flag": selected.get("erp_blunting_flag"),
            "erp_blunting_label": selected.get("erp_blunting_label"),
            "pe_ttm": selected.get("pe_ttm"),
            "pb": selected.get("pb"),
            "cn_10y": selected.get("cn_10y"),
            "erp_earnings": selected.get("erp_earnings"),
            "rzyezb_pct": selected.get("rzyezb_pct"),
            "fast_trend_bias": fast_bias,
            "fast_coverage": fast.get("coverage"),
            "cap_tightened": tightened,
            "effective_total_position_max_pct": effective,
            "default_total_position_max_pct": default_cap,
            "overheated_total_position_max_pct": hot_cap,
            "cap_reason": cap_reason,
            "cap_reason_cn": cap_reason_cn,
            "advisory_message": advisory,
            "left_value_wait_right_alert": left_alert,
            "left_value_wait_right_note": (
                guard["left_value_wait_right_note"] if left_alert else None
            ),
            "bottom_resonance_alert": bottom_alert,
            "bottom_resonance_note": (guard["bottom_resonance_note"] if bottom_alert else None),
            "warn_code": warn_code,
        }
    )
    return base


def _build_macro_position_cap(
    market_ctx: Mapping[str, Any] | None,
    rules: Mapping[str, Any] | None,
    *,
    proposed_total_position_pct: Any = None,
    portfolio_total_position_pct: Any = None,
) -> dict[str, Any]:
    guard = _macro_guard_cfg(rules)
    macro = (market_ctx or {}).get("macro_cycle") or {}
    macro_status = macro.get("status", "UNKNOWN")
    default_cap = float(
        macro.get("default_total_position_max_pct", guard["default_total_position_max_pct"])
    )
    hot_cap = float(
        macro.get(
            "overheated_total_position_max_pct",
            guard["overheated_total_position_max_pct"],
        )
    )
    tightened = bool(macro.get("cap_tightened")) if macro_status == "OK" else False
    effective = hot_cap if tightened else default_cap
    cap_reason = (
        macro.get("cap_reason") if macro_status == "OK" else "MACRO_CYCLE_UNKNOWN_DEFAULT_CAP"
    )
    cap_reason_cn = (
        macro.get("cap_reason_cn") if macro_status == "OK" else "慢时钟状态未知，维持默认总仓位上限"
    )
    advisory = macro.get("advisory_message") if macro_status == "OK" else guard["default_cap_note"]
    warn_code_base = str(guard.get("warn_code", "MACRO_CYCLE_TOP_CAP_WARN"))

    proposed = _f(proposed_total_position_pct)
    portfolio = _f(portfolio_total_position_pct)
    reference = proposed if proposed is not None else portfolio
    reference_kind = "proposed_total" if proposed is not None else "portfolio_total"
    exceeds = tightened and reference is not None and reference > effective
    warnings: list[dict[str, Any]] = []
    if exceeds and reference is not None:
        warnings.append(
            {
                "code": warn_code_base,
                "message": (
                    f"慢时钟/双时钟处于过热或顶部风险警戒，建议总仓位上限由 "
                    f"{int(round(default_cap * 100))}% 收紧至 {int(round(effective * 100))}%；"
                    f"当前{'拟定' if reference_kind == 'proposed_total' else '组合'}总仓位 "
                    f"{reference * 100:.0f}% 超过该上限。保留原 90% 硬红线与 Ch 7 技术止损不变，不自动改单。"
                ),
            }
        )
    advisory_text = str(advisory) if advisory is not None else ""
    message = advisory_text
    if exceeds:
        message = advisory_text + " " + str(warnings[0]["message"])
    return {
        "status": "OK" if macro_status == "OK" else "UNKNOWN",
        "effective_total_position_max_pct": effective,
        "default_total_position_max_pct": default_cap,
        "overheated_total_position_max_pct": hot_cap,
        "cap_tightened": tightened,
        "cap_reason": cap_reason,
        "cap_reason_cn": cap_reason_cn,
        "advisory_message": message,
        "proposed_total_position_pct": proposed,
        "portfolio_total_position_pct": portfolio,
        "reference_kind": reference_kind,
        "reference_position_pct": reference,
        "exceeds_cap": exceeds,
        "warn_code": warn_code_base if exceeds else None,
        "warnings": warnings,
        "slow_clock_zone": macro.get("slow_clock_zone", "UNKNOWN"),
        "slow_clock_zone_cn": macro.get("slow_clock_zone_cn", "未知"),
        "dual_clock_regime": macro.get("dual_clock_regime", "UNKNOWN"),
        "dual_clock_regime_cn": macro.get("dual_clock_regime_cn", "未知"),
        "macro_status": macro_status,
        "macro_record_date": macro.get("selected_record_date"),
        "note": "慢时钟护栏仅提示推荐总仓位上限与预警，不自动改单，不削弱原有七条红线与技术止损。",
    }


def evaluate_fear_bias(
    fear_bias: Any,
    *,
    bias_ma20: Any = None,
    slow_clock_zone: Any = None,
    dual_clock_regime: Any = None,
    rule_based_exit: bool | None = None,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a Chinese reverse-reminder for the fear-missing-out / fear-trapped bias."""

    cfg = (rules or {}).get("fear_bias_reminders") or {}
    labels = {**_DEFAULT_FEAR_LABELS, **(cfg.get("labels") or {})}
    reminders_cfg = {**_DEFAULT_FEAR_REMINDERS, **(cfg.get("reminders") or {})}
    high_threshold = float(cfg.get("high_bias_threshold", 0.15))

    bias_value = str(fear_bias) if fear_bias in _FEAR_BIAS_VALUES else "UNRATED"
    bias_num = _f(bias_ma20)
    zone = str(slow_clock_zone) if slow_clock_zone else "UNKNOWN"
    regime = str(dual_clock_regime) if dual_clock_regime else "UNKNOWN"

    high_bias = bias_num is not None and bias_num >= high_threshold
    overheated = zone == "OVERHEATED_ALERT_ZONE" or regime == "CYCLE_TOP_RISK_ALERT"
    deep_value = zone == "DEEP_VALUE_ZONE"
    high_context = high_bias or overheated

    if bias_value == "FEAR_MISSING_OUT":
        reminder = reminders_cfg[
            "FEAR_MISSING_OUT_HIGH" if high_context else "FEAR_MISSING_OUT_NORMAL"
        ]
    elif bias_value == "FEAR_BEING_TRAPPED":
        if rule_based_exit is True:
            reminder = reminders_cfg["FEAR_BEING_TRAPPED_RULE_BASED"]
        elif deep_value:
            reminder = reminders_cfg["FEAR_BEING_TRAPPED_DEEP_VALUE"]
        else:
            reminder = reminders_cfg["FEAR_BEING_TRAPPED_NORMAL"]
    elif bias_value == "BALANCED":
        reminder = reminders_cfg["BALANCED"]
    else:
        reminder = reminders_cfg["UNRATED"]

    return {
        "fear_bias": bias_value,
        "label": labels.get(bias_value, "未自评"),
        "reminders": [reminder],
        "context": {
            "bias_ma20": round(bias_num, 6) if bias_num is not None else None,
            "high_bias_threshold": high_threshold,
            "high_bias": high_bias,
            "overheated_zone": overheated,
            "deep_value_zone": deep_value,
            "rule_based_exit": rule_based_exit,
            "slow_clock_zone": zone,
            "slow_clock_zone_cn": _MACRO_ZONE_CN.get(zone, "未知"),
            "dual_clock_regime": regime,
            "dual_clock_regime_cn": _DUAL_REGIME_CN.get(regime, "未知"),
        },
        "note": "情绪自评只做反向提醒，不改变规则化止损、七条红线或慢时钟仓位护栏。",
    }


def _build_opportunity_cost_check(
    verdict: str,
    triggered_ids: Sequence[str],
    triggers: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    triggered = [t for t in triggers if t.get("triggered")]
    hard_exit = verdict == "EXIT_TRIGGERED"
    trim_warn = verdict == "TRIM_HALF_WARN"
    if hard_exit:
        guidance = (
            f"已触发硬卖出规则（{'、'.join(triggered_ids)}）：属于规则化止损，不是情绪化割肉；"
            "执行纪律没有错，止损后若涨回也不应因此下次不敢止损。"
        )
    elif trim_warn:
        guidance = (
            f"已触发减半/警示项（{'、'.join(triggered_ids)}）：先按规则减半，"
            "再区分短期波动与逻辑破位，避免情绪化割肉。"
        )
    else:
        guidance = (
            "未触发硬卖出规则；若仅因短期波动恐慌想卖出，属于情绪化割肉，"
            "应检查买入理由是否还在，并用机会成本问题复核。"
        )
    return {
        "question": "如果我现在空仓，按今日价格与基本面逻辑，还愿意买入它吗？",
        "historical_cost_vs_opportunity_cost": "历史成本只影响情绪，机会成本才影响决策。",
        "sell_vs_stop_distinction": (
            "情绪化割肉（仅因短期波动恐慌卖好资产） vs 规则化止损（触发硬止损/破位/逻辑证伪）"
        ),
        "verdict": verdict,
        "rule_based_exit": hard_exit or trim_warn,
        "hard_exit_triggered": hard_exit,
        "emotional_sell_warning": not (hard_exit or trim_warn),
        "triggered_ids": list(triggered_ids),
        "triggered_count": len(triggered),
        "guidance": guidance,
        "buy_logic_intact": not any(tid == "S5_LOGIC_FUNDAMENTAL_BREAK" for tid in triggered_ids),
    }


# ---------------------------------------------------------------------------
# Normalisation of the upstream V4 stock record
# ---------------------------------------------------------------------------


def normalize_stock(raw: Mapping[str, Any]) -> dict[str, Any]:
    ts = raw.get("technical_snapshot") or {}
    v3p = raw.get("v3_price") or {}
    val = raw.get("valuation") or {}
    vg = raw.get("valuation_guards") or {}
    sp = raw.get("sector_prosperity") or {}
    cp = raw.get("ch5_patterns") or {}
    bc = raw.get("buy_checklist") or {}
    fr = raw.get("five_dim_resonance") or {}
    bank = raw.get("v3_bank_risk") or {}

    hfq_close = _f(v3p.get("hfq_close")) or _f(ts.get("close"))
    raw_close = _f(val.get("raw_close"))
    ma20 = _f(ts.get("ma20"))
    ratio = (raw_close / hfq_close) if raw_close and hfq_close else None
    bias = (hfq_close / ma20 - 1.0) if hfq_close and ma20 else None

    recent = list(cp.get("recent_signals_15d") or [])
    recent_sorted = sorted(recent, key=lambda x: str(x.get("trade_date", "")), reverse=True)

    return {
        "code": raw.get("code"),
        "name": raw.get("name"),
        "industry": raw.get("industry"),
        "raw_close": raw_close,
        "hfq_close": hfq_close,
        "ma20_hfq": ma20,
        "ma20_slope": _f(ts.get("ma20_slope")),
        "close_above_ma20": bool(ts.get("close_above_ma20")),
        "ma_bull_alignment": bool(ts.get("ma_bull_alignment")),
        "ma_bear_alignment": bool(ts.get("ma_bear_alignment")),
        "vol_ratio_5_20": _f(ts.get("vol_ratio_5_20")),
        "ret_5d": _f(ts.get("ret_5d")),
        "bias_ma20": bias,
        "raw_hfq_ratio": ratio,
        "ch5_recent": recent,
        "ch5_recent_sorted": recent_sorted,
        "latest_bull_signal": cp.get("latest_bull_signal"),
        "latest_bear_signal": cp.get("latest_bear_signal"),
        "has_active_uptrend_break_10d": bool(cp.get("has_active_uptrend_break_10d")),
        "has_negative_vol_top_15d": bool(cp.get("has_negative_vol_top_15d")),
        "recommended_stop_price_hfq": _f(cp.get("recommended_stop_price_hfq")),
        "stop_price_source": cp.get("stop_price_source"),
        "checklist_tier": bc.get("tier"),
        "checklist_pass_count": bc.get("pass_count"),
        "checklist_fail_count": bc.get("fail_count"),
        "checklist_unknown_count": bc.get("unknown_count"),
        "checklist_items": bc.get("items") or [],
        "five_dim_verdict": fr.get("verdict"),
        "five_dim_up": fr.get("up_count"),
        "five_dim_down": fr.get("down_count"),
        "five_dim_dimensions": fr.get("dimensions") or [],
        "sector_status": sp.get("status"),
        "sector_stage": _safe_stage(sp.get("stage")),
        "sector_top_stagnation": sp.get("top_stagnation"),
        "sector_tail_ebb_warning": sp.get("tail_ebb_warning"),
        "sector_above_ma20": sp.get("sector_above_ma20"),
        "low_pe_declining_trap": bool(vg.get("low_pe_declining_trap")),
        "small_cap_loss_red_flag": bool(vg.get("small_cap_loss_red_flag")),
        "st_redline_reject": bool(vg.get("st_redline_reject")),
        "ch4_flags": list(vg.get("ch4_flags") or []),
        "pe_ttm": _f(vg.get("pe_ttm")),
        "peg": _f(vg.get("peg")),
        "earnings_trend_status": vg.get("earnings_trend_status"),
        "v3_fundamental_status": raw.get("v3_fundamental_status"),
        "v3_quadrant": raw.get("v3_quadrant"),
        "bank_risk_status": bank.get("status"),
        "bank_risk_flags": list(bank.get("risk_flags") or []),
        "bank_warnings": list(bank.get("warnings") or []),
        "bank_metrics": bank.get("metrics") or {},
    }


def _ensure_normalized(stock: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if stock is None:
        return None
    if "technical_snapshot" in stock:
        return normalize_stock(stock)
    return dict(stock)


# ---------------------------------------------------------------------------
# IDEA-008 M2.5 Wyckoff x hard-supply read-only adapter helpers
# ---------------------------------------------------------------------------

_WYCKOFF_DIRECTION_CN = {"UP": "偏多", "DOWN": "偏空", "NEUTRAL": "中性", "UNKNOWN": "未知"}
_HOLDING_VERDICT_CN = {
    "HOLD_HEALTHY": "健康持有",
    "TRIM_HALF_WARN": "减半警示",
    "EXIT_TRIGGERED": "触发离场",
}
_PLAN_VERDICT_CN = {
    "PLAN_APPROVED_FOR_HUMAN_SIGN": "可由人签核",
    "PLAN_BLOCKED_BY_REDLINE": "红线拦截",
    "PLAN_NEEDS_REVISION": "计划需修订",
}
_PRECHECK_VERDICT_CN = {
    "REDLINE_PASS": "红线通过",
    "REDLINE_BLOCKED": "红线拦截",
}


def _resolve_wyckoff_for_symbol(
    *,
    wyckoff_m25_payload: Mapping[str, Any] | None = None,
    wyckoff_supply: Mapping[str, Any] | None = None,
    wyckoff_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
    symbol: str | None = None,
) -> dict[str, Any]:
    if wyckoff_supply is not None:
        return resolve_wyckoff_supply(wyckoff_supply, symbol)
    if wyckoff_by_symbol is not None and symbol:
        entry = wyckoff_by_symbol.get(symbol)
        if entry is not None:
            return resolve_wyckoff_supply(entry, symbol)
    return resolve_wyckoff_supply(wyckoff_m25_payload, symbol)


def _looks_like_relative_strength_summary(node: Mapping[str, Any]) -> bool:
    if "status" not in node:
        return False
    if "line_cn" not in node and "one_line_cn" not in node:
        return False
    return not any(
        key in node
        for key in ("user_targets", "market_only", "primary_dual_layer", "sector_layers")
    )


def _resolve_relative_strength_for_symbol(
    *,
    relative_strength_payload: Mapping[str, Any] | None = None,
    relative_strength_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
    symbol: str | None = None,
) -> dict[str, Any]:
    """Resolve the 1-line read-only relative-strength summary for one symbol.

    The summary is mounted only inside the isolated supply/demand card; it never
    feeds dimension 4, S1-S7 triggers, redlines or the main verdict.
    """
    if relative_strength_by_symbol is not None and symbol:
        entry = relative_strength_by_symbol.get(symbol)
        if isinstance(entry, Mapping):
            node = {str(k): v for k, v in entry.items()}
            if _looks_like_relative_strength_summary(node):
                return normalize_relative_strength_summary(node)
            if "market_only" in node and "symbol" in node:
                return resolve_relative_strength_summary({"user_targets": [node]}, symbol)
            return resolve_relative_strength_summary(node, symbol)
        if relative_strength_payload is None:
            return resolve_relative_strength_summary({"user_targets": []}, symbol)
    return resolve_relative_strength_summary(relative_strength_payload, symbol)


def _stock_trend_direction(stock: Mapping[str, Any]) -> str:
    above = bool(stock.get("close_above_ma20"))
    slope = _f(stock.get("ma20_slope"))
    if slope is None:
        return "NEUTRAL"
    if above and slope >= 0:
        return "UP"
    if (not above) and slope < 0:
        return "DOWN"
    return "NEUTRAL"


def _derive_dim1(stock: Mapping[str, Any]) -> str:
    above = stock.get("close_above_ma20")
    slope = _f(stock.get("ma20_slope"))
    active_break = bool(stock.get("has_active_uptrend_break_10d"))
    if above is None or slope is None:
        return "UNKNOWN"
    if above and slope > 0 and not active_break:
        return "UP"
    if (not above) and (slope <= 0 or active_break):
        return "DOWN"
    return "NEUTRAL"


def _derive_dim2(stock: Mapping[str, Any]) -> str:
    if bool(stock.get("ma_bull_alignment")):
        return "UP"
    if bool(stock.get("ma_bear_alignment")):
        return "DOWN"
    return "NEUTRAL"


def _derive_dim3(stock: Mapping[str, Any]) -> str:
    latest_bear = stock.get("latest_bear_signal")
    bear_exit = isinstance(latest_bear, Mapping) and latest_bear.get("signal_type") == "EXIT"
    if bool(stock.get("has_negative_vol_top_15d")) or bear_exit:
        return "DOWN"
    latest_bull = stock.get("latest_bull_signal")
    if isinstance(latest_bull, Mapping) and latest_bull.get("signal_type") in (
        "BUY_SETUP",
        "CONFIRM",
        "WATCH",
    ):
        return "UP"
    recent = stock.get("ch5_recent")
    if isinstance(recent, Sequence) and not isinstance(recent, (str, bytes)):
        for item in recent:
            if isinstance(item, Mapping) and item.get("direction") == "BULL":
                if item.get("signal_type") in ("BUY_SETUP", "CONFIRM", "WATCH"):
                    return "UP"
    vr = _f(stock.get("vol_ratio_5_20"))
    ret5 = _f(stock.get("ret_5d"))
    if vr is None:
        return "UNKNOWN"
    if vr >= 1.0 and ret5 is not None and ret5 > 0:
        return "UP"
    return "NEUTRAL"


def _derive_dim5(stock: Mapping[str, Any]) -> str:
    fund_status = stock.get("v3_fundamental_status")
    hard_reject = (
        fund_status == "FUND_RISK"
        or bool(stock.get("st_redline_reject"))
        or bool(stock.get("small_cap_loss_red_flag"))
        or bool(stock.get("low_pe_declining_trap"))
        or stock.get("bank_risk_status") == "BANK_RISK_FLAG"
    )
    if hard_reject:
        return "DOWN"
    if fund_status == "FUND_STRONG" or stock.get("earnings_trend_status") == "EARNINGS_TREND_UP":
        return "UP"
    if fund_status is None and stock.get("earnings_trend_status") is None:
        return "UNKNOWN"
    return "NEUTRAL"


def _upstream_five_dimensions(stock: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    raw = stock.get("five_dim_dimensions")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return None
    by_dim: dict[int, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        dim_no = item.get("dim")
        if not isinstance(dim_no, int) or isinstance(dim_no, bool):
            continue
        node = dict(item)
        direction = str(node.get("direction") or "UNKNOWN")
        node["dim"] = dim_no
        node["direction"] = (
            direction if direction in ("UP", "DOWN", "NEUTRAL", "UNKNOWN") else "UNKNOWN"
        )
        by_dim[dim_no] = node
    if not all(dim in by_dim for dim in (1, 2, 3, 5)):
        return None
    return [by_dim[dim] for dim in sorted(by_dim)]


def _build_five_dim_observation(
    stock: Mapping[str, Any],
    ws: Mapping[str, Any],
    *,
    threshold: int,
) -> dict[str, Any]:
    upstream = _upstream_five_dimensions(stock)
    if upstream is not None:
        base = [dim for dim in upstream if dim.get("dim") != 4]
    else:
        base = [
            {
                "dim": 1,
                "name": "大方向(趋势线/MA20)",
                "direction": _derive_dim1(stock),
                "proxy_tag": "HFQ_MA20_AND_CH5_TRENDLINE",
            },
            {
                "dim": 2,
                "name": "节奏(均线排列)",
                "direction": _derive_dim2(stock),
                "proxy_tag": "HFQ_MA5_10_20",
            },
            {
                "dim": 3,
                "name": "进出场(形态+量能)",
                "direction": _derive_dim3(stock),
                "proxy_tag": "IDEA012_CH5_AND_VR",
            },
            {
                "dim": 5,
                "name": "基本面+业绩",
                "direction": _derive_dim5(stock),
                "proxy_tag": "V3_FUNDAMENTAL_STATUS",
            },
        ]
    loaded = ws.get("status") == "LOADED"
    ws_direction = str(ws.get("direction") or "UNKNOWN")
    dim4 = {
        "dim": 4,
        "name": DIM4_NAME,
        "direction": ws_direction,
        "proxy_tag": (
            "IDEA008_M25_WYCKOFF_X_HARD_SUPPLY" if loaded else "IDEA008_M25_INPUT_MISSING"
        ),
        "direction_cn": _WYCKOFF_DIRECTION_CN.get(ws_direction, "未知"),
        "reason_cn": ws.get("reason_cn") or "",
    }
    dims = sorted([*base, dim4], key=lambda node: int(node["dim"]))
    up_count = sum(1 for node in dims if node["direction"] == "UP")
    down_count = sum(1 for node in dims if node["direction"] == "DOWN")
    unknown_count = sum(1 for node in dims if node["direction"] == "UNKNOWN")
    dim5_direction = next((node["direction"] for node in dims if node["dim"] == 5), "UNKNOWN")
    if unknown_count == 0:
        status = "COMPLETE_FIVE_DIM"
        status_cn = "五维完整观察"
        tail = "五维完整观察：五个维度均有明确方向，仍不构成投资建议。"
    elif dim5_direction == "UNKNOWN":
        status = "PARTIAL_TECH_ONLY_NO_FUNDAMENTAL"
        status_cn = "技术面部分观察（基本面缺失）"
        tail = "基本面维度缺失或 ETF 不适用，不构成完整五维结论。"
    else:
        status = "PARTIAL_NO_L2_PROXY"
        status_cn = "部分维度观察（缺供需筹码维度）"
        tail = "已点亮基本面维度，仅缺供需筹码（威科夫×硬供需）维度，不构成完整五维结论。"
    return {
        "dim4_name": DIM4_NAME,
        "dimensions": dims,
        "up_count": up_count,
        "down_count": down_count,
        "unknown_count": unknown_count,
        "status": status,
        "status_cn": status_cn,
        "detail": f"向上 {up_count} 维，向下 {down_count} 维，未知 {unknown_count} 维；" + tail,
        "trigger_threshold": threshold,
        "governance": dict(GOVERNANCE),
    }


def _attach_wyckoff_outputs(
    *,
    ws: Mapping[str, Any],
    trend_direction: str,
    main_judge_note: str,
    relative_strength_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "wyckoff_supply_card": build_wyckoff_supply_card(
            ws,
            trend_direction=trend_direction,
            main_judge_note=main_judge_note,
            relative_strength_summary=relative_strength_summary,
        ),
        "vap_support_reference": build_vap_support_reference(ws),
        "risk_ruler_reference": build_risk_ruler_reference(ws),
    }


# ---------------------------------------------------------------------------
# Upstream context adapters (honest UNKNOWN when missing)
# ---------------------------------------------------------------------------


def build_market_context(
    d7: Mapping[str, Any] | None,
    macro_payload: Mapping[str, Any] | None = None,
    as_of_date: str | date | None = None,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    macro_cycle = build_macro_cycle_context(macro_payload, as_of_date, rules)
    if not d7:
        return {
            "status": "UNKNOWN",
            "reason": "IDEA007_INPUT_MISSING",
            "has_quote_verified": None,
            "market_breakdown_confirmed": None,
            "macro_cycle": macro_cycle,
            "notes": ["未提供 IDEA-007 大盘数据；市场状态保持 UNKNOWN。"],
        }
    ext = d7.get("latest_extension") or {}
    full = d7.get("latest_full") or {}
    lights_status = ext.get("lights_status")
    frozen = "FROZEN" in str(lights_status or "").upper()

    indices: dict[str, Any] = {}
    for code, node in (ext.get("indices") or {}).items():
        indices[code] = {
            "close": node.get("close"),
            "ma20": node.get("ma20"),
            "trend_state": (node.get("trend") or {}).get("state"),
            "ladder_layer": (node.get("ladder") or {}).get("layer"),
            "breakdown_state": (node.get("breakdown") or {}).get("state"),
            "status": node.get("status"),
            "amount_available": node.get("amount_available"),
        }
    breakdown_states = [v["breakdown_state"] for v in indices.values() if v.get("breakdown_state")]
    market_breakdown_confirmed = any(
        s in {"ALERT", "CONFIRMED", "BREAKDOWN_CONFIRMED"} for s in breakdown_states
    )

    if frozen:
        extension_lights = {
            "volume": "UNKNOWN",
            "leadership": "UNKNOWN",
            "profit": "UNKNOWN",
        }
        has_quote_verified: bool | None = None
        honesty = (
            f"延展期 {ext.get('date')} 的三盏灯冻结在 {full.get('date')}，"
            "成交额灯依赖 TDX 成交额但延展期无 amount，故延展期三灯诚实标 UNKNOWN，不冒充 PASS。"
        )
    else:
        extension_lights = {
            "volume": (ext.get("lights") or {}).get("volume", "UNKNOWN"),
            "leadership": (ext.get("lights") or {}).get("leadership", "UNKNOWN"),
            "profit": (ext.get("lights") or {}).get("profit", "UNKNOWN"),
        }
        has_quote_verified = None
        honesty = "延展期三灯状态未在本适配器中验证，保持 UNKNOWN。"

    index_statuses = {v.get("status") for v in indices.values() if v.get("status")}
    if index_statuses == {"PARTIAL_PRICE_ONLY"}:
        market_status = "PARTIAL_PRICE_ONLY"
    elif index_statuses:
        market_status = ",".join(sorted(index_statuses))
    else:
        market_status = "UNKNOWN"

    return {
        "status": market_status,
        "extension_date": ext.get("date"),
        "lights_status": lights_status,
        "lights_reason": ext.get("lights_reason"),
        "extension_three_lights": extension_lights,
        "stale_latest_full_date": full.get("date"),
        "stale_three_lights": {
            k: (v or {}).get("light") for k, v in (full.get("three_lights") or {}).items()
        },
        "stale_tradability": full.get("tradability"),
        "indices": indices,
        "market_breakdown_confirmed": market_breakdown_confirmed,
        "has_quote_verified": has_quote_verified,
        "honesty_note": honesty,
        "macro_cycle": macro_cycle,
    }


def build_sector_context(d6: Mapping[str, Any] | None) -> dict[str, Any]:
    if not d6:
        return {
            "status": "UNKNOWN",
            "reason": "IDEA006_INPUT_MISSING",
            "sectors": {},
            "notes": ["未提供 IDEA-006 板块雷达；板块状态保持 UNKNOWN。"],
        }
    latest = d6.get("latest_2026_12_14") or {}
    sectors: dict[str, Any] = {}
    for pilot in latest.get("pilots") or []:
        node = pilot.get("latest") or pilot
        top = node.get("top_stagnation") or {}
        tail = node.get("tail_ebb") or {}
        sectors[pilot.get("industry")] = {
            "industry": pilot.get("industry"),
            "theme": pilot.get("theme"),
            "date": node.get("date") or latest.get("date"),
            "period": node.get("period"),
            "claim_scope": node.get("claim_scope") or latest.get("claim_scope"),
            "amount_status": node.get("amount_status") or latest.get("amount_status"),
            "engine_stage_candidates": node.get("engine_stage_candidates") or [],
            "proxy_four_state": node.get("proxy_four_state"),
            "top_stagnation": bool(top.get("triggered")),
            "top_stagnation_detail": top,
            "tail_ebb_warning": bool(tail.get("tail_ebb_warning")),
            "tail_ebb_detail": tail,
            "sector_above_ma20": tail.get("sector_above_ma20"),
        }
    return {
        "status": "LOADED" if sectors else "UNKNOWN",
        "date": latest.get("date"),
        "sectors": sectors,
        "notes": [
            "板块数据 claim_scope 为价格/代理口径；成交额相关字段为 UNKNOWN。",
        ],
    }


def sector_for_industry(
    sector_ctx: Mapping[str, Any] | None, industry: str | None
) -> dict[str, Any]:
    if not sector_ctx or not industry:
        return {"status": "UNKNOWN", "reason": "SECTOR_CONTEXT_MISSING"}
    node = (sector_ctx.get("sectors") or {}).get(industry)
    if not node:
        return {
            "status": "UNKNOWN",
            "reason": "SECTOR_NOT_IN_IDEA006_OR_NO_HISTORY",
            "industry": industry,
        }
    return {"status": "LOADED", **node}


def valuation_band_for(code: str, d5: Mapping[str, Any] | None) -> dict[str, Any]:
    if not d5:
        return {"status": "UNKNOWN", "reason": "IDEA005_INPUT_MISSING"}
    stocks = d5.get("stocks") or {}
    if code not in stocks:
        return {
            "status": "VALUATION_BAND_NOT_IN_PILOT",
            "note": "非 IDEA-005 试点股，诚实标 VALUATION_BAND_NOT_IN_PILOT。",
        }
    s = stocks[code]
    bc = s.get("branch_c") or {}
    prem = s.get("valuation_premises") or {}
    return {
        "status": "IN_PILOT",
        "model": bc.get("model"),
        "band_status": bc.get("status"),
        "guard": bc.get("guard"),
        "dcf_status": bc.get("dcf_status"),
        "implied_g5_range": bc.get("implied_g5_range"),
        "neutral_g5_point": bc.get("neutral_g5_point"),
        "implied_k_range": bc.get("implied_k_range"),
        "n_feasible_k": bc.get("n_feasible_k"),
        "overlap_status": bc.get("overlap_status"),
        "implied_roe_range": prem.get("implied_roe_range"),
        "neutral_implied_roe": prem.get("neutral_implied_roe"),
        "price_unadjusted": (s.get("multiples") or {}).get("price_unadjusted"),
        "note": "IDEA-005 反向估值带，仅 5 试点股；未校准，不构成投资建议。",
    }


def build_valuation_context(d5: Mapping[str, Any] | None) -> dict[str, Any]:
    if not d5:
        return {
            "status": "UNKNOWN",
            "reason": "IDEA005_INPUT_MISSING",
            "pilot_codes": [],
        }
    return {
        "status": "LOADED",
        "cutoff": d5.get("cutoff"),
        "pilot_codes": sorted((d5.get("stocks") or {}).keys()),
        "non_pilot_label": "VALUATION_BAND_NOT_IN_PILOT",
        "note": "仅 5 只试点股有反向估值带；其余 29 股诚实标 VALUATION_BAND_NOT_IN_PILOT。",
    }


# ---------------------------------------------------------------------------
# Reasons audit
# ---------------------------------------------------------------------------


def audit_reasons(reasons: Sequence[Any] | None, rules: Mapping[str, Any]) -> dict[str, Any]:
    cfg = rules["reason_audit"]
    min_n = int(cfg["min_reasons"])
    min_len = int(cfg["min_reason_length"])
    vague_phrases = list(cfg["vague_phrases"])
    allowed_types = set(cfg["evidence_types"])
    rumor_words = ("听说", "据说", "传闻", "朋友说", "群里", "大V", "老师推荐", "消息面")

    results: list[dict[str, Any]] = []
    for index, item in enumerate(reasons or []):
        if isinstance(item, str):
            text = item
            etype = None
        else:
            text = str(item.get("text", ""))
            etype = item.get("evidence_type")
        text = text.strip()
        issues: list[str] = []
        if len(text) < min_len:
            issues.append("REASON_TOO_SHORT")
        if any(phrase in text for phrase in vague_phrases):
            issues.append("REASON_TOO_VAGUE")
        if any(word in text for word in rumor_words):
            issues.append("REASON_RUMOR_BASED")
        if etype not in allowed_types:
            issues.append("REASON_INVALID_EVIDENCE_TYPE")
        results.append(
            {
                "index": index,
                "text": text,
                "evidence_type": etype,
                "valid": not issues,
                "issues": issues,
            }
        )

    valid_count = sum(1 for item in results if item["valid"])
    passed = valid_count >= min_n
    if not results:
        status = "NO_REASONS_PROVIDED"
    elif passed:
        status = "PASS"
    else:
        status = "INSUFFICIENT_OR_VAGUE_REASONS"
    return {
        "status": status,
        "passed": passed,
        "valid_count": valid_count,
        "required": min_n,
        "reasons": results,
        "vague_detected": any("REASON_TOO_VAGUE" in item["issues"] for item in results),
    }


# ---------------------------------------------------------------------------
# Stop price and take-profit guardrails
# ---------------------------------------------------------------------------


def compute_stop_plan(
    setup_type: str | None,
    stock: Mapping[str, Any],
    rules: Mapping[str, Any],
    *,
    anchors: Mapping[str, Any] | None = None,
    explicit_stop_hfq: float | None = None,
    entry_price_hfq: float | None = None,
) -> dict[str, Any]:
    setup = rules["buy_setups"].get(setup_type) if setup_type else None
    if setup is None:
        return {
            "status": "MISSING_SETUP",
            "setup_type": setup_type,
            "detail": "未提供或未知的买点类型。",
        }
    hfq_close = _f(stock.get("hfq_close"))
    raw_close = _f(stock.get("raw_close"))
    if not hfq_close or not raw_close:
        return {
            "status": "MISSING_PRICE",
            "setup_type": setup_type,
            "detail": "缺少同日 raw_close / hfq_close，无法换算。",
        }
    ratio = raw_close / hfq_close
    anchor_key = setup["stop_anchor"]
    anchors = dict(anchors or {})
    fallback_used = False

    policy = _personal_risk_policy(rules)
    hard_stop_pct = float(policy["new_position_hard_stop_pct"])
    entry_price = _f(entry_price_hfq)
    new_position_hard_stop_hfq: float | None = (
        round(entry_price * (1.0 + hard_stop_pct), 4)
        if entry_price is not None and entry_price > 0
        else None
    )
    hard_stop_applied = False

    if explicit_stop_hfq is not None:
        stop_hfq = float(explicit_stop_hfq)
        anchor_source = "EXPLICIT_STOP"
    else:
        value = anchors.get(anchor_key)
        if value is None and anchor_key != "ma20":
            value = anchors.get("pattern_stop_price")
            if value is not None:
                fallback_used = False
        if value is None:
            value = anchors.get("ma20")
            if value is None:
                value = stock.get("ma20_hfq")
            fallback_used = True
        if value is None:
            if new_position_hard_stop_hfq is None:
                return {
                    "status": "MISSING_STOP_ANCHOR",
                    "setup_type": setup_type,
                    "anchor_key": anchor_key,
                    "detail": "缺少止损锚点且无 MA20 回退值。",
                }
            stop_hfq = new_position_hard_stop_hfq
            anchor_source = "PERSONAL_HARD_STOP_FLOOR"
            hard_stop_applied = True
        else:
            stop_hfq = float(value)
            anchor_source = f"ANCHOR:{anchor_key}" + ("_FALLBACK_MA20" if fallback_used else "")
            if new_position_hard_stop_hfq is not None and stop_hfq < new_position_hard_stop_hfq:
                stop_hfq = new_position_hard_stop_hfq
                anchor_source = anchor_source + "+PERSONAL_HARD_STOP_FLOOR"
                hard_stop_applied = True

    stop_hfq = round(stop_hfq, 4)
    stop_raw_ref = round(stop_hfq * ratio, 4)
    stop_distance_pct = round(stop_hfq / hfq_close - 1.0, 6)
    result: dict[str, Any] = {
        "status": "OK",
        "setup_type": setup_type,
        "setup_label": setup["label"],
        "stop_rule": setup["stop_rule"],
        "stop_anchor": anchor_key,
        "anchor_source": anchor_source,
        "fallback_used": fallback_used,
        "stop_price_hfq": stop_hfq,
        "stop_price_raw_ref": stop_raw_ref,
        "stop_distance_pct": stop_distance_pct,
        "same_day_ratio_raw_over_hfq": round(ratio, 8),
        "raw_close": raw_close,
        "hfq_close": hfq_close,
        "conversion_method": "SAME_DAY_RAW_OVER_HFQ_RATIO",
    }
    if new_position_hard_stop_hfq is not None:
        result["hard_stop_cap_applied"] = hard_stop_applied
        result["new_position_hard_stop_hfq"] = new_position_hard_stop_hfq
        result["new_position_hard_stop_pct"] = hard_stop_pct
    return result


def build_take_profit_guardrails(
    stock: Mapping[str, Any],
    rules: Mapping[str, Any],
    *,
    entry_price_hfq: float | None = None,
    stop_price_hfq: float | None = None,
    method: str | None = None,
) -> dict[str, Any]:
    hfq_close = _f(stock.get("hfq_close"))
    raw_close = _f(stock.get("raw_close"))
    ratio = (raw_close / hfq_close) if raw_close and hfq_close else None
    cfg = rules["take_profit_guardrails"]

    targets: list[dict[str, Any]] = []
    entry_value = float(entry_price_hfq) if entry_price_hfq is not None else None
    stop_value = float(stop_price_hfq) if stop_price_hfq is not None else None
    risk = entry_value - stop_value if entry_value is not None and stop_value is not None else None
    if risk is not None and risk > 0 and entry_value is not None:
        for multiple in cfg["TARGET_LADDER"]["target_r_multiples"]:
            target_hfq = round(entry_value + multiple * risk, 4)
            targets.append(
                {
                    "r_multiple": multiple,
                    "target_price_hfq": target_hfq,
                    "target_price_raw_ref": (round(target_hfq * ratio, 4) if ratio else None),
                }
            )

    ma20 = _f(stock.get("ma20_hfq"))
    return {
        "selected_method": method,
        "methods": {
            "TARGET_LADDER": {
                "label": cfg["TARGET_LADDER"]["label"],
                "rule": cfg["TARGET_LADDER"]["rule"],
                "risk_per_share_hfq": _round(risk, 4),
                "targets": targets,
            },
            "MA20_EXIT": {
                "label": cfg["MA20_EXIT"]["label"],
                "rule": cfg["MA20_EXIT"]["rule"],
                "ma20_hfq": ma20,
                "ma20_raw_ref": round(ma20 * ratio, 4) if ma20 and ratio else None,
            },
            "TRAILING_STOP": {
                "label": cfg["TRAILING_STOP"]["label"],
                "rule": cfg["TRAILING_STOP"]["rule"],
                "trail_step_pct": cfg["TRAILING_STOP"]["trail_step_pct"],
                "max_giveback_pct": cfg["TRAILING_STOP"]["max_giveback_pct"],
            },
        },
        "note": "三种止盈方法选一种写下来执行；不是投资建议。",
    }


# ---------------------------------------------------------------------------
# Pre-trade redlines and 8-item checklist
# ---------------------------------------------------------------------------


def _has_recent_confirmation(
    stock: Mapping[str, Any], rules: Mapping[str, Any], as_of: date | None
) -> bool:
    allowed = set(rules.get("confirmation_pattern_ids") or [])
    for signal in stock.get("ch5_recent_sorted") or []:
        if signal.get("direction") != "BULL":
            continue
        if signal.get("signal_type") not in {"BUY_SETUP", "CONFIRM"}:
            continue
        if signal.get("pattern_id") not in allowed:
            continue
        signal_date = _parse_date(signal.get("trade_date"))
        if as_of and signal_date:
            if (as_of - signal_date).days <= _CONFIRMATION_MAX_AGE_DAYS:
                return True
        elif not as_of:
            return True
    return False


def check_redlines(
    plan: Mapping[str, Any],
    stock: Mapping[str, Any],
    rules: Mapping[str, Any],
    market_ctx: Mapping[str, Any] | None,
    sector_ctx: Mapping[str, Any] | None,
    stop_plan: Mapping[str, Any],
    reason_audit: Mapping[str, Any],
    *,
    as_of: date | None = None,
) -> dict[str, Any]:
    redlines_cfg = {r["id"]: r for r in rules["redlines"]}
    results: list[dict[str, Any]] = []

    def add(rid: str, triggered: bool, detail: str) -> None:
        cfg = redlines_cfg[rid]
        results.append(
            {
                "id": rid,
                "name": cfg["name"],
                "rule": cfg["rule"],
                "action": cfg["action"],
                "triggered": bool(triggered),
                "passed": not bool(triggered),
                "detail": detail,
            }
        )

    # 1. NO_ST
    name = str(stock.get("name") or plan.get("name") or "")
    code = str(stock.get("code") or plan.get("code") or "")
    is_st = bool(re.search(r"\*?ST", name.upper())) or bool(stock.get("st_redline_reject"))
    add(
        "NO_ST",
        is_st,
        f"name={name!r}, code={code!r}, st_redline_reject={stock.get('st_redline_reject')}",
    )

    # 2. NO_MID_DOWNTREND_CATCH
    below_ma20 = stock.get("close_above_ma20") is False
    confirmation = _has_recent_confirmation(stock, rules, as_of)
    active_break = bool(stock.get("has_active_uptrend_break_10d"))
    triggered2 = below_ma20 and not (confirmation and not active_break)
    add(
        "NO_MID_DOWNTREND_CATCH",
        triggered2,
        f"close_above_ma20={stock.get('close_above_ma20')}, "
        f"recent_confirmation={confirmation}, active_break={active_break}",
    )

    # 3. NO_FULL_POSITION
    position_pct = _f(plan.get("position_pct"))
    total_pct = _f(plan.get("proposed_total_position_pct"))
    if total_pct is None:
        total_pct = position_pct
    pos_cfg = rules["position_rules"]
    policy = _personal_risk_policy(rules)
    single_stock_max_pct = float(policy["single_stock_max_pct"])
    over_first = position_pct is None or position_pct > float(pos_cfg["first_entry_max_pct"])
    over_total = total_pct is None or total_pct > float(pos_cfg["total_position_max_pct"])
    proposed_single = _f(plan.get("proposed_single_stock_pct"))
    over_single = proposed_single is not None and proposed_single > single_stock_max_pct
    action = str(plan.get("action") or "").upper()
    current_pnl = _f(plan.get("current_pnl_pct"))
    legacy_holding = bool(plan.get("legacy_holding"))
    add_on_loss = bool(plan.get("is_add_on_loss") is True) or (
        legacy_holding and action == "ADD" and (current_pnl or 0.0) < 0
    )
    triggered3 = over_first or over_total or over_single or add_on_loss
    detail3 = (
        f"position_pct={position_pct}, proposed_total_position_pct={total_pct}, "
        f"limits=({pos_cfg['first_entry_max_pct']}, {pos_cfg['total_position_max_pct']}); "
        f"batching_plan={pos_cfg['batching_plan']}"
    )
    if over_single:
        detail3 += (
            f"; SINGLE_STOCK_CAP_EXCEEDED: proposed_single_stock_pct={proposed_single}, "
            f"single_stock_max_pct={single_stock_max_pct}"
        )
    if add_on_loss:
        detail3 += "; NO_ADD_ON_LOSS / 严禁浮亏摊平"
    add("NO_FULL_POSITION", triggered3, detail3)

    # 4. NO_CHASE_ACCELERATION
    bias = _f(stock.get("bias_ma20"))
    threshold = float(rules["chase_acceleration"]["bias_ma20_block_threshold"])
    triggered4 = bias is not None and bias >= threshold
    add(
        "NO_CHASE_ACCELERATION",
        triggered4,
        f"bias_ma20={None if bias is None else round(bias, 6)}, threshold={threshold}",
    )

    # 5. DISCIPLINE_PLAN_REQUIRED
    setup_type = plan.get("setup_type")
    tp_method = plan.get("take_profit_method")
    plan_missing = (
        setup_type not in rules["buy_setups"]
        or stop_plan.get("status") != "OK"
        or tp_method not in rules["take_profit_guardrails"]
    )
    add(
        "DISCIPLINE_PLAN_REQUIRED",
        plan_missing,
        f"setup_type={setup_type}, stop_status={stop_plan.get('status')}, "
        f"take_profit_method={tp_method}",
    )

    # 6. NO_LEVERAGE_BORROWED_MONEY
    uses_leverage = bool(plan.get("uses_leverage_or_debt"))
    add(
        "NO_LEVERAGE_BORROWED_MONEY",
        uses_leverage,
        f"uses_leverage_or_debt={uses_leverage}",
    )

    # 7. NO_RUMOR_WITHOUT_CHART
    news_only = bool(plan.get("news_only"))
    if not news_only and reason_audit.get("reasons"):
        non_news = any(
            r.get("valid") and r.get("evidence_type") not in {"NEWS", "RUMOR"}
            for r in reason_audit["reasons"]
        )
        if not non_news and any(
            "REASON_RUMOR_BASED" in r.get("issues", []) for r in reason_audit["reasons"]
        ):
            news_only = True
    chart_confirmed = plan.get("chart_confirmed")
    if chart_confirmed is None:
        chart_confirmed = (
            bool(stock.get("close_above_ma20"))
            and setup_type in rules["buy_setups"]
            and setup_type != "MA20_GENERIC"
        )
    triggered7 = news_only and not bool(chart_confirmed)
    add(
        "NO_RUMOR_WITHOUT_CHART",
        triggered7,
        f"news_only={news_only}, chart_confirmed={bool(chart_confirmed)}",
    )

    blocked = [r["id"] for r in results if r["triggered"]]
    return {
        "results": results,
        "blocked_ids": blocked,
        "passed": not blocked,
        "batching_plan": pos_cfg["batching_plan"] if triggered3 else None,
    }


def _build_checklist_8(
    plan: Mapping[str, Any],
    stock: Mapping[str, Any],
    rules: Mapping[str, Any],
    market_ctx: Mapping[str, Any] | None,
    stop_plan: Mapping[str, Any],
    reason_audit: Mapping[str, Any],
    redline_result: Mapping[str, Any],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    def item(iid: str, status: str, detail: str) -> None:
        items.append({"id": iid, "status": status, "detail": detail})

    market_ctx = market_ctx or {}
    # 1 market has quote
    quote = market_ctx.get("has_quote_verified")
    if quote is True:
        item("1_market_has_quote", "PASS", "市场行情已由上游确认。")
    elif quote is False:
        item("1_market_has_quote", "FAIL", "市场行情未确认。")
    else:
        item(
            "1_market_has_quote",
            "UNKNOWN",
            market_ctx.get(
                "honesty_note",
                "未提供可核实的市场三灯/成交额状态；保持 UNKNOWN。",
            ),
        )

    # 2 emotion cycle
    stage = plan.get("emotion_cycle_stage")
    if stage is None:
        item("2_not_main_downtrend", "UNKNOWN", "无情绪周期数据源，保持 UNKNOWN。")
    elif str(stage).upper() == "MAIN_DOWNTREND":
        item("2_not_main_downtrend", "FAIL", f"emotion_cycle_stage={stage}")
    else:
        item("2_not_main_downtrend", "PASS", f"emotion_cycle_stage={stage}")

    # 3 mainline
    mainline = plan.get("is_mainline")
    if mainline is None:
        item("3_mainline_direction", "UNKNOWN", "主线/支线判定未提供，保持 UNKNOWN。")
    elif mainline:
        item("3_mainline_direction", "PASS", "计划声明为主线方向。")
    else:
        item("3_mainline_direction", "FAIL", "计划声明为支线，需轻仓短线。")

    # 4 three reasons
    if reason_audit.get("passed"):
        item(
            "4_three_reasons",
            "PASS",
            f"有效理由 {reason_audit['valid_count']}/{reason_audit['required']}",
        )
    else:
        item(
            "4_three_reasons",
            "FAIL",
            f"有效理由 {reason_audit.get('valid_count')}/{reason_audit.get('required')}; "
            f"status={reason_audit.get('status')}",
        )

    # 5 six checklist >=5
    pass_count = stock.get("checklist_pass_count")
    if pass_count is None:
        item("5_six_checklist_ge5", "UNKNOWN", "无六项清单结果。")
    elif int(pass_count) >= 5:
        item(
            "5_six_checklist_ge5",
            "PASS",
            f"六项清单通过 {pass_count}/6（tier={stock.get('checklist_tier')}）",
        )
    else:
        item(
            "5_six_checklist_ge5",
            "FAIL",
            f"六项清单仅通过 {pass_count}/6（tier={stock.get('checklist_tier')}）",
        )

    # 6 clear technical setup
    setup_type = plan.get("setup_type")
    if setup_type in rules["buy_setups"] and (
        setup_type != "MA20_GENERIC" or stock.get("latest_bull_signal")
    ):
        item("6_clear_technical_setup", "PASS", f"setup_type={setup_type}")
    else:
        item(
            "6_clear_technical_setup",
            "FAIL",
            f"setup_type={setup_type}，无明确技术买点。",
        )

    # 7 plan written
    plan_written = (
        stop_plan.get("status") == "OK"
        and plan.get("take_profit_method") in rules["take_profit_guardrails"]
        and plan.get("position_pct") is not None
    )
    item(
        "7_plan_written",
        "PASS" if plan_written else "FAIL",
        f"stop_status={stop_plan.get('status')}, "
        f"take_profit_method={plan.get('take_profit_method')}, "
        f"position_pct={plan.get('position_pct')}",
    )

    # 8 not ST / mid / acceleration / rumor
    bad_ids = {"NO_ST", "NO_MID_DOWNTREND_CATCH", "NO_CHASE_ACCELERATION", "NO_RUMOR_WITHOUT_CHART"}
    violated = [rid for rid in redline_result.get("blocked_ids", []) if rid in bad_ids]
    item(
        "8_not_st_mid_high_rumor",
        "FAIL" if violated else "PASS",
        f"violated={violated}",
    )
    return items


def evaluate_pre_trade_plan(
    plan: Mapping[str, Any],
    rules: Mapping[str, Any],
    stock: Mapping[str, Any] | None,
    market_ctx: Mapping[str, Any] | None = None,
    sector_ctx: Mapping[str, Any] | None = None,
    *,
    wyckoff_m25_payload: Mapping[str, Any] | None = None,
    wyckoff_supply: Mapping[str, Any] | None = None,
    wyckoff_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
    relative_strength_payload: Mapping[str, Any] | None = None,
    relative_strength_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    stock_n = _ensure_normalized(stock)
    macro_cycle = (market_ctx or {}).get("macro_cycle") or {}
    personal_policy = _personal_risk_policy(rules)
    proposed_total = plan.get("proposed_total_position_pct")
    if proposed_total is None:
        proposed_total = plan.get("position_pct")
    macro_cap = _build_macro_position_cap(
        market_ctx,
        rules,
        proposed_total_position_pct=proposed_total,
    )
    fear_check = evaluate_fear_bias(
        plan.get("fear_bias", "UNRATED"),
        bias_ma20=(stock_n or {}).get("bias_ma20"),
        slow_clock_zone=macro_cycle.get("slow_clock_zone"),
        dual_clock_regime=macro_cycle.get("dual_clock_regime"),
        rules=rules,
    )
    if stock_n is None:
        ws = _resolve_wyckoff_for_symbol(
            wyckoff_m25_payload=wyckoff_m25_payload,
            wyckoff_supply=wyckoff_supply,
            wyckoff_by_symbol=wyckoff_by_symbol,
            symbol=plan.get("code"),
        )
        rs_summary = _resolve_relative_strength_for_symbol(
            relative_strength_payload=relative_strength_payload,
            relative_strength_by_symbol=relative_strength_by_symbol,
            symbol=plan.get("code"),
        )
        return {
            "schema": "idea009.pre-trade-plan@0.1",
            **GOVERNANCE,
            "verdict": "PLAN_NEEDS_REVISION",
            "reason": "STOCK_RECORD_MISSING",
            "redlines": None,
            "checklist_8": [],
            "reasons": audit_reasons(plan.get("reasons"), rules),
            "stop_plan": {"status": "MISSING_STOCK"},
            "take_profit": None,
            "macro_position_cap": macro_cap,
            "fear_bias_check": fear_check,
            "personal_risk_policy": personal_policy,
            **_attach_wyckoff_outputs(
                ws=ws,
                trend_direction="UNKNOWN",
                main_judge_note="主裁判买前闸门：未知（标的记录缺失）；本卡不改变七条红线结果",
                relative_strength_summary=rs_summary,
            ),
        }

    as_of = _parse_date(plan.get("as_of_date")) or _parse_date(stock_n.get("as_of_date"))
    stop_plan = compute_stop_plan(
        plan.get("setup_type"),
        stock_n,
        rules,
        anchors=plan.get("anchors"),
        explicit_stop_hfq=_f(plan.get("stop_price_hfq")),
        entry_price_hfq=_f(plan.get("entry_price_hfq")),
    )
    reasons = audit_reasons(plan.get("reasons"), rules)
    redline_result = check_redlines(
        plan,
        stock_n,
        rules,
        market_ctx,
        sector_ctx,
        stop_plan,
        reasons,
        as_of=as_of,
    )
    checklist_8 = _build_checklist_8(
        plan, stock_n, rules, market_ctx, stop_plan, reasons, redline_result
    )

    if not redline_result["passed"]:
        verdict = "PLAN_BLOCKED_BY_REDLINE"
    elif all(item["status"] == "PASS" for item in checklist_8):
        verdict = "PLAN_APPROVED_FOR_HUMAN_SIGN"
    else:
        verdict = "PLAN_NEEDS_REVISION"

    take_profit = build_take_profit_guardrails(
        stock_n,
        rules,
        entry_price_hfq=_f(plan.get("entry_price_hfq")),
        stop_price_hfq=stop_plan.get("stop_price_hfq"),
        method=plan.get("take_profit_method"),
    )
    ws = _resolve_wyckoff_for_symbol(
        wyckoff_m25_payload=wyckoff_m25_payload,
        wyckoff_supply=wyckoff_supply,
        wyckoff_by_symbol=wyckoff_by_symbol,
        symbol=stock_n.get("code"),
    )
    rs_summary = _resolve_relative_strength_for_symbol(
        relative_strength_payload=relative_strength_payload,
        relative_strength_by_symbol=relative_strength_by_symbol,
        symbol=stock_n.get("code"),
    )
    verdict_cn = _PLAN_VERDICT_CN.get(verdict, verdict)
    plan_result: dict[str, Any] = {
        "schema": "idea009.pre-trade-plan@0.1",
        **GOVERNANCE,
        "code": stock_n.get("code"),
        "name": stock_n.get("name"),
        "verdict": verdict,
        "redlines": redline_result,
        "reasons": reasons,
        "stop_plan": stop_plan,
        "take_profit": take_profit,
        "checklist_8": checklist_8,
        "macro_position_cap": macro_cap,
        "fear_bias_check": fear_check,
        "personal_risk_policy": personal_policy,
        "warnings": macro_cap.get("warnings", []),
        "note": "PLAN_APPROVED_FOR_HUMAN_SIGN 仅表示可由人签核，不构成自动下单或投资建议。",
        **_attach_wyckoff_outputs(
            ws=ws,
            trend_direction=_stock_trend_direction(stock_n),
            main_judge_note=f"主裁判买前闸门：{verdict_cn}；本卡不改变七条红线结果",
            relative_strength_summary=rs_summary,
        ),
    }
    plan_result["signal_vector"] = adapt_discipline_gate(
        plan_result,
        as_of=as_of.isoformat() if as_of is not None else None,
    ).to_dict()
    return plan_result


# ---------------------------------------------------------------------------
# 34-stock default redline precheck
# ---------------------------------------------------------------------------


def _resolve_batch_setup(stock: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    latest = stock.get("latest_bull_signal")
    if latest:
        setup = _PATTERN_TO_SETUP.get(latest.get("pattern_id"))
        if setup:
            stop = latest.get("stop_price")
            anchors = {"pattern_stop_price": stop} if stop is not None else {}
            return setup, anchors
    return "MA20_GENERIC", {"ma20": stock.get("ma20_hfq")}


def batch_preline_34(
    v4_payload: Mapping[str, Any],
    rules: Mapping[str, Any],
    market_ctx: Mapping[str, Any] | None,
    sector_ctx: Mapping[str, Any] | None,
    valuation_payload: Mapping[str, Any] | None = None,
    *,
    wyckoff_m25_payload: Mapping[str, Any] | None = None,
    wyckoff_supply: Mapping[str, Any] | None = None,
    wyckoff_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
    relative_strength_payload: Mapping[str, Any] | None = None,
    relative_strength_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    defaults = rules["pre_trade_batch_defaults"]
    stocks_raw = v4_payload.get("stocks") or {}
    rows: list[dict[str, Any]] = []
    blocked_counts: dict[str, int] = {}

    for code in sorted(stocks_raw):
        raw = stocks_raw[code]
        stock = normalize_stock(raw)
        setup_type, anchors = _resolve_batch_setup(stock)
        plan = {
            "code": code,
            "name": stock.get("name"),
            "as_of_date": v4_payload.get("as_of_date"),
            "setup_type": setup_type,
            "anchors": anchors,
            "position_pct": defaults["position_pct"],
            "proposed_total_position_pct": defaults["proposed_total_position_pct"],
            "take_profit_method": defaults["take_profit_method"],
            "uses_leverage_or_debt": defaults["uses_leverage_or_debt"],
            "news_only": defaults["news_only"],
            "chart_confirmed": bool(stock.get("close_above_ma20")),
            "reasons": [],
        }
        evaluation = evaluate_pre_trade_plan(
            plan,
            rules,
            stock,
            market_ctx,
            sector_ctx,
            wyckoff_m25_payload=wyckoff_m25_payload,
            wyckoff_supply=wyckoff_supply,
            wyckoff_by_symbol=wyckoff_by_symbol,
            relative_strength_payload=relative_strength_payload,
            relative_strength_by_symbol=relative_strength_by_symbol,
        )
        blocked = evaluation["redlines"]["blocked_ids"]
        for rid in blocked:
            blocked_counts[rid] = blocked_counts.get(rid, 0) + 1
        rows.append(
            {
                "code": code,
                "name": stock.get("name"),
                "industry": stock.get("industry"),
                "v3_quadrant": stock.get("v3_quadrant"),
                "checklist_tier": stock.get("checklist_tier"),
                "checklist_pass_count": stock.get("checklist_pass_count"),
                "five_dim_verdict": stock.get("five_dim_verdict"),
                "five_dim_up": stock.get("five_dim_up"),
                "five_dim_down": stock.get("five_dim_down"),
                "close_above_ma20": stock.get("close_above_ma20"),
                "bias_ma20": _round(stock.get("bias_ma20"), 6),
                "default_setup_type": setup_type,
                "stop_plan": evaluation["stop_plan"],
                "redline_passed": evaluation["redlines"]["passed"],
                "blocked_redlines": blocked,
                "redline_results": evaluation["redlines"]["results"],
                "precheck_verdict": (
                    "REDLINE_PASS" if evaluation["redlines"]["passed"] else "REDLINE_BLOCKED"
                ),
                "plan_verdict_default": evaluation["verdict"],
                "macro_position_cap": evaluation.get("macro_position_cap"),
                "fear_bias_check": evaluation.get("fear_bias_check"),
                "valuation_band": valuation_band_for(code, valuation_payload),
                "sector": sector_for_industry(sector_ctx, stock.get("industry")),
                "wyckoff_supply_card": evaluation.get("wyckoff_supply_card"),
                "vap_support_reference": evaluation.get("vap_support_reference"),
                "risk_ruler_reference": evaluation.get("risk_ruler_reference"),
            }
        )

    passed = sum(1 for row in rows if row["redline_passed"])
    macro_cycle = (market_ctx or {}).get("macro_cycle") or {}
    return {
        "summary": {
            "total": len(rows),
            "redline_passed": passed,
            "redline_blocked": len(rows) - passed,
            "blocked_by_redline": blocked_counts,
            "setup_type_counts": {
                t: sum(1 for r in rows if r["default_setup_type"] == t)
                for t in sorted({r["default_setup_type"] for r in rows})
            },
            "valuation_band_counts": {
                s: sum(1 for r in rows if r["valuation_band"]["status"] == s)
                for s in sorted({r["valuation_band"]["status"] for r in rows})
            },
            "macro_cycle_status": macro_cycle.get("status", "UNKNOWN"),
            "macro_cap_tightened": bool(macro_cycle.get("cap_tightened")),
            "effective_total_position_max_pct": macro_cycle.get("effective_total_position_max_pct"),
            "note": "批量默认预检仅评估七条红线；默认 20% 试错仓 + 通用/最新 Ch5 买点，未做逐笔三理由审计。",
        },
        "stocks": rows,
    }


# ---------------------------------------------------------------------------
# Post-close holdings audit
# ---------------------------------------------------------------------------


def _after_entry(
    signals: Sequence[Mapping[str, Any]], entry_date: str | None
) -> list[dict[str, Any]]:
    entry = _parse_date(entry_date)
    if not entry:
        return [dict(signal) for signal in signals]
    out: list[dict[str, Any]] = []
    for s in signals:
        d = _parse_date(s.get("trade_date"))
        if d and d >= entry:
            out.append(dict(s))
    return out


def select_mindset_scenarios(verdict: str, trigger_ids: Sequence[str] | None = None) -> list[str]:
    if verdict == "HOLD_HEALTHY":
        return ["ITCHY_HANDS"]
    if verdict == "TRIM_HALF_WARN":
        return ["SOLD_TOO_EARLY"]
    if verdict == "EXIT_TRIGGERED":
        cards = ["TRAPPED"]
        if "S2_HARD_STOP_BREACHED" in (trigger_ids or []):
            cards.append("STOPPED_THEN_REBOUND")
        return cards
    return []


def _resolve_industry_supply_hook(
    industry_supply_payload: Mapping[str, Any] | None,
    industry: str | None,
) -> dict[str, Any]:
    if not industry_supply_payload or not industry:
        return {"status": "MISSING", "supply_exit_warn": None, "human_signed_off": False}
    hooks = industry_supply_payload.get("discipline_hooks_by_industry") or {}
    ind_map = industry_supply_payload.get("industries") or {}
    hook = hooks.get(industry)
    detail = ind_map.get(industry) if isinstance(ind_map, Mapping) else None
    if not isinstance(hook, Mapping):
        return {
            "status": "NOT_COVERED",
            "industry": industry,
            "supply_exit_warn": None,
            "human_signed_off": False,
        }
    card_meta = (detail or {}).get("card") or {}
    signoff_flag = bool(
        hook.get("human_signed_off")
        or (detail or {}).get("human_signed_off")
        or card_meta.get("human_signed_off")
    )
    supply_stage = (
        hook.get("supply_stage")
        or (detail or {}).get("supply_stage")
        or card_meta.get("supply_demand_stage")
        or "UNKNOWN"
    )
    return {
        "status": "LOADED",
        "industry": industry,
        "supply_stage": supply_stage,
        "supply_exit_warn": bool(hook.get("supply_exit_warn")),
        "supply_warn_reasons": list(hook.get("supply_warn_reasons") or []),
        "resonance_state": hook.get("resonance_state"),
        "adapter_mode": hook.get("adapter_mode"),
        "conclude_alone_allowed": bool(hook.get("conclude_alone_allowed", False)),
        "human_signed_off": signoff_flag,
    }


def audit_holdings_post_close(
    ledger: Mapping[str, Any],
    v4_payload: Mapping[str, Any],
    rules: Mapping[str, Any],
    market_ctx: Mapping[str, Any] | None,
    sector_ctx: Mapping[str, Any] | None,
    valuation_payload: Mapping[str, Any] | None = None,
    industry_supply_payload: Mapping[str, Any] | None = None,
    *,
    wyckoff_m25_payload: Mapping[str, Any] | None = None,
    wyckoff_supply: Mapping[str, Any] | None = None,
    wyckoff_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
    relative_strength_payload: Mapping[str, Any] | None = None,
    relative_strength_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    stocks_raw = v4_payload.get("stocks") or {}
    holdings = ledger.get("holdings") or []
    cfg = rules["holdings_audit"]
    policy = _personal_risk_policy(rules)
    single_stock_max_pct = float(policy["single_stock_max_pct"])
    hard_stop_pct = float(policy["new_position_hard_stop_pct"])
    legacy_policy_code = str(policy["legacy_holding_policy"])
    trail_pct = float(cfg["trailing_stop_pct"])
    down_exit_count = int(cfg["five_dim_down_exit_count"])
    top_ids = set(rules["top_pattern_ids"])
    exit_pattern_ids = set(rules.get("exit_pattern_ids") or [])
    mindset_by_id = {m["id"]: m for m in rules["mindset_scenarios"]}
    portfolio_total_pct = round(sum((_f(h.get("position_pct")) or 0.0) for h in holdings), 4)
    macro_cycle = (market_ctx or {}).get("macro_cycle") or {}
    macro_cap = _build_macro_position_cap(
        market_ctx,
        rules,
        portfolio_total_position_pct=portfolio_total_pct,
    )

    results: list[dict[str, Any]] = []
    verdict_counts = {"HOLD_HEALTHY": 0, "TRIM_HALF_WARN": 0, "EXIT_TRIGGERED": 0}

    for holding in holdings:
        code = holding.get("code")
        is_legacy = bool(
            holding.get("legacy_holding")
            or holding.get("exempt_from_retro_stop")
            or str(holding.get("position_origin") or "").upper()
            in {"LEGACY_TRAPPED", "LEGACY_HOLDING"}
        )
        position_pct_value = _f(holding.get("position_pct"))
        single_stock_cap_exceeded = bool(
            position_pct_value is not None and position_pct_value > single_stock_max_pct
        )
        raw = stocks_raw.get(code)
        if raw is None:
            ws_missing = _resolve_wyckoff_for_symbol(
                wyckoff_m25_payload=wyckoff_m25_payload,
                wyckoff_supply=wyckoff_supply,
                wyckoff_by_symbol=wyckoff_by_symbol,
                symbol=code,
            )
            rs_missing = _resolve_relative_strength_for_symbol(
                relative_strength_payload=relative_strength_payload,
                relative_strength_by_symbol=relative_strength_by_symbol,
                symbol=code,
            )
            results.append(
                {
                    "holding_id": holding.get("holding_id"),
                    "code": code,
                    "name": holding.get("name"),
                    "synthetic_demo": True,
                    "demo_flag": "SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT",
                    "verdict": "UNKNOWN",
                    "reason": "STOCK_NOT_IN_V4_SNAPSHOT",
                    "triggers": [],
                    "mindset_cards": [],
                    **_personal_policy_holding_fields(
                        single_stock_max_pct=single_stock_max_pct,
                        single_stock_cap_exceeded=single_stock_cap_exceeded,
                        is_legacy=is_legacy,
                        legacy_policy_code=legacy_policy_code,
                    ),
                    **_attach_wyckoff_outputs(
                        ws=ws_missing,
                        trend_direction="UNKNOWN",
                        main_judge_note="主裁判持仓结论：未知（标的未覆盖）；本卡不改变主裁判结论",
                        relative_strength_summary=rs_missing,
                    ),
                }
            )
            continue

        stock = normalize_stock(raw)
        hfq_close = stock["hfq_close"]
        raw_close = stock["raw_close"]
        ratio = stock["raw_hfq_ratio"]
        locked_stop = _f(holding.get("locked_stop_price_hfq"))
        entry_price_hfq = _f(holding.get("entry_price_hfq"))
        if (
            not is_legacy
            and locked_stop is None
            and entry_price_hfq is not None
            and entry_price_hfq > 0
        ):
            locked_stop = round(entry_price_hfq * (1.0 + hard_stop_pct), 4)
        highest = _f(holding.get("highest_hfq_since_entry")) or hfq_close
        trailing_stop_hfq = (
            round(max(locked_stop, highest * (1.0 - trail_pct)), 4)
            if locked_stop is not None and highest
            else None
        )
        target_hfq = _f(holding.get("first_target_price_hfq"))
        signals = _after_entry(stock["ch5_recent"], holding.get("entry_date"))
        recent_exit = any(
            (s.get("signal_type") == "EXIT") or (s.get("pattern_id") in exit_pattern_ids)
            for s in signals
        )
        recent_top = [s for s in signals if s.get("pattern_id") in top_ids]

        triggers: list[dict[str, Any]] = []

        def trigger(
            tid: str,
            triggered: bool,
            severity: str | None,
            detail: str,
            _triggers: list[dict[str, Any]] = triggers,
            extra: Mapping[str, Any] | None = None,
        ) -> None:
            item = {
                "id": tid,
                "name": next(
                    (t["name"] for t in rules["sell_triggers"] if t["id"] == tid),
                    tid,
                ),
                "triggered": bool(triggered),
                "severity": severity if triggered else None,
                "detail": detail,
            }
            if extra:
                item.update(extra)
            _triggers.append(item)

        # S1: volume break of trendline / MA20
        below_ma20 = stock.get("close_above_ma20") is False
        vol_break = (stock.get("vol_ratio_5_20") or 0) >= _VOLUME_BREAK_THRESHOLD
        s1 = bool(stock.get("has_active_uptrend_break_10d")) or (
            below_ma20 and (vol_break or recent_exit)
        )
        trigger(
            "S1_VOLUME_BREAK_TREND_MA20",
            s1,
            "TRIM" if s1 else None,
            f"active_break={stock.get('has_active_uptrend_break_10d')}, "
            f"close_above_ma20={stock.get('close_above_ma20')}, "
            f"vol_ratio_5_20={stock.get('vol_ratio_5_20')}, recent_exit={recent_exit}; "
            "三步法：先减半 → 2 日站回接回 → 否则清仓",
        )

        # S2: hard stop breach
        s2 = bool(locked_stop is not None and hfq_close is not None and hfq_close <= locked_stop)
        if is_legacy:
            trigger(
                "S2_HARD_STOP_BREACHED",
                False,
                None,
                f"hfq_close={hfq_close}, locked_stop_price_hfq={locked_stop}; "
                "历史遗留旧持仓豁免回溯硬止损，不回溯强割，严禁浮亏摊平",
                extra={
                    "exempt_from_retro_stop": True,
                    "policy_code": legacy_policy_code,
                    "raw_hard_stop_breached": s2,
                },
            )
        else:
            trigger(
                "S2_HARD_STOP_BREACHED",
                s2,
                "EXIT" if s2 else None,
                f"hfq_close={hfq_close}, locked_stop_price_hfq={locked_stop}",
            )

        # S3: top pattern warning
        s3 = bool(recent_top) or bool(stock.get("has_negative_vol_top_15d"))
        trigger(
            "S3_TOP_PATTERN",
            s3,
            "TRIM" if s3 else None,
            f"recent_top_patterns={[s.get('pattern_id') for s in recent_top]}, "
            f"has_negative_vol_top_15d={stock.get('has_negative_vol_top_15d')}",
        )

        # S4: trailing stop / target
        target_reached = bool(
            target_hfq is not None and hfq_close is not None and hfq_close >= target_hfq
        )
        trailing_breached = bool(
            trailing_stop_hfq is not None
            and hfq_close is not None
            and hfq_close <= trailing_stop_hfq
        )
        if is_legacy and trailing_breached and not target_reached:
            trigger(
                "S4_TRAILING_OR_TARGET",
                False,
                None,
                f"target_hfq={target_hfq}, target_reached={target_reached}, "
                f"trailing_stop_hfq={trailing_stop_hfq}, trailing_breached={trailing_breached}; "
                "历史遗留旧持仓豁免回溯移动止损，不回溯强割，严禁浮亏摊平",
                extra={
                    "exempt_from_retro_stop": True,
                    "policy_code": legacy_policy_code,
                    "raw_trailing_breached": True,
                },
            )
        else:
            s4 = target_reached or trailing_breached
            s4_sev = "EXIT" if trailing_breached else ("TRIM" if target_reached else None)
            trigger(
                "S4_TRAILING_OR_TARGET",
                s4,
                s4_sev,
                f"target_hfq={target_hfq}, target_reached={target_reached}, "
                f"trailing_stop_hfq={trailing_stop_hfq}, trailing_breached={trailing_breached}",
            )

        # S5: logic / fundamental break
        bank_flag = stock.get("bank_risk_status") == "BANK_RISK_FLAG" or bool(
            stock.get("bank_risk_flags")
        )
        bank_warn = bool(stock.get("bank_warnings")) or stock.get("bank_risk_status") == "BANK_WARN"
        fund_risk = stock.get("v3_fundamental_status") == "FUND_RISK"
        low_pe_trap = bool(stock.get("low_pe_declining_trap"))
        st_flag = bool(stock.get("st_redline_reject")) or bool(stock.get("small_cap_loss_red_flag"))
        ch4 = stock.get("ch4_flags") or []
        s5_hard = bank_flag or fund_risk or low_pe_trap or st_flag or bool(ch4)
        s5 = s5_hard or bank_warn or (stock.get("earnings_trend_status") == "EARNINGS_TREND_NOT_UP")
        s5_sev = "EXIT" if s5_hard else ("TRIM" if s5 else None)
        trigger(
            "S5_LOGIC_FUNDAMENTAL_BREAK",
            s5,
            s5_sev,
            f"bank_status={stock.get('bank_risk_status')}, bank_flags={stock.get('bank_risk_flags')}, "
            f"bank_warnings={stock.get('bank_warnings')}, fund_status={stock.get('v3_fundamental_status')}, "
            f"low_pe_trap={low_pe_trap}, ch4_flags={ch4}, "
            f"earnings_trend={stock.get('earnings_trend_status')}",
        )

        # S6: five-dim >= 3 down (dim 4 replaced by Wyckoff x hard-supply when loaded)
        ws = _resolve_wyckoff_for_symbol(
            wyckoff_m25_payload=wyckoff_m25_payload,
            wyckoff_supply=wyckoff_supply,
            wyckoff_by_symbol=wyckoff_by_symbol,
            symbol=code,
        )
        rs_summary = _resolve_relative_strength_for_symbol(
            relative_strength_payload=relative_strength_payload,
            relative_strength_by_symbol=relative_strength_by_symbol,
            symbol=code,
        )
        five_dim_obs = _build_five_dim_observation(stock, ws, threshold=down_exit_count)
        legacy_down_count = stock.get("five_dim_down")
        if ws.get("status") == "LOADED":
            down_count = five_dim_obs["down_count"]
        else:
            down_count = legacy_down_count
        s6 = bool(down_count is not None and int(down_count) >= down_exit_count)
        trigger(
            "S6_FIVE_DIM_GE3_DOWN",
            s6,
            "EXIT" if s6 else None,
            f"five_dim_down={down_count}, verdict={stock.get('five_dim_verdict')}, "
            f"threshold={down_exit_count}",
            extra={
                "five_dim_status": five_dim_obs["status"],
                "five_dim_status_cn": five_dim_obs["status_cn"],
                "dimensions": five_dim_obs["dimensions"],
                "up_count": five_dim_obs["up_count"],
                "down_count": five_dim_obs["down_count"],
                "unknown_count": five_dim_obs["unknown_count"],
                "dim4_name": DIM4_NAME,
                "dim4_direction": ws.get("direction"),
                "wyckoff_status": ws.get("status"),
                "trigger_down_count": down_count,
            },
        )

        # S7: sector / market warning
        sector = sector_for_industry(sector_ctx, stock.get("industry"))
        sector_warn = bool(sector.get("top_stagnation")) or bool(sector.get("tail_ebb_warning"))
        market_break = bool((market_ctx or {}).get("market_breakdown_confirmed"))
        s7 = sector_warn or market_break
        s7_sev = "EXIT" if market_break else ("TRIM" if sector_warn else None)
        trigger(
            "S7_SECTOR_OR_MARKET_WARNING",
            s7,
            s7_sev,
            f"sector_status={sector.get('status')}, sector_top_stagnation={sector.get('top_stagnation')}, "
            f"sector_tail_ebb_warning={sector.get('tail_ebb_warning')}, "
            f"market_breakdown_confirmed={market_break}, "
            f"market_lights_status={(market_ctx or {}).get('lights_status')}",
        )

        # Package D hook: industry supply-demand balance & pre-pricing countdown (human-signed-off guard)
        ind_supply = _resolve_industry_supply_hook(industry_supply_payload, stock.get("industry"))
        s5_ind_triggered = bool(
            ind_supply.get("status") == "LOADED"
            and ind_supply.get("supply_exit_warn") is True
            and ind_supply.get("human_signed_off") is True
        )
        if s5_ind_triggered:
            trigger(
                "S5_INDUSTRY_SUPPLY_BALANCE_WARN",
                True,
                "TRIM",
                f"industry={stock.get('industry')}, reasons={ind_supply.get('supply_warn_reasons')}, "
                f"resonance={ind_supply.get('resonance_state')}, adapter={ind_supply.get('adapter_mode')}",
            )

        triggered = [t for t in triggers if t["triggered"]]
        if any(t["severity"] == "EXIT" for t in triggered):
            verdict = "EXIT_TRIGGERED"
        elif any(t["severity"] == "TRIM" for t in triggered):
            verdict = "TRIM_HALF_WARN"
        else:
            verdict = "HOLD_HEALTHY"
        verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1

        auto_ids = select_mindset_scenarios(verdict, [t["id"] for t in triggered])
        scenario_ids: list[str] = []
        if holding.get("mindset_scenario_id") in mindset_by_id:
            scenario_ids.append(holding["mindset_scenario_id"])
        for sid in auto_ids:
            if sid not in scenario_ids:
                scenario_ids.append(sid)
        mindset_cards = [mindset_by_id[sid] for sid in scenario_ids if sid in mindset_by_id]
        vol_ratio_value = _f(stock.get("vol_ratio_5_20"))

        post_close_checklist = [
            {
                "id": "1_above_trendline_ma20",
                "status": "PASS" if stock.get("close_above_ma20") else "FAIL",
                "detail": f"close_above_ma20={stock.get('close_above_ma20')}",
            },
            {
                "id": "2_pullback_volume_shrinking",
                "status": (
                    "PASS" if (vol_ratio_value is not None and vol_ratio_value < 1.0) else "FAIL"
                ),
                "detail": f"vol_ratio_5_20={stock.get('vol_ratio_5_20')}",
            },
            {
                "id": "3_no_top_pattern",
                "status": "FAIL" if s3 else "PASS",
                "detail": f"top_patterns={[s.get('pattern_id') for s in recent_top]}",
            },
            {
                "id": "4_supply_demand_not_balanced",
                "status": (
                    "FAIL"
                    if s5_ind_triggered
                    else (
                        "ADVISORY_PENDING_HUMAN_SIGNOFF"
                        if (
                            ind_supply.get("status") == "LOADED"
                            and ind_supply.get("supply_exit_warn") is True
                            and not ind_supply.get("human_signed_off")
                        )
                        else (
                            "PASS"
                            if (
                                ind_supply.get("status") == "LOADED"
                                and ind_supply.get("supply_exit_warn") is False
                                and ind_supply.get("supply_stage") not in (None, "UNKNOWN")
                            )
                            else "UNKNOWN"
                        )
                    )
                ),
                "detail": (
                    f"industry={stock.get('industry')}, stage={ind_supply.get('supply_stage')}, "
                    f"supply_exit_warn={ind_supply.get('supply_exit_warn')}, "
                    f"human_signed_off={ind_supply.get('human_signed_off')}, "
                    f"reasons={ind_supply.get('supply_warn_reasons')}, "
                    f"adapter={ind_supply.get('adapter_mode')}"
                    if ind_supply.get("status") == "LOADED"
                    else "无产业供需转向平衡的可用数据源，保持 UNKNOWN。"
                ),
            },
            {
                "id": "5_sector_leader_not_fallen",
                "status": (
                    "UNKNOWN"
                    if sector.get("status") != "LOADED"
                    else ("FAIL" if sector.get("tail_ebb_warning") else "PASS")
                ),
                "detail": f"sector_tail_ebb_warning={sector.get('tail_ebb_warning')}",
            },
            {
                "id": "6_trailing_stop_moved_up",
                "status": (
                    "PASS"
                    if (
                        trailing_stop_hfq is not None
                        and locked_stop is not None
                        and trailing_stop_hfq > locked_stop
                    )
                    else "FAIL"
                ),
                "detail": f"locked={locked_stop}, trailing={trailing_stop_hfq}",
            },
        ]

        results.append(
            {
                "holding_id": holding.get("holding_id"),
                "code": code,
                "name": stock.get("name"),
                "industry": stock.get("industry"),
                "synthetic_demo": True,
                "demo_flag": "SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT",
                "demo_purpose": holding.get("demo_purpose"),
                **_personal_policy_holding_fields(
                    single_stock_max_pct=single_stock_max_pct,
                    single_stock_cap_exceeded=single_stock_cap_exceeded,
                    is_legacy=is_legacy,
                    legacy_policy_code=legacy_policy_code,
                ),
                "verdict": verdict,
                "triggers": triggers,
                "triggered_ids": [t["id"] for t in triggered],
                "entry_date": holding.get("entry_date"),
                "entry_price_hfq": holding.get("entry_price_hfq"),
                "locked_stop_price_hfq": locked_stop,
                "locked_stop_price_raw_ref": (
                    round(locked_stop * ratio, 4) if locked_stop and ratio else None
                ),
                "stop_distance_pct": (
                    round(locked_stop / hfq_close - 1.0, 6) if locked_stop and hfq_close else None
                ),
                "suggested_trailing_stop_hfq": trailing_stop_hfq,
                "suggested_trailing_stop_raw_ref": (
                    round(trailing_stop_hfq * ratio, 4) if trailing_stop_hfq and ratio else None
                ),
                "v4_recommended_stop_price_hfq": stock.get("recommended_stop_price_hfq"),
                "v4_stop_price_source": stock.get("stop_price_source"),
                "conversion_method": "SAME_DAY_RAW_OVER_HFQ_RATIO",
                "same_day_ratio_raw_over_hfq": round(ratio, 8) if ratio else None,
                "hfq_close": hfq_close,
                "raw_close": raw_close,
                "ma20_hfq": stock.get("ma20_hfq"),
                "five_dim_verdict": stock.get("five_dim_verdict"),
                "five_dim_down": down_count,
                "mindset_cards": mindset_cards,
                "post_close_checklist": post_close_checklist,
                "industry_supply_hook": ind_supply,
                "opportunity_cost_check": _build_opportunity_cost_check(
                    verdict, [t["id"] for t in triggered], triggers
                ),
                "fear_bias_check": evaluate_fear_bias(
                    holding.get("fear_bias", "UNRATED"),
                    bias_ma20=stock.get("bias_ma20"),
                    slow_clock_zone=macro_cycle.get("slow_clock_zone"),
                    dual_clock_regime=macro_cycle.get("dual_clock_regime"),
                    rule_based_exit=verdict in ("EXIT_TRIGGERED", "TRIM_HALF_WARN"),
                    rules=rules,
                ),
                "macro_position_cap": macro_cap,
                "valuation_band": valuation_band_for(code, valuation_payload),
                "five_dim_observation": five_dim_obs,
                **_attach_wyckoff_outputs(
                    ws=ws,
                    trend_direction=_stock_trend_direction(stock),
                    main_judge_note=(
                        f"主裁判持仓结论：{_HOLDING_VERDICT_CN.get(verdict, verdict)}；"
                        "本卡不改变主裁判结论"
                    ),
                    relative_strength_summary=rs_summary,
                ),
                "note": holding.get("note"),
            }
        )

    return {
        "summary": {
            "total": len(holdings),
            "verdict_counts": verdict_counts,
            "synthetic_demo": True,
            "demo_flag": "SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT",
            "portfolio_total_position_pct": portfolio_total_pct,
            "macro_position_cap": macro_cap,
            "personal_risk_policy": policy,
            "warnings": macro_cap.get("warnings", []),
            "note": "全部为教学演示持仓，不是真实账户；不构成投资建议。",
        },
        "holdings": results,
    }


# ---------------------------------------------------------------------------
# Workbench assembly
# ---------------------------------------------------------------------------


def build_workbench(
    *,
    v4_payload: Mapping[str, Any],
    market_payload: Mapping[str, Any] | None,
    sector_payload: Mapping[str, Any] | None,
    valuation_payload: Mapping[str, Any] | None,
    rules: Mapping[str, Any],
    ledger: Mapping[str, Any],
    input_refs: Mapping[str, Any] | None = None,
    industry_supply_payload: Mapping[str, Any] | None = None,
    macro_cycle_payload: Mapping[str, Any] | None = None,
    wyckoff_m25_payload: Mapping[str, Any] | None = None,
    wyckoff_supply: Mapping[str, Any] | None = None,
    wyckoff_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
    relative_strength_payload: Mapping[str, Any] | None = None,
    relative_strength_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    market_ctx = build_market_context(
        market_payload,
        macro_payload=macro_cycle_payload,
        as_of_date=v4_payload.get("as_of_date"),
        rules=rules,
    )
    sector_ctx = build_sector_context(sector_payload)
    valuation_ctx = build_valuation_context(valuation_payload)

    pre_trade = batch_preline_34(
        v4_payload,
        rules,
        market_ctx,
        sector_ctx,
        valuation_payload,
        wyckoff_m25_payload=wyckoff_m25_payload,
        wyckoff_supply=wyckoff_supply,
        wyckoff_by_symbol=wyckoff_by_symbol,
        relative_strength_payload=relative_strength_payload,
        relative_strength_by_symbol=relative_strength_by_symbol,
    )
    holdings = audit_holdings_post_close(
        ledger,
        v4_payload,
        rules,
        market_ctx,
        sector_ctx,
        valuation_payload,
        industry_supply_payload=industry_supply_payload,
        wyckoff_m25_payload=wyckoff_m25_payload,
        wyckoff_supply=wyckoff_supply,
        wyckoff_by_symbol=wyckoff_by_symbol,
        relative_strength_payload=relative_strength_payload,
        relative_strength_by_symbol=relative_strength_by_symbol,
    )

    return {
        "schema": "idea009.discipline-gate-workbench@0.1",
        **GOVERNANCE,
        "as_of_date": v4_payload.get("as_of_date"),
        "cutoff": "2026-12-15T00:00:00+08:00",
        "governance": dict(GOVERNANCE),
        "input_refs": dict(input_refs or {}),
        "wyckoff_context": {
            "status": (
                "LOADED"
                if (wyckoff_m25_payload or wyckoff_supply or wyckoff_by_symbol)
                else "MISSING"
            ),
            "dim4_name": DIM4_NAME,
            "boundary_note_cn": WYCKOFF_CARD_BOUNDARY_CN,
            "read_only_reference": True,
            "note": "IDEA-008 M2.5 仅填空五维第 4 维并挂载只读并列参考尺子，不覆盖主裁判七条红线与止损纪律。",
        },
        "market_context": market_ctx,
        "macro_cycle_context": market_ctx.get("macro_cycle"),
        "fear_bias_reference": {
            "labels": {
                **_DEFAULT_FEAR_LABELS,
                **((rules.get("fear_bias_reminders") or {}).get("labels") or {}),
            },
            "reminders": {
                **_DEFAULT_FEAR_REMINDERS,
                **((rules.get("fear_bias_reminders") or {}).get("reminders") or {}),
            },
            "high_bias_threshold": (rules.get("fear_bias_reminders") or {}).get(
                "high_bias_threshold", 0.15
            ),
        },
        "opportunity_cost_question": "如果我现在空仓，按今日价格与基本面逻辑，还愿意买入它吗？",
        "sector_context": sector_ctx,
        "industry_supply_context": (
            {
                "status": "LOADED",
                "as_of_date": industry_supply_payload.get("as_of_date"),
                "hooks": industry_supply_payload.get("discipline_hooks_by_industry") or {},
            }
            if industry_supply_payload
            else {"status": "MISSING", "hooks": {}}
        ),
        "valuation_context": valuation_ctx,
        "pre_trade_precheck": pre_trade,
        "holdings_audit": holdings,
        "mindset": {
            "scenarios": rules["mindset_scenarios"],
            "weekend_review_10min": rules["weekend_review_10min"],
            "weekend_total_minutes": sum(
                int(step.get("minutes", 0)) for step in rules["weekend_review_10min"]
            ),
        },
        "notes": [
            "所有输出为研究候选，status=PROPOSED、authority=False、investment_value=UNKNOWN、live_execution_blocked=True。",
            "样例持仓为 SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT，不是真实账户。",
            "延展期大盘三灯冻结在 2026-09-29 且无成交额，相关项保持 UNKNOWN。",
            "非 IDEA-005 试点股的估值带诚实标 VALUATION_BAND_NOT_IN_PILOT。",
            "HFQ 止损价换算使用同日 raw_close/hfq_close 比率，保留 conversion_method。",
            "慢时钟严格按 date <= as_of_date 读取；过热/周期顶部警戒仅收紧建议总仓位上限至 60% 并预警，不自动改单、不削弱原有七条红线与技术止损。",
            "机会成本自检与恐惧踏空/恐惧套牢自评仅作复盘提醒，不改变规则化止损。",
        ],
    }


# ---------------------------------------------------------------------------
# Markdown report
# ---------------------------------------------------------------------------


def render_markdown(payload: Mapping[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# IDEA-009 Milestone 3（包 C）｜交易计划、七条红线与盘后持仓巡检")
    lines.append("")
    lines.append(
        f"- 状态：**{payload['status']}**；`authority={payload['authority']}`；"
        f"`investment_value={payload['investment_value']}`；"
        f"`param_status={payload['param_status']}`；`live_execution_blocked={payload['live_execution_blocked']}`"
    )
    lines.append(f"- as_of_date：`{payload.get('as_of_date')}`；cutoff：`{payload.get('cutoff')}`")
    lines.append(
        "- 样例持仓标识：`SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT`（教学演示，不是真实账户）"
    )
    lines.append("")

    market = payload["market_context"]
    lines.append("## 1. 上游市场与板块状态（诚实口径）")
    lines.append("")
    lines.append(
        f"- 大盘：status=`{market.get('status')}`，延展期 `{market.get('extension_date')}`，"
        f"lights_status=`{market.get('lights_status')}`；延展期三灯 `{market.get('extension_three_lights')}`"
    )
    lines.append(
        f"- 冻结快照：`{market.get('stale_latest_full_date')}` 三灯 `{market.get('stale_three_lights')}`"
    )
    lines.append(f"- 说明：{market.get('honesty_note')}")
    lines.append("")
    macro = market.get("macro_cycle") or payload.get("macro_cycle_context") or {}
    lines.append("### 慢时钟仓位护栏（IDEA-007 严格 PIT）")
    lines.append("")
    lines.append(
        f"- 读取状态：`{macro.get('status', 'UNKNOWN')}`；截断日 `{macro.get('as_of_date')}`；"
        f"命中记录日 `{macro.get('selected_record_date')}`；越界排除记录数 `{macro.get('lookahead_excluded_count')}`"
    )
    lines.append(
        f"- 慢时钟气候带：{macro.get('slow_clock_zone_cn', '未知')}（`{macro.get('slow_clock_zone', 'UNKNOWN')}`）；"
        f"双时钟合成：{macro.get('dual_clock_regime_cn', '未知')}（`{macro.get('dual_clock_regime', 'UNKNOWN')}`）"
    )
    lines.append(
        f"- 观测值：PE(TTM) {macro.get('pe_ttm')}，PB {macro.get('pb')}，"
        f"10年国债 {macro.get('cn_10y')}，ERP {macro.get('erp_earnings')}，"
        f"两融占比 {macro.get('rzyezb_pct')}，ERP 钝化 {macro.get('erp_blunting_flag')}"
    )
    lines.append(
        f"- 当前有效总仓位上限：**{int(round(float(macro.get('effective_total_position_max_pct', 0.90)) * 100))}%**；"
        f"收紧：`{macro.get('cap_tightened')}`；原因：{macro.get('cap_reason_cn')}"
    )
    lines.append(f"- 提示：{macro.get('advisory_message')}")
    if macro.get("left_value_wait_right_alert"):
        lines.append(f"- 左侧低估提醒：{macro.get('left_value_wait_right_note')}")
    if macro.get("bottom_resonance_alert"):
        lines.append(f"- 底部共振提醒：{macro.get('bottom_resonance_note')}")
    lines.append("")

    pre = payload["pre_trade_precheck"]
    s = pre["summary"]
    lines.append("## 2. 34 股买前红线预检")
    lines.append("")
    lines.append(
        f"- 总计 {s['total']} 股：红线通过 **{s['redline_passed']}**，"
        f"拦截 **{s['redline_blocked']}**；按红线：`{s['blocked_by_redline']}`"
    )
    lines.append(f"- 默认买点分布：`{s['setup_type_counts']}`")
    lines.append(f"- 估值带分布：`{s['valuation_band_counts']}`")
    lines.append("")
    lines.append(
        "| 代码 | 名称 | 行业 | 六项 | 五维 | bias_ma20 | 默认买点 | 止损HFQ | 止损RAW参考 | 红线结果 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for row in pre["stocks"]:
        sp = row["stop_plan"]
        res = "通过" if row["redline_passed"] else "拦截:" + ",".join(row["blocked_redlines"])
        lines.append(
            f"| {row['code']} | {row['name']} | {row['industry']} | {row['checklist_tier']} | "
            f"{row['five_dim_verdict']} | {row['bias_ma20']} | {row['default_setup_type']} | "
            f"{sp.get('stop_price_hfq')} | {sp.get('stop_price_raw_ref')} | {res} |"
        )
    lines.append("")

    holdings = payload["holdings_audit"]
    hs = holdings["summary"]
    lines.append("## 3. 盘后持仓巡检与卖出触发")
    lines.append("")
    lines.append(f"- 结论分布：`{hs['verdict_counts']}`；演示标识：`{hs['demo_flag']}`")
    lines.append("")
    for h in holdings["holdings"]:
        lines.append(f"### {h['code']} {h['name']} → **{h['verdict']}**")
        lines.append("")
        lines.append(f"- 用途：{h.get('demo_purpose')}")
        lines.append(
            f"- 锁定止损 HFQ {h.get('locked_stop_price_hfq')} / RAW 参考 {h.get('locked_stop_price_raw_ref')} "
            f"（{h.get('conversion_method')}，同日比率 {h.get('same_day_ratio_raw_over_hfq')}）"
        )
        lines.append(
            f"- 建议移动止损 HFQ {h.get('suggested_trailing_stop_hfq')} / RAW 参考 {h.get('suggested_trailing_stop_raw_ref')}"
        )
        triggered = [t for t in h["triggers"] if t["triggered"]]
        lines.append(
            "- 触发项："
            + (
                "无"
                if not triggered
                else "；".join(f"{t['id']}({t['severity']})" for t in triggered)
            )
        )
        cards = h.get("mindset_cards") or []
        lines.append("- 心态处方卡：" + ("、".join(c["name"] for c in cards) if cards else "无"))
        occ = h.get("opportunity_cost_check") or {}
        if occ:
            lines.append(
                f"- 机会成本自检：{occ.get('question')}；"
                f"规则化卖出={occ.get('rule_based_exit')}；提示：{occ.get('guidance')}"
            )
        fear = h.get("fear_bias_check") or {}
        if fear:
            lines.append(
                f"- 情绪自评：{fear.get('label')}；提醒：" + "；".join(fear.get("reminders") or [])
            )
        lines.append("")

    lines.append("## 4. 心态情景处方与周末 10 分钟复盘")
    lines.append("")
    for card in payload["mindset"]["scenarios"]:
        lines.append(f"### {card['name']}")
        lines.append(f"- 常见错误：{'；'.join(card['common_mistakes'])}")
        lines.append(f"- 处方：{'；'.join(card['prescription'])}")
        lines.append("")
    lines.append("### 周末 10 分钟复盘清单")
    lines.append("")
    for step in payload["mindset"]["weekend_review_10min"]:
        lines.append(f"{step['step']}. {step['name']}（{step['minutes']} 分钟）：{step['prompt']}")
    lines.append("")
    lines.append(f"合计：{payload['mindset']['weekend_total_minutes']} 分钟。")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTML workbench
# ---------------------------------------------------------------------------

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>IDEA-009 纪律闸门与持仓巡检工作台</title>
<style>
:root{--bg:#f7f8fa;--card:#fff;--ink:#1f2937;--muted:#6b7280;--line:#e5e7eb;
--green:#16a34a;--amber:#d97706;--red:#dc2626;--blue:#2563eb;--gray:#9ca3af;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Segoe UI","Microsoft YaHei",system-ui,-apple-system,sans-serif;font-size:14px;line-height:1.55}
header{padding:20px 24px 8px}
h1{font-size:20px;margin:0 0 6px}
.sub{color:var(--muted);font-size:13px}
.banner{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
.chip{background:#eef2ff;color:#3730a3;border:1px solid #c7d2fe;border-radius:999px;padding:3px 10px;font-size:12px}
.chip.warn{background:#fff7ed;color:#9a3412;border-color:#fed7aa}
.chip.red{background:#fee2e2;color:#991b1b;border-color:#fecaca}
.tabs{display:flex;flex-wrap:wrap;gap:8px;padding:0 24px}
.tab{border:1px solid var(--line);background:var(--card);border-radius:8px;padding:8px 14px;cursor:pointer;font-size:13px;color:var(--ink)}
.tab.active{border-color:var(--blue);background:#eff6ff;color:#1d4ed8;font-weight:600}
main{padding:16px 24px 40px}
.panel{display:none}
.panel.active{display:block}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:12px 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.stat .k{color:var(--muted);font-size:12px}
.stat .v{font-size:18px;font-weight:600;margin-top:2px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:14px 0}
.card h2{font-size:15px;margin:0 0 10px}
.pill{display:inline-block;border-radius:999px;padding:1px 8px;font-size:12px;font-weight:600}
.p-green{background:#dcfce7;color:#166534}
.p-amber{background:#fef3c7;color:#92400e}
.p-red{background:#fee2e2;color:#991b1b}
.p-gray{background:#f3f4f6;color:#4b5563}
.p-blue{background:#dbeafe;color:#1e40af}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{text-align:left;border-bottom:1px solid var(--line);padding:5px 7px;vertical-align:top}
th{color:var(--muted);font-weight:600;background:#fafafa;position:sticky;top:0}
.mono{font-family:Consolas,"Courier New",monospace;font-size:12px}
.filters{display:flex;gap:8px;margin:0 0 10px;flex-wrap:wrap}
.filters button{border:1px solid var(--line);background:#fff;border-radius:6px;padding:4px 10px;font-size:12px;cursor:pointer;color:var(--ink)}
.filters button.on{border-color:var(--blue);background:#eff6ff;color:#1d4ed8;font-weight:600}
.holdgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px}
.hold{border:1px solid var(--line);border-radius:12px;padding:12px 14px;background:#fff}
.hold h3{margin:0 0 6px;font-size:15px}
.hold .row{margin:4px 0;font-size:12.5px}
.trig{list-style:none;margin:6px 0;padding:0}
.trig li{padding:3px 0;border-bottom:1px dashed var(--line);font-size:12.5px}
.scengrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}
.scen{border:1px solid var(--line);border-radius:10px;padding:10px 12px;cursor:pointer;background:#fff}
.scen.active{border-color:var(--blue);box-shadow:0 0 0 2px #bfdbfe}
.scen h3{margin:0 0 4px;font-size:14px}
.detail{background:#fafafa;border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-top:12px}
.legend{display:flex;flex-wrap:wrap;gap:12px;color:var(--muted);font-size:12px;margin-top:8px}
.macrobar{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;margin:10px 0}
.macroitem{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:9px 12px}
.macroitem .k{color:var(--muted);font-size:12px}
.macroitem .v{font-size:15px;font-weight:600;margin-top:2px}
.warnbox{background:#fff7ed;border:1px solid #fed7aa;color:#9a3412;border-radius:10px;padding:8px 12px;margin-top:8px;font-size:12.5px}
.infobox{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:8px 12px;margin-top:8px;font-size:12.5px}
.fearbox{background:#eff6ff;border:1px solid #bfdbfe;color:#1e3a8a;border-radius:10px;padding:8px 12px;margin-top:8px;font-size:12.5px}
footer{padding:0 24px 30px;color:var(--muted);font-size:12px}
</style>
</head>
<body>
<header>
<h1>IDEA-009 纪律闸门与盘后持仓巡检工作台</h1>
<div class="sub">《趋势天哥投资战略》Ch 7 / Ch 8 / Ch 10 · Milestone 3（包 C）+ 慢时钟联动 · 离线静态看板</div>
<div class="banner" id="banner"></div>
<div id="macroTop"></div>
</header>
<nav class="tabs" id="tabs">
<button class="tab active" data-tab="pre">34 股买前红线预检</button>
<button class="tab" data-tab="hold">盘后持仓巡检与卖出触发</button>
<button class="tab" data-tab="mind">心态处方与周末复盘</button>
</nav>
<main>
<section class="panel active" id="panel-pre"></section>
<section class="panel" id="panel-hold"></section>
<section class="panel" id="panel-mind"></section>
</main>
<footer id="footer"></footer>
<script>
const DATA = __DATA__;
let preFilter = "ALL";
let activeScen = 0;
function esc(s){return String(s===undefined||s===null?"":s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");}
function pill(status){
  const map={PASS:"p-green",APPROVED:"p-green",REDLINE_PASS:"p-green",HOLD_HEALTHY:"p-green",
  TRIM_HALF_WARN:"p-amber",NEEDS_REVISION:"p-amber",UNKNOWN:"p-gray",
  REDLINE_BLOCKED:"p-red",EXIT_TRIGGERED:"p-red",PLAN_BLOCKED_BY_REDLINE:"p-red",FAIL:"p-red",
  PLAN_APPROVED_FOR_HUMAN_SIGN:"p-green",PLAN_NEEDS_REVISION:"p-amber",IN_PILOT:"p-blue",
  VALUATION_BAND_NOT_IN_PILOT:"p-gray"};
  return '<span class="pill '+(map[status]||"p-gray")+'">'+esc(status)+'</span>';
}
function renderBanner(){
  const g=DATA.governance;
  const items=["status="+g.status,"authority="+g.authority,"investment_value="+g.investment_value,
    "param_status="+g.param_status,"live_execution_blocked="+g.live_execution_blocked,
    "DEMO=SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT"];
  document.getElementById("banner").innerHTML=items.map(function(x){
    return '<span class="chip warn">'+esc(x)+'</span>';}).join("");
}
function fastBiasCn(v){
  if(v==="BEAR_BIAS") return "偏空";
  if(v==="BULL_BIAS") return "偏多";
  if(v==="NEUTRAL"||v==="BALANCED") return "中性";
  return "未知";
}
function renderMacroTop(){
  const m=(DATA.market_context&&DATA.market_context.macro_cycle)||DATA.macro_cycle_context||{};
  const statusOk = m.status==="OK";
  const capPct = Math.round((m.effective_total_position_max_pct!==undefined?m.effective_total_position_max_pct:0.9)*100);
  const capTxt = capPct+"%"+(m.cap_tightened?"（已收紧）":"（默认）");
  const erpBlunt = (m.erp_blunting_flag===true)?"是":((m.erp_blunting_flag===false)?"否":"未知");
  const items=[
    ["慢时钟气候带", statusOk?m.slow_clock_zone_cn:"未知"],
    ["双时钟合成", statusOk?m.dual_clock_regime_cn:"未知"],
    ["当前有效总仓位上限", capTxt],
    ["快时钟趋势", statusOk?fastBiasCn(m.fast_trend_bias):"未知"],
    ["截断日 / 命中记录日", esc(m.as_of_date||"未知")+" / "+esc(m.selected_record_date||"未命中")],
    ["PE(TTM) / PB", (m.pe_ttm===null||m.pe_ttm===undefined?"未知":m.pe_ttm)+" / "+(m.pb===null||m.pb===undefined?"未知":m.pb)],
    ["10年国债 / ERP", (m.cn_10y===null||m.cn_10y===undefined?"未知":m.cn_10y)+" / "+(m.erp_earnings===null||m.erp_earnings===undefined?"未知":(Number(m.erp_earnings).toFixed(2))+"%")],
    ["ERP 钝化", erpBlunt]
  ];
  let html='<div class="card" style="margin:8px 0 4px"><h2>大盘环境 · 慢时钟仓位护栏（严格按截断日读取）</h2>'+
    '<div class="macrobar">'+items.map(function(it){
      return '<div class="macroitem"><div class="k">'+esc(it[0])+'</div><div class="v">'+esc(it[1])+'</div></div>';
    }).join("")+'</div>'+
    '<div class="sub">'+esc(m.cap_reason_cn||"慢时钟状态未知，维持默认总仓位上限")+'。'+esc(m.advisory_message||"")+'</div>';
  if(m.cap_tightened){
    html+='<div class="warnbox"><b>宏观仓位预警：</b>慢时钟/双时钟处于过热或周期顶部风险警戒，建议总仓位上限由 90% 收紧至 60%；不自动改单，不削弱原有七条红线与技术止损。</div>';
  }
  if(m.left_value_wait_right_alert){
    html+='<div class="infobox"><b>左侧低估提醒：</b>'+esc(m.left_value_wait_right_note||"")+'</div>';
  }
  if(m.bottom_resonance_alert){
    html+='<div class="infobox"><b>底部共振提醒：</b>'+esc(m.bottom_resonance_note||"")+'</div>';
  }
  if(!statusOk){
    html+='<div class="infobox">慢时钟状态未知（'+esc(m.reason||"未提供或截断日前无记录")+'），维持默认总仓位上限 90%。</div>';
  }
  html+='</div>';
  document.getElementById("macroTop").innerHTML=html;
}
function renderPre(){
  const pre=DATA.pre_trade_precheck;
  const s=pre.summary;
  const macro=(DATA.market_context&&DATA.market_context.macro_cycle)||DATA.macro_cycle_context||{};
  const capPct=Math.round((macro.effective_total_position_max_pct!==undefined?macro.effective_total_position_max_pct:0.9)*100);
  const stats=[
    ["股票总数",s.total],["红线通过",s.redline_passed],["红线拦截",s.redline_blocked],
    ["当前有效总仓位上限",capPct+"%"+(macro.cap_tightened?"（收紧）":"（默认）")],
    ["估值带覆盖",(s.valuation_band_counts["IN_PILOT"]||0)+" / 34"]
  ];
  let html='<div class="grid">'+stats.map(function(it){
    return '<div class="stat"><div class="k">'+esc(it[0])+'</div><div class="v">'+esc(it[1])+'</div></div>';
  }).join("")+'</div>';
  const fearRef=DATA.fear_bias_reference||{};
  const fearItems=Object.keys(fearRef.reminders||{}).map(function(k){
    return '<li>'+esc(fearRef.reminders[k])+'</li>';
  }).join("");
  html+='<div class="card"><h2>买前复盘自问 · 机会成本与情绪自评</h2>'+
    '<div class="infobox"><b>机会成本自问：</b>'+esc(DATA.opportunity_cost_question||"如果我现在空仓，按今日价格与基本面逻辑，还愿意买入它吗？")+
    '<br><span class="sub">历史成本只影响情绪，机会成本才影响决策；下单前区分“情绪化割肉”与“规则化止损”。</span></div>'+
    '<div class="fearbox"><b>踏空 / 套牢情绪自评提醒（买前计划可填 fear_bias：恐惧踏空 / 恐惧套牢 / 平稳 / 未自评）</b><ul>'+fearItems+'</ul></div>'+
    (macro.cap_tightened?'<div class="warnbox"><b>宏观仓位预警：</b>慢时钟/双时钟处于过热或周期顶部风险警戒，建议总仓位上限收紧至 '+capPct+'%；保留原 90% 硬红线与技术止损不变。</div>':'')+
    '</div>';
  html+='<div class="card"><h2>34 股买前红线预检全景表</h2>'+
    '<div class="sub">默认 20% 试错仓 + 通用/最新 Ch 5 买点；仅评估七条红线，不代替逐笔三理由审计。'+
    '大盘延展期三灯冻结于 '+esc(DATA.market_context.stale_latest_full_date)+'，成交额状态 UNKNOWN。</div>'+
    '<div class="filters" id="preFilters"></div>'+
    '<div style="max-height:520px;overflow:auto"><table><thead><tr>'+
    '<th>代码</th><th>名称</th><th>行业</th><th>六项</th><th>五维</th><th>bias_ma20</th>'+
    '<th>默认买点</th><th>止损HFQ</th><th>止损RAW参考</th><th>红线结果</th><th>估值带</th></tr></thead>'+
    '<tbody id="preBody"></tbody></table></div></div>';
  document.getElementById("panel-pre").innerHTML=html;
  const filters=[["ALL","全部"],["PASS","仅通过"],["BLOCKED","仅拦截"]];
  document.getElementById("preFilters").innerHTML=filters.map(function(f){
    return '<button data-f="'+f[0]+'" class="'+(preFilter===f[0]?"on":"")+'">'+f[1]+'</button>';
  }).join("");
  Array.prototype.forEach.call(document.querySelectorAll("#preFilters button"),function(b){
    b.addEventListener("click",function(){preFilter=b.dataset.f;renderPre();});
  });
  const rows=pre.stocks.filter(function(r){
    if(preFilter==="PASS") return r.redline_passed;
    if(preFilter==="BLOCKED") return !r.redline_passed;
    return true;
  });
  document.getElementById("preBody").innerHTML=rows.map(function(r){
    const sp=r.stop_plan||{};
    const result=r.redline_passed?pill("REDLINE_PASS"):pill("REDLINE_BLOCKED")+" "+esc(r.blocked_redlines.join(", "));
    return '<tr><td class="mono">'+esc(r.code)+'</td><td>'+esc(r.name)+'</td><td>'+esc(r.industry)+'</td>'+
      '<td>'+esc(r.checklist_tier)+'</td><td>'+esc(r.five_dim_verdict)+' ('+r.five_dim_up+'/'+r.five_dim_down+')</td>'+
      '<td class="mono">'+(r.bias_ma20===null?"UNKNOWN":(r.bias_ma20*100).toFixed(2)+"%")+'</td>'+
      '<td>'+esc(r.default_setup_type)+'</td>'+
      '<td class="mono">'+esc(sp.stop_price_hfq)+'</td><td class="mono">'+esc(sp.stop_price_raw_ref)+'</td>'+
      '<td>'+result+'</td><td>'+pill(r.valuation_band.status)+'</td></tr>';
  }).join("");
}
function renderHold(){
  const h=DATA.holdings_audit;
  const s=h.summary;
  const mcap=s.macro_position_cap||{};
  let html='<div class="card"><h2>盘后持仓巡检（'+esc(s.demo_flag)+'）</h2>'+
    '<div class="sub">结论分布：HOLD_HEALTHY '+s.verdict_counts.HOLD_HEALTHY+' · '+
    'TRIM_HALF_WARN '+s.verdict_counts.TRIM_HALF_WARN+' · '+
    'EXIT_TRIGGERED '+s.verdict_counts.EXIT_TRIGGERED+'。全部为教学演示持仓，不是真实账户。</div>'+
    '<div class="sub">组合当前总仓位：'+(s.portfolio_total_position_pct!==undefined?Math.round(s.portfolio_total_position_pct*100):"?")+'%；'+
    '慢时钟建议总仓位上限：'+Math.round((mcap.effective_total_position_max_pct!==undefined?mcap.effective_total_position_max_pct:0.9)*100)+'%'+
    (mcap.cap_tightened?'（已收紧）':'（默认）')+'。</div>'+
    ((mcap.warnings&&mcap.warnings.length)?('<div class="warnbox"><b>宏观仓位预警：</b>'+esc(mcap.warnings[0].message)+'</div>'):'')+
    '<div class="holdgrid">';
  html+=h.holdings.map(function(x){
    const trig=x.triggers.map(function(t){
      const mark=t.triggered?('<b>'+pill(t.severity==="EXIT"?"EXIT_TRIGGERED":(t.severity==="TRIM"?"TRIM_HALF_WARN":"UNKNOWN"))+'</b>'):'<span class="sub">未触发</span>';
      return '<li>'+mark+' '+esc(t.name)+' <span class="sub">'+esc(t.detail)+'</span></li>';
    }).join("");
    const cards=(x.mindset_cards||[]).map(function(c){
      return '<div class="row"><b>心态处方：'+esc(c.name)+'</b><br><span class="sub">'+esc(c.prescription.join("；"))+'</span></div>';
    }).join("");
    const occ=x.opportunity_cost_check||{};
    const occHtml=occ.question?('<div class="infobox"><b>机会成本自检：</b>'+esc(occ.question)+
      '<br><span class="sub">'+esc(occ.sell_vs_stop_distinction||"")+'</span><br>'+esc(occ.guidance||"")+'</div>'):'';
    const fear=x.fear_bias_check||{};
    const fearHtml=fear.label?('<div class="fearbox"><b>情绪自评：'+esc(fear.label)+'</b><br>'+esc((fear.reminders||[]).join("；"))+'</div>'):'';
    return '<div class="hold"><h3>'+esc(x.code)+' '+esc(x.name)+' '+pill(x.verdict)+'</h3>'+
      '<div class="row sub">'+esc(x.demo_purpose)+'</div>'+
      '<div class="row">锁定止损 HFQ <b class="mono">'+esc(x.locked_stop_price_hfq)+'</b> / RAW 参考 <b class="mono">'+esc(x.locked_stop_price_raw_ref)+'</b>（'+esc(x.conversion_method)+'）</div>'+
      '<div class="row">建议移动止损 HFQ <b class="mono">'+esc(x.suggested_trailing_stop_hfq)+'</b> / RAW 参考 <b class="mono">'+esc(x.suggested_trailing_stop_raw_ref)+'</b></div>'+
      '<ul class="trig">'+trig+'</ul>'+occHtml+fearHtml+cards+'</div>';
  }).join("");
  html+='</div></div>';
  document.getElementById("panel-hold").innerHTML=html;
}
function renderMind(){
  const m=DATA.mindset;
  let html='<div class="card"><h2>心态情景处方库（点击切换）</h2><div class="scengrid" id="scenGrid"></div>'+
    '<div class="detail" id="scenDetail"></div></div>';
  html+='<div class="card"><h2>周末 10 分钟复盘清单（合计 '+m.weekend_total_minutes+' 分钟）</h2>'+
    '<table><thead><tr><th>步骤</th><th>主题</th><th>分钟</th><th>提示问题</th></tr></thead><tbody>'+
    m.weekend_review_10min.map(function(s){
      return '<tr><td>'+s.step+'</td><td>'+esc(s.name)+'</td><td>'+s.minutes+'</td><td>'+esc(s.prompt)+'</td></tr>';
    }).join("")+'</tbody></table></div>';
  document.getElementById("panel-mind").innerHTML=html;
  renderScen();
}
function renderScen(){
  const m=DATA.mindset;
  document.getElementById("scenGrid").innerHTML=m.scenarios.map(function(c,i){
    return '<div class="scen'+(i===activeScen?" active":"")+'" data-i="'+i+'"><h3>'+esc(c.name)+'</h3>'+
      '<div class="sub">常见错误：'+esc(c.common_mistakes[0])+'</div></div>';
  }).join("");
  Array.prototype.forEach.call(document.querySelectorAll("#scenGrid .scen"),function(el){
    el.addEventListener("click",function(){activeScen=Number(el.dataset.i);renderScen();});
  });
  const c=m.scenarios[activeScen];
  document.getElementById("scenDetail").innerHTML='<h3 style="margin:0 0 6px">'+esc(c.name)+'</h3>'+
    '<div><b>常见错误</b>：'+esc(c.common_mistakes.join("；"))+'</div>'+
    '<div style="margin-top:6px"><b>处方动作</b>：</div><ol>'+
    c.prescription.map(function(p){return '<li>'+esc(p)+'</li>';}).join("")+'</ol>';
}
function bindTabs(){
  Array.prototype.forEach.call(document.querySelectorAll(".tab"),function(btn){
    btn.addEventListener("click",function(){
      Array.prototype.forEach.call(document.querySelectorAll(".tab"),function(b){b.classList.remove("active");});
      Array.prototype.forEach.call(document.querySelectorAll(".panel"),function(p){p.classList.remove("active");});
      btn.classList.add("active");
      document.getElementById("panel-"+btn.dataset.tab).classList.add("active");
    });
  });
}
function renderFooter(){
  document.getElementById("footer").innerHTML=
    "status=PROPOSED · authority=false · investment_value=UNKNOWN · param_status=V1_CANDIDATE_UNCALIBRATED · "+
    "live_execution_blocked=true · 样例持仓 SYNTHETIC_DEMO_HOLDINGS_NOT_REAL_ACCOUNT · 研究候选，不构成投资建议";
}
renderBanner(); renderMacroTop(); renderPre(); renderHold(); renderMind(); bindTabs(); renderFooter();
</script>
</body>
</html>
"""


def render_html(payload: Mapping[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False)
    data = data.replace("</", "<\\/")
    return _HTML_TEMPLATE.replace("__DATA__", data)
