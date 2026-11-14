# Job scheduler and scrape queue: code analysis

- Date: 2026-11-14
- Part: job scheduler and scrape queue
- Scope: analysis only. This work changed no source code.
- Method: I read each file in the list fully. I also read the code that these files call.
- Not read: `CREDENTIALS.local.txt` and `.env` files. Production values of environment variables are unknown.
- Not tested: I did not start containers. I did not send requests to external sites. Each defect is a result of code analysis.

## 1. Summary

1. The job system is one asyncio task inside the backend process. It reads the `scrape_queue` table and calls the scraper container by HTTP.
2. The design has ideas that the rebuild can use again. Examples are lanes, a lane-wide pause after a block, recurring rows and an approval gate.
3. The design does not protect the home IP address. The reasons are:
   - Each outbound request leaves from the home IP address. The code has no proxy option and no request budget.
   - The block state is in process memory. A backend restart deletes it.
   - Three code paths ignore the block state: `gallery_enrich`, the on-demand listing routes and the custom scrapers.
   - A block never stops a source fully. The system tries again without an end.
   - Enrichment needs about 5 Redfin requests for each listing. A new area of 10,000 listings needs about 50,000 requests (estimate).
4. Verdicts: rewrite the queue engine as a worker container. Drop the Redfin handlers, the CAPTCHA proxy, the custom scraper registry and `routers/jobs.py`. Refactor the Overpass, events and news handlers into worker adapters.
5. Warning for the restart: the scheduler is on by default. If the old backend starts with the current database, it sends requests again in about 60 seconds. See risk R1.

## 2. Files

| File | Lines | Purpose |
|---|---|---|
| `scout/backend/app/scheduler.py` | 765 | Queue worker loop, lanes, backoff, 13 job handlers, schedule reconcile. |
| `scout/backend/app/routers/scrape.py` | 172 | Queue list, enqueue, approve. Also three on-demand photo and detail routes. |
| `scout/backend/app/routers/jobs.py` | 43 | Read-only view of the older `scrape_jobs` and `job_runs` tables. |
| `scout/backend/app/routers/scrapers.py` | 59 | REST routes for the custom scraper registry. |
| `scout/backend/app/services/scrapers.py` | 114 | Registry storage and runner. It calls the scraper `/fetch_extract` endpoint. |
| `scout/backend/app/routers/captcha_proxy.py` | 102 | Public HTTP and WebSocket proxy to the noVNC screen of the scraper browser. |

Related code that I read for context: `main.py`, `config.py`, `db.py`, `permissions.py`, `geocode.py`, `notifications.py`, `mcp_server.py`, `routers/locations.py`, `routers/events.py`, `routers/realestate.py`, `routers/activity.py`, `routers/meta.py`, `services/overpass.py`, `services/recreation.py`, `services/news.py`, the scraper service, `db/migrations/003`, `007`, `011` and `docker-compose.yml`.

## 3. Job model

Table: `scrape_queue` (`scout/db/migrations/003_scrape_queue.sql`).

| Column | Type | Use |
|---|---|---|
| `id` | bigserial | Primary key. |
| `kind` | text | Selects the handler. |
| `location` | text | Free text, for example "Boise, ID". |
| `params` | jsonb | Handler arguments. Also holds `location_id` and the `approved` flag. |
| `priority` | int | A lower number runs first. Default 100. |
| `status` | text | `queued`, `running`, `done`, `needs_approval`. |
| `not_before` | timestamptz | Earliest start time. Holds the recurrence delay and the backoff delay. |
| `attempts` | int | Failure count. Reset to 0 when a recurring job succeeds. |
| `last_error` | text | Last error text, 500 characters maximum. |
| `result` | jsonb | Last result. |
| `recur_seconds` | int | Interval for a recurring job. NULL means one run. |
| `expires_at` | timestamptz | A recurring job stops after this time. |
| `created_at`, `updated_at` | timestamptz | Time stamps. |

Index: `scrape_queue_pick_ix (status, not_before, priority)`.

Facts about the model:

- A recurring job is one row that the worker uses again. The row keeps only the last result. There is no run history.
- A one-run job gets status `done`. The daily `queue_prune` job deletes `done` rows after 14 days.
- A failed job gets status `queued` again. There is no terminal failure status and no maximum for `attempts`.
- The schema comment lists `error` and `blocked` as statuses. The code never writes them.
- There is no unique key. Two rows can describe the same work.

## 4. Worker loop

Location: `scheduler.worker()` (`scheduler.py:702-765`). `main.py:33-34` starts it as an asyncio task in the API process when `SCOUT_SCHEDULER_ENABLED` is true. The default is true (`config.py:39`).

Start sequence:

1. Change each `running` row to `queued`.
2. Make sure that one `detail_enrich` chain exists.
3. Make sure that the four singleton jobs exist: `news_scan`, `research_watch`, `gallery_enrich`, `queue_prune`.
4. If `SCOUT_ORCHESTRATOR` is `python` (default), reconcile the recurring jobs with the `locations` table.

Loop sequence:

1. Each 600 seconds, change stale `running` rows to `queued`. A row is stale after 2 hours if no live task owns it.
2. Collect completed lane tasks. Set a 45-second gap (`TICK`) for that lane.
3. Calculate the busy lanes: lanes with a task, lanes in the 45-second gap, lanes in a block cooldown.
4. Claim one due job from a free lane. Read the 40 best rows by `priority`, then `not_before`.
5. Start the job as an asyncio task. Sleep 1 second and loop.
6. If no job is due, sleep 3 seconds when a task runs. Sleep 45 seconds when no task runs.

Result handling (`_run_job_inner`, `scheduler.py:663-694`):

- Success, recurring and not expired: status `queued`, `attempts = 0`, `not_before = now + recur_seconds`.
- Success, other: status `done`.
- Exception: status `queued`, `attempts + 1`, `not_before = now + backoff`.

## 5. Lanes

A lane groups the job kinds that send requests to the same site. One job runs in each lane at a time. Different lanes run at the same time. The map is `LANE` (`scheduler.py:592-601`).

| Lane | Job kinds | External target |
|---|---|---|
| `redfin` | `realestate`, `photo_enrich`, `detail_enrich`, `gallery_enrich` | redfin.com, through the scraper browser |
| `events` | `events` | allevents.in, bandsintown.com, Census geocoder, Nominatim |
| `camp` | `campgrounds_osm`, `campgrounds_rec`, `campground_poll`, `geocode_campgrounds` | Overpass, recreation.gov, Nominatim |
| `captcha` | `campgrounds_captcha` | idahostateparks.reserveamerica.com |
| `news` | `news_scan` | api.anthropic.com or news.google.com, plus news sites |
| `research` | `research_watch` | None. Database only. |
| `maint` | `queue_prune` | None. Database only. |

The scraper has one browser and one lock (`scraper/app/browser.py:65`). Browser jobs from the `redfin`, `events` and `captcha` lanes wait for that lock.

## 6. Backoff and cooldown

Constants (`scheduler.py:29-34`):

| Name | Value | Meaning |
|---|---|---|
| `TICK` | 45 s | Gap between two jobs in one lane. Also the idle poll interval. |
| `_ERR_BACKOFF` | 300 s | First delay after a usual error. |
| `_MAX_ERR_BACKOFF` | 7,200 s | Maximum delay after a usual error. |
| `_BLOCK_BACKOFF` | 1,800 s | First delay after a block. |
| `_MAX_BLOCK_BACKOFF` | 21,600 s | Maximum delay after a block. |
| `_STALE_RUNNING_S` | 7,200 s | Age at which a `running` row is stale. |

Job backoff (`_backoff`, `scheduler.py:658-660`): `min(cap, base * 2^attempts)`.

- Usual error: 5 min, 10 min, 20 min, 40 min, 80 min, then 2 h for each next failure.
- Block: 30 min, 1 h, 2 h, 4 h, then 6 h for each next failure.

Block detection (`_is_block`, `scheduler.py:582-584`): the error text contains `rate-limit`, `429`, `block` or `captcha`.

Lane cooldown (`_note_block`, `scheduler.py:51-57`):

- A block pauses the full lane, not only the job.
- The pause is `min(6 h, 30 min * 2^(n-1))`. `n` is the count of consecutive blocks in the lane.
- A successful job in the lane resets `n` (`scheduler.py:669-670`).
- `photo_enrich` and `detail_enrich` also pause the lane when more than half of a batch is blocked.
- The state is in two Python dictionaries (`scheduler.py:39-40`). It is not in the database.

Retry in `_scraper_post` (`scheduler.py:72-94`): one retry after 8 seconds for a transient failure. There is no retry after a block or an HTTP 4xx status.

History (fact from commit `06f8ae4`, 2026-10-28): before that commit the block text was lost. Blocked cities got the 5-minute backoff. The result was 29,000 failed scrapes in 3 weeks. That is about 1,380 failed scrapes each day (calculated).

## 7. Job kinds

"Sync" means `sync_locations()`. It adds one recurring job for each enabled location and source.

| Kind | Lane | Who adds it | Interval | Priority | Work | External requests for each run |
|---|---|---|---|---|---|---|
| `realestate` | redfin | Sync, `POST /scrape/enqueue`, MCP `enqueue_scrape` | 24 h | 90 or 100 | Scraper `/scrape` for one city. The scraper sends rows to `/realestate/ingest`. Then it adds a `photo_enrich` job. | 1 page load, 1 autocomplete call, 1 to 24 `gis-csv` calls |
| `photo_enrich` | redfin | `realestate` handler, itself, `/scrape/photos/route`, `/scrape/photos/near` | Adds its next job after 300 s. 1,800 s if mostly blocked. | 1, 2, 500, 600 | Fetches `og:image` for a maximum of 30 listings. | Maximum 30 HTML fetches |
| `detail_enrich` | redfin | Worker start, `realestate` handler, itself | 300 s or 1,800 s | 650 | Fetches facts and photo for 15 listings. | 15 x 3 = 45 fetches |
| `gallery_enrich` | redfin | Singleton | 30 min | 120 | Loads 8 listing pages. Stores the photo URLs. | 8 full page loads |
| `events` | events | Sync, `/events/watch`, `/events/refresh`, `/events/sources` | 24 h | 90, 80, 70 | Scraper `/scrape_events`. Parses JSON-LD. Geocodes and stores events. | 2 page loads, plus geocode calls |
| `campgrounds_osm` | camp | Sync | 7 days | 90 | Overpass query for a bounding box. | 1. Maximum 3 with mirrors. |
| `campgrounds_rec` | camp | Sync | 7 days | 90 | recreation.gov search for the location label. | 1 |
| `campground_poll` | camp | No code path adds it | none | none | Polls each enabled campground watch. | watches x months |
| `geocode_campgrounds` | camp | No code path adds the first job. Then itself. | 60 s or 600 s | 700 | Reverse geocodes 15 campgrounds. | 15 Nominatim calls |
| `campgrounds_captcha` | captcha | Manual enqueue. Needs approval. | none | 1 after approval | Scraper opens the Idaho reservation site. The parser is not written. | 1 page load |
| `news_scan` | news | Singleton | 24 h | 120 | AI news curation or RSS for each enabled location. | 1 call for each location, plus image lookups |
| `research_watch` | research | Singleton | 3 h | 120 | Compares tracked listings and news in the database. | None |
| `queue_prune` | maint | Singleton | 24 h | 120 | Deletes `done` one-run rows older than 14 days. | None |

