"""One-click local pre-push quality gate with automatic Store B ops-health logging.

Runs all local guardrails BEFORE ``git push`` so CI failures are caught locally:
1. Zero anthropomorphic forbidden-word scan across mainline (and optional UI repo)
2. ``ruff check src tests migrations scripts``
3. ``ruff format --check src tests migrations scripts``
4. ``mypy`` (strict typing)
5. AST architecture audit: Gen2 mainline 0-cycle lock + UI ``server/`` 0-cycle &
   0 reverse ``import bridge`` lock + Top-5 largest file line-count telemetry
6. Unit ``pytest`` regression (``-m "not integration"``, or targeted paths)
7. Append-only write into Store B (``engineering_ops_health/quality_gates.jsonl``)

Exit code 0 means every enabled gate passed; exit code 1 means push MUST block.
"""

from __future__ import annotations

import argparse
import ast
import collections
import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")

# Encoded via unicode escapes so this script itself never triggers a false hit.
FORBIDDEN_ANTHROPOMORPHIC_WORDS: Final[tuple[str, ...]] = (
    "\u4e3b\u529b",
    "\u5e84\u5bb6",
    "\u673a\u6784\u5efa\u4ed3",
    "\u673a\u6784\u5438\u7b79",
    "\u6563\u6237\u6050\u614c",
    "\u4e3b\u529b\u75d5\u8ff9",
    "\u4e3b\u529b\u51fa\u8d27",
    "\u5e84\u5bb6\u51fa\u8d27",
)

GEN2_PACKAGES: Final[frozenset[str]] = frozenset(
    {
        "signal_contracts",
        "dual_logs",
        "event_price_loop",
        "research_audit",
        "market_radar",
        "stock_diagnosis",
        "supply_demand",
        "screening",
        "t19_shadow",
        "mainline_radar",
        "shadow_lab",
        "short_term",
        "t23_shadow_scheduler",
        "thematic_research",
        "t24_acceptance",
    }
)

_TEXT_SUFFIXES: Final[frozenset[str]] = frozenset(
    {".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".md", ".yml", ".yaml", ".toml"}
)

_SKIP_DIR_NAMES: Final[frozenset[str]] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "dist",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "runtime_data",
    }
)

# Files whose sole purpose is defining or unit-testing the forbidden-word filter
# itself (e.g. catalyst noise blocklists / anti-anthropomorphic guard tests).
_FORBIDDEN_WORD_RULE_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        "src/trading_system/mainline_radar/configs/v1_catalyst_rules.json",
        "src/trading_system/research_audit/configs/v2_expectation_workbench.json",
        "tests/test_discipline_wyckoff_integration.py",
        "tests/test_mainline_radar_catalyst.py",
        "tests/thematic_research/test_all_theme_rubrics.py",
    }
)

DEFAULT_UI_REPO: Final[Path] = Path(r"E:\ChatGPT_Projects\TradingSystem_UI_Gemini")


@dataclass(frozen=True)
class GateCheckResult:
    name: str
    category: str
    ok: bool
    elapsed_seconds: float
    summary: str
    details: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "category": self.category,
            "ok": self.ok,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "summary": self.summary,
            "details": dict(self.details),
        }


def _now_iso() -> str:
    return datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")


def _tarjan_cycles(graph: dict[str, set[str]], nodes: list[str]) -> list[list[str]]:
    index_counter = [0]
    stack: list[str] = []
    lowlink: dict[str, int] = {}
    index: dict[str, int] = {}
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        index[v] = lowlink[v] = index_counter[0]
        index_counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, set())):
            if w not in index:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], index[w])
        if lowlink[v] == index[v]:
            scc: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.append(w)
                if w == v:
                    break
            if len(scc) > 1:
                sccs.append(sorted(scc))

    for node in sorted(nodes):
        if node not in index:
            strongconnect(node)
    return sccs


def scan_forbidden_words(roots: list[Path]) -> GateCheckResult:
    """Scan text source/doc files under ``roots`` for prohibited anthropomorphic terms."""

    t0 = time.perf_counter()
    hits: list[dict[str, Any]] = []
    scanned_files = 0
    for root in roots:
        if not root.exists():
            continue
        for current, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIR_NAMES]
            for filename in files:
                path = Path(current) / filename
                if path.suffix.lower() not in _TEXT_SUFFIXES:
                    continue
                normalized_path = str(path).replace("\\", "/")
                if any(normalized_path.endswith(rel) for rel in _FORBIDDEN_WORD_RULE_ALLOWLIST):
                    continue
                scanned_files += 1
                try:
                    text = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                found = [w for w in FORBIDDEN_ANTHROPOMORPHIC_WORDS if w in text]
                if found:
                    hits.append({"file": str(path), "words": found})

    elapsed = time.perf_counter() - t0
    ok = len(hits) == 0
    summary = (
        f"扫描 {scanned_files} 个文件，0 处拟人化禁词"
        if ok
        else f"命中 {len(hits)} 个文件含拟人化禁词（严禁推送）"
    )
    return GateCheckResult(
        name="forbidden_words",
        category="GOVERNANCE",
        ok=ok,
        elapsed_seconds=elapsed,
        summary=summary,
        details={"scanned_files": scanned_files, "hits": hits[:20]},
    )


