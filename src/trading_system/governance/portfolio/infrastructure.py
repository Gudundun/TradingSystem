"""Portfolio policy uses the existing Governance tables, lifecycle and CAS checks."""

from typing import Any

from sqlalchemy import Connection, Engine

from trading_system.governance.infrastructure import (
    PolicyLifecycle,
    PolicySnapshotReader,
    connection,
)
from trading_system.governance.portfolio_policy import FAMILY, METHOD, PortfolioConstraintParameters
from trading_system.platform.cas import LocalCAS
from trading_system.platform.secrets import SecretRedactor

_EVALUATORS = {METHOD: True, "portfolio-constraint-replanning@2": True}


class PortfolioPolicyHistoryReader(PolicySnapshotReader[PortfolioConstraintParameters]):
    """Exact historical PortfolioConstraintPolicy reads on a caller-owned transaction.

    The reader owns no engine, opens no connection and takes no family head
    lock, so PC&R history replay can run inside its existing RR/RO transaction
    and restricted CAS. The production store keeps the live FOR SHARE gate.
    """

    def __init__(self, cas: LocalCAS, environment: str, redactor: SecretRedactor) -> None:
        super().__init__(
            cas,
            environment,
            _EVALUATORS,
            redactor,
            family=FAMILY,
            parameter_type=PortfolioConstraintParameters,
        )

    def read_portfolio(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        if not historical:
            raise ValueError("PortfolioPolicyHistoryReader requires exact historical replay")
        return _portfolio_policy_content(
            self, connection(transaction), ref, historical=True, exact_event=True
        )


def _portfolio_policy_content(
    reader: PolicySnapshotReader[PortfolioConstraintParameters],
    c: Connection,
    ref: dict[str, Any],
    *,
    historical: bool,
    exact_event: bool = False,
) -> dict[str, Any]:
    row, parameters = reader._snapshot(c, ref, historical=historical)
    activated = reader._activation_time(c, ref["object_id"], exact_event=exact_event)
    if activated is None:
        raise ValueError("Policy activation event unavailable")
    return {
        "activated_at": activated.isoformat(),
        "policy_snapshot_ref": ref,
        "policy_version_ref": {"object_id": FAMILY, "version": str(row["version"])},
        "method": str(row["method"]),
        "parameters": parameters.model_dump(mode="json"),
    }


class PortfolioPolicyStore(PolicyLifecycle[PortfolioConstraintParameters]):
    def __init__(
        self, engine: Engine, cas: LocalCAS, environment: str, redactor: SecretRedactor
    ) -> None:
        super().__init__(
            engine,
            cas,
            environment,
            _EVALUATORS,
            redactor,
            family=FAMILY,
            parameter_type=PortfolioConstraintParameters,
        )

    def freeze_portfolio(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        c = connection(transaction)
        head = self._head(c, read_only=True)
        if head["snapshot_id"] != ref.get("object_id"):
            raise ValueError("Admission requires the exact active PortfolioConstraintPolicy")
        return self.read_portfolio(c, ref)

    def read_portfolio(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]:
        c: Connection = connection(transaction)
        self._head(c, read_only=True)  # fences lifecycle changes through the caller's transaction
        return _portfolio_policy_content(self, c, ref, historical=historical)
