-- T18 v2 additive new-generation pairing (RESTORE_REBIND) SQL candidate.
--
-- Mandatory prerequisite: maintenance_gate_v2.sql AND maintenance_release_v2.sql
-- must already be installed in the restored target database (verified fail-closed
-- by the install-time guard block below).
--
-- Install ONLY as one transaction on a clean restored target database (port 63372)
-- AFTER pg_restore and pre-pairing five-component verification have succeeded,
-- while ts_test and t18p_session are NOLOGIN and the target is drained.
--
-- This asset NEVER modifies or deletes historical rows in platform.maintenance_events,
-- NEVER disables immutability/chain/owner triggers, NEVER creates or alters roles,
-- NEVER grants EXECUTE to callers, and NEVER opens the gate. It adds only the
-- controlled RESTORE_REBIND generation boundary from a drained CLOSED source gate
-- (with NONE or CLEAN runtime_session) into a brand-new CLOSED / epoch 0 / NONE
-- generation.

DO $guard$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger
         WHERE tgrelid = 'platform.maintenance_gate'::regclass
           AND tgname = 'maintenance_enforce_release_owner'
           AND NOT tgisinternal
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger
         WHERE tgrelid = 'platform.maintenance_events'::regclass
           AND tgname = 'maintenance_release_record_authority'
           AND NOT tgisinternal
    ) OR pg_catalog.to_regprocedure(
        'platform.maintenance_release_holds_database_barrier_v2(uuid)'
    ) IS NULL OR pg_catalog.to_regprocedure(
        'platform.maintenance_release_writer_role_state_v2(boolean)'
    ) IS NULL OR pg_catalog.to_regprocedure(
        'platform.maintenance_cluster_identity_v2()'
    ) IS NULL THEN
        RAISE EXCEPTION 'maintenance_release_v2.sql prerequisite is not installed'
            USING ERRCODE = '55000';
    END IF;
END;
$guard$;

ALTER TABLE platform.maintenance_events
    DROP CONSTRAINT maintenance_events_event_kind_check,
    ADD CONSTRAINT maintenance_events_event_kind_check CHECK (event_kind IN (
        'INSTALL', 'STATE_TRANSITION', 'SESSION_BEGIN', 'SESSION_END',
        'SESSION_RECONCILED', 'REJECTION', 'RELEASE_AUTHORIZED', 'RESTORE_REBIND'
    ));

CREATE UNIQUE INDEX maintenance_event_rebind
    ON platform.maintenance_events (resource_incarnation)
    WHERE result = 'APPLIED' AND event_kind = 'RESTORE_REBIND';

