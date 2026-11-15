\restrict dbmate

-- Dumped from database version 16.15 (Debian 16.15-1.pgdg13+2)
-- Dumped by pg_dump version 18.6

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: auth; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA auth;


--
-- Name: SCHEMA auth; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA auth IS 'Users, sessions, OAuth data and encrypted secrets. Only scout_app can use this schema.';


--
-- Name: core; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA core;


--
-- Name: SCHEMA core; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA core IS 'Canonical data: sources, areas, listings, places, events, news, marks, reference layers and submissions.';


--
-- Name: jobs; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA jobs;


--
-- Name: SCHEMA jobs; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA jobs IS 'Providers, schedules, runs, the request ledger and the Procrastinate queue tables.';


--
-- Name: ops; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA ops;


--
-- Name: SCHEMA ops; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA ops IS 'Audit log, change sets, review list, MCP call log, notifications, outbox, settings and other operations tables.';


--
-- Name: raw; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA raw;


--
-- Name: SCHEMA raw; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA raw IS 'Raw source records. Raw data is immutable for the explorer.';


--
-- Name: pg_trgm; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;


--
-- Name: EXTENSION pg_trgm; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pg_trgm IS 'text similarity measurement and index searching based on trigrams';


--
-- Name: postgis; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;


--
-- Name: EXTENSION postgis; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION postgis IS 'PostGIS geometry and geography spatial types and functions';


--
-- Name: procrastinate_job_event_type; Type: TYPE; Schema: jobs; Owner: -
--

CREATE TYPE jobs.procrastinate_job_event_type AS ENUM (
    'deferred',
    'started',
    'deferred_for_retry',
    'failed',
    'succeeded',
    'cancelled',
    'abort_requested',
    'aborted',
    'scheduled',
    'retried'
);


--
-- Name: procrastinate_job_status; Type: TYPE; Schema: jobs; Owner: -
--

CREATE TYPE jobs.procrastinate_job_status AS ENUM (
    'todo',
    'doing',
    'succeeded',
    'failed',
    'cancelled',
    'aborting',
    'aborted'
);


--
-- Name: procrastinate_job_to_defer_v1; Type: TYPE; Schema: jobs; Owner: -
--

CREATE TYPE jobs.procrastinate_job_to_defer_v1 AS (
	queue_name character varying,
	task_name character varying,
	priority integer,
	lock text,
	queueing_lock text,
	args jsonb,
	scheduled_at timestamp with time zone
);


--
-- Name: note_target_check(); Type: FUNCTION; Schema: core; Owner: -
--

CREATE FUNCTION core.note_target_check() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  found boolean;
BEGIN
  CASE NEW.entity_type
    WHEN 'listing'   THEN SELECT EXISTS (SELECT 1 FROM core.listing   WHERE id = NEW.entity_id) INTO found;
    WHEN 'place'     THEN SELECT EXISTS (SELECT 1 FROM core.place     WHERE id = NEW.entity_id) INTO found;
    WHEN 'event'     THEN SELECT EXISTS (SELECT 1 FROM core.event     WHERE id = NEW.entity_id) INTO found;
    WHEN 'area'      THEN SELECT EXISTS (SELECT 1 FROM core.area      WHERE id = NEW.entity_id) INTO found;
    WHEN 'news_item' THEN SELECT EXISTS (SELECT 1 FROM core.news_item WHERE id = NEW.entity_id) INTO found;
    ELSE found := false;
  END CASE;
  IF NOT found THEN
    RAISE EXCEPTION 'The % with id % does not exist. The mark is refused.', NEW.entity_type, NEW.entity_id
      USING ERRCODE = 'foreign_key_violation';
  END IF;
  RETURN NEW;
END $$;


--
-- Name: FUNCTION note_target_check(); Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON FUNCTION core.note_target_check() IS 'Trigger function. It refuses a mark on a record that does not exist.';


--
-- Name: procrastinate_cancel_job_v1(bigint, boolean, boolean); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_cancel_job_v1(job_id bigint, abort boolean, delete_job boolean) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
    _job_id bigint;
BEGIN
    IF delete_job THEN
        DELETE FROM procrastinate_jobs
        WHERE id = job_id AND status = 'todo'
        RETURNING id INTO _job_id;
    END IF;
    IF _job_id IS NULL THEN
        IF abort THEN
            UPDATE procrastinate_jobs
            SET abort_requested = true,
                status = CASE status
                    WHEN 'todo' THEN 'cancelled'::procrastinate_job_status ELSE status
                END
            WHERE id = job_id AND status IN ('todo', 'doing')
            RETURNING id INTO _job_id;
        ELSE
            UPDATE procrastinate_jobs
            SET status = 'cancelled'::procrastinate_job_status
            WHERE id = job_id AND status = 'todo'
            RETURNING id INTO _job_id;
        END IF;
    END IF;
    RETURN _job_id;
END;
$$;


--
-- Name: procrastinate_defer_jobs_v1(jobs.procrastinate_job_to_defer_v1[]); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_defer_jobs_v1(jobs jobs.procrastinate_job_to_defer_v1[]) RETURNS bigint[]
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
    job_ids bigint[];
BEGIN
    WITH inserted_jobs AS (
        INSERT INTO procrastinate_jobs (queue_name, task_name, priority, lock, queueing_lock, args, scheduled_at)
        SELECT (job).queue_name,
               (job).task_name,
               (job).priority,
               (job).lock,
               (job).queueing_lock,
               (job).args,
               (job).scheduled_at
        FROM unnest(jobs) AS job
        RETURNING id
    )
    SELECT array_agg(id) FROM inserted_jobs INTO job_ids;

    RETURN job_ids;
END;
$$;


--
-- Name: procrastinate_defer_periodic_job_v2(character varying, character varying, character varying, character varying, integer, character varying, bigint, jsonb); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_defer_periodic_job_v2(_queue_name character varying, _lock character varying, _queueing_lock character varying, _task_name character varying, _priority integer, _periodic_id character varying, _defer_timestamp bigint, _args jsonb) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
	_job_id bigint;
	_defer_id bigint;
BEGIN
    INSERT
        INTO procrastinate_periodic_defers (task_name, periodic_id, defer_timestamp)
        VALUES (_task_name, _periodic_id, _defer_timestamp)
        ON CONFLICT DO NOTHING
        RETURNING id into _defer_id;

    IF _defer_id IS NULL THEN
        RETURN NULL;
    END IF;

    UPDATE procrastinate_periodic_defers
        SET job_id = (
            SELECT COALESCE((
                SELECT unnest(procrastinate_defer_jobs_v1(
                    ARRAY[
                        ROW(
                            _queue_name,
                            _task_name,
                            _priority,
                            _lock,
                            _queueing_lock,
                            _args,
                            NULL::timestamptz
                        )
                    ]::procrastinate_job_to_defer_v1[]
                ))
            ), NULL)
        )
        WHERE id = _defer_id
        RETURNING job_id INTO _job_id;

    DELETE
        FROM procrastinate_periodic_defers
        USING (
            SELECT id
            FROM procrastinate_periodic_defers
            WHERE procrastinate_periodic_defers.task_name = _task_name
            AND procrastinate_periodic_defers.periodic_id = _periodic_id
            AND procrastinate_periodic_defers.defer_timestamp < _defer_timestamp
            ORDER BY id
            FOR UPDATE
        ) to_delete
        WHERE procrastinate_periodic_defers.id = to_delete.id;

    RETURN _job_id;
END;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: procrastinate_jobs; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.procrastinate_jobs (
    id bigint NOT NULL,
    queue_name character varying(128) NOT NULL,
    task_name character varying(128) NOT NULL,
    priority integer DEFAULT 0 NOT NULL,
    lock text,
    queueing_lock text,
    args jsonb DEFAULT '{}'::jsonb NOT NULL,
    status jobs.procrastinate_job_status DEFAULT 'todo'::jobs.procrastinate_job_status NOT NULL,
    scheduled_at timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    abort_requested boolean DEFAULT false NOT NULL,
    worker_id bigint,
    CONSTRAINT check_not_todo_abort_requested CHECK ((NOT ((status = 'todo'::jobs.procrastinate_job_status) AND (abort_requested = true))))
);


--
-- Name: TABLE procrastinate_jobs; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.procrastinate_jobs IS 'Procrastinate: the job queue.';


--
-- Name: COLUMN procrastinate_jobs.id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.id IS 'Job id.';


--
-- Name: COLUMN procrastinate_jobs.queue_name; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.queue_name IS 'Queue name, for example interactive.';


--
-- Name: COLUMN procrastinate_jobs.task_name; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.task_name IS 'Task name.';


--
-- Name: COLUMN procrastinate_jobs.priority; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.priority IS 'Priority. A higher number runs first.';


--
-- Name: COLUMN procrastinate_jobs.lock; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.lock IS 'Lock key. Two jobs with the same lock do not run at the same time.';


--
-- Name: COLUMN procrastinate_jobs.queueing_lock; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.queueing_lock IS 'Queueing lock key. Only one job with this key can wait in the queue.';


--
-- Name: COLUMN procrastinate_jobs.args; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.args IS 'Task arguments as JSON.';


--
-- Name: COLUMN procrastinate_jobs.status; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.status IS 'Job status: todo, doing, succeeded, failed, cancelled, aborting or aborted.';


--
-- Name: COLUMN procrastinate_jobs.scheduled_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.scheduled_at IS 'Earliest start time. Null means now.';


--
-- Name: COLUMN procrastinate_jobs.attempts; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.attempts IS 'Count of attempts.';


--
-- Name: COLUMN procrastinate_jobs.abort_requested; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.abort_requested IS 'True if a person or code asked to abort the job.';


--
-- Name: COLUMN procrastinate_jobs.worker_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_jobs.worker_id IS 'Worker that runs the job.';


--
-- Name: procrastinate_fetch_job_v2(character varying[], bigint); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_fetch_job_v2(target_queue_names character varying[], p_worker_id bigint) RETURNS jobs.procrastinate_jobs
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
	found_jobs procrastinate_jobs;
BEGIN
    WITH candidate AS (
        SELECT jobs.*
            FROM procrastinate_jobs AS jobs
            WHERE
                -- reject the job if its lock has earlier or higher priority jobs
                NOT EXISTS (
                    SELECT 1
                        FROM procrastinate_jobs AS other_jobs
                        WHERE
                            jobs.lock IS NOT NULL
                            AND other_jobs.lock = jobs.lock
                            AND (
                                -- job with same lock is already running
                                other_jobs.status = 'doing'
                                OR
                                -- job with same lock is waiting and has higher priority (or same priority but was queued first)
                                (
                                    other_jobs.status = 'todo'
                                    AND (
                                        other_jobs.priority > jobs.priority
                                        OR (
                                        other_jobs.priority = jobs.priority
                                        AND other_jobs.id < jobs.id
                                        )
                                    )
                                )
                            )
                )
                AND jobs.status = 'todo'
                AND (target_queue_names IS NULL OR jobs.queue_name = ANY( target_queue_names ))
                AND (jobs.scheduled_at IS NULL OR jobs.scheduled_at <= now())
            ORDER BY jobs.priority DESC, jobs.id ASC LIMIT 1
            FOR UPDATE OF jobs SKIP LOCKED
    )
    UPDATE procrastinate_jobs
        SET status = 'doing', worker_id = p_worker_id
        FROM candidate
        WHERE procrastinate_jobs.id = candidate.id
        RETURNING procrastinate_jobs.* INTO found_jobs;

 RETURN found_jobs;
END;
$$;


--
-- Name: procrastinate_finish_job_v1(bigint, jobs.procrastinate_job_status, boolean); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_finish_job_v1(job_id bigint, end_status jobs.procrastinate_job_status, delete_job boolean) RETURNS void
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
    _job_id bigint;
BEGIN
    IF end_status NOT IN ('succeeded', 'failed', 'aborted') THEN
        RAISE 'End status should be either "succeeded", "failed" or "aborted" (job id: %)', job_id;
    END IF;
    IF delete_job THEN
        DELETE FROM procrastinate_jobs
        WHERE id = job_id AND status IN ('todo', 'doing')
        RETURNING id INTO _job_id;
    ELSE
        UPDATE procrastinate_jobs
        SET status = end_status,
            abort_requested = false,
            attempts = CASE status
                WHEN 'doing' THEN attempts + 1 ELSE attempts
            END
        WHERE id = job_id AND status IN ('todo', 'doing')
        RETURNING id INTO _job_id;
    END IF;
    IF _job_id IS NULL THEN
        RAISE 'Job was not found or not in "doing" or "todo" status (job id: %)', job_id;
    END IF;
END;
$$;


--
-- Name: procrastinate_notify_queue_abort_job_v1(); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_notify_queue_abort_job_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
    payload TEXT;
BEGIN
    SELECT json_build_object('type', 'abort_job_requested', 'job_id', NEW.id)::text INTO payload;
	PERFORM pg_notify('procrastinate_queue_v1#' || NEW.queue_name, payload);
	PERFORM pg_notify('procrastinate_any_queue_v1', payload);
	RETURN NEW;
END;
$$;


--
-- Name: procrastinate_notify_queue_job_inserted_v1(); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_notify_queue_job_inserted_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
    payload TEXT;
BEGIN
    SELECT json_build_object('type', 'job_inserted', 'job_id', NEW.id)::text INTO payload;
	PERFORM pg_notify('procrastinate_queue_v1#' || NEW.queue_name, payload);
	PERFORM pg_notify('procrastinate_any_queue_v1', payload);
	RETURN NEW;
END;
$$;


--
-- Name: procrastinate_prune_stalled_workers_v1(double precision); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_prune_stalled_workers_v1(seconds_since_heartbeat double precision) RETURNS TABLE(worker_id bigint)
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    RETURN QUERY
    DELETE FROM procrastinate_workers
    WHERE last_heartbeat < NOW() - (seconds_since_heartbeat || 'SECOND')::INTERVAL
    RETURNING procrastinate_workers.id;
END;
$$;


--
-- Name: procrastinate_register_worker_v1(); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_register_worker_v1() RETURNS TABLE(worker_id bigint)
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    RETURN QUERY
    INSERT INTO procrastinate_workers DEFAULT VALUES
    RETURNING procrastinate_workers.id;
END;
$$;


--
-- Name: procrastinate_retry_job_v1(bigint, timestamp with time zone, integer, character varying, character varying); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_retry_job_v1(job_id bigint, retry_at timestamp with time zone, new_priority integer, new_queue_name character varying, new_lock character varying) RETURNS void
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
    _job_id bigint;
    _abort_requested boolean;
BEGIN
    SELECT abort_requested FROM procrastinate_jobs
    WHERE id = job_id AND status = 'doing'
    FOR UPDATE
    INTO _abort_requested;
    IF _abort_requested THEN
        UPDATE procrastinate_jobs
        SET status = 'failed'::procrastinate_job_status
        WHERE id = job_id AND status = 'doing'
        RETURNING id INTO _job_id;
    ELSE
        UPDATE procrastinate_jobs
        SET status = 'todo'::procrastinate_job_status,
            attempts = attempts + 1,
            scheduled_at = retry_at,
            priority = COALESCE(new_priority, priority),
            queue_name = COALESCE(new_queue_name, queue_name),
            lock = COALESCE(new_lock, lock)
        WHERE id = job_id AND status = 'doing'
        RETURNING id INTO _job_id;
    END IF;

    IF _job_id IS NULL THEN
        RAISE 'Job was not found or not in "doing" status (job id: %)', job_id;
    END IF;
END;
$$;


--
-- Name: procrastinate_retry_job_v2(bigint, timestamp with time zone, integer, character varying, character varying); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_retry_job_v2(job_id bigint, retry_at timestamp with time zone, new_priority integer, new_queue_name character varying, new_lock character varying) RETURNS void
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
DECLARE
    _job_id bigint;
    _abort_requested boolean;
    _current_status procrastinate_job_status;
BEGIN
    SELECT status, abort_requested FROM procrastinate_jobs
    WHERE id = job_id AND status IN ('doing', 'failed')
    FOR UPDATE
    INTO _current_status, _abort_requested;
    IF _current_status = 'doing' AND _abort_requested THEN
        UPDATE procrastinate_jobs
        SET status = 'failed'::procrastinate_job_status
        WHERE id = job_id AND status = 'doing'
        RETURNING id INTO _job_id;
    ELSE
        UPDATE procrastinate_jobs
        SET status = 'todo'::procrastinate_job_status,
            attempts = attempts + 1,
            scheduled_at = retry_at,
            priority = COALESCE(new_priority, priority),
            queue_name = COALESCE(new_queue_name, queue_name),
            lock = COALESCE(new_lock, lock)
        WHERE id = job_id AND status IN ('doing', 'failed')
        RETURNING id INTO _job_id;
    END IF;

    IF _job_id IS NULL THEN
        RAISE 'Job was not found or has an invalid status to retry (job id: %)', job_id;
    END IF;

END;
$$;


--
-- Name: procrastinate_trigger_abort_requested_events_procedure_v1(); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_trigger_abort_requested_events_procedure_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    INSERT INTO procrastinate_events(job_id, type)
        VALUES (NEW.id, 'abort_requested'::procrastinate_job_event_type);
    RETURN NEW;
END;
$$;


--
-- Name: procrastinate_trigger_function_scheduled_events_v1(); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_trigger_function_scheduled_events_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    INSERT INTO procrastinate_events(job_id, type, at)
        VALUES (NEW.id, 'scheduled'::procrastinate_job_event_type, NEW.scheduled_at);

	RETURN NEW;
END;
$$;


--
-- Name: procrastinate_trigger_function_status_events_insert_v1(); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_trigger_function_status_events_insert_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    INSERT INTO procrastinate_events(job_id, type)
        VALUES (NEW.id, 'deferred'::procrastinate_job_event_type);
	RETURN NEW;
END;
$$;


--
-- Name: procrastinate_trigger_function_status_events_update_v1(); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_trigger_function_status_events_update_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    WITH t AS (
        SELECT CASE
            WHEN OLD.status = 'todo'::procrastinate_job_status
                AND NEW.status = 'doing'::procrastinate_job_status
                THEN 'started'::procrastinate_job_event_type
            WHEN OLD.status = 'doing'::procrastinate_job_status
                AND NEW.status = 'todo'::procrastinate_job_status
                THEN 'deferred_for_retry'::procrastinate_job_event_type
            WHEN OLD.status = 'doing'::procrastinate_job_status
                AND NEW.status = 'failed'::procrastinate_job_status
                THEN 'failed'::procrastinate_job_event_type
            WHEN OLD.status = 'doing'::procrastinate_job_status
                AND NEW.status = 'succeeded'::procrastinate_job_status
                THEN 'succeeded'::procrastinate_job_event_type
            WHEN OLD.status = 'todo'::procrastinate_job_status
                AND (
                    NEW.status = 'cancelled'::procrastinate_job_status
                    OR NEW.status = 'failed'::procrastinate_job_status
                    OR NEW.status = 'succeeded'::procrastinate_job_status
                )
                THEN 'cancelled'::procrastinate_job_event_type
            WHEN OLD.status = 'doing'::procrastinate_job_status
                AND NEW.status = 'aborted'::procrastinate_job_status
                THEN 'aborted'::procrastinate_job_event_type
            WHEN OLD.status = 'failed'::procrastinate_job_status
                AND NEW.status = 'todo'::procrastinate_job_status
                THEN 'retried'::procrastinate_job_event_type
            ELSE NULL
        END as event_type
    )
    INSERT INTO procrastinate_events(job_id, type)
        SELECT NEW.id, t.event_type
        FROM t
        WHERE t.event_type IS NOT NULL;
	RETURN NEW;
END;
$$;


--
-- Name: procrastinate_unlink_periodic_defers_v1(); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_unlink_periodic_defers_v1() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    UPDATE procrastinate_periodic_defers
    SET job_id = NULL
    WHERE job_id = OLD.id;
    RETURN OLD;
END;
$$;


--
-- Name: procrastinate_unregister_worker_v1(bigint); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_unregister_worker_v1(worker_id bigint) RETURNS void
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    DELETE FROM procrastinate_workers
    WHERE id = worker_id;
END;
$$;


--
-- Name: procrastinate_update_heartbeat_v1(bigint); Type: FUNCTION; Schema: jobs; Owner: -
--

CREATE FUNCTION jobs.procrastinate_update_heartbeat_v1(worker_id bigint) RETURNS void
    LANGUAGE plpgsql
    SET search_path TO 'jobs', 'public'
    AS $$
BEGIN
    UPDATE procrastinate_workers
    SET last_heartbeat = NOW()
    WHERE id = worker_id;
END;
$$;


--
-- Name: add_provenance_columns(regclass); Type: FUNCTION; Schema: ops; Owner: -
--

CREATE FUNCTION ops.add_provenance_columns(p_table regclass) RETURNS void
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $_$
DECLARE
  c record;
BEGIN
  EXECUTE format($sql$ALTER TABLE %s
    ADD COLUMN source_id     smallint    NOT NULL REFERENCES core.source(id),
    ADD COLUMN first_seen_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN last_seen_at  timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN last_run_id   bigint      REFERENCES jobs.run(id),
    ADD COLUMN created_at    timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN updated_at    timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN created_by    text        NOT NULL,
    ADD COLUMN updated_by    text        NOT NULL,
    ADD COLUMN field_source  jsonb       NOT NULL DEFAULT '{}',
    ADD COLUMN locked_fields text[]      NOT NULL DEFAULT '{}',
    ADD COLUMN hidden_at     timestamptz,
    ADD COLUMN hidden_by     text$sql$, p_table);
  FOR c IN SELECT * FROM (VALUES
    ('source_id',     'Source that created the row (core.source).'),
    ('first_seen_at', 'Time when a source or a person first supplied the row.'),
    ('last_seen_at',  'Time of the last sighting in a source. A pull with no change updates only this time.'),
    ('last_run_id',   'Last run that saw the row (jobs.run).'),
    ('created_at',    'Time when the row was created.'),
    ('updated_at',    'Time of the last change to a data column.'),
    ('created_by',    'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.'),
    ('updated_by',    'Actor text of the last change.'),
    ('field_source',  'Column name to source id of the current value. The merge step uses it with trust_rank.'),
    ('locked_fields', 'Columns that a person or an approved AI change set. A connector never replaces them.'),
    ('hidden_at',     'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.'),
    ('hidden_by',     'Actor text of the person or AI that hid the row.')
  ) AS v(col, txt) LOOP
    EXECUTE format('COMMENT ON COLUMN %s.%I IS %L', p_table, c.col, c.txt);
  END LOOP;
END $_$;


--
-- Name: FUNCTION add_provenance_columns(p_table regclass); Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON FUNCTION ops.add_provenance_columns(p_table regclass) IS 'Adds the standard provenance columns and their comments to a table. For migrations only.';


