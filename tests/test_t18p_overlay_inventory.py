"""Offline focused tests for the opt-in T18 v2 ``t18p_tls`` sslinfo inventory."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import pytest

from trading_system.platform import recovery
from trading_system.platform.maintenance_release_transport import GATE_OWNER
from trading_system.platform.recovery_contracts import (
    ADMIN_ROLE,
    EXPECTED_ROLE,
    ContractError,
    IntegrityFailure,
)

TLS = recovery.T18P_TLS_SCHEMA


class _Cursor:
    def __init__(self, columns: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
        self.description = tuple(SimpleNamespace(name=name) for name in columns)
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _Connection:
    def __init__(self, routes: list[tuple[str, tuple[str, ...], list[tuple[Any, ...]]]]) -> None:
        self._routes = routes
        self.queries: list[str] = []

    def execute(self, query: object) -> _Cursor:
        text = " ".join(str(query).split())
        self.queries.append(text)
        for predicate, columns, rows in self._routes:
            if predicate in text:
                return _Cursor(columns, rows)
        raise AssertionError(f"unexpected SQL: {text}")


@dataclass
class _Catalog:
    user_schemas: tuple[str, ...] = ("platform", "public")
    public_objects: tuple[str, ...] = ("alembic_version",)
    schema_rows: list[tuple[Any, ...]] = field(
        default_factory=lambda: [
            ("platform", ADMIN_ROLE, None),
            ("public", ADMIN_ROLE, None),
        ]
    )
    relations: list[tuple[Any, ...]] = field(default_factory=list)
    columns: list[tuple[Any, ...]] = field(default_factory=list)
    constraints: list[tuple[Any, ...]] = field(default_factory=list)
    indexes: list[tuple[Any, ...]] = field(default_factory=list)
    triggers: list[tuple[Any, ...]] = field(default_factory=list)
    routines: list[tuple[Any, ...]] = field(default_factory=list)
    views: list[tuple[Any, ...]] = field(default_factory=list)
    types: list[tuple[Any, ...]] = field(default_factory=list)
    tls_schema: list[tuple[Any, ...]] = field(default_factory=list)
    tls_schema_acl: list[tuple[Any, ...]] = field(default_factory=list)
    tls_effective_access: list[tuple[Any, ...]] = field(default_factory=list)
    tls_extension: list[tuple[Any, ...]] = field(default_factory=list)
    tls_members: list[tuple[Any, ...]] = field(default_factory=list)
    tls_routines: list[tuple[Any, ...]] = field(default_factory=list)
    tls_routine_acl: list[tuple[Any, ...]] = field(default_factory=list)
    tls_others: list[tuple[Any, ...]] = field(default_factory=list)
    sequence_classes: list[tuple[Any, ...]] = field(default_factory=list)
    sequence_definitions: list[tuple[Any, ...]] = field(default_factory=list)
    sequence_dependencies: list[tuple[Any, ...]] = field(default_factory=list)


def _routes(catalog: _Catalog) -> list[tuple[str, tuple[str, ...], list[tuple[Any, ...]]]]:
    return [
        (
            "SELECT nspname FROM pg_namespace",
            ("nspname",),
            [(name,) for name in catalog.user_schemas],
        ),
        (
            "n.nspname='public' AND c.relkind IN",
            ("relname",),
            [(name,) for name in catalog.public_objects],
        ),
        ("n.nspacl::text AS acl", ("schema", "owner", "acl"), catalog.schema_rows),
        (
            "AS schema, c.relname AS name, c.relkind AS kind",
            ("schema", "name", "kind", "owner", "acl", "persistence"),
            catalog.relations,
        ),
        (
            "a.attnum AS ordinal",
            (
                "schema",
                "relation",
                "ordinal",
                "name",
                "data_type",
                "not_null",
                "default_expression",
                "identity",
                "generated",
                "collation",
            ),
            catalog.columns,
        ),
        (
            "con.conname AS name",
            (
                "schema",
                "relation",
                "name",
                "kind",
                "definition",
                "deferrable",
                "deferred",
                "validated",
            ),
            catalog.constraints,
        ),
        (
            "pg_get_indexdef(x.indexrelid",
            ("schema", "relation", "name", "definition", "is_unique", "is_primary", "is_valid"),
            catalog.indexes,
        ),
        (
            "t.tgname AS name",
            ("schema", "relation", "name", "definition", "enabled"),
            catalog.triggers,
        ),
        (
            "pg_get_functiondef(p.oid) AS definition",
            (
                "schema",
                "name",
                "arguments",
                "definition",
                "language",
                "security_definer",
                "owner",
                "acl",
            ),
            catalog.routines,
        ),
        (
            "pg_get_viewdef(c.oid, true) AS definition",
            ("schema", "name", "definition"),
            catalog.views,
        ),
        (
            "t.typtype AS kind",
            (
                "schema",
                "name",
                "kind",
                "category",
                "relation_schema",
                "relation_name",
                "relation_kind",
                "owner",
                "acl",
            ),
            catalog.types,
        ),
        (
            "s.seqrelid IS NOT NULL AS has_sequence_definition",
            ("schema", "name", "has_sequence_definition"),
            catalog.sequence_classes,
        ),
        (
            "format_type(s.seqtypid, NULL) AS data_type",
            (
                "schema",
                "name",
                "data_type",
                "start_value",
                "increment_by",
                "min_value",
                "max_value",
                "cache_size",
                "cycle",
            ),
            catalog.sequence_definitions,
        ),
        (
            "d.deptype IN ('a','i')",
            (
                "schema",
                "name",
                "owned_by_schema",
                "owned_by_relation",
                "owned_by_column",
                "owned_by_column_ordinal",
                "ownership_dependency_type",
                "reference_subid",
                "owning_relation_kind",
                "owning_column_dropped",
            ),
            catalog.sequence_dependencies,
        ),
        ("n.oid::bigint AS oid", ("oid", "owner"), catalog.tls_schema),
        (
            "aclexplode(coalesce(n.nspacl",
            ("grantee", "privilege", "grantable"),
            catalog.tls_schema_acl,
        ),
        ("SELECT gate.rolcanlogin", ("rolcanlogin", "restricted"), catalog.tls_effective_access),
        (
            "SELECT e.extversion AS version",
            ("version", "owner", "schema"),
            catalog.tls_extension,
        ),
        (
            "d.classid::regclass::text AS class_name",
            (
                "class_name",
                "name",
                "arguments",
                "schema",
                "owner",
                "language",
                "security_definer",
                "module",
                "symbol",
                "result",
                "approved_execution",
            ),
            catalog.tls_members,
        ),
        (
            "aclexplode(coalesce(p.proacl",
            ("name", "arguments", "grantee", "privilege", "grantable"),
            catalog.tls_routine_acl,
        ),
        (
            "AS arguments FROM pg_proc p JOIN pg_namespace n",
            ("name", "arguments"),
            catalog.tls_routines,
        ),
        ("d.classid::regclass::text AS kind", ("kind", "oid"), catalog.tls_others),
    ]


def _installed_catalog() -> _Catalog:
    signatures = [
        ("ssl_cipher", "", "text"),
        ("ssl_client_cert_present", "", "boolean"),
        ("ssl_client_dn", "", "text"),
        ("ssl_client_dn_field", "text", "text"),
        ("ssl_client_serial", "", "numeric"),
        (
            "ssl_extension_info",
            "OUT name text, OUT value text, OUT critical boolean",
            "SETOF record",
        ),
        ("ssl_is_used", "", "boolean"),
        ("ssl_issuer_dn", "", "text"),
        ("ssl_issuer_field", "text", "text"),
        ("ssl_version", "", "text"),
    ]
    routines = [(name, arguments) for name, arguments, _ in signatures]
    return _Catalog(
        user_schemas=("platform", "public", TLS),
        schema_rows=[
            ("platform", ADMIN_ROLE, None),
            ("public", ADMIN_ROLE, None),
            (
                TLS,
                ADMIN_ROLE,
                "{ts_bootstrap_admin=UC/ts_bootstrap_admin,t18p_gate_owner=U/ts_bootstrap_admin}",
            ),
        ],
        routines=[
            (
                TLS,
                name,
                arguments,
                f"CREATE FUNCTION {name}({arguments}) ...",
                "c",
                False,
                ADMIN_ROLE,
                None,
            )
            for name, arguments in routines
        ],
        tls_schema=[(42, ADMIN_ROLE)],
        tls_schema_acl=[
            (ADMIN_ROLE, "CREATE", False),
            (ADMIN_ROLE, "USAGE", False),
            (GATE_OWNER, "USAGE", False),
        ],
        tls_effective_access=[(False, True)],
        tls_extension=[("1.2", ADMIN_ROLE, TLS)],
        tls_members=[
            (
                "pg_proc",
                name,
                arguments,
                TLS,
                ADMIN_ROLE,
                "c",
                False,
                "$libdir/sslinfo",
                name,
                result,
                True,
            )
            for name, arguments, result in signatures
        ],
        tls_routines=[(name, arguments) for name, arguments in routines],
        tls_routine_acl=[
            (name, arguments, ADMIN_ROLE, "EXECUTE", False) for name, arguments in routines
        ]
        + [(name, arguments, "PUBLIC", "EXECUTE", False) for name, arguments in routines],
    )


def test_default_inventory_rejects_installed_tls_schema() -> None:
    connection = _Connection(_routes(_installed_catalog()))

    with pytest.raises(ContractError, match="unknown user schema"):
        recovery.schema_inventory(connection)

    assert not any("FROM pg_extension" in query for query in connection.queries)


def test_default_inventory_keeps_the_closed_original_shape() -> None:
    connection = _Connection(_routes(_Catalog()))

    assert recovery.schema_inventory(connection) == {
        "schemas": [
            {"schema": "platform", "owner": ADMIN_ROLE, "acl": None},
            {"schema": "public", "owner": ADMIN_ROLE, "acl": None},
        ],
        "relations": [],
        "columns": [],
        "constraints": [],
        "indexes": [],
        "triggers": [],
        "routines": [],
        "views": [],
        "types": [],
    }


def test_opt_in_accepts_the_exact_installed_sslinfo_overlay() -> None:
    connection = _Connection(_routes(_installed_catalog()))

    result = recovery.schema_inventory(connection, t18p_tls_overlay=True)

    assert [row["schema"] for row in result["schemas"]] == ["platform", "public", TLS]
    assert result["extensions"] == [
        {"name": "sslinfo", "version": "1.2", "owner": ADMIN_ROLE, "schema": TLS}
    ]
    assert {(row["name"], row["arguments"]) for row in result["routines"]} == (
        {(name, args) for name, args in _installed_catalog().tls_routines}
    )
    assert result["relations"] == []
    assert result["types"] == []
    assert any("FROM pg_extension" in query for query in connection.queries)


def test_opt_in_still_rejects_an_unrelated_unknown_schema() -> None:
    catalog = replace(_installed_catalog(), user_schemas=("platform", "public", "stray"))
    connection = _Connection(_routes(catalog))

    with pytest.raises(ContractError, match="unknown user schema"):
        recovery.schema_inventory(connection, t18p_tls_overlay=True)


def _schema_owner(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_schema=[(42, EXPECTED_ROLE)])


def _schema_missing(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_schema=[])


def _schema_acl_extra(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        tls_schema_acl=[*catalog.tls_schema_acl, ("t18p_operator", "USAGE", False)],
    )


def _schema_acl_missing(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        tls_schema_acl=[row for row in catalog.tls_schema_acl if row[0] != GATE_OWNER],
    )


def _inherited_schema_access(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_effective_access=[(False, False)])


def _gate_owner_login(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_effective_access=[(True, True)])


def _extension_missing(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_extension=[])


def _extension_namespace(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        tls_extension=[(recovery.T18P_TLS_EXTENSION_VERSION, ADMIN_ROLE, "public")],
    )


def _extension_owner(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        tls_extension=[(recovery.T18P_TLS_EXTENSION_VERSION, EXPECTED_ROLE, TLS)],
    )


def _extension_version(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_extension=[("1.3", ADMIN_ROLE, TLS)])


def _member_extra(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        tls_members=[
            *catalog.tls_members,
            (
                "pg_proc",
                "ssl_extra",
                "",
                TLS,
                ADMIN_ROLE,
                "c",
                False,
                "$libdir/sslinfo",
                "ssl_extra",
                "text",
                True,
            ),
        ],
    )


def _member_not_routine(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        tls_members=[("pg_class", None, None, TLS, ADMIN_ROLE, None, None, None, None, None, None)],
    )


def _member_schema(catalog: _Catalog) -> _Catalog:
    members = list(catalog.tls_members)
    members[0] = (*members[0][:3], "public", *members[0][4:])
    return replace(catalog, tls_members=members)


def _member_owner(catalog: _Catalog) -> _Catalog:
    members = list(catalog.tls_members)
    members[0] = (*members[0][:4], EXPECTED_ROLE, *members[0][5:])
    return replace(catalog, tls_members=members)


def _member_language(catalog: _Catalog) -> _Catalog:
    members = list(catalog.tls_members)
    members[0] = (*members[0][:5], "sql", *members[0][6:])
    return replace(catalog, tls_members=members)


def _member_security_definer(catalog: _Catalog) -> _Catalog:
    members = list(catalog.tls_members)
    members[0] = (*members[0][:6], True, *members[0][7:])
    return replace(catalog, tls_members=members)


def _member_module(catalog: _Catalog) -> _Catalog:
    members = list(catalog.tls_members)
    members[0] = (*members[0][:7], "$libdir/other", *members[0][8:])
    return replace(catalog, tls_members=members)


def _member_symbol(catalog: _Catalog) -> _Catalog:
    members = list(catalog.tls_members)
    members[0] = (*members[0][:8], "other_symbol", *members[0][9:])
    return replace(catalog, tls_members=members)


def _member_execution_drift(catalog: _Catalog) -> _Catalog:
    members = list(catalog.tls_members)
    members[0] = (*members[0][:-1], False)
    return replace(catalog, tls_members=members)


def _member_result_drift(catalog: _Catalog) -> _Catalog:
    members = list(catalog.tls_members)
    members[0] = (*members[0][:-2], "bytea", members[0][-1])
    return replace(catalog, tls_members=members)


def _routine_extra(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_routines=[*catalog.tls_routines, ("ssl_extra", "")])


def _routine_acl_extra(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        tls_routine_acl=[
            *catalog.tls_routine_acl,
            ("ssl_is_used", "", "t18p_operator", "EXECUTE", False),
        ],
    )


def _unknown_relation(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_others=[("relation", "stray")])


def _unknown_type(catalog: _Catalog) -> _Catalog:
    return replace(catalog, tls_others=[("type", "stray")])


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_schema_owner, "schema owner"),
        (_schema_missing, "missing or duplicated"),
        (_schema_acl_extra, "schema ACL"),
        (_schema_acl_missing, "schema ACL"),
        (_inherited_schema_access, "effective access"),
        (_gate_owner_login, "effective access"),
        (_extension_missing, "extension is missing"),
        (_extension_namespace, "not installed in t18p_tls"),
        (_extension_owner, "extension owner"),
        (_extension_version, "approved version"),
        (_member_extra, "members are not the approved natives"),
        (_member_not_routine, "non-routine member"),
        (_member_schema, "outside t18p_tls"),
        (_member_owner, "member owner"),
        (_member_language, "not a native C routine"),
        (_member_security_definer, "not a native C routine"),
        (_member_module, "native module"),
        (_member_symbol, "symbol is not native"),
        (_member_execution_drift, "execution attributes"),
        (_member_result_drift, "execution attributes"),
        (_routine_extra, "unknown routine"),
        (_routine_acl_extra, "routine ACL"),
        (_unknown_relation, "unknown object"),
        (_unknown_type, "unknown object"),
    ],
)
def test_opt_in_rejects_any_deviation(mutate: Any, message: str) -> None:
    connection = _Connection(_routes(mutate(_installed_catalog())))

    with pytest.raises(ContractError, match=message):
        recovery.schema_inventory(connection, t18p_tls_overlay=True)


def _sequence_catalog() -> _Catalog:
    return _Catalog(
        sequence_classes=[
            ("workflow", "attempts_sequence", True),
            ("workflow", "runs_identity", True),
            ("workflow", "runs_sequence", True),
        ],
        sequence_definitions=[
            (
                "workflow",
                "attempts_sequence",
                "bigint",
                1,
                1,
                1,
                9223372036854775807,
                1,
                False,
            ),
            (
                "workflow",
                "runs_identity",
                "bigint",
                1,
                1,
                1,
                9223372036854775807,
                1,
                False,
            ),
            (
                "workflow",
                "runs_sequence",
                "bigint",
                1,
                1,
                1,
                9223372036854775807,
                1,
                False,
            ),
        ],
        sequence_dependencies=[
            (
                "workflow",
                "attempts_sequence",
                "workflow",
                "runs",
                "attempt_no",
                2,
                "a",
                2,
                "r",
                False,
            ),
            ("workflow", "runs_identity", "workflow", "runs", "id", 1, "i", 1, "r", False),
        ],
    )


def test_sequence_definitions_are_opt_in_only() -> None:
    connection = _Connection(_routes(_sequence_catalog()))

    result = recovery.schema_inventory(connection)

    assert "sequence_definitions" not in result
    assert not any("pg_sequence" in query for query in connection.queries)


def test_sequence_definitions_collect_parameters_and_ownership() -> None:
    connection = _Connection(_routes(_sequence_catalog()))

    result = recovery.schema_inventory(connection, include_sequence_definitions=True)

    assert result["sequence_definitions"] == [
        {
            "schema": "workflow",
            "name": "attempts_sequence",
            "data_type": "bigint",
            "start_value": 1,
            "increment_by": 1,
            "min_value": 1,
            "max_value": 9223372036854775807,
            "cache_size": 1,
            "cycle": False,
            "owned_by_schema": "workflow",
            "owned_by_relation": "runs",
            "owned_by_column": "attempt_no",
            "owned_by_column_ordinal": 2,
            "ownership_dependency_type": "a",
        },
        {
            "schema": "workflow",
            "name": "runs_identity",
            "data_type": "bigint",
            "start_value": 1,
            "increment_by": 1,
            "min_value": 1,
            "max_value": 9223372036854775807,
            "cache_size": 1,
            "cycle": False,
            "owned_by_schema": "workflow",
            "owned_by_relation": "runs",
            "owned_by_column": "id",
            "owned_by_column_ordinal": 1,
            "ownership_dependency_type": "i",
        },
        {
            "schema": "workflow",
            "name": "runs_sequence",
            "data_type": "bigint",
            "start_value": 1,
            "increment_by": 1,
            "min_value": 1,
            "max_value": 9223372036854775807,
            "cache_size": 1,
            "cycle": False,
            "owned_by_schema": None,
            "owned_by_relation": None,
            "owned_by_column": None,
            "owned_by_column_ordinal": None,
            "ownership_dependency_type": None,
        },
    ]
    sequence_queries = [
        query
        for query in connection.queries
        if "pg_sequence" in query or "d.deptype IN ('a','i')" in query
    ]
    assert len(sequence_queries) == 3
    assert all(" LIKE " not in query for query in sequence_queries)
    assert all(
        "pg_catalog.starts_with(n.nspname::text, 'pg_toast')" in query for query in sequence_queries
    )


def _class_without_sequence_row(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        sequence_classes=[("workflow", "runs_sequence", False)],
        sequence_definitions=[],
        sequence_dependencies=[],
    )


def _sequence_row_without_class(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        sequence_classes=[],
        sequence_definitions=[("workflow", "runs_sequence", "bigint", 1, 1, 1, 10, 1, False)],
        sequence_dependencies=[],
    )


def _duplicate_sequence_identity(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        sequence_classes=[*catalog.sequence_classes, ("workflow", "runs_sequence", True)],
    )


def _duplicate_ownership(catalog: _Catalog) -> _Catalog:
    return replace(
        catalog,
        sequence_dependencies=[
            *catalog.sequence_dependencies,
            ("workflow", "runs_identity", "workflow", "runs", "id", 1, "a", 1, "r", False),
        ],
    )


def _ownership_without_column(catalog: _Catalog) -> _Catalog:
    dependencies = list(catalog.sequence_dependencies)
    dependencies[0] = (
        *dependencies[0][:5],
        None,
        dependencies[0][6],
        0,
        dependencies[0][8],
        dependencies[0][9],
    )
    return replace(catalog, sequence_dependencies=dependencies)


def _ownership_on_view(catalog: _Catalog) -> _Catalog:
    dependencies = list(catalog.sequence_dependencies)
    dependencies[0] = (*dependencies[0][:8], "v", dependencies[0][9])
    return replace(catalog, sequence_dependencies=dependencies)


def _ownership_on_dropped_column(catalog: _Catalog) -> _Catalog:
    dependencies = list(catalog.sequence_dependencies)
    dependencies[0] = (*dependencies[0][:9], True)
    return replace(catalog, sequence_dependencies=dependencies)


def _ownership_column_missing(catalog: _Catalog) -> _Catalog:
    dependencies = list(catalog.sequence_dependencies)
    dependencies[0] = (*dependencies[0][:4], None, *dependencies[0][5:])
    return replace(catalog, sequence_dependencies=dependencies)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_class_without_sequence_row, "pg_class sequences and pg_sequence definitions disagree"),
        (_sequence_row_without_class, "pg_class sequences and pg_sequence definitions disagree"),
        (_duplicate_sequence_identity, "duplicate identities"),
        (_duplicate_ownership, "multiple ownership dependencies"),
        (_ownership_without_column, "does not reference a column"),
        (_ownership_on_view, "does not reference a table"),
        (_ownership_on_dropped_column, "missing or dropped"),
        (_ownership_column_missing, "missing or dropped"),
    ],
)
def test_sequence_definitions_fail_closed(mutate: Any, message: str) -> None:
    connection = _Connection(_routes(mutate(_sequence_catalog())))

    with pytest.raises(IntegrityFailure, match=message):
        recovery.schema_inventory(connection, include_sequence_definitions=True)
