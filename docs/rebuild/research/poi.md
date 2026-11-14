# Place data for the Scout Guide rebuild

Research date: 2026-11-14.
Topic: restaurants, coffee shops, wineries, breweries, shopping and entertainment in the Salt Lake City area.
The same sources must also cover the Boise area, because the owner wants to compare the two areas.

## 1. Short answer

- **Base layer:** Overture Maps Places. The app stores it in PostGIS. The cost is 0 USD.
- **Free supplement:** OpenStreetMap (OSM) tags for opening hours and cuisine. The cost is 0 USD.
- **Enrichment for ratings and hours:** Google Places. The app stores only the Google place ID. The app shows live ratings, hours and photos with the Google Places UI Kit when a user opens a place.
- **Fallback:** OSM as the only stored layer, with an "Open in Google Maps" link on each place. This option needs no Google API key.
- **Monthly cost:** 0 USD (estimate) for two users. The full 50 USD budget stays available for listing data.
- **Home IP risk:** none found. Each recommended source is an official download or an official API. The plan has no scrape traffic.

Three findings control this result:

1. No open source gives ratings. Overture, Foursquare OS Places and OSM have no rating field.
2. Each source that gives ratings forbids storage. Google permits storage of the place ID only. Yelp permits a 24-hour cache. Tripadvisor permits storage of the location ID only.
3. Google forbids the display of Places API content together with a non-Google map. The Places UI Kit is the exception that Google permits on a non-Google map.

## 2. Method

- I read `scout/backend/app/services/overpass.py`.
- I read vendor documentation, price pages and terms of use. Each fact has a URL in section 11.
- I measured counts on 2026-11-14 with public data:
  - OSM: three Overpass API queries (Salt Lake County, a Salt Lake Valley bounding box, Ada County with Davis County).
  - Overture: release `2026-10-21.0`, GeoParquet files on the public S3 bucket, DuckDB queries with a bounding box filter.
  - BLS QCEW: 2025 annual establishment counts for each county, from the public BLS CSV files.
  - TTB: the wine producer CSV file and the spirits producer CSV file.
  - Open Brewery DB: the public API.
- Bounding boxes:
  - Salt Lake Valley: latitude 40.45 to 40.82, longitude -112.15 to -111.75. This box holds 2,651 of the 2,684 OSM food and drink places in Salt Lake County (99%).
  - Boise (Ada County, populated part): latitude 43.40 to 43.81, longitude -116.52 to -116.00.
- The web search budget for this workflow ended before I completed all checks. Section 10 lists the items that I did not check.

## 3. What the current code does

File: `scout/backend/app/services/overpass.py`.

- The file gets campgrounds only (`tourism=camp_site` and `tourism=caravan_site`). It gets no restaurants, shops or other places.
- It sends one Overpass query for a bounding box. It tries three endpoints in sequence.
- It sends a `User-Agent` header. A code comment says that the public endpoint gives HTTP 406 without this header.
- It writes rows to the `campgrounds` table with an `osm:<type>/<id>` key.
- Test result on 2026-11-14 from the owner's computer:
  - `overpass-api.de` gave HTTP 502 ("server is currently at capacity") three times. The fourth request was successful. The next two queries were successful on the first try.
  - `overpass.kumi.systems` and `maps.mail.ru` did not answer in 30 seconds.
- Conclusion: the Overpass pattern is correct, but the job needs a retry with a longer wait. Two of the three endpoints in the code did not answer today.

## 4. Source comparison

### 4.1 License, price, storage, bulk download

| Source | License | Price | Storage rule | Bulk download |
|---|---|---|---|---|
| OpenStreetMap | ODbL 1.0 | Free | Storage is permitted. Attribution is necessary. A public copy of a changed database must use the same license. | Geofabrik state extract (Utah: 172 MB `.osm.pbf`, built each day, with daily diff files). Overpass API for small areas. |
| Overture Maps Places | CDLA-Permissive-2.0 for most records. Apache-2.0 for Foursquare records. CC0-1.0 for AllThePlaces records. | Free | Storage is permitted. No share-alike rule. | GeoParquet on public S3. The `overturemaps` CLI or DuckDB reads only the rows in a bounding box. One release each month. Old releases stay for 60 days. |
| Foursquare OS Places | Apache-2.0 | Free | Storage is permitted. Keep the `NOTICE.txt` attribution. | Parquet through the Foursquare Places Portal (free account and token, Iceberg catalog), Hugging Face (access gate) or Snowflake. The public S3 bucket stopped in October 2025 for new releases. |
| Google Places API (New) | Google Maps Platform terms | Pay for each request. Free cap each month for each SKU: 10,000 (Essentials), 5,000 (Pro), 1,000 (Enterprise). | Place ID: storage with no time limit. Latitude and longitude: 30 days maximum. All other content: no storage. No use together with a non-Google map. | None. The terms forbid bulk copy. |
| Yelp Places API | Yelp API terms | Base plan 229 USD each month. **More than the budget.** | 24-hour cache maximum. Business ID: storage with no time limit. Analysis of the data is not permitted. | None. |
| Tripadvisor Content API | Tripadvisor API terms | The old Content API ended on 2026-08-31. The replacement is "Terra". Terra Discover: 1,000 billable entities free one time, then 0.015 USD for each entity. | Location ID only. No storage of other content. | None. |