CREATE OR REPLACE FUNCTION platform.maintenance_gate_identity_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'CLOSED' OR NEW.epoch <> 0 OR NEW.runtime_session->>'state' <> 'NONE' THEN
            RAISE EXCEPTION 'new maintenance gate must start closed' USING ERRCODE = '23514';
        END IF;
    ELSIF ROW(NEW.resource_incarnation, NEW.database_identity,
              NEW.cluster_identity, NEW.cas_root_identity)
          IS DISTINCT FROM
          ROW(OLD.resource_incarnation, OLD.database_identity,
              OLD.cluster_identity, OLD.cas_root_identity) THEN
        IF current_user <> 't18p_gate_owner' THEN
            RAISE EXCEPTION 'maintenance generation rebind requires the controlled owner'
                USING ERRCODE = '42501';
        END IF;
        IF NEW.gate_contract IS DISTINCT FROM OLD.gate_contract
           OR OLD.state <> 'CLOSED'
           OR OLD.runtime_session->>'state' NOT IN ('NONE', 'CLEAN')
           OR NEW.resource_incarnation IS NOT DISTINCT FROM OLD.resource_incarnation
           OR NEW.state <> 'CLOSED'
           OR NEW.epoch <> 0
           OR NEW.runtime_session->>'state' <> 'NONE'
           OR NEW.operation_id IS NULL
           OR NEW.from_release_hash IS NOT NULL
           OR NEW.to_release_hash IS NOT NULL
           OR NEW.last_verified_hash IS NULL THEN
            RAISE EXCEPTION 'maintenance generation rebind must land on a verified closed epoch 0'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.gate_contract IS DISTINCT FROM OLD.gate_contract
          OR NEW.epoch <> OLD.epoch + (NEW.state <> OLD.state)::int THEN
        RAISE EXCEPTION 'maintenance gate identity or epoch mismatch' USING ERRCODE = '23514';
    ELSIF NEW.state = OLD.state AND
          ROW(NEW.operation_id, NEW.from_release_hash, NEW.to_release_hash, NEW.last_verified_hash)
          IS DISTINCT FROM
          ROW(OLD.operation_id, OLD.from_release_hash, OLD.to_release_hash, OLD.last_verified_hash) THEN
        RAISE EXCEPTION 'maintenance release cannot change in the same epoch' USING ERRCODE = '23514';
    ELSIF NEW.runtime_session IS DISTINCT FROM OLD.runtime_session
          AND current_user <> 't18p_gate_owner' THEN
        RAISE EXCEPTION 'use the maintenance session functions' USING ERRCODE = '42501';
    ELSIF NEW.state <> OLD.state AND (
          (OLD.state, NEW.state) NOT IN (
              ('OPEN','CLOSING'), ('CLOSING','CLOSED'), ('CLOSED','MIGRATING'),
              ('MIGRATING','VERIFYING'), ('VERIFYING','READY_TO_RELEASE'),
              ('READY_TO_RELEASE','OPEN')
          ) OR NEW.runtime_session IS DISTINCT FROM OLD.runtime_session
          OR (NEW.state = 'CLOSING' AND NEW.to_release_hash IS DISTINCT FROM OLD.to_release_hash)
    ) THEN
        RAISE EXCEPTION 'invalid maintenance state transition' USING ERRCODE = '23514';
    END IF;
    NEW.updated_at := statement_timestamp();
    RETURN NEW;
END;
$fn$;

CREATE OR REPLACE FUNCTION platform.maintenance_chain_event_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    bound platform.maintenance_gate%ROWTYPE;
    tail platform.maintenance_events%ROWTYPE;
BEGIN
    SELECT * INTO STRICT bound FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE;
    IF NEW.resource_incarnation <> bound.resource_incarnation
       OR NEW.gate_contract <> bound.gate_contract THEN
        RAISE EXCEPTION 'maintenance event resource mismatch' USING ERRCODE = '23514';
    END IF;
    SELECT * INTO tail FROM platform.maintenance_events ORDER BY event_seq DESC LIMIT 1;
    IF NOT FOUND THEN
        IF NEW.event_kind <> 'INSTALL' OR NEW.result <> 'APPLIED' OR NEW.from_state IS NOT NULL
           OR NEW.to_state <> 'CLOSED' OR NEW.actual_epoch <> 0 OR bound.state <> 'CLOSED'
           OR bound.epoch <> 0 THEN
            RAISE EXCEPTION 'initial maintenance event must be a closed install'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.event_kind = 'INSTALL' OR NEW.event_seq <= tail.event_seq THEN
        RAISE EXCEPTION 'maintenance event sequence mismatch' USING ERRCODE = '23514';
    ELSIF NEW.event_kind = 'RESTORE_REBIND' THEN
        IF current_user <> 't18p_gate_owner' THEN
            RAISE EXCEPTION 'maintenance generation rebind event requires the controlled owner'
                USING ERRCODE = '42501';
        END IF;
        IF NEW.result <> 'APPLIED'
           OR NEW.from_state <> 'CLOSED'
           OR NEW.to_state <> 'CLOSED'
           OR NEW.expected_epoch <> 0
           OR NEW.actual_epoch <> 0
           OR bound.state <> 'CLOSED'
           OR bound.epoch <> 0
           OR NEW.release_hash IS NOT NULL
           OR NEW.authorization_id IS NOT NULL
           OR NEW.evidence_sha256 IS NULL
           OR NEW.log_sha256 IS NULL
           OR tail.resource_incarnation = NEW.resource_incarnation
           OR EXISTS (
               SELECT 1 FROM platform.maintenance_events AS prior
                WHERE prior.resource_incarnation = NEW.resource_incarnation
           ) THEN
            RAISE EXCEPTION 'invalid maintenance generation rebind event'
                USING ERRCODE = '23514';
        END IF;
    ELSIF tail.resource_incarnation <> NEW.resource_incarnation THEN
        RAISE EXCEPTION 'new generation must begin with a controlled RESTORE_REBIND event'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.result = 'APPLIED' AND (NEW.to_state <> bound.state OR NEW.actual_epoch <> bound.epoch) THEN
        RAISE EXCEPTION 'applied event does not match gate state' USING ERRCODE = '23514';
    END IF;
    NEW.prev_event_hash := tail.event_hash;
    NEW.recorded_at := statement_timestamp();
    NEW.event_hash := encode(sha256(convert_to(
        (to_jsonb(NEW) - 'event_hash')::text, 'UTF8'
    )), 'hex');
    RETURN NEW;
