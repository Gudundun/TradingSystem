"""IDEA-006 Milestone 3.2 / Package D V2: 7-sector industry supply-demand cards,
strict-PIT dual-database financial hard proxies, real dual-channel official
event anchors (CNINFO + Federal Register / SEC EDGAR + user manual real event),
Batch 4 cyclical Stage-4 gate hooks and high-rally benchmark breakdown.

100% offline.  Every SQLite database is opened with
``sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)`` so no
``-wal`` / ``-shm`` side effects are produced and upstream artifacts stay
byte-identical.

Hard red line: the industry supply axis is NEVER inferred from price moves or
from event shocks.  Price axis, supply axis and event anchors are evaluated
independently and reported side by side.  All cards remain PROPOSED /
human_signed_off=false / live_execution_blocked=true.
"""

from __future__ import annotations

import copy
import json
import math
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from trading_system.market_radar import industry_supply as supply_v1
from trading_system.signal_contracts import adapt_industry_supply_v2

SHANGHAI_TZ = timezone(timedelta(hours=8))
GOVERNANCE = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
}
ADAPTER_MODE = "REAL_HYBRID_IDEA002_MACRO_AND_USER"
SOURCE_ORIGIN_OFFICIAL = "SYSTEM_FETCHED_OFFICIAL"
SOURCE_ORIGIN_USER = "USER_MANUAL_REAL_EVENT"
SOURCE_ORIGIN_CNINFO = "SYSTEM_FETCHED_CNINFO_OFFICIAL"
PIT_FILTER = "notice_date < as_of_date (strict)"
HIGH_RALLY_TOPIC = "高位新鲜样板：已大涨+近距事件冲击 vs 产业供需未逆转"

SOURCE_ORIGIN_LABELS_CN = {
    SOURCE_ORIGIN_OFFICIAL: "系统拉取官方原件（Federal Register / SEC EDGAR / 二级立法线索）",
    SOURCE_ORIGIN_USER: "用户人工录入真实事件（待官方原文与名单核验）",
    SOURCE_ORIGIN_CNINFO: "系统拉取巨潮 CNINFO 真实公告（34 股 + 用户 4 股）",
}
VERIFICATION_LABELS_CN = {
    "VERIFIED_NO_DIRECT_HIT": "核验未直接命中，防误杀",
    "SECONDARY_LEGISLATION_PENDING": "二级立法待签待细则",
    "OFFICIAL_PUBLIC_COMMENT_NOTICE": "官方公开征求意见通知",
    "OFFICIAL_RULE_PUBLISHED": "官方规则已刊登（方向未知）",
    "GENERAL_MACRO_NOT_SECTOR_MAPPED": "宏观公报（未精准映射到 7 板块）",
    "OFFICIAL_RESPONSE_CLUE": "官方回应线索",
    "CROSS_CHECK_REFERENCE_ONLY": "海外算力风向标法定披露（交叉核验参考）",
    "OFFICIAL_DOC_UNMAPPED": "官方原件（未精准映射到 7 板块）",
}
ETF_ISOLATED_TEMPLATE = "hk_internet_etf_isolated"
ETF_ISOLATED_STATUS = "NOT_APPLICABLE_ETF_ISOLATED"
LOW_PROXY_SAMPLE_WARNING = "LOW_PROXY_SAMPLE_WARNING"
BYPASS_INDUSTRY_LABELS = {"汽车": "汽车(未入7板块供需池)"}
UNMAPPED_BYPASS_LABEL = "未映射(未入7板块供需池)"
MACRO_UNMAPPED_BUCKET = "宏观未映射(未入7板块)"

