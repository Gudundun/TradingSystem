"""Pure-rule V2 evaluators: on-demand fundamentals and supply-side risk scan.

Zero network / database / clock I/O.  Every function is deterministic given
its inputs.  All thresholds remain research candidates
(``V1_CANDIDATE_UNCALIBRATED``); ``authority=False`` and
``investment_value=UNKNOWN``.

PIT discipline:
* Financial statement rows require ``notice_date < as_of_date`` (same-day is
  conservatively excluded); rows missing ``notice_date`` are dropped and counted.
* Holder changes / earnings forecasts use ``PIT_STRICT_NOTICE_DATE``.
* Unlocks / pledges carry ``PIT_LIMITED_NO_ANNOUNCE_DATE``: unlocks are skipped
  entirely for historical backtest dates (``as_of_date`` more than 7 days before
  ``observed_at``) and never backfilled; pledges are only truncated by
  ``trade_date <= as_of_date`` with an explicit limitation note.
* ``GOODWILL is None`` is reported as ``NO_GOODWILL_OR_NOT_DISCLOSED`` and never
  coerced to zero.
* IDEA-005 reverse-valuation Branch A (external analyst consensus) is always
  ``NOT_TESTABLE / NO_FREE_HISTORICAL_CONSENSUS``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, cast

from trading_system.research_audit.expectation_ports import (
    ContextAnchorPort,
    NoticeAndManualExpectationAdapter,
    NullFreeConsensusAdapter,
)
from trading_system.research_audit.expectation_v2 import (
    DEFAULT_FORBIDDEN_TERMS,
    V2Config,
    build_v2_security_report,
    load_default_v2_config,
    scan_forbidden_terms,
    with_as_of_date,
)
from trading_system.research_audit.expectation_workbench import (
    WorkbenchConfig,
    branch_a_external_consensus,
    derive_quarterly_series,
    load_expectation_config,
    pb_roe_analysis,
    reconstruct_ttm,
    reverse_two_stage_grid,
    sue_series,
)
from trading_system.stock_diagnosis.thresholds import load_diagnosis_thresholds

V2_PARAM_STATUS = "V1_CANDIDATE_UNCALIBRATED"
_V2_THRESHOLDS: dict[str, Any] = cast(dict[str, Any], load_diagnosis_thresholds()["v2_evaluators"])
V2_GOODWILL_BLOCK_RATIO = float(_V2_THRESHOLDS["V2_GOODWILL_BLOCK_RATIO"])
V2_GOODWILL_WARN_RATIO = float(_V2_THRESHOLDS["V2_GOODWILL_WARN_RATIO"])
V2_HIGH_DEBT_RATIO_PCT = float(_V2_THRESHOLDS["V2_HIGH_DEBT_RATIO_PCT"])
V2_LOW_PE_TRAP_MAX_PE = float(_V2_THRESHOLDS["V2_LOW_PE_TRAP_MAX_PE"])
V2_CASH_QUALITY_MIN = float(_V2_THRESHOLDS["V2_CASH_QUALITY_MIN"])
V2_SEVERE_CASH_QUALITY = float(_V2_THRESHOLDS["V2_SEVERE_CASH_QUALITY"])
V2_ADJUSTED_PROFIT_COLLAPSE_YOY = float(_V2_THRESHOLDS["V2_ADJUSTED_PROFIT_COLLAPSE_YOY"])
V2_BANK_NPL_WARN_PCT = float(_V2_THRESHOLDS["V2_BANK_NPL_WARN_PCT"])
V2_BANK_NPL_BLOCK_PCT = float(_V2_THRESHOLDS["V2_BANK_NPL_BLOCK_PCT"])
V2_BANK_PROVISION_WARN_PCT = float(_V2_THRESHOLDS["V2_BANK_PROVISION_WARN_PCT"])
V2_BANK_PROVISION_BLOCK_PCT = float(_V2_THRESHOLDS["V2_BANK_PROVISION_BLOCK_PCT"])
V2_BANK_CORE_TIER1_WARN_PCT = float(_V2_THRESHOLDS["V2_BANK_CORE_TIER1_WARN_PCT"])
V2_BANK_CORE_TIER1_BLOCK_PCT = float(_V2_THRESHOLDS["V2_BANK_CORE_TIER1_BLOCK_PCT"])
V2_HOLDER_WINDOW_DAYS = int(_V2_THRESHOLDS["V2_HOLDER_WINDOW_DAYS"])
V2_HOLDER_MAJOR_REDUCTION_RATIO_PCT = float(_V2_THRESHOLDS["V2_HOLDER_MAJOR_REDUCTION_RATIO_PCT"])
V2_FORECAST_WINDOW_DAYS = int(_V2_THRESHOLDS["V2_FORECAST_WINDOW_DAYS"])
V2_UNLOCK_HORIZON_DAYS = int(_V2_THRESHOLDS["V2_UNLOCK_HORIZON_DAYS"])
V2_UNLOCK_NEAR_TERM_DAYS = int(_V2_THRESHOLDS["V2_UNLOCK_NEAR_TERM_DAYS"])
V2_UNLOCK_LARGE_TOTAL_SHARES_RATIO = float(_V2_THRESHOLDS["V2_UNLOCK_LARGE_TOTAL_SHARES_RATIO"])
V2_UNLOCK_LARGE_FREE_RATIO = float(_V2_THRESHOLDS["V2_UNLOCK_LARGE_FREE_RATIO"])
V2_PLEDGE_BLOCK_RATIO = float(_V2_THRESHOLDS["V2_PLEDGE_BLOCK_RATIO"])
V2_PLEDGE_WARN_RATIO = float(_V2_THRESHOLDS["V2_PLEDGE_WARN_RATIO"])
V2_UNLOCK_PIT_TOLERANCE_DAYS = int(_V2_THRESHOLDS["V2_UNLOCK_PIT_TOLERANCE_DAYS"])


@lru_cache(maxsize=1)
def _expectation_config() -> WorkbenchConfig:
    return load_expectation_config()


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(cast(Mapping[str, Any], value))
    return {}


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        result = float(value)
        return result if math.isfinite(result) else None
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace("%", "")
        if not text:
            return None
        try:
            result = float(text)
        except ValueError:
            return None
        return result if math.isfinite(result) else None
    return None


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


def _norm_date(value: Any) -> str | None:
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    candidate = text[:10].replace("/", "-")
    try:
        return date.fromisoformat(candidate).isoformat()
    except ValueError:
        return None


def _pit_filter_notice(
    rows: Sequence[Mapping[str, Any]], as_of_date: str
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Strict PIT: keep ``notice_date < as_of_date``; drop/count missing dates."""

    kept: list[dict[str, Any]] = []
    excluded_same_day_or_future = 0
    excluded_missing_notice_date = 0
    invalid = 0
    for raw in rows:
        if not isinstance(raw, Mapping):
            invalid += 1
            continue
        row = dict(raw)
        notice_date = _norm_date(row.get("notice_date"))
        if notice_date is None:
            excluded_missing_notice_date += 1
            continue
        if notice_date >= as_of_date:
            excluded_same_day_or_future += 1
            continue
        row["notice_date"] = notice_date
        kept.append(row)
    kept.sort(
        key=lambda row: (str(row.get("report_date") or ""), str(row.get("notice_date") or ""))
    )
    stats = {
        "total": len(rows),
        "kept": len(kept),
        "excluded_same_day_or_future": excluded_same_day_or_future,
        "excluded_missing_notice_date": excluded_missing_notice_date,
        "invalid": invalid,
    }
    return kept, stats


