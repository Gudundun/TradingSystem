"""Deterministic financial normalization and rule-check engine (Mainline M2).

Ported from the IDEA-001 deterministic engine for the TradingSystem mainline.
Pure standard-library computation only: no network, no database, no filesystem
writes, no LLM calls, and no hard-coded "official investment rules". All
financial arithmetic uses :class:`decimal.Decimal`; floats are never accepted
for reported values.

Design sources (read-only):
  * ``01-IDEA-001-财报标准化分析.md`` (``001-spec@0.1``)
  * ``13-统一指标及数据字典.md`` (``idea.dictionary@0.2``)
  * ``14-工程对接契约与适配方案.md`` (``idea.integration-design@0.1``)
  * ``16-研究验收标准.md`` (``idea.validation-protocol@0.1``)

Status vocabulary is closed to the shared dictionary:
COMPUTED / MISSING / NOT_DISCLOSED / NOT_APPLICABLE / UNDEFINED / UNSUPPORTED /
CONFLICT / FAILED / HARD_FAIL / PASSED.

The module deliberately keeps "no value" distinguishable from zero. A blank
cell or a dash is never coerced to ``0``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

SCHEMA_ID = "idea.financial-extraction@0.1"
METHOD_VERSION = "idea001-engine@0.1"
ACCOUNTING_CHECKS_CONFIG_SCHEMA = "idea001.accounting-checks@0.1"

# --------------------------------------------------------------------------- #
# Status vocabulary
# --------------------------------------------------------------------------- #
OBSERVED = "OBSERVED"  # parsed raw disclosure, not yet normalized/verified
COMPUTED = "COMPUTED"
MISSING = "MISSING"
NOT_DISCLOSED = "NOT_DISCLOSED"
NOT_APPLICABLE = "NOT_APPLICABLE"
UNDEFINED = "UNDEFINED"
UNSUPPORTED = "UNSUPPORTED"
CONFLICT = "CONFLICT"
FAILED = "FAILED"
HARD_FAIL = "HARD_FAIL"
PASSED = "PASSED"

SCOPES = ("CONSOLIDATED", "PARENT")
STATEMENT_KINDS = ("BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW_STATEMENT")

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_ACCOUNTING_CHECKS_PATH = _CONFIG_DIR / "v1_accounting_checks.json"


# --------------------------------------------------------------------------- #
# Unit registry.  Scale converts the disclosed number to the base unit:
# money -> currency unit (CNY/USD), shares -> share, EPS -> currency/share,
# percent -> fraction.
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class UnitSpec:
    dimension: str
    scale: Decimal
    currency: str | None
    label: str


def _u(dimension: str, scale: str, currency: str | None, label: str) -> UnitSpec:
    return UnitSpec(dimension=dimension, scale=Decimal(scale), currency=currency, label=label)


UNITS: dict[str, UnitSpec] = {
    "元": _u("MONEY", "1", "CNY", "元"),
    "千元": _u("MONEY", "1000", "CNY", "千元"),
    "万元": _u("MONEY", "10000", "CNY", "万元"),
    "百万元": _u("MONEY", "1000000", "CNY", "百万元"),
    "亿元": _u("MONEY", "100000000", "CNY", "亿元"),
    "人民币元": _u("MONEY", "1", "CNY", "人民币元"),
    "美元": _u("MONEY", "1", "USD", "美元"),
    "千美元": _u("MONEY", "1000", "USD", "千美元"),
    "万美元": _u("MONEY", "10000", "USD", "万美元"),
    "亿美元": _u("MONEY", "100000000", "USD", "亿美元"),
    "股": _u("SHARES", "1", None, "股"),
    "千股": _u("SHARES", "1000", None, "千股"),
    "万股": _u("SHARES", "10000", None, "万股"),
    "元/股": _u("MONEY_PER_SHARE", "1", "CNY", "元/股"),
    "CNY/股": _u("MONEY_PER_SHARE", "1", "CNY", "CNY/股"),
    "CNY/share": _u("MONEY_PER_SHARE", "1", "CNY", "CNY/share"),
    "美元/股": _u("MONEY_PER_SHARE", "1", "USD", "美元/股"),
    "%": _u("PERCENT", "0.01", None, "%"),
}

# Blank and dash are missing, never zero.
_MISSING_TOKENS = {
    "",
    "-",
    "--",
    "—",
    "——",
    "–",
    "－",
    "−",
}
_NOT_DISCLOSED_TOKENS = {"未披露", "未提供", "未公布", "不披露", "null", "NULL", "None"}
_NOT_APPLICABLE_TOKENS = {"不适用", "N/A", "NA", "n/a", "not applicable"}

_NUMBER_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_PERIOD_RE = re.compile(r"^(\d{4})Q([1-4])$")
_FIELD_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-]*$")


# --------------------------------------------------------------------------- #
# Data objects
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FinancialCell:
    """One disclosed cell with its mandatory provenance envelope.

    ``value`` is the raw disclosed number (unscaled).  ``page``/``locator`` and
    ``unit_verified`` are enforced at normalization time; a cell that lacks
    them can never become a formal normalized value.
    """

    field_id: str
    raw_text: str
    value: Decimal | None
    unit: str
    unit_verified: bool
    period: str
    scope: str
    restatement_version: str
    disclosed_at: str
    page: int | None
    locator: str
    status: str
    reasons: tuple[str, ...] = ()
    decimals: int | None = None
    percent: bool = False


@dataclass(frozen=True)
class NormalizedValue:
    field_id: str
    raw_text: str
    value: Decimal | None
    dimension: str | None
    currency: str | None
    unit: str
    scale: Decimal | None
    period: str
    scope: str
    restatement_version: str
    disclosed_at: str
    page: int | None
    locator: str
    status: str
    reasons: tuple[str, ...] = ()
    rounding_increment: Decimal | None = None
    unit_verified: bool = False


@dataclass(frozen=True)
class RatioResult:
    metric: str
    value: Decimal | None
    status: str
    reasons: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class BalanceCheck:
    residual: Decimal | None
    tolerance: Decimal | None
    status: str
    reasons: tuple[str, ...] = ()
    components: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProvenanceResult:
    status: str
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvaluationRecord:
    """Gold or predicted record for the offline three-method evaluator."""

    record_id: str
    field_id: str
    value: Decimal | None
    dimension: str
    period: str
    scope: str
    restatement_version: str
    page: int | None
    locator: str
    unit_verified: bool
    raw_text: str = ""


@dataclass(frozen=True)
class MethodRun:
    """One method's predictions plus its measured resource usage.

    ``None`` means "no reliable telemetry" and is never treated as zero.
    ``0`` means a genuinely measured zero (e.g. deterministic OCR uses no
    model tokens; its wall-clock cost belongs in ``deterministic_time_cost_s``).
    """

    method: str
    records: tuple[EvaluationRecord, ...]
    input_tokens: int | None = None
    output_tokens: int | None = None
    ocr_extract_tokens: int | None = None
    retry_tokens: int | None = None
    deterministic_time_cost_s: Decimal | None = None


class CandidateProtocolError(ValueError):
    """Raised when a candidate payload would violate ``idea.financial-extraction@0.1``."""


@dataclass(frozen=True)
class AccountingChecksConfig:
    raw: dict[str, Any]

    @property
    def checks(self) -> dict[str, Any]:
        return _as_dict(self.raw.get("checks"))

    @property
    def calibration_status(self) -> str:
        return str(self.raw.get("calibration_status", ""))


def _as_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return {str(key): item for key, item in value.items()}


def load_accounting_checks_config(
    path: Path | str | None = None,
) -> AccountingChecksConfig:
    """Load the packaged V1 accounting-checks config without third-party parsers."""
    target = Path(path) if path is not None else DEFAULT_ACCOUNTING_CHECKS_PATH
    data = _as_dict(json.loads(target.read_text(encoding="utf-8")))
    if data.get("schema") != ACCOUNTING_CHECKS_CONFIG_SCHEMA:
        raise ValueError(f"Unexpected config schema: {data.get('schema')}")
    for key in ("checks", "status", "authority", "investment_value", "calibration_status"):
        if key not in data:
            raise ValueError(f"Config missing required section: {key}")
    if data.get("calibration_status") != "V1_CANDIDATE_UNCALIBRATED":
        raise ValueError("Config must declare V1_CANDIDATE_UNCALIBRATED")
    if data.get("authority") is not False:
        raise ValueError("Config must declare authority=false")
    if data.get("status") != "PROPOSED":
        raise ValueError("Config must declare status=PROPOSED")
    if data.get("investment_value") != "UNKNOWN":
        raise ValueError("Config must declare investment_value=UNKNOWN")
    return AccountingChecksConfig(raw=data)


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def _normalize_unit_key(unit: str) -> str:
    key = (unit or "").strip().replace(" ", "").replace("／", "/")
    return key


def _parse_number(text: str) -> tuple[Decimal | None, int | None, bool, str | None]:
    """Return ``(value, decimals, percent, error_reason)`` for a numeric token."""
    cleaned = (
        text.strip()
        .replace("，", ",")
        .replace("（", "(")
        .replace("）", ")")
        .replace("－", "-")
        .replace("−", "-")
    )
    negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        negative = True
        cleaned = cleaned[1:-1].strip()
    percent = False
    if cleaned.endswith("%"):
        percent = True
        cleaned = cleaned[:-1].strip()
    if not _NUMBER_RE.fullmatch(cleaned):
        return None, None, percent, "UNPARSEABLE_NUMBER"
    plain = cleaned.replace(",", "")
    try:
        value = Decimal(plain)
    except InvalidOperation:
        return None, None, percent, "UNPARSEABLE_NUMBER"
    if not value.is_finite():
        return None, None, percent, "UNPARSEABLE_NUMBER"
    decimals = len(plain.split(".", 1)[1]) if "." in plain else 0
    if negative:
        value = -value
    return value, decimals, percent, None


def parse_disclosed_cell(
    *,
    field_id: str,
    raw_text: str,
    unit: str,
    period: str,
    scope: str,
    restatement_version: str,
    disclosed_at: str,
    page: int | None,
    locator: str,
    unit_verified: bool = False,
) -> FinancialCell:
    """Parse one disclosed cell without scaling or verification.

    Missing markers produce ``MISSING``/``NOT_DISCLOSED``/``NOT_APPLICABLE`` and
    ``value=None``.  A dash is *not* zero.  Structural defects produce
    ``UNSUPPORTED``/``FAILED``.  Successful parsing yields ``OBSERVED`` but the
    value is still not formal until :func:`normalize_cell` accepts it.
    """
    raw = "" if raw_text is None else str(raw_text).strip()
    unit_key = _normalize_unit_key(unit)
    reasons: list[str] = []

    if not _FIELD_ID_RE.fullmatch(field_id or ""):
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            UNSUPPORTED,
            ("INVALID_FIELD_ID",),
        )
    if not _PERIOD_RE.fullmatch(period or ""):
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            UNSUPPORTED,
            ("INVALID_PERIOD_FORMAT",),
        )
    if scope not in SCOPES:
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            UNSUPPORTED,
            ("INVALID_SCOPE",),
        )

    if raw in _MISSING_TOKENS:
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            MISSING,
            ("BLANK_OR_DASH",),
        )
    if raw in _NOT_DISCLOSED_TOKENS:
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            NOT_DISCLOSED,
            ("EXPLICIT_NOT_DISCLOSED",),
        )
    if raw in _NOT_APPLICABLE_TOKENS:
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            NOT_APPLICABLE,
            ("EXPLICIT_NOT_APPLICABLE",),
        )

    if unit_key not in UNITS:
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            UNSUPPORTED,
            ("UNKNOWN_UNIT",),
        )
    spec = UNITS[unit_key]

    value, decimals, percent, error = _parse_number(raw)
    if error is not None:
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            FAILED,
            (error,),
        )
    if percent and spec.dimension != "PERCENT":
        return FinancialCell(
            field_id,
            raw,
            None,
            unit_key,
            unit_verified,
            period,
            scope,
            restatement_version,
            disclosed_at,
            page,
            locator,
            FAILED,
            ("PERCENT_UNIT_MISMATCH",),
        )
    if not percent and spec.dimension == "PERCENT":
        reasons.append("PERCENT_SIGN_ABSENT")
    return FinancialCell(
        field_id,
        raw,
        value,
        unit_key,
        unit_verified,
        period,
        scope,
        restatement_version,
        disclosed_at,
        page,
        locator,
        OBSERVED,
        tuple(reasons),
        decimals,
        percent,
    )


# --------------------------------------------------------------------------- #
# Normalization and traceability gate
# --------------------------------------------------------------------------- #
def normalize_cell(cell: FinancialCell, *, require_traceability: bool = True) -> NormalizedValue:
    """``FIN_NORMALIZED = raw * scale`` behind the traceability gate.

    A value becomes ``COMPUTED`` only when the unit is known *and explicitly
    verified*, the page exists, the locator is non-empty, and ``disclosed_at``
    is present.  Otherwise the cell is ``UNSUPPORTED`` with a reason; its value
    never enters a formal result.
    """
    spec = UNITS.get(_normalize_unit_key(cell.unit))
    dimension = spec.dimension if spec else None
    currency = spec.currency if spec else None
    scale = spec.scale if spec else None

    def result(
        status: str,
        value: Decimal | None,
        reasons: tuple[str, ...],
        increment: Decimal | None = None,
    ) -> NormalizedValue:
        return NormalizedValue(
            field_id=cell.field_id,
            raw_text=cell.raw_text,
            value=value,
            dimension=dimension,
            currency=currency,
            unit=cell.unit,
            scale=scale,
            period=cell.period,
            scope=cell.scope,
            restatement_version=cell.restatement_version,
            disclosed_at=cell.disclosed_at,
            page=cell.page,
            locator=cell.locator,
            status=status,
            reasons=reasons,
            rounding_increment=increment,
            unit_verified=cell.unit_verified,
        )

    if cell.status != OBSERVED:
        return result(cell.status, None, cell.reasons)
    if spec is None:
        return result(UNSUPPORTED, None, ("UNKNOWN_UNIT",))
    if not cell.unit_verified:
        return result(UNSUPPORTED, None, ("UNIT_UNVERIFIED",))
    if require_traceability:
        if not isinstance(cell.page, int) or cell.page < 1:
            return result(UNSUPPORTED, None, ("PAGE_MISSING",))
        if not (cell.locator or "").strip():
            return result(UNSUPPORTED, None, ("LOCATOR_MISSING",))
        if not (cell.disclosed_at or "").strip():
            return result(UNSUPPORTED, None, ("DISCLOSED_AT_MISSING",))
    assert cell.value is not None
    normalized = cell.value * spec.scale
    decimals = cell.decimals if cell.decimals is not None else 0
    increment = Decimal(1).scaleb(-decimals) * spec.scale
    return result(COMPUTED, normalized, (), increment)


def verify_provenance(
    cell: FinancialCell | NormalizedValue,
    pages: Sequence[str],
) -> ProvenanceResult:
    """Check page existence and literal presence of ``raw_text`` on that page.

    A page outside the document or text that is not on the claimed page is a
    fabrication signal and returns ``HARD_FAIL``.  This is intentionally strict:
    the check cannot prove the number is economically right, only that its
    quoted location is real.
    """
    page = cell.page
    raw = (cell.raw_text or "").strip()
    if not isinstance(page, int) or page < 1 or page > len(pages):
        return ProvenanceResult(HARD_FAIL, ("PAGE_OUT_OF_RANGE",))
    if not raw:
        return ProvenanceResult(HARD_FAIL, ("EMPTY_RAW_TEXT",))
    if raw not in pages[page - 1]:
        return ProvenanceResult(HARD_FAIL, ("RAW_TEXT_NOT_ON_PAGE",))
    return ProvenanceResult("PASS", ())


# --------------------------------------------------------------------------- #
# Period helpers
# --------------------------------------------------------------------------- #
def quarter_index(period: str) -> int:
    match = _PERIOD_RE.fullmatch(period or "")
    if not match:
        raise ValueError(f"Invalid period: {period!r}")
    return int(match.group(1)) * 4 + int(match.group(2)) - 1


def _compatibility(
    left: NormalizedValue,
    right: NormalizedValue,
    *,
    require_same_period: bool = False,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if left.field_id != right.field_id:
        reasons.append("FIELD_MISMATCH")
    if left.dimension != right.dimension:
        reasons.append("DIMENSION_MISMATCH")
    if left.currency != right.currency:
        reasons.append("CURRENCY_MISMATCH")
    if left.scope != right.scope:
        reasons.append("SCOPE_MISMATCH")
    if left.restatement_version != right.restatement_version:
        reasons.append("RESTATEMENT_VERSION_MISMATCH")
    if require_same_period and left.period != right.period:
        reasons.append("PERIOD_MISMATCH")
    return tuple(reasons)


def _first_unusable(*values: NormalizedValue) -> RatioResult | None:
    for item in values:
        if item.status != COMPUTED or item.value is None:
            return RatioResult(
                metric="",
                value=None,
                status=item.status if item.status != OBSERVED else UNSUPPORTED,
                reasons=item.reasons or ("INPUT_NOT_COMPUTED",),
            )
    return None


# --------------------------------------------------------------------------- #
# Ratio rules
# --------------------------------------------------------------------------- #
def compute_yoy(current: NormalizedValue, base: NormalizedValue) -> RatioResult:
    """``(Y_t - Y_(t-4)) / abs(Y_(t-4))`` with explicit base guards.

    * base exactly zero -> ``UNDEFINED`` (mathematical zero denominator)
    * negative base -> value computed and flagged ``NEGATIVE_BASE``
    * period lag other than four quarters -> ``UNSUPPORTED``
    * scope/currency/restatement/field mismatch -> ``CONFLICT``
    * dimension mismatch -> ``UNSUPPORTED``
    """
    metric = "FIN_YOY"
    unusable = _first_unusable(current, base)
    if unusable is not None:
        return RatioResult(metric, None, unusable.status, unusable.reasons)

    assert current.value is not None and base.value is not None
    try:
        lag = quarter_index(current.period) - quarter_index(base.period)
    except ValueError:
        return RatioResult(metric, None, UNSUPPORTED, ("INVALID_PERIOD_FORMAT",))
    if lag != 4:
        return RatioResult(metric, None, UNSUPPORTED, ("PERIOD_LAG_NOT_FOUR_QUARTERS",))

    reasons = _compatibility(current, base)
    if reasons:
        status = UNSUPPORTED if "DIMENSION_MISMATCH" in reasons else CONFLICT
        return RatioResult(metric, None, status, reasons)

    if base.value == 0:
        return RatioResult(metric, None, UNDEFINED, ("ZERO_BASE",))
    value = (current.value - base.value) / abs(base.value)
    flags: tuple[str, ...] = ("NEGATIVE_BASE",) if base.value < 0 else ()
    return RatioResult(metric, value, COMPUTED, (), flags)


def cumulative_to_single_quarter(
    current_cumulative: NormalizedValue,
    prior_cumulative: NormalizedValue | None = None,
) -> RatioResult:
    """``single_quarter = current_cumulative - prior_quarter_cumulative``.

    Strict guards: same field, dimension, currency, scope, restatement version,
    fiscal year and consecutive quarters.  Q1 cumulative is already a single
    quarter, so no prior value is subtracted and the result is flagged
    ``Q1_SINGLE_EQUALS_CUMULATIVE``.
    """
    metric = "FIN_SINGLE_QUARTER"
    unusable = _first_unusable(current_cumulative)
    if unusable is not None:
        return RatioResult(metric, None, unusable.status, unusable.reasons)
    assert current_cumulative.value is not None

    try:
        current_index = quarter_index(current_cumulative.period)
    except ValueError:
        return RatioResult(metric, None, UNSUPPORTED, ("INVALID_PERIOD_FORMAT",))

    if current_cumulative.period.endswith("Q1"):
        return RatioResult(
            metric,
            current_cumulative.value,
            COMPUTED,
            (),
            ("Q1_SINGLE_EQUALS_CUMULATIVE",),
        )

    if prior_cumulative is None:
        return RatioResult(metric, None, MISSING, ("PRIOR_QUARTER_MISSING",))
    unusable = _first_unusable(prior_cumulative)
    if unusable is not None:
        return RatioResult(metric, None, unusable.status, unusable.reasons)
    assert prior_cumulative.value is not None

    try:
        prior_index = quarter_index(prior_cumulative.period)
    except ValueError:
        return RatioResult(metric, None, UNSUPPORTED, ("INVALID_PERIOD_FORMAT",))

    if current_index // 4 != prior_index // 4:
        return RatioResult(metric, None, CONFLICT, ("FISCAL_YEAR_MISMATCH",))
    if current_index - prior_index != 1:
        return RatioResult(metric, None, UNSUPPORTED, ("QUARTERS_NOT_CONSECUTIVE",))

    reasons = _compatibility(current_cumulative, prior_cumulative)
    if reasons:
        status = UNSUPPORTED if "DIMENSION_MISMATCH" in reasons else CONFLICT
        return RatioResult(metric, None, status, reasons)

    return RatioResult(
        metric,
        current_cumulative.value - prior_cumulative.value,
        COMPUTED,
    )


def normalized_eps(
    parent_net_profit: NormalizedValue,
    total_shares: NormalizedValue,
) -> RatioResult:
    """Compute split/transfer-normalized EPS as parent net profit / current shares.

    Cumulative per-share disclosures can contain a basis break after a split or
    share transfer.  The mainline rule is to ignore the historic implied share
    count and divide the reported parent net profit by the *current* total
    share count.  The same helper serves single-quarter and TTM numerators; the
    caller decides which profit period is passed in.
    """
    metric = "FIN_EPS_NORMALIZED"
    unusable = _first_unusable(parent_net_profit, total_shares)
    if unusable is not None:
        return RatioResult(metric, None, unusable.status, unusable.reasons)
    if parent_net_profit.dimension != "MONEY":
        return RatioResult(metric, None, UNSUPPORTED, ("NON_MONEY_DIMENSION",))
    if total_shares.dimension != "SHARES":
        return RatioResult(metric, None, UNSUPPORTED, ("NON_SHARES_DIMENSION",))

    reasons: list[str] = []
    if parent_net_profit.currency != "CNY":
        reasons.append("NON_CNY_CURRENCY")
    if total_shares.currency is not None:
        reasons.append("CURRENCY_MISMATCH")
    if parent_net_profit.scope != total_shares.scope:
        reasons.append("SCOPE_MISMATCH")
    if reasons:
        status = UNSUPPORTED if set(reasons) == {"NON_CNY_CURRENCY"} else CONFLICT
        return RatioResult(metric, None, status, tuple(reasons))

    assert parent_net_profit.value is not None and total_shares.value is not None
    if total_shares.value == 0:
        return RatioResult(metric, None, UNDEFINED, ("ZERO_SHARES",))
    if total_shares.value < 0:
        return RatioResult(metric, None, UNSUPPORTED, ("NEGATIVE_SHARES",))
    flags: tuple[str, ...] = (
        ("CURRENT_SHARES_BASIS",) if parent_net_profit.period != total_shares.period else ()
    )
    return RatioResult(
        metric,
        parent_net_profit.value / total_shares.value,
        COMPUTED,
        (),
        flags,
    )


def check_balance_identity(
    assets: NormalizedValue,
    liabilities: NormalizedValue,
    equity: NormalizedValue,
    *,
    statement_kind: str = "BALANCE_SHEET",
) -> BalanceCheck:
    """``assets - liabilities - equity`` in CNY with disclosure-derived tolerance.

    The identity applies only to the balance sheet.  Income-statement or
    cash-flow inputs return ``NOT_APPLICABLE`` instead of being forced into the
    same equation.  Each input may be off by at most half of its last disclosed
    digit after scaling, so the residual tolerance is the sum of those
    half-increments.
    """
    if statement_kind not in STATEMENT_KINDS:
        return BalanceCheck(None, None, UNSUPPORTED, ("UNKNOWN_STATEMENT_KIND",))
    if statement_kind != "BALANCE_SHEET":
        return BalanceCheck(None, None, NOT_APPLICABLE, ("NOT_BALANCE_SHEET",))

    for item in (assets, liabilities, equity):
        if item.status != COMPUTED or item.value is None:
            return BalanceCheck(
                None,
                None,
                item.status if item.status != OBSERVED else UNSUPPORTED,
                item.reasons or ("INPUT_NOT_COMPUTED",),
            )
        if item.dimension != "MONEY":
            return BalanceCheck(None, None, UNSUPPORTED, ("NON_MONEY_DIMENSION",))
        if item.currency != "CNY":
            return BalanceCheck(None, None, UNSUPPORTED, ("NON_CNY_CURRENCY",))

    reasons: list[str] = []
    if not (assets.period == liabilities.period == equity.period):
        reasons.append("PERIOD_MISMATCH")
    if not (assets.scope == liabilities.scope == equity.scope):
        reasons.append("SCOPE_MISMATCH")
    if not (
        assets.restatement_version == liabilities.restatement_version == equity.restatement_version
    ):
        reasons.append("RESTATEMENT_VERSION_MISMATCH")
    if reasons:
        return BalanceCheck(None, None, CONFLICT, tuple(reasons))

    assert assets.value is not None and liabilities.value is not None and equity.value is not None
    residual = assets.value - liabilities.value - equity.value
    increments = [item.rounding_increment for item in (assets, liabilities, equity)]
    if any(increment is None for increment in increments):
        return BalanceCheck(residual, None, UNSUPPORTED, ("ROUNDING_UNIT_UNKNOWN",))
    tolerance = (
        sum((increment for increment in increments if increment is not None), Decimal(0)) / 2
    )
    status = PASSED if abs(residual) <= tolerance else FAILED
    return BalanceCheck(
        residual,
        tolerance,
        status,
        (),
        (assets.field_id, liabilities.field_id, equity.field_id),
    )


# --------------------------------------------------------------------------- #
# Offline three-method evaluation
# --------------------------------------------------------------------------- #
def _metric_div(numerator: int, denominator: int) -> Decimal | str:
    if denominator == 0:
        return "UNDEFINED"
    return Decimal(numerator) / Decimal(denominator)


def _token_total(run: MethodRun) -> int | str:
    components = [
        run.input_tokens,
        run.output_tokens,
        run.ocr_extract_tokens,
        run.retry_tokens,
    ]
    if any(component is None for component in components):
        return "UNKNOWN"
    return sum(int(component) for component in components if component is not None)


def _traceable(record: EvaluationRecord) -> bool:
    return (
        isinstance(record.page, int)
        and record.page >= 1
        and bool((record.locator or "").strip())
        and record.unit_verified is True
        and bool((record.raw_text or "").strip())
    )


def _exact_equal(predicted: EvaluationRecord, gold: EvaluationRecord) -> bool:
    return (
        predicted.value is not None
        and gold.value is not None
        and predicted.value == gold.value
        and predicted.dimension == gold.dimension
        and predicted.period == gold.period
        and predicted.scope == gold.scope
        and predicted.restatement_version == gold.restatement_version
        and predicted.page == gold.page
        and (predicted.locator or "").strip() == (gold.locator or "").strip()
        and predicted.unit_verified is True
        and (predicted.raw_text or "").strip() == (gold.raw_text or "").strip()
    )


def evaluate_method(gold: Sequence[EvaluationRecord], run: MethodRun) -> dict[str, Any]:
    """Evaluate one method against a human-checked gold table.

    Metric definitions (fixed before looking at results):

    * ``precision``: value-and-dimension matches / all predictions
    * ``recall``: value-and-dimension matches / all gold records
    * ``exact_accuracy``: full-record exact matches (value, unit, period,
      scope, restatement version, page, locator, verified unit, raw text) /
      all gold records
    * ``omission_rate``: ``1 - recall``
    * ``traceability_rate``: predictions carrying page >= 1, locator,
      verified unit and raw text / all predictions
    """
    gold_by_id: dict[str, EvaluationRecord] = {}
    for record in gold:
        if record.record_id in gold_by_id:
            raise ValueError(f"Duplicate gold record_id: {record.record_id}")
        gold_by_id[record.record_id] = record

    predictions_by_id: dict[str, list[EvaluationRecord]] = {}
    for record in run.records:
        predictions_by_id.setdefault(record.record_id, []).append(record)

    correct_ids: set[str] = set()
    correct = 0
    for record in run.records:
        gold_record = gold_by_id.get(record.record_id)
        if (
            gold_record is not None
            and record.record_id not in correct_ids
            and record.value is not None
            and gold_record.value is not None
            and record.value == gold_record.value
            and record.dimension == gold_record.dimension
        ):
            correct_ids.add(record.record_id)
            correct += 1

    exact = 0
    for record in gold:
        candidates = predictions_by_id.get(record.record_id, [])
        if len(candidates) == 1 and _exact_equal(candidates[0], record):
            exact += 1

    recall = _metric_div(correct, len(gold))
    omission: Decimal | str
    if isinstance(recall, Decimal):
        omission = Decimal(1) - recall
    else:
        omission = "UNDEFINED"

    traceable_count = sum(1 for record in run.records if _traceable(record))
    return {
        "method": run.method,
        "counts": {
            "gold": len(gold),
            "predictions": len(run.records),
            "correct_value_matches": correct,
            "exact_full_record_matches": exact,
            "traceable_predictions": traceable_count,
            "duplicate_prediction_ids": sum(
                1 for records in predictions_by_id.values() if len(records) > 1
            ),
        },
        "precision": _metric_div(correct, len(run.records)),
        "recall": recall,
        "exact_accuracy": _metric_div(exact, len(gold)),
        "omission_rate": omission,
        "traceability_rate": _metric_div(traceable_count, len(run.records)),
        "token_total": _token_total(run),
        "token_components": {
            "input": run.input_tokens,
            "output": run.output_tokens,
            "ocr_extract": run.ocr_extract_tokens,
            "retry": run.retry_tokens,
        },
        "deterministic_time_cost_s": (
            None if run.deterministic_time_cost_s is None else str(run.deterministic_time_cost_s)
        ),
    }


def _json_number(value: Decimal | str | int | None) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    return value


def evaluate_methods(
    gold: Sequence[EvaluationRecord],
    runs: Sequence[MethodRun],
    *,
    instrument_kind: str = "STOCK",
    savings_reference: str = "A_DIRECT_PDF",
    savings_target: str = "C_STRUCTURED_RULES",
) -> dict[str, Any]:
    """Offline three-method comparison with an ETF applicability guard.

    ``savings_rate = 1 - total_target / total_reference``.  If either total is
    ``UNKNOWN`` or the reference total is zero, savings is ``UNDEFINED``; the
    evaluator never invents token telemetry.
    """
    if instrument_kind == "ETF":
        return {
            "status": NOT_APPLICABLE,
            "instrument_kind": instrument_kind,
            "reason": "ETF_NOT_CORPORATE_THREE_STATEMENTS",
            "methods": {},
            "savings_rate": "UNDEFINED",
        }
    if instrument_kind != "STOCK":
        return {
            "status": UNSUPPORTED,
            "instrument_kind": instrument_kind,
            "reason": "UNKNOWN_INSTRUMENT_KIND",
            "methods": {},
            "savings_rate": "UNDEFINED",
        }

    metrics = {run.method: evaluate_method(gold, run) for run in runs}
    reference = metrics.get(savings_reference)
    target = metrics.get(savings_target)
    savings: Decimal | str = "UNDEFINED"
    if reference is not None and target is not None:
        ref_total = reference["token_total"]
        tgt_total = target["token_total"]
        if isinstance(ref_total, int) and isinstance(tgt_total, int) and ref_total != 0:
            savings = Decimal(1) - Decimal(tgt_total) / Decimal(ref_total)
    return {
        "status": "EVALUATED",
        "instrument_kind": instrument_kind,
        "gold_count": len(gold),
        "methods": {
            name: {
                key: (_json_number(value) if not isinstance(value, dict) else value)
                for key, value in data.items()
            }
            for name, data in metrics.items()
        },
        "savings_rate": _json_number(savings),
        "savings_pair": [savings_reference, savings_target],
    }


# --------------------------------------------------------------------------- #
# Candidate output protocol
# --------------------------------------------------------------------------- #
_REQUIRED_TOP_LEVEL = (
    "schema_id",
    "status",
    "authority",
    "owner",
    "investment_value",
    "entity_refs",
    "cutoff",
    "observed_period",
    "metric_refs",
    "support_refs",
    "counter_refs",
    "unknowns",
    "quality",
    "method_ref",
    "config_ref",
    "valid_until",
    "payload",
)
_REQUIRED_PAYLOAD = ("raw", "normalized", "units", "period", "locator", "checks")


def _normalized_to_payload(item: NormalizedValue) -> dict[str, Any]:
    return {
        "field_id": item.field_id,
        "value": None if item.value is None else str(item.value),
        "dimension": item.dimension,
        "currency": item.currency,
        "unit": item.unit,
        "scale": None if item.scale is None else str(item.scale),
        "period": item.period,
        "scope": item.scope,
        "restatement_version": item.restatement_version,
        "status": item.status,
        "reasons": list(item.reasons),
    }


def build_financial_extraction_candidate(
    *,
    bundle_id: str,
    entity_refs: Sequence[Mapping[str, Any]],
    cutoff: str,
    observed_period: str,
    cells: Sequence[FinancialCell],
    normalized: Sequence[NormalizedValue],
    checks: Sequence[Mapping[str, Any]] = (),
    method_ref: str = METHOD_VERSION,
    config_ref: str = "UNCONFIGURED_RESEARCH_CANDIDATE",
    generated_at: str | None = None,
    support_refs: Sequence[str] = (),
    counter_refs: Sequence[str] = (),
    unknowns: Sequence[str] = (),
    valid_until: str | None = None,
    revision: int = 1,
) -> dict[str, Any]:
    """Build a candidate table conforming to ``idea.financial-extraction@0.1``.

    Formal values are refused if any value-bearing normalized cell lacks a
    verified unit, a real page, a locator, or ``disclosed_at``.  The protocol
    flags ``status=PROPOSED``, ``authority=False`` and
    ``investment_value=UNKNOWN`` are not caller-overridable.
    """
    if revision < 1:
        raise CandidateProtocolError("revision must be >= 1")
    if not bundle_id.strip():
        raise CandidateProtocolError("bundle_id is required")

    formal = [item for item in normalized if item.value is not None]
    for item in formal:
        missing: list[str] = []
        if item.status != COMPUTED:
            missing.append("STATUS_NOT_COMPUTED")
        if not item.unit_verified:
            missing.append("UNIT_UNVERIFIED")
        if not isinstance(item.page, int) or item.page < 1:
            missing.append("PAGE_MISSING")
        if not (item.locator or "").strip():
            missing.append("LOCATOR_MISSING")
        if not (item.disclosed_at or "").strip():
            missing.append("DISCLOSED_AT_MISSING")
        if missing:
            raise CandidateProtocolError(
                f"{item.field_id}: formal value without provenance: {','.join(missing)}"
            )

    cell_by_key = {
        (cell.field_id, cell.period, cell.scope, cell.restatement_version): cell for cell in cells
    }
    raw_payload: list[dict[str, Any]] = []
    for cell in cells:
        raw_payload.append(
            {
                "field_id": cell.field_id,
                "raw_text": cell.raw_text,
                "unit": cell.unit,
                "unit_verified": cell.unit_verified,
                "period": cell.period,
                "scope": cell.scope,
                "restatement_version": cell.restatement_version,
                "disclosed_at": cell.disclosed_at,
                "page": cell.page,
                "locator": cell.locator,
                "status": cell.status,
                "reasons": list(cell.reasons),
            }
        )

    units: list[dict[str, Any]] = []
    seen_units: set[str] = set()
    for item in normalized:
        if item.unit in seen_units or item.unit not in UNITS:
            continue
        seen_units.add(item.unit)
        spec = UNITS[item.unit]
        units.append(
            {
                "unit": item.unit,
                "dimension": spec.dimension,
                "scale": str(spec.scale),
                "currency": spec.currency,
            }
        )

    # A normalized value must correspond to a raw cell with the same identity.
    for item in normalized:
        key = (item.field_id, item.period, item.scope, item.restatement_version)
        if key not in cell_by_key:
            raise CandidateProtocolError(
                f"{item.field_id}: normalized value without matching raw cell"
            )

    payload: dict[str, Any] = {
        "schema_id": SCHEMA_ID,
        "status": "PROPOSED",
        "authority": False,
        "owner": "RESEARCH_CANDIDATE",
        "investment_value": "UNKNOWN",
        "applicability": "INDEPENDENT_RESEARCH_ONLY",
        "bundle_id": bundle_id,
        "revision": revision,
        "entity_refs": [dict(entity) for entity in entity_refs],
        "cutoff": cutoff,
        "observed_period": observed_period,
        "metric_refs": ["FIN_NORMALIZED", "FIN_BALANCE_RESIDUAL", "FIN_YOY", "FIN_SINGLE_QUARTER"],
        "support_refs": list(support_refs),
        "counter_refs": list(counter_refs),
        "unknowns": list(unknowns),
        "quality": {
            "method_version": METHOD_VERSION,
            "formal_value_count": len(formal),
            "total_cell_count": len(cells),
            "hard_fail_count": sum(1 for item in normalized if item.status == HARD_FAIL),
        },
        "method_ref": method_ref,
        "config_ref": config_ref,
        "generated_at": generated_at,
        "valid_until": valid_until,
        "payload": {
            "raw": raw_payload,
            "normalized": [_normalized_to_payload(item) for item in normalized],
            "units": units,
            "period": observed_period,
            "locator": sorted(
                {
                    f"p{item.page}:{item.locator}"
                    for item in normalized
                    if isinstance(item.page, int) and item.page >= 1 and item.locator
                }
            ),
            "checks": [dict(check) for check in checks],
        },
    }
    validate_candidate_payload(payload)
    return payload


def validate_candidate_payload(payload: Mapping[str, Any]) -> None:
    """Raise :class:`CandidateProtocolError` listing every protocol violation."""
    violations: list[str] = []
    for key in _REQUIRED_TOP_LEVEL:
        if key not in payload:
            violations.append(f"missing top-level field: {key}")
    if payload.get("schema_id") != SCHEMA_ID:
        violations.append("schema_id must be " + SCHEMA_ID)
    if payload.get("status") != "PROPOSED":
        violations.append("status must be PROPOSED")
    if payload.get("authority") is not False:
        violations.append("authority must be false")
    if payload.get("owner") != "RESEARCH_CANDIDATE":
        violations.append("owner must be RESEARCH_CANDIDATE")
    if payload.get("investment_value") != "UNKNOWN":
        violations.append("investment_value must be UNKNOWN")
    payload_body = payload.get("payload")
    if not isinstance(payload_body, Mapping):
        violations.append("payload must be an object")
    else:
        for required_key in _REQUIRED_PAYLOAD:
            if required_key not in payload_body:
                violations.append(f"missing payload field: {required_key}")
        raw = payload_body.get("raw") or []
        normalized = payload_body.get("normalized") or []
        if not isinstance(raw, list) or not isinstance(normalized, list):
            violations.append("raw/normalized must be lists")
        else:
            raw_keys: set[tuple[Any, Any, Any, Any]] = set()
            raw_ok: set[tuple[Any, Any, Any, Any]] = set()
            for raw_item in raw:
                if not isinstance(raw_item, Mapping):
                    continue
                raw_key = (
                    raw_item.get("field_id"),
                    raw_item.get("period"),
                    raw_item.get("scope"),
                    raw_item.get("restatement_version"),
                )
                raw_keys.add(raw_key)
                raw_page = raw_item.get("page")
                if (
                    isinstance(raw_page, int)
                    and raw_page >= 1
                    and bool((raw_item.get("locator") or "").strip())
                    and raw_item.get("unit_verified") is True
                ):
                    raw_ok.add(raw_key)
            for normalized_item in normalized:
                if not isinstance(normalized_item, Mapping):
                    violations.append("normalized entry must be an object")
                    continue
                if normalized_item.get("value") is None:
                    continue
                normalized_key = (
                    normalized_item.get("field_id"),
                    normalized_item.get("period"),
                    normalized_item.get("scope"),
                    normalized_item.get("restatement_version"),
                )
                if normalized_key not in raw_keys:
                    violations.append(f"normalized value without raw cell: {normalized_key}")
                elif normalized_key not in raw_ok:
                    violations.append(f"formal value without verified provenance: {normalized_key}")
                if normalized_item.get("status") != COMPUTED:
                    violations.append(f"formal value not COMPUTED: {normalized_key}")
    if violations:
        raise CandidateProtocolError("; ".join(violations))


__all__ = [
    "SCHEMA_ID",
    "METHOD_VERSION",
    "ACCOUNTING_CHECKS_CONFIG_SCHEMA",
    "DEFAULT_ACCOUNTING_CHECKS_PATH",
    "OBSERVED",
    "COMPUTED",
    "MISSING",
    "NOT_DISCLOSED",
    "NOT_APPLICABLE",
    "UNDEFINED",
    "UNSUPPORTED",
    "CONFLICT",
    "FAILED",
    "HARD_FAIL",
    "PASSED",
    "SCOPES",
    "STATEMENT_KINDS",
    "UNITS",
    "UnitSpec",
    "FinancialCell",
    "NormalizedValue",
    "RatioResult",
    "BalanceCheck",
    "ProvenanceResult",
    "EvaluationRecord",
    "MethodRun",
    "CandidateProtocolError",
    "AccountingChecksConfig",
    "load_accounting_checks_config",
    "parse_disclosed_cell",
    "normalize_cell",
    "verify_provenance",
    "quarter_index",
    "compute_yoy",
    "cumulative_to_single_quarter",
    "normalized_eps",
    "check_balance_identity",
    "evaluate_method",
    "evaluate_methods",
    "build_financial_extraction_candidate",
    "validate_candidate_payload",
]
