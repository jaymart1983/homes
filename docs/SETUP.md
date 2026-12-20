# Self-Hosting & Customizing Scout Guide

This guide walks you — or an AI coding agent working on your behalf — through deploying your own private instance of **Scout Guide** on any Linux/Docker host (Unraid, Proxmox VM, VPS, Raspberry Pi 5 / x86 mini-PC) with your own domain and your own target city/metro area.

---

## Quick Start for AI Coding Agents

If you are using an AI coding agent in a fresh thread, paste a prompt like this:

> Read `AGENTS.md` and `docs/SETUP.md`. Help me fork and deploy my own Scout Guide instance for **[Your City / Metro, State]** at **`https://scout.<mydomain.com>`** with photo proxy **`https://img.<mydomain.com>`** running on **[my Linux / Unraid / Docker host]**. Walk me through each step, customize the regional data files and default map center for my area, and verify all CI checks pass before I deploy.

An AI agent should follow the security invariants in `AGENTS.md` at all times (never commit secrets, never touch listing portals from the app or home IP, never add browser binaries to Docker images, and follow the 5-role migration rules).

---

## 1. Prerequisites

| Requirement | Purpose |
|---|---|
| **Linux host with Docker Engine + Docker Compose v2** | Runs the 3-container stack (`db`, `app`, `worker`) + one-shot `migrate`. |
| **Domain on Cloudflare** (free plan works) | Hosts your app via Cloudflare Tunnel (`cloudflared`) with zero open inbound ports, plus the `scout-img-proxy` Worker. |
| **Cloudflare R2 bucket** (optional, free tier generous) | Caches kept listing photos so photos survive listing removal. |
| **GitHub account** (fork of this repo) | Runs GitHub Actions CI and publishes your container image to GHCR (`ghcr.io/<owner>/scout-app`). |
| **RealtyAPI key** (or compatible feed) | Fetches Redfin/Zillow listing data through `worker` without touching portal sites from your home IP. |
| **Anthropic API key** (optional) | Powers the built-in AI Researcher (AiR) chat and property analysis. |

---

## 2. Host Directories & Environment Files

Pick a base directory on your server (for example `/srv/scout` on Linux, or `/mnt/user/appdata/scout` on Unraid). Create the folders:

```bash
BASE=/srv/scout   # or /mnt/user/appdata/scout on Unraid
mkdir -p "$BASE"/{env,state,secrets,tiles,pgdata,backups}
chmod 700 "$BASE"/{env,secrets}
# Worker runs as uid 10001 and writes backups to /backups:
chown 10001:10001 "$BASE/backups"
```

Copy `scout/ops/` from this repo to `$BASE/ops/` (or run from a git checkout on the host), then copy each template in `scout/ops/env/*.env.example` into `$BASE/env/*.env` with mode `600`:

```bash
for f in host db migrate app worker; do
  install -m 600 scout/ops/env/${f}.env.example "$BASE/env/${f}.env"
done
```

### 2.1 `host.env` (host paths & Compose settings)

On a generic Linux host, set these paths in `$BASE/env/host.env` (on Unraid, defaults already point to `/mnt/user/appdata/scout/...`):

```ini
SCOUT_COMPOSE_PROJECT=scoutv2
SCOUT_ENV_DIR=/srv/scout/env
SCOUT_STATE_DIR=/srv/scout/state
SCOUT_SECRETS_DIR=/srv/scout/secrets
SCOUT_TILES_DIR=/srv/scout/tiles
SCOUT_PGDATA=/srv/scout/pgdata
SCOUT_DB_BACKUP_DIR=/srv/scout/backups
SCOUT_BACKUP_DIR=/srv/scout/backups
SCOUT_BACKUP_PASSPHRASE_FILE=/srv/scout/secrets/backup_passphrase
COMPOSE_PROFILES=worker
```

### 2.2 Generate Keys & Secrets

Generate strong random keys on the host (never paste them into git or chat):

