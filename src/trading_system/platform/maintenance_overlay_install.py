"""Install the T18 v2 release overlay onto one exact historical CLOSED source.

This is an offline candidate controller, not a deployment or an admission
authority. It does not discover lineage, resource eligibility or authority:
the caller must supply an externally pinned, exact historical source and the
digest of that complete pin obtained independently by the controlled launcher.
The module adds only the known release/ready/reconcile/transport SQL assets. It
never opens the gate, changes or creates a role, adds an EXECUTE grant of its
own, repairs history, creates a database/resource or starts a CLI. The only
EXECUTE statement accepted in the pinned text is the already-reviewed
observer read-only proof; every caller-facing inner and transport function
stays revoked.

The only accepted historical exception is the already-known synthetic
``CLOSED -> OPEN`` edge at epoch 0/1. It is accepted only when the trusted pin
reproduces that exact event and hash. Every other applied transition must stay
on the current six-edge state machine; there is no general legacy bypass.

Installation is one PostgreSQL transaction on the supplied provision
connection, under the existing operator/lifecycle/CAS file locks and the
database barrier. The same connection proves the exact provision and physical
identity, the drained database/CAS and the unchanged gate/history before and
after the DDL.
"""

import re
from collections.abc import Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import Field, model_validator
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from trading_system.platform.maintenance_close import (
    _lock_database_barrier,
    _verify_drained,
)
from trading_system.platform.maintenance_contracts import (
    Epoch,
    GateSnapshot,
    GateState,
    GitSHA,
    Hash,
    Identifier,
    MaintenanceValue,
    Nonce,
    Positive,
)
from trading_system.platform.maintenance_install_preflight import (
    LEGAL_STATE_TRANSITIONS,
    _event_kind_constraint,
)
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_observer import _read_history
from trading_system.platform.maintenance_physical import verify_maintenance_cluster
from trading_system.platform.maintenance_release_checkout import maintenance_checkout_identity
from trading_system.platform.maintenance_release_transport import (
    TEST_DATABASE,
    TEST_HOST,
    TEST_PORT,
    TLS_PIN_HELPER,
    render_release_transport_sql,
)
from trading_system.platform.release_manifest import canonical_digest

AssetName = Literal["release", "ready", "reconcile", "transport"]
EventKind = Literal[
    "INSTALL",
    "STATE_TRANSITION",
    "SESSION_BEGIN",
    "SESSION_END",
    "SESSION_RECONCILED",
    "REJECTION",
    "RELEASE_AUTHORIZED",
]
EventResult = Literal["APPLIED", "REJECTED", "UNKNOWN"]

ASSET_ORDER: tuple[AssetName, ...] = ("release", "ready", "reconcile", "transport")
_SQL_FILES = {
    "release": "maintenance_release_v2.sql",
    "ready": "maintenance_ready_v2.sql",
    "reconcile": "maintenance_reconcile_v2.sql",
}
_KNOWN_OBSERVER_GRANT = (
    "GRANT EXECUTE ON FUNCTION platform.maintenance_cluster_identity_v2() TO t18p_observer"
)

_KNOWN_GATE_OWNER_SCHEMA_GRANT = "GRANT USAGE ON SCHEMA t18p_tls TO t18p_gate_owner"
_BASE_EVENT_KINDS = (
    "INSTALL",
    "STATE_TRANSITION",
    "SESSION_BEGIN",
    "SESSION_END",
    "SESSION_RECONCILED",
    "REJECTION",
)

