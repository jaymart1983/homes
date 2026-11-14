# Real-estate data path: code analysis

Date: 2026-11-14. Commit: `06f8ae4`. All line numbers refer to this commit.

## 1. Scope and method

This report covers eight files:

- `scout/backend/app/services/realestate.py` (344 lines)
- `scout/backend/app/routers/realestate.py` (209 lines)
- `scout/backend/app/routers/listings.py` (138 lines)
- `scout/backend/app/services/assessor.py` (132 lines)
- `scout/backend/app/services/census.py` (80 lines)
- `scout/backend/app/services/neighborhoods.py` (63 lines)
- `scout/backend/app/services/area_context.py` (123 lines)
- `scout/backend/app/geocode.py` (88 lines)

I read each file fully. I also read the callers to learn how the app uses the code:
`scheduler.py`, `routers/meta.py`, `routers/scrape.py`, `scraper/app/sites/redfin.py`, `db/schema.sql`, the migrations, `config.py` and `PROGRESS.md`.

I did not query the live database. I did not read `.env` files or `CREDENTIALS.local.txt`. Database numbers come from the profile in the task.

Each estimate has the label "(estimate)". Each statement from general knowledge has the label "(not verified in this task)".

## 2. Summary

- The listing store is one table, `listings`, with a PostGIS point and a JSONB column named `details`. The design is simple and the spatial queries are correct.
- Only one ingestion path is in use. The scraper container pulls Redfin from the home IP address and sends rows to `POST /realestate/ingest`.
- The RapidAPI path in `services/realestate.py` is dead code. `PROGRESS.md` line 30 says so. No UI call and no MCP call uses it.
- Dedupe uses only the primary key `<source>:<external id>`. There is no dedupe between sources.
- The snapshot table gets one row for each listing on each pull, with or without a change. This gives 626,060 rows for 13,132 listings.
- The off-market logic has two serious defects. It does not filter by source. It treats each non-empty pull as a complete pull.
- The ingest contract keeps only 13 fields. The scheduler then gets the other facts with three Redfin requests for each listing. This design probably caused most of the request load on Redfin (estimate).
- Nothing in the listing query code is specific to Idaho. The assessor code is specific to Ada County and Meridian. Many consumers filter on `source_site='redfin'`.
- For Salt Lake City, the primary blocker is the listing source. The current source is a stealth browser on the home IP address.

Verdicts in short form:

| Component | Quality | Verdict |
|---|---|---|
| `listings` table and `details` JSONB | fair | refactor |
| `listing_snapshots` history | poor | rewrite |
| RapidAPI provider pull (`services/realestate.py`) | poor | drop |
| Scraper ingest and upsert (`/realestate/ingest`, `rec_upsert`) | fair | rewrite |
| Off-market reconciliation (`_reconcile_area`) | poor | rewrite |
| Scrape proxy endpoints (`/realestate/scrape`, `/realestate/captcha`) | fair | drop |
| Listing query API (`routers/listings.py`) | good | refactor |
| Geocoder (`geocode.py`) | fair | refactor |
| Assessor lookup (`assessor.py`) | poor | drop |
| Census demographics (`census.py`) | fair | refactor |
| Amenity vibrancy (`neighborhoods.py`) | fair | drop |
| Area context (`area_context.py`) | fair | refactor |

## 3. Listing data model

### 3.1 Table `listings`

Source: `scout/db/schema.sql` lines 12-30 and `migrations/003_scrape_queue.sql` line 39.

| Column | Type | Written by | Notes |
|---|---|---|---|
| `id` | TEXT, primary key | ingest | `<source>:<external id>`. Examples: `redfin:<last URL segment>`, `zillow:<zpid>`. |
| `source_site` | TEXT | ingest | `redfin` (13,031 rows) or `zillow` (101 rows). |
| `address` | TEXT | ingest | One string: street, city, state, ZIP. No separate city column. |
| `geom` | geography(Point, 4326) | ingest | GIST index. All rows have a geometry. |
| `price` | INTEGER | ingest | List price. |
| `beds`, `baths`, `sqft` | INTEGER, REAL, INTEGER | ingest | |
| `status` | TEXT | ingest, reconciliation | Free text. Values differ between sources. |
| `is_open_house` | BOOLEAN | seed script only | No ingestion path sets this column to true. |
| `open_house_at` | TIMESTAMPTZ | none | No code writes this column. |
| `thumbnail_url` | TEXT | ingest, photo enrichment | A direct link to the Redfin or Zillow image server. |
| `details` | JSONB | ingest, scheduler | See section 3.2. |
| `first_seen` | TIMESTAMPTZ | insert default | The time when Scout first saw the row. It is not the market list date. |
| `last_seen` | TIMESTAMPTZ | each upsert | |
| `photo_state` | TEXT | scheduler | `pending`, `done` or `skip`. Used only for Redfin rows. |

Indexes: GIST on `geom`, a B-tree on `(beds, price, is_open_house)`, two partial indexes for open houses and for pending photos.

### 3.2 Keys in `details`

Much of the real model is in this JSONB column. No schema describes it.

