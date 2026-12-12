"""Offline cluster-role and sequence-allocation readiness verification."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Connection

import trading_system.platform.recovery as recovery_module
from trading_system.platform import recovery_contracts as contracts_module
from trading_system.platform.maintenance_contracts import (
    CASIdentity,
    ClusterIdentity,
    DatabaseIdentity,
    GateSnapshot,
    ResourceIdentity,
    RuntimeSession,
)
from trading_system.platform.recovery_contracts import (
    ContractError,
    IntegrityFailure,
    PersonalClusterRolesCoverage,
    PersonalClusterRolesVerification,
    PersonalSequenceReadinessCoverage,
    PersonalSequenceReadinessEntry,
    PersonalSequenceReadinessReceipt,
    canonical_digest,
    document_digest,
)

_REVISION_0025 = "0025_learning_review"
_REVISION_0026 = "0026_scheduler"
_TARGET_OID = 7654321
_TARGET_SYSTEM_IDENTIFIER = "54321"
_TARGET_ROLE = "ts_target_read"
_DATABASE = "ai_investment_test"
_MAINTENANCE_SEQUENCE = "platform.maintenance_events_event_seq_seq"
_ROLE_BOOLEANS = (
    "rolcanlogin",
    "rolsuper",
    "rolcreaterole",
    "rolcreatedb",
    "rolreplication",
    "rolbypassrls",
)


def _target_resource() -> ResourceIdentity:
    return ResourceIdentity(
        environment="TEST",
        incarnation=str(uuid4()),
        database=DatabaseIdentity(name=_DATABASE, oid=_TARGET_OID, app_role="ts_test"),
        cluster=ClusterIdentity(
            system_identifier=_TARGET_SYSTEM_IDENTIFIER,
            data_directory=contracts_module.PERSONAL_TARGET_PGDATA.as_posix(),
            host="127.0.0.1",
            port=63372,
        ),
        cas=CASIdentity(
            root=contracts_module.PERSONAL_TARGET_CAS_ROOT.as_posix(),
            file_identity="100:9",
            nonce=str(uuid4()),
        ),
    )


def _gate(resource: ResourceIdentity, state: str = "CLOSED") -> GateSnapshot:
    return GateSnapshot(
        gate_contract="t18.personal-maintenance@2",
        state=cast(Any, state),
        epoch=4,
        resource=resource,
        operation_id=str(uuid4()),
        from_release_hash=None,
        to_release_hash=None,
        last_verified_hash=None,
        runtime_session=RuntimeSession(
            nonce=None,
            root_process_identity=None,
            backend_identity=None,
            start_epoch=None,
            state="NONE",
            outcome=None,
            verification_hash=None,
        ),
    )


class _FakeRows:
    def __init__(self, rows: list[tuple[Any, ...]], columns: tuple[str, ...] = ()) -> None:
        self._rows = rows
        self.description = tuple(SimpleNamespace(name=name) for name in columns)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


def _role_row(
    name: str,
    *,
    can_login: bool = False,
    privileged: str | None = None,
) -> dict[str, Any]:
    return {
        "rolname": name,
        "rolcanlogin": can_login,
        "rolsuper": privileged == "rolsuper",
        "rolcreaterole": privileged == "rolcreaterole",
        "rolcreatedb": privileged == "rolcreatedb",
        "rolreplication": privileged == "rolreplication",
        "rolbypassrls": privileged == "rolbypassrls",
    }


def _role_rows(
    *,
    can_login: bool = False,
    privileged: str | None = None,
    include_target_reader: bool = True,
) -> list[dict[str, Any]]:
    rows = [
        _role_row("t18p_gate_owner", can_login=can_login, privileged=privileged),
        _role_row("t18p_observer", can_login=True, privileged=privileged),
        _role_row("t18p_operator", can_login=True, privileged=privileged),
        _role_row("t18p_session", can_login=can_login, privileged=privileged),
        _role_row("ts_bootstrap_admin", can_login=True, privileged="rolsuper"),
        _role_row("ts_test", can_login=can_login, privileged=privileged),
    ]
    if include_target_reader:
        rows.append(_role_row(_TARGET_ROLE, can_login=True, privileged=privileged))
    rows.sort(key=lambda item: item["rolname"])
    return rows


def _membership_row(
    role_name: str = "t18p_session",
    member_name: str = "t18p_gate_owner",
    admin: bool = False,
    inherit: bool = True,
    set_option: bool = False,
) -> dict[str, Any]:
    return {
        "role_name": role_name,
        "member_name": member_name,
        "admin_option": admin,
        "inherit_option": inherit,
        "set_option": set_option,
    }


class _FakeDriver:
    """Return configured catalog rows and bounded aggregate results."""

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.roles: list[dict[str, Any]] = _role_rows()
        self.memberships: list[dict[str, Any]] = [
            _membership_row(role_name="pg_read_all_data", member_name=_TARGET_ROLE),
            _membership_row(role_name="pg_read_all_settings", member_name=_TARGET_ROLE),
            _membership_row(),
        ]
        self.aggregates: dict[tuple[str, str], int | None] = {}
        self.relations: dict[str, tuple[int, str, str, bool, bool, bool, bool] | None] = {}
        self.bad_partitions: dict[int, list[tuple[Any, ...]]] = {}
        self.row_security_values: list[str] = ["off", "off"]

    def execute(self, statement: Any, params: Any = None) -> _FakeRows:
        command = str(statement)
        self.commands.append(command)
        if "pg_catalog.pg_roles" in command and "rolcanlogin" in command:
            return _FakeRows(
                [tuple(row[field] for field in ("rolname", *_ROLE_BOOLEANS)) for row in self.roles],
                ("rolname", *_ROLE_BOOLEANS),
            )
        if "pg_auth_members" in command:
            return _FakeRows(
                [
                    (
                        row["role_name"],
                        row["member_name"],
                        row["admin_option"],
                        row["inherit_option"],
                        row["set_option"],
                    )
                    for row in self.memberships
                ],
                (
                    "role_name",
                    "member_name",
                    "admin_option",
                    "inherit_option",
                    "set_option",
                ),
            )
        if "WITH RECURSIVE parts" in command:
            parent_oid = params[0] if isinstance(params, tuple) and params else 0
            return _FakeRows(self.bad_partitions.get(parent_oid, []))
        if "relpersistence" in command:
            assert isinstance(params, tuple) and len(params) == 2
            key = f"{params[0]}.{params[1]}"
            if key in self.relations:
                entry = self.relations[key]
                return _FakeRows([] if entry is None else [entry])
            return _FakeRows([(101, "r", "p", False, False, False, False)])
        if "pg_catalog.max" in command or "pg_catalog.min" in command:
            identifiers = re.findall(r"Identifier\('([^']+)'\)", command)
            table = f"{identifiers[-2]}.{identifiers[-1]}"
            aggregate = "max" if "pg_catalog.max" in command else "min"
            return _FakeRows([(self.aggregates[(aggregate, table)],)])
        return _FakeRows([])


def _install_roles_fakes(
    monkeypatch: pytest.MonkeyPatch,
    driver: _FakeDriver,
    *,
    transaction: tuple[str, str] = ("on", "repeatable read"),
    transaction_drift: bool = False,
    identity_drift: bool = False,
) -> dict[str, Any]:
    target = _target_resource()
    identity = {
        "database": _DATABASE,
        "database_oid": _TARGET_OID,
        "role": _TARGET_ROLE,
        "system_identifier": _TARGET_SYSTEM_IDENTIFIER,
        "data_directory": target.cluster.data_directory,
        "host": "127.0.0.1",
        "port": 63372,
        "server_version_num": 180000,
    }
    calls = {"transaction": 0, "identity": 0}

    def capture(connection: Any, driver: Any) -> tuple[str, str, str, str]:
        calls["transaction"] += 1
        suffix = "drift" if transaction_drift and calls["transaction"] >= 2 else "stable"
        return ("backend", suffix, _TARGET_ROLE, _TARGET_ROLE)

    def observed_identity(
        connection: Any,
        *,
        expected: ResourceIdentity,
        expected_role: str,
        expected_database_oid: int,
    ) -> dict[str, Any]:
        calls["identity"] += 1
        result = dict(identity)
        if identity_drift and calls["identity"] >= 2:
            result["system_identifier"] = "99999"
        return result

    monkeypatch.setattr(recovery_module, "_owner_mode_driver", lambda connection: driver)
    monkeypatch.setattr(recovery_module, "_personal_target_transaction", lambda c: transaction)
    monkeypatch.setattr(recovery_module, "_owner_capture_transaction_identity", capture)
    monkeypatch.setattr(recovery_module, "_personal_target_identity", observed_identity)
    return calls


def _verify_roles(
    *,
    target: ResourceIdentity | None = None,
    expected_target_role: str = _TARGET_ROLE,
    expected_target_database_oid: int = _TARGET_OID,
) -> PersonalClusterRolesVerification:
    return recovery_module._verify_personal_cluster_roles_on_target(
        cast(Connection, object()),
        target_resource=_target_resource() if target is None else target,
        expected_target_role=expected_target_role,
        expected_target_database_oid=expected_target_database_oid,
    )


def test_cluster_roles_accepts_exact_closed_roles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _FakeDriver()
    _install_roles_fakes(monkeypatch, driver)
    target = _target_resource()

    verification = _verify_roles(target=target)

    assert verification.verification_version == "t18p.cluster-roles-verification@1"
    assert verification.target_resource_incarnation == target.incarnation
    assert verification.target_database_oid == _TARGET_OID
    assert verification.target_cluster_system_identifier == _TARGET_SYSTEM_IDENTIFIER
    assert verification.checked_roles == (
        "t18p_gate_owner",
        "t18p_observer",
        "t18p_operator",
        "t18p_session",
        "ts_bootstrap_admin",
        "ts_target_read",
        "ts_test",
    )
    assert verification.observed_memberships == (
        ("pg_read_all_data", "ts_target_read", False, True, False),
        ("pg_read_all_settings", "ts_target_read", False, True, False),
        ("t18p_session", "t18p_gate_owner", False, True, False),
    )
    assert verification.roles_snapshot_sha256 == canonical_digest(
        {
            "roles": _role_rows(),
            "memberships": [
                {
                    "role_name": "pg_read_all_data",
                    "member_name": "ts_target_read",
                    "admin_option": False,
                    "inherit_option": True,
                    "set_option": False,
                },
                {
                    "role_name": "pg_read_all_settings",
                    "member_name": "ts_target_read",
                    "admin_option": False,
                    "inherit_option": True,
                    "set_option": False,
                },
                {
                    "role_name": "t18p_session",
                    "member_name": "t18p_gate_owner",
                    "admin_option": False,
                    "inherit_option": True,
                    "set_option": False,
                },
            ],
        }
    )
    assert "SET LOCAL search_path = pg_catalog, pg_temp" in driver.commands
    assert any("WHERE NOT pg_catalog.starts_with(rolname, 'pg_')" in cmd for cmd in driver.commands)
    assert any(
        "WHERE NOT pg_catalog.starts_with(r.rolname, 'pg_')" in cmd
        and "OR NOT pg_catalog.starts_with(mem.rolname, 'pg_')" in cmd
        for cmd in driver.commands
    )
    assert verification.coverage == PersonalClusterRolesCoverage(
        scope="CLOSED_TARGET_CLUSTER_ROLES_AND_MEMBERSHIPS",
        required_roles="EXACT_ATTRIBUTES_AND_NOLOGIN_ISOLATION",
        role_memberships="EXACT_CLOSED_ALLOWLIST_CHECKED",
        object_acls="NOT_COVERED_SEPARATE_PERMISSIONS_CHECK",
        next_allocation="NOT_VERIFIED_NO_NEXTVAL",
        p3="NOT_RUN",
    )
    assert verification.verification_sha256 == document_digest(
        verification, exclude="verification_sha256"
    )
    assert not any(
        token in command.lower() for command in driver.commands for token in ("nextval", "setval")
    )


@pytest.mark.parametrize(
    ("label", "roles", "message"),
    [
        ("missing-role", _role_rows()[1:], "missing required roles or contains unexpected roles"),
        (
            "duplicate-role",
            [*_role_rows()[:-1], _role_rows()[0]],
            "missing required roles or contains unexpected roles",
        ),
    ],
)
def test_cluster_roles_rejects_missing_duplicate_or_unexpected_role(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    roles: list[dict[str, Any]],
    message: str,
) -> None:
    driver = _FakeDriver()
    driver.roles = roles
    _install_roles_fakes(monkeypatch, driver)

    with pytest.raises(IntegrityFailure, match=message):
        _verify_roles()


@pytest.mark.parametrize("field", _ROLE_BOOLEANS[1:])
def test_cluster_roles_rejects_each_privileged_attribute(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    driver = _FakeDriver()
    driver.roles = _role_rows(privileged=field)
    _install_roles_fakes(monkeypatch, driver)

    with pytest.raises(IntegrityFailure, match="privileged attributes"):
        _verify_roles()


@pytest.mark.parametrize("role_name", ["ts_test", "t18p_session", "t18p_gate_owner"])
def test_cluster_roles_rejects_writer_or_owner_login(
    monkeypatch: pytest.MonkeyPatch,
    role_name: str,
) -> None:
    driver = _FakeDriver()
    driver.roles = _role_rows()
    driver.roles = [
        {
            **row,
            "rolcanlogin": True if row["rolname"] == role_name else row["rolcanlogin"],
        }
        for row in driver.roles
    ]
    _install_roles_fakes(monkeypatch, driver)

    with pytest.raises(IntegrityFailure, match="must be NOLOGIN"):
        _verify_roles()


@pytest.mark.parametrize("role_name", ["t18p_observer", "t18p_operator"])
def test_cluster_roles_rejects_non_login_observer_or_operator(
    monkeypatch: pytest.MonkeyPatch,
    role_name: str,
) -> None:
    driver = _FakeDriver()
    driver.roles = [
        {**row, "rolcanlogin": False if row["rolname"] == role_name else row["rolcanlogin"]}
        for row in _role_rows()
    ]
    _install_roles_fakes(monkeypatch, driver)

    with pytest.raises(IntegrityFailure, match="must be LOGIN"):
        _verify_roles()


@pytest.mark.parametrize(
    ("label", "memberships"),
    [
        ("missing", []),
        (
            "extra-ts-test-member",
            [_membership_row(), _membership_row("ts_test", "t18p_observer")],
        ),
        (
            "ts-test-as-member",
            [_membership_row(), _membership_row("t18p_session", "ts_test")],
        ),
        (
            "operator-inherits-owner",
            [_membership_row(), _membership_row("t18p_gate_owner", "t18p_operator")],
        ),
        ("extra-admin", [_membership_row(admin=True)]),
        ("extra-set", [_membership_row(set_option=True)]),
        ("missing-inherit", [_membership_row(inherit=False)]),
        ("login-inherits-writer", [_membership_row("ts_test", "t18p_observer")]),
    ],
)
def test_cluster_roles_rejects_any_non_allowlisted_membership(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    memberships: list[dict[str, Any]],
) -> None:
    driver = _FakeDriver()
    driver.memberships = memberships
    _install_roles_fakes(monkeypatch, driver)

    with pytest.raises(IntegrityFailure, match="exact closed allowlist"):
        _verify_roles()


@pytest.mark.parametrize(
    ("label", "mutate", "message"),
    [
        ("role-boolean", lambda driver: driver.roles[0].update({"rolsuper": 1}), "not a boolean"),
        (
            "membership-boolean",
            lambda driver: driver.memberships[0].update({"admin_option": 1}),
            "not a boolean",
        ),
        (
            "role-name",
            lambda driver: driver.roles[0].update({"rolname": None}),
            "role name is invalid",
        ),
    ],
)
def test_cluster_roles_rejects_type_confusion(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    mutate: Any,
    message: str,
) -> None:
    driver = _FakeDriver()
    mutate(driver)
    _install_roles_fakes(monkeypatch, driver)

    with pytest.raises(IntegrityFailure, match=message):
        _verify_roles()


@pytest.mark.parametrize(
    "transaction",
    [("off", "repeatable read"), ("on", "read committed")],
)
def test_cluster_roles_rejects_non_repeatable_read_or_read_write_transaction(
    monkeypatch: pytest.MonkeyPatch,
    transaction: tuple[str, str],
) -> None:
    _install_roles_fakes(monkeypatch, _FakeDriver(), transaction=transaction)

    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _verify_roles()


def test_cluster_roles_rejects_extra_rogue_role_and_non_listed_memberships(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _FakeDriver()
    driver.roles.append(_role_row("rogue_superuser", can_login=True, privileged="rolsuper"))
    _install_roles_fakes(monkeypatch, driver)
    with pytest.raises(IntegrityFailure, match="unexpected roles"):
        _verify_roles()

    driver2 = _FakeDriver()
    driver2.memberships.append(
        _membership_row(role_name="pg_write_all_data", member_name="t18p_observer")
    )
    _install_roles_fakes(monkeypatch, driver2)
    with pytest.raises(IntegrityFailure, match="exact closed allowlist"):
        _verify_roles()

    driver3 = _FakeDriver()
    driver3.memberships.append(
        _membership_row(role_name="ts_bootstrap_admin", member_name="t18p_observer")
    )
    _install_roles_fakes(monkeypatch, driver3)
    with pytest.raises(IntegrityFailure, match="exact closed allowlist"):
        _verify_roles()

    driver4 = _FakeDriver()
    driver4.roles = _role_rows(include_target_reader=False)
    driver4.memberships = [_membership_row()]
    _install_roles_fakes(monkeypatch, driver4)
    admin_verification = _verify_roles(expected_target_role="ts_bootstrap_admin")
    assert admin_verification.checked_roles == (
        "t18p_gate_owner",
        "t18p_observer",
        "t18p_operator",
        "t18p_session",
        "ts_bootstrap_admin",
        "ts_test",
    )
    assert admin_verification.observed_memberships == (
        ("t18p_session", "t18p_gate_owner", False, True, False),
    )

    for label, bad_memberships in (
        (
            "reader-set-option-true",
            [
                _membership_row(
                    role_name="pg_read_all_data", member_name=_TARGET_ROLE, set_option=True
                ),
                _membership_row(),
            ],
        ),
        (
            "reader-admin-option-true",
            [
                _membership_row(
                    role_name="pg_read_all_settings", member_name=_TARGET_ROLE, admin=True
                ),
                _membership_row(),
            ],
        ),
        (
            "reader-inherit-false",
            [
                _membership_row(
                    role_name="pg_read_all_data", member_name=_TARGET_ROLE, inherit=False
                ),
                _membership_row(),
            ],
        ),
        (
            "reader-pg-monitor",
            [
                _membership_row(role_name="pg_monitor", member_name=_TARGET_ROLE),
                _membership_row(),
            ],
        ),
        (
            "reader-pg-write-all-data",
            [
                _membership_row(role_name="pg_write_all_data", member_name=_TARGET_ROLE),
                _membership_row(),
            ],
        ),
        (
            "core-role-pg-read-all-data",
            [
                _membership_row(role_name="pg_read_all_data", member_name="t18p_observer"),
                _membership_row(),
            ],
        ),
        (
            "member-of-target-reader",
            [
                _membership_row(role_name=_TARGET_ROLE, member_name="t18p_observer"),
                _membership_row(),
            ],
        ),
    ):
        bad_driver = _FakeDriver()
        bad_driver.memberships = bad_memberships
        _install_roles_fakes(monkeypatch, bad_driver)
        with pytest.raises(IntegrityFailure, match="exact closed allowlist"):
            _verify_roles()
        assert label

    driver6_bad = _FakeDriver()
    driver6_bad.roles = _role_rows(include_target_reader=False)
    driver6_bad.memberships = [
        _membership_row(role_name="pg_read_all_data", member_name="t18p_observer"),
        _membership_row(),
    ]
    _install_roles_fakes(monkeypatch, driver6_bad)
    with pytest.raises(IntegrityFailure, match="exact closed allowlist"):
        _verify_roles(expected_target_role="ts_bootstrap_admin")


def test_cluster_roles_rejects_reserved_pg_reader_and_bad_inner_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _FakeDriver()
    calls = _install_roles_fakes(monkeypatch, driver)
    with pytest.raises(ContractError, match="reserved pg_ role"):
        _verify_roles(expected_target_role="pg_read_all_data")
    with pytest.raises(ContractError, match="application writer role"):
        _verify_roles(expected_target_role="ts_test")
    with pytest.raises(ContractError, match="reader role is required"):
        _verify_roles(expected_target_role=" ts_target_read ")
    for disallowed_core in ("t18p_gate_owner", "t18p_observer", "t18p_operator"):
        with pytest.raises(ContractError, match="ts_bootstrap_admin or a dedicated read-only role"):
            _verify_roles(expected_target_role=disallowed_core)
    with pytest.raises(ContractError, match="database oid must match"):
        _verify_roles(expected_target_database_oid=_TARGET_OID + 1)
    assert calls["transaction"] == 0
    assert driver.commands == []


@pytest.mark.parametrize("drift", ["transaction", "identity"])
def test_cluster_roles_rejects_transaction_or_identity_drift(
    monkeypatch: pytest.MonkeyPatch,
    drift: str,
) -> None:
    _install_roles_fakes(
        monkeypatch,
        _FakeDriver(),
        transaction_drift=drift == "transaction",
        identity_drift=drift == "identity",
    )

    with pytest.raises(IntegrityFailure, match=drift):
        _verify_roles()


def test_cluster_roles_contract_rejects_self_hash_and_invariant_tampering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_roles_fakes(monkeypatch, _FakeDriver())
    verification = _verify_roles()
    document = verification.model_dump()
    document["verification_sha256"] = "0" * 64
    with pytest.raises(ValidationError, match="self-digest"):
        PersonalClusterRolesVerification(**document)

    for field, value, message in (
        ("target_cluster_system_identifier", "cluster", "system identifier"),
        ("checked_roles", ("t18p_session",), "exact closed role set"),
        ("observed_memberships", (), "exact closed allowlist"),
        (
            "observed_memberships",
            (
                ("pg_read_all_data", "ts_target_read", False, True, True),
                ("t18p_session", "t18p_gate_owner", False, True, False),
            ),
            "exact closed allowlist",
        ),
        (
            "observed_memberships",
            (
                ("pg_write_all_data", "ts_target_read", False, True, False),
                ("t18p_session", "t18p_gate_owner", False, True, False),
            ),
            "exact closed allowlist",
        ),
    ):
        document = verification.model_dump()
        document[field] = value
        with pytest.raises(ValidationError, match=message):
            PersonalClusterRolesVerification(**document)

    # 6-role DTO rejects even pg_read_all_data memberships.
    six_role_doc = verification.model_dump()
    six_role_doc["checked_roles"] = (
        "t18p_gate_owner",
        "t18p_observer",
        "t18p_operator",
        "t18p_session",
        "ts_bootstrap_admin",
        "ts_test",
    )
    six_role_doc["observed_memberships"] = (
        ("pg_read_all_data", "t18p_observer", False, True, False),
        ("t18p_session", "t18p_gate_owner", False, True, False),
    )
    with pytest.raises(ValidationError, match="exact closed allowlist"):
        PersonalClusterRolesVerification(**six_role_doc)


def _closed_roles_reader(entered: list[str], *, close: bool = True) -> Any:
    @contextmanager
    def reader() -> Iterator[Any]:
        entered.append("reader_enter")
        connection = SimpleNamespace(closed=False)
        try:
            yield connection
        finally:
            if close:
                connection.closed = True
            entered.append("reader_exit")

    return reader


@pytest.mark.parametrize(
    ("label", "gate", "reader", "role", "message"),
    [
        ("not-closed", _gate(_target_resource(), "CLOSING"), None, _TARGET_ROLE, "admitted CLOSED"),
        ("not-gate", SimpleNamespace(state="OPEN"), None, _TARGET_ROLE, "admitted CLOSED"),
        (
            "not-callable",
            _gate(_target_resource()),
            "not-callable",
            _TARGET_ROLE,
            "context manager",
        ),
        ("writer-role", _gate(_target_resource()), None, "ts_test", "application writer"),
        ("session-role", _gate(_target_resource()), None, "t18p_session", "application writer"),
        (
            "gate-owner-role",
            _gate(_target_resource()),
            None,
            "t18p_gate_owner",
            "ts_bootstrap_admin or a dedicated read-only role",
        ),
        (
            "observer-role",
            _gate(_target_resource()),
            None,
            "t18p_observer",
            "ts_bootstrap_admin or a dedicated read-only role",
        ),
        (
            "operator-role",
            _gate(_target_resource()),
            None,
            "t18p_operator",
            "ts_bootstrap_admin or a dedicated read-only role",
        ),
        ("pg-role", _gate(_target_resource()), None, "pg_read_all_data", "reserved pg_ role"),
        ("padded-role", _gate(_target_resource()), None, " ts_target_read ", "reader role"),
        ("empty-role", _gate(_target_resource()), None, " ", "reader role is required"),
    ],
)
def test_closed_roles_wrapper_rejects_before_hold(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    gate: Any,
    reader: Any,
    role: str,
    message: str,
) -> None:
    entered: list[str] = []

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        entered.append("hold")
        yield

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    with pytest.raises(ContractError, match=message):
        recovery_module._verify_closed_personal_cluster_roles_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            gate,
            _closed_roles_reader(entered) if reader is None else reader,
            expected_target_role=role,
        )
    assert entered == []


def test_closed_roles_wrapper_rejects_bad_target_before_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered: list[str] = []
    target = _target_resource()
    bad_target = target.model_copy(
        update={"cluster": target.cluster.model_copy(update={"port": 63371})}
    )

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        entered.append("hold")
        yield

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    with pytest.raises(ContractError, match="approved P3 endpoint"):
        recovery_module._verify_closed_personal_cluster_roles_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(bad_target),
            _closed_roles_reader(entered),
            expected_target_role=_TARGET_ROLE,
        )
    assert entered == []


def test_closed_roles_wrapper_nests_reader_strictly_before_hold_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target_resource()
    events: list[str] = []
    receipt = cast(PersonalClusterRolesVerification, object())

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        events.append("hold_enter")
        yield
        events.append("hold_exit")

    @contextmanager
    def reader() -> Iterator[Any]:
        events.append("reader_enter")
        connection = SimpleNamespace(closed=False)
        yield connection
        connection.closed = True
        events.append("reader_exit")

    def verify(connection: Any, **kwargs: Any) -> PersonalClusterRolesVerification:
        events.append("verify")
        assert kwargs["target_resource"] == target
        return receipt

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    monkeypatch.setattr(recovery_module, "_verify_personal_cluster_roles_on_target", verify)

    observed = recovery_module._verify_closed_personal_cluster_roles_target(
        cast(Any, object()),
        cast(Any, object()),
        "d" * 64,
        _gate(target),
        reader,
        expected_target_role=_TARGET_ROLE,
    )

    assert observed is receipt
    assert events == ["hold_enter", "reader_enter", "verify", "reader_exit", "hold_exit"]


def test_closed_roles_wrapper_unwinds_and_fails_closed_on_errors_or_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target_resource()
    events: list[str] = []

    @contextmanager
    def hold_ok(*args: Any, **kwargs: Any) -> Iterator[None]:
        events.append("hold_enter")
        try:
            yield
        finally:
            events.append("hold_exit")

    @contextmanager
    def reader_ok() -> Iterator[Any]:
        events.append("reader_enter")
        connection = SimpleNamespace(closed=False)
        try:
            yield connection
        finally:
            connection.closed = True
            events.append("reader_exit")

    def verify_fail(connection: Any, **kwargs: Any) -> PersonalClusterRolesVerification:
        events.append("verify_fail")
        raise IntegrityFailure("inner role verification failure")

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_ok)
    monkeypatch.setattr(recovery_module, "_verify_personal_cluster_roles_on_target", verify_fail)
    with pytest.raises(IntegrityFailure, match="inner role verification failure"):
        recovery_module._verify_closed_personal_cluster_roles_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(target),
            reader_ok,
            expected_target_role=_TARGET_ROLE,
        )
    assert events == ["hold_enter", "reader_enter", "verify_fail", "reader_exit", "hold_exit"]

    @contextmanager
    def hold_exit_fail(*args: Any, **kwargs: Any) -> Iterator[None]:
        yield
        raise IntegrityFailure("hold exit drain failed")

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_exit_fail)
    monkeypatch.setattr(
        recovery_module,
        "_verify_personal_cluster_roles_on_target",
        lambda connection, **kwargs: cast(PersonalClusterRolesVerification, object()),
    )
    with pytest.raises(IntegrityFailure, match="hold exit drain failed"):
        recovery_module._verify_closed_personal_cluster_roles_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(target),
            reader_ok,
            expected_target_role=_TARGET_ROLE,
        )

    @contextmanager
    def reader_leaks() -> Iterator[Any]:
        yield SimpleNamespace(closed=False)

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_ok)
    with pytest.raises(IntegrityFailure, match="connection stayed open"):
        recovery_module._verify_closed_personal_cluster_roles_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(target),
            reader_leaks,
            expected_target_role=_TARGET_ROLE,
        )


def _entry(**overrides: Any) -> PersonalSequenceReadinessEntry:
    values: dict[str, Any] = {
        "sequence_name": "public.called_seq",
        "data_type": "bigint",
        "increment_by": 1,
        "min_value": 1,
        "max_value": 100,
        "cycle": False,
        "last_value": 5,
        "is_called": True,
        "expected_next_value": 6,
        "owned_by_table": None,
        "owned_by_column": None,
        "observed_column_extreme": None,
    }
    values.update(overrides)
    return PersonalSequenceReadinessEntry(**values)


def _coverage() -> PersonalSequenceReadinessCoverage:
    return PersonalSequenceReadinessCoverage(
        scope="CLOSED_TARGET_SEQUENCE_ALLOCATION_READINESS",
        definition_and_bounds="EXACT_NEXT_VALUE_WITHIN_MIN_MAX",
        owned_column_headroom="STRICT_NEXT_GT_TABLE_MAX_OR_LT_MIN",
        maintenance_event_seq_headroom="EXACT_NEXT_GT_TAIL_SEQ",
        nextval_executed=False,
        p3="NOT_RUN",
    )


def _maintenance_entry(**overrides: Any) -> PersonalSequenceReadinessEntry:
    values: dict[str, Any] = {
        "sequence_name": _MAINTENANCE_SEQUENCE,
        "data_type": "bigint",
        "increment_by": 1,
        "min_value": 1,
        "max_value": 10_000,
        "cycle": False,
        "last_value": 5,
        "is_called": True,
        "expected_next_value": 6,
        "owned_by_table": "platform.maintenance_events",
        "owned_by_column": "event_seq",
        "observed_column_extreme": 5,
    }
    values.update(overrides)
    return PersonalSequenceReadinessEntry(**values)


def _receipt_kwargs(
    *,
    revision: str = _REVISION_0025,
    sequences: tuple[PersonalSequenceReadinessEntry, ...] | None = None,
    tail: int = 5,
    next_seq: int = 6,
) -> dict[str, Any]:
    entries = (
        sequences
        if sequences is not None
        else (
            _maintenance_entry(),
            _entry(),
        )
    )
    values: dict[str, Any] = {
        "readiness_version": "t18p.sequence-allocation-readiness@1",
        "schema_revision": revision,
        "target_resource_incarnation": str(uuid4()),
        "target_database_oid": _TARGET_OID,
        "target_cluster_system_identifier": _TARGET_SYSTEM_IDENTIFIER,
        "sequence_count": len(entries),
        "sequences": entries,
        "maintenance_events_tail_seq": tail,
        "maintenance_events_next_seq": next_seq,
        "coverage": _coverage(),
        "readiness_sha256": "0" * 64,
    }
    draft = PersonalSequenceReadinessReceipt.model_construct(**values)
    values["readiness_sha256"] = document_digest(draft, exclude="readiness_sha256")
    return values


@pytest.mark.parametrize("revision", [_REVISION_0025, _REVISION_0026])
def test_sequence_readiness_contract_accepts_both_revisions(revision: str) -> None:
    receipt = PersonalSequenceReadinessReceipt(**_receipt_kwargs(revision=revision))

    assert receipt.schema_revision == revision
    assert receipt.sequence_count == 2
    assert receipt.sequences == (_maintenance_entry(), _entry())
    assert receipt.coverage == _coverage()
    assert receipt.readiness_sha256 == document_digest(receipt, exclude="readiness_sha256")


@pytest.mark.parametrize(
    ("label", "overrides", "message"),
    [
        ("zero-increment", {"increment_by": 0}, "increment cannot be zero"),
        (
            "outside-max",
            {"last_value": 100, "expected_next_value": 101},
            "outside the sequence bounds",
        ),
        (
            "owned-table-only",
            {"owned_by_table": "public.t", "owned_by_column": None},
            "both be present",
        ),
        ("unowned-extreme", {"observed_column_extreme": 1}, "cannot carry"),
        (
            "ascending-collision",
            {
                "owned_by_table": "public.t",
                "owned_by_column": "id",
                "observed_column_extreme": 6,
            },
            "not above",
        ),
        (
            "descending-collision",
            {
                "increment_by": -1,
                "last_value": 10,
                "expected_next_value": 9,
                "owned_by_table": "public.t",
                "owned_by_column": "id",
                "observed_column_extreme": 9,
            },
            "not below",
        ),
        (
            "called-without-last",
            {"last_value": None},
            "missing its last value",
        ),
        (
            "called-math",
            {"expected_next_value": 8},
            "does not follow",
        ),
        (
            "uncalled-math",
            {"is_called": False, "last_value": 5, "expected_next_value": 6},
            "differs from its last value",
        ),
    ],
)
def test_sequence_entry_rejects_incoherent_values(
    label: str,
    overrides: dict[str, Any],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        _entry(**overrides)


@pytest.mark.parametrize(
    ("label", "mutate", "message"),
    [
        ("count", lambda d: d.update({"sequence_count": 1}), "count does not match"),
        (
            "unordered",
            lambda d: d.update({"sequences": (_entry(), _maintenance_entry())}),
            "not strictly ordered",
        ),
        (
            "duplicate",
            lambda d: d.update({"sequences": (_entry(), _entry()), "sequence_count": 2}),
            "not strictly ordered",
        ),
        (
            "missing-maintenance",
            lambda d: d.update({"sequences": (_entry(),), "sequence_count": 1}),
            "missing or duplicated",
        ),
        (
            "next-mismatch",
            lambda d: d.update({"maintenance_events_next_seq": 7}),
            "differs from the receipt",
        ),
        (
            "next-not-above-tail",
            lambda d: d.update(
                {"maintenance_events_tail_seq": 6, "maintenance_events_next_seq": 6}
            ),
            "does not exceed the tail",
        ),
        (
            "extreme-mismatch",
            lambda d: d.update(
                {"sequences": (_maintenance_entry(observed_column_extreme=4), _entry())}
            ),
            "column extreme differs",
        ),
        (
            "self-hash",
            lambda d: d.update({"readiness_sha256": "0" * 64}),
            "self-digest",
        ),
        (
            "system-identifier",
            lambda d: d.update({"target_cluster_system_identifier": "cluster"}),
            "system identifier",
        ),
    ],
)
def test_sequence_readiness_contract_rejects_tampering(
    label: str,
    mutate: Any,
    message: str,
) -> None:
    document = _receipt_kwargs()
    mutate(document)
    with pytest.raises(ValidationError, match=message):
        PersonalSequenceReadinessReceipt(**document)


def _definition(
    schema: str,
    name: str,
    *,
    data_type: str = "bigint",
    start_value: int = 1,
    increment_by: int = 1,
    min_value: int = 1,
    max_value: int = 10_000,
    cycle: Any = False,
    owned: tuple[str, str, str] | None = None,
) -> dict[str, Any]:
    return {
        "schema": schema,
        "name": name,
        "data_type": data_type,
        "start_value": start_value,
        "increment_by": increment_by,
        "min_value": min_value,
        "max_value": max_value,
        "cache_size": 1,
        "cycle": cycle,
        "owned_by_schema": None if owned is None else owned[0],
        "owned_by_relation": None if owned is None else owned[1],
        "owned_by_column": None if owned is None else owned[2],
        "owned_by_column_ordinal": None if owned is None else 1,
        "ownership_dependency_type": None if owned is None else "a",
    }


def _definitions() -> list[dict[str, Any]]:
    return [
        _definition("public", "called_seq"),
        _definition("public", "uncalled_seq", start_value=4),
        _definition(
            "public",
            "decreasing_seq",
            start_value=10,
            increment_by=-1,
            min_value=0,
            owned=("workflow", "runs", "id"),
        ),
        _definition(
            "platform",
            "maintenance_events_event_seq_seq",
            owned=("platform", "maintenance_events", "event_seq"),
        ),
    ]


def _inventory() -> dict[str, dict[str, Any]]:
    return {
        "public.called_seq": {"last_value": 5, "is_called": True},
        "public.uncalled_seq": {"last_value": None, "is_called": False},
        "public.decreasing_seq": {"last_value": 2, "is_called": True},
        _MAINTENANCE_SEQUENCE: {"last_value": 5, "is_called": True},
    }


def _install_sequence_fakes(
    monkeypatch: pytest.MonkeyPatch,
    driver: _FakeDriver,
    *,
    definitions: list[dict[str, Any]] | None = None,
    inventory: dict[str, dict[str, Any]] | None = None,
    transaction: tuple[str, str] = ("on", "repeatable read"),
    transaction_drift: bool = False,
    identity_drift: bool = False,
) -> dict[str, Any]:
    calls = _install_roles_fakes(
        monkeypatch,
        driver,
        transaction=transaction,
        transaction_drift=transaction_drift,
        identity_drift=identity_drift,
    )

    def known_schemas(connection: Any, *, t18p_tls_overlay: bool = False) -> None:
        calls["known_schemas"] = t18p_tls_overlay

    def revision(connection: Any, expected_revision: str) -> None:
        calls["revision"] = expected_revision

    def supported_objects(connection: Any, *, location: str) -> None:
        calls["supported_objects"] = location

    row_security_iter = iter(driver.row_security_values)

    def row_security(connection: Any) -> str:
        calls["row_security"] = calls.get("row_security", 0) + 1
        return next(row_security_iter, "off")

    monkeypatch.setattr(recovery_module, "_check_known_schemas", known_schemas)
    monkeypatch.setattr(recovery_module, "_verify_personal_target_revision", revision)
    monkeypatch.setattr(
        recovery_module, "_require_supported_personal_data_objects", supported_objects
    )
    monkeypatch.setattr(recovery_module, "_personal_row_security", row_security)
    monkeypatch.setattr(
        recovery_module,
        "_sequence_definitions",
        lambda connection: definitions if definitions is not None else _definitions(),
    )
    monkeypatch.setattr(
        recovery_module,
        "sequence_inventory",
        lambda connection: inventory if inventory is not None else _inventory(),
    )
    return calls


def _verify_sequences(
    *,
    target: ResourceIdentity | None = None,
    revision: str = _REVISION_0025,
    role: str = _TARGET_ROLE,
    oid: int = _TARGET_OID,
    tail: int = 5,
) -> PersonalSequenceReadinessReceipt:
    return recovery_module._verify_personal_sequence_allocation_readiness_on_target(
        cast(Connection, object()),
        target_resource=_target_resource() if target is None else target,
        expected_revision=revision,
        expected_target_role=role,
        expected_target_database_oid=oid,
        expected_maintenance_tail_seq=tail,
    )


@pytest.mark.parametrize("revision", [_REVISION_0025, _REVISION_0026])
def test_sequence_readiness_accepts_safe_nonempty_target(
    monkeypatch: pytest.MonkeyPatch,
    revision: str,
) -> None:
    driver = _FakeDriver()
    driver.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    calls = _install_sequence_fakes(monkeypatch, driver)

    receipt = _verify_sequences(revision=revision)

    assert receipt.schema_revision == revision
    assert receipt.sequence_count == 4
    assert tuple(entry.sequence_name for entry in receipt.sequences) == (
        _MAINTENANCE_SEQUENCE,
        "public.called_seq",
        "public.decreasing_seq",
        "public.uncalled_seq",
    )
    by_name = {entry.sequence_name: entry for entry in receipt.sequences}
    assert by_name[_MAINTENANCE_SEQUENCE].expected_next_value == 6
    assert by_name[_MAINTENANCE_SEQUENCE].observed_column_extreme == 5
    assert by_name[_MAINTENANCE_SEQUENCE].owned_by_table == "platform.maintenance_events"
    assert by_name[_MAINTENANCE_SEQUENCE].owned_by_column == "event_seq"
    assert by_name["public.uncalled_seq"].last_value is None
    assert by_name["public.uncalled_seq"].expected_next_value == 4
    assert by_name["public.decreasing_seq"].expected_next_value == 1
    assert by_name["public.decreasing_seq"].observed_column_extreme == 3
    assert receipt.maintenance_events_tail_seq == 5
    assert receipt.maintenance_events_next_seq == 6
    assert receipt.coverage == _coverage()
    assert receipt.readiness_sha256 == document_digest(receipt, exclude="readiness_sha256")
    assert calls == {
        "transaction": 2,
        "identity": 2,
        "known_schemas": True,
        "revision": revision,
        "supported_objects": "target",
        "row_security": 2,
    }
    assert "SET LOCAL search_path = pg_catalog, pg_temp" in driver.commands
    assert "SET LOCAL row_security = off" in driver.commands
    assert any("FROM ONLY" in command for command in driver.commands)
    assert not any(
        token in command.lower() for command in driver.commands for token in ("nextval", "setval")
    )


def test_sequence_readiness_handles_pg18_uncalled_int_last_value_and_partitioned_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _FakeDriver()
    driver.relations = {
        "platform.maintenance_events": (101, "r", "p", False, False, False, False),
        "workflow.runs": (202, "p", "p", False, False, False, False),
    }
    driver.bad_partitions = {202: []}
    driver.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    inventory = _inventory()
    inventory["public.uncalled_seq"] = {"last_value": 4, "is_called": False}
    _install_sequence_fakes(monkeypatch, driver, inventory=inventory)

    receipt = _verify_sequences()
    by_name = {entry.sequence_name: entry for entry in receipt.sequences}
    assert by_name["public.uncalled_seq"].last_value == 4
    assert by_name["public.uncalled_seq"].is_called is False
    assert by_name["public.uncalled_seq"].expected_next_value == 4
    assert any("pg_catalog.min" in cmd and "FROM ONLY" not in cmd for cmd in driver.commands)
    assert any("pg_catalog.max" in cmd and "FROM ONLY" in cmd for cmd in driver.commands)


@pytest.mark.parametrize(
    ("relation_row", "bad_parts", "match"),
    [
        (None, {}, "owning relation is missing"),
        ((101, "r", "u", False, False, False, False), {}, "not a persistent table"),
        ((101, "r", "p", False, True, False, False), {}, "row-level security enabled"),
        ((101, "r", "p", False, False, True, False), {}, "row-level security enabled"),
        ((101, "r", "p", True, False, False, False), {}, "participates in inheritance"),
        ((101, "r", "p", False, False, False, True), {}, "participates in inheritance"),
        (
            (202, "p", "p", False, False, False, False),
            {202: [("r", "u", False, False)]},
            "unsupported leaves",
        ),
    ],
)
def test_sequence_readiness_rejects_unsafe_owning_tables(
    monkeypatch: pytest.MonkeyPatch,
    relation_row: tuple[int, str, str, bool, bool, bool, bool] | None,
    bad_parts: dict[int, list[tuple[Any, ...]]],
    match: str,
) -> None:
    driver = _FakeDriver()
    driver.relations = {
        "platform.maintenance_events": (101, "r", "p", False, False, False, False),
        "workflow.runs": relation_row,
    }
    driver.bad_partitions = bad_parts
    driver.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    _install_sequence_fakes(monkeypatch, driver)

    with pytest.raises(IntegrityFailure, match=match):
        _verify_sequences()


def test_sequence_readiness_rejects_row_security_on_and_smallint_overflow_and_forged_dto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _FakeDriver()
    driver.row_security_values = ["on", "off"]
    _install_sequence_fakes(monkeypatch, driver)
    with pytest.raises(IntegrityFailure, match="row_security = off"):
        _verify_sequences()

    driver_rs_drift = _FakeDriver()
    driver_rs_drift.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    driver_rs_drift.row_security_values = ["off", "on"]
    _install_sequence_fakes(monkeypatch, driver_rs_drift)
    with pytest.raises(IntegrityFailure, match="row_security drifted"):
        _verify_sequences()

    driver_part_maint = _FakeDriver()
    driver_part_maint.relations = {
        "platform.maintenance_events": (101, "p", "p", False, False, False, False),
        "workflow.runs": (202, "r", "p", False, False, False, False),
    }
    driver_part_maint.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    _install_sequence_fakes(monkeypatch, driver_part_maint)
    with pytest.raises(IntegrityFailure, match="cannot be partitioned"):
        _verify_sequences()

    defs_inc = _definitions()
    defs_inc[0] = _definition("public", "called_seq", data_type="smallint", increment_by=40_000)
    driver_inc = _FakeDriver()
    driver_inc.aggregates = {("max", "platform.maintenance_events"): 5, ("min", "workflow.runs"): 3}
    _install_sequence_fakes(monkeypatch, driver_inc, definitions=defs_inc)
    with pytest.raises(IntegrityFailure, match="increment exceeds smallint range"):
        _verify_sequences()

    defs = _definitions()
    defs[0] = _definition("public", "called_seq", data_type="smallint", max_value=100_000)
    driver2 = _FakeDriver()
    driver2.aggregates = {("max", "platform.maintenance_events"): 5, ("min", "workflow.runs"): 3}
    _install_sequence_fakes(monkeypatch, driver2, definitions=defs)
    with pytest.raises(IntegrityFailure, match="exceed smallint range"):
        _verify_sequences()

    # Out-of-range increment_by rejected by Entry DTO even when uncalled.
    with pytest.raises(ValidationError, match="increment exceeds PostgreSQL data type range"):
        PersonalSequenceReadinessEntry(
            sequence_name="public.small_inc_seq",
            data_type="smallint",
            increment_by=40_000,
            min_value=1,
            max_value=32_767,
            cycle=False,
            last_value=None,
            is_called=False,
            expected_next_value=1,
            owned_by_table=None,
            owned_by_column=None,
            observed_column_extreme=None,
        )

    # Forged maintenance_events_event_seq_seq pointing to another table is rejected by DTO.
    doc = _receipt_kwargs()
    bad_entry = doc["sequences"][0].model_copy(
        update={"owned_by_table": "workflow.runs", "owned_by_column": "id"}
    )
    doc["sequences"] = (bad_entry, *doc["sequences"][1:])
    draft = PersonalSequenceReadinessReceipt.model_construct(
        **{**doc, "readiness_sha256": "0" * 64}
    )
    doc["readiness_sha256"] = document_digest(draft, exclude="readiness_sha256")
    with pytest.raises(ValidationError, match="ownership or direction is invalid"):
        PersonalSequenceReadinessReceipt(**doc)

    # Smallint range overflow rejected by Entry DTO.
    with pytest.raises(ValidationError, match="PostgreSQL data type range"):
        PersonalSequenceReadinessEntry(
            sequence_name="public.small_seq",
            data_type="smallint",
            increment_by=1,
            min_value=1,
            max_value=50_000,
            cycle=False,
            last_value=5,
            is_called=True,
            expected_next_value=6,
            owned_by_table=None,
            owned_by_column=None,
            observed_column_extreme=None,
        )

    # Non-RR transaction rejected on sequence readiness.
    driver3 = _FakeDriver()
    _install_sequence_fakes(monkeypatch, driver3, transaction=("on", "read committed"))
    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _verify_sequences()


def test_sequence_readiness_accepts_empty_owned_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _FakeDriver()
    driver.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): None,
    }
    _install_sequence_fakes(monkeypatch, driver)

    receipt = _verify_sequences()
    decreasing = next(
        entry for entry in receipt.sequences if entry.sequence_name == "public.decreasing_seq"
    )
    assert decreasing.owned_by_table == "workflow.runs"
    assert decreasing.observed_column_extreme is None


def _sequence_drift(
    definitions: list[dict[str, Any]] | None = None,
    inventory: dict[str, dict[str, Any]] | None = None,
    aggregates: dict[tuple[str, str], int | None] | None = None,
    tail: int = 5,
) -> dict[str, Any]:
    return {
        "definitions": definitions,
        "inventory": inventory,
        "aggregates": aggregates,
        "tail": tail,
    }


@pytest.mark.parametrize(
    ("label", "drift", "message"),
    [
        (
            "cycle",
            _sequence_drift(
                definitions=[
                    {**_definition("public", "called_seq"), "cycle": True},
                    *_definitions()[1:],
                ]
            ),
            "cycles",
        ),
        (
            "zero-increment",
            _sequence_drift(
                definitions=[
                    {**_definition("public", "called_seq"), "increment_by": 0},
                    *_definitions()[1:],
                ]
            ),
            "increment is zero",
        ),
        (
            "inverted-bounds",
            _sequence_drift(
                definitions=[
                    {
                        **_definition("public", "called_seq"),
                        "min_value": 100,
                        "max_value": 50,
                    },
                    *_definitions()[1:],
                ]
            ),
            "bounds are inverted",
        ),
        (
            "exhausted",
            _sequence_drift(
                definitions=[
                    {
                        **_definition("public", "called_seq", max_value=100),
                    },
                    *_definitions()[1:],
                ],
                inventory={
                    **_inventory(),
                    "public.called_seq": {"last_value": 100, "is_called": True},
                },
            ),
            "outside its bounds",
        ),
        (
            "below-min",
            _sequence_drift(
                inventory={
                    **_inventory(),
                    "public.decreasing_seq": {"last_value": 0, "is_called": True},
                },
            ),
            "outside its bounds",
        ),
        (
            "ascending-collision",
            _sequence_drift(
                aggregates={
                    ("max", "platform.maintenance_events"): 6,
                    ("min", "workflow.runs"): 3,
                }
            ),
            "column maximum",
        ),
        (
            "descending-collision",
            _sequence_drift(
                aggregates={
                    ("max", "platform.maintenance_events"): 5,
                    ("min", "workflow.runs"): 1,
                }
            ),
            "column minimum",
        ),
        (
            "called-without-last",
            _sequence_drift(
                inventory={
                    **_inventory(),
                    "public.called_seq": {"last_value": None, "is_called": True},
                }
            ),
            "called without a last value",
        ),
        (
            "set-mismatch",
            _sequence_drift(
                inventory={
                    key: value
                    for key, value in _inventory().items()
                    if key != "public.uncalled_seq"
                }
            ),
            "do not match",
        ),
        (
            "missing-maintenance",
            _sequence_drift(
                definitions=[
                    row
                    for row in _definitions()
                    if row["name"] != "maintenance_events_event_seq_seq"
                ],
                inventory={
                    key: value
                    for key, value in _inventory().items()
                    if key != _MAINTENANCE_SEQUENCE
                },
            ),
            "maintenance event sequence is missing",
        ),
        (
            "maintenance-ownership",
            _sequence_drift(
                definitions=[
                    *[
                        row
                        for row in _definitions()
                        if row["name"] != "maintenance_events_event_seq_seq"
                    ],
                    _definition(
                        "platform",
                        "maintenance_events_event_seq_seq",
                        owned=("platform", "maintenance_gate", "event_seq"),
                    ),
                ],
                aggregates={
                    ("max", "platform.maintenance_events"): 5,
                    ("max", "platform.maintenance_gate"): 5,
                    ("min", "workflow.runs"): 3,
                },
            ),
            "ownership is not exact",
        ),
        (
            "maintenance-extreme",
            _sequence_drift(
                aggregates={
                    ("max", "platform.maintenance_events"): 4,
                    ("min", "workflow.runs"): 3,
                }
            ),
            "column extreme differs",
        ),
        (
            "increment-type",
            _sequence_drift(
                definitions=[
                    {**_definition("public", "called_seq"), "increment_by": True},
                    *_definitions()[1:],
                ]
            ),
            "is not an integer",
        ),
        (
            "last-value-type",
            _sequence_drift(
                inventory={
                    **_inventory(),
                    "public.called_seq": {"last_value": "5", "is_called": True},
                }
            ),
            "last value is not an integer",
        ),
        (
            "is-called-type",
            _sequence_drift(
                inventory={
                    **_inventory(),
                    "public.called_seq": {"last_value": 5, "is_called": 1},
                }
            ),
            "is_called is not a boolean",
        ),
        (
            "extreme-type",
            _sequence_drift(
                aggregates={
                    ("max", "platform.maintenance_events"): 5,
                    ("min", "workflow.runs"): True,
                }
            ),
            "column extreme is not an integer",
        ),
    ],
)
def test_sequence_readiness_rejects_unsafe_drift(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    drift: dict[str, Any],
    message: str,
) -> None:
    driver = _FakeDriver()
    driver.aggregates = drift["aggregates"] or {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    _install_sequence_fakes(
        monkeypatch,
        driver,
        definitions=drift["definitions"],
        inventory=drift["inventory"],
    )

    with pytest.raises(IntegrityFailure, match=message):
        _verify_sequences(tail=drift["tail"])


def test_sequence_readiness_rejects_non_persistent_owning_relation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _FakeDriver()
    driver.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    driver.relations = {"workflow.runs": (102, "v", "p", False, False, False, False)}
    _install_sequence_fakes(monkeypatch, driver)

    with pytest.raises(IntegrityFailure, match="not a persistent table"):
        _verify_sequences()


def test_sequence_readiness_rejects_non_repeatable_read_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _FakeDriver()
    driver.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    _install_sequence_fakes(
        monkeypatch,
        driver,
        transaction=("off", "repeatable read"),
    )

    with pytest.raises(ContractError, match="repeatable-read read-only"):
        _verify_sequences()


@pytest.mark.parametrize("drift", ["transaction", "identity"])
def test_sequence_readiness_rejects_transaction_or_identity_drift(
    monkeypatch: pytest.MonkeyPatch,
    drift: str,
) -> None:
    driver = _FakeDriver()
    driver.aggregates = {
        ("max", "platform.maintenance_events"): 5,
        ("min", "workflow.runs"): 3,
    }
    _install_sequence_fakes(
        monkeypatch,
        driver,
        transaction_drift=drift == "transaction",
        identity_drift=drift == "identity",
    )

    with pytest.raises(IntegrityFailure, match=drift):
        _verify_sequences()


def _closed_sequence_reader(entered: list[str]) -> Any:
    @contextmanager
    def reader() -> Iterator[Any]:
        entered.append("reader_enter")
        connection = SimpleNamespace(closed=False)
        try:
            yield connection
        finally:
            connection.closed = True
            entered.append("reader_exit")

    return reader


@pytest.mark.parametrize(
    ("label", "gate", "reader", "revision", "tail", "message"),
    [
        (
            "not-closed",
            _gate(_target_resource(), "CLOSING"),
            None,
            _REVISION_0025,
            5,
            "admitted CLOSED",
        ),
        (
            "not-callable",
            _gate(_target_resource()),
            "not-callable",
            _REVISION_0025,
            5,
            "context manager",
        ),
        ("revision", _gate(_target_resource()), None, "0024", 5, "0025/0026"),
        ("tail-zero", _gate(_target_resource()), None, _REVISION_0025, 0, "positive maintenance"),
        (
            "tail-bool",
            _gate(_target_resource()),
            None,
            _REVISION_0025,
            True,
            "positive maintenance",
        ),
    ],
)
def test_closed_sequence_wrapper_rejects_before_hold(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    gate: Any,
    reader: Any,
    revision: str,
    tail: int,
    message: str,
) -> None:
    entered: list[str] = []

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        entered.append("hold")
        yield

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    with pytest.raises(ContractError, match=message):
        recovery_module._verify_closed_personal_sequence_allocation_readiness_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            gate,
            _closed_sequence_reader(entered) if reader is None else reader,
            expected_revision=revision,
            expected_target_role=_TARGET_ROLE,
            expected_maintenance_tail_seq=tail,
        )
    assert entered == []

    for bad_role, bad_match in (
        ("pg_read_all_data", "reserved pg_ role"),
        ("t18p_gate_owner", "ts_bootstrap_admin or a dedicated read-only role"),
        ("t18p_observer", "ts_bootstrap_admin or a dedicated read-only role"),
        (" ts_target_read ", "reader role is required"),
    ):
        with pytest.raises(ContractError, match=bad_match):
            recovery_module._verify_closed_personal_sequence_allocation_readiness_target(
                cast(Any, object()),
                cast(Any, object()),
                "d" * 64,
                _gate(_target_resource()),
                _closed_sequence_reader(entered),
                expected_revision=_REVISION_0025,
                expected_target_role=bad_role,
                expected_maintenance_tail_seq=5,
            )
    assert entered == []


def test_closed_sequence_wrapper_nests_reader_strictly_before_hold_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target_resource()
    events: list[str] = []
    receipt = cast(PersonalSequenceReadinessReceipt, object())

    @contextmanager
    def hold(*args: Any, **kwargs: Any) -> Iterator[None]:
        events.append("hold_enter")
        yield
        events.append("hold_exit")

    @contextmanager
    def reader() -> Iterator[Any]:
        events.append("reader_enter")
        connection = SimpleNamespace(closed=False)
        yield connection
        connection.closed = True
        events.append("reader_exit")

    def verify(connection: Any, **kwargs: Any) -> PersonalSequenceReadinessReceipt:
        events.append("verify")
        assert kwargs["expected_revision"] == _REVISION_0026
        assert kwargs["expected_maintenance_tail_seq"] == 5
        return receipt

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold)
    monkeypatch.setattr(
        recovery_module,
        "_verify_personal_sequence_allocation_readiness_on_target",
        verify,
    )

    observed = recovery_module._verify_closed_personal_sequence_allocation_readiness_target(
        cast(Any, object()),
        cast(Any, object()),
        "d" * 64,
        _gate(target),
        reader,
        expected_revision=_REVISION_0026,
        expected_target_role=_TARGET_ROLE,
        expected_maintenance_tail_seq=5,
    )

    assert observed is receipt
    assert events == ["hold_enter", "reader_enter", "verify", "reader_exit", "hold_exit"]


def test_closed_sequence_wrapper_unwinds_and_fails_closed_on_errors_or_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target_resource()
    events: list[str] = []

    @contextmanager
    def hold_ok(*args: Any, **kwargs: Any) -> Iterator[None]:
        events.append("hold_enter")
        try:
            yield
        finally:
            events.append("hold_exit")

    @contextmanager
    def reader_ok() -> Iterator[Any]:
        events.append("reader_enter")
        connection = SimpleNamespace(closed=False)
        try:
            yield connection
        finally:
            connection.closed = True
            events.append("reader_exit")

    def verify_fail(connection: Any, **kwargs: Any) -> PersonalSequenceReadinessReceipt:
        events.append("verify_fail")
        raise IntegrityFailure("inner sequence readiness failure")

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_ok)
    monkeypatch.setattr(
        recovery_module,
        "_verify_personal_sequence_allocation_readiness_on_target",
        verify_fail,
    )
    with pytest.raises(IntegrityFailure, match="inner sequence readiness failure"):
        recovery_module._verify_closed_personal_sequence_allocation_readiness_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(target),
            reader_ok,
            expected_revision=_REVISION_0025,
            expected_target_role=_TARGET_ROLE,
            expected_maintenance_tail_seq=5,
        )
    assert events == ["hold_enter", "reader_enter", "verify_fail", "reader_exit", "hold_exit"]

    @contextmanager
    def hold_exit_fail(*args: Any, **kwargs: Any) -> Iterator[None]:
        yield
        raise IntegrityFailure("hold exit drain failed")

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_exit_fail)
    monkeypatch.setattr(
        recovery_module,
        "_verify_personal_sequence_allocation_readiness_on_target",
        lambda connection, **kwargs: cast(PersonalSequenceReadinessReceipt, object()),
    )
    with pytest.raises(IntegrityFailure, match="hold exit drain failed"):
        recovery_module._verify_closed_personal_sequence_allocation_readiness_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(target),
            reader_ok,
            expected_revision=_REVISION_0025,
            expected_target_role=_TARGET_ROLE,
            expected_maintenance_tail_seq=5,
        )

    @contextmanager
    def reader_leaks() -> Iterator[Any]:
        yield SimpleNamespace(closed=False)

    monkeypatch.setattr(recovery_module, "hold_closed_collection_snapshot", hold_ok)
    with pytest.raises(IntegrityFailure, match="connection stayed open"):
        recovery_module._verify_closed_personal_sequence_allocation_readiness_target(
            cast(Any, object()),
            cast(Any, object()),
            "d" * 64,
            _gate(target),
            reader_leaks,
            expected_revision=_REVISION_0025,
            expected_target_role=_TARGET_ROLE,
            expected_maintenance_tail_seq=5,
        )
