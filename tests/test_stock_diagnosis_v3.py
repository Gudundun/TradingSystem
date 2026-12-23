"""Unit tests for V3: IDEA-010 policy scenarios, IDEA-002 M3 macro storyline adapter,
IDEA-006 user event anchors, diag_v3.0 engine integration, index layer_statuses and
multi-version calibration summary.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from trading_system.market_radar import (
    ActorConstraint,
    ClaimBasis,
    Direction,
    EconomicClaim,
    ExecutionGate,
    Exposure,
    GateAssessment,
    GateType,
    OfficialRef,
    PolicyState,
    PolicyVersion,
    Precision,
    build_policy_scenarios,
    evaluate_macro_policy_context,
    load_macro_storylines_from_sqlite,
    load_macro_storylines_from_workbench,
    load_user_policy_anchors,
)
from trading_system.stock_diagnosis import (
    ENGINE_VERSION,
    SCHEMA_VERSION,
    DiagnosisHistoryStore,
    DiagnosisInputBundle,
    build_version_calibration_summary,
    run_stock_diagnosis,
)


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
def _next_weekday_day(current: date) -> date:
    current += timedelta(days=1)
    while current.weekday() >= 5:
        current += timedelta(days=1)
    return current


def _breakout_bars(start: str = "2026-10-07", box_days: int = 55) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    current = date.fromisoformat(start)
    while current.weekday() >= 5:
        current += timedelta(days=1)
    for index in range(box_days):
        close = 10.0 + (0.05 if index % 2 == 0 else -0.05)
        bars.append(
            {
                "trade_date": current.isoformat(),
                "open": 10.0,
                "high": 10.15,
                "low": 9.85,
                "close": close,
                "volume": 1000.0,
                "amount": 10_000_000.0,
            }
        )
        current = _next_weekday_day(current)
    bars.append(
        {
            "trade_date": current.isoformat(),
            "open": 10.2,
            "high": 10.9,
            "low": 10.15,
            "close": 10.8,
            "volume": 4000.0,
            "amount": 43_200_000.0,
        }
    )
    return bars


def _layer(report: dict[str, Any], layer_id: str) -> dict[str, Any]:
    for layer in report["layers"]:
        if layer["layer_id"] == layer_id:
            return dict(layer)
    raise AssertionError(f"layer {layer_id} missing")


_MACRO_SCHEMA_SQL = """
CREATE TABLE official_docs (
    doc_id TEXT PRIMARY KEY,
    source_system TEXT NOT NULL,
    evidence_tier TEXT NOT NULL,
    agency_or_issuer TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    document_number TEXT NOT NULL,
    title TEXT NOT NULL,
    abstract TEXT,
    publication_date TEXT,
    publication_precision TEXT NOT NULL,
    effective_on TEXT,
    html_url TEXT,
    pdf_url TEXT,
    body_fetch_status TEXT,
    body_char_count INTEGER,
    body_truncated_note TEXT,
    content_sha256 TEXT,
    raw_json TEXT
);
CREATE TABLE storylines (
    storyline_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    regime_stage TEXT NOT NULL,
    summary_zh TEXT NOT NULL,
    hypotheses_json TEXT NOT NULL,
    falsifiers_json TEXT NOT NULL,
    a_share_check_json TEXT NOT NULL
);
CREATE TABLE storyline_events (
    storyline_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    evidence_tier TEXT NOT NULL,
    event_date TEXT NOT NULL,
    role_in_storyline TEXT NOT NULL,
    note_zh TEXT NOT NULL
);
CREATE TABLE entity_screening_results (
    screening_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    target_name_zh TEXT NOT NULL,
    target_category TEXT NOT NULL,
    stock_code TEXT,
    patterns_json TEXT NOT NULL,
    matched INTEGER NOT NULL,
    match_count INTEGER NOT NULL,
    matched_terms_json TEXT NOT NULL,
    excerpts_json TEXT NOT NULL,
    screened_at TEXT NOT NULL
);
CREATE TABLE sync_ledger (
    task_key TEXT PRIMARY KEY,
    source_system TEXT NOT NULL,
    status TEXT NOT NULL,
    rows_written INTEGER NOT NULL
);
"""

_STORYLINE_ID = "SL-US-TELECOM-EXPORT-CONTROL-2026"

_DOCS: tuple[dict[str, Any], ...] = (
    {
        "doc_id": "fr::2026-26009",
        "source_system": "FEDERAL_REGISTER",
        "evidence_tier": "L1_OFFICIAL_FEDERAL_REGISTER",
        "agency_or_issuer": "Commerce Department; Industry and Security Bureau",
        "doc_type": "Rule",
        "document_number": "2026-26009",
        "title": "Additions and Revisions to the Entity List",
        "abstract": "BIS Entity List final rule",
        "publication_date": "2026-12-20",
        "publication_precision": "DATE",
        "effective_on": "2026-12-18",
        "html_url": "https://www.federalregister.gov/d/2026-26009",
        "pdf_url": None,
        "body_fetch_status": "FETCHED_FULL",
        "body_char_count": 46875,
        "body_truncated_note": None,
        "content_sha256": "sha-fr-26009",
        "raw_json": json.dumps({"document_number": "2026-26009"}),
        "event_date": "2026-12-20",
        "role_in_storyline": "核心核验公报",
    },
    {
        "doc_id": "sec::0001046179::0001046179-26-000878",
        "source_system": "SEC_EDGAR",
        "evidence_tier": "L1_OFFICIAL_SEC_EDGAR",
        "agency_or_issuer": "TSM",
        "doc_type": "6-K",
        "document_number": "0001046179-26-000878",
        "title": "TSM 6-K",
        "abstract": "SEC filing",
        "publication_date": "2026-12-16T23:17:24.000Z",
        "publication_precision": "TIMESTAMP",
        "effective_on": "2026-12-17",
        "html_url": "https://www.sec.gov/Archives/edgar/data/1046179/x.htm",
        "pdf_url": None,
        "body_fetch_status": "NOT_REQUESTED",
        "body_char_count": None,
        "body_truncated_note": None,
        "content_sha256": "sha-sec-878",
        "raw_json": json.dumps({"acceptanceDateTime": "2026-12-16T23:17:24.000Z"}),
        "event_date": "2026-12-17",
        "role_in_storyline": "海外算力风向标法定披露",
    },
    {
        "doc_id": "clue::us-congress-s6088-2026-12-21",
        "source_system": "LEGISLATIVE_CLUE",
        "evidence_tier": "L2_LEGISLATIVE_CLUE_PENDING_RULE",
        "agency_or_issuer": "US Congress",
        "doc_type": "LEGISLATIVE_CLUE",
        "document_number": "S.6088",
        "title": "US Congress export control modernization bill",
        "abstract": "Pending enacting rule",
        "publication_date": "2026-12-21",
        "publication_precision": "DATE",
        "effective_on": None,
        "html_url": None,
        "pdf_url": None,
        "body_fetch_status": "NOT_REQUESTED",
        "body_char_count": None,
        "body_truncated_note": None,
        "content_sha256": "sha-clue-6088",
        "raw_json": json.dumps({"pending_enacting_rule": True}),
        "event_date": "2026-12-21",
        "role_in_storyline": "L2 立法线索",
    },
    {
        "doc_id": "cninfo::1225725517",
        "source_system": "CNINFO_LINKED",
        "evidence_tier": "L3_A_SHARE_ANNOUNCEMENT_CHECK",
        "agency_or_issuer": "客户观察股公告",
        "doc_type": "ANNOUNCEMENT",
        "document_number": "1225725517",
        "title": "关于外汇套期保值业务的公告",
        "abstract": "CNINFO announcement",
        "publication_date": "2026-12-22",
        "publication_precision": "TIMESTAMP",
        "effective_on": None,
        "html_url": "https://static.cninfo.com.cn/finalpage/2026-12-22/1225725517.PDF",
        "pdf_url": None,
        "body_fetch_status": "NOT_REQUESTED",
        "body_char_count": None,
        "body_truncated_note": None,
        "content_sha256": "sha-cninfo-1225725517",
        "raw_json": json.dumps(
            {
                "announcement_id": "1225725517",
                "first_public_at": "2026-12-22T00:00:00+08:00",
                "title": "关于外汇套期保值业务的公告",
            },
            ensure_ascii=False,
        ),
        "event_date": "2026-12-22",
        "role_in_storyline": "公司侧公告核验",
    },
)

_ANCHOR_EVENTS: list[dict[str, Any]] = [
    {
        "event_id": "USER-ANCHOR-US-TELECOM-SANCTION-2026-12-22",
        "source_schema": "industry.anchor-event@0.1",
        "seed_label": "USER_MANUAL_REAL_EVENT",
        "occurred_at": "2026-12-22",
        "first_public_at": "2026-12-22",
        "time_precision": "DATE",
        "pit_status": "COMPUTED_AT_RUNTIME",
        "scope": "INDUSTRY",
        "persistence": "INSTITUTIONAL",
        "path_clarity": "PLAUSIBLE_PATH_ONLY",
        "novelty": "NEW",
        "change_type": "ORIGINAL",
        "anchor_entity": "US_TELECOM_SANCTION_BILL",
        "target_industries": ["通信"],
        "transmission_direction": "BEARISH",
        "source_family": "GEOPOLITICAL_SANCTION_POLICY",
        "summary": "用户盘后录入：美国通过相关制裁法案，通信板块利空齐发暴跌。",
        "conclude_alone_allowed": False,
    }
]


def _seed_macro_sqlite(db_path: Path) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        con.executescript(_MACRO_SCHEMA_SQL)
        for doc in _DOCS:
            con.execute(
                """
                INSERT INTO official_docs (
                    doc_id, source_system, evidence_tier, agency_or_issuer, doc_type,
                    document_number, title, abstract, publication_date, publication_precision,
                    effective_on, html_url, pdf_url, body_fetch_status, body_char_count,
                    body_truncated_note, content_sha256, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc["doc_id"],
                    doc["source_system"],
                    doc["evidence_tier"],
                    doc["agency_or_issuer"],
                    doc["doc_type"],
                    doc["document_number"],
                    doc["title"],
                    doc["abstract"],
                    doc["publication_date"],
                    doc["publication_precision"],
                    doc["effective_on"],
                    doc["html_url"],
                    doc["pdf_url"],
                    doc["body_fetch_status"],
                    doc["body_char_count"],
                    doc["body_truncated_note"],
                    doc["content_sha256"],
                    doc["raw_json"],
                ),
            )
        hypotheses = [
            {
                "hypothesis_id": "H1-EXPORT-COMPLIANCE-HEADWIND",
                "branch_zh": "负面冲击分支：出口受阻与合规成本抬升",
                "mapped_subjects": ["002384.SZ", "300308.SZ"],
                "necessary_conditions": ["BIS/FCC 刊登明确执行细则"],
                "current_evidence_status_zh": "尚未在正式规则中证实",
            }
        ]
        a_share_check = [
            {
                "code": "002384.SZ",
                "name": "东山精密",
                "industry": "通信/电子",
                "in_2026_26009_official_list": False,
                "objective_note_zh": "仅扫公告标题，不构成无风险证明。",
            }
        ]
        con.execute(
            """
            INSERT INTO storylines (
                storyline_id, title, category, regime_stage, summary_zh,
                hypotheses_json, falsifiers_json, a_share_check_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _STORYLINE_ID,
                "美国涉华出口管制现代化法案与光通信/AI 硬件制裁持续事件线",
                "EXPORT_CONTROL_GEOPOLITICAL_CHAIN",
                "ESCALATING_PENDING_IMPLEMENTING_RULES",
                "截至 2026-12-22 官方公报未点名光通信/PCB 主体，L2 立法线索待执行细则。",
                json.dumps(hypotheses, ensure_ascii=False),
                json.dumps(
                    ["若 S.6088 执行细则豁免常规光模块则负面假设证伪。"], ensure_ascii=False
                ),
                json.dumps(a_share_check, ensure_ascii=False),
            ),
        )
        for doc in _DOCS:
            con.execute(
                """
                INSERT INTO storyline_events (
                    storyline_id, doc_id, evidence_tier, event_date,
                    role_in_storyline, note_zh
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    _STORYLINE_ID,
                    doc["doc_id"],
                    doc["evidence_tier"],
                    doc["event_date"],
                    doc["role_in_storyline"],
                    "测试事件",
                ),
            )
        con.execute(
            """
            INSERT INTO entity_screening_results (
                screening_id, doc_id, target_id, target_name_zh, target_category,
                stock_code, patterns_json, matched, match_count,
                matched_terms_json, excerpts_json, screened_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "fr::2026-26009::dongshan_precision",
                "fr::2026-26009",
                "dongshan_precision",
                "东山精密（含 Multek / 索尔思光电）",
                "A_SHARE_WATCHLIST",
                "002384.SZ",
                json.dumps(["Dongshan\\s+Precision", "东山精密"]),
                0,
                0,
                "[]",
                "[]",
                "2026-12-22T22:51:24+08:00",
            ),
        )
        con.execute(
            "INSERT INTO sync_ledger (task_key, source_system, status, rows_written) "
            "VALUES (?, ?, ?, ?)",
            ("fr::list::bis::2026-10-01::2026-12-22", "FEDERAL_REGISTER", "SUCCESS", 23),
        )
        con.commit()
    finally:
        con.close()
    wal = Path(str(db_path) + "-wal")
    if wal.exists():
        wal.unlink()


# --------------------------------------------------------------------------- #
# 1. policy_scenarios.py core regressions (IDEA-010 deterministic engine)
# --------------------------------------------------------------------------- #
def _base_ref(published_at: date, *, ref_id: str = "ref-1") -> OfficialRef:
    return OfficialRef(
        ref_id=ref_id,
        source_id="FEDERAL_REGISTER",
        locator="https://www.federalregister.gov/d/2026-26009",
        published_at=published_at,
        precision=Precision.DATE,
        sha256="abc123",
    )


def test_policy_scenarios_missing_authority_evidence_vetoes_inevitability() -> None:
    ref = _base_ref(date(2026, 12, 1))
    gate = ExecutionGate(
        gate_id="GATE_AUTHORITY",
        gate_type=GateType.AUTHORITY,
        assessment=GateAssessment.VERIFIED_POWER,
        required=True,
        policy_domain="EXPORT_CONTROL",
        actor_refs=(),
        evidence=(),
    )
    version = PolicyVersion(
        version_id="V1",
        policy_id="P1",
        jurisdiction="US",
        policy_domain="EXPORT_CONTROL",
        state=PolicyState.EFFECTIVE,
        official_ref=ref,
        announced_at=date(2026, 12, 1),
        effective_at=date(2026, 12, 2),
        gates=(gate,),
        asserted_inevitable=True,
    )
    result = build_policy_scenarios([], [version], [], date(2026, 12, 10)).to_dict()
    assert result["status"] == "PROPOSED"
    assert result["authority"] is False
    assert result["investment_value"] == "UNKNOWN"
    policy = result["policies"][0]
    gate_row = policy["implementation_gates"][0]
    assert gate_row["declared_assessment"] == "VERIFIED_POWER"
    assert gate_row["effective_assessment"] == "INSUFFICIENT"
    assert "AUTHORITY_NOT_EVIDENCED" in gate_row["flags"]
    assert policy["implementation_assessment"] == "IMPLEMENTATION_DENIED"
    inevitability = policy["inevitability"]
    assert inevitability["asserted"] is True
    assert inevitability["vetoed"] is True
    assert inevitability["assertion_allowed"] is False
    assert "REQUIRED_GATE_INSUFFICIENT" in inevitability["flags"]


def test_policy_scenarios_date_same_day_is_pit_blocked_and_future_rejected() -> None:
    same_day_version = PolicyVersion(
        version_id="V_SAME_DAY",
        policy_id="P1",
        jurisdiction="US",
        policy_domain="EXPORT_CONTROL",
        state=PolicyState.EFFECTIVE,
        official_ref=_base_ref(date(2026, 12, 22), ref_id="ref-same-day"),
        effective_at=date(2026, 12, 22),
    )
    future_version = PolicyVersion(
        version_id="V_FUTURE",
        policy_id="P1",
        jurisdiction="US",
        policy_domain="EXPORT_CONTROL",
        state=PolicyState.EFFECTIVE,
        official_ref=_base_ref(date(2026, 12, 23), ref_id="ref-future"),
        effective_at=date(2026, 12, 23),
    )
    result = build_policy_scenarios(
        [], [same_day_version, future_version], [], date(2026, 12, 22)
    ).to_dict()
    rejected = {row["version_id"]: row for row in result["pit_rejected_versions"]}
    assert rejected["V_SAME_DAY"]["pit_state"] == "PIT_BLOCKED"
    assert rejected["V_SAME_DAY"]["pit_detail"] == "SAME_DAY_PRECISION_AMBIGUOUS"
    assert rejected["V_FUTURE"]["pit_state"] == "PIT_VIOLATION"
    assert rejected["V_FUTURE"]["pit_detail"] == "AFTER_CUTOFF"
    policy = result["policies"][0]
    assert policy["state_at_cutoff"] == "UNKNOWN"
    assert "NO_USABLE_POLICY_VERSION_AT_CUTOFF" in policy["unknowns"]
    assert policy["state_chain"] == []


def test_policy_scenarios_reject_uncalibrated_claims_and_branches() -> None:
    cutoff = date(2026, 12, 10)
    ref = _base_ref(date(2026, 12, 1))
    actor = ActorConstraint(
        actor_id="A1",
        name="BIS",
        jurisdiction="US",
        party_label="SOME_PARTY",
        authority_domains=("EXPORT_CONTROL",),
        authority_evidence=(ref,),
    )
    gate = ExecutionGate(
        gate_id="GATE_AUTHORITY",
        gate_type=GateType.AUTHORITY,
        assessment=GateAssessment.VERIFIED_POWER,
        required=True,
        policy_domain="EXPORT_CONTROL",
        actor_refs=("A1",),
        evidence=(ref,),
    )
    claims = (
        EconomicClaim(
            claim_id="C_PARTY",
            statement="party label predicts positive",
            direction=Direction.POSITIVE,
            basis=ClaimBasis.PARTY_LABEL,
        ),
        EconomicClaim(
            claim_id="C_EPU",
            statement="epu index implies negative",
            direction=Direction.NEGATIVE,
            basis=ClaimBasis.EPU_INDEX,
        ),
        EconomicClaim(
            claim_id="C_WEIGHT",
            statement="uncalibrated weight is 70% probability",
            direction=Direction.POSITIVE,
            basis=ClaimBasis.UNCALIBRATED_WEIGHT,
        ),
    )
    version = PolicyVersion(
        version_id="V1",
        policy_id="P1",
        jurisdiction="US",
        policy_domain="EXPORT_CONTROL",
        state=PolicyState.IMPLEMENTED,
        official_ref=ref,
        announced_at=date(2026, 12, 1),
        effective_at=date(2026, 12, 2),
        implemented_at=date(2026, 12, 3),
        gates=(gate,),
        branch_weight=Decimal("0.7"),
        epu_index=Decimal("120.5"),
        economic_claims=claims,
    )
    result = build_policy_scenarios([actor], [version], [], cutoff).to_dict()
    policy = result["policies"][0]
    assert policy["state_at_cutoff"] == "IMPLEMENTED"
    assert policy["implementation_assessment"] == "IMPLEMENTATION_OBSERVED"
    rejected = {row["claim_id"]: row for row in policy["rejected_economic_claims"]}
    assert rejected["C_PARTY"]["reason"] == "PARTY_LABEL_NOT_A_PREDICTOR"
    assert rejected["C_EPU"]["reason"] == "EPU_NOT_A_DIRECTION_OR_PROBABILITY"
    assert rejected["C_WEIGHT"]["reason"] == "UNCALIBRATED_WEIGHT_NOT_A_PROBABILITY"
    assert all(row["effective_direction"] is None for row in rejected.values())
    branches = policy["scenario_branches"]
    assert branches
    for branch in branches:
        assert branch["probability"] is None
        assert branch["probability_status"] == "UNCALIBRATED"
        assert branch["weight_used_as_probability"] is False
        assert branch["input_weight"] == "0.7"
    proxies = policy["uncertainty_proxies"]
    assert proxies and proxies[0]["proxy_type"] == "EPU_INDEX"
    assert proxies[0]["use"] == "NOT_A_DIRECTION_OR_PROBABILITY"
    assert proxies[0]["direction"] is None
    assert proxies[0]["implementation_probability"] is None


def test_policy_scenarios_reject_float_and_bool_money() -> None:
    with pytest.raises(ValueError, match="float is not allowed"):
        Exposure(
            exposure_id="E1",
            entity_ref="002384.SZ",
            policy_id="P1",
            affected_amount=cast(Any, 1.5),
        )
    with pytest.raises(ValueError, match="bool is not a valid numeric value"):
        Exposure(
            exposure_id="E2",
            entity_ref="002384.SZ",
            policy_id="P1",
            affected_amount=cast(Any, True),
        )
    exposure = Exposure(
        exposure_id="E3",
        entity_ref="002384.SZ",
        policy_id="P1",
        affected_amount=Decimal("100"),
        total_amount=Decimal("1000"),
    )
    assert exposure.affected_amount == Decimal("100")


# --------------------------------------------------------------------------- #
# 2. macro_storyline.py adapter & PIT counterexamples
# --------------------------------------------------------------------------- #
def test_macro_storyline_sqlite_readonly_loading_and_missing_db(tmp_path: Path) -> None:
    db_path = tmp_path / "macro_storylines.sqlite"
    _seed_macro_sqlite(db_path)
    mtime_before = db_path.stat().st_mtime_ns

    payload = load_macro_storylines_from_sqlite(db_path)
    assert payload["available"] is True
    assert payload["source_kind"] == "SQLITE"
    assert payload["coverage"]["official_doc_count"] == 4
    assert payload["coverage"]["storyline_count"] == 1
    assert payload["coverage"]["storyline_event_count"] == 4
    assert payload["coverage"]["entity_screening_result_count"] == 1
    assert payload["governance"]["status"] == "PROPOSED"
    assert payload["governance"]["authority"] is False
    assert db_path.stat().st_mtime_ns == mtime_before

    missing = load_macro_storylines_from_sqlite(tmp_path / "not_exists.sqlite")
    assert missing["available"] is False
    assert missing["reason"] == "DB_NOT_FOUND"


def test_macro_storyline_cninfo_dirty_timestamp_same_day_blocked(tmp_path: Path) -> None:
    db_path = tmp_path / "macro_storylines.sqlite"
    _seed_macro_sqlite(db_path)
    payload = load_macro_storylines_from_sqlite(db_path)

    context = evaluate_macro_policy_context(payload, "2026-12-22", code="002384", industry="通信")
    assert context["status"] == "PROPOSED"
    assert context["authority"] is False
    assert context["investment_value"] == "UNKNOWN"
    assert context["conclude_alone_allowed"] is False
    assert context["advisory_only"] is True

    notes = context["pit_normalization_notes"]
    assert any("cninfo::1225725517" in note and "降级为 DATE" in note for note in notes)
    docs = {doc["doc_id"]: doc for doc in context["policy_documents"]}
    cninfo = docs["cninfo::1225725517"]
    assert cninfo["normalized_precision"] == "DATE"
    assert cninfo["pit_state"] == "PIT_BLOCKED"
    assert cninfo["pit_detail"] == "SAME_DAY_DATE_AMBIGUOUS"

    next_day = evaluate_macro_policy_context(payload, "2026-12-23", code="002384", industry="通信")
    next_docs = {doc["doc_id"]: doc for doc in next_day["policy_documents"]}
    assert next_docs["cninfo::1225725517"]["pit_state"] == "PIT_OK"
    assert next_docs["cninfo::1225725517"]["pit_detail"] == "BEFORE_CUTOFF_DATE"


def test_macro_storyline_sec_utc_cross_day_converted_to_shanghai(tmp_path: Path) -> None:
    db_path = tmp_path / "macro_storylines.sqlite"
    _seed_macro_sqlite(db_path)
    payload = load_macro_storylines_from_sqlite(db_path)
    sec_id = "sec::0001046179::0001046179-26-000878"

    on_utc_day = evaluate_macro_policy_context(payload, "2026-12-16", code="002384")
    docs_on_utc_day = {doc["doc_id"]: doc for doc in on_utc_day["policy_documents"]}
    sec_on_utc_day = docs_on_utc_day[sec_id]
    assert sec_on_utc_day["normalized_published_at"].startswith("2026-12-17T07:17:24")
    assert sec_on_utc_day["pit_state"] == "PIT_VIOLATION"
    assert sec_on_utc_day["pit_detail"] == "AFTER_CUTOFF"

    on_shanghai_day = evaluate_macro_policy_context(payload, "2026-12-17", code="002384")
    docs_on_shanghai_day = {doc["doc_id"]: doc for doc in on_shanghai_day["policy_documents"]}
    sec_on_shanghai_day = docs_on_shanghai_day[sec_id]
    assert sec_on_shanghai_day["pit_state"] == "PIT_OK"
    assert sec_on_shanghai_day["pit_detail"] == "SAME_DAY_TIMESTAMP_WITHIN_CUTOFF"


def test_macro_storyline_l2_clue_never_enters_l1_execution_gate_evidence(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "macro_storylines.sqlite"
    _seed_macro_sqlite(db_path)
    payload = load_macro_storylines_from_sqlite(db_path)

    context = evaluate_macro_policy_context(payload, "2026-12-22", code="002384", industry="通信")
    storyline = context["storylines"][0]
    pending = storyline["pending_enacting_rules"]
    assert len(pending) == 1
    assert pending[0]["doc_id"] == "clue::us-congress-s6088-2026-12-21"
    assert pending[0]["clue_state"] == "PENDING_ENACTING_RULE"
    assert storyline["has_pending_enacting_rule"] is True
    assert _STORYLINE_ID in context["pending_enacting_rule_storylines"]

    policy = context["policy_scenarios"]["policies"][0]
    gates = {row["gate_id"]: row for row in policy["implementation_gates"]}
    assert gates["GATE_AUTHORITY"]["effective_assessment"] == "INSUFFICIENT"
    assert gates["GATE_AUTHORITY"]["evidence"] == []
    enacting = gates["GATE_ENACTING_RULE"]
    assert enacting["effective_assessment"] == "NEEDS_NEGOTIATION_OR_APPROPRIATION"
    assert enacting["evidence"] == []
    assert "PENDING_ENACTING_RULE" in enacting["note"]
    for gate in policy["implementation_gates"]:
        for evidence in gate["evidence"]:
            assert "clue::" not in str(evidence["ref_id"])
            assert evidence["source_id"] in {"FEDERAL_REGISTER", "SEC_EDGAR"}
    assert policy["implementation_assessment"] == "IMPLEMENTATION_DENIED"
    assert policy["inevitability"]["assertion_allowed"] is False
    assert policy["scenario_branches"]
    assert all(
        branch["probability"] is None and branch["probability_status"] == "UNCALIBRATED"
        for branch in policy["scenario_branches"]
    )

    gaps = context["source_coverage_gaps"]
    assert any("国内部委/央行原件尚未入库" in gap for gap in gaps)
    assert any("L2" in gap and "PENDING_ENACTING_RULE" in gap for gap in gaps)

    exposure = context["target_exposure"]
    assert exposure["matched"] is True
    assert exposure["policy_mapping_active"] is True
    assert exposure["storyline_mapping_hit"] is True
    assert exposure["zero_hit_not_risk_free"] is True
    assert exposure["zero_hit_count"] == 1
    assert exposure["exposure_share"] == "UNKNOWN"
    assert exposure["supply_stage_override"] is False
    assert "未命中" in exposure["zero_hit_note"]
    assert exposure["matched_storylines"][0]["storyline_id"] == _STORYLINE_ID


def test_macro_storyline_user_anchor_strict_pit_same_day_and_next_day(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "macro_storylines.sqlite"
    _seed_macro_sqlite(db_path)
    payload = load_macro_storylines_from_sqlite(db_path)
    anchor_path = tmp_path / "user_anchor_events_2026_12_22.json"
    anchor_path.write_text(
        json.dumps(
            {
                "schema": "idea006.user-anchor-events-overlay@0.1",
                "status": "PROPOSED",
                "authority": False,
                "investment_value": "UNKNOWN",
                "events": _ANCHOR_EVENTS,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    anchors = load_user_policy_anchors(anchor_path)
    assert len(anchors) == 1
    assert anchors[0]["event_id"] == "USER-ANCHOR-US-TELECOM-SANCTION-2026-12-22"

    same_day = evaluate_macro_policy_context(
        payload,
        "2026-12-22",
        code="002384",
        industry="通信",
        extra_anchors=anchors,
    )
    anchors_same_day = same_day["user_policy_anchors"]
    assert anchors_same_day["active_count"] == 0
    assert anchors_same_day["blocked_count"] == 1
    assert anchors_same_day["matched_active_count"] == 0
    assert anchors_same_day["matched_blocked_count"] == 1
    assert anchors_same_day["matched_active_bearish"] is False
    blocked_item = anchors_same_day["anchors"][0]
    assert blocked_item["pit_state"] == "PIT_BLOCKED"
    assert blocked_item["pit_reason"] == "SAME_DAY_DATE_AMBIGUOUS"
    assert blocked_item["active"] is False

    next_day = evaluate_macro_policy_context(
        payload,
        "2026-12-23",
        code="002384",
        industry="通信",
        extra_anchors=anchors,
    )
    anchors_next_day = next_day["user_policy_anchors"]
    assert anchors_next_day["active_count"] == 1
    assert anchors_next_day["blocked_count"] == 0
    assert anchors_next_day["matched_active_count"] == 1
    assert anchors_next_day["matched_active_bearish"] is True
    active_item = anchors_next_day["anchors"][0]
    assert active_item["pit_state"] == "PIT_OK"
    assert active_item["pit_reason"] == "DATE_STRICTLY_BEFORE_CUTOFF_DATE"
    assert active_item["active"] is True
    assert active_item["auto_trim"] is False
    assert active_item["auto_sell"] is False
    assert active_item["supply_stage_override"] is False
    assert active_item["conclude_alone_allowed"] is False
    assert anchors_next_day["auto_trim"] is False
    assert anchors_next_day["auto_sell"] is False
    assert anchors_next_day["supply_stage_override"] is False


def test_macro_storyline_workbench_json_fallback_loader(tmp_path: Path) -> None:
    workbench_path = tmp_path / "macro_storyline_workbench_2026_12_22.json"
    workbench_path.write_text(
        json.dumps(
            {
                "schema": "idea002.macro-storyline-workbench@0.1",
                "generated_at": "2026-12-22T22:54:36+08:00",
                "storyline": {
                    "storyline_id": "SL-WORKBENCH",
                    "title": "工作台快照故事线",
                    "category": "EXPORT_CONTROL_GEOPOLITICAL_CHAIN",
                    "regime_stage": "ESCALATING_PENDING_IMPLEMENTING_RULES",
                    "summary_zh": "工作台 JSON 降级快照。",
                    "hypotheses": [
                        {
                            "hypothesis_id": "H1",
                            "mapped_subjects": ["300308.SZ"],
                            "necessary_conditions": ["细则"],
                        }
                    ],
                    "falsifiers": [],
                    "a_share_check": [],
                },
                "timeline": [
                    {
                        "doc_id": "fr::2026-26009",
                        "evidence_tier": "L1_OFFICIAL_FEDERAL_REGISTER",
                        "event_date": "2026-12-20",
                        "role_in_storyline": "核心核验公报",
                        "title": "Additions and Revisions to the Entity List",
                        "document_number": "2026-26009",
                        "doc_type": "Rule",
                        "agency_or_issuer": "BIS",
                        "body_fetch_status": "FETCHED_FULL",
                        "body_char_count": 100,
                    },
                    {
                        "doc_id": "clue::snapshot",
                        "evidence_tier": "L2_LEGISLATIVE_CLUE_PENDING_RULE",
                        "event_date": "2026-12-21",
                        "role_in_storyline": "L2 线索",
                        "title": "待执行细则线索",
                        "document_number": "S.1",
                        "doc_type": "LEGISLATIVE_CLUE",
                        "agency_or_issuer": "US Congress",
                    },
                ],
                "entity_list_2026_26009_audit": {
                    "document_number": "2026-26009",
                    "publication_date": "2026-12-20",
                    "title": "Additions and Revisions to the Entity List",
                    "screening_table": [
                        {
                            "target_id": "innolight",
                            "target_name_zh": "中际旭创（Innolight）",
                            "target_category": "A_SHARE_OPTICAL_AI",
                            "stock_code": "300308.SZ",
                            "matched": False,
                            "match_count": 0,
                            "matched_terms": [],
                            "excerpts": [],
                        }
                    ],
                },
                "official_source_coverage": {"federal_register_total_docs": 170},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    payload = load_macro_storylines_from_workbench(workbench_path)
    assert payload["available"] is True
    assert payload["source_kind"] == "WORKBENCH_JSON"
    assert payload["coverage"]["official_doc_count"] == 2
    assert payload["coverage"]["storyline_count"] == 1
    assert payload["coverage"]["entity_screening_result_count"] == 1

    context = evaluate_macro_policy_context(payload, "2026-12-22", code="300308", industry="光通信")
    assert context["source_available"] is True
    assert context["source_kind"] == "WORKBENCH_JSON"
    gaps = context["source_coverage_gaps"]
    assert any("工作台 JSON 快照未保留 SEC 原始 UTC 时间戳" in gap for gap in gaps)
    exposure = context["target_exposure"]
    assert exposure["matched"] is True
    assert exposure["zero_hit_rows"][0]["stock_code"] == "300308.SZ"
    assert exposure["zero_hit_not_risk_free"] is True
    assert context["storylines"][0]["has_pending_enacting_rule"] is True


# --------------------------------------------------------------------------- #
# 3. Engine end-to-end diag_v3.0 + store index & calibration summary
# --------------------------------------------------------------------------- #
def test_engine_v3_policy_storyline_and_user_anchor_end_to_end(tmp_path: Path) -> None:
    db_path = tmp_path / "macro_storylines.sqlite"
    _seed_macro_sqlite(db_path)
    storylines_payload = load_macro_storylines_from_sqlite(db_path)
    anchor_path = tmp_path / "user_anchor_events_2026_12_22.json"
    anchor_path.write_text(
        json.dumps({"events": _ANCHOR_EVENTS}, ensure_ascii=False), encoding="utf-8"
    )
    anchors = load_user_policy_anchors(anchor_path)

    bars = _breakout_bars()
    as_of = str(bars[-1]["trade_date"])
    assert as_of == "2026-12-23"

    bundle = DiagnosisInputBundle(
        code="002384",
        canonical="002384.SZ",
        name="东山精密",
        as_of_date=as_of,
        daily_bars=bars,
        quote_snapshot={
            "industry": "通信",
            "pe_ttm": 35.0,
            "pb": 3.5,
            "market_cap": 60_000_000_000.0,
            "turnover_rate": 4.0,
        },
        macro_policy_storylines=storylines_payload,
        user_policy_anchors=anchors,
    )
    report_obj = run_stock_diagnosis(bundle)
    report = report_obj.to_dict()
    assert report["engine_version"] == ENGINE_VERSION == "diag_v3.0"
    assert report["schema"] == SCHEMA_VERSION
    assert report["input_provenance"]["macro_policy_context_provided"] is True
    assert report["input_provenance"]["macro_policy_target_matched"] is True

    l1 = _layer(report, "L1")
    assert "IDEA-002 M3 宏观政策原件与故事线" in l1["theory_basis"]
    assert "IDEA-010 政策三时钟与政治经济情景" in l1["theory_basis"]
    assert l1["metrics"]["policy_scenarios"]["schema"] == "idea.policy-scenarios@0.1"
    assert _STORYLINE_ID in l1["metrics"]["policy_three_clocks"]
    assert l1["metrics"]["macro_storyline_context"]["pending_enacting_rule_storylines"] == [
        _STORYLINE_ID
    ]
    assert l1["metrics"]["macro_storyline_context"]["target_matched"] is True
    assert "L1.policy.storylines" in report["evidence_registry"]
    assert "L1.policy.scenarios" in report["evidence_registry"]
    assert l1["metrics"]["slow_clock_zone"] == "UNKNOWN"

    l3 = _layer(report, "L3")
    exposure = l3["metrics"]["macro_policy_exposure"]
    assert exposure["matched"] is True
    assert exposure["policy_mapping_active"] is True
    assert exposure["zero_hit_not_risk_free"] is True
    assert exposure["zero_hit_count"] == 1
    assert exposure["exposure_share"] == "UNKNOWN"
    assert exposure["supply_stage_override"] is False
    assert any("未命中 ≠ 无风险" in warning for warning in l3["warnings"])
    l3_anchors = l3["metrics"]["user_policy_anchors"]
    assert l3_anchors["matched_active_count"] == 1
    assert l3_anchors["matched_active_bearish"] is True
    assert l3_anchors["auto_trim"] is False
    assert l3_anchors["auto_sell"] is False
    assert l3_anchors["supply_stage_override"] is False
    assert "L3.policy.exposure" in report["evidence_registry"]
    assert "L3.policy.user_anchors" in report["evidence_registry"]

    l6 = _layer(report, "L6")
    assert l6["status"] == "PASS"
    assert l6["metrics"]["bull_setup_count"] >= 1

    l7 = _layer(report, "L7")
    flags = {flag["flag_id"]: flag for flag in l7["metrics"]["policy_advisory_flags"]}
    for flag_id in (
        "MACRO_STORYLINE_PENDING_RULE",
        "MACRO_SCREENING_ZERO_HIT_NOT_RISK_FREE",
        "MACRO_EXPOSURE_UNQUANTIFIED",
        "USER_ANCHOR_SUPPLY_CONFLICT_REVIEW",
    ):
        assert flag_id in flags
        assert flags[flag_id]["advisory_status"] == "ADVISORY_PENDING_HUMAN_SIGNOFF"
        assert flags[flag_id]["auto_trim"] is False
        assert flags[flag_id]["auto_sell"] is False
        assert flags[flag_id]["conclude_alone_allowed"] is False
    assert flags["MACRO_STORYLINE_PENDING_RULE"]["storyline_ids"] == [_STORYLINE_ID]
    assert flags["USER_ANCHOR_SUPPLY_CONFLICT_REVIEW"]["event_ids"] == [
        "USER-ANCHOR-US-TELECOM-SANCTION-2026-12-22"
    ]
    conflicts = {item["conflict_id"]: item for item in report["conflicts"]}
    policy_conflict = conflicts["CONFLICT_L6_L1_POLICY_EXPOSURE_REVIEW"]
    assert policy_conflict["severity"] == "MEDIUM"
    assert set(policy_conflict["layers"]) == {"L6", "L1"}
    for ref in policy_conflict["evidence_refs"]:
        assert ref in report["evidence_registry"]
    assert l7["status"] == "WARN"

    plain_bundle = DiagnosisInputBundle(
        code="002384",
        canonical="002384.SZ",
        name="东山精密",
        as_of_date=as_of,
        daily_bars=bars,
        quote_snapshot={"pe_ttm": 35.0, "pb": 3.5},
    )
    plain = run_stock_diagnosis(plain_bundle).to_dict()
    plain_l1 = _layer(plain, "L1")
    assert "policy_scenarios" not in plain_l1["metrics"]
    assert "L1.policy.storylines" not in plain["evidence_registry"]
    plain_l7 = _layer(plain, "L7")
    assert plain_l7["metrics"]["policy_advisory_flags"] == []
    assert "CONFLICT_L6_L1_POLICY_EXPOSURE_REVIEW" not in {
        item["conflict_id"] for item in plain["conflicts"]
    }

    store = DiagnosisHistoryStore(tmp_path / "history")
    saved = store.save_run(report)
    assert saved["engine_version"] == "diag_v3.0"
    assert saved["layer_statuses"]["L6"] == "PASS"
    assert set(saved["layer_statuses"].keys()) == {"L1", "L2", "L3", "L4", "L5", "L6", "L7"}
    listed = store.list_runs(code="002384", engine_version="diag_v3.0")
    assert len(listed) == 1
    assert listed[0]["layer_statuses"] == saved["layer_statuses"]


def test_build_version_calibration_summary_multiversion() -> None:
    runs: list[dict[str, Any]] = [
        {
            "engine_version": "diag_v1.0",
            "overall_stance": "FAVORABLE_RESEARCH_SETUP",
            "layer_statuses": {
                "L1": "PASS",
                "L2": "PASS",
                "L3": "PASS",
                "L4": "PASS",
                "L5": "PASS",
                "L6": "PASS",
                "L7": "PASS",
            },
            "conflicts": [],
            "backfill": {
                "t5_return": 0.02,
                "t20_return": 0.05,
                "t60_return": 0.10,
                "max_drawdown": -0.03,
                "stop_loss_triggered": False,
            },
        },
        {
            "engine_version": "diag_v2.0",
            "overall_stance": "CONFLICT_OR_RISK_DOMINANT",
            "layer_statuses": {
                "L1": "WARN",
                "L2": "BLOCK",
                "L3": "PASS",
                "L4": "PASS",
                "L5": "PASS",
                "L6": "PASS",
                "L7": "BLOCK",
            },
            "conflicts": [{"conflict_id": "CONFLICT_X", "severity": "HIGH"}],
            "backfill": {
                "t5_return": 0.01,
                "t20_return": -0.02,
                "t60_return": -0.04,
                "max_drawdown": -0.08,
                "stop_loss_triggered": True,
            },
        },
        {
            "engine_version": "diag_v3.0",
            "overall_stance": "CAUTIOUS_WATCH",
            "layers": [
                {"layer_id": "L1", "status": "WARN"},
                {"layer_id": "L2", "status": "PASS"},
                {"layer_id": "L3", "status": "PASS"},
                {"layer_id": "L4", "status": "PASS"},
                {"layer_id": "L5", "status": "PASS"},
                {"layer_id": "L6", "status": "PASS"},
                {"layer_id": "L7", "status": "WARN"},
            ],
            "conflicts": [
                {
                    "conflict_id": "CONFLICT_L6_L1_POLICY_EXPOSURE_REVIEW",
                    "severity": "MEDIUM",
                }
            ],
            "t5_return": 0.01,
            "t20_return": 0.03,
            "t60_return": 0.06,
            "max_drawdown": -0.02,
            "stop_loss_triggered": False,
        },
        {
            "engine_version": "diag_v3.0",
            "overall_stance": "CAUTIOUS_WATCH",
            "layer_statuses": {"L1": "WARN", "L6": "PASS"},
            "backfilled": False,
        },
    ]
    summary = build_version_calibration_summary(runs)
    assert summary["status"] == "PROPOSED"
    assert summary["authority"] is False
    assert summary["investment_value"] == "UNKNOWN"
    assert summary["advisory_only"] is True
    assert summary["auto_threshold_change_allowed"] is False
    assert summary["total_runs"] == 4
    assert summary["backfilled_runs"] == 3
    assert summary["unbackfilled_runs"] == 1

    by_version = summary["by_engine_version"]
    assert set(by_version.keys()) == {"diag_v1.0", "diag_v2.0", "diag_v3.0"}
    assert by_version["diag_v1.0"]["run_count"] == 1
    assert by_version["diag_v1.0"]["avg_t20_return"] == pytest.approx(0.05)
    assert by_version["diag_v1.0"]["stop_loss_trigger_rate"] == pytest.approx(0.0)
    assert by_version["diag_v2.0"]["avg_t20_return"] == pytest.approx(-0.02)
    assert by_version["diag_v2.0"]["avg_t60_return"] == pytest.approx(-0.04)
    assert by_version["diag_v2.0"]["avg_max_drawdown"] == pytest.approx(-0.08)
    assert by_version["diag_v2.0"]["stop_loss_trigger_rate"] == pytest.approx(1.0)
    assert by_version["diag_v3.0"]["run_count"] == 2
    assert by_version["diag_v3.0"]["backfilled_count"] == 1
    assert by_version["diag_v3.0"]["avg_t5_return"] == pytest.approx(0.01)
    assert by_version["diag_v3.0"]["avg_t20_return"] == pytest.approx(0.03)

    by_stance = summary["by_overall_stance"]
    assert set(by_stance.keys()) == {
        "FAVORABLE_RESEARCH_SETUP",
        "CONFLICT_OR_RISK_DOMINANT",
        "CAUTIOUS_WATCH",
    }
    assert by_stance["FAVORABLE_RESEARCH_SETUP"]["avg_t60_return"] == pytest.approx(0.10)

    by_group = summary["by_layer_status_group"]
    assert "ALL" in by_group
    assert by_group["L6=PASS"]["run_count"] == 4
    assert by_group["L6=PASS"]["backfilled_count"] == 3
    assert by_group["L2=BLOCK"]["run_count"] == 1
    assert by_group["L2=BLOCK"]["stop_loss_trigger_rate"] == pytest.approx(1.0)
    assert by_group["L6=PASS_L2=BLOCK"]["run_count"] == 1
    assert by_group["HIGH_CONFLICT"]["run_count"] == 1
    assert by_group["CONFLICT_OR_BLOCK_GROUP"]["run_count"] == 1

    candidates = summary["iteration_candidates"]
    assert candidates
    candidate_keys = {(item["scope"], item["group_key"]) for item in candidates}
    assert ("ENGINE_VERSION", "diag_v2.0") in candidate_keys
    assert ("LAYER_STATUS_GROUP", "L2=BLOCK") in candidate_keys
    assert ("OVERALL_STANCE", "CONFLICT_OR_RISK_DOMINANT") in candidate_keys
    assert ("ENGINE_VERSION", "diag_v1.0") not in candidate_keys
    assert ("ENGINE_VERSION", "diag_v3.0") not in candidate_keys
    for candidate in candidates:
        assert candidate["status"] == "PROPOSED"
        assert candidate["authority"] is False
        assert candidate["auto_apply"] is False
        assert candidate["requires_human_review"] is True
        assert candidate["observed"]["backfilled_count"] >= 1