| Key | Written at | Meaning |
|---|---|---|
| `listing_url` | `routers/realestate.py:163` | Link to the source page. The UI and the scraper both read it. |
| `agent` | `routers/realestate.py:163` | Agent or broker name. The Redfin adapter always sends null. |
| `pull_area` | `routers/realestate.py:163` | The location label of the last pull that returned the row. |
| `miss` | `routers/realestate.py:119-120, 163` | Count of consecutive pulls that did not return the row. |
| `removed_at` | `routers/realestate.py:121-122` | Time when the row changed to `off_market`. |
| `facts` | `scheduler.py:173-188` | Year built, lot size, property type, stories, price per square foot, HOA, tax, assessment, `days_on_redfin`, `list_date`. |
| `facts_state` | `scheduler.py:183` | `done` or `nodata`. |
| `photos` | `meta.py:166`, `scheduler.py:514` | Up to 40 gallery image links. |
| `photos_miss` | `scheduler.py:519` | The gallery fetch found no photos. |

### 3.3 Weak points of the model

- City, state, ZIP, property type, year built, list date and URL are not columns. Queries parse the address with `split_part(address, ',', 2)` to get the city.
- A listing and a property are the same row. The model cannot hold two listing periods for one house.
- `status` has no fixed vocabulary. Readers normalize it in different ways (`listings.py:48`, `meta.py:418`, `routers/realestate.py:128`).
- The model has no MLS number, no MLS source name and no broker attribution.
- The model has no table for sources or for pull runs that are in use. `listing_area_pulls` gets rows only from the dead RapidAPI path.

## 4. Ingestion path

### 4.1 Path in use: scraper to `/realestate/ingest`

1. `scheduler.sync_locations` makes one recurring `realestate` job for each enabled location that has the `listings` source (`scheduler.py:260-263`). The interval is 24 hours.
2. `_h_realestate` sends `POST /scrape` to the scraper container with `site=redfin` and the location label (`scheduler.py:97-101`).
3. The scraper drives Chromium to redfin.com. It resolves the label to a Redfin region. It pulls the `gis-csv` export in price bands (`scraper/app/sites/redfin.py:374-402`).
4. The scraper keeps 13 fields for each row. It sends all rows and the location label to `POST /realestate/ingest` (`scraper/app/main.py:91-97`).
5. `ingest` calls `rec_upsert` for each row (`routers/realestate.py:85-96`). `rec_upsert` runs three SQL statements for each row: a check for existence, an upsert, and a snapshot insert.
6. `ingest` calls `_reconcile_area` when the batch has a location and at least one accepted row (`routers/realestate.py:102-103`).
7. `ingest` sends a notification when the batch has new IDs (`routers/realestate.py:104-110`).
8. The scheduler then queues `photo_enrich` and `detail_enrich` jobs (`scheduler.py:104-106`). These jobs fetch one detail page and two detail API calls for each listing.

The upsert in `rec_upsert` merges `details` and keeps an existing thumbnail (`routers/realestate.py:157-158`). This is the correct behavior.

### 4.2 The ingest contract is too narrow

`ScrapedListing` has only these fields: id, source, address, lat, lng, price, beds, baths, sqft, status, thumbnail, url, agent (`routers/realestate.py:56-69`).

The Redfin CSV export has more columns (not verified in this task):

- property type, year built and lot size
- days on market, HOA fee and price per square foot
- MLS number and the next open-house times

The scraper discards them. The scheduler then gets the same facts from detail pages with three requests for each listing.

For 13,031 Redfin rows this is about 39,000 requests for one full backfill (estimate). The photo job adds about 13,000 more (estimate). This is probably the largest part of the Redfin request load (estimate).

### 4.3 Dead path: RapidAPI pull

`services/realestate.py` holds a provider registry for three third-party Zillow APIs on RapidAPI. It rotates the first provider and tries the next provider on HTTP 429, 401 or 403.

`POST /realestate/pull` is the only entry point. An earlier change removed the UI option (`PROGRESS.md` lines 22-30). No UI code, MCP tool or scheduler job calls it.

This path has its own upsert, `_upsert`. That upsert replaces `details` and `thumbnail_url` (`services/realestate.py:291-295`). A pull through this path destroys the facts, the photos and the off-market state of each row that it touches.

## 5. Dedupe logic

- The only dedupe key is the primary key `id`. `ON CONFLICT (id) DO UPDATE` merges a later pull into the same row.
- For Redfin, the ID is the last segment of the listing URL (`scraper/app/sites/redfin.py:417, 434`). This segment is the Redfin home number. It identifies the property, not one listing period (not verified in this task).
- Result: a house that returns to the market updates its old row. `first_seen` stays at the old date. The app does not report the house as a new listing.
- The scraper removes duplicate rows inside one pull by URL (`redfin.py:395-397`).
- There is no dedupe between sources. The same house from Redfin and from Zillow is two rows. No code compares addresses or coordinates.
- Consumers hide the problem. The dashboard, Invest, Neighborhoods and the AI context all filter on `source_site='redfin'` (`meta.py:240, 259, 293, 304, 418, 597`, `services/ai.py:46, 54`).
- `/listings/search` returns all sources. The map can show a house twice when both sources have it.
- The live database has the `fuzzystrmatch` extension. No code uses it.
- `ingest` does not check the ID format. An empty URL in the scraper gives the ID `redfin:`. All such rows merge into one row.

