-- T18 P1 review candidate. Install only through an explicitly admitted resource.
-- This file has no Alembic revision and creates no roles, passwords or OPEN state.

CREATE TABLE platform.maintenance_gate (
    gate_id smallint PRIMARY KEY CHECK (gate_id = 1),
    gate_contract text NOT NULL CHECK (gate_contract = 't18.personal-maintenance@2'),
    state text NOT NULL CHECK (
        state IN ('OPEN', 'CLOSING', 'CLOSED', 'MIGRATING', 'VERIFYING', 'READY_TO_RELEASE')
    ),
    epoch bigint NOT NULL CHECK (epoch >= 0),
    resource_incarnation uuid NOT NULL,
    database_identity jsonb NOT NULL CHECK (jsonb_typeof(database_identity) = 'object'),
    cluster_identity jsonb NOT NULL CHECK (jsonb_typeof(cluster_identity) = 'object'),
    cas_root_identity jsonb NOT NULL CHECK (jsonb_typeof(cas_root_identity) = 'object'),
    operation_id uuid,
    from_release_hash text CHECK (from_release_hash ~ '^[0-9a-f]{64}$'),
    to_release_hash text CHECK (to_release_hash ~ '^[0-9a-f]{64}$'),
    last_verified_hash text CHECK (last_verified_hash ~ '^[0-9a-f]{64}$'),
    runtime_session jsonb NOT NULL,
    reason text NOT NULL CHECK (length(reason) > 0),
    actor text NOT NULL CHECK (length(actor) > 0),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK (
        state NOT IN ('OPEN', 'READY_TO_RELEASE')
        OR (operation_id IS NOT NULL AND to_release_hash IS NOT NULL
            AND last_verified_hash IS NOT NULL)
    ),
    CHECK ((
        jsonb_typeof(runtime_session) = 'object'
        AND runtime_session ?& ARRAY[
            'nonce', 'root_process_identity', 'backend_identity', 'start_epoch',
            'state', 'outcome', 'verification_hash'
        ]
        AND runtime_session - ARRAY[
            'nonce', 'root_process_identity', 'backend_identity', 'start_epoch',
            'state', 'outcome', 'verification_hash'
        ] = '{}'::jsonb
        AND (
            (runtime_session->>'state' = 'NONE'
             AND runtime_session->'nonce' = 'null'::jsonb
             AND runtime_session->'root_process_identity' = 'null'::jsonb
             AND runtime_session->'backend_identity' = 'null'::jsonb
             AND runtime_session->'start_epoch' = 'null'::jsonb
             AND runtime_session->'outcome' = 'null'::jsonb
             AND runtime_session->'verification_hash' = 'null'::jsonb)
            OR
            (runtime_session->>'state' IN ('ACTIVE', 'CLEAN')
             AND jsonb_typeof(runtime_session->'nonce') = 'string'
             AND jsonb_typeof(runtime_session->'root_process_identity') = 'object'
             AND jsonb_typeof(runtime_session->'backend_identity') = 'object'
             AND jsonb_typeof(runtime_session->'start_epoch') = 'number'
             AND (runtime_session->>'start_epoch')::bigint BETWEEN 0 AND epoch
             AND (
                 (runtime_session->>'state' = 'ACTIVE'
                  AND runtime_session->'outcome' = 'null'::jsonb
                  AND runtime_session->'verification_hash' = 'null'::jsonb)
                 OR
                 (runtime_session->>'state' = 'CLEAN'
                  AND (
                      (runtime_session->>'outcome' = 'COMPLETED'
                       AND runtime_session->'verification_hash' = 'null'::jsonb)
                      OR
                      (runtime_session->>'outcome' = 'RECONCILED'
                       AND runtime_session->>'verification_hash' ~ '^[0-9a-f]{64}$')
                  ))
             ))
        )
    ) IS TRUE)
);

