"""T06 deterministic local Fake Provider for CI; no network, clock, file or DB state.

The reply is a pure function of the frozen request: equal ``input_json`` and
``rendered_prompt`` always produce the same bytes, while ``call_id``, the
requested provider/model and the logical request id never change the generated
content. Usage counts are Unicode character counts (``len`` of ``str``) labelled
``DETERMINISTIC_FAKE``; they are not tokenizer results and not billing, and cost
stays UNKNOWN. Failure modes keep whatever actual identity and fake counts are
available instead of fabricating a successful reply.

``research_proposal`` is a controlled synthetic-candidate echo, not validation
or reasoning: it returns ``synthetic_proposal`` verbatim as canonical JSON and
never judges a Research Proposal's business correctness. A business-invalid
candidate therefore reaches the Research owner unchanged for rejection there.
"""

import hashlib
import json
from typing import get_args

from trading_system.model.contracts import (
    DEFINITION,
    FAKE_MODEL,
    FAKE_PROVIDER,
    FakeMode,
    ProviderReply,
    ProviderRequest,
    Usage,
)

# Actual model reported for the deliberate identity_mismatch mode.
MISMATCH_MODEL = "unexpected-fake-text@0"
# Modes that return no content and a failure code instead of a reply.
FAILURE_BY_MODE = {"error": "PROVIDER_ERROR", "timeout": "PROVIDER_TIMEOUT"}
RESEARCH_INPUT_SCHEMA = "research.model-input@1"
# One fixed message for every malformed research input; it never carries the
# input bytes, so a rejected request cannot leak through the exception text.
RESEARCH_INPUT_ERROR = (
    "research_proposal input must be a JSON object with schema_version "
    f"{RESEARCH_INPUT_SCHEMA!r} and an object synthetic_proposal"
)
# The frozen contract stays the single source of truth for accepted modes;
# ``FakeMode`` is a PEP 695 alias, so its members live on ``__value__``.
SUPPORTED_MODES = frozenset(get_args(FakeMode.__value__))


class FakeProvider:
    """Local adapter registered for T06; never presented as a real supplier."""

    def generate(self, request: ProviderRequest) -> ProviderReply:
        if request.mode not in SUPPORTED_MODES:
            # The message names the mode alone and never carries request content.
            raise ValueError(f"unsupported fake mode: {request.mode}")
        actual_provider, actual_model = _identity(request.mode)
        failure = FAILURE_BY_MODE.get(request.mode)
        if failure is not None:
            return ProviderReply(
                actual_provider=actual_provider,
                actual_model=actual_model,
                content=None,
                usage=_counted_usage(request, content=None),
                failure=failure,
            )
        if request.mode == "malformed":
            # No content and no failure code: the Gateway decides what this means.
            return ProviderReply(
                actual_provider=actual_provider,
                actual_model=actual_model,
                content=None,
                usage=_counted_usage(request, content=None),
            )
        if request.mode == "research_proposal":
            content = _synthetic_proposal(request)
            return ProviderReply(
                actual_provider=actual_provider,
                actual_model=actual_model,
                content=content,
                usage=_counted_usage(request, content=content),
            )
        attempt = _attempt(request)
        if request.mode == "missing_usage":
            return ProviderReply(
                actual_provider=actual_provider,
                actual_model=actual_model,
                content=attempt,
                usage=Usage(
                    input_tokens=None,
                    output_tokens=None,
                    cached_tokens=None,
                    provenance="UNKNOWN",
                ),
            )
        if request.mode == "truncated":
            truncated = attempt[: max(1, len(attempt) // 2)]
            return ProviderReply(
                actual_provider=actual_provider,
                actual_model=actual_model,
                content=truncated,
                usage=_counted_usage(request, content=truncated),
                truncated=True,
            )
        return ProviderReply(
            actual_provider=actual_provider,
            actual_model=actual_model,
            content=attempt,
            usage=_counted_usage(request, content=attempt),
        )


def _identity(mode: FakeMode) -> tuple[str | None, str | None]:
    """Identity this adapter really used; never copied from the requested one."""
    if mode == "missing_identity":
        return None, None
    if mode == "identity_mismatch":
        return FAKE_PROVIDER, MISMATCH_MODEL
    return FAKE_PROVIDER, FAKE_MODEL


def _synthetic_proposal(request: ProviderRequest) -> str:
    """Echo the frozen synthetic candidate as canonical JSON, no business checks."""
    try:
        payload = json.loads(request.input_json)
    except ValueError:
        raise ValueError(RESEARCH_INPUT_ERROR) from None
    if not isinstance(payload, dict):
        raise ValueError(RESEARCH_INPUT_ERROR)
    if payload.get("schema_version") not in {RESEARCH_INPUT_SCHEMA, "research.model-input@2"}:
        raise ValueError(RESEARCH_INPUT_ERROR)
    proposal = payload.get("synthetic_proposal")
    if not isinstance(proposal, dict):
        raise ValueError(RESEARCH_INPUT_ERROR)
    try:
        return json.dumps(
            proposal,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except TypeError, ValueError:
        # Non-finite numbers parse as floats but are not canonical JSON.
        raise ValueError(RESEARCH_INPUT_ERROR) from None


def _attempt(request: ProviderRequest) -> str:
    """Hash the frozen inputs instead of echoing them back as reply text."""
    preimage = json.dumps(
        {"input_json": request.input_json, "rendered_prompt": request.rendered_prompt},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(preimage.encode("utf-8")).hexdigest()
    return json.dumps(
        {
            "definition": DEFINITION,
            "deterministic": True,
            "input_chars": len(request.input_json),
            "rendered_chars": len(request.rendered_prompt),
            "sha256": digest,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _counted_usage(request: ProviderRequest, content: str | None) -> Usage:
    """Character counts only; output length is None when no content was produced."""
    return Usage(
        input_tokens=len(request.rendered_prompt),
        output_tokens=None if content is None else len(content),
        cached_tokens=0,
        provenance="DETERMINISTIC_FAKE",
    )
