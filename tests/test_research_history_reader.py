"""Offline Research history: exact owner SQL, CAS and engine-free replay."""

import hashlib
import inspect
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.exc import NoResultFound

from trading_system.de.verified.infrastructure import VerifiedCapability
from trading_system.governance.infrastructure import ScopePolicyHistoryReader
from trading_system.model.infrastructure import GatewayHistoryReader
from trading_system.platform.secrets import SecretRedactor
from trading_system.research.application import assess
from trading_system.research.contracts import METHOD
from trading_system.research.infrastructure import ResearchHistoryReader, ResearchStore

METHOD_NAME = METHOD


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
    def __init__(self, assessment: dict[str, Any] | None, snapshot: dict[str, Any] | None) -> None:
        self.assessment, self.snapshot = assessment, snapshot
        self.statements: list[str] = []

    def execute(self, statement: object, parameters: object = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if "FROM research.assessments a JOIN research.publications p" in sql:
            return _Result(self.assessment)
        if "FROM research.snapshots" in sql:
            return _Result(self.snapshot)
        raise AssertionError(f"unexpected SQL: {sql}")


class _CAS:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.reads: list[str] = []

    def read(self, key: str) -> bytes:
        self.reads.append(key)
        return self.objects[key]

    def put_bytes(self, value: bytes) -> str:
        raise AssertionError("history reader must not write CAS")


class _Contexts:
    def __init__(self, context: dict[str, Any], calls: list[tuple[str, object]]) -> None:
        self.context, self.calls = context, calls

    def research_context(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("context", transaction))
        return self.context


class _Policies:
    def __init__(self, policy: dict[str, Any], calls: list[tuple[str, object]]) -> None:
        self.policy, self.calls = policy, calls

    def research_policy(
        self,
        transaction: object,
        evaluation_id: str,
        *,
        historical: bool = False,
    ) -> dict[str, Any]:
        self.calls.append(("policy-historical", historical))
        if not historical:
            raise AssertionError("history replay must request exact historical policy")
        return self.policy


class _Models:
    def __init__(self, model: dict[str, Any], calls: list[tuple[str, object]]) -> None:
        self.model, self.calls = model, calls

    def research_output(self, transaction: object, request_id: str) -> dict[str, Any]:
        self.calls.append(("model", transaction))
        return self.model


class _MissingModels:
    def research_output(self, transaction: object, request_id: str) -> dict[str, Any]:
        raise KeyError("missing model run")


def _encoded(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _context() -> dict[str, Any]:
    return {
        "owner": "de",
        "contract_version": "de.research-context@1",
        "pit_mode": "SYSTEM_AVAILABLE",
        "cutoff_at": "2026-12-07T08:00:00+00:00",
        "requested_as_of": "2026-12-07T08:00:00+00:00",
        "created_at": "2026-12-07T08:00:02+00:00",
        "conflicts": [],
        "members": [
            {
                "ref": {"object_id": "evidence", "version": "1"},
                "available_at": "2026-12-07T07:00:00+00:00",
                "content": {
                    "facts": {
                        "fixture": True,
                        "extraction": {
                            "extractor": "synthetic-test@1",
                            "fields": {
                                "unaudited": {
                                    "cells": [{"state": "VALUE", "value": False}],
                                }
                            },
                        },
                    }
                },
            }
        ],
    }


def _policy() -> dict[str, Any]:
    return {
        "evaluation_ref": {"object_id": "evaluation", "version": "1"},
        "policy_snapshot_ref": {"object_id": "policy-snapshot", "version": "1"},
        "policy_version": "2026-12-07T07:00:00+00:00",
        "method": "scope.exact@1",
        "input": {
            "provenance": "SYNTHETIC_TEST",
            "subject_ref": {"object_id": "002594.SZ", "version": "1"},
            "as_of": "2026-12-07T08:00:00+00:00",
        },
        "decision": {"outcome": "PASS"},
        "evaluated_at": "2026-12-07T08:00:01+00:00",
    }


def _proposal() -> dict[str, Any]:
    return {
        "schema_version": "research.proposal@1",
        "claims": [
            {
                "evidence_ref": {"object_id": "evidence", "version": "1"},
                "field": "unaudited",
                "slot": "value",
                "value": False,
            }
        ],
        "missing_facts": ["Synthetic follow-up question"],
        "missing_explanations": [],
    }


def _fixture() -> tuple[
    ResearchHistoryReader,
    _Connection,
    list[tuple[str, object]],
    dict[str, Any],
]:
    context, policy, proposal = _context(), _policy(), _proposal()
    model_input = {
        "schema_version": "research.model-input@1",
        "context_ref": {"object_id": "context", "version": "1"},
        "context": context,
        "policy": policy,
        "synthetic_proposal": proposal,
    }
    response = json.dumps(proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    model = {
        "model_request_id": "model-run",
        "call_id": "call",
        "snapshot_ref": "model-snapshot",
        "snapshot_hash": "model-hash",
        "prompt_version": "research-candidates@1",
        "routing": {},
        "resolved_route": {},
        "actual_provider": "deterministic-local-fake",
        "actual_model": "fake-text@1",
        "usage": {
            "input_tokens": 1,
            "output_tokens": 2,
            "cached_tokens": 0,
            "provenance": "DETERMINISTIC_FAKE",
        },
        "trace_id": "SYNTHETIC:research-history",
        "input": model_input,
        "response": response,
        "created_at": "2026-12-07T08:00:03+00:00",
        "result_at": "2026-12-07T08:00:04+00:00",
    }
    raw = _encoded({"method": METHOD_NAME, "model": model})
    snapshot = {
        "id": "snapshot",
        "model_request_id": "model-run",
        "content_key": "snapshot",
        "content_hash": hashlib.sha256(raw).hexdigest(),
    }
    replay = assess(context, response, method=METHOD_NAME)
    stored = json.loads(json.dumps(replay))
    stored.update(
        {
            "assessment_ref": {"object_id": "assessment", "version": "1"},
            "input_snapshot_ref": {"object_id": "snapshot", "version": "1"},
            "context_ref": model_input["context_ref"],
            "policy": policy,
            "model_request_id": "model-run",
            "model_call_id": "call",
            "prompt_version": "research-candidates@1",
            "as_of": context["requested_as_of"],
            "cutoff_at": context["cutoff_at"],
            "generated_at": "2026-12-07T08:00:05+00:00",
            "trace_id": "SYNTHETIC:research-history",
            "workflow_run_id": "run",
            "request_id": "request",
            "attempt_id": "attempt",
        }
    )
    for index, item in enumerate(stored["claims"]):
        item["claim_ref"] = {
            "object_id": "assessment:claim:" + str(index),
            "version": "1",
        }
    for index, item in enumerate(stored["requests"]):
        item.update(
            {
                "request_ref": {
                    "object_id": "assessment:request:" + str(index),
                    "version": "1",
                },
                "assessment_ref": stored["assessment_ref"],
                "context_ref": stored["context_ref"],
                "route": "MAIN",
                "state": "PENDING",
            }
        )
    assessment = {
        "id": "assessment",
        "snapshot_id": "snapshot",
        "run_id": "run",
        "request_id": "request",
        "attempt_id": "attempt",
        "generated_at": datetime(2026, 12, 7, 8, 0, 5, tzinfo=UTC),
        "content": stored,
    }
    calls: list[tuple[str, object]] = []
    reader = ResearchHistoryReader(
        cast(Any, _CAS({"snapshot": raw})),
        "TEST",
        _Contexts(context, calls),
        _Policies(policy, calls),
        _Models(model, calls),
        SecretRedactor(),
    )
    return reader, _Connection(assessment, snapshot), calls, stored


def test_history_reader_is_engine_free_and_has_no_writes() -> None:
    reader, _, _, _ = _fixture()
    assert list(inspect.signature(ResearchHistoryReader).parameters) == [
        "cas",
        "environment",
        "contexts",
        "policies",
        "models",
        "redactor",
    ]
    assert not hasattr(reader, "engine")
    for name in ("freeze", "validate", "publish", "publication", "result", "inspect"):
        assert not hasattr(reader, name)
    assert issubclass(ResearchStore, ResearchHistoryReader)


def test_real_engine_free_owner_composition_is_constructible() -> None:
    cas = cast(Any, _CAS({}))
    models = GatewayHistoryReader(cas, "TEST", SecretRedactor())
    reader = ResearchHistoryReader(
        cas,
        "TEST",
        VerifiedCapability(cas, "TEST"),
        ScopePolicyHistoryReader(cas, "TEST", SecretRedactor()),
        models,
        SecretRedactor(),
    )
    assert not hasattr(reader, "engine")
    assert not hasattr(models, "provider")


def test_thesis_assessment_reuses_exact_owner_sql_and_replays_history() -> None:
    reader, connection, calls, stored = _fixture()
    result = reader.thesis_assessment(connection, {"object_id": "assessment", "version": "1"})

    assert result == stored
    first = connection.statements[0]
    assert "FROM research.assessments a JOIN research.publications p" in first
    assert "ON p.assessment_id=a.id AND p.completion_id=a.completion_id" in first
    assert "WHERE a.id=:id" in first
    assert "FROM research.snapshots" in connection.statements[1]
    assert ("model", connection) in calls
    assert ("policy-historical", True) in calls
    assert ("context", connection) in calls


def test_missing_assessment_or_publication_row_is_refused() -> None:
    reader, connection, _, _ = _fixture()
    connection.assessment = None
    with pytest.raises(NoResultFound):
        reader.thesis_assessment(connection, {"object_id": "assessment", "version": "1"})


def test_missing_original_snapshot_is_refused() -> None:
    reader, connection, _, _ = _fixture()
    connection.snapshot = {
        "id": "snapshot",
        "model_request_id": "model-run",
        "content_key": "missing",
        "content_hash": "0" * 64,
    }
    with pytest.raises(KeyError):
        reader.thesis_assessment(connection, {"object_id": "assessment", "version": "1"})


def test_missing_real_model_run_is_refused() -> None:
    _, connection, _, _ = _fixture()
    connection.snapshot = {
        "id": "snapshot",
        "model_request_id": "model-run",
        "content_key": "snapshot",
        "content_hash": hashlib.sha256(b"{}").hexdigest(),
    }
    reader = ResearchHistoryReader(
        cast(Any, _CAS({"snapshot": b"{}"})),
        "TEST",
        cast(Any, None),
        cast(Any, None),
        _MissingModels(),
        SecretRedactor(),
    )
    # The missing Model row fails before the fake snapshot/context pair is used.
    with pytest.raises(KeyError, match="missing model run"):
        reader._load(  # noqa: SLF001 - exact historical entry under test
            cast(Any, connection),
            {"input_snapshot_ref": {"object_id": "snapshot", "version": "1"}},
            historical=True,
        )


def test_history_reader_refuses_live_replay() -> None:
    reader, connection, calls, _ = _fixture()
    with pytest.raises(ValueError, match="exact historical replay"):
        reader._load(  # noqa: SLF001 - exact historical entry under test
            cast(Any, connection),
            {"input_snapshot_ref": {"object_id": "snapshot", "version": "1"}},
        )
    assert not any(name == "model" for name, _ in calls)


@pytest.mark.parametrize(
    "ref",
    [
        {"object_id": "assessment"},
        {"object_id": "assessment", "version": "2"},
        {"object_id": "assessment", "version": "1", "extra": True},
    ],
)
def test_assessment_ref_must_be_exact(ref: dict[str, Any]) -> None:
    reader, connection, _, _ = _fixture()
    with pytest.raises(ValueError):
        reader.thesis_assessment(connection, ref)
    assert connection.statements == []


def test_production_store_keeps_identity_check_and_write_paths() -> None:
    _, _, _, _ = _fixture()
    identity = ("ai_investment_test", "ts_test")
    probe = SimpleNamespace(execute=lambda statement: SimpleNamespace(one=lambda: identity))
    engine = SimpleNamespace(connect=lambda: nullcontext(probe))
    store = ResearchStore(
        cast(Any, engine),
        cast(Any, None),
        "TEST",
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        SecretRedactor(),
    )
    assert cast(Any, store.engine) is engine
    for name in ("prepare", "freeze", "validate", "publish", "publication", "result"):
        assert callable(getattr(store, name))

    wrong = SimpleNamespace(execute=lambda statement: SimpleNamespace(one=lambda: ("x", "y")))
    with pytest.raises(ValueError, match="Research database identity mismatch"):
        ResearchStore(
            cast(Any, SimpleNamespace(connect=lambda: nullcontext(wrong))),
            cast(Any, None),
            "TEST",
            cast(Any, None),
            cast(Any, None),
            cast(Any, None),
            SecretRedactor(),
        )
