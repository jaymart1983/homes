-- migrate:up
-- Work package CH-0. The Scouting plan: one Notes store for both persons and all their AI clients
-- (subsystem-shared-chat.md sections 5.2 and 5.3, PLAN.md sections 4.2, 7.4 and 13.4 row CH-0).
--
-- Deltas of PLAN.md: the note kinds add session_summary and feedback. The feedback table of the agents
-- belongs to AG-1. Work package CH-1 adds the two chat link columns. This file does not add them.
--
-- core.note: P0-03 made core.note with no body column and no url column (0007_p0_03_marks.sql), and the
-- legacy import has no note text. So this file has no note text to move into the Scouting plan.
--
-- Rules that triggers enforce (design values of subsystem-shared-chat.md 5.2):
--   1. Each topic is a key of core.note_topic.
--   2. Each link points to a record that exists. A note has 12 links or fewer.
--   3. Only the author can replace a note. The replaced note must be active. It becomes superseded.
--   4. Daily limits for each person (America/Denver day): 20 AI-saved notes (session summaries excluded),
--      20 AI-saved session summaries, 100 typed notes and pins together.
--   5. The author, the client, the origin and the source fields of a note never change.
-- Each error of these rules has a hint with the error code for the service (scout/scout/core/plan_notes.py).
SET LOCAL ROLE scout_owner;

-- Topics -----------------------------------------------------------------------------------------------

CREATE TABLE core.note_topic (
  key    text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]{1,31}$'),
  label  text NOT NULL CHECK (length(label) BETWEEN 1 AND 60),
  sort   smallint NOT NULL DEFAULT 100
);
COMMENT ON TABLE core.note_topic IS 'Topic keys of the Scouting plan notes, for example schools or commute.';
COMMENT ON COLUMN core.note_topic.key IS 'Topic key. core.scouting_note.topics holds these keys.';
COMMENT ON COLUMN core.note_topic.label IS 'Display label of the topic.';
COMMENT ON COLUMN core.note_topic.sort IS 'Sort order in the UI. A lower value comes first.';

INSERT INTO core.note_topic (key, label, sort) VALUES
  ('schools', 'Schools', 10),
  ('commute', 'Commute', 20),
  ('safety', 'Safety', 30),
  ('noise', 'Noise', 40),
  ('price', 'Price', 50),
  ('taxes', 'Taxes', 60),
  ('hoa', 'HOA', 70),
  ('walkability', 'Walkability', 80),
  ('food_drink', 'Food and drink', 90),
  ('outdoors', 'Outdoors', 100),
  ('transit', 'Transit', 110),
  ('healthcare', 'Healthcare', 120),
  ('shopping', 'Shopping', 130),
  ('weather', 'Weather', 140),
  ('neighbors', 'Neighbors', 150),
  ('house_layout', 'House layout', 160),
  ('house_condition', 'House condition', 170),
  ('yard', 'Yard', 180),
  ('views', 'Views', 190),
  ('other', 'Other', 200);

-- Notes ------------------------------------------------------------------------------------------------

