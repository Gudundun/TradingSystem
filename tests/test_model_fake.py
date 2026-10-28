"""T06-S01 local Fake Provider: deterministic replies across every frozen mode.

Every assertion exercises a real ``FakeProvider.generate`` call. The Fake is a CI
stand-in only: its character counts are labelled DETERMINISTIC_FAKE, never a
tokenizer or billing result, and cost stays UNKNOWN for all modes.
"""

import json
from dataclasses import replace
from typing import cast, get_args

import pytest

from trading_system.model.contracts import (
    DEFINITION,
    FAKE_MODEL,
    FAKE_PROVIDER,
    FakeMode,
    Provider,
    ProviderReply,
    ProviderRequest,
    Usage,
)
from trading_system.model.fake import MISMATCH_MODEL, FakeProvider

MODES: tuple[FakeMode, ...] = get_args(FakeMode.__value__)
CONTENT_MODES: tuple[FakeMode, ...] = (
    "success",
    "identity_mismatch",
    "missing_identity",
    "truncated",
)
PLAIN_CONTENT_MODES: tuple[FakeMode, ...] = (
    "success",
    "identity_mismatch",
    "missing_identity",
)
NO_CONTENT_MODES: tuple[FakeMode, ...] = ("error", "timeout", "malformed")
DEFAULT_PROMPT = "Prompt body for the deterministic fake reply."
DEFAULT_INPUT = json.dumps({"symbol": "SYNTHETIC.TEST", "question": "fixture"})


def make_request(
    mode: FakeMode = "success",
    *,
    call_id: str = "call-0001",
    rendered_prompt: str = DEFAULT_PROMPT,
    input_json: str = DEFAULT_INPUT,
    requested_provider: str = "requested-provider@1",
    requested_model: str = "requested-model@1",
) -> ProviderRequest:
    return ProviderRequest(
        logical_request_id="logical-t06-s01",
        call_id=call_id,
        prompt_version="prompt@1",
        rendered_prompt=rendered_prompt,
        input_json=input_json,
        requested_provider=requested_provider,
        requested_model=requested_model,
        mode=mode,
    )


def reply_for(
    mode: FakeMode = "success",
    *,
    call_id: str = "call-0001",
    rendered_prompt: str = DEFAULT_PROMPT,
    input_json: str = DEFAULT_INPUT,
    requested_provider: str = "requested-provider@1",
    requested_model: str = "requested-model@1",
) -> ProviderReply:
    if mode == "research_proposal" and input_json == DEFAULT_INPUT:
        input_json = json.dumps(
            {"schema_version": "research.model-input@1", "synthetic_proposal": {}}
        )
    return FakeProvider().generate(
        make_request(
            mode,
            call_id=call_id,
            rendered_prompt=rendered_prompt,
            input_json=input_json,
            requested_provider=requested_provider,
            requested_model=requested_model,
        )
    )


def test_every_frozen_mode_is_covered_here() -> None:
    assert set(MODES) == {
        "success",
        "error",
        "timeout",
        "malformed",
        "missing_usage",
        "identity_mismatch",
        "missing_identity",
        "truncated",
        "research_proposal",
    }


@pytest.mark.parametrize("mode", MODES)
def test_cost_is_unknown_in_every_mode(mode: FakeMode) -> None:
    usage = reply_for(mode).usage
    assert usage.cost_amount is None
    assert usage.currency is None
    assert usage.pricing_rule_version is None
    assert usage.cost_source == "UNKNOWN"


@pytest.mark.parametrize("mode", MODES)
def test_usage_provenance_is_declared(mode: FakeMode) -> None:
    usage = reply_for(mode).usage
    expected = "UNKNOWN" if mode == "missing_usage" else "DETERMINISTIC_FAKE"
    assert usage.provenance == expected


@pytest.mark.parametrize("mode", CONTENT_MODES)
def test_content_modes_produce_content_without_a_failure(mode: FakeMode) -> None:
    reply = reply_for(mode)
    assert reply.content
    assert reply.failure is None


@pytest.mark.parametrize("mode", PLAIN_CONTENT_MODES)
def test_plain_content_modes_return_a_hashed_payload(mode: FakeMode) -> None:
    reply = reply_for(mode)
    assert reply.content is not None
    payload = json.loads(reply.content)
    assert payload["definition"] == DEFINITION
    assert payload["deterministic"] is True
    assert len(payload["sha256"]) == 64


