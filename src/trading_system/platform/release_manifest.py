"""In-memory T18 release claims and comparison, never runtime collection/admission."""

import json
import math
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self

from pydantic import Field, field_validator, model_validator

from trading_system.platform.maintenance_contracts import (
    EvidenceRef,
    GitSHA,
    Hash,
    Identifier,
    MaintenanceValue,
    Nonce,
    Positive,
    ResourceIdentity,
    Timestamp,
    reject_secret_shapes,
)
from trading_system.platform.recovery_contracts import canonical_bytes as _canonical_bytes
from trading_system.platform.recovery_contracts import canonical_digest as _canonical_digest


def _json_value(value: object) -> object:
    if value is None or type(value) in {bool, int, str}:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, Mapping):
        if any(type(key) is not str for key in value):
            raise ValueError("JSON keys must be strings")
        return {key: _json_value(member) for key, member in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(member) for member in value]
    raise ValueError("Only finite JSON data is supported")


def canonical_bytes(value: object) -> bytes:
    """Reuse the A canonical algorithm, restricted to non-secret finite JSON."""
    reject_secret_shapes(value)
    return _canonical_bytes(_json_value(value))


def canonical_digest(value: object) -> str:
    reject_secret_shapes(value)
    return _canonical_digest(_json_value(value))


