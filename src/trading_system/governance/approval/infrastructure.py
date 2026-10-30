"""Reuse Governance's existing TEST policy lifecycle, CAS and revocation fencing."""

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Engine, text

from trading_system.governance.approval_policy import FAMILY, METHOD, ApprovalParameters
from trading_system.governance.infrastructure import PolicyLifecycle, connection
from trading_system.governance.target_approval_policy import (
    REPLANNING_METHOD,
    TARGET_METHOD,
    ReplanningApprovalParameters,
    TargetApprovalParameters,
)
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.secrets import SecretRedactor


class ApprovalPolicyStore(PolicyLifecycle[ApprovalParameters]):
    def __init__(
        self, engine: Engine, cas: LocalCAS, environment: str, redactor: SecretRedactor
    ) -> None:
        super().__init__(
            engine,
            cas,
            environment,
            {METHOD: True, TARGET_METHOD: True, REPLANNING_METHOD: True},
            redactor,
            family="ApprovalPolicy",
            parameter_type=ApprovalParameters,
        )

    def _parameters(self, row: Any) -> ApprovalParameters:
        import hashlib

        raw = self.cas.read(str(row["parameter_key"]))
        if hashlib.sha256(raw).hexdigest() != row["parameter_hash"]:
            raise IntegrityError("Approval Policy parameter hash mismatch")
        if row["method"] == REPLANNING_METHOD:
            return ReplanningApprovalParameters.model_validate_json(raw)
        if row["method"] == TARGET_METHOD:
            return TargetApprovalParameters.model_validate_json(raw)
        return ApprovalParameters.model_validate_json(raw)

    def register(
        self, version: str, parameters: ApprovalParameters, *, method: str, actor: str, reason: str
    ) -> None:
        if (method in {TARGET_METHOD, REPLANNING_METHOD}) != isinstance(
            parameters, TargetApprovalParameters
        ):
            raise ValueError("Explicit matching target-opening Policy parameters required")
        if (method == REPLANNING_METHOD) != isinstance(parameters, ReplanningApprovalParameters):
            raise ValueError("Explicit matching replanning permission parameters required")
        super().register(version, parameters, method=method, actor=actor, reason=reason)

    def read_approval(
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


class TargetApprovalPolicyStore(ApprovalPolicyStore):
    def __init__(
        self, engine: Engine, cas: LocalCAS, environment: str, redactor: SecretRedactor
    ) -> None:
        PolicyLifecycle.__init__(
            self,
            engine,
            cas,
            environment,
            {TARGET_METHOD: True},
            redactor,
            family="ApprovalPolicy",
            parameter_type=TargetApprovalParameters,
        )


class ReplanningApprovalPolicyStore(ApprovalPolicyStore):
    def __init__(
        self, engine: Engine, cas: LocalCAS, environment: str, redactor: SecretRedactor
    ) -> None:
        PolicyLifecycle.__init__(
            self,
            engine,
            cas,
            environment,
            {REPLANNING_METHOD: True},
            redactor,
            family="ApprovalPolicy",
            parameter_type=ReplanningApprovalParameters,
        )
