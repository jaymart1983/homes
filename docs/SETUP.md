# Self-Hosting & Customizing Homes

This guide walks you — or an AI coding agent working on your behalf — through deploying your own private instance of **Homes** on any Linux/Docker host (Unraid, Proxmox VM, VPS, Raspberry Pi 5 / x86 mini-PC) with your own domain and your own target city/metro area.

---

## Quick Start for AI Coding Agents

If you are using an AI coding agent in a fresh thread, paste a prompt like this:

> Read `AGENTS.md` and `docs/SETUP.md`. Help me fork and deploy my own Homes instance for **[Your City / Metro, State]** at **`https://homes.<mydomain.com>`** with photo proxy **`https://homes-img.<mydomain.com>`** running on **[my Linux / Unraid / Docker host]**. Walk me through each step, customize the regional data files and default map center for my area, and verify all CI checks pass before I deploy.

An AI agent should follow the security invariants in [`AGENTS.md`](../AGENTS.md) at all times (never commit secrets, never touch listing portals from the app or home IP, never add browser binaries to Docker images, and follow the 5-role migration rules).

---

## 1. Prerequisites

| Requirement | Purpose |
|---|---|
| **Linux host with Docker Engine + Docker Compose v2** | Runs the 3-container stack (`db`, distroless Go `app`, dedicated `cloudflared` sidecar) + one-shot `migrate`. |
| **Domain on Cloudflare** (free plan works) | Hosts your app via Cloudflare Tunnel (`cloudflared`) with zero open inbound ports, plus the `img-proxy` Worker. |
| **Cloudflare R2 bucket** (optional, free tier generous) | Caches kept listing photos so photos survive listing removal. |
| **Google Cloud OAuth 2.0 Web Client** | Federated Google Sign-In against an admin-managed allowlist. |
| **GitHub account** (fork of this repo) | Runs GitHub Actions CI and publishes your distroless container image to GHCR (`ghcr.io/<owner>/homes`). |
| **Gemini API key** (optional) | Powers platform AI research threads (`aithread`). |

---

## 2. Host Directories & Environment File (`chmod 600`)

Pick a base directory on your server (for example `/srv/homes` on Linux, or `/mnt/user/appdata/homes` on Unraid):

```bash
BASE=/srv/homes   # or /mnt/user/appdata/homes on Unraid
mkdir -p "$BASE"/{env,secrets,pgdata,backups}
chmod 700 "$BASE"/{env,secrets}
install -m 600 ops/env/homes.env.example "$BASE/env/homes.env"
```

Generate strong random secrets on the host (never paste them into Git or chat):

```bash
openssl rand -base64 32   # HOMES_SESSION_SECRET
openssl rand -base64 32   # HOMES_IMG_PROXY_KEY (matches Worker secret SIGNING_KEY)
openssl rand -hex 24      # HOMES_DB_PASSWORD (scout_owner)
openssl rand -hex 24      # HOMES_DB_APP_PASSWORD (scout_app)
openssl rand -hex 24      # HOMES_DB_READONLY_PASSWORD (scout_readonly)
```

Fill `$BASE/env/homes.env`:
- `HOMES_APP_URL=https://homes.example.com`
- `HOMES_IMG_PROXY_ORIGIN=https://homes-img.example.com`
- `HOMES_IMG_PROXY_KEY=<shared 32-byte base64 key>`
- `HOMELAB_GOOGLE_CLIENT_ID` / `HOMELAB_GOOGLE_CLIENT_SECRET` (shared Homelab Google OAuth 2.0 Web Client)
- `HOMES_AUTH_ADMIN_EMAILS=you@example.com` and `HOMES_AUTH_ALLOWED_EMAILS=you@example.com`
- `HOMES_CLOUDFLARE_TUNNEL_TOKEN=<Cloudflare Tunnel token>`
- Optional: `HOMES_GEMINI_API_KEY`, `HOMES_VAPID_*`, `HOMES_CF_ACCOUNT_ID` + `HOMES_MAIL_FROM` (with Cloudflare Email API token in `$BASE/secrets/cf_email_token`, mode `0400`).

---

## 3. Cloudflare Tunnel & Photo Proxy Worker

### 3.1 Cloudflare Tunnel (`cloudflared` sidecar)

