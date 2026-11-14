# Scout Guide rebuild: architecture proposal (experience first)

- Date: 2026-11-14.
- Lens: experience first. The design starts from the daily use by the couple.
- Status: proposal for the owner. This document changes no code.
- Inputs: the 13 code reports in `docs/rebuild/code/` and the 14 research reports in `docs/rebuild/research/`.
- Each section gives one decision and the reason.
- The word "estimate" marks a number that nobody measured.
- The words "not verified" mark a fact that the research did not prove.

---

## 0. The experience that the design must give

### 0.1 The two users

| User | Role | Phone | AI app | Car screen |
|---|---|---|---|---|
| The owner | Admin | Android | Claude | Android Auto |
| His wife | Member | iPhone | Gemini (Google AI Pro) | Not known. See section 15. |

### 0.2 Five daily situations

The design must make these five situations fast and pleasant.

1. **Morning check (phone, two minutes).** The app opens on the map of the last region. The Feed shows new homes that match the couple's criteria, price changes on saved homes, weekend events and local news.
2. **A question to the AI (phone chat).** "What is new in Millcreek below 700,000 USD this week?" The AI answers from the Scout database. Each answer has a link that opens the same view in the app.
3. **Drive with me (car).** The phone is in a mount. The map follows the car. Large tiles show the nearest homes for sale with price, size and the side of the street. The passenger saves a home with one tap.
4. **Evening comparison (tablet or desktop).** The Compare view shows Southeast Boise next to two Utah areas. It shows market numbers, a same-budget search, air, hazards and daily-life places.
5. **Add what the couple learns.** One person tells the AI "add that brewery, five stars, we want to go again". The place, the rating and the note appear on the map for the two users.

### 0.3 Design rules that follow from the situations

1. The map is the home screen. Each record with a position is one tap from the map.
2. One card design and one detail view serve all record types.
3. The UI and the AI call the same service functions. An AI answer and an app view show the same data.
4. A user action reads only the Scout database. No user action sends a request to a listing site.
5. Each record shows its source and its age.
6. Each record shows who added it or changed it: a person, an AI client or a data job.
7. The layout is for a phone first: thumb reach, a bottom sheet, safe-area padding.
8. The system has fewer parts than the current system.

### 0.4 Decision summary

| # | Topic | Decision |
|---|---|---|
| 1 | Containers | `db`, `app`, `worker`, plus one stock Cloudflare Tunnel connector. Remove caddy, ntfy, n8n and the browser scraper. |
| 2 | Backend | Python, FastAPI, psycopg 3, Procrastinate queue, dbmate migrations, FastMCP (exact version). One image, two commands. |
| 3 | Data model | One database. Canonical tables with one provenance column set. A raw record for each ingested item and for each AI write. |
| 4 | Migration | New database in the same Postgres server. Copy the named Scout tables to a `legacy` schema. The n8n tables never enter the new database. |
| 5 | Listings | RentCast API for the Utah area and for Boise. About 34 to 40 USD each month (estimate). Request limit 300 each month. |
| 6 | Egress | No browser and no request to a listing site. One egress gate module with a provider table, budgets and a request log. |
| 7 | Places and events | Overture and OpenStreetMap for places. NowPlayingUtah and Ticketmaster for events. Publisher RSS for news. All 0 USD. |
| 8 | MCP | 18 typed tools. The app is its own OAuth server. Each person authenticates as a Scout user from Claude or Gemini. |
| 9 | UI | SvelteKit single-page app with MapLibre GL JS. Destinations: Map, Feed, Compare, More (Data, Jobs, Settings). |
| 10 | Mobile | One web app as a PWA first. Then a Capacitor 8 shell for iPhone (TestFlight) and Android (Google Play internal testing). |
| 11 | Email | Purelymail with four mailboxes on `scoutguide.net`. About 0.83 USD each month. |
| 12 | Security | Authentication is always on. Five database roles. Nightly `pg_dump` to the Unraid array and to Cloudflare R2. |
| 13 | Phases | Nine phases. Phase 1 puts the map online again with no worker and no outbound data requests. |
| 14 | Cost | About 43 to 49 USD each month (estimate), plus 25 USD one time. Map tiles cost 0 USD. Email costs about 0.83 USD each month. |

---

## 1. Containers and processes

**Decision:** run three Scout containers and one stock tunnel connector. Remove caddy, ntfy, n8n and the browser scraper.

**Reason:** this is the smallest set that gives a public HTTPS address, one database and one place for outbound requests. The honest count is four processes.

### 1.1 What each container holds

| Container | Image | Content | Docker networks | Ports |
|---|---|---|---|---|
| `db` | `postgis/postgis:16-3.4` (the current image, with an exact digest) | One PostgreSQL database. Schemas `core`, `auth`, `jobs`, `ops`, `legacy`. | `data` (internal) | None |
| `app` | The Scout image, command `scout-api` | Web UI files, REST API at `/api`, MCP server at `/mcp`, OAuth routes, raw data explorer, live stream, migrations at start, standby basemap file. | `edge`, `data` | 8000 on the Docker network only |
| `worker` | The same Scout image, command `scout-worker` | All jobs: listing API, place loads, event feeds, news feeds, area imports, mail read, mail send, push send, maintenance. No web server. | `data`, `egress` | None. It listens on no socket. |
| `cloudflared` | `cloudflare/cloudflared` with an exact version | The Cloudflare Tunnel client. No Scout code and no data. | `edge` | None |

Rules:

1. The `app` container and the `worker` container use one image. One build and one version serve the two.
2. Postgres is the only link between `app` and `worker`. The `app` container adds a job row. The `worker` container runs the job.
3. The `worker` container is the only container that requests external data.
4. The `app` container makes one type of outbound request: address autocomplete. Section 6 gives the rule.
5. No container publishes a host port. An optional `127.0.0.1:8000` port permits a test on the server.
6. Each container has a health check, a memory limit and a user that is not root.
7. The data folders stay on `/mnt/cache/appdata/scout/` as bind mounts: `pgdata`, `media` and `tiles`.
8. If the Unraid host already runs a `cloudflared` connector for other apps, use that connector. Then Scout has exactly three containers. This is not verified.

Memory (estimate, not measured): `db` 0.3 to 0.6 GB, `app` 0.2 to 0.3 GB, `worker` 0.1 to 0.3 GB, `cloudflared` less than 0.1 GB. The current scraper has a 3 GB limit.

Compose sketch (structure only, not tested):

```yaml
name: scout
services:
  db:
    image: postgis/postgis:16-3.4
    env_file: .env
    volumes: ["/mnt/cache/appdata/scout/pgdata:/var/lib/postgresql/data"]
    networks: [data]
  app:
    image: scout:<version>
    command: scout-api            # runs dbmate, then the web server
    env_file: .env
    depends_on: { db: { condition: service_healthy } }
    networks: [edge, data]
  worker:
    image: scout:<version>
    command: scout-worker         # no ports, no HTTP server
    env_file: .env
    depends_on: { app: { condition: service_healthy } }
    networks: [data, egress]
  cloudflared:
    image: cloudflare/cloudflared:<exact version>
    command: tunnel --no-autoupdate run
    environment: { TUNNEL_TOKEN: "${TUNNEL_TOKEN}" }
    networks: [edge]
networks:
  edge: {}
  data: { internal: true }
  egress: {}
```

### 1.2 How the public tunnel connects

1. `cloudflared` opens outbound connections to Cloudflare. The home router opens no inbound port.
2. One public host name, `app.scoutguide.net`, sends each request to `http://app:8000`.
3. Cloudflare holds the HTTPS certificate. The free certificate covers `app.scoutguide.net`.
4. The phones use the same host name at home and away from home.
5. The app serves these paths on that one host:

| Path | Function |
|---|---|
| `/` | The web app (map, feed, compare, data, settings) |
| `/api/*` | REST API for the web app and the phone shells |
| `/mcp` | MCP server for Claude and Gemini |
| `/authorize`, `/token`, `/register`, `/.well-known/*` | OAuth routes for the AI clients |

Limits of the tunnel that the design obeys:

- Cloudflare returns error 524 if the app sends no response in 125 seconds. Long work is a job, not an open request.
- Cloudflare closes an idle stream. The live stream sends a keepalive message each 30 seconds.
- The app reads the visitor address from the Cloudflare header. It trusts that header only from the `edge` network.
- The repository holds a text record of the tunnel rules and the DNS records. The record holds no secret value.

### 1.3 What replaces n8n

Plain Python code in the `worker` container replaces n8n. The Python scheduler already replaced n8n for schedules in June 2026.

| n8n function | Replacement |
|---|---|
| Timers that start work | Rows in the `jobs.schedule` table. One periodic task reads the due rows each minute. |
| Retry after an error | Retry rules of the Procrastinate queue, with a maximum attempt count. |
| Work after a data pull (alerts, mail) | Python functions that the job calls after it writes rows. |
| Run history and error list | The `jobs.ingest_run` table and the Jobs page. |
| Manual start | A "Run now" button on the Jobs page. It writes a job row. |
| Activate and deactivate | An `enabled` switch on each schedule and each provider. One "Pause all" switch. |
| Visual editor | None. A new automation is a code change. This agrees with the owner decision. |

Before the removal, count the rows in the n8n table `workflow_entity`. Export the rows if the count is not zero. Section 4 gives the step.

### 1.4 ntfy in plain words

- **What it is:** a small server for push messages. A program sends a short text to a "topic". A phone app that subscribes to the topic shows the text.
- **Why it is in the stack:** the June 2026 design wanted phone alerts with no Google service.
- **What it does now:** the backend and the scraper send it copies of alerts. The research found no phone that subscribes. The Android app uses its own connection.
- **iPhone fact:** a self-hosted ntfy server cannot send to an iPhone directly.
- **Decision: remove.** The replacement is an alert list in the app plus the push services of the phones (Web Push, then APNs and FCM). These have no fee.

### 1.5 caddy in plain words

- **What it is:** a web server that stands in front of an app. It holds an HTTPS certificate and passes each request to the correct container.
- **Why it is in the stack:** the June 2026 design had no public address. Phones used a private network on port 8443. Caddy gave those private names a certificate.
- **What it does now:** it serves only port 8443, the n8n editor frame and two old host names. The public address does not use it. Cloudflare Tunnel sends public requests directly to the backend.
- **Decision: remove.** Cloudflare holds the certificate. No private host name stays.
- **Effect:** the old Android app (APK 1.5) probably depends on caddy and stops. The new apps replace it.

---

## 2. Backend stack and code structure

**Decision:** keep Python and FastAPI. Write a new, smaller backend as one Python package in one image. Carry the good parts of the current code into it.

**Reason:** the current single-process shape already fits the target. The defects are in specific modules (auth gate, queue, scraper, mail), not in the language or the framework.

### 2.1 Stack

| Part | Selection | Reason |
|---|---|---|
| Language and web framework | Python 3.12 or later, FastAPI, Pydantic models | The current code and the owner's skills stay useful. |
| Database driver | psycopg 3 for all code | Procrastinate needs it. One driver is simpler than two. |
| Job queue | Procrastinate 3.11 (exact version) plus three Scout tables | It gives locks, retries, periodic tasks and crash recovery in Postgres. It needs no Redis and no container. |
| Migrations | dbmate with plain SQL files and `schema.sql` in git | The repository can then build the database. This removes a current high-severity defect. |
| MCP server | FastMCP 4.x (exact version) inside the FastAPI process | The research recommends this selection and the verifier agrees. The official `mcp` SDK is the fallback with the same storage methods. |
| Web UI | SvelteKit single-page build that FastAPI serves as static files | Section 9. |
| Tests | pytest with a PostGIS service container | The current code has almost no tests. The rebuild writes tests first for the risky parts. |

