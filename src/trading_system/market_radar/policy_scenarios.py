"""IDEA-010 deterministic policy-scenario engine (PROPOSED).

Scope
-----
Pure, deterministic implementation of the IDEA-010 minimal prototype defined
by ``10-IDEA-010-政治经济情景.md`` (``010-spec@0.1``),
``13-统一指标及数据字典.md`` (``idea.dictionary@0.2``),
``14-工程对接契约与适配方案.md`` (``idea.integration-design@0.1``),
``16-研究验收标准.md`` (``idea.validation-protocol@0.1``) and the
``idea.policy-scenarios@0.1`` candidate schema.

The engine performs **no I/O, no network access, no database access and reads
no wall clock**.  It turns declared actor constraints, official policy
versions and company exposures into a candidate ``idea.policy-scenarios@0.1``
document.  It is not a political predictor, not a legal interpreter, and not a
trading signal.

Hard boundaries implemented
---------------------------
* ``policy_state`` is a closed enum: ``PROPOSED / SUBMITTED / UNDER_REVIEW /
  PASSED / EFFECTIVE / IMPLEMENTED / BLOCKED / WITHDRAWN / UNKNOWN``
  (提议/已提交/审议/通过/生效/执行/受阻/撤回/未知).  Every usable version
  must carry an official-artifact reference with a locator.  A missing
  reference invalidates the version; it is never silently accepted.
* Jurisdiction process is **not** assumed to be uniform.  Transitions are
  validated only against an explicitly supplied :class:`JurisdictionProcess`.
  Without one, ``transition_validation`` is ``UNKNOWN`` and a flag is raised.
* Three clocks are kept separate: ``announced_at``, ``effective_at`` and
  ``implemented_at``.  A clock after ``cutoff`` is ``NOT_YET_OBSERVED``; it is
  never backfilled into the old cutoff.  A same-day ``DATE``-precision clock
  is ambiguous and returns ``None`` (never midnight).
* A version whose official reference was published after ``cutoff`` is
  ``PIT_VIOLATION`` and is excluded.  A vote or judicial result published
  after ``cutoff`` can only appear in a *new* version; it never raises the
  state observed at the old cutoff.
* Execution gates use exactly four assessments: ``VERIFIED_POWER``,
  ``NEEDS_NEGOTIATION_OR_APPROPRIATION``, ``JUDICIAL_UNCERTAIN`` and
  ``INSUFFICIENT`` (已证实权力/需协商或拨款/司法等不确定/不足).
  A required authority gate with no PIT-valid authority evidence is
  downgraded to ``INSUFFICIENT``.  A missing gate table, a missing authority
  gate, or a missing timing clock vetoes any "必然实施" (inevitable
  implementation) assertion.  The engine never certifies inevitability.
* ``exposure_share = affected_amount / total_amount``.  A currency or period
  mismatch returns ``None`` with an explicit reason, never a guessed ratio.
* ``delta_profit = exposed_volume * delta_unit_margin - compliance_cost``.
  When no *valid* exposure exists (missing share, PIT-blocked source,
  currency/period mismatch) the engine refuses to output a company profit
  number, even if the three arithmetic inputs are present.
* Uncalibrated branch weights and EPU-style uncertainty indices are recorded
  as inputs but are **never** converted into implementation probabilities or
  economic directions.  ``probability`` is always ``None`` with status
  ``UNCALIBRATED``.
* Party labels are recorded on actors but are never used to predict economic
  results.  Economic claims whose only basis is a party label, an EPU index
  or an uncalibrated weight are rejected with explicit reasons.
* Output is strictly ``idea.policy-scenarios@0.1`` with ``status=PROPOSED``,
  ``authority=False`` and ``investment_value=UNKNOWN``.

Numeric policy
--------------
Financial amounts use :class:`decimal.Decimal`; ``float`` and ``bool`` are
rejected for money fields so binary floating point cannot silently enter a
financial calculation.  ``None`` means undefined/unknown and is never
silently converted to ``0``.  JSON serialisation renders ``Decimal`` as a
string to preserve precision.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum, StrEnum
from typing import Any, cast

__all__ = [
    "ActorConstraint",
    "ClaimBasis",
    "Direction",
    "EconomicClaim",
    "ExecutionGate",
    "Exposure",
    "GateAssessment",
    "GateType",
    "ImplementationAssessment",
    "JurisdictionProcess",
    "OfficialRef",
    "PolicyScenarioSet",
    "PolicyState",
    "PolicyVersion",
    "Precision",
    "build_policy_scenarios",
    "to_jsonable",
]


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class PolicyState(StrEnum):
    """Closed policy-state machine (``010-spec@0.1`` §5).

    Chinese gloss: 提议 / 已提交 / 审议 / 通过 / 生效 / 执行 / 受阻 / 撤回 /
    未知.  The enum is closed; an unknown literal is a ``ValueError``.
    """

    PROPOSED = "PROPOSED"
    SUBMITTED = "SUBMITTED"
    UNDER_REVIEW = "UNDER_REVIEW"
    PASSED = "PASSED"
    EFFECTIVE = "EFFECTIVE"
    IMPLEMENTED = "IMPLEMENTED"
    BLOCKED = "BLOCKED"
    WITHDRAWN = "WITHDRAWN"
    UNKNOWN = "UNKNOWN"


class GateType(StrEnum):
    AUTHORITY = "AUTHORITY"
    BUDGET_APPROPRIATION = "BUDGET_APPROPRIATION"
    NEGOTIATION = "NEGOTIATION"
    JUDICIAL = "JUDICIAL"
    PROCEDURAL = "PROCEDURAL"
    TIMING = "TIMING"
    OTHER = "OTHER"


class GateAssessment(StrEnum):
    """Four-level execution-gate assessment (``010-spec@0.1`` §6)."""

    VERIFIED_POWER = "VERIFIED_POWER"
    NEEDS_NEGOTIATION_OR_APPROPRIATION = "NEEDS_NEGOTIATION_OR_APPROPRIATION"
    JUDICIAL_UNCERTAIN = "JUDICIAL_UNCERTAIN"
    INSUFFICIENT = "INSUFFICIENT"


class ImplementationAssessment(StrEnum):
    IMPLEMENTATION_OBSERVED = "IMPLEMENTATION_OBSERVED"
    NOT_YET_OBSERVED = "NOT_YET_OBSERVED"
    IMPLEMENTATION_CONDITIONAL = "IMPLEMENTATION_CONDITIONAL"
    IMPLEMENTATION_DENIED = "IMPLEMENTATION_DENIED"
    UNKNOWN = "UNKNOWN"


class Direction(StrEnum):
    POSITIVE = "POSITIVE"
    NEGATIVE = "NEGATIVE"
    MIXED = "MIXED"
    NEUTRAL = "NEUTRAL"
    UNKNOWN = "UNKNOWN"


class ClaimBasis(StrEnum):
    """Declared basis of an economic claim.

    ``PARTY_LABEL``, ``EPU_INDEX`` and ``UNCALIBRATED_WEIGHT`` are recorded so
    the engine can explicitly reject them; they are never predictive inputs.
    """

    AUTHORITY_GATES = "AUTHORITY_GATES"
    EXPOSURE = "EXPOSURE"
    PARTY_LABEL = "PARTY_LABEL"
    EPU_INDEX = "EPU_INDEX"
    UNCALIBRATED_WEIGHT = "UNCALIBRATED_WEIGHT"
    OTHER = "OTHER"


class Precision(StrEnum):
    """Time precision; ``DATE`` never silently becomes midnight."""

    SECOND = "SECOND"
    MINUTE = "MINUTE"
    HOUR = "HOUR"
    DATE = "DATE"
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


def _dedupe(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _as_decimal(value: Any, field_name: str) -> Decimal | None:
    """Coerce a money/volume value to ``Decimal``; reject ``float``/``bool``."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name}: bool is not a valid numeric value")
    if isinstance(value, float):
        raise ValueError(
            f"{field_name}: float is not allowed for financial values; "
            "pass Decimal, int or a decimal string"
        )
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        return Decimal(value)
    raise TypeError(f"{field_name}: unsupported numeric type {type(value)!r}")


