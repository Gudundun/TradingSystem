from dataclasses import dataclass
from enum import StrEnum
from typing import NewType

StableId = NewType("StableId", str)
VersionId = NewType("VersionId", str)
SchemaVersion = NewType("SchemaVersion", str)
WorkflowRunId = NewType("WorkflowRunId", str)
RequestId = NewType("RequestId", str)
AttemptId = NewType("AttemptId", str)
TraceId = NewType("TraceId", str)
CorrelationId = NewType("CorrelationId", str)


@dataclass(frozen=True)
class Ref[T]:
    object_id: StableId
    version: VersionId

    def __post_init__(self) -> None:
        if not self.object_id or not self.version or self.version.lower() == "latest":
            raise ValueError("An exact nonempty identity and version are required")


class DeploymentEnvironment(StrEnum):
    DEV = "DEV"
    TEST = "TEST"
    PROD = "PROD"


class PortfolioMode(StrEnum):
    REAL = "REAL"
    PAPER = "PAPER"
    SHADOW = "SHADOW"
    REPLAY = "REPLAY"


class ExecutionMode(StrEnum):
    PLAN_ONLY = "PLAN_ONLY"
    SHADOW = "SHADOW"
    PAPER = "PAPER"
    LIVE_MANUAL = "LIVE_MANUAL"
    LIVE_AUTO = "LIVE_AUTO"