### 4.2 Price details

**Google Places API (New)**, price for each 1,000 requests after the free cap:

| SKU | Free cap each month | Price for 1,000 |
|---|---|---|
| Text Search Essentials (IDs Only) | Unlimited | No charge shown |
| Place Details Essentials (IDs Only) | Unlimited | No charge shown |
| Place Details Essentials | 10,000 | 5 USD |
| Place Details Pro | 5,000 | 17 USD |
| Place Details Enterprise (rating, hours, price level) | 1,000 | 20 USD |
| Place Details Enterprise + Atmosphere (reviews) | 1,000 | 25 USD |
| Nearby Search Pro / Text Search Pro | 5,000 | 32 USD |
| Nearby Search Enterprise / Text Search Enterprise | 1,000 | 35 USD |
| Place Details Photos | 1,000 | 7 USD |
| Places UI Kit Query | 10,000 | 1 USD |
| Places UI Kit Pro | 5,000 | 5 USD |
| Maps Grounding Essentials (Google MCP server) | 10,000 | 7 USD |

- A third-party source says that Google needs a billing account, also for free use. I did not check this on a Google page.

**Yelp Places API:**

| Plan | Price each month | Extra 1,000 calls | Content limits |
|---|---|---|---|
| Base | 229 USD | 5.91 USD | No photos. No review text. |
| Enhanced | 299 USD | 6.57 USD | 3 photos. 3 review excerpts. |
| Premium | 643 USD | 14.13 USD | 12 photos. 7 review excerpts. |

- Each plan includes 30,000 calls each month, with a limit of 5,000 calls each day.
- The trial gives 5,000 calls in 30 days. Yelp permits the trial for evaluation only. Registration needs a business email address.
- Yelp shows no free plan for personal use.

**Tripadvisor Terra Discover:**

| Billable entities in one invoice cycle | Price for each entity |
|---|---|
| 1 to 1,000 | 0.01500 USD |
| 1,001 to 2,000 | 0.01350 USD |
| 5,001 and more | 0.00900 USD |

- Each location that a search returns is one billable entity.
- The free allowance is 1,000 entities one time for each account. It does not start again each month.

**Foursquare Places API** (the paid API, not the open data):

- Pro endpoints: 500 free calls each month, then 15 USD for 1,000 calls. The same page also shows the text "up to 10,000 free calls". The two statements conflict.
- Premium endpoints (photos, tips): 18.75 USD for 1,000 calls. No free allowance.
- I did not find the Foursquare cache rule.

### 4.3 Which source gives which attribute

| Source | Ratings | Opening hours | Price level | Photos | Categories |
|---|---|---|---|---|---|
| OpenStreetMap | No | Yes, where a mapper added the `opening_hours` tag | No | No | Yes (`amenity`, `shop`, `cuisine`, `craft` tags) |
| Overture Maps Places | No | No | No | No | Yes (`basic_category`, about 280 values, and a `taxonomy` hierarchy) |
| Foursquare OS Places | No | No | No | No | Yes (Foursquare category IDs and labels) |
| Google Places API (New) | Yes | Yes | Yes | Yes | Yes |
| Yelp Places API | Yes | Yes (the price page does not say which plan) | Yes (not checked for each plan) | Enhanced and Premium plans only | Yes |
| Tripadvisor (Terra) | Yes | Not checked | Not checked | Yes | Yes |

Other useful fields:

- Overture: `confidence` (0 to 1), `operating_status` (`open`, `permanently_closed` or empty), websites, phones, socials, brand, addresses, source list, stable GERS ID.
- Foursquare OS: `date_closed`, `date_refreshed`, website, phone, social accounts.
- OSM: website, phone, address, cuisine, outdoor seating and many optional tags.

## 5. Completeness for Salt Lake County

### 5.1 Official reference count

BLS QCEW, 2025 annual average, private employer establishments:

| Industry (NAICS) | Salt Lake County | Davis County | Ada County, Idaho |
|---|---|---|---|
| Restaurants and other eating places (7225) | 2,300 | 488 | 1,055 |
| Drinking places (7224) | 135 | 6 | 98 |
| Eating and drinking total (7225 + 7224) | 2,435 | 494 | 1,153 |
| Retail trade (44-45) | 4,228 | 940 | 1,818 |
| Arts, entertainment and recreation (71) | 823 | 154 | 395 |
| Breweries (312120) | 25 | not shown | 24 |
| Wineries (312130) | 6 | 1 | 14 |
| Distilleries (312140) | 11 | not shown | 6 |

- QCEW counts employers only. It is a reference, not an exact list of places that a visitor can enter.
- QCEW puts most brewpubs in the restaurant group, not in the brewery group.

### 5.2 OpenStreetMap (measured 2026-11-14)

Salt Lake County:

| OSM tag | Count | With opening hours | With website |
|---|---|---|---|
| `amenity=restaurant` | 1,305 | 54% | 53% |
| `amenity=fast_food` | 811 | 62% | 69% |
| `amenity=cafe` | 323 | 64% | 58% |
| `amenity=bar` | 129 | 53% | 49% |
| `amenity=pub` | 36 | 58% | 64% |
| `amenity=ice_cream` | 60 | 47% | 35% |
| `shop=*` (all shops and services) | 4,018 | 41% | 39% |
| `amenity=cinema` | 19 | 11% | 68% |
| `amenity=theatre` | 57 | 2% | 21% |
| `tourism=museum` | 30 | not split | not split |
| `craft=brewery` or `microbrewery=yes` | 29 | not split | not split |
| `craft=distillery` | 7 | 14% | 29% |
| `craft=winery` | 0 | - | - |

- OSM food and drink total: 2,684 places.
- The `cuisine` tag is on 84% of restaurants and on 98% of fast food places.
- The `shop=*` count includes services (hairdresser 254, beauty 237, car repair 205) and 76 vacant shops.

OSM food and drink count against the official count:

| County | OSM food and drink | QCEW eating and drinking | Ratio | OSM places with opening hours |
|---|---|---|---|---|
| Salt Lake County | 2,684 | 2,435 | 110% | 58% (Salt Lake Valley box) |
| Davis County | 469 | 494 | 95% | 59% |
| Ada County (Boise) | 953 | 1,153 | 83% | 34% |

- OSM is strong in Salt Lake County and in Davis County.
- OSM is weaker in Ada County. The count is lower and the opening hours are much less frequent.
- OSM in Ada County has 1 winery and 0 distilleries. QCEW shows 14 and 6.

### 5.3 Overture Maps Places (measured 2026-11-14, release 2026-10-21.0)

Salt Lake Valley box, all categories:

- 67,169 places.
- 51,592 places have a confidence of 0.7 or more.
- Operating status: 48,475 open, 2,891 permanently closed, 15,803 empty.
- 83% have a website. 88% have a phone number.
- Primary source of each record: Meta 29,812. BrightQuery 20,023. Microsoft 11,943. Foursquare 3,761. AllThePlaces 895. Others 735.

"Filtered" in the tables below means a confidence of 0.7 or more and a status that is not `permanently_closed`.

| Overture group (Salt Lake Valley box) | All records | Filtered |
|---|---|---|
| `food_and_drink` (total) | 5,437 | 4,484 |
| restaurant | 3,076 | 2,521 |
| casual_eatery | 922 | 749 |
| fast_food_restaurant | 425 | 386 |
| coffee_shop | 350 | 312 |
| cafe | 123 | 94 |
| bar | 254 | 208 |
| brewery | 40 | 38 |
| distillery | 14 | 12 |
| winery | 6 | 4 |
| `shopping` (total) | 8,234 | 6,270 |
| `arts_and_entertainment` (total) | 887 | 616 |
| `sports_and_recreation` (total) | 2,272 | 1,746 |

Overture food and drink count against the official count:

| Area | Overture filtered | QCEW eating and drinking | Ratio |
|---|---|---|---|
| Salt Lake Valley box | 4,484 | 2,435 (Salt Lake County) | 184% |
| Boise box (Ada County) | 2,159 | 1,153 (Ada County) | 187% |

- Overture has about 1.85 times the official count in the two areas. The ratio is almost the same in the two areas.
- The extra records are not exact duplicates. Only 12 of 4,484 records share a name and a 100 m position.
- A sample of 44 filtered Overture food records showed the cause (rough result, the sample was small):
  - About 20 of 44 (45%) had a match in OSM.
  - About 8 of 44 were legal entity names or building names, for example "O'hara 266 Inc" and "Subs R Us Inc". Most of these came from the BrightQuery source.
  - Some places had two records from two sources about 20 m apart, for example "Cakes By Edith".
  - The other records were probable real places that OSM does not have. I did not verify them.
- In the Salt Lake Valley box, 695 of the 4,484 filtered food records have BrightQuery as the primary source.
- The reverse sample: 48 of 60 random OSM food places (80%) had a match in Overture within 250 m. This number is a minimum, because the name test was strict.

Conclusion for Overture: it is the most complete free source, but the app must filter it. Section 8 gives the filter.

### 5.4 Other sources

- **Foursquare OS Places:** I did not measure a county count. The download needs a Foursquare account and a token. Foursquare states "100M+" places in the world. Overture includes 3,761 Foursquare-sourced records in the Salt Lake Valley box.
- **Google Places:** Google publishes no count. I did not find a count for Salt Lake County. A 2026 study in Quebec reported 99.2% coverage for Google, 72.8% for OSM and 72.4% for Overture. I saw only a search summary of this study. I could not open the paper.
- **Yelp and Tripadvisor:** I did not find counts.
- A 2024 blog test of 100 random restaurants from each source found 72 OSM records and 60 Overture records in Google Maps. With a quality filter on each source, Overture was better than OSM. The test was global, small and not for Utah.

## 6. Special sources for breweries, wineries and distilleries

