"""Read-only consumer seam; Governance retains ownership of all policy facts."""

from typing import Protocol

from trading_system.governance.contracts import ActiveHead, PolicyCheckResult, ScopeDecision


class PolicyChecks(Protocol):
    def head(self) -> ActiveHead | None: ...
    def result(self, evaluation_id: str) -> PolicyCheckResult | None: ...
    def reevaluate(self, evaluation_id: str) -> ScopeDecision: ...
