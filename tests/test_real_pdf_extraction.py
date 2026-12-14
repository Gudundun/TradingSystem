"""Offline contract tests plus conditional real BYD quarterly PDF checks.

Offline cases monkeypatch ``read_pdf_pages`` so CI needs no external binary.
Real-PDF cases run only when the read-only inputs exist (``T19_PDF_DIR``).
"""

import os
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter

from trading_system.de import real_pdf_extraction
from trading_system.de.pdf_adapter import read_pdf_pages
from trading_system.de.real_pdf_extraction import (
    QuarterlyMetric,
    extract_quarterly_pdf,
)

REAL_DIR = Path(os.environ.get("T19_PDF_DIR", r"D:\TradingSystem_Development\t19-inputs"))
REAL_Q3 = REAL_DIR / "BYD_002594_2026Q3_official.pdf"
REAL_Q1 = REAL_DIR / "BYD_002594_2026Q1_official.pdf"
REAL_AVAILABLE = REAL_Q3.is_file() and REAL_Q1.is_file()
needs_real = pytest.mark.skipif(not REAL_AVAILABLE, reason="real BYD PDFs unavailable")


def _q3_pages() -> list[str]:
    page1 = (
        "比亚迪股份有限公司 2026 年第三季度报告\n"
        "1\n"
        "证券代码：002594                证券简称：比亚迪                公告编号：2026-045\n"
        "比亚迪股份有限公司\n"
        "2026 年第三季度报告\n"
        "重要内容提示：\n"
        "3.第三季度财务会计报告是否经过审计\n"
        "□是 \uf052否"
    )
    page2 = (
        "一、主要财务数据\n"
        "（一） 主要会计数据和财务指标\n"
        "公司是否需追溯调整或重述以前年度会计数据\n"
        "□是 \uf052否\n"
        " 本报告期 本报告期比上年同期增减 年初至报告期末 年初至报告期末比上年同期增减 \n"
        "营业收入（元） 221,488,251,000.00 13.59% 566,303,672,000.00 0.01% \n"
        "归属于上市公司股东的净\n"
        "利润（元） 10,019,570,000.00 28.08% 22,344,978,000.00 -4.24% \n"
        "归属于上市公司股东的扣\n"
        "除非经常性损益的净利润\n"
        "（元） \n"
        "8,630,450,000.00 25.25% 21,003,793,000.00 2.51% \n"
        "经营活动产生的现金流量\n"
        "净额（元） — — 54,469,572,000.00 33.36% \n"
        "基本每股收益（元/股） 1.10 29.41% 2.45 -4.30% \n"
        "稀释每股收益（元/股） 1.10 29.41% 2.45 -4.30% \n"
        "加权平均净资产收益率 3.86% 0.46% 8.72% -2.11% \n"
        " 本报告期末 上年度末 本报告期末比上年度末增减 \n"
        "总资产（元） 948,941,409,000.00 883,729,883,000.00 7.38% \n"
        "归属于上市公司股东的所\n"
        "有者权益（元） 266,053,519,000.00 246,274,606,000.00 8.03% \n"
        "（二） 非经常性损益项目和金额"
    )
    return [page1, page2, "公司第三季度财务会计报告未经审计。"]


def _q1_pages() -> list[str]:
    page1 = (
        "比亚迪股份有限公司 2026 年第一季度报告\n"
        "1\n"
        "证券代码：002594                证券简称：比亚迪                公告编号：2026-019\n"
        "比亚迪股份有限公司\n"
        "2026 年第一季度报告\n"
        "重要内容提示：\n"
        "3. 第一季度财务会计报告是否经审计\n"
        "□是 \uf052否"
    )
    page2 = (
        "一、主要财务数据\n"
        "（一） 主要会计数据和财务指标\n"
        "公司是否需追溯调整或重述以前年度会计数据\n"
        "□是 \uf052否\n"
        " 本报告期 上年同期 本报告期比上年同期增减（%） \n"
        "营业收入（元） 150,225,314,000.00 170,360,448,000.00 -11.82% \n"
        "归属于上市公司股东的净利润（元） 4,084,551,000.00 9,154,985,000.00 -55.38% \n"
        "归属于上市公司股东的扣除非经常性损\n"
        "益的净利润（元） 4,147,574,000.00 8,171,627,000.00 -49.24% \n"
        "经营活动产生的现金流量净额（元） 2,790,305,000.00 8,580,961,000.00 -67.48% \n"
        "基本每股收益（元/股） 0.4480 1.0391 -56.89% \n"
        "稀释每股收益（元/股） 0.4480 1.0391 -56.89% \n"
        "加权平均净资产收益率 1.65% 4.37% -2.72% \n"
        " 本报告期末 上年度末 本报告期末比上年度末增减（%） \n"
        "总资产（元） 902,076,965,000.00 883,729,883,000.00 2.08% \n"
        "归属于上市公司股东的所有者权益\n"
        "（元） 249,916,729,000.00 246,274,606,000.00 1.48% \n"
        "注：于 2025 年 7 月，本公司派发股票股利2,431,252,684 股，"
        "资本公积转增股本3,646,879,026 股。\n"
        "（二） 非经常性损益项目和金额"
    )
    return [page1, page2, "公司第一季度财务会计报告未经审计。"]


