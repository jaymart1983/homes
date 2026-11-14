# Subsystem design: listing report on request and amenity clusters on the map

- Date: 2026-11-14. Status: design. This document changes no code.
- Scope: one "Area report" for a listing (permits on the house, activity nearby, plans, official parcel data), and the amenity cluster rule on the map (restaurants, coffee shops, wine bars, breweries).
- Areas: all of Salt Lake County, the city of Lehi, and the Boise area (Ada County, with southeast Boise as a separate UI area).
- Inputs: `research/nearby-activity.md`, `research/parcel-gis.md`, `research/amenity-clusters.md` (each with its Verification section), `research/local-records.md`, `research/home-insurance.md`, `research/poi.md`, `research/realtyapi-test.md`, `research/slc.md`, `research/boise-compare.md`, `design/subsystem-property-context.md`, `design/subsystem-listings.md`, `design/proposal-data-first.md`.
- Where a verifier corrected a fact, this design uses the corrected fact.
- "Estimate" marks a value that nobody measured. "Design value" marks a value that this design selects without a source.
- Live checks by this design on 2026-11-14 (read-only, public government GIS): `maps.slc.gov` 2 requests, `services1.arcgis.com` 9 requests, `apps.saltlakecounty.gov` 4 requests. The results are marked "measured by this design".
- Live checks by the revision on 2026-11-14 (read-only): `gisp.itd.idaho.gov` 5 requests, `services1.arcgis.com` 6 requests, `apps.saltlakecounty.gov` 4 requests. The results are marked "measured by the revision".
- Revision 2 (2026-11-14) applies the results of two critics (accuracy and feasibility).

**Decision**

- **Selected route:** one `area_report` job in the existing `worker` container. A button on the listing or an MCP call creates a full job. A new favorite creates a small job: permits on the house and the parcel lookup that it needs. The job sends live point queries to free government ArcGIS services and stores the result in PostGIS. The amenity clusters use the monthly Overture places load, OSM closure tags, a manual "closed" mark and a yearly import of residential parcel points. Cost: 0 USD each month. No new container.
- **Fallback for each failed host:** no scheduled import. In this order:
  1. Retry the live query later with backoff (section 8.4).
  2. Set the layer to `off` and show the agency link in the report.
  - If a bulk read is ever necessary, it runs one time on request, for a box around the one listing. It never runs on a schedule.
  - Parcel facts fall back to UGRC LIR (Utah) and the Ada parcel layer only. Open status adds Foursquare OS Places as a third vote. Cost: 0 USD.
- **The decision is final only after test T-A1** (section 11, AI-12a). The rule in section 8.4 selects the route for each host from the test result.

## 1. Direct answers to the owner statements

1. **Open or closed:** the app stores no ratings. Each place gets one status: open, closed or unknown. The votes are your own mark, then OSM "closed" tags, then Overture `operating_status`. No free source is reliable alone. Overture still said "open" for about 78 % to 81 % of the places that OSM marks as closed (two matches: 21 of 27, 25 of 31).
2. **Cluster rule:** PostGIS finds groups where each place has more places within "1 block". 1 block = 240 m in Salt Lake City, 150 m in other Salt Lake County cities and Lehi, 120 m in Boise (measured street grids).
3. **Your rule is the first preset:** "Your rule" = 3+ open restaurants (fast food included), coffee shops, wine bars or breweries within 1 block, chains included, and 1 or more homes within 1 block of the group. A second preset "Suggested" is stricter: 4+ places, no chains, and a homes-per-acre test. "No chains" and the stricter values are design values, not your request. "3+" alone puts many places in a cluster: Utah 82 % to 89 %, Boise 75 %. Test T-C1 with your wife selects the default.
4. **Listings:** RealtyAPI stays the listing source (`subsystem-listings.md`). This design uses its parcel number (APN) and its coordinates only. The report job never sends a RealtyAPI request.
5. **Permits on the house:** a favorite starts this check. The button and the AI can also start it. It is not a regular job. Only Salt Lake City (open permits from 2021-01-04 to 2025-04-03 only) and Boise (166 high-impact permits, mostly commercial) have machine data. All other cities get a link to the city permit search. **No permit found does not mean no permit. Check the city permit search.** For a typical house in both cities, the machine result is probably empty (estimate).
6. **Activity nearby:** road work, closures, development applications and city or regional plans within 0.25, 0.5 and 1 mile.
   - Ada County: good (ACHD road work, Boise tracker, COMPASS, ITD).
   - Lehi: road closures and encroachment permits only. No application data, and the regional plan layer is from 2021.
   - Salt Lake City and most Salt Lake County cities: weak.
7. **Button:** each listing gets "Area report". The option "Parcel data" adds the lot polygon, values, zoning, future land use, subdivision, lot and block, recorded document numbers, taxing districts and every allowed official attribute.
8. One full report sends 10 to 19 requests to 3 to 6 government hosts (estimate, more when a layer needs pages) and takes about 10 to 25 s (estimate). A favorite sends 1 or 2 requests. Cost: 0 USD each month. No new container.

## 2. Relation to `subsystem-property-context.md`

That design stays valid for tax and insurance. This design keeps its sections 3, 5.4, 6, 8 and 11 without change. The table lists each other part.

| Section of `subsystem-property-context.md` | Effect of this design |
|---|---|
| Decision, "test-gated add-on for permits" (Shovels) | Kept. The Shovels query runs inside the report job, not in a daily batch. |
| 1, item 3 (permits are the weak point) | Kept. Section 3.2 of this design shows the permit data in the report. |
| 2, row "Building permits" (weekly layer pull) | **Replaced.** No regular permit pull. The report queries the permit layers at the listing on request (section 3). |
| 2, row "Assessed value, taxable value, tax rate" | Kept for tax. **Extended:** for Lehi the first source is now the Lehi City layer `Parcels_for_AGOL/51`, with UGRC LIR as the fallback (parcel-gis verification). That layer has `TXBL_CUR_VALUE` and `TOT_CUR_TAXES`. Section 5.4 of that design can use them. This design does not change its tax formula. |
| 2, other rows (flood, wildfire, earthquake, insurance) | Kept. |
| 4.1 coverage for each city | Kept as fact. Section 4 of this design adds activity and plan coverage. |
| 4.2 collector design (`permits_open_layers`, weekly pull, staleness rule) | **Replaced** by the report job (section 3.4). The staleness label moves to `core.gis_layer.state` (section 6.1). |
| 4.3 portal links, `core.permit_portal` | **Extended.** The table becomes `core.city_link` with a `kind` column (permit portal, agendas, general plan, recorder search). |
| 4.4 test T2 (Shovels) | Kept. After a pass, the report job sends the Shovels query, not a daily batch. The cap of 400 credits each month stays. |
| 4.5 cities with no usable source | Kept. Section 12 repeats it. |
| 5.1 sources and queries | **Extended.** The parcel query adds geometry and the fields of section 5.1. Ada: query by APN first, then sort point results by containment and distance. |
| 5.2 field map, `core.parcel` | **Extended** with geometry and lot fields (section 6.3). The tax columns do not change. New tables `core.parcel_district` and `core.parcel_document`. |
| 5.3 join rule and test T1 | Kept. Ada point and buffer results must be sorted by containment, then distance (a 60 m buffer returned 101 parcels in the verification). |
| 7, rule 1 ("A UI tap or an MCP tool never starts a request") | **Replaced.** A tap, a new favorite or an MCP call can create one `area_report` job. The worker sends the requests through the egress module with the limits of section 8. Owner action 1 confirms this change. |
| 7, host table | **Extended** by section 8.1. |
| 10, PC-4 and PC-9 | **Extended** by AI-5 and AI-8a. |
| 10, PC-6b (permit layer connector) | **Replaced** by AI-6. |
| 10, PC-6a, PC-10 | Kept. AI-6 and AI-12a depend on them. |

Changes to `proposal-data-first.md` that this design needs:

- Section 6.2, control 10: add a third exception. A tap, a new favorite or an MCP call can create one `area_report` job with the limits of section 8.2.
- Section 6 (egress): the per-host gap becomes a global lock for each provider (section 8.2, item 13).
- Job queue: add a Procrastinate queue `interactive` with one reserved worker slot (section 3.4).
- Section 3.4: add `'parcel','permit','activity_item','plan_item'` to the `raw.record.entity_type` list.
- Section 3.5: add the columns of section 6.6 to `core.place`, two rows to `core.place_category`, and the columns `block_m` and `is_rule_area` to `core.area`.
- Section 7.1: the `overture_places` connector keeps `permanently_closed` rows of the target categories (with the status), and `osm_places` reads lifecycle tags. The cluster input also depends on the loader filters of section 7.1 of this design (confidence, BrightQuery-only rows, duplicate merge).

## 3. The listing report on request

### 3.1 The UI button

- The listing detail panel gets a section "Area report".
- Button: **Get area report**. Three check boxes: "Permits on this house", "Activity nearby", "Parcel data (official GIS)". All three are on by default.
- Mapping of the check boxes to `core.listing_report.parts`:

  | Check box | `parts` values |
  |---|---|
  | Permits on this house | `house_permit` (always with the primary parcel point query, section 3.4 step 13) |
  | Activity nearby | `activity`, `plan` |
  | Parcel data (official GIS) | `parcel` |

- Radius selector: 0.25, 0.5 or 1 mile. Default 1 mile. The job queries the selected radius. The report groups the result in the 0.25, 0.5 and 1 mile bands inside that radius.
- Status line: "Requested", "Waiting for tomorrow (daily limit)", "Running, 6 of 14 sources", "Done 2026-11-14 10:42", or "Done with 2 failed sources".
- A new favorite (`core.note.is_favorite` changes to true) creates a small job: part `house_permit` only, which includes the primary parcel point query. The hook is in the `core.note` write path of the app. The MCP tool `save_note` uses the same path. It is not a database trigger.
- Activity, plans and the full parcel part run only from the button or MCP.
- A stored report younger than the cache time (section 3.5) opens at once. The button then reads "Refresh". A refresh is possible one time in 24 hours for each listing (design value).
- MCP: the read tool `get_listing_report(listing_id)` returns the stored report. The write tool `request_listing_report(listing_id, parts, radius_mi)` creates the same job. Roles: member and admin. Limit: 10 calls each day for each user (design value). The AI never calls a county or city service directly.

### 3.2 Parts of the report

| Part | Content | Source (section 5) |
|---|---|---|
| Permits on the house | Building permits whose parcel number equals the listing APN, or whose point is inside the parcel polygon. Each row shows number, type, work text, value, dates and status. A "stale source" label shows when the layer state is `stale`. The city permit search link shows on every result, also when the result is empty, with the APN and a copy button. An empty result or a `stale` source shows this text: "No record in this source. This does not prove that no permit exists. Check the city permit search." Shovels results show only after test T2 passes in that area. | SLC building permits (A16), Boise high-impact permits (A13), `core.city_link`, Shovels (test-gated) |
| Permits nearby | Building permits in the radius (Salt Lake City and Boise only). Right-of-way permits: Salt Lake City closures, Lehi encroachments, ACHD RITA permit numbers. | A4, A6, A7, A13, A16 |
| Road construction | State road projects, live closures and roadwork (only with the optional keys), local closures and road projects. Ended items are removed. | A1, A2, A3, A4, A5, A7, A9, A23, A24 |
| Development applications | Boise Development Tracker, COMPASS entitlements (Ada County), Draper approved developments, Salt Lake City petitions (`stale` label). Hearing dates when present. | A10, A12, A15, A22 |
| Plans | Future land use at the listing point, with the general plan link. Regional and local plan projects in the radius: WFRC RTP and TIP, ACHD Five-Year Plan, ITD ITIP, COMPASS TIP, Lehi general plan, MAG roadway (`stale` label). Sorted by start year. Items with a start year of 2031 or earlier (today plus 5 years, design value) show by default. Other items are in a closed group "Long-range (after 2031)". | A8, A9, A11, A14, A17 to A21, A25, P10 |
| Parcel GIS | Parcel polygon on the map. Parcel number, acres, land use, values, taxable value, tax rate, year built, building area, zoning and zoning class, future land use, subdivision, lot, block, legal description, taxing entities (information only), recorded document numbers with links. A drawer "All official attributes" shows every stored attribute of each layer, with its source. | P1 to P16 |
| Links | City agendas, the general plan document, the city permit search, the county recorder search, the UDOT project page for each UDOT `pin`. The app shows links only. It never downloads a PDF or a portal page. | `core.city_link` |
| Source list | Each queried layer with its outcome: ok, empty, error (with the HTTP status), truncated (with the count), cached, off, denied, blocked, budget. The same list is the CHECK of `core.listing_report_layer.outcome`. A `stale` label shows from `core.gis_layer.state`, not as an outcome. A failed layer is visible. It is never hidden. | `core.listing_report_layer` |

Outcome meanings: `cached` = a stored result younger than the cache time. `off` = layer state `off`. `denied` = the egress allowlist refused the URL. `blocked` = HTTP 403 or 429. `budget` = the host daily limit or the per-report host cap is reached. `truncated` = the paging cap of section 3.4 step 7 is reached.

The rule uses `core.plan_item.start_year`. An item with no start year shows by default. The `field_map` maps the RTP `phase` to a start year (Phase 1 = 2023, Phase 2 = 2033, Phase 3 = 2043, estimate from the WFRC phase scheme, confirm at build). ITIP uses `ProgramYear`. TIP uses `forecast_st_yr`. ACHD uses `CNYear`.

### 3.3 Radius settings