## 6. Snapshots

Table `listing_snapshots`: `id`, `listing_id`, `price`, `status`, `raw`, `html_path`, `observed_at` (`schema.sql:33-42`).

- `rec_upsert` inserts one snapshot for each row on each ingest (`routers/realestate.py:164-166`). It does not compare with the last snapshot.
- Profile: 626,060 rows and 99 MB for 13,132 listings. This is about 48 snapshots for each listing and about 160 bytes for each row.
- `raw` gets data only from the dead RapidAPI path. `html_path` never gets data.
- Readers:
  - The listing detail returns the last 12 snapshots (`meta.py:107-109`). With daily pulls, these are 12 days of mostly equal rows.
  - Invest counts price cuts with a window function over the full table (`meta.py:433-438`). Each request scans all 626,060 rows.
- A change-only history holds the same information in far fewer rows. A reduction of more than 90 percent is likely (estimate).

Projection for Salt Lake County with the current design (estimate): 5,000 to 10,000 active listings with daily pulls. This gives 1.8 to 3.6 million rows each year.

## 7. Components

### 7.1 `listings` table and `details` JSONB

- Purpose: the central store for listings.
- Quality: fair. The spatial design is good. The JSONB column hides core fields.
- Verdict: refactor. Keep the geography point, the GIST index and the source-prefixed ID. Move core facts to columns. Separate the property from the listing period. Add a fixed status vocabulary.

### 7.2 `listing_snapshots`

- Purpose: price and status history.
- Quality: poor. The table grows without new information.
- Verdict: rewrite. Store one row for each change of price or status.

### 7.3 RapidAPI provider pull

- Files: `services/realestate.py`, and `/realestate/pull`, `/realestate/pulls`, `/realestate/config` in `routers/realestate.py`.
- Purpose: pull listings from third-party Zillow APIs on RapidAPI.
- Quality: poor. The path is dead and its upsert destroys data.
- Verdict: drop. The registry idea is useful for a paid listing source. See section 13.

### 7.4 Scraper ingest and upsert

- Files: `routers/realestate.py` lines 56-111 and 134-167.
- Purpose: accept normalized rows, upsert them, write a snapshot, notify.
- Quality: fair. The merge logic is correct. The loop is slow, has no transaction and has no input checks.
- Verdict: rewrite as one ingest service that all sources use. Use a batch upsert in one transaction.

### 7.5 Off-market reconciliation

- File: `routers/realestate.py` lines 114-131.
- Purpose: mark a listing as `off_market` after two pulls that do not return it.
- Quality: poor. The two-miss rule is a good idea. The implementation has the defects R1, R2, R4 and R6 in section 8.
- Verdict: rewrite.

### 7.6 Scrape proxy endpoints

- File: `routers/realestate.py` lines 27-53.
- Purpose: start a scrape directly and read the CAPTCHA state from the scraper.
- Quality: fair.
- Verdict: drop. `/realestate/scrape` has no caller and does not obey the scheduler block timer. The CAPTCHA relay conflicts with the home IP constraint.

### 7.7 Listing query API

- File: `routers/listings.py`.
- Purpose: `/listings/search` gives filtered, sorted listings for the list and the map. `/listings/near` gives the nearest listings to a point.
- Quality: good. All values are SQL parameters. The distance sort uses the index.
- Verdict: refactor. Keep the filter builder. Add status and source to the response. Use an index for the bounding box. Share one query service between REST and MCP.

### 7.8 Geocoder

- File: `geocode.py`.
- Purpose: convert an address to a point with the US Census geocoder, then with Nominatim. Convert a point to city and state with Nominatim.
- Quality: fair. The code works for all US states. It has no cache.
- Verdict: refactor. Add a database cache table and a country limit.

### 7.9 Assessor lookup

- File: `assessor.py`.
- Purpose: get the parcel record at a point from Meridian city GIS or from Ada County.
- Quality: poor. Coverage is two Idaho sources. The Ada County field names are guesses (line 87). The query can return the wrong parcel.
- Verdict: drop. `/assessor` has no UI caller. A Utah parcel source needs new code.

### 7.10 Census demographics

- File: `census.py`.
- Purpose: get the census tract for a point from the FCC API, then five ACS measures from the Census API.
- Quality: fair. The code works for all US states. It needs a Census key.
- Verdict: refactor. Store the result for each tract in the database.

### 7.11 Amenity vibrancy

- File: `neighborhoods.py`.
- Purpose: count cafes, restaurants, bars, shops and parks within 1.5 km of a point with one Overpass query.
- Quality: fair.
- Verdict: drop. The rebuild stores restaurants, coffee shops, breweries and shops in the central database. A PostGIS count on that table replaces the live Overpass call.

### 7.12 Area context

