# Code analysis: dashboard, route optimizer, activity stream, notifications

- Date: 2026-11-14
- Repository: `/Users/jason/Downloads/Code/scout-guide`
- Part: Dashboard endpoints, route optimizer, activity, notifications
- Scope: analysis only. This report changes no source code.

## 1. Summary

1. `routers/meta.py` is a mixed file. It holds 17 endpoints. Only two of them are dashboard endpoints.
2. The route optimizer is the best code in this part. It is pure Python, it has tests, and it accepts any point type.
3. The WebSocket `/ws/activity` has no authentication. It sends the CAPTCHA browser URL to each connected client. That URL is a credential.
4. ntfy has no subscriber. The Android app replaced it with the WebSocket. The rebuild can remove the ntfy container.
5. `GET /listings/gallery` starts a scraper page load on Redfin or Zillow for each tap. The load has no pacing. It leaves from the home IP address.
6. The trend charts count only the listings that are active today. The "active" and "new" series are not a true history.
7. All queries assume Redfin data and Boise. Six queries filter on `source_site='redfin'`. Three queries parse the city from the address text.
8. The dashboard has no area filter and no map bounds filter. It does not follow the map.
9. The current push design uses an Android foreground service. That design does not work on an iPhone.

## 2. Files in this part

| File | Lines | Content |
|---|---|---|
| `scout/backend/app/routers/meta.py` | 676 | 17 endpoints: settings, geocoding, detail views, dashboard, weather, context, rankers |
| `scout/backend/app/optimization.py` | 167 | Pure-Python stop selection and stop order |
| `scout/backend/app/routers/routing.py` | 130 | `POST /route/most-houses` |
| `scout/backend/app/itinerary_store.py` | 54 | Postgres storage for itineraries and relay progress |
| `scout/backend/app/routers/activity.py` | 168 | WebSocket, leg-relay, notification endpoints, debug endpoints |
| `scout/backend/app/notifications.py` | 93 | Connection manager, `notify()`, `recent()` |
| `scout/backend/app/services/ntfy.py` | 33 | HTTP POST to the ntfy container |
| `scout/backend/tests/test_optimization.py` | 73 | Six tests for the optimizer |

## 3. Components, quality and verdicts

| # | Component | Location | Purpose | Quality | Verdict |
|---|---|---|---|---|---|
| 1 | Dashboard summary | `meta.py:226-267` | Counts, recent listings, next events, camp-near-event ideas, listings by city | fair | rewrite |
| 2 | Dashboard trends | `meta.py:270-318` | Daily series: new, active, average days on market, removed | poor | rewrite |
| 3 | Settings and feature flags | `meta.py:20-49`, `meta.py:342-375` | JSONB key-value store for the home location and feature switches | fair | refactor |
| 4 | Address autocomplete | `meta.py:52-79` | Proxy to Photon for place search | fair | refactor |
| 5 | Detail endpoints | `meta.py:94-117`, `meta.py:172-221` | One record with related rows for a listing, a campground or an event | fair | rewrite |
| 6 | Listing gallery | `meta.py:120-169` | Fetch listing photos through the scraper on demand | poor | drop |
| 7 | Point context proxies | `meta.py:321-339`, `meta.py:378-395` | Weather, flood zone, parks, Walk Score, schools, census, assessor | fair | refactor |
| 8 | Invest ranker | `meta.py:398-496` | Explainable flip and value score for active listings | fair | refactor |
| 9 | Explore planner | `meta.py:499-573` | Campgrounds, off-road routes, parks, events and weather in a radius | fair | rewrite |
| 10 | Neighborhood scoring | `meta.py:576-676` | Explainable area score from amenities, new builds, supply, census, Walk Score | fair | rewrite |
| 11 | Route optimizer | `optimization.py` | Select stops in a corridor and put them in order | good | keep |
| 12 | Optimizer tests | `tests/test_optimization.py` | Six unit tests | fair | refactor |
| 13 | Route endpoint | `routing.py` | PostGIS corridor query, scoring, response model, storage | fair | refactor |
| 14 | Itinerary store | `itinerary_store.py` | Save and read an itinerary, mark a stop as complete | fair | refactor |
| 15 | WebSocket activity stream | `activity.py:32-41`, `notifications.py:25-47` | Live broadcast to connected apps | poor | rewrite |
| 16 | Leg-relay | `activity.py:44-124` | Advance to the next stop on arrival, for Android Auto | fair | drop |
| 17 | Notification hub | `notifications.py:50-93`, `activity.py:127-130`, `activity.py:158-168` | Store an alert, broadcast it, send it to ntfy | fair | rewrite |
| 18 | ntfy client | `services/ntfy.py` | POST a message to an ntfy topic | poor | drop |
| 19 | Push debug endpoints | `activity.py:133-155` | Temporary diagnostics for the Android push service | poor | drop |

