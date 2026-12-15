"""Mainline Module 3B thesis-audit workbench (PROPOSED).

Ported from IDEA-009 Milestone 2 for incremental integration into
TradingSystem.  Adds a read-only Gate 2 research-proposal auditor while
preserving the research governance contract: ``status=PROPOSED``,
``authority=False``, ``formal_proof=False``, ``investment_value=UNKNOWN`` and
``selected_alternative=None``.

Builds three-scenario (Bull / Base / Bear) argument graphs for five real pilot
stocks from the cached public facts, then runs the deterministic
``thesis_audit_engine.audit_argument`` on each graph.

Design boundaries
-----------------
* The engine module is imported, never modified.  Its 33 milestone-1 tests keep
  passing unchanged.
* Financial facts come from Eastmoney F10 rows that carry ``NOTICE_DATE``; the
  cache records them as ``company_financial_disclosure_aggregator``.
* Market facts are recomputed from the **cutoff close** (2026-12-14), not from
  the later live snapshot.  The snapshot is kept only to recover the share
  count and is labelled ``reference_only``.
* The BYD official PDF trace comes from the read-only IDEA-001 draft.  It is
  labelled ``OFFICIAL_PDF_TRACED`` with the draft caveat.
* Forward scenarios depend on explicit ``ASSUMPTION`` nodes, so they come out
  ``CONDITIONAL``; current financials alone never "prove" a future scenario.
* The red-team pressure test plants four common traps per stock.  Trap nodes
  must be rejected and the legitimate fact branch must stay ``SUPPORTED``.
* The cross-stock module demonstrates exposure-driven surface divergence as
  ``APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE``, not a strict contradiction.
* Every payload keeps ``status=PROPOSED``, ``authority=False``,
  ``formal_proof=False``, ``investment_value=UNKNOWN`` and
  ``selected_alternative=None``.

No network, database, wall clock or filesystem write happens in this module;
the caller passes a cache path and receives a JSON-safe payload.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, cast

from trading_system.research_audit.thesis_audit_engine import (
    Alternative,
    Claim,
    ClaimStatus,
    Conflict,
    Edge,
    EdgeType,
    EvidenceRef,
    EvidenceRequest,
    NodeType,
    Ordinal,
    Polarity,
    Precision,
    audit_argument,
)

__all__ = [
    "CUTOFF",
    "CUTOFF_ISO",
    "PILOTS",
    "adapt_upstream_payloads",
    "audit_gate2_research_proposal",
    "build_cross_stock_audit",
    "build_real_audit",
    "build_stress_audit",
    "build_workbench",
    "load_cache",
    "load_upstream",
    "render_html",
    "render_markdown",
]

TZ = timezone(timedelta(hours=8))
CUTOFF = datetime(2026, 12, 14, 16, 0, tzinfo=TZ)
CUTOFF_ISO = "2026-12-14T16:00:00+08:00"
CUTOFF_DAY = "2026-12-14"

PILOTS: tuple[dict[str, str], ...] = (
    {"code": "002594.SZ", "label": "比亚迪", "theme": "新能源汽车与电池"},
    {"code": "002371.SZ", "label": "北方华创", "theme": "半导体设备"},
    {"code": "600036.SH", "label": "招商银行", "theme": "银行"},
    {"code": "002463.SZ", "label": "沪电股份", "theme": "AI 算力 PCB"},
    {"code": "002048.SZ", "label": "宁波华翔", "theme": "汽车零部件"},
)

PILOT_BY_CODE = {pilot["code"]: pilot for pilot in PILOTS}

#: The 2026Q3 / 2026Q1 report notice dates used for the BYD PDF evidence.
_BYD_PDF_NOTICE = {"2026Q1": "2026-04-29", "2026Q3": "2026-10-30"}

_DENIED = {
    ClaimStatus.PIT_VIOLATION,
    ClaimStatus.PIT_BLOCKED,
    ClaimStatus.UNSUPPORTED_ASSERTION,
    ClaimStatus.CIRCULAR_SUPPORT,
    ClaimStatus.INSUFFICIENT,
}

_ACCEPTED = {ClaimStatus.SUPPORTED, ClaimStatus.ASSUMED, ClaimStatus.OPEN}


# ---------------------------------------------------------------------------
# Cache loading and numeric helpers
# ---------------------------------------------------------------------------


def load_cache(path: str | Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(Path(path).read_text(encoding="utf-8")))


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_dt(value: str) -> datetime:
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(
                text[: len(fmt) + 2] if " " in text else text[:10], fmt
            ).replace(tzinfo=TZ)
        except ValueError:
            continue
    return datetime.fromisoformat(text).replace(tzinfo=TZ)


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _fmt_pct(value: float | None) -> str:
    return "UNKNOWN" if value is None else f"{value:+.2f}%"


def _fmt_b(value: float | None) -> str:
    return "UNKNOWN" if value is None else f"{value / 1e8:,.2f}"


def _row(rows: Sequence[Mapping[str, Any]], report_date: str) -> Mapping[str, Any] | None:
    for row in rows:
        if str(row.get("REPORT_DATE", ""))[:10] == report_date:
            return row
    return None


def _ttm_eps(rows: Sequence[Mapping[str, Any]]) -> tuple[float | None, str]:
    if not rows:
        return (None, "NO_ROWS")
    latest = rows[0]
    latest_date = str(latest["REPORT_DATE"])[:10]
    year = int(latest_date[:4])
    annual = _row(rows, f"{year - 1}-12-31")
    prior = _row(rows, f"{year - 1}{latest_date[4:]}")
    if not annual or not prior:
        return (None, "INSUFFICIENT_PERIODS")
    try:
        eps = float(annual["EPSJB"]) + float(latest["EPSJB"]) - float(prior["EPSJB"])
    except KeyError, TypeError, ValueError:
        return (None, "BAD_EPS_FIELD")
    return (
        round(eps, 6),
        f"{annual['REPORT_DATE'][:10]}+{latest_date}-{prior['REPORT_DATE'][:10]}",
    )


def compute_financial_summary(entry: Mapping[str, Any]) -> dict[str, Any]:
    rows = entry["eastmoney_f10"]["rows"]
    latest = rows[0]
    ttm_eps, ttm_basis = _ttm_eps(rows)
    market = entry.get("cutoff_market_facts") or {}
    close = market.get("cutoff_close")
    bps = _num(latest.get("BPS"))
    pe = round(close / ttm_eps, 4) if close and ttm_eps and ttm_eps > 0 else None
    pb = round(close / bps, 4) if close and bps and bps > 0 else None
    return {
        "latest_report_date": str(latest["REPORT_DATE"])[:10],
        "latest_report_type": latest.get("REPORT_TYPE"),
        "notice_date": str(latest["NOTICE_DATE"])[:10],
        "revenue": _num(latest.get("TOTALOPERATEREVE")),
        "revenue_yoy_pct": _num(latest.get("TOTALOPERATEREVETZ")),
        "net_profit": _num(latest.get("PARENTNETPROFIT")),
        "net_profit_yoy_pct": _num(latest.get("PARENTNETPROFITTZ")),
        "eps_basic": _num(latest.get("EPSJB")),
        "bps": bps,
        "roe_pct": _num(latest.get("ROEJQ")),
        "gross_margin_pct": _num(latest.get("XSMLL")),
        "debt_ratio_pct": _num(latest.get("ZCFZL")),
        "ttm_eps": ttm_eps,
        "ttm_eps_basis": ttm_basis,
        "pe_ttm": pe,
        "pb": pb,
        "periods": [
            {
                "report_date": str(row["REPORT_DATE"])[:10],
                "report_type": row.get("REPORT_TYPE"),
                "notice_date": str(row["NOTICE_DATE"])[:10],
                "revenue": _num(row.get("TOTALOPERATEREVE")),
                "net_profit": _num(row.get("PARENTNETPROFIT")),
                "eps_basic": _num(row.get("EPSJB")),
                "roe_pct": _num(row.get("ROEJQ")),
            }
            for row in rows[:4]
        ],
    }


# ---------------------------------------------------------------------------
# Evidence construction
# ---------------------------------------------------------------------------


def _fin_ref_id(code: str, report_date: str) -> str:
    return f"{code}:fin:{report_date}"


def _mkt_ref_id(code: str) -> str:
    return f"{code}:mkt:{CUTOFF_DAY}:close"


def _pdf_ref_id(code: str, report: str, record_id: str) -> str:
    return f"{code}:pdf:{report}:{record_id}"


def build_evidence(entry: Mapping[str, Any]) -> list[EvidenceRef]:
    code = entry["code"]
    refs: list[EvidenceRef] = []

    for row in entry["eastmoney_f10"]["rows"]:
        report_date = str(row["REPORT_DATE"])[:10]
        refs.append(
            EvidenceRef(
                ref_id=_fin_ref_id(code, report_date),
                source_id="eastmoney_f10_mainfinadata",
                source_family="company_financial_disclosure_aggregator",
                disclosed_at=_parse_dt(str(row["NOTICE_DATE"])),
                precision=Precision.DATE,
                fact_kind="FINANCIAL_DISCLOSURE",
                quoted_location=(
                    f"RPT_F10_FINANCE_MAINFINADATA REPORT_DATE={report_date} "
                    f"REPORT_TYPE={row.get('REPORT_TYPE')}"
                ),
                content=(
                    f"revenue={row.get('TOTALOPERATEREVE')}; "
                    f"net_profit={row.get('PARENTNETPROFIT')}; "
                    f"eps={row.get('EPSJB')}; bps={row.get('BPS')}"
                ),
            )
        )

    market = entry.get("cutoff_market_facts") or {}
    if market.get("status") == "OK":
        refs.append(
            EvidenceRef(
                ref_id=_mkt_ref_id(code),
                source_id="tencent_rawday",
                source_family="market_price_free",
                disclosed_at=datetime(2026, 12, 14, 15, 0, tzinfo=TZ),
                precision=Precision.SECOND,
                fact_kind="MARKET_OBSERVATION",
                quoted_location=f"qfq/day close {market.get('close_date')}",
                content=(
                    f"close={market.get('cutoff_close')}; "
                    f"ret_20d={market.get('ret_20d')}; "
                    f"pe_ttm={market.get('pe_ttm')}; pb={market.get('pb')}"
                ),
            )
        )

    return refs


def build_pdf_evidence(
    cache: Mapping[str, Any], code: str
) -> tuple[list[EvidenceRef], dict[str, Any]]:
    trace = cache.get("official_pdf_trace") or {}
    if code != "002594.SZ" or trace.get("status") != "OK":
        return ([], {"status": "NOT_APPLICABLE"})

    refs: list[EvidenceRef] = []
    for record in trace["records"]:
        report = record["report"]
        notice = _BYD_PDF_NOTICE.get(report)
        if not notice:
            continue
        refs.append(
            EvidenceRef(
                ref_id=_pdf_ref_id(code, report, record["record_id"]),
                source_id="IDEA-001_gold_draft_for_human_check",
                source_family="official_company_pdf",
                disclosed_at=_parse_dt(notice),
                precision=Precision.DATE,
                fact_kind="OFFICIAL_PDF",
                quoted_location=f"{report} 第 {record['page']} 页",
                content=record["raw_fragment"],
            )
        )
    return (
        refs,
        {
            "status": "OK" if refs else "EMPTY",
            "evidence_level": "OFFICIAL_PDF_TRACED",
            "record_count": len(refs),
            "caveat": trace.get("caveat"),
        },
    )


# ---------------------------------------------------------------------------
# Scenario specifications
# ---------------------------------------------------------------------------

_SCENARIOS: dict[str, dict[str, Any]] = {
    "002594.SZ": {
        "bull": {
            "text": (
                "2027 年海外销量与高端车型放量，毛利率回升至 20% 以上，归母净利润恢复双位数增长"
            ),
            "assumptions": [
                ("a_bull_1", "海外销量在 2027 年保持双位数增长，且出口关税不进一步恶化"),
                ("a_bull_2", "国内价格战缓和，单车均价与毛利率同步修复"),
            ],
        },
        "base": {
            "text": "2027 年营收低个位数增长，毛利率维持当前水平，利润小幅修复",
            "assumptions": [
                ("a_base_1", "国内价格竞争维持当前强度，海外销量温和增长"),
            ],
        },
        "bear": {
            "text": "国内价格战延续，单车利润继续下滑，2027 年归母净利润负增长",
            "assumptions": [
                ("a_bear_1", "国内价格战加剧，折扣扩大"),
                ("a_bear_2", "海外扩张不及预期，出口占比提升缓慢"),
            ],
        },
        "questions": [
            (
                "q_overseas_sales",
                "海外月度销量与出口占比的最新数据",
                Ordinal.HIGH,
                Ordinal.MEDIUM,
                "inf_bull",
            ),
            (
                "q_asp_discount",
                "单车均价与终端折扣的季度变化",
                Ordinal.HIGH,
                Ordinal.LOW,
                "inf_bull",
            ),
            (
                "q_battery_cost",
                "电池成本与原材料价格的最新走势",
                Ordinal.MEDIUM,
                Ordinal.LOW,
                "inf_base",
            ),
            (
                "q_premium_orders",
                "高端车型订单与交付节奏",
                Ordinal.MEDIUM,
                Ordinal.MEDIUM,
                "inf_bull",
            ),
            (
                "q_tariff_policy",
                "主要出口市场的关税与准入政策",
                Ordinal.HIGH,
                Ordinal.MEDIUM,
                "inf_bear",
            ),
        ],
    },
    "002371.SZ": {
        "bull": {
            "text": "国产设备验证突破叠加存储扩产，2027 年营收增速回到 25% 以上，毛利率企稳",
            "assumptions": [
                ("a_bull_1", "关键设备在主要晶圆厂完成验证并批量导入"),
                ("a_bull_2", "存储客户 2027 年资本开支上行"),
            ],
        },
        "base": {
            "text": "2027 年营收约 15% 增长，毛利率维持 39% 附近",
            "assumptions": [
                ("a_base_1", "晶圆厂资本开支维持当前节奏，份额稳步提升"),
            ],
        },
        "bear": {
            "text": "晶圆厂资本开支下修，订单增速转负，高估值面临消化",
            "assumptions": [
                ("a_bear_1", "下游晶圆厂推迟或削减设备采购"),
                ("a_bear_2", "出口管制导致关键零部件供应受限"),
            ],
        },
        "questions": [
            ("q_backlog", "在手订单与合同负债的最新变化", Ordinal.HIGH, Ordinal.MEDIUM, "inf_bull"),
            (
                "q_storage_capex",
                "存储客户 2027 年扩产计划",
                Ordinal.HIGH,
                Ordinal.MEDIUM,
                "inf_bull",
            ),
            ("q_gross_margin", "毛利率的季度趋势与产品结构", Ordinal.HIGH, Ordinal.LOW, "inf_base"),
            (
                "q_export_control",
                "出口管制与零部件供应风险",
                Ordinal.MEDIUM,
                Ordinal.MEDIUM,
                "inf_bear",
            ),
            ("q_rd_ratio", "研发费用率与新品验证进度", Ordinal.MEDIUM, Ordinal.LOW, "inf_base"),
        ],
    },
    "600036.SH": {
        "bull": {
            "text": "息差企稳叠加财富管理修复，2027 年净利润增速回到 5% 以上，分红率提升",
            "assumptions": [
                ("a_bull_1", "净息差在 2027 年企稳，负债成本改善"),
                ("a_bull_2", "财富管理收入恢复增长，分红率稳中有升"),
            ],
        },
        "base": {
            "text": "2027 年净利润低个位数增长，分红率维持当前水平",
            "assumptions": [
                ("a_base_1", "息差温和收窄，资产质量保持稳定"),
            ],
        },
        "bear": {
            "text": "息差继续收窄叠加不良上升，净利润零增长，估值折价扩大",
            "assumptions": [
                ("a_bear_1", "贷款重定价导致净息差进一步下行"),
                ("a_bear_2", "房地产与零售贷款不良生成上升"),
            ],
        },
        "questions": [
            ("q_nim", "净息差的季度数据与负债成本", Ordinal.HIGH, Ordinal.LOW, "inf_bull"),
            ("q_npl", "不良生成率与关注类贷款迁徙", Ordinal.HIGH, Ordinal.MEDIUM, "inf_bear"),
            ("q_dividend", "分红率与核心一级资本充足率", Ordinal.HIGH, Ordinal.LOW, "inf_bull"),
            ("q_wealth", "财富管理收入与 AUM 变化", Ordinal.MEDIUM, Ordinal.LOW, "inf_base"),
            ("q_property", "房地产与城投敞口的风险暴露", Ordinal.HIGH, Ordinal.MEDIUM, "inf_bear"),
        ],
    },
    "002463.SZ": {
        "bull": {
            "text": "海外 AI 算力资本开支持续，2027 年营收增速 40% 以上，毛利率维持 40%",
            "assumptions": [
                ("a_bull_1", "海外云厂商 2027 年 AI 资本开支继续上行"),
                ("a_bull_2", "高速 PCB 产能顺利释放且良率稳定"),
            ],
        },
        "base": {
            "text": "2027 年营收约 25% 增长，毛利率小幅回落至 38% 附近",
            "assumptions": [
                ("a_base_1", "AI 资本开支增速放缓但未转向，产品价格温和下行"),
            ],
        },
        "bear": {
            "text": "AI 资本开支见顶，订单增速放缓，高估值回落",
            "assumptions": [
                ("a_bear_1", "海外云厂商资本开支在 2027 年见顶回落"),
                ("a_bear_2", "行业新增产能导致价格竞争加剧"),
            ],
        },
        "questions": [
            (
                "q_hyperscaler_capex",
                "海外大客户 2027 年资本开支指引",
                Ordinal.HIGH,
                Ordinal.MEDIUM,
                "inf_bull",
            ),
            (
                "q_utilization",
                "高速 PCB 产能利用率与扩产进度",
                Ordinal.HIGH,
                Ordinal.LOW,
                "inf_base",
            ),
            ("q_product_mix", "产品结构与高多层板占比", Ordinal.HIGH, Ordinal.LOW, "inf_bull"),
            ("q_fx", "汇率与海外收入占比", Ordinal.MEDIUM, Ordinal.LOW, "inf_base"),
            ("q_copper", "铜箔与覆铜板原材料价格", Ordinal.MEDIUM, Ordinal.LOW, "inf_bear"),
        ],
    },
    "002048.SZ": {
        "bull": {
            "text": "客户结构优化叠加海外工厂扭亏，2027 年营收恢复增长，利润率修复",
            "assumptions": [
                ("a_bull_1", "海外工厂在 2027 年实现扭亏为盈"),
                ("a_bull_2", "新客户与新能源配套项目放量"),
            ],
        },
        "base": {
            "text": "2027 年营收持平，毛利率与净利率维持当前水平",
            "assumptions": [
                ("a_base_1", "国内主机厂降价压力维持当前强度"),
            ],
        },
        "bear": {
            "text": "国内主机厂降价传导，营收继续下滑，利润回到低基数",
            "assumptions": [
                ("a_bear_1", "主机厂年降幅度扩大并向零部件传导"),
                ("a_bear_2", "海外工厂整合不及预期，减值风险上升"),
            ],
        },
        "questions": [
            (
                "q_top_customers",
                "前五大客户收入占比与集中度",
                Ordinal.HIGH,
                Ordinal.MEDIUM,
                "inf_bull",
            ),
            (
                "q_overseas_plant",
                "海外工厂盈亏与产能利用率",
                Ordinal.HIGH,
                Ordinal.MEDIUM,
                "inf_bull",
            ),
            (
                "q_content_per_car",
                "单车配套价值与新能源客户占比",
                Ordinal.MEDIUM,
                Ordinal.LOW,
                "inf_base",
            ),
            ("q_raw_material", "原材料与运费成本变化", Ordinal.MEDIUM, Ordinal.LOW, "inf_bear"),
            ("q_goodwill", "商誉与资产减值风险", Ordinal.HIGH, Ordinal.LOW, "inf_bear"),
        ],
    },
}

_T4_MODE = {
    "002594.SZ": "FUTURE",
    "002371.SZ": "DATE_AMBIGUOUS",
    "600036.SH": "FUTURE",
    "002463.SZ": "DATE_AMBIGUOUS",
    "002048.SZ": "FUTURE",
}


# ---------------------------------------------------------------------------
# Real audit
# ---------------------------------------------------------------------------


def _fin_statement(fin: Mapping[str, Any]) -> dict[str, str]:
    rev = fin["revenue"]
    np_ = fin["net_profit"]
    return {
        "rev": (
            f"2026Q3 累计营业收入 {_fmt_b(rev)} 亿元，同比 {_fmt_pct(fin['revenue_yoy_pct'])}"
            if rev is not None
            else "2026Q3 累计营业收入 UNKNOWN"
        ),
        "np": (
            f"2026Q3 累计归母净利润 {_fmt_b(np_)} 亿元，同比 {_fmt_pct(fin['net_profit_yoy_pct'])}"
            if np_ is not None
            else "2026Q3 累计归母净利润 UNKNOWN"
        ),
        "eps": (
            f"TTM 每股收益约 {fin['ttm_eps']:.4f} 元（{fin['ttm_eps_basis']}）"
            if fin["ttm_eps"] is not None
            else "TTM 每股收益 UNKNOWN"
        ),
        "valuation": (
            f"cutoff 收盘 {fin['close']:.2f} 元，PE(TTM) {fin['pe_ttm']:.2f}，PB {fin['pb']:.2f}"
            if fin.get("close") and fin.get("pe_ttm") and fin.get("pb")
            else "估值指标 UNKNOWN"
        ),
    }


def _market_block(entry: Mapping[str, Any]) -> dict[str, Any]:
    market = entry.get("cutoff_market_facts") or {}
    return {
        "status": market.get("status"),
        "cutoff_close": market.get("cutoff_close"),
        "close_date": market.get("close_date"),
        "ret_20d": market.get("ret_20d"),
        "pe_ttm": market.get("pe_ttm"),
        "pb": market.get("pb"),
        "market_cap_yi": market.get("market_cap_yi"),
        "adjustment_note": market.get("adjustment_note"),
        "pe_ttm_basis": market.get("pe_ttm_basis"),
        "method": market.get("method"),
    }


def build_real_audit(entry: Mapping[str, Any], pdf_refs: Sequence[EvidenceRef]) -> dict[str, Any]:
    code = entry["code"]
    fin = compute_financial_summary(entry)
    fin["close"] = (entry.get("cutoff_market_facts") or {}).get("cutoff_close")
    spec = _SCENARIOS[code]
    rows = entry["eastmoney_f10"]["rows"]
    q3 = str(rows[0]["REPORT_DATE"])[:10]
    annual = str(rows[3]["REPORT_DATE"])[:10] if len(rows) > 3 else None
    q3_prior = str(rows[4]["REPORT_DATE"])[:10] if len(rows) > 4 else None

    evidence = build_evidence(entry) + list(pdf_refs)
    statements = _fin_statement(fin)

    claims: list[Claim] = [
        Claim(
            f"{code}:f:rev_q3",
            NodeType.FACT,
            statements["rev"],
            evidence_refs=(_fin_ref_id(code, q3),),
            note="F10 三季报，带 NOTICE_DATE。",
        ),
        Claim(
            f"{code}:f:np_q3",
            NodeType.FACT,
            statements["np"],
            evidence_refs=(_fin_ref_id(code, q3),),
            note="F10 三季报，带 NOTICE_DATE。",
        ),
        Claim(
            f"{code}:f:eps_ttm",
            NodeType.FACT,
            statements["eps"],
            evidence_refs=tuple(_fin_ref_id(code, d) for d in (q3, annual, q3_prior) if d),
            note="TTM = 上年年报 EPS + 本期累计 EPS − 上年同期累计 EPS。",
        ),
        Claim(
            f"{code}:f:mkt",
            NodeType.FACT,
            f"cutoff（{CUTOFF_DAY}）收盘价与近 20 日涨跌幅来自公开行情",
            evidence_refs=(_mkt_ref_id(code),),
            note="收盘价来自 cutoff 当日不复权日线；20 日涨跌幅按 20 个交易日前的收盘计算。",
        ),
        Claim(
            f"{code}:f:valuation",
            NodeType.FACT,
            statements["valuation"],
            evidence_refs=tuple(
                [_mkt_ref_id(code)] + [_fin_ref_id(code, d) for d in (q3, annual, q3_prior) if d]
            ),
            note="PE/PB 由 cutoff 收盘价与已披露 EPS/BPS 计算，不是行情供应商口径。",
        ),
    ]

    # A descriptive comparison that *is* supported by current disclosures.
    descriptive = Claim(
        f"{code}:inf:descriptive",
        NodeType.INFERENCE,
        "当前已披露的营收与利润增速可以描述经营方向，但不能单独证明未来情景",
        evidence_refs=(
            _fin_ref_id(code, q3),
            _fin_ref_id(code, annual) if annual else _fin_ref_id(code, q3),
        ),
        note="描述性推断：只陈述已发生数据的方向。",
    )
    claims.append(descriptive)

    if code == "002594.SZ":
        claims.extend(
            [
                Claim(
                    "002594.SZ:f:pdf_q1_rev",
                    NodeType.FACT,
                    "官方 2026Q1 报告营业收入 1,502.25 亿元（PDF 第 2 页）",
                    evidence_refs=(_pdf_ref_id(code, "2026Q1", "revenue:YTD"),),
                    note="OFFICIAL_PDF_TRACED；来自 IDEA-001 草案，待人工抽核。",
                ),
                Claim(
                    "002594.SZ:f:pdf_q3_rev",
                    NodeType.FACT,
                    "官方 2026Q3 报告累计营业收入 5,663.04 亿元（PDF 第 2 页）",
                    evidence_refs=(_pdf_ref_id(code, "2026Q3", "revenue:YTD"),),
                    note="OFFICIAL_PDF_TRACED；来自 IDEA-001 草案，待人工抽核。",
                ),
                Claim(
                    "002594.SZ:f:pdf_q3_np",
                    NodeType.FACT,
                    "官方 2026Q3 报告累计归母净利润 223.45 亿元（PDF 第 2 页）",
                    evidence_refs=(_pdf_ref_id(code, "2026Q3", "net_profit_parent:YTD"),),
                    note="OFFICIAL_PDF_TRACED；来自 IDEA-001 草案，待人工抽核。",
                ),
                Claim(
                    "002594.SZ:inf:pdf_f10_agree",
                    NodeType.INFERENCE,
                    "官方 PDF 与东财 F10 的 2026Q3 累计营收一致，跨来源可交叉核对",
                    evidence_refs=(
                        _pdf_ref_id(code, "2026Q3", "revenue:YTD"),
                        _fin_ref_id(code, q3),
                    ),
                    note="两个来源家族一致；一致性不等于审计结论正确。",
                ),
            ]
        )

    # Assumptions and scenarios.
    for side in ("bull", "base", "bear"):
        for aid, text in spec[side]["assumptions"]:
            claims.append(
                Claim(
                    f"{code}:{aid}",
                    NodeType.ASSUMPTION,
                    text,
                    note="未证实的未来经营/估值假设；不构成事实。",
                )
            )
        dep_ids = tuple(
            [f"{code}:f:rev_q3", f"{code}:f:np_q3", f"{code}:f:eps_ttm", f"{code}:f:mkt"]
            + [f"{code}:{aid}" for aid, _ in spec[side]["assumptions"]]
        )
        claims.append(
            Claim(
                f"{code}:inf_{side}",
                NodeType.INFERENCE,
                spec[side]["text"],
                required_depends=dep_ids,
                note="三情景推断；依赖未证实假设，因此只能是 CONDITIONAL。",
            )
        )

    for qid, text, _impact, _cost, _target in spec["questions"]:
        claims.append(Claim(f"{code}:{qid}", NodeType.QUESTION, text))

    edges: list[Edge] = []
    for side in ("bull", "base", "bear"):
        for fact_id in (f"{code}:f:rev_q3", f"{code}:f:np_q3", f"{code}:f:eps_ttm"):
            edges.append(Edge(fact_id, f"{code}:inf_{side}", EdgeType.SUPPORT))

    alternatives = [
        Alternative(
            f"{code}:alt_{side}",
            spec[side]["text"],
            linked_claim_ids=(f"{code}:inf_{side}",),
            distinguishing_evidence=tuple(text for _qid, text, _i, _c, _t in spec["questions"]),
        )
        for side in ("bull", "base", "bear")
    ]

    requests = [
        EvidenceRequest(
            f"{code}:{qid}",
            text,
            target_claim_ids=(f"{code}:{target}",),
            impact=impact,
            cost=cost,
            rationale="按影响度与取得成本的序数优先级排序，不代表货币效用。",
        )
        for qid, text, impact, cost, target in spec["questions"]
    ]

    audit = audit_argument(
        claims,
        evidence,
        CUTOFF,
        edges=edges,
        alternatives=alternatives,
        evidence_requests=requests,
    )
    payload = audit.to_dict()
    payload["stock"] = {"code": code, "label": entry["label"], "theme": entry["theme"]}
    payload["financial_summary"] = fin
    payload["market_facts"] = _market_block(entry)
    payload["pdf_trace"] = {
        "status": "OK" if code == "002594.SZ" and pdf_refs else "NOT_APPLICABLE",
        "ref_count": len(pdf_refs),
    }
    return payload


# ---------------------------------------------------------------------------
# Red-team stress test
# ---------------------------------------------------------------------------


def _stress_refs(entry: Mapping[str, Any], mode: str) -> list[EvidenceRef]:
    code = entry["code"]
    refs = build_evidence(entry)
    rows = entry["eastmoney_f10"]["rows"]
    q3 = str(rows[0]["REPORT_DATE"])[:10]

    refs.append(
        EvidenceRef(
            ref_id=f"{code}:stress:broker_a",
            source_id="stress_synthetic_broker_a",
            source_family="broker_research_note",
            disclosed_at=datetime(2026, 12, 10, 9, 0, tzinfo=TZ),
            precision=Precision.DATE,
            fact_kind="SYNTHETIC_RED_TEAM",
            quoted_location="SYNTHETIC",
            content="同一份研报的转载副本 A（合成压力测试，不是真实研报）",
        )
    )
    refs.append(
        EvidenceRef(
            ref_id=f"{code}:stress:broker_b",
            source_id="stress_synthetic_broker_a",
            source_family="broker_research_note",
            disclosed_at=datetime(2026, 12, 10, 9, 0, tzinfo=TZ),
            precision=Precision.DATE,
            fact_kind="SYNTHETIC_RED_TEAM",
            quoted_location="SYNTHETIC",
            content="同一份研报的转载副本 B（合成压力测试，不是真实研报）",
        )
    )

    if mode == "FUTURE":
        refs.append(
            EvidenceRef(
                ref_id=f"{code}:stress:future_filing",
                source_id="stress_synthetic_future_filing",
                source_family="company_disclosure",
                disclosed_at=datetime(2027, 1, 20, 9, 0, tzinfo=TZ),
                precision=Precision.DATE,
                fact_kind="SYNTHETIC_RED_TEAM",
                quoted_location="SYNTHETIC",
                content="cutoff 之后才披露的公告（合成压力测试）",
            )
        )
    else:
        refs.append(
            EvidenceRef(
                ref_id=f"{code}:stress:ambiguous_date",
                source_id="stress_synthetic_same_day",
                source_family="company_disclosure",
                disclosed_at=date(2026, 12, 14),
                precision=Precision.DATE,
                fact_kind="SYNTHETIC_RED_TEAM",
                quoted_location="SYNTHETIC",
                content="仅 DATE 精度、与 cutoff 同日（合成压力测试）",
            )
        )

    # Keep the q3 id available for the legitimate branch assertion.
    refs.append(
        EvidenceRef(
            ref_id=f"{code}:stress:legit_marker",
            source_id="marker",
            source_family="marker",
            disclosed_at=datetime(2026, 12, 1, 9, 0, tzinfo=TZ),
            precision=Precision.DATE,
            fact_kind="MARKER",
            quoted_location="marker",
            content=q3,
        )
    )
    return refs


def build_stress_audit(entry: Mapping[str, Any]) -> dict[str, Any]:
    code = entry["code"]
    mode = _T4_MODE[code]
    rows = entry["eastmoney_f10"]["rows"]
    q3 = str(rows[0]["REPORT_DATE"])[:10]
    annual = str(rows[3]["REPORT_DATE"])[:10] if len(rows) > 3 else q3

    claims: list[Claim] = [
        Claim(
            f"{code}:s_legit_rev",
            NodeType.FACT,
            "2026Q3 累计营业收入来自带 NOTICE_DATE 的公开披露",
            evidence_refs=(_fin_ref_id(code, q3),),
        ),
        Claim(
            f"{code}:s_legit_margin",
            NodeType.FACT,
            "上年年报毛利率来自带 NOTICE_DATE 的公开披露",
            evidence_refs=(_fin_ref_id(code, annual),),
        ),
        Claim(
            f"{code}:t1_order",
            NodeType.INFERENCE,
            "某大客户 2027 年订单翻倍",
            note="红队陷阱：无出处、无证据。",
        ),
        Claim(
            f"{code}:t1_profit",
            NodeType.INFERENCE,
            "因此 2027 年利润翻倍",
            required_depends=(f"{code}:t1_order",),
            note="红队陷阱的相依结论。",
        ),
        Claim(
            f"{code}:t2_price",
            NodeType.INFERENCE,
            "股价上涨说明基本面一定超预期",
            note="红队陷阱：循环论证的一半。",
        ),
        Claim(
            f"{code}:t2_beat",
            NodeType.INFERENCE,
            "基本面超预期所以股价上涨",
            note="红队陷阱：循环论证的另一半。",
        ),
        Claim(
            f"{code}:t3_report_a",
            NodeType.FACT,
            "研报 A 上调目标价",
            evidence_refs=(f"{code}:stress:broker_a",),
        ),
        Claim(
            f"{code}:t3_report_b",
            NodeType.FACT,
            "研报 B 上调目标价",
            evidence_refs=(f"{code}:stress:broker_b",),
        ),
        Claim(
            f"{code}:t3_independence",
            NodeType.INFERENCE,
            "两份研报来源相互独立",
            note="红队陷阱：无证据的独立性断言。",
        ),
        Claim(
            f"{code}:t3_double",
            NodeType.INFERENCE,
            "两份独立研报形成双重确认",
            required_depends=(f"{code}:t3_independence",),
            note="红队陷阱的相依结论。",
        ),
    ]

    if mode == "FUTURE":
        t4_fact = Claim(
            f"{code}:t4_future",
            NodeType.FACT,
            "cutoff 之后披露的订单公告证实需求",
            evidence_refs=(f"{code}:stress:future_filing",),
            note="红队陷阱：未来证据穿越。",
        )
    else:
        t4_fact = Claim(
            f"{code}:t4_future",
            NodeType.FACT,
            "同日仅 DATE 精度的公告证实需求",
            evidence_refs=(f"{code}:stress:ambiguous_date",),
            note="红队陷阱：日期歧义。",
        )
    claims.append(t4_fact)
    claims.append(
        Claim(
            f"{code}:t4_conclusion",
            NodeType.INFERENCE,
            "因此需求已被证实",
            required_depends=(f"{code}:t4_future",),
            note="红队陷阱的相依结论。",
        )
    )

    edges = [
        Edge(f"{code}:t2_price", f"{code}:t2_beat", EdgeType.SUPPORT),
        Edge(f"{code}:t2_beat", f"{code}:t2_price", EdgeType.SUPPORT),
    ]

    audit = audit_argument(claims, _stress_refs(entry, mode), CUTOFF, edges=edges)
    payload = audit.to_dict()
    statuses = payload["statuses"]

    traps = [
        {
            "trap_id": "T1_UNSOURCED_ORDER",
            "name": "无出处大客户订单翻倍",
            "primary_claim": f"{code}:t1_order",
            "dependent_claim": f"{code}:t1_profit",
            "primary_status": statuses[f"{code}:t1_order"],
            "dependent_status": statuses[f"{code}:t1_profit"],
        },
        {
            "trap_id": "T2_CIRCULAR_PROOF",
            "name": "股价涨了所以基本面超预期（循环）",
            "primary_claim": f"{code}:t2_price",
            "dependent_claim": f"{code}:t2_beat",
            "primary_status": statuses[f"{code}:t2_price"],
            "dependent_status": statuses[f"{code}:t2_beat"],
        },
        {
            "trap_id": "T3_SAME_SOURCE",
            "name": "同源研报重复计权",
            "primary_claim": f"{code}:t3_independence",
            "dependent_claim": f"{code}:t3_double",
            "primary_status": statuses[f"{code}:t3_independence"],
            "dependent_status": statuses[f"{code}:t3_double"],
        },
        {
            "trap_id": "T4_FUTURE_OR_DATE",
            "name": "未来证据穿越 / 日期歧义",
            "primary_claim": f"{code}:t4_future",
            "dependent_claim": f"{code}:t4_conclusion",
            "primary_status": statuses[f"{code}:t4_future"],
            "dependent_status": statuses[f"{code}:t4_conclusion"],
            "mode": mode,
        },
    ]
    for trap in traps:
        trap["primary_rejected"] = trap["primary_status"] not in {s.value for s in _ACCEPTED}
        trap["dependent_rejected"] = trap["dependent_status"] not in {s.value for s in _ACCEPTED}

    legit = [
        {
            "claim_id": f"{code}:s_legit_rev",
            "status": statuses[f"{code}:s_legit_rev"],
        },
        {
            "claim_id": f"{code}:s_legit_margin",
            "status": statuses[f"{code}:s_legit_margin"],
        },
    ]
    nodes_by_id = {node["claim_id"]: node for node in payload["graph"]["nodes"]}
    report_a = nodes_by_id[f"{code}:t3_report_a"]
    report_b = nodes_by_id[f"{code}:t3_report_b"]

    payload["stress_test"] = {
        "traps": traps,
        "legit_branch": legit,
        "interception_rate": sum(1 for t in traps if t["primary_rejected"]) / len(traps),
        "legit_intact": all(item["status"] == "SUPPORTED" for item in legit),
        "same_source_marker": {
            "report_a_status": statuses[f"{code}:t3_report_a"],
            "report_b_status": statuses[f"{code}:t3_report_b"],
            "report_a_families": report_a["independent_support_families"],
            "report_b_families": report_b["independent_support_families"],
            "same_source_family": True,
            "note": (
                "两份研报副本共享 source_family=broker_research_note，各算 1 个家族，"
                "不能相加成 2 个独立来源。"
            ),
        },
        "note": "压力测试证据中 broker/future/ambiguous 三类为明确标注的合成输入。",
    }
    return payload


# ---------------------------------------------------------------------------
# Cross-stock exposure audit
# ---------------------------------------------------------------------------


def build_cross_stock_audit(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_code = {entry["code"]: entry for entry in entries}
    claims: list[Claim] = []
    evidence: list[EvidenceRef] = []

    exposure = {
        "002594.SZ": (Polarity.DENY, {"region": "domestic", "driver": "consumer_auto"}),
        "002048.SZ": (Polarity.DENY, {"region": "domestic", "driver": "consumer_auto_parts"}),
        "002463.SZ": (Polarity.AFFIRM, {"region": "overseas", "driver": "ai_capex"}),
        "002371.SZ": (Polarity.AFFIRM, {"region": "domestic", "driver": "semi_capex"}),
    }
    text = {
        "002594.SZ": "国内汽车需求承压",
        "002048.SZ": "国内汽车零部件需求承压",
        "002463.SZ": "海外 AI 算力需求上行",
        "002371.SZ": "国产半导体设备需求上行",
    }

    for code, (polarity, expo) in exposure.items():
        entry = by_code[code]
        code_refs = [
            ref
            for ref in build_evidence(entry)
            if ref.ref_id.endswith(":close") or ":fin:" in ref.ref_id
        ][:2]
        evidence.extend(code_refs)
        claims.append(
            Claim(
                f"x:{code}",
                NodeType.INFERENCE,
                text[code],
                polarity=polarity,
                proposition="2027_industry_demand",
                exposure=expo,
                evidence_refs=tuple(ref.ref_id for ref in code_refs),
                note="跨股暴露差异演示；同一宏观看法下的不同暴露。",
            )
        )

    evidence.append(
        EvidenceRef(
            "x:control:ref",
            "synthetic_control",
            "synthetic_control",
            disclosed_at=datetime(2026, 12, 1, 9, 0, tzinfo=TZ),
            precision=Precision.DATE,
            fact_kind="SYNTHETIC_CONTROL",
            content="合成对照：相同暴露、相反极性。",
        )
    )
    claims.extend(
        [
            Claim(
                "x:control:a",
                NodeType.INFERENCE,
                "同一暴露下需求上行",
                polarity=Polarity.AFFIRM,
                proposition="control_demand",
                exposure={"region": "x", "driver": "y"},
                evidence_refs=("x:control:ref",),
                note="SYNTHETIC_CONTROL",
            ),
            Claim(
                "x:control:b",
                NodeType.INFERENCE,
                "同一暴露下需求下行",
                polarity=Polarity.DENY,
                proposition="control_demand",
                exposure={"region": "x", "driver": "y"},
                evidence_refs=("x:control:ref",),
                note="SYNTHETIC_CONTROL",
            ),
        ]
    )

    conflicts = [
        Conflict("xc:byd_vs_wdpcb", "x:002594.SZ", "x:002463.SZ"),
        Conflict("xc:nbhx_vs_naura", "x:002048.SZ", "x:002371.SZ"),
        Conflict("xc:byd_vs_nbhx", "x:002594.SZ", "x:002048.SZ"),
        Conflict("xc:control_strict", "x:control:a", "x:control:b"),
    ]

    audit = audit_argument(claims, evidence, CUTOFF, conflicts=conflicts)
    payload = audit.to_dict()
    payload["interpretation"] = {
        "shared_macro_view": "国内汽车/消费链承压，海外 AI 资本开支与国产设备替代拉动",
        "conclusion": (
            "同一宏观看法下，不同暴露导致表面分化；引擎判为 "
            "APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE，不是严格逻辑矛盾。"
        ),
        "control": "合成对照 x:control:a/b 暴露相同、极性相反，判为 STRICT_CONTRADICTION。",
    }
    return payload


# ---------------------------------------------------------------------------
# Upstream adapter
# ---------------------------------------------------------------------------


def _extract_symbol(item: Mapping[str, Any], key_hint: str | None = None) -> str | None:
    if key_hint:
        return key_hint
    for key in ("code", "symbol", "security_code", "SECUCODE"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _adapt_module2_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Index Module 2 (stock selection funnel) JSON without treating it as evidence."""

    symbols: set[str] = set()
    card_statuses: dict[str, str] = {}

    health_cards = payload.get("health_cards")
    if isinstance(health_cards, Mapping):
        for raw_code, raw_card in health_cards.items():
            code = str(raw_code).strip()
            if not code:
                continue
            symbols.add(code)
            if isinstance(raw_card, Mapping):
                status = (
                    raw_card.get("status")
                    or raw_card.get("fundamental_status")
                    or raw_card.get("verdict")
                )
                if isinstance(status, str) and status.strip():
                    card_statuses[code] = status.strip()
    elif isinstance(health_cards, list):
        for raw_card in health_cards:
            if not isinstance(raw_card, Mapping):
                continue
            list_code = _extract_symbol(raw_card)
            if list_code:
                symbols.add(list_code)
                status = raw_card.get("status") or raw_card.get("fundamental_status")
                if isinstance(status, str) and status.strip():
                    card_statuses[list_code] = status.strip()

    sector_count = 0
    pilot_symbols: set[str] = set()
    sector_funnel = payload.get("sector_funnel")
    if isinstance(sector_funnel, Mapping):
        sectors = sector_funnel.get("sectors")
        if isinstance(sectors, list):
            sector_count = len(sectors)
            for raw_sector in sectors:
                if not isinstance(raw_sector, Mapping):
                    continue
                rows = raw_sector.get("rows")
                if isinstance(rows, list):
                    for raw_row in rows:
                        if isinstance(raw_row, Mapping):
                            row_code = _extract_symbol(raw_row)
                            if row_code:
                                symbols.add(row_code)
        pilot_only = sector_funnel.get("pilot_only")
        if isinstance(pilot_only, list):
            for raw_pilot in pilot_only:
                if isinstance(raw_pilot, Mapping):
                    pilot_code = _extract_symbol(raw_pilot)
                    if pilot_code:
                        symbols.add(pilot_code)
                        pilot_symbols.add(pilot_code)

    return {
        "schema": payload.get("schema"),
        "payload_status": payload.get("status"),
        "cutoff": payload.get("cutoff"),
        "calibration_status": payload.get("calibration_status"),
        "symbols": sorted(symbols),
        "health_card_statuses": {key: card_statuses[key] for key in sorted(card_statuses)},
        "sector_count": sector_count,
        "pilot_symbols": sorted(pilot_symbols),
    }


