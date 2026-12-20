# Homes

Self-hosted real-estate and neighborhood **PWA** (Progressive Web App) built with FastAPI, PostgreSQL/PostGIS, and SvelteKit.

Runs as a single 3-container Docker Compose stack (`db`, `app`, `worker`) with an embedded Cloudflare Tunnel (`cloudflared`) and zero published host ports.

---

## Features

- **Map-first PWA** — SvelteKit static single-page app with MapLibre GL JS (OpenFreeMap tiles with local PMTiles fallback), installable to iOS/Android home screens with Web Push alerts and an offline-capable service worker.
- **Google Sign-In & Per-User Sharing** — Federated Google OIDC login against an admin-managed allowlist with HTML welcome emails; each user's data is private by default and shareable individually or whole-account (`view` / `edit`).
- **Listings & Reconciliation** — Redfin primary feed plus Zillow `By_Owner_and_Other` sweep (FSBO, new construction, foreclosures, auctions) through RealtyAPI with monthly/daily credit budgets and money guards.
- **Photos (Zero Home-IP Portal Traffic)** — Portal photo URLs are signed and proxied through a configurable Cloudflare Worker (`scout-img-proxy`, configured via `SCOUT_IMG_PROXY_ORIGIN`) with optional private R2 caching. All listing portal hostnames are sinkholed (`0.0.0.0` / `::`) inside app and worker containers.
- **Local Context & Layers** — Parcel polygons/points, hazard flags, Overture & OSM places, amenity clusters, mortgage calculator & rate quotes, insurance estimates, campgrounds, local events, and news feeds.
- **AI Researcher (AiR) & MCP** — Built-in AI research assistant with strict monthly spend caps, property Files, and an authenticated `/mcp` endpoint for MCP-compatible AI clients.
- **Drive with Me** — Mobile-friendly GPS driving mode showing nearby listings while exploring neighborhoods.

---

## Deploy Your Own (Human or AI-Assisted)

Homes is designed to be easy to fork and deploy for **any US metro area and any domain** — either manually or by pointing any AI coding agent at this repository. (Internal Python package paths `scout/`, Postgres roles, and `SCOUT_*` env var names retain the original `scout` prefix for compatibility.)

1. Read **[`docs/SETUP.md`](docs/SETUP.md)** for the full step-by-step setup guide (Docker host directories, secret generation, 5-role Postgres bootstrap, Cloudflare Tunnel, `scout-img-proxy` Worker, and regional data customization).
2. Read **[`AGENTS.md`](AGENTS.md)** for architecture rules, security invariants, and CI commands.

**Using an AI coding agent?** Fork the repo, open a fresh thread in your AI coding tool, and ask:
> *"Read `AGENTS.md` and `docs/SETUP.md`. Help me customize Homes for **[Your City, State]** at **`https://homes.<mydomain.com>`** with photo proxy **`https://homes-img.<mydomain.com>`** and walk me through deploying it."*

---

## Architecture

| Container | Image | Purpose | Networks |
|---|---|---|---|
| `db` | `postgis/postgis:16-3.6` (digest-pinned) | PostgreSQL + PostGIS database (`scoutguide`) | `data` (internal) |
| `app` | `ghcr.io/<owner>/scout-app` | FastAPI (UI, REST, SSE, MCP, OAuth) + embedded `cloudflared` tunnel | `edge`, `data` |
| `worker` | Same image (`python -m scout.worker`) | Procrastinate queues, connectors, egress gate, AI turns, Web Push, backups | `data`, `egress` |

Migrations run as a one-shot `migrate` container (`--profile tools`) during deploy using a separate `scout_owner` credential. The internet-facing `app` container holds no third-party API keys; all API secrets are mounted only in `worker`.

### Repository Layout

```text
docs/
└── SETUP.md                # Self-hosting & regional customization guide
scout/
├── scout/                  # Python package (API, auth, core, connectors, egress, jobs, MCP, AiR)
├── db/                     # dbmate SQL migrations and database tests
├── web/                    # SvelteKit PWA (MapLibre, service worker, Web Push, Playwright E2E)
├── ops/                    # compose.yml, deploy/rollback/backup scripts, Cloudflare Workers, CI scripts, runbooks
├── data/                   # Regional seed files (areas, search tiles, tax/insurance, GIS layers)
├── contracts/              # JSON contracts between backend, Workers, and cloud agents
├── tests/                  # Python unit and PostGIS integration tests
└── Dockerfile              # Multi-stage build (Node web build + uv Python venv + cloudflared + dbmate)
scout-agents/               # Optional prompts, hooks, and tools for cloud agent routines
```

---

## CI & Deployment

- **CI (`.github/workflows/ci.yml`)** runs automatically on GitHub Actions for pull requests and pushes to `main`.
- On a green push to `main`, the `image` job builds `scout/Dockerfile`, verifies E-3 (no browser binaries in the image), and publishes `ghcr.io/<owner>/scout-app` by digest.
- **Deploy on the host** using the digest printed in the workflow summary:

```bash
$SCOUT_OPS_DIR/deploy.sh ghcr.io/<owner>/scout-app@sha256:<digest>
```

---

## Running Checks Locally

Every GitHub Actions job calls a standalone script under `scout/ops/ci/`:

```bash
scout/ops/ci/python.sh             # ruff, unit tests, egress import guard (E-2)
scout/ops/ci/web.sh                # eslint, HTML/link rules, unit tests, svelte-check, build
scout/ops/ci/img-proxy.sh          # photo proxy Cloudflare Worker tests
scout/ops/ci/egress-relay.sh       # egress relay Cloudflare Worker tests
scout/ops/ci/migrations.sh         # dbmate migrations & role/comment rules on PostGIS 16-3.6
scout/ops/ci/ops.sh --static       # compose, env templates, portal sinkhole, secret isolation checks
scout/ops/ci/shellcheck.sh         # shellcheck across ops scripts
scout/ops/ci/no-browser.sh source  # E-3 lockfile/Dockerfile browser check
```