- Query radius: the selected value (0.25, 0.5 or 1 mile). Maximum 1 mile (design value).
- Bands: 0 to 0.25 mile, 0.25 to 0.5 mile, 0.5 to 1 mile. PostGIS computes the distance from the listing point to the nearest part of each item geometry.
- Point layers (future land use, zoning, parcel, districts): the job queries the exact listing point only.
- Statewide event feeds (A2, A3): the job reads a statewide cache and filters by distance in PostGIS.
- ArcGIS query form: `geometry=<lon>,<lat>`, `geometryType=esriGeometryPoint`, `inSR=4326`, `spatialRel=esriSpatialRelIntersects`, `distance=<value>`, `units=esriSRUnit_StatuteMile`, `outFields=<allowlist>`, `returnGeometry=true`, `outSR=4326`.
- Line and polygon layers in the radius also send `maxAllowableOffset=0.0001` (about 10 m, design value) and `geometryPrecision=5`. This makes the response smaller. UDOT `Projects_as_Lines` (765 segments within 1 mile in the research) uses this form.
- Measured by this design: `RoadClosures/Active_Road_Closures/MapServer/1` accepts the `distance` parameter (1 record within 1 mile of the test listing, 36 records in total).
- Measured by this design: on `apps.saltlakecounty.gov` `Land/MapServer/1`, a point query with `distance` in meters returned 0 parcels at two points, but an envelope query returned 275 parcels. Do not use `distance` on that host. Use the exact point, the APN, or an envelope.

### 3.4 Request flow

1. The `app` container validates the request and writes one `core.listing_report` row with state `queued` (or `queued_next_day`, section 8.2 item 2). It adds one Procrastinate job to the queue `interactive`. It sends no outbound request.
2. The `worker` takes the job. The queue `interactive` has one reserved worker slot. Long jobs (listing refresh, Overture load, OSM load, yearly B3 import) never use that slot. The worker creates a `jobs.run` row with kind `enrich`.
3. The worker finds the areas of the listing point in `core.area` (the rule areas of section 7.3, the other Ada County cities, and the city for city layers). It sends no request for this step.
4. The worker selects each `core.gis_layer` row whose `area_slugs` contain the listing point and whose `parts` overlap the requested parts (`parts && requested_parts`). It skips layers with state `off`. A layer that serves two parts is selected one time (for example, the Lehi general plan layer P10 serves the parcel part and the plan part).
5. The worker skips each layer whose last result for this listing is younger than the cache time (section 3.5), unless the request is a refresh.
6. The worker sends the requests through `scout.egress`. Requests to different hosts run in parallel. Requests to one host run in sequence with a gap of 2 s or more. The gap is a global lock for each provider in `scout.egress` (a Postgres advisory lock for each host), so two reports at the same time also keep the gap.
7. For each response the worker reads the JSON `error` object. ArcGIS can return an error with HTTP 200. An error becomes a `core.listing_report_layer` row with outcome `error`. When the response has `exceededTransferLimit: true`, the worker sends the next page with `resultOffset`, up to 3 pages for each layer (design value). If more records remain after 3 pages, the outcome is `truncated` and the row records the count of received items. A server that refuses paging (some `maps.slc.gov` MapServer layers refuse `resultRecordCount`) also gives `truncated`.
8. The worker drops each field that is not in the layer allowlist. For layers that need `outFields=*` (only P6), it drops the `strip_fields` before any storage, also before `raw.record`.
9. The worker writes one `raw.record` for each feature (`external_id = <layer key>:<source id>`), with the hash rules of `proposal-data-first.md` section 3.4.
10. The worker maps each feature to a `core.permit`, `core.activity_item`, `core.plan_item` or `core.parcel` row with the `field_map` of its layer.
11. The worker applies the filters of each layer:
    - Remove an item whose end date is before today (ACHD RITA: 116 of 456 "Current Projects" had `FINISH` before 2026-11-14, Lehi closures, SLC closures).
    - UDOT projects: keep the statuses "Under Construction", "Advertised", "Awarded", "Active" and "STIP". Remove the statewide programs (deny list of `pin` values, first entries 18818 and 18819). Group segments by `pin`.
    - COMPASS entitlements: remove the status values "Built", "Denied" and "Withdrawn".
    - Boise Development Tracker: group child records under `ParentRecordID`.
12. The worker computes the distance and the band of each item in PostGIS and writes `core.listing_item_link` rows.
13. Parcel part: the worker follows the matcher of `subsystem-property-context.md` 5.3. APN query first. Then point. Then a 5 m buffer. Point and buffer results are sorted by containment, then by distance. Ada prefers `PROPCODE` R.
    - The part `house_permit` always runs the primary parcel query of the area (P1, P7 or P12) and stores the polygon, also when the part `parcel` is not requested. It does not query the other parcel layers.
    - When `core.listing.parcel_apn` is NULL, the worker uses the point query.
    - The report job never sends a RealtyAPI request. The APN comes only from the stored listing.
14. Permit part: the worker links each building permit whose normalized parcel number equals the parcel `apn_norm`, or whose geometry is inside the parcel polygon, with `relation = 'on_parcel'`. When no permit links, the result is `empty` and the UI shows the text of section 3.2.
15. The worker writes the summary, sets the state to `done`, `partial` (one or more layers failed) or `error` (all failed), and sends `NOTIFY`. The UI updates through the existing event stream.

### 3.5 Time and cache

| Item | Value |
|---|---|
| Requests for one full report | 10 to 19 (estimate, section 8.3). Each layer that needs pages adds up to 2 requests. |
| Requests for one favorite | 1 or 2 (the primary parcel query, plus the permit layer in Salt Lake City and Boise) |
| Time for one report | About 10 to 25 s (estimate), when the `interactive` slot is free. The largest host load is 8 requests on `services1.arcgis.com` for a Salt Lake County listing, at a gap of 2 s. Paging adds 2 s or more for each extra page. Measured single queries took 0.15 to 0.65 s. The SLC parcel layer took 2.4 to 2.7 s. |
| Cache time, parcel part | 30 days (design value from `parcel-gis.md`) |
| Cache time, activity and plans | 7 days (design value) |
| Cache time, house permits | 30 days (design value) |
| Statewide event cache (A2, A3) | 15 minutes. The worker reads the feed only when a report needs it and the cache is older. No regular poll. |

### 3.6 What the app stores

- One `core.listing_report` row for each request, and one `core.listing_report_layer` row for each queried layer (outcome, HTTP status, error text, item count, time).
- One `raw.record` for each feature, with the allowlisted attributes only.
- Canonical rows: `core.permit`, `core.activity_item`, `core.plan_item`, `core.parcel`, `core.parcel_district`, `core.parcel_document`.
- Link rows: `core.listing_item_link` (listing, item, report, relation, distance, band).
- The app stores no owner name, owner mail address, "care of" name, applicant name, contact name, phone, e-mail or staff name. A unit test checks each allowlist (AI-2).
- The app stores no PDF, no plat image and no portal page. It stores links.
- Size: under 20 KB for each parcel with its polygon (parcel-gis estimate). Activity items are shared between listings. Estimate: under 50 MB each year for fewer than 100 reports each month.

## 4. Coverage for each area

Legend:

- **API**: a machine query with location. The report uses it.
- **API (stale)**: a machine query works, but the newest record is old. The report labels it.
- **Download**: a file. The report does not use it.
- **Portal only**: a search page for a person. The report shows a link.
- **PDF only**: documents. The report shows a link.
- **None**: no source found.

| Data | Salt Lake City | Other Salt Lake County cities | Lehi | Boise | Other Ada County cities |
|---|---|---|---|---|---|
| Building permits on the house | API: open permits from 2021-01-04 to 2025-04-03 only. Finished permits are not in the layer. Portal. | Portal only. Herriman and Millcreek: none found. | Portal only | API: high-impact permits only, mostly commercial. Most houses: none. Download (PDF or Excel reports). Portal. | Portal only (Meridian). Eagle and Star: contractor login. Kuna, Garden City, unincorporated: none found. |
| Building permits nearby | API (stale) | None | None | API (high-impact only) | None |
| Right-of-way permits nearby | API (`Active_Road_Closures`, 36 records) | None found | API (encroachments, 267 records) | API (ACHD RITA `PERMITNO`) | API (ACHD RITA `PERMITNO`) |
| State road projects | API (UDOT Projects) | API (UDOT Projects) | API (UDOT Projects) | API (ITD ITIP) | API (ITD ITIP) |
| Live closures, state system | API (UDOT Traffic, key) | API (UDOT Traffic, key) | API (UDOT Traffic, key) | API (Idaho 511, key) | API (Idaho 511, key) |
| Local road work and closures | API (`Active_Road_Closures`) | Portal only. API in South Jordan and Millcreek (capital projects). | API (closures, encroachments) | API (ACHD RITA) | API (ACHD RITA) |
| Development applications | API (stale: newest application 2025-11-05). Portal and open-house page. | Portal or PDF only. Draper: API (approved developments only). | Portal or PDF only (agendas). Recorded subdivisions: API. | API (Development Tracker, COMPASS) | API (COMPASS). Eagle newest 2026-06-17, unincorporated Ada newest 2026-06-25. |
| Regional plans (RTP, TIP) | API (WFRC) | API (WFRC) | API (stale: MAG layer from 2021). UDOT Projects covers state roads. | API (COMPASS TIP). Long-range plan: PDF only. | Same as Boise |
| Local capital plans | None used. The city CIP layers are from 2020 to 2022 and are `off`. | API in South Jordan and Millcreek. Others: portal or PDF only. | PDF only | API (ACHD Five-Year Plan) | API (ACHD Five-Year Plan) |
| Future land use and general plan | API (WFRC FLU). No plan link in the layer. The app links the city plan page. | API (WFRC FLU with a plan link). 36 of 51 unincorporated polygons and 4 of 23 Herriman polygons have no link. | API (Lehi general plan, WFRC FLU) | API (Boise FLU) | API for Meridian, Eagle, Star and Garden City (fields not examined). Kuna: none found. `Ada_County_Future_Land_Use` may cover unincorporated land only (not verified). |
| Parcel polygon and facts | API (county, UGRC, city) | API (county, UGRC) | API (Lehi City layer 51, UGRC LIR fallback) | API (Ada parcels) | API (Ada parcels) |
| Zoning | API (county Zones, city parcel layer) | API (county Zones) | API (Lehi zoning) | API (Ada parcels `ZONING`) | API (Ada parcels `ZONING`) |
| Recorded documents and plats | Index free (portal). Images: 5 USD for a 24-hour login. Book-page numbers: API. | Same as Salt Lake City | Images free (portal link). Vesting document: API. | Index free (portal). Copies 1 USD each page. Plat instrument number: API. Plat files: Assessor MaxView files (not verified). | Same as Boise |
| Agendas | PDF only | PDF only | PDF only | PDF only (the tracker has hearing dates for 14 of 984 records) | PDF only |

## 5. Source list

- "Not verified" marks a row where a layer id or a field name is not confirmed. `core.gis_layer.url` must end with a numeric layer id. AI-2 reads the layer metadata of each seeded row one time and confirms each `out_fields` entry before the row becomes `active`.
- `core.gis_layer.parts` of each row: P rows serve `parcel`. P1, P7 and P12 also serve `house_permit`. P10, A14, A20 and A25 serve `parcel` and `plan`. A13 and A16 serve `house_permit` and `activity`. Other A rows serve `activity` or `plan`.

### 5.1 Parcel part (P)

