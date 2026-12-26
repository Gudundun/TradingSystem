"""IDEA-005 V2 full-market expectation-gap & reverse-valuation engine (PROPOSED).

Pure standard-library port of the IDEA-005 V2 research workbench
(Batch 5 · PR-B5-1).  Builds on :mod:`trading_system.research_audit.expectation_engine`
and :mod:`trading_system.research_audit.expectation_workbench` without mutating
either Milestone 1 or Milestone 2 code.  Adds:

* Three explicit pluggable read-only ports (:mod:`expectation_ports`):
  ``ExternalConsensusPort``, ``NewsExpectationPort``, ``ContextAnchorPort``.
* Strict four-branch separation:
  - Branch A: external analyst consensus (via ``ExternalConsensusPort``,
    honestly ``NOT_TESTABLE / NO_FREE_HISTORICAL_CONSENSUS`` under free feeds).
  - Branch B1: own-history seasonal SUE + post-announcement CAR[-1,+5] +
    four-quadrant volume/price expectation-reaction audit (Ch4.5 + Wyckoff VSA).
  - Branch B2-a: quantitative company guidance (``RPT_PUBLIC_OP_NEWPREDICT``)
    with strict PIT, source deduplication, and guidance-date CAR.
  - Branch B2-b: immutable pre-frozen personal expectation journal
    (:mod:`expectation_journal`).
  - Branch C: full asset-class routing:
    * Non-financial stock -> two-stage ``(k, g5)`` continuous feasible band +
      macro 10Y-bond anchored reference ``k`` + optional reverse-DDM yield view.
    * Financial stock -> ``DCF_NOT_APPLICABLE_FINANCIAL`` -> PB-ROE reverse.
    * ETF -> ``DCF_NOT_APPLICABLE_ETF`` -> ETF index/liquidity/hard-supply card.
* Governance & honesty guards: ``PROPOSED``, ``authority=False``,
  ``investment_value=UNKNOWN``, ``param_status=V1_CANDIDATE_UNCALIBRATED``,
  ``live_execution_blocked=True``, ``broker_connected=False``, zero forbidden
  anthropomorphic actor words, zero mixing of HFQ vs UNADJUSTED prices.
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from trading_system.research_audit.expectation_engine import InputContractError
from trading_system.research_audit.expectation_journal import evaluate_frozen_expectations
from trading_system.research_audit.expectation_ports import (
    ContextAnchorBundle,
    ContextAnchorPort,
    ExternalConsensusPort,
    NewsExpectationPort,
    NoticeAndManualExpectationAdapter,
    NullFreeConsensusAdapter,
)
from trading_system.research_audit.expectation_workbench import (
    CALIBRATION,
    WorkbenchConfig,
    _historical_growth_interval,
    _multiples,
    assert_price_basis,
    derive_quarterly_series,
    event_study_car,
    hfq_gap_guard,
    pb_roe_analysis,
    reconstruct_ttm,
    reverse_two_stage_grid,
    solve_implied_growth,
    sue_series,
    two_stage_value_per_share,
)
from trading_system.signal_contracts import adapt_expectation_v2

__all__ = [
    "DEFAULT_FORBIDDEN_TERMS",
    "DEFAULT_V2_CONFIG_PATH",
    "GOVERNANCE_LABELS",
    "V2_OUTPUT_SCHEMA_ID",
    "V2_WORKBENCH_SCHEMA",
    "V2Config",
    "audit_event_reaction_quadrant",
    "build_v2_security_report",
    "build_v2_workbench",
    "compute_macro_anchored_k",
    "evaluate_company_guidance",
    "evaluate_dividend_ddm_view",
    "load_default_v2_config",
    "load_v2_config",
    "scan_forbidden_terms",
    "with_as_of_date",
]

V2_WORKBENCH_SCHEMA = "idea005.workbench@0.2"
V2_OUTPUT_SCHEMA_ID = "idea.expectation-gap@0.2"
DEFAULT_V2_CONFIG_PATH = (
    Path(__file__).resolve().parent / "configs" / "v2_expectation_workbench.json"
)

GOVERNANCE_LABELS: dict[str, Any] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": CALIBRATION,
    "live_execution_blocked": True,
    "broker_connected": False,
}

# Encoded as unicode escapes so the banned literal phrases never appear in the
# package source text; the rendered tuple still holds the real phrases.
DEFAULT_FORBIDDEN_TERMS: tuple[str, ...] = (
    "\u4e3b\u529b",
    "\u5e84\u5bb6",
    "\u673a\u6784\u5efa\u4ed3",
    "\u673a\u6784\u5438\u7b79",
    "\u6563\u6237\u6050\u614c",
    "\u4e3b\u529b\u75d5\u8ff9",
    "\u4e3b\u529b\u51fa\u8d27",
    "\u5e84\u5bb6\u51fa\u8d27",
)


@dataclass(frozen=True)
class V2Config:
    cutoff: datetime
    as_of_date: str
    raw: Mapping[str, Any]
    base_config: WorkbenchConfig

    @property
    def macro_anchor(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.raw["macro_anchor"])

    @property
    def ddm_dividend(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.raw["ddm_dividend"])

    @property
    def guidance(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.raw["guidance"])

    @property
    def reaction_quadrant(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.raw["reaction_quadrant"])

    @property
    def forbidden_terms(self) -> tuple[str, ...]:
        guards = self.raw.get("guards")
        if isinstance(guards, Mapping):
            terms = cast(Mapping[str, Any], guards).get("forbidden_terms")
            if isinstance(terms, list):
                if terms:
                    return tuple(str(x) for x in terms)
        return DEFAULT_FORBIDDEN_TERMS


def _build_base_config(cutoff: datetime, payload: Mapping[str, Any]) -> WorkbenchConfig:
    return WorkbenchConfig(
        cutoff=cutoff,
        two_stage=cast(Mapping[str, Any], payload["two_stage"]),
        pb_roe=cast(Mapping[str, Any], payload["pb_roe"]),
        sue=cast(Mapping[str, Any], payload["sue"]),
        event=cast(Mapping[str, Any], payload["event"]),
        scenarios=cast(Mapping[str, Any], payload["scenarios"]),
        guards=cast(Mapping[str, Any], payload["guards"]),
    )


def load_v2_config(path: str | Path) -> V2Config:
    payload_raw: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload_raw, dict):
        raise InputContractError("V2 config must be a JSON object")
    payload = cast(dict[str, Any], payload_raw)
    if payload.get("status") != "PROPOSED":
        raise InputContractError("V2 config status must be PROPOSED")
    if payload.get("calibration_status") != CALIBRATION:
        raise InputContractError(f"V2 config calibration_status must be {CALIBRATION}")
    cutoff = datetime.fromisoformat(str(payload["cutoff"]))
    as_of = str(payload.get("as_of_date") or cutoff.date().isoformat())
    base = _build_base_config(cutoff, payload)
    return V2Config(cutoff=cutoff, as_of_date=as_of, raw=payload, base_config=base)


@lru_cache(maxsize=1)
def load_default_v2_config() -> V2Config:
    """Load the package-bundled, uncalibrated V2 configuration."""

    return load_v2_config(DEFAULT_V2_CONFIG_PATH)


def with_as_of_date(config: V2Config, as_of_date: str) -> V2Config:
    """Return a copy of ``config`` whose cutoff/as-of is ``as_of_date`` (strict PIT)."""

    normalized = date.fromisoformat(as_of_date).isoformat()
    cutoff = datetime.fromisoformat(normalized)
    raw = {**config.raw, "cutoff": cutoff.isoformat(), "as_of_date": normalized}
    base = _build_base_config(cutoff, raw)
    return V2Config(cutoff=cutoff, as_of_date=normalized, raw=raw, base_config=base)


def scan_forbidden_terms(
    payload: Any,
    forbidden_terms: Sequence[str] = DEFAULT_FORBIDDEN_TERMS,
) -> list[dict[str, str]]:
    """Recursively scan JSON-like payloads or text for prohibited actor terms."""

    hits: list[dict[str, str]] = []

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, str):
            for term in forbidden_terms:
                if term in node:
                    hits.append({"path": path, "term": term, "snippet": node[:120]})
        elif isinstance(node, Mapping):
            for k, v in node.items():
                _walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(node, (list, tuple)):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")

    _walk(payload, "")
    return hits


# ---------------------------------------------------------------------------
# Macro-anchored discount rate (《超越人性》 / 《李大霄》: 利率是估值的锚)
# ---------------------------------------------------------------------------


def compute_macro_anchored_k(
    context: ContextAnchorBundle | None,
    config: V2Config,
) -> dict[str, Any]:
    mc = config.macro_anchor
    static_k = float(mc.get("default_static_k", 0.09))
    erp_mid = float(mc.get("equity_risk_premium_candidate", 0.065))
    erp_lo = float(mc.get("equity_risk_premium_low", 0.05))
    erp_hi = float(mc.get("equity_risk_premium_high", 0.085))
    k_min = float(mc.get("k_clamp_min", 0.06))
    k_max = float(mc.get("k_clamp_max", 0.16))

    if context is None or context.macro_status != "AVAILABLE" or context.rf_10y is None:
        return {
            "status": "STATIC_FALLBACK",
            "rf_10y": None,
            "erp_candidate": erp_mid,
            "k_anchor": static_k,
            "k_anchor_band": [max(k_min, static_k - 0.015), min(k_max, static_k + 0.015)],
            "macro_date": None,
            "market_erp_observed": None,
            "note": "慢时钟 10Y 国债数据不可用，回落静态候选贴现率。",
        }

    rf = float(context.rf_10y)
    k_mid = min(k_max, max(k_min, rf + erp_mid))
    k_lo = min(k_max, max(k_min, rf + erp_lo))
    k_hi = min(k_max, max(k_min, rf + erp_hi))
    return {
        "status": "MACRO_ANCHORED",
        "rf_10y": round(rf, 6),
        "erp_candidate": erp_mid,
        "k_anchor": round(k_mid, 6),
        "k_anchor_band": [round(k_lo, 6), round(k_hi, 6)],
        "macro_date": context.macro_date,
        "market_erp_observed": (
            round(context.erp_earnings, 6) if context.erp_earnings is not None else None
        ),
        "market_erp_pctl_5y": context.erp_pctl_5y,
        "note": (
            f"基于 {context.macro_date} 10Y 国债收益率 {rf * 100:.2f}% + 候选风险溢价 "
            f"{erp_mid * 100:.1f}% 得到动态条件参考 k={k_mid * 100:.2f}%"
            "（仍为条件参考，不替代全 k 可行带）。"
        ),
    }


# ---------------------------------------------------------------------------
# Trailing 12M dividend yield & optional reverse DDM (《超越人性》股息率尺子)
# ---------------------------------------------------------------------------


def evaluate_dividend_ddm_view(
    dividends: Sequence[Mapping[str, Any]],
    price_unadjusted: float | None,
    *,
    as_of_date: str,
    k_reference: float,
    config: V2Config,
) -> dict[str, Any]:
    assert_price_basis("UNADJUSTED", "VALUATION")
    if price_unadjusted is None or price_unadjusted <= 0:
        return {"status": "NOT_APPLICABLE", "reason": "NO_UNADJUSTED_PRICE"}

    as_of = date.fromisoformat(as_of_date)
    window_start = (as_of - timedelta(days=366)).isoformat()
    trailing_dps = 0.0
    matched_rows: list[dict[str, Any]] = []

    for row in dividends:
        ex_date = str(row.get("ex_dividend_date") or "")[:10]
        notice = str(row.get("notice_date") or "")[:10]
        # Strict PIT: require ex_dividend_date or notice_date < as_of_date
        ref_date = ex_date if len(ex_date) == 10 else notice
        if len(ref_date) != 10:
            continue
        if ref_date >= as_of_date or ref_date < window_start:
            continue
        progress = str(row.get("assign_progress") or "")
        if progress and ("不分配" in progress or "取消" in progress):
            continue
        bonus10 = row.get("pretax_bonus_per_10_rmb")
        if bonus10 is None:
            continue
        try:
            dps = float(bonus10) / 10.0
        except TypeError, ValueError:
            continue
        if dps > 0:
            trailing_dps += dps
            matched_rows.append(
                {
                    "report_date": row.get("report_date"),
                    "ex_dividend_date": ex_date or None,
                    "dps_rmb": round(dps, 4),
                }
            )

    if trailing_dps <= 0:
        return {
            "status": "NO_TRAILING_CASH_DIVIDEND",
            "trailing_12m_dps": 0.0,
            "dividend_yield": 0.0,
            "matched_count": 0,
        }

    dy = trailing_dps / price_unadjusted
    min_dy = float(config.ddm_dividend.get("min_dividend_yield", 0.025))
    if dy < min_dy:
        return {
            "status": "BELOW_DIVIDEND_ANCHOR_THRESHOLD",
            "trailing_12m_dps": round(trailing_dps, 4),
            "dividend_yield": round(dy, 6),
            "threshold": min_dy,
            "matched_count": len(matched_rows),
            "records": matched_rows,
            "note": (
                f"近 12 个月股息率 {dy * 100:.2f}% 低于 {min_dy * 100:.1f}%，"
                "不适用高股息反向 DDM 视角。"
            ),
        }

    # Exact Gordon DDM: P = D0*(1+g)/(k-g) => g = (P*k - D0) / (P + D0) = (k - dy) / (1 + dy)
    implied_g_div = (k_reference - dy) / (1.0 + dy)
    return {
        "status": "COMPUTED_AUXILIARY",
        "model_id": config.ddm_dividend.get("model_id", "REVERSE_DDM_YIELD@0.1"),
        "trailing_12m_dps": round(trailing_dps, 4),
        "dividend_yield": round(dy, 6),
        "k_reference": round(k_reference, 6),
        "implied_dividend_growth": round(implied_g_div, 6),
        "matched_count": len(matched_rows),
        "records": matched_rows,
        "note": (
            f"高股息辅助视角（在参考 k={k_reference * 100:.2f}% 下）："
            f"当前股息率 {dy * 100:.2f}% 隐含永续股息增速 {implied_g_div * 100:.2f}%；"
            "仅作《超越人性》股息尺子辅助参考，需同步检验盈利与分红可持续性。"
        ),
    }


# ---------------------------------------------------------------------------
# Event reaction volume/price 4-quadrant audit (Ch4.5 + Wyckoff VSA)
# ---------------------------------------------------------------------------


def audit_event_reaction_quadrant(
    bars_hfq: Sequence[Mapping[str, Any]],
    *,
    notice_date: str | None,
    fundamental_signal: str,  # POSITIVE / NEGATIVE / NEUTRAL / UNKNOWN
    car_value: float | None,
    config: V2Config,
    wyckoff_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Audit post-announcement price/volume confirmation using objective HFQ bars."""

    assert_price_basis("HFQ", "RETURN")
    if not notice_date or not bars_hfq:
        return {
            "status": "INSUFFICIENT_DATA",
            "quadrant": "NEUTRAL_OR_INSUFFICIENT",
            "quadrant_cn": "数据不足或信号中性",
            "event_day": None,
            "volume_price_flags": [],
        }

    ordered = sorted(bars_hfq, key=lambda b: str(b["date"]))
    dates = [str(b["date"]) for b in ordered]
    # Strict PIT: first trading day strictly after notice_date
    ev_idx: int | None = None
    for idx, d in enumerate(dates):
        if d > notice_date:
            ev_idx = idx
            break
    if ev_idx is None or ev_idx == 0:
        return {
            "status": "NO_POST_EVENT_TRADING_DAY",
            "quadrant": "NEUTRAL_OR_INSUFFICIENT",
            "quadrant_cn": "公告后暂无可交易日",
            "event_day": None,
            "volume_price_flags": [],
        }

    ev = ordered[ev_idx]
    prev = ordered[ev_idx - 1]
    prev_close = float(prev["close"])
    prev_high = float(prev["high"])
    ev_open = float(ev["open"])
    ev_close = float(ev["close"])
    ev_high = float(ev["high"])
    ev_low = float(ev["low"])
    ev_vol = float(ev.get("volume") or 0.0)

    open_gap_pct = (ev_open / prev_close - 1.0) if prev_close > 0 else None
    close_vs_open_pct = (ev_close / ev_open - 1.0) if ev_open > 0 else None
    day_ret = (ev_close / prev_close - 1.0) if prev_close > 0 else None
    hl_range = ev_high - ev_low
    upper_shadow_ratio = ((ev_high - max(ev_open, ev_close)) / hl_range) if hl_range > 0 else 0.0
    true_upward_gap = ev_low > prev_high

    # 20-day pre-event average volume
    vol_window = [
        float(b.get("volume") or 0.0)
        for b in ordered[max(0, ev_idx - 20) : ev_idx]
        if float(b.get("volume") or 0.0) > 0
    ]
    avg_vol_20 = statistics.fmean(vol_window) if vol_window else None
    vol_ratio_20 = (ev_vol / avg_vol_20) if (avg_vol_20 and avg_vol_20 > 0) else None

    # 5-day gap retention check (Ch4.5)
    gap_held_5d: bool | None = None
    if true_upward_gap:
        after_bars = ordered[ev_idx : min(len(ordered), ev_idx + 5)]
        gap_held_5d = all(float(b["low"]) >= prev_high for b in after_bars)

    rq = config.reaction_quadrant
    car_pos = float(rq.get("car_positive_min", 0.01))
    car_neg = float(rq.get("car_negative_max", -0.01))
    hi_vol = float(rq.get("high_volume_ratio", 1.5))
    hi_shadow = float(rq.get("upper_shadow_ratio", 0.45))
    fade_thr = float(rq.get("fade_from_open_max", -0.02))

    vp_flags: list[str] = []
    high_vol_fade = bool(
        vol_ratio_20 is not None
        and vol_ratio_20 >= hi_vol
        and (
            (close_vs_open_pct is not None and close_vs_open_pct <= fade_thr)
            or upper_shadow_ratio >= hi_shadow
        )
    )
    if high_vol_fade:
        vp_flags.append("HIGH_VOL_FADE_OR_LONG_UPPER_SHADOW")
    if true_upward_gap:
        vp_flags.append("UPWARD_GAP_HELD_5D" if gap_held_5d else "UPWARD_GAP_PARTIAL_OR_FILLED")
    if (
        vol_ratio_20 is not None
        and vol_ratio_20 < 0.75
        and day_ret is not None
        and day_ret <= -0.03
    ):
        vp_flags.append("LOW_VOL_SHARP_DROP_WEAK_BID")

    quadrant = "NEUTRAL_OR_INSUFFICIENT"
    quadrant_cn = "信号中性 / 市场反应不显著"
    if fundamental_signal == "POSITIVE":
        if (car_value is not None and car_value <= car_neg) or high_vol_fade:
            quadrant = "GOOD_NEWS_PRICED_IN_WARN"
            quadrant_cn = "利好兑现 / 预期提前透支预警（业绩偏强但公告后价格走弱或放量回落）"
        elif car_value is not None and car_value >= car_pos:
            quadrant = "POSITIVE_SURPRISE_CONFIRMED"
            quadrant_cn = "正面预期差确认（业绩偏强且公告后获超额收益承接）"
    elif fundamental_signal == "NEGATIVE":
        if car_value is not None and car_value >= car_pos:
            quadrant = "BAD_NEWS_EXHAUSTION_WATCH"
            quadrant_cn = "利空出尽观察（业绩偏弱但公告后股价走强，存在预期已提前计价可能）"
        elif car_value is not None and car_value <= car_neg:
            quadrant = "WEAK_FUNDAMENTALS_CONFIRMED"
            quadrant_cn = "业绩与价格双弱确认（业绩偏弱且公告后继续跑输基准）"

    return {
        "status": "COMPUTED",
        "notice_date": notice_date,
        "event_day": ev["date"],
        "fundamental_signal": fundamental_signal,
        "car_window": car_value,
        "open_gap_pct": round(open_gap_pct, 4) if open_gap_pct is not None else None,
        "close_vs_open_pct": (
            round(close_vs_open_pct, 4) if close_vs_open_pct is not None else None
        ),
        "day_return": round(day_ret, 4) if day_ret is not None else None,
        "upper_shadow_ratio": round(upper_shadow_ratio, 4),
        "volume_ratio_20d": round(vol_ratio_20, 3) if vol_ratio_20 is not None else None,
        "true_upward_gap": true_upward_gap,
        "gap_held_5d": gap_held_5d,
        "volume_price_flags": vp_flags,
        "wyckoff_reference": wyckoff_context,
        "quadrant": quadrant,
        "quadrant_cn": quadrant_cn,
    }


