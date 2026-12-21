"""IDEA-002 M2: CNINFO announcement archive and deterministic event-set engine.

Ported from the isolated IDEA-002 research workspace:

- ``event_engine``: pure deterministic ``idea.event-set@0.1`` organizer with
  PIT guards, exact-reprint dedup, ordinal ratings and typed cross-event edges;
- ``cninfo_store``: SQLite offline archive plus polite, resumable CNINFO sync
  adapter (network callables are injected; all tests run offline).

Governance boundary:
- status=PROPOSED, authority=False, investment_value=UNKNOWN
- announcements are never dropped; unverified direction stays UNKNOWN
- pure Python stdlib; zero new third-party dependencies; zero trade execution
"""

from trading_system.de.announcements import cninfo_store, event_engine
from trading_system.de.announcements.cninfo_store import (
    ActionRule,
    FetchFailed,
    FetchPolicy,
    RulesConfig,
    StockEntry,
    StockSyncResult,
    SyncAborted,
    announcement_content_sha256,
    build_cninfo_form,
    build_reports_from_store,
    classify_title,
    clean_title,
    connect,
    load_cninfo_rules,
    load_pilot_universe_34,
    load_rules,
    load_universe,
    normalize_cninfo_row,
    parse_cninfo_timestamp_ms,
    reclassify_stored_announcements,
    summarize_archive,
    sync_catalog,
    sync_stock_announcements,
    sync_universe,
    upsert_manual_event,
)
from trading_system.de.announcements.event_engine import (
    BridgeFact,
    Edge,
    EdgeDecision,
    EdgeProposal,
    EventRating,
    EventRecord,
    EventSet,
    EventVersion,
    OpenQuestion,
    RatingInput,
    Report,
    content_hash,
    knowledge_interval,
    make_event_key,
    normalize_text,
    organize_events,
    pit_status_for,
    propose_edge,
    rate_event,
)

__all__ = [
    "ActionRule",
    "BridgeFact",
    "Edge",
    "EdgeDecision",
    "EdgeProposal",
    "EventRating",
    "EventRecord",
    "EventSet",
    "EventVersion",
    "FetchFailed",
    "FetchPolicy",
    "OpenQuestion",
    "RatingInput",
    "Report",
    "RulesConfig",
    "StockEntry",
    "StockSyncResult",
    "SyncAborted",
    "announcement_content_sha256",
    "build_cninfo_form",
    "build_reports_from_store",
    "classify_title",
    "clean_title",
    "cninfo_store",
    "connect",
    "content_hash",
    "event_engine",
    "knowledge_interval",
    "load_cninfo_rules",
    "load_pilot_universe_34",
    "load_rules",
    "load_universe",
    "make_event_key",
    "normalize_cninfo_row",
    "normalize_text",
    "organize_events",
    "parse_cninfo_timestamp_ms",
    "pit_status_for",
    "propose_edge",
    "rate_event",
    "reclassify_stored_announcements",
    "summarize_archive",
    "sync_catalog",
    "sync_stock_announcements",
    "sync_universe",
    "upsert_manual_event",
]