- File: `area_context.py`.
- Purpose: FEMA flood zone, nearby parks, Walk Score and GreatSchools data for the listing detail view.
- Quality: fair.
- Verdict: refactor. Keep the FEMA query. Replace the parks query with the central places table. Keep Walk Score and GreatSchools only if the owner wants them.

## 8. Defects

Severity: high, medium or low.

### 8.1 `scout/backend/app/routers/realestate.py`

| ID | Line | Severity | Defect |
|---|---|---|---|
| R1 | 126-128 | high | `_reconcile_area` has no `source_site` filter. A pull from one source adds a miss to each listing of the other source that has the same area tag. Two Redfin pulls change each Zillow row with that tag to `off_market`. Two Zillow pulls in sequence can change all Redfin rows with that tag. |
| R2 | 72-74, 97-103 | high | The request has no "complete" flag. Each non-empty pull counts as complete. The scraper stops silently at 24 band fetches and at 350 rows for each band (`redfin.py:383-397`). Two truncated pulls change live listings to `off_market`. |
| R3 | 163 | medium | The merge writes `"agent": null` and `"listing_url": null` when the new row has no value. This removes a stored agent or URL. |
| R4 | 118-125, 163 | medium | `removed_at` stays in `details` when a listing returns. The "removed" trend then counts a live listing (`meta.py:291-295`). |
| R5 | 164-166 | medium | Each ingest writes a snapshot with no change check. See section 6. |
| R6 | 126 | medium | The reconciliation key is the free-text location label. A removed or renamed location leaves its listings active with no end. |
| R7 | 33-44 | medium | `/realestate/scrape` starts a scrape from the home IP immediately. It does not obey the scheduler lane cooldown. It can send requests to Redfin during a block. |
| R8 | 56-69, 86-91 | medium | The contract has no open-house field. `is_open_house` is false for all real rows. The route score, the `open_house_only` filter and the map color depend on it. |
| R9 | 56-69 | medium | `id`, `url`, `thumbnail_url` and `source_site` have no checks. See section 10. |
| R10 | 85-96, 140-144 | low | The loop runs three statements for each row with no transaction. It can call the geocoder while it holds a database connection. A large batch may pass the scraper's 30-second timeout (`scraper/app/main.py:92`). |
| R11 | 147-159 | low | The existence check and the upsert are two statements. Two parallel ingests can both report the same row as new. |
| R12 | 128 | low | The status test is case sensitive. `Sold` does not match `sold`. `listings.py:48` normalizes the same value. |
| R13 | 149-159 | low | The upsert does not set `photo_state` to `done` when the row has a thumbnail. Zillow rows stay `pending`. |
| R14 | 42, 44 | low | Error text from the scraper and the exception text go to the client. The text can show internal URLs. |
| R15 | 192 | low | `limit` on `/realestate/pulls` has no upper bound. |
| R16 | 22, 139 | low | The module imports `ntfy_push` and does not use it. The function imports `json` in its body. |
| R17 | 29, 58 | low | Defaults are `Boise, ID` and `redfin`. |

### 8.2 `scout/backend/app/services/realestate.py`

| ID | Line | Severity | Defect |
|---|---|---|---|
| S1 | 291-295 | medium | `_upsert` replaces `details` and `thumbnail_url`. It destroys facts, photos, agent and miss state. The path is dead now, so the defect is dormant. |
| S2 | 303 | low | `json.dumps(rec.raw)[:200000]` can cut the JSON text. The cast to `jsonb` then fails and the pull stops. |
| S3 | 143-150, 132-134 | low | Each provider's rows get the `zillow:` prefix and a zillow.com URL prefix. This is wrong for the `custom` provider. |
| S4 | 235-236 | low | HTTP 401 and 403 raise `RateLimited`. The name hides an authentication failure. |
| S5 | 158 | low | The parser reads `totalPages` only at the top level. Paging stops after page 1 for other response shapes. |
| S6 | 300-304 | low | Each pull stores the full raw payload in a snapshot with no change check. |
| S7 | 312-333 | low | The function writes to `scrape_jobs` and `job_runs`. This is a second job log beside `scrape_queue`. |
| S8 | 27 | low | The module imports `ntfy` and does not use it. |
| S9 | 225 | low | The RapidAPI key goes to the host in `realestate_custom_host`. A wrong setting sends the key to that host. |

### 8.3 `scout/backend/app/routers/listings.py`

| ID | Line | Severity | Defect |
|---|---|---|---|
| L1 | 107-116 | medium | `/listings/near` does not exclude `off_market` and `sold` rows. `/listings/search` excludes them (lines 45-48). |
| L2 | 61-62 | low | The bounding-box filter uses `ST_Y` and `ST_X`. The GIST index cannot help. Each map move scans the table. |
| L3 | 89 | low | `distance_m` is `0.0` when the request has no origin. The value should be null. |
| L4 | 57 | low | `listed_after` filters on `first_seen`. This is the date of the first pull, not the list date. |
| L5 | 50 | low | The address search does not escape `%` and `_`. No trigram index exists. |
| L6 | 71-72 | low | `sort=distance` with no origin silently uses the default sort. |
| L7 | 76-78, 85-90 | low | The response has no `status`, `source_site` or `first_seen`. The model name is `ListingNear` for both endpoints. |
| L8 | 35 | low | `limit` permits 3,000 rows. There is no paging and no clustering for the map. |
| L9 | 21, 94 | low | Each route repeats the same list of six permissions. |

