"""Strict unit tests for the IDEA-002 deterministic engine.

The fixture contains **20 synthetic event keys** (E01..E20) and 25 reports.
It deliberately covers:

* an original announcement + two exact reprints + a substantive revision + a
  withdrawal (E01);
* an independent new event that must not be forced into an old theme (E02);
* a future announcement (E03) and a DATE-precision same-day event (E04);
* a DATE-precision event strictly before cutoff (E05);
* two same-key, different-content originals that must not be merged (E06);
* a major conflicting event (E07) and an ordinary conflicting event (E08);
* verified-link and bridge-missing edge targets (E09/E10);
* shared-variable and co-occurrence partners (E11/E12);
* eight ordinary events (E13..E20).

Gold labels are evaluation-only; the organizer never reads them.
"""

from __future__ import annotations

import json
import math
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from trading_system.de.announcements import cninfo_store as store
from trading_system.de.announcements import event_engine as eng
from trading_system.de.announcements.event_engine import (
    BRIDGE_MISSING,
    CHANGE_EXACT_REPRINT,
    CHANGE_ORIGINAL,
    CHANGE_SUBSTANTIVE_REVISION,
    CHANGE_WITHDRAWAL,
    EDGE_CO_OCCURRENCE,
    EDGE_HYPOTHESIZED_CAUSAL,
    EDGE_SHARED_VARIABLE,
    EDGE_VERIFIED_LINK,
    EVENT_STATUS_ACTIVE,
    EVENT_STATUS_WITHDRAWN,
    NOVELTY_NOVEL,
    NOVELTY_PARTIAL,
    NOVELTY_REPEAT,
    PATH_NAMED_VARIABLE,
    PATH_PLAUSIBLE,
    PATH_VERIFIED_BRIDGE,
    PERSISTENCE_INSTITUTIONAL,
    PERSISTENCE_REPEATED,
    PERSISTENCE_SINGLE,
    PIT_BLOCKED,
    PIT_OK,
    PIT_UNKNOWN,
    PRECISION_DATE,
    PRECISION_TIMESTAMP,
    PRECISION_UNKNOWN,
    SCOPE_INDUSTRY,
    SCOPE_MARKET,
    SCOPE_SUBJECT,
    BridgeFact,
    Edge,
    EdgeProposal,
    EventSet,
    RatingInput,
    Report,
    content_hash,
    make_event_key,
    normalize_text,
    organize_events,
    pit_status_for,
    propose_edge,
    rate_event,
)

FULL_CUTOFF = "2026-01-31T23:59:59+08:00"
EARLY_CUTOFF = "2026-01-06T00:00:00+08:00"


def _report(doc_id: str, **overrides: Any) -> Report:
    values: dict[str, Any] = {
        "source_id": f"src-{doc_id}",
        "source_kind": "OFFICIAL_ANNOUNCEMENT",
        "title": f"标题-{doc_id}",
        "body": f"正文-{doc_id}",
        "published_at": "2026-01-05T10:00:00+08:00",
        "published_precision": PRECISION_TIMESTAMP,
    }
    values.update(overrides)
    return Report(doc_id=doc_id, **values)


