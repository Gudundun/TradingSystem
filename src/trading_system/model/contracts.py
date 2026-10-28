"""T06 immutable public DTOs. ModelResponse has no business authority."""

from dataclasses import dataclass
from typing import Literal, Protocol

DEFINITION = "t06.fake-model@1"
OPERATION = "model.generate@1"
FAKE_PROVIDER = "deterministic-local-fake"
FAKE_MODEL = "fake-text@1"
type FakeMode = Literal[
    "success",
    "error",
    "timeout",
    "malformed",
    "missing_usage",
    "identity_mismatch",
    "missing_identity",
    "truncated",
    "research_proposal",
]


@dataclass(frozen=True)
class ProviderRequest:
    """All strings frozen before invocation; call_id identifies an actual attempt."""

    logical_request_id: str
    call_id: str
    prompt_version: str
    rendered_prompt: str
    input_json: str
    requested_provider: str
    requested_model: str
    mode: FakeMode


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    provenance: Literal["UNKNOWN", "DETERMINISTIC_FAKE"]
    # Decimal strings retain precision; None means UNKNOWN, never zero billing.
    cost_amount: str | None = None
    currency: str | None = None
    pricing_rule_version: str | None = None
    cost_source: str = "UNKNOWN"


@dataclass(frozen=True)
class ProviderReply:
    actual_provider: str | None
    actual_model: str | None
    content: str | None
    usage: Usage
    failure: str | None = None
    truncated: bool = False


class Provider(Protocol):
    """Adapter boundary; runtime only registers the reviewed local Fake in T06."""

    def generate(self, request: ProviderRequest) -> ProviderReply: ...


@dataclass(frozen=True)
class ModelResponse:
    """Published model output for a consumer to assess; never business Authority."""

    model_run_id: str
    call_id: str
    prompt_version: str
    snapshot_ref: str
    snapshot_hash: str
    content: str
    actual_provider: str
    actual_model: str
    usage: Usage


class ModelGateway(Protocol):
    def response(self, request_id: str) -> ModelResponse | None: ...