### 2.2 Repository layout

```
server/scout/
  api/        FastAPI routers: auth, map, records, feed, compare, explorer, jobs, settings
  mcp/        MCP tools and the server instructions text
  oauth/      authorization server storage, login page, consent page
  domain/     service functions that the API, the MCP tools and the jobs share
  ingest/     one adapter for each source, plus the shared upsert code
  egress/     the only HTTP client module, with provider budgets
  jobs/       Procrastinate tasks and the schedule reader
  notify/     push send, mail send, mail read
  db/         one connection pool for each database role
db/migrations/   dbmate SQL files and schema.sql
web/             SvelteKit app
mobile/          Capacitor configuration, ios/, android/ (with the car module)
ops/             compose files, backup script, Cloudflare record
```

One rule keeps the UI and the AI equal: API routers and MCP tools contain no SQL. They call functions in `domain/`.

### 2.3 Current code that stays

| Current code | Use in the rebuild |
|---|---|
| `permissions.py`: `need()`, `need_any()`, `can_grant()`, `normalize()`, `perms_for_user()` | Keep the guard pattern. Replace the catalog with a smaller one for admin and member. |
| Argon2 hashing in `services/auth.py` | Keep. The two existing `pw_hash` values stay valid. |
| Hashed token scheme (prefix, SHA-256, expiry, last use) | Keep for device tokens of the phone shells and for OAuth tokens. |
| TOTP enroll flow with the inline QR code | Keep. Encrypt the stored secret. Add recovery codes. |
| Last-admin guards | Keep. |
| Filter builder and PostGIS patterns in `routers/listings.py`, with `/listings/near` | Keep as the base of the listing search and the Drive mode endpoint. |
| Merge upsert, two-miss off-market rule, stored list date (`routers/realestate.py`, `scheduler.py`) | Keep the rules. Add a source filter and a complete-pull flag. |
| Lane, cooldown and reconcile ideas in `scheduler.py` | Keep as data in `jobs.provider` and `jobs.schedule`. |
| `geocode.py` Census chain and the Photon label builder in `meta.py` | Keep. Add a database cache. Remove the Nominatim calls. |
| `services/overpass.py` | Keep. Generalize the tag filter for the place kinds. |
| `services/weather.py`, `services/census.py`, the FEMA query in `area_context.py` | Keep. Store each result in the database. |
| RSS parser and image tag reader in `services/news.py` | Keep for the news feed. |
| MIME parser `_parse_raw()` in `services/mail.py` | Keep for listing alert emails. |
| Market SQL in `services/ai.py` and `routers/ai.py` | Move into the compare service. |
| `notifications` table design with the `since_id` call and the deep link | Keep. Add the target user and a read time. |
| Design tokens in `style.css`, map rules for each zoom level, card layout, Window Shop interaction design | Port into the new web app. |
| CI job list and the exact-pin policy | Keep. Add tests, a migration build and an image build. |

### 2.4 Code that is new

- OAuth authorization server and the new MCP tool set.
- Egress gate with provider budgets and a request log.
- Source adapters: RentCast, Overture, OpenStreetMap, Ticketmaster, NowPlayingUtah, RSS, ArcGIS services, market files.
- Raw data explorer driven by the Postgres catalog.
- The web app: map, feed, compare, data, settings and Drive mode.
- Push dispatcher (Web Push, APNs, FCM) and the mail functions.
- Capacitor shells, the Android Auto car module and the iPhone widget extension.

### 2.5 Code that the rebuild removes

- The scraper container: Patchright, Xvfb, noVNC, the CAPTCHA relay, the Redfin and Zillow adapters, `/fetch_extract`.
- `services/realestate.py` (dead RapidAPI code), custom scrapers, the CAPTCHA proxy, the on-demand gallery scrape.
- n8n router, n8n service and seven MCP tools. The ntfy client. The caddy folder.
- Collections, pages, the webhook proxy and the secret store table.
- The mail router, the Worker, the D1 access code, the direct SMTP path and the DKIM code.
- The AI router and the AI service. Claude and Gemini replace them through MCP.
- The route planner: `routing.py`, `optimization.py`, `itinerary_store.py`, the leg relay.
- `recreation.py`, `offroad.py`, `assessor.py`, `neighborhoods.py`, the research tracker.
- The current Android project and `web/app.js`, `web/index.html`.

---

## 3. Data model

**Decision:** one database with five schemas and five roles. Each content table has the same provenance column set. Each ingested item and each AI write also has a raw record.

**Reason:** the couple and the AI must trust a record. Trust needs a visible source, an age and an actor. The raw data explorer and the MCP server need the same clear tables.

### 3.1 Schemas and roles

| Schema | Content |
|---|---|
| `core` | Areas, listings, places, events, news, notes, saved searches, overlays, metrics, sources, raw records |
| `auth` | Users, sessions, OAuth clients, codes and tokens, device tokens |
| `jobs` | Queue tables, providers, schedules, run history |
| `ops` | Notifications, push subscriptions, audit log, mail log, request log, backup log, settings |
| `legacy` | A read-only copy of the old Scout tables |

| Role | Used by | Rights |
|---|---|---|
| `scout_owner` | Migrations only | Owns all objects |
| `scout_app` | `app` container | Read and write on `core`, `ops` and `auth`. Read on `jobs`. Insert of job rows. |
| `scout_worker` | `worker` container | Read and write on `core`, `jobs` and `ops`. No right on `auth`. |
| `scout_explorer` | Raw data explorer and MCP write tools | Read and write on `core` content tables. Read on `jobs`, `ops` and `legacy`. No right on `auth`. |
| `scout_readonly` | Free SQL from the explorer and from MCP | `SELECT` only on `core`, `jobs` and `ops`. Statement time limit of 5 seconds. |

A code defect in the explorer or in an MCP tool then cannot show a password hash or a token. The role has no right to read it.

### 3.2 Provenance columns

Each content table (`listing`, `place`, `event`, `news_item`) has this set:

```sql
source_id      integer     NOT NULL REFERENCES core.source(id),
external_id    text,                    -- the id that the source uses
source_url     text,
raw_record_id  bigint      REFERENCES core.raw_record(id),   -- newest raw record
first_seen_at  timestamptz NOT NULL DEFAULT now(),
last_seen_at   timestamptz NOT NULL DEFAULT now(),
last_run_id    bigint      REFERENCES jobs.ingest_run(id),
created_at     timestamptz NOT NULL DEFAULT now(),
updated_at     timestamptz NOT NULL DEFAULT now(),
created_by     text        NOT NULL,    -- actor, see below
updated_by     text        NOT NULL,
locked_fields  text[]      NOT NULL DEFAULT '{}',  -- the ingest upsert skips these columns
review_state   text        NOT NULL DEFAULT 'ok',  -- ok, ai_added, needs_review
hidden_at      timestamptz              -- a hidden row does not return at the next pull
```

Actor format:

| Actor text | Meaning |
|---|---|
| `worker:<source slug>` | A data job |
| `user:<user id>` | A person in the web app |
| `ai:<client>:<user id>` | An AI client that acts for a user, for example `ai:gemini:2` |
| `migration:<name>` | The data migration |

### 3.3 Canonical tables

**Sources and raw ingestion records**

| Table | Key columns | Notes |
|---|---|---|
| `core.source` | `slug`, `name`, `kind` (api, feed, file, service, mail, ai, user, legacy), `provider_id`, `license`, `attribution`, `storage_rule`, `enabled` | One row for each origin of data. The AI clients and the web app are also sources. |
| `core.raw_record` | `source_id`, `external_id`, `run_id`, `fetched_at`, `content_hash`, `payload` (JSONB), `url`, `actor` | The worker writes the raw item before the parse step. The same hash as the newest row writes no new row. |
| `jobs.provider` | `slug`, `hosts[]`, `min_gap_seconds`, `daily_request_budget`, `monthly_request_budget`, `cost_per_request`, `monthly_cost_cap`, `enabled`, `paused_until`, `block_count` | The network policy for one external service. Section 6. |
| `jobs.schedule` | `kind`, `source_id`, `area_id`, `interval`, `enabled`, `next_due_at` | The Jobs page edits these rows. |
| `jobs.ingest_run` | `source_id`, `schedule_id`, `area_id`, start, end, `status`, `complete`, `requests`, `cost_usd`, rows seen, new and changed, `error` | One row for each run. `complete` is the complete-pull flag. |

Retention of raw records: keep the newest record for each item, plus 90 days of older records. A source with a storage limit has a shorter rule in `storage_rule`.

**Areas**

| Table | Key columns | Notes |
|---|---|---|
| `core.area` | `slug`, `name`, `kind` (region, county, city, zip, neighborhood, group, custom), `region` (utah, boise), `parent_id`, `geom` (MultiPolygon), `label_point`, `time_zone` | Replaces `locations`. A polygon can describe the Lehi to Ogden corridor and southeast Boise. A circle cannot. |
| `core.area_external_id` | `area_id`, `source_id`, `external_id` | For example the Redfin and Zillow ids of "Southeast Boise". |

**Listings**

| Table | Key columns | Notes |
|---|---|---|
| `core.listing` | Address parts, `geom`, `area_id`, `property_key`, `duplicate_of`, `status` (active, pending, inactive, sold, archived), `list_price`, `list_date`, `removed_date`, beds, baths, `sqft`, `lot_sqft`, `year_built`, `property_type`, `hoa_fee`, `mls_name`, `mls_number`, `listing_office`, `open_house_at`, `miss_count`, provenance set | Typed columns replace the 20 hidden JSONB fields. `property_key` is a normalized address. It links rows of one home from different sources. |
| `core.listing_event` | `listing_id`, `at`, `kind` (listed, price_change, status_change, removed, relisted, open_house), `price`, `status`, `run_id` | One row only when a value changes. This replaces 626,060 snapshot rows. |
| `core.listing_context` | `listing_id`, ZIP area, school district, flood zone, liquefaction class, fault zone flag, wildfire flag, distance to rail, nearest air station, parcel value, place counts | The worker calculates these values one time when a listing arrives. Section 9.6. |
| `core.listing_media` | `listing_id`, `kind` (user_photo, source_photo), path or URL, `added_by`, `at` | Photos that the couple takes. Later also photos from a licensed feed. |

**Places**

| Table | Key columns | Notes |
|---|---|---|
| `core.place_kind` | `slug`, label, icon, layer | restaurant, coffee, bar, brewery, winery, distillery, shopping, entertainment, grocery, park, campground, venue, other |
| `core.place` | `kind`, `name`, `geom`, address parts, phone, website, `opening_hours`, `cuisine`, `tags` (JSONB), `status` (open, closed, unverified), `confidence`, `google_place_id`, `age_21_only`, `food_order_required`, `area_id`, provenance set | One table for all place kinds, with campgrounds and event venues. |
| `core.place_source` | `place_id`, `source_id`, `external_id`, URL, first seen, last seen, `raw_record_id` | One place can have rows from Overture, OpenStreetMap and a license list. Unique on source and external id. |

**Events and news**

| Table | Key columns | Notes |
|---|---|---|
| `core.event` | Title, category, `starts_at`, `ends_at`, `all_day`, `time_zone`, `venue_place_id`, `geom`, URL, image URL, description, `series_key`, provenance set | One row for each real occurrence. The map shows one pin for each series at a venue. |
| `core.event_source` | `event_id`, `source_id`, `external_id`, `raw_record_id`, URL | One row for each source record that the dedupe step merged into the event. |
| `core.feed` | Name, URL, `region`, `enabled` | The list of news RSS feeds. The owner edits it in the explorer. |
| `core.news_item` | URL, URL hash (unique), title, publisher, summary, image URL, `published_at`, `area_id`, provenance set | No geometry. News is a feed. |

