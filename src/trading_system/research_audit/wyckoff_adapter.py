# ruff: noqa: E501
"""Read-only adapter from IDEA-008 M2.5 Wyckoff x hard-supply to the discipline gate.

The adapter fills the previously hard-coded fourth dimension of the five-dimension
observation (``S6_FIVE_DIM_GE3_DOWN``) and builds three physically isolated,
read-only outputs:

* ``build_wyckoff_supply_card``: independent supply/demand verification card;
* ``build_vap_support_reference``: 60-day causal VAP support/resistance ruler;
* ``build_risk_ruler_reference``: 3:1 reward/risk + 1% risk-budget sizing ruler.

Hard boundaries
---------------
* Pure Python stdlib plus the deterministic ``supply_demand`` labels; no network,
  no database, no wall clock.
* Missing or uncovered input degrades to ``direction=UNKNOWN``; nothing is
  fabricated.
* The card and rulers never alter the seven pre-trade redlines, S1-S5 sell
  triggers, default suggested stop priority or the main verdict.
* ``status=PROPOSED``, ``authority=False``, ``investment_value=UNKNOWN``,
  ``live_execution_blocked=True`` and ``broker_connected=False`` on every output.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, cast

from trading_system.supply_demand.governance import OUTPUT_META_V1
from trading_system.supply_demand.wyckoff_m25 import (
    VPA_LOW_VOL_HIGH_BODY_DOWN_CN,
    VPA_QUADRANT_CN,
    recompute_risk_sizing,
)

__all__ = [
    "DIM4_NAME",
    "GOVERNANCE",
    "RELATIVE_STRENGTH_UNKNOWN_LINE_CN",
    "VAP_DISCLAIMER",
    "WYCKOFF_CARD_BOUNDARY_CN",
    "build_risk_ruler_reference",
    "build_vap_support_reference",
    "build_wyckoff_supply_card",
    "normalize_relative_strength_summary",
    "resolve_relative_strength_summary",
    "resolve_wyckoff_supply",
]

GOVERNANCE: dict[str, Any] = dict(OUTPUT_META_V1)

DIM4_NAME = "供需与筹码证据(威科夫×硬供需)"
VAP_DISCLAIMER = "VAP 仅代表成交密集记忆区，非主动买/卖净流入。"
RELATIVE_STRENGTH_UNKNOWN_LINE_CN = "相对强弱：未知（待同步或非覆盖标的）"
WYCKOFF_CARD_BOUNDARY_CN = (
    "独立二级市场供需验真证据卡（来自 IDEA-008 M2.5），只作二级市场供需验真对照，"
    "不覆盖主裁判七条红线与止损纪律。"
)

_WYCKOFF_STATE_CN = {
    "DEMAND_DOMINANT": "需求占优",
    "ABSORPTION_WATCH": "吸收观察",
    "EQUILIBRIUM": "供需均衡",
    "SUPPLY_PRESSURE": "供给压力",
    "DISTRIBUTION_WATCH": "派发观察",
}
_WYCKOFF_STATE_LEAN = {
    "DEMAND_DOMINANT": "DEMAND",
    "ABSORPTION_WATCH": "DEMAND",
    "SUPPLY_PRESSURE": "SUPPLY",
    "DISTRIBUTION_WATCH": "SUPPLY",
    "EQUILIBRIUM": "NEUTRAL",
}
_SIDE_CODE_CN = {
    "LEFT_SIDE_NO_BOTTOM_FISHING": "左手边（禁抄底）",
    "RIGHT_SIDE_TESTED": "右手边（已获测试线索）",
    "TREND_CONTINUATION": "趋势延续区",
    "HIGH_DISTRIBUTION_WATCH": "高位派发观察区",
}
_DIRECTION4_CN = {"UP": "偏多", "DOWN": "偏空", "NEUTRAL": "中性", "UNKNOWN": "未知"}
_HARD_SUPPLY_DIR_CN = {"DEMAND": "需求", "SUPPLY": "供给", "NEUTRAL": "中性", "UNKNOWN": "未知"}
_VPA_BAR_DIR_CN = {"UP": "上涨日", "DOWN": "下跌日", "FLAT": "平盘日", "UNKNOWN": "未知"}
_RETRACE_STATUS_CN = {
    "RETRACE_50_SUPPLY_WARN": "回撤超过前波 50% 且放量（供给扩大警示）",
    "RETRACE_HOLD_50_HEALTHY": "回撤守住前波 50%（结构健康）",
}
_BINDING_CONSTRAINT_CN = {
    "RISK_RULER_1PCT": "1% 单笔风险预算反推仓位（更保守）",
    "INITIAL_POSITION_CAP_20PCT": "首仓 ≤20% 上限（更保守）",
    "TOTAL_POSITION_CAP_90PCT": "总仓 ≤90% 上限（更保守）",
    "ZERO_LOT": "1% 风险尺子按 100 股/份整手取整为 0（不允许开仓）",
}
_SHARE_UNIT_NOTE = "均按 100 股/份整手取整，数值为总股数/总份数，严禁当作“手”数。"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _f(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return None
    return None


def _attach_governance(out: dict[str, Any]) -> dict[str, Any]:
    out["governance"] = dict(GOVERNANCE)
    out["authority"] = False
    out["investment_value"] = "UNKNOWN"
    out["live_execution_blocked"] = True
    out["broker_connected"] = False
    return out


def _looks_like_resolved_ws(node: Mapping[str, Any]) -> bool:
    return "direction" in node and "m2a_lean" in node and "vpa" in node


def _looks_like_hard_supply_snapshot(node: Mapping[str, Any]) -> bool:
    if "m2a_lean" in node or "analysis" in node or "latest" in node:
        return False
    return "direction" in node and any(
        key in node for key in ("deadband_brief_cn", "summary_cn", "stance", "short_term")
    )


def _entry_from_payload(
    payload: Mapping[str, Any] | None,
    symbol: str | None,
) -> Mapping[str, Any] | None:
    if not payload:
        return None
    if _looks_like_resolved_ws(payload):
        entry_symbol = payload.get("symbol")
        if symbol and entry_symbol and entry_symbol != symbol:
            return None
        return payload
    user_symbols = payload.get("user_symbols")
    if isinstance(user_symbols, Sequence) and not isinstance(user_symbols, (str, bytes)):
        for item in user_symbols:
            if isinstance(item, Mapping):
                node = cast(Mapping[str, Any], item)
                if node.get("symbol") == symbol:
                    return node
        return None
    by_symbol = payload.get("by_symbol")
    if isinstance(by_symbol, Mapping) and symbol:
        by_map = cast(Mapping[str, Any], by_symbol)
        if symbol in by_map and isinstance(by_map[symbol], Mapping):
            return cast(Mapping[str, Any], by_map[symbol])
    if symbol and symbol in payload and isinstance(payload[symbol], Mapping):
        return cast(Mapping[str, Any], payload[symbol])
    if _looks_like_hard_supply_snapshot(payload):
        entry_symbol = payload.get("symbol")
        if symbol is None or entry_symbol is None or entry_symbol == symbol:
            return payload
        return None
    if any(key in payload for key in ("analysis", "latest", "hard_supply")):
        entry_symbol = payload.get("symbol")
        if symbol is None or entry_symbol is None or entry_symbol == symbol:
            return payload
        return None
    return None


def _asset_kind_for(
    entry: Mapping[str, Any],
    latest: Mapping[str, Any],
    hard_supply: Mapping[str, Any],
) -> str:
    raw = (
        entry.get("asset_kind")
        or latest.get("asset_kind")
        or hard_supply.get("kind")
        or entry.get("kind")
    )
    kind = str(raw or "STOCK").upper()
    return kind if kind in ("ETF", "STOCK") else "STOCK"


def _share_unit_for(asset_kind: str) -> str:
    return "份" if asset_kind == "ETF" else "股"


# ---------------------------------------------------------------------------
# Unknown / empty outputs (honest UNKNOWN, never fabricated)
# ---------------------------------------------------------------------------


def _empty_vap_support_reference(note: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "support_hvn_raw": None,
        "support_hvn_hfq": None,
        "support_vol_share": None,
        "resistance_hvn_raw": None,
        "resistance_hvn_hfq": None,
        "disclaimer": (f"{VAP_DISCLAIMER} {note} 仅作只读对照，不改动默认参考止损选择逻辑。"),
    }
    return _attach_governance(out)


def _empty_risk_ruler_reference(note: str, asset_kind: str = "STOCK") -> dict[str, Any]:
    unit = _share_unit_for(asset_kind)
    out: dict[str, Any] = {
        "status": "UNKNOWN",
        "stop_raw": None,
        "target_status": "UNKNOWN",
        "target_raw": None,
        "target_label": "未知（IDEA-008 M2.5 缺失或未覆盖）",
        "reward_risk_ratio": None,
        "meets_reward_risk_3to1": None,
        "risk_ruler_shares_lot": None,
        "initial_cap_shares_lot": None,
        "recommended_shares_lot": None,
        "share_unit": unit,
        "share_unit_note": _SHARE_UNIT_NOTE,
        "risk_ruler_display": None,
        "initial_cap_display": None,
        "recommended_display": None,
        "binding_constraint": "UNKNOWN",
        "binding_constraint_cn": "未知",
        "teaching_only_label": "教学试算·非实盘指令",
        "ruler_note": note,
        "account_equity_yuan": None,
        "account_equity_display": None,
        "account_equity_source": "UNKNOWN",
        "risk_budget_cny": None,
        "initial_cap_amount_cny": None,
    }
    return _attach_governance(out)


def _validate_account_equity_yuan(value: float | None) -> float | None:
    """Validate an optional custom research equity (finite positive yuan)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("account_equity_yuan must be a finite positive number")
    equity = float(value)
    if not math.isfinite(equity) or equity <= 0:
        raise ValueError("account_equity_yuan must be a finite positive number")
    return equity


