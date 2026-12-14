"""Deterministic text-PDF extraction for A-share quarterly reports.

Supports the two common quarterly layouts (Q1 three-column and Q3 four-column),
including multi-line wrapped metric labels. Monetary values are parsed with
``Decimal`` and kept as exact decimal strings; unparseable rows fail closed.
No filesystem, network or model access happens here.
"""

import hashlib
import re
from decimal import Decimal, InvalidOperation
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from trading_system.de.pdf_adapter import read_pdf_pages

EXTRACTOR_VERSION: Final = "cn-quarterly-pdf@1"

CellState = Literal["VALUE", "UNDISCLOSED", "NOT_APPLICABLE", "FAILED"]
CurrencySource = Literal["EXPLICIT_RMB_CNY", "DEFAULT_A_SHARE_CNY_UNVERIFIED"]
Layout = Literal["Q1_THREE_COL", "Q3_FOUR_COL", "UNKNOWN"]
MetricSection = Literal["FLOW", "BALANCE_SHEET"]

_Q3_FLOW_HEADERS: Final[tuple[str, ...]] = (
    "本报告期",
    "本报告期比上年同期增减",
    "年初至报告期末",
    "年初至报告期末比上年同期增减",
)
_Q1_FLOW_HEADERS: Final[tuple[str, ...]] = (
    "本报告期",
    "上年同期",
    "本报告期比上年同期增减",
)
_BALANCE_SHEET_HEADERS: Final[tuple[str, ...]] = (
    "本报告期末",
    "上年度末",
    "本报告期末比上年度末增减",
)


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class QuarterlyMetricCell(_FrozenModel):
    state: CellState
    value: str | None
    raw: str


class QuarterlyMetric(_FrozenModel):
    key: str
    label: str
    unit: str | None
    section: MetricSection
    period_label: str
    column_headers: tuple[str, ...]
    cells: tuple[QuarterlyMetricCell, ...]
    current: QuarterlyMetricCell
    prior_or_yoy: QuarterlyMetricCell
    ytd: QuarterlyMetricCell | None = None
    ytd_yoy: QuarterlyMetricCell | None = None
    page: int
    start: int
    end: int
    quote: str


class QuarterlyReportIdentity(_FrozenModel):
    security_code: str
    security_name: str
    announcement_no: str
    report_period: str
    report_title: str
    page: int
    quote: str


class QuarterlyExtractionResult(_FrozenModel):
    extractor: Literal["cn-quarterly-pdf@1"]
    raw_sha256: str
    page_count: int
    validation: Literal["PASS", "FAIL"]
    errors: tuple[str, ...]
    identity: QuarterlyReportIdentity | None
    unaudited: bool | None
    unaudited_quote: str | None
    currency: str
    currency_source: CurrencySource
    period_header: str | None
    balance_header: str | None = None
    layout: Layout
    metrics: dict[str, QuarterlyMetric]


_METRIC_LABELS: Final = (
    ("revenue", "营业收入"),
    ("net_profit", "归属于上市公司股东的净利润"),
    ("adjusted_profit", "归属于上市公司股东的扣除非经常性损益的净利润"),
    ("operating_cashflow", "经营活动产生的现金流量净额"),
    ("total_assets", "总资产"),
    ("equity", "归属于上市公司股东的所有者权益"),
    ("basic_eps", "基本每股收益"),
)
_REQUIRED_METRICS: Final = (
    "revenue",
    "net_profit",
    "adjusted_profit",
    "operating_cashflow",
    "total_assets",
    "equity",
)
_BALANCE_METRICS: Final = frozenset({"total_assets", "equity"})
_QUARTER_NUMBERS: Final = {"一": "1", "二": "2", "三": "3", "四": "4"}
_PLACEHOLDER_STATES: Final[dict[str, CellState]] = {
    "—": "UNDISCLOSED",
    "–": "UNDISCLOSED",
    "--": "UNDISCLOSED",
    "不适用": "NOT_APPLICABLE",
}
_NUMBER_RE: Final = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")
_UNIT_RE: Final = re.compile(r"[（(]([^（）()]+)[）)]$")
_AUDIT_QUESTION_RE: Final = re.compile(r"是否经(?:过)?审计")
_BOX_CHARS: Final = "□☑☒√■"
_CHECKBOX_RE: Final = re.compile(r"([" + _BOX_CHARS + r"])\s*是\s*([" + _BOX_CHARS + r"])\s*否")