| Key | Service URL | Fields to request (no owner fields) | Update | Terms |
|---|---|---|---|---|
| P1 `slco_parcels` | https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1 | `parcel_id`, `parcel_acres`, `property_type`, `lot_use`, `tax_year`, `total_full_mkt`, `full_mkt_total_land`, `full_mkt_total_bldg`, `taxable_value`, `tax_rate`, `tax_dist`, `year_built`, `total_sq_ft`, `abv_grnd_sf`, `num_housing_units`, `neighborhood_code`, `parent_parcel`, `last_vesting`, `date_created`. Polygon. | Tax year 2026 in the data. Interval not stated. | Assessor disclaimer: information only, no resale, no sublicense, no commercial reproduction. |
| P2 `slco_legal` | https://apps.saltlakecounty.gov/slcogis/rest/services/Recorder/ParcelLegalDesciptions/MapServer/0 | `parcel_id`, `LegalDescription` (free text. The app parses lot, block and book-page.) | Not stated | Same as P1 |
| P3 `slco_zones` | https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/7 | Zone code, general class, authority link, ordinance link (field names from `parcel-gis.md` 4.2: `municipal_`, `regional_c`) | Not stated. Date field is a 1900 placeholder. | Same as P1 |
| P4 `ugrc_lir_slco` | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_SaltLake_LIR/FeatureServer/0 | `PARCEL_ID`, `SUBDIV_NAME`, `EFFBUILT_YR`, `CONST_MATERIAL`, `FLOORS_CNT`, `PRIMARY_RES`, `PROP_CLASS`, `HOUSE_CNT` | Yearly. `CURRENT_ASOF` 2026-09-29. | CC BY 4.0. Credit "UGRC SGID". |
| P5 `ugrc_tax_entities` | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/economy_tax_entities_2026/FeatureServer/0 | Entity name, type, `ENT_RATE`. **Information only.** The sum (0.010237) does not equal the county rate (0.009611). | Yearly | CC BY 4.0 |
| P6 `slc_parcels` | https://maps.slc.gov/server/rest/services/Accela/AccelaPermit/FeatureServer/0 | `outFields=*` (an explicit list failed with error 400). Keep `PARCEL_PIN`, `UNIT`, `ZONING`, `OVERLAYS`, `OVDIST1` to `OVDIST4`, `Landmark_Site`, `FP100YR`, `WUI`, `COMCOUNCIL`, `CITYCOUNCIL`, `PLAN_AREA`, `CPP_AREA`, `SUBDIVISION`, `BLOCK`, `Lot`, `LEGAL_DESC`, `ModDate`. Strip `OWN_*` before storage. | `ModDate` 2026-10-01 in the test | No license text found |
| P7 `lehi_parcels` | https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Parcels_for_AGOL/FeatureServer/51 | `PARCELID` or `PARCEL_NO` (parcel id, critic check 2026-11-14. AI-5 selects the one that equals the APN), `TXBL_CUR_VALUE`, `TOT_CUR_TAXES`, `YEARBLT_RES`, `GLA_RES`, `GLA_BEDROOMS_RES`, `BATHROOMS_RES`, `VESTING_DOC`, `BOOK_PAGE`, `LEGAL_DESCR`, `SUB_NAME`, `ASMT_YEAR`, `PROP_TYPE`, `TOTAL_UNIT_COUNT`, `UNIT_COUNT_1`. Never request `OWNER_NAME`, `CARE_NAME`, `OWN_*`. | Last data edit 2026-11-14. 35,732 parcels. | License not checked. Layer copyright text empty. Personal use. |
| P8 `ugrc_lir_utah` (Lehi fallback) | https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0 | `PARCEL_ID`, `PARCEL_ACRES`, `TOTAL_MKT_VALUE`, `LAND_MKT_VALUE`, `PROP_CLASS`, `PRIMARY_RES`, `BUILT_YR`, `BLDG_SQFT`, `SUBDIV_NAME`, `TAX_DISTRICT`, `HOUSE_CNT`, `CURRENT_ASOF` | Yearly. `CURRENT_ASOF` 2026-09-30. | CC BY 4.0 |
| P9 `lehi_zoning` | https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_Zoning/FeatureServer/0 | `Zone` | Last edit 2026-04-16 | License field empty |
| P10 `lehi_general_plan` | https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_General_Plan/FeatureServer/0 | `Code`, `Descriptio`, `Acres`, `Link` | Last edit 2026-04-16 | License field empty |
| P11 `lehi_subdivisions` | https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Lehi_Subdivisions/FeatureServer/0 | `Name`, `Acres`, `Effective_`, `Type` | Last edit 2026-04-16 | License field empty |
| P12 `ada_parcels` | https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5 | `PARCEL`, `PROPYEAR`, `PROPCODE`, `ZONING`, `CODEAREA`, `TOTALVALUE`, `HOMEEXEMPT` (negative number), `ACRES`, `SUBNM`, `LEGAL1` to `LEGAL5`, `SECTION`. Trim trailing spaces. | Last edit 2026-11-09. Assessor: second and last Wednesday of each month. | Item license CC0. Assessor page: "Do not re-distribute this record." |
| P13 `ada_subdivisions` | https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Subdivisions/FeatureServer/6 | Name, `Instrument` (98.8 % filled), `RecordedDate`, `RecorderPage`, `InitialTaxYear` | Not stated | Ada County organization. License not read. |
| P14 `ada_school_zones` | https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Ada_County_School_Zones/FeatureServer/0 | District name (no attendance school) | Not stated | Not read |
| P15 `ada_districts` | Ada County organization: `Fire_Districts` (layer id not verified), `Sewer_and_Water_Districts/FeatureServer/11` | District name and type (field names not verified) | Not stated | Not read |
| P16 future land use at the point | A14 (Boise), A25 (other Ada cities), P10 (Lehi), A20 (Salt Lake County) | See the activity rows | | |

### 5.2 Activity and plan parts (A)

| Key | Service URL | Fields to request | Update (last date seen) | Terms |
|---|---|---|---|---|
| A1 `udot_projects` | https://services.arcgis.com/pA2nEVnB6tquxgOW/arcgis/rest/services/Projects_as_Lines/FeatureServer/0 | `pin`, `pin_desc`, `public_desc`, `pin_stat_nm`, `proj_typ_nm`, `forecast_st_yr`, `projected_start_date`, `est_compl_dat`, `substantially_complete_date`, `project_value`, `cnty_name`, `route_id`. Never the contact fields. | Daily (data edit 2026-11-14) | Not read |
| A2 `udot_events` (optional) | https://www.udottraffic.utah.gov/api/v2/get/event | `ID`, `RoadwayName`, `Description`, `StartDate`, `PlannedEndDate`, `LastUpdated`, `Latitude`, `Longitude`, `EventType`, `EventCategory`, `IsFullClosure`, `LanesAffected`, `EncodedPolyline` | Live. Free key. "Ten calls every 60 seconds." | Not read. Owner action 3. |
| A3 `idaho511_events` (optional) | https://511.idaho.gov/api/v2/get/event | 26 fields shared with UDOT, plus `Cause` and `FunctionalClass`. No `EventCategory`, `County`, `Location`, `MPStart`, `MPEnd`. A separate field map. | Live. Free key. Same limit. | Not read. Owner action 3. |
| A4 `slc_closures` | https://maps.slc.gov/server/rest/services/RoadClosures/Active_Road_Closures/MapServer/1 | `PermitNumber`, `fullClosure`, `StartDate`, `EndDate`, `ClosureType`, `StAddr` | 36 records. Earliest `EndDate` 2026-11-14. Interval not stated. | No license text found |
| A5 `lehi_closures` | https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Road_Closures_view/FeatureServer/1 | `ProjectOverview`, `Contractor`, `WorkArea`, `Description`, `Reason`, `RoadName`, `BeginDate`, `EndDate` | 301 records. Last edit 2026-11-02. | License field empty |
| A6 `lehi_encroachments` | https://services5.arcgis.com/rObWD7PYeLl9jJPT/arcgis/rest/services/Road_Encroachment_Permits_WFL1_view/FeatureServer/0 | Same as A5 | 267 records. Last edit 2026-11-02. | License field empty |
| A7 `achd_rita` | https://gis.achdidaho.org/server/rest/services/RITA/RITA_Public/FeatureServer/0 (projects) and /1 (work zones) | `PROJECT_STATUS`, `ROADWAY`, `LOCATION`, `START`, `FINISH`, `CITY`, `PURPOSE`, `TYPE`, `CONTRACTOR`, `PERMITNO`, `PROJ_NO`. Layer 1: `Name`, `Comments`, `Start`, `Finish`, `PermitNo`. | 456 current, 114 pending. Last edit 2026-11-13. | Not read |
| A8 `achd_fyp` | https://gis.achdidaho.org/server/rest/services/ArcGIS_Hub/FYP_Road_Projects/FeatureServer/1, also `FYP_Intersections` (URL and layer id not verified) | `ProjectName`, `PrjDesc`, `DesignYear`, `ROWYear`, `CNYear`, `MapCategory`, `Program`, `ProjectCost`, `ProjectID`. Never `PrjMgr`. | Yearly plan. Last edit 2026-10-21. | Not read |
| A9 `itd_itip` | https://gisp.itd.idaho.gov/server/rest/services/GDWarehouse/Capital_Projects/FeatureServer/3, /4, /5 and /6 (`ITIP_Lines_State`, `ITIP_Lines_Regional`, `ITIP_Points_State`, `ITIP_Points_Regional`) | `KeyNo`, `ProgramYear`, `Program`, `Location`, `Route`, `City`, `County`, `PublicDescription`, `Category`, `MajorProgram` | Yearly program, years 2027 to 2032. Measured by the revision: records with `County` like "Ada": layer 3: 20, layer 4: 46, layer 5: 87, layer 6: 61. Layer 4 holds local projects in Ada County, for example Linder Rd in Meridian (`ProgramYear` 2027) and an I-84 overpass in Boise (2030). Some `ProgramYear` values are "Preliminary". | Not read |
| A10 `compass_entitlements` | https://swidrdc.org/arcgis/rest/services/COMPASSData/PreliminaryPlats/FeatureServer/0 | `dev_name`, `agency`, `appdate`, `type`, `status`, `resunits_total`, `sfunits`, `mfunits`, `thunits`, `commsqft`, `landusetype` | 1,066 records. Newest `appdate` 2026-11-02. Only 82 in the last 12 months. | Not read |
| A11 `compass_tip` | https://swidrdc.org/arcgis/rest/services/COMPASSData/TIP_Reporting_Updated/MapServer/3 | `project_name`, `project_description`, `key_number`, `tip_years`, `project_construction_year`, `total_cost`, `status`, `project_type` | Not shown | Not read |
| A12 `boise_tracker` | https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/Development_Tracker_Open_Data/FeatureServer/0 | `RecordID`, `ParentRecordID`, `RecordName`, `RecordType`, `Status`, `AddToTrackerDate`, `PropertyAddress`, `HearingBody`, `NextHearingDate`, `ZoningCode`, `Description`, `Website` | 984 records. Edit 2026-11-14 (probably a daily reload, estimate). | Not read |
| A13 `boise_hi_permits` | https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/PDS_BuildingPermits_HighImpact/FeatureServer/0 | `RecordID`, `ParcelNumber`, address, `TypeOfWork`, `JobValue`, `IssuedDate`, `FinaledDate`, `Units`, `ZoningDistrict`, status (the address and status field names are not verified) | 166 records. Last edit 2026-11-01. | Not read |
| A14 `boise_flu` | https://services1.arcgis.com/WHM6qC35aMtyAAlN/ArcGIS/rest/services/FutureLandUse/FeatureServer/0 | `LandUse`, `Acres` | Last edit 2026-11-08 | Not read |
| A15 `slc_petitions` (state `stale`) | https://maps.slc.gov/server/rest/services/Accela/Accela_Permits_v2/MapServer/3 | Permit number, sub type, work type, project name, description, applied date, status, location, parcel number, `link` (field names have the prefix `freshFromSQL_`. Not verified. Read them at build.) Never the applicant, phone, e-mail or owner fields. | 79 records. Newest applied date 2025-11-05. | No license text found |
| A16 `slc_bldg_permits` (state `stale`) | https://maps.slc.gov/server/rest/services/Accela/Accela_Permits_v2/MapServer/1 | `PermitNumber`, `PermitType`, `ParcelNumber`, address, `WorkDescription`, `TypeOfWork`, `JobValue`, `TotalSqFt`, `NumberOfResidentialUnits`, `AppliedDate`, `PermitIssuance`, `CertificateIssuance`, `ApplicationStatus` | 4,243 active permits. Newest opened 2025-04-03. Active permits only. A finaled permit is not in the layer. `ParcelNumber` uses the dashed form, for example `07-25-301-003-0000` (`local-records.md`). Confirm with one query at build before the AI-6 fixture. | No license text found |
| A17 `wfrc_rtp_roads` | https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/2023_2050_RTP_Roadway_Projects_lines/FeatureServer/0 | `name`, `description`, `jurisdiction`, `route_name`, `mode`, `improvement_type`, `phase`, `cost`, `current_lanes`, `future_lanes`, `begin_place`, `end_place`, `factsheet` | 4-year plan cycle. Data edit 2026-01-29. | Not read |
| A18 `wfrc_rtp_transit` | Same organization: `2023_2050_RTP_Transit_Projects_points`, `2023_RTP_Transit_Projects_lines` (layer ids not verified) | Same schema as A17 (not verified) | Same | Not read |
| A19 `wfrc_tip` | https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/TIP_2027_2032/FeatureServer/0 (`TIP_Projects_points`) and /1 (`TIP_Projects_lines`) | `pin`, `pin_desc`, `public_desc`, `proj_typ_nm`, `pin_stat_nm`, `forecast_st_yr`, `project_value`, `cnty_name`, `mstr_pin_desc` (measured by the revision on layer 1) | Yearly. Data edit 2026-06-30 (measured by the revision). The older `TIP_2026_2031_gdb` (data edit 2025-07-08) is `off`. | Not read |
| A20 `wfrc_flu` | https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/Generalized_Future_Land_Use_(MAG_and_WFRC_2025)/FeatureServer/0 | `CityLUType`, `City`, `County`, `GenLUType`, `MaxDUA`, `PlanSource`, `AnnexArea` | Data edit 2025-09-17. 1,634 polygons in 7 counties. 98 have no `PlanSource`. | Not read |
| A21 `mag_roadway` (state `stale`) | https://services1.arcgis.com/taguadKoI1XFwivx/arcgis/rest/services/MAG_Roadway_lines_gdb/FeatureServer/0 | Same schema as A17 | Data edit 2021-03-09. Old. | Not read |
| A22 `draper_dev` | https://services2.arcgis.com/nAPVXppTJAHM40Se/ArcGIS/rest/services/DC_Developments/FeatureServer/6 | `NAME`, `ADDRESS`, `YEAR`, `RECORDED_APPROVED_DATE`, `TYPE`, `CLASS`, `UNITS`, `NEW_UNITS`, `STATUS`, `ACRES`, `DENSITY` | Last edit 2026-10-23. Approved developments, not applications. | Not read |
| A23 `southjordan_cip` | https://gis2.southjordanutah.gov/server/rest/services/Planning/CapitalProjects_public/MapServer (layers 0 and 1, not verified) | `Project_Name`, `Project_Phase`, `Project_Status`, `Project_Description`, `Location`, `URL` | Not shown | Not read |
| A24 `millcreek_cip` | https://services9.arcgis.com/XRrSFvEwSsReIxuA/arcgis/rest/services/CityCapitalImprovementProjects/FeatureServer/0 | `ProjectName`, `ProjectType`, `Status`, `StartDate`, `EndDate`, `Budget`, `Webpage` | Last edit 2026-08-28 | Not read |
| A25 `ada_city_flu` | Ada County organization (https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services): `Meridian_Future_Land_Use`, `Eagle_Future_Land_Use`, `Star_Future_Land_Use`, `Garden_City_Future_Land_Use`, `Ada_County_Future_Land_Use` (layer ids not verified). No Kuna layer (critic check 2026-11-14). | Land-use field (name not examined, not verified) | Items modified 2026-11-09 | Not read |
| Off | SLC `accela_Transportation` layers 0, 2, 6, 7 | Not used. Every query failed with HTTP 400 or 500 on 2026-11-14. | | |
| Off | WFRC `TIP_2026_2031_gdb` | Replaced by `TIP_2027_2032` (A19). | | |
| Off | SLC `Hosted/dot_cip_source_v2`, `CIP_Projects_2020_2022_*` | Not used. Sample year 2022. | | |

