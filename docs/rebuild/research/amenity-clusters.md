# Open status of places and the amenity cluster rule

Research date: 2026-11-14.
Topic: open status for restaurants, coffee shops, wine bars and breweries, and a cluster rule near homes.
Areas: all of Salt Lake County, the city of Lehi, and the Boise area (Ada County).

## 1. Short answer

- **Open-status source:** Overture Maps Places `operating_status`, with OpenStreetMap (OSM) lifecycle tags as a second vote, and a manual "closed" mark in the app. Cost: **0 USD each month.**
- **Fallback:** Foursquare OS Places with the filter that Foursquare recommends (`date_closed` is empty and `date_refreshed` is less than 365 days old). Cost: 0 USD. It needs a free Hugging Face or Foursquare Portal account.
- **Refresh:** monthly, a few days after each Overture release. Load OSM in the same job.
- **Google:** a `businessStatus` check of about 7,000 places each quarter costs 0 USD if the job splits the work over two months. But the Google terms do not permit storage of the result or of content made from it. Thus Google cannot feed the stored cluster rule. Use Google only as a live view in the place card.
- **Cluster rule:** `ST_ClusterDBSCAN` in PostGIS on the open places of the selected categories. Then a residential test with parcel points and housing-unit counts. Section 9 gives the SQL.
- **"1 block":** measured from the OSM street grid. Salt Lake City downtown grid: 241 m between street centerlines. Other sample areas: median block face 98 to 136 m. Recommended defaults: 240 m in Salt Lake City, 150 m in other Salt Lake County cities and Lehi, 120 m in Boise.
- **Residential data:** parcels. Salt Lake County: county parcel layer (`property_type`, `num_housing_units`) or SGID LIR (`PROP_CLASS`, `HOUSE_CNT`). Lehi: SGID LIR for Utah County (`PROP_CLASS`). Ada County: the parcel layer plus the assessor file `resichar.dbf`.
- **Speed:** the rule runs on about 7,000 category places, not on all 70,000 places. A test in Python clustered 4,371 points in 0.02 s. The full SQL query with the residential test should take less than 1 s (estimate).

Key findings that control the result:

1. Overture misses many closures. In a test, OSM mappers had marked 27 places as closed. Overture still showed 21 of them (78%) as `open` in release 2026-10-21.0. One of them, Current Fish & Oyster, closed on 2025-11-08. OSM marked it closed 13 days later. Overture still said `open` 11 months later.
2. OSM is current in Salt Lake County but not in Boise. Utah box: median age of the last edit is 0.68 years, and 76 places have a lifecycle tag. Boise box: median age 2.52 years, and 1 place has a lifecycle tag.
3. Without a quality filter, a rule with 3 places in 150 m puts 72% to 89% of all places in a cluster. The rule needs the residential threshold and a "no chains" option to give useful clusters.

## 2. Method and limits

- I read `poi.md`, `data-api-fit.md`, `slc.md`, `boise-compare.md`, `code/content.md`, `local-records.md` and `design/subsystem-property-context.md`. I used their facts and did not repeat their research.
- **Overture:** I downloaded the places of two boxes from releases `2026-10-21.0` (current) and `2026-09-23.1` (previous) with DuckDB from the public S3 bucket.
  - Utah box: latitude 40.25 to 40.82, longitude -112.20 to -111.55. It holds Salt Lake County and Lehi. It also holds parts of Utah County outside the area of interest. Counts for this box are thus upper limits.
  - Boise box: latitude 43.40 to 43.81, longitude -116.52 to -116.00 (the same box as `poi.md`).
- **OSM:** three Overpass queries (food and drink places with lifecycle tags, street ways in 11 sample areas, and counts of land-use and building ways). Some attempts got HTTP errors because the server was at capacity. Total requests to `overpass-api.de`: 7.
- **Government GIS:** read queries to UGRC (`services1.arcgis.com`), the Salt Lake County GIS, the Ada County GIS and the Idaho ABC search form.
  - **Rule note:** I sent 21 requests to `services1.arcgis.com`. The limit was 20. Eight of the requests had a wrong geometry format and returned no data. I then stopped all requests to that host.
- **Cluster test:** I wrote a small DBSCAN in Python with the same definition as PostGIS. I did not run PostGIS, because no PostGIS server is available on this computer. The SQL in section 9 is not executed. I checked it against the PostGIS documentation.
- I did not send a request to a listing portal. I did not read `.env` files or the credentials file.
- Each number that I did not measure or read has the label "estimate".

## 3. Question 1: sources of open status

| Source | Field or signal | Update frequency | Access method | Areas |
|---|---|---|---|---|
| Overture Maps Places | `operating_status`: `open`, `permanently_closed`, `temporarily_closed`, or empty | Monthly release. Each release stays for 60 days. Next release 2026-11-18 (`poi.md`). | Public GeoParquet on S3. DuckDB or the `overturemaps` CLI. No account. | Both |
| Foursquare OS Places | `date_closed`, `date_refreshed`, and an unresolved `closed` flag | Monthly. 23 release folders from 2024-12-03 to 2026-10-15 (measured). | Hugging Face (gated, automatic approval) or the Foursquare Places Portal with a token. The public S3 bucket is now empty (measured). | Both |
| OSM | Lifecycle prefixes `disused:`, `was:`, `closed:`, `abandoned:` on `amenity`, and `shop=vacant`. `check_date` on some places. | Continuous edits. Geofabrik extracts each day. | Overpass API or Geofabrik `.osm.pbf` | Both. Good in Utah, weak in Boise. |
| Utah DABS licensee list | An active license for a bar, restaurant, tavern, brewery, winery or distillery | The report showed "Data Last Updated" on the same day (`poi.md`). Licenses renew each year. | Looker Studio report only. No confirmed file download. | Utah |
| Idaho ABC license search | License type (Retail, Brewer, Winery and others), add-ons such as "Wine by the glass", status `ISSUED` or `PENDING`, county filter | Not stated | Public web form at `apps.isp.idaho.gov/AbcReporting/license/search`. A plain GET request returned no rows. No export found. | Idaho |
| Salt Lake County Health Department | Food establishment inspections and current health closures | "Inspection reports update every weekday evening." | Web portal (`public.cdpehs.com`). No list export found. | Salt Lake County |
| Utah County Health Department | Restaurant inspection search | Not found | Web search page (sources from 2011 and earlier). Not verified. | Lehi |
| Central District Health (Ada County) | "Establishment Records" with status Active, Pending, Unregulated | Not found | `secure.cdh.idaho.gov` license browser. The connection was refused on 2026-11-14. Not verified. | Boise |
| Salt Lake City business licenses | Monthly PDF lists of new license applications | Monthly | PDF only. The city says: "We do not provide the list in any format other than what is posted." No closure list. | Salt Lake City only |
| Boise city licenses | Food and Beverage Establishment License | Not found | No public list found | Boise |
| Lehi business licenses | Not researched in depth | - | No public list found | Lehi |

