-- migrate:up
-- Work package AG-1. Agent schema (subsystem-ai-agents.md sections 3.1, 5.1, 6.2, 6.5 and 7.2,
-- subsystem-shared-chat.md section 5b.2, PLAN.md section 13.7 row AG-1 with the chat delta).
-- This file creates jobs.agent_job, jobs.agent_run, jobs.agent_job_watch, core.photo_criterion,
-- core.screen_item, core.photo_finding, core.candidate, core.research_report and core.finding_feedback.
-- It adds photo_key and room_tag to core.listing_photo. It adds the setting agents.paused (on).
-- The role agent (auth.app_user.role) and the source ai-agent (core.source) come from P0-03.
--
-- Foreign keys that this file does not add:
--   1. saved_search_id (core.photo_criterion, core.screen_item, core.candidate) to core.saved_search (UI-01).
--      0811_ag_1_saved_search_fk.sql adds these keys.
--   2. jobs.agent_job_watch.thread_id to core.chat_thread and message_id to core.chat_message (CH-1).
--      CH-1 creates the target tables after this file and adds these keys in its own migration.
SET LOCAL ROLE scout_owner;

-- Photo keys -----------------------------------------------------------------------------------------

ALTER TABLE core.listing_photo
  ADD COLUMN photo_key text CHECK (photo_key IS NULL OR photo_key ~ '^[A-Za-z0-9_-]{1,80}$'),
  ADD COLUMN room_tag  text CHECK (room_tag IS NULL OR length(room_tag) BETWEEN 1 AND 80);
CREATE INDEX listing_photo_key_ix ON core.listing_photo (listing_id, photo_key) WHERE photo_key IS NOT NULL;
COMMENT ON COLUMN core.listing_photo.photo_key IS 'Stable photo key <mlsId>_<n>_<version> from the file name of the photo URL. It does not change when the listing agent reorders the photos. AI findings refer to it.';
COMMENT ON COLUMN core.listing_photo.room_tag IS 'Redfin room tag of the photo from the detail response, for example Living. Null if the source gives no tag.';

-- Agent jobs -----------------------------------------------------------------------------------------

CREATE TABLE jobs.agent_job (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind             text NOT NULL CHECK (kind IN ('favorite_research', 'candidate_screen')),
  listing_id       bigint REFERENCES core.listing(id),
  origin           text NOT NULL DEFAULT 'favorite'
                   CHECK (origin IN ('favorite', 'schedule', 'chat', 'mcp', 'button')),
  params           jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(params) = 'object'),
  requested_by     text NOT NULL CHECK (length(requested_by) BETWEEN 1 AND 120),
  state            text NOT NULL DEFAULT 'queued'
                   CHECK (state IN ('queued', 'fired', 'claimed', 'done', 'failed', 'cancelled')),
  not_before       timestamptz NOT NULL DEFAULT now(),
  attempts         smallint NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  fired_at         timestamptz,
  claimed_at       timestamptz,
  lease_until      timestamptz,
  claim_token_hash bytea CHECK (claim_token_hash IS NULL OR octet_length(claim_token_hash) = 32),
  session_url      text CHECK (session_url IS NULL OR session_url ~ '^https://'),
  finished_at      timestamptz,
  error            text CHECK (error IS NULL OR length(error) BETWEEN 1 AND 2000),
  created_at       timestamptz NOT NULL DEFAULT now(),
  -- A research job is for one listing. A candidate job is for the pool, not for one listing.
  CONSTRAINT agent_job_listing_kind CHECK ((kind = 'favorite_research') = (listing_id IS NOT NULL)),
  -- A candidate job never comes from a favorite. A writer must set the origin.
  CONSTRAINT agent_job_candidate_origin CHECK (kind <> 'candidate_screen' OR origin <> 'favorite'),
  CONSTRAINT agent_job_fired_time CHECK (state <> 'fired' OR fired_at IS NOT NULL),
  CONSTRAINT agent_job_claim_lease CHECK (
    state <> 'claimed' OR (claimed_at IS NOT NULL AND lease_until IS NOT NULL AND claim_token_hash IS NOT NULL)),
  CONSTRAINT agent_job_finished_time CHECK ((state IN ('done', 'failed', 'cancelled')) = (finished_at IS NOT NULL)),
  CONSTRAINT agent_job_failed_error CHECK (state <> 'failed' OR error IS NOT NULL)
);
-- One open job for each kind and listing. All candidate jobs share the listing value 0.
CREATE UNIQUE INDEX agent_job_open_ux ON jobs.agent_job (kind, coalesce(listing_id, 0))
  WHERE state IN ('queued', 'fired', 'claimed');
