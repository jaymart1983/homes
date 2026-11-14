# Map stack and frontend stack for a map-first UI

Research date: 2026-11-14.
Topic: the map stack and the frontend stack for the Scout Guide rebuild.
Parts: map library, basemap tiles, point layers, geocoder, travel-time service, frontend framework and data grid.
Scope: personal use, two users, Salt Lake City area and Boise area, three containers, cost near zero.

## 1. Short answer

- **Map tiles cost 0 USD for this app.** Each source in this report has a free option that covers two users. Two sources have no account and no key.
- **Recommended map stack:** MapLibre GL JS 6 + the OpenFreeMap public tiles + GeoJSON layers with clusters. The cost is 0 USD each month. It adds no container.
- **Fallback basemap:** a Protomaps PMTiles file that the owner hosts. A file for Utah and Idaho together is 953 MB (measured). The cost is 0 USD.
- **Point layers:** send each layer as one compressed GeoJSON file. MapLibre makes the clusters in the browser. This fits up to about 50,000 points (estimate).
- **Fallback for point layers:** a tile endpoint in the FastAPI app that calls `ST_AsMVT`. Martin and pg_tileserv each add a container. Do not use them.
- **Geocoder:** the US Census geocoder for street addresses, and the Photon public API for place names and autocomplete. Store each result. Remove the Nominatim calls.
- **Fallback geocoder:** the Geoapify free plan (3,000 credits each day).
- **Travel times:** the current code has no isochrone function. Add none at the start. If the owner wants drive-time bands, use the Geoapify isoline API on the free plan.
- **Recommended frontend stack:** SvelteKit in single-page mode + Vite + TypeScript. FastAPI serves the built files. Capacitor puts the same files in the phone apps.
- **Fallback frontend stack:** React + Vite.
- **Recommended data grid:** Tabulator 6. **Fallback:** AG Grid Community.
- **Total cost of the recommended stack: 0 USD each month.**
- Email cost is not part of this topic. The mail report must answer that question.

## 2. Method and limits

- The code facts come from files in the repository. Each fact gives the file and the line.
- The web facts come from vendor pages, vendor documentation and terms of use. I read all pages on 2026-11-14.
- The version numbers and release dates come from the npm registry, the PyPI registry and the GitHub API on 2026-11-14.
- The PMTiles sizes are measurements. The `pmtiles extract --dry-run` command calculated them from the Protomaps build of 2026-11-14. The command wrote no file.
- The GeoJSON sizes come from a test with synthetic data. They are estimates.
- This research made no paid API calls. It did not test the quality of any geocoder or any tile source.
- The web search tool reached its limit for this workflow run. Two searches did not run. The effects are:
  - I did not find the RAM and the disk space that a self-hosted Valhalla server needs for Utah and Idaho.
  - I did not find independent reports about OpenFreeMap downtime in 2026.
- The HeiGIT plan page needs JavaScript. The fetch tool could not read it. I did not find the current isochrone quota of openrouteservice at a primary source.
- Each framework comparison in section 8 contains an assessment. The report marks each assessment.

## 3. Question 1: the map code in the current app

### 3.1 Library and tiles

- The app uses **Leaflet 1.9.4**. `index.html` loads the CSS and the script from `unpkg.com` (lines 13 and 490). The tags have no `integrity` attribute.
- The npm registry shows that Leaflet 1.9.4 is from 2023-05-18. It is still the `latest` tag.
- The basemap is the raster tile server of OpenStreetMap: `https://tile.openstreetmap.org/{z}/{x}/{y}.png` (`app.js` lines 946 and 1256).
- The app uses no Leaflet plugin. The cluster code and the heat layer are custom code (`app.js` lines 1088-1116 and 1133-1149).
- Each marker is a DOM element (`L.divIcon`). Leaflet does not use WebGL.

### 3.2 Data flow

- The map reloads its data 250 ms after each pan or zoom (`app.js` line 957).
- Listings: `GET /listings/search` with the map bounds and `limit=3000` (`app.js` line 1174).
- Campgrounds: `GET /campgrounds?limit=4000`. The browser then removes the rows that are not in view (`app.js` lines 1184-1191).
- Events: `GET /events?limit=1000`. The browser filters these rows in the same way (`app.js` lines 1194-1200).
- The bounds filter in SQL compares `ST_Y(geom::geometry)` and `ST_X(geom::geometry)` with numbers (`routers/listings.py` lines 61-62). This filter cannot use the GiST index `listings_geom_gix` (`db/schema.sql` line 29).
- The spatial columns have the type `geography(Point,4326)` (`db/schema.sql` line 16).
- The nearest-listing query uses the `<->` operator (`routers/listings.py` lines 72 and 125). This query can use the GiST index.

### 3.3 Geocoder and route calls

- Address autocomplete: the browser calls `/geocode/suggest` (`app.js` line 426). The backend then calls `https://photon.komoot.io/api/` (`routers/meta.py` line 61).
- Forward geocode: the US Census geocoder first, then Nominatim (`geocode.py` lines 15-16 and 78-85).
- Reverse geocode: Nominatim (`geocode.py` lines 59-75).
- A code comment records "constant Nominatim 429s" from June to September (`scheduler.py` line 364). A loop in the campground job caused them.
- Route lines: the browser calls the public OSRM demo server `router.project-osrm.org` (`app.js` line 1275). Only the route planner uses it. The owner removes the route planner.
- The code has no isochrone function and no travel-time function. A search of the backend and of `app.js` found none.