### 5.3 Amenity cluster sources (B)

| Key | Source | Fields | Update | Terms |
|---|---|---|---|---|
| B1 `overture_places` | `s3://overturemaps-us-west-2/release/<release>/theme=places/type=place/` (read with a bounding box) | GERS `id`, `names.primary`, `taxonomy.primary`, `taxonomy.alternates`, `brand`, `confidence`, `operating_status`, the `sources` entry for the status, point | Monthly. Next release 2026-11-18. A release stays for 60 days. | CDLA-Permissive-2.0, Apache-2.0 (Foursquare rows), CC0-1.0 (AllThePlaces rows) |
| B2 `osm_places` | Overpass API (`overpass-api.de`). Geofabrik extract as the second path. | Food and drink tags, lifecycle prefixes `disused:`, `was:`, `closed:`, `abandoned:`, `shop=vacant`, `check_date`, edit time | Continuous. Load weekly (the proposal job). | ODbL 1.0. Show the attribution. |
| B3 `slco_res_units` | First choice: a county or UGRC file download with `num_housing_units`, if AI-9 finds one at build. Else P1 `Land/MapServer/1`, `where=num_housing_units > 0`, with `maxAllowableOffset` (generalized polygon). | `parcel_id`, `num_housing_units`, `property_type`, polygon (generalized). The worker computes a point and drops the polygon. | Yearly. A paged import spreads over 3 or more days, 80 pages or fewer each day. | Same as P1 |
| B4 `lehi_res_units` | First choice: P7 Lehi layer 51 with `TOTAL_UNIT_COUNT`, if AI-9 shows that it counts apartment units. Fallback: P8 `Parcels_Utah_LIR`, `where=PARCEL_CITY='LEHI'` (check the case at build), `returnCentroid=true`, `returnGeometry=false`. | Layer 51: `PARCELID`, `PROP_TYPE`, `TOTAL_UNIT_COUNT`. LIR: `PARCEL_ID`, `PROP_CLASS`, `HOUSE_CNT` (a string, cast to an integer) | Yearly | Layer 51: license not checked. LIR: CC BY 4.0 |
| B5 `ada_res_units` | https://adacountyassessor.org/public/parcelpointspublic.zip (11 MB) and https://adacountyassessor.org/public/parcelCharacteristics.zip (22 MB) | Parcel point, `PARCEL`. `resichar.dbf`: one row for each residential building record (185,840 rows). | Twice each month at the source. Load yearly. | "Do not re-distribute this record." |
| B6 `fsq_places` (fallback only) | Foursquare OS Places on Hugging Face (gated, free account) | `fsq_place_id`, name, category labels, `date_closed`, `date_refreshed`, point | Monthly | Apache-2.0. Keep `NOTICE.txt`. |

Measured by this design on 2026-11-14: `Parcels_SaltLake_LIR` supports `returnCentroid` (`supportsReturningGeometryCentroid: true`) and a page size of 2,000. `Land/MapServer/1` supports pagination, has a page size of 2,000, and stores `num_housing_units` as a double.

## 6. Data model

All tables follow `proposal-data-first.md` section 3. Each canonical table has the standard provenance columns of section 3.3 (`source_id`, `first_seen_at`, `last_seen_at`, `last_run_id`, `created_by`, `updated_by`, `field_source`, `locked_fields`, `hidden_at` and the others). Each link is a foreign key. The SQL is a design sketch. Nobody has executed it.

### 6.1 Layer catalog and report requests

```sql
-- One row for each GIS layer that the report can query. Seed data. The admin edits it in the explorer.
CREATE TABLE core.gis_layer (
  key          text PRIMARY KEY,                   -- 'udot_projects', 'slc_closures', 'ada_parcels'
  provider_key text NOT NULL REFERENCES jobs.provider(key),
  parts        text[] NOT NULL CHECK (parts <@ ARRAY['parcel','house_permit','activity','plan'] AND cardinality(parts) > 0),
  item_table   text NOT NULL CHECK (item_table IN ('parcel','parcel_district','parcel_document','permit','activity_item','plan_item')),
  item_kind    text NOT NULL,                      -- value for the kind column of the item table
  url          text NOT NULL,                      -- full layer URL that ends with the layer id
  area_slugs   text[] NOT NULL,                    -- core.area slugs where the layer applies
  query_mode   text NOT NULL CHECK (query_mode IN ('radius','point','apn','statewide_cache')),
  out_fields   text[] NOT NULL,                    -- allowlist. '{*}' only with strip_fields.
  strip_fields text[] NOT NULL DEFAULT '{}',       -- patterns to drop before any storage
  where_filter text,                               -- for example the UDOT status list
  deny_ids     text[] NOT NULL DEFAULT '{}',       -- for example UDOT pins 18818 and 18819
  field_map    jsonb NOT NULL,                     -- item column -> source field or expression
  group_field  text,                               -- 'pin' (UDOT), 'ParentRecordID' (Boise)
  state        text NOT NULL DEFAULT 'active' CHECK (state IN ('active','stale','off')),
  state_note   text,                               -- 'Newest application 2025-11-05'
  licence_note text,
  last_ok_at   timestamptz,
  last_error_at timestamptz,
  fail_streak  smallint NOT NULL DEFAULT 0
);

CREATE TABLE core.listing_report (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id    bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  parts         text[] NOT NULL,                   -- subset of {'parcel','house_permit','activity','plan'}
  radius_m      int    NOT NULL DEFAULT 1609 CHECK (radius_m BETWEEN 100 AND 1609),
  trigger       text   NOT NULL CHECK (trigger IN ('button','favorite','ai','refresh')),
  requested_by  text   NOT NULL,                   -- actor text: 'user:1', 'ai:2:gemini'
  requested_at  timestamptz NOT NULL DEFAULT now(),
  state         text   NOT NULL DEFAULT 'queued'
                CHECK (state IN ('queued','queued_next_day','running','done','partial','error','refused')),
  refused_reason text,                             -- 'daily_limit', 'refresh_limit', 'global_pause'. Never for a favorite.
  run_id        bigint REFERENCES jobs.run(id),
  started_at    timestamptz,
  finished_at   timestamptz,
  requests_made smallint NOT NULL DEFAULT 0,
  summary       jsonb                              -- counts for each part, kind and band
);
CREATE INDEX listing_report_listing_ix ON core.listing_report (listing_id, requested_at DESC);

CREATE TABLE core.listing_report_layer (
  report_id     bigint NOT NULL REFERENCES core.listing_report(id) ON DELETE CASCADE,
  layer_key     text   NOT NULL REFERENCES core.gis_layer(key),
  outcome       text   NOT NULL CHECK (outcome IN ('ok','empty','error','truncated','cached','off','denied','blocked','budget')),
  http_status   smallint,
  error_text    text,
  item_count    int    NOT NULL DEFAULT 0,
  duration_ms   int,
  fetched_at    timestamptz,
  PRIMARY KEY (report_id, layer_key)
);

-- Replaces core.permit_portal of subsystem-property-context.md 4.3.
CREATE TABLE core.city_link (
  area_id   int  NOT NULL REFERENCES core.area(id),
  kind      text NOT NULL CHECK (kind IN ('permit_portal','agendas','general_plan','recorder_search','open_houses')),
  url       text NOT NULL,
  software  text,
  verified  boolean NOT NULL DEFAULT false,
  PRIMARY KEY (area_id, kind)
);
```

### 6.2 Permits, activity items and plans

```sql
CREATE TABLE core.permit (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  layer_key     text NOT NULL REFERENCES core.gis_layer(key),
  external_id   text NOT NULL,                     -- permit number
  kind          text NOT NULL CHECK (kind IN ('building','right_of_way','shovels')),
  permit_type   text,
  work_desc     text,
  job_value     numeric(12,2),
  units         int,
  applied_on    date,
  issued_on     date,
  finaled_on    date,
  status        text,
  apn_raw       text,
  apn_norm      text,                              -- rule of subsystem-property-context.md 5.3
  address_line  text,
  geom          geography(Geometry,4326),
  detail        jsonb NOT NULL DEFAULT '{}',       -- other allowlisted attributes
  link_url      text,
  source_stale  boolean NOT NULL DEFAULT false     -- copy of the layer state at fetch time
  -- + provenance columns
  , UNIQUE (layer_key, external_id)
);
CREATE INDEX permit_apn_ix  ON core.permit (apn_norm);
CREATE INDEX permit_geom_ix ON core.permit USING gist (geom);

CREATE TABLE core.activity_item (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  layer_key     text NOT NULL REFERENCES core.gis_layer(key),
  external_id   text NOT NULL,                     -- pin, RecordID, PROJ_NO, event ID
  group_id      text,                              -- UDOT pin or Boise ParentRecordID
  kind          text NOT NULL CHECK (kind IN ('road_project','closure','roadwork_event','development')),
  title         text NOT NULL,
  description   text,
  status        text,
  agency        text,                              -- 'UDOT', 'ACHD', 'Lehi City', 'COMPASS'
  starts_on     date,
  ends_on       date,
  hearing_on    date,
  full_closure  boolean,
  housing_units int,
  value_usd     numeric(14,2),
  geom          geography(Geometry,4326) NOT NULL,
  detail        jsonb NOT NULL DEFAULT '{}',
  link_url      text,
  source_stale  boolean NOT NULL DEFAULT false
  -- + provenance columns
  , UNIQUE (layer_key, external_id)
);
CREATE INDEX activity_item_geom_ix ON core.activity_item USING gist (geom);

CREATE TABLE core.plan_item (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  layer_key       text NOT NULL REFERENCES core.gis_layer(key),
  external_id     text NOT NULL,
  kind            text NOT NULL CHECK (kind IN ('rtp_project','tip_project','cip_project','five_year_plan',
                                                'future_land_use','general_plan_area')),
  plan_name       text NOT NULL,                   -- 'WFRC RTP 2023-2050', 'ACHD IFYWP 2026-2030'
  title           text NOT NULL,
  description     text,
  phase           text,
  start_year      smallint,                        -- construction or forecast start year
  cost_usd        numeric(14,2),
  land_use        text,                            -- future land-use class
  max_du_acre     numeric(6,2),                    -- WFRC MaxDUA
  plan_url        text,                            -- PlanSource, Link, factsheet, or the city plan page
  geom            geography(Geometry,4326) NOT NULL,
  detail          jsonb NOT NULL DEFAULT '{}',
  source_stale    boolean NOT NULL DEFAULT false
  -- + provenance columns
  , UNIQUE (layer_key, external_id)
);
CREATE INDEX plan_item_geom_ix ON core.plan_item USING gist (geom);

-- The link from a listing to each item. Exactly one item column is set.
CREATE TABLE core.listing_item_link (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id       bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  report_id        bigint NOT NULL REFERENCES core.listing_report(id) ON DELETE CASCADE,
  permit_id        bigint REFERENCES core.permit(id) ON DELETE CASCADE,
  activity_item_id bigint REFERENCES core.activity_item(id) ON DELETE CASCADE,
  plan_item_id     bigint REFERENCES core.plan_item(id) ON DELETE CASCADE,
  relation         text NOT NULL CHECK (relation IN ('on_parcel','contains_listing','nearby')),
  distance_m       real NOT NULL,
  band_mi          numeric(3,2) NOT NULL CHECK (band_mi IN (0.25, 0.50, 1.00)),
  CHECK (num_nonnulls(permit_id, activity_item_id, plan_item_id) = 1)
);
CREATE INDEX listing_item_link_listing_ix ON core.listing_item_link (listing_id, report_id);
```

### 6.3 Parcels

`core.parcel` comes from `subsystem-property-context.md` 5.2. This design adds columns. It changes no tax column.

```sql
ALTER TABLE core.parcel
  ADD COLUMN geom               geography(MultiPolygon,4326),
  ADD COLUMN acres              numeric(10,4),
  ADD COLUMN land_use_code      text,              -- SLCo property_type, LIR PROP_CLASS, Ada PROPCODE
  ADD COLUMN housing_units      real,
  ADD COLUMN subdivision        text,
  ADD COLUMN lot                text,
  ADD COLUMN block              text,
  ADD COLUMN legal_desc         text,
  ADD COLUMN zoning_class       text,
  ADD COLUMN zoning_code_url    text,
  ADD COLUMN future_land_use    text,
  ADD COLUMN last_vesting_entry text,              -- SLCo last_vesting, Lehi VESTING_DOC
  ADD COLUMN match_distance_m   real,              -- 0 when the parcel contains the point
  ADD COLUMN layer_key          text REFERENCES core.gis_layer(key);

CREATE TABLE core.parcel_district (
  parcel_id   bigint NOT NULL REFERENCES core.parcel(id) ON DELETE CASCADE,
  layer_key   text   NOT NULL REFERENCES core.gis_layer(key),
  name        text   NOT NULL,
  kind        text   NOT NULL,                    -- 'school','fire','sewer_water','tax_entity','cra'
  rate_info   numeric(10,6),                      -- information only. Never summed.
  PRIMARY KEY (parcel_id, layer_key, name)
);

CREATE TABLE core.parcel_document (
  parcel_id   bigint NOT NULL REFERENCES core.parcel(id) ON DELETE CASCADE,
  doc_ref     text   NOT NULL,                    -- '3827-0033', '35321-2014', Ada instrument number
  ref_kind    text   NOT NULL CHECK (ref_kind IN ('book_page','entry','instrument')),
  doc_type    text,                               -- 'plat', 'vesting', 'legal'
  recorded_on date,
  link_url    text,                               -- county search or image page. Never fetched by the server.
  layer_key   text   NOT NULL REFERENCES core.gis_layer(key),
  PRIMARY KEY (parcel_id, doc_ref)
);
```

