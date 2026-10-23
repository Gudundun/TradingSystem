"""One manual TEST report -> current-report check -> Markdown entry. Stdlib only."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import uuid

HOME = Path(__file__).resolve().parents[1]
PROJECT = HOME.parent
spec = importlib.util.spec_from_file_location("entry_freshness", PROJECT / "w4_freshness_test/src/freshness_check.py")
fc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fc)


def now():
    return datetime.now().astimezone().isoformat()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(obj, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


def demo_periods(end):
    end_date = fc.parse_date(end, "expected_end")
    start = date(2026, 10, 1)
    if not start <= end_date <= date(2026, 10, 31):
        raise fc.CheckError("input_invalid", "TEST expected-end must be 2026-10-01..2026-10-31")
    return [{"period_id": f"P{n + 1}", "end": {"precision": "date", "value": (start + timedelta(days=n)).isoformat()}}
            for n in range((end_date - start).days + 1)]


def render_entry(receipt):
    lines = ["# W4｜本次 TEST 周报总入口", "",
             "**完全虚构 TEST；六个虚构日槽（2026-10-01 至 10-06），非完整交易周。**", "",
             f"- 本次运行：`{receipt['run_id']}`；场景：`{receipt['scenario']}`",
             f"- 整体状态：**{receipt['overall']}**；执行状态：`{receipt['status']}`",
             f"- 实际起止：{receipt['started_at']} → {receipt['ended_at']}",
             f"- TEST as_of：`{receipt['as_of']}`（日精度）；TEST 规则：`{receipt['rule']}`",
             "- 生成时间只展示，不作为期间新鲜度或来源可得性的依据。", ""]
    if receipt.get("report"):
        lines += [f"- [本次生成的周报](generation/TEST/output/{receipt['run_id']}/report.md)",
                  f"- [本次生成回执](generation/TEST/output/{receipt['run_id']}/receipt.json)"]
    if receipt.get("check"):
        a = receipt["results"]
        lines += ["- [本次新鲜度与缺期检查](check/freshness.md)", "- [本次检查回执](check/receipt.json)", "",
                  f"- 实际覆盖期间：{', '.join(receipt['actual_periods'])}",
                  f"- 覆盖：**{a['coverage']}**；缺期／无材料：" +
                  ("、".join(f"{r['period_id']}({r['end']}):{r['status']}" for r in a["coverage_rows"] if r["status"] != "PRESENT") or "无"),
                  f"- 期间新鲜度：**{a['freshness']}**；latest={a['latest_period']}；lag={a['lag_days']} 天",
                  f"- 来源时间：**{a['source_time']['verdict']}**；{a['source_time']['reason']}",
                  f"- BACKFILLED 行：{', '.join(receipt['claims']['backfilled']) or '无已知行'}",
                  f"- 历史可得性 UNKNOWN 行：{', '.join(receipt['claims']['unknown_availability']) or '无'}",
                  "- 逐行三字段时间、未来期间、原报告整理／回放时间和省略原因见本次检查。"]
    else:
        lines += ["- 检查结果：**UNKNOWN（本次未完成）**。已生成部分仅供排错，不是成功结果。"]
    if receipt.get("error"):
        lines += ["", f"本次失败：`{receipt['error']}`。无旧成功回退。"]
    links = "[本次总回执](entry_receipt.json)"
    if receipt.get("check_input"):
        links += " · [本次检查输入](check_input.json)"
    if receipt.get("generation_receipt") and not receipt.get("report"):
        links += f" · [本次生成失败回执](generation/TEST/output/{receipt['run_id']}/receipt.json)"
    lines += ["", links, "",
              "完成命令不等于数据新鲜、来源已知或人工认可。COMPLETED_WITH_LIMITATIONS 表示链路完成且存在 TEST 数据限制。",
              "缺预期数据期间不等于程序漏跑；不代表真实周报、Strict PIT、定时服务、W4 整体或投资价值通过。", ""]
    return "\n".join(lines)


def run(scenario="normal", run_id=None, as_of="2026-10-19", expected_end="2026-10-06",
        max_lag_days=1, coverage_min_selected=1, argv=None):
    run_id = fc.validate_run_id(run_id or "entry_" + uuid.uuid4().hex)
    base_rel = f"{fc.ENTRY_ROOT}/{run_id}"
    directory = fc.current_path(base_rel)
    # Exclusive reservation before any generation. Never change an existing attempt.
    parent = fc.current_path(fc.ENTRY_ROOT + "/placeholder").parent
    parent.mkdir(parents=True, exist_ok=True)
    try:
        directory.mkdir(exist_ok=False)
    except FileExistsError as exc:
        raise fc.CheckError("run_id_exists", str(directory)) from exc
    started = now()
    receipt = {"schema": "w4-report-entry-v1", "mode": "TEST", "run_id": run_id,
               "scenario": scenario, "status": "failed", "overall": "FAILED", "started_at": started,
               "as_of": as_of, "rule": {"rule_id": "entry-demo-rule-v1", "max_lag_days": max_lag_days,
                                        "coverage_min_selected": coverage_min_selected},
               "argv": list(argv or sys.argv), "cwd": str(Path.cwd()), "python": sys.version,
               "executable": sys.executable, "environment": {"PYTHONDONTWRITEBYTECODE": os.environ.get("PYTHONDONTWRITEBYTECODE"),
                                                           "dont_write_bytecode": sys.dont_write_bytecode},
               "code": {"entry": sha(Path(__file__)), "freshness": sha(PROJECT / "w4_freshness_test/src/freshness_check.py"),
                        "generator": fc.GENERATOR_SHA256},
               "report": None, "check": None, "error": None}
    try:
        if not sys.dont_write_bytecode or os.environ.get("PYTHONDONTWRITEBYTECODE") != "1":
            raise fc.CheckError("python_environment", "use PYTHONDONTWRITEBYTECODE=1 and Python -B")
        periods = demo_periods(expected_end)
        generator = fc.load_report_generator()
        fc.check_current_source_paths(generator, scenario)
        path = generator.run(PROJECT / "w3_theme_replay_test", directory / "generation", scenario, run_id)
        receipt_path = path.with_name("receipt.json")
        receipt["report"] = {"path": path.relative_to(PROJECT).as_posix(), "sha256": sha(path),
                             "receipt_path": receipt_path.relative_to(PROJECT).as_posix(), "receipt_sha256": sha(receipt_path)}
        generated = json.loads(receipt_path.read_bytes())
        sources = [{"source_id": f"frozen_{i}", "path": Path(item["path"]).relative_to(PROJECT).as_posix(),
                    "sha256": item["sha256"]} for i, item in enumerate(generated["reads"])]
        obj = {"schema": fc.SCHEMA_INPUT, "mode": "TEST", "check_id": run_id,
               "current_run": {"run_id": run_id, "scenario": scenario}, "scenario": scenario,
               "as_of": {"precision": "date", "value": as_of}, "expected_periods": periods,
               "rule": receipt["rule"], "report": dict(receipt["report"]), "sources": sources, "derived_from": None}
        write_json(directory / "check_input.json", obj)
        receipt["check_input"] = {"path": base_rel + "/check_input.json", "sha256": sha(directory / "check_input.json")}
        checked = fc.run_current_check(base_rel + "/check_input.json", run_id, argv=argv)
        check_path = checked["out_dir"] / "freshness.md"
        if checked["receipt"]["status"] != "completed" or sha(check_path) != checked["receipt"]["result_sha256"]:
            raise fc.CheckError("check_incomplete", "check result/receipt mismatch")
        receipt["check"] = {"path": check_path.relative_to(PROJECT).as_posix(), "sha256": sha(check_path),
                            "receipt_sha256": sha(check_path.with_name("receipt.json"))}
        receipt["results"] = checked["receipt"]["results"]
        parsed = fc.parse_report(path.read_text(encoding="utf-8"))
        receipt["actual_periods"] = [r["day"] for r in parsed["rows"]]
        receipt["claims"] = parsed["claims"]
        a = receipt["results"]
        limited = (a["coverage"] != "COMPLETE" or a["freshness"] != "SATISFIED" or
                   a["source_time"]["verdict"] != "SATISFIED" or bool(a["freshness_flags"]) or bool(parsed["claims"]["backfilled"]))
        receipt.update(status="completed", overall="COMPLETED_WITH_LIMITATIONS" if limited else "COMPLETED")
    except Exception as exc:
        receipt["error"] = {"code": getattr(exc, "code", type(exc).__name__), "detail": str(exc)}
    receipt["generation_receipt"] = (directory / f"generation/TEST/output/{run_id}/receipt.json").is_file()
    receipt["ended_at"] = now()
    markdown = render_entry(receipt)
    with (directory / "index.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(markdown)
    receipt["index_sha256"] = sha(directory / "index.md")
    write_json(directory / "entry_receipt.json", receipt)
    if receipt["status"] != "completed":
        raise fc.CheckError("entry_failed", f"{receipt['error']}; evidence: {directory}")
    return directory / "index.md"


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("normal", "backfilled"), default="normal")
    parser.add_argument("--run-id")
    parser.add_argument("--as-of", default="2026-10-19", help="explicit TEST date; default demo 2026-10-19")
    parser.add_argument("--expected-end", default="2026-10-06", help="daily TEST slots from 2026-10-01 through this date")
    parser.add_argument("--max-lag-days", type=int, default=1)
    parser.add_argument("--coverage-min-selected", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        result = run(**vars(args), argv=[sys.executable, "-B", str(Path(__file__)), *(argv or sys.argv[1:])])
    except Exception as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