def _compact(text: str) -> str:
    """Remove every whitespace character so wrapped headers match as one token."""
    return re.sub(r"\s+", "", text)


def _failed_result(raw_sha256: str) -> QuarterlyExtractionResult:
    return QuarterlyExtractionResult(
        extractor=EXTRACTOR_VERSION,
        raw_sha256=raw_sha256,
        page_count=0,
        validation="FAIL",
        errors=("PDF_PARSE_FAILED",),
        identity=None,
        unaudited=None,
        unaudited_quote=None,
        currency="CNY",
        currency_source="DEFAULT_A_SHARE_CNY_UNVERIFIED",
        period_header=None,
        layout="UNKNOWN",
        metrics={},
    )


def _extract_identity(
    pages: list[str],
) -> tuple[QuarterlyReportIdentity | None, list[str]]:
    joined = "\n".join(pages)
    code_match = re.search(r"证券代码\s*[：:]\s*(\d{6})", joined)
    name_match = re.search(r"证券简称\s*[：:]\s*([^\s：:]+)", joined)
    number_match = re.search(r"公告编号\s*[：:]\s*(\d{4}-\d{3})", joined)
    title_match = re.search(r"(\d{4})\s*年\s*第([一二三四])季度报告", joined)
    identity_line: tuple[int, str] | None = None
    for page_number, page in enumerate(pages, 1):
        for line in page.splitlines():
            if "证券代码" in line:
                identity_line = (page_number, line.strip())
                break
        if identity_line is not None:
            break
    if (
        code_match is None
        or name_match is None
        or number_match is None
        or title_match is None
        or identity_line is None
    ):
        return None, ["DOCUMENT_IDENTITY"]
    year = title_match.group(1)
    quarter = title_match.group(2)
    return (
        QuarterlyReportIdentity(
            security_code=code_match.group(1),
            security_name=name_match.group(1),
            announcement_no=number_match.group(1),
            report_period=f"{year}Q{_QUARTER_NUMBERS[quarter]}",
            report_title=f"{year}年第{quarter}季度报告",
            page=identity_line[0],
            quote=identity_line[1],
        ),
        [],
    )


def _extract_audit(pages: list[str]) -> tuple[bool | None, str | None, list[str]]:
    checkbox_values: list[bool] = []
    checkbox_quotes: list[str] = []
    ambiguous = False
    for page in pages:
        lines = page.splitlines()
        for index, line in enumerate(lines):
            if _AUDIT_QUESTION_RE.search(line) is None:
                continue
            for probe in lines[index + 1 : index + 3]:
                match = _CHECKBOX_RE.search(probe)
                if match is None:
                    continue
                yes_checked = match.group(1) != "□"
                no_checked = match.group(2) != "□"
                if yes_checked == no_checked:
                    ambiguous = True
                else:
                    checkbox_values.append(no_checked)
                    checkbox_quotes.append(probe.strip())
                break
    text_values: list[bool] = []
    text_quotes: list[str] = []
    for page in pages:
        for line in page.splitlines():
            if "是否" in line:
                continue
            if "未经审计" in line:
                text_values.append(True)
                text_quotes.append(line.strip())
            elif "已经审计" in line:
                text_values.append(False)
                text_quotes.append(line.strip())
    if ambiguous or len(set(checkbox_values)) > 1:
        return None, None, ["UNAUDITED_MISSING_OR_AMBIGUOUS"]
    if checkbox_values:
        value = checkbox_values[0]
        if text_values and (len(set(text_values)) > 1 or value not in text_values):
            return None, None, ["UNAUDITED_MISSING_OR_AMBIGUOUS"]
        return value, checkbox_quotes[0], []
    if len(set(text_values)) == 1:
        return text_values[0], text_quotes[0], []
    return None, None, ["UNAUDITED_MISSING_OR_AMBIGUOUS"]


def _detect_layout(
    pages: list[str],
) -> tuple[Layout, str | None, tuple[int, int] | None]:
    for page_number, page in enumerate(pages, 1):
        for line_index, line in enumerate(page.splitlines()):
            compact = _compact(line)
            if (
                "年初至报告期末" in compact
                and "本报告期比上年同期增减" in compact
                and "年初至报告期末比上年同期增减" in compact
            ):
                return "Q3_FOUR_COL", line.strip(), (page_number, line_index)
            if (
                "本报告期比上年同期增减" in compact
                and "上年同期" in compact
                and "年初至报告期末" not in compact
            ):
                return "Q1_THREE_COL", line.strip(), (page_number, line_index)
    return "UNKNOWN", None, None