Notes:

- The Overture `operating_status` is new. Overture set all values to empty in the May 2026 release. Since June 2026, a value exists only "where we are actively receiving signals". The signals come from Meta, TomTom, Tripadvisor and Uber.
- Since release 2026-10-21, Overture chooses the status "by majority vote across a place's contributing sources". The `sources` list names the source of the status.
- Health and license sources show if a business holds a permit. They do not show a closure date. None of them has an API or a file download that I could confirm. They are useful for a manual check of one place, not for a monthly load.

## 4. Question 2: accuracy for closures

### 4.1 Overture (measured)

Target places (restaurant, coffee, wine bar, brewery) in release 2026-10-21.0:

| Box | Places | `open` | `permanently_closed` | Empty |
|---|---|---|---|---|
| Utah box | 5,192 | 4,104 (79%) | 371 (7%) | 717 (14%) |
| Boise box | 1,815 | 1,482 (82%) | 106 (6%) | 227 (13%) |

Source of the status (Utah box): the Overture signal pipeline for 4,143 places, BrightQuery for 323 places, Uberall for 9 places, none for 717 places.

Change from release 2026-09-23.1 to release 2026-10-21.0 (places with the same ID):

| Box | open to closed | empty to open | IDs removed | IDs added |
|---|---|---|---|---|
| Utah box | 175 (3.4%) | 70 | 55 | 116 |
| Boise box | 68 (3.8%) | 13 | 27 | 50 |

- 150 of the 175 new closures in the Utah box have Foursquare as the main source. These Foursquare records are old. The median Foursquare `update_time` of closed places is 2025-08-19.
- Records with Meta as the main source almost never get a closure. Utah box: 5 closures in 2,922 Meta records. Meta records have a fresh `update_time` (2026-10-12). Thus a Meta record is "open" until it leaves the dataset.

**Test against OSM closures (Utah box):**

- OSM has 76 food and drink places with a lifecycle tag. 43 of them have a name.
- 27 of these named places have an Overture record with a similar name within 60 m.
- Overture status of these 27 places: `open` 21 (78%), `permanently_closed` 3, empty 3.
- The OSM closure edits date from 2025-02-16 to 2026-11-11.
- Two cases have a news source:
  - Current Fish & Oyster: last service on 2025-11-08 (Gastronomic SLC, Axios). OSM edit: 2025-11-21. Overture: `open`, source BrightQuery, record date 2026-10-14.
  - Laziz Kitchen: KSL reported the closure in June 2026. Overture: `open`, source Meta.
- Limit: the sample is small. I did not verify the other closures with a third source. An OSM edit can also be wrong, or the business can have moved.

**Reverse test:** 371 Overture records in the Utah box are `permanently_closed`. Only 15 of them (4%) match an active OSM place within 60 m. 6 of these 15 OSM places had an edit or a `check_date` in 2026. These 6 can be false closures in Overture or old data in OSM.

**Result:** Overture is good at closures that come from Foursquare and BrightQuery. It is slow or blind for many others. The delay can be more than 11 months. Overture publishes no accuracy number for this field. I found no published study of it.

### 4.2 OSM (measured)

| Box | Active places | Median age of last edit | Edited in the last year | Edited more than 3 years ago | Lifecycle tags (closed) | `shop=vacant` | `check_date` less than 1 year old |
|---|---|---|---|---|---|---|---|
| Utah box | 3,318 | 0.68 years | 56% | 11% | 76 | 92 | 257 |
| Boise box | 959 | 2.52 years | 14% | 33% | 1 | 3 | 17 |

- In Salt Lake County, OSM mappers mark closures quickly. The Current Fish & Oyster case took 13 days.
- In Boise, OSM gives almost no closure signal.

### 4.3 Foursquare OS Places (documentation)

- `date_closed` is "the date the POI was marked as closed in our database". It "does not necessarily mean the POI actually closed on this date".
- Foursquare's own example for open places: `date_closed` is empty and `date_refreshed` is within the last 365 days.
- I did not download the file. I did not measure its accuracy.

### 4.4 Licenses and permits (documentation)

- Utah DABS licenses renew each year. Restaurant licenses run from November 1 to October 31. Bar licenses run from July 1 to June 30. Beer-only licenses run from March 1 to the end of February.
- Thus a closed licensee can stay on the list for up to 12 months (my inference). The DABS page does not say what happens when a business closes.
- I found no delay data for health permits or city licenses.

## 5. Question 3: Google business status

- `businessStatus` is a field of the **Pro** SKU: Place Details Pro, Text Search Pro or Nearby Search Pro.
- Prices (Google price list, 2026-11-14):