def audit_mainline_gen2_cycles(repo_root: Path) -> tuple[list[list[str]], list[dict[str, Any]]]:
    """Return Gen2 package cycles and Top-5 largest Python files under ``src/trading_system``."""

    src_root = repo_root / "src" / "trading_system"
    graph: dict[str, set[str]] = collections.defaultdict(set)
    file_sizes: list[tuple[int, str]] = []

    if not src_root.is_dir():
        return [], []

    for pkg in sorted(GEN2_PACKAGES):
        pkg_dir = src_root / pkg
        if not pkg_dir.is_dir():
            continue
        for py_file in sorted(pkg_dir.rglob("*.py")):
            try:
                content = py_file.read_text(encoding="utf-8-sig")
                tree = ast.parse(content)
            except OSError, SyntaxError:
                continue
            file_sizes.append((len(content.splitlines()), str(py_file.relative_to(repo_root))))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = alias.name.split(".")
                        if len(parts) >= 2 and parts[0] == "trading_system":
                            target = parts[1]
                            if target in GEN2_PACKAGES and target != pkg:
                                graph[pkg].add(target)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    parts = node.module.split(".")
                    if len(parts) >= 2 and parts[0] == "trading_system":
                        target = parts[1]
                        if target in GEN2_PACKAGES and target != pkg:
                            graph[pkg].add(target)

    cycles = _tarjan_cycles(graph, sorted(GEN2_PACKAGES))
    file_sizes.sort(key=lambda item: (-item[0], item[1]))
    top_files = [{"file": rel, "lines": cnt} for cnt, rel in file_sizes[:5]]
    return cycles, top_files


def audit_ui_server_architecture(
    ui_repo: Path,
) -> tuple[list[list[str]], list[str], list[dict[str, Any]]]:
    """Return ``server/`` cycles, reverse ``import bridge`` offenders, and Top-5 fat files."""

    server_dir = ui_repo / "server"
    if not server_dir.is_dir():
        return [], [], []

    py_files: dict[str, Path] = {}
    for p in sorted(server_dir.glob("*.py")):
        if not p.name.startswith("test_"):
            py_files[p.stem] = p
    core_dir = server_dir / "_core"
    if core_dir.is_dir():
        for p in sorted(core_dir.glob("*.py")):
            mod_name = "_core" if p.stem == "__init__" else f"_core.{p.stem}"
            py_files[mod_name] = p

    graph: dict[str, set[str]] = collections.defaultdict(set)
    file_sizes: list[tuple[int, str]] = []

    for mod_name, path in py_files.items():
        try:
            content = path.read_text(encoding="utf-8-sig")
            tree = ast.parse(content)
        except OSError, SyntaxError:
            continue
        file_sizes.append((len(content.splitlines()), path.name))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    target = alias.name
                    base = target.split(".")[0]
                    if target in py_files and target != mod_name:
                        graph[mod_name].add(target)
                    elif base in py_files and base != mod_name:
                        graph[mod_name].add(base)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    if mod_name.startswith("_core.") and node.module:
                        cand = f"_core.{node.module}"
                        if cand in py_files and cand != mod_name:
                            graph[mod_name].add(cand)
                    else:
                        for alias in node.names:
                            if alias.name in py_files and alias.name != mod_name:
                                graph[mod_name].add(alias.name)
                        if node.module and node.module in py_files and node.module != mod_name:
                            graph[mod_name].add(node.module)
                elif node.module:
                    base = node.module.split(".")[0]
                    if node.module in py_files and node.module != mod_name:
                        graph[mod_name].add(node.module)
                    elif base in py_files and base != mod_name:
                        graph[mod_name].add(base)

    cycles = _tarjan_cycles(graph, sorted(py_files))
    reverse_bridge = sorted(mod for mod, deps in graph.items() if "bridge" in deps)
    file_sizes.sort(key=lambda item: (-item[0], item[1]))
    top_files = [{"file": name, "lines": cnt} for cnt, name in file_sizes[:5]]
    return cycles, reverse_bridge, top_files