END;
$fn$;

CREATE OR REPLACE FUNCTION platform.maintenance_require_event_v2() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
    kind text;
    prior_state text;
    prior_epoch bigint;
BEGIN
    IF TG_OP = 'INSERT' THEN
        kind := 'INSTALL';
        prior_epoch := 0;
    ELSIF OLD.resource_incarnation IS DISTINCT FROM NEW.resource_incarnation THEN
        kind := 'RESTORE_REBIND';
        prior_state := OLD.state;
        prior_epoch := 0;
    ELSE
        prior_state := OLD.state;
        prior_epoch := OLD.epoch;
        IF OLD.state <> NEW.state THEN
            kind := 'STATE_TRANSITION';
        ELSIF OLD.runtime_session IS DISTINCT FROM NEW.runtime_session THEN
            kind := CASE NEW.runtime_session->>'state'
                WHEN 'ACTIVE' THEN 'SESSION_BEGIN'
                WHEN 'CLEAN' THEN CASE NEW.runtime_session->>'outcome'
                    WHEN 'COMPLETED' THEN 'SESSION_END'
                    WHEN 'RECONCILED' THEN 'SESSION_RECONCILED' END
                END;
            IF kind IS NULL THEN
                RAISE EXCEPTION 'maintenance session cannot lose its durable identity'
                    USING ERRCODE = '23514';
            END IF;
        ELSE
            RETURN NULL;
        END IF;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM platform.maintenance_events e
        WHERE e.xmin = pg_current_xact_id()::xid
          AND e.resource_incarnation = NEW.resource_incarnation
          AND e.operation_id = NEW.operation_id
          AND e.event_kind = kind AND e.result = 'APPLIED'
          AND e.from_state IS NOT DISTINCT FROM prior_state
          AND e.to_state = NEW.state AND e.expected_epoch = prior_epoch
          AND e.actual_epoch = NEW.epoch
          AND e.release_hash IS NOT DISTINCT FROM NEW.to_release_hash
          AND (kind <> 'RESTORE_REBIND' OR (
              e.evidence_sha256 = NEW.last_verified_hash
              AND e.log_sha256 IS NOT NULL
              AND e.authorization_id IS NULL
          ))
          AND (kind NOT LIKE 'SESSION_%' OR (
              e.session_nonce::text = NEW.runtime_session->>'nonce'
              AND e.root_process_identity = NEW.runtime_session->'root_process_identity'
              AND e.backend_identity = NEW.runtime_session->'backend_identity'
              AND e.session_start_epoch = (NEW.runtime_session->>'start_epoch')::bigint
          ))
          AND (NEW.state <> 'OPEN' OR kind <> 'STATE_TRANSITION' OR (
              e.authorization_id IS NOT NULL AND e.evidence_sha256 = NEW.last_verified_hash
          ))
    ) THEN
        RAISE EXCEPTION 'maintenance gate mutation lacks an atomic APPLIED event'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$fn$;

