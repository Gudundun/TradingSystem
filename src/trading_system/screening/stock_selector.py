"""Deterministic stock quality & screening engine (Mainline M2).

Ported from IDEA-001 Milestone 2.5 for the TradingSystem mainline.  Pure
computation over a pre-fetched cache: no network, no database, no LLM, and no
hard-coded investment rules.  All thresholds come from the packaged
``configs/v1_stock_filter.json`` and remain ``V1_CANDIDATE_UNCALIBRATED``.

Reuses :mod:`trading_system.screening.financial_engine` for the
cumulative-to-single-quarter guard so the strict period/scope/restatement
semantics stay in one place.

Honesty contract:
  * ``status=PROPOSED``, ``authority=False``, ``investment_value=UNKNOWN``
  * bank metrics (debt ratio, gross margin, cash/EPS) are ``BANK_EXEMPT``
  * proxy stocks without fetched financials are ``FUNDAMENTAL_PENDING``
  * missing values stay ``None``; they are never coerced to 0
"""

from __future__ import annotations

import html
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

from trading_system.screening import financial_engine as eng

CONFIG_SCHEMA = "idea001.stock-filter-config@0.1"
REPORT_SCHEMA = "idea001.stock-selector@0.1"

BANK_EXEMPT = "BANK_EXEMPT"
FUNDAMENTAL_PENDING = "FUNDAMENTAL_PENDING"

CANDIDATE_PASS = "CANDIDATE_PASS"
WATCH_NEEDS_CHECK = "WATCH_NEEDS_CHECK"
RISK_FLAG = "RISK_FLAG"

_QUARTER_BY_MONTH = {3: "Q1", 6: "Q2", 9: "Q3", 12: "Q4"}

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_STOCK_FILTER_CONFIG_PATH = _CONFIG_DIR / "v1_stock_filter.json"
DEFAULT_STANDARD_ACCOUNTS_PATH = _CONFIG_DIR / "standard_accounts.yaml"


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FilterConfig:
    raw: dict[str, Any]

    @property
    def cutoff(self) -> str:
        return str(cast(dict[str, Any], self.raw["cutoff_policy"])["cutoff"])

    @property
    def quality(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.raw["quality_thresholds"])

    @property
    def risk(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.raw["risk_thresholds"])

    @property
    def price(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.raw["price_volume_thresholds"])

    @property
    def bank_industries(self) -> set[str]:
        return {str(item) for item in cast(list[Any], self.raw["bank_exempt_industries"])}

    @property
    def pilot_stocks(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.raw["pilot_stocks"])


def load_config(path: Path | str) -> FilterConfig:
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("Config must be a JSON object")
    data = cast(dict[str, Any], loaded)
    if data.get("schema") != CONFIG_SCHEMA:
        raise ValueError(f"Unexpected config schema: {data.get('schema')}")
    for key in (
        "cutoff_policy",
        "quality_thresholds",
        "risk_thresholds",
        "price_volume_thresholds",
        "bank_exempt_industries",
        "pilot_stocks",
    ):
        if key not in data:
            raise ValueError(f"Config missing required section: {key}")
    if data.get("calibration_status") != "V1_CANDIDATE_UNCALIBRATED":
        raise ValueError("Config must declare V1_CANDIDATE_UNCALIBRATED")
    if data.get("authority") is not False:
        raise ValueError("Config must declare authority=false")
    return FilterConfig(raw=data)


