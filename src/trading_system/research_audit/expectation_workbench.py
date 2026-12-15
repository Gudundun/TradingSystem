"""Valuation/expectation workbench for reverse valuation and earnings surprise.

The workbench is a pure, offline research module built on
:mod:`trading_system.research_audit.expectation_engine`.  It preserves the
IDEA-005 research boundaries: unadjusted prices are only used for multiples,
HFQ prices only for returns/CAR, financial firms switch to PB-ROE, and Branch A
remains ``NOT_TESTABLE`` without historical analyst consensus vintages.
"""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from html import escape
from os import PathLike
from pathlib import Path
from typing import Any

from trading_system.research_audit.expectation_engine import (
    InputContractError,
    pit_usability,
)

WORKBENCH_SCHEMA = "idea005.workbench@0.1"
SCHEMA_ID = "idea.expectation-gap@0.1"
CALIBRATION = "V1_CANDIDATE_UNCALIBRATED"
MAX_DAILY_GAP = -0.22
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "configs" / "v1_valuation_expectation.json"
_REPORT_QUARTER = {"一季报": 1, "中报": 2, "三季报": 3, "年报": 4}
_MULTIPLE_PURPOSES = {
    "MULTIPLE",
    "PE",
    "PB",
    "VALUATION",
    "MARKET_CAP",
    "MARKET_CAPITALIZATION",
    "MCAP",
}
_RETURN_PURPOSES = {"RETURN", "CAR", "RS"}

__all__ = [
    "CALIBRATION",
    "DEFAULT_CONFIG_PATH",
    "MAX_DAILY_GAP",
    "SCHEMA_ID",
    "WORKBENCH_SCHEMA",
    "WorkbenchConfig",
    "assert_price_basis",
    "attach_expectation_overlay",
    "branch_a_external_consensus",
    "build_stock_report",
    "build_workbench",
    "derive_quarterly_series",
    "event_study_car",
    "hfq_gap_guard",
    "load_config",
    "load_expectation_config",
    "pb_roe_analysis",
    "reconstruct_ttm",
    "render_workbench_html",
    "reverse_two_stage_grid",
    "solve_implied_growth",
    "sue_series",
    "two_stage_value_per_share",
]


@dataclass(frozen=True)
class WorkbenchConfig:
    cutoff: datetime
    two_stage: Mapping[str, Any]
    pb_roe: Mapping[str, Any]
    sue: Mapping[str, Any]
    event: Mapping[str, Any]
    scenarios: Mapping[str, Any]
    guards: Mapping[str, Any]

    @property
    def rel_tol(self) -> float:
        return float(self.two_stage["rel_tol"])

    @property
    def years(self) -> int:
        return int(self.two_stage["horizon_years"])


def load_config(path: str | PathLike[str]) -> WorkbenchConfig:
    payload: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("status") != "PROPOSED":
        raise InputContractError("config status must be PROPOSED")
    if payload.get("authority") is not False:
        raise InputContractError("config authority must be False")
    if payload.get("formal_proof") is not False:
        raise InputContractError("config formal_proof must be False")
    if payload.get("investment_value") != "UNKNOWN":
        raise InputContractError("config investment_value must be UNKNOWN")
    if payload.get("calibration_status") != CALIBRATION:
        raise InputContractError(f"config calibration_status must be {CALIBRATION}")
    return WorkbenchConfig(
        cutoff=datetime.fromisoformat(payload["cutoff"]),
        two_stage=payload["two_stage"],
        pb_roe=payload["pb_roe"],
        sue=payload["sue"],
        event=payload["event"],
        scenarios=payload["scenarios"],
        guards=payload["guards"],
    )


def load_expectation_config() -> WorkbenchConfig:
    """Load the package-bundled, uncalibrated expectation configuration."""

    return load_config(DEFAULT_CONFIG_PATH)


def attach_expectation_overlay(
    base_valuation: Mapping[str, Any],
    *,
    reverse_valuation: Mapping[str, Any],
    earnings_surprise: Mapping[str, Any],
    valuation_premises: Mapping[str, Any],
) -> dict[str, Any]:
    """Attach expectation-research blocks without altering base valuation fields."""

    if not isinstance(base_valuation, Mapping):
        raise InputContractError("base_valuation must be a mapping")
    if not isinstance(reverse_valuation, Mapping):
        raise InputContractError("reverse_valuation must be a mapping")
    if not isinstance(earnings_surprise, Mapping):
        raise InputContractError("earnings_surprise must be a mapping")
    if not isinstance(valuation_premises, Mapping):
        raise InputContractError("valuation_premises must be a mapping")
    overlay_keys = ("reverse_valuation", "earnings_surprise", "valuation_premises")
    collisions = [key for key in overlay_keys if key in base_valuation]
    if collisions:
        raise InputContractError(
            "base_valuation already contains overlay fields: " + ", ".join(collisions)
        )
    merged = dict(base_valuation)
    merged["reverse_valuation"] = dict(reverse_valuation)
    merged["earnings_surprise"] = dict(earnings_surprise)
    merged["valuation_premises"] = dict(valuation_premises)
    return merged


def assert_price_basis(price_basis: str, purpose: str) -> None:
    """Enforce unadjusted prices for multiples and HFQ prices for returns."""

    purpose = purpose.upper()
    basis = price_basis.upper()
    if purpose in _MULTIPLE_PURPOSES and basis != "UNADJUSTED":
        raise InputContractError(
            f"valuation multiple requires UNADJUSTED price, got {price_basis!r}; "
            "HFQ price must never be mixed with unadjusted EPS/BPS"
        )
    if purpose in _RETURN_PURPOSES and basis != "HFQ":
        raise InputContractError(f"return computation requires HFQ price, got {price_basis!r}")
    if purpose not in _MULTIPLE_PURPOSES | _RETURN_PURPOSES:
        raise InputContractError(f"unknown price-basis purpose {purpose!r}")


