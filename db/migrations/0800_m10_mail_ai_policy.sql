-- migrate:up
-- Work package M10. MCP mail read tools (design subsystem-mail.md sections 10.2 and 10.3).
--
-- 1. ops.mail_ai_policy: the folders that the AI tools of one user can read.
--    With no row, the defaults apply: the Inbox of the alerts account and the own folder "House".
-- 2. ops.mail_ai_keyword: words of one user. The AI tools omit each message that holds such a word.
-- 3. core.submission.source_tags: the tag "mail" on a send_to_scout call that follows a mail read.
--
-- Visibility: the two mail tables are not visible in the explorer and not readable by query_data.
SET LOCAL ROLE scout_owner;

CREATE TABLE ops.mail_ai_policy (
  user_id     int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  account     text NOT NULL CHECK (account IN ('own', 'alerts')),
  mailbox_id  text NOT NULL CHECK (mailbox_id ~ '^[A-Za-z0-9_-]{1,255}$'),
  ai_visible  boolean NOT NULL,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, account, mailbox_id)
);
ALTER TABLE ops.mail_ai_policy OWNER TO scout_owner;

COMMENT ON TABLE ops.mail_ai_policy IS 'Mail folders that the MCP mail tools of one user can read. With no row for a folder, the default applies: the alerts Inbox and the own folder House are visible. Junk, Trash, Drafts, Quarantine and Held are never visible. Not visible in the explorer.';
COMMENT ON COLUMN ops.mail_ai_policy.user_id IS 'Scout user who made the choice.';
COMMENT ON COLUMN ops.mail_ai_policy.account IS 'Mail account of the folder: own (the personal mailbox of the user) or alerts (the shared alerts mailbox).';
COMMENT ON COLUMN ops.mail_ai_policy.mailbox_id IS 'JMAP mailbox ID of the folder in that account.';
COMMENT ON COLUMN ops.mail_ai_policy.ai_visible IS 'True if the AI tools of the user can read the folder.';
COMMENT ON COLUMN ops.mail_ai_policy.updated_at IS 'Time of the last change.';

CREATE TABLE ops.mail_ai_keyword (
  user_id     int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  keyword     text NOT NULL CHECK (keyword = lower(keyword) AND length(keyword) BETWEEN 3 AND 60),
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, keyword)
);
ALTER TABLE ops.mail_ai_keyword OWNER TO scout_owner;

COMMENT ON TABLE ops.mail_ai_keyword IS 'Words of one user for the sensitive mail filter. The MCP mail tools omit each message that holds such a word in the sender, the subject or the text. Not visible in the explorer.';
COMMENT ON COLUMN ops.mail_ai_keyword.user_id IS 'Scout user who set the word.';
COMMENT ON COLUMN ops.mail_ai_keyword.keyword IS 'Word or phrase in lower case, 3 to 60 characters.';
COMMENT ON COLUMN ops.mail_ai_keyword.created_at IS 'Time when the user set the word.';

-- scout_app: the mail tools read the rows. The settings API changes them.
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.mail_ai_policy, ops.mail_ai_keyword TO scout_app;
-- scout_worker, scout_explorer and scout_readonly: no privilege.
REVOKE ALL ON ops.mail_ai_policy, ops.mail_ai_keyword FROM scout_worker, scout_explorer, scout_readonly;

ALTER TABLE core.submission
  ADD COLUMN source_tags text[] NOT NULL DEFAULT '{}' CHECK (source_tags <@ ARRAY['mail']);
COMMENT ON COLUMN core.submission.source_tags IS 'Tags that the server sets. mail: the same person and AI client read mail with an MCP mail tool in the 24 hours before the submission (the tag "source: mail" of the mail design). The caller cannot set a tag.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE core.submission DROP COLUMN source_tags;
DROP TABLE ops.mail_ai_keyword;
DROP TABLE ops.mail_ai_policy;
RESET ROLE;