def _sizing_view(sizing: Mapping[str, Any], unit: str) -> dict[str, Any]:
    binding = sizing.get("binding_constraint")
    risk_shares = _int_or_none(sizing.get("risk_ruler_shares_lot"))
    initial_cap = _int_or_none(sizing.get("initial_cap_shares_lot"))
    recommended = _int_or_none(sizing.get("recommended_shares_lot"))
    return {
        "risk_ruler_shares_lot": risk_shares,
        "initial_cap_shares_lot": initial_cap,
        "recommended_shares_lot": recommended,
        "risk_ruler_display": (f"{risk_shares} {unit}" if risk_shares is not None else None),
        "initial_cap_display": (f"{initial_cap} {unit}" if initial_cap is not None else None),
        "recommended_display": (f"{recommended} {unit}" if recommended is not None else None),
        "binding_constraint": binding,
        "binding_constraint_cn": _BINDING_CONSTRAINT_CN.get(str(binding), "未知"),
    }


def _equity_view(sizing: Mapping[str, Any], equity: float | None, source: str) -> dict[str, Any]:
    risk_pct = _f(sizing.get("risk_per_trade_pct"))
    initial_pct = _f(sizing.get("initial_position_cap_pct"))
    risk_budget = equity * risk_pct / 100.0 if equity is not None and risk_pct is not None else None
    initial_amount = (
        equity * initial_pct / 100.0 if equity is not None and initial_pct is not None else None
    )
    return {
        "account_equity_yuan": equity,
        "account_equity_display": (f"{equity:.2f} 元" if equity is not None else None),
        "account_equity_source": source,
        "risk_budget_cny": _round(risk_budget, 2),
        "initial_cap_amount_cny": _round(initial_amount, 2),
    }


def _unknown_ws(
    reason_code: str,
    note: str,
    asset_kind: str = "STOCK",
) -> dict[str, Any]:
    status = "MISSING" if reason_code == "IDEA008_WYCKOFF_M25_INPUT_MISSING" else "NOT_COVERED"
    out: dict[str, Any] = {
        "status": status,
        "reason": reason_code,
        "note_cn": note,
        "m2a_state": None,
        "m2a_state_cn": "未知",
        "m2a_lean": "UNKNOWN",
        "m2b_dir": "UNKNOWN",
        "hard_supply_direction": "UNKNOWN",
        "hard_supply_direction_cn": "未知",
        "hard_supply_brief_cn": note,
        "etf_short_term_redemption_turning": False,
        "etf_short_term_alert_cn": None,
        "is_weak_structure": False,
        "direction": "UNKNOWN",
        "direction_cn": _DIRECTION4_CN["UNKNOWN"],
        "reason_cn": note,
        "dim4_name": DIM4_NAME,
        "asset_kind": asset_kind,
        "position": None,
        "position_label": "未知",
        "side_code": None,
        "side_label": None,
        "side_label_cn": "未知",
        "wyckoff_state": None,
        "wyckoff_state_cn": "未知",
        "vpa": {
            "code": None,
            "label": "未知",
            "bar_direction": "UNKNOWN",
            "bar_direction_cn": _VPA_BAR_DIR_CN["UNKNOWN"],
        },
        "key_events_cn": [],
        "risk_highlights_cn": [],
        "vap_support_reference": _empty_vap_support_reference(note),
        "risk_ruler_reference": _empty_risk_ruler_reference(note, asset_kind),
    }
    return _attach_governance(out)