| Source | What it is | License and price | Data | Result for this app |
|---|---|---|---|---|
| Open Brewery DB | Community list of breweries | MIT. Free. API with no key. CSV and JSON files on GitHub. | Name, type, address, coordinates, phone, website. No hours. No ratings. | Small and partly old. See the counts below. |
| Utah DABS licensee list | Official list of each active Utah alcohol license | Public state record. Free. I did not find a license statement. | License number, category, type, business name, address, county, issue date. No coordinates. | Very useful in Utah. It shows each bar, each restaurant with an alcohol license and each manufacturer. |
| TTB permit lists | Federal lists of wine producers and spirits producers | Federal public record. Free. I did not find a license statement. | Permit number, owner name, operating name, street, city, state, ZIP code, county. No coordinates. | Complete for wineries and distilleries. No brewery list. |
| Brewers Association statistics | State totals | Free page | Totals only | Reference only. Utah: 48 craft breweries. Idaho: 99. |
| OSM and Overture | See section 5 | Free | See section 5 | Overture has more of these places than OSM. |

Counts (measured 2026-11-14):

| Source | Utah breweries | Salt Lake area breweries | Wineries | Distilleries |
|---|---|---|---|---|
| Open Brewery DB | 45 rows (38 without "closed" and "planning") | 23 rows with city "Salt Lake City" | Not in scope of the dataset | Not in scope of the dataset |
| Brewers Association (2025) | 48 | - | - | - |
| QCEW 2025, Salt Lake County | - | 25 | 6 | 11 |
| TTB lists | No list | No list | Utah 39 permits, 7 in Salt Lake County | Utah 33 permits, 13 in Salt Lake County |
| OSM, Salt Lake Valley box | - | 29 | 0 | 7 |
| Overture, Salt Lake Valley box | - | 40 (38 filtered) | 6 (4 filtered) | 14 (12 filtered) |

More facts:

- **Open Brewery DB** has 12,727 rows in total and 8,337 rows for the United States. Idaho has 67 rows, but the Brewers Association counts 99 Idaho craft breweries. The repository shows two different dates for the last data update (2026-10-28 and "2024").
- **Utah DABS** publishes the list as a Google Data Studio report with the title "Current UDABS Licenses". The report showed "Data Last Updated: 11/14/2026 10:09:31 AM". The report has filters for category, county and license type. I did not find the total row count. I could not confirm that the report has an export function. Two older PDF links for the list gave HTTP 404 today.
- DABS license types include: bar, full-service restaurant, limited-service restaurant, beer-only restaurant, tavern, airport lounge, and manufacturing licenses for a brewery, a winery and a distillery.
- **TTB** says that it updates the lists each week. The page showed "Data as of November 10, 2026". The wine list has 18,131 rows. The spirits list has 5,582 rows. Idaho has 131 wine permits (Ada County 35, Canyon County 28) and 36 spirits permits.
- TTB says that it does not publish a list of brewers.
- A TTB wine permit does not always mean a winery with a tasting room. Cider makers and mead makers also hold this permit.
- The county field in the TTB files is empty on some rows. The county numbers in the table are thus minimum numbers.
- I did not research the Idaho state alcohol license list.

## 7. Fit for this app

The app is personal. It has two users. It has a map as the primary view. It has a central database with a raw data explorer. The AI must read and add data through MCP.

| Need | Result |
|---|---|
| Data that the app can store and edit | Only OSM, Overture, Foursquare OS, DABS, TTB and Open Brewery DB qualify. |
| Ratings | Only Google, Yelp and Tripadvisor have ratings. None of them permits storage. |
| Map display on a non-Google map | Google Places API content is not permitted there. The Places UI Kit is permitted. |
| Same data quality in Utah and Idaho | Overture has almost the same count ratio in the two areas (184% and 187%). OSM does not (110% and 83%). |
| Small cost | Yelp is more than the budget. Google is free at this volume. The open sources are free. |
| Safe for the home IP | All recommended sources are official downloads or official APIs. |
| Less complicated system | Two loaders (Overture, OSM) and one match job. No scraper. |

Why not each other option:

- **Yelp:** 229 USD each month minimum. A 24-hour cache limit. Not permitted for analysis.
- **Tripadvisor:** no storage, a price for each result, and a focus on travel places. The old free plan ended.
- **Foursquare OS Places as the base:** it has no hours and no ratings, the same as Overture. It needs an account and a token. Overture is easier to download and gives a confidence score.
- **Google as the base layer:** the terms forbid storage and bulk copy.
- **Open Brewery DB as the brewery source:** Overture, OSM and DABS together give more breweries.

## 8. Recommendation

### 8.1 Base layer: Overture Maps Places

- Load the two areas of interest with a bounding box filter. Store the rows in PostGIS.
- Keep a record only if all these conditions are true:
  1. The confidence is 0.7 or more.
  2. The operating status is not `permanently_closed`.
  3. The category is in the target groups (`food_and_drink`, `shopping`, `arts_and_entertainment`, and selected `sports_and_recreation` values).
- Hide a record that has BrightQuery as the only source, unless a second source confirms it. These records are frequently legal entity names.
- Use the Overture GERS ID as the stable key.
- Show the `basic_category` value as the map layer type: restaurant, coffee shop, bar, brewery, winery, distillery, shopping, entertainment.

Reasons:

- The license permits storage and changes.
- One query for each area gives the data. Each measured query took less than about one minute in a browser.
- The count ratio is the same in Utah and in Idaho. This is important for the comparison.
- It has more breweries, wineries and distilleries than OSM.
- 83% of the records have a website and 88% have a phone number.

### 8.2 Free supplement: OpenStreetMap

