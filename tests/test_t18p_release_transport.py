from typing import cast

import pytest

from trading_system.platform import maintenance_release_transport as transport

ISSUER = "CN=T18 Personal Test Client, O=TradingSystem"
SERIAL = "12345678901234567890"


def _render(*, issuer_dn: str = ISSUER, client_serial: str = SERIAL) -> str:
    return transport.render_release_transport_sql(issuer_dn=issuer_dn, client_serial=client_serial)


def test_grants_are_exact_and_never_reach_the_inner_functions() -> None:
    sql = _render()

    assert (
        f"""GRANT EXECUTE ON FUNCTION
    {transport.ISSUE_TRANSPORT}(text, text, text),
    {transport.CONSUME_TRANSPORT}(text, text, text),
    {transport.READY_TRANSPORT}(uuid, bigint, uuid, text, text)
    TO {transport.OPERATOR};"""
        in sql
    )
    assert sql.count("GRANT EXECUTE ON FUNCTION") == 1
    assert f"GRANT {transport.GATE_OWNER} TO" not in sql
    assert "SET ROLE" not in sql.upper()
    for inner in (transport.ISSUE_INNER, transport.CONSUME_INNER):
        assert f"GRANT EXECUTE ON FUNCTION\n    {inner}" not in sql
        assert f"GRANT EXECUTE ON FUNCTION {inner}" not in sql


def test_operator_cannot_execute_the_tls_helper() -> None:
    helper = transport.render_tls_pin_helper_sql()

    assert transport.ISSUE_TRANSPORT not in helper
    assert transport.CONSUME_TRANSPORT not in helper
    assert "GRANT EXECUTE" not in helper
    assert f"TO {transport.OPERATOR};" not in helper
    assert (
        f"""REVOKE ALL ON FUNCTION {transport.TLS_PIN_HELPER}(text, numeric)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, {transport.OPERATOR};"""
        in helper
    )


def test_sslinfo_is_private_to_the_gate_owner() -> None:
    sql = _render()

    assert "CREATE EXTENSION sslinfo WITH SCHEMA t18p_tls;" in sql
    assert "GRANT USAGE ON SCHEMA t18p_tls TO t18p_gate_owner;" in sql
    assert "GRANT USAGE ON SCHEMA t18p_tls TO t18p_operator;" not in sql
    assert "pg_read_all_stats" not in sql


def test_each_new_function_is_owned_and_revoked_explicitly() -> None:
    sql = _render()

    assert sql.count(f"OWNER TO {transport.GATE_OWNER}") == 4
    assert (
        f"""REVOKE ALL ON FUNCTION
    {transport.ISSUE_TRANSPORT}(text, text, text),
    {transport.CONSUME_TRANSPORT}(text, text, text),
    {transport.READY_TRANSPORT}(uuid, bigint, uuid, text, text)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, {transport.OPERATOR};"""
        in sql
    )
    assert (
        f"""REVOKE ALL ON FUNCTION
    {transport.ISSUE_INNER}(text, text, text),
    {transport.CONSUME_INNER}(text, text, text),
    {transport.READY_INNER}(uuid, bigint, uuid, text, text)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, {transport.OPERATOR};"""
        in sql
    )


def test_wrappers_require_the_exact_loopback_test_identity() -> None:
    sql = _render()

    assert sql.count("session_user <> 't18p_operator'") == 3
    assert sql.count("current_user <> 't18p_gate_owner'") == 3
    assert sql.count("pg_catalog.current_database() <> 'ai_investment_test'") == 3
    assert (
        sql.count("pg_catalog.host(pg_catalog.inet_server_addr()) IS DISTINCT FROM '127.0.0.1'")
        == 3
    )
    assert sql.count("pg_catalog.inet_server_port() IS DISTINCT FROM 63371") == 3


