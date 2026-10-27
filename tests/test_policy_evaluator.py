"""T07-S01 InvestmentScopePolicy: deterministic decisions over SYNTHETIC_TEST inputs.

Every case is synthetic test material. The cases below do not define, approve or
imply any real investment scope, threshold or default policy, and no parameters
here may be read as an allowed set outside the test. All decisions are observed
through the public ``evaluate_scope`` call; the contract-level rejections are
asserted separately so an invalid snapshot can never reach the evaluator.
"""

from datetime import UTC, datetime
from typing import Any, Literal

import pytest
from pydantic import ValidationError

from trading_system.governance.contracts import (
    ScopeDecision,
    ScopeInput,
    ScopeParameters,
)
from trading_system.governance.evaluator import evaluate_scope
from trading_system.kernel.primitives import Ref, StableId, VersionId

SUBJECT = Ref[object](StableId("SYNTHETIC:INSTRUMENT"), VersionId("v1"))
OTHER_VERSION = Ref[object](StableId("SYNTHETIC:INSTRUMENT"), VersionId("v2"))
OTHER_OBJECT = Ref[object](StableId("SYNTHETIC:OTHER-INSTRUMENT"), VersionId("v1"))
AS_OF = datetime(2026, 10, 27, tzinfo=UTC)


def parameters(
    *,
    allowed: tuple[Ref[object], ...] = (),
    denied: tuple[Ref[object], ...] = (),
    unlisted_behavior: Literal["DENY", "INDETERMINATE"] = "INDETERMINATE",
) -> ScopeParameters:
    """Explicit per-call policy; an empty policy is never a blanket allowance."""
    return ScopeParameters(
        provenance="SYNTHETIC_TEST",
        allowed=allowed,
        denied=denied,
        unlisted_behavior=unlisted_behavior,
    )


def context(subject: Ref[object] | None = SUBJECT) -> ScopeInput:
    return ScopeInput(
        provenance="SYNTHETIC_TEST",
        subject_ref=subject,
        as_of=AS_OF,
        evaluation_type="DECISION_PREFLIGHT",
    )


def decision(
    outcome: Literal["PASS", "FAIL", "INDETERMINATE"],
    rule_outcome: Literal["PASS", "VIOLATED", "INDETERMINATE"],
    reason: Literal[
        "EXPLICIT_ALLOW", "EXPLICIT_DENY", "UNLISTED_DENY", "UNLISTED", "MISSING_SUBJECT"
    ],
) -> ScopeDecision:
    return ScopeDecision(outcome=outcome, rule_outcome=rule_outcome, reason=reason)


def test_explicit_allowed_passes() -> None:
    result = evaluate_scope(parameters(allowed=(SUBJECT,)), context())
    assert result == decision("PASS", "PASS", "EXPLICIT_ALLOW")
    assert result.enforcement == "HARD_CONSTRAINT"


def test_explicit_denied_fails() -> None:
    result = evaluate_scope(parameters(denied=(SUBJECT,)), context())
    assert result == decision("FAIL", "VIOLATED", "EXPLICIT_DENY")


def test_overlapping_allow_and_deny_is_refused_by_contract() -> None:
    # The contract rejects this overlap, so the evaluator is never asked with an
    # ambiguous snapshot; the deny branch is still checked first as a safeguard.
    with pytest.raises(ValidationError):
        parameters(allowed=(SUBJECT,), denied=(SUBJECT,))


def test_missing_subject_is_indeterminate() -> None:
    result = evaluate_scope(parameters(allowed=(SUBJECT,)), context(subject=None))
    assert result == decision("INDETERMINATE", "INDETERMINATE", "MISSING_SUBJECT")
    assert result.outcome != "PASS"


def test_unlisted_deny_policy_fails() -> None:
    result = evaluate_scope(
        parameters(allowed=(OTHER_OBJECT,), unlisted_behavior="DENY"), context()
    )
    assert result == decision("FAIL", "VIOLATED", "UNLISTED_DENY")


def test_unlisted_indeterminate_policy_is_indeterminate() -> None:
    result = evaluate_scope(
        parameters(allowed=(OTHER_OBJECT,), unlisted_behavior="INDETERMINATE"), context()
    )
    assert result == decision("INDETERMINATE", "INDETERMINATE", "UNLISTED")
    assert result.outcome != "PASS"


def test_empty_policy_never_allows() -> None:
    for behavior in ("DENY", "INDETERMINATE"):
        empty = evaluate_scope(parameters(unlisted_behavior=behavior), context())
        assert empty.outcome != "PASS"
        explicit_none = evaluate_scope(parameters(), context(subject=None))
        assert explicit_none.reason == "MISSING_SUBJECT"


def test_same_object_id_different_version_is_not_a_match() -> None:
    allowed = evaluate_scope(parameters(allowed=(OTHER_VERSION,)), context())
    assert allowed.reason == "UNLISTED" and allowed.outcome != "PASS"
    denied = evaluate_scope(
        parameters(denied=(OTHER_VERSION,), unlisted_behavior="DENY"), context()
    )
    assert denied.reason == "UNLISTED_DENY"


def test_same_version_different_object_id_is_not_a_match() -> None:
    result = evaluate_scope(parameters(allowed=(OTHER_OBJECT,)), context())
    assert result.reason == "UNLISTED"