**User notes and household data**

| Table | Key columns | Notes |
|---|---|---|
| `core.note` | `target_type` (listing, place, event, area, none), `target_id`, `author_user_id`, `via` (ui, mcp:claude, mcp:gemini), `body`, `rating` (1 to 5), `tags[]`, `geom` (for a free pin), photo paths, times | Free text from the two users. The AI writes here for a user. |
| `core.user_mark` | `user_id`, `target_type`, `target_id`, `mark` (favorite, want_to_go, visited, toured, rejected), `at` | One row for each user, target and mark. The map filters on these marks. |
| `core.saved_search` | `name`, `owner_user_id` or shared, `region`, `filters` (JSONB), `notify` | "Our criteria". The Feed, the alerts and the AI use it. |
| `core.drive_session`, `core.drive_pass` | Session: user, start, end. Pass: session, listing, time, distance | The Drive mode log. Section 10.3. |

**Layers and numbers**

| Table | Key columns | Notes |
|---|---|---|
| `core.overlay` | `layer` (rail_line, rail_station, fault_zone, liquefaction, flood_zone, wildfire, school_district, trail, ski_area), `class`, `name`, `geom`, `source_id` | Reference shapes for the map and for `listing_context`. |
| `core.metric_def`, `core.area_metric`, `core.market_stat` | Metric key, area, period, value, `source_id`, load time | Numbers for the Compare view. Each value has a period and a source. |
| `core.geocode_cache` | Query text, result point, source, time | The app never sends the same geocoder query two times. |
| `core.map_feature` (view) | `layer`, `id`, `title`, `subtitle`, `geom`, map properties | One row shape for all point layers. The map API reads this view. |

**Operations**

| Table | Notes |
|---|---|
| `ops.audit_log` | Time, actor, user, client, tool, table, row id, action, values before and after. It gives an undo. |
| `ops.notification`, `ops.push_subscription` | Alert list with a target user and a read time. One row for each phone subscription. |
| `ops.http_log` | One row for each outbound request: provider, host, status, size, run. Kept for 30 days. |
| `ops.mail_log`, `ops.backup_log`, `ops.app_setting` | Send log, backup log, key and value settings. |

Each table and each column has an SQL comment. The explorer and the MCP tool `describe_data` show the comments.

### 3.4 How the app stores data that the AI adds

1. The AI calls a typed write tool, for example `add_place`. The server checks each field.
2. The server writes one `core.raw_record` row. The source is the AI client. The payload is the tool input after the field checks. The actor names the client and the user.
3. The server writes the row in the canonical table (`place`, `event`, `note` or `user_mark`). `created_by` is `ai:<client>:<user id>`.
4. A new place or event from the AI gets `review_state = 'ai_added'`. The card shows a small "added by AI" mark until a person approves it.
5. A changed field goes into `locked_fields`. The next data pull does not replace that field.
6. The server writes one `ops.audit_log` row with the values before and after.
7. The AI cannot remove a row. A hide action sets `hidden_at`. A person can restore the row in the app.

The web app uses the same seven steps for an edit by a person. Only the actor text is different.

---

## 4. Data migration

**Decision:** build a new database in the same Postgres server. Copy only the named Scout tables into a `legacy` schema. Fill the new tables from `legacy`. The n8n tables never enter the new database.

**Reason:** no `DROP TABLE` runs on live data, and the old database stays as the full rollback copy.

### 4.1 Steps before the migration (the owner does them on the server)

1. Keep the old stack stopped. Rename the old compose file, so that `docker compose up` cannot start it.
2. Copy the file `/app/secret.key` out of the stopped backend container with `docker cp`. Do this before a `docker compose down`.
3. Make a full dump with `pg_dump -Fc`. Make a roles dump with `pg_dumpall --globals-only`. Copy the two files to a second device.
4. Check the dump with `pg_restore --list`.
5. Export the definitions of `users` and `secrets` with `pg_dump --schema-only`. No file in the repository defines them.
6. Count the n8n workflows: `SELECT count(*) FROM workflow_entity;`. Export the rows as JSON if the count is not zero.
7. List the tables that are not Scout tables. The platform report has the query.

### 4.2 What moves, what the app archives

| Old table | Live rows | Action |
|---|---|---|
| `listings` | 13,132 | Copy all rows to `legacy`. Move the rows inside the Boise city polygon to `core.listing` with status `archived`. They give Boise price history. |
| `listing_snapshots` | 626,060 | Copy to `legacy`. Move only the change rows of the moved listings to `core.listing_event`. Estimate: less than 10% of the rows. |
| `campgrounds` | 3,652 | Move all rows to `core.place` with kind `campground`. Keep each old id in `core.place_source`. |
| `events` | 2,586 | Archive in `legacy`. The rows are old Idaho events from scraped pages. New feeds supply new events. |
| `news_items` | 4,414 | Archive in `legacy`. New RSS feeds supply new items. |
| `users` | 2 | Move the name, the role and `pw_hash`. Each user enrolls TOTP again, because the old secret is plain text. |
| `roles` | Seed rows | Create new rows for admin and member with the new, smaller permission catalog. |
| `api_tokens` | 2 | Do not move. The old tokens stop. |
| `locations` | 10 | Do not move. New `core.area` rows replace them. |
| `itineraries`, collections, `pages`, `scrapers`, research tables, job tables, availability tables, `event_watches`, `notifications`, `app_settings`, `secrets` | 15, 0 or not known | Archive in `legacy`. Do not move. |
| n8n tables (about 110) | Not known | Do not copy. They stay only in the old database and in the full dump. |

Rules for the move:

- Map each old status text to one controlled status. Write each row that does not convert to a reject report.
- Keep each old listing id as `external_id` with the source `legacy-redfin` or `legacy-zillow`.
- When a RentCast row has the same `property_key` as an archived row, link the two rows. The price history of the home then joins.
- Compare row counts after the copy: 13,132 listings, 626,060 snapshots, 3,652 campgrounds, 2,586 events, 4,414 news items in `legacy`.

### 4.3 How the plan removes the n8n tables

1. The new database has no n8n table from the first day.
2. The old database stays in the same server, with no client, for 30 days.
3. After 30 days with no problem, drop the old database. The full dump stays as the archive.
4. Archive and then remove the folder `/mnt/cache/appdata/scout/n8ndata`. It holds the n8n encryption key.
5. Remove the n8n, caddy and ntfy services, images and DNS names.

### 4.4 Other stores

- **Stored API keys:** the new design keeps keys only in the `.env` file on the server. The owner enters each key that the new app needs. Most old keys have no use (RapidAPI, Resend, AI key).
- **Old mail in Cloudflare D1:** export it as `.eml` files only if the owner wants it. Section 11 gives the sequence.
- **Old Android app:** remove APK 1.5 from each phone. Until then it tries to connect to the old host names each minute.

---

## 5. Listing data source

**Decision:** use the RentCast API as the one listing source for the Utah area and for Boise. In parallel, ask UtahRealEstate.com for an IDX license. Change the Utah source only if that license arrives.

**Reason:** RentCast is a documented API with public prices and with terms that permit storage. It sends no scrape traffic. It can start now and it needs no sponsor.

### 5.1 Areas

| Region | Listing pull | Areas in `core.area` |
|---|---|---|
| Utah | Lehi, all of Salt Lake County, all of Davis County, and Weber County south of Ogden. Ogden is not included. | 45 city polygons in 9 groups: Salt Lake City, East Bench, Mid Valley, Southeast Valley, Southwest Valley, Lehi, South Davis, North Davis, South Weber County. |
| Boise | The city of Boise. | Boise city, its neighborhood groups, and "Southeast Boise" as a separate area (the official City of Boise polygon). Barber Valley shows next to it. |

All other Idaho data collection stops. Market numbers for Meridian and Eagle are free files and can show in the Compare view with no listing pull.

### 5.2 Schedule and cost

Facts from the research:

- One request returns a maximum of 500 listings. Only a successful request counts.
- The Developer plan gives 50 requests each month. Each extra request costs 0.20 USD.
- The areas have about 6,850 to 10,600 active listings (measured counts from two sources on 2026-11-14).
- RentCast has no hard spending limit. The app must count its own requests.

| Job | Schedule | Requests each month (estimate) |
|---|---|---|
| Full refresh of all areas (circle searches, pages of 500) | Weekly | 130 |
| Query for new listings (`daysOld`) | Daily | 92 |
| Second refresh of the two "focus" circles that the couple selects | Weekly | 26 |
| **Total** | | **248** |

- **Cost: about 34 USD each month with no focus refresh, about 40 USD with it (estimate).**
- The calculation: 222 or 248 requests, less 50 free requests, at 0.20 USD for each request.
- The request counter in `jobs.provider` stops the jobs at 300 requests each month. That limit keeps the cost at 50 USD or less.
- Do not add a second full refresh each week on top of the daily query. That schedule costs about 60 USD (estimate). FLAG: more than the budget.
- A daily full refresh needs the 74 USD plan. FLAG: more than the budget.

### 5.3 Limits that affect the experience

RentCast gives no photos, no open-house data and no listing URL. The status is only Active or Inactive.

The design handles each limit:

| Limit | Design answer |
|---|---|
| No photos | The card shows the facts first. Buttons open the Zillow or Redfin page for the address, and Street View, in the phone browser. The couple can attach their own photos. |
| No listing URL | The app builds a portal search link from the address. The server never opens the link. |
| Active or Inactive only | The app shows "off market" for an Inactive row. It keeps the two-miss rule only as a second check after a complete pull. |
| Price changes arrive weekly | The focus refresh covers the areas that the couple cares about most. Listing alert emails add faster signals later (section 11.3). |
| No interior view in the app | In the Claude app, the official Zillow connector answers live questions with photos next to the Scout connector. The Gemini version covers rentals only. |

In Drive mode the missing photo is a small loss. The couple sees the house itself. The tile gives the facts that the street does not show.

### 5.4 Test before payment

1. Create a RentCast account on the free Developer plan. It is not verified if the free plan needs a payment card.
2. Send one request for each search circle with `includeTotalCount=true`. The response gives the true count.
3. Run one full refresh. Estimate: 30 requests.
4. Assign each row to its county with the area polygons.
5. Compare the county counts with the Realtor.com counts: Salt Lake County 3,608 and Davis County 940.
6. Compare the Boise city count with the Zillow count of 818. The Zillow count also includes land and builder plans.
7. Accept RentCast if the two Utah county counts are 85% or more of the Realtor.com basis. This threshold is a proposal.

### 5.5 The upgrade path for Utah: UtahRealEstate.com IDX

- UtahRealEstate.com (URE) gives a feed only for a product of a member agent or broker. A private person with no sponsor has no route.
- With a Utah agent as sponsor, an IDX license is possible in form. Approval is not certain.
- The feed has Active, Backup and Under Contract listings, photos and open houses. It has no sold prices. It updates each 15 minutes.
- URE does not publish the recurring fee. Third-party pages report 10 to 25 USD each month plus 50 USD one time. This is not verified.

Steps:

1. Send a question to `licensing@utahrealestate.com` now. The cost to ask is zero.
2. Describe the product honestly: a private app of one agent for one client household.
3. Ask for the recurring fee, the storage rules and the rule for AI access through MCP.
4. Register only after a positive answer and only when the couple has a Utah agent who agrees.

If the license arrives:

