"""IDEA-008 里程碑 2.5 — 威科夫 + 量价分析 书籍融合工作台引擎（纯离线、纯 HFQ、严格因果）。

融合四份结构化精读：《04 量价分析》《05 擒庄秘籍》《06 量价与威科夫落地手册》
《07 威科夫操盘法》，提供 7 个纯离线量化模块：

1. 突破幅度递减（SOT）与 50% 原则（基于严格因果的威斯波浪序列）；
2. 弹簧效应（Spring）三级分类、熊市弹簧陷阱护栏与 1–3 根 K 线危机管理；
3. 底部止跌四行为线索（初次支撑/恐慌抛售/自动反弹/二次测试）与高位派发线索
   （抢购高潮/上冲回落/弱势破位/最后派发点反弹）+ 左右手边四类标签；
4. 量价 2×2 四象限 + 严格因果 60 日价量分布（VAP）高量节点（支撑/阻力 HVN）
   及其同日未复权参考价换算；
5. 威科夫五位置打分卡（位置 1–5）；
6. 3:1 盈亏比与 1% 单笔风险预算仓位试算（看盘未复权口径）；
7. 硬供需中性带（deadband）判定（供里程碑 2B 交叉验真升级）。

红线（继承 008-spec@0.2 与 M2A/M2B）：
* 所有计算仅使用后复权（HFQ）K 线；
* 严格因果：``analyze_m25(bars, ..., as_of=t)`` 先截断到 ``<= t`` 再计算，每日记录只读
  当日及之前的 K 线，前缀不变；
* 一字板锁死失真日不参与事件识别；
* 主体身份始终未识别；所有输出 ``status="PROPOSED"``、``authority=False``、
  ``investment_value="UNKNOWN"``、``param_status="V2_BOOKS_CANDIDATE_UNCALIBRATED"``、
  ``live_execution_blocked=True``；
* 术语统一采用经典威科夫与《07 威科夫操盘法》命名（底部 SC 恐慌抛售，顶部 BC 抢购高潮），
  与《04 量价分析》按局内人视角的命名方向相反，见配置 ``terminology`` 声明；
* VAP 仅代表成交密集记忆区，非主动买/卖净流入。

本模块自身不做任何网络或数据库 I/O；硬供需数据由调用方以纯数据传入。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, cast

from trading_system.signal_contracts import adapt_wyckoff_m25
from trading_system.supply_demand.config_paths import (
    DEFAULT_WYCKOFF_BOOKS_RULES_PATH,
    DEFAULT_WYCKOFF_SUPPLY_RULES_PATH,
)
from trading_system.supply_demand.governance import (
    OUTPUT_META_V2,
    assert_no_unsourced_actor_claims,
    to_jsonable,
)
from trading_system.supply_demand.wyckoff_base import (
    WyckoffBar,
    WyckoffConfig,
)
from trading_system.supply_demand.wyckoff_base import (
    analyze as wyckoff_analyze,
)

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_WYCKOFF_CONFIG_PATH",
    "DEADBAND_LOCATION_CN",
    "ENGINE_VERSION",
    "ETF_STANCE_CN",
    "HOLDER_STANCE_CN",
    "M25_EVENT_CN",
    "MARGIN_STANCE_CN",
    "POSITION_CN",
    "SIDE_LABEL_CN",
    "SPRING_CODES",
    "VPA_QUADRANT_CN",
    "analyze_m25",
    "apply_hard_supply_overlay",
    "classify_deadband",
    "compute_risk_block",
    "compute_vap",
    "etf_deadband",
    "holder_deadband",
    "load_config",
    "margin_deadband",
    "recompute_risk_sizing",
]

ENGINE_VERSION = "idea008.wyckoff-books-m25-engine@0.2"
DEFAULT_CONFIG_PATH = DEFAULT_WYCKOFF_BOOKS_RULES_PATH
DEFAULT_WYCKOFF_CONFIG_PATH = DEFAULT_WYCKOFF_SUPPLY_RULES_PATH

VPA_QUADRANT_CN: dict[str, str] = {
    "HIGH_VOL_HIGH_BODY": "高量高实体（趋势确认）",
    "LOW_VOL_LOW_BODY": "低量低实体（正常休整）",
    "HIGH_VOL_LOW_BODY": "高量低实体（异常：吸收或派发争夺）",
    "LOW_VOL_HIGH_BODY": "低量高实体（异常：无量诱多/假突破，不追）",
    "INSUFFICIENT": "数据不足或一字板失真",
}

# 低量高实体在下跌日与上涨/平盘日方向相反，需区分文案避免大阴线被标成“无量诱多”。
VPA_LOW_VOL_HIGH_BODY_DOWN_CN = "低量高实体（异常：缩量/低量急挫，警惕无承接）"

M25_EVENT_CN: dict[str, str] = {
    "SOT_TOP_WARN": "突破幅度递减（顶部需求衰减警示）",
    "SOT_BOTTOM_WATCH": "下跌推进递减（底部抛压衰减观察）",
    "RETRACE_50_SUPPLY_WARN": "回撤超过前波50%且放量（供给扩大警示）",
    "RETRACE_HOLD_50_HEALTHY": "缩量守住前波50%上方（回撤健康）",
    "SPRING_BEST_LOW_VOL": "弹簧效应·最佳：小蜡烛低量（供应耗尽）",
    "SPRING_MODERATE_NEEDS_ST": "弹簧效应·需确认：中等放量（需等二次测试缩量）",
    "SHAKEOUT_HIGH_VOL_NEEDS_ST": "弹簧效应·强震仓：大振幅高量（必须等二次测试）",
    "BEAR_MARKET_SPRING_TRAP_WARN": "熊市弹簧陷阱警示（长期均线下方，严禁抄底）",
    "CRISIS_MGMT_EARLY_EXIT_WARN": "进场后1–3根K线危机管理（未创新高且转弱，考虑提前退出）",
    "STOPPING_VOLUME": "放量止跌（下跌末端长下影高量）",
    "SC_CANDIDATE": "恐慌抛售候选（下跌宽幅天量）",
    "ST_OK": "二次测试成功（回踩前低缩量窄幅）",
    "TOPPING_VOLUME": "放量止涨（上涨末端长上影高量）",
    "BC_CANDIDATE": "抢购高潮候选（高位宽幅天量）",
    "SOW_BREAKDOWN": "弱势信号出现（放量长阴跌破前20日支撑）",
    "LPSY_BOUNCE_WARN": "最后派发点反弹警示（弱势破位后缩量弱反弹）",
}

SPRING_CODES: tuple[str, ...] = (
    "SPRING_BEST_LOW_VOL",
    "SPRING_MODERATE_NEEDS_ST",
    "SHAKEOUT_HIGH_VOL_NEEDS_ST",
    "BEAR_MARKET_SPRING_TRAP_WARN",
)
TRADABLE_SPRING_CODES: tuple[str, ...] = (
    "SPRING_BEST_LOW_VOL",
    "SPRING_MODERATE_NEEDS_ST",
    "SHAKEOUT_HIGH_VOL_NEEDS_ST",
)
SOT_CODES: tuple[str, ...] = ("SOT_TOP_WARN", "SOT_BOTTOM_WATCH")
RETRACE_CODES: tuple[str, ...] = ("RETRACE_50_SUPPLY_WARN", "RETRACE_HOLD_50_HEALTHY")
BOTTOM_CODES: tuple[str, ...] = ("STOPPING_VOLUME", "SC_CANDIDATE", "ST_OK")
DISTRIBUTION_CODES: tuple[str, ...] = (
    "TOPPING_VOLUME",
    "BC_CANDIDATE",
    "SOW_BREAKDOWN",
    "LPSY_BOUNCE_WARN",
)
CRISIS_CODE = "CRISIS_MGMT_EARLY_EXIT_WARN"

POSITION_CN: dict[int, str] = {
    1: "位置 1（短期向上）",
    2: "位置 2（中长期向上最佳候选）",
    3: "位置 3（短期向下回避）",
    4: "位置 4（中长期向下回避）",
    5: "位置 5（中立不交易）",
}

SIDE_LABEL_CN: dict[str, str] = {
    "LEFT_SIDE_NO_BOTTOM_FISHING": "左手边（禁抄底）",
    "RIGHT_SIDE_TESTED": "右手边（已获测试线索）",
    "TREND_CONTINUATION": "趋势延续区",
    "HIGH_DISTRIBUTION_WATCH": "高位派发观察区",
}

DEADBAND_LOCATION_CN: dict[str, str] = {
    "WITHIN_BAND": "中性/无显著变化",
    "BELOW_BAND": "低于中性带下沿",
    "ABOVE_BAND": "高于中性带上沿",
    "UNKNOWN": "数据不足",
}

HOLDER_STANCE_CN: dict[str, str] = {
    "CONVERGENCE": "筹码收敛线索（户数显著减少）",
    "DIVERGENCE": "筹码发散线索（户数显著增加）",
    "NEUTRAL": "中性/无显著变化",
    "NO_PIT_DATA": "无按当时可得信息数据",
}

MARGIN_STANCE_CN: dict[str, str] = {
    "LEVERAGE_INCREASE": "融资余额显著增加",
    "LEVERAGE_DECREASE": "融资余额显著减少",
    "MIXED_OR_NEUTRAL": "中性/无显著变化或口径混合",
    "NO_PIT_DATA": "无按当时可得信息数据",
}

ETF_STANCE_CN: dict[str, str] = {
    "NET_SUBSCRIPTION": "份额显著净申购",
    "NET_REDEMPTION": "份额显著净赎回",
    "FLAT_OR_NEUTRAL": "中性/无显著变化",
    "SINGLE_SNAPSHOT_ONLY": "仅单日快照",
    "NO_DATA": "无数据",
}

_STATUS_FLAGS = dict(OUTPUT_META_V2)


# ---------------------------------------------------------------------------
# Config / small helpers
# ---------------------------------------------------------------------------
def load_config(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    with p.open("r", encoding="utf-8") as handle:
        return cast(dict[str, Any], json.load(handle))


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _sma_series(values: Sequence[float], window: int) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(values)):
        if i + 1 < window:
            out.append(None)
        else:
            out.append(sum(values[i - window + 1 : i + 1]) / window)
    return out


def _m25_event(code: str, category: str, factors: Mapping[str, Any]) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "event_code": code,
        "event_cn": M25_EVENT_CN[code],
        "category": category,
        "factors": dict(factors),
    }
    ev.update(_STATUS_FLAGS)
    return ev


def _emit_event(
    events: list[dict[str, Any]],
    iso: str,
    ev: dict[str, Any],
    _category: str,
) -> None:
    ev["date"] = iso
    events.append(ev)


def _prior_extreme_high(bars: Sequence[WyckoffBar], i: int, window: int) -> float | None:
    start = max(0, i - window)
    if start >= i:
        return None
    return max(b.high for b in bars[start:i])


# ---------------------------------------------------------------------------
# Module 4 helper: causal VAP (Volume at Price)
# ---------------------------------------------------------------------------
def compute_vap(
    bars: Sequence[WyckoffBar],
    end_index: int,
    buckets: int = 12,
    window: int = 60,
) -> dict[str, Any]:
    """Strictly causal VAP over ``bars[max(0, end-window+1) .. end]``.

    Each bar's whole volume is assigned to the bucket holding its typical
    price ``(high + low + close) / 3``.  The representative price of a bucket is
    the volume-weighted average typical price of its bars.  VAP only describes
    where trading concentrated; it is NOT active buy/sell net flow.
    """
    start = max(0, end_index - window + 1)
    seg = list(bars[start : end_index + 1])
    if not seg or buckets <= 0:
        return {
            "window_days": 0,
            "buckets": max(0, buckets),
            "nodes": [],
            "low_hfq": None,
            "high_hfq": None,
            "total_volume": 0.0,
            "start_date": None,
            "end_date": None,
            "representative_basis": "VOLUME_WEIGHTED_TYPICAL_PRICE",
        }
    lo = min(b.low for b in seg)
    hi = max(b.high for b in seg)
    vol = [0.0] * buckets
    wsum = [0.0] * buckets
    span = hi - lo
    total = 0.0
    for b in seg:
        tp = (b.high + b.low + b.close) / 3.0
        if span <= 1e-12:
            idx = 0
        else:
            idx = int((tp - lo) / span * buckets)
            if idx < 0:
                idx = 0
            elif idx >= buckets:
                idx = buckets - 1
        vol[idx] += b.volume
        wsum[idx] += b.volume * tp
        total += b.volume
    width = span / buckets if span > 1e-12 else 0.0
    nodes: list[dict[str, Any]] = []
    for k in range(buckets):
        lower = lo + width * k
        upper = lo + width * (k + 1)
        rep = wsum[k] / vol[k] if vol[k] > 1e-12 else (lower + upper) / 2.0
        nodes.append(
            {
                "bucket": k,
                "lower_edge_hfq": lower,
                "upper_edge_hfq": upper,
                "price_hfq": rep,
                "volume": vol[k],
                "vol_share": (vol[k] / total) if total > 1e-12 else None,
            }
        )
    return {
        "window_days": len(seg),
        "buckets": buckets,
        "nodes": nodes,
        "low_hfq": lo,
        "high_hfq": hi,
        "total_volume": total,
        "start_date": seg[0].trade_date.isoformat(),
        "end_date": seg[-1].trade_date.isoformat(),
        "representative_basis": "VOLUME_WEIGHTED_TYPICAL_PRICE",
    }


def _select_hvn_nodes(
    vap: Mapping[str, Any], close_hfq: float
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    below = [
        n
        for n in vap.get("nodes", [])
        if n["volume"] > 1e-12 and n["price_hfq"] < close_hfq - 1e-12
    ]
    above = [
        n
        for n in vap.get("nodes", [])
        if n["volume"] > 1e-12 and n["price_hfq"] > close_hfq + 1e-12
    ]
    support = max(below, key=lambda n: n["volume"]) if below else None
    resistance = max(above, key=lambda n: n["volume"]) if above else None
    return support, resistance


def _hvn_summary(
    node: Mapping[str, Any] | None,
    ratio: float | None,
    ratio_date: str | None,
) -> dict[str, Any]:
    if node is None:
        return {
            "available": False,
            "price_hfq": None,
            "price_raw": None,
            "volume": None,
            "vol_share": None,
            "bucket": None,
            "raw_status": "NO_NODE",
            "raw_ratio_date": ratio_date,
        }
    price_raw = None
    raw_status = "RAW_RATIO_MISSING"
    if ratio is not None and ratio > 0:
        price_raw = float(node["price_hfq"]) * ratio
        raw_status = "CONVERTED_SAME_DAY_RAW_OVER_HFQ"
    return {
        "available": True,
        "price_hfq": float(node["price_hfq"]),
        "price_raw": price_raw,
        "volume": float(node["volume"]),
        "vol_share": node.get("vol_share"),
        "bucket": node.get("bucket"),
        "raw_status": raw_status,
        "raw_ratio_date": ratio_date,
    }


# ---------------------------------------------------------------------------
# Module 7 helpers: hard-supply deadband
# ---------------------------------------------------------------------------
def classify_deadband(value_pct: float | None, band: Mapping[str, Any]) -> dict[str, Any]:
    lo = float(band["lower"])
    hi = float(band["upper"])
    if value_pct is None or not math.isfinite(float(value_pct)):
        return {
            "value_pct": None,
            "lower": lo,
            "upper": hi,
            "location": "UNKNOWN",
            "within_deadband": None,
            "label": DEADBAND_LOCATION_CN["UNKNOWN"],
        }
    v = float(value_pct)
    if v < lo:
        loc = "BELOW_BAND"
    elif v > hi:
        loc = "ABOVE_BAND"
    else:
        loc = "WITHIN_BAND"
    return {
        "value_pct": v,
        "lower": lo,
        "upper": hi,
        "location": loc,
        "within_deadband": loc == "WITHIN_BAND",
        "label": DEADBAND_LOCATION_CN[loc],
    }


def holder_deadband(
    holder_summary: Mapping[str, Any] | None, config: Mapping[str, Any]
) -> dict[str, Any]:
    band = config["deadband"]["holder_change_ratio_pct"]
    neutral = str(config["deadband"].get("neutral_label", "中性/无显著变化"))
    out: dict[str, Any] = dict(holder_summary or {})
    latest = out.get("latest") if isinstance(out.get("latest"), Mapping) else None
    ratio = latest.get("holder_num_ratio") if latest else None
    db = classify_deadband(ratio, band)
    db["neutral_label"] = neutral
    if out.get("status") != "PIT_VISIBLE" or latest is None:
        out.update(
            {
                "stance": "NO_PIT_DATA",
                "score": 0,
                "deadband": db,
                "stance_label_cn": HOLDER_STANCE_CN["NO_PIT_DATA"],
            }
        )
        return out
    loc = db["location"]
    if loc == "BELOW_BAND":
        stance, score = "CONVERGENCE", 1
    elif loc == "ABOVE_BAND":
        stance, score = "DIVERGENCE", -1
    else:
        stance, score = "NEUTRAL", 0
    label = neutral if stance == "NEUTRAL" else HOLDER_STANCE_CN[stance]
    out.update({"stance": stance, "score": score, "deadband": db, "stance_label_cn": label})
    return out


def margin_deadband(
    margin_summary: Mapping[str, Any] | None, config: Mapping[str, Any]
) -> dict[str, Any]:
    band = config["deadband"]["margin_balance_change_5d_pct"]
    neutral = str(config["deadband"].get("neutral_label", "中性/无显著变化"))
    out: dict[str, Any] = dict(margin_summary or {})
    if out.get("status") != "PIT_VISIBLE":
        db = classify_deadband(None, band)
        db["neutral_label"] = neutral
        out.update(
            {
                "stance": "NO_PIT_DATA",
                "score": 0,
                "deadband": db,
                "stance_label_cn": MARGIN_STANCE_CN["NO_PIT_DATA"],
            }
        )
        return out
    change5 = (out.get("balance_changes") or {}).get("5")
    value_pct = float(change5) * 100.0 if change5 is not None else None
    db = classify_deadband(value_pct, band)
    db["neutral_label"] = neutral
    net_buy5 = (out.get("net_buys") or {}).get("5")
    if db["location"] == "WITHIN_BAND":
        stance, score = "MIXED_OR_NEUTRAL", 0
        label = neutral
    elif db["location"] == "ABOVE_BAND" and net_buy5 is not None and net_buy5 > 0:
        stance, score = "LEVERAGE_INCREASE", 1
        label = MARGIN_STANCE_CN[stance]
    elif db["location"] == "BELOW_BAND" and net_buy5 is not None and net_buy5 < 0:
        stance, score = "LEVERAGE_DECREASE", -1
        label = MARGIN_STANCE_CN[stance]
    else:
        stance, score = "MIXED_OR_NEUTRAL", 0
        label = neutral if db["location"] == "WITHIN_BAND" else MARGIN_STANCE_CN[stance]
    out.update(
        {
            "stance": stance,
            "score": score,
            "deadband": db,
            "net_buy_5": net_buy5,
            "stance_label_cn": label,
        }
    )
    return out


def etf_deadband(
    etf_summary: Mapping[str, Any] | None, config: Mapping[str, Any]
) -> dict[str, Any]:
    band = config["deadband"]["etf_share_change_5d_pct"]
    neutral = str(config["deadband"].get("neutral_label", "中性/无显著变化"))
    short_w = int(config["deadband"].get("etf_short_flow_window_days", 3))
    out: dict[str, Any] = dict(etf_summary or {})
    status = out.get("status")
    short_w_key = str(short_w)
    if status != "DAILY_SERIES":
        db = classify_deadband(None, band)
        db["neutral_label"] = neutral
        stance = str(out.get("stance") or status or "NO_DATA")
        out.update(
            {
                "stance": stance,
                "score": 0,
                "deadband": db,
                "stance_label_cn": ETF_STANCE_CN.get(stance, "暂无可比数据"),
                "short_term": {
                    "window_days": short_w,
                    "change_pct": None,
                    "change_ratio": None,
                    "flow_proxy_cny": None,
                    "deadband": classify_deadband(None, band),
                    "direction": "UNKNOWN",
                    "turning": False,
                    "label": "短期流向数据不足",
                },
            }
        )
        return out
    change5 = (out.get("changes_pct") or {}).get("5")
    value_pct = float(change5) * 100.0 if change5 is not None else None
    db = classify_deadband(value_pct, band)
    db["neutral_label"] = neutral
    if db["location"] == "ABOVE_BAND":
        stance, score = "NET_SUBSCRIPTION", 1
        label = ETF_STANCE_CN[stance]
    elif db["location"] == "BELOW_BAND":
        stance, score = "NET_REDEMPTION", -1
        label = ETF_STANCE_CN[stance]
    else:
        stance, score = "FLAT_OR_NEUTRAL", 0
        label = neutral
    change3 = (out.get("changes_pct") or {}).get(short_w_key)
    change3_pct = float(change3) * 100.0 if change3 is not None else None
    db3 = classify_deadband(change3_pct, band)
    db3["neutral_label"] = neutral
    flow3 = (out.get("flow_proxy_cny") or {}).get(short_w_key)
    if db3["location"] == "ABOVE_BAND":
        sd = "SHORT_TERM_NET_SUBSCRIPTION"
        short_label = "近" + str(short_w) + "日短期净申购"
    elif db3["location"] == "BELOW_BAND":
        sd = "SHORT_TERM_NET_REDEMPTION"
        short_label = "近" + str(short_w) + "日短期净赎回"
    elif db3["location"] == "WITHIN_BAND":
        sd = "SHORT_TERM_FLAT"
        short_label = "近" + str(short_w) + "日中性/无显著变化"
    else:
        sd = "UNKNOWN"
        short_label = "短期流向数据不足"
    turning = bool(
        (db["location"] == "ABOVE_BAND" and db3["location"] == "BELOW_BAND")
        or (db["location"] == "BELOW_BAND" and db3["location"] == "ABOVE_BAND")
    )
    if turning:
        short_label += "（与5日方向相反，拐点线索）"
    out.update(
        {
            "stance": stance,
            "score": score,
            "deadband": db,
            "stance_label_cn": label,
            "short_term": {
                "window_days": short_w,
                "change_pct": change3_pct,
                "change_ratio": float(change3) if change3 is not None else None,
                "flow_proxy_cny": flow3,
                "deadband": db3,
                "direction": sd,
                "turning": turning,
                "label": short_label,
            },
        }
    )
    return out


# ---------------------------------------------------------------------------
# Module 6: 3:1 reward/risk + 1% risk-budget position sizing (raw basis)
# ---------------------------------------------------------------------------
def _round_step_for(price: float) -> float:
    if price >= 10.0:
        return 1.0
    if price >= 1.0:
        return 0.1
    return 0.01


def _avoid_round_number(stop: float, tolerance: float) -> tuple[float, bool]:
    """Shift a candidate stop away from round-number levels (e.g. 20.00)."""
    adjusted = stop
    adjusted_flag = False
    for _ in range(8):
        step = _round_step_for(adjusted)
        level = round(adjusted / step) * step
        if level > 0 and abs(adjusted - level) / adjusted <= tolerance:
            adjusted = adjusted * (1.0 - 0.005)
            adjusted_flag = True
        else:
            break
    return adjusted, adjusted_flag


def _validate_account_equity(account_equity_yuan: float | None) -> float | None:
    """Validate an optional custom research account equity (finite positive yuan)."""
    if account_equity_yuan is None:
        return None
    if isinstance(account_equity_yuan, bool) or not isinstance(account_equity_yuan, int | float):
        raise ValueError("account_equity_yuan must be a finite positive number")
    value = float(account_equity_yuan)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("account_equity_yuan must be a finite positive number")
    return value


def _build_sizing(
    *,
    entry: float,
    stop: float,
    capital: float,
    risk_cfg: Mapping[str, Any],
    share_unit: str,
    account_equity_source: str,
) -> dict[str, Any]:
    """Build the 1% risk ruler + 20% initial / 90% total cap sizing block."""
    risk_pct = float(risk_cfg["risk_per_trade_pct"])
    lot = int(risk_cfg["lot_size"])
    risk_amount = capital * risk_pct / 100.0
    per_share_risk = entry - stop
    risk_shares_lot: int | None = None
    if per_share_risk > 0 and entry > 0:
        risk_shares = risk_amount / per_share_risk
        risk_shares_lot = int(math.floor(risk_shares / lot) * lot)
    initial_cap_amount = capital * float(risk_cfg["initial_position_max_pct"]) / 100.0
    total_cap_amount = capital * float(risk_cfg["total_position_max_pct"]) / 100.0
    initial_cap_shares = int(math.floor(initial_cap_amount / entry / lot) * lot) if entry > 0 else 0
    total_cap_shares = int(math.floor(total_cap_amount / entry / lot) * lot) if entry > 0 else 0
    pool: list[tuple[str, int]] = []
    if risk_shares_lot is not None:
        pool.append(("RISK_RULER_1PCT", risk_shares_lot))
    pool.append(("INITIAL_POSITION_CAP_20PCT", initial_cap_shares))
    pool.append(("TOTAL_POSITION_CAP_90PCT", total_cap_shares))
    binding, recommended = min(pool, key=lambda x: x[1]) if pool else (None, 0)
    if recommended <= 0:
        binding = "ZERO_LOT"
    position_value = recommended * entry
    return {
        "total_capital_cny": capital,
        "account_equity_yuan": capital,
        "account_equity_source": account_equity_source,
        "risk_per_trade_pct": risk_pct,
        "risk_amount_cny": risk_amount,
        "per_share_risk_raw": per_share_risk,
        "risk_ruler_shares_raw": (risk_amount / per_share_risk) if per_share_risk > 0 else None,
        "risk_ruler_shares_lot": risk_shares_lot,
        "initial_position_cap_pct": float(risk_cfg["initial_position_max_pct"]),
        "initial_cap_amount_cny": initial_cap_amount,
        "initial_cap_shares_lot": initial_cap_shares,
        "total_position_cap_pct": float(risk_cfg["total_position_max_pct"]),
        "total_cap_amount_cny": total_cap_amount,
        "total_cap_shares_lot": total_cap_shares,
        "lot_size": lot,
        "recommended_shares_lot": recommended,
        "share_unit": share_unit,
        "share_unit_note": "均为按 100 股/份整手向下取整后的总股数/总份数，严禁当作“手”数。",
        "binding_constraint": binding,
        "position_value_cny": position_value,
        "position_pct_of_capital": (position_value / capital * 100.0) if capital > 0 else None,
        "risk_at_recommended_cny": recommended * per_share_risk,
        "teaching_only_label": risk_cfg["teaching_only_label"],
        "ruler_note": risk_cfg["ruler_note"],
    }


def recompute_risk_sizing(
    risk_block: Mapping[str, Any],
    account_equity_yuan: float,
) -> dict[str, Any]:
    """Rescale an existing risk block's sizing for a custom research equity.

    Only the 1% risk budget and the 20% initial / 90% total position caps are
    rescaled; stop/target/reward-risk levels are unchanged.  100-share/unit
    flooring and the stock ``股`` / ETF ``份`` unit distinction are preserved.
    """
    equity = _validate_account_equity(account_equity_yuan)
    assert equity is not None
    entry_raw = risk_block.get("entry_reference_raw")
    stop_raw = risk_block.get("stop_raw")
    sizing_raw = risk_block.get("sizing")
    if (
        isinstance(entry_raw, bool)
        or not isinstance(entry_raw, int | float)
        or isinstance(stop_raw, bool)
        or not isinstance(stop_raw, int | float)
        or not isinstance(sizing_raw, Mapping)
    ):
        raise ValueError("risk_block is missing entry/stop/sizing for equity rescaling")
    sizing = cast(Mapping[str, Any], sizing_raw)
    risk_cfg: dict[str, Any] = {
        "risk_per_trade_pct": float(sizing.get("risk_per_trade_pct", 1.0)),
        "lot_size": int(sizing.get("lot_size", 100)),
        "initial_position_max_pct": float(sizing.get("initial_position_cap_pct", 20.0)),
        "total_position_max_pct": float(sizing.get("total_position_cap_pct", 90.0)),
        "teaching_only_label": str(sizing.get("teaching_only_label", "教学试算·非实盘指令")),
        "ruler_note": str(sizing.get("ruler_note", "")),
    }
    share_unit = str(sizing.get("share_unit") or risk_block.get("share_unit") or "股")
    return _build_sizing(
        entry=float(entry_raw),
        stop=float(stop_raw),
        capital=equity,
        risk_cfg=risk_cfg,
        share_unit=share_unit,
        account_equity_source="CALLER_ACCOUNT_EQUITY",
    )


def compute_risk_block(
    *,
    entry_raw: float | None,
    raw_ratio: float | None,
    support_hvn_raw: float | None,
    prior_low_20_raw: float | None,
    resistance_hvn_raw: float | None,
    prior_high_60_raw: float | None,
    is_new_high_60: bool,
    has_60d_window: bool,
    config: Mapping[str, Any],
    asset_kind: str = "STOCK",
    account_equity_yuan: float | None = None,
) -> dict[str, Any]:
    """Candidate stop / target / reward-risk / sizing in unadjusted (看盘) prices.

    Teaching simulation only: never a live order.  A 1% risk-budget share count
    is only a reference ruler and is always combined with the existing 20%
    initial-position / 90% total-position caps by taking the most conservative
    value.  ``account_equity_yuan`` optionally overrides the research account
    equity (default: ``config["risk"]["total_capital_cny"]`` = 100,000 yuan).
    """
    custom_equity = _validate_account_equity(account_equity_yuan)
    risk_cfg = config["risk"]
    share_unit = "份" if asset_kind == "ETF" else "股"
    result: dict[str, Any] = {
        "status": "OK",
        "reason_cn": None,
        "teaching_only_label": risk_cfg["teaching_only_label"],
        "ruler_note": risk_cfg["ruler_note"],
        "price_basis": "IDEA009_RAW_CLOSE_UNADJUSTED_VIEW",
        "entry_reference_raw": entry_raw,
        "raw_hfq_ratio": raw_ratio,
        "support_candidates": [],
        "support_source": None,
        "support_price_raw": None,
        "stop_raw": None,
        "stop_adjusted_for_round_number": False,
        "target_candidates": [],
        "target_source": None,
        "target_raw": None,
        "target_status": None,
        "target_label": None,
        "reward_risk_ratio": None,
        "meets_reward_risk_3to1": None,
        "reward_risk_min": float(risk_cfg["reward_risk_min"]),
        "share_unit": share_unit,
        "sizing": None,
    }
    if entry_raw is None or raw_ratio is None or raw_ratio <= 0:
        result["status"] = "RAW_PRICE_MISSING"
        result["reason_cn"] = "缺少同日未复权收盘价或后复权比值，未生成止损/目标/仓位试算。"
        return result
    entry = float(entry_raw)
    candidates: list[tuple[str, float]] = []
    if support_hvn_raw is not None and support_hvn_raw < entry:
        candidates.append(("SUPPORT_HVN", float(support_hvn_raw)))
    if prior_low_20_raw is not None and prior_low_20_raw < entry:
        candidates.append(("PRIOR_20D_SUPPORT", float(prior_low_20_raw)))
    result["support_candidates"] = [{"source": src, "price_raw": val} for src, val in candidates]
    if not candidates:
        result["status"] = "NO_SUPPORT_BELOW_PRICE"
        result["reason_cn"] = "当前价下方缺少支撑高量节点与前20日支撑参考，未生成止损与仓位试算。"
        return result
    support_source, support_price = max(candidates, key=lambda x: x[1])
    result["support_source"] = support_source
    result["support_price_raw"] = support_price
    offset_pct = float(risk_cfg["stop_offset_pct"])
    raw_stop = support_price * (1.0 - offset_pct / 100.0)
    stop, adjusted = _avoid_round_number(raw_stop, float(risk_cfg["round_number_tolerance"]))
    if stop >= entry:
        result["status"] = "STOP_NOT_BELOW_ENTRY"
        result["reason_cn"] = "止损位未能低于当前参考价，未生成仓位试算。"
        return result
    result["stop_raw"] = stop
    result["stop_adjusted_for_round_number"] = adjusted
    if is_new_high_60:
        result["target_status"] = "NEW_HIGH_NO_UPPER_HVN"
        result["target_label"] = risk_cfg["no_upper_hvn_new_high_label"]
    else:
        targets: list[tuple[str, float]] = []
        if resistance_hvn_raw is not None and resistance_hvn_raw > entry:
            targets.append(("RESISTANCE_HVN", float(resistance_hvn_raw)))
        if prior_high_60_raw is not None and prior_high_60_raw > entry:
            targets.append(("PRIOR_60D_HIGH", float(prior_high_60_raw)))
        result["target_candidates"] = [{"source": src, "price_raw": val} for src, val in targets]
        if targets:
            t_src, t_val = min(targets, key=lambda x: x[1])
            result["target_status"] = "OK"
            result["target_source"] = t_src
            result["target_raw"] = t_val
            if t_src == "RESISTANCE_HVN":
                result["target_label"] = "上方最近阻力参考位（阻力高量节点）"
            else:
                result["target_label"] = "上方最近阻力参考位（前60日高点）"
        else:
            result["target_status"] = "NO_UPPER_RESISTANCE"
            result["target_label"] = (
                risk_cfg["no_upper_hvn_new_high_label"]
                if has_60d_window
                else "历史窗口不足60日且上方无历史高量节点阻挡（改用移动止损跟踪）"
            )
    if result["target_raw"] is not None:
        per_share_r = entry - stop
        rr = (result["target_raw"] - entry) / per_share_r if per_share_r > 0 else None
        result["reward_risk_ratio"] = rr
        result["meets_reward_risk_3to1"] = (
            bool(rr >= float(risk_cfg["reward_risk_min"])) if rr is not None else None
        )
    capital = custom_equity if custom_equity is not None else float(risk_cfg["total_capital_cny"])
    equity_source = (
        "CALLER_ACCOUNT_EQUITY" if custom_equity is not None else "CONFIG_DEFAULT_TOTAL_CAPITAL"
    )
    result["sizing"] = _build_sizing(
        entry=entry,
        stop=stop,
        capital=capital,
        risk_cfg=risk_cfg,
        share_unit=share_unit,
        account_equity_source=equity_source,
    )
    return result


# ---------------------------------------------------------------------------
# Module 5: Wyckoff five-position classification
# ---------------------------------------------------------------------------
def _classify_position(
    *,
    bar_count: int,
    close: float,
    ma20: float | None,
    ma60: float | None,
    ma20_prev5: float | None,
    prev_close_5: float | None,
    wave_dir: str | None,
    state: str | None,
    vpa_code: str,
    risk_flags: Sequence[str],
    left_side: bool,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    min_bars = int(config.get("position_sheet", {}).get("min_bars", 40))
    if bar_count < min_bars or ma20 is None or ma60 is None:
        pos = 5
        return {
            "position": pos,
            "label": POSITION_CN[pos],
            "reason": "历史数据不足或均线未生成，按位置 5 中立不交易处理。",
            "inputs": {
                "long_bull": None,
                "long_bear": None,
                "short_state": "UNKNOWN",
                "demand_confirm": None,
                "slope_up": None,
                "risk_flags": list(risk_flags),
                "left_side": left_side,
            },
        }
    long_bull = bool(close > ma60 and ma20 > ma60)
    long_bear = bool(close < ma60 and ma20 < ma60)
    if wave_dir == "UP" and close > ma20:
        short_state = "UP"
    elif wave_dir == "DOWN" and close < ma20:
        short_state = "DOWN"
    elif close > ma20 and prev_close_5 is not None and close > prev_close_5:
        short_state = "UP"
    elif close < ma20 and prev_close_5 is not None and close < prev_close_5:
        short_state = "DOWN"
    else:
        short_state = "NEUTRAL"
    demand_confirm = bool(
        state in {"DEMAND_DOMINANT", "ABSORPTION_WATCH"} or vpa_code == "HIGH_VOL_HIGH_BODY"
    )
    slope_up = bool(ma20_prev5 is not None and ma20 > ma20_prev5)
    flags = sorted(set(risk_flags))
    inputs = {
        "long_bull": long_bull,
        "long_bear": long_bear,
        "short_state": short_state,
        "demand_confirm": demand_confirm,
        "slope_up": slope_up,
        "risk_flags": flags,
        "left_side": left_side,
    }
    if long_bear:
        pos = 4
        reason = "价格与20日均线均在60日均线下方，长期向下回避，左手边不抄底。"
    elif long_bull:
        if short_state == "UP":
            if demand_confirm and slope_up and not flags and not left_side:
                pos = 2
                reason = (
                    "长期向上、短期向上、量价确认且无顶部衰减/派发警示，列为中长期向上最佳候选。"
                )
            else:
                bits: list[str] = []
                if not demand_confirm:
                    bits.append("量价确认不足")
                if not slope_up:
                    bits.append("20日均线走平或下弯")
                if flags:
                    bits.append(
                        "存在顶部衰减或供给警示："
                        + "、".join(M25_EVENT_CN.get(c, c) for c in flags)
                    )
                if left_side:
                    bits.append("处于左手边禁抄底区")
                if not bits:
                    bits.append("确认条件未完全满足")
                pos = 1
                reason = "长期向上、短期向上，但" + "；".join(bits) + "，仅列短期向上观察。"
        elif short_state == "DOWN":
            pos = 3
            reason = "长期仍向上，但短期转弱（跌回20日均线下方或波浪向下），短期回避。"
        else:
            pos = 5
            reason = "长期向上但短期方向不明，中立不交易。"
    else:
        if short_state == "UP":
            pos = 1
            reason = "长期均线尚未多头排列，短期向上，仅作短期反弹观察。"
        elif short_state == "DOWN":
            pos = 3
            reason = "长期方向未明而短期向下，回避。"
        else:
            pos = 5
            reason = "长短期均线交错、方向不明，中立不交易。"
    return {"position": pos, "label": POSITION_CN[pos], "reason": reason, "inputs": inputs}


def apply_hard_supply_overlay(
    position_block: Mapping[str, Any],
    hard_ctx: Mapping[str, Any] | None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Conserve only: hard-supply lean after deadband can downgrade position 2 to 1."""
    out: dict[str, Any] = json.loads(json.dumps(dict(position_block)))
    if not hard_ctx:
        out["hard_supply_overlay"] = None
        return out
    direction = str(hard_ctx.get("direction") or "UNKNOWN")
    overlay = {
        "direction": direction,
        "summary_cn": hard_ctx.get("summary_cn", ""),
        "applied": False,
        "effect_cn": "未改变五位置结果。",
    }
    if out.get("position") == 2 and direction == "SUPPLY":
        out["position"] = 1
        out["label"] = POSITION_CN[1]
        out["reason"] = (
            str(out.get("reason", "")) + " 硬供需中性带过滤后仍偏供给，最佳候选降级为短期向上观察。"
        )
        overlay["applied"] = True
        overlay["effect_cn"] = "位置 2 降级为位置 1。"
    elif out.get("position") == 2 and direction == "NEUTRAL":
        out["reason"] = str(out.get("reason", "")) + " 硬供需位于中性带内，不额外加减分。"
        overlay["effect_cn"] = "硬供需位于中性带内，不额外加减分。"
    elif out.get("position") == 2 and direction == "DEMAND":
        out["reason"] = (
            str(out.get("reason", "")) + " 硬供需中性带过滤后偏需求，与量价同向，维持位置 2。"
        )
        overlay["effect_cn"] = "硬供需与量价同向，维持位置 2。"
    out["hard_supply_overlay"] = overlay
    return out


