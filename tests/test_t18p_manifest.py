"""In-memory manifest counterexamples; no collector or filesystem fixtures."""

import json
from copy import deepcopy
from datetime import timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from tests.test_t18p_contracts import HASH, NONCE, NOW, OTHER, resource
from trading_system.platform.release_manifest import (
    ReleaseContents,
    canonical_bytes,
    canonical_digest,
    compare_release,
    decode_document,
    parse_release,
    seal_release,
)


def contents() -> ReleaseContents:
    return ReleaseContents.model_validate(
        {
            "manifest_version": "t18.personal-release@2",
            "gate_contract": "t18.personal-maintenance@2",
            "release_id": NONCE,
            "operation_id": OTHER,
            "environment": "TEST",
            "created_at": NOW,
            "code_commit": "b" * 40,
            "code_tree": "c" * 40,
            "tested_sha": "b" * 40,
            "worktree_clean": True,
            "observed_schema_revision": "base",
            "target_revision": "final",
            "migration_chain": (
                {"revision": "base", "parent": None, "source_sha256": HASH},
                {"revision": "final", "parent": "base", "source_sha256": "b" * 64},
            ),
            "contracts": (
                {"name": "main", "version": "1", "definition_hash": HASH},
                {"name": "evidence", "version": "1", "definition_hash": "b" * 64},
            ),
            "workflows": (
                {
                    "definition": "main@1",
                    "operation": "main.run",
                    "input_contract": "main@1",
                    "handler_identity": "synthetic.Handler",
                    "definition_hash": HASH,
                },
            ),
            "prompts": ({"name": "research", "version": "1", "template_hash": HASH},),
            "model_routing": {
                "version": "1",
                "provider": "Fake",
                "model": "synthetic",
                "parameters": {"temperature": "0", "max_tokens": 100, "seed": None},
            },
            "policy_refs": (
                {
                    "kind": "Policy",
                    "object_id": "synthetic",
                    "version": "1",
                    "definition_hash": HASH,
                    "applies_when": "TEST",
                },
            ),
            "not_applicable": (),
            "config_profile": {
                "identity": "synthetic",
                "log_level": "INFO",
                "resource": resource().model_dump(),
            },
            "toolchain": {
                "python": "3.14",
                "postgres": "18",
                "pg_dump": "18",
                "pg_restore": "18",
                "uv": "synthetic",
                "lock_sha256": HASH,
                "support_catalog_hash": HASH,
            },
            "backup_required": False,
            "backup_reason": "EMPTY_AUTHORITY",
            "recovery_refs": (),
            "compatibility": {
                "from_release_hash": None,
                "nonterminal_inventory_hash": HASH,
                "evidence": {"kind": "COMPATIBILITY", "sha256": HASH},
                "result": "PASS",
                "reason": "synthetic-no-nonterminal-work",
            },
            "completeness": {
                key: True
                for key in (
                    "contracts",
                    "workflows",
                    "prompts",
                    "model_routing",
                    "policy_refs",
                    "config",
                    "toolchain",
                )
            },
        }
    )


def test_canonical_key_order_unicode_and_finite_json() -> None:
    assert canonical_bytes({"z": 1, "a": "研究"}) == '{"a":"研究","z":1}'.encode()
    assert canonical_digest({"a": 1, "b": [2, 3]}) == canonical_digest({"b": (2, 3), "a": 1})
    assert canonical_digest([1, 2]) != canonical_digest([2, 1])


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), float("-inf"), {1: "wrong-key"}, object()]
)
def test_canonical_rejects_non_json_values(value: Any) -> None:
    with pytest.raises(ValueError):
        canonical_bytes(value)


@pytest.mark.parametrize(
    "payload", ['{"x":1,"x":2}', '{"a":{"x":1,"x":2}}', '{"x":NaN}', '{"x":1e999}', "[]"]
)
def test_document_decoder_does_not_hide_duplicates_or_nonfinite(payload: str) -> None:
    with pytest.raises(ValueError):
        decode_document(payload)


