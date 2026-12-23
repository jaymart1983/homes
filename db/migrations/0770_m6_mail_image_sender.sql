-- migrate:up
-- Work package M6. Senders for which a user always shows remote images in mail
-- (design subsystem-mail.md section 11, "Always show for this sender").
--
-- The mail view blocks remote images by default. A row here makes the app sign image proxy URLs for
-- each message of this sender, for this user only. The app takes the sender address from the message
-- on the mail server, never from the browser. A Junk message never gets a proxy URL.
--
-- Visibility: a mail table. Not visible in the explorer and not readable by query_data.
SET LOCAL ROLE scout_owner;

CREATE TABLE ops.mail_image_sender (
  user_id     int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  sender      text NOT NULL CHECK (sender = lower(sender) AND sender ~ '^[^@[:space:]]{1,64}@[^@[:space:]]{1,253}$'),
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, sender)
);
ALTER TABLE ops.mail_image_sender OWNER TO scout_owner;

COMMENT ON TABLE ops.mail_image_sender IS 'Mail senders for which one user always shows remote images through the image proxy. Not visible in the explorer.';
COMMENT ON COLUMN ops.mail_image_sender.user_id IS 'Scout user who made the choice.';
COMMENT ON COLUMN ops.mail_image_sender.sender IS 'Sender mail address in lower case, from the From header of a message.';
COMMENT ON COLUMN ops.mail_image_sender.created_at IS 'Time when the user made the choice.';

-- scout_app: the mail view reads, adds and removes rows.
GRANT SELECT, INSERT, DELETE ON ops.mail_image_sender TO scout_app;
-- scout_worker, scout_explorer and scout_readonly: no privilege.
REVOKE ALL ON ops.mail_image_sender FROM scout_worker, scout_explorer, scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE ops.mail_image_sender;
RESET ROLE;