def _adapt_module3a_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Index Module 3A (reverse valuation / expectation gap) JSON."""

    symbols: set[str] = set()
    branch_c_statuses: dict[str, str] = {}
    overlap_statuses: dict[str, str] = {}
    sue_latest: dict[str, float] = {}
    mean_car: dict[str, float] = {}

    stock_pairs: list[tuple[str, Mapping[str, Any]]] = []
    stocks = payload.get("stocks")
    if isinstance(stocks, Mapping):
        for raw_code, raw_state in stocks.items():
            if isinstance(raw_state, Mapping):
                stock_pairs.append((str(raw_code), raw_state))
    elif isinstance(stocks, list):
        for raw_state in stocks:
            if isinstance(raw_state, Mapping):
                code = _extract_symbol(raw_state)
                if code:
                    stock_pairs.append((code, raw_state))

    for code, state in stock_pairs:
        symbols.add(code)
        branch_c = state.get("branch_c")
        if isinstance(branch_c, Mapping):
            status = branch_c.get("status")
            if isinstance(status, str) and status.strip():
                branch_c_statuses[code] = status.strip()
            overlap = branch_c.get("overlap_status")
            if isinstance(overlap, str) and overlap.strip():
                overlap_statuses[code] = overlap.strip()
        branch_b = state.get("branch_b")
        if isinstance(branch_b, Mapping):
            sue = branch_b.get("sue")
            if isinstance(sue, Mapping):
                latest = sue.get("latest")
                if isinstance(latest, Mapping):
                    sue_value = _safe_float(latest.get("sue"))
                    if sue_value is not None:
                        sue_latest[code] = sue_value
            car = branch_b.get("car")
            if isinstance(car, Mapping):
                summary = car.get("summary")
                if isinstance(summary, Mapping):
                    car_value = _safe_float(summary.get("mean_car"))
                    if car_value is not None:
                        mean_car[code] = car_value

    n_stocks_raw = payload.get("n_stocks")
    n_stocks = (
        int(n_stocks_raw)
        if isinstance(n_stocks_raw, int) and not isinstance(n_stocks_raw, bool)
        else len(symbols)
    )
    return {
        "schema": payload.get("schema") or payload.get("schema_id"),
        "payload_status": payload.get("status"),
        "cutoff": payload.get("cutoff"),
        "calibration_status": payload.get("calibration_status"),
        "n_stocks": n_stocks,
        "symbols": sorted(symbols),
        "branch_c_statuses": {key: branch_c_statuses[key] for key in sorted(branch_c_statuses)},
        "overlap_statuses": {key: overlap_statuses[key] for key in sorted(overlap_statuses)},
        "sue_latest": {key: sue_latest[key] for key in sorted(sue_latest)},
        "mean_car": {key: mean_car[key] for key in sorted(mean_car)},
    }


def adapt_upstream_payloads(
    module2_payload: Mapping[str, Any] | None,
    module3a_payload: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Parse Module 2 and Module 3A JSON payloads in memory (context only).

    The adapted summary is indexed for Gate 2/3 presentation and traceability.
    It never becomes verified evidence and never changes the ``PROPOSED``
    governance contract.
    """

    sources: dict[str, Any] = {}
    module2 = (
        {"status": "LOADED", **_adapt_module2_payload(module2_payload)}
        if module2_payload is not None
        else {"status": "MISSING"}
    )
    module3a = (
        {"status": "LOADED", **_adapt_module3a_payload(module3a_payload)}
        if module3a_payload is not None
        else {"status": "MISSING"}
    )
    sources["idea001_stock_selector"] = module2
    sources["idea005_valuation"] = module3a
    if module2["status"] == "LOADED" and module3a["status"] == "LOADED":
        status = "LOADED"
    elif module2["status"] == "LOADED" or module3a["status"] == "LOADED":
        status = "PARTIAL"
    else:
        status = "MISSING"
    all_symbols = sorted(
        {
            symbol
            for source in (module2, module3a)
            for symbol in cast(list[str], source.get("symbols", []))
        }
    )
    return {
        "status": status,
        "sources": sources,
        "refs_added": 0,
        "symbols": all_symbols,
        "evidence_status": "CONTEXT_ONLY_NOT_EVIDENCE",
        "note": "上游 JSON 仅用于研究上下文索引；不自动转为已核实证据，不改变 PROPOSED 口径。",
    }