| SKU | Free cap each month | Price for 1,000 after the cap |
|---|---|---|
| Text Search Essentials (IDs Only) | Unlimited | None listed |
| Place Details Essentials (IDs Only) | Unlimited | None listed |
| Place Details Pro | 5,000 | 17 USD |
| Text Search Pro | 5,000 | 32 USD |
| Nearby Search Pro | 5,000 | 32 USD |

Cost for about 7,000 places each quarter (the target count in section 4.1 is 7,007):

| Method | All in one month | Split over two months (3,500 each) |
|---|---|---|
| Text Search IDs Only, then Place Details Pro | 2,000 x 17 / 1,000 = **34 USD each quarter** | **0 USD** |
| Text Search Pro only | 2,000 x 32 / 1,000 = **64 USD each quarter** | **0 USD** |

Terms (Google policy page):

- The app can store the place ID with no time limit.
- The app cannot store other Places content. The policy says "Don't create content based on Google Maps Content".
- `poi.md` found that Places API content cannot show on a non-Google map. The Places UI Kit is the exception.
- An ID-only Place Details request refreshes an ID at no charge. A `NOT_FOUND` answer means the ID is obsolete. Google says that an ID "may become obsolete if a business closes or moves". This is a weak signal, because an ID can also change for other reasons.

**Result:** the free cap is enough. But a stored "closed" flag from Google breaks the terms. The cluster rule must use stored data. Thus Google is not the open-status source. Use the Places UI Kit in the place card. It shows the live Google status to the user, as `poi.md` recommends.

## 6. Question 4: category codes

### 6.1 Overture (`taxonomy.primary`, measured in release 2026-10-21.0)

| App group | Overture values | Utah box | Boise box |
|---|---|---|---|
| Restaurant | All values with `taxonomy.hierarchy[2] = 'restaurant'` (for example `restaurant`, `mexican_restaurant`, `pizza_restaurant`, `bar_and_grill_restaurant`) | 4,559 incl. fast food | 1,390 incl. fast food |
| Fast food (separate option) | `fast_food_restaurant` | 585 | not split |
| Coffee shop | `coffee_shop`, `coffee_roastery`, `cafe` | 567 | 290 |
| Wine bar | `wine_bar`, `winery`, or `wine_bar` in `taxonomy.alternates` | 8 + 7 | 23 + 38 |
| Brewery | `brewery`, `beer_bar`, `beer_garden` | 47 | 71 |

- `basic_category` is coarser. It puts `wine_bar`, `pub`, `cocktail_bar` and `sports_bar` into `bar`. Use `taxonomy.primary` for the wine bar test.
- The `categories` property was removed in September 2026. `taxonomy` and `basic_category` replaced it.
- `casual_eatery` (bakery, sandwich shop, ice cream) is a separate level-2 group. Offer it as an option in the UI.

### 6.2 Foursquare OS Places

- Each place has `fsq_category_ids` and `fsq_category_labels`. The labels are paths such as "Dining and Drinking > Bar > Irish Pub".
- I could not read the category table. The documentation shows it only in an embedded viewer, and the category file on Hugging Face needs an account.
- Match on the last part of the label: "Restaurant" (and its children), "Coffee Shop", "Café", "Wine Bar", "Winery", "Brewery", "Beer Bar", "Beer Garden". Read the IDs from the categories file at load time. I did not verify the IDs.

### 6.3 OSM

| App group | OSM tags |
|---|---|
| Restaurant | `amenity=restaurant`. Option: `amenity=fast_food`. |
| Coffee shop | `amenity=cafe`. `cuisine=coffee_shop` marks a coffee shop. Utah box: 237 of 377 cafes have it. |
| Wine bar | `amenity=bar` or `amenity=pub` with `drink:wine=served` or "wine" in the name. `craft=winery`. Do not use `shop=wine` (a store). |
| Brewery | `craft=brewery`, or `microbrewery=yes` on a bar, pub or restaurant. Also `amenity=biergarten`. |

- The OSM wiki has no wine bar tag. It says to tag a place where the bar is not the main activity with the main activity and `bar=yes`.

### 6.4 How to separate a wine bar from a bar

Use this order. The first true test sets the group.

1. Overture `taxonomy.primary` is `wine_bar` or `winery`.
2. Overture `taxonomy.alternates` holds `wine_bar`.
3. OSM `craft=winery`, or OSM `drink:wine=served` on a bar.
4. The place is in `alcoholic_beverage_venue` and the name holds "wine", "vino" or "enoteca".
5. A user or the AI sets the group by hand. The manual value wins.

- In Idaho, the ABC search has a "Wine by the glass" add-on. It can confirm a wine bar by hand. I did not get result rows from the form.
- Measured effect: the Utah box has only 8 places with `wine_bar` as the primary category. Rule 4 adds a few places, such as "Stanza Italian Bistro & Wine Bar". Wine bars are rare in Salt Lake County. A cluster rule that needs a wine bar will find few clusters.

## 7. Question 5: what is "1 block"

### 7.1 Measurements (OSM street ways, 2026-11-14)

Method: I took all ways with `highway` = primary, secondary, tertiary, residential, unclassified, living_street or trunk. An intersection is a node with three or more neighbors. A block face is the street length between two intersections. I dropped faces shorter than 30 m (median islands and turn lanes).

| Sample area | Faces | Median | 25th percentile | 75th percentile | 90th percentile |
|---|---|---|---|---|---|
| Salt Lake City downtown | 347 | 128 m | 101 m | 233 m | 239 m |
| Salt Lake City Central City and Liberty Wells | 367 | 120 m | 87 m | 177 m | 241 m |
| Salt Lake City Sugar House | 282 | 118 m | 94 m | 220 m | 247 m |
| Salt Lake City Avenues | 224 | 126 m | 125 m | 127 m | 127 m |
| Sandy | 291 | 105 m | 82 m | 196 m | 299 m |
| West Jordan | 266 | 105 m | 76 m | 187 m | 277 m |
| Lehi old town | 214 | 130 m | 123 m | 133 m | 158 m |
| Lehi new subdivisions (Holbrook, Thanksgiving Point) | 161 | 136 m | 79 m | 249 m | 406 m |
| Boise downtown | 249 | 110 m | 103 m | 116 m | 119 m |
| Boise North End | 333 | 98 m | 95 m | 99 m | 110 m |
| Boise southeast | 342 | 98 m | 71 m | 168 m | 265 m |