CREATE INDEX agent_job_due_ix ON jobs.agent_job (not_before) WHERE state = 'queued';
CREATE INDEX agent_job_listing_ix ON jobs.agent_job (listing_id, created_at DESC) WHERE listing_id IS NOT NULL;
CREATE INDEX agent_job_kind_time_ix ON jobs.agent_job (kind, created_at);
COMMENT ON TABLE jobs.agent_job IS 'Queue of cloud agent jobs. The app and the worker write rows. Only the worker fires a job. A session claims a job through the agent MCP path.';
COMMENT ON COLUMN jobs.agent_job.id IS 'Job id. The fire payload text is job:<id>.';
COMMENT ON COLUMN jobs.agent_job.kind IS 'Job kind: favorite_research (one listing) or candidate_screen (the pool).';
COMMENT ON COLUMN jobs.agent_job.listing_id IS 'Listing of a favorite_research job. Null for a candidate_screen job.';
COMMENT ON COLUMN jobs.agent_job.origin IS 'Start of the job: favorite, schedule, chat, mcp or button. The favorite check of the worker applies only to the origin favorite.';
COMMENT ON COLUMN jobs.agent_job.params IS 'Job parameters as a JSON object, for example {"search_id": 4, "reason": "manual"}. claim_screen_batch reads them through the claim token.';
COMMENT ON COLUMN jobs.agent_job.requested_by IS 'Actor text of the requester, for example user:2 or schedule.';
COMMENT ON COLUMN jobs.agent_job.state IS 'Job state: queued, fired, claimed, done, failed or cancelled. queued, fired and claimed are open states.';
COMMENT ON COLUMN jobs.agent_job.not_before IS 'The worker does not fire the job before this time. The weekly limit can move it to the next Monday.';
COMMENT ON COLUMN jobs.agent_job.attempts IS 'Count of repairs (fire without a claim, or an expired lease). The worker sets failed at 3.';
COMMENT ON COLUMN jobs.agent_job.fired_at IS 'Time of the last successful fire request.';
COMMENT ON COLUMN jobs.agent_job.claimed_at IS 'Time of the last claim by a session (start_agent_job).';
COMMENT ON COLUMN jobs.agent_job.lease_until IS 'End of the claim lease. A write after this time fails.';
COMMENT ON COLUMN jobs.agent_job.claim_token_hash IS 'SHA-256 hash of the claim token (32 bytes). The plain token goes only to the session.';
COMMENT ON COLUMN jobs.agent_job.session_url IS 'Cloud session URL from the fire response. Only the admin sees it.';
COMMENT ON COLUMN jobs.agent_job.finished_at IS 'Time when the job became done, failed or cancelled. Null for an open job.';
COMMENT ON COLUMN jobs.agent_job.error IS 'Short error text of a failed job. It holds no token.';
COMMENT ON COLUMN jobs.agent_job.created_at IS 'Time when the row was created. The weekly limit counts jobs by this time.';

