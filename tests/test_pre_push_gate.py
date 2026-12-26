"""Unit tests for ``scripts/pre_push_gate.py`` (Option 2 pre-push gate + Store B logging)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from trading_system.dual_logs import DualLogStore

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "pre_push_gate.py"


def _load_gate_module() -> Any:
    spec = importlib.util.spec_from_file_location("pre_push_gate_mod", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_forbidden_word_scanner_blocks_violations(tmp_path: Path) -> None:
    gate = _load_gate_module()
    clean_file = tmp_path / "clean.py"
    clean_file.write_text('MSG = "观察量价结构变化"\n', encoding="utf-8")
    res_clean = gate.scan_forbidden_words([tmp_path])
    assert res_clean.ok is True

    bad_word = "\u4e3b\u529b"
    bad_file = tmp_path / "bad.py"
    bad_file.write_text(f'MSG = "{bad_word}洗盘"\n', encoding="utf-8")
    res_bad = gate.scan_forbidden_words([tmp_path])
    assert res_bad.ok is False
    assert len(res_bad.details["hits"]) == 1


def test_ui_server_ast_detects_cycle_and_reverse_bridge_import(tmp_path: Path) -> None:
    gate = _load_gate_module()
    srv = tmp_path / "server"
    srv.mkdir()
    (srv / "bridge.py").write_text("import sub_a\n", encoding="utf-8")
    (srv / "sub_a.py").write_text("import sub_b\nimport bridge\n", encoding="utf-8")
    (srv / "sub_b.py").write_text("import sub_a\n", encoding="utf-8")

    cycles, rev_bridge, top5 = gate.audit_ui_server_architecture(tmp_path)
    assert cycles, "Expected circular dependency detection"
    assert "sub_a" in rev_bridge
    assert len(top5) == 3


def test_mainline_gen2_audit_is_zero_cycle_and_logs_to_store_b(tmp_path: Path) -> None:
    gate = _load_gate_module()
    repo_root = Path(__file__).resolve().parents[1]
    cycles, top5 = gate.audit_mainline_gen2_cycles(repo_root)
    assert cycles == []
    assert len(top5) > 0

    # Simulate Store B logging directly through DualLogStore integration
    store = DualLogStore(tmp_path / "dual_logs")
    from trading_system.dual_logs import QualityGateHealthEntry

    receipt = store.append_quality_gate(
        QualityGateHealthEntry(
            gate_run_id="gate_unit_01",
            recorded_at="2026-12-26T18:00:00+08:00",
            repo_root=str(repo_root),
            git_branch="feat/test",
            git_head="2294bcbe",
            passed=True,
            total_elapsed_seconds=3.2,
            checks=[{"name": "architecture_ast", "ok": True}],
            architecture_metrics={"mainline_gen2_cycle_count": 0},
        )
    )
    assert receipt["seq"] == 1
    assert store.verify_all_chains()["all_ok"] is True
    assert len(store.read_quality_gates()) == 1
