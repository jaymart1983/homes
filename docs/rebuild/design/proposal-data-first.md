# Scout Guide rebuild: architecture proposal (data platform first)

Date: 2026-11-14.
Lens: the database is the product. The UI, the MCP server, the phone apps and the jobs are clients of one canonical data model.
Status: proposal. This document changes no code.

Inputs: the 13 code reports in `docs/rebuild/code/`, the 15 research reports in `docs/rebuild/research/`, and the owner decisions of 2026-11-14.
Where a verifier corrected a research claim, this proposal uses the correction.
Each number with the word "estimate" is not a measured value.

## 0. Short answers for the owner

| Question | Answer |
|---|---|
| Do map tiles cost money? | **No.** The map uses MapLibre with the free OpenFreeMap tiles. The cost is 0 USD each month. A free backup tile file (953 MB, measured) is on disk from the start. |
| Does email cost money? | **Yes, a small amount.** Full mailboxes on `scoutguide.net` cost 10 USD each year at Purelymail (about 0.83 USD each month). The domain and Cloudflare DNS add no cost. No free option gives full mailboxes with a phone mail app. |
| What is ntfy? | A small server that sends push messages to a phone app. No phone subscribes to it now. **Remove it.** |
| What is Caddy? | A web server that holds an HTTPS certificate and passes requests to containers. Only the old private port 8443 uses it. Cloudflare Tunnel already does this work for the public address. **Remove it.** |
| How many containers? | Three Scout containers (`db`, `app`, `worker`) and one stock Cloudflare Tunnel connector. The connector holds no Scout code and no data. |
| Which listing source? | The RentCast API for the Utah area and the Boise area. Estimate: 34 USD each month. A hard limit in the app keeps the cost at 50 USD or less. |
| Does the home IP address scrape again? | No. The rebuild has no scraper and no browser. Each data source is a documented API, a public feed or an open data file. |
| Can Scout Guide run in Android Auto? | Yes, as an official Android Auto place app that shows nearby listings on the car map. The third-party mirror method is an experiment only. |
| Total recurring cost | About 43 USD each month (estimate): listing data 34, Apple Developer Program 8.25, mailboxes 0.83. All other parts cost 0 USD. |

## 1. Containers and processes

### 1.1 Decision

Run three Scout containers and one stock tunnel connector.

| Container | Image | Holds | Ports |
|---|---|---|---|
| `db` | `postgis/postgis:16-3.4` (the current image) | One PostgreSQL server. One new database with the schemas `core`, `raw`, `jobs`, `ops`, `auth`. | No host port. |
| `app` | Built from the repository (Python, FastAPI) | Web UI files, REST API, MCP server, OAuth server, raw data explorer, live event stream. It applies the migrations at start. | Port 8000 on a private Docker network only. |
| `worker` | Built from the repository (Python) | All jobs: connectors for listings, places, events, news, market files and reference layers. Mail read and mail send. Push send. Maintenance. | None. It listens on no socket. |
| `cloudflared` | `cloudflare/cloudflared:<exact version>` | The Cloudflare Tunnel connector. One token. No Scout code and no data. | None. Outbound only. |

Reason: Postgres is the only link between `app` and `worker`, so a defect in one container cannot start requests in the other. The connector stays a separate stock image, because a version change is then one line and it cannot reach the database.

The owner prefers three containers. This design has three Scout containers. The tunnel connector is a fourth process. If the owner wants exactly three entries on the Unraid Docker page, put the `cloudflared` binary in the `app` image. The public behavior is the same.

### 1.2 Rules for the containers

1. The `worker` container is the only process that calls a data source.
2. The `app` container never calls the `worker` container. The `app` container writes a job row or an outbox row.
3. All job state, provider state and budget state is in Postgres. A restart loses no state.
4. The `worker` container has no Chromium, no Xvfb, no noVNC and no CAPTCHA relay.
5. One exception exists for the `app` container: address autocomplete calls the Photon server through the same egress module, with a cache table and a rate limit.
6. After a new install, each provider is disabled. The owner enables each provider in the Jobs page.

### 1.3 Networks

| Network | Members | Internet | Purpose |
|---|---|---|---|
| `edge` | `cloudflared`, `app` | Yes | The tunnel reaches the app. |
| `data` (`internal: true`) | `app`, `db`, `worker` | No | Database traffic only. |
| `egress` | `worker` | Yes | The worker reaches the permitted hosts. |

`cloudflared` and `db` share no network. The compose file publishes no host port.

### 1.4 How the public tunnel connects

1. `cloudflared` opens outbound connections to Cloudflare. The router needs no open inbound port.
2. One public host name, `app.scoutguide.net`, maps to `http://app:8000`.
3. Cloudflare holds the HTTPS certificate.
4. The app serves these paths on that one host:
   - `/ui` for the web app.
   - `/api` for the REST API.
   - `/mcp` for the MCP server.
   - `/authorize`, `/token`, `/register` and `/.well-known/*` for OAuth.
5. Cloudflare stops a response that is silent for 125 seconds. Thus each request must answer in less than 100 seconds. Long work is a job.
6. Record the tunnel rules and the DNS records in the repository. They are only in the Cloudflare dashboard now.

### 1.5 What replaces n8n

Plain Python code in the `worker` container replaces n8n.

| n8n function | Replacement |
|---|---|
| Timers | Rows in the table `jobs.schedule`. The Jobs page edits them. |
| Workflow steps | One Python connector class for each source (section 3.6). |
| Retry after an error | The retry rules of the Procrastinate queue library, with a maximum attempt count. |
| Run history | The table `jobs.run`. One row for each run. |
| Manual start | A "Run now" button in the Jobs page. It writes a job row. |
| Enable and disable | The `enabled` switch on each provider and each schedule. |

Before the removal, count the rows in the n8n table `workflow_entity`. Export them as JSON if the count is not zero. The repository holds no workflow file.

### 1.6 ntfy and Caddy in plain words

**ntfy**

- What it is: a small server for push messages. A program sends a short text to a topic. A phone app that subscribes to the topic shows the text.
- What it does now: the backend and the scraper send it copies of alerts. The code reports found no subscriber. The Android app uses its own WebSocket service.
- iPhone fact: a self-hosted ntfy server cannot send to an iPhone directly.
- Decision: **remove**. Web Push, the Apple push service and the Google push service replace it at no cost (section 10.4).

**Caddy**

- What it is: a web server that stands in front of an app. It holds an HTTPS certificate and passes each request to the applicable container.
- What it does now: it serves six private host names on port 8443 for Tailscale and the home network. The public address does not use it.
- Decision: **remove**. Cloudflare Tunnel holds the certificate and passes requests to the app. The old Android APK stops when Caddy stops. The rebuild replaces that APK.

## 2. Backend stack and code structure

### 2.1 Decision

| Part | Decision | Reason |
|---|---|---|
| Language and framework | Python 3.12 and FastAPI, one process for UI files, REST, MCP and OAuth | The current code already has this shape, and it fits three containers. |
| Database access | psycopg 3 with raw SQL. No ORM. | Procrastinate needs psycopg 3. One driver is simpler than two. Raw SQL fits a catalog-driven explorer. |
| Migrations | dbmate with plain SQL files and `schema.sql` in git | The repository cannot build the database now. dbmate gives a ledger, a lock and a schema file. |
| Job queue | Procrastinate for claim, lock, retry and periodic start. Scout tables for policy: `jobs.provider`, `jobs.schedule`, `jobs.run`. | The old hand-written queue had 13 defects in exactly these mechanics. No library supplies a request budget, so Scout keeps that part. |
| MCP | FastMCP 4.x with an `OAuthProvider` subclass and Postgres storage | It supplies the OAuth routes and metadata. Scout writes only storage methods, the login page and the consent page. |
| Typed models | Pydantic models, one module for each domain. REST and MCP use the same models and the same service functions. | One code path for the UI, the explorer and the AI. |
| Live updates | The worker sends Postgres `NOTIFY`. The app listens and sends server-sent events to authenticated clients. | The worker and the app share no memory. |

Version rule: pin each dependency to an exact version. Select a release that is 14 days old or more at build time. Procrastinate 3.11.0 was 3 days old and FastMCP 4.2.0 was 1 day old on 2026-11-14.

### 2.2 Repository layout (new)

```
scout/
  db/migrations/            dbmate SQL files, schema.sql
  scout/                    one Python package, used by app and worker
    core/                   domain services: listings, places, events, areas, notes, feed
    ingest/                 connector framework: run, raw store, resolve, merge, reconcile
    connectors/             one module for each source
    egress/                 the only module that opens outbound connections
    jobs/                   Procrastinate tasks, schedule reconcile, provider policy
    explorer/               catalog reader, typed row read and write, audit
    mcp/                    tool definitions, OAuth storage, call log
    api/                    REST routers
    auth/                   users, sessions, TOTP, roles, tokens, secrets
  web/                      SvelteKit single-page app
  mobile/                   Capacitor project (iOS, Android, car module)
  ops/                      compose files, backup script, Cloudflare records
```

One package serves two images. The `app` image and the `worker` image differ only in the start command and the installed extras.

### 2.3 Current code that stays

| Code | Location now | Use in the rebuild |
|---|---|---|
| Route guard factory with an import-time name check | `permissions.py:122-161` | Keep. Replace the permission catalog with a smaller one. |
| Argon2 password hashing and the two `pw_hash` values | `services/auth.py:14-40` | Keep. No password reset is necessary. |
| Hashed API token scheme | `services/auth.py:71-112` | Keep for device tokens and scripts. |
| Last-admin guards | `services/auth.py:157-202` | Keep. |
| TOTP enroll flow with a local QR code | `routers/auth.py:95-114` | Keep. Encrypt the secret. Add recovery codes. |
| Fernet secret store with a write-only API | `services/secrets.py` | Keep. The key becomes a required environment value. |
| Listing filter builder and PostGIS radius patterns | `routers/listings.py:39-125` | Keep in `core/listings`. Use `geom && envelope` for boxes. |
| Two-miss rule for off-market state | `routers/realestate.py:97-131` | Keep the rule. Add a source filter and a complete-pull flag. |
| Overpass client with mirror fallback | `services/overpass.py:48-95` | Keep as the OSM connector. Add a category map. |
| Geocode chain (Census first) | `geocode.py` | Keep. Add the table `ops.geocode_cache`. Remove Nominatim. |
| FEMA flood query, ACS variable list | `area_context.py:16-34`, `census.py` | Keep as reference connectors. Store each result. |
| Market SQL (median by area, price for each square foot) | `services/ai.py:43-57` | Keep in the `compare_areas` service. |
| RSS query, RSS parser, `og:image` expressions | `services/news.py:107-207` | Keep as the news connector. |
| MIME parser `_parse_raw` | `services/mail.py:235-259` | Keep for the alert mail connector. |
| Notification table with the `since_id` call | `notifications.py:74-93` | Keep as the inbox. Add a target user and a read time. |
| Weather service | `services/weather.py` | Keep as a small connector that stores one forecast for each region. |
| Design tokens, map marker styles, card styles | `style.css:1-16` and others | Keep as the start of the new style sheet. |
| Window Shop interaction design | `app.js:1587-1696` | Keep the behavior. Write new code (section 10.5). |

### 2.4 Current code that goes

- The scraper container: Patchright, Xvfb, noVNC, the CAPTCHA relay, the Redfin and Zillow adapters.
- The scheduler task in the API process and the table `scrape_queue`.
- n8n: the service, the router, 7 MCP tools, the Automations tab, the token scope, the parent-domain cookie.
- ntfy and its eight call sites. Caddy and its build.
- The mail client: the Worker, the D1 layer, the Mail tab, the direct SMTP path on port 25.
- The route planner, the leg relay, itineraries and the OSRM calls.
- Collections, pages, the custom scraper registry, research items, Invest, Explore.
- The in-app AI router and AI service. Claude and Gemini replace them through MCP.
- The MCP tools `write_web_file`, `set_secret`, `set_setting`, `create_scraper`, `run_scraper`, `enqueue_scrape` and the current `db_query`.
- The switch `SCOUT_AUTH_REQUIRED` and the hard-coded default signing secret.
- `scout/db/seed.py`. It can erase the listing table.

