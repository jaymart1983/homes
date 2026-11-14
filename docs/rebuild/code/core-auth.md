# Code analysis: backend core, authentication, roles, secrets, collections

Date: 2026-11-14.
Part: backend core, authentication, roles, secrets, collections.
Size: 16 files, 1,725 lines.

## 1. Summary

- The core is a small FastAPI app. One process serves the REST API, the SPA, the MCP server and the job scheduler.
- The permission module is the best code in this part. The route guard pattern is worth keeping.
- The authentication gate is fail-open. The default for `SCOUT_AUTH_REQUIRED` is `false`. With that value, every route is public.
- The session layer has a hard-coded default signing secret. It has no revocation and no rate limit.
- The `mcp` token scope gives full administrator access to the REST API.
- The webhook page proxy is a server-side request forgery (SSRF) hole into the home network.
- The repository has no table definition for `users` or `secrets`. The project log says those migrations are lost.
- Collections and pages cannot be the base of the raw data explorer. Both tables are empty in the live database. Drop both.
- This part makes no scrape requests. Its only runtime outbound request is the webhook page proxy, which has zero volume now.
- The current token model has no OAuth flow. That is the largest gap for Claude and Gemini phone access.

## 2. Scope and method

I read each file in the list fully. I also read these files for context only:

- `scout/docker-compose.yml`, `scout/.env.example`, `scout/caddy/Caddyfile`
- `scout/db/schema.sql` (table names only) and `scout/db/migrations/008`, `009`, `010`, `014`
- Parts of `scout/backend/app/mcp_server.py`, `routers/activity.py`, `routers/meta.py`, `routers/n8n.py`, `routers/captcha_proxy.py`
- Parts of `scout/PROGRESS.md`, `README.md` and `scout/backend/app/web/app.js`

I did not read `.env` or `CREDENTIALS.local.txt`. I did not use SSH. I did not start or stop a container. I did not run the code.

All paths below are relative to the repository root unless they start with `scout/backend/app/`. Short names such as `main.py` mean `scout/backend/app/main.py`.

## 3. Components

| # | Component | Files | Purpose | Quality | Verdict |
|---|---|---|---|---|---|
| 1 | App entrypoint and middleware | `main.py` | Create the app. Register 22 routers. Run the auth gate. Mount MCP and the SPA. | Fair | Rewrite |
| 2 | Configuration | `config.py` | Read `SCOUT_*` environment variables with pydantic-settings. | Fair | Refactor |
| 3 | Database layer | `db.py` | Hold one asyncpg pool. Permit a start without the database. | Fair | Refactor |
| 4 | Shared models | `models.py` | Pydantic models for the route planner only. | Fair | Refactor |
| 5 | Roles and permissions | `permissions.py`, migration `014_roles.sql` | Permission catalog, route guards, token scope mapping. | Good | Refactor |
| 6 | Passwords and user store | `services/auth.py` | Argon2 hashes. User rows. | Good | Keep |
| 7 | Sessions | `services/auth.py`, `routers/auth.py`, `main.py` | JWT in a cookie for 30 days. | Poor | Rewrite |
| 8 | Two-factor authentication | `routers/auth.py` | TOTP enroll, verify, disable. | Fair | Refactor |
| 9 | User and role administration | `routers/auth.py`, `services/auth.py` | CRUD for users and roles with escalation guards. | Good | Refactor |
| 10 | API tokens | `routers/tokens.py`, `services/auth.py`, migration `008_api_tokens.sql` | Hashed bearer tokens for MCP, n8n and the scraper. | Fair | Refactor |
| 11 | Secret store | `routers/secrets.py`, `services/secrets.py` | Fernet-encrypted API keys in the database. Write-only API. | Fair | Refactor |
| 12 | Collections | `routers/collections.py`, `services/collections.py`, migration `009_collections.sql` | User-defined record types stored as JSONB. | Fair | Drop |
| 13 | Pages registry and webhook proxy | `routers/pages.py`, `services/pages.py`, migration `010_pages.sql` | Server-defined SPA tabs. Proxy for n8n webhook data. | Poor | Drop |
| 14 | Dependencies | `requirements.txt` | Exact pins for direct dependencies. | Fair | Refactor |
| 15 | Image build | `Dockerfile` | Build the backend image. | Fair | Rewrite |

## 4. Component details

### 4.1 App entrypoint and middleware (`main.py`)

Facts:

- The lifespan starts the MCP session manager, the database pool and the scheduler worker (lines 27-38).
- CORS permits every origin, method and header (lines 44-46). The comment at line 43 says to restrict this in production.
- The auth gate is an HTTP middleware (lines 74-108). It resolves the caller on each request. It sets `request.state.principal`, `scopes` and `perms`.
- The gate rejects a request only when `SCOUT_AUTH_REQUIRED` is true (line 97).
- The gate exempts the prefixes `/auth`, `/ui`, `/static`, `/mcp` and `/captcha-` (lines 99-101).
- The gate also exempts the exact paths `/n8n/sso`, `/health` and `/` (lines 102-103).
- `/health` returns the database state and an ntfy topic name (lines 111-117).
- The MCP app is mounted at `/mcp` (line 127). The SPA is mounted at `/ui` from a folder on disk (line 148).
- A second middleware adds a no-cache header to SPA files (lines 129-143).

Assessment:

- One process for the API, the SPA and MCP fits the three-container target. Keep that shape.
- The gate is in the wrong layer. HTTP middleware does not see WebSocket routes.
- The gate is fail-open by default. That is the most serious problem in this part.
- The router list is tied to features that the rebuild removes or replaces (n8n, CAPTCHA proxy, campgrounds, custom scrapers).

Verdict: rewrite. The file is 148 lines. A new entrypoint costs less than a repair.

### 4.2 Configuration (`config.py`)

Facts:

- 22 fields. All have defaults. No field is required.
- The default database password is a weak hard-coded value (line 11).
- 7 of the 22 fields configure RapidAPI Zillow providers (lines 24-35). `scout/PROGRESS.md` line 30 calls that path dead.
- `local_tz` defaults to `America/Boise` (line 46).
- The auth switch and the secret key are not in this class. Other modules read them from `os.environ` directly.

Assessment:

- Configuration lives in four places: this class, raw `os.environ` reads in seven modules, the `secrets` table and the `app_settings` table.
- The app starts with unsafe defaults. It does not stop when a required secret is absent.

Verdict: refactor. Keep pydantic-settings. Put every environment value in one class. Make the secret key and the database password required.

### 4.3 Database layer (`db.py`)

Facts:

- One asyncpg pool with 1 to 8 connections (line 18).
- `connect()` tries one time. If it fails, the pool stays `None` until the process restarts (lines 15-21).
- `pool()` raises `RuntimeError` when the pool is absent (lines 35-38).
- No JSON codec is registered. Each service converts JSONB by hand with a `_j()` helper.
- There is no migration runner. `schema.sql` runs only when Postgres initializes an empty data folder (`scout/docker-compose.yml` line 13). `README.md` lines 87-92 show a manual loop for the migrations.

Assessment:

- The wrapper is clear and small. Raw asyncpg fits a database-centric app and an explorer that reads the catalog.
- The absence of a migration runner already caused lost table definitions. See defect D17.

Verdict: refactor. Keep asyncpg. Add a retry, a JSON codec, timeouts and a migration runner.

### 4.4 Shared models (`models.py`)

Facts:

- Seven Pydantic models. All serve the route planner and the leg-relay feature.
- Each model has a user in `routers/listings.py`, `routers/routing.py`, `routers/activity.py`, `optimization.py` or `itinerary_store.py`.
- The file has no models for users, tokens, secrets or collections. Those live in the routers.

Verdict: refactor. Move these models next to the route feature if that feature stays. The rebuild needs one schema module for each domain.

### 4.5 Roles and permissions (`permissions.py`)

Facts:

- A permission is a string `<page>:<action>`. The catalog has 20 pages and 40 permissions (lines 27-55).
- `need()` builds a FastAPI dependency. It fails at import time when a permission name is unknown (lines 122-135).
- `perms_for_user()` reads the role from the database. It caches the result for 15 seconds. It returns an empty set on an error (lines 84-101).
- `can_grant()` stops a user who gives more access than that user holds (lines 142-148).
- API token scopes map to permissions (lines 62-77). The scopes `admin` and `mcp` both map to full access (lines 72-73).
- `has()` returns `True` for every check when the auth switch is off (lines 112-113).
- 117 of the 135 router routes carry a `need()` guard. I counted them with a script.

Assessment:

- The design is sound. The guard is declarative and hard to forget.
- The catalog mirrors the old SPA tabs. The rebuild needs a new catalog.
- Custom roles are more than two users need. Three fixed roles exist in migration `014_roles.sql`: admin, member, viewer.

