# Web app logic (`app.js`): code analysis

- Date: 2026-11-14
- Part: Web app logic
- File: `scout/backend/app/web/app.js` (2,490 lines, 154,328 bytes)
- UI build in `version.json`: `2026.09.10.1`
- Method: I read the full file. I checked related facts in `index.html`, the backend routers, the scraper and the Android shell. I did not run the app.
- Each estimate has the label "(estimate)".

## 1. Summary

- One file holds all UI logic for 17 static tabs and for dynamic "page" tabs.
- The file uses no framework, no modules, no build step and no tests.
- Leaflet 1.9.4 is the only library. `index.html` loads it from unpkg.
- The map is one tab of 17. It is not the primary view.
- The map shows three data types: listings, campgrounds and events. It also shows a price heat layer.
- The map has no layer for restaurants, coffee shops, wineries, breweries, shopping or entertainment.
- The file has no raw data explorer for database tables.
- Overall quality: **fair**. The code is readable and has useful comments. The structure does not scale.
- Overall verdict: **rewrite the UI**. Use the ideas again. Use small pieces of code again.
- Three behaviors conflict with the home IP constraint. Section 9 lists them.
- The "drive with me" feature has the name **Window Shop** in the code (lines 1587-1696).

## 2. File facts

| Metric | Value |
|---|---|
| Lines | 2,490 |
| Top-level functions | 161 |
| `innerHTML =` assignments | 137 |
| Inline `onclick=` and `onchange=` in templates | 30 |
| `alert()` calls | 40 |
| `confirm()` calls | 11 |
| `prompt()` calls | 6 |
| Empty `catch {}` blocks | 20 |
| `window._*` global variables | 11 uses |
| Timers with `setInterval` | 5 |
| Distinct API path prefixes | about 65 |
| Git commits that changed the file | 16 (2026-06-18 to 2026-09-10) |
| Tests for the web UI | none |

Structure facts:

- The script runs in strict mode in the global scope (line 1).
- The file exports 19 functions on `window.Scout` for inline handlers (line 1698).
- Section comments divide the file. Three comment styles show three build phases (lines 27, 1732, 1842).
- `listingTake()` is in the mail section (lines 2035-2044). It belongs to the listing modal.

## 3. Feature inventory by tab

`index.html` defines 17 tab buttons (lines 38-54). `activateTab()` selects the loader for each tab (lines 389-413).

### 3.1 Dashboard (lines 535-639)

- Five count cards: listings, campgrounds, events, new listings in 24 hours, campsite openings in 7 days.
- A bar chart of listings by area. The bars are CSS.
- Lists: upcoming events, "campground near event" suggestions, recent listings.
- A trend line chart in SVG with a metric select and a day-range select (`lineChart`, lines 605-625).
- A weather strip: current conditions and 5 days (`loadWeather`, lines 563-582).
- A "Scout AI" card with listing hotspots and weekend trips (`runAI`, lines 584-603).
- API: `GET /dashboard/summary`, `GET /dashboard/trends`, `GET /settings`, `GET /locations`, `GET /weather`, `POST /ai/suggest`.

### 3.2 Map (lines 939-1250)

Section 4 gives the details.

- Layer switches: Real estate, Campgrounds, Events, Price heatmap.
- A filter bar for each active layer.
- A text search and a place search with autocomplete.
- A "My location" button and a live position dot.
- A side list of the 80 nearest items to the map center.
- The Window Shop drive mode.

### 3.3 Route (lines 1252-1354)

- Inputs: origin, destination, maximum stops, time budget, minimum beds, maximum price, open house only, corridor width, randomness.
- `POST /route/most-houses` returns stops and candidates.
- The public OSRM demo server supplies the road geometry (lines 1271-1279).
- The user adds and removes stops on a second Leaflet map.
- `fitToTime()` adds stops until the drive time exceeds the budget (lines 1342-1354).

### 3.4 Listings (lines 641-677)

- A card grid with photo, price, beds, baths, area and distance.
- Filters: text, beds, baths, area range, price range, listed-after date, radius around the map center.
- Card links: Map, Redfin, Zillow, Homes.com.
- A click opens the detail modal.
- The tab requests 80 rows only (line 656). It has no pagination and no sort control.

### 3.5 Campgrounds (lines 679-719)

- A card grid. The tab requests 300 rows. It shows 60 rows for each "Show more" step.
- Filters: text, state, type, reservable, available, date range.
- A recreation.gov search with a "Track" button. The button imports the campground and adds a watch.
- A "Poll" button starts an availability poll.
- The detail modal has a live availability check and a "Monitor for openings" button (lines 358-381).

### 3.6 Events (lines 721-752)

- A card grid. The tab requests 200 rows.
- Filters: text, city, state, type, family friendly.
- A "watch a city" form sends `POST /events/watch` with a month count.

### 3.7 News (lines 1385-1427)

- A tile grid with image, category badge, area, title, AI summary and source.
- An area select.
- A "Scan now" button sends `POST /news/scan`.

### 3.8 Research (lines 1429-1585)

- A feasibility tracker. Each item has a title, area, address, watch radius, keywords, notes and notify flags.
- The user links a listing to an item. The search uses `GET /research/search`.
- The detail panel shows activity events, "Run watch now" and "Delete".
- The listing modal has a "Research" button that links or creates an item (lines 1555-1585).
- The live `research_items` table is empty. The owner does not use this feature at this time.

### 3.9 Invest (lines 1732-1766)

- A ranked card grid with a score badge and signal chips.
- An area filter.
- API: `GET /invest?limit=40`.