def _patch(monkeypatch: pytest.MonkeyPatch, pages: list[str]) -> None:
    def fake_read(_content: bytes) -> list[str]:
        return pages

    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", fake_read)


def _values(metric: QuarterlyMetric) -> tuple[str | None, ...]:
    cells = [metric.current, metric.prior_or_yoy]
    if metric.ytd is not None:
        cells.append(metric.ytd)
    if metric.ytd_yoy is not None:
        cells.append(metric.ytd_yoy)
    return tuple(cell.value for cell in cells)


def test_q3_four_column_wrapped_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-q3")
    assert result.validation == "PASS", result.errors
    assert result.errors == ()
    assert result.extractor == "cn-quarterly-pdf@1"
    assert result.page_count == 3
    assert result.layout == "Q3_FOUR_COL"
    assert result.period_header is not None
    assert "年初至报告期末" in result.period_header
    assert result.unaudited is True
    assert result.currency == "CNY"
    assert result.currency_source == "DEFAULT_A_SHARE_CNY_UNVERIFIED"
    identity = result.identity
    assert identity is not None
    assert identity.security_code == "002594"
    assert identity.security_name == "比亚迪"
    assert identity.announcement_no == "2026-045"
    assert identity.report_period == "2026Q3"
    assert identity.report_title == "2026年第三季度报告"
    assert identity.page == 1
    assert _values(result.metrics["revenue"]) == (
        "221488251000.00",
        "13.59",
        "566303672000.00",
        "0.01",
    )
    assert _values(result.metrics["net_profit"]) == (
        "10019570000.00",
        "28.08",
        "22344978000.00",
        "-4.24",
    )
    assert _values(result.metrics["adjusted_profit"]) == (
        "8630450000.00",
        "25.25",
        "21003793000.00",
        "2.51",
    )
    assert _values(result.metrics["total_assets"]) == (
        "948941409000.00",
        "883729883000.00",
        "7.38",
    )
    assert _values(result.metrics["equity"]) == (
        "266053519000.00",
        "246274606000.00",
        "8.03",
    )
    assert _values(result.metrics["basic_eps"]) == ("1.10", "29.41", "2.45", "-4.30")
    assert result.metrics["revenue"].unit == "元"
    assert result.metrics["basic_eps"].unit == "元/股"
    assert result.metrics["revenue"].page == 2
    for metric in result.metrics.values():
        assert pages[metric.page - 1][metric.start : metric.end] == metric.quote


def test_explicit_rmb_wording_promotes_currency_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = _q3_pages()
    pages[1] = pages[1] + "\n人民币普通股"
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-rmb")
    assert result.validation == "PASS", result.errors
    assert result.currency == "CNY"
    assert result.currency_source == "EXPLICIT_RMB_CNY"


def test_q3_undisclosed_cashflow_is_not_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, _q3_pages())
    result = extract_quarterly_pdf(b"offline-q3")
    assert result.validation == "PASS", result.errors
    cashflow = result.metrics["operating_cashflow"]
    assert cashflow.current.state == "UNDISCLOSED"
    assert cashflow.current.value is None
    assert cashflow.prior_or_yoy.state == "UNDISCLOSED"
    assert cashflow.prior_or_yoy.value is None
    assert cashflow.ytd is not None
    assert cashflow.ytd.state == "VALUE"
    assert cashflow.ytd.value == "54469572000.00"
    assert cashflow.ytd_yoy is not None
    assert cashflow.ytd_yoy.value == "33.36"


def test_q1_three_column_wrapped_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q1_pages()
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-q1")
    assert result.validation == "PASS", result.errors
    assert result.layout == "Q1_THREE_COL"
    assert result.period_header is not None
    assert "上年同期" in result.period_header
    identity = result.identity
    assert identity is not None
    assert identity.announcement_no == "2026-019"
    assert identity.report_period == "2026Q1"
    assert identity.report_title == "2026年第一季度报告"
    assert result.unaudited is True
    assert _values(result.metrics["revenue"]) == (
        "150225314000.00",
        "170360448000.00",
        "-11.82",
    )
    assert _values(result.metrics["net_profit"]) == (
        "4084551000.00",
        "9154985000.00",
        "-55.38",
    )
    assert _values(result.metrics["adjusted_profit"]) == (
        "4147574000.00",
        "8171627000.00",
        "-49.24",
    )
    assert _values(result.metrics["operating_cashflow"]) == (
        "2790305000.00",
        "8580961000.00",
        "-67.48",
    )
    assert _values(result.metrics["total_assets"]) == (
        "902076965000.00",
        "883729883000.00",
        "2.08",
    )
    assert _values(result.metrics["equity"]) == (
        "249916729000.00",
        "246274606000.00",
        "1.48",
    )
    assert _values(result.metrics["basic_eps"]) == ("0.4480", "1.0391", "-56.89")
    for metric in result.metrics.values():
        assert pages[metric.page - 1][metric.start : metric.end] == metric.quote


