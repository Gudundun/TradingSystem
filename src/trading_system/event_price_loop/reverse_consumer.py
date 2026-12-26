"""Reverse loop consumer (price anomaly / case window -> L1 local -> L2 CNINFO -> L3 honest empty).

Strictly enforces:
- PIT truncation: only filings/media inside ``[window_start, min(window_end, as_of_date)]``.
- Default offline execution (``allow_live_fetch=False``): zero network unless explicitly requested.
- Idempotent append-only event merging by stable ``event_id``.
- Never closes open enrichment requests when official filings are 0 (keeps ``OPEN``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from trading_system.event_price_loop.classifier import (
    build_conclusion_zh,
    classify_announcement_title,
    classify_source_state,
    load_m35_rules,
    stable_event_id,
)
from trading_system.event_price_loop.cninfo_client import (
    PoliteHttpClient,
    fetch_cninfo_announcements_window,
)
from trading_system.event_price_loop.models import (
    SOURCE_ORIGIN_CN,
    ClassifiedAnnouncement,
    FetchPolicy,
    SourceOrigin,
    WindowEnrichmentResult,
)


def _to_classified(
    raw: Mapping[str, Any],
    *,
    default_code: str,
    default_name: str,
    origin: SourceOrigin,
    rules: Mapping[str, Any],
) -> ClassifiedAnnouncement | None:
    title = str(raw.get("title") or "").strip()
    pub = str(raw.get("published_date") or raw.get("event_date") or "").strip()[:10]
    if not title or not pub:
        return None
    code = str(raw.get("code") or default_code).strip().upper()
    name = str(raw.get("name") or default_name or code).strip()
    source_system = str(
        raw.get("source_system")
        or ("CNINFO" if origin is SourceOrigin.SYSTEM_FETCHED_OFFICIAL else "ARCHIVE")
    ).strip()
    cls = classify_announcement_title(title, rules)
    ev_id = str(raw.get("event_id") or stable_event_id(code, pub, title, source_system))
    return ClassifiedAnnouncement(
        event_id=ev_id,
        code=code,
        name=name,
        title=title,
        published_date=pub,
        source_origin=origin,
        source_system=source_system,
        tier=str(cls["tier"]),
        tier_cn=str(cls["tier_cn"]),
        catalyst_class=str(cls["catalyst_class"]),
        catalyst_class_cn=str(cls["catalyst_class_cn"]),
        action_tag=str(cls["action_tag"]),
        action_label_cn=str(cls["action_label_cn"]),
        matched_keyword=cls["matched_keyword"],
        url=str(raw.get("url") or ""),
    )


def _in_pit_window(pub_date: str, window_start: str, window_end: str, as_of_date: str) -> bool:
    effective_end = min(window_end, as_of_date) if as_of_date else window_end
    return bool(pub_date) and (window_start <= pub_date <= effective_end)


def merge_append_only_events(
    existing: Sequence[Mapping[str, Any]],
    incoming: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Idempotently append new events by ``event_id`` without mutating existing records."""

    merged: list[dict[str, Any]] = [dict(item) for item in existing]
    seen_ids: set[str] = {
        str(item.get("event_id") or "") for item in merged if item.get("event_id")
    }
    added = 0
    for item in incoming:
        ev_id = str(item.get("event_id") or "").strip()
        if not ev_id:
            ev_id = stable_event_id(
                str(item.get("code") or ""),
                str(item.get("published_date") or item.get("event_date") or ""),
                str(item.get("title") or ""),
                str(item.get("source_system") or ""),
            )
        if ev_id in seen_ids:
            continue
        rec = dict(item)
        rec["event_id"] = ev_id
        merged.append(rec)
        seen_ids.add(ev_id)
        added += 1
    merged.sort(key=lambda x: (str(x.get("published_date") or ""), str(x.get("event_id") or "")))
    return merged, added


