"""Pure three-valued crossing over authoritative Owner-returned facts."""

from datetime import datetime, time
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from trading_system.de.application import DailyBar, TradingCalendar
from trading_system.monitoring.contracts import MonitoringSpec, ObservationCommand
from trading_system.monitoring.replay import (
    ReplayCorrection as ReplayCorrection,
)
from trading_system.monitoring.replay import (
    ReplayReceipt as ReplayReceipt,
)
from trading_system.monitoring.replay import (
    ReplayRequest as ReplayRequest,
)
from trading_system.monitoring.replay import (
    replay as replay,
)


def evaluate(
    rule: MonitoringSpec,
    command: ObservationCommand,
    previous: dict[str, Any] | None,
    current: dict[str, Any] | None,
    state: dict[str, Any] | None,
    observed_at: datetime,
    *,
    market_evidence_cutoff: datetime | None = None,
) -> dict[str, Any]:
    if command.cutoff_at > observed_at or not rule.effective_at <= observed_at < rule.expires_at:
        raise ValueError("Observation outside rule/time boundary")
    evidence_cutoff = market_evidence_cutoff or command.cutoff_at
    if evidence_cutoff < command.cutoff_at:
        raise ValueError("Market evidence cutoff precedes the original observation cutoff")
    if state is not None and (
        command.state_ref is None
        or state["state_ref"] != command.state_ref.model_dump()
        or state["portfolio_run_id"] != rule.portfolio_id
        or state["environment"] != "TEST"
        or state["portfolio_mode"] != "SHADOW"
        or state["currency"] != "CNY"
    ):
        raise ValueError("Wrong Portfolio identity or mode")
    if state is not None and datetime.fromisoformat(state["as_of"]) > command.cutoff_at:
        raise ValueError("State follows observation cutoff")
    reasons: list[str] = []
    conditions: list[str] = []
    bars: list[DailyBar | None] = []
    calendar: TradingCalendar | None = None
    prior_input: dict[str, Any] | None = None
    for label, fact in (("previous", previous), ("current", current)):
        if fact is None:
            conditions.append("UNKNOWN")
            bars.append(None)
            reasons.append(label + ":MISSING_MARKET")
            continue
        snapshot = fact["snapshot"]
        request = snapshot["input"]
        if (
            request["pit_mode"] != "SYSTEM_AVAILABLE"
            or not datetime.fromisoformat(request["cutoff_at"])
            <= datetime.fromisoformat(request["requested_as_of"])
            <= evidence_cutoff
            or datetime.fromisoformat(fact["published_at"]) > evidence_cutoff
        ):
            raise ValueError("Invalid PIT or publication time")
        if prior_input is not None and any(
            request[k] != prior_input[k] for k in ("instrument_ref", "rule_ref", "calendar_ref")
        ):
            raise ValueError("Market pair must share exact instrument/rule/calendar")
        prior_input = request
        instrument, _, cal, raw = [m["record"]["data"] for m in snapshot["members"]]
        bar = DailyBar.model_validate(raw)
        calendar = TradingCalendar.model_validate(cal)
        if (
            instrument["symbol"] != rule.instrument
            or instrument["venue"] != "SYNTHETIC"
            or bar.symbol != rule.instrument
            or bar.currency != rule.currency
            or bar.price_basis != rule.price_basis
        ):
            raise ValueError("Wrong synthetic instrument or price basis")
        end = datetime.combine(
            bar.trade_date, time.fromisoformat(rule.session_close), ZoneInfo(calendar.timezone)
        )
        if bar.market_at != end or end > command.cutoff_at:
            raise ValueError("Closed exchange session required")
        bars.append(bar)
        reason = None
        if end < rule.effective_at:
            reason = "RULE_NOT_EFFECTIVE_AT_SESSION"
        elif snapshot["session"]["status"] != "OPEN" or bar.status != "TRADED":
            reason = "NO_VALID_CLOSE"
        elif label == "current" and (observed_at - end).total_seconds() > rule.max_age_seconds:
            reason = "STALE_CLOSE"
        if state is None:
            reason = "MISSING_STATE"
        conditions.append(
            "UNKNOWN" if reason else "TRUE" if Decimal(str(bar.close)) < rule.threshold else "FALSE"
        )
        if reason:
            reasons.append(label + ":" + reason)
    adjacent = False
    if bars[0] is not None and bars[1] is not None and calendar is not None:
        a, b = bars
        assert a is not None and b is not None
        if a.trade_date >= b.trade_date:
            raise ValueError("Market sessions must be strictly ordered")
        opens = [s.day for s in calendar.sessions if s.status == "OPEN"]
        adjacent = any(
            x == a.trade_date and y == b.trade_date for x, y in zip(opens, opens[1:], strict=False)
        )
        if not adjacent:
            reasons.append("MISSING_ADJACENT_SESSION")
            conditions[0] = "UNKNOWN"
    return {
        "conditions": conditions,
        "reasons": reasons,
        "sessions": [None if b is None else b.trade_date.isoformat() for b in bars],
        "transition": "FALSE_TO_TRUE" if adjacent and conditions == ["FALSE", "TRUE"] else None,
    }