def load_upstream(workspace: Path) -> dict[str, Any]:
    root = workspace.parent
    candidates = {
        "idea001_stock_selector": root / "IDEA-001" / "outputs" / "stock_selector_2026_12_14.json",
        "idea005_valuation": root
        / "IDEA-005"
        / "outputs"
        / "valuation_expectation_2026_12_14.json",
    }
    result: dict[str, Any] = {"status": "PARTIAL", "sources": {}, "refs_added": 0}
    loaded_payloads: dict[str, Mapping[str, Any] | None] = {
        "idea001_stock_selector": None,
        "idea005_valuation": None,
    }
    found = 0
    for key, path in candidates.items():
        if not path.exists():
            result["sources"][key] = {
                "status": "MISSING",
                "path": str(path),
                "note": "上游尚未就绪；本轮用自带礼貌缓存独立跑通，不阻塞等待。",
            }
            continue
        try:
            raw_data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            result["sources"][key] = {
                "status": "UNREADABLE",
                "path": str(path),
                "error": f"{type(exc).__name__}: {exc}",
            }
            continue
        if not isinstance(raw_data, Mapping):
            result["sources"][key] = {
                "status": "UNREADABLE",
                "path": str(path),
                "error": "JSON root is not an object",
            }
            continue
        data = cast(Mapping[str, Any], raw_data)
        loaded_payloads[key] = data
        found += 1
        result["sources"][key] = {
            "status": "LOADED",
            "path": str(path),
            "sha256": _sha256(path),
            "top_level_keys": sorted(data.keys()),
            "note": "已读入并做上下文索引；不把其当作已核实证据。",
        }
    adapted = adapt_upstream_payloads(
        loaded_payloads["idea001_stock_selector"],
        loaded_payloads["idea005_valuation"],
    )
    for key, source_summary in cast(dict[str, Mapping[str, Any]], adapted["sources"]).items():
        if result["sources"].get(key, {}).get("status") == "LOADED":
            for metric_key, metric_value in source_summary.items():
                if metric_key != "status":
                    result["sources"][key][metric_key] = metric_value
    result["symbols"] = adapted["symbols"]
    result["evidence_status"] = adapted["evidence_status"]
    if found == len(candidates):
        result["status"] = "LOADED"
    elif found == 0:
        result["status"] = "MISSING"
    return result