# ---------------------------------------------------------------------------
# Branch B2-a: Company guidance quantitative analysis
# ---------------------------------------------------------------------------


def evaluate_company_guidance(
    news_result: Any,
    *,
    bars_hfq: Sequence[Mapping[str, Any]],
    index_bars: Sequence[Mapping[str, Any]],
    implied_g5_range: tuple[float, float] | None,
    neutral_g5_point: float | None,
    config: V2Config,
) -> dict[str, Any]:
    events = list(news_result.events) if hasattr(news_result, "events") else []
    guidance_events = [ev for ev in events if ev.catalyst_type == "COMPANY_GUIDANCE"]
    other_events = [ev for ev in events if ev.catalyst_type != "COMPANY_GUIDANCE"]

    as_of = date.fromisoformat(config.as_of_date)
    recent_cutoff = (
        as_of - timedelta(days=int(config.guidance.get("recent_highlight_days", 180)))
    ).isoformat()

    event_cars: dict[str, float | None] = {}
    if guidance_events and bars_hfq and index_bars:
        car_res = event_study_car(
            [ev.published_at for ev in guidance_events[:6]],
            bars_hfq,
            index_bars,
            config.base_config,
            cutoff=config.cutoff,
        )
        for row in car_res.get("events") or []:
            event_cars[str(row.get("notice_date"))] = row.get("car")

    enriched: list[dict[str, Any]] = []
    for ev in guidance_events[: int(config.guidance.get("max_records", 12))]:
        item = ev.to_dict()
        item["is_recent"] = ev.published_at >= recent_cutoff
        item["guidance_car"] = event_cars.get(ev.published_at)
        enriched.append(item)

    latest = enriched[0] if enriched else None
    scale_comparison: dict[str, Any] | None = None
    if latest and latest.get("yoy_low") is not None and latest.get("yoy_high") is not None:
        lo, hi = float(latest["yoy_low"]), float(latest["yoy_high"])
        mid = (lo + hi) / 2.0
        stance = "SCALE_REFERENCE_ONLY"
        if neutral_g5_point is not None:
            if lo > neutral_g5_point:
                stance = "GUIDANCE_ABOVE_NEUTRAL_IMPLIED_G5"
            elif hi < neutral_g5_point:
                stance = "GUIDANCE_BELOW_NEUTRAL_IMPLIED_G5"
            else:
                stance = "GUIDANCE_SPANS_NEUTRAL_IMPLIED_G5"
        scale_comparison = {
            "guidance_yoy_interval": [round(lo, 4), round(hi, 4)],
            "guidance_yoy_mid": round(mid, 4),
            "implied_g5_band": list(implied_g5_range) if implied_g5_range else None,
            "neutral_g5_point": neutral_g5_point,
            "directional_stance": stance,
            "caveat": (
                "业绩预告为单期同比增速，两阶段模型隐含的为未来 5 年复合增速；"
                "两者时间尺度不同，仅作盈利加速度方向参照，不构成错价判定。"
            ),
        }

    return {
        "identity": "COMPANY_GUIDANCE",
        "not_market_consensus": True,
        "port_meta": news_result.to_dict() if hasattr(news_result, "to_dict") else {},
        "status": "AVAILABLE" if enriched else "NO_DISCLOSED_GUIDANCE",
        "guidance_count": len(enriched),
        "other_news_signal_count": len(other_events),
        "latest_guidance": latest,
        "records": enriched,
        "other_signals": [ev.to_dict() for ev in other_events[:8]],
        "scale_comparison": scale_comparison,
        "note": (
            "公司业绩预告按严格公告日 PIT 过滤并按 (代码,报告期,预告类型) 去重，"
            "确保多篇媒体转述同一公告不伪增独立样本；绝不改称市场一致预期。"
        ),
    }


