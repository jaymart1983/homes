# Code analysis: database schema and migrations

Date: 2026-11-14.
Part: database schema and migrations.
Size: 16 files, 585 lines.

## 1. Summary

- The SQL files define 26 tables. A script creates one more table (`us_states`). The code uses two tables (`users`, `secrets`) that no file defines.
- There is no migration runner and no migration ledger. A new database built from the repository fails at migration 014.
- The `listings` columns in the repository match the live database profile. I found no drift in that table.
- `listing_snapshots` gets one row for each listing at each scrape, with or without a change. It holds 626,060 rows and 55% of the live database size.
- `listings.details` hides 20 fields in JSONB. The code filters and sorts on many of them.
- Provenance is weak. A row has a source label and, for listings, two timestamps. No row links to the run that wrote it. No row records who edited it.
- There is no canonical place table. Restaurants, coffee shops, wineries, breweries, shopping and entertainment have no table at all.
- A location is one point and one radius. That shape cannot describe the Salt Lake corridor from Lehi north to Ogden.
- One Postgres superuser role and one `public` schema serve the backend, the MCP server and n8n. About 110 n8n tables share that schema.
- This part makes one outbound request for each manual run of `states.py`. It makes no scrape requests.
- Recommendation: create a new schema in a new database. Migrate the useful rows with a script. Do not alter the old schema in place.

## 2. Scope and method

I read each file in the list fully:

- `scout/db/schema.sql`
- `scout/db/migrations/002_phase2.sql` to `014_roles.sql` (13 files)
- `scout/db/seed.py`
- `scout/db/states.py`

I also read parts of these files to learn which code writes each table and each JSONB key:

- `scout/docker-compose.yml` (database service and n8n database settings), `README.md`, `scout/PROGRESS.md`, `.github/workflows/ci.yml`
- `scout/backend/app/db.py`, `scheduler.py`, `mcp_server.py`
- `scout/backend/app/routers/realestate.py`, `scrape.py`, `listings.py`, `meta.py`, `events.py`, `locations.py`, `campgrounds.py`
- `scout/backend/app/services/realestate.py`, `recreation.py`, `overpass.py`, `news.py`, `auth.py`, `secrets.py`, `area_context.py`
- `scout/scraper/app/sites/redfin.py`, `events.py`

Limits:

- I did not read `.env` or `CREDENTIALS.local.txt`. I did not use SSH. I did not start or stop a container.
- I did not connect to the live database. Each live number in this report comes from the profile in the task context (measured 2026-11-14).
- I did not run the code or the SQL.

All paths are relative to the repository root. Short names such as `scheduler.py` mean `scout/backend/app/scheduler.py`.

Term: "provenance" means the record of where a row came from, when, and who changed it.

## 3. Components

| # | Component | Files | Purpose | Quality | Verdict |
|---|---|---|---|---|---|
| 1 | Base schema file | `schema.sql` | Create PostGIS and the first 12 tables on an empty data folder. | Fair | Rewrite |
| 2 | Migration set and process | `migrations/002` to `014` | Add tables and columns after the first release. | Poor | Rewrite |
| 3 | `listings` | `schema.sql:12-30`, `003:39-42` | One row for each listing from each source. | Fair | Refactor |
| 4 | `listing_snapshots` | `schema.sql:33-42` | Price and status history. | Poor | Rewrite |
| 5 | `campgrounds` | `schema.sql:45-52` | Campground points from OSM and recreation.gov. | Fair | Refactor |
| 6 | Campground availability tables | `schema.sql:54-84`, `125-134` | Sites, nightly availability, changes, watches. | Fair | Drop |
| 7 | `events` | `schema.sql:87-99`, `003:33-36`, `006` | Events from JSON-LD on event sites. | Fair | Refactor |
| 8 | `event_watches` | `003:23-30` | Record of event areas to monitor. | Poor | Drop |
| 9 | Legacy job tables | `schema.sql:102-120`, `143-150` | `scrape_jobs`, `job_runs`, `listing_area_pulls`. | Poor | Drop |
| 10 | `scrape_queue` | `003:3-20` | Job queue and recurring schedule in one table. | Fair | Refactor |
| 11 | `itineraries` | `schema.sql:136-141` | Saved route plans. | Fair | Drop |
| 12 | `notifications` | `004` | In-app notification log. | Fair | Refactor |
| 13 | `app_settings` | `005` | Key and JSONB value store. | Good | Keep |
| 14 | `locations` | `007` | Areas to keep fresh: label, point, radius, sources. | Fair | Rewrite |
| 15 | `api_tokens` | `008` | Hashed bearer tokens. | Fair | Refactor |
| 16 | Collections | `009` | User-defined record types in JSONB. | Fair | Drop |
| 17 | `pages` | `010` | Server-defined SPA tabs. | Fair | Drop |
| 18 | `scrapers` | `011` | Registry of generic CSS-selector scrapers. | Fair | Drop |
| 19 | Research tables | `012:6-38` | Tracked items and their change log. | Fair | Drop |
| 20 | `news_items` | `012:41-54`, `013` | News feed rows from RSS and AI curation. | Fair | Refactor |
| 21 | `roles` and `users.role` | `014` | Role-based permissions. | Good | Refactor |
| 22 | `users` and `secrets` | no file | Accounts and encrypted API keys. | Poor | Rewrite |
| 23 | Seed script | `seed.py` | Put 60 fake listings into a test database. | Poor | Drop |
| 24 | State boundary script | `states.py` | Load US state polygons. Tag each campground with a state. | Fair | Drop |
| 25 | n8n tables in `public` | not in the repository | About 110 tables that n8n created in the same schema. | Poor | Drop |

