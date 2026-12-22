"""Offline tests for Module 2 case lifecycle, ebb exit, Wave-2 radar, and review sampling."""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.screening import case_lifecycle as lc

ACTION_RANK = {"KEEP_ACTIVE": 0, "COOLDOWN_WEEKLY": 1, "ARCHIVED_FROZEN": 2}


def _dates(n: int, start: str = "2025-01-06") -> list[str]:
    current = date.fromisoformat(start)
    out: list[str] = []
    while len(out) < n:
        if current.weekday() < 5:
            out.append(current.isoformat())
        current += timedelta(days=1)
    return out


def _make_bars(
    closes: list[float],
    vols: list[float] | None = None,
    rs20s: list[float] | None = None,
    start: str = "2025-01-06",
    ow_indices: set[int] | None = None,
    lu_indices: set[int] | None = None,
) -> list[dict[str, Any]]:
    trade_dates = _dates(len(closes), start=start)
    volumes = vols if vols is not None else [1000.0] * len(closes)
    relative_strengths = rs20s if rs20s is not None else [0.05] * len(closes)
    one_word_set = ow_indices or set()
    limit_up_set = lu_indices or set()
    out: list[dict[str, Any]] = []
    for index, close in enumerate(closes):
        ma5 = sum(closes[index - 4 : index + 1]) / 5.0 if index >= 4 else None
        ma10 = sum(closes[index - 9 : index + 1]) / 10.0 if index >= 9 else None
        ma20 = sum(closes[index - 19 : index + 1]) / 20.0 if index >= 19 else None
        ma60 = sum(closes[index - 59 : index + 1]) / 60.0 if index >= 59 else None
        ret = (close / closes[index - 1] - 1.0) if index >= 1 else 0.0
        out.append(
            {
                "trade_date": trade_dates[index],
                "hfq_open": close,
                "hfq_high": close * (1.0 if index in one_word_set else 1.01),
                "hfq_low": close * (1.0 if index in one_word_set else 0.99),
                "hfq_close": close,
                "hfq_ret_1d": ret,
                "volume": volumes[index],
                "ma5": ma5,
                "ma10": ma10,
                "ma20": ma20,
                "ma60": ma60,
                "rs20_hs300": relative_strengths[index],
                "one_word_lock_flag": 1 if index in one_word_set else 0,
                "limit_up_flag": 1 if index in limit_up_set else 0,
                "tech_distortion_flag": (
                    "DISTORTED_BY_LIMIT_LOCK" if index in one_word_set else "CLEAN"
                ),
            }
        )
    return out


def _weakening_bars() -> list[dict[str, Any]]:
    closes = (
        [10.0] * 40
        + [10.0 + index * (10.0 / 29.0) for index in range(30)]
        + [20.0 - step * 0.25 for step in range(1, 41)]
    )
    volumes = [1000.0] * 40 + [2000.0] * 30 + [800.0] * 40
    relative_strengths = [0.0] * 40 + [0.10] * 30 + [-0.08] * 40
    return _make_bars(closes, vols=volumes, rs20s=relative_strengths)


def _exit_bars() -> list[dict[str, Any]]:
    closes = [10.0 + index * (10.0 / 59.0) for index in range(60)] + [
        20.0 - (step + 1) * 0.14 for step in range(70)
    ]
    volumes = [2000.0] * 60 + [1000.0] * 70
    relative_strengths = [0.10] * 60 + [-0.05] * 70
    return _make_bars(closes, vols=volumes, rs20s=relative_strengths)


def _missed_wave2_bars() -> list[dict[str, Any]]:
    closes = [10.0] * 20 + [10.0 + index * (10.0 / 69.0) for index in range(1, 71)] + [20.0] * 20
    volumes = [1000.0] * 20 + [1800.0] * 70 + [1000.0] * 20
    relative_strengths = [0.05] * 110
    return _make_bars(closes, vols=volumes, rs20s=relative_strengths)


def _lifecycle_overrides() -> dict[str, list[dict[str, Any]]]:
    return {
        "CASE-003": _exit_bars(),
        "CASE-005": _missed_wave2_bars(),
        "CASE-006": _exit_bars(),
    }