Approval gate (`scheduler.py:618-628`): a `campgrounds_captcha` job without `params.approved` gets status `needs_approval`. The worker sends a notification. `POST /scrape/approve/{id}` sets the flag and priority 1.

## 8. Entry points

| Entry point | File and line | Effect |
|---|---|---|
| `GET /scrape/queue` | `routers/scrape.py:25` | Lists jobs and a count for each status. |
| `POST /scrape/enqueue` | `routers/scrape.py:49` | Adds a job of a known kind with free `params`. |
| `POST /scrape/photos/route/{id}` | `routers/scrape.py:61` | Adds a priority 1 `photo_enrich` job for the stops of a route. |
| `POST /scrape/photos/near` | `routers/scrape.py:145` | Adds a priority 2 `photo_enrich` job for a box around a position. |
| `POST /scrape/photos/listing` | `routers/scrape.py:80` | Calls the scraper directly. No queue. |
| `POST /scrape/listing/detail` | `routers/scrape.py:111` | Calls the scraper directly. No queue. The SPA calls it when a listing opens (`web/app.js:330`). |
| `POST /scrape/approve/{id}` | `routers/scrape.py:157` | Approves a job. |
| MCP `enqueue_scrape` | `mcp_server.py:69` | Adds a job. It does not check `kind`. |
| MCP `scrape_queue_status` | `mcp_server.py:80` | Lists recent jobs. |
| `/locations` create, update, delete, sync | `routers/locations.py:57-87` | Calls `sync_locations()`. |
| `/events/watch`, `/events/refresh`, `/events/sources` | `routers/events.py:116-141` | Adds `events` jobs. |
| `POST /scrapers/{name}/run`, `POST /scrapers/run-due` | `routers/scrapers.py:47-59` | Runs custom scrapers directly. No queue. |
| `GET /listings/gallery` | `routers/meta.py:150` | Calls the scraper directly. No queue. |

## 9. Components: quality and verdict

| Component | Files | Quality | Verdict | Reason |
|---|---|---|---|---|
| Queue engine: claim, lanes, backoff, sweep | `scheduler.py:29-67`, `580-765` | Fair | Rewrite | The ideas are correct. The state is in memory, the claim is not atomic and the worker is in the API process. |
| Redfin handlers: `realestate`, `photo_enrich`, `detail_enrich`, `gallery_enrich` | `scheduler.py:97-196`, `302-341`, `486-526` | Fair | Drop | They scrape Redfin from the home IP address. A paid listing source replaces them. |
| Events handler and event ingest | `scheduler.py:401-463` | Fair | Refactor | The JSON-LD idea is good. The handler geocodes each event again on each run. |
| Campground handlers: OSM, recreation.gov, poll, geocode | `scheduler.py:344-398` | Fair | Refactor | The Overpass pattern can supply restaurants, cafes, breweries, wineries and shops. Campgrounds are not in the target scope. |
| CAPTCHA campground handler and approval gate | `scheduler.py:466-483`, `618-628` | Poor | Drop the handler. Keep the gate idea. | The scraper side is a stub that returns no data. |
| News, research and prune handlers | `scheduler.py:529-560` | Good | Keep | Thin wrappers. Move them to the worker. |
| Schedule reconcile: `sync_locations`, `ensure_singletons` | `scheduler.py:201-299` | Fair | Refactor | Good reconcile pattern. Edits do not reach existing jobs. Redfin is hard-coded. |
| Queue API | `routers/scrape.py` | Fair | Rewrite | The queue routes are small and useful. The direct scraper calls must go. |
| Older job status API | `routers/jobs.py` | Poor | Drop | It reads two tables that the queue never writes. The SPA does not call it. |
| Custom scraper registry | `routers/scrapers.py`, `services/scrapers.py` | Poor | Drop | The `scrapers` table has 0 rows. The runner has no URL check, no pacing and no dedup. |
| CAPTCHA proxy | `routers/captcha_proxy.py` | Fair code, poor security design | Drop | It is a public remote control for a browser in the home network. The target needs no CAPTCHA. |

## 10. Defects

Severity is my estimate of the effect on the rebuild goals.

### 10.1 Defects that put the home IP address at risk