Reasons for the verdicts are in sections 4 and 9.

## 4. How each component works

### 4.1 Dashboard summary (`GET /dashboard/summary`)

- Permission: `dashboard:view`.
- The endpoint runs five queries on one connection.
- Output field `counts`: total listings, campgrounds, events, listings with `last_seen` in the last 24 hours, campsite openings in 7 days.
- Output field `recent_listings`: six Redfin rows, newest `last_seen` first.
- Output field `upcoming_events`: the next six events, with latitude and longitude.
- Output field `suggestions_camp_near_event`: for the next five events, the nearest campground in 40 km. The query uses `JOIN LATERAL` and the PostGIS `<->` operator.
- Output field `listings_by_area`: the top eight cities by listing count. The city comes from `split_part(address, ',', 2)`.
- The SPA caches the response for 120 seconds (`web/app.js:537`).
- The MCP server has a different `dashboard_summary` tool with its own queries (`mcp_server.py:28`). The two do not share code.

### 4.2 Dashboard trends (`GET /dashboard/trends`)

- Permission: `dashboard:view`.
- Parameters: `metric` is one of `new`, `active`, `avg_dom`, `removed`. `days` is 7 to 365.
- The endpoint puts each value in a local calendar day. The time zone comes from `settings.local_tz` (default `America/Boise`).
- `removed` counts listings by the date in `details.removed_at`.
- The other three metrics use a list date for each listing. The list date is `facts.list_date`, or `first_seen` minus `facts.days_on_redfin`.
- The docstring records a lesson: days-on-market is a fixed snapshot. A formula of "today minus days-on-market" moves each listing one day later each day.
- The query reads only listings that are active now. Section 7.2 explains the effect.
- The SPA draws the series as an SVG line chart and caches it for 300 seconds (`web/app.js:630`).

### 4.3 Other endpoints in `meta.py`

| Endpoint | Permission | Behavior |
|---|---|---|
| `GET /settings` | none | Returns all rows of `app_settings` |
| `PUT /settings` | `settings:edit` | Upserts one key |
| `GET /geocode/suggest` | none | Calls Photon and returns label, latitude, longitude, city, state |
| `GET /listings/detail` | one of six view permissions | One listing with the last 12 price snapshots |
| `GET /listings/gallery` | one of six view permissions | Returns cached photos, or calls the scraper to load the listing page |
| `GET /campgrounds/detail` | one of five view permissions | One campground, its watches, and a count of available site-nights |
| `GET /events/detail` | one of four view permissions | One event with a derived type |
| `GET /weather` | none | Open-Meteo forecast for a point |
| `GET /context` | one of six view permissions | Flood zone, parks, Walk Score, schools for a point |
| `GET /features`, `PUT /features` | none, `settings:edit` | Feature switches merged with defaults |
| `GET /demographics` | one of four view permissions | Census data for a point |
| `GET /assessor` | one of three view permissions | Parcel record for a point. Coverage is Meridian and Ada County, Idaho |
| `GET /invest` | `invest:view` | Score from price per square foot, price cuts, days on market, assessed value |
| `GET /explore` | `explore:view` | Five sections fetched in parallel. Each section has a 12-second timeout |
| `GET /neighborhoods` | `neighborhoods:view` | One score for each city with eight or more active listings |

Notes:

- The invest and neighborhood endpoints return a `signals` list. The list explains each score in plain text.
- The neighborhood score adjusts its weights when a keyed source is absent (`meta.py:643-649`).
- The explore endpoint isolates each section. One failed source does not fail the page (`meta.py:560-568`).

### 4.4 Route optimizer (`optimization.py`)