def load_stock_filter_config(path: Path | str | None = None) -> FilterConfig:
    """Load the packaged V1 stock-filter config by default."""
    target = Path(path) if path is not None else DEFAULT_STOCK_FILTER_CONFIG_PATH
    return load_config(target)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _d(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation, ValueError:
        return None
    return number if number.is_finite() else None


def report_date_to_period(report_date: str) -> str:
    year, month, _day = report_date.split("-")
    quarter = _QUARTER_BY_MONTH.get(int(month))
    if quarter is None:
        raise ValueError(f"Unsupported report month: {report_date}")
    return f"{year}{quarter}"


def prior_year_period(period: str) -> str:
    year = int(period[:4])
    return f"{year - 1}{period[4:]}"


def _date_le(left: str, right: str) -> bool:
    return date.fromisoformat(left) <= date.fromisoformat(right)


# --------------------------------------------------------------------------- #
# PIT filter
# --------------------------------------------------------------------------- #
def pit_filter(periods: Sequence[Mapping[str, Any]], cutoff: str) -> list[dict[str, Any]]:
    """Keep only rows whose ``NOTICE_DATE`` is provably known at ``cutoff``.

    ``NOTICE_DATE`` has DATE precision only.  A row dated exactly on the cutoff
    day is excluded because the announcement could have arrived after the
    research moment; this is the conservative rule declared in the config.
    """
    kept: list[dict[str, Any]] = []
    for period in periods:
        notice = str(period.get("notice_date") or "")
        if not notice:
            continue
        if _date_le(notice, cutoff) and notice != cutoff:
            kept.append(dict(period))
    kept.sort(key=lambda item: str(item["report_date"]))
    return kept


# --------------------------------------------------------------------------- #
# Cumulative-to-single-quarter (delegates to financial_engine guards)
# --------------------------------------------------------------------------- #
def _cumulative_value(
    period_row: Mapping[str, Any],
    field: str,
    *,
    restatement: str,
) -> eng.NormalizedValue | None:
    value = _d(period_row.get(field))
    if value is None:
        return None
    period = report_date_to_period(str(period_row["report_date"]))
    return eng.NormalizedValue(
        field_id=field,
        raw_text=str(period_row.get(field)),
        value=value,
        dimension="MONEY",
        currency="CNY",
        unit="元",
        scale=Decimal(1),
        period=period,
        scope="CONSOLIDATED",
        restatement_version=restatement,
        disclosed_at=str(period_row.get("notice_date") or ""),
        page=None,
        locator=f"EM_F10:{period_row['report_date']}",
        status=eng.COMPUTED,
        reasons=(),
        rounding_increment=None,
        unit_verified=True,
    )


def single_quarter(
    periods: Sequence[Mapping[str, Any]],
    field: str,
    *,
    restatement: str = "v1",
) -> dict[str, Any]:
    """Return the latest single-quarter value plus a per-period map.

    Only consecutive periods inside one fiscal year are allowed.  Any gap makes
    the affected quarter ``QUARTERS_NOT_CONSECUTIVE`` rather than guessing.
    """
    rows = {report_date_to_period(str(row["report_date"])): row for row in periods}
    out: dict[str, Any] = {}
    for period in sorted(rows):
        row = rows[period]
        if period.endswith("Q1"):
            current = _cumulative_value(row, field, restatement=restatement)
            if current is None:
                out[period] = {
                    "status": eng.MISSING,
                    "value": None,
                    "reasons": ["FIELD_MISSING"],
                }
            else:
                out[period] = {
                    "status": eng.COMPUTED,
                    "value": str(current.value),
                    "flags": ["Q1_SINGLE_EQUALS_CUMULATIVE"],
                }
            continue
        prior_period = period[:4] + f"Q{int(period[-1]) - 1}"
        current_row = rows.get(period)
        prior_row = rows.get(prior_period)
        if current_row is None or prior_row is None:
            out[period] = {
                "status": eng.UNSUPPORTED,
                "value": None,
                "reasons": ["QUARTERS_NOT_CONSECUTIVE"],
            }
            continue
        current = _cumulative_value(current_row, field, restatement=restatement)
        prior = _cumulative_value(prior_row, field, restatement=restatement)
        if current is None or prior is None:
            out[period] = {
                "status": eng.MISSING,
                "value": None,
                "reasons": ["FIELD_MISSING"],
            }
            continue
        result = eng.cumulative_to_single_quarter(current, prior)
        out[period] = {
            "status": result.status,
            "value": None if result.value is None else str(result.value),
            "reasons": list(result.reasons),
            "flags": list(result.flags),
        }
    return {"by_period": out}


def single_quarter_yoy(
    periods: Sequence[Mapping[str, Any]],
    field: str,
    period: str,
) -> dict[str, Any]:
    """YoY of the single quarter at ``period`` against the same quarter last year."""
    sq = cast(
        dict[str, dict[str, Any]],
        single_quarter(periods, field)["by_period"],
    )
    current = sq.get(period)
    prior = sq.get(prior_year_period(period))
    if current is None or prior is None:
        return {"status": "MISSING", "value": None, "reasons": ["SINGLE_QUARTER_MISSING"]}
    if current.get("value") is None or prior.get("value") is None:
        return {
            "status": "UNSUPPORTED",
            "value": None,
            "reasons": ["SINGLE_QUARTER_NOT_COMPUTED"],
        }
    current_value = Decimal(str(current["value"]))
    prior_value = Decimal(str(prior["value"]))
    if prior_value == 0:
        return {"status": eng.UNDEFINED, "value": None, "reasons": ["ZERO_BASE"]}
    value = (current_value - prior_value) / abs(prior_value)
    flags = ["NEGATIVE_BASE"] if prior_value < 0 else []
    return {"status": "COMPUTED", "value": str(value), "flags": flags}


# --------------------------------------------------------------------------- #
# Price / volume
# --------------------------------------------------------------------------- #
def _closes(price: Mapping[str, Any]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    days = cast(Mapping[str, Any], price.get("days") or {})
    for day, row in days.items():
        if not isinstance(row, Mapping):
            continue
        value = _d(row.get("close"))
        if value is not None and value > 0:
            out[str(day)] = value
    return out


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / Decimal(len(values))


def price_metrics(
    price: Mapping[str, Any],
    benchmark: Mapping[str, Any] | None,
    *,
    windows: Sequence[int] = (20, 60),
) -> dict[str, Any]:
    """HFQ close position: MA, RS vs benchmark, and 60-day drawdown.

    Returns ``MISSING`` for any window that does not have enough observations;
    it never fills a short window with a partial average.
    """
    closes = _closes(price)
    dates = sorted(closes)
    if not dates:
        return {
            "status": "MISSING",
            "reasons": ["NO_PRICE_DATA"],
            "as_of": None,
            "close": None,
            "series_rows": 0,
            "ma": {
                f"ma{window}": {"status": "MISSING", "reason": "NO_PRICE_DATA"}
                for window in windows
            },
            "rs": {
                f"rs{window}": {"status": "MISSING", "reason": "NO_PRICE_DATA"}
                for window in windows
            },
            "drawdown_60d": None,
            "drawdown_status": "NO_PRICE_DATA",
            "above_ma20": None,
            "amount_status": price.get("amount_status", "UNKNOWN"),
            "gap_scan": price.get("gap_scan"),
        }
    latest_date = dates[-1]
    latest_close = closes[latest_date]
    result: dict[str, Any] = {
        "as_of": latest_date,
        "close": str(latest_close),
        "series_rows": len(dates),
        "ma": {},
        "rs": {},
        "drawdown_60d": None,
        "status": "COMPUTED",
        "amount_status": price.get("amount_status", "UNKNOWN"),
        "gap_scan": price.get("gap_scan"),
    }

    for window in windows:
        if len(dates) < window:
            result["ma"][f"ma{window}"] = {"status": "MISSING", "reason": "INSUFFICIENT_HISTORY"}
        else:
            values = [closes[d] for d in dates[-window:]]
            result["ma"][f"ma{window}"] = {"status": "COMPUTED", "value": str(_mean(values))}

    bench_closes = _closes(benchmark) if benchmark else {}
    for window in windows:
        if len(dates) < window + 1:
            result["rs"][f"rs{window}"] = {"status": "MISSING", "reason": "INSUFFICIENT_HISTORY"}
            continue
        start_date = dates[-(window + 1)]
        stock_ret = latest_close / closes[start_date] - 1
        if not bench_closes:
            result["rs"][f"rs{window}"] = {"status": "MISSING", "reason": "BENCHMARK_MISSING"}
            continue
        if latest_date not in bench_closes or start_date not in bench_closes:
            result["rs"][f"rs{window}"] = {"status": "MISSING", "reason": "BENCHMARK_DATE_GAP"}
            continue
        bench_ret = bench_closes[latest_date] / bench_closes[start_date] - 1
        if bench_ret <= -1:
            result["rs"][f"rs{window}"] = {"status": eng.UNDEFINED, "reason": "ZERO_BASE"}
            continue
        result["rs"][f"rs{window}"] = {
            "status": "COMPUTED",
            "value": str((1 + stock_ret) / (1 + bench_ret) - 1),
        }

    if len(dates) >= 60:
        window_values = [closes[d] for d in dates[-60:]]
        peak = max(window_values)
        result["drawdown_60d"] = str(latest_close / peak - 1)
    else:
        result["drawdown_60d"] = None
        result["drawdown_status"] = "MISSING_INSUFFICIENT_HISTORY"

    result["above_ma20"] = _above(result["ma"].get("ma20"), latest_close)
    return result


def _above(ma_entry: Mapping[str, Any] | None, close: Decimal) -> bool | None:
    if not ma_entry or ma_entry.get("status") != "COMPUTED":
        return None
    return close > Decimal(str(ma_entry["value"]))


# --------------------------------------------------------------------------- #
# Quote parsing and HFQ integrity checks
# --------------------------------------------------------------------------- #
QT_INDEX: dict[str, int] = {
    "name": 1,
    "code": 2,
    "price": 3,
    "prev_close": 4,
    "open": 5,
    "change_pct": 32,
    "high": 33,
    "low": 34,
    "turnover_pct": 38,
    "pe_ttm": 39,
    "float_market_cap_yi": 44,
    "total_market_cap_yi": 45,
    "pb": 46,
}
BYD_SHARES_OUTSTANDING = Decimal("9117197565")


def _qt_field(qt: list[Any] | None, key: str) -> Any:
    if not isinstance(qt, list):
        return None
    index = QT_INDEX[key]
    return qt[index] if index < len(qt) else None


def parse_qt(qt: list[Any] | None, *, code: str) -> dict[str, Any]:
    """Parse the Tencent quote array into named fields.

    The index mapping is a candidate inferred from the public array layout; it
    is accepted only after an internal-consistency check (positive price, float
    cap <= total cap).  Nothing is filled in when a slot is empty.
    """
    if not isinstance(qt, list) or len(qt) <= max(QT_INDEX.values()):
        return {"status": "UNAVAILABLE", "reason": "QT_ARRAY_MISSING_OR_SHORT"}
    price = _d(_qt_field(qt, "price"))
    float_cap = _d(_qt_field(qt, "float_market_cap_yi"))
    total_cap = _d(_qt_field(qt, "total_market_cap_yi"))
    pb = _d(_qt_field(qt, "pb"))
    pe = _d(_qt_field(qt, "pe_ttm"))
    problems: list[str] = []
    if price is None or price <= 0:
        problems.append("PRICE_INVALID")
    if float_cap is not None and total_cap is not None and float_cap > total_cap:
        problems.append("FLOAT_CAP_EXCEEDS_TOTAL_CAP")
    if problems:
        return {"status": "MAPPING_REJECTED", "reasons": problems}
    assert price is not None
    parsed: dict[str, Any] = {
        "status": "PARSED",
        "mapping_version": "TENCENT_QT_CANDIDATE_INDEX_V1",
        "name": _qt_field(qt, "name"),
        "code": _qt_field(qt, "code") or code,
        "price": str(price),
        "prev_close": _d(_qt_field(qt, "prev_close")),
        "open": _d(_qt_field(qt, "open")),
        "change_pct": _d(_qt_field(qt, "change_pct")),
        "high": _d(_qt_field(qt, "high")),
        "low": _d(_qt_field(qt, "low")),
        "turnover_pct": _d(_qt_field(qt, "turnover_pct")),
        "pe_ttm": pe,
        "pb": pb,
        "float_market_cap_yi": float_cap,
        "total_market_cap_yi": total_cap,
        "price_basis": "UNADJUSTED_QUOTE",
        "note": "qt 现价为未复权快照；与 HFQ 历史序列不可直接比较。",
    }
    for key in ("prev_close", "open", "change_pct", "high", "low", "turnover_pct"):
        if isinstance(parsed[key], Decimal):
            parsed[key] = str(parsed[key])
    return parsed


def scan_hfq_gaps(series: Mapping[str, Any], threshold: float = -0.22) -> dict[str, Any]:
    """Flag adjacent-day HFQ drops below the split/transfer guard threshold."""
    days = cast(Mapping[str, Any], series["days"])
    keys = sorted(str(key) for key in days)
    suspects: list[dict[str, Any]] = []
    for index in range(1, len(keys)):
        previous_row = days[keys[index - 1]]
        current_row = days[keys[index]]
        if not isinstance(previous_row, Mapping) or not isinstance(current_row, Mapping):
            continue
        previous = previous_row.get("close")
        current = current_row.get("close")
        try:
            previous_value = Decimal(str(previous))
            current_value = Decimal(str(current))
        except Exception:
            continue
        if previous_value <= 0:
            continue
        change = float(current_value / previous_value - 1)
        if change < threshold:
            suspects.append({"date": keys[index], "change": round(change, 6)})
    return {
        "threshold": threshold,
        "gap_count": len(suspects),
        "gaps": suspects[:20],
        "status": "PASSED" if not suspects else "PRICE_SERIES_SUSPECT",
    }


BYD_PDF_ASSERTIONS: list[tuple[str, str, str]] = [
    ("2026-09-30", "TOTALOPERATEREVE", "566303672000.00"),
    ("2026-09-30", "PARENTNETPROFIT", "22344978000.00"),
    ("2026-09-30", "EPSJB", "2.45"),
    ("2026-03-31", "TOTALOPERATEREVE", "150225314000.00"),
    ("2026-03-31", "PARENTNETPROFIT", "4084551000.00"),
    ("2026-03-31", "EPSJB", "0.4480"),
]

_BYD_FIELD_MAP = {
    "TOTALOPERATEREVE": "revenue",
    "PARENTNETPROFIT": "net_profit_parent",
    "EPSJB": "eps_basic",
}


def assert_byd_pdf_parity(f10: Mapping[str, Any]) -> dict[str, Any]:
    """Verify BYD official-PDF figures against Eastmoney F10 with zero residual."""
    periods = f10.get("periods")
    if not isinstance(periods, list):
        raise AssertionError("BYD F10 periods missing")
    by_date: dict[str, Mapping[str, Any]] = {}
    for period in periods:
        if isinstance(period, Mapping):
            by_date[str(period.get("report_date") or "")] = period
    checks: list[dict[str, Any]] = []
    for report_date, field, pdf_value in BYD_PDF_ASSERTIONS:
        period = by_date.get(report_date)
        if period is None:
            raise AssertionError(f"BYD F10 missing report_date {report_date}")
        actual = period.get(_BYD_FIELD_MAP[field])
        if actual is None:
            raise AssertionError(f"BYD F10 {report_date} {field} is null")
        residual = Decimal(str(actual)) - Decimal(pdf_value)
        if residual != 0:
            raise AssertionError(
                f"BYD F10 vs PDF mismatch {report_date} {field}: {actual} vs {pdf_value}"
            )
        checks.append(
            {
                "report_date": report_date,
                "field": field,
                "pdf_value": pdf_value,
                "em_value": str(actual),
                "residual": str(residual),
            }
        )
    return {"status": "PASSED", "checks": checks}


# --------------------------------------------------------------------------- #
# Health card
# --------------------------------------------------------------------------- #
def _is_bank(industry: str, config: FilterConfig) -> bool:
    return industry in config.bank_industries


def build_health_card(
    stock: Mapping[str, Any],
    config: FilterConfig,
    *,
    benchmark_price: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """One stock's fundamental + price health card, fully deterministic."""
    code = str(stock["code"])
    industry = str(stock.get("industry", ""))
    bank = _is_bank(industry, config)
    f10 = cast(Mapping[str, Any], stock.get("f10") or {})
    periods_all = cast(Sequence[Mapping[str, Any]], f10.get("periods") or [])
    periods = pit_filter(periods_all, config.cutoff)
    excluded = [
        {
            "report_date": p["report_date"],
            "notice_date": p.get("notice_date"),
            "reason": "PIT_AFTER_CUTOFF_OR_SAME_DAY",
        }
        for p in periods_all
        if p not in periods
    ]

    card: dict[str, Any] = {
        "code": code,
        "name": stock.get("name"),
        "industry": industry,
        "evidence_level": stock.get("evidence_level", FUNDAMENTAL_PENDING),
        "bank_exempt": bank,
        "status": WATCH_NEEDS_CHECK,
        "status_reasons": [],
        "flags": [],
        "pit": {
            "cutoff": config.cutoff,
            "available_periods": [p["report_date"] for p in periods],
            "excluded_periods": excluded,
            "latest_report_date": periods[-1]["report_date"] if periods else None,
            "latest_notice_date": periods[-1]["notice_date"] if periods else None,
        },
        "metrics": {},
        "checks": [],
        "evidence_refs": [],
    }

    if not periods:
        card["status"] = FUNDAMENTAL_PENDING
        card["status_reasons"].append("NO_PIT_AVAILABLE_FINANCIAL_PERIOD")
        card["price"] = price_metrics(
            cast(Mapping[str, Any], stock.get("price") or {}),
            benchmark_price,
            windows=tuple(config.price["ma_windows"]),
        )
        return card

    latest = periods[-1]
    latest_period = report_date_to_period(str(latest["report_date"]))

    # --- growth ----------------------------------------------------------- #
    revenue_yoy = _d(latest.get("revenue_yoy"))
    profit_yoy = _d(latest.get("net_profit_adjusted_yoy"))
    card["metrics"]["revenue_yoy"] = None if revenue_yoy is None else str(revenue_yoy / 100)
    card["metrics"]["net_profit_adjusted_yoy"] = (
        None if profit_yoy is None else str(profit_yoy / 100)
    )
    card["metrics"]["revenue_yoy_source"] = "EM_F10_CUMULATIVE_YOY"
    card["metrics"]["net_profit_adjusted_yoy_source"] = "EM_F10_CUMULATIVE_YOY"

    sq_revenue = single_quarter_yoy(periods, "revenue", latest_period)
    sq_profit = single_quarter_yoy(periods, "net_profit_adjusted", latest_period)
    card["metrics"]["single_quarter_revenue_yoy"] = sq_revenue
    card["metrics"]["single_quarter_profit_yoy"] = sq_profit

    # Previous quarter within the same year, for acceleration.
    if latest_period.endswith("Q1"):
        prev_period = None
    else:
        prev_period = latest_period[:4] + f"Q{int(latest_period[-1]) - 1}"
    acceleration = None
    if prev_period:
        prev_revenue = single_quarter_yoy(periods, "revenue", prev_period)
        prev_profit = single_quarter_yoy(periods, "net_profit_adjusted", prev_period)
        acceleration = {
            "previous_quarter": prev_period,
            "revenue_yoy": prev_revenue,
            "profit_yoy": prev_profit,
            "revenue_acceleration": _delta(sq_revenue, prev_revenue),
            "profit_acceleration": _delta(sq_profit, prev_profit),
        }
    card["metrics"]["single_quarter_acceleration"] = acceleration

    # --- profitability & leverage ---------------------------------------- #
    eps = _d(latest.get("eps_basic"))
    cash_per_share = _d(latest.get("cash_per_share"))
    roe = _d(latest.get("roe_weighted"))
    gross_margin = _d(latest.get("gross_margin"))
    debt_ratio = _d(latest.get("debt_ratio"))

    card["metrics"]["roe_weighted_pct"] = None if roe is None else str(roe)
    card["metrics"]["gross_margin_pct"] = None if gross_margin is None else str(gross_margin)
    card["metrics"]["debt_ratio_pct"] = None if debt_ratio is None else str(debt_ratio)

    if bank:
        card["metrics"]["earnings_cash_quality"] = {"status": BANK_EXEMPT, "value": None}
        card["metrics"]["gross_margin_pct"] = {"status": BANK_EXEMPT, "value": None}
        card["metrics"]["debt_ratio_pct"] = {"status": BANK_EXEMPT, "value": None}
    else:
        if eps is not None and eps != 0 and cash_per_share is not None:
            card["metrics"]["earnings_cash_quality"] = {
                "status": "COMPUTED",
                "value": str(cash_per_share / eps),
                "formula": "MGJYXJJE / EPSJB",
            }
        else:
            card["metrics"]["earnings_cash_quality"] = {
                "status": eng.MISSING,
                "value": None,
                "reason": "EPS_ZERO_OR_MISSING",
            }

    # --- price ------------------------------------------------------------ #
    price = price_metrics(
        cast(Mapping[str, Any], stock.get("price") or {}),
        benchmark_price,
        windows=tuple(config.price["ma_windows"]),
    )
    card["price"] = price
    quote = cast(Mapping[str, Any], stock.get("price") or {}).get("qt_parsed")
    card["quote"] = quote if isinstance(quote, dict) else {"status": "UNAVAILABLE"}

    # --- checks ----------------------------------------------------------- #
    checks: list[dict[str, Any]] = []

    def add(metric: str, ok: bool | None, value: Any, rule: str) -> None:
        checks.append({"metric": metric, "passed": ok, "value": value, "rule": rule})

    q = config.quality
    r = config.risk
    p = config.price

    add(
        "revenue_yoy",
        None if revenue_yoy is None else revenue_yoy / 100 >= Decimal(str(q["revenue_yoy_min"])),
        card["metrics"]["revenue_yoy"],
        f">= {q['revenue_yoy_min']}",
    )
    add(
        "net_profit_adjusted_yoy",
        None
        if profit_yoy is None
        else profit_yoy / 100 >= Decimal(str(q["adjusted_net_profit_yoy_min"])),
        card["metrics"]["net_profit_adjusted_yoy"],
        f">= {q['adjusted_net_profit_yoy_min']}",
    )

    accel = acceleration or {}
    rev_acc = _dec(accel.get("revenue_acceleration"))
    profit_acc = _dec(accel.get("profit_acceleration"))
    add(
        "single_quarter_revenue_acceleration",
        None
        if rev_acc is None
        else rev_acc >= Decimal(str(q["single_quarter_revenue_yoy_acceleration_min"])),
        None if rev_acc is None else str(rev_acc),
        f">= {q['single_quarter_revenue_yoy_acceleration_min']}",
    )
    add(
        "single_quarter_profit_acceleration",
        None
        if profit_acc is None
        else profit_acc >= Decimal(str(q["single_quarter_profit_yoy_acceleration_min"])),
        None if profit_acc is None else str(profit_acc),
        f">= {q['single_quarter_profit_yoy_acceleration_min']}",
    )

    ecq = card["metrics"]["earnings_cash_quality"]
    if ecq.get("status") == BANK_EXEMPT:
        checks.append(
            {
                "metric": "earnings_cash_quality",
                "passed": None,
                "value": BANK_EXEMPT,
                "rule": "BANK_EXEMPT",
            }
        )
    else:
        ecq_value = _d(ecq.get("value"))
        add(
            "earnings_cash_quality",
            None
            if ecq_value is None
            else ecq_value >= Decimal(str(q["earnings_cash_quality_min"])),
            ecq.get("value"),
            f">= {q['earnings_cash_quality_min']}",
        )

    if bank:
        for metric in ("gross_margin", "debt_ratio"):
            checks.append(
                {
                    "metric": metric,
                    "passed": None,
                    "value": BANK_EXEMPT,
                    "rule": "BANK_EXEMPT",
                }
            )
    else:
        add(
            "gross_margin",
            None
            if gross_margin is None
            else gross_margin / 100 >= Decimal(str(q["gross_margin_min"])),
            card["metrics"]["gross_margin_pct"],
            f">= {q['gross_margin_min']}",
        )
        add(
            "debt_ratio",
            None if debt_ratio is None else debt_ratio / 100 <= Decimal(str(q["debt_ratio_max"])),
            card["metrics"]["debt_ratio_pct"],
            f"<= {q['debt_ratio_max']}",
        )

    add(
        "roe",
        None if roe is None else roe / 100 >= Decimal(str(q["roe_min"])),
        card["metrics"]["roe_weighted_pct"],
        f">= {q['roe_min']}",
    )

    rs20 = _metric_value(price["rs"].get("rs20"))
    rs60 = _metric_value(price["rs"].get("rs60"))
    add(
        "rs20",
        None if rs20 is None else rs20 >= Decimal(str(p["rs20_min"])),
        None if rs20 is None else str(rs20),
        f">= {p['rs20_min']}",
    )
    add(
        "rs60",
        None if rs60 is None else rs60 >= Decimal(str(p["rs60_min"])),
        None if rs60 is None else str(rs60),
        f">= {p['rs60_min']}",
    )
    add(
        "close_above_ma20",
        price.get("above_ma20"),
        str(price.get("close")),
        "required" if p["close_above_ma20_required"] else "optional",
    )

    drawdown = _d(price.get("drawdown_60d"))
    add(
        "pullback_60d",
        None if drawdown is None else drawdown >= Decimal(str(p["pullback_60d_max_drawdown_warn"])),
        price.get("drawdown_60d"),
        f">= {p['pullback_60d_max_drawdown_warn']}",
    )

    # --- red flags -------------------------------------------------------- #
    if not bank:
        if debt_ratio is not None and debt_ratio / 100 > Decimal(
            str(r["debt_ratio_risk_flag_above"])
        ):
            card["flags"].append({"code": "DEBT_RATIO_HIGH", "value": str(debt_ratio / 100)})
        if ecq.get("status") != BANK_EXEMPT:
            ecq_value = _d(ecq.get("value"))
            if ecq_value is not None and ecq_value < Decimal(
                str(r["earnings_cash_quality_risk_flag_below"])
            ):
                card["flags"].append({"code": "LOW_CASH_CONVERSION", "value": str(ecq_value)})
        if gross_margin is not None and gross_margin / 100 < Decimal(
            str(r["gross_margin_risk_flag_below"])
        ):
            card["flags"].append(
                {"code": "NEGATIVE_GROSS_MARGIN", "value": str(gross_margin / 100)}
            )
    if revenue_yoy is not None and revenue_yoy / 100 < Decimal(
        str(r["revenue_yoy_risk_flag_below"])
    ):
        card["flags"].append({"code": "REVENUE_COLLAPSE", "value": str(revenue_yoy / 100)})
    if profit_yoy is not None and profit_yoy / 100 < Decimal(
        str(r["adjusted_net_profit_yoy_risk_flag_below"])
    ):
        card["flags"].append({"code": "PROFIT_COLLAPSE", "value": str(profit_yoy / 100)})
    if drawdown is not None and drawdown < Decimal(str(r["pullback_risk_flag_below"])):
        card["flags"].append({"code": "DEEP_DRAWDOWN", "value": str(drawdown)})
    gap = cast(Mapping[str, Any], price.get("gap_scan") or {})
    if int(gap.get("gap_count", 0)) > 0:
        card["flags"].append({"code": "PRICE_SERIES_SUSPECT", "value": gap.get("gaps")})

    # --- status ----------------------------------------------------------- #
    card["checks"] = checks
    failed = [c for c in checks if c["passed"] is False]
    unknown = [c for c in checks if c["passed"] is None and c["value"] != BANK_EXEMPT]
    if card["flags"]:
        card["status"] = RISK_FLAG
        card["status_reasons"].append("RED_FLAG_TRIGGERED")
    elif failed or unknown:
        card["status"] = WATCH_NEEDS_CHECK
        if failed:
            card["status_reasons"].append("QUALITY_THRESHOLD_NOT_MET")
        if unknown:
            card["status_reasons"].append("KEY_METRIC_MISSING")
    else:
        card["status"] = CANDIDATE_PASS
        card["status_reasons"].append("ALL_CHECKS_PASSED")

    card["evidence_refs"] = [
        {
            "kind": "FINANCIAL_PERIOD",
            "source": f10.get("source"),
            "source_url": f10.get("source_url"),
            "report_date": latest["report_date"],
            "report_type": latest.get("report_type"),
            "disclosed_at": latest.get("notice_date"),
            "notice_precision": latest.get("notice_precision", "DATE"),
            "retrieved_at": f10.get("retrieved_at"),
            "evidence_level": stock.get("evidence_level"),
        },
        {
            "kind": "PRICE_SERIES",
            "source": cast(Mapping[str, Any], stock.get("price") or {}).get("source"),
            "as_of": price.get("as_of"),
            "retrieved_at": cast(Mapping[str, Any], stock.get("price") or {}).get("retrieved_at"),
            "evidence_level": "TENCENT_HFQ_PUBLIC_API",
        },
    ]
    if isinstance(quote, dict) and quote.get("status") == "PARSED":
        card["evidence_refs"].append(
            {
                "kind": "QUOTE_SNAPSHOT",
                "source": "TENCENT_QT_QUOTE",
                "as_of": cast(Mapping[str, Any], stock.get("price") or {}).get("retrieved_at"),
                "price_basis": quote.get("price_basis"),
                "evidence_level": "TENCENT_QT_PUBLIC_API",
            }
        )
    card["summary"] = _summary(card)
    return card


def _delta(current: Mapping[str, Any], prior: Mapping[str, Any]) -> str | None:
    left = _d(current.get("value"))
    right = _d(prior.get("value"))
    if left is None or right is None:
        return None
    return str(left - right)


def _dec(value: Any) -> Decimal | None:
    return _d(value)


def _metric_value(entry: Mapping[str, Any] | None) -> Decimal | None:
    if not entry or entry.get("status") != "COMPUTED":
        return None
    return _d(entry.get("value"))


def _summary(card: Mapping[str, Any]) -> str:
    metrics = cast(Mapping[str, Any], card["metrics"])
    bits = [f"最新期 {card['pit']['latest_report_date']}"]
    rev = metrics.get("revenue_yoy")
    profit = metrics.get("net_profit_adjusted_yoy")
    if rev:
        bits.append(f"营收同比 {Decimal(str(rev)) * 100:.2f}%")
    if profit:
        bits.append(f"扣非同比 {Decimal(str(profit)) * 100:.2f}%")
    if card.get("bank_exempt"):
        bits.append("银行口径豁免")
    return "；".join(bits)


# --------------------------------------------------------------------------- #
# Module-1 sector funnel
# --------------------------------------------------------------------------- #
def load_module1_inputs(
    *,
    sector_radar_path: Path | str,
    tencent_cache_path: Path | str,
) -> dict[str, Any]:
    radar = json.loads(Path(sector_radar_path).read_text(encoding="utf-8"))
    cache = json.loads(Path(tencent_cache_path).read_text(encoding="utf-8"))
    return {"radar": radar, "cache": cache}


def _sector_price_from_cache(cache: Mapping[str, Any], symbol: str) -> dict[str, Any] | None:
    symbols = cast(Mapping[str, Any], cache.get("symbols") or {})
    node = symbols.get(symbol)
    if not isinstance(node, Mapping):
        return None
    days = cast(Mapping[str, Any], node.get("days") or {})
    return {
        "days": {
            str(day): {
                "close": row.get("close"),
                "open": row.get("open"),
                "high": row.get("high"),
                "low": row.get("low"),
                "volume": row.get("volume"),
                "amount": None,
            }
            for day, row in days.items()
            if isinstance(row, Mapping)
        },
        "amount_status": "UNKNOWN_TENCENT_NO_AMOUNT",
        "source": "IDEA006_TENCENT_HFQ_CACHE",
        "retrieved_at": node.get("fetched_at"),
        "first": node.get("first"),
        "last": node.get("last"),
        "rows": node.get("rows"),
    }


def build_sector_funnel(
    module1: Mapping[str, Any],
    *,
    config: FilterConfig,
    health_cards: Mapping[str, Mapping[str, Any]],
    pilot_data: Mapping[str, Any],
) -> dict[str, Any]:
    """Unified candidate funnel: 4 pilot sectors x 8 proxies + the 5 pilots.

    Proxies that were not part of this pilot are marked ``FUNDAMENTAL_PENDING``
    with price metrics only.  No financial number is invented for them.
    """
    radar = cast(Mapping[str, Any], module1["radar"])
    cache = cast(Mapping[str, Any], module1["cache"])
    benchmark_price = _sector_price_from_cache(cache, "sh000300")

    sectors_out: list[dict[str, Any]] = []
    seen: set[str] = set()

    pilot_sectors = cast(Sequence[Mapping[str, Any]], radar.get("pilot_sectors", []))
    for sector in pilot_sectors:
        industry = str(sector["industry"])
        members = _sector_members(module1, industry)
        rows: list[dict[str, Any]] = []
        for member in members:
            code = str(member["code"])
            if code in seen:
                continue
            seen.add(code)
            card = health_cards.get(code)
            if card is not None:
                rows.append(
                    {
                        "code": code,
                        "name": member.get("name"),
                        "group": member.get("group"),
                        "fundamental_status": card["status"],
                        "is_pilot": True,
                        "financial_evidence": card["evidence_level"],
                        "revenue_yoy": card["metrics"].get("revenue_yoy"),
                        "net_profit_adjusted_yoy": card["metrics"].get("net_profit_adjusted_yoy"),
                        "price": _funnel_price(cast(Mapping[str, Any] | None, card.get("price"))),
                        "note": None,
                    }
                )
            else:
                symbol = str(member.get("symbol") or _symbol(code))
                price = _sector_price_from_cache(cache, symbol)
                metrics = (
                    price_metrics(
                        price or {},
                        benchmark_price,
                        windows=tuple(config.price["ma_windows"]),
                    )
                    if price
                    else None
                )
                rows.append(
                    {
                        "code": code,
                        "name": member.get("name"),
                        "group": member.get("group"),
                        "fundamental_status": FUNDAMENTAL_PENDING,
                        "is_pilot": False,
                        "financial_evidence": FUNDAMENTAL_PENDING,
                        "revenue_yoy": None,
                        "net_profit_adjusted_yoy": None,
                        "price": _funnel_price(metrics),
                        "note": "本轮未拉取财报；仅价格位置来自 IDEA-006 缓存，不伪造财务数。",
                    }
                )
        sectors_out.append(
            {
                "industry": industry,
                "theme": sector.get("theme"),
                "etf": sector.get("etf"),
                "etf_name": sector.get("etf_name"),
                "tdx_block": sector.get("tdx_block"),
                "sector_latest": cast(Mapping[str, Any], radar.get("latest_2026_12_14") or {}).get(
                    "date"
                ),
                "rows": rows,
                "counts": _count_statuses(rows),
            }
        )

    # Pilots not covered by any module-1 sector still appear in the funnel.
    extra: list[dict[str, Any]] = []
    for pilot in config.pilot_stocks:
        code = str(pilot["code"])
        if code in seen:
            continue
        seen.add(code)
        card = health_cards.get(code)
        extra.append(
            {
                "code": code,
                "name": pilot["name"],
                "group": None,
                "fundamental_status": card["status"] if card else FUNDAMENTAL_PENDING,
                "is_pilot": True,
                "financial_evidence": card["evidence_level"] if card else FUNDAMENTAL_PENDING,
                "revenue_yoy": card["metrics"].get("revenue_yoy") if card else None,
                "net_profit_adjusted_yoy": card["metrics"].get("net_profit_adjusted_yoy")
                if card
                else None,
                "price": _funnel_price(cast(Mapping[str, Any] | None, card.get("price")))
                if card
                else None,
                "note": "试点股不在模块 1 四个板块内，单列。",
            }
        )

    return {
        "sectors": sectors_out,
        "pilot_only": extra,
        "totals": {
            "sector_proxy_rows": sum(len(s["rows"]) for s in sectors_out),
            "pilot_rows": sum(1 for s in sectors_out for r in s["rows"] if r["is_pilot"])
            + len(extra),
            "unique_codes": len(seen),
            "fundamental_pending": sum(
                1
                for s in sectors_out
                for r in s["rows"]
                if r["fundamental_status"] == FUNDAMENTAL_PENDING
            )
            + sum(1 for r in extra if r["fundamental_status"] == FUNDAMENTAL_PENDING),
        },
    }


def _funnel_price(price: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not price:
        return None
    return {
        "as_of": price.get("as_of"),
        "close": price.get("close"),
        "ma20": (price.get("ma") or {}).get("ma20"),
        "ma60": (price.get("ma") or {}).get("ma60"),
        "rs20": (price.get("rs") or {}).get("rs20"),
        "rs60": (price.get("rs") or {}).get("rs60"),
        "drawdown_60d": price.get("drawdown_60d"),
        "above_ma20": price.get("above_ma20"),
        "gap_scan": price.get("gap_scan"),
    }


def _count_statuses(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        key = str(row["fundamental_status"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def _symbol(code: str) -> str:
    number, exchange = code.split(".")
    return ("sh" if exchange == "SH" else "sz") + number


def _sector_members(module1: Mapping[str, Any], industry: str) -> list[dict[str, Any]]:
    proxies = module1.get("proxies")
    if not isinstance(proxies, Mapping):
        return []
    sectors = cast(Sequence[Mapping[str, Any]], proxies.get("sectors", []))
    for sector in sectors:
        if sector.get("industry") != industry:
            continue
        members: list[dict[str, Any]] = []
        for group in ("front", "tail"):
            items = cast(Sequence[Mapping[str, Any]], sector.get(group, []))
            for item in items:
                members.append(
                    {
                        "code": item["code"],
                        "name": item.get("name"),
                        "group": group,
                        "symbol": _symbol(str(item["code"])),
                    }
                )
        return members
    return []


def _map_pilots_to_sectors(pilots: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for pilot in pilots:
        mapping.setdefault(str(pilot.get("industry", "")), []).append(str(pilot["code"]))
    return mapping


# --------------------------------------------------------------------------- #
# Top-level build
# --------------------------------------------------------------------------- #
def build_report(
    *,
    config: FilterConfig,
    pilot_data: Mapping[str, Any],
    module1: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    stocks = cast(Mapping[str, Any], pilot_data.get("stocks") or {})
    benchmark_stock = cast(Mapping[str, Any], stocks.get("000300.SH") or {})
    benchmark_price = cast(Mapping[str, Any] | None, benchmark_stock.get("price"))
    cards: dict[str, Any] = {}
    for code, stock in stocks.items():
        if code == "000300.SH":
            continue
        cards[str(code)] = build_health_card(
            cast(Mapping[str, Any], stock),
            config,
            benchmark_price=benchmark_price,
        )

    funnel = None
    if module1 is not None:
        module1_copy = dict(module1)
        proxies = module1_copy.get("proxies")
        if proxies is None:
            proxies_path = module1_copy.get("proxies_path")
            if proxies_path and Path(str(proxies_path)).is_file():
                module1_copy["proxies"] = json.loads(
                    Path(str(proxies_path)).read_text(encoding="utf-8")
                )
        funnel = build_sector_funnel(
            module1_copy,
            config=config,
            health_cards=cards,
            pilot_data=pilot_data,
        )

    byd_parity = pilot_data.get("byd_pdf_parity")
    return {
        "schema": REPORT_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "calibration_status": "V1_CANDIDATE_UNCALIBRATED",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "generated_at": pilot_data.get("generated_at"),
        "cutoff": config.cutoff,
        "config": {
            "version": config.raw.get("version"),
            "calibration_status": config.raw.get("calibration_status"),
            "path": "trading_system/screening/configs/v1_stock_filter.json",
        },
        "data_sources": pilot_data.get("sources"),
        "amount_policy": pilot_data.get("amount_policy"),
        "byd_pdf_parity": byd_parity,
        "health_cards": cards,
        "sector_funnel": funnel,
        "known_limits": [
            "所有阈值 V1_CANDIDATE_UNCALIBRATED，未做收益校准。",
            "仅 5 只试点股拉取财报；32 只代理股中的非试点股只有价格，标 FUNDAMENTAL_PENDING。",
            "东财 F10 为公开聚合数据，NOTICE_DATE 仅日期精度；同日按保守规则排除。",
            "腾讯 K 线不提供成交额，amount 一律 null。",
            "腾讯 qt 快照为未复权现价，与 HFQ 序列不可直接比较；"
            "qt 字段位映射为候选，已用比亚迪总股本交叉验证。",
            "2026-12-15 复核时腾讯 fqkline 接口返回 HTTP 501（WAF 拦截），"
            "缓存为 2026-12-15 09:23 成功拉取的完整 HFQ 序列；"
            "刷新失败已如实记录，未伪造新数据。",
            "比亚迪财报为 AI 初核草案，仍待人工终核。",
            "银行豁免只覆盖负债率/毛利率/现金含量，不等于银行风险已评估。",
        ],
    }


# --------------------------------------------------------------------------- #
# Offline HTML workbench (inline SVG + vanilla JS, no external assets)
# --------------------------------------------------------------------------- #
CSS = """
:root{--bg:#f6f7f9;--panel:#ffffff;--ink:#1c2430;--muted:#5d6b7a;--line:#e2e6eb;
--pass:#1a7f4b;--watch:#b26a00;--risk:#b3261e;--pending:#6b7280;--accent:#1f5fa8}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.55 "Segoe UI","Microsoft YaHei",system-ui,sans-serif}
header{background:var(--panel);border-bottom:1px solid var(--line);padding:20px 28px}
h1{margin:0 0 6px;font-size:20px}
h2{font-size:16px;margin:26px 0 10px}
h3{font-size:14px;margin:18px 0 8px}
.sub{color:var(--muted);font-size:12.5px}
main{padding:18px 28px 48px;max-width:1280px;margin:0 auto}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;
padding:16px 18px;margin-bottom:18px}
.badges{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.badge{font-size:12px;padding:3px 9px;border-radius:999px;border:1px solid var(--line);
background:#f0f3f6;color:var(--muted)}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(238px,1fr));gap:14px}
.card{border:1px solid var(--line);border-radius:10px;padding:14px;background:var(--panel)}
.card h3{margin:0 0 2px;font-size:15px}
.card .code{color:var(--muted);font-size:12px;font-family:Consolas,monospace}
.kv{display:flex;justify-content:space-between;gap:8px;padding:3px 0;font-size:13px;
border-bottom:1px dashed #eef1f4}
.kv:last-child{border-bottom:none}
.kv span:first-child{color:var(--muted)}
.tag{font-size:11.5px;padding:2px 8px;border-radius:999px;font-weight:600}
.tag.PASS{background:#e7f5ec;color:var(--pass)}
.tag.WATCH{background:#fdf1df;color:var(--watch)}
.tag.RISK{background:#fbe9e7;color:var(--risk)}
.tag.PENDING{background:#eef0f3;color:var(--pending)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 9px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;background:#fafbfc;position:sticky;top:0}
tr.pilot td{background:#f4f8fd}
td.mono,.mono{font-family:Consolas,monospace;font-size:12.5px}
.scroll{max-height:520px;overflow:auto;border:1px solid var(--line);border-radius:8px}
details summary{cursor:pointer;color:var(--accent);font-size:13px}
footer{color:var(--muted);font-size:12px;padding:0 28px 28px;max-width:1280px;margin:0 auto}
"""

JS = """
document.querySelectorAll('[data-filter]').forEach(function(btn){
  btn.addEventListener('click',function(){
    var want=btn.getAttribute('data-filter');
    document.querySelectorAll('[data-sector]').forEach(function(row){
      var status=row.getAttribute('data-status');
      row.style.display=(want==='ALL'||status===want)?'':'none';
    });
    document.querySelectorAll('[data-filter]').forEach(function(b){b.classList.remove('on')});
    btn.classList.add('on');
  });
});
"""


def _pct(value: Any, digits: int = 2) -> str:
    """Format a fraction (0.1234) as a percentage."""
    if value is None:
        return "—"
    try:
        return f"{Decimal(str(value)) * 100:.{digits}f}%"
    except Exception:
        return "—"


def _pct_point(value: Any, digits: int = 2) -> str:
    """Format a value that is already expressed in percent (e.g. 18.52)."""
    if value is None or isinstance(value, dict):
        return "—"
    try:
        return f"{Decimal(str(value)):.{digits}f}%"
    except Exception:
        return "—"


def _num(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    try:
        return f"{Decimal(str(value)):.{digits}f}"
    except Exception:
        return "—"


def _status_label(status: str) -> str:
    return {
        CANDIDATE_PASS: "候选通过",
        WATCH_NEEDS_CHECK: "观察/待核",
        RISK_FLAG: "风险红牌",
        FUNDAMENTAL_PENDING: "待补财报",
    }.get(status, status)


def _evidence_label(level: str) -> str:
    return {
        "OFFICIAL_PDF_TRACED_AND_EM_F10_VERIFIED": "官方 PDF 溯源 + 东财 F10 核验",
        "EM_F10_PUBLIC_API_PIT_NOTICE_DATE": "东财 F10 公开接口（NOTICE_DATE PIT）",
        "IDEA006_CACHE_PRICE_ONLY": "IDEA-006 缓存（仅价格）",
        FUNDAMENTAL_PENDING: "未拉取财报",
    }.get(level, level)


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _tag_class(status: str) -> str:
    return {
        CANDIDATE_PASS: "PASS",
        WATCH_NEEDS_CHECK: "WATCH",
        RISK_FLAG: "RISK",
        FUNDAMENTAL_PENDING: "PENDING",
    }.get(status, "PENDING")


def _svg_spark(price: Mapping[str, Any] | None, *, width: int = 220, height: int = 56) -> str:
    """Inline sparkline of the last 60 closes with an MA20 overlay."""
    if not price:
        return f'<svg width="{width}" height="{height}"></svg>'
    days = price.get("_days")
    if not isinstance(days, Mapping) or not days:
        return f'<svg width="{width}" height="{height}"></svg>'
    closes = [Decimal(str(days[d]["close"])) for d in sorted(days)][-60:]
    if len(closes) < 2:
        return f'<svg width="{width}" height="{height}"></svg>'
    low = min(closes)
    high = max(closes)
    span = (high - low) or Decimal(1)
    pad = 3
    points: list[str] = []
    for index, value in enumerate(closes):
        x = pad + (width - 2 * pad) * index / (len(closes) - 1)
        y = height - pad - float((value - low) / span) * (height - 2 * pad)
        points.append(f"{x:.1f},{y:.1f}")
    ma_points: list[str] = []
    for index in range(len(closes)):
        if index < 19:
            continue
        window = closes[index - 19 : index + 1]
        avg = sum(window, Decimal(0)) / Decimal(len(window))
        x = pad + (width - 2 * pad) * index / (len(closes) - 1)
        y = height - pad - float((avg - low) / span) * (height - 2 * pad)
        ma_points.append(f"{x:.1f},{y:.1f}")
    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="60 日收盘与 MA20">'
        f'<polyline points="{" ".join(points)}" fill="none" stroke="#1f5fa8" stroke-width="1.6"/>'
        f'<polyline points="{" ".join(ma_points)}" fill="none" stroke="#b26a00" '
        f'stroke-width="1.2" stroke-dasharray="3 3"/>'
        f"</svg>"
    )


def render_workbench_html(
    report: Mapping[str, Any],
    *,
    spark_days: Mapping[str, Any] | None = None,
) -> str:
    """Render the self-contained offline workbench HTML from an in-memory report."""
    spark_map: Mapping[str, Any] = spark_days or {}
    cards = cast(Mapping[str, Any], report["health_cards"])
    funnel = cast(Mapping[str, Any], report.get("sector_funnel") or {})
    parts: list[str] = []
    parts.append("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>")
    parts.append("<meta name='viewport' content='width=device-width,initial-scale=1'>")
    parts.append("<title>IDEA-001 选股与财报质量工作台</title>")
    parts.append(f"<style>{CSS}</style></head><body>")
    parts.append("<header>")
    parts.append("<h1>IDEA-001｜选股逻辑与财报质量筛查工作台</h1>")
    parts.append(
        f"<div class='sub'>截止日 {_esc(report['cutoff'])} · 生成 {_esc(report['generated_at'])} · "
        "5 只试点股 + 模块 1 板块漏斗</div>"
    )
    parts.append("<div class='badges'>")
    parts.append(f"<span class='badge'>status={_esc(report['status'])}</span>")
    parts.append(f"<span class='badge'>authority={_esc(report['authority'])}</span>")
    parts.append(f"<span class='badge'>investment_value={_esc(report['investment_value'])}</span>")
    parts.append(f"<span class='badge'>{_esc(report['calibration_status'])}</span>")
    parts.append("</div></header><main>")

    parts.append("<div class='panel'><h2 style='margin-top:0'>5 只试点股体检卡</h2>")
    parts.append("<div class='cards'>")
    for code, card in cards.items():
        metrics = card["metrics"]
        ecq = metrics.get("earnings_cash_quality") or {}
        gm = metrics.get("gross_margin_pct")
        debt = metrics.get("debt_ratio_pct")
        sq = metrics.get("single_quarter_revenue_yoy") or {}
        price = card.get("price") or {}
        ecq_text = "银行豁免" if ecq.get("status") == BANK_EXEMPT else _num(ecq.get("value"))
        gm_text = (
            "银行豁免"
            if isinstance(gm, dict) and gm.get("status") == BANK_EXEMPT
            else _pct_point(gm)
        )
        debt_text = (
            "银行豁免"
            if isinstance(debt, dict) and debt.get("status") == BANK_EXEMPT
            else _pct_point(debt)
        )
        spark = _svg_spark({"_days": spark_map.get(code, {})})
        failed = [c for c in card["checks"] if c["passed"] is False]
        parts.append("<div class='card'>")
        parts.append(
            f"<h3>{_esc(card['name'])} "
            f"<span class='tag {_tag_class(str(card['status']))}'>"
            f"{_esc(_status_label(str(card['status'])))}</span></h3>"
        )
        parts.append(f"<div class='code'>{_esc(code)} · {_esc(card['industry'])}</div>")
        parts.append(spark)
        parts.append(
            f"<div class='kv'><span>最新期</span>"
            f"<span>{_esc(card['pit']['latest_report_date'])}</span></div>"
        )
        parts.append(
            f"<div class='kv'><span>营收同比</span>"
            f"<span>{_pct(metrics.get('revenue_yoy'))}</span></div>"
        )
        parts.append(
            f"<div class='kv'><span>扣非同比</span>"
            f"<span>{_pct(metrics.get('net_profit_adjusted_yoy'))}</span></div>"
        )
        parts.append(
            f"<div class='kv'><span>单季营收同比</span><span>{_pct(sq.get('value'))}</span></div>"
        )
        parts.append(f"<div class='kv'><span>盈利含金量</span><span>{_esc(ecq_text)}</span></div>")
        parts.append(f"<div class='kv'><span>毛利率</span><span>{_esc(gm_text)}</span></div>")
        parts.append(
            f"<div class='kv'><span>ROE</span>"
            f"<span>{_pct_point(metrics.get('roe_weighted_pct'))}</span></div>"
        )
        parts.append(f"<div class='kv'><span>负债率</span><span>{_esc(debt_text)}</span></div>")
        parts.append(
            f"<div class='kv'><span>60 日回撤</span>"
            f"<span>{_pct(price.get('drawdown_60d'))}</span></div>"
        )
        parts.append(
            f"<div class='kv'><span>RS20 / RS60</span><span>"
            f"{_pct((price.get('rs') or {}).get('rs20', {}).get('value'))} / "
            f"{_pct((price.get('rs') or {}).get('rs60', {}).get('value'))}</span></div>"
        )
        quote = card.get("quote") or {}
        if quote.get("status") == "PARSED":
            parts.append(
                f"<div class='kv'><span>快照价 / PE / PB</span><span>"
                f"{_esc(quote.get('price'))} / {_esc(quote.get('pe_ttm'))} / "
                f"{_esc(quote.get('pb'))}</span></div>"
            )
            parts.append(
                f"<div class='kv'><span>总市值(亿)</span>"
                f"<span>{_esc(quote.get('total_market_cap_yi'))}</span></div>"
            )
        parts.append(
            f"<div class='kv'><span>证据层级</span>"
            f"<span>{_esc(_evidence_label(str(card['evidence_level'])))}</span></div>"
        )
        if card["flags"]:
            parts.append(
                "<div class='kv'><span>红牌</span><span>"
                + _esc("、".join(str(f["code"]) for f in card["flags"]))
                + "</span></div>"
            )
        if failed:
            parts.append(
                "<details><summary>未达标 "
                + str(len(failed))
                + " 项</summary><div class='sub'>"
                + _esc("；".join(f"{c['metric']} {c['value']}（{c['rule']}）" for c in failed))
                + "</div></details>"
            )
        parts.append("</div>")
    parts.append("</div></div>")

    parts.append("<div class='panel'><h2 style='margin-top:0'>模块 1 板块联动候选漏斗</h2>")
    totals = cast(Mapping[str, Any], funnel.get("totals") or {})
    parts.append(
        f"<div class='sub'>代理股 {totals.get('sector_proxy_rows', 0)} 行 · "
        f"试点 {totals.get('pilot_rows', 0)} 行 · "
        f"唯一代码 {totals.get('unique_codes', 0)} · "
        f"待补财报 {totals.get('fundamental_pending', 0)}</div>"
    )
    parts.append("<div class='badges' style='margin:10px 0'>")
    for label, key in (
        ("全部", "ALL"),
        ("候选通过", CANDIDATE_PASS),
        ("观察/待核", WATCH_NEEDS_CHECK),
        ("风险红牌", RISK_FLAG),
        ("待补财报", FUNDAMENTAL_PENDING),
    ):
        parts.append(f"<button class='badge' data-filter='{key}' type='button'>{label}</button>")
    parts.append("</div><div class='scroll'><table><thead><tr>")
    for head in (
        "板块",
        "代码",
        "名称",
        "分组",
        "基本面状态",
        "试点",
        "营收同比",
        "扣非同比",
        "价格位置",
    ):
        parts.append(f"<th>{head}</th>")
    parts.append("</tr></thead><tbody>")
    for sector in cast(Sequence[Mapping[str, Any]], funnel.get("sectors", [])):
        for row in cast(Sequence[Mapping[str, Any]], sector["rows"]):
            price = cast(Mapping[str, Any], row.get("price") or {})
            above = price.get("above_ma20")
            pos = "—" if above is None else ("MA20 上方" if above else "MA20 下方")
            cls = "pilot" if row["is_pilot"] else ""
            status = str(row["fundamental_status"])
            parts.append(
                f"<tr class='{cls}' data-sector data-status='{_esc(status)}'>"
                f"<td>{_esc(sector['industry'])}</td><td class='mono'>{_esc(row['code'])}</td>"
                f"<td>{_esc(row['name'])}</td><td>{_esc(row['group'])}</td>"
                f"<td><span class='tag {_tag_class(status)}'>"
                f"{_esc(_status_label(status))}</span></td>"
                f"<td>{'是' if row['is_pilot'] else '否'}</td>"
                f"<td>{_pct(row.get('revenue_yoy'))}</td>"
                f"<td>{_pct(row.get('net_profit_adjusted_yoy'))}</td><td>{pos}</td></tr>"
            )
    for row in cast(Sequence[Mapping[str, Any]], funnel.get("pilot_only", [])):
        price = cast(Mapping[str, Any], row.get("price") or {})
        above = price.get("above_ma20")
        pos = "—" if above is None else ("MA20 上方" if above else "MA20 下方")
        status = str(row["fundamental_status"])
        parts.append(
            f"<tr class='pilot' data-sector data-status='{_esc(status)}'>"
            f"<td>试点单列</td><td class='mono'>{_esc(row['code'])}</td>"
            f"<td>{_esc(row['name'])}</td>"
            f"<td>—</td><td><span class='tag {_tag_class(status)}'>"
            f"{_esc(_status_label(status))}</span></td><td>是</td>"
            f"<td>{_pct(row.get('revenue_yoy'))}</td>"
            f"<td>{_pct(row.get('net_profit_adjusted_yoy'))}</td>"
            f"<td>{pos}</td></tr>"
        )
    parts.append("</tbody></table></div></div>")

    parity = cast(Mapping[str, Any], report.get("byd_pdf_parity") or {})
    parts.append("<div class='panel'><h2 style='margin-top:0'>比亚迪官方 PDF 溯源对比</h2>")
    parts.append(
        f"<div class='sub'>状态 <b>{_esc(parity.get('status'))}</b>："
        "官方 PDF 金标准草案与东财 F10 逐项残差。</div>"
    )
    parts.append(
        "<table><thead><tr><th>报告期</th><th>字段</th><th>官方 PDF</th>"
        "<th>东财 F10</th><th>残差</th></tr></thead><tbody>"
    )
    for check in cast(Sequence[Mapping[str, Any]], parity.get("checks", [])):
        parts.append(
            f"<tr><td>{_esc(check['report_date'])}</td>"
            f"<td class='mono'>{_esc(check['field'])}</td>"
            f"<td class='mono'>{_esc(check['pdf_value'])}</td>"
            f"<td class='mono'>{_esc(check['em_value'])}</td>"
            f"<td class='mono'>{_esc(check['residual'])}</td></tr>"
        )
    parts.append("</tbody></table></div>")

    parts.append("<div class='panel'><h2 style='margin-top:0'>已知限制</h2><ul>")
    for limit in cast(Sequence[Any], report.get("known_limits", [])):
        parts.append(f"<li>{_esc(limit)}</li>")
    parts.append("</ul></div>")
    parts.append("</main>")
    parts.append(
        "<footer>IDEA-001 Milestone 2.5 · 研究候选 · 非投资建议 · "
        "所有阈值 V1_CANDIDATE_UNCALIBRATED</footer>"
    )
    parts.append(f"<script>{JS}</script></body></html>")
    return "".join(parts)


__all__ = [
    "CONFIG_SCHEMA",
    "REPORT_SCHEMA",
    "BANK_EXEMPT",
    "FUNDAMENTAL_PENDING",
    "CANDIDATE_PASS",
    "WATCH_NEEDS_CHECK",
    "RISK_FLAG",
    "DEFAULT_STOCK_FILTER_CONFIG_PATH",
    "DEFAULT_STANDARD_ACCOUNTS_PATH",
    "QT_INDEX",
    "BYD_SHARES_OUTSTANDING",
    "BYD_PDF_ASSERTIONS",
    "FilterConfig",
    "load_config",
    "load_stock_filter_config",
    "pit_filter",
    "report_date_to_period",
    "prior_year_period",
    "single_quarter",
    "single_quarter_yoy",
    "price_metrics",
    "parse_qt",
    "scan_hfq_gaps",
    "assert_byd_pdf_parity",
    "build_health_card",
    "load_module1_inputs",
    "build_sector_funnel",
    "build_report",
    "render_workbench_html",
]