| # | Severity | File and line | Defect |
|---|---|---|---|
| D1 | High | `scheduler.py:486-526` | `gallery_enrich` has no block detection. A block page has no photos, so the handler marks 8 listings `photos_miss` and reports success. |
| D2 | High | `scheduler.py:669-670` | Each successful job resets the block counter of the lane. The false success from D1 resets the Redfin counter. The cooldown then starts at 30 minutes again. |
| D3 | High | `routers/scrape.py:95`, `routers/scrape.py:132`, `routers/meta.py:150` | The on-demand routes call the scraper directly. They ignore the lane, the 45-second gap and the cooldown. They do not report a block to the lane. |
| D4 | High | `scheduler.py:104-105`, `156-158` | `photo_enrich` chains multiply. Each `realestate` run and each `/scrape/photos/near` call starts a new chain. Each chain adds its next job while photos are pending. `enqueue()` has no dedup. |
| D5 | High | `scheduler.py:39-40` | Lane cooldown and block counters are in memory. A backend restart deletes them. |
| D6 | High | `scheduler.py:658-660`, `684-694` | There is no maximum for attempts and no stop state. A blocked source gets probe requests without an end. The owner gets no alert. |
| D7 | Medium | `scheduler.py:72-94`, `scraper/app/browser.py:109` | A caller timeout does not cancel the request in the scraper. The request waits for the browser lock and runs later. The retry adds a second request. Redfin gets duplicate work. |
| D8 | Medium | `scheduler.py:431-449` | Event ingest geocodes before it checks if the event exists. Each daily run sends Census and Nominatim calls again for the same events. |
| D9 | Medium | `services/scrapers.py:73-100` | Custom scrapers run without the queue. They have no lane, no pacing and no block detection. |
| D10 | Medium | `main.py:36-37`, `scheduler.py:708` | A backend stop does not cancel lane tasks. The start step queues the same jobs again with a past `not_before`. Each deploy can repeat scrapes that were in progress. |
| D11 | Low | `routers/scrape.py:41-46` | `recur_seconds` and `priority` have no limits. A value of 1 second makes a job run each 45 seconds. |

### 10.2 Defects in queue correctness

| # | Severity | File and line | Defect |
|---|---|---|---|
| D12 | Medium | `scheduler.py:609-630` | The claim is a SELECT and then an UPDATE. There is no row lock and no status check in the UPDATE. Two worker processes can take the same job. |
| D13 | Medium | `scheduler.py:609-614` | The claim reads 40 rows before it filters by lane. If 40 due rows belong to busy or paused lanes, free lanes get no work. |
| D14 | Medium | `scheduler.py:664-668`, `routers/scrape.py:85-108`, `118-142` | A handler holds a pool connection during slow network calls, up to 420 seconds. The pool has 8 connections (`db.py:18`). Seven lanes exist. API requests can wait for a connection. |
| D15 | Medium | `scheduler.py:285-290` | `sync_locations` adds a job only when the key `(location_id, kind)` is absent. A changed label, position or radius does not change the existing job. |
| D16 | Medium | `scheduler.py:403-405` | The `events` handler does not send `params.urls` to the scraper. `POST /events/sources` (`routers/events.py:132`) has no effect on the URLs. |
| D17 | Medium | `scheduler.py:469`, `docker-compose.yml:91` | The CAPTCHA job timeout is 420 seconds. The solve window is 900 seconds. The backend stops the wait before the window ends, then tries again. |
| D18 | Low | `scheduler.py:582-584` | Block detection uses substrings. The text `429` in a URL or an ID causes a false block. The text `block` in an unrelated error does the same. |
| D19 | Low | `scheduler.py:155`, `335` | A batch of one listing can never report "mostly blocked". The test is `blocked > max(1, n // 2)`. |
| D20 | Low | `routers/scrape.py:157-172` | Approve does not check the job kind or status. It can queue a `running` or `done` job again. |
| D21 | Low | `routers/scrape.py:26` | `limit` has no bounds. A negative value causes a database error and HTTP 500. |
| D22 | Low | `routers/scrape.py:149-150` | The "near" box uses the same degree value for latitude and longitude. The box is too narrow east to west. |
| D23 | Low | `scheduler.py:110-129` | `photo_enrich` ignores its `location` argument. Each chain works on the full table. |
| D24 | Low | `scheduler.py:263` | The site `redfin` is hard-coded in the schedule. |
| D25 | Low | `scheduler.py:491` | The worker imports `is_listing_photo` from a router module. The worker depends on the web layer. |
| D26 | Low | `services/scrapers.py:93-99` | The runner ignores each record error. It adds all rows again on each run. It writes status `ok` when it wrote 0 rows. |
| D27 | Low | `routers/captcha_proxy.py:55-57` | The proxy sends the upstream `content-encoding` header with a body that httpx already decoded. A compressed upstream response would be corrupt. |
| D28 | Low | `scout/backend/tests/` | No test covers the scheduler, the backoff or the lanes. |

## 11. Dead code