- The module has no database access and no network access.
- Input: an origin, a destination and a list of `Candidate` objects. A candidate has an id, a position, a score and free metadata.
- Step 1: the optimizer projects each candidate on the origin-to-destination line. It keeps candidates inside `corridor_m`.
- Step 2: if there are more candidates than `max_stops`, it ranks them by `offset / score`. The lowest values win.
- Step 2 option: with `randomness` above 0, it samples from a wider top band.
- Step 3: it sorts the selected stops by their position along the line. This gives forward progress.
- Output: ordered stops, the detour for each stop, the total added distance, and the full corridor pool.
- Distances use a flat local projection. This is accurate enough for one city.
- The module does not use road distances. The SPA reads road geometry from the public OSRM server (`web/app.js:1275`).

### 4.5 Route endpoint and itinerary store

- `POST /route/most-houses` needs `route:view`.
- The endpoint queries listings with `ST_DWithin` against the origin-to-destination line. The query distance is 1.5 times the corridor.
- Filters: minimum beds, open house only, maximum price.
- Score: 1.0 base, plus 1.5 for an open house, plus 0.25 for each bed above two (maximum 1.0).
- The response holds the selected stops and a maximum of 80 other candidates. The UI lets the user add or remove stops.
- The endpoint stores each itinerary as one JSONB document in `itineraries`. The id is 12 hexadecimal characters.
- `itinerary_store.mark_arrived` adds a stop id to `completed_ids` in one SQL statement. A second call with the same id changes nothing.

### 4.6 WebSocket activity stream

- `WS /ws/activity` accepts each connection and adds it to an in-memory set.
- The server sends a `hello` message. After that it only reads and ignores client text.
- `ConnectionManager.broadcast` sends one JSON payload to each socket in sequence. It removes sockets that fail.
- Two message types exist: `alert` (from `notify()`) and `advance` (from the leg-relay).
- The SPA does not open this socket. Only the Android `PushService` opens it (`PushService.kt:238`).
- The hub lives in one process. The backend runs one uvicorn worker (`backend/Dockerfile:10`), so this works today.

### 4.7 Leg-relay

- `POST /relay/arrived` marks a stop as complete and returns an `AdvanceEvent` with the next stop.
- The endpoint broadcasts the event on the WebSocket and pushes it to the ntfy topic `scout-advance`.
- `POST /notify/test-advance` sends a synthetic event for an Android Auto test.
- The Android `LegRelayService` watches GPS and calls `/relay/arrived` inside 120 m of a stop.
- The SPA does not call the `ScoutNative.startRelay` bridge. I found no code that starts the relay.

### 4.8 Notification path

The path for one alert:

1. A caller invokes `notify(category, title, message, data=...)`.
2. `notify()` inserts a row in `notifications` and reads the id and timestamp.
3. `notify()` broadcasts the payload on the WebSocket.
4. `notify()` posts the title and message to ntfy topic `scout-alerts`. The `data` dict goes in the `X-Scout-Data` header.
5. The Android `PushService` raises a system notification for each `alert` message.
6. After a reconnect, the app calls `GET /notifications?since_id=N` to read missed alerts.

Callers of `notify()`:

| Caller | Category | Trigger |
|---|---|---|
| `scheduler.py:623` | `captcha_approval` | A CAPTCHA scrape job needs approval |
| `routers/realestate.py:107` | `listing` | An ingest found new listings |
| `services/realestate.py:339` | `listing` | A RapidAPI pull found new listings |
| `services/recreation.py:216` | `campground` | A campsite became available |
| `services/research.py:167` | `research` | A research watch detected a change |
| `routers/activity.py:122` | `system` | Test advance |
| `routers/activity.py:168` (`POST /notify`) | caller sets it | The scraper CAPTCHA relay and the SPA test button |

The path has no target user, no read state and no mute setting. Each alert goes to each connected socket.

## 5. What depends on ntfy

| Item | Location | Use |
|---|---|---|
| ntfy container | `scout/docker-compose.yml:157-168` | Image `binwiederhier/ntfy:latest`, host port 8080, no access control configured |
| Backend settings | `config.py:15-17` | Base URL and two topic names |
| ntfy client | `services/ntfy.py` | The only code that posts to ntfy from the backend |
| Leg-relay push | `routers/activity.py:86-96` | Topic `scout-advance` |
| All alerts | `notifications.py:68-70` | Topic `scout-alerts`, enabled by default |
| MCP tool `send_notification` | `mcp_server.py:125-130` | Posts to ntfy only. It does not call `notify()` |
| Scraper CAPTCHA relay | `scraper/app/relay.py:49-54` | Direct post to topic `scout-captcha` |
| Health endpoint | `main.py:116` | Returns the advance topic name |
| Unused imports | `services/realestate.py:27`, `routers/realestate.py:22`, `services/recreation.py:23` | The modules import ntfy but call `notify()` |
| Android documentation | `scout/android/README.md:27` | Tells the reader to subscribe the ntfy app for a test |

