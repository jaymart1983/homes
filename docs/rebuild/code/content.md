# Code analysis: events, campgrounds, news, research, locations, POI helpers

Date: 2026-11-14.
Scope: 11 files in `scout/backend/app` (5 routers, 6 services). Total 1,649 lines.
Method: I read each file fully. I also read the callers (`scheduler.py`, `routers/meta.py`, `scraper/app/sites/events.py`, `geocode.py`) to follow each data flow.
Limits: I did not read `.env` or the credentials file. I did not query the live database. I did not run the code.

Each line reference uses the format `file:line`. Paths are relative to `scout/backend/app` unless the path starts with `scout/`.

---

## 1. Summary

- This part holds the "content" side of Scout: events, campgrounds, real-estate news, a research tracker, the location list, and three small helper services.
- The code is small and readable. SQL values use parameters. I found no SQL injection.
- The code has no tests. `scout/backend/tests` contains only `test_optimization.py`.
- **The target POI types do not exist as data.** There is no table, no ingest, no API and no map layer for restaurants, coffee shops, wineries, breweries, shopping or entertainment. See section 4.
- Two components fit the rebuild with small changes: `services/overpass.py` and `services/weather.py`.
- Three components are outside the target scope: campground availability (`recreation.py`), off-road routes (`offroad.py`) and AI news curation (`services/news.py`).
- I found 9 medium defects and about 25 low defects. The most important ones:
  - `/events/sources` accepts URLs and then discards them. The feature does nothing.
  - `/events/watch` accepts a negative interval. That value causes a scrape loop from the home IP address, about one run each 45 seconds.
  - The weekly OSM refresh erases the city and state that the geocoder added to each campground.
  - The news counter reports updated rows as new rows.
  - The backend geocodes each event without coordinates again on each daily run. No geocode cache exists.
- All outbound requests in this part leave from the home IP address. The compose file has no proxy or VPN setting. The total volume is low, but the traffic is automated and some of it uses a browser user agent.

---

## 2. Components

| Component | Files | Purpose | Quality | Verdict |
|---|---|---|---|---|
| Events API | `routers/events.py` | List events with filters. Queue event scrapes. Join events to campgrounds. | fair | rewrite |
| Campgrounds API | `routers/campgrounds.py` | Search, import, list, watch and poll campgrounds. | fair | drop |
| recreation.gov client | `services/recreation.py` | Find campgrounds. Poll availability. Record changes. Send alerts. | fair | drop |
| OSM Overpass client | `services/overpass.py` | Get campground points from OpenStreetMap for a bounding box. | good | refactor |
| News API | `routers/news.py` | Return the news feed. Start a scan. | fair | drop |
| News service | `services/news.py` | Get real-estate news for each location with Claude web search or Google News RSS. | fair | drop |
| Research API | `routers/research.py` | CRUD for research items. Link a listing. Run the watch. | fair | rewrite |
| Research service | `services/research.py` | Store notes. Compare a linked listing. Find new nearby listings. Match news. | fair | rewrite |
| Locations API | `routers/locations.py` | CRUD for saved areas. Sync the recurring scrape jobs. | fair | refactor |
| Off-road service | `services/offroad.py` | List USFS roads and trails near a point. | fair | drop |
| Weather service | `services/weather.py` | Get a forecast from Open-Meteo. | good | keep |

Reasons for each verdict are in section 8.

---

## 3. Data flows

### 3.1 Events

1. A location row with source `events` causes `scheduler.sync_locations` to queue a recurring `events` job. The interval is 24 hours (`scheduler.py:210`, `scheduler.py:264-267`).
2. `POST /events/watch` and `POST /events/refresh` also queue `events` jobs (`routers/events.py:103-119`, `137-142`).
3. The handler `_h_events` calls the scraper container at `/scrape_events` (`scheduler.py:401-405`).
4. The scraper opens two aggregator pages in Chromium for each city: `allevents.in/{city}/all` and `bandsintown.com/c/{city}-{state}` (`scout/scraper/app/sites/events.py:22-34`).
5. The scraper reads schema.org JSON-LD `Event` blocks from the HTML. It builds an ID from a hash of title, start date and venue (`scout/scraper/app/sites/events.py:70-114`).
6. The backend geocodes each event that has no coordinates. It tries up to four address strings. Each attempt can call the Census geocoder and then Nominatim (`scheduler.py:431-448`, `geocode.py:78-88`).
7. The backend upserts the row into `events` (`scheduler.py:449-463`).
8. `GET /events` reads the table. It filters by text, city, state, date and a keyword-based type (`routers/events.py:45-94`).
9. The event type is not stored. The API derives the type from title keywords on each read (`routers/events.py:37-42`).
10. `GET /events/near-campgrounds` joins each future event to the nearest campground within a radius (`routers/events.py:145-164`).