### 3.10 Neighborhoods (lines 1768-1795)

- A list of areas with score, median price, price per square foot and signal chips.
- A map link for each area.
- API: `GET /neighborhoods?limit=20`. The data loads one time for each page session (line 1784).

### 3.11 Explore (lines 1797-1841)

- Sections: weather, available campgrounds, off-road routes (USFS MVUM), unique places (OSM), family events.
- A radius select around the home location.
- API: `GET /explore`.

### 3.12 Locations (lines 846-892)

- A list of watched areas. Each area has a label, a radius in miles and source chips.
- Add an area with autocomplete, radius and sources (listings, campgrounds, events).
- Toggle a source, pause, resume and remove.
- API: `GET/POST /locations`, `PUT/DELETE /locations/{id}`.

### 3.13 Queue (lines 754-845, 893-937, 1381-1384)

- Summary cards for job states.
- A job list that refreshes each 4 seconds (line 406).
- A detail panel with the schedule, attempts, result log and error log (`showJob`, lines 807-827).
- A "Show completed" switch.
- A form that queues a Redfin scrape for a location (lines 838-845).
- An "Approve" button for jobs that need a CAPTCHA (lines 1381-1384).
- An embedded noVNC viewer and an app-wide CAPTCHA dialog (lines 896-937).

### 3.14 Settings (lines 453-533, 1702-1725, 1868-1950, 2392-2470)

- Home location with autocomplete.
- Theme select.
- Notification list and a "Send test push" button.
- Integrations: a write-only key field and secret field for each integration (lines 496-533).
- Feature switches for Invest, Neighborhoods, Explore and AI (lines 1714-1725).
- About: backend origin, APK download link, UI build (lines 489-494).
- Admin users: add, change role, reset password, remove (lines 1879-1950, 2383-2390).
- API tokens: create with scopes `mcp`, `read`, `write`, `admin`, `n8n`, and revoke (lines 1898-1923).
- Roles editor: custom roles with a permission grid (lines 2393-2470).

### 3.15 Mail (lines 1952-2197)

- Folders: inbox, custom folders, junk, sent, trash. Each folder shows counts.
- A message list that refreshes each 7 seconds (line 1983).
- A reading pane. HTML mail shows in a sandboxed iframe. Remote images stay blocked until the user permits them.
- Reply, compose (recipient, subject, plain text), move, junk, delete, empty trash, view headers.
- AI summarize and AI draft reply.
- An unread badge in the tab bar that refreshes each 60 seconds (line 2488).
- Not present: search, threads, attachments, CC, BCC, drafts, quoted reply text, HTML compose, pagination.

### 3.16 Automations (lines 2294-2320)

- n8n status text and an editor link with SSO.
- An optional embedded n8n editor iframe.
- A workflow list with activate and deactivate buttons.

### 3.17 Profile (lines 2322-2381)

- Identity, role badge and member date.
- TOTP two-factor: enroll with a QR code, verify, disable.
- Password change, theme select, logout.
- A list of the pages that the role can open.

### 3.18 Dynamic pages (lines 2199-2292)

- `GET /pages` returns a registry. Each entry adds a tab at runtime.
- A "collection" page shows a table of records. It has a typed add form and a delete button. It has no edit.
- A "webhook" page shows a JSON table or sandboxed HTML.
- The live tables `pages`, `collections` and `collection_records` are empty.

### 3.19 Global functions

- Login overlay with a TOTP step (lines 1843-1866).
- One detail modal for listing, campground and event (`openModal`, lines 234-314).
- Health pill that refreshes each 20 seconds (lines 442-446, 2476).
- Version badge (lines 447-451).
- Deep links through `location.hash` (lines 1357-1379).
- Toast messages (lines 1548-1553).

## 4. Map implementation

### 4.1 Library

- Leaflet 1.9.4. `index.html` loads the script and the CSS from `unpkg.com` (lines 13 and 490).
- The tags have no `integrity` attribute.
- The file uses no Leaflet plugin. Clustering and the heat layer are custom code.
- Leaflet draws markers as DOM elements and vectors as SVG. It does not use WebGL.

### 4.2 Base layer

- OpenStreetMap public raster tiles: `https://tile.openstreetmap.org/{z}/{x}/{y}.png` (lines 946 and 1256).
- Maximum zoom: 19.
- No API key. No tile cache in the app. No offline tiles.
- The default view is Boise: `[43.6, -116.35]`, zoom 10 (line 945).

### 4.3 Overlay layers

`maps.layers` holds four `L.layerGroup` objects (line 950). Window Shop adds a fifth (line 1598).

| Layer | Marker | Source | Lines |
|---|---|---|---|
| `heat` | One translucent `circleMarker` for each listing. Color shows the price percentile. | The listing rows in view | 1133-1161 |
| `re` | A blue house icon. Gold shows an open house. A price label shows at high zoom. | `GET /listings/search` with a bounding box | 1117-1127, 1171-1182 |
| `camp` | An emoji icon by type (Federal, State, Local, Private, Other). | `GET /campgrounds?limit=4000` | 1128-1129, 1183-1192 |
| `events` | An emoji icon by type (Music, Arts/Crafts, Sporting, and more). | `GET /events?limit=1000` | 1130-1131, 1193-1201 |
| `ws` | Red house pins with a price for the 4 nearest listings. | `state.lastRe` | 1632-1654 |

Other markers:

- `maps.me`: the blue position dot (lines 1001-1007).
- `maps.sel`: a selection ring with a "View details" popup (lines 992-999).