Verdict: refactor. Keep the guard pattern. Replace the catalog. Remove the auth-off bypass. Give AI clients a separate permission set that is not full access.

### 4.6 Passwords and user store (`services/auth.py`)

Facts:

- Passwords use Argon2 through `pwdlib` with the recommended settings (lines 14, 32-40).
- The minimum password length is 8 characters (lines 128-130).
- Email is the user key. The code changes it to lower case.
- The code protects the last admin from removal and from demotion (lines 157-163, 189-202).

Verdict: keep. The two existing `pw_hash` values can move to the new database without a password reset.

### 4.7 Sessions (`services/auth.py`, `routers/auth.py`)

Facts:

- A session is an HS256 JWT with `sub`, `iat` and `exp`. The lifetime is 30 days (line 45 of `services/auth.py`).
- The signing secret comes from `SCOUT_SECRET_KEY`, then from `/app/secret.key`, then from a hard-coded constant (lines 19-25).
- The login route sets an HttpOnly cookie. It also returns the token in the response body (lines 61-63 of `routers/auth.py`).
- On `scoutguide.net` hosts the cookie covers the parent domain. The reason is n8n single sign-on (lines 42-46).
- Logout only deletes the cookie (lines 149-153). The server keeps no session record.
- The login route has no rate limit and no lockout (lines 49-63).

Assessment:

- A stateless 30-day token cannot be revoked. A password change does not end other sessions.
- The model has no path for an iPhone app or for OAuth clients such as Claude.

Verdict: rewrite. Use server-side sessions for people. Add an OAuth 2.1 flow for MCP clients. See section 11.

### 4.8 Two-factor authentication (`routers/auth.py`)

Facts:

- TOTP uses `pyotp` with a window of one step before and after (lines 57, 125, 143).
- Enroll returns the secret, the `otpauth` URI and an inline SVG QR code (lines 95-114). The QR code needs no network request.
- Disable needs the password and a current code (lines 137-146).
- Enroll needs only a session. It replaces the secret and sets `totp_enabled=false` immediately (line 100).
- The secret is stored as plain text in `users.totp_secret` (line 100).
- There are no recovery codes. There is no protection against code replay.

Verdict: refactor. Keep the enroll flow and the QR code. Fix the defects D7 and D14.

### 4.9 User and role administration (`routers/auth.py`, `services/auth.py`)

Facts:

- Routes exist for user list, create, delete, password reset and role change (lines 195-244).
- Routes exist for role list, create, update and delete with reassignment (lines 267-310).
- Each route checks both the permission and the grant rule (`_guard_grant`, `_guard_target`, lines 161-177).
- The legacy column `users.is_admin` is still written on each change.

Verdict: refactor. Keep the user routes and the guards. Remove the custom role editor unless the owner wants it.

### 4.10 API tokens (`routers/tokens.py`, `services/auth.py`)

Facts:

- Token format: `scout_<8 hex>_<40 url-safe characters>` (lines 78-79 of `services/auth.py`). The entropy is 240 bits.
- The database stores only the SHA-256 hash and the prefix (migration `008_api_tokens.sql`). The plain token is shown one time.
- Tokens have a name, scopes, an optional expiry time and a last-used time.
- Valid scopes: `read`, `write`, `admin`, `n8n`, `mcp` (line 15 of `routers/tokens.py`). The default scope is `mcp` (line 25).
- A token has no link to a user row. The principal is the token name.
- Each request with a token runs one `SELECT` and one `UPDATE` (lines 93-98).

Assessment:

- The storage scheme is correct for machine clients. The scraper can keep using it.
- The scope model is too coarse. The `mcp` scope is full access.
- Static tokens do not satisfy the phone apps. To my knowledge, Claude connects to an authenticated remote MCP server through OAuth. The research part must confirm this for Claude and for Gemini.

Verdict: refactor. Keep hashed static tokens for the scraper only. Add OAuth for AI clients. Bind each grant to a user.

### 4.11 Secret store (`routers/secrets.py`, `services/secrets.py`)

Facts:

- Values are Fernet-encrypted. The key comes from `SCOUT_SECRET_KEY` or from `/app/secret.key` (lines 17-29 of `services/secrets.py`).
- If neither exists, the code generates a key and writes it to `/app/secret.key` (lines 23-28).
- The compose file has no volume for `/app/secret.key`. The file lives in the container layer.
- The API never returns a value. It returns only "set" flags (lines 45-63 of `routers/secrets.py`).
- A credential can have two parts: `key` and `secret` (lines 39-43 of `services/secrets.py`).
- The list of known integrations is hard-coded: Anthropic, Census, Walk Score, GreatSchools, NPS, Ticketmaster, SeatGeek, Resend (lines 16-33 of `routers/secrets.py`).
- The same key signs session tokens and encrypts secrets.

Assessment:

- The write-only API is a good idea. The owner can change a key from a phone.
- Key management is weak. A container rebuild can make every stored secret unreadable. `scout/PROGRESS.md` lines 37-40 confirm this.

Verdict: refactor. Keep the encrypted table and the write-only API. Make the key a required environment value. Use a separate key for sessions.

### 4.12 Collections (`routers/collections.py`, `services/collections.py`)

Facts:

- A collection is a row in `collections` with a name, a label and a field list in JSONB.
- A record is a row in `collection_records` with `data` in JSONB and an optional `geography` point.
- Field types: `string`, `number`, `bool`, `date`, `text`, `select`, `geo`, `ref` (line 10 of `services/collections.py`).
- Validation covers `required`, `number`, `bool` and `select` only (lines 65-83).
- Queries support JSONB containment, a radius search, `limit` and `offset` (lines 122-144).
- Nine REST routes and seven MCP tools use this service. It is the current path for the AI to add data.
- Both tables are empty in the live database.

Verdict: drop. See section 5 for the reasons and for the parts to use again.

### 4.13 Pages registry and webhook proxy (`routers/pages.py`, `services/pages.py`)

Facts:

- A page is a row with a slug, a title, an icon, a type and a JSONB `spec`.
- Type `collection` shows a collection as a tab. Type `webhook` shows data from an n8n webhook.
- `GET /pages/{slug}/data` makes a server-side request to `spec.url` with `spec.method` (lines 54-76 of `routers/pages.py`).
- The `pages` table is empty in the live database.

Assessment:

- The feature exists for n8n. The three-container target has no n8n container.
- The proxy accepts any URL and any method. See defect D3.

Verdict: drop.

### 4.14 Dependencies (`requirements.txt`)

Facts:

- 18 direct dependencies with exact pins. The header explains the reason (lines 1-7).
- `pytest` is in the runtime list (line 16).
- `dkimpy` and `dnspython` exist for direct-to-MX mail (lines 25-27).
- `mcp` is pinned to 1.30.0. The comment says version 2 renamed `FastMCP` and changed the session API (lines 32-34).
- Transitive dependencies such as Starlette have no pin. There is no lock file.

Verdict: refactor. Keep the exact-pin policy. Add a lock file with hashes. Split test dependencies from runtime dependencies.

### 4.15 Image build (`Dockerfile`)

Facts:

- Base image `python:3.12-slim` with no digest (line 1).
- The process runs as root. There is no `USER` line.
- There is no `HEALTHCHECK`.
- `COPY app ./app` includes the `web` folder (line 8). That folder is 28 MB and holds five APK files.
- One uvicorn process on port 8000 (line 10).

Verdict: rewrite. The new image needs a UI build stage, a non-root user and a health check. The file is 10 lines.

## 5. Raw data explorer: can collections and pages be the base?

No. The collections feature solves a different problem.

| Need of the raw data explorer | Collections today |
|---|---|
| Show every real table (`listings`, `events`, `campgrounds`, `news_items`, new place tables) | Shows only rows in `collection_records` |
| Read column names and types from the database catalog | Reads a hand-written field list in JSONB |
| Edit a row by its primary key with typed values | Replaces one JSONB document |
| Sort by a column | Fixed order: `updated_at DESC` or distance |
| Filter by a column with operators | JSONB containment only |
| Show a total row count and pages | No count. `limit` has no maximum. |
| Work on 626,060 rows in `listing_snapshots` | `OFFSET` paging only |
| Show and edit `geometry` and `jsonb` columns | One point for each record. No geometry editor. |
| Record who changed a row | No audit record |

Other reasons:

- `collections`, `collection_records` and `pages` have zero rows. No data moves. No user habit depends on them.
- The target is database-centric with real tables. A second schema system inside JSONB works against that target.
- The AI must add data. Typed tables give the AI and the map one shape for each data type. A generic document table does not.

Parts to use again in the explorer:

- The idea of a small metadata registry. Use it for labels, hidden columns, read-only flags and the map column of each real table.
- The query builder in `services/collections.py` lines 122-144. It numbers parameters safely and joins a radius filter with other filters.
- The REST shape `/{name}/records` with `limit` and `offset`.
- The geo input formats `{lat, lng}` and `[lat, lng]` (lines 86-94).

A design that fits the target (idea, not from the code):

1. Read tables and columns from `information_schema.columns` and `pg_index`.
2. Accept only table and column names that the catalog returned. Never put user text into SQL identifiers.
3. Give the app tables their own schema. About 110 n8n tables share `public` today.
4. Mask or exclude `users.pw_hash`, `users.totp_secret`, `api_tokens.token_hash` and `secrets.value`.
5. Use keyset paging and `pg_class.reltuples` for large tables.
6. Return `geometry` as GeoJSON. Edit `jsonb` as JSON text.
7. Guard the explorer with one admin permission. Write each change to an audit table.

## 6. Defects and security problems

Severity is my rating. "Conditional" means that the effect depends on a live setting that I did not read.

| ID | Severity | File and line | Defect |
|---|---|---|---|
| D1 | Critical (conditional) | `main.py:97`, `services/auth.py:28-29`, `permissions.py:112-113`, `routers/auth.py:157-158`, `scout/docker-compose.yml:47` | The auth gate is fail-open. The default is `false`. With that value every route is public on the tunnel host. This includes `PUT /secrets`, `POST /tokens` and `/auth/users`. A caller can mint a full-access token without a login. |
| D2 | High (conditional) | `services/auth.py:19-25` | The JWT signing secret defaults to a hard-coded constant. The default applies when `SCOUT_SECRET_KEY` is empty and `/app/secret.key` is absent. In that state anyone can forge an admin session. The key file is created only on first use of the secret store, so a new container can start in that state. |
| D3 | High | `routers/pages.py:54-76` | SSRF. A caller with `data:edit` stores any URL and method. A caller with `data:view` receives up to 500,000 characters of the response. Targets include the scraper control API, n8n, ntfy, the Unraid admin UI and other home LAN devices. The scopes `write`, `n8n` and `mcp` hold both permissions. With D1 active, no login is necessary. |
| D4 | High | `permissions.py:72-73`, `routers/tokens.py:25` | The `mcp` scope maps to full access. It is also the default scope for a new token. A token given to an AI client can read users, set secrets and mint tokens through the REST API. |
| D5 | Medium | `routers/tokens.py:29-39` | Token creation has no grant check. A role with only `admin:tokens` can mint an `admin` token and get full access. This contradicts the module text in `permissions.py:13-15`. |
| D6 | Medium | `routers/auth.py:49-63`, `121-129`, `137-146` | No rate limit and no lockout on login or on TOTP checks. The route is public. Each attempt runs Argon2, so a flood also uses CPU that Plex shares. |
| D7 | Medium | `routers/auth.py:95-102` | TOTP enroll disables two-factor authentication without a password or a current code. A stolen session can remove 2FA. An enroll that the user does not finish also leaves 2FA off. |
| D8 | Medium | `services/auth.py:43-54`, `166-180`, `routers/auth.py:149-153` | Sessions cannot be revoked. Logout deletes only the cookie. A password change does not end other sessions. A stolen token stays valid for up to 30 days. |
| D9 | Medium | `main.py:74` and `routers/activity.py:32-34` | WebSocket routes bypass the auth gate. HTTP middleware does not run for WebSocket connections. `/ws/activity` has no check of its own. |
| D10 | Medium | `services/secrets.py:13`, `21-29` | The Fernet key file is in the container layer. A rebuild makes all stored secrets unreadable. If the write fails, the code ignores the error and the key exists only in memory (lines 27-28). |
| D11 | Medium | `scout/docker-compose.yml:10`, `142-144`, `config.py:11` | The database password has a weak default. n8n uses the same database role and the same database. n8n can read `users` and `secrets`. |
| D12 | Medium | No file | No tests exist for auth, permissions, tokens, secrets, collections or pages. `scout/backend/tests` holds only `test_optimization.py`. |
| D13 | Low | `main.py:86-90` | A deleted user keeps a valid session. The permission set becomes empty, but 7 HTTP routes have no `need()` guard and stay reachable. Examples: `GET /settings`, `GET /notifications`, `/push-debug`. |
| D14 | Low | `routers/auth.py:57`, `100` | The TOTP secret is stored as plain text. A used code can be used again inside its window. There are no recovery codes. |
| D15 | Low | `services/auth.py:19-25`, `services/secrets.py:17-29` | One key signs sessions and encrypts secrets. A key change for one purpose breaks the other. |
| D16 | Low | `services/secrets.py:18-20`, `32-36` | A `SCOUT_SECRET_KEY` value that is not a valid Fernet key breaks the secret store. Login still works with that value, so the fault can stay hidden. |
| D17 | Low | `services/secrets.py:63-66`, `routers/secrets.py:51-56` | A value that does not decrypt reads as "not set". The owner gets no error after a key loss. |
| D18 | Low | `main.py:44-46` | CORS permits every origin, method and header. |
| D19 | Low | `routers/auth.py:42-46`, `61-62` | The session cookie covers all `scoutguide.net` subdomains. The host test uses `endswith` without a dot. The `Secure` flag is off on other hosts. |
| D20 | Low | `routers/auth.py:63` | Login returns the session token in the JSON body. The SPA does not use it. The HttpOnly cookie loses value if a client stores the token. |
| D21 | Low | `main.py:116` | `/health` returns an ntfy topic name without authentication. |
| D22 | Low | `main.py:148`, `Dockerfile:8` | `/ui` serves five APK files without authentication. The same files are copied into each image. |
| D23 | Low | `db.py:15-21` | The database pool does not retry. If Postgres is not ready at start, the app stays degraded until a restart. |
| D24 | Low | `db.py:35-38` | A missing pool raises `RuntimeError`. Routes for collections, pages and tokens then return 500, not 503. The module text promises 503. |
| D25 | Low | `services/auth.py:98`, `main.py:92`, `mcp_server.py:373` | Each token request writes `last_used_at`. An MCP request verifies the token two times. |
| D26 | Low | `services/collections.py:114`, `118` | `create_record` inserts the raw collection name. The lookup uses the normalized name. A name with upper case causes a foreign key error and a 500 response. |
| D27 | Low | `services/collections.py:168-172` | An update without a geo value keeps the old point. The map position and the data can disagree. |
| D28 | Low | `services/collections.py:65-83`, `86-94` | Weak validation. `bool("false")` gives `True` (line 80). Types `date`, `ref`, `string` and `text` get no check. Unknown keys pass. Latitude and longitude get no range check. |
| D29 | Low | `services/collections.py:138-139`, `routers/collections.py:54-55` | `limit` has no maximum. A negative value causes a database error and a 500 response. |
| D30 | Low | `services/collections.py:51-55` | `POST /collections` replaces the field list of an existing collection without a warning. Existing records get no check. |
| D31 | Low | `routers/pages.py:1-2`, `services/pages.py:22`, `28` | The module text says the webhook URL stays private. `GET /pages` returns `spec` with the URL. |
| D32 | Low | `routers/pages.py:67-76` | The proxy ignores the response status. JSON mode has no size limit. |
| D33 | Low | `services/auth.py:147-154`, `159-163`, `225-230` | Check-then-write without a transaction. Two concurrent requests can cause a 500 response or remove the last admin. |
| D34 | Low | `routers/tokens.py:36-37` | A negative `expires_days` creates an expired token. Zero means no expiry. |
| D35 | Low | `routers/secrets.py:66-74` | Secret names get no validation. A name that ends in `__secret` collides with the two-part scheme. |
| D36 | Low | `main.py:74`, `127`, `129` | Two `BaseHTTPMiddleware` layers wrap the MCP streaming app. This pattern may cause problems with long-lived streams. I did not test it. |
| D37 | Low | `main.py:44`, `74` | A 401 from the gate does not pass through the CORS middleware. A cross-origin client sees a network error, not a 401. |
| D38 | Low | `main.py:33-37` | The scheduler task is cancelled but not awaited. If the task stops with an error, nothing restarts it. |
| D39 | Low | `Dockerfile:1-10`, `requirements.txt:16` | The image runs as root. It has no health check. The base image has no digest. `pytest` is installed in production. |
| D40 | Low | `scout/db/migrations/008_api_tokens.sql:14` | The index `api_tokens_hash_ix` duplicates the index of the `UNIQUE` constraint. |

