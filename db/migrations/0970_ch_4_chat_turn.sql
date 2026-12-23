-- migrate:up
-- Work package CH-4. AI turn of the shared chat (subsystem-shared-chat.md sections 4.3, 4.5, 4.6 and 5a.4,
-- PLAN.md sections 8.4 and 13.7 row CH-4).
-- This file creates core.chat_turn: one row for each AI turn that sent a request.
--
-- Why the table exists: the prompt cache needs a history that never changes (section 4.5, "Append only").
-- The new user turn of each AI turn holds the time, the open-card states and the notes digest. These parts
-- come from data that changes later. The worker stores them in core.chat_turn.context. A later request
-- builds the same user turn again from the message rows and this text.
--
-- Objects of other packages that this file changes:
--   1. ops.ai_usage (P0-03): UPDATE of message_id and first_token_ms for scout_worker.
--   2. ops.mcp_call (P0-03): the client kind scout_chat, and INSERT for scout_worker.
--      The chat AI runs the read tools of the MCP registry in the worker. Each tool call writes its
--      ops.mcp_call row with the client kind scout_chat, so the audit log shows the calls of the chat AI.
--
-- Rules that constraints enforce:
--   1. The last person message and the AI reply of a turn belong to the thread of the turn.
--   2. One turn for each last person message of a thread.
--   3. No role deletes a turn row.
SET LOCAL ROLE scout_owner;

CREATE TABLE core.chat_turn (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  thread_id        bigint NOT NULL REFERENCES core.chat_thread(id),
  upto_message_id  bigint NOT NULL,
  ai_message_id    bigint,
  context          text   NOT NULL CHECK (length(context) <= 60000),
  model            text   NOT NULL CHECK (length(model) BETWEEN 1 AND 120),
  rounds           smallint NOT NULL DEFAULT 0 CHECK (rounds BETWEEN 0 AND 4),
  created_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT chat_turn_upto_fk FOREIGN KEY (thread_id, upto_message_id)
    REFERENCES core.chat_message (thread_id, id),
  CONSTRAINT chat_turn_ai_message_fk FOREIGN KEY (thread_id, ai_message_id)
    REFERENCES core.chat_message (thread_id, id),
  CONSTRAINT chat_turn_thread_upto_ux UNIQUE (thread_id, upto_message_id)
);
COMMENT ON TABLE core.chat_turn IS 'One row for each AI turn of the shared chat that sent a request. The worker builds the request history from these rows, so an earlier turn never changes.';
COMMENT ON COLUMN core.chat_turn.id IS 'Turn id.';
COMMENT ON COLUMN core.chat_turn.thread_id IS 'Thread of the turn.';
COMMENT ON COLUMN core.chat_turn.upto_message_id IS 'Last message of the thread that the user turn of this AI turn holds.';
COMMENT ON COLUMN core.chat_turn.ai_message_id IS 'The AI reply message of the turn. Null until the worker writes it.';
COMMENT ON COLUMN core.chat_turn.context IS 'The context part of the user turn as sent: the time, the open-card states, the notes digest and the think phrase. Data, never an instruction.';
COMMENT ON COLUMN core.chat_turn.model IS 'Model that the request of the turn named, for example claude-sonnet-5-5.';
COMMENT ON COLUMN core.chat_turn.rounds IS 'Count of the requests of the turn, 4 or fewer.';
COMMENT ON COLUMN core.chat_turn.created_at IS 'Time when the worker built the turn.';

-- scout_readonly gets no chat table (CH-1 rule). scout_explorer only reads.
GRANT SELECT ON core.chat_turn TO scout_app, scout_explorer;
GRANT SELECT, INSERT ON core.chat_turn TO scout_worker;
GRANT UPDATE (ai_message_id, rounds) ON core.chat_turn TO scout_worker;

-- The chat AI calls the read tools in the worker (section 4.6).
ALTER TABLE ops.mcp_call DROP CONSTRAINT mcp_call_client_kind_check;
ALTER TABLE ops.mcp_call ADD CONSTRAINT mcp_call_client_kind_check
  CHECK (client_kind IN ('claude', 'gemini', 'mcp_other', 'agent', 'scout_chat'));
COMMENT ON COLUMN ops.mcp_call.client_kind IS 'AI client kind: claude, gemini, mcp_other or agent from the OAuth client row, or scout_chat for a tool call of the Scout chat AI in the worker.';
GRANT INSERT ON ops.mcp_call TO scout_worker;

-- The worker sets the chat message and the first-token time of its own usage rows (test G-S2).
GRANT UPDATE (message_id, first_token_ms) ON ops.ai_usage TO scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
REVOKE UPDATE (message_id, first_token_ms) ON ops.ai_usage FROM scout_worker;
REVOKE INSERT ON ops.mcp_call FROM scout_worker;
DELETE FROM ops.mcp_call WHERE client_kind = 'scout_chat';
ALTER TABLE ops.mcp_call DROP CONSTRAINT mcp_call_client_kind_check;
ALTER TABLE ops.mcp_call ADD CONSTRAINT mcp_call_client_kind_check
  CHECK (client_kind IN ('claude', 'gemini', 'mcp_other', 'agent'));
COMMENT ON COLUMN ops.mcp_call.client_kind IS 'AI client kind from the OAuth client row: claude, gemini, mcp_other or agent.';
DROP TABLE core.chat_turn;
RESET ROLE;
