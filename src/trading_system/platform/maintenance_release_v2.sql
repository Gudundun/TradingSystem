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
    ELSIF NEW.event_kind IN ('SESSION_BEGIN', 'SESSION_END', 'SESSION_RECONCILED') THEN
        IF current_user <> 't18p_gate_owner' THEN
            RAISE EXCEPTION 'maintenance session events require the controlled owner'
                USING ERRCODE = '42501';
        END IF;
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

CREATE FUNCTION platform.maintenance_reconciled_original_matches_v2(
    gate platform.maintenance_gate, document jsonb
) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
    SELECT CASE
        WHEN (gate).runtime_session->>'outcome' IS DISTINCT FROM 'RECONCILED'
            THEN NOT (document ? 'reconciled_session')
        ELSE (
            document->'reconciled_session'->>'session_nonce' = (gate).runtime_session->>'nonce'
            AND document->'reconciled_session'->>'verification_hash'
                = (gate).runtime_session->>'verification_hash'
            AND (
                SELECT count(*) = 1 AND bool_and(
                    e.event_hash = document->'reconciled_session'->>'event_hash'
                    AND e.evidence_sha256 = (gate).runtime_session->>'verification_hash'
                    AND e.root_process_identity = (gate).runtime_session->'root_process_identity'
                    AND e.backend_identity = (gate).runtime_session->'backend_identity'
                    AND e.session_start_epoch::text = (gate).runtime_session->>'start_epoch'
                    AND e.from_state = 'CLOSED' AND e.to_state = 'CLOSED'
                    AND e.expected_epoch = e.actual_epoch
                    AND e.actual_epoch < (gate).epoch
                    AND e.recorded_at <= (document->>'verified_at')::timestamptz
                ) IS TRUE
                FROM platform.maintenance_events AS e
                WHERE e.gate_contract = (gate).gate_contract
                  AND e.resource_incarnation = (gate).resource_incarnation
                  AND e.session_nonce::text = (gate).runtime_session->>'nonce'
                  AND e.event_kind = 'SESSION_RECONCILED' AND e.result = 'APPLIED'
            )
        ) IS TRUE
    END;
$fn$;

-- The outer controller owns the lifecycle, DB and CAS barriers. This SQL is
-- intentionally invoker-only and provides no proof about Windows or live CAS.
CREATE FUNCTION platform.maintenance_verify_ready_original_v2(
    gate platform.maintenance_gate, original_verification text
) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
    SELECT (
        (gate).state = 'READY_TO_RELEASE'
        AND (gate).runtime_session->>'state' IN ('NONE', 'CLEAN')
        AND platform.maintenance_reconciled_original_matches_v2(gate, original_verification::jsonb)
        AND (gate).last_verified_hash = encode(
            sha256(convert_to(original_verification, 'UTF8')), 'hex'
        )
        AND original_verification::jsonb->>'contract'
            = 't18.personal-independent-release-verification@2'
        AND original_verification::jsonb->>'gate_contract' = (gate).gate_contract
        AND original_verification::jsonb->>'operation_id' = (gate).operation_id::text
        AND original_verification::jsonb->>'release_hash' = (gate).to_release_hash
        AND original_verification::jsonb->'resource' = jsonb_build_object(
            'environment', 'TEST', 'incarnation', (gate).resource_incarnation,
            'database', (gate).database_identity, 'cluster', (gate).cluster_identity,
            'cas', (gate).cas_root_identity
        )
        AND EXISTS (
            SELECT 1 FROM platform.maintenance_events AS e
            WHERE e.gate_contract = (gate).gate_contract
              AND e.resource_incarnation = (gate).resource_incarnation
              AND e.operation_id = (gate).operation_id
              AND e.event_kind = 'STATE_TRANSITION' AND e.result = 'APPLIED'
              AND e.from_state = 'VERIFYING' AND e.to_state = (gate).state
              AND e.expected_epoch = (gate).epoch - 1 AND e.actual_epoch = (gate).epoch
              AND e.authorization_id IS NULL
              AND e.release_hash = (gate).to_release_hash
              AND e.evidence_sha256 = (gate).last_verified_hash
              AND e.recorded_at >= (original_verification::jsonb->>'verified_at')::timestamptz
        )
    ) IS TRUE;
