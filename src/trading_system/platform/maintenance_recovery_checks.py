"""Read-only integrity evidence for frozen Learning inputs and the schedule sequence.

The caller supplies an already-open PostgreSQL connection for the maintenance
resource, and the exact LocalCAS when verifying Learning inputs. This module
performs no writes, starts no transaction, and does not establish P3 completion
or publication.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Connection, text

from trading_system.platform.cas import IntegrityError, LocalCAS

LEARNING_REVISION = "0025_learning_review"
SCHEDULE_EVENTS_REVISION = "0026_scheduler"
# The merged T21 revision adds tables in workflow and leaves Learning inputs unchanged.
_LEARNING_INPUT_REVISIONS = frozenset({LEARNING_REVISION, "0026_scheduler"})
_BIGINT_MAX = 2**63 - 1
_SCHEDULE_SEQUENCE = "workflow.schedule_events_event_id_seq"
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_CONTENT_KEY = re.compile(r"sha256/([0-9a-f]{2})/([0-9a-f]{64})\Z")

FailureReason = Literal[
    "MALFORMED_HASH",
    "MALFORMED_KEY",
    "MISSING_BYTES",
    "UNREADABLE_BYTES",
    "DAMAGED_BYTES",
    "HASH_MISMATCH",
]


class LearningInputIntegrityError(ValueError):
    """The caller did not supply the exact known Learning source."""


class ScheduleEventSequenceError(ValueError):
    """The schedule event identity sequence is not safe for continued allocation."""


@dataclass(frozen=True)
class InputFailure:
    input_id: str
    reason: FailureReason
    detail: str


@dataclass(frozen=True)
class LearningInputIntegrity:
    revision: str
    verified: tuple[str, ...]
    failures: tuple[InputFailure, ...]

    @property
    def complete(self) -> bool:
        return not self.failures


@dataclass(frozen=True)
class ScheduleEventSequence:
    revision: str
    last_value: int
    is_called: bool
    max_event_id: int | None
    next_event_id: int


def verify_learning_inputs(connection: Connection, cas: LocalCAS) -> LearningInputIntegrity:
    """Rebind every frozen Learning input to the exact bytes in the given CAS."""
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    _require_read_only_snapshot(connection, LearningInputIntegrityError, "Learning input integrity")
    revision = _require_known_revision(connection)
    _require_inputs_schema(connection)
    rows = (
        connection.execute(
            text("SELECT id, content_key, content_hash FROM learning.inputs ORDER BY id")
        )
        .mappings()
        .all()
    )
    verified: list[str] = []
    failures: list[InputFailure] = []
    for row in rows:
        input_id = str(row["id"])
        failure = _verify_row(cas, input_id, row["content_key"], row["content_hash"])
        if failure is None:
            verified.append(input_id)
        else:
            failures.append(failure)
    return LearningInputIntegrity(revision, tuple(verified), tuple(failures))


def verify_schedule_event_sequence(connection: Connection) -> ScheduleEventSequence:
    """Prove the restored 0026 schedule event identity can allocate a safe next ID.

    The caller must drain Scheduler activity and hold a consistent read-only
    snapshot. This check neither calls nextval nor writes Scheduler/Owner state.
    """
    _require_read_only_snapshot(connection, ScheduleEventSequenceError, "Schedule event sequence")
    revision = _require_supported_revision(
        connection,
        frozenset({SCHEDULE_EVENTS_REVISION}),
        ScheduleEventSequenceError,
        "Schedule event sequence",
    )
    _require_schedule_table(connection)
    _require_schedule_identity(connection)
    last_value, is_called = _schedule_sequence_state(connection)
    next_event_id = last_value + 1 if is_called else last_value
    if next_event_id > _BIGINT_MAX:
        raise ScheduleEventSequenceError("next schedule event ID exceeds the bigint maximum")
    max_event_id = _schedule_max_event_id(connection)
    if max_event_id is not None and next_event_id <= max_event_id:
        raise ScheduleEventSequenceError(
            f"next schedule event ID {next_event_id} does not exceed {max_event_id}"
        )
    return ScheduleEventSequence(revision, last_value, is_called, max_event_id, next_event_id)


def _require_read_only_snapshot(
    connection: Connection, error: type[ValueError], subject: str
) -> None:
    if connection.dialect.name != "postgresql" or not connection.in_transaction():
        raise error("An active PostgreSQL transaction is required")
    driver = connection.connection.driver_connection
    if driver is None or driver.autocommit is not False:
        raise error("A non-autocommit PostgreSQL connection is required")
    if connection.scalar(text("SELECT current_setting('transaction_read_only')")) != "on":
        raise error("A read-only PostgreSQL transaction is required")
    if connection.scalar(text("SELECT current_setting('transaction_isolation')")) not in {
        "repeatable read",
        "serializable",
    }:
        raise error(f"{subject} requires a consistent DB snapshot")


def _require_known_revision(connection: Connection) -> str:
    return _require_supported_revision(
        connection,
        _LEARNING_INPUT_REVISIONS,
        LearningInputIntegrityError,
        "Learning input integrity",
    )


def _require_supported_revision(
    connection: Connection,
    supported: frozenset[str],
    error: type[ValueError],
    subject: str,
) -> str:
    revisions = tuple(
        connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars()
    )
    revision = revisions[0] if len(revisions) == 1 else None
    if not isinstance(revision, str) or revision not in supported:
        raise error(f"{subject} requires exactly one supported revision; observed {revisions!r}")
    return revision


def _require_inputs_schema(connection: Connection) -> None:
    present = connection.scalar(text("SELECT to_regclass('learning.inputs') IS NOT NULL"))
    if present is not True:
        raise LearningInputIntegrityError("learning.inputs schema is absent")


def _verify_row(cas: LocalCAS, input_id: str, key: object, expected: object) -> InputFailure | None:
    if not isinstance(expected, str) or _DIGEST.fullmatch(expected) is None:
        return InputFailure(input_id, "MALFORMED_HASH", "content_hash is not a lowercase SHA-256")
    if not isinstance(key, str):
        return InputFailure(input_id, "MALFORMED_KEY", "content_key is not a string")
    match = _CONTENT_KEY.fullmatch(key)
    if match is None or match.group(1) != expected[:2] or match.group(2) != expected:
        return InputFailure(
            input_id, "MALFORMED_KEY", "content_key does not bind the same-row SHA-256"
        )
    try:
        raw = cas.read(key)
    except FileNotFoundError:
        return InputFailure(input_id, "MISSING_BYTES", "CAS object is absent")
    except IntegrityError:
        return InputFailure(input_id, "DAMAGED_BYTES", "CAS integrity verification failed")
    except OSError:
        return InputFailure(input_id, "UNREADABLE_BYTES", "CAS object could not be read")
    except ValueError:
        return InputFailure(input_id, "MALFORMED_KEY", "CAS rejected the frozen key")
    if hashlib.sha256(raw).hexdigest() != expected:
        return InputFailure(input_id, "HASH_MISMATCH", "CAS bytes differ from content_hash")
    return None


def _require_schedule_table(connection: Connection) -> None:
    present = connection.scalar(
        text("SELECT pg_catalog.to_regclass('workflow.schedule_events') IS NOT NULL")
    )
    if present is not True:
        raise ScheduleEventSequenceError("workflow.schedule_events is absent")


def _require_schedule_identity(connection: Connection) -> None:
    rows = (
        connection.execute(
            text(
                """
                SELECT t.relkind AS table_kind,
                       a.attidentity AS identity_kind,
                       a.atttypid = 'pg_catalog.int8'::pg_catalog.regtype AS is_bigint,
                       ns.nspname AS sequence_schema,
                       s.relname AS sequence_name,
                       d.deptype AS dependency_type
                FROM pg_catalog.pg_attribute a
                JOIN pg_catalog.pg_class t ON t.oid = a.attrelid
                JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
                LEFT JOIN pg_catalog.pg_depend d
                  ON d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
                 AND d.refobjid = t.oid
                 AND d.refobjsubid = a.attnum
                 AND d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
                 AND d.deptype IN ('a', 'i')
                LEFT JOIN pg_catalog.pg_class s ON s.oid = d.objid AND s.relkind = 'S'
                LEFT JOIN pg_catalog.pg_namespace ns ON ns.oid = s.relnamespace
                WHERE n.nspname = 'workflow'
                  AND t.relname = 'schedule_events'
                  AND a.attname = 'event_id'
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                """
            )
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        raise ScheduleEventSequenceError(
            "workflow.schedule_events.event_id identity is absent or ambiguous"
        )
    row = rows[0]
    if row["table_kind"] != "r":
        raise ScheduleEventSequenceError("workflow.schedule_events is not an ordinary table")
    if row["is_bigint"] is not True:
        raise ScheduleEventSequenceError("workflow.schedule_events.event_id is not bigint")
    if row["identity_kind"] != "a":
        raise ScheduleEventSequenceError(
            "workflow.schedule_events.event_id is not GENERATED ALWAYS AS IDENTITY"
        )
    if (
        row["dependency_type"] != "i"
        or row["sequence_schema"] != "workflow"
        or row["sequence_name"] != "schedule_events_event_id_seq"
    ):
        raise ScheduleEventSequenceError(
            f"workflow.schedule_events.event_id does not own {_SCHEDULE_SEQUENCE}"
        )


def _schedule_sequence_state(connection: Connection) -> tuple[int, bool]:
    rows = (
        connection.execute(
            text(
                """
                SELECT p.seqincrement, p.seqmin, p.seqmax, p.seqstart, p.seqcache,
                       p.seqcycle, s.last_value, s.is_called
                  FROM pg_catalog.pg_sequence AS p
                 CROSS JOIN workflow.schedule_events_event_id_seq AS s
                 WHERE p.seqrelid = 'workflow.schedule_events_event_id_seq'::pg_catalog.regclass
                """
            )
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        raise ScheduleEventSequenceError("schedule event sequence state is unreadable")
    row = rows[0]
    increment = _sequence_integer(row["seqincrement"], "seqincrement")
    minimum = _sequence_integer(row["seqmin"], "seqmin")
    maximum = _sequence_integer(row["seqmax"], "seqmax")
    start = _sequence_integer(row["seqstart"], "seqstart")
    cache = _sequence_integer(row["seqcache"], "seqcache")
    cycle = _sequence_boolean(row["seqcycle"], "seqcycle")
    last_value = _sequence_integer(row["last_value"], "last_value")
    is_called = _sequence_boolean(row["is_called"], "is_called")
    if (increment, minimum, maximum, start, cache, cycle) != (
        1,
        1,
        _BIGINT_MAX,
        1,
        1,
        False,
    ):
        raise ScheduleEventSequenceError(
            "schedule event sequence parameters are not the 0026 defaults"
        )
    if not minimum <= last_value <= maximum:
        raise ScheduleEventSequenceError("schedule event sequence last_value is out of range")
    return last_value, is_called


def _schedule_max_event_id(connection: Connection) -> int | None:
    value = connection.scalar(text("SELECT pg_catalog.max(event_id) FROM workflow.schedule_events"))
    if value is None:
        return None
    if type(value) is not int:
        raise ScheduleEventSequenceError("workflow.schedule_events max(event_id) is not an integer")
    return value


def _sequence_integer(value: object, field: str) -> int:
    if type(value) is not int:
        raise ScheduleEventSequenceError(f"schedule event sequence {field} is not an integer")
    return value


def _sequence_boolean(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise ScheduleEventSequenceError(f"schedule event sequence {field} is not a boolean")
    return value