CREATE TABLE platform.maintenance_events (
    event_seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id uuid NOT NULL UNIQUE DEFAULT pg_catalog.gen_random_uuid(),
    operation_id uuid NOT NULL,
    authorization_id uuid,
    gate_contract text NOT NULL CHECK (gate_contract = 't18.personal-maintenance@2'),
    event_kind text NOT NULL CHECK (event_kind IN (
        'INSTALL', 'STATE_TRANSITION', 'SESSION_BEGIN', 'SESSION_END',
        'SESSION_RECONCILED', 'REJECTION'
    )),
    from_state text CHECK (
        from_state IN ('OPEN', 'CLOSING', 'CLOSED', 'MIGRATING', 'VERIFYING', 'READY_TO_RELEASE')
    ),
    to_state text NOT NULL CHECK (
        to_state IN ('OPEN', 'CLOSING', 'CLOSED', 'MIGRATING', 'VERIFYING', 'READY_TO_RELEASE')
    ),
    expected_epoch bigint NOT NULL CHECK (expected_epoch >= 0),
    actual_epoch bigint NOT NULL CHECK (actual_epoch >= expected_epoch),
    resource_incarnation uuid NOT NULL,
    release_hash text CHECK (release_hash ~ '^[0-9a-f]{64}$'),
    evidence_sha256 text CHECK (evidence_sha256 ~ '^[0-9a-f]{64}$'),
    log_sha256 text CHECK (log_sha256 ~ '^[0-9a-f]{64}$'),
    result text NOT NULL CHECK (result IN ('APPLIED', 'REJECTED', 'UNKNOWN')),
    error_category text,
    actor text NOT NULL CHECK (length(actor) > 0),
    reason text NOT NULL CHECK (length(reason) > 0),
    recorded_at timestamptz NOT NULL,
    prev_event_hash text CHECK (prev_event_hash ~ '^[0-9a-f]{64}$'),
    event_hash text NOT NULL CHECK (event_hash ~ '^[0-9a-f]{64}$'),
    session_nonce uuid,
    root_process_identity jsonb,
    backend_identity jsonb,
    session_start_epoch bigint CHECK (session_start_epoch >= 0),
    CHECK (
        (event_kind IN ('SESSION_BEGIN', 'SESSION_END', 'SESSION_RECONCILED')
         AND session_nonce IS NOT NULL AND root_process_identity IS NOT NULL
         AND backend_identity IS NOT NULL AND session_start_epoch IS NOT NULL
         AND from_state IS NOT NULL AND from_state = to_state AND expected_epoch = actual_epoch)
        OR
        (event_kind NOT IN ('SESSION_BEGIN', 'SESSION_END', 'SESSION_RECONCILED')
         AND session_nonce IS NULL AND root_process_identity IS NULL
         AND backend_identity IS NULL AND session_start_epoch IS NULL)
    ),
    CHECK (event_kind <> 'STATE_TRANSITION' OR (
        from_state IS NOT NULL AND from_state <> to_state AND actual_epoch = expected_epoch + 1
    ))
);

CREATE UNIQUE INDEX maintenance_event_install ON platform.maintenance_events (resource_incarnation)
    WHERE result = 'APPLIED' AND event_kind = 'INSTALL';
CREATE UNIQUE INDEX maintenance_event_epoch
    ON platform.maintenance_events (resource_incarnation, actual_epoch)
    WHERE result = 'APPLIED' AND event_kind = 'STATE_TRANSITION';
CREATE UNIQUE INDEX maintenance_event_begin
    ON platform.maintenance_events (resource_incarnation, session_nonce)
    WHERE result = 'APPLIED' AND event_kind = 'SESSION_BEGIN';
CREATE UNIQUE INDEX maintenance_event_finish
    ON platform.maintenance_events (resource_incarnation, session_nonce)
    WHERE result = 'APPLIED' AND event_kind IN ('SESSION_END', 'SESSION_RECONCILED');
CREATE UNIQUE INDEX maintenance_event_authorization
    ON platform.maintenance_events (resource_incarnation, authorization_id)
    WHERE result = 'APPLIED' AND authorization_id IS NOT NULL;

