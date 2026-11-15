-- migrate:up
-- Work package M5a. JMAP accounts of the mail server (design subsystem-mail.md sections 8, 9.2 and 10.1).
--
-- ops.mail_accounts maps each Scout user to one Stalwart account. The app uses the row of the session user
-- and never accepts an account ID from the browser. The JMAP API key is not in this table. It is in
-- the secret store auth.secret, encrypted with the secret store key. app_secret_key names that row.
-- The owner fills the table with: python -m scout.mail.cli import-keys (scout/ops/runbooks/mail-api.md).
--
-- Visibility: not visible in the explorer and not readable by query_data. scout_explorer and
-- scout_readonly get no privilege.
SET LOCAL ROLE scout_owner;

CREATE TABLE ops.mail_accounts (
  id               int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  account_slot     text NOT NULL UNIQUE CHECK (account_slot IN ('owner', 'wife', 'alerts', 'scout')),
  kind             text NOT NULL CHECK (kind IN ('personal', 'shared_alerts', 'app_sender')),
  user_id          int UNIQUE REFERENCES auth.app_user(id) ON DELETE CASCADE,
  address          text CHECK (address IS NULL OR address ~ '^[^@[:space:]]{1,64}@[^@[:space:]]{1,253}$'),
  jmap_account_id  text NOT NULL UNIQUE CHECK (jmap_account_id ~ '^[A-Za-z0-9_-]{1,255}$'),
  app_secret_key   text NOT NULL UNIQUE CHECK (app_secret_key ~ '^[a-z0-9_.-]{1,64}$'),
  jmap_state       jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(jmap_state) = 'object'),
  auth_failed_at   timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CHECK ((kind = 'personal') = (account_slot IN ('owner', 'wife'))),
  CHECK ((kind = 'shared_alerts') = (account_slot = 'alerts')),
  CHECK ((kind = 'personal') = (user_id IS NOT NULL))
);
ALTER TABLE ops.mail_accounts OWNER TO scout_owner;

COMMENT ON TABLE ops.mail_accounts IS 'One row for each Stalwart account that Scout uses: the two personal mailboxes, the shared alerts mailbox and the app sender. Not visible in the explorer. The JMAP keys are in auth.secret.';
COMMENT ON COLUMN ops.mail_accounts.id IS 'Row id.';
COMMENT ON COLUMN ops.mail_accounts.account_slot IS 'Account name in the key file of apply-config.sh: owner, wife, alerts or scout.';
COMMENT ON COLUMN ops.mail_accounts.kind IS 'personal (one Scout user reads and changes it), shared_alerts (both users read it, nobody changes it) or app_sender (sender of app mail, no user reads it).';
COMMENT ON COLUMN ops.mail_accounts.user_id IS 'Scout user of a personal account. Null for the shared alerts account and the app sender.';
COMMENT ON COLUMN ops.mail_accounts.address IS 'Mail address of the account, from the JMAP session. Null when the session gave no address.';
COMMENT ON COLUMN ops.mail_accounts.jmap_account_id IS 'JMAP account ID on the Stalwart server. Not secret.';
COMMENT ON COLUMN ops.mail_accounts.app_secret_key IS 'Name of the auth.secret row that holds the JMAP API key of the app container for this account.';
COMMENT ON COLUMN ops.mail_accounts.jmap_state IS 'JMAP state strings by data type, for example {"Email": "..."}. The worker push listener (M8a) keeps them.';
COMMENT ON COLUMN ops.mail_accounts.auth_failed_at IS 'Time when the mail server last refused the key (HTTP 401 or 403). Null after the next successful call. The health check reads it.';
COMMENT ON COLUMN ops.mail_accounts.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN ops.mail_accounts.updated_at IS 'Time of the last change to the row.';

-- scout_app: the mail API and the key import command (python -m scout.mail.cli) use this role.
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.mail_accounts TO scout_app;
-- scout_worker: the push listener (M8a) reads the accounts and keeps the JMAP states.
GRANT SELECT ON ops.mail_accounts TO scout_worker;
GRANT UPDATE (jmap_state, auth_failed_at, updated_at) ON ops.mail_accounts TO scout_worker;
-- scout_explorer and scout_readonly: no privilege (design 10.1, "Not visible in the explorer").
REVOKE ALL ON ops.mail_accounts FROM scout_explorer, scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE ops.mail_accounts;
RESET ROLE;
