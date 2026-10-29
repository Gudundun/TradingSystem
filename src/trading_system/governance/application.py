"""Read-only consumer seam; Governance retains ownership of all policy facts."""

from typing import Protocol

from trading_system.governance.contracts import ActiveHead, PolicyCheckResult, ScopeDecision
from trading_system.governance.execution_policy import ExecutionParameters as ExecutionParameters
from trading_system.governance.portfolio_policy import ConstraintTarget as ConstraintTarget
from trading_system.governance.portfolio_policy import (
    PortfolioConstraintParameters as PortfolioConstraintParameters,
)
from trading_system.governance.portfolio_policy import evaluate_constraints as evaluate_constraints


class PolicyChecks(Protocol):
    def head(self) -> ActiveHead | None: ...
    def result(self, evaluation_id: str) -> PolicyCheckResult | None: ...
    def reevaluate(self, evaluation_id: str) -> ScopeDecision: ...