def test_truncated_content_is_a_cut_of_the_full_payload() -> None:
    full = reply_for()
    assert full.content is not None
    cut = reply_for("truncated")
    assert cut.content is not None
    assert cut.content == full.content[: max(1, len(full.content) // 2)]
    assert cut.content != full.content


@pytest.mark.parametrize("mode", PLAIN_CONTENT_MODES)
def test_plain_content_modes_count_output_characters(mode: FakeMode) -> None:
    reply = reply_for(mode)
    assert reply.content is not None
    assert reply.usage.input_tokens == len(DEFAULT_PROMPT)
    assert reply.usage.output_tokens == len(reply.content)
    assert reply.truncated is False


@pytest.mark.parametrize("mode", NO_CONTENT_MODES)
def test_no_content_modes_never_report_output_counts(mode: FakeMode) -> None:
    reply = reply_for(mode)
    assert reply.content is None
    assert reply.usage.output_tokens is None
    assert reply.usage.input_tokens == len(DEFAULT_PROMPT)


def test_failure_modes_use_the_frozen_failure_codes() -> None:
    error = reply_for("error")
    timeout = reply_for("timeout")
    assert error.failure == "PROVIDER_ERROR"
    assert timeout.failure == "PROVIDER_TIMEOUT"
    for reply in (error, timeout):
        assert reply.truncated is False
        assert reply.content is None
        assert reply.actual_provider == FAKE_PROVIDER
        assert reply.actual_model == FAKE_MODEL


def test_malformed_leaves_the_verdict_to_the_gateway() -> None:
    reply = reply_for("malformed")
    assert reply.content is None
    assert reply.failure is None
    assert reply.truncated is False


def test_missing_usage_reports_unknown_without_zero_billing() -> None:
    reply = reply_for("missing_usage")
    assert reply.content is not None
    assert reply.failure is None
    assert reply.usage == Usage(
        input_tokens=None,
        output_tokens=None,
        cached_tokens=None,
        provenance="UNKNOWN",
    )


def test_truncated_returns_a_prefix_and_flags_the_reply() -> None:
    full = reply_for()
    cut = reply_for("truncated")
    assert full.truncated is False
    assert cut.truncated is True
    assert cut.failure is None
    assert full.content is not None and cut.content is not None
    assert cut.content == full.content[: max(1, len(full.content) // 2)]
    assert len(cut.content) < len(full.content)
    assert cut.usage.output_tokens == len(cut.content)


def test_actual_identity_is_not_copied_from_the_requested_identity() -> None:
    reply = reply_for(
        requested_provider="some-other-provider@9",
        requested_model="some-other-model@9",
    )
    assert (reply.actual_provider, reply.actual_model) == (FAKE_PROVIDER, FAKE_MODEL)
    assert reply.actual_provider != "some-other-provider@9"
    assert reply.actual_model != "some-other-model@9"


def test_identity_mismatch_reports_a_different_actual_model() -> None:
    reply = reply_for("identity_mismatch")
    assert reply.actual_model == MISMATCH_MODEL
    assert reply.actual_model != FAKE_MODEL
    assert reply.actual_model != make_request().requested_model
    assert reply.actual_provider == FAKE_PROVIDER


def test_missing_identity_keeps_content_but_leaves_identity_unknown() -> None:
    reply = reply_for("missing_identity")
    assert reply.actual_provider is None
    assert reply.actual_model is None
    assert reply.content is not None
    assert reply.failure is None


def test_identical_inputs_are_reproducible_across_calls() -> None:
    for mode in MODES:
        assert reply_for(mode) == reply_for(mode)


def test_content_follows_rendered_prompt_changes() -> None:
    base = reply_for()
    changed = reply_for(rendered_prompt="A different prompt body entirely.")
    assert base.content != changed.content
    assert base.usage.input_tokens != changed.usage.input_tokens


def test_content_follows_input_json_changes() -> None:
    base = reply_for()
    changed = reply_for(input_json=json.dumps({"symbol": "OTHER.TEST", "question": "fixture"}))
    assert base.content != changed.content


def test_both_frozen_inputs_are_bound_into_the_digest() -> None:
    """Swapping the two frozen inputs must not produce the same reply."""
    swapped = reply_for(input_json=DEFAULT_PROMPT, rendered_prompt=DEFAULT_INPUT)
    assert swapped.content != reply_for().content


@pytest.mark.parametrize("call_id", ["call-0001", "call-0002", "fresh-attempt"])
def test_call_id_does_not_change_semantic_content(call_id: str) -> None:
    assert reply_for(call_id=call_id).content == reply_for().content
    assert reply_for("truncated", call_id=call_id).content == reply_for("truncated").content


def test_requested_identity_does_not_change_content_or_usage() -> None:
    baseline = reply_for()
    other = reply_for(requested_provider="other@1", requested_model="other-model@1")
    assert other.content == baseline.content
    assert other.usage == baseline.usage


def test_reply_never_echoes_the_source_input() -> None:
    request = make_request()
    reply = FakeProvider().generate(request)
    assert reply.content is not None
    assert request.input_json not in reply.content
    assert request.rendered_prompt not in reply.content
    assert request.call_id not in reply.content


def test_unsupported_mode_raises_without_leaking_input() -> None:
    request = make_request()
    bad = replace(request, mode=cast(FakeMode, "no-such-mode"))
    with pytest.raises(ValueError) as caught:
        FakeProvider().generate(bad)
    message = str(caught.value)
    assert "no-such-mode" in message
    assert request.input_json not in message
    assert request.rendered_prompt not in message


def test_fake_satisfies_the_frozen_provider_protocol() -> None:
    provider: Provider = FakeProvider()
    assert provider.generate(make_request()).actual_model == FAKE_MODEL