### 8.4 `scout/backend/app/services/assessor.py`

| ID | Line | Severity | Defect |
|---|---|---|---|
| A1 | 24-28 | high | Both endpoints are for Idaho. A Utah point gets no parcel. Each Utah call still sends one request to Meridian city GIS. |
| A2 | 31, 45-47 | medium | The query uses a box of about 178 m by 129 m and takes the first feature. The result can be a neighbor's parcel. |
| A3 | 87-108 | low | The Ada County field names are guesses. The code was not tested with a token (`PROGRESS.md` lines 101-103). |
| A4 | 19, 131 | low | The cache is in memory and has no size limit. It keeps a failed result for one day. |
| A5 | 50 | low | The ArcGIS token is in the query string. It can appear in an error text or a log. |
| A6 | 95 | low | `datetime.utcfromtimestamp` is deprecated in Python 3.12. The backend image uses Python 3.12. |

### 8.5 `scout/backend/app/services/census.py`

| ID | Line | Severity | Defect |
|---|---|---|---|
| C1 | 36-43 | low | The FCC request runs before the key check. A call with no key still sends one request. |
| C2 | 43, 54, 57 | low | Error results are not cached. Each call repeats the requests. |
| C3 | 46 | low | The code has a constant ACS vintage of `2022`. |
| C4 | 31 | low | The cache key rounds to about 110 m. A point near a tract border can get the data of the adjacent tract. |
| C5 | 53 | low | The test `"valid" in r.text.lower()` is loose. It can label an outage as an invalid key. |
| C6 | 12 | low | The cache is in memory. A restart clears it. |

### 8.6 `scout/backend/app/services/neighborhoods.py`

| ID | Line | Severity | Defect |
|---|---|---|---|
| N1 | 29-31 | medium | The query counts only nodes for amenities and shops. OSM maps many of these as ways. The count is too low. |
| N2 | 34-50 | low | A failed lookup is not cached. Each page load tries both Overpass hosts again for each failed point. |
| N3 | 17-18 | low | The Overpass host list and User-Agent exist in three files: this file, `area_context.py:53-54` and `services/overpass.py`. |

### 8.7 `scout/backend/app/services/area_context.py`

| ID | Line | Severity | Defect |
|---|---|---|---|
| X1 | 26-27 | medium | An empty FEMA result becomes "Minimal risk (Zone X)". An empty result can also mean that FEMA has no map for the point. |
| X2 | 110-122 | medium | The cache keeps the full result for one day, including null values from failed sources. The key rounds to about 110 m and ignores the address. |
| X3 | 116-121 | low | The four lookups run in sequence. The worst case is about 76 seconds (estimate from the timeouts). |
| X4 | 98-104 | low | The GreatSchools response fields are guesses. The code tries two names for each field. |
| X5 | 33 | low | The service returns display text with an emoji. This belongs in the UI. |
| X6 | 78 | low | The Walk Score key is in the query string. The API requires this. |

### 8.8 `scout/backend/app/geocode.py`

| ID | Line | Severity | Defect |
|---|---|---|---|
| G1 | 43-47 | medium | The Nominatim search has no country limit and no view box. A venue name can match a place in a different country. |
| G2 | 78-88 | medium | The code stores no result. Each call geocodes the same text again. The event job calls the geocoder before the existence check (`scheduler.py:431-449`). |
| G3 | 42-49 | low | The code skips the one-second pause when the request raises an exception. The next request starts immediately. |
| G4 | 83 | low | Each call makes a new HTTP client. |
| G5 | 36, 55, 74 | low | Errors go to `print`. The messages include the address text. |
| G6 | 31-34 | low | The code accepts the first Census match with no quality check. |
| G7 | 2 | low | The docstring names Idaho. The code works for all US states. |

## 9. Dead code

| Item | Location | Evidence |
|---|---|---|
| RapidAPI module | `services/realestate.py`, all 344 lines except `ListingRecord` | `PROGRESS.md` line 30. No caller of `/realestate/pull`. |
| `/realestate/pull`, `/realestate/pulls`, `/realestate/config` | `routers/realestate.py:170-209` | No caller in the UI, the MCP server, n8n files or tools. |
| `/realestate/scrape` | `routers/realestate.py:27-44` | The UI uses `/scrape/enqueue` (`app.js:842`). |
| `/listings/near` | `routers/listings.py:94-138` | No caller in the UI. Only the README names it. |
| `/assessor` and `assessor.py` | `meta.py:387-395` | No caller in the UI or the MCP server. |
| `/demographics` | `meta.py:378-384` | No direct caller in the UI. `census.py` is still used by `/neighborhoods`. |
| `is_open_house`, `open_house_at` | `schema.sql:22-23` | Only `db/seed.py` writes `is_open_house`. |
| `listing_snapshots.raw`, `html_path` | `schema.sql:38-39` | Written only by the dead path, or never. |
| `listing_area_pulls`, `scrape_jobs` and `job_runs` for real estate | `services/realestate.py:256, 312-333` | Written only by the dead path. |
| Five `realestate_custom_*` settings and `realestate_providers` | `config.py:27-35` | Read only by the dead path. |