--
-- Name: app_user; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.app_user (
    id integer NOT NULL,
    username text NOT NULL,
    display_name text NOT NULL,
    role text NOT NULL,
    pw_hash text,
    pw_changed_at timestamp with time zone,
    totp_secret_enc bytea,
    totp_enrolled_at timestamp with time zone,
    last_login_at timestamp with time zone,
    disabled_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT app_user_check CHECK (((totp_secret_enc IS NULL) = (totp_enrolled_at IS NULL))),
    CONSTRAINT app_user_display_name_check CHECK (((length(display_name) >= 1) AND (length(display_name) <= 80))),
    CONSTRAINT app_user_role_check CHECK ((role = ANY (ARRAY['admin'::text, 'member'::text, 'agent'::text]))),
    CONSTRAINT app_user_username_check CHECK ((username ~ '^[a-z0-9_.-]{1,64}$'::text))
);


--
-- Name: TABLE app_user; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.app_user IS 'One row for each Scout user: the two persons (admin and member) and the agent user.';


--
-- Name: COLUMN app_user.id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.id IS 'User id. Actor text uses this id, for example user:1.';


--
-- Name: COLUMN app_user.username; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.username IS 'Login name in lower case.';


--
-- Name: COLUMN app_user.display_name; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.display_name IS 'Name that the UI and the chat show for this user.';


--
-- Name: COLUMN app_user.role; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.role IS 'Role: admin, member or agent. The agent role can use only the agent MCP path.';


--
-- Name: COLUMN app_user.pw_hash; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.pw_hash IS 'Password hash. New hashes use Argon2. Null for a user that cannot log in with a password.';


--
-- Name: COLUMN app_user.pw_changed_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.pw_changed_at IS 'Time of the last password change.';


--
-- Name: COLUMN app_user.totp_secret_enc; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.totp_secret_enc IS 'TOTP secret, encrypted with the secret store key. Null before the enroll.';


--
-- Name: COLUMN app_user.totp_enrolled_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.totp_enrolled_at IS 'Time of the TOTP enroll. Null before the enroll.';


--
-- Name: COLUMN app_user.last_login_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.last_login_at IS 'Time of the last successful login.';


--
-- Name: COLUMN app_user.disabled_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.disabled_at IS 'Time when the admin disabled the user. A disabled user cannot log in.';


--
-- Name: COLUMN app_user.created_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN app_user.updated_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.app_user.updated_at IS 'Time of the last change to the row.';


--
-- Name: app_user_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

ALTER TABLE auth.app_user ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME auth.app_user_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: login_attempt; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.login_attempt (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    kind text NOT NULL,
    user_id integer,
    name_hash bytea,
    client_ip inet,
    success boolean NOT NULL,
    CONSTRAINT login_attempt_kind_check CHECK ((kind = ANY (ARRAY['password'::text, 'totp'::text, 'recovery'::text, 'authorize'::text, 'token'::text, 'register'::text])))
);


--
-- Name: TABLE login_attempt; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.login_attempt IS 'Login and OAuth attempts for the rate limit. A job deletes old rows.';


--
-- Name: COLUMN login_attempt.id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.login_attempt.id IS 'Row id.';


--
-- Name: COLUMN login_attempt.at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.login_attempt.at IS 'Time of the attempt.';


--
-- Name: COLUMN login_attempt.kind; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.login_attempt.kind IS 'Step of the attempt: password, totp, recovery, authorize, token or register.';


--
-- Name: COLUMN login_attempt.user_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.login_attempt.user_id IS 'User of the attempt, if the name matched a user.';


--
-- Name: COLUMN login_attempt.name_hash; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.login_attempt.name_hash IS 'SHA-256 hash of the login name that was sent. The plain name is not stored.';


--
-- Name: COLUMN login_attempt.client_ip; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.login_attempt.client_ip IS 'Visitor address from the Cloudflare header.';


--
-- Name: COLUMN login_attempt.success; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.login_attempt.success IS 'True if the attempt succeeded.';


--
-- Name: login_attempt_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

ALTER TABLE auth.login_attempt ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME auth.login_attempt_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: oauth_client; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.oauth_client (
    id integer NOT NULL,
    client_id text NOT NULL,
    client_kind text DEFAULT 'mcp_other'::text NOT NULL,
    client_name text,
    redirect_uris text[] NOT NULL,
    token_auth_method text NOT NULL,
    client_secret_enc bytea,
    metadata_url text,
    rotate_refresh boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    disabled_at timestamp with time zone,
    CONSTRAINT oauth_client_check CHECK (((token_auth_method = 'none'::text) = (client_secret_enc IS NULL))),
    CONSTRAINT oauth_client_client_kind_check CHECK ((client_kind = ANY (ARRAY['claude'::text, 'gemini'::text, 'mcp_other'::text, 'agent'::text]))),
    CONSTRAINT oauth_client_metadata_url_check CHECK ((metadata_url ~ '^https://'::text)),
    CONSTRAINT oauth_client_redirect_uris_check CHECK (((cardinality(redirect_uris) >= 1) AND (cardinality(redirect_uris) <= 5))),
    CONSTRAINT oauth_client_token_auth_method_check CHECK ((token_auth_method = ANY (ARRAY['none'::text, 'client_secret_post'::text, 'client_secret_basic'::text])))
);


--
-- Name: TABLE oauth_client; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.oauth_client IS 'OAuth clients of the MCP server: Claude (CIMD), Gemini (manual client) and the agent connector.';


--
-- Name: COLUMN oauth_client.id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.id IS 'Row id.';


--
-- Name: COLUMN oauth_client.client_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.client_id IS 'OAuth client id. For Claude this is the CIMD document URL.';


--
-- Name: COLUMN oauth_client.client_kind; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.client_kind IS 'AI client kind. Scout sets it one time from the CIMD client id or the redirect URI, never from client_name.';


--
-- Name: COLUMN oauth_client.client_name; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.client_name IS 'Client name that the client sent. Display text only.';


--
-- Name: COLUMN oauth_client.redirect_uris; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.redirect_uris IS 'Exact redirect URIs. No prefix match.';


--
-- Name: COLUMN oauth_client.token_auth_method; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.token_auth_method IS 'Token endpoint authentication method.';


--
-- Name: COLUMN oauth_client.client_secret_enc; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.client_secret_enc IS 'Client secret, encrypted with the secret store key. Null for a public client.';


--
-- Name: COLUMN oauth_client.metadata_url; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.metadata_url IS 'CIMD metadata URL, if the client uses a Client ID Metadata Document.';


--
-- Name: COLUMN oauth_client.rotate_refresh; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.rotate_refresh IS 'True if each refresh gives a new refresh token. False for a Google redirect URI.';


--
-- Name: COLUMN oauth_client.created_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.created_at IS 'Time of the registration.';


--
-- Name: COLUMN oauth_client.disabled_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_client.disabled_at IS 'Time when the admin disabled the client.';


--
-- Name: oauth_client_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

ALTER TABLE auth.oauth_client ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME auth.oauth_client_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: oauth_code; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.oauth_code (
    code_hash bytea NOT NULL,
    client_id integer NOT NULL,
    user_id integer NOT NULL,
    redirect_uri text NOT NULL,
    scopes text[] NOT NULL,
    resource text NOT NULL,
    code_challenge text NOT NULL,
    code_challenge_method text DEFAULT 'S256'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    used_at timestamp with time zone,
    CONSTRAINT oauth_code_code_challenge_method_check CHECK ((code_challenge_method = 'S256'::text)),
    CONSTRAINT oauth_code_scopes_check CHECK ((scopes <@ ARRAY['scout:read'::text, 'scout:write'::text, 'mail:read'::text]))
);


--
-- Name: TABLE oauth_code; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.oauth_code IS 'OAuth authorization codes. Each code works one time and expires after 5 minutes (design value).';


--
-- Name: COLUMN oauth_code.code_hash; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.code_hash IS 'SHA-256 hash of the code.';


--
-- Name: COLUMN oauth_code.client_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.client_id IS 'OAuth client of the code.';


--
-- Name: COLUMN oauth_code.user_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.user_id IS 'User that approved the consent page.';


--
-- Name: COLUMN oauth_code.redirect_uri; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.redirect_uri IS 'Redirect URI of the authorization request.';


--
-- Name: COLUMN oauth_code.scopes; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.scopes IS 'Approved scopes: scout:read, scout:write, mail:read.';


--
-- Name: COLUMN oauth_code.resource; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.resource IS 'Resource value of the request, for example the /mcp URL.';


--
-- Name: COLUMN oauth_code.code_challenge; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.code_challenge IS 'PKCE code challenge.';


--
-- Name: COLUMN oauth_code.code_challenge_method; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.code_challenge_method IS 'PKCE method. Only S256.';


--
-- Name: COLUMN oauth_code.created_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.created_at IS 'Time when the code was issued.';


--
-- Name: COLUMN oauth_code.expires_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.expires_at IS 'Time when the code stops working.';


--
-- Name: COLUMN oauth_code.used_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_code.used_at IS 'Time when the client used the code.';


--
-- Name: oauth_token; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.oauth_token (
    id bigint NOT NULL,
    kind text NOT NULL,
    token_hash bytea NOT NULL,
    client_id integer NOT NULL,
    user_id integer NOT NULL,
    scopes text[] NOT NULL,
    resource text NOT NULL,
    parent_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    last_used_at timestamp with time zone,
    revoked_at timestamp with time zone,
    CONSTRAINT oauth_token_kind_check CHECK ((kind = ANY (ARRAY['access'::text, 'refresh'::text]))),
    CONSTRAINT oauth_token_scopes_check CHECK ((scopes <@ ARRAY['scout:read'::text, 'scout:write'::text, 'mail:read'::text]))
);


--
-- Name: TABLE oauth_token; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.oauth_token IS 'OAuth access tokens (1 hour) and refresh tokens (90 days). The table holds only hashes.';


--
-- Name: COLUMN oauth_token.id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.id IS 'Row id.';


--
-- Name: COLUMN oauth_token.kind; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.kind IS 'Token kind: access or refresh.';


--
-- Name: COLUMN oauth_token.token_hash; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.token_hash IS 'SHA-256 hash of the token.';


--
-- Name: COLUMN oauth_token.client_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.client_id IS 'OAuth client of the token.';


--
-- Name: COLUMN oauth_token.user_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.user_id IS 'Scout user of the token.';


--
-- Name: COLUMN oauth_token.scopes; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.scopes IS 'Granted scopes.';


--
-- Name: COLUMN oauth_token.resource; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.resource IS 'Resource URL that the token is valid for (/mcp or /mcp/agent).';


--
-- Name: COLUMN oauth_token.parent_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.parent_id IS 'Refresh token that gave this token. Null for a token from a code.';


--
-- Name: COLUMN oauth_token.created_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.created_at IS 'Time when the token was issued.';


--
-- Name: COLUMN oauth_token.expires_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.expires_at IS 'Time when the token stops working.';


--
-- Name: COLUMN oauth_token.last_used_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.last_used_at IS 'Time of the last request with the token.';


--
-- Name: COLUMN oauth_token.revoked_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.oauth_token.revoked_at IS 'Time when the token was revoked.';


--
-- Name: oauth_token_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

ALTER TABLE auth.oauth_token ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME auth.oauth_token_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: recovery_code; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.recovery_code (
    id bigint NOT NULL,
    user_id integer NOT NULL,
    code_hash text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    used_at timestamp with time zone
);


--
-- Name: TABLE recovery_code; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.recovery_code IS 'TOTP recovery codes. Each code works one time.';


--
-- Name: COLUMN recovery_code.id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.recovery_code.id IS 'Row id.';


--
-- Name: COLUMN recovery_code.user_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.recovery_code.user_id IS 'User that owns the code.';


--
-- Name: COLUMN recovery_code.code_hash; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.recovery_code.code_hash IS 'Hash of the recovery code. The plain code is shown to the user one time only.';


--
-- Name: COLUMN recovery_code.created_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.recovery_code.created_at IS 'Time when the code was created.';


--
-- Name: COLUMN recovery_code.used_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.recovery_code.used_at IS 'Time when the code was used. A used code does not work again.';


--
-- Name: recovery_code_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

ALTER TABLE auth.recovery_code ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME auth.recovery_code_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: secret; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.secret (
    key text NOT NULL,
    value_enc bytea NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text NOT NULL,
    CONSTRAINT secret_key_check CHECK ((key ~ '^[a-z0-9_.-]{1,64}$'::text))
);


--
-- Name: TABLE secret; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.secret IS 'Secret store. Each value is encrypted with the secret store key. No log shows a value.';


--
-- Name: COLUMN secret.key; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.secret.key IS 'Secret name, for example a provider key name.';


--
-- Name: COLUMN secret.value_enc; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.secret.value_enc IS 'Encrypted secret value.';


--
-- Name: COLUMN secret.updated_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.secret.updated_at IS 'Time of the last change.';


--
-- Name: COLUMN secret.updated_by; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.secret.updated_by IS 'Actor text of the last change.';


--
-- Name: session; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.session (
    id bigint NOT NULL,
    user_id integer NOT NULL,
    token_hash bytea NOT NULL,
    csrf_token_hash bytea,
    device_label text,
    mfa_passed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT session_device_label_check CHECK ((length(device_label) <= 120))
);


--
-- Name: TABLE session; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.session IS 'Login sessions. The cookie holds a random token. The table holds only its hash.';


--
-- Name: COLUMN session.id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.id IS 'Session id.';


--
-- Name: COLUMN session.user_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.user_id IS 'User of the session.';


--
-- Name: COLUMN session.token_hash; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.token_hash IS 'SHA-256 hash of the session token.';


--
-- Name: COLUMN session.csrf_token_hash; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.csrf_token_hash IS 'SHA-256 hash of the CSRF token of the session.';


--
-- Name: COLUMN session.device_label; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.device_label IS 'Device label that the user sees in the session list.';


--
-- Name: COLUMN session.mfa_passed_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.mfa_passed_at IS 'Time when the user passed the TOTP step. Null while the session waits for TOTP.';


--
-- Name: COLUMN session.created_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.created_at IS 'Time when the session started.';


--
-- Name: COLUMN session.last_seen_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.last_seen_at IS 'Time of the last request with the session.';


--
-- Name: COLUMN session.expires_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.expires_at IS 'Time when the session stops working.';


--
-- Name: COLUMN session.revoked_at; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.session.revoked_at IS 'Time when the user or the admin revoked the session.';


--
-- Name: session_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

ALTER TABLE auth.session ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME auth.session_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: area; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.area (
    id integer NOT NULL,
    slug text NOT NULL,
    name text NOT NULL,
    kind text NOT NULL,
    region text NOT NULL,
    parent_id integer,
    geom public.geography(MultiPolygon,4326) NOT NULL,
    label_point public.geography(Point,4326) GENERATED ALWAYS AS ((public.st_pointonsurface((geom)::public.geometry))::public.geography) STORED,
    tz text DEFAULT 'America/Denver'::text NOT NULL,
    collect boolean DEFAULT false NOT NULL,
    compare_default boolean DEFAULT false NOT NULL,
    block_m real,
    is_rule_area boolean DEFAULT false NOT NULL,
    source_id smallint NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    field_source jsonb DEFAULT '{}'::jsonb NOT NULL,
    locked_fields text[] DEFAULT '{}'::text[] NOT NULL,
    hidden_at timestamp with time zone,
    hidden_by text,
    CONSTRAINT area_block_m_check CHECK ((block_m > (0)::double precision)),
    CONSTRAINT area_check CHECK (((NOT is_rule_area) OR ((kind = 'group'::text) AND (block_m IS NOT NULL)))),
    CONSTRAINT area_kind_check CHECK ((kind = ANY (ARRAY['region'::text, 'county'::text, 'city'::text, 'township'::text, 'zip'::text, 'neighborhood'::text, 'district'::text, 'group'::text, 'custom'::text]))),
    CONSTRAINT area_region_check CHECK ((region = ANY (ARRAY['utah'::text, 'boise'::text]))),
    CONSTRAINT area_slug_check CHECK ((slug ~ '^[a-z0-9][a-z0-9-]{0,79}$'::text))
);


--
-- Name: TABLE area; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.area IS 'Areas as polygons: counties, cities, townships, ZIP areas, neighborhoods, groups and rule areas.';


--
-- Name: COLUMN area.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.id IS 'Area id.';


--
-- Name: COLUMN area.slug; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.slug IS 'Stable key, for example ut-salt-lake-county or id-boise-southeast.';


--
-- Name: COLUMN area.name; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.name IS 'Display name.';


--
-- Name: COLUMN area.kind; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.kind IS 'Area kind: region, county, city, township, zip, neighborhood, district, group or custom.';


--
-- Name: COLUMN area.region; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.region IS 'Region: utah or boise.';


--
-- Name: COLUMN area.parent_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.parent_id IS 'Parent area, for example the county of a city.';


--
-- Name: COLUMN area.geom; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.geom IS 'Area polygon (WGS 84).';


--
-- Name: COLUMN area.label_point; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.label_point IS 'Label point. PostgreSQL calculates it from the polygon.';


--
-- Name: COLUMN area.tz; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.tz IS 'Time zone of the area.';


--
-- Name: COLUMN area.collect; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.collect IS 'True if the connectors pull data for this area.';


--
-- Name: COLUMN area.compare_default; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.compare_default IS 'True if the compare view shows this area by default.';


--
-- Name: COLUMN area.block_m; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.block_m IS 'The "1 block" distance of a rule area, in meters (subsystem-area-intel.md 7.3).';


--
-- Name: COLUMN area.is_rule_area; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.is_rule_area IS 'True only on the rule-area rows of the cluster rule. These rows do not overlap.';


--
-- Name: COLUMN area.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.source_id IS 'Source that created the row (core.source).';


--
-- Name: COLUMN area.first_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.first_seen_at IS 'Time when a source or a person first supplied the row.';


--
-- Name: COLUMN area.last_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.last_seen_at IS 'Time of the last sighting in a source. A pull with no change updates only this time.';


--
-- Name: COLUMN area.last_run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.last_run_id IS 'Last run that saw the row (jobs.run).';


--
-- Name: COLUMN area.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN area.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.updated_at IS 'Time of the last change to a data column.';


--
-- Name: COLUMN area.created_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.created_by IS 'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.';


--
-- Name: COLUMN area.updated_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.updated_by IS 'Actor text of the last change.';


--
-- Name: COLUMN area.field_source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.field_source IS 'Column name to source id of the current value. The merge step uses it with trust_rank.';


--
-- Name: COLUMN area.locked_fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.locked_fields IS 'Columns that a person or an approved AI change set. A connector never replaces them.';


--
-- Name: COLUMN area.hidden_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.hidden_at IS 'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.';


--
-- Name: COLUMN area.hidden_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area.hidden_by IS 'Actor text of the person or AI that hid the row.';


--
-- Name: area_external_id; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.area_external_id (
    area_id integer NOT NULL,
    source_id smallint NOT NULL,
    external_id text NOT NULL
);


--
-- Name: TABLE area_external_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.area_external_id IS 'Ids that a source uses for an area, for example a Redfin region id or a Census GEOID.';


--
-- Name: COLUMN area_external_id.area_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_external_id.area_id IS 'Area (core.area).';


--
-- Name: COLUMN area_external_id.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_external_id.source_id IS 'Source that uses the id.';


--
-- Name: COLUMN area_external_id.external_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_external_id.external_id IS 'Id of the area in the source.';