Live data: 2,586 events. All have source `jsonld`. All come from Idaho locations.

### 3.2 Campgrounds

Three sources write to `campgrounds`:

1. **OSM Overpass.** A weekly `campgrounds_osm` job sends one query for a bounding box around each location. It reads `tourism=camp_site` and `tourism=caravan_site` (`services/overpass.py:30-45`, `scheduler.py:268-274`).
2. **recreation.gov search.** A weekly `campgrounds_rec` job searches recreation.gov for the location label and upserts the results (`services/recreation.py:84-101`).
3. **Idaho state parks.** A CAPTCHA-gated scraper job exists. The scraper is a stub and returns zero campgrounds (`scout/scraper/app/sites/idaho.py:34-38`).

Availability flow:

1. The user adds a watch: a campground plus a date range (`routers/campgrounds.py:91-103`).
2. `POST /campgrounds/poll` or a `campground_poll` job calls `recreation.run_poll` (`services/recreation.py:231-265`).
3. The poll gets one month of availability for each month in the range (`services/recreation.py:104-111`).
4. The poll appends one row to `availability_snapshots` for each site and night (`services/recreation.py:186`, `194-200`).
5. The poll compares each row to the last snapshot. A change to `available` goes into `availability_changes` and causes a notification (`services/recreation.py:187-220`).

No code queues `campground_poll` automatically. It runs only from the UI button, from n8n, or from a manual queue entry.

Live data: 3,652 campgrounds.

### 3.3 News

1. A daily `news_scan` job calls `news.run_scan` (`scheduler.py:545-554`).
2. If an Anthropic key exists and the `ai` feature is on, the scan sends one Claude request for each enabled location. The request uses the web search tool with a maximum of 5 searches (`services/news.py:73-103`).
3. The scan reads a JSON array from the model text. It keeps items with relevance 0.5 or more.
4. The scan gets each article page to read its `og:image` (`services/news.py:114-124`).
5. Without a key, the scan reads Google News RSS for each location (`services/news.py:181-224`).
6. The scan upserts rows into `news_items`. The key is the first 500 characters of the URL (`services/news.py:140-154`).
7. If the scan reports new rows, the scheduler runs the research watch (`scheduler.py:549-553`).

Live data: 4,414 news items. The topic is real-estate news only.

### 3.4 Research

1. The user creates a research item with a title, notes, area, keywords and an optional linked listing (`services/research.py:64-78`).
2. A `research_watch` job runs each 3 hours (`scheduler.py:213`).
3. For each item the watch does three checks (`services/research.py:172-250`):
   - It compares the price and status of the linked listing to the stored values.
   - It finds listings first seen since the last pass within the item radius.
   - It finds news items whose title or summary contains one of the item terms.
4. Each hit goes into `research_events` and causes a notification.

Live data: `research_items` has 0 rows. The owner has not used this feature.

### 3.5 Locations

1. A location has a label, a centre, a radius in miles and a list of sources (`routers/locations.py:23-29`).
2. Each create, update or delete calls `scheduler.sync_locations` (`routers/locations.py:57`, `70`, `79`).
3. The sync geocodes a location that has no coordinates. Then it adds or removes recurring jobs so that the queue matches the table (`scheduler.py:235-299`).
4. The valid sources are `listings`, `campgrounds` and `events`. No POI source exists.

Live data: 10 locations. All are in Idaho. Each has a 25-mile radius.

### 3.6 Off-road

1. `GET /explore` calls `offroad.near` (`routers/meta.py:548-550`).
2. The service queries two layers of the USFS Motor Vehicle Use Map ArcGIS service with a bounding box (`services/offroad.py:40-55`).
3. It returns up to 20 road or trail names with permitted vehicle types. It returns no coordinates.
4. Results stay in process memory for one day.

### 3.7 Weather

1. `GET /weather`, `GET /explore` and the AI weekend planner call `weather.forecast` (`routers/meta.py:321-328`, `556-558`, `services/ai.py:75`).
2. The service calls Open-Meteo. It needs no key.
3. Results stay in process memory for one hour.

---

## 4. Restaurants, coffee shops, wineries, breweries, shopping, entertainment

**Nothing stores these places today.** The table shows all that exists.

