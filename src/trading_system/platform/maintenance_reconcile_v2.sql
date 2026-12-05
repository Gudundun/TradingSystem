-- T18 v2 owner-only reconciliation recorder for an anomalous ACTIVE session.
--
-- This is an inner, invoker-only function. A future controlled caller must
-- hold the resource lifecycle lock, establish the Windows process group and
-- CAS/business evidence, and supply canonical evidence bytes and the actual
-- Windows SID. This SQL validates syntax and exact bindings only. It does not
-- create the evidence, authenticate its author, prove Windows or CAS state,
-- or claim independent verification.
--
-- Evidence contract: t18.personal-session-reconciliation@2. Install as one
-- transaction after maintenance_gate_v2.sql, maintenance_release_v2.sql and
-- maintenance_ready_v2.sql. It reuses their barrier, writer-role and gate
-- guard primitives. It creates no role, grant or table and does not update
-- or delete existing history.

CREATE FUNCTION platform.maintenance_reconcile_session_v2(
    expected_incarnation uuid,
    expected_epoch bigint,
    expected_operation uuid,
    expected_nonce uuid,
    original_reconciliation text,
    expected_evidence_sha256 text,
    verified_principal text
) RETURNS text
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    gate platform.maintenance_gate%ROWTYPE;
    active_session jsonb;
    document jsonb;
    evidence_hash text;
    start_epoch bigint;
    begin_hash text;
    begin_seq bigint;
    closing_seq bigint;
    close_seq bigint;
    begin_recorded timestamptz;
    close_hash text;
    close_recorded timestamptz;
    reconciled_hash text;