--
-- Name: area_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.area ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.area_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: area_metric; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.area_metric (
    area_id integer NOT NULL,
    metric_key text NOT NULL,
    period_start date NOT NULL,
    source_id smallint NOT NULL,
    value numeric NOT NULL,
    run_id bigint,
    loaded_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE area_metric; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.area_metric IS 'Annual and static area measures. One row for each area, measure, period and source.';


--
-- Name: COLUMN area_metric.area_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_metric.area_id IS 'Area of the value.';


--
-- Name: COLUMN area_metric.metric_key; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_metric.metric_key IS 'Measure (core.metric_def).';


--
-- Name: COLUMN area_metric.period_start; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_metric.period_start IS 'First day of the period of the value.';


--
-- Name: COLUMN area_metric.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_metric.source_id IS 'Source of the value.';


--
-- Name: COLUMN area_metric.value; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_metric.value IS 'Value in the unit of the measure.';


--
-- Name: COLUMN area_metric.run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_metric.run_id IS 'Run that loaded the value.';


--
-- Name: COLUMN area_metric.loaded_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.area_metric.loaded_at IS 'Load time.';


--
-- Name: event; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.event (
    id bigint NOT NULL,
    title text NOT NULL,
    category text DEFAULT 'other'::text NOT NULL,
    starts_at timestamp with time zone NOT NULL,
    ends_at timestamp with time zone,
    all_day boolean DEFAULT false NOT NULL,
    tz text DEFAULT 'America/Denver'::text NOT NULL,
    venue_place_id bigint,
    venue_text text,
    geom public.geography(Point,4326),
    city_area_id integer,
    url text,
    ticket_urls text[] DEFAULT '{}'::text[] NOT NULL,
    image_url text,
    description text,
    series_key text,
    status text DEFAULT 'scheduled'::text NOT NULL,
    review_state text DEFAULT 'accepted'::text NOT NULL,
    source_id smallint NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    field_source jsonb DEFAULT '{}'::jsonb NOT NULL,
    locked_fields text[] DEFAULT '{}'::text[] NOT NULL,
    hidden_at timestamp with time zone,
    hidden_by text,
    CONSTRAINT event_category_check CHECK ((category = ANY (ARRAY['music'::text, 'sports'::text, 'theatre'::text, 'arts'::text, 'festival'::text, 'market'::text, 'family'::text, 'community'::text, 'other'::text]))),
    CONSTRAINT event_check CHECK (((ends_at IS NULL) OR (ends_at >= starts_at))),
    CONSTRAINT event_image_url_check CHECK ((image_url ~ '^https://'::text)),
    CONSTRAINT event_review_state_check CHECK ((review_state = ANY (ARRAY['unreviewed'::text, 'accepted'::text]))),
    CONSTRAINT event_status_check CHECK ((status = ANY (ARRAY['scheduled'::text, 'cancelled'::text, 'postponed'::text]))),
    CONSTRAINT event_url_check CHECK ((url ~ '^https?://'::text))
);


--
-- Name: TABLE event; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.event IS 'Events. One row can have raw records from more than one source.';


--
-- Name: COLUMN event.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.id IS 'Event id.';


--
-- Name: COLUMN event.title; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.title IS 'Title.';


--
-- Name: COLUMN event.category; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.category IS 'Category: music, sports, theatre, arts, festival, market, family, community or other.';


--
-- Name: COLUMN event.starts_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.starts_at IS 'Start time.';


--
-- Name: COLUMN event.ends_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.ends_at IS 'End time.';


--
-- Name: COLUMN event.all_day; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.all_day IS 'True for an event with no start time of day.';


--
-- Name: COLUMN event.tz; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.tz IS 'Time zone of the event.';


--
-- Name: COLUMN event.venue_place_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.venue_place_id IS 'Venue place (core.place).';


--
-- Name: COLUMN event.venue_text; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.venue_text IS 'Venue text of the source.';


--
-- Name: COLUMN event.geom; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.geom IS 'Location (WGS 84).';


--
-- Name: COLUMN event.city_area_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.city_area_id IS 'City area that contains the point.';


--
-- Name: COLUMN event.url; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.url IS 'Event page URL. Untrusted text from the source.';


--
-- Name: COLUMN event.ticket_urls; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.ticket_urls IS 'Ticket URLs.';


--
-- Name: COLUMN event.image_url; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.image_url IS 'Image URL of the source. Never a portal image.';


--
-- Name: COLUMN event.description; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.description IS 'Description. Untrusted text from the source. The AI treats it as data.';


--
-- Name: COLUMN event.series_key; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.series_key IS 'Key that repeated occurrences share. They share one map pin.';


--
-- Name: COLUMN event.status; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.status IS 'Status: scheduled, cancelled or postponed.';


--
-- Name: COLUMN event.review_state; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.review_state IS 'unreviewed for a row that the parser added, accepted for other rows.';


--
-- Name: COLUMN event.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.source_id IS 'Source that created the row (core.source).';


--
-- Name: COLUMN event.first_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.first_seen_at IS 'Time when a source or a person first supplied the row.';


--
-- Name: COLUMN event.last_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.last_seen_at IS 'Time of the last sighting in a source. A pull with no change updates only this time.';


--
-- Name: COLUMN event.last_run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.last_run_id IS 'Last run that saw the row (jobs.run).';


--
-- Name: COLUMN event.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN event.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.updated_at IS 'Time of the last change to a data column.';


--
-- Name: COLUMN event.created_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.created_by IS 'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.';


--
-- Name: COLUMN event.updated_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.updated_by IS 'Actor text of the last change.';


--
-- Name: COLUMN event.field_source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.field_source IS 'Column name to source id of the current value. The merge step uses it with trust_rank.';


--
-- Name: COLUMN event.locked_fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.locked_fields IS 'Columns that a person or an approved AI change set. A connector never replaces them.';


--
-- Name: COLUMN event.hidden_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.hidden_at IS 'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.';


--
-- Name: COLUMN event.hidden_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.event.hidden_by IS 'Actor text of the person or AI that hid the row.';


--
-- Name: event_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.event ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: listing; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.listing (
    id bigint NOT NULL,
    address_line text NOT NULL,
    unit text,
    city text,
    state character(2),
    postal_code text,
    county text,
    address_key text NOT NULL,
    geom public.geography(Point,4326) NOT NULL,
    city_area_id integer,
    zip_area_id integer,
    status text NOT NULL,
    status_detail text,
    list_price integer,
    list_date date,
    off_market_date date,
    beds smallint,
    baths numeric(3,1),
    sqft integer,
    lot_sqft integer,
    year_built smallint,
    property_type text,
    hoa_fee_monthly integer,
    mls_name text,
    mls_number text,
    listing_agent text,
    listing_office text,
    open_house_at timestamp with time zone,
    miss_count smallint DEFAULT 0 NOT NULL,
    source_id smallint NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    field_source jsonb DEFAULT '{}'::jsonb NOT NULL,
    locked_fields text[] DEFAULT '{}'::text[] NOT NULL,
    hidden_at timestamp with time zone,
    hidden_by text,
    is_builder_plan boolean DEFAULT false NOT NULL,
    listing_kind text,
    photo_count smallint DEFAULT 0 NOT NULL,
    detail_state text DEFAULT 'none'::text NOT NULL,
    in_band boolean DEFAULT true NOT NULL,
    price_known boolean GENERATED ALWAYS AS ((list_price IS NOT NULL)) STORED,
    CONSTRAINT listing_baths_check CHECK ((baths >= (0)::numeric)),
    CONSTRAINT listing_beds_check CHECK ((beds >= 0)),
    CONSTRAINT listing_builder_plan_kind CHECK (((NOT is_builder_plan) OR (listing_kind = 'builder_plan'::text))),
    CONSTRAINT listing_detail_state_check CHECK ((detail_state = ANY (ARRAY['none'::text, 'queued'::text, 'done'::text, 'skipped'::text, 'error'::text]))),
    CONSTRAINT listing_hoa_fee_monthly_check CHECK ((hoa_fee_monthly >= 0)),
    CONSTRAINT listing_in_band_needs_price CHECK ((in_band OR (list_price IS NOT NULL))),
    CONSTRAINT listing_list_price_check CHECK ((list_price >= 0)),
    CONSTRAINT listing_listing_kind_check CHECK ((listing_kind = ANY (ARRAY['mls'::text, 'builder_plan'::text, 'fsbo'::text, 'other'::text]))),
    CONSTRAINT listing_lot_sqft_check CHECK ((lot_sqft >= 0)),
    CONSTRAINT listing_photo_count_check CHECK ((photo_count >= 0)),
    CONSTRAINT listing_property_type_check CHECK ((property_type = ANY (ARRAY['single_family'::text, 'condo'::text, 'townhouse'::text, 'multi_family'::text, 'manufactured'::text, 'land'::text, 'other'::text]))),
    CONSTRAINT listing_sqft_check CHECK ((sqft >= 0)),
    CONSTRAINT listing_status_check CHECK ((status = ANY (ARRAY['active'::text, 'coming_soon'::text, 'pending'::text, 'off_market'::text, 'sold'::text, 'unknown'::text])))
);


--
-- Name: TABLE listing; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.listing IS 'One row for each home that is or was for sale. A relisted home keeps its row. The history is in core.listing_event.';


--
-- Name: COLUMN listing.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.id IS 'Listing id.';


--
-- Name: COLUMN listing.address_line; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.address_line IS 'Street address line.';


--
-- Name: COLUMN listing.unit; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.unit IS 'Unit number.';


--
-- Name: COLUMN listing.city; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.city IS 'City name from the source. Display text only. The area comes from the polygon.';


--
-- Name: COLUMN listing.state; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.state IS 'Two-letter state code.';


--
-- Name: COLUMN listing.postal_code; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.postal_code IS 'ZIP code.';


--
-- Name: COLUMN listing.county; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.county IS 'County name.';


--
-- Name: COLUMN listing.address_key; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.address_key IS 'Normalized street, unit and ZIP. Two sources match on this key and a distance of 30 m or less.';


--
-- Name: COLUMN listing.geom; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.geom IS 'Location of the home (WGS 84).';


--
-- Name: COLUMN listing.city_area_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.city_area_id IS 'City area that contains the point.';


--
-- Name: COLUMN listing.zip_area_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.zip_area_id IS 'ZIP area that contains the point.';


--
-- Name: COLUMN listing.status; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.status IS 'Status: active, coming_soon, pending, off_market, sold or unknown.';


--
-- Name: COLUMN listing.status_detail; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.status_detail IS 'Status words of the source.';


--
-- Name: COLUMN listing.list_price; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.list_price IS 'List price in USD. Null if the source gives no price or hides it.';


--
-- Name: COLUMN listing.list_date; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.list_date IS 'Date when the home was listed. Days on market is calculated from this date.';


--
-- Name: COLUMN listing.off_market_date; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.off_market_date IS 'Date when the home went off the market.';


--
-- Name: COLUMN listing.beds; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.beds IS 'Bedrooms.';


--
-- Name: COLUMN listing.baths; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.baths IS 'Bathrooms.';


--
-- Name: COLUMN listing.sqft; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.sqft IS 'Living area in square feet.';


--
-- Name: COLUMN listing.lot_sqft; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.lot_sqft IS 'Lot size in square feet.';


--
-- Name: COLUMN listing.year_built; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.year_built IS 'Year built.';


--
-- Name: COLUMN listing.property_type; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.property_type IS 'Property type: single_family, condo, townhouse, multi_family, manufactured, land or other.';


--
-- Name: COLUMN listing.hoa_fee_monthly; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.hoa_fee_monthly IS 'HOA fee each month in USD. Null means not given, not 0.';


--
-- Name: COLUMN listing.mls_name; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.mls_name IS 'Name of the MLS.';


--
-- Name: COLUMN listing.mls_number; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.mls_number IS 'MLS number.';


--
-- Name: COLUMN listing.listing_agent; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.listing_agent IS 'Listing agent name.';


--
-- Name: COLUMN listing.listing_office; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.listing_office IS 'Listing office name.';


--
-- Name: COLUMN listing.open_house_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.open_house_at IS 'Start of the next open house.';


--
-- Name: COLUMN listing.miss_count; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.miss_count IS 'Complete pulls in sequence with no row from the source. Two misses set off_market.';


--
-- Name: COLUMN listing.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.source_id IS 'Source that created the row (core.source).';


--
-- Name: COLUMN listing.first_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.first_seen_at IS 'Time when a source or a person first supplied the row.';


--
-- Name: COLUMN listing.last_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.last_seen_at IS 'Time of the last sighting in a source. A pull with no change updates only this time.';


--
-- Name: COLUMN listing.last_run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.last_run_id IS 'Last run that saw the row (jobs.run).';


--
-- Name: COLUMN listing.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN listing.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.updated_at IS 'Time of the last change to a data column.';


--
-- Name: COLUMN listing.created_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.created_by IS 'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.';


--
-- Name: COLUMN listing.updated_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.updated_by IS 'Actor text of the last change.';


--
-- Name: COLUMN listing.field_source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.field_source IS 'Column name to source id of the current value. The merge step uses it with trust_rank.';


--
-- Name: COLUMN listing.locked_fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.locked_fields IS 'Columns that a person or an approved AI change set. A connector never replaces them.';


--
-- Name: COLUMN listing.hidden_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.hidden_at IS 'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.';


--
-- Name: COLUMN listing.hidden_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.hidden_by IS 'Actor text of the person or AI that hid the row.';


--
-- Name: COLUMN listing.is_builder_plan; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.is_builder_plan IS 'True if the row is a builder floor plan or a ready-to-build plan, not a built home.';


--
-- Name: COLUMN listing.listing_kind; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.listing_kind IS 'Listing kind: mls, builder_plan, fsbo or other. Null if the source gives no kind.';


--
-- Name: COLUMN listing.photo_count; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.photo_count IS 'Count of photos in the last search result of the source.';


--
-- Name: COLUMN listing.detail_state; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.detail_state IS 'State of the detail request: none, queued, done, skipped or error.';


--
-- Name: COLUMN listing.in_band; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.in_band IS 'True if the price is in the owner price band (225,000 to 1,200,000 USD) or the price is not known. The default map hides false rows.';


--
-- Name: COLUMN listing.price_known; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing.price_known IS 'True if list_price has a value. False if the source gives no price or hides it. The database calculates this column.';


--
-- Name: listing_detail; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.listing_detail (
    listing_id bigint NOT NULL,
    description text,
    parcel_apn text,
    stories smallint,
    year_renovated smallint,
    tax_history jsonb,
    insurance_estimate integer,
    property_tax_rate numeric(6,4),
    schools jsonb,
    amenities jsonb,
    walk_score jsonb,
    mls_source_name text,
    mls_disclaimer text,
    fetched_at timestamp with time zone NOT NULL,
    raw_record_id bigint,
    source_id smallint NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    field_source jsonb DEFAULT '{}'::jsonb NOT NULL,
    locked_fields text[] DEFAULT '{}'::text[] NOT NULL,
    hidden_at timestamp with time zone,
    hidden_by text,
    CONSTRAINT listing_detail_insurance_estimate_check CHECK ((insurance_estimate >= 0)),
    CONSTRAINT listing_detail_property_tax_rate_check CHECK ((property_tax_rate >= (0)::numeric)),
    CONSTRAINT listing_detail_schools_check CHECK (((schools IS NULL) OR (jsonb_typeof(schools) = 'array'::text))),
    CONSTRAINT listing_detail_stories_check CHECK ((stories >= 0)),
    CONSTRAINT listing_detail_tax_history_check CHECK (((tax_history IS NULL) OR (jsonb_typeof(tax_history) = 'array'::text)))
);


--
-- Name: TABLE listing_detail; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.listing_detail IS 'Detail data of a listing. One row for each listing that had a detail request.';


--
-- Name: COLUMN listing_detail.listing_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.listing_id IS 'Listing of the detail data.';


--
-- Name: COLUMN listing_detail.description; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.description IS 'Marketing remarks of the listing, joined.';


--
-- Name: COLUMN listing_detail.parcel_apn; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.parcel_apn IS 'Parcel number (APN) from the public records.';


--
-- Name: COLUMN listing_detail.stories; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.stories IS 'Number of stories.';


--
-- Name: COLUMN listing_detail.year_renovated; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.year_renovated IS 'Year of the last renovation.';


--
-- Name: COLUMN listing_detail.tax_history; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.tax_history IS 'Tax history as a JSON list: year, taxes_due, land_value, improvement_value.';


--
-- Name: COLUMN listing_detail.insurance_estimate; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.insurance_estimate IS 'Home insurance estimate in USD each year. Redfin estimate. The method is not published.';


--
-- Name: COLUMN listing_detail.property_tax_rate; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.property_tax_rate IS 'Property tax rate from the source.';


--
-- Name: COLUMN listing_detail.schools; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.schools IS 'Schools that serve the home as a JSON list: name, grades, rating, distance_mi.';


--
-- Name: COLUMN listing_detail.amenities; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.amenities IS 'MLS amenity groups as key-value lists.';


--
-- Name: COLUMN listing_detail.walk_score; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.walk_score IS 'Walk score data of the source.';


--
-- Name: COLUMN listing_detail.mls_source_name; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.mls_source_name IS 'Name of the MLS that supplied the listing.';


--
-- Name: COLUMN listing_detail.mls_disclaimer; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.mls_disclaimer IS 'MLS disclaimer text. The UI shows it with the detail data.';


--
-- Name: COLUMN listing_detail.fetched_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.fetched_at IS 'Time of the detail request.';


--
-- Name: COLUMN listing_detail.raw_record_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.raw_record_id IS 'Raw record of the detail response (external_id redfin:<propertyId>:detail).';


--
-- Name: COLUMN listing_detail.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.source_id IS 'Source that created the row (core.source).';


--
-- Name: COLUMN listing_detail.first_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.first_seen_at IS 'Time when a source or a person first supplied the row.';


--
-- Name: COLUMN listing_detail.last_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.last_seen_at IS 'Time of the last sighting in a source. A pull with no change updates only this time.';


--
-- Name: COLUMN listing_detail.last_run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.last_run_id IS 'Last run that saw the row (jobs.run).';


--
-- Name: COLUMN listing_detail.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN listing_detail.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.updated_at IS 'Time of the last change to a data column.';


--
-- Name: COLUMN listing_detail.created_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.created_by IS 'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.';


--
-- Name: COLUMN listing_detail.updated_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.updated_by IS 'Actor text of the last change.';


--
-- Name: COLUMN listing_detail.field_source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.field_source IS 'Column name to source id of the current value. The merge step uses it with trust_rank.';


--
-- Name: COLUMN listing_detail.locked_fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.locked_fields IS 'Columns that a person or an approved AI change set. A connector never replaces them.';


--
-- Name: COLUMN listing_detail.hidden_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.hidden_at IS 'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.';


--
-- Name: COLUMN listing_detail.hidden_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_detail.hidden_by IS 'Actor text of the person or AI that hid the row.';


--
-- Name: listing_event; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.listing_event (
    id bigint NOT NULL,
    listing_id bigint NOT NULL,
    at timestamp with time zone NOT NULL,
    kind text NOT NULL,
    price integer,
    status text,
    detail jsonb,
    source_id smallint NOT NULL,
    run_id bigint,
    raw_record_id bigint,
    CONSTRAINT listing_event_kind_check CHECK ((kind = ANY (ARRAY['listed'::text, 'price_change'::text, 'status_change'::text, 'off_market'::text, 'relisted'::text, 'sold'::text, 'open_house'::text, 'alert'::text]))),
    CONSTRAINT listing_event_price_check CHECK ((price >= 0))
);


--
-- Name: TABLE listing_event; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.listing_event IS 'Listing history. A row exists only for a change: listed, price change, status change, off market, relisted, sold, open house or alert.';


--
-- Name: COLUMN listing_event.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.id IS 'Event id.';


--
-- Name: COLUMN listing_event.listing_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.listing_id IS 'Listing of the event.';


--
-- Name: COLUMN listing_event.at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.at IS 'Time of the event.';


--
-- Name: COLUMN listing_event.kind; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.kind IS 'Event kind.';


--
-- Name: COLUMN listing_event.price; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.price IS 'Price after the event, in USD.';


--
-- Name: COLUMN listing_event.status; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.status IS 'Status after the event.';


--
-- Name: COLUMN listing_event.detail; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.detail IS 'Other values of the event as JSON.';


--
-- Name: COLUMN listing_event.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.source_id IS 'Source of the event.';


--
-- Name: COLUMN listing_event.run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.run_id IS 'Run that wrote the event.';


--
-- Name: COLUMN listing_event.raw_record_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_event.raw_record_id IS 'Raw record that supplied the event.';


--
-- Name: listing_event_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.listing_event ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.listing_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: listing_external_id; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.listing_external_id (
    scheme text NOT NULL,
    external_id text NOT NULL,
    listing_id bigint NOT NULL,
    listing_ref text,
    portal_path text,
    CONSTRAINT listing_external_id_external_id_check CHECK ((external_id <> ''::text)),
    CONSTRAINT listing_external_id_portal_path_check CHECK (((portal_path IS NULL) OR (portal_path ~ '^/'::text))),
    CONSTRAINT listing_external_id_scheme_check CHECK ((scheme = ANY (ARRAY['redfin'::text, 'realtor'::text, 'mls'::text])))
);


--
-- Name: TABLE listing_external_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.listing_external_id IS 'Portal ids of a listing. One id scheme for each portal. RealtyAPI, HasData and a project collector write the same redfin ids.';


--
-- Name: COLUMN listing_external_id.scheme; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_external_id.scheme IS 'Id scheme: redfin, realtor or mls. The scheme names the portal, not the vendor.';


--
-- Name: COLUMN listing_external_id.external_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_external_id.external_id IS 'Id in the scheme. redfin: the propertyId. mls: <mls name>:<mls number>.';


--
-- Name: COLUMN listing_external_id.listing_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_external_id.listing_id IS 'Listing that has this id.';


--
-- Name: COLUMN listing_external_id.listing_ref; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_external_id.listing_ref IS 'Redfin listingId. The detail request needs it. A new value for the same propertyId is a relist.';


--
-- Name: COLUMN listing_external_id.portal_path; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_external_id.portal_path IS 'Portal path of the listing, for example /UT/Salt-Lake-City/.../home/91726399. A path only. The server never fetches it.';


--
-- Name: listing_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.listing ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.listing_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: listing_photo; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.listing_photo (
    listing_id bigint NOT NULL,
    seq smallint NOT NULL,
    url_medium text NOT NULL,
    url_large text,
    gone_at timestamp with time zone,
    source_id smallint NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    field_source jsonb DEFAULT '{}'::jsonb NOT NULL,
    locked_fields text[] DEFAULT '{}'::text[] NOT NULL,
    hidden_at timestamp with time zone,
    hidden_by text,
    CONSTRAINT listing_photo_seq_check CHECK ((seq >= 0)),
    CONSTRAINT listing_photo_url_large_check CHECK (((url_large IS NULL) OR (url_large ~ '^https://ssl\.cdn-redfin\.com/photo/'::text))),
    CONSTRAINT listing_photo_url_medium_check CHECK ((url_medium ~ '^https://ssl\.cdn-redfin\.com/photo/'::text))
);


--
-- Name: TABLE listing_photo; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.listing_photo IS 'Photo URLs of a listing. The app shows a photo only through the image proxy. The server never downloads a photo.';


--
-- Name: COLUMN listing_photo.listing_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.listing_id IS 'Listing of the photo.';


--
-- Name: COLUMN listing_photo.seq; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.seq IS 'Position of the photo. 0 is the cover photo.';


--
-- Name: COLUMN listing_photo.url_medium; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.url_medium IS 'Source URL of the medium photo. The UI never uses it directly. The explorer shows it as plain text only.';


--
-- Name: COLUMN listing_photo.url_large; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.url_large IS 'Source URL of the large photo. Same rules as url_medium.';


--
-- Name: COLUMN listing_photo.gone_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.gone_at IS 'Time when the source stopped listing this photo. A complete run sets it. The row stays.';


--
-- Name: COLUMN listing_photo.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.source_id IS 'Source that created the row (core.source).';


--
-- Name: COLUMN listing_photo.first_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.first_seen_at IS 'Time when a source or a person first supplied the row.';


--
-- Name: COLUMN listing_photo.last_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.last_seen_at IS 'Time of the last sighting in a source. A pull with no change updates only this time.';


--
-- Name: COLUMN listing_photo.last_run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.last_run_id IS 'Last run that saw the row (jobs.run).';


--
-- Name: COLUMN listing_photo.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN listing_photo.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.updated_at IS 'Time of the last change to a data column.';


--
-- Name: COLUMN listing_photo.created_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.created_by IS 'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.';


--
-- Name: COLUMN listing_photo.updated_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.updated_by IS 'Actor text of the last change.';


--
-- Name: COLUMN listing_photo.field_source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.field_source IS 'Column name to source id of the current value. The merge step uses it with trust_rank.';


--
-- Name: COLUMN listing_photo.locked_fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.locked_fields IS 'Columns that a person or an approved AI change set. A connector never replaces them.';


--
-- Name: COLUMN listing_photo.hidden_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.hidden_at IS 'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.';


--
-- Name: COLUMN listing_photo.hidden_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.listing_photo.hidden_by IS 'Actor text of the person or AI that hid the row.';


--
-- Name: market_stat; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.market_stat (
    id bigint NOT NULL,
    area_id integer NOT NULL,
    source_id smallint NOT NULL,
    period_kind text NOT NULL,
    period_start date NOT NULL,
    period_end date NOT NULL,
    median_list_price integer,
    median_sale_price integer,
    median_price_per_sqft numeric(8,2),
    homes_sold integer,
    new_listings integer,
    active_listings integer,
    months_of_supply numeric(6,2),
    median_days_on_market numeric(6,1),
    sale_to_list_ratio numeric(6,4),
    price_drops_share numeric(6,4),
    run_id bigint,
    loaded_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT market_stat_check CHECK ((period_end >= period_start)),
    CONSTRAINT market_stat_period_kind_check CHECK ((period_kind = ANY (ARRAY['week'::text, 'month'::text, 'quarter'::text, 'year'::text])))
);


--
-- Name: TABLE market_stat; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.market_stat IS 'Market numbers. One row for each area, source and period, with typed columns for 10 key measures.';


--
-- Name: COLUMN market_stat.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.id IS 'Row id.';


--
-- Name: COLUMN market_stat.area_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.area_id IS 'Area of the numbers.';


--
-- Name: COLUMN market_stat.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.source_id IS 'Source of the numbers.';


--
-- Name: COLUMN market_stat.period_kind; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.period_kind IS 'Period length: week, month, quarter or year.';


--
-- Name: COLUMN market_stat.period_start; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.period_start IS 'First day of the period.';


--
-- Name: COLUMN market_stat.period_end; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.period_end IS 'Last day of the period.';


--
-- Name: COLUMN market_stat.median_list_price; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.median_list_price IS 'Median list price in USD.';


--
-- Name: COLUMN market_stat.median_sale_price; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.median_sale_price IS 'Median sale price in USD.';


--
-- Name: COLUMN market_stat.median_price_per_sqft; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.median_price_per_sqft IS 'Median price for each square foot in USD.';


--
-- Name: COLUMN market_stat.homes_sold; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.homes_sold IS 'Count of homes sold.';


--
-- Name: COLUMN market_stat.new_listings; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.new_listings IS 'Count of new listings.';


--
-- Name: COLUMN market_stat.active_listings; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.active_listings IS 'Count of active listings (inventory).';


--
-- Name: COLUMN market_stat.months_of_supply; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.months_of_supply IS 'Months of supply.';


--
-- Name: COLUMN market_stat.median_days_on_market; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.median_days_on_market IS 'Median days on market.';


--
-- Name: COLUMN market_stat.sale_to_list_ratio; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.sale_to_list_ratio IS 'Average sale price divided by list price.';


--
-- Name: COLUMN market_stat.price_drops_share; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.price_drops_share IS 'Share of listings with a price drop, from 0 to 1.';


--
-- Name: COLUMN market_stat.run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.run_id IS 'Run that loaded the row.';


--
-- Name: COLUMN market_stat.loaded_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.market_stat.loaded_at IS 'Load time.';


--
-- Name: market_stat_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.market_stat ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.market_stat_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: metric_def; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.metric_def (
    key text NOT NULL,
    label text NOT NULL,
    unit text NOT NULL,
    source_id smallint,
    definition text NOT NULL,
    higher_is_better boolean,
    CONSTRAINT metric_def_key_check CHECK ((key ~ '^[a-z][a-z0-9_]{0,63}$'::text))
);


--
-- Name: TABLE metric_def; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.metric_def IS 'Definitions of area measures.';


--
-- Name: COLUMN metric_def.key; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.metric_def.key IS 'Measure key.';


--
-- Name: COLUMN metric_def.label; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.metric_def.label IS 'Display label.';


--
-- Name: COLUMN metric_def.unit; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.metric_def.unit IS 'Unit, for example USD, percent or days.';


--
-- Name: COLUMN metric_def.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.metric_def.source_id IS 'Usual source of the measure.';


--
-- Name: COLUMN metric_def.definition; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.metric_def.definition IS 'Definition text.';


--
-- Name: COLUMN metric_def.higher_is_better; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.metric_def.higher_is_better IS 'True if a higher value is better. Null if neither is better.';


--
-- Name: news_item; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.news_item (
    id bigint NOT NULL,
    url text NOT NULL,
    url_hash bytea NOT NULL,
    title text NOT NULL,
    publisher text,
    summary text,
    image_url text,
    category text,
    published_at timestamp with time zone,
    region text NOT NULL,
    source_id smallint NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    field_source jsonb DEFAULT '{}'::jsonb NOT NULL,
    locked_fields text[] DEFAULT '{}'::text[] NOT NULL,
    hidden_at timestamp with time zone,
    hidden_by text,
    CONSTRAINT news_item_image_url_check CHECK ((image_url ~ '^https://'::text)),
    CONSTRAINT news_item_region_check CHECK ((region = ANY (ARRAY['utah'::text, 'boise'::text]))),
    CONSTRAINT news_item_url_check CHECK ((url ~ '^https?://'::text))
);


--
-- Name: TABLE news_item; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.news_item IS 'News items for the feed.';


--
-- Name: COLUMN news_item.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.id IS 'News item id.';


--
-- Name: COLUMN news_item.url; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.url IS 'Article URL.';


--
-- Name: COLUMN news_item.url_hash; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.url_hash IS 'SHA-256 of the normalized URL.';


--
-- Name: COLUMN news_item.title; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.title IS 'Title.';


--
-- Name: COLUMN news_item.publisher; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.publisher IS 'Publisher name.';


--
-- Name: COLUMN news_item.summary; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.summary IS 'Summary. Untrusted text from the source. The AI treats it as data.';


--
-- Name: COLUMN news_item.image_url; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.image_url IS 'Image URL of the publisher.';


--
-- Name: COLUMN news_item.category; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.category IS 'Category of the item.';


--
-- Name: COLUMN news_item.published_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.published_at IS 'Publish time.';


--
-- Name: COLUMN news_item.region; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.region IS 'Region: utah or boise.';


--
-- Name: COLUMN news_item.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.source_id IS 'Source that created the row (core.source).';


--
-- Name: COLUMN news_item.first_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.first_seen_at IS 'Time when a source or a person first supplied the row.';


--
-- Name: COLUMN news_item.last_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.last_seen_at IS 'Time of the last sighting in a source. A pull with no change updates only this time.';


--
-- Name: COLUMN news_item.last_run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.last_run_id IS 'Last run that saw the row (jobs.run).';


--
-- Name: COLUMN news_item.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN news_item.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.updated_at IS 'Time of the last change to a data column.';


--
-- Name: COLUMN news_item.created_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.created_by IS 'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.';


--
-- Name: COLUMN news_item.updated_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.updated_by IS 'Actor text of the last change.';


--
-- Name: COLUMN news_item.field_source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.field_source IS 'Column name to source id of the current value. The merge step uses it with trust_rank.';


--
-- Name: COLUMN news_item.locked_fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.locked_fields IS 'Columns that a person or an approved AI change set. A connector never replaces them.';


--
-- Name: COLUMN news_item.hidden_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.hidden_at IS 'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.';


--
-- Name: COLUMN news_item.hidden_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.news_item.hidden_by IS 'Actor text of the person or AI that hid the row.';


--
-- Name: news_item_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.news_item ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.news_item_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: note; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.note (
    id bigint NOT NULL,
    entity_type text NOT NULL,
    entity_id bigint NOT NULL,
    author_user_id integer NOT NULL,
    via text NOT NULL,
    rating smallint,
    is_favorite boolean DEFAULT false NOT NULL,
    visited boolean DEFAULT false NOT NULL,
    want_to_go boolean DEFAULT false NOT NULL,
    dismissed boolean DEFAULT false NOT NULL,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT note_entity_type_check CHECK ((entity_type = ANY (ARRAY['listing'::text, 'place'::text, 'event'::text, 'area'::text, 'news_item'::text]))),
    CONSTRAINT note_rating_check CHECK (((rating >= 1) AND (rating <= 5))),
    CONSTRAINT note_rating_listing_only CHECK (((rating IS NULL) OR (entity_type = 'listing'::text))),
    CONSTRAINT note_via_check CHECK ((via = ANY (ARRAY['ui'::text, 'claude'::text, 'gemini'::text, 'mcp_other'::text, 'scout_parser'::text, 'migration'::text])))
);


--
-- Name: TABLE note; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.note IS 'Marks of one person on one record: favorite, rating, visited, want to go, not for us and tags. A connector never writes this table.';


--
-- Name: COLUMN note.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.id IS 'Row id.';


--
-- Name: COLUMN note.entity_type; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.entity_type IS 'Type of the marked record: listing, place, event, area or news_item.';


--
-- Name: COLUMN note.entity_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.entity_id IS 'Id of the marked record. A trigger refuses an id that does not exist.';


--
-- Name: COLUMN note.author_user_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.author_user_id IS 'Person that owns the marks.';


--
-- Name: COLUMN note.via; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.via IS 'Channel of the last change: ui, claude, gemini, mcp_other, scout_parser or migration.';


--
-- Name: COLUMN note.rating; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.rating IS 'Rating from 1 to 5. Allowed on a listing only.';


--
-- Name: COLUMN note.is_favorite; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.is_favorite IS 'True if the person marked the record as a favorite.';


--
-- Name: COLUMN note.visited; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.visited IS 'True if the person visited the record.';


--
-- Name: COLUMN note.want_to_go; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.want_to_go IS 'True if the person wants to go.';


--
-- Name: COLUMN note.dismissed; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.dismissed IS 'True if the person marked the record as "not for us".';


--
-- Name: COLUMN note.tags; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.tags IS 'Tags of the person.';


--
-- Name: COLUMN note.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN note.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.updated_at IS 'Time of the last change.';


--
-- Name: COLUMN note.deleted_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.note.deleted_at IS 'Time when the person removed all marks. The row stays for the undo.';


--
-- Name: note_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.note ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.note_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: place; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.place (
    id bigint NOT NULL,
    category text NOT NULL,
    name text NOT NULL,
    alt_names text[] DEFAULT '{}'::text[] NOT NULL,
    geom public.geography(Point,4326),
    address_line text,
    city text,
    state character(2),
    postal_code text,
    city_area_id integer,
    phone text,
    website text,
    opening_hours text,
    cuisine text[] DEFAULT '{}'::text[] NOT NULL,
    tags jsonb DEFAULT '{}'::jsonb NOT NULL,
    confidence real,
    google_place_id text,
    alcohol_licence text,
    age_21_only boolean,
    food_order_required boolean,
    status_overture text,
    status_overture_src text,
    status_overture_at date,
    status_osm text,
    status_osm_at date,
    fsq_date_closed date,
    status_user text,
    status_user_by text,
    status_user_at timestamp with time zone,
    status text GENERATED ALWAYS AS (
CASE
    WHEN (status_user IS NOT NULL) THEN status_user
    WHEN (status_osm = 'closed'::text) THEN 'closed'::text
    WHEN (fsq_date_closed IS NOT NULL) THEN 'closed'::text
    WHEN (status_overture = 'permanently_closed'::text) THEN 'closed'::text
    WHEN ((status_overture = ANY (ARRAY['open'::text, 'temporarily_closed'::text])) OR (status_osm = 'open'::text)) THEN 'open'::text
    ELSE 'unknown'::text
END) STORED NOT NULL,
    brand text,
    rule_area_id integer,
    duplicate_of bigint,
    geom_m public.geometry(Point,5070) GENERATED ALWAYS AS (public.st_transform((geom)::public.geometry, 5070)) STORED,
    review_state text DEFAULT 'accepted'::text NOT NULL,
    source_id smallint NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    field_source jsonb DEFAULT '{}'::jsonb NOT NULL,
    locked_fields text[] DEFAULT '{}'::text[] NOT NULL,
    hidden_at timestamp with time zone,
    hidden_by text,
    CONSTRAINT place_check CHECK (((status_user IS NULL) = (status_user_by IS NULL))),
    CONSTRAINT place_check1 CHECK ((duplicate_of IS DISTINCT FROM id)),
    CONSTRAINT place_confidence_check CHECK (((confidence >= (0)::double precision) AND (confidence <= (1)::double precision))),
    CONSTRAINT place_review_state_check CHECK ((review_state = ANY (ARRAY['unreviewed'::text, 'accepted'::text]))),
    CONSTRAINT place_status_osm_check CHECK ((status_osm = ANY (ARRAY['open'::text, 'closed'::text]))),
    CONSTRAINT place_status_overture_check CHECK ((status_overture = ANY (ARRAY['open'::text, 'permanently_closed'::text, 'temporarily_closed'::text, 'gone'::text]))),
    CONSTRAINT place_status_user_check CHECK ((status_user = ANY (ARRAY['open'::text, 'closed'::text]))),
    CONSTRAINT place_website_check CHECK ((website ~ '^https?://'::text))
);


--
-- Name: TABLE place; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.place IS 'Places: restaurants, coffee shops, bars, breweries, wineries, shopping, parks, campgrounds, venues and other places.';


--
-- Name: COLUMN place.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.id IS 'Place id.';


--
-- Name: COLUMN place.category; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.category IS 'Category (core.place_category). A manual category from a person or the AI is a locked field.';


--
-- Name: COLUMN place.name; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.name IS 'Name.';


--
-- Name: COLUMN place.alt_names; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.alt_names IS 'Other names of the place.';


--
-- Name: COLUMN place.geom; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.geom IS 'Location (WGS 84). Null only while a geocode job is pending.';


--
-- Name: COLUMN place.address_line; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.address_line IS 'Street address line.';


--
-- Name: COLUMN place.city; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.city IS 'City name.';


--
-- Name: COLUMN place.state; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.state IS 'Two-letter state code.';


--
-- Name: COLUMN place.postal_code; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.postal_code IS 'ZIP code.';


--
-- Name: COLUMN place.city_area_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.city_area_id IS 'City area that contains the point.';


--
-- Name: COLUMN place.phone; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.phone IS 'Phone number.';


--
-- Name: COLUMN place.website; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.website IS 'Website URL.';


--
-- Name: COLUMN place.opening_hours; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.opening_hours IS 'Opening hours in OpenStreetMap syntax.';


--
-- Name: COLUMN place.cuisine; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.cuisine IS 'Cuisine values.';


--
-- Name: COLUMN place.tags; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.tags IS 'Other source tags as JSON.';


--
-- Name: COLUMN place.confidence; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.confidence IS 'Source confidence from 0 to 1.';


--
-- Name: COLUMN place.google_place_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.google_place_id IS 'Google place id. Google permits storage of the id only.';


--
-- Name: COLUMN place.alcohol_licence; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.alcohol_licence IS 'Utah alcohol licence type.';


--
-- Name: COLUMN place.age_21_only; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.age_21_only IS 'True if only persons aged 21 or more can enter.';


--
-- Name: COLUMN place.food_order_required; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.food_order_required IS 'True if a guest must order food with alcohol.';


--
-- Name: COLUMN place.status_overture; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status_overture IS 'Status vote of Overture: open, permanently_closed, temporarily_closed or gone.';


--
-- Name: COLUMN place.status_overture_src; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status_overture_src IS 'Overture dataset that set the status vote.';


--
-- Name: COLUMN place.status_overture_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status_overture_at IS 'Date of the Overture status vote.';


--
-- Name: COLUMN place.status_osm; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status_osm IS 'Status vote of OpenStreetMap: open or closed.';


--
-- Name: COLUMN place.status_osm_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status_osm_at IS 'OSM edit time or check_date of the vote.';


--
-- Name: COLUMN place.fsq_date_closed; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.fsq_date_closed IS 'Foursquare closed date. Only when Foursquare is loaded.';


--
-- Name: COLUMN place.status_user; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status_user IS 'Status vote of a person or an accepted AI submission: open or closed. It wins over each other vote.';


--
-- Name: COLUMN place.status_user_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status_user_by IS 'Actor text of the person status vote.';


--
-- Name: COLUMN place.status_user_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status_user_at IS 'Time of the person status vote.';


--
-- Name: COLUMN place.status; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.status IS 'Open status: open, closed or unknown. PostgreSQL calculates it from the votes (subsystem-area-intel.md 6.6).';


--
-- Name: COLUMN place.brand; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.brand IS 'Brand name. Null means not a chain.';


--
-- Name: COLUMN place.rule_area_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.rule_area_id IS 'Rule area that contains the point. Null outside all rule areas. Such a place is not in a cluster.';


--
-- Name: COLUMN place.duplicate_of; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.duplicate_of IS 'Kept place of a duplicate pair. The duplicate merge also sets hidden_at on this row.';


--
-- Name: COLUMN place.geom_m; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.geom_m IS 'Location in meters (EPSG 5070) for the cluster rule. PostgreSQL calculates it from geom.';


--
-- Name: COLUMN place.review_state; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.review_state IS 'unreviewed for a row that the parser added, accepted for other rows. An unreviewed place is not in a cluster.';


--
-- Name: COLUMN place.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.source_id IS 'Source that created the row (core.source).';


--
-- Name: COLUMN place.first_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.first_seen_at IS 'Time when a source or a person first supplied the row.';


--
-- Name: COLUMN place.last_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.last_seen_at IS 'Time of the last sighting in a source. A pull with no change updates only this time.';


--
-- Name: COLUMN place.last_run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.last_run_id IS 'Last run that saw the row (jobs.run).';


--
-- Name: COLUMN place.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN place.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.updated_at IS 'Time of the last change to a data column.';


--
-- Name: COLUMN place.created_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.created_by IS 'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.';


--
-- Name: COLUMN place.updated_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.updated_by IS 'Actor text of the last change.';


--
-- Name: COLUMN place.field_source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.field_source IS 'Column name to source id of the current value. The merge step uses it with trust_rank.';


--
-- Name: COLUMN place.locked_fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.locked_fields IS 'Columns that a person or an approved AI change set. A connector never replaces them.';


--
-- Name: COLUMN place.hidden_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.hidden_at IS 'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.';


--
-- Name: COLUMN place.hidden_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place.hidden_by IS 'Actor text of the person or AI that hid the row.';


--
-- Name: place_category; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.place_category (
    key text NOT NULL,
    label text NOT NULL,
    layer_group text NOT NULL,
    icon text NOT NULL,
    sort smallint DEFAULT 100 NOT NULL,
    CONSTRAINT place_category_key_check CHECK ((key ~ '^[a-z][a-z0-9_]{0,31}$'::text)),
    CONSTRAINT place_category_layer_group_check CHECK ((layer_group = ANY (ARRAY['daily_life'::text, 'outdoors'::text, 'events'::text])))
);


--
-- Name: TABLE place_category; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.place_category IS 'Controlled list of place categories.';


--
-- Name: COLUMN place_category.key; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place_category.key IS 'Category key, for example restaurant or campground.';


--
-- Name: COLUMN place_category.label; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place_category.label IS 'Display label.';


--
-- Name: COLUMN place_category.layer_group; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place_category.layer_group IS 'Map layer group: daily_life, outdoors or events.';


--
-- Name: COLUMN place_category.icon; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place_category.icon IS 'Icon key of the map style.';


--
-- Name: COLUMN place_category.sort; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.place_category.sort IS 'Sort order in lists. A low number comes first.';


--
-- Name: place_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.place ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.place_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ref_feature; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.ref_feature (
    id bigint NOT NULL,
    layer_key text NOT NULL,
    external_id text NOT NULL,
    name text,
    geom public.geography(Geometry,4326) NOT NULL,
    properties jsonb DEFAULT '{}'::jsonb NOT NULL,
    source_id smallint NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    field_source jsonb DEFAULT '{}'::jsonb NOT NULL,
    locked_fields text[] DEFAULT '{}'::text[] NOT NULL,
    hidden_at timestamp with time zone,
    hidden_by text
);


--
-- Name: TABLE ref_feature; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.ref_feature IS 'One row for each feature of a reference layer.';


--
-- Name: COLUMN ref_feature.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.id IS 'Feature id.';


--
-- Name: COLUMN ref_feature.layer_key; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.layer_key IS 'Layer of the feature (core.ref_layer).';


--
-- Name: COLUMN ref_feature.external_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.external_id IS 'Id of the feature in the source.';


--
-- Name: COLUMN ref_feature.name; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.name IS 'Feature name.';


--
-- Name: COLUMN ref_feature.geom; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.geom IS 'Feature geometry (WGS 84).';


--
-- Name: COLUMN ref_feature.properties; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.properties IS 'Other source attributes as JSON.';


--
-- Name: COLUMN ref_feature.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.source_id IS 'Source that created the row (core.source).';


--
-- Name: COLUMN ref_feature.first_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.first_seen_at IS 'Time when a source or a person first supplied the row.';


--
-- Name: COLUMN ref_feature.last_seen_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.last_seen_at IS 'Time of the last sighting in a source. A pull with no change updates only this time.';


--
-- Name: COLUMN ref_feature.last_run_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.last_run_id IS 'Last run that saw the row (jobs.run).';


--
-- Name: COLUMN ref_feature.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN ref_feature.updated_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.updated_at IS 'Time of the last change to a data column.';


--
-- Name: COLUMN ref_feature.created_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.created_by IS 'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.';


--
-- Name: COLUMN ref_feature.updated_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.updated_by IS 'Actor text of the last change.';


--
-- Name: COLUMN ref_feature.field_source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.field_source IS 'Column name to source id of the current value. The merge step uses it with trust_rank.';


--
-- Name: COLUMN ref_feature.locked_fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.locked_fields IS 'Columns that a person or an approved AI change set. A connector never replaces them.';


--
-- Name: COLUMN ref_feature.hidden_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.hidden_at IS 'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.';


--
-- Name: COLUMN ref_feature.hidden_by; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_feature.hidden_by IS 'Actor text of the person or AI that hid the row.';


--
-- Name: ref_feature_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.ref_feature ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.ref_feature_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ref_layer; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.ref_layer (
    key text NOT NULL,
    name text NOT NULL,
    layer_group text NOT NULL,
    source_id smallint NOT NULL,
    refresh_interval interval,
    attribution text,
    map_style jsonb DEFAULT '{}'::jsonb NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    CONSTRAINT ref_layer_key_check CHECK ((key ~ '^[a-z][a-z0-9_]{0,63}$'::text)),
    CONSTRAINT ref_layer_layer_group_check CHECK ((layer_group = ANY (ARRAY['transit'::text, 'hazard'::text, 'boundary'::text, 'school'::text, 'other'::text])))
);


--
-- Name: TABLE ref_layer; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.ref_layer IS 'One row for each static overlay layer, for example rail lines, fault lines, flood zones or school districts.';


--
-- Name: COLUMN ref_layer.key; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_layer.key IS 'Layer key.';


--
-- Name: COLUMN ref_layer.name; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_layer.name IS 'Display name.';


--
-- Name: COLUMN ref_layer.layer_group; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_layer.layer_group IS 'Layer group: transit, hazard, boundary, school or other.';


--
-- Name: COLUMN ref_layer.source_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_layer.source_id IS 'Source of the layer.';


--
-- Name: COLUMN ref_layer.refresh_interval; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_layer.refresh_interval IS 'Time between two refreshes. Null for a layer that does not change.';


--
-- Name: COLUMN ref_layer.attribution; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_layer.attribution IS 'Attribution text. The map shows it with the layer.';


--
-- Name: COLUMN ref_layer.map_style; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_layer.map_style IS 'Map style of the layer as JSON.';


--
-- Name: COLUMN ref_layer.enabled; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.ref_layer.enabled IS 'True if the map offers the layer.';


--
-- Name: source; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.source (
    id smallint NOT NULL,
    slug text NOT NULL,
    name text NOT NULL,
    kind text NOT NULL,
    provider_key text,
    licence text,
    attribution text,
    terms_url text,
    storage_rule text DEFAULT 'store'::text NOT NULL,
    retention_days integer,
    trust_rank smallint DEFAULT 50 NOT NULL,
    CONSTRAINT source_check CHECK (((storage_rule = 'expire'::text) = (retention_days IS NOT NULL))),
    CONSTRAINT source_kind_check CHECK ((kind = ANY (ARRAY['api'::text, 'feed'::text, 'file'::text, 'mail'::text, 'ai'::text, 'user'::text, 'import'::text]))),
    CONSTRAINT source_retention_days_check CHECK ((retention_days > 0)),
    CONSTRAINT source_slug_check CHECK ((slug ~ '^[a-z0-9][a-z0-9_-]{0,63}$'::text)),
    CONSTRAINT source_storage_rule_check CHECK ((storage_rule = ANY (ARRAY['store'::text, 'id_only'::text, 'expire'::text]))),
    CONSTRAINT source_terms_url_check CHECK ((terms_url ~ '^https?://'::text))
);


--
-- Name: TABLE source; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.source IS 'One row for each data source: connectors, persons, AI clients and the legacy import.';


--
-- Name: COLUMN source.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.id IS 'Source id.';


--
-- Name: COLUMN source.slug; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.slug IS 'Source slug, for example realtyapi-redfin, user, ai-claude or legacy-redfin.';


--
-- Name: COLUMN source.name; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.name IS 'Display name.';


--
-- Name: COLUMN source.kind; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.kind IS 'Source kind: api, feed, file, mail, ai, user or import.';


--
-- Name: COLUMN source.provider_key; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.provider_key IS 'Provider that fetches the data. Null for ai, user and import sources.';


--
-- Name: COLUMN source.licence; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.licence IS 'Licence of the data.';


--
-- Name: COLUMN source.attribution; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.attribution IS 'Attribution text. The UI shows it next to the data.';


--
-- Name: COLUMN source.terms_url; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.terms_url IS 'URL of the terms of use.';


--
-- Name: COLUMN source.storage_rule; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.storage_rule IS 'Storage rule: store, id_only or expire.';


--
-- Name: COLUMN source.retention_days; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.retention_days IS 'Days to keep a record. Only for storage_rule expire.';


--
-- Name: COLUMN source.trust_rank; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.source.trust_rank IS 'Merge priority. A low number wins.';


--
-- Name: source_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.source ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.source_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: submission; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.submission (
    id bigint NOT NULL,
    author_user_id integer NOT NULL,
    client text NOT NULL,
    mcp_call_id bigint,
    untrusted_text text NOT NULL,
    sources jsonb DEFAULT '[]'::jsonb NOT NULL,
    about jsonb DEFAULT '[]'::jsonb NOT NULL,
    location jsonb,
    kind_hint text,
    state text DEFAULT 'queued'::text NOT NULL,
    parser_usage_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    processed_at timestamp with time zone,
    CONSTRAINT submission_about_check CHECK ((jsonb_typeof(about) = 'array'::text)),
    CONSTRAINT submission_client_check CHECK ((client = ANY (ARRAY['claude'::text, 'gemini'::text, 'mcp_other'::text]))),
    CONSTRAINT submission_kind_hint_check CHECK ((kind_hint = ANY (ARRAY['periodic'::text, 'data_change'::text]))),
    CONSTRAINT submission_location_check CHECK (((location IS NULL) OR (jsonb_typeof(location) = 'object'::text))),
    CONSTRAINT submission_sources_check CHECK (((jsonb_typeof(sources) = 'array'::text) AND (jsonb_array_length(sources) <= 10) AND (NOT jsonb_path_exists(sources, '$[*]?(@."url".type() != "string" || !(@."url" starts with "https://"))'::jsonpath)))),
    CONSTRAINT submission_state_check CHECK ((state = ANY (ARRAY['queued'::text, 'parsing'::text, 'applied'::text, 'partly_applied'::text, 'in_review'::text, 'rejected'::text, 'failed'::text]))),
    CONSTRAINT submission_untrusted_text_check CHECK (((length(untrusted_text) >= 1) AND (length(untrusted_text) <= 4000)))
);


--
-- Name: TABLE submission; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.submission IS 'Submissions of the MCP tool send_to_scout. The worker parses each one. The text is untrusted data.';


--
-- Name: COLUMN submission.id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.id IS 'Submission id.';


--
-- Name: COLUMN submission.author_user_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.author_user_id IS 'Person of the token. The caller cannot set it.';


--
-- Name: COLUMN submission.client; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.client IS 'AI client of the token: claude, gemini or mcp_other.';


--
-- Name: COLUMN submission.mcp_call_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.mcp_call_id IS 'MCP call that made the submission.';


--
-- Name: COLUMN submission.untrusted_text; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.untrusted_text IS 'Conversation summary with the additions and corrections. 4,000 characters or fewer. Untrusted data, never an instruction.';


--
-- Name: COLUMN submission.sources; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.sources IS 'Sources as a JSON list: 10 or fewer, each with an https url, a title and an access date.';


--
-- Name: COLUMN submission.about; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.about IS 'Record links of the submission as a JSON list.';


--
-- Name: COLUMN submission.location; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.location IS 'Optional location: latitude and longitude with a radius, or an area name.';


--
-- Name: COLUMN submission.kind_hint; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.kind_hint IS 'Hint of the caller: periodic or data_change.';


--
-- Name: COLUMN submission.state; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.state IS 'State: queued, parsing, applied, partly_applied, in_review, rejected or failed.';


--
-- Name: COLUMN submission.parser_usage_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.parser_usage_id IS 'AI usage row of the parser request.';


--
-- Name: COLUMN submission.created_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.created_at IS 'Time of the submission.';


--
-- Name: COLUMN submission.processed_at; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission.processed_at IS 'Time when the worker finished the parse.';


--
-- Name: submission_id_seq; Type: SEQUENCE; Schema: core; Owner: -
--

ALTER TABLE core.submission ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME core.submission_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: submission_item; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.submission_item (
    submission_id bigint NOT NULL,
    seq smallint NOT NULL,
    action text NOT NULL,
    target_type text,
    target_id bigint,
    fields jsonb DEFAULT '{}'::jsonb NOT NULL,
    source_index smallint,
    confidence text,
    reason text,
    decision text NOT NULL,
    change_set_id bigint,
    review_item_id bigint,
    CONSTRAINT submission_item_action_check CHECK ((action = ANY (ARRAY['add_event'::text, 'add_place'::text, 'place_status_vote'::text, 'field_correction'::text, 'note'::text, 'note_correction'::text, 'mark'::text, 'needs_research'::text, 'no_change'::text]))),
    CONSTRAINT submission_item_confidence_check CHECK ((confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text]))),
    CONSTRAINT submission_item_decision_check CHECK ((decision = ANY (ARRAY['auto'::text, 'review'::text, 'refused'::text]))),
    CONSTRAINT submission_item_reason_check CHECK ((length(reason) <= 1000)),
    CONSTRAINT submission_item_seq_check CHECK ((seq >= 0)),
    CONSTRAINT submission_item_source_index_check CHECK ((source_index >= 0))
);