def decode_document(payload: str) -> dict[str, Any]:
    """Decode an already supplied string; no files, duplicate keys or nonfinite numbers."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON member")
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise ValueError("Nonfinite JSON number")

    value = json.loads(payload, object_pairs_hook=unique, parse_constant=invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("A JSON object is required")
    canonical_bytes(value)
    return value


class ContractEntry(MaintenanceValue):
    name: Identifier
    version: Identifier
    definition_hash: Hash


class WorkflowEntry(MaintenanceValue):
    definition: Identifier
    operation: Identifier
    input_contract: Identifier
    handler_identity: Identifier
    definition_hash: Hash


class PromptEntry(MaintenanceValue):
    name: Identifier
    version: Identifier
    template_hash: Hash


class RoutingParameters(MaintenanceValue):
    temperature: Annotated[str, Field(pattern=r"^(?:[01](?:\.[0-9]+)?|2(?:\.0+)?)$")]
    max_tokens: Positive
    seed: int | None


class ModelRouting(MaintenanceValue):
    version: Identifier
    provider: Identifier
    model: Identifier
    parameters: RoutingParameters


class PolicyRef(MaintenanceValue):
    kind: Identifier
    object_id: Identifier
    version: Identifier
    definition_hash: Hash
    applies_when: Identifier


class ConfigProfile(MaintenanceValue):
    identity: Identifier
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]
    resource: ResourceIdentity


class Toolchain(MaintenanceValue):
    python: Identifier
    postgres: Identifier
    pg_dump: Identifier
    pg_restore: Identifier
    uv: Identifier
    lock_sha256: Hash
    support_catalog_hash: Hash


class MigrationEntry(MaintenanceValue):
    revision: Identifier
    parent: Identifier | None
    source_sha256: Hash


class RecoveryRef(MaintenanceValue):
    set_id: Nonce
    original_manifest_hash: Hash
    original_code_sha: GitSHA
    source: ResourceIdentity
    bound_resource: ResourceIdentity
    schema_revision: Identifier
    verification: EvidenceRef

    @model_validator(mode="after")
    def recovery_evidence(self) -> Self:
        if self.verification.kind != "RECOVERY_VERIFY":
            raise ValueError("Recovery requires its original recovery verification reference")
        return self


class CompatibilityEvidence(MaintenanceValue):
    from_release_hash: Hash | None
    nonterminal_inventory_hash: Hash
    evidence: EvidenceRef
    result: Literal["PASS", "BLOCKED", "UNKNOWN"]
    reason: Identifier

    @model_validator(mode="after")
    def no_final_verification_cycle(self) -> Self:
        if self.evidence.kind != "COMPATIBILITY":
            raise ValueError("Manifest cannot embed its later release verification")
        return self


class NotApplicable(MaintenanceValue):
    catalog: Literal["workflows", "prompts", "model_routing", "policy_refs"]
    reason: Literal["NO_INSTALLED_COMPONENT"]
    evidence_hash: Hash


class CatalogCoverage(MaintenanceValue):
    contracts: Literal[True]
    workflows: Literal[True]
    prompts: Literal[True]
    model_routing: Literal[True]
    policy_refs: Literal[True]
    config: Literal[True]
    toolchain: Literal[True]

    @field_validator("*", mode="before")
    @classmethod
    def literal_boolean(cls, value: Any) -> Any:
        if type(value) is not bool:
            raise ValueError("Coverage must be a literal boolean")
        return value


class ReleaseContents(MaintenanceValue):
    manifest_version: Literal["t18.personal-release@2"]
    gate_contract: Literal["t18.personal-maintenance@2"]
    release_id: Nonce
    operation_id: Nonce
    environment: Literal["TEST"]
    created_at: Timestamp
    code_commit: GitSHA
    code_tree: GitSHA
    tested_sha: GitSHA
    worktree_clean: Literal[True]
    observed_schema_revision: Identifier
    target_revision: Identifier
    migration_chain: tuple[MigrationEntry, ...]
    contracts: tuple[ContractEntry, ...]
    workflows: tuple[WorkflowEntry, ...]
    prompts: tuple[PromptEntry, ...]
    model_routing: ModelRouting | None
    policy_refs: tuple[PolicyRef, ...]
    not_applicable: tuple[NotApplicable, ...]
    config_profile: ConfigProfile
    toolchain: Toolchain
    backup_required: bool
    backup_reason: Literal["EMPTY_AUTHORITY", "AUTHORITY_PRESENT"]
    recovery_refs: tuple[RecoveryRef, ...]
    compatibility: CompatibilityEvidence
    completeness: CatalogCoverage

    @field_validator("worktree_clean", mode="before")
    @classmethod
    def clean_boolean(cls, value: Any) -> Any:
        if type(value) is not bool:
            raise ValueError("Clean claim must be a literal boolean")
        return value

    @model_validator(mode="after")
    def exact_catalogs(self) -> Self:
        if not self.contracts:
            raise ValueError("Contract inventory cannot be absent")
        keys: dict[str, list[tuple[str, ...]]] = {
            "contracts": [(entry.name, entry.version) for entry in self.contracts],
            "workflows": [(entry.definition, entry.operation) for entry in self.workflows],
            "prompts": [(entry.name, entry.version) for entry in self.prompts],
            "policy_refs": [
                (entry.kind, entry.object_id, entry.version) for entry in self.policy_refs
            ],
            "not_applicable": [(entry.catalog,) for entry in self.not_applicable],
            "recovery_refs": [(entry.set_id,) for entry in self.recovery_refs],
        }
        for name, identities in keys.items():
            if len(identities) != len(set(identities)):
                raise ValueError("Duplicate inventory identity")
            entries = getattr(self, name)
            ordered = tuple(entry for _, entry in sorted(zip(identities, entries, strict=True)))
            object.__setattr__(self, name, ordered)
        absent = {entry.catalog for entry in self.not_applicable}
        for name in ("workflows", "prompts", "model_routing", "policy_refs"):
            if (not getattr(self, name)) != (name in absent):
                raise ValueError("Empty inventory requires exact fixed-rule N/A evidence")
        chain = self.migration_chain
        if not chain or chain[0].parent is not None:
            raise ValueError("Complete migration chain must start at its root")
        revisions: set[str] = set()
        previous: str | None = None
        for entry in chain:
            if entry.parent != previous or entry.revision in revisions:
                raise ValueError("Migration chain must be a unique ordered single head")
            revisions.add(entry.revision)
            previous = entry.revision
        if self.target_revision != previous or (
            self.observed_schema_revision != "empty"
            and self.observed_schema_revision not in revisions
        ):
            raise ValueError("Observed/target revision is outside the declared chain")
        if self.backup_required != (self.backup_reason == "AUTHORITY_PRESENT") or (
            bool(self.recovery_refs) != self.backup_required
        ):
            raise ValueError("Authority requires explicit backup references; empty has none")
        resource = self.config_profile.resource
        if any(ref.bound_resource != resource for ref in self.recovery_refs):
            raise ValueError("Recovery reference binds a different resource or incarnation")
        return self


_COMBINATION_EXCLUDED = frozenset(
    {
        "release_id",
        "operation_id",
        "created_at",
        "compatibility",
        "manifest_hash",
        "combination_hash",
    }
)


def _contents(value: ReleaseContents) -> ReleaseContents:
    # Revalidate even model_copy(update=...) and nested caller-owned model instances.
    data = value.model_dump()
    data.pop("manifest_hash", None)
    data.pop("combination_hash", None)
    return ReleaseContents.model_validate(data)


def combination_payload(value: ReleaseContents) -> dict[str, Any]:
    return _contents(value).model_dump(mode="json", exclude=set(_COMBINATION_EXCLUDED))


class ReleaseManifest(ReleaseContents):
    manifest_hash: Hash
    combination_hash: Hash

    @model_validator(mode="after")
    def intact_hashes(self) -> Self:
        data = self.model_dump(mode="json", exclude={"manifest_hash"})
        if (
            canonical_digest(data) != self.manifest_hash
            or canonical_digest(combination_payload(self)) != self.combination_hash
        ):
            raise ValueError("Release digest mismatch")
        refs = [self.compatibility.evidence.sha256, self.compatibility.from_release_hash]
        refs.extend(ref.verification.sha256 for ref in self.recovery_refs)
        if self.manifest_hash in refs:
            raise ValueError("Release evidence cannot refer to its own release digest")
        return self


def seal_release(contents: ReleaseContents) -> ReleaseManifest:
    """Hash validated claims. This does not attest to observation, testing or admission."""
    value = _contents(contents)
    data = value.model_dump(mode="json")
    data["combination_hash"] = canonical_digest(combination_payload(value))
    data["manifest_hash"] = canonical_digest(data)
    return ReleaseManifest.model_validate_json(canonical_bytes(data))


def parse_release(payload: str) -> ReleaseManifest:
    data = decode_document(payload)
    return ReleaseManifest.model_validate_json(canonical_bytes(data))


class ReleaseComparison(MaintenanceValue):
    matches: bool
    differences: tuple[str, ...]


def compare_release(
    declared: ReleaseManifest, supplied_observation: ReleaseContents
) -> ReleaseComparison:
    """Compare two supplied claims; never collect runtime or grant permission."""
    declared = ReleaseManifest.model_validate(declared.model_dump())
    actual = _contents(supplied_observation)
    expected_payload = combination_payload(declared)
    actual_payload = combination_payload(actual)
    differences = [key for key in expected_payload if expected_payload[key] != actual_payload[key]]
    for name in ("from_release_hash", "nonterminal_inventory_hash"):
        if getattr(declared.compatibility, name) != getattr(actual.compatibility, name):
            differences.append(f"compatibility.{name}")
    if declared.compatibility.result != "PASS" or actual.compatibility.result != "PASS":
        differences.append("compatibility.result")
    return ReleaseComparison(matches=not differences, differences=tuple(sorted(differences)))