def _run_subprocess_gate(
    name: str,
    category: str,
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> GateCheckResult:
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    elapsed = time.perf_counter() - t0
    ok = proc.returncode == 0
    tail_out = (proc.stdout or "").strip().splitlines()[-12:]
    tail_err = (proc.stderr or "").strip().splitlines()[-12:]
    summary = (
        f"{name} 通过（{elapsed:.1f}s）"
        if ok
        else f"{name} 失败（exit={proc.returncode}，{elapsed:.1f}s）"
    )
    return GateCheckResult(
        name=name,
        category=category,
        ok=ok,
        elapsed_seconds=elapsed,
        summary=summary,
        details={
            "returncode": proc.returncode,
            "stdout_tail": tail_out,
            "stderr_tail": tail_err,
        },
    )


def _git_meta(repo_root: Path) -> tuple[str, str]:
    def _run(args: list[str]) -> str:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else "UNKNOWN"

    return _run(["rev-parse", "--abbrev-ref", "HEAD"]), _run(["rev-parse", "--short", "HEAD"])


def run_pre_push_gate(
    *,
    repo_root: Path,
    python_exe: Path,
    ui_repo: Path | None = None,
    runtime_dir: Path | None = None,
    skip_pytest: bool = False,
    pytest_targets: list[str] | None = None,
    write_ops_log: bool = True,
) -> dict[str, Any]:
    """Execute all pre-push quality checks and append telemetry into Store B."""

    t_all = time.perf_counter()
    repo_resolved = repo_root.expanduser().resolve()
    env = dict(os.environ)
    src_path = str(repo_resolved / "src")
    prev_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_path}{os.pathsep}{prev_py}" if prev_py else src_path

    checks: list[GateCheckResult] = []

    # 1. Forbidden words across mainline (+ optional UI repo)
    scan_roots = [
        repo_resolved / "src",
        repo_resolved / "tests",
        repo_resolved / "scripts",
    ]
    if ui_repo is not None and ui_repo.is_dir():
        scan_roots.extend([ui_repo / "server", ui_repo / "src"])
    checks.append(scan_forbidden_words(scan_roots))

    # 2. Ruff lint
    checks.append(
        _run_subprocess_gate(
            "ruff_check",
            "LINT",
            [str(python_exe), "-m", "ruff", "check", "src", "tests", "migrations", "scripts"],
            cwd=repo_resolved,
            env=env,
        )
    )

    # 3. Ruff format
    checks.append(
        _run_subprocess_gate(
            "ruff_format",
            "FORMAT",
            [
                str(python_exe),
                "-m",
                "ruff",
                "format",
                "--check",
                "src",
                "tests",
                "migrations",
                "scripts",
            ],
            cwd=repo_resolved,
            env=env,
        )
    )

    # 4. Mypy strict
    checks.append(
        _run_subprocess_gate(
            "mypy_strict",
            "TYPECHECK",
            [str(python_exe), "-m", "mypy"],
            cwd=repo_resolved,
            env=env,
        )
    )

    # 5. AST architecture cycles & bloat telemetry
    t_ast = time.perf_counter()
    main_cycles, main_top = audit_mainline_gen2_cycles(repo_resolved)
    ui_cycles: list[list[str]] = []
    ui_rev_bridge: list[str] = []
    ui_top: list[dict[str, Any]] = []
    if ui_repo is not None and ui_repo.is_dir():
        ui_cycles, ui_rev_bridge, ui_top = audit_ui_server_architecture(ui_repo)
    ast_ok = (len(main_cycles) == 0) and (len(ui_cycles) == 0) and (len(ui_rev_bridge) == 0)
    arch_metrics = {
        "mainline_gen2_cycle_count": len(main_cycles),
        "ui_server_cycle_count": len(ui_cycles),
        "ui_reverse_bridge_import_count": len(ui_rev_bridge),
        "mainline_top5_files": main_top,
        "ui_server_top5_files": ui_top,
    }
    checks.append(
        GateCheckResult(
            name="architecture_ast",
            category="ARCHITECTURE",
            ok=ast_ok,
            elapsed_seconds=time.perf_counter() - t_ast,
            summary=(
                "架构红线全绿（主线 Gen2 0 循环，桥接 0 循环 & 0 反向引 bridge）"
                if ast_ok
                else f"架构违例：主线循环={len(main_cycles)} 桥接循环={len(ui_cycles)} "
                f"反向引bridge={ui_rev_bridge}"
            ),
            details={
                "mainline_cycles": main_cycles,
                "ui_cycles": ui_cycles,
                "ui_reverse_bridge": ui_rev_bridge,
            },
        )
    )

    # 6. Unit pytest
    if not skip_pytest:
        cmd = [str(python_exe), "-m", "pytest", "-m", "not integration", "-q"]
        if pytest_targets:
            cmd.extend(pytest_targets)
        checks.append(
            _run_subprocess_gate(
                "pytest_unit",
                "TESTS",
                cmd,
                cwd=repo_resolved,
                env=env,
            )
        )

    total_elapsed = time.perf_counter() - t_all
    passed = all(c.ok for c in checks)
    failure_categories = tuple(sorted({c.category for c in checks if not c.ok}))
    branch, head = _git_meta(repo_resolved)

    ops_log_receipt: dict[str, Any] | None = None
    if write_ops_log and runtime_dir is not None:
        if src_path not in sys.path:
            sys.path.insert(0, src_path)
        try:
            from trading_system.dual_logs import DualLogStore, QualityGateHealthEntry

            store = DualLogStore(runtime_dir / "dual_logs")
            entry = QualityGateHealthEntry(
                gate_run_id=f"gate_{datetime.now(SHANGHAI_TZ).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}",
                recorded_at=_now_iso(),
                repo_root=str(repo_resolved),
                git_branch=branch,
                git_head=head,
                passed=passed,
                total_elapsed_seconds=total_elapsed,
                checks=[c.to_dict() for c in checks],
                failure_categories=failure_categories,
                architecture_metrics=arch_metrics,
            )
            ops_log_receipt = store.append_quality_gate(entry)
        except Exception as exc:  # noqa: BLE001
            ops_log_receipt = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    return {
        "ok": passed,
        "repo_root": str(repo_resolved),
        "git_branch": branch,
        "git_head": head,
        "total_elapsed_seconds": round(total_elapsed, 3),
        "failure_categories": list(failure_categories),
        "checks": [c.to_dict() for c in checks],
        "architecture_metrics": arch_metrics,
        "ops_log_receipt": ops_log_receipt,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="TradingSystem 推送前一键体检门禁脚本（自动拦错并记入工程健康日志）"
    )
    parser.add_argument(
        "--repo",
        default=str(Path(__file__).resolve().parents[1]),
        help="待体检的主线独立开发仓路径（默认脚本所在仓）。",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="执行 ruff/mypy/pytest 的 Python 解释器路径。",
    )
    parser.add_argument(
        "--ui-repo",
        default=str(DEFAULT_UI_REPO) if DEFAULT_UI_REPO.is_dir() else "",
        help="可选本地前台与桥接仓路径（用于联合检查禁词与 0 循环依赖）。",
    )
    parser.add_argument(
        "--runtime-dir",
        default="",
        help="工程日志写入的 runtime_data 目录（默认自动探测 UI 仓 runtime_data）。",
    )
    parser.add_argument(
        "--skip-pytest",
        action="store_true",
        default=False,
        help="仅跑静态门禁（禁词/ruff/mypy/AST），跳过 pytest。",
    )
    parser.add_argument(
        "--pytest-target",
        action="append",
        default=None,
        help="指定 pytest 目标文件或目录（可重复传入）。",
    )
    parser.add_argument(
        "--no-log",
        action="store_true",
        default=False,
        help="不写入 Store B 工程运维健康日志。",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="以 JSON 输出完整体检结果。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    repo_root = Path(args.repo)
    ui_repo = Path(args.ui_repo) if args.ui_repo.strip() else None
    rt_dir: Path | None = None
    if not args.no_log:
        if args.runtime_dir.strip():
            rt_dir = Path(args.runtime_dir)
        elif ui_repo is not None and (ui_repo / "server" / "runtime_data").is_dir():
            rt_dir = ui_repo / "server" / "runtime_data"

    report = run_pre_push_gate(
        repo_root=repo_root,
        python_exe=Path(args.python),
        ui_repo=ui_repo,
        runtime_dir=rt_dir,
        skip_pytest=bool(args.skip_pytest),
        pytest_targets=args.pytest_target,
        write_ops_log=not args.no_log,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status_cn = "全部通过，可以推送" if report["ok"] else "体检拦截，请修复后再推送"
        branch_head = f"{report['git_branch']}@{report['git_head']}"
        print(
            f"=== 推送前一键体检：{status_cn} "
            f"({branch_head}，总耗时 {report['total_elapsed_seconds']}s) ==="
        )
        for chk in report["checks"]:
            mark = "PASS" if chk["ok"] else "FAIL"
            print(f"  [{mark}] {chk['name']}: {chk['summary']}")
        if report.get("ops_log_receipt"):
            rec = report["ops_log_receipt"]
            if "stream_path" in rec:
                print(f"  [LOG] 已追加写入工程健康日志 #{rec.get('seq')} -> {rec['stream_path']}")
            else:
                print(f"  [LOG] 工程健康日志写入异常：{rec}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