def hfq_gap_guard(
    bars: Sequence[Mapping[str, Any]],
    *,
    threshold: float = MAX_DAILY_GAP,
) -> list[dict[str, Any]]:
    """Return any daily HFQ return below ``threshold`` as an implausible gap."""

    ordered = sorted(bars, key=lambda item: str(item["date"]))
    gaps: list[dict[str, Any]] = []
    for index in range(1, len(ordered)):
        previous = float(ordered[index - 1]["close"])
        current = float(ordered[index]["close"])
        if previous <= 0:
            continue
        change = current / previous - 1.0
        if change < threshold:
            gaps.append({"date": ordered[index]["date"], "return": change})
    return gaps


def _row_quarter(row: Mapping[str, Any]) -> tuple[int, int] | None:
    report_date = row.get("report_date")
    if not isinstance(report_date, str) or len(report_date) < 10:
        return None
    try:
        year = int(report_date[:4])
    except ValueError:
        return None
    report_type = row.get("report_type")
    if not isinstance(report_type, str):
        return None
    quarter = _REPORT_QUARTER.get(report_type)
    if quarter is None:
        return None
    return year, quarter


def reconstruct_ttm(
    financials: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Reconstruct trailing-twelve-month parent net profit from cumulative rows."""

    rows: dict[tuple[int, int], float] = {}
    for row in financials:
        key = _row_quarter(row)
        if key is not None and row.get("parent_net_profit") is not None:
            rows[key] = float(row["parent_net_profit"])
    if not rows:
        return None
    latest_key = max(rows)
    year, quarter = latest_key
    if quarter == 4:
        ttm = rows[latest_key]
    else:
        fy_previous = rows.get((year - 1, 4))
        same_previous = rows.get((year - 1, quarter))
        if fy_previous is None or same_previous is None:
            return None
        ttm = rows[latest_key] + fy_previous - same_previous
    return {"ttm_net_profit": ttm, "latest_period": f"{year}Q{quarter}"}


def derive_quarterly_series(
    financials: Sequence[Mapping[str, Any]],
    total_shares: float,
    *,
    cutoff: datetime | None = None,
) -> list[dict[str, Any]]:
    """Derive single-quarter values from consecutive cumulative reports."""

    if total_shares <= 0:
        raise InputContractError("total_shares must be > 0")
    rows: dict[tuple[int, int], Mapping[str, Any]] = {}
    for row in financials:
        key = _row_quarter(row)
        if key is None:
            continue
        if row.get("parent_net_profit") is None:
            continue
        notice_date = row.get("notice_date")
        if cutoff is not None and isinstance(notice_date, str) and notice_date:
            usable, _ = pit_usability(date.fromisoformat(notice_date), "DATE", cutoff)
            if not usable:
                continue
        rows[key] = row

    series: list[dict[str, Any]] = []
    for key in sorted(rows):
        year, quarter = key
        row = rows[key]
        cumulative = float(row["parent_net_profit"])
        if quarter == 1:
            single = cumulative
            derived = True
        else:
            previous = rows.get((year, quarter - 1))
            if previous is None:
                series.append(
                    {
                        "period": f"{year}Q{quarter}",
                        "year": year,
                        "quarter": quarter,
                        "status": "REFUSED_MISSING_PREVIOUS_PERIOD",
                        "single_quarter_np": None,
                        "eps_current_basis": None,
                        "notice_date": row.get("notice_date"),
                        "cumulative_np": cumulative,
                        "report_type": row.get("report_type"),
                    }
                )
                continue
            single = cumulative - float(previous["parent_net_profit"])
            derived = True
        series.append(
            {
                "period": f"{year}Q{quarter}",
                "year": year,
                "quarter": quarter,
                "status": "COMPUTED" if derived else "UNKNOWN",
                "single_quarter_np": single,
                "eps_current_basis": single / total_shares,
                "notice_date": row.get("notice_date"),
                "cumulative_np": cumulative,
                "report_type": row.get("report_type"),
                "bps": row.get("bps"),
                "roe_weighted": row.get("roe_weighted"),
            }
        )
    return series


def sue_series(
    series: Sequence[Mapping[str, Any]],
    config: WorkbenchConfig,
) -> dict[str, Any]:
    """Seasonal SUE on the derived single-quarter series."""

    eps_by_index: dict[int, float] = {}
    meta: dict[int, Mapping[str, Any]] = {}
    for row in series:
        if row.get("status") != "COMPUTED" or row.get("eps_current_basis") is None:
            continue
        index = int(row["year"]) * 4 + (int(row["quarter"]) - 1)
        eps_by_index[index] = float(row["eps_current_basis"])
        meta[index] = row

    history_k = int(config.sue["history_k"])
    min_history = int(config.sue["min_history"])
    min_abs = float(config.sue["min_abs_eps"])

    results: list[dict[str, Any]] = []
    for index in sorted(eps_by_index):
        row = meta[index]
        current = eps_by_index[index]
        prior = eps_by_index.get(index - 4)
        entry: dict[str, Any] = {
            "period": row["period"],
            "eps": current,
            "eps_year_ago": prior,
            "notice_date": row.get("notice_date"),
        }
        if prior is None:
            entry.update(
                {
                    "status": "UNKNOWN",
                    "sue": None,
                    "reason": "MISSING_YEAR_AGO_QUARTER",
                }
            )
            results.append(entry)
            continue
        diff = current - prior
        historical: list[float] = []
        for step in range(1, history_k + 1):
            now = eps_by_index.get(index - step)
            before = eps_by_index.get(index - step - 4)
            if now is not None and before is not None:
                historical.append(now - before)
        entry["diff"] = diff
        entry["n_history"] = len(historical)
        if len(historical) < min_history:
            entry.update(
                {
                    "status": "UNKNOWN",
                    "sue": None,
                    "reason": "INSUFFICIENT_HISTORY",
                }
            )
            results.append(entry)
            continue
        std = statistics.stdev(historical)
        entry["historical_std"] = std
        if std <= min_abs:
            entry.update(
                {
                    "status": "UNDEFINED",
                    "sue": None,
                    "reason": "ZERO_OR_TINY_HISTORICAL_STD",
                }
            )
            results.append(entry)
            continue
        entry.update({"status": "COMPUTED", "sue": diff / std, "reason": None})
        if prior <= 0 or current <= 0:
            entry["negative_base"] = True
        results.append(entry)

    computed = [item for item in results if item["status"] == "COMPUTED"]
    latest = results[-1] if results else None
    return {
        "metric_id": "SUE_SEASONAL",
        "is_consensus_sue": False,
        "n_quarters": len(results),
        "n_computed": len(computed),
        "series": results,
        "latest": latest,
    }


def _close_map(bars: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    return {str(item["date"]): float(item["close"]) for item in bars}


def _next_trading_day(notice_date: str, trading_days: Sequence[str]) -> str | None:
    """DATE-precision notice maps conservatively to the next trading day."""

    for day in trading_days:
        if day > notice_date:
            return day
    return None


def event_study_car(
    notice_dates: Sequence[str],
    stock_bars: Sequence[Mapping[str, Any]],
    index_bars: Sequence[Mapping[str, Any]],
    config: WorkbenchConfig,
    *,
    cutoff: datetime | None = None,
    price_basis: str = "HFQ",
) -> dict[str, Any]:
    """Market-adjusted CAR over ``[-1, +5]`` after each quarterly notice date."""

    assert_price_basis(price_basis, "RETURN")
    stock = _close_map(stock_bars)
    index = _close_map(index_bars)
    days = sorted(stock)
    if not days:
        return {"status": "NOT_TESTABLE", "reason": "NO_PRICE_DATA", "events": []}

    window_start = int(config.event["window_start"])
    window_end = int(config.event["window_end"])
    max_events = int(config.event["max_events"])

    clean_notices: list[str] = []
    for notice in notice_dates:
        if not notice:
            continue
        if cutoff is not None:
            usable, _ = pit_usability(date.fromisoformat(notice), "DATE", cutoff)
            if not usable:
                continue
        clean_notices.append(notice)
    clean_notices = sorted(set(clean_notices))[-max_events:]

    events: list[dict[str, Any]] = []
    for notice in clean_notices:
        event_day = _next_trading_day(notice, days)
        if event_day is None:
            events.append({"notice_date": notice, "status": "NOT_YET_OBSERVED", "car": None})
            continue
        position = days.index(event_day)
        rows: list[dict[str, Any]] = []
        missing = 0
        censored = False
        for offset in range(window_start, window_end + 1):
            target = position + offset
            if target - 1 < 0 or target >= len(days):
                missing += 1
                if target >= len(days):
                    censored = True
                continue
            day = days[target]
            previous_day = days[target - 1]
            if day not in index or previous_day not in index:
                missing += 1
                continue
            stock_return = stock[day] / stock[previous_day] - 1.0
            index_return = index[day] / index[previous_day] - 1.0
            rows.append(
                {
                    "day": day,
                    "offset": offset,
                    "stock_return": stock_return,
                    "index_return": index_return,
                    "ar": stock_return - index_return,
                }
            )
        car = sum(item["ar"] for item in rows) if rows else None
        if not rows:
            status = "UNKNOWN"
        elif censored:
            status = "RIGHT_CENSORED"
        elif missing:
            status = "PARTIAL"
        else:
            status = "COMPUTED"
        events.append(
            {
                "notice_date": notice,
                "event_day": event_day,
                "status": status,
                "car": car,
                "n_days": len(rows),
                "missing_days": missing,
                "ar": rows,
            }
        )

    computed = [item for item in events if item.get("car") is not None]
    summary = {
        "n_events": len(events),
        "n_computed": len(computed),
        "mean_car": (
            statistics.fmean(float(item["car"]) for item in computed) if computed else None
        ),
        "positive_share": (
            sum(1 for item in computed if float(item["car"]) > 0) / len(computed)
            if computed
            else None
        ),
    }
    return {
        "window": [window_start, window_end],
        "benchmark": config.event["index_symbol"],
        "basis": "MARKET_ADJUSTED_SIMPLE_EXCESS",
        "events": events,
        "summary": summary,
    }


def two_stage_value_per_share(
    eps0: float,
    g5: float,
    k: float,
    g_term: float,
    conversion: float,
    years: int,
) -> float | None:
    """Two-stage EPS-to-FCFE scaffold value per share."""

    if eps0 <= 0:
        return None
    if years < 1:
        raise InputContractError("years must be >= 1")
    if g5 <= -1.0 or g_term <= -1.0:
        return None
    if k <= g_term or k <= 0:
        return None
    if conversion <= 0:
        raise InputContractError("conversion must be > 0")
    present_value = 0.0
    for horizon in range(1, years + 1):
        eps_h = eps0 * (1.0 + g5) ** horizon
        present_value += (conversion * eps_h) / ((1.0 + k) ** horizon)
    fcfe_terminal = conversion * eps0 * (1.0 + g5) ** years
    terminal = fcfe_terminal * (1.0 + g_term) / (k - g_term)
    present_value += terminal / ((1.0 + k) ** years)
    return present_value


def reverse_two_stage_grid(
    eps0: float,
    price: float,
    *,
    k_grid: Sequence[float],
    g5_grid: Sequence[float],
    g_term: float,
    conversion: float,
    years: int,
    rel_tol: float,
) -> dict[str, Any]:
    """Two-dimensional feasible band of ``(k, g_5y)`` at the observed price."""

    if price <= 0:
        raise InputContractError("price must be > 0")
    if eps0 <= 0:
        return {
            "status": "NOT_APPLICABLE",
            "reason": "NON_POSITIVE_EPS",
            "cells": [],
            "components": [],
            "band": [],
            "implied_g5_range": None,
        }
    ks = sorted({float(item) for item in k_grid})
    gs = sorted({float(item) for item in g5_grid})
    if not gs:
        raise InputContractError("g5_grid must be non-empty")
    g_lo = max(gs[0], -0.999)
    g_hi = min(gs[-1], 0.999)

    band: list[dict[str, Any]] = []
    cells: list[dict[str, Any]] = []
    for k in ks:
        if k <= g_term:
            continue
        value_low = two_stage_value_per_share(eps0, g_lo, k, g_term, conversion, years)
        value_high = two_stage_value_per_share(eps0, g_hi, k, g_term, conversion, years)
        if value_low is None or value_high is None:
            continue
        if not (min(value_low, value_high) <= price <= max(value_low, value_high)):
            continue
        low, high = g_lo, g_hi
        f_low = value_low - price
        for _ in range(200):
            mid = (low + high) / 2.0
            value_mid = two_stage_value_per_share(eps0, mid, k, g_term, conversion, years)
            if value_mid is None:
                break
            f_mid = value_mid - price
            if abs(f_mid) <= 1e-9 or (high - low) <= 1e-10:
                low = high = mid
                break
            if f_low * f_mid <= 0:
                high = mid
            else:
                low, f_low = mid, f_mid
        g_star = (low + high) / 2.0
        value_star = two_stage_value_per_share(eps0, g_star, k, g_term, conversion, years)
        band.append(
            {
                "k": k,
                "g5": g_star,
                "value": value_star,
                "ratio": (value_star / price) if value_star is not None else None,
            }
        )
        spacing = gs[1] - gs[0] if len(gs) > 1 else 0.0125
        for g in gs:
            if abs(g - g_star) <= 2.5 * spacing:
                value = two_stage_value_per_share(eps0, g, k, g_term, conversion, years)
                if value is not None:
                    cells.append(
                        {
                            "k": k,
                            "g5": g,
                            "value": value,
                            "ratio": value / price,
                            "feasible": abs(value / price - 1.0) <= rel_tol,
                        }
                    )

    if not band:
        return {
            "status": "NO_SOLUTION",
            "reason": "PRICE_OUTSIDE_ACHIEVABLE_RANGE",
            "cells": [],
            "components": [],
            "band": [],
            "implied_g5_range": None,
            "implied_k_range": None,
            "n_feasible_k": 0,
            "rel_tol": rel_tol,
        }

    band_ks = [float(item["k"]) for item in band]
    band_gs = [float(item["g5"]) for item in band]
    k_index = {k: i for i, k in enumerate(ks)}
    indices = sorted(k_index[k] for k in band_ks)
    contiguous = indices == list(range(indices[0], indices[-1] + 1)) if indices else False
    monotone = all(band_gs[i] <= band_gs[i + 1] + 1e-9 for i in range(len(band_gs) - 1))
    if contiguous:
        status = "FEASIBLE_BAND"
        reason: str | None = None
    else:
        status = "PARTIAL_BAND"
        reason = "ROOTS_EXIST_ONLY_FOR_SOME_DISCOUNT_RATES"

    return {
        "status": status,
        "reason": reason,
        "cells": cells,
        "components": [
            {
                "n_cells": len(band),
                "k_min": min(band_ks),
                "k_max": max(band_ks),
                "g5_min": min(band_gs),
                "g5_max": max(band_gs),
                "cells": band,
            }
        ],
        "band": band,
        "per_k": {item["k"]: item["g5"] for item in band},
        "implied_g5_range": [min(band_gs), max(band_gs)],
        "implied_k_range": [min(band_ks), max(band_ks)],
        "n_feasible_k": len(band),
        "monotone": monotone,
        "rel_tol": rel_tol,
        "note": (
            "each k yields one exact growth root; the band is the set of "
            "model-consistent (k, g5) pairs"
        ),
    }


def solve_implied_growth(
    eps0: float,
    price: float,
    *,
    k: float,
    g_term: float,
    conversion: float,
    years: int,
    g_min: float,
    g_max: float,
    tol: float = 1e-6,
) -> dict[str, Any]:
    """Solve ``value(g5) = price`` for a fixed assumption set, conditionally."""

    if eps0 <= 0:
        return {
            "status": "NOT_APPLICABLE",
            "implied_g5": None,
            "reason": "NON_POSITIVE_EPS",
        }
    if k <= g_term:
        return {
            "status": "UNDEFINED",
            "implied_g5": None,
            "reason": "K_NOT_ABOVE_G_TERM",
        }
    if g_min <= -1.0 or g_max >= 1.0:
        return {
            "status": "UNDEFINED",
            "implied_g5": None,
            "reason": "GROWTH_BOUND_INVALID",
        }

    def objective(g: float) -> float:
        value = two_stage_value_per_share(eps0, g, k, g_term, conversion, years)
        if value is None:
            return float("nan")
        return value - price

    low, high = g_min, g_max
    f_low, f_high = objective(low), objective(high)
    if math.isnan(f_low) or math.isnan(f_high):
        return {
            "status": "UNDEFINED",
            "implied_g5": None,
            "reason": "NAN_OBJECTIVE",
        }
    conditional = {
        "k": k,
        "g_term": g_term,
        "conversion": conversion,
    }
    if f_low == 0:
        return {
            "status": "SOLVED_CONDITIONAL",
            "implied_g5": low,
            "conditional_on": conditional,
        }
    if f_high == 0:
        return {
            "status": "SOLVED_CONDITIONAL",
            "implied_g5": high,
            "conditional_on": conditional,
        }
    if f_low * f_high > 0:
        return {
            "status": "NO_SOLUTION",
            "implied_g5": None,
            "reason": "PRICE_OUTSIDE_RANGE",
            "value_at_g_min": f_low + price,
            "value_at_g_max": f_high + price,
        }
    for _ in range(200):
        mid = (low + high) / 2.0
        f_mid = objective(mid)
        if abs(f_mid) <= tol or (high - low) <= tol:
            break
        if f_low * f_mid <= 0:
            high = mid
        else:
            low, f_low = mid, f_mid
    return {
        "status": "SOLVED_CONDITIONAL",
        "implied_g5": (low + high) / 2.0,
        "conditional_on": conditional,
    }


def pb_roe_analysis(
    pb: float,
    current_roe: float,
    *,
    k_grid: Sequence[float],
    g_grid: Sequence[float],
    roe_band: tuple[float, float],
    primary: Mapping[str, float],
    rel_tol: float,
) -> dict[str, Any]:
    """Reverse PB-ROE: ``PB = (ROE - g) / (k - g)``."""

    if pb <= 0:
        raise InputContractError("pb must be > 0")
    ks = sorted({float(item) for item in k_grid})
    gs = sorted({float(item) for item in g_grid})
    cells: list[dict[str, Any]] = []
    consistent: list[dict[str, Any]] = []
    for k in ks:
        for g in gs:
            if g >= k:
                continue
            implied_roe = pb * (k - g) + g
            cell = {"k": k, "g": g, "implied_roe": implied_roe}
            cells.append(cell)
            if (
                roe_band[0] <= implied_roe <= roe_band[1]
                and abs(implied_roe / current_roe - 1.0) <= rel_tol
            ):
                consistent.append(cell)
    implied_roes = [float(item["implied_roe"]) for item in cells]
    implied_k = [{"g": g, "implied_k": g + (current_roe - g) / pb} for g in gs if current_roe > g]
    neutral_k = float(primary["k"])
    neutral_g = float(primary["g"])
    neutral_roe = pb * (neutral_k - neutral_g) + neutral_g
    consistency_status = (
        "MARKET_CONSISTENT_SET_FOUND" if consistent else "NO_CELL_MATCHES_OBSERVED_ROE"
    )
    return {
        "status": "COMPUTED",
        "formula": "PB = (ROE - g) / (k - g)",
        "current_pb": pb,
        "current_roe": current_roe,
        "cells": cells,
        "implied_roe_range": ([min(implied_roes), max(implied_roes)] if implied_roes else None),
        "market_consistent_set": consistent,
        "consistency_status": consistency_status,
        "implied_k_for_current_roe": implied_k,
        "neutral": {
            "k": neutral_k,
            "g": neutral_g,
            "implied_roe": neutral_roe,
        },
        "roe_gap_at_neutral": neutral_roe - current_roe,
        "note": (
            "a PB below 1 means the market-implied sustainable ROE at the neutral "
            "discount rate is below the reported ROE, or the required return is higher; "
            "this is not a mispricing verdict"
        ),
    }


def branch_a_external_consensus() -> dict[str, Any]:
    return {
        "status": "NOT_TESTABLE",
        "reason": "NO_FREE_HISTORICAL_CONSENSUS",
        "value": None,
        "standardized_surprise": None,
        "raw_eps_diff": None,
        "note": (
            "no analyst-level historical consensus vintage is available for free; "
            "no current aggregate forecast is backfilled into history"
        ),
    }


def _multiples(
    entry: Mapping[str, Any],
    eps_ttm: float | None,
    *,
    price_basis: str = "UNADJUSTED",
) -> dict[str, Any]:
    assert_price_basis(price_basis, "MULTIPLE")
    snapshot_raw = entry.get("snapshot")
    snapshot: Mapping[str, Any] = snapshot_raw if isinstance(snapshot_raw, Mapping) else {}
    raw_price = snapshot.get("price_unadjusted")
    if raw_price is None:
        raise InputContractError(f"{entry.get('symbol')} has no unadjusted price")
    price = float(raw_price)
    financials_raw = entry.get("financials") or []
    financials: list[Mapping[str, Any]] = list(financials_raw)
    financials.sort(key=lambda row: str(row["report_date"]))
    bps: float | None = None
    latest_roe: float | None = None
    for row in reversed(financials):
        if row.get("bps") is not None:
            bps = float(row["bps"])
            latest_roe = float(row["roe_weighted"]) if row.get("roe_weighted") is not None else None
            break
    pe_model = price / eps_ttm if eps_ttm and eps_ttm > 0 else None
    pb_model = price / bps if bps and bps > 0 else None
    return {
        "price_unadjusted": price,
        "price_basis": "UNADJUSTED",
        "pe_ttm_snapshot": snapshot.get("pe_ttm"),
        "pe_ttm_model": pe_model,
        "pb_snapshot": snapshot.get("pb"),
        "pb_model": pb_model,
        "bps_latest": bps,
        "roe_latest": latest_roe,
        "total_mcap_yi": snapshot.get("total_mcap_yi"),
        "total_shares": snapshot.get("total_shares"),
        "eps_ttm_current_basis": eps_ttm,
    }


def _historical_growth_interval(
    financials: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Trailing annual net-profit growth used as an independent proxy."""

    annual: dict[int, float] = {}
    for row in financials:
        if row.get("report_type") == "年报" and row.get("parent_net_profit") is not None:
            report_date = str(row.get("report_date", ""))
            if len(report_date) < 4:
                continue
            annual[int(report_date[:4])] = float(row["parent_net_profit"])
    years = sorted(annual)
    if len(years) < 2:
        return {
            "status": "NOT_TESTABLE",
            "reason": "INSUFFICIENT_ANNUAL_DATA",
            "interval": None,
            "growths": [],
        }
    growths: list[float] = []
    for index in range(len(years) - 1):
        previous, current = years[index], years[index + 1]
        if annual[previous] > 0 and annual[current] > 0:
            growths.append(annual[current] / annual[previous] - 1.0)
    if not growths:
        return {
            "status": "NOT_TESTABLE",
            "reason": "NON_POSITIVE_BASE",
            "interval": None,
            "growths": [],
        }

    first, last = annual[years[0]], annual[years[-1]]
    span = years[-1] - years[0]
    cagr = None
    if first > 0 and last > 0 and span > 0:
        cagr = (last / first) ** (1.0 / span) - 1.0

    median_growth = statistics.median(growths)
    anchors = [median_growth] + ([cagr] if cagr is not None else [])
    low, high = min(anchors), max(anchors)
    return {
        "status": "HISTORICAL_GROWTH_PROXY",
        "interval": [low, high],
        "cagr": cagr,
        "median_growth": median_growth,
        "growths": growths,
        "years": years,
        "note": (
            "band = range spanned by multi-year CAGR and median YoY growth; "
            "a historical reference, NOT an analyst forecast"
        ),
    }


def _as_float_pair(value: Any) -> list[float] | None:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return [float(value[0]), float(value[1])]
    return None


def build_stock_report(
    entry: Mapping[str, Any],
    config: WorkbenchConfig,
    *,
    scenarios: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble Branch A/B/C and valuation premises for one stock."""

    symbol = str(entry["symbol"])
    kind = str(entry.get("kind", "STOCK"))
    snapshot_raw = entry.get("snapshot")
    snapshot: Mapping[str, Any] = snapshot_raw if isinstance(snapshot_raw, Mapping) else {}
    total_shares_raw = snapshot.get("total_shares")
    if not total_shares_raw:
        raise InputContractError(f"{symbol} has no total_shares snapshot")
    total_shares = float(total_shares_raw)
    financials_raw = entry.get("financials") or []
    financials: list[Mapping[str, Any]] = list(financials_raw)
    hfq_raw = entry.get("hfq_bars") or []
    hfq_bars: list[Mapping[str, Any]] = list(hfq_raw)
    index_raw = entry.get("index_bars") or []
    index_bars: list[Mapping[str, Any]] = list(index_raw)

    gaps = hfq_gap_guard(hfq_bars)
    ttm = reconstruct_ttm(financials)
    series = derive_quarterly_series(
        financials,
        total_shares,
        cutoff=config.cutoff,
    )
    sue = sue_series(series, config)
    notice_dates = [
        str(row["notice_date"])
        for row in financials
        if isinstance(row.get("notice_date"), str) and row.get("report_type") in _REPORT_QUARTER
    ]
    car = event_study_car(
        notice_dates,
        hfq_bars,
        index_bars,
        config,
        cutoff=config.cutoff,
        price_basis="HFQ",
    )

    eps_ttm = float(ttm["ttm_net_profit"]) / total_shares if ttm is not None else None
    price_basis_raw = snapshot.get("price_basis", "UNADJUSTED")
    price_basis = price_basis_raw if isinstance(price_basis_raw, str) else "UNADJUSTED"
    multiples = _multiples(entry, eps_ttm, price_basis=price_basis)
    growth_proxy = _historical_growth_interval(financials)

    branch_a: dict[str, Any] = branch_a_external_consensus()
    branch_b: dict[str, Any] = {
        "status": "COMPUTED" if sue["n_computed"] else "UNKNOWN",
        "ttm": ttm,
        "quarterly": series,
        "sue": sue,
        "car": car,
    }

    unknowns: list[str] = []
    if gaps:
        unknowns.append(f"检测到 {len(gaps)} 个 HFQ 日收益低于 -22%，可能为数据缺口")
    if not ttm:
        unknowns.append("TTM 归母净利润无法重建")

    branch_c: dict[str, Any]
    premises: dict[str, Any]
    if kind == "FINANCIAL":
        pb_raw = multiples.get("pb_model") or multiples.get("pb_snapshot")
        roe_raw = multiples.get("roe_latest")
        pb_value = float(pb_raw) if pb_raw is not None else None
        current_roe_pct = float(roe_raw) if roe_raw is not None else None
        if pb_value is None or current_roe_pct is None:
            branch_c = {
                "status": "NOT_TESTABLE",
                "model": "PB_ROE_REVERSE",
                "guard": "DCF_NOT_APPLICABLE_FINANCIAL",
                "reason": "MISSING_PB_OR_ROE",
            }
            premises = {
                "model": "PB_ROE_REVERSE",
                "status": "NOT_TESTABLE",
                "reason": "MISSING_PB_OR_ROE",
                "guard": "DCF_NOT_APPLICABLE_FINANCIAL",
                "falsifiers": ["缺少 PB 或 ROE，无法形成可检验前提"],
                "unknowns": ["PB 与 ROE 均未就绪"],
            }
        else:
            pb_cfg = config.pb_roe
            roe_band = _as_float_pair(pb_cfg["plausible_roe_band"])
            if roe_band is None:
                raise InputContractError("plausible_roe_band must contain two numbers")
            primary_raw = pb_cfg["primary"]
            primary: dict[str, float] = {
                str(key): float(value) for key, value in primary_raw.items()
            }
            analysis = pb_roe_analysis(
                pb_value,
                current_roe_pct / 100.0,
                k_grid=[float(item) for item in pb_cfg["k_grid"]],
                g_grid=[float(item) for item in pb_cfg["g_grid"]],
                roe_band=(roe_band[0], roe_band[1]),
                primary=primary,
                rel_tol=float(config.guards["pb_rel_tol"]),
            )
            branch_c = {
                "model": "PB_ROE_REVERSE",
                "guard": "DCF_NOT_APPLICABLE_FINANCIAL",
                "dcf_status": "NOT_APPLICABLE",
                "dcf_reason": "FINANCIAL_FIRM_FCFE_NOT_APPLICABLE",
                "analysis": analysis,
                "status": analysis["status"],
            }
            premises = {
                "model": "PB_ROE_REVERSE",
                "guard": "DCF_NOT_APPLICABLE_FINANCIAL",
                "current_pb": pb_value,
                "current_roe": current_roe_pct / 100.0,
                "assumptions": {
                    "k_grid": pb_cfg["k_grid"],
                    "g_grid": pb_cfg["g_grid"],
                    "roe_band": pb_cfg["plausible_roe_band"],
                    "primary": pb_cfg["primary"],
                },
                "implied_roe_range": analysis.get("implied_roe_range"),
                "neutral_implied_roe": analysis.get("neutral", {}).get("implied_roe"),
                "implied_k_for_current_roe": analysis.get("implied_k_for_current_roe"),
                "falsifiers": [
                    "若未来两个财年加权 ROE 持续低于中性隐含 ROE，则“PB<1 只是风险溢价”解释减弱",
                    "若净息差与不良率显著恶化，当前 ROE 不可持续，需重算隐含 ROE",
                ],
                "unknowns": ["可持续 ROE、长期 g 与股权成本均未校准"],
            }
    else:
        price_raw = multiples.get("price_unadjusted")
        price = float(price_raw) if price_raw is not None else None
        ts = config.two_stage
        k_grid_values = [float(item) for item in ts["k_grid"]]
        g5_grid_values = [float(item) for item in ts["g5_grid"]]
        if eps_ttm is None or eps_ttm <= 0 or price is None:
            branch_c = {
                "model": "TWO_STAGE_EPS_FCFE",
                "status": "NOT_APPLICABLE",
                "reason": "NON_POSITIVE_EPS_OR_NO_PRICE",
                "guard": None,
            }
            premises = {
                "model": "TWO_STAGE_EPS_FCFE",
                "status": "NOT_APPLICABLE",
                "reason": "NON_POSITIVE_EPS_OR_NO_PRICE",
                "falsifiers": ["EPS 非正或缺少价格，无法检验当前价格隐含增长"],
                "unknowns": ["缺少有效 EPS 或价格"],
            }
        else:
            primary_raw = ts["primary"]
            primary = {str(key): float(value) for key, value in primary_raw.items()}
            g_term = float(primary["g_term"])
            conversion = float(primary["conversion"])
            years = int(ts["horizon_years"])
            grid = reverse_two_stage_grid(
                eps_ttm,
                price,
                k_grid=k_grid_values,
                g5_grid=g5_grid_values,
                g_term=g_term,
                conversion=conversion,
                years=years,
                rel_tol=float(ts["rel_tol"]),
            )
            scenario_payload: dict[str, dict[str, Any]] = {}
            active_scenarios: Mapping[str, Any] = scenarios or config.scenarios
            solve_cap = float(ts.get("g5_max_solve", max(g5_grid_values)))
            growth_interval = _as_float_pair(growth_proxy.get("interval"))
            for name in ("pessimistic", "neutral", "optimistic"):
                params = active_scenarios[name]
                scenario_k = float(params["k"])
                scenario_conversion = float(params["conversion"])
                scenario_g_term = float(params["g_term"])
                solved = solve_implied_growth(
                    eps_ttm,
                    price,
                    k=scenario_k,
                    g_term=scenario_g_term,
                    conversion=scenario_conversion,
                    years=years,
                    g_min=min(g5_grid_values),
                    g_max=solve_cap,
                )
                value_at_proxy = None
                if growth_interval:
                    mid_growth = statistics.fmean(growth_interval)
                    value_at_proxy = two_stage_value_per_share(
                        eps_ttm,
                        mid_growth,
                        scenario_k,
                        scenario_g_term,
                        scenario_conversion,
                        years,
                    )
                scenario_payload[name] = {
                    "params": {
                        "k": scenario_k,
                        "conversion": scenario_conversion,
                        "g_term": scenario_g_term,
                    },
                    "implied_g5": solved.get("implied_g5"),
                    "solve_status": solved["status"],
                    "value_at_historical_growth": value_at_proxy,
                    "value_ratio_at_historical_growth": (
                        value_at_proxy / price if value_at_proxy else None
                    ),
                }
            implied_range = _as_float_pair(grid.get("implied_g5_range"))
            independent = growth_interval
            neutral_g_raw = scenario_payload["neutral"]["implied_g5"]
            neutral_g = float(neutral_g_raw) if neutral_g_raw is not None else None
            overlap: bool | None = None
            if implied_range and independent:
                overlap = not (
                    independent[1] < implied_range[0] or independent[0] > implied_range[1]
                )
            conditional_comparison: dict[str, Any] | None = None
            if neutral_g is not None and independent:
                if neutral_g < independent[0]:
                    stance = "BELOW_HISTORICAL_BAND"
                elif neutral_g > independent[1]:
                    stance = "ABOVE_HISTORICAL_BAND"
                else:
                    stance = "WITHIN_HISTORICAL_BAND"
                conditional_comparison = {
                    "conditional_on": {
                        "k": float(active_scenarios["neutral"]["k"]),
                        "conversion": float(active_scenarios["neutral"]["conversion"]),
                        "g_term": float(active_scenarios["neutral"]["g_term"]),
                    },
                    "implied_g5": neutral_g,
                    "historical_band": independent,
                    "stance": stance,
                    "note": (
                        "conditional on the neutral discount rate; not a mispricing conclusion"
                    ),
                }
            overlap_status = (
                "OVERLAPPING_INCONCLUSIVE"
                if overlap
                else "DIVERGENT_NOT_MISPRICING_PROOF"
                if overlap is False
                else "UNKNOWN"
            )
            branch_c = {
                "model": "TWO_STAGE_EPS_FCFE",
                "status": grid["status"],
                "reason": grid.get("reason"),
                "guard": None,
                "grid": grid,
                "scenarios": scenario_payload,
                "implied_g5_range": implied_range,
                "implied_k_range": grid.get("implied_k_range"),
                "neutral_g5_point": neutral_g,
                "conditional_comparison": conditional_comparison,
                "band_monotone": grid.get("monotone"),
                "n_feasible_k": grid.get("n_feasible_k"),
                "independent_growth_interval": independent,
                "overlap_status": overlap_status,
            }
            premises = {
                "model": "TWO_STAGE_EPS_FCFE",
                "base_eps_ttm": eps_ttm,
                "price_unadjusted": price,
                "pe_ttm": multiples.get("pe_ttm_snapshot"),
                "horizon_years": years,
                "assumptions": {
                    "conversion": conversion,
                    "g_term": g_term,
                    "k_grid": ts["k_grid"],
                    "g5_grid": ts["g5_grid"],
                    "rel_tol": float(ts["rel_tol"]),
                },
                "scenarios": scenario_payload,
                "implied_g5_band": implied_range,
                "neutral_g5_point": neutral_g,
                "conditional_comparison": conditional_comparison,
                "independent_growth_interval": independent,
                "independent_growth_basis": growth_proxy.get("status"),
                "independent_growth_cagr": growth_proxy.get("cagr"),
                "overlap_status": overlap_status,
                "falsifiers": [
                    "若未来 5 年实际归母净利润 CAGR 低于隐含区间下沿，则当前价格隐含增长未兑现",
                    "若现金流转换率显著低于假设，则同样的利润增速不足以支撑当前估值",
                    "若贴现率因风险溢价上升而高于网格上沿，则可行带整体失效",
                ],
                "unknowns": [
                    "现金流转换率未校准",
                    "永续增速未校准",
                    "历史增速只是独立参照，不是分析师预测",
                ],
            }

    return {
        "schema_id": SCHEMA_ID,
        "workbench_schema": WORKBENCH_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "formal_proof": False,
        "investment_value": "UNKNOWN",
        "calibration_status": CALIBRATION,
        "symbol": symbol,
        "name": entry.get("name"),
        "kind": kind,
        "sector": entry.get("sector"),
        "cutoff": config.cutoff.isoformat(),
        "multiples": multiples,
        "branch_a": branch_a,
        "branch_b": branch_b,
        "branch_c": branch_c,
        "valuation_premises": premises,
        "data_quality": {
            "hfq_gap_count": len(gaps),
            "hfq_bars": len(hfq_bars),
            "financial_rows": len(financials),
            "share_basis": "CURRENT_TOTAL_SHARES",
        },
        "unknowns": unknowns,
    }


def build_workbench(
    cache: Mapping[str, Any],
    config: WorkbenchConfig,
    *,
    scenarios: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build reports for all stocks in the provided cache."""

    index_raw = (cache.get("index") or {}).get("bars") or []
    index_bars: list[Mapping[str, Any]] = list(index_raw)
    reports: dict[str, dict[str, Any]] = {}
    pilot_raw = cache.get("pilot_stocks") or {}
    pilot_stocks: Mapping[str, Any] = pilot_raw if isinstance(pilot_raw, Mapping) else {}
    for symbol, entry_raw in pilot_stocks.items():
        if not isinstance(entry_raw, Mapping):
            continue
        enriched = dict(entry_raw)
        enriched["index_bars"] = index_bars
        try:
            reports[str(symbol)] = build_stock_report(
                enriched,
                config,
                scenarios=scenarios,
            )
        except InputContractError as exc:
            reports[str(symbol)] = {
                "schema_id": SCHEMA_ID,
                "status": "PROPOSED",
                "authority": False,
                "formal_proof": False,
                "investment_value": "UNKNOWN",
                "calibration_status": CALIBRATION,
                "symbol": symbol,
                "name": entry_raw.get("name"),
                "kind": entry_raw.get("kind"),
                "sector": entry_raw.get("sector"),
                "error": f"{type(exc).__name__}: {exc}",
            }
    return {
        "schema": WORKBENCH_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "formal_proof": False,
        "investment_value": "UNKNOWN",
        "calibration_status": CALIBRATION,
        "cutoff": config.cutoff.isoformat(),
        "generated_from_cache": cache.get("generated_at_local"),
        "n_stocks": len(reports),
        "stocks": reports,
        "branch_a_global": branch_a_external_consensus(),
        "unknowns": [
            "Branch A 无免费历史共识，恒为 NOT_TESTABLE",
            "两阶段反向估值与 PB-ROE 参数均未校准",
            "历史增速只是独立参照，不是分析师预测",
        ],
    }


def _band_svg(report: Mapping[str, Any]) -> str:
    branch_c_raw = report.get("branch_c")
    branch_c: Mapping[str, Any] = branch_c_raw if isinstance(branch_c_raw, Mapping) else {}
    financial = report.get("kind") == "FINANCIAL"
    if financial:
        analysis_raw = branch_c.get("analysis")
        analysis: Mapping[str, Any] = analysis_raw if isinstance(analysis_raw, Mapping) else {}
        band = _as_float_pair(analysis.get("implied_roe_range"))
        label = "隐含 ROE 区间"
    else:
        band = _as_float_pair(branch_c.get("implied_g5_range"))
        label = "隐含 5 年增速区间"
    if band is None:
        return (
            '<div class="muted">'
            + escape(f"{report.get('symbol', '')} {label}: 不可计算")
            + "</div>"
        )
    low_pct = band[0] * 100.0
    high_pct = band[1] * 100.0
    width = max(2.0, min(100.0, high_pct - low_pct))
    left = max(0.0, min(98.0, low_pct + 50.0))
    title = escape(f"{report.get('symbol', '')} {label}")
    return (
        f'<svg viewBox="0 0 360 64" role="img" aria-label="{title}">'
        f'<text x="4" y="15" font-size="11">{title}</text>'
        '<line x1="20" y1="38" x2="340" y2="38" stroke="#d1d5db"/>'
        f'<rect x="{left:.1f}" y="30" width="{width:.1f}" height="16" '
        'fill="#93c5fd"/>'
        f'<text x="20" y="58" font-size="10">{low_pct:.1f}%</text>'
        f'<text x="340" y="58" font-size="10" text-anchor="end">'
        f"{high_pct:.1f}%</text>"
        "</svg>"
    )


def render_workbench_html(payload: Mapping[str, Any]) -> str:
    """Render a self-contained offline HTML view for a workbench payload."""

    data_json = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    stocks_raw = payload.get("stocks")
    stocks: Mapping[str, Any] = stocks_raw if isinstance(stocks_raw, Mapping) else {}
    cards: list[str] = []
    bands: list[str] = []
    for symbol, report_raw in stocks.items():
        report: Mapping[str, Any] = report_raw if isinstance(report_raw, Mapping) else {}
        name = escape(str(report.get("name") or symbol))
        branch_c_raw = report.get("branch_c")
        branch_c: Mapping[str, Any] = branch_c_raw if isinstance(branch_c_raw, Mapping) else {}
        status = escape(str(branch_c.get("status", "UNKNOWN")))
        cards.append(
            "<article>"
            f"<h3>{name} <small>{escape(str(symbol))}</small></h3>"
            f"<p>Branch C: {status}</p>"
            "</article>"
        )
        bands.append(_band_svg(report))
    body = (
        "<!DOCTYPE html>"
        '<html lang="zh-CN"><head><meta charset="utf-8">'
        "<title>模块 3A 反向估值与预期差</title>"
        "<style>"
        "body{font-family:system-ui,sans-serif;margin:24px;color:#1f2328}"
        "article{border:1px solid #e5e7eb;border-radius:8px;padding:10px}"
        "section{margin:18px 0}"
        "</style></head><body>"
        "<h1>模块 3A：反向估值与预期差</h1>"
        "<p>status=PROPOSED · authority=false · formal_proof=false · "
        "investment_value=UNKNOWN · V1_CANDIDATE_UNCALIBRATED</p>"
        "<section><h2>Branch A 外部一致预期</h2>"
        "<p>无免费历史一致预期时恒为 NOT_TESTABLE。</p></section>"
        "<section><h2>Branch B 自身历史预期差</h2>"
        "<p>季节 SUE 与公告后 CAR。</p></section>"
        "<section><h2>Branch C 反向估值</h2>" + "".join(cards) + "</section>"
        "<section><h2>可行带</h2>" + "".join(bands) + "</section>"
        '<section><h2>三情景核心假设</h2><div id="scenarios"></div></section>'
        f'<script id="payload" type="application/json">{data_json}</script>'
        "<script>"
        "const DATA=JSON.parse(document.getElementById('payload').textContent);"
        "function renderBand(){return DATA.stocks||{};}"
        "function renderScenarioTable(){"
        "const el=document.getElementById('scenarios');if(!el)return;"
        "el.textContent=Object.keys(DATA.stocks||{}).join(', ');return DATA.stocks||{};}"
        "renderBand();renderScenarioTable();"
        "</script></body></html>"
    )
    return body