CREATE TABLE jobs.agent_run (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_id          bigint NOT NULL REFERENCES jobs.agent_job(id),
  task            text NOT NULL CHECK (task IN ('favorite', 'candidates')),
  criteria        jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(criteria) = 'object'),
  started_at      timestamptz NOT NULL DEFAULT now(),
  finished_at     timestamptz,
  outcome         text CHECK (outcome IN ('ok', 'partial', 'photo_error', 'stopped', 'lease_expired', 'error')),
  items_claimed   int NOT NULL DEFAULT 0 CHECK (items_claimed >= 0),
  items_done      int NOT NULL DEFAULT 0 CHECK (items_done >= 0),
  agent_note      text CHECK (agent_note IS NULL OR length(agent_note) <= 500),
  session_url     text CHECK (session_url IS NULL OR session_url ~ '^https://'),
  CONSTRAINT agent_run_items CHECK (items_done <= items_claimed),
  CONSTRAINT agent_run_finished CHECK ((outcome IS NULL) = (finished_at IS NULL))
);
CREATE INDEX agent_run_job_ix ON jobs.agent_run (job_id);
COMMENT ON TABLE jobs.agent_run IS 'One run of a cloud agent session on one claimed job. finish_agent_run or the lease end closes it.';
COMMENT ON COLUMN jobs.agent_run.id IS 'Run id.';
COMMENT ON COLUMN jobs.agent_run.job_id IS 'Job of the run.';
COMMENT ON COLUMN jobs.agent_run.task IS 'Task of the session: favorite or candidates.';
COMMENT ON COLUMN jobs.agent_run.criteria IS 'Filters and photo criteria of each claimed search, with the criteria version, as a JSON object.';
COMMENT ON COLUMN jobs.agent_run.started_at IS 'Time when the run started.';
COMMENT ON COLUMN jobs.agent_run.finished_at IS 'Time when the run ended. Null while the run is open.';
COMMENT ON COLUMN jobs.agent_run.outcome IS 'Outcome: ok, partial, photo_error, stopped, lease_expired or error. Null while the run is open.';
COMMENT ON COLUMN jobs.agent_run.items_claimed IS 'Count of claimed screen items.';
COMMENT ON COLUMN jobs.agent_run.items_done IS 'Count of finished screen items.';
COMMENT ON COLUMN jobs.agent_run.agent_note IS 'Note of the agent, 500 characters or fewer. Untrusted text. Show it as plain text only.';
COMMENT ON COLUMN jobs.agent_run.session_url IS 'Cloud session URL of the run. Only the admin sees it.';

