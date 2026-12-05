"""Render the T18 v2 release transport SQL as installation text only.

The rendered interface keeps the owner-only functions behind narrow
``SECURITY DEFINER`` wrappers. Each wrapper requires:

* the exact TEST database ``ai_investment_test`` on loopback ``127.0.0.1``
  port ``63371``;
* this backend's ``sslinfo`` functions to show TLS, a client certificate and a
  numeric client serial matching the pin supplied by the provisioner; and
* the unchanged inner owner-only function to pass its own checks.

The certificate pin is installation input rendered as a SQL literal. It is
never accepted from the wrapper caller and never logged here. The rendered
text grants no ownership, no role membership to the operator and no execute
privilege on the original inner functions. This module executes nothing,
opens no connection and changes no role.

The SSL extension reads only the calling backend. Its schema is accessible
to the NOLOGIN gate owner and administered by the provisioner.
"""

import re

GATE_OWNER = "t18p_gate_owner"
OPERATOR = "t18p_operator"
TEST_DATABASE = "ai_investment_test"
TEST_HOST = "127.0.0.1"
TEST_PORT = 63371

TLS_PIN_HELPER = "platform.maintenance_backend_tls_pin_v2"
ISSUE_TRANSPORT = "platform.maintenance_issue_release_transport_v2"
CONSUME_TRANSPORT = "platform.maintenance_consume_release_transport_v2"
READY_TRANSPORT = "platform.maintenance_record_ready_transport_v2"
READY_INNER = "platform.maintenance_record_ready_v2"
ISSUE_INNER = "platform.maintenance_issue_release_v2"
CONSUME_INNER = "platform.maintenance_consume_release_v2"
RECONCILE_TRANSPORT = "platform.maintenance_reconcile_session_transport_v2"
RECONCILE_INNER = "platform.maintenance_reconcile_session_v2"

_BODY_TAG = "$fn$"
_SERIAL = re.compile(r"[1-9][0-9]{0,127}")


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    return value


def _issuer_literal(issuer_dn: str) -> str:
    if not issuer_dn:
        raise ValueError("issuer_dn must not be empty")
    if issuer_dn != issuer_dn.strip():
        raise ValueError("issuer_dn must not have surrounding whitespace")
    if any(ord(character) < 0x20 or 0x7F <= ord(character) <= 0x9F for character in issuer_dn):
        raise ValueError("issuer_dn must not contain control characters")
    if "\\" in issuer_dn:
        raise ValueError("issuer_dn must not contain a backslash")
    if _BODY_TAG in issuer_dn:
        raise ValueError("issuer_dn must not contain the $fn$ body delimiter")
    return "'" + issuer_dn.replace("'", "''") + "'"


def _serial_literal(client_serial: str) -> str:
    if _SERIAL.fullmatch(client_serial) is None:
        raise ValueError("client_serial must be a positive decimal integer without leading zeros")
    return f"'{client_serial}'::numeric"


def render_tls_pin_helper_sql() -> str:
    """Render the owner-only TLS pin helper that READY and the wrappers call."""
    return f"""\
CREATE SCHEMA t18p_tls;
REVOKE ALL ON SCHEMA t18p_tls FROM PUBLIC, ts_test, t18p_session, t18p_observer, {OPERATOR};
CREATE EXTENSION sslinfo WITH SCHEMA t18p_tls;
GRANT USAGE ON SCHEMA t18p_tls TO {GATE_OWNER};

CREATE FUNCTION {TLS_PIN_HELPER}(
    expected_issuer_dn text, expected_client_serial numeric
) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
SET TimeZone = 'UTC' AS {_BODY_TAG}
    SELECT (
        expected_issuer_dn IS NOT NULL
        AND pg_catalog.length(expected_issuer_dn) > 0
        AND pg_catalog.btrim(expected_issuer_dn) = expected_issuer_dn
        AND expected_client_serial IS NOT NULL
        AND expected_client_serial > 0
        AND t18p_tls.ssl_is_used() IS TRUE
        AND t18p_tls.ssl_client_cert_present() IS TRUE
        AND t18p_tls.ssl_issuer_dn() = expected_issuer_dn
        AND t18p_tls.ssl_client_serial() = expected_client_serial
    ) IS TRUE;
{_BODY_TAG};

ALTER FUNCTION {TLS_PIN_HELPER}(text, numeric) OWNER TO {GATE_OWNER};
REVOKE ALL ON FUNCTION {TLS_PIN_HELPER}(text, numeric)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, {OPERATOR};
"""


_RELEASE_SIGNATURE = (
    "original_authorization text, original_verification text, verified_principal text"
)
_RELEASE_ARGUMENTS = "original_authorization, original_verification, verified_principal"
_READY_SIGNATURE = (
    "expected_incarnation uuid, expected_epoch bigint, expected_operation uuid,\n"
    "    original_verification text, verified_principal text"
)
_READY_ARGUMENTS = (
    "expected_incarnation, expected_epoch, expected_operation,\n"
    "        original_verification, verified_principal"
)


