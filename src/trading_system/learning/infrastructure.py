"""Local immutable TEST artifacts and composition of existing public Owner ports.

CAS is an artifact store, not a trusted timestamp service or T02 publication.
The caller supplies an existing authorized TEST CAS and transaction. No database
is created, no upstream business facts are written, and no model is invoked.
"""

import json
from typing import Any, Protocol

from trading_system.learning.application import (
    evaluate,
    instant,
    market_available,
    market_price,
    plan_check,
)
from trading_system.learning.contracts import EvaluationHorizon, ReviewCommand, ReviewFacts
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import Clock


def encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def decode_horizon_bytes(raw: bytes) -> tuple[dict[str, Any], EvaluationHorizon]:
    """Decode one frozen horizon artifact with the Learning Owner's canonical rules."""
    receipt: dict[str, Any] = json.loads(raw)
    if receipt["kind"] != "T22_HORIZON_ARTIFACT":
        raise ValueError("Not a horizon declaration")
    horizon = EvaluationHorizon.model_validate_json(encoded(receipt["horizon"]))
    if instant(receipt["declared_at"]) > horizon.start_at:
        raise ValueError("Retrospective declaration cannot become prospective evidence")
    return receipt, horizon


class ExactReader(Protocol):
    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class HistoricalReader(Protocol):
    def read(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]: ...