def _split_unit(label: str) -> tuple[str, str | None]:
    compact = _compact(label)
    match = _UNIT_RE.search(compact)
    if match is None:
        return compact, None
    return compact[: match.start()], match.group(1)


def _match_metric_key(label: str) -> str | None:
    bare, _unit = _split_unit(label)
    for key, expected in _METRIC_LABELS:
        if bare == expected:
            return key
    return None


def _is_value_token(token: str) -> bool:
    return token in _PLACEHOLDER_STATES or any(character.isdigit() for character in token)


def _is_balance_header(compact: str) -> bool:
    return "本报告期末" in compact and "上年度末" in compact


def _is_column_header(compact: str) -> bool:
    return _is_balance_header(compact) or ("本报告期" in compact and "年初至报告期末" in compact)


def _parse_cell(token: str) -> tuple[QuarterlyMetricCell, str | None]:
    placeholder = _PLACEHOLDER_STATES.get(token)
    if placeholder is not None:
        return QuarterlyMetricCell(state=placeholder, value=None, raw=token), None
    if _NUMBER_RE.fullmatch(token) is None:
        return QuarterlyMetricCell(state="FAILED", value=None, raw=token), "VALUE_FORMAT"
    text = token.replace(",", "").removesuffix("%")
    try:
        value = Decimal(text)
    except InvalidOperation:
        return QuarterlyMetricCell(state="FAILED", value=None, raw=token), "VALUE_FORMAT"
    if not value.is_finite():
        return QuarterlyMetricCell(state="FAILED", value=None, raw=token), "VALUE_FORMAT"
    return QuarterlyMetricCell(state="VALUE", value=str(value), raw=token), None


def _build_metric(
    *,
    key: str,
    label: str,
    values: list[str],
    layout: Layout,
    active_section: MetricSection,
    active_headers: tuple[str, ...],
    page_number: int,
    start: int,
    end: int,
    quote: str,
) -> tuple[QuarterlyMetric | None, list[str]]:
    expected_section: MetricSection = "BALANCE_SHEET" if key in _BALANCE_METRICS else "FLOW"
    if active_section != expected_section:
        return None, [f"{key}:SECTION_HEADER_MISMATCH"]
    if active_section == "BALANCE_SHEET":
        expected = 3
        period_label = "本报告期末/上年度末"
        percent_indexes = frozenset({2})
    elif layout == "Q3_FOUR_COL":
        expected = 4
        period_label = "本报告期/年初至报告期末"
        percent_indexes = frozenset({1, 3})
    elif layout == "Q1_THREE_COL":
        expected = 3
        period_label = "本报告期/上年同期"
        percent_indexes = frozenset({2})
    else:
        return None, [f"{key}:PERIOD_HEADER"]
    if len(values) != expected or len(active_headers) != expected:
        return None, [f"{key}:COLUMN_COUNT"]
    cells: list[QuarterlyMetricCell] = []
    errors: list[str] = []
    for position, token in enumerate(values):
        cell, cell_error = _parse_cell(token)
        cells.append(cell)
        if cell_error is not None:
            errors.append(f"{key}:{cell_error}")
        if cell.state == "VALUE":
            has_percent = cell.raw.endswith("%")
            if position in percent_indexes and not has_percent:
                errors.append(f"{key}:YOY_UNIT")
            elif position not in percent_indexes and has_percent:
                errors.append(f"{key}:AMOUNT_UNIT")
    canonical = next(expected for candidate, expected in _METRIC_LABELS if candidate == key)
    _bare, unit = _split_unit(label)
    metric = QuarterlyMetric(
        key=key,
        label=canonical,
        unit=unit,
        section=active_section,
        period_label=period_label,
        column_headers=active_headers,
        cells=tuple(cells),
        current=cells[0],
        prior_or_yoy=cells[1],
        ytd=cells[2] if expected == 4 else None,
        ytd_yoy=cells[3] if expected == 4 else cells[2],
        page=page_number,
        start=start,
        end=end,
        quote=quote,
    )
    return metric, errors