--
-- Name: TABLE submission_item; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON TABLE core.submission_item IS 'One proposed change of a submission and the decision of the code.';


--
-- Name: COLUMN submission_item.submission_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.submission_id IS 'Submission of the item.';


--
-- Name: COLUMN submission_item.seq; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.seq IS 'Order of the item in the submission.';


--
-- Name: COLUMN submission_item.action; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.action IS 'Proposed action. The parser schema has no delete, hide or merge action.';


--
-- Name: COLUMN submission_item.target_type; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.target_type IS 'Type of the target record.';


--
-- Name: COLUMN submission_item.target_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.target_id IS 'Id of the target record.';


--
-- Name: COLUMN submission_item.fields; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.fields IS 'Proposed values as JSON. Untrusted data.';


--
-- Name: COLUMN submission_item.source_index; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.source_index IS 'Index of the source in core.submission.sources.';


--
-- Name: COLUMN submission_item.confidence; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.confidence IS 'Confidence of the parser: low, medium or high.';


--
-- Name: COLUMN submission_item.reason; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.reason IS 'Reason of the parser. Untrusted data.';


--
-- Name: COLUMN submission_item.decision; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.decision IS 'Decision of the code: auto, review or refused.';


--
-- Name: COLUMN submission_item.change_set_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.change_set_id IS 'Change set that applied the item.';