-- Watches of chat threads on a job (subsystem-shared-chat.md section 5b.2).
-- CH-1 creates core.chat_thread and core.chat_message and adds the two foreign keys.
CREATE TABLE jobs.agent_job_watch (
  job_id      bigint NOT NULL REFERENCES jobs.agent_job(id),
  thread_id   bigint NOT NULL,
  message_id  bigint NOT NULL UNIQUE,
  created_by  int    NOT NULL REFERENCES auth.app_user(id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (job_id, thread_id)
);
COMMENT ON TABLE jobs.agent_job_watch IS 'Chat threads that watch an agent job. The worker updates the job_status message of each watch and writes a job_result message when the job is done.';
COMMENT ON COLUMN jobs.agent_job_watch.job_id IS 'Watched job.';
COMMENT ON COLUMN jobs.agent_job_watch.thread_id IS 'Watching chat thread (core.chat_thread). CH-1 adds the foreign key.';
COMMENT ON COLUMN jobs.agent_job_watch.message_id IS 'The job_status message in the thread (core.chat_message). CH-1 adds the foreign key.';
COMMENT ON COLUMN jobs.agent_job_watch.created_by IS 'Person that started the job or attached the thread.';
COMMENT ON COLUMN jobs.agent_job_watch.created_at IS 'Time when the row was created.';

-- Photo criteria -------------------------------------------------------------------------------------

CREATE TABLE core.photo_criterion (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  saved_search_id  bigint   NOT NULL,
  key              text     NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{0,63}$'),
  label            text     NOT NULL CHECK (length(label) BETWEEN 1 AND 60),
  definition       text     NOT NULL CHECK (length(definition) BETWEEN 1 AND 400),
  importance       text     NOT NULL CHECK (importance IN ('must', 'nice')),
  weight           smallint NOT NULL DEFAULT 3 CHECK (weight BETWEEN 1 AND 5),
  where_visible    text     NOT NULL CHECK (where_visible IN ('interior', 'exterior', 'view', 'any')),
  not_evidence     text     CHECK (not_evidence IS NULL OR length(not_evidence) <= 400),
  keywords         text[]   NOT NULL DEFAULT '{}' CHECK (cardinality(keywords) <= 30),
  photo_tags       text[]   NOT NULL DEFAULT '{}' CHECK (cardinality(photo_tags) <= 30),
  active           boolean  NOT NULL DEFAULT true,
  sort             smallint NOT NULL DEFAULT 100,
  CONSTRAINT photo_criterion_key_ux UNIQUE (saved_search_id, key)
);
SELECT ops.add_provenance_columns('core.photo_criterion');
CREATE INDEX photo_criterion_search_ix ON core.photo_criterion (saved_search_id, sort) WHERE active;
COMMENT ON TABLE core.photo_criterion IS 'Plain-word photo criteria of an AI-screened saved search. One service writes each change. A removal sets active to false.';
COMMENT ON COLUMN core.photo_criterion.id IS 'Criterion id.';
COMMENT ON COLUMN core.photo_criterion.saved_search_id IS 'Saved search of the criterion (core.saved_search). The package that creates core.saved_search adds the foreign key.';
COMMENT ON COLUMN core.photo_criterion.key IS 'Stable key in the search, for example living_room_large_windows.';
COMMENT ON COLUMN core.photo_criterion.label IS 'Short label for the chips, 60 characters or fewer.';
COMMENT ON COLUMN core.photo_criterion.definition IS 'Operational definition for the AI, 400 characters or fewer.';
COMMENT ON COLUMN core.photo_criterion.importance IS 'Importance: must or nice. A must criterion sorts a listing into a list. The AI never rejects a listing.';
COMMENT ON COLUMN core.photo_criterion.weight IS 'Weight from 1 to 5 for the score.';
COMMENT ON COLUMN core.photo_criterion.where_visible IS 'Where a photo can show it: interior, exterior, view or any.';
COMMENT ON COLUMN core.photo_criterion.not_evidence IS 'What does not count as evidence, for example drone photos or community photos.';
COMMENT ON COLUMN core.photo_criterion.keywords IS 'Words for the code signal in the listing description.';
COMMENT ON COLUMN core.photo_criterion.photo_tags IS 'Redfin room tags that point at the right photos.';
COMMENT ON COLUMN core.photo_criterion.active IS 'True if the agent uses the criterion. A removal sets false.';
COMMENT ON COLUMN core.photo_criterion.sort IS 'Sort position in the editor and on the chips.';

-- Screen pool ----------------------------------------------------------------------------------------

CREATE TABLE core.screen_item (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id       bigint  NOT NULL REFERENCES core.listing(id),
  saved_search_id  bigint  NOT NULL,
  criteria_version int     NOT NULL CHECK (criteria_version >= 1),
  photo_set        text    NOT NULL CHECK (length(photo_set) BETWEEN 1 AND 128),
  had_text         boolean NOT NULL,
  reason           text    NOT NULL
                   CHECK (reason IN ('new', 'price_band', 'new_photos', 'new_text', 'criteria_change', 'manual', 'backlog')),
  code_signals     jsonb   NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(code_signals) = 'object'),
  state            text    NOT NULL DEFAULT 'pool'
                   CHECK (state IN ('pool', 'claimed', 'screened', 'verified', 'expired')),
  result           text    CHECK (result IN ('match', 'not_shown', 'weak', 'low_score')),
  run_id           bigint  REFERENCES jobs.agent_run(id),
  queued_at        timestamptz NOT NULL DEFAULT now(),
  expired_at       timestamptz,
  CONSTRAINT screen_item_once UNIQUE (listing_id, saved_search_id, criteria_version, photo_set, had_text),
  CONSTRAINT screen_item_claim_run CHECK (state <> 'claimed' OR run_id IS NOT NULL),
  -- The code rule sets the result at the screen. Only a screened or verified item has a result.
  CONSTRAINT screen_item_result_state CHECK ((result IS NOT NULL) = (state IN ('screened', 'verified'))),
  CONSTRAINT screen_item_expired_time CHECK ((state = 'expired') = (expired_at IS NOT NULL))
);
CREATE INDEX screen_item_pool_ix ON core.screen_item (saved_search_id, reason, queued_at) WHERE state = 'pool';
CREATE INDEX screen_item_listing_ix ON core.screen_item (listing_id);
CREATE INDEX screen_item_run_ix ON core.screen_item (run_id) WHERE run_id IS NOT NULL;
COMMENT ON TABLE core.screen_item IS 'Pool of the candidate agent. One row for each listing, search, criteria version, photo set and text state. The pool builder writes it in code.';
COMMENT ON COLUMN core.screen_item.id IS 'Screen item id.';
COMMENT ON COLUMN core.screen_item.listing_id IS 'Listing to screen.';
COMMENT ON COLUMN core.screen_item.saved_search_id IS 'AI-screened saved search (core.saved_search). The package that creates core.saved_search adds the foreign key.';
COMMENT ON COLUMN core.screen_item.criteria_version IS 'Criteria version of the search when the item was queued.';
COMMENT ON COLUMN core.screen_item.photo_set IS 'Hash of the sorted photo keys of the listing.';
COMMENT ON COLUMN core.screen_item.had_text IS 'True if a description existed when the item was queued.';
COMMENT ON COLUMN core.screen_item.reason IS 'Reason: new, price_band, new_photos, new_text, criteria_change, manual or backlog.';
COMMENT ON COLUMN core.screen_item.code_signals IS 'Code signals for each criterion: keyword hits, photo indexes with a matching room tag, code facts.';
COMMENT ON COLUMN core.screen_item.state IS 'State: pool, claimed, screened, verified or expired.';
COMMENT ON COLUMN core.screen_item.result IS 'Result of the code rule after the screen: match, not_shown, weak or low_score. Null before the screen.';
COMMENT ON COLUMN core.screen_item.run_id IS 'Run that claimed the item.';
COMMENT ON COLUMN core.screen_item.queued_at IS 'Time when the pool builder wrote the item.';
COMMENT ON COLUMN core.screen_item.expired_at IS 'Time when the item expired: the listing left active or coming-soon status, or a newer item replaced it.';