def _rows_from_bundle(bundle: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    raw = bundle.get(key)
    if not isinstance(raw, list):
        return []
    return [cast(Mapping[str, Any], item) for item in raw if isinstance(item, Mapping)]


def _latest(rows: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    if not rows:
        return None
    ordered = sorted(
        rows,
        key=lambda row: (
            str(row.get("report_date") or ""),
            str(row.get("notice_date") or ""),
        ),
    )
    return ordered[-1]


def _make_flag(
    code: str,
    label: str,
    detail: str,
    *,
    value: Any = None,
    severity: str = "BLOCK",
    pit_mode: str | None = None,
) -> dict[str, Any]:
    flag: dict[str, Any] = {
        "code": code,
        "label": label,
        "detail": detail,
        "value": value,
        "severity": severity,
    }
    if pit_mode is not None:
        flag["pit_mode"] = pit_mode
    return flag


def _add_check(
    checks: list[dict[str, Any]],
    check_id: str,
    status: str,
    detail: str,
    *,
    value: Any = None,
) -> None:
    checks.append({"check_id": check_id, "status": status, "detail": detail, "value": value})


def _resolve_last_close(
    last_close: float | None,
    daily_bars: Sequence[Mapping[str, Any]] | None,
    as_of_date: str,
) -> float | None:
    price = _to_float(last_close)
    if price is not None:
        return price
    if not daily_bars:
        return None
    candidates: list[tuple[str, float]] = []
    for bar in daily_bars:
        if not isinstance(bar, Mapping):
            continue
        bar_map: Mapping[str, Any] = bar
        bar_date = _norm_date(_first(bar_map, "trade_date", "date"))
        close = _to_float(bar_map.get("close"))
        if bar_date is not None and close is not None and bar_date <= as_of_date:
            candidates.append((bar_date, close))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[-1][1]


def _trim_branch_b_result(result: Mapping[str, Any]) -> dict[str, Any]:
    trimmed = dict(result)
    trimmed.pop("cells", None)
    return trimmed


def _evaluate_reverse_valuation(
    *,
    is_bank: bool,
    price: float | None,
    pb: float | None,
    roe_ratio: float | None,
    ttm_net_profit: float | None,
    total_shares: float | None,
    ttm_eps: float | None,
) -> dict[str, Any]:
    branch_a = branch_a_external_consensus()
    branch_b: dict[str, Any]
    if price is None:
        branch_b = {
            "method": "PB_ROE_REVERSE" if is_bank else "TWO_STAGE_REVERSE_GRID",
            "status": "INSUFFICIENT_DATA",
            "reason": "NO_PRICE",
        }
        return {"branch_a": branch_a, "branch_b": branch_b}

    try:
        config = _expectation_config()
    except Exception as exc:  # noqa: BLE001 - degrade honestly on config load failure
        branch_b = {
            "status": "ERROR",
            "reason": f"CONFIG_LOAD_FAILED: {type(exc).__name__}: {exc}",
        }
        return {"branch_a": branch_a, "branch_b": branch_b}

    if is_bank:
        if pb is None or pb <= 0:
            branch_b = {
                "method": "PB_ROE_REVERSE",
                "status": "INSUFFICIENT_DATA",
                "reason": "MISSING_OR_NONPOSITIVE_PB",
            }
        elif roe_ratio is None or roe_ratio <= 0:
            branch_b = {
                "method": "PB_ROE_REVERSE",
                "status": "INSUFFICIENT_DATA",
                "reason": "MISSING_OR_NONPOSITIVE_ROE",
            }
        else:
            try:
                pb_cfg = _mapping(config.pb_roe)
                band_raw = pb_cfg.get("plausible_roe_band")
                if isinstance(band_raw, list | tuple) and len(band_raw) >= 2:
                    roe_band = (
                        float(cast(Sequence[Any], band_raw)[0]),
                        float(cast(Sequence[Any], band_raw)[1]),
                    )
                else:
                    roe_band = (0.03, 0.25)
                primary = _mapping(pb_cfg.get("primary"))
                result = pb_roe_analysis(
                    pb,
                    roe_ratio,
                    k_grid=[float(x) for x in cast(Sequence[Any], pb_cfg.get("k_grid", []))],
                    g_grid=[float(x) for x in cast(Sequence[Any], pb_cfg.get("g_grid", []))],
                    roe_band=roe_band,
                    primary={
                        "k": float(primary.get("k", 0.09)),
                        "g": float(primary.get("g", 0.03)),
                    },
                    rel_tol=float(_mapping(config.guards).get("pb_rel_tol", 0.02)),
                )
                branch_b = {"method": "PB_ROE_REVERSE"}
                branch_b.update(_trim_branch_b_result(result))
            except Exception as exc:  # noqa: BLE001
                branch_b = {
                    "method": "PB_ROE_REVERSE",
                    "status": "ERROR",
                    "reason": f"{type(exc).__name__}: {exc}",
                }
        return {"branch_a": branch_a, "branch_b": branch_b}

    if ttm_net_profit is None:
        branch_b = {
            "method": "TWO_STAGE_REVERSE_GRID",
            "status": "INSUFFICIENT_QUARTERS",
            "reason": "MISSING_TTM_NET_PROFIT",
        }
    elif total_shares is None or total_shares <= 0:
        branch_b = {
            "method": "TWO_STAGE_REVERSE_GRID",
            "status": "INSUFFICIENT_DATA",
            "reason": "MISSING_TOTAL_SHARES",
        }
    elif ttm_eps is None or ttm_eps <= 0:
        branch_b = {
            "method": "TWO_STAGE_REVERSE_GRID",
            "status": "NOT_APPLICABLE",
            "reason": "NON_POSITIVE_EPS",
            "implied_g5_range": None,
            "implied_k_range": None,
            "n_feasible_k": 0,
        }
    else:
        try:
            two_cfg = _mapping(config.two_stage)
            primary = _mapping(two_cfg.get("primary"))
            result = reverse_two_stage_grid(
                ttm_eps,
                price,
                k_grid=[float(x) for x in cast(Sequence[Any], two_cfg.get("k_grid", []))],
                g5_grid=[float(x) for x in cast(Sequence[Any], two_cfg.get("g5_grid", []))],
                g_term=float(primary.get("g_term", 0.03)),
                conversion=float(primary.get("conversion", 0.9)),
                years=int(two_cfg.get("horizon_years", 5)),
                rel_tol=float(two_cfg.get("rel_tol", 0.02)),
            )
            branch_b = {
                "method": "TWO_STAGE_REVERSE_GRID",
                "assumptions": {
                    "g_term": float(primary.get("g_term", 0.03)),
                    "conversion": float(primary.get("conversion", 0.9)),
                    "years": int(two_cfg.get("horizon_years", 5)),
                    "rel_tol": float(two_cfg.get("rel_tol", 0.02)),
                },
            }
            branch_b.update(_trim_branch_b_result(result))
        except Exception as exc:  # noqa: BLE001
            branch_b = {
                "method": "TWO_STAGE_REVERSE_GRID",
                "status": "ERROR",
                "reason": f"{type(exc).__name__}: {exc}",
            }
    return {"branch_a": branch_a, "branch_b": branch_b}


def _evaluate_sue(
    financial_rows: Sequence[Mapping[str, Any]],
    total_shares: float | None,
) -> dict[str, Any]:
    if total_shares is None or total_shares <= 0:
        return {
            "status": "INSUFFICIENT_DATA",
            "reason": "MISSING_TOTAL_SHARES",
            "n_quarters": 0,
            "n_computed": 0,
            "latest": None,
        }
    try:
        config = _expectation_config()
        series = derive_quarterly_series(financial_rows, total_shares)
        if len(series) < 2:
            return {
                "status": "INSUFFICIENT_QUARTERS",
                "reason": "TOO_FEW_QUARTERS",
                "n_quarters": len(series),
                "n_computed": 0,
                "latest": None,
            }
        sue = sue_series(series, config)
        latest_raw = sue.get("latest")
        latest = (
            dict(cast(Mapping[str, Any], latest_raw)) if isinstance(latest_raw, Mapping) else None
        )
        n_computed = int(sue.get("n_computed", 0))
        return {
            "status": "COMPUTED" if n_computed > 0 else "INSUFFICIENT_QUARTERS",
            "reason": None if n_computed > 0 else "INSUFFICIENT_HISTORY",
            "n_quarters": int(sue.get("n_quarters", len(series))),
            "n_computed": n_computed,
            "latest": latest,
        }
    except Exception as exc:  # noqa: BLE001 - graceful degradation
        return {
            "status": "ERROR",
            "reason": f"{type(exc).__name__}: {exc}",
            "n_quarters": 0,
            "n_computed": 0,
            "latest": None,
        }


# --------------------------------------------------------------------------- #
# IDEA-005 V2 read-only L4 helper (expectation-gap / reverse valuation)
# --------------------------------------------------------------------------- #
_V2_SCHEMA_ID = "idea.expectation-gap@0.2"
_V2_GOVERNANCE: dict[str, Any] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "calibration_status": "V1_CANDIDATE_UNCALIBRATED",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
    "broker_connected": False,
}


def _v2_extract_hfq_bars(
    rows: Sequence[Mapping[str, Any]],
    as_of_date: str,
    *,
    require_hfq_prefix: bool,
) -> list[dict[str, Any]]:
    """Extract HFQ OHLCV bars; never mixes unadjusted bars into return windows."""

    out: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        day = _norm_date(_first(raw, "date", "trade_date"))
        if day is None or day > as_of_date:
            continue
        if require_hfq_prefix:
            open_p = _to_float(raw.get("hfq_open"))
            high_p = _to_float(raw.get("hfq_high"))
            low_p = _to_float(raw.get("hfq_low"))
            close_p = _to_float(raw.get("hfq_close"))
        else:
            open_p = _to_float(_first(raw, "open", "hfq_open"))
            high_p = _to_float(_first(raw, "high", "hfq_high"))
            low_p = _to_float(_first(raw, "low", "hfq_low"))
            close_p = _to_float(_first(raw, "close", "hfq_close"))
        if open_p is None or high_p is None or low_p is None or close_p is None:
            continue
        if min(open_p, high_p, low_p, close_p) <= 0:
            continue
        out.append(
            {
                "date": day,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "volume": _to_float(raw.get("volume")) or 0.0,
            }
        )
    out.sort(key=lambda bar: str(bar["date"]))
    return out


def _v2_extract_index_bars(
    rows: Sequence[Mapping[str, Any]],
    as_of_date: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        day = _norm_date(_first(raw, "date", "trade_date"))
        close_p = _to_float(raw.get("close"))
        if day is None or day > as_of_date or close_p is None or close_p <= 0:
            continue
        out.append({"date": day, "close": close_p})
    out.sort(key=lambda bar: str(bar["date"]))
    return out


def _v2_financial_rows(
    bundle: Mapping[str, Any],
    as_of_date: str,
) -> list[dict[str, Any]]:
    """Map mainline F10 rows to V2 financial rows with strict notice-date PIT."""

    by_period: dict[str, dict[str, Any]] = {}
    for raw in _rows_from_bundle(bundle, "main_indicators"):
        notice = _norm_date(raw.get("notice_date"))
        report = _norm_date(raw.get("report_date"))
        if notice is None or report is None or notice >= as_of_date:
            continue
        parent = _to_float(raw.get("parent_net_profit"))
        yoy_ratio = _to_float(raw.get("parent_net_profit_yoy"))
        by_period[report] = {
            "report_date": report,
            "notice_date": notice,
            "report_type": raw.get("report_type"),
            "parent_net_profit": parent,
            "bps": _to_float(raw.get("bps")),
            "roe_weighted": _to_float(raw.get("roe_weighted")),
            "net_profit_yoy": yoy_ratio * 100.0 if yoy_ratio is not None else None,
        }
    for raw in _rows_from_bundle(bundle, "income_statement"):
        notice = _norm_date(raw.get("notice_date"))
        report = _norm_date(raw.get("report_date"))
        if notice is None or report is None or notice >= as_of_date:
            continue
        parent = _to_float(raw.get("net_profit_parent"))
        if parent is None:
            continue
        existing = by_period.get(report)
        if existing is not None and existing.get("parent_net_profit") is not None:
            continue
        if existing is not None:
            existing["parent_net_profit"] = parent
            continue
        by_period[report] = {
            "report_date": report,
            "notice_date": notice,
            "report_type": raw.get("report_type"),
            "parent_net_profit": parent,
            "bps": None,
            "roe_weighted": None,
            "net_profit_yoy": None,
        }
    return [by_period[key] for key in sorted(by_period)]


def _v2_guidance_rows(bundle: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read cached ``RPT_PUBLIC_OP_NEWPREDICT`` forecasts without re-fetching."""

    supply = _mapping(bundle.get("supply_events"))
    forecasts = _mapping(supply.get("forecasts"))
    rows: list[Mapping[str, Any]] = []
    raw_rows = forecasts.get("rows")
    if isinstance(raw_rows, list):
        rows.extend(cast(Mapping[str, Any], item) for item in raw_rows if isinstance(item, Mapping))
    extra = bundle.get("guidance")
    if isinstance(extra, list):
        rows.extend(cast(Mapping[str, Any], item) for item in extra if isinstance(item, Mapping))
    mapped: list[dict[str, Any]] = []
    for row in rows:
        mapped.append(
            {
                "notice_date": row.get("notice_date") or row.get("NOTICE_DATE"),
                "report_date": row.get("report_date") or row.get("REPORT_DATE"),
                "predict_type": _first(
                    row,
                    "predict_type",
                    "forecast_type",
                    "PREDICT_TYPE",
                    "FORECAST_TYPE",
                ),
                "predict_content": _first(
                    row,
                    "predict_content",
                    "forecast_content",
                    "PREDICT_CONTENT",
                    "FORECAST_CONTENT",
                ),
                "add_amp_lower": _first(row, "add_amp_lower", "ADD_AMP_LOWER"),
                "add_amp_upper": _first(row, "add_amp_upper", "ADD_AMP_UPPER"),
                "predict_amt_lower": _first(row, "predict_amt_lower", "PREDICT_AMT_LOWER"),
                "predict_amt_upper": _first(row, "predict_amt_upper", "PREDICT_AMT_UPPER"),
            }
        )
    return mapped


def _v2_total_shares(bundle: Mapping[str, Any], as_of_date: str) -> float | None:
    latest_date: str | None = None
    latest_shares: float | None = None
    for raw in _rows_from_bundle(bundle, "main_indicators"):
        notice = _norm_date(raw.get("notice_date"))
        shares = _to_float(raw.get("total_shares"))
        if notice is None or notice >= as_of_date or shares is None or shares <= 0:
            continue
        report = _norm_date(raw.get("report_date")) or ""
        if latest_date is None or report >= latest_date:
            latest_date = report
            latest_shares = shares
    return latest_shares


def _v2_unadjusted_price(bundle: Mapping[str, Any], as_of_date: str) -> float | None:
    quote = _mapping(bundle.get("quote_snapshot"))
    for key in ("close", "last_close", "price", "raw_close"):
        value = _to_float(quote.get(key))
        if value is not None and value > 0:
            return value
    return _resolve_last_close(
        None,
        bundle.get("daily_bars") if isinstance(bundle.get("daily_bars"), list) else None,
        as_of_date,
    )


def _redact_forbidden_terms(value: Any, terms: Sequence[str]) -> Any:
    if isinstance(value, str):
        text = value
        for term in terms:
            if term in text:
                text = text.replace(term, "[已屏蔽]")
        return text
    if isinstance(value, Mapping):
        redacted_map: dict[str, Any] = {}
        for key, item in value.items():
            clean_key = _redact_forbidden_terms(str(key), terms)
            redacted_map[str(clean_key)] = _redact_forbidden_terms(item, terms)
        return redacted_map
    if isinstance(value, list):
        return [_redact_forbidden_terms(item, terms) for item in value]
    if isinstance(value, tuple):
        return [_redact_forbidden_terms(item, terms) for item in value]
    return value


def _v2_degraded_payload(
    *,
    symbol: str,
    name: str,
    kind: str,
    as_of_date: str,
    reason: str,
) -> dict[str, Any]:
    guard = (
        "DCF_NOT_APPLICABLE_ETF"
        if kind == "ETF"
        else "DCF_NOT_APPLICABLE_FINANCIAL"
        if kind == "FINANCIAL"
        else None
    )
    payload: dict[str, Any] = {
        "schema_id": _V2_SCHEMA_ID,
        **_V2_GOVERNANCE,
        "degraded": True,
        "reason": reason,
        "symbol": symbol,
        "name": name,
        "kind": kind,
        "as_of_date": as_of_date,
        "branch_a": {
            "status": "NOT_TESTABLE",
            "reason": "NO_FREE_HISTORICAL_CONSENSUS",
            "adapter_name": "NullFreeConsensusAdapter",
            "value": None,
            "standardized_surprise": None,
            "raw_eps_diff": None,
        },
        "branch_b1": {
            "status": "INSUFFICIENT_DATA",
            "reason": "V2_ENGINE_DEGRADED",
            "sue": {"status": "INSUFFICIENT_DATA", "latest": None, "n_computed": 0},
            "car": {"summary": {"n_computed": 0, "mean_car": None}},
            "reaction_quadrant": {
                "status": "INSUFFICIENT_DATA",
                "quadrant": "NEUTRAL_OR_INSUFFICIENT",
                "quadrant_cn": "数据不足或信号中性",
                "volume_price_flags": [],
            },
        },
        "branch_b2a_guidance": {
            "identity": "COMPANY_GUIDANCE",
            "not_market_consensus": True,
            "status": "NO_DISCLOSED_GUIDANCE",
            "guidance_count": 0,
            "latest_guidance": None,
            "scale_comparison": None,
        },
        "branch_b2b_journal": {
            "status": "NO_USER_FROZEN_FORECAST",
            "user_signed_count": 0,
            "demo_template_count": 0,
            "pit_excluded_count": 0,
            "tampered_rejected_count": 0,
            "active_entry": None,
            "comparison_vs_implied": None,
            "comparison_vs_actual": None,
        },
        "branch_c": {
            "guard": guard,
            "model": (
                "ETF_INDEX_VALUATION_AND_FLOW_CARD"
                if kind == "ETF"
                else "PB_ROE_REVERSE"
                if kind == "FINANCIAL"
                else "TWO_STAGE_EPS_FCFE"
            ),
            "status": "INSUFFICIENT_DATA",
            "reason": "V2_ENGINE_DEGRADED",
            "overlap_verdict": "INSUFFICIENT_DATA",
        },
        "hfq_gap_count": 0,
        "forbidden_term_audit": {"passed": True, "hit_count": 0, "redacted": False},
    }
    return payload


def _v2_compact_analysis(analysis: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "status",
        "formula",
        "current_pb",
        "current_roe",
        "implied_roe_range",
        "consistency_status",
        "neutral",
        "roe_gap_at_neutral",
        "note",
    )
    return {key: analysis.get(key) for key in keys if key in analysis}


def _project_v2_for_l4(
    report: Mapping[str, Any],
    *,
    forbidden_terms: Sequence[str],
) -> dict[str, Any]:
    branch_a = _mapping(report.get("branch_a"))
    branch_b1 = _mapping(report.get("branch_b1"))
    sue = _mapping(branch_b1.get("sue"))
    car = _mapping(branch_b1.get("car"))
    guidance = _mapping(report.get("branch_b2a_guidance"))
    journal = _mapping(report.get("branch_b2b_journal"))
    branch_c = _mapping(report.get("branch_c"))
    analysis = branch_c.get("analysis")
    grid = branch_c.get("grid")

    compact: dict[str, Any] = {
        "schema_id": _V2_SCHEMA_ID,
        **_V2_GOVERNANCE,
        "symbol": report.get("symbol"),
        "name": report.get("name"),
        "kind": report.get("kind"),
        "as_of_date": report.get("as_of_date"),
        "hfq_gap_count": report.get("hfq_gap_count"),
        "multiples": report.get("multiples"),
        "branch_a": {
            "status": branch_a.get("status"),
            "reason": branch_a.get("reason"),
            "adapter_name": branch_a.get("adapter_name"),
            "value": branch_a.get("value"),
            "standardized_surprise": branch_a.get("standardized_surprise"),
            "raw_eps_diff": branch_a.get("raw_eps_diff"),
            "note": branch_a.get("note"),
        },
        "branch_b1": {
            "status": branch_b1.get("status"),
            "sue": {
                "status": sue.get("status"),
                "latest": sue.get("latest"),
                "n_computed": sue.get("n_computed"),
                "n_quarters": sue.get("n_quarters"),
            },
            "car": {
                "summary": car.get("summary"),
                "window": car.get("window"),
                "benchmark": car.get("benchmark"),
                "basis": car.get("basis"),
            },
            "reaction_quadrant": branch_b1.get("reaction_quadrant"),
            "earnings_gaps_reference": branch_b1.get("earnings_gaps_reference"),
            "trailing_performance": branch_b1.get("trailing_performance"),
        },
        "branch_b2a_guidance": {
            "identity": guidance.get("identity", "COMPANY_GUIDANCE"),
            "not_market_consensus": guidance.get("not_market_consensus", True),
            "status": guidance.get("status"),
            "reason": guidance.get("reason"),
            "guidance_count": guidance.get("guidance_count"),
            "latest_guidance": guidance.get("latest_guidance"),
            "scale_comparison": guidance.get("scale_comparison"),
            "port_meta": guidance.get("port_meta"),
            "note": guidance.get("note"),
        },
        "branch_b2b_journal": {
            "status": journal.get("status"),
            "user_signed_count": journal.get("user_signed_count"),
            "demo_template_count": journal.get("demo_template_count"),
            "pit_excluded_count": journal.get("pit_excluded_count"),
            "tampered_rejected_count": journal.get("tampered_rejected_count"),
            "active_entry": journal.get("active_entry"),
            "comparison_vs_implied": journal.get("comparison_vs_implied"),
            "comparison_vs_actual": journal.get("comparison_vs_actual"),
            "note": journal.get("note"),
        },
        "branch_c": {
            "guard": branch_c.get("guard"),
            "model": branch_c.get("model"),
            "status": branch_c.get("status"),
            "reason": branch_c.get("reason"),
            "implied_g5_range": branch_c.get("implied_g5_range"),
            "neutral_g5_point": branch_c.get("neutral_g5_point"),
            "overlap_verdict": branch_c.get("overlap_verdict"),
            "macro_anchor": branch_c.get("macro_anchor"),
            "ddm_dividend_view": branch_c.get("ddm_dividend_view"),
            "analysis": (
                _v2_compact_analysis(cast(Mapping[str, Any], analysis))
                if isinstance(analysis, Mapping)
                else None
            ),
            "grid_summary": (
                {
                    "status": cast(Mapping[str, Any], grid).get("status"),
                    "reason": cast(Mapping[str, Any], grid).get("reason"),
                    "implied_g5_range": cast(Mapping[str, Any], grid).get("implied_g5_range"),
                    "implied_k_range": cast(Mapping[str, Any], grid).get("implied_k_range"),
                    "n_feasible_k": cast(Mapping[str, Any], grid).get("n_feasible_k"),
                    "monotone": cast(Mapping[str, Any], grid).get("monotone"),
                    "band": cast(Mapping[str, Any], grid).get("band"),
                }
                if isinstance(grid, Mapping)
                else None
            ),
            "scenarios": branch_c.get("scenarios"),
            "conditional_comparison": branch_c.get("conditional_comparison"),
            "independent_growth_interval": branch_c.get("independent_growth_interval"),
            "trailing_performance": branch_c.get("trailing_performance"),
            "hard_supply_reference": branch_c.get("hard_supply_reference"),
            "wyckoff_reference": branch_c.get("wyckoff_reference"),
        },
        "context_anchor": report.get("context_anchor"),
        "valuation_premises": report.get("valuation_premises"),
    }

    hits = scan_forbidden_terms(compact, forbidden_terms)
    if hits:
        redacted = _redact_forbidden_terms(compact, forbidden_terms)
        redacted["forbidden_term_audit"] = {
            "passed": False,
            "hit_count": len(hits),
            "redacted": True,
        }
        return cast(dict[str, Any], redacted)
    compact["forbidden_term_audit"] = {
        "passed": True,
        "hit_count": 0,
        "redacted": False,
    }
    return compact


def evaluate_expectation_v2_for_l4(
    f10_bundle: Mapping[str, Any],
    *,
    as_of_date: str,
    symbol: str,
    name: str = "",
    asset_type: str = "STOCK",
    is_bank: bool | None = None,
    price_unadjusted: float | None = None,
    last_close: float | None = None,
    pe_ttm: float | None = None,
    pb: float | None = None,
    total_mcap_yi: float | None = None,
    turnover_rate_pct: float | None = None,
    daily_bars: Sequence[Mapping[str, Any]] | None = None,
    hfq_bars: Sequence[Mapping[str, Any]] | None = None,
    index_bars: Sequence[Mapping[str, Any]] | None = None,
    dividends: Sequence[Mapping[str, Any]] | None = None,
    supply_sector: str | None = None,
    context_port: ContextAnchorPort | None = None,
    journal_entries: Sequence[Mapping[str, Any]] = (),
    allow_demo_journal: bool = False,
    config: V2Config | None = None,
) -> dict[str, Any]:
    """Read-only L4 adapter: F10 bundle + bars -> compact IDEA-005 V2 block.

    Never mutates inputs, never performs network I/O, and never changes the
    caller's L4 status.  Returns a compact, JSON-serializable structure suitable
    for the front-end ``ExpectationGapCard``.
    """

    as_of = _norm_date(as_of_date)
    if as_of is None:
        raise ValueError(f"invalid as_of_date: {as_of_date!r}; expected YYYY-MM-DD")
    bundle = _mapping(f10_bundle)
    profile = _mapping(bundle.get("company_profile"))
    kind = (
        "ETF"
        if asset_type.upper() == "ETF"
        else "FINANCIAL"
        if (
            bool(is_bank)
            or (is_bank is None and (bool(bundle.get("is_bank")) or bool(profile.get("is_bank"))))
        )
        else "STOCK"
    )
    display_name = name or str(
        profile.get("org_name") or profile.get("security_name_abbr") or symbol
    )

    if price_unadjusted is not None:
        price = _to_float(price_unadjusted)
    elif last_close is not None:
        price = _to_float(last_close)
    else:
        price = _v2_unadjusted_price(bundle, as_of)

    if hfq_bars is not None:
        bars_hfq = _v2_extract_hfq_bars(hfq_bars, as_of, require_hfq_prefix=False)
    elif daily_bars is not None:
        bars_hfq = _v2_extract_hfq_bars(daily_bars, as_of, require_hfq_prefix=True)
    else:
        bars_hfq = []
    index_clean = _v2_extract_index_bars(index_bars or (), as_of)

    dividends_rows: list[Mapping[str, Any]] = []
    if dividends is not None:
        dividends_rows = [row for row in dividends if isinstance(row, Mapping)]
    else:
        raw_dividends = bundle.get("dividends")
        if isinstance(raw_dividends, list):
            dividends_rows = [
                cast(Mapping[str, Any], item) for item in raw_dividends if isinstance(item, Mapping)
            ]

    resolved_sector = supply_sector
    if resolved_sector is None:
        sector_hint = profile.get("pilot_supply_industry") or profile.get("tdx30_industry")
        resolved_sector = str(sector_hint) if sector_hint else None

    guidance = _v2_guidance_rows(bundle)
    financials = _v2_financial_rows(bundle, as_of)
    total_shares = _v2_total_shares(bundle, as_of)
    base_cfg = config if config is not None else load_default_v2_config()
    cfg = with_as_of_date(base_cfg, as_of)

    entry: dict[str, Any] = {
        "symbol": symbol,
        "name": display_name,
        "kind": kind,
        "group": "L4_ON_DEMAND",
        "role": "RESEARCH",
        "sector": str(profile.get("industry_csrc1") or profile.get("em2016") or ""),
        "supply_ledger_sector": resolved_sector,
        "bars": bars_hfq,
        "snapshot": {
            "price_unadjusted": price,
            "total_shares": total_shares,
            "pe_ttm": pe_ttm,
            "pb": pb,
            "total_mcap_yi": total_mcap_yi,
            "turnover_rate_pct": turnover_rate_pct,
        },
        "financials": financials,
        "guidance": guidance,
        "dividends": dividends_rows,
    }
    news_port = NoticeAndManualExpectationAdapter(guidance_by_symbol={symbol: guidance})
    try:
        report = build_v2_security_report(
            entry,
            index_bars=index_clean,
            config=cfg,
            consensus_port=NullFreeConsensusAdapter(),
            news_port=news_port,
            context_port=context_port,
            journal_entries=journal_entries,
            allow_demo_journal=allow_demo_journal,
        )
    except Exception as exc:  # noqa: BLE001 - honest L4 degradation, never break diagnosis
        return _v2_degraded_payload(
            symbol=symbol,
            name=display_name,
            kind=kind,
            as_of_date=as_of,
            reason=f"{type(exc).__name__}: {exc}",
        )
    terms = cfg.forbidden_terms or DEFAULT_FORBIDDEN_TERMS
    return _project_v2_for_l4(report, forbidden_terms=terms)


# --------------------------------------------------------------------------- #
# 1. On-demand fundamentals (IDEA-001 V4 generic health + IDEA-005 Branch B)
# --------------------------------------------------------------------------- #
def evaluate_ondemand_fundamentals(
    f10_bundle: Mapping[str, Any],
    *,
    as_of_date: str,
    last_close: float | None = None,
    daily_bars: Sequence[Mapping[str, Any]] | None = None,
    expectation_v2_payload: Mapping[str, Any] | None = None,
    include_expectation_v2: bool = False,
    expectation_v2_context_port: ContextAnchorPort | None = None,
    expectation_v2_journal_entries: Sequence[Mapping[str, Any]] = (),
    expectation_v2_allow_demo_journal: bool = False,
    expectation_v2_hfq_bars: Sequence[Mapping[str, Any]] | None = None,
    expectation_v2_index_bars: Sequence[Mapping[str, Any]] | None = None,
    expectation_v2_dividends: Sequence[Mapping[str, Any]] | None = None,
    expectation_v2_symbol: str | None = None,
    expectation_v2_name: str | None = None,
) -> dict[str, Any]:
    """Evaluate on-demand F10 fundamentals with strict PIT and honest gaps.

    The IDEA-005 V2 expectation-gap block is attached only when the caller
    explicitly supplies ``expectation_v2_payload`` or sets
    ``include_expectation_v2=True``; without them every existing field, value
    and status is unchanged.
    """

    as_of = _norm_date(as_of_date)
    if as_of is None:
        raise ValueError(f"invalid as_of_date: {as_of_date!r}; expected YYYY-MM-DD")
    bundle = _mapping(f10_bundle)
    profile = _mapping(bundle.get("company_profile"))
    is_bank = bool(bundle.get("is_bank")) or bool(profile.get("is_bank"))

    main_rows, main_stats = _pit_filter_notice(_rows_from_bundle(bundle, "main_indicators"), as_of)
    balance_rows, balance_stats = _pit_filter_notice(
        _rows_from_bundle(bundle, "balance_sheet"), as_of
    )
    income_rows, income_stats = _pit_filter_notice(
        _rows_from_bundle(bundle, "income_statement"), as_of
    )
    cash_rows, cash_stats = _pit_filter_notice(
        _rows_from_bundle(bundle, "cashflow_statement"), as_of
    )
    bank_rows, bank_stats = _pit_filter_notice(_rows_from_bundle(bundle, "bank_indicators"), as_of)
    pit_stats: dict[str, Any] = {
        "rule": "notice_date < as_of_date (same-day excluded)",
        "as_of_date": as_of,
        "main_indicators": main_stats,
        "balance_sheet": balance_stats,
        "income_statement": income_stats,
        "cashflow_statement": cash_stats,
        "bank_indicators": bank_stats,
    }

    latest_main = _latest(main_rows)
    latest_balance = _latest(balance_rows)
    latest_income = _latest(income_rows)
    latest_bank = _latest(bank_rows)

    # ---- latest period metrics ------------------------------------------ #
    def _main_value(key: str) -> Any:
        return latest_main.get(key) if latest_main is not None else None

    revenue = _to_float(_main_value("revenue"))
    if revenue is None and latest_income is not None:
        revenue = _to_float(_first(latest_income, "total_operating_revenue", "operating_revenue"))
    revenue_yoy = _to_float(_main_value("revenue_yoy"))
    parent_net_profit = _to_float(_main_value("parent_net_profit"))
    if parent_net_profit is None and latest_income is not None:
        parent_net_profit = _to_float(latest_income.get("net_profit_parent"))
    parent_net_profit_yoy = _to_float(_main_value("parent_net_profit_yoy"))
    net_profit_adjusted = _to_float(_main_value("net_profit_adjusted"))
    net_profit_adjusted_yoy = _to_float(_main_value("net_profit_adjusted_yoy"))
    eps_basic = _to_float(_main_value("eps_basic"))
    if eps_basic is None and latest_income is not None:
        eps_basic = _to_float(latest_income.get("eps_basic"))
    roe_weighted = _to_float(_main_value("roe_weighted"))
    gross_margin = _to_float(_main_value("gross_margin"))
    debt_ratio = _to_float(_main_value("debt_ratio"))
    cash_per_share = _to_float(_main_value("cash_per_share"))

    total_shares = _to_float(_main_value("total_shares"))
    if total_shares is None:
        for row in reversed(main_rows):
            candidate = _to_float(row.get("total_shares"))
            if candidate is not None:
                total_shares = candidate
                break
    bps = _to_float(_main_value("bps"))
    if bps is None:
        for row in reversed(main_rows):
            candidate = _to_float(row.get("bps"))
            if candidate is not None:
                bps = candidate
                break

    report_date = (
        latest_main.get("report_date")
        if latest_main is not None
        else latest_income.get("report_date")
        if latest_income is not None
        else None
    )
    report_type = (
        latest_main.get("report_type")
        if latest_main is not None
        else latest_income.get("report_type")
        if latest_income is not None
        else None
    )
    notice_date = (
        latest_main.get("notice_date")
        if latest_main is not None
        else latest_income.get("notice_date")
        if latest_income is not None
        else None
    )

    # ---- balance sheet -------------------------------------------------- #
    total_assets = (
        _to_float(latest_balance.get("total_assets")) if latest_balance is not None else None
    )
    total_liabilities = (
        _to_float(latest_balance.get("total_liabilities")) if latest_balance is not None else None
    )
    equity_parent = (
        _to_float(latest_balance.get("equity_parent")) if latest_balance is not None else None
    )
    equity_total = (
        _to_float(latest_balance.get("equity_total")) if latest_balance is not None else None
    )
    goodwill = _to_float(latest_balance.get("goodwill")) if latest_balance is not None else None
    goodwill_equity_base = equity_parent if equity_parent is not None else equity_total
    if latest_balance is None:
        goodwill_status = "NO_BALANCE_SHEET_DATA"
        goodwill_to_equity_ratio: float | None = None
    elif goodwill is None:
        goodwill_status = "NO_GOODWILL_OR_NOT_DISCLOSED"
        goodwill_to_equity_ratio = None
    elif goodwill_equity_base is None or goodwill_equity_base <= 0:
        goodwill_status = "EQUITY_NONPOSITIVE_OR_MISSING"
        goodwill_to_equity_ratio = None
    else:
        goodwill_status = "COMPUTED"
        goodwill_to_equity_ratio = goodwill / goodwill_equity_base

    # ---- valuation (deterministic) -------------------------------------- #
    price = _resolve_last_close(last_close, daily_bars, as_of)
    market_cap = price * total_shares if price is not None and total_shares is not None else None

    financial_rows: list[dict[str, Any]] = []
    for row in main_rows:
        if row.get("parent_net_profit") is not None and row.get("report_date"):
            financial_rows.append(dict(row))
    if not financial_rows:
        for row in income_rows:
            if row.get("net_profit_parent") is not None and row.get("report_date"):
                financial_rows.append(
                    {
                        "report_date": row.get("report_date"),
                        "notice_date": row.get("notice_date"),
                        "report_type": row.get("report_type"),
                        "parent_net_profit": row.get("net_profit_parent"),
                        "bps": None,
                        "roe_weighted": None,
                    }
                )

    ttm: dict[str, Any] | None = None
    try:
        ttm = reconstruct_ttm(financial_rows)
    except Exception:  # noqa: BLE001 - defensive degradation
        ttm = None
    ttm_net_profit = _to_float(ttm.get("ttm_net_profit")) if ttm is not None else None
    ttm_period = ttm.get("latest_period") if ttm is not None else None
    ttm_eps = (
        ttm_net_profit / total_shares
        if ttm_net_profit is not None and total_shares is not None and total_shares > 0
        else None
    )

    pe_ttm: float | None = None
    if price is None or total_shares is None:
        pe_status = "NO_PRICE_OR_SHARES"
    elif ttm_net_profit is None:
        pe_status = "INSUFFICIENT_QUARTERS"
    elif ttm_net_profit <= 0:
        pe_status = "NON_POSITIVE_TTM_EARNINGS"
    elif market_cap is not None:
        pe_ttm = market_cap / ttm_net_profit
        pe_status = "COMPUTED"
    else:
        pe_status = "NO_PRICE_OR_SHARES"

    if bps is None and equity_parent is not None and total_shares is not None and total_shares > 0:
        bps = equity_parent / total_shares
    pb: float | None = None
    if price is None:
        pb_status = "NO_PRICE"
    elif bps is None:
        pb_status = "MISSING_BPS"
    elif bps <= 0:
        pb_status = "NON_POSITIVE_BPS"
    else:
        pb = price / bps
        pb_status = "COMPUTED"

    # ---- cash quality (bank exempt) ------------------------------------- #
    cash_quality_ratio: float | None = None
    if is_bank:
        cash_quality_status = "BANK_EXEMPT"
    elif eps_basic is not None and eps_basic > 0 and cash_per_share is not None:
        cash_quality_ratio = cash_per_share / eps_basic
        cash_quality_status = "COMPUTED"
    else:
        cash_quality_status = "MISSING_OR_NONPOSITIVE_EPS"

    # ---- IDEA-001 V4 generic health checks ------------------------------ #
    checks: list[dict[str, Any]] = []
    red_flags: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    positives: list[dict[str, Any]] = []

    # 1) adjusted profit consecutive loss / deterioration
    adjusted_history = [
        row for row in main_rows if _to_float(row.get("net_profit_adjusted")) is not None
    ]
    if not adjusted_history:
        _add_check(
            checks,
            "NON_RECURRING_LOSS_CHECK",
            "UNKNOWN",
            "无 PIT 合规扣非净利润数据。",
        )
    else:
        last_two = adjusted_history[-2:]
        last_two_adj = [_to_float(row.get("net_profit_adjusted")) for row in last_two]
        consecutive_loss = len(last_two_adj) == 2 and all(
            value is not None and value < 0 for value in last_two_adj
        )
        status_parts: list[str] = []
        if consecutive_loss:
            status_parts.append("BLOCK")
            red_flags.append(
                _make_flag(
                    "CONSECUTIVE_ADJUSTED_LOSS",
                    "扣非连续亏损",
                    f"最近两期扣非归母净利润均为负（{last_two_adj}）。",
                    value=last_two_adj,
                )
            )
        elif net_profit_adjusted is not None and net_profit_adjusted < 0:
            status_parts.append("WARN")
            warnings.append(
                _make_flag(
                    "LATEST_ADJUSTED_LOSS",
                    "最新期扣非亏损",
                    f"最新合规报告期扣非归母净利润为负（{net_profit_adjusted}）。",
                    value=net_profit_adjusted,
                    severity="WARN",
                )
            )
        if net_profit_adjusted_yoy is not None and (
            net_profit_adjusted_yoy <= V2_ADJUSTED_PROFIT_COLLAPSE_YOY
        ):
            status_parts.append("WARN")
            warnings.append(
                _make_flag(
                    "ADJUSTED_PROFIT_DETERIORATION",
                    "扣非净利润同比恶化",
                    f"最新扣非净利润同比 {net_profit_adjusted_yoy * 100:.1f}%"
                    f"（阈值 <= {V2_ADJUSTED_PROFIT_COLLAPSE_YOY * 100:.0f}%）。",
                    value=round(net_profit_adjusted_yoy, 6),
                    severity="WARN",
                )
            )
        if (
            net_profit_adjusted is not None
            and net_profit_adjusted < 0
            and parent_net_profit is not None
            and parent_net_profit > 0
        ):
            status_parts.append("WARN")
            warnings.append(
                _make_flag(
                    "PROFIT_RELIANT_ON_NON_RECURRING",
                    "利润依赖非经常性损益",
                    "归母净利润为正但扣非为负，利润质量依赖非经常性损益。",
                    value={"parent_net_profit": parent_net_profit, "adjusted": net_profit_adjusted},
                    severity="WARN",
                )
            )
        if not status_parts:
            _add_check(
                checks,
                "NON_RECURRING_LOSS_CHECK",
                "PASS",
                f"最新扣非净利润 {net_profit_adjusted}，无连续亏损或同比恶化。",
                value=net_profit_adjusted,
            )
            if (
                net_profit_adjusted is not None
                and net_profit_adjusted > 0
                and net_profit_adjusted_yoy is not None
                and net_profit_adjusted_yoy > 0
            ):
                positives.append(
                    _make_flag(
                        "ADJUSTED_PROFIT_GROWTH",
                        "扣非利润同比增长",
                        f"最新扣非净利润同比 +{net_profit_adjusted_yoy * 100:.1f}%。",
                        value=round(net_profit_adjusted_yoy, 6),
                        severity="POSITIVE",
                    )
                )
        else:
            overall = "BLOCK" if "BLOCK" in status_parts else "WARN"
            _add_check(
                checks,
                "NON_RECURRING_LOSS_CHECK",
                overall,
                f"扣非检查触发：{', '.join(status_parts)}。",
                value=net_profit_adjusted,
            )

    # 2) low-PE declining trap
    if pe_ttm is None:
        _add_check(
            checks,
            "LOW_PE_TRAP_CHECK",
            "UNKNOWN",
            f"PE(TTM) 不可用（{pe_status}）。",
        )
    elif 0 < pe_ttm < V2_LOW_PE_TRAP_MAX_PE:
        declining = (net_profit_adjusted_yoy is not None and net_profit_adjusted_yoy < 0) or (
            parent_net_profit_yoy is not None and parent_net_profit_yoy < 0
        )
        if declining:
            warnings.append(
                _make_flag(
                    "LOW_PE_DECLINING_TRAP",
                    "低 PE 利润下滑陷阱",
                    f"PE(TTM) {pe_ttm:.2f} < {V2_LOW_PE_TRAP_MAX_PE}，但最新利润同比下滑。",
                    value=round(pe_ttm, 4),
                    severity="WARN",
                )
            )
            _add_check(
                checks,
                "LOW_PE_TRAP_CHECK",
                "WARN",
                f"低 PE({pe_ttm:.2f}) 伴随利润下滑，疑似价值陷阱。",
                value=round(pe_ttm, 4),
            )
        else:
            _add_check(
                checks,
                "LOW_PE_TRAP_CHECK",
                "PASS",
                f"低 PE({pe_ttm:.2f}) 但未见最新利润同比下滑。",
                value=round(pe_ttm, 4),
            )
    else:
        _add_check(
            checks,
            "LOW_PE_TRAP_CHECK",
            "PASS",
            f"PE(TTM) {pe_ttm:.2f} 不在低 PE 陷阱区间。",
            value=round(pe_ttm, 4),
        )

    # 3) cashflow divergence (non-bank only)
    if is_bank:
        _add_check(checks, "CASHFLOW_DIVERGENCE_CHECK", "NA", "银行豁免经营现金流/EPS 含金量。")
    else:
        ratio_history: list[float] = []
        for row in main_rows:
            row_eps = _to_float(row.get("eps_basic"))
            row_cash = _to_float(row.get("cash_per_share"))
            if row_eps is not None and row_eps > 0 and row_cash is not None:
                ratio_history.append(row_cash / row_eps)
        if eps_basic is None or cash_per_share is None:
            _add_check(
                checks,
                "CASHFLOW_DIVERGENCE_CHECK",
                "UNKNOWN",
                "缺少 EPS 或每股经营现金流，无法计算现金含金量。",
            )
        elif eps_basic > 0 and cash_per_share < 0:
            red_flags.append(
                _make_flag(
                    "SEVERE_CASHFLOW_DIVERGENCE",
                    "利润为正但经营现金流为负",
                    f"EPS={eps_basic} 为正，但每股经营现金流={cash_per_share} 为负，"
                    "利润与现金流严重背离。",
                    value={"eps_basic": eps_basic, "cash_per_share": cash_per_share},
                )
            )
            _add_check(
                checks,
                "CASHFLOW_DIVERGENCE_CHECK",
                "BLOCK",
                "利润为正但经营现金流为负（严重背离）。",
            )
        elif len(ratio_history) >= 2 and all(
            ratio < V2_SEVERE_CASH_QUALITY for ratio in ratio_history[-2:]
        ):
            red_flags.append(
                _make_flag(
                    "PERSISTENT_CASHFLOW_DIVERGENCE",
                    "经营现金流持续显著弱于利润",
                    f"最近两期现金含金量均低于 {V2_SEVERE_CASH_QUALITY}："
                    f"{[round(x, 4) for x in ratio_history[-2:]]}。",
                    value=[round(x, 4) for x in ratio_history[-2:]],
                )
            )
            _add_check(
                checks,
                "CASHFLOW_DIVERGENCE_CHECK",
                "BLOCK",
                "利润为正但经营现金流连续两期显著弱于利润。",
            )
        elif (
            eps_basic > 0
            and cash_quality_ratio is not None
            and (cash_quality_ratio < V2_CASH_QUALITY_MIN)
        ):
            warnings.append(
                _make_flag(
                    "LOW_CASH_CONVERSION",
                    "现金含金量偏低",
                    f"每股经营现金流/EPS = {cash_quality_ratio:.2f}"
                    f"（低于 {V2_CASH_QUALITY_MIN}）。",
                    value=round(cash_quality_ratio, 4),
                    severity="WARN",
                )
            )
            _add_check(
                checks,
                "CASHFLOW_DIVERGENCE_CHECK",
                "WARN",
                f"现金含金量 {cash_quality_ratio:.2f} 低于 {V2_CASH_QUALITY_MIN}。",
                value=round(cash_quality_ratio, 4),
            )
        else:
            _add_check(
                checks,
                "CASHFLOW_DIVERGENCE_CHECK",
                "PASS",
                "经营现金流与利润未出现显著背离。",
                value=_round(cash_quality_ratio, 4),
            )
            if cash_quality_ratio is not None and cash_quality_ratio >= 1.0:
                positives.append(
                    _make_flag(
                        "STRONG_CASH_CONVERSION",
                        "现金含金量充足",
                        f"每股经营现金流/EPS = {cash_quality_ratio:.2f}。",
                        value=round(cash_quality_ratio, 4),
                        severity="POSITIVE",
                    )
                )

    # 4) high leverage (non-bank only)
    if is_bank:
        _add_check(checks, "HIGH_LEVERAGE_CHECK", "NA", "银行/非银金融豁免资产负债率警戒。")
    elif debt_ratio is None:
        _add_check(checks, "HIGH_LEVERAGE_CHECK", "UNKNOWN", "缺少资产负债率数据。")
    elif debt_ratio >= V2_HIGH_DEBT_RATIO_PCT:
        warnings.append(
            _make_flag(
                "HIGH_DEBT_RATIO",
                "高负债警戒",
                f"资产负债率 {debt_ratio:.2f}% >= {V2_HIGH_DEBT_RATIO_PCT:.0f}%。",
                value=round(debt_ratio, 4),
                severity="WARN",
            )
        )
        _add_check(
            checks,
            "HIGH_LEVERAGE_CHECK",
            "WARN",
            f"资产负债率 {debt_ratio:.2f}% 超过 {V2_HIGH_DEBT_RATIO_PCT:.0f}% 警戒线。",
            value=round(debt_ratio, 4),
        )
    else:
        _add_check(
            checks,
            "HIGH_LEVERAGE_CHECK",
            "PASS",
            f"资产负债率 {debt_ratio:.2f}% 低于 {V2_HIGH_DEBT_RATIO_PCT:.0f}% 警戒线。",
            value=round(debt_ratio, 4),
        )

    # 5) balance sheet identity
    balance_identity: dict[str, Any] = {
        "total_assets": total_assets,
        "total_liabilities": total_liabilities,
        "equity_total": equity_total,
        "difference": None,
        "tolerance": None,
        "status": "UNKNOWN",
    }
    if total_assets is not None and total_liabilities is not None and equity_total is not None:
        difference = abs(total_assets - (total_liabilities + equity_total))
        tolerance = max(1.0, abs(total_assets) * 0.005)
        identity_ok = difference <= tolerance
        balance_identity.update(
            {
                "difference": round(difference, 4),
                "tolerance": round(tolerance, 4),
                "status": "PASS" if identity_ok else "WARN",
            }
        )
        if identity_ok:
            _add_check(
                checks,
                "BALANCE_IDENTITY_CHECK",
                "PASS",
                f"资产总计与负债+所有者权益差异 {difference:.4f} 在容差内。",
                value=round(difference, 4),
            )
        else:
            warnings.append(
                _make_flag(
                    "BALANCE_SHEET_IDENTITY_MISMATCH",
                    "资产负债表恒等式偏差",
                    f"|总资产-(总负债+所有者权益)|={difference:.4f} 超过容差 {tolerance:.4f}。",
                    value=round(difference, 4),
                    severity="WARN",
                )
            )
            _add_check(
                checks,
                "BALANCE_IDENTITY_CHECK",
                "WARN",
                f"资产=负债+权益 恒等式偏差 {difference:.4f} 超过容差。",
                value=round(difference, 4),
            )
    else:
        _add_check(
            checks,
            "BALANCE_IDENTITY_CHECK",
            "UNKNOWN",
            "缺少资产负债表关键字段，无法校验恒等式。",
        )

    # 6) bank special risk checks
    bank_metrics: dict[str, Any] | None = None
    if is_bank:
        npl = (
            _to_float(latest_bank.get("non_performing_loan_ratio"))
            if latest_bank is not None
            else None
        )
        provision = (
            _to_float(latest_bank.get("provision_coverage_ratio"))
            if latest_bank is not None
            else None
        )
        core_tier1 = (
            _to_float(latest_bank.get("core_tier1_capital_ratio"))
            if latest_bank is not None
            else None
        )
        bank_metrics = {
            "report_date": latest_bank.get("report_date") if latest_bank is not None else None,
            "notice_date": latest_bank.get("notice_date") if latest_bank is not None else None,
            "non_performing_loan_ratio": npl,
            "provision_coverage_ratio": provision,
            "core_tier1_capital_ratio": core_tier1,
            "net_interest_margin": (
                _to_float(latest_bank.get("net_interest_margin"))
                if latest_bank is not None
                else None
            ),
            "capital_adequacy_ratio": (
                _to_float(latest_bank.get("capital_adequacy_ratio"))
                if latest_bank is not None
                else None
            ),
            "caliber": "percent_as_reported; 阈值 V1_CANDIDATE_UNCALIBRATED",
        }
        bank_statuses: list[str] = []
        if npl is None and provision is None and core_tier1 is None:
            _add_check(
                checks,
                "BANK_RISK_CHECK",
                "UNKNOWN",
                "银行专项指标（不良率/拨备覆盖率/核心一级资本充足率）缺失。",
            )
        else:
            if npl is not None:
                if npl >= V2_BANK_NPL_BLOCK_PCT:
                    bank_statuses.append("BLOCK")
                    red_flags.append(
                        _make_flag(
                            "BANK_HIGH_RISK",
                            "银行不良率过高",
                            f"不良贷款率 {npl:.2f}% >= {V2_BANK_NPL_BLOCK_PCT:.1f}%。",
                            value=round(npl, 4),
                        )
                    )
                elif npl >= V2_BANK_NPL_WARN_PCT:
                    bank_statuses.append("WARN")
                    warnings.append(
                        _make_flag(
                            "BANK_ELEVATED_NPL",
                            "银行不良率偏高",
                            f"不良贷款率 {npl:.2f}% >= {V2_BANK_NPL_WARN_PCT:.1f}%。",
                            value=round(npl, 4),
                            severity="WARN",
                        )
                    )
            if provision is not None:
                if provision < V2_BANK_PROVISION_BLOCK_PCT:
                    bank_statuses.append("BLOCK")
                    red_flags.append(
                        _make_flag(
                            "BANK_HIGH_RISK",
                            "银行拨备覆盖率不足",
                            f"拨备覆盖率 {provision:.2f}% < {V2_BANK_PROVISION_BLOCK_PCT:.1f}%。",
                            value=round(provision, 4),
                        )
                    )
                elif provision < V2_BANK_PROVISION_WARN_PCT:
                    bank_statuses.append("WARN")
                    warnings.append(
                        _make_flag(
                            "BANK_LOW_PROVISION_COVERAGE",
                            "银行拨备覆盖率偏低",
                            f"拨备覆盖率 {provision:.2f}% < {V2_BANK_PROVISION_WARN_PCT:.1f}%。",
                            value=round(provision, 4),
                            severity="WARN",
                        )
                    )
            if core_tier1 is not None:
                if core_tier1 < V2_BANK_CORE_TIER1_BLOCK_PCT:
                    bank_statuses.append("BLOCK")
                    red_flags.append(
                        _make_flag(
                            "BANK_HIGH_RISK",
                            "银行核心一级资本充足率不足",
                            f"核心一级资本充足率 {core_tier1:.2f}% < "
                            f"{V2_BANK_CORE_TIER1_BLOCK_PCT:.1f}%。",
                            value=round(core_tier1, 4),
                        )
                    )
                elif core_tier1 < V2_BANK_CORE_TIER1_WARN_PCT:
                    bank_statuses.append("WARN")
                    warnings.append(
                        _make_flag(
                            "BANK_LOW_CORE_TIER1",
                            "银行核心一级资本充足率偏低",
                            f"核心一级资本充足率 {core_tier1:.2f}% < "
                            f"{V2_BANK_CORE_TIER1_WARN_PCT:.1f}%。",
                            value=round(core_tier1, 4),
                            severity="WARN",
                        )
                    )
            if "BLOCK" in bank_statuses:
                _add_check(checks, "BANK_RISK_CHECK", "BLOCK", "银行专项风险指标触发拦截。")
            elif "WARN" in bank_statuses:
                _add_check(checks, "BANK_RISK_CHECK", "WARN", "银行专项风险指标触发警戒。")
            else:
                _add_check(
                    checks,
                    "BANK_RISK_CHECK",
                    "PASS",
                    "银行专项指标未见异常（按未校准阈值）。",
                )
                positives.append(
                    _make_flag(
                        "BANK_METRICS_HEALTHY",
                        "银行专项指标稳健",
                        f"不良率 {npl}%，拨备覆盖率 {provision}%，核心一级 {core_tier1}%。",
                        value=bank_metrics,
                        severity="POSITIVE",
                    )
                )
    else:
        _add_check(checks, "BANK_RISK_CHECK", "NA", "非银行/非银金融，不适用银行专项指标。")

    # ---- overall status -------------------------------------------------- #
    check_statuses = [str(check["status"]) for check in checks]
    has_pit_financials = report_date is not None or bool(financial_rows)
    if any(status == "BLOCK" for status in check_statuses):
        overall_status = "BLOCK"
    elif any(status == "WARN" for status in check_statuses):
        overall_status = "WARN"
    elif not has_pit_financials:
        overall_status = "UNKNOWN"
    else:
        overall_status = "PASS"

    # ---- IDEA-005 reverse valuation Branch B ---------------------------- #
    roe_ratio = roe_weighted / 100.0 if roe_weighted is not None else None
    reverse_valuation = _evaluate_reverse_valuation(
        is_bank=is_bank,
        price=price,
        pb=pb,
        roe_ratio=roe_ratio,
        ttm_net_profit=ttm_net_profit,
        total_shares=total_shares,
        ttm_eps=ttm_eps,
    )
    sue = _evaluate_sue(financial_rows, total_shares)

    notes: list[str] = []
    if not has_pit_financials:
        notes.append("严格 PIT 下无合规财务数据（notice_date < as_of_date）。")
    if main_stats["excluded_missing_notice_date"] > 0:
        notes.append(
            f"{main_stats['excluded_missing_notice_date']} 条主指标缺少 notice_date，"
            "未纳入 PIT 体检。"
        )
    if main_stats["excluded_same_day_or_future"] > 0:
        notes.append(
            f"{main_stats['excluded_same_day_or_future']} 条主指标 notice_date >= as_of_date，"
            "按严格 PIT 排除。"
        )
    if is_bank:
        notes.append("银行/非银金融：资产负债率、毛利率与现金含金量按 IDEA-001 规则豁免。")
    notes.append("IDEA-005 反向估值 Branch A 恒为 NOT_TESTABLE / NO_FREE_HISTORICAL_CONSENSUS。")

    metrics: dict[str, Any] = {
        "report_date": report_date,
        "report_type": report_type,
        "notice_date": notice_date,
        "revenue": _round(revenue, 2),
        "revenue_yoy": _round(revenue_yoy, 6),
        "parent_net_profit": _round(parent_net_profit, 2),
        "parent_net_profit_yoy": _round(parent_net_profit_yoy, 6),
        "net_profit_adjusted": _round(net_profit_adjusted, 2),
        "net_profit_adjusted_yoy": _round(net_profit_adjusted_yoy, 6),
        "roe_weighted_pct": _round(roe_weighted, 4),
        "gross_margin_pct": _round(gross_margin, 4),
        "debt_ratio_pct": _round(debt_ratio, 4),
        "eps_basic": _round(eps_basic, 4),
        "bps": _round(bps, 4),
        "cash_per_share": _round(cash_per_share, 4),
        "cash_quality_ratio": _round(cash_quality_ratio, 4),
        "cash_quality_status": cash_quality_status,
        "total_shares": _round(total_shares, 2),
        "ttm_parent_net_profit": _round(ttm_net_profit, 2),
        "ttm_eps": _round(ttm_eps, 4),
        "ttm_period": ttm_period,
        "total_assets": _round(total_assets, 2),
        "total_liabilities": _round(total_liabilities, 2),
        "equity_parent": _round(equity_parent, 2),
        "equity_total": _round(equity_total, 2),
        "goodwill": _round(goodwill, 2),
        "goodwill_status": goodwill_status,
        "goodwill_to_equity_ratio": _round(goodwill_to_equity_ratio, 6),
        "last_close": _round(price, 4),
        "market_cap": _round(market_cap, 2),
        "pe_ttm": _round(pe_ttm, 4),
        "pe_status": pe_status,
        "pb": _round(pb, 4),
        "pb_status": pb_status,
        "balance_identity": balance_identity,
        "bank_metrics": bank_metrics,
    }

    evidences: list[dict[str, Any]] = [
        {
            "key": "fundamentals.latest_period",
            "label": "按需 F10 最新 PIT 合规财报期",
            "value": {
                "report_date": report_date,
                "report_type": report_type,
                "notice_date": notice_date,
                "revenue": _round(revenue, 2),
                "parent_net_profit": _round(parent_net_profit, 2),
                "net_profit_adjusted": _round(net_profit_adjusted, 2),
                "roe_weighted_pct": _round(roe_weighted, 4),
            },
            "source": "eastmoney.f10 (RPT_F10_FINANCE_MAINFINADATA)",
            "as_of": as_of,
            "note": "严格 PIT：notice_date < as_of_date（同日排除）",
        },
        {
            "key": "fundamentals.valuation",
            "label": "确定性 PE(TTM)/PB 与商誉",
            "value": {
                "pe_ttm": _round(pe_ttm, 4),
                "pe_status": pe_status,
                "pb": _round(pb, 4),
                "pb_status": pb_status,
                "market_cap": _round(market_cap, 2),
                "goodwill": _round(goodwill, 2),
                "goodwill_status": goodwill_status,
                "goodwill_to_equity_ratio": _round(goodwill_to_equity_ratio, 6),
            },
            "source": "按需 F10 + 最近收盘价（未复权）",
            "as_of": as_of,
            "note": "GOODWILL 缺失标 NO_GOODWILL_OR_NOT_DISCLOSED，绝不补 0",
        },
        {
            "key": "fundamentals.reverse_valuation",
            "label": "IDEA-005 反向估值 Branch A/B",
            "value": reverse_valuation,
            "source": "research_audit.expectation_workbench",
            "as_of": as_of,
            "note": "Branch A 恒 NOT_TESTABLE；Branch B 为研究脚手架，非公允价值裁决",
        },
        {
            "key": "fundamentals.checks",
            "label": "IDEA-001 V4 通用财报体检",
            "value": checks,
            "source": "stock_diagnosis.v2_evaluators",
            "as_of": as_of,
            "note": f"阈值状态 {V2_PARAM_STATUS}",
        },
    ]

    result: dict[str, Any] = {
        "status": overall_status,
        "as_of_date": as_of,
        "is_bank": is_bank,
        "has_pit_financials": has_pit_financials,
        "pit_stats": pit_stats,
        "metrics": metrics,
        "checks": checks,
        "red_flags": red_flags,
        "warnings": warnings,
        "positives": positives,
        "reverse_valuation": reverse_valuation,
        "sue": sue,
        "evidences": evidences,
        "notes": notes,
        "governance": {
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "param_status": V2_PARAM_STATUS,
        },
    }
    v2_block: dict[str, Any] | None = None
    if expectation_v2_payload is not None:
        if not isinstance(expectation_v2_payload, Mapping):
            raise ValueError("expectation_v2_payload must be a mapping")
        v2_block = dict(expectation_v2_payload)
    elif include_expectation_v2:
        v2_symbol = expectation_v2_symbol or str(bundle.get("secucode") or bundle.get("code") or "")
        v2_profile = _mapping(bundle.get("company_profile"))
        v2_name = expectation_v2_name or str(
            v2_profile.get("org_name") or v2_profile.get("security_name_abbr") or v2_symbol
        )
        v2_block = evaluate_expectation_v2_for_l4(
            bundle,
            as_of_date=as_of,
            symbol=v2_symbol,
            name=v2_name,
            asset_type=str(bundle.get("asset_type") or "STOCK"),
            is_bank=is_bank,
            last_close=price,
            pe_ttm=pe_ttm,
            pb=pb,
            daily_bars=daily_bars,
            hfq_bars=expectation_v2_hfq_bars,
            index_bars=expectation_v2_index_bars,
            dividends=expectation_v2_dividends,
            context_port=expectation_v2_context_port,
            journal_entries=expectation_v2_journal_entries,
            allow_demo_journal=expectation_v2_allow_demo_journal,
        )
    if v2_block is not None:
        result["expectation_v2"] = v2_block
        v2_evidences = list(evidences)
        v2_evidences.append(
            {
                "key": "fundamentals.expectation_v2",
                "label": "IDEA-005 V2 全市场预期差与反向估值（只读可扩展区块）",
                "value": {
                    "branch_a_status": _mapping(v2_block.get("branch_a")).get("status"),
                    "reaction_quadrant": _mapping(
                        _mapping(v2_block.get("branch_b1")).get("reaction_quadrant")
                    ).get("quadrant"),
                    "branch_c_guard": _mapping(v2_block.get("branch_c")).get("guard"),
                    "forbidden_term_audit": v2_block.get("forbidden_term_audit"),
                },
                "source": "research_audit.expectation_v2",
                "as_of": as_of,
                "note": "status=PROPOSED; authority=False; investment_value=UNKNOWN",
            }
        )
        result["evidences"] = v2_evidences
    return result


# --------------------------------------------------------------------------- #
# 2. Supply-side risk scan (unlocks / holder changes / pledges / forecasts)
# --------------------------------------------------------------------------- #
def _section(
    supply_events: Mapping[str, Any], key: str, default_pit_mode: str
) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    section = _mapping(supply_events.get(key))
    rows_raw = section.get("rows")
    rows = (
        [dict(cast(Mapping[str, Any], row)) for row in rows_raw if isinstance(row, Mapping)]
        if isinstance(rows_raw, list)
        else []
    )
    status = str(section.get("endpoint_status") or "")
    if not status:
        status = str(_mapping(section.get("endpoint_meta")).get("status") or "UNKNOWN")
    section.setdefault("pit_mode", default_pit_mode)
    return section, rows, status


def _is_fetch_error(status: str) -> bool:
    return status in {"ERROR", "SCHEMA_ERROR", "OFFLINE_CACHE_MISS"}


def evaluate_supply_risks(
    f10_bundle: Mapping[str, Any],
    *,
    as_of_date: str,
    goodwill_ratio: float | None = None,
    goodwill_status: str = "UNKNOWN",
) -> dict[str, Any]:
    """Evaluate supply-side red/yellow flags with strict PIT discipline."""

    as_of = _norm_date(as_of_date)
    if as_of is None:
        raise ValueError(f"invalid as_of_date: {as_of_date!r}; expected YYYY-MM-DD")
    as_of_obj = date.fromisoformat(as_of)
    bundle = _mapping(f10_bundle)
    supply_events = _mapping(bundle.get("supply_events"))
    observed_at = _norm_date(_first(bundle, "observed_at", "fetched_at"))

    red_flags: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    positives: list[dict[str, Any]] = []
    pit_notes: list[str] = []
    data_gaps: list[str] = []
    evidences: list[dict[str, Any]] = []
    metrics: dict[str, Any] = {}

    # ---- 1) holder changes (PIT_STRICT_NOTICE_DATE) --------------------- #
    holder_section, holder_rows, holder_status = _section(
        supply_events, "holder_changes", "PIT_STRICT_NOTICE_DATE"
    )
    holder_pit_mode = str(holder_section.get("pit_mode") or "PIT_STRICT_NOTICE_DATE")
    holder_kept, holder_stats = _pit_filter_notice(holder_rows, as_of)
    holder_window_start = (as_of_obj - timedelta(days=V2_HOLDER_WINDOW_DAYS)).isoformat()
    recent_holder: list[dict[str, Any]] = []
    for row in holder_kept:
        notice_date = str(row.get("notice_date") or "")
        if notice_date < holder_window_start or notice_date >= as_of:
            continue
        recent_holder.append(row)
    reductions: list[dict[str, Any]] = []
    increases: list[dict[str, Any]] = []
    for row in recent_holder:
        direction = str(row.get("direction") or "")
        if "减持" in direction:
            reductions.append(row)
        elif "增持" in direction:
            increases.append(row)
    for row in reductions:
        ratio = _to_float(row.get("change_ratio"))
        ratio_abs = abs(ratio) if ratio is not None else None
        major = ratio_abs is not None and ratio_abs >= V2_HOLDER_MAJOR_REDUCTION_RATIO_PCT
        detail = (
            f"{row.get('notice_date')} {row.get('holder_name') or '股东'} "
            f"{row.get('direction')}（变动比例 {ratio_abs if ratio_abs is not None else '未知'}%）"
        )
        if major:
            red_flags.append(
                _make_flag(
                    "MAJOR_HOLDER_REDUCTION",
                    "近 90 日大额减持",
                    detail,
                    value=ratio_abs,
                    severity="BLOCK",
                    pit_mode=holder_pit_mode,
                )
            )
        else:
            warnings.append(
                _make_flag(
                    "RECENT_HOLDER_REDUCTION",
                    "近 90 日股东减持",
                    detail,
                    value=ratio_abs,
                    severity="WARN",
                    pit_mode=holder_pit_mode,
                )
            )
    for row in increases:
        ratio = _to_float(row.get("change_ratio"))
        positives.append(
            _make_flag(
                "RECENT_HOLDER_INCREASE",
                "近 90 日股东增持",
                f"{row.get('notice_date')} {row.get('holder_name') or '股东'} "
                f"{row.get('direction')}（变动比例 {ratio if ratio is not None else '未知'}%）",
                value=abs(ratio) if ratio is not None else None,
                severity="POSITIVE",
                pit_mode=holder_pit_mode,
            )
        )
    if _is_fetch_error(holder_status):
        data_gaps.append(f"holder_changes 抓取失败：{holder_status}")
        holder_event_status = "FETCH_ERROR"
    elif holder_status in {"EMPTY", "OK"} and not holder_rows:
        holder_event_status = "EMPTY"
    elif recent_holder:
        holder_event_status = "HAS_EVENTS"
    else:
        holder_event_status = "EMPTY"
    if holder_stats["excluded_missing_notice_date"] > 0:
        pit_notes.append(
            f"增减持：{holder_stats['excluded_missing_notice_date']} 条缺少公告日，"
            "按严格 PIT 剔除。"
        )
    if holder_stats["excluded_same_day_or_future"] > 0:
        pit_notes.append(
            f"增减持：{holder_stats['excluded_same_day_or_future']} 条公告日 >= as_of_date，"
            "按严格 PIT 排除。"
        )
    metrics["holder_changes"] = {
        "event_status": holder_event_status,
        "endpoint_status": holder_status,
        "pit_mode": holder_pit_mode,
        "window_days": V2_HOLDER_WINDOW_DAYS,
        "pit_stats": holder_stats,
        "recent_reductions": len(reductions),
        "recent_increases": len(increases),
        "recent_records": [
            {
                "notice_date": row.get("notice_date"),
                "direction": row.get("direction"),
                "holder_name": row.get("holder_name"),
                "change_ratio": _to_float(row.get("change_ratio")),
            }
            for row in recent_holder[:10]
        ],
    }
    evidences.append(
        {
            "ref_id": "L5.supply.holder_changes",
            "label": "股东增减持（严格公告日 PIT）",
            "value": {
                "event_status": holder_event_status,
                "recent_reductions": len(reductions),
                "recent_increases": len(increases),
                "pit_stats": holder_stats,
            },
            "source": "eastmoney.f10 RPT_SHARE_HOLDER_INCREASE",
            "as_of": as_of,
            "note": f"pit_mode={holder_pit_mode}; 近 {V2_HOLDER_WINDOW_DAYS} 日窗口",
        }
    )

    # ---- 2) earnings forecasts (PIT_STRICT_NOTICE_DATE) ----------------- #
    forecast_section, forecast_rows, forecast_status = _section(
        supply_events, "forecasts", "PIT_STRICT_NOTICE_DATE"
    )
    forecast_pit_mode = str(forecast_section.get("pit_mode") or "PIT_STRICT_NOTICE_DATE")
    forecast_kept, forecast_stats = _pit_filter_notice(forecast_rows, as_of)
    latest_report_period: str | None = None
    for main_row in _rows_from_bundle(bundle, "main_indicators"):
        notice = _norm_date(main_row.get("notice_date"))
        rep = _norm_date(main_row.get("report_date"))
        if notice is not None and notice < as_of and rep is not None:
            if latest_report_period is None or rep > latest_report_period:
                latest_report_period = rep
    latest_forecast: dict[str, Any] | None = None
    if forecast_kept:
        latest_forecast = max(
            forecast_kept,
            key=lambda row: (
                str(row.get("notice_date") or ""),
                str(row.get("report_date") or ""),
            ),
        )
    forecast_window_start = (as_of_obj - timedelta(days=V2_FORECAST_WINDOW_DAYS)).isoformat()
    forecast_assessed = False
    forecast_tone = "NONE"
    if latest_forecast is not None:
        f_notice = str(latest_forecast.get("notice_date") or "")
        newer_than_report = latest_report_period is not None and f_notice > latest_report_period
        within_window = f_notice >= forecast_window_start
        if within_window or newer_than_report:
            forecast_assessed = True
            text = " ".join(
                str(part)
                for part in (
                    latest_forecast.get("forecast_type"),
                    latest_forecast.get("forecast_content"),
                )
                if part
            )
            loss_tokens = ("首亏", "续亏")
            decline_tokens = ("预减", "略减")
            positive_tokens = ("预增", "扭亏", "略增")
            detail = (
                f"{f_notice} 业绩预告：{latest_forecast.get('forecast_type') or '未知类型'}"
                + (
                    f"（{str(latest_forecast.get('forecast_content'))[:80]}）"
                    if latest_forecast.get("forecast_content")
                    else ""
                )
            )
            if any(token in text for token in loss_tokens):
                forecast_tone = "NEGATIVE_LOSS"
                red_flags.append(
                    _make_flag(
                        "NEGATIVE_EARNINGS_FORECAST",
                        "业绩预告首亏/续亏",
                        detail,
                        value=latest_forecast.get("forecast_type"),
                        severity="BLOCK",
                        pit_mode=forecast_pit_mode,
                    )
                )
            elif any(token in text for token in decline_tokens):
                forecast_tone = "NEGATIVE_DECLINE"
                warnings.append(
                    _make_flag(
                        "EARNINGS_FORECAST_DECLINE",
                        "业绩预告预减/略减",
                        detail,
                        value=latest_forecast.get("forecast_type"),
                        severity="WARN",
                        pit_mode=forecast_pit_mode,
                    )
                )
            elif any(token in text for token in positive_tokens):
                forecast_tone = "POSITIVE"
                positives.append(
                    _make_flag(
                        "POSITIVE_EARNINGS_FORECAST",
                        "业绩预告预增/扭亏/略增",
                        detail,
                        value=latest_forecast.get("forecast_type"),
                        severity="POSITIVE",
                        pit_mode=forecast_pit_mode,
                    )
                )
            else:
                forecast_tone = "NEUTRAL"
        else:
            pit_notes.append(
                f"业绩预告最新公告日 {f_notice} 超过 {V2_FORECAST_WINDOW_DAYS} 天且未晚于"
                "最近财报期，未作为当期风险。"
            )
    if _is_fetch_error(forecast_status):
        data_gaps.append(f"forecasts 抓取失败：{forecast_status}")
        forecast_event_status = "FETCH_ERROR"
    elif forecast_status in {"EMPTY", "OK"} and not forecast_rows:
        forecast_event_status = "EMPTY"
    elif forecast_assessed:
        forecast_event_status = "ASSESSED"
    elif forecast_kept:
        forecast_event_status = "STALE"
    else:
        forecast_event_status = "EMPTY"
    if forecast_stats["excluded_missing_notice_date"] > 0:
        pit_notes.append(
            f"业绩预告：{forecast_stats['excluded_missing_notice_date']} 条缺少公告日，"
            "按严格 PIT 剔除。"
        )
    if forecast_stats["excluded_same_day_or_future"] > 0:
        pit_notes.append(
            f"业绩预告：{forecast_stats['excluded_same_day_or_future']} 条公告日 >= as_of_date，"
            "按严格 PIT 排除。"
        )
    metrics["forecasts"] = {
        "event_status": forecast_event_status,
        "endpoint_status": forecast_status,
        "pit_mode": forecast_pit_mode,
        "window_days": V2_FORECAST_WINDOW_DAYS,
        "pit_stats": forecast_stats,
        "latest_notice_date": (
            latest_forecast.get("notice_date") if latest_forecast is not None else None
        ),
        "latest_report_date": (
            latest_forecast.get("report_date") if latest_forecast is not None else None
        ),
        "latest_forecast_type": (
            latest_forecast.get("forecast_type") if latest_forecast is not None else None
        ),
        "tone": forecast_tone,
        "latest_report_period": latest_report_period,
    }
    evidences.append(
        {
            "ref_id": "L5.supply.forecasts",
            "label": "业绩预告（严格公告日 PIT）",
            "value": {
                "event_status": forecast_event_status,
                "tone": forecast_tone,
                "latest_notice_date": metrics["forecasts"]["latest_notice_date"],
                "latest_forecast_type": metrics["forecasts"]["latest_forecast_type"],
            },
            "source": "eastmoney.f10 RPT_PUBLIC_OP_NEWPREDICT",
            "as_of": as_of,
            "note": f"pit_mode={forecast_pit_mode}",
        }
    )

    # ---- 3) restricted share unlocks (PIT_LIMITED_NO_ANNOUNCE_DATE) ----- #
    unlock_section, unlock_rows, unlock_status = _section(
        supply_events, "unlocks", "PIT_LIMITED_NO_ANNOUNCE_DATE"
    )
    unlock_pit_mode = str(unlock_section.get("pit_mode") or "PIT_LIMITED_NO_ANNOUNCE_DATE")
    unlock_observed_at = _norm_date(_first(unlock_section, "observed_at") or observed_at)
    unlock_events: list[dict[str, Any]] = []
    unlock_event_status: str
    if unlock_observed_at is None:
        unlock_event_status = "SKIPPED_NO_OBSERVED_AT"
        pit_notes.append("限售解禁：缺少 observed_at，无法校验无公告日 PIT 可得性，已跳过。")
    elif as_of_obj < date.fromisoformat(unlock_observed_at) - timedelta(
        days=V2_UNLOCK_PIT_TOLERANCE_DAYS
    ):
        unlock_event_status = "SKIPPED_HISTORICAL_PIT_NO_ANNOUNCE_DATE"
        pit_notes.append(
            f"限售解禁：SKIPPED_HISTORICAL_PIT_NO_ANNOUNCE_DATE（as_of_date={as_of} "
            f"明显早于 observed_at={unlock_observed_at}，无公告日数据在历史回测中不可得，"
            "已跳过且不伪造历史可得）。"
        )
    elif _is_fetch_error(unlock_status):
        unlock_event_status = "FETCH_ERROR"
        data_gaps.append(f"unlocks 抓取失败：{unlock_status}")
    else:
        horizon_end = (as_of_obj + timedelta(days=V2_UNLOCK_HORIZON_DAYS)).isoformat()
        near_term_end = (as_of_obj + timedelta(days=V2_UNLOCK_NEAR_TERM_DAYS)).isoformat()
        for row in unlock_rows:
            free_date = _norm_date(row.get("free_date"))
            if free_date is None or free_date < as_of or free_date > horizon_end:
                continue
            total_ratio = _to_float(row.get("total_shares_ratio"))
            free_ratio = _to_float(row.get("free_ratio"))
            large = (
                total_ratio is not None and total_ratio >= V2_UNLOCK_LARGE_TOTAL_SHARES_RATIO
            ) or (free_ratio is not None and free_ratio >= V2_UNLOCK_LARGE_FREE_RATIO)
            near_term = free_date <= near_term_end
            entry = {
                "free_date": free_date,
                "total_shares_ratio": total_ratio,
                "free_ratio": free_ratio,
                "lift_shares": _to_float(row.get("lift_shares")),
                "holder_name": row.get("holder_name"),
                "large": large,
                "near_term": near_term,
            }
            unlock_events.append(entry)
            total_text = total_ratio if total_ratio is not None else "未知"
            free_text = free_ratio if free_ratio is not None else "未知"
            detail = f"{free_date} 解禁，占总股本 {total_text}%，占流通股 {free_text}%"
            if near_term and large:
                red_flags.append(
                    _make_flag(
                        "LARGE_UNLOCK_NEAR_TERM",
                        "未来 30 日大额限售解禁",
                        detail,
                        value=entry,
                        severity="BLOCK",
                        pit_mode=unlock_pit_mode,
                    )
                )
            elif large:
                warnings.append(
                    _make_flag(
                        "LARGE_UNLOCK_WITHIN_90D",
                        "未来 90 日大额限售解禁",
                        detail,
                        value=entry,
                        severity="WARN",
                        pit_mode=unlock_pit_mode,
                    )
                )
            elif near_term:
                warnings.append(
                    _make_flag(
                        "UNLOCK_NEAR_TERM",
                        "未来 30 日限售解禁",
                        detail,
                        value=entry,
                        severity="WARN",
                        pit_mode=unlock_pit_mode,
                    )
                )
            else:
                warnings.append(
                    _make_flag(
                        "UNLOCK_WITHIN_90D",
                        "未来 90 日限售解禁",
                        detail,
                        value=entry,
                        severity="WARN",
                        pit_mode=unlock_pit_mode,
                    )
                )
        unlock_event_status = "HAS_EVENTS" if unlock_events else "EMPTY"
        if not unlock_events:
            pit_notes.append(
                "限售解禁：抓取成功但 [as_of_date, as_of_date+90d] 无解禁批次"
                "（EMPTY，非抓取失败）。"
            )
    if unlock_status == "EMPTY":
        pit_notes.append("限售解禁：接口返回合法空数据（code=9201 EMPTY）。")
    metrics["unlocks"] = {
        "event_status": unlock_event_status,
        "endpoint_status": unlock_status,
        "pit_mode": unlock_pit_mode,
        "observed_at": unlock_observed_at,
        "horizon_days": V2_UNLOCK_HORIZON_DAYS,
        "near_term_days": V2_UNLOCK_NEAR_TERM_DAYS,
        "large_thresholds": {
            "total_shares_ratio": V2_UNLOCK_LARGE_TOTAL_SHARES_RATIO,
            "free_ratio": V2_UNLOCK_LARGE_FREE_RATIO,
        },
        "upcoming": unlock_events,
    }
    evidences.append(
        {
            "ref_id": "L5.supply.unlocks",
            "label": "限售股解禁（无公告日 PIT 限制）",
            "value": {
                "event_status": unlock_event_status,
                "observed_at": unlock_observed_at,
                "upcoming": unlock_events[:10],
            },
            "source": "eastmoney.f10 RPT_LIFT_STAGE",
            "as_of": as_of,
            "note": f"pit_mode={unlock_pit_mode}",
        }
    )

    # ---- 4) share pledges (PIT_LIMITED_NO_ANNOUNCE_DATE) ---------------- #
    pledge_section, pledge_rows, pledge_status = _section(
        supply_events, "pledges", "PIT_LIMITED_NO_ANNOUNCE_DATE"
    )
    pledge_pit_mode = str(pledge_section.get("pit_mode") or "PIT_LIMITED_NO_ANNOUNCE_DATE")
    pledge_eligible: list[dict[str, Any]] = []
    for row in pledge_rows:
        trade_date = _norm_date(row.get("trade_date"))
        if trade_date is not None and trade_date <= as_of:
            row_copy = dict(row)
            row_copy["trade_date"] = trade_date
            pledge_eligible.append(row_copy)
    latest_pledge = (
        max(pledge_eligible, key=lambda row: str(row.get("trade_date") or ""))
        if pledge_eligible
        else None
    )
    pledge_ratio = (
        _to_float(latest_pledge.get("pledge_ratio")) if latest_pledge is not None else None
    )
    if _is_fetch_error(pledge_status):
        pledge_event_status = "FETCH_ERROR"
        data_gaps.append(f"pledges 抓取失败：{pledge_status}")
    elif pledge_status in {"EMPTY", "OK"} and not pledge_rows:
        pledge_event_status = "EMPTY"
    elif latest_pledge is None:
        pledge_event_status = "NO_RECORD_BEFORE_AS_OF"
    else:
        pledge_event_status = "ASSESSED"
    if (
        observed_at is not None
        and as_of_obj
        < date.fromisoformat(observed_at) - timedelta(days=V2_UNLOCK_PIT_TOLERANCE_DAYS)
        and latest_pledge is not None
    ):
        pit_notes.append(
            "股权质押：记录无公告日，历史日期仅按 TRADE_DATE <= as_of_date 截断，"
            "存在 PIT 局限（PIT_LIMITED_NO_ANNOUNCE_DATE）。"
        )
    if latest_pledge is not None and pledge_ratio is not None:
        detail = (
            f"{latest_pledge.get('trade_date')} 质押比例 {pledge_ratio:.2f}%"
            "（东财 RPT_CSDC_LIST 周频记录，无公告日）"
        )
        if pledge_ratio >= V2_PLEDGE_BLOCK_RATIO:
            red_flags.append(
                _make_flag(
                    "HIGH_PLEDGE_RATIO",
                    "股权质押比例过高",
                    detail,
                    value=pledge_ratio,
                    severity="BLOCK",
                    pit_mode=pledge_pit_mode,
                )
            )
        elif pledge_ratio >= V2_PLEDGE_WARN_RATIO:
            warnings.append(
                _make_flag(
                    "ELEVATED_PLEDGE_RATIO",
                    "股权质押比例偏高",
                    detail,
                    value=pledge_ratio,
                    severity="WARN",
                    pit_mode=pledge_pit_mode,
                )
            )
    elif latest_pledge is not None:
        pit_notes.append("股权质押：最新记录缺少 PLEDGE_RATIO，无法评估。")
    metrics["pledges"] = {
        "event_status": pledge_event_status,
        "endpoint_status": pledge_status,
        "pit_mode": pledge_pit_mode,
        "latest_trade_date": latest_pledge.get("trade_date") if latest_pledge is not None else None,
        "latest_pledge_ratio": pledge_ratio,
        "caliber": (
            "东财 RPT_CSDC_LIST 周频质押比例，原始字段 PLEDGE_RATIO，"
            "无公告日，口径 PIT_LIMITED_NO_ANNOUNCE_DATE"
        ),
        "block_threshold": V2_PLEDGE_BLOCK_RATIO,
        "warn_threshold": V2_PLEDGE_WARN_RATIO,
    }
    evidences.append(
        {
            "ref_id": "L5.supply.pledges",
            "label": "股权质押（无公告日 PIT 限制）",
            "value": {
                "event_status": pledge_event_status,
                "latest_trade_date": metrics["pledges"]["latest_trade_date"],
                "latest_pledge_ratio": pledge_ratio,
            },
            "source": "eastmoney.f10 RPT_CSDC_LIST",
            "as_of": as_of,
            "note": f"pit_mode={pledge_pit_mode}; {metrics['pledges']['caliber']}",
        }
    )

    # ---- 5) goodwill risk ------------------------------------------------ #
    goodwill_assessed = False
    if goodwill_status == "NO_GOODWILL_OR_NOT_DISCLOSED":
        goodwill_risk_status = "NO_GOODWILL_OR_NOT_DISCLOSED"
        pit_notes.append("商誉：GOODWILL 缺失或未披露，按不补 0 原则不误报商誉风险。")
    elif goodwill_ratio is not None:
        goodwill_assessed = True
        if goodwill_ratio >= V2_GOODWILL_BLOCK_RATIO:
            goodwill_risk_status = "BLOCK"
            red_flags.append(
                _make_flag(
                    "HIGH_GOODWILL_RATIO",
                    "商誉/净资产过高",
                    f"商誉/净资产 = {goodwill_ratio:.2%} >= {V2_GOODWILL_BLOCK_RATIO:.0%}。",
                    value=round(goodwill_ratio, 6),
                    severity="BLOCK",
                )
            )
        elif goodwill_ratio >= V2_GOODWILL_WARN_RATIO:
            goodwill_risk_status = "WARN"
            warnings.append(
                _make_flag(
                    "ELEVATED_GOODWILL_RATIO",
                    "商誉/净资产偏高",
                    f"商誉/净资产 = {goodwill_ratio:.2%} >= {V2_GOODWILL_WARN_RATIO:.0%}。",
                    value=round(goodwill_ratio, 6),
                    severity="WARN",
                )
            )
        else:
            goodwill_risk_status = "PASS"
    else:
        goodwill_risk_status = goodwill_status or "UNKNOWN"
    metrics["goodwill"] = {
        "goodwill_to_equity_ratio": _round(goodwill_ratio, 6),
        "goodwill_status": goodwill_status,
        "risk_status": goodwill_risk_status,
        "block_threshold": V2_GOODWILL_BLOCK_RATIO,
        "warn_threshold": V2_GOODWILL_WARN_RATIO,
    }
    evidences.append(
        {
            "ref_id": "L5.supply.goodwill",
            "label": "商誉/净资产风险",
            "value": {
                "goodwill_to_equity_ratio": _round(goodwill_ratio, 6),
                "goodwill_status": goodwill_status,
                "risk_status": goodwill_risk_status,
            },
            "source": "eastmoney.f10 RPT_F10_FINANCE_GBALANCE/BBALANCE",
            "as_of": as_of,
            "note": "GOODWILL 缺失标 NO_GOODWILL_OR_NOT_DISCLOSED，绝不补 0",
        }
    )

    # ---- overall status -------------------------------------------------- #
    evaluated_any = (
        holder_event_status in {"EMPTY", "HAS_EVENTS"}
        or forecast_event_status in {"EMPTY", "ASSESSED", "STALE"}
        or unlock_event_status in {"EMPTY", "HAS_EVENTS"}
        or pledge_event_status in {"EMPTY", "ASSESSED", "NO_RECORD_BEFORE_AS_OF"}
        or goodwill_assessed
        or goodwill_status == "NO_GOODWILL_OR_NOT_DISCLOSED"
    )
    if red_flags:
        overall_status = "BLOCK"
    elif warnings:
        overall_status = "WARN"
    elif positives:
        overall_status = "PASS"
    elif evaluated_any:
        overall_status = "PASS"
    else:
        overall_status = "UNKNOWN"

    metrics["red_flag_count"] = len(red_flags)
    metrics["warning_count"] = len(warnings)
    metrics["positive_count"] = len(positives)
    metrics["data_gaps"] = data_gaps

    return {
        "status": overall_status,
        "as_of_date": as_of,
        "observed_at": observed_at,
        "red_flags": red_flags,
        "warnings": warnings,
        "positives": positives,
        "metrics": metrics,
        "pit_notes": pit_notes,
        "evidences": evidences,
        "data_gaps": data_gaps,
        "governance": {
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "param_status": V2_PARAM_STATUS,
        },
    }


__all__ = [
    "V2_PARAM_STATUS",
    "evaluate_expectation_v2_for_l4",
    "evaluate_ondemand_fundamentals",
    "evaluate_supply_risks",
]
