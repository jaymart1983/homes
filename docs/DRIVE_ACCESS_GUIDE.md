# Homes — Access & Operations Guide

*(Human-reviewable reference synchronized to the **Homes** Google Drive folder — contains zero secret values, client secrets, passwords, or private keys.)*

---

## 1. Live URLs & Endpoints

| Surface | URL | Notes |
|---|---|---|
| **Production UI (PWA)** | `https://homes.<your-domain>` | Map-first SvelteKit 5 PWA (installable to iOS/Android Home Screen) |
| **Photo Proxy Worker** | `https://homes-img.<your-domain>` | Cloudflare Worker (`scout-img-proxy`) with R2 cache; zero home-IP portal fetches |
| **MCP Endpoint** | `https://homes.<your-domain>/mcp` | Streamable HTTP MCP with 1-click OAuth 2.1 + `homes_pat_` PATs |
| **OAuth Metadata (RFC 9728 / 8414)** | `https://homes.<your-domain>/.well-known/oauth-protected-resource/mcp` | Public discovery metadata (never behind Cloudflare Access) |
| **Health Check** | `https://homes.<your-domain>/healthz` | Unauthenticated JSON `{"status":"ok"}` (zero PII) |

---

## 2. Key UI Routes & Capabilities

| Route | Purpose |
|---|---|
| `/` | Interactive MapLibre map, listings, parcels, areas, Saved Areas, and Drive with Me |
| `/feed` | New matches, Favorites, Saved Searches, and local News feed |
| `/mortgage` | Per-user Mortgage Profile, Lender Offers, DTI ratios, and collaborator profile switcher |
| `/profile` | Personal account settings, Home Screen PWA sign-in code, Sharing & Collaboration |
| `/settings` | Theme & accent picker, Connected AI & MCP Clients, Personal Access Tokens (`homes_pat_`) |
| `/admin/settings` | Admin user allowlist management (sends HTML welcome emails with login URL) & AI spend caps |

### Mobile PWA Install
- **iOS (Safari):** Open `https://homes.<your-domain>` → **Share** → **Add to Home Screen**.
- **Android / Desktop (Chrome):** Tap **Install app** in the browser bar.

---

## 3. Google Cloud OAuth 2.0 Setup

- **Google Cloud Project:** Shared Homelab project with the single shared **Homelab** OAuth 2.0 Web Application Client (`HOMELAB_GOOGLE_CLIENT_ID` / `HOMELAB_GOOGLE_CLIENT_SECRET`).
- **Authorized Redirect URI:** `https://homes.<your-domain>/auth/google/callback`
- **Access Control:** Sign-in requires an allowlisted email (seeded from the shared host allowlist env file or added via **Admin → Settings → Allowed users**) and pins to the immutable Google `sub`.
- **Google Places API Key (separate from OAuth):** Keep the Google Cloud Places API (New) key in Unraid secrets (`google_places_key`) if using place card photos.

---

## 4. Cloudflare Tunnel, Photo Worker & Rules Checklist

- **Tunnel Ingress (`homes` tunnel):**
  - `homes.<your-domain>` → `http://app:8080`
  - Catch-all fallback: `http_status:404`
- **Photo Proxy Worker (`scout-img-proxy`):**
  - Custom domain: `homes-img.<your-domain>`
  - Plain-text env var `ALERT_URL`: `https://homes.<your-domain>/api/photo-proxy/alert`
  - Secret: `SIGNING_KEY` (matches `HOMES_IMG_PROXY_KEY`)
- **TLS & Cache Rules (`<your-domain>`):**
  - SSL/TLS: **Full (strict)**, Always Use HTTPS, HSTS enabled.
  - Cache bypass on `/mcp`, `/mcp/*`, `/auth/*`, `/authorize`, `/token`, `/register`, `/revoke`, `/.well-known/*`, `/api/*`, `/api/events/stream`.
  - **Cloudflare Access OFF** on `/mcp` and `/.well-known/*` so MCP clients receive RFC 9728 `401 + WWW-Authenticate`.
  - **Email/MX DNS:** Intentionally untouched on `<your-domain>` (reserved for future custom mail server).

---

## 5. Required Host Environment Variables (`chmod 600`)