Homes publishes **zero host ports**. The dedicated `cloudflared` sidecar connects to `app` on the internal Docker `edge` network:

1. In Cloudflare Zero Trust → **Networks → Tunnels**, create a tunnel (e.g., `homes`).
2. Add a Public Hostname: `homes.example.com` → `http://app:8080`.
3. Put the tunnel token in `HOMES_CLOUDFLARE_TUNNEL_TOKEN=` in `$BASE/env/homes.env`.
4. Ensure **Cloudflare Access is OFF** on `/mcp` and `/.well-known/*` so MCP clients receive standard RFC 9728 `401 + WWW-Authenticate` challenges.

### 3.2 Photo Proxy Worker (`ops/cloudflare/img-proxy`)

Listing photos are never fetched from your home IP. The Go backend signs photo URLs with `HOMES_IMG_PROXY_KEY`; browsers load them from your Cloudflare Worker (`https://homes-img.example.com/r/...`).

1. Create a private R2 bucket (no public `r2.dev` domain):
   ```bash
   npx wrangler r2 bucket create homes-photos
   ```
2. Copy `ops/cloudflare/img-proxy/wrangler.toml.example` to `ops/cloudflare/img-proxy/wrangler.toml` and replace the example domains with yours.
3. Deploy and set `SIGNING_KEY` (must match `HOMES_IMG_PROXY_KEY`):
   ```bash
   cd ops/cloudflare/img-proxy
   npx wrangler deploy
   npx wrangler secret put SIGNING_KEY
   ```

> **Note:** Never run plain `wrangler dev` on `img-proxy` or `scout-egress` — local dev fetches from your home IP. Always use `wrangler deploy` or `wrangler dev --remote` (enforced by E-14).

---

## 4. Build, Bootstrap Postgres Roles & Deploy

### 4.1 Build / Publish Container Image

Push to `main` on your GitHub fork to publish `ghcr.io/<owner>/homes@sha256:<digest>`, or build locally:

```bash
docker build -f Dockerfile -t homes:local .
```

### 4.2 Bootstrap PostgreSQL 5 Roles & Apply Migrations

```bash
docker compose -f ops/compose.yml --env-file "$BASE/env/homes.env" up -d db
docker compose -f ops/compose.yml --env-file "$BASE/env/homes.env" exec -T db \
  psql -U scout_owner -d scoutguide -v ON_ERROR_STOP=1 < db/migrations/0001_p0_03_roles.sql

docker compose -f ops/compose.yml --env-file "$BASE/env/homes.env" exec -T db \
  psql -U scout_owner -d scoutguide -v ON_ERROR_STOP=1 <<'SQL'
ALTER ROLE scout_app      WITH LOGIN PASSWORD '<app_pw>';
ALTER ROLE scout_readonly WITH LOGIN PASSWORD '<readonly_pw>';
SQL

docker compose -f ops/compose.yml --env-file "$BASE/env/homes.env" --profile tools run --rm migrate
docker compose -f ops/compose.yml --env-file "$BASE/env/homes.env" up -d app cloudflared
```

For subsequent upgrades, use `./ops/deploy.sh ghcr.io/<owner>/homes@sha256:<digest>`.

---

## 5. Google OIDC, User Invites, Sharing & MCP

1. In Google Cloud Console → **APIs & Services → Credentials**, create an **OAuth 2.0 Web Client** with Authorized Redirect URI:
   ```text
   https://homes.example.com/auth/google/callback
   ```
2. Open `https://homes.example.com` and click **Sign in with Google**.
3. Invite family or friends under **Admin → Settings → Allowed users** (sends an HTML welcome email with login URL when Cloudflare Email Sending is configured).
4. Each user's data (Files, Saved Areas, Saved Searches, Listing marks/ratings, Mortgage profiles) is private by default and shareable individually or whole-account (`view` / `edit`).
5. Connect MCP-compatible AI assistants to `https://homes.example.com/mcp` via 1-click OAuth 2.1 + PKCE or `homes_pat_` Personal Access Tokens created in **Settings → Connected AI & MCP Clients**.

---

## 6. Customizing Homes for Your City / Region

Homes ships with Utah (Salt Lake / Utah County) as its example region. To adapt Homes to **any US metro area**, update the regional seed files under `data/` and default map viewport in `web/src/lib/map/`.
