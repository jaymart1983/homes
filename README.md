# Scout Guide

Self-hosted real-estate and neighborhood scouting web application (**PWA** — Progressive Web App) built with FastAPI, PostgreSQL/PostGIS, and SvelteKit.

Runs as a single 3-container Docker Compose stack (`db`, `app`, `worker`) with an embedded Cloudflare Tunnel (`cloudflared`) and zero published host ports.

---

## Features

- **Map-first PWA** — SvelteKit static single-page app with MapLibre GL JS (OpenFreeMap tiles with local PMTiles fallback), installable to iOS/Android home screens with Web Push alerts and an offline-capable service worker.
- **Listings & Reconciliation** — Redfin primary feed plus Zillow `By_Owner_and_Other` sweep (FSBO, new construction, foreclosures, auctions) through RealtyAPI with monthly/daily credit budgets and money guards.
- **Photos (Zero Home-IP Portal Traffic)** — Portal photo URLs are signed and proxied through a Cloudflare Worker (`scout-img-proxy`) with optional R2 caching (`scout-photos`). All listing portal hostnames are sinkholed (`0.0.0.0` / `::`) inside app and worker containers.
- **Local Context & Layers** — Parcel polygons/points, hazard flags, Overture & OSM places, amenity clusters, mortgage calculator & rate quotes, insurance estimates, campgrounds, local events, and news feeds.
- **AI Researcher (AiR) & MCP** — Built-in Sonnet/Opus research assistant with strict monthly spend caps, shared property Files, and a read-only authenticated `/mcp` endpoint for Claude and Gemini.
- **Drive with Me** — Mobile-friendly GPS driving mode showing nearby listings while scouting neighborhoods.

---

## Architecture

| Container | Image | Purpose | Networks |
|---|---|---|---|
| `db` | `postgis/postgis:16-3.6` (digest-pinned) | PostgreSQL + PostGIS database (`scoutguide`) | `data` (internal) |
| `app` | `ghcr.io/jaymart1983/scout-app` | FastAPI (UI, REST, SSE, MCP, OAuth) + embedded `cloudflared` tunnel | `edge`, `data` |
| `worker` | Same image (`python -m scout.worker`) | Procrastinate queues, connectors, egress gate, AI turns, Web Push, backups | `data`, `egress` |

Migrations run as a one-shot `migrate` container (`--profile tools`) during deploy using a separate `scout_owner` credential. The internet-facing `app` container holds no third-party API keys; all API secrets are mounted only in `worker`.

### Repository Layout

```
scout/
├── scout/                  # Python package (API, auth, core, connectors, egress, jobs, MCP, AiR)
├── db/                     # dbmate SQL migrations, seeds, and database tests
├── web/                    # SvelteKit PWA (MapLibre, service worker, Web Push, Playwright E2E)
├── ops/                    # compose.yml, deploy/rollback/backup scripts, Cloudflare Workers, CI scripts, runbooks
├── data/                   # Static area/layer/tax/insurance seed files
├── contracts/              # JSON contracts between backend, Workers, and cloud agents
├── tests/                  # Python unit and PostGIS integration tests
└── Dockerfile              # Multi-stage build (Node web build + uv Python venv + cloudflared + dbmate)
scout-agents/               # Prompts, hooks, and tools for optional cloud agent tasks
```

---

## CI & Deployment

- **CI (`.github/workflows/ci.yml`)** runs automatically on GitHub Actions for pull requests and pushes to `main`.
- On a green push to `main`, the `image` job builds `scout/Dockerfile`, verifies E-3 (no browser binaries in the image), and publishes `ghcr.io/jaymart1983/scout-app` by digest.
- **Deploy on the host** using the digest printed in the workflow summary:

```bash
/mnt/user/appdata/scout/ops/deploy.sh ghcr.io/jaymart1983/scout-app@sha256:<digest>
```

See [`scout/ops/runbooks/deploy.md`](scout/ops/runbooks/deploy.md) for initial host setup, env templates (`scout/ops/env/*.env.example`), backups, and rollback.

---

## Running Checks Locally

Every GitHub Actions job calls a standalone script under `scout/ops/ci/`:

```bash
scout/ops/ci/python.sh             # ruff, unit tests, egress import guard (E-2)
scout/ops/ci/web.sh                # eslint, HTML/link rules, unit tests, svelte-check, build
scout/ops/ci/migrations.sh         # dbmate migrations & role/comment rules on PostGIS 16-3.6
scout/ops/ci/ops.sh --static       # compose, env templates, portal sinkhole, secret isolation checks
scout/ops/ci/shellcheck.sh         # shellcheck across ops scripts
scout/ops/ci/no-browser.sh source  # E-3 lockfile/Dockerfile browser check
```
