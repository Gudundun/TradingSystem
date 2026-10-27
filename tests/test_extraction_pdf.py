"""Narrow extraction contract over synthetic, explicitly non-real PDFs.

Every fixture is generated in memory by ``tests.fixtures.t04.pdf_factory`` and
carries a synthetic marker; no real BYD data or binary is stored in the repo.
"""

import hashlib
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from tests.fixtures.t04.pdf_factory import (
    DEFAULT_EXPLANATION,
    MARKER,
    make_no_text_pdf,
    make_pdf,
    truncated,
)
from trading_system.de.extraction import LABELS, cell, extract_pdf

ORIGINAL_NAMES = {
    "revenue": "营业收入",
    "net_profit": "归属于上市公司股东的净利润",
    "adjusted_profit": "归属于上市公司股东的扣除非经常性损益的净利润",
    "operating_cashflow": "经营活动产生的现金流量净额",
}
DEFAULTS = {
    "revenue": ("100.00", "80.00", "25.00%"),
    "net_profit": ("10.00", "8.00", "25.00%"),
    "adjusted_profit": ("9.00", "7.00", "28.57%"),
    "operating_cashflow": ("20.00", "15.00", "33.33%"),
}


def extracted(result: dict[str, Any], key: str) -> dict[str, Any]:
    field: dict[str, Any] = result["fields"][key]
    assert field["state"] == "EXTRACTED", (key, field)
    return field


def values(field: dict[str, Any]) -> list[str | None]:
    return [c["value"] for c in field["cells"]]


def test_synthetic_marker_is_a_real_extractable_text_layer() -> None:
    pdf = make_pdf()
    text = PdfReader(BytesIO(pdf)).pages[0].extract_text()
    assert MARKER in text
    assert "SYNTHETIC" in text and "NOT REAL BYD" in text
    result = extract_pdf(pdf)
    assert MARKER in result["pages"][0]
    assert result["validation"] == "PASS"
    assert result["errors"] == []


def test_factory_is_deterministic_invariant_mode() -> None:
    assert make_pdf() == make_pdf()
    assert make_pdf(revenue="1.00") != make_pdf(revenue="2.00")
    assert make_pdf(unit="万元") != make_pdf(unit="元")


def test_factory_output_is_byte_stable_across_processes() -> None:
    root = Path(__file__).resolve().parents[1]
    script = (
        "import hashlib;"
        "from tests.fixtures.t04.pdf_factory import make_pdf;"
        "print(hashlib.sha256(make_pdf()).hexdigest())"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        capture_output=True,
        check=True,
        text=True,
        timeout=120,
    )
    assert completed.stdout.strip() == hashlib.sha256(make_pdf()).hexdigest()


@pytest.mark.parametrize(("key", "triple"), list(DEFAULTS.items()))
def test_four_rows_keep_original_names_units_periods_and_cells(
    key: str, triple: tuple[str, str, str]
) -> None:
    result = extract_pdf(make_pdf())
    field = extracted(result, key)
    assert field["original_name"] == ORIGINAL_NAMES[key]
    assert ORIGINAL_NAMES[key] in LABELS[key]
    assert field["unit"] == "元"
    assert field["current_period"] == "2026Q1"
    assert field["prior_period"] == "2025Q1"
    assert [c["state"] for c in field["cells"]] == ["VALUE", "VALUE", "VALUE"]
    assert [c["raw"] for c in field["cells"]] == list(triple)
    assert values(field) == [triple[0], triple[1], triple[2].removesuffix("%")]
    assert field["cells"][2]["raw"].endswith("%")


@pytest.mark.parametrize("key", [*ORIGINAL_NAMES, "report_explanation", "unaudited"])
def test_every_field_span_slices_its_actual_page_text(key: str) -> None:
    result = extract_pdf(make_pdf())
    field = extracted(result, key) if key in ORIGINAL_NAMES else result["fields"][key]
    assert field["state"] == ("EXTRACTED" if key in ORIGINAL_NAMES else "VALUE")
    page = result["pages"][field["page"] - 1]
    assert 0 <= field["start"] < field["end"] <= len(page)
    assert page[field["start"] : field["end"]] == field["quote"]