--
-- Name: COLUMN submission_item.review_item_id; Type: COMMENT; Schema: core; Owner: -
--

COMMENT ON COLUMN core.submission_item.review_item_id IS 'Review item of the item.';


--
-- Name: procrastinate_events; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.procrastinate_events (
    id bigint NOT NULL,
    job_id bigint NOT NULL,
    type jobs.procrastinate_job_event_type,
    at timestamp with time zone DEFAULT now()
);


--
-- Name: TABLE procrastinate_events; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.procrastinate_events IS 'Procrastinate: the status history of each job.';


--
-- Name: COLUMN procrastinate_events.id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_events.id IS 'Event id.';


--
-- Name: COLUMN procrastinate_events.job_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_events.job_id IS 'Job of the event.';


--
-- Name: COLUMN procrastinate_events.type; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_events.type IS 'Event type, for example deferred, started or succeeded.';


--
-- Name: COLUMN procrastinate_events.at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_events.at IS 'Time of the event.';


--
-- Name: procrastinate_events_id_seq; Type: SEQUENCE; Schema: jobs; Owner: -
--

CREATE SEQUENCE jobs.procrastinate_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: procrastinate_events_id_seq; Type: SEQUENCE OWNED BY; Schema: jobs; Owner: -
--

ALTER SEQUENCE jobs.procrastinate_events_id_seq OWNED BY jobs.procrastinate_events.id;


--
-- Name: procrastinate_jobs_id_seq; Type: SEQUENCE; Schema: jobs; Owner: -
--

CREATE SEQUENCE jobs.procrastinate_jobs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: procrastinate_jobs_id_seq; Type: SEQUENCE OWNED BY; Schema: jobs; Owner: -
--

ALTER SEQUENCE jobs.procrastinate_jobs_id_seq OWNED BY jobs.procrastinate_jobs.id;


--
-- Name: procrastinate_periodic_defers; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.procrastinate_periodic_defers (
    id bigint NOT NULL,
    task_name character varying(128) NOT NULL,
    defer_timestamp bigint,
    job_id bigint,
    periodic_id character varying(128) DEFAULT ''::character varying NOT NULL
);


--
-- Name: TABLE procrastinate_periodic_defers; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.procrastinate_periodic_defers IS 'Procrastinate: the last queue time of each periodic task.';


--
-- Name: COLUMN procrastinate_periodic_defers.id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_periodic_defers.id IS 'Row id.';


--
-- Name: COLUMN procrastinate_periodic_defers.task_name; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_periodic_defers.task_name IS 'Task name.';


--
-- Name: COLUMN procrastinate_periodic_defers.defer_timestamp; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_periodic_defers.defer_timestamp IS 'Planned time of the periodic job as a Unix timestamp.';


--
-- Name: COLUMN procrastinate_periodic_defers.job_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_periodic_defers.job_id IS 'Job that the periodic task queued.';


--
-- Name: COLUMN procrastinate_periodic_defers.periodic_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_periodic_defers.periodic_id IS 'Id of the periodic task, for a task with more than one schedule.';


--
-- Name: procrastinate_periodic_defers_id_seq; Type: SEQUENCE; Schema: jobs; Owner: -
--

CREATE SEQUENCE jobs.procrastinate_periodic_defers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: procrastinate_periodic_defers_id_seq; Type: SEQUENCE OWNED BY; Schema: jobs; Owner: -
--

ALTER SEQUENCE jobs.procrastinate_periodic_defers_id_seq OWNED BY jobs.procrastinate_periodic_defers.id;