## 4. Table reference

### 4.1 Tables in `schema.sql`

| Table | Lines | Primary key | Foreign keys | Indexes (in addition to the primary key) | Live rows |
|---|---|---|---|---|---|
| `listings` | 12-30 | `id TEXT`, format `redfin:<id>` or `zillow:<zpid>` | none | `listings_geom_gix` GIST(`geom`). `listings_filters_ix` (`beds`, `price`, `is_open_house`). `listings_open_house_ix` partial. `listings_photo_pending_ix` partial (003). | 13,132 |
| `listing_snapshots` | 33-42 | `id BIGSERIAL` | `listing_id` to `listings`, cascade | `listing_snap_ix` (`listing_id`, `observed_at`) | 626,060 |
| `campgrounds` | 45-52 | `id TEXT`, three formats (see D7) | none | `campgrounds_geom_gix` GIST(`geom`) | 3,652 |
| `sites` | 54-59 | `id TEXT`, format `recreation_gov:<id>` | `campground_id` to `campgrounds`, cascade | none | not in profile |
| `availability_snapshots` | 62-73 | `id BIGSERIAL` | none | `avail_lookup_ix` (`campground_id`, `night`, `observed_at`) | not in profile |
| `availability_changes` | 76-84 | `id BIGSERIAL` | none | `avail_changes_recent_ix` (`detected_at DESC`) | not in profile |
| `events` | 87-99 | `id TEXT`, format `evt:<sha1 prefix>` | none | `events_geom_gix` GIST(`geom`). `events_time_ix` (`starts_at`). `events_area_ix` (`area`) (003). | 2,586 |
| `scrape_jobs` | 102-109 | `id TEXT` | none | none | not in profile |
| `job_runs` | 111-120 | `id BIGSERIAL` | `job_id` to `scrape_jobs`, cascade | `job_runs_ix` (`job_id`, `started_at`) | not in profile |
| `campground_watches` | 125-134 | `id BIGSERIAL` | none | unique (`campground_id`, `start_date`, `end_date`) | not in profile |
| `itineraries` | 136-141 | `id TEXT` | none | none | 15 |
| `listing_area_pulls` | 143-150 | `id BIGSERIAL` | none | none | not in profile |

Column notes:

- `listings`: `source_site`, `address`, `geom geography(Point,4326)`, `price INTEGER`, `beds INTEGER`, `baths REAL`, `sqft INTEGER`, `status TEXT`, `is_open_house`, `open_house_at`, `thumbnail_url`, `details JSONB`, `first_seen`, `last_seen`. Migration 003 adds `photo_state`.
- `listing_snapshots`: `price`, `status`, `raw JSONB`, `html_path`, `observed_at`.
- `campgrounds`: `provider`, `name`, `geom`, `meta JSONB`. The table has no timestamp column.
- `events`: `source`, `title`, `category`, `geom`, `starts_at`, `ends_at`, `size_estimate`, `meta JSONB`. Migrations add `venue`, `url`, `area` and `image`. The table has no ingest timestamp.
- All geospatial columns use `geography`. Distance results are in meters. The `<->` operator gives an index-assisted nearest-first sort (`schema.sql:3-4`).

### 4.2 Tables in the migrations

| Table | File and lines | Primary key | Foreign keys | Indexes (in addition to the primary key) | Live rows |
|---|---|---|---|---|---|
| `scrape_queue` | `003:3-20` | `id BIGSERIAL` | none | `scrape_queue_pick_ix` (`status`, `not_before`, `priority`) | not in profile |
| `event_watches` | `003:23-30` | `id BIGSERIAL` | none | none | not in profile |
| `notifications` | `004:3-11` | `id BIGSERIAL` | none | `notifications_recent_ix` (`id DESC`) | not in profile |
| `app_settings` | `005:2-6` | `key TEXT` | none | none | not in profile |
| `locations` | `007:4-14` | `id BIGSERIAL` | none | none | 10 |
| `api_tokens` | `008:3-14` | `id BIGSERIAL` | none | unique (`token_hash`). `api_tokens_hash_ix` (`token_hash`). | 2 |
| `collections` | `009:3-10` | `name TEXT` | none | none | 0 |
| `collection_records` | `009:12-23` | (`collection`, `id`) | `collection` to `collections`, cascade | `coll_rec_coll_ix`. `coll_rec_data_gin` GIN. `coll_rec_geom_gix` GIST. | 0 |
| `pages` | `010:2-12` | `slug TEXT` | none | none | 0 |
| `scrapers` | `011:3-18` | `name TEXT` | none | none | 0 |
| `research_items` | `012:6-26` | `id BIGSERIAL` | `listing_id` to `listings`, set null. `location_id` to `locations`, set null. | none | 0 |
| `research_events` | `012:29-38` | `id BIGSERIAL` | `item_id` to `research_items`, cascade | `research_events_ix` (`item_id`, `created_at DESC`) | not in profile |
| `news_items` | `012:41-54`, `013` | `id BIGSERIAL` | `location_id` to `locations`, set null | unique (`url_key`). `news_items_recent_ix` (`created_at DESC`). `news_items_area_ix` (`location_id`, `created_at DESC`). | 4,414 |
| `roles` | `014:5-26` | `name TEXT` | none | none | not in profile |