- Load food, drink, shop and entertainment places from OSM for the same areas.
- Match each OSM place to an Overture place by distance and name.
- Copy `opening_hours` and `cuisine` to the matched place.
- Add an OSM place that has no match as a new place. In the sample, about 20% of OSM food places had no match.
- Keep the OSM rows in their own source table. Show the OSM attribution.
- The existing Overpass code is a good start. Add a retry with a longer wait.

### 8.3 Enrichment for ratings and hours: Google Places

1. **Store the place ID.** For each place, send one Text Search request with the name and the address. Ask for the ID field only. Google permits storage of the place ID with no time limit. The price list shows an unlimited free cap for this SKU.
2. **Show live details in the UI.** When a user opens a place, show the Google Places UI Kit "Place Details" element with the stored place ID. It shows the rating, the hours, the photos and the reviews. The free cap is 10,000 events each month. The UI Kit is available for JavaScript, Android and iOS.
3. **Add a link.** Each place gets an "Open in Google Maps" link.
4. **Do not store** Google ratings, hours or photos. The terms forbid it.
5. **Use the place ID as a quality check.** A place with no Google match is probably closed or is not a real place. The app can show it with a "not verified" mark.

Limit of this design: the app cannot sort or filter the map by Google rating, because the rating is not in the database.

To fill this gap with data that the couple owns:

- Add a table for personal ratings, notes, "visited" and "want to go" marks. The AI writes to this table through MCP.
- Use OSM opening hours for an "open now" filter. This filter is partial, because only about 58% of OSM food places in Salt Lake Valley have hours.

For the AI assistants:

- The Scout MCP server returns the stored place data, the personal notes and the Google Maps link.
- Gemini has Google Maps data. Google also offers an MCP server ("Maps Experience agent tools") with 10,000 free requests each month. I did not test this server with the Claude app.

### 8.4 Alcohol and maker layers (Utah)

- Load the Utah DABS licensee list each month. Match it to places by name and address.
- Add the flags "bar", "serves alcohol" and "brewery / winery / distillery license" to the matched places.
- Load the two TTB CSV files each month for Utah and Idaho. Use them to find wineries and distilleries that the base layer does not have.
- Do not use Open Brewery DB as a primary source.

### 8.5 Fallback

Use OSM as the only stored layer.

- One loader. The code pattern is in the repository now.
- OSM gives hours for more than half of the food places in Salt Lake County and Davis County.
- Each place gets an "Open in Google Maps" link for ratings. This needs no Google API key and no billing account.
- Cost: 0 USD.
- Limits: about half the place count of Overture, weaker data in Boise (83% count ratio, 34% with hours), 0 wineries in Salt Lake County.

Use this fallback if the Overture match job is too much work, or if Google changes the UI Kit terms or the free caps.

## 9. Cost and refresh schedule

| Job | Schedule | Cost each month | Notes |
|---|---|---|---|
| Overture Places load | Monthly, about one week after each release | 0 USD | Releases: 2026-11-18 and 2026-12-16 are the next dates. Read the newest release name from the Overture STAC catalog. Overture removes a release after 60 days. |
| OSM load | Weekly | 0 USD | Three Overpass queries, or the Geofabrik extracts for Utah and Idaho. The Overpass policy permits about 10,000 requests each day. |
| Match job (Overture, OSM, DABS, TTB) | After each load | 0 USD | Runs in the database. |
| Google place ID match | After each Overture load, for new places only | 0 USD (estimate) | Check the bill after the first small batch. |
| Google place ID refresh | For IDs older than 12 months | 0 USD | Google recommends this refresh. Google says that an ID-only Place Details request has no charge. |
| Google Places UI Kit | Each time a user opens a place | 0 USD (estimate) | Free cap of 10,000 events each month. Two users will probably use less than 1,500 (estimate). |
| Utah DABS list | Monthly | 0 USD | The state updates the report each day. |
| TTB CSV files | Monthly | 0 USD | TTB updates the files each week. |
| BLS QCEW county counts | Yearly | 0 USD | For the Boise and Salt Lake comparison numbers. |

**Total: 0 USD each month (estimate).**

Size estimates:

- Salt Lake Valley has about 13,100 filtered Overture places in the four target groups (measured).
- The full area of interest (Lehi to south Weber County, plus the Boise area) has about 25,000 places (estimate, from population).
- The first Google place ID match is then about 25,000 ID-only requests (estimate).

Cost risks:

- Do not get Place Details Enterprise for all places. For 25,000 places the cost is about 480 USD (estimate: 24,000 paid requests at 20 USD for 1,000). Storage of the result is also not permitted.
- Set a quota for each Google API in the Google Cloud console. Set a budget alert at 1 USD.
- **Yelp is more than the budget** (229 USD each month minimum).
- Tripadvisor Terra costs 15 USD for each 1,000 places returned after the one-time free 1,000.
- Foursquare Places API premium fields cost 18.75 USD for each 1,000 calls.

## 10. Open questions and limits of this research

