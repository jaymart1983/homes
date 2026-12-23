-- migrate:up
-- Federated Google OIDC login, admin user invites, per-user mortgage ownership, and sharing/collaboration.
SET LOCAL ROLE scout_owner;

-- 1. Google OIDC columns on auth.app_user -----------------------------------------------------------------

ALTER TABLE auth.app_user
  ALTER COLUMN pw_hash DROP NOT NULL,
  ADD COLUMN email              text UNIQUE
    CHECK (email IS NULL OR (email = lower(email) AND email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$')),
  ADD COLUMN google_sub         text UNIQUE
    CHECK (google_sub IS NULL OR length(btrim(google_sub)) BETWEEN 1 AND 255),
  ADD COLUMN avatar_url         text NOT NULL DEFAULT ''
    CHECK (length(avatar_url) <= 2048),
  ADD COLUMN invited_by_user_id int REFERENCES auth.app_user(id) ON DELETE SET NULL,
  ADD COLUMN invited_at         timestamptz,
  ADD COLUMN welcome_sent_at    timestamptz;

COMMENT ON COLUMN auth.app_user.email IS 'Allowlisted lowercase email address for Google OIDC login and notifications.';
COMMENT ON COLUMN auth.app_user.google_sub IS 'Immutable Google OIDC subject identifier bound on first sign-in.';
COMMENT ON COLUMN auth.app_user.avatar_url IS 'Optional profile avatar URL from Google OIDC.';
COMMENT ON COLUMN auth.app_user.invited_by_user_id IS 'Admin user that added this email to the allowlist.';
COMMENT ON COLUMN auth.app_user.invited_at IS 'Time when the user was added to the allowlist.';
COMMENT ON COLUMN auth.app_user.welcome_sent_at IS 'Last time a welcome email was queued for this user.';

-- Backfill email from existing email-shaped usernames or ops.user_contact.
UPDATE auth.app_user
   SET email = lower(username)
 WHERE email IS NULL
   AND username ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$';

UPDATE auth.app_user u
   SET email = lower(c.email)
  FROM ops.user_contact c
 WHERE c.user_id = u.id
   AND u.email IS NULL
   AND c.email IS NOT NULL
   AND lower(c.email) ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'
   AND NOT EXISTS (SELECT 1 FROM auth.app_user other WHERE other.email = lower(c.email));

-- Keep ops.user_contact.email synced when auth.app_user.email is set or updated.
CREATE OR REPLACE FUNCTION auth.sync_user_email_contact() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.email IS NOT NULL THEN
    INSERT INTO ops.user_contact (user_id, email)
    VALUES (NEW.id, NEW.email)
    ON CONFLICT (user_id) DO UPDATE
      SET email = EXCLUDED.email,
          updated_at = now();
  END IF;
  RETURN NEW;
END;
$$;
ALTER FUNCTION auth.sync_user_email_contact() OWNER TO scout_owner;

CREATE TRIGGER app_user_email_contact_sync
  AFTER INSERT OR UPDATE OF email ON auth.app_user
  FOR EACH ROW EXECUTE FUNCTION auth.sync_user_email_contact();

-- 2. OIDC PKCE transactions and PWA one-time device login codes -------------------------------------------

CREATE TABLE auth.oidc_tx (
  state_hash    bytea PRIMARY KEY,
  nonce_hash    bytea NOT NULL,
  code_verifier text NOT NULL CHECK (length(code_verifier) BETWEEN 43 AND 256),
  next_path     text NOT NULL DEFAULT '/' CHECK (length(next_path) BETWEEN 1 AND 1000),
  created_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL
);
CREATE INDEX oidc_tx_expires_ix ON auth.oidc_tx (expires_at);
ALTER TABLE auth.oidc_tx OWNER TO scout_owner;
COMMENT ON TABLE auth.oidc_tx IS 'Short-lived Google OIDC PKCE and state transactions (10-minute TTL).';
COMMENT ON COLUMN auth.oidc_tx.state_hash IS 'HMAC-SHA256 hash of the OIDC state parameter.';
COMMENT ON COLUMN auth.oidc_tx.nonce_hash IS 'HMAC-SHA256 hash of the OIDC nonce parameter.';
COMMENT ON COLUMN auth.oidc_tx.code_verifier IS 'PKCE S256 code verifier sent during token exchange.';
COMMENT ON COLUMN auth.oidc_tx.next_path IS 'Validated in-app redirect path after sign-in.';
COMMENT ON COLUMN auth.oidc_tx.created_at IS 'Time when the OIDC flow started.';
COMMENT ON COLUMN auth.oidc_tx.expires_at IS 'Expiry time of the OIDC transaction.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.oidc_tx TO scout_app;

CREATE TABLE auth.device_login_code (
  code_hash    bytea PRIMARY KEY,
  user_id      int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  created_at   timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  consumed_at  timestamptz
);
CREATE INDEX device_login_code_expires_ix ON auth.device_login_code (expires_at);
ALTER TABLE auth.device_login_code OWNER TO scout_owner;
COMMENT ON TABLE auth.device_login_code IS 'Short-lived one-time sign-in codes for standalone iOS PWAs (2-minute TTL).';
COMMENT ON COLUMN auth.device_login_code.code_hash IS 'HMAC-SHA256 hash of the one-time sign-in code.';
COMMENT ON COLUMN auth.device_login_code.user_id IS 'User that generated the sign-in code.';
COMMENT ON COLUMN auth.device_login_code.created_at IS 'Time when the code was generated.';
COMMENT ON COLUMN auth.device_login_code.expires_at IS 'Expiry time of the code.';
COMMENT ON COLUMN auth.device_login_code.consumed_at IS 'Time when the code was redeemed, or null.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.device_login_code TO scout_app;

-- 3. Per-user ownership for mortgage profile, offers, terms, files, and saved areas -----------------------

ALTER TABLE core.mortgage_profile
  DROP CONSTRAINT mortgage_profile_id_check,
  ALTER COLUMN id DROP DEFAULT,
  ALTER COLUMN id TYPE int,
  ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY,
  ADD COLUMN user_id int REFERENCES auth.app_user(id) ON DELETE CASCADE;

COMMENT ON COLUMN core.mortgage_profile.user_id IS 'User that owns this mortgage profile.';

UPDATE core.mortgage_profile
   SET user_id = (
     SELECT id FROM auth.app_user WHERE role = 'admin' AND disabled_at IS NULL ORDER BY id LIMIT 1
   )
 WHERE user_id IS NULL;

SELECT setval(
  pg_get_serial_sequence('core.mortgage_profile', 'id'),
  GREATEST(COALESCE((SELECT max(id) FROM core.mortgage_profile), 1), 1)
);
CREATE UNIQUE INDEX mortgage_profile_user_ux
  ON core.mortgage_profile (user_id) WHERE user_id IS NOT NULL;
GRANT USAGE, SELECT ON SEQUENCE core.mortgage_profile_id_seq TO scout_app;

ALTER TABLE core.mortgage_offer
  ADD COLUMN user_id int REFERENCES auth.app_user(id) ON DELETE CASCADE;

COMMENT ON COLUMN core.mortgage_offer.user_id IS 'User that owns this lender offer.';

UPDATE core.mortgage_offer
   SET user_id = (
     SELECT id FROM auth.app_user WHERE role = 'admin' AND disabled_at IS NULL ORDER BY id LIMIT 1
   )
 WHERE user_id IS NULL;

CREATE INDEX mortgage_offer_user_sort_ix ON core.mortgage_offer (user_id, sort, id);

ALTER TABLE core.mortgage_terms
  DROP CONSTRAINT mortgage_terms_id_check,
  ALTER COLUMN id DROP DEFAULT,
  ALTER COLUMN id TYPE int,
  ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY,
  ADD COLUMN user_id int REFERENCES auth.app_user(id) ON DELETE CASCADE;

COMMENT ON COLUMN core.mortgage_terms.user_id IS 'User whose mortgage profile produced these derived payment terms.';

UPDATE core.mortgage_terms
   SET user_id = (
     SELECT id FROM auth.app_user WHERE role = 'admin' AND disabled_at IS NULL ORDER BY id LIMIT 1
   )
 WHERE user_id IS NULL;

SELECT setval(
  pg_get_serial_sequence('core.mortgage_terms', 'id'),
  GREATEST(COALESCE((SELECT max(id) FROM core.mortgage_terms), 1), 1)
);
CREATE UNIQUE INDEX mortgage_terms_user_ux
  ON core.mortgage_terms (user_id) WHERE user_id IS NOT NULL;
GRANT USAGE, SELECT ON SEQUENCE core.mortgage_terms_id_seq TO scout_app;

ALTER TABLE core.file
  ADD COLUMN owner_user_id int REFERENCES auth.app_user(id) ON DELETE SET NULL;

COMMENT ON COLUMN core.file.owner_user_id IS 'User that owns this File for privacy and sharing.';

UPDATE core.file
   SET owner_user_id = COALESCE(
     created_by_user_id,
     (SELECT id FROM auth.app_user WHERE role = 'admin' AND disabled_at IS NULL ORDER BY id LIMIT 1)
   )
 WHERE owner_user_id IS NULL;

CREATE INDEX file_owner_ix ON core.file (owner_user_id) WHERE deleted_at IS NULL;

-- Assign unowned user-created saved areas to the primary admin and scope name uniqueness per owner.
UPDATE core.saved_area
   SET user_id = (
     SELECT id FROM auth.app_user WHERE role = 'admin' AND disabled_at IS NULL ORDER BY id LIMIT 1
   )
 WHERE user_id IS NULL
   AND source <> 'seed';

DROP INDEX IF EXISTS core.saved_area_name_ux;
CREATE UNIQUE INDEX saved_area_name_ux
  ON core.saved_area (COALESCE(user_id, 0), lower(name)) WHERE deleted_at IS NULL;

-- 4. Collaboration & granular sharing tables --------------------------------------------------------------

CREATE TABLE core.account_share (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  owner_user_id       int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  shared_with_user_id int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  permission          text NOT NULL DEFAULT 'edit' CHECK (permission IN ('view', 'edit')),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT account_share_not_self CHECK (owner_user_id <> shared_with_user_id),
  CONSTRAINT account_share_pair_ux UNIQUE (owner_user_id, shared_with_user_id)
);
CREATE INDEX account_share_recipient_ix ON core.account_share (shared_with_user_id);
ALTER TABLE core.account_share OWNER TO scout_owner;
COMMENT ON TABLE core.account_share IS 'Whole-account collaboration grants allowing one user to view or edit another user''s personal Scout data.';
COMMENT ON COLUMN core.account_share.id IS 'Share row id.';
COMMENT ON COLUMN core.account_share.owner_user_id IS 'User sharing their account data.';
COMMENT ON COLUMN core.account_share.shared_with_user_id IS 'Collaborator receiving access to the owner''s data.';
COMMENT ON COLUMN core.account_share.permission IS 'Access level granted: view or edit.';
COMMENT ON COLUMN core.account_share.created_at IS 'Time when the share was created.';
COMMENT ON COLUMN core.account_share.updated_at IS 'Time when the share was last changed.';
GRANT SELECT, INSERT, UPDATE, DELETE ON core.account_share TO scout_app;
GRANT SELECT ON core.account_share TO scout_worker;
GRANT USAGE, SELECT ON SEQUENCE core.account_share_id_seq TO scout_app;

CREATE TABLE core.item_share (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  owner_user_id       int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  shared_with_user_id int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  item_type           text NOT NULL CHECK (item_type IN ('file', 'saved_search', 'saved_area', 'listing_mark', 'mortgage')),
  item_id             bigint NOT NULL CHECK (item_id >= 1),
  permission          text NOT NULL DEFAULT 'view' CHECK (permission IN ('view', 'edit')),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT item_share_not_self CHECK (owner_user_id <> shared_with_user_id),
  CONSTRAINT item_share_ux UNIQUE (owner_user_id, shared_with_user_id, item_type, item_id)
);
CREATE INDEX item_share_recipient_ix ON core.item_share (shared_with_user_id, item_type, item_id);
CREATE INDEX item_share_item_ix ON core.item_share (item_type, item_id);
ALTER TABLE core.item_share OWNER TO scout_owner;
COMMENT ON TABLE core.item_share IS 'Item-level sharing grants for specific Files, saved searches, saved areas, listing marks, or mortgage profiles.';
COMMENT ON COLUMN core.item_share.id IS 'Item share row id.';
COMMENT ON COLUMN core.item_share.owner_user_id IS 'User that owns the shared item.';
COMMENT ON COLUMN core.item_share.shared_with_user_id IS 'User receiving access to the item.';
COMMENT ON COLUMN core.item_share.item_type IS 'Kind of shared item: file, saved_search, saved_area, listing_mark, or mortgage.';
COMMENT ON COLUMN core.item_share.item_id IS 'Identifier of the shared item (file id, saved_search id, saved_area id, listing id, or owner user id for mortgage).';
COMMENT ON COLUMN core.item_share.permission IS 'Access level granted: view or edit.';
COMMENT ON COLUMN core.item_share.created_at IS 'Time when the item share was created.';
COMMENT ON COLUMN core.item_share.updated_at IS 'Time when the item share was last changed.';
GRANT SELECT, INSERT, UPDATE, DELETE ON core.item_share TO scout_app;
GRANT SELECT ON core.item_share TO scout_worker;
GRANT USAGE, SELECT ON SEQUENCE core.item_share_id_seq TO scout_app;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;

DROP TABLE IF EXISTS core.item_share;
DROP TABLE IF EXISTS core.account_share;

DROP INDEX IF EXISTS core.saved_area_name_ux;
CREATE UNIQUE INDEX saved_area_name_ux ON core.saved_area (lower(name)) WHERE deleted_at IS NULL;

DROP INDEX IF EXISTS core.file_owner_ix;
ALTER TABLE core.file DROP COLUMN IF EXISTS owner_user_id;

DROP INDEX IF EXISTS core.mortgage_terms_user_ux;
DELETE FROM core.mortgage_terms WHERE id <> 1;
ALTER TABLE core.mortgage_terms
  DROP COLUMN IF EXISTS user_id,
  ALTER COLUMN id DROP IDENTITY IF EXISTS,
  ALTER COLUMN id TYPE smallint,
  ALTER COLUMN id SET DEFAULT 1,
  ADD CONSTRAINT mortgage_terms_id_check CHECK (id = 1);

DROP INDEX IF EXISTS core.mortgage_offer_user_sort_ix;
ALTER TABLE core.mortgage_offer DROP COLUMN IF EXISTS user_id;

DROP INDEX IF EXISTS core.mortgage_profile_user_ux;
DELETE FROM core.mortgage_profile WHERE id <> 1;
ALTER TABLE core.mortgage_profile
  DROP COLUMN IF EXISTS user_id,
  ALTER COLUMN id DROP IDENTITY IF EXISTS,
  ALTER COLUMN id TYPE smallint,
  ALTER COLUMN id SET DEFAULT 1,
  ADD CONSTRAINT mortgage_profile_id_check CHECK (id = 1);

DROP TABLE IF EXISTS auth.device_login_code;
DROP TABLE IF EXISTS auth.oidc_tx;

DROP TRIGGER IF EXISTS app_user_email_contact_sync ON auth.app_user;
DROP FUNCTION IF EXISTS auth.sync_user_email_contact();

ALTER TABLE auth.app_user
  DROP COLUMN IF EXISTS welcome_sent_at,
  DROP COLUMN IF EXISTS invited_at,
  DROP COLUMN IF EXISTS invited_by_user_id,
  DROP COLUMN IF EXISTS avatar_url,
  DROP COLUMN IF EXISTS google_sub,
  DROP COLUMN IF EXISTS email;

RESET ROLE;