### 2.5 New code

- The canonical schema and its migrations (section 3).
- The connector framework and the connectors (sections 3.6, 5 and 7).
- The egress module and the request ledger (section 6).
- The raw data explorer (section 9.4).
- The MCP tool set and the OAuth server (section 8).
- The SvelteKit web app and the Capacitor shells (sections 9 and 10).

## 3. Data model

### 3.1 Principles

1. One database is the source of truth. Each client reads and writes through the same service functions.
2. Each canonical row has provenance: its source, its run, its raw records, its actor and its change history.
3. Raw source records are stored before the parse step. A parser correction needs no new request to a source.
4. History is change-only. A pull with no change adds no history row.
5. An edit from a person or from the AI survives the next pull. A hidden row stays hidden.
6. Each link is a foreign key. No link is a text label or a JSONB key.
7. Each status and each category is a controlled value.
8. An area is a polygon, not a point with a radius.
9. Each table and each column has a comment. The explorer and the MCP server show these comments.

### 3.2 Schemas and database roles

| Schema | Content | Explorer | AI SQL tool |
|---|---|---|---|
| `core` | Canonical data: sources, areas, listings, places, events, news, notes, market numbers, reference layers | View and edit | Read |
| `raw` | Raw ingestion records and raw mail messages | View only | No |
| `jobs` | Providers, schedules, runs, the request ledger, the Procrastinate tables | View only. The admin edits providers and schedules in the Jobs page. | Read (not the Procrastinate tables) |
| `ops` | Audit log, MCP call log, notifications, outbox, settings, geocode cache, backup log | View only. The admin edits settings in the Settings page. | Read (audit log and MCP call log only) |
| `auth` | Users, roles, sessions, tokens, OAuth data, encrypted secrets | Not visible | No |
| `public` | PostGIS and `pg_trgm` only | Not visible | No |

| Role | Used by | Rights |
|---|---|---|
| `scout_owner` | Migrations only | Owns all objects. |
| `scout_app` | `app` | Read and write on `core`, `ops`, `auth`, `jobs.provider` and `jobs.schedule`. It can add a job to the queue. |
| `scout_worker` | `worker` | Read and write on `core`, `raw`, `jobs`, `ops`. No right on `auth`. |
| `scout_explorer` | Explorer row functions and MCP row tools | Read and write on `core`. Read on `raw`, `jobs`, `ops`. No right on `auth`. |
| `scout_readonly` | SQL console and the MCP tool `query_data` | `SELECT` only on the tables in the last column above. Statement time limit of 5 seconds. |

No role is a superuser. The explorer cannot show a password hash, because its role has no right on `auth`.

### 3.3 The provenance chain

```
canonical row (core.listing, core.place, core.event, ...)
   |-- source_id, created_by, updated_by, field_source, locked_fields, hidden_at
   |
   +--> raw.record   (each source record that supplied data for the row, with the payload)
   |        +--> jobs.run        (the run: time, request count, cost, result)
   |                 +--> jobs.request_log   (each outbound request of the run)
   |        +--> core.source     (licence, attribution, storage rule)
   |
   +--> ops.audit_log (each field change: actor, time, old value, new value)
```

Actor text format:

| Actor | Format | Example |
|---|---|---|
| Connector | `connector:<source slug>` | `connector:rentcast` |
| Person in the UI | `user:<user id>` | `user:1` |
| AI client of a person | `ai:<user id>:<client>` | `ai:2:gemini` |
| Data migration | `migration:legacy` | |

Standard provenance columns. Each canonical table has this set:

```sql
source_id      smallint    NOT NULL REFERENCES core.source(id),  -- the source that created the row
first_seen_at  timestamptz NOT NULL DEFAULT now(),
last_seen_at   timestamptz NOT NULL DEFAULT now(),
last_run_id    bigint      REFERENCES jobs.run(id),
created_at     timestamptz NOT NULL DEFAULT now(),
updated_at     timestamptz NOT NULL DEFAULT now(),
created_by     text        NOT NULL,              -- actor text
updated_by     text        NOT NULL,              -- actor text
field_source   jsonb       NOT NULL DEFAULT '{}', -- column name -> source id of the current value
locked_fields  text[]      NOT NULL DEFAULT '{}', -- a connector does not replace these columns
hidden_at      timestamptz,                       -- a hidden row does not return at the next pull
hidden_by      text
```

### 3.4 Sources, runs and raw records

```sql
CREATE TABLE core.source (
  id             smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slug           text NOT NULL UNIQUE,   -- 'rentcast', 'overture', 'osm', 'ticketmaster', 'ai-claude', 'user'
  name           text NOT NULL,
  kind           text NOT NULL CHECK (kind IN ('api','feed','file','mail','ai','user','import')),
  provider_key   text REFERENCES jobs.provider(key),   -- null for ai, user and import
  licence        text,
  attribution    text,                   -- the UI shows this text next to the data
  terms_url      text,
  storage_rule   text NOT NULL DEFAULT 'store' CHECK (storage_rule IN ('store','id_only','expire')),
  retention_days int,                    -- for storage_rule = 'expire'
  trust_rank     smallint NOT NULL DEFAULT 50          -- merge priority, a low number wins
);

CREATE TABLE jobs.run (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id       smallint REFERENCES core.source(id),
  schedule_id     bigint   REFERENCES jobs.schedule(id),
  area_id         int      REFERENCES core.area(id),
  kind            text NOT NULL CHECK (kind IN ('pull','reprocess','enrich','import','deliver')),
  requested_by    text NOT NULL,          -- 'schedule' or an actor text
  started_at      timestamptz NOT NULL DEFAULT now(),
  finished_at     timestamptz,
  outcome         text CHECK (outcome IN ('ok','error','blocked','budget','timeout')),
  complete_pull   boolean NOT NULL DEFAULT false,  -- true only if the source returned the full set
  requests_made   int NOT NULL DEFAULT 0,
  cost_usd        numeric(8,4) NOT NULL DEFAULT 0,
  records_seen    int NOT NULL DEFAULT 0,
  records_changed int NOT NULL DEFAULT 0,
  rows_created    int NOT NULL DEFAULT 0,
  rows_updated    int NOT NULL DEFAULT 0,
  rejects         int NOT NULL DEFAULT 0,
  error           text
);

CREATE TABLE raw.record (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id     smallint NOT NULL REFERENCES core.source(id),
  external_id   text NOT NULL,           -- the id that the source uses
  content_hash  bytea NOT NULL,          -- SHA-256 of the normalized payload
  payload       jsonb,                   -- JSON source record, or the arguments of an AI tool call
  payload_text  text,                    -- iCal event, RSS item, CSV row
  source_url    text,
  first_run_id  bigint REFERENCES jobs.run(id),       -- null for a record from a person or an AI
  last_run_id   bigint REFERENCES jobs.run(id),
  mcp_call_id   bigint REFERENCES ops.mcp_call(id),   -- set for a record from an AI tool call
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at  timestamptz NOT NULL DEFAULT now(),
  is_current    boolean NOT NULL DEFAULT true,
  entity_type   text CHECK (entity_type IN ('listing','place','event','news_item','area','ref_feature','market_stat')),
  entity_id     bigint,                  -- the canonical row that this record supplies
  parse_status  text NOT NULL DEFAULT 'ok' CHECK (parse_status IN ('ok','reject','skipped')),
  parse_error   text,
  expires_at    timestamptz
);
CREATE UNIQUE INDEX raw_record_current_ux ON raw.record (source_id, external_id) WHERE is_current;
CREATE INDEX raw_record_entity_ix ON raw.record (entity_type, entity_id);
```

Initial rows of `core.source`:

- Connector sources: `rentcast`, `overture`, `osm`, `nowplayingutah`, `ticketmaster`, `news-rss`, `alert-mail`, and one row for each market file and reference layer source.
- Person and AI sources: `user`, `ai-claude`, `ai-gemini`.
- Migration sources: `legacy-redfin`, `legacy-zillow`, `legacy-osm`, `legacy-recgov`, `legacy-jsonld`, `legacy-news`.

Rules for `raw.record`:

1. Same source, same external id, same hash: update `last_seen_at` and `last_run_id` only. Add no row.
2. Changed hash: set `is_current = false` on the old row and insert a new row.
3. The row is also the source link. A place with data from Overture and OSM has two current raw records.
4. A record that the parser rejects stays, with `parse_status = 'reject'` and the reason. No record is lost silently.
5. Retention: keep each current record. Delete a record that is not current after 180 days (design value).
6. A source with `storage_rule = 'expire'` sets `expires_at`. A daily job deletes expired records and their canonical rows.
7. A large statistics file gets one record for the file (URL, size, hash, period), not one record for each row.
8. The role `scout_explorer` cannot change `raw.record`. Raw data is immutable.

Raw mail has its own table, `raw.mail_message` (message id, sender, received time, raw bytes, parse status). Section 11.3 uses it.

### 3.5 Canonical tables

Each table below also has the standard provenance columns of section 3.3. The SQL is a design sketch, not a tested migration.

**Areas**

```sql
CREATE TABLE core.area (
  id              int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slug            text NOT NULL UNIQUE,          -- 'ut-millcreek', 'id-boise-southeast'
  name            text NOT NULL,
  kind            text NOT NULL CHECK (kind IN ('region','county','city','zip','neighborhood','district','group','custom')),
  region          text NOT NULL CHECK (region IN ('utah','boise')),
  parent_id       int REFERENCES core.area(id),
  geom            geography(MultiPolygon,4326) NOT NULL,
  label_point     geography(Point,4326) NOT NULL,   -- calculated from the polygon
  tz              text NOT NULL DEFAULT 'America/Denver',
  collect         boolean NOT NULL DEFAULT false,   -- connectors pull data for this area
  compare_default boolean NOT NULL DEFAULT false
  -- + provenance columns
);
CREATE INDEX area_geom_gix ON core.area USING gist (geom);

CREATE TABLE core.area_external_id (
  area_id     int NOT NULL REFERENCES core.area(id) ON DELETE CASCADE,
  source_id   smallint NOT NULL REFERENCES core.source(id),
  external_id text NOT NULL,                        -- Redfin 503904, Zillow 269548, Census 1608830
  PRIMARY KEY (source_id, external_id)
);
```

The table replaces `locations`. Initial rows:

| Region | Areas | Polygon source |
|---|---|---|
| Utah | Lehi, 23 municipalities in Salt Lake County, 15 in Davis County, 6 in Weber County south of Ogden. Ogden is not in the set. | UGRC (SGID) municipal boundaries |
| Utah | 9 groups: Salt Lake City, East Bench, Mid Valley, Southeast Valley, Southwest Valley, Lehi, South Davis, North Davis, South Weber County | Union of the member cities |
| Boise | Boise, Meridian, Eagle, Garden City, Star, Kuna | Census place polygons |
| Boise | Southeast Boise (separate entry), Barber Valley next to it, 7 groups of the other Boise neighborhoods | City of Boise neighborhood association polygons |
| Both | ZIP areas and counties for the market files | Census files |

The groups are a proposal from the research. The owner can change a polygon or a group in the explorer.

**Listings**

One row is one home that is or was for sale. A relisted home keeps its row. The history is in `core.listing_event`.

```sql
CREATE TABLE core.listing (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  address_line     text NOT NULL,
  unit             text,
  city             text, state char(2), postal_code text, county text,
  address_key      text NOT NULL,          -- normalized address with the unit, for a match between sources
  geom             geography(Point,4326) NOT NULL,
  city_area_id     int REFERENCES core.area(id),
  zip_area_id      int REFERENCES core.area(id),
  status           text NOT NULL CHECK (status IN ('active','pending','off_market','sold','unknown')),
  status_detail    text,                   -- the words of the source
  list_price       int,
  list_date        date,
  off_market_date  date,
  beds             smallint,
  baths            numeric(3,1),
  sqft             int,
  lot_sqft         int,
  year_built       smallint,
  property_type    text CHECK (property_type IN ('single_family','condo','townhouse','multi_family','manufactured','land','other')),
  hoa_fee_monthly  int,
  mls_name         text,
  mls_number       text,
  listing_agent    text,
  listing_office   text,
  open_house_at    timestamptz,
  miss_count       smallint NOT NULL DEFAULT 0
  -- + provenance columns
);
CREATE INDEX listing_geom_gix    ON core.listing USING gist (geom);
CREATE INDEX listing_address_ix  ON core.listing (address_key);
CREATE INDEX listing_active_ix   ON core.listing (city_area_id, list_price) WHERE status = 'active' AND hidden_at IS NULL;

CREATE TABLE core.listing_event (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id    bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  at            timestamptz NOT NULL,
  kind          text NOT NULL CHECK (kind IN ('listed','price_change','status_change','off_market','relisted','sold','open_house','alert')),
  price         int,
  status        text,
  detail        jsonb,
  source_id     smallint NOT NULL REFERENCES core.source(id),
  run_id        bigint REFERENCES jobs.run(id),
  raw_record_id bigint REFERENCES raw.record(id)
);
```

