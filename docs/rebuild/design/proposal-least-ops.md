# Scout Guide rebuild: proposal with the smallest operations load

Date: 2026-11-14.
Lens: smallest operations load, smallest number of moving parts, exactly three containers, smallest monthly cost.
Scope: one architecture proposal. This document changes no code and no container.
Inputs: the 13 code reports in `docs/rebuild/code/` and the 15 research reports in `docs/rebuild/research/`.
Each number with the label "estimate" is not a measured value.

## 0. Summary of the decisions

| # | Topic | Decision | Cost each month |
|---|---|---|---|
| 1 | Containers | Exactly three: `db`, `app`, `worker`. The tunnel client runs inside `app`. `app` and `worker` use one image. | 0 USD |
| 2 | n8n, ntfy, Caddy | Remove all three. | 0 USD |
| 3 | Jobs | One worker loop that reads a `schedule` table. No queue library. | 0 USD |
| 4 | Listings, Utah and Boise | RentCast API. One full refresh each week and one query each day for new listings. | About 34 USD (estimate) |
| 5 | Egress | No scraper and no browser. The server calls documented APIs and public feeds only, through one allow-list module. | 0 USD |
| 6 | Places | OpenStreetMap as the one stored source. The couple and the AI add notes, ratings and missing places. | 0 USD |
| 7 | Events | NowPlayingUtah calendar feed and Ticketmaster Discovery API. | 0 USD |
| 8 | MCP | One endpoint at `/mcp`. The app is its own OAuth server. 18 typed tools. | 0 USD |
| 9 | UI | One SvelteKit single-page app. MapLibre map. OpenFreeMap tiles. | 0 USD |
| 10 | Mobile | Installed web app (PWA) on both phones first. Then a Capacitor shell for the iPhone through TestFlight. A small native car app for Android Auto. | 8.25 USD from phase 8 (99 USD each year). 25 USD one time for Google Play. |
| 11 | Email | Purelymail. Four mailboxes on `scoutguide.net`. | About 0.83 USD (10 USD each year) |
| 12 | Backup | The worker makes a `pg_dump` each night. One copy goes to the Unraid array. One encrypted copy goes to Cloudflare R2. | 0 USD (estimate) |

Answer to the owner's question:

- **Map tiles cost no money.** The recommended tile source is free and needs no account.
- **Email costs a small amount.** Full mailboxes on the custom domain cost about 10 USD each year. The domain and Cloudflare DNS add no cost.

Parts that this proposal removes to keep the system small:

1. The scraper container, Chromium, Xvfb, noVNC and the CAPTCHA relay.
2. n8n, ntfy and Caddy.
3. The mail client in the app, the Cloudflare Worker and the D1 mail store.
4. The route planner, the leg relay, and the Invest, Neighborhoods, Explore and Research tabs.
5. The AI buttons in the app. Claude and Gemini replace them through MCP.
6. The encrypted secret store, custom roles, the WebSocket stream and feature flags.
7. Campground availability alerts, off-road routes, weather and the Idaho assessor lookup.

Known losses, stated plainly:

1. The app shows no listing photos. RentCast supplies none. Each listing has links to Zillow, Redfin and Google Street View.
2. The app has no open-house data and no "pending" status. RentCast supplies only `Active` and `Inactive`.
3. Price changes can arrive as much as 7 days late with the weekly refresh.
4. Places have no public ratings. Each place has an "Open in Google Maps" link.

---

## 1. Containers and processes

### 1.1 Decision

Use exactly three containers and one compose file.

| Container | Image | Processes | Function | Host ports |
|---|---|---|---|---|
| `db` | `postgis/postgis:16-3.4` (the current image) | PostgreSQL | The one database: content, login data, schedules, run history. | None |
| `app` | `scout` (built from the repository) | Web server and `cloudflared` | UI files, REST API, MCP server, OAuth server, raw data explorer. It applies the migrations at start. | None |
| `worker` | `scout` (the same image, a different command) | One Python loop | All calls to data sources. Mail read, mail send, push send and backup. | None. It listens on no socket. |

Reason: one image means one build, one dependency list and one version number. Two commands give the two roles.

Rules:

1. `app` never calls a data source. The one exception is the address search box, which uses two geocoder hosts.
2. `worker` is the only process that calls data sources.
3. Postgres is the only link between `app` and `worker`.
4. All state is in Postgres or in the `.env` file. A restart loses no state.
5. No image contains a browser.
6. After a new install, each data source is disabled. A person enables each source.

Memory (estimate, not measured): `db` 0.3 to 0.6 GB, `app` 0.3 to 0.4 GB, `worker` 0.1 to 0.3 GB.
The current scraper alone has a 3 GB limit.

### 1.2 How the public tunnel connects

Decision: the `cloudflared` program runs inside the `app` container as a second process.

Reason: the lens requires exactly three containers. The tunnel client holds no data and has one setting, the token.

Path of a request:

1. The phone opens `https://app.scoutguide.net`.
2. Cloudflare holds the HTTPS certificate and accepts the request.
3. Cloudflare sends the request through the tunnel to `cloudflared` in the `app` container.
4. `cloudflared` sends plain HTTP to `http://localhost:8000` in the same container.

Facts from the research:

- `cloudflared` opens outbound connections only. The router needs no port forward. The host publishes no port.
- The tunnel is available on all Cloudflare plans. The cost is 0 USD.
- Cloudflare returns error 524 if the app gives no response in 125 seconds. Long work is a job, not an open request.

Start script of the `app` container:

1. Run `dbmate --wait up` with the owner role.
2. Start `cloudflared tunnel --no-autoupdate run` with the token from `.env`.
3. Start the web server.
4. Wait for the first process that stops. Then stop the container. Docker starts it again.

Operations notes:

- Use an exact `cloudflared` version in the Dockerfile. Cloudflare supports versions that are less than one year old. Update it two times each year.
- The tunnel host rule is in the Cloudflare dashboard. Record it in `docs/operations.md`.
- One public host name is sufficient: `app.scoutguide.net`. The MCP server is the path `/mcp`.
- Honest trade-off: a `cloudflared` update needs an image build, and two processes write to one log.
- Equal alternative: a stock `cloudflare/cloudflared` container as a fourth entry. It needs six compose lines and no code change. Use it only if the owner prefers it.

### 1.3 What replaces n8n

Plain Python code in the `worker` container and three tables.

| n8n function | Replacement |
|---|---|
| Timers | Rows in `jobs.schedule`. The worker runs each due row. |
| Retry | The next scheduled run. A source stops after 3 failures in sequence. |
| Run history | One row in `jobs.job_run` for each run. |
| Manual start | A "Run now" button on the Jobs page. It sets `run_requested_at` on the schedule row. |
| Enable and disable | A switch on each source and on each schedule. |
| Visual editor | None. A new automation is a code change. This agrees with the owner decision. |

Remove with n8n: `services/n8n.py`, `routers/n8n.py`, seven MCP tools, the Automations tab, the `n8n` token scope, the parent-domain cookie, and the folder `/mnt/cache/appdata/scout/n8ndata`.

Before the removal, count the rows in the n8n table `workflow_entity`. Export them as JSON if the count is not zero. See section 4.

### 1.4 ntfy and Caddy in plain words

**ntfy**

- What it is: a small server for push messages. A program sends a short text to a "topic". A phone app that subscribes to the topic shows the text.
- Why it is here: the June 2026 design wanted phone alerts with no Google service.
- What it does now: the backend sends it a copy of each alert. The code reports found no subscriber. The Android app uses a different path.
- iPhone fact: a self-hosted ntfy server cannot send to an iPhone without the public `ntfy.sh` service and the ntfy app.
- **Decision: remove.** An inbox in the app, Web Push and alert mail replace it. See section 10.4.

**Caddy**

- What it is: a web server that stands in front of an app. It holds the HTTPS certificate and passes each request to the applicable container.
- Why it is here: the June 2026 design had no public address. Phones used Tailscale, and Caddy gave those private names a valid certificate.
- What it does now: it serves private port 8443 for six host names. The public address does not use it.
- **Decision: remove.** Cloudflare holds the certificate and the tunnel reaches the app directly.
- Effect: the installed Android APK 1.5 stops if it uses the old address on port 8443. The rebuild replaces that APK.

### 1.5 Networks and compose sketch

| Network | Members | Internet path | Purpose |
|---|---|---|---|
| `data` (`internal: true`) | `db`, `app`, `worker` | No | Database traffic only |
| `out` | `app`, `worker` | Yes | Tunnel, data sources, mail, push |

`db` is only on `data`. It has no internet path and no host port.

```yaml
# Sketch. Not a tested file.
name: scout
x-portal-deny: &portal_deny_list     # the full list is in section 6.2
  - "www.redfin.com:0.0.0.0"
  - "www.zillow.com:0.0.0.0"
services:
  db:
    image: postgis/postgis:16-3.4
    env_file: .env
    volumes: ["/mnt/cache/appdata/scout/pgdata:/var/lib/postgresql/data"]
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U $$POSTGRES_USER"] }
    networks: [data]
    restart: unless-stopped
  app:
    build: .
    command: ["scout-app"]          # dbmate up, cloudflared, web server
    env_file: .env
    depends_on: { db: { condition: service_healthy } }
    healthcheck: { test: ["CMD", "scout-health", "app"] }
    extra_hosts: *portal_deny_list   # see section 6
    networks: [data, out]
    restart: unless-stopped
  worker:
    build: .
    command: ["scout-worker"]
    env_file: .env
    depends_on: { app: { condition: service_healthy } }
    healthcheck: { test: ["CMD", "scout-health", "worker"] }
    extra_hosts: *portal_deny_list
    volumes: ["/mnt/user/backups/scout:/backups"]
    mem_limit: 512m                  # estimate, no browser
    networks: [data, out]
    restart: unless-stopped
networks:
  data: { internal: true }
  out: {}
```

The compose file has no default value for a secret. The app stops at start if a required secret is absent.

---

## 2. Backend stack and code structure

### 2.1 Stack decisions

| Part | Decision | Reason |
|---|---|---|
| Language and framework | Python and FastAPI. Keep them. | The current core has this shape. One process serves the API, the UI and MCP. |
| Database access | `asyncpg` and raw SQL. Keep them. | The code already uses them. A catalog-driven explorer needs raw SQL. No second driver is necessary. |
| Migrations | dbmate with plain SQL files. `schema.sql` stays in git. | One static binary. It has a ledger, a lock and a wait function. The repository can then build the database. |
| Job system | A hand-written loop of about 300 lines (estimate) with `schedule` and `job_run` tables. | One worker runs one job at a time. No concurrency means no queue library and no lock logic. |
| MCP and OAuth | The official `mcp` Python SDK, version 2.x, with an exact pin. | One dependency supplies the MCP endpoint and the OAuth routes. FastMCP 4.x had 22 releases from 2026-08-31 to 2026-11-13. |
| Configuration | `pydantic-settings`. Each secret is a required field. | The app must not start with a default secret. |
| Frontend build | SvelteKit static build in a build stage of the same Dockerfile. | No Node process runs in production. |
| Secrets | One `.env` file on the server. No secret table. | The Fernet key of the old secret store is a moving part that can disappear. |

The research report `platform.md` recommends Procrastinate for the queue. This proposal selects the report's fallback.
Reason: the load is fewer than 500 jobs each day (estimate), and one sequential loop removes the defects that the old queue had.
Upgrade path: add Procrastinate only if two jobs must run at the same time.

### 2.2 Code layout

```
scout/
  compose.yml  Dockerfile  .env.example
  db/migrations/*.sql   db/schema.sql   db/seed/areas.geojson
  server/scout/
    config.py  db.py  egress.py  permissions.py  audit.py
    auth/        passwords, sessions, TOTP, API tokens, OAuth storage and pages
    services/    one function for each operation: listings, places, events, news,
                 notes, areas, compare, explorer, jobs, notify
    api/         REST routes. Each route calls a service function.
    mcp/         MCP tools. Each tool calls the same service function.
    worker/      loop.py and one adapter file for each source
  web/           SvelteKit single-page app
  mobile/android-car/    Kotlin car app (phase 7)
  mobile/ios-shell/      Capacitor shell (phase 8)
  docs/          operations.md, dns.md, restore.md
```

