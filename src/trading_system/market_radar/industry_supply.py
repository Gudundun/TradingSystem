"""IDEA-006 Milestone 3 / Package D: industry supply-demand, lead-pricing countdown,
PIT financial hard-proxy verification, pluggable anchor events and dual-axis resonance.

100% offline.  Read-only over:
* IDEA-001 ``financial_store.sqlite`` (``standard_facts``, strict ``notice_date < as_of_date``)
* IDEA-001 ``stock_selector_v4_2026_12_15.json`` (proxy code / sector / template mapping)
* IDEA-002 ``event_set_full.json`` (``idea.event-set@0.1``)
* IDEA-006 ``outputs/sector_radar_2024_2026.json`` (latest 4-sector price state)

Hard red line: the industry supply axis is NEVER inferred from price moves.  The
price axis and supply axis are evaluated independently and reported side by side.
"""

from __future__ import annotations

import copy
import json
import math
import sqlite3
import statistics
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SHANGHAI_TZ = timezone(timedelta(hours=8))
_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
GOVERNANCE = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
}
SUPPLY_STAGES = ("SHORTAGE", "APPROACHING_BALANCE", "OVERSUPPLY", "UNKNOWN")
LEAD_POLICY_MODES = (
    "MONTHS_BEFORE_BALANCE",
    "BY_INDICATOR_ONLY",
    "UNKNOWN_PENDING_RESEARCH",
)
COUNTDOWN_STATUSES = (
    "HOLD_WINDOW",
    "PRE_PRICING_EXIT_WINDOW",
    "SUPPLY_BALANCE_RED_ALERT",
    "NOT_APPLICABLE_BY_INDICATOR_ONLY",
    "STALE_NEEDS_REVIEW",
    "UNKNOWN",
)
RESONANCE_STATES = (
    "LOGIC_INTACT_PULLBACK",
    "DUAL_AXIS_TOP_CONFIRM",
    "PRICE_AHEAD_OF_LOGIC_CAUTION",
    "SUPPLY_CONFLICT_REVIEW",
    "BALANCED_NEUTRAL_WATCH",
)

ACTION_LABELS_CN = {
    "SHARE_BUYBACK": "股份回购",
    "SHARE_CHANGE_REDUCTION": "股份变动/减持质押",
    "EARNINGS_REPORT": "业绩报告",
    "EARNINGS_FORECAST": "业绩预告",
    "CAPEX_INVESTMENT": "资本开支/投资",
    "MAJOR_CONTRACT_ORDER": "重大合同/订单",
    "MA_RESTRUCTURING": "并购重组",
    "DIVIDEND_DISTRIBUTION": "分红派息",
    "REGULATORY_INQUIRY_PENALTY": "监管问询/处罚",
    "LITIGATION_ARBITRATION": "诉讼仲裁",
    "GOVERNANCE_ROUTINE": "常规治理",
    "OTHER_UNCLASSIFIED": "其他未分类",
}
SUPPLY_STAGE_LABELS_CN = {
    "SHORTAGE": "供不应求",
    "APPROACHING_BALANCE": "接近供需平衡",
    "OVERSUPPLY": "供大于求",
    "UNKNOWN": "未知/不适用",
}
COUNTDOWN_STATUS_LABELS_CN = {
    "HOLD_WINDOW": "持有观察窗",
    "PRE_PRICING_EXIT_WINDOW": "提前定价撤退窗",
    "SUPPLY_BALANCE_RED_ALERT": "供需平衡红色预警",
    "NOT_APPLICABLE_BY_INDICATOR_ONLY": "不适用月数倒计时（按行业指标）",
    "STALE_NEEDS_REVIEW": "卡片过期需复核",
    "UNKNOWN": "未知",
}
RESONANCE_LABELS_CN = {
    "LOGIC_INTACT_PULLBACK": "逻辑未破·健康回踩",
    "DUAL_AXIS_TOP_CONFIRM": "双周期顶部确认",
    "PRICE_AHEAD_OF_LOGIC_CAUTION": "价格抢跑·产业未跟上",
    "SUPPLY_CONFLICT_REVIEW": "供需冲突·需复核",
    "BALANCED_NEUTRAL_WATCH": "中性观察",
}
CONFLICT_LABELS_CN = {
    "NO_CONFLICT": "无冲突",
    "EVIDENCE_CONFLICT_WARN": "证据冲突警告",
    "INSUFFICIENT_DATA": "数据不足",
}
DIRECTION_LABELS_CN = {
    "BULLISH": "偏多",
    "BEARISH": "偏空",
    "NEUTRAL": "中性",
    "UNKNOWN": "未知（未人工复核）",
}
ADAPTER_MODE_LABELS_CN = {
    "HYBRID_IDEA002_AND_MANUAL": "混合双通道（34 股真实巨潮公告 + 海外/产业链手工锚）",
    "MANUAL_LEDGER_PENDING_IDEA002": "手工台账（待 IDEA-002 接入）",
    "IDEA002_EVENT_SET": "IDEA-002 事件集",
}


ANCHOR_EVENT_FIELDS = (
    "event_id",
    "source_schema",
    "occurred_at",
    "first_public_at",
    "time_precision",
    "pit_status",
    "scope",
    "persistence",
    "path_clarity",
    "novelty",
    "change_type",
    "anchor_entity",
    "target_industries",
    "transmission_direction",
    "source_family",
    "summary",
    "conclude_alone_allowed",
)

NONFIN_LEVEL_ACCOUNTS = {"gross_margin": "gross_margin"}
NONFIN_YOY_ACCOUNTS = {
    "contract_liabilities_yoy": "contract_liabilities",
    "capex_yoy": "capex",
    "inventory_yoy": "inventory",
}
BANK_LEVEL_ACCOUNTS = {
    "net_interest_margin": "net_interest_margin",
    "npl_ratio": "npl_ratio",
    "provision_coverage": "provision_coverage_ratio",
}


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def load_json(path: str | Path) -> dict[str, Any]:
    raw: object = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return {str(key): value for key, value in raw.items()}


def load_industry_supply_ledger() -> dict[str, Any]:
    """Load the bundled industry supply/demand seed ledger."""
    return load_json(_CONFIG_DIR / "industry_supply_ledger.json")


def load_industry_anchor_events() -> dict[str, Any]:
    """Load the bundled manual anchor-event ledger (channel B seed)."""
    return load_json(_CONFIG_DIR / "industry_anchor_events.json")


def file_sha256(path: str | Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SHANGHAI_TZ)
    return dt


def _median(values: Sequence[float]) -> float | None:
    vals = [v for v in values if v is not None and math.isfinite(v)]
    if not vals:
        return None
    return statistics.median(vals)


def _prev_year(period: str) -> str:
    y, m, d = period.split("-")
    return f"{int(y) - 1}-{m}-{d}"


# ---------------------------------------------------------------------------
# PIT helpers for anchor events (aligned with IDEA-002 rules)
# ---------------------------------------------------------------------------


