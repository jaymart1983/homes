# Homes

Self-hosted real-estate and neighborhood **PWA** (Progressive Web App) built on `homelab-ops/platform` (**Go 1.26**, **CSS `@layer` design tokens**, **SvelteKit 5**, **PostgreSQL/PostGIS**) with a dedicated `cloudflared` sidecar and zero published host ports.

---

## Features

- **Map-first PWA** — SvelteKit 5 static single-page app embedded into a single distroless Go binary (`//go:embed`, ~31 MB total image), with MapLibre GL JS (OpenFreeMap tiles with local PMTiles fallback), installable to iOS/Android home screens with Web Push alerts and an offline-capable service worker.
- **Google Sign-In, MCP OAuth 2.1, & Per-User Sharing** — Federated Google OIDC login against an admin-managed allowlist with HTML welcome emails, RFC 9728/8414 OAuth 2.1 + PKCE and `homes_pat_` PATs for `/mcp`, and per-user data isolation with granular or whole-account sharing (`view` / `edit`).
- **Photos (Zero Home-IP Portal Traffic)** — Portal photo URLs are HMAC-signed and proxied through a configurable Cloudflare Worker (`ops/cloudflare/img-proxy`, configured via `IMG_PROXY_ORIGIN`) with optional private R2 caching. All 16 listing portal hostnames are sinkholed (`0.0.0.0` / `::`) inside `app` and `migrate` containers.
- **Local Context & Mortgage Math** — Listings, PostGIS areas/saved areas, places, events, news, property Files with comments, and full mortgage payment / PMI / buydown / DTI estimates.
- **AI Threads & MCP** — Platform AI research threads (`aithread`), live SSE updates, Web Push notifications, and an authenticated `/mcp` endpoint with read-only PostGIS SQL access (`DATABASE_READONLY_URL`).

---

## Deploy Your Own (Human or AI-Assisted)

Homes is designed to be easy to fork and deploy for **any US metro area and any domain** — either manually or by pointing any AI coding agent at this repository.

1. Read **[`docs/SETUP.md`](docs/SETUP.md)** for deployment and regional customization instructions.
2. Read **[`docs/DRIVE_ACCESS_GUIDE.md`](docs/DRIVE_ACCESS_GUIDE.md)** for the domain-agnostic Access & Operations Guide template.
3. Read **[`AGENTS.md`](AGENTS.md)** for architecture rules, security invariants, and CI commands.

---

## Architecture (`ops/compose.yml`)

| Container | Image | Purpose | Networks |
|---|---|---|---|
| `db` | `postgis/postgis:16-3.6` (digest-pinned) | PostgreSQL + PostGIS database (`scoutguide`) | `data` (internal) |
| `app` | `ghcr.io/<owner>/homes` (`distroless/static-debian12:nonroot`) | Single Go binary serving embedded SvelteKit PWA, REST API, SSE, AI Threads, Web Push, MCP OAuth 2.1, and periodic jobs (`read_only: true`, E-4 portal sinkholes) | `edge`, `data` |
| `cloudflared` | `cloudflare/cloudflared` (digest-pinned) | Dedicated Cloudflare Tunnel sidecar routing `https://homes.<domain>` → `http://app:8080` | `edge` |

Migrations run as a one-shot `migrate` container (`--profile tools`) during deploy using a separate `scout_owner` credential.

### Repository Layout

```text
cmd/homes/                  # Go binary entrypoint (mwap Core + sse, aithread, notify, jobs)
internal/egress/            # Single outbound HTTP gate (E-2 AST guard, portal deny list, CF Email, photo-keep)
internal/homes/             # Domain handlers, photo signing, E-7/E-8 middleware, sharing, mortgage, MCP tools
web/                        # SvelteKit 5 PWA (mwap CSS @layer tokens, MapLibre, SW, Web Push) + embed.go
db/                         # Append-only dbmate SQL migrations, readonly-tables.txt, seeds, SQL checks
contracts/                  # JSON contracts shared between Go backend and Cloudflare Workers
data/                       # Regional seed files (areas, search tiles, tax/insurance, GIS layers)
ops/                        # MWAP compose.yml, env/homes.env.example, deploy.sh, backup.sh, cloudflare/, ci/
Dockerfile                  # Multi-stage Node 26 -> Go 1.26 (-mod=vendor) -> distroless/static-debian12:nonroot
docs/
├── SETUP.md                # Self-hosting & regional customization guide
└── DRIVE_ACCESS_GUIDE.md   # Access & Operations Guide template
```

---

## CI & Deployment

- **CI (`.github/workflows/ci.yml`)** runs Go vet/race/E-2 tests, SvelteKit lint/unit/WCAG contrast/build, Cloudflare Worker tests, PostGIS migrations + 5-role/comment checks, static ops/security/gitleaks checks, and distroless Docker build + E-3 scan.
- **Deploy on the host** using `ops/deploy.sh`:

```bash
./ops/deploy.sh ghcr.io/<owner>/homes@sha256:<digest>
```

---

## Running Checks Locally

```bash
go vet -mod=vendor ./cmd/... ./internal/... ./web/...
go test -mod=vendor -race ./cmd/... ./internal/... ./web/...
ops/ci/web.sh
ops/ci/img-proxy.sh
ops/ci/egress-relay.sh
ops/ci/migrations.sh --self-test && ops/ci/migrations.sh
ops/ci/ops-static.sh && ops/ci/shellcheck.sh && ops/ci/no-browser.sh source && ops/ci/gitleaks.sh
docker build -f Dockerfile -t homes:local . && ops/ci/no-browser.sh image homes:local
```
