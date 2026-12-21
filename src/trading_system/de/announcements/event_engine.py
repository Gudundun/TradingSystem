"""IDEA-002 deterministic event organization, dedup, rating and linkage engine.

Scope
-----
This module is a **pure, deterministic research prototype**.  It performs:

* event identity / versioning / PIT guards;
* exact-reprint dedup with substantive-revision isolation;
* multi-axis ordinal ratings that are **never summed into a probability**;
* typed cross-event edges with a hard ban on text-similarity upgrades;
* ``idea.event-set@0.1`` and ``idea.open-question@0.1`` candidate payloads.

It has **zero network, zero database and zero filesystem I/O**.  Every input is
passed in memory; every output is a plain Python object that serialises to JSON.

Design rules taken from ``02-IDEA-002`` and ``13-统一指标及数据字典``:

1. ``occurred_at`` / ``first_public_at`` / ``revised_at`` / ``acquired_at`` and
   ``cutoff`` are separate.  A ``DATE``-precision public time is an interval;
   same-day cutoff is ``PIT_BLOCKED`` and is never mapped to ``00:00``.
2. ``EXACT_REPRINT`` never adds independent evidence.  ``SUBSTANTIVE_REVISION``
   always creates a new revision and is never swallowed by dedup.
3. Ratings are independent ordinal axes plus a separate heat axis.  They are
   not probabilities and must never be added together.
4. ``CO_OCCURRENCE`` / ``SHARED_VARIABLE`` / ``HYPOTHESIZED_CAUSAL`` /
   ``VERIFIED_LINK`` are the only edge types.  Similarity scores are recorded
   but can never choose or upgrade an edge type.
5. Only major + complex / high-uncertainty / conflicting events may request an
   escalation to IDEA-009.  Ordinary news never escalates.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

# --------------------------------------------------------------------------- #
# Public constants
# --------------------------------------------------------------------------- #
SCHEMA_EVENT_SET = "idea.event-set@0.1"
SCHEMA_OPEN_QUESTION = "idea.open-question@0.1"
STATUS_PROPOSED = "PROPOSED"
OWNER_RESEARCH_CANDIDATE = "RESEARCH_CANDIDATE"
APPLICABILITY = "INDEPENDENT_RESEARCH_ONLY"

PRECISION_TIMESTAMP = "TIMESTAMP"
PRECISION_DATE = "DATE"
PRECISION_UNKNOWN = "UNKNOWN"
_ALLOWED_PRECISIONS = {PRECISION_TIMESTAMP, PRECISION_DATE, PRECISION_UNKNOWN}

PIT_OK = "PIT_OK"
PIT_BLOCKED = "PIT_BLOCKED"
PIT_UNKNOWN = "PIT_UNKNOWN"

SCOPE_SUBJECT = "SUBJECT"
SCOPE_INDUSTRY = "INDUSTRY"
SCOPE_CROSS_INDUSTRY = "CROSS_INDUSTRY"
SCOPE_MARKET = "MARKET"
SCOPE_UNKNOWN = "UNKNOWN"
_ALLOWED_SCOPES = {
    SCOPE_SUBJECT,
    SCOPE_INDUSTRY,
    SCOPE_CROSS_INDUSTRY,
    SCOPE_MARKET,
    SCOPE_UNKNOWN,
}

PERSISTENCE_SINGLE = "SINGLE"
PERSISTENCE_REPEATED = "REPEATED_EVOLUTION"
PERSISTENCE_INSTITUTIONAL = "INSTITUTIONAL"
PERSISTENCE_UNKNOWN = "UNKNOWN"
_ALLOWED_PERSISTENCE = {
    PERSISTENCE_SINGLE,
    PERSISTENCE_REPEATED,
    PERSISTENCE_INSTITUTIONAL,
    PERSISTENCE_UNKNOWN,
}

PATH_UNKNOWN = "UNKNOWN"
PATH_NO_EVIDENCE = "NO_PATH_EVIDENCE"
PATH_PLAUSIBLE = "PLAUSIBLE_PATH_ONLY"
PATH_NAMED_VARIABLE = "NAMED_ECONOMIC_VARIABLE"
PATH_VERIFIED_BRIDGE = "VERIFIED_BRIDGE"
PATH_ORDINAL = {
    PATH_NO_EVIDENCE: 0,
    PATH_PLAUSIBLE: 1,
    PATH_NAMED_VARIABLE: 2,
    PATH_VERIFIED_BRIDGE: 3,
}
_ALLOWED_PATH = {PATH_UNKNOWN, *PATH_ORDINAL}

NOVELTY_UNKNOWN = "UNKNOWN"
NOVELTY_REPEAT = "REPEAT"
NOVELTY_PARTIAL = "PARTIAL_NOVEL"
NOVELTY_NOVEL = "NOVEL"
NOVELTY_ORDINAL = {
    NOVELTY_REPEAT: 0,
    NOVELTY_PARTIAL: 1,
    NOVELTY_NOVEL: 2,
}
_ALLOWED_NOVELTY = {NOVELTY_UNKNOWN, *NOVELTY_ORDINAL}

CHANGE_ORIGINAL = "ORIGINAL"
CHANGE_EXACT_REPRINT = "EXACT_REPRINT"
CHANGE_SUBSTANTIVE_REVISION = "SUBSTANTIVE_REVISION"
CHANGE_WITHDRAWAL = "WITHDRAWAL"
_ALLOWED_CHANGE_TYPES = {
    CHANGE_ORIGINAL,
    CHANGE_EXACT_REPRINT,
    CHANGE_SUBSTANTIVE_REVISION,
    CHANGE_WITHDRAWAL,
}

EDGE_CO_OCCURRENCE = "CO_OCCURRENCE"
EDGE_SHARED_VARIABLE = "SHARED_VARIABLE"
EDGE_HYPOTHESIZED_CAUSAL = "HYPOTHESIZED_CAUSAL"
EDGE_VERIFIED_LINK = "VERIFIED_LINK"
ALLOWED_EDGE_TYPES = (
    EDGE_CO_OCCURRENCE,
    EDGE_SHARED_VARIABLE,
    EDGE_HYPOTHESIZED_CAUSAL,
    EDGE_VERIFIED_LINK,
)
_CAUSAL_EDGE_TYPES = {EDGE_HYPOTHESIZED_CAUSAL, EDGE_VERIFIED_LINK}

EVENT_STATUS_ACTIVE = "ACTIVE"
EVENT_STATUS_WITHDRAWN = "WITHDRAWN"

EDGE_STATUS_ACTIVE = "ACTIVE"
EDGE_STATUS_DOWNGRADED = "DOWNGRADED"
EDGE_STATUS_SUSPENDED = "SUSPENDED"

BRIDGE_PRESENT = "PRESENT"
BRIDGE_PRESENT_UNVERIFIED = "PRESENT_UNVERIFIED"
BRIDGE_MISSING = "MISSING"

# China has no DST; a fixed +08:00 offset is exact and dependency-free.
SHANGHAI = timezone(timedelta(hours=8))

_HTML_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def normalize_text(value: str | None) -> str:
    """Strip HTML, apply NFKC, collapse whitespace.  Never raises on None."""
    if not value:
        return ""
    text = _HTML_TAG.sub(" ", value)
    text = unicodedata.normalize("NFKC", text)
    return _WS.sub(" ", text).strip()


def content_hash(title: str, body: str) -> str:
    """Deterministic content hash used only for exact-duplicate detection."""
    payload = normalize_text(title) + "\n" + normalize_text(body)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_event_key(
    subject_refs: Sequence[str],
    action: str | None,
    occurred_at: str | None,
    occurred_precision: str,
) -> str:
    """Build a conservative event-identity hint.

    The key is a *hint*, not a merge licence.  Two reports with the same key are
    still kept apart when their content differs and no explicit reprint or
    revision pointer links them (see ``organize_events``).
    """
    subjects = "|".join(sorted({s.strip() for s in subject_refs if s and s.strip()}))
    if not subjects:
        subjects = "UNKNOWN_SUBJECT"
    act = (action or "UNKNOWN_ACTION").strip().upper()
    if occurred_at and occurred_precision == PRECISION_TIMESTAMP:
        moment = _parse_dt(occurred_at).isoformat()
    elif occurred_at and occurred_precision == PRECISION_DATE:
        moment = _parse_date(occurred_at).isoformat()
    else:
        moment = "UNKNOWN_TIME"
    raw = f"{subjects}::{act}::{moment}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _parse_dt(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(SHANGHAI)


def _parse_date(value: str) -> date:
    text = value.strip()
    if "T" in text or " " in text:
        return _parse_dt(text).date()
    return date.fromisoformat(text[:10])


def _parse_cutoff(cutoff: str) -> tuple[datetime | None, date]:
    text = cutoff.strip()
    if "T" in text or " " in text:
        dt = _parse_dt(text)
        return dt, dt.date()
    d = date.fromisoformat(text[:10])
    return None, d


def _cutoff_limit(cutoff_dt: datetime | None, cutoff_date: date) -> datetime:
    if cutoff_dt is not None:
        return cutoff_dt
    return datetime.combine(cutoff_date, time.max, tzinfo=SHANGHAI)


def pit_status_for(
    first_public_at: str,
    precision: str,
    cutoff: str,
) -> tuple[str, str]:
    """Return ``(PIT_OK|PIT_BLOCKED|PIT_UNKNOWN, reason)``.

    ``DATE`` precision is an interval.  If the date equals the cutoff date the
    engine cannot prove the item was public before the cutoff, so it returns
    ``PIT_BLOCKED``.  It never invents ``00:00``.
    """
    cutoff_dt, cutoff_date = _parse_cutoff(cutoff)
    limit = _cutoff_limit(cutoff_dt, cutoff_date)

    if precision == PRECISION_TIMESTAMP:
        if "T" not in first_public_at and " " not in first_public_at:
            # A date-only string mislabelled as TIMESTAMP must not become 00:00.
            return PIT_UNKNOWN, "TIMESTAMP_WITHOUT_TIME_COMPONENT"
        try:
            dt = _parse_dt(first_public_at)
        except TypeError, ValueError:
            return PIT_UNKNOWN, "UNPARSEABLE_TIMESTAMP"
        if dt > limit:
            return PIT_BLOCKED, "FUTURE_FIRST_PUBLIC"
        return PIT_OK, "FIRST_PUBLIC_AT_OR_BEFORE_CUTOFF"

    if precision == PRECISION_DATE:
        try:
            d = _parse_date(first_public_at)
        except TypeError, ValueError:
            return PIT_UNKNOWN, "UNPARSEABLE_DATE"
        if d > cutoff_date:
            return PIT_BLOCKED, "FUTURE_FIRST_PUBLIC"
        if d == cutoff_date:
            return PIT_BLOCKED, "SAME_DAY_DATE_AMBIGUOUS"
        return PIT_OK, "DATE_STRICTLY_BEFORE_CUTOFF_DATE"

    # Unknown precision: only a parseable future timestamp is a hard block.
    try:
        dt = _parse_dt(first_public_at)
    except TypeError, ValueError:
        return PIT_UNKNOWN, "UNKNOWN_PRECISION"
    if dt > limit:
        return PIT_BLOCKED, "FUTURE_FIRST_PUBLIC"
    return PIT_UNKNOWN, "UNKNOWN_PRECISION"


def knowledge_interval(value: str, precision: str) -> tuple[str, str] | None:
    """Return the closed interval for ``DATE`` precision, else ``None``.

    The interval is explicitly labelled; it is **not** an ``effective_at`` and
    must not be used as a point-in-time instant.
    """
    if precision != PRECISION_DATE:
        return None
    try:
        d = _parse_date(value)
    except TypeError, ValueError:
        return None
    start = datetime.combine(d, time.min, tzinfo=SHANGHAI)
    end = datetime.combine(d, time.max, tzinfo=SHANGHAI)
    return start.isoformat(), end.isoformat()


def _sort_key(value: str, precision: str) -> tuple[datetime, str]:
    try:
        if precision == PRECISION_DATE:
            return datetime.combine(_parse_date(value), time.min, tzinfo=SHANGHAI), value
        return _parse_dt(value), value
    except TypeError, ValueError:
        return datetime.min.replace(tzinfo=SHANGHAI), value


def _json_list(values: Iterable[str]) -> list[str]:
    return [v for v in values]


# --------------------------------------------------------------------------- #
# Input value objects
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Report:
    """One source document (announcement, flash, reprint or revision).

    ``gold_event_id`` / ``gold_reprint_group`` are **evaluation-only**.  The
    organizer never reads them; they exist so tests can score dedup honestly.
    """

    doc_id: str
    source_id: str
    source_kind: str
    title: str
    body: str
    published_at: str
    published_precision: str
    occurred_at: str | None = None
    occurred_precision: str = PRECISION_UNKNOWN
    acquired_at: str | None = None
    revised_at: str | None = None
    subject_refs: tuple[str, ...] = ()
    theme_refs: tuple[str, ...] = ()
    action: str | None = None
    links: tuple[str, ...] = ()
    reprint_of: str | None = None
    revision_of: str | None = None
    change_type: str = CHANGE_ORIGINAL
    event_key: str | None = None
    content_hash: str | None = None
    gold_event_id: str | None = None
    gold_reprint_group: str | None = None

    def __post_init__(self) -> None:
        if not self.doc_id:
            raise ValueError("doc_id must be non-empty")
        if self.published_precision not in _ALLOWED_PRECISIONS:
            raise ValueError(f"invalid published_precision: {self.published_precision}")
        if self.occurred_precision not in _ALLOWED_PRECISIONS:
            raise ValueError(f"invalid occurred_precision: {self.occurred_precision}")
        if self.change_type not in _ALLOWED_CHANGE_TYPES:
            raise ValueError(f"invalid change_type: {self.change_type}")
        if self.reprint_of == self.doc_id or self.revision_of == self.doc_id:
            raise ValueError("a document cannot point to itself")
        if self.change_type == CHANGE_EXACT_REPRINT and not self.reprint_of:
            # Hash-equality alone can still identify an exact reprint; the
            # organizer will only merge it with the same event key.
            pass
        if self.content_hash is None:
            object.__setattr__(self, "content_hash", content_hash(self.title, self.body))

    @property
    def effective_event_key(self) -> str:
        return self.event_key or make_event_key(
            self.subject_refs,
            self.action,
            self.occurred_at,
            self.occurred_precision,
        )


@dataclass(frozen=True)
class EventVersion:
    event_id: str
    revision: int
    doc_id: str
    source_id: str
    source_kind: str
    change_type: str
    title: str
    body: str
    occurred_at: str | None
    occurred_precision: str
    first_public_at: str
    first_public_precision: str
    acquired_at: str | None
    revised_at: str | None
    subject_refs: tuple[str, ...]
    theme_refs: tuple[str, ...]
    action: str | None
    links: tuple[str, ...]
    content_hash: str
    parent_doc_id: str | None
    withdrawn: bool
    pit_status: str
    pit_reason: str
    knowledge_interval: tuple[str, str] | None
    canonical_is_reprint: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "doc_id": self.doc_id,
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "change_type": self.change_type,
            "title": self.title,
            "occurred_at": self.occurred_at,
            "occurred_precision": self.occurred_precision,
            "first_public_at": self.first_public_at,
            "first_public_precision": self.first_public_precision,
            "acquired_at": self.acquired_at,
            "revised_at": self.revised_at,
            "subject_refs": list(self.subject_refs),
            "theme_refs": list(self.theme_refs),
            "action": self.action,
            "links": list(self.links),
            "content_hash": self.content_hash,
            "parent_doc_id": self.parent_doc_id,
            "withdrawn": self.withdrawn,
            "pit_status": self.pit_status,
            "pit_reason": self.pit_reason,
            "knowledge_interval": (
                list(self.knowledge_interval) if self.knowledge_interval else None
            ),
            "canonical_is_reprint": self.canonical_is_reprint,
        }


@dataclass(frozen=True)
class AxisValue:
    value: str
    ordinal: int | None
    evidence_refs: tuple[str, ...]
    status: str
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "ordinal": self.ordinal,
            "evidence_refs": list(self.evidence_refs),
            "status": self.status,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RatingInput:
    """Human/structured evidence for the four impact axes.

    The engine does not infer economic importance from text.  Callers must
    supply values **with evidence refs**; missing refs degrade to ``UNKNOWN``.
    """

    scope: str = SCOPE_UNKNOWN
    scope_evidence: tuple[str, ...] = ()
    persistence: str = PERSISTENCE_UNKNOWN
    persistence_evidence: tuple[str, ...] = ()
    path_evidence: str = PATH_UNKNOWN
    path_evidence_refs: tuple[str, ...] = ()
    novelty: str = NOVELTY_UNKNOWN
    novelty_refs: tuple[str, ...] = ()
    heat: str | None = None
    heat_refs: tuple[str, ...] = ()
    is_major: bool | None = None
    major_reason: str | None = None
    complexity: bool = False
    uncertainty: bool = False
    evidence_conflict: bool = False
    conflict_refs: tuple[str, ...] = ()
    independent_new_event: bool = False


@dataclass(frozen=True)
class EventRating:
    scope: AxisValue
    persistence: AxisValue
    path_evidence: AxisValue
    novelty: AxisValue
    heat: AxisValue
    is_major: bool
    major_rule: str
    major_reason: str | None
    complexity: bool
    uncertainty: bool
    evidence_conflict: bool
    conflict_refs: tuple[str, ...]
    escalation_reason: str | None
    independent_new_event: bool
    current_valid: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope.to_dict(),
            "persistence": self.persistence.to_dict(),
            "path_evidence": self.path_evidence.to_dict(),
            "novelty": self.novelty.to_dict(),
            "heat": self.heat.to_dict(),
            "is_major": self.is_major,
            "major_rule": self.major_rule,
            "major_reason": self.major_reason,
            "complexity": self.complexity,
            "uncertainty": self.uncertainty,
            "evidence_conflict": self.evidence_conflict,
            "conflict_refs": list(self.conflict_refs),
            "escalation_reason": self.escalation_reason,
            "independent_new_event": self.independent_new_event,
            "current_valid": self.current_valid,
            "axes_are_not_probabilities": True,
            "heat_is_separate_from_impact": True,
            "probability": None,
            "probability_reason": "ORDINAL_AXES_ARE_NOT_PROBABILITIES",
        }


@dataclass(frozen=True)
class EventRecord:
    event_id: str
    event_key: str
    merged_event_keys: tuple[str, ...]
    subject_refs: tuple[str, ...]
    theme_refs: tuple[str, ...]
    action: str | None
    status: str
    pit_status: str
    first_public_at: str
    first_public_precision: str
    knowledge_interval: tuple[str, str] | None
    versions: tuple[EventVersion, ...]
    current_revision: int
    report_count: int
    reprint_count: int
    revision_count: int
    independent_artifact_count: int
    independent_artifact_reason: str | None
    rating: EventRating
    independent_new_event: bool
    ambiguous_group_id: str | None
    suppressed_future_versions: tuple[dict[str, Any], ...]
    suppressed_future_doc_ids: tuple[str, ...]
    doc_ids: tuple[str, ...]
    reprint_doc_ids: tuple[str, ...]
    reprint_families: tuple[tuple[str, ...], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_key": self.event_key,
            "merged_event_keys": list(self.merged_event_keys),
            "subject_refs": list(self.subject_refs),
            "theme_refs": list(self.theme_refs),
            "action": self.action,
            "status": self.status,
            "pit_status": self.pit_status,
            "first_public_at": self.first_public_at,
            "first_public_precision": self.first_public_precision,
            "knowledge_interval": (
                list(self.knowledge_interval) if self.knowledge_interval else None
            ),
            "current_revision": self.current_revision,
            "versions": [v.to_dict() for v in self.versions],
            "report_count": self.report_count,
            "reprint_count": self.reprint_count,
            "revision_count": self.revision_count,
            "independent_artifact_count": self.independent_artifact_count,
            "independent_artifact_reason": self.independent_artifact_reason,
            "rating": self.rating.to_dict(),
            "independent_new_event": self.independent_new_event,
            "ambiguous_group_id": self.ambiguous_group_id,
            "suppressed_future_versions": list(self.suppressed_future_versions),
            "suppressed_future_doc_ids": list(self.suppressed_future_doc_ids),
            "doc_ids": list(self.doc_ids),
            "reprint_doc_ids": list(self.reprint_doc_ids),
            "reprint_families": [list(f) for f in self.reprint_families],
        }


@dataclass(frozen=True)
class BridgeFact:
    fact_id: str
    description: str
    evidence_refs: tuple[str, ...]
    verified: bool = False


@dataclass(frozen=True)
class EdgeProposal:
    from_event_id: str
    to_event_id: str
    edge_type: str
    shared_variables: tuple[str, ...] = ()
    economic_variable: str | None = None
    intermediate_conditions: tuple[str, ...] = ()
    bridge_facts: tuple[BridgeFact, ...] = ()
    similarity_score: float | None = None
    evidence_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Edge:
    edge_id: str
    from_event_id: str
    to_event_id: str
    edge_type: str
    shared_variables: tuple[str, ...]
    economic_variable: str | None
    intermediate_conditions: tuple[str, ...]
    bridge_facts: tuple[BridgeFact, ...]
    bridge_status: str
    evidence_refs: tuple[str, ...]
    similarity_score: float | None
    status: str
    status_reason: str | None
    precision_limited: bool
    time_basis: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "edge_id": self.edge_id,
            "from_event_id": self.from_event_id,
            "to_event_id": self.to_event_id,
            "edge_type": self.edge_type,
            "shared_variables": list(self.shared_variables),
            "economic_variable": self.economic_variable,
            "intermediate_conditions": list(self.intermediate_conditions),
            "bridge_facts": [
                {
                    "fact_id": f.fact_id,
                    "description": f.description,
                    "evidence_refs": list(f.evidence_refs),
                    "verified": f.verified,
                }
                for f in self.bridge_facts
            ],
            "bridge_status": self.bridge_status,
            "evidence_refs": list(self.evidence_refs),
            "similarity_score": self.similarity_score,
            "similarity_used_for_upgrade": False,
            "upgrade_basis": "STRUCTURED_EVIDENCE_ONLY",
            "status": self.status,
            "status_reason": self.status_reason,
            "precision_limited": self.precision_limited,
            "time_basis": self.time_basis,
        }


@dataclass(frozen=True)
class EdgeDecision:
    accepted: bool
    edge: Edge | None
    reason: str
    requested_type: str


@dataclass(frozen=True)
class OpenQuestion:
    question_id: str
    question_type: str
    statement: str
    related_event_ids: tuple[str, ...]
    related_edge_ids: tuple[str, ...]
    missing_fields: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    escalate_to: str | None
    escalation_reason: str | None
    status: str = STATUS_PROPOSED
    authority: bool = False
    investment_value: str = "UNKNOWN"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_OPEN_QUESTION,
            "status": self.status,
            "authority": self.authority,
            "investment_value": self.investment_value,
            "owner": OWNER_RESEARCH_CANDIDATE,
            "applicability": APPLICABILITY,
            "question_id": self.question_id,
            "question_type": self.question_type,
            "statement": self.statement,
            "related_event_ids": list(self.related_event_ids),
            "related_edge_ids": list(self.related_edge_ids),
            "missing_fields": list(self.missing_fields),
            "evidence_refs": list(self.evidence_refs),
            "escalate_to": self.escalate_to,
            "escalation_reason": self.escalation_reason,
        }


# --------------------------------------------------------------------------- #
# Union-find and clustering
# --------------------------------------------------------------------------- #
class _DSU:
    def __init__(self, items: Iterable[str]) -> None:
        self.parent = {item: item for item in items}
        self.rank = {item: 0 for item in items}

    def find(self, item: str) -> str:
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != item:
            nxt = self.parent[item]
            self.parent[item] = root
            item = nxt
        return root

    def union(self, left: str, right: str) -> None:
        root_left, root_right = self.find(left), self.find(right)
        if root_left == root_right:
            return
        if self.rank[root_left] < self.rank[root_right]:
            root_left, root_right = root_right, root_left
        self.parent[root_right] = root_left
        if self.rank[root_left] == self.rank[root_right]:
            self.rank[root_left] += 1


def _doc_sort_key(report: Report) -> tuple[datetime, str]:
    return _sort_key(report.published_at, report.published_precision)


def _event_components(reports: Sequence[Report]) -> list[list[Report]]:
    """Cluster reports into event components using conservative evidence.

    Merge evidence, in order of strength:

    1. an explicit ``reprint_of`` or ``revision_of`` pointer;
    2. identical content hash **within the same event key**, unless one side is
       explicitly a substantive revision or withdrawal;
    3. a revision/withdrawal without a pointer attaches to the latest prior
       original with the same event key.

    Same event key alone is **not** merge evidence.  Two originals with the same
    key but different content remain separate events and raise a merge-ambiguity
    question.
    """
    dsu = _DSU([r.doc_id for r in reports])
    by_doc = {r.doc_id: r for r in reports}

    for report in reports:
        for pointer in (report.reprint_of, report.revision_of):
            if pointer and pointer in by_doc:
                dsu.union(report.doc_id, pointer)

    by_key_hash: dict[tuple[str, str | None], list[Report]] = defaultdict(list)
    for report in reports:
        by_key_hash[(report.effective_event_key, report.content_hash)].append(report)
    for reports_same in by_key_hash.values():
        plain = [
            r
            for r in reports_same
            if r.change_type not in (CHANGE_SUBSTANTIVE_REVISION, CHANGE_WITHDRAWAL)
        ]
        for report in plain[1:]:
            dsu.union(plain[0].doc_id, report.doc_id)

    originals_by_key: dict[str, list[Report]] = defaultdict(list)
    for report in reports:
        if report.change_type == CHANGE_ORIGINAL and not report.reprint_of:
            originals_by_key[report.effective_event_key].append(report)
    for group in originals_by_key.values():
        group.sort(key=_doc_sort_key)

    for report in reports:
        if report.change_type not in (
            CHANGE_SUBSTANTIVE_REVISION,
            CHANGE_WITHDRAWAL,
        ):
            continue
        if report.revision_of:
            continue
        candidates = originals_by_key.get(report.effective_event_key, [])
        prior = [c for c in candidates if _doc_sort_key(c) <= _doc_sort_key(report)]
        target = prior[-1] if prior else (candidates[0] if candidates else None)
        if target is not None:
            dsu.union(report.doc_id, target.doc_id)

    groups: dict[str, list[Report]] = defaultdict(list)
    for report in reports:
        groups[dsu.find(report.doc_id)].append(report)

    components = [sorted(g, key=_doc_sort_key) for g in groups.values()]
    components.sort(key=lambda g: (_doc_sort_key(g[0]), g[0].doc_id))
    return components


def _reprint_families(reports: Sequence[Report]) -> list[list[Report]]:
    """Cluster exact reprints only; substantive revisions stay separate."""
    dsu = _DSU([r.doc_id for r in reports])
    by_doc = {r.doc_id: r for r in reports}

    for report in reports:
        if (
            report.reprint_of
            and report.reprint_of in by_doc
            and report.change_type not in (CHANGE_SUBSTANTIVE_REVISION, CHANGE_WITHDRAWAL)
        ):
            # A substantive revision / withdrawal is never an exact reprint,
            # even if a caller mistakenly fills ``reprint_of``.
            dsu.union(report.doc_id, report.reprint_of)

    by_key_hash: dict[tuple[str, str | None], list[Report]] = defaultdict(list)
    for report in reports:
        by_key_hash[(report.effective_event_key, report.content_hash)].append(report)
    for reports_same in by_key_hash.values():
        plain = [
            r
            for r in reports_same
            if r.change_type not in (CHANGE_SUBSTANTIVE_REVISION, CHANGE_WITHDRAWAL)
        ]
        for report in plain[1:]:
            dsu.union(plain[0].doc_id, report.doc_id)

    groups: dict[str, list[Report]] = defaultdict(list)
    for report in reports:
        groups[dsu.find(report.doc_id)].append(report)
    families = [sorted(g, key=_doc_sort_key) for g in groups.values()]
    families.sort(key=lambda g: (_doc_sort_key(g[0]), g[0].doc_id))
    return families


# --------------------------------------------------------------------------- #
# Rating
# --------------------------------------------------------------------------- #
def _axis_value(
    value: str,
    allowed: set[str],
    refs: Sequence[str],
    ordinal_map: Mapping[str, int] | None,
    unknown_reason: str,
) -> AxisValue:
    if value not in allowed:
        raise ValueError(f"invalid axis value: {value}")
    if value == "UNKNOWN":
        return AxisValue("UNKNOWN", None, tuple(refs), "UNKNOWN", unknown_reason)
    if not refs:
        return AxisValue("UNKNOWN", None, (), "UNKNOWN", "NO_EVIDENCE_REFS")
    return AxisValue(
        value,
        ordinal_map.get(value) if ordinal_map else None,
        tuple(refs),
        "OBSERVED",
        None,
    )


def _heat_axis(value: str | None, refs: Sequence[str]) -> AxisValue:
    if not value:
        return AxisValue("UNKNOWN", None, tuple(refs), "UNKNOWN", "NO_HEAT_INPUT")
    if not refs:
        return AxisValue(value, None, (), "UNVERIFIED", "NO_HEAT_EVIDENCE_REFS")
    return AxisValue(value, None, tuple(refs), "OBSERVED", None)


def _derive_major(scope: str, persistence: str) -> tuple[bool, str]:
    """Documented PROPOSED rule; callers may override with ``is_major``."""
    if scope in (SCOPE_CROSS_INDUSTRY, SCOPE_MARKET):
        return True, "DERIVED_BY_SCOPE"
    if scope == SCOPE_INDUSTRY and persistence in (
        PERSISTENCE_REPEATED,
        PERSISTENCE_INSTITUTIONAL,
    ):
        return True, "DERIVED_BY_SCOPE_AND_PERSISTENCE"
    return False, "DERIVED_NOT_MAJOR"


def rate_event(
    event_status: str,
    theme_refs: Sequence[str],
    rating_input: RatingInput,
) -> EventRating:
    """Build four independent axes plus a separate heat axis.

    No axis is ever added to another.  ``probability`` is always ``None`` with
    an explicit reason, even if a caller supplies a heat value.
    """
    scope = _axis_value(
        rating_input.scope,
        _ALLOWED_SCOPES,
        rating_input.scope_evidence,
        None,
        "NO_SCOPE_EVIDENCE",
    )
    persistence = _axis_value(
        rating_input.persistence,
        _ALLOWED_PERSISTENCE,
        rating_input.persistence_evidence,
        None,
        "NO_PERSISTENCE_EVIDENCE",
    )
    path = _axis_value(
        rating_input.path_evidence,
        _ALLOWED_PATH,
        rating_input.path_evidence_refs,
        PATH_ORDINAL,
        "NO_PATH_EVIDENCE",
    )
    novelty = _axis_value(
        rating_input.novelty,
        _ALLOWED_NOVELTY,
        rating_input.novelty_refs,
        NOVELTY_ORDINAL,
        "NO_NOVELTY_EVIDENCE",
    )
    heat = _heat_axis(rating_input.heat, rating_input.heat_refs)

    if rating_input.is_major is None:
        is_major, major_rule = _derive_major(scope.value, persistence.value)
    else:
        is_major = rating_input.is_major
        major_rule = "EXPLICIT_INPUT"

    escalation_reasons: list[str] = []
    if is_major:
        if rating_input.complexity:
            escalation_reasons.append("COMPLEXITY")
        if rating_input.uncertainty:
            escalation_reasons.append("HIGH_UNCERTAINTY")
        if rating_input.evidence_conflict:
            escalation_reasons.append("EVIDENCE_CONFLICT")
    escalation_reason = "+".join(escalation_reasons) if escalation_reasons else None

    independent_new_event = bool(rating_input.independent_new_event) or (
        novelty.value == NOVELTY_NOVEL and not theme_refs
    )

    return EventRating(
        scope=scope,
        persistence=persistence,
        path_evidence=path,
        novelty=novelty,
        heat=heat,
        is_major=is_major,
        major_rule=major_rule,
        major_reason=rating_input.major_reason,
        complexity=rating_input.complexity,
        uncertainty=rating_input.uncertainty,
        evidence_conflict=rating_input.evidence_conflict,
        conflict_refs=tuple(rating_input.conflict_refs),
        escalation_reason=escalation_reason,
        independent_new_event=independent_new_event,
        current_valid=event_status != EVENT_STATUS_WITHDRAWN,
    )


# --------------------------------------------------------------------------- #
# Open questions
# --------------------------------------------------------------------------- #
def _question_id(
    question_type: str,
    event_ids: Sequence[str],
    edge_ids: Sequence[str],
) -> str:
    raw = "|".join([question_type, ",".join(sorted(event_ids)), ",".join(sorted(edge_ids))])
    return "OQ-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


class _QuestionStore:
    def __init__(self) -> None:
        self._items: dict[str, OpenQuestion] = {}

    def add(
        self,
        question_type: str,
        statement: str,
        event_ids: Sequence[str] = (),
        edge_ids: Sequence[str] = (),
        missing_fields: Sequence[str] = (),
        evidence_refs: Sequence[str] = (),
        escalate_to: str | None = None,
        escalation_reason: str | None = None,
    ) -> OpenQuestion:
        qid = _question_id(question_type, event_ids, edge_ids)
        if qid not in self._items:
            self._items[qid] = OpenQuestion(
                question_id=qid,
                question_type=question_type,
                statement=statement,
                related_event_ids=tuple(sorted(set(event_ids))),
                related_edge_ids=tuple(sorted(set(edge_ids))),
                missing_fields=tuple(missing_fields),
                evidence_refs=tuple(evidence_refs),
                escalate_to=escalate_to,
                escalation_reason=escalation_reason,
            )
        return self._items[qid]

    def values(self) -> list[OpenQuestion]:
        return sorted(self._items.values(), key=lambda q: q.question_id)


# --------------------------------------------------------------------------- #
# Event construction
# --------------------------------------------------------------------------- #
def _build_event(
    primary_key: str,
    component: Sequence[Report],
    event_id: str,
    ambiguous_group_id: str | None,
    cutoff: str,
    rating_input: RatingInput,
    questions: _QuestionStore,
) -> EventRecord | dict[str, Any]:
    docs = sorted(component, key=_doc_sort_key)
    pit = {d.doc_id: pit_status_for(d.published_at, d.published_precision, cutoff) for d in docs}

    families = _reprint_families(docs)
    canon: list[tuple[Report, list[Report]]] = []
    for family in families:
        visible_members = [d for d in family if pit[d.doc_id][0] != PIT_BLOCKED]
        pool = visible_members or list(family)
        non_reprints = [d for d in pool if d.change_type != CHANGE_EXACT_REPRINT]
        canonical = sorted(non_reprints or pool, key=_doc_sort_key)[0]
        canon.append((canonical, family))
    canon.sort(key=lambda item: (_doc_sort_key(item[0]), item[0].doc_id))

    if not canon:
        return {
            "event_key": primary_key,
            "doc_ids": [d.doc_id for d in docs],
            "pit_status": PIT_UNKNOWN,
            "reason": "NO_CANONICAL_DOCUMENT",
        }

    first = canon[0][0]
    first_pit, first_reason = pit[first.doc_id]
    if first_pit == PIT_BLOCKED:
        return {
            "event_key": primary_key,
            "doc_ids": [d.doc_id for d in docs],
            "pit_status": PIT_BLOCKED,
            "reason": first_reason,
            "first_public_at": first.published_at,
            "first_public_precision": first.published_precision,
        }

    versions: list[EventVersion] = []
    visible_canon: list[Report] = []
    suppressed_versions: list[dict[str, Any]] = []
    for revision, (canonical, _family) in enumerate(canon, start=1):
        status, reason = pit[canonical.doc_id]
        if status == PIT_BLOCKED:
            suppressed_versions.append(
                {
                    "revision": revision,
                    "doc_id": canonical.doc_id,
                    "first_public_at": canonical.published_at,
                    "first_public_precision": canonical.published_precision,
                    "reason": reason,
                }
            )
            continue
        versions.append(
            EventVersion(
                event_id=event_id,
                revision=revision,
                doc_id=canonical.doc_id,
                source_id=canonical.source_id,
                source_kind=canonical.source_kind,
                change_type=canonical.change_type,
                title=canonical.title,
                body=canonical.body,
                occurred_at=canonical.occurred_at,
                occurred_precision=canonical.occurred_precision,
                first_public_at=canonical.published_at,
                first_public_precision=canonical.published_precision,
                acquired_at=canonical.acquired_at,
                revised_at=canonical.revised_at,
                subject_refs=canonical.subject_refs,
                theme_refs=canonical.theme_refs,
                action=canonical.action,
                links=canonical.links,
                content_hash=canonical.content_hash
                or content_hash(canonical.title, canonical.body),
                parent_doc_id=canonical.revision_of or canonical.reprint_of,
                withdrawn=canonical.change_type == CHANGE_WITHDRAWAL,
                pit_status=status,
                pit_reason=reason,
                knowledge_interval=knowledge_interval(
                    canonical.published_at, canonical.published_precision
                ),
                canonical_is_reprint=canonical.change_type == CHANGE_EXACT_REPRINT,
            )
        )
        visible_canon.append(canonical)

    if not versions:
        return {
            "event_key": primary_key,
            "doc_ids": [d.doc_id for d in docs],
            "pit_status": PIT_BLOCKED,
            "reason": "ALL_VERSIONS_BLOCKED",
        }

    visible_docs = [d for d in docs if pit[d.doc_id][0] != PIT_BLOCKED]
    visible_doc_ids = tuple(d.doc_id for d in visible_docs)
    canonical_ids = {v.doc_id for v in versions}
    reprint_doc_ids = tuple(d.doc_id for d in visible_docs if d.doc_id not in canonical_ids)

    visible_families: list[tuple[str, ...]] = []
    for family in families:
        visible = [d.doc_id for d in family if pit[d.doc_id][0] != PIT_BLOCKED]
        if visible:
            visible_families.append(tuple(visible))

    originals = [v for v in versions if v.change_type == CHANGE_ORIGINAL]
    independent_sources = sorted({v.source_id for v in originals})
    independent_count = len(independent_sources)
    independent_reason = None if independent_count else "NO_VISIBLE_ORIGINAL_ARTIFACT"

    latest = versions[-1]
    event_status = (
        EVENT_STATUS_WITHDRAWN if latest.change_type == CHANGE_WITHDRAWAL else EVENT_STATUS_ACTIVE
    )

    subjects = tuple(sorted({s for v in versions for s in v.subject_refs}))
    themes = tuple(sorted({t for v in versions for t in v.theme_refs}))
    action = versions[0].action
    merged_keys = tuple(sorted({d.effective_event_key for d in docs}))

    rating = rate_event(event_status, themes, rating_input)

    if first_pit == PIT_UNKNOWN:
        questions.add(
            "PIT_EVIDENCE_INSUFFICIENT",
            (
                "事件首次公开时间精度未知，不能证明在 cutoff 前已可得；"
                "只保留 UNKNOWN，不映射到午夜。"
            ),
            event_ids=[event_id],
            missing_fields=["first_public_precision", "acquired_at"],
            evidence_refs=[first.doc_id],
        )
    if any(v.canonical_is_reprint for v in versions):
        questions.add(
            "MISSING_BASE_VERSION",
            "事件只有转载稿可见，缺少可核验的原始公告版本。",
            event_ids=[event_id],
            missing_fields=["original_artifact_ref"],
            evidence_refs=[v.doc_id for v in versions],
        )
    if versions[0].change_type in (
        CHANGE_SUBSTANTIVE_REVISION,
        CHANGE_WITHDRAWAL,
    ):
        questions.add(
            "MISSING_BASE_VERSION",
            "首个可见版本已是修订/撤回，缺少其引用的首次版本。",
            event_ids=[event_id],
            missing_fields=["revision_of", "original_artifact_ref"],
            evidence_refs=[versions[0].doc_id],
        )

    return EventRecord(
        event_id=event_id,
        event_key=primary_key,
        merged_event_keys=merged_keys,
        subject_refs=subjects,
        theme_refs=themes,
        action=action,
        status=event_status,
        pit_status=first_pit,
        first_public_at=first.published_at,
        first_public_precision=first.published_precision,
        knowledge_interval=knowledge_interval(first.published_at, first.published_precision),
        versions=tuple(versions),
        current_revision=versions[-1].revision,
        report_count=len(visible_docs),
        reprint_count=len(reprint_doc_ids),
        revision_count=len(
            [
                v
                for v in versions
                if v.change_type in (CHANGE_SUBSTANTIVE_REVISION, CHANGE_WITHDRAWAL)
            ]
        ),
        independent_artifact_count=independent_count,
        independent_artifact_reason=independent_reason,
        rating=rating,
        independent_new_event=rating.independent_new_event,
        ambiguous_group_id=ambiguous_group_id,
        suppressed_future_versions=tuple(suppressed_versions),
        suppressed_future_doc_ids=tuple(d.doc_id for d in docs if pit[d.doc_id][0] == PIT_BLOCKED),
        doc_ids=visible_doc_ids,
        reprint_doc_ids=reprint_doc_ids,
        reprint_families=tuple(visible_families),
    )


# --------------------------------------------------------------------------- #
# Edges
# --------------------------------------------------------------------------- #
def _edge_id(edge_type: str, from_event_id: str, to_event_id: str) -> str:
    raw = f"{edge_type}|{from_event_id}|{to_event_id}"
    return "EDGE-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def propose_edge(
    proposal: EdgeProposal,
    event_ids: set[str],
) -> EdgeDecision:
    """Validate and build one typed edge.

    Hard rules:

    * text similarity is recorded but never selects or upgrades a type;
    * ``HYPOTHESIZED_CAUSAL`` requires a named economic variable and at least
      one intermediate condition;
    * ``VERIFIED_LINK`` additionally requires a verified bridge fact with an
      evidence ref;
    * ``SHARED_VARIABLE`` requires at least one shared variable.
    """
    if proposal.edge_type not in ALLOWED_EDGE_TYPES:
        return EdgeDecision(False, None, "UNKNOWN_EDGE_TYPE", proposal.edge_type)
    if proposal.from_event_id not in event_ids:
        return EdgeDecision(False, None, "UNKNOWN_EVENT_ID", proposal.edge_type)
    if proposal.to_event_id not in event_ids:
        return EdgeDecision(False, None, "UNKNOWN_EVENT_ID", proposal.edge_type)
    if proposal.from_event_id == proposal.to_event_id:
        return EdgeDecision(False, None, "SELF_EDGE", proposal.edge_type)

    if proposal.edge_type in _CAUSAL_EDGE_TYPES:
        missing_causal = not proposal.economic_variable or not (proposal.intermediate_conditions)
        if missing_causal:
            reason = (
                "TEXT_SIMILARITY_CANNOT_UPGRADE_EDGE_TYPE"
                if proposal.similarity_score is not None
                else "CAUSAL_REQUIRES_ECONOMIC_VARIABLE_AND_CONDITIONS"
            )
            return EdgeDecision(False, None, reason, proposal.edge_type)

    if proposal.edge_type == EDGE_VERIFIED_LINK:
        verified = [f for f in proposal.bridge_facts if f.verified and f.evidence_refs]
        if not verified:
            return EdgeDecision(
                False,
                None,
                "VERIFIED_LINK_REQUIRES_VERIFIED_BRIDGE_FACT",
                proposal.edge_type,
            )
        bridge_status = BRIDGE_PRESENT
    elif proposal.edge_type == EDGE_HYPOTHESIZED_CAUSAL:
        if any(f.verified and f.evidence_refs for f in proposal.bridge_facts):
            bridge_status = BRIDGE_PRESENT
        elif any(f.evidence_refs for f in proposal.bridge_facts):
            bridge_status = BRIDGE_PRESENT_UNVERIFIED
        else:
            bridge_status = BRIDGE_MISSING
    elif proposal.edge_type == EDGE_SHARED_VARIABLE:
        if not proposal.shared_variables:
            return EdgeDecision(
                False,
                None,
                "SHARED_VARIABLE_REQUIRES_VARIABLE",
                proposal.edge_type,
            )
        bridge_status = "NOT_REQUIRED"
    else:
        bridge_status = "NOT_REQUIRED"

    edge = Edge(
        edge_id=_edge_id(
            proposal.edge_type,
            proposal.from_event_id,
            proposal.to_event_id,
        ),
        from_event_id=proposal.from_event_id,
        to_event_id=proposal.to_event_id,
        edge_type=proposal.edge_type,
        shared_variables=tuple(proposal.shared_variables),
        economic_variable=proposal.economic_variable,
        intermediate_conditions=tuple(proposal.intermediate_conditions),
        bridge_facts=tuple(proposal.bridge_facts),
        bridge_status=bridge_status,
        evidence_refs=tuple(proposal.evidence_refs),
        similarity_score=proposal.similarity_score,
        status=EDGE_STATUS_ACTIVE,
        status_reason=None,
        precision_limited=False,
        time_basis="STRUCTURED_EVIDENCE",
    )
    return EdgeDecision(True, edge, "ACCEPTED", proposal.edge_type)


def _derive_cooccurrence_edges(
    events: Sequence[EventRecord],
    window_days: int,
) -> list[Edge]:
    """Create only ``CO_OCCURRENCE`` edges; never a causal type."""
    if window_days < 0:
        raise ValueError("window_days must be >= 0")
    edges: list[Edge] = []
    ordered = sorted(events, key=lambda e: (e.first_public_at, e.event_id))
    for i, left in enumerate(ordered):
        for right in ordered[i + 1 :]:
            precision_limited = False
            if (
                left.first_public_precision == PRECISION_DATE
                or right.first_public_precision == PRECISION_DATE
            ):
                try:
                    same_day = _parse_date(left.first_public_at) == _parse_date(
                        right.first_public_at
                    )
                except TypeError, ValueError:
                    continue
                if not same_day:
                    continue
                precision_limited = True
                time_basis = "DATE_INTERVAL"
            elif (
                left.first_public_precision == PRECISION_TIMESTAMP
                and right.first_public_precision == PRECISION_TIMESTAMP
            ):
                try:
                    delta = abs(
                        (
                            _parse_dt(left.first_public_at) - _parse_dt(right.first_public_at)
                        ).total_seconds()
                    )
                except TypeError, ValueError:
                    continue
                if delta > window_days * 86400:
                    continue
                time_basis = "TIMESTAMP"
            else:
                continue

            edges.append(
                Edge(
                    edge_id=_edge_id(
                        EDGE_CO_OCCURRENCE,
                        left.event_id,
                        right.event_id,
                    ),
                    from_event_id=left.event_id,
                    to_event_id=right.event_id,
                    edge_type=EDGE_CO_OCCURRENCE,
                    shared_variables=(),
                    economic_variable=None,
                    intermediate_conditions=(),
                    bridge_facts=(),
                    bridge_status="NOT_REQUIRED",
                    evidence_refs=(),
                    similarity_score=None,
                    status=EDGE_STATUS_ACTIVE,
                    status_reason=None,
                    precision_limited=precision_limited,
                    time_basis=time_basis,
                )
            )
    return edges


# --------------------------------------------------------------------------- #
# Dedup metrics
# --------------------------------------------------------------------------- #
def _dedup_metrics(
    visible_reports: Sequence[Report],
    events: Sequence[EventRecord],
) -> dict[str, Any]:
    by_doc = {r.doc_id: r for r in visible_reports}

    families = [
        set(family) for event in events for family in event.reprint_families if len(family) > 1
    ]

    def pairs(items: Iterable[str]) -> set[tuple[str, str]]:
        ordered = sorted(items)
        return {
            (ordered[i], ordered[j])
            for i in range(len(ordered))
            for j in range(i + 1, len(ordered))
        }

    merged_pairs: set[tuple[str, str]] = set()
    for family in families:
        merged_pairs |= pairs(family)

    gold_groups: dict[str, list[str]] = defaultdict(list)
    for report in visible_reports:
        if report.gold_reprint_group:
            gold_groups[report.gold_reprint_group].append(report.doc_id)
    true_duplicate_pairs: set[tuple[str, str]] = set()
    for group in gold_groups.values():
        true_duplicate_pairs |= pairs(group)

    has_gold = bool(gold_groups) or any(r.gold_event_id for r in visible_reports)
    correct_pairs = merged_pairs & true_duplicate_pairs

    wrong_pairs: set[tuple[str, str]] = set()
    for left, right in merged_pairs:
        rl, rr = by_doc.get(left), by_doc.get(right)
        if (
            rl
            and rr
            and rl.gold_event_id
            and rr.gold_event_id
            and rl.gold_event_id != rr.gold_event_id
        ):
            wrong_pairs.add((left, right))

    wrong_merge_count = 0
    for family in families:
        gold_ids = {
            by_doc[d].gold_event_id for d in family if d in by_doc and by_doc[d].gold_event_id
        }
        if len(gold_ids) > 1:
            wrong_merge_count += len(gold_ids) - 1

    total_reprints = sum(e.reprint_count for e in events)
    alert_count = len(visible_reports) - total_reprints
    attention = 1.0 - (alert_count / len(visible_reports)) if visible_reports else None

    precision: float | None
    recall: float | None
    precision_reason: str | None
    recall_reason: str | None

    if not has_gold:
        precision = None
        recall = None
        precision_reason = "NO_GOLD_LABELS"
        recall_reason = "NO_GOLD_LABELS"
    else:
        precision = len(correct_pairs) / len(merged_pairs) if merged_pairs else None
        recall = len(correct_pairs) / len(true_duplicate_pairs) if true_duplicate_pairs else None
        precision_reason = None if merged_pairs else "NO_MERGES"
        recall_reason = None if true_duplicate_pairs else "NO_TRUE_DUPLICATES"

    return {
        "report_count": len(visible_reports),
        "event_count": len(events),
        "alert_count": alert_count,
        "reprint_count": total_reprints,
        "merged_pair_count": len(merged_pairs),
        "true_duplicate_pair_count": (len(true_duplicate_pairs) if has_gold else None),
        "correct_merge_pair_count": len(correct_pairs) if has_gold else None,
        "wrong_merge_pair_count": len(wrong_pairs) if has_gold else None,
        "wrong_merge_count": wrong_merge_count if has_gold else None,
        "dedup_precision": precision,
        "dedup_precision_reason": precision_reason,
        "dedup_recall": recall,
        "dedup_recall_reason": recall_reason,
        "attention_reduction": attention,
        "attention_reduction_reason": (None if attention is not None else "NO_VISIBLE_REPORTS"),
        "definitions": {
            "dedup_precision": "correct_merge_pairs / all_merged_pairs",
            "dedup_recall": ("correct_merge_pairs / true_duplicate_pairs (gold labels)"),
            "wrong_merge_count": (
                "sum over merged families of (distinct gold events - 1); "
                "counts independent events wrongly merged, not pairs"
            ),
            "attention_reduction": (
                "1 - alert_count / visible_report_count; alerts exclude exact reprints"
            ),
            "gold_labels": "EVALUATION_ONLY; organizer never reads them",
        },
    }


# --------------------------------------------------------------------------- #
# Input resolution
# --------------------------------------------------------------------------- #
def _resolve_rating_input(
    rating_inputs: Mapping[str, RatingInput] | None,
    event_id: str,
    event_key: str,
    key_counts: Mapping[str, int],
) -> RatingInput:
    if not rating_inputs:
        return RatingInput()
    if event_id in rating_inputs:
        return rating_inputs[event_id]
    if event_key in rating_inputs and key_counts.get(event_key, 0) == 1:
        return rating_inputs[event_key]
    return RatingInput()


def _resolve_proposal(
    proposal: EdgeProposal,
    event_ids: set[str],
    by_key: Mapping[str, Sequence[EventRecord]],
) -> EdgeProposal | None:
    def resolve(ref: str) -> str | None:
        if ref in event_ids:
            return ref
        matches = by_key.get(ref, [])
        if len(matches) == 1:
            return matches[0].event_id
        return None

    from_id = resolve(proposal.from_event_id)
    to_id = resolve(proposal.to_event_id)
    if from_id is None or to_id is None:
        return None
    if from_id == proposal.from_event_id and to_id == proposal.to_event_id:
        return proposal
    return EdgeProposal(
        from_event_id=from_id,
        to_event_id=to_id,
        edge_type=proposal.edge_type,
        shared_variables=proposal.shared_variables,
        economic_variable=proposal.economic_variable,
        intermediate_conditions=proposal.intermediate_conditions,
        bridge_facts=proposal.bridge_facts,
        similarity_score=proposal.similarity_score,
        evidence_refs=proposal.evidence_refs,
    )


# --------------------------------------------------------------------------- #
# Result container
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EventSet:
    cutoff: str
    events: tuple[EventRecord, ...]
    edges: tuple[Edge, ...]
    open_questions: tuple[OpenQuestion, ...]
    rejected_events: tuple[dict[str, Any], ...]
    edge_rejections: tuple[dict[str, Any], ...]
    dedup_metrics: dict[str, Any]
    report_count: int
    visible_report_count: int
    unknowns: tuple[dict[str, Any], ...]
    generated_at: str | None = None

    def to_event_set_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_EVENT_SET,
            "status": STATUS_PROPOSED,
            "authority": False,
            "investment_value": "UNKNOWN",
            "owner": OWNER_RESEARCH_CANDIDATE,
            "applicability": APPLICABILITY,
            "cutoff_at": self.cutoff,
            "events": [e.to_dict() for e in self.events],
            "edges": [e.to_dict() for e in self.edges],
            "open_question_refs": [q.question_id for q in self.open_questions],
            "rejected_events": list(self.rejected_events),
            "edge_rejections": list(self.edge_rejections),
            "dedup_metrics": self.dedup_metrics,
            "unknowns": list(self.unknowns),
            "rating_semantics": "ORDINAL_AXES_NOT_PROBABILITY",
            "edge_upgrade_policy": ("TEXT_SIMILARITY_NEVER_UPGRADES_EDGE_TYPE"),
        }
        if self.generated_at is not None:
            payload["generated_at"] = self.generated_at
        return payload

    def to_open_question_dicts(self) -> list[dict[str, Any]]:
        return [q.to_dict() for q in self.open_questions]

    def to_dict(self) -> dict[str, Any]:
        return self.to_event_set_dict()

    def event_by_key(self, key: str) -> EventRecord:
        matches = [e for e in self.events if e.event_key == key or key in e.merged_event_keys]
        if len(matches) != 1:
            raise KeyError(
                f"event key {key!r} matches {len(matches)} events; "
                "use the event_id for ambiguous groups"
            )
        return matches[0]

    def event_by_id(self, event_id: str) -> EventRecord:
        for event in self.events:
            if event.event_id == event_id:
                return event
        raise KeyError(event_id)


# --------------------------------------------------------------------------- #
# Main entry point
# --------------------------------------------------------------------------- #
def organize_events(
    reports: Sequence[Report],
    cutoff: str,
    *,
    rating_inputs: Mapping[str, RatingInput] | None = None,
    edge_proposals: Sequence[EdgeProposal] | None = None,
    cooccurrence_window_days: int | None = None,
    generated_at: str | None = None,
) -> EventSet:
    """Organize reports into a PIT-guarded ``EventSet``.

    ``rating_inputs`` and edge references may use either an ``event_id`` or a
    unique ``event_key``.  Ambiguous keys are never guessed.
    """
    reports = list(reports)
    _parse_cutoff(cutoff)  # validate early
    doc_ids = [r.doc_id for r in reports]
    if len(doc_ids) != len(set(doc_ids)):
        raise ValueError("duplicate doc_id in reports")

    questions = _QuestionStore()
    if not reports:
        return EventSet(
            cutoff=cutoff,
            events=(),
            edges=(),
            open_questions=(),
            rejected_events=(),
            edge_rejections=(),
            dedup_metrics=_dedup_metrics([], []),
            report_count=0,
            visible_report_count=0,
            unknowns=(),
            generated_at=generated_at,
        )

    components = _event_components(reports)
    by_primary: dict[str, list[list[Report]]] = defaultdict(list)
    for component in components:
        by_primary[component[0].effective_event_key].append(component)
    key_counts = {key: len(value) for key, value in by_primary.items()}

    events: list[EventRecord] = []
    rejected: list[dict[str, Any]] = []

    for primary_key in sorted(by_primary):
        comps = sorted(
            by_primary[primary_key],
            key=lambda c: (_doc_sort_key(c[0]), c[0].doc_id),
        )
        ambiguous = len(comps) > 1
        for index, component in enumerate(comps, start=1):
            event_id = f"EV-{primary_key}" if not ambiguous else f"EV-{primary_key}-{index}"
            ambiguous_group_id = f"AMB-{primary_key}" if ambiguous else None
            rating_input = _resolve_rating_input(rating_inputs, event_id, primary_key, key_counts)
            result = _build_event(
                primary_key,
                component,
                event_id,
                ambiguous_group_id,
                cutoff,
                rating_input,
                questions,
            )
            if isinstance(result, dict):
                rejected.append(result)
            else:
                events.append(result)
        if ambiguous:
            related = [e.event_id for e in events if e.event_key == primary_key]
            questions.add(
                "MERGE_AMBIGUITY",
                (
                    "同一事件键下存在内容不同的原始文档，且没有转载/修订指针；"
                    "引擎不自动合并，保留为独立事件待人工确认。"
                ),
                event_ids=related,
                missing_fields=[
                    "reprint_of",
                    "revision_of",
                    "content_hash_match",
                ],
            )

    events.sort(
        key=lambda e: (
            _sort_key(e.first_public_at, e.first_public_precision),
            e.event_id,
        )
    )
    event_ids = {e.event_id for e in events}
    by_key: dict[str, list[EventRecord]] = defaultdict(list)
    for event in events:
        by_key[event.event_key].append(event)

    accepted_edges: list[Edge] = []
    edge_rejections: list[dict[str, Any]] = []
    for proposal in edge_proposals or []:
        resolved = _resolve_proposal(proposal, event_ids, by_key)
        if resolved is None:
            edge_rejections.append(
                {
                    "from_event_ref": proposal.from_event_id,
                    "to_event_ref": proposal.to_event_id,
                    "edge_type": proposal.edge_type,
                    "reason": "AMBIGUOUS_OR_UNKNOWN_EVENT_REF",
                }
            )
            continue
        decision = propose_edge(resolved, event_ids)
        if decision.accepted and decision.edge is not None:
            accepted_edges.append(decision.edge)
        else:
            edge_rejections.append(
                {
                    "from_event_ref": proposal.from_event_id,
                    "to_event_ref": proposal.to_event_id,
                    "edge_type": proposal.edge_type,
                    "reason": decision.reason,
                }
            )

    if cooccurrence_window_days is not None:
        existing = {(e.from_event_id, e.to_event_id, e.edge_type) for e in accepted_edges}
        for edge in _derive_cooccurrence_edges(events, cooccurrence_window_days):
            key = (edge.from_event_id, edge.to_event_id, edge.edge_type)
            reverse = (
                edge.to_event_id,
                edge.from_event_id,
                edge.edge_type,
            )
            if key not in existing and reverse not in existing:
                accepted_edges.append(edge)
                existing.add(key)

    withdrawn_ids = {e.event_id for e in events if e.status == EVENT_STATUS_WITHDRAWN}
    final_edges: list[Edge] = []
    for edge in accepted_edges:
        if edge.from_event_id in withdrawn_ids or edge.to_event_id in withdrawn_ids:
            if edge.edge_type in _CAUSAL_EDGE_TYPES:
                edge = replace(
                    edge,
                    status=EDGE_STATUS_SUSPENDED,
                    status_reason="DEPENDENCY_WITHDRAWN",
                )
            else:
                edge = replace(
                    edge,
                    status=EDGE_STATUS_DOWNGRADED,
                    status_reason="DEPENDENCY_WITHDRAWN",
                )
        final_edges.append(edge)

    for event_id in sorted(withdrawn_ids):
        related = [e.edge_id for e in final_edges if event_id in (e.from_event_id, e.to_event_id)]
        if related:
            questions.add(
                "DEPENDENCY_WITHDRAWN",
                ("事件已被撤回，依赖它的跨事件结论降级；在取得重新确认的原件前不得继续使用。"),
                event_ids=[event_id],
                edge_ids=related,
                missing_fields=["reinstated_source"],
            )

    for edge in final_edges:
        if edge.edge_type == EDGE_HYPOTHESIZED_CAUSAL and edge.bridge_status == BRIDGE_MISSING:
            questions.add(
                "BRIDGE_FACT_MISSING",
                ("候选因果边已写明经济变量与中间条件，但缺少桥接事实；不能升级为已验证关系。"),
                event_ids=[edge.from_event_id, edge.to_event_id],
                edge_ids=[edge.edge_id],
                missing_fields=["bridge_facts"],
            )

    for event in events:
        if event.rating.escalation_reason:
            questions.add(
                "ESCALATE_009",
                ("事件为重大且存在复杂/高不确定/证据矛盾，建议按需交 IDEA-009 做深层论证核验。"),
                event_ids=[event.event_id],
                missing_fields=["deep_argument_audit"],
                escalate_to="009",
                escalation_reason=event.rating.escalation_reason,
            )

    unknowns: list[dict[str, Any]] = []
    for event in events:
        for axis_name, axis in (
            ("scope", event.rating.scope),
            ("persistence", event.rating.persistence),
            ("path_evidence", event.rating.path_evidence),
            ("novelty", event.rating.novelty),
            ("heat", event.rating.heat),
        ):
            if axis.status == "UNKNOWN":
                unknowns.append(
                    {
                        "scope": "RATING",
                        "ref": event.event_id,
                        "field": axis_name,
                        "value": "UNKNOWN",
                        "reason": axis.reason,
                    }
                )
        if event.independent_artifact_reason:
            unknowns.append(
                {
                    "scope": "EVENT",
                    "ref": event.event_id,
                    "field": "independent_artifact_count",
                    "value": event.independent_artifact_count,
                    "reason": event.independent_artifact_reason,
                }
            )
        if event.pit_status == PIT_UNKNOWN:
            unknowns.append(
                {
                    "scope": "EVENT",
                    "ref": event.event_id,
                    "field": "pit_status",
                    "value": "PIT_UNKNOWN",
                    "reason": "UNKNOWN_PRECISION",
                }
            )
    for edge in final_edges:
        if edge.bridge_status == BRIDGE_MISSING:
            unknowns.append(
                {
                    "scope": "EDGE",
                    "ref": edge.edge_id,
                    "field": "bridge_facts",
                    "value": "MISSING",
                    "reason": "NO_BRIDGE_FACT_EVIDENCE",
                }
            )

    visible_doc_ids: set[str] = set()
    for event in events:
        visible_doc_ids.update(event.doc_ids)
    visible_reports = [r for r in reports if r.doc_id in visible_doc_ids]
    metrics = _dedup_metrics(visible_reports, events)
    for field in (
        "dedup_precision",
        "dedup_recall",
        "attention_reduction",
    ):
        if metrics[field] is None:
            unknowns.append(
                {
                    "scope": "DEDUP",
                    "ref": "metrics",
                    "field": field,
                    "value": None,
                    "reason": metrics[f"{field}_reason"],
                }
            )

    final_edges.sort(key=lambda e: e.edge_id)
    question_list = questions.values()

    return EventSet(
        cutoff=cutoff,
        events=tuple(events),
        edges=tuple(final_edges),
        open_questions=tuple(question_list),
        rejected_events=tuple(rejected),
        edge_rejections=tuple(edge_rejections),
        dedup_metrics=metrics,
        report_count=len(reports),
        visible_report_count=len(visible_reports),
        unknowns=tuple(unknowns),
        generated_at=generated_at,
    )


__all__ = [
    "ALLOWED_EDGE_TYPES",
    "APPLICABILITY",
    "BRIDGE_MISSING",
    "BRIDGE_PRESENT",
    "BRIDGE_PRESENT_UNVERIFIED",
    "BridgeFact",
    "CHANGE_EXACT_REPRINT",
    "CHANGE_ORIGINAL",
    "CHANGE_SUBSTANTIVE_REVISION",
    "CHANGE_WITHDRAWAL",
    "EDGE_CO_OCCURRENCE",
    "EDGE_HYPOTHESIZED_CAUSAL",
    "EDGE_SHARED_VARIABLE",
    "EDGE_VERIFIED_LINK",
    "EVENT_STATUS_ACTIVE",
    "EVENT_STATUS_WITHDRAWN",
    "Edge",
    "EdgeDecision",
    "EdgeProposal",
    "EventRating",
    "EventRecord",
    "EventSet",
    "EventVersion",
    "NOVELTY_NOVEL",
    "NOVELTY_PARTIAL",
    "NOVELTY_REPEAT",
    "NOVELTY_UNKNOWN",
    "OpenQuestion",
    "PATH_NAMED_VARIABLE",
    "PATH_NO_EVIDENCE",
    "PATH_PLAUSIBLE",
    "PATH_UNKNOWN",
    "PATH_VERIFIED_BRIDGE",
    "PERSISTENCE_INSTITUTIONAL",
    "PERSISTENCE_REPEATED",
    "PERSISTENCE_SINGLE",
    "PERSISTENCE_UNKNOWN",
    "PIT_BLOCKED",
    "PIT_OK",
    "PIT_UNKNOWN",
    "PRECISION_DATE",
    "PRECISION_TIMESTAMP",
    "PRECISION_UNKNOWN",
    "RatingInput",
    "Report",
    "SCHEMA_EVENT_SET",
    "SCHEMA_OPEN_QUESTION",
    "SCOPE_CROSS_INDUSTRY",
    "SCOPE_INDUSTRY",
    "SCOPE_MARKET",
    "SCOPE_SUBJECT",
    "SCOPE_UNKNOWN",
    "content_hash",
    "knowledge_interval",
    "make_event_key",
    "normalize_text",
    "organize_events",
    "pit_status_for",
    "propose_edge",
    "rate_event",
]
