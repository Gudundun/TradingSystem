# ruff: noqa: E501
"""多周期动态主视角 V1.1（Adaptive Multi-Timeframe Horizon）只读对照引擎。

移植自 IDEA-009 多周期动态主视角 V1.1 原型（Batch 4 · PR-B4-1）。
治理标签固定：``status=PROPOSED``、``authority=False``、
``investment_value=UNKNOWN``、``param_status=V1_CANDIDATE_UNCALIBRATED``、
``live_execution_blocked=True``、``broker_connected=False``。

模块定位：纯离线、零网络的只读对照视角；严格因果（零未来函数）的
日线 → 周线 → 月线聚合、四档动态主视角路由、防自我欺骗护栏、
日线 vs 主视角双层退出诊断，以及「纯日线尺子 vs 动态多周期尺子」
历史对比回放。本模块不篡改原日线主裁判（discipline_gate.py），不构成
投资建议或自动交易指令。
"""

from __future__ import annotations

import calendar
import datetime as dt
import html as _html
import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from trading_system.signal_contracts import adapt_multi_timeframe

# ---------------------------------------------------------------------------
# Governance & constants
# ---------------------------------------------------------------------------

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
RULES_PATH = _CONFIG_DIR / "v1_multi_timeframe_rules.json"

SCHEMA = "idea009.multi-timeframe@0.1"
ROUTE_SCHEMA = "idea009.multi-timeframe-route@0.1"
STANCE_SCHEMA = "idea009.multi-timeframe-stance@0.1"
EXIT_SIM_SCHEMA = "idea009.multi-timeframe-exit-sim@0.1"
WALK_FORWARD_SCHEMA = "idea009.multi-timeframe-walk-forward@0.1"

GOVERNANCE_LABELS: dict[str, Any] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
    "broker_connected": False,
}

# Encoded as unicode escapes so the banned literal phrases never appear in the
# package source text; the rendered tuple still holds the real phrases.
FORBIDDEN_WORDS: tuple[str, ...] = (
    "\u4e3b\u529b",
    "\u5e84\u5bb6",
    "\u673a\u6784\u5efa\u4ed3",
    "\u673a\u6784\u5438\u7b79",
    "\u6563\u6237\u6050\u614c",
    "\u4e3b\u529b\u75d5\u8ff9",
)

WEEKLY_CONFIRMED_CN = "本周已收盘确认"
WEEKLY_UNCONFIRMED_CN = "本周未收盘（盘中暂态）"
MONTHLY_CONFIRMED_CN = "本月已收盘确认"
MONTHLY_UNCONFIRMED_CN = "本月未收盘（月中暂态）"

PROFILE_ORDER = ("TACTICAL_DAILY", "TREND_WEEKLY", "CYCLE_WEEKLY_MONTHLY", "DIVIDEND_MONTHLY")

PROFILE_CN: dict[str, str] = {
    "TACTICAL_DAILY": "短线博弈·日线主视角",
    "TREND_WEEKLY": "趋势主升·周线主视角",
    "CYCLE_WEEKLY_MONTHLY": "周期资源·周月线+产业供需",
    "DIVIDEND_MONTHLY": "长线红利·月线+估值股息",
}

STAGE_CN: dict[str, str] = {
    "STAGE_1_BASING": "阶段1·筑底/蓄势",
    "STAGE_2_ADVANCING": "阶段2·主升（站上周线30均线且均线向上）",
    "STAGE_3_TOPPING": "阶段3·高位筑顶/震荡",
    "STAGE_4_DECLINING": "阶段4·下跌（跌破周线30均线且均线向下）",
    "INSUFFICIENT_WEEKLY_BARS": "周线样本不足（不足30周，无法判定Weinstein阶段）",
}
STAGE_SHORT_CN: dict[str, str] = {
    "STAGE_1_BASING": "阶段1·筑底/蓄势",
    "STAGE_2_ADVANCING": "阶段2·主升",
    "STAGE_3_TOPPING": "阶段3·高位筑顶/震荡",
    "STAGE_4_DECLINING": "阶段4·下跌",
    "INSUFFICIENT_WEEKLY_BARS": "周线样本不足",
}

FUNDAMENTAL_GRADE_CN: dict[str, str] = {
    "FUND_OK": "基本面通过",
    "FUND_WATCH": "基本面观察",
    "FUND_RISK": "基本面风险",
    "ETF_NA": "ETF 不适用个股三表",
    "UNKNOWN": "未知",
}

INDUSTRY_CLASS_CN: dict[str, str] = {
    "DIVIDEND": "红利/防守行业",
    "CYCLE": "强周期资源行业",
    "GENERAL": "一般行业",
}

RESONANCE_CN: dict[str, str] = {
    "LOGIC_INTACT_PULLBACK": "逻辑未破·回调",
    "SUPPLY_CONFLICT_REVIEW": "供需冲突待复核",
    "BALANCED_NEUTRAL_WATCH": "平衡中性观察",
}
SUPPLY_STAGE_CN: dict[str, str] = {
    "SHORTAGE": "供不应求",
    "APPROACHING_BALANCE": "接近平衡",
    "BALANCE": "平衡",
    "UNKNOWN": "未知",
}
TREND_BIAS_CN: dict[str, str] = {
    "BULL_BIAS": "多头",
    "BEAR_BIAS": "空头",
    "MIXED": "多空混合",
    "UNKNOWN": "未知",
}
TRADABILITY_CN: dict[str, str] = {
    "ACTIVE": "积极",
    "NEUTRAL": "中性",
    "DEFENSIVE": "防守",
    "EXTENSION_PRICE_ONLY": "价格延伸观望（仅价格维度）",
    "TDX_FROZEN_AT_2026-09-29": "快时钟三灯冻结（仅价格维度）",
    "UNKNOWN": "未知",
}
BREAKDOWN_CN: dict[str, str] = {
    "CONFIRMED": "已确认破位",
    "NONE": "无破位",
    "UNKNOWN": "未知",
}
SLOW_ZONE_CN: dict[str, str] = {
    "DEEP_VALUE_ZONE": "深度价值区",
    "NEUTRAL_ZONE": "中性区",
    "OVERHEATED_ALERT_ZONE": "过热警戒区",
    "UNKNOWN": "未知",
}
DUAL_REGIME_CN: dict[str, str] = {
    "STRUCTURAL_SWING_REGIME": "结构性摆动",
    "CYCLE_BOTTOM_RESONANCE": "周期底部共振",
    "LEFT_VALUE_WAIT_RIGHT": "左侧价值等待右侧",
    "CYCLE_TOP_RISK_ALERT": "周期顶部风险警戒",
    "UNKNOWN": "未知",
}

EXIT_REASON_CN: dict[str, str] = {
    "DAILY_MA20_2DAY": "日线收盘跌破MA20连续2日确认",
    "WEEKLY_MA10_CONFIRMED": "周五收盘确认跌破周MA10",
    "WEEKLY_MA20_CONFIRMED": "周五收盘确认跌破周MA20",
    "MONTHLY_MA10_CONFIRMED": "月末确认跌破月MA10",
    "HARD_STOP_FLOOR": "触发-10%硬止损底线",
    "WINDOW_END_STILL_HELD": "窗口结束仍持有",
}

DIVERGENCE_CN: dict[str, str] = {
    "TACTICAL_DAILY_BREAKDOWN": "日线主视角破位：严格执行日线纪律快跑（不适用周/月线拖延）",
    "TACTICAL_DAILY_SINGLE_DAY_WARNING": "日线主视角跌破MA20（单日，未满连续2日确认）：预警观察，下一交易日仍收于MA20下方即触发退场/减半",
    "TACTICAL_DAILY_INTACT": "日线主视角完好：按日线纪律持有观察，收盘跌破MA20连续2日即退场/减半",
    "DAILY_BREAK_WEEKLY_INTACT": "日线破位但主视角周线完好：洗盘预警（勿轻易被日线洗出，守周五收盘周MA10生命线）",
    "DAILY_BREAK_WEEKLY_INTACT_HIGH_GAIN_SPLIT": "高位日线破位但周线仍完好：建议先按日线锁定半仓利润，余下半仓守周五周MA10生命线",
    "DAILY_BREAK_WEEKLY_MONTHLY_INTACT": "日线破位但主视角周/月线完好：洗盘预警（勿轻易被日线洗出，守周五周MA20 / 月末月MA10确认线）",
    "MAJOR_TIMEFRAME_BREAKDOWN": "周/月线已确认破位：大级别趋势终结，按主视角纪律离场/减半，日线反抽不视为重启",
    "ALL_ALIGNED_INTACT": "日/周/月三级别同向完好：按主视角纪律持有，硬止损底线始终有效",
}

ACTION_GUIDANCE_CN: dict[str, str] = {
    "TACTICAL_DAILY_BREAKDOWN": "日线主视角破位：下一次交易按日线纪律退场/减半，不得自行切到周/月线拖延；硬止损红警优先执行。",
    "TACTICAL_DAILY_SINGLE_DAY_WARNING": "日线跌破MA20第1日：发出预警；若下一交易日收盘仍低于MA20，即按日线主视角退场/减半。",
    "TACTICAL_DAILY_INTACT": "日线站上MA20：按日线主视角纪律持有观察；预先写好MA20跌破（连续2日确认）与硬止损底线。",
    "DAILY_BREAK_WEEKLY_INTACT": "日线洗盘预警：勿轻易被日线洗出；守周五收盘周MA10生命线，周中未收盘暂态不触发周线确认破位；硬止损底线仍有效。",
    "DAILY_BREAK_WEEKLY_INTACT_HIGH_GAIN_SPLIT": "高位日线破位：建议先按日线锁定半仓利润，余下半仓守周五周 MA10 生命线；硬止损底线与 1% 单笔风险尺子仍有效。",
    "DAILY_BREAK_WEEKLY_MONTHLY_INTACT": "日线洗盘预警：勿轻易被日线洗出；守周五收盘周MA20与月末确认月MA10线；硬止损底线仍有效。",
    "MAJOR_TIMEFRAME_BREAKDOWN": "周/月线已确认破位：按主视角纪律离场/减半；日线反弹只作减仓/观察窗口，不视为趋势重启；硬止损红警优先执行。",
    "ALL_ALIGNED_INTACT": "日/周/月三级别同向完好：按主视角纪律持有；硬止损底线与1%单笔风险尺子始终有效。",
}

GUARDRAIL_TRIGGER_CN: dict[str, str] = {
    "UPGRADE_BLOCKED_INSUFFICIENT_CUSHION": "浮亏/安全垫不足，硬拦截升格",
    "UPGRADE_ALLOWED_WITH_CUSHION": "安全垫达标且周线主升条件满足，允许升格",
    "UPGRADE_DENIED_TREND_NOT_READY": "安全垫达标但周线强趋势条件未满足，暂不升格",
    "MANUAL_OVERRIDE_BLOCKED": "手动拉长周期被拦截",
    "MANUAL_OVERRIDE_APPLIED": "手动周期选择已生效",
    "HARD_STOP_RED_ALERT": "硬止损红警",
    "CYCLE_STAGE_GATE_STAGE4_DOWNGRADED": "强周期股周线处于阶段4下跌：门禁自动降级回日线主视角",
    "CYCLE_STAGE_GATE_BELOW_MA20_SLOPE_DOWN_DOWNGRADED": "强周期股周线跌破周MA20且周MA30斜率向下：门禁自动降级回日线主视角",
    "CYCLE_STAGE_GATE_SUPPLY_EXIT_DOWNGRADED": "强周期股产业供需已签认并触发撤退窗警示：门禁自动降级回日线主视角",
}


def guardrail_triggers_cn(triggers: Any) -> str:
    items = triggers or []
    return "、".join(GUARDRAIL_TRIGGER_CN.get(str(x), str(x)) for x in items) if items else "无"


FIXED_GUARDRAIL_NOTE_CN = "硬止损底线与 1% 单笔风险尺子永不被周/月线取消；本模块仅作只读对照视角，不篡改 IDEA-009 原日线主裁判。"
ANTI_SELF_DECEPTION_ALERT_CN = "禁止套牢或无安全垫时从日线短线临时切换长周期合理化死扛！"
HARD_STOP_ALERT_CN = "硬止损底线永不被周/月线取消：已触发锁定硬止损或未设止损时浮亏超过 -10% 底线，仍须按硬止损纪律执行！"

TACTICAL_LOCK_FORCE_MSG_CN = "强制保持日线主视角"
DEFAULT_HARD_STOP_FLOOR = -0.10
DEFAULT_UPGRADE_CUSHION = 0.15
DEFAULT_SECTOR_RS_MIN = 60.0
DEFAULT_DAILY_CONFIRM_DAYS = 2


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _f(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except TypeError, ValueError:
        return None
    if out != out:  # NaN
        return None
    return out


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _pct_text(ratio: float | None, digits: int = 2) -> str:
    """Format a decimal ratio (e.g. -0.1176) as a percentage string."""
    if ratio is None:
        return "未知"
    return f"{ratio * 100:+.{digits}f}%"


def _pct_points_text(points: float | None, digits: int = 2) -> str:
    """Format a percentage-point value (e.g. -11.76 meaning -11.76%)."""
    if points is None:
        return "未知"
    return f"{points:+.{digits}f}%"


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _iso(d: Any) -> dt.date:
    if isinstance(d, dt.datetime):
        return d.date()
    if isinstance(d, dt.date):
        return d
    return dt.date.fromisoformat(str(d)[:10])


def load_rules(path: str | Path | None = None) -> dict[str, Any]:
    """Load the externalized multi-timeframe rules (all params uncalibrated)."""
    p = Path(path) if path is not None else RULES_PATH
    raw: Any = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"expected JSON object in {p}")
    return {str(key): value for key, value in raw.items()}


def _resolve_rules(rules: Mapping[str, Any] | None) -> Mapping[str, Any]:
    return rules if rules is not None else load_rules()


def _moving_averages(rules: Mapping[str, Any] | None) -> dict[str, int]:
    r = _resolve_rules(rules)
    ma = dict(r.get("moving_averages") or {})
    defaults = {
        "daily_ma_fast": 10,
        "daily_ma_life": 20,
        "daily_ma_long": 60,
        "weekly_ma_guard": 10,
        "weekly_ma_life": 20,
        "weekly_ma_stage": 30,
        "weekly_slope_lookback": 4,
        "monthly_ma_guard": 10,
        "monthly_ma_life": 20,
    }
    defaults.update({k: int(v) for k, v in ma.items() if isinstance(v, (int, float))})
    return defaults


def _guardrails(rules: Mapping[str, Any] | None) -> dict[str, Any]:
    r = _resolve_rules(rules)
    g = dict(r.get("guardrails") or {})
    return {
        "upgrade_min_profit_cushion_pct": float(
            g.get("upgrade_min_profit_cushion_pct", DEFAULT_UPGRADE_CUSHION)
        ),
        "max_hard_stop_loss_pct": float(g.get("max_hard_stop_loss_pct", DEFAULT_HARD_STOP_FLOOR)),
        "sector_rs_min_for_weekly": float(g.get("sector_rs_min_for_weekly", DEFAULT_SECTOR_RS_MIN)),
        "daily_breakdown_confirm_days": int(
            g.get("daily_breakdown_confirm_days", DEFAULT_DAILY_CONFIRM_DAYS)
        ),
        "anti_self_deception_message_cn": str(
            g.get("anti_self_deception_message_cn", ANTI_SELF_DECEPTION_ALERT_CN)
        ),
        "hard_stop_message_cn": str(g.get("hard_stop_message_cn", HARD_STOP_ALERT_CN)),
    }


def _fixed_guardrail_note(rules: Mapping[str, Any] | None) -> str:
    r = _resolve_rules(rules)
    return str(r.get("fixed_guardrail_note_cn", FIXED_GUARDRAIL_NOTE_CN))


def _high_gain_split_exit(rules: Mapping[str, Any] | None) -> dict[str, Any]:
    """V1.1 改进1｜高位半仓日线止盈 + 半仓周线守势（外置可调，候选未校准）。"""
    r = _resolve_rules(rules)
    block = dict(r.get("high_gain_split_exit") or {})
    profiles = block.get("applies_to_profiles")
    if not isinstance(profiles, (list, tuple)) or not profiles:
        profiles = ["TREND_WEEKLY"]
    return {
        "enabled": bool(block.get("enabled", False)),
        "applies_to_profiles": [str(p) for p in profiles],
        "min_peak_profit_pct": float(block.get("min_peak_profit_pct", 0.25)),
        "high_bias_ma20_threshold": float(block.get("high_bias_ma20_threshold", 0.15)),
        "high_bias_lookback_days": int(block.get("high_bias_lookback_days", 2)),
        "half_trim_ratio": float(block.get("half_trim_ratio", 0.50)),
        "daily_confirm_days": int(block.get("daily_confirm_days", 2)),
        "half_trim_reason_cn": str(
            block.get(
                "half_trim_reason_cn",
                "高位日线破位：建议先按日线锁定半仓利润，余下半仓守周五周 MA10 生命线",
            )
        ),
    }


def _cycle_stage_gate(rules: Mapping[str, Any] | None) -> dict[str, Any]:
    """V1.1 改进2｜强周期股周线非 Stage 4 + 非产业撤退窗门禁（外置可调）。"""
    r = _resolve_rules(rules)
    block = dict(r.get("cycle_stage_gate") or {})
    return {
        "enabled": bool(block.get("enabled", False)),
        "block_on_weekly_stage4": bool(block.get("block_on_weekly_stage4", True)),
        "block_on_supply_exit_warn": bool(block.get("block_on_supply_exit_warn", True)),
        "target_profile": str(block.get("target_profile", "CYCLE_WEEKLY_MONTHLY")),
        "fallback_profile": str(block.get("fallback_profile", "TACTICAL_DAILY")),
    }


def _cycle_gate_weekly_check(
    weekly_ctx: Mapping[str, Any] | None,
    rules: Mapping[str, Any] | None,
) -> tuple[bool, list[str], list[str]]:
    """Check the weekly-stage part of the V1.1 cycle gate.

    ``weekly_ctx`` only needs ``weinstein_stage``, ``weekly_ma_life``
    (周MA20), ``current_price`` and ``stage_slope`` (周MA30 斜率).  Returns
    ``(blocked, trigger_codes, reasons_cn)``.  Insufficient weekly bars are
    honestly treated as "not blocked" (cannot judge).
    """
    gate = _cycle_stage_gate(rules)
    if not gate["enabled"] or not gate["block_on_weekly_stage4"] or not weekly_ctx:
        return False, [], []
    stage = str(weekly_ctx.get("weinstein_stage") or "")
    ma20 = _f(weekly_ctx.get("weekly_ma_life"))
    cur = _f(weekly_ctx.get("current_price"))
    slope = _f(weekly_ctx.get("stage_slope"))
    triggers: list[str] = []
    reasons: list[str] = []
    if stage == "STAGE_4_DECLINING":
        triggers.append("CYCLE_STAGE_GATE_STAGE4_DOWNGRADED")
        reasons.append("周线Weinstein阶段为阶段4·下跌（已确认周线收盘跌破周MA30且周MA30向下）")
    elif ma20 is not None and cur is not None and cur < ma20 and slope is not None and slope <= 0:
        triggers.append("CYCLE_STAGE_GATE_BELOW_MA20_SLOPE_DOWN_DOWNGRADED")
        reasons.append(f"周线当前价 {cur:.4f} 跌破周MA20 {ma20:.4f} 且周MA30斜率 {slope:.6f} <= 0")
    return bool(triggers), triggers, reasons


def _cycle_gate_supply_check(
    industry_supply: Mapping[str, Any] | None,
    rules: Mapping[str, Any] | None,
) -> tuple[bool, list[str], list[str]]:
    """Check the IDEA-006 supply-exit-warn part of the V1.1 cycle gate.

    Only triggers when the industry supply card is human signed-off AND
    ``supply_exit_warn`` is true (an unsigned seed template never counts).
    """
    gate = _cycle_stage_gate(rules)
    if not gate["enabled"] or not gate["block_on_supply_exit_warn"]:
        return False, [], []
    if (
        isinstance(industry_supply, Mapping)
        and industry_supply.get("human_signed_off") is True
        and bool(industry_supply.get("supply_exit_warn"))
    ):
        return (
            True,
            ["CYCLE_STAGE_GATE_SUPPLY_EXIT_DOWNGRADED"],
            ["IDEA-006 包 D 产业供需已人工签认并触发撤退窗警示"],
        )
    return False, [], []


def _tracker_weekly_context(
    wt: _ConfirmedPeriodTracker,
    close: float,
    ma: Mapping[str, int],
) -> dict[str, Any]:
    """Causal weekly context from the confirmed-close tracker (zero look-ahead).

    Mirrors ``aggregate_weekly_bars_causal`` stage/slope logic using only
    weekly closes already confirmed up to the current day.
    """
    confirmed = wt.confirmed_closes
    n = len(confirmed)
    ma_stage = wt.ma(ma["weekly_ma_stage"]) if n >= ma["weekly_ma_stage"] else None
    ma_life = wt.ma(ma["weekly_ma_life"]) if n >= ma["weekly_ma_life"] else None
    ma_guard = wt.ma(ma["weekly_ma_guard"]) if n >= ma["weekly_ma_guard"] else None
    stage = "INSUFFICIENT_WEEKLY_BARS"
    slope: float | None = None
    if ma_stage is not None and ma_guard is not None:
        lookback_used = min(int(ma["weekly_slope_lookback"]), n - ma["weekly_ma_stage"])
        if lookback_used >= 1:
            prev_slice = confirmed[
                n - 1 - lookback_used - ma["weekly_ma_stage"] + 1 : n - lookback_used
            ]
            prev_stage = _mean(prev_slice)
            slope = (ma_stage - prev_stage) / prev_stage if prev_stage else 0.0
        else:
            slope = 0.0
        c = confirmed[-1]
        if c < ma_stage and slope < 0:
            stage = "STAGE_4_DECLINING"
        elif c > ma_stage and slope > 0 and c > ma_guard:
            stage = "STAGE_2_ADVANCING"
        elif c > ma_stage:
            stage = "STAGE_3_TOPPING"
        else:
            stage = "STAGE_1_BASING"
    return {
        "weinstein_stage": stage,
        "weekly_ma_life": ma_life,
        "weekly_ma_guard": ma_guard,
        "weekly_ma_stage": ma_stage,
        "stage_slope": slope,
        "current_price": close,
        "confirmed_count": n,
    }


def _daily_breakdown_run_len(closes: Sequence[float], ma20: Sequence[float | None], i: int) -> int:
    run_len = 0
    j = i
    while j >= 0:
        m = ma20[j]
        if m is None or not (closes[j] < m):
            break
        run_len += 1
        j -= 1
    return run_len


def _high_gain_condition(
    closes: Sequence[float],
    ma20: Sequence[float | None],
    entry_idx: int,
    i: int,
    entry_close: float,
    cfg: Mapping[str, Any],
) -> tuple[bool, float, float | None]:
    """Causal high-gain lock check at day ``i`` using only bars <= i.

    Returns ``(qualified, peak_profit_so_far, recent_max_bias_ma20)``.
    """
    peak_close = max(closes[entry_idx : i + 1])
    peak_profit = peak_close / entry_close - 1.0
    lookback = max(1, int(cfg.get("high_bias_lookback_days", 2)))
    start = max(0, i - lookback + 1)
    max_bias: float | None = None
    for j in range(start, i + 1):
        m = ma20[j]
        if m is not None and m > 0:
            bias = closes[j] / m - 1.0
            if max_bias is None or bias > max_bias:
                max_bias = bias
    qualified = bool(
        peak_profit >= float(cfg.get("min_peak_profit_pct", 0.25))
        or (max_bias is not None and max_bias >= float(cfg.get("high_bias_ma20_threshold", 0.15)))
    )
    return qualified, peak_profit, max_bias


def _profile_rank(profile: str, rules: Mapping[str, Any] | None) -> int:
    r = _resolve_rules(rules)
    prof = (r.get("profiles") or {}).get(profile) or {}
    if "horizon_rank" in prof:
        try:
            return int(prof["horizon_rank"])
        except TypeError, ValueError:
            pass
    return {
        "TACTICAL_DAILY": 1,
        "TREND_WEEKLY": 2,
        "CYCLE_WEEKLY_MONTHLY": 3,
        "DIVIDEND_MONTHLY": 3,
    }.get(profile, 1)


def _validate_profile(profile: str, rules: Mapping[str, Any] | None) -> None:
    r = _resolve_rules(rules)
    known = set((r.get("profiles") or {}).keys()) | set(PROFILE_ORDER)
    if profile not in known:
        raise ValueError(f"未知主视角档位: {profile}")