Two findings are outside the file list but touch this part:

- **D41, High, schema drift.** No file in `scout/db` creates the `users` table or the `secrets` table. `scout/PROGRESS.md` line 365 lists "recover 008_secrets/009_users migrations" as open work. Git history has no such files. The numbers 008 and 009 now belong to other migrations. A new database built from the repository cannot run authentication or the secret store.
- **D42, Medium, committed capability token.** `scout/docker-compose.yml` lines 52 and 93 and `scout/caddy/Caddyfile` line 16 contain the CAPTCHA path token as a default. `main.py:101` exempts that path from the gate. The token is in git history. I do not print the value here.

## 7. Dead code and stale text

| File and line | Item |
|---|---|
| `services/auth.py:122-125` | `is_admin()` has no caller. |
| `services/auth.py:141`, `153`, `201`, `258` | The `admin` parameter and the `users.is_admin` column are legacy. `role` is the source of truth. |
| `routers/auth.py:184`, `202` | `NewUser.is_admin` exists for legacy clients. |
| `main.py:100` | The `/static` exemption has no matching mount or route. |
| `config.py:24-35` | RapidAPI provider settings. `scout/PROGRESS.md` line 30 calls the RapidAPI pull path dead. |
| `routers/collections.py:1-2` | The text describes `read` and `write` scopes. The code uses `data:*` permissions. |
| `routers/tokens.py:1-2` | The text says minting needs an admin user session. The code accepts any caller with `admin:tokens`, including an API token. |
| `main.py:43`, `125`, `146` | Comments describe Tailscale access and Claude Desktop. Public access now uses a Cloudflare Tunnel. |
| `README.md:109-113` | The text says the login page is not wired. `app.js` line 1853 has a login form handler. |
| `services/secrets.py:65` | `except (InvalidToken, Exception)` is the same as `except Exception`. |
| `main.py:41` | The version string is `0.1.0` and never changes. |