Findings:

- No client subscribes to ntfy. `PushService.kt:32` says that the service replaces the ntfy app.
- The backend comments call ntfy an "optional secondary" (`notifications.py:7`).
- A message from the MCP `send_notification` tool reaches no person, because it goes only to ntfy.
- ntfy pushes with a non-ASCII title probably fail each time. See defect C7.
- The rebuild can remove the container. It must also remove or replace the eight call sites above.

## 6. Parts that serve a map-centric app

| Part | Use on a map | Fit |
|---|---|---|
| Route optimizer | Ordered stops between two points. It accepts any place type, not only listings | strong |
| Corridor query (`routing.py:30-37`) | "What is along this drive" for listings, coffee shops, breweries | strong |
| Selected stops plus optional candidates (`routing.py:106-118`) | Tap a marker to add or remove a stop | strong |
| Nearest-neighbor query (`meta.py:248-256`) | "Places near this open house", "breweries near this event" | strong |
| Radius queries (`meta.py:512-546`) | "All things in N miles of the map center" | strong |
| Neighborhood scores with centroids | Colored areas or score markers on the map | strong idea, wrong unit for Salt Lake City |
| Detail endpoints | Popup or side panel for one marker | medium. The rebuild needs one generic place endpoint |
| Address autocomplete | Search box that moves the map | strong |
| Point context (flood, parks, schools, census) | Facts for a tapped point or listing | medium. Results must go in the database |
| Weather | Small panel for the map center | medium |
| Notification `data.link` deep links | Open the map at a listing or an area from a push | medium |
| Dashboard summary and trends | No bounds, no area parameter. They ignore the map | weak |
| Invest ranker | A list. It has no spatial input | weak |
| Settings, features, push debug, ntfy | No map use | none |

For a map-centric rebuild, summary and trend queries need an area id or a bounding box as input.

## 7. Defects

Severity scale: critical, high, medium, low.

### 7.1 Security

| ID | Severity | Location | Defect |
|---|---|---|---|
| S1 | critical | `routers/activity.py:32-41` | `/ws/activity` has no authentication. The auth gate in `main.py:74` is HTTP middleware, and Starlette does not run HTTP middleware for WebSocket connections. The Cloudflare Tunnel makes the backend public. Each client that connects receives all alerts and all advance events. |
| S2 | high | `notifications.py:54-70`, `scraper/app/relay.py:41-44` | CAPTCHA alerts carry `data.novnc_url`. `captcha_proxy.py:8-11` says that this path is the credential for the live scraper browser. The notification path stores it in a table, broadcasts it on the open socket (S1), and sends it to ntfy in a header. |
| S3 | high | `routers/meta.py:27-37` | `GET /settings` has no permission dependency. It returns each `app_settings` row. The SPA stores the home location under key `home` (`web/app.js:465`). With the auth gate off, the response is public. |
| S4 | medium | `routers/activity.py:127-130` | `GET /notifications` has no permission dependency. It returns the stored `data`, which includes CAPTCHA URLs. `limit` has no upper bound. A negative `limit` causes a SQL error. |
| S5 | medium | `scout/docker-compose.yml:157-166` | ntfy listens on host port 8080 with no access control. Each device on the LAN or tailnet can read and write the topics. (Related file, not in this part.) |
| S6 | low | `routers/activity.py:143-155` | `/push-debug` has no permission dependency. It prints caller text to the log and holds it in memory. The code comment calls it temporary. |
| S7 | low | `routers/meta.py:54-66` | `GET /geocode/suggest` has no permission dependency and no bound on `limit`. With the gate off, it is an open proxy to Photon from the home IP address. Line 66 returns the exception text to the caller. |
| S8 | low | `routers/meta.py:321-322` | `GET /weather` has no permission dependency. `days` has no bound. |
| S9 | low | `routers/meta.py:360-370` | `PUT /features` accepts any key in the body and stores it. |
| S10 | low | `routers/meta.py:121-125` | The photo filter is a substring test on the URL. A URL on a different host can pass if its query string contains the CDN text. |
| S11 | low | `web/app.js:484`, `web/app.js:5` | The SPA puts `data.link` in an inline `onclick` string. `esc()` does not escape a single quote. A crafted link can run script. Only a caller with `queue:run` or `settings:edit` can post a notification. (Related file, not in this part.) |
| S12 | low | `scout/docker-compose.yml:52`, `:93` | The compose file holds a default value for the CAPTCHA token in the repository. (Related file. The value is not repeated here.) |