Store strictly in `/mnt/user/appdata/homes/env/homes.env` on Unraid (never commit real values to Git or Drive):

| Variable | Purpose |
|---|---|
| `HOMES_APP_URL` | `https://homes.<your-domain>` |
| `HOMES_SESSION_SECRET` | Random `>= 32`-byte HMAC secret for `__Host-homes_session` & hashed tokens |
| `HOMELAB_GOOGLE_CLIENT_ID` / `HOMELAB_GOOGLE_CLIENT_SECRET` | Shared Homelab Google OAuth 2.0 Web Client credentials |
| `HOMES_CLOUDFLARE_TUNNEL_TOKEN` | Dedicated Cloudflare Tunnel runtime token |
| `HOMES_AUTH_ALLOWED_EMAILS` / `HOMES_AUTH_ADMIN_EMAILS` | Lowercase allowlisted household emails (seeded from the shared host allowlist env file) |
| `HOMES_AUTH_DEFAULT_ROLE` | Default role for new non-admin users (`member`; first user bootstraps as `admin`) |
| `HOMES_AUTH_PROFILE_FIELDS` | Optional comma-separated user profile fields (`about_me,phone,address,timezone`) |
| `HOMES_MCP_GATEWAY_ISSUER` | Optional trusted MCP Gateway issuer origin (e.g. `https://mcp.<your-domain>`) |
| `HOMES_AUTH_SSO_TRUSTED_ISSUERS` | Optional comma-separated trusted Ed25519 SSO handoff issuer origins (e.g. `https://www.<your-domain>,https://hub.<your-domain>`) |
| `HOMES_AUTH_SSO_ALLOWED_TARGETS` / `HOMES_AUTH_SSO_APPS` | Optional outbound Ed25519 SSO launch destinations (`slug=origin\|Name,...`) |
| `HOMES_TURNSTILE_SITE_KEY` / `HOMES_TURNSTILE_SECRET_KEY` | Optional Cloudflare Turnstile CAPTCHA keys for human sign-in routes (`/auth/google/start`, login page; never `/mcp` or `/.well-known/*`) |
| `HOMES_DB_PASSWORD` / `HOMES_DB_APP_PASSWORD` / `HOMES_DB_READONLY_PASSWORD` | PostgreSQL 5-role credentials (`owner`, `app`, `readonly` — zero `auth` access on `readonly`) |
| `HOMES_IMG_PROXY_ORIGIN` / `HOMES_IMG_PROXY_KEY` | `https://homes-img.<your-domain>` + shared 32-byte base64 HMAC signing key |
| `HOMES_GEMINI_API_KEY` | Optional per-app Gemini API key for AI threads (`pkg/aithread`) |
| `HOMES_VAPID_PUBLIC_KEY` / `HOMES_VAPID_PRIVATE_KEY` / `HOMES_VAPID_SUBJECT` | Optional Web Push VAPID key pair |
| `HOMES_CF_ACCOUNT_ID` / `HOMES_MAIL_FROM` | Optional Cloudflare Email Sending config (token in `/run/secrets/cf_email_token`) |

---

## 6. Unraid Paths, Backups & MCP Smoke Tests

- **Compose & Env:** `/mnt/user/appdata/homes/ops/compose.yml` & `/mnt/user/appdata/homes/env/homes.env` (`chmod 600`)
- **PostGIS Data (NVMe):** `/mnt/cache/appdata/homes/pgdata` *(migrated from `/mnt/cache/appdata/scout/pgdata` at cutover)*
- **Rolling Backups (30-day):** `/mnt/main/backups/homes/` via `ops/backup.sh`

### Verification Smoke Tests
```bash
# 1. Health check
curl -fsS https://homes.<your-domain>/healthz

# 2. RFC 9728 unauthenticated MCP challenge (expect 401 + WWW-Authenticate)
curl -i -X POST https://homes.<your-domain>/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

# 3. OAuth discovery metadata
curl -fsS https://homes.<your-domain>/.well-known/oauth-protected-resource/mcp
curl -fsS https://homes.<your-domain>/.well-known/oauth-authorization-server

# 4. Photo proxy Worker alive (expect 403 unsigned / 404 root)
curl -s -o /dev/null -w '%{http_code}\n' https://homes-img.<your-domain>/r/m/photo/1/a.jpg
```