def pit_status_for(
    first_public_at: str,
    time_precision: str,
    as_of_date: str,
    cutoff_mode: str = "END_OF_DAY",
) -> tuple[str, str]:
    """Return ``(pit_status, pit_reason)`` for an anchor event.

    Rules (mirrors IDEA-002):
    * ``DATE`` precision is an interval; same-day cutoff is ``PIT_BLOCKED`` and
      never mapped to 00:00.
    * ``TIMESTAMP``: ``END_OF_DAY`` / ``IDEA002_DEFAULT`` uses 23:59:59.999999
      on ``as_of_date``; ``DATE_STRICT`` uses 00:00:00 on ``as_of_date``.
    * Future public time is always ``PIT_BLOCKED``.
    """
    as_of = _parse_date(as_of_date)
    if as_of is None:
        return "PIT_UNKNOWN", "INVALID_AS_OF_DATE"
    if time_precision == "DATE":
        d = _parse_date(first_public_at)
        if d is None:
            return "PIT_UNKNOWN", "UNPARSEABLE_DATE"
        if d > as_of:
            return "PIT_BLOCKED", "FUTURE_FIRST_PUBLIC"
        if d == as_of:
            return "PIT_BLOCKED", "SAME_DAY_DATE_AMBIGUOUS"
        return "PIT_OK", "DATE_STRICTLY_BEFORE_CUTOFF_DATE"
    if time_precision == "TIMESTAMP":
        dt = _parse_dt(first_public_at)
        if dt is None:
            return "PIT_UNKNOWN", "UNPARSEABLE_TIMESTAMP"
        if cutoff_mode == "DATE_STRICT":
            cutoff = datetime(as_of.year, as_of.month, as_of.day, 0, 0, 0, tzinfo=SHANGHAI_TZ)
        else:
            cutoff = datetime(
                as_of.year, as_of.month, as_of.day, 23, 59, 59, 999999, tzinfo=SHANGHAI_TZ
            )
        if dt <= cutoff:
            return "PIT_OK", "FIRST_PUBLIC_AT_OR_BEFORE_CUTOFF"
        return "PIT_BLOCKED", "FUTURE_FIRST_PUBLIC"
    return "PIT_UNKNOWN", "UNKNOWN_PRECISION"


# ---------------------------------------------------------------------------
# 1. Elastic lead-pricing countdown
# ---------------------------------------------------------------------------


def _months_to(balance_quarter: str | None, as_of: date) -> float | None:
    target = _parse_date(balance_quarter)
    if target is None:
        return None
    days = (target - as_of).days
    return round(days / 30.4375, 2)


def compute_countdown(
    card: Mapping[str, Any],
    as_of_date: str,
    default_lead_policy: Mapping[str, Any],
    default_ttl_days: int = 90,
) -> dict[str, Any]:
    """Compute the elastic lead-pricing countdown for one industry card.

    ``lead_policy`` is industry-overridable; the global default is only an
    ``EMPIRICAL_HEURISTIC_OVERRIDABLE`` fallback.  Stale cards are downgraded to
    ``STALE_NEEDS_REVIEW`` before any mode logic.
    """
    as_of = _parse_date(as_of_date)
    if as_of is None:
        return {
            "status": "UNKNOWN",
            "reason": "INVALID_AS_OF_DATE",
            "months_to_balance": None,
            "mode": None,
        }
    reviewed_at = card.get("reviewed_at")
    reviewed = _parse_date(reviewed_at)
    ttl = int(card.get("review_ttl_days") or default_ttl_days)
    stale = False
    stale_reason = None
    review_expires_at = None
    days_overdue = None
    if reviewed is None:
        stale = True
        stale_reason = "REVIEWED_AT_MISSING"
    else:
        expires = reviewed + timedelta(days=ttl)
        review_expires_at = expires.isoformat()
        if as_of > expires:
            stale = True
            stale_reason = "REVIEW_TTL_EXPIRED"
            days_overdue = (as_of - expires).days

    policy = card.get("lead_policy") or default_lead_policy
    policy_source = "INDUSTRY_OVERRIDE" if card.get("lead_policy") else "GLOBAL_DEFAULT"
    mode = policy.get("mode", default_lead_policy.get("mode", "MONTHS_BEFORE_BALANCE"))
    base = {
        "mode": mode,
        "policy_source": policy_source,
        "lead_policy_used": dict(policy),
        "reviewed_at": reviewed_at,
        "review_ttl_days": ttl,
        "review_expires_at": review_expires_at,
        "stale": stale,
        "stale_reason": stale_reason,
        "days_overdue": days_overdue,
        "basis_tag": policy.get("basis_tag"),
        "rationale": policy.get("rationale"),
        "warn_months": policy.get("warn_months"),
        "red_months": policy.get("red_months"),
        "balance_quarter": card.get("balance_quarter"),
        "indicators": list(policy.get("indicators", [])),
    }
    months = None
    if mode == "MONTHS_BEFORE_BALANCE":
        months = _months_to(card.get("balance_quarter"), as_of)
    if stale:
        return {
            **base,
            "status": "STALE_NEEDS_REVIEW",
            "months_to_balance": months,
            "reason": stale_reason,
        }
    if mode == "UNKNOWN_PENDING_RESEARCH":
        return {
            **base,
            "status": "UNKNOWN",
            "months_to_balance": None,
            "reason": "UNKNOWN_PENDING_RESEARCH",
        }
    if mode == "BY_INDICATOR_ONLY":
        return {
            **base,
            "status": "NOT_APPLICABLE_BY_INDICATOR_ONLY",
            "months_to_balance": None,
            "reason": "BY_INDICATOR_ONLY",
        }
    if mode != "MONTHS_BEFORE_BALANCE":
        return {
            **base,
            "status": "UNKNOWN",
            "months_to_balance": months,
            "reason": "UNKNOWN_LEAD_POLICY_MODE",
        }
    if months is None:
        return {
            **base,
            "status": "UNKNOWN",
            "months_to_balance": None,
            "reason": "BALANCE_QUARTER_MISSING_OR_INVALID",
        }
    warn = policy.get("warn_months")
    red = policy.get("red_months")
    if warn is None or red is None:
        return {
            **base,
            "status": "UNKNOWN",
            "months_to_balance": months,
            "reason": "LEAD_POLICY_MONTHS_MISSING",
        }
    if months <= red:
        status = "SUPPLY_BALANCE_RED_ALERT"
        reason = "BALANCE_REACHED_OR_PASSED" if months <= 0 else "MONTHS_LE_RED"
    elif months <= warn:
        status = "PRE_PRICING_EXIT_WINDOW"
        reason = "MONTHS_LE_WARN"
    else:
        status = "HOLD_WINDOW"
        reason = "MONTHS_GT_WARN"
    return {
        **base,
        "status": status,
        "months_to_balance": months,
        "reason": reason,
        "warn_months": warn,
        "red_months": red,
    }


# ---------------------------------------------------------------------------
# 2. IDEA-001 PIT financial hard-proxy verification
# ---------------------------------------------------------------------------