1. The Google price list shows an unlimited free cap for "Text Search Essentials (IDs Only)". The SKU page calls the request a "billable event". Verify the real charge with a small batch.
2. I did not test if the Claude phone app can connect to the Google "Maps Experience agent tools" MCP server.
3. I did not test the Places UI Kit in the planned mobile app shell.
4. I did not confirm an export function in the Utah DABS report. If the report has none, ask DABS for a CSV file.
5. DABS and TTB rows have no coordinates. The match job needs an address match or a geocoder. The US Census geocoder accepts 10,000 addresses in one batch file. I did not confirm its price or its terms.
6. I did not measure Foursquare OS Places for Salt Lake County.
7. I did not check the Tripadvisor Terra field list for hours and price level.
8. I did not research the Idaho state alcohol license list.
9. I did not verify the true precision of the filtered Overture set. A test of 100 places against Google place IDs will give this number.
10. AllThePlaces (CC0) is a possible source of storable opening hours for chain stores. I did not research it.
11. I did not measure Overture counts for Davis County, Lehi and south Weber County.
12. The sample tests in section 5.3 are small. The Overture sample was not fully random.

## 11. Sources

Google:

- Price list: https://developers.google.com/maps/billing-and-pricing/pricing
- SKU details: https://developers.google.com/maps/billing-and-pricing/sku-details/places
- Data fields and SKUs: https://developers.google.com/maps/documentation/places/web-service/data-fields
- Policies (place ID storage, 30-day coordinates, attribution): https://developers.google.com/maps/documentation/places/web-service/policies
- Place ID storage and refresh: https://developers.google.com/maps/documentation/places/web-service/place-id
- Service Specific Terms (section 14: no use with a non-Google map. Section 15: Places UI Kit on any map. Section 10: LLM use): https://cloud.google.com/maps-platform/terms/maps-service-terms
- Places UI Kit: https://developers.google.com/maps/documentation/javascript/places-ui-kit/overview
- Maps Experience agent tools (MCP server): https://developers.google.com/maps/ai/grounding-lite

Overture:

- Places guide (sources, licenses, counts, confidence): https://docs.overturemaps.org/guides/places/
- Place schema: https://docs.overturemaps.org/schema/reference/places/place/
- Download methods: https://docs.overturemaps.org/getting-data/
- Release calendar and 60-day rule: https://docs.overturemaps.org/release-calendar/
- Attribution and licenses: https://docs.overturemaps.org/attribution/
- Release notes 2026-10-21: https://docs.overturemaps.org/blog/2026/10/21/release-notes/
- Data files (measured): `s3://overturemaps-us-west-2/release/2026-10-21.0/theme=places/type=place/`

Foursquare:

- Access to FSQ OS Places: https://docs.foursquare.com/data-products/docs/access-fsq-os-places
- Schema: https://docs.foursquare.com/data-products/docs/places-os-data-schema
- Access change (October 2025): https://foursquare.com/resources/blog/data/evolving-fsq-open-source-places/
- Hugging Face dataset card: https://huggingface.co/datasets/foursquare/fsq-os-places/blob/main/README.md
- Product page ("100M+"): https://opensource.foursquare.com/os-places/
- Places API prices: https://foursquare.com/pricing/

OpenStreetMap:

- License: https://www.openstreetmap.org/copyright
- Geofabrik Utah extract: https://download.geofabrik.de/north-america/us/utah.html
- Overpass usage policy: https://dev.overpass-api.de/overpass-doc/en/preface/commons.html
- Overpass API (measured): https://overpass-api.de/api/interpreter

Yelp:

- Prices: https://business.yelp.com/data/resources/pricing/
- FAQ (cache, trial, limits): https://docs.developer.yelp.com/docs/places-faq

Tripadvisor:

- Old Content API notice: https://tripadvisor-content-api.readme.io/reference/overview
- Terra FAQ (end date 2026-08-31): https://docs.terra.tripadvisor.com/docs/faq
- Terra prices: https://docs.terra.tripadvisor.com/docs/usage-based-pricing
- Terra cache policy: https://docs.terra.tripadvisor.com/docs/caching-policy

Breweries, wineries, distilleries:

- Open Brewery DB repository: https://github.com/openbrewerydb/openbrewerydb
- Open Brewery DB API (measured): https://api.openbrewerydb.org/v1/breweries/meta?by_state=utah
- Utah DABS license information: https://abs.utah.gov/licenses-permits/license-information/
- Utah DABS licensee report: https://lookerstudio.google.com/reporting/ccc2b0df-c8e9-4d37-9e23-8c13c4061560
- TTB list of permittees: https://www.ttb.gov/public-information/foia/list-of-permittees
- TTB wine producer CSV (measured): https://www.ttb.gov/system/files/2025-04/FRL_Wine_Producer_and_Blender_Permit_List.csv
- TTB spirits producer CSV (measured): https://www.ttb.gov/system/files/2025-04/FRL_Spirits_Producers_and_Bottlers_List.csv
- Brewers Association state statistics: https://www.brewersassociation.org/statistics-and-data/state-craft-beer-stats/

Reference counts and studies:

- BLS QCEW, Salt Lake County 2025 (measured): https://data.bls.gov/cew/data/api/2025/a/area/49035.csv
- BLS QCEW, Davis County 2025 (measured): https://data.bls.gov/cew/data/api/2025/a/area/49011.csv
- BLS QCEW, Ada County 2025 (measured): https://data.bls.gov/cew/data/api/2025/a/area/16001.csv
- OSM and Overture restaurant test (blog, 2024): https://surprisedatespot.com/blog/comparing-overture-osm-restaurants/
- Quebec coverage study (search summary only): https://www.sciencedirect.com/science/article/pii/S2352146526004667
- US Census geocoder API: https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.html