### 4.4 Data loading

- The `moveend` event calls `refreshMap()` after a 250 ms delay (line 957).
- `refreshMap()` clears all layers and then loads each active layer in sequence (lines 1163-1239).
- Listings: the server filters by bounding box. The limit is 3,000 rows (line 1174).
- Campgrounds: the server returns all rows that match the filters. The browser filters by viewport (line 1191).
- Events: the server returns a maximum of 1,000 rows. The browser filters by viewport (line 1200).
- The client cache keeps listings for 2 minutes, campgrounds for 30 minutes and events for 10 minutes.
- The side list shows the 80 nearest items to the map center (lines 1226-1238).

### 4.5 Clustering

- `clusterPoints()` is a greedy distance algorithm in screen pixels (lines 1092-1102).
- `renderClusters()` draws a count bubble and a maximum of 80 spoke lines for each cluster (lines 1103-1116).
- A click on a bubble calls `flyToBounds` on the members.
- The scale legend sets the mode (lines 1202-1211):
  - Legend of 1 mile or more: cluster with a 55 px radius.
  - Legend between 500 feet and 1 mile: cluster with a 30 px radius.
  - Legend less than 500 feet: no clusters.
- Price labels show when the legend is less than 1 mile.
- The algorithm runs on the main thread for each layer at each map move.

### 4.6 Price heat layer

- The color scale uses the 5th and 95th price percentiles of the rows in view (lines 1139-1141).
- The scale changes when the view changes. Two cities do not share one scale.
- A legend shows the low and high prices (lines 1150-1161).

### 4.7 Filters

- `renderMapFilters()` builds one filter row for each active layer (lines 1038-1066).
- `state.mf` keeps the filter values when the user changes the layer switches.
- Listing filters: beds, baths, price range, listed-after date.
- Campground filters: type, reservable, available, date range.
- Event filters: type, family, date range.

### 4.8 Position

- `navigator.geolocation.watchPosition` starts when the map starts (lines 1025-1027). The code never stops it.
- `window.ScoutNative.geo()` gives a position from the Android shell (lines 1009-1016).
- The first position fix centers the map on the user (line 1021).

### 4.9 Window Shop, the drive mode (lines 1587-1696)

- The mode makes the map full screen and sets zoom 16.
- A timer runs each 2.5 seconds (`wsTick`, lines 1621-1631).
- The map follows the position when the position is more than 25 m from the map center.
- The 4 nearest listings that pass the map filters show in a 2 by 2 grid. They also show as red pins.
- A tap opens a card with a photo swiper, price, address, facts and links.
- The photo set loads from `GET /listings/gallery` (line 1691).
- "Nearest" is the straight-line distance. The mode does not use the direction of travel.
- The mode has no screen wake lock.
- The backend has a `GET /listings/near` route (`routers/listings.py` line 94). `app.js` does not use it.

### 4.10 Second map

- The Route tab makes a second Leaflet map with three layer groups (lines 1253-1267).

### 4.11 Limits for the target scope

- The map tab is one of 17 tabs. The lists live in other tabs.
- No layer exists for restaurants, coffee shops, wineries, breweries, shopping or entertainment.
- News has no location display. The owner wants news as a feed, which agrees with the current design.
- The 3,000 row limit can hide listings at low zoom. The UI shows no warning.
- DOM markers and SVG circles do not scale to two metro areas at low zoom.

## 5. State management

The file has no store and no reactive model. State lives in these places:

| Place | Content | Lines |
|---|---|---|
| `state` object | `home`, `mapCenter`, `me`, `mapSel`, `mf`, `lastRe`, `route`, `selectedIds`, `modalToken`, `_homePick`, `_locPick`, `_origin`, `_dest` | 384 and many others |
| `maps` object | Leaflet maps, layer groups, markers, a debounce timer | 387 |
| `ws` object | Window Shop flag, timer, photo index | 1591 |
| `mailState` object | Folder, selected message, timer, folder list | 1953 |
| `rolesState` object | Permission catalog, roles, selection | 2393 |
| `_me` variable | The user and the permissions | 30 |
| `_pagesCache` variable | The page registry | 2200 |
| `window._queue`, `window._locs`, `window._ver`, `window._features` | Last API results | 787, 850, 450, 1705 |
| DOM | Filter values, checkbox states, `dataset.done`, `dataset.mid`, `v._html` | many |
| IndexedDB `scout-cache` | API responses by URL | 65-122 |
| `localStorage` | `scout.theme` | 831, 1699 |
| `location.hash` | Deep links | 1357-1379 |

Facts:

- Each loader reads the DOM, calls the API and writes HTML strings.
- No function owns a piece of state. Any function can change any state.
- `state.modalToken` prevents a stale modal update (lines 237, 332, 345). This is the only request guard.
- `mailState`, `ws` and `aiOn` are `const` values that earlier functions use. The code is correct only because of the call order.

## 6. API use

### 6.1 The wrapper

- `api(path, opts)` calls `fetch` on the same origin (lines 9-21).
- A 401 status shows the login overlay.
- A 403 status shows the reason from the server.
- Other errors throw a message with the path, the status and 200 characters of the body.
- The session is an `httponly` cookie with `SameSite=Lax` (`routers/auth.py` line 61). The file stores no token.
- Each write call repeats the JSON header and `JSON.stringify`. About 40 calls have this copy.

### 6.2 The cache