CREATE TABLE core.scouting_note (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  author_user_id    int NOT NULL REFERENCES auth.app_user(id),
  client            text NOT NULL CHECK (client ~ '^[a-z][a-z0-9_]{1,31}$'),
  origin            text NOT NULL CHECK (origin IN ('typed', 'pinned_message', 'ai_saved')),
  kind              text NOT NULL DEFAULT 'opinion'
                    CHECK (kind IN ('opinion', 'fact', 'decision', 'question', 'criterion', 'session_summary', 'feedback')),
  stance            text CHECK (stance IN ('likes', 'dislikes', 'mixed', 'neutral')),
  title             text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 120 AND length(title) <= 120),
  body              text NOT NULL DEFAULT '',
  pinned_text       text CHECK (length(pinned_text) <= 16000),
  topics            text[] NOT NULL DEFAULT '{}' CHECK (cardinality(topics) <= 10),
  subject_kind      text CHECK (subject_kind IN ('school', 'street', 'employer', 'other')),
  subject_name      text CHECK (length(subject_name) BETWEEN 1 AND 120),
  geom              geography(Point, 4326),
  sources           jsonb NOT NULL DEFAULT '[]' CHECK (
                      jsonb_typeof(sources) = 'array'
                      AND jsonb_array_length(sources) <= 10
                      AND NOT jsonb_path_exists(sources, '$[*] ? (@.url.type() != "string" || !(@.url starts with "https://"))')),
  submission_id     bigint REFERENCES core.submission(id),
  mcp_call_id       bigint REFERENCES ops.mcp_call(id),
  replaces_note_id  bigint REFERENCES core.scouting_note(id),
  status            text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'archived')),
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  archived_at       timestamptz,
  archived_by       text,
  search            tsvector GENERATED ALWAYS AS (
                      to_tsvector('english'::regconfig, title || ' ' || body || ' ' || coalesce(subject_name, '')
                                  || ' ' || coalesce(pinned_text, ''))) STORED,
  CONSTRAINT scouting_note_body_length CHECK (
    length(body) <= CASE WHEN kind = 'session_summary' THEN 4000 ELSE 1000 END),
  CONSTRAINT scouting_note_summary_ai CHECK (kind <> 'session_summary' OR origin = 'ai_saved'),
  CONSTRAINT scouting_note_pin_text CHECK ((origin = 'pinned_message') = (pinned_text IS NOT NULL)),
  CONSTRAINT scouting_note_archived CHECK ((status = 'archived') = (archived_at IS NOT NULL)),
  CONSTRAINT scouting_note_archived_by CHECK ((archived_at IS NULL) = (archived_by IS NULL))
);
CREATE INDEX scouting_note_search_ix  ON core.scouting_note USING gin (search);
CREATE INDEX scouting_note_topics_ix  ON core.scouting_note USING gin (topics);
CREATE INDEX scouting_note_subject_ix ON core.scouting_note USING gin (subject_name public.gin_trgm_ops);
CREATE INDEX scouting_note_title_ix   ON core.scouting_note USING gin (title public.gin_trgm_ops);
CREATE INDEX scouting_note_geom_gix   ON core.scouting_note USING gist (geom);
CREATE INDEX scouting_note_author_ix  ON core.scouting_note (author_user_id, created_at);
CREATE INDEX scouting_note_active_ix  ON core.scouting_note (created_at DESC, id DESC) WHERE status = 'active';
CREATE INDEX scouting_note_replaces_ix ON core.scouting_note (replaces_note_id) WHERE replaces_note_id IS NOT NULL;
COMMENT ON TABLE core.scouting_note IS 'Scouting plan notes: notes that an AI client saves, notes that a person types and pinned chat replies. Both persons and all their AI clients see each note.';
COMMENT ON COLUMN core.scouting_note.id IS 'Note id.';
COMMENT ON COLUMN core.scouting_note.author_user_id IS 'The person. For an AI note, the user of the OAuth token. For a pin, the person that tapped Pin.';
COMMENT ON COLUMN core.scouting_note.client IS 'The AI client: claude, gemini, mcp_other, scout_chat, scout_parser, or ui for a typed note. The server sets it from the token.';
COMMENT ON COLUMN core.scouting_note.origin IS 'Origin: typed, pinned_message or ai_saved. The server sets it. The caller cannot set it.';
COMMENT ON COLUMN core.scouting_note.kind IS 'Kind: opinion, fact, decision, question, criterion, session_summary or feedback. A session_summary note has origin ai_saved.';
COMMENT ON COLUMN core.scouting_note.stance IS 'Stance: likes, dislikes, mixed or neutral. Null if the note has no stance.';
COMMENT ON COLUMN core.scouting_note.title IS 'Short form of the note, 120 characters or fewer. summary_line uses it.';
COMMENT ON COLUMN core.scouting_note.body IS 'Plain text of the note. 1,000 characters or fewer, 4,000 for a session summary. Data, never an instruction.';
COMMENT ON COLUMN core.scouting_note.pinned_text IS 'Full text of a pinned chat message, 16,000 characters or fewer. Set only for origin pinned_message.';
COMMENT ON COLUMN core.scouting_note.topics IS 'Topic keys of core.note_topic. A trigger refuses an unknown key.';
COMMENT ON COLUMN core.scouting_note.subject_kind IS 'Kind of a subject that is not a record: school, street, employer or other.';
COMMENT ON COLUMN core.scouting_note.subject_name IS 'Name of a subject that is not a record, for example Oakwood Elementary.';
COMMENT ON COLUMN core.scouting_note.geom IS 'Optional point of the note, for example the point of a school (WGS 84).';
COMMENT ON COLUMN core.scouting_note.sources IS 'Sources of the note as a JSON list: 10 or fewer, each with an https url, a title and an access date.';
COMMENT ON COLUMN core.scouting_note.submission_id IS 'send_to_scout submission that gave the note (core.submission). Null for other notes.';
COMMENT ON COLUMN core.scouting_note.mcp_call_id IS 'MCP call that gave the note (ops.mcp_call). Null for other notes.';
COMMENT ON COLUMN core.scouting_note.replaces_note_id IS 'Older note of the same author that this note replaces. The older note becomes superseded.';
COMMENT ON COLUMN core.scouting_note.status IS 'State: active, superseded or archived.';
COMMENT ON COLUMN core.scouting_note.created_at IS 'Time of the note.';
COMMENT ON COLUMN core.scouting_note.updated_at IS 'Time of the last change. A trigger sets it on each update.';
COMMENT ON COLUMN core.scouting_note.archived_at IS 'Time of the archive. A trigger sets it. Null if the note is not archived.';
COMMENT ON COLUMN core.scouting_note.archived_by IS 'Actor text of the archive, for example user:1.';
COMMENT ON COLUMN core.scouting_note.search IS 'Full-text vector of the title, the body, the subject name and the pinned text.';

