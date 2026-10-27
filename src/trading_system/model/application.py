"""Frozen admission format. No external provider or business-owner mutation."""

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading_system.model.contracts import FakeMode


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    capability: str = Field(min_length=1, max_length=100)
    alias: str = Field(min_length=1, max_length=100)
    provider: Literal["deterministic-local-fake"] = "deterministic-local-fake"
    model: Literal["fake-text@1"] = "fake-text@1"
    prompt_name: str = Field(min_length=1, max_length=100)
    prompt_version: str = Field(min_length=1, max_length=100)
    template: str = Field(min_length=1, max_length=20000)
    input: dict[str, Any]
    module: str = Field(pattern=r"^[a-z][a-z0-9_]{0,49}$")
    operation: str = Field(pattern=r"^[a-z][a-z0-9_.@-]{0,99}$")
    trace_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    mode: FakeMode = "success"
    provider_max_attempts: int = Field(ge=1, le=5)
    synthetic: Literal[True]


class CapabilityRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    capability: str = Field(min_length=1, max_length=100)
    alias: str = Field(min_length=1, max_length=100)


class ConfiguredModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    alias: str = Field(min_length=1, max_length=100)
    provider: Literal["deterministic-local-fake"] = "deterministic-local-fake"
    model: Literal["fake-text@1"] = "fake-text@1"


class RoutingConfig(BaseModel):
    """Explicit immutable local configuration, never supplied by business input."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    version: str = Field(min_length=1, max_length=100)
    capabilities: tuple[CapabilityRoute, ...] = Field(min_length=1)
    models: tuple[ConfiguredModel, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_complete_mapping(self) -> RoutingConfig:
        names = [r.capability for r in self.capabilities]
        aliases = [m.alias for m in self.models]
        if len(set(names)) != len(names) or len(set(aliases)) != len(aliases):
            raise ValueError("Ambiguous routing configuration")
        if any(r.alias not in aliases for r in self.capabilities):
            raise ValueError("Unconfigured model alias")
        return self

    def resolve(self, command: Command) -> ConfiguredModel:
        route = next((r for r in self.capabilities if r.capability == command.capability), None)
        model = next((m for m in self.models if m.alias == command.alias), None)
        if route is None or model is None or route.alias != model.alias:
            raise ValueError("Unconfigured capability or alias pairing")
        if (command.provider, command.model) != (model.provider, model.model):
            raise ValueError("Requested target conflicts with configured model")
        return model


FAKE_ROUTING = RoutingConfig(
    version="t06.local-routing@1",
    capabilities=(CapabilityRoute(capability="summarize", alias="local-ci"),),
    models=(ConfiguredModel(alias="local-ci"),),
)


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def snapshot(command: Command, routing: RoutingConfig = FAKE_ROUTING) -> dict[str, Any]:
    resolved = routing.resolve(command)
    # The template has exactly one explicit substitution, no dynamic evaluation.
    if command.template.count("${input}") != 1:
        raise ValueError("Prompt requires exactly one input placeholder")
    input_json = canonical(command.input).decode("utf-8")
    if len(input_json.encode("utf-8")) > 100_000:
        raise ValueError("Input exceeds explicit local Fake limit")
    return {
        "command": command.model_dump(mode="json"),
        "routing": routing.model_dump(mode="json"),
        "resolved_route": resolved.model_dump(mode="json"),
        "routing_hash": digest(canonical(routing.model_dump(mode="json"))),
        "input_json": input_json,
        "input_hash": digest(input_json.encode("utf-8")),
        "rendered_prompt": command.template.replace("${input}", input_json),
    }
