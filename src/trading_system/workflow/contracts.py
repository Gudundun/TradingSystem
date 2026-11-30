"""Public T02 control DTOs; no investment-domain objects."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Any

REPLAY_DEFINITION = "replay.monitoring@1"
REPLAY_OPERATION = "replay.monitoring-calculate@1"
REPLAY_ROLE = "ts_test_replay"


def replay_intake_key(canonical: dict[str, Any]) -> str:
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "replay:" + hashlib.sha256(encoded.encode()).hexdigest()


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


class WorkflowConflict(ValueError):
    """A stable identity was reused with different immutable content."""


class LeaseLost(RuntimeError):
    """The attempt is no longer eligible to publish or renew."""