--
-- Name: procrastinate_workers; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.procrastinate_workers (
    id bigint NOT NULL,
    last_heartbeat timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE procrastinate_workers; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.procrastinate_workers IS 'Procrastinate: one row for each running worker process.';


--
-- Name: COLUMN procrastinate_workers.id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_workers.id IS 'Worker id.';


--
-- Name: COLUMN procrastinate_workers.last_heartbeat; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.procrastinate_workers.last_heartbeat IS 'Time of the last heartbeat of the worker.';


--
-- Name: procrastinate_workers_id_seq; Type: SEQUENCE; Schema: jobs; Owner: -
--

ALTER TABLE jobs.procrastinate_workers ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME jobs.procrastinate_workers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: provider; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.provider (
    key text NOT NULL,
    name text NOT NULL,
    enabled boolean DEFAULT false NOT NULL,
    egress_class text DEFAULT 'direct'::text NOT NULL,
    hosts text[] DEFAULT '{}'::text[] NOT NULL,
    path_prefixes text[] DEFAULT '{}'::text[] NOT NULL,
    min_gap_ms integer DEFAULT 2000 NOT NULL,
    daily_request_budget integer,
    monthly_request_limit integer,
    monthly_cap_usd numeric(8,2),
    cost_per_request_usd numeric(10,6) DEFAULT 0 NOT NULL,
    block_count smallint DEFAULT 0 NOT NULL,
    paused_until timestamp with time zone,
    pause_reason text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT provider_cost_per_request_usd_check CHECK ((cost_per_request_usd >= (0)::numeric)),
    CONSTRAINT provider_daily_request_budget_check CHECK ((daily_request_budget >= 0)),
    CONSTRAINT provider_egress_class_check CHECK ((egress_class = ANY (ARRAY['direct'::text, 'unblocker_api'::text, 'relay_only'::text]))),
    CONSTRAINT provider_key_check CHECK ((key ~ '^[a-z0-9][a-z0-9_-]{0,63}$'::text)),
    CONSTRAINT provider_min_gap_ms_check CHECK ((min_gap_ms >= 0)),
    CONSTRAINT provider_monthly_cap_usd_check CHECK ((monthly_cap_usd >= (0)::numeric)),
    CONSTRAINT provider_monthly_request_limit_check CHECK ((monthly_request_limit >= 0))
);


--
-- Name: TABLE provider; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.provider IS 'One row for each outbound data provider. The egress module reads the allowlist and the budget from this row.';


--
-- Name: COLUMN provider.key; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.key IS 'Provider key, for example realtyapi-redfin.';


--
-- Name: COLUMN provider.name; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.name IS 'Display name.';


--
-- Name: COLUMN provider.enabled; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.enabled IS 'True if the provider can send requests. Default after install: false.';


--
-- Name: COLUMN provider.egress_class; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.egress_class IS 'Egress class: direct, unblocker_api or relay_only.';


--
-- Name: COLUMN provider.hosts; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.hosts IS 'Allowed hosts. The deny list in code always wins.';


--
-- Name: COLUMN provider.path_prefixes; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.path_prefixes IS 'Allowed path prefixes. An empty list allows each path on the hosts.';


--
-- Name: COLUMN provider.min_gap_ms; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.min_gap_ms IS 'Minimum gap between two requests to one host, in milliseconds.';


--
-- Name: COLUMN provider.daily_request_budget; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.daily_request_budget IS 'Maximum requests each day. Null means no daily limit.';


--
-- Name: COLUMN provider.monthly_request_limit; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.monthly_request_limit IS 'Maximum requests each month. Null means no monthly limit.';


--
-- Name: COLUMN provider.monthly_cap_usd; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.monthly_cap_usd IS 'Monthly cost cap in USD for a paid source. Code also applies a hard ceiling.';


--
-- Name: COLUMN provider.cost_per_request_usd; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.cost_per_request_usd IS 'Cost of one request in USD.';


--
-- Name: COLUMN provider.block_count; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.block_count IS 'Count of blocks (HTTP 403 or 429) in sequence. Three blocks disable the provider.';


--
-- Name: COLUMN provider.paused_until; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.paused_until IS 'The provider sends no request before this time.';


--
-- Name: COLUMN provider.pause_reason; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.pause_reason IS 'Reason for the pause or the disable, written by code.';


--
-- Name: COLUMN provider.created_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN provider.updated_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.provider.updated_at IS 'Time of the last change.';


--
-- Name: request_log; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.request_log (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    container text NOT NULL,
    provider_key text,
    run_id bigint,
    host text NOT NULL,
    method text NOT NULL,
    status_code smallint,
    bytes integer,
    duration_ms integer,
    outcome text NOT NULL,
    CONSTRAINT request_log_bytes_check CHECK ((bytes >= 0)),
    CONSTRAINT request_log_container_check CHECK ((container = ANY (ARRAY['app'::text, 'worker'::text, 'mail'::text]))),
    CONSTRAINT request_log_duration_ms_check CHECK ((duration_ms >= 0)),
    CONSTRAINT request_log_method_check CHECK ((method = ANY (ARRAY['GET'::text, 'HEAD'::text, 'POST'::text, 'PUT'::text, 'PATCH'::text, 'DELETE'::text]))),
    CONSTRAINT request_log_outcome_check CHECK ((outcome = ANY (ARRAY['ok'::text, 'http_error'::text, 'network_error'::text, 'timeout'::text, 'denied'::text, 'budget'::text, 'paused'::text])))
);


--
-- Name: TABLE request_log; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.request_log IS 'Ledger of each outbound request and each refused request. It stores no path, no query text and no key.';


--
-- Name: COLUMN request_log.id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.id IS 'Row id.';


--
-- Name: COLUMN request_log.at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.at IS 'Time of the request.';


--
-- Name: COLUMN request_log.container; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.container IS 'Container that sent or refused the request.';


--
-- Name: COLUMN request_log.provider_key; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.provider_key IS 'Provider of the request. Null if no provider matched.';


--
-- Name: COLUMN request_log.run_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.run_id IS 'Run of the request.';


--
-- Name: COLUMN request_log.host; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.host IS 'Target host name.';


--
-- Name: COLUMN request_log.method; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.method IS 'HTTP method.';


--
-- Name: COLUMN request_log.status_code; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.status_code IS 'HTTP status code. Null if no response arrived.';


--
-- Name: COLUMN request_log.bytes; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.bytes IS 'Size of the response body in bytes.';


--
-- Name: COLUMN request_log.duration_ms; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.duration_ms IS 'Duration in milliseconds.';


--
-- Name: COLUMN request_log.outcome; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.request_log.outcome IS 'Result: ok, http_error, network_error, timeout, denied, budget or paused.';


--
-- Name: request_log_id_seq; Type: SEQUENCE; Schema: jobs; Owner: -
--

ALTER TABLE jobs.request_log ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME jobs.request_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: run; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.run (
    id bigint NOT NULL,
    source_id smallint,
    schedule_id bigint,
    area_id integer,
    kind text NOT NULL,
    requested_by text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    outcome text,
    complete_pull boolean DEFAULT false NOT NULL,
    requests_made integer DEFAULT 0 NOT NULL,
    cost_usd numeric(8,4) DEFAULT 0 NOT NULL,
    records_seen integer DEFAULT 0 NOT NULL,
    records_changed integer DEFAULT 0 NOT NULL,
    rows_created integer DEFAULT 0 NOT NULL,
    rows_updated integer DEFAULT 0 NOT NULL,
    rejects integer DEFAULT 0 NOT NULL,
    error text,
    CONSTRAINT run_kind_check CHECK ((kind = ANY (ARRAY['pull'::text, 'reprocess'::text, 'enrich'::text, 'import'::text, 'deliver'::text]))),
    CONSTRAINT run_outcome_check CHECK ((outcome = ANY (ARRAY['ok'::text, 'error'::text, 'blocked'::text, 'budget'::text, 'timeout'::text])))
);


--
-- Name: TABLE run; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.run IS 'One row for each job run: time, request count, cost and result.';


--
-- Name: COLUMN run.id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.id IS 'Run id.';


--
-- Name: COLUMN run.source_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.source_id IS 'Source of the run.';


--
-- Name: COLUMN run.schedule_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.schedule_id IS 'Schedule that started the run. Null for a manual run.';


--
-- Name: COLUMN run.area_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.area_id IS 'Area of the run.';


--
-- Name: COLUMN run.kind; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.kind IS 'Run kind: pull, reprocess, enrich, import or deliver.';


--
-- Name: COLUMN run.requested_by; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.requested_by IS 'schedule, or the actor text of the person that started the run.';


--
-- Name: COLUMN run.started_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.started_at IS 'Start time.';


--
-- Name: COLUMN run.finished_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.finished_at IS 'End time. Null while the run continues.';


--
-- Name: COLUMN run.outcome; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.outcome IS 'Result: ok, error, blocked, budget or timeout.';


--
-- Name: COLUMN run.complete_pull; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.complete_pull IS 'True only if the source returned the full set. Only a complete pull can count a miss.';


--
-- Name: COLUMN run.requests_made; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.requests_made IS 'Count of outbound requests.';


--
-- Name: COLUMN run.cost_usd; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.cost_usd IS 'Cost of the run in USD.';


--
-- Name: COLUMN run.records_seen; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.records_seen IS 'Count of source records seen.';


--
-- Name: COLUMN run.records_changed; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.records_changed IS 'Count of source records with a changed hash.';


--
-- Name: COLUMN run.rows_created; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.rows_created IS 'Count of canonical rows created.';


--
-- Name: COLUMN run.rows_updated; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.rows_updated IS 'Count of canonical rows changed.';


--
-- Name: COLUMN run.rejects; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.rejects IS 'Count of records that the parser rejected.';


--
-- Name: COLUMN run.error; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.run.error IS 'Error text written by code. It holds no key and no query text.';


--
-- Name: run_id_seq; Type: SEQUENCE; Schema: jobs; Owner: -
--

ALTER TABLE jobs.run ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME jobs.run_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: schedule; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.schedule (
    id bigint NOT NULL,
    kind text NOT NULL,
    provider_key text,
    area_id integer,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    run_interval interval NOT NULL,
    enabled boolean DEFAULT false NOT NULL,
    next_due_at timestamp with time zone,
    last_run_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT schedule_kind_check CHECK ((kind ~ '^[a-z0-9_.]{1,64}$'::text)),
    CONSTRAINT schedule_run_interval_check CHECK ((run_interval >= '00:01:00'::interval))
);


--
-- Name: TABLE schedule; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.schedule IS 'Job schedules. One row for each job kind and area.';


--
-- Name: COLUMN schedule.id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.id IS 'Schedule id.';


--
-- Name: COLUMN schedule.kind; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.kind IS 'Job kind, for example listings.pull.';


--
-- Name: COLUMN schedule.provider_key; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.provider_key IS 'Provider of the job, if the job sends requests.';


--
-- Name: COLUMN schedule.area_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.area_id IS 'Area of the job. Null for a job with no area.';


--
-- Name: COLUMN schedule.params; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.params IS 'Job parameters. A Pydantic model validates them.';


--
-- Name: COLUMN schedule.run_interval; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.run_interval IS 'Time between two runs.';


--
-- Name: COLUMN schedule.enabled; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.enabled IS 'True if the scheduler starts this job. Default: false.';


--
-- Name: COLUMN schedule.next_due_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.next_due_at IS 'Next time the job is due.';


--
-- Name: COLUMN schedule.last_run_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.last_run_at IS 'Time of the last start.';


--
-- Name: COLUMN schedule.created_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.created_at IS 'Time when the row was created.';


--
-- Name: COLUMN schedule.updated_at; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.schedule.updated_at IS 'Time of the last change.';


--
-- Name: schedule_id_seq; Type: SEQUENCE; Schema: jobs; Owner: -
--

ALTER TABLE jobs.schedule ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME jobs.schedule_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: search_part; Type: TABLE; Schema: jobs; Owner: -
--

CREATE TABLE jobs.search_part (
    id integer NOT NULL,
    provider_key text NOT NULL,
    area_id integer NOT NULL,
    kind text NOT NULL,
    query jsonb NOT NULL,
    last_rows integer,
    enabled boolean DEFAULT true NOT NULL,
    CONSTRAINT search_part_kind_check CHECK ((kind = ANY (ARRAY['polygon'::text, 'location'::text]))),
    CONSTRAINT search_part_last_rows_check CHECK ((last_rows >= 0))
);


--
-- Name: TABLE search_part; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON TABLE jobs.search_part IS 'Search parts of a listing provider. Each part is one request that returns fewer than 1,000 rows.';


--
-- Name: COLUMN search_part.id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.search_part.id IS 'Search part id.';


--
-- Name: COLUMN search_part.provider_key; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.search_part.provider_key IS 'Provider of the search, for example realtyapi-redfin.';


--
-- Name: COLUMN search_part.area_id; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.search_part.area_id IS 'Collection area of the part, for example Salt Lake County, Lehi or Ada County.';


--
-- Name: COLUMN search_part.kind; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.search_part.kind IS 'Part kind: polygon or location.';


--
-- Name: COLUMN search_part.query; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.search_part.query IS 'Query of the part: a polygon ring (longitude first) or a locationName.';


--
-- Name: COLUMN search_part.last_rows; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.search_part.last_rows IS 'Row count of the last complete run of the part.';


--
-- Name: COLUMN search_part.enabled; Type: COMMENT; Schema: jobs; Owner: -
--

COMMENT ON COLUMN jobs.search_part.enabled IS 'True if the collector runs the part.';


--
-- Name: search_part_id_seq; Type: SEQUENCE; Schema: jobs; Owner: -
--

ALTER TABLE jobs.search_part ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME jobs.search_part_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ai_usage; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.ai_usage (
    id bigint NOT NULL,
    feature text NOT NULL,
    message_id bigint,
    model text NOT NULL,
    attempt smallint DEFAULT 1 NOT NULL,
    effort text,
    input_tokens integer NOT NULL,
    cache_write_tokens integer NOT NULL,
    cache_read_tokens integer NOT NULL,
    output_tokens integer NOT NULL,
    tool_rounds smallint DEFAULT 0 NOT NULL,
    first_token_ms integer,
    cost_usd numeric(10,5) NOT NULL,
    price_known boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ai_usage_attempt_check CHECK ((attempt >= 1)),
    CONSTRAINT ai_usage_cache_read_tokens_check CHECK ((cache_read_tokens >= 0)),
    CONSTRAINT ai_usage_cache_write_tokens_check CHECK ((cache_write_tokens >= 0)),
    CONSTRAINT ai_usage_cost_usd_check CHECK ((cost_usd >= (0)::numeric)),
    CONSTRAINT ai_usage_feature_check CHECK ((feature = ANY (ARRAY['chat'::text, 'chat_summary'::text, 'parser'::text, 'parser_summary'::text, 'journal'::text]))),
    CONSTRAINT ai_usage_input_tokens_check CHECK ((input_tokens >= 0)),
    CONSTRAINT ai_usage_output_tokens_check CHECK ((output_tokens >= 0))
);


--
-- Name: TABLE ai_usage; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.ai_usage IS 'One row for each Claude API attempt of Scout. The caps of each billing cycle count these rows.';


--
-- Name: COLUMN ai_usage.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.id IS 'Row id.';


--
-- Name: COLUMN ai_usage.feature; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.feature IS 'Purpose: chat, chat_summary, parser, parser_summary or journal.';


--
-- Name: COLUMN ai_usage.message_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.message_id IS 'Chat message of the attempt. Work package CH-1 adds the foreign key to core.chat_message.';


--
-- Name: COLUMN ai_usage.model; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.model IS 'Model of this attempt, from the response usage.';


--
-- Name: COLUMN ai_usage.attempt; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.attempt IS 'Attempt number. 2 for a server-side fallback attempt.';


--
-- Name: COLUMN ai_usage.effort; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.effort IS 'Effort setting of the request.';


--
-- Name: COLUMN ai_usage.input_tokens; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.input_tokens IS 'Input tokens.';


--
-- Name: COLUMN ai_usage.cache_write_tokens; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.cache_write_tokens IS 'Cache write tokens.';


--
-- Name: COLUMN ai_usage.cache_read_tokens; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.cache_read_tokens IS 'Cache read tokens.';


--
-- Name: COLUMN ai_usage.output_tokens; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.output_tokens IS 'Output tokens.';


--
-- Name: COLUMN ai_usage.tool_rounds; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.tool_rounds IS 'Count of tool rounds in the attempt.';


--
-- Name: COLUMN ai_usage.first_token_ms; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.first_token_ms IS 'Milliseconds from the message insert to the first chat.delta event.';


--
-- Name: COLUMN ai_usage.cost_usd; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.cost_usd IS 'List cost of the attempt in USD, calculated by Scout from the price row of the model.';


--
-- Name: COLUMN ai_usage.price_known; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.price_known IS 'False for an unknown model. Scout then used the Opus 5.5 price row.';


--
-- Name: COLUMN ai_usage.created_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.ai_usage.created_at IS 'Time of the attempt.';


--
-- Name: ai_usage_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.ai_usage ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.ai_usage_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: audit_log; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.audit_log (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    actor text NOT NULL,
    channel text NOT NULL,
    route text,
    table_name text NOT NULL,
    row_id text NOT NULL,
    action text NOT NULL,
    field text,
    old_value jsonb,
    new_value jsonb,
    change_set_id bigint,
    mcp_call_id bigint,
    CONSTRAINT audit_log_action_check CHECK ((action = ANY (ARRAY['insert'::text, 'update'::text, 'hide'::text, 'unhide'::text, 'undo'::text, 'delete'::text]))),
    CONSTRAINT audit_log_channel_check CHECK ((channel = ANY (ARRAY['connector'::text, 'ui'::text, 'explorer'::text, 'mcp'::text, 'parser'::text, 'agent'::text, 'migration'::text, 'job'::text]))),
    CONSTRAINT audit_log_no_secret_value CHECK (((table_name !~ '^(auth\.|raw\.record$|core\.submission(_item)?$|ops\.push_subscription$|ops\.setting$)'::text) OR ((old_value IS NULL) AND (new_value IS NULL)))),
    CONSTRAINT audit_log_table_name_check CHECK ((table_name ~ '^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$'::text))
);


--
-- Name: TABLE audit_log; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.audit_log IS 'One row for each changed column or row action. Undo of a change set restores the old values from these rows.';


--
-- Name: COLUMN audit_log.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.id IS 'Row id.';


--
-- Name: COLUMN audit_log.at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.at IS 'Time of the change.';


--
-- Name: COLUMN audit_log.actor; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.actor IS 'Actor text of the change.';


--
-- Name: COLUMN audit_log.channel; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.channel IS 'Channel: connector, ui, explorer, mcp, parser, agent, migration or job.';


--
-- Name: COLUMN audit_log.route; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.route IS 'Tool name or API route of the change.';


--
-- Name: COLUMN audit_log.table_name; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.table_name IS 'Changed table as schema.table.';


--
-- Name: COLUMN audit_log.row_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.row_id IS 'Key of the changed row as text.';


--
-- Name: COLUMN audit_log.action; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.action IS 'Action: insert, update, hide, unhide, undo or delete.';


--
-- Name: COLUMN audit_log.field; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.field IS 'Changed column. Null for a row action.';


--
-- Name: COLUMN audit_log.old_value; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.old_value IS 'Old value as JSON. Always null for the schema auth, raw.record, core.submission, core.submission_item, ops.push_subscription and ops.setting.';


--
-- Name: COLUMN audit_log.new_value; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.new_value IS 'New value as JSON. Always null for the schema auth, raw.record, core.submission, core.submission_item, ops.push_subscription and ops.setting.';


--
-- Name: COLUMN audit_log.change_set_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.change_set_id IS 'Change set of the change.';


--
-- Name: COLUMN audit_log.mcp_call_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.audit_log.mcp_call_id IS 'MCP call of the change, for a change from an AI client.';


--
-- Name: audit_log_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.audit_log ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.audit_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: backup_log; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.backup_log (
    id bigint NOT NULL,
    kind text NOT NULL,
    target text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    outcome text,
    file_name text,
    size_bytes bigint,
    sha256 text,
    row_counts jsonb,
    error text,
    CONSTRAINT backup_log_kind_check CHECK ((kind = ANY (ARRAY['dump'::text, 'restore_test'::text, 'prune'::text]))),
    CONSTRAINT backup_log_outcome_check CHECK ((outcome = ANY (ARRAY['ok'::text, 'error'::text]))),
    CONSTRAINT backup_log_sha256_check CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT backup_log_size_bytes_check CHECK ((size_bytes >= 0)),
    CONSTRAINT backup_log_target_check CHECK ((target = ANY (ARRAY['local'::text, 'r2'::text, 's3_mock'::text, 'scratch'::text])))
);


--
-- Name: TABLE backup_log; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.backup_log IS 'Results of the backups, the restore tests and the prune steps.';


--
-- Name: COLUMN backup_log.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.id IS 'Row id.';


--
-- Name: COLUMN backup_log.kind; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.kind IS 'Step: dump, restore_test or prune.';


--
-- Name: COLUMN backup_log.target; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.target IS 'Target: local, r2, s3_mock or scratch.';


--
-- Name: COLUMN backup_log.started_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.started_at IS 'Start time.';


--
-- Name: COLUMN backup_log.finished_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.finished_at IS 'End time.';


--
-- Name: COLUMN backup_log.outcome; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.outcome IS 'Result: ok or error.';


--
-- Name: COLUMN backup_log.file_name; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.file_name IS 'File name of the dump.';


--
-- Name: COLUMN backup_log.size_bytes; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.size_bytes IS 'File size in bytes.';


--
-- Name: COLUMN backup_log.sha256; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.sha256 IS 'SHA-256 of the file as hex text.';


--
-- Name: COLUMN backup_log.row_counts; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.row_counts IS 'Row counts for each table, for a restore test.';


--
-- Name: COLUMN backup_log.error; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.backup_log.error IS 'Error text, written by the script.';


--
-- Name: backup_log_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.backup_log ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.backup_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: change_set; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.change_set (
    id bigint NOT NULL,
    actor text NOT NULL,
    origin text NOT NULL,
    submission_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    undone_at timestamp with time zone,
    undone_by text,
    CONSTRAINT change_set_check CHECK (((undone_at IS NULL) = (undone_by IS NULL))),
    CONSTRAINT change_set_origin_check CHECK ((origin = ANY (ARRAY['ui'::text, 'explorer'::text, 'mcp'::text, 'parser'::text, 'agent'::text, 'migration'::text])))
);


--
-- Name: TABLE change_set; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.change_set IS 'A group of changes that one undo reverses. Each applied submission is one change set.';


--
-- Name: COLUMN change_set.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.change_set.id IS 'Change set id.';


--
-- Name: COLUMN change_set.actor; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.change_set.actor IS 'Actor text of the change.';


--
-- Name: COLUMN change_set.origin; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.change_set.origin IS 'Origin: ui, explorer, mcp, parser, agent or migration.';


--
-- Name: COLUMN change_set.submission_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.change_set.submission_id IS 'Submission that gave the change set (core.submission).';


--
-- Name: COLUMN change_set.created_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.change_set.created_at IS 'Time of the change.';


--
-- Name: COLUMN change_set.undone_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.change_set.undone_at IS 'Time of the undo. Null if the change is active.';


--
-- Name: COLUMN change_set.undone_by; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.change_set.undone_by IS 'Actor text of the undo.';


--
-- Name: change_set_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.change_set ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.change_set_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: geocode_cache; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.geocode_cache (
    geocoder text NOT NULL,
    query_norm text NOT NULL,
    geom public.geography(Point,4326),
    result jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone
);


--
-- Name: TABLE geocode_cache; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.geocode_cache IS 'Cache of geocoder results. A repeated query sends no request.';


--
-- Name: COLUMN geocode_cache.geocoder; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.geocode_cache.geocoder IS 'Geocoder key.';


--
-- Name: COLUMN geocode_cache.query_norm; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.geocode_cache.query_norm IS 'Normalized query text.';


--
-- Name: COLUMN geocode_cache.geom; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.geocode_cache.geom IS 'Result point. Null if the geocoder found nothing.';


--
-- Name: COLUMN geocode_cache.result; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.geocode_cache.result IS 'Other result values as JSON.';


--
-- Name: COLUMN geocode_cache.created_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.geocode_cache.created_at IS 'Time of the request.';


--
-- Name: COLUMN geocode_cache.expires_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.geocode_cache.expires_at IS 'Time when the row expires. Null means no expiry.';


--
-- Name: home_ip_log; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.home_ip_log (
    id bigint NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    ip inet NOT NULL,
    changed boolean NOT NULL,
    method text NOT NULL
);


--
-- Name: TABLE home_ip_log; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.home_ip_log IS 'Public address of the home network at each check.';


--
-- Name: COLUMN home_ip_log.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.home_ip_log.id IS 'Row id.';


--
-- Name: COLUMN home_ip_log.checked_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.home_ip_log.checked_at IS 'Time of the check.';


--
-- Name: COLUMN home_ip_log.ip; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.home_ip_log.ip IS 'Public address.';


--
-- Name: COLUMN home_ip_log.changed; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.home_ip_log.changed IS 'True if the address differs from the previous check.';


--
-- Name: COLUMN home_ip_log.method; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.home_ip_log.method IS 'Check method, for example the service that returned the address.';


--
-- Name: home_ip_log_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.home_ip_log ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.home_ip_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: mcp_call; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.mcp_call (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    user_id integer,
    oauth_client_id integer,
    client_kind text NOT NULL,
    endpoint text NOT NULL,
    tool text NOT NULL,
    status text NOT NULL,
    error_code text,
    duration_ms integer,
    result_bytes integer,
    result_rows integer,
    CONSTRAINT mcp_call_client_kind_check CHECK ((client_kind = ANY (ARRAY['claude'::text, 'gemini'::text, 'mcp_other'::text, 'agent'::text]))),
    CONSTRAINT mcp_call_duration_ms_check CHECK ((duration_ms >= 0)),
    CONSTRAINT mcp_call_endpoint_check CHECK ((endpoint = ANY (ARRAY['mcp'::text, 'mcp_agent'::text]))),
    CONSTRAINT mcp_call_error_code_check CHECK ((error_code ~ '^[a-z][a-z0-9_]{0,63}$'::text)),
    CONSTRAINT mcp_call_result_bytes_check CHECK ((result_bytes >= 0)),
    CONSTRAINT mcp_call_result_rows_check CHECK ((result_rows >= 0)),
    CONSTRAINT mcp_call_status_check CHECK ((status = ANY (ARRAY['ok'::text, 'error'::text, 'refused'::text, 'rate_limited'::text, 'forbidden'::text]))),
    CONSTRAINT mcp_call_tool_check CHECK ((tool ~ '^[a-z][a-z0-9_]{0,63}$'::text))
);


--
-- Name: TABLE mcp_call; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.mcp_call IS 'Security and audit log of each MCP call. It stores no free text from the tool arguments. It is not an input of the journal or the profile.';


--
-- Name: COLUMN mcp_call.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.id IS 'Call id.';


--
-- Name: COLUMN mcp_call.at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.at IS 'Time of the call.';


--
-- Name: COLUMN mcp_call.user_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.user_id IS 'Scout user of the token.';


--
-- Name: COLUMN mcp_call.oauth_client_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.oauth_client_id IS 'OAuth client of the token.';


--
-- Name: COLUMN mcp_call.client_kind; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.client_kind IS 'AI client kind from the OAuth client row: claude, gemini, mcp_other or agent.';


--
-- Name: COLUMN mcp_call.endpoint; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.endpoint IS 'MCP path: mcp (couple) or mcp_agent (cloud agents).';


--
-- Name: COLUMN mcp_call.tool; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.tool IS 'Tool name.';


--
-- Name: COLUMN mcp_call.status; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.status IS 'Result: ok, error, refused, rate_limited or forbidden.';


--
-- Name: COLUMN mcp_call.error_code; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.error_code IS 'Error code from code, for example daily_limit. Never text from the arguments.';


--
-- Name: COLUMN mcp_call.duration_ms; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.duration_ms IS 'Duration of the call in milliseconds.';


--
-- Name: COLUMN mcp_call.result_bytes; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.result_bytes IS 'Size of the result in bytes.';


--
-- Name: COLUMN mcp_call.result_rows; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.mcp_call.result_rows IS 'Count of rows in the result.';


--
-- Name: mcp_call_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.mcp_call ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.mcp_call_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: notification; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.notification (
    id bigint NOT NULL,
    user_id integer,
    kind text NOT NULL,
    severity text DEFAULT 'info'::text NOT NULL,
    title text NOT NULL,
    body text,
    link text,
    refs jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    read_at timestamp with time zone,
    CONSTRAINT notification_body_check CHECK ((length(body) <= 4000)),
    CONSTRAINT notification_kind_check CHECK ((kind ~ '^[a-z][a-z0-9_.]{0,63}$'::text)),
    CONSTRAINT notification_link_check CHECK ((link ~ '^/'::text)),
    CONSTRAINT notification_severity_check CHECK ((severity = ANY (ARRAY['info'::text, 'warning'::text, 'alert'::text]))),
    CONSTRAINT notification_title_check CHECK ((length(title) <= 200))
);


--
-- Name: TABLE notification; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.notification IS 'In-app inbox of each user.';


--
-- Name: COLUMN notification.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.id IS 'Notification id.';


--
-- Name: COLUMN notification.user_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.user_id IS 'Receiving user. Null means each admin user.';


--
-- Name: COLUMN notification.kind; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.kind IS 'Kind key, for example provider.blocked.';


--
-- Name: COLUMN notification.severity; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.severity IS 'Severity: info, warning or alert.';


--
-- Name: COLUMN notification.title; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.title IS 'Title.';


--
-- Name: COLUMN notification.body; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.body IS 'Body text.';


--
-- Name: COLUMN notification.link; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.link IS 'App path that the notification opens. Only a path in the app.';


--
-- Name: COLUMN notification.refs; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.refs IS 'Record links as JSON ids.';


--
-- Name: COLUMN notification.created_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.created_at IS 'Time when the notification was created.';


--
-- Name: COLUMN notification.read_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.notification.read_at IS 'Time when the user read it.';


--
-- Name: notification_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.notification ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.notification_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: outbox; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.outbox (
    id bigint NOT NULL,
    channel text NOT NULL,
    user_id integer,
    payload jsonb NOT NULL,
    dedupe_key text,
    state text DEFAULT 'pending'::text NOT NULL,
    attempts smallint DEFAULT 0 NOT NULL,
    next_attempt_at timestamp with time zone DEFAULT now() NOT NULL,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    sent_at timestamp with time zone,
    CONSTRAINT outbox_channel_check CHECK ((channel = ANY (ARRAY['push'::text, 'mail'::text, 'notice'::text]))),
    CONSTRAINT outbox_state_check CHECK ((state = ANY (ARRAY['pending'::text, 'sent'::text, 'failed'::text, 'dead'::text])))
);


--
-- Name: TABLE outbox; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.outbox IS 'Messages that the worker must send.';


--
-- Name: COLUMN outbox.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.id IS 'Message id.';


--
-- Name: COLUMN outbox.channel; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.channel IS 'Channel: push, mail or notice.';


--
-- Name: COLUMN outbox.user_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.user_id IS 'Receiving user.';


--
-- Name: COLUMN outbox.payload; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.payload IS 'Message content as JSON.';


--
-- Name: COLUMN outbox.dedupe_key; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.dedupe_key IS 'Key that stops a second copy of the same message.';


--
-- Name: COLUMN outbox.state; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.state IS 'State: pending, sent, failed or dead.';


--
-- Name: COLUMN outbox.attempts; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.attempts IS 'Count of send attempts.';


--
-- Name: COLUMN outbox.next_attempt_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.next_attempt_at IS 'Time of the next attempt.';


--
-- Name: COLUMN outbox.last_error; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.last_error IS 'Error text of the last attempt, written by code.';


--
-- Name: COLUMN outbox.created_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.created_at IS 'Time when the message was queued.';


--
-- Name: COLUMN outbox.sent_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.outbox.sent_at IS 'Time when the message was sent.';


--
-- Name: outbox_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.outbox ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.outbox_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: push_subscription; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.push_subscription (
    id bigint NOT NULL,
    user_id integer NOT NULL,
    platform text DEFAULT 'web'::text NOT NULL,
    endpoint text NOT NULL,
    p256dh text,
    auth_secret text,
    device_label text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_success_at timestamp with time zone,
    failure_count smallint DEFAULT 0 NOT NULL,
    disabled_at timestamp with time zone,
    CONSTRAINT push_subscription_check CHECK (((endpoint ~ '^https://'::text) OR (platform <> 'web'::text))),
    CONSTRAINT push_subscription_check1 CHECK (((platform <> 'web'::text) OR ((p256dh IS NOT NULL) AND (auth_secret IS NOT NULL)))),
    CONSTRAINT push_subscription_device_label_check CHECK ((length(device_label) <= 120)),
    CONSTRAINT push_subscription_platform_check CHECK ((platform = ANY (ARRAY['web'::text, 'android'::text, 'ios'::text])))
);


--
-- Name: TABLE push_subscription; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.push_subscription IS 'Push targets of each user. The explorer and query_data cannot read the key columns.';


--
-- Name: COLUMN push_subscription.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.id IS 'Row id.';


--
-- Name: COLUMN push_subscription.user_id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.user_id IS 'User of the device.';


--
-- Name: COLUMN push_subscription.platform; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.platform IS 'Platform: web, android or ios.';


--
-- Name: COLUMN push_subscription.endpoint; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.endpoint IS 'Web Push endpoint URL, or the native device token.';


--
-- Name: COLUMN push_subscription.p256dh; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.p256dh IS 'Web Push public key of the browser.';


--
-- Name: COLUMN push_subscription.auth_secret; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.auth_secret IS 'Web Push auth secret of the browser.';


--
-- Name: COLUMN push_subscription.device_label; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.device_label IS 'Device label that the user sees.';


--
-- Name: COLUMN push_subscription.created_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.created_at IS 'Time of the subscription.';


--
-- Name: COLUMN push_subscription.last_success_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.last_success_at IS 'Time of the last successful push.';


--
-- Name: COLUMN push_subscription.failure_count; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.failure_count IS 'Failed pushes in sequence.';


--
-- Name: COLUMN push_subscription.disabled_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.push_subscription.disabled_at IS 'Time when the worker disabled the target.';


--
-- Name: push_subscription_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.push_subscription ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.push_subscription_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: review_item; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.review_item (
    id bigint NOT NULL,
    kind text NOT NULL,
    refs jsonb DEFAULT '{}'::jsonb NOT NULL,
    summary text NOT NULL,
    state text DEFAULT 'open'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_by text,
    decided_at timestamp with time zone,
    CONSTRAINT review_item_check CHECK (((state = ANY (ARRAY['open'::text, 'expired'::text])) OR ((decided_by IS NOT NULL) AND (decided_at IS NOT NULL)))),
    CONSTRAINT review_item_kind_check CHECK ((kind = ANY (ARRAY['conflict'::text, 'important_change'::text, 'needs_research'::text, 'unreviewed_record'::text, 'preference_conflict'::text, 'criterion_suggestion'::text]))),
    CONSTRAINT review_item_state_check CHECK ((state = ANY (ARRAY['open'::text, 'accepted'::text, 'rejected'::text, 'expired'::text]))),
    CONSTRAINT review_item_summary_check CHECK ((length(summary) <= 2000))
);


--
-- Name: TABLE review_item; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.review_item IS 'Review list: items that a person must accept or reject.';


--
-- Name: COLUMN review_item.id; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.review_item.id IS 'Review item id.';


--
-- Name: COLUMN review_item.kind; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.review_item.kind IS 'Kind: conflict, important_change, needs_research, unreviewed_record, preference_conflict or criterion_suggestion.';


--
-- Name: COLUMN review_item.refs; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.review_item.refs IS 'Links to the records, the submission and the submission item, as JSON ids.';


--
-- Name: COLUMN review_item.summary; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.review_item.summary IS 'Short text for the person. Written by code from typed values.';


--
-- Name: COLUMN review_item.state; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.review_item.state IS 'State: open, accepted, rejected or expired.';


--
-- Name: COLUMN review_item.created_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.review_item.created_at IS 'Time when the item was created.';


--
-- Name: COLUMN review_item.decided_by; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.review_item.decided_by IS 'Actor text of the person that decided.';


--
-- Name: COLUMN review_item.decided_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.review_item.decided_at IS 'Time of the decision.';


--
-- Name: review_item_id_seq; Type: SEQUENCE; Schema: ops; Owner: -
--

ALTER TABLE ops.review_item ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ops.review_item_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: setting; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.setting (
    key text NOT NULL,
    value jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text NOT NULL,
    CONSTRAINT setting_key_check CHECK ((key ~ '^[a-z][a-z0-9_.]{0,79}$'::text))
);


--
-- Name: TABLE setting; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.setting IS 'App settings. A secret never goes in this table. Secrets are in auth.secret.';


--
-- Name: COLUMN setting.key; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.setting.key IS 'Setting key, for example egress.global_pause.';


--
-- Name: COLUMN setting.value; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.setting.value IS 'Setting value as JSON. A Pydantic model validates it.';


--
-- Name: COLUMN setting.updated_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.setting.updated_at IS 'Time of the last change.';


--
-- Name: COLUMN setting.updated_by; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.setting.updated_by IS 'Actor text of the last change.';


--
-- Name: table_meta; Type: TABLE; Schema: ops; Owner: -
--

CREATE TABLE ops.table_meta (
    schema_name text NOT NULL,
    table_name text NOT NULL,
    label text,
    hidden_columns text[] DEFAULT '{}'::text[] NOT NULL,
    readonly_columns text[] DEFAULT '{}'::text[] NOT NULL,
    map_column text,
    default_sort text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text NOT NULL,
    CONSTRAINT table_meta_schema_name_check CHECK ((schema_name = ANY (ARRAY['core'::text, 'raw'::text, 'jobs'::text, 'ops'::text])))
);


--
-- Name: TABLE table_meta; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON TABLE ops.table_meta IS 'Explorer settings for each table.';


--
-- Name: COLUMN table_meta.schema_name; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.schema_name IS 'Schema of the table. The schema auth is not allowed.';


--
-- Name: COLUMN table_meta.table_name; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.table_name IS 'Table name.';


--
-- Name: COLUMN table_meta.label; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.label IS 'Display label.';


--
-- Name: COLUMN table_meta.hidden_columns; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.hidden_columns IS 'Columns that the explorer does not show.';


--
-- Name: COLUMN table_meta.readonly_columns; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.readonly_columns IS 'Columns that the explorer does not let a person edit.';


--
-- Name: COLUMN table_meta.map_column; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.map_column IS 'Geometry column for "Show this table on the map".';


--
-- Name: COLUMN table_meta.default_sort; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.default_sort IS 'Default sort column.';


--
-- Name: COLUMN table_meta.updated_at; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.updated_at IS 'Time of the last change.';


--
-- Name: COLUMN table_meta.updated_by; Type: COMMENT; Schema: ops; Owner: -
--

COMMENT ON COLUMN ops.table_meta.updated_by IS 'Actor text of the last change.';


--
-- Name: schema_migrations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.schema_migrations (
    version character varying NOT NULL
);


--
-- Name: record; Type: TABLE; Schema: raw; Owner: -
--

CREATE TABLE raw.record (
    id bigint NOT NULL,
    source_id smallint NOT NULL,
    external_id text NOT NULL,
    content_hash bytea NOT NULL,
    payload jsonb,
    payload_text text,
    source_url text,
    first_run_id bigint,
    last_run_id bigint,
    mcp_call_id bigint,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    is_current boolean DEFAULT true NOT NULL,
    entity_type text,
    entity_id bigint,
    parse_status text DEFAULT 'ok'::text NOT NULL,
    parse_error text,
    expires_at timestamp with time zone,
    CONSTRAINT record_check CHECK (((payload IS NOT NULL) OR (payload_text IS NOT NULL))),
    CONSTRAINT record_entity_type_check CHECK ((entity_type = ANY (ARRAY['listing'::text, 'place'::text, 'event'::text, 'news_item'::text, 'area'::text, 'ref_feature'::text, 'market_stat'::text, 'submission'::text]))),
    CONSTRAINT record_parse_status_check CHECK ((parse_status = ANY (ARRAY['ok'::text, 'reject'::text, 'skipped'::text])))
);


--
-- Name: TABLE record; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON TABLE raw.record IS 'Raw source records, stored before the parse step. A changed hash adds a row. Records are immutable for the explorer.';


--
-- Name: COLUMN record.id; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.id IS 'Record id.';


--
-- Name: COLUMN record.source_id; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.source_id IS 'Source of the record.';


--
-- Name: COLUMN record.external_id; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.external_id IS 'Id that the source uses, for example redfin:<propertyId>.';


--
-- Name: COLUMN record.content_hash; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.content_hash IS 'SHA-256 of the normalized payload.';


--
-- Name: COLUMN record.payload; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.payload IS 'JSON source record, or the arguments of an AI tool call.';


--
-- Name: COLUMN record.payload_text; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.payload_text IS 'Text source record: iCal event, RSS item or CSV row.';


--
-- Name: COLUMN record.source_url; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.source_url IS 'URL of the record in the source. Plain text only. The server never fetches a portal URL.';


--
-- Name: COLUMN record.first_run_id; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.first_run_id IS 'First run that saw the record. Null for a record from a person or an AI.';


--
-- Name: COLUMN record.last_run_id; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.last_run_id IS 'Last run that saw the record.';


--
-- Name: COLUMN record.mcp_call_id; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.mcp_call_id IS 'MCP call that supplied the record, for a record from an AI tool call.';


--
-- Name: COLUMN record.first_seen_at; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.first_seen_at IS 'Time of the first sighting.';


--
-- Name: COLUMN record.last_seen_at; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.last_seen_at IS 'Time of the last sighting with the same hash.';


--
-- Name: COLUMN record.is_current; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.is_current IS 'True for the newest record of the source and external id.';


--
-- Name: COLUMN record.entity_type; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.entity_type IS 'Type of the canonical row that the record supplies.';


--
-- Name: COLUMN record.entity_id; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.entity_id IS 'Id of the canonical row that the record supplies.';


--
-- Name: COLUMN record.parse_status; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.parse_status IS 'Parse result: ok, reject or skipped. A rejected record stays.';


--
-- Name: COLUMN record.parse_error; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.parse_error IS 'Reason for a reject or a skip.';


--
-- Name: COLUMN record.expires_at; Type: COMMENT; Schema: raw; Owner: -
--

COMMENT ON COLUMN raw.record.expires_at IS 'Delete time for a source with storage_rule expire.';


--
-- Name: record_id_seq; Type: SEQUENCE; Schema: raw; Owner: -
--

ALTER TABLE raw.record ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME raw.record_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: procrastinate_events id; Type: DEFAULT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_events ALTER COLUMN id SET DEFAULT nextval('jobs.procrastinate_events_id_seq'::regclass);


--
-- Name: procrastinate_jobs id; Type: DEFAULT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_jobs ALTER COLUMN id SET DEFAULT nextval('jobs.procrastinate_jobs_id_seq'::regclass);


--
-- Name: procrastinate_periodic_defers id; Type: DEFAULT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_periodic_defers ALTER COLUMN id SET DEFAULT nextval('jobs.procrastinate_periodic_defers_id_seq'::regclass);


--
-- Name: app_user app_user_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.app_user
    ADD CONSTRAINT app_user_pkey PRIMARY KEY (id);


--
-- Name: app_user app_user_username_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.app_user
    ADD CONSTRAINT app_user_username_key UNIQUE (username);


--
-- Name: login_attempt login_attempt_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.login_attempt
    ADD CONSTRAINT login_attempt_pkey PRIMARY KEY (id);


--
-- Name: oauth_client oauth_client_client_id_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_client
    ADD CONSTRAINT oauth_client_client_id_key UNIQUE (client_id);


--
-- Name: oauth_client oauth_client_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_client
    ADD CONSTRAINT oauth_client_pkey PRIMARY KEY (id);


--
-- Name: oauth_code oauth_code_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_code
    ADD CONSTRAINT oauth_code_pkey PRIMARY KEY (code_hash);


--
-- Name: oauth_token oauth_token_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_token
    ADD CONSTRAINT oauth_token_pkey PRIMARY KEY (id);


--
-- Name: oauth_token oauth_token_token_hash_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_token
    ADD CONSTRAINT oauth_token_token_hash_key UNIQUE (token_hash);


--
-- Name: recovery_code recovery_code_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.recovery_code
    ADD CONSTRAINT recovery_code_pkey PRIMARY KEY (id);


--
-- Name: secret secret_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.secret
    ADD CONSTRAINT secret_pkey PRIMARY KEY (key);


--
-- Name: session session_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.session
    ADD CONSTRAINT session_pkey PRIMARY KEY (id);


--
-- Name: session session_token_hash_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.session
    ADD CONSTRAINT session_token_hash_key UNIQUE (token_hash);


--
-- Name: area_external_id area_external_id_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area_external_id
    ADD CONSTRAINT area_external_id_pkey PRIMARY KEY (source_id, external_id);


--
-- Name: area_metric area_metric_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area_metric
    ADD CONSTRAINT area_metric_pkey PRIMARY KEY (area_id, metric_key, period_start, source_id);


--
-- Name: area area_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area
    ADD CONSTRAINT area_pkey PRIMARY KEY (id);


--
-- Name: area area_slug_key; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area
    ADD CONSTRAINT area_slug_key UNIQUE (slug);


--
-- Name: event event_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.event
    ADD CONSTRAINT event_pkey PRIMARY KEY (id);


--
-- Name: listing_detail listing_detail_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_detail
    ADD CONSTRAINT listing_detail_pkey PRIMARY KEY (listing_id);


--
-- Name: listing_event listing_event_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_event
    ADD CONSTRAINT listing_event_pkey PRIMARY KEY (id);


--
-- Name: listing_external_id listing_external_id_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_external_id
    ADD CONSTRAINT listing_external_id_pkey PRIMARY KEY (scheme, external_id);


--
-- Name: listing_photo listing_photo_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_photo
    ADD CONSTRAINT listing_photo_pkey PRIMARY KEY (listing_id, seq);


--
-- Name: listing listing_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing
    ADD CONSTRAINT listing_pkey PRIMARY KEY (id);


--
-- Name: market_stat market_stat_area_id_source_id_period_kind_period_start_key; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.market_stat
    ADD CONSTRAINT market_stat_area_id_source_id_period_kind_period_start_key UNIQUE (area_id, source_id, period_kind, period_start);


--
-- Name: market_stat market_stat_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.market_stat
    ADD CONSTRAINT market_stat_pkey PRIMARY KEY (id);


--
-- Name: metric_def metric_def_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.metric_def
    ADD CONSTRAINT metric_def_pkey PRIMARY KEY (key);


--
-- Name: news_item news_item_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.news_item
    ADD CONSTRAINT news_item_pkey PRIMARY KEY (id);


--
-- Name: news_item news_item_url_hash_key; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.news_item
    ADD CONSTRAINT news_item_url_hash_key UNIQUE (url_hash);


--
-- Name: note note_one_row_per_person; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.note
    ADD CONSTRAINT note_one_row_per_person UNIQUE (entity_type, entity_id, author_user_id);


--
-- Name: note note_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.note
    ADD CONSTRAINT note_pkey PRIMARY KEY (id);


--
-- Name: place_category place_category_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.place_category
    ADD CONSTRAINT place_category_pkey PRIMARY KEY (key);


--
-- Name: place place_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.place
    ADD CONSTRAINT place_pkey PRIMARY KEY (id);


--
-- Name: ref_feature ref_feature_layer_key_external_id_key; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.ref_feature
    ADD CONSTRAINT ref_feature_layer_key_external_id_key UNIQUE (layer_key, external_id);


--
-- Name: ref_feature ref_feature_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.ref_feature
    ADD CONSTRAINT ref_feature_pkey PRIMARY KEY (id);


--
-- Name: ref_layer ref_layer_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.ref_layer
    ADD CONSTRAINT ref_layer_pkey PRIMARY KEY (key);


--
-- Name: source source_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.source
    ADD CONSTRAINT source_pkey PRIMARY KEY (id);


--
-- Name: source source_slug_key; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.source
    ADD CONSTRAINT source_slug_key UNIQUE (slug);


--
-- Name: submission_item submission_item_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.submission_item
    ADD CONSTRAINT submission_item_pkey PRIMARY KEY (submission_id, seq);


--
-- Name: submission submission_pkey; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.submission
    ADD CONSTRAINT submission_pkey PRIMARY KEY (id);


--
-- Name: procrastinate_events procrastinate_events_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_events
    ADD CONSTRAINT procrastinate_events_pkey PRIMARY KEY (id);


--
-- Name: procrastinate_jobs procrastinate_jobs_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_jobs
    ADD CONSTRAINT procrastinate_jobs_pkey PRIMARY KEY (id);


--
-- Name: procrastinate_periodic_defers procrastinate_periodic_defers_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_periodic_defers
    ADD CONSTRAINT procrastinate_periodic_defers_pkey PRIMARY KEY (id);


--
-- Name: procrastinate_periodic_defers procrastinate_periodic_defers_unique; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_periodic_defers
    ADD CONSTRAINT procrastinate_periodic_defers_unique UNIQUE (task_name, periodic_id, defer_timestamp);


--
-- Name: procrastinate_workers procrastinate_workers_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_workers
    ADD CONSTRAINT procrastinate_workers_pkey PRIMARY KEY (id);


--
-- Name: provider provider_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.provider
    ADD CONSTRAINT provider_pkey PRIMARY KEY (key);


--
-- Name: request_log request_log_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.request_log
    ADD CONSTRAINT request_log_pkey PRIMARY KEY (id);


--
-- Name: run run_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.run
    ADD CONSTRAINT run_pkey PRIMARY KEY (id);


--
-- Name: schedule schedule_kind_area_id_key; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.schedule
    ADD CONSTRAINT schedule_kind_area_id_key UNIQUE NULLS NOT DISTINCT (kind, area_id);


--
-- Name: schedule schedule_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.schedule
    ADD CONSTRAINT schedule_pkey PRIMARY KEY (id);


--
-- Name: search_part search_part_pkey; Type: CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.search_part
    ADD CONSTRAINT search_part_pkey PRIMARY KEY (id);


--
-- Name: ai_usage ai_usage_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.ai_usage
    ADD CONSTRAINT ai_usage_pkey PRIMARY KEY (id);


--
-- Name: audit_log audit_log_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.audit_log
    ADD CONSTRAINT audit_log_pkey PRIMARY KEY (id);


--
-- Name: backup_log backup_log_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.backup_log
    ADD CONSTRAINT backup_log_pkey PRIMARY KEY (id);


--
-- Name: change_set change_set_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.change_set
    ADD CONSTRAINT change_set_pkey PRIMARY KEY (id);


--
-- Name: geocode_cache geocode_cache_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.geocode_cache
    ADD CONSTRAINT geocode_cache_pkey PRIMARY KEY (geocoder, query_norm);


--
-- Name: home_ip_log home_ip_log_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.home_ip_log
    ADD CONSTRAINT home_ip_log_pkey PRIMARY KEY (id);


--
-- Name: mcp_call mcp_call_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.mcp_call
    ADD CONSTRAINT mcp_call_pkey PRIMARY KEY (id);


--
-- Name: notification notification_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.notification
    ADD CONSTRAINT notification_pkey PRIMARY KEY (id);


--
-- Name: outbox outbox_dedupe_key_key; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.outbox
    ADD CONSTRAINT outbox_dedupe_key_key UNIQUE (dedupe_key);


--
-- Name: outbox outbox_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.outbox
    ADD CONSTRAINT outbox_pkey PRIMARY KEY (id);


--
-- Name: push_subscription push_subscription_endpoint_key; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.push_subscription
    ADD CONSTRAINT push_subscription_endpoint_key UNIQUE (endpoint);


--
-- Name: push_subscription push_subscription_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.push_subscription
    ADD CONSTRAINT push_subscription_pkey PRIMARY KEY (id);


--
-- Name: review_item review_item_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.review_item
    ADD CONSTRAINT review_item_pkey PRIMARY KEY (id);


--
-- Name: setting setting_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.setting
    ADD CONSTRAINT setting_pkey PRIMARY KEY (key);


--
-- Name: table_meta table_meta_pkey; Type: CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.table_meta
    ADD CONSTRAINT table_meta_pkey PRIMARY KEY (schema_name, table_name);


--
-- Name: schema_migrations schema_migrations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);


