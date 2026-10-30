"""Ledger authority, full economic rebuild, corrections, and closed reference contracts."""

from copy import deepcopy
from typing import Any

import pytest

from tests.test_portfolio_accounting import fill as vector
from trading_system.portfolio.accounting import post_fill
from trading_system.portfolio.accounting_contracts import (
    ACCOUNTING_POLICY,
    SETTLEMENT_POLICY,
    PortfolioStateRef,
)
from trading_system.portfolio.contracts import StateRef
from trading_system.portfolio.projection import (
    active_postings,
    canonical_postings,
    rebuild,
    replacements,
)


def ledger() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    run = {
        "portfolio_run_id": "SYNTHETIC:run",
        "accounting_policy": ACCOUNTING_POLICY,
        "settlement_policy": SETTLEMENT_POLICY,
        "approval_path": "AUTO",
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
    }
    events = [
        {
            "id": "opening",
            "kind": "OPENING_CASH",
            "run_id": run["portfolio_run_id"],
            "sequence": 0,
            "cash_delta": "1000000.00",
            "recorded_at": "2026-01-01T00:00:00Z",
            "effective_at": "2026-01-01T00:00:00Z",
        }
    ]
    return run, events


def entry(identity: str, seq: int, price: str = "10", day: int = 2) -> dict[str, Any]:
    value = vector(price=price, shares=10)
    value["instrument_ref"] = {"object_id": "SYNTHETIC:instrument", "version": "1"}
    return {
        "id": identity,
        "kind": "FILL",
        "sequence": seq,
        "run_id": "SYNTHETIC:run",
        "fill_ref": {"object_id": identity, "version": "1"},
        "fill": value,
        "recorded_at": f"2026-01-0{seq + 1}T03:00:00Z",
        "effective_at": f"2026-01-0{day}T01:30:00Z",
        "settlement": {"status": "KNOWN", "unlock_at": f"2026-01-0{day + 1}T00:00:00+08:00"},
    }


def test_nonzero_reference_does_not_relax_legacy_v0() -> None:
    assert PortfolioStateRef(object_id="new", version=4).version == 4
    for version in (-1, True, "1", 1.0):
        with pytest.raises(ValueError):
            PortfolioStateRef.model_validate({"object_id": "new", "version": version})
    for version in (1, True, "0", 0.0):
        with pytest.raises(ValueError):
            StateRef.model_validate({"object_id": "legacy", "version": version})


def test_immutable_accounting_correction_reverses_original_and_rebuilds() -> None:
    run, events = ledger()
    buy = entry("fill", 1)
    canonical = post_fill(buy["fill"], 0, "0")
    # Synthetic historical erroneous Posting, not an Owner-issued new Fill or free-form command.
    buy["posting"] = {**canonical, "cash_delta": "-101", "cost_delta": "101"}
    events.append(buy)
    original = deepcopy(events)
    assert rebuild(run, events)["confirmed_cash"] == "999899"
    changes = replacements(events, "fill")
    correction = {
        "id": "correction",
        "kind": "CORRECTION",
        "run_id": run["portfolio_run_id"],
        "sequence": 2,
        "recorded_at": "2026-01-04T00:00:00Z",
        "effective_at": buy["effective_at"],
        "corrections": changes,
    }
    projected = rebuild(run, events + [correction])
    assert active_postings(events + [correction])["fill"] == canonical
    assert projected["confirmed_cash"] == "999900"
    assert next(iter(projected["positions"].values()))["total_cost"] == "100"
    assert events == original
    correction["corrections"][0]["reversal"]["cash_delta"] = "102"
    with pytest.raises(ValueError, match="reverse"):
        rebuild(run, events + [correction])


def test_sequence_gap_duplicate_cross_run_and_policy_change_refused() -> None:
    run, events = ledger()
    buy = entry("fill", 1)
    buy["posting"] = post_fill(buy["fill"], 0, "0")
    for change in ({"sequence": 2}, {"run_id": "other"}, {"kind": "OTHER"}):
        with pytest.raises(ValueError):
            rebuild(run, events + [{**buy, **change}])
    with pytest.raises(ValueError, match="Duplicate Fill"):
        rebuild(run, events + [buy, {**buy, "id": "another", "sequence": 2}])
    with pytest.raises(ValueError, match="policies"):
        rebuild({**run, "accounting_policy": "new"}, events)


def test_late_fill_uses_economic_order_and_append_only_replacements() -> None:
    run, events = ledger()
    later = entry("later", 1, price="20", day=4)
    later["posting"] = post_fill(later["fill"], 0, "0")
    earlier = entry("earlier", 2, price="10", day=2)
    # Two buys have no realized cost allocation; aggregate is invariant to arrival order.
    earlier["posting"] = canonical_postings(events + [later, earlier])["earlier"]
    events.extend([later, earlier])
    projected = rebuild(run, events)
    assert projected["confirmed_cash"] == "999700"
    position = next(iter(projected["positions"].values()))
    assert position["shares"] == 20 and position["total_cost"] == "300"