def test_seal_roundtrip_and_non_mutating_comparison() -> None:
    original = contents()
    before = original.model_dump()
    manifest = seal_release(original)
    assert parse_release(manifest.model_dump_json()) == manifest
    assert compare_release(manifest, original).matches
    assert original.model_dump() == before


def test_unordered_inventory_is_normalized_but_migration_order_is_not() -> None:
    original = contents()
    data = original.model_dump()
    data["contracts"] = tuple(reversed(data["contracts"]))
    assert seal_release(ReleaseContents.model_validate(data)) == seal_release(original)
    data["migration_chain"] = tuple(reversed(data["migration_chain"]))
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)


def test_dynamic_release_identity_does_not_change_combination() -> None:
    first = seal_release(contents())
    second = seal_release(
        ReleaseContents.model_validate(
            {**contents().model_dump(), "release_id": OTHER, "created_at": NOW + timedelta(hours=1)}
        )
    )
    assert first.combination_hash == second.combination_hash
    assert first.manifest_hash != second.manifest_hash
    assert compare_release(first, second).matches


@pytest.mark.parametrize(
    "field", ["gate_contract", "toolchain", "config_profile", "completeness", "contracts"]
)
def test_missing_required_fields_reject(field: str) -> None:
    data = contents().model_dump()
    del data[field]
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)


@pytest.mark.parametrize(
    "field,value", [("unknown_field", True), ("gate_contract", "old@1"), ("worktree_clean", False)]
)
def test_unknown_members_or_versions_and_dirty_claim_reject(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate({**contents().model_dump(), field: value})


@pytest.mark.parametrize(
    "field", ["code_commit", "target_revision", "manifest_hash", "combination_hash"]
)
def test_tampering_cannot_survive_parse(field: str) -> None:
    data = seal_release(contents()).model_dump(mode="json")
    data[field] = "d" * (40 if field == "code_commit" else 64)
    with pytest.raises(ValidationError):
        parse_release(json.dumps(data))


def test_copy_update_is_revalidated_before_comparison_or_sealing() -> None:
    manifest = seal_release(contents())
    copied = manifest.model_copy(update={"manifest_hash": "f" * 64})
    with pytest.raises(ValidationError):
        compare_release(copied, contents())
    with pytest.raises(ValidationError):
        seal_release(contents().model_copy(update={"target_revision": "unknown"}))


@pytest.mark.parametrize(
    "change",
    ["resource", "incarnation", "contract", "unknown_contract", "policy", "routing", "migration"],
)
def test_comparison_detects_all_changed_combination_members(change: str) -> None:
    original = contents()
    data = original.model_dump()
    expected = ""
    if change in {"resource", "incarnation"}:
        expected = "config_profile"
        if change == "resource":
            data[expected]["resource"]["cluster"]["system_identifier"] = "7000000002"
        else:
            data[expected]["resource"]["incarnation"] = OTHER
    elif change in {"contract", "unknown_contract"}:
        expected = "contracts"
        if change == "contract":
            data[expected] = data[expected][:-1]
        else:
            data[expected] += ({"name": "new", "version": "1", "definition_hash": HASH},)
    elif change == "policy":
        expected = "policy_refs"
        data[expected][0]["version"] = "2"
    elif change == "routing":
        expected = "model_routing"
        data[expected]["model"] = "other"
    else:
        expected = "migration_chain"
        data[expected][0]["source_sha256"] = "e" * 64
    changed = ReleaseContents.model_validate(data)
    comparison = compare_release(seal_release(original), changed)
    assert not comparison.matches
    assert comparison.differences == (expected,)
    assert seal_release(changed).combination_hash != seal_release(original).combination_hash


def test_empty_catalog_requires_fixed_na_rule_and_evidence() -> None:
    data = contents().model_dump()
    data["prompts"] = ()
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)
    data["not_applicable"] = (
        {"catalog": "prompts", "reason": "NO_INSTALLED_COMPONENT", "evidence_hash": HASH},
    )
    assert ReleaseContents.model_validate(data).prompts == ()
    data["not_applicable"][0]["reason"] = "UNKNOWN"
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)


