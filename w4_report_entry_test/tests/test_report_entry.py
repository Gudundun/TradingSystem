"""Issue #5 targeted tests; every scene is retained, no tearDown deletion."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import unquote
import uuid

HOME = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("report_entry", HOME / "src/report_entry.py")
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)
fc = entry.fc


class EntryTests(unittest.TestCase):
    def name(self):
        return "t_" + uuid.uuid4().hex[:12]

    def complete(self, **kw):
        path = entry.run(run_id=self.name(), **kw)
        receipt = json.loads(path.with_name("entry_receipt.json").read_bytes())
        self.assertEqual(receipt["index_sha256"], entry.sha(path))
        self.assertEqual(receipt["status"], "completed")
        return path, receipt

    def adversarial(self, report_change=None, receipt_change=None, input_change=None, missing=None):
        """New negative scene from a retained successful seed, transformed before first write."""
        seed, old = self.complete()
        run_id = self.name()
        base = HOME / "TEST/output" / run_id
        base.mkdir()
        target = base / "generation/TEST/output" / run_id
        target.mkdir(parents=True)
        seed_report = entry.PROJECT / old["report"]["path"]
        data = seed_report.read_bytes()
        receipt = json.loads(seed_report.with_name("receipt.json").read_bytes())
        receipt["run_id"] = run_id
        if report_change:
            data = report_change(data)
        receipt["report_sha256"] = fc.sha256_bytes(data)
        if receipt_change:
            receipt_change(receipt)
        if missing != "report":
            (target / "report.md").write_bytes(data)
        receipt_data = (json.dumps(receipt, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if missing != "receipt":
            (target / "receipt.json").write_bytes(receipt_data)
        obj = json.loads(seed.with_name("check_input.json").read_bytes())
        obj["current_run"]["run_id"] = run_id
        obj["check_id"] = run_id
        obj["report"] = {"path": (target / "report.md").relative_to(entry.PROJECT).as_posix(),
                         "sha256": fc.sha256_bytes(data),
                         "receipt_path": (target / "receipt.json").relative_to(entry.PROJECT).as_posix(),
                         "receipt_sha256": fc.sha256_bytes(receipt_data)}
        if input_change:
            input_change(obj)
        entry.write_json(base / "check_input.json", obj)
        entry.write_json(base / "negative_scene.json", {"kind": "ADVERSARIAL_TEST_ONLY", "seed": str(seed),
                         "seed_entry_sha256": entry.sha(seed), "missing": missing,
                         "note": "New negative bytes; source seed and original frozen chain untouched."})
        return run_id, base

    def reject(self, code=None, **kw):
        run_id, base = self.adversarial(**kw)
        with self.assertRaises(Exception) as cm:
            fc.run_current_check((base / "check_input.json").relative_to(entry.PROJECT).as_posix(), run_id)
        if code:
            self.assertEqual(cm.exception.code, code)
        failed = json.loads((base / "check/receipt.json").read_bytes())
        self.assertEqual(failed["status"], "failed")
        self.assertIsNone(failed["result"])
        self.assertFalse((base / "check/freshness.md").exists())

    def test_normal_same_run_and_clickable_links(self):
        path, r = self.complete()
        self.assertIn(r["run_id"], r["report"]["path"])
        self.assertIn(r["run_id"], r["check"]["path"])
        self.assertEqual(r["results"]["coverage"], "COMPLETE")
        self.assertEqual(r["results"]["freshness"], "STALE")
        self.assertEqual(r["results"]["lag_days"], 13)
        self.assertEqual(r["results"]["source_time"]["verdict"], "UNKNOWN")
        self.assertEqual(len(r["actual_periods"]), 6)
        self.assertEqual(r["overall"], "COMPLETED_WITH_LIMITATIONS")
        checked = json.loads((path.parent / "check/receipt.json").read_bytes())
        self.assertEqual(checked["report"], {"path": r["report"]["path"], "sha256": r["report"]["sha256"]})
        self.assertEqual(checked["source_kind"], "current")
        self.assertFalse(checked["derived"])
        for md in (path, entry.PROJECT / r["report"]["path"], path.parent / "check/freshness.md"):
            for link in re.findall(r"\]\(<?([^)>]+)>?\)", md.read_text(encoding="utf-8")):
                self.assertTrue((md.parent / unquote(link)).resolve().is_file(), link)

    def test_backfilled_and_unknown_remain(self):
        path, r = self.complete(scenario="backfilled", as_of="2026-10-06")
        self.assertEqual(r["results"]["freshness"], "SATISFIED")
        self.assertEqual(r["results"]["source_time"]["verdict"], "PARTIAL_UNKNOWN")
        self.assertEqual(r["claims"]["backfilled"], ["TEST-RP2"])
        text = (entry.PROJECT / r["report"]["path"]).read_text(encoding="utf-8")
        self.assertIn("省略（无合格相邻对）", text)
        self.assertIn("BACKFILLED", path.read_text(encoding="utf-8"))

    def test_missing_period_freshness_and_unknown_separate(self):
        _, r = self.complete(as_of="2026-10-07", expected_end="2026-10-07")
        self.assertEqual(r["results"]["coverage"], "INCOMPLETE")
        self.assertEqual(r["results"]["freshness"], "SATISFIED")
        self.assertEqual(r["results"]["source_time"]["verdict"], "UNKNOWN")
        self.assertEqual(r["results"]["coverage_rows"][-1]["status"], "MISSING_FROM_REPORT")

    def test_independent_attempts_and_duplicate_preserve_bytes(self):
        p1, _ = self.complete()
        before = {p.relative_to(p1.parent).as_posix(): p.read_bytes() for p in p1.parent.rglob("*") if p.is_file()}
        p2, _ = self.complete()
        self.assertNotEqual(p1, p2)
        with self.assertRaises(fc.CheckError) as cm:
            entry.run(run_id=p1.parent.name)
        self.assertEqual(cm.exception.code, "run_id_exists")
        self.assertEqual(before, {p.relative_to(p1.parent).as_posix(): p.read_bytes() for p in p1.parent.rglob("*") if p.is_file()})

    def test_missing_report_and_receipt_fail(self):
        self.reject("read_failed", missing="report")
        self.reject("read_failed", missing="receipt")

    def test_content_tamper_even_if_hashes_recomputed(self):
        self.reject("current_content_mismatch", report_change=lambda b: b + b"\nchanged")

    def test_receipt_identity_and_test_rejected(self):
        self.reject("receipt_mismatch", receipt_change=lambda r: r.update(run_id="other"))
        self.reject("receipt_mismatch", receipt_change=lambda r: r.update(scenario="backfilled"))
        self.reject("fake_real", receipt_change=lambda r: r.update(mode="REAL"))
        self.reject("fake_real", input_change=lambda r: r.update(mode="REAL"))
        self.reject("current_identity", input_change=lambda r: r.update(derived_from="pretend"))

    def test_receipt_source_closure_and_source_identity(self):
        self.reject("receipt_mismatch", receipt_change=lambda r: r["reads"][0].update(path="E:/outside/index.json"))
        self.reject("receipt_mismatch", receipt_change=lambda r: r.update(source_index_sha256="0" * 64))
        self.reject("source_not_mapped", input_change=lambda r: r["sources"][0].update(sha256="0" * 64))

    def test_hash_mismatch_and_no_test_marker(self):
        self.reject("pin_mismatch", input_change=lambda r: r["report"].update(sha256="0" * 64))
        self.reject("current_content_mismatch", report_change=lambda b: b.replace("完全虚构 TEST".encode(), b"REAL"))

    def test_old_pin_and_other_run_cannot_be_current(self):
        self.reject("current_identity", input_change=lambda r: r["report"].update(path=fc.PINS["normal"]["report"]))
        self.reject("current_identity", input_change=lambda r: r["current_run"].update(run_id="other"))
        with self.assertRaises(fc.CheckError):
            fc._classify_report_source("w4_report_entry_test/TEST/output/abc/report.md", "0" * 64)
        with self.assertRaises(fc.CheckError) as cm:
            fc._classify_report_source(fc.PINS["normal"]["report"], "0" * 64)
        self.assertEqual(cm.exception.code, "pin_mismatch")

    def test_paths_rejected_before_read(self):
        for value in ("../secret", "E:/secret", "w4_report_entry_test/TEST/output/../secret",
                      "docs/secret", "w4_report_entry_test/TEST/output_similar/x"):
            with self.assertRaises(fc.CheckError):
                fc.current_path(value)
        for name in ("..", "CON", "a/b", "a.b"):
            with self.assertRaises(fc.CheckError):
                entry.run(run_id=name)

    def test_in_root_symlink_rejected_without_removing_link(self):
        directory = HOME / "TEST/output" / self.name()
        directory.mkdir()
        target = directory / "target"
        target.mkdir()
        alias = directory / "alias"
        try:
            alias.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink privilege unavailable: {exc}")
        with self.assertRaises(fc.CheckError) as cm:
            fc.current_path(alias.relative_to(entry.PROJECT).as_posix() + "/file")
        self.assertEqual(cm.exception.code, "path_link")

    def test_generated_then_check_failure_keeps_report_and_fails_cli(self):
        run_id = self.name()
        # Invalid check precision/date is detected after actual successful generation.
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = entry.main(["--run-id", run_id, "--as-of", "invalid"])
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        base = HOME / "TEST/output" / run_id
        r = json.loads((base / "entry_receipt.json").read_bytes())
        self.assertEqual(r["overall"], "FAILED")
        self.assertIsNone(r["check"])
        self.assertTrue((entry.PROJECT / r["report"]["path"]).is_file())
        self.assertEqual(json.loads((base / "check/receipt.json").read_bytes())["status"], "failed")

    @unittest.skipUnless(os.name == "nt", "NTFS junction check")
    def test_native_junction_reparse_rejected(self):
        directory = HOME / "TEST/output" / self.name()
        directory.mkdir()
        target, alias = directory / "target", directory / "alias"
        target.mkdir()
        command = ["cmd.exe", "/c", "mklink", "/J", str(alias), str(target)]
        process = subprocess.run(command, capture_output=True)
        entry.write_json(directory / "junction_command.json", {"command": command, "cwd": str(Path.cwd()),
                         "exit_code": process.returncode, "stdout_hex": process.stdout.hex(), "stderr_hex": process.stderr.hex()})
        self.assertEqual(process.returncode, 0, process.stderr)
        with self.assertRaises(fc.CheckError) as cm:
            fc.current_path(alias.relative_to(entry.PROJECT).as_posix() + "/file")
        self.assertEqual(cm.exception.code, "path_link")

    def test_generation_missing_source_failure_has_no_fallback(self):
        run_id = self.name()
        generator = fc.load_report_generator()
        with patch.object(generator, "load_collection", side_effect=FileNotFoundError("TEST intentionally absent source")):
            with patch.object(fc, "load_report_generator", return_value=generator):
                with self.assertRaises(fc.CheckError):
                    entry.run(run_id=run_id)
        base = HOME / "TEST/output" / run_id
        r = json.loads((base / "entry_receipt.json").read_bytes())
        self.assertEqual(r["status"], "failed")
        self.assertIsNone(r["report"])
        self.assertIsNone(r["check"])
        self.assertTrue((base / f"generation/TEST/output/{run_id}/receipt.json").is_file())


if __name__ == "__main__":
    unittest.main()