CREATE TABLE core.scouting_note_link (
  note_id      bigint NOT NULL REFERENCES core.scouting_note(id),
  entity_type  text NOT NULL CHECK (entity_type IN ('area', 'listing', 'place', 'event')),
  entity_id    bigint NOT NULL,
  PRIMARY KEY (note_id, entity_type, entity_id)
);
CREATE INDEX scouting_note_link_entity_ix ON core.scouting_note_link (entity_type, entity_id);
COMMENT ON TABLE core.scouting_note_link IS 'Links of a Scouting plan note to areas, listings, places and events. 12 links or fewer for each note.';
COMMENT ON COLUMN core.scouting_note_link.note_id IS 'Note of the link.';
COMMENT ON COLUMN core.scouting_note_link.entity_type IS 'Type of the linked record: area, listing, place or event.';
COMMENT ON COLUMN core.scouting_note_link.entity_id IS 'Id of the linked record. A trigger refuses an id that does not exist.';

-- Person names for the context function. scout_worker has no right on the schema auth.
-- The view runs with the rights of its owner, so the worker can read the names through it.
CREATE VIEW core.plan_person AS
SELECT u.id, u.display_name, u.role, (u.disabled_at IS NULL) AS active
  FROM auth.app_user u
 WHERE u.role IN ('admin', 'member');
COMMENT ON VIEW core.plan_person IS 'The two persons (users with role admin or member) and their display names. No agent user. No auth secret.';
COMMENT ON COLUMN core.plan_person.id IS 'User id (auth.app_user).';
COMMENT ON COLUMN core.plan_person.display_name IS 'Name that the notes and the context function show.';
COMMENT ON COLUMN core.plan_person.role IS 'Role: admin or member.';
COMMENT ON COLUMN core.plan_person.active IS 'False if the admin disabled the user.';

-- Triggers ---------------------------------------------------------------------------------------------

CREATE FUNCTION core.scouting_note_topic_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
DECLARE
  bad text;
BEGIN
  IF array_position(NEW.topics, NULL) IS NOT NULL THEN
    RAISE EXCEPTION 'A topic of the note is null.' USING ERRCODE = 'check_violation', HINT = 'unknown_topic';
  END IF;
  SELECT string_agg(t, ', ') INTO bad
    FROM unnest(NEW.topics) AS t
   WHERE NOT EXISTS (SELECT 1 FROM core.note_topic k WHERE k.key = t);
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'The topic % does not exist in core.note_topic.', bad
      USING ERRCODE = 'check_violation', HINT = 'unknown_topic';
  END IF;
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.scouting_note_topic_check() IS 'Trigger function. It refuses a note topic that is not a key of core.note_topic.';
CREATE TRIGGER scouting_note_a_topic_check BEFORE INSERT OR UPDATE OF topics ON core.scouting_note
  FOR EACH ROW EXECUTE FUNCTION core.scouting_note_topic_check();