_ROLE_CHANGE = re.compile(r"\b(?:CREATE|ALTER|DROP)\s+ROLE\b|\bSET\s+ROLE\b", re.IGNORECASE)
_DEFAULT_PRIVILEGES = re.compile(r"\bALTER\s+DEFAULT\s+PRIVILEGES\b", re.IGNORECASE)
_GRANT = re.compile(r"^\s*GRANT\s+[^;]*;", re.IGNORECASE | re.MULTILINE)
_GRANT_PUBLIC = re.compile(r"\bGRANT\b[^;]*\bTO\s+PUBLIC\b", re.IGNORECASE | re.DOTALL)
_HISTORY_WRITE = re.compile(
    r"\b(?:UPDATE|DELETE\s+FROM)\s+platform\.maintenance_events\b|\bTRUNCATE\b",
    re.IGNORECASE,
)
_GATE_WRITE = re.compile(r"\bALTER\s+TABLE\s+platform\.maintenance_gate\b", re.IGNORECASE)
_CREATE_RESOURCE = re.compile(r"\bCREATE\s+(?:TABLE|DATABASE)\b", re.IGNORECASE)
_DROP_RESOURCE = re.compile(r"\bDROP\s+(?:TABLE|SCHEMA|DATABASE|FUNCTION)\b", re.IGNORECASE)
_LEGACY_EDGE = re.compile(r"\(\s*'CLOSED'\s*,\s*'OPEN'\s*\)", re.IGNORECASE)
_ALTER_EVENTS = re.compile(
    r"\bALTER\s+TABLE\s+platform\.maintenance_events\b[^;]*;", re.IGNORECASE | re.DOTALL
)

_PRIVILEGE_SQL = f"""
WITH roles(role_name) AS (
    VALUES ('t18p_operator'), ('ts_test'), ('t18p_session'), ('t18p_observer')
), functions(function_name) AS (
    VALUES
        ('platform.maintenance_issue_release_v2(text,text,text)'),
        ('platform.maintenance_consume_release_v2(text,text,text)'),
        ('platform.maintenance_record_ready_v2(uuid,bigint,uuid,text,text)'),
        ('platform.maintenance_reconcile_session_v2(uuid,bigint,uuid,uuid,text,text,text)'),
        ('platform.maintenance_issue_release_transport_v2(text,text,text)'),
        ('platform.maintenance_consume_release_transport_v2(text,text,text)'),
        ('platform.maintenance_record_ready_transport_v2(uuid,bigint,uuid,text,text)'),
        (
            'platform.maintenance_reconcile_session_transport_v2'
            '(uuid,bigint,uuid,uuid,text,text,text)'
        ),
        ('{TLS_PIN_HELPER}(text,numeric)')
)
SELECT 'function' AS kind, role_name, function_name AS object
  FROM roles CROSS JOIN functions
 WHERE pg_catalog.has_function_privilege(role_name, function_name, 'EXECUTE')
UNION ALL
SELECT 'schema', role_name, 't18p_tls'
  FROM roles
 WHERE pg_catalog.has_schema_privilege(role_name, 't18p_tls', 'USAGE')
UNION ALL
SELECT 'function_acl', acl.grantee::regrole::text, f.function_name
  FROM functions AS f
  JOIN pg_catalog.pg_proc AS p ON p.oid = pg_catalog.to_regprocedure(f.function_name)
  CROSS JOIN LATERAL pg_catalog.aclexplode(
      coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))
  ) AS acl
 WHERE acl.privilege_type = 'EXECUTE' AND acl.grantee <> p.proowner
"""


_OVERLAY_FUNCTIONS = (
    "platform.maintenance_require_release_owner_v2()",
    "platform.maintenance_reconciled_original_matches_v2(platform.maintenance_gate,jsonb)",
    "platform.maintenance_verify_ready_original_v2(platform.maintenance_gate,text)",
    "platform.maintenance_release_holds_database_barrier_v2(uuid)",
    "platform.maintenance_release_writer_role_state_v2(boolean)",
    "platform.maintenance_issue_release_v2(text,text,text)",
    "platform.maintenance_consume_release_v2(text,text,text)",
    "platform.maintenance_record_ready_v2(uuid,bigint,uuid,text,text)",
    "platform.maintenance_reconcile_session_v2(uuid,bigint,uuid,uuid,text,text,text)",
    "platform.maintenance_issue_release_transport_v2(text,text,text)",
    "platform.maintenance_consume_release_transport_v2(text,text,text)",
    "platform.maintenance_record_ready_transport_v2(uuid,bigint,uuid,text,text)",
    "platform.maintenance_reconcile_session_transport_v2(uuid,bigint,uuid,uuid,text,text,text)",
    f"{TLS_PIN_HELPER}(text,numeric)",
)
_OVERLAY_MARKERS = frozenset(
    (
        *_OVERLAY_FUNCTIONS,
        "maintenance_enforce_release_owner",
        "maintenance_release_record_authority",
        "t18p_tls",
        "sslinfo",
    )
)