- `core.listing_context.parcel_id` and `parcel_match` stay as `subsystem-property-context.md` 5.2 defines them.
- The raw attributes of each parcel layer are in `raw.record` (`entity_type = 'parcel'`). The drawer "All official attributes" reads them. The table `core.parcel_fetch` of `parcel-gis.md` 9.4 is not necessary, because `raw.record` and `core.listing_report_layer` hold the same facts.

### 6.4 Provenance

| Question | Where the answer is |
|---|---|
| Which layer gave this item? | `layer_key` on the item, and `raw.record.source_url` |
| When? | `raw.record.last_seen_at`, `core.listing_report_layer.fetched_at` |
| Which request and which run? | `raw.record.last_run_id` → `jobs.run` → `jobs.request_log` |
| Who asked for the report? | `core.listing_report.requested_by` and `trigger` |
| Was the source current? | `source_stale` on the item, `core.gis_layer.state` and `state_note` |
| Did a layer fail? | `core.listing_report_layer.outcome` and `error_text` |

`core.source` gets one row for each provider (for example `udot`, `wfrc`, `slco-gis`, `slc-gis`, `lehi-gis`, `ugrc`, `ada-gis`, `achd`, `itd`, `compass`, `boise-gis`, `draper-gis`, `southjordan-gis`, `millcreek-gis`). Each row holds the licence note and the attribution text. The UI shows "UGRC SGID" next to UGRC data.

### 6.5 Residential parcel points for the cluster rule

```sql
CREATE TABLE core.parcel_point (
  county_fips text    NOT NULL,                   -- '49035', '49049', '16001'
  apn_norm    text    NOT NULL,
  is_res      boolean NOT NULL,
  units       real    NOT NULL DEFAULT 0,
  land_use    text,
  geom_m      geometry(Point,5070) NOT NULL,      -- EPSG:5070 is an equal-area projection in meters
  as_of       date    NOT NULL,
  source_id   smallint NOT NULL REFERENCES core.source(id),
  last_run_id bigint  REFERENCES jobs.run(id),
  PRIMARY KEY (county_fips, apn_norm)
);
CREATE INDEX parcel_point_res_gix ON core.parcel_point USING gist (geom_m) WHERE is_res;
```

| County | Source | `is_res` | `units` |
|---|---|---|---|
| Salt Lake County | B3 county layer | `num_housing_units > 0` | `num_housing_units` |
| Lehi | B4: Lehi layer 51 if AI-9 accepts it, else UGRC LIR | Layer 51: `TOTAL_UNIT_COUNT > 0`. LIR: `PROP_CLASS` in ('Residential', 'Commercial - Apartment & Condo') | Layer 51: `TOTAL_UNIT_COUNT`. LIR: `HOUSE_CNT` cast to an integer. Empty = 1. |
| Ada County | B5 Assessor files | The parcel has one or more rows in `resichar.dbf` | Count of `resichar.dbf` rows (estimate of the unit count) |

Why the county layer for Salt Lake County:

- Measured by this design: in a box of about 131 acres in Sugar House (lon -111.8605 to -111.8519, lat 40.7213 to 40.7279), the county layer gives 2,669 housing units in 275 parcels. In a 360 m circle at the same place (about 101 acres), the UGRC LIR layer gives 88 units. The two shapes were not the same.
- Measured by the revision, like for like: the same 500 m × 500 m box (61.8 acres) for both layers, parcels that intersect the box:

  | Box center | County units | LIR units |
  |---|---|---|
  | 9th and 9th (40.7503, -111.8653) | 290 | 249 |
  | Downtown, Main and 300 S (40.7623, -111.8910) | 6,736 | 477 |
  | Sugar House (40.7246, -111.8562) | 668 | 128 |
  | Union, Fort Union area (40.6205, -111.8722) | 232 | 147 |

- Result: LIR `HOUSE_CNT` counts almost none of the apartment units. The county `num_housing_units` counts them. In a single-family area (9th and 9th) the two layers are close.
- In all of Salt Lake County, 16,364 of 339,728 LIR residential parcels (4.8 %) have an empty `HOUSE_CNT`.

Size: about 600,000 points (estimate: Salt Lake County parcels with units, 27,370 Lehi residential parcels, 185,840 or fewer Ada parcels). Under 100 MB with the index (estimate).

### 6.6 Places: open status

`core.place` comes from `proposal-data-first.md` 3.5. This design adds columns. The column `status` keeps its name and its three values. It becomes a generated column.

- AI-1 defines `status` as the generated column in the first migration that creates `core.place`. The SQL below shows the columns as `ALTER` statements for reading only.
- If `core.place` already exists with a plain `status` column, the same migration drops and creates the dependent indexes, views and explorer catalog rows. AI-1 checks that the explorer and the MCP filters still read `status`.

```sql
ALTER TABLE core.place
  ADD COLUMN status_overture     text CHECK (status_overture IN ('open','permanently_closed','temporarily_closed','gone')),
  ADD COLUMN status_overture_src text,             -- dataset that set the status, e.g. 'Overture-signals'
  ADD COLUMN status_overture_at  date,
  ADD COLUMN status_osm          text CHECK (status_osm IN ('open','closed')),
  ADD COLUMN status_osm_at       date,             -- OSM edit time or check_date
  ADD COLUMN fsq_date_closed     date,             -- only when Foursquare is loaded
  ADD COLUMN status_user         text CHECK (status_user IN ('open','closed')),
  ADD COLUMN status_user_by      text,             -- actor text
  ADD COLUMN status_user_at      timestamptz,
  ADD COLUMN brand               text,             -- NULL = not a chain
  ADD COLUMN rule_area_id        int REFERENCES core.area(id),
  ADD COLUMN duplicate_of        bigint REFERENCES core.place(id),   -- set by the duplicate merge
  ADD COLUMN geom_m              geometry(Point,5070)
             GENERATED ALWAYS AS (ST_Transform(geom::geometry, 5070)) STORED;

ALTER TABLE core.place DROP COLUMN status;
ALTER TABLE core.place ADD COLUMN status text GENERATED ALWAYS AS (
  CASE
    WHEN status_user IS NOT NULL                                       THEN status_user
    WHEN status_osm = 'closed'                                         THEN 'closed'
    WHEN fsq_date_closed IS NOT NULL                                   THEN 'closed'
    WHEN status_overture = 'permanently_closed'                        THEN 'closed'
    WHEN status_overture IN ('open','temporarily_closed')
         OR status_osm = 'open'                                        THEN 'open'
    ELSE 'unknown'
  END) STORED;

CREATE INDEX place_cat_status_ix ON core.place (category, status);
CREATE INDEX place_geom_m_gix    ON core.place USING gist (geom_m);

INSERT INTO core.place_category (key, label, layer_group, icon) VALUES
  ('fast_food', 'Fast food', 'daily_life', 'fastfood'),
  ('wine_bar',  'Wine bar',  'daily_life', 'wine');

ALTER TABLE core.area
  ADD COLUMN block_m      real,                               -- "1 block" distance of a rule area
  ADD COLUMN is_rule_area boolean NOT NULL DEFAULT false;     -- true only on the 4 rule-area rows of section 7.3
```

- `rule_area_id`: the place loader sets it by point-in-polygon on the `core.area` rows with `is_rule_area = true` only. These rows are of kind `group` and do not overlap. A point outside all of them gets NULL and is not in a cluster.
- Duplicate merge (cluster input): two place rows are duplicates when all three conditions are true:
  1. The same rule group (section 7.2).
  2. A name similarity of 0.8 or more (trigram, design value).
  3. A distance of 30 m or less (design value).
  - The loader keeps the row with the higher confidence. It sets `hidden_at` and `duplicate_of` on the other row. The cluster function reads only rows with `hidden_at IS NULL`.
  - Example from `poi.md`: "Cakes By Edith" had two records from two sources about 20 m apart.

- If PostgreSQL refuses `geom_m` as a generated column, the loader sets it. AI-1 checks this.
- `temporarily_closed` counts as open. The owner asked only about places that are closed for good. The verifier found 0 target places with this value.
- `gone`: the GERS id is absent from two releases in sequence. A `gone` place is `unknown` unless OSM says open. Both presets count only `open`, so a gone place drops out.
- The UI shows the reason with each status, for example "Closed: OSM mark 2025-11-21" or "Open: Overture signals 2026-10-13".

### 6.7 Cluster rules and stored clusters

```sql
CREATE TABLE core.cluster_rule (
  id               int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name             text NOT NULL,
  intent           text NOT NULL CHECK (intent IN ('live_near','avoid')),
  color            text NOT NULL,
  categories       text[] NOT NULL,
  min_count        int  NOT NULL CHECK (min_count BETWEEN 2 AND 10),
  eps_m            real CHECK (eps_m BETWEEN 50 AND 400),   -- NULL: area block_m
  res_mode         text NOT NULL DEFAULT 'count'
                   CHECK (res_mode IN ('off','count','density')),
  res_dist_m       real,                                     -- NULL: same as eps
  min_res_units    real NOT NULL DEFAULT 1,                  -- res_mode 'count': homes within res_dist
  min_units_acre   real NOT NULL DEFAULT 3,                  -- res_mode 'density'. Not calibrated (section 7.4).
  include_unknown  boolean NOT NULL DEFAULT false,
  exclude_chains   boolean NOT NULL DEFAULT false,
  region           text CHECK (region IN ('utah','boise')),  -- NULL: both
  created_by       text NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now()
);

-- cluster_no starts at 0 in each partition (ST_ClusterDBSCAN), so part_key is part of the key.
CREATE TABLE core.amenity_cluster (
  rule_id        int  NOT NULL REFERENCES core.cluster_rule(id) ON DELETE CASCADE,
  part_key       text NOT NULL,                   -- 'a<area id>' or the region
  cluster_no     int  NOT NULL,
  computed_at    timestamptz NOT NULL,
  n_places       int  NOT NULL,
  counts         jsonb NOT NULL,                  -- {"restaurant":5,"coffee":2,...}
  res_units      real NOT NULL,
  units_per_acre real,
  geom_m         geometry(Geometry,5070) NOT NULL,
  geom           geography(Geometry,4326) NOT NULL,
  PRIMARY KEY (rule_id, part_key, cluster_no)
);
CREATE INDEX amenity_cluster_gix ON core.amenity_cluster USING gist (geom_m);

CREATE TABLE core.amenity_cluster_place (
  rule_id    int    NOT NULL,
  part_key   text   NOT NULL,
  cluster_no int    NOT NULL,
  place_id   bigint NOT NULL REFERENCES core.place(id) ON DELETE CASCADE,
  PRIMARY KEY (rule_id, part_key, cluster_no, place_id),
  FOREIGN KEY (rule_id, part_key, cluster_no)
    REFERENCES core.amenity_cluster(rule_id, part_key, cluster_no) ON DELETE CASCADE
);
```

## 7. Amenity clusters

### 7.1 Open-status source

- **Base vote:** Overture `operating_status` from the monthly load (B1). The loader also keeps `permanently_closed` rows of the target categories, so the UI can show "closed".
- **Second vote:** OSM lifecycle tags from the weekly OSM load (B2). The loader matches an OSM place to an Overture place by name similarity and a distance of 60 m or less. A lifecycle tag sets `status_osm = 'closed'`. A current `amenity` tag sets `status_osm = 'open'`.
- **Final vote:** the couple. The place card has "Mark closed" and "Mark open". The MCP tool `set_place_status(place_id, status, note)` does the same (member and admin). The value wins over all sources. The audit log records it.
- **Live check by a person:** the place card has the "Open in Google Maps" link of `proposal-data-first.md` section 7.1. It needs no key, shows no rating in the app and stores nothing. This design has no Google Places UI Kit and no Google billing account.
- **Third vote (fallback, test-gated):** Foursquare OS Places `date_closed` (B6). Only if test T-O1 fails for Boise.

Loader filters that the cluster input depends on (from `poi.md` section 8.1 and its verification):

1. Overture `confidence` 0.7 or more.
2. A record with BrightQuery as the only external source is hidden (ignore the datasets `Overture` and `Overture-signals` in the test), unless a second source confirms it. In the Salt Lake Valley box this hides 695 of 4,484 filtered food records.
3. The duplicate merge of section 6.6 (same rule group, name similarity, 30 m or less).
- The cluster percentages of this design (82 % to 89 % in Utah, 75 % in Boise) come from data with filter 1 only. Filters 2 and 3 can lower them.

Facts that limit this source (measured by the research):

- Overture lists about 1.85 times the official number of food places (184 % of QCEW in the Salt Lake Valley box, 187 % in the Boise box). Causes: legal-entity names (mostly BrightQuery) and two records of one place about 20 m apart. After filter 2 the Salt Lake Valley count is still 156 % of QCEW. Some clusters can thus contain ghost or duplicate records, and a "3+" count can be too high.
- In the Utah box, OSM marks 27 named places as closed that also have an Overture record. Overture said `open` for 21 of them (78 %). The verifier's own match gave 25 of 31 (81 %).
- The Overture signal pipeline set `open` with confidence 1.0 on 2026-10-13 for Current Fish & Oyster, which closed on 2025-11-08.
- OSM in the Utah box: median age of the last edit 0.68 years, 76 lifecycle closures. OSM in the Boise box: median age 2.52 years, 1 lifecycle closure.
- Result: Salt Lake County gets two useful votes. Boise depends almost only on Overture.

### 7.2 Categories

| Rule group | `core.place.category` | Overture `taxonomy.primary` | OSM tags |
|---|---|---|---|
| Restaurant | `restaurant` | values with `taxonomy.hierarchy[2] = 'restaurant'`, without `fast_food_restaurant` | `amenity=restaurant` |
| Fast food (on in "Your rule" as a restaurant, off in "Suggested") | `fast_food` | `fast_food_restaurant` | `amenity=fast_food` |
| Coffee shop | `coffee` | `coffee_shop`, `coffee_roastery`, `cafe` | `amenity=cafe` |
| Wine bar | `wine_bar`, `winery` | `wine_bar`, `winery`, or `wine_bar` in `taxonomy.alternates`. Then a name with "wine", "vino" or "enoteca" in `alcoholic_beverage_venue`. | `craft=winery`, or `drink:wine=served` on a bar or pub |
| Brewery | `brewery` | `brewery`, `beer_bar`, `beer_garden` | `craft=brewery`, `microbrewery=yes`, `amenity=biergarten` |