def build_fixture() -> tuple[list[Report], dict[str, RatingInput], list[EdgeProposal]]:
    """Return (reports, rating_inputs, edge_proposals)."""
    reports = [
        # E01: original + 2 exact reprints + substantive revision + withdrawal
        _report(
            "D01",
            source_id="cninfo-1001",
            title="贵州茅台2025年度权益分派实施公告",
            body="每10股派发现金红利23.882元。",
            published_at="2026-01-05T16:30:00+08:00",
            occurred_at="2026-01-05",
            occurred_precision=PRECISION_DATE,
            subject_refs=("600519",),
            theme_refs=("dividend",),
            action="DIVIDEND",
            links=("https://static.cninfo.com.cn/finalpage/2026-01-05/1001.PDF",),
            event_key="E01",
            gold_event_id="G01",
            gold_reprint_group="RG01",
        ),
        _report(
            "D02",
            source_id="sina-2001",
            source_kind="MEDIA_FLASH",
            title="贵州茅台2025年度权益分派实施公告",
            body="每10股派发现金红利23.882元。",
            published_at="2026-01-05T17:10:00+08:00",
            reprint_of="D01",
            change_type=CHANGE_EXACT_REPRINT,
            event_key="E01",
            gold_event_id="G01",
            gold_reprint_group="RG01",
        ),
        _report(
            "D03",
            source_id="media-3001",
            source_kind="MEDIA_FLASH",
            title="贵州茅台2025年度权益分派实施公告",
            body="每10股派发现金红利23.882元。",
            published_at="2026-01-05T18:00:00+08:00",
            reprint_of="D01",
            change_type=CHANGE_EXACT_REPRINT,
            event_key="E01",
            gold_event_id="G01",
            gold_reprint_group="RG01",
        ),
        _report(
            "D04",
            source_id="cninfo-1002",
            title="贵州茅台2025年度权益分派实施公告（更正）",
            body="更正：每10股派发现金红利23.882元（示例修订）。",
            published_at="2026-01-06T18:00:00+08:00",
            revision_of="D01",
            change_type=CHANGE_SUBSTANTIVE_REVISION,
            event_key="E01",
            gold_event_id="G01",
            gold_reprint_group="RG02",
        ),
        _report(
            "D05",
            source_id="cninfo-1003",
            title="关于撤销权益分派实施公告的公告",
            body="公司决定撤销前述权益分派实施公告。",
            published_at="2026-01-07T09:00:00+08:00",
            revision_of="D04",
            change_type=CHANGE_WITHDRAWAL,
            event_key="E01",
            gold_event_id="G01",
            gold_reprint_group="RG03",
        ),
        # E02: independent new event; no theme refs despite AI wording
        _report(
            "D06",
            source_id="cninfo-1004",
            title="某公司发布算力新品",
            body="公司发布新一代AI算力产品，未披露订单或客户。",
            published_at="2026-01-05T17:00:00+08:00",
            subject_refs=("600000",),
            theme_refs=(),
            action="PRODUCT_LAUNCH",
            event_key="E02",
            gold_event_id="G02",
            gold_reprint_group="RG04",
        ),
        # E03: future announcement (after cutoff)
        _report(
            "D07",
            title="未来公告",
            body="该公告在 cutoff 之后才公开。",
            published_at="2026-02-01T09:00:00+08:00",
            event_key="E03",
            gold_event_id="G03",
            gold_reprint_group="RG05",
        ),
        # E04: DATE precision, same day as full cutoff
        _report(
            "D08",
            title="同日日期精度公告",
            body="只有日期，没有时刻。",
            published_at="2026-01-31",
            published_precision=PRECISION_DATE,
            event_key="E04",
            gold_event_id="G04",
            gold_reprint_group="RG06",
        ),
        # E05: DATE precision strictly before cutoff
        _report(
            "D09",
            title="日期精度政策公告",
            body="只有日期，但严格早于 cutoff。",
            published_at="2026-01-05",
            published_precision=PRECISION_DATE,
            subject_refs=("600001",),
            action="POLICY",
            event_key="E05",
            gold_event_id="G05",
            gold_reprint_group="RG07",
        ),
        # E06: same key, different content, no pointers -> must not merge
        _report(
            "D10",
            title="合同A",
            body="合同A内容：金额1亿元。",
            published_at="2026-01-05T09:00:00+08:00",
            subject_refs=("600002",),
            action="CONTRACT",
            event_key="E06",
            gold_event_id="G06",
            gold_reprint_group="RG08",
        ),
        _report(
            "D11",
            title="合同B",
            body="合同B内容：金额2亿元。",
            published_at="2026-01-05T11:00:00+08:00",
            subject_refs=("600002",),
            action="CONTRACT",
            event_key="E06",
            gold_event_id="G07",
            gold_reprint_group="RG09",
        ),
        # E07: major + evidence conflict -> 009 escalation
        _report(
            "D12",
            title="央行降准",
            body="央行宣布降准0.5个百分点。",
            published_at="2026-01-05T09:30:00+08:00",
            subject_refs=("000001",),
            action="RATE_DECISION",
            event_key="E07",
            gold_event_id="G08",
            gold_reprint_group="RG10",
        ),
        # E08: ordinary + evidence conflict -> no 009 escalation
        _report(
            "D13",
            title="公司诉讼",
            body="公司涉及一起诉讼，金额存在争议。",
            published_at="2026-01-05T10:00:00+08:00",
            subject_refs=("600003",),
            action="LITIGATION",
            event_key="E08",
            gold_event_id="G09",
            gold_reprint_group="RG11",
        ),
        # E09: verified-link target
        _report(
            "D14",
            title="产业政策",
            body="发布产业政策，明确信贷支持。",
            published_at="2026-01-05T10:30:00+08:00",
            subject_refs=("600004",),
            action="POLICY",
            event_key="E09",
            gold_event_id="G10",
            gold_reprint_group="RG12",
        ),
        # E10: bridge-missing causal target
        _report(
            "D15",
            title="资本开支",
            body="公司增加资本开支。",
            published_at="2026-01-05T11:00:00+08:00",
            subject_refs=("600005",),
            action="CAPEX",
            event_key="E10",
            gold_event_id="G11",
            gold_reprint_group="RG13",
        ),
        # E11: shared-variable partner
        _report(
            "D16",
            title="发债",
            body="公司发行债券。",
            published_at="2026-01-05T11:30:00+08:00",
            subject_refs=("600006",),
            action="BOND_ISSUE",
            event_key="E11",
            gold_event_id="G12",
            gold_reprint_group="RG14",
        ),
        # E12: co-occurrence partner
        _report(
            "D17",
            title="业绩预告",
            body="公司发布业绩预告。",
            published_at="2026-01-05T15:00:00+08:00",
            subject_refs=("600007",),
            action="EARNINGS",
            event_key="E12",
            gold_event_id="G13",
            gold_reprint_group="RG15",
        ),
    ]

    # E13..E20: eight ordinary events.
    for offset, key in enumerate(
        ["E13", "E14", "E15", "E16", "E17", "E18", "E19", "E20"], start=18
    ):
        reports.append(
            _report(
                f"D{offset:02d}",
                title=f"普通事件{key}",
                body=f"普通事件{key}的正文。",
                published_at=(
                    f"2026-01-05T{12 + (offset - 18) // 4:02d}:"
                    f"{(offset - 18) % 4 * 10:02d}:00+08:00"
                ),
                subject_refs=(f"6000{offset:02d}",),
                action="OTHER",
                event_key=key,
                gold_event_id=f"G{14 + offset - 18:02d}",
                gold_reprint_group=f"RG{16 + offset - 18:02d}",
            )
        )

    rating_inputs = {
        "E01": RatingInput(
            scope=SCOPE_SUBJECT,
            scope_evidence=("D01",),
            persistence=PERSISTENCE_SINGLE,
            persistence_evidence=("D01",),
            path_evidence=PATH_NAMED_VARIABLE,
            path_evidence_refs=("D01",),
            novelty=NOVELTY_PARTIAL,
            novelty_refs=("D01",),
            heat="HIGH",
            heat_refs=("D01",),
        ),
        "E02": RatingInput(
            scope=SCOPE_SUBJECT,
            scope_evidence=("D06",),
            persistence=PERSISTENCE_SINGLE,
            persistence_evidence=("D06",),
            path_evidence=PATH_NAMED_VARIABLE,
            path_evidence_refs=("D06",),
            novelty=NOVELTY_NOVEL,
            novelty_refs=("D06",),
            independent_new_event=True,
            heat="MEDIUM",
            heat_refs=("D06",),
        ),
        "E05": RatingInput(
            scope=SCOPE_INDUSTRY,
            scope_evidence=("D09",),
            persistence=PERSISTENCE_SINGLE,
            persistence_evidence=("D09",),
            path_evidence=PATH_PLAUSIBLE,
            path_evidence_refs=("D09",),
            novelty=NOVELTY_PARTIAL,
            novelty_refs=("D09",),
        ),
        "E07": RatingInput(
            scope=SCOPE_MARKET,
            scope_evidence=("D12",),
            persistence=PERSISTENCE_INSTITUTIONAL,
            persistence_evidence=("D12",),
            path_evidence=PATH_VERIFIED_BRIDGE,
            path_evidence_refs=("D12",),
            novelty=NOVELTY_REPEAT,
            novelty_refs=("D12",),
            is_major=True,
            major_reason="全市场制度性政策",
            evidence_conflict=True,
            conflict_refs=("D12",),
            heat="HIGH",
            heat_refs=("D12",),
        ),
        "E08": RatingInput(
            scope=SCOPE_SUBJECT,
            scope_evidence=("D13",),
            persistence=PERSISTENCE_SINGLE,
            persistence_evidence=("D13",),
            path_evidence=PATH_PLAUSIBLE,
            path_evidence_refs=("D13",),
            novelty=NOVELTY_REPEAT,
            novelty_refs=("D13",),
            is_major=False,
            evidence_conflict=True,
            conflict_refs=("D13",),
        ),
        "E09": RatingInput(
            scope=SCOPE_INDUSTRY,
            scope_evidence=("D14",),
            persistence=PERSISTENCE_REPEATED,
            persistence_evidence=("D14",),
            path_evidence=PATH_NAMED_VARIABLE,
            path_evidence_refs=("D14",),
            novelty=NOVELTY_PARTIAL,
            novelty_refs=("D14",),
        ),
        "E10": RatingInput(
            scope=SCOPE_SUBJECT,
            scope_evidence=("D15",),
            persistence=PERSISTENCE_SINGLE,
            persistence_evidence=("D15",),
            path_evidence=PATH_PLAUSIBLE,
            path_evidence_refs=("D15",),
            novelty=NOVELTY_PARTIAL,
            novelty_refs=("D15",),
        ),
        "E11": RatingInput(
            scope=SCOPE_INDUSTRY,
            scope_evidence=("D16",),
            persistence=PERSISTENCE_SINGLE,
            persistence_evidence=("D16",),
            path_evidence=PATH_PLAUSIBLE,
            path_evidence_refs=("D16",),
            novelty=NOVELTY_REPEAT,
            novelty_refs=("D16",),
        ),
        "E12": RatingInput(
            scope=SCOPE_SUBJECT,
            scope_evidence=("D17",),
            persistence=PERSISTENCE_SINGLE,
            persistence_evidence=("D17",),
            path_evidence=PATH_PLAUSIBLE,
            path_evidence_refs=("D17",),
            novelty=NOVELTY_PARTIAL,
            novelty_refs=("D17",),
        ),
    }

    edge_proposals = [
        EdgeProposal(
            "E01",
            "E10",
            EDGE_HYPOTHESIZED_CAUSAL,
            economic_variable="分红现金流",
            intermediate_conditions=("现金流改善", "估值重估"),
            bridge_facts=(),
            evidence_refs=("D01",),
        ),
        EdgeProposal(
            "E02",
            "E09",
            EDGE_HYPOTHESIZED_CAUSAL,
            similarity_score=0.99,
        ),
        EdgeProposal(
            "E01",
            "E11",
            EDGE_SHARED_VARIABLE,
            shared_variables=("无风险利率",),
        ),
        EdgeProposal(
            "E05",
            "E07",
            EDGE_CO_OCCURRENCE,
            similarity_score=0.80,
        ),
        EdgeProposal(
            "E07",
            "E09",
            EDGE_VERIFIED_LINK,
            economic_variable="政策利率",
            intermediate_conditions=("信贷成本下降",),
            bridge_facts=(
                BridgeFact("BF1", "政策利率向信贷成本传导", ("D12", "D14"), verified=True),
            ),
            evidence_refs=("D12", "D14"),
        ),
        EdgeProposal(
            "E07",
            "E10",
            EDGE_VERIFIED_LINK,
            economic_variable="政策利率",
            intermediate_conditions=("信贷成本下降",),
            bridge_facts=(BridgeFact("BF2", "未核实的桥接事实", ("D12",), verified=False),),
        ),
    ]

    return reports, rating_inputs, edge_proposals


