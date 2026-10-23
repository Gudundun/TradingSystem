"""Targeted tests for the W4 pure-TEST freshness check.

Run from the project root:

    PYTHONDONTWRITEBYTECODE=1 py -3 -B -m unittest discover -s w4_freshness_test/tests -p test_freshness_check.py -v

All fixtures are created under w4_freshness_test/TEST/fixtures/ and kept after
the run for inspection. No old W2/W3 program or test is imported or executed.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve()
PROJECT_ROOT = HERE.parents[2]
SRC = HERE.parents[1] / "src"
sys.path.insert(0, str(SRC))

import freshness_check as fc  # noqa: E402

FIXTURES = HERE.parents[1] / "TEST" / "fixtures"
INPUTS = HERE.parents[1] / "TEST" / "input"
OUTPUTS = HERE.parents[1] / "TEST" / "output"

NORMAL_PIN = fc.PINS["normal"]
BACKFILLED_PIN = fc.PINS["backfilled"]

# Every run gets its own fixture/output names so re-running never overwrites
# earlier evidence and never trips the same-name guard by accident.
RUN_TOKEN = uuid.uuid4().hex[:6]


def _sha(path: Path) -> str:
    return fc.sha256_bytes(path.read_bytes())


class Fixture:
    """One derived report fixture inside w4_freshness_test/TEST/fixtures/<case>/."""

    def __init__(self, case: str, base_report_rel: str, base_receipt_rel: str,
                 report_transform=None, receipt_transform=None, rows_override=None):
        case = f"{case}_{RUN_TOKEN}"
        self.case = case
        self.dir = FIXTURES / case
        if self.dir.exists():
            raise RuntimeError(f"fixture {case} already exists; refusing to overwrite")
        self.dir.mkdir(parents=True)
        base_report = PROJECT_ROOT / base_report_rel
        base_receipt = PROJECT_ROOT / base_receipt_rel
        report_text = base_report.read_text(encoding="utf-8")
        if report_transform:
            report_text = report_transform(report_text)
        if "DERIVED TEST FIXTURE" not in report_text:
            # Explicit derived identity; never presented as a new official version.
            report_text = report_text.replace(
                "\n\n## 1. 发生了什么",
                "\n\n**DERIVED TEST FIXTURE；派生负例，不是原周报的新版本。**\n\n## 1. 发生了什么",
                1,
            )
        receipt = json.loads(base_receipt.read_text(encoding="utf-8"))
        if receipt_transform:
            receipt = receipt_transform(receipt)
        receipt.update({
            "run_id": case,
            "scenario": "derived",
            "mode": "TEST",
            "status": "completed",
            "error": None,
            "report": "report.md",
        })
        # Derived reports keep the original source links; receipt reads are
        # rewritten to reflect the derived report hash only.
        (self.dir / "report.md").write_text(report_text, encoding="utf-8")
        receipt["report_sha256"] = _sha(self.dir / "report.md")
        (self.dir / "receipt.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")

        changes = [
            {"file": "report.md", "from_sha256": _sha(base_report), "to_sha256": _sha(self.dir / "report.md")},
            {"file": "receipt.json", "from_sha256": _sha(base_receipt), "to_sha256": _sha(self.dir / "receipt.json")},
        ]
        overrides = {}
        if rows_override is not None:
            rows_name = "rows.jsonl"
            (self.dir / rows_name).write_text(rows_override, encoding="utf-8")
            changes.append({"file": rows_name,
                            "from_sha256": "n/a (synthetic TEST rows)",
                            "to_sha256": _sha(self.dir / rows_name)})
            overrides["rows"] = rows_name
        derivation = {
            "schema": fc.SCHEMA_DERIVATION,
            "mode": "TEST",
            "derived_case": case,
            "derived_from": {
                "report": base_report_rel,
                "report_sha256": _sha(base_report),
                "receipt": base_receipt_rel,
                "receipt_sha256": _sha(base_receipt),
            },
            "changes": changes,
            "source_overrides": overrides,
            "note": "仅本轮负例夹具；不是原周报的新版本，也不构成原验收的复验或背书。",
        }
        (self.dir / "derivation.json").write_text(
            json.dumps(derivation, ensure_ascii=False, indent=2), encoding="utf-8")

    @property
    def report_rel(self) -> str:
        return self.dir.relative_to(PROJECT_ROOT).as_posix() + "/report.md"

    @property
    def receipt_rel(self) -> str:
        return self.dir.relative_to(PROJECT_ROOT).as_posix() + "/receipt.json"

    def input_path(self, name: str, **overrides) -> Path:
        base = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        base["report"] = {
            "path": self.report_rel,
            "sha256": _sha(self.dir / "report.md"),
            "receipt_path": self.receipt_rel,
            "receipt_sha256": _sha(self.dir / "receipt.json"),
        }
        base["derived_from"] = self.case
        base.update(overrides)
        path = self.dir / name
        path.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
        return path


def rel(path) -> str:
    """Project-relative POSIX path, as the CLI requires."""
    if isinstance(path, str):
        path = Path(path)
    return path.resolve().relative_to(PROJECT_ROOT).as_posix()


def run(input_rel: str, run_id: str) -> dict:
    return fc.run_check(input_rel, run_id, output_root=OUTPUTS)


class BaseCase(unittest.TestCase):
    run_prefix = "t_"

    def check(self, input_rel: str, run_id: str):
        return run(input_rel, f"{self.run_prefix}{RUN_TOKEN}_{run_id}")

    def assertFails(self, input_rel: str, run_id: str, code: str):
        full_id = f"{self.run_prefix}{RUN_TOKEN}_{run_id}"
        with self.assertRaises(fc.CheckError) as cm:
            run(input_rel, full_id)
        self.assertEqual(cm.exception.code, code, cm.exception)
        out = OUTPUTS / full_id
        self.assertTrue((out / "receipt.json").is_file(), "failure receipt must be kept")
        self.assertFalse((out / "freshness.md").exists(), "failure must not leave a result")
        receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["result"], None)
        return receipt


class PinnedReports(BaseCase):
    def test_normal_is_stale_but_complete(self):
        result = self.check("w4_freshness_test/TEST/input/normal_20261019.json", "normal")
        r = result["receipt"]["results"]
        self.assertEqual(r["coverage"], "COMPLETE")
        self.assertEqual(r["freshness"], "STALE")
        self.assertEqual(r["latest_period"], "2026-10-06")
        self.assertEqual(r["lag_days"], 13)
        self.assertEqual(r["source_time"]["verdict"], "UNKNOWN")
        self.assertEqual(result["receipt"]["future_report_members"], [])

    def test_backfilled_keeps_backfilled_and_partial_unknown(self):
        result = self.check("w4_freshness_test/TEST/input/backfilled_20261019.json", "backfilled")
        st = result["receipt"]["results"]["source_time"]
        self.assertEqual(st["verdict"], "PARTIAL_UNKNOWN")
        self.assertEqual(st["subset"]["rows"], ["TEST-RP2"])
        self.assertEqual(st["subset"]["verdict"], "STALE")
        rp2 = next(r for r in st["per_row"] if r["row_id"] == "TEST-RP2")
        self.assertIn("BACKFILLED", rp2["flags"])
        self.assertEqual(result["receipt"]["original_report_claims"]["backfilled"], ["TEST-RP2"])

    def test_result_hash_matches_receipt(self):
        result = self.check("w4_freshness_test/TEST/input/normal_20261019.json", "hashmatch")
        md = (result["out_dir"] / "freshness.md").read_bytes()
        self.assertEqual(fc.sha256_bytes(md), result["receipt"]["result_sha256"])

    def test_markdown_links_exist_and_resolve(self):
        result = self.check("w4_freshness_test/TEST/input/backfilled_20261019.json", "links")
        md = result["markdown"]
        targets = re.findall(r"\]\(<([^>]+)>\)", md)
        self.assertGreaterEqual(len(targets), 6, targets)
        out_dir = result["out_dir"]
        for target in targets:
            resolved = (out_dir / target).resolve()
            self.assertTrue(resolved.exists(), f"link target missing: {target}")
            self.assertTrue(resolved.is_relative_to(PROJECT_ROOT), target)
            self.assertNotIn("\\", target)
        joined = "\n".join(targets)
        for expected in ("delivery_backfilled_v1/report.md", "delivery_backfilled_v1/receipt.json",
                         "backfilled_20261019.json", "_backfilled/index.json",
                         "_backfilled/rows.jsonl", "_backfilled/manifest.json"):
            self.assertIn(expected, joined)

    def test_markdown_shows_all_five_time_lines(self):
        result = self.check("w4_freshness_test/TEST/input/normal_20261019.json", "times")
        md = result["markdown"]
        self.assertIn("## 五条时间线", md)
        self.assertIn("原报告整理时间：`2026-10-18T11:48:55+00:00`", md)
        self.assertIn("原回放生成时间：`2026-10-18T09:00:17+00:00`", md)
        self.assertIn("second_with_offset", md)
        self.assertIn("测试 as_of：`2026-10-19`（日精度", md)
        self.assertIn("报告实际观察窗：`2026-10-01` 至 `2026-10-06`", md)
        self.assertNotIn("00:00:00", md, "no padded/synthesized clock time")
        receipt = result["receipt"]
        self.assertEqual(receipt["report"]["path"].endswith("delivery_normal_v2/report.md"), True)

    def test_source_time_cells_keep_precision_and_invalid_values(self):
        rows = [
            {"row_id": "R1", "period_end": {"precision": "date", "value": "2026-10-01"},
             "source_timestamp": {"precision": "second", "value": "2026-10-01T09:00:00"},
             "available_at": {"precision": "date", "value": "2026-10-02"},
             "accessed_at": {"precision": None, "value": None},
             "conflict": False, "conflict_reason": "none"},
        ]
        cell = fc._time_cell(fc._raw_time_cell(rows[0]["source_timestamp"]))
        self.assertEqual(cell, "2026-10-01T09:00:00（second）")
        summary = fc.summarize_source_time(rows, fc.date(2026, 10, 19), 1)
        row = summary["per_row"][0]
        self.assertIn("INVALID_TIME", row["flags"])
        self.assertIn("BLOCKED", row["flags"])
        self.assertEqual(row["raw_fields"]["source_timestamp"]["precision"], "second")
        self.assertEqual(row["raw_fields"]["accessed_at"]["value"], None)
        self.assertEqual(summary["verdict"], "BLOCKED")


class CoverageAndFreshness(BaseCase):
    reports = {}

    @classmethod
    def setUpClass(cls):
        def add_row(date_str, selected, expected):
            def transform(text):
                marker = "\n\n## 2. 依据在哪里"
                row = (f"| [DERIVED TEST FIXTURE {date_str}]"
                       f"(../../../../w3_theme_replay_test/TEST/output/coordinator_final_19a95c9ec6814cf8a2cf0790a6b6f6fd_normal/card_C1.md) "
                       f"| 派生负例，无合格相邻对 | 派生负例，无合格相邻对 | {selected}／{expected} |")
                return text.replace(marker, "\n" + row + marker, 1)
            return transform

        def missing_middle(text):
            return "\n".join(line for line in text.splitlines()
                             if not line.startswith("| [2026-10-03]")) + "\n"

        cls.reports["missing_middle"] = Fixture("t_missing_middle", NORMAL_PIN["report"],
                                                NORMAL_PIN["receipt"], missing_middle)
        cls.reports["future_member"] = Fixture("t_future_member", NORMAL_PIN["report"],
                                               NORMAL_PIN["receipt"], add_row("2026-10-20", 5, 5))
        cls.reports["zero_selected_latest"] = Fixture("t_zero_selected", NORMAL_PIN["report"],
                                                      NORMAL_PIN["receipt"], add_row("2026-10-18", 0, 0))
        cls.reports["unexpected_due"] = Fixture("t_unexpected_due", NORMAL_PIN["report"],
                                                NORMAL_PIN["receipt"], add_row("2026-10-17", 2, 2))

    def test_max_date_present_but_middle_gap(self):
        fixture = self.reports["missing_middle"]
        result = self.check(rel(fixture.input_path("input.json")), "missing_middle")
        r = result["receipt"]["results"]
        self.assertEqual(r["coverage"], "INCOMPLETE")
        self.assertEqual(r["freshness"], "STALE")
        gap = [row for row in r["coverage_rows"] if row["status"] == "MISSING_FROM_REPORT"]
        self.assertEqual([row["period_id"] for row in gap], ["P3"])

    def test_future_member_blocks_complete_and_freshness(self):
        fixture = self.reports["future_member"]
        result = self.check(rel(fixture.input_path("input.json")), "future_member")
        r = result["receipt"]["results"]
        self.assertEqual(r["coverage"], "COMPLETE_FUTURE_BLOCKED")
        self.assertEqual(r["freshness"], "STALE")
        self.assertIn("UNKNOWN(FUTURE_MEMBER)", r["freshness_flags"])
        members = result["receipt"]["future_report_members"]
        self.assertEqual([m["day"] for m in members], ["2026-10-20"])
        self.assertIn("## 未来成员", result["markdown"])
        self.assertIn("2026-10-20", result["markdown"])

    def test_future_member_outside_expected_is_still_flagged(self):
        fixture = self.reports["future_member"]
        input_rel = rel(fixture.input_path("input.json", expected_periods=[
            {"period_id": "P1", "end": {"precision": "date", "value": "2026-10-01"}}
        ]))
        result = self.check(input_rel, "future_outside_expected")
        self.assertEqual([m["day"] for m in result["receipt"]["future_report_members"]], ["2026-10-20"])
        self.assertFalse(result["receipt"]["future_report_members"][0]["in_expected"])

    def test_zero_selected_newest_row_does_not_satisfy(self):
        fixture = self.reports["zero_selected_latest"]
        result = self.check(rel(fixture.input_path("input.json")), "zero_selected")
        r = result["receipt"]["results"]
        self.assertEqual(r["latest_period"], "2026-10-06")
        self.assertEqual(r["freshness"], "STALE")
        self.assertIn({"period_id": "P6", "end": "2026-10-06", "status": "PRESENT", "selected": 6},
                      r["coverage_rows"])

    def test_unexpected_latest_downgrades_freshness(self):
        fixture = self.reports["unexpected_due"]
        result = self.check(rel(fixture.input_path("input.json")), "unexpected_due")
        r = result["receipt"]["results"]
        self.assertEqual(r["latest_period"], "2026-10-17")
        self.assertEqual(r["freshness"], "UNKNOWN(LATEST_BEYOND_EXPECTED)")
        self.assertIn("2026-10-17", result["receipt"]["unexpected_periods"])

    def test_due_empty_is_unknown_not_complete(self):
        case = FIXTURES / f"t_due_empty_{RUN_TOKEN}"
        case.mkdir(parents=True)
        input_obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        input_obj["as_of"]["value"] = "2026-09-30"
        input_rel = case / "input.json"
        input_rel.write_text(json.dumps(input_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        result = self.check(rel(input_rel), "due_empty")
        r = result["receipt"]["results"]
        self.assertEqual(r["coverage"], "UNKNOWN(NO_DUE_EXPECTATIONS)")
        self.assertEqual(r["freshness"], "UNKNOWN(NO_DUE_MATERIAL_IN_REPORT)")
        self.assertEqual(len(result["receipt"]["future_expected_periods"]), 6)

    def test_day_precision_boundaries(self):
        def make(as_of):
            obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
            obj["as_of"]["value"] = as_of
            here = FIXTURES / f"t_boundary_{as_of}_{RUN_TOKEN}" / "input.json"
            here.parent.mkdir(parents=True, exist_ok=True)
            here.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
            return rel(here)

        satisfied = self.check(make("2026-10-07"), "boundary_satisfied")["receipt"]["results"]
        self.assertEqual(satisfied["lag_days"], 1)
        self.assertEqual(satisfied["freshness"], "SATISFIED")
        stale = self.check(make("2026-10-08"), "boundary_stale")["receipt"]["results"]
        self.assertEqual(stale["lag_days"], 2)
        self.assertEqual(stale["freshness"], "STALE")

    def test_generation_time_newer_but_data_stale(self):
        result = self.check("w4_freshness_test/TEST/input/normal_20261019.json", "generation_time")
        self.assertIn("整理时间不改变观察期", result["markdown"])
        self.assertEqual(result["receipt"]["results"]["freshness"], "STALE")


class SourceTime(BaseCase):
    def _fixture(self, case, rows_transform):
        base_rows = (PROJECT_ROOT / "w3_theme_replay_test/TEST/input/v1/rows.jsonl").read_text(encoding="utf-8")
        rows = [json.loads(line) for line in base_rows.splitlines() if line.strip()]
        rows_transform(rows)
        text = "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + "\n"
        return Fixture(case, NORMAL_PIN["report"], NORMAL_PIN["receipt"], rows_override=text)

    def test_mixed_known_and_unknown_is_not_satisfied(self):
        def transform(rows):
            rows[0]["source_timestamp"] = {"precision": "date", "value": "2026-10-01"}
            rows[0]["available_at"] = {"precision": "date", "value": "2026-10-18"}
            rows[0]["accessed_at"] = {"precision": "date", "value": "2026-10-18"}

        fixture = self._fixture("t_mixed_source_time", transform)
        self.assertFails(rel(fixture.input_path("input.json")), "mixed_claims", "claims_mismatch")

    def test_partial_three_fields_is_partial_unknown(self):
        def transform(rows):
            for row in rows:
                row["source_timestamp"] = {"precision": "date", "value": row["period_end"]["value"]}
                row["available_at"] = {"precision": "date", "value": "2026-10-18"}
                row["accessed_at"] = {"precision": "date", "value": "2026-10-18"}
            rows[2]["accessed_at"] = {"precision": None, "value": None}

        fixture = self._fixture("t_partial_fields", transform)
        # The report still claims every row is UNKNOWN; that mismatch is the
        # first check to fire, so exercise the classifier directly as well.
        with self.assertRaises(fc.CheckError):
            run(rel(fixture.input_path("input.json")), "t_partial_fields")
        rows = [json.loads(line) for line in (fixture.dir / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
        summary = fc.summarize_source_time(rows, fc.date(2026, 10, 19), 1)
        self.assertEqual(summary["verdict"], "PARTIAL_UNKNOWN")
        self.assertEqual(summary["subset"]["verdict"], "SATISFIED")
        self.assertIn("TEST-RP3", summary["partial_rows"])

    def test_conflict_flag_without_times_blocks(self):
        def transform(rows):
            rows[1]["conflict"] = True
            rows[1]["conflict_reason"] = "SYNTHETIC_TEST_CONFLICT"

        fixture = self._fixture("t_conflict_flag", transform)
        # BLOCKED is a result state, not an input error: the run completes and
        # records the blocked rows rather than failing the check.
        result = run(rel(fixture.input_path("input.json")), "t_conflict_" + RUN_TOKEN)
        self.assertEqual(result["receipt"]["results"]["source_time"]["verdict"], "BLOCKED")
        rows = [json.loads(line) for line in (fixture.dir / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
        summary = fc.summarize_source_time(rows, fc.date(2026, 10, 19), 1)
        self.assertEqual(summary["verdict"], "BLOCKED")
        self.assertIn("TEST-RP2", summary["blocked_rows"])

    def test_time_conflict_blocks(self):
        def transform(rows):
            rows[0]["source_timestamp"] = {"precision": "date", "value": "2026-10-05"}
            rows[0]["available_at"] = {"precision": "date", "value": "2026-10-02"}
            rows[0]["accessed_at"] = {"precision": "date", "value": "2026-10-03"}

        fixture = self._fixture("t_time_conflict", transform)
        rows = [json.loads(line) for line in (fixture.dir / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
        summary = fc.summarize_source_time(rows, fc.date(2026, 10, 19), 1)
        self.assertEqual(summary["verdict"], "BLOCKED")

    def test_future_source_time_blocks(self):
        def transform(rows):
            rows[0]["available_at"] = {"precision": "date", "value": "2026-10-25"}
            rows[0]["accessed_at"] = {"precision": "date", "value": "2026-10-25"}
            rows[0]["source_timestamp"] = {"precision": "date", "value": "2026-10-01"}

        fixture = self._fixture("t_future_source_time", transform)
        rows = [json.loads(line) for line in (fixture.dir / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
        summary = fc.summarize_source_time(rows, fc.date(2026, 10, 19), 1)
        self.assertEqual(summary["verdict"], "BLOCKED")
        self.assertIn("FUTURE_SOURCE_TIME", summary["per_row"][0]["flags"])

    def test_empty_available_set_does_not_crash(self):
        def transform(rows):
            for row in rows:
                row["source_timestamp"] = {"precision": "date", "value": row["period_end"]["value"]}

        fixture = self._fixture("t_empty_available", transform)
        rows = [json.loads(line) for line in (fixture.dir / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
        summary = fc.summarize_source_time(rows, fc.date(2026, 10, 19), 1)
        # 6.2: partial fields with no analyzable available_at falls back to UNKNOWN.
        self.assertEqual(summary["verdict"], "UNKNOWN")
        self.assertIsNone(summary["subset"])
        self.assertIn("available_at", summary["reason"])
        self.assertEqual(summary["partial_rows"], [r["row_id"] for r in rows])


class Failures(BaseCase):
    def test_missing_receipt(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["report"]["receipt_path"] = "w4_freshness_test/TEST/input/does_not_exist.json"
        path = FIXTURES / f"t_missing_receipt_{RUN_TOKEN}" / "input.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(path), "missing_receipt", "read_failed")

    def test_tampered_report_hash(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["report"]["sha256"] = "0" * 64
        path = FIXTURES / f"t_tampered_report_{RUN_TOKEN}" / "input.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(path), "tampered_report", "pin_mismatch")

    def test_bad_json_input_still_leaves_failed_receipt(self):
        case = FIXTURES / f"t_bad_json_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "input.json").write_text("{not json", encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "bad_json", "json_invalid")

    def test_invalid_run_id_creates_no_directory(self):
        run_id = "bad.id"
        with self.assertRaises(fc.CheckError) as cm:
            run("w4_freshness_test/TEST/input/normal_20261019.json", run_id)
        self.assertEqual(cm.exception.code, "bad_run_id")
        self.assertFalse((OUTPUTS / run_id).exists(), "invalid run_id must not create a directory")

    def test_extra_mapped_source_is_tolerated(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        sources = json.loads((INPUTS / "sources_normal.json").read_text(encoding="utf-8"))
        sources["entries"].append({
            "source_id": "extra_evidence",
            "path": "w3_theme_replay_test/evidence/coordinator_acceptance.json",
            "sha256": "c277dff0c413690d2206af37c5f69b9d2f65036d70e0a0e1a79db10acde62957",
        })
        case = FIXTURES / f"t_unmapped_evidence_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "sources.json").write_text(json.dumps(sources, ensure_ascii=False), encoding="utf-8")
        obj["sources_file"] = case.relative_to(PROJECT_ROOT).as_posix() + "/sources.json"
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        # An extra mapped source that the receipt never read is tolerated, but a
        # receipt read missing from the mapping is not; verify the inverse here.
        result = run(rel(case / "input.json"), "t_extra_" + RUN_TOKEN)
        self.assertEqual(result["receipt"]["status"], "completed")

    def test_receipt_read_not_in_mapping(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        sources = json.loads((INPUTS / "sources_normal.json").read_text(encoding="utf-8"))
        sources["entries"] = [e for e in sources["entries"] if e["source_id"] != "w3_normal_audit"]
        case = FIXTURES / f"t_unmapped_read_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "sources.json").write_text(json.dumps(sources, ensure_ascii=False), encoding="utf-8")
        obj["sources_file"] = case.relative_to(PROJECT_ROOT).as_posix() + "/sources.json"
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "unmapped_read", "source_not_mapped")

    def test_bad_index_identity(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["report"]["sha256"] = "0" * 64  # simple identity break
        case = FIXTURES / f"t_bad_identity_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "bad_identity", "pin_mismatch")

    def test_bad_as_of_precision(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["as_of"] = {"precision": "second", "value": "2026-10-19T00:00:00+08:00"}
        case = FIXTURES / f"t_bad_as_of_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "bad_as_of", "bad_as_of")

    def test_empty_expected_periods(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["expected_periods"] = []
        case = FIXTURES / f"t_empty_expected_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "empty_expected", "input_invalid")

    def test_fake_real_mode(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["mode"] = "PROD"
        case = FIXTURES / f"t_fake_real_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "fake_real", "fake_real")

    def test_path_escape(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["report"]["path"] = "docs/../../README.md"
        case = FIXTURES / f"t_path_escape_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "path_escape", "path_invalid")

    def test_absolute_path_rejected(self):
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["report"]["path"] = "E:/ChatGPT/_Projects/TradingSystem/README.md"
        case = FIXTURES / f"t_absolute_{RUN_TOKEN}"
        case.mkdir(parents=True)
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "absolute", "path_invalid")

    def test_duplicate_run_id_keeps_old_bytes(self):
        first = self.check("w4_freshness_test/TEST/input/normal_20261019.json", "dup")
        before = {p.name: p.read_bytes() for p in first["out_dir"].iterdir()}
        full_id = f"{self.run_prefix}{RUN_TOKEN}_dup"
        with self.assertRaises(fc.CheckError) as cm:
            run("w4_freshness_test/TEST/input/normal_20261019.json", full_id)
        self.assertEqual(cm.exception.code, "run_id_exists")
        receipt = json.loads((first["out_dir"] / "receipt.json").read_text(encoding="utf-8"))
        after = {p.name: p.read_bytes() for p in first["out_dir"].iterdir()}
        self.assertEqual(before, after)
        self.assertEqual(receipt["status"], "completed")

    def test_run_id_rejections(self):
        for bad in ("..", ".", "a.b", "a/b", "a\\b", "C:", "CON", "nul", " lead", "tail ", ""):
            with self.assertRaises(fc.CheckError, msg=bad) as cm:
                fc.validate_run_id(bad)
            self.assertEqual(cm.exception.code, "bad_run_id", bad)

    def test_derived_without_derivation_rejected(self):
        case = FIXTURES / f"t_no_derivation_{RUN_TOKEN}"
        case.mkdir(parents=True)
        shutil.copy(PROJECT_ROOT / NORMAL_PIN["report"], case / "report.md")
        shutil.copy(PROJECT_ROOT / NORMAL_PIN["receipt"], case / "receipt.json")
        receipt = json.loads((case / "receipt.json").read_text(encoding="utf-8"))
        receipt["run_id"] = case.name
        receipt["scenario"] = "derived"
        receipt["report_sha256"] = _sha(case / "report.md")
        (case / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        obj = json.loads((INPUTS / "normal_20261019.json").read_text(encoding="utf-8"))
        obj["report"] = {
            "path": case.relative_to(PROJECT_ROOT).as_posix() + "/report.md",
            "sha256": _sha(case / "report.md"),
            "receipt_path": case.relative_to(PROJECT_ROOT).as_posix() + "/receipt.json",
            "receipt_sha256": _sha(case / "receipt.json"),
        }
        (case / "input.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        self.assertFails(rel(case / "input.json"), "no_derivation", "derived_missing_derivation")

    def test_claims_mismatch_detected(self):
        def transform(rows):
            rows[1]["available_at"] = {"precision": "date", "value": "2026-10-04"}
            rows[1]["accessed_at"] = {"precision": "date", "value": "2026-10-04"}

        base = (PROJECT_ROOT / "w3_theme_replay_test/TEST/input/v1/rows.jsonl").read_text(encoding="utf-8")
        rows = [json.loads(line) for line in base.splitlines() if line.strip()]
        transform(rows)
        text = "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + "\n"
        fixture = Fixture("t_claims_mismatch", NORMAL_PIN["report"], NORMAL_PIN["receipt"], rows_override=text)
        self.assertFails(rel(fixture.input_path("input.json")), "claims_mismatch", "claims_mismatch")




class Issue5CurrentBoundary(unittest.TestCase):
    """Pure safety regressions; no files produced outside the new entry task."""

    def test_new_current_namespace_is_not_a_legacy_pin(self):
        with self.assertRaises(fc.CheckError) as cm:
            fc._classify_report_source('w4_report_entry_test/TEST/output/example/report.md', '0' * 64)
        self.assertEqual(cm.exception.code, 'report_not_allowed')

    def test_current_path_stays_in_the_new_output_root(self):
        for rel in ('docs/x', 'w4_report_entry_test/TEST/output/../x', 'E:/x',
                    'w4_report_entry_test/TEST/output_similar/x'):
            with self.assertRaises(fc.CheckError):
                fc.current_path(rel)

    def test_old_pin_bytes_are_still_mandatory(self):
        for scenario, pin in fc.PINS.items():
            with self.assertRaises(fc.CheckError) as cm:
                fc._classify_report_source(pin['report'], '0' * 64)
            self.assertEqual(cm.exception.code, 'pin_mismatch', scenario)


if __name__ == "__main__":
    unittest.main()