def _overlay_footprint(connection: Connection) -> frozenset[str]:
    members = connection.execute(
        text("""
            SELECT signature
            FROM unnest(CAST(:functions AS text[])) AS signatures(signature)
            WHERE pg_catalog.to_regprocedure(signature) IS NOT NULL
            UNION ALL
            SELECT tgname FROM pg_catalog.pg_trigger
            WHERE (tgrelid = 'platform.maintenance_gate'::regclass
                   AND tgname = 'maintenance_enforce_release_owner')
               OR (tgrelid = 'platform.maintenance_events'::regclass
                   AND tgname = 'maintenance_release_record_authority')
            UNION ALL
            SELECT 't18p_tls' WHERE pg_catalog.to_regnamespace('t18p_tls') IS NOT NULL
            UNION ALL
            SELECT extname FROM pg_catalog.pg_extension WHERE extname = 'sslinfo'
        """),
        {"functions": list(_OVERLAY_FUNCTIONS)},
    ).all()
    return frozenset(row[0] for row in members)


def _check_event_constraint(connection: Connection, *, installed: bool) -> None:
    allowed = _BASE_EVENT_KINDS + (("RELEASE_AUTHORIZED",) if installed else ())
    definition = _event_kind_constraint(connection)
    # PostgreSQL deparses the migration's IN list as an explicit text array.
    values = ", ".join(f"'{name}'::text" for name in allowed)
    expected = f"CHECK ((event_kind = ANY (ARRAY[{values}])))"
    if definition is None or _normalize(definition) != expected:
        phase = "installed" if installed else "baseline"
        raise ValueError(f"Unexpected {phase} event-kind constraint; use independent readback")


class HistoryTailEvent(MaintenanceValue):
    """One exact ordered historical event; its hash commits to the full row."""

    event_seq: Positive
    gate_contract: Literal["t18.personal-maintenance@2"]
    event_kind: EventKind
    from_state: GateState | None
    to_state: GateState
    expected_epoch: Epoch
    actual_epoch: Epoch
    result: EventResult
    operation_id: Nonce
    resource_incarnation: Nonce
    prev_event_hash: Hash | None
    event_hash: Hash
    release_hash: Hash | None = None

    @model_validator(mode="after")
    def shaped(self) -> Self:
        if self.event_kind == "INSTALL":
            if (
                self.from_state is not None
                or self.to_state != "CLOSED"
                or self.expected_epoch != 0
                or self.actual_epoch != 0
            ):
                raise ValueError("INSTALL must be the initial CLOSED epoch")
        elif self.from_state is None:
            raise ValueError("Only INSTALL may omit from_state")
        if self.event_kind == "STATE_TRANSITION" and self.actual_epoch != (self.expected_epoch + 1):
            raise ValueError("STATE_TRANSITION must advance exactly one epoch")
        if self.event_kind in {"SESSION_BEGIN", "SESSION_END", "SESSION_RECONCILED"} and (
            self.from_state != self.to_state or self.expected_epoch != self.actual_epoch
        ):
            raise ValueError("Session events must keep the state and epoch")
        return self


class OverlayAssets(MaintenanceValue):
    """Externally pinned SHA-256 of every exact installation text."""

    release_sha256: Hash
    ready_sha256: Hash
    reconcile_sha256: Hash
    transport_sha256: Hash