- A new adapter `ure-idx` writes the same `core.listing` table. The UI does not change.
- The listing card adds the brokerage name, the listing firm and the MLS text. The app obeys each Internet Visibility field.
- RentCast then serves only Boise. Estimate: 43 requests each month, which is inside the 50 free requests.

### 5.6 Sources that the design rejects

| Source | Reason |
|---|---|
| Scrape of Redfin or Zillow from home | It caused the block. The site terms prohibit it. |
| HasData | 59 USD each month with monthly payment. FLAG: more than the budget. The portal terms restrict automated access. It is the fallback only if the RentCast test fails. |
| Intermountain MLS feed for Boise | 100 USD each month. FLAG: more than the budget. |
| Apify actors, Scrapeak, Datafiniti, Repliers | Each is more than the budget for this volume. |
| HomeHarvest | It calls Realtor.com from the machine that runs it. |
| Zillow connector as a database source | Zillow restricts the reuse of that data. Use it only for live questions in the Claude app. |

---

## 6. Egress design that protects the home IP address

**Decision:** the new system sends no request to a site with bot protection, and it has no browser. All outbound requests go through one egress gate module with a provider table.

**Reason:** the probable cause of the restrictions was a stealth browser that requested Redfin from the home IP address. The new sources are APIs, feeds and public files that permit automated clients.

Size of the old Redfin traffic:

- Steady state: 700 to 1,500 requests each day (estimate from the code reports).
- During a backlog: 13,000 to 35,000 requests each day (estimate from the code reports).
- A commit text records 29,000 failed scrapes in 3 weeks.

### 6.1 What leaves the home network

| Class | Examples | Path |
|---|---|---|
| Vendor API with a key | RentCast, Ticketmaster, Google (place ID only), AirNow, Census | `worker`, through the egress gate |
| Public data files | Overture, Geofabrik, market research files, TTB | `worker`, through the egress gate |
| Public map services | UGRC, FEMA, Utah DAQ, City of Boise, Ada County, Census geocoder | `worker`, through the egress gate |
| Feeds | NowPlayingUtah iCal, publisher RSS | `worker`, through the egress gate |
| Mail and push | Purelymail (IMAP, SMTP), Apple, Google and Web Push endpoints | `worker`, through the egress gate |
| Address autocomplete | Photon | `app`, through the same gate module, with a cache |
| Tunnel | Cloudflare | `cloudflared` |
| **Never** | `redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, event aggregator pages, internal endpoints of `recreation.gov`, each automated browser | No code path exists |

Estimate of the steady volume: 300 to 500 requests each day to APIs and feeds. Most go to Ticketmaster, RSS feeds and air data.

### 6.2 The egress gate

1. One module, `scout/egress/`, holds the only HTTP client in the code. A CI check fails the build if a different module imports an HTTP library.
2. Each request names a provider. The gate reads the provider row in `jobs.provider`.
3. The gate refuses a request when the host is not in the `hosts` list of the provider.
4. The gate refuses a request when the provider has the state "disabled" or "paused".
5. The gate refuses a request when the provider is over its request budget or its cost limit.
6. The gate keeps the minimum gap between two requests to one provider. The default is one request each second.
7. The gate writes one `ops.http_log` row for each request.
8. The gate sends a client name that says "Scout Guide personal app". The client name contains no personal data.
9. The gate uses conditional requests (`ETag`, `If-Modified-Since`) where the server supports them.

Block rules, stored in the database and not in memory:

- An HTTP 403 or HTTP 429 response pauses the provider for 24 hours. The job does not try again in a loop.
- Three blocks in seven days disable the provider. The app sends an alert to the admin.
- A paid provider stops at its monthly limit. The Jobs page shows a bar for each budget.
- The "Pause all" switch stops each job in one minute. A new install starts in the paused state.

### 6.3 Guards outside the code

- The image contains no browser and no browser driver.
- The compose file maps the portal host names to an address that does not route, for the `app` and `worker` containers. A direct request to those names then fails. This guard covers known names only.
- MCP tools and UI actions cannot give the server a URL to request. The AI client reads web pages itself and sends structured data.
- The web app loads no image from a portal image server. RentCast rows have no photo URL.

### 6.4 What the phones do

- A phone loads basemap tiles from the tile source. This is usual browser traffic at a low volume.
- A person can open a portal page for one home from a button. This is a normal page view by a person.

### 6.5 If a later source has bot protection

Do not add such a source without a new decision by the owner. If the owner accepts one, use the design in `docs/rebuild/research/egress.md`:

1. Send each request through a pay-as-you-go unblocker API. Estimate: 0 to 30 USD each month.
2. Add a default-drop outbound firewall in the `worker` container.
3. Compare the exit address with the home address before each batch.
4. Pass the four-part test in that report before the first run.

### 6.6 Proof for each release

1. Run a 24-hour capture of DNS queries from the Scout Docker networks on the Unraid host.
2. Pass condition: the captured names are only names in the provider table and Cloudflare names.
3. Run the daily query on `ops.http_log` for hosts outside the provider table. The result must be 0.

Before Phase 1, check the current reputation of the home address (Akamai Client Reputation lookup, Spamhaus checker). Ask the ISP for a new address only if a check still shows a bad score.

---

## 7. Place sources and event sources

**Decision:** store Overture Maps Places as the base place layer and add OpenStreetMap hours. Read events from the NowPlayingUtah feed and the Ticketmaster API. Read news from publisher RSS feeds. The AI and the couple add the rest.

**Reason:** each source permits storage or scheduled reads, costs 0 USD and needs no browser.

### 7.1 Places

| Step | Source | Schedule | What it gives |
|---|---|---|---|
| Base layer | Overture Maps Places, by bounding box for the two regions | Monthly | Name, point, category, website, phone, a confidence score, a stable id |
| Supplement | OpenStreetMap (Overpass or Geofabrik extracts) | Weekly | Opening hours, cuisine, places that Overture does not have |
| Alcohol flags (Utah) | Utah DABS licensee list, TTB permit files | Monthly | Bar, brewery, winery and distillery licenses. Fields `age_21_only` and `food_order_required`. |
| Ratings and photos | Google Places: store the place ID only. Show live details with the Places UI Kit when a user opens a place. | When a user opens a place | Rating, hours, photos and reviews, shown but not stored |
| The couple's own data | `core.note` and `core.user_mark` | Always | Own rating, visited, want to go, notes |

Rules:

1. Keep an Overture record only if it passes three tests: confidence 0.7 or more, status not permanently closed, category in a target group.
2. Hide a record that has BrightQuery as the only source. These records are frequently legal entity names.
3. Match an OpenStreetMap place to an Overture place by distance and name. Copy the hours and the cuisine.
4. Do not store Google ratings, hours or photos. The Google terms forbid it.
5. Do the Google step in two parts. First ship an "Open in Google Maps" link on each place. Then add the UI Kit after a test batch of 100 ID requests shows a charge of 0 USD.
6. Set a quota for each Google API and a budget alert at 1 USD.

Map kinds for the owner's list:

| Owner's type | Place kinds |
|---|---|
| Restaurants | restaurant |
| Coffee shops | coffee |
| Wineries | winery |
| Breweries | brewery, plus distillery and bar as separate kinds |
| Shopping | shopping, grocery |
| Entertainment | entertainment, venue, park |

Measured size on 2026-11-14: about 13,100 filtered Overture places in Salt Lake Valley in the four target groups. Estimate for the two regions: about 25,000 places.

Known limits: Overture has about 1.85 times the official business count, so the filter is necessary. The app cannot sort by Google rating. OpenStreetMap has hours for about 58% of food places in Salt Lake Valley and 34% in Boise.

### 7.2 Campgrounds

- The 3,652 current campground rows become places of kind `campground`. They stay as a static map layer.
- A weekly OpenStreetMap query adds Utah campgrounds through the same place loader.
- The app has no availability check. That function used internal endpoints of `recreation.gov` from the home IP address.

### 7.3 Events

| Source | Region | Schedule | Requests each day (estimate) |
|---|---|---|---|
| NowPlayingUtah full-calendar iCal feed | Utah | Daily | 1 |
| Ticketmaster Discovery API (free key, 5,000 calls each day) | Utah and Boise | Daily | 30 to 120 |
| Delta Center RSS feed | Utah | Off at the start. It gives only the next 10 events. | 0 |
| Entries by a person or by the AI through MCP | Both | When necessary | 0 |

Facts and rules:

1. The NowPlayingUtah feed had 1,504 unique events on 2026-11-14. About 860 are in the Utah area (estimate). It includes Delta Center and Maverik Center events.
2. The feed has street addresses and no coordinates. The worker geocodes each new address one time with the Census geocoder and stores the result.
3. Ticketmaster is necessary for Boise and probably for summer amphitheatre events. Coverage is not tested.
4. Before the build, write to the Utah Cultural Alliance about a daily read of the feed.
5. Ticketmaster permits storage only "for reasonable periods". The worker removes Ticketmaster data 30 days after the event ends. The number of days is a proposal.
6. Two records are the same event when the date, the venue and the start time agree and the titles are similar. The research report gives the thresholds.
7. The map shows one pin for each event series at a venue, with the next date. This prevents hundreds of pins for one theatre run.
8. Seasonal items, such as farmers markets and the Red Butte concert series, are entries by hand or by the AI.

### 7.4 News

- News is a feed in the app. It is not a map layer.
- The worker reads a short list of publisher RSS feeds for each region, each two hours. The list is the table `core.feed`. The exact feed addresses are a build task.
- The app has no AI news curation. That function had an open monthly cost.
- The Google News RSS query stays in the code as an optional feed, disabled at the start.

---

## 8. MCP server

**Decision:** one MCP endpoint at `https://app.scoutguide.net/mcp` with 18 typed tools. The Scout backend is its own OAuth authorization server. Each person authenticates as a Scout user.

**Reason:** Claude and Gemini both document OAuth for a custom server on phones. An own authorization server adds no service, no cost and no second user list.

### 8.1 Chat flows that the tools must serve

| The user says | Tool calls |
|---|---|
| "What is new for us in Utah today?" | `get_overview`, then `search_listings` with the saved search and `new_since` |
| "Is this home in a flood zone, and what is near it?" | `search_listings` by address, `get_listing`, `find_nearby` |
| "Add that brewery in Sugar House. Five stars." | `search_places` by name. If it exists, `save_note`. If not, `add_place` and then `save_note`. |
| "What can we do this weekend near downtown?" | `search_events`, `find_nearby` |
| "Compare Southeast Boise with Millcreek for 650,000 USD." | `compare_areas` with a budget, `search_listings` |
| "Add the summer concert series at the garden." | The AI reads the web page itself. Then one `add_event` call with a repeat rule. |
| "Which homes did we pass today?" | `list_saved` with the newest drive session |

Each result has a `map_url`. The link opens the same record in the app.

### 8.2 Read tools

Each read tool has `readOnlyHint: true` and a `title`.

| Tool | Function |
|---|---|
| `get_overview` | Regions, areas, counts, the age of each source, the saved searches. The first call in a chat. |
| `search_listings` | Filter by area, point and radius, price, beds, baths, size and year. Filter by days on market, and by a new listing or a price change after a date. Filter by context values (flood zone, liquefaction, wildfire, distance to rail) and by saved homes. |
| `get_listing` | One listing: facts, price history, context values, notes and marks of the two users, portal links. |
| `search_places` | Filter by kind, area, point and radius, name, alcohol flags, own marks, own rating. It includes campgrounds. |
| `search_events` | Filter by area, point and radius, date range, category, text. One row for each series. |
| `find_nearby` | The nearest items of each layer around a point or a record. |
| `list_areas` | Areas by region and kind, with ids. |
| `compare_areas` | Two to four areas, selected measures, an optional budget. Each value has a period and a source. |
| `get_news` | Feed items by region, date and text. |
| `list_saved` | Notes, marks, saved searches and drive sessions of the two users. |
| `describe_data` | Tables and columns of `core`, `jobs` and `ops`, with the comments. |
| `query_data` | One read-only `SELECT`. It uses the role `scout_readonly`, a 5-second limit and a 500-row limit. |

