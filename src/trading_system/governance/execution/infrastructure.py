"""Explicit TEST vectors under the existing Governance Owner and locks."""

from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

from trading_system.governance.execution_policy import METHOD, ExecutionParameters
from trading_system.governance.infrastructure import PolicyLifecycle, connection
from trading_system.platform.cas import LocalCAS
from trading_system.platform.secrets import SecretRedactor


class ExecutionPolicyStore(PolicyLifecycle[ExecutionParameters]):
    def __init__(
        self, engine: Engine, cas: LocalCAS, environment: str, redactor: SecretRedactor
    ) -> None:
        super().__init__(
            engine,
            cas,
            environment,
            {METHOD: True},
            redactor,
            family="ExecutionPolicy",
            parameter_type=ExecutionParameters,
        )

    def read_execution(
        self,
        transaction: object,
        ref: dict[str, Any],
        *,
        historical: bool = False,
        admission: bool = False,
    ) -> dict[str, Any]:
        c = connection(transaction)
        head = self._head(c, read_only=True)
        if admission and head["snapshot_id"] != ref.get("object_id"):
            raise ValueError("Exact active ExecutionPolicy required at admission")
        row, parameters = self._snapshot(c, ref, historical=historical)
        return {
            "policy_snapshot_ref": ref,
            "policy_version_ref": {"object_id": "ExecutionPolicy", "version": str(row["version"])},
            "method": str(row["method"]),
            "parameters": parameters.model_dump(mode="json"),
        }

    def assert_budget_available(
        self, transaction: object, ref: dict[str, Any], as_of: datetime
    ) -> None:
        c = connection(transaction)
        activated = c.scalar(
            text("""SELECT e.recorded_at FROM governance.snapshots s
            JOIN governance.events e ON e.id=s.event_id WHERE s.id=:id"""),
            {"id": ref["object_id"]},
        )
        if activated is None or activated > as_of:
            raise ValueError("Budget policy not available at planning cutoff")