class HistoricalOverlayPin(MaintenanceValue):
    """Trusted external pin: no field is derived from the live database."""

    reference: Identifier
    checkout_commit: GitSHA
    checkout_tree: GitSHA
    issuer_dn: Identifier
    client_serial: Identifier
    gate: GateSnapshot
    event_count: Positive
    history_tail: tuple[HistoryTailEvent, ...] = Field(min_length=1)
    last_event_hash: Hash
    approved_exception: HistoryTailEvent
    assets: OverlayAssets

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.event_count < len(self.history_tail):
            raise ValueError("Pinned event count cannot be smaller than its tail")
        if self.history_tail[-1].event_hash != self.last_event_hash:
            raise ValueError("Pinned last event hash does not match the ordered tail")
        if self.approved_exception not in self.history_tail:
            raise ValueError("Pinned historical exception is absent from the ordered tail")
        if sum(event == self.approved_exception for event in self.history_tail) != 1:
            raise ValueError("Pinned historical exception must occur exactly once")
        return self


class HistoricalOverlayInstall(MaintenanceValue):
    """What this function actually installed; it grants no authority."""

    reference: Identifier
    gate: GateSnapshot
    event_count: Positive
    last_event_hash: Hash
    installed: tuple[AssetName, ...]
    checkout_commit: GitSHA
    checkout_tree: GitSHA


class InstallCommitUnknown(RuntimeError):
    """DDL was sent but PostgreSQL did not confirm the transaction outcome."""

    def __init__(self, reference: str, gate: GateSnapshot, last_event_hash: str) -> None:
        super().__init__("Historical overlay installation commit outcome is unknown")
        self.reference = reference
        self.gate = gate
        self.last_event_hash = last_event_hash


def _normalize(statement: str) -> str:
    return " ".join(statement.split()).rstrip(";")


def _load_asset(name: str) -> tuple[str, str]:
    path = Path(__file__).with_name(_SQL_FILES[name])
    data = path.read_bytes()
    return data.decode("utf-8"), sha256(data).hexdigest()


def _qualify_asset_text(name: str, sql: str) -> None:
    """Reject an asset that changes roles, history, the gate or default EXECUTE."""
    if _ROLE_CHANGE.search(sql):
        raise ValueError(f"{name} SQL changes or assumes a role")
    if _DEFAULT_PRIVILEGES.search(sql):
        raise ValueError(f"{name} SQL changes default privileges")
    if _GRANT_PUBLIC.search(sql):
        raise ValueError(f"{name} SQL grants to PUBLIC")
    for statement in _GRANT.findall(sql):
        if (name, _normalize(statement)) not in {
            ("release", _KNOWN_OBSERVER_GRANT),
            ("transport", _KNOWN_GATE_OWNER_SCHEMA_GRANT),
        }:
            raise ValueError(f"{name} SQL activates an unexpected EXECUTE or role privilege")
    if _HISTORY_WRITE.search(sql):
        raise ValueError(f"{name} SQL directly updates or removes maintenance history")
    if _GATE_WRITE.search(sql):
        raise ValueError(f"{name} SQL changes the maintenance gate")
    if _CREATE_RESOURCE.search(sql):
        raise ValueError(f"{name} SQL creates a table or database")
    if _DROP_RESOURCE.search(sql):
        raise ValueError(f"{name} SQL drops a table, schema, database or function")
    if _LEGACY_EDGE.search(sql):
        raise ValueError(f"{name} SQL reintroduces the historical CLOSED -> OPEN bypass")

    altered = _ALTER_EVENTS.findall(sql)
    if altered:
        if name != "release" or len(altered) != 1:
            raise ValueError(f"{name} SQL alters maintenance events")
        statement = altered[0]
        if (
            "DROP CONSTRAINT maintenance_events_event_kind_check" not in statement
            or "ADD CHECK" not in statement
        ):
            raise ValueError("release SQL does not perform the known event-kind replacement")
    if name == "release" and (
        "NEW.event_kind IN ('SESSION_BEGIN', 'SESSION_END', 'SESSION_RECONCILED')" not in sql
    ):
        raise ValueError("release SQL does not protect every session lifecycle event")