- `cget(path, ttl, force)` reads IndexedDB first (lines 97-110).
- On a network error it returns the stale value.
- `pruneCache()` runs with a 4% probability after a network read (line 103). It trims 500 keys to 400 keys.
- `dropCache(prefix)` deletes entries by prefix.
- The cache key is the full URL. The cache has no user in the key.

### 6.3 Access control mirror

- `GET /auth/me` returns the permissions. `can()` hides tabs and buttons (lines 27-64).
- The comment at line 29 states that the server does each check again. I confirmed `need(...)` dependencies on the routes that I read.

### 6.4 Polling

| Request | Interval | Condition | Lines |
|---|---|---|---|
| `GET /health` | 20 s | Always | 2476 |
| `GET /realestate/captcha` | 15 s, or 5 s on the Queue tab | Roles with `queue:run` | 908-937 |
| `GET /mail/unread` | 60 s | Roles with `mail:view` | 2488 |
| `GET /scrape/queue?limit=200` | 4 s | Queue tab is active | 406 |
| `GET /mail/folders`, `/mail/messages`, `/mail/unread` | 7 s | Mail tab is active | 1983-1988 |
| `wsTick` (can cause `/listings/search`) | 2.5 s | Window Shop is active | 1603 |

- The timers do not check page visibility.
- An idle client with all permissions sends 11,520 requests each day (calculated from the intervals).

### 6.5 Endpoint groups

- Auth: `/auth/login`, `/auth/logout`, `/auth/me`, `/auth/me/password`, `/auth/totp/*`, `/auth/users*`, `/auth/roles*`, `/tokens*`.
- Listings: `/listings/search`, `/listings/detail`, `/listings/gallery`, `/scrape/listing/detail`, `/context`, `/invest`, `/neighborhoods`.
- Campgrounds: `/campgrounds`, `/campgrounds/detail`, `/campgrounds/search`, `/campgrounds/import`, `/campgrounds/poll`, `/campgrounds/{id}/availability/live`, `/campgrounds/{id}/watch`.
- Events and news: `/events`, `/events/detail`, `/events/watch`, `/news`, `/news/scan`.
- Research: `/research*`.
- Route: `/route/most-houses`.
- Jobs: `/scrape/queue`, `/scrape/enqueue`, `/scrape/approve/{id}`, `/realestate/captcha`.
- Mail: `/mail/*`, `/ai/mail/summarize`, `/ai/mail/reply`.
- AI: `/ai/suggest`, `/ai/listing/take`.
- Meta: `/health`, `/settings`, `/features`, `/locations*`, `/geocode/suggest`, `/weather`, `/explore`, `/dashboard/*`, `/notifications`, `/notify`, `/secrets*`.
- Registry: `/pages*`, `/collections/*`.
- n8n: `/n8n/status`, `/n8n/workflows*`.

The response shapes have no schema in the client. The client reads fields by name.

## 7. Quality rating by component

| Component | Lines | Quality | Reason |
|---|---|---|---|
| Core helpers and `api()` | 1-25 | fair | Clear and small. `esc()` is incomplete for inline handlers. |
| Access control mirror | 27-64 | fair | Works. `can()` permits all when `/auth/me` fails. |
| IndexedDB cache | 65-124 | fair | Good stale-on-error idea. Wrong key design for map requests. |
| Render helpers and icons | 125-203 | fair | Consistent card layout. Escaping rules differ for each parameter. |
| Detail modal | 204-381 | fair | Good guard with `modalToken`. It starts scrapes from a click. |
| Tab router and deep links | 386-414, 1356-1379 | fair | Simple. One long `if` list. Fixed delays of 60 ms and 300 ms. |
| Address autocomplete | 416-439 | good | Small, debounced, used again in 5 places. |
| Settings and secrets | 453-533 | fair | Write-only secret fields are a good pattern. |
| Dashboard and charts | 535-639 | fair | The SVG chart has no dependency. Weather repeats two API calls. |
| Listings, Campgrounds, Events tabs | 641-752 | fair | Row limits with no pagination. Idaho and Redfin text is fixed. |
| Queue and CAPTCHA relay | 754-845, 893-937 | fair | Clear job detail. Constant polling. |
| Locations | 846-892 | fair | Simple. Radius circles only. |
| Map | 939-1250 | fair | Good display ideas. Request race, full-table loads, DOM markers. |
| Route planner | 1252-1354 | poor | One external call for each candidate. Wrong stop logic. |
| News | 1385-1427 | good | Short and clear. Escapes each field. |
| Research | 1429-1585 | fair | Complete feature. The owner does not use it. |
| Window Shop | 1587-1696 | fair | Good concept. Heavy request rate. No stop for the GPS watch. |
| Feature flags and stubs | 1702-1730 | poor | Dead stub code. Two flags have no switch. |
| Invest, Neighborhoods, Explore | 1732-1841 | fair | Explore does not escape two third-party fields. |
| Login and account | 1842-1876 | fair | TOTP detection reads the error text. |
| Admin users and tokens | 1878-1950 | fair | Uses `prompt()` for passwords and tokens. |
| Mail client | 1952-2197 | fair | The HTML sandbox is good. The list reloads 300 rows each 7 seconds. |
| Dynamic pages | 2199-2292 | fair | Generic table and form. No edit, sort or filter. |
| Automations (n8n) | 2294-2320 | fair | Small. Depends on n8n. |
| Profile and 2FA | 2322-2381 | good | Clear flows and error text. |
| Roles editor | 2392-2470 | good | Uses a state object and render functions. More than two users need. |
| Boot sequence | 2472-2490 | fair | Waits for `/auth/me` before role-gated calls. |

