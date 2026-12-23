-- migrate:up
-- AiR rebuild stream S4 (docs/rebuild/AIR-PLAN.md section 4, "S4 Files"). Email login names and the
-- notification contact of each person.
--
-- 1. The login name can be an email address. The CHECK of auth.app_user.username gets the characters + and @
--    and 254 characters.
-- 2. ops.user_contact: the email address and the notify switches of each person. The worker reads it to send
--    a notification email. The worker has no right on the schema auth.
-- 3. A trigger on auth.app_user keeps ops.user_contact.email equal to a login name that is an email address.
--    The migration copies the current login names that are addresses. No address is in this file.
-- 4. The provider row cloudflare-email for the Cloudflare Email Sending REST API (scout/scout/egress/cf_email.py).
--    The row is off after install. The coordinator turns it on.
SET LOCAL ROLE scout_owner;

-- 1. Email login names -----------------------------------------------------------------------------------

ALTER TABLE auth.app_user DROP CONSTRAINT app_user_username_check;
ALTER TABLE auth.app_user
  ADD CONSTRAINT app_user_username_check CHECK (username ~ '^[a-z0-9_.+@-]{1,254}$');
COMMENT ON COLUMN auth.app_user.username IS 'Login name in lower case. It can be an email address. The trigger app_user_contact_sync copies an email address to ops.user_contact.';

-- 2. Contacts --------------------------------------------------------------------------------------------

CREATE TABLE ops.user_contact (
  user_id       int PRIMARY KEY REFERENCES auth.app_user(id) ON DELETE CASCADE,
  email         text CHECK (email ~ '^[a-z0-9_.+-]{1,64}@[a-z0-9.-]{1,189}$'),
  notify_email  boolean NOT NULL DEFAULT true,
  notify_push   boolean NOT NULL DEFAULT true,
  updated_at    timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE ops.user_contact IS 'Notification contact of each person: the email address and the notify switches. The worker reads it. A trigger keeps the email equal to a login name that is an address.';
COMMENT ON COLUMN ops.user_contact.user_id IS 'Person of the contact.';
COMMENT ON COLUMN ops.user_contact.email IS 'Email address for notifications. Null when the login name is not an address.';
COMMENT ON COLUMN ops.user_contact.notify_email IS 'True when the person gets notification emails.';
COMMENT ON COLUMN ops.user_contact.notify_push IS 'True when the person gets phone push notifications for File reviews and comments.';
COMMENT ON COLUMN ops.user_contact.updated_at IS 'Time of the last change.';

-- The app reads the row and changes the switches. The worker reads the row to address the email.
-- The explorer sees the switches, not the address. query_data cannot read the table.
GRANT SELECT, INSERT, UPDATE ON ops.user_contact TO scout_app;
GRANT SELECT ON ops.user_contact TO scout_worker;
GRANT SELECT (user_id, notify_email, notify_push, updated_at) ON ops.user_contact TO scout_explorer;

-- 3. Sync trigger ----------------------------------------------------------------------------------------

CREATE FUNCTION ops.app_user_contact_sync() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO ops.user_contact (user_id, email)
  VALUES (NEW.id, CASE WHEN NEW.username ~ '^[a-z0-9_.+-]{1,64}@[a-z0-9.-]{1,189}$' THEN NEW.username END)
  ON CONFLICT (user_id) DO UPDATE
     SET email = EXCLUDED.email, updated_at = now()
   WHERE ops.user_contact.email IS DISTINCT FROM EXCLUDED.email;
  RETURN NEW;
END
$$;
COMMENT ON FUNCTION ops.app_user_contact_sync() IS 'Trigger function: copy a login name that is an email address to ops.user_contact.email.';

CREATE TRIGGER app_user_contact_sync
  AFTER INSERT OR UPDATE OF username ON auth.app_user
  FOR EACH ROW EXECUTE FUNCTION ops.app_user_contact_sync();

INSERT INTO ops.user_contact (user_id, email)
SELECT id, CASE WHEN username ~ '^[a-z0-9_.+-]{1,64}@[a-z0-9.-]{1,189}$' THEN username END
  FROM auth.app_user
 WHERE role IN ('admin', 'member')
ON CONFLICT (user_id) DO NOTHING;

-- 4. Provider row ----------------------------------------------------------------------------------------
-- POST https://api.cloudflare.com/client/v4/accounts/<account id>/email/sending/send
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms)
VALUES ('cloudflare-email', 'Cloudflare Email Sending (notification email)', false, 'mail',
        ARRAY['api.cloudflare.com'], ARRAY['/client/v4/accounts/'], 1000)
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.provider p
 WHERE p.key = 'cloudflare-email'
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key);
DROP TRIGGER app_user_contact_sync ON auth.app_user;
DROP FUNCTION ops.app_user_contact_sync();
DROP TABLE ops.user_contact;
ALTER TABLE auth.app_user DROP CONSTRAINT app_user_username_check;
ALTER TABLE auth.app_user
  ADD CONSTRAINT app_user_username_check CHECK (username ~ '^[a-z0-9_.-]{1,64}$') NOT VALID;
COMMENT ON COLUMN auth.app_user.username IS 'Login name in lower case.';
RESET ROLE;