def test_audited_checkbox(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[0] = pages[0].replace("□是 \uf052否", "\uf052是 □否")
    pages[2] = pages[2].replace("未经审计", "已经审计")
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-audited")
    assert result.validation == "PASS", result.errors
    assert result.unaudited is False
    assert result.unaudited_quote is not None
    assert "是" in result.unaudited_quote


def test_ambiguous_audit_checkbox_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[0] = pages[0].replace("□是 \uf052否", "□是 □否")
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-ambiguous")
    assert result.validation == "FAIL"
    assert result.unaudited is None
    assert "UNAUDITED_MISSING_OR_AMBIGUOUS" in result.errors


def test_missing_audit_status_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[0] = pages[0].replace("□是 \uf052否", "")
    pages[2] = ""
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-no-audit")
    assert result.validation == "FAIL"
    assert result.unaudited is None
    assert "UNAUDITED_MISSING_OR_AMBIGUOUS" in result.errors


def test_missing_identity_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[0] = pages[0].replace(
        "证券代码：002594                证券简称：比亚迪                公告编号：2026-045\n",
        "",
    )
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-no-identity")
    assert result.validation == "FAIL"
    assert result.identity is None
    assert "DOCUMENT_IDENTITY" in result.errors


def test_missing_period_header_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[1] = pages[1].replace(
        " 本报告期 本报告期比上年同期增减 年初至报告期末 年初至报告期末比上年同期增减 \n",
        "",
    )
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-no-header")
    assert result.validation == "FAIL"
    assert result.layout == "UNKNOWN"
    assert result.period_header is None
    assert "PERIOD_HEADER" in result.errors
    assert result.metrics == {}


def test_missing_required_metric_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[1] = pages[1].replace(
        "营业收入（元） 221,488,251,000.00 13.59% 566,303,672,000.00 0.01% \n",
        "",
    )
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-no-revenue")
    assert result.validation == "FAIL"
    assert "revenue:MISSING" in result.errors
    assert "revenue" not in result.metrics


def test_malformed_number_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[1] = pages[1].replace("221,488,251,000.00", "221,488,251,000.0.0")
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-bad-number")
    assert result.validation == "FAIL"
    assert "revenue:VALUE_FORMAT" in result.errors
    assert result.metrics["revenue"].current.state == "FAILED"
    assert result.metrics["revenue"].current.value is None


def test_missing_percent_marker_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[1] = pages[1].replace("13.59%", "13.59")
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-bad-percent")
    assert result.validation == "FAIL"
    assert "revenue:YOY_UNIT" in result.errors


def test_wrong_column_count_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = _q3_pages()
    pages[1] = pages[1].replace(
        "净额（元） — — 54,469,572,000.00 33.36% ",
        "净额（元） — — 54,469,572,000.00 ",
    )
    _patch(monkeypatch, pages)
    result = extract_quarterly_pdf(b"offline-bad-columns")
    assert result.validation == "FAIL"
    assert "operating_cashflow:COLUMN_COUNT" in result.errors
    assert "operating_cashflow" not in result.metrics


def test_corrupt_pdf_fails_closed() -> None:
    result = extract_quarterly_pdf(b"not a pdf")
    assert result.validation == "FAIL"
    assert result.errors == ("PDF_PARSE_FAILED",)
    assert result.page_count == 0
    assert result.identity is None
    assert result.metrics == {}


def test_encrypted_pdf_fails_closed() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.encrypt("secret")
    buffer = BytesIO()
    writer.write(buffer)
    result = extract_quarterly_pdf(buffer.getvalue())
    assert result.validation == "FAIL"
    assert result.errors == ("PDF_PARSE_FAILED",)


@needs_real
def test_real_q3_byd_pdf() -> None:
    content = REAL_Q3.read_bytes()
    result = extract_quarterly_pdf(content)
    assert result.validation == "PASS", result.errors
    assert result.raw_sha256 == "89bbf1be2aaca2104330a41186c6fc2ac24d1dc8d5feb5b5f31e8355840130ec"
    assert result.page_count == 10
    assert result.layout == "Q3_FOUR_COL"
    assert result.currency == "CNY"
    assert result.currency_source == "EXPLICIT_RMB_CNY"
    identity = result.identity
    assert identity is not None
    assert identity.security_code == "002594"
    assert identity.security_name == "比亚迪"
    assert identity.announcement_no == "2026-045"
    assert identity.report_period == "2026Q3"
    assert identity.report_title == "2026年第三季度报告"
    assert result.unaudited is True
    assert result.unaudited_quote is not None
    assert "否" in result.unaudited_quote
    assert _values(result.metrics["revenue"]) == (
        "221488251000.00",
        "13.59",
        "566303672000.00",
        "0.01",
    )
    assert _values(result.metrics["net_profit"]) == (
        "10019570000.00",
        "28.08",
        "22344978000.00",
        "-4.24",
    )
    assert _values(result.metrics["adjusted_profit"]) == (
        "8630450000.00",
        "25.25",
        "21003793000.00",
        "2.51",
    )
    assert _values(result.metrics["total_assets"]) == (
        "948941409000.00",
        "883729883000.00",
        "7.38",
    )
    assert _values(result.metrics["equity"]) == (
        "266053519000.00",
        "246274606000.00",
        "8.03",
    )
    assert _values(result.metrics["basic_eps"]) == ("1.10", "29.41", "2.45", "-4.30")
    cashflow = result.metrics["operating_cashflow"]
    assert cashflow.current.state == "UNDISCLOSED"
    assert cashflow.prior_or_yoy.state == "UNDISCLOSED"
    assert cashflow.ytd is not None
    assert cashflow.ytd.value == "54469572000.00"
    assert cashflow.ytd_yoy is not None
    assert cashflow.ytd_yoy.value == "33.36"
    pages = read_pdf_pages(content)
    for metric in result.metrics.values():
        assert pages[metric.page - 1][metric.start : metric.end] == metric.quote


@needs_real
def test_real_q1_byd_pdf() -> None:
    content = REAL_Q1.read_bytes()
    result = extract_quarterly_pdf(content)
    assert result.validation == "PASS", result.errors
    assert result.raw_sha256 == "8e07bf9481c450daa0184c8bab218eb5b29f5587fc406116a911903852c0c907"
    assert result.page_count == 9
    assert result.layout == "Q1_THREE_COL"
    identity = result.identity
    assert identity is not None
    assert identity.security_code == "002594"
    assert identity.security_name == "比亚迪"
    assert identity.announcement_no == "2026-019"
    assert identity.report_period == "2026Q1"
    assert identity.report_title == "2026年第一季度报告"
    assert result.unaudited is True
    assert result.unaudited_quote is not None
    assert "否" in result.unaudited_quote
    assert _values(result.metrics["revenue"]) == (
        "150225314000.00",
        "170360448000.00",
        "-11.82",
    )
    assert _values(result.metrics["net_profit"]) == (
        "4084551000.00",
        "9154985000.00",
        "-55.38",
    )
    assert _values(result.metrics["adjusted_profit"]) == (
        "4147574000.00",
        "8171627000.00",
        "-49.24",
    )
    assert _values(result.metrics["operating_cashflow"]) == (
        "2790305000.00",
        "8580961000.00",
        "-67.48",
    )
    assert _values(result.metrics["total_assets"]) == (
        "902076965000.00",
        "883729883000.00",
        "2.08",
    )
    assert _values(result.metrics["equity"]) == (
        "249916729000.00",
        "246274606000.00",
        "1.48",
    )
    assert _values(result.metrics["basic_eps"]) == ("0.4480", "1.0391", "-56.89")
    assert result.balance_header is not None
    assert "本报告期末" in result.balance_header
    assert result.metrics["revenue"].section == "FLOW"
    assert result.metrics["revenue"].column_headers == (
        "本报告期",
        "上年同期",
        "本报告期比上年同期增减",
    )
    assert result.metrics["total_assets"].section == "BALANCE_SHEET"
    assert result.metrics["total_assets"].column_headers == (
        "本报告期末",
        "上年度末",
        "本报告期末比上年度末增减",
    )
    assert tuple(c.value for c in result.metrics["total_assets"].cells) == (
        "902076965000.00",
        "883729883000.00",
        "2.08",
    )
    pages = read_pdf_pages(content)
    for metric in result.metrics.values():
        assert pages[metric.page - 1][metric.start : metric.end] == metric.quote


def test_balance_sheet_metrics_fail_closed_without_header_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = _q3_pages()
    pages = [
        sample[0],
        "\n".join(line for line in sample[1].splitlines() if "本报告期末" not in line),
    ]
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _raw: pages)
    result = extract_quarterly_pdf(b"%PDF-no-balance-header")
    assert result.validation == "FAIL"
    assert "total_assets:SECTION_HEADER_MISMATCH" in result.errors
    assert "equity:SECTION_HEADER_MISMATCH" in result.errors