## 8. Defects, dead code and security problems

All line numbers refer to `scout/backend/app/web/app.js` unless the row names a different file.

### 8.1 Security

| # | Severity | Line | Problem |
|---|---|---|---|
| S1 | medium | 5, 190, 269, 270, 484, 502, 503, 997, 1242, 1328, 1333, 1338, 1645, 1675, 1676 | `esc()` does not escape the single quote. The templates put values in inline handlers as `'${esc(x)}'`. The browser decodes HTML entities before the script runs. A quote in a value can end the string and run script. Current ids are numeric, `zillow:<id>`, `evt:<hash>` or `osm:<type>/<id>`. I did not find a current id with a quote. The pattern is unsafe. |
| S2 | medium | 126, 241, 1413, 1674 | The templates put scraped URLs in `href` with HTML escape only. No code checks the scheme. Event URLs come from third-party JSON-LD (`scraper/app/sites/events.py` line 83). A `javascript:` URL can pass. A current browser may block it because of `target="_blank"`. The Android WebView may not block it. |
| S3 | medium | 1827 | `p.kind` goes into HTML with no escape. The value is a raw OSM tag (`services/area_context.py` line 65). Any person can edit OSM. |
| S4 | low | 1826 | `o.forest` goes into HTML with no escape. The value comes from the USFS map service. |
| S5 | low | 225, 231-232 | The Homes.com URL comes from the address text and goes into `href` with no escape. |
| S6 | low | 708 | The template puts JSON from recreation.gov in an inline handler. It replaces the single quote only. An HTML entity in a name can end the string. |
| S7 | low | 1410, 1646, 1666 | The templates put image URLs in a CSS `url('...')` value. `esc()` does not escape the single quote or the parenthesis. A URL can add CSS. |
| S8 | medium | whole file | The app has no Content-Security-Policy. The 30 inline handlers prevent a strict policy. |
| S9 | low | 1915 | A new API token shows in `window.prompt`. |
| S10 | low | 1943 | The admin types a new user password in `prompt()`. The text is visible. |
| S11 | low | 31 | `can()` returns true when `/auth/me` fails. The UI then shows all controls. The server checks stay in force. |
| S12 | low | 97-110 | The cache key has no user. A second user on the same device can see cached data of the first user. |
| S13 | info | 2359 | `en.qr_svg` from the backend goes into HTML with no escape. The source is the app's own backend. |
| S14 | info | `index.html` 13, 490 | Leaflet loads from unpkg with no `integrity` attribute. |

Good security facts:

- HTML mail shows in an iframe with `sandbox` and no `allow-scripts` (line 2104).
- The mail document has a CSP that blocks remote content until the user permits images (lines 2057-2066).
- Secret fields are write-only (lines 496-533).
- Most templates call `esc()` on text fields.

### 8.2 Defects

| # | Severity | Line | Problem |
|---|---|---|---|
| D1 | high | 279, 329-337 | Each first open of a listing modal sends `POST /scrape/listing/detail`. The backend then loads the Redfin page through the scraper from the home IP (`routers/scrape.py` lines 111-143). A deep link `#modal=listing:<id>` does the same. |
| D2 | high | 1691 | Each first photo view in Window Shop sends `GET /listings/gallery`. The backend then loads the Redfin page through the scraper (`routers/meta.py` lines 128-160). |
| D3 | medium | 1163-1239 | `refreshMap()` has no request guard. Two calls can run at the same time. Both add markers. The map can show duplicate or stale markers. |
| D4 | medium | 1167 | `refreshMap()` clears the layers before the data arrives. The markers disappear during each load. |
| D5 | medium | 1184, 1191 | The campground layer loads all rows (3,652 in the live table) and filters in the browser. |
| D6 | medium | 1194, 1200 | The event layer has no bounding box. The API returns a maximum of 1,000 rows by start date (`routers/events.py` line 46). The map can omit events when more rows match. |
| D7 | medium | 1174 | The listing layer has a limit of 3,000 rows. The UI gives no sign when the limit cuts the result. The live table has 13,132 rows. |
| D8 | medium | 97-118, 1174-1181 | The cache key contains the exact bounding box. Each map move makes a new key. The cache can hold 500 large responses. `pruneCache()` reads each value to find its age. One listing response of 3,000 rows is about 1.3 MB (estimate). |
| D9 | medium | 1021 | The first position fix centers the map on the user. A fix that arrives after `showOnMap()` moves the map away from the selected item. A user in Idaho who looks at Utah gets the same jump. |
| D10 | medium | 1025-1027 | `watchPosition` uses high accuracy and never stops. This can drain a phone battery. |
| D11 | medium | 1603, 1628 | Window Shop moves the map each 2.5 seconds when the car moves more than 25 m. Each move loads listings again with a 3,000 row limit. At 30 mph this is about 24 requests each minute (estimate). |
| D12 | medium | 1342-1354 | `fitToTime()` calls the public OSRM server one time for each candidate, with no delay. It stops at the first candidate that exceeds the budget. It keeps all candidates when OSRM fails. |
| D13 | medium | 656, 673 | The Listings tab loads 80 rows. The count label shows "80 listings". The live table has 13,132 rows. |
| D14 | low | 666 | The radius filter needs `state.mapCenter`. That value is empty until the user opens the Map tab. The filter then does nothing and shows no message. |
| D15 | low | 646, 1232, 1336 | The code removes `", ID"` from addresses. Utah addresses stay long. |
| D16 | low | 559, 646, 1126, 1233, 1337, 1674 | The link label is "Redfin" for all rows. The live table has 101 Zillow rows. |
| D17 | low | 460, 564, 945, 1255, 1810 | Boise coordinates are the fixed defaults. |
| D18 | low | 550 | The dashboard escapes the event title two times. A title with `&` shows `&amp;`. |
| D19 | low | 594 | The AI error text gets a double escape. |
| D20 | low | 682, 694 | The Campgrounds tab loads 300 rows of 3,652 by name. The count label shows the loaded count. |
| D21 | low | 2139-2145, 463-469, 864-880 | These write calls have no `try`. A failure gives no message to the user. |
| D22 | low | 2020 | The mail list writes all rows again each 7 seconds. |
| D23 | low | 406 | The queue list writes all rows again each 4 seconds. |
| D24 | low | 983, 993 | `state.mapSel` and the selection ring stay until the next selection. No control clears them. |
| D25 | low | 211-212, 463, 470, 677, 701, 834 | These handlers attach with no null check. A missing element stops the full script. |
| D26 | low | 1365 | The tab name from the hash goes into a CSS selector with no escape. A bad hash throws an error. |
| D27 | low | 1700 | The deep link runs after a fixed 300 ms delay. It does not wait for `/auth/me`. |
| D28 | low | 1716-1718 | `index.html` gates News and Research with `data-feature` (lines 44-45). Settings shows no switch for them. |
| D29 | low | 566-568 | `loadWeather()` requests `/settings` again and can request `/locations`. `loadHome()` already has the home value. |
| D30 | low | 334 | One photo update deletes all cached listing searches. |
| D31 | low | 1857 | The login reads the word "totp" in the error body to find the 2FA step. |
| D32 | low | 1784 | Neighborhoods loads one time for each page session. New data needs a page reload. |