Rule: REST and MCP share one service layer. Then Claude and Gemini get each function that the UI has.

### 2.3 Current code that stays

| Current code | Use in the rebuild |
|---|---|
| `permissions.need()` and `need_any()` (`permissions.py:122-139`) | Keep the guard pattern. Replace the catalog with six permissions and two fixed roles. |
| Argon2 hashing with `pwdlib` (`services/auth.py:14, 32-40`) | Keep. The two `pw_hash` values stay valid. |
| Hashed API token scheme (`services/auth.py:71-112`) | Keep for the car app token. |
| TOTP enroll flow with the local QR code (`routers/auth.py:95-114`) | Keep. Add a password check before a disable. |
| Last-admin guards (`services/auth.py:157-163, 189-202`) | Keep. |
| Listing filter builder and PostGIS patterns (`routers/listings.py:39-74, 107-125`) | Keep. Add an indexed bounding-box filter. |
| `GET /listings/near` nearest-first query (`routers/listings.py:94-127`) | Keep as the base of drive mode and the car app. |
| Merge upsert rule and two-miss rule (`routers/realestate.py:97-131, 153-159`) | Keep the rules. Add a source filter and a complete-pull flag. |
| Overpass client (`services/overpass.py:48-95`) | Keep. Add a category-to-tag map. Merge `meta` in place of a replace. |
| Geocode chain with the one-request-each-second lock (`geocode.py`) | Keep. Add the `geocode_cache` table. Remove the Nominatim call. |
| Photon label builder (`routers/meta.py:68-78`) | Keep for the address search box. |
| Google News RSS query and parser (`services/news.py:184-207`) | Keep for the news feed. |
| MIME parser `_parse_raw` (`services/mail.py:235-259`) | Keep for listing alert emails. |
| Market SQL: median price by area (`services/ai.py:43-57`, `routers/ai.py:117-120`) | Keep as the base of the compare function. |
| Design tokens, icon set, card and marker styles (`style.css:1-16`, `app.js:152-166`) | Keep as the start of the new stylesheet. |
| Window Shop interaction design (`app.js:1587-1696`) | Keep the design. Write the code again. |
| Deep-link idea (`#tab=`, `#modal=`) | Keep as real URL routes. |

### 2.4 Current code that goes

`scheduler.py`, the full `scraper/` folder, `captcha_proxy.py`, `activity.py`, `ntfy.py`, the n8n files, `pages`, `collections`, `scrapers`, the mail router and service, `mail-worker/`, the AI router and service, `research`, `recreation.py`, `offroad.py`, `assessor.py`, `neighborhoods.py`, `weather.py`, `routing.py`, `optimization.py`, `itinerary_store.py`, the RapidAPI module, `secrets.py`, `caddy/`, and the current Android project.

### 2.5 New code

1. The OAuth storage methods, the login page and the consent page.
2. The MCP tool set (section 8).
3. The worker loop, the egress module and the source adapters.
4. The raw data explorer and the audit log.
5. The SvelteKit UI and the PWA files.
6. The compare statistics.
7. The Android Auto car app and the iPhone shell.

---

## 3. Data model

### 3.1 Schemas and roles

| Schema | Content |
|---|---|
| `core` | Areas, sources, raw records, places, listings, events, news, notes, saved searches, area metrics, map layers |
| `auth` | Users, sessions, API tokens, OAuth clients, codes and tokens |
| `jobs` | Schedules and run history |
| `ops` | Notifications, push targets, audit log, mail log, backup log, settings |
| `public` | Extensions only (PostGIS, `pg_trgm`) |

| Role | Used by | Rights |
|---|---|---|
| `scout_owner` | Migrations only | Owns all objects |
| `scout_app` | `app`, login and OAuth code | Read and write on all four schemas |
| `scout_data` | `app`, for the explorer and the MCP row tools | Read and write on `core`, `jobs`, `ops`. No right on `auth`. |
| `scout_worker` | `worker` | Read and write on `core`, `jobs`, `ops`. No right on `auth`. |
| `scout_readonly` | Free SQL from the explorer and from MCP | `SELECT` on `core` only. Statement limit of 5 seconds. |

A code defect in the explorer or in an MCP tool then cannot show a password hash or a token.

### 3.2 Canonical tables

Each content table has a generated integer key and the provenance columns of section 3.3.

**`core.source`** (the source registry and the provider limits in one table)

| Column | Purpose |
|---|---|
| `id`, `slug`, `name` | Identity. Examples: `rentcast`, `osm`, `nowplayingutah`, `ticketmaster`, `google_news`, `alert_email`, `user`, `ai_assistant`. |
| `kind` | `api`, `feed`, `file`, `mail`, `user`, `ai` |
| `license_note`, `attribution`, `terms_url` | The UI shows the attribution next to the data. |
| `allowed_hosts text[]` | The egress module permits only these hosts for this source. |
| `enabled` | Default `false`. A person enables each source. |
| `min_gap_seconds`, `daily_request_cap`, `monthly_request_cap`, `cost_per_request_usd` | Budget limits |
| `requests_today`, `requests_month`, `paused_until`, `failures_in_sequence`, `last_ok_at` | State. It survives a restart. |

**`jobs.schedule`** and **`jobs.job_run`**

| Table | Columns |
|---|---|
| `schedule` | `id`, `source_id`, `kind`, `area_id`, `params jsonb`, `every_seconds`, `enabled`, `next_due_at`, `run_requested_at`, `requested_by`. Unique (`kind`, `area_id`). |
| `job_run` | `id`, `schedule_id`, `source_id`, `started_at`, `finished_at`, `status` (`running`, `ok`, `partial`, `error`, `blocked`, `skipped_budget`, `interrupted`), `complete_pull`, `request_count`, `cost_usd`, `rows_seen`, `rows_new`, `rows_changed`, `hosts text[]`, `error_text`, `triggered_by`. |

**`core.raw_record`** (raw ingestion records)

| Column | Purpose |
|---|---|
| `id`, `source_id`, `external_id`, `job_run_id`, `fetched_at` | Which source, which record, which run |
| `content_hash` | Unique with (`source_id`, `external_id`). The worker writes a new row only when the payload changes. |
| `payload jsonb`, `body text` | The record as the source sent it. `body` holds text that is not JSON, such as a calendar entry or a mail message. |

Retention: keep the newest row for each record with no end date. Remove older rows after 180 days.

**`core.area`**

`id`, `slug`, `name`, `kind` (`region`, `county`, `city`, `group`, `neighborhood`, `zip`, `custom`), `region` (`utah` or `boise`), `parent_id`, `geom geography(MultiPolygon,4326)`, `label_point`, `timezone`, `external_ids jsonb`.
This table replaces `locations`. A point with a radius cannot describe the corridor or southeast Boise.

**`core.place`**

`id`, `kind` (`restaurant`, `cafe`, `brewery`, `winery`, `bar`, `shopping`, `entertainment`, `campground`, `venue`, `park`, `other`), `subkind`, `name`, `street`, `city`, `state`, `postal_code`, `geom geography(Point,4326)`, `area_id`, `phone`, `website`, `opening_hours`, `cuisine`, `tags jsonb`, `status` (`open`, `closed`, `unknown`).

**`core.listing`**

`id`, `street`, `unit`, `city`, `state`, `postal_code`, `county`, `geom`, `area_id`, `address_key`, `status` (`active`, `stale`, `inactive`), `price`, `beds`, `baths`, `sqft`, `lot_sqft`, `year_built`, `property_type`, `hoa_fee`, `listed_date`, `removed_date`, `mls_name`, `mls_number`, `agent_name`, `office_name`, `miss_count`, `details jsonb`.

- The app calculates days on market from `listed_date`. It stores no counter.
- `address_key` is a normalized address. It permits a later match with a second source.
- No `property` table. Reason: one listing source needs no identity across sources.

**`core.listing_change`** (history, only on a change)

`id`, `listing_id`, `changed_at`, `field` (`price`, `status`, `listed`, `removed`), `old_value`, `new_value`, `job_run_id`.
This table replaces `listing_snapshots`, which wrote 626,060 rows for 13,132 listings.

**`core.event`**

`id`, `title`, `description`, `category`, `start_at timestamptz`, `end_at`, `all_day`, `timezone`, `venue_place_id`, `venue_name`, `address`, `geom`, `area_id`, `url`, `image_url`, `series_key`, `status`.
A venue is a `place` row with the kind `venue`. The map shows one pin for each series at a venue.

**`core.news_item`**

`id`, `url`, `url_hash` (unique), `title`, `publisher`, `summary`, `published_at`, `area_id`, `category`. News has no geometry. It is a feed.

**`core.note`** (user notes, for the couple and for the AI)

`id`, `target_type` (`place`, `listing`, `event`, `area`, `none`), `target_id`, `author_user_id`, `body`, `rating` (1 to 5), `marks text[]` (`favorite`, `visited`, `want_to_go`, `rejected`), `tags text[]`, `geom` (optional pin), `created_via`, `client_name`, `created_at`, `updated_at`, `deleted_at`.

**Other small tables**

| Table | Content |
|---|---|
| `core.saved_search` | `user_id`, `name`, `area_id`, `filters jsonb`, `notify` |
| `core.area_metric` | `area_id`, `metric`, `period_start`, `period_kind`, `value`, `source_id`, `job_run_id` |
| `core.layer_feature` | `layer`, `name`, `geom geometry`, `props jsonb`, `source_id`. For transit, hazard and boundary overlays. |
| `core.geocode_cache` | `query_key`, `lat`, `lng`, `provider`, `quality`, `fetched_at` |
| `ops.audit_log` | `id`, `at`, `actor_user_id`, `via`, `client_name`, `tool_or_route`, `table_name`, `row_id`, `action`, `before jsonb`, `after jsonb` |
| `ops.notification`, `ops.push_target`, `ops.mail_log`, `ops.backup_log`, `ops.egress_day`, `ops.setting` | Inbox, push subscriptions, sent mail, backups, request counts for each host and day, settings |

Each table and each column gets a SQL comment. The explorer and the MCP tool `describe_data` show the comments.

### 3.3 Provenance columns

Put this set on `place`, `listing`, `event`, `news_item`, `area_metric` and `layer_feature`.

```sql
source_id      integer     NOT NULL REFERENCES core.source(id),
external_id    text,                    -- the id that the source uses
raw_record_id  bigint      REFERENCES core.raw_record(id),   -- newest payload
last_run_id    bigint      REFERENCES jobs.job_run(id),
first_seen_at  timestamptz NOT NULL DEFAULT now(),
last_seen_at   timestamptz NOT NULL DEFAULT now(),
created_at     timestamptz NOT NULL DEFAULT now(),
updated_at     timestamptz NOT NULL DEFAULT now(),
created_by     integer,                 -- auth.user id. NULL means a loader.
updated_by     integer,
created_via    text        NOT NULL,    -- 'loader', 'ui', 'mcp'
client_name    text,                    -- 'Claude', 'Gemini', from the OAuth client
evidence_url   text,                    -- where a person or the AI found the fact
review_state   text        NOT NULL DEFAULT 'none',  -- 'none', 'unreviewed', 'accepted'
locked_fields  text[]      NOT NULL DEFAULT '{}',    -- a loader does not replace these
hidden_at      timestamptz,             -- a hidden row stays hidden after a refresh
duplicate_of   bigint,                  -- the row that this row repeats
UNIQUE (source_id, external_id)
```

Result: each row answers four questions. Which source? Which run? Which raw payload? Which person or AI client changed it?

### 3.4 How the app stores data that the AI adds