def test_report_explanation_and_audit_status_are_exact() -> None:
    result = extract_pdf(make_pdf())
    explanation = result["fields"]["report_explanation"]
    assert explanation["value"] == DEFAULT_EXPLANATION
    assert explanation["quote"] == "报告说明：" + DEFAULT_EXPLANATION
    assert result["fields"]["unaudited"]["value"] is True
    assert result["fields"]["unaudited"]["quote"] == "本报告未经审计"

    audited = extract_pdf(make_pdf(unaudited=False))
    assert audited["fields"]["unaudited"]["value"] is False
    assert audited["fields"]["unaudited"]["state"] == "VALUE"
    assert audited["validation"] == "PASS"


def test_candidate_values_follow_the_actual_pdf_bytes() -> None:
    first = extract_pdf(make_pdf(revenue="111.11", prior="222.22", yoy="33.33%"))
    second = extract_pdf(make_pdf(revenue="999.99", prior="888.88", yoy="-12.50%"))
    first_row = extracted(first, "revenue")
    second_row = extracted(second, "revenue")
    assert values(first_row) == ["111.11", "222.22", "33.33"]
    assert values(second_row) == ["999.99", "888.88", "-12.50"]
    assert first_row["quote"] != second_row["quote"]
    assert values(extracted(first, "net_profit")) == values(extracted(second, "net_profit"))


def test_changing_one_row_leaves_other_rows_independent() -> None:
    result = extract_pdf(make_pdf(metrics={"net_profit": ("-5.50", "7.25", "-175.86%")}))
    assert values(extracted(result, "net_profit")) == ["-5.50", "7.25", "-175.86"]
    assert values(extracted(result, "revenue")) == ["100.00", "80.00", "25.00"]
    assert values(extracted(result, "adjusted_profit")) == ["9.00", "7.00", "28.57"]


@pytest.mark.parametrize("unit", ["元", "万元", "百万元", "亿元"])
def test_supported_units(unit: str) -> None:
    result = extract_pdf(make_pdf(unit=unit))
    assert result["validation"] == "PASS", result["errors"]
    assert extracted(result, "revenue")["unit"] == unit


def test_multipage_spans_track_the_real_page_number() -> None:
    pdf = make_pdf(page_breaks=("revenue", "adjusted_profit"), leading_blank_page=True)
    result = extract_pdf(pdf)
    assert len(result["pages"]) == 4
    assert result["pages"][0].strip() == ""
    for key in ORIGINAL_NAMES:
        field = extracted(result, key)
        page = result["pages"][field["page"] - 1]
        assert page[field["start"] : field["end"]] == field["quote"]
    assert extracted(result, "revenue")["page"] == 2
    assert extracted(result, "net_profit")["page"] == 3
    assert extracted(result, "operating_cashflow")["page"] == 4
    assert result["fields"]["unaudited"]["page"] == 4
    assert MARKER in result["pages"][1]


@pytest.mark.parametrize("key", list(ORIGINAL_NAMES))
def test_missing_row_is_explicit_and_fails_validation(key: str) -> None:
    result = extract_pdf(make_pdf(omit=key))
    assert result["fields"][key]["state"] == "MISSING"
    assert key + ":MISSING_OR_AMBIGUOUS" in result["errors"]
    assert result["validation"] == "FAIL"
    for other in ORIGINAL_NAMES:
        if other != key:
            assert result["fields"][other]["state"] == "EXTRACTED"


def test_all_rows_missing_still_keeps_six_field_slots() -> None:
    result = extract_pdf(make_pdf(omit=tuple(ORIGINAL_NAMES)))
    assert set(result["fields"]) == {*ORIGINAL_NAMES, "report_explanation", "unaudited"}
    for key in ORIGINAL_NAMES:
        assert result["fields"][key]["state"] == "MISSING"
    assert result["validation"] == "FAIL"


@pytest.mark.parametrize(
    ("section", "field", "state"),
    [
        ("revenue", "revenue", "AMBIGUOUS"),
        ("net_profit", "net_profit", "AMBIGUOUS"),
        ("adjusted_profit", "adjusted_profit", "AMBIGUOUS"),
        ("operating_cashflow", "operating_cashflow", "AMBIGUOUS"),
        ("explanation", "report_explanation", "MISSING_OR_AMBIGUOUS"),
        ("unaudited", "unaudited", "MISSING_OR_AMBIGUOUS"),
    ],
)
def test_duplicate_section_is_ambiguous_not_guessed(section: str, field: str, state: str) -> None:
    result = extract_pdf(make_pdf(duplicate=section))
    assert result["fields"][field]["state"] == state
    assert field + ":MISSING_OR_AMBIGUOUS" in result["errors"]
    assert result["validation"] == "FAIL"