Salt Lake City main grid along Main Street (centerline to centerline, measured):

| Streets | Distance |
|---|---|
| North Temple to South Temple | 244 m |
| South Temple to 100 South | 240 m |
| 100 South to 200 South | 241 m |
| 200 South to 300 South | 245 m |
| 300 South to 400 South | 241 m |
| 400 South to 500 South | 240 m |
| 500 South to 600 South | 243 m |

- The Salt Lake City grid block is about 241 m. Mid-block streets and alleys cut many blocks. That gives the lower median face of 120 to 128 m.
- Suburban areas have short faces in subdivisions and long faces on arterial roads (75th percentile 187 to 249 m).
- Boise grid blocks are about 100 to 116 m.

### 7.2 Recommendation

- Store one default distance for each area in an `area` table. Show a slider in the UI.

| Area | Default distance | Reason |
|---|---|---|
| Salt Lake City | 240 m | One main grid block (241 m measured). |
| Other Salt Lake County cities | 150 m | Above the median face (105 m). Below the 75th percentile (187 to 196 m). |
| Lehi | 150 m | Old town 130 m. New areas 136 m median. |
| Boise (all) | 120 m | Grid blocks 98 to 116 m. |

- The distance is a straight line, not a walk distance. A walk distance needs a street routing step. That step is not necessary for this rule.

## 8. Question 6: data for "residential within 1 block"

| Data | Salt Lake County | Lehi | Ada County | Result |
|---|---|---|---|---|
| Parcel land use | County layer `Land/MapServer/1`: `property_type` code, `num_housing_units` (measured). SGID LIR: `PROP_CLASS` Residential 339,728, Commercial - Apartment & Condo 6,548 (measured), `HOUSE_CNT`. | SGID LIR for Utah County with `PARCEL_CITY = 'LEHI'`: Residential 27,149, Apartment & Condo 221, Commercial 1,061, Tax Exempt 4,904, empty 2,098 (measured). | Parcel layer 5: `PROPCODE` R 182,631, L 36,169, C 11,933, M 7,967, F 2,191 (measured). The codes are not documented. Samples: L is often a condo, F is farm land. Also `ZONING` (R-1C, R-6, MX-5). The file `resichar.dbf` has 185,840 residential rows (`boise-compare.md`). | **Best.** Official, free, with a unit count in Salt Lake County. |
| Address points | `UtahAddressPoints`, `PtType`: Residential 429,092, Commercial 67,052 (measured) | `PtType`: Residential 25,524, Commercial 664 (measured) | `Address_Points` layer 21: 275,693 points, no use type (measured) | Good in Utah. Not usable in Ada County. |
| OSM `landuse=residential` | 4,280 ways and 92 relations in the Utah box (measured) | Same box | 4,289 ways in the Boise box (measured) | Volunteer polygons. Uneven edges and coverage. A fallback only. |
| Building footprints | OSM: 512,028 building ways in the Utah box, 160,720 with a residential building type (measured) | Same box | OSM: 211,806 building ways in the Boise box (measured) | Many footprints have no type. Not needed when parcels exist. |

**Recommendation:**

- Import one point for each parcel (the label point or centroid) with two fields: `is_res` and `units`. Do not import the polygons for this rule.
  - Salt Lake County: `is_res` is true for `PROP_CLASS` in ('Residential', 'Commercial - Apartment & Condo'). Take `units` from `HOUSE_CNT`, or from `num_housing_units` in the county layer.
  - Lehi: the same rule on the Utah County LIR layer. I did not check if Utah County fills `HOUSE_CNT`. If it is empty, count 1 unit for each residential parcel.
  - Ada County: `is_res` is true when the parcel has a row in `resichar.dbf`. Count 1 unit for each row (estimate of the unit count). Use `PROPCODE = 'R'` as a fallback.
- Size: about 680,000 points for the three areas (400,000 + 35,000 + 241,000, from the parcel counts). About 100 MB with the index (estimate).
- Refresh: one time each year. The LIR layers update each year. The Ada files update two times each month, but a yearly load is enough.

**Measured effect:** a test of "any residential parcel within the distance" is always true. Four sample clusters in Salt Lake County had 46 to 31,230 housing units within the cluster radius plus 150 m (county layer, measured). Thus the test needs a minimum count. Recommended default: 50 housing units (estimate). Tune it in the UI.

## 9. Question 7: the cluster rule in PostGIS

### 9.1 Tables