```bash
# Separate 32-byte base64 keys for app.env:
openssl rand -base64 32   # SCOUT_SESSION_KEY
openssl rand -base64 32   # SCOUT_SECRET_STORE_KEY (must differ from session key)
openssl rand -base64 32   # SCOUT_AI_KEY_STORE_KEY (optional; put same value in app.env and worker.env)
openssl rand -base64 32   # SCOUT_IMG_PROXY_KEY (put same value in app.env, worker.env, and Worker secret SIGNING_KEY)

# Strong alphanumeric passwords (URL-safe for DATABASE_URL) for Postgres roles:
openssl rand -hex 24      # POSTGRES_PASSWORD (db.env)
openssl rand -hex 24      # scout_owner  (migrate.env DATABASE_URL)
openssl rand -hex 24      # scout_app    (app.env SCOUT_DB_APP_PASSWORD)
openssl rand -hex 24      # scout_worker (worker.env SCOUT_DB_WORKER_PASSWORD)
openssl rand -hex 24      # scout_explorer (app.env SCOUT_DB_EXPLORER_PASSWORD)
openssl rand -hex 24      # scout_readonly (app.env SCOUT_DB_READONLY_PASSWORD)
openssl rand -hex 24      # scout_backup (worker.env SCOUT_DB_BACKUP_PASSWORD, optional)
```

Create the file secrets mounted into `worker` (`uid 10001`, mode `0400`):

```bash
# Required for deploy.sh backup encryption:
openssl rand -base64 32 > "$BASE/secrets/backup_passphrase"

# Optional API keys (leave empty files if not using a feature yet — worker starts cleanly with empty files):
for f in realtyapi_key anthropic_key google_places_key cf_email_token \
         agent_trigger_favorite agent_trigger_candidates agent_trigger_area agent_trigger_air; do
  touch "$BASE/secrets/$f"
done

chown -R 10001:10001 "$BASE/secrets"
chmod 400 "$BASE/secrets/"*
```

### 2.3 Fill `db.env`, `migrate.env`, `app.env`, `worker.env`

- **`db.env`**: set `POSTGRES_USER=postgres` and `POSTGRES_PASSWORD=<pw>`.
- **`migrate.env`**: set `DATABASE_URL=postgres://scout_owner:<owner_pw>@db:5432/scoutguide?sslmode=disable`.
- **`app.env`**: set the keys/passwords above plus:
  - `SCOUT_PUBLIC_ORIGIN=https://scout.example.com`
  - `SCOUT_IMG_PROXY_ORIGIN=https://img.example.com`
  - `SCOUT_IMG_PROXY_KEY=<shared 32-byte base64 key>`
  - `TUNNEL_TOKEN=<Cloudflare Tunnel token>` (see Section 3)
  - `SCOUT_GOOGLE_CLIENT_ID=<Google OAuth 2.0 Web client ID>` and `SCOUT_GOOGLE_CLIENT_SECRET=<client secret>` (see Section 5)
  - `SCOUT_ADMIN_EMAILS=user@example.com` (bootstrap admin email for first Google sign-in; optional comma-separated `SCOUT_ALLOWED_EMAILS` for additional bootstrap users)
  - `SCOUT_APP_NAME=Scout Guide` and `SCOUT_APP_SHORT_NAME=Scout` (optional PWA display name)
- **`worker.env`**: set `SCOUT_DB_WORKER_PASSWORD`, `SCOUT_IMG_PROXY_KEY`, `SCOUT_IMG_PROXY_ORIGIN`, `SCOUT_VAPID_SUBJECT=https://scout.example.com` (and VAPID keys once generated in Section 6).

---

## 3. Cloudflare Tunnel & Photo Proxy Worker

### 3.1 Cloudflare Tunnel (`app` ingress)

Scout publishes **zero host ports**. The `app` container runs `cloudflared` alongside Uvicorn (`127.0.0.1:8000`).

1. In Cloudflare Zero Trust → **Networks → Tunnels**, create a tunnel (e.g. `scout`).
2. Add a Public Hostname: `scout.example.com` → `http://127.0.0.1:8000`.
3. Copy the tunnel token into `TUNNEL_TOKEN=` in `$BASE/env/app.env`.

### 3.2 Photo Proxy Worker (`scout-img-proxy`)

Listing photos are never fetched from your home IP. The `app` signs photo URLs with `SCOUT_IMG_PROXY_KEY`; browsers load them from your Cloudflare Worker (`https://img.example.com/r/...`).

1. Create a private R2 bucket (no public `r2.dev` domain):
   ```bash
   npx wrangler r2 bucket create scout-photos
   ```