| Target type | What exists now | Where |
|---|---|---|
| Restaurants | A count only. Restaurants are part of one "walkable amenities" integer for a 1.5 km circle. No names. No coordinates. Not stored. | `services/neighborhoods.py:28-33` |
| Coffee shops | Same count. `amenity=cafe` is in the same query. | `services/neighborhoods.py:29` |
| Wineries | Nothing. No query reads `craft=winery`. | — |
| Breweries | Nothing. No query reads `craft=brewery` or `microbrewery=yes`. | — |
| Shopping | Same count. Only supermarket, convenience, bakery and greengrocer. | `services/neighborhoods.py:30` |
| Entertainment | Up to 8 names of parks, attractions, theme parks, zoos and museums near a point. No coordinates. Not stored. | `services/area_context.py:41-71` |
| Events with food or drink | A derived label `Food/Drink` from title keywords such as beer, wine and brew. | `routers/events.py:30` |

Other facts:

- `neighborhoods.py` and `area_context.py` are outside my file list. I read them because they contain the only POI logic.
- The `collections` and `collection_records` tables have a geometry column and can hold free-form records. Both are empty.
- The MCP server has no tool for events, campgrounds, news, research or places. It has `dashboard_summary`, `db_query`, `search_listings` and `enqueue_scrape` (`mcp_server.py:26-78`).
- The map loads campgrounds and events in bulk (`/campgrounds?limit=4000`, `/events?limit=1000`) and filters in the browser (`web/app.js:1184`, `1194`). No endpoint in this part accepts a bounding box.

Conclusion: six of the eight target data types are new work. The closest code to use again is `services/overpass.py`.

---

## 5. Parts specific to Idaho

### 5.1 In the assigned files

| File:line | Content |
|---|---|
| `routers/events.py:138` | Default `location="Boise, ID"` for `/events/refresh`. |
| `routers/campgrounds.py:2` | Docstring: "Idaho IDPR later". |
| `routers/campgrounds.py:130-132` | Provider `idaho` maps to `idahostateparks.reserveamerica.com`. |
| `routers/campgrounds.py:144-145` | Provider `idaho` maps to type `State`. |
| `routers/campgrounds.py:150` | Keyword `idpr` (Idaho Department of Parks and Recreation). |
| `routers/campgrounds.py:172` | The "reservable" filter accepts only providers `recreation_gov` and `idaho`. |
| `services/overpass.py:4-5` | Docstring mentions IDPR. The code is generic. |
| `services/news.py:5`, `36` | The docstring and the prompt mention "the federal land swap". This appears to be tuned to the Idaho context. |

`services/recreation.py`, `services/offroad.py`, `services/weather.py`, `services/research.py`, `routers/research.py`, `routers/news.py` and `routers/locations.py` contain no Idaho logic. They work for Utah as written.

### 5.2 In adjacent code that these flows use

| File:line | Content |
|---|---|
| `scheduler.py:466-483` | `_h_campgrounds_captcha` writes provider `idaho`. |
| `scheduler.py:624` | Notification text uses "Idaho" as the default. |
| `scout/scraper/app/sites/idaho.py` | Idaho state parks scraper. It is a stub. |
| `scout/scraper/app/main.py:28`, `101`, `161` | Defaults "Boise, ID" and "Idaho". |
| `routers/meta.py:501` | `/explore` default centre is Boise (43.61, -116.20). |
| `routers/meta.py:579` | Neighborhood scoring text says "Treasure-Valley". |
| `services/ai.py:88` | System prompt: "a family in the Treasure Valley, Idaho". |
| `config.py:46`, `scout/scraper/app/browser.py:84` | Time zone `America/Boise`. Salt Lake City uses `America/Denver`. Both are Mountain Time. |
| `routers/activity.py:102-103` | Default coordinates for Boise. |
| `services/assessor.py` | Meridian and Ada County parcel services. |
| `web/app.js:460`, `564`, `945`, `1255`, `1810` | Map and weather defaults for Boise. |
| `web/index.html:344` | Default text "Boise, ID". |
| `scout/db/seed.py` | Seed data along the Nampa to Boise corridor. |

### 5.3 In the data

- All 10 locations are in Idaho.
- All events, campgrounds and news rows come from those locations.
- The code comment records a test of the event aggregator URLs only for Boise (`scout/scraper/app/sites/events.py:29`).

---

## 6. Defects, dead code and security problems

Severity scale: medium = wrong result, lost data or abuse risk. Low = small error or maintenance cost.

### 6.1 Defects