## 10. Security

I found no SQL injection. All values in `listings.py` and `routers/realestate.py` are SQL parameters. The f-strings build only fixed clause text.

Findings:

1. **Unchecked URLs in ingest (medium).** `ScrapedListing.url` and `thumbnail_url` accept any string (`routers/realestate.py:67-68`). The gallery endpoint later sends `listing_url` to the scraper browser (`meta.py:144-153`). The scheduler does the same (`scheduler.py:502`). A caller with `queue:run` can make the browser load any URL, including internal addresses. The UI also puts `thumbnail_url` in an image tag. The rebuild gives AI clients write access, so this check becomes necessary.
2. **Unchecked ID in ingest (low).** A caller can overwrite any listing by ID. The ID prefix does not need to match `source_site`.
3. **Secrets in query strings (low).** The ArcGIS token (`assessor.py:50`), the Census key (`census.py:44`) and the Walk Score key (`area_context.py:78`) are query parameters. The Census and Walk Score APIs require this. Do not log request URLs.
4. **Error text to the client (low).** `routers/realestate.py:42, 44` and several `meta.py` handlers return upstream error text.
5. **Scrape with no block check (medium).** See defect R7.
6. **Hotlinked images.** The UI loads thumbnails directly from Redfin and Zillow image servers. Each viewer's IP address and browser contact those servers.

No secret value is in the eight files. `config.py` holds a default database password of `scout`. That file is outside this part.

## 11. Outbound network requests

The backend container has no proxy and no VPN in `docker-compose.yml`. Each request from the backend leaves from the home IP address.

### 11.1 Direct requests from this part

| Target | Code | Trigger | From home IP | Volume |
|---|---|---|---|---|
| `zillow56.p.rapidapi.com`, `real-time-zillow-data.p.rapidapi.com`, `zillow-working-api.p.rapidapi.com`, optional custom host | `services/realestate.py:231` | `POST /realestate/pull` | Yes | 0 now. The path is dead. Design maximum: 15 requests for each pull. |
| `geocoding.geo.census.gov` | `geocode.py:25` | A listing or event with no coordinates. A location with no coordinates. | Yes | Listings: near 0. Redfin rows carry coordinates. Events: see the note below. |
| `nominatim.openstreetmap.org/search` | `geocode.py:43` | The Census geocoder found no match. | Yes | Maximum 1 request each second. Events: see the note below. |
| `nominatim.openstreetmap.org/reverse` | `geocode.py:64` | Campground city backfill (`scheduler.py:376`). | Yes | About 3,650 requests one time for 3,652 campgrounds (estimate). 15 requests each minute. |
| `gis.meridiancity.org` | `assessor.py:24, 52` | `GET /assessor` | Yes | 0 in practice. No UI caller. 1 request for each new point. |
| `services3.arcgis.com` (Ada County) | `assessor.py:27, 52` | `GET /assessor` with a token set | Yes | 0 in practice. |
| `geo.fcc.gov` | `census.py:21` | `GET /neighborhoods`, `GET /demographics` | Yes | Maximum 40 for one cold load of Neighborhoods. Weekly cache in memory. |
| `api.census.gov` | `census.py:46` | Same, only with a Census key | Yes | Maximum 40 for one cold load. |
| `overpass-api.de`, then `overpass.kumi.systems` | `neighborhoods.py:37` | `GET /neighborhoods` | Yes | Maximum 40 for one cold load, 2 at a time. Maximum 80 when the first host fails. |
| `hazards.fema.gov` | `area_context.py:23` | The listing detail view (`GET /context`) | Yes | 1 for each new point each day. 10 to 100 each day in normal use (estimate). |
| `overpass-api.de`, then `overpass.kumi.systems` | `area_context.py:57` | `GET /context`, `GET /explore` | Yes | 1 to 2 for each new point each day. |
| `api.walkscore.com` | `area_context.py:82` | `GET /context` and `GET /neighborhoods` with a key | Yes | 1 for each new point. Maximum 40 for each Neighborhoods load. No cache in the Neighborhoods path. |
| `gs-api.greatschools.org` | `area_context.py:98` | `GET /context` with a key | Yes | 1 for each new point each day. |
| `http://scraper:9100/scrape` and `/captcha` | `routers/realestate.py:38, 51` | `POST /realestate/scrape`. The UI polls `/realestate/captcha` each 5 to 15 seconds. | No. Internal Docker network. | The poll makes about 5,760 to 17,280 internal requests each day for each open browser tab. |

Note on events: `_ingest_event` calls `geocode` for each event with no coordinates on each daily pull. It tries a maximum of four text candidates. Each candidate can make one Census request and one Nominatim request. With 2,586 events, the worst case is some thousands of requests each day (estimate). A code comment at `scheduler.py:360-365` records constant HTTP 429 responses from Nominatim during an earlier loop defect.