$fn$;

-- Keep the controller's pre-acquired barrier requirement. Also acquire it
-- for this transaction so pg_locks cannot mistake a session-only lock for
-- a transaction-scoped lock that survives until the gate change commits.
CREATE FUNCTION platform.maintenance_release_holds_database_barrier_v2(
    resource uuid
) RETURNS boolean LANGUAGE sql VOLATILE SET search_path = pg_catalog, pg_temp AS $fn$
    SELECT CASE WHEN EXISTS (
        SELECT 1 FROM pg_locks
        WHERE locktype = 'advisory' AND pid = pg_backend_pid()
          AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
          AND objsubid = 1 AND mode = 'ExclusiveLock' AND granted
          AND classid::bigint = ((hashtextextended(resource::text, 1802) >> 32) & 4294967295)
          AND objid::bigint = (hashtextextended(resource::text, 1802) & 4294967295)
    ) THEN pg_try_advisory_xact_lock(hashtextextended(resource::text, 1802))
      ELSE FALSE
    END;
$fn$;

-- The two provisioned writer roles use direct privileges. An unexpected role
-- attribute or membership can bypass the gate after their LOGIN is restored.
CREATE FUNCTION platform.maintenance_release_writer_role_state_v2(restored boolean)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $fn$
    SELECT (
        SELECT count(*) FROM pg_roles AS role
         WHERE role.rolname IN ('ts_test', 't18p_session')
           AND role.rolcanlogin = restored
           AND NOT role.rolsuper AND NOT role.rolcreaterole AND NOT role.rolcreatedb
           AND NOT role.rolreplication AND NOT role.rolbypassrls
           AND NOT EXISTS (SELECT 1 FROM pg_auth_members AS m WHERE m.member = role.oid)
    ) = 2;
$fn$;

-- Record only an already checked original and separate one-shot authorization.
-- The future controlled caller must establish actual SID/code and original file
-- provenance under OS locks before entering this owner-only SQL.
CREATE FUNCTION platform.maintenance_issue_release_v2(
    original_authorization text, original_verification text, verified_principal text
) RETURNS text
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    gate platform.maintenance_gate%ROWTYPE;
    document jsonb := original_authorization::jsonb;
    authorization_key uuid := (document->>'authorization_id')::uuid;
    expires_at timestamptz := (document->>'expires_at')::timestamptz;
    issued_hash text;
    recorded_at timestamptz;
