"""OpenAI-compatible local HTTP model adapter built on the standard library.

The adapter speaks the minimal ``/chat/completions`` and ``/models`` surface of an
OpenAI-compatible endpoint. It is a transport boundary only: it never prices a
call, never invents token counts and never rewrites the identity a server reports.
Token provenance and cost stay ``UNKNOWN`` because no authoritative billing
telemetry exists for a local server.

Local endpoints are the default. A non-loopback host is refused unless the frozen
configuration explicitly sets ``allow_remote=True``. An API key is read from an
environment variable named by configuration; the plaintext value is never stored
in the configuration, and every failure string passes through ``SecretRedactor``.
"""

import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from trading_system.model.contracts import FAKE_MODEL, ProviderReply, ProviderRequest, Usage
from trading_system.platform.secrets import SecretRedactor

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_BASE_URL = "http://127.0.0.1:3425/v1"
DEFAULT_MODEL = "workbuddy/deepseek-v4.1-flash"
DEFAULT_PROVIDER_NAME = "magpie-local"
DEFAULT_TIMEOUT_SECONDS = 90.0
REMOTE_GUARD_MESSAGE = "Remote model endpoints require explicit allow_remote=True"

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _normalize_base_url(value: str) -> str:
    """Validate a base URL and drop trailing slashes from its path."""
    parts = urllib.parse.urlsplit(value.strip())
    if parts.scheme not in {"http", "https"}:
        raise ValueError("Model endpoint must use http or https")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Model endpoint must not embed credentials")
    if not parts.hostname:
        raise ValueError("Model endpoint must include a host")
    try:
        _ = parts.port
    except ValueError:
        raise ValueError("Model endpoint must include a valid port") from None
    if parts.query or parts.fragment:
        raise ValueError("Model endpoint must not include a query or fragment")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


class OpenAICompatibleConfig(BaseModel):
    """Frozen transport configuration; it holds an env var name, never a key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    provider_name: str = DEFAULT_PROVIDER_NAME
    timeout_seconds: float = Field(default=DEFAULT_TIMEOUT_SECONDS, ge=1.0, le=300.0)
    allow_remote: bool = False
    api_key_env: str | None = None

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        return _normalize_base_url(value)

    @model_validator(mode="after")
    def _guard_local_only(self) -> Self:
        if not self.allow_remote and self.host not in LOOPBACK_HOSTS:
            raise ValueError(REMOTE_GUARD_MESSAGE)
        return self

    @property
    def host(self) -> str:
        return urllib.parse.urlsplit(self.base_url).hostname or ""

    @classmethod
    def from_env(cls) -> Self:
        """Build configuration from ``TS_LLM_*`` variables, keeping local defaults."""
        timeout_text = os.environ.get("TS_LLM_TIMEOUT_SECONDS", "").strip()
        return cls(
            base_url=os.environ.get("TS_LLM_BASE_URL") or DEFAULT_BASE_URL,
            model=os.environ.get("TS_LLM_MODEL") or DEFAULT_MODEL,
            provider_name=os.environ.get("TS_LLM_PROVIDER") or DEFAULT_PROVIDER_NAME,
            timeout_seconds=float(timeout_text) if timeout_text else DEFAULT_TIMEOUT_SECONDS,
            allow_remote=os.environ.get("TS_LLM_ALLOW_REMOTE", "").strip().lower() in {"1", "true"},
            api_key_env=os.environ.get("TS_LLM_API_KEY_ENV") or None,
        )


class ChatCompletionResult(BaseModel):
    """One transport attempt; identity and usage are reported, never assumed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    requested_model: str
    actual_provider: str
    actual_model: str | None
    base_url: str
    content: str | None
    finish_reason: str | None
    truncated: bool
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    usage_provenance: Literal["UNKNOWN"] = "UNKNOWN"
    cost_source: Literal["UNKNOWN"] = "UNKNOWN"
    failure: str | None = None
    raw_response_sha256: str | None = None
    latency_ms: int


