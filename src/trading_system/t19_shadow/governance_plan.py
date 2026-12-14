"""T19 Formal Gate 3 V1 IPS governance, candidate comparison and tranche planning.

Pure deterministic Decimal-precision engine over explicit inputs:
- zero database, network, filesystem IO or global decimal-state mutation
- no dependency on D1 valuation module; valuation is an optional structured dict
- evaluates four IPS policy families: InvestmentScopePolicy,
  PortfolioConstraintPolicy, ApprovalPolicy and ExecutionPolicy
- human overrides are re-checked against every hard policy; invalid overrides
  produce overall_governance_outcome="REJECT" with explicit failing rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from trading_system.t19_shadow.contracts import Gate1EvidencePayload, Gate2ResearchPayload

GovernanceFamily = Literal[
    "InvestmentScopePolicy",
    "PortfolioConstraintPolicy",
    "ApprovalPolicy",
    "ExecutionPolicy",
]
TradeAction = Literal["BUY", "HOLD", "WATCH"]
CheckOutcome = Literal["PASS", "FAIL", "WARN"]
ConfidenceLevel = Literal["LOW", "MEDIUM", "HIGH"]

_TWO_PLACES = Decimal("0.01")
_HUNDRED = Decimal("100")
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_PLAN_HORIZON_DAYS = 30
_PLACEHOLDER_TEXTS = frozenset({"", "—", "–", "--", "-", "不适用"})


def _reject_inexact_decimal(value: object) -> object:
    if isinstance(value, (bool, float)):
        raise ValueError("Exact Decimal, int or numeric string required; float/bool not allowed")
    return value


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IPSGovernanceConfig(_Frozen):
    allowed_exchanges: tuple[str, ...] = ("SZ", "SH")
    forbid_st: bool = True
    min_price_cny: Decimal = Field(default=Decimal("2.00"), ge=Decimal("0"), allow_inf_nan=False)
    max_quote_age_days: int = Field(default=7, ge=0)
    max_single_position_pct: Decimal = Field(
        default=Decimal("15.00"), gt=Decimal("0"), le=Decimal("100"), allow_inf_nan=False
    )
    max_total_risk_asset_pct: Decimal = Field(
        default=Decimal("80.00"), gt=Decimal("0"), le=Decimal("100"), allow_inf_nan=False
    )
    min_cash_buffer_pct: Decimal = Field(
        default=Decimal("20.00"), ge=Decimal("0"), le=Decimal("100"), allow_inf_nan=False
    )
    require_citation_check_for_buy: bool = True
    forbid_buy_when_expensive: bool = True
    lot_size: Literal[100] = 100
    commission_rate: Decimal = Field(
        default=Decimal("0.00025"), ge=Decimal("0"), le=Decimal("1"), allow_inf_nan=False
    )
    min_commission_cny: Decimal = Field(
        default=Decimal("5.00"), ge=Decimal("0"), allow_inf_nan=False
    )
    sell_stamp_duty_rate: Decimal = Field(
        default=Decimal("0.0005"), ge=Decimal("0"), le=Decimal("1"), allow_inf_nan=False
    )

    @field_validator("allowed_exchanges", mode="before")
    @classmethod
    def _normalize_exchanges(cls, value: object) -> object:
        if isinstance(value, str):
            raise ValueError("allowed_exchanges must be an explicit tuple/list of exchange codes")
        if isinstance(value, (list, tuple)):
            normalized: list[str] = []
            for item in value:
                if not isinstance(item, str) or not item.strip():
                    raise ValueError("allowed_exchanges items must be nonblank strings")
                normalized.append(item.strip().upper())
            if not normalized:
                raise ValueError("allowed_exchanges must not be empty")
            return tuple(normalized)
        return value

    @field_validator(
        "min_price_cny",
        "max_single_position_pct",
        "max_total_risk_asset_pct",
        "min_cash_buffer_pct",
        "commission_rate",
        "min_commission_cny",
        "sell_stamp_duty_rate",
        mode="before",
    )
    @classmethod
    def _exact_decimals(cls, value: object) -> object:
        return _reject_inexact_decimal(value)


class PortfolioPositionContext(_Frozen):
    cash_cny: Decimal = Field(ge=Decimal("0"), allow_inf_nan=False)
    existing_shares: int = Field(default=0, ge=0)
    existing_avg_cost_cny: Decimal | None = Field(
        default=None, gt=Decimal("0"), allow_inf_nan=False
    )
    other_positions_value_cny: Decimal = Field(
        default=Decimal("0.00"), ge=Decimal("0"), allow_inf_nan=False
    )

    @field_validator(
        "cash_cny",
        "existing_avg_cost_cny",
        "other_positions_value_cny",
        mode="before",
    )
    @classmethod
    def _exact_decimals(cls, value: object) -> object:
        if value is None:
            return None
        return _reject_inexact_decimal(value)


class GovernanceFamilyCheck(_Frozen):
    family: GovernanceFamily
    rule_id: str = Field(min_length=1)
    outcome: CheckOutcome
    detail: str = Field(min_length=1)
    actual_value: str = Field(min_length=1)
    limit_value: str = Field(min_length=1)


class CandidateAlternative(_Frozen):
    action: TradeAction
    target_shares: int = Field(ge=0)
    estimated_notional_cny: str
    post_weight_pct: str
    selected: bool
    summary: str = Field(min_length=1)
    rejection_reason: str | None = None

    @model_validator(mode="after")
    def _non_buy_zero(self) -> Self:
        if self.action != "BUY" and self.target_shares != 0:
            raise ValueError("HOLD/WATCH alternatives must have zero target_shares")
        return self


class TrancheStep(_Frozen):
    tranche_no: int = Field(ge=1)
    label: str = Field(min_length=1)
    trigger_price_cny: str
    shares: int = Field(ge=0)
    estimated_notional_cny: str
    condition: str = Field(min_length=1)


class PriceZonePlan(_Frozen):
    reference_price_cny: str
    entry_zone_cny: str
    add_zone_cny: str
    trim_zone_cny: str
    review_stop_cny: str
    basis: str = Field(min_length=1)


class HumanOverrideRecord(_Frozen):
    applied: bool
    original_action: TradeAction
    original_shares: int
    final_action: TradeAction
    final_shares: int
    reason: str


class FormalGate3DecisionBundle(_Frozen):
    schema_version: Literal["t19.governance-plan@1"] = "t19.governance-plan@1"
    conviction: ConfidenceLevel
    confidence: ConfidenceLevel
    plan_expires_on: str
    selected_action: TradeAction
    target_shares: int = Field(ge=0)
    estimated_notional_cny: str
    estimated_commission_cny: str
    cash_after_estimate_cny: str
    total_equity_cny: str
    post_single_weight_pct: str
    post_total_risk_pct: str
    post_cash_buffer_pct: str
    overall_governance_outcome: Literal["PASS", "REJECT"]
    family_checks: tuple[GovernanceFamilyCheck, ...] = Field(min_length=1)
    alternatives: tuple[CandidateAlternative, ...] = Field(min_length=1)
    price_zones: PriceZonePlan
    tranches: tuple[TrancheStep, ...] = Field(min_length=1)
    invalidation_triggers: tuple[str, ...] = Field(min_length=2)
    key_unknowns: tuple[str, ...] = ()
    human_override: HumanOverrideRecord | None = None

    @field_validator("plan_expires_on")
    @classmethod
    def _iso_date(cls, value: str) -> str:
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("plan_expires_on must be ISO date YYYY-MM-DD") from exc
        return value

    @model_validator(mode="after")
    def _invariants(self) -> Self:
        if self.selected_action == "BUY" and self.target_shares <= 0:
            raise ValueError("BUY plan must have positive target_shares")
        if self.selected_action != "BUY" and self.target_shares != 0:
            raise ValueError("HOLD/WATCH plan must have zero target_shares")
        failed = [check for check in self.family_checks if check.outcome == "FAIL"]
        if self.overall_governance_outcome == "PASS" and failed:
            raise ValueError("PASS bundle cannot contain FAIL family checks")
        if self.overall_governance_outcome == "REJECT" and not failed:
            raise ValueError("REJECT bundle must contain at least one FAIL family check")
        selected = [alt for alt in self.alternatives if alt.selected]
        if len(selected) != 1:
            raise ValueError("Bundle must mark exactly one candidate alternative as selected")
        if selected[0].action != self.selected_action:
            raise ValueError("Selected alternative action must match bundle selected_action")
        if selected[0].target_shares != self.target_shares:
            raise ValueError("Selected alternative shares must match bundle target_shares")
        return self


@dataclass(frozen=True)
class _ZoneNumbers:
    reference: Decimal
    entry_low: Decimal
    entry_high: Decimal
    add_trigger: Decimal
    trim_trigger: Decimal
    review_stop: Decimal


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _fmt_money(value: Decimal) -> str:
    return str(_q2(value))


def _fmt_pct(value: Decimal) -> str:
    return str(_q2(value))


def _pct(numerator: Decimal, denominator: Decimal) -> Decimal:
    if denominator <= 0:
        return Decimal("0.00")
    return _q2((numerator / denominator) * _HUNDRED)


def _parse_decimal_text(raw: str, field_name: str) -> Decimal:
    text = raw.strip().replace(",", "").replace("元", "").replace("%", "").strip()
    if not text:
        raise ValueError(f"{field_name} must be non-empty decimal text")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{field_name} must be valid decimal text: {raw!r}") from exc
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite: {raw!r}")
    return value


def _parse_optional_decimal(raw: object) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        return None
    if isinstance(raw, str):
        text = raw.strip().replace(",", "").replace("元", "").replace("%", "").strip()
        if not text:
            return None
        try:
            value = Decimal(text)
        except InvalidOperation:
            return None
        return value if value.is_finite() else None
    return None


def _commission(notional: Decimal, config: IPSGovernanceConfig) -> Decimal:
    if notional <= 0:
        return Decimal("0.00")
    variable = _q2(notional * config.commission_rate)
    if variable >= config.min_commission_cny:
        return variable
    return _q2(config.min_commission_cny)


def _valuation_zone(valuation: dict[str, Any] | None) -> str | None:
    if not isinstance(valuation, dict):
        return None
    raw = valuation.get("valuation_zone")
    if raw is None:
        return None
    text = str(raw).strip().upper()
    return text or None


def _extract_implied_price(item: object) -> Decimal | None:
    raw: object
    if isinstance(item, dict):
        raw = item.get("implied_price_cny")
        if raw is None:
            raw = item.get("implied_price")
    else:
        raw = item
    parsed = _parse_optional_decimal(raw)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def _extract_scenario_prices(valuation: dict[str, Any] | None) -> dict[str, Decimal]:
    if not isinstance(valuation, dict):
        return {}
    raw = valuation.get("scenarios")
    prices: dict[str, Decimal] = {}
    if isinstance(raw, dict):
        for key, item in raw.items():
            name = str(key).strip().upper()
            if name not in {"BEAR", "BASE", "BULL"}:
                continue
            parsed = _extract_implied_price(item)
            if parsed is not None:
                prices[name] = parsed
    elif isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            name_raw = entry.get("name")
            if name_raw is None:
                name_raw = entry.get("scenario")
            if name_raw is None:
                name_raw = entry.get("scenario_name")
            if name_raw is None:
                continue
            name = str(name_raw).strip().upper()
            if name not in {"BEAR", "BASE", "BULL"}:
                continue
            parsed = _extract_implied_price(entry)
            if parsed is not None:
                prices[name] = parsed
    return prices


def _extract_cell_text(metric: dict[str, Any], key: str) -> str | None:
    raw_cell = metric.get(key)
    if raw_cell is None:
        return None
    candidate: str | None = None
    if isinstance(raw_cell, dict):
        value = raw_cell.get("value")
        if value is not None and str(value).strip():
            candidate = str(value).strip()
        else:
            raw = raw_cell.get("raw")
            if raw is not None and str(raw).strip():
                candidate = str(raw).strip()
    else:
        text = str(raw_cell).strip()
        candidate = text or None
    if candidate is None or candidate in _PLACEHOLDER_TEXTS:
        return "未披露"
    return candidate


def _metric_summary(
    metric: dict[str, Any], fallback_label: str
) -> tuple[str, str | None, str | None]:
    label_raw = metric.get("label")
    label = (
        str(label_raw).strip()
        if isinstance(label_raw, str) and label_raw.strip()
        else fallback_label
    )
    clean_label = label.replace("（元）", "").replace("(元)", "").strip()
    current = _extract_cell_text(metric, "current")
    current_yoy = _extract_cell_text(metric, "prior_or_yoy")
    ytd = _extract_cell_text(metric, "ytd")
    ytd_yoy = _extract_cell_text(metric, "ytd_yoy")
    if ytd and ytd != "未披露":
        desc = f"年初至报告期末 {ytd} 元"
        if ytd_yoy:
            suffix = "" if ytd_yoy.endswith("%") or ytd_yoy == "未披露" else "%"
            desc += f"（同比 {ytd_yoy}{suffix}）"
        return f"{clean_label}：{desc}", ytd, ytd_yoy
    if current and current != "未披露":
        desc = f"本报告期 {current} 元"
        if current_yoy:
            suffix = "" if current_yoy.endswith("%") or current_yoy == "未披露" else "%"
            desc += f"（同比 {current_yoy}{suffix}）"
        return f"{clean_label}：{desc}", current, current_yoy
    return "", None, None


def _yoy_threshold(yoy_text: str | None) -> str:
    parsed = _parse_optional_decimal(yoy_text)
    if parsed is not None and parsed < 0:
        return f"低于本报告期同比 {_fmt_money(parsed)}%（继续恶化）"
    return "低于 0%（由正转负）"


def _max_buy_shares(
    price: Decimal,
    cash: Decimal,
    existing_value: Decimal,
    other_value: Decimal,
    total_equity: Decimal,
    config: IPSGovernanceConfig,
) -> int:
    if price <= 0 or total_equity <= 0:
        return 0
    cap_single = total_equity * config.max_single_position_pct / _HUNDRED
    cap_risk = total_equity * config.max_total_risk_asset_pct / _HUNDRED
    cash_floor = total_equity * config.min_cash_buffer_pct / _HUNDRED
    upper_notional = min(
        cap_single - existing_value,
        cap_risk - other_value - existing_value,
        cash - cash_floor,
    )
    lot_cost = price * config.lot_size
    if upper_notional <= 0 or lot_cost <= 0:
        return 0
    lots = int(upper_notional // lot_cost)
    while lots > 0:
        shares = lots * config.lot_size
        notional = _q2(price * shares)
        commission = _commission(notional, config)
        cash_after = cash - notional - commission
        post_equity = total_equity - commission
        if (
            post_equity > 0
            and (existing_value + notional) * _HUNDRED
            <= config.max_single_position_pct * post_equity
            and (other_value + existing_value + notional) * _HUNDRED
            <= config.max_total_risk_asset_pct * post_equity
            and cash_after * _HUNDRED >= config.min_cash_buffer_pct * post_equity
            and cash_after >= 0
        ):
            return shares
        lots -= 1
    return 0


def _check_scope_eligibility(
    gate1: Gate1EvidencePayload, config: IPSGovernanceConfig
) -> GovernanceFamilyCheck:
    symbol = gate1.symbol.strip()
    exchange = symbol.rsplit(".", 1)[1].upper() if "." in symbol else ""
    allowed = tuple(item.upper() for item in config.allowed_exchanges)
    exchange_ok = exchange in allowed
    security_name = gate1.security_name.strip()
    is_st = "ST" in security_name.upper()
    st_ok = (not config.forbid_st) or (not is_st)
    outcome: CheckOutcome = "PASS" if exchange_ok and st_ok else "FAIL"
    if outcome == "FAIL":
        problems: list[str] = []
        if not exchange_ok:
            problems.append(f"交易所 {exchange or 'UNKNOWN'} 不在白名单 {list(allowed)}")
        if not st_ok:
            problems.append(f"标的名称 {security_name!r} 触发 ST/*ST 排除")
        detail = "；".join(problems)
    else:
        detail = (
            f"交易所 {exchange} 与标的名称 {security_name!r} 符合 IPS 范围政策"
            f"（forbid_st={config.forbid_st}）"
        )
        if is_st and not config.forbid_st:
            detail += "；当前为 ST 风险警示股，但配置已关闭 ST 排除"
    return GovernanceFamilyCheck(
        family="InvestmentScopePolicy",
        rule_id="SCOPE_ELIGIBILITY",
        outcome=outcome,
        detail=detail,
        actual_value=(
            f"symbol={symbol}; exchange={exchange or 'UNKNOWN'}; security_name={security_name}"
        ),
        limit_value=f"exchange in {list(allowed)}; forbid_st={config.forbid_st}",
    )


def _check_scope_min_price(price: Decimal, config: IPSGovernanceConfig) -> GovernanceFamilyCheck:
    ok = price >= config.min_price_cny
    return GovernanceFamilyCheck(
        family="InvestmentScopePolicy",
        rule_id="SCOPE_MIN_PRICE",
        outcome="PASS" if ok else "FAIL",
        detail=(
            f"参考价 {_fmt_money(price)} 元 ≥ IPS 最低价 {_fmt_money(config.min_price_cny)} 元"
            if ok
            else (
                f"参考价 {_fmt_money(price)} 元低于 IPS 最低价 "
                f"{_fmt_money(config.min_price_cny)} 元"
            )
        ),
        actual_value=f"{_fmt_money(price)} CNY",
        limit_value=f">={_fmt_money(config.min_price_cny)} CNY",
    )


def _check_scope_quote_freshness(
    gate1: Gate1EvidencePayload, as_of: date, config: IPSGovernanceConfig
) -> GovernanceFamilyCheck:
    raw_date = gate1.market_price.price_date
    try:
        quote_date = date.fromisoformat(raw_date.strip())
    except ValueError:
        return GovernanceFamilyCheck(
            family="InvestmentScopePolicy",
            rule_id="SCOPE_QUOTE_FRESHNESS",
            outcome="FAIL",
            detail=f"行情日期 {raw_date!r} 不是合法 ISO 日期，无法验证报价新鲜度",
            actual_value=f"invalid:{raw_date}",
            limit_value=(
                f"ISO date within {config.max_quote_age_days} days of {as_of.isoformat()}"
            ),
        )
    age_days = (as_of - quote_date).days
    if age_days < 0:
        outcome: CheckOutcome = "FAIL"
        detail = (
            f"行情日期 {quote_date.isoformat()} 晚于评估日 {as_of.isoformat()}，"
            f"属于未来日期（age={age_days} 天）"
        )
    elif age_days > config.max_quote_age_days:
        outcome = "FAIL"
        detail = (
            f"行情日期 {quote_date.isoformat()} 距评估日 {as_of.isoformat()} 已 {age_days} 天，"
            f"超过最大允许 {config.max_quote_age_days} 天"
        )
    else:
        outcome = "PASS"
        detail = (
            f"行情日期 {quote_date.isoformat()} 距评估日 {as_of.isoformat()} 为 {age_days} 天，"
            f"在 {config.max_quote_age_days} 天新鲜度范围内"
        )
    return GovernanceFamilyCheck(
        family="InvestmentScopePolicy",
        rule_id="SCOPE_QUOTE_FRESHNESS",
        outcome=outcome,
        detail=detail,
        actual_value=f"{quote_date.isoformat()} (age={age_days}d)",
        limit_value=f"0<=age<={config.max_quote_age_days}d; as_of={as_of.isoformat()}",
    )


def _check_portfolio_single(
    existing_value: Decimal,
    trade_notional: Decimal,
    total_equity: Decimal,
    post_weight: Decimal,
    config: IPSGovernanceConfig,
) -> GovernanceFamilyCheck:
    if total_equity > 0:
        ok = (existing_value + trade_notional) * _HUNDRED <= (
            config.max_single_position_pct * total_equity
        )
    else:
        ok = existing_value + trade_notional <= 0
    return GovernanceFamilyCheck(
        family="PortfolioConstraintPolicy",
        rule_id="PORTFOLIO_SINGLE_POSITION_CAP",
        outcome="PASS" if ok else "FAIL",
        detail=(
            f"现有持仓市值 {_fmt_money(existing_value)} 元 + 新增成交额 "
            f"{_fmt_money(trade_notional)} 元 = 单标的暴露 "
            f"{_fmt_money(existing_value + trade_notional)} 元，占组合总权益 "
            f"{_fmt_money(total_equity)} 元的 {_fmt_pct(post_weight)}%"
        ),
        actual_value=f"{_fmt_pct(post_weight)}%",
        limit_value=f"<={_fmt_money(config.max_single_position_pct)}%",
    )


def _check_portfolio_total_risk(
    other_value: Decimal,
    existing_value: Decimal,
    trade_notional: Decimal,
    total_equity: Decimal,
    post_risk_pct: Decimal,
    config: IPSGovernanceConfig,
) -> GovernanceFamilyCheck:
    if total_equity > 0:
        ok = (other_value + existing_value + trade_notional) * _HUNDRED <= (
            config.max_total_risk_asset_pct * total_equity
        )
    else:
        ok = other_value + existing_value + trade_notional <= 0
    return GovernanceFamilyCheck(
        family="PortfolioConstraintPolicy",
        rule_id="PORTFOLIO_TOTAL_RISK_CAP",
        outcome="PASS" if ok else "FAIL",
        detail=(
            f"其他持仓 {_fmt_money(other_value)} 元 + 现有持仓 {_fmt_money(existing_value)} 元"
            f" + 新增成交额 {_fmt_money(trade_notional)} 元 = 风险资产 "
            f"{_fmt_money(other_value + existing_value + trade_notional)} 元，占组合总权益 "
            f"{_fmt_money(total_equity)} 元的 {_fmt_pct(post_risk_pct)}%"
        ),
        actual_value=f"{_fmt_pct(post_risk_pct)}%",
        limit_value=f"<={_fmt_money(config.max_total_risk_asset_pct)}%",
    )


def _check_portfolio_cash_buffer(
    cash_after: Decimal,
    total_equity: Decimal,
    post_buffer_pct: Decimal,
    config: IPSGovernanceConfig,
) -> GovernanceFamilyCheck:
    if total_equity > 0:
        ok = cash_after * _HUNDRED >= config.min_cash_buffer_pct * total_equity
        actual_value = f"{_fmt_pct(post_buffer_pct)}%"
        detail = (
            f"交易后估算现金 {_fmt_money(cash_after)} 元，占组合总权益 "
            f"{_fmt_money(total_equity)} 元的 {_fmt_pct(post_buffer_pct)}%，"
            f"最低要求 {_fmt_money(config.min_cash_buffer_pct)}%"
        )
    else:
        ok = cash_after >= 0
        actual_value = "N/A (total_equity=0.00)"
        detail = (
            "组合总权益为 0.00 元，无风险资产与可投资现金，现金缓冲比例不适用；按交易后现金非负校验"
        )
    return GovernanceFamilyCheck(
        family="PortfolioConstraintPolicy",
        rule_id="PORTFOLIO_CASH_BUFFER",
        outcome="PASS" if ok else "FAIL",
        detail=detail,
        actual_value=actual_value,
        limit_value=f">={_fmt_money(config.min_cash_buffer_pct)}%",
    )


def _check_approval_lock() -> GovernanceFamilyCheck:
    return GovernanceFamilyCheck(
        family="ApprovalPolicy",
        rule_id="APPROVAL_SHADOW_HUMAN_LOCK",
        outcome="PASS",
        detail="组合与执行模式强锁 SHADOW，审批路径强锁 HUMAN，禁止 LIVE 执行与自动下单。",
        actual_value="portfolio_mode=SHADOW; execution_mode=SHADOW; approval_path=HUMAN",
        limit_value="SHADOW + HUMAN (immutable)",
    )


def _check_approval_citation(
    gate2: Gate2ResearchPayload,
    final_action: TradeAction,
    override_requested: bool,
    auto_downgraded: bool,
    config: IPSGovernanceConfig,
) -> GovernanceFamilyCheck:
    warnings_text = "；".join(gate2.citation_warnings) if gate2.citation_warnings else "无额外警告"
    if final_action == "BUY":
        if not config.require_citation_check_for_buy:
            return GovernanceFamilyCheck(
                family="ApprovalPolicy",
                rule_id="APPROVAL_CITATION_CHECK",
                outcome="PASS",
                detail="配置已关闭买入前的引用核验强校验。",
                actual_value=f"citation_check_passed={gate2.citation_check_passed}; guard=disabled",
                limit_value="guard disabled",
            )
        if gate2.citation_check_passed:
            return GovernanceFamilyCheck(
                family="ApprovalPolicy",
                rule_id="APPROVAL_CITATION_CHECK",
                outcome="PASS",
                detail="Gate 2 引用核验通过，允许进入买入治理校验。",
                actual_value="citation_check_passed=True",
                limit_value="True for BUY",
            )
        return GovernanceFamilyCheck(
            family="ApprovalPolicy",
            rule_id="APPROVAL_CITATION_CHECK",
            outcome="FAIL",
            detail=f"Gate 2 引用核验未通过，禁止买入（含人工覆写买入）：{warnings_text}",
            actual_value="citation_check_passed=False",
            limit_value="True for BUY",
        )
    if auto_downgraded and not override_requested:
        return GovernanceFamilyCheck(
            family="ApprovalPolicy",
            rule_id="APPROVAL_CITATION_CHECK",
            outcome="WARN",
            detail=(
                f"Gate 2 引用核验未通过，未经人工覆写的 BUY 已自动降级为 WATCH：{warnings_text}"
            ),
            actual_value="citation_check_passed=False -> WATCH",
            limit_value="True for BUY",
        )
    return GovernanceFamilyCheck(
        family="ApprovalPolicy",
        rule_id="APPROVAL_CITATION_CHECK",
        outcome="PASS",
        detail="当前最终动作非 BUY，不触发买入引用核验规则。",
        actual_value=f"action={final_action}; citation_check_passed={gate2.citation_check_passed}",
        limit_value="True when action=BUY",
    )


def _check_approval_valuation(
    zone: str | None,
    final_action: TradeAction,
    override_requested: bool,
    auto_downgraded: bool,
    config: IPSGovernanceConfig,
) -> GovernanceFamilyCheck:
    zone_text = zone or "UNKNOWN"
    if not config.forbid_buy_when_expensive:
        return GovernanceFamilyCheck(
            family="ApprovalPolicy",
            rule_id="APPROVAL_VALUATION_EXPENSIVE",
            outcome="PASS",
            detail="配置已关闭 EXPENSIVE 估值区间禁止买入规则。",
            actual_value=f"valuation_zone={zone_text}; guard=disabled",
            limit_value="guard disabled",
        )
    if zone == "EXPENSIVE":
        if final_action == "BUY":
            if override_requested:
                return GovernanceFamilyCheck(
                    family="ApprovalPolicy",
                    rule_id="APPROVAL_VALUATION_EXPENSIVE",
                    outcome="WARN",
                    detail=(
                        "估值区间为 EXPENSIVE，但已启用人工作业覆写；"
                        "按人工最终动作继续执行其余硬风控校验。"
                    ),
                    actual_value="valuation_zone=EXPENSIVE (human override)",
                    limit_value="not EXPENSIVE unless human override",
                )
            return GovernanceFamilyCheck(
                family="ApprovalPolicy",
                rule_id="APPROVAL_VALUATION_EXPENSIVE",
                outcome="FAIL",
                detail="估值区间为 EXPENSIVE，禁止追高买入且未提供人工覆写。",
                actual_value="valuation_zone=EXPENSIVE",
                limit_value="not EXPENSIVE for BUY",
            )
        if auto_downgraded and not override_requested:
            return GovernanceFamilyCheck(
                family="ApprovalPolicy",
                rule_id="APPROVAL_VALUATION_EXPENSIVE",
                outcome="WARN",
                detail=(
                    "估值区间为 EXPENSIVE，未经人工覆写的推荐 BUY 已自动降级为 WATCH（禁止追高）。"
                ),
                actual_value="valuation_zone=EXPENSIVE -> WATCH",
                limit_value="not EXPENSIVE for BUY",
            )
        return GovernanceFamilyCheck(
            family="ApprovalPolicy",
            rule_id="APPROVAL_VALUATION_EXPENSIVE",
            outcome="PASS",
            detail="估值区间为 EXPENSIVE，但当前最终动作非 BUY，未触发禁止追高规则。",
            actual_value=f"valuation_zone=EXPENSIVE; action={final_action}",
            limit_value="no BUY at EXPENSIVE",
        )
    return GovernanceFamilyCheck(
        family="ApprovalPolicy",
        rule_id="APPROVAL_VALUATION_EXPENSIVE",
        outcome="PASS",
        detail=(
            f"估值区间为 {zone}，未触发 EXPENSIVE 禁止买入规则。"
            if zone
            else "未提供估值区间标记（valuation_zone），不触发 EXPENSIVE 禁止买入规则。"
        ),
        actual_value=f"valuation_zone={zone_text}",
        limit_value="!= EXPENSIVE when forbid_buy_when_expensive=True",
    )


def _check_execution(
    action: TradeAction,
    requested_shares: int,
    trade_shares: int,
    notional: Decimal,
    commission: Decimal,
    cash: Decimal,
    cash_after: Decimal,
    config: IPSGovernanceConfig,
    extra_detail: str = "",
) -> GovernanceFamilyCheck:
    lot = config.lot_size
    problems: list[str] = []
    if action == "BUY":
        if requested_shares <= 0:
            problems.append(f"BUY 必须为正值股数，实际 requested_shares={requested_shares}")
        elif requested_shares % lot != 0:
            problems.append(
                f"BUY 股数 {requested_shares} 不是 {lot} 股整手（余数 {requested_shares % lot} 股）"
            )
    elif requested_shares != 0:
        problems.append(f"{action} 动作必须为 0 股，实际 requested_shares={requested_shares}")
    if trade_shares > 0 and cash_after < 0:
        total_cost = notional + commission
        problems.append(
            f"现金不足：成交额 {_fmt_money(notional)} + 佣金 {_fmt_money(commission)} "
            f"= {_fmt_money(total_cost)} > 可用现金 {_fmt_money(cash)}"
            f"（缺口 {_fmt_money(-cash_after)} 元）"
        )
    t1_note = (
        f"A股 T+1：当日买入次日方可卖出（影子演练不实际成交）；"
        f"卖出印花税率 {config.sell_stamp_duty_rate}"
    )
    outcome: CheckOutcome = "FAIL" if problems else "PASS"
    if problems:
        detail = "；".join(problems) + f"；{t1_note}"
    elif action == "BUY":
        detail = (
            f"A股 {lot} 股整手校验通过（{requested_shares} 股）；现金覆盖："
            f"成交额 {_fmt_money(notional)} + 佣金 {_fmt_money(commission)} "
            f"≤ 可用现金 {_fmt_money(cash)}，交易后估算现金 {_fmt_money(cash_after)}；{t1_note}"
        )
    else:
        detail = f"非买入动作 {action}（0 股），无需现金覆盖；{t1_note}"
    if extra_detail:
        detail = f"{detail}；{extra_detail}"
    return GovernanceFamilyCheck(
        family="ExecutionPolicy",
        rule_id="EXECUTION_LOT_CASH_T1",
        outcome=outcome,
        detail=detail,
        actual_value=(
            f"action={action}; requested_shares={requested_shares}; "
            f"cash_after={_fmt_money(cash_after)}"
        ),
        limit_value=(f"BUY shares>0且为{lot}整数倍; HOLD/WATCH shares=0; cash_after>=0; T+1"),
    )


def _build_price_zones(
    price: Decimal,
    zone: str | None,
    scenarios: dict[str, Decimal],
) -> tuple[PriceZonePlan, _ZoneNumbers]:
    complete = all(name in scenarios for name in ("BEAR", "BASE", "BULL"))
    zone_suffix = f"；估值区间标记 {zone}" if zone else ""
    if complete:
        bear = scenarios["BEAR"]
        base = scenarios["BASE"]
        bull = scenarios["BULL"]
        entry_low = min(bear, base)
        entry_high = max(bear, base)
        review_stop = _q2(min(price, bear) * Decimal("0.92"))
        numbers = _ZoneNumbers(
            reference=price,
            entry_low=_q2(entry_low),
            entry_high=_q2(entry_high),
            add_trigger=_q2(bear),
            trim_trigger=_q2(bull),
            review_stop=review_stop,
        )
        plan = PriceZonePlan(
            reference_price_cny=_fmt_money(price),
            entry_zone_cny=f"{_fmt_money(entry_low)} ~ {_fmt_money(entry_high)}",
            add_zone_cny=f"≤ {_fmt_money(bear)}",
            trim_zone_cny=f"≥ {_fmt_money(bull)}",
            review_stop_cny=_fmt_money(review_stop),
            basis=(
                f"基于结构化估值情景 BEAR={_fmt_money(bear)}、BASE={_fmt_money(base)}、"
                f"BULL={_fmt_money(bull)} 元与参考价 {_fmt_money(price)} 元构建："
                "建仓区间取 BEAR–BASE，加仓区为回踩 BEAR 及以下，减仓区为 BULL 及以上，"
                f"复评止损为 min(参考价, BEAR)×0.92{zone_suffix}；仅用于影子演练复核。"
            ),
        )
        return plan, numbers

    missing = [name for name in ("BEAR", "BASE", "BULL") if name not in scenarios]
    partial_note = f"（结构化情景缺少 {', '.join(missing)}，已回退百分比构建）" if scenarios else ""
    entry_low = _q2(price * Decimal("0.95"))
    entry_high = _q2(price)
    add_low = _q2(price * Decimal("0.88"))
    add_high = _q2(price * Decimal("0.93"))
    trim_low = _q2(price * Decimal("1.10"))
    trim_high = _q2(price * Decimal("1.15"))
    review_stop = _q2(price * Decimal("0.92"))
    numbers = _ZoneNumbers(
        reference=price,
        entry_low=entry_low,
        entry_high=entry_high,
        add_trigger=add_low,
        trim_trigger=trim_low,
        review_stop=review_stop,
    )
    plan = PriceZonePlan(
        reference_price_cny=_fmt_money(price),
        entry_zone_cny=f"{_fmt_money(entry_low)} ~ {_fmt_money(entry_high)}",
        add_zone_cny=f"{_fmt_money(add_low)} ~ {_fmt_money(add_high)}",
        trim_zone_cny=f"{_fmt_money(trim_low)} ~ {_fmt_money(trim_high)}",
        review_stop_cny=_fmt_money(review_stop),
        basis=(
            f"未提供完整结构化估值情景（BEAR/BASE/BULL）{partial_note}，"
            f"基于参考价 {_fmt_money(price)} 元保守百分比构建：建仓 -5%~0%，"
            "加仓 -7%~-12%，减仓 +10%~+15%，复评止损 -8%"
            f"{zone_suffix}；仅用于影子演练复核。"
        ),
    )
    return plan, numbers


def _build_invalidation_triggers(
    gate1: Gate1EvidencePayload,
    review_stop_cny: str,
    as_of: date,
    config: IPSGovernanceConfig,
) -> tuple[str, ...]:
    triggers: list[str] = []
    name = gate1.security_name.strip() or gate1.symbol
    period = gate1.report_period
    symbol = gate1.symbol
    labels: dict[str, str] = {
        "net_profit": "归属于上市公司股东的净利润",
        "operating_cashflow": "经营活动产生的现金流量净额",
        "adjusted_profit": "扣除非经常性损益后的净利润",
        "revenue": "营业收入",
        "equity": "归属于上市公司股东的净资产",
        "total_assets": "总资产",
    }
    metric_keys = (
        "net_profit",
        "operating_cashflow",
        "adjusted_profit",
        "revenue",
        "equity",
        "total_assets",
    )
    for key in metric_keys:
        metric = gate1.metrics.get(key)
        if not isinstance(metric, dict):
            continue
        summary, latest_value, yoy_text = _metric_summary(metric, labels[key])
        if not summary or latest_value is None:
            continue
        label_raw = metric.get("label")
        label = (
            str(label_raw).strip()
            if isinstance(label_raw, str) and label_raw.strip()
            else labels[key]
        )
        label = label.replace("（元）", "").replace("(元)", "").strip()
        if key in {"total_assets", "equity"}:
            triggers.append(
                f"{name}（{symbol}）{period} {label}：本报告期末披露 {latest_value} 元；"
                f"若下一报告期末 {label} 较本报告期末下降超过 5% 或低于 {latest_value} 元，"
                "则资产负债表稳健性论点失效。"
            )
        else:
            threshold = _yoy_threshold(yoy_text)
            triggers.append(
                f"{name}（{symbol}）{period} {summary}；"
                f"若下一报告期同比增速{threshold}或绝对额低于 {latest_value} 元，"
                "则该核心财务指标论点失效。"
            )
        if len(triggers) >= 3:
            break
    if len(triggers) < 2:
        for key in sorted(gate1.metrics):
            if key in metric_keys:
                continue
            metric = gate1.metrics[key]
            if not isinstance(metric, dict):
                continue
            summary, latest_value, yoy_text = _metric_summary(metric, key)
            if not summary or latest_value is None:
                continue
            threshold = _yoy_threshold(yoy_text)
            triggers.append(
                f"{name}（{symbol}）{period} {summary}；"
                f"若下一报告期同比增速{threshold}或绝对额低于 {latest_value} 元，"
                f"则 {key} 相关论点失效。"
            )
            if len(triggers) >= 2:
                break
    audit_state = "未经审计" if gate1.unaudited else "已披露财务数据"
    audit_quote = gate1.unaudited_quote.strip()
    quote_note = f"（原文：{audit_quote}）" if audit_quote else ""
    triggers.append(
        f"{name}（{symbol}）{period} 证据完整性：当前为{audit_state}{quote_note}；"
        "若后续审计报告或更正公告下修本报告期核心财务指标超过 5%，或审计意见非标准无保留，"
        "则 Gate 1 证据失效并撤回本计划。"
    )
    triggers.append(
        f"{symbol} 价格与行情：若收盘价跌破复评止损线 {review_stop_cny} 元，"
        f"或行情日期相对评估日 {as_of.isoformat()} 超期超过 {config.max_quote_age_days} 天，"
        "则暂停执行并重新评估。"
    )
    unique: list[str] = []
    for trigger in triggers:
        if trigger not in unique:
            unique.append(trigger)
    return tuple(unique[:6])


def _build_tranches(
    action: TradeAction,
    shares: int,
    price: Decimal,
    zones: PriceZonePlan,
    numbers: _ZoneNumbers,
    downgrade_reasons: list[str],
    config: IPSGovernanceConfig,
) -> tuple[TrancheStep, ...]:
    lot = config.lot_size
    if action == "BUY" and shares >= 2 * lot:
        first = ((shares // 2) // lot) * lot
        if first < lot:
            first = lot
        remainder = shares - first
        if remainder > 0:
            return (
                TrancheStep(
                    tranche_no=1,
                    label="首仓建立（50% 向下取整百股）",
                    trigger_price_cny=_fmt_money(price),
                    shares=first,
                    estimated_notional_cny=_fmt_money(price * first),
                    condition=(
                        f"参考价 {_fmt_money(price)} 元附近或回落至建仓区间"
                        f"（{zones.entry_zone_cny}）时建立首仓 {first} 股；"
                        "须经人工 Gate 3 复核，影子演练不自动成交。"
                    ),
                ),
                TrancheStep(
                    tranche_no=2,
                    label="回踩确认加仓",
                    trigger_price_cny=_fmt_money(numbers.add_trigger),
                    shares=remainder,
                    estimated_notional_cny=_fmt_money(price * remainder),
                    condition=(
                        f"价格回踩至加仓区间（{zones.add_zone_cny}）且 Gate 1/2 证据未触发"
                        f"失效条件时加仓余量 {remainder} 股；"
                        "若未回踩或证据恶化则保留首仓并重新评估。"
                    ),
                ),
            )
    if action == "BUY" and shares > 0:
        return (
            TrancheStep(
                tranche_no=1,
                label="一次性建仓",
                trigger_price_cny=_fmt_money(price),
                shares=shares,
                estimated_notional_cny=_fmt_money(price * shares),
                condition=(
                    f"价格位于建仓区间（{zones.entry_zone_cny}）且人工 Gate 3 复核通过后，"
                    f"一次性建立 {shares} 股影子仓位。"
                ),
            ),
        )
    if action == "WATCH":
        watch_trigger = min(numbers.entry_low, price)
        base_condition = (
            f"当前 0 股观察；待价格回落至 {_fmt_money(watch_trigger)} 元附近或进入建仓区间"
            f"（{zones.entry_zone_cny}），且 Gate 1/2 证据与引用核验满足后重新生成 Gate 3 计划。"
        )
        condition = (
            f"{'；'.join(downgrade_reasons)}；{base_condition}"
            if downgrade_reasons
            else base_condition
        )
        return (
            TrancheStep(
                tranche_no=1,
                label="观察等待（0 股）",
                trigger_price_cny=_fmt_money(watch_trigger),
                shares=0,
                estimated_notional_cny="0.00",
                condition=condition,
            ),
        )
    return (
        TrancheStep(
            tranche_no=1,
            label="持有观察（0 股）",
            trigger_price_cny=_fmt_money(price),
            shares=0,
            estimated_notional_cny="0.00",
            condition=(
                f"当前动作 HOLD，输出 0 股不新增买入；若价格进入建仓区间"
                f"（{zones.entry_zone_cny}）且研究结论转为支持加仓，再重新评估。"
            ),
        ),
    )


def _build_bundle(
    gate1: Gate1EvidencePayload,
    gate2: Gate2ResearchPayload,
    portfolio: PortfolioPositionContext,
    *,
    valuation: dict[str, Any] | None,
    config: IPSGovernanceConfig,
    eval_date: date,
    override_action: TradeAction | None,
    override_shares: int | None,
    override_reason: str,
) -> FormalGate3DecisionBundle:
    if override_action is not None and override_action not in {"BUY", "HOLD", "WATCH"}:
        raise ValueError(f"Invalid override_action: {override_action!r}")

    price = _parse_decimal_text(gate1.market_price.price_cny, "gate1.market_price.price_cny")
    if price <= 0:
        raise ValueError("gate1.market_price.price_cny must be positive")

    cash = portfolio.cash_cny
    existing_value = _q2(price * portfolio.existing_shares)
    other_value = portfolio.other_positions_value_cny
    total_equity = cash + existing_value + other_value

    zone = _valuation_zone(valuation)
    scenarios = _extract_scenario_prices(valuation)
    citation_blocked = config.require_citation_check_for_buy and not gate2.citation_check_passed
    expensive_zone = zone == "EXPENSIVE"
    expensive_blocked = config.forbid_buy_when_expensive and expensive_zone

    auto_downgrade_reasons: list[str] = []
    original_action: TradeAction
    original_shares: int
    if gate2.suggested_action == "BUY":
        if citation_blocked:
            auto_downgrade_reasons.append("Gate 2 引用核验未通过（citation_check_passed=False）")
        if expensive_blocked:
            auto_downgrade_reasons.append("估值区间为 EXPENSIVE（禁止追高买入）")
        if auto_downgrade_reasons:
            original_action = "WATCH"
            original_shares = 0
        else:
            max_shares = _max_buy_shares(
                price, cash, existing_value, other_value, total_equity, config
            )
            if max_shares <= 0:
                original_action = "WATCH"
                original_shares = 0
                auto_downgrade_reasons.append(
                    "按 IPS 单标的/总风险/现金缓冲与 100 股整手约束计算，"
                    "剩余可买额度不足 1 手（100 股）"
                )
            else:
                original_action = "BUY"
                original_shares = max_shares
    else:
        original_action = gate2.suggested_action
        original_shares = 0

    override_requested = override_action is not None or override_shares is not None
    evaluation_action: TradeAction
    evaluation_shares: int
    human_override: HumanOverrideRecord | None
    if override_requested:
        clean_override_reason = override_reason.strip()
        if not clean_override_reason:
            raise ValueError("override_reason must be non-empty when applying a human override")
        evaluation_action = override_action if override_action is not None else original_action
        if override_shares is not None:
            evaluation_shares = override_shares
        elif evaluation_action == "BUY":
            evaluation_shares = _max_buy_shares(
                price, cash, existing_value, other_value, total_equity, config
            )
        else:
            evaluation_shares = 0
        human_override = HumanOverrideRecord(
            applied=True,
            original_action=original_action,
            original_shares=original_shares,
            final_action=evaluation_action,
            final_shares=evaluation_shares,
            reason=clean_override_reason,
        )
    else:
        evaluation_action = original_action
        evaluation_shares = original_shares
        human_override = None

    trade_shares = evaluation_shares if evaluation_action == "BUY" and evaluation_shares > 0 else 0
    notional = _q2(price * trade_shares)
    commission = _commission(notional, config) if trade_shares > 0 else Decimal("0.00")
    cash_after = cash - notional - commission
    post_total_equity = total_equity - commission
    post_single_weight = _pct(existing_value + notional, post_total_equity)
    post_total_risk = _pct(other_value + existing_value + notional, post_total_equity)
    post_cash_buffer = _pct(cash_after, post_total_equity)

    auto_citation_downgraded = (
        not override_requested and gate2.suggested_action == "BUY" and citation_blocked
    )
    auto_expensive_downgraded = (
        not override_requested and gate2.suggested_action == "BUY" and expensive_blocked
    )
    extra_execution_detail = ""
    if not override_requested and evaluation_action == "WATCH" and auto_downgrade_reasons:
        extra_execution_detail = "自动降级说明：" + "；".join(auto_downgrade_reasons)

    checks: list[GovernanceFamilyCheck] = [
        _check_scope_eligibility(gate1, config),
        _check_scope_min_price(price, config),
        _check_scope_quote_freshness(gate1, eval_date, config),
        _check_portfolio_single(
            existing_value, notional, post_total_equity, post_single_weight, config
        ),
        _check_portfolio_total_risk(
            other_value,
            existing_value,
            notional,
            post_total_equity,
            post_total_risk,
            config,
        ),
        _check_portfolio_cash_buffer(cash_after, post_total_equity, post_cash_buffer, config),
        _check_approval_lock(),
        _check_approval_citation(
            gate2,
            evaluation_action,
            override_requested,
            auto_citation_downgraded,
            config,
        ),
        _check_approval_valuation(
            zone,
            evaluation_action,
            override_requested,
            auto_expensive_downgraded,
            config,
        ),
        _check_execution(
            evaluation_action,
            evaluation_shares,
            trade_shares,
            notional,
            commission,
            cash,
            cash_after,
            config,
            extra_execution_detail,
        ),
    ]
    overall: Literal["PASS", "REJECT"] = (
        "REJECT" if any(check.outcome == "FAIL" for check in checks) else "PASS"
    )

    bundle_action: TradeAction = evaluation_action
    bundle_shares = evaluation_shares if evaluation_shares > 0 else 0
    if evaluation_action == "BUY" and evaluation_shares <= 0:
        bundle_action = "WATCH"
        bundle_shares = 0
    elif evaluation_action != "BUY":
        bundle_shares = 0

    zones, zone_numbers = _build_price_zones(price, zone, scenarios)
    tranche_downgrade_reasons = (
        auto_downgrade_reasons if not override_requested and bundle_action == "WATCH" else []
    )
    tranches = _build_tranches(
        bundle_action,
        bundle_shares,
        price,
        zones,
        zone_numbers,
        tranche_downgrade_reasons,
        config,
    )
    invalidation_triggers = _build_invalidation_triggers(
        gate1, zones.review_stop_cny, eval_date, config
    )

    unknowns: list[str] = []

    def add_unknown(text: str) -> None:
        cleaned = text.strip()
        if cleaned and cleaned not in unknowns:
            unknowns.append(cleaned)

    if gate1.unaudited:
        quote = gate1.unaudited_quote.strip()
        add_unknown(
            f"{gate1.report_period} 财务数据未经审计" + (f"（原文：{quote}）" if quote else "")
        )
    for warning in gate2.citation_warnings:
        add_unknown(f"引用核验警告：{warning}")
    for risk in gate2.risk_points:
        add_unknown(f"研究风险点：{risk}")
    if valuation is None:
        add_unknown("未提供结构化估值结果（valuation），估值区间未知，价格区间按现价百分比估算")
    elif not scenarios:
        add_unknown("估值结果未包含 BEAR/BASE/BULL 隐含价情景，价格区间按现价百分比估算")
    elif len(scenarios) < 3:
        missing_names = [name for name in ("BEAR", "BASE", "BULL") if name not in scenarios]
        add_unknown(f"估值情景不完整，缺少 {', '.join(missing_names)} 隐含价")
    if zone is None:
        add_unknown("估值区间标记（valuation_zone）未知")
    if portfolio.existing_shares > 0 and portfolio.existing_avg_cost_cny is None:
        add_unknown("现有持仓平均成本未知，未计算持仓盈亏")
    if override_requested:
        reason_text = override_reason.strip() or "未填写覆写理由"
        add_unknown(f"人工覆写记录：{reason_text}")
    if expensive_zone and override_requested and evaluation_action == "BUY":
        add_unknown("人工覆写允许在 EXPENSIVE 估值区间买入，估值回归风险由人工承担")

    confidence: ConfidenceLevel
    if not gate2.citation_check_passed:
        confidence = "LOW"
    elif gate1.unaudited or valuation is None or len(scenarios) < 3:
        confidence = "MEDIUM"
    else:
        confidence = "HIGH"
    conviction: ConfidenceLevel
    if gate2.stance == "CAUTIOUS" or zone == "EXPENSIVE":
        conviction = "LOW"
    elif gate2.stance == "BULLISH":
        conviction = "HIGH" if zone == "UNDERVALUED" else "MEDIUM"
    else:
        conviction = "MEDIUM"

    failed_checks = [check for check in checks if check.outcome == "FAIL"]
    failure_summary = "；".join(f"{check.rule_id}: {check.detail}" for check in failed_checks)
    optimistic_buy_shares = _max_buy_shares(
        price, cash, existing_value, other_value, total_equity, config
    )
    if bundle_action == "BUY":
        alt_buy_shares = bundle_shares
    elif override_requested and override_action == "BUY" and override_shares is not None:
        alt_buy_shares = max(override_shares, 0)
    else:
        alt_buy_shares = optimistic_buy_shares
    alt_buy_notional = _q2(price * alt_buy_shares)
    alt_buy_post_weight = _pct(existing_value + alt_buy_notional, total_equity)
    no_trade_post_weight = _pct(existing_value, total_equity)

    buy_selected = bundle_action == "BUY"
    buy_rejection: str | None = None
    if buy_selected:
        if overall == "REJECT":
            buy_rejection = f"治理硬校验未通过：{failure_summary}"
    else:
        reasons: list[str] = []
        if override_requested and override_action in {"HOLD", "WATCH"}:
            reasons.append(f"人工覆写选择 {override_action}")
        if gate2.suggested_action == "BUY":
            if auto_citation_downgraded:
                reasons.append("Gate 2 引用核验未通过，未覆写 BUY 自动降级为 WATCH")
            if auto_expensive_downgraded:
                reasons.append("估值处于 EXPENSIVE 区间，未覆写 BUY 自动降级为 WATCH")
            if optimistic_buy_shares == 0 and not override_requested:
                reasons.append(
                    "IPS 仓位/现金缓冲/整手约束下剩余额度不足 1 手（100 股），自动降级为 WATCH"
                )
        elif not override_requested:
            reasons.append(f"Gate 2 建议 {gate2.suggested_action}，未选择买入")
        if not reasons:
            reasons.append(f"治理决策选择 {bundle_action}，未采用买入候选")
        if overall == "REJECT":
            reasons.append(f"治理硬校验未通过：{failure_summary}")
        buy_rejection = "；".join(reasons)
    if alt_buy_shares > 0:
        if override_requested and override_action == "BUY":
            buy_summary = (
                f"人工覆写买入 {alt_buy_shares} 股，预计成交额 "
                f"{_fmt_money(alt_buy_notional)} 元，交易后单标的权重 "
                f"{_fmt_pct(alt_buy_post_weight)}%。"
            )
        else:
            buy_summary = (
                f"按 IPS 单标的/总风险/现金缓冲与 100 股整手约束，最多可新增买入 "
                f"{alt_buy_shares} 股，预计成交额 {_fmt_money(alt_buy_notional)} 元，"
                f"交易后单标的权重 {_fmt_pct(alt_buy_post_weight)}%。"
            )
    elif override_requested and override_action == "BUY":
        buy_summary = (
            "人工覆写请求的买入股数不构成有效的正值买入（0 股或负数），无法形成可执行买入候选。"
        )
    else:
        buy_summary = (
            "在现有持仓、总风险与现金缓冲约束下，剩余额度不足 1 手（100 股），无法形成买入候选。"
        )

    hold_selected = bundle_action == "HOLD"
    hold_rejection: str | None = None
    if hold_selected:
        if overall == "REJECT":
            hold_rejection = f"治理硬校验未通过：{failure_summary}"
    else:
        hold_rejection = f"当前治理计划选择 {bundle_action}，不采用单纯持有候选。"
    hold_summary = (
        f"维持现有 {portfolio.existing_shares} 股持仓不变，不新增买入，"
        f"交易后仓位权重 {_fmt_pct(no_trade_post_weight)}%。"
        if portfolio.existing_shares > 0
        else "维持零持仓不新增买入，保留现金等待更明确机会。"
    )

    watch_selected = bundle_action == "WATCH"
    watch_rejection: str | None = None
    if watch_selected:
        if overall == "REJECT":
            watch_rejection = f"治理硬校验未通过：{failure_summary}"
    else:
        watch_rejection = f"当前治理计划选择 {bundle_action}，无需仅观望。"
    if watch_selected and auto_downgrade_reasons and not override_requested:
        watch_summary = (
            "观望等待（0 股，自动降级）："
            + "；".join(auto_downgrade_reasons)
            + f"；待价格进入建仓区间 {zones.entry_zone_cny} 或条件满足后重评。"
        )
    else:
        watch_summary = (
            f"观望等待（0 股），不投入资金；待价格进入建仓区间 {zones.entry_zone_cny} "
            "或验证条件满足后重评。"
        )

    alternatives = (
        CandidateAlternative(
            action="BUY",
            target_shares=alt_buy_shares,
            estimated_notional_cny=_fmt_money(alt_buy_notional),
            post_weight_pct=_fmt_pct(alt_buy_post_weight),
            selected=buy_selected,
            summary=buy_summary,
            rejection_reason=buy_rejection,
        ),
        CandidateAlternative(
            action="HOLD",
            target_shares=0,
            estimated_notional_cny="0.00",
            post_weight_pct=_fmt_pct(no_trade_post_weight),
            selected=hold_selected,
            summary=hold_summary,
            rejection_reason=hold_rejection,
        ),
        CandidateAlternative(
            action="WATCH",
            target_shares=0,
            estimated_notional_cny="0.00",
            post_weight_pct=_fmt_pct(no_trade_post_weight),
            selected=watch_selected,
            summary=watch_summary,
            rejection_reason=watch_rejection,
        ),
    )

    plan_expires_on = (eval_date + timedelta(days=_PLAN_HORIZON_DAYS)).isoformat()
    return FormalGate3DecisionBundle(
        conviction=conviction,
        confidence=confidence,
        plan_expires_on=plan_expires_on,
        selected_action=bundle_action,
        target_shares=bundle_shares,
        estimated_notional_cny=_fmt_money(notional),
        estimated_commission_cny=_fmt_money(commission),
        cash_after_estimate_cny=_fmt_money(cash_after),
        total_equity_cny=_fmt_money(total_equity),
        post_single_weight_pct=_fmt_pct(post_single_weight),
        post_total_risk_pct=_fmt_pct(post_total_risk),
        post_cash_buffer_pct=_fmt_pct(post_cash_buffer),
        overall_governance_outcome=overall,
        family_checks=tuple(checks),
        alternatives=alternatives,
        price_zones=zones,
        tranches=tranches,
        invalidation_triggers=invalidation_triggers,
        key_unknowns=tuple(unknowns),
        human_override=human_override,
    )


def _shanghai_today() -> date:
    return datetime.now(UTC).astimezone(_SHANGHAI_TZ).date()


def build_formal_gate3_bundle(
    gate1: Gate1EvidencePayload,
    gate2: Gate2ResearchPayload,
    portfolio: PortfolioPositionContext,
    *,
    valuation: dict[str, Any] | None = None,
    config: IPSGovernanceConfig | None = None,
    as_of_date: date | None = None,
    override_action: Literal["BUY", "HOLD", "WATCH"] | None = None,
    override_shares: int | None = None,
    override_reason: str = "",
) -> FormalGate3DecisionBundle:
    """Build deterministic Formal Gate 3 governance, comparison and tranche bundle."""
    cfg = config or IPSGovernanceConfig()
    eval_date = as_of_date or _shanghai_today()
    with localcontext() as context:
        context.prec = 50
        return _build_bundle(
            gate1,
            gate2,
            portfolio,
            valuation=valuation,
            config=cfg,
            eval_date=eval_date,
            override_action=override_action,
            override_shares=override_shares,
            override_reason=override_reason,
        )


__all__ = [
    "CandidateAlternative",
    "FormalGate3DecisionBundle",
    "GovernanceFamilyCheck",
    "HumanOverrideRecord",
    "IPSGovernanceConfig",
    "PortfolioPositionContext",
    "PriceZonePlan",
    "TrancheStep",
    "build_formal_gate3_bundle",
]