BEGIN
    IF session_user <> 't18p_operator' OR current_user <> 't18p_gate_owner'
       OR current_database() <> 'ai_investment_test'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' THEN
        RAISE EXCEPTION 'exact dedicated TEST release identity required' USING ERRCODE = '42501';
    END IF;
    SELECT * INTO STRICT gate FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE;
    IF (
        platform.maintenance_release_holds_database_barrier_v2(gate.resource_incarnation)
        AND platform.maintenance_verify_ready_original_v2(gate, original_verification)
        AND gate.cluster_identity->>'host' = '127.0.0.1'
        AND gate.cluster_identity->>'port' = inet_server_port()::text
        AND gate.cluster_identity->>'system_identifier' = (
            SELECT control.system_identifier::text FROM pg_control_system() AS control
        )
        AND gate.database_identity->>'app_role' = 'ts_test'
        AND gate.database_identity->>'name' = current_database()
        AND gate.database_identity->>'oid' = (SELECT oid::text FROM pg_database
                                              WHERE datname = current_database())
        AND document->>'contract' = 't18.personal-release-authorization@2'
        AND document->'resource' = original_verification::jsonb->'resource'
        AND document->'ready_epoch' = to_jsonb(gate.epoch)
        AND document->>'operation_id' = gate.operation_id::text
        AND document->>'release_hash' = gate.to_release_hash
        AND document->>'verification_hash' = gate.last_verified_hash
        AND verified_principal ~ '^S-1-([0-9]+-)+[0-9]+$'
        AND document->>'principal' = verified_principal
        AND authorization_key IS NOT NULL
        AND isfinite(expires_at) AND expires_at > clock_timestamp()
        AND platform.maintenance_release_writer_role_state_v2(false)
        AND NOT EXISTS (
            SELECT 1 FROM pg_stat_activity
            WHERE datname = current_database() AND pid <> pg_backend_pid()
        )
        AND NOT EXISTS (
            SELECT 1 FROM pg_prepared_xacts WHERE database = current_database()
        )
    ) IS NOT TRUE THEN
        RAISE EXCEPTION 'exact independently verified READY authorization required'
            USING ERRCODE = '55000';
    END IF;
    INSERT INTO platform.maintenance_events (
        event_id, operation_id, gate_contract, event_kind, from_state, to_state,
        expected_epoch, actual_epoch, resource_incarnation, release_hash, evidence_sha256,
        log_sha256, result, actor, reason
    ) VALUES (
        authorization_key, gate.operation_id, gate.gate_contract, 'RELEASE_AUTHORIZED',
        gate.state, gate.state, gate.epoch, gate.epoch, gate.resource_incarnation,
        gate.to_release_hash, gate.last_verified_hash,
        encode(sha256(convert_to(original_authorization, 'UTF8')), 'hex'),
        'APPLIED', verified_principal, 'explicit release authorization'
    ) RETURNING event_hash, maintenance_events.recorded_at INTO issued_hash, recorded_at;
    IF recorded_at < statement_timestamp() OR recorded_at >= expires_at THEN
        RAISE EXCEPTION 'maintenance authorization expired or clock regressed'
            USING ERRCODE = '55000';
    END IF;
    RETURN issued_hash;
END;
$fn$;

-- Future owner-only caller must derive verified_principal from its trusted
-- Windows identity check, and verify physical identity, immutable originals,
-- drain/restore closure and writer admission before calling this function.
CREATE FUNCTION platform.maintenance_consume_release_v2(
    original_authorization text, original_verification text, verified_principal text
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
        platform.maintenance_release_holds_database_barrier_v2(gate.resource_incarnation)
        AND platform.maintenance_verify_ready_original_v2(gate, original_verification)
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
        AND platform.maintenance_release_writer_role_state_v2(true)
        AND NOT EXISTS (
            SELECT 1 FROM pg_stat_activity
            WHERE datname = current_database() AND pid <> pg_backend_pid()
        )
        AND NOT EXISTS (
            SELECT 1 FROM pg_prepared_xacts WHERE database = current_database()
        )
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
ALTER FUNCTION platform.maintenance_reconciled_original_matches_v2(platform.maintenance_gate, jsonb)
    OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_verify_ready_original_v2(platform.maintenance_gate, text)
    OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_release_holds_database_barrier_v2(uuid)
    OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_release_writer_role_state_v2(boolean)
    OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_issue_release_v2(text, text, text)
    OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_consume_release_v2(text, text, text)
    OWNER TO t18p_gate_owner;
REVOKE ALL ON FUNCTION platform.maintenance_require_release_owner_v2(),
    platform.maintenance_reconciled_original_matches_v2(platform.maintenance_gate, jsonb),
    platform.maintenance_verify_ready_original_v2(platform.maintenance_gate, text),
    platform.maintenance_release_holds_database_barrier_v2(uuid),
    platform.maintenance_release_writer_role_state_v2(boolean),
    platform.maintenance_issue_release_v2(text, text, text),
    platform.maintenance_consume_release_v2(text, text, text)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;

-- Narrow read-only proof for the approved observer; consumption remains unavailable.
GRANT EXECUTE ON FUNCTION platform.maintenance_cluster_identity_v2() TO t18p_observer;
