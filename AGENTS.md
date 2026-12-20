# Agent Guide — Homes

Homes is a self-hosted real-estate and neighborhood **PWA** (Progressive Web App) built with FastAPI, PostgreSQL/PostGIS, and SvelteKit. (Internal package directory `scout/`, Postgres roles, and `SCOUT_*` env variable prefixes are kept for compatibility.)

- For end-to-end deployment and regional customization instructions (new domain, new city/metro), read [`docs/SETUP.md`](docs/SETUP.md).
- For detailed operational procedures, see [`scout/ops/runbooks/`](scout/ops/runbooks/).

---

## 1. Secrets & Sensitive Files

- Never read or print `.env` files, `CREDENTIALS.local.txt`, `/run/secrets/*`, or API keys in logs, tests, commits, or replies.
- Never commit real credentials. Env templates in `scout/ops/env/*.env.example` must list every key with an empty value (enforced by `scout/ops/ci/ops.sh --static`).

---

## 2. Home-IP Protection & Security Invariants

These invariants are enforced by CI and must never be weakened:

1. **No portal requests from app or worker:** Never send HTTP requests to listing portals or portal image CDNs (`redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com`, `cdn-redfin.com`, `rdcpix.com`, `zillowstatic.com`, and subdomains).
   - **E-4 (`compose.yml` + `ops.sh`):** All portal hostnames are sinkholed to `0.0.0.0` and `::` in `app`, `worker`, and `migrate`.
2. **Single egress gate (E-2):** Only `scout/scout/egress/` may open outbound network connections. Do not import `httpx`, `urllib`, `requests`, `aiohttp`, `socket`, etc. anywhere else in `scout/scout/`. Enforced by `scout/ops/ci/check_egress_imports.py` (`scout/tests/` is exempt).
3. **No browsers in container images (E-3):** Never add Chromium, Playwright, Patchright, Puppeteer, Selenium, Xvfb, or noVNC to runtime dependencies, lockfiles, or `scout/Dockerfile`. Enforced by `scout/ops/ci/no-browser.sh`.
4. **Photo proxy & strict CSP (E-7):** Listing photos load exclusively through the configured `SCOUT_IMG_PROXY_ORIGIN` Cloudflare Worker (`scout/ops/cloudflare/img-proxy/`).
   - `scout/scout/api/photos.py` validates `SCOUT_IMG_PROXY_ORIGIN` (`https://<host>`, no port/path, not a portal host).
   - `scout/scout/web/security.py` and `scout/scout/api/app.py` inject that single validated origin into the `CSP img-src` header and `<meta name="scout-img-proxy">` in `index.html`.
   - Never run plain `wrangler dev` on `scout-img-proxy` or `scout-egress` (local dev uses the host IP); use `wrangler deploy` or `wrangler dev --remote`.
5. **Output scrub (E-8):** `OutputGuardMiddleware` (`scout/scout/api/output_filter.py`) strips portal image URLs from API responses.
6. **Secret isolation (S5):** `app` holds no third-party API keys, no worker password, and no `scout_owner` password. Only `worker` mounts `/run/secrets/*`. Only `migrate` holds `scout_owner`.
7. **Google OIDC & Per-User Isolation:** Human logins use Google OIDC (`scout/scout/auth/google_oidc.py`, with outbound calls isolated in `scout/scout/egress/google_oidc.py`) against an email allowlist managed via `POST /api/admin/users` (which queues HTML welcome emails through `ops.outbox` → `worker` → `cf_email.py`). Personal data (Files, Saved Areas, Saved Searches, Listing marks/ratings, Mortgage profiles) is private per user by default and shared explicitly via `core.account_share` or `core.item_share` (`scout/scout/core/sharing.py`).

---

## 3. Repository Layout

