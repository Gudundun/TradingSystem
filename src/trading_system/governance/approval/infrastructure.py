"""Reuse Governance's existing TEST policy lifecycle, CAS and revocation fencing."""

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Engine, text

from trading_system.governance.approval_policy import FAMILY, METHOD, ApprovalParameters
from trading_system.governance.infrastructure import PolicyLifecycle, connection
from trading_system.platform.cas import LocalCAS
from trading_system.platform.secrets import SecretRedactor


class ApprovalPolicyStore(PolicyLifecycle[ApprovalParameters]):
    def __init__(
        self, engine: Engine, cas: LocalCAS, environment: str, redactor: SecretRedactor
    ) -> None:
        super().__init__(
            engine,
            cas,
            environment,
            {METHOD: True},
            redactor,
            family="ApprovalPolicy",
            parameter_type=ApprovalParameters,
        )

    def read_approval(
        self,
        transaction: object,
        ref: dict[str, Any],
        *,
        historical: bool = False,
        admission: bool = False,
    ) -> dict[str, Any]:
        c = connection(transaction)
        head = self._head(c)
        if admission and head["snapshot_id"] != ref.get("object_id"):
            raise ValueError("Admission requires exact active ApprovalPolicy")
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
            "policy_snapshot_ref": ref,
            "policy_version_ref": {"object_id": FAMILY, "version": str(row["version"])},
            "method": str(row["method"]),
            "activated_at": activated.astimezone(UTC).isoformat(),
            "parameters": parameters.model_dump(mode="json"),
        }
