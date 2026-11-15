-- Work package P0-05. Old users to auth.app_user (PLAN.md section 12.3).
-- import.sql includes this file. Do not run it alone.
--
-- Rules:
--   1. Move each old user with its password hash. The old app and the new app both use Argon2.
--      A hash that is not Argon2 is dropped. That person then gets a new password from the
--      admin CLI (db-cutover.md step 9).
--   2. is_admin = true gives the role admin. Each other user gets the role member.
--      The new table has no is_admin column.
--   3. The TOTP secret does not move. Both persons enroll TOTP again.
--   4. The user name is the part of the e-mail address before "@", in lower case.
--   5. Users get no raw.record. The schema raw is readable by the explorer, and auth data must
--      never enter a schema that the explorer can read (PLAN.md section 12.2 step 6).

CREATE TEMP TABLE stage_user ON COMMIT DROP AS
WITH u AS (
  SELECT to_jsonb(x) ->> 'email' AS email,
         x.pw_hash,
         coalesce(x.is_admin, false) AS is_admin,
         pg_temp.ts(to_jsonb(x) ->> 'created_at') AS created_at
    FROM legacy.users x
), b AS (
  SELECT u.*,
         coalesce(nullif(left(regexp_replace(lower(split_part(btrim(u.email), '@', 1)), '[^a-z0-9_.-]', '_', 'g'), 60), ''), 'user') AS base
    FROM u
)
SELECT b.email, b.pw_hash, b.is_admin, b.created_at,
       CASE WHEN row_number() OVER (PARTITION BY b.base ORDER BY b.email) = 1 THEN b.base
            ELSE b.base || '-' || row_number() OVER (PARTITION BY b.base ORDER BY b.email) END AS username,
       CASE WHEN b.is_admin THEN 'admin' ELSE 'member' END AS role,
       coalesce(b.pw_hash ~ '^\$argon2(id|i|d)\$', false) AS hash_ok,
       NULL::bigint AS new_id
  FROM b;

DO $$
DECLARE
  n bigint;
  expected bigint := current_setting('scout.expected_users')::bigint;
  taken text;
BEGIN
  SELECT count(*) INTO n FROM stage_user;
  IF n <> expected THEN
    RAISE EXCEPTION 'The old table users has % rows. The expected count is %.', n, expected;
  END IF;
  IF EXISTS (SELECT 1 FROM stage_user WHERE email IS NULL OR btrim(email) = '') THEN
    RAISE EXCEPTION 'An old user has no e-mail address. Stop and check legacy.users.';
  END IF;
  SELECT string_agg(s.username, ', ') INTO taken
    FROM stage_user s JOIN auth.app_user a ON a.username = s.username;
  IF taken IS NOT NULL THEN
    RAISE EXCEPTION 'These user names exist in auth.app_user: %. Remove the new users or rename them, then run the import again.', taken;
  END IF;
END $$;

UPDATE stage_user SET new_id = nextval(pg_get_serial_sequence('auth.app_user', 'id'));

INSERT INTO auth.app_user (id, username, display_name, role, pw_hash, pw_changed_at, created_at, updated_at)
OVERRIDING SYSTEM VALUE
SELECT s.new_id, s.username, s.username, s.role,
       CASE WHEN s.hash_ok THEN s.pw_hash END,
       CASE WHEN s.hash_ok THEN coalesce(s.created_at, now()) END,
       coalesce(s.created_at, now()), now()
  FROM stage_user s;

-- The log holds no e-mail address. The old ID is the new user name.
INSERT INTO legacy.import_log (old_table, old_id, action, reason, new_table, new_id, detail)
SELECT 'users', s.username, 'moved', 'user_' || s.role, 'auth.app_user', s.new_id,
       jsonb_build_object('role', s.role, 'password_hash_moved', s.hash_ok, 'totp', 'enroll again')
  FROM stage_user s;

INSERT INTO legacy.import_field_reject (old_table, old_id, field, value, reason)
SELECT 'users', s.username, 'pw_hash', NULL, 'not an Argon2 hash. Set a new password with the admin CLI.'
  FROM stage_user s
 WHERE NOT s.hash_ok;

DO $$
DECLARE
  a bigint; m bigint;
BEGIN
  SELECT count(*) FILTER (WHERE role = 'admin'), count(*) FILTER (WHERE role = 'member') INTO a, m FROM stage_user;
  RAISE NOTICE 'Users: % admin, % member.', a, m;
END $$;