class ResearchReader(Protocol):
    def thesis_assessment(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class ModelReader(Protocol):
    def research_output(self, transaction: object, request_id: str) -> dict[str, Any]: ...


class FillReader(Protocol):
    def read_fill(
        self, transaction: object, ref: dict[str, Any], *, portfolio_run_id: str | None = None
    ) -> dict[str, Any]: ...


class BookingReader(Protocol):
    def review_receipt(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class MarketReader(Protocol):
    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class OwnerFacts:
    """Inject existing stores; historical verification never grants current eligibility."""

    def __init__(
        self,
        plans: ExactReader,
        states: ExactReader,
        decisions: HistoricalReader,
        theses: HistoricalReader,
        research: ResearchReader,
        models: ModelReader,
        fills: FillReader,
        bookings: BookingReader,
        markets: MarketReader,
    ) -> None:
        self.plans, self.states, self.decisions = plans, states, decisions
        self.theses, self.research, self.models = theses, research, models
        self.fills, self.bookings, self.markets = fills, bookings, markets

    def plan(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        return self.plans.read(transaction, ref)

    def state(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        return self.states.read(transaction, ref)

    def decision(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        return self.decisions.read(transaction, ref, historical=True)

    def research_chain(self, transaction: object, decision: dict[str, Any]) -> dict[str, Any]:
        thesis = self.theses.read(transaction, decision["thesis_ref"], historical=True)
        research = self.research.thesis_assessment(transaction, thesis["assessment_ref"])
        model = self.models.research_output(transaction, research["model_request_id"])
        return {"thesis": thesis, "research": research, "model": model}

    def fill(self, transaction: object, ref: dict[str, Any], run: str) -> dict[str, Any]:
        return self.fills.read_fill(transaction, ref, portfolio_run_id=run)

    def booking(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        return self.bookings.review_receipt(transaction, ref)

    def market(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        return self.markets.read_snapshot(transaction, ref)


class ReviewArtifacts:
    """Minimal bounded review, separate from formal workflow publication/activation."""

    def __init__(self, environment: str, cas: LocalCAS, clock: Clock, facts: ReviewFacts) -> None:
        if environment != "TEST":
            raise ValueError("T22 requires an explicitly selected TEST environment")
        self.cas, self.clock, self.facts = cas, clock, facts

    def declare(self, transaction: object, horizon: EvaluationHorizon) -> str:
        return self.cas.put_bytes(encoded(self.declaration(transaction, horizon)))

    def declaration(self, transaction: object, horizon: EvaluationHorizon) -> dict[str, Any]:
        """Prepare the exact receipt; formal Learning publishes its authority separately."""
        now = self.clock.now()
        if now.utcoffset() is None or now > horizon.start_at:
            raise ValueError("Horizon must be declared before observation starts")
        state = self.facts.state(transaction, horizon.initial_state_ref.model_dump())
        plan = self.facts.plan(transaction, horizon.original_plan_ref.model_dump())
        plan_check(plan, horizon.original_plan_ref.model_dump(), state)
        market = self.facts.market(transaction, plan["market_ref"])
        if market_price(market, plan["market_ref"], horizon.baseline_at) is None:
            raise ValueError("Predeclared benchmark requires an observed baseline price")
        if not market_available(market, now):
            raise ValueError("Baseline market availability is UNKNOWN")
        if (
            state["environment"] != "TEST"
            or state["portfolio_mode"] != "SHADOW"
            or instant(plan["generated_at"]) > now
            or instant(state["as_of"]) > now
            or instant(market["published_at"]) > now
            or horizon.baseline_at > now
        ):
            raise ValueError("Horizon must consume already published TEST facts")
        if horizon.supersedes_key is not None:
            previous = self.read_horizon(horizon.supersedes_key)
            if (
                previous.horizon_id != horizon.horizon_id
                or previous.version + 1 != horizon.version
                or previous.initial_state_ref != horizon.initial_state_ref
                or previous.original_plan_ref != horizon.original_plan_ref
                or now > previous.start_at
            ):
                raise ValueError("Horizon revision must preserve case lineage")
        return {
            "kind": "T22_HORIZON_ARTIFACT",
            "declared_at": now.isoformat(),
            "horizon": horizon.model_dump(mode="json"),
            "original_plan": plan,
            "initial_state": state,
            "baseline_market": market,
            "timestamp_assurance": "LOCAL_TEST_CLOCK_ONLY",
        }

    def read_horizon(self, key: str) -> EvaluationHorizon:
        _, horizon = decode_horizon_bytes(self.cas.read(key))
        return horizon

    def review(self, transaction: object, command: ReviewCommand) -> str:
        return self.cas.put_bytes(encoded(self.review_content(transaction, command)))

    def review_content(self, transaction: object, command: ReviewCommand) -> dict[str, Any]:
        horizon = self.read_horizon(command.horizon_key)
        receipt = json.loads(self.cas.read(command.horizon_key))
        decision = self.facts.decision(transaction, command.decision_ref.model_dump())
        inputs = {
            "initial_state": self.facts.state(transaction, horizon.initial_state_ref.model_dump()),
            "original_plan": self.facts.plan(transaction, horizon.original_plan_ref.model_dump()),
            "decision": decision,
            "research_chain": self.facts.research_chain(transaction, decision),
            "end_market": self.facts.market(transaction, command.end_market_ref.model_dump()),
            "baseline_market": self.facts.market(
                transaction, receipt["original_plan"]["market_ref"]
            ),
        }
        if any(
            inputs[k] != receipt[k] for k in ("initial_state", "original_plan", "baseline_market")
        ):
            raise ValueError("Owner history differs from the frozen horizon inputs")
        if command.plan_ref is not None:
            assert command.fill_ref is not None and command.accounting_ref is not None
            # Parent/Run identity checked before asking Execution or Portfolio.
            plan = self.facts.plan(transaction, command.plan_ref.model_dump())
            plan_check(plan, command.plan_ref.model_dump(), inputs["initial_state"])
            inputs["plan"] = plan
            inputs["fill"] = self.facts.fill(
                transaction, command.fill_ref.model_dump(), horizon.initial_state_ref.object_id
            )
            inputs["booking"] = self.facts.booking(transaction, command.accounting_ref.model_dump())
        result = evaluate(horizon, command, inputs, self.clock.now())
        result["publication_status"] = "LOCAL_CAS_ARTIFACT_ONLY"
        return result

    def read_review(self, key: str) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self.cas.read(key))
        if result.get("contract_version") != "learning.review-case@1":
            raise ValueError("Not a ReviewCase")
        horizon = EvaluationHorizon.model_validate_json(encoded(result["protocol"]))
        command = ReviewCommand.model_validate_json(encoded(result["command"]))
        expected = evaluate(
            horizon, command, result["input_snapshot"], instant(result["evaluated_at"])
        )
        expected["publication_status"] = "LOCAL_CAS_ARTIFACT_ONLY"
        if expected != result or self.read_horizon(command.horizon_key) != horizon:
            raise ValueError("Review artifact replay mismatch")
        receipt = json.loads(self.cas.read(command.horizon_key))
        if any(
            result["input_snapshot"][k] != receipt[k]
            for k in ("initial_state", "original_plan", "baseline_market")
        ):
            raise ValueError("Review differs from the predeclared baseline inputs")
        return result

    def propose(self, review_key: str, *, kind: str, reason: str) -> str:
        if (
            kind not in {"REMOVE", "MERGE", "SIMPLIFY", "REVERT", "INVESTIGATE"}
            or not reason.strip()
        ):
            raise ValueError("Explicit bounded change kind and reason required")
        self.read_review(review_key)
        return self.cas.put_bytes(
            encoded(
                {
                    "contract_version": "learning.change-proposal@1",
                    "review_key": review_key,
                    "finding_index": 0,
                    "kind": kind,
                    "reason": reason,
                    "status": "PROPOSED_UNVALIDATED",
                    "activation_authority": False,
                    "required_next_owner": "Governance",
                }
            )
        )