def _naive(value: datetime | date) -> datetime | date:
    """Normalise an aware datetime to naive UTC for deterministic comparison."""

    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _date_of(value: datetime | date) -> date:
    return value.date() if isinstance(value, datetime) else value


def _sort_key(value: datetime | date) -> datetime:
    value = _naive(value)
    if isinstance(value, datetime):
        return value
    return datetime.combine(value, time.min)


def _days_between(start: datetime | date | None, end: datetime | date | None) -> int | None:
    if start is None or end is None:
        return None
    return (_date_of(_naive(end)) - _date_of(_naive(start))).days


def to_jsonable(value: Any) -> Any:
    """Return a JSON-safe copy without inventing numeric defaults."""

    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return [to_jsonable(v) for v in sorted(value, key=str)]
    return value


# ---------------------------------------------------------------------------
# Point-in-time helpers
# ---------------------------------------------------------------------------

PIT_OK = "OK"
PIT_VIOLATION = "PIT_VIOLATION"
PIT_BLOCKED = "PIT_BLOCKED"
PIT_UNKNOWN = "PIT_UNKNOWN"


def _pit_state(
    value: datetime | date | None,
    precision: Precision,
    cutoff: datetime | date,
) -> tuple[str, str]:
    """Return ``(state, detail)`` for a published/available timestamp.

    * Missing value -> ``PIT_UNKNOWN``.
    * Calendar date after cutoff -> ``PIT_VIOLATION``.
    * Calendar date before cutoff -> ``OK``.
    * Same calendar day:
        - ``DATE`` precision (or a date-only value) -> ``PIT_BLOCKED``;
        - a date-only cutoff with time-bearing evidence -> ``PIT_BLOCKED``;
        - otherwise compare the two datetimes.
    """

    if value is None:
        return (PIT_UNKNOWN, "TIMESTAMP_MISSING")

    value = _naive(value)
    cutoff_n = _naive(cutoff)
    date_only = precision == Precision.DATE or not isinstance(value, datetime)
    value_date = _date_of(value)

    if isinstance(cutoff_n, datetime):
        cutoff_date = cutoff_n.date()
        cutoff_dt: datetime | None = cutoff_n
    else:
        cutoff_date = cutoff_n
        cutoff_dt = None

    if value_date > cutoff_date:
        return (PIT_VIOLATION, "AFTER_CUTOFF")
    if value_date < cutoff_date:
        return (PIT_OK, "BEFORE_CUTOFF")

    if date_only or cutoff_dt is None:
        return (PIT_BLOCKED, "SAME_DAY_PRECISION_AMBIGUOUS")
    if value > cutoff_dt:
        return (PIT_VIOLATION, "AFTER_CUTOFF_TIME")
    return (PIT_OK, "BEFORE_CUTOFF_TIME")


def _observed_at_or_before(
    value: datetime | date | None,
    precision: Precision,
    cutoff: datetime | date,
) -> bool | None:
    """Has this clock time passed by ``cutoff``?

    ``True`` = observed on/before cutoff, ``False`` = still in the future,
    ``None`` = missing or same-day ``DATE`` ambiguity.  Never returns a guess.
    """

    state, _ = _pit_state(value, precision, cutoff)
    if state == PIT_OK:
        return True
    if state == PIT_VIOLATION:
        return False
    return None


# ---------------------------------------------------------------------------
# Input models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OfficialRef:
    """An official-artifact reference (law text, bill version, vote record...).

    ``locator`` and ``source_id`` are mandatory.  ``sha256`` is optional but an
    empty digest is reported as ``REPRODUCTION_LIMITED``; a URL alone is not a
    byte version.
    """

    ref_id: str
    source_id: str
    locator: str
    published_at: datetime | date | None = None
    precision: Precision = Precision.DATE
    sha256: str = ""
    source_version: str = ""

    def __post_init__(self) -> None:
        if not self.ref_id:
            raise ValueError("OfficialRef.ref_id must be non-empty")
        if not self.source_id:
            raise ValueError("OfficialRef.source_id must be non-empty")
        if not self.locator:
            raise ValueError("OfficialRef.locator must be non-empty")
        object.__setattr__(self, "precision", _coerce_enum(self.precision, Precision))


@dataclass(frozen=True)
class ActorConstraint:
    """A political/administrative actor and its *evidenced* constraints.

    ``party_label`` is recorded for traceability only and is never used by the
    engine to predict an economic outcome.
    """

    actor_id: str
    name: str
    jurisdiction: str
    party_label: str = ""
    authority_domains: tuple[str, ...] = ()
    authority_evidence: tuple[OfficialRef, ...] = ()
    veto_power: bool = False
    budget_control: bool = False
    judicial_role: bool = False
    constraints: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if not self.actor_id:
            raise ValueError("ActorConstraint.actor_id must be non-empty")
        if not self.name:
            raise ValueError("ActorConstraint.name must be non-empty")
        object.__setattr__(self, "authority_domains", _dedupe(self.authority_domains))
        object.__setattr__(self, "authority_evidence", tuple(self.authority_evidence))
        object.__setattr__(self, "constraints", _dedupe(self.constraints))


