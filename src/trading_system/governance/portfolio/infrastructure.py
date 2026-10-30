"""Portfolio policy uses the existing Governance tables, lifecycle and CAS checks."""

from datetime import datetime
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from trading_system.governance.infrastructure import PolicyLifecycle, connection
from trading_system.governance.portfolio_policy import FAMILY, METHOD, PortfolioConstraintParameters
from trading_system.platform.cas import LocalCAS
from trading_system.platform.secrets import SecretRedactor


class PortfolioPolicyStore(PolicyLifecycle[PortfolioConstraintParameters]):
    def __init__(
        self, engine: Engine, cas: LocalCAS, environment: str, redactor: SecretRedactor
    ) -> None:
        super().__init__(
            engine,
            cas,
            environment,
            {METHOD: True, "portfolio-constraint-replanning@2": True},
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
        row, parameters = self._snapshot(c, ref, historical=historical)
        activated = cast(
            datetime,
            c.scalar(
                text("""SELECT e.recorded_at
            FROM governance.snapshots s JOIN governance.events e ON e.id=s.event_id
            WHERE s.id=:id"""),
                {"id": ref["object_id"]},
            ),
        )
        return {
            "activated_at": activated.isoformat(),
            "policy_snapshot_ref": ref,
            "policy_version_ref": {"object_id": FAMILY, "version": str(row["version"])},
            "method": str(row["method"]),
            "parameters": parameters.model_dump(mode="json"),
        }