def run_full() -> EventSet:
    reports, ratings, edges = build_fixture()
    return organize_events(
        reports,
        FULL_CUTOFF,
        rating_inputs=ratings,
        edge_proposals=edges,
    )


def run_early() -> EventSet:
    reports, ratings, edges = build_fixture()
    return organize_events(
        reports,
        EARLY_CUTOFF,
        rating_inputs=ratings,
        edge_proposals=edges,
    )


def edge_between(eventset: EventSet, from_key: str, to_key: str, edge_type: str) -> Edge | None:
    left = eventset.event_by_key(from_key).event_id
    right = eventset.event_by_key(to_key).event_id
    for edge in eventset.edges:
        if edge.edge_type == edge_type and {edge.from_event_id, edge.to_event_id} == {left, right}:
            return edge
    return None


# --------------------------------------------------------------------------- #
# Fixture sanity
# --------------------------------------------------------------------------- #
def test_fixture_has_20_event_keys() -> None:
    reports, _, _ = build_fixture()
    keys = {r.effective_event_key for r in reports}
    assert len(keys) == 20


# --------------------------------------------------------------------------- #
# PIT guards
# --------------------------------------------------------------------------- #
def test_future_event_rejected() -> None:
    es = run_full()
    rejected = {r["event_key"]: r for r in es.rejected_events}
    assert "E03" in rejected
    assert rejected["E03"]["reason"] == "FUTURE_FIRST_PUBLIC"
    assert all(e.event_key != "E03" for e in es.events)


def test_date_precision_same_day_blocked() -> None:
    es = run_full()
    rejected = {r["event_key"]: r for r in es.rejected_events}
    assert "E04" in rejected
    assert rejected["E04"]["reason"] == "SAME_DAY_DATE_AMBIGUOUS"


def test_date_precision_before_cutoff_ok_and_not_midnight() -> None:
    es = run_full()
    event = es.event_by_key("E05")
    assert event.pit_status == PIT_OK
    assert event.first_public_precision == PRECISION_DATE
    assert event.knowledge_interval is not None
    start, end = event.knowledge_interval
    assert start == "2026-01-05T00:00:00+08:00"
    assert end == "2026-01-05T23:59:59.999999+08:00"
    payload = event.to_dict()
    assert "effective_at" not in payload
    assert payload["first_public_at"] == "2026-01-05"


def test_pit_timestamp_boundary() -> None:
    assert (
        pit_status_for("2026-01-31T23:59:59+08:00", PRECISION_TIMESTAMP, FULL_CUTOFF)[0] == PIT_OK
    )
    assert (
        pit_status_for("2026-02-01T00:00:00+08:00", PRECISION_TIMESTAMP, FULL_CUTOFF)[0]
        == PIT_BLOCKED
    )


def test_pit_date_same_day_blocked_direct() -> None:
    assert pit_status_for("2026-01-31", PRECISION_DATE, FULL_CUTOFF)[0] == PIT_BLOCKED
    assert pit_status_for("2026-01-30", PRECISION_DATE, FULL_CUTOFF)[0] == PIT_OK


def test_pit_unknown_precision_is_unknown_not_ok() -> None:
    status, reason = pit_status_for("2026-01-05", PRECISION_UNKNOWN, FULL_CUTOFF)
    assert status == PIT_UNKNOWN
    assert reason == "UNKNOWN_PRECISION"


def test_unknown_precision_event_kept_as_pit_unknown() -> None:
    report = _report(
        "U1",
        published_at="2026-01-05",
        published_precision=PRECISION_UNKNOWN,
        event_key="U1",
    )
    es = organize_events([report], FULL_CUTOFF)
    event = es.event_by_key("U1")
    assert event.pit_status == PIT_UNKNOWN
    assert any(u["field"] == "pit_status" and u["value"] == PIT_UNKNOWN for u in es.unknowns)
    assert any(q.question_type == "PIT_EVIDENCE_INSUFFICIENT" for q in es.open_questions)