2. Copy `scout/ops/cloudflare/img-proxy/wrangler.toml.example` to `scout/ops/cloudflare/img-proxy/wrangler.toml` and replace `img.example.com` and `scout.example.com` with your domains.
3. Deploy and set `SIGNING_KEY` (must match `SCOUT_IMG_PROXY_KEY` in `app.env` and `worker.env`):
   ```bash
   cd scout/ops/cloudflare/img-proxy
   npx wrangler deploy
   npx wrangler secret put SIGNING_KEY
   ```

> **Note:** Never run plain `wrangler dev` on `scout-img-proxy` — local dev fetches photos from your home IP. Always use `wrangler deploy` or `wrangler dev --remote`.

### 3.3 Optional Egress Relay Worker (`scout-egress`)

If you also want worker API calls routed through Cloudflare instead of your host IP, copy `scout/ops/cloudflare/scout-egress/wrangler.toml.example`, deploy it, set `RELAY_KEY`, and enable `SCOUT_EGRESS_RELAY=on` in `worker.env`. See `scout/ops/runbooks/egress-relay.md`.

---

## 4. Build Your Image & Bootstrap the Database

### 4.1 Build / Publish Container Image

Fork this repository on GitHub and push to `main`. GitHub Actions (`.github/workflows/ci.yml`) runs all checks and publishes:

```text
ghcr.io/<your-github-user>/scout-app@sha256:<digest>
```

Or build locally on your host:

```bash
docker build --target app -t scout-app:local scout
```

### 4.2 Start PostgreSQL & Bootstrap the 5 Roles

Start `db` first, create the `scoutguide` database, and run `0001_p0_03_roles.sql` as the Postgres superuser (dbmate runs as `scout_owner`, which intentionally lacks `CREATEROLE`):

```bash
cd "$BASE/ops"
# Point dc.sh at your image (local tag or ghcr.io digest):
export SCOUT_APP_IMAGE=ghcr.io/<your-github-user>/scout-app@sha256:<digest>

./dc.sh up -d db
# Wait for healthy db, then create database:
./dc.sh exec -T db psql -U postgres -c "CREATE DATABASE scoutguide;"

# Create the 5 roles + PostGIS/pg_trgm extensions:
./dc.sh exec -T db psql -U postgres -d scoutguide -v ON_ERROR_STOP=1 < /path/to/repo/scout/db/migrations/0001_p0_03_roles.sql

# Grant LOGIN and set each role's password to match migrate.env / app.env / worker.env:
./dc.sh exec -T db psql -U postgres -d scoutguide -v ON_ERROR_STOP=1 <<'SQL'
ALTER ROLE scout_owner    WITH LOGIN PASSWORD '<owner_pw>';
ALTER ROLE scout_app      WITH LOGIN PASSWORD '<app_pw>';
ALTER ROLE scout_worker   WITH LOGIN PASSWORD '<worker_pw>';
ALTER ROLE scout_explorer WITH LOGIN PASSWORD '<explorer_pw>';
ALTER ROLE scout_readonly WITH LOGIN PASSWORD '<readonly_pw>';
SQL
```

### 4.3 Run Migrations & Start the Stack

```bash
./dc.sh run --rm migrate
./dc.sh up -d app worker
```

(For subsequent upgrades, use `./deploy.sh ghcr.io/<owner>/scout-app@sha256:<digest>` — it handles pre-deploy encrypted backups, migrations, health checks, and automatic rollback.)

---

## 5. Sign In with Google & Invite Users

### 5.1 Configure Google OIDC