1. The AI writes only through typed MCP tools. It has no SQL write and no free table write.
2. A new row from the AI has `source_id = ai_assistant`, `created_via = 'mcp'`, and `client_name` from the OAuth client.
3. `created_by` is the Scout user who approved that AI connection.
4. A new place or event from the AI has `review_state = 'unreviewed'`. The UI shows a small mark and a Review list.
5. An AI change to a loader row adds the field name to `locked_fields`. The next refresh keeps the AI value.
6. The AI cannot delete. `hide_record` sets `hidden_at`. A person can show the row again.
7. Each write adds one row to `ops.audit_log` with the values before and after. This gives an undo.
8. The same rules apply to a person who edits in the UI, with `created_via = 'ui'`.

### 3.5 Duplicates

- One source row is one table row. The app does not merge rows from two sources.
- When two rows describe one thing, the lower-priority row gets `duplicate_of`. Default views hide it.
- Event rule: two rows are one event if all four conditions are true. The thresholds are estimates.
  1. The local date is the same.
  2. The start times are in a range of 90 minutes.
  3. The points are in a radius of 200 m.
  4. The `pg_trgm` title similarity is 0.45 or more.
- Priority for events: Ticketmaster for start time and coordinates. NowPlayingUtah for description.
- A person or the AI can set or clear `duplicate_of` with `update_record`. No merge tool is necessary.

---

## 4. Data migration

### 4.1 Decision

Start with a new database. Move only the two user rows. Archive all other data in one verified dump.

Reasons:

1. All 13,132 listings are stale since 2026-11-03 and use Redfin ids. The new source uses different ids.
2. The new listing source loads the Boise area again, with its own list dates and listing history.
3. The events, campgrounds and news rows are Idaho data from sources that the rebuild removes or loads again.
4. A new database never contains the n8n tables. No `DROP TABLE` runs on live data.

### 4.2 What moves, what goes to the archive, what the rebuild discards

| Old table | Live rows | Action |
|---|---|---|
| `users` | 2 | **Move** to `auth.user`: name, `pw_hash`, role and TOTP secret. The passwords stay valid. |
| `roles` | few | Do not move. The new app has two fixed roles: `admin` and `member`. |
| `api_tokens`, `secrets` | 2, unknown | Do not move. Make new tokens. Put provider keys in `.env`. |
| `listings`, `listing_snapshots` | 13,132 and 626,060 | **Archive** in the dump. Do not move. |
| `events` | 2,586 | Archive. The new feeds load current events. |
| `campgrounds` and the four availability tables | 3,652 and unknown | Archive. The OpenStreetMap loader loads campgrounds again for the two regions. |
| `news_items` | 4,414 | Archive. The feed starts new. |
| `locations` | 10 | Do not move. `core.area` replaces it. |
| `itineraries`, `collections`, `pages`, `scrapers`, research tables, job tables, `notifications`, `app_settings` | 15 or 0 or unknown | Archive. Do not move. |
| About 110 n8n tables | unknown | Archive. Do not move. |
| D1 mail store at Cloudflare | unknown | Export all rows to one JSON file in the archive. Do not import them into the new mailboxes. |

"Archive" means this: the full dump file stays on the array and in R2 with no end date. `docs/restore.md` gives the command that loads it into a scratch database.

### 4.3 Steps

1. Keep the old stack stopped. Only the old `postgres` container runs.
2. Rename the old compose file to `docker-compose.old.yml`. A person then cannot start the old scheduler by accident.
3. Make a full dump with `pg_dump -Fc`. Make a roles dump with `pg_dumpall --globals-only`.
4. Verify the dump with `pg_restore --list`. Copy both files to the array and to a second device.
5. Export the definitions of `users` and `secrets` with `pg_dump --schema-only`. No file in the repository defines them.
6. Run `SELECT count(*) FROM workflow_entity;`. If the count is not zero, export the rows as JSON and show them to the owner.
7. Create the new database `scout_v2` in the same Postgres server. Apply the new migrations.
8. Copy the old `users` table into a temporary `legacy` schema of `scout_v2`. Fill `auth.user` from it. Drop the `legacy` schema.
9. Connect the new app to `scout_v2`. Do not change the old database.
10. After 30 days with no problem, drop the old database. The dump stays.
11. Archive and then remove `/mnt/cache/appdata/scout/n8ndata`. It holds the n8n encryption key.

The old Fernet key (`/app/secret.key` in the stopped backend container) is not necessary. The rebuild moves no stored secret.

---

## 5. Listing data source

### 5.1 Decision

Use the **RentCast API** as the one listing source for the Utah area and the Boise area.

| Item | Value |
|---|---|
| Plan | Developer: 0 USD with 50 requests, then 0.20 USD for each request |
| Schedule | One full refresh each week. One query each day for listings that are 2 days old or less (`daysOld`). |
| Requests | About 30 for one full refresh (estimate). About 222 each month (estimate). |
| **Cost** | **About 34 USD each month (estimate)** |
| Cap in the app | 250 requests each month, which is 40 USD. The worker stops the source at the cap. |
| Second weekly refresh | One setting. About 42 USD each month (estimate). Set the cap to 300 requests then. |

Reasons:

1. RentCast is a documented API with public prices. It is not a scraper. No portal sees the home IP address.
2. Its terms permit storage in your own system, also after you cancel.
3. One request returns a maximum of 500 listings. One plan covers Utah and Idaho.
4. The adapter is one endpoint and about 30 calls. It needs no proxy, no browser and no CAPTCHA step.
5. Only a successful request counts.

Options that cost more than the budget:

- **FLAG:** RentCast Foundation (daily full refresh) costs 74 USD each month.
- **FLAG:** HasData Startup costs 59 USD each month with monthly payment. The 49 USD price needs annual payment.
- **FLAG:** An Intermountain MLS feed for Boise costs 100 USD each month plus 100 USD one time.

### 5.2 Limits of RentCast

1. No photos and no listing URL. The app builds links to Zillow, Redfin and Google Street View from the address.
2. No open-house data.
3. Status is `Active` or `Inactive` only. No "pending".
4. The data is not a direct MLS feed. The vendor aims for 96 percent coverage. No independent test for Utah or Idaho exists.
5. RentCast has no hard spending limit. The cap in `core.source` is the control.
6. Search is by city, ZIP code or circle. The adapter uses circles and then filters with the area polygons in PostGIS.

### 5.3 Test before payment

1. Run one full refresh on the free plan (about 30 of the 50 free requests).
2. Compare the counts with the research counts for October 2026.
   - Salt Lake County: 3,608 to 4,893.
   - Davis County: 940 to 1,391.
   - Ada County: 1,786 to 3,405.
3. Pass condition: each county count is 85 percent or more of the low value. This threshold is a proposal.
4. Record the real request count of one refresh. Calculate the cost estimate again.
5. If the test fails, stop and decide with the owner. The research fallback is HasData, which has a cost flag and a terms-of-use risk.

### 5.4 Areas that the adapter loads

| Region | Content |
|---|---|
| Utah | Lehi, all of Salt Lake County, all of Davis County, and six Weber County cities south of Ogden. The six cities are Roy, Riverdale, South Ogden, Washington Terrace, Uintah and Hooper. |
| Boise | Ada County: Boise, Meridian, Eagle, Garden City, Star, Kuna. Southeast Boise is a separate area with the official City of Boise polygon. Barber Valley is a second area next to it. |

- Ogden is not in the area. West Haven and the Canyon County cities are not in the area. The owner can add each one as an area row.
- The worker discards each listing outside the region polygons.
- All other Idaho collection stops. The new system has no schedule row for it.

### 5.5 Ingest rules

1. One transaction for each page. Validate each field before the write.
2. Write a `listing_change` row only when price or status changes.
3. A pull is "complete" only if each page of each circle returned HTTP 200.
4. After one complete pull without a listing, set its status to `stale`. After two, set it to `inactive`.
5. An incomplete pull changes no status.
6. The daily query adds new listings. It never changes the status of other listings.

### 5.6 Free supplements

- The owner can use the official Zillow connector in Claude for photos and live status. Scout does not store Zillow data.
- Saved-search alert emails give signals for price cuts and open houses. See section 11.3.
- Send one question to `licensing@utahrealestate.com` about an IDX license for one household with an agent as sponsor. This costs nothing. If the answer is positive later, only the Utah adapter changes.

---

## 6. Egress design that protects the home IP address

### 6.1 Decision

The system has no scraper. The server sends requests only to documented APIs, public feeds, public data files, the mail provider and push services.

Reason: the probable cause of the restrictions was Scout scrape traffic to Redfin and Zillow. The smallest and safest design removes that traffic class fully.

The research report `egress.md` recommends a paid unblocker API. That recommendation applies to a design that still reads Redfin or Zillow pages.
This proposal reads neither site. An unblocker would be a paid part with no function. This proposal does not use one.

### 6.2 Controls

| # | Control | How |
|---|---|---|
| 1 | No scraper code | The `scraper/` folder, the Redfin and Zillow adapters, and the on-demand photo and gallery routes do not exist in the new repository. |
| 2 | No browser | No image contains Chromium, Playwright, Patchright or Selenium. A CI check fails the build if one appears. |
| 3 | One egress module | Each outbound HTTP request uses `scout/egress.py`. The module refuses a host that is not in `allowed_hosts` of an enabled source. |
| 4 | Deny list | The compose file maps the portal host names to `0.0.0.0` with `extra_hosts` in `app` and `worker`. A code defect then cannot reach them. |
| 5 | Budgets | Each source has a minimum gap, a daily cap and a monthly cap in `core.source`. The worker stops at a cap. |
| 6 | Stop rules | An HTTP 403 or 429 response stops the source for 24 hours. A run makes no second try after a block. Three failures in sequence disable the source and send an alert. |
| 7 | UI rule | No tap in the UI starts a request to a data source. The one exception is the address search box. |
| 8 | Mail rule | The server never opens a link or an image from an alert email. |
| 9 | Honest client name | Public feeds get a client name with a contact address, for example `ScoutGuide/2 (personal app, scout@scoutguide.net)`. |
| 10 | Request ledger | The egress module counts each request in `ops.egress_day` by container, host and day. The Jobs page shows the list. |

Deny list in the compose file:

```yaml
x-portal-deny: &portal_deny_list
  - "redfin.com:0.0.0.0"
  - "www.redfin.com:0.0.0.0"
  - "zillow.com:0.0.0.0"
  - "www.zillow.com:0.0.0.0"
  - "realtor.com:0.0.0.0"
  - "www.realtor.com:0.0.0.0"
  - "homes.com:0.0.0.0"
  - "www.homes.com:0.0.0.0"
  - "trulia.com:0.0.0.0"
  - "www.trulia.com:0.0.0.0"
```

Decision on a container firewall: do not add one. The permitted APIs use CDN addresses that change. A firewall by address needs regular maintenance, and the `NET_ADMIN` capability.
The allow-list in the HTTP client and the deny list give the same result for this design.

### 6.3 Hosts that the server contacts

| Container | Host | Purpose | Requests (estimate) |
|---|---|---|---|
| `worker` | `api.rentcast.io` | Listings | About 222 each month |
| `worker` | `overpass-api.de`, `overpass.kumi.systems` | Places and campgrounds from OpenStreetMap | 10 to 20 each week |
| `worker` | The NowPlayingUtah feed host | Utah events | 1 each day |
| `worker` | `app.ticketmaster.com` | Events for Utah and Boise | 30 to 120 each day |
| `worker` | `news.google.com` | News feed | 4 each day |
| `worker` | `geocoding.geo.census.gov` | One geocode for each new address | 0 to 50 each day, with a cache |
| `worker` | The Realtor.com and Zillow research file hosts | Market files for the compare view | 3 to 5 each month |
| `worker` | `imap.purelymail.com`, `smtp.purelymail.com` | Alert mailbox and alert mail | 96 polls each day. Fewer than 20 messages each day. |
| `worker` | Web Push services of Apple, Google and Mozilla. Later `api.push.apple.com`. | Push | Fewer than 20 each day |
| `worker` | The Cloudflare R2 endpoint | Backup copy | 1 to 2 each day |
| `worker` | UGRC, Census, City of Boise and FEMA map services | Context layers. A person starts each import. | Fewer than 100 each year |
| `app` | `photon.komoot.io`, `geocoding.geo.census.gov` | Address search box, with a cache and one request each second | 3 to 10 for each search |
| `app` | Cloudflare | The tunnel | Continuous. No reputation effect. |

