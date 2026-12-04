-- Internal READY transition for the certificate-bound controller. The controller
-- authenticates the original and actual Windows identity under the same barriers.
CREATE FUNCTION platform.maintenance_record_ready_v2(
    expected_incarnation uuid, expected_epoch bigint, expected_operation uuid,
    original_verification text, verified_principal text
) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    gate platform.maintenance_gate%ROWTYPE;
    document jsonb;
    evidence_hash text;
    ready_hash text;
BEGIN
    IF session_user <> 't18p_operator' OR current_user <> 't18p_gate_owner'
       OR current_database() <> 'ai_investment_test'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' THEN
        RAISE EXCEPTION 'exact dedicated TEST verification identity required' USING ERRCODE = '42501';
    END IF;
    document := original_verification::jsonb;
    SELECT * INTO STRICT gate FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE;
    IF (
        gate.state = 'VERIFYING'
        AND gate.resource_incarnation = expected_incarnation
        AND gate.epoch = expected_epoch
        AND gate.operation_id = expected_operation
        AND gate.runtime_session->>'state' IN ('NONE', 'CLEAN')
        AND platform.maintenance_reconciled_original_matches_v2(gate, document)
        AND verified_principal ~ '^S-1-([0-9]+-)+[0-9]+$'
        AND document->>'contract' = 't18.personal-independent-release-verification@2'
        AND document->>'gate_contract' = gate.gate_contract
        AND document->>'operation_id' = gate.operation_id::text
        AND document->>'release_hash' = gate.to_release_hash
        AND document->'resource' = jsonb_build_object(
            'environment', 'TEST', 'incarnation', gate.resource_incarnation,
            'database', gate.database_identity, 'cluster', gate.cluster_identity,
            'cas', gate.cas_root_identity
        )
        AND isfinite((document->>'verified_at')::timestamptz)
        AND (document->>'verified_at')::timestamptz <= statement_timestamp()
        AND platform.maintenance_release_holds_database_barrier_v2(gate.resource_incarnation)
        AND gate.cluster_identity->>'host' = '127.0.0.1'
        AND gate.cluster_identity->>'port' = inet_server_port()::text
        AND gate.cluster_identity->>'system_identifier' = (
            SELECT control.system_identifier::text FROM pg_control_system() AS control
        )
        AND gate.database_identity->>'app_role' = 'ts_test'
        AND gate.database_identity->>'name' = current_database()
        AND gate.database_identity->>'oid' = (SELECT oid::text FROM pg_database
                                              WHERE datname = current_database())
        AND (SELECT count(*) = 2 FROM pg_roles
              WHERE rolname IN ('ts_test', 't18p_session') AND NOT rolcanlogin)
        AND NOT EXISTS (
            SELECT 1 FROM pg_stat_activity
            WHERE datname = current_database() AND pid <> pg_backend_pid()
        )
        AND NOT EXISTS (
            SELECT 1 FROM pg_prepared_xacts WHERE database = current_database()
        )
    ) IS NOT TRUE THEN
        RAISE EXCEPTION 'exact drained VERIFYING gate required' USING ERRCODE = '55000';
    END IF;
    evidence_hash := encode(sha256(convert_to(original_verification, 'UTF8')), 'hex');
    UPDATE platform.maintenance_gate
       SET state = 'READY_TO_RELEASE', epoch = gate.epoch + 1,
           last_verified_hash = evidence_hash,
           actor = verified_principal, reason = 'independent verification'
     WHERE gate_id = 1
     RETURNING * INTO STRICT gate;
    INSERT INTO platform.maintenance_events (
        operation_id, gate_contract, event_kind, from_state, to_state,
        expected_epoch, actual_epoch, resource_incarnation, release_hash, evidence_sha256,
        result, actor, reason
    ) VALUES (
        gate.operation_id, gate.gate_contract, 'STATE_TRANSITION', 'VERIFYING', gate.state,
        expected_epoch, gate.epoch, gate.resource_incarnation, gate.to_release_hash, evidence_hash,
        'APPLIED', verified_principal, 'independent verification'
    ) RETURNING event_hash INTO ready_hash;
    IF NOT platform.maintenance_verify_ready_original_v2(gate, original_verification) THEN
        RAISE EXCEPTION 'independent verification does not match READY' USING ERRCODE = '55000';
    END IF;
    RETURN ready_hash;
END;
$fn$;

ALTER FUNCTION platform.maintenance_record_ready_v2(uuid, bigint, uuid, text, text)
    OWNER TO t18p_gate_owner;
REVOKE ALL ON FUNCTION platform.maintenance_record_ready_v2(uuid, bigint, uuid, text, text)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;
