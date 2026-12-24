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

from collections.abc import Mapping, Sequence
from typing import Any, cast

from trading_system.supply_demand.governance import OUTPUT_META_V1
from trading_system.supply_demand.wyckoff_m25 import (
    VPA_LOW_VOL_HIGH_BODY_DOWN_CN,
    VPA_QUADRANT_CN,
)

__all__ = [
    "DIM4_NAME",
    "GOVERNANCE",
    "VAP_DISCLAIMER",
    "WYCKOFF_CARD_BOUNDARY_CN",
    "build_risk_ruler_reference",
    "build_vap_support_reference",
    "build_wyckoff_supply_card",
    "resolve_wyckoff_supply",
]

GOVERNANCE: dict[str, Any] = dict(OUTPUT_META_V1)

DIM4_NAME = "供需与筹码证据(威科夫×硬供需)"
VAP_DISCLAIMER = "VAP 仅代表成交密集记忆区，非主动买/卖净流入。"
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
    }
    return _attach_governance(out)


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


def _build_risk_ruler_reference(latest: Mapping[str, Any], asset_kind: str) -> dict[str, Any]:
    risk = _mapping(latest.get("risk"))
    if not risk:
        return _empty_risk_ruler_reference("风险尺子数据缺失。", asset_kind)
    sizing = _mapping(risk.get("sizing"))
    unit = _share_unit_for(asset_kind)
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
    binding = sizing.get("binding_constraint")
    risk_shares = _int_or_none(sizing.get("risk_ruler_shares_lot"))
    initial_cap = _int_or_none(sizing.get("initial_cap_shares_lot"))
    recommended = _int_or_none(sizing.get("recommended_shares_lot"))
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
        "risk_ruler_shares_lot": risk_shares,
        "initial_cap_shares_lot": initial_cap,
        "recommended_shares_lot": recommended,
        "share_unit": unit,
        "share_unit_note": _SHARE_UNIT_NOTE,
        "risk_ruler_display": (f"{risk_shares} {unit}" if risk_shares is not None else None),
        "initial_cap_display": (f"{initial_cap} {unit}" if initial_cap is not None else None),
        "recommended_display": (f"{recommended} {unit}" if recommended is not None else None),
        "binding_constraint": binding,
        "binding_constraint_cn": _BINDING_CONSTRAINT_CN.get(str(binding), "未知"),
        "teaching_only_label": risk.get("teaching_only_label") or "教学试算·非实盘指令",
        "ruler_note": ruler_note,
    }
    return _attach_governance(out)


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


def build_risk_ruler_reference(ws: Mapping[str, Any]) -> dict[str, Any]:
    """Return the read-only 3:1 reward/risk + 1% risk-budget ruler."""
    existing = ws.get("risk_ruler_reference")
    if isinstance(existing, Mapping):
        out = dict(cast(Mapping[str, Any], existing))
        if not out.get("share_unit"):
            asset_kind = str(ws.get("asset_kind") or "STOCK").upper()
            out["share_unit"] = _share_unit_for(asset_kind)
        if not out.get("share_unit_note"):
            out["share_unit_note"] = _SHARE_UNIT_NOTE
        return _attach_governance(out)
    if "risk" in ws:
        asset_kind = str(ws.get("asset_kind") or "STOCK").upper()
        return _build_risk_ruler_reference(
            ws, asset_kind if asset_kind in ("ETF", "STOCK") else "STOCK"
        )
    asset_kind = str(ws.get("asset_kind") or "STOCK").upper()
    return _empty_risk_ruler_reference(
        "风险尺子数据缺失。", asset_kind if asset_kind in ("ETF", "STOCK") else "STOCK"
    )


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
