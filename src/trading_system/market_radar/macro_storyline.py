"""IDEA-002 M3 macro storyline read-only adapter (zero network / zero writes).

Bridges IDEA-002 ``macro_storylines.sqlite`` / workbench JSON snapshots into
IDEA-010 deterministic policy scenarios plus IDEA-006 user event anchors.

Hard boundaries
---------------
* Strict read-only SQLite URI ``file:...?mode=ro&immutable=1``; no writes.
* Three-tier evidence isolation:
  - ``L1_OFFICIAL_FEDERAL_REGISTER`` / ``L1_OFFICIAL_SEC_EDGAR`` may be used as
    IDEA-010 ``ExecutionGate.evidence``.
  - ``L2_LEGISLATIVE_CLUE_PENDING_RULE`` is clue-only
    (``PENDING_ENACTING_RULE``) and never enters ``ExecutionGate.evidence``.
  - ``L3_A_SHARE_ANNOUNCEMENT_CHECK`` is company-side cross-check only.
* Strict PIT: same-day ``DATE`` precision is ``PIT_BLOCKED`` (never midnight);
  SEC UTC timestamps are converted to Asia/Shanghai; CNINFO dirty ``TIMESTAMP``
  metadata is explicitly downgraded to ``DATE`` when only ``00:00:00`` is
  present.
* Output is always ``status="PROPOSED"``, ``authority=False``,
  ``investment_value="UNKNOWN"``, ``conclude_alone_allowed=False``,
  ``advisory_only=True``.  User anchors never override ``supply_stage`` and
  never trigger automatic trim/sell (``auto_trim=False, auto_sell=False``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, cast

from trading_system.market_radar.policy_scenarios import (
    ActorConstraint,
    ExecutionGate,
    Exposure,
    GateAssessment,
    GateType,
    OfficialRef,
    PolicyState,
    PolicyVersion,
    Precision,
    build_policy_scenarios,
)

__all__ = [
    "GOVERNANCE_TAGS",
    "SHANGHAI_TZ",
    "TIER_L1_FR",
    "TIER_L1_SEC",
    "TIER_L2_LEGISLATIVE",
    "TIER_L3_ASHARE",
    "evaluate_macro_policy_context",
    "load_macro_storylines_from_sqlite",
    "load_macro_storylines_from_workbench",
    "load_user_policy_anchors",
]

SHANGHAI_TZ = timezone(timedelta(hours=8))
GOVERNANCE_TAGS: dict[str, Any] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "conclude_alone_allowed": False,
    "advisory_only": True,
}

TIER_L1_FR = "L1_OFFICIAL_FEDERAL_REGISTER"
TIER_L1_SEC = "L1_OFFICIAL_SEC_EDGAR"
TIER_L2_LEGISLATIVE = "L2_LEGISLATIVE_CLUE_PENDING_RULE"
TIER_L3_ASHARE = "L3_A_SHARE_ANNOUNCEMENT_CHECK"
L1_TIERS = frozenset({TIER_L1_FR, TIER_L1_SEC})
ALL_EVIDENCE_TIERS = frozenset({TIER_L1_FR, TIER_L1_SEC, TIER_L2_LEGISLATIVE, TIER_L3_ASHARE})

SOURCE_FEDERAL_REGISTER = "FEDERAL_REGISTER"
SOURCE_SEC_EDGAR = "SEC_EDGAR"
SOURCE_LEGISLATIVE_CLUE = "LEGISLATIVE_CLUE"
SOURCE_CNINFO_LINKED = "CNINFO_LINKED"

_INDUSTRY_KEYWORD_TOKENS: dict[str, tuple[str, ...]] = {
    "通信": ("telecom", "optical", "transceiver", "通信"),
    "光通信": ("optical", "photonics", "telecom", "光"),
    "电子": ("photonics", "optoelectronic", "optical", "pcb", "电子"),
    "半导体": ("photonics", "optoelectronic", "pcb", "半导体"),
    "元件": ("pcb", "optical", "元件"),
}


# --------------------------------------------------------------------------- #
# Generic helpers
# --------------------------------------------------------------------------- #
def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _optional_text(value: Any) -> str | None:
    text = _text(value)
    return text or None


def _as_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(cast(Mapping[str, Any], value))
    return {}


def _as_mapping_list(value: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if isinstance(value, list | tuple):
        for item in cast(Sequence[Any], value):
            if isinstance(item, Mapping):
                rows.append(dict(cast(Mapping[str, Any], item)))
    return rows


def _string_list(value: Any) -> list[str]:
    rows: list[str] = []
    if isinstance(value, list | tuple):
        for item in cast(Sequence[Any], value):
            text = _text(item)
            if text:
                rows.append(text)
    return rows


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _bool_from_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return False


def _parse_json_any(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): v for k, v in value.items()}
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed: Any = json.loads(value)
        except json.JSONDecodeError:
            return None
        return parsed
    return None


def _parse_json_mapping(value: Any) -> dict[str, Any]:
    parsed = _parse_json_any(value)
    if isinstance(parsed, Mapping):
        return {str(k): v for k, v in parsed.items()}
    return {}


def _parse_json_list(value: Any) -> list[Any]:
    parsed = _parse_json_any(value)
    if isinstance(parsed, list):
        return list(parsed)
    return []


def _code6(value: Any) -> str | None:
    if value is None:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if len(digits) >= 6:
        return digits[:6]
    return digits or None


def _parse_date_str(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_datetime_shanghai(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if not text or ("T" not in text and " " not in text):
            return None
        normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI_TZ)
    return dt.astimezone(SHANGHAI_TZ)


def _has_time_text(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    return ("T" in text or " " in text) and any(ch.isdigit() for ch in text)


def _end_of_day(as_of: date) -> datetime:
    return datetime.combine(as_of, time.max, tzinfo=SHANGHAI_TZ)


def _infer_source_system(doc_id: str) -> str:
    prefix = doc_id.split("::", 1)[0].lower() if doc_id else ""
    mapping = {
        "fr": SOURCE_FEDERAL_REGISTER,
        "sec": SOURCE_SEC_EDGAR,
        "clue": SOURCE_LEGISLATIVE_CLUE,
        "cninfo": SOURCE_CNINFO_LINKED,
    }
    return mapping.get(prefix, "UNKNOWN")


def _infer_evidence_tier(source_system: str) -> str:
    mapping = {
        SOURCE_FEDERAL_REGISTER: TIER_L1_FR,
        SOURCE_SEC_EDGAR: TIER_L1_SEC,
        SOURCE_LEGISLATIVE_CLUE: TIER_L2_LEGISLATIVE,
        SOURCE_CNINFO_LINKED: TIER_L3_ASHARE,
    }
    return mapping.get(source_system, "UNKNOWN")


# --------------------------------------------------------------------------- #
# Read-only loaders (zero network / zero writes)
# --------------------------------------------------------------------------- #
def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    resolved = db_path.resolve()
    uri = f"{resolved.as_uri()}?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    return con


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return cast(dict[str, Any], dict(row))


def _normalize_sqlite_doc(row: Mapping[str, Any]) -> dict[str, Any]:
    raw_obj = _parse_json_mapping(row.get("raw_json"))
    return {
        "doc_id": _text(row.get("doc_id")),
        "source_system": _text(row.get("source_system")),
        "evidence_tier": _text(row.get("evidence_tier")),
        "agency_or_issuer": _text(row.get("agency_or_issuer")),
        "doc_type": _text(row.get("doc_type")),
        "document_number": _text(row.get("document_number")),
        "title": _text(row.get("title")),
        "abstract": _optional_text(row.get("abstract")),
        "publication_date": _optional_text(row.get("publication_date")),
        "publication_precision": _text(row.get("publication_precision")) or "UNKNOWN",
        "effective_on": _optional_text(row.get("effective_on")),
        "html_url": _optional_text(row.get("html_url")),
        "pdf_url": _optional_text(row.get("pdf_url")),
        "body_fetch_status": _ok_status(row.get("body_fetch_status")),
        "body_char_count": _int_or_none(row.get("body_char_count")),
        "body_truncated_note": _optional_text(row.get("body_truncated_note")),
        "content_sha256": _text(row.get("content_sha256")),
        "raw_json": raw_obj,
    }


def _ok_status(value: Any) -> str | None:
    return _optional_text(value)


def _normalize_sqlite_storyline(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "storyline_id": _text(row.get("storyline_id")),
        "title": _text(row.get("title")),
        "category": _text(row.get("category")),
        "regime_stage": _text(row.get("regime_stage")),
        "transmission_direction": "UNKNOWN",
        "conclude_alone_allowed": False,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "summary_zh": _text(row.get("summary_zh")),
        "hypotheses": _parse_json_list(row.get("hypotheses_json")),
        "falsifiers": _parse_json_list(row.get("falsifiers_json")),
        "a_share_check": _parse_json_list(row.get("a_share_check_json")),
        "events": [],
    }


def _normalize_sqlite_screening(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "screening_id": _text(row.get("screening_id")),
        "doc_id": _text(row.get("doc_id")),
        "target_id": _text(row.get("target_id")),
        "target_name_zh": _text(row.get("target_name_zh")),
        "target_category": _text(row.get("target_category")),
        "stock_code": _optional_text(row.get("stock_code")),
        "patterns": _string_list(_parse_json_list(row.get("patterns_json"))),
        "matched": _bool_from_value(row.get("matched")),
        "match_count": _int_or_none(row.get("match_count")) or 0,
        "matched_terms": _string_list(_parse_json_list(row.get("matched_terms_json"))),
        "excerpts": _string_list(_parse_json_list(row.get("excerpts_json"))),
        "screened_at": _optional_text(row.get("screened_at")),
    }


def load_macro_storylines_from_sqlite(db_path: Path) -> dict[str, Any]:
    """Read-only load of an IDEA-002 ``macro_storylines.sqlite`` snapshot."""

    path = Path(db_path)
    if not path.exists():
        return {"available": False, "reason": "DB_NOT_FOUND", "source_path": str(path)}
    try:
        con = _connect_readonly(path)
    except sqlite3.Error as exc:
        return {
            "available": False,
            "reason": f"SQLITE_CONNECT_ERROR: {exc}",
            "source_path": str(path),
        }
    try:
        doc_rows = con.execute("SELECT * FROM official_docs ORDER BY doc_id").fetchall()
        story_rows = con.execute("SELECT * FROM storylines ORDER BY storyline_id").fetchall()
        event_rows = con.execute(
            "SELECT * FROM storyline_events ORDER BY storyline_id, event_date, doc_id"
        ).fetchall()
        screen_rows = con.execute(
            "SELECT * FROM entity_screening_results ORDER BY screening_id"
        ).fetchall()
        ledger_rows = con.execute("SELECT * FROM sync_ledger ORDER BY task_key").fetchall()
    except sqlite3.Error as exc:
        return {
            "available": False,
            "reason": f"SQLITE_READ_ERROR: {exc}",
            "source_path": str(path),
        }
    finally:
        con.close()

    docs = [_normalize_sqlite_doc(_row_dict(row)) for row in doc_rows]
    storylines = [_normalize_sqlite_storyline(_row_dict(row)) for row in story_rows]
    stories_by_id: dict[str, dict[str, Any]] = {
        item["storyline_id"]: item for item in storylines if item["storyline_id"]
    }
    for row in event_rows:
        event = _row_dict(row)
        sid = _text(event.get("storyline_id"))
        target_story = stories_by_id.get(sid)
        if target_story is None:
            continue
        events_list = cast(list[Any], target_story["events"])
        events_list.append(
            {
                "storyline_id": sid,
                "doc_id": _text(event.get("doc_id")),
                "evidence_tier": _text(event.get("evidence_tier")),
                "event_date": _optional_text(event.get("event_date")),
                "role_in_storyline": _text(event.get("role_in_storyline")),
                "note_zh": _text(event.get("note_zh")),
            }
        )
    screenings = [_normalize_sqlite_screening(_row_dict(row)) for row in screen_rows]
    sync_ledger = [_row_dict(row) for row in ledger_rows]
    return {
        "schema": "idea002.macro-storyline-store@0.1",
        "available": True,
        "source_kind": "SQLITE",
        "source_path": str(path),
        "governance": dict(GOVERNANCE_TAGS),
        "storylines": storylines,
        "official_docs": docs,
        "entity_screening_results": screenings,
        "sync_ledger": sync_ledger,
        "coverage": {
            "official_doc_count": len(docs),
            "storyline_count": len(storylines),
            "storyline_event_count": len(event_rows),
            "entity_screening_result_count": len(screenings),
            "sync_ledger_count": len(sync_ledger),
        },
    }


def _infer_precision_from_workbench(row: Mapping[str, Any], source_system: str) -> str:
    explicit = _text(row.get("publication_precision")).upper()
    if explicit in {"TIMESTAMP", "DATE"}:
        return explicit
    pub = _optional_text(row.get("publication_date")) or _optional_text(row.get("event_date"))
    if pub and _has_time_text(pub) and _parse_datetime_shanghai(pub) is not None:
        return "TIMESTAMP"
    if source_system == SOURCE_CNINFO_LINKED:
        return "DATE"
    return "DATE" if pub else "UNKNOWN"


def load_macro_storylines_from_workbench(json_path: Path) -> dict[str, Any]:
    """Load a ``macro_storyline_workbench_*.json`` snapshot in the same shape."""

    path = Path(json_path)
    if not path.exists():
        return {"available": False, "reason": "JSON_NOT_FOUND", "source_path": str(path)}
    try:
        raw_obj: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "reason": f"JSON_READ_ERROR: {exc}",
            "source_path": str(path),
        }
    if not isinstance(raw_obj, Mapping):
        return {
            "available": False,
            "reason": "INVALID_WORKBENCH_JSON",
            "source_path": str(path),
        }
    payload = dict(cast(Mapping[str, Any], raw_obj))

    timeline = _as_mapping_list(payload.get("timeline"))
    docs: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    for row in timeline:
        doc_id = _text(row.get("doc_id"))
        if not doc_id:
            continue
        source_system = _text(row.get("source_system")) or _infer_source_system(doc_id)
        evidence_tier = _text(row.get("evidence_tier")) or _infer_evidence_tier(source_system)
        pub_date = _optional_text(row.get("publication_date")) or _optional_text(
            row.get("event_date")
        )
        docs.append(
            {
                "doc_id": doc_id,
                "source_system": source_system,
                "evidence_tier": evidence_tier,
                "agency_or_issuer": _text(row.get("agency_or_issuer")),
                "doc_type": _text(row.get("doc_type")),
                "document_number": _text(row.get("document_number")),
                "title": _text(row.get("title")),
                "abstract": _optional_text(row.get("abstract")),
                "publication_date": pub_date,
                "publication_precision": _infer_precision_from_workbench(row, source_system),
                "effective_on": _optional_text(row.get("effective_on")),
                "html_url": _optional_text(row.get("html_url")),
                "pdf_url": _optional_text(row.get("pdf_url")),
                "body_fetch_status": _optional_text(row.get("body_fetch_status")),
                "body_char_count": _int_or_none(row.get("body_char_count")),
                "body_truncated_note": _optional_text(row.get("body_truncated_note")),
                "content_sha256": _text(row.get("content_sha256")),
                "raw_json": {},
            }
        )
        events.append(
            {
                "doc_id": doc_id,
                "evidence_tier": evidence_tier,
                "event_date": _optional_text(row.get("event_date")),
                "role_in_storyline": _text(row.get("role_in_storyline")),
                "note_zh": _text(row.get("note_zh")),
            }
        )

    audit = _as_mapping(payload.get("entity_list_2026_26009_audit"))
    audit_number = _text(audit.get("document_number"))
    audit_doc_id: str | None = None
    for doc in docs:
        if audit_number and _text(doc.get("document_number")) == audit_number:
            audit_doc_id = _text(doc.get("doc_id"))
            break
    if audit_doc_id is None and audit_number:
        audit_doc_id = f"fr::{audit_number}"
        docs.append(
            {
                "doc_id": audit_doc_id,
                "source_system": SOURCE_FEDERAL_REGISTER,
                "evidence_tier": TIER_L1_FR,
                "agency_or_issuer": "Commerce Department; Industry and Security Bureau",
                "doc_type": "Rule",
                "document_number": audit_number,
                "title": _text(audit.get("title")),
                "abstract": None,
                "publication_date": _optional_text(audit.get("publication_date")),
                "publication_precision": "DATE",
                "effective_on": _optional_text(audit.get("effective_on")),
                "html_url": _optional_text(audit.get("html_url")),
                "pdf_url": None,
                "body_fetch_status": _optional_text(audit.get("body_fetch_status")),
                "body_char_count": _int_or_none(audit.get("body_char_count")),
                "body_truncated_note": None,
                "content_sha256": "",
                "raw_json": {},
            }
        )

    screenings: list[dict[str, Any]] = []
    if audit_doc_id:
        for row in _as_mapping_list(audit.get("screening_table")):
            target_id = _text(row.get("target_id"))
            if not target_id:
                continue
            screenings.append(
                {
                    "screening_id": f"{audit_doc_id}::{target_id}",
                    "doc_id": audit_doc_id,
                    "target_id": target_id,
                    "target_name_zh": _text(row.get("target_name_zh")),
                    "target_category": _text(row.get("target_category")),
                    "stock_code": _optional_text(row.get("stock_code")),
                    "patterns": [],
                    "matched": _bool_from_value(row.get("matched")),
                    "match_count": _int_or_none(row.get("match_count")) or 0,
                    "matched_terms": _string_list(row.get("matched_terms")),
                    "excerpts": _string_list(row.get("excerpts")),
                    "screened_at": _optional_text(payload.get("generated_at")),
                }
            )

    raw_story = _as_mapping(payload.get("storyline"))
    storylines: list[dict[str, Any]] = []
    if raw_story:
        storylines.append(
            {
                "storyline_id": _text(raw_story.get("storyline_id")),
                "title": _text(raw_story.get("title")),
                "category": _text(raw_story.get("category")),
                "category_zh": _text(raw_story.get("category_zh")),
                "regime_stage": _text(raw_story.get("regime_stage")),
                "regime_stage_zh": _text(raw_story.get("regime_stage_zh")),
                "transmission_direction": "UNKNOWN",
                "conclude_alone_allowed": False,
                "status": "PROPOSED",
                "authority": False,
                "investment_value": "UNKNOWN",
                "summary_zh": _text(raw_story.get("summary_zh")),
                "hypotheses": _as_mapping_list(raw_story.get("hypotheses")),
                "falsifiers": _string_list(raw_story.get("falsifiers")),
                "a_share_check": _as_mapping_list(raw_story.get("a_share_check")),
                "events": events,
            }
        )

    coverage = _as_mapping(payload.get("official_source_coverage"))
    return {
        "schema": _text(payload.get("schema")) or "idea002.macro-storyline-workbench@0.1",
        "available": True,
        "source_kind": "WORKBENCH_JSON",
        "source_path": str(path),
        "governance": dict(GOVERNANCE_TAGS),
        "storylines": storylines,
        "official_docs": docs,
        "entity_screening_results": screenings,
        "sync_ledger": [],
        "official_source_coverage": coverage,
        "coverage": {
            "official_doc_count": len(docs),
            "storyline_count": len(storylines),
            "storyline_event_count": len(events),
            "entity_screening_result_count": len(screenings),
            "sync_ledger_count": 0,
        },
    }


def load_user_policy_anchors(json_path: Path) -> list[dict[str, Any]]:
    """Read-only load of IDEA-006 user manual anchor events (``events`` list)."""

    path = Path(json_path)
    if not path.exists():
        return []
    try:
        raw_obj: Any = json.loads(path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return []
    raw_events: Any
    if isinstance(raw_obj, Mapping):
        raw_events = cast(Mapping[str, Any], raw_obj).get("events", [])
    elif isinstance(raw_obj, list):
        raw_events = raw_obj
    else:
        return []
    if not isinstance(raw_events, list):
        return []
    anchors: list[dict[str, Any]] = []
    for item in raw_events:
        if isinstance(item, Mapping):
            anchors.append(dict(item))
    return anchors


# --------------------------------------------------------------------------- #
# PIT normalization
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class _NormalizedDoc:
    doc_id: str
    source_system: str
    evidence_tier: str
    title: str
    agency_or_issuer: str
    doc_type: str
    document_number: str
    effective_on: date | None
    html_url: str | None
    raw_publication_date: str | None
    precision: str
    published_at: date | datetime | None
    pit_state: str
    pit_detail: str
    content_sha256: str
    role_in_storyline: str = ""
    event_date: str | None = None
    note_zh: str = ""


@dataclass(frozen=True)
class _NormalizedStoryline:
    raw: dict[str, Any]
    events: tuple[tuple[dict[str, Any], _NormalizedDoc], ...]


def _pit_for_value(
    value: date | datetime | None, precision: str, as_of_date: date
) -> tuple[str, str]:
    if value is None:
        return ("PIT_UNKNOWN", "TIMESTAMP_MISSING")
    if precision == "TIMESTAMP" and isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=SHANGHAI_TZ)
        dt = dt.astimezone(SHANGHAI_TZ)
        if dt > _end_of_day(as_of_date):
            return ("PIT_VIOLATION", "AFTER_CUTOFF")
        detail = (
            "SAME_DAY_TIMESTAMP_WITHIN_CUTOFF"
            if dt.date() == as_of_date
            else "BEFORE_CUTOFF_TIMESTAMP"
        )
        return ("PIT_OK", detail)
    value_date = value.date() if isinstance(value, datetime) else value
    if value_date > as_of_date:
        return ("PIT_VIOLATION", "AFTER_CUTOFF")
    if value_date == as_of_date:
        return ("PIT_BLOCKED", "SAME_DAY_DATE_AMBIGUOUS")
    return ("PIT_OK", "BEFORE_CUTOFF_DATE")


def _resolve_cninfo_timing(
    pub_text: str | None,
    precision_raw: str,
    raw_json: Mapping[str, Any],
    doc_id: str,
    notes: list[str],
) -> tuple[date | datetime | None, str]:
    declared_ts = precision_raw in {"TIMESTAMP", "SECOND", "MINUTE", "HOUR"}
    first_public = _optional_text(raw_json.get("first_public_at"))
    if declared_ts:
        dt = _parse_datetime_shanghai(first_public) if first_public else None
        if dt is not None:
            if dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0:
                notes.append(
                    f"{doc_id}: CNINFO_LINKED 声明 TIMESTAMP 但 first_public_at 为 00:00:00，"
                    "已显式降级为 DATE 精度并执行同日阻断校验"
                )
                return (dt.date(), "DATE")
            return (dt, "TIMESTAMP")
        dt = _parse_datetime_shanghai(pub_text)
        if dt is not None:
            if dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0:
                notes.append(
                    f"{doc_id}: CNINFO_LINKED 声明 TIMESTAMP 但 publication_date 为 00:00:00，"
                    "已显式降级为 DATE 精度并执行同日阻断校验"
                )
                return (dt.date(), "DATE")
            return (dt, "TIMESTAMP")
        date_val = _parse_date_str(pub_text) or _parse_date_str(first_public)
        if date_val is not None:
            notes.append(
                f"{doc_id}: CNINFO_LINKED 声明 TIMESTAMP 但无可用非零时间，"
                "已显式降级为 DATE 精度并执行同日阻断校验"
            )
            return (date_val, "DATE")
        return (None, "UNKNOWN")
    if precision_raw == "DATE":
        date_val = _parse_date_str(pub_text) or _parse_date_str(first_public)
        return (date_val, "DATE" if date_val is not None else "UNKNOWN")
    if _has_time_text(pub_text):
        dt = _parse_datetime_shanghai(pub_text)
        if dt is not None:
            if dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0:
                notes.append(f"{doc_id}: CNINFO_LINKED 时间戳为 00:00:00，已显式降级为 DATE 精度")
                return (dt.date(), "DATE")
            return (dt, "TIMESTAMP")
    date_val = _parse_date_str(pub_text) or _parse_date_str(first_public)
    if date_val is not None:
        return (date_val, "DATE")
    return (None, "UNKNOWN")


def _resolve_sec_timing(
    pub_text: str | None,
    precision_raw: str,
    raw_json: Mapping[str, Any],
    doc_id: str,
    notes: list[str],
) -> tuple[date | datetime | None, str]:
    text = pub_text
    if not _has_time_text(text):
        acceptance = _optional_text(raw_json.get("acceptanceDateTime"))
        if acceptance and _has_time_text(acceptance):
            text = acceptance
    dt = _parse_datetime_shanghai(text)
    if dt is not None:
        return (dt, "TIMESTAMP")
    date_val = _parse_date_str(pub_text)
    if date_val is not None:
        if precision_raw in {"TIMESTAMP", "SECOND", "MINUTE", "HOUR"}:
            notes.append(
                f"{doc_id}: SEC_EDGAR 声明 TIMESTAMP 但缺少有效 UTC 时间戳，已降级为 DATE 精度"
            )
        return (date_val, "DATE")
    return (None, "UNKNOWN")


def _resolve_generic_timing(
    pub_text: str | None,
    precision_raw: str,
    doc_id: str,
    notes: list[str],
) -> tuple[date | datetime | None, str]:
    if precision_raw in {"TIMESTAMP", "SECOND", "MINUTE", "HOUR"}:
        dt = _parse_datetime_shanghai(pub_text)
        if dt is not None:
            return (dt, "TIMESTAMP")
        date_val = _parse_date_str(pub_text)
        if date_val is not None:
            notes.append(f"{doc_id}: 声明 TIMESTAMP 但仅有日期，已降级为 DATE 精度")
            return (date_val, "DATE")
        return (None, "UNKNOWN")
    if precision_raw == "DATE":
        date_val = _parse_date_str(pub_text)
        return (date_val, "DATE" if date_val is not None else "UNKNOWN")
    if _has_time_text(pub_text):
        dt = _parse_datetime_shanghai(pub_text)
        if dt is not None:
            return (dt, "TIMESTAMP")
    date_val = _parse_date_str(pub_text)
    if date_val is not None:
        return (date_val, "DATE")
    return (None, "UNKNOWN")


def _normalize_document(
    raw_doc: Mapping[str, Any],
    *,
    event: Mapping[str, Any] | None,
    as_of_date: date,
    notes: list[str],
) -> _NormalizedDoc:
    event_map = event or {}
    doc_id = _text(raw_doc.get("doc_id")) or _text(event_map.get("doc_id"))
    source_system = _text(raw_doc.get("source_system")) or _infer_source_system(doc_id)
    evidence_tier = (
        _text(raw_doc.get("evidence_tier"))
        or _text(event_map.get("evidence_tier"))
        or _infer_evidence_tier(source_system)
    )
    raw_json = _parse_json_mapping(raw_doc.get("raw_json")) or _parse_json_mapping(
        raw_doc.get("raw")
    )
    pub_text = _optional_text(raw_doc.get("publication_date")) or _optional_text(
        event_map.get("event_date")
    )
    precision_raw = _text(raw_doc.get("publication_precision")).upper()
    if source_system == SOURCE_CNINFO_LINKED:
        value, precision = _resolve_cninfo_timing(pub_text, precision_raw, raw_json, doc_id, notes)
    elif source_system == SOURCE_SEC_EDGAR:
        value, precision = _resolve_sec_timing(pub_text, precision_raw, raw_json, doc_id, notes)
    else:
        value, precision = _resolve_generic_timing(pub_text, precision_raw, doc_id, notes)
    pit_state, pit_detail = _pit_for_value(value, precision, as_of_date)
    return _NormalizedDoc(
        doc_id=doc_id,
        source_system=source_system,
        evidence_tier=evidence_tier,
        title=_text(raw_doc.get("title")),
        agency_or_issuer=_text(raw_doc.get("agency_or_issuer")),
        doc_type=_text(raw_doc.get("doc_type")),
        document_number=_text(raw_doc.get("document_number")),
        effective_on=_parse_date_str(raw_doc.get("effective_on")),
        html_url=_optional_text(raw_doc.get("html_url")),
        raw_publication_date=pub_text,
        precision=precision,
        published_at=value,
        pit_state=pit_state,
        pit_detail=pit_detail,
        content_sha256=_text(raw_doc.get("content_sha256")),
        role_in_storyline=_text(event_map.get("role_in_storyline")),
        event_date=_optional_text(event_map.get("event_date")),
        note_zh=_text(event_map.get("note_zh")),
    )


def _doc_summary(doc: _NormalizedDoc) -> dict[str, Any]:
    published_iso: str | None = None
    if doc.published_at is not None:
        published_iso = doc.published_at.isoformat()
    return {
        "doc_id": doc.doc_id,
        "source_system": doc.source_system,
        "evidence_tier": doc.evidence_tier,
        "agency_or_issuer": doc.agency_or_issuer,
        "doc_type": doc.doc_type,
        "document_number": doc.document_number,
        "title": doc.title,
        "publication_date_raw": doc.raw_publication_date,
        "normalized_precision": doc.precision,
        "normalized_published_at": published_iso,
        "effective_on": doc.effective_on.isoformat() if doc.effective_on else None,
        "html_url": doc.html_url,
        "pit_state": doc.pit_state,
        "pit_detail": doc.pit_detail,
        "role_in_storyline": doc.role_in_storyline,
        "event_date": doc.event_date,
        "note_zh": doc.note_zh,
    }


def _prepare_storylines(
    payload: Mapping[str, Any], as_of_date: date, notes: list[str]
) -> list[_NormalizedStoryline]:
    docs_payload = _as_mapping_list(payload.get("official_docs"))
    docs_by_id: dict[str, dict[str, Any]] = {}
    for doc in docs_payload:
        doc_id = _text(doc.get("doc_id"))
        if doc_id:
            docs_by_id[doc_id] = doc
    result: list[_NormalizedStoryline] = []
    for raw_story in _as_mapping_list(payload.get("storylines")):
        norm_events: list[tuple[dict[str, Any], _NormalizedDoc]] = []
        seen: set[str] = set()
        for event in _as_mapping_list(raw_story.get("events")):
            doc_id = _text(event.get("doc_id"))
            raw_doc = docs_by_id.get(doc_id) if doc_id else None
            if raw_doc is None:
                embedded = event.get("doc")
                if isinstance(embedded, Mapping):
                    raw_doc = dict(cast(Mapping[str, Any], embedded))
                else:
                    raw_doc = dict(event)
            doc_id_final = doc_id or _text(raw_doc.get("doc_id"))
            if not doc_id_final or doc_id_final in seen:
                continue
            seen.add(doc_id_final)
            doc_input = dict(raw_doc)
            doc_input.setdefault("doc_id", doc_id_final)
            normalized = _normalize_document(
                doc_input, event=event, as_of_date=as_of_date, notes=notes
            )
            norm_events.append((event, normalized))
        result.append(_NormalizedStoryline(raw=dict(raw_story), events=tuple(norm_events)))
    return result


# --------------------------------------------------------------------------- #
# Storyline policy/scenario build
# --------------------------------------------------------------------------- #
def _policy_precision(doc: _NormalizedDoc) -> Precision:
    if doc.precision == "TIMESTAMP":
        return Precision.SECOND
    if doc.precision == "DATE":
        return Precision.DATE
    return Precision.UNKNOWN


def _to_official_ref(doc: _NormalizedDoc) -> OfficialRef:
    locator = doc.html_url or f"{doc.source_system}:{doc.document_number or doc.doc_id}"
    return OfficialRef(
        ref_id=f"ref::{doc.doc_id}",
        source_id=doc.source_system or "UNKNOWN",
        locator=locator,
        published_at=doc.published_at,
        precision=_policy_precision(doc),
        sha256=doc.content_sha256,
        source_version=doc.doc_type,
    )


def _map_regime_stage_to_state(regime_stage: str) -> PolicyState:
    upper = regime_stage.upper()
    if "WITHDRAW" in upper:
        return PolicyState.WITHDRAWN
    if "IMPLEMENTED" in upper:
        return PolicyState.IMPLEMENTED
    if "PENDING_IMPLEMENTING" in upper or "PENDING_RULE" in upper:
        return PolicyState.PASSED
    if "EFFECTIVE" in upper and "PENDING" not in upper:
        return PolicyState.EFFECTIVE
    if "PASSED" in upper or "ENACT" in upper:
        return PolicyState.PASSED
    if "PROPOSED" in upper:
        return PolicyState.PROPOSED
    if "BLOCK" in upper:
        return PolicyState.BLOCKED
    if "REVIEW" in upper or "ESCALAT" in upper or "ACTIVE" in upper or "ONGOING" in upper:
        return PolicyState.UNDER_REVIEW
    return PolicyState.UNKNOWN


def _build_gates(
    *,
    policy_domain: str,
    l1_docs: Sequence[_NormalizedDoc],
    l2_docs: Sequence[_NormalizedDoc],
    hit_l1_docs: Sequence[_NormalizedDoc],
) -> tuple[ExecutionGate, ...]:
    del l1_docs
    hit_refs = tuple(_to_official_ref(doc) for doc in hit_l1_docs if doc.evidence_tier in L1_TIERS)
    gates: list[ExecutionGate] = []
    if hit_refs:
        gates.append(
            ExecutionGate(
                gate_id="GATE_AUTHORITY",
                gate_type=GateType.AUTHORITY,
                assessment=GateAssessment.VERIFIED_POWER,
                required=True,
                policy_domain=policy_domain,
                evidence=hit_refs,
                note=(
                    "L1 官方原件直接点名相关主体（仅证明官方点名，不代表经济结果必然，"
                    "也不构成交易结论）"
                ),
            )
        )
    else:
        gates.append(
            ExecutionGate(
                gate_id="GATE_AUTHORITY",
                gate_type=GateType.AUTHORITY,
                assessment=GateAssessment.INSUFFICIENT,
                required=True,
                policy_domain=policy_domain,
                evidence=(),
                note=(
                    "权限门槛缺少点名相关主体的 L1 官方证据，判定 INSUFFICIENT；L2 线索不得充当证据"
                ),
            )
        )
    if l2_docs:
        gates.append(
            ExecutionGate(
                gate_id="GATE_ENACTING_RULE",
                gate_type=GateType.PROCEDURAL,
                assessment=GateAssessment.NEEDS_NEGOTIATION_OR_APPROPRIATION,
                required=True,
                policy_domain=policy_domain,
                evidence=(),
                note=(
                    f"存在 {len(l2_docs)} 条 L2 待刊登执行细则线索"
                    "（PENDING_ENACTING_RULE），尚未形成 L1 正式规则；未进入 evidence"
                ),
            )
        )
    elif hit_refs:
        gates.append(
            ExecutionGate(
                gate_id="GATE_ENACTING_RULE",
                gate_type=GateType.PROCEDURAL,
                assessment=GateAssessment.VERIFIED_POWER,
                required=True,
                policy_domain=policy_domain,
                evidence=hit_refs,
                note="L1 官方规则已直接涉及相关主体",
            )
        )
    else:
        gates.append(
            ExecutionGate(
                gate_id="GATE_ENACTING_RULE",
                gate_type=GateType.PROCEDURAL,
                assessment=GateAssessment.INSUFFICIENT,
                required=True,
                policy_domain=policy_domain,
                evidence=(),
                note="缺少 L1 执行细则证据",
            )
        )
    gates.append(
        ExecutionGate(
            gate_id="GATE_TIMING",
            gate_type=GateType.TIMING,
            assessment=GateAssessment.INSUFFICIENT,
            required=True,
            policy_domain=policy_domain,
            evidence=(),
            note="执行时间表尚未由 L1 官方原件确认",
        )
    )
    return tuple(gates)


def _make_version(
    *,
    storyline_id: str,
    doc: _NormalizedDoc | None,
    jurisdiction: str,
    policy_domain: str,
    state: PolicyState,
    gates: tuple[ExecutionGate, ...],
    announced_at: date | None,
    effective_at: date | None,
) -> PolicyVersion:
    version_id = f"{storyline_id}::v::{doc.doc_id if doc is not None else 'NO_L1_DOC'}"
    return PolicyVersion(
        version_id=version_id,
        policy_id=storyline_id,
        jurisdiction=jurisdiction,
        policy_domain=policy_domain,
        state=state,
        official_ref=_to_official_ref(doc) if doc is not None else None,
        announced_at=announced_at,
        announced_precision=Precision.DATE if announced_at is not None else Precision.UNKNOWN,
        effective_at=effective_at,
        effective_precision=Precision.DATE if effective_at is not None else Precision.UNKNOWN,
        gates=gates,
        previous_version_id=None,
        branch_weight=None,
        epu_index=None,
        asserted_inevitable=False,
        economic_claims=(),
        note=(
            "IDEA-002 M3 官方故事线适配版本（严格 PIT；L2 线索不作执行门槛证据；不宣称必然实施）"
            if doc is not None
            else "缺少 L1 官方原件引用，版本无效（不下沉为已实施）"
        ),
    )


def _screening_summary(row: Mapping[str, Any]) -> dict[str, Any]:
    excerpts = [item[:240] for item in _string_list(row.get("excerpts"))[:2]]
    return {
        "screening_id": _text(row.get("screening_id")),
        "doc_id": _text(row.get("doc_id")),
        "target_id": _text(row.get("target_id")),
        "target_name_zh": _text(row.get("target_name_zh")),
        "target_category": _text(row.get("target_category")),
        "stock_code": _optional_text(row.get("stock_code")),
        "matched": _bool_from_value(row.get("matched")),
        "match_count": _int_or_none(row.get("match_count")) or 0,
        "matched_terms": _string_list(row.get("matched_terms"))[:10],
        "excerpts": excerpts,
    }


def _industry_keyword_tokens(industry: str | None) -> list[str]:
    if not industry:
        return []
    tokens: list[str] = []
    lowered = industry.strip().lower()
    if lowered:
        tokens.append(lowered)
    for key, aliases in _INDUSTRY_KEYWORD_TOKENS.items():
        if key in industry:
            tokens.extend(aliases)
    deduped: list[str] = []
    for token in tokens:
        item = token.strip().lower()
        if item and item not in deduped:
            deduped.append(item)
    return deduped


def _screening_industry_keyword_match(
    row: Mapping[str, Any], industry: str | None, pilot_supply_sector: str | None
) -> bool:
    tokens = _industry_keyword_tokens(industry) + _industry_keyword_tokens(pilot_supply_sector)
    if not tokens:
        return False
    parts = [
        _text(row.get("target_id")),
        _text(row.get("target_name_zh")),
        _text(row.get("target_category")),
        " ".join(_string_list(row.get("patterns"))),
        " ".join(_string_list(row.get("matched_terms"))),
    ]
    haystack = " ".join(parts).lower()
    return any(token in haystack for token in tokens)


def _industry_name_match(industry: str, targets: Sequence[str]) -> bool:
    candidate = industry.strip()
    if not candidate:
        return False
    for target in targets:
        name = target.strip()
        if name and (name == candidate or name in candidate or candidate in name):
            return True
    return False


def _analyze_storyline_target(
    storyline: Mapping[str, Any],
    *,
    screening_rows: Sequence[Mapping[str, Any]],
    doc_ids: set[str],
    code: str | None,
    industry: str | None,
    pilot_supply_sector: str | None,
) -> dict[str, Any]:
    code_norm = _code6(code)
    mapped_hypotheses: list[dict[str, Any]] = []
    for hyp in _as_mapping_list(storyline.get("hypotheses")):
        mapped = _string_list(hyp.get("mapped_subjects"))
        if code_norm is not None and any(_code6(item) == code_norm for item in mapped):
            mapped_hypotheses.append(
                {
                    "hypothesis_id": _text(hyp.get("hypothesis_id")),
                    "branch_zh": _text(hyp.get("branch_zh")),
                    "mapped_subjects": mapped,
                    "necessary_conditions": _string_list(hyp.get("necessary_conditions")),
                    "current_evidence_status_zh": _text(hyp.get("current_evidence_status_zh")),
                }
            )
    a_share_entries: list[dict[str, Any]] = []
    for entry in _as_mapping_list(storyline.get("a_share_check")):
        if code_norm is not None and _code6(entry.get("code")) == code_norm:
            a_share_entries.append(dict(entry))

    relevant_screenings: list[dict[str, Any]] = []
    code_screen_rows: list[dict[str, Any]] = []
    industry_keyword_rows: list[dict[str, Any]] = []
    zero_hit_rows: list[dict[str, Any]] = []
    screening_direct_hit = False
    for row in screening_rows:
        row_doc = _text(row.get("doc_id"))
        if row_doc not in doc_ids:
            continue
        row_code_match = code_norm is not None and _code6(row.get("stock_code")) == code_norm
        keyword_match = _screening_industry_keyword_match(row, industry, pilot_supply_sector)
        if not row_code_match and not keyword_match:
            continue
        item = _screening_summary(row)
        item["code_match"] = row_code_match
        item["industry_keyword_match"] = keyword_match
        relevant_screenings.append(item)
        if row_code_match:
            code_screen_rows.append(item)
        if keyword_match:
            industry_keyword_rows.append(item)
        if bool(item.get("matched")):
            screening_direct_hit = True
        else:
            zero_hit_rows.append(item)

    storyline_mapping_hit = bool(mapped_hypotheses)
    a_share_check_matched = bool(a_share_entries)
    policy_mapping_active = storyline_mapping_hit or screening_direct_hit
    matched = policy_mapping_active or a_share_check_matched
    match_bases: list[str] = []
    if storyline_mapping_hit:
        match_bases.append("MAPPED_SUBJECT")
    if screening_direct_hit:
        match_bases.append("SCREENING_DIRECT_HIT")
    if a_share_check_matched:
        match_bases.append("A_SHARE_CHECK_RECORD")
    if zero_hit_rows:
        match_bases.append("SCREENING_ZERO_HIT")
    return {
        "matched": matched,
        "policy_mapping_active": policy_mapping_active,
        "storyline_mapping_hit": storyline_mapping_hit,
        "screening_direct_hit": screening_direct_hit,
        "a_share_check_matched": a_share_check_matched,
        "match_bases": match_bases,
        "mapped_hypotheses": mapped_hypotheses,
        "a_share_check": a_share_entries,
        "screening_rows": relevant_screenings,
        "code_screen_rows": code_screen_rows,
        "industry_keyword_rows": industry_keyword_rows,
        "zero_hit_rows": zero_hit_rows,
        "hit_doc_ids": sorted(
            {_text(item.get("doc_id")) for item in relevant_screenings if bool(item.get("matched"))}
        ),
    }


def _clue_entry(doc: _NormalizedDoc) -> dict[str, Any]:
    item = _doc_summary(doc)
    item["clue_state"] = "PENDING_ENACTING_RULE"
    return item


# --------------------------------------------------------------------------- #
# IDEA-006 user event anchors
# --------------------------------------------------------------------------- #
def _anchor_pit_state(
    precision: str, first_public_at: str | None, as_of_date: date
) -> tuple[str, str]:
    if not first_public_at:
        return ("PIT_UNKNOWN", "FIRST_PUBLIC_AT_MISSING")
    if precision == "DATE":
        parsed = _parse_date_str(first_public_at)
        if parsed is None:
            return ("PIT_UNKNOWN", "UNPARSEABLE_DATE")
        if parsed > as_of_date:
            return ("PIT_BLOCKED", "FUTURE_FIRST_PUBLIC")
        if parsed == as_of_date:
            return ("PIT_BLOCKED", "SAME_DAY_DATE_AMBIGUOUS")
        return ("PIT_OK", "DATE_STRICTLY_BEFORE_CUTOFF_DATE")
    if precision == "TIMESTAMP":
        parsed_dt = _parse_datetime_shanghai(first_public_at)
        if parsed_dt is None:
            return ("PIT_UNKNOWN", "UNPARSEABLE_TIMESTAMP")
        if parsed_dt > _end_of_day(as_of_date):
            return ("PIT_BLOCKED", "FUTURE_FIRST_PUBLIC")
        return ("PIT_OK", "FIRST_PUBLIC_AT_OR_BEFORE_CUTOFF")
    return ("PIT_UNKNOWN", "UNKNOWN_PRECISION")


def _evaluate_user_anchors(
    extra_anchors: Sequence[Mapping[str, Any]] | None,
    as_of_date: date,
    *,
    industry_candidates: Sequence[str],
    code: str | None,
) -> dict[str, Any]:
    code_norm = _code6(code)
    anchors_out: list[dict[str, Any]] = []
    active: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    matched_active: list[dict[str, Any]] = []
    matched_blocked: list[dict[str, Any]] = []
    for raw_anchor in extra_anchors or []:
        if not isinstance(raw_anchor, Mapping):
            continue
        anchor = dict(raw_anchor)
        event_id = _text(anchor.get("event_id")) or "UNKNOWN_ANCHOR"
        precision = _text(anchor.get("time_precision")).upper() or "UNKNOWN"
        first_public = _optional_text(anchor.get("first_public_at")) or _optional_text(
            anchor.get("occurred_at")
        )
        declared = _text(anchor.get("pit_status")).upper()
        if declared == "PIT_BLOCKED":
            pit_state = "PIT_BLOCKED"
            pit_reason = _text(anchor.get("pit_reason")) or "DECLARED_PIT_BLOCKED"
        else:
            pit_state, pit_reason = _anchor_pit_state(precision, first_public, as_of_date)
        active_flag = pit_state == "PIT_OK"
        targets = _string_list(anchor.get("target_industries"))
        target_codes = _string_list(anchor.get("target_codes")) + _string_list(
            anchor.get("stock_codes")
        )
        matched_basis: list[str] = []
        for candidate in industry_candidates:
            if candidate and _industry_name_match(candidate, targets):
                label = f"INDUSTRY:{candidate}"
                if label not in matched_basis:
                    matched_basis.append(label)
        if code_norm is not None and any(_code6(item) == code_norm for item in target_codes):
            matched_basis.append(f"CODE:{code_norm}")
        matched_target = bool(matched_basis)
        direction = _text(anchor.get("transmission_direction")) or "UNKNOWN"
        item: dict[str, Any] = {
            "event_id": event_id,
            "anchor_entity": _text(anchor.get("anchor_entity")) or event_id,
            "source_schema": _text(anchor.get("source_schema")) or "industry.anchor-event@0.1",
            "seed_label": _text(anchor.get("seed_label")) or "USER_MANUAL_REAL_EVENT",
            "occurred_at": _optional_text(anchor.get("occurred_at")),
            "first_public_at": first_public,
            "time_precision": precision,
            "pit_state": pit_state,
            "pit_reason": pit_reason,
            "active": active_flag,
            "matched_target": matched_target,
            "matched_basis": matched_basis,
            "target_industries": targets,
            "transmission_direction": direction,
            "source_family": _text(anchor.get("source_family")) or "UNKNOWN",
            "summary": _text(anchor.get("summary")),
            "conclude_alone_allowed": False,
            "advisory_only": True,
            "auto_trim": False,
            "auto_sell": False,
            "supply_stage_override": False,
            "status": "PROPOSED",
        }
        anchors_out.append(item)
        if active_flag:
            active.append(item)
        else:
            blocked.append(item)
        if matched_target:
            if active_flag:
                matched_active.append(item)
            else:
                matched_blocked.append(item)

    matched_active_bearish = any(
        item["transmission_direction"].upper() == "BEARISH" for item in matched_active
    )
    matched_active_bullish = any(
        item["transmission_direction"].upper() == "BULLISH" for item in matched_active
    )
    return {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "conclude_alone_allowed": False,
        "advisory_only": True,
        "as_of_date": as_of_date.isoformat(),
        "cutoff_mode": "END_OF_DAY",
        "anchors": anchors_out,
        "active": active,
        "blocked": blocked,
        "matched_active": matched_active,
        "matched_blocked": matched_blocked,
        "active_count": len(active),
        "blocked_count": len(blocked),
        "matched_active_count": len(matched_active),
        "matched_blocked_count": len(matched_blocked),
        "matched_active_bearish": matched_active_bearish,
        "matched_active_bullish": matched_active_bullish,
        "auto_trim": False,
        "auto_sell": False,
        "supply_stage_override": False,
        "governance": {
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "advisory_only": True,
        },
    }


# --------------------------------------------------------------------------- #
# Public evaluator
# --------------------------------------------------------------------------- #
def _build_coverage_gaps(
    docs: Sequence[_NormalizedDoc], *, source_kind: str, has_sync_ledger: bool
) -> list[str]:
    gaps: list[str] = []
    has_domestic_l1 = any(
        doc.evidence_tier in L1_TIERS
        and (
            "中国" in doc.title
            or "China" in doc.title
            or "商务部" in doc.agency_or_issuer
            or "人民银行" in doc.agency_or_issuer
            or "国务院" in doc.agency_or_issuer
            or "发改委" in doc.agency_or_issuer
        )
        for doc in docs
    )
    if not has_domestic_l1:
        gaps.append(
            "国内部委/央行原件尚未入库，当前 L1 原件主要为 FR/SEC，国内政策仅 L2 线索/人工台账"
        )
    if any(doc.evidence_tier == TIER_L2_LEGISLATIVE for doc in docs):
        gaps.append(
            "L2 立法/部委线索尚未刊登正式执行细则，仅按线索态 "
            "PENDING_ENACTING_RULE 隔离展示，不进入 L1 执行门槛证据"
        )
    if source_kind == "WORKBENCH_JSON":
        gaps.append(
            "工作台 JSON 快照未保留 SEC 原始 UTC 时间戳与 CNINFO first_public_at，"
            "时间精度按日期处理"
        )
        if not has_sync_ledger:
            gaps.append("工作台 JSON 快照不包含同步台账 sync_ledger，无法核对抓取完整性")
    if source_kind not in {"SQLITE", "WORKBENCH_JSON"}:
        gaps.append("宏观故事线原件来源未知，证据完整性未核验")
    if not docs:
        gaps.append("未找到任何官方原件记录")
    return gaps


def _storyline_policy_score(
    policy_payload: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if policy_payload is None:
        return {
            "policy_state_at_cutoff": "UNKNOWN",
            "declared_state": "UNKNOWN",
            "implementation_assessment": "UNKNOWN",
            "transition_validation": "UNKNOWN",
            "three_clocks": {},
            "implementation_gates": [],
            "inevitability": {},
            "scenario_branches": [],
            "unknowns_policy": [],
        }
    return {
        "policy_state_at_cutoff": policy_payload.get("state_at_cutoff"),
        "declared_state": policy_payload.get("declared_state"),
        "implementation_assessment": policy_payload.get("implementation_assessment"),
        "transition_validation": policy_payload.get("transition_validation"),
        "three_clocks": policy_payload.get("three_clocks", {}),
        "implementation_gates": policy_payload.get("implementation_gates", []),
        "inevitability": policy_payload.get("inevitability", {}),
        "scenario_branches": policy_payload.get("scenario_branches", []),
        "unknowns_policy": policy_payload.get("unknowns", []),
    }


def evaluate_macro_policy_context(
    storylines_payload: Mapping[str, Any] | None,
    as_of_date: str,
    code: str | None = None,
    industry: str | None = None,
    pilot_supply_sector: str | None = None,
    extra_anchors: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Pure adapter returning IDEA-010 policy scenarios plus exposure hints."""

    as_of = _parse_date_str(as_of_date)
    if as_of is None:
        raise ValueError(f"invalid as_of_date: {as_of_date!r}; expected YYYY-MM-DD")
    as_of_text = as_of.isoformat()

    payload_map: dict[str, Any] = {}
    unavailable_reason: str | None = None
    source_path: str | None = None
    source_schema: str | None = None
    if storylines_payload is None:
        source_available = False
        source_kind = "NONE"
        unavailable_reason = "STORYLINES_NOT_PROVIDED"
    else:
        payload_map = _as_mapping(storylines_payload)
        source_kind = _text(payload_map.get("source_kind")) or "UNKNOWN"
        source_path = _optional_text(payload_map.get("source_path"))
        source_schema = _optional_text(payload_map.get("schema"))
        available_flag = bool(payload_map.get("available", True))
        has_content = bool(
            _as_mapping_list(payload_map.get("storylines"))
            or _as_mapping_list(payload_map.get("official_docs"))
        )
        source_available = available_flag and has_content
        if not source_available:
            unavailable_reason = _text(payload_map.get("reason")) or (
                "NO_STORYLINES" if available_flag else "UNAVAILABLE"
            )

    normalization_notes: list[str] = []
    prepared: list[_NormalizedStoryline] = []
    if source_available:
        prepared = _prepare_storylines(payload_map, as_of, normalization_notes)

    screening_rows = _as_mapping_list(payload_map.get("entity_screening_results"))
    analyses: list[dict[str, Any]] = []
    for storyline in prepared:
        doc_ids = {doc.doc_id for _, doc in storyline.events}
        analyses.append(
            _analyze_storyline_target(
                storyline.raw,
                screening_rows=screening_rows,
                doc_ids=doc_ids,
                code=code,
                industry=industry,
                pilot_supply_sector=pilot_supply_sector,
            )
        )

    actors: list[ActorConstraint] = []
    versions: list[PolicyVersion] = []
    exposures: list[Exposure] = []
    storyline_role_docs: dict[str, dict[str, list[_NormalizedDoc]]] = {}

    for storyline, analysis in zip(prepared, analyses, strict=True):
        raw_story = storyline.raw
        storyline_id = _text(raw_story.get("storyline_id")) or "UNKNOWN_STORYLINE"
        policy_domain = _text(raw_story.get("category")) or "UNKNOWN"
        regime_stage = _text(raw_story.get("regime_stage"))
        state = _map_regime_stage_to_state(regime_stage)

        l1_docs: list[_NormalizedDoc] = []
        l2_docs: list[_NormalizedDoc] = []
        l3_docs: list[_NormalizedDoc] = []
        unknown_docs: list[_NormalizedDoc] = []
        announced_dates: list[date] = []
        for _event, doc in storyline.events:
            if doc.evidence_tier in L1_TIERS:
                l1_docs.append(doc)
            elif doc.evidence_tier == TIER_L2_LEGISLATIVE:
                l2_docs.append(doc)
            elif doc.evidence_tier == TIER_L3_ASHARE:
                l3_docs.append(doc)
            else:
                unknown_docs.append(doc)
            event_date: date | None = None
            if isinstance(doc.published_at, datetime):
                event_date = doc.published_at.date()
            elif isinstance(doc.published_at, date):
                event_date = doc.published_at
            if event_date is None:
                event_date = _parse_date_str(doc.event_date)
            if event_date is not None:
                announced_dates.append(event_date)
        storyline_role_docs[storyline_id] = {
            "l1": l1_docs,
            "l2": l2_docs,
            "l3": l3_docs,
            "unknown": unknown_docs,
        }
        announced_at = min(announced_dates) if announced_dates else None
        effective_at: date | None = None
        sorted_l1 = sorted(
            l1_docs,
            key=lambda doc: (
                doc.published_at.isoformat() if doc.published_at is not None else "",
                doc.doc_id,
            ),
        )
        for doc in reversed(sorted_l1):
            if doc.effective_on is not None:
                effective_at = doc.effective_on
                break

        hit_doc_ids = set(cast(list[str], analysis.get("hit_doc_ids", [])))
        hit_l1_docs = [doc for doc in l1_docs if doc.doc_id in hit_doc_ids]
        gates = _build_gates(
            policy_domain=policy_domain,
            l1_docs=l1_docs,
            l2_docs=l2_docs,
            hit_l1_docs=hit_l1_docs,
        )
        jurisdiction = (
            "US"
            if any(
                doc.source_system in {SOURCE_FEDERAL_REGISTER, SOURCE_SEC_EDGAR} for doc in l1_docs
            )
            else "UNKNOWN"
        )
        actor_id = f"ACTOR::{storyline_id}"
        actors.append(
            ActorConstraint(
                actor_id=actor_id,
                name=f"{storyline_id} 官方发布机构（未单独核验权限约束）",
                jurisdiction=jurisdiction,
                party_label="",
                authority_domains=(),
                authority_evidence=(),
                constraints=(),
                note="政党标签仅记录不用于预测；权限约束未单独核验",
            )
        )
        if l1_docs:
            for doc in l1_docs:
                versions.append(
                    _make_version(
                        storyline_id=storyline_id,
                        doc=doc,
                        jurisdiction=jurisdiction,
                        policy_domain=policy_domain,
                        state=state,
                        gates=gates,
                        announced_at=announced_at,
                        effective_at=effective_at,
                    )
                )
        else:
            versions.append(
                _make_version(
                    storyline_id=storyline_id,
                    doc=None,
                    jurisdiction=jurisdiction,
                    policy_domain=policy_domain,
                    state=state,
                    gates=gates,
                    announced_at=announced_at,
                    effective_at=effective_at,
                )
            )
        if code is not None and bool(analysis.get("matched")):
            exposures.append(
                Exposure(
                    exposure_id=f"EXP::{storyline_id}::{_code6(code) or 'TARGET'}",
                    entity_ref=code,
                    policy_id=storyline_id,
                    note=(
                        "无 affected_amount/total_amount/币种/期间，敞口占比保持 UNKNOWN，"
                        "不编造利润影响数"
                    ),
                )
            )

    cutoff_dt = _end_of_day(as_of)
    scenario_set = build_policy_scenarios(actors, versions, exposures, cutoff_dt)
    policy_scenarios = scenario_set.to_dict()

    policies_by_id: dict[str, dict[str, Any]] = {}
    for policy in _as_mapping_list(policy_scenarios.get("policies")):
        pid = _text(policy.get("policy_id"))
        if pid:
            policies_by_id[pid] = policy
    pit_rejected_all = _as_mapping_list(policy_scenarios.get("pit_rejected_versions"))
    invalid_all = _as_mapping_list(policy_scenarios.get("invalid_versions"))

    storyline_summaries: list[dict[str, Any]] = []
    pending_storylines: list[str] = []
    three_clocks_map: dict[str, Any] = {}
    all_doc_map: dict[str, _NormalizedDoc] = {}
    for storyline, analysis in zip(prepared, analyses, strict=True):
        raw_story = storyline.raw
        storyline_id = _text(raw_story.get("storyline_id")) or "UNKNOWN_STORYLINE"
        docs_by_role = storyline_role_docs.get(storyline_id, {})
        l1_docs = docs_by_role.get("l1", [])
        l2_docs = docs_by_role.get("l2", [])
        l3_docs = docs_by_role.get("l3", [])
        unknown_docs = docs_by_role.get("unknown", [])
        for doc in [*l1_docs, *l2_docs, *l3_docs, *unknown_docs]:
            all_doc_map.setdefault(doc.doc_id, doc)
        pending_clues = [_clue_entry(doc) for doc in l2_docs]
        regime_stage = _text(raw_story.get("regime_stage"))
        has_pending = bool(pending_clues) or "PENDING" in regime_stage.upper()
        policy_payload = policies_by_id.get(storyline_id)
        score = _storyline_policy_score(policy_payload)
        state_at_cutoff = str(score.get("policy_state_at_cutoff") or "UNKNOWN")
        if has_pending and state_at_cutoff not in {"WITHDRAWN", "BLOCKED"}:
            pending_storylines.append(storyline_id)
        if policy_payload is not None:
            three_clocks_map[storyline_id] = score.get("three_clocks", {})
        pit_rejected_for_story = [
            row for row in pit_rejected_all if _text(row.get("policy_id")) == storyline_id
        ]
        invalid_for_story = [
            row for row in invalid_all if _text(row.get("policy_id")) == storyline_id
        ]
        storyline_summaries.append(
            {
                "status": "PROPOSED",
                "authority": False,
                "investment_value": "UNKNOWN",
                "conclude_alone_allowed": False,
                "advisory_only": True,
                "storyline_id": storyline_id,
                "title": _text(raw_story.get("title")),
                "category": _text(raw_story.get("category")),
                "category_zh": _text(raw_story.get("category_zh")),
                "regime_stage": regime_stage,
                "regime_stage_zh": _text(raw_story.get("regime_stage_zh")),
                "transmission_direction": "UNKNOWN",
                "summary_zh": _text(raw_story.get("summary_zh")),
                "policy_id": storyline_id,
                "hypotheses": _as_mapping_list(raw_story.get("hypotheses")),
                "falsifiers": _string_list(raw_story.get("falsifiers")),
                "a_share_check": _as_mapping_list(raw_story.get("a_share_check")),
                "policy_state_at_cutoff": state_at_cutoff,
                "declared_state": score.get("declared_state"),
                "implementation_assessment": score.get("implementation_assessment"),
                "transition_validation": score.get("transition_validation"),
                "three_clocks": score.get("three_clocks", {}),
                "implementation_gates": score.get("implementation_gates", []),
                "inevitability": score.get("inevitability", {}),
                "scenario_branches": score.get("scenario_branches", []),
                "unknowns_policy": score.get("unknowns_policy", []),
                "pending_enacting_rules": pending_clues,
                "has_pending_enacting_rule": has_pending,
                "l1_official_documents": [_doc_summary(doc) for doc in l1_docs],
                "l3_company_check_documents": [_doc_summary(doc) for doc in l3_docs],
                "unknown_tier_documents": [_doc_summary(doc) for doc in unknown_docs],
                "pit_rejected_versions": pit_rejected_for_story,
                "invalid_versions": invalid_for_story,
                "target_match": {
                    "matched": analysis.get("matched"),
                    "policy_mapping_active": analysis.get("policy_mapping_active"),
                    "match_bases": analysis.get("match_bases"),
                    "mapped_hypotheses": analysis.get("mapped_hypotheses"),
                    "screening_direct_hit": analysis.get("screening_direct_hit"),
                    "a_share_check_matched": analysis.get("a_share_check_matched"),
                    "zero_hit_count": len(
                        cast(list[dict[str, Any]], analysis.get("zero_hit_rows", []))
                    ),
                },
            }
        )

    all_docs_sorted = [all_doc_map[doc_id] for doc_id in sorted(all_doc_map)]
    coverage_gaps = _build_coverage_gaps(
        all_docs_sorted,
        source_kind=source_kind,
        has_sync_ledger=bool(payload_map.get("sync_ledger")),
    )
    if not source_available:
        reason = unavailable_reason or "UNAVAILABLE"
        coverage_gaps.append(f"宏观故事线数据不可用：{reason}")

    deduped_notes: list[str] = list(dict.fromkeys(normalization_notes))

    # Target exposure aggregation -----------------------------------------
    code_norm = _code6(code)
    matched_storylines: list[dict[str, Any]] = []
    all_screen_rows: list[dict[str, Any]] = []
    zero_hit_rows: list[dict[str, Any]] = []
    a_share_entries_all: list[dict[str, Any]] = []
    seen_screening_ids: set[str] = set()
    seen_a_share_codes: set[str] = set()
    policy_exposure_rows: list[dict[str, Any]] = []
    for policy in _as_mapping_list(policy_scenarios.get("policies")):
        for row in _as_mapping_list(policy.get("exposures")):
            if code_norm is None or _code6(row.get("entity_ref")) != code_norm:
                continue
            row_copy = dict(row)
            row_copy["exposure_share_raw"] = row.get("exposure_share")
            if row_copy.get("exposure_share") is None:
                row_copy["exposure_share"] = "UNKNOWN"
            policy_exposure_rows.append(row_copy)

    for storyline, analysis in zip(prepared, analyses, strict=True):
        raw_story = storyline.raw
        storyline_id = _text(raw_story.get("storyline_id")) or "UNKNOWN_STORYLINE"
        for row in cast(list[dict[str, Any]], analysis.get("screening_rows", [])):
            sid_key = _text(row.get("screening_id")) or (
                f"{row.get('doc_id')}::{row.get('target_id')}"
            )
            if sid_key in seen_screening_ids:
                continue
            seen_screening_ids.add(sid_key)
            all_screen_rows.append(row)
            if not bool(row.get("matched")):
                zero_hit_rows.append(row)
        for entry in cast(list[dict[str, Any]], analysis.get("a_share_check", [])):
            entry_code = _code6(entry.get("code")) or _text(entry.get("code"))
            if entry_code and entry_code not in seen_a_share_codes:
                seen_a_share_codes.add(entry_code)
                a_share_entries_all.append(entry)
        if bool(analysis.get("matched")):
            policy_payload = policies_by_id.get(storyline_id)
            score = _storyline_policy_score(policy_payload)
            matched_storylines.append(
                {
                    "storyline_id": storyline_id,
                    "title": _text(raw_story.get("title")),
                    "regime_stage": _text(raw_story.get("regime_stage")),
                    "policy_id": storyline_id,
                    "policy_state_at_cutoff": score.get("policy_state_at_cutoff"),
                    "implementation_assessment": score.get("implementation_assessment"),
                    "three_clocks": score.get("three_clocks", {}),
                    "scenario_branches": score.get("scenario_branches", []),
                    "policy_mapping_active": analysis.get("policy_mapping_active"),
                    "storyline_mapping_hit": analysis.get("storyline_mapping_hit"),
                    "screening_direct_hit": analysis.get("screening_direct_hit"),
                    "a_share_check_matched": analysis.get("a_share_check_matched"),
                    "match_bases": analysis.get("match_bases", []),
                    "mapped_hypotheses": analysis.get("mapped_hypotheses", []),
                    "zero_hit_screening_count": len(
                        cast(list[dict[str, Any]], analysis.get("zero_hit_rows", []))
                    ),
                    "pending_enacting_rule_count": len(
                        storyline_role_docs.get(storyline_id, {}).get("l2", [])
                    ),
                }
            )

    target_matched = bool(matched_storylines)
    policy_mapping_active = any(
        bool(item.get("policy_mapping_active")) for item in matched_storylines
    )
    storyline_mapping_hit = any(
        bool(item.get("storyline_mapping_hit")) for item in matched_storylines
    )
    screening_direct_hit = any(
        bool(item.get("screening_direct_hit")) for item in matched_storylines
    )
    a_share_check_matched = any(
        bool(item.get("a_share_check_matched")) for item in matched_storylines
    )
    zero_hit_warning = bool(zero_hit_rows)
    target_warnings: list[str] = []
    if target_matched:
        target_warnings.append(
            "命中宏观政策故事线映射/公司侧核验记录：传导方向 UNKNOWN，"
            "企业敞口未量化（exposure_share=UNKNOWN），不编造利润影响数，不覆盖 supply_stage。"
        )
    if screening_direct_hit:
        target_warnings.append("官方原件实体/行业关键词筛查直接命中，需人工核验具体条款与敞口。")
    if zero_hit_rows:
        target_warnings.append(
            "实体筛查零命中（matched=0）不等于无风险：未命中 ≠ 无风险，"
            "当前只有少数关键规则抓取了官方正文，需持续跟踪后续执行细则。"
        )
    if not target_matched and not zero_hit_rows:
        target_warnings.append("未命中政策故事线映射 ≠ 无风险（仅覆盖少量关键规则/人工台账）。")
    target_unknowns: list[str] = [
        "企业敞口缺少 affected_amount/total_amount 与币种/报告期，"
        "exposure_share 保持 UNKNOWN，不编造利润影响数。",
        "目标暴露仅基于当前有限故事线/筛查/用户事件锚，未命中不等于无风险。",
    ]
    target_exposure: dict[str, Any] = {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "conclude_alone_allowed": False,
        "advisory_only": True,
        "as_of_date": as_of_text,
        "code": code,
        "code_normalized": code_norm,
        "industry": industry,
        "pilot_supply_sector": pilot_supply_sector,
        "matched": target_matched,
        "policy_mapping_active": policy_mapping_active,
        "storyline_mapping_hit": storyline_mapping_hit,
        "screening_direct_hit": screening_direct_hit,
        "a_share_check_matched": a_share_check_matched,
        "matched_storylines": matched_storylines,
        "screening_rows": all_screen_rows,
        "zero_hit_rows": zero_hit_rows,
        "zero_hit_count": len(zero_hit_rows),
        "zero_hit_not_risk_free": True,
        "zero_hit_warning": zero_hit_warning,
        "zero_hit_note": (
            "未命中 ≠ 无风险：只有少数关键规则抓取了官方正文，"
            "matched=0 绝不等同于“无风险”，需持续跟踪后续执行细则。"
        ),
        "a_share_check": a_share_entries_all,
        "a_share_check_note": "a_share_check 仅扫公告标题，未扫 PDF 正文，不构成无风险证明。",
        "exposure_share": "UNKNOWN",
        "exposure_share_note": (
            "缺少 affected_amount/total_amount/币种/报告期，"
            "企业敞口占比保持 UNKNOWN，不编造利润影响数。"
        ),
        "exposures": policy_exposure_rows,
        "supply_stage_override": False,
        "warnings": target_warnings,
        "unknowns": target_unknowns,
    }

    # User anchors -------------------------------------------------------
    industry_candidates: list[str] = []
    for candidate in (
        industry,
        pilot_supply_sector,
        *[
            _text(entry.get("industry"))
            for entry in a_share_entries_all
            if _text(entry.get("industry"))
        ],
    ):
        if candidate and candidate not in industry_candidates:
            industry_candidates.append(candidate)
    anchors_info = _evaluate_user_anchors(
        extra_anchors,
        as_of,
        industry_candidates=industry_candidates,
        code=code,
    )

    # Aggregate signals / warnings / unknowns ----------------------------
    signals: list[str] = []
    warnings: list[str] = []
    unknowns: list[str] = []
    if not source_available:
        reason = unavailable_reason or "UNAVAILABLE"
        unknowns.append(f"宏观故事线数据不可用：{reason}。")
    for sid in pending_storylines:
        storyline_item = next(
            (item for item in storyline_summaries if item.get("storyline_id") == sid),
            None,
        )
        stage = str((storyline_item or {}).get("regime_stage") or "UNKNOWN")
        clue_count = len(
            cast(list[Any], (storyline_item or {}).get("pending_enacting_rules") or [])
        )
        signals.append(
            f"宏观政策故事线 {sid} 处于 {stage}，存在 {clue_count} 条待刊登执行细则的 "
            "L2 线索（PENDING_ENACTING_RULE），传导方向未知。"
        )
    if pending_storylines:
        warnings.append(
            "存在活跃待细则升级政策故事线：仅做只读证据叠加与风险提示，"
            "不覆盖慢时钟状态，不形成交易结论。"
        )
    policy_count = len(_as_mapping_list(policy_scenarios.get("policies")))
    if source_available:
        signals.append(
            f"IDEA-010 政策情景已生成：{policy_count} 条政策故事线，"
            "情景分支概率全部 UNCALIBRATED，不宣称必然实施。"
        )
    if pit_rejected_all:
        signals.append(
            f"严格 PIT 隔离 {len(pit_rejected_all)} 个官方版本"
            "（同日 DATE 精度阻断或未来时间），未纳入当前时点状态。"
        )
    if invalid_all:
        unknowns.append(f"{len(invalid_all)} 个政策版本缺少官方原件引用，标记为 invalid。")
    if anchors_info["matched_active_bearish"]:
        ids = "、".join(
            str(item.get("event_id"))
            for item in cast(list[dict[str, Any]], anchors_info["matched_active"])
            if str(item.get("transmission_direction")).upper() == "BEARISH"
        )
        warnings.append(
            f"PIT 活跃偏空用户事件锚命中所属行业：{ids}（人工录入，仅提示；"
            "不覆盖 supply_stage，不自动减仓/卖出）。"
        )
    if anchors_info["matched_active_bullish"]:
        signals.append("PIT 活跃偏多用户事件锚命中所属行业（仅提示，不自动加仓）。")
    for item in cast(list[dict[str, Any]], anchors_info["blocked"]):
        unknowns.append(
            f"用户事件锚 {item.get('event_id')} 在 {as_of_text} 因 "
            f"{item.get('pit_reason')} 处于 {item.get('pit_state')}，未生效。"
        )
    unknowns.append(
        "宏观政策故事线传导方向始终为 UNKNOWN，不能单独形成交易结论；"
        "不覆盖 L1 慢时钟状态与 L3 supply_stage。"
    )
    warnings.extend(target_warnings)

    context: dict[str, Any] = {
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "conclude_alone_allowed": False,
        "advisory_only": True,
        "as_of_date": as_of_text,
        "source_available": source_available,
        "source_kind": source_kind,
        "source_path": source_path,
        "source_schema": source_schema,
        "source_coverage_gaps": coverage_gaps,
        "pit_normalization_notes": deduped_notes,
        "policy_scenarios": policy_scenarios,
        "three_clocks": three_clocks_map,
        "storylines": storyline_summaries,
        "pending_enacting_rule_storylines": pending_storylines,
        "policy_documents": [_doc_summary(doc) for doc in all_docs_sorted],
        "target_exposure": target_exposure,
        "user_policy_anchors": anchors_info,
        "signals": list(dict.fromkeys(signals)),
        "warnings": list(dict.fromkeys(warnings)),
        "unknowns": list(dict.fromkeys(unknowns)),
        "governance": {
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "advisory_only": True,
        },
    }
    return context
