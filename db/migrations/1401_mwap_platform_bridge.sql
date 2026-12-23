-- migrate:up
-- Bridge migration aligning Homes with modular-web-app-platform (mwap) Go auth, MCP OAuth 2.1,
-- PATs, and opt-in platform capability tables while preserving all existing core/ops/jobs data.

SET LOCAL ROLE scout_owner;

CREATE SCHEMA IF NOT EXISTS platform AUTHORIZATION scout_owner;
COMMENT ON SCHEMA platform IS 'Modular Web App Platform (mwap) capability tables: AI threads, approvals, notifications, and push subscriptions.';
GRANT USAGE ON SCHEMA platform TO scout_app, scout_worker;

-- 1. Platform auth tables (exact schema expected by mwap pkg/auth & pkg/mcp)
CREATE TABLE auth.users (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  legacy_user_id int UNIQUE REFERENCES auth.app_user(id) ON DELETE SET NULL,
  google_sub     text UNIQUE,
  email          text NOT NULL UNIQUE,
  display_name   text NOT NULL DEFAULT '',
  avatar_url     text NOT NULL DEFAULT '',
  role           text NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
  active         boolean NOT NULL DEFAULT true,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE auth.users OWNER TO scout_owner;
COMMENT ON TABLE auth.users IS 'Allowlisted Homes users pinned to immutable Google OIDC sub (mwap pkg/auth).';
COMMENT ON COLUMN auth.users.id IS 'Canonical UUID primary key used by mwap auth and MCP.';
COMMENT ON COLUMN auth.users.legacy_user_id IS 'Optional link to existing auth.app_user.id so all historical core.* rows stay attached.';
COMMENT ON COLUMN auth.users.google_sub IS 'Immutable Google OIDC subject identifier.';
COMMENT ON COLUMN auth.users.email IS 'Normalized lowercase Google email address.';
COMMENT ON COLUMN auth.users.display_name IS 'Display name shown in UI and sharing panels.';
COMMENT ON COLUMN auth.users.avatar_url IS 'Optional profile avatar URL from Google OIDC.';
COMMENT ON COLUMN auth.users.role IS 'User role: admin or member.';
COMMENT ON COLUMN auth.users.active IS 'Whether the user account is active and permitted to sign in.';
COMMENT ON COLUMN auth.users.created_at IS 'Time when the user record was created.';
COMMENT ON COLUMN auth.users.updated_at IS 'Time when the user record was last updated.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.users TO scout_app;

-- Backfill existing active human users that already have an email address.
INSERT INTO auth.users (legacy_user_id, google_sub, email, display_name, avatar_url, role, active)
SELECT id,
       google_sub,
       lower(trim(email)),
       COALESCE(display_name, ''),
       COALESCE(avatar_url, ''),
       CASE WHEN role = 'admin' THEN 'admin' ELSE 'member' END,
       disabled_at IS NULL
  FROM auth.app_user
 WHERE email IS NOT NULL
   AND trim(email) <> ''
   AND role IN ('admin', 'member')
ON CONFLICT (email) DO NOTHING;

CREATE TABLE auth.sessions (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  token_hash   text NOT NULL UNIQUE,
  user_agent   text NOT NULL DEFAULT '',
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  revoked_at   timestamptz
);
CREATE INDEX idx_auth_sessions_user ON auth.sessions (user_id);
ALTER TABLE auth.sessions OWNER TO scout_owner;
COMMENT ON TABLE auth.sessions IS 'Server-backed browser sessions with HMAC-SHA256 hashed cookie tokens (mwap pkg/auth).';
COMMENT ON COLUMN auth.sessions.id IS 'Session UUID.';
COMMENT ON COLUMN auth.sessions.user_id IS 'User that owns this session.';
COMMENT ON COLUMN auth.sessions.token_hash IS 'HMAC-SHA256 hex digest of the session cookie token.';
COMMENT ON COLUMN auth.sessions.user_agent IS 'User-Agent header recorded when the session was created.';
COMMENT ON COLUMN auth.sessions.created_at IS 'Session creation timestamp.';
COMMENT ON COLUMN auth.sessions.last_seen_at IS 'Last sliding-window refresh timestamp.';
COMMENT ON COLUMN auth.sessions.expires_at IS 'Session expiry timestamp.';
COMMENT ON COLUMN auth.sessions.revoked_at IS 'Timestamp when the session was revoked, or null if active.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.sessions TO scout_app;

CREATE TABLE auth.oidc_transactions (
  state_hash    text PRIMARY KEY,
  nonce_hash    text NOT NULL,
  code_verifier text NOT NULL,
  next_path     text NOT NULL DEFAULT '/',
  expires_at    timestamptz NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE auth.oidc_transactions OWNER TO scout_owner;
COMMENT ON TABLE auth.oidc_transactions IS 'Short-lived single-use PKCE/state/nonce transactions for Google OIDC login (mwap pkg/auth).';
COMMENT ON COLUMN auth.oidc_transactions.state_hash IS 'HMAC-SHA256 hex digest of the OAuth state parameter.';
COMMENT ON COLUMN auth.oidc_transactions.nonce_hash IS 'HMAC-SHA256 hex digest of the OIDC nonce parameter.';
COMMENT ON COLUMN auth.oidc_transactions.code_verifier IS 'PKCE S256 verifier exchanged at callback.';
COMMENT ON COLUMN auth.oidc_transactions.next_path IS 'Validated relative post-login redirect path.';
COMMENT ON COLUMN auth.oidc_transactions.expires_at IS 'Transaction expiry timestamp.';
COMMENT ON COLUMN auth.oidc_transactions.created_at IS 'Transaction creation timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.oidc_transactions TO scout_app;

CREATE TABLE auth.oauth_clients (
  client_id                  text PRIMARY KEY,
  client_name                text NOT NULL,
  client_secret_hash         text NOT NULL DEFAULT '',
  redirect_uris              text[] NOT NULL,
  token_endpoint_auth_method text NOT NULL DEFAULT 'none',
  registration_mode          text NOT NULL DEFAULT 'dcr' CHECK (registration_mode IN ('dcr', 'cimd', 'static')),
  status                     text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'revoked')),
  approved_by_user_id        uuid REFERENCES auth.users(id) ON DELETE SET NULL,
  approved_at                timestamptz,
  last_used_at               timestamptz,
  expires_at                 timestamptz,
  created_at                 timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE auth.oauth_clients OWNER TO scout_owner;
COMMENT ON TABLE auth.oauth_clients IS 'OAuth 2.1 MCP clients supporting pending-until-approved DCR, pinned CIMD, and static confidential clients (mwap pkg/mcp).';
COMMENT ON COLUMN auth.oauth_clients.client_id IS 'OAuth client identifier.';
COMMENT ON COLUMN auth.oauth_clients.client_name IS 'Human-readable connector name.';
COMMENT ON COLUMN auth.oauth_clients.client_secret_hash IS 'HMAC-SHA256 hash of client secret for confidential clients, or empty for public PKCE clients.';
COMMENT ON COLUMN auth.oauth_clients.redirect_uris IS 'Allowed OAuth callback URIs.';
COMMENT ON COLUMN auth.oauth_clients.token_endpoint_auth_method IS 'OAuth token endpoint authentication method (none or client_secret_post/basic).';
COMMENT ON COLUMN auth.oauth_clients.registration_mode IS 'How the client was registered: dcr, cimd, or static.';
COMMENT ON COLUMN auth.oauth_clients.status IS 'Client lifecycle state: pending, active, or revoked.';
COMMENT ON COLUMN auth.oauth_clients.approved_by_user_id IS 'Household user who approved this client.';
COMMENT ON COLUMN auth.oauth_clients.approved_at IS 'Timestamp when the client was approved.';
COMMENT ON COLUMN auth.oauth_clients.last_used_at IS 'Timestamp of last MCP token use.';
COMMENT ON COLUMN auth.oauth_clients.expires_at IS 'Optional expiry for unapproved pending DCR registrations.';
COMMENT ON COLUMN auth.oauth_clients.created_at IS 'Client registration timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.oauth_clients TO scout_app;

CREATE TABLE auth.oauth_codes (
  code_hash      text PRIMARY KEY,
  client_id      text NOT NULL REFERENCES auth.oauth_clients(client_id) ON DELETE CASCADE,
  user_id        uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  redirect_uri   text NOT NULL,
  code_challenge text NOT NULL,
  scopes         text[] NOT NULL,
  resource       text NOT NULL DEFAULT '',
  expires_at     timestamptz NOT NULL,
  consumed_at    timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE auth.oauth_codes OWNER TO scout_owner;
COMMENT ON TABLE auth.oauth_codes IS 'Single-use PKCE-bound OAuth 2.1 authorization codes (mwap pkg/mcp).';
COMMENT ON COLUMN auth.oauth_codes.code_hash IS 'HMAC-SHA256 hex digest of the authorization code.';
COMMENT ON COLUMN auth.oauth_codes.client_id IS 'OAuth client that requested the code.';
COMMENT ON COLUMN auth.oauth_codes.user_id IS 'Approving household user.';
COMMENT ON COLUMN auth.oauth_codes.redirect_uri IS 'Validated redirect URI bound to the code.';
COMMENT ON COLUMN auth.oauth_codes.code_challenge IS 'PKCE S256 challenge.';
COMMENT ON COLUMN auth.oauth_codes.scopes IS 'Granted scopes.';
COMMENT ON COLUMN auth.oauth_codes.resource IS 'Bound RFC 8707 resource indicator.';
COMMENT ON COLUMN auth.oauth_codes.expires_at IS 'Authorization code expiry timestamp.';
COMMENT ON COLUMN auth.oauth_codes.consumed_at IS 'Timestamp when the code was redeemed.';
COMMENT ON COLUMN auth.oauth_codes.created_at IS 'Code creation timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.oauth_codes TO scout_app;

CREATE TABLE auth.oauth_tokens (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  family_id      uuid NOT NULL,
  token_type     text NOT NULL CHECK (token_type IN ('access', 'refresh')),
  token_hash     text NOT NULL UNIQUE,
  display_prefix text NOT NULL DEFAULT '',
  client_id      text NOT NULL REFERENCES auth.oauth_clients(client_id) ON DELETE CASCADE,
  user_id        uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  scopes         text[] NOT NULL,
  resource       text NOT NULL DEFAULT '',
  expires_at     timestamptz NOT NULL,
  used_at        timestamptz,
  revoked_at     timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_auth_oauth_tokens_family ON auth.oauth_tokens (family_id);
ALTER TABLE auth.oauth_tokens OWNER TO scout_owner;
COMMENT ON TABLE auth.oauth_tokens IS 'Hashed MCP OAuth access and rotating refresh tokens (mwap pkg/mcp).';
COMMENT ON COLUMN auth.oauth_tokens.id IS 'Token UUID.';
COMMENT ON COLUMN auth.oauth_tokens.family_id IS 'Refresh rotation family identifier for reuse detection.';
COMMENT ON COLUMN auth.oauth_tokens.token_type IS 'Token kind: access or refresh.';
COMMENT ON COLUMN auth.oauth_tokens.token_hash IS 'HMAC-SHA256 hex digest of the raw Bearer token.';
COMMENT ON COLUMN auth.oauth_tokens.display_prefix IS 'Short non-secret prefix for UI display.';
COMMENT ON COLUMN auth.oauth_tokens.client_id IS 'OAuth client owning the token.';
COMMENT ON COLUMN auth.oauth_tokens.user_id IS 'User represented by the token.';
COMMENT ON COLUMN auth.oauth_tokens.scopes IS 'Granted scopes.';
COMMENT ON COLUMN auth.oauth_tokens.resource IS 'Bound MCP resource URI.';
COMMENT ON COLUMN auth.oauth_tokens.expires_at IS 'Token expiry timestamp.';
COMMENT ON COLUMN auth.oauth_tokens.used_at IS 'Timestamp when a rotating refresh token was consumed.';
COMMENT ON COLUMN auth.oauth_tokens.revoked_at IS 'Timestamp when the token was revoked.';
COMMENT ON COLUMN auth.oauth_tokens.created_at IS 'Token creation timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.oauth_tokens TO scout_app;

CREATE TABLE auth.personal_access_tokens (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id        uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  name           text NOT NULL,
  token_hash     text NOT NULL UNIQUE,
  display_prefix text NOT NULL,
  scopes         text[] NOT NULL,
  expires_at     timestamptz,
  last_used_at   timestamptz,
  revoked_at     timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE auth.personal_access_tokens OWNER TO scout_owner;
COMMENT ON TABLE auth.personal_access_tokens IS 'User-managed scoped Personal Access Tokens with homes_pat_ prefix (mwap pkg/mcp).';
COMMENT ON COLUMN auth.personal_access_tokens.id IS 'PAT UUID.';
COMMENT ON COLUMN auth.personal_access_tokens.user_id IS 'Owner user UUID.';
COMMENT ON COLUMN auth.personal_access_tokens.name IS 'User-supplied label for the PAT.';
COMMENT ON COLUMN auth.personal_access_tokens.token_hash IS 'HMAC-SHA256 hex digest of the raw PAT.';
COMMENT ON COLUMN auth.personal_access_tokens.display_prefix IS 'Non-secret display prefix shown in Settings.';
COMMENT ON COLUMN auth.personal_access_tokens.scopes IS 'Allowed scopes for this PAT.';
COMMENT ON COLUMN auth.personal_access_tokens.expires_at IS 'Optional expiry timestamp.';
COMMENT ON COLUMN auth.personal_access_tokens.last_used_at IS 'Timestamp of last API/MCP request using this PAT.';
COMMENT ON COLUMN auth.personal_access_tokens.revoked_at IS 'Timestamp when the PAT was revoked.';
COMMENT ON COLUMN auth.personal_access_tokens.created_at IS 'PAT creation timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.personal_access_tokens TO scout_app;

CREATE TABLE auth.audit_log (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event_type text NOT NULL,
  user_id    uuid REFERENCES auth.users(id) ON DELETE SET NULL,
  client_id  text NOT NULL DEFAULT '',
  detail     jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_auth_audit_created ON auth.audit_log (created_at DESC);
ALTER TABLE auth.audit_log OWNER TO scout_owner;
COMMENT ON TABLE auth.audit_log IS 'Privacy-safe security audit log for Google OIDC sign-ins, OAuth approvals, and revocations (mwap).';
COMMENT ON COLUMN auth.audit_log.id IS 'Audit log entry id.';
COMMENT ON COLUMN auth.audit_log.event_type IS 'Structured event name such as login_ok or oauth_approved.';
COMMENT ON COLUMN auth.audit_log.user_id IS 'Acting user UUID, if applicable.';
COMMENT ON COLUMN auth.audit_log.client_id IS 'Associated OAuth client id, if applicable.';
COMMENT ON COLUMN auth.audit_log.detail IS 'Structured non-secret metadata.';
COMMENT ON COLUMN auth.audit_log.created_at IS 'Audit event timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON auth.audit_log TO scout_app;
GRANT USAGE, SELECT ON SEQUENCE auth.audit_log_id_seq TO scout_app;

-- 2. Platform capability tables (AI threads, approvals, notifications, Web Push)
CREATE TABLE platform.ai_threads (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  title         text NOT NULL DEFAULT 'New thread',
  entity_type   text NOT NULL DEFAULT '',
  entity_id     text NOT NULL DEFAULT '',
  status        text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'waiting_approval', 'archived')),
  unread_count  int NOT NULL DEFAULT 0,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_ai_threads_owner ON platform.ai_threads (owner_user_id, updated_at DESC);
ALTER TABLE platform.ai_threads OWNER TO scout_owner;
COMMENT ON TABLE platform.ai_threads IS 'Persistent conversational AI threads owned by a user (mwap pkg/aithread).';
COMMENT ON COLUMN platform.ai_threads.id IS 'Thread UUID.';
COMMENT ON COLUMN platform.ai_threads.owner_user_id IS 'User who owns this AI thread.';
COMMENT ON COLUMN platform.ai_threads.title IS 'Thread title shown in the UI.';
COMMENT ON COLUMN platform.ai_threads.entity_type IS 'Optional attached domain entity type (e.g. listing or file).';
COMMENT ON COLUMN platform.ai_threads.entity_id IS 'Optional attached domain entity identifier.';
COMMENT ON COLUMN platform.ai_threads.status IS 'Thread status: active, waiting_approval, or archived.';
COMMENT ON COLUMN platform.ai_threads.unread_count IS 'Count of unread assistant replies.';
COMMENT ON COLUMN platform.ai_threads.created_at IS 'Thread creation timestamp.';
COMMENT ON COLUMN platform.ai_threads.updated_at IS 'Last activity timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON platform.ai_threads TO scout_app, scout_worker;

CREATE TABLE platform.ai_messages (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  thread_id  uuid NOT NULL REFERENCES platform.ai_threads(id) ON DELETE CASCADE,
  role       text NOT NULL CHECK (role IN ('user', 'assistant', 'tool', 'system')),
  content    text NOT NULL DEFAULT '',
  metadata   jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_ai_messages_thread ON platform.ai_messages (thread_id, created_at ASC);
ALTER TABLE platform.ai_messages OWNER TO scout_owner;
COMMENT ON TABLE platform.ai_messages IS 'Ordered messages inside a platform AI thread (mwap pkg/aithread).';
COMMENT ON COLUMN platform.ai_messages.id IS 'Message UUID.';
COMMENT ON COLUMN platform.ai_messages.thread_id IS 'Parent AI thread UUID.';
COMMENT ON COLUMN platform.ai_messages.role IS 'Message role: user, assistant, tool, or system.';
COMMENT ON COLUMN platform.ai_messages.content IS 'Plain text or safe Markdown message content.';
COMMENT ON COLUMN platform.ai_messages.metadata IS 'Structured tool/citation metadata.';
COMMENT ON COLUMN platform.ai_messages.created_at IS 'Message creation timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON platform.ai_messages TO scout_app, scout_worker;

CREATE TABLE platform.ai_approvals (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  thread_id     uuid NOT NULL REFERENCES platform.ai_threads(id) ON DELETE CASCADE,
  owner_user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  action_type   text NOT NULL,
  summary       text NOT NULL,
  payload       jsonb NOT NULL DEFAULT '{}'::jsonb,
  status        text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'denied', 'executed', 'failed')),
  decision_note text NOT NULL DEFAULT '',
  result        jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at    timestamptz NOT NULL DEFAULT now(),
  decided_at    timestamptz
);
ALTER TABLE platform.ai_approvals OWNER TO scout_owner;
COMMENT ON TABLE platform.ai_approvals IS 'Explicit Confirm/Deny user approval records for state-changing AI actions (mwap pkg/aithread).';
COMMENT ON COLUMN platform.ai_approvals.id IS 'Approval UUID.';
COMMENT ON COLUMN platform.ai_approvals.thread_id IS 'AI thread that proposed the action.';
COMMENT ON COLUMN platform.ai_approvals.owner_user_id IS 'User authorized to approve or deny the action.';
COMMENT ON COLUMN platform.ai_approvals.action_type IS 'Action kind proposed by the AI.';
COMMENT ON COLUMN platform.ai_approvals.summary IS 'Human-readable description of the proposed change.';
COMMENT ON COLUMN platform.ai_approvals.payload IS 'Structured parameters for executing the approved action.';
COMMENT ON COLUMN platform.ai_approvals.status IS 'Lifecycle state: pending, approved, denied, executed, or failed.';
COMMENT ON COLUMN platform.ai_approvals.decision_note IS 'Optional note left by the user on approval or denial.';
COMMENT ON COLUMN platform.ai_approvals.result IS 'Execution output once run.';
COMMENT ON COLUMN platform.ai_approvals.created_at IS 'Proposal timestamp.';
COMMENT ON COLUMN platform.ai_approvals.decided_at IS 'Approval or denial timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON platform.ai_approvals TO scout_app, scout_worker;

CREATE TABLE platform.notifications (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  title      text NOT NULL,
  body       text NOT NULL DEFAULT '',
  link_url   text NOT NULL DEFAULT '',
  level      text NOT NULL DEFAULT 'info' CHECK (level IN ('info', 'ok', 'warn', 'danger')),
  read_at    timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE platform.notifications OWNER TO scout_owner;
COMMENT ON TABLE platform.notifications IS 'In-app user notification feed delivered over SSE and persisted in Postgres (mwap pkg/notify).';
COMMENT ON COLUMN platform.notifications.id IS 'Notification UUID.';
COMMENT ON COLUMN platform.notifications.user_id IS 'Recipient user UUID.';
COMMENT ON COLUMN platform.notifications.title IS 'Short notification headline.';
COMMENT ON COLUMN platform.notifications.body IS 'Optional notification details.';
COMMENT ON COLUMN platform.notifications.link_url IS 'Optional in-app relative URL.';
COMMENT ON COLUMN platform.notifications.level IS 'Severity level: info, ok, warn, or danger.';
COMMENT ON COLUMN platform.notifications.read_at IS 'Timestamp when marked read, or null if unread.';
COMMENT ON COLUMN platform.notifications.created_at IS 'Notification creation timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON platform.notifications TO scout_app, scout_worker;

CREATE TABLE platform.push_subscriptions (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  endpoint    text NOT NULL UNIQUE,
  p256dh      text NOT NULL,
  auth_secret text NOT NULL,
  user_agent  text NOT NULL DEFAULT '',
  created_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE platform.push_subscriptions OWNER TO scout_owner;
COMMENT ON TABLE platform.push_subscriptions IS 'Web Push (VAPID) browser subscriptions per user (mwap pkg/notify).';
COMMENT ON COLUMN platform.push_subscriptions.id IS 'Subscription UUID.';
COMMENT ON COLUMN platform.push_subscriptions.user_id IS 'Owner user UUID.';
COMMENT ON COLUMN platform.push_subscriptions.endpoint IS 'Push service endpoint URL.';
COMMENT ON COLUMN platform.push_subscriptions.p256dh IS 'Browser P-256 public key (base64url).';
COMMENT ON COLUMN platform.push_subscriptions.auth_secret IS 'Browser push authentication secret (base64url).';
COMMENT ON COLUMN platform.push_subscriptions.user_agent IS 'User-Agent header recorded at subscription time.';
COMMENT ON COLUMN platform.push_subscriptions.created_at IS 'Subscription creation timestamp.';
GRANT SELECT, INSERT, UPDATE, DELETE ON platform.push_subscriptions TO scout_app, scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;

DROP TABLE IF EXISTS platform.push_subscriptions;
DROP TABLE IF EXISTS platform.notifications;
DROP TABLE IF EXISTS platform.ai_approvals;
DROP TABLE IF EXISTS platform.ai_messages;
DROP TABLE IF EXISTS platform.ai_threads;
DROP SCHEMA IF EXISTS platform;

DROP TABLE IF EXISTS auth.audit_log;
DROP TABLE IF EXISTS auth.personal_access_tokens;
DROP TABLE IF EXISTS auth.oauth_tokens;
DROP TABLE IF EXISTS auth.oauth_codes;
DROP TABLE IF EXISTS auth.oauth_clients;
DROP TABLE IF EXISTS auth.oidc_transactions;
DROP TABLE IF EXISTS auth.sessions;
DROP TABLE IF EXISTS auth.users;

RESET ROLE;