Note on S3, S4, S6, S7, S8: I did not read the `.env` file, so I do not know if `SCOUT_AUTH_REQUIRED` is on in production. With the gate on, these endpoints still accept any signed-in user or any API token. S1 does not depend on the gate.

### 7.2 Correctness

| ID | Severity | Location | Defect |
|---|---|---|---|
| C1 | high | `routers/meta.py:144-161` | `GET /listings/gallery` calls the scraper directly. It does not use the scheduler `redfin` lane, its pacing or its block backoff. `scheduler.py:600` says that gallery fetches must share that pacing. A failed fetch stores no marker, so each later tap fetches the page again. Line 161 hides all errors, so a block is not visible. |
| C2 | medium | `routers/meta.py:299-317` | The `new`, `active` and `avg_dom` series read only listings that are active today. A listing that was active 30 days ago and then sold is not in the count for that day. The `active` series can never decrease. The `new` series is too low for older days. |
| C3 | medium | `routers/meta.py:306` | The trend query needs `facts.days_on_redfin`. Listings without detail data are not counted. |
| C4 | medium | `routers/meta.py:235`, `web/app.js:541` | The UI label is "new listings (24h)". The query counts rows with `last_seen` in 24 hours. That is "seen", not "new". `recent_listings` has the same problem (`meta.py:241`). |
| C5 | medium | `routers/routing.py:30-54` | The route query has no status filter. Off-market and sold listings can become stops. |
| C6 | medium | `routers/routing.py:54` | `LIMIT 2000` has no `ORDER BY`. In a dense corridor the optimizer receives an arbitrary subset. |
| C7 | medium | `services/ntfy.py:20-33`, `routers/activity.py:88` | The title goes in an HTTP header. httpx encodes header values as ASCII. The titles "Scout — next stop" and "Scout — CAPTCHA" contain a non-ASCII dash. The push probably fails each time, and line 31 hides the error. I did not run this check. |
| C8 | medium | `models.py:37-38`, `routers/routing.py:80-84`, `optimization.py:124-131` | `max_stops` and `corridor_m` have no bounds. A negative `max_stops` with `randomness` above 0 raises `ValueError` (HTTP 500). With `randomness` 0 it silently removes one candidate. I checked both with a local probe. |
| C9 | medium | `routers/meta.py:418`, `:597` | `/invest` and `/neighborhoods` compare `status` without normalization. The trend query normalizes case and spaces (`meta.py:305`). `scheduler.py:493` says that sources use different casing. Sold listings can enter these two results. |
| C10 | medium | `mcp_server.py:125-130` | The MCP `send_notification` tool bypasses `notify()`. The alert is not stored and not broadcast. (Related file.) |
| C11 | low | `optimization.py:74-86`, `:136` | Candidates behind the origin or past the destination all receive position 0 or 1. Their order among each other is the input order. A probe gave the order "far, near" behind the origin. |
| C12 | low | `optimization.py:136` | The order uses only the position along the line. Stops on opposite sides of the line alternate. A probe with four stops added 10.1 km to a 30.3 km direct line. |
| C13 | low | `routers/routing.py:42-43` | `open_house_only` tests `is_open_house` only. It does not test the `open_house_at` date. A past open house may still match. |
| C14 | low | `routers/routing.py:109-118` | The 80 optional candidates are the first 80 in database order. They are not the nearest or the best. |
| C15 | low | `itinerary_store.py:43-54`, `routers/activity.py:80` | `mark_arrived` accepts any `stop_id`. It does not check that the stop belongs to the itinerary. |
| C16 | low | `routers/activity.py:37-41` | The WebSocket handler has no `finally` block. An error other than a disconnect leaves the socket in the set until the next broadcast. |
| C17 | low | `routers/meta.py:415` | `/invest` casts `days_on_redfin` to integer with no numeric test. A non-numeric value can fail the full request. |
| C18 | low | `notifications.py:10` | The docstring lists four categories. The code also sends `captcha_approval` and `research`. |
| C19 | low | `tests/test_optimization.py:54-61` | The randomness test has four corridor candidates and `max_stops=9`. The sampling branch does not run. I checked this with a probe. |
| C20 | low | Android `BackendClient.kt:28`, `:40`, `PushService.kt:353` | The native Android calls send no token. With the auth gate on, `/relay/arrived`, `/route/most-houses` and the catch-up call fail. (Related files.) |

