"""Explicit TEST vectors under the existing Governance Owner and locks."""

from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Engine

from trading_system.governance.execution_policy import METHOD, ExecutionParameters
from trading_system.governance.infrastructure import (
    PolicyLifecycle,
    PolicySnapshotReader,
    connection,
)
from trading_system.platform.cas import LocalCAS
from trading_system.platform.secrets import SecretRedactor


class ExecutionPolicyHistoryReader(PolicySnapshotReader[ExecutionParameters]):
    """Exact historical ExecutionPolicy reads without an engine or head lock.

    The reader takes no admission decision and owns no write interface. PC&R
    history replay supplies its own RR/RO transaction and restricted CAS.
    """

    def __init__(self, cas: LocalCAS, environment: str, redactor: SecretRedactor) -> None:
        super().__init__(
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
        if not historical or admission:
            raise ValueError("ExecutionPolicyHistoryReader requires exact historical replay")
        return _execution_policy_content(
            self, connection(transaction), ref, historical=True, exact_event=True
        )

    def assert_budget_available(
        self, transaction: object, ref: dict[str, Any], as_of: datetime
    ) -> None:
        activated = self._activation_time(
            connection(transaction), ref["object_id"], exact_event=True
        )
        if activated is None or activated > as_of:
            raise ValueError("Budget policy not available at planning cutoff")


def _execution_policy_content(
    reader: PolicySnapshotReader[ExecutionParameters],
    c: Connection,
    ref: dict[str, Any],
    *,
    historical: bool,
    exact_event: bool = False,
) -> dict[str, Any]:
    row, parameters = reader._snapshot(c, ref, historical=historical)
    if exact_event and reader._activation_time(c, ref["object_id"], exact_event=True) is None:
        raise ValueError("Policy activation event unavailable")
    return {
        "policy_snapshot_ref": ref,
        "policy_version_ref": {"object_id": "ExecutionPolicy", "version": str(row["version"])},
        "method": str(row["method"]),
        "parameters": parameters.model_dump(mode="json"),
    }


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
        return _execution_policy_content(self, c, ref, historical=historical)

    def assert_budget_available(
        self, transaction: object, ref: dict[str, Any], as_of: datetime
    ) -> None:
        c = connection(transaction)
        activated = self._activation_time(c, ref["object_id"])
        if activated is None or activated > as_of:
            raise ValueError("Budget policy not available at planning cutoff")