def normalize_daily_bars(bars: Iterable[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Normalize daily HFQ bars into ``{trade_date, open, high, low, close, volume}``.

    Accepts both ``trade_date``/``hfq_close`` (SQLite rows) and
    ``date``/``close`` (quotes cache) key styles.  Sorted by trade_date ascending;
    duplicate dates keep the last occurrence.
    """
    by_date: dict[str, dict[str, Any]] = {}
    for b in bars or []:
        if not isinstance(b, Mapping):
            continue
        raw_date = b.get("trade_date") or b.get("date") or b.get("dt")
        if not raw_date:
            continue
        trade_date = str(raw_date)[:10]
        close = _f(b.get("close", b.get("hfq_close")))
        if close is None:
            continue
        open_ = _f(b.get("open", b.get("hfq_open")))
        high = _f(b.get("high", b.get("hfq_high")))
        low = _f(b.get("low", b.get("hfq_low")))
        volume = _f(b.get("volume"))
        by_date[trade_date] = {
            "trade_date": trade_date,
            "open": open_ if open_ is not None else close,
            "high": high if high is not None else close,
            "low": low if low is not None else close,
            "close": close,
            "volume": volume if volume is not None else 0.0,
        }
    return [by_date[k] for k in sorted(by_date)]


def _last_weekday_of_month(d: dt.date) -> dt.date:
    last = dt.date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
    while last.weekday() >= 5:
        last -= dt.timedelta(days=1)
    return last


def _parse_calendar(trading_calendar: Iterable[Any] | None) -> list[dt.date] | None:
    if trading_calendar is None:
        return None
    out = []
    for item in trading_calendar:
        try:
            out.append(_iso(item))
        except TypeError, ValueError:
            continue
    return sorted(set(out))


# ---------------------------------------------------------------------------
# Causal daily -> weekly / monthly aggregation (zero look-ahead)
# ---------------------------------------------------------------------------


def _weekly_last_bar_confirmation(
    as_of_date: dt.date, calendar_dates: list[dt.date] | None
) -> tuple[bool, str]:
    """Whether the weekly bar containing ``as_of_date`` is closed/confirmed.

    Literal rule: confirmed when ``as_of`` is Friday (weekday == 4) or when an
    explicit trading calendar proves no later trading day exists in that ISO week.
    """
    if as_of_date.weekday() == 4:
        return True, "FRIDAY_RULE"
    if calendar_dates:
        week_end = as_of_date + dt.timedelta(days=(6 - as_of_date.weekday()))
        later_same_week = [c for c in calendar_dates if as_of_date < c <= week_end]
        if later_same_week:
            return False, "TRADING_CALENDAR_LATER_TRADING_DAY_IN_WEEK"
        later_any = [c for c in calendar_dates if c > as_of_date]
        if later_any:
            return True, "TRADING_CALENDAR_CONFIRMED_LAST_TRADING_DAY_OF_WEEK"
    return False, "NON_FRIDAY_INTRADAY_UNCONFIRMED"


def _monthly_last_bar_confirmation(
    as_of_date: dt.date, calendar_dates: list[dt.date] | None
) -> tuple[bool, str]:
    """Whether the monthly bar containing ``as_of_date`` is closed/confirmed."""
    if calendar_dates:
        later_same_month = [
            c
            for c in calendar_dates
            if c > as_of_date and (c.year, c.month) == (as_of_date.year, as_of_date.month)
        ]
        if later_same_month:
            return False, "TRADING_CALENDAR_LATER_TRADING_DAY_IN_MONTH"
        later_any = [c for c in calendar_dates if c > as_of_date]
        if later_any:
            return True, "TRADING_CALENDAR_CONFIRMED_LAST_TRADING_DAY_OF_MONTH"
    if as_of_date == _last_weekday_of_month(as_of_date):
        return True, "MONTH_LAST_WEEKDAY_APPROX"
    return False, "NOT_MONTH_END_INTRADAY_UNCONFIRMED"


def aggregate_weekly_bars_causal(
    daily_bars: Iterable[Mapping[str, Any]] | None,
    as_of: str | dt.date,
    trading_calendar: Iterable[Any] | None = None,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Strictly causal daily → weekly aggregation (zero look-ahead).

    1. Truncate bars with ``trade_date <= as_of`` BEFORE any computation.
    2. Group by ISO ``(iso_year, iso_week)``; aggregate OHLCV.
    3. Mark every historical weekly bar ``is_confirmed=True``; the last bar
       (the current week containing ``as_of``) is confirmed only when ``as_of``
       is a Friday or a supplied trading calendar proves it is the week's last
       trading day.  Otherwise it is labelled ``本周未收盘（盘中暂态）`` and can
       NEVER trigger a weekly confirmed breakdown.
    """
    rules = _resolve_rules(rules)
    ma = _moving_averages(rules)
    as_of_date = _iso(as_of)
    as_of_str = as_of_date.isoformat()
    bars = [b for b in normalize_daily_bars(daily_bars) if b["trade_date"] <= as_of_str]
    cal = _parse_calendar(trading_calendar)

    base: dict[str, Any] = {
        "schema": SCHEMA,
        "governance": dict(GOVERNANCE_LABELS),
        "as_of": as_of_str,
        "bars": [],
        "confirmed_count": 0,
        "last_bar_confirmed": False,
        "last_bar_status_cn": WEEKLY_UNCONFIRMED_CN,
        "confirm_basis": None,
        "weekly_ma_status": "INSUFFICIENT_WEEKLY_BARS",
        "weekly_ma_status_cn": "周线样本不足",
        "weekly_ma_guard": None,
        "weekly_ma_life": None,
        "weekly_ma_stage": None,
        "weinstein_stage": "INSUFFICIENT_WEEKLY_BARS",
        "weinstein_stage_cn": STAGE_CN["INSUFFICIENT_WEEKLY_BARS"],
        "stage_slope": None,
        "stage_slope_pct": None,
        "stage_slope_lookback_used": 0,
        "last_confirmed_week_close": None,
        "last_confirmed_week_date": None,
        "current_price": None,
        "above_weekly_ma10": None,
        "above_weekly_ma20": None,
        "above_weekly_ma30": None,
        "confirmed_breakdown_ma_guard": None,
        "confirmed_breakdown_ma_life": None,
        "confirmed_breakdown_ma_stage": None,
        "guardrail_note_cn": _fixed_guardrail_note(rules),
    }
    if not bars:
        return base

    groups: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for b in bars:
        d = _iso(b["trade_date"])
        iso = d.isocalendar()
        key = (int(iso[0]), int(iso[1]))
        groups.setdefault(key, []).append(b)
    keys = sorted(groups.keys())

    weekly_bars: list[dict[str, Any]] = []
    for idx, key in enumerate(keys):
        grp = groups[key]
        is_last = idx == len(keys) - 1
        if not is_last:
            confirmed, basis = True, "COMPLETED_WEEK"
        else:
            confirmed, basis = _weekly_last_bar_confirmation(as_of_date, cal)
        weekly_bars.append(
            {
                "key": f"{key[0]}-W{key[1]:02d}",
                "iso_year": key[0],
                "iso_week": key[1],
                "week_start_date": grp[0]["trade_date"],
                "last_trade_date": grp[-1]["trade_date"],
                "open": grp[0]["open"],
                "high": max(x["high"] for x in grp),
                "low": min(x["low"] for x in grp),
                "close": grp[-1]["close"],
                "volume": sum(x["volume"] for x in grp),
                "trade_days": len(grp),
                "is_confirmed": bool(confirmed),
                "confirm_basis": basis,
                "confirm_label_cn": WEEKLY_CONFIRMED_CN if confirmed else WEEKLY_UNCONFIRMED_CN,
            }
        )

    confirmed_closes = [b["close"] for b in weekly_bars if b["is_confirmed"]]
    n = len(confirmed_closes)
    ma_guard = (
        _mean(confirmed_closes[-ma["weekly_ma_guard"] :]) if n >= ma["weekly_ma_guard"] else None
    )
    ma_life = (
        _mean(confirmed_closes[-ma["weekly_ma_life"] :]) if n >= ma["weekly_ma_life"] else None
    )
    ma_stage = (
        _mean(confirmed_closes[-ma["weekly_ma_stage"] :]) if n >= ma["weekly_ma_stage"] else None
    )

    stage_key = "INSUFFICIENT_WEEKLY_BARS"
    slope: float | None = None
    lookback_used = 0
    if n >= ma["weekly_ma_stage"] and ma_stage and ma_guard is not None:
        lookback_used = min(int(ma["weekly_slope_lookback"]), n - ma["weekly_ma_stage"])
        if lookback_used >= 1:
            prev_slice = confirmed_closes[
                n - 1 - lookback_used - ma["weekly_ma_stage"] + 1 : n - lookback_used
            ]
            prev_stage = _mean(prev_slice)
            slope = (ma_stage - prev_stage) / prev_stage if prev_stage else 0.0
        else:
            slope = 0.0
        c = confirmed_closes[-1]
        if c < ma_stage and slope < 0:
            stage_key = "STAGE_4_DECLINING"
        elif c > ma_stage and slope > 0 and c > ma_guard:
            stage_key = "STAGE_2_ADVANCING"
        elif c > ma_stage:
            stage_key = "STAGE_3_TOPPING"
        else:
            stage_key = "STAGE_1_BASING"

    current_price = bars[-1]["close"]
    last_confirmed = confirmed_closes[-1] if confirmed_closes else None
    last_confirmed_date = (
        weekly_bars[-1 if weekly_bars[-1]["is_confirmed"] else -2]["last_trade_date"]
        if confirmed_closes
        else None
    )
    last_bar = weekly_bars[-1]

    def _above(ma_val: float | None) -> bool | None:
        if ma_val is None:
            return None
        return bool(current_price > ma_val)

    def _breakdown(ma_val: float | None) -> bool | None:
        if ma_val is None or last_confirmed is None:
            return None
        return bool(last_confirmed < ma_val)

    if n >= ma["weekly_ma_stage"]:
        ma_status = "OK"
        ma_status_cn = f"周线均线可用（已确认 {n} 根周线）"
    elif n >= ma["weekly_ma_life"]:
        ma_status = "PARTIAL_WEEKLY_BARS"
        ma_status_cn = f"周线样本部分可用（已确认 {n} 根：周MA10/MA20 可用，周MA30 不可用）"
    elif n >= ma["weekly_ma_guard"]:
        ma_status = "PARTIAL_WEEKLY_BARS"
        ma_status_cn = f"周线样本部分可用（已确认 {n} 根：仅周MA10 可用）"
    else:
        ma_status = "INSUFFICIENT_WEEKLY_BARS"
        ma_status_cn = f"周线样本不足（已确认 {n} 根，不足 10 根）"

    base.update(
        {
            "bars": weekly_bars,
            "confirmed_count": n,
            "last_bar_confirmed": bool(last_bar["is_confirmed"]),
            "last_bar_status_cn": last_bar["confirm_label_cn"],
            "confirm_basis": last_bar["confirm_basis"],
            "weekly_ma_status": ma_status,
            "weekly_ma_status_cn": ma_status_cn,
            "weekly_ma_guard": _round(ma_guard),
            "weekly_ma_life": _round(ma_life),
            "weekly_ma_stage": _round(ma_stage),
            "weinstein_stage": stage_key,
            "weinstein_stage_cn": STAGE_CN[stage_key],
            "stage_slope": _round(slope, 6),
            "stage_slope_pct": _round(slope * 100.0 if slope is not None else None, 4),
            "stage_slope_lookback_used": lookback_used,
            "last_confirmed_week_close": _round(last_confirmed),
            "last_confirmed_week_date": last_confirmed_date,
            "current_price": _round(current_price),
            "above_weekly_ma10": _above(ma_guard),
            "above_weekly_ma20": _above(ma_life),
            "above_weekly_ma30": _above(ma_stage),
            "confirmed_breakdown_ma_guard": _breakdown(ma_guard),
            "confirmed_breakdown_ma_life": _breakdown(ma_life),
            "confirmed_breakdown_ma_stage": _breakdown(ma_stage),
        }
    )
    return base


def aggregate_monthly_bars_causal(
    daily_bars: Iterable[Mapping[str, Any]] | None,
    as_of: str | dt.date,
    trading_calendar: Iterable[Any] | None = None,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Strictly causal daily → monthly aggregation (zero look-ahead).

    Bars are truncated to ``trade_date <= as_of`` first, then grouped by
    ``(year, month)``.  The last monthly bar is confirmed only on the month's
    last trading day (via supplied calendar, or the last weekday of the month
    as a deterministic approximation); otherwise it is ``本月未收盘（月中暂态）``
    and can never trigger a monthly confirmed breakdown.  When fewer than
    10/20 confirmed months exist, ``monthly_ma_status`` is honestly reported as
    ``INSUFFICIENT_MONTHLY_BARS`` and unavailable MAs stay ``None``.
    """
    rules = _resolve_rules(rules)
    ma = _moving_averages(rules)
    as_of_date = _iso(as_of)
    as_of_str = as_of_date.isoformat()
    bars = [b for b in normalize_daily_bars(daily_bars) if b["trade_date"] <= as_of_str]
    cal = _parse_calendar(trading_calendar)

    base: dict[str, Any] = {
        "schema": SCHEMA,
        "governance": dict(GOVERNANCE_LABELS),
        "as_of": as_of_str,
        "bars": [],
        "confirmed_count": 0,
        "last_bar_confirmed": False,
        "last_bar_status_cn": MONTHLY_UNCONFIRMED_CN,
        "confirm_basis": None,
        "monthly_ma_status": "INSUFFICIENT_MONTHLY_BARS",
        "monthly_ma_status_cn": "月线样本不足",
        "monthly_ma_guard": None,
        "monthly_ma_life": None,
        "monthly_ma10_available": False,
        "monthly_ma20_available": False,
        "last_confirmed_month_close": None,
        "last_confirmed_month_date": None,
        "current_price": None,
        "above_monthly_ma10": None,
        "above_monthly_ma20": None,
        "confirmed_breakdown_ma_guard": None,
        "confirmed_breakdown_ma_life": None,
        "guardrail_note_cn": _fixed_guardrail_note(rules),
    }
    if not bars:
        return base

    groups: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for b in bars:
        d = _iso(b["trade_date"])
        key = (d.year, d.month)
        groups.setdefault(key, []).append(b)
    keys = sorted(groups.keys())

    monthly_bars: list[dict[str, Any]] = []
    for idx, key in enumerate(keys):
        grp = groups[key]
        is_last = idx == len(keys) - 1
        if not is_last:
            confirmed, basis = True, "COMPLETED_MONTH"
        else:
            confirmed, basis = _monthly_last_bar_confirmation(as_of_date, cal)
        monthly_bars.append(
            {
                "key": f"{key[0]}-{key[1]:02d}",
                "year": key[0],
                "month": key[1],
                "month_start_date": grp[0]["trade_date"],
                "last_trade_date": grp[-1]["trade_date"],
                "open": grp[0]["open"],
                "high": max(x["high"] for x in grp),
                "low": min(x["low"] for x in grp),
                "close": grp[-1]["close"],
                "volume": sum(x["volume"] for x in grp),
                "trade_days": len(grp),
                "is_confirmed": bool(confirmed),
                "confirm_basis": basis,
                "confirm_label_cn": MONTHLY_CONFIRMED_CN if confirmed else MONTHLY_UNCONFIRMED_CN,
            }
        )

    confirmed_closes = [b["close"] for b in monthly_bars if b["is_confirmed"]]
    n = len(confirmed_closes)
    ma_guard = (
        _mean(confirmed_closes[-ma["monthly_ma_guard"] :]) if n >= ma["monthly_ma_guard"] else None
    )
    ma_life = (
        _mean(confirmed_closes[-ma["monthly_ma_life"] :]) if n >= ma["monthly_ma_life"] else None
    )
    current_price = bars[-1]["close"]
    last_confirmed = confirmed_closes[-1] if confirmed_closes else None
    last_confirmed_date = (
        monthly_bars[-1 if monthly_bars[-1]["is_confirmed"] else -2]["last_trade_date"]
        if confirmed_closes
        else None
    )
    last_bar = monthly_bars[-1]

    if n >= ma["monthly_ma_life"]:
        status = "OK"
        status_cn = f"月线均线可用（已确认 {n} 个月）"
    elif n >= ma["monthly_ma_guard"]:
        status = "INSUFFICIENT_MONTHLY_BARS"
        status_cn = f"月线样本不足（已确认 {n} 个月，不足 20 个月：月MA10 可用、月MA20 不可用）"
    else:
        status = "INSUFFICIENT_MONTHLY_BARS"
        status_cn = f"月线样本不足（已确认 {n} 个月，不足 10 个月：月MA10/MA20 均不可用）"

    def _above(ma_val: float | None) -> bool | None:
        if ma_val is None:
            return None
        return bool(current_price > ma_val)

    def _breakdown(ma_val: float | None) -> bool | None:
        if ma_val is None or last_confirmed is None:
            return None
        return bool(last_confirmed < ma_val)

    base.update(
        {
            "bars": monthly_bars,
            "confirmed_count": n,
            "last_bar_confirmed": bool(last_bar["is_confirmed"]),
            "last_bar_status_cn": last_bar["confirm_label_cn"],
            "confirm_basis": last_bar["confirm_basis"],
            "monthly_ma_status": status,
            "monthly_ma_status_cn": status_cn,
            "monthly_ma_guard": _round(ma_guard),
            "monthly_ma_life": _round(ma_life),
            "monthly_ma10_available": ma_guard is not None,
            "monthly_ma20_available": ma_life is not None,
            "last_confirmed_month_close": _round(last_confirmed),
            "last_confirmed_month_date": last_confirmed_date,
            "current_price": _round(current_price),
            "above_monthly_ma10": _above(ma_guard),
            "above_monthly_ma20": _above(ma_life),
            "confirmed_breakdown_ma_guard": _breakdown(ma_guard),
            "confirmed_breakdown_ma_life": _breakdown(ma_life),
        }
    )
    return base


# ---------------------------------------------------------------------------
# Daily signal & dual-layer stance diagnosis
# ---------------------------------------------------------------------------


def _ma_series(closes: Sequence[float], window: int) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    running = 0.0
    for i, c in enumerate(closes):
        running += c
        if i >= window:
            running -= closes[i - window]
        if i >= window - 1:
            out[i] = running / window
    return out


def evaluate_daily_signal(
    daily_bars: Iterable[Mapping[str, Any]] | None,
    as_of: str | dt.date,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Causal daily MA20 signal with consecutive-day breakdown confirmation."""
    rules = _resolve_rules(rules)
    ma = _moving_averages(rules)
    guard = _guardrails(rules)
    as_of_str = _iso(as_of).isoformat()
    bars = [b for b in normalize_daily_bars(daily_bars) if b["trade_date"] <= as_of_str]
    if not bars:
        return {
            "as_of": as_of_str,
            "close": None,
            "ma_fast": None,
            "ma_life": None,
            "ma_long": None,
            "above_ma10": None,
            "above_ma20": None,
            "above_ma60": None,
            "below_ma20_today": False,
            "below_ma20_consecutive_days": 0,
            "above_ma20_consecutive_days": 0,
            "daily_breakdown_confirmed": False,
            "daily_reclaim_confirmed": False,
            "status_cn": "日线数据为空",
        }
    closes = [b["close"] for b in bars]
    ma20_series = _ma_series(closes, ma["daily_ma_life"])
    n = len(closes)
    last_close = closes[-1]
    ma10 = _ma_series(closes, ma["daily_ma_fast"])[-1] if n >= ma["daily_ma_fast"] else None
    ma20 = ma20_series[-1]
    ma60 = _mean(closes[-ma["daily_ma_long"] :]) if n >= ma["daily_ma_long"] else None

    below_consec = 0
    above_consec = 0
    for i in range(n - 1, -1, -1):
        m = ma20_series[i]
        if m is None:
            break
        if closes[i] < m:
            if above_consec > 0:
                break
            below_consec += 1
        elif closes[i] > m:
            if below_consec > 0:
                break
            above_consec += 1
        else:
            break
    confirm_days = guard["daily_breakdown_confirm_days"]
    below_today = bool(ma20 is not None and last_close < ma20)
    breakdown_confirmed = bool(below_today and below_consec >= confirm_days)
    reclaim_confirmed = bool(
        ma20 is not None and last_close > ma20 and above_consec >= confirm_days
    )

    if ma20 is None:
        status_cn = "日线均线样本不足（不足20日）"
    elif breakdown_confirmed:
        status_cn = f"日线跌破MA20（连续 {below_consec} 日，已确认破位）"
    elif below_today:
        status_cn = f"日线跌破MA20（连续 {below_consec} 日，未满 {confirm_days} 日确认）"
    elif last_close > ma20:
        if above_consec >= confirm_days:
            status_cn = f"日线站上MA20（连续 {above_consec} 日，已确认站稳）"
        else:
            status_cn = f"日线站上MA20（连续 {above_consec} 日，首日/未确认）"
    else:
        status_cn = "日线收盘恰等于MA20"
    return {
        "as_of": as_of_str,
        "close": _round(last_close),
        "ma_fast": _round(ma10),
        "ma_life": _round(ma20),
        "ma_long": _round(ma60),
        "above_ma10": bool(ma10 is not None and last_close > ma10) if ma10 is not None else None,
        "above_ma20": bool(ma20 is not None and last_close > ma20) if ma20 is not None else None,
        "above_ma60": bool(ma60 is not None and last_close > ma60) if ma60 is not None else None,
        "below_ma20_today": below_today,
        "below_ma20_consecutive_days": below_consec,
        "above_ma20_consecutive_days": above_consec,
        "daily_breakdown_confirmed": breakdown_confirmed,
        "daily_reclaim_confirmed": reclaim_confirmed,
        "confirm_days_required": confirm_days,
        "status_cn": status_cn,
    }


def _slim_weekly_signal(agg: Mapping[str, Any]) -> dict[str, Any]:
    keys = [
        "as_of",
        "confirmed_count",
        "last_bar_confirmed",
        "last_bar_status_cn",
        "confirm_basis",
        "weekly_ma_status",
        "weekly_ma_status_cn",
        "weekly_ma_guard",
        "weekly_ma_life",
        "weekly_ma_stage",
        "weinstein_stage",
        "weinstein_stage_cn",
        "stage_slope",
        "stage_slope_pct",
        "stage_slope_lookback_used",
        "last_confirmed_week_close",
        "last_confirmed_week_date",
        "current_price",
        "above_weekly_ma10",
        "above_weekly_ma20",
        "above_weekly_ma30",
        "confirmed_breakdown_ma_guard",
        "confirmed_breakdown_ma_life",
        "confirmed_breakdown_ma_stage",
    ]
    out = {k: agg.get(k) for k in keys}
    if agg.get("bars"):
        out["last_weekly_bar"] = agg["bars"][-1]
    out["signal_cn"] = _weekly_signal_cn(agg)
    return out


def _monthly_signal_cn(agg: Mapping[str, Any]) -> str:
    n = agg.get("confirmed_count", 0)
    status = agg.get("monthly_ma_status")
    last_status = agg.get("last_bar_status_cn")
    last_close = agg.get("last_confirmed_month_close")
    cur = agg.get("current_price")
    if agg.get("monthly_ma_guard") is None:
        return f"月线信号：{agg.get('monthly_ma_status_cn')}；最新月线状态：{last_status}"
    parts = [
        f"月线已确认 {n} 个月，最新已确认月收盘 {last_close}，月MA10 {agg.get('monthly_ma_guard')}"
    ]
    if agg.get("monthly_ma_life") is not None:
        parts.append(f"月MA20 {agg.get('monthly_ma_life')}")
    if agg.get("confirmed_breakdown_ma_guard"):
        parts.append("已确认月线收盘跌破月MA10（月线确认破位）")
    elif agg.get("confirmed_breakdown_ma_guard") is False:
        parts.append("已确认月线收盘仍在月MA10上方")
    if cur is not None:
        parts.append(
            f"当前价 {cur}（相对月MA10 {'上方' if agg.get('above_monthly_ma10') else '下方'}）"
        )
    parts.append(f"最新月线：{last_status}")
    if status == "INSUFFICIENT_MONTHLY_BARS":
        parts.append("月MA20 因样本不足 20 个月不可用（诚实标注）")
    return "；".join(parts)


def _weekly_signal_cn(agg: Mapping[str, Any]) -> str:
    n = agg.get("confirmed_count", 0)
    stage = agg.get("weinstein_stage")
    last_status = agg.get("last_bar_status_cn")
    if stage == "INSUFFICIENT_WEEKLY_BARS":
        return (
            f"周线已确认 {n} 根，不足30周，Weinstein阶段诚实标注为样本不足；"
            f"最新周线状态：{last_status}"
        )
    stage_key = str(stage or "")
    parts = [
        f"Weinstein阶段：{STAGE_SHORT_CN.get(stage_key, stage_key)}",
        f"已确认周线收盘 {agg.get('last_confirmed_week_close')}",
        f"周MA10 {agg.get('weekly_ma_guard')} / 周MA20 {agg.get('weekly_ma_life')} / 周MA30 {agg.get('weekly_ma_stage')}",
    ]
    if agg.get("confirmed_breakdown_ma_guard"):
        parts.append("已确认周线收盘跌破周MA10")
    elif agg.get("confirmed_breakdown_ma_guard") is False:
        parts.append("已确认周线收盘守住周MA10")
    if agg.get("confirmed_breakdown_ma_life"):
        parts.append("已确认周线收盘跌破周MA20")
    parts.append(f"最新周线：{last_status}")
    return "；".join(parts)


def evaluate_timeframe_stance(
    daily_bars: Iterable[Mapping[str, Any]] | None,
    as_of: str | dt.date,
    profile: str,
    rules: Mapping[str, Any] | None = None,
    trading_calendar: Iterable[Any] | None = None,
    enable_v11_improvements: bool = True,
    current_pnl_pct: float | None = None,
) -> dict[str, Any]:
    """Dual-layer stance: daily signal vs primary weekly/monthly horizon.

    Always read-only and independent of the IDEA-009 daily referee.  The fixed
    guardrail note is always attached: hard-stop floor and 1% single-trade risk
    ruler are never cancelled by weekly/monthly horizons.

    V1.1: when ``enable_v11_improvements`` is true and a TREND_WEEKLY position
    has reached the high-gain threshold (``current_pnl_pct`` >= min peak profit
    or recent high bias_ma20) while daily breaks MA20 and weekly is still
    intact, the advice upgrades from a plain washout warning to "lock half
    profit on the daily rule, keep the other half on the Friday weekly MA10
    lifeline".  Passing ``enable_v11_improvements=False`` reproduces V1.0.
    """
    rules = _resolve_rules(rules)
    _validate_profile(profile, rules)
    as_of_date = _iso(as_of)
    daily = evaluate_daily_signal(daily_bars, as_of_date, rules)
    weekly = aggregate_weekly_bars_causal(daily_bars, as_of_date, trading_calendar, rules)
    monthly = aggregate_monthly_bars_causal(daily_bars, as_of_date, trading_calendar, rules)

    daily_weak = bool(daily["daily_breakdown_confirmed"] or daily["below_ma20_today"])
    weekly_break_guard = bool(weekly.get("confirmed_breakdown_ma_guard") or False)
    weekly_break_life = bool(weekly.get("confirmed_breakdown_ma_life") or False)
    monthly_break_guard = bool(monthly.get("confirmed_breakdown_ma_guard") or False)

    if profile == "TACTICAL_DAILY":
        primary_broken = bool(daily["daily_breakdown_confirmed"])
        if daily["daily_breakdown_confirmed"]:
            key = "TACTICAL_DAILY_BREAKDOWN"
        elif daily["below_ma20_today"]:
            key = "TACTICAL_DAILY_SINGLE_DAY_WARNING"
        else:
            key = "TACTICAL_DAILY_INTACT"
    else:
        if profile == "TREND_WEEKLY":
            primary_broken = weekly_break_guard
        else:
            primary_broken = bool(weekly_break_life or monthly_break_guard)
        if primary_broken:
            key = "MAJOR_TIMEFRAME_BREAKDOWN"
        elif daily_weak:
            key = (
                "DAILY_BREAK_WEEKLY_MONTHLY_INTACT"
                if profile in ("CYCLE_WEEKLY_MONTHLY", "DIVIDEND_MONTHLY")
                else "DAILY_BREAK_WEEKLY_INTACT"
            )
        else:
            key = "ALL_ALIGNED_INTACT"

    # ---- V1.1 high-gain split-exit advice (TREND_WEEKLY only) ---------------
    high_gain_advice: dict[str, Any] | None = None
    split_cfg = _high_gain_split_exit(rules)
    if (
        enable_v11_improvements
        and profile == "TREND_WEEKLY"
        and split_cfg["enabled"]
        and profile in split_cfg["applies_to_profiles"]
    ):
        recent_max_bias: float | None = None
        as_of_str = as_of_date.isoformat()
        trunc_bars = [b for b in normalize_daily_bars(daily_bars) if b["trade_date"] <= as_of_str]
        if trunc_bars:
            t_closes = [b["close"] for b in trunc_bars]
            t_ma20 = _ma_series(t_closes, _moving_averages(rules)["daily_ma_life"])
            lookback = max(1, int(split_cfg["high_bias_lookback_days"]))
            for j in range(max(0, len(t_closes) - lookback), len(t_closes)):
                m = t_ma20[j]
                if m is not None and m > 0:
                    bias = t_closes[j] / m - 1.0
                    if recent_max_bias is None or bias > recent_max_bias:
                        recent_max_bias = bias
        pnl_ok = current_pnl_pct is not None and float(current_pnl_pct) >= float(
            split_cfg["min_peak_profit_pct"]
        )
        bias_ok = recent_max_bias is not None and recent_max_bias >= float(
            split_cfg["high_bias_ma20_threshold"]
        )
        suggested = bool(
            enable_v11_improvements and not primary_broken and daily_weak and (pnl_ok or bias_ok)
        )
        if suggested:
            key = "DAILY_BREAK_WEEKLY_INTACT_HIGH_GAIN_SPLIT"
        high_gain_advice = {
            "enabled": True,
            "applies_to_profile": True,
            "current_pnl_pct": current_pnl_pct,
            "min_peak_profit_pct": split_cfg["min_peak_profit_pct"],
            "recent_max_bias_ma20": _round(recent_max_bias, 4),
            "high_bias_ma20_threshold": split_cfg["high_bias_ma20_threshold"],
            "half_trim_ratio": split_cfg["half_trim_ratio"],
            "daily_confirm_days": split_cfg["daily_confirm_days"],
            "triggered": suggested,
            "advice_cn": (
                split_cfg["half_trim_reason_cn"]
                if suggested
                else "当前未同时满足『高位浮盈/高乖离 + 日线破MA20 + 周线仍完好』，暂不触发高位半仓日线止盈建议。"
            ),
        }
    elif enable_v11_improvements:
        high_gain_advice = {
            "enabled": bool(split_cfg["enabled"]),
            "applies_to_profile": profile in split_cfg["applies_to_profiles"],
            "triggered": False,
            "advice_cn": "该规则仅适用于趋势主升·周线主视角持仓。",
        }

    weekly_daily_divergence = bool(
        profile != "TACTICAL_DAILY" and daily_weak and not primary_broken
    )
    stance_result: dict[str, Any] = {
        "schema": STANCE_SCHEMA,
        "governance": dict(GOVERNANCE_LABELS),
        "as_of": as_of_date.isoformat(),
        "profile": profile,
        "profile_cn": PROFILE_CN.get(profile, profile),
        "primary_timeframe": (rules.get("profiles") or {})
        .get(profile, {})
        .get("primary_timeframe"),
        "v11_improvements_enabled": bool(enable_v11_improvements),
        "daily_signal": daily,
        "weekly_signal": _slim_weekly_signal(weekly),
        "monthly_signal": {
            **{
                k: monthly.get(k)
                for k in (
                    "as_of",
                    "confirmed_count",
                    "last_bar_confirmed",
                    "last_bar_status_cn",
                    "confirm_basis",
                    "monthly_ma_status",
                    "monthly_ma_status_cn",
                    "monthly_ma_guard",
                    "monthly_ma_life",
                    "monthly_ma10_available",
                    "monthly_ma20_available",
                    "last_confirmed_month_close",
                    "last_confirmed_month_date",
                    "current_price",
                    "above_monthly_ma10",
                    "above_monthly_ma20",
                    "confirmed_breakdown_ma_guard",
                    "confirmed_breakdown_ma_life",
                )
            },
            "signal_cn": _monthly_signal_cn(monthly),
        },
        "primary_broken_confirmed": bool(primary_broken),
        "weekly_daily_divergence": weekly_daily_divergence,
        "divergence_status": key,
        "divergence_status_cn": DIVERGENCE_CN[key],
        "action_guidance_cn": ACTION_GUIDANCE_CN[key],
        "high_gain_split_exit_advice": high_gain_advice,
        "high_gain_split_exit_advice_cn": (
            high_gain_advice.get("advice_cn")
            if high_gain_advice and high_gain_advice.get("triggered")
            else None
        ),
        "guardrail_note_cn": _fixed_guardrail_note(rules),
    }
    stance_result["signal_vector"] = adapt_multi_timeframe(stance_result).to_dict()
    return stance_result


# ---------------------------------------------------------------------------
# Routing inputs helpers & horizon router
# ---------------------------------------------------------------------------


def _classify_industry(
    industry: str | None, rules: Mapping[str, Any] | None
) -> tuple[str, str | None, str]:
    r = _resolve_rules(rules)
    defaults = r.get("industry_defaults") or {}
    s = str(industry or "")
    for kw in defaults.get("dividend_industries") or []:
        if kw and kw in s:
            return "DIVIDEND", kw, INDUSTRY_CLASS_CN["DIVIDEND"]
    for kw in defaults.get("cycle_industries") or []:
        if kw and kw in s:
            return "CYCLE", kw, INDUSTRY_CLASS_CN["CYCLE"]
    return "GENERAL", None, INDUSTRY_CLASS_CN["GENERAL"]


def _macro_is_defensive(macro: Mapping[str, Any] | str | None) -> tuple[bool, str]:
    """Deterministic mapping from IDEA-007 slow/fast clock context to defensive flag."""
    if macro is None:
        return False, "未提供大盘环境（按非明确防守破位处理，不阻断条件①）"
    if isinstance(macro, str):
        token = macro.upper()
        if token in (
            "DEFENSIVE",
            "DEFENSIVE_BREAKDOWN",
            "LEFT_VALUE_WAIT_RIGHT",
            "CYCLE_TOP_RISK_ALERT",
            "OVERHEATED_ALERT_ZONE",
        ):
            return True, f"大盘环境标记为 {token}（防守/风险警戒）"
        return False, f"大盘环境标记为 {token}（未显示明确防守破位）"
    m = dict(macro)
    if "defensive_breakdown" in m and m["defensive_breakdown"] is not None:
        flag = bool(m["defensive_breakdown"])
        return flag, ("大盘环境明确标记为防守破位" if flag else "大盘环境明确标记为非防守破位")

    trad = str(m.get("fast_tradability") or m.get("market_tradability") or "").upper()
    trend = str(m.get("fast_trend_bias") or m.get("market_trend_300") or "").upper()
    breakdown = str(m.get("fast_breakdown") or "").upper()
    slow_zone = str(m.get("slow_clock_zone") or "").upper()
    regime = str(m.get("dual_clock_regime") or "").upper()

    detail = (
        f"快时钟趋势={TREND_BIAS_CN.get(trend, '未知')}，"
        f"可交易性={TRADABILITY_CN.get(trad, '未知')}，"
        f"破位={BREAKDOWN_CN.get(breakdown, '未知')}"
    )
    if slow_zone:
        detail += f"，慢时钟={SLOW_ZONE_CN.get(slow_zone, '未知')}"
    if regime:
        detail += f"，双时钟={DUAL_REGIME_CN.get(regime, '未知')}"

    if breakdown == "CONFIRMED":
        return True, f"大盘快时钟已确认破位（{detail}）"
    if trad in ("DEFENSIVE", "EXTENSION_PRICE_ONLY"):
        return True, f"大盘快时钟处于防守/延伸观望状态（{detail}）"
    if slow_zone == "OVERHEATED_ALERT_ZONE" or regime == "CYCLE_TOP_RISK_ALERT":
        return True, f"慢时钟过热泡沫警戒区触发风险收紧（{detail}）"
    if regime == "LEFT_VALUE_WAIT_RIGHT":
        return True, f"双时钟为左侧价值等待右侧（快时钟偏空，防守观察）（{detail}）"
    return False, f"大盘环境未显示明确防守破位（{detail}）"


def _supply_support(industry_supply: Mapping[str, Any] | None) -> tuple[bool, str]:
    if not isinstance(industry_supply, Mapping) or not industry_supply:
        return False, "未提供产业供需状态（按未确认处理）"
    stage = str(industry_supply.get("supply_stage") or "").upper()
    exit_warn = bool(industry_supply.get("supply_exit_warn"))
    resonance = str(industry_supply.get("resonance_state") or "").upper()
    signed = industry_supply.get("human_signed_off")
    stage_cn = SUPPLY_STAGE_CN.get(stage, "未知")
    resonance_cn = RESONANCE_CN.get(resonance, "未知")
    if (
        stage == "SHORTAGE"
        and not exit_warn
        and resonance != "SUPPLY_CONFLICT_REVIEW"
        and signed is True
    ):
        return (
            True,
            f"产业供需：供不应求、无撤退警示、非供需冲突、人工已签认 → 计入已确认高景气支撑（{stage_cn}；{resonance_cn}）",
        )
    reasons = []
    if stage != "SHORTAGE":
        reasons.append(f"供需阶段为{stage_cn}")
    if exit_warn:
        reasons.append("触发产业供需撤退窗警示")
    if resonance == "SUPPLY_CONFLICT_REVIEW":
        reasons.append("供需冲突待复核")
    if signed is not True:
        reasons.append("产业供需卡片未人工签认（种子模板不得冒充通过）")
    return False, "产业供需未构成已确认高景气支撑（" + "；".join(reasons) + "）"


def route_horizon_profile(
    *,
    industry: str,
    asset_kind: str = "STOCK",
    fundamental_grade: str = "UNKNOWN",
    industry_supply: Mapping[str, Any] | None = None,
    macro: Mapping[str, Any] | str | None = None,
    sector_rs_score: float | None = None,
    weekly_stage: str = "INSUFFICIENT_WEEKLY_BARS",
    weekly_above_ma10: bool | None = None,
    entry_locked_profile: str | None = None,
    current_pnl_pct: float | None = None,
    requested_override_profile: str | None = None,
    hard_stop_triggered: bool = False,
    locked_stop_price: float | None = None,
    current_price: float | None = None,
    rules: Mapping[str, Any] | None = None,
    enable_v11_improvements: bool = True,
    weekly_close_below_ma20: bool | None = None,
    weekly_ma30_slope: float | None = None,
) -> dict[str, Any]:
    """Deterministic four-profile dynamic main-horizon router with guardrails.

    ``current_pnl_pct`` is a decimal ratio: -0.08 = 浮亏 8%, 0.20 = 浮盈 20%.
    All thresholds are read from ``v1_multi_timeframe_rules.json``
    (V1_CANDIDATE_UNCALIBRATED).

    V1.1: ``cycle_stage_gate`` downgrades strong-cycle stocks from
    CYCLE_WEEKLY_MONTHLY to TACTICAL_DAILY when the weekly context is Stage 4
    decline (or current price < weekly MA20 with weekly MA30 slope <= 0), or
    when the human-signed IDEA-006 supply card triggers ``supply_exit_warn``.
    ``enable_v11_improvements=False`` reproduces V1.0 routing exactly.
    """
    rules = _resolve_rules(rules)
    guard = _guardrails(rules)
    if entry_locked_profile is not None:
        _validate_profile(entry_locked_profile, rules)
    if requested_override_profile is not None:
        _validate_profile(requested_override_profile, rules)

    grade = str(fundamental_grade or "UNKNOWN").upper()
    grade_cn = FUNDAMENTAL_GRADE_CN.get(grade, "未知")
    stage = str(weekly_stage or "INSUFFICIENT_WEEKLY_BARS")
    stage_cn = STAGE_SHORT_CN.get(stage, stage)
    cls, kw, cls_cn = _classify_industry(industry, rules)
    defensive, defensive_reason = _macro_is_defensive(macro)
    supply_ok, supply_reason = _supply_support(industry_supply)
    rs_min = guard["sector_rs_min_for_weekly"]
    rs_ok = sector_rs_score is not None and float(sector_rs_score) >= rs_min
    cond_macro = (not defensive) or rs_ok
    cond_fund = (grade == "FUND_OK") or supply_ok
    cond_weekly = (stage == "STAGE_2_ADVANCING") and (weekly_above_ma10 is not False)
    trend_conditions_met = bool(cond_macro and cond_fund and cond_weekly)

    reasons: list[str] = []
    failed: list[str] = []
    guardrail_triggers: list[str] = []
    cycle_gate_triggered = False
    cycle_gate_reasons: list[str] = []

    if kw:
        reasons.append(f"行业『{industry}』归类：{cls_cn}（命中关键词『{kw}』）。")
    else:
        reasons.append(f"行业『{industry}』归类：{cls_cn}（未命中红利或强周期默认关键词）。")
    reasons.append(f"大盘环境：{defensive_reason}。")
    reasons.append(f"产业供需：{supply_reason}。")
    reasons.append(
        f"周线Weinstein阶段：{stage_cn}；当前价相对周MA10：{'站上' if weekly_above_ma10 is True else ('未站上' if weekly_above_ma10 is False else '未提供实时检查（Stage2已含已确认收盘站上周MA10）')}。"
    )

    natural: str
    if cls == "DIVIDEND" and grade != "FUND_RISK":
        natural = "DIVIDEND_MONTHLY"
        reasons.append(
            f"规则1命中：红利/防守行业且基本面评级为{grade_cn}（未证伪）→ 自然推荐【{PROFILE_CN['DIVIDEND_MONTHLY']}】。"
        )
    elif cls == "CYCLE" and grade != "FUND_RISK":
        gate = _cycle_stage_gate(rules)
        gate_blocked = False
        gate_triggers: list[str] = []
        gate_reasons: list[str] = []
        if enable_v11_improvements and gate["enabled"]:
            if gate["block_on_weekly_stage4"]:
                if stage == "STAGE_4_DECLINING":
                    gate_blocked = True
                    gate_triggers.append("CYCLE_STAGE_GATE_STAGE4_DOWNGRADED")
                    gate_reasons.append(
                        "周线Weinstein阶段为阶段4·下跌（已确认周线收盘跌破周MA30且周MA30向下）"
                    )
                elif (
                    weekly_close_below_ma20 is True
                    and weekly_ma30_slope is not None
                    and float(weekly_ma30_slope) <= 0
                ):
                    gate_blocked = True
                    gate_triggers.append("CYCLE_STAGE_GATE_BELOW_MA20_SLOPE_DOWN_DOWNGRADED")
                    gate_reasons.append(
                        f"周线当前价跌破周MA20且周MA30斜率 {float(weekly_ma30_slope):.6f} <= 0"
                    )
            supply_blocked, supply_triggers, supply_reasons = _cycle_gate_supply_check(
                industry_supply, rules
            )
            if supply_blocked:
                gate_blocked = True
                gate_triggers.extend(supply_triggers)
                gate_reasons.extend(supply_reasons)
        if gate_blocked:
            natural = gate["fallback_profile"]
            cycle_gate_triggered = True
            cycle_gate_reasons = list(gate_reasons)
            guardrail_triggers.extend(gate_triggers)
            reasons.append(
                f"规则2命中：强周期资源行业且基本面评级为{grade_cn}（未证伪），但 V1.1 强周期股周线/产业撤退窗门禁触发（{'；'.join(gate_reasons)}）"
                f"→ 禁止启用【{PROFILE_CN['CYCLE_WEEKLY_MONTHLY']}】，自动降级回【{PROFILE_CN[natural]}】按日线纪律快进快出控回撤。"
            )
        else:
            natural = "CYCLE_WEEKLY_MONTHLY"
            reasons.append(
                f"规则2命中：强周期资源行业且基本面评级为{grade_cn}（未证伪）→ 自然推荐【{PROFILE_CN['CYCLE_WEEKLY_MONTHLY']}】。"
            )
            if enable_v11_improvements and gate["enabled"]:
                reasons.append(
                    "V1.1 强周期股门禁通过：周线未处于阶段4下跌、未出现『跌破周MA20且周MA30斜率向下』，产业供需未触发已签认撤退窗警示。"
                )
    else:
        if cls in ("DIVIDEND", "CYCLE"):
            reasons.append(
                f"行业属{cls_cn}，但基本面评级为{grade_cn}（已证伪）→ 不适用行业优先规则，转入规则3/4评估。"
            )
        # rule 3 conditions
        if not cond_macro:
            failed.append(
                f"条件①（大盘非明确防守破位，或板块相对强弱≥{rs_min:.0f}）不满足："
                f"大盘处于防守/风险警戒，且板块相对强弱 {('未知' if sector_rs_score is None else f'{float(sector_rs_score):.1f}')} 未达门槛"
            )
        else:
            if defensive and rs_ok and sector_rs_score is not None:
                reasons.append(
                    f"条件①成立：大盘处于防守/风险警戒，但板块相对强弱 {float(sector_rs_score):.1f} ≥ 门槛 {rs_min:.0f}，允许评估周线趋势主视角。"
                )
            else:
                reasons.append("条件①成立：大盘环境非明确防守破位。")
        if not cond_fund:
            failed.append(
                f"条件②（基本面通过，或有已确认高景气/产业供需支撑）不满足：基本面评级为{grade_cn}，且{supply_reason}"
            )
        else:
            src = "基本面评级为基本面通过" if grade == "FUND_OK" else "存在已确认产业供需支撑"
            reasons.append(f"条件②成立：{src}。")
        if not cond_weekly:
            failed.append(
                f"条件③（周线处于Stage 2主升且站稳周MA10）不满足：当前周线阶段为{stage_cn}"
            )
        else:
            reasons.append("条件③成立：周线处于Stage 2主升且站稳周MA10。")
        if trend_conditions_met:
            natural = "TREND_WEEKLY"
            reasons.append(
                f"条件①②③全部满足 → 规则3命中：自然推荐【{PROFILE_CN['TREND_WEEKLY']}】。"
            )
        else:
            natural = "TACTICAL_DAILY"
            reasons.append(
                "规则3未满足（"
                + "；".join(failed)
                + f"）→ 规则4：自然推荐【{PROFILE_CN['TACTICAL_DAILY']}】。"
            )

    effective = natural
    alert = False
    alert_msg: str | None = None
    upgraded_from_daily = False
    cushion = guard["upgrade_min_profit_cushion_pct"]

    # ---- anti-self-deception upgrade guard ---------------------------------
    if entry_locked_profile == "TACTICAL_DAILY" and _profile_rank(natural, rules) > _profile_rank(
        "TACTICAL_DAILY", rules
    ):
        cushion_ok = current_pnl_pct is not None and float(current_pnl_pct) >= cushion
        if not cushion_ok:
            effective = "TACTICAL_DAILY"
            alert = True
            alert_msg = guard["anti_self_deception_message_cn"]
            guardrail_triggers.append("UPGRADE_BLOCKED_INSUFFICIENT_CUSHION")
            reasons.append(
                f"防自我欺骗护栏：建仓锁定【{PROFILE_CN['TACTICAL_DAILY']}】，当前浮盈亏 {_pct_text(current_pnl_pct)}，"
                f"未达到升格所需 +{cushion * 100:.0f}% 浮盈安全垫 → 硬拦截升格为【{PROFILE_CN[natural]}】，{TACTICAL_LOCK_FORCE_MSG_CN}。"
                f"红警：{guard['anti_self_deception_message_cn']}"
            )
        else:
            if trend_conditions_met:
                effective = "TREND_WEEKLY"
                upgraded_from_daily = True
                guardrail_triggers.append("UPGRADE_ALLOWED_WITH_CUSHION")
                reasons.append(
                    f"防自我欺骗护栏：浮盈安全垫 {_pct_text(current_pnl_pct)} ≥ +{cushion * 100:.0f}%，"
                    f"且周线趋势主升条件全部满足 → 允许从日线升格为【{PROFILE_CN['TREND_WEEKLY']}】。"
                )
            else:
                effective = "TACTICAL_DAILY"
                guardrail_triggers.append("UPGRADE_DENIED_TREND_NOT_READY")
                reasons.append(
                    f"浮盈安全垫 {_pct_text(current_pnl_pct)} 达标，但周线未满足趋势主升全部条件（{'；'.join(failed) or '条件不完整'}）"
                    f" → 暂不升格，保持【{PROFILE_CN['TACTICAL_DAILY']}】。"
                )
    elif entry_locked_profile is not None and _profile_rank(natural, rules) < _profile_rank(
        entry_locked_profile, rules
    ):
        reasons.append(
            f"建仓锁定【{PROFILE_CN[entry_locked_profile]}】，但当前条件回落至【{PROFILE_CN[natural]}】：缩短周期属降险方向，不触发防自我欺骗拦截。"
        )

    # ---- manual override guard --------------------------------------------
    manual_applied = False
    manual_blocked = False
    if requested_override_profile is not None:
        anchor = entry_locked_profile or effective
        if _profile_rank(requested_override_profile, rules) > _profile_rank(anchor, rules):
            from_daily_lock = (
                entry_locked_profile == "TACTICAL_DAILY"
            ) or anchor == "TACTICAL_DAILY"
            need = cushion if from_daily_lock else 0.0
            cushion_ok = current_pnl_pct is not None and float(current_pnl_pct) >= need
            is_loss = current_pnl_pct is None or float(current_pnl_pct) < 0
            if is_loss or not cushion_ok:
                manual_blocked = True
                if not alert:
                    alert = True
                    alert_msg = guard["anti_self_deception_message_cn"]
                guardrail_triggers.append("MANUAL_OVERRIDE_BLOCKED")
                need_text = (
                    f"需浮盈 ≥ +{need * 100:.0f}% 安全垫" if from_daily_lock else "需当前非浮亏"
                )
                reasons.append(
                    f"手动请求拉长至【{PROFILE_CN[requested_override_profile]}】被拦截：当前浮盈亏 {_pct_text(current_pnl_pct)}"
                    f"（{need_text}）→ 发出同级红警，绝不静默放行；生效档位保持【{PROFILE_CN[effective]}】。"
                )
            else:
                manual_applied = True
                effective = requested_override_profile
                guardrail_triggers.append("MANUAL_OVERRIDE_APPLIED")
                reasons.append(
                    f"手动请求拉长至【{PROFILE_CN[requested_override_profile]}】已按用户选择生效（当前非浮亏且满足安全垫护栏；仍受硬止损底线约束）。"
                )
        else:
            if requested_override_profile != effective:
                manual_applied = True
                effective = requested_override_profile
                guardrail_triggers.append("MANUAL_OVERRIDE_APPLIED")
                reasons.append(
                    f"手动请求档位【{PROFILE_CN[requested_override_profile]}】未拉长周期（不高于当前锚定档位），按用户选择生效。"
                )
            else:
                reasons.append(
                    f"手动请求档位【{PROFILE_CN[requested_override_profile]}】与当前生效档位一致。"
                )

    # ---- hard stop floor (never cancelled by weekly/monthly) ---------------
    floor = guard["max_hard_stop_loss_pct"]
    hard_basis: str | None = None
    hard_basis_cn: str | None = None
    if hard_stop_triggered:
        hard_basis = "LOCKED_STOP_TRIGGERED"
        hard_basis_cn = "已触发锁定硬止损"
    elif (
        locked_stop_price is not None
        and current_price is not None
        and float(current_price) <= float(locked_stop_price)
    ):
        hard_basis = "LOCKED_STOP_TRIGGERED"
        hard_basis_cn = (
            f"当前价 {float(current_price)} 已触及锁定硬止损价 {float(locked_stop_price)}"
        )
    elif (
        locked_stop_price is None
        and current_pnl_pct is not None
        and float(current_pnl_pct) <= floor
    ):
        hard_basis = "UNSET_STOP_LOSS_EXCEEDED_FLOOR"
        hard_basis_cn = (
            f"未设止损且浮亏 {_pct_text(current_pnl_pct)} 已超过 {floor * 100:.0f}% 硬止损底线"
        )
    hard_alert = hard_basis is not None
    hard_msg = guard["hard_stop_message_cn"] if hard_alert else None
    if hard_alert:
        guardrail_triggers.append("HARD_STOP_RED_ALERT")
        reasons.append(
            f"硬止损护栏：{hard_basis_cn} → 发出硬止损红警（周/月线主视角不能豁免硬止损）。"
        )

    profile_meta = (rules.get("profiles") or {}).get(effective, {})
    reasons.append(
        f"最终生效主视角：【{PROFILE_CN.get(effective, effective)}】；主视角周期：{profile_meta.get('primary_timeframe_cn', '')}。"
    )

    return {
        "schema": ROUTE_SCHEMA,
        "governance": dict(GOVERNANCE_LABELS),
        "industry": industry,
        "industry_class": cls,
        "industry_class_cn": cls_cn,
        "industry_matched_keyword": kw,
        "asset_kind": asset_kind,
        "fundamental_grade": grade,
        "fundamental_grade_cn": grade_cn,
        "sector_rs_score": float(sector_rs_score) if sector_rs_score is not None else None,
        "sector_rs_min_for_weekly": rs_min,
        "weekly_stage": stage,
        "weekly_stage_cn": stage_cn,
        "weekly_above_ma10": weekly_above_ma10,
        "weekly_close_below_ma20": weekly_close_below_ma20,
        "weekly_ma30_slope": weekly_ma30_slope,
        "v11_improvements_enabled": bool(enable_v11_improvements),
        "cycle_stage_gate_triggered": bool(cycle_gate_triggered),
        "cycle_stage_gate_reasons_cn": cycle_gate_reasons,
        "natural_recommended_profile": natural,
        "natural_recommended_profile_cn": PROFILE_CN.get(natural, natural),
        "effective_profile": effective,
        "effective_profile_cn": PROFILE_CN.get(effective, effective),
        "primary_timeframe": profile_meta.get("primary_timeframe"),
        "primary_timeframe_cn": profile_meta.get("primary_timeframe_cn"),
        "primary_ma_cn": profile_meta.get("primary_ma_cn"),
        "secondary_timeframe_cn": profile_meta.get("secondary_timeframe_cn"),
        "exit_rule_cn": profile_meta.get("exit_rule_cn"),
        "routing_reasons_cn": reasons,
        "guardrail_triggers": guardrail_triggers,
        "anti_self_deception_alert": bool(alert),
        "anti_self_deception_alert_cn": alert_msg,
        "upgraded_from_daily": bool(upgraded_from_daily),
        "manual_override_requested_profile": requested_override_profile,
        "manual_override_requested_profile_cn": PROFILE_CN.get(requested_override_profile)
        if requested_override_profile
        else None,
        "manual_override_applied": bool(manual_applied),
        "manual_override_blocked": bool(manual_blocked),
        "hard_stop_red_alert": bool(hard_alert),
        "hard_stop_red_alert_cn": hard_msg,
        "hard_stop_basis": hard_basis,
        "hard_stop_basis_cn": hard_basis_cn,
        "fixed_guardrail_note_cn": _fixed_guardrail_note(rules),
        "inputs_snapshot": {
            "industry": industry,
            "asset_kind": asset_kind,
            "fundamental_grade": grade,
            "industry_supply_provided": bool(industry_supply),
            "macro_provided": bool(macro),
            "sector_rs_score": sector_rs_score,
            "weekly_stage": stage,
            "weekly_above_ma10": weekly_above_ma10,
            "weekly_close_below_ma20": weekly_close_below_ma20,
            "weekly_ma30_slope": weekly_ma30_slope,
            "enable_v11_improvements": bool(enable_v11_improvements),
            "entry_locked_profile": entry_locked_profile,
            "current_pnl_pct": current_pnl_pct,
            "requested_override_profile": requested_override_profile,
            "hard_stop_triggered": bool(hard_stop_triggered),
            "locked_stop_price": locked_stop_price,
            "current_price": current_price,
        },
    }


# ---------------------------------------------------------------------------
# Exit simulation: pure daily ruler vs adaptive multi-timeframe ruler
# ---------------------------------------------------------------------------


class _ConfirmedPeriodTracker:
    """Incremental causal confirmed-close tracker for weekly/monthly periods.

    Mirrors ``aggregate_weekly_bars_causal`` / ``aggregate_monthly_bars_causal``
    (without an explicit calendar): a period's bar is confirmed on Friday
    (weekly) or on the month's last weekday (monthly); otherwise it becomes
    confirmed when the next period starts.
    """

    def __init__(self, kind: str):
        if kind not in ("W", "M"):
            raise ValueError("kind must be W or M")
        self.kind = kind
        self.confirmed_closes: list[float] = []
        self.just_confirmed_today = False
        self._key: tuple[int, int] | None = None
        self._cur_close: float | None = None
        self._cur_confirmed = False

    @staticmethod
    def _key_of(kind: str, d: dt.date) -> tuple[int, int]:
        if kind == "W":
            iso = d.isocalendar()
            return (int(iso[0]), int(iso[1]))
        return (d.year, d.month)

    @staticmethod
    def _is_period_end(kind: str, d: dt.date) -> bool:
        if kind == "W":
            return d.weekday() == 4
        return d == _last_weekday_of_month(d)

    def update(self, d: dt.date, close: float) -> bool:
        self.just_confirmed_today = False
        key = self._key_of(self.kind, d)
        if self._key is None:
            self._key = key
            self._cur_close = close
            self._cur_confirmed = False
        elif key != self._key:
            if not self._cur_confirmed and self._cur_close is not None:
                self.confirmed_closes.append(self._cur_close)
                self.just_confirmed_today = True
            self._key = key
            self._cur_close = close
            self._cur_confirmed = False
        else:
            self._cur_close = close
        if self._is_period_end(self.kind, d) and not self._cur_confirmed:
            self.confirmed_closes.append(close)
            self._cur_confirmed = True
            self.just_confirmed_today = True
        return self.just_confirmed_today

    def ma(self, window: int) -> float | None:
        if len(self.confirmed_closes) < window:
            return None
        return sum(self.confirmed_closes[-window:]) / window

    def last(self) -> float | None:
        return self.confirmed_closes[-1] if self.confirmed_closes else None


def _prepare_bars(
    daily_bars: Iterable[Mapping[str, Any]] | None,
    as_of: str | dt.date | None = None,
    rules: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dt.date], list[float], list[float | None]]:
    bars = normalize_daily_bars(daily_bars)
    if as_of is not None:
        cutoff = _iso(as_of).isoformat()
        bars = [b for b in bars if b["trade_date"] <= cutoff]
    dates = [_iso(b["trade_date"]) for b in bars]
    closes = [b["close"] for b in bars]
    ma_life = _moving_averages(rules)["daily_ma_life"]
    ma20 = _ma_series(closes, ma_life)
    return bars, dates, closes, ma20


def _run_single_exit(
    bars: list[dict[str, Any]],
    dates: list[dt.date],
    closes: list[float],
    ma20: list[float | None],
    start_idx: int,
    profile: str,
    rules: Mapping[str, Any],
    enable_v11_improvements: bool = True,
) -> dict[str, Any]:
    ma = _moving_averages(rules)
    guard = _guardrails(rules)
    floor = guard["max_hard_stop_loss_pct"]
    confirm_days = guard["daily_breakdown_confirm_days"]
    split_cfg = _high_gain_split_exit(rules)
    use_split = bool(
        enable_v11_improvements
        and split_cfg["enabled"]
        and profile in split_cfg["applies_to_profiles"]
    )
    split_confirm_days = int(split_cfg["daily_confirm_days"])
    half_trim_ratio = float(split_cfg["half_trim_ratio"])
    n = len(bars)
    entry_date = bars[start_idx]["trade_date"]
    entry_close = closes[start_idx]
    needs_weekly = profile in ("TREND_WEEKLY", "CYCLE_WEEKLY_MONTHLY", "DIVIDEND_MONTHLY")
    needs_monthly = profile in ("CYCLE_WEEKLY_MONTHLY", "DIVIDEND_MONTHLY")

    wt = _ConfirmedPeriodTracker("W") if needs_weekly else None
    mt = _ConfirmedPeriodTracker("M") if needs_monthly else None
    if needs_weekly and wt is not None:
        for i in range(start_idx + 1):
            wt.update(dates[i], closes[i])
    if needs_monthly and mt is not None:
        for i in range(start_idx + 1):
            mt.update(dates[i], closes[i])

    exit_i: int | None = None
    exit_reason: str | None = None
    warn_episodes = 0
    warn_days = 0
    below_run = False
    hard_stop_price = entry_close * (1.0 + floor)
    half_trim_i: int | None = None
    half_trim_price: float | None = None
    half_trim_peak_profit: float | None = None
    half_trim_max_bias: float | None = None

    if start_idx >= n - 1:
        exit_i = start_idx
        exit_reason = "WINDOW_END_STILL_HELD"
    else:
        for i in range(start_idx + 1, n):
            close = closes[i]
            if wt is not None:
                wt.update(dates[i], closes[i])
            if mt is not None:
                mt.update(dates[i], closes[i])
            m = ma20[i]
            below = m is not None and close < m
            if below:
                warn_days += 1
                if not below_run:
                    warn_episodes += 1
            below_run = below

            if close <= hard_stop_price:
                exit_i = i
                exit_reason = "HARD_STOP_FLOOR"
                break
            if profile == "TACTICAL_DAILY":
                if m is not None and close < m:
                    if _daily_breakdown_run_len(closes, ma20, i) >= confirm_days:
                        exit_i = i
                        exit_reason = "DAILY_MA20_2DAY"
                        break
            elif profile == "TREND_WEEKLY" and wt is not None:
                if wt.just_confirmed_today:
                    wma = wt.ma(ma["weekly_ma_guard"])
                    wlast = wt.last()
                    if wma is not None and wlast is not None and wlast < wma:
                        exit_i = i
                        exit_reason = "WEEKLY_MA10_CONFIRMED"
                        break
                # V1.1 改进1：周线尚未确认破位时，高位首次日线连续确认破 MA20 → 先锁半仓
                if use_split and half_trim_i is None and m is not None and close < m:
                    if _daily_breakdown_run_len(closes, ma20, i) >= split_confirm_days:
                        qualified, peak_profit, max_bias = _high_gain_condition(
                            closes, ma20, start_idx, i, entry_close, split_cfg
                        )
                        if qualified:
                            half_trim_i = i
                            half_trim_price = close
                            half_trim_peak_profit = peak_profit
                            half_trim_max_bias = max_bias
            else:
                triggered = False
                if wt is not None and wt.just_confirmed_today:
                    wma = wt.ma(ma["weekly_ma_life"])
                    wlast = wt.last()
                    if wma is not None and wlast is not None and wlast < wma:
                        exit_i = i
                        exit_reason = "WEEKLY_MA20_CONFIRMED"
                        triggered = True
                if not triggered and mt is not None and mt.just_confirmed_today:
                    mma = mt.ma(ma["monthly_ma_guard"])
                    mlast = mt.last()
                    if mma is not None and mlast is not None and mlast < mma:
                        exit_i = i
                        exit_reason = "MONTHLY_MA10_CONFIRMED"
                        triggered = True
                if triggered:
                    break
        if exit_i is None:
            exit_i = n - 1
            exit_reason = "WINDOW_END_STILL_HELD"

    assert exit_i is not None and exit_reason is not None
    exit_close = closes[exit_i]
    hold_slice = closes[start_idx : exit_i + 1]
    peak = hold_slice[0]
    peak_date = bars[start_idx]["trade_date"]
    for k, c in enumerate(hold_slice):
        if c > peak:
            peak = c
            peak_date = bars[start_idx + k]["trade_date"]
    max_gain = peak / entry_close - 1.0

    half_trimmed = half_trim_i is not None and half_trim_price is not None
    if half_trimmed:
        assert half_trim_price is not None
        half_trim_ret = half_trim_price / entry_close - 1.0
        remaining_ret = exit_close / entry_close - 1.0
        total_ret = half_trim_ratio * half_trim_ret + (1.0 - half_trim_ratio) * remaining_ret
        # 真实净值曲线：半仓止盈前 100% 持仓；止盈后 50% 持仓 + 50% 现金（现金部分 0 回撤）。
        eq_peak = 0.0
        max_dd = 0.0
        trim_unit = half_trim_ratio * (half_trim_price / entry_close)
        for k in range(start_idx, exit_i + 1):
            if k < half_trim_i:  # type: ignore[operator]
                eq = closes[k] / entry_close
            else:
                eq = trim_unit + (1.0 - half_trim_ratio) * (closes[k] / entry_close)
            if eq > eq_peak:
                eq_peak = eq
            dd = eq / eq_peak - 1.0 if eq_peak > 0 else 0.0
            if dd < max_dd:
                max_dd = dd
    else:
        half_trim_ret = None
        remaining_ret = exit_close / entry_close - 1.0
        total_ret = remaining_ret
        dd_peak = hold_slice[0]
        max_dd = 0.0
        for c in hold_slice:
            if c > dd_peak:
                dd_peak = c
            dd = c / dd_peak - 1.0
            if dd < max_dd:
                max_dd = dd

    base_exit_reason_cn = EXIT_REASON_CN.get(exit_reason, exit_reason)
    if half_trimmed:
        exit_reason_cn = (
            f"高位半仓日线止盈（日线连续{split_confirm_days}日跌破MA20锁定{half_trim_ratio * 100:.0f}%仓位）"
            f" + 剩余半仓{base_exit_reason_cn}"
        )
    else:
        exit_reason_cn = base_exit_reason_cn

    future = closes[exit_i + 1 :]
    fut20 = future[:20]
    fut60 = future[:60]

    def _post_max(seq: list[float], exit_off: int = 1) -> tuple[float | None, str | None]:
        if not seq:
            return None, None
        mx = max(seq)
        idx = seq.index(mx)
        return (mx / exit_close - 1.0), bars[exit_i + exit_off + idx]["trade_date"]

    pe20, pe20_date = _post_max(fut20, 1)
    pe60, pe60_date = _post_max(fut60, 1)

    return {
        "schema": EXIT_SIM_SCHEMA,
        "governance": dict(GOVERNANCE_LABELS),
        "profile": profile,
        "profile_cn": PROFILE_CN.get(profile, profile),
        "v11_improvements_enabled": bool(enable_v11_improvements),
        "entry_date": entry_date,
        "entry_close": _round(entry_close),
        "hard_stop_price": _round(hard_stop_price),
        "exit_date": bars[exit_i]["trade_date"],
        "exit_close": _round(exit_close),
        "exit_reason": exit_reason,
        "exit_reason_cn": exit_reason_cn,
        "holding_trading_days": int(exit_i - start_idx),
        "exit_return_pct": _round(total_ret * 100.0, 2),
        "weighted_total_return_pct": _round(total_ret * 100.0, 2),
        "half_trim_triggered": bool(half_trimmed),
        "half_trim_date": bars[half_trim_i]["trade_date"]
        if half_trimmed and half_trim_i is not None
        else None,
        "half_trim_price": _round(half_trim_price) if half_trimmed else None,
        "half_trim_return_pct": _round(half_trim_ret * 100.0, 2)
        if half_trim_ret is not None
        else None,
        "half_trim_ratio": half_trim_ratio if half_trimmed else None,
        "remaining_half_return_pct": _round(remaining_ret * 100.0, 2),
        "peak_profit_at_half_trim_pct": (
            _round(half_trim_peak_profit * 100.0, 2) if half_trim_peak_profit is not None else None
        ),
        "max_bias_ma20_at_half_trim_pct": (
            _round(half_trim_max_bias * 100.0, 2) if half_trim_max_bias is not None else None
        ),
        "return_weighting_note_cn": (
            f"加权总收益 = {half_trim_ratio * 100:.0f}% × 半仓止盈收益 + {(1.0 - half_trim_ratio) * 100:.0f}% × 剩余半仓收益"
            if half_trimmed
            else "未触发高位半仓日线止盈：按全额持仓收益计算。"
        ),
        "max_gain_during_hold_pct": _round(max_gain * 100.0, 2),
        "hold_peak_close": _round(peak),
        "hold_peak_date": peak_date,
        "max_drawdown_during_hold_pct": _round(max_dd * 100.0, 2),
        "max_drawdown_basis_cn": (
            "半仓落袋后按真实净值曲线（50% 持仓 + 50% 现金，现金部分 0 回撤）计算最大回撤"
            if half_trimmed
            else "持有期收盘价最大回撤"
        ),
        "daily_below_ma20_warning_episodes": int(warn_episodes),
        "daily_below_ma20_warning_days": int(warn_days),
        "post_exit_20d_max_gain_pct": _round(pe20 * 100.0, 2) if pe20 is not None else None,
        "post_exit_20d_max_gain_date": pe20_date,
        "post_exit_60d_max_gain_pct": _round(pe60 * 100.0, 2) if pe60 is not None else None,
        "post_exit_60d_max_gain_date": pe60_date,
        "post_exit_to_window_end_return_pct": _round((closes[-1] / exit_close - 1.0) * 100.0, 2)
        if future
        else None,
        "trading_days_after_exit": int(len(future)),
        "window_end_date": bars[-1]["trade_date"],
        "buy_and_hold_return_pct": _round((closes[-1] / entry_close - 1.0) * 100.0, 2),
        "causality_note_cn": "逐日严格因果：任一日仅使用截至当日的已收盘数据；周/月线仅在收盘确认日触发退出；高位半仓判定只取 <= t 的峰值浮盈与乖离。",
    }


def compare_exit_runs(baseline: Mapping[str, Any], adaptive: Mapping[str, Any]) -> dict[str, Any]:
    """Compare pure-daily baseline A against adaptive multi-timeframe plan B."""
    same_exit = baseline.get("exit_date") == adaptive.get("exit_date") and baseline.get(
        "exit_reason"
    ) == adaptive.get("exit_reason")
    days_diff = int(adaptive["holding_trading_days"]) - int(baseline["holding_trading_days"])
    ret_diff = round(float(adaptive["exit_return_pct"]) - float(baseline["exit_return_pct"]), 2)
    dd_diff = round(
        float(adaptive["max_drawdown_during_hold_pct"])
        - float(baseline["max_drawdown_during_hold_pct"]),
        2,
    )
    pe20_a, pe20_b = (
        baseline.get("post_exit_20d_max_gain_pct"),
        adaptive.get("post_exit_20d_max_gain_pct"),
    )
    pe60_a, pe60_b = (
        baseline.get("post_exit_60d_max_gain_pct"),
        adaptive.get("post_exit_60d_max_gain_pct"),
    )
    profile_key = str(adaptive.get("profile") or "")
    path = adaptive.get("profile_cn") or PROFILE_CN.get(profile_key, profile_key)

    if same_exit:
        verdict = f"两种尺子退出完全一致（{baseline.get('exit_date')}，{baseline.get('exit_reason_cn')}）：说明该档位锁在【{path}】，未发生退潮慢跑。"
    else:
        if days_diff > 0:
            verdict = (
                f"多周期尺子比纯日线晚 {days_diff} 个交易日离场（{adaptive.get('exit_date')}，{adaptive.get('exit_reason_cn')}），"
                f"退出收益差 {ret_diff:+.2f} 个百分点，最大回撤差 {dd_diff:+.2f} 个百分点；"
                f"持有期间忽略日线破MA20预警 {adaptive.get('daily_below_ma20_warning_episodes')} 次（{adaptive.get('daily_below_ma20_warning_days')} 个交易日）。"
            )
        else:
            verdict = (
                f"多周期尺子比纯日线提前 {-days_diff} 个交易日离场（{adaptive.get('exit_date')}，{adaptive.get('exit_reason_cn')}），"
                f"退出收益差 {ret_diff:+.2f} 个百分点，最大回撤差 {dd_diff:+.2f} 个百分点。"
            )
    return {
        "same_exit": bool(same_exit),
        "exit_date_baseline": baseline.get("exit_date"),
        "exit_date_adaptive": adaptive.get("exit_date"),
        "exit_reason_baseline_cn": baseline.get("exit_reason_cn"),
        "exit_reason_adaptive_cn": adaptive.get("exit_reason_cn"),
        "holding_days_diff": days_diff,
        "adaptive_held_longer": bool(days_diff > 0),
        "exit_return_diff_pct": ret_diff,
        "max_drawdown_diff_pct": dd_diff,
        "post_exit_20d_max_gain_baseline_pct": pe20_a,
        "post_exit_20d_max_gain_adaptive_pct": pe20_b,
        "post_exit_20d_max_gain_diff_pct": (
            round(pe20_b - pe20_a, 2) if (pe20_a is not None and pe20_b is not None) else None
        ),
        "post_exit_60d_max_gain_baseline_pct": pe60_a,
        "post_exit_60d_max_gain_adaptive_pct": pe60_b,
        "post_exit_60d_max_gain_diff_pct": (
            round(pe60_b - pe60_a, 2) if (pe60_a is not None and pe60_b is not None) else None
        ),
        "daily_washout_warning_episodes_seen_by_adaptive": adaptive.get(
            "daily_below_ma20_warning_episodes"
        ),
        "verdict_cn": verdict,
    }


def compare_v10_vs_v11(v10: Mapping[str, Any], v11: Mapping[str, Any]) -> dict[str, Any]:
    """Compare the multi-timeframe ruler before (V1.0) and after (V1.1) improvements."""
    same_exit = v10.get("exit_date") == v11.get("exit_date") and v10.get("exit_reason") == v11.get(
        "exit_reason"
    )
    ret_diff = round(float(v11["exit_return_pct"]) - float(v10["exit_return_pct"]), 2)
    dd_diff = round(
        float(v11["max_drawdown_during_hold_pct"]) - float(v10["max_drawdown_during_hold_pct"]), 2
    )
    days_diff = int(v11["holding_trading_days"]) - int(v10["holding_trading_days"])
    half_trim = bool(v11.get("half_trim_triggered"))
    if half_trim:
        verdict = (
            f"V1.1 高位半仓日线止盈于 {v11.get('half_trim_date')} 触发（半仓收益 {v11.get('half_trim_return_pct'):+.2f}%），"
            f"剩余半仓守周线至 {v11.get('exit_date')}（{v11.get('exit_reason_cn')}）；"
            f"加权总收益 {float(v10['exit_return_pct']):+.2f}% → {float(v11['exit_return_pct']):+.2f}%（差 {ret_diff:+.2f} 个百分点），"
            f"最大回撤 {float(v10['max_drawdown_during_hold_pct']):+.2f}% → {float(v11['max_drawdown_during_hold_pct']):+.2f}%（差 {dd_diff:+.2f} 个百分点）。"
        )
    elif same_exit and ret_diff == 0 and dd_diff == 0:
        verdict = "V1.1 改进未触发：V1.0 与 V1.1 退出完全一致。"
    else:
        verdict = (
            f"V1.0 → V1.1：退出日 {v10.get('exit_date')} → {v11.get('exit_date')}（持有天数差 {days_diff:+d} 日），"
            f"收益 {float(v10['exit_return_pct']):+.2f}% → {float(v11['exit_return_pct']):+.2f}%（差 {ret_diff:+.2f} 个百分点），"
            f"最大回撤 {float(v10['max_drawdown_during_hold_pct']):+.2f}% → {float(v11['max_drawdown_during_hold_pct']):+.2f}%（差 {dd_diff:+.2f} 个百分点）。"
        )
    return {
        "same_exit": bool(same_exit),
        "exit_date_v10": v10.get("exit_date"),
        "exit_date_v11": v11.get("exit_date"),
        "exit_reason_v10_cn": v10.get("exit_reason_cn"),
        "exit_reason_v11_cn": v11.get("exit_reason_cn"),
        "holding_days_diff": days_diff,
        "return_diff_pct": ret_diff,
        "max_drawdown_diff_pct": dd_diff,
        "half_trim_triggered": half_trim,
        "half_trim_date": v11.get("half_trim_date"),
        "half_trim_return_pct": v11.get("half_trim_return_pct"),
        "verdict_cn": verdict,
    }


def simulate_daily_vs_adaptive_exit(
    daily_bars: Iterable[Mapping[str, Any]] | None,
    entry_date: str,
    profile: str,
    rules: Mapping[str, Any] | None = None,
    as_of: str | None = None,
    enable_v11_improvements: bool = True,
    industry_supply: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Strictly causal single-trade replay: pure-daily ruler (A) vs adaptive ruler (B).

    Baseline A always exits on the first confirmed daily MA20 breakdown
    (``daily_breakdown_confirm_days`` consecutive closes below MA20) or the
    -10% hard-stop floor.  Plan B uses the routed profile's exit rule plus the
    same hard-stop floor (never cancelled).  Both are evaluated day by day
    using only data up to that day.

    V1.1 (``enable_v11_improvements=True``):
      * TREND_WEEKLY: high-gain split exit (trim half on the first confirmed
        daily MA20 breakdown while weekly is still intact, keep the other half
        on the Friday weekly MA10 lifeline).
      * CYCLE_WEEKLY_MONTHLY: cycle stage gate — if the causal weekly context
        as of the entry day is Stage 4 decline (or close < weekly MA20 with
        weekly MA30 slope <= 0), or a human-signed supply card triggers
        ``supply_exit_warn``, the adaptive run is downgraded to TACTICAL_DAILY.
    ``enable_v11_improvements=False`` reproduces V1.0 exactly.
    """
    rules = _resolve_rules(rules)
    _validate_profile(profile, rules)
    bars, dates, closes, ma20 = _prepare_bars(daily_bars, as_of, rules)
    if not bars:
        raise ValueError("日线序列为空，无法回放")
    start_idx = next(
        (i for i, b in enumerate(bars) if b["trade_date"] >= str(entry_date)[:10]), None
    )
    if start_idx is None:
        raise ValueError(f"入场日 {entry_date} 不在日线序列范围内")
    baseline = _run_single_exit(
        bars, dates, closes, ma20, start_idx, "TACTICAL_DAILY", rules, enable_v11_improvements
    )

    adaptive_profile = profile
    gate_triggered = False
    gate_reasons: list[str] = []
    gate_triggers: list[str] = []
    if enable_v11_improvements and profile == "CYCLE_WEEKLY_MONTHLY":
        gate = _cycle_stage_gate(rules)
        if gate["enabled"]:
            entry_day = bars[start_idx]["trade_date"]
            weekly_at_entry = aggregate_weekly_bars_causal(bars, entry_day, rules=rules)
            blocked_w, trig_w, reasons_w = _cycle_gate_weekly_check(weekly_at_entry, rules)
            blocked_s, trig_s, reasons_s = _cycle_gate_supply_check(industry_supply, rules)
            if blocked_w or blocked_s:
                gate_triggered = True
                gate_triggers = trig_w + trig_s
                gate_reasons = reasons_w + reasons_s
                adaptive_profile = gate["fallback_profile"]

    adaptive = _run_single_exit(
        bars, dates, closes, ma20, start_idx, adaptive_profile, rules, enable_v11_improvements
    )
    comparison = compare_exit_runs(baseline, adaptive)
    if gate_triggered:
        comparison["verdict_cn"] = (
            f"V1.1 强周期股门禁触发（{'；'.join(gate_reasons)}）：本轮自动降级回【{PROFILE_CN.get(adaptive_profile, adaptive_profile)}】"
            f"按日线纪律执行；{comparison['verdict_cn']}"
        )
    return {
        "schema": EXIT_SIM_SCHEMA,
        "governance": dict(GOVERNANCE_LABELS),
        "profile": profile,
        "profile_cn": PROFILE_CN.get(profile, profile),
        "requested_profile": profile,
        "effective_adaptive_profile": adaptive_profile,
        "effective_adaptive_profile_cn": PROFILE_CN.get(adaptive_profile, adaptive_profile),
        "v11_improvements_enabled": bool(enable_v11_improvements),
        "cycle_stage_gate_triggered": bool(gate_triggered),
        "cycle_stage_gate_triggers": gate_triggers,
        "cycle_stage_gate_reasons_cn": gate_reasons,
        "requested_entry_date": str(entry_date)[:10],
        "actual_entry_date": baseline["entry_date"],
        "baseline_daily": baseline,
        "adaptive": adaptive,
        "comparison": comparison,
        "guardrail_note_cn": _fixed_guardrail_note(rules),
    }


def _run_walk_forward(
    bars: list[dict[str, Any]],
    dates: list[dt.date],
    closes: list[float],
    ma20: list[float | None],
    start_idx: int,
    profile: str,
    rules: Mapping[str, Any],
    enable_v11_improvements: bool = True,
    industry_supply: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    ma = _moving_averages(rules)
    guard = _guardrails(rules)
    floor = guard["max_hard_stop_loss_pct"]
    split_cfg = _high_gain_split_exit(rules)
    gate_cfg = _cycle_stage_gate(rules)
    split_confirm_days = int(split_cfg["daily_confirm_days"])
    half_trim_ratio = float(split_cfg["half_trim_ratio"])
    n = len(bars)
    wt = _ConfirmedPeriodTracker("W")
    mt = _ConfirmedPeriodTracker("M")
    hard_stop_price = None

    in_pos = False
    initialized = False
    entry_i: int | None = None
    entry_px: float | None = None
    round_profile = profile
    round_gate_triggered = False
    round_gate_triggers: list[str] = []
    half_trimmed = False
    half_trim_i: int | None = None
    half_trim_price: float | None = None
    trades: list[dict[str, Any]] = []
    warn_episodes = 0
    warn_days = 0
    below_run = False

    def _close_trade(i: int, reason: str) -> None:
        nonlocal in_pos, entry_i, entry_px, hard_stop_price, below_run
        nonlocal round_profile, round_gate_triggered, round_gate_triggers
        nonlocal half_trimmed, half_trim_i, half_trim_price
        assert entry_i is not None and entry_px is not None
        exit_close = closes[i]
        peak = closes[entry_i]
        max_dd = 0.0
        if half_trimmed and half_trim_price is not None and half_trim_i is not None:
            half_ret = half_trim_price / entry_px - 1.0
            rem_ret = exit_close / entry_px - 1.0
            total_ret = half_trim_ratio * half_ret + (1.0 - half_trim_ratio) * rem_ret
            eq_peak = 0.0
            trim_unit = half_trim_ratio * (half_trim_price / entry_px)
            for k in range(entry_i, i + 1):
                if k < half_trim_i:
                    eq = closes[k] / entry_px
                else:
                    eq = trim_unit + (1.0 - half_trim_ratio) * (closes[k] / entry_px)
                if eq > eq_peak:
                    eq_peak = eq
                dd = eq / eq_peak - 1.0 if eq_peak > 0 else 0.0
                if dd < max_dd:
                    max_dd = dd
        else:
            for c in closes[entry_i : i + 1]:
                if c > peak:
                    peak = c
                dd = c / peak - 1.0
                if dd < max_dd:
                    max_dd = dd
            half_ret = None
            rem_ret = exit_close / entry_px - 1.0
            total_ret = rem_ret
        base_cn = EXIT_REASON_CN.get(reason, reason)
        if half_trimmed:
            exit_reason_cn = (
                f"高位半仓日线止盈（日线连续{split_confirm_days}日跌破MA20锁定{half_trim_ratio * 100:.0f}%仓位）"
                f" + 剩余半仓{base_cn}"
            )
        else:
            exit_reason_cn = base_cn
        trades.append(
            {
                "entry_date": bars[entry_i]["trade_date"],
                "entry_close": _round(entry_px),
                "exit_date": bars[i]["trade_date"],
                "exit_close": _round(exit_close),
                "holding_trading_days": int(i - entry_i),
                "return_pct": _round(total_ret * 100.0, 2),
                "max_drawdown_during_hold_pct": _round(max_dd * 100.0, 2),
                "exit_reason": reason,
                "exit_reason_cn": exit_reason_cn,
                "round_profile": round_profile,
                "round_profile_cn": PROFILE_CN.get(round_profile, round_profile),
                "cycle_stage_gate_triggered": bool(round_gate_triggered),
                "cycle_stage_gate_triggers": list(round_gate_triggers),
                "half_trim_triggered": bool(half_trimmed),
                "half_trim_date": bars[half_trim_i]["trade_date"]
                if half_trimmed and half_trim_i is not None
                else None,
                "half_trim_price": _round(half_trim_price) if half_trimmed else None,
                "half_trim_return_pct": _round(half_ret * 100.0, 2)
                if half_ret is not None
                else None,
                "remaining_half_return_pct": _round(rem_ret * 100.0, 2),
                "return_weighting_note_cn": (
                    f"加权总收益 = {half_trim_ratio * 100:.0f}% × 半仓止盈收益 + {(1.0 - half_trim_ratio) * 100:.0f}% × 剩余半仓收益"
                    if half_trimmed
                    else "未触发高位半仓日线止盈：按全额持仓收益计算。"
                ),
            }
        )
        in_pos = False
        entry_i = None
        entry_px = None
        hard_stop_price = None
        below_run = False
        round_profile = profile
        round_gate_triggered = False
        round_gate_triggers = []
        half_trimmed = False
        half_trim_i = None
        half_trim_price = None

    for i in range(start_idx, n):
        close = closes[i]
        d = dates[i]
        wt.update(d, close)
        mt.update(d, close)
        m = ma20[i]

        if not in_pos:
            enter = False
            if not initialized:
                initialized = True
                enter = True
            elif m is not None and close > m:
                if profile == "TACTICAL_DAILY":
                    prev_m = ma20[i - 1] if i >= 1 else None
                    enter = bool(prev_m is not None and closes[i - 1] > prev_m)
                elif profile == "TREND_WEEKLY":
                    wlast, wma = wt.last(), wt.ma(ma["weekly_ma_guard"])
                    enter = bool(wlast is not None and wma is not None and wlast > wma)
                elif profile == "CYCLE_WEEKLY_MONTHLY":
                    wlast, wma = wt.last(), wt.ma(ma["weekly_ma_life"])
                    enter = bool(wlast is not None and wma is not None and wlast > wma)
                else:  # DIVIDEND_MONTHLY
                    wlast, wma = wt.last(), wt.ma(ma["weekly_ma_life"])
                    mlast, mma = mt.last(), mt.ma(ma["monthly_ma_guard"])
                    enter = bool(
                        wlast is not None
                        and wma is not None
                        and wlast > wma
                        and mlast is not None
                        and mma is not None
                        and mlast > mma
                    )
            if enter:
                # V1.1 改进2：每轮开仓当日按 <= entry_date 的严格因果周线上下文决定该轮主视角
                round_profile = profile
                round_gate_triggered = False
                round_gate_triggers = []
                if (
                    enable_v11_improvements
                    and profile == "CYCLE_WEEKLY_MONTHLY"
                    and gate_cfg["enabled"]
                ):
                    wctx = _tracker_weekly_context(wt, close, ma)
                    blocked_w, trig_w, _ = _cycle_gate_weekly_check(wctx, rules)
                    blocked_s, trig_s, _ = _cycle_gate_supply_check(industry_supply, rules)
                    if blocked_w or blocked_s:
                        round_profile = gate_cfg["fallback_profile"]
                        round_gate_triggered = True
                        round_gate_triggers = trig_w + trig_s
                in_pos = True
                entry_i = i
                entry_px = close
                hard_stop_price = close * (1.0 + floor)
                below_run = False
                half_trimmed = False
                half_trim_i = None
                half_trim_price = None
            continue

        # in position
        below = m is not None and close < m
        if below:
            warn_days += 1
            if not below_run:
                warn_episodes += 1
        below_run = below

        if hard_stop_price is not None and close <= hard_stop_price:
            _close_trade(i, "HARD_STOP_FLOOR")
            continue

        reason: str | None = None
        if round_profile == "TACTICAL_DAILY":
            if m is not None and close < m:
                if (
                    _daily_breakdown_run_len(closes, ma20, i)
                    >= guard["daily_breakdown_confirm_days"]
                ):
                    reason = "DAILY_MA20_2DAY"
        elif round_profile == "TREND_WEEKLY":
            if wt.just_confirmed_today:
                wma, wlast = wt.ma(ma["weekly_ma_guard"]), wt.last()
                if wma is not None and wlast is not None and wlast < wma:
                    reason = "WEEKLY_MA10_CONFIRMED"
            if (
                reason is None
                and enable_v11_improvements
                and split_cfg["enabled"]
                and round_profile in split_cfg["applies_to_profiles"]
                and not half_trimmed
                and m is not None
                and close < m
                and _daily_breakdown_run_len(closes, ma20, i) >= split_confirm_days
            ):
                if entry_i is not None and entry_px is not None:
                    qualified, _, _ = _high_gain_condition(
                        closes, ma20, entry_i, i, entry_px, split_cfg
                    )
                else:
                    qualified = False
                if qualified:
                    half_trimmed = True
                    half_trim_i = i
                    half_trim_price = close
        else:
            if wt.just_confirmed_today:
                wma, wlast = wt.ma(ma["weekly_ma_life"]), wt.last()
                if wma is not None and wlast is not None and wlast < wma:
                    reason = "WEEKLY_MA20_CONFIRMED"
            if reason is None and mt.just_confirmed_today:
                mma, mlast = mt.ma(ma["monthly_ma_guard"]), mt.last()
                if mma is not None and mlast is not None and mlast < mma:
                    reason = "MONTHLY_MA10_CONFIRMED"
        if reason is not None:
            _close_trade(i, reason)

    if in_pos and entry_i is not None:
        _close_trade(n - 1, "WINDOW_END_STILL_HELD")

    compound = 1.0
    for t in trades:
        compound *= 1.0 + float(t["return_pct"]) / 100.0
    wins = [t for t in trades if float(t["return_pct"]) > 0]
    rets = [float(t["return_pct"]) for t in trades]
    max_dd_trade = min((float(t["max_drawdown_during_hold_pct"]) for t in trades), default=None)
    downgraded = sum(
        1
        for t in trades
        if t.get("cycle_stage_gate_triggered") and t.get("round_profile") != profile
    )
    half_trims = sum(1 for t in trades if t.get("half_trim_triggered"))
    round_counts: dict[str, int] = {}
    for t in trades:
        rp = str(t.get("round_profile") or profile)
        round_counts[rp] = round_counts.get(rp, 0) + 1
    return {
        "profile": profile,
        "profile_cn": PROFILE_CN.get(profile, profile),
        "v11_improvements_enabled": bool(enable_v11_improvements),
        "window_start": bars[start_idx]["trade_date"],
        "window_end": bars[-1]["trade_date"],
        "initial_entry_date": bars[start_idx]["trade_date"],
        "trade_count": len(trades),
        "compound_return_pct": _round((compound - 1.0) * 100.0, 2),
        "total_holding_trading_days": int(sum(int(t["holding_trading_days"]) for t in trades)),
        "win_count": len(wins),
        "win_rate_pct": _round(len(wins) / len(trades) * 100.0, 2) if trades else None,
        "avg_trade_return_pct": _round(sum(rets) / len(rets), 2) if rets else None,
        "best_trade_return_pct": _round(max(rets), 2) if rets else None,
        "worst_trade_return_pct": _round(min(rets), 2) if rets else None,
        "worst_single_trade_max_drawdown_pct": _round(max_dd_trade, 2)
        if max_dd_trade is not None
        else None,
        "hard_stop_count": int(sum(1 for t in trades if t["exit_reason"] == "HARD_STOP_FLOOR")),
        "tactical_downgraded_round_count": int(downgraded),
        "half_trim_trade_count": int(half_trims),
        "round_profile_counts": round_counts,
        "ignored_daily_warning_episodes": int(warn_episodes),
        "ignored_daily_warning_days": int(warn_days),
        "buy_and_hold_return_pct": _round((closes[-1] / closes[start_idx] - 1.0) * 100.0, 2),
        "trades": trades,
    }


def simulate_daily_vs_adaptive_walk_forward(
    daily_bars: Iterable[Mapping[str, Any]] | None,
    profile: str,
    rules: Mapping[str, Any] | None = None,
    as_of: str | None = None,
    entry_date: str | None = None,
    enable_v11_improvements: bool = True,
    industry_supply: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Auxiliary rolling multi-wave replay across the full window.

    The task specifies a single entry-to-exit replay; this auxiliary extension
    chains re-entries across 3.5-year data to expose slow-exit whipsaw costs.
    Re-entry rules are V1_CANDIDATE_UNCALIBRATED (see ``guardrails.reentry_rule_cn``).
    When ``profile == "TACTICAL_DAILY"`` the adaptive run is identical to the
    pure-daily baseline by construction.

    V1.1 (``enable_v11_improvements=True``): each round decides its own profile
    at entry using only confirmed weekly data <= entry_date (cycle stage gate:
    Stage 4 / close < weekly MA20 with weekly MA30 slope <= 0 / signed supply
    exit warning -> TACTICAL_DAILY for that round); TREND_WEEKLY rounds use the
    high-gain half-trim split exit.  ``enable_v11_improvements=False``
    reproduces V1.0 exactly.
    """
    rules = _resolve_rules(rules)
    _validate_profile(profile, rules)
    bars, dates, closes, ma20 = _prepare_bars(daily_bars, as_of, rules)
    if not bars:
        raise ValueError("日线序列为空，无法回放")
    if entry_date is not None:
        start_idx = next(
            (i for i, b in enumerate(bars) if b["trade_date"] >= str(entry_date)[:10]), None
        )
        if start_idx is None:
            raise ValueError(f"起始日 {entry_date} 不在日线序列范围内")
    else:
        start_idx = 0

    baseline = _run_walk_forward(
        bars, dates, closes, ma20, start_idx, "TACTICAL_DAILY", rules, enable_v11_improvements
    )
    adaptive = _run_walk_forward(
        bars,
        dates,
        closes,
        ma20,
        start_idx,
        profile,
        rules,
        enable_v11_improvements,
        industry_supply,
    )
    compound_diff = round(
        float(adaptive["compound_return_pct"]) - float(baseline["compound_return_pct"]), 2
    )
    better = compound_diff > 0
    v11_note = ""
    if enable_v11_improvements and profile != "TACTICAL_DAILY":
        dn = int(adaptive.get("tactical_downgraded_round_count") or 0)
        ht = int(adaptive.get("half_trim_trade_count") or 0)
        if dn:
            v11_note += f"（V1.1 强周期股门禁将 {dn} 轮开仓降级为日线主视角严格止损）"
        if ht:
            v11_note += f"（V1.1 高位半仓日线止盈触发 {ht} 笔）"
    if profile == "TACTICAL_DAILY":
        verdict = (
            f"短线日线档：自适应多周期与纯日线完全一致（{baseline['trade_count']} 笔，复利 {baseline['compound_return_pct']:+.2f}%），"
            "未发生慢跑。"
        )
    else:
        verdict = (
            f"滚动多轮：纯日线 {baseline['trade_count']} 笔复利 {baseline['compound_return_pct']:+.2f}%，"
            f"多周期（{adaptive['profile_cn']}）{adaptive['trade_count']} 笔复利 {adaptive['compound_return_pct']:+.2f}%"
            f"（差 {compound_diff:+.2f} 个百分点）{v11_note}；"
            + (
                "多周期在完整周期上占优，减少了频繁洗出并捕捉到更大级别主升。"
                if compound_diff > 0
                else (
                    "多周期在完整周期上落后：周/月线确认滞后带来更大回吐与再入场磨损，需如实披露。"
                    if compound_diff < 0
                    else "两种尺子完整周期复利持平。"
                )
            )
        )
    return {
        "schema": WALK_FORWARD_SCHEMA,
        "governance": dict(GOVERNANCE_LABELS),
        "profile": profile,
        "profile_cn": PROFILE_CN.get(profile, profile),
        "v11_improvements_enabled": bool(enable_v11_improvements),
        "window_start": bars[start_idx]["trade_date"],
        "window_end": bars[-1]["trade_date"],
        "baseline_daily": baseline,
        "adaptive": adaptive,
        "comparison": {
            "compound_return_diff_pct": compound_diff,
            "trade_count_diff": int(adaptive["trade_count"]) - int(baseline["trade_count"]),
            "total_holding_trading_days_diff": int(adaptive["total_holding_trading_days"])
            - int(baseline["total_holding_trading_days"]),
            "adaptive_better": bool(better) if profile != "TACTICAL_DAILY" else None,
            "tactical_downgraded_round_count": int(
                adaptive.get("tactical_downgraded_round_count") or 0
            ),
            "half_trim_trade_count": int(adaptive.get("half_trim_trade_count") or 0),
            "verdict_cn": verdict,
        },
        "reentry_rule_cn": (rules.get("guardrails") or {}).get("reentry_rule_cn"),
        "guardrail_note_cn": _fixed_guardrail_note(rules),
    }


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def count_forbidden_words(text: str) -> dict[str, int]:
    return {w: int(text.count(w)) for w in FORBIDDEN_WORDS}


def scan_forbidden_in_payload(payload: Any) -> dict[str, int]:
    text = json.dumps(payload, ensure_ascii=False)
    return count_forbidden_words(text)


def scan_forbidden_in_text(text: str) -> dict[str, int]:
    return count_forbidden_words(text)


# ---------------------------------------------------------------------------
# Markdown renderer
# ---------------------------------------------------------------------------


def _fmt_num(v: Any, digits: int = 2) -> str:
    if v is None:
        return "未知"
    try:
        return f"{float(v):.{digits}f}"
    except TypeError, ValueError:
        return str(v)


def _fmt_pct_points(v: Any, digits: int = 2) -> str:
    if v is None:
        return "未知"
    try:
        return f"{float(v):+.{digits}f}%"
    except TypeError, ValueError:
        return str(v)


def _render_v11_card_md(card: Mapping[str, Any] | None) -> list[str]:
    if not card:
        return []
    L: list[str] = []
    L.append(f"## {card.get('title_cn', 'V1.0 → V1.1 改进前后客观对照卡')}")
    L.append("")
    L.append(f"- 同口径说明：{card.get('subtitle_cn')}")
    L.append(f"- 总评：{card.get('verdict_cn')}")
    L.append("")
    L.append("### 改善了哪些")
    for x in card.get("improvements_cn") or []:
        L.append(f"- {x}")
    L.append("")
    L.append("### 哪些保持不变")
    for x in card.get("unchanged_cn") or []:
        L.append(f"- {x}")
    L.append("")
    L.append("### 副作用与边界（如实披露）")
    for x in card.get("side_effects_cn") or []:
        L.append(f"- {x}")
    L.append("")
    rows = card.get("key_symbols") or []
    if rows:
        L.append(
            "| 标的 | 来源 | 档位 | A 纯日线 | B0 多周期 V1.0 | B1 多周期 V1.1 | B1-B0 差 | 说明 |"
        )
        L.append("|---|---|---|---|---|---|---|---|")
        for r in rows:
            L.append(
                f"| {r.get('name')} | {r.get('source_cn')} | {r.get('profile_cn')} | {r.get('a_cn')} | "
                f"{r.get('b0_cn')} | {r.get('b1_cn')} | {r.get('b1_vs_b0_cn')} | {r.get('note_cn')} |"
            )
        L.append("")
    return L


def render_markdown(payload: Mapping[str, Any]) -> str:
    """Render the replay payload as a Chinese Markdown report."""
    L: list[str] = []
    L.append(f"# {payload.get('title', 'IDEA-009 多周期动态主视角原型与历史对比回放')}")
    L.append("")
    L.append(
        f"- 生成日期：{payload.get('as_of_date')}（本地时间 {payload.get('generated_at_local', '未知')}）"
    )
    L.append(
        "- 治理标签：`status=PROPOSED`、`authority=false`、`investment_value=UNKNOWN`、"
        "`param_status=V1_CANDIDATE_UNCALIBRATED`、`live_execution_blocked=true`、`broker_connected=false`"
    )
    L.append(
        f"- 网络请求：{payload.get('network_requests', 0)}（纯离线只读本机已有数据，全部在后复权 HFQ 序列上计算）"
    )
    L.append(f"- 固定护栏：{payload.get('fixed_guardrail_note_cn', FIXED_GUARDRAIL_NOTE_CN)}")
    L.append("")
    L.append("## 阅读提示")
    L.append("")
    L.append(
        "本报告只做**只读对照视角**的历史回放：所有参数均为未校准候选参数；回放结果好坏如实披露，"
        "不构成投资建议、不构成自动交易指令，也不篡改 IDEA-009 原日线主裁判。"
    )
    L.append("")
    L.extend(_render_v11_card_md(payload.get("v11_comparison_card")))

    # ---- Section 1 ----
    s1 = payload.get("section1_classic_cases") or {}
    L.append(f"## 一、{s1.get('title_cn', '12 个经典案例：纯日线尺子 vs 动态多周期尺子')}")
    L.append("")
    for line in s1.get("methodology_cn") or []:
        L.append(f"- {line}")
    L.append("")
    stitch = s1.get("history_stitch_check") or []
    if stitch:
        L.append("**案例窗口前历史拼接一致性核对（只读 IDEA-001 price_store 同口径后复权）：**")
        L.append("")
        L.append("| 案例 | 名称 | 重叠交易日 | 最大价差 | 状态 |")
        L.append("|---|---|---:|---:|---|")
        for row in stitch:
            L.append(
                f"| {row.get('case_id')} | {row.get('name')} | {row.get('overlap_days')} | "
                f"{_fmt_num(row.get('max_abs_diff_pct'), 4)}% | {row.get('status_cn')} |"
            )
        L.append("")
    summ = s1.get("summary") or {}
    L.append("### 核心统计")
    L.append("")
    counts_cn = summ.get("routed_profile_counts_cn") or {}
    L.append("- 档位路由分布：" + "；".join(f"{k} {v} 例" for k, v in counts_cn.items()))
    for line in summ.get("honest_findings_cn") or []:
        L.append(f"- {line}")
    L.append("")
    L.append(
        "| 案例 | 名称 | 行业 | 角色 | 档位 | 入场日 | A 纯日线 退出/收益/回撤 | B0 多周期 V1.0 退出/收益/回撤 | B1 多周期 V1.1 退出/收益/回撤 | B1-B0 收益差 | B1-B0 回撤差 |"
    )
    L.append("|---|---|---|---|---|---|---|---|---|---:|---:|")
    for c in s1.get("cases") or []:
        a = c.get("baseline_daily") or {}
        b0 = c.get("adaptive_v10") or {}
        b = c.get("adaptive") or {}
        v = c.get("v11_vs_v10") or {}
        route = c.get("route") or {}
        L.append(
            f"| {c.get('case_id')} | {c.get('name')} | {c.get('industry')} | {c.get('role_cn')} | "
            f"{route.get('effective_profile_cn')} | {c.get('entry_date')} | "
            f"{a.get('exit_date')} / {_fmt_pct_points(a.get('exit_return_pct'))} / {_fmt_pct_points(a.get('max_drawdown_during_hold_pct'))} | "
            f"{b0.get('exit_date')} / {_fmt_pct_points(b0.get('exit_return_pct'))} / {_fmt_pct_points(b0.get('max_drawdown_during_hold_pct'))} | "
            f"{b.get('exit_date')} / {_fmt_pct_points(b.get('exit_return_pct'))} / {_fmt_pct_points(b.get('max_drawdown_during_hold_pct'))} | "
            f"{_fmt_pct_points(v.get('return_diff_pct'))} | {_fmt_pct_points(v.get('max_drawdown_diff_pct'))} |"
        )
    L.append("")
    L.append("### 案例逐一明细（含 B0/B1 对照与退出后 20/60 日后续最高涨幅）")
    L.append("")
    for c in s1.get("cases") or []:
        route = c.get("route") or {}
        a = c.get("baseline_daily") or {}
        b0 = c.get("adaptive_v10") or {}
        b = c.get("adaptive") or {}
        cmp_ = c.get("comparison") or {}
        v = c.get("v11_vs_v10") or {}
        L.append(
            f"#### {c.get('case_id')} {c.get('name')}（{c.get('code')}，{c.get('industry')}，{c.get('role_cn')}）"
        )
        L.append("")
        L.append(
            f"- 案例节奏：{c.get('driver_type_cn')}；{c.get('tempo_rhythm_cn')}；{c.get('regime_cn')}"
        )
        L.append(
            f"- 观察窗口起点：{c.get('base_date')}；入场日：{c.get('entry_date')}（{c.get('entry_selection_basis_cn')}），入场收盘 {c.get('entry_close')}"
        )
        L.append(
            f"- 路由输入（历史代理口径）：基本面 {c.get('fundamental_grade_input_cn')}（{c.get('fundamental_input_note_cn')}）；大盘 {c.get('macro_input_cn')}；板块相对强弱：{c.get('sector_rs_input_cn')}"
        )
        L.append(
            f"- 周线上下文（入场日）：{(c.get('weekly_context_at_entry') or {}).get('summary_cn')}"
        )
        L.append(
            f"- 路由结论：推荐【{route.get('natural_recommended_profile_cn')}】→ 生效【{route.get('effective_profile_cn')}】；护栏触发：{guardrail_triggers_cn(route.get('guardrail_triggers'))}"
        )
        for r in route.get("routing_reasons_cn") or []:
            L.append(f"  - {r}")
        L.append(
            f"- 纯日线尺子（A）：{a.get('exit_date')} 退出（{a.get('exit_reason_cn')}），持有 {a.get('holding_trading_days')} 个交易日，"
            f"退出收益 {_fmt_pct_points(a.get('exit_return_pct'))}，持有期最大回撤 {_fmt_pct_points(a.get('max_drawdown_during_hold_pct'))}，"
            f"退出后 20/60 日最高涨幅 {_fmt_pct_points(a.get('post_exit_20d_max_gain_pct'))} / {_fmt_pct_points(a.get('post_exit_60d_max_gain_pct'))}"
        )
        L.append(
            f"- 多周期尺子 V1.0（B0，{b0.get('profile_cn')}）：{b0.get('exit_date')} 退出（{b0.get('exit_reason_cn')}），持有 {b0.get('holding_trading_days')} 个交易日，"
            f"退出收益 {_fmt_pct_points(b0.get('exit_return_pct'))}，持有期最大回撤 {_fmt_pct_points(b0.get('max_drawdown_during_hold_pct'))}"
        )
        L.append(
            f"- 多周期尺子 V1.1（B1，{b.get('profile_cn')}）：{b.get('exit_date')} 退出（{b.get('exit_reason_cn')}），持有 {b.get('holding_trading_days')} 个交易日，"
            f"退出收益 {_fmt_pct_points(b.get('exit_return_pct'))}，持有期最大回撤 {_fmt_pct_points(b.get('max_drawdown_during_hold_pct'))}，"
            f"退出后 20/60 日最高涨幅 {_fmt_pct_points(b.get('post_exit_20d_max_gain_pct'))} / {_fmt_pct_points(b.get('post_exit_60d_max_gain_pct'))}；"
            f"持有期间忽略日线破 MA20 预警 {b.get('daily_below_ma20_warning_episodes')} 次"
        )
        if b.get("half_trim_triggered"):
            L.append(
                f"- V1.1 高位半仓日线止盈：{b.get('half_trim_date')} 按当日收盘 {b.get('half_trim_price')} 止盈 {float(b.get('half_trim_ratio') or 0.5) * 100:.0f}% 仓位"
                f"（半仓收益 {_fmt_pct_points(b.get('half_trim_return_pct'))}），剩余半仓持有至 {b.get('exit_date')}（收益 {_fmt_pct_points(b.get('remaining_half_return_pct'))}）；"
                f"{b.get('return_weighting_note_cn')}；{b.get('max_drawdown_basis_cn')}"
            )
        L.append(f"- B1 相对纯日线对比结论：{cmp_.get('verdict_cn')}")
        L.append(f"- B0 → B1 对照：{v.get('verdict_cn')}")
        cf = c.get("counterfactual_wrong_weekly")
        if cf:
            L.append(
                f"- 反事实（若错误切到周线主视角，仅作检验 2 警示）：{cf.get('exit_date')} 退出（{cf.get('exit_reason_cn')}），"
                f"持有 {cf.get('holding_trading_days')} 日，退出收益 {_fmt_pct_points(cf.get('exit_return_pct'))}，"
                f"持有期最大回撤 {_fmt_pct_points(cf.get('max_drawdown_during_hold_pct'))}。{c.get('counterfactual_note_cn') or ''}"
            )
        L.append("")

    # ---- Section 2 ----
    s2 = payload.get("section2_cycle_dividend_3y") or {}
    L.append(f"## 二、{s2.get('title_cn', '化工周期 & 红利长牛 3.5 年周月线回放')}")
    L.append("")
    for line in s2.get("methodology_cn") or []:
        L.append(f"- {line}")
    L.append("")
    win = s2.get("window") or {}
    L.append(
        f"- 回放窗口：{win.get('start')} 至 {win.get('end')}（{win.get('trading_days')} 个交易日）"
    )
    L.append("")
    for line in (s2.get("summary") or {}).get("honest_findings_cn") or []:
        L.append(f"- {line}")
    L.append("")
    L.append("### 单次入场回放（spec 主模拟器：窗口首日入场；A / B0 / B1）")
    L.append("")
    L.append(
        "| 标的 | 名称 | 档位 | A 纯日线 退出/收益/回撤 | B0 多周期 V1.0 退出/收益/回撤 | B1 多周期 V1.1 退出/收益/回撤 | 退出后 20/60 日最高涨幅（纯日线） |"
    )
    L.append("|---|---|---|---|---|---|---|")
    for sym in s2.get("symbols") or []:
        fw = sym.get("first_wave") or {}
        a = fw.get("baseline_daily") or {}
        b0 = fw.get("adaptive_v10") or {}
        b = fw.get("adaptive") or {}
        L.append(
            f"| {sym.get('symbol')} | {sym.get('name')} | {(sym.get('route') or {}).get('effective_profile_cn')} | "
            f"{a.get('exit_date')} / {_fmt_pct_points(a.get('exit_return_pct'))} / {_fmt_pct_points(a.get('max_drawdown_during_hold_pct'))} | "
            f"{b0.get('exit_date')} / {_fmt_pct_points(b0.get('exit_return_pct'))} / {_fmt_pct_points(b0.get('max_drawdown_during_hold_pct'))} | "
            f"{b.get('exit_date')} / {_fmt_pct_points(b.get('exit_return_pct'))} / {_fmt_pct_points(b.get('max_drawdown_during_hold_pct'))} | "
            f"{_fmt_pct_points(a.get('post_exit_20d_max_gain_pct'))} / {_fmt_pct_points(a.get('post_exit_60d_max_gain_pct'))} |"
        )
    L.append("")
    L.append("### 滚动多轮完整周期回放（辅助检验，再入场规则未校准；A / B0 / B1）")
    L.append("")
    L.append(
        "| 标的 | 名称 | 组别 | 档位 | A 纯日线：笔数/复利/持仓日/胜率 | B0 多周期 V1.0：笔数/复利/持仓日/胜率 | B1 多周期 V1.1：笔数/复利/持仓日/胜率 | B1-B0 复利差 | 门禁降级轮数 | 结论 |"
    )
    L.append("|---|---|---|---|---|---|---|---:|---:|---|")
    for sym in s2.get("symbols") or []:
        mw = sym.get("multi_wave") or {}
        a = mw.get("baseline_daily") or {}
        b0 = mw.get("adaptive_v10") or {}
        b = mw.get("adaptive") or {}
        v = mw.get("v11_vs_v10") or {}
        L.append(
            f"| {sym.get('symbol')} | {sym.get('name')} | {sym.get('group_cn')} | {(sym.get('route') or {}).get('effective_profile_cn')} | "
            f"{a.get('trade_count')} / {_fmt_pct_points(a.get('compound_return_pct'))} / {a.get('total_holding_trading_days')} / {_fmt_num(a.get('win_rate_pct'), 1)}% | "
            f"{b0.get('trade_count')} / {_fmt_pct_points(b0.get('compound_return_pct'))} / {b0.get('total_holding_trading_days')} / {_fmt_num(b0.get('win_rate_pct'), 1)}% | "
            f"{b.get('trade_count')} / {_fmt_pct_points(b.get('compound_return_pct'))} / {b.get('total_holding_trading_days')} / {_fmt_num(b.get('win_rate_pct'), 1)}% | "
            f"{_fmt_pct_points(v.get('compound_return_diff_pct'))} | {v.get('tactical_downgraded_round_count', 0)} 轮 | {sym.get('honest_verdict_cn')} |"
        )
    L.append("")
    for sym in s2.get("symbols") or []:
        mw = sym.get("multi_wave") or {}
        a = mw.get("baseline_daily") or {}
        b0 = mw.get("adaptive_v10") or {}
        b = mw.get("adaptive") or {}
        v = mw.get("v11_vs_v10") or {}
        L.append(
            f"- **{sym.get('name')}（{sym.get('symbol')}）**：买入持有 {_fmt_pct_points(a.get('buy_and_hold_return_pct'))}；"
            f"B0→B1：{v.get('verdict_cn')} B1 相对纯日线：{(mw.get('comparison') or {}).get('verdict_cn')}。{sym.get('honest_verdict_cn')}"
        )
        trades_b1 = b.get("trades") or []
        if trades_b1:
            downgraded_entries = [
                f"{t.get('entry_date')}（{t.get('round_profile_cn')}）"
                for t in trades_b1
                if t.get("cycle_stage_gate_triggered")
            ]
            if downgraded_entries:
                L.append(f"  - V1.1 门禁降级轮次（开仓日）：{'、'.join(downgraded_entries)}")
            half_entries = [
                f"{t.get('entry_date')}（{t.get('half_trim_date')} 半仓止盈 {_fmt_pct_points(t.get('half_trim_return_pct'))}）"
                for t in trades_b1
                if t.get("half_trim_triggered")
            ]
            if half_entries:
                L.append(f"  - V1.1 高位半仓日线止盈轮次：{'、'.join(half_entries)}")
    L.append("")

    # ---- Section 3 ----
    s3 = payload.get("section3_user_portfolio") or {}
    L.append(f"## 三、{s3.get('title_cn', '用户 6 只真实标的当前多周期体检')}")
    L.append("")
    for line in s3.get("methodology_cn") or []:
        L.append(f"- {line}")
    L.append("")
    macro = s3.get("macro_context") or {}
    L.append(f"- 大盘环境（IDEA-007 快慢时钟）：{macro.get('summary_cn')}")
    L.append("")
    L.append("### 当前体检 A / B0 / B1 同口径对照")
    L.append("")
    L.append(
        "| 标的 | 名称 | A 纯日线口径（日线信号） | B0 多周期 V1.0 路由/体检 | B1 多周期 V1.1 路由/体检 | 差异 |"
    )
    L.append("|---|---|---|---|---|---|")
    for sym in s3.get("symbols") or []:
        route = sym.get("route") or {}
        route_v10 = sym.get("route_v10") or {}
        pd = sym.get("pure_daily_stance") or {}
        pds = pd.get("daily_signal") or {}
        L.append(
            f"| {sym.get('symbol')} | {sym.get('name')} | {pds.get('status_cn')}；{pd.get('divergence_status_cn')} | "
            f"自然推荐【{route_v10.get('natural_recommended_profile_cn')}】→ 生效【{route_v10.get('effective_profile_cn')}】 | "
            f"自然推荐【{route.get('natural_recommended_profile_cn')}】→ 生效【{route.get('effective_profile_cn')}】 | "
            f"{'路由发生变化' if sym.get('v11_route_changed') else '无变化'} |"
        )
    L.append("")
    L.append(
        "| 标的 | 名称 | 类别 | 行业 | 持仓状态 | 盈亏 | 基本面 | 板块强弱 | 推荐/生效主视角 | 日线 | 周线 | 月线 | 分歧/指引 | 硬止损红警 |"
    )
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for sym in s3.get("symbols") or []:
        route = sym.get("route") or {}
        stance = sym.get("stance") or {}
        ds = stance.get("daily_signal") or {}
        ws = stance.get("weekly_signal") or {}
        ms = stance.get("monthly_signal") or {}
        L.append(
            f"| {sym.get('symbol')} | {sym.get('name')} | {sym.get('kind_cn')} | {sym.get('industry')} | {sym.get('holding_status_cn')} | "
            f"{sym.get('pnl_display_cn') or _fmt_pct_points(sym.get('pnl_pct_raw'))} | {sym.get('fundamental_grade_cn')} | {_fmt_num(sym.get('sector_rs_score'), 1)} | "
            f"{route.get('natural_recommended_profile_cn')} → {route.get('effective_profile_cn')} | "
            f"{ds.get('status_cn')} | {ws.get('weinstein_stage_cn')}；{ws.get('last_bar_status_cn')} | "
            f"{ms.get('monthly_ma_status_cn')}；{ms.get('last_bar_status_cn')} | "
            f"{'是' if stance.get('weekly_daily_divergence') else '否'}；{stance.get('divergence_status_cn')} | "
            f"{'是' if sym.get('hard_stop_red_alert') else '否'} |"
        )
    L.append("")
    L.append("### 逐只体检明细")
    L.append("")
    for sym in s3.get("symbols") or []:
        route = sym.get("route") or {}
        stance = sym.get("stance") or {}
        ds = stance.get("daily_signal") or {}
        ws = stance.get("weekly_signal") or {}
        ms = stance.get("monthly_signal") or {}
        L.append(f"#### {sym.get('name')}（{sym.get('symbol')}，{sym.get('industry')}）")
        L.append("")
        L.append(
            f"- 状态：{sym.get('holding_status_cn')}；成本口径：{sym.get('cost_note_cn')}；当前浮盈亏：{sym.get('pnl_display_cn') or _fmt_pct_points(sym.get('pnl_pct_raw'))}"
        )
        L.append(
            f"- 路由：自然推荐【{route.get('natural_recommended_profile_cn')}】→ 生效【{route.get('effective_profile_cn')}】；基本面 {sym.get('fundamental_grade_cn')}；板块强弱 {_fmt_num(sym.get('sector_rs_score'), 1)}（{sym.get('sector_rs_source_cn')}）"
        )
        for r in route.get("routing_reasons_cn") or []:
            L.append(f"  - {r}")
        L.append(
            f"- 日线信号：{ds.get('status_cn')}（收盘 {ds.get('close')}，MA20 {ds.get('ma_life')}，连续跌破 {ds.get('below_ma20_consecutive_days')} 日）"
        )
        L.append(f"- 周线信号：{ws.get('signal_cn')}")
        L.append(f"- 月线信号：{ms.get('signal_cn')}")
        L.append(
            f"- 分歧状态：{stance.get('divergence_status_cn')}（是否存在日/周分歧：{'是' if stance.get('weekly_daily_divergence') else '否'}）"
        )
        L.append(f"- 操作指引：{stance.get('action_guidance_cn')}")
        if route.get("anti_self_deception_alert"):
            L.append(f"- 防自我欺骗红警：{route.get('anti_self_deception_alert_cn')}")
        if sym.get("hard_stop_red_alert"):
            L.append(f"- 硬止损红警：{sym.get('hard_stop_red_alert_cn')}")
        L.append("")
    demos = s3.get("anti_self_deception_demos") or []
    if demos:
        L.append("### 防自我欺骗护栏演示（两只浮亏持仓）")
        L.append("")
        for d in demos:
            L.append(f"#### {d.get('name')}（{d.get('symbol')}，浮盈亏 {d.get('pnl_pct_cn')}）")
            L.append("")
            L.append(
                f"- 真实路由：自然推荐【{(d.get('natural_route') or {}).get('natural_recommended_profile_cn')}】→ 生效【{(d.get('natural_route') or {}).get('effective_profile_cn')}】"
            )
            for line in d.get("demo_lines_cn") or []:
                L.append(f"- {line}")
            L.append("")
    pos_demo = s3.get("positive_control_demo")
    if pos_demo:
        L.append("### 正向对照教学示意（合成情景，非当前真实标的）")
        L.append("")
        L.append(f"- 情景：{pos_demo.get('scenario_cn')}")
        r = pos_demo.get("route") or {}
        L.append(
            f"- 结果：自然推荐【{r.get('natural_recommended_profile_cn')}】→ 生效【{r.get('effective_profile_cn')}】；允许升格：{'是' if r.get('upgraded_from_daily') else '否'}；红警：{'是' if r.get('anti_self_deception_alert') else '否'}"
        )
        for line in r.get("routing_reasons_cn") or []:
            L.append(f"  - {line}")
        L.append("")

    # ---- Validation & footer ----
    val = payload.get("validation") or {}
    L.append("## 四、离线与合规自检")
    L.append("")
    by_art = val.get("forbidden_words_by_artifact_total") or {}
    L.append(
        f"- 无源主体禁词计数（全产物）：{val.get('forbidden_words_total', 0)}"
        f"（共核对 {val.get('forbidden_word_terms_checked', len(FORBIDDEN_WORDS))} 项禁词；"
        f"分产物 payload/markdown/html = {by_art.get('payload', 0)} / {by_art.get('markdown', 0)} / {by_art.get('html', 0)}）"
    )
    L.append(
        f"- HTML 外链数：{val.get('html_external_links', 0)}；内嵌 JS `node --check`：{val.get('html_node_check')}"
    )
    L.append(f"- 裸英文枚举泄漏检查：{val.get('bare_enum_leak_check')}")
    refs_text = "; ".join(
        f"{k}: 存在={v.get('exists')}" for k, v in (payload.get("input_refs") or {}).items()
    )
    L.append(f"- 输入数据引用：{refs_text}")
    L.append("")
    for note in payload.get("notes") or []:
        L.append(f"- {note}")
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------------------
# HTML renderer (offline, zero external links, fully Chinese-mapped)
# ---------------------------------------------------------------------------


def _esc(value: Any) -> str:
    if value is None:
        return ""
    return _html.escape(str(value), quote=True)


def _pill(text: Any, cls: str = "p-gray") -> str:
    return f'<span class="pill {cls}">{_esc(text)}</span>'


def _fmt_pct_pt(value: Any) -> str:
    if value is None:
        return "未知"
    try:
        return f"{float(value):+.2f}%"
    except TypeError, ValueError:
        return _esc(value)


def _fmt_num_html(value: Any, digits: int = 2) -> str:
    if value is None:
        return "未知"
    try:
        return f"{float(value):.{digits}f}"
    except TypeError, ValueError:
        return _esc(value)


def _param_value_cn(entry: Mapping[str, Any]) -> str:
    key = str(entry.get("param_key") or "")
    val = entry.get("current_value")
    if key == "weekly_confirm_rule":
        return "周五，或由交易日历确认的当周最后交易日"
    if key == "monthly_confirm_rule":
        return "当月最后一个交易日（未传日历时用当月最后一个工作日近似）"
    if key == "reentry_rule_cn":
        return "短线档连续2日站上日MA20；趋势档站上日MA20且周线确认站上周MA10；周期/红利档站上日MA20且周线确认站上周MA20（红利档另需月线确认站上月MA10）"
    if key == "supply_support_confirmation":
        return "供不应求 + 无撤退警示 + 非供需冲突 + 人工已签认"
    if key == "routing_rule_priority":
        return "红利/周期行业优先于周线趋势主升，其余回落日线"
    if key in (
        "high_gain_split_exit.enabled",
        "cycle_stage_gate.enabled",
        "cycle_stage_gate.block_on_weekly_stage4",
        "cycle_stage_gate.block_on_supply_exit_warn",
    ):
        return "开启" if bool(val) else "关闭"
    val_num = _f(val)
    num = val_num if val_num is not None else 0.0
    if key == "high_gain_split_exit.min_peak_profit_pct":
        return f"峰值浮盈 ≥ +{num * 100:.0f}%"
    if key == "high_gain_split_exit.high_bias_ma20_threshold":
        return f"日MA20 乖离 ≥ +{num * 100:.0f}%"
    if key == "high_gain_split_exit.half_trim_ratio":
        return f"先止盈 {num * 100:.0f}% 仓位"
    if key == "high_gain_split_exit.daily_confirm_days":
        return f"日线连续 {int(num)} 日跌破 MA20 确认"
    if isinstance(val, list):
        return "、".join(str(x) for x in val)
    if isinstance(val, bool):
        return "开启" if val else "关闭"
    if isinstance(val, float):
        return f"{val * 100:+.0f}%" if abs(val) < 1.5 else f"{val:.2f}"
    if isinstance(val, int):
        return str(val)
    if val is None:
        return "未知"
    return str(val)


def _render_v11_card_html(card: Mapping[str, Any] | None) -> str:
    if not card:
        return ""
    out: list[str] = []
    out.append('<section class="v11card">')
    out.append(f"<h2>{_esc(card.get('title_cn'))}</h2>")
    out.append(f'<div class="row sub">{_esc(card.get("subtitle_cn"))}</div>')
    out.append(f'<div class="infobox"><b>总评：</b>{_esc(card.get("verdict_cn"))}</div>')
    out.append('<div class="grid2">')
    out.append(
        '<div class="box"><b>改善了哪些</b><ul class="tight">'
        + "".join(f"<li>{_esc(x)}</li>" for x in card.get("improvements_cn") or [])
        + "</ul></div>"
    )
    out.append(
        '<div class="box"><b>哪些保持不变</b><ul class="tight">'
        + "".join(f"<li>{_esc(x)}</li>" for x in card.get("unchanged_cn") or [])
        + "</ul></div>"
    )
    out.append(
        '<div class="warnbox"><b>副作用与边界（如实披露）</b><ul class="tight">'
        + "".join(f"<li>{_esc(x)}</li>" for x in card.get("side_effects_cn") or [])
        + "</ul></div>"
    )
    out.append("</div>")
    rows = card.get("key_symbols") or []
    if rows:
        out.append(
            '<table><thead><tr><th style="width:9%">标的</th><th style="width:12%">来源</th>'
            '<th style="width:11%">档位</th><th style="width:15%">A 纯日线</th>'
            '<th style="width:15%">B0 多周期 V1.0</th><th style="width:15%">B1 多周期 V1.1</th>'
            '<th style="width:11%">B1-B0 差</th><th style="width:12%">说明</th></tr></thead><tbody>'
        )
        for r in rows:
            out.append(
                f"<tr><td><b>{_esc(r.get('name'))}</b></td><td>{_esc(r.get('source_cn'))}</td>"
                f"<td>{_esc(r.get('profile_cn'))}</td><td>{_esc(r.get('a_cn'))}</td>"
                f"<td>{_esc(r.get('b0_cn'))}</td><td>{_esc(r.get('b1_cn'))}</td>"
                f"<td>{_esc(r.get('b1_vs_b0_cn'))}</td><td>{_esc(r.get('note_cn'))}</td></tr>"
            )
        out.append("</tbody></table>")
    out.append("</section>")
    return "\n".join(out)


def _abc_metrics_table(
    a: Mapping[str, Any],
    b0: Mapping[str, Any],
    b1: Mapping[str, Any],
) -> str:
    rows = [
        (
            "退出日期",
            _esc(a.get("exit_date")),
            _esc(b0.get("exit_date")),
            _esc(b1.get("exit_date")),
        ),
        (
            "退出原因",
            _esc(a.get("exit_reason_cn")),
            _esc(b0.get("exit_reason_cn")),
            _esc(b1.get("exit_reason_cn")),
        ),
        (
            "持有交易日数",
            _esc(a.get("holding_trading_days")),
            _esc(b0.get("holding_trading_days")),
            _esc(b1.get("holding_trading_days")),
        ),
        (
            "退出时区间收益",
            _fmt_pct_pt(a.get("exit_return_pct")),
            _fmt_pct_pt(b0.get("exit_return_pct")),
            _fmt_pct_pt(b1.get("exit_return_pct")),
        ),
        (
            "持有期最大回撤",
            _fmt_pct_pt(a.get("max_drawdown_during_hold_pct")),
            _fmt_pct_pt(b0.get("max_drawdown_during_hold_pct")),
            _fmt_pct_pt(b1.get("max_drawdown_during_hold_pct")),
        ),
        (
            "持有期最高收盘涨幅",
            _fmt_pct_pt(a.get("max_gain_during_hold_pct")),
            _fmt_pct_pt(b0.get("max_gain_during_hold_pct")),
            _fmt_pct_pt(b1.get("max_gain_during_hold_pct")),
        ),
        (
            "退出后 20 日最高涨幅",
            _fmt_pct_pt(a.get("post_exit_20d_max_gain_pct")),
            _fmt_pct_pt(b0.get("post_exit_20d_max_gain_pct")),
            _fmt_pct_pt(b1.get("post_exit_20d_max_gain_pct")),
        ),
        (
            "退出后 60 日最高涨幅",
            _fmt_pct_pt(a.get("post_exit_60d_max_gain_pct")),
            _fmt_pct_pt(b0.get("post_exit_60d_max_gain_pct")),
            _fmt_pct_pt(b1.get("post_exit_60d_max_gain_pct")),
        ),
        (
            "日线破 MA20 预警（持有期）",
            f"{_esc(a.get('daily_below_ma20_warning_episodes'))} 次 / {_esc(a.get('daily_below_ma20_warning_days'))} 日",
            f"{_esc(b0.get('daily_below_ma20_warning_episodes'))} 次 / {_esc(b0.get('daily_below_ma20_warning_days'))} 日",
            f"{_esc(b1.get('daily_below_ma20_warning_episodes'))} 次 / {_esc(b1.get('daily_below_ma20_warning_days'))} 日",
        ),
        (
            "V1.1 高位半仓日线止盈",
            "不适用（纯日线基线）",
            "不适用（V1.0 无此规则）",
            (
                f"已触发：{_esc(b1.get('half_trim_date'))} 收盘 {_esc(b1.get('half_trim_price'))}，半仓收益 {_fmt_pct_pt(b1.get('half_trim_return_pct'))}"
                if b1.get("half_trim_triggered")
                else "未触发"
            ),
        ),
        (
            "买入持有至窗口末",
            _fmt_pct_pt(a.get("buy_and_hold_return_pct")),
            _fmt_pct_pt(b0.get("buy_and_hold_return_pct")),
            _fmt_pct_pt(b1.get("buy_and_hold_return_pct")),
        ),
    ]
    html_rows = "".join(
        f"<tr><td>{k}</td><td>{va}</td><td>{vb}</td><td>{vc}</td></tr>" for k, va, vb, vc in rows
    )
    return (
        "<table><thead><tr><th>指标</th><th>A 纯日线尺子</th>"
        "<th>B0 多周期 V1.0</th><th>B1 多周期 V1.1</th></tr></thead>"
        f"<tbody>{html_rows}</tbody></table>"
    )


def _render_tab1(rules_ref: Mapping[str, Any]) -> str:
    out: list[str] = []
    out.append("<h2>① 四档动态主视角规则与参数欠账表</h2>")
    out.append(
        '<div class="infobox">本页所有阈值均为 <b>候选研究参数（未校准）</b>：只做只读对照视角，'
        "不构成投资建议，不构成自动交易指令，也不篡改 IDEA-009 原日线主裁判。</div>"
    )
    out.append('<h3>四档主视角</h3><div class="grid2">')
    profiles = rules_ref.get("profiles") or {}
    for key in PROFILE_ORDER:
        p = profiles.get(key) or {}
        if not p:
            continue
        out.append('<div class="box">')
        out.append(
            f'<div class="row"><b>{_esc(p.get("profile_cn") or PROFILE_CN.get(key))}</b> {_pill("候选未校准", "p-amber")}</div>'
        )
        out.append(
            f'<div class="row">主视角：{_esc(p.get("primary_timeframe_cn"))}（{_esc(p.get("primary_ma_cn"))}）</div>'
        )
        out.append(f'<div class="row">副视角：{_esc(p.get("secondary_timeframe_cn"))}</div>')
        out.append(f'<div class="row">退出规则：{_esc(p.get("exit_rule_cn"))}</div>')
        out.append(f'<div class="row sub">{_esc(p.get("summary_cn"))}</div>')
        out.append("</div>")
    out.append("</div>")

    hg = rules_ref.get("high_gain_split_exit") or {}
    cg = rules_ref.get("cycle_stage_gate") or {}
    if hg or cg:
        out.append(
            '<h3>V1.1 两项精准改进（外置可调、严格因果、零未来函数）</h3><div class="grid2">'
        )
        if hg:
            out.append('<div class="box">')
            out.append(
                f'<div class="row"><b>改进1｜高位暴涨后「半仓日线止盈 + 半仓周线守势」</b> '
                f"{_pill('开启' if hg.get('enabled') else '关闭', 'p-green' if hg.get('enabled') else 'p-gray')}</div>"
            )
            out.append(
                f'<div class="row">适用档位：仅趋势主升·周线主视角（{_esc("、".join(PROFILE_CN.get(str(x), str(x)) for x in (hg.get("applies_to_profiles") or [])))}）</div>'
            )
            out.append(
                f'<div class="row">触发条件：持有期截至当日的因果峰值浮盈 ≥ +{float(hg.get("min_peak_profit_pct", 0.25)) * 100:.0f}%'
                f"（或当日/前日相对日MA20乖离 ≥ +{float(hg.get('high_bias_ma20_threshold', 0.15)) * 100:.0f}%），"
                f"且首次出现日线连续 {int(hg.get('daily_confirm_days', 2))} 日收盘跌破日MA20、周线尚未确认破位</div>"
            )
            out.append(
                f'<div class="row">执行动作：先按当日收盘价止盈 {float(hg.get("half_trim_ratio", 0.50)) * 100:.0f}% 仓位，'
                "剩余半仓继续守周五周MA10生命线、硬止损底线或窗口结束；加权总收益与净值曲线最大回撤按真实半仓持仓 + 半仓现金计算</div>"
            )
            out.append(f'<div class="row sub">{_esc(hg.get("description_cn"))}</div>')
            out.append(f'<div class="row sub">{_esc(hg.get("causality_note_cn"))}</div>')
            out.append("</div>")
        if cg:
            out.append('<div class="box">')
            out.append(
                f'<div class="row"><b>改进2｜强周期股「周线非阶段4 + 非产业撤退窗」门禁</b> '
                f"{_pill('开启' if cg.get('enabled') else '关闭', 'p-green' if cg.get('enabled') else 'p-gray')}</div>"
            )
            out.append(
                '<div class="row">适用行业：强周期资源行业（化工、有色、煤炭、石油、钢铁、建材、航运等默认映射）</div>'
            )
            out.append(
                f'<div class="row">降级条件：周线处于阶段4下跌（开启={_esc("是" if cg.get("block_on_weekly_stage4") else "否")}），'
                f"或当前价跌破周MA20且周MA30斜率 ≤ 0；或 IDEA-006 包 D 产业供需已人工签认并触发撤退窗警示"
                f"（开启={_esc('是' if cg.get('block_on_supply_exit_warn') else '否')}）</div>"
            )
            out.append(
                '<div class="row">执行动作：禁止启用周期资源·周月线+产业供需，自动降级回短线博弈·日线主视角按日线纪律快进快出控回撤；周线非阶段4时继续沿用周期周月线主视角</div>'
            )
            out.append(f'<div class="row sub">{_esc(cg.get("description_cn"))}</div>')
            out.append(f'<div class="row sub">{_esc(cg.get("causality_note_cn"))}</div>')
            out.append("</div>")
        out.append("</div>")

    out.append('<h3>防自我欺骗护栏与固定底线</h3><div class="redbox">')
    out.append(
        f"<div><b>固定护栏（任何档位都不可绕过）：</b>{_esc(rules_ref.get('fixed_guardrail_note_cn') or FIXED_GUARDRAIL_NOTE_CN)}</div>"
    )
    g = rules_ref.get("guardrails") or {}
    out.append("<ul>")
    out.append(
        f"<li>升格安全垫：从短线日线升格为周线趋势持仓，至少需浮盈 ≥ {_esc(_pct_text(g.get('upgrade_min_profit_cushion_pct')))}；严禁浮亏中临时拉长周期。</li>"
    )
    out.append(
        f"<li>硬止损底线：{_esc(_pct_text(g.get('max_hard_stop_loss_pct')))} 永不被周/月线取消；未设止损且浮亏超过底线照样发出硬止损红警。</li>"
    )
    out.append(
        f"<li>板块相对强弱门槛：{_esc(_fmt_num_html(g.get('sector_rs_min_for_weekly'), 0))} 分（0-100 分制，来自 IDEA-008 M2C）。</li>"
    )
    out.append(
        f"<li>日线破位确认：连续 {_esc(g.get('daily_breakdown_confirm_days', 2))} 日收盘跌破 MA20 才确认（过滤单日毛刺）。</li>"
    )
    out.append(f"<li>防套牢红警原文：{_esc(g.get('anti_self_deception_message_cn'))}</li>")
    out.append(f"<li>硬止损红警原文：{_esc(g.get('hard_stop_message_cn'))}</li>")
    out.append(f"<li>滚动多轮再入场规则（辅助检验，未校准）：{_esc(g.get('reentry_rule_cn'))}</li>")
    out.append("</ul></div>")

    out.append('<h3>行业默认映射（支持个股级覆写）</h3><div class="box">')
    ind = rules_ref.get("industry_defaults") or {}
    out.append(
        '<div class="row"><b>红利/防守默认行业：</b>'
        + "、".join(_esc(x) for x in (ind.get("dividend_industries") or []))
        + "</div>"
    )
    out.append(
        '<div class="row"><b>强周期资源默认行业：</b>'
        + "、".join(_esc(x) for x in (ind.get("cycle_industries") or []))
        + "</div>"
    )
    out.append(f'<div class="row sub">{_esc(ind.get("override_note_cn"))}</div></div>')

    out.append("<h3>参数欠账单（后期必须样本外调优）</h3>")
    out.append(
        '<table><thead><tr><th style="width:19%">参数（中文名）</th><th style="width:15%">当前候选值</th><th style="width:11%">状态</th><th style="width:27%">欠账原因</th><th style="width:28%">后续校准计划</th></tr></thead><tbody>'
    )
    for e in rules_ref.get("parameter_debt_ledger") or []:
        out.append(
            "<tr>"
            f"<td>{_esc(e.get('param_cn'))}</td>"
            f"<td>{_esc(_param_value_cn(e))}</td>"
            f"<td>{_pill('候选未校准', 'p-amber')}</td>"
            f"<td>{_esc(e.get('debt_reason_cn'))}</td>"
            f"<td>{_esc(e.get('planned_calibration_cn'))}</td>"
            "</tr>"
        )
    out.append("</tbody></table>")
    return "\n".join(out)


def _run_metrics_table(
    a: Mapping[str, Any], b: Mapping[str, Any], a_label: str, b_label: str
) -> str:
    rows = [
        ("退出日期", _esc(a.get("exit_date")), _esc(b.get("exit_date"))),
        ("退出原因", _esc(a.get("exit_reason_cn")), _esc(b.get("exit_reason_cn"))),
        ("持有交易日数", _esc(a.get("holding_trading_days")), _esc(b.get("holding_trading_days"))),
        (
            "退出时区间收益",
            _fmt_pct_pt(a.get("exit_return_pct")),
            _fmt_pct_pt(b.get("exit_return_pct")),
        ),
        (
            "持有期最大回撤",
            _fmt_pct_pt(a.get("max_drawdown_during_hold_pct")),
            _fmt_pct_pt(b.get("max_drawdown_during_hold_pct")),
        ),
        (
            "持有期最高收盘涨幅",
            _fmt_pct_pt(a.get("max_gain_during_hold_pct")),
            _fmt_pct_pt(b.get("max_gain_during_hold_pct")),
        ),
        (
            "退出后 20 日最高涨幅",
            _fmt_pct_pt(a.get("post_exit_20d_max_gain_pct")),
            _fmt_pct_pt(b.get("post_exit_20d_max_gain_pct")),
        ),
        (
            "退出后 60 日最高涨幅",
            _fmt_pct_pt(a.get("post_exit_60d_max_gain_pct")),
            _fmt_pct_pt(b.get("post_exit_60d_max_gain_pct")),
        ),
        (
            "日线破 MA20 预警次数（持有期）",
            _esc(a.get("daily_below_ma20_warning_episodes"))
            + " 次 / "
            + _esc(a.get("daily_below_ma20_warning_days"))
            + " 日",
            _esc(b.get("daily_below_ma20_warning_episodes"))
            + " 次 / "
            + _esc(b.get("daily_below_ma20_warning_days"))
            + " 日",
        ),
        (
            "买入持有至窗口末",
            _fmt_pct_pt(a.get("buy_and_hold_return_pct")),
            _fmt_pct_pt(b.get("buy_and_hold_return_pct")),
        ),
    ]
    html_rows = "".join(f"<tr><td>{k}</td><td>{va}</td><td>{vb}</td></tr>" for k, va, vb in rows)
    return (
        "<table><thead><tr><th>指标</th>"
        f"<th>{_esc(a_label)}</th><th>{_esc(b_label)}</th></tr></thead>"
        f"<tbody>{html_rows}</tbody></table>"
    )


def _render_tab2(s1: Mapping[str, Any]) -> str:
    out: list[str] = []
    out.append("<h2>② 12 个经典案例：纯日线尺子 vs 动态多周期尺子</h2>")
    out.append('<div class="infobox"><ul class="tight">')
    for line in s1.get("methodology_cn") or []:
        out.append(f"<li>{_esc(line)}</li>")
    out.append("</ul></div>")

    summ = s1.get("summary") or {}
    counts = summ.get("routed_profile_counts") or {}
    out.append('<div class="grid">')
    for k in PROFILE_ORDER:
        if k in counts:
            out.append(
                f'<div class="stat"><div class="k">{_esc(PROFILE_CN.get(k))}</div><div class="v">{_esc(counts.get(k))} 例</div></div>'
            )
    out.append("</div>")

    out.append('<div class="card"><h3>核心检验结论（好坏如实披露）</h3><ul>')
    for line in summ.get("honest_findings_cn") or []:
        out.append(f"<li>{_esc(line)}</li>")
    out.append("</ul></div>")

    out.append("<h3>A / B0 / B1 三列同口径对照（12 个经典案例）</h3>")
    out.append(
        "<table><thead><tr><th>案例</th><th>名称</th><th>档位</th><th>A 纯日线 退出/收益/回撤</th><th>B0 多周期 V1.0 退出/收益/回撤</th><th>B1 多周期 V1.1 退出/收益/回撤</th><th>B1-B0 收益差</th><th>B1-B0 回撤差</th></tr></thead><tbody>"
    )
    for c in s1.get("cases") or []:
        a = c.get("baseline_daily") or {}
        b0 = c.get("adaptive_v10") or {}
        b = c.get("adaptive") or {}
        v = c.get("v11_vs_v10") or {}
        route = c.get("route") or {}
        out.append(
            f"<tr><td>{_esc(c.get('case_id'))}</td><td>{_esc(c.get('name'))}</td><td>{_esc(route.get('effective_profile_cn'))}</td>"
            f"<td>{_esc(a.get('exit_date'))} / {_fmt_pct_pt(a.get('exit_return_pct'))} / {_fmt_pct_pt(a.get('max_drawdown_during_hold_pct'))}</td>"
            f"<td>{_esc(b0.get('exit_date'))} / {_fmt_pct_pt(b0.get('exit_return_pct'))} / {_fmt_pct_pt(b0.get('max_drawdown_during_hold_pct'))}</td>"
            f"<td>{_esc(b.get('exit_date'))} / {_fmt_pct_pt(b.get('exit_return_pct'))} / {_fmt_pct_pt(b.get('max_drawdown_during_hold_pct'))}</td>"
            f"<td>{_fmt_pct_pt(v.get('return_diff_pct'))}</td><td>{_fmt_pct_pt(v.get('max_drawdown_diff_pct'))}</td></tr>"
        )
    out.append("</tbody></table>")

    stitch = s1.get("history_stitch_check") or []
    if stitch:
        out.append(
            '<div class="infobox"><b>案例窗口前历史拼接一致性核对（只读 IDEA-001 价格库同口径后复权）：</b><table><thead><tr><th>案例</th><th>名称</th><th>重叠交易日</th><th>最大价差</th><th>状态</th></tr></thead><tbody>'
        )
        for row in stitch:
            out.append(
                f"<tr><td>{_esc(row.get('case_id'))}</td><td>{_esc(row.get('name'))}</td>"
                f"<td>{_esc(row.get('overlap_days'))}</td><td>{_esc(_fmt_num_html(row.get('max_abs_diff_pct'), 4))}%</td>"
                f"<td>{_esc(row.get('status_cn'))}</td></tr>"
            )
        out.append("</tbody></table></div>")

    for c in s1.get("cases") or []:
        route = c.get("route") or {}
        a = c.get("baseline_daily") or {}
        b0 = c.get("adaptive_v10") or {}
        b = c.get("adaptive") or {}
        cmp_ = c.get("comparison") or {}
        v = c.get("v11_vs_v10") or {}
        wctx = c.get("weekly_context_at_entry") or {}
        cls = (
            "p-blue"
            if route.get("effective_profile") == "TACTICAL_DAILY"
            else ("p-green" if route.get("effective_profile") == "TREND_WEEKLY" else "p-amber")
        )
        out.append('<div class="card">')
        out.append(
            f"<h3>{_esc(c.get('case_id'))} {_esc(c.get('name'))}（{_esc(c.get('code'))}，{_esc(c.get('industry'))}，{_esc(c.get('role_cn'))}） "
            f"{_pill(route.get('effective_profile_cn'), cls)}</h3>"
        )
        out.append(
            f'<div class="row sub">节奏：{_esc(c.get("driver_type_cn"))}；{_esc(c.get("tempo_rhythm_cn"))}；{_esc(c.get("regime_cn"))}</div>'
        )
        out.append(
            f'<div class="row">观察窗口起点 {_esc(c.get("base_date"))} ｜ 入场日 <b>{_esc(c.get("entry_date"))}</b>'
            f"（{_esc(c.get('entry_selection_basis_cn'))}），入场收盘 {_esc(c.get('entry_close'))}</div>"
        )
        out.append(
            f'<div class="row">路由输入（历史代理口径）：基本面 {_esc(c.get("fundamental_grade_input_cn"))}（{_esc(c.get("fundamental_input_note_cn"))}）'
            f"；大盘 {_esc(c.get('macro_input_cn'))}；板块相对强弱：{_esc(c.get('sector_rs_input_cn'))}</div>"
        )
        out.append(f'<div class="row">周线上下文（入场日）：{_esc(wctx.get("summary_cn"))}</div>')
        out.append(
            f'<div class="row">路由：自然推荐【{_esc(route.get("natural_recommended_profile_cn"))}】→ 生效【{_esc(route.get("effective_profile_cn"))}】；护栏触发：{_esc(guardrail_triggers_cn(route.get("guardrail_triggers")))}</div>'
        )
        out.append('<details><summary>展开路由推理链</summary><ul class="tight">')
        for r in route.get("routing_reasons_cn") or []:
            out.append(f"<li>{_esc(r)}</li>")
        out.append("</ul></details>")
        out.append(_abc_metrics_table(a, b0, b))
        out.append(
            f'<div class="infobox"><b>B1 相对纯日线对比结论：</b>{_esc(cmp_.get("verdict_cn"))}</div>'
        )
        out.append(f'<div class="infobox"><b>B0 → B1 对照：</b>{_esc(v.get("verdict_cn"))}</div>')
        out.append(
            f'<div class="row">B1 相对纯日线收益差 {_fmt_pct_pt(cmp_.get("exit_return_diff_pct"))} ｜ 回撤差 {_fmt_pct_pt(cmp_.get("max_drawdown_diff_pct"))} '
            f"｜ 持有天数差 {_esc(cmp_.get('holding_days_diff'))} 日 ｜ 纯日线退出后 20/60 日最高涨幅 "
            f"{_fmt_pct_pt(a.get('post_exit_20d_max_gain_pct'))} / {_fmt_pct_pt(a.get('post_exit_60d_max_gain_pct'))}</div>"
        )
        cf = c.get("counterfactual_wrong_weekly")
        if cf:
            out.append(
                f'<div class="warnbox"><b>反事实警示（若错误切到周线主视角）：</b>'
                f"{_esc(cf.get('exit_date'))} 退出（{_esc(cf.get('exit_reason_cn'))}），持有 {_esc(cf.get('holding_trading_days'))} 日，"
                f"退出收益 {_fmt_pct_pt(cf.get('exit_return_pct'))}，持有期最大回撤 {_fmt_pct_pt(cf.get('max_drawdown_during_hold_pct'))}。"
                f"{_esc(c.get('counterfactual_note_cn'))}</div>"
            )
        out.append("</div>")
    return "\n".join(out)


def _render_tab3(s2: Mapping[str, Any]) -> str:
    out: list[str] = []
    out.append("<h2>③ 化工周期 &amp; 红利长牛 3.5 年周月线回放</h2>")
    out.append('<div class="infobox"><ul class="tight">')
    for line in s2.get("methodology_cn") or []:
        out.append(f"<li>{_esc(line)}</li>")
    out.append("</ul></div>")
    win = s2.get("window") or {}
    out.append(
        f'<div class="row sub">回放窗口：{_esc(win.get("start"))} 至 {_esc(win.get("end"))}（{_esc(win.get("trading_days"))} 个交易日）</div>'
    )
    out.append('<div class="card"><h3>完整周期结论（好坏如实披露）</h3><ul>')
    for line in (s2.get("summary") or {}).get("honest_findings_cn") or []:
        out.append(f"<li>{_esc(line)}</li>")
    out.append("</ul></div>")

    out.append("<h3>单次入场回放（窗口首日入场，spec 主模拟器；A / B0 / B1）</h3>")
    out.append(
        "<table><thead><tr><th>标的</th><th>名称</th><th>档位</th><th>A 纯日线 退出 / 收益 / 回撤</th><th>B0 多周期 V1.0 退出 / 收益 / 回撤</th><th>B1 多周期 V1.1 退出 / 收益 / 回撤</th><th>纯日线退出后 20/60 日最高</th></tr></thead><tbody>"
    )
    for sym in s2.get("symbols") or []:
        fw = sym.get("first_wave") or {}
        a = fw.get("baseline_daily") or {}
        b0 = fw.get("adaptive_v10") or {}
        b = fw.get("adaptive") or {}
        route = sym.get("route") or {}
        out.append(
            f"<tr><td>{_esc(sym.get('symbol'))}</td><td>{_esc(sym.get('name'))}</td><td>{_esc(route.get('effective_profile_cn'))}</td>"
            f"<td>{_esc(a.get('exit_date'))} / {_fmt_pct_pt(a.get('exit_return_pct'))} / {_fmt_pct_pt(a.get('max_drawdown_during_hold_pct'))}</td>"
            f"<td>{_esc(b0.get('exit_date'))} / {_fmt_pct_pt(b0.get('exit_return_pct'))} / {_fmt_pct_pt(b0.get('max_drawdown_during_hold_pct'))}</td>"
            f"<td>{_esc(b.get('exit_date'))} / {_fmt_pct_pt(b.get('exit_return_pct'))} / {_fmt_pct_pt(b.get('max_drawdown_during_hold_pct'))}</td>"
            f"<td>{_fmt_pct_pt(a.get('post_exit_20d_max_gain_pct'))} / {_fmt_pct_pt(a.get('post_exit_60d_max_gain_pct'))}</td></tr>"
        )
    out.append("</tbody></table>")

    out.append("<h3>滚动多轮完整周期回放（辅助检验；再入场规则未校准；A / B0 / B1）</h3>")
    for sym in s2.get("symbols") or []:
        route = sym.get("route") or {}
        mw = sym.get("multi_wave") or {}
        a = mw.get("baseline_daily") or {}
        b0 = mw.get("adaptive_v10") or {}
        b = mw.get("adaptive") or {}
        cmp_ = mw.get("comparison") or {}
        v = mw.get("v11_vs_v10") or {}
        fw = sym.get("first_wave") or {}
        out.append('<div class="card">')
        out.append(
            f"<h3>{_esc(sym.get('name'))}（{_esc(sym.get('symbol'))}，{_esc(sym.get('group_cn'))}） "
            f"{_pill(route.get('effective_profile_cn'), 'p-green' if route.get('effective_profile') != 'TACTICAL_DAILY' else 'p-blue')}</h3>"
        )
        out.append(
            f'<div class="row">行业：{_esc(sym.get("industry"))}；窗口首日周线上下文：{_esc((sym.get("weekly_stage_at_start") or {}).get("summary_cn"))}</div>'
        )
        out.append(
            f'<div class="row sub">买入持有（窗口首日至末日）：{_fmt_pct_pt(a.get("buy_and_hold_return_pct"))}</div>'
        )
        out.append(
            "<table><thead><tr><th>指标</th><th>A 纯日线尺子</th><th>B0 多周期 V1.0（"
            + _esc(route.get("effective_profile_cn"))
            + "）</th><th>B1 多周期 V1.1（"
            + _esc(route.get("effective_profile_cn"))
            + " + 门禁）</th></tr></thead><tbody>"
        )
        rows = [
            (
                "交易笔数",
                _esc(a.get("trade_count")),
                _esc(b0.get("trade_count")),
                _esc(b.get("trade_count")),
            ),
            (
                "复利累计收益",
                _fmt_pct_pt(a.get("compound_return_pct")),
                _fmt_pct_pt(b0.get("compound_return_pct")),
                _fmt_pct_pt(b.get("compound_return_pct")),
            ),
            (
                "累计持仓交易日",
                _esc(a.get("total_holding_trading_days")),
                _esc(b0.get("total_holding_trading_days")),
                _esc(b.get("total_holding_trading_days")),
            ),
            (
                "胜率",
                _fmt_num_html(a.get("win_rate_pct"), 1) + "%",
                _fmt_num_html(b0.get("win_rate_pct"), 1) + "%",
                _fmt_num_html(b.get("win_rate_pct"), 1) + "%",
            ),
            (
                "平均单笔收益",
                _fmt_pct_pt(a.get("avg_trade_return_pct")),
                _fmt_pct_pt(b0.get("avg_trade_return_pct")),
                _fmt_pct_pt(b.get("avg_trade_return_pct")),
            ),
            (
                "最佳单笔",
                _fmt_pct_pt(a.get("best_trade_return_pct")),
                _fmt_pct_pt(b0.get("best_trade_return_pct")),
                _fmt_pct_pt(b.get("best_trade_return_pct")),
            ),
            (
                "最差单笔",
                _fmt_pct_pt(a.get("worst_trade_return_pct")),
                _fmt_pct_pt(b0.get("worst_trade_return_pct")),
                _fmt_pct_pt(b.get("worst_trade_return_pct")),
            ),
            (
                "最差单笔持有期最大回撤",
                _fmt_pct_pt(a.get("worst_single_trade_max_drawdown_pct")),
                _fmt_pct_pt(b0.get("worst_single_trade_max_drawdown_pct")),
                _fmt_pct_pt(b.get("worst_single_trade_max_drawdown_pct")),
            ),
            (
                "触发 -10% 硬止损次数",
                _esc(a.get("hard_stop_count")),
                _esc(b0.get("hard_stop_count")),
                _esc(b.get("hard_stop_count")),
            ),
            (
                "持有期忽略日线破 MA20 预警",
                f"{_esc(a.get('ignored_daily_warning_episodes'))} 次 / {_esc(a.get('ignored_daily_warning_days'))} 日",
                f"{_esc(b0.get('ignored_daily_warning_episodes'))} 次 / {_esc(b0.get('ignored_daily_warning_days'))} 日",
                f"{_esc(b.get('ignored_daily_warning_episodes'))} 次 / {_esc(b.get('ignored_daily_warning_days'))} 日",
            ),
            (
                "V1.1 强周期门禁降级轮数",
                "不适用",
                "不适用",
                f"{_esc(v.get('tactical_downgraded_round_count', 0))} 轮",
            ),
            (
                "V1.1 高位半仓日线止盈笔数",
                "不适用",
                "不适用",
                f"{_esc(v.get('half_trim_trade_count', 0))} 笔",
            ),
        ]
        for k, va, vb, vc in rows:
            out.append(f"<tr><td>{_esc(k)}</td><td>{va}</td><td>{vb}</td><td>{vc}</td></tr>")
        out.append("</tbody></table>")
        out.append(
            f'<div class="infobox"><b>B1 相对纯日线结论：</b>{_esc(cmp_.get("verdict_cn"))}<br><b>B0 → B1：</b>{_esc(v.get("verdict_cn"))}<br>{_esc(sym.get("honest_verdict_cn"))}</div>'
        )

        fw_a, fw_b0, fw_b1 = (
            fw.get("baseline_daily") or {},
            fw.get("adaptive_v10") or {},
            fw.get("adaptive") or {},
        )
        out.append("<details><summary>展开单次入场回放明细（窗口首日入场）</summary>")
        out.append(_abc_metrics_table(fw_a, fw_b0, fw_b1))
        out.append("</details>")

        trades = b.get("trades") or []
        if trades:
            out.append(
                "<details><summary>展开多周期 V1.1 滚动交易明细</summary><table><thead><tr><th>入场日</th><th>离场日</th><th>持有日</th><th>收益</th><th>持有期最大回撤</th><th>本轮主视角</th><th>门禁降级</th><th>高位半仓</th><th>离场原因</th></tr></thead><tbody>"
            )
            for t in trades:
                out.append(
                    f"<tr><td>{_esc(t.get('entry_date'))}</td><td>{_esc(t.get('exit_date'))}</td>"
                    f"<td>{_esc(t.get('holding_trading_days'))}</td><td>{_fmt_pct_pt(t.get('return_pct'))}</td>"
                    f"<td>{_fmt_pct_pt(t.get('max_drawdown_during_hold_pct'))}</td><td>{_esc(t.get('round_profile_cn'))}</td>"
                    f"<td>{'是' if t.get('cycle_stage_gate_triggered') else '否'}</td>"
                    f"<td>{('是（' + str(t.get('half_trim_date')) + '）') if t.get('half_trim_triggered') else '否'}</td>"
                    f"<td>{_esc(t.get('exit_reason_cn'))}</td></tr>"
                )
            out.append("</tbody></table></details>")
        out.append("</div>")
    return "\n".join(out)


def _render_tab4(s3: Mapping[str, Any]) -> str:
    out: list[str] = []
    out.append("<h2>④ 用户 6 只真实标的当前多周期体检（截至 2026-12-22）</h2>")
    out.append('<div class="infobox"><ul class="tight">')
    for line in s3.get("methodology_cn") or []:
        out.append(f"<li>{_esc(line)}</li>")
    out.append("</ul></div>")
    macro = s3.get("macro_context") or {}
    out.append(
        f'<div class="box"><b>大盘环境（IDEA-007 快慢时钟）：</b>{_esc(macro.get("summary_cn"))}</div>'
    )

    out.append(
        "<h3>当前体检 A / B0 / B1 同口径对照（A=纯日线口径；B0=多周期 V1.0；B1=多周期 V1.1）</h3>"
    )
    out.append(
        "<table><thead><tr><th>标的</th><th>名称</th><th>A 纯日线口径（日线信号）</th><th>B0 多周期 V1.0 路由/体检</th><th>B1 多周期 V1.1 路由/体检</th><th>差异</th></tr></thead><tbody>"
    )
    for sym in s3.get("symbols") or []:
        route = sym.get("route") or {}
        route_v10 = sym.get("route_v10") or {}
        pd = sym.get("pure_daily_stance") or {}
        pds = pd.get("daily_signal") or {}
        out.append(
            f"<tr><td>{_esc(sym.get('symbol'))}</td><td>{_esc(sym.get('name'))}</td>"
            f"<td>{_esc(pds.get('status_cn'))}；{_esc(pd.get('divergence_status_cn'))}</td>"
            f"<td>自然推荐【{_esc(route_v10.get('natural_recommended_profile_cn'))}】→ 生效【{_esc(route_v10.get('effective_profile_cn'))}】</td>"
            f"<td>自然推荐【{_esc(route.get('natural_recommended_profile_cn'))}】→ 生效【{_esc(route.get('effective_profile_cn'))}】</td>"
            f"<td>{'路由发生变化' if sym.get('v11_route_changed') else '无变化'}</td></tr>"
        )
    out.append("</tbody></table>")
    s3_note = (s3.get("signals_summary") or {}).get("v11_vs_v10_note_cn")
    if s3_note:
        out.append(f'<div class="infobox">{_esc(s3_note)}</div>')

    for sym in s3.get("symbols") or []:
        route = sym.get("route") or {}
        stance = sym.get("stance") or {}
        ds = stance.get("daily_signal") or {}
        ws = stance.get("weekly_signal") or {}
        ms = stance.get("monthly_signal") or {}
        out.append('<div class="card">')
        out.append(
            f"<h3>{_esc(sym.get('name'))}（{_esc(sym.get('symbol'))}，{_esc(sym.get('kind_cn'))}，{_esc(sym.get('industry'))}） "
            f"{_pill(sym.get('holding_status_cn'), 'p-amber' if sym.get('holding_status') == 'HOLDING' else 'p-blue')} "
            f"{_pill('生效主视角：' + str(route.get('effective_profile_cn')), 'p-green' if route.get('effective_profile') != 'TACTICAL_DAILY' else 'p-blue')}</h3>"
        )
        out.append(
            f'<div class="row">浮盈亏：<b>{_esc(sym.get("pnl_display_cn") or _fmt_pct_pt(sym.get("pnl_pct_raw")))}</b>（{_esc(sym.get("cost_note_cn"))}）'
            f" ｜ 基本面：{_esc(sym.get('fundamental_grade_cn'))}（{_esc(sym.get('fundamental_summary_cn'))}）"
            f" ｜ 板块相对强弱：{_fmt_num_html(sym.get('sector_rs_score'), 1)}（{_esc(sym.get('sector_rs_source_cn'))}）</div>"
        )
        out.append(f'<div class="row">产业供需：{_esc(sym.get("industry_supply_cn"))}</div>')
        out.append(
            f'<div class="row">路由：自然推荐【{_esc(route.get("natural_recommended_profile_cn"))}】→ 生效【{_esc(route.get("effective_profile_cn"))}】'
            f"；主视角周期：{_esc(route.get('primary_timeframe_cn'))}；护栏触发：{_esc(guardrail_triggers_cn(route.get('guardrail_triggers')))}</div>"
        )
        out.append('<details><summary>展开路由推理链</summary><ul class="tight">')
        for r in route.get("routing_reasons_cn") or []:
            out.append(f"<li>{_esc(r)}</li>")
        out.append("</ul></details>")
        out.append(
            '<table><thead><tr><th style="width:16%">级别</th><th>状态（只读对照）</th></tr></thead><tbody>'
        )
        out.append(
            f"<tr><td>日线</td><td>{_esc(ds.get('status_cn'))}（收盘 {_esc(ds.get('close'))} / MA20 {_esc(ds.get('ma_life'))} / MA60 {_esc(ds.get('ma_long'))}；连续跌破 {_esc(ds.get('below_ma20_consecutive_days'))} 日）</td></tr>"
        )
        out.append(f"<tr><td>周线</td><td>{_esc(ws.get('signal_cn'))}</td></tr>")
        out.append(f"<tr><td>月线</td><td>{_esc(ms.get('signal_cn'))}</td></tr>")
        out.append(
            f"<tr><td>日/周分歧</td><td>{'是' if stance.get('weekly_daily_divergence') else '否'}：{_esc(stance.get('divergence_status_cn'))}</td></tr>"
        )
        out.append(f"<tr><td>操作指引</td><td>{_esc(stance.get('action_guidance_cn'))}</td></tr>")
        out.append("</tbody></table>")
        if route.get("anti_self_deception_alert"):
            out.append(
                f'<div class="redbox"><b>防自我欺骗红警：</b>{_esc(route.get("anti_self_deception_alert_cn"))}</div>'
            )
        if sym.get("hard_stop_red_alert"):
            out.append(
                f'<div class="redbox"><b>硬止损红警：</b>{_esc(sym.get("hard_stop_red_alert_cn"))}</div>'
            )
        out.append(f'<div class="row sub">{_esc(stance.get("guardrail_note_cn"))}</div>')
        out.append("</div>")

    demos = s3.get("anti_self_deception_demos") or []
    if demos:
        out.append("<h3>防自我欺骗护栏演示（两只浮亏持仓）</h3>")
        for d in demos:
            out.append('<div class="card">')
            out.append(
                f"<h3>{_esc(d.get('name'))}（{_esc(d.get('symbol'))}，浮盈亏 {_esc(d.get('pnl_pct_cn'))}）</h3>"
            )
            nr = d.get("natural_route") or {}
            out.append(
                f'<div class="row">真实路由：自然推荐【{_esc(nr.get("natural_recommended_profile_cn"))}】→ 生效【{_esc(nr.get("effective_profile_cn"))}】</div>'
            )
            out.append('<ul class="tight">')
            for line in d.get("demo_lines_cn") or []:
                out.append(f"<li>{_esc(line)}</li>")
            out.append("</ul>")
            sd = d.get("stress_demo") or {}
            md = d.get("manual_override_demo") or {}
            if sd:
                out.append(
                    f'<div class="redbox"><b>压力演示（假设条件仅用于验证护栏，非当前推荐）：</b>'
                    f"自然推荐【{_esc(sd.get('natural_recommended_profile_cn'))}】→ 生效【{_esc(sd.get('effective_profile_cn'))}】；"
                    f"红警触发：{'是' if sd.get('anti_self_deception_alert') else '否'}；"
                    f"{_esc(sd.get('anti_self_deception_alert_cn'))}</div>"
                )
            if md:
                out.append(
                    f'<div class="redbox"><b>手动拉长周期请求演示：</b>请求【{_esc(md.get("manual_override_requested_profile_cn"))}】→ '
                    f"生效【{_esc(md.get('effective_profile_cn'))}】；拦截：{'是' if md.get('manual_override_blocked') else '否'}；"
                    f"{_esc(md.get('anti_self_deception_alert_cn'))}</div>"
                )
            if d.get("hard_stop_alert_cn"):
                out.append(
                    f'<div class="redbox"><b>硬止损红警：</b>{_esc(d.get("hard_stop_alert_cn"))}</div>'
                )
            out.append("</div>")

    pos_demo = s3.get("positive_control_demo")
    if pos_demo:
        out.append('<div class="card"><h3>正向对照教学示意（合成情景，非当前真实标的）</h3>')
        out.append(f'<div class="row">情景：{_esc(pos_demo.get("scenario_cn"))}</div>')
        r = pos_demo.get("route") or {}
        out.append(
            f'<div class="infobox">自然推荐【{_esc(r.get("natural_recommended_profile_cn"))}】→ 生效【{_esc(r.get("effective_profile_cn"))}】；'
            f"允许从日线升格：{'是' if r.get('upgraded_from_daily') else '否'}；红警：{'是' if r.get('anti_self_deception_alert') else '否'}。</div>"
        )
        out.append("</div>")
    return "\n".join(out)


def render_html(payload: Mapping[str, Any]) -> str:
    """Render the offline interactive dashboard (4 Chinese tabs, zero external links)."""
    rules_ref = payload.get("rules_ref") or {}
    s1 = payload.get("section1_classic_cases") or {}
    s2 = payload.get("section2_cycle_dividend_3y") or {}
    s3 = payload.get("section3_user_portfolio") or {}
    val = payload.get("validation") or {}

    tab1 = _render_tab1(rules_ref)
    tab2 = _render_tab2(s1)
    tab3 = _render_tab3(s2)
    tab4 = _render_tab4(s3)

    notes_html = "".join(f"<li>{_esc(n)}</li>" for n in (payload.get("notes") or []))

    css = (
        ":root{--bg:#f7f8fa;--card:#fff;--ink:#1f2937;--muted:#6b7280;--line:#e5e7eb;"
        "--green:#16a34a;--amber:#d97706;--red:#dc2626;--blue:#2563eb;--gray:#9ca3af}"
        "*{box-sizing:border-box}html,body{overflow-wrap:anywhere;word-break:break-word}"
        'body{margin:0;background:var(--bg);color:var(--ink);font-family:"Segoe UI","Microsoft YaHei",system-ui,-apple-system,sans-serif;font-size:14px;line-height:1.6}'
        "header{padding:18px 22px 6px}h1{font-size:20px;margin:0 0 6px}h2{font-size:17px;margin:4px 0 10px}h3{font-size:15px;margin:0 0 8px}"
        ".sub{color:var(--muted);font-size:12.5px}"
        ".banner{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}"
        ".chip{background:#eef2ff;color:#3730a3;border:1px solid #c7d2fe;border-radius:999px;padding:3px 10px;font-size:12px}"
        ".chip.warn{background:#fff7ed;color:#9a3412;border-color:#fed7aa}"
        "main{padding:8px 22px 36px}"
        ".card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:12px 0}"
        ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin:10px 0}"
        ".grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px;margin:10px 0}"
        ".stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:9px 12px}"
        ".stat .k{color:var(--muted);font-size:12px}.stat .v{font-size:16px;font-weight:600;margin-top:2px}"
        ".pill{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12px;font-weight:600}"
        ".p-green{background:#dcfce7;color:#166534}.p-amber{background:#fef3c7;color:#92400e}"
        ".p-red{background:#fee2e2;color:#991b1b}.p-gray{background:#f3f4f6;color:#4b5563}.p-blue{background:#dbeafe;color:#1e40af}"
        "table{width:100%;border-collapse:collapse;font-size:12.5px;table-layout:fixed}"
        "th,td{text-align:left;border-bottom:1px solid var(--line);padding:6px 8px;vertical-align:top;overflow-wrap:anywhere}"
        "th{color:var(--muted);font-weight:600;background:#fafafa}"
        ".box{border:1px solid var(--line);border-radius:12px;padding:12px 14px;background:#fff;margin-top:8px}"
        ".row{margin:4px 0;font-size:13px}"
        ".infobox{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:8px 12px;margin-top:8px;font-size:12.5px}"
        ".warnbox{background:#fff7ed;border:1px solid #fed7aa;color:#9a3412;border-radius:10px;padding:8px 12px;margin-top:8px;font-size:12.5px}"
        ".redbox{background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:10px;padding:8px 12px;margin-top:8px;font-size:12.5px}"
        ".infobox ul,.redbox ul{margin:4px 0 4px 18px;padding:0}.tight{margin:4px 0 4px 18px;padding:0}"
        ".v11card{background:#f0f9ff;border:2px solid #7dd3fc;border-radius:14px;padding:14px 16px;margin:12px 0}"
        ".tabs{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0 4px}"
        ".tabbtn{cursor:pointer;border:1px solid #cbd5e1;background:#fff;color:#334155;border-radius:10px;padding:8px 12px;font-size:13px;font-weight:600}"
        ".tabbtn.active{background:#1d4ed8;border-color:#1d4ed8;color:#fff}"
        ".tabpane{display:none}.tabpane.active{display:block}"
        "details{margin-top:8px}summary{cursor:pointer;color:#1d4ed8;font-weight:600;font-size:12.5px}"
        "footer{padding:0 22px 28px;color:var(--muted);font-size:12px}"
    )
    js = (
        "(function(){\n"
        "  var btns = document.querySelectorAll('.tabbtn');\n"
        "  var panes = document.querySelectorAll('.tabpane');\n"
        "  function show(id){\n"
        "    for(var i=0;i<btns.length;i++){\n"
        "      var on = btns[i].getAttribute('data-tab') === id;\n"
        "      btns[i].className = 'tabbtn' + (on ? ' active' : '');\n"
        "    }\n"
        "    for(var j=0;j<panes.length;j++){\n"
        "      panes[j].className = 'tabpane' + (panes[j].id === id ? ' active' : '');\n"
        "    }\n"
        "  }\n"
        "  for(var k=0;k<btns.length;k++){\n"
        "    (function(b){ b.addEventListener('click', function(){ show(b.getAttribute('data-tab')); }); })(btns[k]);\n"
        "  }\n"
        "  show('tab1');\n"
        "})();"
    )
    chips = (
        '<span class="chip">状态：提案态（非生效）</span>'
        '<span class="chip">授权：否</span>'
        '<span class="chip">投资价值：未知</span>'
        '<span class="chip warn">参数状态：候选未校准</span>'
        '<span class="chip warn">实盘执行：禁止</span>'
        '<span class="chip">券商连接：否</span>'
        f'<span class="chip">网络请求：{_esc(payload.get("network_requests", 0))}</span>'
    )
    parts: list[str] = []
    parts.append('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">')
    parts.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    parts.append("<title>IDEA-009 多周期动态主视角历史对比回放（2026-12-25）</title>")
    parts.append(f"<style>{css}</style></head><body>")
    parts.append("<header>")
    parts.append(
        "<h1>IDEA-009 多周期动态主视角（Adaptive Multi-Timeframe Horizon）V1.1 改进与 A / B0 / B1 同口径历史对比回放</h1>"
    )
    parts.append(
        f'<div class="sub">回放日期 {_esc(payload.get("as_of_date"))} · 纯离线只读回放 · 0 外链 · 全中文映射 · 全部在后复权（HFQ）序列上计算 · 版本 {_esc(payload.get("version") or "V1.1")}</div>'
    )
    parts.append(f'<div class="banner">{chips}</div>')
    parts.append(
        f'<div class="redbox"><b>固定护栏：</b>{_esc(payload.get("fixed_guardrail_note_cn") or FIXED_GUARDRAIL_NOTE_CN)}</div>'
    )
    parts.append(_render_v11_card_html(payload.get("v11_comparison_card")))
    parts.append(
        '<div class="tabs">'
        '<button class="tabbtn" data-tab="tab1" type="button">① 四档规则与参数欠账表</button>'
        '<button class="tabbtn" data-tab="tab2" type="button">② 12 经典案例抗洗盘/防深套对比</button>'
        '<button class="tabbtn" data-tab="tab3" type="button">③ 化工周期 &amp; 红利长牛 3.5 年周月线回放</button>'
        '<button class="tabbtn" data-tab="tab4" type="button">④ 用户 6 只真实标的当前多周期体检</button>'
        "</div>"
    )
    parts.append("</header><main>")
    parts.append(f'<section id="tab1" class="tabpane active">{tab1}</section>')
    parts.append(f'<section id="tab2" class="tabpane">{tab2}</section>')
    parts.append(f'<section id="tab3" class="tabpane">{tab3}</section>')
    parts.append(f'<section id="tab4" class="tabpane">{tab4}</section>')
    parts.append("</main><footer>")
    parts.append(f'<div><b>说明：</b><ul class="tight">{notes_html}</ul></div>')
    parts.append(
        f"<div>离线自检：无源主体禁词计数 {_esc(val.get('forbidden_words_total', 0))}（共核对 {_esc(val.get('forbidden_word_terms_checked', len(FORBIDDEN_WORDS)))} 项禁词）；"
        f"HTML 外链数 {_esc(val.get('html_external_links', 0))}；内嵌脚本语法检查 {_esc({'PASS': '通过', 'FAIL': '失败', 'UNAVAILABLE': '不可用'}.get(str(val.get('html_node_check')), val.get('html_node_check')))}。</div>"
    )
    parts.append(f"<div>生成时间：{_esc(payload.get('generated_at_local', '未知'))}</div>")
    parts.append("</footer>")
    parts.append(f"<script>{js}</script>")
    parts.append("</body></html>")
    return "\n".join(parts)