### 11.2 Indirect requests that this path starts

These requests leave from the scraper container. They are the direct result of the ingest design. All leave from the home IP address.

| Target | Trigger | Volume (estimate) |
|---|---|---|
| redfin.com region pull | One daily job for each location | 3 to 26 requests for each location each day. 30 to 260 each day for 10 locations. |
| redfin.com detail page and two detail API calls | `detail_enrich` after each pull | 3 for each listing. About 45 requests each 5 to 6 minutes while a backlog exists. About 39,000 for 13,031 listings. |
| redfin.com detail page for the photo | `photo_enrich` after each pull | 1 for each listing. 30 each 5 minutes while a backlog exists. About 13,000 total. |
| redfin.com full page load for the gallery | `gallery_enrich` each 30 minutes, and each first gallery view | 8 page loads each 30 minutes. Each page load makes many sub-requests. |

A comment at `scheduler.py:36-38` records about 29,000 failed scrapes in October 2026.

### 11.3 Reputation risk by target

- High risk: redfin.com and zillow.com from the scraper. These sites use a WAF and block lists.
- Low risk: Census, FCC, FEMA, Walk Score, GreatSchools and RapidAPI. These are public or keyed APIs.
- Medium risk for service only: Nominatim and Overpass. These limit by IP address. A limit affects only Scout.

## 12. Assumptions specific to Idaho or Redfin

### 12.1 Idaho

In the eight files:

| Location | Assumption |
|---|---|
| `routers/realestate.py:29` | Default location `Boise, ID`. |
| `routers/realestate.py:171` | Comment example `Boise, ID`. |
| `assessor.py:24-28, 71-109` | Meridian city GIS and Ada County parcels. Secret name `ada_arcgis_token`. |
| `geocode.py:2` | The docstring names Idaho. The code has no Idaho logic. |

In direct consumers:

| Location | Assumption |
|---|---|
| `config.py:46` | `local_tz = "America/Boise"`. Salt Lake City has the same clock time. No change in behavior. |
| `meta.py:501` | `/explore` default center 43.61, -116.20. |
| `meta.py:579`, `web/index.html:326` | Text "Treasure-Valley". |
| `services/ai.py:88`, `routers/ai.py:127` | AI prompts name the Treasure Valley, Idaho. |
| `routers/events.py:138`, `routers/activity.py:102-103` | Boise defaults. |
| `web/app.js:564, 945, 1255, 1810, 2257` | Boise map centers. |
| Data | 10 locations and 13,132 listings, all in Idaho. |

### 12.2 Redfin

| Location | Assumption |
|---|---|
| `routers/realestate.py:28, 58` | Default site and default `source_site` are `redfin`. |
| `routers/realestate.py:97-100` | A Redfin region pull returns the complete active set. |
| ID format | `redfin:<home number from the URL>`. |
| `details.facts.days_on_redfin` | The list date comes from this Redfin value (`scheduler.py:177-182`, `meta.py:300-306`). |
| `scheduler.py:120, 127, 152, 313, 333` | Photo and detail jobs select only `source_site='redfin'`. |
| `meta.py:240, 259, 293, 304, 418, 597`, `services/ai.py:46, 54` | Dashboard, trends, Invest, Neighborhoods and AI context read only Redfin rows. |
| `meta.py:121` | Gallery photos must come from Redfin or Zillow image hosts. |
| `meta.py:258, 412, 586` | The city is the second comma part of the Redfin address string. |
| `status` values | The values are the Redfin CSV strings, plus `off_market` from Scout. |
| `scheduler.py:592-601` | One rate-limit lane with the name `redfin`. |

### 12.3 Zillow

`services/realestate.py` assumes Zillow response fields, the `zpid` key and zillow.com URLs (lines 128-159).

## 13. What blocks use for Salt Lake City

Blockers, most important first:

1. **No safe listing source.** The only live source is a stealth browser on the home IP address. The owner stopped it on 2026-11-03. A new Salt Lake location starts a full Redfin pull and then three detail requests for each listing.
2. **The ingest contract discards facts.** A new source must deliver year built, lot size, property type, list date, HOA and open-house times in the first payload. The model has no columns for them.
3. **Reconciliation is not safe for large areas.** Salt Lake County may have 4,000 to 6,000 active listings (estimate, not verified). The band limit truncates a pull of that size silently. Defect R2 then marks live listings as off-market.
4. **Consumers read only Redfin rows.** Dashboard, trends, Invest, Neighborhoods and AI context return nothing for rows from a new source. They give no error.
5. **Neighborhoods are cities.** `/neighborhoods` groups by the city in the address. All of Salt Lake City is one area. Sugar House and The Avenues do not appear as areas.
6. **Assessor code is for Idaho.** A Utah point gets no parcel. Utah has a statewide open parcel dataset from UGRC (not verified in this task).
7. **No dedupe between sources.** A paid API beside old rows gives duplicate houses.
8. **Addresses.** Salt Lake uses grid addresses such as "1234 S 500 E". Sources write them in different forms. An address match needs normalization (assessment).
9. **Location data.** The `locations` table has only Idaho rows. This is a data change, not a code change.
10. **Defaults in UI and prompts.** See section 12.1.