### 3.4 Window Shop ("drive with me")

- The code is in `app.js` lines 1587-1654.
- A timer runs each 2.5 seconds. It reads the GPS position and moves the map to zoom 16.
- The mode shows the 4 nearest listings from the last map query. It gives them red pins and a 2 x 2 grid of tiles.
- The position comes from `navigator.geolocation.watchPosition` and from the native bridge `window.ScoutNative.geo()` (`app.js` lines 1009-1028).

### 3.5 OpenStreetMap tile policy and the current app

- The policy says: "Availability is best-effort: there is no SLA or guarantee."
- The policy says: "We may block access, without notice, if your usage degrades the service."
- An app must send a distinct User-Agent. A platform header `X-Requested-With` with an app ID is acceptable.
- The policy does not permit offline use or tile prefetch.
- Source: https://operations.osmfoundation.org/policies/tiles/

## 4. Questions 2 and 8: basemap tile sources

### 4.1 Use estimate for two users

This estimate applies to each table in this section.

- Two users open the map 10 times each day in total. This is 300 map sessions each month.
- One session loads about 150 vector tiles.
- Result: about 45,000 tile requests each month (estimate).
- A long drive in Window Shop mode can add some hundreds of requests.

### 4.2 Prices and limits

| Source | Free limit | Paid step | Key or account | Conditions |
|---|---|---|---|---|
| OpenFreeMap public instance | "no limits on the number of map views or requests" | none | none | Attribution is necessary. No SLA. |
| Protomaps PMTiles, self-hosted | Your own disk or bucket | none | none | You make the file. OpenStreetMap attribution is necessary. |
| Protomaps hosted API | Free for non-commercial use. The page gives no number. | GitHub sponsorship for commercial use | API key | |
| MapTiler Cloud | Free: 5,000 sessions and 100,000 API requests each month | Flex: 30 USD each month, 25,000 sessions, 500,000 requests | API key | Free plan: MapTiler logo on the map. Service stops at the limit until the next month. |
| Stadia Maps | Free: 200,000 credits each month. One tile is 1 credit. | Starter: 20 USD each month, 1,000,000 credits | API key in apps, domain validation in browsers | Free plan: "Commercial use not allowed." HTTP 429 after the limit. |
| Mapbox | 50,000 web map loads each month, or 200,000 vector tile requests | 5.00 USD for each 1,000 loads after 50,000 | Account and token | Mapbox GL JS 2 and later is not open source. |
| tile.openstreetmap.org (current) | No number | none | none | Raster only. No SLA. See section 3.5. |

Details:

- **OpenFreeMap.** The site says: "There's no registration, no user database, no API keys, and no cookies." The site permits commercial use. Donations pay for the servers.
- OpenFreeMap terms (last update 2026-10-14): "We aim to maintain the Site's availability but may discontinue it at any time without notice."
- OpenFreeMap style URLs: `https://tiles.openfreemap.org/styles/liberty`, `.../bright` and `.../positron`.
- OpenFreeMap limits offline downloads to 3,000 tiles or 50 MB for each download.
- **MapTiler.** With MapLibre GL JS, MapTiler counts each tile as one request. The session count applies to the MapTiler SDK.
- **Stadia Maps.** A phone app must use an API key. The documentation does not describe WebView apps.
- **Mapbox.** The Mapbox GL JS licence applies only to developers with an active Mapbox account.

### 4.3 PMTiles file sizes (measured)

The Protomaps planet build of 2026-11-14 is 139.5 GB. The documentation says "roughly 120 gigabytes". The table shows `pmtiles extract --dry-run` results for zoom 0 to 15.

| Area | Bounding box | Archive size |
|---|---|---|
| Wasatch Front, Lehi to south of Ogden | -112.30,40.30,-111.50,41.30 | 78 MB |
| Boise area | -116.80,43.35,-115.90,43.90 | 34 MB |
| Rectangle from Boise to Ogden | -116.9,40.2,-111.4,43.95 | 247 MB |
| Rectangle around Utah and Idaho | -117.3,36.9,-109.0,49.1 | 953 MB |
| Rectangle around Utah and Idaho, zoom 0 to 12 only | -117.3,36.9,-109.0,49.1 | 98 MB |

- An extract contains no tiles outside its box. The map is blank outside the box.
- The Utah and Idaho rectangle is the practical selection. It also covers the campground layer in the two states.
- Extract command: `pmtiles extract https://build.protomaps.com/20261114.pmtiles ut_id.pmtiles --bbox=-117.3,36.9,-109.0,49.1`
- The `pmtiles` CLI is already installed on the owner's Mac (`/opt/homebrew/bin/pmtiles`).
- MapLibre reads the file with the `pmtiles` package (4.5.0) and a `pmtiles://` URL. The server must support HTTP Range requests.
- The Protomaps pages that I read do not describe the font files and the sprite files. The rebuild must host these files also. I did not verify the steps.

### 4.4 Where to host the PMTiles file

| Host | Cost | Facts |
|---|---|---|
| The app container | 0 USD | Starlette added HTTP Range support to `FileResponse` in version 0.39.0. FastAPI 0.137.1 requires Starlette 0.46.0 or later. Tile bytes go through the Cloudflare Tunnel from the home server. |
| Cloudflare R2 | 0 USD | Free each month: 10 GB of storage, 1 million Class A operations, 10 million Class B operations. Egress is free. Protomaps recommends R2 because it has no bandwidth fees. |