## Appendix: queries used for the measurements

Overpass, Salt Lake County (food and drink part):

```
[out:json][timeout:120];
area["boundary"="administrative"]["admin_level"="6"]["name"="Salt Lake County"]->.a;
(
  nwr["amenity"~"^(restaurant|fast_food|cafe|bar|pub|biergarten|ice_cream|food_court|nightclub)$"](area.a);
  nwr["craft"~"^(brewery|winery|distillery)$"](area.a);
  nwr["microbrewery"="yes"](area.a);
  nwr["shop"](area.a);
);
out tags center;
```

DuckDB, Overture places in the Salt Lake Valley box:

```sql
SELECT id, names.primary AS name, basic_category, taxonomy.hierarchy[1] AS top,
       confidence, operating_status, sources[1].dataset AS src,
       bbox.xmin AS lon, bbox.ymin AS lat
FROM read_parquet('s3://overturemaps-us-west-2/release/2026-10-21.0/theme=places/type=place/*')
WHERE bbox.xmin BETWEEN -112.15 AND -111.75
  AND bbox.ymin BETWEEN 40.45 AND 40.82;
```

Filter used for "filtered" counts:

```sql
confidence >= 0.7 AND coalesce(operating_status, 'open') <> 'permanently_closed'
```

## Verification

Verification date: 2026-11-14.
A second agent checked the ten primary claims of this report. The agent tried to prove that each claim is wrong.

### Method

- I opened each primary source again. I did not use the numbers of this report as evidence.
- I ran the three Overpass queries again. The OSM base time was 2026-11-14 17:36 to 17:38 UTC.
- I ran the Overture queries again with DuckDB in a browser (`shell.duckdb.org`) on release `2026-10-21.0`.
- I read the three BLS QCEW CSV files, the two TTB CSV files and the Open Brewery DB API.
- I read the raw text of the Google terms, the Google policy page and the Google price list.
- Limit: the web search tool was not available, because the search budget of this workflow was empty. I did not use the "extended" search mode. All evidence comes from primary sources that I opened directly.

### Verdicts

| # | Claim | Verdict | Evidence | Evidence URL |
|---|---|---|---|---|
| 1 | Google terms: no Places API content together with a non-Google map (section 14.2). The Places UI Kit is permitted with any map (section 15.1). | Confirmed | The terms (last modified 2026-10-28) have these two rules in sections 14.2 and 15.1. Section 15.1 says that it has priority over the general rule against non-Google maps. | https://cloud.google.com/maps-platform/terms/maps-service-terms |
| 2 | Place ID storage has no time limit. Latitude and longitude: 30 days maximum. No storage of other Places content. | Confirmed | The policy page (last updated 2026-11-09) gives the place ID exemption and the 30-day limit. It forbids storage of other content. Section 14.3 of the terms gives the same 30-day limit. | https://developers.google.com/maps/documentation/places/web-service/policies |
| 3 | Place Details Enterprise: 1,000 free, then 20 USD for 1,000. Places UI Kit Query: 10,000 free, then 1 USD for 1,000. ID-only Text Search and ID-only Place Details: unlimited free cap. | Confirmed | The price list shows these values. The SKU page says that the Place Details element and the Place Search element use the Places UI Kit Query SKU. | https://developers.google.com/maps/billing-and-pricing/pricing |
| 4 | Overture Places has no field for hours, rating, price level or photos. The licenses permit storage. One release each month. A release stays for 60 days. | Confirmed | The schema has 18 top-level fields and none of the four. The attribution page gives CDLA-Permissive-2.0, Apache-2.0 and CC0-1.0. The release calendar gives monthly releases and the 60-day limit. | https://docs.overturemaps.org/schema/reference/places/place/ |
| 5 | Overture release 2026-10-21.0: 4,484 filtered food and drink places in the Salt Lake Valley box (184%) and 2,159 in the Boise box (187%). QCEW 2025: 2,435 (Salt Lake County) and 1,153 (Ada County). | Confirmed | My queries gave the same counts: 5,437 total and 4,484 filtered (Salt Lake Valley box), 2,533 total and 2,159 filtered (Boise box). The BLS files give 2,300 + 135 = 2,435 and 1,055 + 98 = 1,153. The ratios are 184.1% and 187.2%. | https://data.bls.gov/cew/data/api/2025/a/area/49035.csv |
| 6 | OSM: 2,684 food and drink places in Salt Lake County (110%), 469 in Davis County (95%), 953 in Ada County (83%). Hours on 58% (Salt Lake Valley box) and 34% (Ada County). | Confirmed | My queries gave the same counts: 2,684, 469 and 953. Hours: 1,536 of 2,651 (57.9%) in the Salt Lake Valley box, 323 of 953 (33.9%) in Ada County. | https://overpass-api.de/api/interpreter |
| 7 | Yelp Places API: 229 USD each month for the smallest plan. Cache limit of 24 hours. | Confirmed | The price page shows the Base plan at 229 USD. The FAQ gives the 24-hour cache limit. The FAQ permits storage of the business ID with no time limit. | https://business.yelp.com/data/resources/pricing/ |
| 8 | Tripadvisor Content API ended on 2026-08-31. Terra Discover: 1,000 billable entities free one time, then 0.015 USD for each entity. Only the location ID can stay in a cache. | Confirmed | The Terra FAQ gives 2026-08-31 as the end date. The old documentation says that the API is deprecated, but it gives no date. The price page and the cache policy agree with the claim. I did not test an old API key. | https://docs.terra.tripadvisor.com/docs/usage-based-pricing |
| 9 | Foursquare OS Places: Apache-2.0, no fields for hours, rating, price or photos. Releases since October 2025 need a Places Portal account and a token, or the Hugging Face gate. | Confirmed | The schema page lists 26 fields and none of the four. The Foursquare post of 2025-10-08 gives the access change. The Hugging Face page shows the access gate. Snowflake is a third channel. | https://docs.foursquare.com/data-products/docs/places-os-data-schema |
| 10 | Open Brewery DB: 45 Utah rows and 67 Idaho rows. Brewers Association: 48 Utah and 99 Idaho craft breweries. TTB publishes wine and spirits lists each week, but no list of brewers. | Confirmed | The API gave 45 and 67 today. The Brewers Association page shows 48 and 99. The TTB page states weekly updates and states that it publishes no list of brewers. | https://www.ttb.gov/public-information/foia/list-of-permittees |