_RECONCILE_SIGNATURE = (
    "expected_incarnation uuid, expected_epoch bigint, expected_operation uuid, "
    "expected_nonce uuid,\n"
    "    original_reconciliation text, expected_evidence_sha256 text, verified_principal text"
)
_RECONCILE_ARGUMENTS = (
    "expected_incarnation, expected_epoch, expected_operation, expected_nonce,\n"
    "        original_reconciliation, expected_evidence_sha256, verified_principal"
)


def _render_wrapper(
    name: str,
    inner: str,
    issuer: str,
    serial: str,
    *,
    signature: str = _RELEASE_SIGNATURE,
    arguments: str = _RELEASE_ARGUMENTS,
) -> str:
    return f"""\
CREATE FUNCTION {name}(
    {signature}
) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
SET TimeZone = 'UTC' AS {_BODY_TAG}
BEGIN
    IF session_user <> '{OPERATOR}' OR current_user <> '{GATE_OWNER}'
       OR pg_catalog.current_database() <> '{TEST_DATABASE}'
       OR pg_catalog.host(pg_catalog.inet_server_addr()) IS DISTINCT FROM '{TEST_HOST}'
       OR pg_catalog.inet_server_port() IS DISTINCT FROM {TEST_PORT} THEN
        RAISE EXCEPTION 'exact dedicated TEST release transport required'
            USING ERRCODE = '42501';
    END IF;
    IF {TLS_PIN_HELPER}({issuer}, {serial}) IS NOT TRUE THEN
        RAISE EXCEPTION 'pinned release transport certificate required'
            USING ERRCODE = '42501';
    END IF;
    RETURN {inner}(
        {arguments}
    );
END;
{_BODY_TAG};
"""


def render_release_transport_sql(*, issuer_dn: str, client_serial: str) -> str:
    """Render one installation transaction body for the release transport.

    ``issuer_dn`` and ``client_serial`` are provisioning inputs, not caller
    inputs. Each wrapper accepts the same arguments as its owner-only function.
    """
    issuer = _issuer_literal(_require_text(issuer_dn, "issuer_dn"))
    serial = _serial_literal(_require_text(client_serial, "client_serial"))
    return "".join(
        (
            "-- T18 v2 release transport installation text, not a deployment.\n"
            "-- Install atomically after the original owner-only issue/consume\n"
            "-- READY and reconciliation functions. No role membership is granted.\n\n",
            render_tls_pin_helper_sql(),
            "\n",
            _render_wrapper(ISSUE_TRANSPORT, ISSUE_INNER, issuer, serial),
            "\n",
            _render_wrapper(CONSUME_TRANSPORT, CONSUME_INNER, issuer, serial),
            "\n",
            _render_wrapper(
                READY_TRANSPORT,
                READY_INNER,
                issuer,
                serial,
                signature=_READY_SIGNATURE,
                arguments=_READY_ARGUMENTS,
            ),
            "\n",
            _render_wrapper(
                RECONCILE_TRANSPORT,
                RECONCILE_INNER,
                issuer,
                serial,
                signature=_RECONCILE_SIGNATURE,
                arguments=_RECONCILE_ARGUMENTS,
            ),
            f"""
ALTER FUNCTION {ISSUE_TRANSPORT}(text, text, text) OWNER TO {GATE_OWNER};
ALTER FUNCTION {CONSUME_TRANSPORT}(text, text, text) OWNER TO {GATE_OWNER};
ALTER FUNCTION {READY_TRANSPORT}(uuid, bigint, uuid, text, text) OWNER TO {GATE_OWNER};
ALTER FUNCTION {RECONCILE_TRANSPORT}(uuid, bigint, uuid, uuid, text, text, text)
    OWNER TO {GATE_OWNER};

REVOKE ALL ON FUNCTION
    {ISSUE_TRANSPORT}(text, text, text),
    {CONSUME_TRANSPORT}(text, text, text),
    {READY_TRANSPORT}(uuid, bigint, uuid, text, text),
    {RECONCILE_TRANSPORT}(uuid, bigint, uuid, uuid, text, text, text)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, {OPERATOR};

-- The original inner functions stay owner-only and are never re-granted.
REVOKE ALL ON FUNCTION
    {ISSUE_INNER}(text, text, text),
    {CONSUME_INNER}(text, text, text),
    {READY_INNER}(uuid, bigint, uuid, text, text),
    {RECONCILE_INNER}(uuid, bigint, uuid, uuid, text, text, text)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, {OPERATOR};
""",
        )
    )
