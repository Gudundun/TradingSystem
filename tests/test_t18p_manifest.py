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


def refresh_synthetic_evidence(data: dict[str, Any]) -> None:
    """Synthetic fixture only; these hashes do not attest to actual observation."""
    data["contracts"] = tuple(
        sorted(data["contracts"], key=lambda ref: (ref["name"], ref["version"]))
    )
    for name in (
        "contracts",
        "workflows",
        "prompts",
        "model_routing",
        "policy_refs",
        "config",
        "toolchain",
    ):
        member = data["config_profile" if name == "config" else name]
        previous = data["completeness"].get(name, {})
        data["completeness"][name] = {
            "catalog": name,
            "directory_id": f"synthetic:{name}",
            "directory_version": "1",
            "originals": (
                {"object_id": f"synthetic-original:{name}", "version": "1", "sha256": HASH},
            ),
            "verified_at": NOW,
            "result": "PASS",
            **previous,
            "inventory_sha256": canonical_digest(member),
        }


def contents() -> ReleaseContents:
    data: dict[str, Any] = {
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
        "completeness": {},
    }
    refresh_synthetic_evidence(data)
    return ReleaseContents.model_validate(data)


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
    refresh_synthetic_evidence(data)
    changed = ReleaseContents.model_validate(data)
    comparison = compare_release(seal_release(original), changed)
    assert not comparison.matches
    assert comparison.differences == tuple(
        sorted((expected,) if change == "migration" else (expected, "completeness"))
    )
    assert seal_release(changed).combination_hash != seal_release(original).combination_hash


def test_empty_catalog_requires_fixed_na_rule_and_evidence() -> None:
    data = contents().model_dump()
    data["prompts"] = ()
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)
    data["not_applicable"] = (
        {"catalog": "prompts", "reason": "NO_INSTALLED_COMPONENT", "evidence_hash": HASH},
    )
    refresh_synthetic_evidence(data)
    initial = seal_release(ReleaseContents.model_validate(data))
    assert initial.prompts == ()
    data["not_applicable"][0]["evidence_hash"] = "b" * 64
    refreshed = seal_release(ReleaseContents.model_validate(data))
    assert refreshed.combination_hash == initial.combination_hash
    assert refreshed.manifest_hash != initial.manifest_hash
    assert compare_release(initial, refreshed).matches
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
    initial = seal_release(ReleaseContents.model_validate(data))
    assert initial.backup_required
    data["recovery_refs"][0]["verification"]["sha256"] = "b" * 64
    refreshed = seal_release(ReleaseContents.model_validate(data))
    assert refreshed.combination_hash == initial.combination_hash
    assert refreshed.manifest_hash != initial.manifest_hash
    assert compare_release(initial, refreshed).matches

    data["recovery_refs"][0]["original_manifest_hash"] = "b" * 64
    changed = seal_release(ReleaseContents.model_validate(data))
    assert changed.combination_hash != initial.combination_hash
    assert compare_release(initial, changed).differences == ("recovery_refs",)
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


@pytest.mark.parametrize(
    "change",
    [
        "missing_directory",
        "missing_original",
        "empty_originals",
        "missing_time",
        "naive_time",
        "missing_result",
        "unknown_field",
        "wrong_catalog",
        "wrong_inventory",
        "duplicate_original",
    ],
)
def test_catalog_verification_requires_exact_evidence(change: str) -> None:
    data = contents().model_dump()
    proof = data["completeness"]["contracts"]
    if change == "missing_directory":
        del data["completeness"]["contracts"]
    elif change == "missing_original":
        del proof["originals"][0]["sha256"]
    elif change == "empty_originals":
        proof["originals"] = ()
    elif change == "missing_time":
        del proof["verified_at"]
    elif change == "naive_time":
        proof["verified_at"] = NOW.replace(tzinfo=None)
    elif change == "missing_result":
        del proof["result"]
    elif change == "unknown_field":
        proof["trust_me"] = True
    elif change == "wrong_catalog":
        proof["catalog"] = "prompts"
    elif change == "duplicate_original":
        proof["originals"] *= 2
    else:
        proof["inventory_sha256"] = "f" * 64
    with pytest.raises(ValidationError):
        ReleaseContents.model_validate(data)