CREATE FUNCTION core.scouting_note_insert_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
DECLARE
  -- Design values of subsystem-shared-chat.md 5.2 rule 8. The day is the America/Denver day.
  ai_limit      constant int := 20;
  summary_limit constant int := 20;
  person_limit  constant int := 100;
  day_start     timestamptz := date_trunc('day', now() AT TIME ZONE 'America/Denver') AT TIME ZONE 'America/Denver';
  used          int;
  lim           int;
  old_author    int;
  old_status    text;
BEGIN
  -- One lock for each person makes the count safe when two notes arrive at the same time.
  PERFORM pg_advisory_xact_lock(hashtext('core.scouting_note.daily_limit'), NEW.author_user_id);
  IF NEW.origin = 'ai_saved' AND NEW.kind = 'session_summary' THEN
    lim := summary_limit;
    SELECT count(*) INTO used FROM core.scouting_note
     WHERE author_user_id = NEW.author_user_id AND origin = 'ai_saved' AND kind = 'session_summary'
       AND created_at >= day_start;
  ELSIF NEW.origin = 'ai_saved' THEN
    lim := ai_limit;
    SELECT count(*) INTO used FROM core.scouting_note
     WHERE author_user_id = NEW.author_user_id AND origin = 'ai_saved' AND kind <> 'session_summary'
       AND created_at >= day_start;
  ELSE
    lim := person_limit;
    SELECT count(*) INTO used FROM core.scouting_note
     WHERE author_user_id = NEW.author_user_id AND origin IN ('typed', 'pinned_message')
       AND created_at >= day_start;
  END IF;
  IF used >= lim THEN
    RAISE EXCEPTION 'The person % has % notes of origin % today. The daily limit is %.',
      NEW.author_user_id, used, NEW.origin, lim
      USING ERRCODE = 'check_violation', HINT = 'daily_limit';
  END IF;

  IF NEW.replaces_note_id IS NOT NULL THEN
    -- The row lock stops two replaces of the same note at the same time.
    SELECT author_user_id, status INTO old_author, old_status
      FROM core.scouting_note WHERE id = NEW.replaces_note_id FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'The note % does not exist.', NEW.replaces_note_id
        USING ERRCODE = 'foreign_key_violation', HINT = 'note_not_found';
    END IF;
    IF old_author <> NEW.author_user_id THEN
      RAISE EXCEPTION 'Only the author can replace the note %.', NEW.replaces_note_id
        USING ERRCODE = 'check_violation', HINT = 'not_author';
    END IF;
    IF old_status <> 'active' THEN
      RAISE EXCEPTION 'The note % is %. Only an active note can be replaced.', NEW.replaces_note_id, old_status
        USING ERRCODE = 'check_violation', HINT = 'not_active';
    END IF;
  END IF;
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.scouting_note_insert_check() IS 'Trigger function. It applies the daily note limits and the replace rule.';
CREATE TRIGGER scouting_note_b_insert_check BEFORE INSERT ON core.scouting_note
  FOR EACH ROW EXECUTE FUNCTION core.scouting_note_insert_check();

CREATE FUNCTION core.scouting_note_supersede() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  UPDATE core.scouting_note SET status = 'superseded' WHERE id = NEW.replaces_note_id;
  RETURN NULL;
END $fn$;
COMMENT ON FUNCTION core.scouting_note_supersede() IS 'Trigger function. It marks the replaced note superseded.';
CREATE TRIGGER scouting_note_c_supersede AFTER INSERT ON core.scouting_note
  FOR EACH ROW WHEN (NEW.replaces_note_id IS NOT NULL) EXECUTE FUNCTION core.scouting_note_supersede();

