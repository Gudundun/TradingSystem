"""Pluggable V1 shadow-lab strategies and fully transparent candidate evaluation.

Every scanned stock and ETF produces one structured evaluation record, whether
it is selected or rejected.  Rejection reasons are written in plain Chinese so
the daily decision log explains exactly why the engine did (or did not) act.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from trading_system.shadow_lab.etf_universe import (
    _as_list,
    _as_mapping,
    _to_float,
    load_shadow_lab_rules,
    normalize_date_iso,
)

Verdict = Literal["BUY_CANDIDATE", "REJECTED", "ALREADY_HELD"]
ExitAction = Literal["HOLD", "SELL"]

STRAT_MAINLINE_ETF = "STRAT_MAINLINE_ETF"
STRAT_HYBRID_RIGHT_SIDE = "STRAT_HYBRID_RIGHT_SIDE"

_MAINLINE_STAGES_WEAK = frozenset({"RETREAT", "EBB", "COOLING"})
_COHORT_LABELS = {
    "LEADER": "龙头",
    "CO_LEADER": "龙二/中军",
    "TREND_MID_ARMY": "趋势中军集团军",
    "FOLLOWER": "跟风",
}


@dataclass(frozen=True)
class StrategySpec:
    """Immutable strategy descriptor used by the engine for selection and logging."""

    strategy_id: str
    display_name: str
    allowed_types: tuple[str, ...]
    description: str


_STRATEGIES: dict[str, StrategySpec] = {
    STRAT_MAINLINE_ETF: StrategySpec(
        strategy_id=STRAT_MAINLINE_ETF,
        display_name="策略 A · 主线趋势 ETF 轮动",
        allowed_types=("ETF",),
        description="只交易高流动性 ETF；防守期仅允许商品/黄金或红利低波宽基 ETF。",
    ),
    STRAT_HYBRID_RIGHT_SIDE: StrategySpec(
        strategy_id=STRAT_HYBRID_RIGHT_SIDE,
        display_name="策略 B · 股+ETF 混合右侧择时",
        allowed_types=("STOCK", "ETF"),
        description="主线集团军个股右侧启动 + 优质主线 ETF 补位；防守/退潮期禁止个股新开仓。",
    ),
}


def list_strategies() -> tuple[StrategySpec, ...]:
    return tuple(_STRATEGIES.values())


def get_strategy_spec(strategy_id: str) -> StrategySpec:
    spec = _STRATEGIES.get(strategy_id)
    if spec is None:
        raise ValueError(f"unknown shadow lab strategy_id {strategy_id!r}")
    return spec


def _strategy_params(cfg: Mapping[str, Any], strategy_id: str) -> Mapping[str, Any]:
    return _as_mapping(_as_mapping(cfg.get("strategies")).get(strategy_id))


def _is_defensive_context(market_context: Mapping[str, Any]) -> bool:
    red_lights = int(_to_float(market_context.get("red_lights"), 0.0))
    sentiment = str(market_context.get("sentiment", "")).upper()
    tradability = str(market_context.get("tradability", "")).upper()
    if red_lights >= 2:
        return True
    return sentiment == "EBB" and tradability == "DEFENSIVE"


def _is_defensive_etf(item: Mapping[str, Any], cfg: Mapping[str, Any]) -> bool:
    category = str(item.get("category", "")).upper()
    if category == "COMMODITY":
        return True
    if category != "BROAD_INDEX":
        return False
    keywords = [str(keyword) for keyword in _as_list(cfg.get("defensive_etf_keywords"))]
    tags = [str(tag) for tag in _as_list(item.get("theme_tags"))]
    haystack = f"{item.get('name', '')} {' '.join(tags)}".upper()
    return any(keyword.upper() in haystack for keyword in keywords if keyword)


def _mainline_keywords(mainline: Mapping[str, Any], cfg: Mapping[str, Any]) -> list[str]:
    name = str(mainline.get("name", "")).strip()
    keywords: list[str] = []
    if name:
        keywords.append(name)
    for raw_keyword in _as_list(mainline.get("keywords")):
        text = str(raw_keyword).strip()
        if text:
            keywords.append(text)
    concept_map = _as_mapping(cfg.get("concept_to_etf_keywords"))
    for concept_raw, values in concept_map.items():
        concept = str(concept_raw)
        if concept and (concept in name or name in concept):
            keywords.extend(str(value) for value in _as_list(values))
    return list(dict.fromkeys(keyword for keyword in keywords if keyword))


def _match_mainlines(
    candidate_text: str,
    mainlines: Sequence[Mapping[str, Any]],
    cfg: Mapping[str, Any],
) -> list[str]:
    haystack = candidate_text.upper()
    hits: list[str] = []
    for mainline in mainlines:
        name = str(mainline.get("name", "")).strip()
        if not name:
            continue
        keywords = _mainline_keywords(mainline, cfg)
        if any(keyword.upper() in haystack for keyword in keywords):
            hits.append(name)
    return hits


def _match_news(
    code: str,
    name: str,
    mainline_hits: Sequence[str],
    news_items: Sequence[Mapping[str, Any]],
) -> list[str]:
    headlines: list[str] = []
    for news in news_items:
        title = str(
            news.get("title")
            or news.get("headline")
            or news.get("summary_cn")
            or news.get("summary")
            or ""
        ).strip()
        if not title:
            continue
        related_codes = [str(item) for item in _as_list(news.get("related_codes"))]
        related_themes = [str(item) for item in _as_list(news.get("related_themes"))]
        matched = False
        if code in related_codes:
            matched = True
        elif name and name in title:
            matched = True
        elif any(theme and theme in related_themes for theme in mainline_hits):
            matched = True
        elif any(hit and (hit in title or hit in related_themes) for hit in mainline_hits):
            matched = True
        if matched and title not in headlines:
            headlines.append(title[:80])
        if len(headlines) >= 3:
            break
    return headlines


def _limit_up_threshold(code: str) -> float:
    prefix = code[:2]
    return 19.5 if prefix in {"30", "68"} else 9.5


def _base_evaluation(
    *,
    code: str,
    name: str,
    instrument_type: str,
    category_cn: str,
    source_reason: str,
    close: float,
    pct_1d: float,
    dist_ma20_pct: float | None,
    avg20_amount: float,
    technical_signals: list[str],
    catalyst_headlines: list[str],
    score: float,
    verdict: Verdict,
    reject_reasons: list[str],
    proposed_stop_price: float,
    risk_reward_ratio: float,
) -> dict[str, Any]:
    return {
        "code": code,
        "name": name,
        "instrument_type": instrument_type,
        "category_cn": category_cn,
        "source_reason": source_reason,
        "close": round(close, 4),
        "pct_1d": round(pct_1d, 4),
        "dist_ma20_pct": round(dist_ma20_pct, 4) if dist_ma20_pct is not None else None,
        "avg20_amount_yi": round(avg20_amount / 1e8, 4),
        "technical_signals": technical_signals,
        "catalyst_headlines": catalyst_headlines,
        "score": round(max(0.0, min(100.0, score)), 2),
        "verdict": verdict,
        "reject_reasons": reject_reasons,
        "proposed_stop_price": round(proposed_stop_price, 4),
        "risk_reward_ratio": round(risk_reward_ratio, 3),
    }


def _etf_stop_and_rr(close: float, recent_10d_low: float) -> tuple[float, float]:
    stop = round(min(recent_10d_low * 0.985, close * 0.93), 3)
    if close <= stop or close <= 0:
        return stop, 0.0
    target = round(close * 1.12, 3)
    risk = close - stop
    reward = target - close
    return stop, (reward / risk) if risk > 0 else 0.0


def _stock_stop_and_rr(close: float, recent_10d_low: float) -> tuple[float, float]:
    stop = round(max(min(recent_10d_low * 0.98, close * 0.92), close * 0.89), 2)
    if close <= stop or close <= 0:
        return stop, 0.0
    target = round(close * 1.18, 2)
    risk = close - stop
    reward = target - close
    return stop, (reward / risk) if risk > 0 else 0.0


def _etf_technical_signals(
    item: Mapping[str, Any],
    *,
    mainline_hits: Sequence[str],
    defensive_etf: bool,
) -> list[str]:
    signals: list[str] = []
    ma5 = item.get("ma5")
    ma20 = item.get("ma20")
    if item.get("above_ma20"):
        signals.append("站上MA20")
    if ma5 is not None and ma20 is not None and _to_float(ma5) >= _to_float(ma20):
        signals.append("MA5≥MA20短期走强")
    ret_5d = item.get("ret_5d")
    if ret_5d is not None and _to_float(ret_5d) > 0:
        signals.append("5日动量向上")
    vol_ratio = item.get("vol_ratio_5_20")
    if vol_ratio is not None and _to_float(vol_ratio) >= 1.2:
        signals.append("量能温和放大")
    if mainline_hits:
        signals.append("主线共振:" + "、".join(mainline_hits))
    if defensive_etf:
        signals.append("防御属性")
    return signals


def _evaluate_etf(
    item: Mapping[str, Any],
    *,
    strategy_id: str,
    context: Mapping[str, Any],
    mainlines: Sequence[Mapping[str, Any]],
    news_items: Sequence[Mapping[str, Any]],
    positions: Mapping[str, Mapping[str, Any]],
    cfg: Mapping[str, Any],
    params: Mapping[str, Any],
) -> dict[str, Any]:
    code = str(item.get("code", ""))
    name = str(item.get("name", code))
    category_cn = str(item.get("category_cn", "宽基"))
    close = _to_float(item.get("close"))
    pct_1d = _to_float(item.get("pct_1d"))
    dist_raw = item.get("dist_ma20_pct")
    dist = _to_float(dist_raw) if dist_raw is not None else None
    ma5 = item.get("ma5")
    ma20 = item.get("ma20")
    avg20_amount = _to_float(item.get("avg20_amount"))
    trend_score = _to_float(item.get("trend_score"), 50.0)
    vol_ratio_raw = item.get("vol_ratio_5_20")
    vol_ratio = _to_float(vol_ratio_raw) if vol_ratio_raw is not None else None
    recent_10d_low = _to_float(item.get("recent_10d_low"), close * 0.93)
    tags = [str(tag) for tag in _as_list(item.get("theme_tags"))]
    candidate_text = f"{name} {' '.join(tags)} {category_cn}"
    mainline_hits = _match_mainlines(candidate_text, mainlines, cfg)
    headlines = _match_news(code, name, mainline_hits, news_items)
    defensive = _is_defensive_context(context)
    defensive_etf = _is_defensive_etf(item, cfg)
    signals = _etf_technical_signals(item, mainline_hits=mainline_hits, defensive_etf=defensive_etf)
    if mainline_hits:
        source_reason = "主线雷达命中：" + "、".join(mainline_hits)
    else:
        source_reason = "全市场高流动性ETF趋势扫描"
    stop, rr = _etf_stop_and_rr(close, recent_10d_low)
    reject_reasons: list[str] = []
    if code in positions:
        verdict: Verdict = "ALREADY_HELD"
        reject_reasons.append("已持有该标的，不重复开仓")
        return _base_evaluation(
            code=code,
            name=name,
            instrument_type="ETF",
            category_cn=category_cn,
            source_reason=source_reason,
            close=close,
            pct_1d=pct_1d,
            dist_ma20_pct=dist,
            avg20_amount=avg20_amount,
            technical_signals=signals,
            catalyst_headlines=headlines,
            score=_etf_score(trend_score, mainline_hits, vol_ratio, dist, headlines),
            verdict=verdict,
            reject_reasons=reject_reasons,
            proposed_stop_price=stop,
            risk_reward_ratio=rr,
        )
    min_dist = _to_float(params.get("min_dist_ma20_pct"), -2.0)
    max_dist = _to_float(params.get("max_dist_ma20_pct"), 9.0)
    max_pct_1d = _to_float(params.get("max_pct_1d"), 9.5)
    ma5_floor_ratio = _to_float(params.get("ma5_ma20_floor_ratio"), 0.99)
    min_rr = _to_float(params.get("etf_min_risk_reward_ratio", 1.2), 1.2)
    if strategy_id == STRAT_MAINLINE_ETF and defensive and not defensive_etf:
        reject_reasons.append("防守期仅允许商品/黄金或红利低波宽基ETF")
    if strategy_id == STRAT_HYBRID_RIGHT_SIDE:
        sentiment = str(context.get("sentiment", "")).upper()
        if (defensive or sentiment in {"EBB", "CLIMAX"}) and not defensive_etf:
            reject_reasons.append("防守/情绪退潮期仅允许商品或红利低波ETF")
    if not bool(item.get("above_ma20")):
        reject_reasons.append("收盘价未站上MA20，趋势未确认")
    if dist is None:
        reject_reasons.append("MA20数据不足，无法判断偏离度")
    elif dist < min_dist or dist > max_dist:
        reject_reasons.append(
            f"偏离MA20 {dist:.2f}% 超出[{min_dist:.0f}%,+{max_dist:.0f}%]区间"
            + ("（严防追高）" if dist > max_dist else "（破位风险）")
        )
    if pct_1d >= max_pct_1d:
        reject_reasons.append(f"当日涨幅 {pct_1d:.2f}% 接近涨停，存在锁死无法成交风险")
    if ma5 is not None and ma20 is not None:
        if _to_float(ma5) < _to_float(ma20) * ma5_floor_ratio:
            reject_reasons.append("MA5低于MA20的99%，短期均线走弱")
    if rr < min_rr:
        reject_reasons.append(f"盈亏比 {rr:.2f} 低于 {min_rr:.1f} 门槛")
    verdict = "REJECTED" if reject_reasons else "BUY_CANDIDATE"
    score = _etf_score(trend_score, mainline_hits, vol_ratio, dist, headlines)
    return _base_evaluation(
        code=code,
        name=name,
        instrument_type="ETF",
        category_cn=category_cn,
        source_reason=source_reason,
        close=close,
        pct_1d=pct_1d,
        dist_ma20_pct=dist,
        avg20_amount=avg20_amount,
        technical_signals=signals,
        catalyst_headlines=headlines,
        score=score,
        verdict=verdict,
        reject_reasons=reject_reasons,
        proposed_stop_price=stop,
        risk_reward_ratio=rr,
    )


def _etf_score(
    trend_score: float,
    mainline_hits: Sequence[str],
    vol_ratio: float | None,
    dist: float | None,
    headlines: Sequence[str],
) -> float:
    score = 50.0 + 0.25 * max(0.0, min(100.0, trend_score))
    if mainline_hits:
        score += 12.0
    if vol_ratio is not None and 1.1 <= vol_ratio <= 2.5:
        score += 5.0
    if headlines:
        score += 3.0
    if dist is not None and dist > 6.0:
        score -= (dist - 6.0) * 1.5
    return max(0.0, min(100.0, score))


def _stock_technical_signals(
    *,
    ma5: float | None,
    ma10: float | None,
    ma20: float | None,
    close: float,
    above_ma20: bool,
    dist: float | None,
    vol_ratio: float | None,
    breakout: bool,
    pullback_healthy: bool,
    macd_bullish: bool,
    chan_bullish: bool,
    cohort_role: str,
) -> list[str]:
    signals: list[str] = []
    if ma5 is not None and ma10 is not None and ma20 is not None:
        if ma5 >= ma10 >= ma20:
            signals.append("均线多头排列")
    if above_ma20:
        signals.append("站上MA20")
    if breakout or (vol_ratio is not None and vol_ratio >= 1.5 and (dist or 0.0) >= 0.0):
        signals.append("放量突破")
    if pullback_healthy or (
        vol_ratio is not None
        and vol_ratio < 0.9
        and above_ma20
        and dist is not None
        and -2.0 <= dist <= 3.0
    ):
        signals.append("健康缩量回踩MA5-MA20")
    if macd_bullish:
        signals.append("MACD偏多")
    if chan_bullish:
        signals.append("缠论偏多")
    if cohort_role in {"LEADER", "CO_LEADER", "TREND_MID_ARMY"}:
        signals.append("主线集团军:" + _COHORT_LABELS.get(cohort_role, cohort_role))
    if close <= 0:
        signals.append("价格异常")
    return signals


def _stock_trend_score(
    *,
    above_ma20: bool,
    ma5: float | None,
    ma20: float | None,
    close: float,
    ma60: float | None,
    ret_5d: float | None,
    ret_20d: float | None,
    vol_ratio: float | None,
) -> float:
    raw = 0.0
    if above_ma20:
        raw += 15.0
    if ma5 is not None and ma20 is not None and ma5 >= ma20:
        raw += 10.0
    if ma60 is not None and close >= ma60:
        raw += 5.0
    if ret_20d is not None:
        raw += max(-20.0, min(20.0, ret_20d)) * 0.6
    if ret_5d is not None:
        raw += max(-10.0, min(10.0, ret_5d)) * 0.8
    if vol_ratio is not None:
        raw += max(-1.0, min(2.0, vol_ratio - 1.0)) * 5.0
    return round(max(0.0, min(100.0, 50.0 + raw)), 2)


def _evaluate_stock(
    candidate: Mapping[str, Any],
    *,
    strategy_id: str,
    context: Mapping[str, Any],
    mainlines: Sequence[Mapping[str, Any]],
    news_items: Sequence[Mapping[str, Any]],
    positions: Mapping[str, Mapping[str, Any]],
    cfg: Mapping[str, Any],
    params: Mapping[str, Any],
) -> dict[str, Any]:
    code = str(candidate.get("code", ""))
    name = str(candidate.get("name", code))
    close = _to_float(candidate.get("close"))
    pct_1d = _to_float(candidate.get("pct_1d"))
    avg20_amount = _to_float(candidate.get("avg20_amount"))
    ma5_raw = candidate.get("ma5")
    ma10_raw = candidate.get("ma10")
    ma20_raw = candidate.get("ma20")
    ma60_raw = candidate.get("ma60")
    ma5 = _to_float(ma5_raw) if ma5_raw is not None else None
    ma10 = _to_float(ma10_raw) if ma10_raw is not None else None
    ma20 = _to_float(ma20_raw) if ma20_raw is not None else None
    ma60 = _to_float(ma60_raw) if ma60_raw is not None else None
    above_ma20 = (
        bool(candidate.get("above_ma20"))
        if "above_ma20" in candidate
        else bool(ma20 is not None and close >= ma20)
    )
    if "dist_ma20_pct" in candidate and candidate.get("dist_ma20_pct") is not None:
        dist: float | None = _to_float(candidate.get("dist_ma20_pct"))
    elif ma20 is not None and ma20 > 0:
        dist = (close / ma20 - 1.0) * 100.0
    else:
        dist = None
    recent_10d_low = _to_float(candidate.get("recent_10d_low"), close * 0.92)
    vol_ratio_raw = candidate.get("vol_ratio_5_20")
    vol_ratio = _to_float(vol_ratio_raw) if vol_ratio_raw is not None else None
    ret_5d_raw = candidate.get("ret_5d")
    ret_5d = _to_float(ret_5d_raw) if ret_5d_raw is not None else None
    ret_20d_raw = candidate.get("ret_20d")
    ret_20d = _to_float(ret_20d_raw) if ret_20d_raw is not None else None
    trend_raw = candidate.get("trend_score")
    if trend_raw is not None:
        trend_score = _to_float(trend_raw)
    else:
        trend_score = _stock_trend_score(
            above_ma20=above_ma20,
            ma5=ma5,
            ma20=ma20,
            close=close,
            ma60=ma60,
            ret_5d=ret_5d,
            ret_20d=ret_20d,
            vol_ratio=vol_ratio,
        )
    cohort_role = str(candidate.get("cohort_role", "FOLLOWER")).upper()
    mainline_name = str(candidate.get("mainline", "")).strip()
    is_st = bool(candidate.get("is_st")) or "ST" in name.upper()
    limit_up_locked = bool(candidate.get("limit_up_locked")) or pct_1d >= _limit_up_threshold(code)
    breakout = bool(candidate.get("breakout"))
    pullback_healthy = bool(candidate.get("pullback_healthy"))
    macd_bullish = bool(candidate.get("macd_bullish"))
    chan_bullish = bool(candidate.get("chan_bullish"))
    mainline_text = f"{name} {mainline_name}"
    mainline_hits = _match_mainlines(mainline_text, mainlines, cfg)
    if mainline_name and mainline_name not in mainline_hits:
        for mainline in mainlines:
            if str(mainline.get("name", "")).strip() == mainline_name:
                mainline_hits.append(mainline_name)
                break
    headlines = _match_news(code, name, mainline_hits, news_items)
    signals = _stock_technical_signals(
        ma5=ma5,
        ma10=ma10,
        ma20=ma20,
        close=close,
        above_ma20=above_ma20,
        dist=dist,
        vol_ratio=vol_ratio,
        breakout=breakout,
        pullback_healthy=pullback_healthy,
        macd_bullish=macd_bullish,
        chan_bullish=chan_bullish,
        cohort_role=cohort_role,
    )
    cohort_cn = _COHORT_LABELS.get(cohort_role, cohort_role)
    source_reason = f"主线雷达集团军个股（{cohort_cn}）"
    if mainline_name:
        source_reason += f"·主线:{mainline_name}"
    stop, rr = _stock_stop_and_rr(close, recent_10d_low)
    reject_reasons: list[str] = []
    if code in positions:
        verdict: Verdict = "ALREADY_HELD"
        reject_reasons.append("已持有该标的，不重复开仓")
        return _base_evaluation(
            code=code,
            name=name,
            instrument_type="STOCK",
            category_cn="个股",
            source_reason=source_reason,
            close=close,
            pct_1d=pct_1d,
            dist_ma20_pct=dist,
            avg20_amount=avg20_amount,
            technical_signals=signals,
            catalyst_headlines=headlines,
            score=_stock_score(trend_score, cohort_role, mainline_hits, headlines, breakout),
            verdict=verdict,
            reject_reasons=reject_reasons,
            proposed_stop_price=stop,
            risk_reward_ratio=rr,
        )
    if strategy_id == STRAT_MAINLINE_ETF:
        reject_reasons.append("策略A仅允许ETF，不参与个股交易")
        return _base_evaluation(
            code=code,
            name=name,
            instrument_type="STOCK",
            category_cn="个股",
            source_reason=source_reason,
            close=close,
            pct_1d=pct_1d,
            dist_ma20_pct=dist,
            avg20_amount=avg20_amount,
            technical_signals=signals,
            catalyst_headlines=headlines,
            score=_stock_score(trend_score, cohort_role, mainline_hits, headlines, breakout),
            verdict="REJECTED",
            reject_reasons=reject_reasons,
            proposed_stop_price=stop,
            risk_reward_ratio=rr,
        )
    defensive = _is_defensive_context(context)
    sentiment = str(context.get("sentiment", "")).upper()
    if defensive or sentiment in {"EBB", "CLIMAX"}:
        reason_text = "防守期" if defensive else f"短线情绪 {sentiment}"
        reject_reasons.append(f"当前处于{reason_text}，策略B禁止个股新开仓")
    if is_st:
        reject_reasons.append("ST 风险警示股禁止买入")
    min_avg20 = _to_float(
        params.get("stock_min_avg20_amount"),
        _to_float(_as_mapping(cfg.get("risk")).get("min_stock_avg20_amount"), 1e8),
    )
    if avg20_amount < min_avg20:
        reject_reasons.append(
            f"20日日均成交额 {avg20_amount / 1e8:.2f}亿 低于 {min_avg20 / 1e8:.0f}亿流动性门槛"
        )
    allowed_roles = {
        str(role).upper()
        for role in _as_list(
            params.get("stock_allowed_cohort_roles", ["TREND_MID_ARMY", "LEADER", "CO_LEADER"])
        )
    }
    if cohort_role not in allowed_roles:
        reject_reasons.append(
            f"非主线集团军核心角色（当前 {cohort_role}，需为 LEADER/CO_LEADER/TREND_MID_ARMY）"
        )
    if limit_up_locked:
        reject_reasons.append(f"涨停锁死（当日涨幅 {pct_1d:.2f}%），无法买入")
    if not above_ma20:
        reject_reasons.append("收盘价未站上MA20，趋势未确认")
    min_dist = _to_float(params.get("min_dist_ma20_pct"), -2.0)
    max_dist = _to_float(params.get("max_dist_ma20_pct"), 12.0)
    if dist is None:
        reject_reasons.append("MA20数据不足，无法判断偏离度")
    elif dist < min_dist or dist > max_dist:
        reject_reasons.append(
            f"偏离MA20 {dist:.2f}% 超出[{min_dist:.0f}%,+{max_dist:.0f}%]区间"
            + ("（严防追高）" if dist > max_dist else "（破位风险）")
        )
    trigger_labels = {"均线多头排列", "放量突破", "健康缩量回踩MA5-MA20", "MACD偏多", "缠论偏多"}
    has_trigger = any(signal in trigger_labels for signal in signals)
    if not has_trigger:
        reject_reasons.append("缺乏右侧技术触发（均线多头/放量突破/健康回踩/MACD或缠论偏多）")
    min_rr = _to_float(params.get("min_risk_reward_ratio"), 1.8)
    if rr < min_rr:
        reject_reasons.append(f"止损后盈亏比 {rr:.2f} 低于 {min_rr:.1f} 门槛")
    verdict = "REJECTED" if reject_reasons else "BUY_CANDIDATE"
    score = _stock_score(trend_score, cohort_role, mainline_hits, headlines, breakout)
    return _base_evaluation(
        code=code,
        name=name,
        instrument_type="STOCK",
        category_cn="个股",
        source_reason=source_reason,
        close=close,
        pct_1d=pct_1d,
        dist_ma20_pct=dist,
        avg20_amount=avg20_amount,
        technical_signals=signals,
        catalyst_headlines=headlines,
        score=score,
        verdict=verdict,
        reject_reasons=reject_reasons,
        proposed_stop_price=stop,
        risk_reward_ratio=rr,
    )


def _stock_score(
    trend_score: float,
    cohort_role: str,
    mainline_hits: Sequence[str],
    headlines: Sequence[str],
    breakout: bool,
) -> float:
    score = 50.0 + 0.20 * max(0.0, min(100.0, trend_score))
    if cohort_role == "LEADER":
        score += 12.0
    elif cohort_role == "CO_LEADER":
        score += 9.0
    elif cohort_role == "TREND_MID_ARMY":
        score += 6.0
    if mainline_hits:
        score += 10.0
    if headlines:
        score += 5.0
    if breakout:
        score += 4.0
    return max(0.0, min(100.0, score))


def evaluate_candidates(
    *,
    strategy_id: str,
    trade_date: str,
    market_context: Mapping[str, Any],
    mainlines: Sequence[Mapping[str, Any]],
    news_items: Sequence[Mapping[str, Any]],
    etf_universe_items: Sequence[Mapping[str, Any]],
    stock_candidates: Sequence[Mapping[str, Any]],
    positions: Mapping[str, Mapping[str, Any]],
    rules: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate every scanned ETF and stock; always returns one record per candidate."""
    del trade_date  # evaluation is strictly based on caller-supplied PIT items
    cfg = load_shadow_lab_rules(rules)
    get_strategy_spec(strategy_id)  # validates strategy_id
    params = _strategy_params(cfg, strategy_id)
    evaluations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in etf_universe_items:
        code = str(item.get("code", ""))
        if not code or code in seen:
            continue
        seen.add(code)
        evaluation = _evaluate_etf(
            item,
            strategy_id=strategy_id,
            context=market_context,
            mainlines=mainlines,
            news_items=news_items,
            positions=positions,
            cfg=cfg,
            params=params,
        )
        tags_text = " ".join(str(tag) for tag in _as_list(item.get("theme_tags")))
        item_text = f"{item.get('name', '')} {tags_text} {item.get('category_cn', '')}"
        matched_lines = _match_mainlines(item_text, mainlines, cfg)
        evaluation["category"] = str(item.get("category", ""))
        evaluation["mainline"] = matched_lines[0] if matched_lines else ""
        evaluations.append(evaluation)
    for candidate in stock_candidates:
        code = str(candidate.get("code", ""))
        if not code or code in seen:
            continue
        seen.add(code)
        evaluation = _evaluate_stock(
            candidate,
            strategy_id=strategy_id,
            context=market_context,
            mainlines=mainlines,
            news_items=news_items,
            positions=positions,
            cfg=cfg,
            params=params,
        )
        stock_mainline = str(candidate.get("mainline", "")).strip()
        if not stock_mainline:
            matched_lines = _match_mainlines(
                f"{candidate.get('name', '')} {stock_mainline}", mainlines, cfg
            )
            stock_mainline = matched_lines[0] if matched_lines else ""
        evaluation["category"] = ""
        evaluation["mainline"] = stock_mainline
        evaluations.append(evaluation)
    return evaluations


