"""Public T02 control DTOs; no investment-domain objects."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite


@dataclass(frozen=True)
class ExecutionPolicy:
    max_attempts: int
    elapsed_seconds: float
    lease_seconds: float
    backoff_seconds: float

    def __post_init__(self) -> None:
        if (
            type(self.max_attempts) is not int
            or self.max_attempts < 1
            or any(not isfinite(x) or x <= 0 for x in (self.elapsed_seconds, self.lease_seconds))
            or not isfinite(self.backoff_seconds)
            or self.backoff_seconds < 0
        ):
            raise ValueError("Invalid explicit execution budget")


@dataclass(frozen=True)
class Claim:
    run_id: str
    request_id: str
    attempt_id: str
    completion_id: str
    operation: str
    value: int
    lease_until: datetime


@dataclass(frozen=True)
class IntakeLookup:
    """Observation made while holding the exact intake lock."""

    run_id: str | None
    checked_at: datetime


class AdmissionExpired(ValueError):
    """The absolute deadline elapsed before a new run could be admitted."""


class WorkflowConflict(ValueError):
    """A stable identity was reused with different immutable content."""


class LeaseLost(RuntimeError):
    """The attempt is no longer eligible to publish or renew."""