def extract_json_object(content: str) -> dict[str, Any]:
    """Strip reasoning blocks and Markdown fences, then parse one JSON object."""
    text = _THINK_BLOCK.sub("", content)
    fenced = _FENCE.search(text)
    if fenced is not None:
        text = fenced.group(1)
    text = text.strip()
    try:
        payload = json.loads(text)
    except ValueError:
        raise ValueError("Model content is not valid JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("Model content is not a JSON object")
    return payload


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every 3xx redirect so a local endpoint cannot forward keys/prompts remotely."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise _RequestFailure(f"PROVIDER_HTTP_ERROR: HTTP {code} redirect refused")


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


class _RequestFailure(Exception):
    """Internal transport failure carrying one closed-set failure code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class OpenAICompatibleProvider:
    """Standard-library adapter; local loopback endpoints unless explicitly widened."""

    def __init__(
        self,
        config: OpenAICompatibleConfig | None = None,
        *,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self._config = config if config is not None else OpenAICompatibleConfig.from_env()
        self._redactor = redactor if redactor is not None else SecretRedactor()
        api_key = (
            os.environ.get(self._config.api_key_env) or None
            if self._config.api_key_env is not None
            else None
        )
        self._api_key = api_key
        self._secret_redactor = (
            SecretRedactor((SecretStr(api_key),)) if api_key is not None else SecretRedactor()
        )

    def generate(self, request: ProviderRequest) -> ProviderReply:
        """Satisfy the frozen ``Provider`` protocol through ``generate_chat``."""
        result = self.generate_chat(
            request.rendered_prompt,
            request.input_json,
            model=request.requested_model,
        )
        return ProviderReply(
            actual_provider=result.actual_provider,
            actual_model=result.actual_model,
            content=result.content,
            usage=Usage(
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cached_tokens=result.cached_tokens,
                provenance="UNKNOWN",
                cost_amount=None,
                currency=None,
                pricing_rule_version=None,
                cost_source="UNKNOWN",
            ),
            failure=result.failure,
            truncated=result.truncated,
        )

    def generate_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        model: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        json_mode: bool = False,
    ) -> ChatCompletionResult:
        """Send one chat completion attempt and classify every failure path."""
        selected_model = self._select_model(model)
        payload: dict[str, Any] = {
            "model": selected_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        started = time.monotonic()
        try:
            status, body = self._post(payload)
            if json_mode and status == 400 and _rejects_response_format(body):
                payload.pop("response_format", None)
                status, body = self._post(payload)
        except _RequestFailure as failure:
            return self._failure_result(selected_model, failure.code, started)
        if status >= 400:
            detail = _failure_detail(body)
            return self._failure_result(
                selected_model,
                f"PROVIDER_HTTP_ERROR: HTTP {status} {detail}".strip(),
                started,
                body=body,
            )
        return self._parse_result(selected_model, body, started)

    def health_check(self) -> tuple[bool, list[str], str | None]:
        """Report whether ``/models`` is reachable and which model ids it lists."""
        request = urllib.request.Request(
            self._endpoint("/models"), headers=self._headers(), method="GET"
        )
        try:
            status, body = self._open(request)
        except _RequestFailure as failure:
            return False, [], failure.code
        if status >= 400:
            return False, [], f"PROVIDER_HTTP_ERROR: HTTP {status}"
        try:
            document = json.loads(body)
        except ValueError:
            return False, [], "PROVIDER_MALFORMED_RESPONSE"
        if not isinstance(document, dict):
            return False, [], "PROVIDER_MALFORMED_RESPONSE"
        entries = document.get("data")
        if not isinstance(entries, list):
            return False, [], "PROVIDER_MALFORMED_RESPONSE"
        model_ids: list[str] = []
        for entry in entries:
            if isinstance(entry, dict):
                identifier = entry.get("id")
                if isinstance(identifier, str) and identifier:
                    model_ids.append(identifier)
        return True, model_ids, None

    def _select_model(self, requested: str | None) -> str:
        """Use a real requested model; the T06 fake alias falls back to configuration."""
        if requested is not None and requested != "" and requested != FAKE_MODEL:
            return requested
        return self._config.model

    def _parse_result(
        self, requested_model: str, body: bytes, started: float
    ) -> ChatCompletionResult:
        try:
            document = json.loads(body)
        except ValueError:
            return self._failure_result(
                requested_model, "PROVIDER_MALFORMED_RESPONSE", started, body=body
            )
        if not isinstance(document, dict):
            return self._failure_result(
                requested_model, "PROVIDER_MALFORMED_RESPONSE", started, body=body
            )
        choices = document.get("choices")
        if not isinstance(choices, list) or not choices:
            return self._failure_result(
                requested_model, "PROVIDER_MALFORMED_RESPONSE", started, body=body
            )
        first = choices[0]
        if not isinstance(first, dict):
            return self._failure_result(
                requested_model, "PROVIDER_MALFORMED_RESPONSE", started, body=body
            )
        message = first.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            return self._failure_result(
                requested_model, "PROVIDER_EMPTY_CONTENT", started, body=body
            )
        finish_reason = _string_or_none(first.get("finish_reason"))
        input_tokens, output_tokens, cached_tokens = _usage_counts(document)
        return ChatCompletionResult(
            ok=True,
            requested_model=requested_model,
            actual_provider=self._config.provider_name,
            actual_model=_string_or_none(document.get("model")),
            base_url=self._config.base_url,
            content=content,
            finish_reason=finish_reason,
            truncated=finish_reason == "length",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            failure=None,
            raw_response_sha256=hashlib.sha256(body).hexdigest(),
            latency_ms=_elapsed_ms(started),
        )

    def _failure_result(
        self,
        requested_model: str,
        failure: str,
        started: float,
        *,
        body: bytes | None = None,
    ) -> ChatCompletionResult:
        return ChatCompletionResult(
            ok=False,
            requested_model=requested_model,
            actual_provider=self._config.provider_name,
            actual_model=None,
            base_url=self._config.base_url,
            content=None,
            finish_reason=None,
            truncated=False,
            input_tokens=None,
            output_tokens=None,
            cached_tokens=None,
            failure=self._redact(failure),
            raw_response_sha256=None if body is None else hashlib.sha256(body).hexdigest(),
            latency_ms=_elapsed_ms(started),
        )

    def _endpoint(self, path: str) -> str:
        return f"{self._config.base_url}{path}"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "TradingSystem-model-adapter/1",
        }
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _post(self, payload: dict[str, Any]) -> tuple[int, bytes]:
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        request = urllib.request.Request(
            self._endpoint("/chat/completions"),
            data=data,
            headers=self._headers(),
            method="POST",
        )
        return self._open(request)

    def _open(self, request: urllib.request.Request) -> tuple[int, bytes]:
        try:
            with _NO_REDIRECT_OPENER.open(
                request, timeout=self._config.timeout_seconds
            ) as response:
                return response.status, _read_body(response)
        except urllib.error.HTTPError as error:
            try:
                return error.code, _read_body(error)
            finally:
                error.close()
        except TimeoutError:
            raise _RequestFailure("PROVIDER_TIMEOUT") from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise _RequestFailure("PROVIDER_TIMEOUT") from None
            raise _RequestFailure("PROVIDER_NETWORK_ERROR") from None
        except OSError, http.client.HTTPException:
            raise _RequestFailure("PROVIDER_NETWORK_ERROR") from None

    def _redact(self, value: str) -> str:
        redacted = self._secret_redactor.redact(self._redactor.redact(value))
        return redacted if isinstance(redacted, str) else str(redacted)


def _read_body(stream: Any) -> bytes:
    """Read at most ``MAX_RESPONSE_BYTES`` and fail closed on anything larger."""
    try:
        body = stream.read(MAX_RESPONSE_BYTES + 1)
    except TimeoutError:
        raise _RequestFailure("PROVIDER_TIMEOUT") from None
    except OSError, http.client.HTTPException:
        raise _RequestFailure("PROVIDER_NETWORK_ERROR") from None
    if not isinstance(body, bytes) or len(body) > MAX_RESPONSE_BYTES:
        raise _RequestFailure("PROVIDER_MALFORMED_RESPONSE") from None
    return body


def _rejects_response_format(body: bytes) -> bool:
    return "response_format" in body.decode("utf-8", "replace").lower()


def _failure_detail(body: bytes) -> str:
    text = body[:2000].decode("utf-8", "replace")
    return " ".join(text.split())[:200]


def _string_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def _usage_counts(document: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    usage = document.get("usage")
    if not isinstance(usage, dict):
        return None, None, None
    cached = _optional_int(usage.get("cached_tokens"))
    if cached is None:
        details = usage.get("prompt_tokens_details")
        if isinstance(details, dict):
            cached = _optional_int(details.get("cached_tokens"))
    return (
        _optional_int(usage.get("prompt_tokens")),
        _optional_int(usage.get("completion_tokens")),
        cached,
    )


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))