| # | Sev | File:line | Defect |
|---|---|---|---|
| D1 | medium | `routers/events.py:127-134`, `scheduler.py:401-405` | `/events/sources` stores the URLs in job params. The handler does not send `urls` to the scraper. The scraper then reads the default aggregator pages. The response still says `queued: N`. |
| D2 | medium | `routers/events.py:97-119`, `scheduler.py:671-678` | `/events/watch` does not check `refresh_hours`. A negative value gives a negative `recur_seconds`. The job is then due again immediately. The lane gap is 45 seconds, so the scraper runs about each 45 seconds with no end. |
| D3 | medium | `routers/events.py:110-117` | Each `/events/watch` call adds a new recurring job. No check for an existing job. These jobs have no `location_id`, so `sync_locations` never removes them. |
| D4 | medium | `services/overpass.py:89-90`, `scheduler.py:379-390` | The OSM upsert replaces `meta`. This erases `city`, `state` and `geo_checked` that the reverse geocoder wrote. The loss repeats each week. A new geocode pass then repeats all Nominatim requests. |
| D5 | medium | `services/news.py:154` | `res.endswith(" 1")` is true for an insert and for an update. PostgreSQL returns `INSERT 0 1` in both cases with `ON CONFLICT DO UPDATE`. The `new` count is too high. The research watch then runs after each scan. The UI shows a wrong "+N new". |
| D6 | medium | `services/news.py:54-70` | The JSON extractor counts `[` and `]` characters. A bracket in prose, in a citation mark or in a title breaks the parse. The function then returns an empty list with no error. |
| D7 | medium | `services/recreation.py:187` | The code records a change only when `notify` is true. A poll with `notify=false` writes the snapshot but not the change. The next poll sees `available` as the old state. The transition is lost. |
| D8 | medium | `services/recreation.py:141-147`, `185` | One `SELECT` for each site and night. Example: 100 sites and 30 nights give 3,000 queries for one watch. |
| D9 | medium | `services/recreation.py:186`, `194-200` | Each poll appends a row for each site and night, changed or not. No retention rule exists. The table grows with each poll. |
| D10 | medium | `routers/campgrounds.py:54` | If the search result does not contain the requested ID, the code uses the first result. The row then gets the name and coordinates of a different campground. |
| D11 | medium | `routers/campgrounds.py:191`, `210-211` | The type filter runs in Python after the SQL `LIMIT`. A filtered request can return fewer rows than exist. |
| D12 | medium | `services/research.py:180`, `99`, `119-127`, `248-249` | The watch uses `updated_at` as "last check". A user edit also sets `updated_at`. Listings and news that arrived before the edit are then skipped. |
| D13 | medium | `routers/locations.py:61-71`, `scheduler.py:285-290` | An edit of label, centre or radius does not change the queued jobs. The sync adds a job only when none exists for that location and kind. The old label and old bounding box stay in use. |
| D14 | medium | `scheduler.py:431-448` | The backend geocodes each event without JSON-LD coordinates on each daily run, before the "exists" check at line 449. No cache exists. This repeats Census and Nominatim requests each day. |
| D15 | medium | `services/offroad.py:47`, `68-71`, `91` | The query returns 40 arbitrary segments with no geometry and no order. The result is not "nearest" and cannot go on a map. The cache keeps the empty result of a failed query for one day. |
| D16 | low | `routers/events.py:26-42` | Keyword match by substring gives wrong types. "tour" matches "tournament" and returns Music. "art" matches "party" and "start". "ride" matches "pride". |
| D17 | low | `routers/events.py:72` versus `40` | The SQL filter removes spaces from keywords such as `" run"`. The label function keeps them. A row can pass the filter for one type and show a different type. |
| D18 | low | `routers/events.py:66-67` | The state filter is `area ILIKE '%UT%'`. This also matches "South Jordan". The filter is not usable for Utah. |
| D19 | low | `routers/events.py:58-59` | `date_to` compares a timestamp to a date. The filter excludes events on the end date after 00:00. |
| D20 | low | `scheduler.py:456-459` | The event upsert does not refresh `ends_at`, `url`, `category`, `area` or `meta`. |
| D21 | low | `scheduler.py:417-428` | Date strings without an offset become naive datetimes. Event times may shift by the UTC offset. I did not test this against live data. |
| D22 | low | `routers/campgrounds.py:71`, `services/recreation.py:178` | JSON text built with `%` string formatting. A quote character in upstream data gives invalid JSON or an extra key. |
| D23 | low | `routers/campgrounds.py:141-156` | Type guess by keyword. A name that contains "campground" becomes `Private` when no earlier rule matches. Many Forest Service sites then show as private. |
| D24 | low | `routers/campgrounds.py:173-174` | The state filter also matches the campground name. |
| D25 | low | `routers/campgrounds.py:91-103` | A watch needs no existing campground. No foreign key. No limit on the date range. Each month in the range is one request at each poll. |
| D26 | low | `routers/campgrounds.py:249-263` | The availability query reads all snapshots of a campground. The docstring at line 9 says "for the range", but no range parameter exists. |
| D27 | low | `services/recreation.py:119-123`, `162-166` | The poll skips a failed month request. It still records the run as `ok`. |
| D28 | low | `services/recreation.py:194-220` | Snapshot insert, change insert and notification are not in one transaction. |
| D29 | low | `services/news.py:28`, `77`, `80-84` | The model ID `claude-sonnet-4-6` and the tool type `web_search_20250305` are fixed in code. The code does not check `stop_reason`. A response cut at `max_tokens: 2000` gives broken JSON and then an empty result (see D6). |
| D30 | low | `services/news.py:151` | The dedupe key is the raw URL. Google News RSS links are redirect URLs. The same article from the AI path and the RSS path gives two rows. |
| D31 | low | `services/news.py:145-150` | The upsert keeps the first `area` and `location_id`. An article that fits two locations shows under one. |
| D32 | low | `services/news.py:157-177` | The scan runs the locations one after the other and holds one database connection for the full run. The HTTP timeout is 120 seconds for each location. |
| D33 | low | `routers/news.py:16-17` | A negative `limit` reaches SQL and returns a 500 error. |
| D34 | low | `routers/news.py:21-24` | `POST /news/scan` runs the full scan inside the request. The request can take minutes. It may exceed the time limit of the Cloudflare proxy. No lock stops a second scan at the same time. |
| D35 | low | `services/research.py:147-159`, `229-246` | The city word is a match term. Almost all news for that city matches. Each pass can send up to 8 notifications for each item. |
| D36 | low | `routers/research.py:21`, `41`, `55`, `services/research.py:74` | Request bodies are untyped `dict` values. A wrong type gives a 500 error. |
| D37 | low | `routers/locations.py:23-29` | No validation of `sources`, `radius_mi`, `lat` or `lng`. A large radius gives a large Overpass bounding box. |
| D38 | low | `routers/locations.py:61-71` | `PUT` of an unknown ID returns `updated`. `PUT` replaces all fields. A body without `sources` removes all jobs of that location. |
| D39 | low | `routers/locations.py:57`, `70`, `79` | The router calls `sync_locations` in all modes. The worker skips it at startup when `orchestrator` is `n8n` (`scheduler.py:714-720`). The two rules disagree. |
| D40 | low | `services/overpass.py:36` | The filter excludes `access=customers` and `access=permit`. The file docstring says the source includes private campgrounds and RV parks. |
| D41 | low | `services/overpass.py:40-43` | The query reads nodes and ways. It does not read relations. |
| D42 | low | `services/offroad.py:59`, `65` | The longitude pad is not corrected for latitude. The comment at line 18 says about 70 miles. The box is 2 degrees wide. |
| D43 | low | `services/weather.py:9`, `services/offroad.py:14` | Process-memory caches with no size limit. A restart clears them. |
| D44 | low | `services/weather.py:34` | `days` has no upper limit. Open-Meteo rejects large values. The router catches the error. |

