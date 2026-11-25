"""Pure T18 personal-maintenance values; no permission, IO or live identity proof."""

import re
from collections.abc import Mapping
from datetime import UTC
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretBytes,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

GATE_CONTRACT = "t18.personal-maintenance@2"
RELEASE_CONTRACT = "t18.personal-release@2"
Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
GitSHA = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
Identifier = Annotated[str, StringConstraints(min_length=1, pattern=r"^\S(?:.*\S)?$")]
Nonce = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")]
Positive = Annotated[int, Field(gt=0)]
Epoch = Annotated[int, Field(ge=0)]
Timestamp = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]
GateState = Literal["OPEN", "CLOSING", "CLOSED", "MIGRATING", "VERIFYING", "READY_TO_RELEASE"]

_SECRET_FIELDS = frozenset(
    {"password", "secret", "api_key", "access_token", "credentials", "connection_string", "dsn"}
)
_SECRET_VALUE = re.compile(
    r"(?i)(?:\b(?:password|passwd|secret|api[_-]?key|access[_-]?token)\s*[:=]"
    r"|\bbearer\s+\S|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:postgres(?:ql)?(?:\+\w+)?|https?)://[^\s/@]+:[^\s/@]+@)"
)


def reject_secret_shapes(value: object) -> None:
    """Reject known credential shapes, never claim arbitrary secret detection."""
    if isinstance(value, (SecretStr, SecretBytes)):
        raise ValueError("Secret values are not maintenance evidence")
    if isinstance(value, Mapping):
        for key, member in value.items():
            if isinstance(key, str) and key.lower() in _SECRET_FIELDS:
                raise ValueError("Credential fields are forbidden")
            reject_secret_shapes(member)
    elif isinstance(value, (list, tuple)):
        for member in value:
            reject_secret_shapes(member)
    elif isinstance(value, str) and _SECRET_VALUE.search(value):
        raise ValueError("Credential-shaped values are forbidden")


class MaintenanceValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    @model_validator(mode="after")
    def no_credentials(self) -> Self:
        reject_secret_shapes(self.model_dump())
        return self


class ProcessIdentity(MaintenanceValue):
    pid: Positive
    started_at: Timestamp
    principal: Identifier
    code_sha: GitSHA


class RootIdentity(ProcessIdentity):
    workers: tuple[ProcessIdentity, ...]

    @model_validator(mode="after")
    def unique_workers(self) -> Self:
        ids = [self.pid, *(worker.pid for worker in self.workers)]
        if len(ids) != len(set(ids)):
            raise ValueError("Process group contains duplicate process identities")
        return self


class DatabaseIdentity(MaintenanceValue):
    name: Identifier
    oid: Positive
    app_role: Identifier


class ClusterIdentity(MaintenanceValue):
    system_identifier: Annotated[str, StringConstraints(pattern=r"^[0-9]+$")]
    data_directory: Identifier
    host: Literal["127.0.0.1", "::1", "localhost"]
    port: Annotated[int, Field(ge=1, le=65535)]

    @field_validator("data_directory")
    @classmethod
    def absolute_directory(cls, value: str) -> str:
        return absolute_path(value)


def absolute_path(value: str) -> str:
    """Syntax only: deliberately do not resolve, stat or open a path."""
    path = PureWindowsPath(value) if PureWindowsPath(value).drive else PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("An absolute path without parent traversal is required")
    if isinstance(path, PureWindowsPath) and str(path.drive).startswith("\\\\"):
        raise ValueError("Remote storage is unsupported")
    return value


class CASIdentity(MaintenanceValue):
    root: Identifier
    file_identity: Identifier
    nonce: Nonce

    @field_validator("root")
    @classmethod
    def absolute_root(cls, value: str) -> str:
        return absolute_path(value)


class ResourceIdentity(MaintenanceValue):
    environment: Literal["TEST"]
    incarnation: Nonce
    database: DatabaseIdentity
    cluster: ClusterIdentity
    cas: CASIdentity