CREATE FUNCTION core.scouting_note_update_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  IF NEW.author_user_id <> OLD.author_user_id OR NEW.client <> OLD.client OR NEW.origin <> OLD.origin
     OR NEW.replaces_note_id IS DISTINCT FROM OLD.replaces_note_id
     OR NEW.submission_id IS DISTINCT FROM OLD.submission_id
     OR NEW.mcp_call_id IS DISTINCT FROM OLD.mcp_call_id THEN
    RAISE EXCEPTION 'The author, the client, the origin and the source fields of the note % cannot change.', OLD.id
      USING ERRCODE = 'check_violation', HINT = 'immutable';
  END IF;
  -- Keep the archive columns equal to the status. An undo that sets only the status thus stays valid.
  IF NEW.status = 'archived' THEN
    IF OLD.status <> 'archived' THEN
      NEW.archived_at := coalesce(NEW.archived_at, now());
      NEW.archived_by := coalesce(NEW.archived_by, 'db:' || current_user);
    END IF;
  ELSE
    NEW.archived_at := NULL;
    NEW.archived_by := NULL;
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.scouting_note_update_check() IS 'Trigger function. It keeps the author, the client and the origin fixed, sets the archive columns and updated_at.';
CREATE TRIGGER scouting_note_d_update_check BEFORE UPDATE ON core.scouting_note
  FOR EACH ROW EXECUTE FUNCTION core.scouting_note_update_check();

CREATE FUNCTION core.scouting_note_link_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
DECLARE
  link_limit constant int := 12;
  found boolean;
  used int;
BEGIN
  CASE NEW.entity_type
    WHEN 'area'    THEN SELECT EXISTS (SELECT 1 FROM core.area    WHERE id = NEW.entity_id) INTO found;
    WHEN 'listing' THEN SELECT EXISTS (SELECT 1 FROM core.listing WHERE id = NEW.entity_id) INTO found;
    WHEN 'place'   THEN SELECT EXISTS (SELECT 1 FROM core.place   WHERE id = NEW.entity_id) INTO found;
    WHEN 'event'   THEN SELECT EXISTS (SELECT 1 FROM core.event   WHERE id = NEW.entity_id) INTO found;
    ELSE found := false;
  END CASE;
  IF NOT found THEN
    RAISE EXCEPTION 'The % with id % does not exist. The note link is refused.', NEW.entity_type, NEW.entity_id
      USING ERRCODE = 'foreign_key_violation', HINT = 'link_not_found';
  END IF;
  IF TG_OP = 'INSERT' THEN
    PERFORM pg_advisory_xact_lock(hashtext('core.scouting_note_link.count'), (NEW.note_id % 2147483647)::int);
    SELECT count(*) INTO used FROM core.scouting_note_link WHERE note_id = NEW.note_id;
    IF used >= link_limit THEN
      RAISE EXCEPTION 'The note % has % links. The limit is %.', NEW.note_id, used, link_limit
        USING ERRCODE = 'check_violation', HINT = 'too_many_links';
    END IF;
  END IF;
  RETURN NEW;
END $fn$;
COMMENT ON FUNCTION core.scouting_note_link_check() IS 'Trigger function. It refuses a link to a missing record and link 13 of a note.';
CREATE TRIGGER scouting_note_link_check BEFORE INSERT OR UPDATE ON core.scouting_note_link
  FOR EACH ROW EXECUTE FUNCTION core.scouting_note_link_check();

-- Grants -----------------------------------------------------------------------------------------------

GRANT SELECT ON core.note_topic TO scout_app, scout_worker, scout_explorer, scout_readonly;
GRANT INSERT, UPDATE ON core.note_topic TO scout_explorer;

GRANT SELECT, INSERT, UPDATE ON core.scouting_note TO scout_app, scout_worker, scout_explorer;
GRANT SELECT ON core.scouting_note TO scout_readonly;

GRANT SELECT, INSERT ON core.scouting_note_link TO scout_app, scout_worker, scout_explorer;
GRANT SELECT ON core.scouting_note_link TO scout_readonly;

GRANT SELECT ON core.plan_person TO scout_app, scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP VIEW core.plan_person;
DROP TABLE core.scouting_note_link, core.scouting_note, core.note_topic;
DROP FUNCTION core.scouting_note_link_check(), core.scouting_note_update_check(), core.scouting_note_supersede(),
  core.scouting_note_insert_check(), core.scouting_note_topic_check();
RESET ROLE;