### 8.3 Dead code and stale text

| Line | Item |
|---|---|
| 316 | `thumbImg` has no caller. |
| 648-654 | `campSourceUrl()` has no caller. |
| 1075 | `CLUSTER_MPP` has no use. |
| 1726-1730 | `_stub()` and the three wrapper functions. The `typeof` tests are always true. The comment "J3–J5 fill these" is stale. |
| 1653 | `ws.houses` gets a value. No code reads it. |
| 124 | A one-time clean of old `localStorage` keys. |
| 1699 | A read of the old theme key `scout:theme`. |
| 2295-2297 | `initAutoTab()` is `async` and has no `await`. |
| 2 | The comment names Caddy as the proxy. The comment may be stale. The task context names the Cloudflare Tunnel as the public path. |
| Android bridge | `startRelay()` and `navigateTo()` exist in `MainActivity.kt`. `app.js` calls only `geo()`. |

Unused features (the live tables are empty):

- Research tracker: `research_items`.
- Dynamic pages: `pages`, `collections`, `collection_records`.

## 9. Outbound network requests

`app.js` runs in the browser or in the WebView. A direct request leaves from the client device. The client device uses the home IP address only on the home network. An indirect request starts with a UI action. The backend or the scraper then sends it from the home IP address.

### 9.1 Direct requests from the client device

| # | Target | Purpose | Line | Volume (estimate) |
|---|---|---|---|---|
| R1 | `tile.openstreetmap.org` | Map tiles for both maps | 946, 1256 | 100 to 500 tiles for each map session. 10 to 20 tiles each minute in Window Shop. |
| R2 | `router.project-osrm.org` | Road routes for the Route tab | 1275 | 1 for each route. 1 for each candidate with a time budget, up to 40 or more. |
| R3 | `unpkg.com` | Leaflet script and CSS | `index.html` 13, 490 | 2 for each page load before the browser cache. |
| R4 | `fonts.googleapis.com`, `fonts.gstatic.com` | Inter font | `index.html` 10-12 | 2 to 6 for each page load before the browser cache. |
| R5 | Redfin and Zillow photo CDNs | Listing photos. The database holds CDN URLs. | 125, 178, 195, 319, 556, 1646, 1666 | 100 to 500 images for each active session. |
| R6 | Event, campground and news image hosts | Card and tile images | 195, 1410 | 50 to 300 images for each active session. |
| R7 | Mail image hosts | Remote images after "Load images" | 2059, 2113 | 0 to 30 for each message. |
| R8 | `google.com/maps`, `zillow.com`, `homes.com`, Redfin, `recreation.gov`, `openstreetmap.org`, news and event sites | Links that the user opens | 220, 225, 240, 651, 652, 1413 | A few each day. |
| R9 | n8n editor host | Embedded editor | 2305 | 1 page load for each visit to the tab. |
| R10 | noVNC URL of the scraper | CAPTCHA viewer | 900, 919 | 1 socket for each CAPTCHA. |

Notes:

- R5 sends the app origin as the referrer to the photo CDN.
- The OSM tile policy gives no service guarantee and limits heavy use. Source: my memory of the OSMF tile usage policy. Confirm before use.
- The OSRM demo server has a limit of about 1 request each second. Source: my memory of the OSRM usage policy. Confirm before use. `fitToTime()` does not obey this limit.

### 9.2 Indirect requests from the home IP address