@dataclass(frozen=True)
class ExecutionGate:
    """One execution gate attached to a policy version."""

    gate_id: str
    gate_type: GateType
    assessment: GateAssessment
    required: bool = True
    policy_domain: str = ""
    actor_refs: tuple[str, ...] = ()
    evidence: tuple[OfficialRef, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if not self.gate_id:
            raise ValueError("ExecutionGate.gate_id must be non-empty")
        object.__setattr__(self, "gate_type", _coerce_enum(self.gate_type, GateType))
        object.__setattr__(self, "assessment", _coerce_enum(self.assessment, GateAssessment))
        object.__setattr__(self, "actor_refs", _dedupe(self.actor_refs))
        object.__setattr__(self, "evidence", tuple(self.evidence))


@dataclass(frozen=True)
class EconomicClaim:
    """A declared economic-direction claim and its basis.

    The engine rejects claims based on ``PARTY_LABEL``, ``EPU_INDEX`` or
    ``UNCALIBRATED_WEIGHT``.  It never turns those inputs into a direction or
    a probability.
    """

    claim_id: str
    statement: str
    direction: Direction
    basis: ClaimBasis
    refs: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if not self.claim_id:
            raise ValueError("EconomicClaim.claim_id must be non-empty")
        if not self.statement:
            raise ValueError("EconomicClaim.statement must be non-empty")
        object.__setattr__(self, "direction", _coerce_enum(self.direction, Direction))
        object.__setattr__(self, "basis", _coerce_enum(self.basis, ClaimBasis))
        object.__setattr__(self, "refs", _dedupe(self.refs))


@dataclass(frozen=True)
class PolicyVersion:
    """One official version of a policy, with its three clocks and gates."""

    version_id: str
    policy_id: str
    jurisdiction: str
    policy_domain: str
    state: PolicyState
    official_ref: OfficialRef | None
    announced_at: datetime | date | None = None
    announced_precision: Precision = Precision.DATE
    effective_at: datetime | date | None = None
    effective_precision: Precision = Precision.DATE
    implemented_at: datetime | date | None = None
    implemented_precision: Precision = Precision.DATE
    gates: tuple[ExecutionGate, ...] = ()
    previous_version_id: str | None = None
    branch_weight: Decimal | None = None
    epu_index: Decimal | None = None
    asserted_inevitable: bool = False
    economic_claims: tuple[EconomicClaim, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if not self.version_id:
            raise ValueError("PolicyVersion.version_id must be non-empty")
        if not self.policy_id:
            raise ValueError("PolicyVersion.policy_id must be non-empty")
        if not self.jurisdiction:
            raise ValueError("PolicyVersion.jurisdiction must be non-empty")
        object.__setattr__(self, "state", _coerce_enum(self.state, PolicyState))
        object.__setattr__(
            self,
            "announced_precision",
            _coerce_enum(self.announced_precision, Precision),
        )
        object.__setattr__(
            self,
            "effective_precision",
            _coerce_enum(self.effective_precision, Precision),
        )
        object.__setattr__(
            self,
            "implemented_precision",
            _coerce_enum(self.implemented_precision, Precision),
        )
        object.__setattr__(self, "gates", tuple(self.gates))
        object.__setattr__(self, "economic_claims", tuple(self.economic_claims))
        gate_ids = [gate.gate_id for gate in self.gates]
        if len(gate_ids) != len(set(gate_ids)):
            raise ValueError(f"PolicyVersion {self.version_id!r}: duplicate gate_id")
        claim_ids = [claim.claim_id for claim in self.economic_claims]
        if len(claim_ids) != len(set(claim_ids)):
            raise ValueError(f"PolicyVersion {self.version_id!r}: duplicate claim_id")
        object.__setattr__(
            self,
            "branch_weight",
            _as_decimal(self.branch_weight, "PolicyVersion.branch_weight"),
        )
        object.__setattr__(
            self,
            "epu_index",
            _as_decimal(self.epu_index, "PolicyVersion.epu_index"),
        )


@dataclass(frozen=True)
class Exposure:
    """A company/entity exposure to one policy.

    The exposure share and the conditional profit are computed independently.
    A profit number is only emitted when a *valid* exposure share exists.
    """

    exposure_id: str
    entity_ref: str
    policy_id: str
    affected_amount: Decimal | None = None
    total_amount: Decimal | None = None
    currency: str = ""
    total_currency: str = ""
    period: str = ""
    total_period: str = ""
    exposed_volume: Decimal | None = None
    volume_unit: str = ""
    delta_unit_margin: Decimal | None = None
    margin_currency: str = ""
    margin_period: str = ""
    compliance_cost: Decimal | None = None
    cost_currency: str = ""
    cost_period: str = ""
    source_ref: OfficialRef | None = None
    note: str = ""

    def __post_init__(self) -> None:
        if not self.exposure_id:
            raise ValueError("Exposure.exposure_id must be non-empty")
        if not self.entity_ref:
            raise ValueError("Exposure.entity_ref must be non-empty")
        if not self.policy_id:
            raise ValueError("Exposure.policy_id must be non-empty")
        for name in (
            "affected_amount",
            "total_amount",
            "exposed_volume",
            "delta_unit_margin",
            "compliance_cost",
        ):
            object.__setattr__(self, name, _as_decimal(getattr(self, name), f"Exposure.{name}"))


@dataclass(frozen=True)
class JurisdictionProcess:
    """An explicitly declared jurisdiction-specific transition table.

    The engine does **not** assume this table for other jurisdictions and does
    not fall back to a global canonical flow.
    """

    jurisdiction: str
    allowed_transitions: Mapping[PolicyState, frozenset[PolicyState]]
    process_ref: OfficialRef | None = None
    note: str = ""

    def __post_init__(self) -> None:
        if not self.jurisdiction:
            raise ValueError("JurisdictionProcess.jurisdiction must be non-empty")
        coerced: dict[PolicyState, frozenset[PolicyState]] = {}
        for key, values in self.allowed_transitions.items():
            state = _coerce_enum(key, PolicyState)
            coerced[state] = frozenset(_coerce_enum(value, PolicyState) for value in values)
        object.__setattr__(self, "allowed_transitions", coerced)


# ---------------------------------------------------------------------------
# Output model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PolicyScenarioSet:
    """A JSON-safe candidate ``idea.policy-scenarios@0.1`` document."""

    payload: Mapping[str, Any]
    cutoff_value: datetime | date

    @property
    def cutoff(self) -> datetime | date:
        return self.cutoff_value

    @property
    def policies(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(self.payload["policies"])

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], to_jsonable(dict(self.payload)))


# ---------------------------------------------------------------------------
# Gate evaluation
# ---------------------------------------------------------------------------


def _authority_evidenced(
    gate: ExecutionGate,
    actors_by_id: Mapping[str, ActorConstraint],
    cutoff: datetime | date,
) -> bool:
    """Is there PIT-valid evidence that some referenced actor holds authority?"""

    domain = gate.policy_domain
    for actor_id in gate.actor_refs:
        actor = actors_by_id.get(actor_id)
        if actor is None:
            continue
        if domain and domain not in actor.authority_domains:
            continue
        for ref in actor.authority_evidence:
            state, _ = _pit_state(ref.published_at, ref.precision, cutoff)
            if state == PIT_OK:
                return True
    for ref in gate.evidence:
        state, _ = _pit_state(ref.published_at, ref.precision, cutoff)
        if state == PIT_OK:
            return True
    return False


def _gate_evidence_states(gate: ExecutionGate, cutoff: datetime | date) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for ref in gate.evidence:
        state, detail = _pit_state(ref.published_at, ref.precision, cutoff)
        rows.append(
            {
                "ref_id": ref.ref_id,
                "source_id": ref.source_id,
                "locator": ref.locator,
                "published_at": to_jsonable(ref.published_at),
                "precision": ref.precision.value,
                "pit_state": state,
                "pit_detail": detail,
                "sha256": ref.sha256,
                "reproduction": ("BYTE_REFERENCE" if ref.sha256 else "REPRODUCTION_LIMITED"),
            }
        )
    return rows


def _effective_gate_assessment(
    gate: ExecutionGate,
    actors_by_id: Mapping[str, ActorConstraint],
    cutoff: datetime | date,
) -> tuple[GateAssessment, list[str]]:
    flags: list[str] = []
    states = [_pit_state(ref.published_at, ref.precision, cutoff)[0] for ref in gate.evidence]
    if any(state in {PIT_VIOLATION, PIT_BLOCKED} for state in states):
        flags.append("GATE_EVIDENCE_NOT_AVAILABLE_AT_CUTOFF")
        return (GateAssessment.INSUFFICIENT, flags)

    assessment = gate.assessment
    evidence_ok = any(state == PIT_OK for state in states)

    if gate.gate_type == GateType.AUTHORITY:
        if assessment == GateAssessment.VERIFIED_POWER and not _authority_evidenced(
            gate, actors_by_id, cutoff
        ):
            flags.append("AUTHORITY_NOT_EVIDENCED")
            assessment = GateAssessment.INSUFFICIENT
    elif assessment == GateAssessment.VERIFIED_POWER and not evidence_ok:
        flags.append("GATE_VERIFIED_WITHOUT_EVIDENCE")
        assessment = GateAssessment.INSUFFICIENT

    return (assessment, flags)


# ---------------------------------------------------------------------------
# Exposure arithmetic
# ---------------------------------------------------------------------------


def _exposure_share(exposure: Exposure) -> tuple[Decimal | None, str]:
    if exposure.affected_amount is None or exposure.total_amount is None:
        return (None, "MISSING_AMOUNT")
    if not exposure.currency or not exposure.total_currency:
        return (None, "CURRENCY_UNKNOWN")
    if exposure.currency != exposure.total_currency:
        return (None, "CURRENCY_MISMATCH")
    if not exposure.period or not exposure.total_period:
        return (None, "PERIOD_UNKNOWN")
    if exposure.period != exposure.total_period:
        return (None, "PERIOD_MISMATCH")
    if exposure.total_amount <= 0:
        return (None, "NON_POSITIVE_DENOMINATOR")
    return (exposure.affected_amount / exposure.total_amount, "COMPUTED")


def _delta_profit(exposure: Exposure, share: Decimal | None) -> tuple[Decimal | None, str]:
    # A valid exposure is a precondition: no share means no company profit.
    if share is None:
        return (None, "NO_VALID_EXPOSURE")
    if share <= 0:
        return (None, "NO_VALID_EXPOSURE")

    if (
        exposure.exposed_volume is None
        or exposure.delta_unit_margin is None
        or exposure.compliance_cost is None
    ):
        return (None, "MISSING_PROFIT_INPUT")

    if not exposure.margin_currency or not exposure.cost_currency:
        return (None, "PROFIT_CURRENCY_UNKNOWN")
    if exposure.margin_currency != exposure.cost_currency:
        return (None, "PROFIT_CURRENCY_MISMATCH")
    if not exposure.margin_period or not exposure.cost_period:
        return (None, "PROFIT_PERIOD_UNKNOWN")
    if exposure.margin_period != exposure.cost_period:
        return (None, "PROFIT_PERIOD_MISMATCH")
    if exposure.margin_period != exposure.period:
        return (None, "PROFIT_PERIOD_MISMATCH")

    value = exposure.exposed_volume * exposure.delta_unit_margin - exposure.compliance_cost
    return (value, "COMPUTED")


def _exposure_row(exposure: Exposure, cutoff: datetime | date) -> dict[str, Any]:
    share, share_reason = _exposure_share(exposure)

    source_state = PIT_UNKNOWN
    source_detail = "SOURCE_REF_MISSING"
    if exposure.source_ref is not None:
        source_state, source_detail = _pit_state(
            exposure.source_ref.published_at,
            exposure.source_ref.precision,
            cutoff,
        )

    if source_state != PIT_OK:
        share = None
        share_reason = f"EXPOSURE_PIT_BLOCKED:{source_detail}"

    profit, profit_reason = _delta_profit(exposure, share)

    flags: list[str] = []
    if exposure.source_ref is None:
        flags.append("EXPOSURE_SOURCE_MISSING")
    elif source_state != PIT_OK:
        flags.append("EXPOSURE_NOT_AVAILABLE_AT_CUTOFF")
    if (
        share is not None
        and exposure.affected_amount is not None
        and exposure.total_amount is not None
        and exposure.affected_amount > exposure.total_amount
    ):
        flags.append("AFFECTED_EXCEEDS_TOTAL")
    if exposure.affected_amount is not None and exposure.affected_amount < 0:
        flags.append("NEGATIVE_AFFECTED_AMOUNT")

    return {
        "exposure_id": exposure.exposure_id,
        "entity_ref": exposure.entity_ref,
        "policy_id": exposure.policy_id,
        "exposure_share": share,
        "exposure_share_reason": share_reason,
        "affected_amount": exposure.affected_amount,
        "total_amount": exposure.total_amount,
        "currency": exposure.currency,
        "period": exposure.period,
        "exposed_volume": exposure.exposed_volume,
        "volume_unit": exposure.volume_unit,
        "delta_unit_margin": exposure.delta_unit_margin,
        "margin_currency": exposure.margin_currency,
        "margin_period": exposure.margin_period,
        "compliance_cost": exposure.compliance_cost,
        "cost_currency": exposure.cost_currency,
        "cost_period": exposure.cost_period,
        "delta_profit": profit,
        "delta_profit_reason": profit_reason,
        "delta_profit_unit": (
            f"{exposure.margin_currency}/{exposure.margin_period}"
            if exposure.margin_currency and exposure.margin_period
            else "UNKNOWN"
        ),
        "source_ref": (
            {
                "ref_id": exposure.source_ref.ref_id,
                "source_id": exposure.source_ref.source_id,
                "locator": exposure.source_ref.locator,
                "published_at": to_jsonable(exposure.source_ref.published_at),
                "precision": exposure.source_ref.precision.value,
                "sha256": exposure.source_ref.sha256,
            }
            if exposure.source_ref is not None
            else None
        ),
        "source_pit_state": source_state,
        "source_pit_detail": source_detail,
        "flags": flags,
        "assumptions": [
            "delta_profit = exposed_volume * delta_unit_margin - compliance_cost",
            "linear propagation is an assumption, not a guarantee",
            "no probability is attached to this conditional impact",
        ],
    }


# ---------------------------------------------------------------------------
# Economic claims
# ---------------------------------------------------------------------------


_REJECTED_BASES: dict[ClaimBasis, str] = {
    ClaimBasis.PARTY_LABEL: "PARTY_LABEL_NOT_A_PREDICTOR",
    ClaimBasis.EPU_INDEX: "EPU_NOT_A_DIRECTION_OR_PROBABILITY",
    ClaimBasis.UNCALIBRATED_WEIGHT: ("UNCALIBRATED_WEIGHT_NOT_A_PROBABILITY"),
}


def _evaluate_economic_claims(
    claims: Sequence[EconomicClaim],
    assessment: ImplementationAssessment,
    exposure_ids: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for claim in claims:
        if claim.basis in _REJECTED_BASES:
            rejected.append(
                {
                    "claim_id": claim.claim_id,
                    "statement": claim.statement,
                    "declared_direction": claim.direction.value,
                    "basis": claim.basis.value,
                    "reason": _REJECTED_BASES[claim.basis],
                    "effective_direction": None,
                    "used_as_probability": False,
                }
            )
            continue

        effective_direction = claim.direction
        flags: list[str] = []
        if claim.basis == ClaimBasis.AUTHORITY_GATES:
            if assessment in {
                ImplementationAssessment.IMPLEMENTATION_DENIED,
                ImplementationAssessment.UNKNOWN,
            }:
                effective_direction = Direction.UNKNOWN
                flags.append("GATE_CONDITION_NOT_MET")
        elif claim.basis == ClaimBasis.EXPOSURE:
            if not (set(claim.refs) & exposure_ids):
                effective_direction = Direction.UNKNOWN
                flags.append("NO_MATCHING_EXPOSURE")
        elif claim.basis == ClaimBasis.OTHER:
            flags.append("BASIS_UNCLASSIFIED")

        accepted.append(
            {
                "claim_id": claim.claim_id,
                "statement": claim.statement,
                "declared_direction": claim.direction.value,
                "basis": claim.basis.value,
                "refs": list(claim.refs),
                "effective_direction": effective_direction.value,
                "probability": None,
                "probability_status": "UNCALIBRATED",
                "flags": flags,
            }
        )

    return (accepted, rejected)


# ---------------------------------------------------------------------------
# State machine / clocks
# ---------------------------------------------------------------------------

_TRANSITION_TERMINAL = {PolicyState.WITHDRAWN, PolicyState.BLOCKED, PolicyState.UNKNOWN}


def _state_at_cutoff(
    declared: PolicyState,
    effective_observed: bool | None,
    implemented_observed: bool | None,
) -> PolicyState:
    """Conservative rollup from the declared state and the two clocks.

    The rollup never *advances* a state based on a future clock.  A declared
    ``IMPLEMENTED`` whose implementation clock is not observed falls back to
    ``EFFECTIVE`` or ``PASSED``; it is never reported as implemented.
    """

    if declared in _TRANSITION_TERMINAL:
        return declared
    if declared == PolicyState.IMPLEMENTED:
        if implemented_observed is True:
            return PolicyState.IMPLEMENTED
        if effective_observed is True:
            return PolicyState.EFFECTIVE
        return PolicyState.PASSED
    if declared == PolicyState.EFFECTIVE:
        if effective_observed is True:
            return PolicyState.EFFECTIVE
        return PolicyState.PASSED
    return declared


def _transition_check(
    usable: Sequence[PolicyVersion],
    process: JurisdictionProcess | None,
) -> tuple[str, list[dict[str, Any]]]:
    """Return ``(validation, transitions)`` for a policy version chain.

    Without an explicit jurisdiction process the engine does **not** assume a
    canonical flow; validation is ``UNKNOWN`` and no transition is certified.
    """

    transitions: list[dict[str, Any]] = []
    if process is None:
        return ("UNKNOWN", transitions)

    valid = True
    previous: PolicyVersion | None = None
    for version in usable:
        if previous is not None and previous.state != version.state:
            allowed = process.allowed_transitions.get(previous.state, frozenset())
            ok = version.state in allowed
            transitions.append(
                {
                    "from": previous.state.value,
                    "to": version.state.value,
                    "from_version": previous.version_id,
                    "to_version": version.version_id,
                    "valid": ok,
                }
            )
            if not ok:
                valid = False
        previous = version

    return ("VALID" if valid else "INVALID", transitions)


# ---------------------------------------------------------------------------
# Core builder
# ---------------------------------------------------------------------------


def _latest_clock(usable: Sequence[PolicyVersion], attr: str) -> tuple[Any, PolicyVersion | None]:
    """Read a clock from the latest version; fall back to an earlier non-null.

    The fallback is recorded so the caller can flag that the clock did not come
    from the latest official version.
    """

    if not usable:
        return (None, None)
    latest = usable[-1]
    value = getattr(latest, attr)
    if value is not None:
        return (value, latest)
    for version in reversed(usable[:-1]):
        value = getattr(version, attr)
        if value is not None:
            return (value, version)
    return (None, None)


def _clock_precision(version: PolicyVersion | None, attr: str) -> Precision:
    if version is None:
        return Precision.UNKNOWN
    value: Any = getattr(version, attr.replace("_at", "_precision"))
    if isinstance(value, Precision):
        return value
    return Precision.UNKNOWN


def _usable_version_sort_key(version: PolicyVersion) -> tuple[datetime, str]:
    ref = version.official_ref
    if ref is None or ref.published_at is None:
        return (datetime.min, version.version_id)
    return (_sort_key(ref.published_at), version.version_id)


def _build_policy(
    policy_id: str,
    versions: Sequence[PolicyVersion],
    actors_by_id: Mapping[str, ActorConstraint],
    process: JurisdictionProcess | None,
    exposures: Sequence[Exposure],
    cutoff: datetime | date,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Build one policy payload plus PIT-rejected and invalid version rows."""

    unknown_reasons: list[str] = []
    pit_rejected: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []

    usable: list[PolicyVersion] = []
    for version in versions:
        if version.official_ref is None:
            invalid.append(
                {
                    "version_id": version.version_id,
                    "policy_id": version.policy_id,
                    "reason": "MISSING_OFFICIAL_REF",
                }
            )
            unknown_reasons.append(f"{version.version_id}:MISSING_OFFICIAL_REF")
            continue
        state, detail = _pit_state(
            version.official_ref.published_at,
            version.official_ref.precision,
            cutoff,
        )
        if state != PIT_OK:
            # Deliberately omit the future version's declared state and gate
            # content: reporting them would leak post-cutoff information into
            # the ex-ante document.  Only identity and PIT status are recorded.
            pit_rejected.append(
                {
                    "version_id": version.version_id,
                    "policy_id": version.policy_id,
                    "published_at": to_jsonable(version.official_ref.published_at),
                    "precision": version.official_ref.precision.value,
                    "pit_state": state,
                    "pit_detail": detail,
                }
            )
            unknown_reasons.append(f"{version.version_id}:{state}")
            continue
        usable.append(version)

    usable.sort(key=_usable_version_sort_key)

    if not usable:
        return (
            {
                "policy_id": policy_id,
                "jurisdiction": versions[0].jurisdiction if versions else "UNKNOWN",
                "policy_domain": (versions[0].policy_domain if versions else "UNKNOWN"),
                "declared_state": PolicyState.UNKNOWN.value,
                "state_at_cutoff": PolicyState.UNKNOWN.value,
                "transition_validation": "UNKNOWN",
                "transitions": [],
                "state_chain": [],
                "three_clocks": {
                    "announced_at": None,
                    "effective_at": None,
                    "implemented_at": None,
                    "effective_observed": None,
                    "implemented_observed": None,
                },
                "implementation_gates": [],
                "implementation_assessment": (ImplementationAssessment.UNKNOWN.value),
                "inevitability": {
                    "asserted": False,
                    "vetoed": False,
                    "assertion_allowed": False,
                    "reason": "NO_USABLE_POLICY_VERSION_AT_CUTOFF",
                },
                "exposures": [_exposure_row(exposure, cutoff) for exposure in exposures],
                "conditional_impacts": [],
                "economic_claims": [],
                "rejected_economic_claims": [],
                "uncertainty_proxies": [],
                "scenario_branches": [],
                "unknowns": unknown_reasons + ["NO_USABLE_POLICY_VERSION_AT_CUTOFF"],
            },
            pit_rejected,
            invalid,
        )

    latest = usable[-1]
    declared_state = latest.state
    transition_validation, transitions = _transition_check(usable, process)
    if transition_validation == "UNKNOWN":
        unknown_reasons.append("JURISDICTION_PROCESS_UNDECLARED")
    elif transition_validation == "INVALID":
        unknown_reasons.append("INVALID_STATE_TRANSITION")

    # Three clocks ---------------------------------------------------------
    effective_at, effective_version = _latest_clock(usable, "effective_at")
    implemented_at, implemented_version = _latest_clock(usable, "implemented_at")
    announced_at, announced_version = _latest_clock(usable, "announced_at")

    effective_precision = _clock_precision(effective_version, "effective_at")
    implemented_precision = _clock_precision(implemented_version, "implemented_at")
    announced_precision = _clock_precision(announced_version, "announced_at")

    effective_observed = _observed_at_or_before(effective_at, effective_precision, cutoff)
    implemented_observed = _observed_at_or_before(implemented_at, implemented_precision, cutoff)

    if transition_validation == "INVALID":
        state_at_cutoff = PolicyState.UNKNOWN
    else:
        state_at_cutoff = _state_at_cutoff(declared_state, effective_observed, implemented_observed)

    clock_flags: list[str] = []
    if declared_state == PolicyState.EFFECTIVE and effective_at is None:
        clock_flags.append("EFFECTIVE_CLOCK_MISSING")
    if declared_state == PolicyState.IMPLEMENTED and implemented_at is None:
        clock_flags.append("IMPLEMENTED_CLOCK_MISSING")
    if declared_state == PolicyState.IMPLEMENTED and implemented_observed is not True:
        clock_flags.append("IMPLEMENTED_CLOCK_NOT_OBSERVED")
    if implemented_at is not None and effective_at is None:
        clock_flags.append("IMPLEMENTED_WITHOUT_EFFECTIVE")
    if (
        implemented_at is not None
        and effective_at is not None
        and _date_of(_naive(implemented_at)) < _date_of(_naive(effective_at))
    ):
        clock_flags.append("IMPLEMENTED_BEFORE_EFFECTIVE")
    if declared_state == PolicyState.PASSED and effective_observed is True:
        clock_flags.append("EFFECTIVE_CLOCK_AHEAD_OF_STATE")
    if effective_version is not None and effective_version is not latest:
        clock_flags.append("EFFECTIVE_CLOCK_INHERITED")
    if implemented_version is not None and implemented_version is not latest:
        clock_flags.append("IMPLEMENTED_CLOCK_INHERITED")

    # Gates ----------------------------------------------------------------
    gate_source = latest
    gates_inherited = False
    if not latest.gates:
        for version in reversed(usable[:-1]):
            if version.gates:
                gate_source = version
                gates_inherited = True
                break

    gate_rows: list[dict[str, Any]] = []
    effective_by_gate: dict[str, GateAssessment] = {}
    required_gate_types: set[GateType] = set()
    for gate in gate_source.gates:
        effective, flags = _effective_gate_assessment(gate, actors_by_id, cutoff)
        effective_by_gate[gate.gate_id] = effective
        if gate.required:
            required_gate_types.add(gate.gate_type)
        gate_rows.append(
            {
                "gate_id": gate.gate_id,
                "gate_type": gate.gate_type.value,
                "required": gate.required,
                "declared_assessment": gate.assessment.value,
                "effective_assessment": effective.value,
                "policy_domain": gate.policy_domain or latest.policy_domain,
                "actor_refs": list(gate.actor_refs),
                "evidence": _gate_evidence_states(gate, cutoff),
                "flags": flags,
                "note": gate.note,
            }
        )
    if gates_inherited:
        unknown_reasons.append(f"GATES_INHERITED_FROM:{gate_source.version_id}")

    required_gates = [gate for gate in gate_source.gates if gate.required]
    assessment = _assess_implementation(
        state_at_cutoff=state_at_cutoff,
        required_gates=required_gates,
        effective_by_gate=effective_by_gate,
        required_gate_types=required_gate_types,
        effective_at=effective_at,
        implemented_observed=implemented_observed,
        transition_validation=transition_validation,
    )

    # Inevitability veto ---------------------------------------------------
    required_effective = [effective_by_gate[gate.gate_id] for gate in required_gates]
    inevitability_flags: list[str] = []
    if not required_gates:
        inevitability_flags.append("GATE_TABLE_MISSING")
    if GateType.AUTHORITY not in required_gate_types:
        inevitability_flags.append("AUTHORITY_GATE_MISSING")
    if any(effective == GateAssessment.INSUFFICIENT for effective in required_effective):
        inevitability_flags.append("REQUIRED_GATE_INSUFFICIENT")
    if any(
        effective
        in {
            GateAssessment.NEEDS_NEGOTIATION_OR_APPROPRIATION,
            GateAssessment.JUDICIAL_UNCERTAIN,
        }
        for effective in required_effective
    ):
        inevitability_flags.append("REQUIRED_GATE_UNCERTAIN")
    if (
        state_at_cutoff in {PolicyState.PASSED, PolicyState.EFFECTIVE, PolicyState.IMPLEMENTED}
        and effective_at is None
    ):
        inevitability_flags.append("TIMING_MISSING")
    if state_at_cutoff in {PolicyState.BLOCKED, PolicyState.WITHDRAWN}:
        inevitability_flags.append("POLICY_NOT_ADVANCING")

    asserted = bool(latest.asserted_inevitable)
    vetoed = asserted and assessment != (ImplementationAssessment.IMPLEMENTATION_OBSERVED)
    if asserted and vetoed:
        unknown_reasons.append("INEVITABILITY_ASSERTION_VETOED")

    # Exposures ------------------------------------------------------------
    exposure_rows = [_exposure_row(exposure, cutoff) for exposure in exposures]
    exposure_ids = {row["exposure_id"] for row in exposure_rows}

    accepted_claims, rejected_claims = _evaluate_economic_claims(
        latest.economic_claims, assessment, exposure_ids
    )

    # Conditional impacts --------------------------------------------------
    conditional_impacts: list[dict[str, Any]] = []
    for row in exposure_rows:
        direction = Direction.UNKNOWN
        direction_basis = "UNKNOWN"
        for claim in accepted_claims:
            if (
                claim["basis"] == ClaimBasis.EXPOSURE.value
                and row["exposure_id"] in claim["refs"]
                and claim["effective_direction"] is not None
            ):
                direction = Direction(claim["effective_direction"])
                direction_basis = f"ECONOMIC_CLAIM:{claim['claim_id']}"
                break
        if direction == Direction.UNKNOWN and row["delta_profit"] is not None:
            profit = row["delta_profit"]
            if profit > 0:
                direction = Direction.POSITIVE
            elif profit < 0:
                direction = Direction.NEGATIVE
            else:
                direction = Direction.NEUTRAL
            direction_basis = "DELTA_PROFIT_SIGN"

        unconditional = (
            direction
            if assessment == ImplementationAssessment.IMPLEMENTATION_OBSERVED
            else Direction.UNKNOWN
        )
        conditional_impacts.append(
            {
                "exposure_id": row["exposure_id"],
                "entity_ref": row["entity_ref"],
                "policy_id": row["policy_id"],
                "impact_if_implemented": direction.value,
                "direction_basis": direction_basis,
                "unconditional_impact": unconditional.value,
                "implementation_status": assessment.value,
                "probability": None,
                "probability_status": "UNCALIBRATED",
                "magnitude": "UNKNOWN",
                "delta_profit": row["delta_profit"],
                "delta_profit_reason": row["delta_profit_reason"],
                "note": (
                    "Conditional impact only. No probability and no magnitude "
                    "are calibrated; the profit figure is an assumption-bound "
                    "arithmetic result, not a forecast."
                ),
            }
        )

    # Uncertainty proxies --------------------------------------------------
    uncertainty_proxies: list[dict[str, Any]] = []
    for version in usable:
        if version.epu_index is not None:
            uncertainty_proxies.append(
                {
                    "proxy_type": "EPU_INDEX",
                    "value": version.epu_index,
                    "version_id": version.version_id,
                    "use": "NOT_A_DIRECTION_OR_PROBABILITY",
                    "direction": None,
                    "implementation_probability": None,
                }
            )

    # Scenario branches ----------------------------------------------------
    scenario_branches = _build_branches(assessment, latest.branch_weight)

    # State chain ----------------------------------------------------------
    state_chain = [
        {
            "version_id": version.version_id,
            "state": version.state.value,
            "published_at": to_jsonable(
                version.official_ref.published_at if version.official_ref is not None else None
            ),
            "precision": (
                version.official_ref.precision.value
                if version.official_ref is not None
                else Precision.UNKNOWN.value
            ),
            "effective_at": to_jsonable(version.effective_at),
            "implemented_at": to_jsonable(version.implemented_at),
            "is_latest_usable": version is latest,
        }
        for version in usable
    ]

    three_clocks = {
        "announced_at": to_jsonable(announced_at),
        "effective_at": to_jsonable(effective_at),
        "implemented_at": to_jsonable(implemented_at),
        "announced_precision": announced_precision.value,
        "effective_precision": effective_precision.value,
        "implemented_precision": implemented_precision.value,
        "effective_observed": effective_observed,
        "implemented_observed": implemented_observed,
        "announced_to_effective_days": _days_between(announced_at, effective_at),
        "effective_to_implemented_days": _days_between(effective_at, implemented_at),
        "clock_basis": "CALENDAR_DAYS",
        "precision_limited": any(
            precision == Precision.DATE
            for precision in (
                announced_precision,
                effective_precision,
                implemented_precision,
            )
        ),
        "flags": clock_flags,
    }

    payload = {
        "policy_id": policy_id,
        "jurisdiction": latest.jurisdiction,
        "policy_domain": latest.policy_domain,
        "declared_state": declared_state.value,
        "state_at_cutoff": state_at_cutoff.value,
        "transition_validation": transition_validation,
        "transitions": transitions,
        "state_chain": state_chain,
        "three_clocks": three_clocks,
        "implementation_gates": gate_rows,
        "implementation_assessment": assessment.value,
        "inevitability": {
            "asserted": asserted,
            "vetoed": vetoed,
            "assertion_allowed": False,
            "flags": inevitability_flags,
            "reason": (
                "INEVITABILITY_NEVER_CERTIFIED"
                if not vetoed
                else "REQUIRED_AUTHORITY_BUDGET_OR_TIMING_NOT_ESTABLISHED"
            ),
        },
        "exposures": exposure_rows,
        "conditional_impacts": conditional_impacts,
        "economic_claims": accepted_claims,
        "rejected_economic_claims": rejected_claims,
        "uncertainty_proxies": uncertainty_proxies,
        "scenario_branches": scenario_branches,
        "unknowns": unknown_reasons,
    }
    return (payload, pit_rejected, invalid)


def _assess_implementation(
    *,
    state_at_cutoff: PolicyState,
    required_gates: Sequence[ExecutionGate],
    effective_by_gate: Mapping[str, GateAssessment],
    required_gate_types: set[GateType],
    effective_at: datetime | date | None,
    implemented_observed: bool | None,
    transition_validation: str,
) -> ImplementationAssessment:
    if transition_validation == "INVALID":
        return ImplementationAssessment.UNKNOWN
    if state_at_cutoff == PolicyState.UNKNOWN:
        return ImplementationAssessment.UNKNOWN
    if state_at_cutoff == PolicyState.WITHDRAWN:
        return ImplementationAssessment.IMPLEMENTATION_DENIED
    if state_at_cutoff == PolicyState.BLOCKED:
        return ImplementationAssessment.IMPLEMENTATION_CONDITIONAL

    if not required_gates:
        return ImplementationAssessment.IMPLEMENTATION_DENIED
    if GateType.AUTHORITY not in required_gate_types:
        return ImplementationAssessment.IMPLEMENTATION_DENIED

    effective_values = [effective_by_gate[gate.gate_id] for gate in required_gates]
    if any(value == GateAssessment.INSUFFICIENT for value in effective_values):
        return ImplementationAssessment.IMPLEMENTATION_DENIED
    if any(
        value
        in {
            GateAssessment.NEEDS_NEGOTIATION_OR_APPROPRIATION,
            GateAssessment.JUDICIAL_UNCERTAIN,
        }
        for value in effective_values
    ):
        return ImplementationAssessment.IMPLEMENTATION_CONDITIONAL

    if state_at_cutoff == PolicyState.IMPLEMENTED and implemented_observed is True:
        return ImplementationAssessment.IMPLEMENTATION_OBSERVED
    if effective_at is None and state_at_cutoff in {
        PolicyState.PASSED,
        PolicyState.EFFECTIVE,
    }:
        # Approved/effective in the record but no timing clock: cannot certify
        # implementation readiness, but it is not a denial either.
        return ImplementationAssessment.NOT_YET_OBSERVED
    return ImplementationAssessment.NOT_YET_OBSERVED


def _build_branches(
    assessment: ImplementationAssessment, branch_weight: Decimal | None
) -> list[dict[str, Any]]:
    if assessment == ImplementationAssessment.IMPLEMENTATION_OBSERVED:
        definitions = [
            (
                "OBSERVED_IMPLEMENTED",
                "implementation observed in an official record at or before cutoff",
                "OBSERVED",
            ),
            (
                "NO_CHANGE",
                "no further change observed",
                "RULED_OUT",
            ),
        ]
    elif assessment == ImplementationAssessment.IMPLEMENTATION_CONDITIONAL:
        definitions = [
            (
                "CONDITIONAL_IMPLEMENTATION",
                "required gates need negotiation/appropriation or judicial resolution",
                "POSSIBLE",
            ),
            (
                "DELAY_OR_BLOCK",
                "unresolved gates delay or block implementation",
                "POSSIBLE",
            ),
        ]
    elif assessment == ImplementationAssessment.IMPLEMENTATION_DENIED:
        definitions = [
            (
                "BLOCKED_OR_NOT_IMPLEMENTED",
                "a required gate is insufficient or the policy is withdrawn",
                "ACTIVE",
            ),
            (
                "REVIVAL_REQUIRES_NEW_GATE_EVIDENCE",
                "revival would require new authority/budget/timing evidence",
                "POSSIBLE",
            ),
        ]
    else:
        definitions = [
            (
                "UNKNOWN",
                "policy state or gate evidence is insufficient to branch",
                "UNKNOWN",
            )
        ]

    branches: list[dict[str, Any]] = []
    for index, (branch_id, condition, status) in enumerate(definitions, start=1):
        branches.append(
            {
                "branch_id": branch_id,
                "condition": condition,
                "status": status,
                "probability": None,
                "probability_status": "UNCALIBRATED",
                "input_weight": branch_weight,
                "weight_used_as_probability": False,
                "mutually_exclusive": None,
                "exhaustive": False,
                "order": index,
            }
        )
    return branches


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_policy_scenarios(
    actor_constraints: Sequence[ActorConstraint],
    policy_versions: Sequence[PolicyVersion],
    exposures: Sequence[Exposure],
    cutoff: datetime | date,
    *,
    processes: Sequence[JurisdictionProcess] = (),
) -> PolicyScenarioSet:
    """Build a deterministic ``idea.policy-scenarios@0.1`` candidate set.

    The first four positional arguments are the declared actor constraints, the
    official policy versions, the company exposures and the analysis cutoff.
    ``processes`` is optional and keyword-only: without an explicit
    jurisdiction process, transition validation stays ``UNKNOWN`` and the
    engine never assumes a uniform cross-jurisdiction flow.
    """

    if not isinstance(cutoff, (datetime, date)):
        raise TypeError("cutoff must be a datetime.date or datetime.datetime")

    actors_by_id: dict[str, ActorConstraint] = {}
    for actor in actor_constraints:
        if actor.actor_id in actors_by_id:
            raise ValueError(f"Duplicate actor_id: {actor.actor_id!r}")
        actors_by_id[actor.actor_id] = actor

    versions_by_policy: dict[str, list[PolicyVersion]] = {}
    seen_versions: set[str] = set()
    for version in policy_versions:
        if version.version_id in seen_versions:
            raise ValueError(f"Duplicate version_id: {version.version_id!r}")
        seen_versions.add(version.version_id)
        versions_by_policy.setdefault(version.policy_id, []).append(version)

    exposures_by_policy: dict[str, list[Exposure]] = {}
    seen_exposures: set[str] = set()
    for exposure in exposures:
        if exposure.exposure_id in seen_exposures:
            raise ValueError(f"Duplicate exposure_id: {exposure.exposure_id!r}")
        seen_exposures.add(exposure.exposure_id)
        exposures_by_policy.setdefault(exposure.policy_id, []).append(exposure)

    processes_by_jurisdiction: dict[str, JurisdictionProcess] = {}
    for declared_process in processes:
        if declared_process.jurisdiction in processes_by_jurisdiction:
            raise ValueError(f"Duplicate jurisdiction process: {declared_process.jurisdiction!r}")
        processes_by_jurisdiction[declared_process.jurisdiction] = declared_process

    policies: list[dict[str, Any]] = []
    all_pit_rejected: list[dict[str, Any]] = []
    all_invalid: list[dict[str, Any]] = []
    unknowns: list[str] = []

    for policy_id in sorted(versions_by_policy):
        versions = versions_by_policy[policy_id]
        jurisdiction = versions[0].jurisdiction
        process: JurisdictionProcess | None = processes_by_jurisdiction.get(jurisdiction)
        payload, pit_rejected, invalid = _build_policy(
            policy_id,
            versions,
            actors_by_id,
            process,
            exposures_by_policy.get(policy_id, []),
            cutoff,
        )
        policies.append(payload)
        all_pit_rejected.extend(pit_rejected)
        all_invalid.extend(invalid)
        unknowns.extend(f"{policy_id}:{reason}" for reason in payload["unknowns"])

    orphan_exposures = sorted(
        policy_id for policy_id in exposures_by_policy if policy_id not in versions_by_policy
    )
    for policy_id in orphan_exposures:
        unknowns.append(f"{policy_id}:EXPOSURE_WITHOUT_POLICY_VERSION")

    top_payload: dict[str, Any] = {
        "schema": "idea.policy-scenarios@0.1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "cutoff": to_jsonable(cutoff),
        "real_strict_pit": "UNKNOWN",
        "party_label_not_used": True,
        "policies": policies,
        "pit_rejected_versions": sorted(all_pit_rejected, key=lambda row: row["version_id"]),
        "invalid_versions": sorted(all_invalid, key=lambda row: row["version_id"]),
        "orphan_exposures": orphan_exposures,
        "unknowns": _dedupe(unknowns),
        "notes": [
            "Deterministic build: no network, no database, no wall clock.",
            "policy_state is a closed enum; no jurisdiction process is assumed.",
            "Announced/effective/implemented clocks are separate; "
            "future clocks are NOT_YET_OBSERVED.",
            "A version published after cutoff is PIT_VIOLATION and cannot raise "
            "the old-cutoff state.",
            "Execution gates: VERIFIED_POWER / NEEDS_NEGOTIATION_OR_APPROPRIATION / "
            "JUDICIAL_UNCERTAIN / INSUFFICIENT.",
            "Inevitability is never certified; missing authority, budget or timing "
            "vetoes a '必然实施' assertion.",
            "No valid exposure -> no company profit number.",
            "Uncalibrated weights and EPU indices are never probabilities or directions.",
            "Party labels are recorded but never used to predict economic results.",
            "investment_value=UNKNOWN; this document is not a trading instruction.",
        ],
    }

    return PolicyScenarioSet(payload=top_payload, cutoff_value=cutoff)