- Estimate: 45,000 tile reads each month are 0.5 percent of the R2 free limit for Class B operations.
- The file path through the tunnel is inbound traffic. It does not change the reputation of the home IP address.

### 4.5 Answer to the owner: do map tiles cost money?

**No.** The cost for two users with light use is 0 USD each month for each source.

| Source | Cost for two users | Use against the free limit (estimate) |
|---|---|---|
| OpenFreeMap public instance | 0 USD | No limit |
| PMTiles in the app container | 0 USD | 953 MB of disk |
| PMTiles on Cloudflare R2 | 0 USD | 0.95 GB of 10 GB. 45,000 of 10,000,000 reads. |
| MapTiler Free | 0 USD | 45,000 of 100,000 requests. Service stops at the limit. |
| Stadia Maps Free | 0 USD | 45,000 of 200,000 credits |
| Mapbox | 0 USD | 300 of 50,000 map loads |
| tile.openstreetmap.org | 0 USD | No number. A block without notice is possible. |

- The owner's domain and Cloudflare account are sufficient. No tile vendor account is necessary for the recommended source.
- The first paid steps are 20 USD (Stadia Starter) and 30 USD (MapTiler Flex) each month. This app does not need them.

### 4.6 Tile requests and the home IP address

- The phone or the browser requests the basemap tiles directly from the tile source. The server sends no tile requests.
- On the home Wi-Fi network, these requests leave from the home IP address. They are usual browser traffic at a low volume.

## 5. Question 3: 10,000 to 100,000 points from PostGIS

### 5.1 Size of the data

- The database has 13,132 listings, 3,652 campgrounds and 2,586 events.
- The listing report gives a planning number of 11,000 active listings for the new areas (`listing-apis.md`, section 3).
- The new place types (restaurants, coffee shops, wineries, breweries, shopping, entertainment) add more points. I did not find a count.

### 5.2 GeoJSON payload size (synthetic test, estimate)

Each test feature had a point, an ID and 7 properties (price, beds, baths, sqft, open house, status, source ID).

| Features | Raw size | Gzip size |
|---|---|---|
| 11,000 | 2.3 MB | 0.31 MB |
| 50,000 | 10.3 MB | 1.41 MB |
| 100,000 | 20.6 MB | 2.82 MB |

### 5.3 Comparison

| Option | New container | Work | Fit at 10,000 points | Fit at 100,000 points |
|---|---|---|---|---|
| GeoJSON + MapLibre clusters | No | Low | Good | Acceptable on Wi-Fi. Heavy on a phone network (estimate). |
| `ST_AsMVT` in the FastAPI app | No | Medium | Good | Good |
| Martin | Yes | Low | Good | Good |
| pg_tileserv | Yes | Low | Good | Good |

**GeoJSON + MapLibre clusters**

- The GeoJSON source has a `cluster` option: "setting this to true clusters the points by radius into groups."
- The cluster options are only in the GeoJSON source. The vector source has no cluster option.
- MapLibre uses the supercluster library. Its README shows a demonstration with 6 million points. It gives no time measurement.
- The MapLibre guide for large data recommends these steps:
  - Load the data from a URL.
  - Cut the coordinates to 6 decimals.
  - Remove unused properties.
  - Set a source `maxzoom` of 12.
- MapLibre makes clusters from the source data. A layer filter does not change the clusters. The app must filter the data first and then call `setData`.
- MapLibre has a `heatmap` layer type. It replaces the custom heat code.
- The browser has all points. Window Shop can then find the nearest listings with no server request.

**`ST_AsMVT` in the FastAPI app**

- PostGIS added `ST_AsMVT` in version 2.4.0. The database has PostGIS 3.4.3.
- The PostGIS example uses `ST_AsMVTGeom` and `ST_TileEnvelope` in one query.
- The app needs one route, for example `/tiles/{layer}/{z}/{x}/{y}.mvt`. The route runs one SQL statement and returns the bytes.
- The columns are `geography`. The query must cast to `geometry` and transform to SRID 3857. The envelope filter must use an operator that the GiST index supports. I did not test a query.
- MapLibre cannot cluster a vector source. The SQL must group points at low zoom, for example with a grid.
- Filters go in the URL query. Each filter change loads new tiles.

**Martin**

- Martin is a tile server in Rust from the MapLibre project. It is one binary. The licence is Apache-2.0.
- It finds PostGIS tables and functions automatically. It also serves PMTiles, MBTiles, styles, sprites and fonts.
- A function source receives the URL query parameters as JSON. This permits filters.
- The latest release is v1.16.1 from 2026-09-09. The repository had a push on 2026-11-13.
- Martin is a second server process. It needs a fourth container, or a second process in the app container.

**pg_tileserv**

- pg_tileserv is "a very thin PostGIS-only tile server in Go". The licence is Apache-2.0.
- It serves table layers and function layers.
- The latest release is v1.0.11 from 2024-02-02. The last push to the repository was on 2025-12-11.
- It needs a fourth container.

### 5.4 Result for this app

1. Use GeoJSON with MapLibre clusters for each layer.
2. Send only the map properties in the GeoJSON. Load the full record when the user selects a point.
3. Send the file with gzip and an `ETag` header. The browser then loads it one time for each data refresh.
4. Move a layer to an `ST_AsMVT` route when it has more than about 50,000 points (estimate).
5. Replace the `ST_Y` and `ST_X` bounds filter with a filter that uses the GiST index.