### 8.3 Write tools

| Tool | Function | Annotation |
|---|---|---|
| `save_note` | Add a note, a rating or a mark to a listing, place, event or area, or to a free point. | `destructiveHint: false` |
| `add_place` | Add one place with kind, name, address or point, website, hours and tags. | `destructiveHint: false` |
| `add_event` | Add one event or one series with a repeat rule (maximum 60 dates). | `destructiveHint: false` |
| `update_record` | Change permitted fields of one place, event, note or saved search. | `destructiveHint: true` |
| `hide_record` | Hide or restore one listing, place, event, news item or note. | `destructiveHint: true` |
| `request_refresh` | Admin only. Add one refresh job for one source and area. | `destructiveHint: false` |

The tool set has no tool for users, tokens, settings, secrets, code, files, free URLs or SQL writes. Listing rows from a source are read-only for the AI. The AI can add notes to them and hide them.

### 8.4 Authentication design

One OAuth 2.1 authorization server in the `app` container serves the two clients.

| Part | Design |
|---|---|
| MCP endpoint | `POST /mcp`, Streamable HTTP, stateless mode. No redirect on this URL. |
| Without a token | HTTP 401 with `WWW-Authenticate: Bearer resource_metadata="https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp"` |
| Resource metadata | `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-protected-resource`. `resource` is `https://app.scoutguide.net/mcp`. |
| Server metadata | `/.well-known/oauth-authorization-server` with `S256`, the grant types `authorization_code` and `refresh_token`, and a `registration_endpoint` |
| `GET /authorize` | The Scout login page (password, then TOTP), then a consent page that shows the client and the scopes |
| `POST /token` | Form-encoded. Access token life 1 hour. Refresh token life 90 days. Code life 5 minutes. These lives are proposals. |
| `POST /register` | Dynamic Client Registration. Rate limit. Maximum 20 clients. The server removes a client that has no token after 7 days. |
| Scopes | `scout:read` and `scout:write`. The user can grant read only. |
| Storage | `auth.oauth_client`, `auth.oauth_code`, `auth.oauth_token`. The tables hold only the SHA-256 hash of each code and token. A client secret is not a hash, because the library compares the stored value. |
| Mount | The OAuth routes are on the root application, not below the `/mcp` mount. |
| Host check | `host_origin_protection=True` with the allowed host `app.scoutguide.net` |

Client details:

| Client | Registration | Redirect URI that the server permits | Refresh tokens |
|---|---|---|---|
| Claude (web, desktop, phone apps) | "Register automatically" (DCR) | `https://claude.ai/api/mcp/auth_callback`, exact match | Rotate at each use |
| Gemini custom app | DCR. If Gemini asks for manual data, the admin creates one static client in Settings. | Paths `/r/` and `/a/` on `oauth-redirect.googleusercontent.com` | No rotation. Google recommends this. |

How each person connects:

1. The owner adds the URL in his Claude account on the web. He authenticates as the admin user.
2. His wife opens `gemini.google.com` in Safari. She adds the URL as a custom app. She authenticates as the member user.
3. The connector then shows in the Claude phone apps and in the Gemini iPhone app. In Gemini she types `@` and selects Scout.
4. Each person can also add the second AI app. A free Claude account permits one custom connector.

Conditions for Gemini from the Google help page: age 18 or more, in the US, a personal Google Account, Keep Activity on, English.

Cloudflare settings:

1. Do not put Cloudflare Access in front of `/mcp` or the OAuth paths.
2. Add IP Access rules that allow the Anthropic ranges `160.79.104.0/21` and `153.61.208.0/20`. A WAF rule cannot skip Bot Fight Mode.
3. Set the "AI Crawler and Agent access policies" setting so that it does not block agents.
4. If Cloudflare blocks the Google calls, add IP Access rules for the Google ranges or disable Bot Fight Mode.
5. Keep each tool call below 60 seconds.

Fallback if "Custom apps" is absent in his wife's Gemini account: she uses a free Claude account with the same connector. Cost: 0 USD. A chat screen in Scout that calls the Gemini API is the second fallback (estimate: 2 to 7 USD each month).

### 8.5 Identity for each user

- Each OAuth token row holds the Scout user, the client, the scopes and the `resource` value.
- Each tool call loads the user and the role from the token. The server checks the role. It does not rely on the AI prompt.
- Each written row and each audit row holds the user and the client, for example `ai:gemini:2`.
- Settings has an "AI connections" list for each user: client, last use, a "Revoke" button.

### 8.6 Safety limits for write tools

| Limit | Value |
|---|---|
| Scope of one call | One row. No bulk write. `add_event` with a repeat rule is the one exception, with a maximum of 60 dates. |
| Removal of a row | Not possible. `hide_record` sets `hidden_at`. A person can restore the row. |
| Rate | 30 writes each hour and 200 each day for each user. These numbers are proposals. |
| Duplicates | `add_place` and `add_event` first look for a near match. A match returns the existing row. |
| Input checks | A point must be inside Utah or Idaho. A URL must use `https`. Text has a length limit. The server removes HTML. |
| Fields | `update_record` accepts a closed field list for each type. It cannot change ids, sources or provenance columns. |
| Role | The member role can read, add, update and hide. Only the admin role can use `request_refresh`. |
| Paid data | `request_refresh` has a quota of 2 calls each day. It obeys the provider budget. |
| Audit | Each write has one `ops.audit_log` row. The Data destination has an "Undo" button for each row. |
| Mark | A place or event from the AI shows "added by AI" until a person approves it. |
| Hostile text | Text from external sources returns in fields with the name `source_text`. The server instructions tell the AI that this text is data. |
| Result size | Default 50 rows, maximum 200. Results are JSON text. Long lists use a cursor. |

Gemini asks the user before each write action. Claude also asks by default, but the user can select "Always allow" for a tool. A client prompt is thus not a control that the server can rely on. The server-side limits above are the controls.

---

## 9. UI

**Decision:** a map-first single-page app with four destinations: Map, Feed, Compare and More. Build it with SvelteKit, TypeScript, MapLibre GL JS 6 and Tabulator 6.

**Reason:** one map with layers replaces 17 tabs and two UIs for the same data. The stack makes static files, adds no container and runs unchanged in the phone shells.

### 9.1 Destinations

| Destination | Content | Phone |
|---|---|---|
| **Map** | The home screen. All records with a position, as layers. Result list, detail view, Drive mode. | Bottom bar item 1 |
| **Feed** | New homes for the saved searches, price changes, new events, news, notes and AI activity of the two users. | Bottom bar item 2 |
| **Compare** | Boise areas next to Utah areas. | Bottom bar item 3 |
| **More** | Data (raw data explorer, audit log), Jobs (schedules, providers, runs), Settings (account, AI connections, users, areas). | Bottom bar item 4 |

### 9.2 Map layout

Phone:

- The map fills the screen.
- A region switch (Utah, Boise) and a search field are at the top.
- A row of layer chips is below the search field: Homes, Food, Coffee, Drinks, Shopping, Fun, Events, Camp, Overlays.
- A bottom sheet has three heights. Low shows the result count. Half shows the result list. Full shows one record.
- A "Drive" button starts Drive mode.

Desktop:

- The map fills the window.
- A rail on the left holds the layers and the filters.
- A panel on the right holds the result list. The detail view opens over the list.

Behavior:

1. The app loads each point layer one time for a region as one compressed GeoJSON file. Estimate: 0.3 MB for 11,000 listings.
2. Filters run in the browser. A filter change needs no server request.
3. MapLibre makes clusters at low zoom. Price labels show at high zoom. A heat layer shows price for each square foot.
4. A new listing (7 days or less) has a dot. A saved home has a heart. A rejected home is dim.
5. The Events layer has a date control: today, weekend, next 7 days, or a range.
6. The Overlays chip opens switches for rail, hazards, school districts and air stations.
7. Each view has a URL with the region, the layers, the filters and the selected record. Alerts and AI answers use these URLs.
8. The search field finds addresses (Photon, through the backend cache) and Scout records by name.

### 9.3 One card and one detail view

Each record type uses the same card: title, key facts, distance, source mark, age.

The detail view has the same blocks for each type:

| Block | Listing | Place | Event |
|---|---|---|---|
| Facts | Price, beds, baths, size, lot, year, HOA, days on market | Kind, hours, phone, website, alcohol flags | Date, venue, category |
| Actions | Save, Not for us, Note, Photo, Navigate, Zillow, Redfin, Street View, Share link | Save, Visited, Rate, Note, Navigate, Open in Google Maps | Save, Note, Navigate, Tickets |
| Around here | Flood zone, liquefaction, fault zone, wildfire, rail distance, school district, place counts | Nearest homes and events | Places near the venue |
| History | Price changes and status changes | Edits | Other dates of the series |
| Us | Notes, ratings and marks of the two users, with the author | Same | Same |
| Source | Source name, last seen, "added by" | Same | Same |

### 9.4 Feed and news

- The Feed is one list in time order with filter chips: All, Homes, Events, News, Us.
- "Homes" items come from the saved searches and the saved homes: new listing, price change, off market.
- "News" items come from the RSS feeds, with a region filter.
- "Us" items show notes, marks and AI writes of the two users.
- After a drive, the Feed shows one card: homes passed, homes saved.

### 9.5 Raw data explorer (Data)

The explorer shows and edits all data tables. It reads the Postgres catalog. It has no code for a specific table.

Read path:

1. It lists the tables of `core`, `jobs`, `ops` and `legacy`. The `auth` schema is not visible. Users and tokens are in Settings.
2. Each table has a Tabulator grid with server-side pages, sort, a filter for each column and a text search.
3. A foreign key is a link to the parent row. A JSONB value shows as a tree. A geometry shows on a small map.
4. Each table with a geometry has a "Show on map" button.
5. A SQL tab runs one read-only query with the role `scout_readonly`.
6. Each table has a CSV export and a GeoJSON export.

Write path:

1. The explorer connects with the role `scout_explorer`. It edits only a table with a primary key.
2. It builds each statement from catalog names with quoted identifiers and bound values.
3. Each column type has its own input: switch, number, date, list, JSON editor, latitude and longitude.
4. It refuses an edit if the row changed after the user opened it.
5. Each edit adds the field to `locked_fields` and writes one audit row.
6. The "Remove" action hides the row. The Audit tab has an "Undo" button for each change.
7. The `legacy` tables and the `jobs` run history are read-only.

Roles: the admin edits all visible tables. The member edits the `core` content tables.

The explorer and the MCP tools use the same service functions for read, add, update and hide.

### 9.6 Compare view and Utah decision support

The Compare view uses free public data and the app's own listing table.

| Part | Content | Source |
|---|---|---|
| Area picker | Two to four areas. The default is Southeast Boise and one Utah group. | `core.area` |
| Market | Median sale price, sale price for each square foot, inventory, months of supply, days on market, price cuts. A trend chart from 2012. | Redfin Data Center files (monthly), with Zillow and Realtor.com files as a second view |
| Same budget | The user gives a price range and a bed count. Each area shows the count of active listings, the median size and sample cards. | `core.listing` |
| Daily life | Count of places for each kind in the area. Events in the next 30 days. | `core.place`, `core.event` |
| Air and climate | Days in each air quality class for each year. Monthly normals. | EPA files, AirNow, Utah DAQ |
| Hazards | Flood, earthquake, wildfire and winter weather ratings. | FEMA data |
| Cost | State income tax and a property tax estimate, each with the label "estimate". | Rules in `core.metric_def` |
| Split map | Two map panels with the same scale. One measure colors the area polygons. | `core.area_metric` |

