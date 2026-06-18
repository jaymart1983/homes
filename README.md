# Scout

Self-hosted scouting app for the Treasure Valley (Boise, ID area): tracks **real-estate
listings**, **campgrounds + availability**, and **local events** on one map, and layers on
decision-engine pages to help spot good flips, find livable neighborhoods, and plan family
weekend trips.

Runs entirely on your own hardware (an Unraid box, in the reference deployment) behind
Caddy + Tailscale. No third-party hosting required; paid data sources are optional and
opt-in via an encrypted in-app key store.

> Personal project. Data is scraped/aggregated for personal use — respect each source's
> terms and keep scrape volumes gentle.

---

## Features

- **Map** — listings, campgrounds, and events on one Leaflet map with distance-based
  clustering, a price-weighted **heatmap** toggle, and per-layer filters.
- **Listings** — Redfin-sourced, with a rich detail modal (year built, lot, HOA, $/sqft,
  days-on-market, tax + assessment, price history) and off-market reconciliation.
- **Campgrounds** — OSM + recreation.gov, with availability monitoring and ntfy push alerts.
- **Events** — local + national aggregators (allevents.in, Bandsintown).
- **Invest** — transparent flip/value ranker (below-area $/sqft, price cuts, days-on-market,
  list-vs-assessed) over active residential listings.
- **Neighborhoods** — areas scored on amenity vibrancy (OSM), new-build activity, supply,
  and — with optional keys — ACS family demographics + Walk Score.
- **Explore** — a drive-radius family-adventure planner blending available campgrounds,
  USFS MVUM off-road routes, unique places, family events, and weather.
- **Locations** — add cities + radius and pick which sources to pull; this drives the
  recurring scrape scheduler. Toggle/remove anytime.
- **Dashboard** — bento-grid overview: stat tiles, market trend chart, weather, AI
  suggestions, and newest listings.
- **Queue** — the scrape job queue with a CAPTCHA **approval gate** (challenge jobs never
  auto-run; you approve + solve via a noVNC surface).
- **Settings** — home location, feature flags, theme, and an encrypted API-key store.

Optional integrations (work without them, light up when a key is added in Settings):
**Anthropic** (AI weekend-planner + hotspots), **Census** (ACS demographics), **Walk Score**,
GreatSchools, NPS, Ticketmaster, SeatGeek, Shovels.ai.

---

## Architecture

| Component | Stack | Notes |
|-----------|-------|-------|
| **backend** | FastAPI + asyncpg | REST API + serves the web UI; localhost:8000 (public via Caddy) |
| **postgres** | PostGIS 16-3.4 | spatial store (`geography(Point,4326)`) |
| **scraper** | Patchright (Playwright) headful Chromium under Xvfb + noVNC | CAPTCHA relay for gated sources |
| **caddy** | Caddy | HTTPS entrypoint on :8443 (Tailscale) |
| **ntfy** | ntfy | push notifications to the phone |
| **n8n** | n8n | optional automation |
| **android** | WebView shell | thin client pointing at the server; UI updates are server-driven |

The web UI (`backend/app/web/`: `index.html`, `app.js`, `style.css`, `version.json`) is a
volume-mounted vanilla-JS + Leaflet app — no build step, edit-and-reload. The Android APK is
just a WebView wrapper, so UI changes ship without rebuilding the app.

```
scout/
├── docker-compose.yml      # postgres / backend / scraper / caddy / n8n / ntfy
├── .env.example            # copy to .env
├── backend/                # FastAPI app (routers/, services/, web/)
├── scraper/                # Patchright scraper + site adapters (sites/)
├── caddy/                  # reverse proxy
├── db/                     # schema.sql + migrations/
├── android/                # WebView shell
└── tools/                  # smoke.sh (API smoke) + e2e.py (headless UI checks)
```

---

## Quick start (Docker Compose)

Requires Docker + Docker Compose.

```bash
cd scout
cp .env.example .env          # set SCOUT_PG_PASSWORD (and others if desired)
docker compose up -d --build
```

Apply the database schema + migrations (first run):

```bash
docker compose exec -T postgres psql -U scout -d scout < db/schema.sql
for f in db/migrations/*.sql; do
  docker compose exec -T postgres psql -U scout -d scout < "$f"
done
```

Then open the UI:

- Direct (on the host): http://127.0.0.1:8000/ui/
- Via Caddy / Tailscale (reference deploy): https://<your-host>:8443/ui/

Add a location or two on the **Locations** tab to start the recurring scrapes, then watch
the **Queue** and **Dashboard** fill in.

### Configuration

`.env` (see `.env.example`) sets the Postgres credentials. Everything else has sensible
defaults in `docker-compose.yml`. Paid/keyed integrations are **not** configured via env —
add them at runtime in **Settings → Integrations** (encrypted at rest with Fernet; the key
lives at `/app/secret.key` inside the backend container).

### Authentication (optional, off by default)

Email + password (Argon2) + TOTP auth is built but **disabled** (`SCOUT_AUTH_REQUIRED`
unset → app is open). To enable it you also need a login page in the UI (not yet wired), or
the WebView will hit 401 with no way to sign in. Don't flip the flag without that.

---

## Development & testing

- **API smoke test:** `tools/smoke.sh` — curls the critical endpoints, asserts HTTP 200 +
  data-count floors. Run against a reachable backend.
- **Headless UI checks:** `tools/e2e.py` — drives Chromium (patchright) against the live UI,
  screenshots each tab, captures console errors.
- The web UI is served from disk (volume mount) — edit `backend/app/web/*` and reload; no
  rebuild. Bump `version.json` `ui` to surface the new version in the footer.

---

## Security notes

Secrets are **not** committed — see `.gitignore`. Kept out of git:

- `unraid` — server host/user/SSH password
- `rapidapi` — legacy RapidAPI key
- `CREDENTIALS.local.txt` — operator credentials (app login, etc.)
- `.env`, `secret.key`, `*.pem`, keystores
- `.claude/` (agent session state), build artifacts (`*.apk`, caches)

These live only on the operator's machine/server — **back them up separately**, they're not
recoverable from this repo.