# ---------------------------------------------------------------------------
# Hypotheses (always at least two coexisting)
# ---------------------------------------------------------------------------
def _build_hypotheses(latest: Mapping[str, Any]) -> list[dict[str, Any]]:
    pos = latest["position"]
    side = latest["side_label"]
    vpa_label = latest["vpa"]["label"]
    hard = latest.get("hard_supply_overlay") or {}
    hard_text = hard.get("summary_cn") or "硬供需未接入或位于中性带内"

    def _hyp(
        hid: str,
        label: str,
        statement: str,
        support: list[str],
        counter: list[str],
        disc: list[str],
        fals: list[str],
    ) -> dict[str, Any]:
        assert_no_unsourced_actor_claims(statement)
        assert_no_unsourced_actor_claims(label)
        return {
            "hypothesis_id": hid,
            "label": label,
            "statement": statement,
            "coexistence_relation": "COEXIST",
            "support_candidates": support,
            "counter_candidates": counter,
            "discriminating_evidence": disc,
            "falsifiers": fals,
            "review_dates": [],
            "review_dates_status": "NOT_YET_OBSERVED",
            "review_horizons_trading_days": [5, 10, 20],
            "actor_identity_status": "UNIDENTIFIED",
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "param_status": "V2_BOOKS_CANDIDATE_UNCALIBRATED",
            "live_execution_blocked": True,
            "broker_connected": False,
        }

    return [
        _hyp(
            "M25-STRUCTURE-CONTINUATION",
            "趋势延续假设",
            "若当前价格结构、量价确认与位置表线索继续按原方向确认，趋势可能延续；"
            "该假设与反向假设共存，需后续 5/10/20 个交易日检验。",
            [
                f"五位置：{pos['label']}",
                f"位置表标签：{SIDE_LABEL_CN.get(side, side)}",
                f"当日量价象限：{vpa_label}",
                f"硬供需交叉：{hard_text}",
            ],
            ["单日量价信号不能替代多周期确认", "阈值均为 V2 候选未校准参数"],
            ["后续是否出现缩量回踩且守住关键支撑", "是否形成更高高点并伴随量能确认"],
            ["放量跌破关键支撑", "出现 1–3 根 K 线危机管理预警后未能修复"],
        ),
        _hyp(
            "M25-WEAKNESS-OR-RANGE",
            "转弱或区间震荡假设",
            "当前结构也可能只是区间内波动或转弱前兆；若出现放量破位、突破幅度递减或反弹缩量，原有方向可能失效。",
            [
                f"位置表标签：{SIDE_LABEL_CN.get(side, side)}",
                "威科夫五位置允许从 1/2 向 3/4 切换，位置表需每日更新",
                "量价异常（高量低实体或低量高实体）可能是争夺而非确认",
            ],
            ["趋势背景与长短期均线仍可能支持原方向", "硬供需与量价可能来自不同口径或时滞"],
            ["是否出现放量长阴跌破前20日支撑", "反弹是否缩量且无法收复失地"],
            ["后续持续放量创出新高并保持关键支撑上方", "缩量二次测试成功且高点不断抬高"],
        ),
    ]