```sql
-- One row for each area. block_m is the default "1 block" distance.
CREATE TABLE area (
  id       int PRIMARY KEY,
  name     text NOT NULL,          -- 'Salt Lake City', 'Salt Lake County other', 'Lehi', 'Boise'
  block_m  double precision NOT NULL,
  geom     geometry(MultiPolygon, 4326) NOT NULL
);

-- One row for each place. The loader sets grp from section 6.
CREATE TABLE place (
  id            text PRIMARY KEY,               -- Overture GERS ID
  name          text,
  grp           text,                           -- 'restaurant','fast_food','coffee','wine_bar','brewery', or NULL
  primary_cat   text,                           -- Overture taxonomy.primary
  brand         text,                           -- NULL = not a chain
  confidence    real,
  ov_status     text,                           -- Overture operating_status
  osm_status    text,                           -- 'open' or 'closed' from the OSM match
  fsq_closed    date,                           -- Foursquare date_closed, if loaded
  user_status   text,                           -- manual value: 'open' or 'closed'
  open_state    text GENERATED ALWAYS AS (
    CASE
      WHEN user_status IS NOT NULL               THEN user_status
      WHEN osm_status = 'closed'                 THEN 'closed'
      WHEN fsq_closed IS NOT NULL                THEN 'closed'
      WHEN ov_status = 'permanently_closed'      THEN 'closed'
      WHEN ov_status IN ('open','temporarily_closed') OR osm_status = 'open' THEN 'open'
      ELSE 'unknown'
    END) STORED,
  area_id       int REFERENCES area(id),
  geom          geometry(Point, 4326) NOT NULL,
  geom_m        geometry(Point, 5070) NOT NULL  -- the loader sets ST_Transform(geom, 5070)
);
CREATE INDEX place_grp_state ON place (grp, open_state);
CREATE INDEX place_geom_m    ON place USING gist (geom_m);

-- One point for each parcel.
CREATE TABLE parcel_pt (
  parcel_id  text,
  area_id    int,
  is_res     boolean NOT NULL,
  units      int NOT NULL DEFAULT 0,
  geom_m     geometry(Point, 5070) NOT NULL
);
CREATE INDEX parcel_pt_res_geom ON parcel_pt USING gist (geom_m) WHERE is_res;
```

Notes:

- EPSG:5070 (CONUS Albers, meters) covers Utah and Idaho with one SRID. Distance error is about 1% at these latitudes (estimate). UTM zone 12 (Utah) and zone 11 (Boise) are more exact, but they need two SRIDs.
- A temporary closure counts as open. The owner asked only about places that are closed for good.

### 9.2 Function

```sql
CREATE OR REPLACE FUNCTION amenity_clusters(
  p_groups          text[]           DEFAULT ARRAY['restaurant','coffee','wine_bar','brewery'],
  p_min_count       int              DEFAULT 3,
  p_eps_m           double precision DEFAULT NULL,  -- NULL: use area.block_m
  p_res_dist_m      double precision DEFAULT NULL,  -- NULL: same as the cluster distance
  p_min_res_units   int              DEFAULT 50,    -- 0: no residential test
  p_include_unknown boolean          DEFAULT false, -- true: count places with no status
  p_exclude_chains  boolean          DEFAULT false,
  p_area_ids        int[]            DEFAULT NULL)  -- NULL: all areas
RETURNS TABLE (
  area_id int, cluster_id int, n_places int,
  n_restaurant int, n_fast_food int, n_coffee int, n_wine_bar int, n_brewery int,
  res_units bigint, res_parcels bigint,
  place_ids text[], geom geometry)
LANGUAGE sql STABLE PARALLEL SAFE AS $$
WITH pts AS (
  SELECT p.id, p.grp, p.area_id, p.geom_m,
         COALESCE(p_eps_m, a.block_m) AS eps
  FROM place p
  JOIN area a ON a.id = p.area_id
  WHERE p.grp = ANY (p_groups)
    AND (p.open_state = 'open' OR (p_include_unknown AND p.open_state = 'unknown'))
    AND (NOT p_exclude_chains OR p.brand IS NULL)
    AND (p_area_ids IS NULL OR p.area_id = ANY (p_area_ids))
),
lab AS (
  -- eps is constant inside each partition, because it comes from the area.
  SELECT pts.*,
         ST_ClusterDBSCAN(geom_m, eps, p_min_count)
           OVER (PARTITION BY area_id ORDER BY id) AS cid
  FROM pts
),
cl AS (
  SELECT area_id, cid, max(eps) AS eps,
         count(*)                                   AS n_places,
         count(*) FILTER (WHERE grp = 'restaurant') AS n_restaurant,
         count(*) FILTER (WHERE grp = 'fast_food')  AS n_fast_food,
         count(*) FILTER (WHERE grp = 'coffee')     AS n_coffee,
         count(*) FILTER (WHERE grp = 'wine_bar')   AS n_wine_bar,
         count(*) FILTER (WHERE grp = 'brewery')    AS n_brewery,
         array_agg(id ORDER BY id)                  AS place_ids,
         -- Footprint: hull of the points plus half the cluster distance.
         ST_Buffer(ST_ConcaveHull(ST_Collect(geom_m), 0.5), max(eps) / 2) AS shape
  FROM lab
  WHERE cid IS NOT NULL
  GROUP BY area_id, cid
)
SELECT cl.area_id, cl.cid, cl.n_places::int,
       cl.n_restaurant::int, cl.n_fast_food::int, cl.n_coffee::int,
       cl.n_wine_bar::int, cl.n_brewery::int,
       r.units, r.parcels,
       cl.place_ids,
       ST_Transform(cl.shape, 4326) AS geom
FROM cl
CROSS JOIN LATERAL (
  SELECT COALESCE(sum(pp.units), 0) AS units, count(*) AS parcels
  FROM parcel_pt pp
  WHERE pp.is_res
    AND ST_DWithin(pp.geom_m, cl.shape, COALESCE(p_res_dist_m, cl.eps))
) r
WHERE p_min_res_units = 0 OR r.units >= p_min_res_units
ORDER BY cl.n_places DESC;
$$;
```

Examples:

```sql
-- Owner example: 3 or more places within 1 block, with residential within 1 block.
SELECT * FROM amenity_clusters();

-- Coffee and breweries only, 4 or more, 200 m, no chains, Boise only.
SELECT * FROM amenity_clusters(ARRAY['coffee','brewery'], 4, 200, NULL, 50, false, true, ARRAY[4]);
```

Notes:

- `minpoints` in `ST_ClusterDBSCAN` counts the point itself. Thus `p_min_count = 3` means "this place plus 2 others within the distance".
- DBSCAN chains clusters. A long street with places every 100 m gives one long cluster. This is correct for a corridor such as a main street. The UI can show the length of each cluster.
- A border point near two clusters goes to one of them at random. The `ORDER BY id` makes the result repeatable.
- The query treats each area as one partition. A cluster that crosses an area edge splits into two parts. The areas in scope do not touch each other, except the Salt Lake City edge with its neighbors. Use one partition for all of Salt Lake County if this is a problem, and take the distance of the city where the point is.
- **Listing link:** to mark a listing near a cluster, use `ST_DWithin(listing.geom_m, cluster.geom_m, d)`. Store the result of the default rule in a table `amenity_cluster` after each monthly load. Then the listing filter is fast.

### 9.3 Test result (Python DBSCAN, Overture 2026-10-21.0, measured)

Filter: confidence 0.7 or more, not `permanently_closed`. Groups: restaurant (with fast food), coffee, wine bar, brewery.

| Box | Places | Distance | Min count | Clusters | Places in a cluster | Largest cluster |
|---|---|---|---|---|---|---|
| Utah box | 4,371 | 150 m | 3 | 329 | 3,586 (82%) | 237 |
| Utah box | 4,371 | 240 m | 3 | 250 | 3,890 (89%) | 422 |
| Boise box | 1,583 | 110 m | 3 | 164 | 1,149 (73%) | 157 |

Same test without chains (`brand` is empty) and without fast food:

| Box | Places | Distance | Min count | Clusters | Places in a cluster |
|---|---|---|---|---|---|
| Utah box | 2,929 | 150 m | 3 | 293 | 72% |
| Utah box | 2,929 | 150 m | 5 | 152 | 53% |
| Utah box | 2,929 | 240 m | 5 | 135 | 69% |
| Boise box | 1,001 | 110 m | 3 | 94 | 57% |
| Boise box | 1,001 | 110 m | 5 | 34 | 37% |

- Strip malls on arterial roads make most small clusters. The "no chains" option and a minimum count of 4 or 5 give fewer and more useful clusters.
- The largest cluster in the Utah box is downtown Salt Lake City. In the Boise box it is downtown Boise.
- One cluster of 53 places is at one point. It is probably a shopping mall where all places share one coordinate. The UI can show such a cluster as a point.

## 10. Question 8: user controls and speed

### 10.1 Controls in the UI

| Control | Type | Default |
|---|---|---|
| Categories | Check boxes: restaurant, fast food, coffee, wine bar, brewery. Option: casual eatery, bar. | restaurant, coffee, wine bar, brewery |
| Minimum count | Number, 2 to 10 | 3 |
| Distance | Slider, 50 to 400 m, with a "1 block for this area" button | Area value (240, 150 or 120 m) |
| Open status | "Open only" or "Open and unknown" | Open only |
| No chains | Switch | Off |
| Residential test | Distance (default: same as cluster distance) and minimum housing units (0 = off) | Same distance, 50 units |
| Intent | "Live near" (green) or "Avoid" (red) | Live near |
| Save as rule | Name, intent, color. Stored in a `cluster_rule` table. The AI can read and write rules through MCP. | - |

- The map shows each cluster as a polygon. The popup shows the counts for each group, the housing units and the list of places.
- A listing card shows "inside cluster X" or "N m from cluster X" for each saved rule.
- A "Mark as closed" button on each place sets `user_status`. The AI can also set it through MCP. This value wins over all sources.

### 10.2 Speed

- The rule does not touch all 70,000 places. The category filter leaves about 7,000 places (7,007 in the two boxes, measured).
- My Python DBSCAN with a grid index clustered 4,371 points in 0.02 s on this computer (measured). PostGIS uses compiled code and should be in the same range (estimate).
- The residential step does one index lookup for each cluster. At about 300 clusters and about 680,000 parcel points with a GiST index, this should take less than 0.5 s (estimate).
- **Target:** less than 1 s for the full function. This is fast enough for a slider. Send a new query 300 ms after the user stops the slider.
- Store the result of each saved rule after the monthly load. The map then reads a table and does not run the function.

## 11. Question 9: options and recommendation

### 11.1 Options

| Option | What | Cost each month | Fit |
|---|---|---|---|
| A. Overture + OSM lifecycle + manual mark | Overture status as the base. OSM closure tags win. The user can mark a place. | 0 USD | Strong |
| B. Foursquare OS Places | `date_closed` empty and `date_refreshed` less than 365 days old | 0 USD. Needs a free account. | Possible (fallback) |
| C. Add Foursquare to option A as a third vote | Same as A plus Foursquare `date_closed` | 0 USD | Possible. Add it if option A misses too many closures in Boise. |
| D. Google Place Details Pro `businessStatus` each quarter | 7,000 places, split over two months | 0 USD (34 USD if in one month) | Not viable. The terms forbid storage and derived content. |
| E. Utah DABS and Idaho ABC license lists | Active alcohol licenses | 0 USD | Weak. No file download. Alcohol places only. Manual use only. |
| F. Health department permits | Inspection portals | 0 USD | Weak. No export. Use only to check one place by hand. |
| G. City business licenses | SLC monthly PDFs of new licenses | 0 USD | Not viable. No closures. PDF only. Salt Lake City only. |

### 11.2 Recommendation: option A

1. Load Overture places each month for the three areas. Keep confidence 0.7 or more. Read `operating_status`.
2. Load OSM food and drink places with the lifecycle tags in the same job. Match them to Overture by name and 60 m distance. Set `osm_status`.
3. Compute `open_state` as in section 9.1. Order of priority: user mark, OSM closed, Foursquare closed (if loaded), Overture closed, open.
4. Recompute the stored cluster rules after the load.
5. Show the Google Places UI Kit in the place card. The user sees the live Google status. The app stores nothing from it.
6. Give the user and the AI a "Mark as closed" action.

**Schedule:**