def test_helper_checks_this_backend_ssl_pin_and_fails_closed() -> None:
    helper = transport.render_tls_pin_helper_sql()
    sql = _render()

    assert "LANGUAGE sql STABLE SECURITY DEFINER" in helper
    assert "t18p_tls.ssl_is_used() IS TRUE" in helper
    assert "t18p_tls.ssl_client_cert_present() IS TRUE" in helper
    assert "t18p_tls.ssl_issuer_dn() = expected_issuer_dn" in helper
    assert "t18p_tls.ssl_client_serial() = expected_client_serial" in helper
    assert sql.count(f"IF {transport.TLS_PIN_HELPER}(") == 3
    assert sql.count(") IS NOT TRUE THEN") == 3
    assert sql.count("ERRCODE = '42501'") == 6


def test_pin_is_baked_in_and_never_a_wrapper_argument() -> None:
    issuer = "CN=O'Brien, O=Example"
    serial = "987654321"
    sql = _render(issuer_dn=issuer, client_serial=serial)

    assert sql.count("'CN=O''Brien, O=Example'") == 3
    assert "'CN=O'Brien, O=Example'" not in sql
    assert sql.count("'987654321'::numeric") == 3
    for name in (transport.ISSUE_TRANSPORT, transport.CONSUME_TRANSPORT):
        signature = sql.split(f"CREATE FUNCTION {name}(", 1)[1].split(") RETURNS text", 1)[0]
        assert signature.strip() == (
            "original_authorization text, original_verification text, verified_principal text"
        )


def test_wrappers_delegate_to_the_unchanged_inner_functions() -> None:
    sql = _render()

    for inner in (transport.ISSUE_INNER, transport.CONSUME_INNER):
        assert (
            f"""RETURN {inner}(
        original_authorization, original_verification, verified_principal
    );"""
            in sql
        )
    assert sql.count("original_authorization, original_verification, verified_principal") == 2


def test_ready_uses_the_same_pin_and_passes_the_exact_gate_identity() -> None:
    sql = _render()
    ready = sql.split(f"CREATE FUNCTION {transport.READY_TRANSPORT}(", 1)[1]

    assert "expected_incarnation uuid, expected_epoch bigint, expected_operation uuid" in ready
    assert f"IF {transport.TLS_PIN_HELPER}('{ISSUER}', '{SERIAL}'::numeric)" in ready
    assert f"RETURN {transport.READY_INNER}(" in ready
    assert "expected_incarnation, expected_epoch, expected_operation" in ready


def test_quotes_and_semicolons_stay_inside_the_literal() -> None:
    payload = "CN=x'; DROP TABLE platform.maintenance_gate; --"

    sql = _render(issuer_dn=payload)

    assert sql.count("'CN=x''; DROP TABLE platform.maintenance_gate; --'") == 3


def test_open_ssl_style_pin_is_accepted() -> None:
    issuer = "/CN=TradingSystem isolated T18 TEST CA"

    sql = _render(issuer_dn=issuer, client_serial="4099")

    assert sql.count(f"'{issuer}'") == 3
    assert sql.count("'4099'::numeric") == 3


@pytest.mark.parametrize(
    "issuer_dn",
    [
        "",
        "   ",
        " CN=x",
        "CN=x ",
        "CN=x\ny",
        "CN=x\ty",
        "CN=x\x00y",
        "CN=x\\y",
        "CN=x$fn$y",
        "CN=x\x7fy",
    ],
)
def test_malformed_issuer_is_rejected(issuer_dn: str) -> None:
    with pytest.raises(ValueError):
        _render(issuer_dn=issuer_dn)


@pytest.mark.parametrize(
    "client_serial",
    ["", " ", "0", "00", "01", "-1", "+1", "1.0", "1e3", "0x10", "1 2", "1;2", "1'2", "佟佗伲"],
)
def test_malformed_serial_is_rejected(client_serial: str) -> None:
    with pytest.raises(ValueError):
        _render(client_serial=client_serial)


@pytest.mark.parametrize("value", [None, 1, b"123", ["CN=x"]])
def test_non_text_pin_is_rejected(value: object) -> None:
    bad = cast(str, value)

    with pytest.raises(ValueError):
        _render(issuer_dn=bad)
    with pytest.raises(ValueError):
        _render(client_serial=bad)


def test_full_render_contains_the_helper_verbatim() -> None:
    assert transport.render_tls_pin_helper_sql() in _render()
