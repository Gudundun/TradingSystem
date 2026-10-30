"""Portfolio's deterministic Ledger projection and append-only posting corrections."""

from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

from trading_system.portfolio.accounting import _canonical, _decimal_from_fraction, post_fill
from trading_system.portfolio.accounting_contracts import ACCOUNTING_POLICY, SETTLEMENT_POLICY


def money(value: Fraction) -> str:
    return _canonical(_decimal_from_fraction(value))


def instant(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Aware ledger instant required")
    return result.astimezone(UTC)


def instrument(fill: dict[str, Any]) -> str:
    ref = fill["instrument_ref"]
    return str(ref["object_id"]) + "@" + str(ref["version"])


def posting_components(fill: dict[str, Any], posting: dict[str, Any]) -> list[dict[str, Any]]:
    """One Fill receipt, with separate immutable gross and confirmed-fee postings."""
    fees = Fraction(fill["costs"]["total_cost"])
    fee: dict[str, Any] = {
        "family": "EXECUTION_FEE",
        "shares_delta": 0,
        "cash_delta": money(-fees),
        "cost_delta": money(fees) if fill["direction"] == "BUY" else "0",
        "realized_pnl_delta": money(-fees) if fill["direction"] == "SELL" else "0",
    }
    gross: dict[str, Any] = {"family": "EXECUTION_FILL", "shares_delta": posting["shares_delta"]}
    for field in ("cash_delta", "cost_delta", "realized_pnl_delta"):
        gross[field] = money(Fraction(posting[field]) - Fraction(fee[field]))
    return [gross, fee]


def _ordered(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        [e for e in events if e["kind"] == "FILL"],
        key=lambda e: (instant(e["effective_at"]), e["fill_ref"]["object_id"]),
    )


def _apply(state: dict[str, Any], event: dict[str, Any], posting: dict[str, Any]) -> None:
    fill = event["fill"]
    key = instrument(fill)
    position = state["positions"].setdefault(
        key, {"instrument_ref": fill["instrument_ref"], "shares": 0, "total_cost": "0", "lots": []}
    )
    if fill["direction"] == "SELL":
        eligible = sellability(position, event["effective_at"])
        if eligible["status"] != "KNOWN" or eligible["shares"] < fill["shares"]:
            raise ValueError("Unknown or insufficient T+1 sellability")
        left = fill["shares"]
        for lot in position["lots"]:
            if lot["unlock_at"] is not None and instant(lot["unlock_at"]) <= instant(
                event["effective_at"]
            ):
                used = min(left, lot["shares"])
                lot["shares"] -= used
                left -= used
    elif fill["direction"] == "BUY":
        position["lots"].append(
            {"shares": fill["shares"], **event["settlement"], "fill_ref": event["fill_ref"]}
        )
    else:
        raise ValueError("Unknown Fill direction")
    position["shares"] += posting["shares_delta"]
    position["total_cost"] = money(
        Fraction(position["total_cost"]) + Fraction(posting["cost_delta"])
    )
    state["confirmed_cash"] = money(
        Fraction(state["confirmed_cash"]) + Fraction(posting["cash_delta"])
    )
    state["realized_pnl"] = money(
        Fraction(state["realized_pnl"]) + Fraction(posting["realized_pnl_delta"])
    )
    if (
        position["shares"] < 0
        or Decimal(position["total_cost"]) < 0
        or Decimal(state["confirmed_cash"]) < 0
        or (position["shares"] == 0 and Decimal(position["total_cost"]) != 0)
    ):
        raise ValueError("Unauthorized negative cash/position or residual closed cost")


def sellability(position: dict[str, Any], as_of: str) -> dict[str, Any]:
    cutoff = instant(as_of)
    if any(lot["shares"] and lot["status"] == "UNKNOWN" for lot in position["lots"]):
        return {"status": "UNKNOWN", "shares": None}
    return {
        "status": "KNOWN",
        "shares": sum(
            lot["shares"]
            for lot in position["lots"]
            if lot["unlock_at"] is not None and instant(lot["unlock_at"]) <= cutoff
        ),
    }


def canonical_postings(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    state: dict[str, Any] = {"confirmed_cash": "1000000", "realized_pnl": "0", "positions": {}}
    result = {}
    for event in _ordered(events):
        position = state["positions"].get(
            instrument(event["fill"]), {"shares": 0, "total_cost": "0"}
        )
        posting = post_fill(event["fill"], position["shares"], position["total_cost"])
        _apply(state, event, posting)
        result[event["id"]] = posting
    return result


def replacements(events: list[dict[str, Any]], target: str | None = None) -> list[dict[str, Any]]:
    """Derive correction from original Fill/policy, never from caller amounts."""
    correct = canonical_postings(events)
    active = active_postings(events)
    if target is not None and target not in correct:
        raise ValueError("Correction requires original Fill Posting")
    return [
        {
            "target_event_id": identity,
            "reversal": {
                k: -v if k == "shares_delta" else money(-Fraction(v))
                for k, v in active[identity].items()
            },
            "replacement": posting,
        }
        for identity, posting in correct.items()
        if (target is None or identity == target) and posting != active[identity]
    ]


def active_postings(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    active: dict[str, dict[str, Any]] = {}
    for event in events:
        if event["kind"] == "FILL":
            if event["id"] in active:
                raise ValueError("Duplicate event")
            active[event["id"]] = event["posting"]
        for change in event.get("corrections", []):
            old = active[change["target_event_id"]]
            reverse = {
                k: -v if k == "shares_delta" else money(-Fraction(v)) for k, v in old.items()
            }
            if change["reversal"] != reverse:
                raise ValueError("Correction does not reverse active original Posting")
            active[change["target_event_id"]] = change["replacement"]
    return active


def rebuild(run: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    if (
        run["accounting_policy"] != ACCOUNTING_POLICY
        or run["settlement_policy"] != SETTLEMENT_POLICY
        or run["environment"] != "TEST"
        or run["portfolio_mode"] != "SHADOW"
        or run["approval_path"] not in {"HUMAN", "AUTO"}
        or not events
        or events[0]["kind"] != "OPENING_CASH"
        or events[0]["cash_delta"] != "1000000.00"
    ):
        raise ValueError("Exact original TEST Run/policies/Genesis required")
    if [e["sequence"] for e in events] != list(range(len(events))):
        raise ValueError("Ledger sequence gap")
    fills = set()
    for event in events:
        if event["run_id"] != run["portfolio_run_id"]:
            raise ValueError("Cross-Run Ledger refused")
        instant(event["recorded_at"])
        if event["kind"] == "FILL":
            identity = event["fill_ref"]["object_id"]
            if identity in fills or event["fill_ref"]["version"] != "1":
                raise ValueError("Duplicate Fill in Ledger")
            fills.add(identity)
        elif event["kind"] not in {"OPENING_CASH", "CORRECTION"} or (
            event["kind"] == "OPENING_CASH" and event["sequence"] != 0
        ):
            raise ValueError("Unknown/duplicate Ledger event family")
    state: dict[str, Any] = {
        "contract_version": "portfolio.state@2",
        "owner": "PORTFOLIO",
        "source": "LEDGER_PROJECTION",
        "portfolio_run_id": run["portfolio_run_id"],
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
        "approval_path": run["approval_path"],
        "accounting_policy": ACCOUNTING_POLICY,
        "settlement_policy": SETTLEMENT_POLICY,
        "state_ref": {"object_id": run["portfolio_run_id"], "version": len(events) - 1},
        "ledger_event_ids": [e["id"] for e in events],
        "currency": "CNY",
        "confirmed_cash": "1000000",
        "realized_pnl": "0",
        "positions": {},
        "as_of": events[-1]["recorded_at"],
    }
    active = active_postings(events)
    for event in _ordered(events):
        _apply(state, event, active[event["id"]])
    return state