CREATE FUNCTION platform.maintenance_reject_removal_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    RAISE EXCEPTION 'maintenance history cannot be removed' USING ERRCODE = '23514';
END;
$fn$;

CREATE TRIGGER maintenance_keep_gate
    BEFORE DELETE OR TRUNCATE ON platform.maintenance_gate FOR EACH STATEMENT
    EXECUTE FUNCTION platform.maintenance_reject_removal_v2();
CREATE TRIGGER maintenance_keep_events
    BEFORE UPDATE OR DELETE OR TRUNCATE ON platform.maintenance_events FOR EACH STATEMENT
    EXECUTE FUNCTION platform.maintenance_reject_removal_v2();

CREATE FUNCTION platform.maintenance_gate_identity_v2() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'CLOSED' OR NEW.epoch <> 0 OR NEW.runtime_session->>'state' <> 'NONE' THEN
            RAISE EXCEPTION 'new maintenance gate must start closed' USING ERRCODE = '23514';
        END IF;
    ELSIF ROW(NEW.gate_contract, NEW.resource_incarnation, NEW.database_identity,
              NEW.cluster_identity, NEW.cas_root_identity)
          IS DISTINCT FROM
          ROW(OLD.gate_contract, OLD.resource_incarnation, OLD.database_identity,
              OLD.cluster_identity, OLD.cas_root_identity)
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

CREATE TRIGGER maintenance_bind_gate
    BEFORE INSERT OR UPDATE ON platform.maintenance_gate FOR EACH ROW
    EXECUTE FUNCTION platform.maintenance_gate_identity_v2();

CREATE FUNCTION platform.maintenance_chain_event_v2() RETURNS trigger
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

CREATE TRIGGER maintenance_hash_event
    BEFORE INSERT ON platform.maintenance_events FOR EACH ROW
    EXECUTE FUNCTION platform.maintenance_chain_event_v2();

CREATE FUNCTION platform.maintenance_require_event_v2() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
    kind text;
    prior_state text;
    prior_epoch bigint;
BEGIN
    IF TG_OP = 'INSERT' THEN
        kind := 'INSTALL';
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

CREATE CONSTRAINT TRIGGER maintenance_require_event
    AFTER INSERT OR UPDATE ON platform.maintenance_gate
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION platform.maintenance_require_event_v2();

-- This one-way membership gives the non-login owner access to recorder statistics only.
-- Recorder and observer receive no membership in the owner and no broad stats role.
GRANT t18p_session TO t18p_gate_owner WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;
GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO t18p_gate_owner;

CREATE FUNCTION platform.maintenance_backend_v2(expected_identity jsonb)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    actual_start timestamptz;
    actual_db_oid oid;
    actual_cluster text;
BEGIN
    IF session_user <> 't18p_session'
       OR current_setting('transaction_isolation') <> 'read committed'
       OR current_setting('transaction_read_only') <> 'off' THEN
        RAISE EXCEPTION 'maintenance recorder requires a read committed writer'
            USING ERRCODE = '42501';
    END IF;
    SELECT backend_start, datid INTO STRICT actual_start, actual_db_oid
      FROM pg_catalog.pg_stat_activity WHERE pid = pg_backend_pid() AND usename = session_user;
    SELECT system_identifier::text INTO STRICT actual_cluster FROM pg_catalog.pg_control_system();
    IF actual_start IS NULL
       OR expected_identity->>'environment' IS DISTINCT FROM 'TEST'
       OR expected_identity#>>'{database,name}' IS DISTINCT FROM current_database()
       OR expected_identity#>>'{database,oid}' IS DISTINCT FROM actual_db_oid::text
       OR expected_identity#>>'{database,app_role}' IS DISTINCT FROM 'ts_test'
       OR expected_identity#>>'{cluster,system_identifier}' IS DISTINCT FROM actual_cluster
       OR expected_identity#>>'{cluster,host}' IS DISTINCT FROM host(inet_server_addr())
       OR inet_server_addr() IS NULL OR inet_server_addr() NOT IN ('127.0.0.1'::inet, '::1'::inet)
       OR expected_identity#>>'{cluster,port}' IS DISTINCT FROM inet_server_port()::text THEN
        RAISE EXCEPTION 'maintenance backend resource mismatch' USING ERRCODE = '42501';
    END IF;
    RETURN jsonb_build_object(
        'pid', pg_backend_pid(), 'started_at', actual_start, 'session_user', session_user,
        'database_oid', actual_db_oid::bigint, 'cluster_system_identifier', actual_cluster
    );