def _connect_readonly(db_path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    con.execute("PRAGMA query_only=ON")
    return con


def _load_facts(
    con: sqlite3.Connection,
    codes: Sequence[str],
    accounts: Sequence[str],
    as_of_date: str,
) -> list[tuple[Any, ...]]:
    if not codes or not accounts:
        return []
    code_ph = ",".join("?" * len(codes))
    acc_ph = ",".join("?" * len(accounts))
    sql = (
        "SELECT secucode, report_date, notice_date, industry_template, standard_account, "
        "value_num FROM standard_facts "
        f"WHERE secucode IN ({code_ph}) AND standard_account IN ({acc_ph}) "
        "AND notice_date IS NOT NULL AND notice_date < ? "
        "AND status = 'MAPPED' AND value_num IS NOT NULL"
    )
    return con.execute(sql, list(codes) + list(accounts) + [as_of_date]).fetchall()


def _series_metric(
    facts: Mapping[tuple[str, str, str], float],
    codes: Sequence[str],
    periods: Sequence[str],
    account: str,
    yoy: bool,
) -> dict[str, Any]:
    series: list[dict[str, Any]] = []
    for period in periods:
        values = []
        for code in codes:
            cur = facts.get((code, period, account))
            if cur is None:
                continue
            if yoy:
                prev = facts.get((code, _prev_year(period), account))
                if prev is None or prev <= 0:
                    continue
                values.append(cur / prev - 1.0)
            else:
                values.append(cur)
        med = _median(values)
        series.append(
            {
                "period": period,
                "median": round(med, 6) if med is not None else None,
                "n": len(values),
                "status": "COMPUTED" if med is not None else "MISSING",
            }
        )
    latest_entry = series[-1] if series else {"median": None}
    prev_entry = series[-2] if len(series) >= 2 else {"median": None}
    latest = latest_entry.get("median")
    prev = prev_entry.get("median")
    delta = None
    trend = "MISSING"
    if latest is not None and prev is not None:
        delta = round(latest - prev, 6)
        if delta > 0:
            trend = "UP"
        elif delta < 0:
            trend = "DOWN"
        else:
            trend = "FLAT"
    return {
        "account": account,
        "yoy": yoy,
        "unit": "fraction" if yoy else "pct",
        "series": series,
        "latest": latest,
        "prev": prev,
        "delta": delta,
        "trend": trend,
        "status": "COMPUTED" if latest is not None else "MISSING",
        "valid_stocks_latest": latest_entry.get("n", 0),
    }


def load_financial_proxy(
    db_path: str | Path,
    proxies: Mapping[str, Any],
    as_of_date: str,
    periods: int = 4,
    stock_selector: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate 4-sector PIT financial hard proxies from IDEA-001.

    Strict PIT: only rows with ``notice_date < as_of_date`` are used.
    Bank template isolation: banks only aggregate net_interest_margin,
    npl_ratio and provision_coverage; non-financial metrics are NOT_APPLICABLE.
    Missing values stay ``MISSING`` (never zero-filled).
    """
    con = _connect_readonly(db_path)
    try:
        all_codes = [
            item["code"]
            for sector in proxies["sectors"]
            for item in sector["front"] + sector["tail"]
        ]
        selector = stock_selector.get("stocks", {}) if stock_selector else {}
        all_accounts = sorted(
            set(NONFIN_LEVEL_ACCOUNTS.values())
            | set(NONFIN_YOY_ACCOUNTS.values())
            | set(BANK_LEVEL_ACCOUNTS.values())
        )
        rows = _load_facts(con, all_codes, all_accounts, as_of_date)
        facts: dict[tuple[str, str, str], float] = {}
        templates: dict[str, str] = {}
        report_dates_by_code: dict[str, set[str]] = {}
        for secucode, report_date, _notice_date, template, account, value_text in rows:
            try:
                value = float(value_text)
            except TypeError, ValueError:
                continue
            if not math.isfinite(value):
                continue
            facts[(secucode, report_date, account)] = value
            templates[secucode] = template
            report_dates_by_code.setdefault(secucode, set()).add(report_date)
        # Count facts excluded by the strict PIT filter (for audit visibility).
        code_ph = ",".join("?" * len(all_codes))
        acc_ph = ",".join("?" * len(all_accounts))
        excluded_future = con.execute(
            "SELECT COUNT(*) FROM standard_facts "
            f"WHERE secucode IN ({code_ph}) AND standard_account IN ({acc_ph}) "
            "AND notice_date IS NOT NULL AND notice_date >= ? AND status='MAPPED' "
            "AND value_num IS NOT NULL",
            list(all_codes) + list(all_accounts) + [as_of_date],
        ).fetchone()[0]
    finally:
        con.close()

    results: dict[str, dict[str, Any]] = {}
    for sector in proxies["sectors"]:
        industry = sector["industry"]
        codes = [item["code"] for item in sector["front"] + sector["tail"]]
        # Determine template: stock_selector first, then facts.
        selector_templates = {
            selector[c]["template"] for c in codes if c in selector and "template" in selector[c]
        }
        fact_templates = {templates[c] for c in codes if c in templates}
        if len(selector_templates) == 1:
            template = next(iter(selector_templates))
            template_source = "stock_selector_v4"
        elif len(fact_templates) == 1:
            template = next(iter(fact_templates))
            template_source = "standard_facts"
        else:
            template = "UNKNOWN"
            template_source = "UNRESOLVED"
        # Latest N report dates across this industry with PIT-valid facts.
        period_pool: set[str] = set()
        for code in codes:
            period_pool |= report_dates_by_code.get(code, set())
        selected_periods = sorted(period_pool)[-periods:]
        metrics: dict[str, dict[str, Any]] = {}
        if template == "bank":
            for metric_key, account in BANK_LEVEL_ACCOUNTS.items():
                metrics[metric_key] = _series_metric(facts, codes, selected_periods, account, False)
            isolation = {
                "applied": True,
                "template": "bank",
                "computed_metrics": list(BANK_LEVEL_ACCOUNTS),
                "not_applicable_metrics": [
                    "gross_margin",
                    "contract_liabilities_yoy",
                    "capex_yoy",
                    "inventory_yoy",
                ],
                "note": (
                    "银行模板仅聚合净息差/不良率/拨备覆盖率，"
                    "绝不算非金融毛利率/存货/合同负债/资本开支。"
                ),
            }
        elif template == "non_financial":
            for metric_key, account in NONFIN_LEVEL_ACCOUNTS.items():
                metrics[metric_key] = _series_metric(facts, codes, selected_periods, account, False)
            for metric_key, account in NONFIN_YOY_ACCOUNTS.items():
                metrics[metric_key] = _series_metric(facts, codes, selected_periods, account, True)
            isolation = {
                "applied": True,
                "template": "non_financial",
                "computed_metrics": list(NONFIN_LEVEL_ACCOUNTS) + list(NONFIN_YOY_ACCOUNTS),
                "not_applicable_metrics": list(BANK_LEVEL_ACCOUNTS),
                "note": "非金融模板聚合毛利率/合同负债同比/资本开支同比/存货同比；不算银行指标。",
            }
        else:
            isolation = {
                "applied": False,
                "template": template,
                "note": "无法解析行业模板；所有指标保持 MISSING。",
            }
        missing_metrics = [k for k, v in metrics.items() if v.get("status") == "MISSING"]
        results[industry] = {
            "industry": industry,
            "template": template,
            "template_source": template_source,
            "as_of_date": as_of_date,
            "pit_filter": "notice_date < as_of_date (strict)",
            "pit_excluded_future_fact_count": excluded_future,
            "periods": selected_periods,
            "metrics": metrics,
            "missing_metrics": missing_metrics,
            "template_isolation": isolation,
            "stocks": codes,
        }
    return {
        "schema": "idea006.financial-hard-proxy@0.1",
        "as_of_date": as_of_date,
        "source": str(db_path),
        "pit_filter": "notice_date < as_of_date (strict)",
        "industries": results,
        "governance": dict(GOVERNANCE),
    }


# ---------------------------------------------------------------------------
# 3. Evidence conflict check (card vs financial hard proxy)
# ---------------------------------------------------------------------------


def check_evidence_conflict(
    supply_card: Mapping[str, Any],
    financial_proxy: Mapping[str, Any],
    conflict_rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Flag ``EVIDENCE_CONFLICT_WARN`` when a SHORTAGE card contradicts hard proxies."""
    rules = {
        "inventory_yoy_high": 0.15,
        "bank_npl_delta_warn": 0.01,
        "bank_provision_delta_warn": -1.0,
        "bank_nim_delta_warn": -0.01,
    }
    if conflict_rules:
        rules.update(conflict_rules)
    stage = supply_card.get("supply_stage", "UNKNOWN")
    if stage != "SHORTAGE":
        return {
            "status": "NO_CONFLICT",
            "rule": "ONLY_FOR_SHORTAGE",
            "reasons": [],
            "components": {},
            "note": f"卡片供需阶段为 {stage}，不适用 SHORTAGE 矛盾规则。",
        }
    template = financial_proxy.get("template", "UNKNOWN")
    metrics = financial_proxy.get("metrics", {})
    if template == "non_financial":
        gm = metrics.get("gross_margin", {})
        inv = metrics.get("inventory_yoy", {})
        cl = metrics.get("contract_liabilities_yoy", {})
        gm_delta = gm.get("delta")
        inv_latest = inv.get("latest")
        cl_latest = cl.get("latest")
        gm_down = gm_delta is not None and gm_delta < 0
        inv_high = inv_latest is not None and inv_latest >= rules["inventory_yoy_high"]
        cl_down = cl_latest is not None and cl_latest < 0
        components = {
            "gross_margin_delta": gm_delta,
            "inventory_yoy": inv_latest,
            "contract_liabilities_yoy": cl_latest,
            "gross_margin_down": gm_down,
            "inventory_high": inv_high,
            "contract_liabilities_down": cl_down,
        }
        if gm_delta is None and inv_latest is None and cl_latest is None:
            return {
                "status": "INSUFFICIENT_DATA",
                "rule": "SHORTAGE_NONFIN",
                "reasons": ["ALL_REQUIRED_PROXY_METRICS_MISSING"],
                "components": components,
            }
        reasons = []
        if gm_down and inv_high:
            reasons.append("GROSS_MARGIN_DOWN_AND_INVENTORY_HIGH")
        if gm_down and cl_down:
            reasons.append("GROSS_MARGIN_DOWN_AND_CONTRACT_LIABILITIES_DOWN")
        status = "EVIDENCE_CONFLICT_WARN" if reasons else "NO_CONFLICT"
        return {
            "status": status,
            "rule": "SHORTAGE_NONFIN",
            "reasons": reasons,
            "components": components,
            "thresholds": {"inventory_yoy_high": rules["inventory_yoy_high"]},
        }
    if template == "bank":
        nim = metrics.get("net_interest_margin", {})
        npl = metrics.get("npl_ratio", {})
        prov = metrics.get("provision_coverage", {})
        nim_delta = nim.get("delta")
        npl_delta = npl.get("delta")
        prov_delta = prov.get("delta")
        npl_up = npl_delta is not None and npl_delta >= rules["bank_npl_delta_warn"]
        prov_down = prov_delta is not None and prov_delta <= rules["bank_provision_delta_warn"]
        nim_down = nim_delta is not None and nim_delta <= rules["bank_nim_delta_warn"]
        components = {
            "net_interest_margin_delta": nim_delta,
            "npl_ratio_delta": npl_delta,
            "provision_coverage_delta": prov_delta,
            "npl_up": npl_up,
            "provision_down": prov_down,
            "nim_down": nim_down,
        }
        if nim_delta is None and npl_delta is None and prov_delta is None:
            return {
                "status": "INSUFFICIENT_DATA",
                "rule": "SHORTAGE_BANK",
                "reasons": ["ALL_REQUIRED_PROXY_METRICS_MISSING"],
                "components": components,
            }
        reasons = []
        if npl_up and (prov_down or nim_down):
            reasons.append("BANK_NPL_UP_AND_PROVISION_OR_NIM_DETERIORATION")
        if prov_down and nim_down:
            reasons.append("BANK_PROVISION_DOWN_AND_NIM_DOWN")
        status = "EVIDENCE_CONFLICT_WARN" if reasons else "NO_CONFLICT"
        return {
            "status": status,
            "rule": "SHORTAGE_BANK",
            "reasons": reasons,
            "components": components,
            "thresholds": {
                "bank_npl_delta_warn": rules["bank_npl_delta_warn"],
                "bank_provision_delta_warn": rules["bank_provision_delta_warn"],
                "bank_nim_delta_warn": rules["bank_nim_delta_warn"],
            },
        }
    return {
        "status": "INSUFFICIENT_DATA",
        "rule": "UNKNOWN_TEMPLATE",
        "reasons": ["TEMPLATE_UNRESOLVED"],
        "components": {},
    }


# ---------------------------------------------------------------------------
# 4. Pluggable event-anchor adapters
# ---------------------------------------------------------------------------


class EventAnchorAdapter:
    """Unified interface: ``load_anchor_events(as_of_date, cutoff_mode) -> dict``."""

    adapter_mode = "BASE"
    idea002_upgrade_ready = True
    conclude_alone_allowed = False

    def load_anchor_events(
        self, as_of_date: str, cutoff_mode: str | None = None
    ) -> dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError


def _normalize_manual_event(
    event: Mapping[str, Any], as_of_date: str, cutoff_mode: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    declared = event.get("pit_status")
    if declared == "PIT_BLOCKED":
        return None, {
            "event_id": event.get("event_id"),
            "reason": event.get("pit_reason", "DECLARED_PIT_BLOCKED"),
            "first_public_at": event.get("first_public_at"),
            "target_industries": list(event.get("target_industries", [])),
            "transmission_direction": event.get("transmission_direction"),
        }
    precision = event.get("time_precision", "UNKNOWN")
    status, reason = pit_status_for(
        event.get("first_public_at", ""), precision, as_of_date, cutoff_mode
    )
    if status == "PIT_BLOCKED":
        return None, {
            "event_id": event.get("event_id"),
            "reason": reason,
            "first_public_at": event.get("first_public_at"),
            "time_precision": precision,
            "target_industries": list(event.get("target_industries", [])),
            "transmission_direction": event.get("transmission_direction"),
        }
    normalized = {
        "event_id": event.get("event_id"),
        "source_schema": event.get("source_schema", "industry.anchor-event@0.1"),
        "occurred_at": event.get("occurred_at"),
        "first_public_at": event.get("first_public_at"),
        "time_precision": precision,
        "pit_status": status,
        "pit_reason": reason,
        "scope": event.get("scope", "UNKNOWN"),
        "persistence": event.get("persistence", "UNKNOWN"),
        "path_clarity": event.get("path_clarity", "UNKNOWN"),
        "novelty": event.get("novelty", "UNKNOWN"),
        "change_type": event.get("change_type", "UNKNOWN"),
        "anchor_entity": event.get("anchor_entity", event.get("event_id")),
        "target_industries": list(event.get("target_industries", [])),
        "transmission_direction": event.get("transmission_direction", "UNKNOWN"),
        "source_family": event.get("source_family", "UNKNOWN"),
        "summary": event.get("summary", ""),
        "conclude_alone_allowed": False,
        "declared_pit_status": declared,
        "seed_label": event.get("seed_label", "SEED_EXAMPLE_PENDING_IDEA002_LIVE"),
        "is_active": True,
        "independent_evidence": True,
        "reprint_count": 0,
        "report_count": 1,
        "revision_count": 0,
        "independent_artifact_count": 1,
    }
    return normalized, None


def _rating_axis(rating: Mapping[str, Any], name: str, key: str = "value") -> Any:
    node = rating.get(name) or {}
    return node.get(key, "UNKNOWN") if isinstance(node, Mapping) else "UNKNOWN"


class ManualAnchorLedgerAdapter(EventAnchorAdapter):
    adapter_mode = "MANUAL_LEDGER_PENDING_IDEA002"
    idea002_upgrade_ready = True

    def __init__(self, ledger_path: str | Path):
        self.ledger_path = Path(ledger_path)
        self.ledger: dict[str, Any] = load_json(self.ledger_path)

    def load_anchor_events(self, as_of_date: str, cutoff_mode: str | None = None) -> dict[str, Any]:
        adapter_cfg = self.ledger.get("adapter", {})
        mode = cutoff_mode or adapter_cfg.get("cutoff_mode", "END_OF_DAY")
        events: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        for event in self.ledger.get("events", []):
            normalized, excluded_entry = _normalize_manual_event(event, as_of_date, mode)
            if excluded_entry is not None:
                excluded.append(excluded_entry)
            elif normalized is not None:
                events.append(normalized)
        by_direction: dict[str, int] = {}
        for ev in events:
            d = ev["transmission_direction"]
            by_direction[d] = by_direction.get(d, 0) + 1
        return {
            "adapter_mode": self.adapter_mode,
            "idea002_upgrade_ready": self.idea002_upgrade_ready,
            "conclude_alone_allowed": False,
            "as_of_date": as_of_date,
            "cutoff_mode": mode,
            "source_label": self.ledger.get("seed_label"),
            "source_schema": self.ledger.get("schema"),
            "source_path": str(self.ledger_path),
            "events": events,
            "excluded": excluded,
            "summary": {
                "mapped": len(events),
                "active": len(events),
                "withdrawn": 0,
                "excluded": len(excluded),
                "by_direction": by_direction,
            },
            "governance": dict(GOVERNANCE),
        }


class Idea002EventSetAdapter(EventAnchorAdapter):
    """Read ``idea.event-set@0.1`` JSON and map to ``industry.anchor-event@0.1``.

    PIT rules mirrored from IDEA-002:
    * DATE precision same-day cutoff -> PIT_BLOCKED (excluded).
    * ``EXACT_REPRINT`` never adds independent evidence (reprints are not
      duplicated into separate anchor events).
    * ``SUBSTANTIVE_REVISION`` keeps the latest version available at cutoff.
    """

    adapter_mode = "IDEA002_EVENT_SET"
    idea002_upgrade_ready = True

    def __init__(
        self,
        event_set_path: str | Path | None = None,
        *,
        event_set_data: Mapping[str, Any] | None = None,
        action_direction_map: Mapping[str, str] | None = None,
        industry_map: Mapping[str, str] | None = None,
    ):
        if event_set_data is not None:
            self.event_set = dict(event_set_data)
            self.source_path = None
        elif event_set_path is not None:
            self.source_path = Path(event_set_path)
            self.event_set = load_json(self.source_path)
        else:
            raise ValueError("event_set_path or event_set_data is required")
        self.action_direction_map = dict(action_direction_map or {})
        self.industry_map = dict(industry_map or {})

    def _map_industries(self, subject_refs: Sequence[str], theme_refs: Sequence[str]) -> list[str]:
        out = []
        for ref in list(subject_refs) + list(theme_refs):
            ind = self.industry_map.get(ref)
            if ind and ind not in out:
                out.append(ind)
        return out

    def load_anchor_events(self, as_of_date: str, cutoff_mode: str | None = None) -> dict[str, Any]:
        mode = cutoff_mode or "END_OF_DAY"
        events_out: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        for rej in self.event_set.get("rejected_events", []):
            excluded.append(
                {
                    "event_id": rej.get("event_key"),
                    "reason": rej.get("reason", rej.get("pit_status")),
                    "first_public_at": rej.get("first_public_at"),
                    "time_precision": rej.get("first_public_precision"),
                    "source": "idea002_rejected_events",
                }
            )
        for event in self.event_set.get("events", []):
            event_id = event.get("event_id")
            if event.get("pit_status") == "PIT_BLOCKED":
                excluded.append(
                    {
                        "event_id": event_id,
                        "reason": "IDEA002_EVENT_PIT_BLOCKED",
                        "first_public_at": event.get("first_public_at"),
                        "time_precision": event.get("first_public_precision"),
                    }
                )
                continue
            versions = sorted(
                event.get("versions", []), key=lambda v: int(v.get("revision", 0)), reverse=True
            )
            selected = None
            selected_status = None
            selected_reason = None
            skipped_reprints = sum(
                1 for v in event.get("versions", []) if v.get("change_type") == "EXACT_REPRINT"
            )
            for version in versions:
                if version.get("change_type") == "EXACT_REPRINT":
                    continue
                v_status, v_reason = pit_status_for(
                    version.get("first_public_at", ""),
                    version.get("first_public_precision", "UNKNOWN"),
                    as_of_date,
                    mode,
                )
                if v_status == "PIT_OK":
                    selected = version
                    selected_status = v_status
                    selected_reason = v_reason
                    break
                selected_reason = v_reason
            if selected is None:
                if versions and all(v.get("change_type") == "EXACT_REPRINT" for v in versions):
                    reason = "EXACT_REPRINT_NOT_INDEPENDENT"
                else:
                    reason = selected_reason or "NO_PIT_OK_VERSION"
                excluded.append(
                    {
                        "event_id": event_id,
                        "reason": reason,
                        "first_public_at": event.get("first_public_at"),
                        "time_precision": event.get("first_public_precision"),
                    }
                )
                continue
            rating_value = event.get("rating") or {}
            rating: Mapping[str, Any] = rating_value if isinstance(rating_value, Mapping) else {}

            subject_refs = list(event.get("subject_refs", []))
            theme_refs = list(event.get("theme_refs", []))
            anchor_entity = (
                subject_refs[0]
                if subject_refs
                else (theme_refs[0] if theme_refs else event.get("event_key"))
            )
            action = event.get("action", "OTHER")
            status = event.get("status", "ACTIVE")
            reprint_count = int(event.get("reprint_count", 0))
            independent_count = int(event.get("independent_artifact_count", 1))
            anchor = {
                "event_id": event_id,
                "source_schema": self.event_set.get("schema_version", "idea.event-set@0.1"),
                "occurred_at": selected.get("occurred_at"),
                "first_public_at": selected.get("first_public_at"),
                "time_precision": selected.get("first_public_precision", "UNKNOWN"),
                "pit_status": selected_status,
                "pit_reason": selected_reason,
                "scope": _rating_axis(rating, "scope"),
                "persistence": _rating_axis(rating, "persistence"),
                "path_clarity": _rating_axis(rating, "path_evidence"),
                "novelty": _rating_axis(rating, "novelty"),
                "change_type": selected.get("change_type", "UNKNOWN"),
                "anchor_entity": anchor_entity,
                "subject_refs": subject_refs,
                "theme_refs": theme_refs,
                "target_industries": self._map_industries(subject_refs, theme_refs),
                "transmission_direction": self.action_direction_map.get(action, "UNKNOWN"),
                "source_family": selected.get("source_id")
                or selected.get("source_kind")
                or "UNKNOWN",
                "summary": selected.get("title", ""),
                "conclude_alone_allowed": False,
                # audit / provenance extras
                "source_event_id": event_id,
                "source_event_key": event.get("event_key"),
                "source_action": action,
                "event_status": status,
                "current_revision": event.get("current_revision"),
                "selected_revision": selected.get("revision"),
                "selected_doc_id": selected.get("doc_id"),
                "report_count": int(event.get("report_count", 1)),
                "reprint_count": reprint_count,
                "revision_count": int(event.get("revision_count", 0)),
                "independent_artifact_count": independent_count,
                "reprint_doc_ids": list(event.get("reprint_doc_ids", [])),
                "skipped_exact_reprint_versions": skipped_reprints,
                "independent_evidence": bool(independent_count >= 1),
                "exact_reprint_versions_not_counted": skipped_reprints,
                "reprints_not_counted_as_independent": reprint_count > 0,
                "is_active": status != "WITHDRAWN",
                "seed_label": "IDEA002_EVENT_SET_LIVE_READ_ONLY",
            }
            events_out.append(anchor)
        by_direction: dict[str, int] = {}
        for ev in events_out:
            d = ev["transmission_direction"]
            by_direction[d] = by_direction.get(d, 0) + 1
        return {
            "adapter_mode": self.adapter_mode,
            "idea002_upgrade_ready": self.idea002_upgrade_ready,
            "conclude_alone_allowed": False,
            "as_of_date": as_of_date,
            "cutoff_mode": mode,
            "source_label": "IDEA002_EVENT_SET_LIVE_READ_ONLY",
            "source_schema": self.event_set.get("schema_version", "idea.event-set@0.1"),
            "source_cutoff_at": self.event_set.get("cutoff_at"),
            "source_path": str(self.source_path) if self.source_path else None,
            "events": events_out,
            "excluded": excluded,
            "summary": {
                "mapped": len(events_out),
                "active": sum(1 for e in events_out if e.get("is_active")),
                "withdrawn": sum(1 for e in events_out if not e.get("is_active")),
                "excluded": len(excluded),
                "by_direction": by_direction,
            },
            "governance": dict(GOVERNANCE),
        }


class HybridAnchorEventAdapter(EventAnchorAdapter):
    """Hybrid two-channel adapter: real 34-stock CNINFO stream + manual overseas anchors.

    Channel A ``IDEA002_CNINFO_REAL_34`` reads IDEA-002 ``pilot_event_set_full.json``
    (``idea.event-set@0.1``), maps 34 subjects / theme_refs to the 4 pilot sectors
    (and an explicit ``汽车(未入4板块供需池)`` bypass bucket), applies strict PIT
    filtering and transparent noise layering.  Channel B
    ``MANUAL_OVERSEAS_INDUSTRY_ANCHOR`` keeps the manual overseas / supply-chain
    anchor ledger.  Channels are strictly isolated and never double-counted.
    """

    adapter_mode = "HYBRID_IDEA002_AND_MANUAL"
    idea002_upgrade_ready = True

    def __init__(
        self,
        manual_ledger_path: str | Path,
        idea002_event_set_path: str | Path | None = None,
        *,
        idea002_event_set_data: Mapping[str, Any] | None = None,
        action_direction_map: Mapping[str, str] | None = None,
        industry_map: Mapping[str, str] | None = None,
        theme_industry_map: Mapping[str, str] | None = None,
        bypass_industry_labels: Mapping[str, str] | None = None,
        pilot_industries: Sequence[str] = ("通信", "半导体", "化工", "银行"),
        recent_substantive_days: int = 60,
        substantive_excluded_actions: Sequence[str] = (
            "GOVERNANCE_ROUTINE",
            "OTHER_UNCLASSIFIED",
        ),
        cutoff_mode: str = "END_OF_DAY",
    ):
        self.manual_ledger_path = Path(manual_ledger_path)
        self.manual_adapter = ManualAnchorLedgerAdapter(self.manual_ledger_path)
        self.idea002_adapter = Idea002EventSetAdapter(
            idea002_event_set_path,
            event_set_data=idea002_event_set_data,
            action_direction_map=action_direction_map,
            industry_map={},  # mapping is done in this hybrid adapter
        )
        self.action_direction_map = dict(action_direction_map or {})
        self.industry_map = dict(industry_map or {})
        self.theme_industry_map = dict(theme_industry_map or {})
        self.bypass_industry_labels = dict(bypass_industry_labels or {})
        self.pilot_industries = tuple(pilot_industries)
        self.recent_substantive_days = int(recent_substantive_days)
        self.substantive_excluded_actions = set(substantive_excluded_actions)
        self.default_cutoff_mode = cutoff_mode

    def _map_event_industries(
        self, event: Mapping[str, Any]
    ) -> tuple[list[str], list[str], list[str], str]:
        subject_refs = list(event.get("subject_refs", []))
        theme_refs = list(event.get("theme_refs", []))
        raw: list[str] = []
        source = "unmapped"
        for code in subject_refs:
            ind = self.industry_map.get(code)
            if ind and ind not in raw:
                raw.append(ind)
        if raw:
            source = "subject_refs"
        else:
            for theme in theme_refs:
                ind = self.theme_industry_map.get(theme)
                if ind and ind not in raw:
                    raw.append(ind)
            if raw:
                source = "theme_refs"
        pilots = [ind for ind in raw if ind in self.pilot_industries]
        bypass = [
            self.bypass_industry_labels.get(ind, f"{ind}(未入4板块供需池)")
            for ind in raw
            if ind not in self.pilot_industries
        ]
        if not raw:
            bypass = ["未映射(未入4板块供需池)"]
        return pilots, bypass, raw, source

    def _channel_a(self, as_of_date: str, cutoff_mode: str) -> dict[str, Any]:
        base = self.idea002_adapter.load_anchor_events(as_of_date, cutoff_mode)
        events: list[dict[str, Any]] = []
        for ev in base["events"]:
            pilots, bypass, raw, source = self._map_event_industries(ev)
            action = ev.get("source_action") or "OTHER_UNCLASSIFIED"
            direction = self.action_direction_map.get(action, "UNKNOWN")
            # Never fabricate bullish/bearish direction for real CNINFO announcements.
            if direction not in ("UNKNOWN", "NEUTRAL"):
                direction = "UNKNOWN"
            item = dict(ev)
            item.update(
                {
                    "source_channel": "IDEA002_CNINFO_REAL_34",
                    "seed_label": "IDEA002_CNINFO_REAL_34",
                    "target_industries": pilots,
                    "bypass_industries": bypass,
                    "target_industries_raw": raw,
                    "mapping_source": source,
                    "action": action,
                    "action_label_cn": ACTION_LABELS_CN.get(action, "其他未分类"),
                    "transmission_direction": direction,
                    "direction_label_cn": DIRECTION_LABELS_CN.get(direction, direction),
                    "direction_status": "UNVERIFIED_NO_DIRECTION",
                    "conclude_alone_allowed": False,
                }
            )
            events.append(item)

        by_id: dict[Any, dict[str, Any]] = {
            e.get("event_id"): dict(e) for e in self.idea002_adapter.event_set.get("events", [])
        }
        excluded: list[dict[str, Any]] = []
        for ex in base["excluded"]:
            orig = by_id.get(ex.get("event_id")) or {}
            pilots, bypass, raw, source = self._map_event_industries(
                {
                    "subject_refs": orig.get("subject_refs", []),
                    "theme_refs": orig.get("theme_refs", []),
                }
            )
            item = dict(ex)
            action = orig.get("action")
            action_label = (
                ACTION_LABELS_CN.get(action, "其他未分类")
                if isinstance(action, str)
                else "其他未分类"
            )
            item.update(
                {
                    "source_channel": "IDEA002_CNINFO_REAL_34",
                    "target_industries": pilots,
                    "bypass_industries": bypass,
                    "target_industries_raw": raw,
                    "mapping_source": source,
                    "action": action,
                    "action_label_cn": action_label,
                }
            )
            excluded.append(item)

        as_of = _parse_date(as_of_date)
        if as_of is None:
            raise ValueError(f"invalid as_of_date: {as_of_date!r}")
        if cutoff_mode == "DATE_STRICT":
            cutoff_dt = datetime(as_of.year, as_of.month, as_of.day, 0, 0, 0, tzinfo=SHANGHAI_TZ)
        else:
            cutoff_dt = datetime(
                as_of.year, as_of.month, as_of.day, 23, 59, 59, 999999, tzinfo=SHANGHAI_TZ
            )
        recent_floor = cutoff_dt - timedelta(days=self.recent_substantive_days)

        buckets: dict[str, dict[str, Any]] = {}

        def bucket(name: str) -> dict[str, Any]:
            if name not in buckets:
                buckets[name] = {
                    "industry": name,
                    "is_pilot": name in self.pilot_industries,
                    "total": 0,
                    "substantive": 0,
                    "routine": 0,
                    "unclassified": 0,
                    "by_action": {},
                    "recent_substantive": [],
                    "recent_substantive_count": 0,
                }
            return buckets[name]

        for ev in events:
            names = list(ev["target_industries"]) + list(ev["bypass_industries"])
            if not names:
                names = ["未映射(未入4板块供需池)"]
            action = ev["action"]
            for name in names:
                b = bucket(name)
                b["total"] += 1
                b["by_action"][action] = b["by_action"].get(action, 0) + 1
                if action == "GOVERNANCE_ROUTINE":
                    b["routine"] += 1
                elif action == "OTHER_UNCLASSIFIED":
                    b["unclassified"] += 1
                else:
                    b["substantive"] += 1
                    dt = _parse_dt(ev["first_public_at"])
                    if dt is not None and recent_floor <= dt <= cutoff_dt:
                        b["recent_substantive"].append(
                            {
                                "event_id": ev["event_id"],
                                "date": ev["first_public_at"][:10],
                                "first_public_at": ev["first_public_at"],
                                "subject": ev["anchor_entity"],
                                "subject_refs": list(ev.get("subject_refs", [])),
                                "action": action,
                                "action_label_cn": ev["action_label_cn"],
                                "title": ev["summary"],
                            }
                        )
        for b in buckets.values():
            b["recent_substantive"].sort(key=lambda x: x["first_public_at"], reverse=True)
            b["recent_substantive_count"] = len(b["recent_substantive"])
            b["recent_substantive"] = b["recent_substantive"][:12]
            b["by_action_labeled"] = {
                k: {"count": v, "label_cn": ACTION_LABELS_CN.get(k, "其他未分类")}
                for k, v in sorted(b["by_action"].items(), key=lambda kv: -kv[1])
            }

        action_counts: dict[str, int] = {}
        for ev in events:
            action_counts[ev["action"]] = action_counts.get(ev["action"], 0) + 1
        routine = action_counts.get("GOVERNANCE_ROUTINE", 0)
        unclassified = action_counts.get("OTHER_UNCLASSIFIED", 0)
        substantive = len(events) - routine - unclassified
        by_industry = {k: v for k, v in buckets.items() if v["is_pilot"]}
        bypass_buckets = {k: v for k, v in buckets.items() if not v["is_pilot"]}

        def _compact(b: Mapping[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in b.items() if k != "recent_substantive"}

        summary = {
            "total": len(events),
            "substantive": substantive,
            "routine": routine,
            "unclassified": unclassified,
            "excluded": len(excluded),
            "by_industry": {k: _compact(v) for k, v in by_industry.items()},
            "bypass_buckets": {k: _compact(v) for k, v in bypass_buckets.items()},
            "bypass_counts": {k: v["total"] for k, v in bypass_buckets.items()},
            "by_action": {
                k: {"count": v, "label_cn": ACTION_LABELS_CN.get(k, "其他未分类")}
                for k, v in sorted(action_counts.items(), key=lambda kv: -kv[1])
            },
        }
        return {
            "source_channel": "IDEA002_CNINFO_REAL_34",
            "source_label": "34 股真实巨潮公告流",
            "source_schema": base.get("source_schema"),
            "source_path": base.get("source_path"),
            "source_cutoff_at": base.get("source_cutoff_at"),
            "events": events,
            "excluded": excluded,
            "by_industry": by_industry,
            "bypass_buckets": bypass_buckets,
            "summary": summary,
            "noise_layers": {
                "substantive_actions": sorted(
                    set(action_counts) - self.substantive_excluded_actions
                ),
                "routine_actions": ["GOVERNANCE_ROUTINE"],
                "unclassified_actions": ["OTHER_UNCLASSIFIED"],
                "dropped_events": 0,
                "note": "全量事件均保留；substantive/routine/unclassified 仅分层统计，不静默删除。",
            },
            "recent_window_days": self.recent_substantive_days,
            "governance": dict(GOVERNANCE),
        }

    def _channel_b(self, as_of_date: str, cutoff_mode: str) -> dict[str, Any]:
        base = self.manual_adapter.load_anchor_events(as_of_date, cutoff_mode)
        events: list[dict[str, Any]] = []
        for ev in base["events"]:
            item = dict(ev)
            item.update(
                {
                    "source_channel": "MANUAL_OVERSEAS_INDUSTRY_ANCHOR",
                    "seed_label": "SEED_EXAMPLE_OVERSEAS_MANUAL",
                    "conclude_alone_allowed": False,
                }
            )
            events.append(item)
        excluded: list[dict[str, Any]] = []
        for ex in base["excluded"]:
            item = dict(ex)
            item.update({"source_channel": "MANUAL_OVERSEAS_INDUSTRY_ANCHOR"})
            excluded.append(item)
        return {
            "source_channel": "MANUAL_OVERSEAS_INDUSTRY_ANCHOR",
            "source_label": "海外/产业链手工锚台账",
            "source_schema": base.get("source_schema"),
            "source_path": base.get("source_path"),
            "events": events,
            "excluded": excluded,
            "summary": {
                **base.get("summary", {}),
                "seed_label": "SEED_EXAMPLE_OVERSEAS_MANUAL",
            },
            "governance": dict(GOVERNANCE),
        }

    def load_anchor_events(self, as_of_date: str, cutoff_mode: str | None = None) -> dict[str, Any]:
        mode = cutoff_mode or self.default_cutoff_mode
        channel_a = self._channel_a(as_of_date, mode)
        channel_b = self._channel_b(as_of_date, mode)
        events = channel_a["events"] + channel_b["events"]
        excluded = channel_a["excluded"] + channel_b["excluded"]
        ids = [e.get("event_id") for e in events]
        duplicates = (
            sorted({i for i in ids if ids.count(i) > 1}) if len(ids) != len(set(ids)) else []
        )
        summary = {
            "channel_a": channel_a["summary"],
            "channel_b": channel_b["summary"],
            "by_channel": {
                "IDEA002_CNINFO_REAL_34": {
                    "mapped": len(channel_a["events"]),
                    "excluded": len(channel_a["excluded"]),
                    "substantive": channel_a["summary"]["substantive"],
                    "routine": channel_a["summary"]["routine"],
                    "unclassified": channel_a["summary"]["unclassified"],
                },
                "MANUAL_OVERSEAS_INDUSTRY_ANCHOR": {
                    "mapped": len(channel_b["events"]),
                    "active": len(channel_b["events"]),
                    "excluded": len(channel_b["excluded"]),
                },
            },
            "total_events": len(events),
            "total_excluded": len(excluded),
            "duplicate_event_ids": duplicates,
            "conclude_alone_allowed": False,
        }
        return {
            "adapter_mode": self.adapter_mode,
            "idea002_upgrade_ready": self.idea002_upgrade_ready,
            "conclude_alone_allowed": False,
            "as_of_date": as_of_date,
            "cutoff_mode": mode,
            "source_label": "HYBRID_IDEA002_AND_MANUAL",
            "channels": {
                "IDEA002_CNINFO_REAL_34": channel_a,
                "MANUAL_OVERSEAS_INDUSTRY_ANCHOR": channel_b,
            },
            "events": events,
            "excluded": excluded,
            "summary": summary,
            "governance": dict(GOVERNANCE),
        }


def get_adapter(
    anchor_config: Mapping[str, Any],
    workspace: str | Path | None = None,
    *,
    source_override: str | None = None,
    industry_map: Mapping[str, str] | None = None,
    event_set_path: str | Path | None = None,
) -> EventAnchorAdapter:
    """Build an adapter from bundled configs or an explicit workspace.

    ``event_set_path`` is required for IDEA-002-backed modes when ``workspace``
    is omitted; this prevents an implicit dependency on a research checkout.
    """
    adapter_value = anchor_config.get("adapter", {})
    adapter_cfg: Mapping[str, Any] = adapter_value if isinstance(adapter_value, Mapping) else {}
    source = source_override or adapter_cfg.get("event_anchor_source", "MANUAL_LEDGER")
    config_dir = _CONFIG_DIR if workspace is None else Path(workspace) / "configs"
    manual_path = config_dir / "industry_anchor_events.json"
    if source == "MANUAL_LEDGER":
        return ManualAnchorLedgerAdapter(manual_path)
    if source == "IDEA002_EVENT_SET":
        if event_set_path is not None:
            path = Path(event_set_path)
        elif workspace is not None and adapter_cfg.get("idea002_event_set_path"):
            path = (Path(workspace) / str(adapter_cfg["idea002_event_set_path"])).resolve()
        else:
            raise ValueError("event_set_path is required for IDEA002_EVENT_SET")
        return Idea002EventSetAdapter(
            path,
            action_direction_map=adapter_cfg.get("action_direction_map"),
            industry_map=industry_map,
        )
    if source == "HYBRID_IDEA002_AND_MANUAL":
        if event_set_path is not None:
            path = Path(event_set_path)
        elif workspace is not None and adapter_cfg.get("idea002_event_set_path"):
            path = (Path(workspace) / str(adapter_cfg["idea002_event_set_path"])).resolve()
        else:
            raise ValueError("event_set_path is required for HYBRID_IDEA002_AND_MANUAL")
        return HybridAnchorEventAdapter(
            manual_path,
            path,
            action_direction_map=adapter_cfg.get("action_direction_map"),
            industry_map=industry_map,
            theme_industry_map=adapter_cfg.get("theme_industry_map"),
            bypass_industry_labels=adapter_cfg.get("bypass_industry_labels"),
            pilot_industries=adapter_cfg.get(
                "pilot_industries", ("通信", "半导体", "化工", "银行")
            ),
            recent_substantive_days=int(adapter_cfg.get("recent_substantive_days", 60)),
            substantive_excluded_actions=adapter_cfg.get(
                "substantive_excluded_actions",
                ("GOVERNANCE_ROUTINE", "OTHER_UNCLASSIFIED"),
            ),
            cutoff_mode=adapter_cfg.get("cutoff_mode", "END_OF_DAY"),
        )
    raise ValueError(f"unsupported event_anchor_source: {source!r}")


# ---------------------------------------------------------------------------
# 5. Dual-axis resonance (price x industry supply), never price -> supply
# ---------------------------------------------------------------------------


def evaluate_dual_axis(
    industry: str,
    price_state: Mapping[str, Any] | None,
    supply_card: Mapping[str, Any],
    countdown: Mapping[str, Any],
    conflict: Mapping[str, Any],
    anchor_events: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Evaluate price axis and supply axis side by side and classify resonance.

    The supply axis inputs (``supply_card``, ``countdown``) are copied and never
    modified from price data.  Price data only feeds the price-axis flags.
    """
    supply_copy = copy.deepcopy(dict(supply_card))
    countdown_copy = copy.deepcopy(dict(countdown))
    price = dict(price_state or {})
    supply_stage = supply_copy.get("supply_stage", "UNKNOWN")
    cd_status = countdown_copy.get("status", "UNKNOWN")

    scenario_states = price.get("scenario_states") or {}
    top_stag = bool((price.get("top_stagnation") or {}).get("triggered"))
    tail_ebb = bool((price.get("tail_ebb") or {}).get("tail_ebb_warning"))
    four_state = price.get("proxy_four_state")
    close = price.get("close")
    ma20 = price.get("ma20")
    rs20 = price.get("rs20")
    price_top_warning = bool(
        top_stag
        or tail_ebb
        or scenario_states.get("breakdown_ebb") in ("ACTIVE", "CONFIRMED")
        or four_state == "减弱"
    )
    price_strong = bool(
        scenario_states.get("continue_strength") in ("ACTIVE", "CONFIRMED")
        or (
            close is not None
            and ma20 is not None
            and rs20 is not None
            and close >= ma20
            and rs20 > 0.03
        )
    )
    price_healthy_pullback = bool(
        scenario_states.get("healthy_divergence") in ("ACTIVE", "CONFIRMED")
        or (
            not price_top_warning
            and close is not None
            and ma20 is not None
            and rs20 is not None
            and close >= ma20
            and rs20 > -0.03
        )
    )
    price_axis = {
        "date": price.get("date"),
        "close": close,
        "ma20": ma20,
        "rs20": rs20,
        "proxy_four_state": four_state,
        "scenario_states": scenario_states,
        "top_stagnation_triggered": top_stag,
        "tail_ebb_warning": tail_ebb,
        "price_top_warning": price_top_warning,
        "price_strong": price_strong,
        "price_healthy_pullback": price_healthy_pullback,
    }

    active_anchors = [dict(e) for e in anchor_events if e.get("is_active", True)]
    bearish_anchors = [e for e in active_anchors if e.get("transmission_direction") == "BEARISH"]
    bullish_anchors = [e for e in active_anchors if e.get("transmission_direction") == "BULLISH"]
    supply_tight_not_exit = supply_stage == "SHORTAGE" and cd_status == "HOLD_WINDOW"
    supply_exit_window = bool(
        cd_status in ("PRE_PRICING_EXIT_WINDOW", "SUPPLY_BALANCE_RED_ALERT")
        or supply_stage in ("APPROACHING_BALANCE", "OVERSUPPLY")
    )
    supply_unknown = bool(
        supply_stage == "UNKNOWN"
        or cd_status in ("UNKNOWN", "STALE_NEEDS_REVIEW", "NOT_APPLICABLE_BY_INDICATOR_ONLY")
    )
    conflict_warn = conflict.get("status") == "EVIDENCE_CONFLICT_WARN"

    reasons: list[str] = []
    if conflict_warn or bearish_anchors:
        state = "SUPPLY_CONFLICT_REVIEW"
        if conflict_warn:
            reasons.append("EVIDENCE_CONFLICT_WARN")
        if bearish_anchors:
            reasons.append("BEARISH_ANCHOR_EVENT")
    elif supply_exit_window and price_top_warning:
        state = "DUAL_AXIS_TOP_CONFIRM"
        reasons.append("SUPPLY_EXIT_WINDOW_AND_PRICE_TOP_WARNING")
    elif price_strong and (
        supply_stage == "OVERSUPPLY"
        or supply_stage == "UNKNOWN"
        or cd_status in ("UNKNOWN", "STALE_NEEDS_REVIEW")
    ):
        state = "PRICE_AHEAD_OF_LOGIC_CAUTION"
        reasons.append("PRICE_STRONG_BUT_SUPPLY_OVERSUPPLY_OR_UNKNOWN")
    elif supply_tight_not_exit and price_healthy_pullback:
        state = "LOGIC_INTACT_PULLBACK"
        reasons.append("SUPPLY_TIGHT_HOLD_WINDOW_AND_PRICE_HEALTHY_PULLBACK")
    else:
        state = "BALANCED_NEUTRAL_WATCH"
        reasons.append("NO_RESONANCE_RULE_MATCHED")

    supply_axis = {
        "supply_stage": supply_stage,
        "supply_stage_label_cn": supply_copy.get("supply_stage_label_cn"),
        "countdown_status": cd_status,
        "months_to_balance": countdown_copy.get("months_to_balance"),
        "lead_policy_mode": countdown_copy.get("mode"),
        "basis_tag": countdown_copy.get("basis_tag"),
        "reviewed_at": countdown_copy.get("reviewed_at"),
        "review_ttl_days": countdown_copy.get("review_ttl_days"),
        "review_expires_at": countdown_copy.get("review_expires_at"),
        "supply_tight_not_exit": supply_tight_not_exit,
        "supply_exit_window": supply_exit_window,
        "supply_unknown": supply_unknown,
    }
    return {
        "industry": industry,
        "resonance_state": state,
        "resonance_reasons": reasons,
        "price_axis": price_axis,
        "supply_axis": supply_axis,
        "supply_card_snapshot": supply_copy,
        "countdown_snapshot": countdown_copy,
        "anchor_events": {
            "active_count": len(active_anchors),
            "bearish_count": len(bearish_anchors),
            "bullish_count": len(bullish_anchors),
            "bearish_ids": [e.get("event_id") for e in bearish_anchors],
            "bullish_ids": [e.get("event_id") for e in bullish_anchors],
        },
        "conflict": copy.deepcopy(dict(conflict)),
        "conclude_alone_allowed": False,
    }


def build_discipline_hooks(
    industry: str,
    resonance: Mapping[str, Any],
    countdown: Mapping[str, Any],
    supply_card: Mapping[str, Any],
    conflict: Mapping[str, Any],
    adapter_result: Mapping[str, Any],
) -> dict[str, Any]:
    """Compact contract consumed by IDEA-009 Package C."""
    reasons: list[str] = []
    if countdown.get("status") == "PRE_PRICING_EXIT_WINDOW":
        reasons.append("COUNTDOWN_PRE_PRICING_EXIT_WINDOW")
    if countdown.get("status") == "SUPPLY_BALANCE_RED_ALERT":
        reasons.append("COUNTDOWN_SUPPLY_BALANCE_RED_ALERT")
    if supply_card.get("supply_stage") == "APPROACHING_BALANCE":
        reasons.append("SUPPLY_STAGE_APPROACHING_BALANCE")
    if supply_card.get("supply_stage") == "OVERSUPPLY":
        reasons.append("SUPPLY_STAGE_OVERSUPPLY")
    if conflict.get("status") == "EVIDENCE_CONFLICT_WARN":
        reasons.append("EVIDENCE_CONFLICT_WARN")
    if countdown.get("status") == "STALE_NEEDS_REVIEW":
        reasons.append("STALE_NEEDS_REVIEW")
    return {
        "industry": industry,
        "supply_exit_warn": bool(reasons),
        "supply_warn_reasons": reasons,
        "adapter_mode": adapter_result.get("adapter_mode"),
        "conclude_alone_allowed": False,
        "resonance_state": resonance.get("resonance_state"),
        "supply_stage": supply_card.get("supply_stage", "UNKNOWN"),
        "human_signed_off": False,
        "countdown_status": countdown.get("status"),
    }