- `core.listing_event` replaces `listing_snapshots`. A row exists only for a change.
- Days on market is a view column from `list_date`. No table stores a counter.
- The 20 hidden JSONB fields of the old `details` column are typed columns or are removed.
- The first release has no separate property table. The `address_key` match gives one row for one home. Add a property table only if a second listing source makes it necessary.

**Derived listing context**

`core.listing_context` holds values that a job calculates one time for each listing. The table is derived data. A job can build it again.

Columns:

- `listing_id` and `computed_at`.
- Hazards: flood zone code, liquefaction class, inside a fault rupture zone, distance to the nearest fault, inside the wildfire boundary.
- Transit: distance to the nearest TRAX station and to the nearest FrontRunner station.
- Area: school district area.
- Parcel: parcel id, market value, year built, building area.
- Daily life: count of places within 1,500 m.
- The source id of each value.

**Places**

One table holds restaurants, coffee shops, bars, breweries, wineries, distilleries, shopping, entertainment, campgrounds, event venues and other places.

```sql
CREATE TABLE core.place_category (
  key          text PRIMARY KEY,           -- 'restaurant','coffee','bar','brewery','winery','distillery',
                                           -- 'shopping','entertainment','grocery','park','campground','venue','other'
  label        text NOT NULL,
  layer_group  text NOT NULL,              -- 'daily_life','outdoors','events'
  icon         text NOT NULL,
  sort         smallint NOT NULL DEFAULT 100
);

CREATE TABLE core.place (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  category            text NOT NULL REFERENCES core.place_category(key),
  name                text NOT NULL,
  alt_names           text[] NOT NULL DEFAULT '{}',
  geom                geography(Point,4326),      -- null only while a geocode job is pending
  address_line        text, city text, state char(2), postal_code text,
  city_area_id        int REFERENCES core.area(id),
  phone               text,
  website             text,
  opening_hours       text,                       -- OpenStreetMap syntax
  cuisine             text[] NOT NULL DEFAULT '{}',
  tags                jsonb NOT NULL DEFAULT '{}',
  status              text NOT NULL DEFAULT 'unknown' CHECK (status IN ('open','closed','unknown')),
  confidence          real,
  google_place_id     text,                       -- Google permits storage of the id only
  alcohol_licence     text,                       -- Utah licence type
  age_21_only         boolean,
  food_order_required boolean
  -- + provenance columns
);
CREATE INDEX place_geom_gix ON core.place USING gist (geom);
CREATE INDEX place_name_trgm ON core.place USING gin (name gin_trgm_ops);
```

**Events**

```sql
CREATE TABLE core.event (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  title           text NOT NULL,
  category        text NOT NULL DEFAULT 'other' CHECK (category IN ('music','sports','theatre','arts','festival','market','family','community','other')),
  starts_at       timestamptz NOT NULL,
  ends_at         timestamptz,
  all_day         boolean NOT NULL DEFAULT false,
  tz              text NOT NULL,
  venue_place_id  bigint REFERENCES core.place(id),
  venue_text      text,
  geom            geography(Point,4326),
  city_area_id    int REFERENCES core.area(id),
  url             text,
  ticket_urls     text[] NOT NULL DEFAULT '{}',
  image_url       text,
  description     text,
  series_key      text,                    -- repeated occurrences share one key and one map pin
  status          text NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled','cancelled','postponed'))
  -- + provenance columns
);
CREATE INDEX event_geom_gix ON core.event USING gist (geom);
CREATE INDEX event_time_ix  ON core.event (starts_at);
```

One event row can have raw records from more than one source. The duplicate rules are in section 7.3.

**News, notes and saved searches**

```sql
CREATE TABLE core.news_item (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  url           text NOT NULL,
  url_hash      bytea NOT NULL UNIQUE,     -- SHA-256 of the normalized URL
  title         text NOT NULL,
  publisher     text,
  summary       text,
  image_url     text,
  category      text,
  published_at  timestamptz,
  region        text NOT NULL CHECK (region IN ('utah','boise'))
  -- + provenance columns
);

CREATE TABLE core.note (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  entity_type    text NOT NULL CHECK (entity_type IN ('listing','place','event','area','news_item')),
  entity_id      bigint NOT NULL,
  author_user_id int NOT NULL REFERENCES auth.app_user(id),
  via            text NOT NULL CHECK (via IN ('ui','claude','gemini','api')),
  body           text,
  rating         smallint CHECK (rating BETWEEN 1 AND 5),
  is_favorite    boolean NOT NULL DEFAULT false,
  visited        boolean NOT NULL DEFAULT false,
  want_to_go     boolean NOT NULL DEFAULT false,
  dismissed      boolean NOT NULL DEFAULT false,
  tags           text[] NOT NULL DEFAULT '{}',
  url            text,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  deleted_at     timestamptz
);
CREATE INDEX note_entity_ix ON core.note (entity_type, entity_id) WHERE deleted_at IS NULL;

CREATE TABLE core.saved_search (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     int NOT NULL REFERENCES auth.app_user(id),
  name        text NOT NULL,
  entity_type text NOT NULL CHECK (entity_type IN ('listing','place','event')),
  filters     jsonb NOT NULL,             -- a Pydantic model validates this value
  notify      text NOT NULL DEFAULT 'feed' CHECK (notify IN ('none','feed','push','mail')),
  created_via text NOT NULL
);
```

- `core.note` is the one table for user notes, ratings, favorites, "visited" and "want to go" marks.
- A connector never writes `core.note`. The data belongs to the couple.
- A trigger rejects a note whose target row does not exist.

**Market numbers and reference layers**

| Table | Content |
|---|---|
| `core.metric_def` | Key, label, unit, source, definition, "higher is better" flag. |
| `core.market_stat` | One row for each area, source and period. Typed columns for 10 key measures. |
| `core.area_metric` | Area, metric key, period, value, source, load time. For annual and static measures. |
| `core.ref_layer` | One row for each static overlay layer: key, name, layer group, source, refresh interval, attribution, map style. |
| `core.ref_feature` | One row for each feature of a layer: layer key, external id, name, `geom geography(Geometry,4326)`, properties in JSONB, provenance columns. |

One generic table holds all static overlay layers (rail lines, stations, fault lines, flood zones, the wildfire boundary, school districts). A new layer is then a connector and one row in `core.ref_layer`. It needs no migration.

**One view for the map**

`core.map_feature` is a view. It returns one row shape for each layer: layer, id, title, subtitle, `geom`, and a small JSONB of map properties. It excludes hidden rows. The map API reads only this view.

**Operations tables**

| Table | Content |
|---|---|
| `jobs.provider` | Key, enabled, egress class, host list, minimum gap, daily request budget, monthly request limit, cost for each request, block count, pause time. |
| `jobs.schedule` | Kind, provider, area, parameters, interval, enabled, next due time. Unique for kind and area. |
| `jobs.request_log` | One row for each outbound request: time, provider, run, host, method, status code, bytes, duration. The path and the query text are not stored. |
| `ops.audit_log` | Time, actor, channel (connector, UI, MCP, migration), tool or route, table, row id, action, changed fields with old and new values. |
| `ops.mcp_call` | Time, user, client, tool, arguments, duration, result size, error. |
| `ops.notification`, `ops.push_subscription`, `ops.outbox` | The inbox, the push targets of each user, and the messages that the worker must send. |
| `ops.geocode_cache` | Normalized query text, geocoder, result point, time. |
| `ops.table_meta` | Explorer settings for each table: label, hidden columns, read-only columns, map column, default sort. |
| `ops.setting`, `ops.backup_log`, `ops.home_ip_log` | Settings, backup results, the public address of the home network. |

### 3.6 Connector framework

A connector is one Python class. It has three parts.

| Part | What the connector supplies | Rule |
|---|---|---|
| `plan(area)` | The list of requests for one run | It reads the area polygon and the provider budget. |
| `fetch(ctx)` | Raw items: external id, payload, URL | It can use only `ctx.http`, which is the egress module. |
| `normalize(raw)` | Typed candidates: listing, place, event, news item, feature | A pure function. It has no network access and no database access. Tests use stored sample records. |

The framework does all other steps. Each connector gets the same behavior.

1. **Run.** Create a `jobs.run` row. Read the provider state. Stop if the provider is disabled, paused or at its budget.
2. **Store raw.** Write each item to `raw.record` with the hash rules of section 3.4.
3. **Resolve.** Find the canonical row for each candidate.
   - First: the current raw record with the same source and external id.
   - Second: the match rule of the entity type.
   - Listing: the same `address_key` and a distance of 30 m or less (design value).
   - Place: name similarity of 0.6 or more with `pg_trgm` and a distance of 75 m or less (design values).
   - Event: the rules of section 7.3.
   - No match: create a row.
4. **Merge.** For each column of the candidate:
   - Skip the column if it is in `locked_fields`.
   - Skip the column if `field_source` names a source with a better `trust_rank`.
   - Write the value and record the source in `field_source`.
5. **History.** A changed price or status writes a `core.listing_event` row. Each changed column writes an `ops.audit_log` row. An update of `last_seen_at` alone writes no audit row.
6. **Hidden rows.** A connector updates `last_seen_at` on a hidden row. It never clears `hidden_at`.
7. **Reconcile.** Only a run with `complete_pull = true` can count a miss. The count applies only to rows of the same source and the same area. Two misses in sequence set `off_market`.
8. **Finish.** Write the counts, the request count and the cost to `jobs.run`. Send a `NOTIFY`.

Result of the design:

- A new source is one file with a `fetch` and a `normalize` function. It needs no change to the UI, the explorer or the MCP tools.
- A "reprocess" job runs `normalize` again on stored raw records. It sends 0 requests.
- The two high-severity defects of the old reconciliation (no source filter, each pull counted as complete) cannot occur.

### 3.7 How the app stores data that the AI adds

The AI uses the same write path as the explorer. It has no private table.

1. The MCP tool validates the arguments with a Pydantic model.
2. The tool writes one `raw.record` with the source `ai-claude` or `ai-gemini`. The payload is the tool arguments.
3. The write service creates or changes the canonical row. `created_by` or `updated_by` is `ai:<user id>:<client>`.
4. A change to an existing row adds the changed columns to `locked_fields`. The next pull does not replace them.
5. `ops.audit_log` records each changed column with the old value and the new value.
6. `ops.mcp_call` records the tool call.
7. The UI shows an "AI added" mark on the row. The Data page has a "Recent changes" list with an undo for each change.

Thus each AI row answers four questions: which person, which AI client, which tool call, and which values changed.

## 4. Data migration

### 4.1 Decision

Build a new database from new migrations in the same PostgreSQL server. Copy only named Scout tables into a `legacy` schema. Fill the new tables with SQL. Do not change the old database. The n8n tables never enter the new database.

Reason: about 110 n8n tables share the `public` schema, and three live tables have no definition in the repository. A copy by named list runs no `DROP TABLE` on live data.

### 4.2 Steps before the copy

1. Keep the old stack stopped. Rename the old compose file, so that a `docker compose up` cannot start the old scheduler.
2. Copy the file `/app/secret.key` from the stopped backend container before a `docker compose down`.
3. Make a full dump with `pg_dump -Fc` and a roles dump with `pg_dumpall --globals-only`. Verify the dump with `pg_restore --list`. Copy both files to a second device.
4. Export the definitions of `users` and `secrets` with `pg_dump --schema-only`. They exist only in the live database.
5. Count the rows of `workflow_entity`. Export them as JSON if the count is not zero.
6. Measure the row counts that the profile omits (for example `scrape_queue`, `notifications`, `app_settings`).

