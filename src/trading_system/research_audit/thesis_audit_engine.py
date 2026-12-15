"""Mainline Module 3B deterministic argument-graph audit engine (PROPOSED).

Ported from IDEA-009 Milestone 1 for incremental integration into
TradingSystem.  Pure standard library; keeps the research governance contract
``status=PROPOSED``, ``authority=False``, ``formal_proof=False`` and
``investment_value=UNKNOWN``.

Scope
-----
Pure, deterministic implementation of the IDEA-009 minimal prototype defined
by ``09-IDEA-009-证据约束多路径推理.md`` (``009-spec@0.1``),
``13-统一指标及数据字典.md`` (``idea.dictionary@0.2``),
``14-工程对接契约与适配方案.md`` (``idea.integration-design@0.1``) and
``16-研究验收标准.md`` (``idea.validation-protocol@0.1``).

The engine performs **no I/O, no network access, no database access and reads
no wall clock**.  It audits a JSON-shaped argument graph and emits a candidate
``idea.argument-audit@0.1`` document.  It is not a theorem prover, not a DAG
proof, and not a trading signal.

Hard boundaries implemented
---------------------------
* A ``FACT`` or affirmative ``INFERENCE`` with no valid evidence and no
  established premise is ``UNSUPPORTED_ASSERTION``; the rate is reported.
* Evidence disclosed after ``cutoff`` is ``PIT_VIOLATION``; a dependent
  conclusion is ``PIT_BLOCKED`` and its affirmative form is denied.  A
  ``DATE``-precision disclosure on the cutoff date is ambiguous and
  ``PIT_BLOCKED``; it is never mapped to midnight.
* A ``SUPPORT``/``DEPENDS`` cycle is ``CIRCULAR_SUPPORT`` unless an explicit
  exogenous evidence reference anchors the component.  Circular support is
  not new evidence and the output never claims a DAG proof.
* A missing or unestablished required ``DEPENDS`` premise downgrades only the
  dependent conclusion (``INSUFFICIENT`` / ``CONDITIONAL``); unrelated valid
  branches keep their status.
* Multiple evidence references from the same ``source_family`` count as one
  independent support, never as several.
* Competing explanations coexist.  A surface tension caused by different
  exposures is classified ``APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE``, not
  a strict logical contradiction.
* Causal strength uses only ``DESCRIPTIVE_ASSOCIATION``,
  ``MECHANISM_PLAUSIBLE_UNIDENTIFIED``, ``IDENTIFIED_DESIGN`` and
  ``INSUFFICIENT``.  It is an ordinal taxonomy, not a probability ladder.
* Post-hoc attribution is a separate function.  It rejects ex-post evidence
  that is not strictly after the audit cutoff or that overlaps the ex-ante
  evidence set.  A correct outcome does not prove ex-ante logic sufficiency;
  a wrong outcome does not prove ex-ante logic error.
* Gap recall/precision are computed only when an independent ``true_gaps``
  set is supplied.  No gold standard means ``None``, never a fabricated
  accuracy.
* Evidence-request prioritisation is ordinal impact-versus-cost only.  No
  monetary utility is invented.

Numeric policy
--------------
Only ratios and counts are produced.  ``None`` means undefined/unknown and is
never silently converted to ``0``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum, StrEnum
from typing import Any, cast

__all__ = [
    "ArgumentAudit",
    "ArgumentGraph",
    "Alternative",
    "AttributionLabel",
    "AttributionReport",
    "CausalStrength",
    "Claim",
    "ClaimStatus",
    "Conflict",
    "ConflictType",
    "Edge",
    "EdgeType",
    "EvidenceRef",
    "EvidenceRequest",
    "NodeType",
    "Ordinal",
    "Polarity",
    "PostHocEvidence",
    "Precision",
    "audit_argument",
    "audit_graph",
    "attribute_outcome",
    "infer_causal_strength",
    "to_jsonable",
]

# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class NodeType(StrEnum):
    """Argument-graph node types (``009-spec@0.1`` §5)."""

    FACT = "FACT"
    ASSUMPTION = "ASSUMPTION"
    INFERENCE = "INFERENCE"
    QUESTION = "QUESTION"


class EdgeType(StrEnum):
    """Argument-graph edge types.

    All edges point *from the provider to the consumer*:

    * ``SUPPORT``: ``src`` supports ``dst``.
    * ``ATTACK``: ``src`` attacks ``dst``.
    * ``DEPENDS``: ``dst`` depends on the premise ``src``.
    """

    SUPPORT = "SUPPORT"
    ATTACK = "ATTACK"
    DEPENDS = "DEPENDS"


class Polarity(StrEnum):
    AFFIRM = "AFFIRM"
    DENY = "DENY"
    OPEN = "OPEN"


class Precision(StrEnum):
    """Time precision of a disclosure.

    ``DATE`` never silently becomes midnight.  A same-day ``DATE`` disclosure
    against a cutoff is ambiguous and is ``PIT_BLOCKED``.
    """

    SECOND = "SECOND"
    MINUTE = "MINUTE"
    HOUR = "HOUR"
    DATE = "DATE"
    UNKNOWN = "UNKNOWN"


class ClaimStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    CONDITIONAL = "CONDITIONAL"
    INSUFFICIENT = "INSUFFICIENT"
    UNSUPPORTED_ASSERTION = "UNSUPPORTED_ASSERTION"
    PIT_VIOLATION = "PIT_VIOLATION"
    PIT_BLOCKED = "PIT_BLOCKED"
    CIRCULAR_SUPPORT = "CIRCULAR_SUPPORT"
    ATTACKED = "ATTACKED"
    ASSUMED = "ASSUMED"
    OPEN = "OPEN"
    UNKNOWN = "UNKNOWN"


class CausalStrength(StrEnum):
    """Ordinal causal taxonomy; deliberately *not* a probability ladder."""

    DESCRIPTIVE_ASSOCIATION = "DESCRIPTIVE_ASSOCIATION"
    MECHANISM_PLAUSIBLE_UNIDENTIFIED = "MECHANISM_PLAUSIBLE_UNIDENTIFIED"
    IDENTIFIED_DESIGN = "IDENTIFIED_DESIGN"
    INSUFFICIENT = "INSUFFICIENT"


class Ordinal(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNKNOWN = "UNKNOWN"


class ConflictType(StrEnum):
    STRICT_CONTRADICTION = "STRICT_CONTRADICTION"
    APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE = "APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE"
    NOT_SAME_PROPOSITION = "NOT_SAME_PROPOSITION"
    NO_CONTRADICTION = "NO_CONTRADICTION"
    UNDETERMINED = "UNDETERMINED"


class AttributionLabel(StrEnum):
    """Allowed multi-cause post-hoc attribution labels (``009-spec@0.1`` §7)."""

    NOT_PUBLIC = "NOT_PUBLIC"
    SOURCE_DELAY = "SOURCE_DELAY"
    PUBLIC_BUT_MISSED = "PUBLIC_BUT_MISSED"
    PARSE_ERROR = "PARSE_ERROR"
    LOGIC_ERROR = "LOGIC_ERROR"
    MODEL_ASSUMPTION = "MODEL_ASSUMPTION"
    IRREDUCIBLE_UNCERTAINTY = "IRREDUCIBLE_UNCERTAINTY"
    UNKNOWN = "UNKNOWN"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _coerce_enum(value: Any, enum_cls: type[Enum]) -> Any:
    if value is None:
        return None
    if isinstance(value, enum_cls):
        return value
    return enum_cls(value)


def to_jsonable(value: Any) -> Any:
    """Return a JSON-safe copy without ever inventing numeric defaults."""

    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return [to_jsonable(v) for v in sorted(value, key=str)]
    return value


def _dedupe(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


# ---------------------------------------------------------------------------
# Input models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvidenceRef:
    """A concrete evidence reference.

    ``content`` is intentionally *not* emitted by the audit.  The audit only
    exposes identity, source family, time and PIT state, so changing the prose
    of a future document cannot change an ex-ante audit.
    """

    ref_id: str
    source_id: str
    source_family: str = ""
    disclosed_at: datetime | date | None = None
    precision: Precision = Precision.DATE
    fact_kind: str = "UNKNOWN"
    quoted_location: str = ""
    content: str = ""

    def __post_init__(self) -> None:
        if not self.ref_id:
            raise ValueError("EvidenceRef.ref_id must be non-empty")
        if not self.source_id:
            raise ValueError("EvidenceRef.source_id must be non-empty")
        object.__setattr__(self, "precision", _coerce_enum(self.precision, Precision))
        if not self.source_family:
            object.__setattr__(self, "source_family", self.source_id)


@dataclass(frozen=True)
class Claim:
    """An argument-graph node.

    ``required_depends`` lists premise claim ids that *must* exist and be
    established for an ``INFERENCE`` to stay affirmative.  The graph builder
    expands each entry into a required ``DEPENDS`` edge.
    """

    claim_id: str
    node_type: NodeType
    statement: str
    polarity: Polarity = Polarity.AFFIRM
    evidence_refs: tuple[str, ...] = ()
    proposition: str | None = None
    exposure: Mapping[str, str] = field(default_factory=dict)
    causal_strength: CausalStrength | None = None
    identification_design: str | None = None
    mechanism_refs: tuple[str, ...] = ()
    required_depends: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if not self.claim_id:
            raise ValueError("Claim.claim_id must be non-empty")
        if not self.statement:
            raise ValueError("Claim.statement must be non-empty")
        node_type = _coerce_enum(self.node_type, NodeType)
        object.__setattr__(self, "node_type", node_type)
        object.__setattr__(self, "polarity", _coerce_enum(self.polarity, Polarity))
        object.__setattr__(self, "evidence_refs", _dedupe(self.evidence_refs))
        object.__setattr__(self, "mechanism_refs", _dedupe(self.mechanism_refs))
        object.__setattr__(self, "required_depends", _dedupe(self.required_depends))
        object.__setattr__(self, "exposure", dict(self.exposure))
        if self.causal_strength is not None:
            object.__setattr__(
                self,
                "causal_strength",
                _coerce_enum(self.causal_strength, CausalStrength),
            )
        if node_type == NodeType.QUESTION:
            object.__setattr__(self, "polarity", Polarity.OPEN)
        elif self.polarity == Polarity.OPEN:
            raise ValueError(f"Claim {self.claim_id!r}: only QUESTION nodes may be OPEN")


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    kind: EdgeType
    required: bool = True
    note: str = ""

    def __post_init__(self) -> None:
        if not self.src or not self.dst:
            raise ValueError("Edge.src and Edge.dst must be non-empty")
        object.__setattr__(self, "kind", _coerce_enum(self.kind, EdgeType))


@dataclass(frozen=True)
class Alternative:
    """A competing explanation.  Several may stay active at once."""

    alternative_id: str
    explanation: str
    linked_claim_ids: tuple[str, ...] = ()
    status: str = "ACTIVE"
    distinguishing_evidence: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if self.status not in {"ACTIVE", "RULED_OUT", "UNKNOWN"}:
            raise ValueError("Alternative.status must be ACTIVE, RULED_OUT or UNKNOWN")
        object.__setattr__(self, "linked_claim_ids", _dedupe(self.linked_claim_ids))
        object.__setattr__(self, "distinguishing_evidence", _dedupe(self.distinguishing_evidence))


@dataclass(frozen=True)
class Conflict:
    conflict_id: str
    claim_a: str
    claim_b: str
    note: str = ""


@dataclass(frozen=True)
class EvidenceRequest:
    """A candidate follow-up evidence request, ranked by ordinal VOI."""

    request_id: str
    question: str
    target_claim_ids: tuple[str, ...]
    impact: Ordinal = Ordinal.UNKNOWN
    cost: Ordinal = Ordinal.UNKNOWN
    rationale: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "impact", _coerce_enum(self.impact, Ordinal))
        object.__setattr__(self, "cost", _coerce_enum(self.cost, Ordinal))
        object.__setattr__(self, "target_claim_ids", _dedupe(self.target_claim_ids))


@dataclass(frozen=True)
class PostHocEvidence:
    """Evidence that became available only after the ex-ante cutoff."""

    ref_id: str
    disclosed_at: datetime | date
    source_family: str
    content: str = ""
    fact_kind: str = "UNKNOWN"


@dataclass(frozen=True)
class ArgumentGraph:
    claims: tuple[Claim, ...]
    evidence: tuple[EvidenceRef, ...] = ()
    edges: tuple[Edge, ...] = ()
    alternatives: tuple[Alternative, ...] = ()
    conflicts: tuple[Conflict, ...] = ()
    evidence_requests: tuple[EvidenceRequest, ...] = ()
    true_gaps: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "claims", tuple(self.claims))
        object.__setattr__(self, "evidence", tuple(self.evidence))
        object.__setattr__(self, "edges", tuple(self.edges))
        object.__setattr__(self, "alternatives", tuple(self.alternatives))
        object.__setattr__(self, "conflicts", tuple(self.conflicts))
        object.__setattr__(self, "evidence_requests", tuple(self.evidence_requests))
        if self.true_gaps is not None:
            object.__setattr__(self, "true_gaps", tuple(self.true_gaps))


# ---------------------------------------------------------------------------
# Output models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArgumentAudit:
    """A JSON-safe candidate ``idea.argument-audit@0.1`` document."""

    payload: Mapping[str, Any]
    cutoff_value: datetime | date
    evidence_ref_ids: frozenset[str] = frozenset()

    @property
    def cutoff(self) -> datetime | date:
        return self.cutoff_value

    @property
    def statuses(self) -> Mapping[str, str]:
        return cast(Mapping[str, str], self.payload["statuses"])

    @property
    def metrics(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.payload["metrics"])

    @property
    def critical_gaps(self) -> tuple[Mapping[str, Any], ...]:
        return cast(tuple[Mapping[str, Any], ...], tuple(self.payload["critical_gaps"]))

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], to_jsonable(dict(self.payload)))


@dataclass(frozen=True)
class AttributionReport:
    case_id: str
    outcome: str
    labels: tuple[AttributionLabel, ...]
    isolation_ok: bool
    rejected_refs: tuple[str, ...]
    logic_assessment: str
    rationale: str = ""
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "idea.attribution@0.1",
            "status": "PROPOSED",
            "authority": False,
            "investment_value": "UNKNOWN",
            "case_id": self.case_id,
            "outcome": self.outcome,
            "labels": [label.value for label in self.labels],
            "isolation_ok": self.isolation_ok,
            "rejected_refs": list(self.rejected_refs),
            "logic_assessment": self.logic_assessment,
            "outcome_does_not_imply_logic": True,
            "premise_logic_unchanged": True,
            "rationale": self.rationale,
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# PIT (point-in-time) checks
# ---------------------------------------------------------------------------

PIT_OK = "OK"
PIT_VIOLATION = "PIT_VIOLATION"
PIT_BLOCKED = "PIT_BLOCKED"
PIT_UNKNOWN = "PIT_UNKNOWN"


def _pit_state(ev: EvidenceRef, cutoff: datetime | date) -> tuple[str, str]:
    """Return ``(state, detail)`` for one evidence item against ``cutoff``.

    Rules
    -----
    * Missing ``disclosed_at`` -> ``PIT_UNKNOWN`` (cannot prove availability).
    * Calendar date after cutoff -> ``PIT_VIOLATION``.
    * Calendar date before cutoff -> ``OK``.
    * Same calendar day:
        - ``DATE`` precision (or a date-only value) -> ``PIT_BLOCKED``;
        - a date-only cutoff with time-bearing evidence -> ``PIT_BLOCKED``;
        - otherwise compare the two datetimes.
    """

    if ev.disclosed_at is None:
        return (PIT_UNKNOWN, "DISCLOSED_AT_MISSING")

    disclosed = ev.disclosed_at
    date_only = ev.precision == Precision.DATE or not isinstance(disclosed, datetime)
    d_date = disclosed.date() if isinstance(disclosed, datetime) else disclosed

    if isinstance(cutoff, datetime):
        c_date = cutoff.date()
        c_dt: datetime | None = cutoff
    else:
        c_date = cutoff
        c_dt = None

    if d_date > c_date:
        return (PIT_VIOLATION, "DISCLOSED_AFTER_CUTOFF")
    if d_date < c_date:
        return (PIT_OK, "DISCLOSED_BEFORE_CUTOFF")

    # Same calendar day.
    if date_only or c_dt is None:
        return (PIT_BLOCKED, "SAME_DAY_PRECISION_AMBIGUOUS")
    if isinstance(disclosed, datetime) and disclosed > c_dt:
        return (PIT_VIOLATION, "DISCLOSED_AFTER_CUTOFF_TIME")
    return (PIT_OK, "DISCLOSED_BEFORE_CUTOFF_TIME")


# ---------------------------------------------------------------------------
# Graph utilities
# ---------------------------------------------------------------------------

_SUPPORT_LIKE = {EdgeType.SUPPORT, EdgeType.DEPENDS}

_RANK: dict[ClaimStatus, int] = {
    ClaimStatus.PIT_VIOLATION: 0,
    ClaimStatus.PIT_BLOCKED: 1,
    ClaimStatus.CIRCULAR_SUPPORT: 2,
    ClaimStatus.INSUFFICIENT: 3,
    ClaimStatus.UNSUPPORTED_ASSERTION: 4,
    ClaimStatus.ATTACKED: 5,
    ClaimStatus.CONDITIONAL: 6,
    ClaimStatus.SUPPORTED: 7,
    ClaimStatus.ASSUMED: 7,
    ClaimStatus.OPEN: 7,
    ClaimStatus.UNKNOWN: 0,
}


def _worse(a: ClaimStatus, b: ClaimStatus) -> ClaimStatus:
    return a if _RANK[a] <= _RANK[b] else b


def _strongly_connected_components(
    nodes: Sequence[str], adjacency: Mapping[str, Sequence[str]]
) -> list[tuple[str, ...]]:
    """Iterative Kosaraju SCC; deterministic for a given node order."""

    visited: set[str] = set()
    order: list[str] = []

    for start in nodes:
        if start in visited:
            continue
        stack: list[tuple[str, bool]] = [(start, False)]
        while stack:
            node, processed = stack.pop()
            if processed:
                order.append(node)
                continue
            if node in visited:
                continue
            visited.add(node)
            stack.append((node, True))
            for nxt in adjacency.get(node, ()):
                if nxt not in visited:
                    stack.append((nxt, False))

    reverse: dict[str, list[str]] = {node: [] for node in nodes}
    for node in nodes:
        for nxt in adjacency.get(node, ()):
            if nxt in reverse:
                reverse[nxt].append(node)

    visited.clear()
    components: list[tuple[str, ...]] = []
    for node in reversed(order):
        if node in visited:
            continue
        component: list[str] = []
        component_stack: list[str] = [node]
        visited.add(node)
        while component_stack:
            current = component_stack.pop()
            component.append(current)
            for nxt in reverse.get(current, ()):
                if nxt not in visited:
                    visited.add(nxt)
                    component_stack.append(nxt)
        components.append(tuple(sorted(component)))
    return components


def _required_dep_ids(claim: Claim, edges: Sequence[Edge]) -> tuple[str, ...]:
    ids = list(claim.required_depends)
    for edge in edges:
        if edge.kind == EdgeType.DEPENDS and edge.required and edge.dst == claim.claim_id:
            ids.append(edge.src)
    return _dedupe(ids)


# ---------------------------------------------------------------------------
# Core status resolution
# ---------------------------------------------------------------------------

_NON_ESTABLISHED = {
    ClaimStatus.INSUFFICIENT,
    ClaimStatus.UNSUPPORTED_ASSERTION,
    ClaimStatus.PIT_VIOLATION,
    ClaimStatus.PIT_BLOCKED,
    ClaimStatus.CIRCULAR_SUPPORT,
    ClaimStatus.ATTACKED,
    ClaimStatus.UNKNOWN,
}

_DENIED_STATUSES = {
    ClaimStatus.PIT_VIOLATION,
    ClaimStatus.PIT_BLOCKED,
    ClaimStatus.UNSUPPORTED_ASSERTION,
    ClaimStatus.CIRCULAR_SUPPORT,
    ClaimStatus.INSUFFICIENT,
}

_GAP_STATUSES = {
    ClaimStatus.CONDITIONAL,
    ClaimStatus.INSUFFICIENT,
    ClaimStatus.UNSUPPORTED_ASSERTION,
    ClaimStatus.PIT_VIOLATION,
    ClaimStatus.PIT_BLOCKED,
    ClaimStatus.CIRCULAR_SUPPORT,
    ClaimStatus.ATTACKED,
}

_HARD_GAP_STATUSES = {
    ClaimStatus.INSUFFICIENT,
    ClaimStatus.UNSUPPORTED_ASSERTION,
    ClaimStatus.PIT_VIOLATION,
    ClaimStatus.PIT_BLOCKED,
    ClaimStatus.CIRCULAR_SUPPORT,
}

_GAP_REASON = {
    ClaimStatus.PIT_VIOLATION: "EVIDENCE_DISCLOSED_AFTER_CUTOFF",
    ClaimStatus.PIT_BLOCKED: "EVIDENCE_TIME_NOT_PROVABLE_AT_CUTOFF",
    ClaimStatus.UNSUPPORTED_ASSERTION: "NO_VALID_EVIDENCE_OR_ESTABLISHED_PREMISE",
    ClaimStatus.CIRCULAR_SUPPORT: "SUPPORT_CYCLE_WITHOUT_EXOGENOUS_EVIDENCE",
    ClaimStatus.INSUFFICIENT: "REQUIRED_PREMISE_MISSING",
    ClaimStatus.ATTACKED: "ESTABLISHED_COUNTER_EVIDENCE",
    ClaimStatus.CONDITIONAL: "PREMISE_CONDITIONAL_OR_UNPROVEN",
}

_CANDIDATE_LABELS: dict[ClaimStatus, tuple[str, ...]] = {
    ClaimStatus.PIT_VIOLATION: ("NOT_PUBLIC", "SOURCE_DELAY"),
    ClaimStatus.PIT_BLOCKED: ("NOT_PUBLIC", "SOURCE_DELAY"),
    ClaimStatus.UNSUPPORTED_ASSERTION: ("PUBLIC_BUT_MISSED", "PARSE_ERROR"),
    ClaimStatus.CIRCULAR_SUPPORT: ("LOGIC_ERROR",),
    ClaimStatus.INSUFFICIENT: ("PUBLIC_BUT_MISSED", "IRREDUCIBLE_UNCERTAINTY"),
    ClaimStatus.ATTACKED: ("LOGIC_ERROR", "MODEL_ASSUMPTION"),
    ClaimStatus.CONDITIONAL: ("MODEL_ASSUMPTION", "IRREDUCIBLE_UNCERTAINTY"),
}

_IDENTIFICATION_DESIGNS = {
    "RCT",
    "RANDOMIZED_CONTROLLED_TRIAL",
    "DID",
    "DIFFERENCE_IN_DIFFERENCES",
    "IV",
    "INSTRUMENTAL_VARIABLE",
    "RDD",
    "REGRESSION_DISCONTINUITY",
    "MATCHING",
    "SYNTHETIC_CONTROL",
}


@dataclass
class _ClaimInfo:
    valid_refs: list[EvidenceRef] = field(default_factory=list)
    missing_refs: list[str] = field(default_factory=list)
    unknown_time_refs: list[EvidenceRef] = field(default_factory=list)
    own_pit_state: str | None = None
    required_deps: tuple[str, ...] = ()
    support_sources: tuple[str, ...] = ()
    attack_sources: tuple[str, ...] = ()
    independent_families: int = 0
    in_cycle: bool = False
    cycle_anchored: bool = False
    flags: set[str] = field(default_factory=set)


def _analyse_claims(
    claims_by_id: Mapping[str, Claim],
    evidence_by_id: Mapping[str, EvidenceRef],
    edges: Sequence[Edge],
    cutoff: datetime | date,
) -> dict[str, _ClaimInfo]:
    info: dict[str, _ClaimInfo] = {}

    support_like_pairs: set[tuple[str, str]] = set()
    for edge in edges:
        if edge.kind in _SUPPORT_LIKE and edge.src in claims_by_id and edge.dst in claims_by_id:
            support_like_pairs.add((edge.src, edge.dst))

    adjacency: dict[str, list[str]] = {cid: [] for cid in claims_by_id}
    for src, dst in sorted(support_like_pairs):
        adjacency[src].append(dst)

    components = _strongly_connected_components(sorted(claims_by_id), adjacency)
    cycle_components: list[tuple[str, ...]] = []
    for component in components:
        self_loop = any((node, node) in support_like_pairs for node in component)
        if len(component) > 1 or self_loop:
            cycle_components.append(component)

    has_valid_by_id = {
        claim_id: _has_valid_evidence(claim, evidence_by_id, cutoff)
        for claim_id, claim in claims_by_id.items()
    }

    for claim_id, claim in claims_by_id.items():
        entry = _ClaimInfo()

        refs: list[EvidenceRef] = []
        for ref_id in claim.evidence_refs:
            ev = evidence_by_id.get(ref_id)
            if ev is None:
                entry.missing_refs.append(ref_id)
            else:
                refs.append(ev)

        states = {ev.ref_id: _pit_state(ev, cutoff) for ev in refs}
        violations = [ev for ev in refs if states[ev.ref_id][0] == PIT_VIOLATION]
        blocked = [ev for ev in refs if states[ev.ref_id][0] == PIT_BLOCKED]
        unknown_time = [ev for ev in refs if states[ev.ref_id][0] == PIT_UNKNOWN]
        valid = [ev for ev in refs if states[ev.ref_id][0] == PIT_OK]

        entry.valid_refs = valid
        entry.unknown_time_refs = unknown_time
        entry.independent_families = len({ev.source_family for ev in valid})

        if violations:
            entry.own_pit_state = PIT_VIOLATION
            entry.flags.add("EVIDENCE_AFTER_CUTOFF")
        elif blocked:
            entry.own_pit_state = PIT_BLOCKED
            entry.flags.add("SAME_DAY_PRECISION_AMBIGUOUS")
        elif unknown_time:
            entry.own_pit_state = PIT_UNKNOWN
            entry.flags.add("EVIDENCE_TIME_UNKNOWN")
        if entry.missing_refs:
            entry.flags.add("MISSING_EVIDENCE_REF")
        if valid and entry.independent_families == 1:
            entry.flags.add("SINGLE_SOURCE_FAMILY")

        entry.required_deps = _required_dep_ids(claim, edges)
        entry.support_sources = _dedupe(
            edge.src
            for edge in edges
            if edge.kind == EdgeType.SUPPORT and edge.dst == claim_id and edge.src in claims_by_id
        )
        entry.attack_sources = _dedupe(
            edge.src
            for edge in edges
            if edge.kind == EdgeType.ATTACK and edge.dst == claim_id and edge.src in claims_by_id
        )

        for component in cycle_components:
            if claim_id in component:
                entry.in_cycle = True
                entry.cycle_anchored = any(has_valid_by_id[node] for node in component)
                entry.flags.add("CIRCULAR")
                if entry.cycle_anchored:
                    entry.flags.add("ANCHORED_CIRCULAR")
                break

        info[claim_id] = entry

    return info


def _has_valid_evidence(
    claim: Claim,
    evidence_by_id: Mapping[str, EvidenceRef],
    cutoff: datetime | date,
) -> bool:
    for ref_id in claim.evidence_refs:
        ev = evidence_by_id.get(ref_id)
        if ev is not None and _pit_state(ev, cutoff)[0] == PIT_OK:
            return True
    return False


def _grounding_level(
    claim: Claim,
    entry: _ClaimInfo,
    status: Mapping[str, ClaimStatus],
) -> str:
    """Return ``STRONG``, ``WEAK`` or ``NONE`` for a FACT/INFERENCE."""

    if claim.node_type == NodeType.FACT:
        if entry.valid_refs:
            return "STRONG"
        if entry.unknown_time_refs:
            return "WEAK"
        return "NONE"

    if claim.node_type != NodeType.INFERENCE:
        return "STRONG"

    if entry.valid_refs:
        return "STRONG"

    deps_present = bool(entry.required_deps) and all(dep in status for dep in entry.required_deps)
    if deps_present:
        dep_statuses = [status[dep] for dep in entry.required_deps]
        if all(s == ClaimStatus.SUPPORTED for s in dep_statuses):
            return "STRONG"
        # A declared but conditional/unestablished premise keeps the dependent
        # conclusion conditional rather than calling it unsupported.
        return "WEAK"
    if entry.required_deps:
        # Some required premise is missing from the graph; the dependency
        # check reports INSUFFICIENT for this node.
        return "NONE"

    support_statuses = [status[src] for src in entry.support_sources if src in status]
    if support_statuses:
        if any(s in {ClaimStatus.SUPPORTED, ClaimStatus.ASSUMED} for s in support_statuses):
            return "STRONG"
        return "WEAK"

    if entry.unknown_time_refs:
        return "WEAK"
    return "NONE"


def _base_statuses(
    claims_by_id: Mapping[str, Claim],
    info: Mapping[str, _ClaimInfo],
) -> dict[str, ClaimStatus]:
    base: dict[str, ClaimStatus] = {}
    for claim_id, claim in claims_by_id.items():
        entry = info[claim_id]
        if claim.node_type == NodeType.QUESTION:
            status = ClaimStatus.OPEN
        elif claim.node_type == NodeType.ASSUMPTION:
            status = ClaimStatus.ASSUMED
        else:
            status = ClaimStatus.SUPPORTED
        if entry.own_pit_state == PIT_VIOLATION:
            status = ClaimStatus.PIT_VIOLATION
        elif entry.own_pit_state == PIT_BLOCKED:
            status = ClaimStatus.PIT_BLOCKED
        base[claim_id] = status
    return base


def _support_fixed_point(
    start: Mapping[str, ClaimStatus],
    base: Mapping[str, ClaimStatus],
    claims_by_id: Mapping[str, Claim],
    info: Mapping[str, _ClaimInfo],
    upstream: Mapping[str, Sequence[str]],
) -> dict[str, ClaimStatus]:
    """Converge support/dependency/PIT/cycle statuses *without* attacks.

    This phase is monotone: every status can only get worse, so the iteration
    reaches a stable conservative result.  Attacks are applied only afterwards,
    against these stable statuses.  That ordering prevents a still-tentative
    ``SUPPORTED`` attacker from activating a counter-evidence flag before its
    own grounding has been resolved.
    """

    def has_upstream_bad(claim_id: str, current: Mapping[str, ClaimStatus]) -> bool:
        seen: set[str] = set()
        stack = list(upstream.get(claim_id, ()))
        while stack:
            node = stack.pop()
            if node in seen:
                continue
            seen.add(node)
            if current.get(node) in {
                ClaimStatus.PIT_VIOLATION,
                ClaimStatus.PIT_BLOCKED,
            }:
                return True
            stack.extend(upstream.get(node, ()))
        return False

    status = dict(start)
    max_passes = max(8, len(claims_by_id) * 4)
    for _ in range(max_passes):
        previous = dict(status)
        updated = dict(status)
        for claim_id in sorted(claims_by_id):
            claim = claims_by_id[claim_id]
            entry = info[claim_id]
            candidate = base[claim_id]

            if has_upstream_bad(claim_id, previous):
                candidate = _worse(candidate, ClaimStatus.PIT_BLOCKED)

            if entry.in_cycle and not entry.valid_refs:
                if entry.cycle_anchored:
                    candidate = _worse(candidate, ClaimStatus.CONDITIONAL)
                else:
                    candidate = _worse(candidate, ClaimStatus.CIRCULAR_SUPPORT)

            if claim.node_type == NodeType.INFERENCE:
                missing = [dep for dep in entry.required_deps if dep not in claims_by_id]
                if missing:
                    candidate = _worse(candidate, ClaimStatus.INSUFFICIENT)
                else:
                    for dep in entry.required_deps:
                        if previous[dep] == ClaimStatus.SUPPORTED:
                            continue
                        # A declared assumption or a conditional/bad premise
                        # makes the dependent conclusion conditional, not false.
                        candidate = _worse(candidate, ClaimStatus.CONDITIONAL)

            if claim.node_type in {NodeType.FACT, NodeType.INFERENCE}:
                if not entry.in_cycle:
                    level = _grounding_level(claim, entry, previous)
                    if level == "NONE":
                        candidate = _worse(candidate, ClaimStatus.UNSUPPORTED_ASSERTION)
                    elif level == "WEAK":
                        candidate = _worse(candidate, ClaimStatus.CONDITIONAL)

            if claim.node_type in {NodeType.FACT, NodeType.INFERENCE} and (
                entry.unknown_time_refs or entry.missing_refs
            ):
                candidate = _worse(candidate, ClaimStatus.CONDITIONAL)

            updated[claim_id] = _worse(previous[claim_id], candidate)

        if updated == status:
            break
        status = updated

    return status


def _apply_attacks(
    status: Mapping[str, ClaimStatus],
    claims_by_id: Mapping[str, Claim],
    info: Mapping[str, _ClaimInfo],
) -> dict[str, ClaimStatus]:
    updated = dict(status)
    for claim_id in sorted(claims_by_id):
        claim = claims_by_id[claim_id]
        if claim.node_type == NodeType.QUESTION:
            continue
        entry = info[claim_id]
        attacker_statuses = [status[src] for src in entry.attack_sources if src in status]
        if any(s in {ClaimStatus.SUPPORTED, ClaimStatus.ASSUMED} for s in attacker_statuses):
            updated[claim_id] = _worse(updated[claim_id], ClaimStatus.ATTACKED)
        elif any(s == ClaimStatus.CONDITIONAL for s in attacker_statuses):
            updated[claim_id] = _worse(updated[claim_id], ClaimStatus.CONDITIONAL)
    return updated


def _compute_statuses(
    claims_by_id: Mapping[str, Claim],
    info: Mapping[str, _ClaimInfo],
) -> dict[str, ClaimStatus]:
    base = _base_statuses(claims_by_id, info)

    upstream: dict[str, list[str]] = {cid: [] for cid in claims_by_id}
    for claim_id in claims_by_id:
        entry = info[claim_id]
        upstream[claim_id].extend(entry.support_sources)
        upstream[claim_id].extend(dep for dep in entry.required_deps if dep in claims_by_id)

    status = dict(base)
    max_rounds = max(4, len(claims_by_id) * 2)
    for _ in range(max_rounds):
        status = _support_fixed_point(status, base, claims_by_id, info, upstream)
        attacked = _apply_attacks(status, claims_by_id, info)
        if attacked == status:
            break
        status = attacked

    return status


# ---------------------------------------------------------------------------
# Causal strength
# ---------------------------------------------------------------------------


def infer_causal_strength(
    claim: Claim,
    evidence_by_id: Mapping[str, EvidenceRef],
    cutoff: datetime | date,
) -> CausalStrength | None:
    """Map declared design/mechanism evidence onto the four-level taxonomy."""

    if claim.node_type != NodeType.INFERENCE:
        return None
    if claim.causal_strength is not None:
        return claim.causal_strength

    has_valid = _has_valid_evidence(claim, evidence_by_id, cutoff)
    if not has_valid:
        return CausalStrength.INSUFFICIENT

    design = (claim.identification_design or "").upper()
    if design in _IDENTIFICATION_DESIGNS:
        return CausalStrength.IDENTIFIED_DESIGN
    if claim.mechanism_refs:
        return CausalStrength.MECHANISM_PLAUSIBLE_UNIDENTIFIED
    return CausalStrength.DESCRIPTIVE_ASSOCIATION


# ---------------------------------------------------------------------------
# Conflicts
# ---------------------------------------------------------------------------


def _classify_conflict(
    claim_a: Claim | None, claim_b: Claim | None
) -> tuple[ConflictType, tuple[str, ...]]:
    if claim_a is None or claim_b is None:
        return (ConflictType.UNDETERMINED, ())

    if claim_a.proposition is not None and claim_b.proposition is not None:
        same_proposition = claim_a.proposition == claim_b.proposition
    elif claim_a.proposition is None and claim_b.proposition is None:
        same_proposition = claim_a.statement == claim_b.statement
    else:
        same_proposition = False

    if not same_proposition:
        shared = set(claim_a.exposure) & set(claim_b.exposure)
        differing = tuple(
            sorted(key for key in shared if claim_a.exposure.get(key) != claim_b.exposure.get(key))
        )
        if differing:
            return (ConflictType.APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE, differing)
        return (ConflictType.NOT_SAME_PROPOSITION, ())

    if claim_a.polarity == claim_b.polarity or Polarity.OPEN in {
        claim_a.polarity,
        claim_b.polarity,
    }:
        return (ConflictType.NO_CONTRADICTION, ())

    dimensions = set(claim_a.exposure) | set(claim_b.exposure)
    differing = tuple(
        sorted(key for key in dimensions if claim_a.exposure.get(key) != claim_b.exposure.get(key))
    )
    if differing:
        return (ConflictType.APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE, differing)
    return (ConflictType.STRICT_CONTRADICTION, ())


# ---------------------------------------------------------------------------
# Ordinal VOI
# ---------------------------------------------------------------------------

_IMPACT_RANK = {
    Ordinal.HIGH: 3,
    Ordinal.MEDIUM: 2,
    Ordinal.LOW: 1,
    Ordinal.UNKNOWN: 0,
}
_COST_RANK = {
    Ordinal.LOW: 1,
    Ordinal.MEDIUM: 2,
    Ordinal.HIGH: 3,
    Ordinal.UNKNOWN: 4,
}


def _rank_evidence_requests(
    requests: Sequence[EvidenceRequest],
    claims_by_id: Mapping[str, Claim],
) -> list[dict[str, Any]]:
    ordered = sorted(
        requests,
        key=lambda r: (
            -_IMPACT_RANK[r.impact],
            _COST_RANK[r.cost],
            r.request_id,
        ),
    )
    out: list[dict[str, Any]] = []
    for priority, request in enumerate(ordered, start=1):
        out.append(
            {
                "request_id": request.request_id,
                "question": request.question,
                "target_claim_ids": list(request.target_claim_ids),
                "targets_missing": [
                    cid for cid in request.target_claim_ids if cid not in claims_by_id
                ],
                "impact": request.impact.value,
                "cost": request.cost.value,
                "priority": priority,
                "voi_basis": "ORDINAL_IMPACT_VS_COST",
                "currency_utility": "UNKNOWN",
                "rationale": request.rationale,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Audit assembly
# ---------------------------------------------------------------------------


def _dedupe_edges(edges: Sequence[Edge]) -> list[Edge]:
    seen: set[tuple[str, str, str, bool]] = set()
    out: list[Edge] = []
    for edge in edges:
        key = (edge.src, edge.dst, edge.kind.value, edge.required)
        if key in seen:
            continue
        seen.add(key)
        out.append(edge)
    out.sort(key=lambda e: (e.src, e.dst, e.kind.value, e.required))
    return out


def _build_audit(
    graph: ArgumentGraph,
    cutoff: datetime | date,
) -> ArgumentAudit:
    claims_by_id: dict[str, Claim] = {}
    for claim in graph.claims:
        if claim.claim_id in claims_by_id:
            raise ValueError(f"Duplicate claim_id: {claim.claim_id!r}")
        claims_by_id[claim.claim_id] = claim

    evidence_by_id: dict[str, EvidenceRef] = {}
    for ev in graph.evidence:
        if ev.ref_id in evidence_by_id:
            raise ValueError(f"Duplicate evidence ref_id: {ev.ref_id!r}")
        evidence_by_id[ev.ref_id] = ev

    expanded_edges: list[Edge] = list(graph.edges)
    for claim in graph.claims:
        for dep in claim.required_depends:
            expanded_edges.append(
                Edge(
                    src=dep,
                    dst=claim.claim_id,
                    kind=EdgeType.DEPENDS,
                    required=True,
                    note="expanded from Claim.required_depends",
                )
            )
    edges = _dedupe_edges(expanded_edges)

    info = _analyse_claims(claims_by_id, evidence_by_id, edges, cutoff)
    status = _compute_statuses(claims_by_id, info)

    # Fact references -------------------------------------------------------
    fact_refs: list[dict[str, Any]] = []
    for ref_id in sorted(evidence_by_id):
        ev = evidence_by_id[ref_id]
        state, detail = _pit_state(ev, cutoff)
        fact_refs.append(
            {
                "ref_id": ev.ref_id,
                "source_id": ev.source_id,
                "source_family": ev.source_family,
                "disclosed_at": to_jsonable(ev.disclosed_at),
                "precision": ev.precision.value,
                "fact_kind": ev.fact_kind,
                "quoted_location": ev.quoted_location,
                "pit_state": state,
                "pit_detail": detail,
            }
        )

    # Graph nodes -----------------------------------------------------------
    nodes: list[dict[str, Any]] = []
    for claim_id in sorted(claims_by_id):
        claim = claims_by_id[claim_id]
        nodes.append(
            {
                "claim_id": claim.claim_id,
                "node_type": claim.node_type.value,
                "statement": claim.statement,
                "polarity": claim.polarity.value,
                "evidence_refs": list(claim.evidence_refs),
                "evidence_ref_count": len(claim.evidence_refs),
                "valid_evidence_ref_count": len(info[claim_id].valid_refs),
                "independent_support_families": info[claim_id].independent_families,
                "proposition": claim.proposition,
                "exposure": {key: claim.exposure[key] for key in sorted(claim.exposure)},
                "required_depends": list(info[claim_id].required_deps),
                "flags": sorted(info[claim_id].flags),
            }
        )

    edge_payload = [
        {
            "src": edge.src,
            "dst": edge.dst,
            "kind": edge.kind.value,
            "required": edge.required,
            "note": edge.note,
        }
        for edge in edges
    ]

    # Inference summaries ---------------------------------------------------
    inference_summaries: list[dict[str, Any]] = []
    for claim_id in sorted(claims_by_id):
        claim = claims_by_id[claim_id]
        if claim.node_type != NodeType.INFERENCE:
            continue
        entry = info[claim_id]
        strength = infer_causal_strength(claim, evidence_by_id, cutoff)
        inference_summaries.append(
            {
                "claim_id": claim.claim_id,
                "statement": claim.statement,
                "status": status[claim_id].value,
                "causal_strength": strength.value if strength else None,
                "required_depends": list(entry.required_deps),
                "independent_support_families": entry.independent_families,
                "denied_affirmative": (
                    claim.polarity != Polarity.OPEN and status[claim_id] in _DENIED_STATUSES
                ),
                "flags": sorted(entry.flags),
            }
        )

    # Critical gaps ---------------------------------------------------------
    critical_gaps: list[dict[str, Any]] = []
    for claim_id in sorted(claims_by_id):
        if status[claim_id] not in _GAP_STATUSES:
            continue
        claim = claims_by_id[claim_id]
        entry = info[claim_id]
        critical_gaps.append(
            {
                "claim_id": claim.claim_id,
                "node_type": claim.node_type.value,
                "statement": claim.statement,
                "status": status[claim_id].value,
                "severity": ("HARD" if status[claim_id] in _HARD_GAP_STATUSES else "SOFT"),
                "reason": _GAP_REASON[status[claim_id]],
                "flags": sorted(entry.flags),
            }
        )

    # Conflicts -------------------------------------------------------------
    conflict_payload: list[dict[str, Any]] = []
    strict_count = 0
    apparent_count = 0
    for conflict in sorted(graph.conflicts, key=lambda c: c.conflict_id):
        classification, differing = _classify_conflict(
            claims_by_id.get(conflict.claim_a),
            claims_by_id.get(conflict.claim_b),
        )
        if classification == ConflictType.STRICT_CONTRADICTION:
            strict_count += 1
        elif classification == ConflictType.APPARENT_CONTRADICTION_DIFFERENT_EXPOSURE:
            apparent_count += 1
        conflict_payload.append(
            {
                "conflict_id": conflict.conflict_id,
                "claim_a": conflict.claim_a,
                "claim_b": conflict.claim_b,
                "classification": classification.value,
                "differing_exposure_dimensions": list(differing),
                "note": conflict.note,
            }
        )

    # Alternatives ----------------------------------------------------------
    alternatives_payload = [
        {
            "alternative_id": alt.alternative_id,
            "explanation": alt.explanation,
            "linked_claim_ids": list(alt.linked_claim_ids),
            "status": alt.status,
            "distinguishing_evidence": list(alt.distinguishing_evidence),
            "coexist": True,
            "note": alt.note,
        }
        for alt in sorted(graph.alternatives, key=lambda a: a.alternative_id)
    ]

    # Evidence requests (ordinal VOI) --------------------------------------
    evidence_requests_payload = _rank_evidence_requests(graph.evidence_requests, claims_by_id)

    # Attribution candidates (ex-ante hints only) --------------------------
    attribution_candidates = [
        {
            "claim_id": gap["claim_id"],
            "status": gap["status"],
            "candidate_labels": list(_CANDIDATE_LABELS[status[gap["claim_id"]]]),
            "finalized": False,
            "note": (
                "Ex-ante candidate only. Formal attribution is owned by "
                "Learning and requires post-hoc evidence."
            ),
        }
        for gap in critical_gaps
        if status[gap["claim_id"]] in _CANDIDATE_LABELS
    ]

    # Metrics ---------------------------------------------------------------
    affirmative = [
        claim
        for claim in claims_by_id.values()
        if claim.node_type in {NodeType.FACT, NodeType.INFERENCE}
        and claim.polarity in {Polarity.AFFIRM, Polarity.DENY}
    ]
    unsupported = [
        claim
        for claim in affirmative
        if status[claim.claim_id] == ClaimStatus.UNSUPPORTED_ASSERTION
    ]
    unsupported_rate = len(unsupported) / len(affirmative) if affirmative else None

    facts = [claim for claim in claims_by_id.values() if claim.node_type == NodeType.FACT]
    covered_facts = [claim for claim in facts if bool(info[claim.claim_id].valid_refs)]
    fact_coverage = len(covered_facts) / len(facts) if facts else None

    flagged = {gap["claim_id"] for gap in critical_gaps}
    gap_recall: float | None = None
    gap_precision: float | None = None
    true_positives = 0
    false_negatives = 0
    false_positives = 0
    if graph.true_gaps is not None:
        true_gaps = set(graph.true_gaps)
        true_positives = len(flagged & true_gaps)
        false_negatives = len(true_gaps - flagged)
        false_positives = len(flagged - true_gaps)
        if true_gaps:
            gap_recall = true_positives / len(true_gaps)
        if flagged:
            gap_precision = true_positives / len(flagged)

    status_counts: dict[str, int] = {}
    for claim_status in status.values():
        status_counts[claim_status.value] = status_counts.get(claim_status.value, 0) + 1

    metrics = {
        "unsupported_assertion_rate": unsupported_rate,
        "unsupported_assertions": len(unsupported),
        "affirmative_assertions": len(affirmative),
        "fact_coverage": fact_coverage,
        "facts_total": len(facts),
        "facts_supported": len(covered_facts),
        "gap_recall": gap_recall,
        "gap_precision": gap_precision,
        "gap_true_positives": true_positives,
        "gap_false_negatives": false_negatives,
        "gap_false_positives": false_positives,
        "true_gaps_provided": graph.true_gaps is not None,
        "pit_violation_count": status_counts.get("PIT_VIOLATION", 0),
        "pit_blocked_count": status_counts.get("PIT_BLOCKED", 0),
        "circular_support_count": status_counts.get("CIRCULAR_SUPPORT", 0),
        "conditional_count": status_counts.get("CONDITIONAL", 0),
        "insufficient_count": status_counts.get("INSUFFICIENT", 0),
        "attacked_count": status_counts.get("ATTACKED", 0),
        "unsupported_assertion_count": status_counts.get("UNSUPPORTED_ASSERTION", 0),
        "strict_contradiction_count": strict_count,
        "apparent_contradiction_count": apparent_count,
    }

    denied = [
        claim_id
        for claim_id, claim in claims_by_id.items()
        if claim.node_type == NodeType.INFERENCE
        and claim.polarity != Polarity.OPEN
        and status[claim_id] in _DENIED_STATUSES
    ]

    payload: dict[str, Any] = {
        "schema": "idea.argument-audit@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "cutoff": to_jsonable(cutoff),
        "graph": {
            "nodes": nodes,
            "edges": edge_payload,
            "node_count": len(nodes),
            "edge_count": len(edge_payload),
            "formal_proof": False,
            "graph_claim": "ARGUMENT_MAP_NOT_A_DAG_PROOF",
            "cycle_components": [
                {
                    "claim_ids": sorted(component),
                    "anchored": any(info[node].valid_refs for node in component),
                }
                for component in _strongly_connected_components(
                    sorted(claims_by_id),
                    {
                        cid: sorted(
                            {
                                edge.dst
                                for edge in edges
                                if edge.kind in _SUPPORT_LIKE
                                and edge.src == cid
                                and edge.dst in claims_by_id
                            }
                        )
                        for cid in claims_by_id
                    },
                )
                if len(component) > 1
                or any(
                    edge.kind in _SUPPORT_LIKE and edge.src == node and edge.dst == node
                    for node in component
                    for edge in edges
                )
            ],
        },
        "fact_refs": fact_refs,
        "inference_summaries": inference_summaries,
        "alternatives": alternatives_payload,
        "selected_alternative": None,
        "alternative_selection_note": (
            "Competing explanations may coexist; the engine does not choose one."
        ),
        "critical_gaps": critical_gaps,
        "statuses": {claim_id: status[claim_id].value for claim_id in sorted(claims_by_id)},
        "denied_affirmative_conclusions": sorted(denied),
        "attribution_candidates": attribution_candidates,
        "conflicts": conflict_payload,
        "evidence_requests": evidence_requests_payload,
        "metrics": metrics,
        "notes": [
            "Deterministic audit: no network, no database, no wall clock.",
            "The graph is an argument map, not a formal DAG proof; "
            "circular support is not new evidence.",
            "Evidence disclosed after cutoff is rejected; same-day DATE precision is PIT_BLOCKED.",
            "Same-family repetitions are not independent support.",
            "Attribution candidates are ex-ante hints only; "
            "formal attribution requires post-hoc evidence and the Learning owner.",
            "investment_value=UNKNOWN; this document is not a trading instruction.",
        ],
    }

    return ArgumentAudit(
        payload=payload,
        cutoff_value=cutoff,
        evidence_ref_ids=frozenset(evidence_by_id),
    )


def audit_graph(graph: ArgumentGraph, cutoff: datetime | date) -> ArgumentAudit:
    """Audit a pre-built :class:`ArgumentGraph`."""

    return _build_audit(graph, cutoff)


def audit_argument(
    claims: Sequence[Claim],
    evidence_refs: Sequence[EvidenceRef],
    cutoff: datetime | date,
    *,
    edges: Sequence[Edge] = (),
    alternatives: Sequence[Alternative] = (),
    conflicts: Sequence[Conflict] = (),
    evidence_requests: Sequence[EvidenceRequest] = (),
    true_gaps: Iterable[str] | None = None,
) -> ArgumentAudit:
    """Audit an argument graph at ``cutoff``.

    This is the ``009-spec@0.1`` prototype signature.  The first three
    positional arguments are the argument claims, the evidence registry and
    the analysis cutoff.  Optional graph structure is keyword-only so the
    minimal call stays exactly ``audit_argument(claims, evidence_refs, cutoff)``.
    """

    graph = ArgumentGraph(
        claims=tuple(claims),
        evidence=tuple(evidence_refs),
        edges=tuple(edges),
        alternatives=tuple(alternatives),
        conflicts=tuple(conflicts),
        evidence_requests=tuple(evidence_requests),
        true_gaps=None if true_gaps is None else tuple(true_gaps),
    )
    return _build_audit(graph, cutoff)


# ---------------------------------------------------------------------------
# Post-hoc attribution (strictly separated from the ex-ante audit)
# ---------------------------------------------------------------------------


def _strictly_after_cutoff(disclosed_at: datetime | date, cutoff: datetime | date) -> bool:
    probe = EvidenceRef(
        ref_id="__probe__",
        source_id="__probe__",
        disclosed_at=disclosed_at,
        precision=(Precision.DATE if not isinstance(disclosed_at, datetime) else Precision.SECOND),
    )
    return _pit_state(probe, cutoff)[0] == PIT_VIOLATION


def attribute_outcome(
    audit: ArgumentAudit,
    *,
    case_id: str,
    outcome: str,
    ex_post_evidence: Sequence[PostHocEvidence],
    labels: Sequence[AttributionLabel | str],
    rationale: str = "",
) -> AttributionReport:
    """Attribute an outcome using evidence that was unavailable ex ante.

    The function is deliberately separate from :func:`audit_argument`.  It
    rejects evidence that is not strictly after the audit cutoff or that was
    already present in the ex-ante evidence registry.  It never converts
    ``outcome`` correctness into a judgement about ex-ante logic.
    """

    coerced: list[AttributionLabel] = []
    for label in labels:
        coerced.append(_coerce_enum(label, AttributionLabel))
    if not coerced:
        coerced = [AttributionLabel.UNKNOWN]

    rejected: list[str] = []
    for item in ex_post_evidence:
        if item.ref_id in audit.evidence_ref_ids:
            rejected.append(item.ref_id)
            continue
        if not _strictly_after_cutoff(item.disclosed_at, audit.cutoff):
            rejected.append(item.ref_id)

    if rejected:
        return AttributionReport(
            case_id=case_id,
            outcome=outcome,
            labels=(),
            isolation_ok=False,
            rejected_refs=tuple(sorted(set(rejected))),
            logic_assessment="NOT_EVALUATED_ISOLATION_FAILED",
            rationale=rationale,
            notes=(
                "Attribution rejected: ex-post evidence must be strictly after "
                "the audit cutoff and must not overlap the ex-ante evidence set.",
                "No ex-ante conclusion was modified.",
            ),
        )

    return AttributionReport(
        case_id=case_id,
        outcome=outcome,
        labels=tuple(coerced),
        isolation_ok=True,
        rejected_refs=(),
        logic_assessment="NOT_INFERRED_FROM_OUTCOME",
        rationale=rationale,
        notes=(
            "Multiple causes may coexist; labels are not mutually exclusive.",
            "A correct outcome does not prove ex-ante logic sufficiency.",
            "A wrong outcome does not prove ex-ante logic error.",
        ),
    )