More evidence URLs:

- Claim 1 and claim 2, general terms (section 3.2.3): https://cloud.google.com/maps-platform/terms
- Claim 3, SKU details: https://developers.google.com/maps/billing-and-pricing/sku-details/places
- Claim 3, place ID refresh at no charge: https://developers.google.com/maps/documentation/places/web-service/place-id
- Claim 4, licenses: https://docs.overturemaps.org/attribution/
- Claim 4, release calendar: https://docs.overturemaps.org/release-calendar/
- Claim 5, Ada County: https://data.bls.gov/cew/data/api/2025/a/area/16001.csv
- Claim 6, Davis County reference count (488 + 6 = 494): https://data.bls.gov/cew/data/api/2025/a/area/49011.csv
- Claim 7, cache rule: https://docs.developer.yelp.com/docs/places-faq
- Claim 8, end date: https://docs.terra.tripadvisor.com/docs/faq
- Claim 8, cache policy: https://docs.terra.tripadvisor.com/docs/caching-policy
- Claim 9, access change: https://foursquare.com/resources/blog/data/evolving-fsq-open-source-places/
- Claim 9, access gate: https://huggingface.co/datasets/foursquare/fsq-os-places
- Claim 10, Open Brewery DB: https://api.openbrewerydb.org/v1/breweries/meta?by_state=utah
- Claim 10, Brewers Association: https://www.brewersassociation.org/statistics-and-data/state-craft-beer-stats/

### Result for the recommendation

The recommendation stays correct. I found no wrong fact. The cost estimate of 0 USD each month also stays correct (estimate).

The checks found four points that change details of the design:

1. **The BrightQuery rule needs an exact definition.**
   - Each Overture record in the sample also has the dataset `Overture` in its `sources` list. Most records also have `Overture-signals`.
   - A test for "one dataset in the list" matches 0 records.
   - Ignore `Overture` and `Overture-signals` in the test. Then 695 of the 4,484 filtered food records in the Salt Lake Valley box have BrightQuery as the only external source (measured).
   - The rule leaves 3,789 records. This is 156% of the QCEW count.
2. **An ID-only Text Search result has no name and no coordinates.**
   - The permitted fields are the ID, the resource name, the attributions and the moved-place fields.
   - The app cannot compare the result with the Overture record.
   - Put a small rectangle around the Overture coordinates in each request (`locationBias` or `locationRestriction`). Test this on a small batch first.
3. **The use of a stored place ID has a terms risk.**
   - The place ID comes from the Places API. Section 14.2 and section 3.2.3(e) of the general terms forbid Places API content with a non-Google map.
   - Section 15.1 permits the Places UI Kit with a non-Google map. The Google pages that I read do not say if a stored Places API place ID can connect a marker on a non-Google map to the UI Kit.
   - The risk is low for a private app with two users (estimate).
   - Keep the place ID in the database only. Do not show a mark on the map that comes from Google data.
   - Remove step 5 of section 8.3 (the "not verified" mark). Section 3.2.3(c) of the general terms forbids content that is made from Google Maps Content.
4. **The Utah DABS list has no confirmed file download.**
   - The DABS page links only to a Looker Studio report.
   - An automatic monthly load is not confirmed. Make the DABS layer optional. Use a manual export or a records request.
   - The two TTB CSV files are confirmed: 18,131 wine rows and 5,582 spirits rows. Utah has 39 wine permits and 33 spirits permits.

Two small notes:

- Section 3.2.3(f) of the general Google terms forbids Google Maps services in an app or device that is embedded in a vehicle. This rule may apply to the Android Auto view. Keep the Places UI Kit out of that view.
- My count of TTB rows with the county value "SALT LAKE" gave 5 wine permits and 12 spirits permits. Section 6 shows 7 and 13. The county field has different spellings and empty values. These county numbers are not part of the ten claims.