Other changes in the migrations:

- `003:33-35` adds `events.venue`, `events.url`, `events.area`.
- `003:39` adds `listings.photo_state` with the values `pending`, `done`, `skip`.
- `006:2` adds `events.image`.
- `013:2-5` adds `news_items.image_url`, `category`, `relevance`, `ai`.
- `014:29-32` adds `users.role` with a foreign key to `roles(name)`.

### 4.3 Tables with no SQL file

| Table | Evidence | Columns that the code uses |
|---|---|---|
| `users` | `services/auth.py:119`, `153`. `014:29` alters it. | `email`, `pw_hash`, `role`, `is_admin`, `totp_secret`, `totp_enabled`, `created_at` |
| `secrets` | `services/secrets.py:50`, `60`, `77`, `84` | `name` (unique), `value`, `updated_at` |
| `us_states` | `states.py:34`, `42` | `name TEXT` primary key, `geom geometry(Geometry,4326)`, GIST index |

The live profile shows 2 rows in `users`. The table exists in the live database. Its definition exists only there.

## 5. Schema compared with the live database

| Item | Repository | Live profile | Result |
|---|---|---|---|
| `listings` columns | 15 columns in `schema.sql` plus `photo_state` in 003 | The same 16 columns | Match |
| `listings` geometry | `geom` can be null | Each row has a geometry | Consistent. The upsert skips a row with no coordinates (`routers/realestate.py:145-146`). |
| `listings` sources | Comment says `zillow`, `trulia`, `homes` (`schema.sql:14`) | redfin 13,031, zillow 101 | The comment is stale. |
| `listings` area | No area column | All rows are in the Boise area | No row for Salt Lake City exists. |
| `listing_snapshots` | One insert for each upsert (`routers/realestate.py:164-166`) | 626,060 rows, 99 MB | About 48 rows for each listing. 55% of 181 MB. |
| `events.source` | Comment says `ticketmaster`, `seatgeek` (`schema.sql:89`) | All 2,586 rows are `jsonld` | The comment is stale. One source only. |
| `locations` | Default radius 25 miles (`007:9`) | 10 rows, all Idaho, each 25 miles | Each row uses the default. No Utah row. |
| `itineraries` | Route planner storage | 15 rows | The owner removes the route planner. No migration is necessary. |
| Empty tables | `collections`, `collection_records`, `pages`, `scrapers`, `research_items` | 0 rows each | Phases D, E, G and the research feature have no data. |
| `users` | No definition | 2 rows | Drift. See D1. |
| `api_tokens` | `008` | 2 rows | Match. |
| Extensions | `postgis` only (`schema.sql:9`) | `postgis` 3.4.3, `fuzzystrmatch`, `uuid-ossp` | The repository does not create two of them. The backend code uses neither. |
| n8n tables | n8n uses the same database and user (`scout/docker-compose.yml:140-144`) | About 110 tables in `public` | The app tables and the n8n tables share one schema. |

Notes:

- The source of `fuzzystrmatch` and `uuid-ossp` is probably the PostGIS image and n8n. This is an inference. I did not verify it.
- The profile gives no row count for 13 tables. Section 12 lists the counts that the owner must measure before the migration.

## 6. Weak points

### 6.1 JSONB fields that hide columns

`listings.details` (`schema.sql:25`) holds 20 fields.

| Key | Writer | Readers | Correct home |
|---|---|---|---|
| `listing_url` | `routers/realestate.py:163` | 16 SQL references in 5 files | Column |
| `agent` | `routers/realestate.py:163` | Detail response (`meta.py:111-112`) | Column |
| `pull_area` | `routers/realestate.py:163` | `routers/realestate.py:126` | Foreign key to an area |
| `miss` | `routers/realestate.py:119-120` | `routers/realestate.py:121-129` | Column `miss_count` |
| `removed_at` | `routers/realestate.py:122` | `meta.py` (3 references) | Column `off_market_at` |
| `facts_state` | `scheduler.py:174-183` | `routers/scrape.py:121-125` | Column |
| `photos`, `photos_miss` | `scheduler.py:514`, `519`, `meta.py:166` | `meta.py:139-143` | Child table |
| `facts.year_built`, `lot_sqft`, `lot_size`, `property_type`, `stories` | `scout/scraper/app/sites/redfin.py:234-238` | `meta.py:422-423` and others | Columns |
| `facts.price_per_sqft`, `hoa`, `tax_amount`, `tax_year`, `assessment` | `redfin.py:239-243` | `meta.py:413-416` | Columns |
| `facts.days_on_redfin`, `facts.list_date` | `redfin.py:244`, `scheduler.py:176-181` | `meta.py:415` | Column `list_date` |

Results of this design:

- Each numeric read needs a cast from text, for example `NULLIF((details->'facts'->>'assessment'),'')::float` (`meta.py:416`).
- No index covers these fields. No constraint checks them.
- The field names are specific to Redfin (`days_on_redfin`). A paid listing source will not use the same names.
- A raw data explorer shows one JSON blob. A user cannot sort or edit one field safely.
- Two write paths disagree. The scraper path merges `details` (`routers/realestate.py:158`). The RapidAPI path (`POST /realestate/pull`) replaces `details` and erases the facts (`services/realestate.py:295`).