Total: fewer than 300 requests each day (estimate). The old scraper sent about 22,000 requests each day to `www.redfin.com` during a backlog (estimate from the code report).

### 6.4 Traffic from the phones

- The phone loads map tiles from OpenFreeMap and event images from their hosts. This is usual browser traffic at a low volume.
- The app loads no listing photo from a portal CDN, because it stores no photo link.
- A tap on "Open in Zillow" opens the portal in the phone's browser. This is one person who reads one page.

### 6.5 Test that proves the design

Do this test at the end of phase 1. Use neutral hosts for the negative tests where possible.

1. **Deny list.** Run `docker exec scout-worker-1 curl -m 10 -sS https://www.redfin.com`. Pass condition: the command fails. Repeat for `www.zillow.com`.
2. **Allow-list.** A unit test calls the egress module with `https://example.com`. Pass condition: the module refuses the request. CI runs this test.
3. **No browser.** List the packages in the image. Pass condition: no Chromium, Playwright, Patchright or Selenium package.
4. **Ledger.** After 7 days, read `ops.egress_day`. Pass condition: each host is in section 6.3, and the count of refused requests is 0.
5. **Independent capture (one time).** Capture the TLS client hello packets on the Docker bridge for 24 hours with `tcpdump`. Read the server names in Wireshark on the Mac. Pass condition: each name is in section 6.3.
6. **Fail closed.** Set a wrong RentCast key. Start a run. Pass condition: the run fails after one request, and the source stops for 24 hours.

### 6.6 Before the new system starts

1. Check the home address at the public Akamai Client Reputation lookup. The research report `egress.md` gives the link.
2. Keep a note of the date. Watch Amazon and other sites for 14 days after phase 1.
3. The link between the Scout traffic and the Amazon restrictions is probable, not proven. If restrictions return, stop the `worker` container first and examine `ops.egress_day`.

---

## 7. Place sources and event sources

### 7.1 Places: decision

Use **OpenStreetMap** through the Overpass API as the one stored place source. Use it for both regions.

| Map kind | OpenStreetMap tags (start list) |
|---|---|
| Restaurant | `amenity=restaurant`, `fast_food`, `food_court` |
| Coffee shop | `amenity=cafe` |
| Brewery | `craft=brewery`, `microbrewery=yes` |
| Winery | `craft=winery` |
| Bar | `amenity=bar`, `pub`, `biergarten` |
| Shopping | `shop=*` from a selected list, `amenity=marketplace` |
| Entertainment | `amenity=cinema`, `theatre`, `arts_centre`, `nightclub`. `leisure=bowling_alley`, `amusement_arcade`, `escape_game`. `tourism=museum`, `gallery`, `zoo`, `theme_park`. |
| Campground | `tourism=camp_site`, `caravan_site` |

Design:

1. One loader. It generalizes the current `services/overpass.py`. The key is `osm:{type}/{id}`.
2. One query for each region and each kind group. About 10 queries each week (estimate).
3. The loader keeps `opening_hours`, `cuisine`, `phone` and `website` when OpenStreetMap has them.
4. A place that disappears from two complete pulls gets the status `closed`. The loader hides no row that has a note.
5. Each place has an "Open in Google Maps" link for ratings, hours and photos. The link needs no API key.
6. The couple's own ratings and marks are `core.note` rows. The map can filter and sort by them.
7. The couple or the AI adds an absent place with `add_place`.
8. The map shows the text "© OpenStreetMap contributors".

Measured facts from the research (2026-11-14):

- Food and drink places in OpenStreetMap: 2,684 in Salt Lake County, which is 110 percent of the official employer count. 469 in Davis County (95 percent). 953 in Ada County (83 percent).
- Opening hours: 58 percent of these places in the Salt Lake Valley, and 34 percent in Boise.
- OpenStreetMap has 0 wineries in Salt Lake County. Add wineries by hand or with the AI.

Sources that this proposal does not use, with the reason:

| Source | Reason |
|---|---|
| Overture Maps Places | The research report recommends it as the base layer. It has about 1.85 times the official count and needs a filter, a monthly release lookup and a match job against OpenStreetMap. Two sources need match logic. One source needs none. |
| Google Places API and UI Kit | It needs a billing account, a key and quota settings. Its terms forbid storage of ratings. The plain link gives the same data to the user. |
| Utah DABS and TTB lists | The export function of the DABS report is not confirmed. The rows have no coordinates. |
| Yelp | **FLAG:** 229 USD each month, more than the budget. |

Condition to add Overture later: after 30 days of use, the couple finds that more than 1 of 10 known places is absent. This threshold is a proposal.
The data model already permits a second source. No schema change is necessary.

### 7.2 Events: decision

Use two feed jobs each day in plain Python.

| Source | Covers | Facts from the research |
|---|---|---|
| NowPlayingUtah calendar feed (iCal) | Utah community, arts, festivals and arena events | 7,745 occurrences and 1,504 unique events on 2026-11-14. About 861 are in the area (estimate). It has 48 Delta Center events. It has addresses and no coordinates. |
| Ticketmaster Discovery API | Concerts, sports and theatre for Utah and for Boise | Free key. Default quota of 5,000 calls each day. The sync needs 30 to 120 calls each day (estimate). Events have coordinates. |

Design:

1. Geocode each new address one time with the US Census geocoder. Store the result as a `place` row with the kind `venue`.
2. Keep only events inside a region polygon. This removes Ogden and Park City events.
3. Use the first part of the NowPlayingUtah `UID` as `series_key`. The map shows one pin for a series at a venue.
4. Mark duplicates with the rule in section 3.5.
5. Delete a Ticketmaster row 30 days after the event. The Ticketmaster terms permit storage only "for reasonable periods". The 30 days are a proposal.
6. Add farmers markets, the Red Butte concert series and other finds by hand or with the AI (`add_event`).

Two steps before the build:

1. Register for a Ticketmaster API key. Count the returned events for each Salt Lake venue.
2. Write to the Utah Cultural Alliance. Ask for permission for one daily read and for the client name to send.

If NowPlayingUtah refuses, use Ticketmaster plus hand and AI entries. That set misses most small community events.

Not selected: the Delta Center RSS feed (it gives only the next 10 events), SeatGeek (terms not readable), and each browser scrape.
Known gap: Boise community events. The research examined no Boise calendar. The AI can add events for Boise.

### 7.3 Campgrounds

- Campgrounds are a map layer. They are `place` rows with the kind `campground` from the OpenStreetMap loader.
- The load box is each region polygon plus 60 miles (estimate). This is outdoor context for the two areas, not a different Idaho collection.
- The rebuild has no availability check and no availability alert.

### 7.4 News

- News is a feed, not a map layer.
- Source: Google News RSS, with the current parser. Four queries each day: two for each region.
- Keep each item for 90 days. A person can hide an item.
- The AI news scan with the Anthropic API does not move to the rebuild. It had an open monthly cost.
- Risk: automated reads of Google News RSS can conflict with its terms. The volume is 4 requests each day.

---

## 8. MCP server

### 8.1 Endpoint

- One endpoint: `https://app.scoutguide.net/mcp`. It runs inside the `app` container.
- Transport: Streamable HTTP in stateless mode. The server answers a GET request with HTTP 405.
- The URL must not redirect. A test with `curl -sI` must not show a 3xx status.
- Each tool call must end in less than 100 seconds. Cloudflare stops a silent response at 125 seconds.
- Each tool returns JSON as text. Gemini does not support `structuredContent`.
- The allowed host is `app.scoutguide.net`. Without this setting, the SDK answers each request with HTTP 421.

### 8.2 Authentication design

Decision: the Scout app is its own OAuth 2.1 authorization server. It uses the existing users.

Reason: zero added services and zero added accounts. Each external identity provider adds a second place where the two users exist.

| Route | Function |
|---|---|
| `POST /mcp` | The MCP endpoint. Without a valid token it returns 401 with `WWW-Authenticate: Bearer resource_metadata="https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp"`. |
| `GET /.well-known/oauth-protected-resource/mcp` and `GET /.well-known/oauth-protected-resource` | RFC 9728 metadata. `resource` is `https://app.scoutguide.net/mcp`. |
| `GET /.well-known/oauth-authorization-server` | RFC 8414 metadata at the host root. Google's OAuth guide says that Gemini reads this document first. |
| `GET /authorize` | The person's browser opens it. Scout login (password, then TOTP). Then a consent page. |
| `POST /token` | Form-encoded. Authorization code grant with PKCE S256, and refresh grant. |
| `POST /register` | Dynamic Client Registration. Claude and Gemini both use it. |

Rules:

1. PKCE with `S256` is mandatory.
2. `/register` accepts only these redirect URIs: `https://claude.ai/api/mcp/auth_callback`, and URIs that start with `https://oauth-redirect.googleusercontent.com/r/` or `/a/`. It refuses each other URI.
3. `/register` has a rate limit and a maximum of 20 clients.
4. If a request has the `resource` parameter, the value must be the MCP URL. The token row stores it.
5. An access token lives for 1 hour. A refresh token lives for 90 days. These values are a proposal.
6. Refresh tokens rotate for the Claude client. They do not rotate for a client with a Google redirect URI. Google recommends no rotation.
7. An expired or unknown refresh token returns the error `invalid_grant`.
8. The database stores only the SHA-256 hash of each code and each token. It stores a client secret as issued, because the SDK compares it.
9. Each OAuth response must arrive in less than 10 seconds.
10. Put the OAuth routes on the root application, not below the `/mcp` mount.
11. Do not put Cloudflare Access in front of `/mcp`, `/token`, `/register` or `/.well-known/*`.

Library: the official `mcp` SDK 2.x. The app writes the nine storage methods, the login page and the consent page. Estimate: 300 to 500 lines.
If the SDK token route does not pass the Claude check, replace that one route with app code (estimate: 100 lines).

### 8.3 Identity for each user

1. Each person adds the same URL to their own AI account.
2. In the OAuth flow, each person authenticates as their own Scout user, with TOTP.
3. Each token row holds the user, the client, the scopes and the expiry time.
4. Each tool call thus has a known user and a known role. The server enforces the role. It does not rely on the AI prompt.
5. Each written row gets `created_by`, `created_via = 'mcp'` and `client_name`.
6. Settings shows each AI connection with the last use. A person can revoke one connection.

| Person | AI app | Steps |
|---|---|---|
| Owner | Claude | Add a custom connector at claude.ai with "Register automatically". Authenticate as the admin user. The connector then shows in the Claude phone app. |
| Wife | Gemini | Open gemini.google.com in Safari on the iPhone. Go to Settings, Connected Apps, "Add a custom app". Enter the URL. Authenticate as the member user. Then type `@` in the Gemini iPhone app and select Scout. |

Conditions for a Gemini custom app, from the Google help page:

- Age 18 or more, and in the US.
- A personal Google Account.
- Keep Activity on.
- English.

First check, before the OAuth work: the wife confirms that "Custom apps" (or "Connectors", "+ Custom") shows in her account.
No-code fallback if the option is absent: she adds the same URL to a free Claude account. The Free plan permits one custom connector.

### 8.4 Tool list

Each tool has a `title`. Each read tool has `readOnlyHint: true`. Each tool name has 64 characters or fewer.

**Read tools (11)**