| Job | When | Cost |
|---|---|---|
| Overture load | Monthly, about one week after each release (next: 2026-11-18) | 0 USD |
| OSM load | Monthly, in the same job. Weekly is possible. | 0 USD |
| Cluster rules | After each load | 0 USD |
| Parcel points | Yearly | 0 USD |
| Foursquare (fallback or third vote) | Monthly, after each release | 0 USD |

**Total cost: 0 USD each month.**

**Limit in Boise:** OSM gives almost no closure signal there. Boise will depend on Overture. Add Foursquare (option C) for Boise if the couple finds many closed places on the map.

### 11.3 Fallback: option B

- Load Foursquare OS Places each month from Hugging Face.
- Keep a place when `date_closed` is empty and `date_refreshed` is less than 365 days old.
- Use it if Overture changes the field, stops the signal pipeline, or proves wrong in Boise.

## 12. Items that I did not find or did not verify

- The Foursquare category IDs. Read them from the Foursquare categories file at load time.
- The accuracy of Foursquare `date_closed` in these areas. I did not download the data.
- An export from the Utah DABS report, the Idaho ABC search, the Salt Lake County health portal, the Utah County health portal or the Central District Health license browser.
- The meaning of the Ada County `PROPCODE` values. No domain is in the layer metadata.
- If Utah County fills `HOUSE_CNT` for Lehi parcels.
- The real run time of the SQL in PostGIS. I did not run it.
- Residential counts for all clusters. I measured only four sample clusters, because of the request limit.
- A published accuracy study of Overture `operating_status`.

## 13. Sources

Overture:

- Release notes 2026-10-21 (majority vote, `sources` attribution, counts): https://docs.overturemaps.org/blog/2026/10/21/release-notes/
- Places guide (taxonomy since December 2025, `categories` removed in September 2026, monthly release): https://docs.overturemaps.org/guides/places/
- Place schema (`operating_status`, `confidence`): https://docs.overturemaps.org/schema/reference/places/place/
- "Keeping Overture Places Fresh with Combined Signals" (blank by default since May 2026, signals from Meta, TomTom, Tripadvisor and Uber): https://overturemaps.org/?p=2503
- Release notes 2025-09-24 (first `operating_status`, all values "open"): https://docs.overturemaps.org/blog/2025/09/24/release-notes/
- Data (measured): `s3://overturemaps-us-west-2/release/2026-10-21.0/theme=places/type=place/` and `s3://overturemaps-us-west-2/release/2026-09-23.1/theme=places/type=place/`

Foursquare:

- OS Places schema (`date_closed`, `date_refreshed`, `closed` flag): https://docs.foursquare.com/data-products/docs/places-os-data-schema
- Access (Places Portal, token, Iceberg): https://docs.foursquare.com/data-products/docs/access-fsq-os-places
- Hugging Face dataset (open-place example filter): https://huggingface.co/datasets/foursquare/fsq-os-places
- Release folders (measured): https://huggingface.co/api/datasets/foursquare/fsq-os-places/tree/main/release
- Category documentation: https://docs.foursquare.com/data-products/docs/categories

OpenStreetMap:

- Lifecycle prefix: https://wiki.openstreetmap.org/wiki/Lifecycle_prefix
- `amenity=bar`: https://wiki.openstreetmap.org/wiki/Tag:amenity=bar
- Overpass API (measured): https://overpass-api.de/api/interpreter

Google:

- Data fields and SKUs (`businessStatus` is Pro): https://developers.google.com/maps/documentation/places/web-service/data-fields
- Price list: https://developers.google.com/maps/billing-and-pricing/pricing
- Policies (storage, derived content): https://developers.google.com/maps/documentation/places/web-service/policies
- Place IDs (free refresh, `NOT_FOUND`): https://developers.google.com/maps/documentation/places/web-service/place-id

Licenses and permits:

- Utah DABS license information (renewal periods, Looker Studio list): https://abs.utah.gov/licenses-permits/license-information/
- Idaho ABC: https://isp.idaho.gov/abc/
- Idaho ABC license search (measured form): https://apps.isp.idaho.gov/AbcReporting/license/search
- Salt Lake County inspection reports: https://www.saltlakecounty.gov/health/inspection/
- Salt Lake County inspection portal: https://public.cdpehs.com/UTEnvPbl/ESTABLISHMENT/WelcomePage.aspx
- Central District Health food page: https://cdh.idaho.gov/eh-food.php
- Central District Health license browser (connection refused): https://secure.cdh.idaho.gov/cdhpublic/LicenseBrowser.aspx/
- Utah County restaurant inspections (2011 article): https://www.deseret.com/2011/11/25/20389786/utah-county-restaurant-inspections-available-online
- Salt Lake City new business license lists: https://www.slc.gov/Finance/business-licensing/license-data/
- Boise Food and Beverage License: https://www.cityofboise.org/departments/city-clerk/licensing/food-and-alcohol-beverage/food-and-beverage-license/

Closure evidence:

- Current Fish & Oyster closure (Gastronomic SLC): https://gastronomicslc.com/2025/10/25/current-fish-oyster-in-downtown-slc-announces-closure/
- Current Fish & Oyster closure (Axios): https://www.axios.com/local/salt-lake-city/2025/11/03/current-fish-under-current-closing

Parcels and residential data (measured):

- SGID LIR Salt Lake County: https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Parcels_SaltLake_LIR/FeatureServer/0
- SGID LIR Utah County: https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Parcels_Utah_LIR/FeatureServer/0
- Utah address points: https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/UtahAddressPoints/FeatureServer/0
- Salt Lake County parcels: https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1
- Ada County parcels: https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5
- Ada County address points: https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Address_Points/FeatureServer/21

PostGIS:

- `ST_ClusterDBSCAN`: https://postgis.net/docs/ST_ClusterDBSCAN.html

Earlier research in this repository:

- `docs/rebuild/research/poi.md`
- `docs/rebuild/research/data-api-fit.md`
- `docs/rebuild/research/slc.md`
- `docs/rebuild/research/boise-compare.md`
- `docs/rebuild/code/content.md`