## 6. Question 4: geocoders

| Geocoder | Price | Limits | Autocomplete | Storage of results |
|---|---|---|---|---|
| Nominatim public server | Free | "an absolute maximum of 1 request per second". Scheduled scripts: 4 requests each minute. | Forbidden | "Results must be cached on your side." |
| Photon public server (komoot) | Free | No number. "extensive usage will be throttled" | Yes. It is the primary function. | The page does not say. |
| Photon, self-hosted | Free software | Planet index: "about 95GB disk space". "At least 64GB RAM are recommended". Java 21. | Yes | Your own data |
| Geoapify | Free: 3,000 credits each day, 5 requests each second. Paid: from 59 USD each month. | Geocode, reverse and autocomplete: 1 credit each. Batch: 0.5 credit for each address. | Yes | "we do not restrict you from storing results". Keep the attribution with the stored object. |
| MapTiler | In the Free plan: 100,000 requests each month | Batch: 50 queries for each call. Service stops at the plan limit. | Yes (a parameter) | The page does not say. |
| US Census geocoder | Free. No key. | Batch: "10,000 records per batch file". The page states no rate limit. | No | The page does not say. |
| Stadia Maps | In the Free plan: 200,000 credits each month | Autocomplete v2: 1 credit. Forward and reverse: 20 credits each. | Yes | Not verified |
| Mapbox | Temporary: 100,000 requests free each month. Permanent: 5.00 USD for each 1,000, no free quantity. | 1,000 requests each minute | Yes | "Temporary results are not allowed to be cached". Only permanent results can be stored. |

Notes:

- **Nominatim policy.** The policy forbids autocomplete and "systematic queries". It also forbids scripts that use more than one thread or more than one machine.
- **Census geocoder.** It "requires a structure address". It does not find place names or venues. It covers the United States, Puerto Rico and the Island Areas.
- **Photon public server.** The page says: "We do not guarantee for the availability and usage might be subject of change in the future."
- **Photon self-hosted.** The RAM recommendation is more than the 15 GB in the server. GraphHopper publishes dumps for selected countries. I did not verify the size of a United States dump.
- **Geoapify.** The Free plan permits commercial use. It makes a "Powered by Geoapify" link necessary. The 59 USD plan is more than the budget.
- **Mapbox.** This app stores coordinates in the database. The temporary geocoder is thus not permitted for this app.
- **Requests from the home IP address.** Backend geocoder calls leave from the home IP address. A cache and a rate limit keep the volume low.

Result for this app:

1. Use the Census geocoder for street addresses. Use the batch endpoint for large sets.
2. Use the Photon public server for autocomplete and for venue names. This code is already in the app.
3. Store each result in the database. Do not send the same query two times.
4. Limit the backend to one geocoder request each second.
5. Remove the Nominatim calls. The reverse lookup can use boundary polygons in PostGIS. The repository already loads state polygons (`scout/db/states.py`). This step is a design proposal. I did not verify a source for city polygons.
6. Fallback: the Geoapify free plan for autocomplete, place search and reverse lookup.

## 7. Question 5: isochrones and travel times

| Service | Price | Limits | Fit |
|---|---|---|---|
| Valhalla, self-hosted | Free software (MIT). Docker images. | Your own hardware | Needs a fourth container. I did not find the RAM and disk numbers. |
| Valhalla demo server (FOSSGIS) | Free | Fair-use policy. Value in the 2021 announcement: "1 call/user/sec". A maintainer wrote in September 2026: "Service limits are a lot stricter now." | Not for an app. The maintainers wrote that it "won't be usable for any production service". |
| openrouteservice (HeiGIT) | Free plan with an API key | Isochrones: 5 locations, 10 intervals, 1 hour for driving, 120 km. Directions: 2,000 requests each day and 40 each minute. | Possible. I did not find the isochrone quota at a primary source. |
| Mapbox Isochrone API | 100,000 requests free each month. Then 2.00 USD for each 1,000. | 300 requests each minute. 4 contours. 60 minutes. 100 km. One coordinate for each request. | Possible. Needs an account and a token. |
| Stadia Maps (Valhalla) | 20 credits for each isochrone request. Free plan: 200,000 credits each month. | Free plan is for non-commercial use | Possible |
| Geoapify isoline API | "1 credit counted for each 5 minutes of isochrone". Free plan: 3,000 credits each day. | 5 requests each second | Possible. A 30-minute isochrone costs 6 credits. |

Notes:

- **openrouteservice moved.** HeiGIT deprecated `api.openrouteservice.org` on 2026-04-28. The new base is `api.heigit.org/openrouteservice/v2/`. The announcement gives 2026-11-02 to 2026-11-06 as the last stop date for the old host.
- Third-party pages give 500 isochrone requests each day for the free plan. I did not verify this number.
- **Mapbox** has a traffic profile (`mapbox/driving-traffic`). I did not verify the Mapbox terms for storage of isochrone polygons.
- **Matrix requests.** Mapbox gives 100,000 matrix elements free each month. Stadia Maps counts 10 credits for each matrix element.

Result for this app:

1. The current code has no isochrone function. The owner removes the route planner. No travel-time service is necessary at the start.
2. A low-cost design for drive-time bands (design proposal): request a small number of isochrone polygons, store them in PostGIS, and tag each listing with `ST_Contains`. This design needs tens of requests, not thousands.
3. If the owner wants this function, use the Geoapify isoline API on the free plan. The same key is the geocoder fallback.
4. Fallback: the Mapbox Isochrone API.
5. Do not use the FOSSGIS demo server or the OSRM demo server from the app.

