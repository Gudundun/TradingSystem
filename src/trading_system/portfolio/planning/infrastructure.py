"""Portfolio PlanningSnapshot Owner. Lock the Run before observing operational effects."""

from datetime import UTC, datetime
from fractions import Fraction
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from trading_system.de.application import DailyBar, Instrument, TradingCalendar, TradingRuleProfile
from trading_system.portfolio.ledger.infrastructure import (
    checked,
    current,
    digest,
    encoded,
    has_run,
)
from trading_system.portfolio.planning_contracts import ExposureReader, StateProjectionReader
from trading_system.portfolio.projection import money
from trading_system.workflow.contracts import WorkflowConflict


class PlanningSnapshotHistoryReader:
    """Exact PlanningSnapshot history on a caller-owned transaction.

    The reader owns no engine, opens no connection and exposes no write method.
    It is constructible with :class:`PortfolioHistoryReader` and the real
    :class:`MarketCapability`, while the production :class:`PlanningStore` keeps
    enrollment/context checks, transaction boundaries and snapshot creation.
    """

    def __init__(self, states: StateProjectionReader, markets: Any) -> None:
        self.states, self.markets = states, markets

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        if set(ref) != {"object_id", "version"} or ref["version"] != "1":
            raise ValueError("Exact PlanningSnapshot required")
        row = (
            c.execute(
                text("SELECT * FROM portfolio.planning_snapshots WHERE id=:id"),
                {"id": ref["object_id"]},
            )
            .mappings()
            .one()
        )
        body = checked(row)
        if (
            digest(body) != ref["object_id"]
            or self.states.read(c, body["state"]["state_ref"]) != body["state"]
        ):
            raise ValueError("PlanningSnapshot State/identity mismatch")
        if self.markets.read_snapshot(c, body["market"]["snapshot_ref"]) != body["market"]:
            raise ValueError("PlanningSnapshot market mismatch")
        return body


class PlanningStore(PlanningSnapshotHistoryReader):
    def __init__(
        self, engine: Engine, states: StateProjectionReader, markets: Any, effects: ExposureReader
    ) -> None:
        super().__init__(states, markets)
        self.engine, self.effects = engine, effects

    def _context(self, c: Connection, identity: str) -> dict[str, Any]:
        observed = self.effects.operational(c, identity)
        if observed["status"] != "KNOWN":
            raise ValueError("UNKNOWN_EXPOSURE")
        receipts = set(
            c.scalars(
                text("SELECT fill_id FROM portfolio.accounting_receipts WHERE run_id=:id"),
                {"id": identity},
            )
        )
        fills = {r["execution_ref"]["object_id"] for r in observed["fills"]}
        if not receipts <= fills:
            raise ValueError("RECONCILIATION_CONFLICT")
        if receipts != fills:
            raise ValueError("CONFIRMED_EFFECT_PENDING_LEDGER")
        if observed["pending_authorizations"]:
            raise ValueError("KNOWN_PENDING_EXPOSURE")
        return {
            "contract_version": "portfolio.operational-context@1",
            "owner": "PORTFOLIO",
            "status": "NONE_CONFIRMED",
            "reserved_cash": "0",
            "fill_ids": sorted(fills),
        }

    def _now(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)

    def create(
        self, state_ref: dict[str, Any], market_ref: dict[str, Any], as_of: datetime
    ) -> dict[str, Any]:
        if as_of.utcoffset() is None:
            raise ValueError("Aware planning cutoff required")
        with self.engine.begin() as c:
            if not has_run(c, str(state_ref.get("object_id", ""))):
                raise ValueError("Explicit T16 Run enrollment required")
            current(c, state_ref, planning=True)
            state = self.states.read(c, state_ref)
            context = self._context(c, state_ref["object_id"])
            market = self.markets.read_snapshot(c, market_ref)
            snapshot = market["snapshot"]
            members = snapshot["members"]
            instrument = Instrument.model_validate(members[0]["record"]["data"])
            rule = TradingRuleProfile.model_validate(members[1]["record"]["data"])
            calendar = TradingCalendar.model_validate(members[2]["record"]["data"])
            bar = DailyBar.model_validate(members[3]["record"]["data"])
            now = self._now(c)
            times = [
                state["as_of"],
                market["published_at"],
                snapshot["input"]["cutoff_at"],
                snapshot["input"]["requested_as_of"],
            ]
            for member in members:
                times.append(member["system_available_at"])
                available = member["record"]["provenance"]["available_at"]
                if available is None:
                    raise ValueError("Unknown planning price availability")
                times.append(available)
            if as_of > now or any(datetime.fromisoformat(t) > as_of for t in times):
                raise ValueError("Planning input unavailable at cutoff")
            if (
                not snapshot["fixture"]
                or instrument.symbol != "002594.SZ"
                or bar.symbol != instrument.symbol
                or bar.close is None
                or bar.status != "TRADED"
                or bar.price_basis != "UNADJUSTED"
                or calendar.session(bar.trade_date).status != "OPEN"
                or snapshot["input"]["purpose"] != "TRADING_ACCOUNTING"
                or state["environment"] != "TEST"
                or state["portfolio_mode"] != "SHADOW"
                or state["currency"] != instrument.currency
                or Fraction(bar.close) % Fraction(rule.price_tick)
            ):
                raise ValueError("Unsupported legal planning valuation")
            positions = state["positions"]
            held = 0
            if positions:
                if not isinstance(positions, dict) or len(positions) != 1:
                    raise ValueError("Single instrument planning only")
                position = next(iter(positions.values()))
                if position["instrument_ref"] != snapshot["input"]["instrument_ref"]:
                    raise ValueError("Exact held instrument mismatch")
                held = position["shares"]
            value = Fraction(bar.close) * held
            body = {
                "contract_version": "portfolio.planning-snapshot@1",
                "owner": "PORTFOLIO",
                "state": state,
                "market": market,
                "operational_context": context,
                "held_shares": held,
                "price": str(bar.close),
                "market_value": money(value),
                "confirmed_cash": state["confirmed_cash"],
                "available_cash": state["confirmed_cash"],
                "equity": money(Fraction(state["confirmed_cash"]) + value),
                "as_of": as_of.astimezone(UTC).isoformat(),
                "created_at": now.isoformat(),
            }
            identity = digest(body)
            c.execute(
                text("""INSERT INTO portfolio.planning_snapshots VALUES
                (:id,CAST(:body AS jsonb),:hash) ON CONFLICT DO NOTHING"""),
                {"id": identity, "body": encoded(body), "hash": identity},
            )
            return {"object_id": identity, "version": "1"}

    def assert_current(self, transaction: object, ref: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        body = self.read_snapshot(c, ref)
        current(c, body["state"]["state_ref"], planning=True)
        if self._context(c, body["state"]["state_ref"]["object_id"]) != body["operational_context"]:
            raise WorkflowConflict("Planning operational context advanced")