# --------------------------------------------------------------------------- #
# Versioning and anti-lookahead
# --------------------------------------------------------------------------- #
def test_substantive_revision_creates_new_version_not_overwrite() -> None:
    es = run_full()
    event = es.event_by_key("E01")
    assert [v.revision for v in event.versions] == [1, 2, 3]
    assert event.versions[0].change_type == CHANGE_ORIGINAL
    assert event.versions[0].title == "贵州茅台2025年度权益分派实施公告"
    assert event.versions[1].change_type == CHANGE_SUBSTANTIVE_REVISION
    assert "更正" in event.versions[1].title
    assert event.versions[2].change_type == CHANGE_WITHDRAWAL
    assert event.current_revision == 3
    assert event.status == EVENT_STATUS_WITHDRAWN
    assert event.revision_count == 2


def test_future_revision_suppressed_at_earlier_cutoff() -> None:
    es = run_early()
    event = es.event_by_key("E01")
    assert [v.revision for v in event.versions] == [1]
    assert event.current_revision == 1
    assert event.status == EVENT_STATUS_ACTIVE
    suppressed = {s["doc_id"]: s["revision"] for s in event.suppressed_future_versions}
    assert suppressed == {"D04": 2, "D05": 3}
    assert set(event.suppressed_future_doc_ids) == {"D04", "D05"}


def test_future_revision_does_not_change_earlier_output() -> None:
    from dataclasses import replace as dc_replace

    reports, ratings, edges = build_fixture()
    first = organize_events(
        reports,
        EARLY_CUTOFF,
        rating_inputs=ratings,
        edge_proposals=edges,
    )
    mutated = [
        dc_replace(r, title="被篡改的标题", body="被篡改的正文")
        if r.doc_id in {"D04", "D05"}
        else r
        for r in reports
    ]
    second = organize_events(
        mutated,
        EARLY_CUTOFF,
        rating_inputs=ratings,
        edge_proposals=edges,
    )
    assert json.dumps(first.to_event_set_dict(), sort_keys=True, ensure_ascii=False) == json.dumps(
        second.to_event_set_dict(), sort_keys=True, ensure_ascii=False
    )


# --------------------------------------------------------------------------- #
# Dedup and reprint families
# --------------------------------------------------------------------------- #
def test_exact_reprints_do_not_increase_independent_evidence() -> None:
    es = run_full()
    event = es.event_by_key("E01")
    assert event.independent_artifact_count == 1
    assert event.report_count == 5
    assert event.reprint_count == 2
    assert set(event.reprint_doc_ids) == {"D02", "D03"}


def test_substantive_revision_not_swallowed_by_dedup() -> None:
    es = run_full()
    event = es.event_by_key("E01")
    assert "D04" not in event.reprint_doc_ids
    assert any(
        v.doc_id == "D04" and v.change_type == CHANGE_SUBSTANTIVE_REVISION for v in event.versions
    )


def test_dedup_metrics() -> None:
    es = run_full()
    metrics = es.dedup_metrics
    assert metrics["dedup_precision"] == 1.0
    assert metrics["dedup_recall"] == 1.0
    assert metrics["wrong_merge_count"] == 0
    assert metrics["merged_pair_count"] == 3
    assert math.isclose(metrics["attention_reduction"], 2 / 23, rel_tol=1e-12)
    assert metrics["report_count"] == 23
    assert metrics["event_count"] == 19


def test_wrong_merge_counted() -> None:
    reports = [
        _report(
            "W1",
            title="同一文本",
            body="同一正文",
            event_key="W",
            gold_event_id="GW1",
            gold_reprint_group="RGW1",
        ),
        _report(
            "W2",
            title="同一文本",
            body="同一正文",
            published_at="2026-01-05T11:00:00+08:00",
            event_key="W",
            gold_event_id="GW2",
            gold_reprint_group="RGW2",
        ),
    ]
    es = organize_events(reports, FULL_CUTOFF)
    metrics = es.dedup_metrics
    assert metrics["wrong_merge_count"] == 1
    assert metrics["wrong_merge_pair_count"] == 1
    assert metrics["dedup_precision"] == 0.0
    assert metrics["dedup_recall"] is None
    assert metrics["dedup_recall_reason"] == "NO_TRUE_DUPLICATES"


def test_same_key_different_content_not_merged() -> None:
    es = run_full()
    e06 = [e for e in es.events if e.event_key == "E06"]
    assert len(e06) == 2
    assert {e.event_id for e in e06} == {"EV-E06-1", "EV-E06-2"}
    assert any(q.question_type == "MERGE_AMBIGUITY" for q in es.open_questions)
    with pytest.raises(KeyError):
        es.event_by_key("E06")


def test_dedup_metrics_unknown_without_gold() -> None:
    reports = [
        _report("N1", title="同一文本", body="同一正文", event_key="N"),
        _report(
            "N2",
            title="同一文本",
            body="同一正文",
            published_at="2026-01-05T11:00:00+08:00",
            event_key="N",
        ),
    ]
    es = organize_events(reports, FULL_CUTOFF)
    metrics = es.dedup_metrics
    assert metrics["dedup_precision"] is None
    assert metrics["dedup_precision_reason"] == "NO_GOLD_LABELS"
    assert metrics["dedup_recall"] is None
    assert metrics["dedup_recall_reason"] == "NO_GOLD_LABELS"


# --------------------------------------------------------------------------- #
# Ratings
# --------------------------------------------------------------------------- #
def test_rating_axes_are_not_probability() -> None:
    es = run_full()
    rating = es.event_by_key("E07").rating.to_dict()
    assert rating["axes_are_not_probabilities"] is True
    assert rating["heat_is_separate_from_impact"] is True
    assert rating["probability"] is None
    assert rating["probability_reason"] == "ORDINAL_AXES_ARE_NOT_PROBABILITIES"
    assert "score" not in rating
    assert "heat" in rating and "scope" in rating
    assert rating["path_evidence"]["ordinal"] == 3
    assert rating["novelty"]["ordinal"] == 0


def test_missing_evidence_downgrades_axis_to_unknown() -> None:
    rating = rate_event(EVENT_STATUS_ACTIVE, (), RatingInput(scope=SCOPE_SUBJECT))
    assert rating.scope.value == "UNKNOWN"
    assert rating.scope.reason == "NO_EVIDENCE_REFS"


def test_independent_new_event_not_forced_into_theme() -> None:
    es = run_full()
    event = es.event_by_key("E02")
    assert event.theme_refs == ()
    assert event.independent_new_event is True
    assert event.rating.novelty.value == NOVELTY_NOVEL
    assert "ai-compute" not in event.theme_refs


# --------------------------------------------------------------------------- #
# Typed edges and escalation
# --------------------------------------------------------------------------- #
def test_all_four_edge_types_present() -> None:
    es = run_full()
    types = {e.edge_type for e in es.edges}
    assert {
        EDGE_HYPOTHESIZED_CAUSAL,
        EDGE_SHARED_VARIABLE,
        EDGE_CO_OCCURRENCE,
        EDGE_VERIFIED_LINK,
    } <= types


