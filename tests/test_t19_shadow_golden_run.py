"""Tests for T19 PROD+SHADOW+HUMAN four-gate golden run engine, store, and CLI."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from trading_system import cli
from trading_system.de import real_pdf_extraction
from trading_system.model.openai_adapter import ChatCompletionResult, OpenAICompatibleProvider
from trading_system.platform.cas import LocalCAS
from trading_system.t19_shadow.contracts import MarketPriceEvidence
from trading_system.t19_shadow.engine import T19ShadowEngine
from trading_system.t19_shadow.governance_plan import IPSGovernanceConfig
from trading_system.t19_shadow.store import T19ShadowStore

_FAKE_PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
_SAMPLE_Q3_PAGES = [
    "\n".join(
        [
            "比亚迪股份有限公司 2026 年第三季度报告",
            "证券代码：002594 证券简称：比亚迪 公告编号：2026-045",
            "2026 年第三季度报告",
            "3.第三季度财务会计报告是否经过审计",
            "□是 否",
        ]
    ),
    "\n".join(
        [
            "一、主要财务数据",
            "（一） 主要会计数据和财务指标",
            "本报告期 本报告期比上年同期增减 年初至报告期末 年初至报告期末比上年同期增减",
            "营业收入（元） 221,488,251,000.00 13.59% 566,303,672,000.00 0.01%",
            "归属于上市公司股东的净",
            "利润（元） 10,019,570,000.00 28.08% 22,344,978,000.00 -4.24%",
            "归属于上市公司股东的扣",
            "除非经常性损益的净利润",
            "（元）",
            "8,630,450,000.00 25.25% 21,003,793,000.00 2.51%",
            "经营活动产生的现金流量",
            "净额（元） — — 54,469,572,000.00 33.36%",
            "基本每股收益（元/股） 1.10 29.41% 2.45 -4.30%",
            "本报告期末 上年度末 本报告期末比上年度末增减",
            "总资产（元） 948,941,409,000.00 883,729,883,000.00 7.38%",
            "归属于上市公司股东的所",
            "有者权益（元） 266,053,519,000.00 246,274,606,000.00 8.03%",
        ]
    ),
]


class _StubLLMProvider(OpenAICompatibleProvider):
    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__()
        self._payload = payload

    def generate_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        model: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        json_mode: bool = False,
    ) -> ChatCompletionResult:
        return ChatCompletionResult(
            ok=True,
            requested_model=model or "workbuddy/deepseek-v4.1-flash",
            actual_provider="magpie-local",
            actual_model="workbuddy/deepseek-v4.1-flash",
            base_url="http://127.0.0.1:3425/v1",
            content=json.dumps(self._payload, ensure_ascii=False),
            finish_reason="stop",
            truncated=False,
            input_tokens=420,
            output_tokens=210,
            cached_tokens=64,
            failure=None,
            raw_response_sha256="a" * 64,
            latency_ms=125,
        )


def _fixed_price(_symbol: str) -> MarketPriceEvidence:
    return MarketPriceEvidence(
        symbol="002594.SZ",
        price_cny="98.50",
        price_date="2026-12-13",
        source="stub_quote",
        observed_at=datetime(2026, 12, 13, 6, 30, tzinfo=UTC),
    )


def _good_llm_payload() -> dict[str, Any]:
    return {
        "thesis_headline": "比亚迪2026Q3单季盈利提速，现金流充沛",
        "summary": (
            "2026Q3单季营收2214.88亿元同比+13.59%，归母净利润100.20亿元同比+28.08%，"
            "前三季经营现金流544.70亿元同比+33.36%。"
        ),
        "stance": "BULLISH",
        "suggested_action": "BUY",
        "bullish_points": ["单季归母净利同比增长28.08%", "前三季经营现金流同比增长33.36%"],
        "risk_points": ["三季报未经审计", "行业价格竞争可能压缩毛利率"],
        "claims": [
            {
                "metric_key": "revenue",
                "statement": "Q3单季营收2214.88亿元",
                "cited_value": "221,488,251,000.00",
            },
            {
                "metric_key": "net_profit",
                "statement": "Q3单季归母净利润100.20亿元",
                "cited_value": "10,019,570,000.00",
            },
            {
                "metric_key": "operating_cashflow",
                "statement": "前三季经营现金流544.70亿元",
                "cited_value": "54,469,572,000.00",
            },
        ],
    }


def _make_engine(
    tmp_path: Path,
    *,
    ips_config: IPSGovernanceConfig | None = None,
) -> tuple[T19ShadowEngine, T19ShadowStore, Path]:
    pdf_path = tmp_path / "BYD_2026Q3.pdf"
    pdf_path.write_bytes(_FAKE_PDF_BYTES)
    store = T19ShadowStore(
        tmp_path / "t19_shadow" / "t19_shadow.sqlite",
        LocalCAS(tmp_path / "objects"),
    )
    engine = T19ShadowEngine(
        store,
        environment="PROD",
        price_resolver=_fixed_price,
        history_resolver=lambda _s, _d: ((), "stub_offline"),
        ips_config=ips_config
        if ips_config is not None
        else IPSGovernanceConfig(forbid_buy_when_expensive=False),
        clock=lambda: datetime(2026, 12, 13, 7, 0, tzinfo=UTC),
    )
    return engine, store, pdf_path


def test_full_four_gate_prod_shadow_manual_golden_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    engine, store, pdf_path = _make_engine(tmp_path)

    run = engine.start_run(pdf_path, symbol="002594.SZ", initial_cash_cny=Decimal("200000.00"))
    assert run.status == "AWAITING_GATE_1"
    assert run.mode.environment == "PROD"
    assert run.mode.portfolio_mode == "SHADOW"
    assert run.mode.execution_mode == "SHADOW"
    assert run.mode.approval_path == "HUMAN"
    assert run.gate1 is not None
    assert run.gate1.announcement_no == "2026-045"
    assert run.gate1.report_period == "2026Q3"

    # Out-of-order approval must fail closed.
    with pytest.raises(ValueError, match="Out-of-order"):
        engine.submit_gate_decision(
            run.run_id,
            gate="GATE_2_RESEARCH",
            verdict="APPROVE",
            reviewer="tanghulu",
        )

    # Gate 1 -> triggers Gate 2 Research via Magpie/OpenAI adapter.
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_1_EVIDENCE",
        verdict="APPROVE",
        reviewer="tanghulu",
        notes="已核对营收与归母净利润原文无误",
        llm_provider=_StubLLMProvider(_good_llm_payload()),
    )
    assert run.status == "AWAITING_GATE_2"
    assert run.gate2 is not None
    assert run.gate2.citation_check_passed is True
    assert run.gate2.actual_model == "workbuddy/deepseek-v4.1-flash"
    assert run.gate2.cost_source == "UNKNOWN"
    assert len(run.gate2.claims) == 3

    # Gate 2 -> triggers Gate 3 deterministic shadow decision/plan.
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_2_RESEARCH",
        verdict="APPROVE",
        reviewer="tanghulu",
        notes="论点与引用核对一致",
    )
    assert run.status == "AWAITING_GATE_3"
    assert run.gate3 is not None
    assert run.gate3.executable is False
    assert run.gate3.action == "BUY"
    # 15% of 200,000 = 30,000; 98.50 * 100 = 9,850 -> 3 lots = 300 shares
    assert run.gate3.target_shares == 300
    assert run.gate3.estimated_notional_cny == "29550.00"
    assert run.gate3.risk_outcome == "PASS"

    # Gate 3 -> triggers Gate 4 shadow fill & ledger booking.
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_3_DECISION_PLAN",
        verdict="APPROVE",
        reviewer="tanghulu",
        notes="同意300股影子建仓计划",
    )
    assert run.status == "AWAITING_GATE_4"
    assert run.gate4 is not None
    assert run.gate4.broker_connected is False
    assert run.gate4.side == "BUY"
    assert run.gate4.filled_shares == 300
    assert run.gate4.gross_amount_cny == "29550.00"
    assert run.gate4.commission_cny == "7.39"
    assert run.gate4.stamp_duty_cny == "0.00"
    assert run.gate4.cash_after_cny == "170442.61"
    assert run.gate4.equity_after_cny == "199992.61"

    # Gate 4 -> seals PROD_SHADOW_MANUAL_PASSED.
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_4_ACTION_LEDGER",
        verdict="APPROVE",
        reviewer="tanghulu",
        notes="影子账本资金与持仓核对准确",
    )
    assert run.status == "PROD_SHADOW_MANUAL_PASSED"
    assert run.final_receipt_sha256 is not None
    assert len(run.decisions) == 4

    # Store must enforce append-only immutability via triggers.
    conn = sqlite3.connect(store.db_path)
    try:
        for sql in (
            "UPDATE t19_runs SET symbol = '000001.SZ'",
            "DELETE FROM t19_runs",
            "UPDATE t19_gate_artifacts SET payload_json = '{}'",
            "DELETE FROM t19_gate_decisions",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql)
    finally:
        conn.close()


def test_human_reject_halts_run_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    engine, _store, pdf_path = _make_engine(tmp_path)

    run = engine.start_run(pdf_path)
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_1_EVIDENCE",
        verdict="REJECT",
        reviewer="tanghulu",
        notes="需要换另一份公告",
    )
    assert run.status == "REJECTED"
    assert run.gate2 is None
    with pytest.raises(ValueError, match="terminal"):
        engine.submit_gate_decision(
            run.run_id,
            gate="GATE_2_RESEARCH",
            verdict="APPROVE",
            reviewer="tanghulu",
        )


def test_gate1_remains_retryable_when_llm_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    engine, store, pdf_path = _make_engine(tmp_path)

    class _FailingLLMProvider(OpenAICompatibleProvider):
        def generate_chat(
            self,
            system_prompt: str,
            user_prompt: str,
            *,
            model: str | None = None,
            temperature: float = 0.1,
            max_tokens: int = 8192,
            json_mode: bool = False,
        ) -> ChatCompletionResult:
            return ChatCompletionResult(
                ok=False,
                requested_model=model or "workbuddy/deepseek-v4.1-flash",
                actual_provider="magpie-local",
                actual_model=None,
                base_url="http://127.0.0.1:3425/v1",
                content=None,
                finish_reason=None,
                truncated=False,
                input_tokens=None,
                output_tokens=None,
                cached_tokens=None,
                failure="PROVIDER_TIMEOUT",
                raw_response_sha256=None,
                latency_ms=50,
            )

    run = engine.start_run(pdf_path)
    with pytest.raises(RuntimeError, match="PROVIDER_TIMEOUT"):
        engine.submit_gate_decision(
            run.run_id,
            gate="GATE_1_EVIDENCE",
            verdict="APPROVE",
            reviewer="tanghulu",
            llm_provider=_FailingLLMProvider(),
        )
    # Run must remain cleanly in AWAITING_GATE_1 with zero stranded decisions.
    after_fail = store.get_run(run.run_id)
    assert after_fail.status == "AWAITING_GATE_1"
    assert after_fail.decisions == ()
    assert after_fail.gate2 is None

    # Subsequent retry with working provider succeeds cleanly.
    retried = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_1_EVIDENCE",
        verdict="APPROVE",
        reviewer="tanghulu",
        llm_provider=_StubLLMProvider(_good_llm_payload()),
    )
    assert retried.status == "AWAITING_GATE_2"
    assert retried.gate2 is not None


def test_citation_hallucination_flagged_and_low_cash_downgrades_to_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    engine, _store, pdf_path = _make_engine(tmp_path)

    # 15% of 30,000 = 4,500 < 9,850 (1 lot of 100 shares) -> downgrades BUY to WATCH
    run = engine.start_run(pdf_path, initial_cash_cny=Decimal("30000.00"))
    bad_payload = _good_llm_payload()
    bad_payload["claims"] = [
        {
            "metric_key": "revenue",
            "statement": "错误引用",
            "cited_value": "999,999,999.00",
        }
    ]
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_1_EVIDENCE",
        verdict="APPROVE",
        reviewer="tanghulu",
        llm_provider=_StubLLMProvider(bad_payload),
    )
    assert run.gate2 is not None
    assert run.gate2.citation_check_passed is False
    assert run.gate2.citation_warnings

    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_2_RESEARCH",
        verdict="APPROVE",
        reviewer="tanghulu",
    )
    assert run.gate3 is not None
    assert run.gate3.action == "WATCH"
    assert run.gate3.target_shares == 0


def test_cli_start_list_status_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    pdf_path = tmp_path / "BYD_2026Q3.pdf"
    pdf_path.write_bytes(_FAKE_PDF_BYTES)
    storage_root = tmp_path / "runtime_data"
    monkeypatch.setenv("TS_ENVIRONMENT", "PROD")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "t19-shadow-start",
            "--pdf",
            str(pdf_path),
            "--symbol",
            "002594.SZ",
            "--price",
            "98.50",
            "--price-date",
            "2026-12-13",
            "--storage-root",
            str(storage_root),
        ],
    )
    assert cli.main() == 0
    started = json.loads(capsys.readouterr().out)
    assert started["ok"] is True
    run_id = started["run"]["run_id"]
    assert started["run"]["status"] == "AWAITING_GATE_1"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "t19-shadow-list",
            "--storage-root",
            str(storage_root),
        ],
    )
    assert cli.main() == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["ok"] is True
    assert [r["run_id"] for r in listed["runs"]] == [run_id]

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "t19-shadow-status",
            "--run-id",
            run_id,
            "--storage-root",
            str(storage_root),
        ],
    )
    assert cli.main() == 0
    fetched = json.loads(capsys.readouterr().out)
    assert fetched["ok"] is True
    assert fetched["run"]["run_id"] == run_id


def test_r1_p1_symbol_mismatch_with_pdf_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    engine, _store, pdf_path = _make_engine(tmp_path)
    with pytest.raises(ValueError, match="Symbol mismatch"):
        engine.start_run(pdf_path, symbol="600519.SH")


def test_r1_p2_1_empty_cited_value_triggers_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    engine, _store, pdf_path = _make_engine(tmp_path)
    run = engine.start_run(pdf_path)
    payload = _good_llm_payload()
    payload["claims"] = [{"metric_key": "revenue", "statement": "空引用", "cited_value": ""}]
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_1_EVIDENCE",
        verdict="APPROVE",
        reviewer="tanghulu",
        llm_provider=_StubLLMProvider(payload),
    )
    assert run.gate2 is not None
    assert run.gate2.citation_check_passed is False
    assert any("empty" in w for w in run.gate2.citation_warnings)


def test_r1_p2_2_future_or_invalid_price_date_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    engine, _store, pdf_path = _make_engine(tmp_path)
    with pytest.raises(ValueError, match="Future market_price_date"):
        engine.start_run(
            pdf_path,
            market_price_cny=Decimal("98.50"),
            market_price_date="2026-12-15",
        )
    with pytest.raises(ValueError, match="Invalid market_price_date"):
        engine.start_run(
            pdf_path,
            market_price_cny=Decimal("98.50"),
            market_price_date="2026/12/13",
        )


def test_research_prompt_populates_columns_for_both_new_and_legacy_gate1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading_system.t19_shadow.engine import _build_research_user_prompt

    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    engine, _store, pdf_path = _make_engine(tmp_path)
    run = engine.start_run(pdf_path)
    assert run.gate1 is not None

    # New Gate 1 artifact has explicit column_headers + cells
    new_prompt = _build_research_user_prompt(run.gate1)
    assert "221488251000.00" in new_prompt
    assert "本报告期末比上年度末增减" in new_prompt

    # Legacy Gate 1 artifact (without column_headers/cells) still populates full columns
    legacy_metrics = {
        k: {fk: fv for fk, fv in v.items() if fk not in {"section", "column_headers", "cells"}}
        for k, v in run.gate1.metrics.items()
    }
    legacy_gate1 = run.gate1.model_copy(update={"metrics": legacy_metrics})
    legacy_prompt = _build_research_user_prompt(legacy_gate1)
    assert "221488251000.00" in legacy_prompt
    assert "948941409000.00" in legacy_prompt
    assert "本报告期末比上年度末增减" in legacy_prompt


def test_research_system_prompt_enforces_time_horizon_qualifiers() -> None:
    from trading_system.t19_shadow.engine import _RESEARCH_SYSTEM_PROMPT

    assert "单季" in _RESEARCH_SYSTEM_PROMPT
    assert "累计" in _RESEARCH_SYSTEM_PROMPT
    assert "期末" in _RESEARCH_SYSTEM_PROMPT
    assert "严禁跨口径并列时省略主语" in _RESEARCH_SYSTEM_PROMPT
    assert "UNDISCLOSED" in _RESEARCH_SYSTEM_PROMPT


def test_formal_v1_valuation_governance_and_human_override_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))
    # Default IPSGovernanceConfig has forbid_buy_when_expensive=True
    engine, _store, pdf_path = _make_engine(tmp_path, ips_config=IPSGovernanceConfig())

    run = engine.start_run(pdf_path, symbol="002594.SZ", initial_cash_cny=Decimal("200000.00"))
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_1_EVIDENCE",
        verdict="APPROVE",
        reviewer="tanghulu",
        llm_provider=_StubLLMProvider(_good_llm_payload()),
    )
    assert run.gate2 is not None
    assert run.gate2.valuation is not None
    assert run.gate2.valuation["valuation_zone"] == "EXPENSIVE"
    assert len(run.gate2.valuation["scenarios"]) == 3

    # Gate 2 -> Gate 3: default IPS downgrades EXPENSIVE BUY to WATCH
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_2_RESEARCH",
        verdict="APPROVE",
        reviewer="tanghulu",
    )
    assert run.gate3 is not None
    assert run.gate3.action == "WATCH"
    assert run.gate3.target_shares == 0
    assert run.gate3.governance_bundle is not None
    assert len(run.gate3.governance_bundle["family_checks"]) >= 8
    assert len(run.gate3.governance_bundle["alternatives"]) == 3

    # Invalid human override (non-100 lot or exceeding 15% cap) fails closed
    with pytest.raises(ValueError, match="IPS governance"):
        engine.submit_gate_decision(
            run.run_id,
            gate="GATE_3_DECISION_PLAN",
            verdict="APPROVE",
            reviewer="tanghulu",
            override_action="BUY",
            override_shares=150,
            notes="非整手尝试",
        )
    with pytest.raises(ValueError, match="IPS governance"):
        engine.submit_gate_decision(
            run.run_id,
            gate="GATE_3_DECISION_PLAN",
            verdict="APPROVE",
            reviewer="tanghulu",
            override_action="BUY",
            override_shares=500,
            notes="超15%上限尝试",
        )

    # Valid human override within 15% cap (200 shares * 98.50 = 19,700 = 9.85%)
    run = engine.submit_gate_decision(
        run.run_id,
        gate="GATE_3_DECISION_PLAN",
        verdict="APPROVE",
        reviewer="tanghulu",
        override_action="BUY",
        override_shares=200,
        notes="人工按成长股估值覆写首仓200股",
    )
    assert run.status == "AWAITING_GATE_4"
    assert run.gate4 is not None
    assert run.gate4.schema_version == "t19.gate4-action-ledger@2"
    assert run.gate4.side == "BUY"
    assert run.gate4.filled_shares == 200
    assert run.gate4.human_override is not None
    assert run.gate4.human_override["final_shares"] == 200
    assert run.gate4.human_override["effective_plan_sha256"]
    assert run.gate4.human_override["effective_plan_cas_key"]
    assert len(run.gate4.human_override["family_checks"]) >= 8
    assert "[HUMAN_OVERRIDE action=BUY shares=200 sha256=" in run.decisions[-1].notes
    # Verify immutable CAS blob for the override effective plan exists and matches SHA-256
    cas_bytes = _store.cas.read(run.gate4.human_override["effective_plan_cas_key"])
    assert b"t19.gate3-override-effective@1" in cas_bytes


def test_r1_fixes_v1_schema_immutability_post_commission_equity_and_pit_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import date

    from trading_system.de.market_feed_contracts import FeedDailyBar
    from trading_system.t19_shadow.contracts import Gate2ResearchPayload
    from trading_system.t19_shadow.governance_plan import (
        PortfolioPositionContext,
        build_formal_gate3_bundle,
    )
    from trading_system.t19_shadow.preflight import run_t19_prod_preflight
    from trading_system.t19_shadow.store import canonical_json, sha256_text
    from trading_system.t19_shadow.valuation import (
        ValuationPolicyAnchors,
        compute_historical_price_context,
    )

    monkeypatch.setattr(real_pdf_extraction, "read_pdf_pages", lambda _b: list(_SAMPLE_Q3_PAGES))

    # P1-1: Legacy @1 payload roundtrips identically without leaking @2 keys, and @1 rejects @2
    legacy_gate2_dict = {
        "schema_version": "t19.gate2-research@1",
        "symbol": "002594.SZ",
        "report_period": "2026Q3",
        "thesis_headline": "旧版标题",
        "summary": "旧版摘要",
        "stance": "NEUTRAL",
        "suggested_action": "WATCH",
        "bullish_points": ["依据1"],
        "risk_points": ["风险1"],
        "claims": [],
        "citation_check_passed": True,
        "citation_warnings": [],
        "requested_model": "m",
        "actual_provider": "p",
        "actual_model": "m",
        "base_url": "http://127.0.0.1:3425/v1",
        "input_tokens": 10,
        "output_tokens": 10,
        "cached_tokens": 0,
        "cost_source": "UNKNOWN",
        "latency_ms": 100,
        "prompt_cas_key": "sha256/aa/" + "a" * 64,
        "response_cas_key": "sha256/bb/" + "b" * 64,
        "gate1_artifact_sha256": "c" * 64,
    }
    legacy_canonical = canonical_json(legacy_gate2_dict)
    parsed_v1 = Gate2ResearchPayload.model_validate(legacy_gate2_dict)
    assert canonical_json(parsed_v1.model_dump(mode="json")) == legacy_canonical
    assert sha256_text(canonical_json(parsed_v1.model_dump(mode="json"))) == sha256_text(
        legacy_canonical
    )
    with pytest.raises(ValueError, match="forbids valuation"):
        Gate2ResearchPayload.model_validate({**legacy_gate2_dict, "valuation": {"x": 1}})

    # P2-4: ValuationPolicyAnchors rejects unordered/non-unit weights
    with pytest.raises(ValueError, match="bear_pe <= base_pe <= bull_pe"):
        ValuationPolicyAnchors(bear_pe=Decimal("20"), base_pe=Decimal("15"), bull_pe=Decimal("25"))
    with pytest.raises(ValueError, match="pe_weight \\+ pb_weight must equal 1"):
        ValuationPolicyAnchors(pe_weight=Decimal("0.7"), pb_weight=Decimal("0.5"))

    # P2-3: 52W window strictly excludes bars older than 365 calendar days
    old_bar = FeedDailyBar(
        symbol="002594.SZ",
        exchange="SZ",
        instrument_type="STOCK",
        trade_date=date(2024, 1, 10),
        market_at=datetime(2024, 1, 10, 7, 0, tzinfo=UTC),
        open=Decimal("500.00"),
        high=Decimal("500.00"),
        low=Decimal("500.00"),
        close=Decimal("500.00"),
        volume=1000,
        amount=Decimal("500000"),
        status="TRADED",
        provider="tencent_kline",
        source_locator="stub:old",
        fetched_at=datetime(2026, 12, 13, 6, 0, tzinfo=UTC),
    )
    recent_bar = FeedDailyBar(
        symbol="002594.SZ",
        exchange="SZ",
        instrument_type="STOCK",
        trade_date=date(2026, 12, 10),
        market_at=datetime(2026, 12, 10, 7, 0, tzinfo=UTC),
        open=Decimal("80.00"),
        high=Decimal("82.00"),
        low=Decimal("76.00"),
        close=Decimal("78.00"),
        volume=1000,
        amount=Decimal("78000"),
        status="TRADED",
        provider="tencent_kline",
        source_locator="stub:recent",
        fetched_at=datetime(2026, 12, 13, 6, 0, tzinfo=UTC),
    )
    ctx = compute_historical_price_context(
        [old_bar, recent_bar], Decimal("78.00"), date(2026, 12, 13), source="stub"
    )
    assert ctx.high_52w_cny == "82.00"
    assert ctx.low_52w_cny == "76.00"

    # P2-1 & P2-5: Post-commission equity boundary (30k cash, 45*100=4500 + 5 comm > 15%)
    # and empty override reason refused
    engine, _store, pdf_path = _make_engine(tmp_path)
    run = engine.start_run(
        pdf_path,
        symbol="002594.SZ",
        initial_cash_cny=Decimal("30000.00"),
        market_price_cny=Decimal("45.00"),
        market_price_date="2026-12-13",
    )
    assert run.gate1 is not None
    with pytest.raises(ValueError, match="override_reason must be non-empty"):
        build_formal_gate3_bundle(
            run.gate1,
            parsed_v1,
            PortfolioPositionContext(cash_cny=Decimal("30000.00")),
            as_of_date=date(2026, 12, 13),
            override_action="BUY",
            override_shares=100,
            override_reason="   ",
        )
    edge_bundle = build_formal_gate3_bundle(
        run.gate1,
        parsed_v1,
        PortfolioPositionContext(cash_cny=Decimal("30000.00")),
        as_of_date=date(2026, 12, 13),
        override_action="BUY",
        override_shares=100,
        override_reason="测试恰好触顶边界",
    )
    assert edge_bundle.overall_governance_outcome == "REJECT"

    # P1-4: Custom zero-commission IPS config flows consistently through Gate 3 -> Gate 4
    zero_fee_cfg = IPSGovernanceConfig(
        commission_rate=Decimal("0"),
        min_commission_cny=Decimal("0"),
        forbid_buy_when_expensive=False,
    )
    z_dir = tmp_path / "z"
    z_dir.mkdir()
    engine_zero, _store_z, pdf_z = _make_engine(z_dir, ips_config=zero_fee_cfg)
    run_z = engine_zero.start_run(pdf_z, symbol="002594.SZ", initial_cash_cny=Decimal("200000.00"))
    run_z = engine_zero.submit_gate_decision(
        run_z.run_id,
        gate="GATE_1_EVIDENCE",
        verdict="APPROVE",
        reviewer="tanghulu",
        llm_provider=_StubLLMProvider(_good_llm_payload()),
    )
    run_z = engine_zero.submit_gate_decision(
        run_z.run_id,
        gate="GATE_2_RESEARCH",
        verdict="APPROVE",
        reviewer="tanghulu",
    )
    run_z = engine_zero.submit_gate_decision(
        run_z.run_id,
        gate="GATE_3_DECISION_PLAN",
        verdict="APPROVE",
        reviewer="tanghulu",
    )
    assert run_z.gate4 is not None
    assert run_z.gate4.commission_cny == "0.00"

    # P2-2: Future date from price_resolver is refused at start_run
    future_engine = T19ShadowEngine(
        _store_z,
        environment="PROD",
        price_resolver=lambda _s: MarketPriceEvidence(
            symbol="002594.SZ",
            price_cny="77.15",
            price_date="2026-12-20",
            source="stub_future",
            observed_at=datetime(2026, 12, 13, 6, 30, tzinfo=UTC),
        ),
        history_resolver=lambda _s, _d: ((), "stub"),
        clock=lambda: datetime(2026, 12, 13, 7, 0, tzinfo=UTC),
    )
    with pytest.raises(ValueError, match="Future resolved price_date refused"):
        future_engine.start_run(pdf_z, symbol="002594.SZ")

    # P1-2 & P3-2: Preflight refuses UNC paths and redacts base_url path to origin only
    report = run_t19_prod_preflight(
        storage_root=tmp_path / "pf",
        db_host="127.0.0.1",
        db_port=63373,
        base_url="http://127.0.0.1:3425/secret-token-path/v1",
        pdf_path=Path(r"\\evil-host\share\leak.pdf"),
        probe_live=False,
    )
    by_id = {c.check_id: c for c in report.checks}
    assert by_id["INPUT_PDF_VERIFIED"].status == "FAIL"
    assert "secret-token-path" not in json.dumps(by_id["MAGPIE_LOOPBACK_HEALTH"].evidence)
    assert by_id["MAGPIE_LOOPBACK_HEALTH"].evidence["endpoint_origin"] == "http://127.0.0.1:3425"


def test_cli_t19_prod_preflight_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    storage_root = tmp_path / "prod_storage"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "system",
            "t19-prod-preflight",
            "--storage-root",
            str(storage_root),
            "--db-host",
            "127.0.0.1",
            "--port",
            "63373",
        ],
    )
    assert cli.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["report"]["schema_version"] == "t19.prod-preflight@1"
    assert out["report"]["fail_count"] == 0
