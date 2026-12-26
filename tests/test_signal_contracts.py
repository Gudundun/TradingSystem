"""Tests for ADR-008 Stage 2 ``trading_system.signal_contracts`` and 3 engine hooks."""

from __future__ import annotations

import ast
import collections
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.research_audit import multi_timeframe as mtf
from trading_system.signal_contracts import (
    CORE_PARAMETER_SPECS,
    ConflictStatus,
    ConstitutionalParameterError,
    MarketRegime,
    ModuleSignalVector,
    ParameterSpec,
    adapt_multi_timeframe,
    adapt_relative_strength,
    adapt_wyckoff_m25,
    aggregate_signal_vectors,
    piecewise_linear_ramp,
)
from trading_system.supply_demand import relative_strength as rs
from trading_system.supply_demand import wyckoff_m25 as wm25
from trading_system.supply_demand.wyckoff_base import WyckoffBar

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "trading_system"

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

GEN2_PACKAGES = {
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


# ---------------------------------------------------------------------------
# 1. L1 Parameter Bounds & Piecewise Linear Ramp
# ---------------------------------------------------------------------------


def test_constitutional_parameter_cannot_be_mutated() -> None:
    hard_stop = ParameterSpec(
        name="discipline.new_position_hard_stop_pct",
        prior_value=-0.10,
        mutable=False,
    )
    assert hard_stop.validate_candidate(-0.10) == pytest.approx(-0.10)
    with pytest.raises(ConstitutionalParameterError):
        hard_stop.validate_candidate(-0.15)


def test_tunable_parameter_enforces_physical_box() -> None:
    bias_warn = ParameterSpec(
        name="diagnosis.chase_bias_warn_threshold",
        prior_value=0.15,
        mutable=True,
        min_bound=0.10,
        max_bound=0.22,
    )
    assert bias_warn.validate_candidate(0.18) == pytest.approx(0.18)
    with pytest.raises(ValueError, match="outside physical bounds"):
        bias_warn.validate_candidate(0.40)
    with pytest.raises(ValueError, match="outside physical bounds"):
        bias_warn.validate_candidate(0.02)

    assert len(CORE_PARAMETER_SPECS) >= 5
    frozen_names = {p.name for p in CORE_PARAMETER_SPECS if not p.mutable}
    assert "discipline.max_single_position_weight" in frozen_names
    assert "discipline.new_position_hard_stop_pct" in frozen_names


def test_piecewise_linear_ramp_respects_unknown_and_monotonicity() -> None:
    assert piecewise_linear_ramp(None, center=50.0, saturation=85.0) is None
    assert piecewise_linear_ramp(float("nan"), center=50.0, saturation=85.0) is None
    assert piecewise_linear_ramp(50.0, center=50.0, saturation=85.0) == pytest.approx(0.0)
    assert piecewise_linear_ramp(85.0, center=50.0, saturation=85.0) == pytest.approx(1.0)
    assert piecewise_linear_ramp(100.0, center=50.0, saturation=85.0) == pytest.approx(1.0)
    assert piecewise_linear_ramp(15.0, center=50.0, saturation=85.0) == pytest.approx(-1.0)
    # Descending ramp: higher bias = more negative score
    assert piecewise_linear_ramp(0.25, center=0.15, saturation=0.05) == pytest.approx(-1.0)
    assert piecewise_linear_ramp(0.05, center=0.15, saturation=0.05) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# 2. L2 ModuleSignalVector Validation & Serialization
# ---------------------------------------------------------------------------


def test_signal_vector_validation_and_roundtrip() -> None:
    vec = ModuleSignalVector(
        module_id="relative_strength",
        symbol="603659.SH",
        as_of="2026-12-25",
        gate=1,
        score=0.65,
        confidence=0.82,
        coverage=1.0,
        regime=MarketRegime.OFFENSIVE,
        evidence_note_cn="示例相对强弱信号",
    )
    payload = vec.to_dict()
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["live_execution_blocked"] is True
    assert payload["broker_connected"] is False

    restored = ModuleSignalVector.from_dict(payload)
    assert restored == vec

    with pytest.raises(ValueError, match="gate"):
        ModuleSignalVector("m", "600519.SH", "2026-12-25", True, 0.0, 0.5, 1.0)
    with pytest.raises(ValueError, match="score"):
        ModuleSignalVector("m", "600519.SH", "2026-12-25", 1, 1.5, 0.5, 1.0)
    with pytest.raises(ValueError, match="coverage"):
        ModuleSignalVector("m", "600519.SH", "2026-12-25", 1, 0.2, 0.5, -0.1)


# ---------------------------------------------------------------------------
# 3. L3 Gated Aggregation, UNKNOWN != 0 Abstention, and Conflict Radar
# ---------------------------------------------------------------------------


def test_aggregation_hard_veto_cannot_be_averaged_away() -> None:
    v_bull_1 = ModuleSignalVector("rs", "603659.SH", "2026-12-25", 1, 0.95, 0.95, 1.0)
    v_bull_2 = ModuleSignalVector("wyckoff", "603659.SH", "2026-12-25", 1, 0.90, 0.90, 1.0)
    v_veto = ModuleSignalVector(
        "discipline_gate",
        "603659.SH",
        "2026-12-25",
        gate=0,
        score=-0.5,
        confidence=1.0,
        coverage=1.0,
        veto_reasons=("HARD_STOP_BREACH",),
    )
    agg = aggregate_signal_vectors([v_bull_1, v_bull_2, v_veto])
    assert agg.system_gate == 0
    assert agg.system_score == 0.0
    assert agg.conflict_status == ConflictStatus.VETOED
    assert agg.veto_modules == ("discipline_gate",)
    assert agg.veto_reasons == ("HARD_STOP_BREACH",)


def test_aggregation_missing_coverage_abstains_instead_of_zero_vote() -> None:
    v_price = ModuleSignalVector("wyckoff", "603659.SH", "2026-12-25", 1, 0.80, 0.80, 1.0)
    v_missing_f10 = ModuleSignalVector(
        "expectation_v2",
        "603659.SH",
        "2026-12-25",
        gate=1,
        score=0.0,
        confidence=0.0,
        coverage=0.0,
    )
    agg = aggregate_signal_vectors(
        [v_price, v_missing_f10],
        base_weights={"wyckoff": 0.5, "expectation_v2": 0.5},
    )
    assert agg.system_gate == 1
    assert agg.conflict_status == ConflictStatus.ALIGNED
    assert agg.effective_weights["expectation_v2"] == 0.0
    assert agg.effective_weights["wyckoff"] == pytest.approx(1.0, abs=1e-5)
    assert agg.system_score == pytest.approx(0.80, abs=1e-5)
    assert agg.effective_coverage == pytest.approx(0.50, abs=1e-5)


def test_aggregation_conflict_radar_catches_value_trap_split() -> None:
    v_cheap = ModuleSignalVector("expectation_v2", "603659.SH", "2026-12-25", 1, 0.90, 0.85, 1.0)
    v_falling = ModuleSignalVector("wyckoff_m25", "603659.SH", "2026-12-25", 1, -0.80, 0.85, 1.0)
    agg = aggregate_signal_vectors([v_cheap, v_falling])
    assert agg.system_gate == 1
    assert abs(agg.system_score) < 0.10
    assert agg.disagreement_variance > 0.70
    assert agg.conflict_status == ConflictStatus.CONFLICT_WAIT


def test_aggregation_all_missing_returns_insufficient_coverage() -> None:
    v1 = ModuleSignalVector("m1", "603659.SH", "2026-12-25", 1, 0.0, 0.0, 0.0)
    v2 = ModuleSignalVector("m2", "603659.SH", "2026-12-25", 1, 0.0, 0.0, 0.0)
    agg = aggregate_signal_vectors([v1, v2])
    assert agg.conflict_status == ConflictStatus.INSUFFICIENT_COVERAGE
    assert agg.system_score == 0.0
    assert agg.effective_coverage == 0.0


# ---------------------------------------------------------------------------
# 4. Live Integration Across the 3 Pure-Price/Volume Core Engines
# ---------------------------------------------------------------------------


def _synthetic_trading_days(count: int, start: date = date(2025, 1, 2)) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def test_three_engines_emit_valid_signal_vectors_and_aggregate_cleanly() -> None:
    days = _synthetic_trading_days(90)
    target_rs_bars: list[dict[str, Any]] = []
    bench_rs_bars: list[dict[str, Any]] = []
    wyckoff_bars: list[WyckoffBar] = []
    mtf_bars: list[dict[str, Any]] = []

    for idx, dt in enumerate(days):
        t_close = 10.0 * (1.0 + 0.004 * idx + 0.015 * math.sin(idx / 4.0))
        b_close = 3500.0 * (1.0 + 0.0005 * idx + 0.005 * math.cos(idx / 5.0))
        iso = dt.isoformat()
        target_rs_bars.append(
            {
                "date": iso,
                "open": round(t_close * 0.995, 4),
                "high": round(t_close * 1.015, 4),
                "low": round(t_close * 0.985, 4),
                "close": round(t_close, 4),
                "volume": 2_000_000 + idx * 5_000,
                "amount": 250_000_000.0,
                "price_basis": "HFQ",
            }
        )
        bench_rs_bars.append(
            {
                "date": iso,
                "open": round(b_close * 0.998, 4),
                "high": round(b_close * 1.005, 4),
                "low": round(b_close * 0.994, 4),
                "close": round(b_close, 4),
                "volume": 50_000_000,
                "amount": 100_000_000_000.0,
                "price_basis": "RAW_INDEX",
            }
        )
        wyckoff_bars.append(
            WyckoffBar(
                trade_date=dt,
                open=round(t_close * 0.995, 4),
                high=round(t_close * 1.015, 4),
                low=round(t_close * 0.985, 4),
                close=round(t_close, 4),
                volume=float(2_000_000 + idx * 5_000),
                amount=250_000_000.0,
                price_basis="HFQ",
            )
        )
        mtf_bars.append(
            {
                "date": iso,
                "open": round(t_close * 0.995, 4),
                "high": round(t_close * 1.015, 4),
                "low": round(t_close * 0.985, 4),
                "close": round(t_close, 4),
                "volume": 2_000_000 + idx * 5_000,
            }
        )

    as_of = days[-1].isoformat()
    rs_out = rs.analyze_relative_strength(
        target_rs_bars,
        bench_rs_bars,
        as_of=as_of,
        symbol="603659.SH",
        name="SyntheticStock",
        price_basis="HFQ",
    )
    assert "signal_vector" in rs_out
    v_rs = ModuleSignalVector.from_dict(rs_out["signal_vector"])
    assert v_rs.module_id == "relative_strength"
    assert v_rs.coverage > 0.8

    w_out = wm25.analyze_m25(
        wyckoff_bars,
        symbol="603659.SH",
        name="SyntheticStock",
        as_of=days[-1],
    )
    assert "signal_vector" in w_out
    v_w = ModuleSignalVector.from_dict(w_out["signal_vector"])
    assert v_w.module_id == "wyckoff_m25"
    assert v_w.coverage > 0.8

    norm_mtf = mtf.normalize_daily_bars(mtf_bars)
    mtf_stance = mtf.evaluate_timeframe_stance(
        norm_mtf,
        profile="TREND_WEEKLY",
        as_of=as_of,
    )
    assert "signal_vector" in mtf_stance
    v_mtf = adapt_multi_timeframe(
        mtf_stance,
        route_payload={"hard_stop_red_alert": False},
        symbol="603659.SH",
    )
    assert v_mtf.module_id == "multi_timeframe"
    assert v_mtf.gate == 1

    # Hard-stop red alert from route triggers immediate gate=0 veto
    v_mtf_veto = adapt_multi_timeframe(
        mtf_stance,
        route_payload={"hard_stop_red_alert": True},
        symbol="603659.SH",
    )
    assert v_mtf_veto.gate == 0
    assert "MULTI_TIMEFRAME_HARD_STOP_RED_ALERT" in v_mtf_veto.veto_reasons

    # Aggregate all 3 standardized module vectors cleanly
    agg = aggregate_signal_vectors(
        [v_rs, v_w, v_mtf],
        regime=MarketRegime.OFFENSIVE,
        base_weights={
            "relative_strength": 0.40,
            "wyckoff_m25": 0.35,
            "multi_timeframe": 0.25,
        },
    )
    assert agg.system_gate == 1
    assert agg.effective_coverage > 0.7
    assert -1.0 <= agg.system_score <= 1.0
    assert agg.to_dict()["live_execution_blocked"] is True

    # Insufficient data path on RS emits coverage=0.0
    rs_empty = rs.analyze_relative_strength(
        target_rs_bars[:1],
        bench_rs_bars[:1],
        as_of=as_of,
        symbol="603659.SH",
        price_basis="HFQ",
    )
    v_rs_empty = adapt_relative_strength(rs_empty)
    assert v_rs_empty.coverage == 0.0
    assert v_rs_empty.confidence == 0.0

    # Insufficient Wyckoff payload emits coverage=0.0
    v_w_empty = adapt_wyckoff_m25({"symbol": "603659.SH", "bar_count": 5, "latest": {}})
    assert v_w_empty.coverage == 0.0


# ---------------------------------------------------------------------------
# 5. Permanent Gen2 Architecture & Governance Guardrails
# ---------------------------------------------------------------------------


def test_signal_contracts_has_zero_dependencies_on_other_packages() -> None:
    pkg_dir = SRC_ROOT / "signal_contracts"
    for py_file in sorted(pkg_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("trading_system.") and not alias.name.startswith(
                        "trading_system.signal_contracts"
                    ):
                        pytest.fail(f"{py_file.name} illegally imports {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("trading_system.") and not node.module.startswith(
                    "trading_system.signal_contracts"
                ):
                    pytest.fail(f"{py_file.name} illegally imports from {node.module}")


def test_gen2_packages_have_zero_circular_dependencies() -> None:
    graph: dict[str, set[str]] = collections.defaultdict(set)
    for pkg in sorted(GEN2_PACKAGES):
        pkg_dir = SRC_ROOT / pkg
        if not pkg_dir.is_dir():
            continue
        for py_file in pkg_dir.rglob("*.py"):
            if "__pycache__" in py_file.parts:
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("trading_system."):
                            target = alias.name.split(".")[1]
                            if target in GEN2_PACKAGES and target != pkg:
                                graph[pkg].add(target)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.startswith("trading_system."):
                        target = node.module.split(".")[1]
                        if target in GEN2_PACKAGES and target != pkg:
                            graph[pkg].add(target)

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

    for pkg in sorted(GEN2_PACKAGES):
        if pkg not in index:
            strongconnect(pkg)

    assert sccs == [], f"Circular dependencies detected across Gen2 packages: {sccs}"


def test_signal_contracts_zero_forbidden_words() -> None:
    pkg_dir = SRC_ROOT / "signal_contracts"
    for py_file in sorted(pkg_dir.glob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        hits = [w for w in FORBIDDEN_ANTHROPOMORPHIC_WORDS if w in text]
        assert not hits, f"Forbidden anthropomorphic words in {py_file.name}: {hits}"