def test_text_similarity_cannot_upgrade_edge_type() -> None:
    es = run_full()
    reasons = {
        r["reason"]
        for r in es.edge_rejections
        if r["from_event_ref"] == "E02" and r["to_event_ref"] == "E09"
    }
    assert "TEXT_SIMILARITY_CANNOT_UPGRADE_EDGE_TYPE" in reasons
    e02 = es.event_by_key("E02").event_id
    e09 = es.event_by_key("E09").event_id
    assert not any(
        e.edge_type in {EDGE_HYPOTHESIZED_CAUSAL, EDGE_VERIFIED_LINK}
        and {e.from_event_id, e.to_event_id} == {e02, e09}
        for e in es.edges
    )


def test_causal_requires_economic_variable_and_conditions() -> None:
    decision = propose_edge(EdgeProposal("A", "B", EDGE_HYPOTHESIZED_CAUSAL), {"A", "B"})
    assert not decision.accepted
    assert decision.reason == "CAUSAL_REQUIRES_ECONOMIC_VARIABLE_AND_CONDITIONS"


def test_verified_link_requires_verified_bridge() -> None:
    decision = propose_edge(
        EdgeProposal(
            "A",
            "B",
            EDGE_VERIFIED_LINK,
            economic_variable="x",
            intermediate_conditions=("y",),
            bridge_facts=(BridgeFact("f", "d", ("e",), verified=False),),
        ),
        {"A", "B"},
    )
    assert not decision.accepted
    assert decision.reason == "VERIFIED_LINK_REQUIRES_VERIFIED_BRIDGE_FACT"


def test_shared_variable_requires_variable() -> None:
    decision = propose_edge(EdgeProposal("A", "B", EDGE_SHARED_VARIABLE), {"A", "B"})
    assert not decision.accepted
    assert decision.reason == "SHARED_VARIABLE_REQUIRES_VARIABLE"


def test_bridge_missing_creates_open_question() -> None:
    es = run_full()
    questions = [q for q in es.open_questions if q.question_type == "BRIDGE_FACT_MISSING"]
    assert questions
    edge = edge_between(es, "E01", "E10", EDGE_HYPOTHESIZED_CAUSAL)
    assert edge is not None
    assert edge.bridge_status == BRIDGE_MISSING
    assert any(edge.edge_id in q.related_edge_ids for q in questions)


def test_cooccurrence_never_becomes_causal() -> None:
    reports, ratings, _ = build_fixture()
    es = organize_events(
        reports,
        FULL_CUTOFF,
        rating_inputs=ratings,
        cooccurrence_window_days=1,
    )
    assert es.edges
    assert all(e.edge_type == EDGE_CO_OCCURRENCE for e in es.edges)


def test_withdrawal_downgrades_dependent_edges() -> None:
    es = run_full()
    causal = edge_between(es, "E01", "E10", EDGE_HYPOTHESIZED_CAUSAL)
    shared = edge_between(es, "E01", "E11", EDGE_SHARED_VARIABLE)
    assert causal is not None
    assert shared is not None
    assert causal.status == "SUSPENDED"
    assert causal.status_reason == "DEPENDENCY_WITHDRAWN"
    assert shared.status == "DOWNGRADED"
    assert shared.status_reason == "DEPENDENCY_WITHDRAWN"
    assert any(q.question_type == "DEPENDENCY_WITHDRAWN" for q in es.open_questions)


def test_withdrawal_does_not_affect_earlier_cutoff() -> None:
    es = run_early()
    causal = edge_between(es, "E01", "E10", EDGE_HYPOTHESIZED_CAUSAL)
    shared = edge_between(es, "E01", "E11", EDGE_SHARED_VARIABLE)
    assert causal is not None
    assert shared is not None
    assert causal.status == "ACTIVE"
    assert shared.status == "ACTIVE"
    assert not any(q.question_type == "DEPENDENCY_WITHDRAWN" for q in es.open_questions)


def test_self_edge_rejected() -> None:
    decision = propose_edge(EdgeProposal("A", "A", EDGE_CO_OCCURRENCE), {"A"})
    assert not decision.accepted
    assert decision.reason == "SELF_EDGE"


def test_unknown_event_id_rejected() -> None:
    decision = propose_edge(EdgeProposal("A", "Z", EDGE_CO_OCCURRENCE), {"A"})
    assert not decision.accepted
    assert decision.reason == "UNKNOWN_EVENT_ID"


def test_major_conflict_escalates_to_009() -> None:
    es = run_full()
    event = es.event_by_key("E07")
    assert event.rating.escalation_reason == "EVIDENCE_CONFLICT"
    questions = [
        q
        for q in es.open_questions
        if q.question_type == "ESCALATE_009" and event.event_id in q.related_event_ids
    ]
    assert questions
    assert questions[0].escalate_to == "009"


def test_ordinary_conflict_does_not_escalate() -> None:
    es = run_full()
    event = es.event_by_key("E08")
    assert event.rating.escalation_reason is None
    assert not any(
        q.question_type == "ESCALATE_009" and event.event_id in q.related_event_ids
        for q in es.open_questions
    )


def test_escalation_requires_major() -> None:
    base: dict[str, Any] = dict(
        scope=SCOPE_SUBJECT,
        scope_evidence=("x",),
        persistence=PERSISTENCE_SINGLE,
        persistence_evidence=("x",),
        path_evidence=PATH_PLAUSIBLE,
        path_evidence_refs=("x",),
        novelty=NOVELTY_REPEAT,
        novelty_refs=("x",),
        complexity=True,
        uncertainty=True,
        evidence_conflict=True,
    )
    not_major = rate_event(EVENT_STATUS_ACTIVE, (), RatingInput(is_major=False, **base))
    assert not_major.escalation_reason is None
    major = rate_event(EVENT_STATUS_ACTIVE, (), RatingInput(is_major=True, **base))
    assert major.escalation_reason == "COMPLEXITY+HIGH_UNCERTAINTY+EVIDENCE_CONFLICT"


# --------------------------------------------------------------------------- #
# Protocol and determinism
# --------------------------------------------------------------------------- #
def test_event_set_protocol_fields() -> None:
    payload = run_full().to_event_set_dict()
    assert payload["schema_version"] == "idea.event-set@0.1"
    assert payload["status"] == "PROPOSED"
    assert payload["authority"] is False
    assert payload["investment_value"] == "UNKNOWN"
    assert payload["owner"] == "RESEARCH_CANDIDATE"
    assert payload["rating_semantics"] == "ORDINAL_AXES_NOT_PROBABILITY"
    assert payload["edge_upgrade_policy"] == "TEXT_SIMILARITY_NEVER_UPGRADES_EDGE_TYPE"
    assert "generated_at" not in payload


def test_open_question_protocol_fields() -> None:
    es = run_full()
    assert es.open_questions
    for payload in es.to_open_question_dicts():
        assert payload["schema_version"] == "idea.open-question@0.1"
        assert payload["status"] == "PROPOSED"
        assert payload["authority"] is False
        assert payload["investment_value"] == "UNKNOWN"


