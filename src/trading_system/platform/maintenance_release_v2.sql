-- Review candidate. Install only as one transaction after independent issuance,
-- actual principal/physical resource binding and guarded writer admission exist.
-- The owner-only entry has no enabled caller. No roles or history rows are changed.

ALTER TABLE platform.maintenance_events
    DROP CONSTRAINT maintenance_events_event_kind_check,
    ADD CHECK (event_kind IN (
        'INSTALL', 'STATE_TRANSITION', 'SESSION_BEGIN', 'SESSION_END',
        'SESSION_RECONCILED', 'REJECTION', 'RELEASE_AUTHORIZED'
    ));

CREATE FUNCTION platform.maintenance_require_release_owner_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
BEGIN
    IF TG_TABLE_NAME = 'maintenance_gate' THEN
        IF OLD.state <> NEW.state
           AND NEW.state IN ('READY_TO_RELEASE', 'OPEN')
           AND current_user <> 't18p_gate_owner' THEN
            RAISE EXCEPTION 'maintenance verification or release requires the controlled owner'
                USING ERRCODE = '42501';
        END IF;
    ELSIF NEW.event_kind = 'RELEASE_AUTHORIZED'
        OR (NEW.event_kind = 'STATE_TRANSITION' AND NEW.to_state = 'OPEN') THEN
        IF current_user <> 't18p_gate_owner' THEN
            RAISE EXCEPTION 'maintenance release history requires controlled release'
                USING ERRCODE = '42501';
        END IF;
        -- This trigger follows maintenance_hash_event. Use the actual clock
        -- after the gate lock and hash the final row without touching history.
        NEW.recorded_at := clock_timestamp();
        NEW.event_hash := encode(sha256(convert_to(
            (to_jsonb(NEW) - 'event_hash')::text, 'UTF8'
        )), 'hex');
    ELSIF NEW.event_kind = 'STATE_TRANSITION' AND NEW.to_state = 'READY_TO_RELEASE'
        AND current_user <> 't18p_gate_owner' THEN
        RAISE EXCEPTION 'maintenance verification history requires the controlled owner'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END;
$fn$;

CREATE TRIGGER maintenance_enforce_release_owner
    BEFORE UPDATE ON platform.maintenance_gate FOR EACH ROW
    EXECUTE FUNCTION platform.maintenance_require_release_owner_v2();
CREATE TRIGGER maintenance_release_record_authority
    BEFORE INSERT ON platform.maintenance_events FOR EACH ROW
    EXECUTE FUNCTION platform.maintenance_require_release_owner_v2();

-- Future owner-only caller must derive verified_principal from its trusted
-- Windows identity check, and verify physical identity, immutable originals,
-- drain/restore closure and writer admission before calling this function.
CREATE FUNCTION platform.maintenance_consume_release_v2(
    original_authorization text, verified_principal text
) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    gate platform.maintenance_gate%ROWTYPE;
    issuance platform.maintenance_events%ROWTYPE;
    document jsonb := original_authorization::jsonb;
    original_hash text := encode(sha256(convert_to(original_authorization, 'UTF8')), 'hex');
    authorization_key uuid := (document->>'authorization_id')::uuid;
    expires_at timestamptz := (document->>'expires_at')::timestamptz;
    used_at timestamptz;
    used_hash text;
    recorded_at timestamptz;