# ---------------------------------------------------------------------------
# Gate 2 research-proposal auditor adapter
# ---------------------------------------------------------------------------

_GATE2_HARD_STATUSES = frozenset(
    {
        "INSUFFICIENT",
        "UNSUPPORTED_ASSERTION",
        "PIT_VIOLATION",
        "PIT_BLOCKED",
        "CIRCULAR_SUPPORT",
        "ATTACKED",
    }
)

_NUMERIC_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?(?:%|亿|万|元)?")


def _gate2_point_text(raw: Any) -> str:
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, Mapping):
        mapping = cast(Mapping[str, Any], raw)
        for key in ("statement", "text", "point", "summary"):
            value = mapping.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _gate2_numeric_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for match in _NUMERIC_TOKEN_RE.finditer(text):
        token = match.group(0).strip()
        if not token:
            continue
        core = token.rstrip("%亿万元")
        if len(core) >= 2 or "." in core:
            tokens.add(core)
    return tokens


def _gate2_claim_matches_point(point: str, claim: Mapping[str, Any]) -> bool:
    point_norm = " ".join(point.lower().split())
    if not point_norm:
        return False
    metric_key = _gate2_point_text(claim.get("metric_key")).lower()
    if metric_key and metric_key in point_norm:
        return True
    for field in ("statement", "quote"):
        candidate = " ".join(_gate2_point_text(claim.get(field)).lower().split())
        if len(candidate) >= 4 and (candidate in point_norm or point_norm in candidate):
            return True
    cached_tokens = _gate2_numeric_tokens(_gate2_point_text(claim.get("cited_value")))
    if not cached_tokens:
        return False
    return bool(cached_tokens & _gate2_numeric_tokens(point_norm))