def test_json_serializable() -> None:
    es = run_full()
    json.dumps(es.to_event_set_dict(), ensure_ascii=False)
    json.dumps(es.to_open_question_dicts(), ensure_ascii=False)


def test_deterministic_repeat_run() -> None:
    first = run_full().to_event_set_dict()
    second = run_full().to_event_set_dict()
    assert json.dumps(first, sort_keys=True, ensure_ascii=False) == json.dumps(
        second, sort_keys=True, ensure_ascii=False
    )


def test_generated_at_optional() -> None:
    reports, ratings, edges = build_fixture()
    es = organize_events(
        reports,
        FULL_CUTOFF,
        rating_inputs=ratings,
        edge_proposals=edges,
        generated_at="2026-01-31T23:59:59+08:00",
    )
    assert es.to_event_set_dict()["generated_at"] == "2026-01-31T23:59:59+08:00"


def test_20_synthetic_event_keys_all_represented() -> None:
    reports, ratings, edges = build_fixture()
    keys = {r.effective_event_key for r in reports}
    es = organize_events(
        reports,
        FULL_CUTOFF,
        rating_inputs=ratings,
        edge_proposals=edges,
    )
    represented = {e.event_key for e in es.events} | {r["event_key"] for r in es.rejected_events}
    assert keys <= represented
    assert len(keys) == 20


def test_empty_input() -> None:
    es = organize_events([], FULL_CUTOFF)
    assert es.events == ()
    assert es.edges == ()
    assert es.dedup_metrics["dedup_precision"] is None
    assert es.dedup_metrics["dedup_precision_reason"] == "NO_GOLD_LABELS"


def test_duplicate_doc_id_rejected() -> None:
    reports = [_report("X1"), _report("X1")]
    with pytest.raises(ValueError):
        organize_events(reports, FULL_CUTOFF)


def test_invalid_precision_rejected() -> None:
    with pytest.raises(ValueError):
        _report("X1", published_precision="SECOND")


def test_open_question_ids_unique() -> None:
    es = run_full()
    ids = [q.question_id for q in es.open_questions]
    assert len(ids) == len(set(ids))


def test_normalize_and_hash() -> None:
    assert normalize_text("<b>  A \n B </b>") == "A B"
    assert content_hash("<b>标题</b>", "正文  一") == content_hash("标题", "正文 一")


def test_make_event_key_deterministic_and_subject_sensitive() -> None:
    a = make_event_key(("600519",), "DIVIDEND", "2026-01-05", PRECISION_DATE)
    b = make_event_key(("600519",), "DIVIDEND", "2026-01-05", PRECISION_DATE)
    c = make_event_key(("600000",), "DIVIDEND", "2026-01-05", PRECISION_DATE)
    assert a == b
    assert a != c


def test_timestamp_without_time_component_is_not_midnight() -> None:
    status, reason = pit_status_for("2026-01-05", PRECISION_TIMESTAMP, FULL_CUTOFF)
    assert status == PIT_UNKNOWN
    assert reason == "TIMESTAMP_WITHOUT_TIME_COMPONENT"


def test_withdrawal_with_reprint_pointer_is_not_swallowed() -> None:
    reports = [
        _report(
            "B1",
            title="原始公告",
            body="原始公告正文。",
            published_at="2026-01-05T09:00:00+08:00",
            event_key="B",
        ),
        _report(
            "B2",
            title="撤回公告",
            body="撤回公告正文。",
            published_at="2026-01-05T10:00:00+08:00",
            reprint_of="B1",
            revision_of="B1",
            change_type=CHANGE_WITHDRAWAL,
            event_key="B",
        ),
    ]
    es = organize_events(reports, FULL_CUTOFF)
    event = es.event_by_key("B")
    assert [v.change_type for v in event.versions] == [
        CHANGE_ORIGINAL,
        CHANGE_WITHDRAWAL,
    ]
    assert event.status == EVENT_STATUS_WITHDRAWN
    assert event.reprint_count == 0


# --------------------------------------------------------------------------- #
# IDEA-002 Milestone 2: CNINFO announcement store & adapter (zero-network)
# --------------------------------------------------------------------------- #
_CONFIG_DIR = Path(store.__file__).resolve().parent / "configs"
UNIVERSE_PATH = _CONFIG_DIR / "pilot_universe_34.json"
RULES_PATH = _CONFIG_DIR / "cninfo_rules.json"


def _ts_ms(iso_str: str) -> int:
    from datetime import datetime

    return int(datetime.fromisoformat(iso_str).timestamp() * 1000)


def test_load_universe_has_34_unique_stocks() -> None:
    stocks = store.load_universe(UNIVERSE_PATH)
    assert len(stocks) == 34
    assert len({s.code for s in stocks}) == 34
    by_code = {s.code: s for s in stocks}
    assert by_code["002594.SZ"].cninfo_column == "szse"
    assert by_code["600036.SH"].cninfo_column == "sse"


def test_bundled_default_loaders_read_package_configs() -> None:
    stocks = store.load_pilot_universe_34()
    assert stocks == store.load_universe(UNIVERSE_PATH)
    assert store.load_pilot_universe_34(UNIVERSE_PATH) == stocks
    rules = store.load_cninfo_rules()
    assert rules == store.load_rules(RULES_PATH)
    assert store.load_cninfo_rules(RULES_PATH) == rules


def test_load_rules_and_classify_titles() -> None:
    rules = store.load_rules(RULES_PATH)
    act, tier, cflag = store.classify_title("比亚迪：2026年第三季度报告", rules)
    assert act == "EARNINGS_REPORT"
    assert tier == store.TIER_SUBSTANTIVE
    assert cflag == store.CHANGE_FLAG_NONE

    act2, tier2, cflag2 = store.classify_title("关于更正2026年半年度业绩预告的补充公告", rules)
    assert act2 == "EARNINGS_FORECAST"
    assert tier2 == store.TIER_SUBSTANTIVE
    assert cflag2 == store.CHANGE_FLAG_REVISION

    act3, tier3, cflag3 = store.classify_title("关于终止筹划重大资产重组事项的公告", rules)
    assert act3 == "MA_RESTRUCTURING"
    assert tier3 == store.TIER_SUBSTANTIVE
    assert cflag3 == store.CHANGE_FLAG_WITHDRAWAL

    act4, tier4, cflag4 = store.classify_title("第八届董事会第十五次会议决议公告", rules)
    assert act4 == "GOVERNANCE_ROUTINE"
    assert tier4 == store.TIER_ROUTINE
    assert cflag4 == store.CHANGE_FLAG_NONE

    act5, tier5, cflag5 = store.classify_title("关于某全新前沿技术合作备忘录", rules)
    assert act5 == "OTHER_UNCLASSIFIED"
    assert tier5 == store.TIER_UNCLASSIFIED
    assert cflag5 == store.CHANGE_FLAG_NONE