### 4.3 What moves, what the app archives

"Archive" means: the rows stay in the full dump file and in the old database until its removal. They do not enter the new tables.

| Old table | Live rows | Action |
|---|---|---|
| `listings` | 13,132 | Move the rows whose point is inside the new Boise area (Ada County cities). Source `legacy-redfin` or `legacy-zillow`. Set the status to `unknown`, because the old reconciliation had defects and the data is stale since 2026-11-03. Archive the other rows. |
| `listing_snapshots` | 626,060 | Move change rows only, for the moved listings, into `core.listing_event`. The code report has the query. Estimate: less than 10% of the rows stay. Archive the other rows. |
| `campgrounds` | 3,652 | Move the rows within 100 miles of the Boise area or the Utah area (design value) into `core.place` with the category `campground`. Archive the other rows. |
| `events` | 2,586 | Move only future events inside the Boise area. Archive the other rows. The new event connectors fill the table again. |
| `news_items` | 4,414 | Move the rows of the last 90 days that belong to a Boise location. Archive the other rows. |
| `locations` | 10 | Do not move. The new `core.area` rows replace them. |
| `users` | 2 | Move the two accounts with their `pw_hash` values. Encrypt the TOTP secrets. Remove `is_admin`. |
| `roles` | not measured | Create again with two roles: admin and member. |
| `api_tokens` | 2 | Do not move. The old `mcp` scope is full administrator access. Create new tokens only where necessary. |
| `secrets` | not measured | Do not move. Most keys belong to removed features. Enter the necessary keys again. |
| `app_settings` | not measured | Move only the keys that the new app uses. |
| `itineraries`, `scrape_queue`, job tables, availability tables, collections, `pages`, `scrapers`, research tables, `notifications`, `event_watches`, `us_states` | 15, 0 or not measured | Archive. |
| About 110 n8n tables | not measured | Archive. They never enter the new database. |

Rules for the move:

- Each moved row gets a `raw.record` with the old id as `external_id`. Old ids stay findable.
- The migration writes a reject report for each value that does not cast to its new type.
- The migration maps each old `status` spelling to one controlled value.
- Compare the row counts with the live profile after the move: 13,132 listings read, and moved plus archived equals 13,132.

### 4.4 How the old data goes away

1. The new app connects only to the new database.
2. The old database stays for 30 days as the rollback copy.
3. After 30 days with no problem, drop the old database. The verified dump stays as the archive on the array share and in the encrypted R2 bucket.
4. Archive and then remove the folder `/mnt/cache/appdata/scout/n8ndata`. It holds the n8n encryption key.
5. Remove the `legacy` schema from the new database after the row count check.

## 5. Listing data source

### 5.1 Decision

Use the RentCast API as the one listing source for the Utah area and for the Boise area.

Reasons:

- It is a documented API with public prices. Its terms permit storage in the app database.
- One request returns up to 500 listings. A full refresh of all areas needs about 30 requests (estimate).
- It works on the first day. It needs no sponsor and no approval.
- It covers the two states with one connector, so the Boise and Utah numbers use one method.
- No request goes to a listing portal. The home IP address has no scrape traffic.

| Item | Value |
|---|---|
| Plan | Developer plan: 0 USD, 50 requests included, 0.20 USD for each extra request |
| Schedule | One full refresh each week for each region, and one query each day for new listings (`daysOld`) |
| Requests each month | About 222 (estimate) |
| **Cost each month** | **About 34 USD (estimate)** |
| Hard limit in `jobs.provider` | 300 requests each month. This keeps the cost at 50 USD or less. |
| Next plan | Foundation, 74 USD each month. **More than the budget.** Necessary only for a daily full refresh. |

### 5.2 How the connector works

1. RentCast has a search by city, by ZIP code and by circle. The maximum circle radius is 100 miles. The research found no polygon search.
2. The connector uses a small set of circles for each region. It discards each row outside the `core.area` polygons.
3. Before the first full pull, send one request for each circle with `includeTotalCount=true`. Record the true counts.
4. The weekly pull sets `complete_pull = true` only if each page of each circle arrived.
5. RentCast gives two status values, Active and Inactive. The connector maps them to `active` and `off_market`.
6. RentCast gives the list date, the removed date, days on market, HOA fee, MLS number and a listing history. The connector stores them as columns and events.
7. RentCast has no hard spending limit. The limit in `jobs.provider` is the control.

### 5.3 Limits that the owner must know

| Limit | Effect | Control |
|---|---|---|
| No photos | The listing card and the drive mode show facts, not photos. | Each listing has links that open Zillow, Redfin and Google Maps for the address in the phone browser. The server never opens these links. |
| No open-house data | The open-house mark is empty from this source. | Listing alert emails supply open-house signals (section 11.3). |
| Active or Inactive only | "Pending" is not known from this source. | Alert emails and a later URE feed can supply it. |
| Weekly full refresh | A price change can be up to 7 days old. An off-market state needs two misses. | The daily query finds new listings. Alert emails give earlier signals. |
| Not a direct MLS feed | The vendor aims for 96% coverage. No independent test for Utah or Idaho exists. | The count test in phase 2 compares with the measured portal counts. Salt Lake County: 3,608 to 4,893. Davis County: 940 to 1,391. Ada County: 1,786 to 3,405. |
| RentCast can end the licence | The terms permit this. | Raw records and canonical rows stay in the database. The connector framework permits a new source with one file. |

### 5.4 Better source for Utah, requested in parallel

UtahRealEstate.com (URE) can license its RESO Web API to a product that an agent sponsors. This is the only official route to all on-market Utah listings.

- Send one question to `licensing@utahrealestate.com` in phase 1. The cost to ask is zero.
- Ask which licence type applies to a login-only app for one client household: IDX, VOW or a custom feed.
- Ask for the recurring fee, the storage rules, and written permission for MCP access by the two users.
- The route needs a Utah agent and the broker of that agent. The couple has no Utah agent now.
- The fee is not published. Do not plan with it until URE gives a number.
- If URE approves, add a `ure` connector for Utah and reduce RentCast to the Boise area.

The rebuild does not depend on this route.

### 5.5 Options that this proposal rejects

| Option | Cost each month | Reason |
|---|---|---|
| Intermountain MLS feed for Boise | 100 USD plus 100 USD one time. **More than the budget.** | Needs a sponsor also. |
| HasData Startup (reads Zillow and Redfin from vendor servers) | 59 USD with monthly payment. **More than the budget.** 49 USD only with an annual payment of about 590 USD (estimate). | The portal terms restrict automated access. It is the fallback only if the RentCast count test fails. |
| Apify actors (portal scrapers at a vendor) | About 48 USD for the lowest-price Redfin actor with two refreshes each week (estimate). Other actors: 61 USD or more. | A scraper with 5 users that depends on portal bot checks. The portal terms restrict automated access. |
| Datafiniti, Scrapeak, Repliers | 99 USD or more. **More than the budget.** | ATTOM publishes no price. |
| HomeHarvest, or the old Redfin scraper | 0 USD | They send portal requests from the home IP address. |
| Zillow connector in Claude | 0 USD | Read-only chat tool. Zillow restricts reuse. Use it for live questions next to Scout, not as a data source. |

## 6. Egress design that protects the home IP address

### 6.1 Decision

The rebuild sends no scrape traffic at all. It has no browser, no proxy and no unblocker service. Each outbound request goes to a documented API, a public feed or an open data file. One module sends each request. That module has an allowlist, a budget and a ledger.

Reason: the probable cause of the restrictions was automated portal traffic that continued during blocks (29,000 failed scrapes in 3 weeks). The safest design removes that traffic class. A proxy protects the address but keeps the terms problem and adds cost.

### 6.2 Controls

1. **One path.** Only the module `scout.egress` opens an outbound connection. A CI check fails the build if other code imports an HTTP client or a socket library.
2. **Allowlist.** Each provider row holds its exact host names. The module refuses a host that is not in the list, before the DNS query.
3. **Deny list in code.** The module always refuses `redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com` and their subdomains. The UI and the MCP server cannot change this list.
4. **Egress class.** Each provider has one class.

   | Class | Meaning | Examples |
   |---|---|---|
   | `licensed_api` | An API with a key and terms that permit this use | RentCast, Ticketmaster, Census API, Google Places (later) |
   | `open_data` | A public file, feed or government service | Overture, Overpass, NowPlayingUtah feed, UGRC, FEMA, market data files, Open-Meteo, Census geocoder, Photon |
   | `mail` | IMAP and SMTP submission to the mailbox provider | Purelymail |
   | `push` | Push services | Web Push endpoints, Apple, Google |
   | `relay_only` | A site with bot protection. The module refuses a direct request. | None at the start |

5. **Budget.** Each provider has a minimum gap, a daily request budget and, for a paid source, a monthly request limit. A job stops with the result `budget` at the limit.
6. **Block rule.** An HTTP 403 or 429 response pauses the full provider. The pause is in Postgres and survives a restart. After 3 blocks in sequence the provider is disabled, and the owner gets a notification.
7. **No retry loop.** A failed job has a maximum attempt count and a final `failed` state.
8. **Ledger.** `jobs.request_log` has one row for each outbound request. The Jobs page shows requests for each host for each day.
9. **Global pause.** One setting stops all providers. The default after a new install is "all disabled".
10. **No fetch from a tap.** A UI action or an MCP tool reads stored data. It never starts a request to a data source, with two exceptions: address autocomplete (Photon, cached) and the admin tool `request_refresh` (limited, section 8.5).
11. **No server fetch of mail links.** The alert mail parser never opens a link.
12. **No portal photos.** The database holds no portal image URL, so a phone on home Wi-Fi loads no image from a listing portal.

The market data files of the Redfin Data Center are on a public Amazon S3 host, not on `redfin.com`. That host is a separate provider with its own switch (section 7.5).

### 6.3 Tests that prove the design

| Test | Pass condition |
|---|---|
| A. Unit test of the egress module | A request to a denied host fails. A request to a host outside the allowlist fails. A direct request for a `relay_only` provider fails. |
| B. Ledger audit, each day | A query counts the ledger rows whose host is in a denied domain. The result is 0. Each host in the ledger is in a provider host list. |
| C. Packet capture, one time after phase 2 and after phase 4 | A 24-hour capture on the Docker bridge shows only the tunnel, DNS and hosts from the allowlist. |
| D. Global pause | With the pause set, the ledger gets 0 new rows in 24 hours. |
| E. Budget | With the RentCast monthly limit set to 5, the sixth request does not leave. The run result is `budget`. |
| F. Block | A simulated 429 response pauses the provider. The pause is still active after a worker restart. |

Query for test B (sketch):

```sql
SELECT count(*) FROM jobs.request_log
WHERE host ~ '(^|\.)(redfin|zillow|realtor|homes|trulia)\.com$';
```

### 6.4 If a later source needs a protected site

Do not add it without an owner decision. If the owner approves it, the path is an unblocker API with pay-as-you-go prices.

- First candidate: Bright Data Web Unlocker. It has 5,000 free requests each month, then 1.50 USD for each 1,000 requests.
- The provider class is `relay_only`.
- The egress module compares the exit address with the home address before each batch. It stops if they are equal.
- The Redfin terms prohibit automated queries. A relay does not change those terms.

### 6.5 One-time checks of the home address

1. Check the address at the Akamai Client Reputation lookup, Spamhaus and AbuseIPDB from a device on the home network.
2. Open amazon.com on home Wi-Fi and on mobile data. Compare the results.
3. Ask the ISP for a new address only if a check still shows a bad score.

## 7. Place sources and event sources

All sources in this section cost 0 USD each month.

### 7.1 Places: decision

Store Overture Maps Places as the base layer. Add OpenStreetMap for opening hours, cuisine and missing places. Add the couple's own ratings and notes. Open Google Maps by link for live ratings.

Reason: no open source has ratings, and each source with ratings forbids storage. Overture and OSM permit storage and edits. Overture has almost the same completeness in Utah and Idaho (184% and 187% of the official count), which the comparison needs.