def _parse_metrics(
    page: str,
    header_line: int,
    page_number: int,
    layout: Layout,
) -> tuple[dict[str, QuarterlyMetric], set[str], str | None, list[str]]:
    lines = page.splitlines(keepends=True)
    offsets: list[int] = []
    offset = 0
    for line in lines:
        offsets.append(offset)
        offset += len(line)
    metrics: dict[str, QuarterlyMetric] = {}
    found: set[str] = set()
    errors: list[str] = []
    pending: list[str] = []
    pending_start: int | None = None
    active_section: MetricSection = "FLOW"
    active_headers: tuple[str, ...] = (
        _Q3_FLOW_HEADERS if layout == "Q3_FOUR_COL" else _Q1_FLOW_HEADERS
    )
    balance_header: str | None = None
    for index in range(header_line + 1, len(lines)):
        raw_line = lines[index]
        stripped = raw_line.strip()
        if not stripped:
            continue
        compact = _compact(stripped)
        if compact.startswith("（二）") or "非经常性损益项目和金额" in compact:
            break
        if _is_column_header(compact):
            if pending:
                errors.append("PERIOD_TABLE_UNRECOGNIZED")
            pending = []
            pending_start = None
            if _is_balance_header(compact):
                active_section = "BALANCE_SHEET"
                active_headers = _BALANCE_SHEET_HEADERS
                balance_header = stripped
            else:
                active_section = "FLOW"
                active_headers = _Q3_FLOW_HEADERS if layout == "Q3_FOUR_COL" else _Q1_FLOW_HEADERS
            continue
        tokens = stripped.split()
        first_value = next(
            (position for position, token in enumerate(tokens) if _is_value_token(token)),
            None,
        )
        if first_value is None:
            if pending_start is None:
                pending_start = offsets[index]
            pending.append(stripped)
            continue
        label_part = " ".join(tokens[:first_value])
        full_label = "".join(pending) + label_part
        values = tokens[first_value:]
        start = pending_start if pending_start is not None else offsets[index]
        end = offsets[index] + len(raw_line.rstrip("\r\n"))
        quote = page[start:end]
        pending = []
        pending_start = None
        if not _compact(full_label):
            # Numeric note/continuation outside a labeled row is not table data.
            continue
        key = _match_metric_key(full_label)
        if key is None:
            continue
        found.add(key)
        if key in metrics:
            errors.append(f"{key}:DUPLICATE")
            continue
        built, cell_errors = _build_metric(
            key=key,
            label=full_label,
            values=values,
            layout=layout,
            active_section=active_section,
            active_headers=active_headers,
            page_number=page_number,
            start=start,
            end=end,
            quote=quote,
        )
        errors.extend(cell_errors)
        if built is not None:
            metrics[key] = built
    return metrics, found, balance_header, errors


def _currency(joined: str) -> tuple[str, CurrencySource]:
    # Any explicit RMB/CNY wording promotes the source flag; otherwise a
    # domestic A-share default is recorded but marked unverified.
    if "人民币" in joined or "CNY" in joined:
        return "CNY", "EXPLICIT_RMB_CNY"
    return "CNY", "DEFAULT_A_SHARE_CNY_UNVERIFIED"


def extract_quarterly_pdf(content: bytes) -> QuarterlyExtractionResult:
    """Extract identity, audit status and core metrics from one quarterly PDF."""
    raw_sha256 = hashlib.sha256(content).hexdigest()
    try:
        pages = read_pdf_pages(content)
    except Exception:
        return _failed_result(raw_sha256)
    errors: list[str] = []
    identity, identity_errors = _extract_identity(pages)
    errors.extend(identity_errors)
    unaudited, unaudited_quote, audit_errors = _extract_audit(pages)
    errors.extend(audit_errors)
    layout, period_header, header_position = _detect_layout(pages)
    metrics: dict[str, QuarterlyMetric] = {}
    balance_header: str | None = None
    if header_position is None:
        errors.append("PERIOD_HEADER")
    else:
        page_number, header_line = header_position
        metrics, found, balance_header, metric_errors = _parse_metrics(
            pages[page_number - 1], header_line, page_number, layout
        )
        errors.extend(metric_errors)
        for key in _REQUIRED_METRICS:
            if key not in found:
                errors.append(f"{key}:MISSING")
    currency, currency_source = _currency("\n".join(pages))
    unique_errors = tuple(dict.fromkeys(errors))
    return QuarterlyExtractionResult(
        extractor=EXTRACTOR_VERSION,
        raw_sha256=raw_sha256,
        page_count=len(pages),
        validation="FAIL" if unique_errors else "PASS",
        errors=unique_errors,
        identity=identity,
        unaudited=unaudited,
        unaudited_quote=unaudited_quote,
        currency=currency,
        currency_source=currency_source,
        period_header=period_header,
        balance_header=balance_header,
        layout=layout,
        metrics=metrics,
    )