def test_duplicates_and_incomplete_coverage_refuse_release() -> None:
    for changed in (
        {"contracts": contents().contracts * 2},
        {"completeness": {**contents().completeness.model_dump(), "contracts": False}},
        {"completeness": {**contents().completeness.model_dump(), "contracts": 1}},
    ):
        with pytest.raises(ValidationError):
            ReleaseContents.model_validate({**contents().model_dump(), **changed})


@pytest.mark.parametrize("kind", ["RELEASE_VERIFY", "INSTALL", "RECOVERY_VERIFY"])
def test_manifest_cannot_embed_later_release_verification(kind: str) -> None:
    data = contents().model_dump()
    data["compatibility"]["evidence"]["kind"] = kind
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)


def test_explicit_current_release_reference_is_unknown_field() -> None:
    data = contents().model_dump()
    data["compatibility"]["to_release_hash"] = seal_release(contents()).manifest_hash
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)


def test_unknown_compatibility_is_not_a_matching_release() -> None:
    data = contents().model_dump()
    data["compatibility"]["result"] = "UNKNOWN"
    unknown = ReleaseContents.model_validate(data)
    result = compare_release(seal_release(unknown), unknown)
    assert result.differences == ("compatibility.result",)
    assert not result.matches


def test_changed_nonterminal_basis_cannot_reuse_a_positive_comparison() -> None:
    data = contents().model_dump()
    data["compatibility"]["nonterminal_inventory_hash"] = "b" * 64
    changed = ReleaseContents.model_validate(data)
    assert compare_release(seal_release(contents()), changed).differences == (
        "compatibility.nonterminal_inventory_hash",
    )


def test_pure_functions_do_not_collect_files_processes_or_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins
    import os
    import socket
    import subprocess
    from pathlib import Path

    value = contents()

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("P0a must not perform runtime IO")

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "open", forbidden)
        patch.setattr(Path, "open", forbidden)
        patch.setattr(Path, "stat", forbidden)
        patch.setattr(os, "mkdir", forbidden)
        patch.setattr(socket, "create_connection", forbidden)
        patch.setattr(subprocess, "Popen", forbidden)
        sealed = seal_release(value)
        comparison = compare_release(parse_release(sealed.model_dump_json()), value)
    assert comparison.matches


def test_backup_references_bind_resource_and_cannot_be_omitted() -> None:
    data = contents().model_dump()
    data.update(backup_required=True, backup_reason="AUTHORITY_PRESENT")
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)
    ref = {
        "set_id": NONCE,
        "original_manifest_hash": HASH,
        "original_code_sha": "a" * 40,
        "source": resource().model_dump(),
        "bound_resource": resource().model_dump(),
        "schema_revision": "base",
        "verification": {"kind": "RECOVERY_VERIFY", "sha256": HASH},
    }
    data["recovery_refs"] = (ref,)
    assert seal_release(ReleaseContents.model_validate(data)).backup_required
    foreign = deepcopy(data)
    foreign["recovery_refs"][0]["bound_resource"]["incarnation"] = OTHER
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(foreign)


def test_secret_parameters_and_values_are_rejected_without_echo() -> None:
    data = contents().model_dump()
    data["model_routing"]["parameters"]["api_key"] = "synthetic-private"
    with pytest.raises(ValidationError) as caught:
        ReleaseContents.model_validate(data)
    assert "synthetic-private" not in str(caught.value)
    data = contents().model_dump()
    data["toolchain"]["uv"] = "Bearer synthetic-private"
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)