-- Findings -------------------------------------------------------------------------------------------

CREATE TABLE core.photo_finding (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id       bigint NOT NULL REFERENCES core.listing(id),
  criterion_id     bigint NOT NULL REFERENCES core.photo_criterion(id),
  run_id           bigint NOT NULL REFERENCES jobs.agent_run(id),
  stage            text   NOT NULL CHECK (stage IN ('screen', 'verify')),
  model            text   NOT NULL CHECK (length(model) BETWEEN 1 AND 100),
  criteria_version int    CHECK (criteria_version >= 1),
  photo_set        text   NOT NULL CHECK (length(photo_set) BETWEEN 1 AND 128),
  verdict          text   NOT NULL CHECK (verdict IN ('yes', 'no', 'unclear', 'not_shown')),
  confidence       text   NOT NULL CHECK (confidence IN ('high', 'medium', 'low')),
  evidence         jsonb  NOT NULL DEFAULT '[]'
                   CHECK (jsonb_typeof(evidence) = 'array' AND jsonb_array_length(evidence) <= 3),
  reason           text   NOT NULL
                   CHECK (length(reason) BETWEEN 1 AND 400
                          AND cardinality(regexp_split_to_array(btrim(reason), '\s+')) <= 25),
  source           text   NOT NULL CHECK (source IN ('photo', 'text', 'both', 'code')),
  created_at       timestamptz NOT NULL DEFAULT now(),
  -- A yes or a no needs one photo or more. A text or code finding quotes its words in the reason.
  CONSTRAINT photo_finding_yes_no_evidence CHECK (
    verdict NOT IN ('yes', 'no') OR source IN ('text', 'code') OR jsonb_array_length(evidence) >= 1)
);
CREATE INDEX photo_finding_listing_ix ON core.photo_finding (listing_id, criterion_id, created_at DESC);
CREATE INDEX photo_finding_run_ix ON core.photo_finding (run_id);
COMMENT ON TABLE core.photo_finding IS 'AI findings: one row for each listing, criterion and stage of a run. Append-only. No role can change or delete a row.';
COMMENT ON COLUMN core.photo_finding.id IS 'Finding id.';
COMMENT ON COLUMN core.photo_finding.listing_id IS 'Listing of the finding.';
COMMENT ON COLUMN core.photo_finding.criterion_id IS 'Photo criterion of the finding.';
COMMENT ON COLUMN core.photo_finding.run_id IS 'Run that wrote the finding.';
COMMENT ON COLUMN core.photo_finding.stage IS 'Stage: screen (Haiku contact sheets) or verify (Opus photos).';
COMMENT ON COLUMN core.photo_finding.model IS 'Model that the session reported, for example claude-opus-5-5. Not verified by Scout.';
COMMENT ON COLUMN core.photo_finding.criteria_version IS 'Criteria version that the run used.';
COMMENT ON COLUMN core.photo_finding.photo_set IS 'Hash of the sorted photo keys that the run used.';
COMMENT ON COLUMN core.photo_finding.verdict IS 'Verdict: yes, no, unclear or not_shown. not_shown means that no photo shows the area. It is different from no.';
COMMENT ON COLUMN core.photo_finding.confidence IS 'Confidence word: high, medium or low. A no with low confidence counts as unclear.';
COMMENT ON COLUMN core.photo_finding.evidence IS 'Up to 3 evidence items as a JSON list: photo_key, seq and an optional region. A region box is approximate.';
COMMENT ON COLUMN core.photo_finding.reason IS 'Reason of the model, 25 words or fewer. Untrusted text. Show it as plain text only.';
COMMENT ON COLUMN core.photo_finding.source IS 'Basis of the verdict: photo, text, both or code.';
COMMENT ON COLUMN core.photo_finding.created_at IS 'Time when the row was created.';