def test_parse_cninfo_timestamp_never_invents_midnight_or_now() -> None:
    ms = _ts_ms("2026-10-28T20:15:30+08:00")
    out_ms, iso_s, prec = store.parse_cninfo_timestamp_ms(ms)
    assert out_ms == ms
    assert iso_s == "2026-10-28T20:15:30+08:00"
    assert prec == eng.PRECISION_TIMESTAMP

    for bad in (None, "", 0, -100, "not-a-ts", True, False):
        out_ms, iso_s, prec = store.parse_cninfo_timestamp_ms(bad)
        assert out_ms is None
        assert iso_s is None
        assert prec == eng.PRECISION_UNKNOWN


def test_catalog_sync_and_zero_request_cache(tmp_path: Path) -> None:
    conn = store.connect(tmp_path / "archive.sqlite")
    try:
        calls = 0

        def fake_get(url: str, timeout: float) -> Mapping[str, Any]:
            nonlocal calls
            calls += 1
            assert url == store.CNINFO_CATALOG_URL
            return {
                "stockList": [
                    {"code": "002594", "zwjc": "比亚迪", "orgId": "9900018888"},
                    {"code": "600036", "zwjc": "招商银行", "orgId": "gssh0600036"},
                    {"code": "BAD", "zwjc": "无效", "orgId": "x"},
                ]
            }

        org_map, http1 = store.sync_catalog(conn, fake_get)
        assert http1 == 1
        assert calls == 1
        assert org_map == {"002594": "9900018888", "600036": "gssh0600036"}

        # Repeat without refresh -> 0 HTTP requests
        org_map2, http2 = store.sync_catalog(conn, fake_get)
        assert http2 == 0
        assert calls == 1
        assert org_map2 == org_map
    finally:
        conn.close()


def test_pagination_resume_and_zero_ingestion_drop(tmp_path: Path) -> None:
    rules = store.load_rules(RULES_PATH)
    stock = store.StockEntry("002594.SZ", "比亚迪", "汽车", "ev-battery")
    conn = store.connect(tmp_path / "archive.sqlite")
    try:
        pages_requested: list[int] = []

        def fake_post(url: str, body: bytes, timeout: float) -> Mapping[str, Any]:
            form = urllib.parse.parse_qs(body.decode("utf-8"))
            page = int(form["pageNum"][0])
            pages_requested.append(page)
            assert form["seDate"][0] == "2026-06-17~2026-12-17"
            if page == 1:
                return {
                    "totalAnnouncement": 3,
                    "hasMore": True,
                    "announcements": [
                        {
                            "announcementId": "1001",
                            "secCode": "002594",
                            "secName": "比亚迪",
                            "announcementTitle": "<em>2026年</em>第三季度报告",
                            "announcementTime": _ts_ms("2026-10-30T19:00:00+08:00"),
                            "adjunctUrl": "finalpage/2026-10-30/1001.PDF",
                        },
                        {
                            "announcementId": "1002",
                            "secCode": "002594",
                            "secName": "比亚迪",
                            "announcementTitle": "第八届董事会决议公告",
                            "announcementTime": _ts_ms("2026-10-15T18:00:00+08:00"),
                            "adjunctUrl": "finalpage/2026-10-15/1002.PDF",
                        },
                    ],
                }
            return {
                "totalAnnouncement": 3,
                "hasMore": False,
                "announcements": [
                    {
                        "announcementId": "1003",
                        "secCode": "002594",
                        "secName": "比亚迪",
                        "announcementTitle": "关于2026年11月产销快报的更正公告",
                        "announcementTime": _ts_ms("2026-12-02T17:30:00+08:00"),
                        "adjunctUrl": "finalpage/2026-12-02/1003.PDF",
                    }
                ],
            }

        pol = store.FetchPolicy(delay_s=0.0, jitter_s=0.0, page_size=2, max_pages=5)
        res1 = store.sync_stock_announcements(
            conn,
            stock,
            "9900018888",
            "2026-06-17",
            "2026-12-17",
            rules,
            fake_post,
            policy=pol,
            sleep_fn=lambda _: None,
        )
        assert res1.status == "SUCCESS"
        assert not res1.skipped
        assert res1.pages_fetched == 2
        assert res1.rows_written == 3
        assert res1.http_requests == 2
        assert pages_requested == [1, 2]

        # All 3 rows kept (including routine governance!)
        cnt = conn.execute("SELECT COUNT(*) FROM raw_announcements").fetchone()[0]
        assert cnt == 3

        # Second run skips with 0 HTTP requests
        res2 = store.sync_stock_announcements(
            conn,
            stock,
            "9900018888",
            "2026-06-17",
            "2026-12-17",
            rules,
            fake_post,
            policy=pol,
            sleep_fn=lambda _: None,
        )
        assert res2.skipped is True
        assert res2.http_requests == 0
        assert pages_requested == [1, 2]
    finally:
        conn.close()


def test_truncation_guard_marks_partial_not_success(tmp_path: Path) -> None:
    rules = store.load_rules(RULES_PATH)
    stock = store.StockEntry("002594.SZ", "比亚迪", "汽车", "ev-battery")
    conn = store.connect(tmp_path / "archive.sqlite")
    try:

        def fake_post(url: str, body: bytes, timeout: float) -> Mapping[str, Any]:
            form = urllib.parse.parse_qs(body.decode("utf-8"))
            page = int(form["pageNum"][0])
            return {
                "totalAnnouncement": 10,
                "hasMore": True,
                "announcements": [
                    {
                        "announcementId": f"P{page}",
                        "secCode": "002594",
                        "secName": "比亚迪",
                        "announcementTitle": f"公告{page}",
                        "announcementTime": _ts_ms("2026-10-01T10:00:00+08:00"),
                        "adjunctUrl": f"finalpage/P{page}.PDF",
                    }
                ],
            }

        pol = store.FetchPolicy(delay_s=0.0, jitter_s=0.0, page_size=1, max_pages=2)
        res = store.sync_stock_announcements(
            conn,
            stock,
            "9900018888",
            "2026-06-17",
            "2026-12-17",
            rules,
            fake_post,
            policy=pol,
            sleep_fn=lambda _: None,
        )
        assert res.status == "PARTIAL"
        assert res.pages_fetched == 2
        assert "TRUNCATED_AT_MAX_PAGES" in (res.error_message or "")

        # Because status is PARTIAL, next run does NOT skip!
        res2 = store.sync_stock_announcements(
            conn,
            stock,
            "9900018888",
            "2026-06-17",
            "2026-12-17",
            rules,
            fake_post,
            policy=pol,
            sleep_fn=lambda _: None,
        )
        assert res2.skipped is False
    finally:
        conn.close()