Rules:

- Each value shows its period and its source. The app does not mix sources in one chart line.
- The Utah area is in three metro areas in the market files. The app compares counties, cities and ZIP codes, not metro numbers.
- The Redfin files state no license. The Redfin loader is one provider row that the owner can disable. The view then uses the Zillow and Realtor.com files.

Utah decision layers come from free public sources that the worker imports into PostGIS:

1. City limits, ZIP codes, school districts and Salt Lake City districts (UGRC and the city).
2. TRAX and FrontRunner stations and lines (UTA map services).
3. Fault rupture zones, liquefaction classes, FEMA flood zones and the wildfire boundary.
4. Air stations with the hourly value (Utah DAQ).
5. Parcel facts for one listing by point query on the UGRC parcel layer, stored one time.

The worker writes the result for each listing into `core.listing_context`. The AI can then answer this example question with one query:

> Show homes below 700,000 USD with low liquefaction hazard, outside the wildfire boundary, less than one mile from a TRAX station.

The Boise side uses only sources that cover the two regions with one method, such as FEMA and AirNow. The Utah-only layers show on the Utah map.

### 9.7 Frontend stack

| Part | Selection |
|---|---|
| Framework | SvelteKit in single-page mode (`adapter-static`), Vite, TypeScript |
| Map | MapLibre GL JS 6, a release later than 2026-10-22, used directly |
| Basemap | OpenFreeMap public tiles (Liberty style). Cost 0 USD. No key and no account. |
| Standby basemap | One Protomaps PMTiles file for Utah and Idaho (953 MB, measured) on the server disk. One setting changes the map to it. |
| Point layers | GeoJSON from FastAPI with gzip and an `ETag`. MapLibre clusters and heat layer. |
| Data grid | Tabulator 6 |
| Assets | The build contains the map library, the fonts and the icons. The page loads no script from a CDN. |
| Security headers | A Content-Security-Policy. Components escape all text. |
| Design | The current design tokens, with scales for type, space and layers, and corrected contrast |

The reason for the standby basemap: the OpenFreeMap terms say that the service can stop at any time without notice.

---

## 10. Mobile

**Decision:** build one web app as an installable PWA first. Then put the same web app in a Capacitor 8 shell for the iPhone and for Android. The car screens get small native parts.

**Reason:** one code base serves the web, the iPhone and Android. One person maintains it. The PWA gives the iPhone an app in Phase 1 with no fee.

### 10.1 iPhone design

| Step | What his wife gets | Needs |
|---|---|---|
| PWA (Phase 1) | The app on the Home Screen from Safari, "Add to Home Screen". Map, Feed, Compare, Drive mode while the app is visible. | Nothing. No Apple account. |
| Web Push (Phase 2) | Alerts on the locked phone. | iOS 16.4 or later. The app must be on the Home Screen. |
| Capacitor shell (Phase 7) | An app from TestFlight. APNs push. Position in the background. | Apple Developer Program, 99 USD each year. Xcode on the owner's Mac. |
| Live Activity (Phase 8) | The nearest listing on the CarPlay screen while Drive mode runs. | iOS 26 or later, a car with CarPlay, a small Swift widget extension. |

Rules for the iPhone shell:

1. Distribute with TestFlight internal testing. His wife is an App Store Connect user. No device registration is necessary.
2. Each TestFlight build stops after 90 days. The app sends the admin a reminder at day 60.
3. The shell loads the web app from `app.scoutguide.net` (`server.url`), with a local error page. A UI change then needs no new build.
4. Capacitor documents `server.url` as not intended for production. The owner accepts this for a private app.
5. If a build expires, the PWA at the same address continues to work.
6. No CarPlay app. No CarPlay category fits a listing browser, and Apple would probably refuse the request.

### 10.2 Android design

| Step | What the owner gets | Needs |
|---|---|---|
| PWA (Phase 1) | The app from Chrome, with Web Push in Phase 2. | Nothing |
| Capacitor shell (Phase 7) | An app from Google Play internal testing. FCM push. Position in the background. | Google Play developer account, 25 USD one time. A free Firebase project. |
| Car module (Phase 8) | Scout Guide on the Android Auto screen. Section 10.4. | The same Play account |

Rules for the Android shell:

1. A new Capacitor Android project replaces `scout/android`. The package name is new, for example `net.scoutguide.app`.
2. Google Play internal testing is the only Android channel. Android Auto accepts a template app only from a trusted store.
3. The build targets API level 36. Google Play requires this since 2026-08-31.
4. Do not promote the build past the internal track. Other tracks start a car review.
5. Use Play Console one time or more each 180 days. Complete the contact email and phone check in Play Console. Google can close an inactive account.
6. Remove the old APK 1.5 from the phone. This also removes the old push service and the old WebSocket client.

### 10.3 Drive mode ("drive with me")

Drive mode is the current Window Shop function with a new data path.

What the screen shows (phone in a mount, portrait):

- The top part is the map. It follows the GPS position with the direction of travel up.
- The bottom part has three or four large tiles for the nearest homes for sale.
- Each tile shows the price, beds, baths, size, days on market, the distance, and an arrow for the side of the street.
- A "new" mark or a "price change" mark shows on a tile when it applies.
- Each tile has two large buttons: Save and Not for us. A third button adds a photo from the camera.
- A chip row can add one more layer, for example coffee shops.

How it works:

1. A tap on "Drive" asks for the location permission and starts the position watch.
2. The app holds a screen wake lock. The screen stays on.
3. The browser already has all active listings of the region. It finds the nearest listings with no server request.
4. The app prefers listings ahead of the car within 800 m. The distance is a proposal.
5. The tile set changes only when the set of nearest listings changes.
6. An optional spoken alert reads one line through the car speakers: side, distance, price, beds and baths. This is not verified in the iPhone web view.
7. The app records each home that the car passes within 60 m in `core.drive_pass`.
8. A tap on "Stop" ends the position watch and releases the wake lock.
9. After the drive, the Feed shows the homes passed and the homes saved.

Why this fits the missing photos: the couple sees the house itself. The tile gives the facts that the street does not show.

Background use (Capacitor shell, Phase 7):

- A background location plugin keeps the position when the phone has a locked screen or a navigation app is in front.
- Native code calls `GET /api/near` with a device token. It does not depend on JavaScript timers.
- The phone shows a local notification for a new nearest home, with a maximum of one each minute.

Safety rule: the passenger operates the phone. The driver does not touch it. The owner must read the Utah and Idaho phone statutes before the first drive.

### 10.4 Android Auto design

The owner remembers a method that runs any app in Android Auto. That method needed the removal of an official app and the install of a special APK.

What that method most probably is (confidence: medium): a screen-mirror app such as Screen2Auto, from the unofficial store AAAD. The AAAD procedure removes the Android Auto updates and installs an older Android Auto APK. A second match is Fermata Auto with the installer KingInstaller.

Facts about that method in 2026:

- Android Auto updates stopped these apps in June, August and October 2026.
- They work on some phones and fail on others.
- An older Android Auto version has no current security updates.
- Google prohibits this type of app.

**Decision: build the official path as the product. Run the unofficial path as one short experiment.**

Product: a point-of-interest (POI) template app.

| Part | Design |
|---|---|
| Code | A Kotlin `CarAppService` in the Android shell. Car App Library 1.7.0. Category POI. |
| Screen 1, Nearby | `PlaceListMapTemplate`. Android Auto draws the map with the car position and a marker for each home. A list of a maximum of 6 rows: price, beds, baths, street, distance. |
| Screen 2, Layers | Homes, events, coffee, campgrounds. One layer is active. |
| Screen 3, Detail | Four rows: price, address, size, status. Actions: Navigate and Save. |
| Data | `GET /api/near` when the car moved 150 to 300 m (estimate). The same endpoint serves the phone. |
| Navigate | The app gives the destination to Google Maps on the car screen. |
| Alerts | A car notification for a new home that matches a saved search. Maximum one each minute. |
| Install | Google Play internal testing. The Android Auto "Unknown sources" option does not apply to template apps. |

Limits of the product: Android Auto draws the UI. The car screen shows a list and a map, not the Scout web UI. It shows no photos and no price labels on the map.

One test decides the list update. If `isAppDrivenRefreshEnabled()` returns false in the owner's car, the list updates with the refresh button and the notifications.

Experiment (one hour, parked car, no product code):

1. Install Fermata Auto with KingInstaller. Do not install an older Android Auto version.
2. Open `https://app.scoutguide.net` in the Fermata browser on the car screen.
3. Check three items: the page loads, the page gets the GPS position, touch input works.
4. Record the result. If all three pass, the web app gets a wide layout for a car screen.
5. Do not make a function depend on this path. An Android Auto update can stop it on any day.

The iPhone gets the Live Activity from section 10.1. A phone in a mount with Drive mode works in each car and is the base for the two phones.

### 10.5 Push design

1. One function, `notify(user, title, body, link)`, sends to each subscription of the user.
2. `ops.push_subscription` holds the type: `webpush`, `apns` or `fcm`.
3. Phase 2 uses Web Push for the two phones. Phase 7 adds APNs and FCM for the shells.
4. Each alert has a link that opens the map at the record.
5. Each alert is also a row in the alert list of the app.

Alert types:

- A new home for a saved search.
- A price change or a status change on a saved home.
- A saved event on the next day.
- System alerts for the admin: provider blocked, budget at 80%, old backup, TestFlight day 60.

---

## 11. Email

**Decision:** use Purelymail with one account for `scoutguide.net` and four mailboxes. Cloudflare stays the DNS host. Remove the mail client in the app, the Worker and the D1 store.

**Reason:** it gives full mailboxes that work in a phone mail app, for about 0.83 USD each month. It adds no container, and the home IP address never contacts a recipient mail server.

### 11.1 Mailboxes

| Mailbox | User | Access |
|---|---|---|
| One address for the owner (name not decided) | The owner | Phone mail app with IMAP (`imap.purelymail.com:993`) and SMTP (`smtp.purelymail.com:465`). Web mail. |
| One address for his wife (name not decided) | His wife | iPhone Mail app with IMAP and SMTP. Web mail. |
| `scout@scoutguide.net` | The app only | The worker sends alert mail by SMTP submission. |
| `alerts@scoutguide.net` | The app only | The worker reads it by IMAP. Listing portals send saved-search alerts to it. |

Rules:

- Each personal mailbox has two-factor authentication. Each mail app uses an app password.
- The app holds no credential for a personal mailbox.
- The AI tools have no access to mail.

### 11.2 DNS for `scoutguide.net`

One DNS name can use only one mail provider. Cloudflare Email Routing must stop on `scoutguide.net` first.

| Type | Name | Value |
|---|---|---|
| MX | `@` | `mailserver.purelymail.com` |
| TXT | `@` | `v=spf1 include:_spf.purelymail.com ~all` |
| TXT | `@` | The ownership value from the Purelymail portal |
| CNAME | `purelymail1._domainkey`, `purelymail2._domainkey`, `purelymail3._domainkey` | `key1.dkimroot.purelymail.com`, `key2...`, `key3...` (DNS only) |
| CNAME | `_dmarc` | `dmarcroot.purelymail.com` (DNS only) |

Remove these records if they exist:

- The Cloudflare Email Routing MX, SPF and DKIM records.
- The `scout._domainkey` record.
- The Resend records.
- Each SPF text that contains the home IP address.