def _qualified_assets(pin: HistoricalOverlayPin) -> tuple[str, ...]:
    texts: list[str] = []
    expected = {
        "release": pin.assets.release_sha256,
        "ready": pin.assets.ready_sha256,
        "reconcile": pin.assets.reconcile_sha256,
    }
    for name in ("release", "ready", "reconcile"):
        sql, digest = _load_asset(name)
        if digest != expected[name]:
            raise ValueError(f"Pinned {name} SQL asset does not match the exact checkout")
        _qualify_asset_text(name, sql)
        texts.append(sql)
    transport = render_release_transport_sql(
        issuer_dn=pin.issuer_dn, client_serial=pin.client_serial
    )
    if sha256(transport.encode("utf-8")).hexdigest() != pin.assets.transport_sha256:
        raise ValueError("Pinned transport SQL does not match the exact issuer/serial")
    _qualify_asset_text("transport", transport)
    texts.append(transport)
    return tuple(texts)


def _validate_exception(exception: HistoryTailEvent, gate: GateSnapshot) -> None:
    """Accept only the exact known historical CLOSED -> OPEN synthetic edge."""
    if (
        exception.event_seq < 2
        or exception.event_kind != "STATE_TRANSITION"
        or exception.result != "APPLIED"
        or exception.from_state != "CLOSED"
        or exception.to_state != "OPEN"
        or exception.expected_epoch != 0
        or exception.actual_epoch != 1
        or exception.release_hash is None
        or exception.resource_incarnation != gate.resource.incarnation
        or exception.gate_contract != gate.gate_contract
    ):
        raise ValueError("The pinned historical exception is not the known exact edge")


def _validate_pin(pin: HistoricalOverlayPin, files: MaintenanceFiles) -> None:
    gate = pin.gate
    resource = gate.resource
    if (
        gate.state != "CLOSED"
        or gate.operation_id is None
        or gate.to_release_hash is None
        or gate.last_verified_hash is None
    ):
        raise ValueError("Historical installation requires one exact CLOSED gate and operation")
    if (
        resource.environment != "TEST"
        or resource.database.name != TEST_DATABASE
        or resource.database.app_role != "ts_test"
        or (resource.cluster.host, resource.cluster.port) != (TEST_HOST, TEST_PORT)
    ):
        raise ValueError("Historical installation requires the exact dedicated TEST resource")
    if files.expected.incarnation != resource.incarnation:
        raise ValueError("Maintenance control root belongs to a different resource")
    if files.root != Path(resource.cluster.data_directory).parent / "maintenance-control":
        raise ValueError("Historical installation requires the canonical maintenance control root")

    last = pin.history_tail[-1]
    if (
        last.actual_epoch != gate.epoch
        or last.to_state != gate.state
        or last.operation_id != gate.operation_id
        or last.resource_incarnation != resource.incarnation
        or last.gate_contract != gate.gate_contract
    ):
        raise ValueError("Pinned history tail does not end at the exact gate")
    _validate_exception(pin.approved_exception, gate)
    for event in pin.history_tail:
        if (
            event.resource_incarnation != resource.incarnation
            or event.gate_contract != gate.gate_contract
        ):
            raise ValueError("Pinned history tail belongs to a different resource or contract")
        if (
            event.result == "APPLIED"
            and event.event_kind == "STATE_TRANSITION"
            and (event.from_state, event.to_state) not in LEGAL_STATE_TRANSITIONS
            and event != pin.approved_exception
        ):
            raise ValueError("Pinned history tail contains an unapproved state transition")


def _validate_approved_pin_digest(pin: HistoricalOverlayPin, approved_pin_digest: str) -> None:
    """Require the complete canonical pin digest supplied by the controlled launcher."""
    if not isinstance(approved_pin_digest, str) or approved_pin_digest != canonical_digest(
        pin.model_dump(mode="json")
    ):
        raise ValueError("Approved digest does not match the complete historical overlay pin")