| Connector | Schedule | Rules |
|---|---|---|
| `overture_places` | Monthly | Read the release with a bounding box for each region. Keep a record with a confidence of 0.7 or more, a status that is not `permanently_closed`, and a target category. Hide a record that has BrightQuery as its only source. |
| `osm_places` | Weekly | Overpass queries for food, drink, shops, entertainment and `tourism=camp_site`. Match to Overture places by name and distance. Copy `opening_hours` and `cuisine`. Add each OSM place with no match. Show the OSM attribution. |
| Notes and ratings | Not a connector | `core.note` holds the couple's ratings, "visited" and "want to go" marks. The map can filter and sort by them. |
| Link | Not a connector | Each place has an "Open in Google Maps" link. It needs no Google key. |

Measured size: the Salt Lake Valley box has 4,484 filtered Overture food and drink places and about 13,100 filtered places in the four target groups. Estimate for both regions: about 25,000 places.

Later, optional (phase 8):

- Store the Google place ID for each place (ID-only request). Show the Google Places UI Kit element when a user opens a place. Google forbids storage of ratings, hours and photos.
- Load the Utah DABS licensee list and the TTB permit files each month for alcohol licence flags, wineries and distilleries.

### 7.2 Campgrounds: decision

Campgrounds are one category of `core.place` and one map layer. The sources are the moved legacy rows and the OSM connector. The rebuild has no availability poll and no recreation.gov calls.

### 7.3 Events: decision

Build two daily fetch jobs in plain Python. Add events by hand or through the AI.

| Connector | Covers | Requests each day (estimate) |
|---|---|---|
| `nowplayingutah` (iCal feed) | Utah community, arts, festivals, and arena events. Measured: 1,504 unique events in the feed, about 861 in the Utah area (estimate), 48 at the Delta Center. | 1 |
| `ticketmaster` (Discovery API) | Concerts, sports and theatre for the Salt Lake area and for Boise. Boise needs it, because NowPlayingUtah has Utah events only. | 30 to 120 |
| MCP tool `add_event` and the UI form | Farmers markets, the Red Butte concert series, events that the couple finds | 0 |

Rules:

- The NowPlayingUtah feed has addresses and no coordinates. Geocode each new address one time with the Census geocoder. Store the result in `ops.geocode_cache` and in the venue place.
- A venue is a `core.place` row with the category `venue`.
- Two raw records are the same event if all of these conditions are true:
  - The local date is the same.
  - The venue is the same, or the two points are within 200 m.
  - The start times are within 90 minutes.
  - The title similarity is 0.45 or more.
- These thresholds are estimates. Tune them with real data.
- Repeated occurrences share a `series_key`. The map shows one pin for a series at a venue, with the next date.
- Field priority: start time and coordinates from Ticketmaster first. Description and category from NowPlayingUtah first. Keep each ticket link.
- Ticketmaster terms permit storage only "for reasonable periods". The source has `storage_rule = 'expire'` and `retention_days = 30` after the event end (design value).
- Stop a feed for 24 hours after an HTTP 403 or 429 response.
- Remove the browser scrape of allevents.in and bandsintown.com.

Before the build: register for a Ticketmaster API key and count the events for each Salt Lake venue. Write to the Utah Cultural Alliance about a daily read of the feed.

### 7.4 News: decision

News is a feed, not a map layer. The `news_rss` connector reads RSS feeds one time each day for each region. It uses the existing RSS parser. AI curation with a paid API is not part of the rebuild. Cost: 0 USD.

- Start with one Google News RSS query for each region and a short list of local publisher feeds. The list is a table that the owner edits. The research did not verify publisher feed addresses.
- Estimate: fewer than 20 requests each day.
- The automated read of Google News RSS can conflict with the terms of that site. The provider has its own switch.

### 7.5 Market numbers and reference layers

| Group | Sources | Schedule |
|---|---|---|
| Market files for the comparison | Redfin Data Center files (ZIP, city, neighborhood, county), Realtor.com ZIP file, Zillow value index | Monthly |
| Area polygons | Census place and ZIP files, UGRC municipal boundaries, City of Boise neighborhood polygons | Yearly |
| Federal measures | ACS, NOAA climate normals, EPA air data, FEMA flood zones | Yearly |
| Utah layers | TRAX and FrontRunner stations and lines, fault lines and rupture zones, liquefaction, wildfire boundary, school districts, DAQ air stations | Yearly. The DAQ feed is hourly. |
| Parcel facts | UGRC LIR parcel layer for Utah, Ada County parcel service for Boise. One point query for each listing, stored. | When a listing arrives |

- The Redfin files state no licence. The Redfin terms prohibit automated queries of "the Services", and it is not clear if this applies to the files. The loader has its own provider switch. Send one question to the data contact in phase 1. If Redfin refuses, disable the provider. The tables do not change.
- The Zillow files are free for public use with attribution. The UI shows the attribution text from `core.source`.
- The two parcel addresses in the current `assessor.py` fail. The rebuild replaces them.

## 8. MCP server

### 8.1 Decision

One MCP endpoint at `https://app.scoutguide.net/mcp` in the `app` container. Streamable HTTP in stateless mode. A new set of 21 typed tools. The Scout backend is its own OAuth 2.1 authorization server. Each token belongs to one Scout user.

Reason: Claude documents OAuth for a custom connector, and Google documents OAuth client registration for a Gemini custom app. Both clients call the server from their cloud, not from the phone. An own authorization server adds no service and no second user directory. The exposed surface is small: two users and one login page with TOTP.

### 8.2 Read tools

Each read tool has `readOnlyHint: true`. Each tool has a `title`. Each result is JSON in the text content. Google's standards for connected apps do not support `structuredContent`, and these standards probably apply to a custom app.

| Tool | Function |
|---|---|
| `get_overview` | Row counts for each layer and region, the time of the last refresh, provider budgets and the last job errors. The first call for an AI. |
| `list_areas` | Areas with id, kind, region and parent. |
| `search_listings` | Filters: area, box or point with radius, price, beds, baths, size, status and list date. More filters: flood zone, liquefaction class, rail station distance, note flags. |
| `search_places` | Filters: category, area or point with radius, name text, own rating, visited, want to go. |
| `search_events` | Filters: area or point with radius, date window, category. |
| `get_record` | One listing, place, event, area or news item with all fields, context, history, notes, links and provenance. |
| `nearby` | All listings, places and events within a radius of a point or of a record. |
| `compare_areas` | Market numbers and measures for 2 to 4 areas, for example Southeast Boise and Millcreek. Each value has its period and source. |
| `get_market_trend` | One measure for one area by month, from one source. |
| `list_news` | Feed items by region, date and text. |
| `list_notes` | Notes, ratings and favorites by user, record type or tag. |
| `describe_data` | Tables, columns, types and comments that `query_data` can read. |
| `query_data` | One read-only SQL statement. Limits are in section 8.5. |

### 8.3 Write tools

| Tool | Function | Hint | Role |
|---|---|---|---|
| `save_note` | Add or change the caller's own note, rating, favorite, "visited" or "want to go" mark on a record. | `destructiveHint: false` | member, admin |
| `add_place` | Add a place: category, name, address or coordinates, website. | `destructiveHint: false` | member, admin |
| `add_event` | Add an event: title, start, end, venue place or venue text with address, URL, category. | `destructiveHint: false` | member, admin |
| `save_search` | Store a saved search with a notification choice. | `destructiveHint: false` | member, admin |
| `update_record` | Change permitted columns of one listing, place or event. The changed columns get a lock. | `destructiveHint: true` | member, admin |
| `hide_record` | Hide one record. The UI can show it again. No tool deletes a row. | `destructiveHint: true` | member, admin |
| `merge_records` | Merge two places or two events that are the same thing. The UI can undo it. | `destructiveHint: true` | admin |
| `request_refresh` | Add one job for one source and one area. | `destructiveHint: false`, `openWorldHint: true` | admin |

If `add_place` or `add_event` gets an address and no coordinates, the row gets a pending geocode job. The worker geocodes it in about one minute (estimate).

### 8.4 Authentication for Claude and Gemini

The OAuth routes are on the root application, not below the `/mcp` mount.

| Route | Content |
|---|---|
| `POST /mcp` | Without a valid token: HTTP 401 with `WWW-Authenticate: Bearer resource_metadata="https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp"`. No redirect on this URL. |
| `GET /.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-protected-resource` | `resource` = `https://app.scoutguide.net/mcp`. Scopes `scout:read` and `scout:write`. |
| `GET /.well-known/oauth-authorization-server` | Metadata with the authorization code grant, refresh tokens and PKCE method S256. |
| `GET /authorize` | The Scout login (password, then TOTP), then a consent page that shows the client host and the scopes. |
| `POST /token` | Form-encoded. Codes work one time. |
| `POST /register` | Dynamic Client Registration with a rate limit and a redirect URI allowlist. |

| Item | Claude | Gemini |
|---|---|---|
| Who adds the connector | Each person, in the person's own Claude account on claude.ai. The Free plan permits one custom connector. | The owner's wife, one time, at gemini.google.com in Safari ("Add a custom app"). |
| Phone use | The connector is then available in the iOS and Android apps. | The Gemini iPhone app can then use it with `@`. |
| Client registration | Dynamic Client Registration ("Register automatically") | Dynamic Client Registration, or a manual client ID and secret in "Advanced features" |
| Redirect URI allowlist | `https://claude.ai/api/mcp/auth_callback` | `/r/` and `/a/` paths on `oauth-redirect.googleusercontent.com` |
| Refresh tokens | Rotate | Do not rotate. Google recommends no rotation. |
| Conditions | A public HTTPS address on IPv4. Cloudflare supplies it. | Age 18 or more, in the US, a personal Google Account, Keep Activity on, English. |

Token rules (design values): access token 1 hour, refresh token 90 days, code 5 minutes. Store only the SHA-256 hash of each code and token. Encrypt each client secret with the secret store key, because the library compares the stored secret.

Cloudflare settings that the owner must check on the `scoutguide.net` zone:

1. Do not put Cloudflare Access in front of `/mcp` or the OAuth paths.
2. Bot Fight Mode can block the calls. A WAF custom rule cannot skip it. Disable it for the zone, or add IP Access rules (Allow) for the Anthropic ranges `160.79.104.0/21` and `153.61.208.0/20` and for the Google ranges.
3. Set "AI Crawler and Agent access policies" to allow agents for this zone.

Checks before the OAuth work:

- The owner's wife confirms that "Custom apps" is visible in her Gemini settings. The option can be absent in an account.
- Fallback if it is absent: she adds the Scout connector to a free Claude account. A chat screen in Scout that calls the Gemini API (2 to 7 USD each month, estimate) is the second fallback.

### 8.5 Identity and safety limits

Identity:

- Each token row holds the user, the client, the scopes, the `resource` value and the expiry time.
- The owner authenticates as the admin user. His wife authenticates as the member user.
- The server checks the role for each tool call. The annotations are hints only. A user can set "Always allow" in Claude, so the prompt is not a safety control.
- Each written row has the actor `ai:<user id>:<client>`. Each call is a row in `ops.mcp_call`.
- The static bearer token with the `mcp` scope goes away. No shared credential exists.

Safety limits for write tools:

1. Typed arguments only. A Pydantic model validates each value, each URL scheme and each coordinate.
2. `update_record` accepts only a fixed list of columns for each record type. It cannot change keys, provenance columns or another user's notes.
3. No tool deletes a row. `hide_record` sets `hidden_at`. The audit log gives an undo for each change.
4. Rate limit: 30 write calls each hour and 200 each day for each user (design values).
5. `request_refresh`: admin only, 3 calls each day, one job for each source and area at a time. The provider budget still applies, so the tool cannot exceed the 50 USD limit.
6. No tool fetches a free URL. No tool reads or writes a secret, a setting, a user, a token or a file.
7. No tool sends mail or a push message.

Limits for read tools:

1. A maximum of 50 rows and about 50 kB for each result, with a cursor for the next page.
2. `query_data` uses the role `scout_readonly` in a read-only transaction. The statement time limit is 5 seconds. The row limit is 200. The role has no right on `auth` or `raw`.
3. Each tool call answers in less than 100 seconds.

