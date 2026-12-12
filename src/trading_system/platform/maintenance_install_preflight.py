"""Read-only presence observation of the T18 v2 release overlay.

The diagnostic holds the existing drained close barrier, re-verifies the
original event chain with the observer's own check, and then reports from that
same connection which overlay objects PostgreSQL metadata currently exposes.

It is not an admission. Nothing here grants installation, compatibility,
availability or invocation authority, and no caller-supplied hash, manifest or
code identity is treated as evidence. A metadata error raises instead of
allowing anything, and a missing object is simply absent from the report.
Presence is name level only: signatures, ownership, definitions, dependencies,
indexes, sequences and ACLs are not asserted, and a renamed constraint is
reported absent. The event count and last digest come from the same verified
chain, not from caller input.

An applied state transition outside the gate trigger's six legal edges is
reported as a read-only finding. Neither its presence nor its absence grants
installation, release or any other authority.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import Field
from sqlalchemy import Connection, Engine, bindparam, text

from trading_system.platform.maintenance_close import hold_drained_maintenance_snapshot
from trading_system.platform.maintenance_contracts import (
    GateSnapshot,
    GateState,
    Hash,
    MaintenanceValue,
)
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_observer import _read_history

OVERLAY_FUNCTIONS = (
    "maintenance_require_release_owner_v2",
    "maintenance_reconciled_original_matches_v2",
    "maintenance_verify_ready_original_v2",
    "maintenance_release_holds_database_barrier_v2",
    "maintenance_release_writer_role_state_v2",
    "maintenance_issue_release_v2",
    "maintenance_consume_release_v2",
    "maintenance_reconcile_session_v2",
)
OVERLAY_TRIGGERS = (
    ("platform.maintenance_gate", "maintenance_enforce_release_owner"),
    ("platform.maintenance_events", "maintenance_release_record_authority"),
)
EVENT_KIND_CONSTRAINT = "maintenance_events_event_kind_check"
LEGAL_STATE_TRANSITIONS = frozenset(
    {
        ("OPEN", "CLOSING"),
        ("CLOSING", "CLOSED"),
        ("CLOSED", "MIGRATING"),
        ("MIGRATING", "VERIFYING"),
        ("VERIFYING", "READY_TO_RELEASE"),
        ("READY_TO_RELEASE", "OPEN"),
    }
)


class InvalidStateTransition(MaintenanceValue):
    """One applied transition outside the gate trigger's six legal edges."""

    event_seq: int = Field(ge=1)
    from_state: GateState
    to_state: GateState
    expected_epoch: int = Field(ge=0)
    actual_epoch: int = Field(ge=0)
    event_hash: Hash


class ReleaseOverlayObservation(MaintenanceValue):
    """What one verified, drained snapshot happened to expose."""

    gate: GateSnapshot
    event_count: int = Field(ge=1)
    last_event_hash: Hash
    present: tuple[str, ...]
    event_kind_constraint: str | None
    invalid_transitions: tuple[InvalidStateTransition, ...]


def _present_functions(connection: Connection) -> set[str]:
    rows = (
        connection.execute(
            text("""
                SELECT p.proname AS name
                  FROM pg_catalog.pg_proc AS p
                  JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
                 WHERE n.nspname = 'platform' AND p.proname IN :names
            """).bindparams(bindparam("names", expanding=True)),
            {"names": list(OVERLAY_FUNCTIONS)},
        )
        .mappings()
        .all()
    )
    return {str(row["name"]) for row in rows}


def _present_triggers(connection: Connection) -> set[tuple[str, str]]:
    rows = (
        connection.execute(
            text("""
                SELECT n.nspname || '.' || c.relname AS table_name,
                       t.tgname AS trigger_name
                  FROM pg_catalog.pg_trigger AS t
                  JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
                  JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                 WHERE NOT t.tgisinternal
                   AND (
                       n.nspname = 'platform' AND c.relname = 'maintenance_gate'
                       OR n.nspname = 'platform' AND c.relname = 'maintenance_events'
                   )
            """)
        )
        .mappings()
        .all()
    )
    return {(str(row["table_name"]), str(row["trigger_name"])) for row in rows}


def _event_kind_constraint(connection: Connection) -> str | None:
    definition = connection.execute(
        text("""
                SELECT pg_catalog.pg_get_constraintdef(c.oid) AS definition
                  FROM pg_catalog.pg_constraint AS c
                  JOIN pg_catalog.pg_class AS r ON r.oid = c.conrelid
                  JOIN pg_catalog.pg_namespace AS n ON n.oid = r.relnamespace
                 WHERE n.nspname = 'platform'
                   AND r.relname = 'maintenance_events'
                   AND c.conname = :name
                   AND c.contype = 'c'
        """),
        {"name": EVENT_KIND_CONSTRAINT},
    ).scalar_one_or_none()
    if definition is not None and not isinstance(definition, str):
        raise ValueError("Unexpected maintenance event-kind constraint definition")
    return definition


def _present_members(connection: Connection) -> tuple[str, ...]:
    functions = _present_functions(connection)
    triggers = _present_triggers(connection)
    present = [f"function:platform.{name}" for name in OVERLAY_FUNCTIONS if name in functions]
    present.extend(
        f"trigger:{table}:{trigger}"
        for table, trigger in OVERLAY_TRIGGERS
        if (table, trigger) in triggers
    )
    return tuple(present)


def _invalid_state_transitions(
    events: Sequence[Mapping[str, Any]],
) -> tuple[InvalidStateTransition, ...]:
    return tuple(
        InvalidStateTransition(
            event_seq=event["event_seq"],
            from_state=event["from_state"],
            to_state=event["to_state"],
            expected_epoch=event["expected_epoch"],
            actual_epoch=event["actual_epoch"],
            event_hash=str(event["event_hash"]),
        )
        for event in events
        if event["result"] == "APPLIED"
        and event["event_kind"] == "STATE_TRANSITION"
        and (event["from_state"], event["to_state"]) not in LEGAL_STATE_TRANSITIONS
    )


def observe_release_overlay(
    engine: Engine, files: MaintenanceFiles, identity_digest: str, expected: GateSnapshot
) -> ReleaseOverlayObservation:
    """Report overlay presence from one drained read-only snapshot; grant nothing."""
    control_root = Path(expected.resource.cluster.data_directory).parent / "maintenance-control"
    if files.root != control_root:
        raise ValueError("Overlay observation does not match the admitted maintenance control root")
    with hold_drained_maintenance_snapshot(engine, files, identity_digest, expected) as c:
        c.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        gate, events = _read_history(c, expected.resource)
        if gate != expected:
            raise ValueError("Maintenance gate changed during overlay observation")
        invalid_transitions = _invalid_state_transitions(events)
        return ReleaseOverlayObservation(
            gate=gate,
            event_count=len(events),
            last_event_hash=str(events[-1]["event_hash"]),
            present=_present_members(c),
            event_kind_constraint=_event_kind_constraint(c),
            invalid_transitions=invalid_transitions,
        )