CREATE OR REPLACE FUNCTION platform.maintenance_require_release_owner_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
BEGIN
    IF TG_TABLE_NAME = 'maintenance_gate' THEN
        IF (
            OLD.resource_incarnation IS DISTINCT FROM NEW.resource_incarnation
            OR (OLD.state <> NEW.state AND NEW.state IN ('READY_TO_RELEASE', 'OPEN'))
        ) AND current_user <> 't18p_gate_owner' THEN
            RAISE EXCEPTION 'maintenance verification, release or rebind requires the controlled owner'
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
    ELSIF NEW.event_kind = 'RESTORE_REBIND' THEN
        IF current_user <> 't18p_gate_owner' THEN
            RAISE EXCEPTION 'maintenance generation rebind requires the controlled owner'
                USING ERRCODE = '42501';
        END IF;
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

CREATE OR REPLACE FUNCTION platform.session_begin_v2(
    expected_identity jsonb, expected_epoch bigint, previous_evidence text,
    nonce uuid, root_identity jsonb
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    gate platform.maintenance_gate%ROWTYPE;
    backend jsonb;
    previous_session jsonb;
    previous_kind text;
    previous_hash text;
    written_hash text;
BEGIN
    backend := platform.maintenance_backend_v2(expected_identity);
    SELECT * INTO STRICT gate FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE;
    previous_session := gate.runtime_session;
    SELECT event_hash INTO STRICT previous_hash
      FROM platform.maintenance_events ORDER BY event_seq DESC LIMIT 1;
    IF gate.state <> 'OPEN' OR gate.epoch IS DISTINCT FROM expected_epoch
       OR NOT platform.maintenance_bound_root_v2(gate, expected_identity)
       OR NOT platform.maintenance_root_shape_v2(root_identity) OR nonce IS NULL
       OR previous_session->>'state' NOT IN ('NONE', 'CLEAN')
       OR previous_hash IS DISTINCT FROM previous_evidence
       OR NOT EXISTS (
           SELECT 1 FROM platform.maintenance_events e
           WHERE e.resource_incarnation = gate.resource_incarnation
             AND e.event_kind = 'STATE_TRANSITION' AND e.result = 'APPLIED'
             AND e.operation_id = gate.operation_id
             AND e.to_state = 'OPEN' AND e.actual_epoch = gate.epoch
             AND e.release_hash = gate.to_release_hash
             AND e.evidence_sha256 = gate.last_verified_hash
             AND e.authorization_id IS NOT NULL
       ) THEN
        RAISE EXCEPTION 'maintenance session start evidence no longer matches'
            USING ERRCODE = '55000';
    END IF;
    IF previous_session->>'state' = 'NONE' THEN
        IF NOT EXISTS (
            SELECT 1 FROM platform.maintenance_events e
            WHERE e.resource_incarnation = gate.resource_incarnation
              AND e.event_kind IN ('INSTALL', 'RESTORE_REBIND')
              AND e.result = 'APPLIED'
        ) THEN
            RAISE EXCEPTION 'maintenance install or rebind evidence is missing'
                USING ERRCODE = '55000';
        END IF;
    ELSE
        previous_kind := CASE previous_session->>'outcome'
            WHEN 'COMPLETED' THEN 'SESSION_END' ELSE 'SESSION_RECONCILED' END;
        IF NOT EXISTS (
            SELECT 1 FROM platform.maintenance_events e
            WHERE e.resource_incarnation = gate.resource_incarnation
              AND e.event_kind = previous_kind AND e.result = 'APPLIED'
              AND e.session_nonce::text = previous_session->>'nonce'
              AND e.root_process_identity = previous_session->'root_process_identity'
              AND e.backend_identity = previous_session->'backend_identity'
              AND e.session_start_epoch = (previous_session->>'start_epoch')::bigint
              AND e.evidence_sha256 IS NOT DISTINCT FROM previous_session->>'verification_hash'
              AND (previous_kind <> 'SESSION_RECONCILED' OR e.actual_epoch < gate.epoch)
        ) THEN
            RAISE EXCEPTION 'previous maintenance session evidence is missing'
                USING ERRCODE = '55000';
        END IF;
    END IF;
    UPDATE platform.maintenance_gate SET runtime_session = jsonb_build_object(
        'nonce', nonce, 'root_process_identity', root_identity, 'backend_identity', backend,
        'start_epoch', expected_epoch, 'state', 'ACTIVE', 'outcome', NULL, 'verification_hash', NULL
    ) WHERE gate_id = 1;
    INSERT INTO platform.maintenance_events (
        operation_id, gate_contract, event_kind, from_state, to_state, expected_epoch,
        actual_epoch, resource_incarnation, release_hash, result, actor, reason,
        session_nonce, root_process_identity, backend_identity, session_start_epoch
    ) VALUES (
        gate.operation_id, gate.gate_contract, 'SESSION_BEGIN', gate.state, gate.state, gate.epoch,
        gate.epoch, gate.resource_incarnation, gate.to_release_hash, 'APPLIED', session_user,
        'recorder began session', nonce, root_identity, backend, expected_epoch
    ) RETURNING event_hash INTO written_hash;
    RETURN written_hash;
END;
$fn$;

-- Owner-only controlled generation pairing for one clean restored target (port 63372).
-- The outer controller must hold target OS locks, prove pre-pairing target readback
-- (PersonalTargetVerificationReceipt) and restore intent, and pre-acquire BOTH the
-- restored source incarnation barrier and the new target incarnation database
-- advisory barrier before invoking this function.
CREATE FUNCTION platform.maintenance_rebind_target_v2(
    expected_source_incarnation uuid,
    expected_source_tail_seq bigint,
    expected_source_tail_hash text,
    restore_operation_id uuid,
    target_resource jsonb,
    verification_receipt_sha256 text,
    restore_intent_sha256 text,
    verified_principal text
) RETURNS text
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    gate platform.maintenance_gate%ROWTYPE;
    tail platform.maintenance_events%ROWTYPE;
    target_incarnation uuid;
    db_doc jsonb;
    cluster_doc jsonb;
    cas_doc jsonb;
    actual_cluster text;
    actual_data_dir text;
    actual_db_oid text;
    rebind_hash text;
BEGIN
    IF (
        session_user <> 't18p_operator'
        OR current_user <> 't18p_gate_owner'
        OR current_database() <> 'ai_investment_test'
        OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1'
        OR inet_server_port() IS DISTINCT FROM 63372
        OR NOT EXISTS (
            SELECT 1 FROM pg_roles
             WHERE rolname = 't18p_gate_owner' AND NOT rolcanlogin
        )
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'exact dedicated TEST target rebind identity required'
            USING ERRCODE = '42501';
    END IF;

    IF (
        expected_source_incarnation IS NULL
        OR expected_source_tail_seq IS NULL OR expected_source_tail_seq < 1
        OR expected_source_tail_hash IS NULL OR expected_source_tail_hash !~ '^[0-9a-f]{64}$'
        OR restore_operation_id IS NULL
        OR verification_receipt_sha256 IS NULL OR verification_receipt_sha256 !~ '^[0-9a-f]{64}$'
        OR restore_intent_sha256 IS NULL OR restore_intent_sha256 !~ '^[0-9a-f]{64}$'
        OR verified_principal IS NULL OR verified_principal !~ '^S-1-([0-9]+-)+[0-9]+$'
        OR jsonb_typeof(target_resource) IS DISTINCT FROM 'object'
        OR NOT (target_resource ?& ARRAY['environment', 'incarnation', 'database', 'cluster', 'cas'])
        OR target_resource - ARRAY['environment', 'incarnation', 'database', 'cluster', 'cas'] <> '{}'::jsonb
        OR target_resource->>'environment' IS DISTINCT FROM 'TEST'
        OR jsonb_typeof(target_resource->'incarnation') IS DISTINCT FROM 'string'
        OR target_resource->>'incarnation' !~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'exact target generation rebind parameters required'
            USING ERRCODE = '55000';
    END IF;

    target_incarnation := (target_resource->>'incarnation')::uuid;
    db_doc := target_resource->'database';
    cluster_doc := target_resource->'cluster';
    cas_doc := target_resource->'cas';

    IF (
        target_incarnation = expected_source_incarnation
        OR jsonb_typeof(db_doc) IS DISTINCT FROM 'object'
        OR NOT (db_doc ?& ARRAY['name', 'oid', 'app_role'])
        OR db_doc - ARRAY['name', 'oid', 'app_role'] <> '{}'::jsonb
        OR jsonb_typeof(cluster_doc) IS DISTINCT FROM 'object'
        OR NOT (cluster_doc ?& ARRAY['system_identifier', 'data_directory', 'host', 'port'])
        OR cluster_doc - ARRAY['system_identifier', 'data_directory', 'host', 'port'] <> '{}'::jsonb
        OR jsonb_typeof(cas_doc) IS DISTINCT FROM 'object'
        OR NOT (cas_doc ?& ARRAY['root', 'file_identity', 'nonce'])
        OR cas_doc - ARRAY['root', 'file_identity', 'nonce'] <> '{}'::jsonb
        OR jsonb_typeof(cas_doc->'root') IS DISTINCT FROM 'string'
        OR length(cas_doc->>'root') = 0
        OR jsonb_typeof(cas_doc->'file_identity') IS DISTINCT FROM 'string'
        OR length(cas_doc->>'file_identity') = 0
        OR jsonb_typeof(cas_doc->'nonce') IS DISTINCT FROM 'string'
        OR cas_doc->>'nonce' !~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'exact target resource identity document required'
            USING ERRCODE = '55000';
    END IF;

    -- Lock the gate row FIRST (matching release/ready/reconcile lock order)
    -- before verifying advisory barriers, writer roles, and database drain.
    SELECT * INTO STRICT gate FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE;

    IF platform.maintenance_release_holds_database_barrier_v2(expected_source_incarnation)
       IS NOT TRUE
       OR platform.maintenance_release_holds_database_barrier_v2(target_incarnation)
       IS NOT TRUE THEN
        RAISE EXCEPTION 'pre-acquired source and target database barriers required'
            USING ERRCODE = '55000';
    END IF;

    IF platform.maintenance_release_writer_role_state_v2(false) IS NOT TRUE
       OR EXISTS (
           SELECT 1 FROM pg_stat_activity
            WHERE datname = current_database() AND pid <> pg_backend_pid()
       )
       OR EXISTS (
           SELECT 1 FROM pg_prepared_xacts WHERE database = current_database()
       ) THEN
        RAISE EXCEPTION 'exact drained target writer roles required'
            USING ERRCODE = '55000';
    END IF;

    SELECT system_identifier, data_directory
      INTO STRICT actual_cluster, actual_data_dir
      FROM platform.maintenance_cluster_identity_v2();
    SELECT oid::text INTO STRICT actual_db_oid
      FROM pg_database WHERE datname = current_database();

    IF (
        jsonb_typeof(db_doc->'name') IS DISTINCT FROM 'string'
        OR jsonb_typeof(db_doc->'oid') IS DISTINCT FROM 'number'
        OR jsonb_typeof(db_doc->'app_role') IS DISTINCT FROM 'string'
        OR jsonb_typeof(cluster_doc->'system_identifier') IS DISTINCT FROM 'string'
        OR jsonb_typeof(cluster_doc->'data_directory') IS DISTINCT FROM 'string'
        OR jsonb_typeof(cluster_doc->'host') IS DISTINCT FROM 'string'
        OR jsonb_typeof(cluster_doc->'port') IS DISTINCT FROM 'number'
        OR db_doc->>'name' IS DISTINCT FROM current_database()
        OR db_doc->>'oid' IS DISTINCT FROM actual_db_oid
        OR db_doc->>'app_role' IS DISTINCT FROM 'ts_test'
        OR cluster_doc->>'system_identifier' IS DISTINCT FROM actual_cluster
        OR replace(lower(cluster_doc->>'data_directory'), '\', '/')
           IS DISTINCT FROM replace(lower(actual_data_dir), '\', '/')
        OR cluster_doc->>'host' IS DISTINCT FROM '127.0.0.1'
        OR cluster_doc->>'port' IS DISTINCT FROM '63372'
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'target resource identity does not match live restored target'
            USING ERRCODE = '55000';
    END IF;

    SELECT * INTO STRICT tail FROM platform.maintenance_events ORDER BY event_seq DESC LIMIT 1;

    IF (
        gate.gate_contract IS DISTINCT FROM 't18.personal-maintenance@2'
        OR gate.state IS DISTINCT FROM 'CLOSED'
        OR gate.runtime_session->>'state' NOT IN ('NONE', 'CLEAN')
        OR gate.resource_incarnation IS DISTINCT FROM expected_source_incarnation
        OR tail.resource_incarnation IS DISTINCT FROM expected_source_incarnation
        OR tail.event_seq IS DISTINCT FROM expected_source_tail_seq
        OR tail.event_hash IS DISTINCT FROM expected_source_tail_hash
        OR cluster_doc->>'system_identifier' IS NOT DISTINCT FROM gate.cluster_identity->>'system_identifier'
        OR replace(lower(cluster_doc->>'data_directory'), '\', '/')
           IS NOT DISTINCT FROM replace(lower(gate.cluster_identity->>'data_directory'), '\', '/')
        OR replace(lower(cas_doc->>'root'), '\', '/')
           IS NOT DISTINCT FROM replace(lower(gate.cas_root_identity->>'root'), '\', '/')
        OR cas_doc->>'file_identity' IS NOT DISTINCT FROM gate.cas_root_identity->>'file_identity'
        OR cas_doc->>'nonce' IS NOT DISTINCT FROM gate.cas_root_identity->>'nonce'
        OR target_incarnation::text IS NOT DISTINCT FROM gate.cas_root_identity->>'nonce'
        OR cas_doc->>'nonce' IS NOT DISTINCT FROM expected_source_incarnation::text
        OR EXISTS (
            SELECT 1 FROM platform.maintenance_events AS prior
             WHERE prior.resource_incarnation = target_incarnation
        )
    ) IS NOT FALSE THEN
        RAISE EXCEPTION 'restored gate or retained history tail does not match pinned source'
            USING ERRCODE = '55000';
    END IF;

    UPDATE platform.maintenance_gate
       SET state = 'CLOSED',
           epoch = 0,
           resource_incarnation = target_incarnation,
           database_identity = db_doc,
           cluster_identity = cluster_doc,
           cas_root_identity = cas_doc,
           operation_id = restore_operation_id,
           from_release_hash = NULL,
           to_release_hash = NULL,
           last_verified_hash = verification_receipt_sha256,
           runtime_session = jsonb_build_object(
               'nonce', NULL,
               'root_process_identity', NULL,
               'backend_identity', NULL,
               'start_epoch', NULL,
               'state', 'NONE',
               'outcome', NULL,
               'verification_hash', NULL
           ),
           actor = verified_principal,
           reason = 'controlled target restore generation rebind'
     WHERE gate_id = 1;

    INSERT INTO platform.maintenance_events (
        operation_id, gate_contract, event_kind, from_state, to_state,
        expected_epoch, actual_epoch, resource_incarnation, release_hash,
        evidence_sha256, log_sha256, result, actor, reason
    ) VALUES (
        restore_operation_id, gate.gate_contract, 'RESTORE_REBIND', 'CLOSED', 'CLOSED',
        0, 0, target_incarnation, NULL,
        verification_receipt_sha256, restore_intent_sha256, 'APPLIED',
        verified_principal, 'controlled target restore generation rebind'
    ) RETURNING event_hash INTO rebind_hash;

    RETURN rebind_hash;
END;
$fn$;

ALTER FUNCTION platform.maintenance_gate_identity_v2() OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_chain_event_v2() OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_require_event_v2() OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_require_release_owner_v2() OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb) OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_rebind_target_v2(uuid, bigint, text, uuid, jsonb, text, text, text)
    OWNER TO t18p_gate_owner;

REVOKE ALL ON FUNCTION
    platform.maintenance_gate_identity_v2(),
    platform.maintenance_chain_event_v2(),
    platform.maintenance_require_event_v2(),
    platform.maintenance_require_release_owner_v2(),
    platform.maintenance_rebind_target_v2(uuid, bigint, text, uuid, jsonb, text, text, text)
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;
REVOKE ALL ON FUNCTION platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb)
    FROM PUBLIC, ts_test, t18p_observer, t18p_operator;
GRANT EXECUTE ON FUNCTION platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb)
    TO t18p_session;
GRANT EXECUTE ON FUNCTION platform.maintenance_cluster_identity_v2()
    TO t18p_gate_owner;