- A manual category from a person or the AI wins (locked field).
- Wine bars are rare. The Utah box has 8 places with `wine_bar` as the primary category. A rule that needs a wine bar finds few clusters.

### 7.3 The "1 block" distance

| Rule area (`core.area` row, kind `group`, `is_rule_area = true`) | `core.area.block_m` | Measured basis |
|---|---|---|
| Salt Lake City | 240 m | Main grid block 240 to 245 m between centerlines |
| Other Salt Lake County cities (one group polygon: Salt Lake County minus Salt Lake City) | 150 m | Median block face 105 m. 75th percentile 187 to 196 m. |
| Lehi | 150 m | Old town median 130 m. New areas median 136 m. |
| Boise area (Ada County) | 120 m | Grid blocks 98 to 116 m |

- The proposal `core.area` groups (East Bench, Mid Valley and others) are UI areas. They are not rule areas. AI-13 seeds the 4 rule-area rows, including the "other Salt Lake County cities" polygon.
- Southeast Boise is a UI area inside the Boise rule area.
- The distance is a straight line, not a walk distance.
- With the area values, each rule area is one partition. A cluster that crosses an area edge splits. At the default distance, a cluster on the Salt Lake City edge can show as two clusters. With one distance for all (the slider), the partition is the region (Utah or Boise), and no split occurs at the Salt Lake City edge.

### 7.4 The residential test

The residential test has three modes (`core.cluster_rule.res_mode`):

| Mode | Test | Use |
|---|---|---|
| `count` | `res_units` ≥ `min_res_units`. Default 1: one or more homes. | "Your rule": "residential within 1 block of that" |
| `density` | `units_per_acre` ≥ `min_units_acre` | "Suggested" rule |
| `off` | No test | |

Definitions:

- `hull` = concave hull of the cluster places (a point or a line for a small cluster).
- `res_area` = `ST_Buffer(hull, res_dist)`. `res_dist` = `res_dist_m`, or the cluster distance when NULL. A home inside `res_area` is within `res_dist` of the cluster hull. For "Your rule" the distance is 1 block, not 1.5 blocks.
- `res_units` = sum of `units` of residential parcel points inside `res_area`.
- `buffer_acres` = area of `res_area`. EPSG:5070 is an equal-area projection, so `ST_Area` gives a true area.
- `units_per_acre` = `res_units / buffer_acres`. This value does not grow with the cluster size. A raw sum grows with the cluster size (the research measured 46 to 31,230 units), so a fixed sum was almost always true.

**Density threshold: not calibrated.** The provisional value of 3 units per acre was calibrated on UGRC LIR samples. It is not valid for Salt Lake County, which uses the county layer. Test T-C1 sets the value. The slider sets 0 to 20.

Reference values. The first table was measured by this design on hand-selected circles (LIR, not cluster shapes):

| Sample | Source | Area | Units | Units per acre | Residential share of parcels |
|---|---|---|---|---|---|
| 9th and 9th, Salt Lake City | LIR | 360 m circle | 436 | 4.3 | 84 % |
| Downtown Salt Lake City (Main and 300 S) | LIR | 360 m circle | 395 | 3.9 | 57 % |
| Sugar House | County layer | 131-acre box | 2,669 | 20.3 | not measured |
| Point near Fort Union Blvd, Midvale area | LIR | 225 m circle | 299 | 7.6 | 96 % |
| Lehi Main Street | LIR | 225 m circle | 14 | 0.4 | 11 % |

The second table was measured by the revision: one 500 m × 500 m box (61.8 acres) for each center, both layers, parcels that intersect the box (section 6.5):

| Box center | County layer, units per acre | LIR, units per acre |
|---|---|---|
| 9th and 9th | 4.7 | 4.0 |
| Downtown (Main and 300 S) | 109.0 | 7.7 |
| Sugar House | 10.8 | 2.1 |
| Union, Fort Union area | 3.8 | 2.4 |

- With the county layer, all 4 Salt Lake County samples pass 3 units per acre. A threshold of 3 is thus probably true for almost every urban Salt Lake County cluster (estimate). It does not separate areas.
- Parcels that cross the box edge count in full, so the values are a little high (estimate).
- Nobody measured the density on real cluster shapes. AI-11a measures it on the cluster shapes of "Your rule" and "Suggested" in the same 6 areas as T-C1, and writes the table into `area-intel-tests.md` before T-C1.
- The Lehi Main Street sample (LIR, 0.4) fails 3 units per acre. The couple may want that area.

### 7.5 PostGIS SQL

```sql
CREATE OR REPLACE FUNCTION core.amenity_clusters(
  -- Defaults = "Your rule" (section 7.6).
  p_categories      text[]           DEFAULT ARRAY['restaurant','fast_food','coffee','wine_bar','winery','brewery'],
  p_min_count       int              DEFAULT 3,     -- the place itself counts (PostGIS minpoints)
  p_eps_m           double precision DEFAULT NULL,  -- NULL: core.area.block_m of the rule area
  p_res_mode        text             DEFAULT 'count',  -- 'off', 'count' or 'density'
  p_res_dist_m      double precision DEFAULT NULL,  -- NULL: the cluster distance
  p_min_res_units   double precision DEFAULT 1,     -- mode 'count'
  p_min_units_acre  double precision DEFAULT 3,     -- mode 'density'. Not calibrated (section 7.4).
  p_include_unknown boolean          DEFAULT false,
  p_exclude_chains  boolean          DEFAULT false,
  p_region          text             DEFAULT NULL)  -- 'utah', 'boise' or NULL
RETURNS TABLE (
  part_key text, cluster_no int, n_places int,
  n_restaurant int, n_fast_food int, n_coffee int, n_wine int, n_brewery int,
  res_units double precision, buffer_acres double precision, units_per_acre double precision,
  place_ids bigint[], shape_m geometry, shape geometry)
LANGUAGE sql STABLE PARALLEL SAFE AS $$
WITH pts AS (
  SELECT p.id, p.category, p.geom_m,
         CASE WHEN p_eps_m IS NULL THEN 'a' || a.id::text ELSE a.region END AS pkey,
         COALESCE(p_eps_m, a.block_m) AS eps
  FROM core.place p
  JOIN core.area a ON a.id = p.rule_area_id
  WHERE p.category = ANY (p_categories)
    AND p.hidden_at IS NULL
    AND (p.status = 'open' OR (p_include_unknown AND p.status = 'unknown'))
    AND (NOT p_exclude_chains OR p.brand IS NULL)
    AND (p_region IS NULL OR a.region = p_region)
),
lab AS (
  -- eps is constant inside each partition, because it comes from the area or from p_eps_m.
  SELECT pts.*,
         ST_ClusterDBSCAN(pts.geom_m, pts.eps, p_min_count)
           OVER (PARTITION BY pts.pkey ORDER BY pts.id) AS cid
  FROM pts
),
cl AS (
  SELECT lab.pkey, lab.cid, max(lab.eps) AS eps,
         count(*)::int                                           AS n_places,
         count(*) FILTER (WHERE lab.category = 'restaurant')::int AS n_restaurant,
         count(*) FILTER (WHERE lab.category = 'fast_food')::int  AS n_fast_food,
         count(*) FILTER (WHERE lab.category = 'coffee')::int     AS n_coffee,
         count(*) FILTER (WHERE lab.category IN ('wine_bar','winery'))::int AS n_wine,
         count(*) FILTER (WHERE lab.category = 'brewery')::int    AS n_brewery,
         array_agg(lab.id ORDER BY lab.id)                       AS place_ids,
         ST_ConcaveHull(ST_Collect(lab.geom_m), 0.5)             AS hull
  FROM lab
  WHERE lab.cid IS NOT NULL
  GROUP BY lab.pkey, lab.cid
),
res AS (
  SELECT cl.*,
         -- Map footprint: the hull plus half the cluster distance.
         ST_Buffer(cl.hull, cl.eps / 2)                          AS shape_m,
         -- Residential area: the hull plus the residential distance (not the footprint).
         ST_Buffer(cl.hull, COALESCE(p_res_dist_m, cl.eps))      AS res_area
  FROM cl
)
SELECT r.pkey, r.cid, r.n_places,
       r.n_restaurant, r.n_fast_food, r.n_coffee, r.n_wine, r.n_brewery,
       u.units,
       ST_Area(r.res_area) / 4046.8564                              AS buffer_acres,
       u.units / NULLIF(ST_Area(r.res_area) / 4046.8564, 0)         AS units_per_acre,
       r.place_ids, r.shape_m, ST_Transform(r.shape_m, 4326)
FROM res r
CROSS JOIN LATERAL (
  SELECT COALESCE(sum(pp.units), 0)::double precision AS units
  FROM core.parcel_point pp
  WHERE pp.is_res
    AND ST_Intersects(pp.geom_m, r.res_area)
) u
WHERE p_res_mode = 'off'
   OR (p_res_mode = 'count'   AND u.units >= p_min_res_units)
   OR (p_res_mode = 'density' AND u.units / NULLIF(ST_Area(r.res_area) / 4046.8564, 0) >= p_min_units_acre)
ORDER BY r.n_places DESC;
$$;
```

- `cluster_no` (the `cid`) starts at 0 in each partition. The stored key is thus (`rule_id`, `part_key`, `cluster_no`) (section 6.7).

Notes:

- `ST_ClusterDBSCAN` puts a place in a cluster when it has `p_min_count` places (itself included) within the distance, or when it is within the distance of such a place. This is the owner's "within 1 block are there 3+" with chains of such groups.
- DBSCAN joins a long street of places into one long cluster. The largest measured cluster had 422 places at 240 m (downtown Salt Lake City). The popup shows the length of each cluster.
- A border place near two clusters goes to one of them. `ORDER BY id` makes the result repeatable.
- A cluster where all places share one point (a mall) shows as a circle.
- Speed target: under 1 s for the full function on about 7,000 category places (estimate). The research Python test clustered 4,371 points in 0.02 s. Nobody has run the SQL on PostGIS. AI-11a measures it.
- The place input already has the loader filters of section 7.1 (confidence, BrightQuery-only rows hidden, duplicates hidden).

Listing relation (a view, not stored):

```sql
CREATE VIEW core.listing_cluster AS
SELECT l.id AS listing_id, c.rule_id, c.part_key, c.cluster_no,
       ST_Distance(ST_Transform(l.geom::geometry, 5070), c.geom_m) AS distance_m
FROM core.listing l
JOIN core.amenity_cluster c
  ON ST_DWithin(ST_Transform(l.geom::geometry, 5070), c.geom_m, 800);  -- 800 m: design value
```

### 7.6 UI controls

| Control | Type | Default |
|---|---|---|
| Presets | Buttons in this order: "Your rule", "Suggested", each saved rule | "Your rule" until T-C1 selects the default |
| Categories | Check boxes: restaurant, coffee shop, wine bar, brewery, fast food | All five ("Your rule") |
| Minimum count | Number, 2 to 10 | 3 ("Your rule"). "Suggested": 4 (design value). |
| Distance | Slider, 50 to 400 m, and a button "1 block for this area" | Area value (240, 150 or 120 m) |
| Open status | "Open only" or "Open and unknown" | Open only |
| No chains | Switch | Off ("Your rule"). "Suggested": on (design value). |
| Homes nearby | Mode: "Any homes" (count, minimum 1), "Homes per acre" (slider 0 to 20) or "Off". Distance: same as the cluster distance, or a value. | "Any homes" within 1 block ("Your rule"). "Suggested": homes per acre, value from T-C1. |
| Intent | "Live near" (green) or "Avoid" (red) | Live near |
| Save as rule | Name, intent, color. Stored in `core.cluster_rule`. The AI can read and write rules through MCP. | |

Preset values:

| Preset | Categories | `min_count` | Distance | Chains | `res_mode` | Residential value |
|---|---|---|---|---|---|---|
| Your rule | restaurant, fast food, coffee, wine bar, brewery | 3 | area `block_m` | included | `count` | `min_res_units` 1 within `block_m` |
| Suggested | restaurant, coffee, wine bar, brewery | 4 | area `block_m` | excluded | `density` | `min_units_acre` from T-C1 (provisional 3, not calibrated) |

- The map draws each cluster as a polygon in the rule color. The popup shows the count for each category, the home count, the units per acre, the cluster length and the place list with each status and its reason.
- A listing card shows "Inside cluster X" or "320 m from cluster X" for each saved rule.
- The listing filter sheet gets "Near a Live-near cluster (within N m)" and "Not near an Avoid cluster".
- A slider change sends a new query 300 ms after the person stops the slider. The function runs in the database. It sends no outbound request.
- MCP: `get_clusters(rule_id or parameters, region)` (read) and `save_cluster_rule` (write, member and admin). `search_listings` gets the two cluster filters.

### 7.7 Refresh schedule

| Job | When | Requests (estimate) |
|---|---|---|
| Overture places load (B1) | Monthly, about 7 days after each release. The next release is 2026-11-18, so the first load is on or after 2026-11-25. | Reads of the S3 release with a bounding box for each region |
| OSM places load with lifecycle tags (B2) | Weekly (the proposal job) | 2 to 4 Overpass queries |
| Residential parcel points (B3, B4, B5) | Yearly, in November after the new tax roll. A paged B3 import spreads over 3 or more days. | B3: 1 file if a download exists, else 200 or fewer pages at 80 or fewer each day. B4: about 14 pages (LIR) or about 18 pages (layer 51, estimate from 35,732 parcels). B5: 2 files. |
| Cluster recompute for each saved rule | After each places load, and each night when a person changed a place status | 0 |
| Foursquare (B6) | Monthly, only after T-O1 selects it | 1 file set |