## 8. Question 6: frontend stack

### 8.1 Facts

| Stack | Versions on 2026-11-14 | MapLibre wrapper | Build output |
|---|---|---|---|
| Vanilla JavaScript (current) | No framework. `app.js` has 2,490 lines in one file. | None necessary | No build step |
| SvelteKit | Svelte 5.57.3, SvelteKit 3.2.0, Vite 8.3.8 | svelte-maplibre-gl 2.2.1, svelte-maplibre 2.0.1 | Static files with `adapter-static` and a fallback page |
| React + Vite | React 19.3.1, Vite 8.3.8 | react-map-gl 8.1.3, @vis.gl/react-maplibre 8.1.3 | Static files |
| Vue + Vite | Vue 3.5.45, Vite 8.3.8 | @indoorequal/vue-maplibre-gl 9.0.1, vue-maplibre-gl 5.6.1 | Static files |

- MapLibre GL JS 6.18.0 is from 2026-11-11. The licence is BSD-3-Clause. It works with no framework.
- Each stack makes static files. FastAPI can serve them at `/ui` as it does now. No stack adds a container.
- **Capacitor** 8.6.2 is from 2026-11-12. The documentation says that it "can be dropped into any existing modern JavaScript project".
- Capacitor supports iOS 15 and later. It needs Xcode 26.0 or later.
- Phone support does not decide the framework. Capacitor wraps each of the four stacks.
- The SvelteKit documentation warns that single-page mode is bad for search engines and for the first load. A private app behind a login has no search-engine need.
- The MapLibre geolocation control needs HTTPS. It has a `trackUserLocation` mode that monitors the position continuously.
- Vite needs one line to configure the MapLibre worker. The OpenFreeMap guide shows this line.

### 8.2 Assessment

Each line in this table is an assessment, not a measured fact.

| Stack | For a solo developer | For a map-first SPA |
|---|---|---|
| Vanilla JavaScript | No tools. The developer writes each DOM update manually. The current single file shows the result. | MapLibre works directly. State for filters, lists and the map stays manual. |
| SvelteKit | The least code for each screen. It includes routes, state and scoped CSS. One build tool. | Reactive state connects the filters, the map and the list with little code. |
| React + Vite | The largest set of components and examples. The developer must select a router and a state library. More code for each screen. | Mature map wrappers. Glide Data Grid and the AG Grid React package fit here. |
| Vue + Vite | Between Svelte and React for code volume. The developer adds a router and a store. | Good wrappers. AG Grid has a Vue package. |

### 8.3 Result for this app

- **Recommended: SvelteKit in single-page mode.** Use `adapter-static`, Vite and TypeScript. Use MapLibre GL JS directly or through svelte-maplibre-gl.
- **Fallback: React + Vite.** Select it if the owner wants a component that exists only for React.
- Do not continue with one vanilla JavaScript file.
- Put the "nearest listings" logic in a module with no DOM code. The web map and each phone screen can then use the same logic.

## 9. Question 7: data grid for the raw table explorer

The largest table has 626,060 rows (`listing_snapshots`). The grid must load pages from the server.

| Grid | Version and date | Licence | Framework | Inline edit | Server-side paging | Notes |
|---|---|---|---|---|---|---|
| Tabulator | 6.7.1, 2026-10-22 | MIT | Plain JavaScript. Guides for Vue, React, Angular and Svelte. | Yes, with validation | Yes: `sortMode: "remote"`, `filterMode: "remote"`, `progressiveLoad: "scroll"` | Clipboard, undo and redo, CSV and XLSX download, frozen columns. All free. |
| AG Grid Community | 36.3.0, 2026-11-04 | MIT | Plain JavaScript, React, Vue | Yes: `editable: true` on a column | Yes: the Infinite row model | Clipboard, range selection, Excel export, row groups and the Server-Side row model are Enterprise only. |
| TanStack Table | 9.3.1, 2026-10-12 | MIT | Adapters for React, Svelte, Vue and others | You write the editor | You write it | Headless. It supplies no markup, no styles and no cell editor. |
| Glide Data Grid | 6.0.3, 2024-02-03 | MIT | React 16 or later only | Yes: "Editing is built in." | You supply the rows through a callback | Canvas grid. "It scales to millions of rows." The latest npm release is from February 2024. |

- The AG Grid page does not show the Enterprise price. The price needs a configuration step in the online store.
- Glide Data Grid needs three peer packages: lodash, marked and react-responsive-carousel.
- The `react-tabulator` wrapper is from 2024-08. Its peer range stops at React 17. Use Tabulator directly in a React app.

Result for this app:

- **Recommended: Tabulator.** It has each necessary function in the free version. It works in each of the four frontend stacks.
- **Fallback: AG Grid Community.** It has inline edit and server paging. It does not have clipboard paste in the free version.
- TanStack Table needs the most code. Glide Data Grid forces React.

## 10. Question 9: recommendation

### 10.1 Map stack (adds no container)

