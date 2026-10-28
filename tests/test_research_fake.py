"""T08-S01 ``research_proposal`` mode: a controlled synthetic-candidate echo.

Every assertion drives the real local ``FakeProvider``. The mode only returns
``synthetic_proposal`` as canonical JSON; it does not verify a Research Proposal,
so business-invalid candidates pass through for the Research owner to reject.
No database, network or external business service takes part.
"""

import json
from typing import Any, get_args

import pytest

from trading_system.model.contracts import (
    FAKE_MODEL,
    FAKE_PROVIDER,
    FakeMode,
    ProviderReply,
    ProviderRequest,
)
from trading_system.model.fake import RESEARCH_INPUT_ERROR, FakeProvider

SCHEMA = "research.model-input@1"
PROMPT = "Frozen research candidate prompt."
SENTINEL = "SENTINEL-DO-NOT-LEAK-4f1c"
LEGACY_MODES: tuple[FakeMode, ...] = (
    "success",
    "error",
    "timeout",
    "malformed",
    "missing_usage",
    "identity_mismatch",
    "missing_identity",
    "truncated",
)
# Bytes frozen at the pre-T08 Fake; the new mode must not alter legacy replies.
REGRESSION_INPUT = json.dumps({"symbol": "SYNTHETIC.TEST", "question": "fixture"})
REGRESSION_PROMPT = "Frozen regression prompt."
EXPECTED_SUCCESS = (
    '{"definition":"t06.fake-model@1","deterministic":true,"input_chars":51,'
    '"rendered_chars":25,'
    '"sha256":"a50de94525dafc39f680060de31d2d39a934c0992e2a622ae4778eff491dc928"}'
)

PROPOSAL: dict[str, Any] = {
    "schema_version": "research.proposal@1",
    "claims": [
        {
            "evidence_ref": {"object_id": "doc-synthetic-1", "version": "1"},
            "field": "revenue",
            "slot": "current",
            "value": "0",
        }
    ],
    "missing_facts": [],
    "missing_explanations": [],
}


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def research_input(proposal: object) -> str:
    return json.dumps({"schema_version": SCHEMA, "synthetic_proposal": proposal})


def make_request(
    input_json: str,
    *,
    mode: FakeMode = "research_proposal",
    call_id: str = "call-research-0001",
    rendered_prompt: str = PROMPT,
) -> ProviderRequest:
    return ProviderRequest(
        logical_request_id="logical-t08-s01",
        call_id=call_id,
        prompt_version="prompt@1",
        rendered_prompt=rendered_prompt,
        input_json=input_json,
        requested_provider="requested-provider@1",
        requested_model="requested-model@1",
        mode=mode,
    )


def reply_for(
    input_json: str,
    *,
    mode: FakeMode = "research_proposal",
    call_id: str = "call-research-0001",
    rendered_prompt: str = PROMPT,
) -> ProviderReply:
    return FakeProvider().generate(
        make_request(
            input_json,
            mode=mode,
            call_id=call_id,
            rendered_prompt=rendered_prompt,
        )
    )


def test_valid_proposal_is_echoed_as_canonical_json() -> None:
    reply = reply_for(research_input(PROPOSAL))
    assert reply.content == canonical(PROPOSAL)
    assert json.loads(reply.content) == PROPOSAL
    assert reply.failure is None
    assert reply.truncated is False


def test_canonical_form_sorts_keys_keeps_utf8_and_compacts() -> None:
    proposal = {"b": "中文", "a": {"z": False, "y": "0"}}
    reply = reply_for(research_input(proposal))
    assert reply.content == '{"a":{"y":"0","z":false},"b":"中文"}'
    assert "中文" in reply.content
    assert ": " not in reply.content
    assert ", " not in reply.content


def test_zero_and_false_survive_instead_of_becoming_empty() -> None:
    proposal = {"count": 0, "flag": False, "text": "", "nothing": None}
    content = reply_for(research_input(proposal)).content
    assert content == '{"count":0,"flag":false,"nothing":null,"text":""}'
    decoded = json.loads(content)
    assert decoded["count"] == 0 and decoded["flag"] is False
    assert decoded["nothing"] is None and decoded["text"] == ""


def test_empty_proposal_object_is_a_valid_echo() -> None:
    assert reply_for(research_input({})).content == "{}"


def test_claims_outside_the_frozen_context_are_still_only_echoed() -> None:
    proposal = {
        "schema_version": "research.proposal@1",
        "claims": [
            {
                "evidence_ref": {"object_id": "not-in-context", "version": "9"},
                "field": "market_share",
                "slot": "current",
                "value": "99",
            }
        ],
        "missing_facts": [],
        "missing_explanations": [],
    }
    reply = reply_for(research_input(proposal))
    # The Fake performs no context lookup or evidence verification.
    assert reply.content == canonical(proposal)
    assert reply.failure is None


def test_business_invalid_candidate_is_passed_through_unevaluated() -> None:
    malformed_business = {
        "schema_version": "research.proposal@9",
        "claims": "not-a-list",
        "extra": [1, 2, 3],
    }
    reply = reply_for(research_input(malformed_business))
    assert reply.content == canonical(malformed_business)