-- Candidates -----------------------------------------------------------------------------------------

CREATE TABLE core.candidate (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id        bigint  NOT NULL REFERENCES core.listing(id),
  saved_search_id   bigint  NOT NULL,
  state             text    NOT NULL DEFAULT 'new' CHECK (state IN ('new', 'favorite', 'not_for_us')),
  verified          boolean NOT NULL DEFAULT false,
  not_shown         boolean NOT NULL DEFAULT false,
  score             int     NOT NULL CHECK (score >= 0),
  first_reviewed_at timestamptz NOT NULL,
  last_reviewed_at  timestamptz NOT NULL,
  decided_by        text    CHECK (decided_by IS NULL OR length(decided_by) BETWEEN 1 AND 120),
  decided_at        timestamptz,
  CONSTRAINT candidate_once UNIQUE (listing_id, saved_search_id),
  CONSTRAINT candidate_decided_pair CHECK ((decided_by IS NULL) = (decided_at IS NULL)),
  CONSTRAINT candidate_review_order CHECK (last_reviewed_at >= first_reviewed_at)
);
CREATE INDEX candidate_list_ix ON core.candidate (state, saved_search_id, score DESC);
COMMENT ON TABLE core.candidate IS 'Candidates from the candidate agent. The AI never rejects a listing. A person decides each candidate. No role deletes a row.';
COMMENT ON COLUMN core.candidate.id IS 'Candidate id.';
COMMENT ON COLUMN core.candidate.listing_id IS 'Listing of the candidate.';
COMMENT ON COLUMN core.candidate.saved_search_id IS 'Saved search of the candidate (core.saved_search). The package that creates core.saved_search adds the foreign key.';
COMMENT ON COLUMN core.candidate.state IS 'State: new, favorite or not_for_us. Only a person sets favorite or not_for_us.';
COMMENT ON COLUMN core.candidate.verified IS 'True if the Opus verifier checked the candidate. False shows "Screen only".';
COMMENT ON COLUMN core.candidate.not_shown IS 'True if no photo showed a must criterion.';
COMMENT ON COLUMN core.candidate.score IS 'Score calculated by code from the verdicts and the weights.';
COMMENT ON COLUMN core.candidate.first_reviewed_at IS 'Time of the first review.';
COMMENT ON COLUMN core.candidate.last_reviewed_at IS 'Time of the last review.';
COMMENT ON COLUMN core.candidate.decided_by IS 'Actor text of the person that decided. When it is set, the agent tools never change state, verified or not_shown.';
COMMENT ON COLUMN core.candidate.decided_at IS 'Time of the decision of the person.';