| Tool | Function |
|---|---|
| `get_overview` | Counts for each data type and region, the last refresh time of each source, and the budget state. The AI calls it first. |
| `describe_data` | The tables and columns of the `core` schema, with their comments. |
| `list_areas` | Areas with id, kind, region and bounding box. |
| `search_listings` | Filter by area, by point and radius, or by box. Filters: price, beds, baths, size, year, type, status, new in N days, price cut. Maximum 50 rows. |
| `get_listing` | One listing with its change history, its notes and the count of places near it. |
| `search_places` | Filter by kind, name text, area or point, mark and rating. Maximum 50 rows. |
| `search_events` | Filter by date range, category, area or point, and text. Maximum 50 rows. |
| `get_news` | News items by region, day range and text. |
| `compare_areas` | The metrics of two to four areas next to each other. This is the Boise and Utah comparison. |
| `list_notes` | Notes by target, author, mark or tag. |
| `query_data` | One read-only SQL statement on the `core` schema. It uses the role `scout_readonly`, a 5-second limit and a maximum of 500 rows. |

**Write tools (7)**

| Tool | Function | Annotation |
|---|---|---|
| `add_note` | Add a note, a rating or a mark to a place, listing, event or area. | `destructiveHint: false` |
| `add_place` | Add a place with a name, a kind and an address or coordinates. It first returns a possible duplicate in 100 m. | `destructiveHint: false` |
| `add_event` | Add an event with a title, a start time and a venue or address. | `destructiveHint: false` |
| `save_search` | Save a listing filter with an alert switch. | `destructiveHint: false` |
| `update_record` | Change permitted fields of one place, event, listing or note. It locks the changed fields. | `destructiveHint: true` |
| `hide_record` | Hide one row. It deletes nothing. | `destructiveHint: true` |
| `request_refresh` | Ask the worker to run one schedule of a free source now. It returns a run id. | `destructiveHint: false`, `openWorldHint: true` |

The total is 18 tools. The current server has 34 tools, and most are administration tools.

These tools do not exist, on purpose:

- SQL write, file write and settings write.
- Secret read or write.
- User administration.
- n8n control and scraper authoring.
- A request to a free URL.
- Mail send.

### 8.5 Safety limits for write tools

1. **Typed input.** Each tool has a fixed schema. `update_record` accepts only a field allow-list for each table.
2. **No delete.** `hide_record` is reversible. Each change is in `ops.audit_log` with the values before and after.
3. **Rate limit.** A maximum of 30 writes each hour and 200 each day for each user. These values are a proposal.
4. **Size limits.** A note has a maximum of 4,000 characters. A name has a maximum of 200 characters.
5. **Coordinates.** A new point must be in the continental United States.
6. **URLs.** A URL field accepts only `http` and `https`. The server stores it as text and never requests it.
7. **Paid sources.** `request_refresh` refuses the RentCast source. Only the admin starts a listing refresh, on the Jobs page.
8. **Review mark.** A place or event from the AI is `unreviewed` until a person accepts it.
9. **Role check on the server.** A member can use each write tool except `request_refresh`.
10. **No dependence on the prompt.** A user can set "Always allow" in Claude. The server limits are the control.
11. **Hostile text.** Listing remarks, event text, news and alert mail are data. Tool results return them in named fields. No tool takes a free URL or free SQL write, so hostile text has few targets.
12. **Small results.** Each result has a maximum of 50 rows and about 20,000 characters.

### 8.6 Cloudflare settings for MCP

1. Check Bot Fight Mode on the `scoutguide.net` zone. A WAF rule cannot skip it on the Free plan.
2. If it is on, disable it, or add IP Access rules (Allow) for the Anthropic ranges `160.79.104.0/21` and `153.61.208.0/20` and for the Google ranges.
3. Set "AI Crawler and Agent access policies" to permit agents.
4. Add one rate limit rule for `/authorize`, `/token` and `/register`.

### 8.7 Tests

1. Run the MCP Inspector against the public URL.
2. Run the seven checks in Anthropic's diagnostic checklist.
3. Add the connector in Claude. Call one read tool and one write tool. Repeat in the Claude phone app.
4. Add the custom app in Gemini. Call the same two tools. Repeat in the Gemini iPhone app.
5. Read `ops.audit_log`. Each write must show the correct user and client.

---

## 9. UI

### 9.1 Frontend stack

| Part | Decision | Reason |
|---|---|---|
| Framework | SvelteKit in single-page mode (`adapter-static`), Vite, TypeScript | Components escape text automatically. The current file has 161 global functions and 137 `innerHTML` assignments. |
| Map | MapLibre GL JS 6 | Vector tiles, native clusters, a native heat layer. No fee. |
| Basemap | OpenFreeMap public tiles | 0 USD, no key, no account. |
| Basemap fallback | One Protomaps PMTiles file for the two regions (78 MB and 34 MB, measured). Keep it on disk from the start. | OpenFreeMap gives no SLA and can stop without notice. |
| Point layers | One compressed GeoJSON file for each layer and region, with an `ETag` | 11,000 listings and about 8,000 places are small for MapLibre clusters (estimate). |
| Data grid | Tabulator 6, with server-side pages | Inline edit, sort and filter in the free MIT version. |
| Hosting | The `app` container serves the static build | No added container. |
| Libraries | All files come from the app origin. No unpkg and no Google Fonts. | A strict Content-Security-Policy is then possible. |

### 9.2 Map-first layout

The map is the start view and fills the screen. The app has five destinations in place of 17 tabs.

| Destination | Content | Replaces |
|---|---|---|
| **Map** | All data types as layers. Result list. Detail panel. Drive mode. | Dashboard, Map, Listings, Campgrounds, Events, Locations, Window Shop |
| **Feed** | News, and changes in the data | News, notifications |
| **Compare** | Boise areas and Utah areas next to each other | Dashboard trends, Neighborhoods |
| **Data** | Raw data explorer, Jobs page, Review list | Queue, dynamic pages |
| **Settings** | Account, AI connections, notifications, areas, users | Settings, Profile, admin tabs |

- On a phone: a bottom bar with five icons. Results show in a bottom sheet over the map.
- On a desktop: a thin side bar. Results show in a side panel.
- Each record has a URL, for example `/map/listing/123`. A push message opens that URL.
- Phone-first CSS with one set of breakpoints and safe-area rules.

Map details:

1. **Region switch:** Utah, Boise. The switch moves the map and sets the default area filter.
2. **Layer chips:** Homes, Events, Food and drink, Shopping, Entertainment, Campgrounds, My notes, Context.
3. **Filter sheet** for each active layer. The values stay when the user changes layers.
4. **Zoom rules:** clusters at low zoom, pins at high zoom, price labels at street zoom.
5. **Result list:** sorted by distance from the map center, with a count.
6. **Detail panel:** one layout for all types. Facts, change history, notes, and links.
7. **Listing links:** "Open in Zillow", "Open in Redfin", "Street View", "Navigate". The app builds each link from the address.
8. **Add here:** a long press adds a note or a place at that point.
9. **Area outlines:** city limits show as thin lines. The Context chip adds transit and hazard overlays in phase 6.

### 9.3 Raw data explorer

Decision: build it into the app. It reads the Postgres catalog. It needs no code for each table.

Read path:

1. Show the tables of the schemas `core`, `jobs` and `ops`. The role `scout_data` has no right on `auth`.
2. One grid for each table: pages of 100 rows, sort, a filter for each column type, text search.
3. A foreign key is a link to the parent row.
4. A JSONB value shows as a tree. A geometry shows as latitude, longitude and a point on a small map.
5. "Show this table on the map" is available for each table with a geometry column.
6. Export as CSV and GeoJSON.
7. A SQL box runs one read-only statement with the role `scout_readonly`.

Write path:

1. The admin can edit. The member can read. The member adds data with the usual forms.
2. Edits are possible only on a table with a primary key.
3. The code builds each statement from catalog names and bound parameters.
4. Each column type has its own input. A check constraint gives a selection list.
5. The app checks that the row did not change after the user opened it.
6. Each change goes to `ops.audit_log`. A row history panel offers an undo.
7. An edit of a loader row adds the field to `locked_fields`.
8. "Hide" replaces "delete" on content tables.

The explorer and the MCP row tools use the same service functions.
Estimate of the work: 400 to 600 lines of backend code and 600 to 900 lines of UI code.

The **Jobs page** is part of Data. It shows each source with its switch, budget use and last result. It shows each schedule with "Run now". It has one "Pause all" switch.

### 9.4 News feed

- One list, newest first. Filter chips: News, Homes, Events, Notes, System.
- **News:** cards with title, publisher, time and summary. A tap opens the publisher's page.
- **Homes:** new listings and price cuts that match a saved search.
- **Events:** new events for the next 14 days.
- **Notes:** new notes and rows that the other person or an AI added. Unreviewed AI rows have an "Accept" button.
- **System:** a failed job, a budget at 80 percent, an old backup.

### 9.5 View that compares Boise with the Utah area

Layout: the user selects two to four areas. The default pair is Southeast Boise and Salt Lake City.

| Part | Content | Data |
|---|---|---|
| Area cards | Counts: active listings, new in 30 days, share with a price cut. Medians: list price, price for each square foot, days on market, size, year built. | The app's own listing table, for each area polygon |
| Same budget | The user gives a price range and a bedroom count. Each area shows the count and sample listings. | The listing table |
| Trend chart | One measure for the selected areas over time. One source in one chart. | `core.area_metric` |
| Daily life | Count of restaurants, coffee shops, breweries, shops and venues for each area. Events in the next 30 days. | `core.place`, `core.event` |
| Map link | "Show on map" colors the area polygons by one measure with a fixed scale for both regions. | `core.area` |

Data sources for the trend chart:

1. **Own statistics.** A SQL job writes one row for each area and measure each night. The history starts on the first day of collection.
2. **Realtor.com research files** for ZIP codes and counties, each month (9 MB in total). They give list price, active count, days on market and price cuts.
3. **Zillow home value index** for ZIP codes, each month. It gives long history. The UI shows the Zillow attribution.

Not in the first release:

- **Redfin Data Center files.** The research report recommends them as the primary source. They are four files with 6.4 GB in total, and Redfin states no licence for them. Loss: sale price for each square foot and months of supply.
- Air quality, climate, taxes, schools and commute measures. Each one is a later loader into `core.area_metric`.
- A split map with two panels. The region switch and the fixed color scale serve the first release.

Utah side note: the Utah area is in three metro areas in the market files. Use cities, ZIP codes and counties. Do not use one metro number.

---

## 10. Mobile

### 10.1 Decision

| Step | iPhone | Android |
|---|---|---|
| Phase 1 | Installed web app (PWA) from Safari | Installed web app (PWA) from Chrome |
| Phase 7 | Drive mode in the PWA | Drive mode in the PWA, and a native car app for Android Auto from Google Play internal testing |
| Phase 8 | The same web app in a Capacitor 8 shell from TestFlight | No change |

Reasons:

1. One web code base serves the desktop and both phones. A UI change needs no app release.
2. The PWA gives the wife a usable iPhone app in phase 1, with no fee and no Xcode.
3. The owner said that an iPhone app is necessary and accepted the Apple fee. The shell is thus in the plan.
4. The shell loads the web app from `app.scoutguide.net`. It contains almost no native code.
5. A car screen needs native code. A small car app is less work than a full native Android app.

### 10.2 iPhone design

**Step 1: PWA (phase 1)**

- Install: Safari, Share, "Add to Home Screen". The app shows this instruction one time.
- The PWA gives the map, all data views and the position while the app is visible.
- The PWA gives Web Push on iOS 16.4 or later, and a screen that stays on with iOS 18.4 or later.
- The PWA does not give a position in the background and does not give a car screen function.
- The app calls `navigator.storage.persist()` after the install.
- First-week test on the real iPhone: the MapLibre map with all listings, a return from the background, and a loss of the WebGL context.

**Step 2: Capacitor shell through TestFlight (phase 8)**