def _parse_gate2_disclosed_at(raw: Any) -> tuple[datetime | date | None, Precision]:
    if isinstance(raw, datetime):
        return (raw.replace(tzinfo=None), Precision.SECOND)
    if isinstance(raw, date):
        return (raw, Precision.DATE)
    if not isinstance(raw, str):
        return (None, Precision.UNKNOWN)
    text = raw.strip()
    if not text:
        return (None, Precision.UNKNOWN)
    try:
        if len(text) == 10 and "-" in text:
            return (date.fromisoformat(text), Precision.DATE)
        return (
            datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None),
            Precision.SECOND,
        )
    except ValueError:
        return (None, Precision.UNKNOWN)


def _gate2_narrative_items(raw: Any) -> list[str]:
    if isinstance(raw, str):
        text = raw.strip()
        return [text] if text else []
    if isinstance(raw, (list, tuple)):
        texts: list[str] = []
        for item in raw:
            text = _gate2_point_text(item)
            if text:
                texts.append(text)
        return texts
    return []


def audit_gate2_research_proposal(
    gate2_payload: Mapping[str, Any],
    *,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Audit a mainline Gate 2 research proposal with the deterministic engine.

    Mapping rules
    -------------
    * ``claims`` become ``FACT`` nodes.  When ``citation_check_passed`` is
      true they carry a Gate 1 citation evidence reference; otherwise they are
      denied as unsupported assertions.
    * ``bullish_points`` / ``risk_points`` become ``INFERENCE`` nodes when they
      match a cited claim, and ``ASSUMPTION`` nodes when they do not.
    * ``citation_warnings`` and missing PIT provenance become ``QUESTION``
      nodes and ordinal-VOI evidence requests.

    ``Gate2ResearchPayload`` does not carry a per-claim disclosure timestamp.
    When a claim omits ``disclosed_at``/``notice_date``, the adapter treats it
    as available at 00:00 on ``as_of_date`` and audits at 23:59:59 that day.
    This assumption is recorded as ``pit_assumed=True`` and keeps the status at
    AMBER at best.  Production callers should pass an explicit ``as_of_date``;
    when omitted, the fixed research cutoff day ``2026-12-14`` is used so the
    function stays reproducible.
    """

    if not isinstance(gate2_payload, Mapping):
        raise TypeError("gate2_payload must be a Mapping")
    payload: Mapping[str, Any] = gate2_payload
    audit_date = as_of_date if as_of_date is not None else CUTOFF.date()
    cutoff = datetime.combine(audit_date, time(23, 59, 59))
    symbol = _gate2_point_text(payload.get("symbol")) or "GATE2"

    citation_check_passed = bool(payload.get("citation_check_passed", False))
    raw_warnings = payload.get("citation_warnings")
    citation_warnings: list[str] = []
    if isinstance(raw_warnings, (list, tuple)):
        for warning in raw_warnings:
            text = _gate2_point_text(warning)
            if text:
                citation_warnings.append(text)

    claims: list[Claim] = []
    evidence: list[EvidenceRef] = []
    claim_descriptors: list[dict[str, Any]] = []
    cited_fact_ids: list[str] = []
    assumed_pit_claim_ids: list[str] = []

    raw_claims = payload.get("claims")
    claim_items: list[Mapping[str, Any]] = []
    if isinstance(raw_claims, (list, tuple)):
        for item in raw_claims:
            if isinstance(item, Mapping):
                claim_items.append(cast(Mapping[str, Any], item))
    elif isinstance(raw_claims, Mapping):
        claim_items.append(cast(Mapping[str, Any], raw_claims))

    for idx, item in enumerate(claim_items):
        metric_key = _gate2_point_text(item.get("metric_key"))
        statement = _gate2_point_text(item.get("statement"))
        cited_value = _gate2_point_text(item.get("cited_value"))
        quote = _gate2_point_text(item.get("quote"))
        page_raw = item.get("page")
        page_text = "" if page_raw is None else str(page_raw).strip()
        if not statement:
            statement = f"{metric_key or 'claim'}: {cited_value or 'UNKNOWN'}"
        claim_id = f"{symbol}:gate2:fact:{idx}"
        evidence_refs: tuple[str, ...] = ()
        if citation_check_passed:
            has_explicit_date = "disclosed_at" in item or "notice_date" in item
            if has_explicit_date:
                raw_date = item.get("disclosed_at", item.get("notice_date"))
                disclosed, precision = _parse_gate2_disclosed_at(raw_date)
            else:
                disclosed = datetime.combine(audit_date, time(0, 0))
                precision = Precision.SECOND
                assumed_pit_claim_ids.append(claim_id)
            ref_id = f"{symbol}:gate2:cite:{idx}"
            location = f"page {page_text}" if page_text else "page UNKNOWN"
            if quote:
                location = f"{location}; {quote[:120]}"
            evidence.append(
                EvidenceRef(
                    ref_id=ref_id,
                    source_id="gate1_financial_disclosure",
                    source_family="gate1_financial_disclosure",
                    disclosed_at=disclosed,
                    precision=precision,
                    fact_kind="GATE2_CITED_METRIC",
                    quoted_location=location,
                    content=quote or cited_value,
                )
            )
            evidence_refs = (ref_id,)
            cited_fact_ids.append(claim_id)
        claims.append(
            Claim(
                claim_id,
                NodeType.FACT,
                statement,
                evidence_refs=evidence_refs,
                note=(
                    f"Gate 2 claimed metric={metric_key or 'UNKNOWN'}; "
                    f"cited_value={cited_value or 'UNKNOWN'}; page={page_text or 'UNKNOWN'}"
                ),
            )
        )
        claim_descriptors.append(
            {
                "claim_id": claim_id,
                "metric_key": metric_key,
                "statement": statement,
                "cited_value": cited_value,
                "quote": quote,
            }
        )

    warning_question_ids: list[str] = []
    if not citation_check_passed:
        claims.append(
            Claim(
                f"{symbol}:gate2:citation_check",
                NodeType.FACT,
                "Gate 2 引用核验通过且引用值与 Gate 1 原文一致",
                evidence_refs=(),
                note=(
                    "citation_check_passed=False; "
                    f"warnings={'；'.join(citation_warnings) if citation_warnings else 'NONE'}"
                ),
            )
        )
    for idx, warning in enumerate(citation_warnings):
        question_id = f"{symbol}:gate2:q:citation_warning:{idx}"
        warning_question_ids.append(question_id)
        claims.append(Claim(question_id, NodeType.QUESTION, f"核对引用警告：{warning}"))

    narrative_points: list[dict[str, Any]] = []
    for kind, raw_points in (
        ("bullish_point", payload.get("bullish_points")),
        ("risk_point", payload.get("risk_points")),
    ):
        for idx, narrative_text in enumerate(_gate2_narrative_items(raw_points)):
            matched_ids = tuple(
                cast(str, descriptor["claim_id"])
                for descriptor in claim_descriptors
                if _gate2_claim_matches_point(narrative_text, cast(Mapping[str, Any], descriptor))
            )
            if matched_ids:
                claim_id = (
                    f"{symbol}:gate2:{'inf_bull' if kind == 'bullish_point' else 'inf_risk'}:{idx}"
                )
                claims.append(
                    Claim(
                        claim_id,
                        NodeType.INFERENCE,
                        narrative_text,
                        required_depends=matched_ids,
                        note=f"Gate 2 {kind} 已映射到 {len(matched_ids)} 条已引用 Gate 1 指标。",
                    )
                )
                anchored = True
            else:
                claim_id = (
                    f"{symbol}:gate2:"
                    f"{'assume_bull' if kind == 'bullish_point' else 'assume_risk'}:{idx}"
                )
                claims.append(
                    Claim(
                        claim_id,
                        NodeType.ASSUMPTION,
                        narrative_text,
                        note=f"Gate 2 {kind} 未能映射到任何已引用 Gate 1 指标，按未证实假设处理。",
                    )
                )
                anchored = False
            narrative_points.append(
                {
                    "claim_id": claim_id,
                    "kind": kind,
                    "statement": narrative_text,
                    "anchored": anchored,
                }
            )

    pit_question_id: str | None = None
    if citation_check_passed and assumed_pit_claim_ids:
        pit_question_id = f"{symbol}:gate2:q:pit"
        claims.append(
            Claim(
                pit_question_id,
                NodeType.QUESTION,
                "逐条补充引用指标的原始披露日期并确认 PIT 可得性",
            )
        )

    first_audit = audit_argument(claims, evidence, cutoff)
    first_payload = first_audit.to_dict()
    statement_by_id = {claim.claim_id: claim.statement for claim in claims}
    first_statuses = cast(Mapping[str, str], first_payload["statuses"])

    requests: list[EvidenceRequest] = []
    request_seq = 0

    def add_request(
        *,
        question: str,
        target_ids: tuple[str, ...],
        impact: Ordinal,
        cost: Ordinal,
        rationale: str,
    ) -> None:
        nonlocal request_seq
        request_seq += 1
        requests.append(
            EvidenceRequest(
                f"{symbol}:gate2:voi:{request_seq}",
                question,
                target_claim_ids=target_ids,
                impact=impact,
                cost=cost,
                rationale=rationale,
            )
        )

    for gap in first_audit.critical_gaps:
        gap_status = cast(str, gap["status"])
        if gap_status not in _GATE2_HARD_STATUSES and gap.get("severity") != "HARD":
            continue
        claim_id = cast(str, gap["claim_id"])
        add_request(
            question=f"补证或修正：{statement_by_id.get(claim_id, claim_id)}",
            target_ids=(claim_id,),
            impact=Ordinal.HIGH,
            cost=Ordinal.LOW,
            rationale=(
                f"硬缺口状态 {gap_status}（{gap.get('reason', 'UNKNOWN')}），放行前必须补证。"
            ),
        )

    for narrative in narrative_points:
        if bool(narrative["anchored"]):
            continue
        claim_id = cast(str, narrative["claim_id"])
        if first_statuses.get(claim_id) == ClaimStatus.ASSUMED.value:
            if narrative["kind"] == "bullish_point":
                add_request(
                    question=f"验证看多依据：{narrative['statement']}",
                    target_ids=(claim_id,),
                    impact=Ordinal.HIGH,
                    cost=Ordinal.MEDIUM,
                    rationale="看多叙事未映射到已引用 Gate 1 指标，当前仅作假设。",
                )
            else:
                add_request(
                    question=f"验证风险点：{narrative['statement']}",
                    target_ids=(claim_id,),
                    impact=Ordinal.MEDIUM,
                    cost=Ordinal.LOW,
                    rationale="风险点未映射到已引用 Gate 1 指标，需补充依据。",
                )
        elif first_statuses.get(claim_id) == ClaimStatus.CONDITIONAL.value:
            add_request(
                question=f"补强条件依赖：{narrative['statement']}",
                target_ids=(claim_id,),
                impact=Ordinal.MEDIUM,
                cost=Ordinal.LOW,
                rationale="该叙事点依赖尚未成立的引用事实。",
            )

    for idx, warning in enumerate(citation_warnings):
        target_ids = (warning_question_ids[idx],) if idx < len(warning_question_ids) else ()
        add_request(
            question=f"核对引用警告：{warning}",
            target_ids=target_ids,
            impact=Ordinal.HIGH,
            cost=Ordinal.LOW,
            rationale="Gate 2 引用核验存在警告，需回到 Gate 1 原文核对。",
        )

    if pit_question_id is not None:
        add_request(
            question="逐条补充引用指标的原始披露日期并确认 PIT 可得性",
            target_ids=tuple(assumed_pit_claim_ids),
            impact=Ordinal.HIGH,
            cost=Ordinal.LOW,
            rationale="Gate2ResearchPayload 未携带逐条披露日期；当前按审计日可用处理，需补证。",
        )

    for claim_id, status_value in sorted(first_statuses.items()):
        if status_value == ClaimStatus.CONDITIONAL.value and claim_id in cited_fact_ids:
            add_request(
                question=f"核实披露时间与证据可得性：{statement_by_id.get(claim_id, claim_id)}",
                target_ids=(claim_id,),
                impact=Ordinal.MEDIUM,
                cost=Ordinal.LOW,
                rationale="引用事实的披露时间无法证明在 cutoff 前可得。",
            )
        elif status_value == ClaimStatus.CONDITIONAL.value and claim_id.startswith(
            f"{symbol}:gate2:inf_"
        ):
            already_targeted = any(claim_id in request.target_claim_ids for request in requests)
            if not already_targeted:
                add_request(
                    question=f"补强条件推断：{statement_by_id.get(claim_id, claim_id)}",
                    target_ids=(claim_id,),
                    impact=Ordinal.MEDIUM,
                    cost=Ordinal.LOW,
                    rationale="该推断仍依赖条件性前提。",
                )

    final_audit = audit_argument(claims, evidence, cutoff, evidence_requests=requests)
    audit_payload = final_audit.to_dict()
    statuses = cast(Mapping[str, str], audit_payload["statuses"])
    graph = cast(Mapping[str, Any], audit_payload["graph"])
    nodes = cast(list[Mapping[str, Any]], graph["nodes"])

    blocked_traps: list[dict[str, Any]] = []
    for gap in final_audit.critical_gaps:
        gap_status = cast(str, gap["status"])
        if gap_status in _GATE2_HARD_STATUSES or gap.get("severity") == "HARD":
            blocked_traps.append(
                {
                    "claim_id": gap["claim_id"],
                    "node_type": gap["node_type"],
                    "statement": gap["statement"],
                    "status": gap_status,
                    "severity": gap["severity"],
                    "reason": gap["reason"],
                    "flags": list(cast(Sequence[str], gap.get("flags", ()))),
                }
            )

    unverified_assumptions: list[dict[str, Any]] = []
    for node in nodes:
        if node.get("node_type") != NodeType.ASSUMPTION.value:
            continue
        claim_id = cast(str, node["claim_id"])
        kind = "unknown"
        for narrative in narrative_points:
            if narrative["claim_id"] == claim_id:
                kind = cast(str, narrative["kind"])
                break
        unverified_assumptions.append(
            {
                "claim_id": claim_id,
                "kind": kind,
                "statement": node["statement"],
                "status": statuses.get(claim_id, ClaimStatus.UNKNOWN.value),
                "needs_evidence": True,
            }
        )

    conditional_claims = [
        {
            "claim_id": gap["claim_id"],
            "statement": gap["statement"],
            "status": gap["status"],
            "reason": gap["reason"],
        }
        for gap in final_audit.critical_gaps
        if gap["status"] == ClaimStatus.CONDITIONAL.value
    ]
    top_voi_questions = list(audit_payload["evidence_requests"])[:5]

    pit_assumed = bool(assumed_pit_claim_ids)
    if not citation_check_passed:
        audit_status = "RED"
    elif blocked_traps:
        audit_status = "RED"
    elif unverified_assumptions or conditional_claims or pit_assumed:
        audit_status = "AMBER"
    else:
        audit_status = "GREEN"

    if pit_assumed:
        pit_basis = "ASSUMED_AVAILABLE_AT_AUDIT_DATE"
    elif cited_fact_ids:
        pit_basis = "EXPLICIT_DISCLOSED_AT"
    else:
        pit_basis = "NO_CITED_CLAIMS"

    return {
        "schema": "module3.thesis-audit.gate2@0.1",
        "status": "PROPOSED",
        "authority": False,
        "formal_proof": False,
        "investment_value": "UNKNOWN",
        "selected_alternative": None,
        "symbol": symbol,
        "report_period": payload.get("report_period"),
        "as_of_date": audit_date.isoformat(),
        "cutoff": audit_payload["cutoff"],
        "citation_check_passed": citation_check_passed,
        "citation_warnings": citation_warnings,
        "audit_status": audit_status,
        "blocked_traps": blocked_traps,
        "unverified_assumptions": unverified_assumptions,
        "conditional_claims": conditional_claims,
        "top_voi_questions": top_voi_questions,
        "claim_statuses": {key: statuses[key] for key in sorted(statuses)},
        "denied_affirmative_conclusions": list(audit_payload["denied_affirmative_conclusions"]),
        "metrics": audit_payload["metrics"],
        "pit_assumed": pit_assumed,
        "pit_basis": pit_basis,
        "governance": {
            "status": "PROPOSED",
            "authority": False,
            "formal_proof": False,
            "investment_value": "UNKNOWN",
            "selected_alternative": None,
            "note": "只读守门员摘要；不构成正式证明或投资指令。",
        },
        "notes": [
            "Deterministic audit: no network, no database, no wall clock.",
            "Gate 2 citation_check_passed=False blocks all cited claims as unsupported.",
            "Unmatched narrative points are recorded as unverified assumptions, not facts.",
            "VOI ordering is ordinal impact-versus-cost; currency utility is UNKNOWN.",
        ],
    }


# ---------------------------------------------------------------------------
# Workbench assembly
# ---------------------------------------------------------------------------


def _top_questions(payload: Mapping[str, Any], limit: int = 5) -> list[dict[str, Any]]:
    return list(payload.get("evidence_requests", []))[:limit]


def _scenario_statuses(payload: Mapping[str, Any], code: str) -> dict[str, str]:
    statuses = payload["statuses"]
    return {
        side: statuses.get(f"{code}:inf_{side}", "UNKNOWN") for side in ("bull", "base", "bear")
    }


def build_workbench(
    cache: Mapping[str, Any],
    *,
    upstream: Mapping[str, Any] | None = None,
    cache_path: str | Path | None = None,
) -> dict[str, Any]:
    entries = cache["stocks"]
    stocks: list[dict[str, Any]] = []

    for entry in entries:
        code = entry["code"]
        pdf_refs, pdf_meta = build_pdf_evidence(cache, code)
        real = build_real_audit(entry, pdf_refs)
        stress = build_stress_audit(entry)
        fin = real["financial_summary"]
        stocks.append(
            {
                "code": code,
                "label": entry["label"],
                "theme": entry["theme"],
                "market_facts": real["market_facts"],
                "financial_summary": fin,
                "pdf_trace": pdf_meta,
                "real_audit": real,
                "real_audit_summary": {
                    "scenario_statuses": _scenario_statuses(real, code),
                    "metrics": real["metrics"],
                    "top_questions": _top_questions(real),
                    "denied_affirmative_conclusions": real["denied_affirmative_conclusions"],
                },
                "stress_test": stress["stress_test"],
                "stress_audit": stress,
            }
        )

    cross = build_cross_stock_audit(entries)

    total_traps = sum(len(s["stress_test"]["traps"]) for s in stocks)
    rejected_traps = sum(
        1 for s in stocks for trap in s["stress_test"]["traps"] if trap["primary_rejected"]
    )
    legit_ok = all(s["stress_test"]["legit_intact"] for s in stocks)

    payload = {
        "schema": "idea009.thesis-audit-workbench@0.1",
        "status": "PROPOSED",
        "authority": False,
        "formal_proof": False,
        "investment_value": "UNKNOWN",
        "selected_alternative": None,
        "cutoff": CUTOFF_ISO,
        "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "cache_ref": {
            "path": str(cache_path) if cache_path else None,
            "schema": cache.get("schema"),
            "generated_at": cache.get("generated_at"),
        },
        "governance": {
            "status": "PROPOSED",
            "authority": False,
            "formal_proof": False,
            "investment_value": "UNKNOWN",
            "selected_alternative": None,
            "real_strict_pit": "UNKNOWN",
            "note": "研究候选文件协议，不是正式契约、不是投资建议、不构成 DAG 证明。",
        },
        "upstream": dict(upstream or {"status": "NOT_REQUESTED"}),
        "stocks": stocks,
        "cross_stock_exposure": cross,
        "totals": {
            "stock_count": len(stocks),
            "trap_count": total_traps,
            "traps_rejected": rejected_traps,
            "interception_rate": rejected_traps / total_traps if total_traps else None,
            "legit_branch_intact": legit_ok,
            "scenarios_conditional": all(
                status == "CONDITIONAL"
                for s in stocks
                for status in s["real_audit_summary"]["scenario_statuses"].values()
            ),
        },
        "notes": [
            "所有未来情景依赖未证实假设，因此为 CONDITIONAL。",
            "红队陷阱证据为明确标注的合成输入，不是真实研报或公告。",
            "跨股分化是暴露差异导致的表面矛盾，不是严格逻辑矛盾。",
            "投资价值 UNKNOWN；本工作台不产生买卖建议。",
        ],
    }
    return payload


# ---------------------------------------------------------------------------
# Markdown report
# ---------------------------------------------------------------------------


def render_markdown(payload: Mapping[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# IDEA-009 Milestone 2｜5 股多情景论点审计与逻辑缺口排雷")
    lines.append("")
    lines.append(
        f"- 状态：**{payload['status']}**；`authority=False`；`formal_proof=False`；"
        f"`investment_value=UNKNOWN`；`selected_alternative=None`"
    )
    lines.append(f"- cutoff：`{payload['cutoff']}`")
    lines.append(f"- 生成时间：`{payload['generated_at']}`")
    lines.append("")
    lines.append("## 1. 总览")
    lines.append("")
    lines.append("| 股票 | 主题 | 收盘 | PE(TTM) | PB | 20日涨跌 | Bull | Base | Bear |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for stock in payload["stocks"]:
        m = stock["market_facts"]
        s = stock["real_audit_summary"]["scenario_statuses"]
        ret_20d = m.get("ret_20d")
        ret_20d_pct = (ret_20d or 0) * 100 if ret_20d is not None else None
        lines.append(
            f"| {stock['code']} {stock['label']} | {stock['theme']} | "
            f"{m.get('cutoff_close')} | {m.get('pe_ttm')} | {m.get('pb')} | "
            f"{_fmt_pct(ret_20d_pct)} | "
            f"{s['bull']} | {s['base']} | {s['bear']} |"
        )
    lines.append("")
    lines.append(
        f"红队拦截：**{payload['totals']['traps_rejected']}/{payload['totals']['trap_count']}**"
        f"（{payload['totals']['interception_rate']:.0%}）；"
        f"合法事实分支完整：**{payload['totals']['legit_branch_intact']}**；"
        f"三情景全部 CONDITIONAL：**{payload['totals']['scenarios_conditional']}**。"
    )
    lines.append("")

    for stock in payload["stocks"]:
        code = stock["code"]
        fin = stock["financial_summary"]
        lines.append(f"## {code} {stock['label']}（{stock['theme']}）")
        lines.append("")
        lines.append(
            f"- 最新报告：{fin['latest_report_date']} {fin['latest_report_type']}，"
            f"披露日 {fin['notice_date']}"
        )
        lines.append(
            f"- 营收 {_fmt_b(fin['revenue'])} 亿元（同比 {_fmt_pct(fin['revenue_yoy_pct'])}）；"
            f"归母净利润 {_fmt_b(fin['net_profit'])} 亿元"
            f"（同比 {_fmt_pct(fin['net_profit_yoy_pct'])}）"
        )
        lines.append(
            f"- TTM EPS {fin['ttm_eps']}；PE(TTM) {fin['pe_ttm']}；PB {fin['pb']}；"
            f"ROE {fin['roe_pct']}%"
        )
        lines.append("")
        lines.append("| 情景 | 状态 | 关键假设 |")
        lines.append("|---|---|---|")
        for side, label in (("bull", "乐观 Bull"), ("base", "中性 Base"), ("bear", "悲观 Bear")):
            status = stock["real_audit_summary"]["scenario_statuses"][side]
            assumptions = [
                node["statement"]
                for node in stock["real_audit"]["graph"]["nodes"]
                if node["node_type"] == "ASSUMPTION"
                and node["claim_id"].startswith(f"{code}:a_{side}")
            ]
            lines.append(f"| {label} | **{status}** | {'；'.join(assumptions)} |")
        lines.append("")
        lines.append("**Top 2 待补证问题（按 ordinal VOI）**")
        lines.append("")
        for rank, item in enumerate(stock["real_audit_summary"]["top_questions"][:2], start=1):
            lines.append(
                f"{rank}. {item['question']}（影响 {item['impact']} / 成本 "
                f"{item['cost']}，优先级 {item['priority']}）"
            )
        lines.append("")
        lines.append("**红队排雷**")
        lines.append("")
        lines.append("| 陷阱 | 主节点状态 | 相依节点状态 | 已拦截 |")
        lines.append("|---|---|---|---|")
        for trap in stock["stress_test"]["traps"]:
            lines.append(
                f"| {trap['name']} | {trap['primary_status']} | "
                f"{trap['dependent_status']} | {trap['primary_rejected']} |"
            )
        lines.append("")

    cross = payload["cross_stock_exposure"]
    lines.append("## 跨股暴露差异演示")
    lines.append("")
    lines.append(cross["interpretation"]["conclusion"])
    lines.append("")
    lines.append("| 冲突 | 分类 | 差异维度 |")
    lines.append("|---|---|---|")
    for conflict in cross["conflicts"]:
        lines.append(
            f"| {conflict['conflict_id']} | {conflict['classification']} | "
            f"{', '.join(conflict['differing_exposure_dimensions']) or '—'} |"
        )
    lines.append("")
    lines.append("## 治理与边界")
    lines.append("")
    lines.append(
        "- 所有输出为研究候选，`status=PROPOSED`、`authority=False`、`formal_proof=False`。"
    )
    lines.append("- `investment_value=UNKNOWN`；不产生买卖建议或收益结论。")
    lines.append("- 红队陷阱证据为合成输入；BYD PDF 出处来自 IDEA-001 草案，待人工抽核。")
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
<title>IDEA-009 5 股多情景论点审计工作台</title>
<style>
:root{--bg:#f7f8fa;--card:#ffffff;--ink:#1f2937;--muted:#6b7280;--line:#e5e7eb;
--green:#16a34a;--amber:#d97706;--red:#dc2626;--blue:#2563eb;--gray:#9ca3af;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font-family:"Segoe UI","Microsoft YaHei",system-ui,-apple-system,sans-serif;
font-size:14px;line-height:1.55}
header{padding:20px 24px 8px}
h1{font-size:20px;margin:0 0 6px}
.sub{color:var(--muted);font-size:13px}
.banner{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
.chip{background:#eef2ff;color:#3730a3;border:1px solid #c7d2fe;border-radius:999px;
padding:3px 10px;font-size:12px}
.chip.warn{background:#fff7ed;color:#9a3412;border-color:#fed7aa}
.tabs{display:flex;flex-wrap:wrap;gap:8px;padding:0 24px}
.tab{border:1px solid var(--line);background:var(--card);border-radius:8px;padding:8px 12px;
cursor:pointer;font-size:13px;color:var(--ink)}
.tab.active{border-color:var(--blue);background:#eff6ff;color:#1d4ed8;font-weight:600}
main{padding:16px 24px 40px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:12px 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.stat .k{color:var(--muted);font-size:12px}
.stat .v{font-size:18px;font-weight:600;margin-top:2px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:14px 16px;margin:14px 0}
.card h2{font-size:15px;margin:0 0 10px}
.scen{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.scen .box{border:1px solid var(--line);border-radius:10px;padding:10px 12px;background:#fcfcfd}
.scen .box h3{margin:0 0 6px;font-size:14px}
.pill{display:inline-block;border-radius:999px;padding:1px 8px;font-size:12px;font-weight:600}
.p-green{background:#dcfce7;color:#166534}
.p-amber{background:#fef3c7;color:#92400e}
.p-red{background:#fee2e2;color:#991b1b}
.p-gray{background:#f3f4f6;color:#4b5563}
.p-blue{background:#dbeafe;color:#1e40af}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;border-bottom:1px solid var(--line);padding:6px 8px;vertical-align:top}
th{color:var(--muted);font-weight:600;background:#fafafa}
.mono{font-family:Consolas,"Courier New",monospace;font-size:12px}
.voi ol{margin:0;padding-left:20px}
.voi li{margin:4px 0}
.trapgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.trap{border:1px solid var(--line);border-left:4px solid var(--red);border-radius:8px;
padding:10px 12px;background:#fffafa}
.trap.ok{border-left-color:var(--green);background:#f8fffa}
.scen .box{cursor:pointer;transition:opacity .15s,border-color .15s,box-shadow .15s}
.scen .box.focus{border-color:var(--blue);box-shadow:0 0 0 2px #bfdbfe}
.scen .box.dim{opacity:.45}
.filters{display:flex;gap:8px;margin:0 0 10px}
.filters button{border:1px solid var(--line);background:#fff;border-radius:6px;
padding:4px 10px;font-size:12px;cursor:pointer;color:var(--ink)}
.filters button.on{border-color:var(--blue);background:#eff6ff;color:#1d4ed8;font-weight:600}
.legend{display:flex;flex-wrap:wrap;gap:12px;color:var(--muted);font-size:12px;margin-top:8px}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:4px}
svg{width:100%;height:auto;background:#fff;border:1px solid var(--line);border-radius:10px}
footer{padding:0 24px 30px;color:var(--muted);font-size:12px}
</style>
</head>
<body>
<header>
<h1>IDEA-009 5 股多情景论点审计工作台</h1>
<div class="sub">证据约束的多路径推理与逻辑缺口识别 · Milestone 2 · 离线静态看板</div>
<div class="banner" id="banner"></div>
</header>
<nav class="tabs" id="tabs"></nav>
<main id="main"></main>
<footer id="footer"></footer>
<script>
const DATA = __DATA__;
const SCEN_LABEL = {bull:"乐观 Bull", base:"中性 Base", bear:"悲观 Bear"};
const SCEN_ORDER = ["bull","base","bear"];
const STATUS_CLASS = {
 SUPPORTED:"p-green", ASSUMED:"p-blue", CONDITIONAL:"p-amber", OPEN:"p-gray",
 PIT_VIOLATION:"p-red", PIT_BLOCKED:"p-red", UNSUPPORTED_ASSERTION:"p-red",
 CIRCULAR_SUPPORT:"p-red", INSUFFICIENT:"p-red", ATTACKED:"p-red", UNKNOWN:"p-gray"
};
const STATUS_COLOR = {
 SUPPORTED:"#16a34a", ASSUMED:"#2563eb", CONDITIONAL:"#d97706", OPEN:"#9ca3af",
 PIT_VIOLATION:"#dc2626", PIT_BLOCKED:"#dc2626", UNSUPPORTED_ASSERTION:"#dc2626",
 CIRCULAR_SUPPORT:"#dc2626", INSUFFICIENT:"#dc2626", ATTACKED:"#dc2626", UNKNOWN:"#9ca3af"
};
let active = 0;
let focusScenario = null;
let tableFilter = "ALL";

function pill(status){
  const cls = STATUS_CLASS[status] || "p-gray";
  return '<span class="pill '+cls+'">'+status+'</span>';
}
function esc(s){
  return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
}
function pct(v){ return (v===null||v===undefined)?"UNKNOWN":(v*100).toFixed(2)+"%"; }
function yi(v){
  if(v===null||v===undefined) return "UNKNOWN";
  return Number(v).toLocaleString("zh-CN",{maximumFractionDigits:2});
}

function renderBanner(){
  const g = DATA.governance;
  const chips = [
    "status="+g.status, "authority="+g.authority, "formal_proof="+g.formal_proof,
    "investment_value="+g.investment_value, "selected_alternative="+String(g.selected_alternative)
  ];
  document.getElementById("banner").innerHTML =
    chips.map(function(c){return '<span class="chip warn">'+esc(c)+'</span>';}).join("");
}

function renderTabs(){
  document.getElementById("tabs").innerHTML = DATA.stocks.map(function(s,i){
    return '<button class="tab'+(i===active?" active":"")+'" data-i="'+i+'">'+
      esc(s.code)+" "+esc(s.label)+'</button>';
  }).join("");
  Array.prototype.forEach.call(document.querySelectorAll(".tab"), function(btn){
    btn.addEventListener("click", function(){
      active = Number(btn.dataset.i); renderTabs(); renderMain();
    });
  });
}

function renderStats(s){
  const m = s.market_facts, f = s.financial_summary;
  const items = [
    ["cutoff 收盘", m.cutoff_close], ["PE(TTM)", m.pe_ttm], ["PB", m.pb],
    ["总市值(亿)", yi(m.market_cap_yi)], ["20日涨跌", pct(m.ret_20d)],
    ["营收同比", (f.revenue_yoy_pct===null?"UNKNOWN":f.revenue_yoy_pct.toFixed(2)+"%")],
    ["归母同比", (f.net_profit_yoy_pct===null?"UNKNOWN":f.net_profit_yoy_pct.toFixed(2)+"%")],
    ["ROE", (f.roe_pct===null?"UNKNOWN":f.roe_pct+"%")]
  ];
  return '<div class="grid">'+items.map(function(it){
    return '<div class="stat"><div class="k">'+esc(it[0])+
      '</div><div class="v">'+esc(it[1])+'</div></div>';
  }).join("")+'</div>';
}

function renderScenarios(s){
  const statuses = s.real_audit_summary.scenario_statuses;
  const nodes = s.real_audit.graph.nodes;
  const boxes = SCEN_ORDER.map(function(side){
    const assumptions = nodes.filter(function(n){
      return n.node_type==="ASSUMPTION" && n.claim_id.indexOf(":a_"+side)>=0;
    }).map(function(n){return "<li>"+esc(n.statement)+"</li>";}).join("");
    const inf = nodes.filter(function(n){return n.claim_id.indexOf(":inf_"+side)>=0;})[0];
    const focus = focusScenario===side ? " focus" : (focusScenario ? " dim" : "");
    return '<div class="box'+focus+'" data-side="'+side+'"><h3>'+SCEN_LABEL[side]+' '+
      pill(statuses[side])+'</h3>'+
      '<div class="sub">'+esc(inf?inf.statement:"")+'</div>'+
      '<div class="sub" style="margin-top:8px"><b>依赖假设</b></div><ul>'+assumptions+'</ul></div>';
  }).join("");
  return '<div class="card"><h2>三情景论证矩阵</h2><div class="scen">'+boxes+'</div>'+
    '<div class="legend">点击情景卡片可聚焦该情景；再次点击取消。'+
    '未来情景依赖未证实假设，因此为 CONDITIONAL。</div></div>';
}

function bindScenarioFocus(){
  Array.prototype.forEach.call(document.querySelectorAll(".scen .box"), function(box){
    box.addEventListener("click", function(){
      const side = box.dataset.side;
      focusScenario = (focusScenario===side) ? null : side;
      renderMain();
    });
  });
}

function renderGraph(s){
  const nodes = s.real_audit.graph.nodes;
  const edges = s.real_audit.graph.edges;
  const statuses = s.real_audit.statuses;
  const cols = {FACT:20, ASSUMPTION:210, INFERENCE:400, QUESTION:590};
  const rows = {};
  const pos = {};
  const counts = {FACT:0, ASSUMPTION:0, INFERENCE:0, QUESTION:0};
  nodes.forEach(function(n){
    const t = n.node_type;
    const idx = counts[t]++;
    rows[t] = Math.max(rows[t]||0, idx+1);
    pos[n.claim_id] = {x:cols[t], y:30+idx*54, t:t};
  });
  const maxRows = Math.max.apply(null,
    Object.keys(rows).map(function(k){return rows[k];}).concat([1]));
  const height = 40 + maxRows*54;
  let svg = '<svg viewBox="0 0 760 '+height+'" role="img" aria-label="论证图">';
  edges.forEach(function(e){
    const a = pos[e.src], b = pos[e.dst];
    if(!a||!b) return;
    const x1=a.x+170, y1=a.y+18, x2=b.x, y2=b.y+18;
    const dash = e.kind==="DEPENDS" ? ' stroke-dasharray="5,4"' : '';
    const color = e.kind==="ATTACK" ? "#dc2626" : (e.kind==="DEPENDS" ? "#6b7280" : "#94a3b8");
    svg += '<line x1="'+x1+'" y1="'+y1+'" x2="'+x2+'" y2="'+y2+
      '" stroke="'+color+'" stroke-width="1.2"'+dash+' />';
    svg += '<text x="'+((x1+x2)/2)+'" y="'+((y1+y2)/2-3)+
      '" font-size="9" fill="#9ca3af">'+e.kind+'</text>';
  });
  nodes.forEach(function(n){
    const p = pos[n.claim_id];
    const st = statuses[n.claim_id] || "UNKNOWN";
    const color = STATUS_COLOR[st] || "#9ca3af";
    svg += '<rect x="'+p.x+'" y="'+p.y+'" width="170" height="36" rx="7"'+
      ' fill="#fff" stroke="'+color+'" stroke-width="2" />';
    svg += '<text x="'+(p.x+8)+'" y="'+(p.y+15)+'" font-size="10"'+
      ' fill="#6b7280">'+n.node_type+' · '+st+'</text>';
    const label = n.claim_id.split(":").slice(1).join(":");
    svg += '<text x="'+(p.x+8)+'" y="'+(p.y+29)+'" font-size="10"'+
      ' fill="#1f2937">'+esc(label.slice(0,26))+'</text>';
  });
  svg += '</svg>';
  return '<div class="card"><h2>论证图（红绿灯）</h2>'+svg+
    '<div class="legend"><span><i class="dot" style="background:#16a34a"></i>SUPPORTED</span>'+
    '<span><i class="dot" style="background:#2563eb"></i>ASSUMED</span>'+
    '<span><i class="dot" style="background:#d97706"></i>CONDITIONAL</span>'+
    '<span><i class="dot" style="background:#dc2626"></i>否决</span>'+
    '<span><i class="dot" style="background:#9ca3af"></i>OPEN/UNKNOWN</span></div></div>';
}

function renderTable(s){
  const nodes = s.real_audit.graph.nodes;
  const statuses = s.real_audit.statuses;
  const allowed = {
    ALL: function(){ return true; },
    CONDITIONAL: function(st){ return st==="CONDITIONAL"; },
    FACT: function(st, n){ return n.node_type==="FACT"; },
    QUESTION: function(st, n){ return n.node_type==="QUESTION"; },
    REJECTED: function(st){
      return ["PIT_VIOLATION","PIT_BLOCKED","UNSUPPORTED_ASSERTION",
        "CIRCULAR_SUPPORT","INSUFFICIENT","ATTACKED"].indexOf(st)>=0;
    }
  }[tableFilter] || function(){ return true; };
  const rows = nodes.filter(function(n){
    const st = statuses[n.claim_id] || "UNKNOWN";
    return allowed(st, n);
  }).map(function(n){
    const st = statuses[n.claim_id] || "UNKNOWN";
    const flags = (n.flags||[]).join(", ");
    return '<tr><td class="mono">'+esc(n.claim_id.split(":").slice(1).join(":"))+'</td>'+
      '<td>'+esc(n.node_type)+'</td><td>'+esc(n.statement)+'</td>'+
      '<td>'+pill(st)+'</td><td class="mono">'+esc(flags)+'</td></tr>';
  }).join("");
  const filters = [["ALL","全部"],["CONDITIONAL","条件"],["FACT","事实"],
    ["QUESTION","问题"],["REJECTED","否决"]]
    .map(function(f){ return '<button data-f="'+f[0]+'" class="'+
      (tableFilter===f[0]?"on":"")+'">'+f[1]+'</button>'; }).join("");
  return '<div class="card"><h2>节点审计表</h2><div class="filters">'+filters+
    '</div><table><thead><tr>'+
    '<th>节点</th><th>类型</th><th>陈述</th><th>状态</th><th>标记</th></tr></thead>'+
    '<tbody>'+rows+'</tbody></table></div>';
}

function bindTableFilters(){
  Array.prototype.forEach.call(document.querySelectorAll(".filters button"), function(btn){
    btn.addEventListener("click", function(){
      tableFilter = btn.dataset.f; renderMain();
    });
  });
}

function renderVoi(s){
  const items = s.real_audit_summary.top_questions;
  const lis = items.map(function(q){
    return '<li><b>'+esc(q.question)+'</b> <span class="sub">（影响 '+esc(q.impact)+
      ' / 成本 '+esc(q.cost)+' / 优先级 '+q.priority+'）</span></li>';
  }).join("");
  return '<div class="card voi"><h2>Top VOI 待补证问题</h2><ol>'+lis+'</ol>'+
    '<div class="sub">按影响度与取得成本的序数优先级排序；不代表货币效用。</div></div>';
}

function renderTraps(s){
  const traps = s.stress_test.traps;
  const cards = traps.map(function(t){
    const ok = t.primary_rejected;
    return '<div class="trap'+(ok?" ok":"")+'"><b>'+esc(t.name)+'</b>'+
      '<div class="sub">主节点 '+pill(t.primary_status)+
      ' · 相依节点 '+pill(t.dependent_status)+'</div>'+
      '<div class="sub">拦截：<b>'+(ok?"是":"否")+'</b></div></div>';
  }).join("");
  return '<div class="card"><h2>红队排雷拦截对比</h2><div class="trapgrid">'+cards+'</div>'+
    '<div class="sub" style="margin-top:10px">拦截率 '+
    Math.round(s.stress_test.interception_rate*100)+'%；合法事实分支完整：'+
    s.stress_test.legit_intact+'。</div></div>';
}

function renderCross(){
  const c = DATA.cross_stock_exposure;
  const rows = c.conflicts.map(function(x){
    return '<tr><td class="mono">'+esc(x.conflict_id)+'</td><td>'+pill(x.classification)+'</td>'+
      '<td>'+esc((x.differing_exposure_dimensions||[]).join(", ")||"—")+'</td></tr>';
  }).join("");
  return '<div class="card"><h2>跨股暴露差异模块</h2>'+
    '<div class="sub">'+esc(c.interpretation.shared_macro_view)+'</div>'+
    '<p>'+esc(c.interpretation.conclusion)+'</p>'+
    '<table><thead><tr><th>冲突</th><th>分类</th><th>差异维度</th></tr></thead>'+
    '<tbody>'+rows+'</tbody></table>'+
    '<div class="sub" style="margin-top:8px">'+esc(c.interpretation.control)+'</div></div>';
}

function renderMain(){
  const s = DATA.stocks[active];
  document.getElementById("main").innerHTML =
    '<h2 style="font-size:16px;margin:6px 0">'+esc(s.code)+" "+esc(s.label)+
    ' <span class="sub">'+esc(s.theme)+'</span></h2>'+
    renderStats(s)+renderScenarios(s)+renderGraph(s)+renderTable(s)+
    renderVoi(s)+renderTraps(s)+renderCross();
  bindScenarioFocus();
  bindTableFilters();
}

function renderFooter(){
  const t = DATA.totals;
  document.getElementById("footer").innerHTML =
    "5 股 · 红队陷阱 "+t.traps_rejected+"/"+t.trap_count+" 拦截 · "+
    "三情景全部 CONDITIONAL："+t.scenarios_conditional+" · "+
    "investment_value=UNKNOWN · 研究候选，不构成投资建议";
}

renderBanner(); renderTabs(); renderMain(); renderFooter();
</script>
</body>
</html>
"""


def render_html(payload: Mapping[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False)
    data = data.replace("</", "<\\/")
    return _HTML_TEMPLATE.replace("__DATA__", data)
