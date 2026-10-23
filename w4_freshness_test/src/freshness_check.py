"""W4 pure-TEST weekly-report freshness and gap check (manual entry).

Reads one pinned TEST one-page report plus its receipt, applies an explicit
as_of / expected-period list / TEST freshness rule, and writes a short
Markdown result plus a receipt.

No network, no database, no model calls, no scheduler. Standard library only.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import sys
import uuid
from datetime import date, datetime
from pathlib import Path

SCHEMA_INPUT = "w4-freshness-check-input-v2"
SCHEMA_SOURCES = "w4-freshness-sources-v1"
SCHEMA_DERIVATION = "w4-freshness-derivation-v1"
SCHEMA_RECEIPT = "w4-freshness-receipt-v2"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_ROOT = PROJECT_ROOT / "w4_freshness_test" / "TEST" / "output"

INPUT_ROOTS = (
    "w4_freshness_test/TEST/input",
    "w4_freshness_test/TEST/fixtures",
)

ALLOWED_ROOTS = (
    "w4_freshness_test/TEST/input",
    "w4_freshness_test/TEST/fixtures",
    "w4_theme_report_test/TEST/output",
    "w3_theme_replay_test/TEST/input",
    "w3_theme_replay_test/TEST/fixtures",
    "w3_theme_replay_test/TEST/output",
    "w3_theme_replay_test/evidence",
)

# Exact frozen versions this tool is allowed to treat as official reports.
PINS = {
    "normal": {
        "report": "w4_theme_report_test/TEST/output/delivery_normal_v2/report.md",
        "report_sha256": "2f6698a22a4da52570338b351a31dcdd08bfbf6e1ab282582ac9e17455744734",
        "receipt": "w4_theme_report_test/TEST/output/delivery_normal_v2/receipt.json",
        "receipt_sha256": "9c743c49f6086c083a2373da8ad165f963363498de8cbc093d1d462312f018fb",
        "collection": "coordinator_final_19a95c9ec6814cf8a2cf0790a6b6f6fd_normal",
        "index_sha256": "de749f865579f9922d1bcad62883a1b855683e32afb8a8842cd2aadbd41bb222",
    },
    "backfilled": {
        "report": "w4_theme_report_test/TEST/output/delivery_backfilled_v1/report.md",
        "report_sha256": "c337ebf52a0e1d872672024ad48b372d7696c3c49e210b5ae43c376900bea9ba",
        "receipt": "w4_theme_report_test/TEST/output/delivery_backfilled_v1/receipt.json",
        "receipt_sha256": "c31a128f9a773a87d496a899443787495b4782882ddf5c2904fd9a92edc9bb71",
        "collection": "coordinator_final_19a95c9ec6814cf8a2cf0790a6b6f6fd_backfilled",
        "index_sha256": "dd2205e6ceafdfb7b10a4510009a442607e0fa1813287b0840325bceb4ec85eb",
    },
}

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TABLE_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
SELECTED_RE = re.compile(r"^(\d+)\s*[/／]\s*(\d+)$")


class CheckError(Exception):
    """A deterministic, reportable failure of this task."""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bytes(path: Path, code: str = "read_failed") -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise CheckError(code, f"cannot read {path}: {exc}") from exc


def load_json(path: Path, code: str = "json_invalid") -> dict:
    raw = read_bytes(path, code)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CheckError(code, f"{path}: {exc}") from exc


def parse_date(value, field: str) -> date:
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise CheckError("bad_date", f"{field} is not a YYYY-MM-DD date: {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CheckError("bad_date", f"{field}: {value!r} ({exc})") from exc


def parse_tagged_date(obj, field: str) -> date | None:
    """Parse {"precision": "date", "value": "..."} ; None for a null field."""
    if obj is None:
        raise CheckError("bad_time_field", f"{field} missing")
    if not isinstance(obj, dict) or set(obj) != {"precision", "value"}:
        raise CheckError("bad_time_field", f"{field} must have precision/value")
    precision, value = obj["precision"], obj["value"]
    if precision is None and value is None:
        return None
    if precision != "date":
        raise CheckError("bad_time_field", f"{field} precision must be 'date' or null: {precision!r}")
    return parse_date(value, field)


def normalize_rel(rel: str, roots=ALLOWED_ROOTS) -> str:
    """Validate a project-relative POSIX path and return its normalized form."""
    if not isinstance(rel, str) or not rel:
        raise CheckError("path_invalid", "path must be a non-empty string")
    if "\\" in rel:
        raise CheckError("path_invalid", f"backslashes are not allowed: {rel!r}")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise CheckError("path_invalid", f"absolute path is not allowed: {rel!r}")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise CheckError("path_invalid", f"empty/dot/dotdot segment: {rel!r}")
    resolved = (PROJECT_ROOT / rel).resolve()
    for root in roots:
        root_path = (PROJECT_ROOT / root).resolve()
        try:
            resolved.relative_to(root_path)
            return rel
        except ValueError:
            continue
    raise CheckError("path_outside_roots", f"{rel} is outside the allowed TEST roots")


def resolve_rel(rel: str, roots=ALLOWED_ROOTS) -> Path:
    normalize_rel(rel, roots)
    return (PROJECT_ROOT / rel).resolve()


def validate_run_id(run_id: str) -> str:
    if not isinstance(run_id, str):
        raise CheckError("bad_run_id", "run_id must be a string")
    if run_id != run_id.strip():
        raise CheckError("bad_run_id", f"leading/trailing whitespace: {run_id!r}")
    if not RUN_ID_RE.match(run_id):
        raise CheckError("bad_run_id", f"must match {RUN_ID_RE.pattern}: {run_id!r}")
    if run_id.upper().split(".")[0] in RESERVED_NAMES:
        raise CheckError("bad_run_id", f"reserved Windows name: {run_id!r}")
    return run_id


# ---------------------------------------------------------------- report parse


def _split_row(line: str) -> list[str]:
    if not line.strip().startswith("|"):
        return []
    cells = line.strip().strip("|").split("|")
    return [c.strip() for c in cells]


def parse_report(text: str) -> dict:
    if "完全虚构 TEST" not in text and "DERIVED TEST FIXTURE" not in text:
        raise CheckError("not_test_report", "report lacks the TEST marker")

    lines = text.splitlines()
    rows: list[dict] = []
    in_table = False
    header_seen = False
    for idx, line in enumerate(lines):
        cells = _split_row(line)
        if not cells:
            if in_table and rows:
                in_table = False
            continue
        if cells and "截止日" in cells[0]:
            header_seen = True
            in_table = True
            continue
        if in_table and set("".join(cells)) <= set("-: "):
            continue
        if in_table:
            if len(cells) < 2:
                raise CheckError("report_table_invalid", f"line {idx + 1}: too few cells")
            m = TABLE_DATE_RE.search(cells[0])
            if not m:
                raise CheckError("report_table_invalid", f"line {idx + 1}: no date in first cell")
            sel = SELECTED_RE.match(cells[-1])
            if not sel:
                raise CheckError(
                    "report_table_invalid",
                    f"line {idx + 1}: last cell is not 'selected／expected': {cells[-1]!r}",
                )
            rows.append(
                {
                    "day": m.group(1),
                    "selected": int(sel.group(1)),
                    "expected": int(sel.group(2)),
                    "source_cards": re.findall(r"\[[^\]]*\]\(([^)]+)\)", cells[0]),
                }
            )
    if not header_seen:
        raise CheckError("report_table_invalid", "section-1 table header not found")
    if not rows:
        raise CheckError("report_table_invalid", "section-1 table has no data rows")
    days = [r["day"] for r in rows]
    if len(set(days)) != len(days):
        raise CheckError("report_table_invalid", "duplicate dates in report table")
    rows.sort(key=lambda r: r["day"])

    window = re.search(r"演示观察窗：(\d{4}-\d{2}-\d{2}) 至 (\d{4}-\d{2}-\d{2})", text)
    if not window:
        raise CheckError("report_table_invalid", "observation window line not found")
    cutoff = re.search(r"末期 cutoff：(\d{4}-\d{2}-\d{2})", text)
    if not cutoff:
        raise CheckError("report_table_invalid", "end-cutoff line not found")

    # Report-side times are display-only. Precision is taken from the text
    # exactly as written; nothing is padded or shifted into another zone.
    report_times = {}
    m = re.search(r"本次整理：([^\s；;。]+)", text)
    report_times["report_assembled_at"] = display_time(m.group(1) if m else None)
    m = re.search(r"原回放生成：([^\s；;。]+)", text)
    report_times["source_replay_generated_at"] = display_time(m.group(1) if m else None)

    claims = {"backfilled": None, "unknown_availability": None, "omission": None}
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- 已知 BACKFILLED 行："):
            payload = stripped.split("：", 1)[1].strip()
            claims["backfilled"] = _parse_id_list(payload)
        elif stripped.startswith("- 历史可得性 UNKNOWN 行："):
            payload = stripped.split("：", 1)[1].strip()
            claims["unknown_availability"] = _parse_id_list(payload)
        elif stripped.startswith("- 缺期、缺值、冲突或零分母"):
            claims["omission"] = stripped[2:]
    if claims["backfilled"] is None or claims["unknown_availability"] is None:
        raise CheckError("report_table_invalid", "section-3 status claims not found")

    return {
        "window_start": window.group(1),
        "window_end": window.group(2),
        "end_cutoff": cutoff.group(1),
        "rows": rows,
        "claims": claims,
        "display_times": report_times,
    }


def display_time(raw: str | None) -> dict:
    """Describe a timestamp as written: value, inferred precision, never rewritten."""
    if raw is None:
        return {"value": None, "precision": "UNKNOWN", "note": "原文未给出"}
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        precision = "date"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?", raw):
        precision = "second_no_offset"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?[+-]\d{2}:\d{2}", raw):
        precision = "second_with_offset"
    else:
        precision = "unrecognized"
    return {"value": raw, "precision": precision, "note": "仅展示；不参与覆盖或新鲜度判断"}


def _parse_id_list(payload: str) -> list[str]:
    # The trailing sentence is explanatory prose, not part of the ID list.
    for sep in ("。", "；", ";"):
        payload = payload.split(sep, 1)[0]
    payload = payload.strip().rstrip(".。").strip()
    if payload in ("", "无已知行", "无", "无已知", "None"):
        return []
    return [part.strip() for part in payload.split(",") if part.strip()]


# ------------------------------------------------------------- source time


def classify_row_times(row: dict, as_of: date) -> dict:
    rid = row.get("row_id")
    if not isinstance(rid, str) or not rid:
        raise CheckError("rows_invalid", "row without row_id")
    period_end = parse_tagged_date(row.get("period_end"), f"{rid}.period_end")
    if period_end is None:
        raise CheckError("rows_invalid", f"{rid}.period_end is null")

    values: dict[str, date | None] = {}
    raw_fields: dict[str, dict] = {}
    bad: list[str] = []
    nulls: list[str] = []
    for field in ("source_timestamp", "available_at", "accessed_at"):
        field_obj = row.get(field)
        raw_fields[field] = _raw_time_cell(field_obj)
        try:
            values[field] = parse_tagged_date(field_obj, f"{rid}.{field}")
        except CheckError as exc:
            # Keep the original value/precision visible even when unusable.
            bad.append(f"{field}: {exc.detail}")
            values[field] = None
            continue
        if values[field] is None:
            nulls.append(field)

    flags: list[str] = []
    blockers: list[str] = []
    if bad:
        flags.append("INVALID_TIME")
        blockers.extend(bad)

    known = {k: v for k, v in values.items() if v is not None}
    if len(nulls) == 3:
        flags.append("SOURCE_TIME_UNKNOWN")
    elif nulls:
        flags.append("PARTIAL_UNKNOWN")
        flags.append("FIELD_NULL")
    elif not bad:
        flags.append("SOURCE_TIME_KNOWN")
    # With an invalid field no *_KNOWN flag is added; INVALID_TIME + BLOCKED
    # already prevent any dependent conclusion.

    conflict = row.get("conflict")
    reason = row.get("conflict_reason")
    if conflict is True or (reason not in (None, "none", "")):
        flags.append("TIME_CONFLICT")
        blockers.append(f"rows conflict flag: {conflict!r}/{reason!r}")
    if "available_at" in known and "accessed_at" in known and known["available_at"] > known["accessed_at"]:
        flags.append("TIME_CONFLICT")
        blockers.append("available_at > accessed_at")
    if "source_timestamp" in known and "available_at" in known and known["source_timestamp"] > known["available_at"]:
        flags.append("TIME_CONFLICT")
        blockers.append("source_timestamp > available_at")

    if any(v > as_of for v in known.values()):
        flags.append("FUTURE_SOURCE_TIME")
        blockers.append("known source time later than as_of")

    backfilled_on = known.get("available_at") if "available_at" in known else known.get("accessed_at")
    if backfilled_on is not None and backfilled_on > period_end:
        flags.append("BACKFILLED")

    if blockers:
        flags.append("BLOCKED")
    # de-duplicate while keeping order
    flags = list(dict.fromkeys(flags))
    return {
        "row_id": rid,
        "period_end": period_end.isoformat(),
        "values": {k: (v.isoformat() if v else None) for k, v in values.items()},
        "raw_fields": raw_fields,
        "flags": flags,
        "blockers": blockers,
        "available_at": values["available_at"].isoformat() if values["available_at"] else None,
    }


def _raw_time_cell(obj) -> dict:
    """Preserve a tagged time exactly as stored, including invalid precision."""
    if obj is None:
        return {"present": False, "precision": None, "value": None}
    if not isinstance(obj, dict):
        return {"present": True, "precision": "malformed", "value": obj}
    return {"present": True, "precision": obj.get("precision"), "value": obj.get("value")}


def summarize_source_time(rows: list[dict], as_of: date, max_lag: int) -> dict:
    classified = [classify_row_times(r, as_of) for r in rows]
    blocked = [c for c in classified if "BLOCKED" in c["flags"]]
    unknown = [c for c in classified if "SOURCE_TIME_UNKNOWN" in c["flags"]]
    partial = [c for c in classified if "PARTIAL_UNKNOWN" in c["flags"]]
    known = [c for c in classified if "SOURCE_TIME_KNOWN" in c["flags"]]

    result = {
        "per_row": classified,
        "blocked_rows": [c["row_id"] for c in blocked],
        "unknown_rows": [c["row_id"] for c in unknown],
        "partial_rows": [c["row_id"] for c in partial],
        "known_rows": [c["row_id"] for c in known],
        "verdict": None,
        "subset": None,
        "reason": None,
    }

    if blocked:
        result["verdict"] = "BLOCKED"
        result["reason"] = "; ".join(f"{c['row_id']}: {b}" for c in blocked for b in c["blockers"])
        return result

    analyzable = known + [c for c in partial if c.get("available_at")]
    if analyzable:
        latest = max(date.fromisoformat(c["available_at"]) for c in analyzable)
        lag = (as_of - latest).days
        result["subset"] = {
            "rows": [c["row_id"] for c in analyzable],
            "latest_available_at": latest.isoformat(),
            "lag_days": lag,
            "verdict": "SATISFIED" if lag <= max_lag else "STALE",
        }

    if unknown or partial:
        result["verdict"] = "PARTIAL_UNKNOWN" if analyzable else "UNKNOWN"
        if result["subset"]:
            result["reason"] = (
                "仅上述子集可判定；其余行来源时间未知或部分未知，"
                "不能得出全体来源时间满足结论"
            )
        else:
            result["reason"] = "没有任何行具备可判定的来源时间（available_at 集合为空，未调用 max）"
        return result

    if not analyzable:
        result["verdict"] = "UNKNOWN"
        result["reason"] = "available_at 集合为空，未调用 max"
        return result

    # every row fully known
    result["verdict"] = result["subset"]["verdict"]
    result["reason"] = f"全部 {len(known)} 行三字段已知；latest={result['subset']['latest_available_at']}"
    return result


# ---------------------------------------------------------------- validation


def _load_sources(input_obj: dict) -> list[dict]:
    has_inline = "sources" in input_obj
    has_file = "sources_file" in input_obj
    if has_inline == has_file:
        raise CheckError("input_invalid", "exactly one of 'sources' / 'sources_file' is required")
    if has_file:
        rel = normalize_rel(input_obj["sources_file"], INPUT_ROOTS)
        doc = load_json(resolve_rel(rel))
        if doc.get("schema") != SCHEMA_SOURCES or doc.get("mode") != "TEST":
            raise CheckError("input_invalid", f"sources file {rel} has wrong schema/mode")
        entries = doc.get("entries")
    else:
        entries = input_obj["sources"]
    if not isinstance(entries, list) or not entries:
        raise CheckError("input_invalid", "sources entries missing")
    out = []
    for entry in entries:
        if not isinstance(entry, dict) or not {"source_id", "path", "sha256"} <= set(entry):
            raise CheckError("input_invalid", "each source needs source_id/path/sha256")
        path = normalize_rel(entry["path"])
        out.append({"source_id": entry["source_id"], "path": path, "sha256": entry["sha256"].lower()})
    if len({e["path"] for e in out}) != len(out):
        raise CheckError("input_invalid", "duplicate source path")
    return out


def _validate_input(input_obj: dict) -> dict:
    if input_obj.get("schema") != SCHEMA_INPUT:
        raise CheckError("input_invalid", f"schema must be {SCHEMA_INPUT}")
    if input_obj.get("mode") != "TEST":
        raise CheckError("fake_real", "input mode must be TEST")
    if not isinstance(input_obj.get("check_id"), str) or not input_obj["check_id"]:
        raise CheckError("input_invalid", "check_id missing")

    as_of_obj = input_obj.get("as_of")
    if not isinstance(as_of_obj, dict) or as_of_obj.get("precision") != "date":
        raise CheckError("bad_as_of", "as_of must have precision 'date'")
    as_of = parse_date(as_of_obj.get("value"), "as_of")

    periods = input_obj.get("expected_periods")
    if not isinstance(periods, list) or not periods:
        raise CheckError("input_invalid", "expected_periods must be a non-empty list")
    parsed, seen_ids, seen_days = [], set(), set()
    for p in periods:
        if not isinstance(p, dict) or "period_id" not in p or "end" not in p:
            raise CheckError("input_invalid", "period needs period_id/end")
        end_obj = p["end"]
        if not isinstance(end_obj, dict) or end_obj.get("precision") != "date":
            raise CheckError("input_invalid", "period end precision must be 'date'")
        day = parse_date(end_obj.get("value"), f"periods[{p['period_id']}].end")
        pid = p["period_id"]
        if not isinstance(pid, str) or not pid:
            raise CheckError("input_invalid", "period_id must be a non-empty string")
        if pid in seen_ids or day in seen_days:
            raise CheckError("input_invalid", f"duplicate period_id or date: {pid}/{day}")
        seen_ids.add(pid)
        seen_days.add(day)
        parsed.append({"period_id": pid, "day": day})
    if [p["day"] for p in parsed] != sorted(p["day"] for p in parsed):
        raise CheckError("input_invalid", "expected_periods must be strictly ascending by date")

    rule = input_obj.get("rule")
    if not isinstance(rule, dict):
        raise CheckError("input_invalid", "rule missing")
    max_lag = rule.get("max_lag_days")
    min_sel = rule.get("coverage_min_selected")
    if not isinstance(max_lag, int) or isinstance(max_lag, bool) or max_lag < 0:
        raise CheckError("input_invalid", "max_lag_days must be an integer >= 0")
    if not isinstance(min_sel, int) or isinstance(min_sel, bool) or min_sel < 1:
        raise CheckError("input_invalid", "coverage_min_selected must be an integer >= 1")
    if not isinstance(rule.get("rule_id"), str) or not rule["rule_id"]:
        raise CheckError("input_invalid", "rule_id missing")

    report = input_obj.get("report")
    if not isinstance(report, dict) or not {"path", "sha256", "receipt_path", "receipt_sha256"} <= set(report):
        raise CheckError("input_invalid", "report block incomplete")

    return {
        "check_id": input_obj["check_id"],
        "as_of": as_of,
        "periods": parsed,
        "rule": rule,
        "max_lag": max_lag,
        "min_selected": min_sel,
        "report": report,
        "derived_from": input_obj.get("derived_from"),
        "sources": _load_sources(input_obj),
    }


def _classify_report_source(rel: str, sha: str, text: str | None = None) -> dict:
    for scenario, pin in PINS.items():
        if rel == pin["report"]:
            if sha != pin["report_sha256"]:
                raise CheckError("pin_mismatch", f"report hash is not the pinned {scenario} version")
            return {"kind": "pinned", "scenario": scenario, "pin": pin}
    if rel.startswith("w4_freshness_test/TEST/fixtures/"):
        case_dir = "/".join(rel.split("/")[:4])
        derivation_rel = f"{case_dir}/derivation.json"
        derivation_path = resolve_rel(derivation_rel)
        if not derivation_path.is_file():
            raise CheckError("derived_missing_derivation", f"{derivation_rel} not found")
        doc = load_json(derivation_path)
        if doc.get("schema") != SCHEMA_DERIVATION or doc.get("mode") != "TEST":
            raise CheckError("derived_invalid", "derivation.json schema/mode wrong")
        if text is not None and "DERIVED TEST FIXTURE" not in text:
            raise CheckError("derived_invalid", "derived report lacks the DERIVED TEST FIXTURE marker")
        return {"kind": "derived", "scenario": "derived", "pin": None, "derivation": doc, "case_dir": case_dir}
    raise CheckError("report_not_allowed", f"{rel} is neither a pinned report nor a derived fixture")


def _validate_receipt(receipt: dict, ctx: dict, source_map: dict[str, dict]) -> dict:
    if receipt.get("schema") != "test-theme-report-v1":
        raise CheckError("receipt_invalid", "unexpected receipt schema")
    if receipt.get("mode") != "TEST":
        raise CheckError("fake_real", "receipt mode is not TEST")
    if receipt.get("status") != "completed" or receipt.get("error") is not None:
        raise CheckError("receipt_invalid", "receipt is not a completed run")

    report_rel = ctx["report_rel"]
    report_dir = report_rel.rsplit("/", 1)[0]
    dir_name = report_dir.rsplit("/", 1)[-1]
    scenario = ctx["source"]["scenario"]
    if scenario != "derived":
        if receipt.get("run_id") != dir_name:
            raise CheckError("receipt_mismatch", f"run_id {receipt.get('run_id')!r} != dir {dir_name!r}")
        if receipt.get("scenario") != scenario:
            raise CheckError("receipt_mismatch", f"scenario {receipt.get('scenario')!r} != {scenario!r}")
        expected_prefix = "delivery_normal" if scenario == "normal" else "delivery_backfilled"
        if not dir_name.startswith(expected_prefix):
            raise CheckError("receipt_mismatch", f"directory {dir_name!r} does not match {scenario}")
    else:
        if receipt.get("scenario") != "derived":
            raise CheckError("receipt_mismatch", "derived fixture receipt must declare scenario 'derived'")
        if receipt.get("run_id") != dir_name:
            raise CheckError("receipt_mismatch", "derived run_id must equal its fixture directory name")

    if receipt.get("report") != "report.md":
        raise CheckError("receipt_mismatch", "receipt.report must be 'report.md'")
    if receipt.get("report_sha256") != ctx["report_sha"]:
        raise CheckError("receipt_mismatch", "receipt.report_sha256 != report bytes")

    reads = receipt.get("reads")
    if not isinstance(reads, list) or not reads:
        raise CheckError("receipt_invalid", "receipt.reads missing")
    seen = set()
    for item in reads:
        if not isinstance(item, dict) or "path" not in item or "sha256" not in item:
            raise CheckError("receipt_invalid", "each read needs path/sha256")
        abs_path = item["path"]
        if not isinstance(abs_path, str):
            raise CheckError("receipt_invalid", "read path must be a string")
        rel = _receipt_abs_to_rel(abs_path)
        if rel in seen:
            raise CheckError("receipt_invalid", f"duplicate read {rel}")
        seen.add(rel)
        if rel not in source_map:
            raise CheckError("source_not_mapped", f"{rel} is read by the receipt but not listed in sources")
        actual = sha256_bytes(read_bytes(resolve_rel(rel)))
        if actual != item["sha256"].lower():
            raise CheckError("read_hash_mismatch", f"{rel} bytes do not match the receipt")
        if actual != source_map[rel]["sha256"]:
            raise CheckError("read_hash_mismatch", f"{rel} bytes do not match the input sources pin")
    return {"reads": sorted(seen)}


def _receipt_abs_to_rel(abs_path: str) -> str:
    raw = abs_path.replace("\\", "/")
    root = PROJECT_ROOT.as_posix().rstrip("/")
    prefix = root.lower() + "/"
    if not raw.lower().startswith(prefix):
        raise CheckError("receipt_path_outside", f"receipt read path is outside the project: {abs_path}")
    rel = raw[len(prefix):]
    return normalize_rel(rel)


def _check_index_and_rows(ctx: dict, receipt: dict, source_map: dict[str, dict]) -> dict:
    index_entry = next((s for s in source_map.values() if s["path"].endswith("/index.json")), None)
    if index_entry is None:
        raise CheckError("input_invalid", "sources must include the W3 index.json")
    index_rel = index_entry["path"]
    index = load_json(resolve_rel(index_rel))
    index_sha = sha256_bytes(read_bytes(resolve_rel(index_rel)))
    if index_sha != index_entry["sha256"]:
        raise CheckError("read_hash_mismatch", "index bytes do not match the sources pin")
    if receipt.get("source_index_sha256") != index_sha:
        raise CheckError("receipt_mismatch", "receipt.source_index_sha256 != index bytes")

    collection = index.get("metadata", {}).get("output_collection_id")
    dir_name = index_rel.rsplit("/", 2)[-2]
    if collection != dir_name:
        raise CheckError("receipt_mismatch", f"output_collection_id {collection!r} != directory {dir_name!r}")
    if ctx["source"]["scenario"] not in ("derived",) and collection != ctx["source"]["pin"]["collection"]:
        raise CheckError("receipt_mismatch", "index collection does not match the pinned scenario")
    if index.get("mode") != "TEST":
        raise CheckError("fake_real", "index mode is not TEST")

    meta = index.get("metadata", {})
    if collection and meta.get("collection_kind") not in ("input", "fixture"):
        raise CheckError("receipt_mismatch", "unexpected collection_kind")

    # locate rows + manifest through index.input_hashes roles
    roles = {h.get("role"): h for h in index.get("input_hashes", []) if isinstance(h, dict)}
    if "rows" not in roles or "manifest" not in roles:
        raise CheckError("receipt_mismatch", "index lacks rows/manifest roles")
    rows_rel = normalize_rel(_receipt_abs_to_rel(roles["rows"]["path"]))
    manifest_rel = normalize_rel(_receipt_abs_to_rel(roles["manifest"]["path"]))
    for rel, role in ((rows_rel, "rows"), (manifest_rel, "manifest")):
        if rel not in source_map:
            raise CheckError("source_not_mapped", f"{rel} is not listed in sources")
        actual = sha256_bytes(read_bytes(resolve_rel(rel)))
        if actual != roles[role]["sha256"]:
            raise CheckError("read_hash_mismatch", f"{role} bytes do not match the index")

    rows_override = None
    if ctx["source"]["kind"] == "derived":
        override = (ctx["source"]["derivation"].get("source_overrides") or {}).get("rows")
        if override:
            if not isinstance(override, str) or "/" in override or "\\" in override:
                raise CheckError("derived_invalid", "source_overrides.rows must be a bare file name")
            rows_override = normalize_rel(f"{ctx['source']['case_dir']}/{override}")
            expected = None
            for change in ctx["source"]["derivation"].get("changes", []):
                if change.get("file") == override:
                    expected = change.get("to_sha256")
            if not expected:
                raise CheckError("derived_invalid", "override file is not recorded in derivation.changes")
            actual = sha256_bytes(read_bytes(resolve_rel(rows_override)))
            if actual != expected:
                raise CheckError("derived_invalid", "override bytes do not match derivation.changes")

    if rows_override is None:
        manifest = load_json(resolve_rel(manifest_rel))
        if manifest.get("material_sha256") != roles["rows"]["sha256"]:
            raise CheckError("read_hash_mismatch", "manifest material hash != index rows hash")
        if manifest.get("mode") != "TEST":
            raise CheckError("fake_real", "manifest mode is not TEST")

    rows_rel_final = rows_override or rows_rel
    rows = []
    for lineno, line in enumerate(read_bytes(resolve_rel(rows_rel_final)).decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise CheckError("rows_invalid", f"rows line {lineno}: {exc}") from exc
    return {
        "index_rel": index_rel,
        "index_sha256": index_sha,
        "rows_rel": rows_rel_final,
        "rows_original_rel": rows_rel,
        "rows_override": rows_override is not None,
        "manifest_rel": manifest_rel,
        "rows": rows,
    }


# ------------------------------------------------------------------ analysis


def analyze(report: dict, ctx: dict, source_time: dict) -> dict:
    as_of = ctx["as_of"]
    min_sel = ctx["min_selected"]
    max_lag = ctx["max_lag"]

    table = {r["day"]: r for r in report["rows"]}
    expected_days = {p["day"].isoformat() for p in ctx["periods"]}
    due = [p for p in ctx["periods"] if p["day"] <= as_of]
    future_expected = [p for p in ctx["periods"] if p["day"] > as_of]

    coverage_rows = []
    for p in due:
        key = p["day"].isoformat()
        row = table.get(key)
        if row is None:
            status = "MISSING_FROM_REPORT"
        elif row["selected"] >= min_sel:
            status = "PRESENT"
        else:
            status = "PRESENT_NO_MATERIAL"
        coverage_rows.append({"period_id": p["period_id"], "end": key, "status": status,
                              "selected": None if row is None else row["selected"]})

    future_members = []
    for row in report["rows"]:
        if row["day"] > as_of.isoformat():
            future_members.append({"day": row["day"], "selected": row["selected"],
                                   "expected": row["expected"], "in_expected": row["day"] in expected_days})

    unexpected_rows = []
    for row in report["rows"]:
        if row["day"] <= as_of.isoformat() and row["day"] not in expected_days:
            unexpected_rows.append({
                "day": row["day"],
                "selected": row["selected"],
                "status": "PRESENT" if row["selected"] >= min_sel else "PRESENT_NO_MATERIAL",
            })
    unexpected = [r["day"] for r in unexpected_rows]

    if not due:
        coverage_verdict = "UNKNOWN(NO_DUE_EXPECTATIONS)"
    elif all(r["status"] == "PRESENT" for r in coverage_rows):
        coverage_verdict = "COMPLETE"
    else:
        coverage_verdict = "INCOMPLETE"
    if future_members and coverage_verdict == "COMPLETE":
        coverage_verdict = "COMPLETE_FUTURE_BLOCKED"

    valid_due = [row for row in report["rows"]
                 if row["day"] <= as_of.isoformat() and row["selected"] >= min_sel]
    freshness_flags = []
    if valid_due:
        latest = valid_due[-1]["day"]
        lag = (as_of - date.fromisoformat(latest)).days
        freshness = "SATISFIED" if lag <= max_lag else "STALE"
        freshness_detail = f"latest={latest}，lag={lag} 天，规则 max_lag_days={max_lag}"
        if latest in unexpected:
            # A period outside the expected list may not silently raise freshness.
            freshness_flags.append("UNEXPECTED_PERIOD_IN_LATEST")
            freshness_detail += "；latest 为预期外期间，结论降级为 UNKNOWN"
            freshness = "UNKNOWN(LATEST_BEYOND_EXPECTED)"
    else:
        latest, lag, freshness = None, None, "UNKNOWN(NO_DUE_MATERIAL_IN_REPORT)"
        freshness_detail = "报告中没有 end<=as_of 且选入达到阈值的行"

    if future_members:
        freshness_flags.append("UNKNOWN(FUTURE_MEMBER)")

    return {
        "due": [{"period_id": p["period_id"], "end": p["day"].isoformat()} for p in due],
        "future_expected": [{"period_id": p["period_id"], "end": p["day"].isoformat()} for p in future_expected],
        "coverage_rows": coverage_rows,
        "coverage": coverage_verdict,
        "future_members": future_members,
        "unexpected_periods": unexpected,
        "unexpected_rows": unexpected_rows,
        "freshness": freshness,
        "freshness_flags": freshness_flags,
        "freshness_detail": freshness_detail,
        "latest_period": latest,
        "lag_days": lag,
        "source_time": source_time,
    }


def _check_claim_consistency(report: dict, source_time: dict) -> None:
    computed_backfilled = sorted(c["row_id"] for c in source_time["per_row"] if "BACKFILLED" in c["flags"])
    computed_unknown = sorted(c["row_id"] for c in source_time["per_row"] if "SOURCE_TIME_UNKNOWN" in c["flags"])
    claimed_backfilled = sorted(report["claims"]["backfilled"])
    claimed_unknown = sorted(report["claims"]["unknown_availability"])
    if claimed_backfilled != computed_backfilled:
        raise CheckError("claims_mismatch",
                         f"report BACKFILLED claim {claimed_backfilled} != rows {computed_backfilled}")
    if claimed_unknown != computed_unknown:
        raise CheckError("claims_mismatch",
                         f"report UNKNOWN-availability claim {claimed_unknown} != rows {computed_unknown}")


# ------------------------------------------------------------------- output


def _resolve_report(ctx: dict) -> dict:
    report_rel = normalize_rel(ctx["report"]["path"])
    report_sha = sha256_bytes(read_bytes(resolve_rel(report_rel)))
    if report_sha != ctx["report"]["sha256"].lower():
        raise CheckError("pin_mismatch", "report bytes do not match the input pin")
    text = read_bytes(resolve_rel(report_rel)).decode("utf-8")
    source = _classify_report_source(report_rel, report_sha, text)
    receipt_rel = normalize_rel(ctx["report"]["receipt_path"])
    receipt_sha = sha256_bytes(read_bytes(resolve_rel(receipt_rel)))
    if receipt_sha != ctx["report"]["receipt_sha256"].lower():
        raise CheckError("pin_mismatch", "receipt bytes do not match the input pin")
    if source["kind"] == "pinned":
        if receipt_rel != source["pin"]["receipt"] or receipt_sha != source["pin"]["receipt_sha256"]:
            raise CheckError("pin_mismatch", "receipt is not the pinned counterpart of the report")
    else:
        if receipt_rel.rsplit("/", 1)[0] != source["case_dir"]:
            raise CheckError("derived_invalid", "derived receipt must sit beside the derived report")
        if source["derivation"].get("derived_case") != source["case_dir"].rsplit("/", 1)[-1]:
            raise CheckError("derived_invalid", "derivation.derived_case must equal the fixture directory name")
        changes = source["derivation"].get("changes") or []
        report_change = next((c for c in changes if c.get("file") == "report.md"), None)
        if not report_change or report_change.get("to_sha256") != report_sha:
            raise CheckError("derived_invalid", "report change is not recorded in derivation.json")
        receipt_change = next((c for c in changes if c.get("file") == "receipt.json"), None)
        if not receipt_change or receipt_change.get("to_sha256") != receipt_sha:
            raise CheckError("derived_invalid", "receipt change is not recorded in derivation.json")

    return {
        "report_rel": report_rel,
        "report_sha": report_sha,
        "receipt_rel": receipt_rel,
        "receipt_sha": receipt_sha,
        "source": source,
        "report": parse_report(text),
    }


def _check_index_window(parsed_report: dict, index: dict, derived: bool) -> None:
    cutoffs = [c["at"]["value"] for c in index.get("cutoffs", [])]
    if not cutoffs:
        raise CheckError("receipt_mismatch", "index has no cutoffs")
    if derived:
        return
    if parsed_report["window_start"] != min(cutoffs) or parsed_report["window_end"] != max(cutoffs):
        raise CheckError("receipt_mismatch", "report window does not match index cutoffs")
    if parsed_report["end_cutoff"] != max(cutoffs):
        raise CheckError("receipt_mismatch", "report end cutoff does not match index cutoffs")


def _now() -> datetime:
    return datetime.now().astimezone()


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _short(sha: str) -> str:
    return sha[:12]


def _rel_link(from_dir_rel: str, to_rel: str) -> str:
    from_rel_path = (PROJECT_ROOT / from_dir_rel).resolve()
    to_path = (PROJECT_ROOT / to_rel).resolve()
    rel = os.path.relpath(to_path, from_rel_path).replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    return rel


def _time_cell(raw: dict) -> str:
    """Render one tagged time as 'value（precision）', preserving invalid input."""
    if not raw.get("present"):
        return "—"
    if raw.get("precision") == "malformed":
        return f"malformed:{raw.get('value')!r}"
    value = raw.get("value")
    precision = raw.get("precision")
    if value is None and precision is None:
        return "null（null）"
    return f"{value if value is not None else 'null'}（{precision if precision is not None else 'null'}）"


def _fmt_display_time(label: str, info: dict) -> str:
    value = info.get("value")
    precision = info.get("precision")
    if value is None:
        return f"- {label}：**UNKNOWN**（原文未给出；精度 UNKNOWN）"
    return f"- {label}：`{value}`（精度 {precision}；仅展示，不参与覆盖或新鲜度判断）"


def render_markdown(ctx, resolved, analysis, receipt_extra) -> str:
    a = analysis
    st = a["source_time"]
    out_dir_rel = receipt_extra["out_dir_rel"]
    l_report = _rel_link(out_dir_rel, resolved["report_rel"])
    l_receipt = _rel_link(out_dir_rel, resolved["receipt_rel"])
    l_input = _rel_link(out_dir_rel, receipt_extra["input_rel"])
    l_index = _rel_link(out_dir_rel, receipt_extra["index_rel"])
    l_rows = _rel_link(out_dir_rel, receipt_extra["rows_rel"])
    l_manifest = _rel_link(out_dir_rel, receipt_extra["manifest_rel"])
    lines: list[str] = []
    lines.append("# W4｜TEST 周报新鲜度与缺期检查")
    lines.append("")
    lines.append("**完全虚构 TEST；不是现实市场研究或投资建议。本工具不判断定时任务是否漏跑。**")
    lines.append("")
    lines.append(f"- 检查：`{ctx['check_id']}`")
    lines.append(f"- 测试 as_of：`{ctx['as_of'].isoformat()}`（日精度，只按日比较）")
    lines.append(f"- 规则：`{ctx['rule']['rule_id']}`，max_lag_days={ctx['max_lag']}，coverage_min_selected={ctx['min_selected']}（TEST 规则，非现实政策）")
    lines.append(f"- 报告：[{resolved['report_rel']}](<{l_report}>)（sha256 `{_short(resolved['report_sha'])}`）")
    lines.append(f"- 回执：[{resolved['receipt_rel']}](<{l_receipt}>)（sha256 `{_short(resolved['receipt_sha'])}`）")
    lines.append(f"- 检查输入：[{receipt_extra['input_rel']}](<{l_input}>)")
    if resolved["source"]["kind"] == "derived":
        origin = resolved["source"]["derivation"].get("derived_from") or {}
        lines.append(
            f"- **DERIVED TEST FIXTURE**：派生自 `{origin.get('report', 'UNKNOWN')}`"
            f"（`{_short(str(origin.get('report_sha256', '')))}`）；仅为本轮负例，"
            "不构成对原周报验收的复验或背书。")
    lines.append("")
    lines.append("## 五条时间线（分开保存，互不替代）")
    lines.append("")
    lines.append(f"- 本次实际检查：`{receipt_extra['started_at']}` → `{receipt_extra['ended_at']}`（带时区，秒精度）")
    lines.append(f"- 测试 as_of：`{ctx['as_of'].isoformat()}`（日精度；由检查输入显式给出）")
    lines.append(_fmt_display_time("原报告整理时间", resolved["report"]["display_times"]["report_assembled_at"]))
    lines.append(_fmt_display_time("原回放生成时间", resolved["report"]["display_times"]["source_replay_generated_at"]))
    lines.append(f"- 报告实际观察窗：`{resolved['report']['window_start']}` 至 `{resolved['report']['window_end']}`（报告声明，日精度）；末期 cutoff `{resolved['report']['end_cutoff']}`")
    lines.append("- 来源取得时间见下方逐行表；任一字段缺失即记为 `—`，不补造。")
    lines.append("- 整理时间与回放生成时间仅展示：整理时间不改变观察期，也不证明数据新鲜或历史可得。")
    lines.append("")
    lines.append("## 结论")
    lines.append("")
    lines.append(f"- 期间覆盖：**{a['coverage']}**" + (f"（latest 为预期外期间 {a['latest_period']}）" if "UNEXPECTED_PERIOD_IN_LATEST" in a["freshness_flags"] else ""))
    lines.append(f"- 期间新鲜度：**{a['freshness']}**；{a['freshness_detail']}")
    if a["freshness_flags"]:
        lines.append(f"- 限制定语：{'、'.join(a['freshness_flags'])}")
    lines.append(f"- 来源时间：**{st['verdict']}**；{st['reason'] or ''}")
    if st["subset"]:
        lines.append(f"  - 有限子集：{', '.join(st['subset']['rows'])}；latest available_at={st['subset']['latest_available_at']}；"
                     f"lag={st['subset']['lag_days']} 天；子集判定 **{st['subset']['verdict']}**（不构成全体结论）")
    lines.append("")
    lines.append("## 未来成员")
    lines.append("")
    if a["future_members"]:
        lines.append("| 期间 | 选入 | 预期槽 | 在预期清单 |")
        lines.append("|---|---|---|---|")
        for m in a["future_members"]:
            lines.append(f"| {m['day']} | {m['selected']} | {m['expected']} | {'是' if m['in_expected'] else '否'} |")
        lines.append("")
        lines.append("未来成员**不参与** latest，也不计入缺期；但不能据此确认截至 as_of 的可得状态。")
    else:
        lines.append("无。")
    if a["future_expected"]:
        lines.append("")
        lines.append("预期清单中未到期：" + "、".join(f"{p['period_id']}({p['end']})" for p in a["future_expected"]))
    lines.append("")
    lines.append("## 覆盖（只判到期期间）")
    lines.append("")
    if a["coverage_rows"]:
        lines.append("| 期间 | 结束 | 选入 | 状态 |")
        lines.append("|---|---|---|---|")
        for r in a["coverage_rows"]:
            lines.append(f"| {r['period_id']} | {r['end']} | {r['selected'] if r['selected'] is not None else '—'} | {r['status']} |")
    else:
        lines.append("到期期间为空：`UNKNOWN(NO_DUE_EXPECTATIONS)`，不由空集推出 COMPLETE。")
    if a["unexpected_rows"]:
        lines.append("")
        lines.append("预期外的到期期间（不改变 due 判定）：")
        lines.append("")
        lines.append("| 期间 | 选入 | 状态 | 是否进入 latest |")
        lines.append("|---|---|---|---|")
        for r in a["unexpected_rows"]:
            used = "是" if r["day"] == a["latest_period"] else "否"
            lines.append(f"| {r['day']} | {r['selected']} | {r['status']} | {used} |")
    lines.append("")
    lines.append("## 来源时间（逐行）")
    lines.append("")
    lines.append("每格写作 `值（精度）`；非法或不支持的精度保留原值并标 `INVALID_TIME`，不静默丢成 null。")
    lines.append("")
    lines.append("| 行 | period_end | source_timestamp | available_at | accessed_at | 标记 |")
    lines.append("|---|---|---|---|---|---|")
    for c in st["per_row"]:
        cells = [_time_cell(c["raw_fields"][f]) for f in
                 ("source_timestamp", "available_at", "accessed_at")]
        lines.append(f"| {c['row_id']} | {c['period_end']} | {cells[0]} | "
                     f"{cells[1]} | {cells[2]} | {', '.join(c['flags'])} |")
    lines.append("")
    if st["verdict"] in ("UNKNOWN", "PARTIAL_UNKNOWN"):
        lines.append("来源时间未全部已知：**不能得出全体源可得新鲜性**；期间覆盖与期间新鲜度仍按各自规则独立成立。")
    if st["verdict"] == "BLOCKED":
        lines.append("存在阻断行，依赖来源时间的判断保持 UNKNOWN。")
    lines.append("")
    lines.append("## 原报告状态（转述，未升级）")
    lines.append("")
    claims = resolved["report"]["claims"]
    lines.append(f"- BACKFILLED：{', '.join(claims['backfilled']) if claims['backfilled'] else '无已知行'}")
    lines.append(f"- 历史可得性 UNKNOWN：{', '.join(claims['unknown_availability']) if claims['unknown_availability'] else '无'}")
    if claims.get("omission"):
        lines.append(f"- 省略说明：{claims['omission']}")
    lines.append("")
    lines.append("## 输入与依据")
    lines.append("")
    lines.append("以下均为可点击的相对链接；完整路径、逐项哈希与校验结果见同目录 `receipt.json`。")
    lines.append("")
    lines.append(f"- 检查输入：[{receipt_extra['input_rel']}](<{l_input}>)")
    lines.append(f"- 来源索引：[{receipt_extra['index_rel']}](<{l_index}>)（sha256 `{_short(receipt_extra['index_sha256'])}`）")
    lines.append(f"- 原始行（本次实际分析）：[{receipt_extra['rows_rel']}](<{l_rows}>)"
                 + ("（**派生负例**，仅本轮；原行字节未变）" if receipt_extra["rows_override"] else ""))
    if receipt_extra["rows_override"]:
        lines.append(f"- 原冻结行（只读参照）：[{receipt_extra['rows_original_rel']}](<{_rel_link(out_dir_rel, receipt_extra['rows_original_rel'])}>)")
    lines.append(f"- 输入清单：[{receipt_extra['manifest_rel']}](<{l_manifest}>)")
    lines.append("")
    lines.append("## 运行")
    lines.append("")
    lines.append(f"- argv：`{' '.join(receipt_extra['argv'])}`")
    lines.append(f"- cwd：`{receipt_extra['cwd']}`")
    lines.append(f"- 解释器：{receipt_extra['python']}")
    lines.append(f"- 起止：{receipt_extra['started_at']} → {receipt_extra['ended_at']}")
    lines.append("")
    lines.append("本工具无期望运行登记与实际运行记录：**缺预期数据期间 ≠ 程序漏跑**；不声称定时运行存在，也不代表 W4 整体、真实周报或 Strict PIT 通过。")
    return "\n".join(lines) + "\n"


def run_check(input_rel: str, run_id: str, output_root: Path | None = None,
              argv: list[str] | None = None) -> dict:
    """Execute one check. Raises CheckError on failure. Writes receipt + report.

    Failure-receipt promise (see 范围.md 7.3): once a valid run_id has a freshly
    created output directory, every later failure writes a failed receipt. Two
    cases intentionally create no directory and therefore no receipt:
    an invalid run_id, and an input path that fails the read-free path check.
    Those are evidenced by the outer command record instead.
    """
    started = _now()
    if output_root is None:
        output_root = OUTPUT_ROOT

    run_id = validate_run_id(run_id)
    # Path shape/root check only; nothing is read yet.
    input_rel_n = normalize_rel(input_rel, INPUT_ROOTS)

    out_dir = output_root / run_id
    try:
        out_dir.mkdir(parents=False, exist_ok=False)
    except FileExistsError as exc:
        raise CheckError("run_id_exists", f"{out_dir} already exists; refusing to overwrite") from exc
    except OSError as exc:
        raise CheckError("output_unwritable", f"cannot create {out_dir}: {exc}") from exc

    ctx: dict = {"input_rel": input_rel_n}
    try:
        input_obj = load_json(resolve_rel(input_rel_n))
        ctx = _validate_input(input_obj)
        ctx["input_rel"] = input_rel_n
        ctx["check_id"] = input_obj["check_id"]

        resolved = _resolve_report(ctx)
        receipt_raw = load_json(resolve_rel(resolved["receipt_rel"]))
        source_map = {s["path"]: s for s in ctx["sources"]}
        reads_info = _validate_receipt(receipt_raw, ctx | {"report_rel": resolved["report_rel"],
                                                          "report_sha": resolved["report_sha"],
                                                          "source": resolved["source"]}, source_map)
        index_file = load_json(resolve_rel(next(s["path"] for s in ctx["sources"]
                                                if s["path"].endswith("/index.json"))))
        index_info = _check_index_and_rows(ctx | {"source": resolved["source"]}, receipt_raw, source_map)
        _check_index_window(resolved["report"], index_file,
                            resolved["source"]["kind"] == "derived")

        source_time = summarize_source_time(index_info["rows"], ctx["as_of"], ctx["max_lag"])
        _check_claim_consistency(resolved["report"], source_time)
        analysis = analyze(resolved["report"], ctx, source_time)

        ended = _now()
        extra = {
            "out_dir_rel": out_dir.resolve().relative_to(PROJECT_ROOT).as_posix(),
            "argv": argv if argv is not None else sys.argv,
            "cwd": str(Path.cwd()),
            "python": sys.version.split()[0],
            "started_at": _iso(started),
            "ended_at": _iso(ended),
            "input_rel": input_rel_n,
            "index_rel": index_info["index_rel"],
            "index_sha256": index_info["index_sha256"],
            "rows_rel": index_info["rows_rel"],
            "rows_original_rel": index_info["rows_original_rel"],
            "rows_override": index_info["rows_override"],
            "manifest_rel": index_info["manifest_rel"],
        }
        markdown = render_markdown(ctx, resolved, analysis, extra)
        md_path = out_dir / "freshness.md"
        md_path.write_bytes(markdown.encode("utf-8"))
        result_sha = sha256_bytes(markdown.encode("utf-8"))

        receipt = {
            "schema": SCHEMA_RECEIPT,
            "status": "completed",
            "mode": "TEST",
            "run_id": run_id,
            "check_id": ctx["check_id"],
            "as_of": {"precision": "date", "value": ctx["as_of"].isoformat()},
            "rule": ctx["rule"],
            "input": {"path": input_rel_n, "sha256": sha256_bytes(read_bytes(resolve_rel(input_rel_n)))},
            "report": {"path": resolved["report_rel"], "sha256": resolved["report_sha"]},
            "report_receipt": {"path": resolved["receipt_rel"], "sha256": resolved["receipt_sha"]},
            "derived": resolved["source"]["kind"] == "derived",
            "derived_from": resolved["source"]["derivation"].get("derived_from") if resolved["source"]["kind"] == "derived" else None,
            "sources": [{"source_id": s["source_id"], "path": s["path"], "sha256": s["sha256"]}
                        for s in sorted(ctx["sources"], key=lambda s: s["path"])],
            "reads_checked": reads_info["reads"],
            "index": {"path": index_info["index_rel"], "sha256": index_info["index_sha256"]},
            "rows": {"analyzed": index_info["rows_rel"], "original": index_info["rows_original_rel"],
                     "override": index_info["rows_override"]},
            "manifest": {"path": index_info["manifest_rel"]},
            "results": {
                "coverage": analysis["coverage"],
                "coverage_rows": analysis["coverage_rows"],
                "freshness": analysis["freshness"],
                "freshness_flags": analysis["freshness_flags"],
                "latest_period": analysis["latest_period"],
                "lag_days": analysis["lag_days"],
                "source_time": {
                    "verdict": source_time["verdict"],
                    "reason": source_time["reason"],
                    "subset": source_time["subset"],
                    "per_row": source_time["per_row"],
                },
            },
            "due_expected_periods": analysis["due"],
            "future_expected_periods": analysis["future_expected"],
            "future_report_members": analysis["future_members"],
            "unexpected_periods": analysis["unexpected_periods"],
            "unexpected_rows": analysis["unexpected_rows"],
            "original_report_claims": resolved["report"]["claims"],
            "started_at": extra["started_at"],
            "ended_at": extra["ended_at"],
            "argv": extra["argv"],
            "cwd": extra["cwd"],
            "python": extra["python"],
            "result": "freshness.md",
            "result_sha256": result_sha,
            "error": None,
        }
        _write_receipt(out_dir, receipt)
        return {"out_dir": out_dir, "markdown": markdown, "receipt": receipt}
    except BaseException as exc:
        _write_failure(out_dir, run_id, input_rel_n, exc)
        raise


def _write_receipt(out_dir: Path, receipt: dict) -> None:
    tmp = out_dir / "receipt.json"
    data = json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    tmp.write_bytes(data.encode("utf-8"))


# Issue #5: a separate, closed current-run seam. Legacy roots/pins stay unchanged.
GENERATOR_SHA256 = "cd227bf78aeccba52f5226196326a83924679ff3ad25aa4a17055a6075f32c0a"
ENTRY_ROOT = "w4_report_entry_test/TEST/output"


def reject_current_links(path: Path) -> None:
    for part in (path, *path.parents):
        # stat() follows a junction on Python 3.10; lstat() exposes REPARSE_POINT.
        if part.is_symlink() or (part.exists() and getattr(part.lstat(), "st_file_attributes", 0) & 1024):
            raise CheckError("path_link", f"link/reparse path rejected: {part}")


def current_path(rel: str) -> Path:
    """Only new entry output; reject every symlink/reparse component, even in-root."""
    normalize_rel(rel, (ENTRY_ROOT,))
    path = PROJECT_ROOT / rel
    reject_current_links(path)
    # Also require lexical containment; resolving an alias cannot grant access.
    if not rel.startswith(ENTRY_ROOT + "/"):
        raise CheckError("path_outside_roots", rel)
    return path


def load_report_generator():
    """Use exact unchanged legacy generator; isolated checkout has an explicit byte copy."""
    import importlib.util
    path = PROJECT_ROOT / "w4_theme_report_test/src/theme_report.py"
    if not path.exists():
        path = PROJECT_ROOT / "w4_report_entry_test/TEST/input/theme_report.py"
    reject_current_links(path)
    if sha256_bytes(read_bytes(path)) != GENERATOR_SHA256:
        raise CheckError("generator_pin_mismatch", str(path))
    spec = importlib.util.spec_from_file_location("entry_frozen_theme_report", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_current_source_paths(generator, scenario: str) -> None:
    """Preflight the exact 12 frozen names before the unchanged loader reads bytes."""
    if scenario not in PINS:
        raise CheckError("current_identity", "only normal/backfilled TEST sources")
    root = PROJECT_ROOT / "w3_theme_replay_test"
    collection = generator.PREFIX + scenario
    names = [f"TEST/output/{collection}/index.json", f"evidence/{collection}.json"]
    names += [f"TEST/output/{collection}/card_C{n}.md" for n in range(1, 7)]
    names += [f"TEST/output/{collection}/summary.md"]
    names += [generator.PINS[scenario][2] + "/" + name for name in ("owner.json", "manifest.json", "rows.jsonl")]
    for name in names:
        reject_current_links(root / name)


def run_current_check(input_rel: str, run_id: str, argv=None) -> dict:
    """Check only this entry's newly generated report, never an old pin or derived fixture.

    Frozen index absolute strings are identities in the unchanged byte-pinned
    generator, never read instructions. No legacy path conversion is loosened.
    """
    run_id = validate_run_id(run_id)
    base = f"{ENTRY_ROOT}/{run_id}"
    if input_rel != base + "/check_input.json":
        raise CheckError("current_identity", "input must belong to the same entry run")
    input_path = current_path(input_rel)
    out_dir = current_path(base + "/check")
    try:
        out_dir.mkdir(exist_ok=False)
    except FileExistsError as exc:
        raise CheckError("run_id_exists", str(out_dir)) from exc
    started = _now()
    try:
        obj = load_json(input_path)
        if obj.get("check_id") != run_id or obj.get("current_run") != {"run_id": run_id, "scenario": obj.get("scenario")}:
            raise CheckError("current_identity", "current_run does not match this attempt")
        scenario = obj.get("scenario")
        if scenario not in PINS or obj.get("derived_from") is not None:
            raise CheckError("current_identity", "only normal/backfilled current TEST runs")
        ctx = _validate_input(obj)
        ctx["input_rel"] = input_rel
        report_rel = base + f"/generation/TEST/output/{run_id}/report.md"
        receipt_rel = report_rel.rsplit("/", 1)[0] + "/receipt.json"
        if ctx["report"]["path"] != report_rel or ctx["report"]["receipt_path"] != receipt_rel:
            raise CheckError("current_identity", "report/receipt must be this run's exact pair")
        report_path, receipt_path = current_path(report_rel), current_path(receipt_rel)
        data, receipt_data = read_bytes(report_path), read_bytes(receipt_path)
        report_sha, receipt_sha = sha256_bytes(data), sha256_bytes(receipt_data)
        if report_sha != ctx["report"]["sha256"] or receipt_sha != ctx["report"]["receipt_sha256"]:
            raise CheckError("pin_mismatch", "current report/receipt bytes changed")
        receipt = load_json(receipt_path)
        if receipt.get("mode") != "TEST":
            raise CheckError("fake_real", "current receipt must be TEST")
        if (receipt.get("schema") != "test-theme-report-v1" or receipt.get("status") != "completed"
                or receipt.get("error") is not None or receipt.get("run_id") != run_id
                or receipt.get("scenario") != scenario or receipt.get("report") != "report.md"
                or receipt.get("report_sha256") != report_sha):
            raise CheckError("receipt_mismatch", "invalid current generation receipt")
        generator = load_report_generator()
        check_current_source_paths(generator, scenario)
        root = PROJECT_ROOT / "w3_theme_replay_test"
        reads = []
        model = generator.load_collection(root, scenario, reads)
        # Exact closed read set: prevents extra roots, missing members and hash substitutions.
        if receipt.get("reads") != reads or receipt.get("source_index_sha256") != model["index_sha256"]:
            raise CheckError("receipt_mismatch", "current receipt differs from frozen source closure")
        expected_sources = [{"source_id": f"frozen_{i}",
                             "path": Path(item["path"]).relative_to(PROJECT_ROOT).as_posix(),
                             "sha256": item["sha256"]} for i, item in enumerate(reads)]
        if ctx["sources"] != expected_sources:
            raise CheckError("source_not_mapped", "current sources must equal the frozen read closure")
        index_rel = "w3_theme_replay_test/" + model["output_rel"] + "/index.json"
        index = load_json(resolve_rel(index_rel))
        if (index.get("metadata", {}).get("output_collection_id") != PINS[scenario]["collection"]
                or model["index_sha256"] != PINS[scenario]["index_sha256"]):
            raise CheckError("receipt_mismatch", "frozen collection identity mismatch")
        rows_rel = "w3_theme_replay_test/" + model["input_rel"] + "/rows.jsonl"
        manifest_rel = "w3_theme_replay_test/" + model["input_rel"] + "/manifest.json"
        manifest = load_json(resolve_rel(manifest_rel))
        rows_data = read_bytes(resolve_rel(rows_rel))
        if (manifest.get("mode") != "TEST" or
                manifest.get("fabricated_event_assumption") != "TEST_ONLY_NOT_REAL_OBSERVATION"):
            raise CheckError("fake_real", "frozen manifest must be explicitly fabricated TEST")
        if manifest.get("material_sha256") != sha256_bytes(rows_data):
            raise CheckError("read_hash_mismatch", "manifest/rows mismatch")
        # Reuse pure presentation to check every number, claim and source link.
        generated_at = receipt.get("generated_at")
        try:
            times = [datetime.fromisoformat(receipt[k]) for k in ("started_at", "ended_at")]
            generated = datetime.fromisoformat(generated_at)
            if any(t.tzinfo is None for t in [*times, generated]) or not (
                    times[0].replace(microsecond=0) <= generated <= times[1]):
                raise ValueError("generation time outside its attempt")
        except (ValueError, TypeError, KeyError) as exc:
            raise CheckError("receipt_mismatch", "invalid generation timeline") from exc
        expected = generator.render_report(model, generator.make_links(root, model, report_path.parent), generated_at)
        if data != expected.encode("utf-8"):
            raise CheckError("current_content_mismatch", "report differs from the frozen-source rendering")
        parsed = parse_report(data.decode("utf-8"))
        _check_index_window(parsed, index, False)
        rows = [json.loads(line) for line in rows_data.decode("utf-8").splitlines() if line.strip()]
        source_time = summarize_source_time(rows, ctx["as_of"], ctx["max_lag"])
        _check_claim_consistency(parsed, source_time)
        analysis = analyze(parsed, ctx, source_time)
        resolved = {"report_rel": report_rel, "receipt_rel": receipt_rel,
                    "report_sha": report_sha, "receipt_sha": receipt_sha,
                    "report": parsed, "source": {"kind": "current", "scenario": scenario}}
        extra = {"out_dir_rel": base + "/check", "input_rel": input_rel,
                 "index_rel": index_rel, "index_sha256": model["index_sha256"],
                 "rows_rel": rows_rel, "rows_original_rel": rows_rel, "rows_override": False,
                 "manifest_rel": manifest_rel, "started_at": _iso(started), "ended_at": _iso(_now()),
                 "argv": list(argv or sys.argv), "cwd": str(Path.cwd()), "python": sys.version}
        markdown = render_markdown(ctx, resolved, analysis, extra)
        with (out_dir / "freshness.md").open("xb") as stream:
            stream.write(markdown.encode("utf-8"))
        result = {"schema": SCHEMA_RECEIPT, "status": "completed", "mode": "TEST",
                  "run_id": run_id, "source_kind": "current", "derived": False,
                  "input": {"path": input_rel, "sha256": sha256_bytes(read_bytes(input_path))},
                  "report": {"path": report_rel, "sha256": report_sha},
                  "report_receipt": {"path": receipt_rel, "sha256": receipt_sha},
                  "sources": expected_sources, "results": analysis,
                  "original_report_claims": parsed["claims"], "execution": extra,
                  "result": "freshness.md", "result_sha256": sha256_bytes(markdown.encode("utf-8")), "error": None}
        _write_receipt(out_dir, result)
        return {"out_dir": out_dir, "receipt": result, "markdown": markdown}
    except BaseException as exc:
        _write_failure(out_dir, run_id, input_rel, exc)
        raise


def _write_failure(out_dir: Path, run_id: str, input_rel: str, exc: BaseException) -> None:
    code = exc.code if isinstance(exc, CheckError) else type(exc).__name__
    detail = exc.detail if isinstance(exc, CheckError) else str(exc)
    payload = {
        "schema": SCHEMA_RECEIPT,
        "status": "failed",
        "mode": "TEST",
        "run_id": run_id,
        "input": {"path": input_rel},
        "error": {"code": code, "detail": detail},
        "finished_at": _iso(_now()),
        "result": None,
        "orphan_report": (out_dir / "freshness.md").exists(),
        "note": "当前运行失败；不返回任何旧成功结果。孤文件永不视为完成。",
    }
    try:
        (out_dir / "receipt.json").write_bytes(
            (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    argv = list(sys.argv if argv is None else argv)
    args = argv[1:]
    input_rel = None
    run_id = None
    i = 0
    while i < len(args):
        if args[i] == "--input" and i + 1 < len(args):
            input_rel = args[i + 1]
            i += 2
        elif args[i] == "--run-id" and i + 1 < len(args):
            run_id = args[i + 1]
            i += 2
        else:
            print(f"error: unknown argument {args[i]!r}", file=sys.stderr)
            return 2
    if not input_rel:
        print("error: --input is required", file=sys.stderr)
        return 2
    if run_id is None:
        run_id = "freshness_" + uuid.uuid4().hex[:8]
    try:
        result = run_check(input_rel, run_id, argv=argv)
    except CheckError as exc:
        print(f"failed [{exc.code}]: {exc.detail}", file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected: still fail loudly, no old success
        print(f"failed [internal]: {exc!r}", file=sys.stderr)
        return 2
    print(str(result["out_dir"] / "freshness.md"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