| Item | File and line | Evidence |
|---|---|---|
| `GET /jobs`, `GET /jobs/runs` | `routers/jobs.py:17-43` | The SPA has no call to `/jobs`. The queue never writes `scrape_jobs` or `job_runs`. Only `recreation.run_poll` and the RapidAPI pull write them. |
| `campground_poll` handler | `scheduler.py:352-354` | No code path adds this kind. `POST /campgrounds/poll` calls the service directly. |
| First `geocode_campgrounds` job | `scheduler.py:357-398` | No code path adds the first job. A person or n8n must add it. |
| `campgrounds_captcha` path | `scheduler.py:466-483`, `scraper/app/sites/idaho.py:36-39` | The scraper returns an empty list. The parser is a TODO. |
| Custom scraper registry | `routers/scrapers.py`, `services/scrapers.py` | The `scrapers` table has 0 rows. The n8n flow that calls `run-due` is not in the repository. |
| `event_watches` table | `routers/events.py:112` | The code writes rows. No code reads them. |
| `max_pages` argument | `scheduler.py:101` | The Redfin scraper ignores it. |
| `err` argument of `_backoff` | `scheduler.py:658` | Not used. |
| Statuses `error`, `blocked` | `003_scrape_queue.sql:9` | The code never writes them. |
| `request` arguments | `routers/scrapers.py:27`, `32`, `42`, `48`, `58` | Not used. |
| `SCOUT_ORCHESTRATOR=n8n` mode | `scheduler.py:714-720` | The repository has no n8n flow files, only a README. |

## 12. Security problems

The containers are stopped now. These problems return if the old stack starts.

| # | Severity | File and line | Problem |
|---|---|---|---|
| S1 | High | `routers/captcha_proxy.py:43-102`, `main.py:101` | The CAPTCHA proxy gives full mouse and keyboard control of a live browser to each holder of one path token. The path skips the login gate. The browser is in the home Docker network. It can open internal services and LAN addresses. VNC has no password (`scraper/entrypoint.sh:16`). Chromium runs with `--no-sandbox` (`scraper/app/browser.py:85`). |
| S2 | High | `scout/docker-compose.yml:52`, `93` | The token value is a default in the compose file. The file is in git. I do not print the value here. |
| S3 | High | `routers/activity.py:31-40`, `scraper/app/relay.py:41-45` | `/ws/activity` accepts each WebSocket connection without a login. The HTTP middleware does not cover WebSocket connections. A CAPTCHA alert carries `novnc_url`, which contains the token. An anonymous client can receive it. |
| S4 | Medium | `routers/activity.py:127-130` | `GET /notifications` has no permission check. Each logged-in user can read stored CAPTCHA alerts with the token URL. |
| S5 | High when the login gate is off | `permissions.py` (`has`), `docker-compose.yml:47` | `SCOUT_AUTH_REQUIRED` defaults to false. Then each `need()` check passes. All queue and scraper routes are open on the public tunnel. The production value is unknown. |
| S6 | High | `routers/scrapers.py:17`, `services/scrapers.py:47`, `77-81`, `scraper/app/main.py:214-234` | Server-side request forgery. A custom scraper accepts each URL. The browser loads it and can return the page markup. Internal services are reachable. `file://` URLs may also load. I did not test this. |
| S7 | Medium | `routers/scrape.py:41-57`, `mcp_server.py:69-76`, `scheduler.py:618` | The enqueue paths accept free `params`. A caller can set `approved: true` and skip the approval gate. MCP `enqueue_scrape` does not check `kind`. An unknown kind fails and tries again without an end. |
| S8 | Low | `routers/captcha_proxy.py:48` | The proxy sends the caller's `Cookie` and `Authorization` headers to the noVNC server. |
| S9 | Low | `routers/captcha_proxy.py:60-102` | The WebSocket bridge has no idle timeout, no viewer limit and no audit log. |
| S10 | Low | `services/overpass.py:13-17` | The Overpass fallback list sends queries to two third-party mirrors: `overpass.kumi.systems` and `maps.mail.ru`. |

## 13. Outbound requests and volume

All requests in this table leave from the home IP address. The code has no proxy setting. Requests to `scraper`, `ntfy` and noVNC stay inside the Docker network and are not in the table.

Basis for each estimate:

- 10 enabled locations, each with listings, events and campgrounds (database profile and `PROGRESS.md`).
- 13,031 Redfin listings in the database.
- 50 to 200 new listings each day in the 10 areas (assumption, not measured).
- The job intervals in the code.

### 13.1 Steady state, no block (estimate)

| Target | Job or route | Requests for each run | Runs each day | Requests each day |
|---|---|---|---|---|
| redfin.com | `realestate` | 3 to 26 | 10 | 100 to 260 |
| redfin.com | `gallery_enrich` | 8 full page loads | 48 | 384 page loads until the backlog is empty (about 34 days for 13,000 listings). Then 50 to 200. |
| redfin.com | `photo_enrich` | 1 for each new listing | varies | 50 to 200 |
| redfin.com | `detail_enrich` | 3 for each new listing | varies | 150 to 600 |
| redfin.com | On-demand routes from the UI | 1 to 3 for each opened listing | user | 0 to 100 |
| redfin.com | **Total** | | | **About 700 to 1,500** |
| zillow.com | Manual only. No scheduled job. | 2 or more page loads | 0 | 0 |
| allevents.in | `events` | 1 page load | 10 | 10 |
| bandsintown.com | `events` | 1 page load | 10 | 10 |
| geocoding.geo.census.gov | Event geocode, location geocode | 1 to 4 for each event without coordinates | 10 | 0 to 2,000 |
| nominatim.openstreetmap.org | Event geocode fallback | 0 to 4 for each event without coordinates | 10 | 0 to 2,000 |
| nominatim.openstreetmap.org | `geocode_campgrounds` | 15 | 0 if no chain is active | 0. One full pass is about 3,650 calls. |
| overpass-api.de and 2 mirrors | `campgrounds_osm` | 1 to 3 | 10 each week | 1 to 4 |
| recreation.gov | `campgrounds_rec` | 1 | 10 each week | 1 to 2 |
| recreation.gov | `campground_poll` | watches x months | not scheduled by code | Unknown. The watch count is not in the profile. |
| api.anthropic.com | `news_scan`, AI mode | 1 call for each location, maximum 5 web searches each | 1 | 10 |
| Assorted news sites | `news_scan`, AI mode, image lookup | Maximum 6 for each location | 1 | Maximum 60 |
| news.google.com | `news_scan`, RSS mode | 1 for each location | 1 | 10 |

