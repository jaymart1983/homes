-- migrate:up
-- Work package M7a. Send ledger of the mail API (design subsystem-mail.md sections 9.2 and 13, row M7a).
--
-- ops.mail_send has one row for each draft that a user sent or tried to send. The unique key
-- (account_slot, message_key) gives one claim for each draft, so two fast send requests with the
-- same draft give one message. message_key is the Message-ID that the send service gave the draft.
-- The JMAP Email id is not the key, because a mail server can use the id of a removed message again. The row count of the last 24 hours gives the send rate limit.
-- A save or a delete of a draft sets its row to "retired" before it removes the draft. A retired key
-- can never send. The send claim and the retire step use one advisory lock, so they are exclusive.
-- The table holds no address, no subject and no message text.
--
-- Visibility: not visible in the explorer and not readable by query_data. scout_explorer and
-- scout_readonly get no privilege.
SET LOCAL ROLE scout_owner;

CREATE TABLE ops.mail_send (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id          int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  account_slot     text NOT NULL CHECK (account_slot IN ('owner', 'wife')),
  message_key      text NOT NULL CHECK (message_key ~ '^[!-~]+$' AND char_length(message_key) BETWEEN 3 AND 456),
  draft_email_id   text NOT NULL CHECK (draft_email_id ~ '^[A-Za-z0-9_-]{1,255}$'),
  status           text NOT NULL CHECK (status IN ('sending', 'sent', 'failed', 'retired')),
  attempts         int NOT NULL DEFAULT 1 CHECK (attempts >= 0),
  recipient_count  int NOT NULL CHECK (recipient_count BETWEEN 0 AND 50),
  message_bytes    bigint NOT NULL CHECK (message_bytes >= 0),
  submission_id    text CHECK (submission_id IS NULL OR submission_id ~ '^[A-Za-z0-9_-]{1,255}$'),
  error_type       text CHECK (error_type IS NULL OR error_type ~ '^[A-Za-z0-9]{1,40}$'),
  claimed_at       timestamptz NOT NULL DEFAULT now(),
  finished_at      timestamptz,
  UNIQUE (account_slot, message_key)
);
ALTER TABLE ops.mail_send OWNER TO scout_owner;
CREATE INDEX mail_send_user_time_idx ON ops.mail_send (user_id, claimed_at);

COMMENT ON TABLE ops.mail_send IS 'Send ledger of the mail API: one row for each draft that a user sent, tried to send, replaced or removed. It prevents a second send of the same draft and counts the sends for the rate limit. No address and no text. Not visible in the explorer.';
COMMENT ON COLUMN ops.mail_send.id IS 'Row id. The send service uses it as the claim id.';
COMMENT ON COLUMN ops.mail_send.user_id IS 'Scout user who sent the message.';
COMMENT ON COLUMN ops.mail_send.account_slot IS 'Personal mail account of the user: owner or wife (ops.mail_accounts.account_slot).';
COMMENT ON COLUMN ops.mail_send.message_key IS 'Ledger key: the Message-ID header value of the draft, with no angle brackets. The send service makes a new random value at each save. It names no person.';
COMMENT ON COLUMN ops.mail_send.draft_email_id IS 'JMAP Email id of the draft at the first attempt. After a successful send, the same id is the message in Sent. For information only.';
COMMENT ON COLUMN ops.mail_send.status IS 'sending (a request has the claim, or the result is not known), sent (the mail server accepted the submission), failed (the mail server refused it, a new send is permitted) or retired (a save or a delete removed the draft, a send is never permitted).';
COMMENT ON COLUMN ops.mail_send.attempts IS 'Number of send attempts for this draft. 0 for a retired row with no attempt.';
COMMENT ON COLUMN ops.mail_send.recipient_count IS 'Number of different recipient addresses at the last attempt. 0 for a retired row with no attempt.';
COMMENT ON COLUMN ops.mail_send.message_bytes IS 'Size of the stored message in bytes at the last attempt. 0 for a retired row with no attempt.';
COMMENT ON COLUMN ops.mail_send.submission_id IS 'JMAP EmailSubmission id of the accepted send. Null before that.';
COMMENT ON COLUMN ops.mail_send.error_type IS 'Error type of the last refused attempt, letters and digits only. Null in each other case.';
COMMENT ON COLUMN ops.mail_send.claimed_at IS 'Start time of the last attempt. The rate limit counts the rows of the last 24 hours.';
COMMENT ON COLUMN ops.mail_send.finished_at IS 'Time when the row got the status sent, failed or retired. Null while the status is sending.';

-- scout_app: the send service claims, finishes, retires and reads the rows.
GRANT SELECT, INSERT, UPDATE ON ops.mail_send TO scout_app;
-- scout_worker: a later clean-up job can read and remove old rows.
GRANT SELECT, DELETE ON ops.mail_send TO scout_worker;
-- scout_explorer and scout_readonly: no privilege (design 10.1, "Not visible in the explorer").
REVOKE ALL ON ops.mail_send FROM scout_explorer, scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE ops.mail_send;
RESET ROLE;