### 7.3 Performance

| ID | Severity | Location | Defect |
|---|---|---|---|
| P1 | medium | `routers/meta.py:433-439` | `/invest` runs a window function on all of `listing_snapshots` for each request. The table has 626,060 rows and 99 MB. Estimate: 0.5 to 3 seconds for each call. |
| P2 | medium | `routers/meta.py:614` | `/neighborhoods` waits for one Overpass call for each area, two at a time, with no total timeout. The cache is in memory and is empty after each restart. Estimate for 20 areas with slow hosts: some minutes in the worst case. |
| P3 | low | `routers/meta.py:307-317` | The trend endpoint loops in Python: days times listings. Estimate for 365 days and 13,000 rows: 0.3 to 1.5 seconds. The loop blocks the event loop. |
| P4 | low | `routers/meta.py:513-519` | `/explore` reads all of `availability_snapshots` with `DISTINCT ON` for each request. |
| P5 | low | `notifications.py:36-44` | The broadcast sends to sockets in sequence. One slow client delays all others. |
| P6 | low | `routers/activity.py:86`, `notifications.py:69` | The caller waits for the ntfy POST. The timeout is 5 seconds (`ntfy.py:28`). If ntfy does not answer, each alert delays its caller. |
| P7 | low | `itineraries`, `notifications` tables | No code removes old rows. |

### 7.4 Dead code

| Location | Item |
|---|---|
| `routers/meta.py:84-91` | `_campground_source_url` has no caller. `routers/campgrounds.py` has the replacement. |
| `optimization.py:158-167` | `next_leg` has callers only in the tests. `routers/activity.py:49-53` repeats the same loop. |
| `routers/routing.py:16` | Import of `LatLng` is not used. |
| `routers/meta.py:147` | Second import of `settings`. Line 13 already imports it. |
| `routers/meta.py:378-395` | `/demographics` and `/assessor` have no caller in the SPA. |
| `routers/activity.py:107-124` | `/notify/test-advance` has no caller in the SPA. |
| `routers/activity.py:133-155` | `/push-debug` is temporary diagnostic code. |
| `routers/activity.py:44-97` | The leg-relay has no start point in the SPA. |
| `services/ntfy.py` | No subscriber reads the topics. |
| `services/realestate.py:27`, `routers/realestate.py:22`, `services/recreation.py:23` | Unused ntfy imports. (Related files.) |

### 7.5 Boise and Redfin assumptions

| Location | Assumption |
|---|---|
| `routers/meta.py:240`, `:259`, `:293`, `:304`, `:418`, `:597` | `source_site='redfin'` |
| `routers/meta.py:300-306`, `:415` | Field names `days_on_redfin` and `facts.list_date` |
| `routers/meta.py:258`, `:412`, `:586` | City from `split_part(address, ',', 2)` |
| `routers/meta.py:501` | Default center is Boise (43.61, -116.20) |
| `routers/meta.py:579` | Docstring names "Treasure-Valley areas" |
| `routers/meta.py:387-395` | Assessor coverage is Meridian and Ada County |
| `routers/activity.py:102-103` | Test defaults are Boise coordinates |
| `config.py:46` | `local_tz` default is `America/Boise`. Salt Lake City uses the same Mountain Time offset |

## 8. Outbound network requests

The backend runs on the home server. Each backend request to the internet leaves from the home IP address. All volumes are estimates for two users.

### 8.1 Requests made in the files of this part

| Target | Location | Purpose | Leaves from home IP | Volume (estimate) |
|---|---|---|---|---|
| `photon.komoot.io/api/` | `meta.py:61` | Address autocomplete | yes | 3 to 10 requests for each address search. The SPA waits 280 ms after the last key |
| `scraper:9100/fetch_extract` | `meta.py:150` | Listing gallery | The call is internal. The scraper then loads one Redfin or Zillow page from the home IP | 1 full page load for each uncached listing tap. 10 to 100 in one session |
| `ntfy:80/<topic>` | `ntfy.py:29` | Push | no. Internal Docker network | 1 for each alert and each relay arrival. Fewer than 50 each day |

### 8.2 Requests made through services that `meta.py` calls