def evaluate_position_exits(
    *,
    trade_date: str,
    positions: Mapping[str, Mapping[str, Any]],
    bars_today: Mapping[str, Mapping[str, Any]],
    market_context: Mapping[str, Any],
    mainlines: Sequence[Mapping[str, Any]],
    rules: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Inspect every open position and decide HOLD or SELL with Chinese reasons."""
    del market_context
    cfg = load_shadow_lab_rules(rules)
    risk = _as_mapping(cfg.get("risk"))
    today = normalize_date_iso(trade_date)
    weak_mainlines: set[str] = set()
    for mainline in mainlines:
        name = str(mainline.get("name", "")).strip()
        stage = str(mainline.get("stage", "")).upper()
        heat = _to_float(mainline.get("heat"), 0.0)
        if name and (stage in _MAINLINE_STAGES_WEAK or heat < -1.0):
            weak_mainlines.add(name)
    results: list[dict[str, Any]] = []
    for code, position in positions.items():
        name = str(position.get("name", code))
        instrument_type = str(position.get("instrument_type", "STOCK")).upper()
        entry_date = str(position.get("entry_date", ""))
        entry_price = _to_float(position.get("entry_price"))
        stop_price = _to_float(position.get("stop_price"), entry_price * 0.93)
        bar = _as_mapping(bars_today.get(code))
        current_price = _to_float(
            bar.get("close"), _to_float(position.get("last_price"), entry_price)
        )
        unrealized_pnl_pct = (current_price / entry_price - 1.0) * 100.0 if entry_price > 0 else 0.0
        t_plus_1_locked = bool(entry_date) and entry_date >= today
        reasons: list[str] = []
        action: ExitAction = "HOLD"
        if t_plus_1_locked:
            reasons.append("T+1 锁定：今日买入的标的今日不可卖出，次日再评估")
            if current_price <= stop_price:
                reasons.append(
                    f"已触发硬止损（现价 {current_price:.3f} ≤ 止损价 {stop_price:.3f}），"
                    "受 T+1 限制将于次日开盘优先卖出"
                )
        else:
            if current_price <= stop_price:
                action = "SELL"
                reasons.append(f"触发硬止损（现价 {current_price:.3f} ≤ 止损价 {stop_price:.3f}）")
            ma20_raw = bar.get("ma20")
            if ma20_raw is not None:
                ma20 = _to_float(ma20_raw)
                if ma20 > 0 and current_price < ma20:
                    action = "SELL"
                    reasons.append(
                        f"收盘跌破MA20（现价 {current_price:.3f} < MA20 {ma20:.3f}），趋势转弱"
                    )
            peak_price = _to_float(position.get("peak_price"), entry_price)
            trail_key = (
                "trailing_drawdown_pct_stock"
                if instrument_type == "STOCK"
                else "trailing_drawdown_pct_etf"
            )
            trail_pct = _to_float(risk.get(trail_key), 0.08 if instrument_type == "STOCK" else 0.06)
            if peak_price > 0 and current_price <= peak_price * (1.0 - trail_pct):
                drawdown_pct = (1.0 - current_price / peak_price) * 100.0
                action = "SELL"
                reasons.append(
                    f"高位回撤止盈（自高点 {peak_price:.3f} 回撤 {drawdown_pct:.1f}%，"
                    f"超过阈值 {trail_pct * 100.0:.0f}%）"
                )
            position_mainline = str(position.get("mainline", "")).strip()
            if position_mainline and position_mainline in weak_mainlines:
                action = "SELL"
                reasons.append(f"主线退潮（{position_mainline} 阶段走弱），趋势逻辑弱化")
            if action == "HOLD":
                reasons.append("趋势完好，继续持有")
        results.append(
            {
                "code": code,
                "name": name,
                "instrument_type": instrument_type,
                "entry_date": entry_date,
                "entry_price": round(entry_price, 4),
                "current_price": round(current_price, 4),
                "stop_price": round(stop_price, 4),
                "unrealized_pnl_pct": round(unrealized_pnl_pct, 4),
                "t_plus_1_locked": t_plus_1_locked,
                "action": action,
                "reasons": reasons,
            }
        )
    return results
