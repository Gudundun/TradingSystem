"""Read-only integrity evidence for frozen Learning inputs.

The caller supplies an already-open PostgreSQL connection and the exact LocalCAS
for the same maintenance resource. This module performs no writes, starts no
transaction, and does not establish P3 completion or publication.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Connection, text

from trading_system.platform.cas import IntegrityError, LocalCAS

LEARNING_REVISION = "0025_learning_review"
# The merged T21 revision adds tables in workflow and leaves Learning inputs unchanged.
_LEARNING_INPUT_REVISIONS = frozenset({LEARNING_REVISION, "0026_scheduler"})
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


def verify_learning_inputs(connection: Connection, cas: LocalCAS) -> LearningInputIntegrity:
    """Rebind every frozen Learning input to the exact bytes in the given CAS."""
    if type(cas) is not LocalCAS:
        raise TypeError("Exact LocalCAS required")
    if connection.dialect.name != "postgresql" or not connection.in_transaction():
        raise LearningInputIntegrityError("An active PostgreSQL transaction is required")
    driver = connection.connection.driver_connection
    if driver is None or driver.autocommit is not False:
        raise LearningInputIntegrityError("A non-autocommit PostgreSQL connection is required")
    if connection.scalar(text("SELECT current_setting('transaction_read_only')")) != "on":
        raise LearningInputIntegrityError("A read-only PostgreSQL transaction is required")
    if connection.scalar(text("SELECT current_setting('transaction_isolation')")) not in {
        "repeatable read",
        "serializable",
    }:
        raise LearningInputIntegrityError("Learning verification requires a consistent DB snapshot")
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


def _require_known_revision(connection: Connection) -> str:
    revisions = tuple(
        connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars()
    )
    revision = revisions[0] if len(revisions) == 1 else None
    if not isinstance(revision, str) or revision not in _LEARNING_INPUT_REVISIONS:
        raise LearningInputIntegrityError(
            "Learning input integrity requires exactly one supported revision; "
            f"observed {revisions!r}"
        )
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