def _project_event(event: Mapping[str, Any]) -> HistoryTailEvent:
    return HistoryTailEvent(
        event_seq=event["event_seq"],
        gate_contract=event["gate_contract"],
        event_kind=event["event_kind"],
        from_state=event["from_state"],
        to_state=event["to_state"],
        expected_epoch=event["expected_epoch"],
        actual_epoch=event["actual_epoch"],
        result=event["result"],
        operation_id=event["operation_key"],
        resource_incarnation=event["resource_key"],
        prev_event_hash=event["prev_event_hash"],
        event_hash=event["event_hash"],
        release_hash=event["release_hash"],
    )


def _validate_history(events: Sequence[Mapping[str, Any]], pin: HistoricalOverlayPin) -> None:
    if len(events) != pin.event_count:
        raise ValueError("Observed maintenance history count differs from the trusted pin")
    illegal = [
        _project_event(event)
        for event in events
        if event["result"] == "APPLIED"
        and event["event_kind"] == "STATE_TRANSITION"
        and (event["from_state"], event["to_state"]) not in LEGAL_STATE_TRANSITIONS
    ]
    if illegal != [pin.approved_exception]:
        raise ValueError("Observed history is not the one exact approved historical exception")
    tail = tuple(_project_event(event) for event in events[-len(pin.history_tail) :])
    if tail != pin.history_tail:
        raise ValueError("Observed ordered maintenance history tail differs from the trusted pin")
    if str(events[-1]["event_hash"]) != pin.last_event_hash:
        raise ValueError("Observed last event hash differs from the trusted pin")


def _read_provision(connection: Connection, expected: GateSnapshot) -> None:
    driver = connection.connection.driver_connection
    if (
        connection.dialect.name != "postgresql"
        or not connection.in_transaction()
        or driver is None
        or driver.autocommit
    ):
        raise ValueError(
            "Overlay installation requires an explicit provision PostgreSQL transaction"
        )
    row = connection.execute(
        text("""
            SELECT current_user, session_user, current_database(),
                   inet_server_addr()::text, inet_server_port(),
                   (SELECT oid::bigint FROM pg_catalog.pg_database
                    WHERE datname = current_database()),
                   current_setting('transaction_isolation'),
                   current_setting('transaction_read_only')
        """)
    ).one()
    resource = expected.resource
    if tuple(row) != (
        "ts_bootstrap_admin",
        "ts_bootstrap_admin",
        resource.database.name,
        resource.cluster.host + "/32",
        resource.cluster.port,
        resource.database.oid,
        "read committed",
        "off",
    ):
        raise ValueError("Overlay installation provision or physical endpoint mismatch")
    verify_maintenance_cluster(connection, resource.cluster)


def _read_immutable(
    connection: Connection, expected: GateSnapshot
) -> tuple[GateSnapshot, list[Mapping[str, Any]]]:
    connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    return _read_history(connection, expected.resource)


def _role_state(connection: Connection) -> tuple[tuple[Any, ...], ...]:
    rows = connection.execute(
        text("""
            SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb,
                   rolreplication, rolbypassrls
              FROM pg_catalog.pg_roles
             ORDER BY rolname
        """)
    ).all()
    return tuple(tuple(row) for row in rows)


def _role_memberships(connection: Connection) -> tuple[tuple[Any, ...], ...]:
    rows = connection.execute(
        text("""
        SELECT roleid, member, grantor, admin_option, inherit_option, set_option
        FROM pg_catalog.pg_auth_members
        ORDER BY roleid, member, grantor
    """)
    ).all()
    return tuple(tuple(row) for row in rows)


def _raw_gate(connection: Connection) -> Mapping[str, Any]:
    gate = connection.execute(
        text("SELECT to_jsonb(g) FROM platform.maintenance_gate AS g WHERE g.gate_id = 1")
    ).one()[0]
    if not isinstance(gate, dict):
        raise ValueError("Complete gate row is unavailable")
    return gate