Prompt injection control:

- Text from external sources (event descriptions, news summaries, listing remarks) is in fields with clear names. The server `instructions` text tells the AI that this text is data and not an instruction.
- The limits above bound the effect of hostile text: an AI can add or hide rows, and the owner can undo each change.

## 9. UI

### 9.1 Decision

| Part | Decision | Reason |
|---|---|---|
| Framework | SvelteKit in single-page mode (`adapter-static`), Vite, TypeScript | The least code for each screen for one developer. FastAPI serves the static build at `/ui`. No new container. |
| Map | MapLibre GL JS 6 | Vector tiles, native clusters and a native heat layer. No licence fee. |
| Basemap | OpenFreeMap public tiles, Liberty style. One Protomaps PMTiles file for Utah and Idaho (953 MB, measured) on disk as the fallback. | 0 USD, no key, no account. OpenFreeMap gives no service guarantee, so the fallback file is ready from the start. |
| Point layers | One compressed GeoJSON file for each layer and region from the app, with an `ETag`. MapLibre makes the clusters. | 11,000 listings are 0.31 MB compressed (estimate). Move a layer to an `ST_AsMVT` route above about 50,000 points (estimate). |
| Data grid | Tabulator 6 | Inline edit, server-side sort and filter, clipboard and undo in the free MIT version. |
| Assets | Bundle the map library and the fonts in the build. Add a Content-Security-Policy. | The current page loads scripts from two third-party hosts with no integrity hash. |

### 9.2 Map-first layout

The app has 5 destinations. The current app has 17 flat tabs.

| Destination | Content |
|---|---|
| **Map** (start view) | The full-screen map with all layers. |
| **Feed** | News, alerts for saved searches, recent notes and recent AI changes. |
| **Compare** | Boise and the Utah area side by side. |
| **Data** | The raw data explorer, the Jobs page, the "Recent changes" list. |
| **Settings** | Account, 2FA, AI connections, devices, areas, users. |

On a phone the destinations are a bottom bar. On a desktop they are a thin rail at the left.

Parts of the Map view:

1. **Region switch.** Utah or Boise. Each has a stored map position.
2. **Layer chips in groups.** Homes (listings, price heat layer). Daily life (restaurants, coffee, bars and breweries, wineries, shopping, entertainment). Events. Outdoors (campgrounds). Reference (city limits, rail, hazards), from phase 7.
3. **Filter sheet for the active layer.** The filters keep their values.
4. **Result list.** A side panel on a desktop and a bottom sheet on a phone. Sorted by distance from the map center, with a count.
5. **Detail panel.** One layout for each record type: facts, history, context, notes, links and a "Where did this come from?" drawer. Each panel has a URL.
6. **Rules for each zoom level.** Clusters at low zoom, single pins at high zoom, price labels at street zoom.
7. **Drive button.** It starts the "drive with me" mode (section 10.5).

No UI action starts a request to a data source. The old listing modal and the old photo view each started a Redfin page load from the home IP address.

### 9.3 Listing card without photos

The RentCast source has no photos. The listing panel shows:

- Price, beds, baths, size, lot, year built, HOA fee, list date, days on market, status.
- The price history from `core.listing_event`.
- Area context: flood zone, hazards, transit distance, parcel value (from phase 7).
- The couple's notes and marks.
- Three links: Zillow, Redfin and Google Maps for the address. A tap opens the phone browser.

### 9.4 Raw data explorer

Decision: build the explorer into the app from the Postgres catalog. Write no code for each table.

Read path:

1. Read the tables, columns, types, keys, foreign keys and comments from the catalog.
2. Show the schemas `core`, `raw`, `jobs` and `ops`. The `auth` schema is not visible. Users and tokens have their own screens in Settings.
3. Connect with the role `scout_explorer`.
4. Each table has a grid: 100 rows for each page, server-side sort, a filter for each column type, text search. Use keyset paging for large tables.
5. A foreign key is a link to the parent row.
6. A JSONB value shows as a tree. A geometry shows as coordinates and a point on a small map.
7. "Show this table on the map" is available for each table with a geometry column.
8. CSV and GeoJSON export.
9. A SQL console with the role `scout_readonly`, a time limit and a row limit.

Write path:

1. Edit is possible on each `core` table.
2. The `raw`, `jobs` and `ops` tables are read-only in the explorer. Database grants enforce this. The Jobs page and the Settings page have typed forms for providers, schedules and settings.
3. Each statement uses catalog names with quotes and bound values.
4. Each column type has its own input. A controlled value is a selection list.
5. The save step verifies that the row did not change after the user opened it.
6. Each change writes `ops.audit_log` and adds the column to `locked_fields`.
7. "Hide" replaces "delete" for connector rows. A hidden row does not return at the next pull.
8. Each change has an undo from the audit log.

Provenance drawer on each row:

- The source, with its licence and attribution text.
- Each raw record that supplied the row, with the payload and the run.
- The source of each column (`field_source`) and the locked columns.
- The change history with the actor of each change.

The explorer functions are the same functions that the MCP tools `get_record`, `update_record` and `hide_record` call.

Permissions: the admin and the member can edit `core` tables and can view the other three schemas. Only the admin can use the Jobs page forms and the Settings forms for users.

### 9.5 News feed

- A list of tiles: title, publisher, time, category, image.
- Filters: region, category, text.
- The feed also shows alerts for saved searches and recent notes, as separate tile types.
- Each tile has "save a note" and "hide".
- The feed validates each URL scheme before it shows a link.

### 9.6 Compare view (Boise and the Utah area)

Build these parts first:

1. **Area cards.** The user selects 2 to 4 areas. The default is Southeast Boise and one Utah area. Rows are measures in groups: market, cost, climate, air, hazards. Each cell shows the value, the period and the source name.
2. **Trend chart.** One measure for the selected areas by month. One source for each chart. The source name is in the title.
3. **Same budget view.** The user gives a price range and a bedroom count. The view shows the count of active listings, the median size and sample listings for each area, from `core.listing`.

Add two parts later. The first is a split map with the same zoom scale for the two regions. The second is a cost calculator for income tax and property tax.

Rules:

- Utah is in three metro areas in the market files (Salt Lake City, Ogden, Provo). Use cities, ZIP areas and counties. Do not use one metro number.
- A custom area has no row in a market file. Calculate its values from the listing table.
- Use only sources that cover both states in a side-by-side row. Show a Utah-only layer on the Utah map only.
- The MCP tool `compare_areas` returns the same numbers as the view, because both call one service function.

## 10. Mobile

### 10.1 Decision

One web app is the product. It is an installable PWA. A Capacitor 8 shell puts the same web app in an iPhone app and an Android app.

Reason: one code base for one maintainer. The shell adds only the native functions that a web page cannot have: push through Apple and Google, position in the background, and car screens.

### 10.2 iPhone

| Step | Design |
|---|---|
| First (phase 5a) | The PWA on the Home Screen. It gives the map, all data views, Web Push (iOS 16.4 or later) and the foreground drive mode. It needs no fee and no Apple account. |
| Then (phase 5b) | The Capacitor shell, distributed with TestFlight internal testing. The owner's wife is an App Store Connect user in the internal group. |
| Cost | Apple Developer Program: 99 USD each year. The owner accepted this. |
| Limit | A TestFlight build stops after 90 days. Add a reminder at day 60 after each upload. |
| Tools | The owner's Mac has no Xcode and no Android Studio now. Install both before phase 5b. |

### 10.3 Android

| Step | Design |
|---|---|
| First (phase 5a) | The PWA in Chrome. |
| Then (phase 5b) | The Capacitor shell with a new package name, for example `net.scoutguide.app`, and target API level 36. It replaces the project in `scout/android`. |
| Distribution | The Google Play internal testing track. The Android Auto module needs an install from Google Play, so one path serves the phone app and the car module. |
| Cost | Google Play developer account: 25 USD one time. |
| Old app | Remove the old APK from each phone. It depends on Caddy, an old host name and an unauthenticated socket. |
| Signing | Passwords are in the old build source, and the old keystore is not in the repository. Make a new key and keep it out of the repository. |

### 10.4 Shared shell design

- The shell loads the web app from `https://app.scoutguide.net` (`server.url`) and has a local error page. A UI change is then live on both phones with no new build. Capacitor documents this method as not intended for production. For a private app with one maintainer, this proposal accepts it.
- Session: the web view uses the normal session cookie. Native code uses a device token from the hashed token scheme, stored in the Keychain or the Keystore.
- Push: the table `ops.push_subscription` holds the type (`webpush`, `apns`, `fcm`) and the token of each device. The worker sends each message from `ops.outbox`. Start with Web Push. Add the Apple and Google services with the shell. All three have no fee.
- Deep links: a push message carries a link that opens the map at a record.

### 10.5 "Drive with me"

The function shows the nearest listings while the couple drives. The current name in the code is Window Shop.

Main mode (PWA and shell, the phone screen is visible):

1. The Drive button starts `watchPosition` and a screen wake lock. A Stop button ends both.
2. The map follows the position at street zoom.
3. The listing GeoJSON is already in the browser. The app finds the 4 nearest listings that pass the map filters in the browser.
4. Thus the mode sends no server request for each position, and it continues with a weak connection.
5. Each card shows the price, beds, baths, size, days on market and distance. A "new" mark or a "price change" mark comes from `core.listing_event`.
6. A tap opens the listing panel with the three portal links. The mode starts no photo fetch and no scrape.
7. An option speaks a short alert for a new nearby listing through the car speakers.
8. Layer switches add events and places to the drive mode.
9. A passenger operates the phone, or the phone is in a dash mount.

Background mode (shell only, later): a background location plugin and a local notification for a new nearby listing. Test on the real iPhone whether web code continues to run during a background location session. The sources do not agree.

The endpoint `GET /api/near` (point, layers, limit) returns the nearest records with one PostGIS nearest-first query. The car module and native code use it.

### 10.6 Android Auto

Decision: build an official Android Auto place app. It is a small Kotlin module in the Capacitor Android project.

Facts that decide this:

- Android Auto has no official method to show a web page while the car moves.
- A sideloaded template app does not show on a real car screen. The official private path is Google Play internal testing, which has no car review.
- The method that the owner remembers is most probably a screen-mirror app (Screen2Auto or Fermata Auto) from an unofficial installer, with an uninstall step first. Confidence: medium. In 2026 these methods worked on some phones and failed on others. Android Auto or Android updates stopped them in June, August and October 2026. Google prohibits them.

Design:

| Item | Design |
|---|---|
| Library and category | Android for Cars App Library 1.7.0, category POI |
| Screen 1, Nearby | `PlaceListMapTemplate`. Android Auto draws the map, the car position and one marker for each listing. The list has up to 6 rows: price, beds and baths, street, distance. |
| Screen 2, Layers | Listings, events, campgrounds, places. One layer is active at a time. |
| Screen 3, Detail | Up to 4 rows: price, address, size, status. Actions: "Navigate" and "Save". |
| Navigate | Gives the address to Google Maps on the car screen. |
| Data | A foreground location service calls `GET /api/near` after each 150 m to 300 m of movement (estimate). |
| Alerts | A car notification for a new listing that matches the saved filters. A maximum of one alert each 60 seconds (estimate). |
| Limits | No photos, no web content, no price labels on the host map. A marker label has 3 characters, so a price shows as thousands, for example "625". |

Conditions:

1. Test on the Desktop Head Unit first, then in the car.
2. Test `ConstraintManager.isAppDrivenRefreshEnabled()`. If it returns false, the list changes only after a tap on the refresh button or after a notification. Do not promise an automatic list update before this test.
3. Keep the build on the internal track. Closed, open and production tracks start a car review.
4. Verify the contact email and phone number in Play Console, and use Play Console one time or more each 180 days. Google closes inactive accounts.

Experiment for the owner, not part of the product: install Fermata Auto with KingInstaller and open `https://app.scoutguide.net` in its browser in a parked car. This shows the full web app on the car screen with no code. It can stop at each Android Auto update. Read the Utah and Idaho driver distraction statutes before the first drive.

