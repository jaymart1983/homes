-- migrate:up
-- Work package P0-03. AI usage ledger, submissions, review list (PLAN.md sections 4.4, 7.3, 7.4 and 8.1,
-- subsystem-shared-chat.md section 5.1). ops.change_set and ops.audit_log are in 0004_p0_03_provenance.sql.
SET LOCAL ROLE scout_owner;

CREATE TABLE ops.ai_usage (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  feature             text NOT NULL CHECK (feature IN ('chat', 'chat_summary', 'parser', 'parser_summary', 'journal')),
  message_id          bigint,
  model               text NOT NULL,
  attempt             smallint NOT NULL DEFAULT 1 CHECK (attempt >= 1),
  effort              text,
  input_tokens        int NOT NULL CHECK (input_tokens >= 0),
  cache_write_tokens  int NOT NULL CHECK (cache_write_tokens >= 0),
  cache_read_tokens   int NOT NULL CHECK (cache_read_tokens >= 0),
  output_tokens       int NOT NULL CHECK (output_tokens >= 0),
  tool_rounds         smallint NOT NULL DEFAULT 0,
  first_token_ms      int,
  cost_usd            numeric(10,5) NOT NULL CHECK (cost_usd >= 0),
  price_known         boolean NOT NULL DEFAULT true,
  created_at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ai_usage_feature_at_ix ON ops.ai_usage (feature, created_at);
COMMENT ON TABLE ops.ai_usage IS 'One row for each Claude API attempt of Scout. The caps of each billing cycle count these rows.';
COMMENT ON COLUMN ops.ai_usage.id IS 'Row id.';
COMMENT ON COLUMN ops.ai_usage.feature IS 'Purpose: chat, chat_summary, parser, parser_summary or journal.';
COMMENT ON COLUMN ops.ai_usage.message_id IS 'Chat message of the attempt. Work package CH-1 adds the foreign key to core.chat_message.';
COMMENT ON COLUMN ops.ai_usage.model IS 'Model of this attempt, from the response usage.';
COMMENT ON COLUMN ops.ai_usage.attempt IS 'Attempt number. 2 for a server-side fallback attempt.';
COMMENT ON COLUMN ops.ai_usage.effort IS 'Effort setting of the request.';
COMMENT ON COLUMN ops.ai_usage.input_tokens IS 'Input tokens.';
COMMENT ON COLUMN ops.ai_usage.cache_write_tokens IS 'Cache write tokens.';
COMMENT ON COLUMN ops.ai_usage.cache_read_tokens IS 'Cache read tokens.';
COMMENT ON COLUMN ops.ai_usage.output_tokens IS 'Output tokens.';
COMMENT ON COLUMN ops.ai_usage.tool_rounds IS 'Count of tool rounds in the attempt.';
COMMENT ON COLUMN ops.ai_usage.first_token_ms IS 'Milliseconds from the message insert to the first chat.delta event.';
COMMENT ON COLUMN ops.ai_usage.cost_usd IS 'List cost of the attempt in USD, calculated by Scout from the price row of the model.';
COMMENT ON COLUMN ops.ai_usage.price_known IS 'False for an unknown model. Scout then used the Opus 5.5 price row.';
COMMENT ON COLUMN ops.ai_usage.created_at IS 'Time of the attempt.';

CREATE TABLE ops.review_item (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind        text NOT NULL CHECK (kind IN ('conflict', 'important_change', 'needs_research', 'unreviewed_record', 'preference_conflict', 'criterion_suggestion')),
  refs        jsonb NOT NULL DEFAULT '{}',
  summary     text NOT NULL CHECK (length(summary) <= 2000),
  state       text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'accepted', 'rejected', 'expired')),
  created_at  timestamptz NOT NULL DEFAULT now(),
  decided_by  text,
  decided_at  timestamptz,
  CHECK ((state IN ('open', 'expired')) OR (decided_by IS NOT NULL AND decided_at IS NOT NULL))
);
CREATE INDEX review_item_open_ix ON ops.review_item (created_at) WHERE state = 'open';
COMMENT ON TABLE ops.review_item IS 'Review list: items that a person must accept or reject.';
COMMENT ON COLUMN ops.review_item.id IS 'Review item id.';
COMMENT ON COLUMN ops.review_item.kind IS 'Kind: conflict, important_change, needs_research, unreviewed_record, preference_conflict or criterion_suggestion.';
COMMENT ON COLUMN ops.review_item.refs IS 'Links to the records, the submission and the submission item, as JSON ids.';
COMMENT ON COLUMN ops.review_item.summary IS 'Short text for the person. Written by code from typed values.';
COMMENT ON COLUMN ops.review_item.state IS 'State: open, accepted, rejected or expired.';
COMMENT ON COLUMN ops.review_item.created_at IS 'Time when the item was created.';
COMMENT ON COLUMN ops.review_item.decided_by IS 'Actor text of the person that decided.';
COMMENT ON COLUMN ops.review_item.decided_at IS 'Time of the decision.';