### 11.3 Mail path of the app

Alerts to the couple:

1. Push is the primary alert path.
2. The worker also sends mail from `scout@scoutguide.net` for two cases: a daily summary and a change on a saved home. Each user can disable each case.
3. Each send writes one `ops.mail_log` row with the provider reply.
4. A temporary failure tries again after a delay. The app has no second send path.

Listing alert emails (a free supplement, Phase 9):

1. The couple creates saved searches at the listing portals with the address `alerts@scoutguide.net`.
2. The worker reads the mailbox by IMAP each 5 minutes.
3. The worker stores the raw message in `core.raw_record` before the parse step. The `Message-ID` is the duplicate key.
4. One parser for each sender reads the address, the price and the type of signal: new listing, price change or open house.
5. The worker matches the address to a listing by `property_key`. It writes a `core.listing_event` row and a Feed item.
6. **The server never opens a link in the mail.** The links are tracking links. A request from the server is portal traffic from the home IP address.
7. A parse failure is a row with a status, not a lost message.

These signals fill two RentCast limits: open houses, and price changes between two weekly refreshes.

### 11.4 Migration sequence

1. Record the live DNS records for `scoutguide.net` and `iamjason.net`. Record which domain has Email Routing enabled.
2. Export the D1 messages if the owner wants the old mail.
3. Create the Purelymail account, the domain and the four mailboxes.
4. Add the ownership record and the three DKIM records. These do not change the mail flow.
5. Disable Email Routing. Add the MX record immediately. Replace the SPF record. Add the DMARC record. Do this step at a quiet time.
6. Send test mail in the two directions for each mailbox, with Gmail and one other provider.
7. Add each personal mailbox to the phone mail app.
8. Test delivery for two weeks before the couple moves important accounts.
9. Remove the Worker, its route, its secret and the web inbox host. Remove the D1 database only after a good export.

### 11.5 Known weak points and the fallback

- Purelymail is a small company with a recent owner change and six status notices in 12 months.
- The iPhone Mail app shows new mail after a delay, not immediately.

**Fallback: Fastmail Duo, 8 USD each month with yearly payment.** Select it if one of these conditions is true:

- The addresses become the primary addresses for a bank or a lender.
- Immediate push on the iPhone is necessary.
- The two-week test fails.

A mail server at home is not viable. It needs an open port 25, a clean static address and reverse DNS.

---

## 12. Security and backups

**Decision:** authentication is always on, the database has five roles, and no secret is in git. A nightly `pg_dump` goes to the Unraid array and to Cloudflare R2.

**Reason:** the current system is fail-open in many places. The new system must be public for the AI apps, so each default must be closed.

### 12.1 Authentication and sessions

1. The code has no switch that disables authentication. The app refuses to start without its required keys.
2. A session is a random token in a table: hash, user, device label, created time, last-seen time, revoked flag. This gives logout and a device list.
3. The session cookie is `HttpOnly`, `Secure` and `SameSite=Lax`, for the host `app.scoutguide.net` only.
4. Login needs a password and TOTP. The app encrypts the stored TOTP secret. Each user has recovery codes.
5. Login, TOTP, `/authorize`, `/token` and `/register` have a rate limit in the app and a Cloudflare rate limit rule.
6. Only two roles exist: admin and member. The rebuild removes the roles editor.
7. Each route has a permission dependency, also the live stream. No authorization logic is in HTTP middleware.
8. The phone shells use a device token with one narrow scope for `GET /api/near`.
9. CORS permits only the app origin.

### 12.2 Secrets

1. Secrets are only in `/mnt/cache/appdata/scout/.env` with file mode 600. The file holds these values:
   - The database passwords, the session key and the TOTP key.
   - The API keys and the mail app passwords.
   - The tunnel token and the push keys.
2. The `worker` container gets its API keys as environment variables. It has no right on the `auth` schema.
3. The app has no secret table and no secret UI. An AI tool cannot read or write a secret.
4. Replace each value that was in git or in a default: the CAPTCHA token, the JWT signing secret and the database password.
5. gitleaks runs in CI on the full history.
6. The owner keeps a copy of the `.env` file in a password manager.

### 12.3 Network and containers

1. No container publishes a host port. The router forwards no port. Remove forwards for 8443, 5678 and 8080 if they exist.
2. The `db` container is only on the internal `data` network.
3. The `worker` container listens on no socket.
4. Each image has an exact base digest, a user that is not root and a health check.
5. The server requests no URL that a user or an AI supplies. This removes the SSRF defects.
6. The web app has a Content-Security-Policy and loads no third-party script.

### 12.4 Old exposures to close

| Item | Action |
|---|---|
| Old compose file | Rename it. Disable the Unraid start setting for the old containers. |
| Cloudflare Worker and its web inbox | Remove them in the mail migration. The Worker still runs at Cloudflare today. |
| Old API tokens | Do not move them. |
| Old Android APK | Remove it from each phone. |
| Old host names (`n8n`, `mcp`, private names on port 8443) | Remove the DNS records and the tunnel rules. |
| Old documents (`scout-claude-code-build-prompt.md`, `PROGRESS.md`) | Move them to an archive folder with a note that this plan replaces them. |

### 12.5 Backups

1. Each night, a script on the Unraid host runs `pg_dump -Fc` and `pg_dumpall --globals-only` inside the `db` container.
2. The script writes the files and an archive of the `media` folder to an array share.
3. The script checks the dump with `pg_restore --list`.
4. The script encrypts the files and copies them to a Cloudflare R2 bucket with rclone. Estimate: about 1 GB of the free 10 GB.
5. The script keeps 7 daily, 4 weekly and 6 monthly files.
6. The script writes one `ops.backup_log` row. The app shows a warning if the newest row is older than 36 hours.
7. One time each quarter, restore the newest dump into an empty database and compare the row counts.
8. The script is in the repository. The Unraid schedule only calls it.

The full dump of the old database stays as the permanent archive.

### 12.6 Quality gates

- CI runs the tests, builds an empty database from the migrations, builds the web app and builds the image.
- Tests exist first for these parts: off-market rules, the egress budget, the OAuth flows, the permission catalog and the SQL builder of the explorer.
- A deploy is an image build with a version, then `docker compose up -d`. No person copies files into a container.

---

## 13. Build phases

**Decision:** build in nine phases in the sequence below. Phase 1 has no worker container, so the server sends no data request at all.

**Reason:** each phase ends with a system that the couple can use. The sequence gives the daily situations of section 0.2 first and the optional car screens last.

Do not start a phase before the checks of the phase before it pass.

### Phase 1: the map is online again, with no worker

Goal: a usable, safe app at `app.scoutguide.net` with the data that the database holds now. The system sends no outbound data request.

Work:

1. Do the protection steps of section 4.1 and the checks of section 12.4.
2. Check the reputation of the home IP address (section 6.6).
3. Start the five owner tasks that cost nothing:
   - The Gemini "Custom apps" check.
   - A RentCast free account.
   - The URE question.
   - A Ticketmaster key.
   - The message to the Utah Cultural Alliance.
4. Create the new repository layout, the image and the compose file with `db`, `app` and `cloudflared`.
5. Create the new database, the migrations and the `legacy` copy. Run the data migration.
6. Load the area polygons from seed files in the repository. A script on the owner's Mac makes these files one time.
7. Build authentication, sessions and the two roles.
8. Build the web app shell with these parts:
   - The Map with the layers Homes (Boise archive), Camp and Areas.
   - The result list, the detail view, notes and marks.
   - The Feed with history items.
   - The read-only Data explorer.
   - A search field that finds only Scout records in this phase.
9. Add the PWA manifest, the icons and the install hint for the iPhone.
10. Put the standby basemap file on the server.
11. Install the backup script.

Acceptance checks:

1. An automated test calls each API route with no session. Each route returns 401. The live stream also returns 401.
2. The two users authenticate on the two phones. The iPhone has the app on the Home Screen.
3. The `legacy` row counts equal the live profile: 13,132 listings, 626,060 snapshots, 3,652 campgrounds, 2,586 events, 4,414 news items.
4. The map shows 3,652 campgrounds and the archived Boise listings. The explorer shows each `core` and `legacy` table.
5. `docker ps` shows the Scout containers `db`, `app` and `cloudflared` only. The old compose file cannot start.
6. A 24-hour DNS capture from the Scout Docker networks shows only Cloudflare names.
7. No container has a published port. The router forwards no port to the server.
8. The backup log has a row that is less than 36 hours old. A restore test passes the row counts.
9. The map with the full layer loads on the two phones over a mobile network. Target: 3 seconds or less (proposal).
10. CI is green. gitleaks finds no secret.

### Phase 2: current listings and Drive mode

Work:

1. Add the `worker` container, the egress gate, the provider table, the queue and the Jobs page.
2. Run the RentCast test of section 5.4. Then enable the RentCast schedules.
3. Build the listing upsert with change-only history, the complete-pull flag and the off-market rules.
4. Build saved searches, Web Push and the alert list.
5. Build Drive mode for a visible app, with the drive log.

Acceptance checks:

1. The RentCast counts for Salt Lake County and Davis County are 85% or more of the Realtor.com basis. If not, stop and decide on the fallback.
2. The request counter equals the count in the RentCast account. A test with a budget of 1 request stops the job with the status "budget".
3. A second refresh with no changes writes 0 `listing_event` rows.
4. A simulated failed page gives `complete = false`. No listing changes to off market.
5. `ops.http_log` has only hosts from the provider table. A direct request to `www.redfin.com` from the `worker` container fails inside the server. No packet goes to Redfin, because the name maps to an address that does not route.
6. "Pause all" stops each job in one minute.
7. A new listing for a saved search gives a push alert on the two phones.
8. A 20-minute drive with each phone passes: the tiles update, the screen stays on, "Stop" ends the position watch, the Feed shows the drive.
9. During that drive the app sends no listing request to the server.

### Phase 3: AI access for Claude and Gemini

Work:

1. Build the OAuth server and the 18 MCP tools.
2. Build the audit log and the write path with locked fields.
3. Add edits to the Data explorer.
4. Add the "AI connections" list to Settings.

Acceptance checks:

1. `curl -sI https://app.scoutguide.net/mcp` returns 401 with the `WWW-Authenticate` header and no redirect.
2. The MCP Inspector and the checklist from Anthropic pass against the public URL.
3. The owner calls one read tool and one write tool from the Claude Android app.
4. His wife calls one read tool and one write tool from the Gemini iPhone app.
5. `ops.audit_log` shows two users and two clients. The new rows show "added by" in the app.
6. A member token cannot call `request_refresh`. `query_data` cannot read an `auth` table and cannot write.
7. Write number 31 in one hour gets a refusal.
8. After "Revoke" in Settings, the next tool call returns 401.
9. A field that a person edited keeps its value after the next data pull. "Undo" restores the old value.

### Phase 4: mailboxes and the app mail path

The owner can do this phase in parallel with phases 2 and 3.

Work: section 11.4, the send function with the mail log, the daily summary.

Acceptance checks:

1. Each personal mailbox sends and receives in the phone mail app.
2. A message to Gmail passes SPF, DKIM and DMARC.
3. The two-week delivery test has no lost message.
4. The app sends a test alert from `scout@scoutguide.net`. The mail log shows "sent".
5. The Worker, the web inbox and the old DNS records do not exist. No SPF record has the home IP address.

### Phase 5: places, events and news

Work:

1. Build the Overture loader, the OpenStreetMap loader, the match job and the alcohol flags.
2. Build the two event jobs and the dedupe step.
3. Build the RSS job.
4. Add the place layers and the event layer to the map.
5. Add the "Open in Google Maps" link. Then add the Places UI Kit.