_MOJIBAKE_FIX = {"δ֪": "未知", "ú̿": "煤炭"}


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def load_json(path: str | Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    return data


_CONFIGS_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_LEDGER_V2_PATH = _CONFIGS_DIR / "industry_supply_ledger_v2.json"
DEFAULT_ANCHOR_EVENTS_V2_PATH = _CONFIGS_DIR / "industry_anchor_events_v2.json"


def load_industry_supply_ledger_v2(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_LEDGER_V2_PATH
    return load_json(target)


def load_industry_anchor_events_v2(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_ANCHOR_EVENTS_V2_PATH
    return load_json(target)


def file_sha256(path: str | Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _connect_immutable(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite strictly read-only + immutable (zero -wal/-shm side effects)."""
    path = Path(db_path).as_posix()
    con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    con.execute("PRAGMA query_only=ON")
    return con


def _fix_mojibake(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if value in _MOJIBAKE_FIX:
        return _MOJIBAKE_FIX[value]
    if any(ch in value for ch in ("δ", "֪", "̿")):
        try:
            return value.encode("utf-8").decode("gbk")
        except Exception:
            return value
    return value


def _round_or_none(value: float | None, digits: int = 6) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(value, digits)


def _json_safe(obj: Any) -> Any:
    """Recursively coerce non-finite floats to None for strict JSON output."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


def _prev_year(period: str) -> str:
    y, m, d = period.split("-")
    return f"{int(y) - 1}-{m}-{d}"


# ---------------------------------------------------------------------------
# 1. Dual-database strict-PIT financial hard proxy
# ---------------------------------------------------------------------------


def _load_facts_immutable(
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


def _count_excluded_future_facts(
    con: sqlite3.Connection,
    codes: Sequence[str],
    accounts: Sequence[str],
    as_of_date: str,
) -> int:
    if not codes or not accounts:
        return 0
    code_ph = ",".join("?" * len(codes))
    acc_ph = ",".join("?" * len(accounts))
    sql = (
        "SELECT COUNT(*) FROM standard_facts "
        f"WHERE secucode IN ({code_ph}) AND standard_account IN ({acc_ph}) "
        "AND notice_date IS NOT NULL AND notice_date >= ? AND status='MAPPED' "
        "AND value_num IS NOT NULL"
    )
    return int(con.execute(sql, list(codes) + list(accounts) + [as_of_date]).fetchone()[0])


def _per_stock_latest(
    facts: Mapping[tuple[str, str, str], float],
    codes: Sequence[str],
    periods: Sequence[str],
    template: str,
) -> dict[str, Any]:
    if not periods:
        return {}
    period = periods[-1]
    prev_period = _prev_year(period)
    out: dict[str, dict[str, Any]] = {}
    for code in codes:
        values: dict[str, float | None] = {}
        if template == "bank":
            for key, account in supply_v1.BANK_LEVEL_ACCOUNTS.items():
                values[key] = _round_or_none(facts.get((code, period, account)))
        elif template == "non_financial":
            values["gross_margin"] = _round_or_none(facts.get((code, period, "gross_margin")))
            for key, account in supply_v1.NONFIN_YOY_ACCOUNTS.items():
                cur = facts.get((code, period, account))
                prev = facts.get((code, prev_period, account))
                if cur is None or prev is None or prev <= 0:
                    values[key] = None
                else:
                    values[key] = _round_or_none(cur / prev - 1.0)
        if any(v is not None for v in values.values()):
            out[code] = {"report_date": period, "values": values}
    return out


def load_financial_proxy_v2(
    db_paths: Mapping[str, str | Path],
    ledger: Mapping[str, Any],
    as_of_date: str,
    periods: int = 4,
) -> dict[str, Any]:
    """Aggregate 7-sector PIT financial hard proxies from both IDEA-001 DBs.

    * Both SQLite files are opened with ``mode=ro&immutable=1``.
    * Strict PIT: only ``notice_date < as_of_date`` rows are used.
    * Missing values stay ``MISSING`` (never zero-filled).
    * Bank template isolated: only NIM / NPL / provision coverage.
    * HK internet ETF isolated: all three-statement proxies are
      ``NOT_APPLICABLE_ETF_ISOLATED``.
    * Low proxy sample (< 3 stocks) carries ``LOW_PROXY_SAMPLE_WARNING`` and
      is explicitly not presented as a full-industry median.
    """
    industries = ledger.get("industries", {})
    all_codes: list[str] = []
    for card in industries.values():
        for item in card.get("proxy_codes", []):
            code = item["code"]
            if code not in all_codes:
                all_codes.append(code)
    all_accounts = sorted(
        set(supply_v1.NONFIN_LEVEL_ACCOUNTS.values())
        | set(supply_v1.NONFIN_YOY_ACCOUNTS.values())
        | set(supply_v1.BANK_LEVEL_ACCOUNTS.values())
    )
    facts: dict[tuple[str, str, str], float] = {}
    templates: dict[str, str] = {}
    report_dates_by_code: dict[str, set[str]] = {}
    excluded_total = 0
    source_dbs: list[dict[str, Any]] = []
    per_db_fact_counts: dict[str, int] = {}
    for label, db_path in db_paths.items():
        p = Path(db_path)
        con = _connect_immutable(p)
        try:
            rows = _load_facts_immutable(con, all_codes, all_accounts, as_of_date)
            excluded = _count_excluded_future_facts(con, all_codes, all_accounts, as_of_date)
        finally:
            con.close()
        excluded_total += excluded
        per_db_fact_counts[label] = len(rows)
        source_dbs.append(
            {
                "label": label,
                "path": str(p),
                "exists": p.is_file(),
                "access_mode": "file:...?mode=ro&immutable=1",
                "fact_rows_used": len(rows),
                "future_facts_excluded": excluded,
            }
        )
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

    results: dict[str, dict[str, Any]] = {}
    for industry, card in industries.items():
        codes = [item["code"] for item in card.get("proxy_codes", [])]
        configured_template = card.get("financial_template", "UNKNOWN")
        sample_size = int(card.get("proxy_sample_size", len(codes)))
        coverage_note = card.get("proxy_coverage_note")
        warnings: list[str] = []
        low_sample = sample_size < 3
        if low_sample:
            warnings.append(LOW_PROXY_SAMPLE_WARNING)

        if configured_template == ETF_ISOLATED_TEMPLATE:
            warnings.append(ETF_ISOLATED_STATUS)
            isolation = {
                "applied": True,
                "template": ETF_ISOLATED_TEMPLATE,
                "status": ETF_ISOLATED_STATUS,
                "computed_metrics": [],
                "not_applicable_metrics": list[Any](supply_v1.NONFIN_LEVEL_ACCOUNTS)
                + list(supply_v1.NONFIN_YOY_ACCOUNTS)
                + list(supply_v1.BANK_LEVEL_ACCOUNTS),
                "note": (
                    "港股通互联网 ETF 隔离模板：严禁生搬 A 股三表硬套 ETF，"
                    "三表代理诚实标 NOT_APPLICABLE_ETF_ISOLATED。"
                ),
            }
            results[industry] = {
                "industry": industry,
                "template": ETF_ISOLATED_TEMPLATE,
                "configured_template": configured_template,
                "template_source": "ledger_v2",
                "as_of_date": as_of_date,
                "pit_filter": PIT_FILTER,
                "pit_excluded_future_fact_count": 0,
                "periods": [],
                "metrics": {},
                "missing_metrics": [],
                "template_isolation": isolation,
                "stocks": [],
                "stocks_with_facts": [],
                "per_stock_latest": {},
                "proxy_sample_size": sample_size,
                "proxy_coverage_note": coverage_note,
                "low_proxy_sample_warning": low_sample,
                "warnings": warnings,
                "aggregation_scope": "NOT_APPLICABLE",
                "status": ETF_ISOLATED_STATUS,
            }
            continue

        fact_templates = {templates[c] for c in codes if c in templates}
        if len(fact_templates) == 1:
            resolved_template = next(iter(fact_templates))
            template_source = "standard_facts"
        elif configured_template in ("non_financial", "bank"):
            resolved_template = configured_template
            template_source = "ledger_v2"
        else:
            resolved_template = "UNKNOWN"
            template_source = "UNRESOLVED"
        if fact_templates and configured_template not in fact_templates:
            warnings.append("TEMPLATE_MISMATCH_WITH_STANDARD_FACTS")

        period_pool: set[str] = set()
        for code in codes:
            period_pool |= report_dates_by_code.get(code, set())
        selected_periods = sorted(period_pool)[-periods:]
        metrics: dict[str, dict[str, Any]] = {}
        if resolved_template == "bank":
            for metric_key, account in supply_v1.BANK_LEVEL_ACCOUNTS.items():
                metrics[metric_key] = supply_v1._series_metric(
                    facts, codes, selected_periods, account, False
                )
            isolation = {
                "applied": True,
                "template": "bank",
                "computed_metrics": list[Any](supply_v1.BANK_LEVEL_ACCOUNTS),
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
        elif resolved_template == "non_financial":
            for metric_key, account in supply_v1.NONFIN_LEVEL_ACCOUNTS.items():
                metrics[metric_key] = supply_v1._series_metric(
                    facts, codes, selected_periods, account, False
                )
            for metric_key, account in supply_v1.NONFIN_YOY_ACCOUNTS.items():
                metrics[metric_key] = supply_v1._series_metric(
                    facts, codes, selected_periods, account, True
                )
            isolation = {
                "applied": True,
                "template": "non_financial",
                "computed_metrics": list[Any](supply_v1.NONFIN_LEVEL_ACCOUNTS)
                + list(supply_v1.NONFIN_YOY_ACCOUNTS),
                "not_applicable_metrics": list[Any](supply_v1.BANK_LEVEL_ACCOUNTS),
                "note": "非金融模板聚合毛利率/合同负债同比/资本开支同比/存货同比；不算银行指标。",
            }
        else:
            isolation = {
                "applied": False,
                "template": resolved_template,
                "note": "无法解析行业模板；所有指标保持 MISSING。",
            }
        if sample_size == 1:
            aggregation_scope = "SINGLE_STOCK_OBSERVATION_NOT_INDUSTRY_MEDIAN"
        elif sample_size == 2:
            aggregation_scope = "TWO_STOCK_OBSERVATION_NOT_INDUSTRY_MEDIAN"
        elif sample_size >= 3:
            aggregation_scope = "INDUSTRY_PROXY_MEDIAN"
        else:
            aggregation_scope = "NOT_APPLICABLE"
        missing_metrics = [k for k, v in metrics.items() if v.get("status") == "MISSING"]
        stocks_with_facts = sorted(
            c
            for c in codes
            if any((c, p, a) in facts for p in selected_periods for a in all_accounts)
        )
        if not metrics or len(missing_metrics) == len(metrics):
            status = "MISSING"
        elif len(missing_metrics) == 0:
            status = "COMPUTED"
        else:
            status = "PARTIAL"
        results[industry] = {
            "industry": industry,
            "template": resolved_template,
            "configured_template": configured_template,
            "template_source": template_source,
            "as_of_date": as_of_date,
            "pit_filter": PIT_FILTER,
            "pit_excluded_future_fact_count": excluded_total,
            "periods": selected_periods,
            "metrics": metrics,
            "missing_metrics": missing_metrics,
            "template_isolation": isolation,
            "stocks": codes,
            "stocks_with_facts": stocks_with_facts,
            "per_stock_latest": _per_stock_latest(
                facts, codes, selected_periods, resolved_template
            ),
            "proxy_sample_size": sample_size,
            "proxy_coverage_note": coverage_note,
            "low_proxy_sample_warning": low_sample,
            "warnings": warnings,
            "aggregation_scope": aggregation_scope,
            "status": status,
        }

    return {
        "schema": "idea006.financial-hard-proxy@0.2",
        "as_of_date": as_of_date,
        "pit_filter": PIT_FILTER,
        "source_dbs": source_dbs,
        "per_db_fact_counts": per_db_fact_counts,
        "industries": results,
        "governance": dict[str, Any](GOVERNANCE),
    }


# ---------------------------------------------------------------------------
# 2. Evidence conflict check (V1 rule + low-sample / ETF honesty warnings)
# ---------------------------------------------------------------------------


def check_evidence_conflict_v2(
    supply_card: Mapping[str, Any],
    financial_proxy: Mapping[str, Any],
    conflict_rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    template = financial_proxy.get("template", "UNKNOWN")
    sample_size = int(financial_proxy.get("proxy_sample_size", 0))
    warnings: list[str] = []
    base: dict[str, Any]
    if template == ETF_ISOLATED_TEMPLATE:
        base = {
            "status": ETF_ISOLATED_STATUS,
            "rule": "ETF_ISOLATED",
            "reasons": [],
            "components": {},
            "note": "港股通互联网 ETF 隔离模板：不套用 A 股三表/银行指标冲突规则。",
        }
        warnings.append(ETF_ISOLATED_STATUS)
    else:
        base = copy.deepcopy(
            supply_v1.check_evidence_conflict(supply_card, financial_proxy, conflict_rules)
        )
    if sample_size < 3:
        warnings.append(LOW_PROXY_SAMPLE_WARNING)
    base["proxy_sample_size"] = sample_size
    base["proxy_coverage_note"] = financial_proxy.get("proxy_coverage_note")
    base["low_proxy_sample_warning"] = sample_size < 3
    base["warnings"] = warnings
    return base


# ---------------------------------------------------------------------------
# 3. Channel A: real CNINFO announcements from two immutable SQLite archives
# ---------------------------------------------------------------------------


def _cutoff_dt(as_of_date: str, cutoff_mode: str) -> datetime:
    as_of = supply_v1._parse_date(as_of_date)
    if as_of is None:
        raise ValueError(f"invalid as_of_date: {as_of_date!r}")
    if cutoff_mode == "DATE_STRICT":
        return datetime(as_of.year, as_of.month, as_of.day, 0, 0, 0, tzinfo=SHANGHAI_TZ)
    return datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, 999999, tzinfo=SHANGHAI_TZ)


def load_cninfo_channel_a(
    db_specs: Sequence[Mapping[str, Any]],
    ledger: Mapping[str, Any],
    as_of_date: str,
    *,
    cutoff_mode: str = "END_OF_DAY",
    recent_substantive_days: int = 60,
    substantive_excluded_actions: Sequence[str] = (
        "GOVERNANCE_ROUTINE",
        "OTHER_UNCLASSIFIED",
    ),
) -> dict[str, Any]:
    """Read both CNINFO archives read-only and bucket into the 7 sectors."""
    code_to_industry: dict[str, str] = {}
    code_to_name: dict[str, str] = {}
    for industry, card in ledger.get("industries", {}).items():
        for item in card.get("proxy_codes", []):
            code6 = item["code"].split(".")[0]
            code_to_industry[code6] = industry
            code_to_name[code6] = item.get("name", item["code"])
    pilot_industries = list(ledger.get("industries", {}).keys())
    cutoff = _cutoff_dt(as_of_date, cutoff_mode)
    recent_floor = cutoff - timedelta(days=recent_substantive_days)
    substantive_excluded = set(substantive_excluded_actions)

    events: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    source_dbs: list[dict[str, Any]] = []
    for spec in db_specs:
        label = spec.get("label", "CNINFO")
        db_path = Path(spec["path"])
        con = _connect_immutable(db_path)
        try:
            rows = con.execute(
                "SELECT announcement_id, sec_code, sec_name, title, first_public_at, "
                "first_public_precision, action_tag, intake_tier, candidate_change_flag, "
                "source_id FROM raw_announcements"
            ).fetchall()
        finally:
            con.close()
        source_dbs.append(
            {
                "label": label,
                "path": str(db_path),
                "exists": db_path.is_file(),
                "access_mode": "file:...?mode=ro&immutable=1",
                "raw_announcement_rows": len(rows),
            }
        )
        for (
            announcement_id,
            sec_code,
            sec_name,
            title,
            first_public_at,
            precision,
            action_tag,
            intake_tier,
            candidate_change_flag,
            source_id,
        ) in rows:
            sector = code_to_industry.get(sec_code)
            bypass = []
            if sector is None:
                # 002048 (宁波华翔) / 002594 (比亚迪) are autos, outside the 7 sectors.
                if sec_code in ("002048", "002594"):
                    bypass = [BYPASS_INDUSTRY_LABELS["汽车"]]
                else:
                    bypass = [UNMAPPED_BYPASS_LABEL]
            pit_status, pit_reason = supply_v1.pit_status_for(
                first_public_at or "", precision or "UNKNOWN", as_of_date, cutoff_mode
            )
            item = {
                "event_id": f"CNINFO::{announcement_id}",
                "announcement_id": announcement_id,
                "source_channel": "IDEA002_CNINFO_REAL_DUAL_ARCHIVE",
                "source_origin": SOURCE_ORIGIN_CNINFO,
                "seed_label": "IDEA002_CNINFO_REAL_OFFICIAL",
                "sec_code": sec_code,
                "sec_code_full": f"{sec_code}.{'SH' if sec_code.startswith(('6', '9')) else 'SZ'}",
                "sec_name": sec_name,
                "subject_refs": [f"{sec_code}.{'SH' if sec_code.startswith(('6', '9')) else 'SZ'}"],
                "title": title,
                "first_public_at": first_public_at,
                "time_precision": precision,
                "pit_status": pit_status,
                "pit_reason": pit_reason,
                "action": action_tag,
                "action_label_cn": supply_v1.ACTION_LABELS_CN.get(action_tag, "其他未分类"),
                "intake_tier": intake_tier,
                "candidate_change_flag": candidate_change_flag,
                "source_id": source_id,
                "target_industries": [sector] if sector else [],
                "bypass_industries": bypass,
                "transmission_direction": "UNKNOWN",
                "direction_label_cn": supply_v1.DIRECTION_LABELS_CN["UNKNOWN"],
                "direction_status": "UNVERIFIED_NO_DIRECTION",
                "conclude_alone_allowed": False,
                "is_active": pit_status == "PIT_OK",
                "source_db": str(db_path),
            }
            if pit_status == "PIT_OK":
                events.append(item)
            else:
                excluded_item = {
                    "event_id": item["event_id"],
                    "announcement_id": announcement_id,
                    "source_channel": "IDEA002_CNINFO_REAL_DUAL_ARCHIVE",
                    "source_origin": SOURCE_ORIGIN_CNINFO,
                    "seed_label": "IDEA002_CNINFO_REAL_OFFICIAL",
                    "sec_code": sec_code,
                    "sec_name": sec_name,
                    "first_public_at": first_public_at,
                    "time_precision": precision,
                    "action": action_tag,
                    "action_label_cn": item["action_label_cn"],
                    "target_industries": item["target_industries"],
                    "bypass_industries": bypass,
                    "reason": pit_reason,
                    "conclude_alone_allowed": False,
                    "source_db": str(db_path),
                }
                excluded.append(excluded_item)

    buckets: dict[str, dict[str, Any]] = {}

    def _bucket(name: str) -> dict[str, Any]:
        if name not in buckets:
            buckets[name] = {
                "industry": name,
                "is_pilot": name in pilot_industries,
                "total": 0,
                "substantive": 0,
                "routine": 0,
                "unclassified": 0,
                "excluded_count": 0,
                "by_action": {},
                "by_code": {},
                "recent_substantive": [],
                "recent_substantive_count": 0,
            }
        return buckets[name]

    for name in pilot_industries:
        _bucket(name)
    for ev in events:
        names = list(ev["target_industries"]) + list(ev["bypass_industries"])
        if not names:
            names = [UNMAPPED_BYPASS_LABEL]
        action = ev["action"]
        for name in names:
            b = _bucket(name)
            b["total"] += 1
            b["by_action"][action] = b["by_action"].get(action, 0) + 1
            b["by_code"][ev["sec_code_full"]] = b["by_code"].get(ev["sec_code_full"], 0) + 1
            if action in substantive_excluded:
                if action == "GOVERNANCE_ROUTINE":
                    b["routine"] += 1
                else:
                    b["unclassified"] += 1
            else:
                b["substantive"] += 1
                dt = supply_v1._parse_dt(ev["first_public_at"])
                if dt is not None and recent_floor <= dt <= cutoff:
                    b["recent_substantive"].append(
                        {
                            "event_id": ev["event_id"],
                            "date": ev["first_public_at"][:10],
                            "first_public_at": ev["first_public_at"],
                            "sec_code": ev["sec_code_full"],
                            "sec_name": ev["sec_name"],
                            "action": action,
                            "action_label_cn": ev["action_label_cn"],
                            "title": ev["title"],
                        }
                    )
    for ex in excluded:
        names = list(ex["target_industries"]) + list(ex["bypass_industries"])
        if not names:
            names = [UNMAPPED_BYPASS_LABEL]
        for name in names:
            _bucket(name)["excluded_count"] += 1
    for b in buckets.values():
        b["recent_substantive"].sort(key=lambda x: x["first_public_at"], reverse=True)
        b["recent_substantive_count"] = len(b["recent_substantive"])
        b["recent_substantive"] = b["recent_substantive"][:12]
        b["by_action_labeled"] = {
            k: {"count": v, "label_cn": supply_v1.ACTION_LABELS_CN.get(k, "其他未分类")}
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
            k: {"count": v, "label_cn": supply_v1.ACTION_LABELS_CN.get(k, "其他未分类")}
            for k, v in sorted(action_counts.items(), key=lambda kv: -kv[1])
        },
    }
    return {
        "source_channel": "IDEA002_CNINFO_REAL_DUAL_ARCHIVE",
        "source_label": "两库 CNINFO 真实公告流（34 股 + 用户 4 股）",
        "source_origin": SOURCE_ORIGIN_CNINFO,
        "source_dbs": source_dbs,
        "as_of_date": as_of_date,
        "cutoff_mode": cutoff_mode,
        "recent_window_days": recent_substantive_days,
        "events": events,
        "excluded": excluded,
        "by_industry": by_industry,
        "bypass_buckets": bypass_buckets,
        "summary": summary,
        "noise_layers": {
            "substantive_actions": sorted(set(action_counts) - substantive_excluded),
            "routine_actions": ["GOVERNANCE_ROUTINE"],
            "unclassified_actions": ["OTHER_UNCLASSIFIED"],
            "dropped_events": 0,
            "note": "全量事件均保留；substantive/routine/unclassified 仅分层统计，不静默删除。",
        },
        "conclude_alone_allowed": False,
        "governance": dict[str, Any](GOVERNANCE),
    }


# ---------------------------------------------------------------------------
# 4. Channel B: real official macro docs + real user manual event
# ---------------------------------------------------------------------------


def _origin_stats(
    origin: str, events: Sequence[Mapping[str, Any]], excluded: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    by_direction: dict[str, int] = {}
    by_industry: dict[str, int] = {}
    by_verification_status: dict[str, int] = {}
    for ev in events:
        d = ev.get("transmission_direction", "UNKNOWN")
        by_direction[d] = by_direction.get(d, 0) + 1
        targets = ev.get("target_industries") or [MACRO_UNMAPPED_BUCKET]
        for ind in targets:
            by_industry[ind] = by_industry.get(ind, 0) + 1
        vs = ev.get("verification_status")
        if vs:
            by_verification_status[vs] = by_verification_status.get(vs, 0) + 1
    return {
        "source_origin": origin,
        "label_cn": SOURCE_ORIGIN_LABELS_CN.get(origin, origin),
        "active": len(events),
        "excluded": len(excluded),
        "event_ids": [e.get("event_id") for e in events],
        "excluded_event_ids": [e.get("event_id") for e in excluded],
        "by_direction": by_direction,
        "by_industry": by_industry,
        "by_verification_status": by_verification_status,
        "all_conclude_alone_allowed_false": all(
            e.get("conclude_alone_allowed") is False for e in events
        ),
        "events": list[Any](events),
        "excluded_events": list[Any](excluded),
    }


def load_macro_official_events(
    macro_db_path: str | Path,
    workbench_path: str | Path,
    anchor_config: Mapping[str, Any],
    as_of_date: str,
    cutoff_mode: str = "END_OF_DAY",
) -> dict[str, Any]:
    """Load real official records (Federal Register / SEC EDGAR / L2 clues)."""
    adapter_cfg = anchor_config.get("adapter", {})
    mappings = {m["doc_id"]: m for m in adapter_cfg.get("official_document_mappings", [])}
    default_map = adapter_cfg.get("official_doc_default_mapping", {})
    excluded_systems = set(default_map.get("excluded_source_systems", ["CNINFO_LINKED"]))
    allowed_tiers = set(
        default_map.get(
            "evidence_tiers",
            [
                "L1_OFFICIAL_FEDERAL_REGISTER",
                "L1_OFFICIAL_SEC_EDGAR",
                "L2_LEGISLATIVE_CLUE_PENDING_RULE",
            ],
        )
    )
    workbench: dict[str, Any] = {}
    if Path(workbench_path).is_file():
        workbench = load_json(workbench_path)
    audit = workbench.get("entity_list_2026_26009_audit", {}) if workbench else {}

    con = _connect_immutable(macro_db_path)
    try:
        timeline_doc_ids = [
            r[0] for r in con.execute("SELECT DISTINCT doc_id FROM storyline_events").fetchall()
        ]
        # Restrict to official non-CNINFO tiers + explicit config mappings.
        tier_rows = con.execute(
            "SELECT doc_id, source_system, evidence_tier FROM official_docs"
        ).fetchall()
        doc_meta = {r[0]: (r[1], r[2]) for r in tier_rows}
        candidate_ids = []
        for doc_id in list(mappings.keys()) + timeline_doc_ids:
            if doc_id in candidate_ids:
                continue
            if doc_id not in doc_meta:
                continue
            system, tier = doc_meta[doc_id]
            if system in excluded_systems or tier not in allowed_tiers:
                continue
            candidate_ids.append(doc_id)
        events: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        missing: list[str] = []
        for doc_id in candidate_ids:
            row = con.execute(
                "SELECT doc_id, source_system, evidence_tier, agency_or_issuer, doc_type, "
                "document_number, title, abstract, publication_date, publication_precision, "
                "effective_on, body_fetch_status, body_char_count FROM official_docs "
                "WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
            if row is None:
                missing.append(doc_id)
                continue
            (
                doc_id,
                source_system,
                evidence_tier,
                agency,
                doc_type,
                document_number,
                title,
                abstract,
                publication_date,
                publication_precision,
                effective_on,
                body_fetch_status,
                body_char_count,
            ) = row
            mapping = mappings.get(doc_id)
            if mapping is None:
                if source_system == "SEC_EDGAR":
                    mapping = {
                        "target_industries": list[Any](
                            default_map.get("sec_edgar_target_industries", ["通信", "半导体"])
                        ),
                        "verification_status": default_map.get(
                            "sec_edgar_verification_status",
                            "CROSS_CHECK_REFERENCE_ONLY",
                        ),
                        "verification_note": default_map.get("sec_edgar_verification_note", ""),
                        "transmission_direction": "UNKNOWN",
                        "scope": "INDUSTRY",
                        "persistence": "SINGLE",
                        "path_clarity": "CROSS_CHECK_REFERENCE_ONLY",
                        "novelty": "REPEAT",
                        "change_type": "ORIGINAL",
                        "anchor_entity": document_number or doc_id,
                        "source_family": default_map.get(
                            "sec_edgar_source_family", "OVERSEAS_SEC_EDGAR_FILING"
                        ),
                    }
                else:
                    mapping = {
                        "target_industries": [],
                        "verification_status": default_map.get(
                            "default_unmapped_verification_status",
                            "OFFICIAL_DOC_UNMAPPED",
                        ),
                        "verification_note": "官方原件未精准映射到 7 板块，诚实放入宏观未映射桶。",
                        "transmission_direction": "UNKNOWN",
                        "scope": "MACRO",
                        "persistence": "SINGLE",
                        "path_clarity": "OFFICIAL_DOC_UNMAPPED",
                        "novelty": "REPEAT",
                        "change_type": "ORIGINAL",
                        "anchor_entity": document_number or doc_id,
                        "source_family": "OVERSEAS_OFFICIAL_DOC",
                    }
            verification_status = mapping.get("verification_status", "OFFICIAL_DOC_UNMAPPED")
            verification_note = mapping.get("verification_note", "")
            pit_status, pit_reason = supply_v1.pit_status_for(
                publication_date or "",
                publication_precision or "UNKNOWN",
                as_of_date,
                cutoff_mode,
            )
            event_id = doc_id
            base = {
                "event_id": event_id,
                "source_channel": "IDEA002_MACRO_OFFICIAL_AND_USER",
                "source_origin": SOURCE_ORIGIN_OFFICIAL,
                "source_origin_label_cn": SOURCE_ORIGIN_LABELS_CN[SOURCE_ORIGIN_OFFICIAL],
                "seed_label": SOURCE_ORIGIN_OFFICIAL,
                "source_schema": "idea002.macro-official-doc@0.1",
                "source_system": source_system,
                "evidence_tier": evidence_tier,
                "agency_or_issuer": agency,
                "doc_type": doc_type,
                "document_number": document_number,
                "title": title,
                "summary": title,
                "abstract": (abstract or "")[:600],
                "occurred_at": effective_on or publication_date,
                "first_public_at": publication_date,
                "time_precision": publication_precision,
                "effective_on": effective_on,
                "body_fetch_status": body_fetch_status,
                "body_char_count": body_char_count,
                "pit_status": pit_status,
                "pit_reason": pit_reason,
                "scope": mapping.get("scope", "INDUSTRY"),
                "persistence": mapping.get("persistence", "INSTITUTIONAL"),
                "path_clarity": mapping.get("path_clarity", "UNKNOWN"),
                "novelty": mapping.get("novelty", "NEW"),
                "change_type": mapping.get("change_type", "ORIGINAL"),
                "anchor_entity": mapping.get("anchor_entity", document_number or doc_id),
                "target_industries": list[Any](mapping.get("target_industries", [])),
                "transmission_direction": mapping.get("transmission_direction", "UNKNOWN"),
                "direction_label_cn": supply_v1.DIRECTION_LABELS_CN.get(
                    mapping.get("transmission_direction", "UNKNOWN"), "未知"
                ),
                "source_family": mapping.get("source_family", "OVERSEAS_OFFICIAL_DOC"),
                "verification_status": verification_status,
                "verification_label_cn": mapping.get("verification_label_cn")
                or VERIFICATION_LABELS_CN.get(verification_status, verification_status),
                "verification_note": verification_note,
                "conclude_alone_allowed": False,
                "is_active": pit_status == "PIT_OK",
            }
            if doc_id == adapter_cfg.get("macro_audit_doc_id", "fr::2026-26009"):
                screening = []
                for row_s in audit.get("screening_table", []):
                    screening.append(
                        {
                            "target_id": row_s.get("target_id"),
                            "target_name_zh": row_s.get("target_name_zh"),
                            "target_category": row_s.get("target_category"),
                            "stock_code": row_s.get("stock_code"),
                            "matched": bool(row_s.get("matched")),
                            "match_count": int(row_s.get("match_count", 0)),
                        }
                    )
                base["official_audit"] = {
                    "document_number": audit.get("document_number", document_number),
                    "publication_date": audit.get("publication_date"),
                    "effective_on": audit.get("effective_on"),
                    "total_targets_screened": audit.get("total_targets_screened"),
                    "total_targets_matched": audit.get("total_targets_matched"),
                    "a_share_and_optical_direct_hit": bool(
                        audit.get("a_share_and_optical_direct_hit", False)
                    ),
                    "direct_hit": bool(audit.get("a_share_and_optical_direct_hit", False)),
                    "china_added_entities": list[Any](audit.get("china_added_entities", [])),
                    "conclusion_zh": audit.get("conclusion_zh"),
                    "screening_table": screening,
                    "dongshan_precision_matched": next(
                        (
                            bool(r["matched"])
                            for r in screening
                            if r.get("target_id") == "dongshan_precision"
                        ),
                        None,
                    ),
                    "optical_keywords_matched": [
                        r["target_id"]
                        for r in screening
                        if str(r.get("target_category", "")).startswith("INDUSTRY_KEYWORD")
                        and r.get("matched")
                    ],
                }
            if pit_status == "PIT_OK":
                events.append(base)
            else:
                excluded_item = {
                    "event_id": event_id,
                    "source_channel": "IDEA002_MACRO_OFFICIAL_AND_USER",
                    "source_origin": SOURCE_ORIGIN_OFFICIAL,
                    "seed_label": SOURCE_ORIGIN_OFFICIAL,
                    "source_system": source_system,
                    "evidence_tier": evidence_tier,
                    "document_number": document_number,
                    "title": title,
                    "first_public_at": publication_date,
                    "time_precision": publication_precision,
                    "target_industries": base["target_industries"],
                    "verification_status": verification_status,
                    "transmission_direction": base["transmission_direction"],
                    "reason": pit_reason,
                    "conclude_alone_allowed": False,
                }
                excluded.append(excluded_item)
    finally:
        con.close()

    events.sort(key=lambda e: (e.get("first_public_at") or "", e.get("event_id") or ""))
    excluded.sort(key=lambda e: (e.get("first_public_at") or "", e.get("event_id") or ""))
    return {
        "events": events,
        "excluded": excluded,
        "missing_docs": missing,
        "macro_storyline_context": {
            "storyline_id": (workbench.get("storyline") or {}).get("storyline_id"),
            "title": (workbench.get("storyline") or {}).get("title"),
            "category": (workbench.get("storyline") or {}).get("category"),
            "regime_stage": (workbench.get("storyline") or {}).get("regime_stage"),
            "regime_stage_zh": (workbench.get("storyline") or {}).get("regime_stage_zh"),
            "transmission_direction": (workbench.get("storyline") or {}).get(
                "transmission_direction"
            ),
            "conclude_alone_allowed": False,
            "summary_zh": (workbench.get("storyline") or {}).get("summary_zh"),
            "a_share_check": (workbench.get("storyline") or {}).get("a_share_check", []),
        },
        "official_source_coverage": workbench.get("official_source_coverage", {}),
    }


def load_user_manual_events(
    user_anchor_path: str | Path,
    as_of_date: str,
    cutoff_mode: str = "END_OF_DAY",
) -> dict[str, Any]:
    """Load real user manual anchor events read-only with strict PIT."""
    path = Path(user_anchor_path)
    data = load_json(path)
    events: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for event in data.get("events", []):
        normalized, excluded_entry = supply_v1._normalize_manual_event(
            event, as_of_date, cutoff_mode
        )
        if excluded_entry is not None:
            item = dict(excluded_entry)
            item.update(
                {
                    "source_channel": "IDEA002_MACRO_OFFICIAL_AND_USER",
                    "source_origin": SOURCE_ORIGIN_USER,
                    "source_origin_label_cn": SOURCE_ORIGIN_LABELS_CN[SOURCE_ORIGIN_USER],
                    "seed_label": SOURCE_ORIGIN_USER,
                    "conclude_alone_allowed": False,
                    "pit_status": "PIT_BLOCKED",
                    "reason": excluded_entry.get("reason", "PIT_BLOCKED"),
                    "is_active": False,
                }
            )
            excluded.append(item)
        elif normalized is not None:
            item = dict(normalized)
            item.update(
                {
                    "source_channel": "IDEA002_MACRO_OFFICIAL_AND_USER",
                    "source_origin": SOURCE_ORIGIN_USER,
                    "source_origin_label_cn": SOURCE_ORIGIN_LABELS_CN[SOURCE_ORIGIN_USER],
                    "seed_label": SOURCE_ORIGIN_USER,
                    "direction_label_cn": supply_v1.DIRECTION_LABELS_CN.get(
                        item.get("transmission_direction", "UNKNOWN"), "未知"
                    ),
                    "verification_status": "USER_MANUAL_PENDING_OFFICIAL_VERIFICATION",
                    "verification_label_cn": "人工录入真实事件（官方原文与名单待核验）",
                    "verification_note": (
                        "用户 2026-12-22 盘后人工录入的真实事件锚；"
                        "官方原始法案文本与受影响个股清单待后续核验；不单独形成交易结论。"
                    ),
                    "conclude_alone_allowed": False,
                    "is_active": True,
                }
            )
            events.append(item)
    return {
        "source_path": str(path),
        "seed_label": data.get("seed_label", SOURCE_ORIGIN_USER),
        "events": events,
        "excluded": excluded,
    }


def load_channel_b(
    anchor_config: Mapping[str, Any],
    workspace: str | Path,
    as_of_date: str,
    cutoff_mode: str = "END_OF_DAY",
) -> dict[str, Any]:
    adapter_cfg = anchor_config.get("adapter", {})
    ws = Path(workspace)
    macro_db = (ws / adapter_cfg["macro_storylines_db_path"]).resolve()
    workbench = (ws / adapter_cfg["macro_storyline_workbench_path"]).resolve()
    user_path = (ws / adapter_cfg["user_anchor_events_path"]).resolve()
    official = load_macro_official_events(
        macro_db, workbench, anchor_config, as_of_date, cutoff_mode
    )
    user = load_user_manual_events(user_path, as_of_date, cutoff_mode)
    events = official["events"] + user["events"]
    excluded = official["excluded"] + user["excluded"]
    events.sort(key=lambda e: (e.get("first_public_at") or "", e.get("event_id") or ""))
    excluded.sort(key=lambda e: (e.get("first_public_at") or "", e.get("event_id") or ""))
    by_origin = {
        SOURCE_ORIGIN_OFFICIAL: _origin_stats(
            SOURCE_ORIGIN_OFFICIAL, official["events"], official["excluded"]
        ),
        SOURCE_ORIGIN_USER: _origin_stats(SOURCE_ORIGIN_USER, user["events"], user["excluded"]),
    }
    by_direction: dict[str, int] = {}
    for ev in events:
        d = ev.get("transmission_direction", "UNKNOWN")
        by_direction[d] = by_direction.get(d, 0) + 1
    by_industry: dict[str, dict[str, Any]] = {
        ind: {"active": 0, "excluded": 0, "event_ids": []}
        for ind in adapter_cfg.get("pilot_industries", [])
    }
    for ev in events:
        for ind in ev.get("target_industries", []):
            bucket = by_industry.setdefault(ind, {"active": 0, "excluded": 0, "event_ids": []})
            bucket["active"] += 1
            bucket["event_ids"].append(ev.get("event_id"))
    for ev in excluded:
        for ind in ev.get("target_industries", []):
            bucket = by_industry.setdefault(ind, {"active": 0, "excluded": 0, "event_ids": []})
            bucket["excluded"] += 1
    return {
        "source_channel": "IDEA002_MACRO_OFFICIAL_AND_USER",
        "adapter_mode": ADAPTER_MODE,
        "as_of_date": as_of_date,
        "cutoff_mode": cutoff_mode,
        "conclude_alone_allowed": False,
        "source_origins": [SOURCE_ORIGIN_OFFICIAL, SOURCE_ORIGIN_USER],
        "events": events,
        "excluded": excluded,
        "by_source_origin": by_origin,
        "summary": {
            "active": len(events),
            "excluded": len(excluded),
            "by_origin": {
                SOURCE_ORIGIN_OFFICIAL: {
                    "active": by_origin[SOURCE_ORIGIN_OFFICIAL]["active"],
                    "excluded": by_origin[SOURCE_ORIGIN_OFFICIAL]["excluded"],
                },
                SOURCE_ORIGIN_USER: {
                    "active": by_origin[SOURCE_ORIGIN_USER]["active"],
                    "excluded": by_origin[SOURCE_ORIGIN_USER]["excluded"],
                },
            },
            "by_direction": by_direction,
            "by_industry": by_industry,
            "source_origin_isolation": True,
            "all_conclude_alone_allowed_false": all(
                e.get("conclude_alone_allowed") is False for e in list(events) + list(excluded)
            ),
        },
        "macro_storyline_context": official["macro_storyline_context"],
        "official_source_coverage": official["official_source_coverage"],
        "missing_official_docs": official["missing_docs"],
        "governance": dict[str, Any](GOVERNANCE),
    }


def load_real_hybrid_anchors(
    anchor_config: Mapping[str, Any],
    ledger: Mapping[str, Any],
    workspace: str | Path,
    as_of_date: str,
    cutoff_mode: str = "END_OF_DAY",
) -> dict[str, Any]:
    """Unified V2 two-channel adapter result."""
    adapter_cfg = anchor_config.get("adapter", {})
    ws = Path(workspace)
    cninfo_specs = [
        {
            "label": "IDEA002_CNINFO_REAL_34",
            "path": (ws / adapter_cfg["cninfo_event_archive_path"]).resolve(),
        },
        {
            "label": "IDEA002_USER_WATCHLIST_4",
            "path": (ws / adapter_cfg["user_cninfo_event_archive_path"]).resolve(),
        },
    ]
    channel_a = load_cninfo_channel_a(
        cninfo_specs,
        ledger,
        as_of_date,
        cutoff_mode=cutoff_mode,
        recent_substantive_days=int(adapter_cfg.get("recent_substantive_days", 60)),
        substantive_excluded_actions=adapter_cfg.get(
            "substantive_excluded_actions",
            ("GOVERNANCE_ROUTINE", "OTHER_UNCLASSIFIED"),
        ),
    )
    channel_b = load_channel_b(anchor_config, ws, as_of_date, cutoff_mode)
    all_events = channel_a["events"] + channel_b["events"]
    all_excluded = channel_a["excluded"] + channel_b["excluded"]
    return {
        "adapter_mode": ADAPTER_MODE,
        "as_of_date": as_of_date,
        "cutoff_mode": cutoff_mode,
        "conclude_alone_allowed": False,
        "channel_a_cninfo": channel_a,
        "channel_b_official_and_user": channel_b,
        "by_source_origin": channel_b["by_source_origin"],
        "events": all_events,
        "excluded": all_excluded,
        "summary": {
            "channel_a_total": channel_a["summary"]["total"],
            "channel_a_excluded": channel_a["summary"]["excluded"],
            "channel_b_active": channel_b["summary"]["active"],
            "channel_b_excluded": channel_b["summary"]["excluded"],
            "channel_b_by_source_origin": channel_b["summary"]["by_origin"],
            "total_active": len(all_events),
            "total_excluded": len(all_excluded),
            "conclude_alone_allowed": False,
        },
        "governance": dict[str, Any](GOVERNANCE),
    }


# ---------------------------------------------------------------------------
# 5. Price axis (latest 30-industry radar), graceful PRICE_AXIS_MISSING
# ---------------------------------------------------------------------------


def _missing_price_state(reason: str, note: str) -> dict[str, Any]:
    return {
        "status": "PRICE_AXIS_MISSING",
        "reason": reason,
        "note": note,
        "date": None,
        "close": None,
        "ma20": None,
        "rs20": None,
        "proxy_four_state": None,
        "engine_four_state": None,
        "scenario_states": {},
        "top_stagnation": {"triggered": False, "reasons": [], "gain_from_low": None},
        "tail_ebb": {"tail_ebb_warning": False},
        "pullback_depth": None,
        "daily_return": None,
        "price_series": None,
        "claim_scope": None,
        "amount_status": None,
    }


def _normalize_price_state(
    raw: Mapping[str, Any], *, source: str, date_value: str | None, industry_name: str
) -> dict[str, Any]:
    proxy = raw.get("proxy") if isinstance(raw.get("proxy"), dict) else {}
    tail_ebb = raw.get("tail_ebb") if isinstance(raw.get("tail_ebb"), dict) else {}
    return {
        "status": "OK",
        "source": source,
        "date": date_value or raw.get("date"),
        "close": raw.get("close"),
        "ma20": raw.get("ma20"),
        "rs20": raw.get("rs20"),
        "proxy_four_state": _fix_mojibake(raw.get("proxy_four_state")),
        "engine_four_state": _fix_mojibake(raw.get("engine_four_state")),
        "scenario_states": dict(raw.get("scenario_states") or {}),
        "top_stagnation": dict(
            raw.get("top_stagnation") or {"triggered": False, "reasons": [], "gain_from_low": None}
        ),
        "tail_ebb": {
            "tail_ebb_warning": bool(
                (tail_ebb if isinstance(tail_ebb, Mapping) else {}).get(
                    "tail_ebb_warning",
                    (proxy if isinstance(proxy, Mapping) else {}).get("tail_ebb_warning", False),
                )
            )
        },
        "pullback_depth": raw.get("pullback_depth"),
        "daily_return": raw.get("daily_return"),
        "price_series": raw.get("price_series")
        or raw.get("code")
        or raw.get("source_price_series"),
        "claim_scope": raw.get("claim_scope"),
        "amount_status": raw.get("amount_status"),
        "raw_industry_name": industry_name,
    }


def load_price_axis(
    radar_latest_path: str | Path,
    ledger: Mapping[str, Any],
) -> dict[str, Any]:
    """Read the latest 30-industry radar overlay; graceful PRICE_AXIS_MISSING."""
    path = Path(radar_latest_path)
    result: dict[str, Any] = {
        "source_path": str(path),
        "source_exists": path.is_file(),
        "latest_date": None,
        "thirty_industry_count": 0,
        "thirty_industry_snapshot": [],
        "by_industry": {},
        "error": None,
    }
    rows_by_name: dict[str, dict[str, Any]] = {}
    pilot_latest: dict[str, dict[str, Any]] = {}
    if path.is_file():
        try:
            data = load_json(path)
            result["latest_date"] = data.get("latest_date") or (
                data.get("latest_snapshot") or {}
            ).get("date")
            rows = data.get("radar_latest_rows", [])
            result["thirty_industry_count"] = len(rows)
            for row in rows:
                name = _fix_mojibake(row.get("name"))
                rows_by_name[name] = row
                result["thirty_industry_snapshot"].append(
                    {
                        "name": name,
                        "code": row.get("code"),
                        "date": row.get("date"),
                        "close": row.get("close"),
                        "ma20": row.get("ma20"),
                        "rs20": row.get("rs20"),
                        "proxy_four_state": _fix_mojibake(row.get("proxy_four_state")),
                        "scenario_states": dict[str, Any](row.get("scenario_states") or {}),
                    }
                )
            for pilot in data.get("pilot_sectors", []):
                latest = dict(pilot.get("latest") or {})
                latest.setdefault("latest_date", pilot.get("latest_date"))
                pilot_latest[pilot.get("industry")] = latest
        except Exception as exc:  # pragma: no cover - defensive graceful fallback
            result["error"] = str(exc)
    row_map = {
        "电力设备_锂电材料": "电力设备",
        "机械设备_人形机器人": "机械设备",
    }
    for industry in ledger.get("industries", {}):
        if industry in pilot_latest:
            raw = pilot_latest[industry]
            state = _normalize_price_state(
                raw,
                source="UI_SECTOR_RADAR_LATEST_PILOT",
                date_value=raw.get("date") or raw.get("latest_date"),
                industry_name=industry,
            )
        elif industry in row_map:
            row_name = row_map[industry]
            row = rows_by_name.get(row_name)
            if row is None:
                state = _missing_price_state(
                    "PRICE_AXIS_MISSING",
                    f"最新 30 行业雷达中未找到对应行业「{row_name}」，优雅降级标 "
                    f"PRICE_AXIS_MISSING。",
                )
            else:
                state = _normalize_price_state(
                    row,
                    source="UI_SECTOR_RADAR_LATEST_30_INDUSTRIES",
                    date_value=row.get("date"),
                    industry_name=row_name,
                )
        elif industry == "港股通互联网":
            state = _missing_price_state(
                "PRICE_AXIS_MISSING",
                "港股通互联网 ETF 159792.SZ 不在 A 股 30 行业价格轴数据源内，"
                "按规则优雅降级标 PRICE_AXIS_MISSING。",
            )
        else:
            row = rows_by_name.get(industry)
            if row is None:
                state = _missing_price_state(
                    "PRICE_AXIS_MISSING",
                    f"最新 30 行业雷达中未找到「{industry}」，优雅降级标 PRICE_AXIS_MISSING。",
                )
            else:
                state = _normalize_price_state(
                    row,
                    source="UI_SECTOR_RADAR_LATEST_30_INDUSTRIES",
                    date_value=row.get("date"),
                    industry_name=industry,
                )
        result["by_industry"][industry] = state
    return result


# ---------------------------------------------------------------------------
# 6. Batch 4 cyclical Stage-4 gate + discipline hooks V2
# ---------------------------------------------------------------------------


def evaluate_cyclical_stage4_gate(
    card: Mapping[str, Any],
    countdown: Mapping[str, Any],
    human_signed_off: bool | None = None,
) -> dict[str, Any]:
    """Batch 4 strong-cycle Stage-4 supply gate.

    * Not eligible -> never blocks.
    * Eligible but unsigned -> forced False with PENDING_HUMAN_SIGNOFF.
    * Eligible + signed -> blocks when supply stage is APPROACHING_BALANCE /
      OVERSUPPLY or the countdown has entered the exit/red window.
    """
    eligible = bool(card.get("cyclical_stage4_gate_eligible", False))
    signed = (
        bool(card.get("human_signed_off", False))
        if human_signed_off is None
        else bool(human_signed_off)
    )
    stage = card.get("supply_stage", "UNKNOWN")
    cd_status = countdown.get("status")
    if not eligible:
        return {
            "cyclical_stage4_gate_eligible": False,
            "cyclical_stage4_block_long_horizon": False,
            "cyclical_stage4_block_status": "NOT_ELIGIBLE",
            "cyclical_stage4_block_reasons": [],
            "human_signed_off": signed,
        }
    if not signed:
        return {
            "cyclical_stage4_gate_eligible": True,
            "cyclical_stage4_block_long_horizon": False,
            "cyclical_stage4_block_status": "PENDING_HUMAN_SIGNOFF",
            "cyclical_stage4_block_reasons": ["HUMAN_SIGNOFF_MISSING"],
            "human_signed_off": False,
        }
    reasons: list[str] = []
    if stage in ("APPROACHING_BALANCE", "OVERSUPPLY"):
        reasons.append(f"SUPPLY_STAGE_{stage}")
    if cd_status in ("PRE_PRICING_EXIT_WINDOW", "SUPPLY_BALANCE_RED_ALERT"):
        reasons.append(f"COUNTDOWN_{cd_status}")
    block = bool(reasons)
    return {
        "cyclical_stage4_gate_eligible": True,
        "cyclical_stage4_block_long_horizon": block,
        "cyclical_stage4_block_status": ("BLOCKED_SUPPLY_EXIT_OR_BALANCE" if block else "PASSED"),
        "cyclical_stage4_block_reasons": reasons,
        "human_signed_off": True,
    }


def build_discipline_hooks_v2(
    industry: str,
    resonance: Mapping[str, Any],
    countdown: Mapping[str, Any],
    supply_card: Mapping[str, Any],
    conflict: Mapping[str, Any],
    adapter_result: Mapping[str, Any],
    *,
    high_rally_benchmark_note: str | None = None,
    human_signed_off_override: bool | None = None,
) -> dict[str, Any]:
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
    gate = evaluate_cyclical_stage4_gate(supply_card, countdown, human_signed_off_override)
    if high_rally_benchmark_note is None:
        high_rally_benchmark_note = "不适用（非通信高位新鲜样板）"
    hook: dict[str, Any] = {
        "industry": industry,
        "supply_exit_warn": bool(reasons),
        "supply_warn_reasons": reasons,
        "adapter_mode": adapter_result.get("adapter_mode", ADAPTER_MODE),
        "conclude_alone_allowed": False,
        "resonance_state": resonance.get("resonance_state"),
        "supply_stage": supply_card.get("supply_stage", "UNKNOWN"),
        "human_signed_off": gate["human_signed_off"],
        "countdown_status": countdown.get("status"),
        "live_execution_blocked": True,
        "cyclical_stage4_gate_eligible": gate["cyclical_stage4_gate_eligible"],
        "cyclical_stage4_block_long_horizon": gate["cyclical_stage4_block_long_horizon"],
        "cyclical_stage4_block_status": gate["cyclical_stage4_block_status"],
        "cyclical_stage4_block_reasons": gate["cyclical_stage4_block_reasons"],
        "high_rally_benchmark_note": high_rally_benchmark_note,
        "advisory_warnings": list(conflict.get("warnings", [])),
        "proxy_sample_size": int(
            (conflict.get("proxy_sample_size") if conflict else None)
            or supply_card.get("proxy_sample_size", 0)
        ),
        "proxy_coverage_note": supply_card.get("proxy_coverage_note"),
    }
    card_with_signoff = dict(supply_card)
    card_with_signoff["industry"] = industry
    card_with_signoff["human_signed_off"] = gate["human_signed_off"]
    hook["signal_vector"] = adapt_industry_supply_v2(
        card_with_signoff,
        hook=hook,
        conflict=conflict,
        symbol=industry,
    ).to_dict()
    return hook


# ---------------------------------------------------------------------------
# 7. High-rally benchmark breakdown (通信) and P0-3 signoff checklist
# ---------------------------------------------------------------------------


def build_high_rally_benchmark(
    ledger: Mapping[str, Any],
    financial_proxy: Mapping[str, Any],
    anchor_result: Mapping[str, Any],
    price_axis: Mapping[str, Any],
    conflict: Mapping[str, Any],
    as_of_date: str,
) -> dict[str, Any]:
    card = ledger["industries"]["通信"]
    cfg = card.get("high_rally_benchmark", {})
    price = price_axis["by_industry"].get("通信", {})
    fin = financial_proxy["industries"].get("通信", {})
    channel_b = anchor_result["channel_b_official_and_user"]
    cluster_ids = {"fr::2026-26009", "clue::us-congress-s6088-2026-12-21"}
    event_cluster: list[dict[str, Any]] = []
    for ev in channel_b["events"]:
        if "通信" not in ev.get("target_industries", []):
            continue
        if ev.get("event_id") in cluster_ids or ev.get("source_origin") == SOURCE_ORIGIN_USER:
            event_cluster.append(
                {
                    "event_id": ev.get("event_id"),
                    "source_origin": ev.get("source_origin"),
                    "source_origin_label_cn": ev.get("source_origin_label_cn"),
                    "document_number": ev.get("document_number"),
                    "title": ev.get("title") or ev.get("summary"),
                    "first_public_at": ev.get("first_public_at"),
                    "time_precision": ev.get("time_precision"),
                    "pit_status": ev.get("pit_status"),
                    "pit_reason": ev.get("pit_reason"),
                    "status": "ACTIVE",
                    "verification_status": ev.get("verification_status"),
                    "verification_label_cn": ev.get("verification_label_cn"),
                    "verification_note": ev.get("verification_note"),
                    "transmission_direction": ev.get("transmission_direction"),
                    "conclude_alone_allowed": False,
                }
            )
    for ev in channel_b["excluded"]:
        if "通信" not in ev.get("target_industries", []):
            continue
        if ev.get("event_id") in cluster_ids or ev.get("source_origin") == SOURCE_ORIGIN_USER:
            event_cluster.append(
                {
                    "event_id": ev.get("event_id"),
                    "source_origin": ev.get("source_origin"),
                    "source_origin_label_cn": ev.get("source_origin_label_cn"),
                    "document_number": ev.get("document_number"),
                    "title": ev.get("title") or ev.get("summary"),
                    "first_public_at": ev.get("first_public_at"),
                    "time_precision": ev.get("time_precision"),
                    "pit_status": "PIT_BLOCKED",
                    "pit_reason": ev.get("reason") or ev.get("pit_reason"),
                    "status": "EXCLUDED",
                    "verification_status": ev.get("verification_status"),
                    "verification_label_cn": ev.get("verification_label_cn"),
                    "verification_note": ev.get("verification_note"),
                    "transmission_direction": ev.get("transmission_direction"),
                    "conclude_alone_allowed": False,
                }
            )
    event_cluster.sort(key=lambda e: (e.get("first_public_at") or "", e.get("event_id") or ""))

    metrics_summary: dict[str, dict[str, Any]] = {}
    for key, metric in (fin.get("metrics") or {}).items():
        metrics_summary[key] = {
            "latest": metric.get("latest"),
            "prev": metric.get("prev"),
            "delta": metric.get("delta"),
            "trend": metric.get("trend"),
            "status": metric.get("status"),
            "unit": metric.get("unit"),
            "valid_stocks_latest": metric.get("valid_stocks_latest"),
        }
    user_event = next(
        (ev for ev in channel_b["events"] if ev.get("source_origin") == SOURCE_ORIGIN_USER),
        None,
    )
    gm = (fin.get("metrics") or {}).get("gross_margin", {})
    inv = (fin.get("metrics") or {}).get("inventory_yoy", {})
    cl = (fin.get("metrics") or {}).get("contract_liabilities_yoy", {})
    capex = (fin.get("metrics") or {}).get("capex_yoy", {})
    price_scenario = price.get("scenario_states") or {}
    current_readout = (
        f"截至 as_of={as_of_date}：价格轴（{price.get('date')}）"
        f"四态为「{price.get('proxy_four_state')}」，"
        f"收盘 {price.get('close')} / MA20 {price.get('ma20')}，RS20 {price.get('rs20')}，"
        f"breakdown_ebb={price_scenario.get('breakdown_ebb')}，"
        f"回撤深度 {price.get('pullback_depth')}；"
        f"事件簇：2026-26009 官方正文核验未直接命中东山精密/光模块（防误杀）"
        f"，S.6088 为二级立法待签待细则，"
        f"用户人工事件（2026-12-22）在当日因 DATE 精度严格 PIT 拦截、次日起方生效；"
        f"财务硬代理：毛利率 {gm.get('latest')}（环比 {gm.get('delta')}）"
        f"、合同负债同比 {cl.get('latest')}、"
        f"资本开支同比 {capex.get('latest')}、存货同比 {inv.get('latest')}，"
        f"冲突判定 {conflict.get('status')} {conflict.get('reasons')}。"
        f"结论：既不能把下跌简单归为「情绪误杀」，也不能从股价暴跌倒推「供需已拐点」；"
        f"产业供需阶段维持种子模板 {card.get('supply_stage')}（待人工签认），不自动交易。"
    )
    return {
        "industry": "通信",
        "label_cn": cfg.get("label_cn", "高位新鲜实战样板"),
        "topic": cfg.get("topic_cn", HIGH_RALLY_TOPIC),
        "context_cn": cfg.get("context_cn"),
        "method_cn": list[Any](cfg.get("method_cn", [])),
        "price_axis_facts": {
            "date": price.get("date"),
            "close": price.get("close"),
            "ma20": price.get("ma20"),
            "rs20": price.get("rs20"),
            "proxy_four_state": price.get("proxy_four_state"),
            "engine_four_state": price.get("engine_four_state"),
            "scenario_states": price_scenario,
            "top_stagnation": price.get("top_stagnation"),
            "pullback_depth": price.get("pullback_depth"),
            "daily_return": price.get("daily_return"),
            "source": price.get("source"),
            "status": price.get("status"),
            "note": "价格轴数据仅用于价格轴判断，绝不用于反推产业供需阶段。",
        },
        "user_event_observed_moves": {
            "observed_on": "2026-12-22",
            "summary": (user_event or {}).get("summary")
            or (
                "用户盘后录入（2026-12-22）：美国通过相关制裁法案，通信板块利空齐发暴跌"
                "（实盘观察：通信ETF 515880.SH -7.09%、东山精密 002384.SZ -8.30%）；"
                "官方原始法案文本与受影响个股清单待后续核验。"
            ),
            "note": "用户人工录入的实盘价格观察，仅作价格轴事件记录，不用于反推供需阶段。",
        },
        "event_cluster": event_cluster,
        "financial_hard_proxy_facts": {
            "template": fin.get("template"),
            "proxy_sample_size": fin.get("proxy_sample_size"),
            "periods": fin.get("periods"),
            "metrics": metrics_summary,
            "conflict_status": conflict.get("status"),
            "conflict_reasons": conflict.get("reasons"),
            "conflict_warnings": conflict.get("warnings"),
            "per_stock_latest": fin.get("per_stock_latest"),
            "note": (
                "9 只代表股严 PIT 中位数（含新增东山精密 002384.SZ），缺失保持 MISSING 不转 0。"
            ),
        },
        "distinguish_true_turning_vs_event_mis_kill": {
            "true_supply_turning_signals": list[Any](cfg.get("true_turning_signals", [])),
            "event_or_sentiment_signals": list[Any](cfg.get("event_or_sentiment_signals", [])),
            "current_readout": current_readout,
            "rule": (
                "绝不从股价暴跌倒推供需阶段；价格轴与产业轴独立评估，"
                "事件锚 conclude_alone_allowed=false，最终以人工签认与官方原件核验为准。"
            ),
        },
        "verdict": (
            f"产业供需未逆转（种子模板 {card.get('supply_stage')}，待人工签认）；"
            "当前为价格走弱 + 近距事件冲击 + 硬代理冲突警告并存，"
            "按高位新鲜样板进入人工复核，不自动交易。"
        ),
        "conclude_alone_allowed": False,
    }


def build_high_rally_note(benchmark: Mapping[str, Any]) -> str:
    readout = benchmark.get("distinguish_true_turning_vs_event_mis_kill", {}).get(
        "current_readout", ""
    )
    return (
        f"{benchmark.get('topic')}。"
        f"{readout} "
        "纪律：价格轴与产业轴分栏并列，事件锚不单独形成结论，"
        "人工签认前 live_execution_blocked=true。"
    )


def build_p0_3_signoff_checklist(
    ledger: Mapping[str, Any], industries_payload: Mapping[str, Any]
) -> list[dict[str, Any]]:
    checklist: list[dict[str, Any]] = []
    for industry, card in ledger.get("industries", {}).items():
        payload_item = industries_payload.get(industry, {})
        checklist.append(
            {
                "industry": industry,
                "is_new_sector": bool(card.get("is_new_sector", False)),
                "human_signoff": "HUMAN_ASSESSMENT_REQUIRED",
                "human_signed_off": False,
                "live_execution_blocked": True,
                "p0_3_status": "PENDING_HUMAN_SIGNOFF",
                "proxy_sample_size": card.get("proxy_sample_size"),
                "proxy_coverage_note": card.get("proxy_coverage_note"),
                "supply_stage": card.get("supply_stage"),
                "countdown_status": (payload_item.get("countdown") or {}).get("status"),
                "cyclical_stage4_gate_eligible": bool(
                    card.get("cyclical_stage4_gate_eligible", False)
                ),
                "cyclical_stage4_block_status": (payload_item.get("discipline_hooks") or {}).get(
                    "cyclical_stage4_block_status"
                ),
                "checklist": [
                    {
                        "code": "P0-1",
                        "item": "产业供需阶段卡片人工复核与签认",
                        "status": "PENDING_HUMAN_SIGNOFF",
                    },
                    {
                        "code": "P0-2",
                        "item": "代表股/ETF 样本口径与财务硬代理指标复核",
                        "status": "PENDING_HUMAN_SIGNOFF",
                    },
                    {
                        "code": "P0-3",
                        "item": "事件锚核验与交易纪律（硬止损/仓位/理由）人工确认",
                        "status": "PENDING_HUMAN_SIGNOFF",
                    },
                ],
                "note_cn": (
                    "卡片仍为 PROPOSED / human_signed_off=false / "
                    "live_execution_blocked=true，未签认前不自动交易、不自动触发强周期门禁。"
                ),
            }
        )
    return checklist