| Path | Content |
|---|---|
| `scout/scout/` | Python package serving both `app` (FastAPI) and `worker` (Procrastinate). |
| `scout/db/migrations/` | Append-only dbmate SQL migrations (`-- migrate:up` / `-- migrate:down`). |
| `scout/db/readonly-tables.txt` | Allowlisted tables granted `SELECT` to `scout_readonly` (SQL console & MCP `query_data`). |
| `scout/web/` | SvelteKit static PWA (`adapter-static`, TypeScript, MapLibre GL JS, service worker, Web Push). |
| `scout/ops/` | `compose.yml`, host ops scripts (`deploy.sh`, `rollback.sh`, `backup.sh`, `dc.sh`), env templates, Cloudflare Workers, runbooks. |
| `scout/ops/ci/` | Standalone CI check scripts called by `.github/workflows/ci.yml`. |
| `scout/data/` | Regional seed data (GeoJSON areas, search tiles, tax rules, insurance params, GIS layers, city/permit links). |
| `scout/contracts/` | JSON contracts shared between backend, Cloudflare Workers, and cloud agents. |
| `scout/tests/` | Python unit and PostGIS integration tests. |
| `scout-agents/` | Optional prompts, hooks, and tools for cloud agent routines. |
| `docs/SETUP.md` | Self-hosting and regional customization guide. |

---

## 4. Database & Migration Rules

- Never edit or delete an already-merged migration file in `scout/db/migrations/`. Always add a new numbered migration with `-- migrate:up` and `-- migrate:down`.
- Every migration that creates a table must do all four in the same file:
  1. Set table owner to `scout_owner`.
  2. Add `COMMENT ON TABLE` and `COMMENT ON COLUMN` for every column.
  3. Grant explicit privileges for the five roles: `scout_owner`, `scout_app`, `scout_worker`, `scout_explorer`, `scout_readonly`.
  4. If the table should be readable by `query_data` / SQL console, grant `SELECT` to `scout_readonly` and add the table to `scout/db/readonly-tables.txt`.
- Never grant `scout_explorer` or `scout_readonly` any privilege on schema `auth`.
- CI validates every migration sequentially against an empty `postgis/postgis:16-3.6` container using `scout/ops/ci/migration-rule.sql`.

---

## 5. Web App (PWA) Rules

- **No raw HTML injection:** Never use `{@html}`, `innerHTML`, `outerHTML`, or `insertAdjacentHTML` (`scout/web/eslint.config.js` enforces this).
- **Self-contained assets:** Bundle all scripts, fonts, and styles locally; do not load third-party scripts.
- **Portal links:** Only `scout/web/src/lib/listing/links.ts` may construct "Open in Redfin" / "Open in Zillow" links, always with `target="_blank"` and `rel="noopener noreferrer"` (no prefetch/preview).
- **PWA-only mobile:** Scout has no native iOS/Android shell apps. Mobile users install the web app to their Home Screen and receive alerts via Web Push.
- **Concise UI copy:** Keep pages crisp (headers, labels, buttons, short values); put longer help text in tooltips (`InfoTip`) or docs.

---

## 6. Dependencies

- Pin dependencies to exact versions (`==` in `scout/pyproject.toml`, `--save-exact` in `scout/web/package.json`), with a minimum 7-day release age (`exclude-newer = "7 days"` in `pyproject.toml`).
- Pin Docker base images and GitHub Actions by digest / commit SHA with a comment noting the human version.
- `scout/web` requires Node 26+ (see `scout/web/package.json` `engines` and the pinned Node image in `scout/ops/ci/lib.sh`).

---

## 7. Running Checks & CI

CI runs on GitHub Actions (`.github/workflows/ci.yml`) on pull requests and pushes to `main`. Every job invokes a script in `scout/ops/ci/`:

| Check | Command |
|---|---|
| Python lint, unit tests, E-2 egress guard | `scout/ops/ci/python.sh` |
| Web lint, HTML/link rules, unit tests, svelte-check, build | `scout/ops/ci/web.sh` |
| Photo proxy & egress relay Worker tests | `scout/ops/ci/img-proxy.sh` and `scout/ops/ci/egress-relay.sh` |
| Migrations + 5-role/comment rules (PostGIS) | `scout/ops/ci/migrations.sh` |
| Compose, env templates, E-4, S5 static checks | `scout/ops/ci/ops.sh --static` |
| ShellCheck + E-3 source browser guard | `scout/ops/ci/shellcheck.sh` and `scout/ops/ci/no-browser.sh source` |
| Secret scan & dependency audit | `scout/ops/ci/gitleaks.sh` and `scout/ops/ci/audit.sh` |
| Image build + E-3 image check | `docker build --target app -t scout-app:local scout && scout/ops/ci/no-browser.sh image scout-app:local` |

On a green push to `main`, the `image` job builds and publishes `ghcr.io/<owner>/scout-app` by digest (`sha-<commit>` and `:main`).