def test_missing_explanation_and_audit_status_are_flagged() -> None:
    explanation = extract_pdf(make_pdf(omit="explanation"))
    assert explanation["fields"]["report_explanation"]["state"] == "MISSING_OR_AMBIGUOUS"
    assert "report_explanation:MISSING_OR_AMBIGUOUS" in explanation["errors"]

    audit = extract_pdf(make_pdf(omit="unaudited"))
    assert audit["fields"]["unaudited"]["state"] == "MISSING_OR_AMBIGUOUS"
    assert "unaudited:MISSING_OR_AMBIGUOUS" in audit["errors"]


def test_repeated_audit_statement_is_ambiguous() -> None:
    result = extract_pdf(make_pdf(duplicate="unaudited"))
    assert result["fields"]["unaudited"]["state"] == "MISSING_OR_AMBIGUOUS"


@pytest.mark.parametrize(
    ("token", "state"),
    [
        ("NULL", "NULL"),
        ("未披露", "UNDISCLOSED"),
        ("未知", "UNKNOWN"),
        ("不适用", "NOT_APPLICABLE"),
    ],
)
def test_explicit_non_value_cells_keep_their_own_state(token: str, state: str) -> None:
    result = extract_pdf(make_pdf(revenue=token))
    field = extracted(result, "revenue")
    first = field["cells"][0]
    assert first == {"state": state, "value": None, "raw": token}
    assert not any(e.startswith("revenue:") for e in result["errors"])
    assert values(field)[0] is None


def test_zero_is_a_value_and_never_null() -> None:
    result = extract_pdf(make_pdf(revenue="0", prior="0.00", yoy="0.00%"))
    field = extracted(result, "revenue")
    assert values(field) == ["0", "0.00", "0.00"]
    assert all(c["state"] == "VALUE" for c in field["cells"])
    assert result["validation"] == "PASS"


def test_grouped_and_negative_amounts_keep_original_raw_text() -> None:
    result = extract_pdf(make_pdf(revenue="-1,234.50", yoy="-175.86%"))
    field = extracted(result, "revenue")
    assert values(field) == ["-1234.50", "80.00", "-175.86"]
    assert [c["raw"] for c in field["cells"]] == ["-1,234.50", "80.00", "-175.86%"]
    assert result["validation"] == "PASS"


def test_false_audit_status_is_not_confused_with_missing() -> None:
    field: dict[str, Any] = extract_pdf(make_pdf(unaudited=False))["fields"]["unaudited"]
    assert field["value"] is False
    assert field["state"] == "VALUE"
    assert field["quote"] == "本报告已经审计"