## 8. Outbound network requests

This part makes no request to a listing site, an event site or a paid API.

| # | Target | Source | Purpose | From home IP | Volume |
|---|---|---|---|---|---|
| 1 | Any URL in `pages.spec.url`. The intended target is n8n on the compose network. | `routers/pages.py:67-68` | Get webhook data for a custom page. | Only if the URL is external. The intended target is internal. | Zero now. The `pages` table is empty. One request for each page view if used. |
| 2 | Docker Hub, `deb.debian.org`, `pypi.org` | `Dockerfile:1`, `4`, `7` | Image build. | Yes, if the build runs on the Unraid host. | About 50 to 150 requests for each build (estimate). Builds are rare. |
| 3 | `postgres:5432` | `db.py:18` | Database pool. | No. Internal network. | 1 to 8 open connections. |

Notes:

- `config.py` holds the base URLs for ntfy, the scraper and RapidAPI. Other parts make those requests.
- The URLs in `routers/secrets.py` lines 16-33 are help links for the UI. The server does not request them.
- The QR code for TOTP is made locally. No request leaves the server.
- Request 1 is a risk for the home IP address. Any stored URL would be requested from that address.

## 9. Code and ideas to use again

Code:

- `permissions.need()` and `need_any()` with the import-time name check (`permissions.py:122-139`).
- `permissions.can_grant()` and `normalize()` (`permissions.py:142-161`).
- `perms_for_user()` with a short cache and a fail-closed default (`permissions.py:84-101`).
- Argon2 hashing with `pwdlib` (`services/auth.py:14`, `32-40`). The existing hashes stay valid.
- The hashed API token scheme: prefix, SHA-256, one-time display, expiry, last-used time (`services/auth.py:71-112`, migration `008`).
- The last-admin guards (`services/auth.py:157-163`, `189-202`).
- The TOTP enroll flow with an inline SVG QR code (`routers/auth.py:95-114`).
- Fernet encryption with a write-only API (`services/secrets.py`, `routers/secrets.py`).
- The "set only if it decrypts" flag logic (`routers/secrets.py:51-56`), with a visible error added.
- The two-part credential model (`services/secrets.py:39-43`).
- The parameter-numbered query builder with a radius filter (`services/collections.py:122-144`).
- The no-cache header rule for app shell files (`main.py:129-143`).
- The role seed rows for admin, member and viewer (migration `014_roles.sql`).

Ideas:

- One process for the API, the UI and MCP. This fits the container target.
- Degraded start plus a `/health` route that reports the database state.
- A catalog that both the server and the UI read, so the UI hides what the server forbids.
- Exact pins with a written reason (`requirements.txt:1-7`).
- A metadata registry for tables, taken from the collections field list.