@pytest.mark.parametrize("result", ["UNKNOWN", "BLOCKED"])
def test_catalog_unknown_or_blocked_cannot_compare_positive(result: str) -> None:
    data = contents().model_dump()
    data["completeness"]["prompts"]["result"] = result
    partial = ReleaseContents.model_validate(data)
    declared = seal_release(contents())
    other = seal_release(partial)
    assert other.combination_hash == declared.combination_hash
    assert other.manifest_hash != declared.manifest_hash
    for expected, observed in ((declared, partial), (other, contents()), (other, partial)):
        comparison = compare_release(expected, observed)
        assert not comparison.matches
        assert comparison.differences == ("completeness.prompts.result",)


def test_catalog_receipts_are_dynamic_but_bound_members_and_identity_are_not() -> None:
    data = contents().model_dump()
    data["completeness"]["contracts"]["verified_at"] = NOW + timedelta(hours=1)
    data["completeness"]["contracts"]["originals"][0]["sha256"] = "b" * 64
    refreshed = seal_release(ReleaseContents.model_validate(data))
    initial = seal_release(contents())
    assert refreshed.combination_hash == initial.combination_hash
    assert refreshed.manifest_hash != initial.manifest_hash
    assert compare_release(initial, refreshed).matches
    data["completeness"]["contracts"]["directory_version"] = "2"
    assert (
        seal_release(ReleaseContents.model_validate(data)).combination_hash
        != initial.combination_hash
    )


def test_stale_catalog_evidence_does_not_cover_new_members() -> None:
    data = contents().model_dump()
    data["contracts"] += ({"name": "new", "version": "1", "definition_hash": HASH},)
    with pytest.raises(ValidationError, match="exact directory members"):
        ReleaseContents.model_validate(data)


@pytest.mark.parametrize(
    "value", [{}, {"z": 1, "a": "研究"}, [None, True, False, -3, 0.5], {"x": (1, 2)}]
)
def test_digest_matches_unchanged_a_helpers_without_importing_a(value: Any) -> None:
    import ast
    import hashlib
    from datetime import datetime
    from pathlib import Path

    # Source loading is allowed. Execute only these pure definitions, never A's module body.
    source = Path("src/trading_system/platform/recovery_contracts.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = {"canonical_bytes", "canonical_digest", "_json_default"}
    body: list[ast.stmt] = [
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    assert len(body) == len(names)
    namespace: dict[str, Any] = {"json": json, "hashlib": hashlib, "datetime": datetime, "Any": Any}
    exec(
        compile(ast.Module(body=body, type_ignores=[]), "<A-pure-digest-vector>", "exec"), namespace
    )
    assert canonical_bytes(value) == namespace["canonical_bytes"](value)
    assert canonical_digest(value) == namespace["canonical_digest"](value)


def test_first_module_body_execution_has_no_runtime_path_or_recovery_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins
    import os
    import socket
    import subprocess
    import sys
    from pathlib import Path
    from types import ModuleType

    # Interpreter/source loading is not runtime IO. Load/compile before instrumenting the body.
    source = Path("src/trading_system/platform/release_manifest.py").read_text(encoding="utf-8")
    code = compile(source, "<first-release-module-body>", "exec")
    fresh = ModuleType("_t18p_first_release")
    original_import = builtins.__import__

    def guarded_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("trading_system.platform.recovery_contracts"):
            raise AssertionError("Pure module must not import the runtime A contracts")
        return original_import(name, *args, **kwargs)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Module initialization must not perform runtime IO")

    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, fresh.__name__, fresh)
        patch.setattr(builtins, "__import__", guarded_import)
        patch.setattr(builtins, "open", forbidden)
        patch.setattr(Path, "open", forbidden)
        patch.setattr(Path, "resolve", forbidden)
        patch.setattr(Path, "stat", forbidden)
        patch.setattr(os, "mkdir", forbidden)
        patch.setattr(socket, "create_connection", forbidden)
        patch.setattr(subprocess, "Popen", forbidden)
        exec(code, fresh.__dict__)
        result = fresh.__dict__["canonical_digest"]({"a": 1})
    assert result == canonical_digest({"a": 1})
