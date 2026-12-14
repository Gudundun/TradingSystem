"""Offline determinism tests for the OpenAI-compatible local adapter.

Every test runs against a real ``ThreadingHTTPServer`` bound to 127.0.0.1:0; there
is no external network and no third-party SDK. Failure paths assert the closed set
of adapter failure codes, and secret values never appear in any result field.
"""

import hashlib
import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from pydantic import SecretStr

from trading_system.model import openai_adapter
from trading_system.model.contracts import Provider, ProviderRequest
from trading_system.model.openai_adapter import (
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
    extract_json_object,
)
from trading_system.platform.secrets import SecretRedactor

LOCAL_BASE = "http://127.0.0.1:3425/v1"
SECRET = "sk-test-super-secret-value"


def _completion(
    content: str | None,
    *,
    model: str = "server-model@9",
    finish_reason: str = "stop",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        document["usage"] = usage
    return document


def _encode(document: dict[str, Any]) -> bytes:
    return json.dumps(document).encode("utf-8")


@contextmanager
def serve(
    post: list[tuple[int, bytes]],
    *,
    get: list[tuple[int, bytes]] | None = None,
    delay: float = 0.0,
) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Run a scripted OpenAI-compatible server on an ephemeral loopback port."""
    requests: list[dict[str, Any]] = []
    get_responses = get if get is not None else []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length))
            requests.append(
                {
                    "path": self.path,
                    "headers": {key.lower(): value for key, value in self.headers.items()},
                    "payload": payload,
                }
            )
            if delay:
                time.sleep(delay)
            status, body = post.pop(0) if post else (500, b"{}")
            self._write(status, body)

        def do_GET(self) -> None:
            status, body = get_responses.pop(0) if get_responses else (500, b"{}")
            self._write(status, body)

        def _write(self, status: int, body: bytes) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _provider(base_url: str, **overrides: Any) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(OpenAICompatibleConfig(base_url=base_url, **overrides))


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _request(model: str) -> ProviderRequest:
    return ProviderRequest(
        logical_request_id="logical-request-1",
        call_id="call-1",
        prompt_version="prompt@1",
        rendered_prompt="Render the frozen prompt.",
        input_json='{"symbol": "SYNTHETIC.TEST"}',
        requested_provider="magpie-local",
        requested_model=model,
        mode="success",
    )


def test_generate_chat_reports_server_identity_and_usage() -> None:
    usage = {
        "prompt_tokens": 12,
        "completion_tokens": 34,
        "prompt_tokens_details": {"cached_tokens": 5},
    }
    body = _encode(_completion("hello", model="server-model@9", usage=usage))
    with serve([(200, body)]) as (base_url, requests):
        result = _provider(base_url).generate_chat("system", "user", model="client-model@1")
    assert result.ok is True
    assert result.requested_model == "client-model@1"
    assert result.actual_model == "server-model@9"
    assert result.actual_provider == "magpie-local"
    assert result.base_url == base_url
    assert result.content == "hello"
    assert result.finish_reason == "stop"
    assert result.truncated is False
    assert (result.input_tokens, result.output_tokens, result.cached_tokens) == (12, 34, 5)
    assert result.usage_provenance == "UNKNOWN"
    assert result.cost_source == "UNKNOWN"
    assert result.failure is None
    assert result.raw_response_sha256 == hashlib.sha256(body).hexdigest()
    assert isinstance(result.latency_ms, int)
    assert requests[0]["path"] == "/v1/chat/completions"
    assert requests[0]["payload"]["model"] == "client-model@1"


def test_generate_chat_accepts_top_level_cached_tokens() -> None:
    usage = {"prompt_tokens": 7, "completion_tokens": 3, "cached_tokens": 2}
    body = _encode(_completion("hi", usage=usage))
    with serve([(200, body)]) as (base_url, _):
        result = _provider(base_url).generate_chat("system", "user")
    assert (result.input_tokens, result.output_tokens, result.cached_tokens) == (7, 3, 2)


def test_generate_chat_missing_usage_stays_unknown() -> None:
    body = _encode(_completion("hi"))
    with serve([(200, body)]) as (base_url, _):
        result = _provider(base_url).generate_chat("system", "user")
    assert result.ok is True
    assert result.input_tokens is None
    assert result.output_tokens is None
    assert result.cached_tokens is None
    assert result.cost_source == "UNKNOWN"
    assert result.usage_provenance == "UNKNOWN"


def test_generate_chat_marks_truncated_on_length() -> None:
    body = _encode(_completion("partial", finish_reason="length"))
    with serve([(200, body)]) as (base_url, _):
        result = _provider(base_url).generate_chat("system", "user")
    assert result.ok is True
    assert result.finish_reason == "length"
    assert result.truncated is True


def test_generate_chat_json_mode_retries_without_response_format() -> None:
    rejected = _encode({"error": {"message": "response_format is not supported"}})
    accepted = _encode(_completion('{"answer": 1}'))
    with serve([(400, rejected), (200, accepted)]) as (base_url, requests):
        result = _provider(base_url).generate_chat("system", "user", json_mode=True)
    assert result.ok is True
    assert len(requests) == 2
    assert requests[0]["payload"]["response_format"] == {"type": "json_object"}
    assert "response_format" not in requests[1]["payload"]


def test_generate_chat_json_mode_success_keeps_response_format() -> None:
    body = _encode(_completion('{"answer": 1}'))
    with serve([(200, body)]) as (base_url, requests):
        result = _provider(base_url).generate_chat("system", "user", json_mode=True)
    assert result.ok is True
    assert len(requests) == 1
    assert requests[0]["payload"]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("status", [429, 500])
def test_http_error_is_fail_closed(status: int) -> None:
    with serve([(status, b'{"error": "boom"}')]) as (base_url, _):
        result = _provider(base_url).generate_chat("system", "user")
    assert result.ok is False
    assert result.content is None
    assert result.actual_model is None
    assert result.failure is not None
    assert result.failure.startswith("PROVIDER_HTTP_ERROR")
    assert str(status) in result.failure


def test_timeout_is_classified() -> None:
    with serve([(200, b"{}")], delay=1.2) as (base_url, _):
        result = _provider(base_url, timeout_seconds=1.0).generate_chat("system", "user")
    assert result.ok is False
    assert result.failure == "PROVIDER_TIMEOUT"


def test_connection_failure_is_network_error() -> None:
    port = _closed_port()
    result = _provider(f"http://127.0.0.1:{port}/v1").generate_chat("system", "user")
    assert result.ok is False
    assert result.failure == "PROVIDER_NETWORK_ERROR"


def test_malformed_json_is_fail_closed() -> None:
    with serve([(200, b"not-json")]) as (base_url, _):
        result = _provider(base_url).generate_chat("system", "user")
    assert result.failure == "PROVIDER_MALFORMED_RESPONSE"


def test_empty_choices_are_fail_closed() -> None:
    body = _encode({"model": "server-model@9", "choices": []})
    with serve([(200, body)]) as (base_url, _):
        result = _provider(base_url).generate_chat("system", "user")
    assert result.failure == "PROVIDER_MALFORMED_RESPONSE"


@pytest.mark.parametrize("content", [None, "", "   "])
def test_empty_content_is_fail_closed(content: str | None) -> None:
    body = _encode(_completion(content))
    with serve([(200, body)]) as (base_url, _):
        result = _provider(base_url).generate_chat("system", "user")
    assert result.ok is False
    assert result.failure == "PROVIDER_EMPTY_CONTENT"


def test_oversized_response_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(openai_adapter, "MAX_RESPONSE_BYTES", 64)
    body = _encode(_completion("x" * 200))
    assert len(body) > 64
    with serve([(200, body)]) as (base_url, _):
        result = _provider(base_url).generate_chat("system", "user")
    assert result.ok is False
    assert result.failure == "PROVIDER_MALFORMED_RESPONSE"


def test_failure_never_leaks_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TS_TEST_LLM_API_KEY", SECRET)
    body = _encode({"error": f"invalid key {SECRET}"})
    with serve([(500, body)]) as (base_url, requests):
        provider = _provider(base_url, api_key_env="TS_TEST_LLM_API_KEY")
        result = provider.generate_chat("system", "user")
    assert result.ok is False
    assert result.failure is not None
    assert SECRET not in result.failure
    assert "[REDACTED]" in result.failure
    assert requests[0]["headers"]["authorization"] == f"Bearer {SECRET}"


def test_explicit_redactor_is_applied() -> None:
    secret = "other-secret-value"
    body = _encode({"error": secret})
    with serve([(500, body)]) as (base_url, _):
        provider = OpenAICompatibleProvider(
            OpenAICompatibleConfig(base_url=base_url),
            redactor=SecretRedactor((SecretStr(secret),)),
        )
        result = provider.generate_chat("system", "user")
    assert result.failure is not None
    assert secret not in result.failure


def test_remote_endpoint_requires_explicit_opt_in() -> None:
    with pytest.raises(
        ValueError, match="Remote model endpoints require explicit allow_remote=True"
    ):
        OpenAICompatibleConfig(base_url="http://192.168.1.5:8000/v1")


def test_remote_endpoint_allowed_when_explicit() -> None:
    config = OpenAICompatibleConfig(base_url="https://api.example.com/v1/", allow_remote=True)
    assert config.base_url == "https://api.example.com/v1"
    assert config.host == "api.example.com"


def test_embedded_credentials_are_rejected() -> None:
    with pytest.raises(ValueError):
        OpenAICompatibleConfig(base_url="http://user:pass@127.0.0.1:8000/v1")


def test_non_http_scheme_is_rejected() -> None:
    with pytest.raises(ValueError):
        OpenAICompatibleConfig(base_url="ftp://127.0.0.1/v1")


def test_missing_host_is_rejected() -> None:
    with pytest.raises(ValueError):
        OpenAICompatibleConfig(base_url="http:///v1")


def test_query_and_fragment_are_rejected() -> None:
    with pytest.raises(ValueError):
        OpenAICompatibleConfig(base_url="http://127.0.0.1:3425/v1?token=x")


def test_loopback_aliases_are_allowed() -> None:
    assert OpenAICompatibleConfig(base_url="http://localhost:3425/v1").host == "localhost"
    assert OpenAICompatibleConfig(base_url="http://[::1]:3425/v1").host == "::1"


def test_trailing_slash_is_normalized() -> None:
    config = OpenAICompatibleConfig(base_url="http://127.0.0.1:3425/v1///")
    assert config.base_url == "http://127.0.0.1:3425/v1"


def test_config_is_frozen_and_forbids_extra_fields() -> None:
    config = OpenAICompatibleConfig()
    with pytest.raises(ValueError):
        config.model = "changed"  # type: ignore[misc]
    with pytest.raises(ValueError):
        OpenAICompatibleConfig.model_validate({"base_url": LOCAL_BASE, "unexpected": True})


def test_from_env_reads_all_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TS_LLM_BASE_URL", "http://127.0.0.1:9999/v1/")
    monkeypatch.setenv("TS_LLM_MODEL", "workbuddy/other")
    monkeypatch.setenv("TS_LLM_PROVIDER", "custom-provider")
    monkeypatch.setenv("TS_LLM_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("TS_LLM_ALLOW_REMOTE", "0")
    monkeypatch.setenv("TS_LLM_API_KEY_ENV", "MY_KEY")
    config = OpenAICompatibleConfig.from_env()
    assert config.base_url == "http://127.0.0.1:9999/v1"
    assert config.model == "workbuddy/other"
    assert config.provider_name == "custom-provider"
    assert config.timeout_seconds == 30.0
    assert config.allow_remote is False
    assert config.api_key_env == "MY_KEY"


def test_from_env_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "TS_LLM_BASE_URL",
        "TS_LLM_MODEL",
        "TS_LLM_PROVIDER",
        "TS_LLM_TIMEOUT_SECONDS",
        "TS_LLM_ALLOW_REMOTE",
        "TS_LLM_API_KEY_ENV",
    ):
        monkeypatch.delenv(name, raising=False)
    config = OpenAICompatibleConfig.from_env()
    assert config.base_url == "http://127.0.0.1:3425/v1"
    assert config.model == "workbuddy/deepseek-v4.1-flash"
    assert config.provider_name == "magpie-local"
    assert config.timeout_seconds == 90.0
    assert config.allow_remote is False
    assert config.api_key_env is None


@pytest.mark.parametrize("value", ["1", "true", "TRUE"])
def test_from_env_allow_remote_truthy(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TS_LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("TS_LLM_ALLOW_REMOTE", value)
    assert OpenAICompatibleConfig.from_env().allow_remote is True


@pytest.mark.parametrize(
    "content",
    [
        '{"answer": 1}',
        '```json\n{"answer": 1}\n```',
        '<think>hidden</think>\n```json\n{"answer": 1}\n```',
        '<think>hidden</think>{"answer": 1}',
        '```\n{"answer": 1}\n```',
    ],
)
def test_extract_json_object_accepts_wrapped_payloads(content: str) -> None:
    assert extract_json_object(content) == {"answer": 1}


@pytest.mark.parametrize("content", ["not json", "[1, 2]", "```json\n[1]\n```"])
def test_extract_json_object_rejects_non_objects(content: str) -> None:
    with pytest.raises(ValueError):
        extract_json_object(content)


def test_health_check_lists_models() -> None:
    body = _encode({"data": [{"id": "model-a"}, {"id": "model-b"}, {"object": "x"}]})
    with serve([], get=[(200, body)]) as (base_url, _):
        ok, models, error = _provider(base_url).health_check()
    assert ok is True
    assert models == ["model-a", "model-b"]
    assert error is None


def test_health_check_reports_http_error() -> None:
    with serve([], get=[(500, b"{}")]) as (base_url, _):
        ok, models, error = _provider(base_url).health_check()
    assert ok is False
    assert models == []
    assert error == "PROVIDER_HTTP_ERROR: HTTP 500"


def test_health_check_reports_malformed_body() -> None:
    with serve([], get=[(200, b"not-json")]) as (base_url, _):
        ok, models, error = _provider(base_url).health_check()
    assert ok is False
    assert models == []
    assert error == "PROVIDER_MALFORMED_RESPONSE"


def test_health_check_reports_connection_failure() -> None:
    provider = _provider(f"http://127.0.0.1:{_closed_port()}/v1")
    ok, models, error = provider.health_check()
    assert ok is False
    assert models == []
    assert error == "PROVIDER_NETWORK_ERROR"


def test_generate_conforms_to_provider_protocol() -> None:
    body = _encode(_completion("reply", model="server-actual@1"))
    with serve([(200, body)]) as (base_url, requests):
        provider: Provider = OpenAICompatibleProvider(
            OpenAICompatibleConfig(base_url=base_url, model="config-model@1")
        )
        reply = provider.generate(_request("fake-text@1"))
    assert reply.actual_provider == "magpie-local"
    assert reply.actual_model == "server-actual@1"
    assert reply.content == "reply"
    assert reply.usage.provenance == "UNKNOWN"
    assert reply.usage.cost_amount is None
    assert reply.usage.cost_source == "UNKNOWN"
    assert reply.usage.input_tokens is None
    assert reply.failure is None
    assert reply.truncated is False
    assert requests[0]["payload"]["model"] == "config-model@1"


def test_generate_passes_explicit_requested_model() -> None:
    body = _encode(_completion("reply"))
    with serve([(200, body)]) as (base_url, requests):
        _provider(base_url).generate(_request("requested-model@2"))
    assert requests[0]["payload"]["model"] == "requested-model@2"


def test_generate_reports_failure_without_content() -> None:
    with serve([(503, b"{}")]) as (base_url, _):
        reply = _provider(base_url).generate(_request("model@1"))
    assert reply.content is None
    assert reply.actual_model is None
    assert reply.failure is not None
    assert reply.failure.startswith("PROVIDER_HTTP_ERROR")
    assert reply.truncated is False


def test_r1_p2_3_redirect_refused_to_preserve_loopback_guard() -> None:
    class _RedirectHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", "https://evil.example/v1/chat/completions")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = _provider(f"http://127.0.0.1:{port}/v1").generate_chat("sys", "user")
    finally:
        server.shutdown()
        server.server_close()
    assert result.ok is False
    assert result.failure is not None
    assert "redirect refused" in result.failure
