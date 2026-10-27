"""Frozen admission format. No external provider or business-owner mutation."""

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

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


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def snapshot(command: Command) -> dict[str, Any]:
    # The template has exactly one explicit substitution, no dynamic evaluation.
    if command.template.count("${input}") != 1:
        raise ValueError("Prompt requires exactly one input placeholder")
    input_json = canonical(command.input).decode("utf-8")
    if len(input_json.encode("utf-8")) > 100_000:
        raise ValueError("Input exceeds explicit local Fake limit")
    return {
        "command": command.model_dump(mode="json"),
        "input_json": input_json,
        "input_hash": digest(input_json.encode("utf-8")),
        "rendered_prompt": command.template.replace("${input}", input_json),
    }