| # | UI action | Backend target | Line | Volume (estimate) |
|---|---|---|---|---|
| H1 | First open of a listing modal | Redfin listing page through the scraper | 279, 330 | 5 to 50 each day in active use. One for each listing. |
| H2 | First photo view in Window Shop | Redfin listing page through the scraper | 1691 | 0 to 30 for each drive. One for each listing. |
| H3 | "Queue" a location | Redfin search scrape | 842 | A few each week. Each job loads many pages. |
| H4 | "Approve" a CAPTCHA job | Redfin or Zillow scrape with CAPTCHA | 1383 | A few each week. |
| H5 | Address autocomplete | `photon.komoot.io` | 426 | 3 to 10 for each address. |
| H6 | Dashboard and Explore | `api.open-meteo.com` | 570, 1813 | 5 to 50 each day. |
| H7 | Listing modal area context | FEMA flood service, Overpass, Walk Score, GreatSchools | 343 | 1 to 4 for each listing each day. Two targets need keys. |
| H8 | Campground search, availability, poll, track | `recreation.gov` | 365, 706, 714, 718 | 1 to 20 each day in active use. |
| H9 | Neighborhoods and Explore | Overpass, USFS map service | 1787, 1813 | 2 to 10 for each first load. |
| H10 | "Watch a city" for events | Event sites through the scraper | 748 | A few each month. Each job loads many pages. |
| H11 | "Scan now" for news | News sources. The backend names `news.google.com`. | 1424 | A few each day. |
| H12 | AI buttons | `api.anthropic.com` | 588, 2038, 2050, 2121 | 0 to 20 each day. Each call has a cost. |
| H13 | Mail tab and unread badge | Cloudflare D1 HTTP API | 1983-1988, 2488 | A minimum of 5 D1 calls each 7 seconds with the Mail tab open. That is about 2,570 each hour (calculated). 1,440 each day for the badge. |
| H14 | Send mail | `api.resend.com` | 2168 | A few each day. |
| H15 | Test push | The in-app push hub of the backend. ntfy is a secondary path. | 471 | Rare. |

H1, H2, H3 and H4 conflict with the home IP constraint. H10 is a risk of the same type. The rebuild must not start a site scrape from a UI action on the home IP address.

## 10. Verdict by component

The verdicts use the target scope and the owner's decisions of 2026-11-14.

| Component | Verdict | Reason |
|---|---|---|
| Core helpers and `api()` | rewrite | A typed API client replaces them. Keep the 401 and 403 behavior. |
| Access control mirror | refactor | Keep a small `can()` check. Two users need two fixed roles. |
| IndexedDB cache | rewrite | Keep stale-on-error. Use a query cache with correct keys and limits. |
| Render helpers and icons | rewrite | Components with automatic escape replace HTML strings. Keep the icon paths. |
| Detail modal | rewrite | Keep the layout. Remove the scrape that starts on open. |
| Tab router and deep links | rewrite | The map becomes the primary view. Keep the deep-link format for push messages. |
| Address autocomplete | refactor | The logic is correct. Move it into a component. |
| Dashboard and charts | rewrite | The map replaces the dashboard as the start view. Keep the trend chart for city comparison. |
| Listings tab | rewrite | Make it a list panel of the map with pagination and sort. |
| Campgrounds tab | rewrite | The owner wants campgrounds as a map layer. Keep availability and watch. |
| Events tab | rewrite | The owner wants events as a map layer. |
| News tab | refactor | The owner wants news as a feed. The tile code is clean. |
| Map | rewrite | Keep the display rules. Change the library use, the data loading and the clustering. |
| Window Shop | rewrite | The owner wants to keep "drive with me". Keep the concept. Use `GET /listings/near`. |
| Route planner | drop | The owner removed the route planner. |
| Queue view | rewrite | A small job status page is sufficient. |
| CAPTCHA relay UI | drop | The home IP must not solve site CAPTCHAs again. |
| Locations | rewrite | The areas are Boise and the Salt Lake corridor. Polygons or boxes fit better than 25-mile circles. |
| Research tracker | drop | The table is empty. The target scope does not list it. |
| Invest, Neighborhoods, Explore | drop | The target scope does not list them. A city comparison view can use the neighborhood idea again. |
| Feature flags and stubs | drop | A smaller app does not need them. |
| Login and account | rewrite | The MCP server and the iPhone app need token auth. |
| Admin users and tokens | rewrite | Keep token create and revoke. Remove the `n8n` scope. |
| Roles editor | drop | Two users do not need custom roles. |
| Mail client | drop | A full mailbox with standard mail apps replaces it. Keep the sandbox method if mail stays in the app. |
| Dynamic pages (collections) | rewrite | Make a raw data explorer for real tables. |
| Webhook pages | drop | They depend on n8n. |
| Automations (n8n) | drop | The owner removed n8n. |
| Profile and 2FA | refactor | The flows are correct. |
| Theme | keep | Small and correct. |

## 11. Code and ideas to use again

### 11.1 For the map-centric UI

1. Viewport loading with a bounding box and a debounce (lines 957, 1173-1174). Add a request guard.
2. Display rules by scale: clusters at low zoom, single pins at high zoom, price labels below a 1-mile legend (lines 1202-1211).
3. The house pin with a short price label. Gold shows an open house (lines 1077-1080, 1119-1127).
4. Category icon maps: `CAMP_ICON` (line 680), `ETYPE_ICON` (line 722), `NEWS_CAT` (lines 1402-1405). Extend them for restaurants, coffee, wineries, breweries, shopping and entertainment.
5. The price heat rule: color by the 5th to 95th percentile, with a legend (lines 1136-1161). Use a fixed scale to compare Boise with Salt Lake City.
6. A filter row for each active layer that keeps its values (lines 1038-1066).
7. "Show on map" from a card, with a selection ring and a details popup (lines 980-999).
8. A cluster click that zooms to the members (line 1113).
9. A side list sorted by distance from the map center, with a count and the view width in miles (lines 1226-1238).
10. One detail view for all data types: photo, stat strip, facts grid, price history, action row (lines 234-314).
11. The position dot and the "center on me" control (lines 962-966, 1001-1007).
12. `dist()` and `metersPerPixel()` (lines 1245-1250, 1076).