END;
$fn$;

CREATE FUNCTION platform.maintenance_recorder_live_v2() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC'
AS $fn$
    SELECT EXISTS (
        SELECT 1 FROM platform.maintenance_gate g
        JOIN pg_catalog.pg_stat_activity a
          ON a.pid = (g.runtime_session#>>'{backend_identity,pid}')::int
         AND a.backend_start = (g.runtime_session#>>'{backend_identity,started_at}')::timestamptz
         AND a.datid = (g.runtime_session#>>'{backend_identity,database_oid}')::oid
         AND a.usename = 't18p_session'
        WHERE g.gate_id = 1 AND g.runtime_session->>'state' = 'ACTIVE'
    );
$fn$;

CREATE FUNCTION platform.maintenance_bound_root_v2(gate platform.maintenance_gate, identity jsonb)
RETURNS boolean LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $fn$
    SELECT identity IS NOT DISTINCT FROM jsonb_build_object(
        'environment', 'TEST', 'incarnation', (gate).resource_incarnation,
        'database', (gate).database_identity, 'cluster', (gate).cluster_identity,
        'cas', (gate).cas_root_identity
    );
$fn$;

CREATE FUNCTION platform.maintenance_process_shape_v2(process jsonb)
RETURNS boolean LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $fn$
    SELECT (
        jsonb_typeof(process) = 'object'
        AND process ?& ARRAY['pid', 'started_at', 'principal', 'code_sha']
        AND process - ARRAY['pid', 'started_at', 'principal', 'code_sha'] = '{}'::jsonb
        AND jsonb_typeof(process->'pid') = 'number'
        AND process->>'pid' ~ '^[1-9][0-9]*$'
        AND jsonb_typeof(process->'started_at') = 'string'
        AND process->>'started_at' ~ '(Z|[+-][0-9]{2}:[0-9]{2})$'
        AND jsonb_typeof(process->'principal') = 'string'
        AND length(process->>'principal') > 0
        AND btrim(process->>'principal') = process->>'principal'
        AND jsonb_typeof(process->'code_sha') = 'string'
        AND process->>'code_sha' ~ '^[0-9a-f]{40}$'
    ) IS TRUE;
$fn$;

CREATE FUNCTION platform.maintenance_root_shape_v2(root jsonb)
RETURNS boolean LANGUAGE sql SET search_path = pg_catalog, pg_temp AS $fn$
    SELECT CASE WHEN jsonb_typeof(root->'workers') = 'array'
        AND platform.maintenance_process_shape_v2(root - 'workers') THEN (
            SELECT bool_and(
                       platform.maintenance_process_shape_v2(worker)
                       AND worker->>'pid' <> root->>'pid'
                   ) IS NOT FALSE
                   AND count(*) = count(DISTINCT worker->>'pid')
            FROM jsonb_array_elements(root->'workers') AS members(worker)
        ) ELSE FALSE END;
$fn$;

CREATE FUNCTION platform.session_begin_v2(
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
              AND e.event_kind = 'INSTALL' AND e.result = 'APPLIED'
        ) THEN
            RAISE EXCEPTION 'maintenance install evidence is missing' USING ERRCODE = '55000';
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

CREATE FUNCTION platform.session_end_v2(
    expected_identity jsonb, start_epoch bigint, nonce uuid, root_identity jsonb
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp SET TimeZone = 'UTC' AS $fn$
DECLARE
    gate platform.maintenance_gate%ROWTYPE;
    backend jsonb;
    active_session jsonb;
    written_hash text;
BEGIN
    backend := platform.maintenance_backend_v2(expected_identity);
    SELECT * INTO STRICT gate FROM platform.maintenance_gate WHERE gate_id = 1 FOR UPDATE;
    active_session := gate.runtime_session;
    IF NOT platform.maintenance_bound_root_v2(gate, expected_identity)
       OR active_session->>'state' <> 'ACTIVE'
       OR active_session->>'nonce' IS DISTINCT FROM nonce::text
       OR active_session->'root_process_identity' IS DISTINCT FROM root_identity
       OR active_session->'backend_identity' IS DISTINCT FROM backend
       OR (active_session->>'start_epoch')::bigint IS DISTINCT FROM start_epoch
       OR NOT EXISTS (
           SELECT 1 FROM platform.maintenance_events e
           WHERE e.resource_incarnation = gate.resource_incarnation
             AND e.event_kind = 'SESSION_BEGIN' AND e.result = 'APPLIED'
             AND e.session_nonce = nonce AND e.session_start_epoch = start_epoch
             AND e.root_process_identity = root_identity AND e.backend_identity = backend
             AND e.release_hash = gate.to_release_hash
       ) OR NOT ((
           (gate.state = 'OPEN' AND gate.epoch = start_epoch)
           OR (gate.state = 'CLOSING' AND gate.epoch = start_epoch + 1 AND EXISTS (
               SELECT 1 FROM platform.maintenance_events e
               WHERE e.resource_incarnation = gate.resource_incarnation
                 AND e.event_kind = 'STATE_TRANSITION' AND e.result = 'APPLIED'
                 AND e.operation_id = gate.operation_id
                 AND e.from_state = 'OPEN' AND e.to_state = 'CLOSING'
                 AND e.expected_epoch = start_epoch AND e.actual_epoch = gate.epoch
                 AND e.release_hash = gate.to_release_hash
           ))
       ) IS TRUE) THEN
        RAISE EXCEPTION 'maintenance session end evidence does not match'
            USING ERRCODE = '55000';
    END IF;
    UPDATE platform.maintenance_gate SET runtime_session =
        active_session || jsonb_build_object('state', 'CLEAN', 'outcome', 'COMPLETED')
      WHERE gate_id = 1;
    INSERT INTO platform.maintenance_events (
        operation_id, gate_contract, event_kind, from_state, to_state, expected_epoch,
        actual_epoch, resource_incarnation, release_hash, result, actor, reason,
        session_nonce, root_process_identity, backend_identity, session_start_epoch
    ) VALUES (
        gate.operation_id, gate.gate_contract, 'SESSION_END', gate.state, gate.state, gate.epoch,
        gate.epoch, gate.resource_incarnation, gate.to_release_hash, 'APPLIED', session_user,
        'recorder completed session', nonce, root_identity, backend, start_epoch
    ) RETURNING event_hash INTO written_hash;
    RETURN written_hash;
END;
$fn$;

GRANT USAGE ON SCHEMA platform TO t18p_gate_owner, t18p_session, t18p_observer, t18p_operator;
REVOKE CREATE ON SCHEMA platform FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;
ALTER TABLE platform.maintenance_gate OWNER TO t18p_gate_owner;
ALTER TABLE platform.maintenance_events OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_backend_v2(jsonb) OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_recorder_live_v2() OWNER TO t18p_gate_owner;
REVOKE ALL ON FUNCTION platform.maintenance_recorder_live_v2() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION platform.maintenance_recorder_live_v2() TO ts_test;
ALTER FUNCTION platform.maintenance_bound_root_v2(platform.maintenance_gate, jsonb)
    OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_process_shape_v2(jsonb) OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_root_shape_v2(jsonb) OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb) OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.session_end_v2(jsonb, bigint, uuid, jsonb) OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_reject_removal_v2() OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_gate_identity_v2() OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_require_event_v2() OWNER TO t18p_gate_owner;
ALTER FUNCTION platform.maintenance_chain_event_v2() OWNER TO t18p_gate_owner;
REVOKE ALL ON platform.maintenance_gate, platform.maintenance_events
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;
REVOKE ALL ON SEQUENCE platform.maintenance_events_event_seq_seq
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;
REVOKE ALL ON FUNCTION
    platform.maintenance_backend_v2(jsonb),
    platform.maintenance_bound_root_v2(platform.maintenance_gate, jsonb),
    platform.maintenance_process_shape_v2(jsonb),
    platform.maintenance_root_shape_v2(jsonb),
    platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb),
    platform.session_end_v2(jsonb, bigint, uuid, jsonb),
    platform.maintenance_reject_removal_v2(),
    platform.maintenance_gate_identity_v2(),
    platform.maintenance_chain_event_v2(),
    platform.maintenance_require_event_v2()
    FROM PUBLIC, ts_test, t18p_session, t18p_observer, t18p_operator;
GRANT SELECT ON platform.maintenance_gate, platform.maintenance_events TO ts_test, t18p_observer;
GRANT SELECT, INSERT, UPDATE ON platform.maintenance_gate TO t18p_operator;
GRANT SELECT, INSERT ON platform.maintenance_events TO t18p_operator;
GRANT USAGE ON SEQUENCE platform.maintenance_events_event_seq_seq TO t18p_operator;
GRANT EXECUTE ON FUNCTION
    platform.session_begin_v2(jsonb, bigint, text, uuid, jsonb),
    platform.session_end_v2(jsonb, bigint, uuid, jsonb)
    TO t18p_session;

-- Live cluster identity is installed by the existing dedicated TEST provisioner.
CREATE FUNCTION platform.maintenance_cluster_identity_v2()
RETURNS TABLE (system_identifier text, data_directory text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
    SELECT cluster.system_identifier::text, pg_catalog.current_setting('data_directory')
      FROM pg_catalog.pg_control_system() AS cluster;
$fn$;
REVOKE ALL ON FUNCTION platform.maintenance_cluster_identity_v2() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION platform.maintenance_cluster_identity_v2() TO ts_test, t18p_operator;

-- Disable only the registered application writers on an exact CLOSING resource.
CREATE FUNCTION platform.maintenance_disable_writers_v2(
    expected_epoch bigint, expected_resource uuid, expected_operation uuid
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
    gate platform.maintenance_gate;
BEGIN
    IF session_user <> 't18p_operator' OR current_database() <> 'ai_investment_test'
       OR host(inet_server_addr()) IS DISTINCT FROM '127.0.0.1' THEN
        RAISE EXCEPTION 'exact dedicated TEST operator required' USING ERRCODE = '42501';
    END IF;
    SELECT * INTO STRICT gate FROM platform.maintenance_gate WHERE gate_id=1 FOR UPDATE;
    IF gate.state <> 'CLOSING' OR gate.epoch IS DISTINCT FROM expected_epoch
       OR gate.resource_incarnation IS DISTINCT FROM expected_resource
       OR gate.operation_id IS DISTINCT FROM expected_operation
       OR gate.database_identity->>'app_role' IS DISTINCT FROM 'ts_test'
       OR gate.cluster_identity->>'system_identifier' IS DISTINCT FROM (
           SELECT control.system_identifier::text FROM pg_catalog.pg_control_system() AS control
       )
       OR gate.cluster_identity->>'port' IS DISTINCT FROM inet_server_port()::text THEN
        RAISE EXCEPTION 'exact CLOSING writer scope required' USING ERRCODE = '55000';
    END IF;
    ALTER ROLE ts_test NOLOGIN;
    ALTER ROLE t18p_session NOLOGIN;
    RETURN true;
END;
$fn$;
REVOKE ALL ON FUNCTION platform.maintenance_disable_writers_v2(bigint, uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION platform.maintenance_disable_writers_v2(bigint, uuid, uuid)
    TO t18p_operator;