Notes:

- A full page load in Chromium also sends many sub-requests for scripts, images and trackers. The count is about 100 for each page (estimate).
- The event geocode range is wide because the share of events without coordinates is unknown. One run finds about 47 events for Boise (`PROGRESS.md`).
- `news_scan` in AI mode uses `claude-sonnet-4-6` with web search. The model price is 3 USD for each million input tokens and 15 USD for each million output tokens. Web search has a separate fee. This report does not estimate the monthly cost. The news analysis must compare it with the 50 USD budget.

### 13.2 First load of a new area (estimate)

Enrichment needs about 5 Redfin requests for each listing: 1 photo fetch, 3 detail fetches and 1 gallery page load.

- The Redfin lane can run about 1,150 jobs each day. That is one job each 75 seconds: a 45-second gap plus about 30 seconds of work.
- With some `photo_enrich` chains active, the lane can send about 30,000 photo fetches in one day.
- One `detail_enrich` chain sends a maximum of 288 x 45 = 12,960 requests each day.
- A Salt Lake City area with 10,000 listings (assumption) would need about 50,000 Redfin requests in the first weeks.

### 13.3 During a block (estimate)

- Before commit `06f8ae4`: about 1,380 failed scrapes each day for 3 weeks (calculated from the commit text). Each failed scrape sent 2 to 4 requests. That is about 2,800 to 5,500 blocked requests each day.
- After the commit: the lane pauses 30 minutes to 6 hours. Each probe sends 2 to 30 requests. The count is about 10 to 400 requests each day. The probes never stop.
- `gallery_enrich` can send 8 page loads into a block and can reset the block counter (D1, D2).

### 13.4 Possible cause of blocks on other sites

Redfin answers through CloudFront (`scraper/app/sites/redfin.py:1-8`). A shared IP reputation list may explain why Amazon and other sites also restricted the address. This is a hypothesis. The code gives no evidence for it.

## 14. Move to a worker container that reads jobs from the database

### 14.1 Rules

1. The API container never sends a scrape request. It only writes a job row.
2. The worker container is the only process that calls external data sources.
3. All queue state is in Postgres: jobs, runs, schedules and provider state.
4. Each provider has a request budget and an on/off switch in the database.
5. After a set number of blocks, the worker disables the provider. A person must enable it again.

### 14.2 Tables (sketch)

Put these tables in a schema of their own. The 110 n8n tables are in `public` now.

```sql
CREATE TABLE provider (               -- replaces the LANE map and the in-memory dictionaries
  key                text PRIMARY KEY,           -- 'listings_api', 'overpass', 'nominatim', ...
  enabled            boolean NOT NULL DEFAULT true,
  min_gap_seconds    int  NOT NULL DEFAULT 45,
  daily_budget       int,                        -- maximum requests each day
  monthly_cost_cap   numeric,                    -- USD, for paid sources
  requests_today     int  NOT NULL DEFAULT 0,
  budget_day         date NOT NULL DEFAULT current_date,
  consecutive_blocks int  NOT NULL DEFAULT 0,
  cooldown_until     timestamptz,
  next_start_at      timestamptz NOT NULL DEFAULT now(),
  running_job_id     bigint
);

CREATE TABLE schedule (               -- replaces sync_locations and ensure_singletons
  id            bigserial PRIMARY KEY,
  kind          text NOT NULL,
  provider      text NOT NULL REFERENCES provider(key),
  area_id       bigint,
  params        jsonb NOT NULL DEFAULT '{}',
  every_seconds int  NOT NULL,
  enabled       boolean NOT NULL DEFAULT true,
  next_due_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (kind, area_id)
);

CREATE TABLE job (                    -- replaces scrape_queue
  id           bigserial PRIMARY KEY,
  kind         text NOT NULL,
  provider     text NOT NULL REFERENCES provider(key),
  area_id      bigint,
  params       jsonb NOT NULL DEFAULT '{}',
  dedup_key    text,
  priority     int  NOT NULL DEFAULT 100,
  status       text NOT NULL DEFAULT 'queued',  -- queued|running|done|failed|needs_approval|cancelled
  run_after    timestamptz NOT NULL DEFAULT now(),
  attempts     int  NOT NULL DEFAULT 0,
  max_attempts int  NOT NULL DEFAULT 5,
  locked_by    text,
  heartbeat_at timestamptz,
  requested_by text,                             -- 'schedule', 'ui:<user>', 'mcp:<token name>'
  created_at   timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz
);
CREATE UNIQUE INDEX job_dedup_ix ON job (dedup_key)
  WHERE status IN ('queued', 'running', 'needs_approval');
CREATE INDEX job_pick_ix ON job (priority, run_after) WHERE status = 'queued';

CREATE TABLE job_run (                -- one row for each attempt: the missing history
  id            bigserial PRIMARY KEY,
  job_id        bigint NOT NULL REFERENCES job(id) ON DELETE CASCADE,
  started_at    timestamptz NOT NULL DEFAULT now(),
  finished_at   timestamptz,
  outcome       text,                            -- ok|error|blocked|timeout
  requests_made int NOT NULL DEFAULT 0,
  rows_written  int NOT NULL DEFAULT 0,
  error         text,
  result        jsonb
);
```