def consume_symbol_window(
    *,
    code: str,
    name: str,
    window_start: str,
    window_end: str,
    as_of_date: str,
    local_official_filings: Sequence[Mapping[str, Any]] = (),
    local_media_items: Sequence[Mapping[str, Any]] = (),
    user_supplied_items: Sequence[Mapping[str, Any]] = (),
    official_archive_covered: bool = False,
    media_archive_covered: bool = False,
    allow_live_fetch: bool = False,
    rules: Mapping[str, Any] | None = None,
    http_client: PoliteHttpClient | None = None,
    org_id: str | None = None,
) -> WindowEnrichmentResult:
    """Run L1 (local) -> L2 (optional polite CNINFO) -> L3 (honest empty) verification."""

    cfg = rules if rules is not None else load_m35_rules()
    canonical_code = code.strip().upper()
    effective_end = min(window_end, as_of_date) if as_of_date else window_end

    # L1: local official filings strictly truncated by PIT window
    raw_official: list[Mapping[str, Any]] = [
        row
        for row in local_official_filings
        if str(row.get("code") or canonical_code).strip().upper() == canonical_code
        and _in_pit_window(
            str(row.get("published_date") or "")[:10], window_start, window_end, as_of_date
        )
    ]
    data_layer = "L1_LOCAL" if (raw_official or official_archive_covered) else "L3_EMPTY"
    fetch_status = (
        "LOCAL_CACHE_HIT"
        if raw_official
        else ("LOCAL_ARCHIVE_COVERED" if official_archive_covered else "OFFLINE_NOT_FETCHED")
    )
    official_covered = official_archive_covered or bool(raw_official)

    # L2: explicit opt-in polite CNINFO fetch when local cache did not cover this window
    if allow_live_fetch and not official_covered:
        policy = FetchPolicy.from_config(cfg.get("fetch_policy") or {})
        fetched, status = fetch_cninfo_announcements_window(
            code=canonical_code,
            window_start=window_start,
            window_end=effective_end,
            policy=policy,
            client=http_client,
            org_id=org_id,
        )
        fetch_status = status
        if status == "FETCHED_OK":
            data_layer = "L2_CNINFO_LIVE"
            official_covered = True
            raw_official = [
                row
                for row in fetched
                if _in_pit_window(
                    str(row.get("published_date") or "")[:10], window_start, window_end, as_of_date
                )
            ]
        else:
            data_layer = "L3_EMPTY"

    # Classify official filings deterministically and deduplicate by event_id
    classified_official: list[ClassifiedAnnouncement] = []
    seen_official: set[str] = set()
    for row in raw_official:
        item = _to_classified(
            row,
            default_code=canonical_code,
            default_name=name,
            origin=SourceOrigin.SYSTEM_FETCHED_OFFICIAL,
            rules=cfg,
        )
        if item is not None and item.event_id not in seen_official:
            seen_official.add(item.event_id)
            classified_official.append(item)

    classified_official.sort(key=lambda x: (x.published_date, x.event_id))
    hard_events = tuple(x for x in classified_official if x.catalyst_class == "HARD_EVENT")
    scheduled = tuple(x for x in classified_official if x.catalyst_class == "SCHEDULED_DISCLOSURE")
    routine = tuple(
        x for x in classified_official if x.catalyst_class in {"ROUTINE", "UNCLASSIFIED"}
    )

    # Media hits (strictly PIT)
    media_hits_list: list[ClassifiedAnnouncement] = []
    seen_media: set[str] = set()
    for row in local_media_items:
        pub = str(row.get("published_date") or row.get("event_date") or "")[:10]
        if not _in_pit_window(pub, window_start, window_end, as_of_date):
            continue
        item = _to_classified(
            row,
            default_code=canonical_code,
            default_name=name,
            origin=SourceOrigin.SYSTEM_FETCHED_MEDIA,
            rules=cfg,
        )
        if item is not None and item.event_id not in seen_media:
            seen_media.add(item.event_id)
            media_hits_list.append(item)
    media_hits_list.sort(key=lambda x: (x.published_date, x.event_id))

    # User-supplied unverified items (strictly PIT)
    user_count = sum(
        1
        for row in user_supplied_items
        if _in_pit_window(
            str(row.get("published_date") or row.get("event_date") or "")[:10],
            window_start,
            window_end,
            as_of_date,
        )
    )

    evidence_status, evidence_note = classify_source_state(
        official_hard_count=len(hard_events),
        official_total=len(classified_official),
        media_hits=len(media_hits_list),
        media_covered=media_archive_covered,
        official_covered=official_covered,
        fetch_status=fetch_status,
        user_supplied_count=user_count,
    )

    # Enrichment requests remain OPEN whenever official evidence is absent / uncollected
    request_status = (
        "RESOLVED_OFFICIAL"
        if evidence_status is SourceOrigin.SYSTEM_FETCHED_OFFICIAL
        else (
            "RESOLVED_NO_CATALYST"
            if evidence_status is SourceOrigin.NO_PUBLIC_CATALYST_FOUND
            else "OPEN"
        )
    )

    conclusion = build_conclusion_zh(
        evidence_status=evidence_status,
        window_start=window_start,
        window_end=effective_end,
        hard_count=len(hard_events),
        scheduled_count=len(scheduled),
        routine_count=len(routine),
        media_count=len(media_hits_list),
        sample_titles=[e.title for e in hard_events[:2]],
    )

    return WindowEnrichmentResult(
        code=canonical_code,
        name=name or canonical_code,
        window_start=window_start,
        window_end=effective_end,
        as_of_date=as_of_date,
        data_layer=data_layer,
        fetch_status=fetch_status,
        evidence_status=evidence_status,
        evidence_status_cn=SOURCE_ORIGIN_CN[evidence_status.value],
        evidence_note_cn=evidence_note,
        request_status=request_status,
        hard_events=hard_events,
        scheduled_disclosures=scheduled,
        routine_filings=routine,
        media_hits=tuple(media_hits_list),
        conclusion_cn=conclusion,
    )
