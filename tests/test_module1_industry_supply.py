"""Milestone 3 / Package D regression tests.

Covers:
* 3 lead_policy modes + STALE_NEEDS_REVIEW + UNKNOWN_PENDING_RESEARCH.
* ManualAnchorLedgerAdapter PIT filtering.
* Idea002EventSetAdapter on real IDEA-002 event_set_full.json:
  DATE same-day PIT_BLOCKED, EXACT_REPRINT not double-counted,
  SUBSTANTIVE_REVISION keeps latest available version, rejected events excluded.
* IDEA-001 PIT financial hard-proxy aggregation:
  strict notice_date < as_of_date, bank template isolation, MISSING not zero.
* EVIDENCE_CONFLICT_WARN positive / negative (non-financial + bank).
* Price x supply dual-axis resonance 5 states and never price -> supply.
* Zero-network payload build + offline HTML zero external links.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_system.market_radar import industry_supply as supply

CONFIG_DIR = Path(supply.__file__).resolve().parent / "configs"
LEDGER_PATH = CONFIG_DIR / "industry_supply_ledger.json"
ANCHOR_CONFIG_PATH = CONFIG_DIR / "industry_anchor_events.json"
PROXIES_PATH = CONFIG_DIR / "pilot_proxies.json"
AS_OF = "2026-12-15"
ANCHOR_CONFIG = supply.load_industry_anchor_events()


def load_json(path: Path) -> dict[str, Any]:
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return {str(key): value for key, value in raw.items()}


def _version(
    revision: int,
    first_public_at: str,
    *,
    change_type: str = "ORIGINAL",
    title: str = "公告",
    precision: str = "TIMESTAMP",
) -> dict[str, Any]:
    return {
        "revision": revision,
        "doc_id": f"D-{revision}",
        "source_id": "S-SYN",
        "source_kind": "OFFICIAL_ANNOUNCEMENT",
        "change_type": change_type,
        "title": title,
        "occurred_at": None,
        "first_public_at": first_public_at,
        "first_public_precision": precision,
        "pit_status": "PIT_OK",
    }


def _event(
    event_id: str,
    subject_refs: list[str],
    theme_refs: list[str],
    action: str,
    versions: list[dict[str, Any]],
    *,
    status: str = "ACTIVE",
    report_count: int = 1,
    reprint_count: int = 0,
    revision_count: int = 0,
    independent_artifact_count: int = 1,
    reprint_doc_ids: list[str] | None = None,
) -> dict[str, Any]:
    latest = versions[-1]
    return {
        "event_id": event_id,
        "event_key": event_id.replace("-", ""),
        "subject_refs": subject_refs,
        "theme_refs": theme_refs,
        "action": action,
        "status": status,
        "pit_status": "PIT_OK",
        "first_public_at": latest["first_public_at"],
        "first_public_precision": latest["first_public_precision"],
        "current_revision": latest["revision"],
        "report_count": report_count,
        "reprint_count": reprint_count,
        "revision_count": revision_count,
        "independent_artifact_count": independent_artifact_count,
        "reprint_doc_ids": list(reprint_doc_ids or []),
        "rating": {
            "scope": {"value": "INDUSTRY"},
            "persistence": {"value": "SINGLE"},
            "path_evidence": {"value": "PLAUSIBLE_PATH_ONLY"},
            "novelty": {"value": "NEW"},
        },
        "versions": versions,
    }


def make_idea002_event_set() -> dict[str, Any]:
    e01_versions = [
        _version(1, "2026-01-05T09:00:00+08:00", title="原始公告"),
        _version(2, "2026-01-05T12:00:00+08:00", change_type="EXACT_REPRINT"),
        _version(3, "2026-01-06T09:00:00+08:00", change_type="EXACT_REPRINT"),
        _version(
            4,
            "2026-01-06T18:00:00+08:00",
            change_type="SUBSTANTIVE_REVISION",
            title="更正公告",
        ),
        _version(
            5,
            "2026-10-01T09:00:00+08:00",
            change_type="WITHDRAWAL",
            title="撤回公告",
        ),
    ]
    events = [
        _event(
            "EV-E01",
            ["600001"],
            [],
            "MAJOR_CONTRACT_ORDER",
            e01_versions,
            status="WITHDRAWN",
            report_count=5,
            reprint_count=2,
            revision_count=2,
            independent_artifact_count=1,
            reprint_doc_ids=["D-2", "D-3"],
        ),
        _event(
            "EV-E05",
            ["300001"],
            [],
            "CAPEX_INVESTMENT",
            [_version(1, "2026-01-05", precision="DATE")],
        ),
        _event(
            "EV-E06-1",
            ["600002"],
            [],
            "EARNINGS_REPORT",
            [_version(1, "2026-01-05T09:00:00+08:00")],
        ),
        _event(
            "EV-SAME-DAY-DEC15",
            ["600003"],
            [],
            "EARNINGS_FORECAST",
            [_version(1, "2026-12-15", precision="DATE")],
        ),
        _event(
            "EV-FUTURE",
            ["600001"],
            [],
            "SHARE_BUYBACK",
            [_version(1, "2026-12-20T09:00:00+08:00")],
        ),
        _event(
            "EV-REPRINT-ONLY",
            ["300001"],
            [],
            "OTHER_UNCLASSIFIED",
            [
                _version(
                    1,
                    "2026-12-16T09:00:00+08:00",
                    change_type="EXACT_REPRINT",
                )
            ],
            status="ACTIVE",
            reprint_count=1,
            independent_artifact_count=0,
        ),
    ]
    return {
        "schema_version": "idea.event-set@0.1",
        "cutoff_at": "2026-12-15T23:59:59+08:00",
        "rejected_events": [
            {
                "event_key": "EV-REJ",
                "reason": "PIT_BLOCKED",
                "first_public_at": "2026-12-10",
                "first_public_precision": "DATE",
            }
        ],
        "events": events,
    }


def make_hybrid_event_set() -> dict[str, Any]:
    adapter_cfg = ANCHOR_CONFIG["adapter"]
    actions = list(adapter_cfg["action_direction_map"])
    subjects = ["600001", "300001", "600002", "600003"]
    events = [
        _event(
            f"EV-ACTION-{index:02d}",
            [subjects[index % len(subjects)]],
            [],
            action,
            [_version(1, f"2026-10-{20 + index:02d}T09:00:00+08:00")],
        )
        for index, action in enumerate(actions)
    ]
    events.extend(
        [
            _event(
                "EV-AUTO-BYPASS",
                ["002048.SZ"],
                [],
                "CAPEX_INVESTMENT",
                [_version(1, "2026-10-21T09:00:00+08:00")],
            ),
            _event(
                "EV-THEME-MAP",
                [],
                ["ai-compute"],
                "MAJOR_CONTRACT_ORDER",
                [_version(1, "2026-10-22T09:00:00+08:00")],
            ),
            _event(
                "EV-SAME-DAY-TIMESTAMP",
                ["600001"],
                [],
                "EARNINGS_REPORT",
                [_version(1, "2026-12-15T09:00:00+08:00")],
            ),
            _event(
                "EV-SAME-DAY-DATE",
                ["300001"],
                [],
                "EARNINGS_FORECAST",
                [_version(1, "2026-12-15", precision="DATE")],
            ),
            _event(
                "EV-FUTURE",
                ["600002"],
                [],
                "SHARE_BUYBACK",
                [_version(1, "2026-12-16T09:00:00+08:00")],
            ),
            _event(
                "EV-REPRINT-ONLY",
                ["600003"],
                [],
                "OTHER_UNCLASSIFIED",
                [
                    _version(
                        1,
                        "2026-12-16T10:00:00+08:00",
                        change_type="EXACT_REPRINT",
                    )
                ],
                reprint_count=1,
                independent_artifact_count=0,
            ),
        ]
    )
    return {
        "schema_version": "idea.event-set@0.1",
        "cutoff_at": "2026-12-15T23:59:59+08:00",
        "rejected_events": [],
        "events": events,
    }


def _industry_map() -> dict[str, str]:
    return {
        "600001": "通信",
        "300001": "半导体",
        "600002": "化工",
        "600003": "银行",
        "002048.SZ": "汽车",
    }


def _financial_proxies() -> dict[str, Any]:
    return {
        "sectors": [
            {
                "industry": "通信",
                "front": [{"code": "600001"}, {"code": "600002"}],
                "tail": [],
            },
            {
                "industry": "银行",
                "front": [{"code": "600003"}, {"code": "600004"}],
                "tail": [],
            },
        ]
    }


def _make_financial_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE standard_facts ("
        "secucode TEXT, report_date TEXT, notice_date TEXT, "
        "industry_template TEXT, standard_account TEXT, value_num REAL, status TEXT)"
    )
    periods = [
        "2024-12-31",
        "2025-03-31",
        "2025-06-30",
        "2025-09-30",
        "2025-12-31",
        "2026-03-31",
        "2026-06-30",
        "2026-09-30",
    ]
    rows: list[tuple[Any, ...]] = []
    for code_index, code in enumerate(("600001", "600002")):
        for index, period in enumerate(periods):
            notice = (date.fromisoformat(period) + timedelta(days=25)).isoformat()
            gross_margin = 30.0 + 0.5 * index + code_index
            rows.append(
                (
                    code,
                    period,
                    notice,
                    "non_financial",
                    "gross_margin",
                    gross_margin,
                    "MAPPED",
                )
            )
            for account in (
                "contract_liabilities",
                "capex",
                "inventory",
            ):
                scale = {
                    "contract_liabilities": 101.0 + index,
                    "capex": 102.0 + index,
                    "inventory": 102.0 + 0.5 * index,
                }[account]
                rows.append(
                    (
                        code,
                        period,
                        notice,
                        "non_financial",
                        account,
                        scale + code_index,
                        "MAPPED",
                    )
                )
    for code_index, code in enumerate(("600003", "600004")):
        for index, period in enumerate(periods):
            notice = (date.fromisoformat(period) + timedelta(days=25)).isoformat()
            if not (code == "600004" and period == "2026-09-30"):
                rows.append(
                    (
                        code,
                        period,
                        notice,
                        "bank",
                        "net_interest_margin",
                        1.80 + 0.02 * index + 0.01 * code_index,
                        "MAPPED",
                    )
                )
            rows.append(
                (
                    code,
                    period,
                    notice,
                    "bank",
                    "npl_ratio",
                    1.20 - 0.01 * index,
                    "MAPPED",
                )
            )
            rows.append(
                (
                    code,
                    period,
                    notice,
                    "bank",
                    "provision_coverage_ratio",
                    200.0 + 2.0 * index,
                    "MAPPED",
                )
            )
    conn.executemany("INSERT INTO standard_facts VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()


def _make_strict_pit_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE standard_facts ("
        "secucode TEXT, report_date TEXT, notice_date TEXT, "
        "industry_template TEXT, standard_account TEXT, value_num REAL, status TEXT)"
    )
    rows = [
        ("600011", "2026-09-30", "2026-10-26", "non_financial", "gross_margin", 30.0, "MAPPED"),
        ("600012", "2026-09-30", "2026-10-27", "non_financial", "gross_margin", 31.0, "MAPPED"),
        ("600013", "2026-09-30", "2026-10-30", "non_financial", "gross_margin", 32.0, "MAPPED"),
        ("600014", "2026-09-30", "2026-10-31", "non_financial", "gross_margin", 33.0, "MAPPED"),
    ]
    conn.executemany("INSERT INTO standard_facts VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# 1. Lead-policy countdown
# ---------------------------------------------------------------------------


def test_countdown_default_empirical_heuristic_and_statuses() -> None:
    ledger = load_json(LEDGER_PATH)
    default = ledger["default_lead_policy"]
    assert default["warn_months"] == 6
    assert default["red_months"] == 3
    assert default["basis_tag"] == "EMPIRICAL_HEURISTIC_OVERRIDABLE"

    base = {"reviewed_at": AS_OF, "review_ttl_days": 90}
    hold = supply.compute_countdown({**base, "balance_quarter": "2027-06-30"}, AS_OF, default, 90)
    assert hold["mode"] == "MONTHS_BEFORE_BALANCE"
    assert hold["policy_source"] == "GLOBAL_DEFAULT"
    assert hold["basis_tag"] == "EMPIRICAL_HEURISTIC_OVERRIDABLE"
    assert hold["months_to_balance"] == pytest.approx(6.47, abs=0.05)
    assert hold["status"] == "HOLD_WINDOW"

    pre = supply.compute_countdown({**base, "balance_quarter": "2027-04-30"}, AS_OF, default, 90)
    assert pre["status"] == "PRE_PRICING_EXIT_WINDOW"
    assert pre["months_to_balance"] == pytest.approx(4.47, abs=0.05)

    red = supply.compute_countdown({**base, "balance_quarter": "2027-01-31"}, AS_OF, default, 90)
    assert red["status"] == "SUPPLY_BALANCE_RED_ALERT"


def test_countdown_industry_overrides_and_by_indicator_only() -> None:
    ledger = load_json(LEDGER_PATH)
    default = ledger["default_lead_policy"]
    cards = ledger["industries"]

    # 通信: [6,3]
    comm = supply.compute_countdown(cards["通信"], AS_OF, default, 90)
    assert comm["policy_source"] == "INDUSTRY_OVERRIDE"
    assert comm["warn_months"] == 6 and comm["red_months"] == 3
    assert comm["months_to_balance"] == pytest.approx(6.47, abs=0.05)
    assert comm["status"] == "HOLD_WINDOW"

    # 半导体: custom [8,4]
    semi = supply.compute_countdown(cards["半导体"], AS_OF, default, 90)
    assert semi["policy_source"] == "INDUSTRY_OVERRIDE"
    assert semi["warn_months"] == 8 and semi["red_months"] == 4
    assert semi["months_to_balance"] == pytest.approx(9.49, abs=0.05)
    assert semi["status"] == "HOLD_WINDOW"

    # 化工: [4,2] -> 3.48 months is inside warn window
    chem = supply.compute_countdown(cards["化工"], AS_OF, default, 90)
    assert chem["warn_months"] == 4 and chem["red_months"] == 2
    assert chem["months_to_balance"] == pytest.approx(3.48, abs=0.05)
    assert chem["status"] == "PRE_PRICING_EXIT_WINDOW"

    # 银行: BY_INDICATOR_ONLY
    bank = supply.compute_countdown(cards["银行"], AS_OF, default, 90)
    assert bank["mode"] == "BY_INDICATOR_ONLY"
    assert bank["status"] == "NOT_APPLICABLE_BY_INDICATOR_ONLY"
    assert bank["months_to_balance"] is None
    assert "net_interest_margin" in bank["indicators"]


def test_countdown_unknown_pending_research_and_stale() -> None:
    ledger = load_json(LEDGER_PATH)
    default = ledger["default_lead_policy"]

    # UNKNOWN_PENDING_RESEARCH reference example (光伏)
    ref = ledger["reference_examples"][0]
    assert ref["supply_stage"] == "OVERSUPPLY"
    res = supply.compute_countdown(ref, AS_OF, default, 90)
    assert res["mode"] == "UNKNOWN_PENDING_RESEARCH"
    assert res["status"] == "UNKNOWN"
    assert res["reason"] == "UNKNOWN_PENDING_RESEARCH"
    assert res["months_to_balance"] is None

    # STALE_NEEDS_REVIEW: review TTL expired
    stale_card = copy.deepcopy(ledger["industries"]["通信"])
    stale_card["reviewed_at"] = "2026-01-01"
    stale = supply.compute_countdown(stale_card, AS_OF, default, 90)
    assert stale["stale"] is True
    assert stale["stale_reason"] == "REVIEW_TTL_EXPIRED"
    assert stale["status"] == "STALE_NEEDS_REVIEW"
    assert stale["days_overdue"] > 0

    # Missing reviewed_at is also stale (never silently fresh).
    missing_review = copy.deepcopy(ledger["industries"]["通信"])
    missing_review.pop("reviewed_at")
    stale2 = supply.compute_countdown(missing_review, AS_OF, default, 90)
    assert stale2["status"] == "STALE_NEEDS_REVIEW"
    assert stale2["stale_reason"] == "REVIEWED_AT_MISSING"

    # Missing balance quarter -> UNKNOWN, never fabricated.
    no_balance = copy.deepcopy(ledger["industries"]["通信"])
    no_balance["balance_quarter"] = None
    unknown = supply.compute_countdown(no_balance, AS_OF, default, 90)
    assert unknown["status"] == "UNKNOWN"
    assert unknown["reason"] == "BALANCE_QUARTER_MISSING_OR_INVALID"


# ---------------------------------------------------------------------------
# 2. Anchor event adapters
# ---------------------------------------------------------------------------


def test_manual_anchor_adapter_pit_and_interface() -> None:
    adapter = supply.ManualAnchorLedgerAdapter(ANCHOR_CONFIG_PATH)
    result = adapter.load_anchor_events(AS_OF, "END_OF_DAY")
    assert result["adapter_mode"] == "MANUAL_LEDGER_PENDING_IDEA002"
    assert result["idea002_upgrade_ready"] is True
    assert result["conclude_alone_allowed"] is False
    active_ids = {e["event_id"] for e in result["events"]}
    assert active_ids == {
        "ANCHOR-NVDA-CAPEX-2026-11",
        "ANCHOR-PCB-PRICE-2026-11",
        "ANCHOR-MEMORY-CAPEX-2026-12",
        "ANCHOR-CHEM-EXPANSION-2026-11",
    }
    excluded = {e["event_id"]: e["reason"] for e in result["excluded"]}
    assert excluded["ANCHOR-SAME-DAY-DATE-2026-12-15"] == "SAME_DAY_DATE_AMBIGUOUS"
    assert excluded["ANCHOR-FUTURE-2026-12-20"] == "FUTURE_FIRST_PUBLIC"
    assert excluded["ANCHOR-CLOUD-CUT-2026-12"] == "FUTURE_FIRST_PUBLIC"
    for event in result["events"]:
        for field in supply.ANCHOR_EVENT_FIELDS:
            assert field in event
        assert event["conclude_alone_allowed"] is False
        assert event["pit_status"] == "PIT_OK"

    # On 2026-12-19, events published on 2026-12-18 become visible.
    later = adapter.load_anchor_events("2026-12-19", "END_OF_DAY")
    later_ids = {e["event_id"] for e in later["events"]}
    assert "ANCHOR-CLOUD-CUT-2026-12" in later_ids
    assert "ANCHOR-SAME-DAY-DATE-2026-12-15" in later_ids
    assert "ANCHOR-FUTURE-2026-12-20" not in later_ids


def test_idea002_adapter_event_set_contract() -> None:
    adapter = supply.Idea002EventSetAdapter(event_set_data=make_idea002_event_set())
    result = adapter.load_anchor_events(AS_OF, "END_OF_DAY")
    assert result["adapter_mode"] == "IDEA002_EVENT_SET"
    assert result["idea002_upgrade_ready"] is True
    assert result["conclude_alone_allowed"] is False
    assert result["source_schema"] == "idea.event-set@0.1"
    assert result["summary"]["mapped"] == 3
    assert result["summary"]["active"] == 2
    assert result["summary"]["withdrawn"] == 1
    assert result["summary"]["excluded"] == 4
    excluded_reasons = {e["event_id"]: e["reason"] for e in result["excluded"]}
    assert excluded_reasons["EV-FUTURE"] == "FUTURE_FIRST_PUBLIC"
    assert excluded_reasons["EV-SAME-DAY-DEC15"] == "SAME_DAY_DATE_AMBIGUOUS"
    assert excluded_reasons["EV-REPRINT-ONLY"] == "EXACT_REPRINT_NOT_INDEPENDENT"
    assert excluded_reasons["EV-REJ"] == "PIT_BLOCKED"

    # EV-E01: 5 reports incl. 2 reprints + 2 revisions -> exactly one anchor.
    e01 = [e for e in result["events"] if e["event_id"] == "EV-E01"]
    assert len(e01) == 1
    ev = e01[0]
    assert ev["selected_revision"] == 5
    assert ev["change_type"] == "WITHDRAWAL"
    assert ev["is_active"] is False
    assert ev["report_count"] == 5
    assert ev["reprint_count"] == 2
    assert ev["independent_artifact_count"] == 1
    assert ev["reprints_not_counted_as_independent"] is True
    for event in result["events"]:
        assert event["conclude_alone_allowed"] is False
        assert event["source_schema"] == "idea.event-set@0.1"
        assert event["pit_status"] == "PIT_OK"


def test_idea002_adapter_date_same_day_and_substantive_revision() -> None:
    adapter = supply.Idea002EventSetAdapter(event_set_data=make_idea002_event_set())

    # as_of 2026-01-05: EV-E05 has DATE precision on the same day -> PIT_BLOCKED.
    day1 = adapter.load_anchor_events("2026-01-05", "END_OF_DAY")
    excluded1 = {e["event_id"]: e["reason"] for e in day1["excluded"]}
    assert excluded1["EV-E05"] == "SAME_DAY_DATE_AMBIGUOUS"
    ids1 = {e["event_id"] for e in day1["events"]}
    assert "EV-E05" not in ids1
    # TIMESTAMP 09:00 is allowed with END_OF_DAY cutoff.
    assert "EV-E06-1" in ids1

    # DATE_STRICT cutoff at 00:00 excludes same-day timestamps too.
    strict = adapter.load_anchor_events("2026-01-05", "DATE_STRICT")
    assert strict["summary"]["active"] == 0

    # as_of 2026-01-06 END_OF_DAY: EV-E01 selects correction revision 4.
    day2 = adapter.load_anchor_events("2026-01-06", "END_OF_DAY")
    e01 = next(e for e in day2["events"] if e["event_id"] == "EV-E01")
    assert e01["selected_revision"] == 4
    assert e01["change_type"] == "SUBSTANTIVE_REVISION"
    assert e01["first_public_at"] == "2026-01-06T18:00:00+08:00"
    assert "更正" in e01["summary"]

    # DATE_STRICT on 2026-01-06 only sees revision 1 (ORIGINAL).
    day2_strict = adapter.load_anchor_events("2026-01-06", "DATE_STRICT")
    e01_strict = next(e for e in day2_strict["events"] if e["event_id"] == "EV-E01")
    assert e01_strict["selected_revision"] == 1
    assert e01_strict["change_type"] == "ORIGINAL"


def test_idea002_adapter_exact_reprint_not_double_counted() -> None:
    data = {
        "schema_version": "idea.event-set@0.1",
        "cutoff_at": "2026-12-15T23:59:59+08:00",
        "rejected_events": [],
        "events": [
            {
                "event_id": "EV-SYN",
                "event_key": "SYN",
                "subject_refs": ["600000"],
                "theme_refs": [],
                "action": "OTHER",
                "status": "ACTIVE",
                "pit_status": "PIT_OK",
                "first_public_at": "2026-12-01T09:00:00+08:00",
                "first_public_precision": "TIMESTAMP",
                "current_revision": 3,
                "report_count": 3,
                "reprint_count": 1,
                "revision_count": 1,
                "independent_artifact_count": 1,
                "reprint_doc_ids": ["D-R"],
                "rating": {
                    "scope": {"value": "INDUSTRY"},
                    "persistence": {"value": "SINGLE"},
                    "path_evidence": {"value": "PLAUSIBLE_PATH_ONLY"},
                    "novelty": {"value": "NEW"},
                },
                "versions": [
                    {
                        "revision": 1,
                        "doc_id": "D1",
                        "source_id": "S1",
                        "source_kind": "OFFICIAL_ANNOUNCEMENT",
                        "change_type": "ORIGINAL",
                        "title": "original",
                        "occurred_at": None,
                        "first_public_at": "2026-12-01T09:00:00+08:00",
                        "first_public_precision": "TIMESTAMP",
                        "pit_status": "PIT_OK",
                    },
                    {
                        "revision": 2,
                        "doc_id": "D-R",
                        "source_id": "S1",
                        "source_kind": "OFFICIAL_ANNOUNCEMENT",
                        "change_type": "EXACT_REPRINT",
                        "title": "reprint",
                        "occurred_at": None,
                        "first_public_at": "2026-12-02T09:00:00+08:00",
                        "first_public_precision": "TIMESTAMP",
                        "pit_status": "PIT_OK",
                    },
                    {
                        "revision": 3,
                        "doc_id": "D2",
                        "source_id": "S1",
                        "source_kind": "OFFICIAL_ANNOUNCEMENT",
                        "change_type": "SUBSTANTIVE_REVISION",
                        "title": "revised",
                        "occurred_at": None,
                        "first_public_at": "2026-12-03T09:00:00+08:00",
                        "first_public_precision": "TIMESTAMP",
                        "pit_status": "PIT_OK",
                    },
                ],
            },
            {
                "event_id": "EV-REPRINT-ONLY",
                "event_key": "REP",
                "subject_refs": ["600001"],
                "theme_refs": [],
                "action": "OTHER",
                "status": "ACTIVE",
                "pit_status": "PIT_OK",
                "first_public_at": "2026-12-02T09:00:00+08:00",
                "first_public_precision": "TIMESTAMP",
                "current_revision": 1,
                "report_count": 1,
                "reprint_count": 1,
                "revision_count": 0,
                "independent_artifact_count": 0,
                "reprint_doc_ids": ["D-R2"],
                "rating": {},
                "versions": [
                    {
                        "revision": 1,
                        "doc_id": "D-R2",
                        "source_id": "S2",
                        "source_kind": "MEDIA_REPRINT",
                        "change_type": "EXACT_REPRINT",
                        "title": "reprint only",
                        "occurred_at": None,
                        "first_public_at": "2026-12-02T09:00:00+08:00",
                        "first_public_precision": "TIMESTAMP",
                        "pit_status": "PIT_OK",
                    }
                ],
            },
        ],
    }
    adapter = supply.Idea002EventSetAdapter(event_set_data=data)
    result = adapter.load_anchor_events(AS_OF, "END_OF_DAY")
    assert result["summary"]["mapped"] == 1
    ev = result["events"][0]
    assert ev["event_id"] == "EV-SYN"
    assert ev["selected_revision"] == 3
    assert ev["change_type"] == "SUBSTANTIVE_REVISION"
    assert ev["skipped_exact_reprint_versions"] == 1
    assert ev["exact_reprint_versions_not_counted"] == 1
    assert ev["reprints_not_counted_as_independent"] is True
    excluded = {e["event_id"]: e["reason"] for e in result["excluded"]}
    assert excluded["EV-REPRINT-ONLY"] == "EXACT_REPRINT_NOT_INDEPENDENT"


def test_get_adapter_switch_to_idea002(tmp_path: Path) -> None:
    cfg = load_json(ANCHOR_CONFIG_PATH)
    event_path = tmp_path / "event_set.json"
    event_path.write_text(
        json.dumps(make_idea002_event_set(), ensure_ascii=False),
        encoding="utf-8",
    )
    adapter = supply.get_adapter(
        cfg,
        source_override="IDEA002_EVENT_SET",
        event_set_path=event_path,
        industry_map={},
    )
    assert isinstance(adapter, supply.Idea002EventSetAdapter)
    result = adapter.load_anchor_events(AS_OF, "END_OF_DAY")
    assert result["summary"]["mapped"] == 3

    manual = supply.get_adapter(cfg, source_override="MANUAL_LEDGER")
    assert isinstance(manual, supply.ManualAnchorLedgerAdapter)
    assert len(manual.load_anchor_events(AS_OF)["events"]) == 4


# ---------------------------------------------------------------------------
# 3. IDEA-001 PIT financial hard proxy
# ---------------------------------------------------------------------------


def test_financial_proxy_template_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "financial_store.sqlite"
    _make_financial_db(db_path)
    proxies = _financial_proxies()
    selector = {
        "stocks": {
            "600001": {"template": "non_financial"},
            "600002": {"template": "non_financial"},
            "600003": {"template": "bank"},
            "600004": {"template": "bank"},
        }
    }
    result = supply.load_financial_proxy(
        db_path, proxies, AS_OF, periods=4, stock_selector=selector
    )
    assert result["as_of_date"] == AS_OF
    assert set(result["industries"]) == {"通信", "银行"}
    fin = result["industries"]["通信"]
    assert fin["template"] == "non_financial"
    assert set(fin["metrics"]) == {
        "gross_margin",
        "contract_liabilities_yoy",
        "capex_yoy",
        "inventory_yoy",
    }
    assert fin["periods"] == ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    assert fin["template_isolation"]["applied"] is True
    assert "net_interest_margin" not in fin["metrics"]
    comm = result["industries"]["通信"]
    assert comm["metrics"]["gross_margin"]["latest"] == pytest.approx(34.0)
    assert comm["metrics"]["gross_margin"]["trend"] == "UP"
    assert comm["metrics"]["gross_margin"]["valid_stocks_latest"] == 2
    inventory_yoy = comm["metrics"]["inventory_yoy"]["latest"]
    assert inventory_yoy is not None and 0 < inventory_yoy < 0.15

    bank = result["industries"]["银行"]
    assert bank["template"] == "bank"
    assert set(bank["metrics"]) == {"net_interest_margin", "npl_ratio", "provision_coverage"}
    assert bank["template_isolation"]["applied"] is True
    assert "gross_margin" not in bank["metrics"]
    assert "contract_liabilities_yoy" not in bank["metrics"]
    # One 2026-09-30 NIM fact is missing; it stays absent instead of becoming 0.
    assert bank["metrics"]["net_interest_margin"]["valid_stocks_latest"] == 1
    assert bank["metrics"]["net_interest_margin"]["latest"] == pytest.approx(1.94)
    assert bank["metrics"]["provision_coverage"]["latest"] == pytest.approx(214.0)
    assert bank["metrics"]["provision_coverage"]["account"] == "provision_coverage_ratio"


def test_financial_proxy_strict_pit_notice_date(tmp_path: Path) -> None:
    db_path = tmp_path / "strict_pit.sqlite"
    _make_strict_pit_db(db_path)
    proxies = {
        "sectors": [
            {
                "industry": "通信",
                "front": [{"code": f"60001{i}"} for i in range(1, 5)],
                "tail": [],
            }
        ]
    }

    def comm_gm_n(as_of: str) -> int:
        result = supply.load_financial_proxy(db_path, proxies, as_of, periods=4)
        fin = result["industries"]["通信"]
        entry = next(
            s for s in fin["metrics"]["gross_margin"]["series"] if s["period"] == "2026-09-30"
        )
        count: int = entry["n"]
        return count

    # Strict notice_date < as_of_date excludes same-day and future filings.
    assert comm_gm_n("2026-10-30") == 2
    assert comm_gm_n("2026-10-31") == 3
    assert comm_gm_n("2026-11-01") == 4


# ---------------------------------------------------------------------------
# 4. Evidence conflict
# ---------------------------------------------------------------------------


def _nonfin_proxy(
    gm_delta: float | None,
    inv_yoy: float | None,
    cl_yoy: float | None,
) -> dict[str, Any]:
    return {
        "template": "non_financial",
        "metrics": {
            "gross_margin": {"delta": gm_delta, "latest": 30.0, "prev": 31.0},
            "inventory_yoy": {"latest": inv_yoy},
            "contract_liabilities_yoy": {"latest": cl_yoy},
        },
    }


def _bank_proxy(
    nim_delta: float | None,
    npl_delta: float | None,
    prov_delta: float | None,
) -> dict[str, Any]:
    return {
        "template": "bank",
        "metrics": {
            "net_interest_margin": {"delta": nim_delta},
            "npl_ratio": {"delta": npl_delta},
            "provision_coverage": {"delta": prov_delta},
        },
    }


def test_evidence_conflict_positive_and_negative() -> None:
    shortage = {"supply_stage": "SHORTAGE"}

    # Positive: SHORTAGE but gross margin down + inventory high.
    res = supply.check_evidence_conflict(shortage, _nonfin_proxy(-1.0, 0.2, 0.1))
    assert res["status"] == "EVIDENCE_CONFLICT_WARN"
    assert "GROSS_MARGIN_DOWN_AND_INVENTORY_HIGH" in res["reasons"]

    # Positive: SHORTAGE but gross margin down + contract liabilities down.
    res2 = supply.check_evidence_conflict(shortage, _nonfin_proxy(-1.0, 0.05, -0.1))
    assert res2["status"] == "EVIDENCE_CONFLICT_WARN"
    assert "GROSS_MARGIN_DOWN_AND_CONTRACT_LIABILITIES_DOWN" in res2["reasons"]

    # Negative: margin up + inventory high -> no conflict.
    res3 = supply.check_evidence_conflict(shortage, _nonfin_proxy(1.0, 0.2, 0.1))
    assert res3["status"] == "NO_CONFLICT"

    # Non-SHORTAGE cards never trigger the SHORTAGE conflict rule.
    res4 = supply.check_evidence_conflict(
        {"supply_stage": "APPROACHING_BALANCE"}, _nonfin_proxy(-1.0, 0.2, -0.1)
    )
    assert res4["status"] == "NO_CONFLICT"
    assert res4["rule"] == "ONLY_FOR_SHORTAGE"

    # Bank positive: NPL up + provision down.
    res5 = supply.check_evidence_conflict(shortage, _bank_proxy(-0.05, 0.05, -5.0))
    assert res5["status"] == "EVIDENCE_CONFLICT_WARN"
    assert "BANK_NPL_UP_AND_PROVISION_OR_NIM_DETERIORATION" in res5["reasons"]

    # Bank negative: NPL down, provision up, NIM up.
    res6 = supply.check_evidence_conflict(shortage, _bank_proxy(0.01, -0.01, 2.0))
    assert res6["status"] == "NO_CONFLICT"

    # Missing data -> INSUFFICIENT_DATA, never fabricated.
    res7 = supply.check_evidence_conflict(shortage, _nonfin_proxy(None, None, None))
    assert res7["status"] == "INSUFFICIENT_DATA"


# ---------------------------------------------------------------------------
# 5. Dual-axis resonance and price -> supply red line
# ---------------------------------------------------------------------------


def _price_state(
    scenarios: dict[str, str] | None = None,
    close: float = 110.0,
    ma20: float = 100.0,
    rs20: float = 0.05,
    four: str = "增强",
    top: bool = False,
    tail: bool = False,
) -> dict[str, Any]:
    return {
        "date": "2026-12-14",
        "close": close,
        "ma20": ma20,
        "rs20": rs20,
        "proxy_four_state": four,
        "scenario_states": scenarios or {},
        "top_stagnation": {"triggered": top},
        "tail_ebb": {"tail_ebb_warning": tail},
    }


def _countdown(status: str, mode: str = "MONTHS_BEFORE_BALANCE") -> dict[str, Any]:
    return {
        "status": status,
        "mode": mode,
        "months_to_balance": 6.5 if status == "HOLD_WINDOW" else 2.5,
        "basis_tag": "TEST",
        "reviewed_at": AS_OF,
        "review_ttl_days": 90,
        "review_expires_at": "2027-03-15",
    }


def test_dual_axis_resonance_states() -> None:
    card_tight = {"supply_stage": "SHORTAGE", "supply_stage_label_cn": "供不应求"}
    card_approach = {"supply_stage": "APPROACHING_BALANCE", "supply_stage_label_cn": "接近平衡"}
    card_over = {"supply_stage": "OVERSUPPLY", "supply_stage_label_cn": "供大于求"}
    card_unknown = {"supply_stage": "UNKNOWN", "supply_stage_label_cn": "未知"}
    no_conflict = {"status": "NO_CONFLICT", "reasons": [], "rule": "TEST"}

    # 1) LOGIC_INTACT_PULLBACK
    r1 = supply.evaluate_dual_axis(
        "通信",
        _price_state({"healthy_divergence": "ACTIVE"}),
        card_tight,
        _countdown("HOLD_WINDOW"),
        no_conflict,
        [],
    )
    assert r1["resonance_state"] == "LOGIC_INTACT_PULLBACK"

    # 2) DUAL_AXIS_TOP_CONFIRM
    r2 = supply.evaluate_dual_axis(
        "化工",
        _price_state(
            {"breakdown_ebb": "ACTIVE"}, close=95.0, ma20=100.0, rs20=-0.05, four="减弱", top=True
        ),
        card_approach,
        _countdown("PRE_PRICING_EXIT_WINDOW"),
        no_conflict,
        [],
    )
    assert r2["resonance_state"] == "DUAL_AXIS_TOP_CONFIRM"

    # 3) PRICE_AHEAD_OF_LOGIC_CAUTION
    r3 = supply.evaluate_dual_axis(
        "通信",
        _price_state({"continue_strength": "ACTIVE"}),
        card_over,
        _countdown("HOLD_WINDOW"),
        no_conflict,
        [],
    )
    assert r3["resonance_state"] == "PRICE_AHEAD_OF_LOGIC_CAUTION"
    r3b = supply.evaluate_dual_axis(
        "通信",
        _price_state({"continue_strength": "ACTIVE"}),
        card_unknown,
        _countdown("UNKNOWN"),
        no_conflict,
        [],
    )
    assert r3b["resonance_state"] == "PRICE_AHEAD_OF_LOGIC_CAUTION"

    # 4) SUPPLY_CONFLICT_REVIEW (conflict or bearish anchor)
    r4 = supply.evaluate_dual_axis(
        "通信",
        _price_state({"healthy_divergence": "ACTIVE"}),
        card_tight,
        _countdown("HOLD_WINDOW"),
        {"status": "EVIDENCE_CONFLICT_WARN", "reasons": ["TEST"]},
        [],
    )
    assert r4["resonance_state"] == "SUPPLY_CONFLICT_REVIEW"
    r4b = supply.evaluate_dual_axis(
        "化工",
        _price_state({"healthy_divergence": "ACTIVE"}),
        card_approach,
        _countdown("PRE_PRICING_EXIT_WINDOW"),
        no_conflict,
        [{"event_id": "ANCHOR-X", "transmission_direction": "BEARISH", "is_active": True}],
    )
    assert r4b["resonance_state"] == "SUPPLY_CONFLICT_REVIEW"

    # 5) BALANCED_NEUTRAL_WATCH
    r5 = supply.evaluate_dual_axis(
        "银行",
        _price_state({}, close=95.0, ma20=100.0, rs20=-0.02, four="盘整"),
        card_unknown,
        _countdown("NOT_APPLICABLE_BY_INDICATOR_ONLY", "BY_INDICATOR_ONLY"),
        no_conflict,
        [],
    )
    assert r5["resonance_state"] == "BALANCED_NEUTRAL_WATCH"


def test_never_infer_supply_from_price() -> None:
    card = {
        "supply_stage": "SHORTAGE",
        "supply_stage_label_cn": "供不应求",
        "balance_quarter": "2027-06-30",
    }
    countdown = _countdown("HOLD_WINDOW")
    card_before = copy.deepcopy(card)
    countdown_before = copy.deepcopy(countdown)
    no_conflict = {"status": "NO_CONFLICT", "reasons": []}
    bullish = supply.evaluate_dual_axis(
        "通信",
        _price_state({"continue_strength": "ACTIVE"}, close=120.0, ma20=100.0, rs20=0.10),
        card,
        countdown,
        no_conflict,
        [],
    )
    bearish = supply.evaluate_dual_axis(
        "通信",
        _price_state(
            {"breakdown_ebb": "CONFIRMED"},
            close=80.0,
            ma20=100.0,
            rs20=-0.10,
            four="减弱",
            top=True,
            tail=True,
        ),
        card,
        countdown,
        no_conflict,
        [],
    )
    # Supply axis is identical regardless of price state, and inputs are not mutated.
    assert bullish["supply_axis"] == bearish["supply_axis"]
    assert bullish["supply_card_snapshot"] == card_before
    assert bearish["supply_card_snapshot"] == card_before
    assert card == card_before
    assert countdown == countdown_before
    # Price axis did change.
    assert bullish["price_axis"]["price_strong"] is True
    assert bearish["price_axis"]["price_top_warning"] is True


def test_discipline_hooks_contract() -> None:
    adapter_result = {"adapter_mode": "MANUAL_LEDGER_PENDING_IDEA002"}
    hooks_hold = supply.build_discipline_hooks(
        "通信",
        {"resonance_state": "LOGIC_INTACT_PULLBACK"},
        _countdown("HOLD_WINDOW"),
        {"supply_stage": "SHORTAGE"},
        {"status": "NO_CONFLICT"},
        adapter_result,
    )
    assert hooks_hold["supply_exit_warn"] is False
    assert hooks_hold["supply_warn_reasons"] == []
    assert hooks_hold["adapter_mode"] == "MANUAL_LEDGER_PENDING_IDEA002"
    assert hooks_hold["conclude_alone_allowed"] is False

    hooks_exit = supply.build_discipline_hooks(
        "化工",
        {"resonance_state": "SUPPLY_CONFLICT_REVIEW"},
        _countdown("PRE_PRICING_EXIT_WINDOW"),
        {"supply_stage": "APPROACHING_BALANCE"},
        {"status": "NO_CONFLICT"},
        adapter_result,
    )
    assert hooks_exit["supply_exit_warn"] is True
    assert "COUNTDOWN_PRE_PRICING_EXIT_WINDOW" in hooks_exit["supply_warn_reasons"]
    assert "SUPPLY_STAGE_APPROACHING_BALANCE" in hooks_exit["supply_warn_reasons"]


# ---------------------------------------------------------------------------
# 6. Offline core pipeline and governance
# ---------------------------------------------------------------------------


def test_core_pipeline_zero_network_and_governance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket
    import urllib.request

    def _blocked(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("network access is forbidden in the offline module")

    monkeypatch.setattr(urllib.request, "urlopen", _blocked)
    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)

    db_path = tmp_path / "financial_store.sqlite"
    _make_financial_db(db_path)
    ledger = load_json(LEDGER_PATH)
    default_policy = ledger["default_lead_policy"]
    financial = supply.load_financial_proxy(
        db_path,
        _financial_proxies(),
        AS_OF,
        periods=4,
        stock_selector={
            "stocks": {
                "600001": {"template": "non_financial"},
                "600002": {"template": "non_financial"},
                "600003": {"template": "bank"},
                "600004": {"template": "bank"},
            }
        },
    )
    manual = supply.get_adapter(load_json(ANCHOR_CONFIG_PATH), source_override="MANUAL_LEDGER")
    adapter_result = manual.load_anchor_events(AS_OF, "END_OF_DAY")
    price_state = {
        "scenario_states": {},
        "top_stagnation": {"triggered": False},
        "tail_ebb": {"tail_ebb_warning": False},
    }
    industries: dict[str, dict[str, Any]] = {}
    hooks_by_industry: dict[str, dict[str, Any]] = {}
    for industry, card in ledger["industries"].items():
        countdown = supply.compute_countdown(
            card, AS_OF, default_policy, ledger["default_review_ttl_days"]
        )
        financial_item = financial["industries"].get(
            industry, {"template": "UNKNOWN", "metrics": {}}
        )
        conflict = supply.check_evidence_conflict(card, financial_item, ledger["conflict_rules"])
        anchors = [
            event
            for event in adapter_result["events"]
            if industry in event.get("target_industries", [])
        ]
        resonance = supply.evaluate_dual_axis(
            industry, price_state, card, countdown, conflict, anchors
        )
        hooks = supply.build_discipline_hooks(
            industry,
            resonance,
            countdown,
            card,
            conflict,
            adapter_result,
        )
        industries[industry] = {
            "supply_card": card,
            "countdown": countdown,
            "financial_proxy": financial_item,
            "conflict": conflict,
            "resonance": resonance,
            "discipline_hooks": hooks,
        }
        hooks_by_industry[industry] = hooks
    payload = {
        "schema": "idea006.industry-supply@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "param_status": "V1_CANDIDATE_UNCALIBRATED",
        "as_of_date": AS_OF,
        "industries": industries,
        "discipline_hooks_by_industry": hooks_by_industry,
        "event_anchor_adapter": {
            "configured": adapter_result,
            "governance": adapter_result["governance"],
        },
    }
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert set(industries) == {"通信", "半导体", "化工", "银行"}
    assert set(hooks_by_industry) == {"通信", "半导体", "化工", "银行"}
    for industry, item in industries.items():
        assert {
            "supply_card",
            "countdown",
            "financial_proxy",
            "conflict",
            "resonance",
            "discipline_hooks",
        } <= set(item)
        hook = hooks_by_industry[industry]
        assert hook["conclude_alone_allowed"] is False
        assert hook["human_signed_off"] is False
    assert adapter_result["adapter_mode"] == "MANUAL_LEDGER_PENDING_IDEA002"
    json.dumps(payload, allow_nan=False)


def test_bundled_configs_governance_and_no_auto_signoff() -> None:
    ledger = supply.load_industry_supply_ledger()
    anchors = supply.load_industry_anchor_events()
    assert ledger["status"] == "PROPOSED"
    assert ledger["authority"] is False
    assert ledger["investment_value"] == "UNKNOWN"
    assert ledger["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert ledger["human_signoff"] == "HUMAN_ASSESSMENT_REQUIRED"
    for card in ledger["industries"].values():
        assert card["human_signoff"] == "HUMAN_ASSESSMENT_REQUIRED"
        assert card.get("human_signed_off") is not True
    assert anchors["status"] == "PROPOSED"
    assert anchors["authority"] is False
    assert anchors["investment_value"] == "UNKNOWN"
    assert all(event["conclude_alone_allowed"] is False for event in anchors["events"])
    assert all(
        direction == "UNKNOWN" for direction in anchors["adapter"]["action_direction_map"].values()
    )


# ---------------------------------------------------------------------------
# 7. Hybrid two-channel announcement stream (offline synthetic fixture)
# ---------------------------------------------------------------------------


def _hybrid_adapter() -> supply.HybridAnchorEventAdapter:
    cfg = load_json(ANCHOR_CONFIG_PATH)
    adapter_cfg = cfg["adapter"]
    return supply.HybridAnchorEventAdapter(
        ANCHOR_CONFIG_PATH,
        idea002_event_set_data=make_hybrid_event_set(),
        action_direction_map=adapter_cfg["action_direction_map"],
        industry_map=_industry_map(),
        theme_industry_map=adapter_cfg["theme_industry_map"],
        bypass_industry_labels=adapter_cfg["bypass_industry_labels"],
        pilot_industries=adapter_cfg["pilot_industries"],
        recent_substantive_days=adapter_cfg["recent_substantive_days"],
        substantive_excluded_actions=adapter_cfg["substantive_excluded_actions"],
    )


def test_hybrid_cninfo_mapping_and_bypass() -> None:
    cfg = load_json(ANCHOR_CONFIG_PATH)
    result = _hybrid_adapter().load_anchor_events(AS_OF, "END_OF_DAY")
    a = result["channels"]["IDEA002_CNINFO_REAL_34"]
    assert result["adapter_mode"] == "HYBRID_IDEA002_AND_MANUAL"
    assert a["summary"]["total"] == 15
    assert a["summary"]["excluded"] == 3
    assert a["summary"]["bypass_counts"] == {"汽车(未入4板块供需池)": 1}
    assert set(a["by_industry"]) == {"通信", "半导体", "化工", "银行"}
    assert a["bypass_buckets"]["汽车(未入4板块供需池)"]["total"] == 1
    assert {e["action"] for e in a["events"]} == set(cfg["adapter"]["action_direction_map"])
    assert all(e["mapping_source"] in ("subject_refs", "theme_refs") for e in a["events"])
    auto_events = [e for e in a["events"] if "002048.SZ" in e.get("subject_refs", [])]
    assert auto_events
    assert all(
        e["target_industries"] == [] and e["bypass_industries"] == ["汽车(未入4板块供需池)"]
        for e in auto_events
    )
    assert not any("未映射" in str(e.get("bypass_industries", [])) for e in a["events"])


def test_hybrid_pit_dual_cutoff_no_leak() -> None:
    adapter = _hybrid_adapter()
    nov = adapter.load_anchor_events("2026-11-01", "END_OF_DAY")["channels"][
        "IDEA002_CNINFO_REAL_34"
    ]
    dec = adapter.load_anchor_events("2026-12-15", "END_OF_DAY")["channels"][
        "IDEA002_CNINFO_REAL_34"
    ]
    assert nov["summary"]["total"] == 14
    assert nov["summary"]["excluded"] == 4
    assert dec["summary"]["total"] == 15
    assert dec["summary"]["excluded"] == 3
    cutoff_nov = "2026-11-01T23:59:59.999999+08:00"
    cutoff_dec = "2026-12-15T23:59:59.999999+08:00"
    assert max(e["first_public_at"] for e in nov["events"]) <= cutoff_nov
    assert max(e["first_public_at"] for e in dec["events"]) <= cutoff_dec
    dec_excluded = {e["event_id"]: e for e in dec["excluded"]}
    assert dec_excluded["EV-FUTURE"]["reason"] == "FUTURE_FIRST_PUBLIC"
    assert dec_excluded["EV-SAME-DAY-DATE"]["reason"] == "SAME_DAY_DATE_AMBIGUOUS"
    assert "EV-SAME-DAY-TIMESTAMP" not in dec_excluded
    # TIMESTAMP strict cutoff at 00:00 excludes same-day timestamps and dates.
    strict = adapter.load_anchor_events("2026-12-15", "DATE_STRICT")["channels"][
        "IDEA002_CNINFO_REAL_34"
    ]
    assert strict["summary"]["total"] == 14
    assert strict["summary"]["excluded"] == 4
    assert max(e["first_public_at"] for e in strict["events"]) <= "2026-12-15T00:00:00+08:00"
    strict_excluded = {e["event_id"] for e in strict["excluded"]}
    assert "EV-SAME-DAY-TIMESTAMP" in strict_excluded
    assert "EV-SAME-DAY-DATE" in strict_excluded


def test_hybrid_two_channels_isolated_no_double_count() -> None:
    result = _hybrid_adapter().load_anchor_events(AS_OF, "END_OF_DAY")
    a = result["channels"]["IDEA002_CNINFO_REAL_34"]
    b = result["channels"]["MANUAL_OVERSEAS_INDUSTRY_ANCHOR"]
    assert len(a["events"]) == 15
    assert len(b["events"]) == 4
    assert result["summary"]["total_events"] == 19
    assert result["summary"]["duplicate_event_ids"] == []
    ids_a = {e["event_id"] for e in a["events"]}
    ids_b = {e["event_id"] for e in b["events"]}
    assert ids_a.isdisjoint(ids_b)
    assert all(e["source_channel"] == "IDEA002_CNINFO_REAL_34" for e in a["events"])
    assert all(e["source_channel"] == "MANUAL_OVERSEAS_INDUSTRY_ANCHOR" for e in b["events"])
    assert all(e["seed_label"] == "SEED_EXAMPLE_OVERSEAS_MANUAL" for e in b["events"])
    assert all(e["conclude_alone_allowed"] is False for e in a["events"] + b["events"])
    dirs_b = {e["transmission_direction"] for e in b["events"]}
    assert "BULLISH" in dirs_b and "BEARISH" in dirs_b


def test_hybrid_noise_layers_zero_drop() -> None:
    a = _hybrid_adapter().load_anchor_events(AS_OF, "END_OF_DAY")["channels"][
        "IDEA002_CNINFO_REAL_34"
    ]
    s = a["summary"]
    assert s["total"] == 15
    assert s["substantive"] == 13
    assert s["routine"] == 1
    assert s["unclassified"] == 1
    assert s["substantive"] + s["routine"] + s["unclassified"] == s["total"]
    assert len(a["events"]) == s["total"]
    assert a["noise_layers"]["dropped_events"] == 0
    assert sum(v["count"] for v in s["by_action"].values()) == s["total"]
    for bucket in a["by_industry"].values():
        assert bucket["total"] == bucket["substantive"] + bucket["routine"] + bucket["unclassified"]
        assert len(bucket["recent_substantive"]) <= 12
        for ev in bucket["recent_substantive"]:
            assert ev["action"] not in ("GOVERNANCE_ROUTINE", "OTHER_UNCLASSIFIED")
            assert {"event_id", "date", "subject", "action", "action_label_cn", "title"} <= set(ev)
            assert "2026-10-16" <= ev["date"] <= "2026-12-15"
    assert a["by_industry"]["通信"]["recent_substantive_count"] == 5
    assert a["by_industry"]["半导体"]["recent_substantive_count"] == 3
    assert a["by_industry"]["化工"]["recent_substantive_count"] == 2
    assert a["by_industry"]["银行"]["recent_substantive_count"] == 2


def test_hybrid_no_fabricated_direction() -> None:
    cfg = load_json(ANCHOR_CONFIG_PATH)
    actions = cfg["adapter"]["action_direction_map"]
    assert len(actions) == 12
    assert all(v == "UNKNOWN" for v in actions.values())
    a = _hybrid_adapter().load_anchor_events("2026-12-15", "END_OF_DAY")["channels"][
        "IDEA002_CNINFO_REAL_34"
    ]
    assert all(e["transmission_direction"] in ("UNKNOWN", "NEUTRAL") for e in a["events"])
    assert all(e["direction_status"] == "UNVERIFIED_NO_DIRECTION" for e in a["events"])
    assert all(e["conclude_alone_allowed"] is False for e in a["events"])
    assert all(e["action_label_cn"] for e in a["events"])


def test_hybrid_discipline_hooks_contract() -> None:
    ledger = load_json(LEDGER_PATH)
    default_policy = ledger["default_lead_policy"]
    adapter_result = _hybrid_adapter().load_anchor_events(AS_OF, "END_OF_DAY")
    benign_proxy = {
        "template": "non_financial",
        "metrics": {
            "gross_margin": {"delta": 1.0},
            "inventory_yoy": {"latest": 0.05},
            "contract_liabilities_yoy": {"latest": 0.10},
        },
    }
    price_state = {
        "scenario_states": {},
        "top_stagnation": {"triggered": False},
        "tail_ebb": {"tail_ebb_warning": False},
    }
    hooks: dict[str, dict[str, Any]] = {}
    for industry, card in ledger["industries"].items():
        countdown = supply.compute_countdown(
            card, AS_OF, default_policy, ledger["default_review_ttl_days"]
        )
        conflict = supply.check_evidence_conflict(card, benign_proxy, ledger["conflict_rules"])
        resonance = supply.evaluate_dual_axis(industry, price_state, card, countdown, conflict, [])
        hooks[industry] = supply.build_discipline_hooks(
            industry,
            resonance,
            countdown,
            card,
            conflict,
            adapter_result,
        )
    assert set(hooks) == {"通信", "半导体", "化工", "银行"}
    expected_stage = {
        "通信": "SHORTAGE",
        "半导体": "SHORTAGE",
        "化工": "APPROACHING_BALANCE",
        "银行": "UNKNOWN",
    }
    for industry, hook in hooks.items():
        assert hook["adapter_mode"] == "HYBRID_IDEA002_AND_MANUAL"
        assert hook["conclude_alone_allowed"] is False
        assert hook["supply_stage"] == expected_stage[industry]
        assert hook["human_signed_off"] is False
        assert {
            "supply_exit_warn",
            "supply_warn_reasons",
            "resonance_state",
            "countdown_status",
        } <= set(hook)
    assert hooks["化工"]["supply_exit_warn"] is True
    assert hooks["通信"]["supply_exit_warn"] is False


def test_hybrid_preserves_manual_and_idea002_modes(tmp_path: Path) -> None:
    cfg = load_json(ANCHOR_CONFIG_PATH)
    manual = supply.get_adapter(cfg, source_override="MANUAL_LEDGER")
    assert isinstance(manual, supply.ManualAnchorLedgerAdapter)
    r_manual = manual.load_anchor_events(AS_OF, "END_OF_DAY")
    assert r_manual["adapter_mode"] == "MANUAL_LEDGER_PENDING_IDEA002"
    assert len(r_manual["events"]) == 4

    cfg2 = copy.deepcopy(cfg)
    event_path = tmp_path / "event_set.json"
    event_path.write_text(
        json.dumps(make_idea002_event_set(), ensure_ascii=False),
        encoding="utf-8",
    )
    idea = supply.get_adapter(
        cfg2,
        source_override="IDEA002_EVENT_SET",
        event_set_path=event_path,
    )
    assert isinstance(idea, supply.Idea002EventSetAdapter)
    r_idea = idea.load_anchor_events(AS_OF, "END_OF_DAY")
    assert r_idea["adapter_mode"] == "IDEA002_EVENT_SET"
    assert r_idea["summary"]["mapped"] == 3