Other hidden fields:

| Column | Hidden content | Evidence |
|---|---|---|
| `campgrounds.meta` | OSM tags (`operator`, `access`, `website`, `fee`, `tourism`, `addr:city`, `addr:state`) mixed with derived values (`city`, `state`, `geo_checked`) and `preview_image_url` | `services/overpass.py:70-72`, `scheduler.py:379-390`, `services/recreation.py:96`, `states.py:47` |
| `events.meta` | `address`, `description` | `scout/scraper/app/sites/events.py:112` |
| `scrape_queue.params` | `location_id`. It is a foreign key to `locations` with no constraint. | `scheduler.py:263-282` |
| `locations.sources` | A JSON array of strings in place of a child table or a `TEXT[]` | `007:10` |
| `itineraries.payload` | The full route response | `002:20` |
| `research_items.notify` | Five boolean flags | `012:15-16` |

The city of a listing is also hidden. The code derives it with `split_part(address, ',', 2)` in 6 places (`meta.py:258`, `412`, `586`, `services/ai.py:44`, `51`, `53`). There is no `city`, `state` or `postal_code` column.

### 6.2 No provenance

What exists now:

- `listings`: `source_site`, `first_seen`, `last_seen`, and the URL inside JSONB.
- `campgrounds`: `provider` only. The table has no timestamp. A stale row cannot be found.
- `events`: `source`, `url`, `area` (a text label). The table has no ingest timestamp.
- `news_items`: `source` (the publisher), `url`, `created_at`, `ai`, `location_id`.

What is missing:

- No row links to the job that wrote it. `scrape_queue.result` holds counts only.
- The scraper write path keeps no raw payload. Only the RapidAPI path writes `listing_snapshots.raw` (`services/realestate.py:301-302`). The scheduler does not call that path.
- No table records who created or changed a row. A user, an AI client and a scraper look the same.
- No source registry exists. The source is a free text label in each table.
- Scraped values and edited values share one column. The next scrape replaces an edit (`routers/realestate.py:154-156`).
- A deleted row returns at the next scrape, because the upsert creates it again.
- `first_seen` is the first scrape time. The list filter uses it as the list date (`routers/listings.py:57`).

These gaps block two targets. The AI must add data, and the explorer must edit data. Both need protection from the next scrape.

### 6.3 No canonical place table

- Campgrounds have their own table. Event venues are a text column (`events.venue`).
- Restaurants, coffee shops, wineries, breweries, shopping and entertainment have no table.
- The backend gets nearby points of interest from Overpass at request time. It keeps them in process memory for 24 hours (`services/area_context.py:12-13`, `37-38`). The database does not hold them.
- The collections feature was the generic answer. It stores each record as one JSONB value. It is empty in the live database.
- The map must overlay all data types. Now each type needs a different query and a different endpoint.

### 6.4 No stable identity across sources

- The listing key is the source id. The same home on Redfin and Zillow is two rows. The live data has 101 Zillow rows.
- There is no property record. A relisted home gets a new source id and loses its price history.
- The event key is a hash of title, start and venue (`scout/scraper/app/sites/events.py:87-106`). A changed title makes a second row.
- The campground key has three formats. See D7.

### 6.5 Areas are a point and a radius

- `locations` holds `lat`, `lng` and `radius_mi` (`007:7-9`). There is no geometry column.
- The owner wants Lehi north to Ogden, without Ogden. That corridor is about 57 miles long (estimate from the two latitudes) and narrow.
- One circle cannot describe it. Several circles overlap and include the lake and the mountains.
- Southeast Boise is a part of one city. A city name cannot select it. It needs a polygon or a ZIP code list.
- A listing links to its area by a text label in JSONB (`details.pull_area`). A changed label breaks the off-market check (`routers/realestate.py:126`).

### 6.6 History design

- The upsert adds a snapshot each time, with or without a change (`routers/realestate.py:164-166`).
- The invest query runs a window function on the full snapshot table for each request (`meta.py:433-438`).
- The same pattern in the Salt Lake corridor will multiply the growth.
- `availability_snapshots` uses the same append-each-time pattern (`services/recreation.py:194-199`).

### 6.7 No controlled values and few constraints

- `listings.status` is free text. Sources use different case and spacing. One query normalizes it (`routers/listings.py:46-48`). Another query does not (`meta.py:418`).
- `scrape_queue.status` has no check. The comment lists `error` and `blocked` (`003:9`). The code never writes them. The code writes `needs_approval`, which the comment omits (`scheduler.py:620`).
- `scrape_queue.kind` has 13 values in code (`scheduler.py:563-577`). The comment lists 5 (`003:5`).
- Three campground tables carry `campground_id` with no foreign key (`schema.sql:65`, `78`, `127`).
- No unique rule prevents two recurring queue rows for the same location and kind.
- No table has a comment (`COMMENT ON`). An AI client and the explorer get no description of a column.

### 6.8 One role and one schema

- The compose file creates one database role (`scout/docker-compose.yml:9-11`). In the Postgres image, that role is a superuser.
- The backend, the MCP server and n8n all connect with that role (`scout/docker-compose.yml:32-34`, `140-144`).
- All tables are in `public`. The app tables, the auth tables and about 110 n8n tables share it.
- A raw data explorer for "all tables" would list the n8n tables and the secret tables too.

## 7. Defects