class BackendIdentity(MaintenanceValue):
    pid: Positive
    started_at: Timestamp
    session_user: Identifier
    database_oid: Positive
    cluster_system_identifier: Annotated[str, StringConstraints(pattern=r"^[0-9]+$")]


class RuntimeSession(MaintenanceValue):
    nonce: Nonce | None
    root_process_identity: RootIdentity | None
    backend_identity: BackendIdentity | None
    start_epoch: Epoch | None
    state: Literal["NONE", "ACTIVE", "CLEAN"]
    outcome: Literal["COMPLETED", "RECONCILED"] | None
    verification_hash: Hash | None

    @model_validator(mode="after")
    def valid_shape(self) -> Self:
        members = (self.nonce, self.root_process_identity, self.backend_identity, self.start_epoch)
        if self.state == "NONE":
            if any(value is not None for value in (*members, self.outcome, self.verification_hash)):
                raise ValueError("Initial NONE cannot carry a prior session")
        elif any(value is None for value in members):
            raise ValueError("A started session requires all bound identities")
        elif self.state == "ACTIVE":
            if self.outcome is not None or self.verification_hash is not None:
                raise ValueError("ACTIVE cannot assert completion")
        elif self.outcome is None or (
            (self.outcome == "RECONCILED") != (self.verification_hash is not None)
        ):
            raise ValueError("CLEAN requires COMPLETED or verified RECONCILED")
        return self


class EvidenceRef(MaintenanceValue):
    kind: Literal["INSTALL", "COMPATIBILITY", "RECOVERY_VERIFY", "RELEASE_VERIFY"]
    sha256: Hash


class GateSnapshot(MaintenanceValue):
    gate_contract: Literal["t18.personal-maintenance@2"]
    state: GateState
    epoch: Epoch
    resource: ResourceIdentity
    operation_id: Nonce | None
    from_release_hash: Hash | None
    to_release_hash: Hash | None
    last_verified_hash: Hash | None
    runtime_session: RuntimeSession

    @model_validator(mode="after")
    def bound_session(self) -> Self:
        session = self.runtime_session
        backend = session.backend_identity
        if backend is not None and (
            backend.database_oid != self.resource.database.oid
            or backend.cluster_system_identifier != self.resource.cluster.system_identifier
        ):
            raise ValueError("Session backend belongs to a different resource")
        if session.start_epoch is not None and session.start_epoch > self.epoch:
            raise ValueError("Session cannot originate in a future epoch")
        if self.state in {"OPEN", "READY_TO_RELEASE"} and (
            self.to_release_hash is None or self.last_verified_hash is None
        ):
            raise ValueError("OPEN/READY requires release and verification references")
        return self


class ClosingRef(MaintenanceValue):
    resource: ResourceIdentity
    from_epoch: Epoch
    to_epoch: Epoch
    release_hash: Hash

    @model_validator(mode="after")
    def direct_transition(self) -> Self:
        if self.to_epoch != self.from_epoch + 1:
            raise ValueError("CLOSING must directly follow the admitted OPEN epoch")
        return self


def session_end_matches(
    gate: GateSnapshot,
    *,
    resource: ResourceIdentity,
    nonce: str,
    root: RootIdentity,
    backend: BackendIdentity,
    closing: ClosingRef | None,
) -> bool:
    """Pure structural prerequisite only; not proof of live locks or drained writers."""
    gate = GateSnapshot.model_validate(gate.model_dump())
    session = gate.runtime_session
    if (
        gate.resource != resource
        or session.state != "ACTIVE"
        or session.nonce != nonce
        or session.root_process_identity != root
        or session.backend_identity != backend
    ):
        return False
    if gate.state == "OPEN":
        return gate.epoch == session.start_epoch and closing is None
    if gate.state != "CLOSING" or closing is None:
        return False
    closing = ClosingRef.model_validate(closing.model_dump())
    return (
        closing.resource == resource
        and closing.from_epoch == session.start_epoch
        and closing.to_epoch == gate.epoch
        and closing.release_hash == gate.to_release_hash
    )