### 6.2 Dead code

| File:line | Item |
|---|---|
| `routers/events.py:111-114` | This code writes table `event_watches`. No code reads it. |
| `routers/events.py:127-134` | `/events/sources` has no effect (D1). The UI does not call it. |
| `routers/events.py:137-142` | `/events/refresh` has no UI caller. Only `scout/n8n/flows/README.md` mentions it. |
| `routers/events.py:145-164` | `/events/near-campgrounds` has no caller in the UI, the Android app or the tools. |
| `routers/campgrounds.py:223-233` | `/campgrounds/changes` has no caller in the UI, the Android app or the tools. |
| `routers/campgrounds.py:130-132`, `144-145` | Provider `idaho` branches. The scraper stub returns no rows. Only `scout/db/seed.py:85` makes one such row. |
| `routers/campgrounds.py:154` | `access == "private"`. The OSM query excludes these rows (`services/overpass.py:36`). |
| `services/overpass.py:68` | Name fallback to operator or "Campground (unnamed)". The query requires a name, so the fallback cannot run. |
| `services/recreation.py:22-23` | Unused imports `settings` and `ntfy`. |
| `services/research.py:186-191` | The "delisted" branch cannot run. The foreign key sets `listing_id` to NULL when a listing is deleted. No code deletes listings. |
| `routers/news.py:6` | Unused import `HTTPException`. |
| `routers/news.py`, `routers/research.py` | Each handler takes an unused `request` parameter. |
| `scout/db/schema.sql:95` | Column `events.size_estimate` is never written. |
| `scout/db/schema.sql:69` | Column `availability_snapshots.price` is never written. |
| `services/recreation.py:239-262` | Uses the old `scrape_jobs` and `job_runs` tables. The scheduler uses `scrape_queue`. Two job logs exist. |
| `scheduler.py:352-354`, `357-398` | Handlers `campground_poll` and `geocode_campgrounds` exist. No code queues the first run. |