# ---------------------------------------------------------------------------
# Main strictly causal analysis
# ---------------------------------------------------------------------------
def analyze_m25(
    bars: Sequence[WyckoffBar],
    config: Mapping[str, Any] | None = None,
    *,
    raw_close_by_date: Mapping[str, float] | None = None,
    raw_hfq_ratio_by_date: Mapping[str, float] | None = None,
    symbol: str | None = None,
    name: str | None = None,
    asset_kind: str = "STOCK",
    as_of: date | None = None,
    config_ref: str | None = None,
    wyckoff_config_data: Mapping[str, Any] | None = None,
    hard_supply_context: Mapping[str, Any] | None = None,
    account_equity_yuan: float | None = None,
) -> dict[str, Any]:
    """Run all 7 M2.5 modules with strict prefix invariance.

    ``as_of`` truncates input bars before any computation.  ``raw_close_by_date``
    is only used to convert HFQ high-volume nodes and risk levels into the
    user's unadjusted (看盘) price basis using the same-day raw/hfq ratio.
    Callers that already hold the same-day ``raw/hfq`` ratio may pass
    ``raw_hfq_ratio_by_date`` instead; ``raw_close_by_date`` takes precedence
    when both are supplied.  ``account_equity_yuan`` optionally overrides the
    research account equity for the 1% risk ruler (default: config 100,000 yuan).
    """
    custom_equity = _validate_account_equity(account_equity_yuan)
    if config is None:
        config = load_config()
    if not bars:
        raise ValueError("at least one bar is required")
    used_bars = [b for b in bars if as_of is None or b.trade_date <= as_of]
    if not used_bars:
        raise ValueError("no bars at or before as_of")
    dates = [b.trade_date for b in used_bars]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        raise ValueError("bars must be sorted by unique trade_date")
    for b in used_bars:
        if b.price_basis not in {"HFQ", "HFQ_FALLBACK_TO_DAY_RATIO_1"}:
            raise ValueError("HFQ price basis is required")

    n = len(used_bars)
    eps = float(config.get("numeric_epsilon", 1e-12))
    cfg_w = config["windows"]
    cfg_vp = config["volume_price"]
    cfg_vpa = config["vpa"]
    cfg_spring = config["spring"]
    cfg_crisis = config["crisis"]
    cfg_sot = config["sot"]
    cfg_r50 = config["retrace_50"]
    cfg_vap = config["vap"]

    wyckoff_data: Mapping[str, Any]
    if wyckoff_config_data is None:
        with DEFAULT_WYCKOFF_CONFIG_PATH.open("r", encoding="utf-8") as handle:
            wyckoff_data = cast(Mapping[str, Any], json.load(handle))
    else:
        wyckoff_data = wyckoff_config_data
    wcfg = WyckoffConfig.from_dict(wyckoff_data)
    wres = wyckoff_analyze(
        used_bars,
        wcfg,
        symbol=symbol,
        name=name,
        asset_kind=asset_kind,
        config_ref="configs/v1_wyckoff_supply_rules.json",
        series_metadata={"source": "idea008_m25", "price_basis": "HFQ"},
    )
    wdaily = wres["daily"]
    frozen_waves: list[dict[str, Any]] = list(wres.get("waves_frozen") or [])

    closes = [b.close for b in used_bars]
    ma_short = int(cfg_w.get("ma_short", 20))
    ma_long = int(cfg_w.get("ma_long", 60))
    ma20_series = _sma_series(closes, ma_short)
    ma60_series = _sma_series(closes, ma_long)
    slope_lb = int(config.get("position_sheet", {}).get("slope_lookback_days", 5))
    prior_high_window = int(cfg_w.get("prior_high_window", 60))
    vap_window = int(cfg_vap.get("window", cfg_w.get("vap_window", 60)))
    vap_buckets = int(cfg_vap.get("buckets", cfg_w.get("vap_buckets", 12)))
    crisis_window = int(cfg_crisis.get("window_days", cfg_w.get("crisis_window_days", 3)))
    lpsy_window = int(cfg_w.get("lpsy_window_days", 10))
    st_lookback = int(cfg_w.get("st_lookback_days", 30))
    ar_window = int(cfg_w.get("ar_window_days", 15))
    recent_lb = int(cfg_w.get("recent_events_lookback_days", 5))
    right_side_lb = int(cfg_w.get("right_side_st_lookback_days", 30))
    dist_lb = int(cfg_w.get("recent_distribution_lookback_days", 5))

    # ---- SOT signals derived from causally-confirmed frozen waves ----
    sot_events_by_idx: dict[int, list[dict[str, Any]]] = {}
    sot_pairs: list[dict[str, Any]] = []
    last_by_dir: dict[str, dict[str, Any]] = {}
    ratio_max = float(cfg_sot.get("current_advance_ratio_max", 0.5))
    date_to_index = {b.trade_date.isoformat(): idx for idx, b in enumerate(used_bars)}
    for w in frozen_waves:
        direction = str(w.get("direction"))
        prev = last_by_dir.get(direction)
        c_idx = w.get("confirmed_at_index")
        if c_idx is None:
            c_idx = date_to_index.get(str(w.get("confirmed_at")))
        if prev is not None and c_idx is not None and int(c_idx) < n:
            emit_code = None
            factors: dict[str, Any] = {
                "prev_wave_id": prev.get("wave_id"),
                "current_wave_id": w.get("wave_id"),
                "prev_start_close": prev.get("start_close"),
                "prev_end_close": prev.get("end_close"),
                "current_start_close": w.get("start_close"),
                "current_end_close": w.get("end_close"),
                "ratio_threshold": ratio_max,
            }
            if direction == "UP":
                adv_prev = float(prev["end_close"]) - float(prev["start_close"])
                adv_cur = float(w["end_close"]) - float(w["start_close"])
                new_ext = float(w["end_close"]) > float(prev["end_close"]) + eps
                factors["prev_advance"] = adv_prev
                factors["current_advance"] = adv_cur
                factors["new_extreme"] = new_ext
                factors["advance_ratio"] = (adv_cur / adv_prev) if adv_prev > eps else None
                if new_ext and adv_prev > eps and adv_cur > 0 and adv_cur < ratio_max * adv_prev:
                    emit_code = "SOT_TOP_WARN"
            elif direction == "DOWN":
                drop_prev = float(prev["start_close"]) - float(prev["end_close"])
                drop_cur = float(w["start_close"]) - float(w["end_close"])
                new_ext = float(w["end_close"]) < float(prev["end_close"]) - eps
                factors["prev_drop"] = drop_prev
                factors["current_drop"] = drop_cur
                factors["new_extreme"] = new_ext
                factors["advance_ratio"] = (drop_cur / drop_prev) if drop_prev > eps else None
                if (
                    new_ext
                    and drop_prev > eps
                    and drop_cur > 0
                    and drop_cur < ratio_max * drop_prev
                ):
                    emit_code = "SOT_BOTTOM_WATCH"
            if emit_code is not None:
                ev = _m25_event(emit_code, "WAVE_STRUCTURE", factors)
                ev["date"] = used_bars[int(c_idx)].trade_date.isoformat()
                sot_events_by_idx.setdefault(int(c_idx), []).append(ev)
                sot_pairs.append({"event_code": emit_code, "date": ev["date"], "factors": factors})
        last_by_dir[direction] = w

    up_waves_confirm: list[dict[str, Any]] = []
    for w in frozen_waves:
        if w.get("direction") != "UP":
            continue
        c_idx = w.get("confirmed_at_index")
        if c_idx is None:
            c_idx = date_to_index.get(str(w.get("confirmed_at")))
        if c_idx is not None:
            up_waves_confirm.append({**w, "_confirm_idx": int(c_idx)})
    up_waves_confirm.sort(key=lambda x: x["_confirm_idx"])
    up_ptr = 0
    current_up_wave: dict[str, Any] | None = None

    bottom_anchor: dict[str, Any] | None = None
    last_st_ok_idx: int | None = None
    sow_records: list[dict[str, Any]] = []
    sc_records: list[dict[str, Any]] = []
    risk_event_log: list[tuple[int, str]] = []
    dist_event_log: list[tuple[int, str]] = []
    active_entry_signals: list[dict[str, Any]] = []

    daily: list[dict[str, Any]] = []
    all_signals: list[dict[str, Any]] = []
    position_blocks: list[dict[str, Any]] = []

    for i in range(n):
        bar = used_bars[i]
        iso = bar.trade_date.isoformat()
        d = wdaily[i]
        base = d["base"]
        structure = d["structure"]
        clv_v = base["clv"]["value"]
        rvol_v = base["rvol_20"]["value"]
        range_atr = base["range_atr_20"]["value"]
        upper_shadow = base["upper_shadow_ratio"]["value"]
        lower_shadow = base["lower_shadow_ratio"]["value"]
        prior_low_20 = structure.get("prior_low_20")
        prior_high_20 = structure.get("prior_high_20")
        box_width_pct = structure.get("box_width_pct")
        compression_streak = int(structure.get("compression_streak_days") or 0)
        state = d.get("state")
        wave_state = d.get("wave_state") or {}
        wave_dir = wave_state.get("direction")
        day_wyckoff_codes = set(d.get("event_codes") or [])
        limit_lock = bool(d.get("distorted_by_limit_lock"))
        ma20_i = ma20_series[i]
        ma60_i = ma60_series[i]
        ma20_prev5 = ma20_series[i - slope_lb] if i >= slope_lb else None
        prev_close_5 = closes[i - slope_lb] if i >= slope_lb else None
        ratio_i: float | None = None
        ratio_date = iso
        if raw_close_by_date is not None:
            raw_c = raw_close_by_date.get(iso)
            if raw_c is not None and bar.close > eps:
                ratio_i = float(raw_c) / bar.close
        elif raw_hfq_ratio_by_date is not None:
            ratio_override = raw_hfq_ratio_by_date.get(iso)
            if ratio_override is not None and ratio_override > 0:
                ratio_i = float(ratio_override)

        # ---- VAP (causal 60-day window ending today) ----
        vap = compute_vap(used_bars, i, vap_buckets, vap_window)
        sup_node, res_node = _select_hvn_nodes(vap, bar.close)
        sup_summary = _hvn_summary(sup_node, ratio_i, ratio_date)
        res_summary = _hvn_summary(res_node, ratio_i, ratio_date)

        # ---- VPA 2x2 quadrant ----
        if bar.close > bar.open:
            bar_direction = "UP"
        elif bar.close < bar.open:
            bar_direction = "DOWN"
        else:
            bar_direction = "FLAT"
        if limit_lock or rvol_v is None or abs(bar.high - bar.low) <= 1e-9:
            vpa_code = "INSUFFICIENT"
            body_ratio = None
            rvol_high = None
            high_body = None
        else:
            body_ratio = abs(bar.close - bar.open) / (bar.high - bar.low)
            rvol_high = rvol_v >= float(cfg_vpa.get("rvol_high_min", 1.0))
            high_body = body_ratio >= float(cfg_vpa.get("body_ratio_min", 0.5))
            if rvol_high and high_body:
                vpa_code = "HIGH_VOL_HIGH_BODY"
            elif (not rvol_high) and (not high_body):
                vpa_code = "LOW_VOL_LOW_BODY"
            elif rvol_high and (not high_body):
                vpa_code = "HIGH_VOL_LOW_BODY"
            else:
                vpa_code = "LOW_VOL_HIGH_BODY"
        vpa_label = (
            VPA_LOW_VOL_HIGH_BODY_DOWN_CN
            if (vpa_code == "LOW_VOL_HIGH_BODY" and bar_direction == "DOWN")
            else VPA_QUADRANT_CN[vpa_code]
        )

        events_today: list[dict[str, Any]] = []

        # ---- SOT events confirmed today ----
        for ev in sot_events_by_idx.get(i, []):
            _emit_event(events_today, iso, dict(ev), "WAVE_STRUCTURE")

        # ---- 50% principle on the last confirmed UP wave ----
        while up_ptr < len(up_waves_confirm) and up_waves_confirm[up_ptr]["_confirm_idx"] <= i:
            current_up_wave = up_waves_confirm[up_ptr]
            up_ptr += 1
        retrace_record: dict[str, Any] = {
            "status": None,
            "wave_id": None,
            "wave_end_date": None,
            "retrace_ratio": None,
            "level_50_hfq": None,
        }
        if current_up_wave is not None and int(current_up_wave.get("end_index", -1)) < i:
            w_start = float(current_up_wave["start_close"])
            w_end = float(current_up_wave["end_close"])
            adv = w_end - w_start
            if adv > eps:
                thr = float(cfg_r50.get("retrace_threshold", 0.5))
                level50 = w_end - thr * adv
                retr = (w_end - bar.close) / adv
                retrace_record.update(
                    {
                        "wave_id": current_up_wave.get("wave_id"),
                        "wave_end_date": current_up_wave.get("end_date"),
                        "retrace_ratio": retr,
                        "level_50_hfq": level50,
                    }
                )
                if (
                    retr > thr
                    and rvol_v is not None
                    and rvol_v >= float(cfg_r50.get("supply_rvol_min", 1.2))
                ):
                    retrace_record["status"] = "RETRACE_50_SUPPLY_WARN"
                    _emit_event(
                        events_today,
                        iso,
                        _m25_event(
                            "RETRACE_50_SUPPLY_WARN",
                            "WAVE_STRUCTURE",
                            {
                                "wave_id": current_up_wave.get("wave_id"),
                                "wave_end_date": current_up_wave.get("end_date"),
                                "wave_advance": adv,
                                "level_50_hfq": level50,
                                "retrace_ratio": retr,
                                "rvol": rvol_v,
                            },
                        ),
                        "WAVE_STRUCTURE",
                    )
                elif (
                    retr >= float(cfg_r50.get("hold_min_retrace", 0.25))
                    and retr <= thr
                    and bar.close > level50
                    and rvol_v is not None
                    and rvol_v <= float(cfg_r50.get("hold_rvol_max", 0.85))
                ):
                    retrace_record["status"] = "RETRACE_HOLD_50_HEALTHY"
                    _emit_event(
                        events_today,
                        iso,
                        _m25_event(
                            "RETRACE_HOLD_50_HEALTHY",
                            "WAVE_STRUCTURE",
                            {
                                "wave_id": current_up_wave.get("wave_id"),
                                "wave_end_date": current_up_wave.get("end_date"),
                                "wave_advance": adv,
                                "level_50_hfq": level50,
                                "retrace_ratio": retr,
                                "rvol": rvol_v,
                            },
                        ),
                        "WAVE_STRUCTURE",
                    )

        # ---- Spring three-tier classification + bear trap guard ----
        spring_code_today: str | None = None
        if (
            not limit_lock
            and prior_low_20 is not None
            and clv_v is not None
            and bar.low < prior_low_20
            and bar.close > prior_low_20
            and clv_v >= float(cfg_spring.get("clv_min", 0.55))
        ):
            insufficient_compression = bool(
                box_width_pct is None
                or box_width_pct > float(cfg_spring.get("bear_trap_box_width_max_pct", 0.15))
                or compression_streak < int(cfg_spring.get("bear_trap_min_compression_days", 5))
            )
            bear_trap = bool(
                ma60_i is not None
                and ma20_i is not None
                and bar.close < ma60_i
                and ma20_i < ma60_i
                and insufficient_compression
            )
            factors_sp: dict[str, Any] = {
                "prior_low_20": prior_low_20,
                "low": bar.low,
                "close": bar.close,
                "clv": clv_v,
                "rvol": rvol_v,
                "range_atr": range_atr,
                "ma20": ma20_i,
                "ma60": ma60_i,
                "box_width_pct": box_width_pct,
                "compression_streak_days": compression_streak,
                "insufficient_compression": insufficient_compression,
            }
            if bear_trap:
                spring_code_today = "BEAR_MARKET_SPRING_TRAP_WARN"
            elif rvol_v is None or range_atr is None:
                spring_code_today = "SPRING_MODERATE_NEEDS_ST"
            elif rvol_v < float(cfg_spring.get("low_vol_rvol_max", 0.85)) and range_atr <= float(
                cfg_spring.get("best_range_atr_max", 1.0)
            ):
                spring_code_today = "SPRING_BEST_LOW_VOL"
            elif rvol_v >= float(cfg_spring.get("shakeout_rvol_min", 1.5)) and range_atr >= float(
                cfg_spring.get("shakeout_range_atr_min", 1.2)
            ):
                spring_code_today = "SHAKEOUT_HIGH_VOL_NEEDS_ST"
            else:
                spring_code_today = "SPRING_MODERATE_NEEDS_ST"
            factors_sp["classification"] = spring_code_today
            _emit_event(
                events_today, iso, _m25_event(spring_code_today, "SPRING", factors_sp), "SPRING"
            )
            if spring_code_today in TRADABLE_SPRING_CODES:
                active_entry_signals.append(
                    {
                        "kind": "SPRING",
                        "code": spring_code_today,
                        "idx": i,
                        "date": iso,
                        "high": bar.high,
                        "low": bar.low,
                        "warned": False,
                    }
                )

        # ---- SOS entry signal registration (from M2A engine event stream) ----
        if "SOS_BREAKOUT" in day_wyckoff_codes:
            active_entry_signals.append(
                {
                    "kind": "SOS",
                    "code": "SOS_BREAKOUT",
                    "idx": i,
                    "date": iso,
                    "high": bar.high,
                    "low": bar.low,
                    "warned": False,
                }
            )

        # ---- 1-3 bar crisis management after Spring / SOS ----
        for sig in active_entry_signals:
            age = i - int(sig["idx"])
            if age < 1 or age > crisis_window or sig.get("warned"):
                continue
            new_high_since = any(
                used_bars[k].high > float(sig["high"]) + eps
                for k in range(int(sig["idx"]) + 1, i + 1)
            )
            bearish_vol = bool(
                bar.close < bar.open
                and rvol_v is not None
                and rvol_v >= float(cfg_crisis.get("bearish_rvol_min", 1.2))
            )
            broke_low = bool(bar.close < float(sig["low"]) - eps)
            if (not new_high_since) and (bearish_vol or broke_low):
                sig["warned"] = True
                _emit_event(
                    events_today,
                    iso,
                    _m25_event(
                        CRISIS_CODE,
                        "CRISIS",
                        {
                            "signal_kind": sig["kind"],
                            "signal_code": sig["code"],
                            "signal_date": sig["date"],
                            "signal_high": sig["high"],
                            "signal_low": sig["low"],
                            "bars_after_signal": age,
                            "new_high_since_signal": new_high_since,
                            "bearish_high_volume_bar": bearish_vol,
                            "close_below_signal_low": broke_low,
                            "rvol": rvol_v,
                        },
                    ),
                    "CRISIS",
                )

        # ---- Volume-price behaviors (bottom four / top distribution clues) ----
        prior5_low = (
            min((b.low for b in used_bars[max(0, i - 5) : i]), default=None) if i >= 1 else None
        )
        prior5_high = (
            max((b.high for b in used_bars[max(0, i - 5) : i]), default=None) if i >= 1 else None
        )
        prior10_low = (
            min((b.low for b in used_bars[max(0, i - 10) : i]), default=None) if i >= 1 else None
        )
        prior_high_60 = _prior_extreme_high(used_bars, i, prior_high_window)

        for rec in sc_records:
            age = i - int(rec["idx"])
            if 1 <= age <= ar_window:
                bounce = (
                    bar.close / float(rec["close"]) - 1.0 if float(rec["close"]) > eps else None
                )
                if bounce is not None:
                    rec["max_bounce_pct"] = max(rec.get("max_bounce_pct") or -1e9, bounce)
                    if bounce >= float(cfg_vp.get("ar_bounce_min_pct", 0.03)):
                        rec["ar_confirmed"] = True

        new_bottom_event = False
        if not limit_lock:
            if (
                i >= 5
                and lower_shadow is not None
                and rvol_v is not None
                and lower_shadow >= float(cfg_vp.get("stopping_shadow_min", 0.45))
                and rvol_v >= float(cfg_vp.get("stopping_rvol_min", 1.5))
                and prior5_low is not None
                and bar.low < prior5_low - eps
            ):
                _emit_event(
                    events_today,
                    iso,
                    _m25_event(
                        "STOPPING_VOLUME",
                        "VOLUME_PRICE",
                        {
                            "low": bar.low,
                            "close": bar.close,
                            "lower_shadow_ratio": lower_shadow,
                            "rvol": rvol_v,
                            "prior_5d_low": prior5_low,
                        },
                    ),
                    "VOLUME_PRICE",
                )
                new_bottom_event = True
            sc_lb = int(cfg_vp.get("sc_prior_low_lookback_days", 10))
            if (
                i >= sc_lb
                and rvol_v is not None
                and range_atr is not None
                and rvol_v >= float(cfg_vp.get("sc_rvol_min", 2.0))
                and range_atr >= float(cfg_vp.get("sc_range_atr_min", 1.5))
                and (
                    (
                        closes[i - sc_lb] > eps
                        and bar.close / closes[i - sc_lb] - 1.0
                        <= -float(cfg_vp.get("sc_decline_min_pct", 0.03))
                    )
                    or (prior10_low is not None and bar.low < prior10_low - eps)
                )
            ):
                _emit_event(
                    events_today,
                    iso,
                    _m25_event(
                        "SC_CANDIDATE",
                        "VOLUME_PRICE",
                        {
                            "low": bar.low,
                            "close": bar.close,
                            "high": bar.high,
                            "open": bar.open,
                            "rvol": rvol_v,
                            "range_atr": range_atr,
                            "decline_10d_pct": (
                                bar.close / closes[i - 10] - 1.0
                                if i >= 10 and closes[i - 10] > eps
                                else None
                            ),
                        },
                    ),
                    "VOLUME_PRICE",
                )
                sc_records.append(
                    {
                        "idx": i,
                        "date": iso,
                        "close": bar.close,
                        "low": bar.low,
                        "max_bounce_pct": None,
                        "ar_confirmed": False,
                    }
                )
                new_bottom_event = True
            if (
                bottom_anchor is not None
                and 1 <= i - int(bottom_anchor["idx"]) <= st_lookback
                and rvol_v is not None
                and range_atr is not None
                and rvol_v <= float(cfg_vp.get("st_rvol_max", 0.7))
                and range_atr <= float(cfg_vp.get("st_range_atr_max", 0.75))
                and abs(bar.low / float(bottom_anchor["low"]) - 1.0)
                <= float(cfg_vp.get("st_low_tolerance", 0.03))
                and bar.close > float(bottom_anchor["low"])
            ):
                _emit_event(
                    events_today,
                    iso,
                    _m25_event(
                        "ST_OK",
                        "VOLUME_PRICE",
                        {
                            "anchor_date": bottom_anchor["date"],
                            "anchor_low": bottom_anchor["low"],
                            "low": bar.low,
                            "close": bar.close,
                            "rvol": rvol_v,
                            "range_atr": range_atr,
                            "bars_since_anchor": i - int(bottom_anchor["idx"]),
                        },
                    ),
                    "VOLUME_PRICE",
                )
                last_st_ok_idx = i
            if (
                i >= 5
                and upper_shadow is not None
                and rvol_v is not None
                and upper_shadow >= float(cfg_vp.get("topping_shadow_min", 0.45))
                and rvol_v >= float(cfg_vp.get("topping_rvol_min", 1.5))
                and prior5_high is not None
                and bar.high > prior5_high + eps
            ):
                _emit_event(
                    events_today,
                    iso,
                    _m25_event(
                        "TOPPING_VOLUME",
                        "VOLUME_PRICE",
                        {
                            "high": bar.high,
                            "close": bar.close,
                            "upper_shadow_ratio": upper_shadow,
                            "rvol": rvol_v,
                            "prior_5d_high": prior5_high,
                        },
                    ),
                    "VOLUME_PRICE",
                )
            if (
                i >= prior_high_window
                and rvol_v is not None
                and range_atr is not None
                and rvol_v >= float(cfg_vp.get("bc_rvol_min", 2.0))
                and range_atr >= float(cfg_vp.get("bc_range_atr_min", 1.5))
                and prior_high_60 is not None
                and bar.high
                >= prior_high_60 * (1.0 - float(cfg_vp.get("bc_near_high_tolerance", 0.05)))
                and i >= 10
                and closes[i - 10] > eps
                and bar.close / closes[i - 10] - 1.0 >= float(cfg_vp.get("bc_up_min_pct", 0.02))
            ):
                _emit_event(
                    events_today,
                    iso,
                    _m25_event(
                        "BC_CANDIDATE",
                        "VOLUME_PRICE",
                        {
                            "high": bar.high,
                            "close": bar.close,
                            "rvol": rvol_v,
                            "range_atr": range_atr,
                            "prior_high_60": prior_high_60,
                            "up_10d_pct": bar.close / closes[i - 10] - 1.0,
                        },
                    ),
                    "VOLUME_PRICE",
                )
            if (
                prior_low_20 is not None
                and rvol_v is not None
                and i >= 1
                and bar.close < prior_low_20 - eps
                and closes[i - 1] > eps
                and (closes[i - 1] - bar.close) / closes[i - 1]
                >= float(cfg_vp.get("sow_body_min_pct", 0.02))
                and rvol_v >= float(cfg_vp.get("sow_rvol_min", 1.5))
            ):
                _emit_event(
                    events_today,
                    iso,
                    _m25_event(
                        "SOW_BREAKDOWN",
                        "VOLUME_PRICE",
                        {
                            "prior_low_20": prior_low_20,
                            "close": bar.close,
                            "prev_close": closes[i - 1],
                            "drop_pct": (closes[i - 1] - bar.close) / closes[i - 1],
                            "rvol": rvol_v,
                        },
                    ),
                    "VOLUME_PRICE",
                )
                sow_records.append({"idx": i, "date": iso, "close": bar.close})
            if (
                i >= 1
                and rvol_v is not None
                and bar.close > closes[i - 1]
                and rvol_v <= float(cfg_vp.get("lpsy_rvol_max", 0.8))
            ):
                for rec in sow_records:
                    age = i - int(rec["idx"])
                    if 1 <= age <= lpsy_window and bar.close < float(rec["close"]) - eps:
                        _emit_event(
                            events_today,
                            iso,
                            _m25_event(
                                "LPSY_BOUNCE_WARN",
                                "VOLUME_PRICE",
                                {
                                    "sow_date": rec["date"],
                                    "sow_close": rec["close"],
                                    "bounce_close": bar.close,
                                    "rvol": rvol_v,
                                    "bars_since_sow": age,
                                },
                            ),
                            "VOLUME_PRICE",
                        )
                        break

        # Update bottom anchor after ST check (today's SC / stopping anchors future tests)
        if new_bottom_event:
            anchor_lows = [
                ev["factors"]["low"]
                for ev in events_today
                if ev["event_code"] in ("STOPPING_VOLUME", "SC_CANDIDATE")
            ]
            if anchor_lows:
                bottom_anchor = {"idx": i, "date": iso, "low": min(anchor_lows)}
        if bottom_anchor is not None and bar.close < float(bottom_anchor["low"]) - eps:
            last_st_ok_idx = None

        for ev in events_today:
            code = ev["event_code"]
            if code in (
                "SOT_TOP_WARN",
                "RETRACE_50_SUPPLY_WARN",
                "BC_CANDIDATE",
                "SOW_BREAKDOWN",
                "LPSY_BOUNCE_WARN",
                "TOPPING_VOLUME",
                CRISIS_CODE,
                "BEAR_MARKET_SPRING_TRAP_WARN",
            ):
                risk_event_log.append((i, code))
            if code in ("TOPPING_VOLUME", "BC_CANDIDATE", "SOW_BREAKDOWN", "LPSY_BOUNCE_WARN"):
                dist_event_log.append((i, code))

        # ---- Side label ----
        right_side_ready = bool(
            last_st_ok_idx is not None
            and 0 <= i - last_st_ok_idx <= right_side_lb
            and bottom_anchor is not None
            and bar.close > float(bottom_anchor["low"])
        )
        left_side = bool(
            ma60_i is not None
            and ma20_i is not None
            and bar.close < ma60_i
            and ma20_i < ma60_i
            and not right_side_ready
        )
        distribution_recent = any(i - idx <= dist_lb for idx, _code in dist_event_log)
        if right_side_ready:
            side_code = "RIGHT_SIDE_TESTED"
        elif left_side:
            side_code = "LEFT_SIDE_NO_BOTTOM_FISHING"
        elif distribution_recent:
            side_code = "HIGH_DISTRIBUTION_WATCH"
        else:
            side_code = "TREND_CONTINUATION"
        side_label = SIDE_LABEL_CN[side_code]

        # ---- Five-position classification (base, hard supply applied to latest) ----
        risk_flags = sorted({code for idx, code in risk_event_log if 0 <= i - idx <= recent_lb - 1})
        pos_block = _classify_position(
            bar_count=i + 1,
            close=bar.close,
            ma20=ma20_i,
            ma60=ma60_i,
            ma20_prev5=ma20_prev5,
            prev_close_5=prev_close_5,
            wave_dir=wave_dir,
            state=state,
            vpa_code=vpa_code,
            risk_flags=risk_flags,
            left_side=left_side,
            config=config,
        )
        position_blocks.append(pos_block)

        event_codes = [ev["event_code"] for ev in events_today]
        daily.append(
            {
                "as_of": iso,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "price_basis": bar.price_basis,
                "distorted_by_limit_lock": limit_lock,
                "rvol": rvol_v,
                "range_atr": range_atr,
                "clv": clv_v,
                "upper_shadow_ratio": upper_shadow,
                "lower_shadow_ratio": lower_shadow,
                "prior_low_20": prior_low_20,
                "prior_high_20": prior_high_20,
                "prior_high_60": prior_high_60,
                "ma20": ma20_i,
                "ma60": ma60_i,
                "box_width_pct": box_width_pct,
                "compression_streak_days": compression_streak,
                "wyckoff_state": state,
                "wyckoff_state_cn": d.get("state_cn"),
                "wave_direction": wave_dir,
                "vpa": {
                    "code": vpa_code,
                    "label": vpa_label,
                    "bar_direction": bar_direction,
                    "body_ratio": body_ratio,
                    "rvol_high": rvol_high,
                    "high_body": high_body,
                },
                "events": events_today,
                "event_codes": event_codes,
                "retrace_50": retrace_record,
                "side_code": side_code,
                "side_label": side_label,
                "position": pos_block["position"],
                "position_label": pos_block["label"],
                "vap_support_hvn": sup_summary,
                "vap_resistance_hvn": res_summary,
                "raw_hfq_ratio": ratio_i,
            }
        )
        all_signals.extend(events_today)

    # ---- Latest snapshot ----
    last = used_bars[-1]
    last_iso = last.trade_date.isoformat()
    last_daily = daily[-1]
    wlatest = wdaily[-1]
    last_vap = compute_vap(used_bars, n - 1, vap_buckets, vap_window)
    last_sup_node, last_res_node = _select_hvn_nodes(last_vap, last.close)
    raw_close_t: float | None = None
    ratio_t: float | None = None
    if raw_close_by_date is not None:
        raw_c = raw_close_by_date.get(last_iso)
        if raw_c is not None:
            raw_close_t = float(raw_c)
            if last.close > eps:
                ratio_t = raw_close_t / last.close
    elif raw_hfq_ratio_by_date is not None:
        ratio_override = raw_hfq_ratio_by_date.get(last_iso)
        if ratio_override is not None and ratio_override > 0:
            ratio_t = float(ratio_override)
            raw_close_t = last.close * ratio_t
    sup_summary_t = _hvn_summary(last_sup_node, ratio_t, last_iso)
    res_summary_t = _hvn_summary(last_res_node, ratio_t, last_iso)

    prior_high_60_t = last_daily.get("prior_high_60")
    prior_low_20_t = last_daily.get("prior_low_20")
    has_60d_window = n > prior_high_window
    is_new_high_60 = bool(prior_high_60_t is not None and last.close > float(prior_high_60_t) + eps)
    prior_low_20_raw = (
        float(prior_low_20_t) * ratio_t
        if prior_low_20_t is not None and ratio_t is not None
        else None
    )
    prior_high_60_raw = (
        float(prior_high_60_t) * ratio_t
        if prior_high_60_t is not None and ratio_t is not None
        else None
    )
    risk_block = compute_risk_block(
        entry_raw=raw_close_t,
        raw_ratio=ratio_t,
        support_hvn_raw=sup_summary_t.get("price_raw"),
        prior_low_20_raw=prior_low_20_raw,
        resistance_hvn_raw=res_summary_t.get("price_raw"),
        prior_high_60_raw=prior_high_60_raw,
        is_new_high_60=is_new_high_60,
        has_60d_window=has_60d_window,
        config=config,
        asset_kind=asset_kind,
        account_equity_yuan=custom_equity,
    )

    # ---- SOT latest summary ----
    last_frozen_by_dir: dict[str, dict[str, Any] | None] = {"UP": None, "DOWN": None}
    for w in frozen_waves:
        d_ = w.get("direction")
        if d_ in last_frozen_by_dir:
            last_frozen_by_dir[d_] = w
    current_wave = wlatest.get("wave_state")
    if current_wave is None:
        current_wave = wres.get("current_wave")
    provisional_sot: bool | None = None
    provisional_sot_code: str | None = None
    if current_wave and current_wave.get("direction") in ("UP", "DOWN"):
        cdir = current_wave["direction"]
        prev = last_frozen_by_dir.get(cdir)
        if prev is not None:
            start_idx = current_wave.get("start_index")
            if start_idx is not None and 0 <= int(start_idx) < n:
                cur_start = used_bars[int(start_idx)].close
                cur_ext = float(current_wave["extreme_close"])
                if cdir == "UP":
                    adv_prev = float(prev["end_close"]) - float(prev["start_close"])
                    adv_cur = cur_ext - cur_start
                    if (
                        cur_ext > float(prev["end_close"]) + eps
                        and adv_prev > eps
                        and 0 < adv_cur < ratio_max * adv_prev
                    ):
                        provisional_sot = True
                        provisional_sot_code = "SOT_TOP_WARN"
                else:
                    drop_prev = float(prev["start_close"]) - float(prev["end_close"])
                    drop_cur = cur_start - cur_ext
                    if (
                        cur_ext < float(prev["end_close"]) - eps
                        and drop_prev > eps
                        and 0 < drop_cur < ratio_max * drop_prev
                    ):
                        provisional_sot = True
                        provisional_sot_code = "SOT_BOTTOM_WATCH"
    sot_signals_all = [s for s in all_signals if s["event_code"] in SOT_CODES]
    sot_top_signals = [s for s in sot_signals_all if s["event_code"] == "SOT_TOP_WARN"]
    sot_bottom_signals = [s for s in sot_signals_all if s["event_code"] == "SOT_BOTTOM_WATCH"]
    sot_block: dict[str, Any] = {
        "status": "SOT_TOP_WARN"
        if sot_top_signals
        else ("SOT_BOTTOM_WATCH" if sot_bottom_signals else "NO_SOT"),
        "top_warn_count": len(sot_top_signals),
        "bottom_watch_count": len(sot_bottom_signals),
        "last_top_warn": sot_top_signals[-1] if sot_top_signals else None,
        "last_bottom_watch": sot_bottom_signals[-1] if sot_bottom_signals else None,
        "provisional_current_wave_sot": provisional_sot,
        "provisional_code": provisional_sot_code,
        "pairs": sot_pairs,
        "threshold_ratio": ratio_max,
    }

    # ---- Spring / crisis / volume-price latest summaries ----
    spring_signals = [s for s in all_signals if s["event_code"] in SPRING_CODES]
    last_spring = spring_signals[-1] if spring_signals else None
    spring_block: dict[str, Any] = {
        "latest": last_spring,
        "latest_event_code": last_spring["event_code"] if last_spring else None,
        "latest_event_cn": last_spring["event_cn"] if last_spring else None,
        "latest_date": last_spring["date"] if last_spring else None,
        "today_code": last_spring["event_code"]
        if (last_spring and last_spring["date"] == last_iso)
        else None,
        "tier_counts": {
            code: sum(1 for s in spring_signals if s["event_code"] == code) for code in SPRING_CODES
        },
        "best_count": sum(1 for s in spring_signals if s["event_code"] == "SPRING_BEST_LOW_VOL"),
        "moderate_count": sum(
            1 for s in spring_signals if s["event_code"] == "SPRING_MODERATE_NEEDS_ST"
        ),
        "shakeout_count": sum(
            1 for s in spring_signals if s["event_code"] == "SHAKEOUT_HIGH_VOL_NEEDS_ST"
        ),
        "bear_trap_count": sum(
            1 for s in spring_signals if s["event_code"] == "BEAR_MARKET_SPRING_TRAP_WARN"
        ),
    }
    crisis_signals = [s for s in all_signals if s["event_code"] == CRISIS_CODE]
    crisis_block: dict[str, Any] = {
        "latest": crisis_signals[-1] if crisis_signals else None,
        "latest_date": crisis_signals[-1]["date"] if crisis_signals else None,
        "warning_count": len(crisis_signals),
    }
    last_by_code: dict[str, dict[str, Any]] = {}
    for s in all_signals:
        last_by_code[s["event_code"]] = s
    vp_block: dict[str, Any] = {
        "last_events": {
            code: {
                "date": ev["date"],
                "event_cn": ev["event_cn"],
                "factors": ev["factors"],
            }
            for code, ev in last_by_code.items()
            if code in BOTTOM_CODES or code in DISTRIBUTION_CODES
        },
        "counts": {
            code: sum(1 for s in all_signals if s["event_code"] == code)
            for code in BOTTOM_CODES + DISTRIBUTION_CODES
        },
    }

    ps_events = [s for s in all_signals if s["event_code"] == "STOPPING_VOLUME"]
    sc_events = [s for s in all_signals if s["event_code"] == "SC_CANDIDATE"]
    st_events = [s for s in all_signals if s["event_code"] == "ST_OK"]
    last_sc = sc_events[-1] if sc_events else None
    ar_info: dict[str, Any] | None = None
    if last_sc is not None:
        match: dict[str, Any] | None = None
        for rec in reversed(sc_records):
            if rec["date"] == last_sc["date"]:
                match = rec
                break
        if match is not None:
            ar_info = {
                "after_sc_date": match["date"],
                "max_bounce_pct": match.get("max_bounce_pct"),
                "ar_confirmed": bool(match.get("ar_confirmed")),
            }
    bottom_four_block: dict[str, Any] = {
        "ps_preliminary_support": {
            "date": ps_events[-1]["date"],
            "event_cn": ps_events[-1]["event_cn"],
        }
        if ps_events
        else None,
        "sc_selling_climax": {"date": last_sc["date"], "event_cn": last_sc["event_cn"]}
        if last_sc
        else None,
        "ar_automatic_rally": ar_info,
        "st_secondary_test": {"date": st_events[-1]["date"], "event_cn": st_events[-1]["event_cn"]}
        if st_events
        else None,
        "ps_count": len(ps_events),
        "sc_count": len(sc_events),
        "st_ok_count": len(st_events),
    }

    # ---- Five-position latest (with optional hard-supply overlay) ----
    base_position = dict(position_blocks[-1])
    if hard_supply_context is not None:
        final_position = apply_hard_supply_overlay(base_position, hard_supply_context, config)
    else:
        final_position = base_position
        final_position["hard_supply_overlay"] = None

    latest: dict[str, Any] = {
        "as_of": last_iso,
        "close_hfq": last.close,
        "close_raw": raw_close_t,
        "raw_hfq_ratio": ratio_t,
        "ratio_date": last_iso if ratio_t is not None else None,
        "latest_bar": last_daily["vpa"],
        "wyckoff_state": last_daily["wyckoff_state"],
        "wyckoff_state_cn": last_daily["wyckoff_state_cn"],
        "wave": current_wave,
        "wave_direction": last_daily["wave_direction"],
        "sot": sot_block,
        "retrace_50": {
            **last_daily["retrace_50"],
            "today_status": last_daily["retrace_50"].get("status"),
        },
        "spring": spring_block,
        "crisis": crisis_block,
        "volume_price": vp_block,
        "bottom_four_behaviors": bottom_four_block,
        "vpa": last_daily["vpa"],
        "vap": {
            "disclaimer": str(
                config.get("terminology", {}).get(
                    "vap_disclaimer", "VAP 仅代表成交密集记忆区，非主动买/卖净流入。"
                )
            ),
            "window_days": last_vap["window_days"],
            "buckets": last_vap["buckets"],
            "start_date": last_vap["start_date"],
            "end_date": last_vap["end_date"],
            "low_hfq": last_vap["low_hfq"],
            "high_hfq": last_vap["high_hfq"],
            "total_volume": last_vap["total_volume"],
            "representative_basis": last_vap["representative_basis"],
            "raw_hfq_ratio": ratio_t,
            "ratio_date": last_iso if ratio_t is not None else None,
            "nodes": last_vap["nodes"],
            "support_hvn": sup_summary_t,
            "resistance_hvn": res_summary_t,
        },
        "risk": risk_block,
        "position": final_position,
        "side_code": last_daily["side_code"],
        "side_label": last_daily["side_label"],
        "events_today": last_daily["events"],
        "events_today_codes": last_daily["event_codes"],
        "is_new_high_60": is_new_high_60,
        "prior_high_60_hfq": prior_high_60_t,
        "prior_low_20_hfq": prior_low_20_t,
        "actor_identity_status": "UNIDENTIFIED",
        "actor_identity_evidence_refs": [],
        "actor_identity_reason": "NO_DISCLOSURE_EVIDENCE",
    }
    latest["hypotheses"] = _build_hypotheses(latest)

    event_counts: dict[str, int] = {}
    for s in all_signals:
        event_counts[s["event_code"]] = event_counts.get(s["event_code"], 0) + 1
    bases = sorted({b.price_basis for b in used_bars})
    result_basis = bases[0] if len(bases) == 1 else "MIXED_HFQ_BASES"
    result: dict[str, Any] = {
        "schema_id": "idea008.wyckoff-books-m25@0.2",
        "engine_version": ENGINE_VERSION,
        **_STATUS_FLAGS,
        "empirical_validation": "NOTRUN",
        "symbol": symbol,
        "name": name,
        "asset_kind": asset_kind,
        "price_basis": result_basis,
        "price_basis_set": bases,
        "as_of": last_iso,
        "first_date": used_bars[0].trade_date.isoformat(),
        "bar_count": n,
        "config_ref": config_ref or "configs/v2_wyckoff_books_rules.json",
        "config": dict(config),
        "daily": daily,
        "latest": latest,
        "waves_frozen": frozen_waves,
        "current_wave": current_wave,
        "signals": all_signals,
        "event_counts": event_counts,
        "event_counts_cn": {M25_EVENT_CN.get(k, k): v for k, v in event_counts.items()},
        "actor_identity_status": "UNIDENTIFIED",
        "actor_identity_evidence_refs": [],
        "actor_identity_reason": "NO_DISCLOSURE_EVIDENCE",
        "hypotheses": latest["hypotheses"],
        "quality": {
            "causal_prefix_safe": True,
            "hfq_only": True,
            "distorted_bars_count": sum(1 for d in daily if d["distorted_by_limit_lock"]),
            "vap_causal_window": vap_window,
            "empirical_validation": "NOTRUN",
            "calibration_status": "UNCALIBRATED",
            "param_status": "V2_BOOKS_CANDIDATE_UNCALIBRATED",
        },
    }
    result["signal_vector"] = adapt_wyckoff_m25(result).to_dict()
    assert_no_unsourced_actor_claims(json.dumps(result, ensure_ascii=False))
    return cast(dict[str, Any], to_jsonable(result))