Parts that work for Salt Lake City with no code change:

- `routers/listings.py`: all queries are generic.
- `geocode.py`: the US Census geocoder and Nominatim cover Utah.
- `census.py`: the FCC and Census APIs cover all US states.
- `area_context.py`: FEMA, Overpass, Walk Score and GreatSchools cover Utah.
- `neighborhoods.py`: Overpass covers Utah.
- The time zone setting: Boise and Salt Lake City use Mountain Time.

Cost flags from this part:

- RapidAPI free tiers cost 0 USD. The three registered providers are third-party Zillow APIs. Their availability can change (not verified in this task).
- The Census API key is free.
- Walk Score has a free tier with a daily limit (not verified in this task).
- GreatSchools API access may need a paid plan above the budget share (not verified in this task). Flag this option before use.

## 14. Code and ideas for the rebuild

Code to use again:

- The filter builder in `listings.py:39-74`. It adds conditions with numbered SQL parameters.
- The PostGIS patterns: `geography(Point, 4326)`, GIST index, `ST_DWithin` for radius, `<->` for nearest-first sort (`listings.py:67-72, 107-125`).
- The merge upsert in `rec_upsert` (`routers/realestate.py:153-159`): merge JSONB, keep an existing thumbnail.
- `ListingRecord` (`services/realestate.py:30-45`) as the start of one normalized record type.
- The Census-then-Nominatim chain and the one-request-each-second lock (`geocode.py:20, 40-56, 78-88`).
- The FCC tract lookup, the ACS variable list and the derived percentages (`census.py:15-27, 67-78`).
- The FEMA flood query (`area_context.py:16-34`).
- The Overpass `out count` query form (`neighborhoods.py:28-33`).

Ideas to use again:

- Source-prefixed IDs.
- A provider registry with a request builder and a parser for each provider (`services/realestate.py:194-210`). Use it for one paid listing API.
- The two-miss rule for off-market state, with no action on an empty pull.
- A stored `list_date` at capture time. A stored "days on market" value becomes wrong each day (`scheduler.py:165-172`).
- A lane for each remote site with a shared block timer (`scheduler.py:36-57`).
- Enrichment that returns null on failure, so the detail view always opens. The rebuild must keep "no data" and "error" as separate states.
- Scores with a list of plain-text signals (`meta.py:472-483, 651-662`).

Changes that the rebuild needs:

- One ingest service for all sources: scraper, paid API, and AI clients through MCP.
- A wider listing record with typed columns.
- A property table and a listing-period table, or a stable property key with a listing key.
- A fixed status list, set at ingest.
- Change-only history.
- A "complete pull" flag and a source filter for reconciliation.
- Enrichment results in database tables, not in process memory.
- One listing query service for REST and MCP. The MCP server has its own SQL now (`mcp_server.py:57-61`).
- Map output as GeoJSON or vector tiles with an indexed bounding-box filter.

## 15. Risks for the rebuild

1. **Silent breaks in consumers.** Many queries depend on `source_site='redfin'` and on `days_on_redfin`. A new source makes these views empty with no error.
2. **ID changes.** A new source gives new IDs. `research_items.listing_id` and stored itineraries refer to the old IDs.
3. **Old data.** The 13,132 Boise listings are stale since 2026-11-03. The area is not the target. The 626,060 snapshots need a decision: reduce, archive or delete.
4. **False off-market state in old data.** Defects R1 and R2 may have marked live listings as `off_market`. Do not trust the stored status of old rows.
5. **Request cost of a paid API.** A design with one detail call for each listing can pass a small plan quickly. 13,000 listings need 13,000 calls for one refresh (estimate). Select a source that gives full facts in the search response.
6. **License terms.** A paid source can limit how long Scout stores data and photos. The current code stores image links with no end date.
7. **Sold prices.** Utah does not make sale prices public (not verified in this task). A model that needs a sold price may get no data.
8. **Enrichment bursts.** In-memory caches empty on each restart. A cold Neighborhoods load sends 40 to 200 requests (estimate). Persist these results before the first Salt Lake load.
9. **Write access for AI clients.** The ingest endpoint has no input checks. MCP write tools must check URLs, IDs and coordinates.
10. **Shared schema.** About 110 n8n tables share the `public` schema. A raw data explorer over "all tables" will show them unless the rebuild moves the Scout tables.
11. **Loss of history value.** Price history for Boise does not help a Salt Lake decision. Do not spend rebuild time on a full snapshot migration unless the owner wants it.

## 16. Open questions

1. Keep, archive or delete the Boise listings and their snapshots?
2. What is the Salt Lake search area: the city, Salt Lake County, or the Wasatch Front with Park City?
3. Does the owner want price history from the first day of Salt Lake data?
4. Does the owner want open-house data? The route planner score depends on it.
5. Does the owner want parcel and assessor data for Utah?
6. Does the owner want Walk Score and school ratings? Each needs a key. One may have a cost.
7. Must the app keep Zillow rows, or is one listing source sufficient?