# ---------------------------------------------------------------------------
# ETF dedicated branch (guard: DCF_NOT_APPLICABLE_ETF)
# ---------------------------------------------------------------------------


def _compute_trailing_returns(
    bars_hfq: Sequence[Mapping[str, Any]],
    index_bars: Sequence[Mapping[str, Any]],
    as_of_date: str,
) -> dict[str, Any]:
    assert_price_basis("HFQ", "RETURN")
    s_bars = [b for b in sorted(bars_hfq, key=lambda x: str(x["date"])) if b["date"] <= as_of_date]
    i_bars = {str(b["date"]): float(b["close"]) for b in index_bars if b["date"] <= as_of_date}
    if len(s_bars) < 2:
        return {"status": "INSUFFICIENT_BARS"}

    closes = [float(b["close"]) for b in s_bars]
    dates = [str(b["date"]) for b in s_bars]

    def _ret(lookback: int) -> float | None:
        if len(closes) <= lookback:
            return None
        base = closes[-1 - lookback]
        return (closes[-1] / base - 1.0) if base > 0 else None

    def _excess(lookback: int) -> float | None:
        r = _ret(lookback)
        if r is None:
            return None
        d_end = dates[-1]
        d_start = dates[-1 - lookback]
        if d_end not in i_bars or d_start not in i_bars or i_bars[d_start] <= 0:
            return None
        ir = i_bars[d_end] / i_bars[d_start] - 1.0
        return r - ir

    # Max drawdown over trailing 120 trading days
    tail = closes[-120:]
    peak = tail[0]
    mdd = 0.0
    for c in tail:
        if c > peak:
            peak = c
        if peak > 0:
            dd = c / peak - 1.0
            if dd < mdd:
                mdd = dd

    ret_20 = _ret(20)
    ret_60 = _ret(60)
    ex_20 = _excess(20)
    ex_60 = _excess(60)
    return {
        "status": "COMPUTED",
        "as_of_bar_date": dates[-1],
        "return_20d": round(ret_20, 4) if ret_20 is not None else None,
        "return_60d": round(ret_60, 4) if ret_60 is not None else None,
        "excess_20d_vs_hs300": round(ex_20, 4) if ex_20 is not None else None,
        "excess_60d_vs_hs300": round(ex_60, 4) if ex_60 is not None else None,
        "max_drawdown_120d": round(mdd, 4),
    }


