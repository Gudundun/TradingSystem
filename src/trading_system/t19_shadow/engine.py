"""T19 PROD+SHADOW+HUMAN four-gate orchestration engine.

Strict safety invariants:
- Never connects to any live broker; execution_mode and portfolio_mode are frozen to SHADOW.
- Every gate transition requires an explicit persisted human APPROVE decision on the prior gate.
- Any REJECT verdict immediately halts the run as REJECTED.
- All financial math uses Decimal; all raw artifacts are stored in LocalCAS with SHA-256.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from trading_system.de.market_feed.tencent_adapter import TencentQuoteAdapter
from trading_system.de.market_feed_contracts import FeedDailyBar, parse_symbol
from trading_system.de.real_pdf_extraction import (
    QuarterlyExtractionResult,
    extract_quarterly_pdf,
)
from trading_system.model.openai_adapter import (
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
    extract_json_object,
)
from trading_system.platform.cas import IntegrityError
from trading_system.t19_shadow.contracts import (
    Gate1EvidencePayload,
    Gate2ResearchPayload,
    Gate3DecisionPlanPayload,
    Gate4ActionLedgerPayload,
    GateDecisionRecord,
    GateName,
    GateVerdict,
    MarketPriceEvidence,
    ResearchClaim,
    T19Mode,
    T19ShadowRunSnapshot,
)
from trading_system.t19_shadow.governance_plan import (
    IPSGovernanceConfig,
    PortfolioPositionContext,
    TradeAction,
    build_formal_gate3_bundle,
)
from trading_system.t19_shadow.preflight import T19StoreProtocol
from trading_system.t19_shadow.store import T19ShadowStore, canonical_json, sha256_text
from trading_system.t19_shadow.valuation import (
    ValuationPolicyAnchors,
    compute_multi_scenario_valuation,
    default_history_resolver,
)

PriceResolver = Callable[[str], MarketPriceEvidence]
HistoryResolver = Callable[[str, date], tuple[Sequence[FeedDailyBar], str]]

_COMMISSION_RATE = Decimal("0.00025")
_MIN_COMMISSION_CNY = Decimal("5.00")
_MAX_SINGLE_POSITION_PCT = Decimal("15.00")
_TWO_PLACES = Decimal("0.01")
_FOUR_PLACES = Decimal("0.0001")
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

_RESEARCH_SYSTEM_PROMPT = (
    "你是一位严谨的 A 股基本面研究分析师，正在参与 TradingSystem T19 人工四关影子演练"
    "（不涉及实盘交易）。\n"
    "你必须严格遵守以下规则：\n"
    "1. 只能引用用户提供的 Gate 1 已验证财务指标与行情价格快照中的真实数字，"
    "严禁编造或推测任何外部未提供数字。\n"
    "2. 严格区分时间与报表口径（“本报告期/单季”“年初至报告期末/累计”“本报告期末/较上年末”）：\n"
    "   - 若标题（thesis_headline）、摘要或要点中同时涉及不同时间维度的指标，"
    "必须在对应指标前显式标注“单季”“累计”或“期末”字样，严禁跨口径并列时省略主语；\n"
    "   - 若某指标在单季口径披露为“—”/UNDISCLOSED，只能明确声明未披露，"
    "严禁将其累计增速写成单季表现。\n"
    "3. 输出必须是合法的 JSON 对象（不要包含额外说明文字），包含以下字段：\n"
    '   - "thesis_headline": string（一句话核心研究标题，不超过 40 字，'
    "跨口径指标须显式标明单季/累计/期末）\n"
    '   - "summary": string（150-300 字结构化研究摘要，说明营收/利润/现金流趋势与位置观察）\n'
    '   - "stance": "BULLISH" | "NEUTRAL" | "CAUTIOUS"\n'
    '   - "suggested_action": "BUY" | "HOLD" | "WATCH"\n'
    '   - "bullish_points": string[]（2 到 4 条正面依据）\n'
    '   - "risk_points": string[]（2 到 4 条风险点或不确定性）\n'
    '   - "claims": [{"metric_key": string, "statement": string, "cited_value": string}]\n'
    "     其中 metric_key 必须严格来自 Gate 1 metrics 的键名（如 revenue、net_profit、"
    "adjusted_profit、operating_cashflow、total_assets、equity），"
    "cited_value 必须与对应指标中的原始数字或数值一致。\n"
)


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _quant2(value: Decimal) -> Decimal:
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _parse_decimal(raw: str, field_name: str) -> Decimal:
    try:
        value = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal for {field_name}: {raw!r}") from exc
    if not value.is_finite():
        raise ValueError(f"Non-finite decimal for {field_name}: {raw!r}")
    return value


def default_live_price_resolver(symbol: str) -> MarketPriceEvidence:
    """Resolve latest A-share reference price via the merged Tencent quote adapter."""
    adapter = TencentQuoteAdapter()
    snapshots, _raw_bytes = adapter.fetch_snapshots([symbol])
    if not snapshots:
        raise ValueError(f"No live market snapshot returned for {symbol}")
    snap = snapshots[0]
    if snap.last_price <= 0:
        raise ValueError(f"Invalid live quote price for {symbol}: {snap.last_price}")
    observed = snap.quote_at.astimezone(UTC)
    return MarketPriceEvidence(
        symbol=snap.symbol,
        price_cny=str(_quant2(snap.last_price)),
        price_date=snap.quote_at.date().isoformat(),
        source="tencent_quote",
        observed_at=observed,
    )


def _normalize_numeric_token(text: str) -> str:
    return text.replace(",", "").replace(" ", "").replace("元", "").replace("%", "").strip()


def _metric_candidate_values(metric_dict: dict[str, Any]) -> set[str]:
    candidates: set[str] = set()
    raw_cells: list[Any] = [
        metric_dict.get(slot) for slot in ("current", "prior_or_yoy", "ytd", "ytd_yoy")
    ]
    explicit_cells = metric_dict.get("cells")
    if isinstance(explicit_cells, list):
        raw_cells.extend(explicit_cells)
    for cell in raw_cells:
        if isinstance(cell, dict):
            for field in ("value", "raw"):
                val = cell.get(field)
                if isinstance(val, str) and val.strip():
                    norm = _normalize_numeric_token(val)
                    candidates.add(norm)
                    try:
                        dec = Decimal(norm)
                        if dec.is_finite():
                            candidates.add(str(dec.normalize()))
                            # Also allow 亿元 shorthand (e.g., 2214.88 for 221488251000.00)
                            yi = (dec / Decimal("100000000")).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            )
                            candidates.add(str(yi))
                            candidates.add(str(yi.normalize()))
                    except InvalidOperation:
                        pass
    return candidates


def _legacy_headers_and_cells(
    key: str, metric: dict[str, Any], layout: str
) -> tuple[list[str], list[Any]]:
    is_balance = key in {"total_assets", "equity"} or "上年度末" in str(
        metric.get("period_label", "")
    )
    if is_balance:
        return (
            ["本报告期末", "上年度末", "本报告期末比上年度末增减"],
            [metric.get("current"), metric.get("prior_or_yoy"), metric.get("ytd_yoy")],
        )
    if layout == "Q3_FOUR_COL":
        return (
            [
                "本报告期",
                "本报告期比上年同期增减",
                "年初至报告期末",
                "年初至报告期末比上年同期增减",
            ],
            [
                metric.get("current"),
                metric.get("prior_or_yoy"),
                metric.get("ytd"),
                metric.get("ytd_yoy"),
            ],
        )
    return (
        ["本报告期", "上年同期", "本报告期比上年同期增减"],
        [metric.get("current"), metric.get("prior_or_yoy"), metric.get("ytd_yoy")],
    )


def _build_research_user_prompt(
    gate1: Gate1EvidencePayload,
    *,
    valuation: dict[str, Any] | None = None,
) -> str:
    compact_metrics: dict[str, Any] = {}
    for key, metric in gate1.metrics.items():
        headers = metric.get("column_headers")
        cells = metric.get("cells")
        if not (
            isinstance(headers, list) and isinstance(cells, list) and len(headers) == len(cells)
        ):
            headers, cells = _legacy_headers_and_cells(key, metric, gate1.layout)
        columns = {str(h): c for h, c in zip(headers, cells, strict=True)}
        section = metric.get("section") or (
            "BALANCE_SHEET" if key in {"total_assets", "equity"} else "FLOW"
        )
        compact_metrics[key] = {
            "label": metric.get("label"),
            "section": section,
            "unit": metric.get("unit"),
            "column_headers": headers,
            "columns": columns,
            "page": metric.get("page"),
        }
    payload: dict[str, Any] = {
        "symbol": gate1.symbol,
        "security_name": gate1.security_name,
        "report_period": gate1.report_period,
        "announcement_no": gate1.announcement_no,
        "report_title": gate1.report_title,
        "unaudited": gate1.unaudited,
        "currency": gate1.currency,
        "layout": gate1.layout,
        "period_header": gate1.period_header,
        "market_price": gate1.market_price.model_dump(mode="json"),
        "pit_cutoff_at": gate1.pit_cutoff_at.isoformat(),
        "metrics": compact_metrics,
    }
    if valuation is not None:
        payload["deterministic_valuation_context"] = {
            "valuation_zone": valuation.get("valuation_zone"),
            "safety_margin_vs_base_pct": valuation.get("safety_margin_vs_base_pct"),
            "multiples": valuation.get("multiples"),
            "price_context": valuation.get("price_context"),
            "scenarios": valuation.get("scenarios"),
            "data_caveats": valuation.get("data_caveats"),
        }
    return (
        "以下为 Gate 1 人工已核验通过的真实财务证据、行情快照与确定性多情景估值参考，"
        "请严格基于此 JSON 输出研究结论 JSON（claims 仅引用 metrics 中的原始财报数字）：\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )


class T19ShadowEngine:
    """Coordinates the 4 explicit human verification gates for T19 PROD+SHADOW."""

    def __init__(
        self,
        store: T19StoreProtocol,
        *,
        environment: Literal["PROD", "TEST", "DEV"] = "PROD",
        price_resolver: PriceResolver | None = None,
        history_resolver: HistoryResolver | None = None,
        valuation_anchors: ValuationPolicyAnchors | None = None,
        ips_config: IPSGovernanceConfig | None = None,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self.store: T19ShadowStore = cast(T19ShadowStore, store)
        self.environment = environment
        self.price_resolver = price_resolver or default_live_price_resolver
        self.history_resolver = history_resolver or default_history_resolver
        self.valuation_anchors = valuation_anchors
        self.ips_config = ips_config
        self.clock = clock

    def start_run(
        self,
        pdf_path: Path,
        *,
        symbol: str = "002594.SZ",
        initial_cash_cny: Decimal = Decimal("200000.00"),
        market_price_cny: Decimal | None = None,
        market_price_date: str | None = None,
        market_price_source: str = "manual_verified_quote",
    ) -> T19ShadowRunSnapshot:
        """Gate 1 intake: archive PDF into CAS, extract real quarterly facts, await human Gate 1."""
        if initial_cash_cny <= 0:
            raise ValueError("initial_cash_cny must be positive")
        resolved_pdf = pdf_path.resolve()
        if not resolved_pdf.is_file():
            raise FileNotFoundError(f"PDF file not found: {resolved_pdf}")
        content = resolved_pdf.read_bytes()
        if not content.startswith(b"%PDF-") or not content.rstrip().endswith(b"%%EOF"):
            raise IntegrityError("PDF envelope invalid")

        extraction: QuarterlyExtractionResult = extract_quarterly_pdf(content)
        if extraction.validation != "PASS" or extraction.identity is None:
            raise ValueError(
                f"Gate 1 PDF extraction failed validation: {', '.join(extraction.errors)}"
            )

        parsed_symbol = parse_symbol(symbol)
        identity = extraction.identity
        if parsed_symbol.code != identity.security_code:
            raise ValueError(
                f"Symbol mismatch: requested {parsed_symbol.canonical} "
                f"does not match PDF security_code {identity.security_code}"
            )

        now = self.clock()
        today_shanghai = now.astimezone(_SHANGHAI_TZ).date()
        if market_price_cny is not None:
            if market_price_cny <= 0:
                raise ValueError("market_price_cny must be positive")
            if market_price_date is not None:
                try:
                    parsed_price_date = date.fromisoformat(market_price_date.strip())
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid market_price_date (expected YYYY-MM-DD): {market_price_date!r}"
                    ) from exc
                if parsed_price_date > today_shanghai:
                    raise ValueError(
                        f"Future market_price_date refused: {parsed_price_date.isoformat()} "
                        f"> {today_shanghai.isoformat()}"
                    )
                resolved_price_date = parsed_price_date.isoformat()
            else:
                resolved_price_date = today_shanghai.isoformat()
            price_evidence = MarketPriceEvidence(
                symbol=parsed_symbol.canonical,
                price_cny=str(_quant2(market_price_cny)),
                price_date=resolved_price_date,
                source=market_price_source,
                observed_at=now,
            )
        else:
            price_evidence = self.price_resolver(parsed_symbol.canonical)
            if parse_symbol(price_evidence.symbol).canonical != parsed_symbol.canonical:
                raise ValueError(
                    f"Resolved price symbol {price_evidence.symbol} does not match "
                    f"{parsed_symbol.canonical}"
                )
            try:
                resolved_quote_date = date.fromisoformat(price_evidence.price_date.strip())
            except ValueError as exc:
                raise ValueError(
                    f"Invalid resolved price_date (expected YYYY-MM-DD): "
                    f"{price_evidence.price_date!r}"
                ) from exc
            if resolved_quote_date > today_shanghai:
                raise ValueError(
                    f"Future resolved price_date refused: {resolved_quote_date.isoformat()} "
                    f"> {today_shanghai.isoformat()}"
                )

        pdf_sha256 = hashlib.sha256(content).hexdigest()
        pdf_cas_key = self.store.cas.put_bytes(content)

        run_id = f"t19-{now.strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:8]}"
        mode = T19Mode(
            environment=self.environment,
            portfolio_mode="SHADOW",
            execution_mode="SHADOW",
            approval_path="HUMAN",
        )
        gate1 = Gate1EvidencePayload(
            symbol=parsed_symbol.canonical,
            pdf_filename=resolved_pdf.name,
            pdf_sha256=pdf_sha256,
            pdf_cas_key=pdf_cas_key,
            extractor=extraction.extractor,
            page_count=extraction.page_count,
            security_code=identity.security_code,
            security_name=identity.security_name,
            announcement_no=identity.announcement_no,
            report_period=identity.report_period,
            report_title=identity.report_title,
            unaudited=bool(extraction.unaudited),
            unaudited_quote=extraction.unaudited_quote or "",
            currency=extraction.currency,
            currency_source=extraction.currency_source,
            layout=extraction.layout,
            period_header=extraction.period_header or "",
            metrics={k: v.model_dump(mode="json") for k, v in extraction.metrics.items()},
            market_price=price_evidence,
            pit_cutoff_at=now,
        )
        self.store.create_run_with_gate1(
            run_id=run_id,
            created_at=now,
            mode=mode,
            symbol=parsed_symbol.canonical,
            initial_cash_cny=str(_quant2(initial_cash_cny)),
            report_period=identity.report_period,
            announcement_no=identity.announcement_no,
            pdf_filename=resolved_pdf.name,
            pdf_sha256=pdf_sha256,
            pdf_cas_key=pdf_cas_key,
            artifact_id=f"art-{uuid4().hex[:12]}",
            gate1_payload=gate1.model_dump(mode="json"),
        )
        return self.store.get_run(run_id)

    def submit_gate_decision(
        self,
        run_id: str,
        *,
        gate: GateName,
        verdict: GateVerdict,
        reviewer: str,
        notes: str = "",
        llm_provider: OpenAICompatibleProvider | None = None,
        llm_config: OpenAICompatibleConfig | None = None,
        override_action: TradeAction | None = None,
        override_shares: int | None = None,
    ) -> T19ShadowRunSnapshot:
        """Record an explicit human verdict for the current gate and advance if approved."""
        clean_reviewer = reviewer.strip()
        if not clean_reviewer:
            raise ValueError("reviewer must be non-empty")

        has_override = override_action is not None or override_shares is not None
        if has_override and (gate != "GATE_3_DECISION_PLAN" or verdict != "APPROVE"):
            raise ValueError(
                "Human plan override is only valid when APPROVING GATE_3_DECISION_PLAN"
            )
        resolved_override_action: TradeAction | None = override_action
        resolved_override_shares: int | None = override_shares
        if has_override:
            if resolved_override_action is None:
                raise ValueError("override_action must be provided alongside override_shares")
            if resolved_override_shares is None:
                if resolved_override_action in {"HOLD", "WATCH"}:
                    resolved_override_shares = 0
                else:
                    raise ValueError(
                        "override_shares must be explicitly provided when override_action is BUY"
                    )

        snapshot = self.store.get_run(run_id)
        expected_gate_by_status: dict[str, GateName] = {
            "AWAITING_GATE_1": "GATE_1_EVIDENCE",
            "AWAITING_GATE_2": "GATE_2_RESEARCH",
            "AWAITING_GATE_3": "GATE_3_DECISION_PLAN",
            "AWAITING_GATE_4": "GATE_4_ACTION_LEDGER",
        }
        expected_gate = expected_gate_by_status.get(snapshot.status)
        if expected_gate is None:
            raise ValueError(f"Run {run_id} is terminal ({snapshot.status}) and accepts no gates")
        if gate != expected_gate:
            raise ValueError(f"Out-of-order gate submission: expected {expected_gate}, got {gate}")

        artifact_sha = self.store.get_artifact_sha256(run_id, gate)
        if artifact_sha is None:
            raise ValueError(f"Missing artifact for {gate} on run {run_id}")

        now = self.clock()
        clean_notes = notes.strip()
        decision = GateDecisionRecord(
            event_id=f"dec-{uuid4().hex[:12]}",
            run_id=run_id,
            gate=gate,
            verdict=verdict,
            reviewer=clean_reviewer,
            notes=clean_notes,
            decided_at=now,
            artifact_sha256=artifact_sha,
        )
        if verdict == "REJECT":
            self.store.put_decision(decision)
            return self.store.get_run(run_id)

        if gate == "GATE_1_EVIDENCE":
            if snapshot.gate1 is None:
                raise ValueError("Gate 1 artifact missing")
            provider = llm_provider or OpenAICompatibleProvider(
                llm_config or OpenAICompatibleConfig.from_env()
            )
            gate2 = self._run_gate2_research(snapshot.gate1, artifact_sha, provider)
            self.store.put_decision_and_artifact(
                decision,
                artifact_id=f"art-{uuid4().hex[:12]}",
                next_gate="GATE_2_RESEARCH",
                created_at=self.clock(),
                payload=gate2.model_dump(mode="json"),
            )
        elif gate == "GATE_2_RESEARCH":
            if snapshot.gate1 is None or snapshot.gate2 is None:
                raise ValueError("Gate 1/2 artifacts missing")
            gate3 = self._run_gate3_decision_plan(
                snapshot.gate1,
                snapshot.gate2,
                _parse_decimal(snapshot.initial_cash_cny, "initial_cash_cny"),
                artifact_sha,
            )
            self.store.put_decision_and_artifact(
                decision,
                artifact_id=f"art-{uuid4().hex[:12]}",
                next_gate="GATE_3_DECISION_PLAN",
                created_at=self.clock(),
                payload=gate3.model_dump(mode="json"),
            )
        elif gate == "GATE_3_DECISION_PLAN":
            if snapshot.gate3 is None:
                raise ValueError("Gate 3 artifact missing")
            effective_gate3 = snapshot.gate3
            human_override_dict: dict[str, Any] | None = None
            if has_override:
                if not clean_notes:
                    raise ValueError(
                        "Gate 3 human plan override requires a non-empty audit reason in notes"
                    )
                if snapshot.gate1 is None or snapshot.gate2 is None:
                    raise ValueError("Gate 1/2 artifacts missing for override revalidation")
                revalidated = build_formal_gate3_bundle(
                    snapshot.gate1,
                    snapshot.gate2,
                    PortfolioPositionContext(
                        cash_cny=_parse_decimal(snapshot.initial_cash_cny, "initial_cash_cny")
                    ),
                    valuation=snapshot.gate2.valuation,
                    config=self.ips_config,
                    as_of_date=now.astimezone(_SHANGHAI_TZ).date(),
                    override_action=resolved_override_action,
                    override_shares=resolved_override_shares,
                    override_reason=clean_notes,
                )
                if revalidated.overall_governance_outcome != "PASS":
                    failed_rules = [
                        f"{c.family}.{c.rule_id}: {c.detail}"
                        for c in revalidated.family_checks
                        if c.outcome == "FAIL"
                    ]
                    raise ValueError(
                        "Gate 3 human override rejected by IPS governance: "
                        + "; ".join(failed_rules or ["POLICY_VIOLATION"])
                    )
                effective_gate3 = snapshot.gate3.model_copy(
                    update={
                        "action": revalidated.selected_action,
                        "target_shares": revalidated.target_shares,
                        "estimated_notional_cny": revalidated.estimated_notional_cny,
                        "estimated_commission_cny": revalidated.estimated_commission_cny,
                        "cash_after_estimate_cny": revalidated.cash_after_estimate_cny,
                        "position_weight_pct": revalidated.post_single_weight_pct,
                        "risk_outcome": revalidated.overall_governance_outcome,
                    }
                )
                override_bundle_payload = {
                    "schema_version": "t19.gate3-override-effective@1",
                    "original_gate3_artifact_sha256": artifact_sha,
                    "reviewer": clean_reviewer,
                    "decided_at": now.isoformat(),
                    "effective_bundle": revalidated.model_dump(mode="json"),
                }
                override_encoded = canonical_json(override_bundle_payload)
                override_sha256 = sha256_text(override_encoded)
                override_cas_key = self.store.cas.put_bytes(override_encoded.encode("utf-8"))
                if revalidated.human_override is not None:
                    human_override_dict = {
                        **revalidated.human_override.model_dump(mode="json"),
                        "original_gate3_artifact_sha256": artifact_sha,
                        "effective_plan_cas_key": override_cas_key,
                        "effective_plan_sha256": override_sha256,
                        "overall_governance_outcome": revalidated.overall_governance_outcome,
                        "family_checks": [
                            c.model_dump(mode="json") for c in revalidated.family_checks
                        ],
                    }
                override_tag = (
                    f"[HUMAN_OVERRIDE action={revalidated.selected_action} "
                    f"shares={revalidated.target_shares} sha256={override_sha256[:12]}]"
                )
                merged_notes = f"{override_tag} {clean_notes}".strip()[:2000]
                decision = decision.model_copy(update={"notes": merged_notes})
            elif snapshot.gate3.risk_outcome != "PASS":
                raise ValueError(
                    "Cannot approve Gate 3 with risk_outcome=REJECT without a passing override"
                )
            gate4 = self._run_gate4_action_ledger(
                effective_gate3,
                approved_gate3_event_id=decision.event_id,
                gate3_artifact_sha=artifact_sha,
                booked_at=self.clock(),
                human_override=human_override_dict,
            )
            self.store.put_decision_and_artifact(
                decision,
                artifact_id=f"art-{uuid4().hex[:12]}",
                next_gate="GATE_4_ACTION_LEDGER",
                created_at=self.clock(),
                payload=gate4.model_dump(mode="json"),
            )
        else:
            self.store.put_decision(decision)

        return self.store.get_run(run_id)

    def _run_gate2_research(
        self,
        gate1: Gate1EvidencePayload,
        gate1_artifact_sha: str,
        provider: OpenAICompatibleProvider,
    ) -> Gate2ResearchPayload:
        now_shanghai_date = self.clock().astimezone(_SHANGHAI_TZ).date()
        pit_cutoff_date = gate1.pit_cutoff_at.astimezone(_SHANGHAI_TZ).date()
        try:
            parsed_price_date = date.fromisoformat(gate1.market_price.price_date.strip())
        except ValueError:
            parsed_price_date = now_shanghai_date
        price_as_of = min(parsed_price_date, now_shanghai_date, pit_cutoff_date)
        try:
            bars, history_source = self.history_resolver(gate1.symbol, price_as_of)
        except Exception as exc:
            bars, history_source = (), f"unavailable:{type(exc).__name__}"
        valuation_payload = compute_multi_scenario_valuation(
            gate1,
            bars,
            anchors=self.valuation_anchors,
            history_source=history_source,
        )
        valuation_dict = valuation_payload.model_dump(mode="json")

        user_prompt = _build_research_user_prompt(gate1, valuation=valuation_dict)
        prompt_blob = canonical_json(
            {"system": _RESEARCH_SYSTEM_PROMPT, "user": user_prompt}
        ).encode("utf-8")
        prompt_cas_key = self.store.cas.put_bytes(prompt_blob)

        reply = provider.generate_chat(
            _RESEARCH_SYSTEM_PROMPT,
            user_prompt,
            temperature=0.1,
            max_tokens=8192,
            json_mode=True,
        )
        if not reply.ok or not reply.content:
            raise RuntimeError(f"Gate 2 LLM research call failed: {reply.failure or 'EMPTY'}")

        response_cas_key = self.store.cas.put_bytes(reply.content.encode("utf-8"))
        parsed = extract_json_object(reply.content)

        stance_raw = str(parsed.get("stance", "NEUTRAL")).upper()
        stance: Literal["BULLISH", "NEUTRAL", "CAUTIOUS"] = (
            cast(Literal["BULLISH", "NEUTRAL", "CAUTIOUS"], stance_raw)
            if stance_raw in {"BULLISH", "NEUTRAL", "CAUTIOUS"}
            else "NEUTRAL"
        )
        action_raw = str(parsed.get("suggested_action", "WATCH")).upper()
        suggested_action: Literal["BUY", "HOLD", "WATCH"] = (
            cast(Literal["BUY", "HOLD", "WATCH"], action_raw)
            if action_raw in {"BUY", "HOLD", "WATCH"}
            else "WATCH"
        )

        raw_bullish = parsed.get("bullish_points")
        bullish_points = tuple(
            str(x).strip()
            for x in (raw_bullish if isinstance(raw_bullish, list) else [])
            if str(x).strip()
        )
        raw_risks = parsed.get("risk_points")
        risk_points = tuple(
            str(x).strip()
            for x in (raw_risks if isinstance(raw_risks, list) else [])
            if str(x).strip()
        )

        claims: list[ResearchClaim] = []
        warnings: list[str] = []
        raw_claims = parsed.get("claims")
        if isinstance(raw_claims, list):
            for item in raw_claims:
                if not isinstance(item, dict):
                    continue
                metric_key = str(item.get("metric_key", "")).strip()
                statement = str(item.get("statement", "")).strip()
                cited_value = str(item.get("cited_value", "")).strip()
                if metric_key not in gate1.metrics:
                    warnings.append(f"Unverified metric_key cited: {metric_key!r}")
                    continue
                metric = gate1.metrics[metric_key]
                candidates = _metric_candidate_values(metric)
                norm_cited = _normalize_numeric_token(cited_value)
                if not norm_cited:
                    warnings.append(f"Metric {metric_key} cited_value is empty")
                elif candidates and norm_cited not in candidates:
                    warnings.append(
                        f"Metric {metric_key} cited_value {cited_value!r} not in exact Gate 1 cells"
                    )
                claims.append(
                    ResearchClaim(
                        metric_key=metric_key,
                        statement=statement or f"{metric_key}: {cited_value}",
                        cited_value=cited_value,
                        page=int(metric.get("page", 1)),
                        quote=str(metric.get("quote", "")).strip(),
                    )
                )

        if not claims:
            warnings.append("No Gate 1 metric claims verified in model output")

        return Gate2ResearchPayload(
            schema_version="t19.gate2-research@2",
            symbol=gate1.symbol,
            report_period=gate1.report_period,
            thesis_headline=str(
                parsed.get("thesis_headline", f"{gate1.symbol} {gate1.report_period} 财报研究")
            ).strip(),
            summary=str(parsed.get("summary", "")).strip()
            or "模型未返回摘要正文，请人工核对原始输出。",
            stance=stance,
            suggested_action=suggested_action,
            bullish_points=bullish_points or ("请人工复核核心财务指标趋势",),
            risk_points=risk_points or ("需关注行业竞争与宏观波动风险",),
            claims=tuple(claims),
            citation_check_passed=len(warnings) == 0,
            citation_warnings=tuple(warnings),
            requested_model=reply.requested_model,
            actual_provider=reply.actual_provider,
            actual_model=reply.actual_model,
            base_url=reply.base_url,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cached_tokens=reply.cached_tokens,
            cost_source="UNKNOWN",
            latency_ms=reply.latency_ms,
            prompt_cas_key=prompt_cas_key,
            response_cas_key=response_cas_key,
            gate1_artifact_sha256=gate1_artifact_sha,
            valuation=valuation_dict,
        )

    def _run_gate3_decision_plan(
        self,
        gate1: Gate1EvidencePayload,
        gate2: Gate2ResearchPayload,
        initial_cash: Decimal,
        gate2_artifact_sha: str,
    ) -> Gate3DecisionPlanPayload:
        as_of_date = self.clock().astimezone(_SHANGHAI_TZ).date()
        effective_cfg = self.ips_config or IPSGovernanceConfig()
        bundle = build_formal_gate3_bundle(
            gate1,
            gate2,
            PortfolioPositionContext(cash_cny=initial_cash),
            valuation=gate2.valuation,
            config=effective_cfg,
            as_of_date=as_of_date,
        )
        checks = tuple(
            f"{c.family}.{c.rule_id} [{c.outcome}]: {c.detail}" for c in bundle.family_checks
        )
        price = _parse_decimal(gate1.market_price.price_cny, "market_price.price_cny")
        invalidation_primary = (
            bundle.invalidation_triggers[0]
            if bundle.invalidation_triggers
            else "下一期季报核心盈利或现金流显著恶化时，研究论点失效"
        )
        return Gate3DecisionPlanPayload(
            schema_version="t19.gate3-decision-plan@2",
            symbol=gate1.symbol,
            action=bundle.selected_action,
            target_shares=bundle.target_shares,
            reference_price_cny=str(_quant2(price)),
            estimated_notional_cny=bundle.estimated_notional_cny,
            estimated_commission_cny=bundle.estimated_commission_cny,
            cash_before_cny=str(_quant2(initial_cash)),
            cash_after_estimate_cny=bundle.cash_after_estimate_cny,
            position_weight_pct=bundle.post_single_weight_pct,
            max_position_pct=str(_quant2(effective_cfg.max_single_position_pct)),
            risk_outcome=bundle.overall_governance_outcome,
            risk_checks=checks,
            stop_loss_rule=(
                f"影子风控复评线：{bundle.price_zones.review_stop_cny} 元"
                f"（依据：{bundle.price_zones.basis}）"
            ),
            invalidation_condition=invalidation_primary,
            rationale=(
                f"基于 Gate 2 已人工核验研究结论（{gate2.stance} / {gate2.thesis_headline}），"
                f"经 V1 四类 IPS 政策评估（信念 {bundle.conviction} / "
                f"置信度 {bundle.confidence}），"
                f"选定动作 {bundle.selected_action}（目标 {bundle.target_shares} 股）。"
            ),
            gate2_artifact_sha256=gate2_artifact_sha,
            governance_bundle=bundle.model_dump(mode="json"),
        )

    def _run_gate4_action_ledger(
        self,
        gate3: Gate3DecisionPlanPayload,
        *,
        approved_gate3_event_id: str,
        gate3_artifact_sha: str,
        booked_at: datetime,
        human_override: dict[str, Any] | None = None,
    ) -> Gate4ActionLedgerPayload:
        effective_cfg = self.ips_config or IPSGovernanceConfig()
        cash_before = _parse_decimal(gate3.cash_before_cny, "cash_before_cny")
        fill_price = _parse_decimal(gate3.reference_price_cny, "reference_price_cny")
        expected_notional = _parse_decimal(gate3.estimated_notional_cny, "estimated_notional_cny")
        expected_commission = _parse_decimal(
            gate3.estimated_commission_cny, "estimated_commission_cny"
        )
        if gate3.action == "BUY" and gate3.target_shares > 0 and gate3.risk_outcome == "PASS":
            side: Literal["BUY", "NO_TRADE"] = "BUY"
            filled_shares = gate3.target_shares
            gross = _quant2(fill_price * Decimal(filled_shares))
            commission = _quant2(
                max(
                    effective_cfg.min_commission_cny,
                    _quant2(gross * effective_cfg.commission_rate),
                )
            )
            if gross != expected_notional or commission != expected_commission:
                raise ValueError(
                    f"Gate 4 accounting mismatch: gross={gross} vs {expected_notional}, "
                    f"commission={commission} vs {expected_commission}"
                )
            stamp_duty = Decimal("0.00")
            total_cost = _quant2(gross + commission + stamp_duty)
            cash_after = _quant2(cash_before - total_cost)
            if cash_after < 0:
                raise ValueError(f"Gate 4 negative cash refused: {cash_after} CNY")
            avg_cost: str | None = str(
                (total_cost / Decimal(filled_shares)).quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP)
            )
            equity_after = _quant2(cash_after + gross)
        else:
            side = "NO_TRADE"
            filled_shares = 0
            gross = Decimal("0.00")
            commission = Decimal("0.00")
            stamp_duty = Decimal("0.00")
            total_cost = Decimal("0.00")
            cash_after = _quant2(cash_before)
            avg_cost = None
            equity_after = _quant2(cash_before)

        schema_ver: Literal["t19.gate4-action-ledger@1", "t19.gate4-action-ledger@2"] = (
            "t19.gate4-action-ledger@2"
            if human_override is not None
            else "t19.gate4-action-ledger@1"
        )
        return Gate4ActionLedgerPayload(
            schema_version=schema_ver,
            shadow_order_id=f"shord-{uuid4().hex[:12]}",
            shadow_fill_id=f"shfill-{uuid4().hex[:12]}",
            ledger_event_id=f"shled-{uuid4().hex[:12]}",
            approved_gate3_event_id=approved_gate3_event_id,
            symbol=gate3.symbol,
            side=side,
            filled_shares=filled_shares,
            fill_price_cny=str(_quant2(fill_price)),
            gross_amount_cny=str(gross),
            commission_cny=str(commission),
            stamp_duty_cny=str(stamp_duty),
            total_cost_cny=str(total_cost),
            cash_before_cny=str(_quant2(cash_before)),
            cash_after_cny=str(cash_after),
            shares_before=0,
            shares_after=filled_shares,
            avg_cost_cny=avg_cost,
            equity_after_cny=str(equity_after),
            booked_at=booked_at,
            gate3_artifact_sha256=gate3_artifact_sha,
            human_override=human_override,
        )