| ID | Severity | File and line | Defect |
|---|---|---|---|
| D1 | High | `scout/db/migrations/014_roles.sql:29` | The file alters `users`. No file creates `users`. On a new database, this statement fails. `secrets` has the same gap (`services/secrets.py:50`). `scout/PROGRESS.md:365` lists the recovery as open work. |
| D2 | High | `scout/docker-compose.yml:13`, `README.md:88-91` | No runner and no ledger. Postgres applies `schema.sql` only on an empty data folder. The migrations need a manual shell loop. The loop does not stop on an error. |
| D3 | High | `scout/db/schema.sql:33-42`, `routers/realestate.py:164-166` | The upsert writes a snapshot row each time, with or without a change. Result: 626,060 rows for 13,132 listings. |
| D4 | High | `scout/db/schema.sql:25` | `details` hides 20 fields. See section 6.1. |
| D5 | High | `scout/db/seed.py:42` | `TRUNCATE listings CASCADE` runs with no guard. The cascade also empties `listing_snapshots`, `research_items` and `research_events`. The target database comes from environment variables. |
| D6 | High | `scout/docker-compose.yml:9-11`, `mcp_server.py:43-53` | One superuser role serves all clients. The MCP tool `db_query` accepts any text that starts with `select`. See section 9. |
| D7 | Medium | `services/recreation.py:75`, `94`, `services/overpass.py:67`, `scout/db/seed.py:85` | Campground ids have three formats: a bare number, `osm:<type>/<id>`, and `idaho:<slug>`. |
| D8 | Medium | `services/recreation.py:176`, `186` | `sites.id` has the prefix `recreation_gov:`. `availability_snapshots.site_id` has no prefix. The two columns cannot join directly. |
| D9 | Medium | `services/overpass.py:89-90` | The weekly OSM refresh replaces `campgrounds.meta`. That erases `city`, `state` and `geo_checked`, which other jobs wrote (`scheduler.py:379-390`, `states.py:46-51`). |
| D10 | Medium | `scout/db/schema.sql:125-155` | These lines repeat `002_phase2.sql:5-40`. Two files define the same objects. |
| D11 | Medium | `scout/db/migrations/007_locations.sql:7-9` | An area is a point and a radius. See section 6.5. |
| D12 | Medium | `scout/db/schema.sql:21`, `scout/db/migrations/003_scrape_queue.sql:9` | Status columns are free text with no check. The comments do not match the code. See section 6.7. |
| D13 | Medium | `scout/db/schema.sql:62-84`, `125-134` | Three tables hold `campground_id` with no foreign key. Two of them also hold `site_id` with no foreign key. Orphan rows are possible. |
| D14 | Medium | `scheduler.py:456-459` | The event upsert updates only `title`, `starts_at`, `venue`, `geom` and `image`. A changed `url`, `ends_at`, `category` or `meta` is lost. |
| D15 | Medium | `services/news.py:151` | `url_key` is the first 500 characters of the URL. Two URLs for one article can make two rows. |
| D16 | Low | `scout/db/migrations/008_api_tokens.sql:14` | `api_tokens_hash_ix` repeats the index of the unique constraint at line 6. |
| D17 | Low | `scout/db/migrations/004_notifications.sql:11` | `notifications_recent_ix (id DESC)` repeats the primary key index. Postgres can scan that index in reverse. |
| D18 | Low | `scout/db/schema.sql:30` | `listings_filters_ix (beds, price, is_open_house)` probably has low value. The list query uses range filters on `beds` and `price`, and it sorts on `last_seen` by default (`routers/listings.py:51-65`). I did not examine a query plan. |
| D19 | Low | `scout/db/schema.sql:72-73` | `avail_lookup_ix` has no `site_id`. The poll runs one lookup for each site and night (`services/recreation.py:141-147`, `185`). |
| D20 | Low | `routers/listings.py:61-62` | The bounding box filter uses `ST_Y(geom::geometry) BETWEEN`. The GIST index cannot serve it. |
| D21 | Low | `scout/db/schema.sql:54-59` | `sites.campground_id` has no index. |
| D22 | Low | `scout/db/states.py:35-41` | `TRUNCATE us_states` and the inserts run with no transaction. A failure leaves a partial table. |
| D23 | Low | `scout/db/states.py:20` | The script downloads from the `master` branch of a third-party GitHub repository. There is no pinned commit and no checksum. |
| D24 | Low | `scout/db/migrations/014_roles.sql:20-25` | The seeded permissions name features that the rebuild removes (`route`, `invest`, `neighborhoods`, `camp:watch`). |
| D25 | Low | `scout/db/migrations/` | There is no file 001. `scout/PROGRESS.md:365` names lost files `008_secrets` and `009_users`. Other files now use those numbers. |
| D26 | Low | `scout/db/migrations/014_roles.sql:3-4` | `users.is_admin` repeats `users.role`. The code must keep both in step (`services/auth.py:201`). |
| D27 | Low | `scout/db/schema.sql:19` | `baths REAL` is a binary float. A decimal type is safer for values such as 2.5. |

## 8. Dead code and unused objects