# ---------------------------------------------------------------------------
# Per-security orchestration
# ---------------------------------------------------------------------------


def build_v2_security_report(
    entry: Mapping[str, Any],
    *,
    index_bars: Sequence[Mapping[str, Any]],
    config: V2Config,
    consensus_port: ExternalConsensusPort,
    news_port: NewsExpectationPort,
    context_port: ContextAnchorPort | None = None,
    journal_entries: Sequence[Mapping[str, Any]] = (),
    allow_demo_journal: bool = False,
) -> dict[str, Any]:
    symbol = str(entry["symbol"])
    name = str(entry["name"])
    kind = str(entry["kind"]).upper()
    group = str(entry.get("group") or "OTHER")
    role = str(entry.get("role") or "RESEARCH")
    sector = str(entry.get("sector") or "")
    supply_sector = entry.get("supply_ledger_sector")

    bars_hfq: list[Mapping[str, Any]] = [
        b
        for b in cast(Sequence[Mapping[str, Any]], entry.get("bars") or [])
        if str(b.get("date") or "") <= config.as_of_date
    ]
    snapshot = cast(Mapping[str, Any], entry.get("snapshot") or {})
    price_unadj = snapshot.get("price_unadjusted")

    # Guards: HFQ gap check
    assert_price_basis("HFQ", "RETURN")
    gaps = hfq_gap_guard(
        bars_hfq, threshold=-abs(float(config.base_config.guards["max_daily_gap_abs"]))
    )
    trailing_perf = _compute_trailing_returns(bars_hfq, index_bars, config.as_of_date)

    # Port 1: External consensus (Branch A)
    cons_res = consensus_port.fetch_vintages(symbol, as_of_date=config.as_of_date)
    branch_a: dict[str, Any] = {
        "status": cons_res.status,
        "reason": cons_res.reason,
        "adapter_name": cons_res.adapter_name,
        "value": None,
        "standardized_surprise": None,
        "raw_eps_diff": None,
        "note": cons_res.note,
    }

    # Port 3: Cross-IDEA read-only context anchor
    context = (
        context_port.load_context(symbol, as_of_date=config.as_of_date, supply_sector=supply_sector)
        if context_port is not None
        else None
    )
    macro_k = compute_macro_anchored_k(context, config)
    k_macro_ref = float(macro_k["k_anchor"])

    # Port 2: News / guidance expectation feed
    news_res = news_port.fetch_signals(symbol, as_of_date=config.as_of_date)

    # -----------------------------------------------------------------------
    # ETF path: explicit guard DCF_NOT_APPLICABLE_ETF
    # -----------------------------------------------------------------------
    if kind == "ETF":
        branch_b1: dict[str, Any] = {
            "status": "NOT_APPLICABLE_ETF",
            "reason": "ETF_HAS_NO_SINGLE_COMPANY_EPS_SUE",
            "sue": {"status": "NOT_APPLICABLE_ETF", "latest": None, "n_computed": 0},
            "car": {"status": "NOT_APPLICABLE_ETF", "summary": {"n_computed": 0, "mean_car": None}},
            "reaction_quadrant": {
                "status": "NOT_APPLICABLE_ETF",
                "quadrant": "NEUTRAL_OR_INSUFFICIENT",
                "quadrant_cn": "ETF 不适用单公司财报预期差四象限",
            },
        }
        branch_b2a: dict[str, Any] = {
            "identity": "COMPANY_GUIDANCE",
            "status": "NOT_APPLICABLE_ETF",
            "reason": "ETF_HAS_NO_COMPANY_GUIDANCE",
            "guidance_count": 0,
            "latest_guidance": None,
            "port_meta": news_res.to_dict(),
        }
        branch_b2b = evaluate_frozen_expectations(
            journal_entries,
            symbol=symbol,
            as_of_date=config.as_of_date,
            implied_interval=None,
            allow_demo_templates=allow_demo_journal,
        )
        branch_c: dict[str, Any] = {
            "guard": "DCF_NOT_APPLICABLE_ETF",
            "model": "ETF_INDEX_VALUATION_AND_FLOW_CARD",
            "status": "NOT_APPLICABLE_ETF",
            "reason": "ETF 不能硬套单公司 FCFE-DCF，改展示跟踪指数估值/宏观 ERP 与份额供需只读卡",
            "macro_anchor": macro_k,
            "trailing_performance": trailing_perf,
            "hard_supply_reference": (
                {
                    "direction": context.wyckoff_hard_supply_direction,
                    "summary_cn": context.wyckoff_hard_supply_summary,
                }
                if context is not None
                else None
            ),
            "wyckoff_reference": (
                {
                    "as_of": context.wyckoff_as_of,
                    "state_cn": context.wyckoff_state_cn,
                    "position": context.wyckoff_position,
                    "position_label": context.wyckoff_position_label,
                }
                if context is not None and context.wyckoff_status == "AVAILABLE"
                else None
            ),
            "implied_g5_range": None,
            "overlap_verdict": "NOT_APPLICABLE_ETF",
        }
        return {
            "schema_id": V2_OUTPUT_SCHEMA_ID,
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "calibration_status": CALIBRATION,
            "param_status": CALIBRATION,
            "live_execution_blocked": True,
            "broker_connected": False,
            "symbol": symbol,
            "name": name,
            "kind": kind,
            "group": group,
            "role": role,
            "sector": sector,
            "as_of_date": config.as_of_date,
            "hfq_gap_count": len(gaps),
            "multiples": {
                "price_unadjusted": price_unadj,
                "price_basis": "UNADJUSTED",
                "turnover_rate_pct": snapshot.get("turnover_rate_pct"),
                "pe_ttm_snapshot": None,
                "pb_snapshot": None,
                "note": "ETF 无单公司 PE/PB，仅展示不复权净值参考价与换手率",
            },
            "branch_a": branch_a,
            "branch_b1": branch_b1,
            "branch_b2a_guidance": branch_b2a,
            "branch_b2b_journal": branch_b2b,
            "branch_c": branch_c,
            "context_anchor": context.to_dict() if context is not None else None,
            "valuation_premises": {
                "asset_class_guard": "DCF_NOT_APPLICABLE_ETF",
                "core_questions": [
                    f"{name} 跟踪指数的宏观风险溢价与行业供需阶段是否支撑当前估值中枢？",
                    "ETF 份额申赎流与价格位置是否存在背离（需待深交所/上交所份额流连续累计）？",
                ],
                "unknowns": [
                    "未计算指数成分股汇总的一致预期（Branch A=NOT_TESTABLE）",
                    "ETF 不适用单公司两阶段 DCF 模型",
                ],
            },
        }

    # -----------------------------------------------------------------------
    # Stock / Financial path
    # -----------------------------------------------------------------------
    financials_raw = cast(Sequence[Mapping[str, Any]], entry.get("financials") or [])
    # Strict PIT truncation of financial rows
    financials_pit = [
        row
        for row in financials_raw
        if row.get("notice_date") and str(row["notice_date"])[:10] < config.as_of_date
    ]
    total_shares: Any = snapshot.get("total_shares")
    if (
        (total_shares is None or total_shares <= 0)
        and snapshot.get("total_mcap_yi")
        and price_unadj
    ):
        total_shares = float(snapshot["total_mcap_yi"]) * 1e8 / float(price_unadj)

    ttm_info = reconstruct_ttm(financials_pit)
    ttm_np = float(ttm_info["ttm_net_profit"]) if ttm_info else None
    eps_ttm = (
        (ttm_np / float(total_shares))
        if (ttm_np is not None and total_shares and total_shares > 0)
        else None
    )

    multiples_entry: dict[str, Any] = dict(entry)
    multiples_entry["financials"] = financials_pit
    if snapshot.get("total_shares") is None and total_shares:
        multiples_entry["snapshot"] = {**snapshot, "total_shares": total_shares}
    multiples = _multiples(multiples_entry, eps_ttm)

    # Branch B1: Quarterly series + SUE + CAR + 4-quadrant reaction audit
    q_series = (
        derive_quarterly_series(financials_pit, float(total_shares), cutoff=config.cutoff)
        if total_shares and total_shares > 0
        else []
    )
    sue_res = (
        sue_series(q_series, config.base_config)
        if q_series
        else {"status": "INSUFFICIENT_DATA", "latest": None, "n_computed": 0, "series": []}
    )
    notice_dates = sorted(
        {str(r["notice_date"])[:10] for r in financials_pit if r.get("notice_date")},
        reverse=True,
    )[: int(config.base_config.event.get("max_events", 8))]
    car_res = event_study_car(
        notice_dates,
        bars_hfq,
        index_bars,
        config.base_config,
        cutoff=config.cutoff,
    )

    latest_sue_obj = cast(Mapping[str, Any], sue_res.get("latest") or {})
    latest_sue_val = latest_sue_obj.get("sue")
    latest_notice = latest_sue_obj.get("notice_date") or (notice_dates[0] if notice_dates else None)
    latest_car_val: float | None = None
    for ev_row in car_res.get("events") or []:
        if ev_row.get("notice_date") == latest_notice:
            latest_car_val = ev_row.get("car")
            break
    if latest_car_val is None and (car_res.get("events") or []):
        latest_car_val = (car_res["events"][0]).get("car")

    rq_cfg = config.reaction_quadrant
    fund_sig = "UNKNOWN"
    if isinstance(latest_sue_val, int | float):
        if latest_sue_val >= float(rq_cfg.get("sue_positive_min", 0.5)):
            fund_sig = "POSITIVE"
        elif latest_sue_val <= float(rq_cfg.get("sue_negative_max", -0.5)):
            fund_sig = "NEGATIVE"
        else:
            fund_sig = "NEUTRAL"

    wyckoff_ref = (
        {
            "as_of": context.wyckoff_as_of,
            "state_cn": context.wyckoff_state_cn,
            "position": context.wyckoff_position,
            "position_label": context.wyckoff_position_label,
            "latest_bar_code": context.wyckoff_latest_bar_code,
            "latest_bar_label": context.wyckoff_latest_bar_label,
        }
        if context is not None and context.wyckoff_status == "AVAILABLE"
        else None
    )
    reaction = audit_event_reaction_quadrant(
        bars_hfq,
        notice_date=latest_notice,
        fundamental_signal=fund_sig,
        car_value=latest_car_val,
        config=config,
        wyckoff_context=wyckoff_ref,
    )
    branch_b1 = {
        "status": (
            "COMPUTED"
            if (
                sue_res.get("n_computed", 0) > 0
                or (car_res.get("summary") or {}).get("n_computed", 0) > 0
            )
            else "PARTIAL"
        ),
        "ttm": ttm_info,
        "sue": sue_res,
        "car": car_res,
        "reaction_quadrant": reaction,
        "earnings_gaps_reference": (
            list(context.recent_earnings_gaps)
            if context is not None and context.earnings_gap_status == "AVAILABLE"
            else []
        ),
        "trailing_performance": trailing_perf,
    }

    # Branch C: Financial PB-ROE vs Non-financial two-stage + macro anchor + optional DDM
    hist_growth = _historical_growth_interval(financials_pit)
    dividends_raw = cast(Sequence[Mapping[str, Any]], entry.get("dividends") or [])
    ddm_view = evaluate_dividend_ddm_view(
        dividends_raw,
        float(price_unadj) if price_unadj is not None else None,
        as_of_date=config.as_of_date,
        k_reference=k_macro_ref,
        config=config,
    )

    implied_interval_for_journal: tuple[float, float] | None = None
    implied_g5_range: tuple[float, float] | None = None
    neutral_g5_point: float | None = None
    premises_scenarios: dict[str, Any] = {}
    branch_c = {}

    if kind == "FINANCIAL":
        pb_val = multiples.get("pb_snapshot") or multiples.get("pb_model")
        roe_raw = multiples.get("roe_latest")
        roe_ratio = (
            (float(roe_raw) / 100.0)
            if (roe_raw is not None and abs(float(roe_raw)) > 1.0)
            else (float(roe_raw) if roe_raw is not None else None)
        )
        if pb_val and pb_val > 0 and roe_ratio and roe_ratio > 0:
            pb_cfg = config.base_config.pb_roe
            pbr = pb_roe_analysis(
                float(pb_val),
                roe_ratio,
                k_grid=[float(x) for x in pb_cfg["k_grid"]],
                g_grid=[float(x) for x in pb_cfg["g_grid"]],
                roe_band=(
                    float(pb_cfg["plausible_roe_band"][0]),
                    float(pb_cfg["plausible_roe_band"][1]),
                ),
                primary={"k": float(pb_cfg["primary"]["k"]), "g": float(pb_cfg["primary"]["g"])},
                rel_tol=float(config.base_config.guards["pb_rel_tol"]),
            )
            neutral_g = float(pb_cfg["primary"]["g"])
            macro_implied_roe = (
                float(pb_val) * (k_macro_ref - neutral_g) + neutral_g
                if k_macro_ref > neutral_g
                else None
            )
            if pbr.get("implied_roe_range"):
                implied_interval_for_journal = (
                    float(pbr["implied_roe_range"][0]),
                    float(pbr["implied_roe_range"][1]),
                )
            branch_c = {
                "guard": "DCF_NOT_APPLICABLE_FINANCIAL",
                "model": "PB_ROE_REVERSE",
                "status": "COMPUTED",
                "analysis": pbr,
                "macro_anchor": {
                    **macro_k,
                    "implied_roe_at_macro_k": (
                        round(macro_implied_roe, 6) if macro_implied_roe is not None else None
                    ),
                    "note": (
                        "在宏观 10Y 国债锚定参考 k 下的条件隐含永续 ROE，仅作分子/分母拆解对照。"
                    ),
                },
                "ddm_dividend_view": ddm_view,
                "overlap_verdict": "OVERLAPPING_INCONCLUSIVE",
            }
        else:
            branch_c = {
                "guard": "DCF_NOT_APPLICABLE_FINANCIAL",
                "model": "PB_ROE_REVERSE",
                "status": "INSUFFICIENT_DATA",
                "reason": "MISSING_PB_OR_ROE",
                "macro_anchor": macro_k,
                "ddm_dividend_view": ddm_view,
                "overlap_verdict": "INSUFFICIENT_DATA",
            }
    else:
        two_cfg = config.base_config.two_stage
        primary = cast(Mapping[str, Any], two_cfg["primary"])
        if eps_ttm is None or eps_ttm <= 0 or price_unadj is None or float(price_unadj) <= 0:
            branch_c = {
                "guard": "NON_POSITIVE_EPS_OR_PRICE",
                "model": "TWO_STAGE_EPS_FCFE",
                "status": "NOT_APPLICABLE",
                "reason": (
                    "NON_POSITIVE_TTM_EPS" if (eps_ttm is None or eps_ttm <= 0) else "INVALID_PRICE"
                ),
                "implied_g5_range": None,
                "neutral_g5_point": None,
                "macro_anchor": macro_k,
                "ddm_dividend_view": ddm_view,
                "independent_growth_interval": hist_growth.get("interval"),
                "overlap_verdict": "NOT_APPLICABLE",
            }
        else:
            px = float(price_unadj)
            g_term = float(primary["g_term"])
            conv = float(primary["conversion"])
            years = int(two_cfg["horizon_years"])
            grid = reverse_two_stage_grid(
                eps_ttm,
                px,
                k_grid=[float(x) for x in two_cfg["k_grid"]],
                g5_grid=[float(x) for x in two_cfg["g5_grid"]],
                g_term=g_term,
                conversion=conv,
                years=years,
                rel_tol=float(two_cfg["rel_tol"]),
            )
            if grid.get("implied_g5_range"):
                implied_g5_range = (
                    float(grid["implied_g5_range"][0]),
                    float(grid["implied_g5_range"][1]),
                )
                implied_interval_for_journal = implied_g5_range

            # Conditional solves: static neutral k=9% vs macro-anchored k
            g_min = float(min(two_cfg["g5_grid"]))
            g_max = float(two_cfg.get("g5_max_solve", 0.90))
            neutral_solve = solve_implied_growth(
                eps_ttm,
                px,
                k=float(primary["k"]),
                g_term=g_term,
                conversion=conv,
                years=years,
                g_min=g_min,
                g_max=g_max,
            )
            neutral_g5_point = neutral_solve.get("implied_g5")

            macro_solve = solve_implied_growth(
                eps_ttm,
                px,
                k=k_macro_ref,
                g_term=g_term,
                conversion=conv,
                years=years,
                g_min=g_min,
                g_max=g_max,
            )

            # Three scenarios
            for sc_name, sc_params in config.base_config.scenarios.items():
                sc_map = cast(Mapping[str, Any], sc_params)
                sc_k = float(sc_map["k"])
                sc_conv = float(sc_map["conversion"])
                sc_gt = float(sc_map["g_term"])
                sc_solve = solve_implied_growth(
                    eps_ttm,
                    px,
                    k=sc_k,
                    g_term=sc_gt,
                    conversion=sc_conv,
                    years=years,
                    g_min=g_min,
                    g_max=g_max,
                )
                hist_mid: float | None = None
                if hist_growth.get("interval"):
                    hist_mid = statistics.fmean(hist_growth["interval"])
                fair_at_hist = (
                    two_stage_value_per_share(eps_ttm, hist_mid, sc_k, sc_gt, sc_conv, years)
                    if hist_mid is not None and -0.9 < hist_mid < 0.95
                    else None
                )
                premises_scenarios[sc_name] = {
                    "k": sc_k,
                    "conversion": sc_conv,
                    "g_term": sc_gt,
                    "solve_status": sc_solve["status"],
                    "implied_g5": (
                        round(sc_solve["implied_g5"], 4)
                        if sc_solve.get("implied_g5") is not None
                        else None
                    ),
                    "fair_value_at_hist_mid": (
                        round(fair_at_hist, 2) if fair_at_hist is not None else None
                    ),
                }

            # Honest band overlap check (full feasible band vs historical reference band)
            ind_band = hist_growth.get("interval")
            overlap_verdict = "INSUFFICIENT_REFERENCE_BAND"
            if implied_g5_range and ind_band:
                if ind_band[1] < implied_g5_range[0]:
                    overlap_verdict = "REFERENCE_BELOW_FEASIBLE_BAND"
                elif ind_band[0] > implied_g5_range[1]:
                    overlap_verdict = "REFERENCE_ABOVE_FEASIBLE_BAND"
                else:
                    overlap_verdict = "OVERLAPPING_INCONCLUSIVE"

            cond_comp: dict[str, Any] | None = None
            if neutral_g5_point is not None and ind_band:
                if neutral_g5_point < ind_band[0]:
                    stance = "BELOW_HISTORICAL_BAND"
                elif neutral_g5_point > ind_band[1]:
                    stance = "ABOVE_HISTORICAL_BAND"
                else:
                    stance = "WITHIN_HISTORICAL_BAND"
                cond_comp = {
                    "stance": stance,
                    "neutral_g5": round(neutral_g5_point, 4),
                    "macro_anchor_g5": (
                        round(macro_solve["implied_g5"], 4)
                        if macro_solve.get("implied_g5") is not None
                        else None
                    ),
                    "historical_band": [round(ind_band[0], 4), round(ind_band[1], 4)],
                    "note": "仅在给定贴现率下成立的条件观察，不构成错价结论。",
                }

            branch_c = {
                "guard": None,
                "model": "TWO_STAGE_EPS_FCFE",
                "status": grid["status"],
                "grid": grid,
                "implied_g5_range": list(implied_g5_range) if implied_g5_range else None,
                "neutral_g5_point": (
                    round(neutral_g5_point, 4) if neutral_g5_point is not None else None
                ),
                "macro_anchor": {
                    **macro_k,
                    "solve_status": macro_solve["status"],
                    "implied_g5_at_macro_k": (
                        round(macro_solve["implied_g5"], 4)
                        if macro_solve.get("implied_g5") is not None
                        else None
                    ),
                    "delta_g5_vs_static_9pct": (
                        round(macro_solve["implied_g5"] - neutral_g5_point, 4)
                        if (
                            macro_solve.get("implied_g5") is not None
                            and neutral_g5_point is not None
                        )
                        else None
                    ),
                },
                "scenarios": premises_scenarios,
                "independent_growth": hist_growth,
                "independent_growth_interval": ind_band,
                "overlap_verdict": overlap_verdict,
                "conditional_comparison": cond_comp,
                "ddm_dividend_view": ddm_view,
            }

    # Branch B2-a: Company guidance quantitative analysis
    branch_b2a = evaluate_company_guidance(
        news_res,
        bars_hfq=bars_hfq,
        index_bars=index_bars,
        implied_g5_range=implied_g5_range,
        neutral_g5_point=neutral_g5_point,
        config=config,
    )

    # Branch B2-b: Pre-frozen personal expectation journal
    actual_yoy = None
    if financials_pit:
        latest_fin = sorted(financials_pit, key=lambda r: str(r["report_date"]))[-1]
        raw_yoy = latest_fin.get("net_profit_yoy")
        if raw_yoy is not None:
            actual_yoy = float(raw_yoy) / 100.0
    branch_b2b = evaluate_frozen_expectations(
        journal_entries,
        symbol=symbol,
        as_of_date=config.as_of_date,
        implied_interval=implied_interval_for_journal,
        actual_value=actual_yoy,
        allow_demo_templates=allow_demo_journal,
    )

    # Valuation premises for downstream IDEA-009 thesis audit
    supply_note = None
    if context is not None and context.supply_sector:
        sign_lbl = "已签认" if context.supply_signed_off else "未签认模板"
        balance_note = (
            "，预计平衡点 " + context.balance_quarter_label if context.balance_quarter_label else ""
        )
        supply_note = (
            f"包 D 行业供需（{context.supply_sector} · {sign_lbl}）："
            f"{context.supply_stage_cn or '未知'}"
            f"{balance_note}；"
            "按《趋势天哥》提前 3~6 个月定价纪律，需关注预期是否提前计价。"
        )

    premises: dict[str, Any] = {
        "schema_id": "idea005.valuation-premises@0.2",
        "model": branch_c["model"],
        "asset_class_guard": branch_c.get("guard"),
        "overlap_verdict": branch_c.get("overlap_verdict"),
        "scenarios": premises_scenarios,
        "macro_k_reference": macro_k["k_anchor"],
        "reaction_quadrant": reaction["quadrant"],
        "supply_lead_reminder": supply_note,
        "unknowns": [
            "外部一致预期缺失（Branch A = NOT_TESTABLE）",
            "贴现率与风险溢价未被唯一识别，可行带较宽",
            "终端价值对永续增速与现金流转换率高度敏感",
            *(
                ["尚未录入经用户签认的事前冻结预期（Branch B2-b）"]
                if branch_b2b["status"] != "USER_SIGNED_ACTIVE"
                else []
            ),
        ],
    }

    report: dict[str, Any] = {
        "schema_id": V2_OUTPUT_SCHEMA_ID,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "calibration_status": CALIBRATION,
        "param_status": CALIBRATION,
        "live_execution_blocked": True,
        "broker_connected": False,
        "symbol": symbol,
        "name": name,
        "kind": kind,
        "group": group,
        "role": role,
        "sector": sector,
        "as_of_date": config.as_of_date,
        "hfq_gap_count": len(gaps),
        "multiples": multiples,
        "branch_a": branch_a,
        "branch_b1": branch_b1,
        "branch_b2a_guidance": branch_b2a,
        "branch_b2b_journal": branch_b2b,
        "branch_c": branch_c,
        "context_anchor": context.to_dict() if context is not None else None,
        "valuation_premises": premises,
    }
    report["signal_vector"] = adapt_expectation_v2(report).to_dict()
    return report


