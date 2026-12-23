# Agent Guide — Homes

Homes is a self-hosted real-estate and neighborhood **PWA** (Progressive Web App) built on `homelab-ops/platform` (**Go 1.26**, **CSS `@layer` design tokens**, **SvelteKit 5**, **PostgreSQL/PostGIS**, dedicated `cloudflared` sidecar).

- For end-to-end deployment and regional customization instructions (new domain, new city/metro), read [`docs/SETUP.md`](docs/SETUP.md).
- For the human-reviewable Access & Operations template (synced to Google Drive), see [`docs/DRIVE_ACCESS_GUIDE.md`](docs/DRIVE_ACCESS_GUIDE.md).

---

## 1. Secrets & Sensitive Files

- Never read or print `.env` files, `CREDENTIALS.local.txt`, `/run/secrets/*`, or API keys in logs, tests, commits, or replies.
- Never commit real credentials or personal domains. Env templates in `ops/env/*.env.example` must list every key with an empty value (enforced by `ops/ci/ops-static.sh`).

---

## 2. Home-IP Protection & Security Invariants

These invariants are enforced by CI and must never be weakened:

1. **No portal requests from app or migrate:** Never send HTTP requests to listing portals or portal image CDNs (`redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com`, `cdn-redfin.com`, `rdcpix.com`, `zillowstatic.com`, and subdomains).
   - **E-4 (`ops/compose.yml` + `ops/ci/ops-static.sh`):** All 16 portal hostnames are sinkholed to `0.0.0.0` and `::` in `app` and `migrate`.
2. **Single egress gate (E-2):** Only `internal/egress/` may perform outbound HTTP/socket calls; `internal/egress/guard_test.go` enforces this across `cmd/` and `internal/` via Go `go/ast` static analysis, and `GuardedClient` blocks portal hosts and redirects.
3. **No browsers in container images (E-3):** Never add Chromium, Playwright, Patchright, Puppeteer, Selenium, Xvfb, or noVNC to runtime dependencies, manifests, or `Dockerfile`. Enforced by `ops/ci/no-browser.sh`.
4. **Photo proxy & strict CSP (E-7):** Listing photos load exclusively through the configured `IMG_PROXY_ORIGIN` Cloudflare Worker (`ops/cloudflare/img-proxy/`).
   - `internal/homes/photos.go` validates the proxy origin (`https://<host>`, no port/path, not a portal host) and signs URLs per `contracts/img-proxy-signing.json`.
   - `internal/homes/security.go` and `internal/homes/spa.go` inject that single validated origin into the `CSP img-src` header and `<meta name="scout-img-proxy">` in embedded `index.html`.
   - Never run plain `wrangler dev` on `img-proxy` or `scout-egress` (local dev uses the host IP); use `wrangler deploy` or `wrangler dev --remote` (enforced by E-14 in `ops/ci/img-proxy.sh`).
5. **Output scrub (E-8):** `OutputGuardMiddleware` (`internal/homes/security.go`) strips portal image URLs from API responses.
6. **Secret isolation (S5):** The Go runtime runs on `gcr.io/distroless/static-debian12:nonroot` with `read_only: true`, zero published host ports, internal `data` network, and `DATABASE_READONLY_URL` isolated for `query_data`. Only `migrate` holds `scout_owner`.
7. **Google OIDC, MCP OAuth 2.1, & Per-User Isolation:** Human logins use `mwap/pkg/auth` Google OIDC against an admin-managed allowlist (`POST /api/admin/users` sends HTML welcome emails via `internal/egress/cf_email.go`); AI clients authenticate to `/mcp` via OAuth 2.1 + PKCE (`/.well-known/oauth-protected-resource/mcp`) or `homes_pat_` PATs. Personal data (Files, Saved Areas, Saved Searches, Listing marks/ratings, Mortgage profiles) is private per user by default and shared explicitly via `core.account_share` or `core.item_share` (`internal/homes/sharing.go`).

---

## 3. Repository Layout