- Capacitor 8 with `server.url = https://app.scoutguide.net` and a local error page.
- Honest note: Capacitor documents `server.url` as not intended for production. For a private app with one maintainer, the fast UI update is worth more.
- Native parts: APNs push and a keep-awake function. Web Push does not work in a `WKWebView`.
- The login cookie works in the shell, because the shell loads the same origin. No second session design is necessary.
- Distribution: TestFlight internal testing. The wife is an App Store Connect user. No device registration is necessary.
- Cost: Apple Developer Program, 99 USD each year.
- **Recurring task:** each TestFlight build stops after 90 days. Send a new build 4 times each year with one script. Add a calendar reminder at day 60.
- If a build expires, the PWA at the same address still works.
- Tools: Xcode 26 or later on the owner's Mac. The Mac has no Xcode now.

The owner can stop after step 1. The system then has no Apple fee and no 90-day task. The losses are the TestFlight install and APNs push.

**CarPlay:** not in the plan. No CarPlay category fits a listing browser (research assessment). A later option is a Live Activity, which iOS 26 shows on the CarPlay screen.

### 10.3 Android design

- The phone app is the installed PWA. Chrome supports install, Web Push, position and wake lock.
- The current WebView APK goes away. Remove it from each phone, because it tries to connect to the old hosts each minute.
- No APK comes from the server. Google plans developer verification for sideloaded apps in 2027. This design does not need it.
- The only native Android code is the car app in section 10.6.

### 10.4 Notifications (the replacement for ntfy)

| Channel | Phase | What the server needs |
|---|---|---|
| Inbox in the app (`ops.notification`) | 1 | Nothing. The UI reads new rows when it is visible. |
| Web Push to the PWA on both phones | 5 | One VAPID key pair. No vendor account. |
| Alert mail to the two mailboxes | 5 | SMTP submission at the mailbox provider. |
| APNs to the iPhone shell | 8 | One `.p8` key from the Apple Developer account. |

- One function `notify(user, title, body, link)` writes the inbox row. The worker sends the push and the mail.
- No FCM and no Firebase project, because Android uses Web Push.
- No WebSocket. The old stream had no authentication.
- Events that cause a notification: a new listing for a saved search, a price cut on a favorite, and a system alert for the admin.
- On iOS, the permission request must come from a tap. Settings has an "Enable notifications" button.

### 10.5 "Drive with me"

The function stays. Its name in the UI is Drive. The base is the current Window Shop design.

1. The user taps Drive on the map. The app asks for the position and starts `watchPosition`.
2. The screen stays on (Screen Wake Lock API).
3. The map follows the position at street zoom.
4. After each 150 m of movement, the app calls `GET /api/near` one time. This replaces one search for each map move.
5. The API returns the 6 nearest listings that pass the current filters, nearest first.
6. Large cards show price, beds, baths, size, distance and direction. The cards change only when the set changes.
7. A tap opens the detail card with "Navigate" and "Open in Zillow".
8. Optional setting: the app speaks a short text for a new nearby listing. The car speakers play it through Bluetooth.
9. A second switch adds events, campgrounds and places to the nearest list.
10. The Stop button ends the GPS watch and releases the wake lock.

Rules:

- A passenger operates the phone, or the phone is on a mount. The driver does not touch it.
- The owner must read the Utah and Idaho phone-use statutes before the first drive. The research could not read the statute text.
- Drive mode needs a mobile data connection. It shows the last result when the connection is weak.
- Loss against the old version: no photo swiper, because the listing source has no photos.

### 10.6 Android Auto

Decision: build a small native car app with the official Car App Library. Distribute it through Google Play internal testing.

Reason: this is the only method in the research that uses documented functions for a real car. It needs no root and no unofficial installer.

| Item | Design |
|---|---|
| App | One Kotlin app, for example `net.scoutguide.car`. Car App Library 1.7.0. Category POI. Target API level 36. |
| Screens | Nearby (`PlaceListMapTemplate`, a maximum of 6 rows), Layers (`ListTemplate`), Detail (`PaneTemplate`, a maximum of 4 rows) |
| Map | Android Auto draws its own map with one marker for each listing. Scout uses no tiles in the car. |
| Data | `GET /api/near`, the same call as Drive mode. One call after each 150 m to 300 m (estimate). |
| Login | An API token with the scope `near:read`. Settings shows it as a QR code. The car app stores it in encrypted storage. |
| Navigate | The app sends a `geo:` intent. Google Maps starts the route. |
| Alerts | A car notification for a new listing that matches the filters. A maximum of one each 60 seconds (estimate). |
| Distribution | Google Play internal testing. The owner's Google account is the tester. Never promote the build past the internal track. |
| Cost | 25 USD one time for the Google Play developer account |

Conditions from the research check:

1. Test on the Desktop Head Unit first, then in the car.
2. Test `ConstraintManager.isAppDrivenRefreshEnabled()`. If it returns false, the list changes only after a tap on the refresh button or after a notification.
3. A real car shows a Car App Library app only if it comes from Google Play. The "Unknown sources" option does not apply.
4. **Recurring task:** verify the contact email and phone number in Play Console. Open Play Console and send a build one time or more each 180 days. Google can close an inactive account.
5. The car screen shows no photos and no web page. The templates do not permit them.

Estimate of the work: 3 to 5 days.

### 10.7 The third-party method that the owner remembers

- The probable match is a screen-mirror app such as Screen2Auto, installed through the unofficial store AAAD. The AAAD guide tells the user to uninstall the Android Auto updates and to install an older Android Auto APK. Confidence: medium.
- A second possible match is Fermata Auto, installed with KingInstaller.
- Status in 2026: these methods work on some phones and fail on others. Android Auto updates stopped them in June, August and October 2026. Google prohibits them.
- **Decision: do not make the product depend on a mirror method.** Each Android Auto update can stop it, and the maintenance work has no end. That is the largest operations load in this topic.
- Free experiment for the owner, with no code: install Fermata Auto, and open `https://app.scoutguide.net` in its browser in a parked car. Examine the position and the touch input. Use the result only as information.

---

## 11. Email

### 11.1 Decision: full mailboxes on the custom domain

Use **Purelymail** with one account for `scoutguide.net` and four mailboxes. Cloudflare stays the DNS host.

| Mailbox | User | Access |
|---|---|---|
| Owner's address (name not decided) | Owner | Phone mail app with IMAP and SMTP. Web mail. |
| Wife's address (name not decided) | Wife | iPhone Mail app with IMAP and SMTP. Web mail. |
| `alerts@scoutguide.net` | The app only | The worker reads it with IMAP. Listing portals send to it. |
| `scout@scoutguide.net` | The app only | The worker sends alert mail with SMTP submission. |

- Cost: 10 USD each year for the account, which is about 0.83 USD each month. The price does not depend on the number of mailboxes.
- Phone settings: IMAP `imap.purelymail.com` port 993, SMTP `smtp.purelymail.com` port 465.
- Enable two-factor authentication on each personal mailbox. Use an app password in each mail app.

Reasons:

1. It gives real mailboxes that work in each phone mail app. This is the owner decision.
2. One vendor serves the personal mail, the alert mail and the alert ingest.
3. It adds no container. It removes the Worker, the D1 store, Resend and the direct SMTP path.
4. The app holds no credential for a personal mailbox.
5. It is the smallest price that the research found.

Known weak points:

- Purelymail is a small company with a recent owner change and six status notices in 12 months.
- The iPhone Mail app shows new mail after a fetch delay. A generic IMAP account has no instant push.
- The research could not verify the Purelymail send limit at the vendor site.

Controls:

- Test delivery to Gmail and from Gmail for two weeks before the couple moves important accounts.
- Keep the old addresses as the recovery addresses until the new mailboxes prove reliable.
- Record the DNS records in `docs/dns.md`. A provider change is then an MX change and an IMAP copy.

Fallback: Fastmail Duo at 8 USD each month with yearly payment. **FLAG:** this is not near zero.
Select it if the addresses become the primary addresses for a bank, a lender or a title company, or if instant push is necessary.

Not selected:

| Option | Reason |
|---|---|
| Mail server at home | It needs an open port 25, a clean static address and reverse DNS. It adds a container. It puts the home IP address at risk. |
| Cloudflare Email Routing with Gmail | It is a forwarder, not a mailbox. Google says that Gmail stops "Send as" for third-party addresses in January 2027. The effect on a custom domain is not clear. |
| Google Workspace or Microsoft 365 | 14 USD each month for two users. Not near zero. |
| Proton | No IMAP on a phone. The app cannot read a mailbox. |

### 11.2 Mail path of the app for alerts (app to persons)

```
worker -> SMTP 465 as scout@scoutguide.net (Purelymail) -> the two personal mailboxes
```

1. The worker sends with authenticated SMTP submission. The app password is in `.env`.
2. The server never connects to a recipient mail server on port 25. The code for direct delivery with DKIM does not move to the rebuild.
3. Each message gets a row in `ops.mail_log`: recipient, subject, status, provider reply and time.
4. A temporary failure gets 3 new tries with a delay. No second send path exists.
5. Mail types: one daily digest for saved searches, an immediate mail for a favorite, a weekly status mail for the admin, and system alerts.
6. Volume: fewer than 20 messages each day (estimate).

### 11.3 Mail path for listing alert emails (portals to app)

```
Zillow, Redfin, Realtor.com -> alerts@scoutguide.net (Purelymail) -> worker IMAP poll -> Postgres
```

1. The owner makes saved searches at the portals in his own browser. He sets `alerts@scoutguide.net` as the address.
2. The worker polls the mailbox each 15 minutes with IMAP.
3. The worker stores each raw message in `core.raw_record` before the parse step. `Message-ID` is the duplicate key.
4. One small parser for each sender reads the address, the price and the alert type.
5. A parse failure is a row with the status `parse_error`. It is not a lost message.
6. The worker matches the address to a listing with `address_key`.
7. A match writes a signal: a price cut, an open-house time or "new at the portal". The Feed shows it.
8. No match shows as a signal with the address text. The app makes no listing row from a mail.
9. **The server never opens a link or an image from the mail.** The links are tracking links to the portals.
10. The worker moves a processed message to a `Processed` folder and deletes it after 30 days.

This path is a free supplement. It is in phase 5 and it is optional. A portal can change its mail layout, and then one parser needs a correction.

### 11.4 DNS records for `scoutguide.net`

| Type | Name | Value |
|---|---|---|
| MX | `@` | `mailserver.purelymail.com`, priority 50. The only MX record. |
| TXT | `@` | `v=spf1 include:_spf.purelymail.com ~all` |
| TXT | `@` | The ownership value from the Purelymail portal |
| CNAME | `purelymail1._domainkey` | `key1.dkimroot.purelymail.com` (DNS only) |
| CNAME | `purelymail2._domainkey` | `key2.dkimroot.purelymail.com` (DNS only) |
| CNAME | `purelymail3._domainkey` | `key3.dkimroot.purelymail.com` (DNS only) |
| CNAME | `_dmarc` | `dmarcroot.purelymail.com` (DNS only) |

One name can have only one MX set. Disable Cloudflare Email Routing on the domain first, because Cloudflare locks its records.

Remove each of these records if it exists:

- The three `route*.mx.cloudflare.net` MX records and the Cloudflare SPF text.
- `cf2024-1._domainkey` and `scout._domainkey`.
- The Resend records.
- Each home IP address in an SPF record.

### 11.5 Change sequence

1. Record the live DNS records for `scoutguide.net` and `iamjason.net`. Record which domain has Email Routing.
2. Export the D1 messages to one JSON file in the archive.
3. Create the Purelymail account, the domain and the four mailboxes.
4. Add the ownership record and the three DKIM records. These do not change the mail flow.
5. At a quiet time, disable Email Routing. Add the Purelymail MX record immediately. Replace the SPF record. Add the DMARC record.
6. Send test mail in the two directions for each mailbox.
7. Add each personal mailbox to the phone mail app.
8. Remove the Worker, its route and its secret. The Worker still runs at Cloudflare now.
9. Delete the D1 database after the export is correct.