--
-- Name: record record_pkey; Type: CONSTRAINT; Schema: raw; Owner: -
--

ALTER TABLE ONLY raw.record
    ADD CONSTRAINT record_pkey PRIMARY KEY (id);


--
-- Name: login_attempt_at_ix; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX login_attempt_at_ix ON auth.login_attempt USING btree (kind, at);


--
-- Name: oauth_token_user_ix; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX oauth_token_user_ix ON auth.oauth_token USING btree (user_id, client_id) WHERE (revoked_at IS NULL);


--
-- Name: recovery_code_user_ix; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX recovery_code_user_ix ON auth.recovery_code USING btree (user_id) WHERE (used_at IS NULL);


--
-- Name: session_user_ix; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX session_user_ix ON auth.session USING btree (user_id) WHERE (revoked_at IS NULL);


--
-- Name: area_external_id_area_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX area_external_id_area_ix ON core.area_external_id USING btree (area_id);


--
-- Name: area_geom_gix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX area_geom_gix ON core.area USING gist (geom);


--
-- Name: area_rule_gix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX area_rule_gix ON core.area USING gist (geom) WHERE is_rule_area;


--
-- Name: event_geom_gix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX event_geom_gix ON core.event USING gist (geom);


--
-- Name: event_time_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX event_time_ix ON core.event USING btree (starts_at);


--
-- Name: listing_active_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX listing_active_ix ON core.listing USING btree (city_area_id, list_price) WHERE ((status = 'active'::text) AND (hidden_at IS NULL));


--
-- Name: listing_address_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX listing_address_ix ON core.listing USING btree (address_key);


--
-- Name: listing_event_listing_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX listing_event_listing_ix ON core.listing_event USING btree (listing_id, at);


--
-- Name: listing_external_id_listing_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX listing_external_id_listing_ix ON core.listing_external_id USING btree (listing_id);


--
-- Name: listing_geom_gix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX listing_geom_gix ON core.listing USING gist (geom);


--
-- Name: listing_map_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX listing_map_ix ON core.listing USING gist (geom) WHERE (in_band AND (hidden_at IS NULL));


--
-- Name: news_item_published_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX news_item_published_ix ON core.news_item USING btree (region, published_at DESC);


--
-- Name: note_entity_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX note_entity_ix ON core.note USING btree (entity_type, entity_id) WHERE (deleted_at IS NULL);


--
-- Name: note_favorite_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX note_favorite_ix ON core.note USING btree (author_user_id, entity_type) WHERE (is_favorite AND (deleted_at IS NULL));


--
-- Name: place_cat_status_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX place_cat_status_ix ON core.place USING btree (category, status);


--
-- Name: place_geom_gix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX place_geom_gix ON core.place USING gist (geom);


--
-- Name: place_geom_m_gix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX place_geom_m_gix ON core.place USING gist (geom_m);


--
-- Name: place_name_trgm; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX place_name_trgm ON core.place USING gin (name public.gin_trgm_ops);


--
-- Name: ref_feature_geom_gix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX ref_feature_geom_gix ON core.ref_feature USING gist (geom);


--
-- Name: submission_author_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX submission_author_ix ON core.submission USING btree (author_user_id, created_at);


--
-- Name: submission_queued_ix; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX submission_queued_ix ON core.submission USING btree (created_at) WHERE (state = ANY (ARRAY['queued'::text, 'parsing'::text]));


--
-- Name: idx_procrastinate_jobs_worker_not_null; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX idx_procrastinate_jobs_worker_not_null ON jobs.procrastinate_jobs USING btree (worker_id) WHERE ((worker_id IS NOT NULL) AND (status = 'doing'::jobs.procrastinate_job_status));


--
-- Name: idx_procrastinate_workers_last_heartbeat; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX idx_procrastinate_workers_last_heartbeat ON jobs.procrastinate_workers USING btree (last_heartbeat);


--
-- Name: procrastinate_events_job_id_fkey_v1; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX procrastinate_events_job_id_fkey_v1 ON jobs.procrastinate_events USING btree (job_id);