def test_membership_requires_both_identity_parts() -> None:
    # An allow entry equal on object_id only must not leak into the decision.
    partial = Ref[object](StableId(SUBJECT.object_id), VersionId(OTHER_VERSION.version))
    assert partial != SUBJECT
    assert evaluate_scope(parameters(allowed=(partial,)), context()).outcome != "PASS"
    assert evaluate_scope(parameters(denied=(partial,)), context()).outcome != "FAIL"


def test_repeated_evaluation_is_stable() -> None:
    policy = parameters(allowed=(SUBJECT, OTHER_OBJECT), denied=(OTHER_VERSION,))
    contexts = (context(), context(OTHER_OBJECT), context(OTHER_VERSION), context(None))
    first = [evaluate_scope(policy, item) for item in contexts]
    for _ in range(5):
        assert [evaluate_scope(policy, item) for item in contexts] == first


def test_parameter_order_does_not_change_the_decision() -> None:
    policy = parameters(allowed=(SUBJECT, OTHER_OBJECT), denied=(OTHER_VERSION,))
    reordered = parameters(allowed=(OTHER_OBJECT, SUBJECT), denied=(OTHER_VERSION,))
    for item in (context(), context(OTHER_OBJECT), context(OTHER_VERSION), context(None)):
        assert evaluate_scope(policy, item) == evaluate_scope(reordered, item)


def test_missing_and_unknown_never_pass() -> None:
    policies = (
        parameters(),
        parameters(unlisted_behavior="DENY"),
        parameters(allowed=(SUBJECT,)),
        parameters(denied=(SUBJECT,)),
    )
    for policy in policies:
        assert evaluate_scope(policy, context(None)).outcome != "PASS"
        for subject in (OTHER_OBJECT, OTHER_VERSION):
            assert evaluate_scope(policy, context(subject)).outcome != "PASS"
    # A deny-only policy never turns a different subject into an allowance.
    deny_only = parameters(denied=(OTHER_OBJECT, SUBJECT))
    assert evaluate_scope(deny_only, context()).outcome == "FAIL"
    assert evaluate_scope(deny_only, context(OTHER_VERSION)).outcome != "PASS"


def test_decision_is_frozen() -> None:
    result = evaluate_scope(parameters(allowed=(SUBJECT,)), context())
    with pytest.raises(ValidationError):
        result.outcome = "FAIL"  # type: ignore[misc]


def test_duplicate_members_rejected() -> None:
    with pytest.raises(ValidationError):
        parameters(allowed=(SUBJECT, SUBJECT))
    with pytest.raises(ValidationError):
        parameters(denied=(SUBJECT, SUBJECT))


def test_allowed_denied_overlap_rejected() -> None:
    with pytest.raises(ValidationError):
        parameters(allowed=(SUBJECT,), denied=(SUBJECT,))


def test_inexact_member_refs_rejected() -> None:
    for member in (
        {"object_id": "SYNTHETIC:INSTRUMENT", "version": "latest"},
        {"object_id": "", "version": "v1"},
        {"object_id": "SYNTHETIC:INSTRUMENT", "version": ""},
    ):
        with pytest.raises(ValidationError):
            ScopeParameters.model_validate(
                {
                    "provenance": "SYNTHETIC_TEST",
                    "allowed": (member,),
                    "denied": (),
                    "unlisted_behavior": "DENY",
                }
            )


def test_scope_parameters_require_synthetic_provenance() -> None:
    with pytest.raises(ValidationError):
        ScopeParameters.model_validate(
            {
                "provenance": "REAL_MANDATE",
                "allowed": (),
                "denied": (),
                "unlisted_behavior": "DENY",
            }
        )


def test_default_allow_policy_does_not_exist() -> None:
    with pytest.raises(ValidationError):
        ScopeParameters.model_validate(
            {
                "provenance": "SYNTHETIC_TEST",
                "allowed": (),
                "denied": (),
                "unlisted_behavior": "ALLOW",
            }
        )


def test_naive_as_of_rejected() -> None:
    with pytest.raises(ValidationError):
        ScopeInput(
            provenance="SYNTHETIC_TEST",
            subject_ref=SUBJECT,
            as_of=datetime(2026, 10, 27),
            evaluation_type="DECISION_PREFLIGHT",
        )


def test_scope_input_requires_synthetic_provenance() -> None:
    with pytest.raises(ValidationError):
        ScopeInput.model_validate(
            {
                "provenance": "PRODUCTION",
                "subject_ref": None,
                "as_of": AS_OF,
                "evaluation_type": "DECISION_PREFLIGHT",
            }
        )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"allowed": (SUBJECT,)}, "EXPLICIT_ALLOW"),
        ({"denied": (SUBJECT,)}, "EXPLICIT_DENY"),
        ({"unlisted_behavior": "DENY"}, "UNLISTED_DENY"),
        ({}, "UNLISTED"),
    ],
)
def test_reason_matches_policy_branch(changes: dict[str, Any], reason: str) -> None:
    assert evaluate_scope(parameters(**changes), context()).reason == reason


def test_evaluator_module_has_no_io_or_model_imports() -> None:
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "src/trading_system/governance/evaluator.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported == {"trading_system.governance.contracts"}
    assert not [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"open", "eval", "exec"}
    ]
