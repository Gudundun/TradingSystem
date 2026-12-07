"""Offline checks for the published Learning history read path."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Connection

from tests.test_t18p_recovery_checks import (
    DECLARED_AT,
    FakeConnection,
    _cas,
    _horizon,
    _horizon_receipt,
    _Result,
)
from trading_system.learning.contracts import EvaluationHorizon
from trading_system.learning.infrastructure import encoded
from trading_system.learning.publication.infrastructure import (
    LearningHistoryReader,
    LearningStore,
    business_key,
    digest,
)
from trading_system.learning.workflow_contracts import DEFINITION, OPERATION, parse
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_recovery_checks import (
    LEARNING_REVISION,
    SCHEDULE_EVENTS_REVISION,
    LearningHorizonIntegrityError,
    LearningPublicationIntegrity,
    LearningPublicationIntegrityError,
    verify_learning_publications,
)
from trading_system.portfolio.contracts import PortfolioStateRef
from trading_system.thesis.contracts import AssessmentRef
from trading_system.workflow.contracts import ExecutionPolicy


def _operation(operation_id: str, horizon: EvaluationHorizon) -> dict[str, Any]:
    return {
        "contract_version": DEFINITION,
        "applicability": "SYNTHETIC_TEST_ONLY",
        "operation_id": operation_id,
        "kind": "DECLARE",
        "horizon": horizon.model_dump(mode="json"),
        "horizon_ref": None,
        "predecessor_ref": None,
        "review": None,
        "source_review_ref": None,
        "change_kind": None,
        "reason": None,
    }


def _frozen_declaration(
    cas: LocalCAS,
    horizon: EvaluationHorizon,
    *,
    declared_at: datetime = DECLARED_AT,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    command = parse(_operation(str(uuid4()), horizon))
    receipt = _horizon_receipt(horizon, declared_at)
    horizon_key = cas.put_bytes(encoded(receipt))
    frozen = {
        "command": command.model_dump(mode="json"),
        "body": {
            "declaration": receipt,
            "horizon_key": horizon_key,
            "production_activation": False,
            "execution_authority": False,
        },
        "frozen_at": declared_at.isoformat(),
    }
    raw = encoded(frozen)
    input_row = {
        "id": command.operation_id,
        "kind": "DECLARE",
        "business_key": business_key(command),
        "command": command.model_dump(mode="json"),
        "content_key": cas.put_bytes(raw),
        "content_hash": hashlib.sha256(raw).hexdigest(),
        "frozen_at": declared_at,
    }
    return input_row, frozen, horizon_key


def _published_declaration(
    cas: LocalCAS,
    horizon: EvaluationHorizon,
    *,
    generated_at: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    input_row, frozen, horizon_key = _frozen_declaration(cas, horizon)
    generated = generated_at or (DECLARED_AT + timedelta(hours=1))
    content = LearningHistoryReader(cas)._content(
        frozen, "run-1", "request-1", "attempt-1", generated
    )
    result_row = {
        "id": input_row["id"],
        "content": content,
        "content_hash": digest(content),
        "request_id": "request-1",
        "attempt_id": "attempt-1",
        "run_id": "run-1",
        "generated_at": generated,
    }
    admission_specification = {
        "value": 0,
        "policy": asdict(ExecutionPolicy(3, 60, 10, 1)),
        "definition": DEFINITION,
        "environment": "TEST",
        "inputs": frozen["command"],
    }
    specification = {
        **admission_specification,
        "inputs": {"learning_input_ref": {"object_id": input_row["id"], "version": "1"}},
        "admission_specification": admission_specification,
    }
    publication_row = {
        "outbox_result": input_row["id"],
        "request_id": "request-1",
        "attempt_id": "attempt-1",
        "attempt_request": "request-1",
        "published_at": generated,
        "request_run": "run-1",
        "completion_id": "completion-1",
        "request_completion": "completion-1",
        "specification": specification,
        "operation": OPERATION,
        "run_specification": specification,
    }
    horizon_row = {
        "horizon_id": horizon.horizon_id,
        "version": horizon.version,
        "declaration_id": input_row["id"],
        "horizon_key": horizon_key,
    }
    return input_row, result_row, publication_row, horizon_row


def _published_review_without_body(
    cas: LocalCAS, declaration_id: str, horizon_key: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    command = parse(
        {
            "contract_version": DEFINITION,
            "applicability": "SYNTHETIC_TEST_ONLY",
            "operation_id": str(uuid4()),
            "kind": "REVIEW",
            "horizon": None,
            "horizon_ref": {"object_id": declaration_id, "version": "1"},
            "predecessor_ref": None,
            "review": {
                "contract_version": "learning.review@1",
                "applicability": "SYNTHETIC_TEST_ONLY",
                "horizon_key": horizon_key,
                "decision_ref": {"object_id": "decision-1", "version": "1"},
                "plan_ref": None,
                "fill_ref": None,
                "accounting_ref": None,
                "end_market_ref": {"object_id": "market-1", "version": "1"},
            },
            "source_review_ref": None,
            "change_kind": None,
            "reason": None,
        }
    )
    frozen = {
        "command": command.model_dump(mode="json"),
        "body": {},
        "frozen_at": (DECLARED_AT + timedelta(hours=2)).isoformat(),
    }
    raw = encoded(frozen)
    input_row = {
        "id": command.operation_id,
        "kind": "REVIEW",
        "business_key": business_key(command),
        "command": command.model_dump(mode="json"),
        "content_key": cas.put_bytes(raw),
        "content_hash": hashlib.sha256(raw).hexdigest(),
        "frozen_at": DECLARED_AT + timedelta(hours=2),
    }
    result_row = {
        "id": command.operation_id,
        "content": {"kind": "REVIEW"},
        "content_hash": digest({"kind": "REVIEW"}),
        "request_id": "request-2",
        "attempt_id": "attempt-2",
        "run_id": "run-2",
        "generated_at": DECLARED_AT + timedelta(hours=2),
    }
    return input_row, result_row


class _PublicationConnection(FakeConnection):
    def __init__(
        self,
        *,
        input_rows: Sequence[Mapping[str, Any]],
        result_rows: Sequence[Mapping[str, Any]],
        publication_rows: Sequence[Mapping[str, Any]],
        horizon_rows: Sequence[Mapping[str, Any]],
        relations: Mapping[str, tuple[str, bool, bool]] | None = None,
        revision: str = LEARNING_REVISION,
        request_rows: Sequence[Mapping[str, Any]] | None = None,
    ) -> None:
        self.input_rows = {str(row["id"]): row for row in input_rows}
        self.result_rows = {str(row["id"]): row for row in result_rows}
        self.publication_rows = {str(row["outbox_result"]): row for row in publication_rows}
        self.horizon_rows = tuple(horizon_rows)
        self.workflow_relations = {
            name: ("r", False, False) for name in ("requests", "runs", "attempts")
        }
        self.request_rows = (
            tuple(_request(row) for row in publication_rows)
            if request_rows is None
            else tuple(request_rows)
        )
        self.orphan_outbox = False
        self.publication_relations = (
            {
                name: ("r", False, False)
                for name in (
                    "inputs",
                    "results",
                    "publications",
                    "outbox",
                    "horizons",
                )
            }
            if relations is None
            else dict(relations)
        )
        super().__init__(
            revisions=(revision,),
            rows=tuple(input_rows),
            horizons=horizon_rows,
            results={
                str(row["id"]): {
                    "content": row["content"],
                    "content_hash": row["content_hash"],
                    "generated_at": row["generated_at"],
                }
                for row in result_rows
            },
        )

    def execute(self, statement: object, params: object = None) -> _Result:
        sql = str(statement)
        if "c.relname = ANY(:names)" in sql:
            self.statements.append(sql)
            assert isinstance(params, dict)
            if params["schema"] == "learning":
                relations = self.publication_relations
            else:
                assert params["schema"] == "workflow"
                relations = self.workflow_relations
            return _Result(
                rows=tuple(
                    {
                        "relation": name,
                        "relkind": kind,
                        "relrowsecurity": rls,
                        "relforcerowsecurity": forced,
                        "has_children": False,
                    }
                    for name, (kind, rls, forced) in sorted(relations.items())
                    if name in params["names"]
                )
            )
        if "FROM learning.inputs WHERE id=:id" in sql:
            self.statements.append(sql)
            assert isinstance(params, dict)
            found = self.input_rows.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if sql.strip() == "SELECT id FROM learning.inputs ORDER BY id":
            self.statements.append(sql)
            return _Result(scalar_values=tuple(sorted(self.input_rows)))
        if sql.strip() == "SELECT id FROM learning.results ORDER BY id":
            self.statements.append(sql)
            return _Result(scalar_values=tuple(sorted(self.result_rows)))
        if "FROM learning.results WHERE id=:id" in sql:
            self.statements.append(sql)
            assert isinstance(params, dict)
            found = self.result_rows.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "FROM ONLY learning.publications p" in sql:
            self.statements.append(sql)
            assert "FROM ONLY learning.outbox o" in sql
            missing_results = any(key not in self.result_rows for key in self.publication_rows)
            return _Result(scalar_value=missing_results or self.orphan_outbox)
        if "FROM ONLY workflow.runs r" in sql:
            self.statements.append(sql)
            assert params == {"operation": OPERATION, "definition": DEFINITION}
            assert "LEFT JOIN ONLY workflow.requests q" in sql
            assert "later.ordinal>a.ordinal" in sql
            return _Result(rows=self.request_rows)
        if "FROM learning.publications p" in sql:
            self.statements.append(sql)
            assert isinstance(params, dict)
            found = self.publication_rows.get(str(params["id"]))
            return _Result(rows=() if found is None else (found,))
        if "FROM learning.horizons WHERE declaration_id=:id" in sql:
            self.statements.append(sql)
            assert isinstance(params, dict)
            matches = tuple(
                row for row in self.horizon_rows if str(row["declaration_id"]) == str(params["id"])
            )
            return _Result(rows=matches)
        return super().execute(statement, params)


def _verify(connection: _PublicationConnection, cas: LocalCAS) -> LearningPublicationIntegrity:
    return verify_learning_publications(cast(Connection, connection), cas)


def _request(publication: Mapping[str, Any], **changes: Any) -> dict[str, Any]:
    return {
        "run_id": publication["request_run"],
        "run_definition": DEFINITION,
        "run_specification": publication["specification"],
        "run_state": changes.get("state", "SUCCEEDED"),
        "id": publication["request_id"],
        "step": 0,
        "operation": OPERATION,
        "specification": publication["specification"],
        "state": "SUCCEEDED",
        "result_ref": publication["outbox_result"],
        "attempt_id": publication["attempt_id"],
        "attempt_state": "SUCCEEDED",
        "attempt_ordinal": 1,
        "attempts": 1,
        "has_later_attempt": False,
        **changes,
    }


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"state": "RUNNING", "attempt_state": "RUNNING", "result_ref": None}, None),
        ({"state": "READY", "result_ref": None}, "invalid unconfirmed"),
        ({"state": "TERMINAL_FAILURE", "result_ref": None}, "invalid unconfirmed"),
        ({"result_ref": "other-result"}, "no matching publication"),
        ({"attempt_state": "FAILED"}, "attempt and publication differ"),
        ({"attempt_id": "other-attempt"}, "attempt and publication differ"),
        ({"attempts": 2}, "attempt and publication differ"),
        ({"has_later_attempt": True}, "attempt and publication differ"),
        ({"run_state": "FAILED"}, "run and request completion differ"),
    ],
)
def test_learning_publication_requires_exact_t02_state(
    tmp_path: Path, changes: dict[str, Any], error: str | None
) -> None:
    cas = _cas(tmp_path)
    frozen, result, publication, horizon = _published_declaration(cas, _horizon())
    connection = _PublicationConnection(
        input_rows=(frozen,),
        result_rows=(result,),
        publication_rows=(publication,),
        horizon_rows=(horizon,),
        request_rows=(_request(publication, **changes),),
    )
    if error is None:
        assert len(_verify(connection, cas).published) == 1
    else:
        with pytest.raises(LearningPublicationIntegrityError, match=error):
            _verify(connection, cas)


def test_learning_succeeded_request_cannot_be_reported_as_only_frozen(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    frozen, _, publication, _ = _published_declaration(cas, _horizon())
    connection = _PublicationConnection(
        input_rows=(frozen,),
        result_rows=(),
        publication_rows=(),
        horizon_rows=(),
        request_rows=(_request(publication, attempt_state=None, attempt_id=None),),
    )
    with pytest.raises(LearningPublicationIntegrityError, match="no matching publication"):
        _verify(connection, cas)


@pytest.mark.parametrize("defect", ["missing_request", "wrong_tags", "duplicate_request"])
def test_learning_run_cannot_disappear_from_the_reverse_check(tmp_path: Path, defect: str) -> None:
    cas = _cas(tmp_path)
    frozen, _, publication, _ = _published_declaration(cas, _horizon())
    request = _request(publication, state="READY", result_ref=None, run_state="PENDING")
    rows = [request]
    if defect == "missing_request":
        request.update(id=None, step=None, operation=None, specification=None, state=None)
    elif defect == "wrong_tags":
        request.update(operation="other.operation", specification={"definition": "other@1"})
    else:
        rows.append({**request, "id": "second-request", "step": 1})
    connection = _PublicationConnection(
        input_rows=(frozen,),
        result_rows=(),
        publication_rows=(),
        horizon_rows=(),
        request_rows=rows,
    )
    with pytest.raises(LearningPublicationIntegrityError, match="Learning (request|run)"):
        _verify(connection, cas)


def test_learning_ready_request_can_have_only_frozen_input(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    frozen, _, publication, _ = _published_declaration(cas, _horizon())
    request = _request(
        publication,
        state="READY",
        run_state="PENDING",
        result_ref=None,
        attempts=0,
        attempt_id=None,
        attempt_state=None,
        attempt_ordinal=None,
    )
    connection = _PublicationConnection(
        input_rows=(frozen,),
        result_rows=(),
        publication_rows=(),
        horizon_rows=(),
        request_rows=(request,),
    )
    evidence = _verify(connection, cas)
    assert evidence.unpublished == (frozen["id"],)
    assert evidence.published == ()


def test_learning_refuses_a_filtered_workflow_request_scan(tmp_path: Path) -> None:
    connection = _PublicationConnection(
        input_rows=(), result_rows=(), publication_rows=(), horizon_rows=()
    )
    connection.workflow_relations["requests"] = ("r", True, False)
    with pytest.raises(
        LearningPublicationIntegrityError, match=r"workflow\.requests.*row security"
    ):
        _verify(connection, _cas(tmp_path))


@pytest.mark.parametrize("missing", ["result", "publication"])
def test_learning_rejects_an_orphan_publication_or_outbox(tmp_path: Path, missing: str) -> None:
    cas = _cas(tmp_path)
    input_row, _, publication_row, _ = _published_declaration(cas, _horizon())
    connection = _PublicationConnection(
        input_rows=(input_row,),
        result_rows=(),
        publication_rows=(publication_row,) if missing == "result" else (),
        horizon_rows=(),
    )
    connection.orphan_outbox = missing == "publication"
    with pytest.raises(LearningPublicationIntegrityError, match="orphan publication or outbox"):
        _verify(connection, cas)


def test_reader_is_constructed_without_an_engine(tmp_path: Path) -> None:
    reader = LearningHistoryReader(_cas(tmp_path))

    assert issubclass(LearningStore, LearningHistoryReader)
    assert not hasattr(reader, "engine")
    assert not hasattr(reader, "publish")
    assert not hasattr(reader, "freeze")


@pytest.mark.parametrize("revision", [LEARNING_REVISION, SCHEDULE_EVENTS_REVISION])
def test_published_declaration_is_read_and_unpublished_input_is_separated(
    tmp_path: Path, revision: str
) -> None:
    cas = _cas(tmp_path)
    input_row, result_row, publication_row, horizon_row = _published_declaration(cas, _horizon())
    unpublished_horizon = _horizon(
        horizon_id="case-2",
        plan_ref=AssessmentRef(object_id="test-plan-2", version="1"),
        state_ref=PortfolioStateRef(object_id="test-state-2", version=0),
    )
    unpublished, _, _ = _frozen_declaration(cas, unpublished_horizon)
    connection = _PublicationConnection(
        input_rows=(unpublished, input_row),
        result_rows=(result_row,),
        publication_rows=(publication_row,),
        horizon_rows=(horizon_row,),
        revision=revision,
    )

    result = _verify(connection, cas)

    assert result.revision == revision
    assert result.empty is False
    assert [item.result_id for item in result.published] == [input_row["id"]]
    assert result.published[0].kind == "DECLARE"
    assert result.published[0].request_id == "request-1"
    assert result.published[0].attempt_id == "attempt-1"
    assert result.published[0].run_id == "run-1"
    assert result.unpublished == (unpublished["id"],)
    assert result.coverage["unpublished_inputs"] == "FROZEN_BYTES_ONLY"
    assert result.coverage["t02_publication_outbox"] == "EXACT_OWNER_READ"
    assert result.coverage["complete_recovery_set"] is False
    assert all(
        statement.lstrip().upper().startswith("SELECT") for statement in connection.statements
    )
    assert any("FROM learning.publications p" in statement for statement in connection.statements)
    assert any("JOIN workflow.requests q" in statement for statement in connection.statements)
    assert not any(
        keyword in statement.upper()
        for statement in connection.statements
        for keyword in ("INSERT", "UPDATE", "DELETE")
    )


def test_published_review_is_enumerated_not_filtered_to_declarations(
    tmp_path: Path,
) -> None:
    cas = _cas(tmp_path)
    declaration_input, declaration_result, publication_row, horizon_row = _published_declaration(
        cas, _horizon()
    )
    review_input, review_result = _published_review_without_body(
        cas, declaration_input["id"], horizon_row["horizon_key"]
    )
    connection = _PublicationConnection(
        input_rows=(declaration_input, review_input),
        result_rows=(declaration_result, review_result),
        publication_rows=(publication_row,),
        horizon_rows=(horizon_row,),
    )

    with pytest.raises(LearningPublicationIntegrityError, match=review_input["id"]):
        _verify(connection, cas)


@pytest.mark.parametrize("missing", ["publication", "outbox"])
def test_published_result_without_publication_or_outbox_is_refused(
    tmp_path: Path, missing: str
) -> None:
    cas = _cas(tmp_path)
    input_row, result_row, publication_row, horizon_row = _published_declaration(cas, _horizon())
    connection = _PublicationConnection(
        input_rows=(input_row,),
        result_rows=(result_row,),
        publication_rows=() if missing == "publication" else (publication_row,),
        horizon_rows=(horizon_row,),
    )
    if missing == "outbox":
        connection.publication_rows = {}

    with pytest.raises(LearningPublicationIntegrityError, match="publication history"):
        _verify(connection, cas)


def test_missing_published_cas_bytes_are_refused(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    input_row, result_row, publication_row, horizon_row = _published_declaration(cas, _horizon())
    (cas.root / input_row["content_key"]).unlink()
    connection = _PublicationConnection(
        input_rows=(input_row,),
        result_rows=(result_row,),
        publication_rows=(publication_row,),
        horizon_rows=(horizon_row,),
    )

    with pytest.raises(LearningPublicationIntegrityError, match="MISSING_BYTES"):
        _verify(connection, cas)


def test_unpublished_input_still_requires_its_frozen_bytes(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    input_row, result_row, publication_row, horizon_row = _published_declaration(cas, _horizon())
    unpublished, _, _ = _frozen_declaration(
        cas,
        _horizon(
            horizon_id="case-2",
            plan_ref=AssessmentRef(object_id="test-plan-2", version="1"),
            state_ref=PortfolioStateRef(object_id="test-state-2", version=0),
        ),
    )
    (cas.root / unpublished["content_key"]).unlink()
    connection = _PublicationConnection(
        input_rows=(input_row, unpublished),
        result_rows=(result_row,),
        publication_rows=(publication_row,),
        horizon_rows=(horizon_row,),
    )

    with pytest.raises(LearningPublicationIntegrityError, match="unpublished|MISSING_BYTES"):
        _verify(connection, cas)


def test_missing_horizon_artifact_bytes_are_refused(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    input_row, result_row, publication_row, horizon_row = _published_declaration(cas, _horizon())
    (cas.root / horizon_row["horizon_key"]).unlink()
    connection = _PublicationConnection(
        input_rows=(input_row,),
        result_rows=(result_row,),
        publication_rows=(publication_row,),
        horizon_rows=(horizon_row,),
    )

    with pytest.raises(LearningHorizonIntegrityError, match="artifact bytes are absent"):
        _verify(connection, cas)


def test_publication_after_observation_start_is_refused(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    horizon = _horizon()
    input_row, result_row, publication_row, horizon_row = _published_declaration(
        cas,
        horizon,
        generated_at=horizon.start_at + timedelta(seconds=1),
    )
    connection = _PublicationConnection(
        input_rows=(input_row,),
        result_rows=(result_row,),
        publication_rows=(publication_row,),
        horizon_rows=(horizon_row,),
    )

    with pytest.raises(LearningHorizonIntegrityError, match="generation time is inconsistent"):
        _verify(connection, cas)


def test_row_security_is_refused_before_enumeration(tmp_path: Path) -> None:
    cas = _cas(tmp_path)
    input_row, result_row, publication_row, horizon_row = _published_declaration(cas, _horizon())
    connection = _PublicationConnection(
        input_rows=(input_row,),
        result_rows=(result_row,),
        publication_rows=(publication_row,),
        horizon_rows=(horizon_row,),
        relations={
            "inputs": ("r", True, False),
            "results": ("r", False, False),
            "publications": ("r", False, False),
            "outbox": ("r", False, False),
            "horizons": ("r", False, False),
        },
    )

    with pytest.raises(LearningPublicationIntegrityError, match="row security"):
        _verify(connection, cas)

    assert not any(
        "FROM learning.publications p" in statement for statement in connection.statements
    )