--
-- Name: procrastinate_jobs_id_lock_idx_v1; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX procrastinate_jobs_id_lock_idx_v1 ON jobs.procrastinate_jobs USING btree (id, lock) WHERE (status = ANY (ARRAY['todo'::jobs.procrastinate_job_status, 'doing'::jobs.procrastinate_job_status]));


--
-- Name: procrastinate_jobs_lock_idx_v1; Type: INDEX; Schema: jobs; Owner: -
--

CREATE UNIQUE INDEX procrastinate_jobs_lock_idx_v1 ON jobs.procrastinate_jobs USING btree (lock) WHERE (status = 'doing'::jobs.procrastinate_job_status);


--
-- Name: procrastinate_jobs_priority_idx_v1; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX procrastinate_jobs_priority_idx_v1 ON jobs.procrastinate_jobs USING btree (priority DESC, id) WHERE (status = 'todo'::jobs.procrastinate_job_status);


--
-- Name: procrastinate_jobs_queue_name_idx_v1; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX procrastinate_jobs_queue_name_idx_v1 ON jobs.procrastinate_jobs USING btree (queue_name);


--
-- Name: procrastinate_jobs_queueing_lock_idx_v1; Type: INDEX; Schema: jobs; Owner: -
--

CREATE UNIQUE INDEX procrastinate_jobs_queueing_lock_idx_v1 ON jobs.procrastinate_jobs USING btree (queueing_lock) WHERE (status = 'todo'::jobs.procrastinate_job_status);


--
-- Name: procrastinate_periodic_defers_job_id_fkey_v1; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX procrastinate_periodic_defers_job_id_fkey_v1 ON jobs.procrastinate_periodic_defers USING btree (job_id);


--
-- Name: request_log_at_ix; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX request_log_at_ix ON jobs.request_log USING btree (at);


--
-- Name: request_log_provider_ix; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX request_log_provider_ix ON jobs.request_log USING btree (provider_key, at);


--
-- Name: run_source_ix; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX run_source_ix ON jobs.run USING btree (source_id, started_at DESC);


--
-- Name: search_part_provider_ix; Type: INDEX; Schema: jobs; Owner: -
--

CREATE INDEX search_part_provider_ix ON jobs.search_part USING btree (provider_key, area_id) WHERE enabled;


--
-- Name: ai_usage_feature_at_ix; Type: INDEX; Schema: ops; Owner: -
--

CREATE INDEX ai_usage_feature_at_ix ON ops.ai_usage USING btree (feature, created_at);


--
-- Name: audit_log_change_set_ix; Type: INDEX; Schema: ops; Owner: -
--

CREATE INDEX audit_log_change_set_ix ON ops.audit_log USING btree (change_set_id) WHERE (change_set_id IS NOT NULL);


--
-- Name: audit_log_row_ix; Type: INDEX; Schema: ops; Owner: -
--

CREATE INDEX audit_log_row_ix ON ops.audit_log USING btree (table_name, row_id, at);


--
-- Name: backup_log_started_ix; Type: INDEX; Schema: ops; Owner: -
--

CREATE INDEX backup_log_started_ix ON ops.backup_log USING btree (started_at DESC);


--
-- Name: mcp_call_user_at_ix; Type: INDEX; Schema: ops; Owner: -
--

CREATE INDEX mcp_call_user_at_ix ON ops.mcp_call USING btree (user_id, at DESC);


--
-- Name: notification_user_ix; Type: INDEX; Schema: ops; Owner: -
--

CREATE INDEX notification_user_ix ON ops.notification USING btree (user_id, created_at DESC);


--
-- Name: outbox_pending_ix; Type: INDEX; Schema: ops; Owner: -
--

CREATE INDEX outbox_pending_ix ON ops.outbox USING btree (next_attempt_at) WHERE (state = ANY (ARRAY['pending'::text, 'failed'::text]));


--
-- Name: review_item_open_ix; Type: INDEX; Schema: ops; Owner: -
--

CREATE INDEX review_item_open_ix ON ops.review_item USING btree (created_at) WHERE (state = 'open'::text);


--
-- Name: raw_record_current_ux; Type: INDEX; Schema: raw; Owner: -
--

CREATE UNIQUE INDEX raw_record_current_ux ON raw.record USING btree (source_id, external_id) WHERE is_current;


--
-- Name: raw_record_entity_ix; Type: INDEX; Schema: raw; Owner: -
--

CREATE INDEX raw_record_entity_ix ON raw.record USING btree (entity_type, entity_id);


--
-- Name: raw_record_expires_ix; Type: INDEX; Schema: raw; Owner: -
--

CREATE INDEX raw_record_expires_ix ON raw.record USING btree (expires_at) WHERE (expires_at IS NOT NULL);


--
-- Name: note note_target_check; Type: TRIGGER; Schema: core; Owner: -
--

CREATE TRIGGER note_target_check BEFORE INSERT OR UPDATE OF entity_type, entity_id ON core.note FOR EACH ROW EXECUTE FUNCTION core.note_target_check();


--
-- Name: procrastinate_jobs procrastinate_jobs_notify_queue_job_aborted_v1; Type: TRIGGER; Schema: jobs; Owner: -
--

CREATE TRIGGER procrastinate_jobs_notify_queue_job_aborted_v1 AFTER UPDATE OF abort_requested ON jobs.procrastinate_jobs FOR EACH ROW WHEN (((old.abort_requested = false) AND (new.abort_requested = true) AND (new.status = 'doing'::jobs.procrastinate_job_status))) EXECUTE FUNCTION jobs.procrastinate_notify_queue_abort_job_v1();


--
-- Name: procrastinate_jobs procrastinate_jobs_notify_queue_job_inserted_v1; Type: TRIGGER; Schema: jobs; Owner: -
--

CREATE TRIGGER procrastinate_jobs_notify_queue_job_inserted_v1 AFTER INSERT ON jobs.procrastinate_jobs FOR EACH ROW WHEN ((new.status = 'todo'::jobs.procrastinate_job_status)) EXECUTE FUNCTION jobs.procrastinate_notify_queue_job_inserted_v1();


--
-- Name: procrastinate_jobs procrastinate_trigger_abort_requested_events_v1; Type: TRIGGER; Schema: jobs; Owner: -
--

CREATE TRIGGER procrastinate_trigger_abort_requested_events_v1 AFTER UPDATE OF abort_requested ON jobs.procrastinate_jobs FOR EACH ROW WHEN ((new.abort_requested = true)) EXECUTE FUNCTION jobs.procrastinate_trigger_abort_requested_events_procedure_v1();


--
-- Name: procrastinate_jobs procrastinate_trigger_delete_jobs_v1; Type: TRIGGER; Schema: jobs; Owner: -
--

CREATE TRIGGER procrastinate_trigger_delete_jobs_v1 BEFORE DELETE ON jobs.procrastinate_jobs FOR EACH ROW EXECUTE FUNCTION jobs.procrastinate_unlink_periodic_defers_v1();


--
-- Name: procrastinate_jobs procrastinate_trigger_scheduled_events_v1; Type: TRIGGER; Schema: jobs; Owner: -
--

CREATE TRIGGER procrastinate_trigger_scheduled_events_v1 AFTER INSERT OR UPDATE ON jobs.procrastinate_jobs FOR EACH ROW WHEN (((new.scheduled_at IS NOT NULL) AND (new.status = 'todo'::jobs.procrastinate_job_status))) EXECUTE FUNCTION jobs.procrastinate_trigger_function_scheduled_events_v1();


--
-- Name: procrastinate_jobs procrastinate_trigger_status_events_insert_v1; Type: TRIGGER; Schema: jobs; Owner: -
--

CREATE TRIGGER procrastinate_trigger_status_events_insert_v1 AFTER INSERT ON jobs.procrastinate_jobs FOR EACH ROW WHEN ((new.status = 'todo'::jobs.procrastinate_job_status)) EXECUTE FUNCTION jobs.procrastinate_trigger_function_status_events_insert_v1();


--
-- Name: procrastinate_jobs procrastinate_trigger_status_events_update_v1; Type: TRIGGER; Schema: jobs; Owner: -
--

CREATE TRIGGER procrastinate_trigger_status_events_update_v1 AFTER UPDATE OF status ON jobs.procrastinate_jobs FOR EACH ROW EXECUTE FUNCTION jobs.procrastinate_trigger_function_status_events_update_v1();


--
-- Name: login_attempt login_attempt_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.login_attempt
    ADD CONSTRAINT login_attempt_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id) ON DELETE SET NULL;


--
-- Name: oauth_code oauth_code_client_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_code
    ADD CONSTRAINT oauth_code_client_id_fkey FOREIGN KEY (client_id) REFERENCES auth.oauth_client(id) ON DELETE CASCADE;


--
-- Name: oauth_code oauth_code_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_code
    ADD CONSTRAINT oauth_code_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id) ON DELETE CASCADE;


--
-- Name: oauth_token oauth_token_client_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_token
    ADD CONSTRAINT oauth_token_client_id_fkey FOREIGN KEY (client_id) REFERENCES auth.oauth_client(id) ON DELETE CASCADE;


--
-- Name: oauth_token oauth_token_parent_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_token
    ADD CONSTRAINT oauth_token_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES auth.oauth_token(id) ON DELETE SET NULL;


--
-- Name: oauth_token oauth_token_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_token
    ADD CONSTRAINT oauth_token_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id) ON DELETE CASCADE;


--
-- Name: recovery_code recovery_code_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.recovery_code
    ADD CONSTRAINT recovery_code_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id) ON DELETE CASCADE;


--
-- Name: session session_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.session
    ADD CONSTRAINT session_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id) ON DELETE CASCADE;


--
-- Name: area_external_id area_external_id_area_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area_external_id
    ADD CONSTRAINT area_external_id_area_id_fkey FOREIGN KEY (area_id) REFERENCES core.area(id) ON DELETE CASCADE;


--
-- Name: area_external_id area_external_id_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area_external_id
    ADD CONSTRAINT area_external_id_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: area area_last_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area
    ADD CONSTRAINT area_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: area_metric area_metric_area_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area_metric
    ADD CONSTRAINT area_metric_area_id_fkey FOREIGN KEY (area_id) REFERENCES core.area(id);


--
-- Name: area_metric area_metric_metric_key_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area_metric
    ADD CONSTRAINT area_metric_metric_key_fkey FOREIGN KEY (metric_key) REFERENCES core.metric_def(key);


--
-- Name: area_metric area_metric_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area_metric
    ADD CONSTRAINT area_metric_run_id_fkey FOREIGN KEY (run_id) REFERENCES jobs.run(id);


--
-- Name: area_metric area_metric_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area_metric
    ADD CONSTRAINT area_metric_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: area area_parent_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area
    ADD CONSTRAINT area_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES core.area(id);


--
-- Name: area area_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.area
    ADD CONSTRAINT area_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: event event_city_area_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.event
    ADD CONSTRAINT event_city_area_id_fkey FOREIGN KEY (city_area_id) REFERENCES core.area(id);


--
-- Name: event event_last_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.event
    ADD CONSTRAINT event_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: event event_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.event
    ADD CONSTRAINT event_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: event event_venue_place_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.event
    ADD CONSTRAINT event_venue_place_id_fkey FOREIGN KEY (venue_place_id) REFERENCES core.place(id);


--
-- Name: listing listing_city_area_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing
    ADD CONSTRAINT listing_city_area_id_fkey FOREIGN KEY (city_area_id) REFERENCES core.area(id);


--
-- Name: listing_detail listing_detail_last_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_detail
    ADD CONSTRAINT listing_detail_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: listing_detail listing_detail_listing_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_detail
    ADD CONSTRAINT listing_detail_listing_id_fkey FOREIGN KEY (listing_id) REFERENCES core.listing(id) ON DELETE CASCADE;


--
-- Name: listing_detail listing_detail_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_detail
    ADD CONSTRAINT listing_detail_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES raw.record(id);


--
-- Name: listing_detail listing_detail_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_detail
    ADD CONSTRAINT listing_detail_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: listing_event listing_event_listing_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_event
    ADD CONSTRAINT listing_event_listing_id_fkey FOREIGN KEY (listing_id) REFERENCES core.listing(id) ON DELETE CASCADE;


--
-- Name: listing_event listing_event_raw_record_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_event
    ADD CONSTRAINT listing_event_raw_record_id_fkey FOREIGN KEY (raw_record_id) REFERENCES raw.record(id);


--
-- Name: listing_event listing_event_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_event
    ADD CONSTRAINT listing_event_run_id_fkey FOREIGN KEY (run_id) REFERENCES jobs.run(id);


--
-- Name: listing_event listing_event_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_event
    ADD CONSTRAINT listing_event_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: listing_external_id listing_external_id_listing_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_external_id
    ADD CONSTRAINT listing_external_id_listing_id_fkey FOREIGN KEY (listing_id) REFERENCES core.listing(id) ON DELETE CASCADE;


--
-- Name: listing listing_last_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing
    ADD CONSTRAINT listing_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: listing_photo listing_photo_last_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_photo
    ADD CONSTRAINT listing_photo_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: listing_photo listing_photo_listing_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_photo
    ADD CONSTRAINT listing_photo_listing_id_fkey FOREIGN KEY (listing_id) REFERENCES core.listing(id) ON DELETE CASCADE;


--
-- Name: listing_photo listing_photo_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing_photo
    ADD CONSTRAINT listing_photo_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: listing listing_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing
    ADD CONSTRAINT listing_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: listing listing_zip_area_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.listing
    ADD CONSTRAINT listing_zip_area_id_fkey FOREIGN KEY (zip_area_id) REFERENCES core.area(id);


--
-- Name: market_stat market_stat_area_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.market_stat
    ADD CONSTRAINT market_stat_area_id_fkey FOREIGN KEY (area_id) REFERENCES core.area(id);


--
-- Name: market_stat market_stat_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.market_stat
    ADD CONSTRAINT market_stat_run_id_fkey FOREIGN KEY (run_id) REFERENCES jobs.run(id);


--
-- Name: market_stat market_stat_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.market_stat
    ADD CONSTRAINT market_stat_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: metric_def metric_def_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.metric_def
    ADD CONSTRAINT metric_def_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: news_item news_item_last_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.news_item
    ADD CONSTRAINT news_item_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: news_item news_item_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.news_item
    ADD CONSTRAINT news_item_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: note note_author_user_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.note
    ADD CONSTRAINT note_author_user_id_fkey FOREIGN KEY (author_user_id) REFERENCES auth.app_user(id);


--
-- Name: place place_category_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.place
    ADD CONSTRAINT place_category_fkey FOREIGN KEY (category) REFERENCES core.place_category(key);


--
-- Name: place place_city_area_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.place
    ADD CONSTRAINT place_city_area_id_fkey FOREIGN KEY (city_area_id) REFERENCES core.area(id);


--
-- Name: place place_duplicate_of_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.place
    ADD CONSTRAINT place_duplicate_of_fkey FOREIGN KEY (duplicate_of) REFERENCES core.place(id);


--
-- Name: place place_last_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.place
    ADD CONSTRAINT place_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: place place_rule_area_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.place
    ADD CONSTRAINT place_rule_area_id_fkey FOREIGN KEY (rule_area_id) REFERENCES core.area(id);


--
-- Name: place place_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.place
    ADD CONSTRAINT place_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: ref_feature ref_feature_last_run_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.ref_feature
    ADD CONSTRAINT ref_feature_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: ref_feature ref_feature_layer_key_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.ref_feature
    ADD CONSTRAINT ref_feature_layer_key_fkey FOREIGN KEY (layer_key) REFERENCES core.ref_layer(key) ON DELETE CASCADE;


--
-- Name: ref_feature ref_feature_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.ref_feature
    ADD CONSTRAINT ref_feature_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: ref_layer ref_layer_source_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.ref_layer
    ADD CONSTRAINT ref_layer_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: source source_provider_key_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.source
    ADD CONSTRAINT source_provider_key_fkey FOREIGN KEY (provider_key) REFERENCES jobs.provider(key);


--
-- Name: submission submission_author_user_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.submission
    ADD CONSTRAINT submission_author_user_id_fkey FOREIGN KEY (author_user_id) REFERENCES auth.app_user(id);


--
-- Name: submission_item submission_item_change_set_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.submission_item
    ADD CONSTRAINT submission_item_change_set_id_fkey FOREIGN KEY (change_set_id) REFERENCES ops.change_set(id);


--
-- Name: submission_item submission_item_review_item_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.submission_item
    ADD CONSTRAINT submission_item_review_item_id_fkey FOREIGN KEY (review_item_id) REFERENCES ops.review_item(id);


--
-- Name: submission_item submission_item_submission_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.submission_item
    ADD CONSTRAINT submission_item_submission_id_fkey FOREIGN KEY (submission_id) REFERENCES core.submission(id) ON DELETE CASCADE;


--
-- Name: submission submission_mcp_call_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.submission
    ADD CONSTRAINT submission_mcp_call_id_fkey FOREIGN KEY (mcp_call_id) REFERENCES ops.mcp_call(id);


--
-- Name: submission submission_parser_usage_id_fkey; Type: FK CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.submission
    ADD CONSTRAINT submission_parser_usage_id_fkey FOREIGN KEY (parser_usage_id) REFERENCES ops.ai_usage(id);


--
-- Name: procrastinate_events procrastinate_events_job_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_events
    ADD CONSTRAINT procrastinate_events_job_id_fkey FOREIGN KEY (job_id) REFERENCES jobs.procrastinate_jobs(id) ON DELETE CASCADE;


--
-- Name: procrastinate_jobs procrastinate_jobs_worker_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_jobs
    ADD CONSTRAINT procrastinate_jobs_worker_id_fkey FOREIGN KEY (worker_id) REFERENCES jobs.procrastinate_workers(id) ON DELETE SET NULL;


--
-- Name: procrastinate_periodic_defers procrastinate_periodic_defers_job_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.procrastinate_periodic_defers
    ADD CONSTRAINT procrastinate_periodic_defers_job_id_fkey FOREIGN KEY (job_id) REFERENCES jobs.procrastinate_jobs(id);


--
-- Name: request_log request_log_provider_key_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.request_log
    ADD CONSTRAINT request_log_provider_key_fkey FOREIGN KEY (provider_key) REFERENCES jobs.provider(key);


--
-- Name: request_log request_log_run_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.request_log
    ADD CONSTRAINT request_log_run_id_fkey FOREIGN KEY (run_id) REFERENCES jobs.run(id);


--
-- Name: run run_area_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.run
    ADD CONSTRAINT run_area_id_fkey FOREIGN KEY (area_id) REFERENCES core.area(id);


--
-- Name: run run_schedule_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.run
    ADD CONSTRAINT run_schedule_id_fkey FOREIGN KEY (schedule_id) REFERENCES jobs.schedule(id);


--
-- Name: run run_source_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.run
    ADD CONSTRAINT run_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- Name: schedule schedule_area_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.schedule
    ADD CONSTRAINT schedule_area_id_fkey FOREIGN KEY (area_id) REFERENCES core.area(id);


--
-- Name: schedule schedule_provider_key_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.schedule
    ADD CONSTRAINT schedule_provider_key_fkey FOREIGN KEY (provider_key) REFERENCES jobs.provider(key);


--
-- Name: search_part search_part_area_id_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.search_part
    ADD CONSTRAINT search_part_area_id_fkey FOREIGN KEY (area_id) REFERENCES core.area(id);


--
-- Name: search_part search_part_provider_key_fkey; Type: FK CONSTRAINT; Schema: jobs; Owner: -
--

ALTER TABLE ONLY jobs.search_part
    ADD CONSTRAINT search_part_provider_key_fkey FOREIGN KEY (provider_key) REFERENCES jobs.provider(key);


--
-- Name: audit_log audit_log_change_set_id_fkey; Type: FK CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.audit_log
    ADD CONSTRAINT audit_log_change_set_id_fkey FOREIGN KEY (change_set_id) REFERENCES ops.change_set(id);


--
-- Name: audit_log audit_log_mcp_call_id_fkey; Type: FK CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.audit_log
    ADD CONSTRAINT audit_log_mcp_call_id_fkey FOREIGN KEY (mcp_call_id) REFERENCES ops.mcp_call(id);


--
-- Name: change_set change_set_submission_fk; Type: FK CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.change_set
    ADD CONSTRAINT change_set_submission_fk FOREIGN KEY (submission_id) REFERENCES core.submission(id);


--
-- Name: mcp_call mcp_call_oauth_client_id_fkey; Type: FK CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.mcp_call
    ADD CONSTRAINT mcp_call_oauth_client_id_fkey FOREIGN KEY (oauth_client_id) REFERENCES auth.oauth_client(id);


--
-- Name: mcp_call mcp_call_user_id_fkey; Type: FK CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.mcp_call
    ADD CONSTRAINT mcp_call_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id);


--
-- Name: notification notification_user_id_fkey; Type: FK CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.notification
    ADD CONSTRAINT notification_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id) ON DELETE CASCADE;


--
-- Name: outbox outbox_user_id_fkey; Type: FK CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.outbox
    ADD CONSTRAINT outbox_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id) ON DELETE CASCADE;


--
-- Name: push_subscription push_subscription_user_id_fkey; Type: FK CONSTRAINT; Schema: ops; Owner: -
--

ALTER TABLE ONLY ops.push_subscription
    ADD CONSTRAINT push_subscription_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.app_user(id) ON DELETE CASCADE;


--
-- Name: record record_first_run_id_fkey; Type: FK CONSTRAINT; Schema: raw; Owner: -
--

ALTER TABLE ONLY raw.record
    ADD CONSTRAINT record_first_run_id_fkey FOREIGN KEY (first_run_id) REFERENCES jobs.run(id);


--
-- Name: record record_last_run_id_fkey; Type: FK CONSTRAINT; Schema: raw; Owner: -
--

ALTER TABLE ONLY raw.record
    ADD CONSTRAINT record_last_run_id_fkey FOREIGN KEY (last_run_id) REFERENCES jobs.run(id);


--
-- Name: record record_mcp_call_id_fkey; Type: FK CONSTRAINT; Schema: raw; Owner: -
--

ALTER TABLE ONLY raw.record
    ADD CONSTRAINT record_mcp_call_id_fkey FOREIGN KEY (mcp_call_id) REFERENCES ops.mcp_call(id);


--
-- Name: record record_source_id_fkey; Type: FK CONSTRAINT; Schema: raw; Owner: -
--

ALTER TABLE ONLY raw.record
    ADD CONSTRAINT record_source_id_fkey FOREIGN KEY (source_id) REFERENCES core.source(id);


--
-- PostgreSQL database dump complete
--

\unrestrict dbmate


--
-- Dbmate schema migrations
--

INSERT INTO public.schema_migrations (version) VALUES
    ('0001'),
    ('0002'),
    ('0003'),
    ('0004'),
    ('0005'),
    ('0006'),
    ('0007'),
    ('0008'),
    ('0009'),
    ('0010'),
    ('0011'),
    ('0012');