### 6.3 Security problems

| # | Sev | File:line | Problem |
|---|---|---|---|
| S1 | medium | `main.py:97`, `scout/docker-compose.yml:47`, `permissions.py` | The auth gate is off by default (`SCOUT_AUTH_REQUIRED` defaults to `false`). When it is off, each endpoint in this part is open. That includes `POST /news/scan` (uses Anthropic credit), `POST /events/watch` (D2) and `POST /campgrounds/poll`. I did not read `.env`, so I do not know the live value. |
| S2 | medium | `routers/events.py:97-119` | See D2. A user with `events:manage` can start an endless scrape loop from the home IP address. |
| S3 | low | `scheduler.py:460-462`, `web/app.js:241` | Event `url` and `image` come from third-party JSON-LD. No code checks the URL scheme. The UI puts the URL in an `href`. A `javascript:` URL in a source page may run script on click. |
| S4 | low | `services/news.py:114-124` | The backend fetches a URL that comes from model output. It follows redirects. It has no block for private addresses. It reads the full response body into memory. |
| S5 | low | `services/overpass.py:16` | The third Overpass mirror is `maps.mail.ru`. Queries and the user agent with the owner's domain go to that host when the first two fail. |
| S6 | low | `services/recreation.py:26-27` | The client sends a Chrome user agent to undocumented recreation.gov endpoints. This is automated traffic that pretends to be a browser. |
| S7 | low | `routers/meta.py:321` | `/weather` has no permission rule. Any authenticated caller can use it as a relay to Open-Meteo and can grow the cache. |
| S8 | low | `routers/campgrounds.py:32-35` | `/campgrounds/search` relays each call to recreation.gov. No cache. No rate limit. |
| S9 | info | all routers | SQL text built with string joins uses fixed fragments, parameter numbers and validated integers. I found no injection path. |

---

## 7. Outbound network requests

Assumption for the volume column: 10 enabled locations with all sources on. Each number is an estimate.

The backend and scraper containers run on the Unraid host. The compose file has no proxy or VPN. Each request below leaves from the home IP address unless the table says otherwise.

### 7.1 Requests from the assigned files

| # | Target | Code | Trigger | Home IP | Volume (estimate) |
|---|---|---|---|---|---|
| 1 | `www.recreation.gov/api/search` | `services/recreation.py:66-81` | Weekly job for each location. UI search. Import. | yes | 10 each week from the scheduler. A few for each UI search. |
| 2 | `www.recreation.gov/api/camps/availability/campground/{id}/month` | `services/recreation.py:104-111` | Poll (manual or n8n). Live date check. | yes | Watches × months for each poll. 1 to 3 for each live check. No automatic schedule in Python. |
| 3 | `overpass-api.de`, `overpass.kumi.systems`, `maps.mail.ru` | `services/overpass.py:48-78` | Weekly job for each location. | yes | 10 each week. Up to 30 if mirrors fail. |
| 4 | `api.open-meteo.com/v1/forecast` | `services/weather.py:47-48` | Dashboard, explore page, AI planner. | yes | Fewer than 50 each day. One-hour cache. |
| 5 | `apps.fs.usda.gov` (MVUM ArcGIS) | `services/offroad.py:49-50` | Explore page. | yes | 2 for each new point. Fewer than 10 each day. |
| 6 | `api.anthropic.com/v1/messages` | `services/news.py:80-82` | Daily news scan. Manual scan. | yes for the API call. The web searches run at Anthropic. | 10 calls each day. Up to 50 searches each day. |
| 7 | News article pages (any host) | `services/news.py:114-124` | One `GET` for each AI news item. | yes | Up to 60 each day. |
| 8 | `news.google.com/rss/search` | `services/news.py:216` | Fallback when AI is off or fails. | yes | Up to 10 for each scan. |

### 7.2 Requests that these flows cause in adjacent code