| Part | Recommended | Fallback |
|---|---|---|
| Map library | MapLibre GL JS 6 | None necessary |
| Basemap | OpenFreeMap public instance, Liberty style | PMTiles file for Utah and Idaho (953 MB) in the app container or on Cloudflare R2 |
| Point layers | GeoJSON from FastAPI, MapLibre clusters, `heatmap` layer | `ST_AsMVT` tile route in the FastAPI app |
| Address geocoder | US Census geocoder | Geoapify free plan |
| Place names and autocomplete | Photon public server, with a database cache | Geoapify free plan |
| Reverse lookup | Boundary polygons in PostGIS (design proposal) | Geoapify free plan |
| Isochrones | None at the start | Geoapify isoline API, then the Mapbox Isochrone API |

Reasons:

1. The cost is 0 USD each month.
2. The primary stack needs no vendor account and no key.
3. MapLibre draws vector tiles with WebGL. The map can rotate, and the layers have native clusters and a native heat layer.
4. The basemap is one style URL in the configuration. The fallback changes this URL and adds the `pmtiles` protocol.
5. OpenFreeMap can stop without notice. The fallback file removes this risk. Keep one extract on disk from the start.
6. The server sends no tile requests. The home IP address receives no new load from the basemap.

### 10.2 Frontend stack (adds no container)

| Part | Recommended | Fallback |
|---|---|---|
| Framework | SvelteKit in single-page mode (`adapter-static`), Vite, TypeScript | React + Vite |
| Map component | MapLibre GL JS directly, or svelte-maplibre-gl | react-map-gl |
| Data grid | Tabulator 6 | AG Grid Community |
| Phone apps | Capacitor 8 around the same build | The same |
| Hosting | FastAPI serves the static build at `/ui` | The same |

### 10.3 Costs

| Item | Cost each month |
|---|---|
| Basemap tiles | 0 USD |
| Point layers | 0 USD |
| Geocoder | 0 USD |
| Isochrones (optional) | 0 USD |
| Frontend libraries and data grid | 0 USD |
| **Total** | **0 USD** |

No option in the recommendation costs more than the budget. These paid steps are not necessary:

- MapTiler Flex: 30 USD each month.
- Stadia Maps Starter: 20 USD each month.
- Geoapify API 10: 59 USD each month. FLAG: more than the budget.
- AG Grid Enterprise: the page does not show the price.

## 11. Open questions

1. Does MapLibre GL JS 6 run correctly in the Android WebView and in the iPhone web view of Capacitor? Test it on the two phones.
2. Which font files and sprite files does the Protomaps style need, and where does the rebuild host them?
3. Does Cloudflare R2 need a payment card for the free quantity? I did not verify this.
4. Does the Photon public server accept direct browser requests (CORS)? The current code calls it through the backend.
5. How many points do the new place types add? The count decides between GeoJSON and `ST_AsMVT`.
6. Does the owner want drive-time bands? If not, the rebuild needs no isochrone service.
7. What is the current isochrone quota of the openrouteservice free plan? The plan page did not load.
8. How much RAM and disk space does a Valhalla server need for Utah and Idaho? I did not find a number.
9. Does the Geoapify storage statement also apply to isoline polygons? The statement is on the geocoder page.
10. Can a car screen show a MapLibre map? This question belongs to the mobile report.

## 12. Sources

### Repository files

- `scout/backend/app/web/index.html` (lines 13, 131, 143, 490)
- `scout/backend/app/web/app.js` (lines 426, 939-1250, 1255-1275, 1587-1654)
- `scout/backend/app/geocode.py`
- `scout/backend/app/routers/meta.py` (lines 54-62)
- `scout/backend/app/routers/listings.py` (lines 61-62, 72, 125)
- `scout/backend/app/scheduler.py` (line 364)
- `scout/db/schema.sql` (lines 16, 29)
- `scout/db/states.py`
- `scout/backend/requirements.txt` (FastAPI 0.137.1)
- `docs/rebuild/research/listing-apis.md` (planning number of 11,000 listings)

### Basemap tiles

- OpenFreeMap: https://openfreemap.org/
- OpenFreeMap quick start: https://openfreemap.org/quick_start/
- OpenFreeMap terms: https://openfreemap.org/tos/
- Protomaps downloads: https://docs.protomaps.com/basemaps/downloads
- Protomaps start guide: https://docs.protomaps.com/guide/getting-started
- PMTiles CLI: https://docs.protomaps.com/pmtiles/cli
- PMTiles cloud storage: https://docs.protomaps.com/pmtiles/cloud-storage
- PMTiles for MapLibre: https://docs.protomaps.com/pmtiles/maplibre
- Protomaps build list: https://build-metadata.protomaps.dev/builds.json
- Protomaps hosted API: https://protomaps.com/api
- Cloudflare R2 prices: https://developers.cloudflare.com/r2/pricing/
- MapTiler prices: https://www.maptiler.com/cloud/pricing/
- MapTiler sessions and requests: https://docs.maptiler.com/guides/maps-apis/maps-platform/what-is-map-session-in-maptiler-cloud/
- Stadia Maps prices: https://stadiamaps.com/pricing/
- Stadia Maps limits: https://docs.stadiamaps.com/limits/
- Stadia Maps authentication: https://docs.stadiamaps.com/authentication/
- Mapbox prices: https://www.mapbox.com/pricing
- Mapbox GL JS licence: https://github.com/mapbox/mapbox-gl-js/blob/main/LICENSE.txt
- OpenStreetMap tile policy: https://operations.osmfoundation.org/policies/tiles/
- Starlette release notes: https://starlette.dev/release-notes/
- FastAPI 0.137.1 metadata: https://pypi.org/pypi/fastapi/0.137.1/json

### Point layers