### 11.2 For the drive mode

1. The concept: follow the GPS, show the 4 nearest listings, show red pins, tap for photos (lines 1587-1654).
2. The touch swipe handler for photos (lines 1680-1685).
3. The default to the map center when no GPS fix exists (lines 1616-1620).
4. The backend route `GET /listings/near`. A native car screen can call it without the web UI.

### 11.3 General

1. `api()` behavior for 401 and 403, and `errMsg()` (lines 9-25).
2. Stale-on-error reads (lines 97-110). This helps on a weak mobile connection.
3. `renderCapped()` for long lists (lines 134-149).
4. Address autocomplete with a backend proxy (lines 417-439).
5. The inline SVG icon set (lines 152-166). The comment states the MIT license. Confirm the license.
6. The SVG line chart with no dependency (lines 605-625).
7. The deep-link format `#tab=...&q=...` and `#modal=type:id` (lines 1357-1378).
8. Cross-site link builders for Zillow and Google Maps directions (lines 218-228, 240).
9. The campground availability check and watch UI (lines 358-381).
10. The mail HTML sandbox with a CSP and an image opt-in (lines 2057-2066, 2102-2106).
11. Write-only secret fields (lines 496-533).
12. The collection table and the typed add form, as a start for the data explorer (lines 2231-2277).
13. The native position bridge with a browser default (lines 1009-1016).
14. The permission attribute `data-perm` on controls (line 50).
15. The 2FA enroll and disable flows (lines 2337-2368).

## 12. Risks for the rebuild

1. **Feature loss.** One file holds 17 tabs and many small behaviors. A rewrite can omit a behavior that the owner uses. Section 3 is the check list.
2. **No API schema in the client.** The UI reads about 65 paths by field name. The new UI needs the OpenAPI schema from FastAPI or typed models.
3. **Tight link to `index.html`.** The script selects elements by id. A missing id stops the script (defect D25). A tab-by-tab migration inside the old page is fragile.
4. **Boise, Idaho and Redfin are fixed in the code.** Defects D15, D16 and D17 give wrong text for Salt Lake City data.
5. **Data volume.** Two metro areas exceed the 3,000 row limit at low zoom. Client clustering on DOM markers does not scale. The rebuild needs server clusters or vector tiles.
6. **UI actions start scrapes.** Requests H1 to H4 leave from the home IP. The new UI must read stored data only. The data pipeline must own all site requests.
7. **Public tile and route servers.** The current map depends on free public servers with no guarantee. The rebuild needs a tile source with clear terms. The cost needs research.
8. **Hotlinked photos.** The browser loads listing photos from the source CDN with the app origin as referrer. A paid data source can have terms for photo use.
9. **Polling.** The timers do not stop in the background. This uses battery and data on phones. The mail polls also cause Cloudflare API calls from the home IP.
10. **WebView dependencies.** The code uses 57 native dialogs, `requestFullscreen`, `watchPosition` and `window.ScoutNative`. An iPhone web view shows no JavaScript dialogs without native delegate code. Confirm the full-screen support on iPhone.
11. **GPS life cycle.** The position watch never stops (defect D10). The drive mode needs a clear start and stop, and a wake lock.
12. **Car screens.** The drive mode is DOM and Leaflet code. A car screen cannot use it directly. Put the "nearest listings" logic in the API.
13. **Security debt.** String templates, inline handlers and no CSP cause defects S1 to S8. The new UI needs automatic escape, a URL scheme check and a CSP.
14. **Auth model.** The UI assumes a same-origin cookie. The iPhone app and the MCP clients need tokens or OAuth.
15. **Old client caches.** Existing devices hold the `scout-cache` IndexedDB database and a cached script. A new UI on the same origin must delete the old cache.
16. **Mail API change.** The mail UI assumes the D1 table model. A full mailbox changes the API fully.
17. **App delivery.** Settings links to an APK download (lines 489-494). The iPhone app needs a different delivery path.

## 13. Notes for the owner's questions

- **ntfy.** In this file, "Send test push" sends `POST /notify` (line 471). The backend stores the message and sends it to connected apps. It also sends the message to ntfy as a secondary path (`notifications.py` lines 2-7). The notification list shows the same messages (lines 477-488).
- **Caddy.** Line 2 names Caddy as the proxy in front of the backend. Line 2304 states that Caddy permits the n8n editor iframe. I did not confirm the current traffic path in this step.
- **Map tiles.** The current tiles cost nothing. They come from the public OSM server with no guarantee. A research step must select the tile source and give the cost.

## 14. Open questions

1. Does the mail stay in the app, or do the two users use standard mail apps with the full mailbox?
2. Does the rebuild keep Invest, Neighborhoods, Explore or Research? The target scope does not list them.
3. Does the Boise and Salt Lake City comparison need its own view? The trend chart and the neighborhood scores are possible parts.
4. Does the map replace the dashboard as the start view?
5. Are two fixed roles sufficient?
6. Do the in-app AI buttons stay? Claude and Gemini get access through MCP.
7. Does the drive mode need to operate with a weak connection?
8. Does the server keep copies of listing photos, or does the browser load them from the source?
9. Which map library and which tile source does the rebuild use?
10. Does the push notification list stay in the app?