iPhone and CarPlay: no CarPlay category fits a listing browser. From iOS 26, a Live Activity shows on the CarPlay screen without a CarPlay app. A small Swift widget extension can show the nearest listing there. This part is optional and comes last.

## 11. Email

### 11.1 Decision: full mailboxes

Use Purelymail with one account for `scoutguide.net` and four mailboxes. Cost: 10 USD each year (about 0.83 USD each month). Cloudflare stays the DNS host.

| Mailbox | User | Access |
|---|---|---|
| The owner's address | Owner | Phone mail app with IMAP (`imap.purelymail.com:993`) and SMTP (`smtp.purelymail.com:465`). Web mail. |
| The wife's address | Wife | iPhone Mail app with IMAP and SMTP. Web mail. |
| `alerts@scoutguide.net` | The app only | The worker reads it with IMAP. Listing portals send alert emails to it. |
| `scout@scoutguide.net` | The app only | The worker sends alert mail with SMTP submission. |

Reasons:

- It gives full mailboxes that work in a phone mail app. The current system is not a mailbox.
- It adds no container. It removes four parts: the Worker, the D1 store, the Resend dependency and the direct SMTP path.
- The home IP address never connects to a recipient mail server.
- The app holds no credential for a personal mailbox.

Known weak points: Purelymail is a small company with a recent owner change and six status notices in 12 months. The iPhone Mail app shows new mail after a fetch delay, not immediately.

Fallback: Fastmail Duo at 8 USD each month with yearly payment. Select it if one of these conditions is true:

- The addresses become the primary addresses for a bank or a lender.
- Immediate push on the iPhone is necessary.
- The two-week test shows a delivery problem.

A mail server at home is not viable. It needs an open port 25, a static address with a good reputation and reverse DNS.

### 11.2 DNS and the change sequence

Records for `scoutguide.net`:

| Type | Name | Value |
|---|---|---|
| MX | `@` | `mailserver.purelymail.com` (the only MX record) |
| TXT | `@` | `v=spf1 include:_spf.purelymail.com ~all` |
| TXT | `@` | The ownership value from the Purelymail portal |
| CNAME | `purelymail1._domainkey`, `purelymail2._domainkey`, `purelymail3._domainkey` | `key1.dkimroot.purelymail.com`, `key2...`, `key3...` (DNS only) |
| CNAME | `_dmarc` | `dmarcroot.purelymail.com` (DNS only) |

Sequence:

1. Record the live DNS records of `scoutguide.net` and `iamjason.net`. The code names both domains.
2. Export the D1 messages as `.eml` files if the owner wants the old mail. The Worker truncated large messages, so the export is not complete.
3. Create the account, the domain and the four mailboxes. Add the ownership record and the DKIM records.
4. Disable Cloudflare Email Routing on the domain. One domain name can have only one MX set. Add the MX record immediately. Replace the SPF record. Add the DMARC record.
5. Send test mail in the two directions for each mailbox, with Gmail and one other provider.
6. Add each personal mailbox to the phone mail app. Enable two-factor authentication. Use app passwords.
7. Remove the Worker, its route, the D1 database, the `scout._domainkey` record and the Resend records. Remove a home IP address from each SPF record.
8. Test delivery for two weeks before the couple moves important accounts.

The mailbox work does not depend on the app code. The owner can do it at any time after phase 1.

### 11.3 Mail path of the app

Outbound alerts:

1. The app writes a row to `ops.outbox` (target user, subject, text, link).
2. The worker sends it as `scout@scoutguide.net` with SMTP submission on port 465 and an app password.
3. The row gets the status, the provider reply and the time. A temporary failure gets a retry with a delay.
4. No second send path starts automatically. The direct SMTP code and `dkimpy` go away.
5. Push is the primary alert channel. Mail is the choice `mail` in a saved search.

Inbound listing alert emails:

1. Register `alerts@scoutguide.net` for saved searches at Zillow, Redfin and Realtor.com.
2. The connector `alert_mail` reads unseen messages with IMAP each 5 minutes.
3. It stores the raw bytes in `raw.mail_message` before the parse step. `Message-ID` is the duplicate key.
4. One parser for each sender extracts the address, the price and the signal type: new listing, price change or open house.
5. A parse failure is a row with a status. No message is lost.
6. The connector matches the address to `core.listing` with `address_key`. It writes a `core.listing_event` row with the kind `alert`.
7. The server never opens a link from an alert email. The links are tracking links to portals.
8. A processed message moves to a `Processed` folder. A job deletes it after 30 days.

Alert emails give signals between two RentCast pulls. They are not a full source.

The app has no mail client. Standard mail apps replace the Mail tab. Claude and Gemini get no mail tool.

## 12. Security and backups

### 12.1 Security decisions

| Topic | Decision |
|---|---|
| Authentication | Always on. No switch exists. The app refuses to start without a session key, a secret store key and database passwords. |
| Route guard | A FastAPI dependency on each router, also on the live event stream. No HTTP middleware gate. |
| Sessions | A table of sessions with a hashed random token, a device label, a last-seen time and a revoked flag. A host-only cookie with `HttpOnly`, `Secure` and `SameSite=Lax`. |
| Login | Password with Argon2, then TOTP. A rate limit on login, TOTP, `/authorize`, `/token` and `/register`. |
| TOTP | Encrypt the secret. Add recovery codes. A new enroll needs the password. |
| Roles | Two roles: admin and member. The roles editor goes away. |
| Keys | Two separate required keys: one for sessions, one for the secret store. |
| Database | Five roles with least privilege (section 3.2). No superuser for a client. A real password in `.env`. |
| Explorer and AI | No right on the `auth` schema. Read-only SQL uses its own role with a time limit. |
| Network | No published host port. The database is on an internal network only. The worker listens on no socket. |
| Cloudflare | Tunnel only. Read the visitor address from the Cloudflare header, and trust it only from the `edge` network. |
| Web app | A Content-Security-Policy, bundled assets, automatic escape in components, a URL scheme check for each stored link. CORS permits only the app origin. |
| Removed attack surface | The CAPTCHA proxy, the VNC screen, the webhook proxy, the generic fetch route and the custom scraper runner. Also `write_web_file`, the n8n single sign-on, the open WebSocket, the debug routes and the direct SMTP path. |
| Old secrets | The CAPTCHA token in the git history must never become valid again. Make a new tunnel token and new database passwords. |
| Images | A non-root user, a health check, a base image digest and a lock file with hashes. No APK files in the image. |
| CI | A green pipeline before the first feature. Jobs: lint, unit tests, all migrations on an empty PostGIS container, image build, gitleaks, dependency audit and the egress import check. |
| Old documents | Archive `scout-claude-code-build-prompt.md` and `PROGRESS.md` and mark them as replaced. They direct an agent to n8n, ntfy and Tailscale-only access. |

### 12.2 Backups

1. Each night, a script on the Unraid host runs `pg_dump -Fc` and `pg_dumpall --globals-only` inside the `db` container.
2. The script writes both files to an array share, for example `/mnt/user/backups/scout/`.
3. The script verifies the dump with `pg_restore --list`.
4. The script encrypts both files and copies them to a Cloudflare R2 bucket with rclone. Estimate: about 1 GB of the free 10 GB.
5. The script keeps 7 daily, 4 weekly and 6 monthly files.
6. The script writes one row to `ops.backup_log`. The app shows a warning if the newest row is older than 36 hours.
7. One time each quarter, restore the newest dump into an empty database and compare the row counts.
8. The script is in the repository. The Unraid schedule only calls it.

A file copy of the running data directory is not a usable backup. Worst-case data loss with this design: the changes of one day. Most rows can come again from a source or from `raw.record`. Notes and edits cannot, so the nightly dump protects them.

## 13. Build phases

Each phase ends with acceptance checks. A phase is complete only when each check passes.

### Phase 1: Safe base online (no data source requests)

Aim: a usable app is online again. The home IP address sends no request to a data source.

Work:

1. Protect the old data. Do the six steps of section 4.2. Also verify the Unraid autostart setting and record the Cloudflare configuration.
2. Check the home address reputation (section 6.5).
3. Send the three zero-cost questions: URE licensing, Redfin data contact, Utah Cultural Alliance. Create the RentCast account and the Ticketmaster key. The owner's wife checks "Custom apps" in Gemini.
4. Create the new repository layout and a green CI pipeline.
5. Create the new database with the dbmate migrations: schemas, roles, canonical tables, job tables.
6. Run the legacy import of section 4.3.
7. Build the `app` image: authentication always on, sessions, TOTP, read API, map GeoJSON, read-only explorer.
8. Build the web app: the Map view with the listing layer and the campground layer, the Data view, Settings and Account.
9. Build the `worker` image: it starts, writes a heartbeat, and each provider is disabled.
10. Start `db`, `app`, `worker` and `cloudflared`. Remove the seven old containers after the checks pass.
11. Start the nightly backup.

Acceptance checks:

- `https://app.scoutguide.net/ui` shows the login, and after login the map, on a desktop browser, the Android phone and the iPhone.
- A request without a session to each API route returns HTTP 401. An automated test covers each route.
- The map shows the moved Boise listings with a "data from before 2026-11-03" mark. Moved rows plus archived rows equal 13,132.
- `jobs.request_log` has 0 rows after 48 hours. Each provider has `enabled = false`.
- A 24-hour packet capture on the Docker bridge shows only the Cloudflare tunnel and DNS from the Scout containers.
- `docker ps` shows four containers. No container publishes a host port. No caddy, n8n, ntfy or scraper container exists.
- The explorer lists the `core`, `raw`, `jobs` and `ops` tables. It does not list `auth` tables. A query on `auth.app_user` with the role `scout_explorer` fails.
- One encrypted dump is on the array share and in R2. A restore into an empty database gives equal row counts.
- CI is green.

### Phase 2: Listing platform

Work:

- The connector framework, the egress module and the ledger.
- The Jobs page.
- The area polygons.
- The RentCast connector and the "reprocess" job.
- The listing API with typed filters.

Acceptance checks:

- The count test with `includeTotalCount` used 10 requests or fewer. The counts are in `jobs.run`.
- After the first full pull, the active listing count for each county is 70% or more of the Realtor.com-basis count in section 5.3 (design threshold). If not, evaluate the fallback before more work.
- Each listing row shows its source, its run and its raw record in the provenance drawer.
- A "reprocess" run builds the listing rows again from `raw.record`. `jobs.request_log` gets 0 new rows.
- A second pull with no source change adds 0 `raw.record` rows and 0 `core.listing_event` rows.
- Tests pass for the off-market rule: a partial pull marks nothing, and two complete pulls without a listing set `off_market`.
- Egress tests A, B, E and F of section 6.3 pass. Test C passes after the first week.
- The Jobs page shows the requests of the month and the projected cost. The projection is 50 USD or less.
- The Utah map shows listings from Lehi to south Weber County and none in Ogden.

### Phase 3: Explorer edits, notes and AI access

Work: the explorer write path, the audit log, undo, `core.note`, the MCP tool set, the OAuth server, the Cloudflare settings.

Acceptance checks:

- An edit of a listing column in the explorer writes an audit row. The next pull does not replace the value. Undo restores the old value.
- A hidden place stays hidden after the next pull.
- `curl -sI https://app.scoutguide.net/mcp` returns HTTP 401 with the `WWW-Authenticate` header and no redirect.
- The MCP Inspector completes the OAuth flow against the public URL.
- The owner adds the connector in Claude, authenticates as the admin user, and calls `search_listings` and `save_note` from the Claude Android app.
- The owner's wife adds the custom app in Gemini, authenticates as the member user, and calls `search_listings` and `save_note` from the Gemini iPhone app. If Gemini has no "Custom apps" option, the same test passes with her Claude account.
- The note rows show `ai:<user id>:<client>` and a row in `ops.mcp_call` for each call.
- The member token cannot call `request_refresh` or `merge_records`.
- `query_data` refuses a write statement, fails on `auth.app_user`, and stops a 10-second query at 5 seconds.
- The write rate limit stops call 31 in one hour.

### Phase 4: Places, events and the news feed

Work: the Overture, OSM, NowPlayingUtah, Ticketmaster and RSS connectors, the geocode cache, the place and event layers, the Feed view, `add_place` and `add_event`.

