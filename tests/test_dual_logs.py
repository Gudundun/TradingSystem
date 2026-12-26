"""Tests for ADR-008 Dual-Log Foundation (Store A time capsule + Store B ops health)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.dual_logs import (
    DecisionActionEntry,
    DualLogStore,
    InvestmentTimeCapsuleRecord,
    PipelineRunHealthEntry,
    QualityGateHealthEntry,
    WatchNotBoughtEntry,
    determine_buffered_regime,
    run_outcome_backfill,
    verify_jsonl_chain,
)

FORBIDDEN_ANTHROPOMORPHIC_WORDS = (
    "\u4e3b\u529b",
    "\u5e84\u5bb6",
    "\u673a\u6784\u5efa\u4ed3",
    "\u673a\u6784\u5438\u7b79",
    "\u6563\u6237\u6050\u614c",
    "\u4e3b\u529b\u75d5\u8ff9",
    "\u4e3b\u529b\u51fa\u8d27",
    "\u5e84\u5bb6\u51fa\u8d27",
)


def test_buffered_regime_rejects_one_day_whipsaw() -> None:
    day1 = determine_buffered_regime({"tradability": "ACTIVE", "green_lights": 3, "red_lights": 0})
    assert day1.confirmed_regime == "OFFENSIVE"

    # 1-day defensive flicker does NOT immediately switch (fast_defensive_days=2)
    day2 = determine_buffered_regime(
        {"tradability": "DEFENSIVE", "red_lights": 2},
        previous_state=day1.to_dict(),
        confirm_days=3,
        fast_defensive_days=2,
    )
    assert day2.confirmed_regime == "OFFENSIVE"
    assert day2.pending_regime == "DEFENSIVE"
    assert day2.pending_streak == 1
    assert day2.switched_today is False

    # 2nd consecutive defensive day confirms the switch
    day3 = determine_buffered_regime(
        {"tradability": "DEFENSIVE", "red_lights": 3},
        previous_state=day2.to_dict(),
        confirm_days=3,
        fast_defensive_days=2,
    )
    assert day3.confirmed_regime == "DEFENSIVE"
    assert day3.switched_today is True

    # Switching back to OFFENSIVE needs 3 consecutive days (sluggish re-entry)
    r1 = determine_buffered_regime(
        {"tradability": "ACTIVE", "green_lights": 3, "red_lights": 0},
        previous_state=day3.to_dict(),
        confirm_days=3,
        fast_defensive_days=2,
    )
    r2 = determine_buffered_regime(
        {"tradability": "ACTIVE", "green_lights": 3, "red_lights": 0},
        previous_state=r1.to_dict(),
        confirm_days=3,
        fast_defensive_days=2,
    )
    r3 = determine_buffered_regime(
        {"tradability": "ACTIVE", "green_lights": 3, "red_lights": 0},
        previous_state=r2.to_dict(),
        confirm_days=3,
        fast_defensive_days=2,
    )
    assert r1.confirmed_regime == "DEFENSIVE"
    assert r2.confirmed_regime == "DEFENSIVE"
    assert r3.confirmed_regime == "OFFENSIVE"
    assert r3.switched_today is True


def test_dual_log_store_physical_separation_append_only_and_tamper_detection(
    tmp_path: Path,
) -> None:
    store = DualLogStore(tmp_path / "dual_logs")
    assert store.investment_dir != store.engineering_dir

    regime = determine_buffered_regime({"tradability": "NEUTRAL", "red_lights": 1})
    cap1 = InvestmentTimeCapsuleRecord(
        capsule_id="cap_2026-12-25_01",
        trade_date="2026-12-25",
        frozen_at="2026-12-25T18:36:00+08:00",
        regime_state=regime,
        market_context={"tradability": "NEUTRAL", "red_lights": 1},
        pit_facts={"hs300_close": 3902.84},
        judge_aggregations=[],
        decision_actions=[
            DecisionActionEntry(
                symbol="603659.SH",
                name="璞泰来",
                actor="HUMAN_MANUAL",
                action="WATCHED_NOT_BOUGHT",
                reason_cn="量价分歧等待右侧确认",
                price_at_decision=15.8,
            )
        ],
    )
    cap2 = InvestmentTimeCapsuleRecord(
        capsule_id="cap_2026-12-25_02",
        trade_date="2026-12-25",
        frozen_at="2026-12-25T19:00:00+08:00",
        regime_state=regime,
        market_context={"tradability": "NEUTRAL", "red_lights": 1},
        pit_facts={"hs300_close": 3902.84},
        judge_aggregations=[],
        decision_actions=[],
    )

    res1 = store.append_investment_capsule(cap1)
    res2 = store.append_investment_capsule(cap2)
    # Same-day re-run never overwrites earlier snapshot
    assert Path(res1["snapshot_path"]).name == "capsule_2026-12-25.json"
    assert Path(res2["snapshot_path"]).name == "capsule_2026-12-25__r02.json"
    assert Path(res1["snapshot_path"]).is_file()
    assert Path(res2["snapshot_path"]).is_file()
    assert len(store.read_capsules()) == 2

    # Store B writes stay strictly inside engineering_ops_health
    store.append_pipeline_health(
        PipelineRunHealthEntry(
            run_id="pipe_01",
            recorded_at="2026-12-25T18:37:00+08:00",
            trade_date="2026-12-25",
            trigger="1835_SCHEDULED",
            overall_ok=True,
            degraded=False,
            elapsed_seconds=95.2,
            step_statuses={"tdx_sync": {"ok": True}},
        )
    )
    store.append_quality_gate(
        QualityGateHealthEntry(
            gate_run_id="gate_01",
            recorded_at="2026-12-25T20:00:00+08:00",
            repo_root="repo",
            git_branch="feat/test",
            git_head="2294bcbe",
            passed=True,
            total_elapsed_seconds=12.4,
            checks=[{"name": "ruff", "ok": True}],
        )
    )

    verify = store.verify_all_chains()
    assert verify["all_ok"] is True
    assert verify["stores_physically_separated"] is True
    assert len(list(store.investment_dir.rglob("pipeline_runs.jsonl"))) == 0
    assert len(list(store.engineering_dir.rglob("capsules_stream.jsonl"))) == 0

    # Tampering with a line in JSONL must break chain verification
    lines = store.capsules_stream_path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["payload"]["notes_cn"] = "TAMPERED_HINDSIGHT"
    lines[0] = json.dumps(tampered, ensure_ascii=False)
    store.capsules_stream_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    broken = verify_jsonl_chain(store.capsules_stream_path)
    assert broken["ok"] is False
    assert broken["broken_at_seq"] == 1


def test_dual_log_store_blocks_protected_dirs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="protected directory"):
        DualLogStore(tmp_path / "new_tdx" / "dual_logs")
    with pytest.raises(ValueError, match="protected directory"):
        DualLogStore(tmp_path / "TradingSystem-main" / "dual_logs")


def test_outcome_backfill_20d_60d_and_conflict_adjudication(tmp_path: Path) -> None:
    store = DualLogStore(tmp_path / "dual_logs")
    regime = determine_buffered_regime({"tradability": "NEUTRAL", "red_lights": 1})

    # Build 70 synthetic trading days starting 2026-01-02
    start = date(2026, 1, 2)
    trading_days: list[str] = []
    cur = start
    while len(trading_days) < 70:
        if cur.weekday() < 5:
            trading_days.append(cur.isoformat())
        cur += timedelta(days=1)

    decision_day = trading_days[5]
    # Stock drops 15% over 20d and 25% over 60d while HS300 stays flat -> bearish judge wins
    stock_bars: list[dict[str, Any]] = []
    bench_bars: list[dict[str, Any]] = []
    for i, d_str in enumerate(trading_days):
        if i <= 5:
            px = 100.0
        elif i <= 25:
            px = 100.0 - (i - 5) * 0.75  # 85.0 at +20d
        else:
            px = 85.0 - (i - 25) * 0.25  # 75.0 at +60d
        stock_bars.append({"date": d_str, "close": px})
        bench_bars.append({"date": d_str, "close": 4000.0})

    capsule = InvestmentTimeCapsuleRecord(
        capsule_id="cap_conflict_01",
        trade_date=decision_day,
        frozen_at=f"{decision_day}T18:36:00+08:00",
        regime_state=regime,
        market_context={"tradability": "NEUTRAL", "red_lights": 1},
        pit_facts={},
        judge_aggregations=[
            {
                "symbol": "600519.SH",
                "conflict_status": "CONFLICT_WAIT",
                "module_vectors": [
                    {"module_id": "expectation_v2", "gate": 1, "score": 0.8, "coverage": 1.0},
                    {"module_id": "wyckoff_m25", "gate": 1, "score": -0.75, "coverage": 1.0},
                    {"module_id": "discipline_gate", "gate": 0, "score": -0.9, "coverage": 1.0},
                    {"module_id": "industry_supply_v2", "gate": 1, "score": 0.0, "coverage": 0.0},
                ],
            }
        ],
        decision_actions=[
            DecisionActionEntry(
                symbol="600519.SH",
                name="测试标的",
                actor="SHADOW_ENGINE",
                action="VETOED_BLOCKED",
                reason_cn="分歧与风控拦下",
                price_at_decision=100.0,
                conflict_status="CONFLICT_WAIT",
            )
        ],
    )
    store.append_investment_capsule(capsule)
    store.append_watch_not_bought(
        WatchNotBoughtEntry(
            record_id="watch_01",
            trade_date=decision_day,
            recorded_at=f"{decision_day}T19:00:00+08:00",
            symbol="600519.SH",
            name="测试标的",
            actor="HUMAN_MANUAL",
            action="WATCHED_NOT_BOUGHT",
            reason_cn="觉得太贵先不买",
            price_at_decision=100.0,
        )
    )

    def _loader(sym: str) -> list[dict[str, Any]]:
        if sym == "000300.SH":
            return bench_bars
        if sym == "600519.SH":
            return stock_bars
        return []

    first_run = run_outcome_backfill(store, _loader, horizons=(20, 60))
    assert first_run["ok"] is True
    assert first_run["appended_count"] == 4  # 2 targets x 2 horizons

    # Idempotent re-run appends 0 duplicates
    second_run = run_outcome_backfill(store, _loader, horizons=(20, 60))
    assert second_run["appended_count"] == 0
    assert second_run["skipped_already_done"] == 4

    outcomes = store.read_outcomes()
    cap_20d = next(
        row
        for row in outcomes
        if row["capsule_id"] == "cap_conflict_01" and row["horizon_days"] == 20
    )
    assert cap_20d["forward_return_pct"] == pytest.approx(-15.0, abs=0.05)
    assert cap_20d["excess_return_pct"] == pytest.approx(-15.0, abs=0.05)
    adj = cap_20d["judge_adjudication"]
    assert adj["conflict_case"] is True
    assert "wyckoff_m25" in adj["correct_judges"]
    assert "discipline_gate" in adj["correct_judges"]
    assert "expectation_v2" in adj["wrong_judges"]
    assert "industry_supply_v2" in adj["abstained_judges"]
    assert store.verify_all_chains()["all_ok"] is True


def test_dual_logs_package_zero_forbidden_words() -> None:
    pkg_dir = Path(__file__).resolve().parents[1] / "src" / "trading_system" / "dual_logs"
    for py_file in sorted(pkg_dir.glob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        hits = [word for word in FORBIDDEN_ANTHROPOMORPHIC_WORDS if word in text]
        assert not hits, f"Forbidden words in {py_file.name}: {hits}"
