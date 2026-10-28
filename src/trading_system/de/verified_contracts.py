"""T04 D&E commands: exact refs and explicit local operator actions."""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import Field, TypeAdapter, model_validator

from trading_system.de.contracts import FrozenModel

DEFINITION = "t04.verified-financial@1"
OPERATION = "de.verified-financial@1"


class ExactRef(FrozenModel):
    object_id: str = Field(min_length=1)
    version: str = Field(pattern=r"^[1-9][0-9]*$")


class ParseUsage(FrozenModel):
    basis_kind: Literal["SYNTHETIC_FIXTURE", "REVIEWED_SOURCE_USAGE"]
    actor: str = Field(min_length=1)
    reviewed_at: datetime
    purpose: str = Field(min_length=1)
    allowed_use: Literal["LOCAL_PARSE"]
    basis_key: str


class Extract(FrozenModel):
    action: Literal["extract"]
    raw_ref: ExactRef
    usage: ParseUsage
    expected_candidate: str | None
    verification_ttl_seconds: int = Field(gt=0)
    extractor_version: Literal["byd-text-pdf@1", "byd-text-pdf@2"] = Field(
        default="byd-text-pdf@1", exclude_if=lambda value: value == "byd-text-pdf@1"
    )


class Verify(FrozenModel):
    action: Literal["verify"]
    candidate_id: str
    candidate_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    actor: str = Field(min_length=1)
    actor_kind: Literal["HUMAN", "SYNTHETIC_TEST"]
    decision: Literal["APPROVE", "REJECT"]
    reason: str = Field(min_length=1)
    decided_at: datetime
    expected_evidence: ExactRef | None
    market_available_at: datetime | None
    availability_basis_key: str | None

    @model_validator(mode="after")
    def availability(self) -> Self:
        if (self.market_available_at is None) != (self.availability_basis_key is None):
            raise ValueError("Market availability needs exact evidence or remains unknown")
        if self.actor_kind == "SYNTHETIC_TEST" and not self.actor.startswith("TEST:"):
            raise ValueError("Test actors must be visibly synthetic")
        return self


class Freeze(FrozenModel):
    action: Literal["freeze"]
    request_ref: ExactRef
    trace_id: str = Field(min_length=1)
    members: tuple[ExactRef, ...] = Field(min_length=1)
    requested_as_of: datetime
    cutoff_at: datetime
    pit_mode: Literal["SYSTEM_AVAILABLE", "MARKET_AVAILABLE"]
    parent_context_ref: ExactRef | None

    @model_validator(mode="after")
    def boundary(self) -> Self:
        if len({(m.object_id, m.version) for m in self.members}) != len(self.members):
            raise ValueError("Duplicate context member")
        return self


Command = Annotated[Extract | Verify | Freeze, Field(discriminator="action")]
COMMAND = TypeAdapter(Command)


def parse_command(value: object) -> Extract | Verify | Freeze:
    command = COMMAND.validate_python(value)
    times: list[datetime | None]
    if isinstance(command, Extract):
        times = [command.usage.reviewed_at]
    elif isinstance(command, Verify):
        times = [command.decided_at, command.market_available_at]
    else:
        times = [command.requested_as_of, command.cutoff_at]
    if any(t is not None and t.utcoffset() is None for t in times):
        raise ValueError("Timezone-aware time required; unknown must remain null")
    return command