| Path | Content |
|---|---|
| `cmd/homes/` | Single Go entrypoint wiring `homelab-ops/platform` Core + `sse`, `aithread`, `notify`, `jobs` and embedded SvelteKit PWA. |
| `internal/egress/` | Single Go outbound HTTP gate (E-2 AST guard, portal deny list, CF Email, photo-keep HEAD). |
| `internal/homes/` | Homes domain API, PostGIS queries, photo signing, E-7/E-8 middleware, sharing, mortgage math, MCP tools, periodic jobs. |
| `vendor/` | Vendored Go dependencies (including `homelab-ops/platform`) for self-contained CI/Docker builds (`-mod=vendor`). |
| `web/` | SvelteKit 5 static PWA (`adapter-static`, TypeScript, `mwap-tokens.css` CSS `@layer` tokens + WCAG contrast test, MapLibre GL JS, SW, Web Push) + `embed.go`. |
| `db/` | Append-only dbmate SQL migrations (`db/migrations/`), `readonly-tables.txt`, seeds, and SQL contract checks. |
| `contracts/` | JSON contracts shared between the Go backend and Cloudflare Workers. |
| `data/` | Regional seed data (GeoJSON areas, search tiles, tax rules, insurance params, GIS layers, city/permit links). |
| `ops/` | MWAP `compose.yml`, `env/homes.env.example`, `deploy.sh`, `backup.sh`, Cloudflare Workers (`ops/cloudflare/`), and CI scripts (`ops/ci/`). |
| `Dockerfile` | Multi-stage Node 26 → Go 1.26 (`-mod=vendor`) → `distroless/static-debian12:nonroot` image build (~31 MB). |
| `docs/` | `SETUP.md` (self-hosting guide) and `DRIVE_ACCESS_GUIDE.md` (domain-agnostic operations guide template). |

---

## 4. Database & Migration Rules

- Never edit or delete an already-merged migration file in `db/migrations/`. Always add a new numbered migration with `-- migrate:up` and `-- migrate:down`.
- Every migration that creates a table must do all four in the same file:
  1. Set table owner to `scout_owner`.
  2. Add `COMMENT ON TABLE` and `COMMENT ON COLUMN` for every column.
  3. Grant explicit privileges for the five roles: `scout_owner`, `scout_app`, `scout_worker`, `scout_explorer`, `scout_readonly`.
  4. If the table should be readable by `query_data` / SQL console, grant `SELECT` to `scout_readonly` and add the table to `db/readonly-tables.txt`.
- Never grant `scout_explorer` or `scout_readonly` any privilege on schema `auth`.
- CI validates every migration sequentially against an empty `postgis/postgis:16-3.6` container using `ops/ci/migration-rule.sql`.

---

## 5. Web App (PWA) Rules

- **No raw HTML injection:** Never use `{@html}`, `innerHTML`, `outerHTML`, or `insertAdjacentHTML` (`web/eslint.config.js` enforces this).
- **CSS `@layer` tokens & WCAG contrast:** Platform tokens live in `web/src/lib/mwap-tokens.css` and are verified by `node --test web/unit/theme/tokens-contrast.test.mjs`.
- **Self-contained assets:** Bundle all scripts, fonts, and styles locally; do not load third-party scripts.
- **Portal links:** Only `web/src/lib/listing/links.ts` may construct external listing portal links, always with `target="_blank"` and `rel="noopener noreferrer"` (no prefetch/preview).
- **PWA-only mobile:** Homes has no native iOS/Android shell apps. Mobile users install the web app to their Home Screen and receive alerts via Web Push.
- **Concise UI copy:** Keep pages crisp (headers, labels, buttons, short values); put longer help text in tooltips (`InfoTip`) or docs.

---

## 6. Dependencies

- Pin dependencies to exact versions (`go.mod` + `vendor/`, `--save-exact` in `web/package.json`).
- Pin Docker base images and GitHub Actions by digest / commit SHA with a comment noting the human version.
- `web/` requires Node 26+ (see `web/package.json` `engines` and the pinned Node image in `Dockerfile`).

---

## 7. Running Checks & CI

CI runs on GitHub Actions (`.github/workflows/ci.yml`) on pull requests and pushes to `main`.

| Check | Command |
|---|---|
| Go vet, race tests, E-2 AST guard | `go vet -mod=vendor ./cmd/... ./internal/... ./web/... && go test -mod=vendor -race ./cmd/... ./internal/... ./web/...` |
| Web lint, HTML/link rules, unit + WCAG contrast, svelte-check, build | `ops/ci/web.sh` |
| Photo proxy & egress relay Worker tests | `ops/ci/img-proxy.sh` and `ops/ci/egress-relay.sh` |
| Migrations + 5-role/comment rules (PostGIS) | `ops/ci/migrations.sh --self-test && ops/ci/migrations.sh` |
| Compose, env templates, E-4, S5, ShellCheck, E-3, gitleaks | `ops/ci/ops-static.sh && ops/ci/shellcheck.sh && ops/ci/no-browser.sh source && ops/ci/gitleaks.sh` |
| Distroless Go image + E-3 image check | `docker build -f Dockerfile -t homes:local . && ops/ci/no-browser.sh image homes:local` |

On a green push to `main`, CI builds and publishes `ghcr.io/<owner>/homes` by digest.