## 8. Rules that protect the home IP address

### 8.1 Hosts

All requests go through `scout.egress` (`proposal-data-first.md` section 6). Each host below is a `jobs.provider` row. `services*.arcgis.com` rows also have a path-prefix list (work package PC-4 of `subsystem-property-context.md`). Each provider is disabled after a new install.

| Host (path prefix) | Use | Gap | Daily limit (design value) |
|---|---|---|---|
| `apps.saltlakecounty.gov` | P1, P2, P3, B3 | 2 s (3 s in B3) | 300. B3 uses 80 or fewer each day. |
| `maps.slc.gov` | P6, A4, A15, A16 | 2 s | 100 |
| `services1.arcgis.com` (`/99lidPhWCzftIe9K/`, `/taguadKoI1XFwivx/`, `/WHM6qC35aMtyAAlN/`) | P4, P5, P8, A12 to A14, A17 to A21, B4 (LIR fallback) | 2 s (3 s in B4) | 300 |
| `services.arcgis.com` (`/pA2nEVnB6tquxgOW/`) | A1 | 2 s | 100 |
| `services2.arcgis.com` (`/dgGjZc6xAH5m5JyP/`, `/nAPVXppTJAHM40Se/`) | P12 to P15, A22, A25 | 2 s | 200 |
| `services5.arcgis.com` (`/rObWD7PYeLl9jJPT/`) | P7, P9 to P11, A5, A6, B4 (layer 51) | 2 s (3 s in B4) | 100 |
| `services9.arcgis.com` (`/XRrSFvEwSsReIxuA/`) | A24 | 2 s | 50 |
| `gis2.southjordanutah.gov` | A23 | 2 s | 50 |
| `gis.achdidaho.org` | A7, A8 | 2 s | 100 |
| `gisp.itd.idaho.gov` | A9 | 2 s | 50 |
| `swidrdc.org` | A10, A11 | 2 s | 50 |
| `www.udottraffic.utah.gov` (optional) | A2 | 6 s ("ten calls every 60 seconds") | 50 |
| `511.idaho.gov` (optional) | A3 | 6 s | 50 |
| `adacountyassessor.org` | B5 | 10 s | 5 |
| Overture S3 host | B1 | Library default. Monthly. | Monthly job only |
| `overpass-api.de` | B2 | 30 s. Retry with a long wait after HTTP 502. | 10 |
| Shovels API host (record it at test T2) | House permits after a T2 pass | 5 s | 400 credits each month |
| `huggingface.co` (fallback only) | B6 | Monthly | Monthly job only |

### 8.2 Limits for the report

1. A tap, a favorite or an MCP call creates a job row only. Only the `worker` sends requests.
2. At most 20 reports each day for all users (design value).
   - A button or MCP request number 21 gets state `refused` with reason `daily_limit`.
   - A favorite is never refused. Over the limit it gets state `queued_next_day`. The worker runs it after midnight, inside the limit of the next day.
   - A favorite job is small (1 or 2 requests), so it uses little of the limit.
3. At most 1 refresh in 24 hours for each listing (design value).
4. MCP `request_listing_report`: 10 calls each day for each user (design value).
5. The cache times of section 3.5 apply before any request.
6. One host gets at most 12 requests for one report, pages included (design value). The largest planned load is 8 (`services1.arcgis.com`, Salt Lake County). Over the cap the remaining layers of that host get outcome `budget`.
7. The block rule of the proposal applies. An HTTP 403 or 429 pauses the provider. The report shows the layer as `blocked`. After 3 blocks in sequence the provider is disabled, and the owner gets a notice.
8. A layer with 3 failed reports in sequence gets `fail_streak = 3`. The Jobs page shows it. The admin decides to set it `off`.
9. The worker never opens a city portal, a recorder page, an agenda PDF or a plat image. These are links for a person.
10. The deny list in code stays (`redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com` and the portal image hosts).
11. The Utah County ArcGIS server (`maps.utahcounty.gov`) returns HTTP 401. It is not in the allowlist. The Utah County property page is a link only.
12. The global pause of the proposal stops the report jobs too.
13. The per-host gap is global. `scout.egress` holds one lock for each provider (a Postgres advisory lock). Two reports or a report and a bulk job at the same time keep the gap of 2 s or more on one host.
14. Report jobs run in the Procrastinate queue `interactive` with one reserved worker slot. A report starts within 5 s while a long job runs (AI-4 check).

### 8.3 Request count for one report (estimate from the layer lists)

One request for each layer, no paging. A2 and A3 count only when the optional key exists.

| Listing area | Parcel | House permits | Activity and plans | Total (full report) | Hosts | Favorite |
|---|---|---|---|---|---|---|
| Salt Lake City | 6 (P1, P2, P3, P4, P5, P6) | 0 extra (A16 serves both) | 11 (A1, A2, A4, A15, A16, A17, A18 × 2, A19 × 2, A20) | 17 (16 without A2) | 4 to 5 | 2 (P1, A16) |
| Other Salt Lake County city | 5 (P1 to P5) | 0 (portal link) | 8 to 10 (A1, A2, A17, A18 × 2, A19 × 2, A20, plus A22, A23 × 2 or A24) | 13 to 15 | 3 to 5 | 1 (P1) |
| Lehi | 5 (P7, P9, P10, P11, P5). P8 only as fallback. | 0 (portal link) | 5 (A1, A2, A5, A6, A21. P10 serves the plan part.) | 10 (11 with P8) | 3 to 4 | 1 (P7) |
| Boise | 6 (P12, P13, P14, P15 × 2, A14 shared) | 0 extra (A13 serves both) | 13 (A3, A7 × 2, A8 × 2, A9 × 4, A10, A11, A12, A13) | 19 (18 without A3) | 5 to 6 | 2 (P12, A13) |
| Other Ada County city | 6 (P12, P13, P14, P15 × 2, A25 shared) | 0 (portal link) | 11 (A3, A7 × 2, A8 × 2, A9 × 4, A10, A11) | 17 (16 without A3) | 4 to 5 | 1 (P12) |

- A layer that has more records than one page allows adds up to 2 requests (section 3.4 step 7). Dense areas can thus need a few more requests (estimate: 0 to 4 for each report).
- Add 1 Shovels query after a T2 pass in that area.
- Monthly estimate: fewer than 100 full reports, so fewer than 2,500 requests with paging and favorites (estimate), spread over about 14 government hosts.
- Yearly bulk import: about 220 requests (B3 200 or fewer over 3 or more days, B4 about 14 to 18, B5 2) on three hosts. B3 needs 1 request if a file download exists.

### 8.4 Rule that selects the route for each host (test T-A1)

- T-A1 runs 2 full reports in each of the 5 listing areas (10 reports, about 150 requests, estimate), over 2 days.
- Requests for each host in the test (estimate from section 8.3): `services1.arcgis.com` about 42 (about 21 each day), `apps.saltlakecounty.gov` about 12, `services2.arcgis.com` about 22, `services.arcgis.com` about 6, `maps.slc.gov` about 8, `services5.arcgis.com` about 12, `gis.achdidaho.org` about 16, `gisp.itd.idaho.gov` about 16, `swidrdc.org` about 8. Each value is under the daily limit of section 8.1.
- If a host answers each request with HTTP 200 and no `error` object: keep the live route for that host.
- If a host gives HTTP 403 or 429 one time: stop the test on that host. Pause the provider. Retry one time after 7 days (design value) with one request. If it fails again, set its layers to `off` and show the agency link.
- If a host gives an error or a timeout on 2 or more of its requests: retry those layers on the next day with backoff. If they fail again, set them to `off`. Record the reason in `state_note`.
- No result of the test starts a weekly or nightly import. A bulk read runs only on request, one time, for a box around one listing.

## 9. Monthly cost

| Item | Cost |
|---|---|
| Government GIS services (all layers in section 5) | 0 USD |
| Overture, OSM, Ada Assessor files, UGRC | 0 USD |
| UDOT Traffic and Idaho 511 keys (optional) | 0 USD (free keys) |
| Shovels free plan (only after a T2 pass) | 0 USD. Never upgrade (599 USD each month). |
| Foursquare OS Places (fallback only) | 0 USD (free account) |
| "Open in Google Maps" link | 0 USD (no key, no Google account for the app) |
| RealtyAPI | 0 USD extra. Test T1 uses 2 detail credits inside the listing budget. |
| New containers | None |
| **Total extra each month** | **0 USD** |
| **One-time cost** | **0 USD** |

Plat and document images are not part of the app. Salt Lake County charges 5 USD for a 24-hour image login. Ada County charges 1 USD for each page copy. A person pays only when the person opens a copy.

## 10. Owner actions

1. **Confirm the rule change that you asked for:** a button or an AI request creates one full report job. A new favorite creates one small job (permits on the house). The worker sends the requests with the limits of section 8.2. This replaces rule 1 of `subsystem-property-context.md` section 7.
2. **Approve 2 RealtyAPI detail credits** for one Lehi listing and one Ada County listing (test T1). The credits verify the APN formats.
3. **Optional:** create a free UDOT Traffic developer account and an Idaho 511 account. Read their terms. Store each key like the RealtyAPI key. Without the keys, the report has no live state closures. Claude does not create these accounts.
4. **Optional:** ask Salt Lake City if the "Active Planning Petitions" and "Active Building Permits" layers still update.
5. **Optional (from `subsystem-property-context.md`):** create a free Shovels account for test T2.
6. **Test T-C1, about 30 minutes:** with your wife, look at the clusters of "Your rule" and "Suggested" on the map in six areas that you know (for example 9th and 9th, Sugar House, downtown Salt Lake City, a Fort Union strip, Lehi Main Street, Hyde Park in Boise). Select the default preset, the minimum count and, for a density rule, the homes-per-acre value. AI-11a gives you the measured density of each cluster first.
7. **Test T-O1, about 1 hour:** check 30 random "open" places in Salt Lake County and 30 in the Boise area on your phone (Google Maps or a visit). Mark each closed place with "Mark closed". The app counts the result.
8. **Only if T-O1 fails for Boise:** create a free Hugging Face account and accept the Foursquare dataset terms.

## 11. Work packages

All code runs in the existing `app` and `worker` containers.

