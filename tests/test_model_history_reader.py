"""Offline Model history: exact publication SQL and CAS without engine/provider."""

import inspect
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import NoResultFound

from trading_system.model.application import Command, canonical, digest, snapshot
from trading_system.model.contracts import FakeMode
from trading_system.model.fake import FakeProvider
from trading_system.model.infrastructure import GatewayCapability, GatewayHistoryReader
from trading_system.platform.secrets import SecretRedactor

NOW = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)


class _Mappings:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def one(self) -> dict[str, Any]:
        if self._row is None:
            raise NoResultFound("No row was found when one was required")
        return self._row


class _Result:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def mappings(self) -> _Mappings:
        return _Mappings(self._row)


class _Connection:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row
        self.statements: list[str] = []

    def execute(self, statement: object, parameters: object = None) -> _Result:
        self.statements.append(str(statement))
        return _Result(self.row)


class _CAS:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.reads: list[str] = []

    def read(self, key: str) -> bytes:
        self.reads.append(key)
        return self.objects[key]

    def put_bytes(self, value: bytes) -> str:
        raise AssertionError("history reader must not write CAS")


def _snapshot(
    *,
    module: str = "research",
    operation: str = "research.assess@1",
    prompt_version: str = "research-candidates@1",
    mode: FakeMode = "research_proposal",
) -> tuple[Command, bytes]:
    command = Command(
        capability="summarize",
        alias="local-ci",
        prompt_name="research-candidates",
        prompt_version=prompt_version,
        template="SYNTHETIC candidates, not facts: ${input}",
        input={"schema_version": "research.model-input@1"},
        module=module,
        operation=operation,
        trace_id="synthetic-model-history",
        mode=mode,
        provider_max_attempts=1,
        synthetic=True,
    )
    return command, canonical(snapshot(command))


def _row(
    command: Command,
    raw: bytes,
    *,
    actual_provider: str | None = None,
    actual_model: str | None = None,
    failure: str | None = None,
) -> dict[str, Any]:
    return {
        "snapshot_ref": "snapshot",
        "snapshot_hash": digest(raw),
        "created_at": NOW,
        "result_at": NOW,
        "call_id": "call",
        "content": {
            "actual_provider": command.provider if actual_provider is None else actual_provider,
            "actual_model": command.model if actual_model is None else actual_model,
            "failure": failure,
            "usage": {
                "input_tokens": 1,
                "output_tokens": 2,
                "cached_tokens": 0,
                "provenance": "DETERMINISTIC_FAKE",
            },
            "response": '{"claims":[]}',
        },
    }


def test_history_reader_is_engine_and_provider_free() -> None:
    reader = GatewayHistoryReader(cast(Any, None), "TEST", SecretRedactor())
    assert list(inspect.signature(GatewayHistoryReader).parameters) == [
        "cas",
        "environment",
        "redactor",
    ]
    assert not hasattr(reader, "engine")
    assert not hasattr(reader, "provider")
    for name in ("validate", "publish", "publication", "inspect", "response"):
        assert not hasattr(reader, name)
    assert issubclass(GatewayCapability, GatewayHistoryReader)


def test_research_output_reuses_exact_publication_and_cas_sql() -> None:
    command, raw = _snapshot()
    row = _row(command, raw)
    connection, cas = _Connection(row), _CAS({"snapshot": raw})
    result = GatewayHistoryReader(cast(Any, cas), "TEST", SecretRedactor()).research_output(
        connection, "model-run"
    )

    assert len(connection.statements) == 1
    statement = connection.statements[0]
    assert "FROM model.results p JOIN model.runs r ON r.id=p.model_run_id" in statement
    assert "JOIN model.outcomes o ON o.call_id=p.call_id" in statement
    assert "JOIN model.publications b ON b.result_id=p.id" in statement
    assert "WHERE r.id=:id" in statement
    assert cas.reads == ["snapshot"]
    assert result["model_request_id"] == "model-run"
    assert result["call_id"] == "call"
    assert result["snapshot_ref"] == "snapshot"
    assert result["snapshot_hash"] == digest(raw)
    assert result["prompt_version"] == "research-candidates@1"
    assert result["input"] == command.input
    assert result["created_at"] == NOW.isoformat()
    assert result["result_at"] == NOW.isoformat()


def test_missing_model_run_row_is_refused() -> None:
    connection = _Connection(None)
    with pytest.raises(NoResultFound):
        GatewayHistoryReader(cast(Any, _CAS({})), "TEST", SecretRedactor()).research_output(
            connection, "missing-run"
        )


def test_missing_original_snapshot_is_refused() -> None:
    command, raw = _snapshot()
    connection, cas = _Connection(_row(command, raw)), _CAS({})
    with pytest.raises(KeyError):
        GatewayHistoryReader(cast(Any, cas), "TEST", SecretRedactor()).research_output(
            connection, "model-run"
        )
    assert cas.reads == ["snapshot"]


def test_non_research_run_is_refused() -> None:
    command, raw = _snapshot(module="thesis", operation="thesis.submit@1", mode="success")
    connection = _Connection(_row(command, raw))
    with pytest.raises(ValueError, match="Exact T08 Fake ModelRun required"):
        GatewayHistoryReader(
            cast(Any, _CAS({"snapshot": raw})), "TEST", SecretRedactor()
        ).research_output(connection, "model-run")


@pytest.mark.parametrize(
    ("actual_provider", "actual_model", "failure"),
    [
        ("external-provider", "fake-text@1", None),
        ("deterministic-local-fake", "other-model", None),
        ("deterministic-local-fake", "fake-text@1", "PROVIDER_ERROR"),
    ],
)
def test_unproven_actual_fake_identity_or_failure_is_refused(
    actual_provider: str,
    actual_model: str,
    failure: str | None,
) -> None:
    command, raw = _snapshot()
    row = _row(
        command,
        raw,
        actual_provider=actual_provider,
        actual_model=actual_model,
        failure=failure,
    )
    with pytest.raises(ValueError, match="Successful actual Fake identity required"):
        GatewayHistoryReader(
            cast(Any, _CAS({"snapshot": raw})), "TEST", SecretRedactor()
        ).research_output(_Connection(row), "model-run")


def test_production_gateway_keeps_identity_probe_and_fake_provider() -> None:
    identity = ("ai_investment_test", "ts_test")
    probe = SimpleNamespace(execute=lambda statement: SimpleNamespace(one=lambda: identity))
    engine = SimpleNamespace(connect=lambda: nullcontext(probe))
    capability = GatewayCapability(
        cast(Any, engine),
        cast(Any, None),
        "TEST",
        cast(Any, SimpleNamespace(now=lambda: NOW)),
        cast(Any, Mock()),
        SecretRedactor(),
    )
    assert cast(Any, capability.engine) is engine
    assert isinstance(capability.provider, FakeProvider)


def test_production_gateway_still_refuses_wrong_database_identity() -> None:
    identity = ("ai_investment_test", "other_user")
    probe = SimpleNamespace(execute=lambda statement: SimpleNamespace(one=lambda: identity))
    engine = SimpleNamespace(connect=lambda: nullcontext(probe))
    with pytest.raises(ValueError, match="Gateway database identity mismatch"):
        GatewayCapability(
            cast(Any, engine),
            cast(Any, None),
            "TEST",
            cast(Any, SimpleNamespace(now=lambda: NOW)),
            cast(Any, Mock()),
            SecretRedactor(),
        )