| # | Target | Code | Trigger | Home IP | Volume (estimate) |
|---|---|---|---|---|---|
| 9 | `allevents.in`, `www.bandsintown.com` (Chromium page loads) | `scout/scraper/app/sites/events.py:22-34`, `117-136` | Daily `events` job for each location. Each `/events/watch` and `/events/refresh` call. | yes | 2 page loads for each location each day. About 20 each day. |
| 10 | `geocoding.geo.census.gov`, `nominatim.openstreetmap.org/search` | `geocode.py:23-56` from `scheduler.py:431-448` | Each event without coordinates, on each run (D14). | yes | 1 to 8 requests for each such event. A few hundred to a few thousand each day. |
| 11 | `nominatim.openstreetmap.org/reverse` | `geocode.py:59-75` from `scheduler.py:357-398` | Campground city and state backfill. | yes | Up to 3,652 for one full pass. The pass repeats after D4 erases the results. |
| 12 | Overpass (count query, parks query) | `services/neighborhoods.py:34-37`, `services/area_context.py:54-58` | Neighborhoods page. Listing modal. Explore page. | yes | Up to 40 after each restart, then cached one week. One for each new point for parks. |
| 13 | ntfy (internal container) | `notifications.notify` | Campground openings. Research events. | internal | Not applicable. |

### 7.3 Cost of the AI news scan (estimate)

- 10 locations give about 300 Claude calls each month and up to 1,500 web searches each month.
- The web search fee that I recall is 10 USD for 1,000 searches. Check this price. At that price the search fee is up to 15 USD each month.
- Token cost is extra. Search results count as input tokens. `claude-sonnet-4-6` costs 3 USD for one million input tokens and 15 USD for one million output tokens.
- I did not measure token use. My estimate for the total is 10 to 40 USD each month. The Anthropic console has the real number.
- This cost grows with each added location. It can use a large share of the 50 USD budget.

### 7.4 Notes on reputation

- The volume in this part is low compared to the Redfin scraper.
- Items 1, 2 and 9 are the higher-risk items. They send automated traffic that looks like a browser to sites with bot protection.
- Items 10 and 11 can break the Nominatim usage policy when they repeat. The scheduler comments record constant 429 answers from Nominatim (`scheduler.py:360-365`).
- Items 3, 4, 5 and 8 use public endpoints with an honest or default user agent.

---

## 8. Verdicts and reasons

### `routers/events.py` — rewrite

- Events are in the target scope. The endpoint shape is not.
- The map needs a query by bounding box and time window. This router has only text filters.
- The type must be a stored column that the AI can also set. The keyword guess gives wrong labels.
- Three of the five endpoints are dead or have defects (D1, D2, D3).
- Keep the idea of the nearest-place join and the type list.

### `routers/campgrounds.py` and `services/recreation.py` — drop

- Campgrounds and availability alerts are not in the owner's scope.
- The client uses undocumented endpoints with a browser user agent from the home IP address.
- The snapshot design has two medium defects (D8, D9).
- If the owner wants campgrounds on the map, store them as one POI category from OSM. The official RIDB API from recreation.gov gives facility data with a free key. Check that before use.
- Keep the "snapshot, compare, notify" pattern for listing price alerts.

### `services/overpass.py` — refactor

- This is the best base for the POI ingest. It has mirror fallback, an honest user agent, stable `osm:{type}/{id}` IDs and an upsert.
- Change the tag filter into a map from category to OSM tags.
- Merge `meta` in the upsert. Do not replace it (D4).
- Remove the `maps.mail.ru` mirror (S5).
- Add relations. Add a removal rule for places that leave OSM.

### `routers/news.py` and `services/news.py` — drop

- News is not in the owner's scope.
- Claude and Gemini can search the web in the chat app. Server-side AI curation pays for the same work again.
- The AI path has an open-ended monthly cost (section 7.3) and two medium defects (D5, D6).
- If the owner wants a news feed, keep only the RSS path. It is free and about 45 lines (`services/news.py:181-224`).

### `routers/research.py` and `services/research.py` — rewrite

- The table is empty. The feature is not in use.
- The idea fits the target: the AI must add data. A "saved item with notes and alerts" is the natural write target for the MCP server.
- Rewrite it as a general saved-places and notes feature for listings, places and events.
- Keep the three watch checks as the specification. Use a separate `checked_at` column (D12).

### `routers/locations.py` — refactor

- The concept is correct for the rebuild: an area of interest with a centre, a radius and source switches.
- Add validation, a geometry column, partial update and a refresh of job parameters after an edit (D13, D37, D38).
- Add POI categories as sources.

### `services/offroad.py` — drop

- Off-road routes are not in the owner's scope.
- The result has no coordinates. A map-centric app cannot show it (D15).
- If wanted later, add the USFS MVUM service as a map overlay layer in the browser. That needs no backend code.

### `services/weather.py` — keep

- It is small, generic and needs no key. Open-Meteo is free for non-commercial use.
- Small fixes: limit `days`, limit the cache size, move the emoji table to the UI.