def test_echo_does_not_reuse_the_hashed_legacy_payload() -> None:
    request = make_request(research_input(PROPOSAL))
    reply = FakeProvider().generate(request)
    assert reply.content is not None
    assert '"definition"' not in reply.content
    assert request.rendered_prompt not in reply.content
    assert request.call_id not in reply.content


def test_identity_usage_and_cost_follow_the_existing_fake_markers() -> None:
    reply = reply_for(research_input(PROPOSAL))
    assert (reply.actual_provider, reply.actual_model) == (FAKE_PROVIDER, FAKE_MODEL)
    assert reply.usage.provenance == "DETERMINISTIC_FAKE"
    assert reply.usage.input_tokens == len(PROMPT)
    assert reply.usage.output_tokens == len(reply.content or "")
    assert reply.usage.cached_tokens == 0
    assert reply.usage.cost_amount is None
    assert reply.usage.currency is None
    assert reply.usage.pricing_rule_version is None
    assert reply.usage.cost_source == "UNKNOWN"


def test_runtime_is_reproducible_and_ignores_call_id() -> None:
    first = reply_for(research_input(PROPOSAL))
    assert reply_for(research_input(PROPOSAL)) == first
    assert reply_for(research_input(PROPOSAL), call_id="call-other").content == first.content


def test_content_follows_the_proposal_but_usage_follows_the_prompt() -> None:
    base = reply_for(research_input(PROPOSAL))
    changed = reply_for(research_input({**PROPOSAL, "missing_facts": ["revenue"]}))
    assert base.content != changed.content
    reprompted = reply_for(research_input(PROPOSAL), rendered_prompt="A longer prompt body.")
    assert reprompted.content == base.content
    assert reprompted.usage.input_tokens != base.usage.input_tokens


INVALID_INPUTS: tuple[tuple[str, str], ...] = (
    ("invalid-json", '{"schema_version": "' + SCHEMA + '"'),
    ("trailing-sentinel", "not-json " + SENTINEL),
    ("json-array", json.dumps([SENTINEL])),
    ("json-string", json.dumps(SENTINEL)),
    ("json-number", "1"),
    ("json-null", "null"),
    ("missing-schema", json.dumps({"synthetic_proposal": {}, "note": SENTINEL})),
    (
        "wrong-schema",
        json.dumps({"schema_version": "research.model-input@999", "synthetic_proposal": {}}),
    ),
    (
        "non-text-schema",
        json.dumps({"schema_version": 1, "synthetic_proposal": {}, "note": SENTINEL}),
    ),
    ("missing-proposal", json.dumps({"schema_version": SCHEMA, "note": SENTINEL})),
    ("proposal-array", json.dumps({"schema_version": SCHEMA, "synthetic_proposal": []})),
    (
        "proposal-null",
        json.dumps({"schema_version": SCHEMA, "synthetic_proposal": None}),
    ),
    (
        "proposal-text",
        json.dumps({"schema_version": SCHEMA, "synthetic_proposal": SENTINEL}),
    ),
    (
        "proposal-number",
        json.dumps({"schema_version": SCHEMA, "synthetic_proposal": 0}),
    ),
    (
        "non-finite-number",
        '{"schema_version":"' + SCHEMA + '","synthetic_proposal":{"n":NaN},'
        '"note":"' + SENTINEL + '"}',
    ),
)


@pytest.mark.parametrize(
    ("input_json",),
    [(value,) for _, value in INVALID_INPUTS],
    ids=[name for name, _ in INVALID_INPUTS],
)
def test_malformed_research_input_raises_one_fixed_error(input_json: str) -> None:
    with pytest.raises(ValueError) as caught:
        reply_for(input_json)
    assert str(caught.value) == RESEARCH_INPUT_ERROR
    assert SENTINEL not in str(caught.value)
    if SENTINEL in input_json:
        assert input_json not in str(caught.value)


def test_error_message_is_identical_across_failure_kinds() -> None:
    messages = set()
    for _, input_json in INVALID_INPUTS:
        with pytest.raises(ValueError) as caught:
            reply_for(input_json)
        messages.add(str(caught.value))
    assert messages == {RESEARCH_INPUT_ERROR}


def test_malformed_candidate_never_returns_a_reply() -> None:
    with pytest.raises(ValueError):
        reply_for(research_input("not-an-object"))
    with pytest.raises(ValueError):
        reply_for(json.dumps({"schema_version": SCHEMA, "synthetic_proposal": []}))


def test_research_mode_is_registered_next_to_the_frozen_legacy_modes() -> None:
    assert set(get_args(FakeMode.__value__)) == {*LEGACY_MODES, "research_proposal"}


def test_legacy_success_bytes_are_unchanged() -> None:
    reply = reply_for(REGRESSION_INPUT, mode="success", rendered_prompt=REGRESSION_PROMPT)
    assert reply.content == EXPECTED_SUCCESS


@pytest.mark.parametrize("mode", LEGACY_MODES)
def test_legacy_modes_still_emit_no_cost_and_their_own_shapes(mode: FakeMode) -> None:
    reply = reply_for(REGRESSION_INPUT, mode=mode, rendered_prompt=REGRESSION_PROMPT)
    assert reply.usage.cost_source == "UNKNOWN"
    assert reply.usage.cost_amount is None
    if mode in ("error", "timeout", "malformed"):
        assert reply.content is None
    else:
        assert reply.content is not None