| Object | Location | State |
|---|---|---|
| `listings.open_house_at` | `schema.sql:23` | Never written. |
| `listings.is_open_house` and two indexes | `schema.sql:22`, `30`, `154-155` | Only `seed.py:59` writes a true value. |
| `listing_snapshots.raw` | `schema.sql:38` | Written only by the RapidAPI path. |
| `listing_snapshots.html_path` | `schema.sql:39` | Never written. |
| `events.size_estimate` | `schema.sql:95` | Never written. |
| `availability_snapshots.price` | `schema.sql:69` | Never written (`services/recreation.py:196-198`). |
| `listing_area_pulls.bbox` | `schema.sql:146` | Never written (`services/realestate.py:325`). |
| `scrape_jobs.schedule`, `scrape_jobs.meta` | `schema.sql:106-107` | Never written. |
| `scrape_jobs`, `job_runs`, `listing_area_pulls` | `schema.sql:102-120`, `143-150` | Only the RapidAPI path and the campground poll write them. The queue does not use them. |
| `event_watches` | `003:23-30` | One insert (`routers/events.py:112`). No code reads it. |
| Queue statuses `error`, `blocked` | `003:9` | In the comment only. |
| `collections`, `collection_records`, `pages`, `scrapers`, `research_items` | `009` to `012` | Empty in the live database. |
| `us_states` | `states.py:34` | The backend has no reference to it. |
| `seed.py` | whole file | Fake Zillow rows for a prototype. The comment at lines 62-63 refers to a RapidAPI key. |
| Stale comments | `schema.sql:14`, `47`, `89`, `104`, `106` | The value lists do not match the code. |

## 9. Security

| ID | Severity | Location | Finding |
|---|---|---|---|
| S1 | High | `scout/docker-compose.yml:9-11`, `32-34`, `140-144` | One superuser role for the backend, the MCP server and n8n. No client has least privilege. |
| S2 | High | `mcp_server.py:43-53` | `db_query` checks only that the text starts with `select` and has no semicolon. The superuser role can read `users.pw_hash`, `users.totp_secret`, `secrets.value`, `api_tokens.token_hash` and the n8n credential tables. The filter also permits `SELECT ... INTO`, which creates a table, and calls to server functions. I did not run a test. |
| S3 | High | `scout/db/seed.py:42` | A manual run against the live database erases the listing data. See D5. |
| S4 | Medium | `scout/db/migrations/009` to `014` | App tables, auth tables and n8n tables share `public`. A table browser cannot separate safe tables from secret tables by schema. |
| S5 | Medium | `routers/auth.py:100` | `users.totp_secret` appears to be stored as plain text. The core-auth report owns this item. |
| S6 | Low | `scout/docker-compose.yml:10`, `scout/db/seed.py:21`, `scout/db/states.py:23` | The default database password equals the user name. The compose file does not publish the Postgres port, so the exposure is the compose network only. |
| S7 | Low | `scout/db/states.py:20`, `30` | Unpinned download from a third-party repository. See D23. |
| S8 | Info | `scout/docker-compose.yml:52` | The compose file holds a hard-coded default for a capability token. I do not repeat the value. This item is outside this part. |

The hash design in `api_tokens` is sound. The table stores a SHA-256 hash and a display prefix (`008:1-2`, `6-7`).

## 10. Outbound network requests

| Source | Target | Purpose | From the home IP address | Volume |
|---|---|---|---|---|
| `scout/db/states.py:30` | `raw.githubusercontent.com` (one GeoJSON file) | Load US state boundaries | Yes. The usage text runs it in a container on the Unraid host (`states.py:7-9`). | One GET for each manual run. Estimate: fewer than 10 runs in total. |
| `scout/db/seed.py` | none | The script connects to Postgres only. | No | 0 |
| SQL files | none | — | No | 0 |

Notes:

- `seed.py:64-65` writes 60 image URLs for `picsum.photos` and 60 links for `zillow.com` into test rows. A browser that shows those rows loads the images from the client IP address. The script itself sends nothing.
- This part causes no risk to the reputation of the home IP address.

## 11. What a canonical data model must add

This section gives requirements and a table outline. The design phase makes the final choices.

### 11.1 Requirements

1. **A migration ledger and a runner.** Each file runs one time, in a transaction, in order. The backend or a deploy step runs it at start.
2. **Schemas by purpose.** Put content tables in one schema (for example `scout`). Put users, tokens, secrets and OAuth data in a second schema (for example `auth`). The explorer and the AI role see only the first.
3. **Database roles.** One owner role for migrations. One app role without superuser rights. One read-only role for AI SQL. One scraper role that can write only ingest tables.
4. **A source registry and a run log.** Each content row names its source and the run that last touched it.
5. **A standard provenance column set** on each content table. See 11.3.
6. **A canonical `place` table** with a kind. It holds restaurants, coffee shops, wineries, breweries, shopping, entertainment, campgrounds and event venues.
7. **An `area` table with polygons.** It replaces `locations`. Each listing, place and event gets its area by a point-in-polygon test.
8. **Typed listing columns.** Move the 20 JSONB fields to columns or child tables. Use neutral names such as `list_date` and `assessed_value`.
9. **A property identity.** One record for one physical home. Listings from different sources and different years link to it.
10. **Change-only history.** Write a history row only when price or status changes.
11. **Edit protection.** A field that a user or an AI changed must survive the next scrape. A hidden row must stay hidden.
12. **An audit log.** Record each insert, update and delete with the actor, the time, and the values before and after.
13. **Controlled values.** Use lookup tables or checks for status, kind and category. The explorer can then show a selection list.
14. **Foreign keys for each link.** No link in JSONB. No link by text label.
15. **Comments on each table and column.** The MCP server and the explorer can show them to the AI and to the user.
16. **Event time data.** Add a time zone name and an all-day flag. Link each event to a venue place.