@pytest.mark.parametrize(
    ("payload", "label"),
    [
        (b"", "empty bytes"),
        (b"not a pdf at all", "plain text"),
        (b'{"revenue": "100.00", "net_profit": "10.00"}', "JSON pretending to be a PDF"),
        (b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog\n", "truncated header"),
    ],
)
def test_non_pdf_bytes_fail_closed(payload: bytes, label: str) -> None:
    result = extract_pdf(payload)
    assert result["validation"] == "FAIL", label
    assert result["errors"] == ["PDF_PARSE_FAILED"], label
    assert result["fields"] == {}


def test_truncated_real_pdf_fails_closed() -> None:
    result = extract_pdf(truncated(make_pdf(), 0.6))
    assert result["errors"] == ["PDF_PARSE_FAILED"]
    assert result["validation"] == "FAIL"


def test_pdf_without_text_layer_fails_closed() -> None:
    result = extract_pdf(make_no_text_pdf())
    assert result["errors"] == ["PDF_PARSE_FAILED"]
    assert result["validation"] == "FAIL"
    assert result["pages"] == []


@pytest.mark.parametrize("unit", ["千元", "美元", "人民币元"])
def test_unsupported_unit_is_a_row_format_failure(unit: str) -> None:
    result = extract_pdf(make_pdf(unit=unit))
    assert result["validation"] == "FAIL"
    row = result["fields"]["revenue"]
    assert row["state"] == "FAILED"
    assert "revenue:ROW_FORMAT" in result["errors"]
    assert row["unit"] is None


def test_row_without_unit_fails_closed() -> None:
    result = extract_pdf(make_pdf(unit=None))
    row = result["fields"]["revenue"]
    assert row["unit"] is None
    assert row["state"] == "FAILED"
    assert "revenue:ROW_FORMAT" in result["errors"]


@pytest.mark.parametrize("header", [None, "本报告期 上年同期", "本期 上期 同比"])
def test_wrong_or_missing_period_header_fails(header: str | None) -> None:
    result = extract_pdf(make_pdf(header=header))
    assert "PERIOD_HEADER" in result["errors"]
    assert result["validation"] == "FAIL"
    for key in ORIGINAL_NAMES:
        assert result["fields"][key]["state"] == "EXTRACTED"


@pytest.mark.parametrize("token", ["002594", "2026-019", "2026年第一季度报告"])
def test_missing_identity_token_fails_document_identity(token: str) -> None:
    identity = "SYNTHETIC TEST ISSUER 2026年第一季度报告 公告编号：2026-019 证券代码：002594"
    assert token in identity
    shortened = identity.replace(token, "SYNTHETIC")
    result = extract_pdf(make_pdf(identity=shortened))
    assert "DOCUMENT_IDENTITY" in result["errors"]
    assert result["validation"] == "FAIL"


def test_identity_off_first_page_still_identified() -> None:
    pdf = make_pdf(leading_blank_page=True)
    result = extract_pdf(pdf)
    assert "DOCUMENT_IDENTITY" not in result["errors"]
    assert "002594" not in result["pages"][0]
    assert "002594" in result["pages"][1]


def test_yoy_without_percent_sign_is_rejected() -> None:
    result = extract_pdf(make_pdf(yoy="25.00"))
    assert "revenue:YOY_UNIT" in result["errors"]
    assert result["validation"] == "FAIL"
    assert extracted(result, "revenue")["state"] == "EXTRACTED"


def test_percentage_in_amount_column_is_rejected() -> None:
    # A percent amount is still parsed as a number but flagged as the wrong unit.
    result = extract_pdf(make_pdf(revenue="25.00%"))
    assert "revenue:AMOUNT_UNIT" in result["errors"]
    assert result["validation"] == "FAIL"


@pytest.mark.parametrize("revenue", ["100.00 80.00", "100.00 80.00 25.00% extra", ""])
def test_wrong_cell_count_is_a_row_format_failure(revenue: str) -> None:
    result = extract_pdf(make_pdf(revenue=revenue))
    row = result["fields"]["revenue"]
    assert row["state"] == "FAILED"
    assert "revenue:ROW_FORMAT" in result["errors"]


@pytest.mark.parametrize("key", list(ORIGINAL_NAMES))
def test_wrapped_row_is_not_guessed_across_lines(key: str) -> None:
    result = extract_pdf(make_pdf(split_rows=key))
    row = result["fields"][key]
    assert row["state"] == "FAILED"
    assert row["cells"] == []
    assert key + ":ROW_FORMAT" in result["errors"]
    assert result["validation"] == "FAIL"


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("100", {"state": "VALUE", "value": "100", "raw": "100"}),
        ("-5.50", {"state": "VALUE", "value": "-5.50", "raw": "-5.50"}),
        ("1,234.50", {"state": "VALUE", "value": "1234.50", "raw": "1,234.50"}),
        ("25.00%", {"state": "VALUE", "value": "25.00", "raw": "25.00%"}),
        ("0", {"state": "VALUE", "value": "0", "raw": "0"}),
        ("NULL", {"state": "NULL", "value": None, "raw": "NULL"}),
        ("未披露", {"state": "UNDISCLOSED", "value": None, "raw": "未披露"}),
        ("未知", {"state": "UNKNOWN", "value": None, "raw": "未知"}),
        ("不适用", {"state": "NOT_APPLICABLE", "value": None, "raw": "不适用"}),
        ("1,23", {"state": "FAILED", "value": None, "raw": "1,23"}),
        ("abc", {"state": "FAILED", "value": None, "raw": "abc"}),
        ("", {"state": "FAILED", "value": None, "raw": ""}),
        ("NaN", {"state": "FAILED", "value": None, "raw": "NaN"}),
        ("Infinity", {"state": "FAILED", "value": None, "raw": "Infinity"}),
    ],
)
def test_cell_states(token: str, expected: dict[str, Any]) -> None:
    assert cell(token) == expected