Acceptance checks:

1. Salt Lake Valley has 12,000 to 14,000 filtered places in the four target groups. The measured basis is about 13,100.
2. A sample of 100 places has 85 or more real, open places. The threshold is a proposal.
3. The Events layer shows one pin for each series. A test set of known duplicates merges correctly.
4. Ticketmaster returns events for Boise. The purge job removes Ticketmaster data 30 days after an event.
5. The Feed shows news from five or more feeds for each region.
6. A test batch of 100 Google ID requests shows a charge of 0 USD before the full match run.
7. The Places UI Kit shows a rating in the web app and in the phone browser. If not, the link stays as the method.

### Phase 6: Compare view and Utah decision layers

Work: the market file loaders, the metric tables, the overlay imports, `listing_context`, the Compare view, the context filters in the map and in MCP.

Acceptance checks:

1. The Compare view shows Southeast Boise next to a Utah group. Each value shows a period and a source.
2. Each active Utah listing has a flood zone, a liquefaction class, a wildfire flag and a rail distance.
3. The example question in section 9.6 returns results from one `search_listings` call.
4. The map shows the credit text of each source.
5. All imports together use fewer than 2,000 requests each month (estimate).

### Phase 7: phone shells

Work: Apple Developer Program, Xcode, Capacitor iOS and Android projects, APNs and FCM, the background location plugin, device tokens, TestFlight, the Google Play internal track.

Acceptance checks:

1. His wife installs the app from TestFlight. The owner installs the app from the Play internal link.
2. A push alert arrives on each locked phone.
3. With a navigation app in front, Drive mode sends a notification for a new nearest home.
4. A UI change on the server shows in the two shells with no new build.
5. The Android build targets API level 36.
6. The day-60 reminder exists. The PWA still works when a shell is absent.
7. No phone has the old APK.

### Phase 8: car screens

Work: the Android Auto car module, the Fermata experiment, the iPhone Live Activity.

Acceptance checks:

1. The car module passes on the Desktop Head Unit.
2. In the owner's car, the Nearby screen shows a maximum of 6 homes with distances. "Navigate" starts Google Maps.
3. The test shows which list update method the car supports: automatic refresh, or the refresh button with notifications.
4. The app sends a maximum of one car notification each minute.
5. The result of the Fermata experiment is on record.
6. If his wife's car has CarPlay, the Live Activity shows the nearest home on the CarPlay screen.

### Phase 9: optional upgrades

Each item has a gate. Do an item only when its gate is open.

| Item | Gate | Acceptance check |
|---|---|---|
| URE IDX feed for Utah | A Utah agent sponsors the app, URE approves, the fee fits the budget | The Utah map shows photos and Under Contract status. The card shows the MLS text. RentCast uses 50 or fewer requests each month. |
| Listing alert emails | Phase 4 is complete | A test alert mail gives one `listing_event` row. The request log shows no request to a portal. |
| Drive-time bands | The owner wants them | Fewer than 100 isochrone requests on a free plan give a band for each listing. |
| PurpleAir sensors | The owner wants air detail for each neighborhood | The cost stays below 11 USD each month (estimate). |

---

## 14. Monthly cost

**Decision:** spend the monthly budget on listing data only. Keep each other part at zero or near zero.

**Reason:** this agrees with the owner's budget decision. Listing data is the one part that has no free source of sufficient quality.

### 14.1 Answers to the owner's question

- **Do map tiles cost money? No.** The basemap uses the OpenFreeMap public tiles at 0 USD, with no account. The standby basemap is a file on the server at 0 USD. In the car, Android Auto draws its own map.
- **Does email cost money? Yes, a small amount.** Full mailboxes on `scoutguide.net` cost about 0.83 USD each month (10 USD each year at Purelymail). The domain, Cloudflare DNS and the app's alert mail add no cost. No free option gives full mailboxes with IMAP on a custom domain.

### 14.2 Cost table

| Item | Monthly cost | Type | Note |
|---|---|---|---|
| RentCast listing data, Utah area and Boise | 34 to 40 USD | Estimate | The request counter stops at 300 requests, which is 50 USD. |
| Apple Developer Program | 8.25 USD | Fact | 99 USD each year. The owner accepted it. Starts in Phase 7. |
| Purelymail mailboxes | 0.83 USD | Fact | 10 USD each year for the account. |
| Map tiles | 0 USD | Fact | OpenFreeMap. Standby file on the server. |
| Places, events and news sources | 0 USD | Estimate | Overture, OpenStreetMap, Ticketmaster, NowPlayingUtah, RSS. Google stays inside its free limits. |
| Utah layers and comparison data | 0 USD | Fact | Public sources. |
| Cloudflare Tunnel, DNS, R2 backups | 0 USD | Estimate for R2 | About 1 GB of the free 10 GB. |
| Push (Web Push, APNs, FCM) | 0 USD | Fact | |
| MCP access from Claude and Gemini | 0 USD added | Fact | The Google AI Pro plan exists already. A free Claude account permits one custom connector. |
| **Total each month** | **about 43 to 49 USD** | Estimate | Listing data is 34 to 40 USD. All other items are 9.08 USD. |
| Google Play developer account | 25 USD one time | Fact | For the Android app and Android Auto. |

If the URE license arrives, the listing cost changes to the URE fee. That fee is not verified: third-party pages report 10 to 25 USD each month, plus 50 USD one time. RentCast for Boise then fits in the free 50 requests.

### 14.3 Options that cost more (not selected)

| Option | Cost | Flag |
|---|---|---|
| RentCast Foundation plan (daily full refresh) | 74 USD each month | More than the budget |
| RentCast, two full refreshes each week plus the daily query | About 60 USD each month (estimate) | More than the budget |
| HasData Startup | 59 USD each month with monthly payment | More than the budget |
| Intermountain MLS feed for Boise | 100 USD each month | More than the budget |
| Fastmail Duo (mail fallback) | 8 to 10 USD each month | Inside the budget, but not near zero |
| Unblocker API for a protected site | 0 to 30 USD each month (estimate) | Not necessary in this design |
| GreatSchools API | 52.50 USD each month | More than the budget |
| Yelp Places API | 229 USD each month | More than the budget |
| Geoapify paid plan | 59 USD each month | More than the budget |

---

## 15. Risks and unknowns

**Decision:** accept the risks below with the listed controls. Do each check that costs nothing before the first paid step.

**Reason:** the largest risks (listing coverage, Gemini access, the URE license) each have a free test and a defined fallback.

### 15.1 Risks

| # | Risk | Effect | Control |
|---|---|---|---|
| 1 | RentCast coverage in Utah and Idaho is a vendor statement. Nobody tested it. | Missing homes on the map | The free test in section 5.4 before payment. HasData and URE are the next steps. |
| 2 | RentCast has no photos, no open houses and only two status values. | A weaker listing card | Portal links, own photos, the Zillow connector in Claude, alert emails, the URE path. |
| 3 | URE can refuse the license, or the couple has no Utah agent. | No photos from a licensed feed | RentCast stays the source. |
| 4 | "Custom apps" can be absent in the Gemini account. | His wife cannot use Gemini with Scout | The two-minute check in Phase 1. A free Claude account is the fallback. |
| 5 | The app owns OAuth code. Claude is strict about the 401 shape, the `resource` value and a 10-second limit. | AI access fails | Library base class, MCP Inspector, the Anthropic checklist, tests in CI. WorkOS AuthKit is the fallback. |
| 6 | FastMCP 4.x had 22 releases in 11 weeks. | A breaking change | Exact version. The official SDK base class is the fallback. |
| 7 | A Cloudflare bot rule can block Claude or Google. | A 403 that the app did not create | IP Access rules. A test from the real phone apps. |
| 8 | Hostile text in listings, events or news can push an AI to write. | Wrong rows | Typed tools, no removal of rows, rate limits, audit and undo, the "added by AI" mark. |
| 9 | OpenFreeMap can stop without notice. | A blank basemap | The standby PMTiles file and one setting. |
| 10 | The old stack can start again by mistake. | Scrape traffic from the home IP address | Rename the compose file. Disable the Unraid start setting. Remove the old images after Phase 2. |
| 11 | A job loop can spend the listing budget. | Cost above 50 USD | The request counter, the monthly limit and the cost cap in the egress gate. |
| 12 | The MapLibre map can lose its WebGL context or stop after the app returns from the background on iOS. | A map that does not load tiles | One map instance, a rebuild after a context loss, a test on the real iPhone in Phase 1. |
| 13 | Each TestFlight build stops after 90 days. | The iPhone shell stops | The day-60 reminder. The PWA at the same address. |
| 14 | `server.url` is not the documented production method for Capacitor. | A shell with no connection shows an error page | A local error page. The owner accepts this. |
| 15 | Unofficial Android Auto apps stop after updates. | The experiment fails | The product uses only the official template path. |
| 16 | Purelymail is a small provider. | Delayed or lost mail | The two-week test. Old addresses stay as recovery addresses. Fastmail is the fallback. |
| 17 | The Overture data has about 1.85 times the official business count. | Wrong or closed places on the map | The filter, the OpenStreetMap match, the Google ID check, the hide action. |
| 18 | Redfin states no license for its market files. Ticketmaster limits storage. Nobody asked NowPlayingUtah about a daily read. | A source stops | One provider switch for each source. The message to the Utah Cultural Alliance. The purge job. |
| 19 | The lost migrations for `users` and `secrets` exist only in the live database. | Lost schema | The schema dump in section 4.1 before each other step. |
| 20 | The current code has no tests. The rewrite can lose a behavior that the owner uses. | A missing function | The feature list in `docs/rebuild/code/web-js.md` section 3 is the check list for each phase. |
| 21 | One maintainer builds nine phases. | A long project | Each phase gives a usable system. Phases 8 and 9 are optional. |

### 15.2 Facts that nobody verified

- The production values of `SCOUT_AUTH_REQUIRED`, `SCOUT_ORCHESTRATOR` and `SCOUT_SECRET_KEY`. No agent read the `.env` file.
- If the n8n database holds workflows.
- If the cause of the restrictions at Amazon was the scrape traffic. The timeline supports it. No source proves the mechanism.
- If the free RentCast plan needs a payment card.
- If the Google Places UI Kit works in a Capacitor web view.
- If the spoken alert works in the iPhone web view.
- If JavaScript in the iPhone web view continues to run during a background location session.
- If Android Auto in the owner's car supports an automatic list refresh.
- The font files and the sprite files that the standby basemap style needs.
- The recurring URE license fee and the URE rule for AI access.
- The exact RSS feed addresses for local news in the two regions.
- A dark map style for the dark theme.

### 15.3 Questions for the owner

1. Which names do the two personal mail addresses get?
2. Does `iamjason.net` also need mailboxes? One Purelymail account can hold the two domains.
3. Does his wife's Gemini account show "Custom apps" under Settings? Is Keep Activity on?
4. Does the couple have a Utah agent who can sponsor a URE license?
5. Does the Boise listing pull include only the city of Boise, or also Meridian and Eagle? Each added city adds about 1 to 2 requests for each refresh (estimate).
6. Is West Haven in the Utah area? It is west of Ogden, not south of it. This plan excludes it.
7. Which iOS version does the iPhone have, and does his wife's car have CarPlay?
8. Which Android phone, Android version and car does the owner have? Is Android Auto wired or wireless?
9. Which app did the owner see for Android Auto: Screen2Auto, Fermata, or a different one?
10. Can the member role edit records in the Data explorer? This plan says yes for `core` content tables.
11. Does the owner want the old mail from the D1 store in the new mailboxes?
12. Does the owner accept the identity check for a Google Play developer account?