-- Research reports -----------------------------------------------------------------------------------

CREATE TABLE core.research_report (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id   bigint NOT NULL REFERENCES core.listing(id),
  job_id       bigint NOT NULL UNIQUE REFERENCES jobs.agent_job(id),
  model        text   NOT NULL CHECK (length(model) BETWEEN 1 AND 100),
  photo_set    text   NOT NULL CHECK (length(photo_set) BETWEEN 1 AND 128),
  items        jsonb  NOT NULL CHECK (jsonb_typeof(items) = 'array'),
  word_count   int    NOT NULL CHECK (word_count BETWEEN 0 AND 1800),
  source_count int    NOT NULL CHECK (source_count BETWEEN 0 AND 60),
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX research_report_listing_ix ON core.research_report (listing_id, created_at DESC);
COMMENT ON TABLE core.research_report IS 'Research reports of the favorite research agent. One report for each job. A new job gives a new version. No role changes or deletes a report.';
COMMENT ON COLUMN core.research_report.id IS 'Report id.';
COMMENT ON COLUMN core.research_report.listing_id IS 'Listing of the report.';
COMMENT ON COLUMN core.research_report.job_id IS 'Job that wrote the report.';
COMMENT ON COLUMN core.research_report.model IS 'Model that the session reported.';
COMMENT ON COLUMN core.research_report.photo_set IS 'Hash of the sorted photo keys that the agent reviewed.';
COMMENT ON COLUMN core.research_report.items IS 'Validated report items as a JSON list: key, section, type, text, photo_keys, refs, url, accessed, unverified_source. Untrusted text.';
COMMENT ON COLUMN core.research_report.word_count IS 'Word count of the report body. The hard limit is 1,800.';
COMMENT ON COLUMN core.research_report.source_count IS 'Count of sources. The limit is 60.';
COMMENT ON COLUMN core.research_report.created_at IS 'Time when the row was created.';

-- Feedback -------------------------------------------------------------------------------------------

CREATE TABLE core.finding_feedback (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  finding_id  bigint REFERENCES core.photo_finding(id),
  report_id   bigint REFERENCES core.research_report(id),
  item_key    text   CHECK (item_key IS NULL OR length(item_key) BETWEEN 1 AND 80),
  user_id     int    NOT NULL REFERENCES auth.app_user(id),
  verdict     text   NOT NULL CHECK (verdict IN ('correct', 'wrong')),
  note        text   CHECK (note IS NULL OR length(note) <= 500),
  via         text   NOT NULL DEFAULT 'ui' CHECK (via IN ('ui', 'claude', 'gemini', 'mcp_other', 'scout_parser', 'scout_chat')),
  created_at  timestamptz NOT NULL DEFAULT now(),
  -- The target is one finding, or one item of one report.
  CONSTRAINT finding_feedback_one_target CHECK (
    (finding_id IS NOT NULL AND report_id IS NULL AND item_key IS NULL)
    OR (finding_id IS NULL AND report_id IS NOT NULL AND item_key IS NOT NULL))
);
-- One feedback row for each person and target. A change of mind updates the row.
CREATE UNIQUE INDEX finding_feedback_finding_ux ON core.finding_feedback (finding_id, user_id)
  WHERE finding_id IS NOT NULL;
CREATE UNIQUE INDEX finding_feedback_report_ux ON core.finding_feedback (report_id, item_key, user_id)
  WHERE report_id IS NOT NULL;
COMMENT ON TABLE core.finding_feedback IS 'Feedback of a person on one AI finding or one report item. The share of wrong verdicts is the accuracy measure of release 1.';
COMMENT ON COLUMN core.finding_feedback.id IS 'Feedback id.';
COMMENT ON COLUMN core.finding_feedback.finding_id IS 'Finding of the feedback. Null for feedback on a report item.';
COMMENT ON COLUMN core.finding_feedback.report_id IS 'Report of the feedback. Null for feedback on a finding.';
COMMENT ON COLUMN core.finding_feedback.item_key IS 'Item key in the report. Set only with report_id.';
COMMENT ON COLUMN core.finding_feedback.user_id IS 'Person that gave the feedback.';
COMMENT ON COLUMN core.finding_feedback.verdict IS 'Verdict of the person: correct or wrong.';
COMMENT ON COLUMN core.finding_feedback.note IS 'Short note of the person, 500 characters or fewer.';
COMMENT ON COLUMN core.finding_feedback.via IS 'Channel: ui, claude, gemini, mcp_other, scout_parser or scout_chat. send_to_scout feedback comes through scout_parser with the AI client in the submission.';
COMMENT ON COLUMN core.finding_feedback.created_at IS 'Time when the row was created.';

-- Settings -------------------------------------------------------------------------------------------
-- The agents are paused after install. The owner turns them on after the gate tests (work package AG-8).
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('agents.paused', 'true'::jsonb, 'migration:ag-1')
ON CONFLICT (key) DO NOTHING;

-- Grants ---------------------------------------------------------------------------------------------
-- The app writes job rows, the agent MCP tools and the decisions of each person.
-- The worker fires jobs, repairs jobs and builds the pool.
-- No role deletes a job, a run, a finding, a candidate or a report. Findings and reports are append-only.
-- scout_explorer views the jobs tables and the agent results. It edits only the criteria and the candidates.
-- scout_readonly (query_data) reads the criteria, the findings, the candidates and the reports.
-- It reads no jobs table, no pool row and no feedback note (PLAN.md section 4.1).

GRANT SELECT, INSERT, UPDATE ON jobs.agent_job, jobs.agent_run TO scout_app, scout_worker;
GRANT SELECT ON jobs.agent_job, jobs.agent_run TO scout_explorer;

GRANT SELECT, INSERT ON jobs.agent_job_watch TO scout_app;
GRANT DELETE ON jobs.agent_job_watch TO scout_app;
GRANT SELECT ON jobs.agent_job_watch TO scout_worker, scout_explorer;

GRANT SELECT, INSERT, UPDATE ON core.photo_criterion TO scout_app, scout_explorer;
GRANT SELECT ON core.photo_criterion TO scout_worker, scout_readonly;

GRANT SELECT, INSERT, UPDATE ON core.screen_item TO scout_app, scout_worker;
GRANT SELECT ON core.screen_item TO scout_explorer;

GRANT SELECT, INSERT ON core.photo_finding TO scout_app;
GRANT SELECT ON core.photo_finding TO scout_worker, scout_explorer, scout_readonly;

GRANT SELECT, INSERT, UPDATE ON core.candidate TO scout_app, scout_explorer;
GRANT SELECT ON core.candidate TO scout_worker, scout_readonly;

GRANT SELECT, INSERT ON core.research_report TO scout_app;
GRANT SELECT ON core.research_report TO scout_worker, scout_explorer, scout_readonly;

GRANT SELECT, INSERT, UPDATE ON core.finding_feedback TO scout_app;
GRANT DELETE ON core.finding_feedback TO scout_app;
GRANT SELECT ON core.finding_feedback TO scout_worker, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'agents.paused' AND updated_by = 'migration:ag-1';
DROP TABLE core.finding_feedback;
DROP TABLE core.research_report;
DROP TABLE core.candidate;
DROP TABLE core.photo_finding;
DROP TABLE core.screen_item;
DROP TABLE core.photo_criterion;
DROP TABLE jobs.agent_job_watch;
DROP TABLE jobs.agent_run;
DROP TABLE jobs.agent_job;
DROP INDEX core.listing_photo_key_ix;
ALTER TABLE core.listing_photo
  DROP COLUMN room_tag,
  DROP COLUMN photo_key;
RESET ROLE;