def _privilege_violations(connection: Connection) -> tuple[tuple[Any, ...], ...]:
    rows = connection.execute(text(_PRIVILEGE_SQL)).all()
    return tuple(tuple(row) for row in rows)


def install_historical_overlay(
    engine: Engine,
    files: MaintenanceFiles,
    *,
    identity_digest: str,
    approved_pin_digest: str,
    pin: HistoricalOverlayPin,
) -> HistoricalOverlayInstall:
    """Install the pinned additive overlay without opening or changing the gate.

    ``engine`` is the already admitted provision engine; ``files`` is the
    existing control-root lock set. No authority, lineage or resource evidence
    is inferred from the database. A missing or inexact pin fails before any
    lock or connection is taken. ``approved_pin_digest`` must be obtained by
    the controlled launcher independently of ``pin`` and must equal the
    canonical digest of the complete revalidated pin.
    """
    pin = HistoricalOverlayPin.model_validate(pin.model_dump())
    _validate_approved_pin_digest(pin, approved_pin_digest)
    _validate_pin(pin, files)

    checkout = maintenance_checkout_identity()
    if checkout != (pin.checkout_commit, pin.checkout_tree):
        raise ValueError("Actual checkout differs from the pinned historical source")
    assets = _qualified_assets(pin)

    expected = pin.gate
    with files.lock("operator", identity_digest), files.lock("lifecycle", identity_digest):
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL synchronous_commit = on"))
            _read_provision(connection, expected)
            _lock_database_barrier(connection, expected.resource.incarnation)
            with files.lock("cas", identity_digest):
                _read_provision(connection, expected)
                _verify_drained(connection, expected)
                before_gate, before_events = _read_immutable(connection, expected)
                if before_gate != expected:
                    raise ValueError("Maintenance gate differs from the trusted CLOSED pin")
                _validate_history(before_events, pin)
                raw_gate_before = _raw_gate(connection)
                roles_before = _role_state(connection)
                memberships_before = _role_memberships(connection)
                footprint = _overlay_footprint(connection)
                if footprint == _OVERLAY_MARKERS:
                    raise ValueError("Overlay members already exist; use independent readback")
                if footprint:
                    raise ValueError("Partial overlay footprint requires independent readback")

                _check_event_constraint(connection, installed=False)
                for name, sql in zip(ASSET_ORDER, assets, strict=True):
                    try:
                        # psycopg otherwise parses percent-bearing PL/pgSQL syntax as bind markers.
                        connection.exec_driver_sql(sql, execution_options={"no_parameters": True})
                    except DBAPIError as error:
                        state = getattr(error.orig, "sqlstate", None)
                        raise RuntimeError(
                            f"Historical {name} DDL failed (SQLSTATE {state})"
                        ) from None

                after_gate, after_events = _read_immutable(connection, expected)
                if (
                    after_gate != before_gate
                    or after_events != before_events
                    or _raw_gate(connection) != raw_gate_before
                ):
                    raise ValueError("Installation changed the immutable gate or history")
                _validate_history(after_events, pin)
                if (
                    _role_state(connection) != roles_before
                    or _role_memberships(connection) != memberships_before
                ):
                    raise ValueError("Installation changed PostgreSQL role state or memberships")
                _check_event_constraint(connection, installed=True)
                if _overlay_footprint(connection) != _OVERLAY_MARKERS:
                    raise ValueError("Installed overlay footprint is incomplete")
                if _privilege_violations(connection):
                    raise ValueError("Installation activated unexpected SQL privileges")

                try:
                    connection.commit()
                except DBAPIError:
                    raise InstallCommitUnknown(
                        pin.reference, before_gate, pin.last_event_hash
                    ) from None

    return HistoricalOverlayInstall(
        reference=pin.reference,
        gate=expected,
        event_count=pin.event_count,
        last_event_hash=pin.last_event_hash,
        installed=ASSET_ORDER,
        checkout_commit=pin.checkout_commit,
        checkout_tree=pin.checkout_tree,
    )
