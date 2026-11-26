"""Descriptive evaluation; exact rational strings, no composite score or activation."""

from datetime import datetime
from fractions import Fraction
from typing import Any

from trading_system.learning.contracts import EvaluationHorizon, ReviewCommand


def instant(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Owner time must include timezone")
    return result


def number(value: Any) -> Fraction:
    if not isinstance(value, str):
        raise ValueError("Exact Owner numeric string required")
    return Fraction(value)


def position(state: dict[str, Any]) -> int:
    positions = state["positions"]
    if not positions:
        return 0
    if not isinstance(positions, dict) or len(positions) != 1:
        raise ValueError("Single BYD position only")
    item = next(iter(positions.values()))
    if type(item["shares"]) is not int or item["shares"] < 0:
        raise ValueError("Exact nonnegative share count required")
    return int(item["shares"])


def plan_check(plan: dict[str, Any], ref: dict[str, Any], state: dict[str, Any]) -> None:
    if (
        plan["owner"] != "pcr"
        or plan["applicability"] != "SYNTHETIC_TEST_ONLY"
        or plan["plan_ref"] != ref
        or plan["state_ref"] != state["state_ref"]
        or len(plan["actions"]) != 1
    ):
        raise ValueError("Exact same-State single-action TEST Plan required")
    action = plan["actions"][0]
    target = action["economic_target"]
    if (
        action["owner"] != "pcr"
        or action["plan_ref"] != ref
        or target["instrument"] != "002594.SZ"
        or target["currency"] != "CNY"
        or target["direction"] != "BUY"
        or type(target["shares"]) is not int
        or target["shares"] <= 0
        or number(target["price"]) <= 0
    ):
        raise ValueError("Only positive synthetic BYD BUY supported")


def market_price(market: dict[str, Any], ref: dict[str, Any], at: datetime) -> Fraction | None:
    if market["snapshot_ref"] != ref:
        raise ValueError("Exact market snapshot required")
    snapshot = market["snapshot"]
    if snapshot["owner"] != "de" or snapshot["fixture"] is not True:
        raise ValueError("Only D&E TEST snapshot allowed")
    bars = [m for m in snapshot["members"] if m["record"]["data"]["kind"] == "DAILY_BAR"]
    if len(bars) != 1:
        raise ValueError("Exactly one market bar required")
    bar = bars[0]["record"]["data"]
    if (
        bar["symbol"] != "002594.SZ"
        or bar["currency"] != "CNY"
        or bar["price_unit"] != "CNY_PER_SHARE"
        or bar["price_basis"] != "UNADJUSTED"
        or instant(bar["market_at"]) != at
    ):
        raise ValueError("Exact horizon endpoint and unadjusted BYD price required")
    if bar["status"] != "TRADED":
        return None
    price = number(bar["close"])
    if price <= 0:
        raise ValueError("Positive market price required")
    return price


def market_available(market: dict[str, Any], now: datetime) -> bool:
    """Unknown availability is not permission to use a price in an evaluation."""
    if instant(market["published_at"]) > now:
        raise ValueError("Future market publication")
    for member in market["snapshot"]["members"]:
        provenance = member["record"]["provenance"]
        if provenance["available_at"] is None:
            return False
        if any(
            instant(value) > now
            for value in (
                member["system_available_at"],
                provenance["available_at"],
                provenance["first_observed_at"],
            )
        ):
            raise ValueError("Market member not actually available at evaluation")
    return True


def evaluate(
    horizon: EvaluationHorizon, command: ReviewCommand, inputs: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """Refuse wrong-resource chains before the caller saves any review artifact."""
    if now.utcoffset() is None:
        raise ValueError("Aware evaluation clock required")
    state, original, decision = (inputs[k] for k in ("initial_state", "original_plan", "decision"))
    if (
        state["state_ref"] != horizon.initial_state_ref.model_dump()
        or state["environment"] != "TEST"
        or state["portfolio_mode"] != "SHADOW"
        or state["currency"] != "CNY"
    ):
        raise ValueError("Exact TEST/SHADOW State required")
    plan_check(original, horizon.original_plan_ref.model_dump(), state)
    if (
        decision["decision_ref"] != command.decision_ref.model_dump()
        or decision["owner"] != "decision"
        or decision["applicability"] != "SYNTHETIC_TEST_ONLY"
        or decision["business_completed"] is not True
    ):
        raise ValueError("Explicit Owner Decision required")
    chain = inputs["research_chain"]
    thesis, research, model = (chain[k] for k in ("thesis", "research", "model"))
    if (
        thesis["thesis_ref"] != decision["thesis_ref"]
        or thesis["assessment_ref"] != research["assessment_ref"]
        or thesis["gateway"]["request_id"] != research["model_request_id"]
        or thesis["gateway"]["call_id"] != research["model_call_id"]
        or model["model_request_id"] != research["model_request_id"]
        or model["call_id"] != research["model_call_id"]
    ):
        raise ValueError("Exact Decision/Thesis/Research/Model causal chain required")
    times = [instant(x["generated_at"]) for x in (research, thesis, decision)]
    if not times[0] <= times[1] <= times[2] <= horizon.end_at:
        raise ValueError("Causal publication times outside horizon")
    if instant(model["result_at"]) > times[0]:
        raise ValueError("Research cannot precede its Model result")
    target = original["actions"][0]["economic_target"]
    qty, cash_delta = 0, Fraction(0)
    execution_price: Fraction | None = None
    costs: Fraction | None = None
    if command.plan_ref is None:
        if decision["business_outcome"] != "NO_ACTION" or decision["proposal"] is not None:
            raise ValueError("Absent Fill is not evidence of NO_ACTION")
        outcome = "NO_ACTION"
    else:
        plan, result, booking = (inputs[k] for k in ("plan", "fill", "booking"))
        plan_check(plan, command.plan_ref.model_dump(), state)
        if (
            decision["business_outcome"] != "PROPOSAL"
            or decision["proposal"] is None
            or plan["candidate_ref"] != decision["proposal"]["proposal_ref"]
            or times[2] > instant(plan["generated_at"])
        ):
            raise ValueError("Actual Plan must consume the reviewed Decision")
        fill = result["fill"]
        action = plan["actions"][0]
        if (
            command.fill_ref is None
            or command.accounting_ref is None
            or result["execution_ref"] != command.fill_ref.model_dump()
            or result["owner"] != "execution"
            or result["outcome"] != "FILLED"
            or result["fill_count"] != 1
            or fill["plan_ref"] != plan["plan_ref"]
            or fill["action_ref"] != action["action_ref"]
            or fill["state_ref"] != state["state_ref"]
            or fill["direction"] != "BUY"
            or fill["shares"] != action["economic_target"]["shares"]
            or fill["currency"] != "CNY"
            or fill["owner"] != "execution"
            or fill["contract_version"] != "execution.fill-fact@1"
            or fill["model_version"] != "execution.target-opening-fill@1"
            or fill["instrument_ref"]
            != inputs["baseline_market"]["snapshot"]["input"]["instrument_ref"]
            or fill["mode"]["environment"] != "TEST"
            or fill["mode"]["portfolio_mode"] != "SHADOW"
            or fill["mode"]["approval_path"] not in {"HUMAN", "AUTO"}
            or fill["costs"]["is_fill_cost_fact"] is not True
        ):
            raise ValueError("Exact TEST Plan/Action/Fill chain required")
        if not (
            horizon.start_at
            <= instant(fill["market_at"])
            <= instant(fill["published_at"])
            <= horizon.end_at
            and instant(plan["generated_at"]) <= instant(fill["market_at"])
            and instant(fill["published_at"]) <= now
        ):
            raise ValueError("Fill outside declared action horizon")
        end = booking["state"]
        if (
            booking["command_ref"] != command.accounting_ref.model_dump()
            or booking["state_ref"] != end["state_ref"]
            or booking["fill_ref"] != command.fill_ref.model_dump()
            or end["environment"] != "TEST"
            or end["portfolio_mode"] != "SHADOW"
            or end["currency"] != "CNY"
            or end["approval_path"] != fill["mode"]["approval_path"]
            or end["state_ref"]["object_id"] != state["state_ref"]["object_id"]
            or end["state_ref"]["version"] != state["state_ref"]["version"] + 1
            or end["ledger_event_ids"] != [*state["ledger_event_ids"], booking["event_id"]]
            or instant(end["as_of"]) > horizon.end_at
            or instant(end["as_of"]) < instant(fill["published_at"])
            or instant(end["as_of"]) > now
        ):
            raise ValueError("Exactly one booked economic effect required")
        qty = position(end) - position(state)
        for source in (state, end):
            if source["positions"] and any(
                p["instrument_ref"] != fill["instrument_ref"] for p in source["positions"].values()
            ):
                raise ValueError("State position belongs to another instrument")
        costs, execution_price = number(fill["costs"]["total_cost"]), number(fill["price"])
        cash_delta = number(end["confirmed_cash"]) - number(state["confirmed_cash"])
        if qty != fill["shares"] or costs < 0 or cash_delta != -(qty * execution_price + costs):
            raise ValueError("Ledger effect differs from exact Fill and confirmed fee facts")
        outcome = "BUY"
    price = market_price(inputs["end_market"], command.end_market_ref.model_dump(), horizon.end_at)
    baseline_price = market_price(
        inputs["baseline_market"], original["market_ref"], horizon.baseline_at
    )
    if baseline_price is None:
        raise ValueError("A known predeclared benchmark price is required")
    available = market_available(inputs["end_market"], now)
    if not market_available(inputs["baseline_market"], now):
        raise ValueError("Baseline market availability is UNKNOWN")
    mature = now >= horizon.end_at and price is not None and available
    effect = (
        cash_delta + qty * price
        if mature and price is not None and command.fill_ref is not None
        else None
    )
    original_gross = (
        target["shares"] * (price - number(target["price"]))
        if mature and price is not None
        else None
    )
    usage = model["usage"]
    token_values = (usage["input_tokens"], usage["output_tokens"])
    if any(v is not None and (type(v) is not int or v < 0) for v in token_values):
        raise ValueError("Nonnegative tokens or UNKNOWN required")
    tokens = (
        None
        if any(v is None for v in token_values)
        else sum(v for v in token_values if v is not None)
    )
    return {
        "contract_version": "learning.review-case@1",
        "owner": "learning",
        "applicability": "SYNTHETIC_TEST_ONLY",
        "protocol": horizon.model_dump(mode="json"),
        "command": command.model_dump(mode="json"),
        "input_snapshot": inputs,
        "evaluated_at": now.isoformat(),
        "maturity": "MATURE" if mature else "UNKNOWN",
        "outcome": outcome,
        "effect_scope": "ONE_BOOKED_BUY" if command.fill_ref is not None else "DECISION_ONLY",
        "action_delta": {
            "contract_version": "learning.action-delta@1",
            "actual_shares": qty if command.fill_ref is not None else None,
            "original_shares": target["shares"],
            "shares_delta": qty - target["shares"] if command.fill_ref is not None else None,
            "declared_no_action_shares": 0 if command.fill_ref is None else None,
            "actual_cash_delta": None if command.fill_ref is None else str(cash_delta),
            "confirmed_cost": None if costs is None else str(costs),
            "price_delta": None
            if execution_price is None
            else str(execution_price - number(target["price"])),
        },
        "baselines": {
            "NO_ACTION_HOLD": {
                "method": "retain initial positions and cash; incremental effect",
                "incremental_effect_cny": None if effect is None else str(effect),
            },
            "ORIGINAL_PLAN": {
                "plan_ref": original["plan_ref"],
                "gross_mark_to_market_cny": None if original_gross is None else str(original_gross),
                "net_incremental_effect_cny": None,
                "reason": "Hypothetical original execution and its costs are UNKNOWN",
            },
            "SIMPLE_MARKET": {
                "method": horizon.benchmark,
                "gross_return": None
                if not mature or price is None
                else str(price / baseline_price - 1),
                "scope": "BYD security proxy only; not a broad market index",
            },
        },
        "evaluations": {
            "ResearchQuality": {
                "status": "UNKNOWN",
                "reason": "Synthetic claims unvalidated",
                "assessment_ref": research["assessment_ref"],
            },
            "DecisionQuality": {
                "status": "UNKNOWN",
                "reason": "No causal efficacy evidence",
                "decision_ref": decision["decision_ref"],
            },
            "ActionQuality": {
                "status": "DESCRIPTIVE" if mature and command.fill_ref is not None else "UNKNOWN",
                "incremental_effect_vs_hold_cny": None if effect is None else str(effect),
                "causal_improvement": "UNKNOWN",
            },
            "ResourceEfficiency": {
                "status": "UNKNOWN",
                "total_tokens": tokens,
                "usage": usage,
                "call_id": model["call_id"],
                "scope": "Referenced successful Model call only; retry-wide totals UNKNOWN",
                "reason": "No verified benefit or cost efficiency denominator",
            },
        },
        "findings": [
            {
                "contract_version": "learning.finding@1",
                "kind": "DESCRIPTIVE_ONLY",
                "reason": "Single synthetic observation cannot establish efficacy",
                "dataset_role": horizon.dataset_role,
            }
        ],
        "production_activation": False,
        "execution_authority": False,
        "investment_value": "UNKNOWN",
    }