def test_circuit_breaker_preserves_committed_stocks(tmp_path: Path) -> None:
    rules = store.load_rules(RULES_PATH)
    stocks = [
        store.StockEntry("002594.SZ", "比亚迪", "汽车", "ev-battery"),
        store.StockEntry("600036.SH", "招商银行", "银行", "dividend-lowvol"),
        store.StockEntry("002371.SZ", "北方华创", "半导体", "semiconductor"),
        store.StockEntry("300308.SZ", "中际旭创", "通信", "ai-compute"),
    ]
    org_map = {
        "002594": "org1",
        "600036": "org2",
        "002371": "org3",
        "300308": "org4",
    }
    conn = store.connect(tmp_path / "archive.sqlite")
    try:

        def fake_post(url: str, body: bytes, timeout: float) -> Mapping[str, Any]:
            form = urllib.parse.parse_qs(body.decode("utf-8"))
            stock_param = form["stock"][0]
            if stock_param.startswith("002594"):
                return {
                    "totalAnnouncement": 1,
                    "hasMore": False,
                    "announcements": [
                        {
                            "announcementId": "OK-1",
                            "secCode": "002594",
                            "secName": "比亚迪",
                            "announcementTitle": "2026年10月产销快报",
                            "announcementTime": _ts_ms("2026-11-01T18:00:00+08:00"),
                            "adjunctUrl": "finalpage/ok1.PDF",
                        }
                    ],
                }
            raise RuntimeError("HTTP 503 upstream overloaded")

        pol = store.FetchPolicy(
            delay_s=0.0,
            jitter_s=0.0,
            max_retries=1,
            backoff_s=(0.0,),
            max_consecutive_failures=2,
        )
        with pytest.raises(store.SyncAborted):
            store.sync_universe(
                conn,
                stocks,
                org_map,
                "2026-06-17",
                "2026-12-17",
                rules,
                fake_post,
                policy=pol,
                sleep_fn=lambda _: None,
            )

        # First stock stayed committed; 4th stock was never attempted
        cnt = conn.execute("SELECT COUNT(*) FROM raw_announcements").fetchone()[0]
        assert cnt == 1
        ledgers = {
            r["std_code"]: r["status"]
            for r in conn.execute("SELECT std_code, status FROM sync_ledger").fetchall()
        }
        assert ledgers["002594.SZ"] == "SUCCESS"
        assert ledgers["600036.SH"] == "FAILED"
        assert ledgers["002371.SZ"] == "FAILED"
        assert "300308.SZ" not in ledgers
    finally:
        conn.close()


def test_end_to_end_adapter_pit_anti_lookahead_and_manual_events(tmp_path: Path) -> None:
    rules = store.load_rules(RULES_PATH)
    stock = store.StockEntry("002594.SZ", "比亚迪", "汽车", "ev-battery")
    conn = store.connect(tmp_path / "archive.sqlite")
    try:
        rows = [
            store.normalize_cninfo_row(
                {
                    "announcementId": "A1",
                    "secCode": "002594",
                    "secName": "比亚迪",
                    "announcementTitle": "2026年第三季度报告",
                    "announcementTime": _ts_ms("2026-10-28T20:00:00+08:00"),
                    "adjunctUrl": "finalpage/A1.PDF",
                },
                stock,
                rules,
                acquired_at="2026-12-17T11:00:00+08:00",
            ),
            store.normalize_cninfo_row(
                {
                    "announcementId": "A2",
                    "secCode": "002594",
                    "secName": "比亚迪",
                    "announcementTitle": "2026年11月产销快报",
                    "announcementTime": _ts_ms("2026-12-01T19:00:00+08:00"),
                    "adjunctUrl": "finalpage/A2.PDF",
                },
                stock,
                rules,
                acquired_at="2026-12-17T11:00:00+08:00",
            ),
            # Missing timestamp -> PRECISION_UNKNOWN, never invented
            store.normalize_cninfo_row(
                {
                    "announcementId": "A3",
                    "secCode": "002594",
                    "secName": "比亚迪",
                    "announcementTitle": "无时间戳异常样本",
                    "announcementTime": None,
                    "adjunctUrl": "",
                },
                stock,
                rules,
                acquired_at="2026-12-17T11:00:00+08:00",
            ),
        ]
        with conn:
            store._upsert_announcements(conn, [r for r in rows if r is not None])

        # Manual official policy record: DATE on early cutoff day -> PIT_BLOCKED
        store.upsert_manual_event(
            conn,
            doc_id="policy-tariff-001",
            source_id="OFFICIAL_POLICY",
            source_kind="OFFICIAL_POLICY",
            title="示例政策原件（日期精度）",
            body="用于测试手动政策台账与 DATE 同日拦截。",
            published_at="2026-11-15",
            published_precision=eng.PRECISION_DATE,
            subject_refs=("002594.SZ",),
            theme_refs=("macro-policy",),
            action="POLICY_TARIFF",
            storyline_id="SL-TARIFF-WAR",
        )

        reports = store.build_reports_from_store(conn, {"002594.SZ": stock})
        assert len(reports) == 4

        es_full = eng.organize_events(reports, "2026-12-17T23:59:59+08:00")
        assert len(es_full.events) == 4
        assert len(es_full.rejected_events) == 0
        # Missing timestamp item stays PIT_UNKNOWN, never PIT_OK
        a3 = es_full.event_by_key("CNINFO-A3")
        assert a3.pit_status == eng.PIT_UNKNOWN
        # Without human rating input, all 4 impact axes stay UNKNOWN
        a1 = es_full.event_by_key("CNINFO-A1")
        assert a1.rating.scope.value == eng.SCOPE_UNKNOWN
        assert a1.rating.persistence.value == eng.PERSISTENCE_UNKNOWN
        assert a1.rating.path_evidence.value == eng.PATH_UNKNOWN
        assert a1.rating.novelty.value == eng.NOVELTY_UNKNOWN

        # Early cutoff at 2026-11-15T12:00:00+08:00:
        # - A2 (2026-12-01) -> FUTURE_FIRST_PUBLIC (rejected)
        # - policy-tariff-001 (DATE 2026-11-15) -> SAME_DAY_DATE_AMBIGUOUS (rejected)
        es_early = eng.organize_events(reports, "2026-11-15T12:00:00+08:00")
        rejected_reasons = {r["event_key"]: r["reason"] for r in es_early.rejected_events}
        assert rejected_reasons["CNINFO-A2"] == "FUTURE_FIRST_PUBLIC"
        assert "SAME_DAY_DATE_AMBIGUOUS" in rejected_reasons.values()
        visible_keys = {e.event_key for e in es_early.events}
        assert "CNINFO-A1" in visible_keys
        assert "CNINFO-A2" not in visible_keys

        # Summary check
        summary = store.summarize_archive(conn, [stock])
        assert summary["total_announcements"] == 3
        assert summary["manual_event_count"] == 1
        assert summary["missing_pdf_url_count"] == 1
    finally:
        conn.close()