| Target | Endpoint that starts it | Key | Cache | Volume (estimate) |
|---|---|---|---|---|
| `api.open-meteo.com` | `/weather`, `/explore` | none | 1 hour, memory | 1 to 24 each day for each location |
| `hazards.fema.gov` (flood zones) | `/context` | none | 1 day, memory | 1 for each uncached listing detail view |
| `overpass-api.de`, `overpass.kumi.systems` | `/context`, `/explore`, `/neighborhoods` | none | 1 day or 1 week, memory | 1 for each listing detail view. 20 for a first neighborhood load after a restart |
| `api.walkscore.com` | `/context`, `/neighborhoods` | yes | 1 day, memory | 0 without a key. 1 for each point with a key |
| `gs-api.greatschools.org` | `/context` | yes | 1 day, memory | 0 without a key |
| `geo.fcc.gov` | `/demographics`, `/neighborhoods` | none | 1 week, memory | 1 for each point |
| `api.census.gov` | `/demographics`, `/neighborhoods` | yes | 1 week, memory | 1 for each point with a key |
| `gis.meridiancity.org`, `services3.arcgis.com` | `/assessor` | token for Ada County | 1 day, memory | Near 0. No SPA caller |
| `apps.fs.usda.gov` (USFS MVUM) | `/explore` | none | 1 day, memory | 2 for each explore point |

All these requests leave from the home IP address. All memory caches are empty after a restart.

### 8.3 Related client requests (not in this part)

- The SPA calls `router.project-osrm.org` for road geometry (`web/app.js:1275`). The request leaves from the user's device.
- The SPA loads listing photos directly from Redfin and Zillow CDN hosts. At home, these loads use the home IP address.

### 8.4 Risk to the home IP address

- High: the gallery page loads (C1). They are scraper traffic with no pacing.
- Medium: public Overpass servers limit requests for each IP address. A cold neighborhood load sends 20 requests.
- Low: Photon, Open-Meteo and the government services. The volume is small and the services are public APIs.

## 9. Reasons for the verdicts

1. Dashboard summary and trends: rewrite. The code is small. The new queries need an area or bounds input, all place types, and true history from snapshots.
2. Settings and feature flags: refactor. Keep the key-value table. Add a permission to the read. Move the home location to a user profile.
3. Address autocomplete: refactor. Keep the Photon proxy. Add a permission, a limit bound and a small cache.
4. Detail endpoints: rewrite as one generic place endpoint. The target has many place types.
5. Listing gallery: drop. Photos must come from the listing data source. A UI tap must not start a scrape.
6. Point context: refactor. Store results in database tables. Drop the Idaho assessor adapter.
7. Invest ranker: refactor if the owner still wants it. Keep the signal list. Compute price cuts in an indexed or stored form.
8. Explore planner: rewrite. The target needs restaurants, coffee shops, wineries, breweries, shops and events. The current code serves campgrounds and off-road routes.
9. Neighborhood scoring: rewrite. Keep the explainable score. Use area polygons or a grid. Count amenities from the central places table, not from live Overpass calls.
10. Route optimizer: keep. Add a nearest-neighbor or 2-opt pass later for the zig-zag case.
11. Optimizer tests: refactor. Add tests for the sampling branch, bad input and endpoint clusters.
12. Route endpoint: refactor. Add a status filter, input bounds and an ordered query. Accept all place types.
13. Itinerary store: refactor. Use rows for stops, so the data explorer and the MCP server can read them.
14. WebSocket stream: rewrite. Add authentication. Decide if the new clients need a socket at all.
15. Leg-relay: drop for the new base. It has no start point in the UI and it is Android only.
16. Notification hub: rewrite. Keep the stored inbox and the `since_id` contract. Add a push channel that works on an iPhone.
17. ntfy client and push debug endpoints: drop.

## 10. Code and ideas to use again