### 11.2 Table outline

| Table | Replaces | Key content |
|---|---|---|
| `source` | Free text source labels | Slug, name, kind (scraper, api, feed, ai, user, import), network path (home IP, proxy, vendor API), enabled |
| `ingest_run` | `scrape_jobs`, `job_runs`, `listing_area_pulls`, `scrape_queue.result` | Source, area, start, end, status, rows seen, rows new, rows changed, request count, block flag, error |
| `raw_record` | `listing_snapshots.raw` | Source, external id, run, fetch time, URL, content hash, payload JSONB. A retention rule limits its size. |
| `job` | `scrape_queue` | Kind, area id, params, priority, status with a check, schedule fields, a unique rule for recurring jobs |
| `area` | `locations` | Slug, name, kind, `geom geography(MultiPolygon)`, parent area, enabled layers |
| `place_kind` | none | Restaurant, coffee, winery, brewery, shopping, entertainment, campground, venue, other. Map icon and layer name. |
| `place` | `campgrounds`, `events.venue`, in-memory points of interest, collections | Kind, name, `geom`, street, city, state, postal code, phone, website, hours, tags, status |
| `place_source` | `campgrounds.provider` and id prefixes | Place, source, external id, URL, first seen, last seen. Unique (source, external id). |
| `property` | none | Address parts, `geom`, normalized address key, parcel id, year built, lot size, property type, stories |
| `listing` | `listings` | Property, source, external id, URL, status, list price, list date, off-market date, sold price, sold date, beds, baths, sqft, HOA, tax, assessed value, agent, photo state, miss count, area |
| `listing_event` | `listing_snapshots` | Listing, time, kind (listed, price change, status change, removed, sold), price, status, run |
| `listing_photo` | `details.photos`, `thumbnail_url` | Listing, order, URL |
| `event` | `events` | Title, category, start, end, all-day flag, time zone, venue place, `geom`, URL, image, description, dedupe key |
| `news_item` | `news_items` | URL, URL hash (unique), title, publisher, summary, image, category, relevance, publish time, area |
| `note` | `research_items`, `research_events` | Target table and row, author, text, favorite flag, rating. For the couple and for AI clients. |
| `audit_log` | none | Time, actor kind, actor id, table, row key, action, before, after |
| `app_setting` | `app_settings` | Same design |
| `notification` | `notifications` | Add the target user and a read time |
| `map_feature` (view) | Separate endpoints for each type | One row shape for all layers: layer, id, title, subtitle, `geom`. The map reads this view. |

Design notes:

- Keep `geography(Point,4326)` and the GIST indexes. The "drive with me" feature needs only a nearest-first query on `listing.geom`. It needs no table.
- Use `geom && <envelope>` for bounding box filters. The GIST index can serve that form.
- Use a generated integer key for each table. Keep the source id in a unique (source, external id) rule.
- The `property` table is the largest design choice. A lighter option is an `address_key` column and a `duplicate_of` link on `listing`.
- Campground availability needs four tables. The owner's scope names campgrounds only as a map layer. I recommend no availability tables in the first release.
- News has no map position in the new scope. `news_item` needs an area link and no geometry.

### 11.3 Standard provenance columns

Put this set on `place`, `listing`, `event` and `news_item`:

```sql
source_id      integer     NOT NULL REFERENCES scout.source(id),
external_id    text,                       -- the id that the source uses
source_url     text,
first_seen_at  timestamptz NOT NULL DEFAULT now(),
last_seen_at   timestamptz NOT NULL DEFAULT now(),
last_run_id    bigint      REFERENCES scout.ingest_run(id),
created_at     timestamptz NOT NULL DEFAULT now(),
updated_at     timestamptz NOT NULL DEFAULT now(),
created_by     text        NOT NULL,       -- 'scraper:<source>', 'user:<id>', 'ai:<token id>'
updated_by     text        NOT NULL,
locked_fields  text[]      NOT NULL DEFAULT '{}',  -- the ingest upsert skips these columns
hidden_at      timestamptz                 -- a hidden row does not return at the next scrape
```

## 12. Data migration notes

Do these steps before the owner retires the old database. The owner or a later task does them. This workflow did not do them.

1. Make a full `pg_dump` backup of the live database.
2. Export the definitions of `users` and `secrets` with `pg_dump --schema-only`. They exist nowhere else.
3. Measure the row counts that the profile omits: `sites`, `availability_snapshots`, `availability_changes`, `campground_watches`, `scrape_queue`, `scrape_jobs`, `job_runs`, `listing_area_pulls`, `event_watches`, `notifications`, `app_settings`, `research_events`, `roles`, `secrets`, `us_states`.
4. Create the new schema in a new database. Do not copy the n8n tables.

Suggested handling for each table:

| Old table | Live rows | Action |
|---|---|---|
| `listings` | 13,132 | Migrate. Move the JSONB fields to columns. Normalize `status`. Parse city, state and ZIP from `address`. Assign an area. |
| `listing_snapshots` | 626,060 | Migrate change rows only. See the query below. |
| `campgrounds` | 3,652 | Migrate to `place` with kind `campground`. Keep the old id as `external_id`. |
| `events` | 2,586 | Migrate. Link each venue to a `place` where a match exists. |
| `news_items` | 4,414 | Migrate. Replace `url_key` with a hash. |
| `locations` | 10 | Do not migrate. Create new `area` rows for Boise, southeast Boise and the Salt Lake corridor. |
| `users`, `api_tokens` | 2, 2 | Create again in the new auth design. |
| `app_settings` | unknown | Migrate the keys that the new app still uses. |
| `itineraries`, collections, `pages`, `scrapers`, research tables, job tables, availability tables | 15 or 0 or unknown | Do not migrate. |
| n8n tables | about 110 tables | Do not migrate. |

Query to keep only the change rows:

```sql
SELECT listing_id, observed_at, price, status
FROM (
  SELECT listing_id, observed_at, price,
         lower(replace(coalesce(status, ''), ' ', '_')) AS status,
         lag(price) OVER w AS prev_price,
         lag(lower(replace(coalesce(status, ''), ' ', '_'))) OVER w AS prev_status,
         row_number() OVER w AS rn
  FROM listing_snapshots
  WINDOW w AS (PARTITION BY listing_id ORDER BY observed_at, id)
) t
WHERE rn = 1
   OR price  IS DISTINCT FROM prev_price
   OR status IS DISTINCT FROM prev_status;
```

Estimate: this query keeps less than 10% of the rows. I did not measure it.

## 13. Code and ideas that the rebuild can use again

- `geography(Point,4326)` columns with GIST indexes and the `<->` nearest-first sort (`schema.sql:3-4`, `29`).
- Source-prefixed external ids (`redfin:<id>`). Keep the idea as a unique (source, external id) rule.
- `first_seen` and `last_seen` on each scraped row (`schema.sql:26-27`).
- The off-market rule: two missed pulls in a row, and no change after an empty pull (`routers/realestate.py:97-131`). Move the miss count to a column.
- The merge rule for upserts: keep the old photo when the new pull has none (`routers/realestate.py:157`).
- The stored list date. The code derives it one time at capture, so it does not drift (`scheduler.py:165-182`).
- The queue columns `priority`, `not_before`, `attempts`, `recur_seconds`, `expires_at` and the pick index (`003:8-20`).
- Partial indexes for work lists, such as `listings_photo_pending_ix` (`003:41-42`).
- `api_tokens`: a hash, a display prefix, scopes, an expiry and a last-use time (`008`).
- `app_settings` as a key and JSONB value store (`005`).
- `roles` with a permission array and a `builtin` flag (`014:5-13`). Reduce the catalog to the new feature list.
- `news_items`: the unique URL key and the upsert that keeps the better value for each field (`services/news.py:145-150`).
- The `notify` flags of `research_items` (`012:15-16`) as a model for alert preferences.
- Point-in-polygon tagging from `states.py:45-51`. Use it to assign an area to each row.
- The idempotent style (`IF NOT EXISTS`) is useful for manual repair scripts. A ledger makes it unnecessary in migrations.

## 14. Risks for the rebuild

1. **Lost definitions.** `users` and `secrets` exist only in the live database. A loss of that database loses both definitions.
2. **Silent drift.** `CREATE TABLE IF NOT EXISTS` does nothing when an older table shape exists. The profile confirms the columns of `listings` only. The live shape of each other table is not verified.
3. **Field mapping errors.** The 20 JSONB fields hold text. Some values will not cast to numbers or dates. The migration needs a reject report.
4. **Status values.** The live `status` column holds mixed spellings. The migration must map each value to one controlled value.
5. **History size.** A copy of all 626,060 snapshot rows carries the bloat into the new database.
6. **Identity changes.** New integer keys break old links in notifications, saved URLs and the Android app. The old ids must stay as `external_id`.
7. **Duplicate homes.** A merge of Redfin and Zillow rows into one property can join two different units at one street address.
8. **Area polygons.** The comparison between Boise and Salt Lake City depends on correct polygons. A wrong polygon gives wrong statistics.
9. **A new listing source.** A paid source has its own ids. Old Redfin rows and new rows for the same home need the property link, or the history divides.
10. **Edit protection scope.** Field locks add work to each upsert. Without them, the explorer and the AI cannot edit scraped rows safely.
11. **AI SQL access.** A read-only role and a separate auth schema must exist before the MCP server is public.
12. **n8n removal.** The n8n tables share the database. A new database avoids a risky cleanup of about 110 tables in place.
13. **The seed script.** `seed.py` can erase the listing data. Remove it or add a guard before any person runs scripts against the database.
14. **Campground scope.** 3,652 campground rows cover more than the two target areas. The owner must decide which rows the map layer keeps.

## 15. Open questions

1. Does the owner want campground availability alerts, or only campground points on the map?
2. Which campgrounds stay: all 3,652 rows, or only rows near Boise and the Salt Lake corridor?
3. Do the listings outside the new Boise polygon stay as an archive, or are they deleted?
4. Which boundary defines southeast Boise: a ZIP code list or a drawn polygon?
5. Which cities mark the north edge of the Salt Lake corridor, given that the owner excludes Ogden?
6. Is one property record for each home worth the added work, or is a duplicate flag sufficient?
7. How long must raw payloads stay in `raw_record`?
8. Must the research notes feature return? `research_items` is empty in the live database.
9. Which `app_settings` keys does the live database hold?
10. Do the `us_states` table and the two extra extensions exist in the live database for a known reason?