### 14.3 Claim (sketch)

One statement claims a job and locks its provider. `SKIP LOCKED` stops a second worker from taking the same row.

```sql
WITH pick AS (
  SELECT j.id, p.key
  FROM job j
  JOIN provider p ON p.key = j.provider
  WHERE j.status = 'queued' AND j.run_after <= now()
    AND p.enabled AND p.running_job_id IS NULL
    AND p.next_start_at <= now()
    AND (p.cooldown_until IS NULL OR p.cooldown_until <= now())
    AND (p.daily_budget IS NULL OR p.requests_today < p.daily_budget)
  ORDER BY j.priority, j.run_after
  LIMIT 1
  FOR UPDATE OF j, p SKIP LOCKED
), mark AS (
  UPDATE provider SET running_job_id = pick.id FROM pick WHERE provider.key = pick.key
)
UPDATE job
SET status = 'running', locked_by = $1, heartbeat_at = now(), attempts = attempts + 1
FROM pick WHERE job.id = pick.id
RETURNING job.*;
```

This query filters by provider before the limit. That removes defect D13.

### 14.4 Worker behaviour

1. Schedule step: for each due `schedule` row, insert a job with a `dedup_key`. Use `ON CONFLICT DO NOTHING`. This removes chain multiplication (D4).
2. Claim step: run the claim query. Use `LISTEN job_new` to wake for a priority job. Also poll each 10 seconds.
3. Run step: call the adapter in the worker process. Do not hold a database connection during network calls.
4. Count step: add the request count to `provider.requests_today` and to `job_run.requests_made`.
5. Finish step: write `job_run`. Set `provider.running_job_id = NULL` and `next_start_at = now() + min_gap_seconds`.
6. Block step: set `cooldown_until` and add 1 to `consecutive_blocks`. At a limit, for example 3, set `enabled = false` and notify the owner.
7. Failure step: at `max_attempts`, set status `failed` and notify the owner.
8. Heartbeat step: update `heartbeat_at` each 30 seconds. A sweep queues jobs again when the heartbeat is older than 5 minutes.
9. Stop step: on SIGTERM, complete or release the current job before exit.

### 14.5 Map from current code to the new design

| Current | New |
|---|---|
| `scrape_queue` row used again for each recurrence | `schedule` row plus one `job` row and one `job_run` row for each run |
| `_lane_cooldown`, `_lane_blocks`, `ready_at` in memory | Columns of `provider` |
| `LANE` dictionary | `job.provider` |
| `HANDLERS` dictionary | Adapter registry in the worker package |
| `_scraper_post` HTTP call to the scraper | Removed. The adapter runs in the worker. |
| `sync_locations`, `ensure_singletons` | Reconcile function that writes `schedule` rows. It must also update changed rows. |
| `/scrape/photos/listing`, `/scrape/listing/detail`, `/listings/gallery` | Removed. The listing source must supply photos and facts with the listing. |
| `notify()` from a handler | Insert into `notifications` and send `pg_notify`. The API process listens and sends the push. |
| Stale sweep after 2 hours | Heartbeat sweep after 5 minutes |
| `queue_prune` | Keep. Prune `job` and `job_run` by age. |
| `needs_approval` for one kind | Generic flag on `schedule` or `provider` |
| `POST /scrape/enqueue` with free `params` | Typed request for each kind. The server sets `approved`, never the caller. |

The notification change is necessary. `notifications.manager` holds the WebSocket connections in the API process memory (`notifications.py:26-47`). A worker in a different container cannot use them.

### 14.6 Library option

Procrastinate is a Postgres task queue for Python. It may supply locks, queueing locks, periodic tasks and retries. Check the current version before a decision. A hand-written queue of about 300 lines is also sufficient for this load.

### 14.7 Order of work

1. Make the new tables. Do not copy rows from `scrape_queue`.
2. Write the worker loop with the claim query, heartbeat, budget and block steps. Add tests for them.
3. Move the low-risk adapters first: Overpass, RSS news, research watch, prune.
4. Add the listing adapter for the paid source.
5. Point the queue UI and the MCP tools at the new tables.
6. Remove the scheduler task from the API process.

The worker needs no Chromium, Xvfb or noVNC if each source is an API. The current scraper container has a 3 GB memory limit and 1 GB of shared memory (`docker-compose.yml:97-98`).

## 15. Code and ideas to use again

