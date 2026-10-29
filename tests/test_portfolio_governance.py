"""T12 independent engineering: explicit arbitrary test vectors, no adopted sizing policy."""

from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.test_governance import ACTOR
from tests.test_governance import governance_env as governance_env
from tests.test_governance import setup as setup
from trading_system.governance.infrastructure import GovernanceStore
from trading_system.governance.portfolio.infrastructure import PortfolioPolicyStore
from trading_system.governance.portfolio_policy import FAMILY, METHOD, PortfolioConstraintParameters
from trading_system.platform.secrets import SecretRedactor
from trading_system.workflow.contracts import WorkflowConflict
from trading_system.workflow.infrastructure import PostgresRuntime

pytestmark = pytest.mark.integration


def parameters(value: str = "0.25") -> PortfolioConstraintParameters:
    # Arbitrary independent module vector, not the pending 10/10/90 proposal.
    return PortfolioConstraintParameters(
        provenance="SYNTHETIC_TEST",
        operator="TEST:operator",
        declaration="SYNTHETIC_CONSTRAINTS_ONLY_NOT_INVESTMENT_POLICY",
        max_instrument_fraction=value,
        max_risk_asset_fraction="0.50",
        min_cash_fraction="0.50",
    )


def cap_for(engine: Engine, scope: GovernanceStore) -> PortfolioPolicyStore:
    return PortfolioPolicyStore(engine, scope.cas, "TEST", SecretRedactor())


def install(cap: PortfolioPolicyStore) -> tuple[str, dict[str, Any]]:
    version = str(uuid4())
    cap.register(version, parameters(), method=METHOD, **ACTOR)
    cap.approve_test(version, **ACTOR)
    head = cap.head()
    assert head is not None
    return version, cap.activate_test(version, expected_generation=head.generation, **ACTOR)


def test_family_versions_freeze_and_revoked_history(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, scope, _ = setup
    cap = cap_for(engine, scope)
    scope_before = scope.head()
    version, ref = install(cap)
    with engine.begin() as c:
        first = cap.freeze_portfolio(c, ref)
    assert first["parameters"] == parameters().model_dump(mode="json")
    assert first["policy_version_ref"] == {"object_id": FAMILY, "version": version}
    _, newer = install(cap)
    with engine.begin() as c:
        assert cap.read_portfolio(c, ref) == first
        with pytest.raises(ValueError, match="exact active"):
            cap.freeze_portfolio(c, ref)
        assert cap.freeze_portfolio(c, newer)["policy_snapshot_ref"] == newer
    head = cap.head()
    assert head is not None
    cap.revoke_test(version, expected_generation=head.generation, **ACTOR)
    with engine.begin() as c:
        with pytest.raises(ValueError, match="Revoked"):
            cap.read_portfolio(c, ref)
        assert cap.read_portfolio(c, ref, historical=True) == first
    assert scope.head() == scope_before  # distinct family head and immutable history


def test_policy_idempotency_conflict_and_expected_head(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, scope, _ = setup
    cap = cap_for(engine, scope)
    version, ref = install(cap)
    cap.register(version, parameters(), method=METHOD, **ACTOR)
    with pytest.raises(WorkflowConflict, match="content conflict"):
        cap.register(version, parameters("0.20"), method=METHOD, **ACTOR)
    with pytest.raises(WorkflowConflict, match="expected base"):
        cap.activate_test(version, expected_generation=-1, **ACTOR)
    with engine.begin() as c:
        assert cap.read_portfolio(c, ref)["parameters"] == parameters().model_dump(mode="json")
        for invalid in ({**ref, "version": "latest"}, {**ref, "extra": True}):
            with pytest.raises(ValueError, match="Exact"):
                cap.read_portfolio(c, invalid)


def test_family_does_not_consume_scope_snapshot(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    from tests.test_governance import install as install_scope

    engine, scope, _ = setup
    install_scope(engine, scope)
    head = scope.head()
    assert head is not None and head.policy_snapshot_ref is not None
    cap = cap_for(engine, scope)
    install(cap)
    ref = {"object_id": head.policy_snapshot_ref.object_id, "version": "1"}
    with engine.begin() as c, pytest.raises(ValueError, match="snapshot unavailable"):
        cap.read_portfolio(c, ref)


def test_existing_append_only_guard_covers_new_family(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, scope, _ = setup
    cap = cap_for(engine, scope)
    version, _ = install(cap)
    with pytest.raises(DBAPIError), engine.begin() as c:
        c.execute(
            text("DELETE FROM governance.versions WHERE family=:f AND version=:v"),
            {"f": FAMILY, "v": version},
        )


def test_untrusted_construct_cannot_register_policy(
    setup: tuple[Engine, GovernanceStore, PostgresRuntime],
) -> None:
    engine, scope, _ = setup
    cap = cap_for(engine, scope)
    forged = parameters().model_copy(update={"max_instrument_fraction": Decimal("NaN")})
    with pytest.raises(ValueError):
        cap.register(str(uuid4()), forged, method=METHOD, **ACTOR)