## Verification

Verifier run: 2026-11-14. I opened each primary source again. I recomputed the measured numbers with my own scripts on the raw Overture and OSM files of this run. I also queried the Overture S3 release, the OSM history API and the UGRC LIR layers directly.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | `operating_status` empty by default since May 2026. Values since June 2026 only where signals arrive (Meta, TomTom, Tripadvisor, Uber). No accuracy number. | Confirmed | https://overturemaps.org/?p=2503 (the page gives only a coverage count: 8.5 million US POIs refreshed. The scope is the United States.) |
| 2 | Since 2026-10-21, majority vote across sources. `sources` names the status source. | Confirmed | https://docs.overturemaps.org/blog/2026/10/21/release-notes/ (also: status coverage rose from about 23.7% to 32.5%) |
| 3 | 27 OSM-closed Utah places match Overture within 60 m. 21 (78%) are `open`. | Confirmed (approximately) | Own match on the same Overpass and Overture files: 31 matches, 25 `open` (81%), 3 `permanently_closed`, 3 empty. The count depends on the name threshold. My looser match includes some non-target or chain matches (JOANN, two Starbucks). https://overpass-api.de/api/interpreter |
| 4 | Current Fish & Oyster closed 2025-11-08. OSM marked it 2025-11-21. Overture showed `open` (BrightQuery) in October 2026. | Corrected | Closure date and OSM date are correct. The record's main source is BrightQuery, but the `operating_status` source is `Overture-signals` (update 2026-10-13, confidence 1.0). Direct query of `s3://overturemaps-us-west-2/release/2026-10-21.0/`. OSM way 595951167, version 7: https://api.openstreetmap.org/api/0.6/way/595951167/history.json. Closure: https://gastronomicslc.com/2025/10/25/current-fish-oyster-in-downtown-slc-announces-closure/ |
| 5 | Foursquare `date_closed` is the mark date. Example open filter: `date_closed` empty and `date_refreshed` within 365 days. | Confirmed | https://docs.foursquare.com/data-products/docs/places-os-data-schema and https://huggingface.co/datasets/foursquare/fsq-os-places |
| 6 | `businessStatus` is Pro. Place Details Pro: 5,000 free, then 17 USD per 1,000. 7,000 places each quarter split over two months cost 0 USD. | Confirmed | https://developers.google.com/maps/documentation/places/web-service/data-fields and https://developers.google.com/maps/billing-and-pricing/pricing |
| 7 | Only place IDs can be stored indefinitely. "Don't create content based on Google Maps Content". A stored Google closed flag is not permitted. | Confirmed | https://developers.google.com/maps/documentation/places/web-service/policies (exact phrase under Section 3.2.3(c). Latitude and longitude can be cached for 30 days only.) |
| 8 | SLCo LIR: Residential 339,728, Apartment & Condo 6,548. Lehi: Residential 27,149. | Confirmed | https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/Parcels_SaltLake_LIR/FeatureServer/0 and .../Parcels_Utah_LIR/FeatureServer/0 (group-by queries) |
| 9 | `ST_ClusterDBSCAN` is a window function. Core point counts itself. Since PostGIS 2.3.0. | Confirmed | https://postgis.net/docs/ST_ClusterDBSCAN.html |

### Open item now resolved

- Utah County fills `HOUSE_CNT` for Lehi. Lehi residential parcels: "1" 25,230, "2" 48, "3" 3, "4" 8, empty 1,860.
- `HOUSE_CNT` is a String field (length 10) in the LIR layer. The loader must cast it to an integer.

### Calculation checks

- Section 4.1 tables: all counts reproduced (5,192 / 4,104 / 371 / 717 and 1,815 / 1,482 / 106 / 227). Sums and percentages are correct.
- Section 9.3: all DBSCAN results reproduced. One difference: Utah 150 m, min 3 gives 328 clusters in my run, not 329. Border-point order can cause this. It does not change the result.
- Google cost: 2,000 x 17 / 1,000 = 34 USD and 2,000 x 32 / 1,000 = 64 USD are correct. Note: Text Search returns up to 20 places in one request, so 64 USD is an upper limit.
- Parcel point total: 399,432 + 35,433 + 240,891 = 675,756. "About 680,000" is correct.
- Error 1: Section 1 says "3 places in 150 m puts 72% to 89%". At 150 m the range is 72% to 82%. The 89% value is at 240 m.
- Error 2: Section 10.2 says "all 70,000 places". The two boxes hold 89,032 + 34,268 = 123,300 places in release 2026-10-21.0.
- Error 3: The Boise test used 110 m. The recommended Boise default is 120 m. At 120 m, min 3: 160 clusters, 75% of places. No chains and no fast food: 97 clusters, 60%.
- Note: `temporarily_closed` occurs on 0 target places in each box. The rule to count it as open has no effect now.

### Weakest part of the recommendation

- The default cluster rule does not separate areas. At the defaults (min 3, 150 to 240 m), 82% to 89% of open places fall in a cluster.
- DBSCAN chains corridors into very large clusters (largest: 422 places at 240 m).
- The residential test sums units within the buffered cluster shape. The sum grows with cluster size. The report measured 46 to 31,230 units. Thus 50 units is almost always true.
- Result: the default rule can mark almost every arterial strip as a cluster. The couple then gets little signal from it.
- Second risk: the Overture signal pipeline actively asserts `open` for closed places (Current Fish & Oyster, Laziz Kitchen). Boise has almost no OSM closure votes to correct this.

### Decision

- The recommendation stays valid: option A at 0 USD each month, with the corrections above.
- Change the cluster defaults: use "no chains" and no fast food as the default, and minimum count 4 or 5.
- Change the residential test to a measure that does not grow with cluster size. Examples: residential units within the distance of each core place, or the residential share of parcels in the cluster buffer.