### 11.6 Mail and the AI

No MCP tool reads or sends mail. Personal mail has password-reset links, and mail text is untrusted input for an AI.
The mail client in the app does not move to the rebuild. The phone mail apps replace it.

---

## 12. Security and backups

### 12.1 Security rules

| Topic | Rule |
|---|---|
| Login gate | Always on. The `SCOUT_AUTH_REQUIRED` switch does not exist. A test lists each route and checks for 401 without a session. |
| Public routes | Only these: `/health`, the login page, the static UI files, the OAuth metadata, `/authorize`, `/token`, `/register`. |
| Sessions | A random session id. The database stores its hash in `auth.session`. The cookie is `HttpOnly`, `Secure`, `SameSite=Lax` and bound to the one host. 30 days. A person can revoke a session. |
| Login limit | 5 failures in 15 minutes stop the account and the client address for 15 minutes. |
| Second factor | TOTP is mandatory for each user, because an OAuth approval gives an AI write access. Add 10 recovery codes. A disable needs the password and a code. |
| Roles | Two fixed roles: `admin` and `member`. Six permissions in code. No role editor. |
| API tokens | Only for the car app. Scope `near:read`. Expiry after 1 year. |
| AI access | OAuth tokens only, bound to one user. The old `mcp` scope with full administrator rights does not exist. |
| Database | Five roles (section 3.1). The app does not use a superuser. The explorer and the AI cannot read `auth`. |
| Secrets | One `.env` file on the server with file mode 600. One copy in the owner's password manager. No secret in git. No default value in a tracked file. |
| HTTP | A strict Content-Security-Policy. No CORS. Each write request needs a custom header. No frame embedding. |
| Request forgery to the home network | No route and no tool requests a URL from a caller. The webhook proxy, the custom scrapers, `/fetch_extract`, the CAPTCHA proxy and noVNC do not exist. |
| Network | No host port. `db` has no internet path. The router has no port forward. |
| Image | A non-root user, an init process, a health check and a pinned base image. |
| Client address | The app reads it from the Cloudflare header. Only `cloudflared` on localhost can reach the web server. |
| Audit | Each write by a person or an AI is in `ops.audit_log`. |

Old credentials to revoke or delete:

1. The Cloudflare API token that served D1 and Caddy.
2. The Resend key and the Anthropic API key, if nothing else uses them.
3. The DKIM private key and the `scout._domainkey` record.
4. The two old API tokens. They do not move.
5. The CAPTCHA path token is in the git history. Its function does not exist in the rebuild, so the value never becomes valid again.
6. Make a new tunnel token if the old value was in a tracked file.

### 12.2 Backups

1. A worker job runs each night. It calls `pg_dump -Fc` for the `scout_v2` database. The image contains the PostgreSQL 16 client.
2. The job writes the file to `/backups`, which is the array share `/mnt/user/backups/scout/`.
3. The job verifies the file with `pg_restore --list`.
4. The job encrypts the file with a key from `.env`. It sends the encrypted file to a Cloudflare R2 bucket through the S3 API.
5. The job keeps 7 daily, 4 weekly and 6 monthly files in each place.
6. The job writes one row to `ops.backup_log`.
7. The `app` container shows a warning when the newest row is older than 36 hours.
8. One time each quarter, restore the newest file into an empty database and compare the row counts. `docs/restore.md` gives the commands.

Facts and estimates:

- A file copy of a running PostgreSQL data folder is not a usable backup. `pg_dump` output is consistent.
- R2 has 10 GB of free storage and free egress. Estimate: 17 files use less than 1 GB.
- Not verified: R2 can require a payment card on the account.
- Worst-case loss: the changes of one day. The worker can load most rows again from the sources. Notes and AI entries are the data that only the backup holds.
- The `.env` file is not in the dump. The password manager holds it.

The research report recommends a host script with an Unraid plugin. This proposal uses a worker job.
Reason: one deploy unit and one status page. Control for a worker defect: the warning comes from the `app` container, not from the worker.

### 12.3 Recurring work for the one maintainer

| Task | Interval | Time (estimate) |
|---|---|---|
| Read the weekly status mail: failed runs, RentCast requests and cost, contacted hosts, backup age | Weekly | 2 minutes |
| Merge one grouped dependency update and deploy with one command | Monthly | 30 minutes |
| Restore test | Each quarter | 20 minutes |
| New TestFlight build (from phase 8) | Each 80 days | 20 to 30 minutes |
| Open Play Console and send a car app build (from phase 7) | Each 150 days | 15 minutes |
| Renew Purelymail and the Apple membership | Yearly | 5 minutes |

CI runs these steps on each push:

1. Lint and unit tests.
2. Image build.
3. All migrations on an empty PostGIS database.
4. A secret scan.
5. The egress test and the "no browser" check.

---

## 13. Build phases

Each work estimate is for one person with an AI coding agent. Each one is an estimate.

### Phase 0: protect and record (no new code, about half a day)

Work:

1. Do steps 1 to 6 of section 4.3: stop state, rename the old compose file, dump, verify, copy, n8n workflow count.
2. Confirm that Unraid does not start the old stack at boot.
3. Record the Cloudflare state in `docs/dns.md`: tunnel host rules, DNS records of both domains, Email Routing rules, Worker routes, the D1 database.
4. Remove each router port forward for 8443, 5678 and 8080.
5. Check the home address reputation (section 6.6).
6. The wife checks for "Custom apps" in Gemini (section 8.3).
7. Get a free RentCast key and a free Ticketmaster key. Write to the Utah Cultural Alliance. Send the license question to UtahRealEstate.com.
8. Remove the old APK from each phone.

Acceptance checks:

- `pg_restore --list` reads the dump. The file is on two devices.
- `docker ps` shows only the old `postgres` container.
- The n8n workflow count is in the notes.
- `docs/dns.md` lists each record.
- The router has no forward for the three ports.

### Phase 1: online again with the map and listings (about 8 to 12 days)

Goal: a usable app at `https://app.scoutguide.net` with no scrape traffic from the home IP address.

Work:

1. New repository layout, one Dockerfile, the compose file with three containers.
2. Migrations for the schemas, roles and tables of section 3. Move the two users.
3. Login with sessions and TOTP. The gate is always on.
4. Area seed file: Utah cities and counties from the UGRC layer, Ada County cities from Census files, and the City of Boise neighborhood polygons.
5. The egress module, the deny list and the request ledger.
6. The worker loop, the Jobs page and the RentCast adapter.
7. The free RentCast test refresh (section 5.3). Then the owner enables the schedule.
8. The UI: the Map destination with the Homes layer, filters, result list, detail panel and region switch.
9. The Data destination with the explorer in read mode.
10. PWA files: manifest, icons, service worker. The inbox.
11. The backup job and CI.

Acceptance checks:

1. The server runs exactly three Scout containers: `db`, `app`, `worker`. No Caddy, n8n, ntfy, scraper or separate tunnel container runs.
2. A phone on mobile data opens the login page at the public address.
3. An automated test calls each API route without a session. Each answer is 401.
4. The map shows active listings in the Utah area and in Ada County. The county counts pass the test of section 5.3.
5. The six parts of the egress test in section 6.5 pass. Part 4 runs after 7 days.
6. With the monthly cap set to 1, a refresh ends with `skipped_budget` after one request.
7. A restart of the worker during a run gives the status `interrupted`. The next run completes with no duplicate listing.
8. The explorer shows no table of the `auth` schema.
9. A backup file exists on the array and in R2. A restore into a scratch database gives the same row counts.
10. Both phones install the web app from the browser.
11. For 14 days after the start, the owner sees no new restriction at Amazon or other sites.

### Phase 2: mailboxes (no app code, about half a day, can run with phase 1)

Work: section 11.5.

Acceptance checks:

1. A message from Gmail arrives in each personal mailbox. A message to Gmail arrives in the inbox, and its header shows a pass for SPF, DKIM and DMARC.
2. Each phone mail app sends and receives.
3. The domain has one MX record. Email Routing is off. The Worker and the old web inbox do not answer.
4. The D1 export file is in the archive.
5. The two-week delivery test has no lost message.

### Phase 3: MCP server with OAuth (about 4 to 6 days)

Work:

1. The OAuth routes, the login page and the consent page.
2. The MCP mount and the Cloudflare settings.
3. Seven read tools: `get_overview`, `describe_data`, `list_areas`, `search_listings`, `get_listing`, `list_notes`, `query_data`.
4. One write tool: `add_note`. The audit log.
5. The AI connections list in Settings.

Acceptance checks:

1. The MCP Inspector passes against the public URL.
2. `curl -sI https://app.scoutguide.net/mcp` shows no 3xx status. A POST without a token returns 401 with the `WWW-Authenticate` header.
3. The owner asks in the Claude phone app for the count of active listings below a price in Lehi. The number equals the UI count.
4. The wife does the same in the Gemini iPhone app, or in the fallback of section 8.3. She adds a note. The UI shows the note with her name and the client name.
5. `query_data` cannot read `auth.user`. It stops a 10-second statement at 5 seconds.
6. `/register` refuses a redirect URI that is not in the allow-list.
7. A revoked AI connection gets 401 on the next call.

### Phase 4: places, events, campgrounds and news (about 6 to 8 days)

Work:

1. The OpenStreetMap loader, the two event jobs, the geocode cache and the news job.
2. The layer chips and the Feed destination.
3. Three read tools: `search_places`, `search_events`, `get_news`. The remaining six write tools.
4. The edit mode of the explorer and the Review list.

Acceptance checks:

1. Each layer chip shows data in both regions.
2. The food and drink count for Salt Lake County is 90 percent or more of the measured 2,684.
3. The Utah event count in the area is in a range of 25 percent around the research estimate of 861. Boise shows Ticketmaster events.
4. In a sample of 10 arena events that are in both sources, the map shows one pin for each event.
5. The AI adds a winery with `add_place`. The row is `unreviewed`. The admin accepts it. The next OpenStreetMap run does not change it.
6. The admin edits a place name in the explorer. The edit stays after the next run. The undo restores the old value.
7. A hidden row stays hidden after a refresh.
8. The Feed shows news for both regions. The map has no news layer.
9. The request ledger shows only the hosts of section 6.3.

### Phase 5: alerts and mail paths (about 4 to 6 days)

Work: saved searches, Web Push, the alert mail sender with its log, the IMAP reader for `alerts@`, the first parsers.

Acceptance checks:

1. A test listing that matches a saved search causes an inbox row, a push on both phones and a mail in both mailboxes. All three arrive in less than 20 minutes.
2. `ops.mail_log` has one row with the provider reply for each message.
3. With a wrong SMTP password, the send fails, the log shows it, and the UI shows a system alert. No second path sends the mail.
4. A portal alert mail becomes a raw row in less than 15 minutes and then a signal in the Feed.
5. A damaged test mail gives a row with `parse_error`.
6. The request ledger shows no portal host.

### Phase 6: compare view and context layers (about 4 to 6 days)

Work: the nightly statistics job, the two market file loaders, the Compare destination, `compare_areas`, one generic importer for map services, the Context chip.

Acceptance checks:

1. Compare shows the default pair with each card value. One manual SQL check for one area gives the same values.
2. The trend chart shows the Zillow index for one Boise ZIP code and one Utah ZIP code, with the attribution.
3. `compare_areas` returns the same numbers as the UI.
4. The Context chip shows rail lines and stations for Utah, and flood zones for both regions.
5. Each layer row names its source and its import date.

### Phase 7: drive mode and Android Auto (about 5 to 8 days)

Work: Drive mode in the web app, `GET /api/near` with filters, the car token, the Kotlin car app, the Play Console account and the internal track.

Acceptance checks:

1. On a 20-minute drive with a passenger, each phone keeps the screen on and updates the list.
2. The server log shows no more than one `/api/near` call for each 150 m.
3. Stop ends the position use. The phone shows no location indicator.
4. The Desktop Head Unit shows the Nearby list with markers. The car shows the app from the internal track.
5. "Navigate" starts a Google Maps route in the car.
6. The result of `isAppDrivenRefreshEnabled()` is in the notes. The refresh button works if the result is false.
7. A car token gets 403 on each route other than `/api/near`.

### Phase 8: iPhone shell through TestFlight (about 2 to 3 days)

Work: Apple Developer Program, Xcode, the Capacitor project, APNs, the TestFlight group, the build script, the reminder.

Acceptance checks:

1. The wife installs the app from TestFlight. The login stays after a restart of the app.
2. The map and Drive mode work in the shell.
3. A push arrives on the locked iPhone.
4. In airplane mode, the shell shows the local error page.
5. A UI change on the server shows in the shell with no new build.
6. One script makes and sends a build. The calendar has the day-60 reminder.

### Phase 9: retire the old system (about half a day, 30 days after phase 1)

Work:

1. Drop the old database. Keep the dump.
2. Archive and remove the old appdata folders of n8n, Caddy, ntfy and the scraper. Delete the old images.
3. Remove the old DNS records and the old host names. Revoke the old credentials (section 12.1).
4. Move `PROGRESS.md` and the build specification to `docs/archive/` with the note "replaced". Write a new README.
5. Remove the old code folders from the main branch.

Acceptance checks:

1. The server has exactly three Scout containers and one Scout data folder.
2. A restore test of the old dump into a scratch database works.
3. CI builds the database from an empty state.
4. No DNS record points to a removed service.
5. The README describes the new system.

---

## 14. Monthly cost

| Item | Each month | Each year | Note |
|---|---|---|---|
| RentCast API (listings for Utah and Boise) | About 34 USD (estimate). Cap: 40 USD. | About 408 USD | The first test is free. |
| Purelymail (four mailboxes on `scoutguide.net`) | About 0.83 USD | 10 USD | |
| Apple Developer Program | 8.25 USD | 99 USD | From phase 8. Not necessary if the owner stops at the PWA. |
| Google Play developer account | 0 USD | 25 USD one time | For the Android Auto car app |
| **Map tiles** (OpenFreeMap) | **0 USD** | 0 USD | No key and no account |
| Cloudflare Tunnel and DNS | 0 USD | 0 USD | Available on all plans |
| Cloudflare R2 for backups | 0 USD (estimate) | 0 USD | About 1 GB of the free 10 GB. A payment card can be necessary (not verified). |
| OpenStreetMap, Ticketmaster, NowPlayingUtah, Google News RSS, Census geocoder, Photon | 0 USD | 0 USD | |
| Realtor.com and Zillow research files | 0 USD | 0 USD | |
| Web Push, APNs, MCP with the app's own OAuth | 0 USD | 0 USD | |
| Claude and Gemini plans | Not counted | Not counted | The couple already has them. A free Claude account permits one custom connector. |
| Domain `scoutguide.net` | Not counted | Not counted | The owner already pays for it. |
| **Total, phases 1 to 7** | **About 35 USD** | About 418 USD | Plus 25 USD one time |
| **Total, from phase 8** | **About 43 USD** | About 517 USD | |

Check against the owner's limits:

- Listing data: about 34 USD, which is less than 50 USD.
- Apple Developer Program: 99 USD each year, which the owner accepted.
- All other recurring cost: about 0.83 USD each month.

**Do map tiles cost money? No.** The phones load tiles from the free OpenFreeMap service. The fallback is one file on the server or in R2, also at 0 USD.

**Does email cost money? Yes, about 10 USD each year.** Full mailboxes on a custom domain need a mailbox provider. The research found no free option with IMAP. The app's alert mail adds no cost.

Options that cost more than the budget and that this proposal does not select:

| Option | Cost each month |
|---|---|
| RentCast Foundation plan (daily full refresh) | 74 USD |
| HasData Startup with monthly payment | 59 USD |
| Intermountain MLS feed for Boise | 100 USD |
| Yelp Places API | 229 USD |
| GreatSchools API | 52.50 or 97.50 USD |
| Repliers | 199 USD or more |

---

## 15. Risks and unknowns

### 15.1 Risks

| # | Risk | Effect | Control |
|---|---|---|---|
| 1 | RentCast coverage in Utah or Idaho is poor. It is a vendor statement with no independent test. | The map misses listings. | The free test in section 5.3, before payment. |
| 2 | No photos, no open houses, no "pending" status. | The listing view is weaker than a portal. | Links to the portals. The Zillow connector in Claude. Alert email signals. |
| 3 | A price change arrives as much as 7 days late. | An old price on the map. | A second weekly refresh for about 8 USD more. Alert email signals. |
| 4 | A job loop spends the RentCast budget. | Cost above 40 USD. | The cap in `core.source`. One job at a time. `request_refresh` refuses the paid source. |
| 5 | The link between Scout traffic and the Amazon restrictions is probable, not proven. | Restrictions return. | No scraper exists. The request ledger shows each host. Stop the worker first. |
| 6 | The Gemini custom app option is absent in the wife's account, or Google changes the conditions. | No Scout access from Gemini. | The two-minute check in phase 0. A free Claude account as the fallback. |
| 7 | Claude or Gemini rejects the app's own OAuth server. No test in a real app was possible in the research. | Phone AI access is late. | The MCP Inspector and the Anthropic checklist. Fallback: WorkOS AuthKit at 0 USD, which adds one external service. |
| 8 | Cloudflare bot rules block Anthropic or Google calls. | A 403 that the app did not make. | The settings in section 8.6. |
| 9 | The MCP SDK changes. The 2026-07-28 specification deprecates Dynamic Client Registration. | OAuth work repeats. | An exact pin. The OAuth surface is five routes. |
| 10 | An AI follows hostile text in a listing, an event or a mail. | Wrong notes or hidden rows. | Typed tools, no delete, rate limits, the audit log with undo, the review mark. |
| 11 | OpenFreeMap stops. It gives no SLA. | No basemap. | The PMTiles file on disk. One style URL changes. |
| 12 | Purelymail has an outage or a delivery problem. | Late or lost mail. | The two-week test. Standard protocols. Fastmail as the fallback (8 USD, flagged). |
| 13 | A wrong sequence at the MX change loses inbound mail. | Lost mail for some minutes. | The sequence in section 11.5 at a quiet time. Sending servers try again. |
| 14 | NowPlayingUtah refuses the daily read, or its feed changes. | Few community events for Utah. | Ask first. Ticketmaster and AI entries as the fallback. |
| 15 | OpenStreetMap is thin for Boise (83 percent) and has no Utah wineries. | Absent places. | `add_place`. The Overture condition in section 7.1. |
| 16 | The Overpass public servers are slow or refuse a query. | A late place refresh. | A mirror, a long wait before a new try, and a weekly schedule that tolerates a miss. |
| 17 | Android Auto does not permit an automatic list update on the owner's car. | The driver must tap a refresh button. | The test in phase 7. Car notifications. |
| 18 | Google closes an inactive Play developer account. | The car app cannot update. | The 150-day task in section 12.3. |
| 19 | A TestFlight build expires after 90 days. | The iPhone shell stops. | The reminder. The PWA at the same address still works. |
| 20 | MapLibre has memory or background defects in the iPhone web view. | The map stops after a return from the background. | The first-week test on the real phones. Make the map again after a context loss. |
| 21 | `cloudflared` in the `app` container stops. | No public access. | The start script stops the container and Docker starts it again. The health check covers both processes. |
| 22 | The worker has a defect and makes no backup. | No new backup. | The age warning comes from the `app` container. |
| 23 | The old stack starts by accident and scrapes again. | Home IP risk. | The renamed compose file. Phase 9 removes the old images. |
| 24 | The custom OAuth and session code has a defect. | Access by a stranger. | TOTP at each approval, the redirect allow-list, hashed tokens, rate limits, and tests for each route. |
| 25 | Terms of the free sources change (Ticketmaster storage, Google News RSS, Zillow research files, RentCast). | One source stops. | Each source has a switch. The data model keeps the rows that exist. |
| 26 | The archive is the only copy of the old data, and nobody tests it. | The old data is not readable later. | The restore test in phase 9. |

### 15.2 Unknowns that the owner or a test must answer

| # | Unknown | Assumption in this proposal |
|---|---|---|
| 1 | Is the photo loss acceptable? | Yes, with portal links. If not, the listing source decision must change, and each option with photos has a cost flag or a terms risk. |
| 2 | Does the Boise area include Canyon County (Nampa, Caldwell)? | No. Ada County only. |
| 3 | Is West Haven in the Utah area? | No. It is west of Ogden. |
| 4 | Which polygon is "southeast Boise"? | The official City of Boise association polygon, with Barber Valley as a second area. |
| 5 | Which address names do the two mailboxes get? Does `iamjason.net` also need mailboxes? | Not decided. Only `scoutguide.net` gets mailboxes. |
| 6 | Must the old D1 mail be in the new mailboxes? | No. It goes to the archive. |
| 7 | Does the n8n database hold workflows? | Unknown. Phase 0 counts them. |
| 8 | Was `SCOUT_AUTH_REQUIRED` true in production? | Unknown. The new gate has no switch. |
| 9 | Which Claude plan does each person have? | A free plan is sufficient for one custom connector. |
| 10 | Which phone, Android version and car does the owner have? Is Android Auto wired or wireless? | Unknown. Phase 7 tests on the real car. |
| 11 | Which iOS version does the wife's iPhone have? | Web Push needs 16.4. The wake lock in the PWA needs 18.4. |
| 12 | Does the owner accept the identity check for a Google Play developer account? | Yes. |
| 13 | Does R2 need a payment card? | Not verified. |
| 14 | What is the real request count of one RentCast refresh? | 30 (estimate). The free test measures it. |
| 15 | Does UtahRealEstate.com license an IDX product for one household? What is the fee? | Unknown. The question costs nothing. The design does not depend on the answer. |
| 16 | Does the owner want exactly three entries on the Unraid Docker page? | Yes. A stock tunnel container is the equal alternative. |
| 17 | Can the member edit rows in the raw data explorer? | No. The member reads there and adds data with the usual forms and the AI. |
| 18 | Does Unraid start the old stack at boot? Does the router forward a port? | Unknown. Phase 0 checks both. |

### 15.3 Where this proposal differs from a research recommendation

Each difference follows the lens. Each one selects the documented fallback of the research report, or removes a part.

| Topic | Research recommendation | This proposal | Reason |
|---|---|---|---|
| Tunnel client | A fourth stock container | Inside the `app` image | Exactly three containers |
| Job queue | Procrastinate | A hand-written sequential loop | No added library and no second database driver |
| MCP library | FastMCP 4.x | The official `mcp` SDK 2.x | One dependency with fewer releases |
| Egress | A paid unblocker API with a container firewall | No scraper, an allow-list and a deny list | No traffic to bot-protected sites exists |
| Places | Overture, OpenStreetMap and the Google Places UI Kit | OpenStreetMap only | One loader and no match job |
| Market data | Redfin Data Center files as the primary source | Own statistics, Realtor.com files and the Zillow index | No 6.4 GB download and no file with an unclear licence |
| Utah layers | A local import of about 15 layers | City limits in phase 1. Transit and hazard layers in phase 6. Parcels, crime and schools later. | Fewer loaders to maintain |
| Mobile | Capacitor shell on both phones with APNs and FCM | PWA on both phones. Capacitor shell only on the iPhone. A separate small car app. | No Firebase project and no second shell |
| Backup | A host script with an Unraid plugin | A worker job | One deploy unit and one status page |
| Data migration | Move listings, change rows, events, campgrounds and news | Move the two users. Archive all other data. | The old rows are stale and the new sources load the areas again |