---

## 9. Code and ideas to use again

**Code**

- `services/overpass.py:48-78` — Overpass request with mirror fallback and a policy-compliant user agent.
- `services/overpass.py:81-95` — upsert of OSM elements with `osm:{type}/{id}` IDs.
- `services/neighborhoods.py:28-33` — a first OSM tag list for cafes, restaurants, bars, pubs, shops and parks.
- `services/weather.py` — the full file, including the WMO code table.
- `scout/scraper/app/sites/events.py:37-114` — the JSON-LD `Event` extractor. It works on any page with schema.org markup. It may also work with a plain HTTP request for many sites.
- `scheduler.py:431-448` — the order of geocode attempts for an event: street address, venue plus address, venue plus area, address.
- `routers/events.py:151-163` — the `JOIN LATERAL` nearest-neighbour query with `ST_DWithin`. The same pattern answers "what is near this listing".
- `services/news.py:184-207` — the Google News RSS query and parser.
- `services/news.py:107-111` — the `og:image` regular expressions.
- `routers/events.py:26-33` — the event type list, as seed values for a stored category.

**Ideas**

- The location model: label, centre, radius, source switches, and a sync that makes the job queue match the table.
- The research watch checks: price or status change, new listing in a radius, keyword match.
- The snapshot, compare and notify pattern from `recreation.poll_campground`.
- The rule in `/explore` that each section fails alone and returns an empty list (`routers/meta.py:560-564`).
- The `scrape_queue` lanes with a cooldown for each site (in `scheduler.py`, outside this part).

**Data**

- The 2,586 events, 3,652 campgrounds, 4,414 news items and 10 locations are all Idaho data. They have low value for Salt Lake City. The rebuild does not need to migrate them.

---

## 10. Risks for the rebuild

1. **Six target data types are new.** No schema, source or UI exists for restaurants, coffee shops, wineries, breweries, shopping or entertainment.
2. **OSM has gaps.** OSM has names and coordinates. It often has no opening hours and never has ratings. Winery data may be thin in Utah. A paid places API may be necessary for ratings. That cost must fit in the 50 USD budget.
3. **Event sources are weak.** Two aggregator sites feed all events. Both need a browser from the home IP address. Their coverage for Salt Lake City is not tested. An event API with a key, or venue calendar feeds, may be necessary.
4. **No unified place model.** Events, campgrounds and news each have a separate table and API shape. The map needs one query: bounding box, categories, time window.
5. **The API computes categories at read time.** Event type and campground type are keyword guesses. The AI and the data explorer need stored, editable values.
6. **No geocode cache.** More events and more places will multiply geocoder requests. Nominatim limits use to one request each second and can block a client.
7. **Process-memory caches.** Weather, off-road, parks and amenity counts are lost at each restart. Each deploy causes a burst of Overpass requests.
8. **Hidden coupling.** `routers/meta.py` imports private helpers from `routers/campgrounds.py` and `routers/events.py` (`meta.py:193-194`, `219`). The research watch reads `listings` and `news_items` directly.
9. **Two job logs.** `scrape_jobs` with `job_runs`, and `scrape_queue`. The rebuild must select one.
10. **No tests.** No test covers this part. A rewrite has no safety net for behaviour that the owner relies on.
11. **Idaho defaults are spread across the stack.** They are in the backend, the scraper, the UI and the seed data (section 5).
12. **Open-by-default auth.** With the gate off, write and cost-bearing endpoints are public through the Cloudflare Tunnel (S1).
13. **AI cost has no cap.** The news scan cost grows with the location count. No budget check exists.
14. **MCP has no tools for this content.** The only read path is free-form SQL through `db_query`. The need "the AI must add data" is new work for events and places.
15. **Third-party terms.** Automated reads of `allevents.in`, `bandsintown.com`, Google News RSS and the recreation.gov internal API may conflict with the terms of those sites. Check before the rebuild keeps one of them.

---

## 11. Open questions for the owner

1. Do you still want campgrounds, availability alerts and off-road routes? The new scope does not list them.
2. Do you still want a news feed? If yes: free RSS only, or AI curation with a monthly API cost?
3. The research tracker has no rows. Is a general "saved places and notes" feature an acceptable replacement?
4. Is `SCOUT_AUTH_REQUIRED` on in production? I did not read `.env`.
5. Must the Idaho events, campgrounds, news and locations move to the new database, or can they stay in an archive?
6. For places, is OSM data (free, no ratings) sufficient? Or do you want ratings and hours from a paid API?
7. Which areas around Salt Lake City must be the first locations, and with what radius?