| ID | Goal | Files (planned) | Depends on | Acceptance checks (pass or fail) |
|---|---|---|---|---|
| AI-1 | Schema | `scout/db/migrations/*_area_intel.sql` | PC-1, core schema | Migrations apply on an empty database. A `core.listing_item_link` row with zero item ids or two item ids is refused. `core.place.status` is a generated column in the first `core.place` migration, and it gives the expected value in 7 fixture cases: user closed over Overture open, OSM closed over Overture open, Overture `permanently_closed`, `temporarily_closed` gives open, `gone` with OSM open gives open, `gone` alone gives unknown, no votes gives unknown. The explorer and the MCP filters still read `status`. `geom_m` is filled for an inserted place. `core.city_link` holds the rows of the old `core.permit_portal`. `core.amenity_cluster` accepts two rows with the same `rule_id` and `cluster_no` and different `part_key`. `core.gis_layer.parts` refuses an unknown value. |
| AI-2 | Layer catalog seed | `scout/data/gis_layers.yaml`, loader, tests | AI-1 | Each layer of section 5 has a row. Each `url` ends with a numeric layer id. One metadata request for each row confirms each `out_fields` entry before the row becomes `active`. A unit test fails if any `out_fields` entry matches `(?i)owner|own_|care_|applicant|contact|phone|e_?mail|mgr`. Only `slc_parcels` has `{*}`, and it has a non-empty `strip_fields`. `slc_petitions`, `slc_bldg_permits` and `mag_roadway` have state `stale`. No row uses `accela_Transportation`, the SLC CIP layers or `TIP_2026_2031_gdb`. `udot_projects` has the 5 statuses of section 3.4 and the deny pins 18818 and 18819. `itd_itip` has 4 rows (layers 3 to 6). The `parts` of each row follow section 5. |
| AI-3 | ArcGIS query client | `scout/connectors/arcgis.py`, tests with recorded fixtures | Egress module, PC-4 | Modes `radius`, `point`, `apn` and envelope build the parameters of section 3.3. Line layers send `maxAllowableOffset`. An HTTP 200 body with an `error` object gives an `error` outcome. A fixture with `exceededTransferLimit: true` makes the client page with `resultOffset`. After 3 pages the outcome is `truncated` with the count. A request outside the provider path prefixes is refused. A `distance` query to `apps.saltlakecounty.gov` is refused by a client rule. `strip_fields` are removed before the function returns (test with a fixture that has `OWN_NAME`). |
| AI-4 | Report job: activity and plans | `scout/jobs/area_report.py`, `scout/records/activity.py`, tests | AI-2, AI-3 | The fixture listing at 40.7319291, -111.8931668 selects exactly the Salt Lake City layers of section 8.3. A Lehi fixture selects the Lehi layers. Requests to one host are 2 s or more apart (clock mock). Two reports at the same time keep a gap of 2 s or more for each host (global provider lock). A report in the queue `interactive` starts within 5 s while a long job runs. An ACHD RITA fixture with `FINISH` before today gives no item. A UDOT fixture with 765 segments and 7 pins gives 5 items (statewide pins removed). A COMPASS fixture with "Built" gives no item. Boise child records group under the parent. Each item gets the correct band for distances 300 m, 700 m and 1,500 m. Plan items with a start year after 2031 go to the long-range group. A layer with HTTP 500 gives a `core.listing_report_layer` row with `error` and report state `partial`. A second report within the cache time sends 0 requests for cached layers. |
| AI-5 | Report job: parcel part | `scout/records/parcel_context.py`, tests | AI-4, PC-2, PC-4 | Fixture `15134280190000`: `market_value` 351,800, `taxable_value` 193,490, `tax_rate` 0.009611, polygon with 7 vertices, legal description parsed to lot "1 & 44", block "3" and 6 or more book-page numbers. Tax entities stored with `rate_info`, and no code sums them. Lehi: layer 51 first (id field `PARCELID` or `PARCEL_NO`), LIR when layer 51 has no parcel (mock). Owner fields of layer 51 never reach `raw.record` (test). Ada: APN query first. A buffer fixture with 101 parcels selects the parcel that contains the point, else the nearest. `HOMEEXEMPT` keeps its sign in storage. Trailing spaces are trimmed. |
| AI-6 | Report job: house permits | `scout/records/house_permits.py`, tests | AI-4, AI-5, PC-6a | Confirm the A16 `ParcelNumber` format with one query first. An SLC permit fixture with `ParcelNumber` `15-13-428-019-0000` links to parcel `15134280190000` with `relation = 'on_parcel'` and `source_stale = true`. A Boise fixture links by APN or by polygon. A `house_permit` request without the `parcel` part runs the primary parcel query (P1, P7 or P12) only. A listing with `parcel_apn` NULL uses the point query. The job sends 0 RealtyAPI requests (ledger test). An empty result shows the text "No record in this source. This does not prove that no permit exists. Check the city permit search." and the city link. A listing in a city with no layer shows the portal link and the APN. The Shovels call runs only when the area has a T2 pass, and it stops at 400 credits each month (mock). |
| AI-7 | Statewide event cache (optional) | `scout/connectors/udot_events.py`, `scout/connectors/idaho511.py` | AI-3, owner action 3 | The provider is disabled without a key. A cache younger than 15 minutes gives 0 requests. Two calls within 6 s are refused by the gap rule. The Idaho field map maps 28 fields and does not need `EventCategory` or `County`. |
| AI-8a | Report API, limits and favorite hook | `scout/api/area_report.py`, `scout/mcp/tools/area_report.py`, the `core.note` write path | AI-4 to AI-6 | The button creates a `core.listing_report` row and the app sends 0 outbound requests (ledger test). A new favorite (UI or MCP `save_note`) creates one `house_permit` job. A second favorite tap within the cache time creates none. Button request 21 of a day gets `refused` with `daily_limit`. Favorite number 21 of a day gets `queued_next_day` and runs on the next day. `get_listing_report` returns the stored report. `request_listing_report` refuses the 11th call of a day for one user. |
| AI-8b | Report UI and map | `scout/web/listing/AreaReport.*` | AI-8a | The report shows three bands, the `stale` label, the source list with the outcomes of section 3.2, the empty-permit text and the links. The parcel polygon and the activity items draw on the map for the open listing. The drawer shows the raw attributes. The status line shows "Waiting for tomorrow" for `queued_next_day`. |
| AI-9 | Residential parcel points (yearly) | `scout/connectors/parcel_points.py`, tests | AI-1, AI-3 | First, look for a county or UGRC file download with `num_housing_units` and use it if it exists. Else B3 pages with `resultOffset` and `maxAllowableOffset`, 80 or fewer pages each day, and computes `ST_PointOnSurface`. No polygon is kept. Lehi: compare layer 51 `TOTAL_UNIT_COUNT` with LIR `HOUSE_CNT` for 5 known apartment parcels. Use layer 51 if it counts their units, else LIR (`returnCentroid`). LIR residential count is 27,370 ± 2 % (27,149 Residential plus 221 Apartment and Condo, measured 2026-11-14). Ada `is_res` count is within 2 % of the distinct `PARCEL` values in `resichar.dbf`. The Sugar House box of section 6.5 sums to 2,669 units ± 5 % (the county data changes each year). The job sends 230 or fewer requests in total. |
| AI-10 | Open-status votes and loader filters | changes to `scout/connectors/overture_places.py` and `osm_places.py`, `scout/mcp/tools/place_status.py` | AI-1, proposal place connectors | A fixture with Overture `open` and an OSM `disused:amenity=restaurant` match within 60 m gives `closed` (the Current Fish & Oyster case). A GERS id absent in 2 releases gets `gone`. "Mark closed" in the UI and `set_place_status` in MCP write `status_user` and an audit row. The next load keeps `status_user`. The Overture load keeps `permanently_closed` target rows. A record with confidence under 0.7 is not loaded. A BrightQuery-only record is hidden. The "Cakes By Edith" fixture (two records, two sources, about 20 m apart) gives one visible place and one row with `duplicate_of` set. |
| AI-11a | Cluster function, rules and recompute | `scout/db/functions/amenity_clusters.sql`, `scout/jobs/cluster_recompute.py` | AI-1, AI-9, AI-10, AI-13 | Density fixture: 4 open places at the corners of an 80 m square (diagonal 113 m), homes inside the hull. For each `p_eps_m` value the expected `buffer_acres` is 65.3 (240 m), 30.9 (150 m) and 22.2 (120 m), each ± 2 %. With `p_res_mode = 'density'` and `p_min_units_acre = 3`: units = 6 × `buffer_acres` give 1 cluster, units = 1.5 × `buffer_acres` give 0. The same with 1 place marked closed and `p_min_count = 4` gives 0 clusters. "Your rule" fixture (count mode, `min_res_units` 1, eps = `block_m`): 1 home at 0.9 × eps outside the hull gives 1 cluster. 1 home at 1.2 × eps gives 0. `p_res_mode = 'off'` with 0 homes gives 1 cluster. A rule with area distances over Salt Lake City and Lehi, with one cluster in each area, stores 2 rows without a key error. The full function on real data takes under 1 s (measure 5 runs, report the median). Saved rules recompute after a load. A listing 300 m from a stored cluster shows in `core.listing_cluster`. Before T-C1, the job writes the density of each cluster of "Your rule" and "Suggested" in the 6 T-C1 areas into `area-intel-tests.md`. |
| AI-11b | Cluster map UI, listing card, filters and MCP | `scout/web/map/Clusters.*`, `scout/mcp/tools/clusters.py` | AI-11a | The preset buttons show "Your rule" first, with the values of section 7.6. The popup shows the counts, the home count, the units per acre and the place statuses. The listing card shows "Inside cluster X" or the distance. The filter sheet filters by cluster. `get_clusters` and `save_cluster_rule` work for member and admin. A slider change sends 1 query 300 ms after the stop. |
| AI-12a | Test T-A1 (agent) | `docs/rebuild/research/area-intel-tests.md` | AI-4 to AI-8a | 10 reports over 2 days. Each host has a recorded request count, a result and a route decision under section 8.4. |
| AI-12b | Record the owner tests T-C1 and T-O1 | `docs/rebuild/research/area-intel-tests.md`, seed data | AI-11b, owner actions 6 and 7 | T-C1: the selected preset and values are recorded and seeded. T-O1: the false-open rate for each region is recorded, with the decision of section 12, item 7. |
| AI-13 | Rule areas and city links seed | `scout/data/rule_areas.geojson`, `scout/data/city_links.yaml`, place loader change | AI-1 | 4 `core.area` rows with `is_rule_area = true` and `block_m` 240, 150, 150 and 120. The rows do not overlap. The "other Salt Lake County cities" polygon is Salt Lake County minus Salt Lake City. The place loader sets `rule_area_id` by point-in-polygon on these rows only. A place in Sugar House gets Salt Lake City. A place in Midvale gets the other-cities row. `core.city_link` has a `permit_portal` row with `verified = false` for each city of section 12, item 2. |

Order: AI-1, AI-13, AI-2, AI-3, then AI-4 and AI-5, then AI-6 and AI-8a, then AI-8b. The cluster track (AI-9, AI-10, AI-11a, AI-11b) can run in parallel after AI-13. AI-7 waits for the keys.

## 12. Risks and limits that the owner must know

1. **Permits on the house are mostly missing.** No permit found does not mean no permit. Check the city permit search. Only two cities have machine data:
   - Salt Lake City: open permits from 2021-01-04 to 2025-04-03 only. A finished (finaled) permit is not in the layer.
   - Boise: 166 high-impact permits, mostly commercial. Most houses: none.
   - For a typical house in both cities the machine result is probably empty (estimate). The report shows the city link on every result.
2. **Cities with no usable permit source** (link to the city search only): West Valley City, West Jordan, Sandy, South Jordan, Draper, Riverton, Murray, Taylorsville, Herriman, Millcreek, Cottonwood Heights, Holladay, Midvale, South Salt Lake, Bluffdale, unincorporated Salt Lake County and the metro townships, Lehi, Meridian, Eagle, Star, Kuna, Garden City and unincorporated Ada County. Shovels may help after test T2. Its coverage is not verified, and its free plan has 1 year of history. Kuna also has no future land-use layer in the Ada County services (critic check 2026-11-14).
3. **"Other houses getting worked on" is weak.** Outside the old Salt Lake City layer and the Boise high-impact layer, the report can show only right-of-way permits (Salt Lake City, Lehi, Ada County) and large developments (Boise, COMPASS, Draper). Work inside a house is not visible.
4. **Salt Lake City city layers are mostly not current.** On 2026-11-14, 4 of 5 city activity layers gave no current data: two closure layers failed all queries, the petition layer is stale (newest 2025-11-05), the building-permit layer is stale (newest 2025-04-03), and the CIP layers are from 2020 to 2022. Only `Active_Road_Closures` works (36 records). The primary city of interest thus depends on state and regional layers (UDOT, WFRC).
5. **Cities with no usable development-application source:** all Salt Lake County cities except Draper (approved developments only, not applications) and Salt Lake City (stale). Lehi has agendas only. The report shows the agenda link.
6. **Local road work:** most Salt Lake County cities have none. UDOT covers state roads. South Jordan and Millcreek publish capital projects. The Lehi long-range transport layer (MAG) is from 2021.
7. **Open status is not the truth.** Overture said "open" for about 78 % to 81 % of the places that OSM marks as closed (two matches). One closed restaurant stayed "open" for 11 months. Boise has almost no OSM closure tags (1 in the Boise box), so Boise status is mostly Overture alone. Its accuracy is not known before test T-O1. Rule for T-O1: if more than 10 % (design value) of the checked "open" places in a region are closed, enable Foursquare as a third vote for that region and repeat the check. If the rate stays above 10 %, the map shows "Open status: low confidence" for that region. Your own "Mark closed" stays the final check.
8. **The cluster defaults are not final.** With 3+ places at 1 block, many places fall in a cluster: Utah 82 % to 89 % (150 to 240 m), Boise 75 % (120 m). DBSCAN joins long streets into large clusters (422 places at 240 m). "Your rule" with "any homes within 1 block" is probably true for almost every cluster in the city (estimate). The homes-per-acre value of "Suggested" is not calibrated: with the county layer, all 4 Salt Lake County samples pass 3 units per acre. Test T-C1 sets the final values.
9. **Apartment units can be undercounted.** In the same 61.8-acre box, the UGRC LIR layer counted 477 units where the county layer counted 6,736 (downtown Salt Lake City, measured by the revision). Salt Lake County uses the county layer. Lehi (layer 51 or LIR) and Ada County (one unit for each `resichar.dbf` row) may undercount apartments (estimate). Dense apartment areas in Lehi and Boise can thus fail a density test.
10. **Distances are straight lines.** A cluster across a freeway or a rail line counts as near.
11. **Many hosts.** One full report depends on 3 to 6 government hosts and up to 19 layers (Boise). A host can change a layer id or stop a service without notice (UDOT already moved one service behind a token). The report shows each failed layer. It never hides one.
12. **Terms.** Nobody read the terms of UDOT Traffic, Idaho 511, WFRC, ACHD, ITD, COMPASS, City of Boise, Draper, South Jordan, Millcreek or Lehi. Salt Lake County forbids resale and sublicense. Ada County says "Do not re-distribute this record". The app is personal, has two users and publishes nothing.
13. **APN formats for Lehi and Ada County are not verified** (test T1). Ada parcel numbers have a letter prefix. A point or buffer match can select a neighbor parcel. The UI then shows "matched by location".
14. **Personal data is in some layers** (owner, applicant, phone, e-mail, staff names). The allowlist removes them. The Salt Lake City parcel layer needs `outFields=*`, so the worker strips the owner fields in memory before any storage. A unit test checks this (AI-3, AI-5).
15. **Taxing-entity rates do not add up to the county tax rate** (0.010237 against 0.009611). The report shows them as information only. Tax numbers stay in `subsystem-property-context.md`.
16. **Plats and recorded documents:** the app shows document numbers and links. Salt Lake County images cost 5 USD for a 24-hour login. Ada County copies cost 1 USD each page. Utah County images are free on its site.
17. **The Overture reader** (DuckDB on S3) opens its own connections. The places connector must route it through the egress allowlist (a proxy setting) or download the files through `scout.egress` first. This is a dependency on the places work of `proposal-data-first.md` section 7.1.
18. **Nobody executed the SQL** in this design. The PostGIS run time of the cluster function is a target, not a measurement.
19. **All requests come from the home IP address.** The volume is small (fewer than 2,500 requests each month to government hosts, estimate) and each host has a global gap and a daily limit. The block rule pauses a host at the first HTTP 403 or 429. No government layer is imported on a schedule. Only the yearly residential points (B3, B4, B5) are bulk reads.
20. **Overture lists about 1.85 times the official number of food places.** Some clusters can contain ghost or duplicate records. The loader filters (confidence, BrightQuery-only rows, duplicate merge) remove a part of them. After the BrightQuery filter, the Salt Lake Valley count is still 156 % of the official count. Your "Mark closed" and a hide action fix single places.
21. **Cluster edges.** At the default distance, a cluster on the Salt Lake City edge can show as two clusters. The slider with one distance for all removes the split.
22. **Plans:** the report shows plan items with a start year of 2031 or earlier by default. RTP phases map to start years by an estimate. Long-range items (after 2031) are in a closed group.
23. **Large layers can be cut off.** A layer with more records than 3 pages shows "truncated" with the count. Some Salt Lake City layers refuse paging.