Acceptance checks:

- The Salt Lake Valley box has about 4,484 filtered Overture food and drink places before the BrightQuery rule (measured reference value). The map shows a layer for each category in both regions.
- A place with data from Overture and OSM shows two raw records and the source of each column.
- The Utah area has about 860 unique NowPlayingUtah events (estimate). Boise has Ticketmaster events.
- A show that is in both sources (for example at The Depot) is one event row with two raw records.
- A series at one venue shows as one pin with the next date.
- A Ticketmaster event disappears 30 days after its end.
- The Feed shows news for each region. News is not a map layer.
- Gemini adds a farmers market with `add_event`, and the map shows it within 2 minutes.
- The ledger shows fewer than 300 requests each day for all providers (estimate), and each host is in the allowlist.

### Phase 5: Phones

Work: (5a) manifest, service worker, Web Push, drive mode. (5b) Capacitor shells, Apple and Google push, TestFlight, Play internal testing.

Acceptance checks:

- 5a: the PWA installs on the iPhone Home Screen and in Android Chrome.
- 5a: a saved search with `notify = push` sends a Web Push message to both phones for a new matching listing.
- 5a: on a test drive, the drive mode shows the 4 nearest listings and changes them as the car moves. The screen stays on. The test passes on both phones.
- 5a: the ledger shows 0 requests to a data source from the drive.
- 5b: the TestFlight build runs on the wife's iPhone. A push message arrives while the phone is locked.
- 5b: the Android app installs from the Play internal testing link. The old APK is removed from each phone.
- The MapLibre map recovers after the app returns from the background on both phones.

### Phase 6: Email

Work: the mailboxes and the DNS change (section 11.2), `ops.outbox` mail send, the `alert_mail` connector, removal of the Worker and D1.

Acceptance checks:

- A message from Gmail arrives in each personal mailbox in the phone mail app. A reply arrives at Gmail and passes SPF, DKIM and DMARC.
- A saved search with `notify = mail` sends a message from `scout@scoutguide.net`. `ops.outbox` shows the status.
- A portal alert email becomes a `raw.mail_message` row and a `core.listing_event` row within 10 minutes.
- The ledger shows no request to a host from an alert email link.
- The Worker, the D1 database, the `scout._domainkey` record and the unused Resend records are removed. No SPF record names the home IP address.
- No code can open port 25. The allowlist has no such host.

### Phase 7: Comparison and reference layers

Work: the market file loaders, the federal measures, the Utah reference layers, parcel facts, `core.listing_context`, the Compare view, the reference layer group on the map.

Acceptance checks:

- The area cards show Southeast Boise next to a Utah area. Each value shows its period and its source.
- The trend chart shows one measure from 2012 to the newest month for two areas.
- `compare_areas` returns the same numbers as the Compare view.
- One MCP question with four conditions returns rows. The conditions are: a price below 700,000 USD, a low liquefaction class, a position outside the wildfire boundary, and a TRAX station within one mile.
- Each reference layer shows its last import date and its attribution.
- A disabled Redfin Data Center provider removes no table and breaks no view.

### Phase 8: Car screens and optional enrichment

Work:

- The Android Auto POI module and its release on the Google Play internal track.
- Optional: a CarPlay Live Activity.
- Optional: Google place IDs with the Places UI Kit.
- Optional: the Utah DABS and TTB lists.
- Optional: the background drive mode.

Acceptance checks:

- The car module shows nearby listings on the Desktop Head Unit.
- The app shows in Android Auto in the owner's car after an install from the internal track.
- "Navigate" starts a Google Maps route to the listing.
- The result of `isAppDrivenRefreshEnabled()` in the car is recorded, and the update method agrees with it.
- Each optional part has its own provider switch and its own cost line of 0 USD with a budget alert.

## 14. Monthly cost

Budget basis from the owner decisions: 50 USD each month is acceptable for listing data. The Apple Developer Program at 99 USD each year is acceptable. All other costs must be near zero.

| Item | Cost each month | Type | Note |
|---|---|---|---|
| Listing data: RentCast, Developer plan | **About 34 USD** | Estimate | 222 requests. The hard limit of 300 requests keeps it at 50 USD or less. |
| Apple Developer Program | 8.25 USD | Fact (99 USD each year) | Necessary for the iPhone app from phase 5b. The owner accepted it. |
| Mailboxes: Purelymail | 0.83 USD | Fact (10 USD each year) | **Email costs money, but the amount is small.** |
| **Map tiles** | **0 USD** | Fact | **Map tiles cost no money.** OpenFreeMap is free with no key. The fallback file is on disk. |
| Cloudflare Tunnel, DNS | 0 USD | Fact | The owner has the account. |
| Cloudflare R2 for backups | 0 USD | Estimate | About 1 GB of the free 10 GB. |
| Places: Overture, OpenStreetMap | 0 USD | Fact | |
| Events: NowPlayingUtah feed, Ticketmaster API | 0 USD | Fact | Ticketmaster: 5,000 calls each day in the free quota. |
| News: RSS | 0 USD | Fact | No paid AI curation. |
| Market files, federal data, Utah and Idaho layers | 0 USD | Fact | |
| Geocoders: Census, Photon | 0 USD | Fact | |
| Push: Web Push, Apple, Google | 0 USD | Fact | |
| MCP access from Claude and Gemini | 0 USD added | Fact | The wife's existing Google AI Pro plan is not part of this budget. A free Claude account permits one custom connector. |
| Domain `scoutguide.net` | Already paid | | |
| **Total, recurring** | **About 43 USD** | Estimate | |
| **Maximum with the listing limit in use** | **About 59 USD** | | 50 for listings, 9.08 for Apple and mail. |

One-time costs: Google Play developer account, 25 USD (for the Android app and Android Auto).

Options that cost more. This proposal does not select them.

| Option | Cost each month | Flag |
|---|---|---|
| RentCast Foundation plan (daily full refresh) | 74 USD | More than the budget |
| HasData Startup, monthly payment | 59 USD | More than the budget |
| Intermountain MLS feed for Boise | 100 USD | More than the budget |
| Fastmail Duo (mail fallback) | 8 USD | In the budget, but not near zero |
| Chat screen with the Gemini API (AI fallback) | 2 to 7 USD (estimate) | In the budget |
| URE licence for Utah | Not published | Unknown until URE answers |

## 15. Risks and unknowns

| # | Risk or unknown | Effect | Control |
|---|---|---|---|
| 1 | RentCast coverage in Utah and Idaho is a vendor statement. No independent test exists. | The map can miss listings. | The count test and the 70% check in phase 2. HasData is the fallback and costs more than the budget with monthly payment. |
| 2 | RentCast has no photos, no open-house data and no pending status. | The listing card and the drive mode show facts only. | Portal links, alert emails, and the URE question. The owner must accept this limit or pay more. |
| 3 | The true number of RentCast requests for one full refresh is an estimate (30). | The schedule may not fit in 300 requests. | The count test. Reduce the daily query or the refresh rate before a plan change. |
| 4 | The Gemini "Custom apps" option can be absent in the wife's account. Google does not document the OAuth flow for custom apps fully. | Gemini cannot connect. | The two-minute check in phase 1. Fallbacks: a free Claude account, then a Gemini API chat screen. |
| 5 | No real test of the OAuth server with the Claude and Gemini phone apps exists. Both clients are strict. | Phone access for the AI is late. | MCP Inspector first. Serve both metadata documents. Fallback: WorkOS AuthKit as the authorization server at 0 USD. |
| 6 | FastMCP 4.x and Procrastinate 3.11 have very new releases. | A defect or a breaking change. | Exact pins, a 14-day age rule, tests. Fallbacks: the official MCP SDK classes, and the hand-written queue from the scheduler report. |
| 7 | Cloudflare bot settings can block Anthropic or Google calls. | A 403 response that the app did not create. | The three settings in section 8.4. Test from the real apps. |
| 8 | The owner's app owns security code (OAuth, sessions). | A defect exposes the data. | Two users, TOTP on the consent page, an exact redirect allowlist, hashed tokens, rate limits, tests. |
| 9 | Prompt injection through event, news or listing text. | An AI adds or hides rows. | Typed tools, no delete, no free URL, rate limits, audit log with undo. |
| 10 | The secret key file can be lost before the copy. The live values of `SCOUT_AUTH_REQUIRED` and `SCOUT_SECRET_KEY` are not known. | Stored API keys are lost. | Copy the file first. The plan enters the necessary keys again in each case. |
| 11 | The old stack can start again (compose file, Unraid autostart). | Scrape traffic from the home IP address in about 60 seconds. | Rename the compose file and verify the autostart setting as the first step of phase 1. |
| 12 | The cause of the Amazon restrictions is probable, not proven. | The restrictions can return for a different reason. | The reputation checks. The ledger gives proof of what Scout sent. |
| 13 | Purelymail is a small provider with six status notices in 12 months. | Mail delay or loss. | The two-week test. Keep the old addresses as recovery addresses. Fastmail is the fallback. |
| 14 | OpenFreeMap can stop at any time without notice. | The basemap is blank. | The PMTiles file on disk. The change is one style URL. |
| 15 | NowPlayingUtah has not confirmed that a daily read is acceptable. Ticketmaster venue coverage is not tested. Boise has no local calendar source. | Event gaps. | The two pre-build checks. `add_event` through the UI and the AI. |
| 16 | The Redfin Data Center files have no stated licence, and Redfin moved them one time. | The comparison loses sale price for each square foot and months of supply. | The question to Redfin. Its own provider switch. Realtor.com and Zillow files continue. |
| 17 | Legacy data quality: mixed status spellings, text values in JSONB, wrong off-market marks. | Wrong rows after the move. | The status `unknown`, a reject report, row count checks. RentCast confirms each Boise listing again. |
| 18 | The address match can join two units at one street address, or miss a match. | A wrong history, or a duplicate home. | The unit is part of `address_key`. `merge_records` and undo. A property table later if a second source arrives. |
| 19 | Area polygons decide the comparison numbers. The research excluded West Haven. The Boise area does not include Canyon County. | Wrong or incomplete statistics. | The owner reviews the area list in the explorer in phase 2. |
| 20 | MapLibre in the iPhone web view: memory use and the return from the background have open defect reports. | The map stops after a background period. | Make the map again after a lost WebGL context. Test on both phones in phase 5a. |
| 21 | The shell loads the web app from the server (`server.url`), which Capacitor does not intend for production. TestFlight builds stop after 90 days. | The iPhone app stops if the owner misses a rebuild. | The day-60 reminder. The PWA continues to work. |
| 22 | Android Auto: the automatic list update depends on the car host. No detailed report of a self-built template app from internal testing in a real car exists. Google closes inactive developer accounts. | The car list changes only after a tap. | The Desktop Head Unit test and the car test before a promise. The phone drive mode is the fallback. |
| 23 | The Android keystore and the build container are not in the repository. | The new app cannot update the old app. | A new package name and a new key. Remove the old APK. |
| 24 | The URE licence needs a Utah agent, a broker and approval. The fee is not published. | No official MLS feed. | The rebuild does not depend on it. |
| 25 | The Utah and Idaho driver distraction statutes were not read. | Legal risk for use by the driver. | A passenger operates the phone. The owner reads both statutes. |
| 26 | The request for "three containers" has four processes with the tunnel connector. | A different count on the Unraid page. | Stated in section 1.1. The connector can go into the `app` image. |
| 27 | No tests exist for the old code. | A rewrite can omit a behavior that the owner uses. | The code reports are the specification. Write tests first for the queue policy, the merge rules and the reconcile rule. |
| 28 | The live web files on the server can differ from the repository. | A lost UI change. | Compare the bind-mount folder with git before the old server is cleaned. |

Open questions for the owner:

1. Are listing cards without photos acceptable at the start?
2. Which address names do the two mailboxes get?
3. Does the Boise area include Nampa, Caldwell and Middleton?
4. Does the Utah area include West Haven?
5. Which Android phone, Android version and car does the owner use? Is Android Auto wired or wireless?
6. Does the couple have a Utah agent who can sponsor a URE licence request?
7. Does the wife accept a free Claude account if Gemini has no "Custom apps" option?
