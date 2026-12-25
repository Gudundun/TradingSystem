"""Standard read-only pluggable ports for IDEA-005 V2 (PROPOSED).

This module is a pure standard-library port of the IDEA-005 research ports
(Batch 5 · PR-B5-1).  It defines three explicit data-input contracts so that
upstream engineering pipelines (paid historical consensus, structured
news/report extraction, or cross-IDEA context snapshots) can plug into the
expectation engine without rewriting the core valuation/expectation code:

1. ``ExternalConsensusPort`` (Branch A):
   - Default implementation ``NullFreeConsensusAdapter`` honestly returns
     ``NOT_TESTABLE / NO_FREE_HISTORICAL_CONSENSUS`` and never fabricates a
     historical consensus from current aggregate web pages.
   - ``validate_consensus_vintages`` enforces fiscal_year, currency,
     eps_basis, analyst_id, and strict PIT ``issued_at < cutoff``.

2. ``NewsExpectationPort`` (Branch B2-a & future structured news/report feed):
   - Default implementation ``NoticeAndManualExpectationAdapter`` consumes
     already-available official disclosures (Eastmoney earnings guidance
     ``RPT_PUBLIC_OP_NEWPREDICT``, optional announcements, and manual clues).
   - Enforces strict PIT (``published_at < as_of_date``), explicit
     ``source_tier`` (``OFFICIAL_DISCLOSURE`` / ``UNVERIFIED_PUBLIC_FEED`` /
     ``HUMAN_MANUAL_NOTE``), ``verified=False`` for unverified news, and
     ``dedup_group_id`` deduplication so ten media reprints of one guidance
     announcement never inflate independent sample count.

3. ``ContextAnchorPort`` (Read-only cross-IDEA context):
   - Default implementation ``LocalSnapshotContextAdapter`` reads existing
     local snapshots from IDEA-007 (10Y bond yield / ERP), IDEA-006 (Pack D
     industry supply ledger with honest sign-off status), IDEA-008 (Wyckoff
     position / state / hard supply), and IDEA-001 (Ch4 earnings gaps).
   - Any missing or unsigned upstream degrades gracefully to ``UNKNOWN`` or
     ``UNVERIFIED_TEMPLATE`` without blocking core computation.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast, runtime_checkable

__all__ = [
    "ALLOWED_DIRECTIONS",
    "ALLOWED_EPS_BASES",
    "PORT_SCHEMA",
    "SOURCE_TIERS",
    "ConsensusFetchResult",
    "ContextAnchorBundle",
    "ContextAnchorPort",
    "ExpectationSignalEvent",
    "ExternalConsensusPort",
    "ForecastVintageRecord",
    "LocalSnapshotContextAdapter",
    "NewsExpectationPort",
    "NewsExpectationResult",
    "NoticeAndManualExpectationAdapter",
    "NullFreeConsensusAdapter",
    "SourceTier",
    "classify_guidance_direction",
    "deduplicate_and_pit_filter_signals",
    "extract_pct_range_from_text",
    "validate_consensus_vintages",
]

PORT_SCHEMA = "idea005.ports@0.2"
SOURCE_TIERS = frozenset({"OFFICIAL_DISCLOSURE", "UNVERIFIED_PUBLIC_FEED", "HUMAN_MANUAL_NOTE"})
ALLOWED_EPS_BASES = frozenset({"BASIC", "DILUTED", "ADJUSTED", "DEDUCTED"})
ALLOWED_DIRECTIONS = frozenset({"POSITIVE", "NEGATIVE", "NEUTRAL", "MIXED", "UNKNOWN"})

SourceTier = Literal["OFFICIAL_DISCLOSURE", "UNVERIFIED_PUBLIC_FEED", "HUMAN_MANUAL_NOTE"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _norm_date(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    head = text[:10].replace("/", "-")
    try:
        return date.fromisoformat(head).isoformat()
    except ValueError:
        return None


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        val = float(value)
        return val if math.isfinite(val) else None
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace("%", "")
        if not text:
            return None
        try:
            val = float(text)
        except ValueError:
            return None
        return val if math.isfinite(val) else None
    return None


def _normalize_pct_ratio(value: float | None) -> float | None:
    """Convert Eastmoney percentage numbers (e.g. 1.4908 for 1.4908% or 45.0 for 45%)
    to decimal ratios.  Caller should only use for fields known to be reported
    in percentage points (like ``cn_10y`` or ``ADD_AMP_LOWER``)."""

    if value is None or not math.isfinite(value):
        return None
    return value / 100.0


# ---------------------------------------------------------------------------
# Port 1: ExternalConsensusPort (Branch A)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ForecastVintageRecord:
    symbol: str
    analyst_id: str
    broker: str
    issued_at: str  # YYYY-MM-DD or ISO datetime
    issued_precision: Literal["DATE", "DATETIME"]
    fiscal_year: int
    currency: str
    eps_basis: str
    eps_forecast: float
    source_usage: str = "UNSPECIFIED"

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "analyst_id": self.analyst_id,
            "broker": self.broker,
            "issued_at": self.issued_at,
            "issued_precision": self.issued_precision,
            "fiscal_year": self.fiscal_year,
            "currency": self.currency,
            "eps_basis": self.eps_basis,
            "eps_forecast": self.eps_forecast,
            "source_usage": self.source_usage,
        }


@dataclass(frozen=True)
class ConsensusFetchResult:
    status: Literal["NOT_TESTABLE", "AVAILABLE", "ERROR"]
    reason: str
    adapter_name: str
    records: tuple[ForecastVintageRecord, ...] = ()
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "port": "ExternalConsensusPort",
            "status": self.status,
            "reason": self.reason,
            "adapter_name": self.adapter_name,
            "record_count": len(self.records),
            "note": self.note,
        }


@runtime_checkable
class ExternalConsensusPort(Protocol):
    """Pluggable interface for historical analyst consensus vintages."""

    adapter_name: str

    def fetch_vintages(
        self,
        symbol: str,
        *,
        as_of_date: str,
        fiscal_year: int | None = None,
    ) -> ConsensusFetchResult: ...


class NullFreeConsensusAdapter:
    """Honest default adapter when no licensed historical consensus feed exists."""

    adapter_name = "NullFreeConsensusAdapter"

    def fetch_vintages(
        self,
        symbol: str,
        *,
        as_of_date: str,
        fiscal_year: int | None = None,
    ) -> ConsensusFetchResult:
        return ConsensusFetchResult(
            status="NOT_TESTABLE",
            reason="NO_FREE_HISTORICAL_CONSENSUS",
            adapter_name=self.adapter_name,
            records=(),
            note=(
                f"{symbol}（截点 {as_of_date}）：当前零付费环境下无可靠历史分析师逐份一致预期库，"
                "诚实标为 NOT_TESTABLE，严禁使用当前网页聚合页倒推历史共识。"
            ),
        )


def validate_consensus_vintages(
    records: Sequence[ForecastVintageRecord],
    *,
    expected_symbol: str,
    expected_fiscal_year: int,
    expected_currency: str,
    expected_eps_basis: str,
    as_of_date: str,
) -> dict[str, Any]:
    """Validate PIT and caliber consistency for future plugged-in consensus feeds."""

    cutoff = _norm_date(as_of_date)
    if cutoff is None:
        raise ValueError(f"invalid as_of_date: {as_of_date!r}")

    kept: list[ForecastVintageRecord] = []
    rejected: list[dict[str, Any]] = []
    for rec in records:
        if rec.symbol != expected_symbol:
            rejected.append({"analyst_id": rec.analyst_id, "reason": "SYMBOL_MISMATCH"})
            continue
        if rec.fiscal_year != expected_fiscal_year:
            rejected.append({"analyst_id": rec.analyst_id, "reason": "FISCAL_YEAR_MISMATCH"})
            continue
        if rec.currency.upper() != expected_currency.upper():
            rejected.append({"analyst_id": rec.analyst_id, "reason": "CURRENCY_MISMATCH"})
            continue
        if (
            rec.eps_basis.upper() != expected_eps_basis.upper()
            or rec.eps_basis.upper() not in ALLOWED_EPS_BASES
        ):
            rejected.append({"analyst_id": rec.analyst_id, "reason": "EPS_BASIS_MISMATCH"})
            continue
        issued = _norm_date(rec.issued_at)
        if issued is None or issued >= cutoff:
            rejected.append(
                {"analyst_id": rec.analyst_id, "reason": "PIT_EXCLUDED_ON_OR_AFTER_CUTOFF"}
            )
            continue
        if not math.isfinite(rec.eps_forecast):
            rejected.append({"analyst_id": rec.analyst_id, "reason": "NON_FINITE_EPS"})
            continue
        kept.append(rec)

    return {
        "kept": kept,
        "rejected": rejected,
        "kept_count": len(kept),
        "rejected_count": len(rejected),
    }


# ---------------------------------------------------------------------------
# Port 2: NewsExpectationPort (Company guidance + future news/report extraction)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExpectationSignalEvent:
    event_id: str
    symbol: str
    published_at: str  # YYYY-MM-DD strict PIT notice/publish date
    report_period: str | None  # YYYY-MM-DD for earnings guidance
    source_tier: SourceTier
    source_name: str
    verified: bool
    dedup_group_id: str
    catalyst_type: str  # COMPANY_GUIDANCE / NEWS_EXPECTATION / RESEARCH_EXTRACT / MANUAL_CLUE
    title: str
    direction: str  # POSITIVE / NEGATIVE / NEUTRAL / MIXED / UNKNOWN
    predict_type: str | None = None
    yoy_low: float | None = None  # decimal ratio e.g. 0.40 = +40%
    yoy_high: float | None = None
    profit_low_cny: float | None = None
    profit_high_cny: float | None = None
    summary: str = ""
    raw_ref: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "symbol": self.symbol,
            "published_at": self.published_at,
            "report_period": self.report_period,
            "source_tier": self.source_tier,
            "source_name": self.source_name,
            "verified": self.verified,
            "dedup_group_id": self.dedup_group_id,
            "catalyst_type": self.catalyst_type,
            "title": self.title,
            "direction": self.direction,
            "predict_type": self.predict_type,
            "yoy_low": self.yoy_low,
            "yoy_high": self.yoy_high,
            "profit_low_cny": self.profit_low_cny,
            "profit_high_cny": self.profit_high_cny,
            "summary": self.summary,
            "raw_ref": self.raw_ref,
        }


@dataclass(frozen=True)
class NewsExpectationResult:
    status: Literal["AVAILABLE", "EMPTY", "DEGRADED_PLACEHOLDER"]
    adapter_name: str
    events: tuple[ExpectationSignalEvent, ...]
    raw_count: int
    dedup_dropped_count: int
    pit_excluded_count: int
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "port": "NewsExpectationPort",
            "status": self.status,
            "adapter_name": self.adapter_name,
            "raw_count": self.raw_count,
            "kept_unique_count": len(self.events),
            "dedup_dropped_count": self.dedup_dropped_count,
            "pit_excluded_count": self.pit_excluded_count,
            "note": self.note,
        }


@runtime_checkable
class NewsExpectationPort(Protocol):
    """Pluggable interface for company guidance, announcements, and future
    structured news/broker-report expectation feeds."""

    adapter_name: str

    def fetch_signals(
        self,
        symbol: str,
        *,
        as_of_date: str,
    ) -> NewsExpectationResult: ...


_POS_GUIDANCE_TOKENS = ("预增", "略增", "续盈", "扭亏")
_NEG_GUIDANCE_TOKENS = ("预减", "略减", "首亏", "续亏", "增亏", "减亏", "预亏")
_PCT_RANGE_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%?\s*[至到~—–\-]\s*([+-]?\d+(?:\.\d+)?)\s*%")


def classify_guidance_direction(
    predict_type: str | None,
    yoy_low: float | None,
    yoy_high: float | None,
) -> str:
    ptype = (predict_type or "").strip()
    if any(tok in ptype for tok in _POS_GUIDANCE_TOKENS):
        if "扭亏" in ptype or (yoy_low is None or yoy_low >= -0.05):
            return "POSITIVE"
    if any(tok in ptype for tok in _NEG_GUIDANCE_TOKENS):
        if "减亏" in ptype and yoy_low is not None and yoy_low > 0:
            return "MIXED"
        return "NEGATIVE"
    if yoy_low is not None and yoy_high is not None:
        mid = (yoy_low + yoy_high) / 2.0
        if mid >= 0.10:
            return "POSITIVE"
        if mid <= -0.10:
            return "NEGATIVE"
        return "NEUTRAL"
    return "UNKNOWN"


def extract_pct_range_from_text(text: str | None) -> tuple[float | None, float | None]:
    """Fallback parser if structured amplitude columns are absent."""
    if not text:
        return None, None
    match = _PCT_RANGE_RE.search(text)
    if not match:
        return None, None
    lo = _to_float(match.group(1))
    hi = _to_float(match.group(2))
    if lo is None or hi is None:
        return None, None
    # Distinguish decrease phrasing if unsigned
    prefix = text[max(0, match.start() - 12) : match.start()]
    if ("下降" in prefix or "减少" in prefix) and lo > 0 and hi > 0:
        lo, hi = -hi, -lo
    return min(lo, hi) / 100.0, max(lo, hi) / 100.0


def deduplicate_and_pit_filter_signals(
    raw_events: Sequence[ExpectationSignalEvent],
    *,
    as_of_date: str,
) -> tuple[list[ExpectationSignalEvent], int, int]:
    """Strict PIT (``published_at < as_of_date``) + deduplication by ``dedup_group_id``.

    Priority when deduplicating the same ``dedup_group_id``:
    ``OFFICIAL_DISCLOSURE`` > ``HUMAN_MANUAL_NOTE`` > ``UNVERIFIED_PUBLIC_FEED``,
    then earliest ``published_at``.  Prevents multiple news reprints of the
    same company guidance from inflating independent sample counts.
    """

    cutoff = _norm_date(as_of_date)
    if cutoff is None:
        raise ValueError(f"invalid as_of_date: {as_of_date!r}")

    tier_rank = {
        "OFFICIAL_DISCLOSURE": 0,
        "HUMAN_MANUAL_NOTE": 1,
        "UNVERIFIED_PUBLIC_FEED": 2,
    }
    pit_excluded = 0
    eligible: list[ExpectationSignalEvent] = []
    for ev in raw_events:
        if ev.source_tier not in SOURCE_TIERS:
            pit_excluded += 1
            continue
        pub = _norm_date(ev.published_at)
        if pub is None or pub >= cutoff:
            pit_excluded += 1
            continue
        eligible.append(ev)

    eligible.sort(
        key=lambda e: (
            tier_rank.get(e.source_tier, 9),
            e.published_at,
            e.event_id,
        )
    )
    seen_groups: set[str] = set()
    kept: list[ExpectationSignalEvent] = []
    dedup_dropped = 0
    for ev in eligible:
        if ev.dedup_group_id in seen_groups:
            dedup_dropped += 1
            continue
        seen_groups.add(ev.dedup_group_id)
        kept.append(ev)

    kept.sort(key=lambda e: (e.published_at, e.report_period or ""), reverse=True)
    return kept, dedup_dropped, pit_excluded


class NoticeAndManualExpectationAdapter:
    """Default adapter backed by Eastmoney public guidance + optional manual/news records."""

    adapter_name = "NoticeAndManualExpectationAdapter"

    def __init__(
        self,
        guidance_by_symbol: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        extra_events_by_symbol: Mapping[str, Sequence[ExpectationSignalEvent]] | None = None,
    ) -> None:
        self._guidance = guidance_by_symbol or {}
        self._extra = extra_events_by_symbol or {}

    def fetch_signals(
        self,
        symbol: str,
        *,
        as_of_date: str,
    ) -> NewsExpectationResult:
        raw_events: list[ExpectationSignalEvent] = []
        for idx, row in enumerate(self._guidance.get(symbol, ())):
            notice_date = _norm_date(row.get("notice_date") or row.get("NOTICE_DATE"))
            if not notice_date:
                continue
            report_date = _norm_date(row.get("report_date") or row.get("REPORT_DATE"))
            predict_type = (
                str(row.get("predict_type") or row.get("PREDICT_TYPE") or "").strip() or None
            )
            content = str(row.get("predict_content") or row.get("PREDICT_CONTENT") or "").strip()

            amp_lo = _normalize_pct_ratio(
                _to_float(
                    row.get("add_amp_lower") if "add_amp_lower" in row else row.get("ADD_AMP_LOWER")
                )
            )
            amp_hi = _normalize_pct_ratio(
                _to_float(
                    row.get("add_amp_upper") if "add_amp_upper" in row else row.get("ADD_AMP_UPPER")
                )
            )
            if amp_lo is None and amp_hi is None:
                amp_lo, amp_hi = extract_pct_range_from_text(content)
            elif amp_lo is not None and amp_hi is None:
                amp_hi = amp_lo
            elif amp_hi is not None and amp_lo is None:
                amp_lo = amp_hi
            if amp_lo is not None and amp_hi is not None and amp_lo > amp_hi:
                amp_lo, amp_hi = amp_hi, amp_lo

            amt_lo = _to_float(
                row.get("predict_amt_lower")
                if "predict_amt_lower" in row
                else row.get("PREDICT_AMT_LOWER")
            )
            amt_hi = _to_float(
                row.get("predict_amt_upper")
                if "predict_amt_upper" in row
                else row.get("PREDICT_AMT_UPPER")
            )
            if amt_lo is not None and amt_hi is not None and amt_lo > amt_hi:
                amt_lo, amt_hi = amt_hi, amt_lo

            direction = classify_guidance_direction(predict_type, amp_lo, amp_hi)
            dedup_key = f"GUIDANCE|{symbol}|{report_date or 'NA'}|{predict_type or 'NA'}"
            raw_events.append(
                ExpectationSignalEvent(
                    event_id=f"em_guid_{symbol}_{notice_date}_{idx}",
                    symbol=symbol,
                    published_at=notice_date,
                    report_period=report_date,
                    source_tier="OFFICIAL_DISCLOSURE",
                    source_name="eastmoney.RPT_PUBLIC_OP_NEWPREDICT",
                    verified=False,  # official disclosure, impact still unverified
                    dedup_group_id=dedup_key,
                    catalyst_type="COMPANY_GUIDANCE",
                    title=f"{report_date or ''} 业绩预告：{predict_type or '未标注类型'}".strip(),
                    direction=direction,
                    predict_type=predict_type,
                    yoy_low=amp_lo,
                    yoy_high=amp_hi,
                    profit_low_cny=amt_lo,
                    profit_high_cny=amt_hi,
                    summary=content[:200],
                    raw_ref=f"RPT_PUBLIC_OP_NEWPREDICT:{symbol}:{report_date or notice_date}",
                )
            )

        for ev in self._extra.get(symbol, ()):
            raw_events.append(ev)

        kept, dedup_dropped, pit_excluded = deduplicate_and_pit_filter_signals(
            raw_events, as_of_date=as_of_date
        )
        status: Literal["AVAILABLE", "EMPTY", "DEGRADED_PLACEHOLDER"]
        if kept:
            status = "AVAILABLE"
        elif raw_events:
            status = "EMPTY"
        else:
            status = "DEGRADED_PLACEHOLDER"

        note = (
            "当前已接入东财公开业绩预告（COMPANY_GUIDANCE，严格公告日 PIT 与同源去重）；"
            "通用新闻/研报结构化预期抽取槽位已就绪，待上游新闻前置工程达标后直插。"
        )
        return NewsExpectationResult(
            status=status,
            adapter_name=self.adapter_name,
            events=tuple(kept),
            raw_count=len(raw_events),
            dedup_dropped_count=dedup_dropped,
            pit_excluded_count=pit_excluded,
            note=note,
        )


# ---------------------------------------------------------------------------
# Port 3: ContextAnchorPort (Read-only IDEA-007 / 006 / 008 / 001 context)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ContextAnchorBundle:
    symbol: str
    as_of_date: str
    macro_status: str  # AVAILABLE / UNKNOWN
    rf_10y: float | None  # decimal ratio, e.g. 0.014908
    erp_earnings: float | None  # decimal ratio, e.g. 0.062381
    erp_pctl_5y: float | None
    macro_date: str | None
    supply_status: str  # SIGNED_OFF / UNVERIFIED_TEMPLATE / NOT_MAPPED / UNKNOWN
    supply_sector: str | None
    supply_stage: str | None
    supply_stage_cn: str | None
    balance_quarter_label: str | None
    supply_signed_off: bool
    wyckoff_status: str  # AVAILABLE / UNKNOWN
    wyckoff_as_of: str | None
    wyckoff_state_cn: str | None
    wyckoff_position: int | None
    wyckoff_position_label: str | None
    wyckoff_latest_bar_code: str | None
    wyckoff_latest_bar_label: str | None
    wyckoff_hard_supply_direction: str | None
    wyckoff_hard_supply_summary: str | None
    earnings_gap_status: str  # AVAILABLE / UNKNOWN
    recent_earnings_gaps: tuple[dict[str, Any], ...] = ()
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "port": "ContextAnchorPort",
            "symbol": self.symbol,
            "as_of_date": self.as_of_date,
            "macro": {
                "status": self.macro_status,
                "date": self.macro_date,
                "rf_10y": self.rf_10y,
                "erp_earnings": self.erp_earnings,
                "erp_pctl_5y": self.erp_pctl_5y,
            },
            "industry_supply": {
                "status": self.supply_status,
                "sector": self.supply_sector,
                "stage": self.supply_stage,
                "stage_cn": self.supply_stage_cn,
                "balance_quarter_label": self.balance_quarter_label,
                "signed_off": self.supply_signed_off,
            },
            "wyckoff": {
                "status": self.wyckoff_status,
                "as_of": self.wyckoff_as_of,
                "state_cn": self.wyckoff_state_cn,
                "position": self.wyckoff_position,
                "position_label": self.wyckoff_position_label,
                "latest_bar_code": self.wyckoff_latest_bar_code,
                "latest_bar_label": self.wyckoff_latest_bar_label,
                "hard_supply_direction": self.wyckoff_hard_supply_direction,
                "hard_supply_summary": self.wyckoff_hard_supply_summary,
            },
            "earnings_gaps": {
                "status": self.earnings_gap_status,
                "count": len(self.recent_earnings_gaps),
                "items": list(self.recent_earnings_gaps),
            },
            "notes": list(self.notes),
        }


@runtime_checkable
class ContextAnchorPort(Protocol):
    """Read-only context anchor across IDEA-007 / 006 / 008 / 001."""

    adapter_name: str

    def load_context(
        self,
        symbol: str,
        *,
        as_of_date: str,
        supply_sector: str | None = None,
    ) -> ContextAnchorBundle: ...


def _safe_load_json(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
        return cast(dict[str, Any], data) if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _normalize_bond_yield(raw: float | None) -> float | None:
    """Convert bond yield / ERP safely: >0.35 means percentage points (1.49 -> 0.0149)."""
    if raw is None or not math.isfinite(raw):
        return None
    if abs(raw) > 0.35:
        return raw / 100.0
    return raw


class LocalSnapshotContextAdapter:
    """Read-only loader for existing cross-IDEA JSON snapshots (graceful degradation)."""

    adapter_name = "LocalSnapshotContextAdapter"

    def __init__(
        self,
        *,
        macro_path: Path | None = None,
        supply_ledger_path: Path | None = None,
        wyckoff_path: Path | None = None,
        screening_v4_path: Path | None = None,
    ) -> None:
        self._macro = _safe_load_json(macro_path)
        self._supply = _safe_load_json(supply_ledger_path)
        self._wyckoff = _safe_load_json(wyckoff_path)
        self._screening = _safe_load_json(screening_v4_path)

    @classmethod
    def from_default_workspace_paths(
        cls,
        *,
        workspace_root: str | Path | None = None,
    ) -> LocalSnapshotContextAdapter:
        """Best-effort loader for locally mirrored cross-IDEA snapshots.

        The mainline repository never hardcodes external drive paths: callers
        pass ``workspace_root`` or set ``TRADING_SYSTEM_RESEARCH_WORKSPACES``.
        When neither is available every snapshot degrades gracefully to UNKNOWN.
        """

        root_raw = workspace_root or os.environ.get("TRADING_SYSTEM_RESEARCH_WORKSPACES")
        if not root_raw:
            return cls()
        idea_root = Path(root_raw)
        return cls(
            macro_path=idea_root / "IDEA-007" / "outputs" / "macro_cycle_2010_2026.json",
            supply_ledger_path=idea_root / "IDEA-006" / "configs" / "industry_supply_ledger.json",
            wyckoff_path=idea_root
            / "IDEA-008"
            / "outputs"
            / "wyckoff_m25_workbench_2026_12_23.json",
            screening_v4_path=idea_root
            / "IDEA-001"
            / "outputs"
            / "stock_selector_v4_2026_12_15.json",
        )

    def load_context(
        self,
        symbol: str,
        *,
        as_of_date: str,
        supply_sector: str | None = None,
    ) -> ContextAnchorBundle:
        notes: list[str] = []

        # 1. Macro 10Y bond yield & ERP (IDEA-007)
        macro_status = "UNKNOWN"
        rf_10y: float | None = None
        erp_earnings: float | None = None
        erp_pctl_5y: float | None = None
        macro_date: str | None = None
        if self._macro:
            latest = self._macro.get("latest")
            if isinstance(latest, Mapping):
                m_date = _norm_date(latest.get("date"))
                if m_date is None or m_date <= as_of_date:
                    rf_10y = _normalize_bond_yield(_to_float(latest.get("cn_10y")))
                    erp_earnings = _normalize_bond_yield(_to_float(latest.get("erp_earnings")))
                    erp_pctl_5y = _to_float(latest.get("erp_earnings_pctl_5y"))
                    macro_date = m_date
                    if rf_10y is not None:
                        macro_status = "AVAILABLE"
                else:
                    notes.append(
                        f"宏观快照日期 {m_date} 晚于截点 {as_of_date}，"
                        "按 PIT 降级为静态参考贴现率。"
                    )
        if macro_status != "AVAILABLE":
            notes.append("未加载到有效宏观慢时钟 10Y 国债收益率，动态利率锚回落静态配置。")

        # 2. Industry supply ledger (IDEA-006 Pack D)
        supply_status = "NOT_MAPPED" if supply_sector is None else "UNKNOWN"
        supply_stage: str | None = None
        supply_stage_cn: str | None = None
        balance_quarter_label: str | None = None
        supply_signed_off = False
        if supply_sector and self._supply:
            inds = self._supply.get("industries")
            entry = inds.get(supply_sector) if isinstance(inds, Mapping) else None
            if isinstance(entry, Mapping):
                supply_stage = str(entry.get("supply_stage") or "") or None
                supply_stage_cn = str(entry.get("supply_stage_label_cn") or "") or None
                balance_quarter_label = str(entry.get("balance_quarter_label") or "") or None
                signoff_raw = entry.get("human_signoff")
                supply_signed_off = bool(
                    signoff_raw is True
                    or (
                        isinstance(signoff_raw, str)
                        and signoff_raw.upper() in {"SIGNED", "APPROVED", "CONFIRMED"}
                    )
                )
                supply_status = "SIGNED_OFF" if supply_signed_off else "UNVERIFIED_TEMPLATE"
                if not supply_signed_off:
                    notes.append(
                        f"包 D 产业供需（{supply_sector}）当前为未签认模板"
                        f"（{supply_stage_cn or '未知'}），"
                        "仅作提前 3~6 个月定价只读提醒，不作正式门禁。"
                    )

        # 3. Wyckoff + hard supply (IDEA-008)
        wyckoff_status = "UNKNOWN"
        wyckoff_as_of: str | None = None
        wyckoff_state_cn: str | None = None
        wyckoff_position: int | None = None
        wyckoff_position_label: str | None = None
        wyckoff_latest_bar_code: str | None = None
        wyckoff_latest_bar_label: str | None = None
        wyckoff_hard_supply_direction: str | None = None
        wyckoff_hard_supply_summary: str | None = None
        if self._wyckoff:
            items = self._wyckoff.get("user_symbols")
            if isinstance(items, list):
                matched = next(
                    (x for x in items if isinstance(x, Mapping) and x.get("symbol") == symbol),
                    None,
                )
                if isinstance(matched, Mapping):
                    analysis = matched.get("analysis")
                    latest = analysis.get("latest") if isinstance(analysis, Mapping) else None
                    w_date = (
                        _norm_date(latest.get("as_of")) if isinstance(latest, Mapping) else None
                    )
                    if isinstance(latest, Mapping) and (w_date is None or w_date <= as_of_date):
                        wyckoff_status = "AVAILABLE"
                        wyckoff_as_of = w_date
                        wyckoff_state_cn = str(latest.get("wyckoff_state_cn") or "") or None
                        pos = latest.get("position")
                        if isinstance(pos, Mapping):
                            p_val = pos.get("position")
                            wyckoff_position = int(p_val) if isinstance(p_val, int) else None
                            wyckoff_position_label = str(pos.get("label") or "") or None
                        lbar = latest.get("latest_bar")
                        if isinstance(lbar, Mapping):
                            wyckoff_latest_bar_code = str(lbar.get("code") or "") or None
                            wyckoff_latest_bar_label = str(lbar.get("label") or "") or None
                    hs = matched.get("hard_supply")
                    if isinstance(hs, Mapping):
                        wyckoff_hard_supply_direction = (
                            str(hs.get("direction") or hs.get("stance") or "") or None
                        )
                        wyckoff_hard_supply_summary = (
                            str(hs.get("summary_cn") or hs.get("stance_label_cn") or "") or None
                        )

        # 4. Ch4 earnings gaps (IDEA-001)
        earnings_gap_status = "UNKNOWN"
        recent_gaps: list[dict[str, Any]] = []
        if self._screening:
            stocks = self._screening.get("stocks")
            st = stocks.get(symbol) if isinstance(stocks, Mapping) else None
            if isinstance(st, Mapping):
                gaps = st.get("earnings_gaps")
                if isinstance(gaps, list):
                    earnings_gap_status = "AVAILABLE"
                    for g in gaps:
                        if not isinstance(g, Mapping):
                            continue
                        ev_day = _norm_date(g.get("event_day") or g.get("notice_date"))
                        if ev_day and ev_day <= as_of_date:
                            recent_gaps.append(
                                {
                                    "report_date": g.get("report_date"),
                                    "notice_date": g.get("notice_date"),
                                    "event_day": g.get("event_day"),
                                    "classification": g.get("classification") or g.get("gap_type"),
                                    "open_gap_pct": g.get("open_gap_pct"),
                                    "filled_5d": g.get("filled_5d"),
                                }
                            )

        return ContextAnchorBundle(
            symbol=symbol,
            as_of_date=as_of_date,
            macro_status=macro_status,
            rf_10y=rf_10y,
            erp_earnings=erp_earnings,
            erp_pctl_5y=erp_pctl_5y,
            macro_date=macro_date,
            supply_status=supply_status,
            supply_sector=supply_sector,
            supply_stage=supply_stage,
            supply_stage_cn=supply_stage_cn,
            balance_quarter_label=balance_quarter_label,
            supply_signed_off=supply_signed_off,
            wyckoff_status=wyckoff_status,
            wyckoff_as_of=wyckoff_as_of,
            wyckoff_state_cn=wyckoff_state_cn,
            wyckoff_position=wyckoff_position,
            wyckoff_position_label=wyckoff_position_label,
            wyckoff_latest_bar_code=wyckoff_latest_bar_code,
            wyckoff_latest_bar_label=wyckoff_latest_bar_label,
            wyckoff_hard_supply_direction=wyckoff_hard_supply_direction,
            wyckoff_hard_supply_summary=wyckoff_hard_supply_summary,
            earnings_gap_status=earnings_gap_status,
            recent_earnings_gaps=tuple(recent_gaps[-4:]),
            notes=tuple(notes),
        )