def _normalize_resolved_ws(node: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(node)
    asset_kind = str(out.get("asset_kind") or "STOCK").upper()
    if asset_kind not in ("ETF", "STOCK"):
        asset_kind = "STOCK"
    out["asset_kind"] = asset_kind
    out.setdefault("dim4_name", DIM4_NAME)
    out.setdefault(
        "direction_cn", _DIRECTION4_CN.get(str(out.get("direction") or "UNKNOWN"), "未知")
    )
    if not isinstance(out.get("vpa"), Mapping):
        out["vpa"] = {
            "code": None,
            "label": "未知",
            "bar_direction": "UNKNOWN",
            "bar_direction_cn": _VPA_BAR_DIR_CN["UNKNOWN"],
        }
    else:
        vpa = _mapping(out["vpa"])
        bar_dir = str(vpa.get("bar_direction") or "UNKNOWN")
        vpa["bar_direction"] = bar_dir
        vpa.setdefault("bar_direction_cn", _VPA_BAR_DIR_CN.get(bar_dir, "未知"))
        if not vpa.get("label"):
            code = vpa.get("code")
            vpa["label"] = VPA_QUADRANT_CN.get(str(code), "未知") if code else "未知"
        if vpa.get("code") == "LOW_VOL_HIGH_BODY" and bar_dir == "DOWN":
            vpa["label"] = VPA_LOW_VOL_HIGH_BODY_DOWN_CN
        out["vpa"] = vpa
    if not isinstance(out.get("vap_support_reference"), Mapping):
        out["vap_support_reference"] = _empty_vap_support_reference("VAP 数据缺失。")
    if not isinstance(out.get("risk_ruler_reference"), Mapping):
        out["risk_ruler_reference"] = _empty_risk_ruler_reference("风险尺子数据缺失。", asset_kind)
    return _attach_governance(out)


# ---------------------------------------------------------------------------
# Dimension-4 deterministic synthesis (9 rules)
# ---------------------------------------------------------------------------


def _synthesize_dim4_direction(
    m2a_lean: str,
    m2b_dir: str,
    etf_short_term_redemption_turning: bool,
    is_weak_structure: bool,
) -> tuple[str, str]:
    if m2a_lean == "UNKNOWN" and m2b_dir == "UNKNOWN":
        return "UNKNOWN", "威科夫量价与硬供给均数据不足，诚实标未知。"
    if etf_short_term_redemption_turning:
        if m2a_lean == "SUPPLY" or is_weak_structure:
            return "DOWN", "量价偏弱或处于左手边弱结构，叠加 ETF 近 3 日急转净赎回，供需筹码偏空。"
        return "NEUTRAL", "ETF 5 日与 3 日流向背离，待复核。"
    if (m2a_lean == "DEMAND" and m2b_dir == "SUPPLY") or (
        m2a_lean == "SUPPLY" and m2b_dir == "DEMAND"
    ):
        return "NEUTRAL", "量价与硬供需背离，待复核。"
    if m2a_lean == "DEMAND" and m2b_dir in ("DEMAND", "NEUTRAL", "UNKNOWN"):
        return "UP", "量价需求占优，硬供需同向或中性。"
    if m2a_lean == "NEUTRAL" and m2b_dir == "DEMAND":
        if is_weak_structure:
            return "NEUTRAL", "硬供需偏暖但量价结构仍弱/左手边，背离待复核。"
        return "UP", "量价中性且不在左手边弱结构，硬供需偏暖，供需筹码偏多。"
    if m2a_lean == "SUPPLY" and m2b_dir in ("SUPPLY", "NEUTRAL", "UNKNOWN"):
        return "DOWN", "量价供给压力，硬供需同向或中性。"
    if m2a_lean == "NEUTRAL" and m2b_dir == "SUPPLY":
        return "DOWN", "量价中性但硬供需偏空，供需筹码偏空。"
    if m2a_lean == "NEUTRAL" and m2b_dir == "NEUTRAL":
        return "NEUTRAL", "量价与硬供需均处中性带，供需筹码中性。"
    if m2a_lean == "NEUTRAL" and m2b_dir == "UNKNOWN":
        return "UNKNOWN", "量价供需均衡，硬供需仅单日快照或数据不足，诚实标未知。"
    if m2a_lean == "UNKNOWN":
        return "NEUTRAL", "量价状态未知但硬供需有方向，无法确认共振，待复核。"
    return "UNKNOWN", "未覆盖的量价与硬供需组合，诚实标未知。"


# ---------------------------------------------------------------------------
# Card / ruler builders
# ---------------------------------------------------------------------------


def _wyckoff_key_events_cn(latest: Mapping[str, Any]) -> list[str]:
    events: list[str] = []
    seen: set[str] = set()
    raw_events = latest.get("events_today")
    if isinstance(raw_events, Sequence) and not isinstance(raw_events, (str, bytes)):
        for item in raw_events:
            ev = _mapping(item)
            code = ev.get("event_code")
            if code and str(code) not in seen:
                seen.add(str(code))
                events.append(
                    f"今日事件（{ev.get('date') or latest.get('as_of') or '日期未知'}）："
                    f"{ev.get('event_cn') or code}"
                )
    sot = _mapping(latest.get("sot"))
    sot_status = sot.get("status")
    if sot_status == "SOT_TOP_WARN":
        warn = _mapping(sot.get("last_top_warn"))
        events.append(
            f"顶部需求衰减警示（{warn.get('date') or '日期未知'}）："
            f"{warn.get('event_cn') or '突破幅度递减'}"
        )
    elif sot_status == "SOT_BOTTOM_WATCH":
        watch = _mapping(sot.get("last_bottom_watch"))
        events.append(
            f"底部抛压衰减观察（{watch.get('date') or '日期未知'}）："
            f"{watch.get('event_cn') or '下跌推进递减'}"
        )
    retr = _mapping(latest.get("retrace_50"))
    rstatus = retr.get("status")
    if rstatus and str(rstatus) not in seen:
        label_cn = _RETRACE_STATUS_CN.get(str(rstatus), str(rstatus))
        events.append(
            f"回撤 50% 供给警示（前波结束 {retr.get('wave_end_date') or '未知'}）：{label_cn}"
        )
    spring = _mapping(_mapping(latest.get("spring")).get("latest"))
    if spring:
        events.append(
            f"弹簧事件（{spring.get('date') or '日期未知'}）："
            f"{spring.get('event_cn') or spring.get('event_code') or '弹簧线索'}"
        )
    crisis = _mapping(_mapping(latest.get("crisis")).get("latest"))
    if crisis:
        events.append(
            f"危机管理线索（{crisis.get('date') or '日期未知'}）："
            f"{crisis.get('event_cn') or crisis.get('event_code') or '危机管理线索'}"
        )
    return events


def _is_single_snapshot(hard_supply: Mapping[str, Any]) -> bool:
    for key in ("status", "status_detail", "stance", "snapshot_flag"):
        if hard_supply.get(key) == "SINGLE_SNAPSHOT_ONLY":
            return True
    latest = _mapping(hard_supply.get("latest"))
    return latest.get("snapshot_flag") == "SINGLE_SNAPSHOT_ONLY"


def _wyckoff_risk_highlights_cn(hard_supply: Mapping[str, Any]) -> list[str]:
    items: list[str] = []
    holder = _mapping(hard_supply.get("holder"))
    if holder.get("stance") == "CONVERGENCE":
        items.append("股东户数：筹码收敛线索（户数显著减少）。")
    margin = _mapping(hard_supply.get("margin"))
    if margin.get("stance") == "LEVERAGE_INCREASE":
        chg5 = _f(_mapping(margin.get("balance_changes")).get("5"))
        if chg5 is not None:
            chg5_pct = round(chg5 * 100.0, 2)
            if chg5_pct >= 10.0:
                items.append(f"近 5 日融资余额暴增 {chg5_pct:+.2f}%，杠杆资金拥挤提示。")
            else:
                items.append(f"近 5 日融资余额 {chg5_pct:+.2f}%，杠杆资金升温需留意。")
    ev_counts = _mapping(hard_supply.get("idea002_events"))
    reduction_n = ev_counts.get("reduction_count")
    buyback_n = ev_counts.get("buyback_count")
    if reduction_n:
        extra = f"（回购 {buyback_n} 条）" if buyback_n is not None else ""
        items.append(f"近 90 日公告库减持 {reduction_n} 条{extra}。")
    lift = _mapping(hard_supply.get("lift"))
    horizons = _mapping(lift.get("horizons"))
    unlock_bits: list[str] = []
    for horizon in ("20", "60"):
        node = _mapping(horizons.get(horizon))
        if node.get("has_unlock"):
            unlock_bits.append(f"未来 {horizon} 日解禁 {node.get('count')} 笔")
    if unlock_bits:
        items.append("限售解禁：" + "、".join(unlock_bits) + "。")
    if _is_single_snapshot(hard_supply):
        latest_etf = _mapping(hard_supply.get("latest"))
        td = latest_etf.get("trade_date") or hard_supply.get("as_of_date") or "日期未知"
        shares = _f(latest_etf.get("shares_units"))
        shares_txt = f"，{shares / 1e8:.2f} 亿份" if shares is not None else ""
        items.append(
            f"深交所 ETF 份额仅单日快照（{td}{shares_txt}），历史申赎需每日同步积累，未编造历史数据。"
        )
    return items


def _build_vap_support_reference(latest: Mapping[str, Any]) -> dict[str, Any]:
    vap = _mapping(latest.get("vap"))
    support = _mapping(vap.get("support_hvn"))
    resistance = _mapping(vap.get("resistance_hvn"))
    disclaimer = str(vap.get("disclaimer") or VAP_DISCLAIMER)
    if VAP_DISCLAIMER not in disclaimer:
        disclaimer = f"{VAP_DISCLAIMER} {disclaimer}"
    out: dict[str, Any] = {
        "support_hvn_raw": _round(_f(support.get("price_raw")))
        if support.get("available")
        else None,
        "support_hvn_hfq": _round(_f(support.get("price_hfq")))
        if support.get("available")
        else None,
        "support_vol_share": _round(_f(support.get("vol_share")), 6)
        if support.get("available")
        else None,
        "resistance_hvn_raw": _round(_f(resistance.get("price_raw")))
        if resistance.get("available")
        else None,
        "resistance_hvn_hfq": _round(_f(resistance.get("price_hfq")))
        if resistance.get("available")
        else None,
        "disclaimer": f"{disclaimer} 仅作只读对照，不改动默认参考止损选择逻辑。",
    }
    return _attach_governance(out)


def _build_risk_ruler_reference(
    latest: Mapping[str, Any],
    asset_kind: str,
    account_equity_yuan: float | None = None,
) -> dict[str, Any]:
    override = _validate_account_equity_yuan(account_equity_yuan)
    risk = _mapping(latest.get("risk"))
    if not risk:
        empty = _empty_risk_ruler_reference("风险尺子数据缺失。", asset_kind)
        if override is not None:
            empty.update(_equity_view({}, override, "CALLER_ACCOUNT_EQUITY"))
        return empty
    sizing = _mapping(risk.get("sizing"))
    unit = _share_unit_for(asset_kind)
    sizing_equity = _f(sizing.get("account_equity_yuan"))
    if sizing_equity is None:
        sizing_equity = _f(sizing.get("total_capital_cny"))
    effective_equity = sizing_equity
    equity_source = "SIZING_ACCOUNT_EQUITY" if sizing_equity is not None else "UNKNOWN"
    override_requested: float | None = None
    if override is not None:
        if not sizing:
            effective_equity = override
            equity_source = "CALLER_ACCOUNT_EQUITY"
        elif sizing_equity is not None and abs(sizing_equity - override) <= 1e-9:
            effective_equity = override
            equity_source = "CALLER_ACCOUNT_EQUITY"
        else:
            try:
                sizing = recompute_risk_sizing(risk, override)
            except ValueError:
                override_requested = override
            else:
                effective_equity = override
                equity_source = "CALLER_ACCOUNT_EQUITY"
    target_status = risk.get("target_status")
    target_raw = _round(_f(risk.get("target_raw")))
    reward_risk_ratio = _round(_f(risk.get("reward_risk_ratio")))
    meets_3to1 = risk.get("meets_reward_risk_3to1")
    if target_status == "NEW_HIGH_NO_UPPER_HVN":
        target_raw = None
        reward_risk_ratio = None
        meets_3to1 = None
    target_label = risk.get("target_label")
    if target_label:
        target_label = str(target_label).replace("HVN", "高量节点")
    ruler_note = risk.get("ruler_note") or (
        "1% 单笔风险反推仓位仅作风险预算参考尺子，并与既有 20% 首仓 / 90% 总仓上限并列取更保守值；"
        "教学试算·非实盘指令。"
    )
    out: dict[str, Any] = {
        "status": risk.get("status") or "UNKNOWN",
        "stop_raw": _round(_f(risk.get("stop_raw"))),
        "target_status": target_status,
        "target_raw": target_raw,
        "target_label": target_label,
        "reward_risk_ratio": reward_risk_ratio,
        "meets_reward_risk_3to1": meets_3to1,
        "share_unit": unit,
        "share_unit_note": _SHARE_UNIT_NOTE,
        "teaching_only_label": risk.get("teaching_only_label") or "教学试算·非实盘指令",
        "ruler_note": ruler_note,
        "entry_reference_raw": _round(_f(risk.get("entry_reference_raw"))),
        "per_share_risk_raw": _round(_f(sizing.get("per_share_risk_raw"))),
        "risk_per_trade_pct": _f(sizing.get("risk_per_trade_pct")),
        "initial_position_cap_pct": _f(sizing.get("initial_position_cap_pct")),
        "total_position_cap_pct": _f(sizing.get("total_position_cap_pct")),
        "lot_size": _int_or_none(sizing.get("lot_size")),
        **_sizing_view(sizing, unit),
        **_equity_view(sizing, effective_equity, equity_source),
    }
    if override_requested is not None:
        out["account_equity_override_requested"] = override_requested
    return _attach_governance(out)


def _rescale_reference_for_equity(ref: Mapping[str, Any], override: float) -> dict[str, Any] | None:
    entry = _f(ref.get("entry_reference_raw"))
    stop = _f(ref.get("stop_raw"))
    risk_pct = _f(ref.get("risk_per_trade_pct"))
    initial_pct = _f(ref.get("initial_position_cap_pct"))
    total_pct = _f(ref.get("total_position_cap_pct"))
    lot = _int_or_none(ref.get("lot_size"))
    unit = str(ref.get("share_unit") or "股")
    if (
        entry is None
        or stop is None
        or risk_pct is None
        or initial_pct is None
        or total_pct is None
        or lot is None
    ):
        return None
    pseudo_risk: dict[str, Any] = {
        "entry_reference_raw": entry,
        "stop_raw": stop,
        "sizing": {
            "risk_per_trade_pct": risk_pct,
            "initial_position_cap_pct": initial_pct,
            "total_position_cap_pct": total_pct,
            "lot_size": lot,
            "share_unit": unit,
            "teaching_only_label": ref.get("teaching_only_label") or "教学试算·非实盘指令",
            "ruler_note": ref.get("ruler_note") or "",
        },
    }
    try:
        sizing = recompute_risk_sizing(pseudo_risk, override)
    except ValueError:
        return None
    out = dict(ref)
    out.update(_sizing_view(sizing, unit))
    out.update(_equity_view(sizing, override, "CALLER_ACCOUNT_EQUITY"))
    out["per_share_risk_raw"] = _round(_f(sizing.get("per_share_risk_raw")))
    out["risk_per_trade_pct"] = _f(sizing.get("risk_per_trade_pct"))
    out["initial_position_cap_pct"] = _f(sizing.get("initial_position_cap_pct"))
    out["total_position_cap_pct"] = _f(sizing.get("total_position_cap_pct"))
    out["lot_size"] = _int_or_none(sizing.get("lot_size"))
    out.pop("account_equity_override_requested", None)
    return out


def build_vap_support_reference(ws: Mapping[str, Any]) -> dict[str, Any]:
    """Return the read-only VAP support/resistance ruler for a resolved ws node."""
    existing = ws.get("vap_support_reference")
    if isinstance(existing, Mapping):
        out = dict(cast(Mapping[str, Any], existing))
        disclaimer = str(out.get("disclaimer") or VAP_DISCLAIMER)
        if VAP_DISCLAIMER not in disclaimer:
            disclaimer = f"{VAP_DISCLAIMER} {disclaimer}"
        if "仅作只读对照，不改动默认参考止损选择逻辑" not in disclaimer:
            disclaimer = f"{disclaimer} 仅作只读对照，不改动默认参考止损选择逻辑。"
        out["disclaimer"] = disclaimer
        return _attach_governance(out)
    if "vap" in ws:
        return _build_vap_support_reference(ws)
    return _empty_vap_support_reference("VAP 数据缺失。")


def build_risk_ruler_reference(
    ws: Mapping[str, Any],
    account_equity_yuan: float | None = None,
) -> dict[str, Any]:
    """Return the read-only 3:1 reward/risk + 1% risk-budget ruler.

    ``account_equity_yuan`` optionally rescales the 1% risk ruler and the 20%
    initial / 90% total position caps to a custom research equity (yuan).  When
    omitted, the equity stored in the sizing block (or the config default
    100,000 yuan) is shown as-is.
    """
    override = _validate_account_equity_yuan(account_equity_yuan)
    asset_kind_raw = str(ws.get("asset_kind") or "STOCK").upper()
    asset_kind = asset_kind_raw if asset_kind_raw in ("ETF", "STOCK") else "STOCK"
    existing = ws.get("risk_ruler_reference")
    if isinstance(existing, Mapping):
        out = dict(cast(Mapping[str, Any], existing))
        if not out.get("share_unit"):
            out["share_unit"] = _share_unit_for(asset_kind)
        if not out.get("share_unit_note"):
            out["share_unit_note"] = _SHARE_UNIT_NOTE
        if "account_equity_yuan" not in out:
            out["account_equity_yuan"] = None
        if "account_equity_display" not in out:
            existing_equity = _f(out.get("account_equity_yuan"))
            out["account_equity_display"] = (
                f"{existing_equity:.2f} 元" if existing_equity is not None else None
            )
        if "account_equity_source" not in out:
            out["account_equity_source"] = "UNKNOWN"
        out.setdefault("risk_budget_cny", None)
        out.setdefault("initial_cap_amount_cny", None)
        if override is not None:
            existing_equity = _f(out.get("account_equity_yuan"))
            if existing_equity is None or abs(existing_equity - override) > 1e-9:
                if "risk" in ws:
                    return _build_risk_ruler_reference(ws, asset_kind, override)
                rebuilt = _rescale_reference_for_equity(out, override)
                if rebuilt is not None:
                    out = rebuilt
                else:
                    out["account_equity_override_requested"] = override
        return _attach_governance(out)
    if "risk" in ws:
        return _build_risk_ruler_reference(ws, asset_kind, override)
    empty = _empty_risk_ruler_reference("风险尺子数据缺失。", asset_kind)
    if override is not None:
        empty.update(_equity_view({}, override, "CALLER_ACCOUNT_EQUITY"))
    return empty


def _relative_strength_unknown(reason_code: str, note: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "UNKNOWN",
        "reason": reason_code,
        "note_cn": note,
        "market_score": None,
        "market_dims": None,
        "market_stage": None,
        "market_stage_cn": None,
        "market_confidence_cn": None,
        "dual_layer_label": None,
        "dual_layer_label_cn": None,
        "sector_highlights": [],
        "first_rs_early_high_date": None,
        "line_cn": RELATIVE_STRENGTH_UNKNOWN_LINE_CN,
        "one_line_cn": note,
    }
    return _attach_governance(out)


def _rs_target_entry(payload: Mapping[str, Any], symbol: str | None) -> Mapping[str, Any] | None:
    targets = payload.get("user_targets")
    if isinstance(targets, Mapping) and symbol is not None:
        entry = cast(Mapping[str, Any], targets).get(symbol)
        return cast(Mapping[str, Any], entry) if isinstance(entry, Mapping) else None
    if isinstance(targets, Sequence) and not isinstance(targets, (str, bytes)):
        for item in targets:
            if isinstance(item, Mapping):
                node = cast(Mapping[str, Any], item)
                if node.get("symbol") == symbol:
                    return node
    if "market_only" in payload and "symbol" in payload:
        if symbol is None or payload.get("symbol") == symbol:
            return payload
    by_symbol = payload.get("by_symbol")
    if isinstance(by_symbol, Mapping) and symbol:
        by_map = cast(Mapping[str, Any], by_symbol)
        by_node = by_map.get(symbol)
        if isinstance(by_node, Mapping):
            return cast(Mapping[str, Any], by_node)
    return None


def resolve_relative_strength_summary(
    relative_strength_payload: Mapping[str, Any] | None,
    symbol: str | None,
) -> dict[str, Any]:
    """Deterministic adapter from IDEA-008 M2C to a 1-line read-only summary."""
    if not relative_strength_payload:
        return _relative_strength_unknown(
            "IDEA008_RELATIVE_STRENGTH_INPUT_MISSING",
            "IDEA-008 M2C 相对强弱产物缺失，相对强弱摘要保持未知。",
        )
    entry = _rs_target_entry(relative_strength_payload, symbol)
    if entry is None:
        return _relative_strength_unknown(
            "IDEA008_RELATIVE_STRENGTH_SYMBOL_NOT_COVERED",
            f"IDEA-008 M2C 相对强弱未覆盖 {symbol}，保持未知。",
        )
    market = _mapping(entry.get("market_only"))
    primary = _mapping(entry.get("primary_dual_layer"))
    market_score = _round(_f(market.get("composite_score")), 2)
    market_dims = market.get("satisfied_dims_count")
    market_stage = market.get("rs_stage")
    market_stage_cn = str(market.get("rs_stage_cn") or market_stage or "未知")
    market_conf_cn = _mapping(market.get("resonance")).get("confidence_cn")
    market_first_early = _mapping(market.get("rs_metrics")).get("first_rs_early_high_date")

    highlights: list[dict[str, Any]] = []
    raw_layers = entry.get("sector_layers")
    if isinstance(raw_layers, Sequence) and not isinstance(raw_layers, (str, bytes)):
        for layer_raw in raw_layers:
            if not isinstance(layer_raw, Mapping):
                continue
            layer = cast(Mapping[str, Any], layer_raw)
            svm = _mapping(layer.get("sector_vs_market"))
            svs = _mapping(layer.get("stock_vs_sector"))
            svs_metrics = _mapping(svs.get("rs_metrics"))
            highlights.append(
                {
                    "sector_name": layer.get("sector_name"),
                    "sector_vs_market_score": _round(_f(svm.get("composite_score")), 2),
                    "stock_vs_sector_score": _round(_f(svs.get("composite_score")), 2),
                    "stock_vs_sector_dims": svs.get("satisfied_dims_count"),
                    "stock_vs_sector_stage_cn": svs.get("rs_stage_cn") or svs.get("rs_stage"),
                    "first_rs_early_high_date": svs_metrics.get("first_rs_early_high_date"),
                }
            )

    dual_label = primary.get("label")
    dual_label_cn = str(primary.get("label_cn") or (dual_label if dual_label else "仅市场对照"))

    score_bits: list[str] = []
    if market_score is not None:
        dims_txt = market_dims if market_dims is not None else "?"
        score_bits.append(f"对全A {market_score:.2f}（{dims_txt}/4）")
    for h in highlights:
        sc = h.get("stock_vs_sector_score")
        name = h.get("sector_name")
        if sc is not None and name:
            dims_txt = (
                h["stock_vs_sector_dims"] if h.get("stock_vs_sector_dims") is not None else "?"
            )
            score_bits.append(f"对{name} {sc:.2f}（{dims_txt}/4）")

    early_dates = [
        str(h["first_rs_early_high_date"]) for h in highlights if h.get("first_rs_early_high_date")
    ]
    if not early_dates and market_first_early:
        early_dates = [str(market_first_early)]
    first_early = min(early_dates) if early_dates else None

    head = f"{market_stage_cn}（{dual_label_cn}）"
    one_line = head + ("｜" + " · ".join(score_bits) if score_bits else "")
    if first_early:
        one_line += f"｜首次提前新高 {first_early}"

    out: dict[str, Any] = {
        "status": "LOADED",
        "reason": None,
        "note_cn": None,
        "market_score": market_score,
        "market_dims": market_dims,
        "market_stage": market_stage,
        "market_stage_cn": market_stage_cn,
        "market_confidence_cn": market_conf_cn,
        "dual_layer_label": dual_label,
        "dual_layer_label_cn": dual_label_cn,
        "sector_highlights": highlights,
        "first_rs_early_high_date": first_early,
        "line_cn": f"相对强弱：{one_line}",
        "one_line_cn": one_line,
    }
    return _attach_governance(out)


def normalize_relative_strength_summary(
    summary: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Normalize a pre-built summary; missing input degrades to honest UNKNOWN."""
    if summary is None:
        return _relative_strength_unknown(
            "IDEA008_RELATIVE_STRENGTH_INPUT_MISSING",
            "IDEA-008 M2C 相对强弱产物缺失，相对强弱摘要保持未知。",
        )
    out = dict(summary)
    status = str(out.get("status") or "UNKNOWN")
    out["status"] = status
    if status == "LOADED":
        if not out.get("one_line_cn") and out.get("line_cn"):
            out["one_line_cn"] = str(out["line_cn"])
        if not out.get("line_cn"):
            base = str(out.get("one_line_cn") or "")
            out["line_cn"] = f"相对强弱：{base}" if base else RELATIVE_STRENGTH_UNKNOWN_LINE_CN
    else:
        if not out.get("line_cn"):
            out["line_cn"] = RELATIVE_STRENGTH_UNKNOWN_LINE_CN
        if not out.get("one_line_cn"):
            out["one_line_cn"] = str(out.get("note_cn") or RELATIVE_STRENGTH_UNKNOWN_LINE_CN)
    out.setdefault("reason", None)
    out.setdefault("note_cn", None)
    out.setdefault("market_score", None)
    out.setdefault("market_dims", None)
    out.setdefault("market_stage", None)
    out.setdefault("market_stage_cn", None)
    out.setdefault("market_confidence_cn", None)
    out.setdefault("dual_layer_label", None)
    out.setdefault("dual_layer_label_cn", None)
    out.setdefault("sector_highlights", [])
    out.setdefault("first_rs_early_high_date", None)
    return _attach_governance(out)


def _build_conflict_note_cn(
    dim4: str,
    trend_dir: str,
    main_judge_note: str,
    side_label_cn: str | None,
) -> str:
    trend_cn = {
        "UP": "趋势偏多",
        "DOWN": "趋势偏弱",
        "NEUTRAL": "趋势中性/震荡",
    }.get(trend_dir, "趋势未知")
    d4_cn = _DIRECTION4_CN.get(str(dim4), "未知")
    if dim4 == "UNKNOWN":
        base = f"供需筹码维度未知；{trend_cn}，两者无法形成对照结论"
    elif dim4 == "NEUTRAL":
        base = f"供需筹码中性（{d4_cn}）；{trend_cn}，无方向性背离"
    elif trend_dir == dim4:
        base = f"供需筹码{d4_cn}与{trend_cn}方向一致"
    elif trend_dir == "NEUTRAL":
        base = f"供需筹码{d4_cn}，但{trend_cn}，属单边线索待复核"
    else:
        base = f"供需筹码{d4_cn}与{trend_cn}背离，只作对照复核"
    tail: list[str] = []
    if main_judge_note:
        tail.append(main_judge_note)
    if side_label_cn and ("左手边" in side_label_cn or "派发" in side_label_cn):
        tail.append(f"位置/结构：{side_label_cn}")
    return base + ("；" + "；".join(tail) if tail else "") + "。"


def build_wyckoff_supply_card(
    ws: Mapping[str, Any],
    *,
    trend_direction: str = "UNKNOWN",
    main_judge_note: str = "",
    relative_strength_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the physically isolated, collapsible supply/demand verification card."""
    direction = str(ws.get("direction") or "UNKNOWN")
    vpa_raw = _mapping(ws.get("vpa"))
    vpa_code = vpa_raw.get("code")
    bar_dir = str(vpa_raw.get("bar_direction") or "UNKNOWN")
    vpa_label = vpa_raw.get("label")
    if vpa_code == "LOW_VOL_HIGH_BODY" and bar_dir == "DOWN":
        vpa_label = VPA_LOW_VOL_HIGH_BODY_DOWN_CN
    elif not vpa_label:
        vpa_label = VPA_QUADRANT_CN.get(str(vpa_code), "未知") if vpa_code is not None else "未知"
    out: dict[str, Any] = {
        "dim4_name": DIM4_NAME,
        "position": ws.get("position"),
        "position_label": ws.get("position_label") or "未知",
        "side_label": ws.get("side_label"),
        "side_label_cn": ws.get("side_label_cn") or "未知",
        "wyckoff_state": ws.get("wyckoff_state"),
        "wyckoff_state_cn": ws.get("wyckoff_state_cn") or "未知",
        "vpa": {
            "code": vpa_code,
            "label": vpa_label,
            "bar_direction": bar_dir,
            "bar_direction_cn": _VPA_BAR_DIR_CN.get(bar_dir, "未知"),
        },
        "key_events_cn": list(ws.get("key_events_cn") or []),
        "hard_supply_direction": ws.get("hard_supply_direction") or "UNKNOWN",
        "hard_supply_direction_cn": ws.get("hard_supply_direction_cn") or "未知",
        "hard_supply_brief_cn": ws.get("hard_supply_brief_cn") or "未知",
        "etf_short_term_alert_cn": ws.get("etf_short_term_alert_cn"),
        "risk_highlights_cn": list(ws.get("risk_highlights_cn") or []),
        "dim4_direction": direction,
        "dim4_direction_cn": _DIRECTION4_CN.get(direction, "未知"),
        "dim4_reason_cn": ws.get("reason_cn") or "未知",
        "conflict_note_cn": _build_conflict_note_cn(
            direction,
            trend_direction,
            main_judge_note,
            ws.get("side_label_cn"),
        ),
        "boundary_note_cn": WYCKOFF_CARD_BOUNDARY_CN,
        "relative_strength_summary": normalize_relative_strength_summary(relative_strength_summary),
    }
    return _attach_governance(out)


# ---------------------------------------------------------------------------
# Main deterministic resolver
# ---------------------------------------------------------------------------


def resolve_wyckoff_supply(
    wyckoff_m25_payload: Mapping[str, Any] | None,
    symbol: str | None,
) -> dict[str, Any]:
    """Deterministically map IDEA-008 M2.5 data to dimension 4 + card inputs."""
    if not wyckoff_m25_payload:
        return _unknown_ws(
            "IDEA008_WYCKOFF_M25_INPUT_MISSING",
            "IDEA-008 M2.5 威科夫×硬供需产物缺失，第 4 维与独立供需卡保持未知。",
        )
    if _looks_like_resolved_ws(wyckoff_m25_payload):
        return _normalize_resolved_ws(wyckoff_m25_payload)
    entry = _entry_from_payload(wyckoff_m25_payload, symbol)
    if entry is None:
        return _unknown_ws(
            "IDEA008_WYCKOFF_M25_SYMBOL_NOT_COVERED",
            f"IDEA-008 M2.5 未覆盖 {symbol}，第 4 维与独立供需卡保持未知。",
        )
    if _looks_like_resolved_ws(entry):
        return _normalize_resolved_ws(entry)

    analysis = _mapping(entry.get("analysis"))
    latest = _mapping(analysis.get("latest")) if analysis else {}
    if not latest and isinstance(entry.get("latest"), Mapping):
        latest = _mapping(entry.get("latest"))
    hard_supply = _mapping(entry.get("hard_supply")) or _mapping(latest.get("hard_supply"))
    if not hard_supply and _looks_like_hard_supply_snapshot(entry):
        hard_supply = _mapping(entry)
    if not hard_supply:
        overlay = _mapping(latest.get("hard_supply_overlay"))
        if overlay:
            hard_supply = {
                "direction": overlay.get("direction") or "UNKNOWN",
                "summary_cn": overlay.get("summary_cn"),
                "deadband_brief_cn": overlay.get("summary_cn"),
            }
    asset_kind = _asset_kind_for(entry, latest, hard_supply)

    m2a_state = latest.get("wyckoff_state")
    m2a_state_cn = _WYCKOFF_STATE_CN.get(
        str(m2a_state), str(latest.get("wyckoff_state_cn") or "未知")
    )
    m2a_lean = _WYCKOFF_STATE_LEAN.get(str(m2a_state), "UNKNOWN")
    m2b_dir = str(hard_supply.get("direction") or "UNKNOWN")
    if m2b_dir not in ("DEMAND", "SUPPLY", "NEUTRAL", "UNKNOWN"):
        m2b_dir = "UNKNOWN"
    m2b_dir_cn = _HARD_SUPPLY_DIR_CN.get(m2b_dir, "未知")

    etf_node = _mapping(hard_supply.get("etf"))
    etf_short_term = _mapping(etf_node.get("short_term")) or _mapping(hard_supply.get("short_term"))
    window_days = etf_short_term.get("window_days") or 3
    etf_redemption_turning = bool(
        etf_short_term.get("direction") == "SHORT_TERM_NET_REDEMPTION"
        and etf_short_term.get("turning")
    )
    etf_alert_cn: str | None = None
    if etf_redemption_turning:
        chg = _f(etf_short_term.get("change_pct"))
        chg_txt = f" {chg:+.2f}%" if chg is not None else ""
        etf_alert_cn = (
            f"ETF 近 {window_days} 日份额变化{chg_txt}，急转净赎回（与 5 日方向相反，拐点线索）。"
        )

    position_node = _mapping(latest.get("position"))
    position_num = _int_or_none(position_node.get("position"))
    position_label = str(
        position_node.get("label")
        or (f"位置 {position_num}" if position_num is not None else "未知")
    )
    side_code = latest.get("side_code")
    side_label = str(latest.get("side_label") or "")
    side_label_cn = _SIDE_CODE_CN.get(str(side_code), side_label or "未知")
    is_weak_structure = bool(
        position_num in (3, 4)
        or side_code == "LEFT_SIDE_NO_BOTTOM_FISHING"
        or side_label == "LEFT_SIDE_NO_BOTTOM_FISHING"
    )

    direction, reason_cn = _synthesize_dim4_direction(
        m2a_lean, m2b_dir, etf_redemption_turning, is_weak_structure
    )

    vpa_raw = _mapping(latest.get("vpa") or latest.get("latest_bar"))
    vpa_code = vpa_raw.get("code")
    bar_dir = str(vpa_raw.get("bar_direction") or "UNKNOWN")
    vpa_label = vpa_raw.get("label")
    if vpa_code == "LOW_VOL_HIGH_BODY" and bar_dir == "DOWN":
        vpa_label = VPA_LOW_VOL_HIGH_BODY_DOWN_CN
    elif not vpa_label:
        vpa_label = VPA_QUADRANT_CN.get(str(vpa_code), "未知") if vpa_code is not None else "未知"
    vpa = {
        "code": vpa_code,
        "label": vpa_label,
        "bar_direction": bar_dir,
        "bar_direction_cn": _VPA_BAR_DIR_CN.get(bar_dir, "未知"),
    }
    brief_cn = (
        hard_supply.get("deadband_brief_cn")
        or hard_supply.get("summary_cn")
        or "硬供需数据缺失，保持未知。"
    )
    out: dict[str, Any] = {
        "status": "LOADED",
        "reason": None,
        "note_cn": None,
        "m2a_state": m2a_state,
        "m2a_state_cn": m2a_state_cn,
        "m2a_lean": m2a_lean,
        "m2b_dir": m2b_dir,
        "hard_supply_direction": m2b_dir,
        "hard_supply_direction_cn": m2b_dir_cn,
        "hard_supply_brief_cn": str(brief_cn),
        "etf_short_term_redemption_turning": etf_redemption_turning,
        "etf_short_term_alert_cn": etf_alert_cn,
        "is_weak_structure": is_weak_structure,
        "direction": direction,
        "direction_cn": _DIRECTION4_CN.get(direction, "未知"),
        "reason_cn": reason_cn,
        "dim4_name": DIM4_NAME,
        "asset_kind": asset_kind,
        "position": position_num,
        "position_label": position_label,
        "side_code": side_code,
        "side_label": side_label,
        "side_label_cn": side_label_cn,
        "wyckoff_state": m2a_state,
        "wyckoff_state_cn": m2a_state_cn,
        "vpa": vpa,
        "key_events_cn": _wyckoff_key_events_cn(latest),
        "risk_highlights_cn": _wyckoff_risk_highlights_cn(hard_supply),
        "vap_support_reference": _build_vap_support_reference(latest),
        "risk_ruler_reference": _build_risk_ruler_reference(latest, asset_kind),
    }
    return _attach_governance(out)