- MapLibre large data guide: https://maplibre.org/maplibre-gl-js/docs/guides/large-data/
- MapLibre style specification, sources: https://maplibre.org/maplibre-style-spec/sources/
- MapLibre style specification, layers: https://maplibre.org/maplibre-style-spec/layers/
- supercluster: https://github.com/mapbox/supercluster
- PostGIS `ST_AsMVT`: https://postgis.net/docs/ST_AsMVT.html
- Martin: https://maplibre.org/martin/
- Martin function sources: https://maplibre.org/martin/sources-pg-functions/
- Martin repository: https://github.com/maplibre/martin
- pg_tileserv: https://github.com/CrunchyData/pg_tileserv

### Geocoders

- Nominatim policy: https://operations.osmfoundation.org/policies/nominatim/
- Photon public server: https://photon.komoot.io/
- Photon repository: https://github.com/komoot/photon
- Geoapify prices: https://www.geoapify.com/pricing/
- Geoapify credit details: https://www.geoapify.com/pricing-details/
- Geoapify geocoder page: https://www.geoapify.com/geocoding-api/
- Geoapify terms: https://www.geoapify.com/terms-and-conditions/
- MapTiler geocoding API: https://docs.maptiler.com/cloud/api/geocoding/
- Census geocoder API: https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.html
- Mapbox Geocoding API: https://docs.mapbox.com/api/search/geocoding/

### Isochrones and travel times

- Valhalla documentation: https://valhalla.github.io/valhalla/
- Valhalla demo server announcement: https://github.com/valhalla/valhalla/discussions/3373
- openrouteservice API restrictions: https://giscience.github.io/openrouteservice/hosted-api-restrictions
- openrouteservice questions and answers: https://giscience.github.io/openrouteservice/frequently-asked-questions
- openrouteservice host change: https://ask.openrouteservice.org/t/deprecating-api-openrouteservice-org-in-favour-of-api-heigit-org/7912
- Mapbox Isochrone API: https://docs.mapbox.com/api/navigation/isochrone/

### Frontend and data grid

- MapLibre GL JS repository: https://github.com/maplibre/maplibre-gl-js
- MapLibre geolocation control: https://maplibre.org/maplibre-gl-js/docs/API/classes/GeolocateControl/
- SvelteKit single-page apps: https://svelte.dev/docs/kit/single-page-apps
- svelte-maplibre-gl: https://github.com/MIERUNE/svelte-maplibre-gl
- Capacitor: https://capacitorjs.com/docs
- Capacitor for iOS: https://capacitorjs.com/docs/ios
- Tabulator: https://tabulator.info/
- Tabulator framework guides: https://tabulator.info/docs/6.3/frameworks
- Tabulator data loading: https://tabulator.info/docs/6.3/data
- AG Grid editions: https://www.ag-grid.com/javascript-data-grid/community-vs-enterprise/
- AG Grid row models: https://www.ag-grid.com/javascript-data-grid/row-models/
- AG Grid cell editing: https://www.ag-grid.com/javascript-data-grid/cell-editing/
- AG Grid licence and price page: https://www.ag-grid.com/license-pricing/
- TanStack Table: https://tanstack.com/table/latest
- Glide Data Grid: https://github.com/glideapps/glide-data-grid
- npm registry (versions and dates): https://registry.npmjs.org/

## Verification

Verification date: 2026-11-14. A second agent did this check. The agent tried to prove that each claim is wrong.

### Method and limits

- I read each primary source again on 2026-11-14.
- I searched the repository for the code facts.
- I ran `pmtiles extract --dry-run` for three boxes against the Protomaps build of 2026-11-14. The command wrote no file.
- I read the version data from the npm registry.
- I sent one test request to each of these endpoints: the OpenFreeMap Liberty style, the Census geocoder and the Photon server. Each endpoint answered with HTTP 200.
- Limit: the web search tool had no remaining quantity for this workflow run. One search for OpenFreeMap downtime did not run.
- Replacement for that search: I read the issue list of the OpenFreeMap repository directly.

### Verdicts