## 10. Risks for the rebuild

1. **Lost table definitions.** `users` and `secrets` exist only in the live database. Dump the live schema before any migration work.
2. **Secret key loss.** The Fernet key may exist only as `/app/secret.key` inside the stopped backend container. A `docker compose down` or a rebuild would delete it. Copy the key first, or plan to enter each API key again.
3. **MCP authentication gap.** The current model is a static bearer token. Phone AI apps most likely need OAuth. This is new work with no code to reuse here.
4. **AI access is full access today.** The `mcp` scope equals admin. The rebuild must define a narrower AI permission set before the server becomes public again.
5. **Sensitive tables in the explorer.** A raw explorer and a raw SQL tool can show password hashes, TOTP secrets, token hashes and encrypted keys. A mask list is necessary.
6. **Shared schema with n8n.** About 110 n8n tables share `public` and the same database role. The explorer would list them. The owner must decide if n8n stays.
7. **Old permission strings in role rows.** `roles.permissions` holds strings from the old catalog. `normalize()` rejects unknown names. The role rows need a data migration.
8. **Fail-open habits.** Several clients may depend on an open API. The scraper has a token setting. The Android WebView needs the login page. Test each client with the gate always on.
9. **Scheduler in the API process.** `main.py` starts the job worker. The rebuild must decide which container runs jobs. An API restart stops jobs today.
10. **No tests.** Nothing verifies auth behavior. A rewrite cannot compare old and new behavior automatically.
11. **Pinned MCP SDK.** `mcp==1.30.0` blocks version 2. OAuth support may need a newer SDK. The upgrade changes the app mount and the session code.
12. **Hard-coded domain.** The cookie logic names `scoutguide.net` in code (`routers/auth.py:46`). A host change would break sessions silently.
13. **Home IP exposure through the proxy.** If the webhook proxy stays, any stored URL is requested from the home IP address.
14. **Session model for the iPhone app.** A cookie works in a WebView. A native app needs tokens that it can store and renew. The current code has no renewal.

## 11. Recommendations for the target

These are proposals. They are not facts from the code.

1. Remove the auth switch. Authentication is always on. The app must refuse to start without a signing key.
2. Use two separate keys: one for sessions and one for the secret store. Both are required environment values.
3. Store sessions in a table: random token, hash, user, device label, created time, last-seen time, revoked flag. This gives logout, revocation and a device list.
4. Add an OAuth 2.1 authorization flow for MCP clients. Each grant belongs to a user. Decide between a flow inside the app and an external identity provider.
5. Give AI grants a fixed permission set: read all data, write to named tables, no user admin, no secrets, no token minting.
6. Keep static hashed tokens for the scraper only. Give that token one narrow scope.
7. Reduce roles to admin and member unless the owner wants custom roles.
8. Enforce the gate with a FastAPI dependency on each router, including WebSocket routes. Do not use HTTP middleware for authorization.
9. Add a rate limit to login and TOTP routes.
10. Encrypt TOTP secrets. Add recovery codes. Require a password to start a new enroll.
11. Replace collections and pages with typed tables and a catalog-driven explorer (section 5).
12. Add a migration runner that records applied files in a table.
13. Restrict CORS to the app origin.

## 12. Open questions

1. Is `SCOUT_AUTH_REQUIRED` set to `true` in the live `.env` file?
2. Is `SCOUT_SECRET_KEY` set in the live `.env` file? If not, does the stopped backend container still hold `/app/secret.key`?
3. Which stored secrets still matter? Is it simpler to enter them again than to move them?
4. Does n8n stay? If not, the pages feature, the SSO route, the parent-domain cookie and the `n8n` scope all go.
5. Does the owner want custom roles, or only admin and member?
6. Which OAuth approach serves both Claude and Gemini on phones? The research part must confirm client support.
7. Do people keep password plus TOTP, or move to passkeys or an identity provider?
8. Which tables may the AI write? May the AI run raw SQL?
9. Which tables are read-only in the explorer? `listing_snapshots` is one candidate.
10. Does the couple need user-defined data sets at all? The feature has zero rows after months of use.

## 13. Items not verified

- I did not read the live environment values. D1, D2 and D10 depend on them.
- I did not run the code. Findings come from reading the source.
- The request count for an image build is an estimate.
- The OAuth statements about Claude and Gemini come from my general knowledge, not from this repository.
