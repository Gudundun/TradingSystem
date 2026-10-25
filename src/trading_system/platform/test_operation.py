"""Synthetic local-transaction capability, NOT an investment-domain Result owner.

No arbitrary Python handlers, network or external effects. Each result and publication
are immutable. All writes use the caller's fenced transaction.
"""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import Connection, text

from trading_system.workflow.contracts import WorkflowConflict


def publish(
    connection: Connection,
    completion_id: str,
    attempt_id: str,
    operation: str,
    value: int,
    now: datetime,
) -> str:
    old = (
        connection.execute(
            text("SELECT id, operation, value FROM platform.t02_results WHERE completion_id=:key"),
            {"key": completion_id},
        )
        .mappings()
        .one_or_none()
    )
    if old is not None:
        if old["operation"] != operation or old["value"] != value:
            raise WorkflowConflict("Publication content conflict")
        return str(old["id"])
    result_id, publication_id = str(uuid4()), str(uuid4())
    connection.execute(
        text("""INSERT INTO platform.t02_results
        (id,completion_id,operation,value,published_at) VALUES (:id,:key,:op,:value,:now)"""),
        {"id": result_id, "key": completion_id, "op": operation, "value": value, "now": now},
    )
    connection.execute(
        text("""INSERT INTO platform.t02_publications
        (id,completion_id,result_id,attempt_id,published_at) VALUES (:id,:key,:result,:attempt,:now)
        """),
        {
            "id": publication_id,
            "key": completion_id,
            "result": result_id,
            "attempt": attempt_id,
            "now": now,
        },
    )
    connection.execute(
        text("""INSERT INTO platform.t02_outbox (id,result_id)
        VALUES (:id,:result)"""),
        {"id": publication_id, "result": result_id},
    )
    return result_id


def delivered_effect(connection: Connection, event_id: str, result_id: str, now: datetime) -> None:
    connection.execute(
        text("""INSERT INTO platform.t02_receipts (event_id,result_id,received_at)
        VALUES (:id,:result,:now) ON CONFLICT (event_id) DO NOTHING"""),
        {"id": event_id, "result": result_id, "now": now},
    )


def compute(operation: str, value: int) -> int:
    if operation == "test.seed@1":
        return value
    if operation == "test.square@1":
        return value**2
    raise ValueError("Unregistered synthetic capability")