| Item | Source | Use in the rebuild |
|---|---|---|
| Lane per site, one job at a time, gap between jobs | `scheduler.py:587-603`, `744-755` | `provider` row with `min_gap_seconds` |
| Lane-wide cooldown with escalation | `scheduler.py:51-57` | Same logic, stored in the database |
| "Never retry a block immediately" rule | `scheduler.py:72-94` | Adapter base class |
| Result classes `photos`, `no_photo`, `blocked` | `scheduler.py:134-150` | A blocked item stays pending. Only a true "no data" result gets a skip mark. |
| "Attempted" marker for backfill | `scheduler.py:357-398` (`geo_checked`) | Each backfill must mark each attempt. This prevents a loop without an end. |
| Reconcile of wanted jobs and existing jobs, with a start stagger | `scheduler.py:235-299` | `schedule` reconcile for Salt Lake City areas |
| `_bbox_for(lat, lng, radius_mi)` | `scheduler.py:201-205` | Area boxes for Overpass and other APIs |
| Approval gate with a notification | `scheduler.py:618-628`, `routers/scrape.py:157-172` | Generic manual gate for costly or risky jobs |
| Retention prune that skips live recurring rows | `scheduler.py:529-542` | Maintenance task |
| Orphan sweep | `scheduler.py:734-743` | Heartbeat sweep |
| Absolute list date in place of a days counter | `scheduler.py:165-188` | Store dates, not relative counters |
| Event geocode candidate order | `scheduler.py:431-448` | Keep the order. Add a geocode cache table. |
| `_parse_dt` | `scheduler.py:417-428` | Event and listing date parse |
| Overpass query, mirror fallback, client User-Agent | `services/overpass.py` | POI adapter for restaurants, cafes, breweries, wineries and shops |
| Queue view: status counts, result summary, error log | `routers/scrape.py:25-38`, `web/app.js:754-830` | New queue page |
| Registry row shape: `schedule_seconds`, `enabled`, `last_run`, `last_status`, `last_count` | `011_scrapers.sql` | `schedule` and `provider` tables |
| Constant-time token compare, 404 for a wrong token | `routers/captcha_proxy.py:37-40` | Any capability URL in the new app |

## 16. Risks for the rebuild

| # | Risk | Mitigation |
|---|---|---|
| R1 | The old backend starts scraping again. The scheduler is on by default. All recurring rows are overdue since 2026-11-03. Without the scraper container, the backend still calls Overpass, recreation.gov, Google News, Census, Nominatim and possibly the Anthropic API. | Set `SCOUT_SCHEDULER_ENABLED=false` before a start of the old backend. Or delete the `scrape_queue` rows first. Do not start the old scraper container. |
| R2 | The new design keeps direct requests from the home IP address without a budget. | Give each provider a budget and an on/off switch. Use official APIs. |
| R3 | The UI depends on synchronous scrape calls for photos, facts and galleries. | Choose a listing source that returns photos and facts with each listing. |
| R4 | Queue rows and params are specific to Redfin and Boise. | Do not migrate `scrape_queue`. Create schedules from the new areas. |
| R5 | Enrichment state is in JSONB keys of `listings.details`: `facts`, `facts_state`, `photos`, `photos_miss`, `miss`, `pull_area`, `listing_url`. `photo_state` is a column. | Write a map for these keys in the data migration. |
| R6 | `listing_snapshots` gets one row for each listing on each pull (`routers/realestate.py:164-166`). It has 626,060 rows. | Write a snapshot only when price or status changes. |
| R7 | Handlers send notifications through in-process WebSocket state. | Use database notifications with `LISTEN` and `NOTIFY`. |
| R8 | No tests cover the queue. A rewrite can lose behaviour that is not written down. | Use sections 4 to 7 of this report as the specification. Write tests first. |
| R9 | In `n8n` mode, the schedule may be in n8n workflow rows in the database. The repository has no flow files. | Check the n8n tables before the n8n removal. See open question 2. |
| R10 | A paid listing API has a cost for each request. A job loop can exceed the 50 USD budget. | Count requests and cost for each provider. Stop at the cap. |
| R11 | The time zone default is `America/Boise` (`config.py`, `scraper/app/browser.py:84`). | Set the time zone for each area. Salt Lake City uses `America/Denver`. |
| R12 | The CAPTCHA token is in git history. | Do not use the token again. Remove the proxy. |
| R13 | MCP tools can add jobs. An AI client can add many jobs in a short time. | Apply dedup keys, typed params and the provider budget to MCP requests. |

## 17. Open questions

1. Was `SCOUT_AUTH_REQUIRED` true in production?
2. Was `SCOUT_ORCHESTRATOR` set to `python` or `n8n` in production? Do n8n workflows add jobs or call `/scrapers/run-due`?
3. What rows are in `scrape_queue` now? The query `SELECT kind, status, count(*) FROM scrape_queue GROUP BY 1, 2` can show if defect D4 occurred.
4. How many rows are in `campground_watches`?
5. Are campgrounds in the new scope? The target scope does not list them.
6. Which paid listing source will the rebuild use? The answer decides if enrichment jobs are necessary.
7. Was an Anthropic API key set for the news scan? The answer changes the monthly cost.
8. Does a source in the new scope need a browser? If not, the worker needs no Chromium.