1. `optimization.py`, complete, with its tests. It has no dependencies.
2. The PostGIS corridor query: `ST_DWithin` against `ST_MakeLine` (`routing.py:30-37`).
3. The nearest-neighbor query with `JOIN LATERAL` and `<->` (`meta.py:248-256`).
4. The radius query with distance in miles (`meta.py:520-528`, `meta.py:536-542`).
5. The response shape "selected stops plus optional candidates" (`routing.py:106-118`).
6. The explainable score pattern: weights, capped signals and a `signals` text list (`meta.py:456-494`, `meta.py:643-662`).
7. The weight adjustment when a signal is absent (`meta.py:643-649`).
8. The local-day trend buckets and the list-date lesson (`meta.py:273-288`).
9. The isolated parallel sections with a timeout for each one (`meta.py:560-568`).
10. The rule "an external source failure returns null, not an error" (`meta.py:321-339`).
11. The `notifications` table and the `since_id` catch-up call (`notifications.py:74-93`).
12. The `data.link` deep link in each alert, for example `tab=listings&q=...` or `modal=campground:ID`.
13. The feature flag merge with defaults (`meta.py:343-357`).
14. The Photon label builder (`meta.py:68-78`).
15. The repeat-safe arrival update with `array_agg(DISTINCT ...)` (`itinerary_store.py:45-52`).

## 11. Risks for the rebuild

1. Push on an iPhone. The current push uses an Android foreground service with an open WebSocket. iOS does not permit that design. The rebuild needs APNs or Web Push. This choice affects the iPhone app design.
2. ntfy removal. Eight call sites post to ntfy. If the container goes away and the calls stay, each alert can wait for a 5-second timeout.
3. Credential in alerts. If the CAPTCHA relay stays, the alert must not carry the browser URL to all clients.
4. Trend history. A true "active" series needs `listing_snapshots` or a daily aggregate table. The current fields are Redfin fields. A paid listing source has different fields and status words.
5. Empty results for Salt Lake City. All 13,132 listings are in the Boise area. Summary, invest and neighborhood results stay empty until Salt Lake City data arrives. The thresholds `count >= 8` (`meta.py:599`) and `n >= 4` (`meta.py:446`) hide small areas.
6. Area unit. City-level areas are too coarse for Salt Lake City. The rebuild needs neighborhood polygons, ZIP codes or a grid. The address parse also fails for a different address format.
7. Mixed areas. The dashboard has no area filter. Boise and Salt Lake City data will mix in one result.
8. In-process hub. The broadcast works only with one worker process. A second worker or a second container does not receive it.
9. JSONB itinerary documents. They bind the table to one Pydantic model. The data explorer shows them as opaque JSON. The 15 current rows are safe to discard.
10. MCP parity. The MCP server exposes none of the route, trend, invest or neighborhood logic. Claude and Gemini cannot use it. The rebuild needs one service layer for REST and MCP.
11. Memory caches. Context results are lost at each restart and are not visible in the database. A database-centric design must store them.
12. Road routing. The SPA uses the public OSRM demo server. That server has no service guarantee. The rebuild must select a routing provider.
13. Permission names. Each endpoint names page permissions such as `dashboard:view`. A new UI with different pages changes that catalog.
14. Idaho adapters. The assessor adapter covers only Meridian and Ada County. Salt Lake County needs a different parcel source. I did not check for one.
15. Gallery pattern. If the on-demand scrape moves to the new build, the home IP address has the same risk again.

## 12. Open questions

1. Is `SCOUT_AUTH_REQUIRED` on in production? The answer sets the real severity of S3, S4, S6, S7 and S8.
2. Does the owner want the GPS leg-relay and Android Auto alerts in the new base? An ordered stop list with a link to a maps app is simpler.
3. Which push channel must the two phones use: APNs through a native app, Web Push through a PWA, or email?
4. Which events must cause a push? Examples: a new listing that matches a saved search, a price cut, an open house, an event reminder.
5. Do campgrounds and off-road routes stay in scope? The target list does not name them. The database holds 3,652 campground rows.
6. Does the Boise data stay as history, or does the rebuild archive it?
7. What is a "neighborhood" for Salt Lake City: a city, a ZIP code, a named polygon or a grid cell?
8. Does the owner still want the flip and value ranker? The stated goal is a home to live in.
9. Must a route hold mixed stop types, for example a coffee shop, three open houses and a brewery?

## 13. Checks that I ran

- I read each of the eight files fully.
- I read the callers: `main.py`, `models.py`, `config.py`, `permissions.py`, `mcp_server.py`, `scheduler.py`, the SPA `app.js`, the scraper relay, the compose file and the Android sources.
- I ran the six optimizer tests with a small local runner. All six passed. pytest is not installed on this machine.
- I ran six probes against `build_itinerary`. Results are in C8, C11, C12 and C19.
- I did not run the backend, the database queries or an httpx call. C7 comes from the known httpx header behavior, not from a test.
- I did not read `.env` files or `CREDENTIALS.local.txt`. I did not use SSH. I did not start or stop containers.