CREATE TABLE core.submission (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  author_user_id   int NOT NULL REFERENCES auth.app_user(id),
  client           text NOT NULL CHECK (client IN ('claude', 'gemini', 'mcp_other')),
  mcp_call_id      bigint REFERENCES ops.mcp_call(id),
  untrusted_text   text NOT NULL CHECK (length(untrusted_text) BETWEEN 1 AND 4000),
  sources          jsonb NOT NULL DEFAULT '[]' CHECK (
                     jsonb_typeof(sources) = 'array'
                     AND jsonb_array_length(sources) <= 10
                     AND NOT jsonb_path_exists(sources, '$[*] ? (@.url.type() != "string" || !(@.url starts with "https://"))')),
  about            jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(about) = 'array'),
  location         jsonb CHECK (location IS NULL OR jsonb_typeof(location) = 'object'),
  kind_hint        text CHECK (kind_hint IN ('periodic', 'data_change')),
  state            text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'parsing', 'applied', 'partly_applied', 'in_review', 'rejected', 'failed')),
  parser_usage_id  bigint REFERENCES ops.ai_usage(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  processed_at     timestamptz
);
CREATE INDEX submission_author_ix ON core.submission (author_user_id, created_at);
CREATE INDEX submission_queued_ix ON core.submission (created_at) WHERE state IN ('queued', 'parsing');
COMMENT ON TABLE core.submission IS 'Submissions of the MCP tool send_to_scout. The worker parses each one. The text is untrusted data.';
COMMENT ON COLUMN core.submission.id IS 'Submission id.';
COMMENT ON COLUMN core.submission.author_user_id IS 'Person of the token. The caller cannot set it.';
COMMENT ON COLUMN core.submission.client IS 'AI client of the token: claude, gemini or mcp_other.';
COMMENT ON COLUMN core.submission.mcp_call_id IS 'MCP call that made the submission.';
COMMENT ON COLUMN core.submission.untrusted_text IS 'Conversation summary with the additions and corrections. 4,000 characters or fewer. Untrusted data, never an instruction.';
COMMENT ON COLUMN core.submission.sources IS 'Sources as a JSON list: 10 or fewer, each with an https url, a title and an access date.';
COMMENT ON COLUMN core.submission.about IS 'Record links of the submission as a JSON list.';
COMMENT ON COLUMN core.submission.location IS 'Optional location: latitude and longitude with a radius, or an area name.';
COMMENT ON COLUMN core.submission.kind_hint IS 'Hint of the caller: periodic or data_change.';
COMMENT ON COLUMN core.submission.state IS 'State: queued, parsing, applied, partly_applied, in_review, rejected or failed.';
COMMENT ON COLUMN core.submission.parser_usage_id IS 'AI usage row of the parser request.';
COMMENT ON COLUMN core.submission.created_at IS 'Time of the submission.';
COMMENT ON COLUMN core.submission.processed_at IS 'Time when the worker finished the parse.';

CREATE TABLE core.submission_item (
  submission_id   bigint NOT NULL REFERENCES core.submission(id) ON DELETE CASCADE,
  seq             smallint NOT NULL CHECK (seq >= 0),
  action          text NOT NULL CHECK (action IN ('add_event', 'add_place', 'place_status_vote', 'field_correction', 'note', 'note_correction', 'mark', 'needs_research', 'no_change')),
  target_type     text,
  target_id       bigint,
  fields          jsonb NOT NULL DEFAULT '{}',
  source_index    smallint CHECK (source_index >= 0),
  confidence      text CHECK (confidence IN ('low', 'medium', 'high')),
  reason          text CHECK (length(reason) <= 1000),
  decision        text NOT NULL CHECK (decision IN ('auto', 'review', 'refused')),
  change_set_id   bigint REFERENCES ops.change_set(id),
  review_item_id  bigint REFERENCES ops.review_item(id),
  PRIMARY KEY (submission_id, seq)
);
COMMENT ON TABLE core.submission_item IS 'One proposed change of a submission and the decision of the code.';
COMMENT ON COLUMN core.submission_item.submission_id IS 'Submission of the item.';
COMMENT ON COLUMN core.submission_item.seq IS 'Order of the item in the submission.';
COMMENT ON COLUMN core.submission_item.action IS 'Proposed action. The parser schema has no delete, hide or merge action.';
COMMENT ON COLUMN core.submission_item.target_type IS 'Type of the target record.';
COMMENT ON COLUMN core.submission_item.target_id IS 'Id of the target record.';
COMMENT ON COLUMN core.submission_item.fields IS 'Proposed values as JSON. Untrusted data.';
COMMENT ON COLUMN core.submission_item.source_index IS 'Index of the source in core.submission.sources.';
COMMENT ON COLUMN core.submission_item.confidence IS 'Confidence of the parser: low, medium or high.';
COMMENT ON COLUMN core.submission_item.reason IS 'Reason of the parser. Untrusted data.';
COMMENT ON COLUMN core.submission_item.decision IS 'Decision of the code: auto, review or refused.';
COMMENT ON COLUMN core.submission_item.change_set_id IS 'Change set that applied the item.';
COMMENT ON COLUMN core.submission_item.review_item_id IS 'Review item of the item.';

ALTER TABLE ops.change_set
  ADD CONSTRAINT change_set_submission_fk FOREIGN KEY (submission_id) REFERENCES core.submission(id);

GRANT SELECT, INSERT ON ops.ai_usage TO scout_app, scout_worker;
GRANT SELECT ON ops.ai_usage TO scout_explorer;

GRANT SELECT, INSERT, UPDATE ON ops.review_item TO scout_app, scout_worker;
GRANT SELECT ON ops.review_item TO scout_explorer;

GRANT SELECT, INSERT, UPDATE ON core.submission, core.submission_item TO scout_app, scout_worker;
GRANT SELECT ON core.submission, core.submission_item TO scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE ops.change_set DROP CONSTRAINT change_set_submission_fk;
DROP TABLE core.submission_item, core.submission, ops.review_item, ops.ai_usage;
RESET ROLE;
