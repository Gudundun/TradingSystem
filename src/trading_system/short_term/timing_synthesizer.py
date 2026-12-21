"""Aggregate indicators, Chan structure, and sentiment into one timing view."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from trading_system.short_term.chan_structure import analyze_chan_structure
from trading_system.short_term.config import (
    AUTHORITY,
    INVESTMENT_VALUE,
    LIVE_EXECUTION_BLOCKED,
    PARAM_STATUS,
    STATUS,
    load_runtime_rules,
)
from trading_system.short_term.sentiment_cycle import SentimentStage
from trading_system.short_term.tdx_indicators import (
    ShortTermBar,
    compute_indicator_series,
    parse_bars,
    scan_timing_signals,
)

DISCLAIMER_CN = "仅用于已有中线候选股的买卖点辅助参考，不作为独立交易指令"
_STAGES = frozenset({"FREEZE", "REPAIR", "FERMENT", "CLIMAX", "EBB", "UNKNOWN"})
_STAGE_GUIDANCE: dict[str, str] = {
    "FREEZE": "情绪处于冰点，耐心等待个股缩量企稳与结构确认",
    "REPAIR": "情绪处于修复启动，重点观察候选股回踩后的信号共振",
    "FERMENT": "情绪处于发酵升温，以持有中线底仓为主并避免追高",
    "CLIMAX": "情绪处于高潮一致，重点防范追高和兑现回撤",
    "EBB": "情绪处于分歧退潮，收缩风险敞口并等待企稳",
    "UNKNOWN": "情绪阶段未知，不把情绪作为加减仓依据",
}


def _normalize_stage(stage: str | None) -> SentimentStage:
    if stage is None:
        return "UNKNOWN"
    normalized = stage.strip().upper()
    if normalized not in _STAGES:
        raise ValueError(f"unsupported sentiment_stage: {stage!r}")
    return normalized  # type: ignore[return-value]


def _card(key: str, label_cn: str, value: object, unit: str = "") -> dict[str, Any]:
    return {"key": key, "label_cn": label_cn, "value": value, "unit": unit}


def _build_indicator_cards(latest: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        _card("close", "收盘价", latest.get("close"), "元"),
        _card("ma5", "MA5", latest.get("ma5"), "元"),
        _card("ma10", "MA10", latest.get("ma10"), "元"),
        _card("ma20", "MA20", latest.get("ma20"), "元"),
        _card("ma60", "MA60", latest.get("ma60"), "元"),
        _card("macd_hist", "MACD 柱", latest.get("macd_hist")),
        _card("rsi6", "RSI6", latest.get("rsi6")),
        _card("rsi14", "RSI14", latest.get("rsi14")),
        _card("kdj_k", "KDJ-K", latest.get("kdj_k")),
        _card("kdj_d", "KDJ-D", latest.get("kdj_d")),
        _card("kdj_j", "KDJ-J", latest.get("kdj_j")),
        _card("boll_bandwidth_pct", "布林带宽", latest.get("boll_bandwidth_pct")),
        _card("bias6", "BIAS6", latest.get("bias6"), "%"),
        _card("bias12", "BIAS12", latest.get("bias12"), "%"),
        _card("bias24", "BIAS24", latest.get("bias24"), "%"),
        _card("atr", "ATR14", latest.get("atr"), "元"),
        _card("vol_ratio", "量比(不含当日)", latest.get("vol_ratio")),
    ]


def _period_overlaps(start_date: str, end_date: str, window_dates: Sequence[str]) -> bool:
    if not window_dates:
        return False
    window_set = set(window_dates)
    if start_date in window_set or end_date in window_set:
        return True
    return window_dates[0] <= start_date <= window_dates[-1] or (
        window_dates[0] <= end_date <= window_dates[-1]
    )


def _build_overlay(
    parsed: Sequence[ShortTermBar], chan: Mapping[str, Any], window_size: int = 120
) -> dict[str, Any]:
    window_bars = parsed[-window_size:]
    window_dates = [bar.trade_date for bar in window_bars]
    lines: list[dict[str, Any]] = []
    raw_bis = chan.get("bis")
    if isinstance(raw_bis, list):
        for index, raw_bi in enumerate(raw_bis):
            if not isinstance(raw_bi, Mapping):
                continue
            start_date = str(raw_bi.get("start_date", ""))
            end_date = str(raw_bi.get("end_date", ""))
            if not _period_overlaps(start_date, end_date, window_dates):
                continue
            lines.append(
                {
                    "id": f"bi-{index}",
                    "points": [
                        {"x": start_date, "y": raw_bi.get("start_price")},
                        {"x": end_date, "y": raw_bi.get("end_price")},
                    ],
                    "direction": raw_bi.get("direction"),
                    "is_sure": bool(raw_bi.get("is_sure")),
                    "line_style": ("solid" if raw_bi.get("is_sure") else "dashed"),
                }
            )

    boxes: list[dict[str, Any]] = []
    raw_centers = chan.get("zhongshus")
    if isinstance(raw_centers, list):
        for index, raw_center in enumerate(raw_centers):
            if not isinstance(raw_center, Mapping):
                continue
            start_date = str(raw_center.get("start_date", ""))
            end_date = str(raw_center.get("end_date", ""))
            if not _period_overlaps(start_date, end_date, window_dates):
                continue
            boxes.append(
                {
                    "id": f"zs-{index}",
                    "x0": start_date,
                    "x1": end_date,
                    "y0": raw_center.get("zd"),
                    "y1": raw_center.get("zg"),
                    "gg": raw_center.get("gg"),
                    "dd": raw_center.get("dd"),
                    "is_sure": bool(raw_center.get("is_sure")),
                    "line_style": ("solid" if raw_center.get("is_sure") else "dashed"),
                }
            )

    bsp_points: list[dict[str, Any]] = []
    raw_bsps = chan.get("bsps")
    if isinstance(raw_bsps, list):
        for index, raw_bsp in enumerate(raw_bsps):
            if not isinstance(raw_bsp, Mapping):
                continue
            trade_date = str(raw_bsp.get("trade_date", ""))
            confirm_date = str(raw_bsp.get("confirm_date", ""))
            if trade_date not in set(window_dates) and confirm_date not in set(window_dates):
                continue
            bsp_points.append(
                {
                    "id": f"bsp-{index}",
                    "x": trade_date,
                    "y": raw_bsp.get("price"),
                    "confirm_date": confirm_date,
                    "bsp_type": raw_bsp.get("bsp_type"),
                    "signal_cn": raw_bsp.get("signal_cn"),
                    "direction": raw_bsp.get("direction"),
                    "is_sure": bool(raw_bsp.get("is_sure")),
                    "marker_style": ("confirmed" if raw_bsp.get("is_sure") else "provisional"),
                }
            )

    prices = [
        {
            "trade_date": bar.trade_date,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume,
        }
        for bar in window_bars
    ]
    return {
        "window_start": window_dates[0] if window_dates else "",
        "window_end": window_dates[-1] if window_dates else "",
        "prices": prices,
        "bi_lines": lines,
        "zhongshu_boxes": boxes,
        "bsp_points": bsp_points,
    }


def _synthesis_guidance(
    code: str,
    stage: SentimentStage,
    recent_signals: Sequence[Mapping[str, Any]],
    bsps: Sequence[Mapping[str, Any]],
) -> str:
    bullish = sum(item.get("direction") == "BULL" for item in recent_signals)
    bearish = sum(item.get("direction") == "BEAR" for item in recent_signals)
    confirmed_bsp = [
        item
        for item in bsps
        if item.get("is_sure") and str(item.get("direction", "")) in {"BULL", "BEAR"}
    ]
    if confirmed_bsp:
        latest = confirmed_bsp[-1]
        bsp_text = (
            f"最新已确认结构点为{latest.get('signal_cn', '缠论买卖点')}"
            f"（{latest.get('bsp_type', '')}，{latest.get('trade_date', '')}）"
        )
    else:
        bsp_text = "暂未出现已确认的一二三类买卖点"
    return (
        f"中线候选股 {code} 短线节奏参考：{_STAGE_GUIDANCE[stage]}。"
        f"最近 20 个交易日记录到看多信号 {bullish} 条、看空或风险信号 {bearish} 条；"
        f"{bsp_text}。等待个股价格、成交量与结构信号相互验证。{DISCLAIMER_CN}。"
    )


def evaluate_stock_timing(
    code: str,
    bars: Sequence[ShortTermBar | Mapping[str, Any]],
    *,
    sentiment_stage: str | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a compact JSON-ready timing view for an existing mid-term candidate."""
    if not isinstance(code, str) or not code.strip():
        raise ValueError("code must be a non-empty string")
    parsed = parse_bars(bars)
    if not parsed:
        raise ValueError("at least one bar is required")
    stage = _normalize_stage(sentiment_stage)
    rules = load_runtime_rules(config)
    indicators = compute_indicator_series(parsed, rules)
    signals = scan_timing_signals(parsed, rules)
    chan = analyze_chan_structure(parsed, rules)
    latest_indicator = indicators.get("latest")
    if not isinstance(latest_indicator, Mapping):
        raise RuntimeError("indicator computation did not produce a latest snapshot")
    recent_dates = {bar.trade_date for bar in parsed[-20:]}
    recent_signals = [item for item in signals if str(item.get("trade_date", "")) in recent_dates]
    raw_bsps = chan.get("bsps")
    bsps: list[Mapping[str, Any]] = (
        [item for item in raw_bsps if isinstance(item, Mapping)]
        if isinstance(raw_bsps, list)
        else []
    )
    overlay = _build_overlay(parsed, chan)
    governance = {
        "status": STATUS,
        "authority": AUTHORITY,
        "investment_value": INVESTMENT_VALUE,
        "param_status": PARAM_STATUS,
        "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
        "disclaimer_cn": DISCLAIMER_CN,
    }
    return {
        "schema": "ts.short_term_timing@1.0",
        "code": code.strip(),
        "trade_date": parsed[-1].trade_date,
        "status": STATUS,
        "authority": AUTHORITY,
        "investment_value": INVESTMENT_VALUE,
        "param_status": PARAM_STATUS,
        "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
        "disclaimer_cn": DISCLAIMER_CN,
        "governance": governance,
        "sentiment_stage": stage,
        "indicator_cards": _build_indicator_cards(latest_indicator),
        "latest_indicators": dict(latest_indicator),
        "signals": recent_signals,
        "chan": {
            "bis": chan.get("bis", []),
            "zhongshus": chan.get("zhongshus", []),
            "bsps": chan.get("bsps", []),
            "overlay": overlay,
        },
        "timing_guidance_cn": _synthesis_guidance(code.strip(), stage, recent_signals, bsps),
    }