1. In [Google Cloud Console](https://console.cloud.google.com/) → **APIs & Services → Credentials**, create an **OAuth 2.0 Client ID** of type **Web application**.
2. Add your Authorized Redirect URI:
   ```text
   https://scout.example.com/auth/google/callback
   ```
3. Put the client ID and client secret into `$BASE/env/app.env` (`SCOUT_GOOGLE_CLIENT_ID`, `SCOUT_GOOGLE_CLIENT_SECRET`), set `SCOUT_ADMIN_EMAILS=user@example.com`, and restart `app`.
4. Open `https://scout.example.com` and click **Sign in with Google**.

### 5.2 Invite Family & Friends (Welcome Email) and Share Data

- **Allowlist & HTML welcome email:** In **Admin → Settings → Allowed users**, add any Google email address (as `Member` or `Admin`). Leaving **Send HTML welcome email with login link** checked queues a branded welcome email through `ops.outbox` → `worker` → Cloudflare Email Sending (requires `cf_email_token` in `$BASE/secrets/` and the `cloudflare-email` provider enabled).
- **Private by default, share on demand:** Each user's ratings, favorites, notes, Files, saved searches, saved areas, mortgage profile, and main AiR chat are isolated to that user.
  - **Whole-account collaboration:** Under **Settings → Sharing & collaboration**, share your entire account (`Can edit` or `Can view`) with a partner or family member. Collaborators see blended data with a quick **All / Mine / Shared** filter (main AiR chat stays personal).
  - **Granular item sharing:** Use the **Share** button on any individual File, Saved Area, Saved Search, Listing rating, or Mortgage profile to share just that item.

### 5.3 Install as a Mobile PWA

- **iOS (Safari):** Open `https://scout.example.com` → tap **Share** → **Add to Home Screen**. Because iOS Home Screen web apps keep separate cookies from Safari, generate a 2-minute 6-digit code under **Settings → Home Screen sign-in code** in Safari and enter it on the Home Screen app login screen.
- **Android / Desktop (Chrome):** Tap the **Install app** prompt (or browser menu → **Install app**).

---

## 6. Optional Features

- **Web Push alerts (PWA):** Generate a VAPID key pair inside the `app` container:
  ```bash
  ./dc.sh exec app python -m scout.jobs.push keys
  ```
  Put the public key in `app.env` and `worker.env` (`SCOUT_VAPID_PUBLIC_KEY`), put the private key in `worker.env` (`SCOUT_VAPID_PRIVATE_KEY`), restart `app` and `worker`, and enable the `web-push` provider in **Admin → Jobs**.
- **AI Researcher (AiR):** Add your Anthropic API key either via **Admin → Settings → AI Service** (requires `SCOUT_AI_KEY_STORE_KEY` in both `app.env` and `worker.env`) or by writing it to `$BASE/secrets/anthropic_key`.
- **MCP (external AI assistants):** Connect your MCP-compatible AI client to `https://scout.example.com/mcp` using OAuth (see `scout/ops/runbooks/mcp-oauth.md`).
- **Offline PMTiles basemap fallback:** Place a regional `.pmtiles` extract in `$BASE/tiles/` if you want a local fallback alongside OpenFreeMap.

---

## 7. Customizing Scout for Your City / Region

Scout ships with Utah (Salt Lake / Utah County) as its example region. To adapt Scout to **any US metro area**, update these files (an AI coding agent can generate all of them for your target city):

| What to Customize | File(s) | Notes |
|---|---|---|
| **Default map center & regions** | `scout/web/src/lib/map/camera.ts`<br>`scout/web/src/lib/map/config.ts`<br>`scout/web/src/lib/map/MiniMap.svelte` | Update `DEFAULT_VIEW` (`[lon, lat]`, `zoom`) and region jump presets. |
| **Area boundaries (counties, cities, neighborhoods)** | `scout/data/areas/*.geojson` | Add GeoJSON polygon files for your target counties/cities and seed them into `core.area`. |
| **Listing search tiles (Redfin / RealtyAPI)** | `scout/data/search_parts/realtyapi-redfin.json` | Define bounding polygons / market tiles for your metro so RealtyAPI searches stay under page caps. |
| **Property tax rules** | `scout/data/tax_rules_2026.yaml` | Add your state/county effective property tax rates and primary-residence exemptions. |
| **Insurance estimate parameters** | `scout/data/insurance_params_2026.yaml` | Update regional base rates and wildfire/flood/wind multipliers. |
| **GIS & reference layers** | `scout/data/gis_layers.yaml`<br>`scout/data/ref_layers.yaml`<br>`scout/data/optional_layers.yaml` | Point ArcGIS / parcel / school / transit / NWS weather grid URLs at your local county/state open-data portals. |
| **City portals & permit links** | `scout/data/city_links.yaml`<br>`scout/data/permit_portals.csv` | Local municipal links and building permit portals. |
| **Census ACS geographies** | `scout/scout/connectors/census_acs_geographies.yaml` | State/county/place FIPS codes for demographic overlays. |

After making customizations, run the full local check suite (see `AGENTS.md`) or push to your GitHub fork and verify GitHub Actions is green before deploying.
