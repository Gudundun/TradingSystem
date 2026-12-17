"""Deterministic, industry-agnostic thematic research diagnosis engine."""

from trading_system.thematic_research.announcement_scanner import scan_announcements
from trading_system.thematic_research.audit_adapter import audit_diagnosis_card
from trading_system.thematic_research.engine import (
    evaluate_stock_card,
    evaluate_theme_board,
    export_card_markdown,
)
from trading_system.thematic_research.rubric import (
    DIAGNOSIS_REPORT_SCHEMA,
    RUBRIC_SCHEMA,
    RubricPack,
    list_rubrics,
    load_rubric,
    validate_rubric_dict,
)

__all__ = [
    "DIAGNOSIS_REPORT_SCHEMA",
    "RUBRIC_SCHEMA",
    "RubricPack",
    "audit_diagnosis_card",
    "evaluate_stock_card",
    "evaluate_theme_board",
    "export_card_markdown",
    "list_rubrics",
    "load_rubric",
    "scan_announcements",
    "validate_rubric_dict",
]
