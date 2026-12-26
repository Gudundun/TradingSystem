"""E5 ``event_price_loop@1.0`` data contracts, 6-state source enum & governance flags.

Hard invariants:
- Strictly enforces the 6-state source origin enum (never blends official filings,
  media archives, user-supplied items, uncollected windows, or honest empty states).
- Separates event structural classification from realized price-action feedback
  (never retroactively re-rates an event using post-event stock returns).
- Enforces polite sequential CNINFO fetch bounds (gap >= 0.4s, timeout <= 15s).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final

CONTRACT_SCHEMA: Final[str] = "event_price_loop@1.0"
MIN_REQUEST_GAP_S: Final[float] = 0.40
MAX_REQUEST_TIMEOUT_S: Final[float] = 15.0

EVENT_PRICE_LOOP_GOVERNANCE: Final[dict[str, Any]] = {
    "contract_schema": CONTRACT_SCHEMA,
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
    "broker_connected": False,
    "conclude_alone_allowed": False,
}


class SourceOrigin(StrEnum):
    """Exact 6-state source provenance enum required by E5 handoff contract."""

    SYSTEM_FETCHED_OFFICIAL = "SYSTEM_FETCHED_OFFICIAL"
    SYSTEM_FETCHED_MEDIA = "SYSTEM_FETCHED_MEDIA"
    USER_SUPPLIED_UNVERIFIED = "USER_SUPPLIED_UNVERIFIED"
    NOT_COLLECTED_YET = "NOT_COLLECTED_YET"
    NO_PUBLIC_CATALYST_FOUND = "NO_PUBLIC_CATALYST_FOUND"
    OFFICIAL_FILING_NONE_NEED_HUMAN_NEWS_CHECK = "OFFICIAL_FILING_NONE_NEED_HUMAN_NEWS_CHECK"


SOURCE_ORIGIN_CN: Final[dict[str, str]] = {
    SourceOrigin.SYSTEM_FETCHED_OFFICIAL.value: "系统抓取·官方原件",
    SourceOrigin.SYSTEM_FETCHED_MEDIA.value: "系统抓取·归档快讯",
    SourceOrigin.USER_SUPPLIED_UNVERIFIED.value: "人工补充·待核验",
    SourceOrigin.NOT_COLLECTED_YET.value: "尚未查证",
    SourceOrigin.NO_PUBLIC_CATALYST_FOUND.value: "双源核实·无公开催化",
    SourceOrigin.OFFICIAL_FILING_NONE_NEED_HUMAN_NEWS_CHECK.value: (
        "官方无实质公告·待人工补查新闻"
    ),
}

CATALYST_CLASS_CN: Final[dict[str, str]] = {
    "HARD_EVENT": "实质性事件公告",
    "SCHEDULED_DISCLOSURE": "计划性披露",
    "ROUTINE": "常规治理公告",
    "UNCLASSIFIED": "未分类",
}

PRICE_FEEDBACK_STATUS_CN: Final[dict[str, str]] = {
    "LEADER_FOLLOW_THROUGH": "盘面主升领涨反馈",
    "MODERATE_POSITIVE": "盘面温和走强反馈",
    "FALSE_BREAKOUT_FADE": "冲高回落/假突破反例",
    "WEAK_OR_NEGATIVE": "盘面走弱/无共振",
    "SHORT_FORWARD_WINDOW_LIVE": "实时短窗观察中（未满 20 交易日）",
    "MISSING_PRICE_BARS": "缺少本地行情日线",
}


@dataclass(frozen=True)
class FetchPolicy:
    """Bounded polite sequential fetch policy (concurrency is strictly 1)."""

    delay_s: float = 0.45
    jitter_s: float = 0.15
    timeout_s: float = 12.0
    page_size: int = 30
    max_pages: int = 5
    max_retries: int = 1
    backoff_s: tuple[float, ...] = (2.0,)

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> FetchPolicy:
        delay = max(MIN_REQUEST_GAP_S, float(cfg.get("delay_s", 0.45)))
        timeout = min(MAX_REQUEST_TIMEOUT_S, max(1.0, float(cfg.get("timeout_s", 12.0))))
        jitter = max(0.0, float(cfg.get("jitter_s", 0.15)))
        page_size = max(1, min(100, int(cfg.get("page_size", 30))))
        max_pages = max(1, int(cfg.get("max_pages", 5)))
        max_retries = max(0, int(cfg.get("max_retries", 1)))
        raw_backoff = cfg.get("backoff_s")
        backoff = (
            tuple(float(x) for x in raw_backoff)
            if isinstance(raw_backoff, list | tuple) and raw_backoff
            else (2.0,)
        )
        return cls(
            delay_s=delay,
            jitter_s=jitter,
            timeout_s=timeout,
            page_size=page_size,
            max_pages=max_pages,
            max_retries=max_retries,
            backoff_s=backoff,
        )


@dataclass(frozen=True)
class ClassifiedAnnouncement:
    """Structurally classified filing or media record (no impact opinion)."""

    event_id: str
    code: str
    name: str
    title: str
    published_date: str
    source_origin: SourceOrigin
    source_system: str
    tier: str
    tier_cn: str
    catalyst_class: str
    catalyst_class_cn: str
    action_tag: str
    action_label_cn: str
    matched_keyword: str | None = None
    url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "code": self.code,
            "name": self.name,
            "title": self.title,
            "published_date": self.published_date,
            "source_origin": self.source_origin.value,
            "source_origin_cn": SOURCE_ORIGIN_CN[self.source_origin.value],
            "source_system": self.source_system,
            "tier": self.tier,
            "tier_cn": self.tier_cn,
            "catalyst_class": self.catalyst_class,
            "catalyst_class_cn": self.catalyst_class_cn,
            "action_tag": self.action_tag,
            "action_label_cn": self.action_label_cn,
            "matched_keyword": self.matched_keyword,
            "url": self.url,
        }


@dataclass(frozen=True)
class WindowEnrichmentResult:
    """Reverse-loop verification outcome for one symbol & PIT date window."""

    code: str
    name: str
    window_start: str
    window_end: str
    as_of_date: str
    data_layer: str
    fetch_status: str
    evidence_status: SourceOrigin
    evidence_status_cn: str
    evidence_note_cn: str
    request_status: str
    hard_events: tuple[ClassifiedAnnouncement, ...] = ()
    scheduled_disclosures: tuple[ClassifiedAnnouncement, ...] = ()
    routine_filings: tuple[ClassifiedAnnouncement, ...] = ()
    media_hits: tuple[ClassifiedAnnouncement, ...] = ()
    conclusion_cn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            **EVENT_PRICE_LOOP_GOVERNANCE,
            "code": self.code,
            "name": self.name,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "as_of_date": self.as_of_date,
            "data_layer": self.data_layer,
            "fetch_status": self.fetch_status,
            "evidence_status": self.evidence_status.value,
            "evidence_status_cn": self.evidence_status_cn,
            "evidence_note_cn": self.evidence_note_cn,
            "request_status": self.request_status,
            "hard_event_count": len(self.hard_events),
            "scheduled_count": len(self.scheduled_disclosures),
            "routine_count": len(self.routine_filings),
            "media_hit_count": len(self.media_hits),
            "hard_events": [e.to_dict() for e in self.hard_events],
            "scheduled_disclosures": [e.to_dict() for e in self.scheduled_disclosures],
            "routine_filings": [e.to_dict() for e in self.routine_filings],
            "media_hits": [e.to_dict() for e in self.media_hits],
            "conclusion_cn": self.conclusion_cn,
        }


@dataclass(frozen=True)
class EventWindowSeed:
    """Forward-loop PIT seed emitted from official filings or archived media."""

    seed_id: str
    code: str
    name: str
    event_date: str
    title: str
    source_origin: SourceOrigin
    source_system: str
    catalyst_class: str
    action_tag: str
    action_label_cn: str
    scan_window_pre: int = -5
    scan_window_post: int = 30
    url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed_id": self.seed_id,
            "code": self.code,
            "name": self.name,
            "event_date": self.event_date,
            "title": self.title,
            "source_origin": self.source_origin.value,
            "source_origin_cn": SOURCE_ORIGIN_CN[self.source_origin.value],
            "source_system": self.source_system,
            "catalyst_class": self.catalyst_class,
            "catalyst_class_cn": CATALYST_CLASS_CN.get(self.catalyst_class, "未分类"),
            "action_tag": self.action_tag,
            "action_label_cn": self.action_label_cn,
            "recommended_scan_window": [self.scan_window_pre, self.scan_window_post],
            "url": self.url,
        }


@dataclass(frozen=True)
class ForwardPriceFeedback:
    """Independent price-action feedback axis for an EventWindowSeed (never alters event rating)."""

    seed_id: str
    code: str
    event_date: str
    latest_bar_date: str | None
    forward_bars_available: int
    feedback_status: str
    feedback_status_cn: str
    pre_5d_return_pct: float | None = None
    post_5d_return_pct: float | None = None
    post_20d_return_pct: float | None = None
    post_30d_return_pct: float | None = None
    peak_runup_pct: float | None = None
    max_drawdown_pct: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed_id": self.seed_id,
            "code": self.code,
            "event_date": self.event_date,
            "latest_bar_date": self.latest_bar_date,
            "forward_bars_available": self.forward_bars_available,
            "feedback_status": self.feedback_status,
            "feedback_status_cn": self.feedback_status_cn,
            "pre_5d_return_pct": self.pre_5d_return_pct,
            "post_5d_return_pct": self.post_5d_return_pct,
            "post_20d_return_pct": self.post_20d_return_pct,
            "post_30d_return_pct": self.post_30d_return_pct,
            "peak_runup_pct": self.peak_runup_pct,
            "max_drawdown_pct": self.max_drawdown_pct,
            "metadata": dict(self.metadata),
        }
