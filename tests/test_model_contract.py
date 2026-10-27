"""Admission semantics independent of DB and provider implementation."""

from typing import Any

import pytest
from pydantic import ValidationError

from trading_system.model.application import (
    FAKE_ROUTING,
    CapabilityRoute,
    Command,
    ConfiguredModel,
    RoutingConfig,
    canonical,
    digest,
    snapshot,
)


def command(**changes: Any) -> Command:
    return Command.model_validate(
        {
            "capability": "summarize",
            "alias": "local-ci",
            "prompt_name": "t06-test",
            "prompt_version": "1",
            "template": "Summarize ${input}",
            "input": {"value": 5},
            "module": "research",
            "operation": "explain",
            "trace_id": "t06-test",
            "provider_max_attempts": 2,
            "synthetic": True,
            **changes,
        }
    )


def test_canonical_exact_input_and_template() -> None:
    first = snapshot(command(input={"z": 1, "a": ["中文", 2]}))
    second = snapshot(command(input={"a": ["中文", 2], "z": 1}))
    assert canonical(first) == canonical(second)
    assert first["input_hash"] == digest(first["input_json"].encode())
    assert first["input_json"] in first["rendered_prompt"]
    assert snapshot(command(input={"z": 2}))["input_hash"] != first["input_hash"]
    with pytest.raises(ValueError):
        snapshot(command(template="missing"))
    with pytest.raises(ValueError):
        snapshot(command(input={"n": float("nan")}))
    with pytest.raises(ValueError):
        snapshot(command(input={"x": "a" * 100_001}))


@pytest.mark.parametrize(
    "change",
    [
        {"prompt_version": ""},
        {"provider": "external"},
        {"model": "alias"},
        {"synthetic": False},
        {"provider_max_attempts": 0},
        {"extra": "rejected"},
    ],
)
def test_missing_version_external_provider_and_unbounded_retry_refused(
    change: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        command(**change)


@pytest.mark.parametrize(
    "changes",
    [
        {"capability": "unconfigured-capability"},
        {"alias": "missing-alias"},
        {"capability": "unconfigured-capability", "alias": "missing-alias"},
    ],
)
def test_routing_rejects_unconfigured_labels_before_snapshot(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="Unconfigured"):
        snapshot(command(**changes))


def test_configured_pairing_is_resolved_and_frozen() -> None:
    routing = RoutingConfig(
        version="test-routing@2",
        capabilities=(CapabilityRoute(capability="summarize", alias="alternate"),),
        models=(ConfiguredModel(alias="local-ci"), ConfiguredModel(alias="alternate")),
    )
    with pytest.raises(ValueError):
        snapshot(command(), routing)  # Both labels exist, but the pairing conflicts.
    frozen = snapshot(command(alias="alternate"), routing)
    assert frozen["resolved_route"]["alias"] == "alternate"
    assert frozen["resolved_route"]["provider"] == "deterministic-local-fake"
    assert frozen["routing"]["version"] == "test-routing@2"
    assert frozen["routing_hash"] == digest(canonical(frozen["routing"]))
    assert frozen["routing_hash"] != snapshot(command())["routing_hash"]
    with pytest.raises(ValidationError):
        routing.__setattr__("version", "overwrite")
    with pytest.raises(ValidationError):
        routing.capabilities[0].__setattr__("alias", "overwrite")
    # A constructed conflicting caller is rejected independently of its type layer.
    with pytest.raises(ValueError, match="conflicts"):
        snapshot(command().model_copy(update={"model": "conflicting-target"}), FAKE_ROUTING)


def test_ambiguous_or_dangling_configuration_is_refused() -> None:
    for routes, models in (
        ((CapabilityRoute(capability="summarize", alias="missing"),), FAKE_ROUTING.models),
        (FAKE_ROUTING.capabilities * 2, FAKE_ROUTING.models),
        (FAKE_ROUTING.capabilities, FAKE_ROUTING.models * 2),
    ):
        with pytest.raises(ValidationError):
            RoutingConfig(version="invalid", capabilities=routes, models=models)