| # | Claim (short) | Verdict | Evidence |
|---|---|---|---|
| 1 | The current app uses Leaflet 1.9.4 from unpkg.com, OpenStreetMap raster tiles, custom cluster code and DOM markers. It has no isochrone function. | Confirmed | `scout/backend/app/web/index.html` lines 13 and 490. `scout/backend/app/web/app.js` lines 946, 1256, 1084, 1088-1116 and 1133-1149. |
| 2 | The OpenFreeMap public instance is free, with no request limit, no registration and no key. It permits commercial use. | Confirmed | https://openfreemap.org/ |
| 3 | OpenFreeMap gives no SLA. Its terms (2026-10-14) say that the service can stop without notice. | Confirmed | https://openfreemap.org/tos/ |
| 4 | PMTiles extract sizes: Utah and Idaho 953 MB, Wasatch Front 78 MB, Boise 34 MB. | Confirmed (measured again) | https://build-metadata.protomaps.dev/builds.json and a new dry-run against `https://build.protomaps.com/20261114.pmtiles` |
| 5 | Cloudflare R2 free quantity: 10 GB, 1 million Class A operations, 10 million Class B operations. Egress is free. | Confirmed | https://developers.cloudflare.com/r2/pricing/ |
| 6 | Free plans: MapTiler 100,000 requests (Flex 30 USD), Stadia Maps 200,000 credits (Starter 20 USD), Mapbox 50,000 map loads. | Confirmed | https://www.maptiler.com/cloud/pricing/ , https://stadiamaps.com/pricing/ , https://www.mapbox.com/pricing |
| 7 | MapLibre has the cluster option only on the GeoJSON source. | Confirmed | https://maplibre.org/maplibre-style-spec/sources/ |
| 8 | PostGIS has `ST_AsMVT` from version 2.4.0. Martin and pg_tileserv are separate server processes. | Confirmed | https://postgis.net/docs/ST_AsMVT.html , https://maplibre.org/martin/ , https://github.com/CrunchyData/pg_tileserv |
| 9 | Nominatim: an absolute maximum of 1 request each second. No autocomplete. No systematic queries. | Confirmed | https://operations.osmfoundation.org/policies/nominatim/ |
| 10 | Mapbox temporary results cannot be stored. Permanent geocoding costs 5.00 USD for each 1,000 requests with no free quantity. Geoapify permits storage and gives 3,000 credits each day. | Confirmed | https://docs.mapbox.com/api/search/geocoding/ , https://www.mapbox.com/pricing , https://www.geoapify.com/geocoding-api/ , https://www.geoapify.com/pricing/ |
| 11 | Tabulator has inline edit, remote sort and filter, clipboard and undo in the MIT version. AG Grid keeps clipboard, range selection and the Server-Side row model for Enterprise. | Confirmed | https://tabulator.info/ , https://tabulator.info/docs/6.3/data , https://registry.npmjs.org/tabulator-tables , https://www.ag-grid.com/javascript-data-grid/community-vs-enterprise/ , https://www.ag-grid.com/javascript-data-grid/clipboard/ |
| 12 | Capacitor works with any modern JavaScript project. Capacitor 8 supports iOS 15 and later and needs Xcode 26.0 or later. | Confirmed | https://capacitorjs.com/docs , https://capacitorjs.com/docs/ios |

### Notes for each verdict

- **Claim 1.** The repository contains the word "Valhalla" only in comments and documents about the route planner. No code calls an isochrone service.
- **Claim 2.** The limit statement has one exception. An offline download can have a maximum of 3,000 tiles or 50 MB, with a maximum of 4 parallel requests.
- **Claim 3.** The home page says: "At the moment, I don't offer SLA guarantees or personalized support."
- **Claim 4.** The new dry-run gave 78 MB, 34 MB and 953 MB. The build `20261114.pmtiles` has 139,488,191,421 bytes. The CLI page does not state these sizes.
- **Claim 5.** The free quantity applies only to Standard storage. It does not apply to Infrequent Access storage.
- **Claim 6.** The statement "cover two users" uses the estimate of 45,000 requests each month from section 4.1. The MapTiler page says that the Free plan service "will pause until the next month".
- **Claim 7.** The vector source lists no `cluster` property. The statement about SQL groups is an inference from that fact.
- **Claim 10.** Mapbox permanent geocoding needs a credit card in the account. Geoapify says that the attribution must stay with the stored object.
- **Claim 11.** AG Grid Community permits a copy of selected cell text with `enableCellTextSelection`. It has no paste function. The Infinite row model is in the Community version.
- **Claim 11.** The Tabulator home page shows version 6.6.1. The npm registry and the GitHub release list show 6.7.1 from 2026-10-22.

### Added facts that the report does not contain

1. **OpenFreeMap incident in 2026.** Issues 112, 113 and 114 of the OpenFreeMap repository report HTTP 403 errors on 2026-05-23. The maintainer wrote "Should be fixed now" and the issue closed on 2026-05-24. The thread gives no cause. Source: https://github.com/hyperknot/openfreemap/issues/114
2. **MapLibre GL JS 6 conditions.** The release notes of version 6.0.0 say that the package is ESM-only and that WebGL2 is necessary. Source: https://github.com/maplibre/maplibre-gl-js/releases/tag/v6.0.0
3. **The fallback needs a second style.** OpenFreeMap tiles use the OpenMapTiles schema with a maximum zoom of 14. The Protomaps tileset uses a different schema that comes from Tilezen. The Liberty style thus cannot draw the Protomaps file. Sources: https://tiles.openfreemap.org/planet and https://docs.protomaps.com/basemaps/layers
4. **Base path and Capacitor.** The SvelteKit documentation says that a fallback page always uses absolute asset paths. Capacitor loads local files from the root of `capacitor://localhost` (iOS) and `https://localhost` (Android). A build with the base path `/ui` thus probably does not load in the phone apps. I did not test this. Sources: https://svelte.dev/docs/kit/configuration and https://capacitorjs.com/docs/config
5. **API origin in the phone apps.** The phone app loads its files from a different origin than the API. The FastAPI app must then permit these origins with CORS. This is an inference. I did not test it.
6. **Photon and CORS.** The Photon public server sends the header `Access-Control-Allow-Origin: *`. A browser can thus call it directly. This answers open question 4.

### Result

The recommendation stays correct. Each of the 12 claims is confirmed. The total cost stays at 0 USD each month. No part adds a container.

Apply these adjustments in the plan:

1. Prepare the fallback basemap as a tested second style, with its font files and sprite files. The change is more than one URL.
2. Keep the PMTiles extract on disk from the start. The incident of 2026-05-23 shows that the OpenFreeMap risk is real.
3. Serve the SPA at the site root, or make a second build with an empty base path for Capacitor.
4. Test MapLibre GL JS 6 in the two phone web views before other map work. WebGL2 is necessary.
