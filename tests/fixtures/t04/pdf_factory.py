"""Deterministic synthetic PDFs for narrow extraction tests.

Every page carries an explicit synthetic marker. These are test bytes only:
nothing here represents real BYD financial data, and no PDF is written to the
repository. Generation uses reportlab's CID font ``STSong-Light`` so Chinese
text and table rows are a real, extractable text layer.
"""

from collections.abc import Iterable, Mapping
from io import BytesIO

from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped]
from reportlab.pdfbase import pdfmetrics  # type: ignore[import-untyped]
from reportlab.pdfbase.cidfonts import UnicodeCIDFont  # type: ignore[import-untyped]
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]

FONT = "STSong-Light"
MARKER = "SYNTHETIC TEST DATA / NOT REAL BYD FINANCIAL DATA / FIXTURE ONLY"
DEFAULT_EXPLANATION = "公司明确说明：合成测试，无真实财务事实。"
DEFAULT_HEADER = "本报告期 上年同期 同比"
DEFAULT_IDENTITY = "SYNTHETIC TEST ISSUER 2026年第一季度报告 公告编号：2026-019 证券代码：002594"

FIELD_LABELS = {
    "revenue": "营业收入",
    "net_profit": "归属于上市公司股东的净利润",
    "adjusted_profit": "归属于上市公司股东的扣除非经常性损益的净利润",
    "operating_cashflow": "经营活动产生的现金流量净额",
}
DEFAULT_METRICS = {
    "net_profit": ("10.00", "8.00", "25.00%"),
    "adjusted_profit": ("9.00", "7.00", "28.57%"),
    "operating_cashflow": ("20.00", "15.00", "33.33%"),
}
SECTIONS = (
    "currency",
    "identity",
    "header",
    "revenue",
    "net_profit",
    "adjusted_profit",
    "operating_cashflow",
    "explanation",
    "unaudited",
)

pdfmetrics.registerFont(UnicodeCIDFont(FONT))


def _names(value: str | Iterable[str]) -> set[str]:
    names = {value} if isinstance(value, str) else set(value)
    unknown = names - set(SECTIONS)
    if unknown:
        raise ValueError(f"Unknown sections: {sorted(unknown)}")
    return names


def make_pdf(
    *,
    revenue: str = "100.00",
    prior: str = "80.00",
    yoy: str = "25.00%",
    unit: str | None = "元",
    unaudited: bool = True,
    explanation: str | None = DEFAULT_EXPLANATION,
    omit: str | Iterable[str] = (),
    duplicate: str | Iterable[str] = (),
    header: str | None = DEFAULT_HEADER,
    metrics: Mapping[str, tuple[str, str, str]] | None = None,
    identity: str | bool = DEFAULT_IDENTITY,
    page_breaks: Iterable[str] = (),
    split_rows: str | Iterable[str] = (),
    leading_blank_page: bool = False,
    currency: str | None = None,
) -> bytes:
    """Build one synthetic report PDF as bytes.

    ``revenue``/``prior``/``yoy`` are the revenue row's three whitespace-separated
    cells; ``metrics`` overrides any of the four rows with ``(current, prior, yoy)``.
    ``omit`` and ``duplicate`` accept section names (see ``SECTIONS``). ``unit``
    is rendered as ``（unit）``; ``None`` renders no unit. ``identity=False``
    removes the identity line; any other string replaces it. ``page_breaks``
    starts a new page after each named section. ``split_rows`` puts a row's
    values on the line after its label (a wrapped table). ``leading_blank_page``
    prepends a page with no text layer.
    """
    omitted = _names(omit)
    duplicated = _names(duplicate)
    breaks = _names(page_breaks)
    wrapped = _names(split_rows)
    rows = {"revenue": (revenue, prior, yoy), **DEFAULT_METRICS}
    rows.update(metrics or {})

    lines: list[tuple[str, str]] = []
    if currency is not None:
        lines.append(("currency", "金额币种：" + currency))
    if identity is not False:
        lines.append(("identity", DEFAULT_IDENTITY if identity is True else identity))
    if header is not None:
        lines.append(("header", header))
    for key, label in FIELD_LABELS.items():
        if key in omitted:
            continue
        current, previous, growth = rows[key]
        suffix = "" if unit is None else f"（{unit}）"
        if key in wrapped:
            lines.append((key, f"{label}{suffix}"))
            lines.append((key, f" {current} {previous} {growth}"))
        else:
            lines.append((key, f"{label}{suffix} {current} {previous} {growth}"))
    if explanation is not None and "explanation" not in omitted:
        lines.append(("explanation", f"报告说明：{explanation}"))
    if "unaudited" not in omitted:
        lines.append(("unaudited", "本报告未经审计" if unaudited else "本报告已经审计"))
    expanded: list[tuple[str, str]] = []
    for key, line in lines:
        expanded.append((key, line))
        if key in duplicated:
            expanded.append((key, line))
    lines = expanded

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, invariant=1)
    cursor = [0.0]

    def start_page() -> None:
        pdf.setFont(FONT, 10)
        y = A4[1] - 40
        for text in (MARKER, ""):
            pdf.drawString(40, y, text)
            y -= 16
        cursor[0] = y

    def write(line: str) -> None:
        if cursor[0] < 60:
            pdf.showPage()
            start_page()
        pdf.drawString(40, cursor[0], line)
        cursor[0] -= 16

    if leading_blank_page:
        pdf.rect(40, 40, 200, 200, fill=1)
        pdf.showPage()
    start_page()
    for section, line in lines:
        write(line)
        if section in breaks:
            pdf.showPage()
            start_page()
    pdf.save()
    return buffer.getvalue()


def make_no_text_pdf() -> bytes:
    """One-page PDF with shapes only: no text layer and no synthetic marker text."""
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, invariant=1)
    pdf.rect(60, 400, 300, 300, fill=1)
    pdf.circle(220, 250, 80, fill=1)
    pdf.save()
    return buffer.getvalue()


def truncated(pdf: bytes, fraction: float = 0.5) -> bytes:
    """Cut the byte stream so the PDF trailer is missing."""
    if not 0 < fraction < 1:
        raise ValueError("fraction must be within (0, 1)")
    return pdf[: int(len(pdf) * fraction)]