def _build_case_db(
    db_path: Path,
    *,
    overrides: Mapping[str, list[dict[str, Any]]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    bars_by_case: dict[str, list[dict[str, Any]]] = {
        f"CASE-{index:03d}": _weakening_bars() for index in range(1, 13)
    }
    if overrides:
        bars_by_case.update(overrides)

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE cases (
                case_id TEXT PRIMARY KEY,
                pair_id TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PROPOSED',
                authority INTEGER NOT NULL DEFAULT 0,
                investment_value TEXT NOT NULL DEFAULT 'UNKNOWN',
                param_status TEXT NOT NULL DEFAULT 'V1_CANDIDATE_UNCALIBRATED'
            );
            CREATE TABLE case_daily_features (
                case_id TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                hfq_close REAL,
                volume REAL,
                rs20_hs300 REAL,
                limit_up_flag INTEGER NOT NULL DEFAULT 0,
                one_word_lock_flag INTEGER NOT NULL DEFAULT 0,
                tech_distortion_flag TEXT NOT NULL DEFAULT 'CLEAN',
                amount REAL,
                amount_status TEXT NOT NULL DEFAULT 'UNKNOWN_TENCENT_NO_AMOUNT',
                PRIMARY KEY (case_id, trade_date)
            );
            CREATE TABLE case_tech_signals (
                case_id TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                pattern_id TEXT NOT NULL,
                PRIMARY KEY (case_id, trade_date, pattern_id)
            );
            CREATE TABLE case_taxonomy (
                case_id TEXT PRIMARY KEY,
                pair_id TEXT NOT NULL,
                tempo_rhythm TEXT NOT NULL
            );
            CREATE TABLE case_phase_slices (
                case_id TEXT NOT NULL,
                phase_id TEXT NOT NULL,
                phase_order INTEGER NOT NULL,
                slice_date TEXT NOT NULL,
                PRIMARY KEY (case_id, phase_id)
            );
            """
        )
        for index in range(1, 13):
            case_id = f"CASE-{index:03d}"
            pair_id = f"PAIR-{index:02d}"
            conn.execute(
                "INSERT INTO cases "
                "(case_id, pair_id, code, name, role, status, authority, "
                "investment_value, param_status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    case_id,
                    pair_id,
                    f"{index:06d}.SZ",
                    f"合成案例{index}",
                    "POSITIVE",
                    "PROPOSED",
                    0,
                    "UNKNOWN",
                    "V1_CANDIDATE_UNCALIBRATED",
                ),
            )
            conn.execute(
                "INSERT INTO case_taxonomy (case_id, pair_id, tempo_rhythm) VALUES (?, ?, ?)",
                (case_id, pair_id, "FAST_EVENT_SURGE_2_6W"),
            )
            bars = bars_by_case[case_id]
            conn.execute(
                "INSERT INTO case_phase_slices "
                "(case_id, phase_id, phase_order, slice_date) VALUES (?, ?, ?, ?)",
                (
                    case_id,
                    "BREAKOUT_START",
                    1,
                    str(bars[min(39, len(bars) - 1)]["trade_date"]),
                ),
            )
            for bar in bars:
                conn.execute(
                    "INSERT INTO case_daily_features "
                    "(case_id, trade_date, hfq_close, volume, rs20_hs300, "
                    "limit_up_flag, one_word_lock_flag, tech_distortion_flag, "
                    "amount, amount_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        case_id,
                        str(bar["trade_date"]),
                        float(bar["hfq_close"]),
                        float(bar["volume"]),
                        float(bar["rs20_hs300"]),
                        int(bar["limit_up_flag"]),
                        int(bar["one_word_lock_flag"]),
                        str(bar["tech_distortion_flag"]),
                        None,
                        "UNKNOWN_TENCENT_NO_AMOUNT",
                    ),
                )
        conn.commit()
    finally:
        conn.close()
    return bars_by_case


def test_three_profile_strict_monotonicity(tmp_path: Path) -> None:
    cfg = lc.load_lifecycle_config()
    assert cfg["status"] == "PROPOSED"
    assert cfg["authority"] is False
    assert cfg["investment_value"] == "UNKNOWN"
    assert cfg["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert cfg["human_decision_required"] is True

    bars = _weakening_bars()
    for bucket in ("FAST_TEMPO", "TREND_TEMPO"):
        series = lc.evaluate_lifecycle_series(
            case_id="SYN",
            tempo_bucket=bucket,
            daily_bars=bars,
            config=cfg,
        )
        first_cooldown: dict[str, int | None] = {
            profile_id: None for profile_id in lc.PROFILE_ORDER
        }
        first_archive: dict[str, int | None] = {profile_id: None for profile_id in lc.PROFILE_ORDER}
        for index, row in enumerate(series):
            rank_sensitive = ACTION_RANK[row["profiles"]["SENSITIVE"]["action"]]
            rank_balanced = ACTION_RANK[row["profiles"]["BALANCED"]["action"]]
            rank_conservative = ACTION_RANK[row["profiles"]["CONSERVATIVE"]["action"]]
            assert rank_sensitive >= rank_balanced >= rank_conservative, (
                f"Monotonicity violated on {bucket} day {index}: "
                f"S={rank_sensitive} B={rank_balanced} C={rank_conservative}"
            )
            for profile_id in lc.PROFILE_ORDER:
                action = row["profiles"][profile_id]["action"]
                if first_cooldown[profile_id] is None and action in {
                    "COOLDOWN_WEEKLY",
                    "ARCHIVED_FROZEN",
                }:
                    first_cooldown[profile_id] = index
                if first_archive[profile_id] is None and action == "ARCHIVED_FROZEN":
                    first_archive[profile_id] = index
        sensitive_cooldown = first_cooldown["SENSITIVE"]
        balanced_cooldown = first_cooldown["BALANCED"]
        conservative_cooldown = first_cooldown["CONSERVATIVE"]
        assert sensitive_cooldown is not None
        assert balanced_cooldown is not None
        assert conservative_cooldown is not None
        assert sensitive_cooldown <= balanced_cooldown <= conservative_cooldown

        sensitive_archive = first_archive["SENSITIVE"]
        balanced_archive = first_archive["BALANCED"]
        conservative_archive = first_archive["CONSERVATIVE"]
        assert sensitive_archive is not None
        assert balanced_archive is not None
        assert conservative_archive is not None
        assert sensitive_archive <= balanced_archive <= conservative_archive

    db_path = tmp_path / "case_library.sqlite"
    _build_case_db(db_path)
    summary = lc.build_lifecycle_summary(db_path)
    action_by_cn = {label: action for action, label in lc.ACTION_CN.items()}
    assert len(summary["daily_compact"]) == 12
    for rows in summary["daily_compact"].values():
        for row in rows:
            assert (
                ACTION_RANK[action_by_cn[row["s_act"]]]
                >= ACTION_RANK[action_by_cn[row["b_act"]]]
                >= ACTION_RANK[action_by_cn[row["c_act"]]]
            )


def test_fast_vs_trend_tempo_threshold_difference() -> None:
    closes = [10.0 + index * 0.40 for index in range(26)] + [17.2, 17.0, 16.8]
    volumes = [2000.0] * 26 + [900.0, 900.0, 900.0]
    relative_strengths = [0.10] * 26 + [0.02, 0.02, 0.02]
    bars = _make_bars(closes, vols=volumes, rs20s=relative_strengths)

    fast_last = lc.evaluate_lifecycle_series(
        case_id="F",
        tempo_bucket="FAST_TEMPO",
        daily_bars=bars,
    )[-1]
    trend_last = lc.evaluate_lifecycle_series(
        case_id="T",
        tempo_bucket="TREND_TEMPO",
        daily_bars=bars,
    )[-1]

    assert fast_last["dd_from_peak"] == pytest.approx(-0.16, abs=1e-3)
    assert fast_last["profiles"]["BALANCED"]["action"] == "COOLDOWN_WEEKLY"
    assert trend_last["profiles"]["BALANCED"]["action"] == "KEEP_ACTIVE"


def test_cohort_resonance_amplifies_ebb_signal() -> None:
    closes = [10.0] * 20 + [15.0, 18.0, 20.0, 16.8]
    volumes = [1000.0] * 24
    relative_strengths = [0.10] * 24
    target_bars = _make_bars(closes, vols=volumes, rs20s=relative_strengths)

    solo = lc.evaluate_lifecycle_series(
        case_id="SOLO",
        tempo_bucket="FAST_TEMPO",
        daily_bars=target_bars,
    )[-1]
    assert solo["profiles"]["BALANCED"]["action"] == "KEEP_ACTIVE"

    weak_peer = _make_bars(
        [12.0] * 20 + [11.5, 11.0, 10.5, 9.5],
        vols=volumes,
        rs20s=[-0.05] * 24,
    )
    cohort = {"SOLO": target_bars, "P2": weak_peer, "P3": weak_peer, "P4": weak_peer}
    with_cohort = lc.evaluate_lifecycle_series(
        case_id="SOLO",
        tempo_bucket="FAST_TEMPO",
        daily_bars=target_bars,
        cohort_bars_by_case=cohort,
    )[-1]
    assert with_cohort["profiles"]["BALANCED"]["action"] == "COOLDOWN_WEEKLY"
    assert any(
        "同梯队共振转弱" in reason
        for reason in with_cohort["profiles"]["BALANCED"]["cooldown_triggers"]
    )


def test_four_level_ebb_severity_all_levels() -> None:
    closes = [10.0 + index * (10.0 / 24.0) for index in range(25)] + [
        19.8,
        19.5,
        17.5,
        17.4,
        16.8,
        16.7,
        16.6,
        15.5,
        14.5,
        13.5,
        12.5,
        11.5,
    ]
    volumes = [2000.0] * 25 + [900.0] * 12
    relative_strengths = [0.10] * 25 + [
        0.02,
        0.01,
        -0.02,
        -0.04,
        -0.05,
        -0.06,
        -0.08,
        -0.10,
        -0.12,
        -0.15,
        -0.18,
        -0.20,
    ]
    bars = _make_bars(closes, vols=volumes, rs20s=relative_strengths)
    series = lc.evaluate_lifecycle_series(
        case_id="SEV",
        tempo_bucket="FAST_TEMPO",
        daily_bars=bars,
    )

    severities = {row["ebb_severity"] for row in series}
    assert {"NONE", "MILD_COOLING", "MODERATE_EBB", "SEVERE_WASH"} <= severities


def test_wave2_wakeup_radar_three_conditions_and_dismissed_exclusion() -> None:
    closes = (
        [10.0 + index * (10.0 / 24.0) for index in range(25)]
        + [17.0, 16.0, 15.5, 15.2, 15.0, 15.1, 15.2, 15.3, 15.4, 15.5, 15.6, 15.8]
        + [16.5, 17.6]
    )
    volumes = [2000.0] * 25 + [600.0] * 12 + [1200.0, 2600.0]
    relative_strengths_good = [0.08] * 25 + [-0.05] * 12 + [0.01, 0.06]
    bars_good = _make_bars(
        closes,
        vols=volumes,
        rs20s=relative_strengths_good,
    )

    ok = lc.evaluate_lifecycle_series(
        case_id="W2",
        tempo_bucket="FAST_TEMPO",
        daily_bars=bars_good,
        lifecycle_state="ARCHIVED_FROZEN",
    )[-1]
    assert ok["wave2_radar"]["alert"] is True
    assert ok["wave2_radar"]["status"] == "WAKEUP_ALERT"

    relative_strengths_deadcat = [0.08] * 25 + [-0.05] * 12 + [-0.08, -0.04]
    bars_deadcat = _make_bars(
        closes,
        vols=volumes,
        rs20s=relative_strengths_deadcat,
    )
    dead = lc.evaluate_lifecycle_series(
        case_id="W2",
        tempo_bucket="FAST_TEMPO",
        daily_bars=bars_deadcat,
        lifecycle_state="ARCHIVED_FROZEN",
    )[-1]
    assert dead["wave2_radar"]["cond1_wash"] is True
    assert dead["wave2_radar"]["cond2_restart"] is True
    assert dead["wave2_radar"]["cond3_anti_deadcat"] is False
    assert dead["wave2_radar"]["alert"] is False

    volumes_low = [2000.0] * 25 + [600.0] * 12 + [650.0, 700.0]
    bars_novol = _make_bars(closes, vols=volumes_low, rs20s=relative_strengths_good)
    novol = lc.evaluate_lifecycle_series(
        case_id="W2",
        tempo_bucket="FAST_TEMPO",
        daily_bars=bars_novol,
        lifecycle_state="ARCHIVED_FROZEN",
    )[-1]
    assert novol["wave2_radar"]["cond2_restart"] is False
    assert novol["wave2_radar"]["alert"] is False

    dismissed = lc.evaluate_lifecycle_series(
        case_id="W2",
        tempo_bucket="FAST_TEMPO",
        daily_bars=bars_good,
        lifecycle_state="DISMISSED_NO_VALUE",
    )[-1]
    assert dismissed["wave2_radar"]["eligible"] is False
    assert dismissed["wave2_radar"]["alert"] is False
    assert dismissed["wave2_radar"]["status"] == "EXCLUDED_DISMISSED"


def test_lifecycle_strict_prefix_invariance() -> None:
    bars = _weakening_bars()
    signals = [
        {"trade_date": str(bars[50]["trade_date"]), "pattern_id": "UPTREND_BREAK_CLEAR"},
        {"trade_date": str(bars[70]["trade_date"]), "pattern_id": "PLATFORM_BREAKOUT"},
    ]
    cohort = {"CASE-001": bars, "PEER": copy.deepcopy(bars)}
    cutoff_index = 80
    original = lc.evaluate_lifecycle_series(
        case_id="CASE-001",
        tempo_bucket="FAST_TEMPO",
        daily_bars=bars,
        tech_signals=signals,
        cohort_bars_by_case=cohort,
        lifecycle_state="COOLDOWN_WEEKLY",
    )

    tampered_bars = copy.deepcopy(bars)
    tampered_cohort = copy.deepcopy(cohort)
    for index in range(cutoff_index + 1, len(tampered_bars)):
        tampered_bars[index]["hfq_close"] *= 5.0
        tampered_bars[index]["volume"] *= 20.0
        tampered_bars[index]["rs20_hs300"] = 2.5
    tampered_cohort["CASE-001"] = tampered_bars
    tampered_cohort["PEER"] = copy.deepcopy(tampered_bars)
    tampered_signals = list(signals) + [
        {
            "trade_date": str(tampered_bars[cutoff_index + 1]["trade_date"]),
            "pattern_id": "PLATFORM_BREAKOUT",
        }
    ]

    mutated = lc.evaluate_lifecycle_series(
        case_id="CASE-001",
        tempo_bucket="FAST_TEMPO",
        daily_bars=tampered_bars,
        tech_signals=tampered_signals,
        cohort_bars_by_case=tampered_cohort,
        lifecycle_state="COOLDOWN_WEEKLY",
    )
    truncated = lc.evaluate_lifecycle_series(
        case_id="CASE-001",
        tempo_bucket="FAST_TEMPO",
        daily_bars=bars[: cutoff_index + 1],
        tech_signals=[
            signal
            for signal in signals
            if str(signal["trade_date"]) <= str(bars[cutoff_index]["trade_date"])
        ],
        cohort_bars_by_case={
            case_id: cohort_bars[: cutoff_index + 1] for case_id, cohort_bars in cohort.items()
        },
        lifecycle_state="COOLDOWN_WEEKLY",
    )

    assert original[: cutoff_index + 1] == mutated[: cutoff_index + 1]
    assert original[: cutoff_index + 1] == truncated


def test_append_only_human_decision_and_t20_t60_post_eval(tmp_path: Path) -> None:
    db_path = tmp_path / "lc_test.sqlite"
    bars_by_case = _build_case_db(db_path, overrides=_lifecycle_overrides())

    decision_1 = lc.record_human_decision(
        db_path,
        case_id="CASE-003",
        to_state="ARCHIVED_FROZEN",
        decision_date=str(bars_by_case["CASE-003"][59]["trade_date"]),
        human_reason="跌破趋势高位钝化，测试归档",
    )
    decision_2 = lc.record_human_decision(
        db_path,
        case_id="CASE-005",
        to_state="ARCHIVED_FROZEN",
        decision_date=str(bars_by_case["CASE-005"][19]["trade_date"]),
        human_reason="早期震荡误退测试",
    )
    decision_3 = lc.record_human_decision(
        db_path,
        case_id="CASE-006",
        to_state="ACTIVE_DAILY",
        decision_date=str(bars_by_case["CASE-006"][59]["trade_date"]),
        human_reason="双头后死扛测试",
    )
    lc.record_human_decision(
        db_path,
        case_id="CASE-005",
        to_state="REVIVED_WAVE2",
        decision_date=str(bars_by_case["CASE-005"][80]["trade_date"]),
        human_reason="二波重启测试",
    )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = {
            str(row["decision_id"]): dict(row)
            for row in conn.execute("SELECT * FROM case_lifecycle_decisions").fetchall()
        }
        assert len(rows) == 4
        assert (
            json.loads(rows[decision_1["decision_id"]]["snapshot_json"]) == decision_1["snapshot"]
        )
        assert (
            json.loads(rows[decision_2["decision_id"]]["snapshot_json"]) == decision_2["snapshot"]
        )
        assert (
            json.loads(rows[decision_3["decision_id"]]["snapshot_json"]) == decision_3["snapshot"]
        )

        eval_1_60 = json.loads(rows[decision_1["decision_id"]]["eval_t60_json"])
        eval_2_60 = json.loads(rows[decision_2["decision_id"]]["eval_t60_json"])
        eval_3_60 = json.loads(rows[decision_3["decision_id"]]["eval_t60_json"])
        assert eval_1_60["verdict"] == "GOOD_EXIT"
        assert eval_2_60["verdict"] == "MISSED_WAVE2"
        assert eval_3_60["verdict"] == "STUBBORN_HOLD"

        state_5 = conn.execute(
            "SELECT * FROM case_lifecycle_state WHERE case_id='CASE-005'"
        ).fetchone()
        assert state_5 is not None
        assert state_5["lifecycle_state"] == "REVIVED_WAVE2"
        assert state_5["wave_number"] == 2
        assert state_5["parent_wave_id"] == "CASE-005_W1"
    finally:
        conn.close()


def test_insufficient_sample_equal_weight_guard(tmp_path: Path) -> None:
    db_path = tmp_path / "case_library.sqlite"
    _build_case_db(db_path)
    summary = lc.build_lifecycle_summary(db_path)
    scoreboard = summary["profile_scoreboard"]
    assert scoreboard["sample_scope"] == "IN_SAMPLE_12_CASES_EXPLORATORY"
    assert scoreboard["live_decision_count"] < 10
    assert scoreboard["suggested_weight_note"] == "SAMPLE_TOO_SMALL_EQUAL_WEIGHT_PENDING_LIVE_LOG"


def test_random_blind_sampling_deterministic_and_t60_priority(tmp_path: Path) -> None:
    db_path = tmp_path / "sample_test.sqlite"
    bars_by_case = _build_case_db(db_path, overrides=_lifecycle_overrides())

    sample_1 = lc.sample_archived_for_review(db_path, n=3, seed=20261221)
    sample_2 = lc.sample_archived_for_review(db_path, n=3, seed=20261221)
    assert sample_1 == sample_2
    assert len(sample_1) == 3
    assert all("blind_as_of_date" in item for item in sample_1)

    case_3_date = str(bars_by_case["CASE-003"][59]["trade_date"])
    case_1_date = str(bars_by_case["CASE-001"][100]["trade_date"])
    lc.record_human_decision(
        db_path,
        case_id="CASE-003",
        to_state="ARCHIVED_FROZEN",
        decision_date=case_3_date,
        human_reason="满T+60未复盘",
    )
    lc.record_human_decision(
        db_path,
        case_id="CASE-001",
        to_state="ARCHIVED_FROZEN",
        decision_date=case_1_date,
        human_reason="刚归档已复盘",
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE case_lifecycle_state SET last_reviewed_at='2026-12-20' WHERE case_id='CASE-001'"
        )
        conn.commit()
    finally:
        conn.close()

    picked = lc.sample_archived_for_review(db_path, n=2, seed=42)
    by_case = {item["case_id"]: item for item in picked}
    assert by_case["CASE-003"]["t60_ready"] is True
    assert by_case["CASE-003"]["unreviewed"] is True
    assert by_case["CASE-003"]["priority_weight"] > by_case["CASE-001"]["priority_weight"]
    assert by_case["CASE-003"]["blind_as_of_date"] == case_3_date


def test_blind_mode_as_of_hides_future_post_eval(tmp_path: Path) -> None:
    db_path = tmp_path / "blind_test.sqlite"
    bars_by_case = _build_case_db(db_path, overrides=_lifecycle_overrides())
    decision_date = str(bars_by_case["CASE-003"][59]["trade_date"])
    lc.record_human_decision(
        db_path,
        case_id="CASE-003",
        to_state="ARCHIVED_FROZEN",
        decision_date=decision_date,
        human_reason="盲看隔离测试",
    )

    cutoff = str(bars_by_case["CASE-003"][64]["trade_date"])
    point_in_time_summary = lc.build_lifecycle_summary(db_path, as_of_date=cutoff)
    decisions = point_in_time_summary["live_decisions"]
    assert len(decisions) == 1
    assert decisions[0]["eval_t20"] is None
    assert decisions[0]["eval_t60"] is None
    case_rows = point_in_time_summary["daily_compact"]["CASE-003"]
    assert case_rows[-1]["trade_date"] == cutoff
    assert all(str(row["trade_date"]) <= cutoff for row in case_rows)

    full_summary = lc.build_lifecycle_summary(db_path)
    full_decisions = full_summary["live_decisions"]
    assert len(full_decisions) == 1
    assert full_decisions[0]["eval_t20"] is not None
    assert full_decisions[0]["eval_t60"] is not None


def test_lifecycle_end_to_end_offline_smoke(tmp_path: Path) -> None:
    db_path = tmp_path / "lifecycle_smoke.sqlite"
    bars_by_case = _build_case_db(db_path, overrides=_lifecycle_overrides())

    before = lc.sample_archived_for_review(db_path, n=3, seed=20261221)
    assert len(before) == 3

    decision_date = str(bars_by_case["CASE-001"][-1]["trade_date"])
    decision = lc.record_human_decision(
        db_path,
        case_id="CASE-001",
        to_state="COOLDOWN_WEEKLY",
        decision_date=decision_date,
        human_reason="离线冒烟降频测试",
    )
    assert decision["to_state"] == "COOLDOWN_WEEKLY"
    assert decision["decision_date"] == decision_date

    summary = lc.build_lifecycle_summary(db_path)
    assert summary["total_cases"] == 12
    assert summary["profile_scoreboard"]["live_decision_count"] == 1
    case_1 = next(case for case in summary["cases"] if case["case_id"] == "CASE-001")
    assert case_1["lifecycle_state"] == "COOLDOWN_WEEKLY"

    after = lc.sample_archived_for_review(db_path, n=1, seed=20261221)
    assert len(after) == 1
    assert after[0]["case_id"] == "CASE-001"
    assert after[0]["source_type"] == "LIVE_HUMAN_ARCHIVED"

    markdown = lc.render_lifecycle_monitor_markdown(summary)
    assert "status=PROPOSED" in markdown
    assert "authority=False" in markdown
    assert "investment_value=UNKNOWN" in markdown


def test_packaged_default_config_loads_and_enforces_governance_redlines(
    tmp_path: Path,
) -> None:
    package_config = Path(lc.__file__).resolve().parent / "configs" / "v1_lifecycle_rules.json"
    assert lc.DEFAULT_LIFECYCLE_CONFIG_PATH == package_config
    assert lc.DEFAULT_LIFECYCLE_CONFIG == package_config
    assert package_config.is_file()
    normalized_config_bytes = package_config.read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(normalized_config_bytes).hexdigest()[:12] == "87c5cd7f6d90"

    cfg = lc.load_lifecycle_config()
    assert cfg["status"] == "PROPOSED"
    assert cfg["authority"] is False
    assert cfg["investment_value"] == "UNKNOWN"
    assert cfg["human_decision_required"] is True
    assert cfg["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert cfg["calibration_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert set(cfg["profiles"]) == {"SENSITIVE", "BALANCED", "CONSERVATIVE"}
    assert (
        cfg["post_eval_rules"]["insufficient_sample_label"]
        == "SAMPLE_TOO_SMALL_EQUAL_WEIGHT_PENDING_LIVE_LOG"
    )
    assert lc.load_lifecycle_config(str(package_config)) == cfg

    mutations: list[tuple[str, Any, str]] = [
        ("status", "CALIBRATED", "status=PROPOSED"),
        ("authority", True, "authority=false"),
        ("investment_value", "KNOWN", "investment_value=UNKNOWN"),
        ("human_decision_required", False, "human_decision_required=true"),
    ]
    for field_name, bad_value, error_pattern in mutations:
        bad_cfg = dict(cfg)
        bad_cfg[field_name] = bad_value
        bad_path = tmp_path / f"bad_{field_name}.json"
        bad_path.write_text(
            json.dumps(bad_cfg, ensure_ascii=False),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match=error_pattern):
            lc.load_lifecycle_config(bad_path)