BEGIN
    IF session_user <> 't18p_operator' OR current_user <> 't18p_gate_owner'
       OR current_database() <> 'ai_investment_test'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' THEN
        RAISE EXCEPTION 'exact dedicated TEST release identity required' USING ERRCODE = '42501';
    END IF;
    SELECT * INTO STRICT gate FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE;
    IF EXISTS (
        SELECT 1 FROM platform.maintenance_events AS e
         WHERE e.resource_incarnation = gate.resource_incarnation
           AND e.authorization_id = authorization_key AND e.result = 'APPLIED'
    ) THEN
        RAISE EXCEPTION 'release authorization already consumed; read the original receipt'
            USING ERRCODE = '55000';
    END IF;
    SELECT * INTO issuance FROM platform.maintenance_events WHERE event_id = authorization_key;
    IF (
        gate.state = 'READY_TO_RELEASE'
        AND gate.runtime_session->>'state' IN ('NONE', 'CLEAN')
        AND (gate.runtime_session->>'outcome' IS DISTINCT FROM 'RECONCILED'
             OR gate.runtime_session->>'verification_hash' = gate.last_verified_hash)
        AND gate.database_identity->>'app_role' = 'ts_test'
        AND gate.database_identity->>'name' = current_database()
        AND gate.database_identity->>'oid' = (SELECT oid::text FROM pg_database
                                              WHERE datname = current_database())
        AND gate.cluster_identity->>'host' = '127.0.0.1'
        AND gate.cluster_identity->>'port' = inet_server_port()::text
        AND gate.cluster_identity->>'system_identifier' = (
            SELECT control.system_identifier::text FROM pg_control_system() AS control
        )
        AND document->>'contract' = 't18.personal-release-authorization@2'
        AND document->'resource' = jsonb_build_object(
            'environment', 'TEST', 'incarnation', gate.resource_incarnation,
            'database', gate.database_identity, 'cluster', gate.cluster_identity,
            'cas', gate.cas_root_identity
        )
        AND document->'ready_epoch' = to_jsonb(gate.epoch)
        AND document->>'operation_id' = gate.operation_id::text
        AND document->>'release_hash' = gate.to_release_hash
        AND document->>'verification_hash' = gate.last_verified_hash
        AND document->>'principal' = verified_principal
        AND issuance.event_kind = 'RELEASE_AUTHORIZED'
        AND issuance.result = 'APPLIED'
        AND issuance.authorization_id IS NULL
        AND issuance.from_state = 'READY_TO_RELEASE'
        AND issuance.to_state = 'READY_TO_RELEASE'
        AND issuance.expected_epoch = gate.epoch
        AND issuance.actual_epoch = gate.epoch
        AND issuance.resource_incarnation = gate.resource_incarnation
        AND issuance.operation_id = gate.operation_id
        AND issuance.release_hash = gate.to_release_hash
        AND issuance.evidence_sha256 = gate.last_verified_hash
        AND issuance.log_sha256 = original_hash
        AND issuance.actor = verified_principal
        AND isfinite(expires_at)
        AND (SELECT count(*) = 2 FROM pg_roles
              WHERE rolname IN ('ts_test', 't18p_session') AND rolcanlogin)
    ) IS NOT TRUE THEN
        RAISE EXCEPTION 'exact verified maintenance authorization required' USING ERRCODE = '55000';
    END IF;

    used_at := clock_timestamp();
    IF used_at < greatest(statement_timestamp(), issuance.recorded_at) OR used_at >= expires_at THEN
        RAISE EXCEPTION 'maintenance release authorization expired or clock regressed'
            USING ERRCODE = '55000';
    END IF;
    UPDATE platform.maintenance_gate
       SET state = 'OPEN', epoch = gate.epoch + 1,
           actor = verified_principal, reason = 'explicit release'
     WHERE gate_id = 1;
    INSERT INTO platform.maintenance_events (
        operation_id, authorization_id, gate_contract, event_kind, from_state, to_state,
        expected_epoch, actual_epoch, resource_incarnation, release_hash, evidence_sha256,
        log_sha256, result, actor, reason
    ) VALUES (
        gate.operation_id, authorization_key, gate.gate_contract, 'STATE_TRANSITION',
        'READY_TO_RELEASE', 'OPEN', gate.epoch, gate.epoch + 1, gate.resource_incarnation,
        gate.to_release_hash, gate.last_verified_hash, original_hash, 'APPLIED',
        verified_principal, 'explicit release'
    ) RETURNING event_hash, maintenance_events.recorded_at INTO used_hash, recorded_at;
    IF recorded_at < used_at OR recorded_at >= expires_at THEN
        RAISE EXCEPTION 'maintenance release authorization expired or clock regressed'
            USING ERRCODE = '55000';
    END IF;
    RETURN used_hash;
END;
$fn$;

ALTER FUNCTION platform.maintenance_require_release_owner_v2() OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_consume_release_v2(text, text) OWNER TO t18p_gate_owner;
REVOKE ALL ON FUNCTION platform.maintenance_require_release_owner_v2(),
    platform.maintenance_consume_release_v2(text, text)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;

-- Narrow read-only proof for the approved observer; consumption remains unavailable.
GRANT EXECUTE ON FUNCTION platform.maintenance_cluster_identity_v2() TO t18p_observer;