def build_v2_workbench(
    cache: Mapping[str, Any],
    config: V2Config,
    *,
    consensus_port: ExternalConsensusPort | None = None,
    news_port: NewsExpectationPort | None = None,
    context_port: ContextAnchorPort | None = None,
    journal_entries: Sequence[Mapping[str, Any]] = (),
    allow_demo_journal: bool = False,
) -> dict[str, Any]:
    """Run IDEA-005 V2 across all securities in ``cache``."""

    cons = consensus_port or NullFreeConsensusAdapter()
    securities_map = cast(Mapping[str, Mapping[str, Any]], cache.get("securities") or {})
    if news_port is None:
        guid_map = {sym: (entry.get("guidance") or []) for sym, entry in securities_map.items()}
        news_p: NewsExpectationPort = NoticeAndManualExpectationAdapter(guidance_by_symbol=guid_map)
    else:
        news_p = news_port

    index_bars = cast(Sequence[Mapping[str, Any]], (cache.get("index") or {}).get("bars") or [])

    reports: dict[str, Any] = {}
    group_counts: dict[str, int] = {}
    kind_counts: dict[str, int] = {}
    quadrant_counts: dict[str, int] = {}

    for sym, entry in securities_map.items():
        rep = build_v2_security_report(
            entry,
            index_bars=index_bars,
            config=config,
            consensus_port=cons,
            news_port=news_p,
            context_port=context_port,
            journal_entries=journal_entries,
            allow_demo_journal=allow_demo_journal,
        )
        reports[sym] = rep
        g = str(rep["group"])
        k = str(rep["kind"])
        q = str(rep["branch_b1"]["reaction_quadrant"]["quadrant"])
        group_counts[g] = group_counts.get(g, 0) + 1
        kind_counts[k] = kind_counts.get(k, 0) + 1
        quadrant_counts[q] = quadrant_counts.get(q, 0) + 1

    payload: dict[str, Any] = {
        "schema": V2_WORKBENCH_SCHEMA,
        "schema_id": V2_OUTPUT_SCHEMA_ID,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "calibration_status": CALIBRATION,
        "param_status": CALIBRATION,
        "live_execution_blocked": True,
        "broker_connected": False,
        "empirical_validation": "NOTRUN",
        "as_of_date": config.as_of_date,
        "cutoff": config.cutoff.isoformat(),
        "n_securities": len(reports),
        "ports": {
            "external_consensus": {
                "adapter": cons.adapter_name,
                "status": "NOT_TESTABLE",
                "ready_for_paid_plugin": True,
            },
            "news_expectation": {
                "adapter": news_p.adapter_name,
                "status": "OFFICIAL_GUIDANCE_ACTIVE_NEWS_SLOT_READY",
                "ready_for_news_plugin": True,
            },
            "context_anchor": {
                "adapter": context_port.adapter_name if context_port is not None else "NONE",
                "status": "ATTACHED" if context_port is not None else "DEGRADED_NONE",
            },
        },
        "summary": {
            "group_counts": group_counts,
            "kind_counts": kind_counts,
            "reaction_quadrant_counts": quadrant_counts,
            "branch_a_all_not_testable": all(
                r["branch_a"]["status"] == "NOT_TESTABLE" for r in reports.values()
            ),
            "all_hfq_zero_gaps": all(r["hfq_gap_count"] == 0 for r in reports.values()),
        },
        "securities": reports,
        "parameter_debt_ledger": list(config.raw.get("parameter_debt_ledger") or []),
    }

    forbidden_hits = scan_forbidden_terms(payload, config.forbidden_terms)
    payload["forbidden_term_audit"] = {
        "passed": len(forbidden_hits) == 0,
        "hit_count": len(forbidden_hits),
        "hits": forbidden_hits,
    }
    return payload
