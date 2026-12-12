"""Closed Genesis reducer. It projects facts; it grants no write authority."""

from trading_system.portfolio.contracts import GenesisFact, PortfolioStateV0, StateRef
from trading_system.portfolio.corporate_action.infrastructure import (
    CorporateActionBlocked as CorporateActionBlocked,
)
from trading_system.portfolio.corporate_action.infrastructure import (
    GuardedCorporateActionWrite as GuardedCorporateActionWrite,
)


def rebuild_genesis(
    portfolio_run_id: str, environment: str, facts: tuple[GenesisFact, ...]
) -> PortfolioStateV0:
    if len(facts) != 1:
        raise ValueError("Genesis requires exactly one opening cash fact")
    fact = facts[0]
    # Revalidate even model_construct/model_copy objects at this public boundary.
    fact = GenesisFact.model_validate(fact.model_dump())
    if fact.portfolio_run_id != portfolio_run_id or fact.environment != environment:
        raise ValueError("Ledger belongs to another PortfolioRun/environment")
    return PortfolioStateV0(
        contract_version="portfolio.state@1",
        state_ref=StateRef(object_id=portfolio_run_id, version=0),
        portfolio_run_id=portfolio_run_id,
        environment=fact.environment,
        portfolio_mode="SHADOW",
        owner="PORTFOLIO",
        source="LEDGER_PROJECTION",
        reducer_version="portfolio.genesis.reducer@1",
        ledger_event_ids=(fact.ledger_event_id,),
        currency="CNY",
        confirmed_cash=fact.cash_delta,
        positions=(),
        as_of=fact.recorded_at,
    )
