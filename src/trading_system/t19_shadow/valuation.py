"""Deterministic multi-scenario valuation and PIT historical price context for T19."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from fractions import Fraction
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from trading_system.de.market_feed.tencent_adapter import TencentDailyAdapter
from trading_system.de.market_feed_contracts import FeedDailyBar
from trading_system.t19_shadow.contracts import Gate1EvidencePayload

_TWO_PLACES = Decimal("0.01")
_HISTORY_LOOKBACK_CALENDAR_DAYS = 400
_HISTORY_WINDOW_DAYS = 252
_ANNUALIZATION_FACTORS: dict[str, Fraction] = {
    "Q1": Fraction(4, 1),
    "Q2": Fraction(2, 1),
    "H1": Fraction(2, 1),
    "Q3": Fraction(4, 3),
    "Q4": Fraction(1, 1),
    "FY": Fraction(1, 1),
}
_ANNUALIZATION_DISPLAY: dict[str, str] = {
    "Q1": "4",
    "Q2": "2",
    "H1": "2",
    "Q3": "1.3333",
    "Q4": "1",
    "FY": "1",
}


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ValuationPolicyAnchors(_FrozenModel):
    """Caller-overridable valuation policy anchors with conservative A-share defaults."""

    bear_pe: Decimal = Decimal("12.0")
    base_pe: Decimal = Decimal("16.0")
    bull_pe: Decimal = Decimal("22.0")
    bear_pb: Decimal = Decimal("1.5")
    base_pb: Decimal = Decimal("2.2")
    bull_pb: Decimal = Decimal("3.0")
    pe_weight: Decimal = Decimal("0.60")
    pb_weight: Decimal = Decimal("0.40")
    undervalued_margin_pct: Decimal = Decimal("15.00")
    expensive_premium_pct: Decimal = Decimal("15.00")

    @field_validator(
        "bear_pe",
        "base_pe",
        "bull_pe",
        "bear_pb",
        "base_pb",
        "bull_pb",
        "pe_weight",
        "pb_weight",
        "undervalued_margin_pct",
        "expensive_premium_pct",
        mode="before",
    )
    @classmethod
    def _reject_inexact(cls, value: object) -> object:
        if isinstance(value, (bool, float)):
            raise ValueError("Exact Decimal or numeric string required; float/bool not allowed")
        return value

    @model_validator(mode="after")
    def _validate_financial_bounds(self) -> ValuationPolicyAnchors:
        all_fields = (
            ("bear_pe", self.bear_pe),
            ("base_pe", self.base_pe),
            ("bull_pe", self.bull_pe),
            ("bear_pb", self.bear_pb),
            ("base_pb", self.base_pb),
            ("bull_pb", self.bull_pb),
            ("pe_weight", self.pe_weight),
            ("pb_weight", self.pb_weight),
            ("undervalued_margin_pct", self.undervalued_margin_pct),
            ("expensive_premium_pct", self.expensive_premium_pct),
        )
        for name, val in all_fields:
            if not val.is_finite():
                raise ValueError(f"{name} must be finite")
        for name, val in all_fields[:6]:
            if val <= 0:
                raise ValueError(f"{name} must be positive")
        if not (self.bear_pe <= self.base_pe <= self.bull_pe):
            raise ValueError("PE anchors must satisfy bear_pe <= base_pe <= bull_pe")
        if not (self.bear_pb <= self.base_pb <= self.bull_pb):
            raise ValueError("PB anchors must satisfy bear_pb <= base_pb <= bull_pb")
        if self.pe_weight < 0 or self.pb_weight < 0:
            raise ValueError("pe_weight and pb_weight must be non-negative")
        if self.pe_weight + self.pb_weight != Decimal("1"):
            raise ValueError("pe_weight + pb_weight must equal 1")
        if self.undervalued_margin_pct < 0 or self.expensive_premium_pct < 0:
            raise ValueError("undervalued_margin_pct and expensive_premium_pct must be >= 0")
        return self


class HistoricalPriceContext(_FrozenModel):
    bars_count: int
    lookback_start_date: str | None
    lookback_end_date: str | None
    high_52w_cny: str | None
    low_52w_cny: str | None
    price_percentile_52w: str | None
    drawdown_from_high_pct: str | None
    ma20_cny: str | None
    ma60_cny: str | None
    ma250_cny: str | None
    source: str
    pit_filtered_count: int


class ValuationMultiples(_FrozenModel):
    reference_price_cny: str
    report_period: str
    annualization_factor: str | None
    annualization_method: str
    implied_total_shares: str | None
    shares_derivation: str
    implied_market_cap_cny: str | None
    annualized_net_profit_cny: str | None
    reported_equity_cny: str | None
    bvps_cny: str | None
    estimated_annualized_pe: str | None
    reported_pb: str | None


class ValuationScenario(_FrozenModel):
    name: Literal["BEAR", "BASE", "BULL"]
    label: str
    target_pe: str
    target_pb: str
    implied_price_cny: str | None
    upside_pct: str | None
    margin_of_safety_pct: str | None
    basis: str


class MultiScenarioValuationPayload(_FrozenModel):
    schema_version: Literal["t19.valuation@1"] = "t19.valuation@1"
    symbol: str
    reference_price_cny: str
    price_date: str
    price_context: HistoricalPriceContext
    multiples: ValuationMultiples
    scenarios: tuple[ValuationScenario, ...]
    valuation_zone: Literal["UNDERVALUED", "FAIR", "EXPENSIVE", "INDETERMINATE"]
    safety_margin_vs_base_pct: str | None
    data_caveats: tuple[str, ...]


class _MetricColumns(NamedTuple):
    current: Decimal | None
    ytd: Decimal | None
    has_current_column: bool
    has_ytd_column: bool


def _parse_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or isinstance(value, float):
        return None
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, int):
        parsed = Decimal(value)
    elif isinstance(value, str):
        token = value.strip().replace(",", "").replace("，", "").replace(" ", "")
        if not token or token.upper() in {
            "—",
            "–",
            "--",
            "-",
            "不适用",
            "N/A",
            "NA",
            "NONE",
            "NULL",
        }:
            return None
        if token.endswith("%") or token.endswith("％"):
            return None
        if token.endswith("元/股"):
            token = token[:-3]
        elif token.endswith("元"):
            token = token[:-1]
        try:
            parsed = Decimal(token)
        except InvalidOperation:
            return None
    else:
        return None
    return parsed if parsed.is_finite() else None


def _extract_cell(cell: object) -> Decimal | None:
    if isinstance(cell, BaseModel):
        cell = cell.model_dump()
    if isinstance(cell, dict):
        state = cell.get("state")
        if isinstance(state, str) and state.strip().upper() not in {"", "VALUE"}:
            return None
        for field in ("value", "raw"):
            parsed = _parse_decimal(cell.get(field))
            if parsed is not None:
                return parsed
        return None
    return _parse_decimal(cell)


def _header_kind(header: str, *, is_balance: bool) -> Literal["current", "ytd"] | None:
    text = header.strip()
    lowered = text.casefold()
    if not text:
        return None
    if any(token in text for token in ("增减", "同比", "比上")) or any(
        token in lowered for token in ("yoy", "change", "growth")
    ):
        return None
    if (
        any(token in text for token in ("年初至", "累计"))
        or "ytd" in lowered
        or "year to date" in lowered
    ):
        return "ytd"
    if is_balance:
        if any(token in text for token in ("本报告期末", "期末")) or any(
            token in lowered for token in ("current", "period end")
        ):
            return "current"
        return None
    if any(token in text for token in ("本报告期", "本期")) or "current" in lowered:
        return "current"
    return None


def _metric_columns(metric: dict[str, Any], *, is_balance: bool) -> _MetricColumns:
    current: Decimal | None = None
    ytd: Decimal | None = None
    has_current = False
    has_ytd = False
    raw_headers = metric.get("column_headers")
    raw_cells = metric.get("cells")
    if (
        isinstance(raw_headers, (list, tuple))
        and isinstance(raw_cells, (list, tuple))
        and len(raw_headers) == len(raw_cells)
    ):
        for header, cell in zip(raw_headers, raw_cells, strict=True):
            kind = _header_kind(str(header), is_balance=is_balance)
            if kind == "ytd":
                has_ytd = True
                if ytd is None:
                    ytd = _extract_cell(cell)
            elif kind == "current":
                has_current = True
                if current is None:
                    current = _extract_cell(cell)

    explicit_current = metric.get("current")
    if explicit_current is not None:
        has_current = True
        parsed_current = _extract_cell(explicit_current)
        if current is None:
            current = parsed_current

    explicit_ytd = metric.get("ytd")
    if explicit_ytd is not None:
        has_ytd = True
        parsed_ytd = _extract_cell(explicit_ytd)
        if ytd is None:
            ytd = parsed_ytd

    return _MetricColumns(
        current=current,
        ytd=ytd,
        has_current_column=has_current,
        has_ytd_column=has_ytd,
    )


def _find_metric(metrics: dict[str, dict[str, Any]], keys: tuple[str, ...]) -> dict[str, Any]:
    for key in keys:
        metric = metrics.get(key)
        if isinstance(metric, dict):
            return metric
    folded = {
        str(key).casefold(): value for key, value in metrics.items() if isinstance(value, dict)
    }
    for key in keys:
        metric = folded.get(key.casefold())
        if metric is not None:
            return metric
    return {}


def _period_key(report_period: str) -> str | None:
    text = report_period.strip().upper()
    for token in ("Q1", "Q2", "Q3", "Q4", "H1", "FY"):
        if token in text:
            return token
    if any(token in report_period for token in ("半年", "中报")) or any(
        token in text for token in ("SEMI", "HALF")
    ):
        return "H1"
    if any(token in report_period for token in ("年度", "年报")) or "ANNUAL" in text:
        return "FY"
    for needle, token in (
        ("第一季度", "Q1"),
        ("一季报", "Q1"),
        ("第二季度", "Q2"),
        ("第三季度", "Q3"),
        ("三季报", "Q3"),
        ("第四季度", "Q4"),
    ):
        if needle in report_period:
            return token
    return None


def _select_flow_columns(
    period_key: str | None,
    profit_columns: _MetricColumns,
    eps_columns: _MetricColumns,
) -> tuple[Decimal | None, Decimal | None, Literal["current", "ytd"]]:
    if period_key == "Q1":
        if profit_columns.has_current_column or eps_columns.has_current_column:
            return profit_columns.current, eps_columns.current, "current"
        return profit_columns.ytd, eps_columns.ytd, "ytd"
    if period_key == "Q3":
        return profit_columns.ytd, eps_columns.ytd, "ytd"
    if period_key in {"Q2", "H1", "Q4", "FY"}:
        if profit_columns.has_ytd_column or eps_columns.has_ytd_column:
            return profit_columns.ytd, eps_columns.ytd, "ytd"
        return profit_columns.current, eps_columns.current, "current"
    if profit_columns.ytd is not None and eps_columns.ytd is not None:
        return profit_columns.ytd, eps_columns.ytd, "ytd"
    return profit_columns.current, eps_columns.current, "current"


def _format_fraction(value: Fraction, places: int = 2) -> str:
    quantum = Decimal(1).scaleb(-places)
    with localcontext() as context:
        context.prec = 60
        decimal_value = Decimal(value.numerator) / Decimal(value.denominator)
        return format(decimal_value.quantize(quantum, rounding=ROUND_HALF_UP), "f")


def _format_decimal(value: Decimal, places: int = 2) -> str:
    quantum = Decimal(1).scaleb(-places)
    with localcontext() as context:
        context.prec = 60
        return format(value.quantize(quantum, rounding=ROUND_HALF_UP), "f")


def _format_exact_decimal(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _pit_deduped_bars(
    bars: Sequence[FeedDailyBar], as_of_date: date
) -> tuple[list[FeedDailyBar], int]:
    filtered_count = 0
    by_date: dict[date, FeedDailyBar] = {}
    for bar in bars:
        if bar.trade_date > as_of_date:
            filtered_count += 1
            continue
        by_date[bar.trade_date] = bar
    return [by_date[day] for day in sorted(by_date)], filtered_count


def _moving_average(closes: Sequence[Decimal], period: int) -> Fraction | None:
    if len(closes) < period:
        return None
    window = closes[-period:]
    return sum((Fraction(value) for value in window), Fraction(0)) / period


def compute_historical_price_context(
    bars: Sequence[FeedDailyBar],
    reference_price: Decimal,
    as_of_date: date,
    source: str = "unknown",
) -> HistoricalPriceContext:
    """Compute PIT-filtered 52-week and moving-average context using exact arithmetic."""
    if not reference_price.is_finite() or reference_price <= 0:
        raise ValueError("reference_price must be a positive finite Decimal")

    eligible, pit_filtered_count = _pit_deduped_bars(bars, as_of_date)
    priced: list[tuple[date, Decimal, Decimal, Decimal]] = []
    for bar in eligible:
        close = bar.close
        if close is None or close <= 0:
            continue
        high = bar.high if bar.high is not None else close
        low = bar.low if bar.low is not None else close
        priced.append((bar.trade_date, close, high, low))

    window = priced[-_HISTORY_WINDOW_DAYS:]
    if not window:
        return HistoricalPriceContext(
            bars_count=0,
            lookback_start_date=None,
            lookback_end_date=None,
            high_52w_cny=None,
            low_52w_cny=None,
            price_percentile_52w=None,
            drawdown_from_high_pct=None,
            ma20_cny=None,
            ma60_cny=None,
            ma250_cny=None,
            source=source,
            pit_filtered_count=pit_filtered_count,
        )

    closes = [row[1] for row in window]
    cutoff_52w = as_of_date - timedelta(days=365)
    window_52w = [row for row in window if row[0] > cutoff_52w]
    reference_fraction = Fraction(reference_price)
    if window_52w:
        high_52w = max(row[2] for row in window_52w)
        low_52w = min(row[3] for row in window_52w)
        high_fraction = Fraction(high_52w)
        low_fraction = Fraction(low_52w)
        if high_fraction == low_fraction:
            if reference_fraction < low_fraction:
                percentile = Fraction(0)
            elif reference_fraction > high_fraction:
                percentile = Fraction(100)
            else:
                percentile = Fraction(50)
        else:
            percentile = (reference_fraction - low_fraction) / (high_fraction - low_fraction) * 100
            percentile = min(max(percentile, Fraction(0)), Fraction(100))
        drawdown = (reference_fraction - high_fraction) / high_fraction * 100
        high_52w_str: str | None = _format_decimal(high_52w)
        low_52w_str: str | None = _format_decimal(low_52w)
        percentile_str: str | None = _format_fraction(percentile)
        drawdown_str: str | None = _format_fraction(drawdown)
    else:
        high_52w_str = None
        low_52w_str = None
        percentile_str = None
        drawdown_str = None

    ma20 = _moving_average(closes, 20)
    ma60 = _moving_average(closes, 60)
    ma250 = _moving_average(closes, 250)

    return HistoricalPriceContext(
        bars_count=len(window),
        lookback_start_date=window[0][0].isoformat(),
        lookback_end_date=window[-1][0].isoformat(),
        high_52w_cny=high_52w_str,
        low_52w_cny=low_52w_str,
        price_percentile_52w=percentile_str,
        drawdown_from_high_pct=drawdown_str,
        ma20_cny=None if ma20 is None else _format_fraction(ma20),
        ma60_cny=None if ma60 is None else _format_fraction(ma60),
        ma250_cny=None if ma250 is None else _format_fraction(ma250),
        source=source,
        pit_filtered_count=pit_filtered_count,
    )


def _annualization_method(period_key: str | None) -> str:
    if period_key == "Q1":
        return "Q1：使用 current 归母净利润 × 4（精确 Fraction 4/1）"
    if period_key in {"Q2", "H1"}:
        return "H1/Q2：使用半年度累计归母净利润 × 2（精确 Fraction 2/1）"
    if period_key == "Q3":
        return "Q3：使用 ytd 累计归母净利润 × 4/3（精确 Fraction 4/3）"
    if period_key in {"Q4", "FY"}:
        return "FY/Q4：使用年度归母净利润 × 1（精确 Fraction 1/1）"
    return "报告期口径无法识别，未进行年化"


def _add_caveat(caveats: list[str], text: str) -> None:
    if text not in caveats:
        caveats.append(text)


def compute_multi_scenario_valuation(
    gate1: Gate1EvidencePayload,
    bars: Sequence[FeedDailyBar] = (),
    *,
    anchors: ValuationPolicyAnchors | None = None,
    history_source: str = "none",
) -> MultiScenarioValuationPayload:
    """Compute Bear/Base/Bull PE-PB valuation from Gate 1 evidence without IO."""
    policy = anchors or ValuationPolicyAnchors()
    reference_price = _parse_decimal(gate1.market_price.price_cny)
    if reference_price is None or reference_price <= 0:
        raise ValueError("gate1.market_price.price_cny must be a positive Decimal")
    try:
        as_of_date = date.fromisoformat(gate1.market_price.price_date)
    except ValueError as exc:
        raise ValueError("gate1.market_price.price_date must be an ISO date") from exc

    price_context = compute_historical_price_context(
        bars,
        reference_price,
        as_of_date,
        source=history_source,
    )

    period_key = _period_key(gate1.report_period)
    profit_metric = _find_metric(
        gate1.metrics,
        ("net_profit", "net_profit_attributable", "归属于上市公司股东的净利润"),
    )
    eps_metric = _find_metric(gate1.metrics, ("basic_eps", "eps", "基本每股收益"))
    equity_metric = _find_metric(
        gate1.metrics,
        ("equity", "equity_attributable", "parent_equity", "归属于上市公司股东的所有者权益"),
    )

    profit_columns = _metric_columns(profit_metric, is_balance=False)
    eps_columns = _metric_columns(eps_metric, is_balance=False)
    equity_columns = _metric_columns(equity_metric, is_balance=True)

    net_profit, eps, column_used = _select_flow_columns(
        period_key,
        profit_columns,
        eps_columns,
    )
    reported_equity = (
        equity_columns.current if equity_columns.current is not None else equity_columns.ytd
    )

    reference_fraction = Fraction(reference_price)
    net_profit_fraction = None if net_profit is None else Fraction(net_profit)
    eps_fraction = None if eps is None else Fraction(eps)
    equity_fraction = None if reported_equity is None else Fraction(reported_equity)

    shares_fraction: Fraction | None = None
    if net_profit_fraction is not None and eps_fraction is not None and eps_fraction != 0:
        candidate_shares = net_profit_fraction / eps_fraction
        if candidate_shares > 0:
            shares_fraction = candidate_shares

    if shares_fraction is not None:
        shares_derivation = (
            f"implied_total_shares = {column_used} 归母净利润 / "
            f"{column_used} 基本每股收益（精确有理数推导）"
        )
    elif net_profit is None or eps is None:
        shares_derivation = "缺少归母净利润或基本每股收益，无法反推总股本"
    elif eps == 0:
        shares_derivation = "基本每股收益为 0，无法反推总股本"
    else:
        shares_derivation = "归母净利润与基本每股收益符号不一致或比值非正，无法反推总股本"

    annualization_fraction = _ANNUALIZATION_FACTORS.get(period_key or "")
    annualized_net_profit_fraction = (
        None
        if net_profit_fraction is None or annualization_fraction is None
        else net_profit_fraction * annualization_fraction
    )
    market_cap_fraction = None if shares_fraction is None else shares_fraction * reference_fraction
    bvps_fraction = (
        None
        if shares_fraction is None or equity_fraction is None or equity_fraction <= 0
        else equity_fraction / shares_fraction
    )
    annualized_eps_fraction = (
        None
        if annualized_net_profit_fraction is None or shares_fraction is None
        else annualized_net_profit_fraction / shares_fraction
    )
    estimated_pe_fraction = (
        None
        if market_cap_fraction is None
        or annualized_net_profit_fraction is None
        or annualized_net_profit_fraction <= 0
        else market_cap_fraction / annualized_net_profit_fraction
    )
    reported_pb_fraction = (
        None
        if market_cap_fraction is None or equity_fraction is None or equity_fraction <= 0
        else market_cap_fraction / equity_fraction
    )

    multiples = ValuationMultiples(
        reference_price_cny=_format_exact_decimal(reference_price),
        report_period=gate1.report_period,
        annualization_factor=None if period_key is None else _ANNUALIZATION_DISPLAY[period_key],
        annualization_method=_annualization_method(period_key),
        implied_total_shares=(
            None if shares_fraction is None else _format_fraction(shares_fraction)
        ),
        shares_derivation=shares_derivation,
        implied_market_cap_cny=(
            None if market_cap_fraction is None else _format_fraction(market_cap_fraction)
        ),
        annualized_net_profit_cny=(
            None
            if annualized_net_profit_fraction is None
            else _format_fraction(annualized_net_profit_fraction)
        ),
        reported_equity_cny=(None if reported_equity is None else _format_decimal(reported_equity)),
        bvps_cny=None if bvps_fraction is None else _format_fraction(bvps_fraction),
        estimated_annualized_pe=(
            None if estimated_pe_fraction is None else _format_fraction(estimated_pe_fraction)
        ),
        reported_pb=(
            None if reported_pb_fraction is None else _format_fraction(reported_pb_fraction)
        ),
    )

    pe_component_available = annualized_eps_fraction is not None and annualized_eps_fraction > 0
    pb_component_available = bvps_fraction is not None and bvps_fraction > 0
    pe_weight = Fraction(policy.pe_weight)
    pb_weight = Fraction(policy.pb_weight)

    scenarios: list[ValuationScenario] = []
    base_implied: Fraction | None = None
    base_upside: Fraction | None = None
    base_margin: Fraction | None = None

    scenario_specs = (
        ("BEAR", "悲观情景", policy.bear_pe, policy.bear_pb),
        ("BASE", "基准情景", policy.base_pe, policy.base_pb),
        ("BULL", "乐观情景", policy.bull_pe, policy.bull_pb),
    )
    for name, label, target_pe, target_pb in scenario_specs:
        pe_implied = (
            annualized_eps_fraction * Fraction(target_pe)
            if annualized_eps_fraction is not None and annualized_eps_fraction > 0
            else None
        )
        pb_implied = (
            bvps_fraction * Fraction(target_pb)
            if bvps_fraction is not None and bvps_fraction > 0
            else None
        )

        if pe_implied is not None and pb_implied is not None:
            implied = pe_weight * pe_implied + pb_weight * pb_implied
            basis = (
                f"PE×{_format_exact_decimal(target_pe)} 与 PB×{_format_exact_decimal(target_pb)} "
                f"按 pe_weight={_format_exact_decimal(policy.pe_weight)}、"
                f"pb_weight={_format_exact_decimal(policy.pb_weight)} 加权"
            )
        elif pb_implied is not None:
            implied = pb_implied
            basis = "PE 不可用，回退纯 PB 估值"
        elif pe_implied is not None:
            implied = pe_implied
            basis = "PB 不可用，回退纯 PE 估值"
        else:
            implied = None
            basis = "PE 与 PB 均不可用，无法估值"

        upside = (
            None if implied is None else (implied - reference_fraction) / reference_fraction * 100
        )
        margin = (
            None
            if implied is None or implied <= 0
            else (implied - reference_fraction) / implied * 100
        )

        if name == "BASE":
            base_implied = implied
            base_upside = upside
            base_margin = margin

        scenarios.append(
            ValuationScenario(
                name=name,
                label=label,
                target_pe=_format_exact_decimal(target_pe),
                target_pb=_format_exact_decimal(target_pb),
                implied_price_cny=None if implied is None else _format_fraction(implied),
                upside_pct=None if upside is None else _format_fraction(upside),
                margin_of_safety_pct=None if margin is None else _format_fraction(margin),
                basis=basis,
            )
        )

    if base_implied is None or base_margin is None or base_upside is None:
        valuation_zone: Literal["UNDERVALUED", "FAIR", "EXPENSIVE", "INDETERMINATE"] = (
            "INDETERMINATE"
        )
        safety_margin_vs_base_pct = None
    else:
        undervalued_threshold = Fraction(policy.undervalued_margin_pct)
        expensive_threshold = Fraction(policy.expensive_premium_pct)
        if base_margin >= undervalued_threshold:
            valuation_zone = "UNDERVALUED"
        elif base_upside <= -expensive_threshold:
            valuation_zone = "EXPENSIVE"
        else:
            valuation_zone = "FAIR"
        safety_margin_vs_base_pct = _format_fraction(base_margin)

    caveats: list[str] = []
    if period_key in {"Q1", "Q2", "H1", "Q3"}:
        _add_caveat(caveats, "季度年化未做季节性调整")
    if shares_fraction is not None:
        _add_caveat(caveats, "总股本由归母净利/基本每股收益反推")
    if gate1.unaudited:
        _add_caveat(caveats, "财报未经审计")
    if net_profit is None:
        _add_caveat(caveats, "缺少归母净利润")
    if eps is None:
        _add_caveat(caveats, "缺少基本每股收益")
    elif eps == 0:
        _add_caveat(caveats, "基本每股收益为 0，无法反推总股本")
    if shares_fraction is None and net_profit is not None and eps is not None and eps != 0:
        _add_caveat(caveats, "反推总股本非正，PE 与 PB 不可用")
    if period_key is None:
        _add_caveat(caveats, "报告期口径无法识别，未做年化")
    elif annualized_net_profit_fraction is None:
        _add_caveat(caveats, "缺少归母净利润，无法计算年化利润")

    if reported_equity is None:
        _add_caveat(caveats, "缺少归母权益，PB 不可用")
    elif reported_equity <= 0:
        _add_caveat(caveats, "归母权益非正，PB 不适用")
    elif shares_fraction is None:
        _add_caveat(caveats, "总股本无法反推，PB 不可用")

    if annualized_net_profit_fraction is not None and annualized_net_profit_fraction <= 0:
        _add_caveat(caveats, "归母净利润非正，PE 不适用，已回退纯 PB 估值")
    elif not pe_component_available:
        _add_caveat(caveats, "PE 不可用")

    if pb_component_available and not pe_component_available:
        if not any("回退" in caveat and "PB" in caveat for caveat in caveats):
            _add_caveat(caveats, "PE 不可用，情景估值已回退纯 PB")
    elif pe_component_available and not pb_component_available:
        _add_caveat(caveats, "PB 不可用，情景估值已回退纯 PE")
    elif not pe_component_available and not pb_component_available:
        _add_caveat(caveats, "PE 与 PB 均不可用，估值区间为 INDETERMINATE")

    if history_source.startswith("unavailable:"):
        _add_caveat(caveats, f"历史行情不可用（{history_source}），已降级为空价格上下文")
    elif price_context.bars_count == 0:
        _add_caveat(caveats, "无可用历史日线，52周价格位置与均线为空")
    elif price_context.bars_count < _HISTORY_WINDOW_DAYS:
        _add_caveat(caveats, "历史日线不足 252 个交易日，52周指标基于可得样本")

    return MultiScenarioValuationPayload(
        symbol=gate1.symbol,
        reference_price_cny=_format_exact_decimal(reference_price),
        price_date=gate1.market_price.price_date,
        price_context=price_context,
        multiples=multiples,
        scenarios=tuple(scenarios),
        valuation_zone=valuation_zone,
        safety_margin_vs_base_pct=safety_margin_vs_base_pct,
        data_caveats=tuple(caveats),
    )


def default_history_resolver(
    symbol: str,
    as_of_date: date,
    *,
    limit: int = 260,
) -> tuple[tuple[FeedDailyBar, ...], str]:
    """Fetch recent unadjusted daily bars with fail-open degradation for Gate 2."""
    if limit <= 0:
        return (), "invalid:limit"
    start_date = as_of_date - timedelta(days=_HISTORY_LOOKBACK_CALENDAR_DAYS)
    try:
        adapter = TencentDailyAdapter()
        fetched_bars, _raw_bytes = adapter.fetch_daily_bars(symbol, start_date, as_of_date)
    except Exception as exc:
        return (), f"unavailable:{type(exc).__name__}"

    eligible, _pit_filtered_count = _pit_deduped_bars(fetched_bars, as_of_date)
    if not eligible:
        return (), "unavailable:EmptyData"
    return tuple(eligible[-limit:]), "tencent_kline"