BEGIN
    IF (
        session_user <> 't18p_operator' OR current_user <> 't18p_gate_owner'
        OR current_database() <> 'ai_investment_test'
        OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
        OR NOT EXISTS (
            SELECT 1 FROM pg_roles
             WHERE rolname = 't18p_gate_owner' AND NOT rolcanlogin
        )
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'exact dedicated TEST reconciliation identity required'
            USING ERRCODE = '42501';
    END IF;

    IF (original_reconciliation IS JSON OBJECT WITH UNIQUE KEYS) IS NOT TRUE THEN
        RAISE EXCEPTION 'reconciliation original must contain unique JSON object keys'
            USING ERRCODE = '55000';
    END IF;
    document := original_reconciliation::jsonb;
    evidence_hash := encode(sha256(convert_to(original_reconciliation, 'UTF8')), 'hex');

    SELECT * INTO STRICT gate FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE;
    active_session := gate.runtime_session;

    IF (
        gate.state <> 'CLOSED'
        OR gate.resource_incarnation IS DISTINCT FROM expected_incarnation
        OR gate.epoch IS DISTINCT FROM expected_epoch
        OR gate.operation_id IS DISTINCT FROM expected_operation
        OR gate.operation_id IS NULL
        OR gate.to_release_hash IS NULL
        OR active_session->>'state' IS DISTINCT FROM 'ACTIVE'
        OR active_session->>'nonce' IS DISTINCT FROM expected_nonce::text
        OR jsonb_typeof(active_session->'start_epoch') IS DISTINCT FROM 'number'
        OR jsonb_typeof(active_session->'root_process_identity') IS DISTINCT FROM 'object'
        OR jsonb_typeof(active_session->'backend_identity') IS DISTINCT FROM 'object'
        OR active_session->'outcome' IS DISTINCT FROM 'null'::jsonb
        OR active_session->'verification_hash' IS DISTINCT FROM 'null'::jsonb
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'exact CLOSED ACTIVE session authority required'
            USING ERRCODE = '55000';
    END IF;
    start_epoch := (active_session->>'start_epoch')::bigint;
    IF start_epoch < 0 OR gate.epoch - start_epoch <> 2 THEN
        RAISE EXCEPTION 'session does not belong to the immediately closed epoch'
            USING ERRCODE = '55000';
    END IF;

    -- The controller must already hold the transaction-level resource barrier.
    IF platform.maintenance_release_holds_database_barrier_v2(
        gate.resource_incarnation
    ) IS NOT TRUE THEN
        RAISE EXCEPTION 'pre-acquired database barrier required'
            USING ERRCODE = '55000';
    END IF;
    -- The release role guard requires ts_test and t18p_session to be NOLOGIN,
    -- without elevated attributes or memberships.
    IF platform.maintenance_release_writer_role_state_v2(false) IS NOT TRUE
       OR EXISTS (
           SELECT 1 FROM pg_stat_activity
            WHERE datname = current_database() AND pid <> pg_backend_pid()
       )
       OR EXISTS (
           SELECT 1 FROM pg_prepared_xacts WHERE database = current_database()
       ) THEN
        RAISE EXCEPTION 'exact drained writer roles required'
            USING ERRCODE = '55000';
    END IF;

    IF (
        gate.cluster_identity->>'host' <> '127.0.0.1'
        OR gate.cluster_identity->>'port' IS DISTINCT FROM inet_server_port()::text
        OR gate.cluster_identity->>'system_identifier' IS DISTINCT FROM (
            SELECT control.system_identifier::text
              FROM pg_control_system() AS control
        )
        OR gate.database_identity->>'app_role' <> 'ts_test'
        OR gate.database_identity->>'name' IS DISTINCT FROM current_database()
        OR gate.database_identity->>'oid' IS DISTINCT FROM (
            SELECT oid::text FROM pg_database WHERE datname = current_database()
        )
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'exact physical TEST resource required'
            USING ERRCODE = '55000';
    END IF;

    SELECT e.event_hash, e.recorded_at, e.event_seq INTO begin_hash, begin_recorded, begin_seq
      FROM platform.maintenance_events AS e
     WHERE e.gate_contract = gate.gate_contract
       AND e.resource_incarnation = gate.resource_incarnation
       AND e.operation_id = gate.operation_id
       AND e.event_kind = 'SESSION_BEGIN' AND e.result = 'APPLIED'
       AND e.from_state = 'OPEN' AND e.to_state = 'OPEN'
       AND e.expected_epoch = start_epoch AND e.actual_epoch = start_epoch
       AND e.session_nonce = expected_nonce
       AND e.session_start_epoch = start_epoch
       AND e.root_process_identity = active_session->'root_process_identity'
       AND e.backend_identity = active_session->'backend_identity'
       AND e.release_hash = gate.to_release_hash;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'durable live session begin evidence is missing'
            USING ERRCODE = '55000';
    END IF;

    SELECT e.event_seq INTO closing_seq
      FROM platform.maintenance_events AS e
     WHERE e.gate_contract = gate.gate_contract
       AND e.resource_incarnation = gate.resource_incarnation
       AND e.operation_id = gate.operation_id
       AND e.event_kind = 'STATE_TRANSITION' AND e.result = 'APPLIED'
       AND e.from_state = 'OPEN' AND e.to_state = 'CLOSING'
       AND e.expected_epoch = start_epoch AND e.actual_epoch = start_epoch + 1
       AND e.release_hash = gate.to_release_hash;
    IF NOT FOUND OR closing_seq <= begin_seq THEN
        RAISE EXCEPTION 'session OPEN to CLOSING evidence is missing or out of order'
            USING ERRCODE = '55000';
    END IF;

    SELECT e.event_hash, e.recorded_at, e.event_seq INTO close_hash, close_recorded, close_seq
      FROM platform.maintenance_events AS e
     WHERE e.gate_contract = gate.gate_contract
       AND e.resource_incarnation = gate.resource_incarnation
       AND e.operation_id = gate.operation_id
       AND e.event_kind = 'STATE_TRANSITION' AND e.result = 'APPLIED'
       AND e.from_state = 'CLOSING' AND e.to_state = 'CLOSED'
       AND e.expected_epoch = start_epoch + 1 AND e.actual_epoch = gate.epoch
       AND e.release_hash = gate.to_release_hash;
    IF NOT FOUND OR close_seq <= closing_seq THEN
        RAISE EXCEPTION 'session CLOSING to CLOSED evidence is missing or out of order'
            USING ERRCODE = '55000';
    END IF;
    IF EXISTS (
        SELECT 1 FROM platform.maintenance_events AS e
         WHERE e.gate_contract = gate.gate_contract
           AND e.resource_incarnation = gate.resource_incarnation
           AND e.session_nonce = expected_nonce
           AND e.event_kind IN ('SESSION_END', 'SESSION_RECONCILED')
           AND e.result = 'APPLIED'
    ) THEN
        RAISE EXCEPTION 'active session already has a terminal event'
            USING ERRCODE = '55000';
    END IF;

    -- Evidence is caller-supplied canonical JSON. These checks bind its exact
    -- bytes and identities; they do not prove Windows or CAS state.
    IF jsonb_typeof(document) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'canonical reconciliation evidence must be an object'
            USING ERRCODE = '55000';
    END IF;
    IF jsonb_typeof(document->'session') IS DISTINCT FROM 'object'
       OR jsonb_typeof(document->'checks') IS DISTINCT FROM 'object'
       OR jsonb_typeof(document->'evidence') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'canonical reconciliation evidence sections are missing'
            USING ERRCODE = '55000';
    END IF;

    IF (
        expected_epoch < 0
        OR expected_evidence_sha256 IS NULL
        OR expected_evidence_sha256 !~ '^[0-9a-f]{64}$'
        OR expected_evidence_sha256 IS DISTINCT FROM evidence_hash
        OR NOT (document ?& ARRAY[
            'contract', 'gate_contract', 'resource', 'operation_id', 'release_hash',
            'session', 'verified_at', 'verified_principal', 'checks', 'evidence'
        ])
        OR document - ARRAY[
            'contract', 'gate_contract', 'resource', 'operation_id', 'release_hash',
            'session', 'verified_at', 'verified_principal', 'checks', 'evidence'
        ] IS DISTINCT FROM '{}'::jsonb
        OR NOT (document->'session' ?& ARRAY[
            'nonce', 'start_epoch', 'root_process_identity', 'backend_identity'
        ])
        OR (document->'session') - ARRAY[
            'nonce', 'start_epoch', 'root_process_identity', 'backend_identity'
        ] IS DISTINCT FROM '{}'::jsonb
        OR NOT (document->'checks' ?& ARRAY[
            'writers_ended', 'database_drained', 'owner_state_verified',
            'in_flight_verified', 'cas_verified'
        ])
        OR (document->'checks') - ARRAY[
            'writers_ended', 'database_drained', 'owner_state_verified',
            'in_flight_verified', 'cas_verified'
        ] IS DISTINCT FROM '{}'::jsonb
        OR NOT (document->'evidence' ?& ARRAY[
            'begin_event_hash', 'close_event_hash', 'writers_evidence_sha256',
            'database_evidence_sha256', 'owner_evidence_sha256',
            'in_flight_evidence_sha256', 'cas_evidence_sha256'
        ])
        OR (document->'evidence') - ARRAY[
            'begin_event_hash', 'close_event_hash', 'writers_evidence_sha256',
            'database_evidence_sha256', 'owner_evidence_sha256',
            'in_flight_evidence_sha256', 'cas_evidence_sha256'
        ] IS DISTINCT FROM '{}'::jsonb
        OR document->>'contract' <> 't18.personal-session-reconciliation@2'
        OR document->>'gate_contract' IS DISTINCT FROM gate.gate_contract
        OR document->>'operation_id' IS DISTINCT FROM gate.operation_id::text
        OR document->>'release_hash' IS DISTINCT FROM gate.to_release_hash
        OR document->'resource' IS DISTINCT FROM jsonb_build_object(
            'environment', 'TEST', 'incarnation', gate.resource_incarnation,
            'database', gate.database_identity, 'cluster', gate.cluster_identity,
            'cas', gate.cas_root_identity
        )
        OR document->'session' IS DISTINCT FROM jsonb_build_object(
            'nonce', active_session->'nonce',
            'start_epoch', active_session->'start_epoch',
            'root_process_identity', active_session->'root_process_identity',
            'backend_identity', active_session->'backend_identity'
        )
        OR (document->'session'->>'start_epoch') !~ '^(0|[1-9][0-9]*)$'
        OR (document->'resource'->'database'->>'oid') !~ '^[1-9][0-9]*$'
        OR (document->'resource'->'cluster'->>'port') !~ '^[1-9][0-9]{0,4}$'
        OR jsonb_typeof(document->'verified_at') IS DISTINCT FROM 'string'
        OR (document->>'verified_at') !~
            '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$'
        OR NOT isfinite((document->>'verified_at')::timestamptz)
        OR (document->>'verified_at')::timestamptz < close_recorded
        OR (document->>'verified_at')::timestamptz < begin_recorded
        OR (document->>'verified_at')::timestamptz > statement_timestamp()
        OR jsonb_typeof(document->'verified_principal') IS DISTINCT FROM 'string'
        OR verified_principal !~ '^S-1-([0-9]+-)+[0-9]+$'
        OR document->>'verified_principal' IS DISTINCT FROM verified_principal
        OR document->'checks'->'writers_ended' IS DISTINCT FROM 'true'::jsonb
        OR document->'checks'->'database_drained' IS DISTINCT FROM 'true'::jsonb
        OR document->'checks'->'owner_state_verified' IS DISTINCT FROM 'true'::jsonb
        OR document->'checks'->'in_flight_verified' IS DISTINCT FROM 'true'::jsonb
        OR document->'checks'->'cas_verified' IS DISTINCT FROM 'true'::jsonb
        OR EXISTS (
            SELECT 1 FROM jsonb_each(document->'evidence') AS reference
            WHERE jsonb_typeof(reference.value) IS DISTINCT FROM 'string'
        )
        OR document->'evidence'->>'begin_event_hash' IS DISTINCT FROM begin_hash
        OR document->'evidence'->>'close_event_hash' IS DISTINCT FROM close_hash
        OR (document->'evidence'->>'writers_evidence_sha256') !~ '^[0-9a-f]{64}$'
        OR (document->'evidence'->>'database_evidence_sha256') !~ '^[0-9a-f]{64}$'
        OR (document->'evidence'->>'owner_evidence_sha256') !~ '^[0-9a-f]{64}$'
        OR (document->'evidence'->>'in_flight_evidence_sha256') !~ '^[0-9a-f]{64}$'
        OR (document->'evidence'->>'cas_evidence_sha256') !~ '^[0-9a-f]{64}$'
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'canonical evidence does not match the exact CLOSED session'
            USING ERRCODE = '55000';
    END IF;

    -- Only the runtime session changes. Resource, release, operation, epoch and
    -- the prior gate audit actor remain untouched. The event carries the SID.
    UPDATE platform.maintenance_gate
       SET runtime_session = active_session || jsonb_build_object(
               'state', 'CLEAN',
               'outcome', 'RECONCILED',
               'verification_hash', evidence_hash
           )
     WHERE gate_id = 1
       AND state = 'CLOSED'
       AND epoch = expected_epoch
       AND resource_incarnation = expected_incarnation
       AND operation_id = expected_operation
       AND runtime_session->>'state' = 'ACTIVE'
       AND runtime_session->>'nonce' = expected_nonce::text;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'gate changed before reconciliation write'
            USING ERRCODE = '55000';
    END IF;

    INSERT INTO platform.maintenance_events (
        operation_id, gate_contract, event_kind, from_state, to_state,
        expected_epoch, actual_epoch, resource_incarnation, release_hash, evidence_sha256,
        result, actor, reason,
        session_nonce, root_process_identity, backend_identity, session_start_epoch
    ) VALUES (
        gate.operation_id, gate.gate_contract, 'SESSION_RECONCILED', 'CLOSED', 'CLOSED',
        gate.epoch, gate.epoch, gate.resource_incarnation, gate.to_release_hash, evidence_hash,
        'APPLIED', verified_principal, 'operator reconciled ACTIVE session',
        expected_nonce, active_session->'root_process_identity',
        active_session->'backend_identity', start_epoch
    ) RETURNING event_hash INTO reconciled_hash;

    RETURN reconciled_hash;
END;
$fn$;

ALTER FUNCTION platform.maintenance_reconcile_session_v2(
    uuid, bigint, uuid, uuid, text, text, text
) OWNER TO t18p_gate_owner;

REVOKE ALL ON FUNCTION platform.maintenance_reconcile_session_v2(
    uuid, bigint, uuid, uuid, text, text, text
) FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;
