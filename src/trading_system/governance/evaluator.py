"""T07-S01 InvestmentScopePolicy evaluator over SYNTHETIC_TEST contracts only.

``evaluate_scope`` is a pure function of the two frozen inputs it receives: it
reads no model, network, database, file, clock or process state, so equal
parameters and equal context always produce an equal decision. Membership is
exact (``object_id`` and ``version`` both equal); a subject that is absent from
the snapshot, or a context without a subject, never becomes an allowance.
Nothing here defines a real investment mandate, threshold or default policy:
the parameters must be supplied explicitly for each synthetic evaluation.
"""

from trading_system.governance.contracts import ScopeDecision, ScopeInput, ScopeParameters


def evaluate_scope(parameters: ScopeParameters, context: ScopeInput) -> ScopeDecision:
    subject = context.subject_ref
    if subject is None:
        return ScopeDecision(
            outcome="INDETERMINATE",
            rule_outcome="INDETERMINATE",
            reason="MISSING_SUBJECT",
        )
    # The contract already rejects an allowed/denied overlap; deny still wins as
    # the conservative order should a broader policy source be introduced later.
    if subject in parameters.denied:
        return ScopeDecision(outcome="FAIL", rule_outcome="VIOLATED", reason="EXPLICIT_DENY")
    if subject in parameters.allowed:
        return ScopeDecision(outcome="PASS", rule_outcome="PASS", reason="EXPLICIT_ALLOW")
    if parameters.unlisted_behavior == "DENY":
        return ScopeDecision(outcome="FAIL", rule_outcome="VIOLATED", reason="UNLISTED_DENY")
    return ScopeDecision(
        outcome="INDETERMINATE",
        rule_outcome="INDETERMINATE",
        reason="UNLISTED",
    )
