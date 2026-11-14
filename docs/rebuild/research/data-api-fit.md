# Paid request-priced data for Scout Guide

Research date: 2026-11-14.
Topic: which paid request-priced data improves Scout Guide more than the free sources.
Owner question: "Are there any other api systems like hasdata or apify that have a cheap per request cost that also includes other data than just real estate?"

## 1. Short answer

- **Recommendation: buy no new paid API now.** RealtyAPI stays the only paid source.
- Use the free quotas of official APIs for the gaps. Google Places UI Kit, Google Routes, Ticketmaster and GNews are free at this volume.
- **Total monthly cost (estimate): about 17 USD.** This is RealtyAPI with credits at 0.005 USD for each request (from `realtyapi-test.md`). Other items cost 0 USD.
- **Fallback:** a pay-per-use Google Maps scraper (Apify or Outscraper) for one snapshot of ratings and hours of food and drink places each quarter. Estimate: 10 to 25 USD for each snapshot. This data comes with no license from Google. Section 6 explains the risk.
- Yes, other platforms exist. HasData, SerpApi, Outscraper, Apify and DataForSEO sell Google Maps, Google Events, Google News, Yelp and listing data for each request. Section 4 gives the prices.
- The cheapest scraper API cost for each request is low (0.69 to 3 USD for 1,000). But most of them need a monthly plan. HasData Startup (49 USD) and SerpApi Starter (25 USD) with RealtyAPI are more than the 50 USD budget or near it.

## 2. Method and limits

- I read `poi.md`, `events.md`, `slc.md`, `boise-compare.md` and `realtyapi-test.md`. I used their facts and did not repeat their research.
- I read `scout/backend/app/services/news.py` and `scout/backend/app/routers/campgrounds.py` for the current news and campground sources.
- I read vendor price pages and policy pages on 2026-11-14. Each fact has a URL in section 12.
- I did not call a paid API. I did not send a request to a listing portal.
- Three pages did not load: the Walk Score API page (HTTP 504, I used the sign-up page), the FCC broadband download page (HTTP 403) and the DataForSEO price page (HTTP 404).
- The HasData documentation does not list the fields of its Google Maps response. I did not verify that it gives ratings, hours or photos.
- Each number that I did not read or measure has the label "estimate".

## 3. Question 1 and 2: data layers, free sources and gaps

| Layer | Free source from the first run | What is missing or old (evidence) |
|---|---|---|
| Places | Overture Maps Places (base), OSM (hours, cuisine), Utah DABS and TTB (alcohol). `poi.md` 8.1 to 8.4. | No rating, no photos, no price level in any open source (`poi.md` 1). Overture has about 1.85 times the official count. Some records are legal entity names (`poi.md` 5.3). |
| Ratings and hours | OSM `opening_hours` tag. Google Places UI Kit shows live rating, hours, photos and reviews when a user opens a place. Only the Google place ID is stored. | Hours: 58% of OSM food places in Salt Lake Valley, 34% in Ada County (`poi.md` 5.2). Ratings are not in the database. The map cannot sort or filter by rating (`poi.md` 8.3). |
| Events | NowPlayingUtah iCal, Ticketmaster Discovery API, Delta Center RSS, hand entries (`events.md` 11). | NowPlayingUtah has 0 events at Delta Center, Maverik Center, Kilby Court, Kingsbury Hall, Sandy Amphitheater and 3 more venues (`events.md` 5). City Weekly and Red Butte Garden have no feed. No Boise local calendar was found (`events.md` 12). Ticketmaster coverage is not tested. |
| News | The first run selected no news source. The current code reads Google News RSS for each location, with optional AI curation (`news.py`). | A code comment in `news.py` says the RSS feed "skews to listing pages" in small areas. RSS gives a title and a link, not the full text. The database has 4,414 news rows. |
| Campgrounds | Current `campgrounds` table (3,652 rows), OSM camp sites, recreation.gov live availability (`overpass.py`, `campgrounds.py`). | The data is for Utah and Idaho in full. The owner stopped other Idaho collection. Availability is live, not stored. I found no gap that a paid API fills. |
| Hazards | UGS faults and liquefaction, FEMA flood zones, FFSL wildfire boundary (`slc.md` 10). | No earthquake risk score for each home. No flood insurance price. RealtyAPI `floodInfo` gives a First Street flood factor and a flood insurance price range for 1 credit (`realtyapi-test.md` 12.2). |
| Schools | Utah State Board of Education proficiency files, SGID district polygons (`slc.md` 11.2). | No 1 to 10 rating. No attendance zones. Idaho and Utah tests are different (`boise-compare.md` 1). GreatSchools costs 52.50 or 97.50 USD each month and gives no 1 to 10 rating on those plans (`slc.md` 11.2). |
| Market statistics | Redfin Data Center, Zillow Research, Realtor.com files (`boise-compare.md` 11). | Monthly data. Metro numbers do not match the owner's areas, but ZIP and neighborhood rows exist. See the note in section 9 about the Redfin file host. |

## 4. Question 3: request-priced APIs that can fill each gap

### 4.1 Platform prices (read on 2026-11-14)

| Platform | Data types (selected) | Price | Free quota | Plan needed |
|---|---|---|---|---|
| HasData | Google Maps search and reviews, Google Events, Google News, Yelp, Zillow, Redfin, Google SERP | 2.46 USD for 1,000 requests (Startup), 0.99 (Basic), 0.69 (Growth). A Google Maps request costs 10 credits. | 1,000 credits each month (100 requests for each tool) | Startup 49 USD each month for 200,000 credits. **With RealtyAPI this is more than the budget.** |
| SerpApi | Google Maps, Google Events, Google News, Google Flights, Tripadvisor and many more engines | 25 USD for 1,000 searches (Starter). Cached searches are not counted. | 250 searches each month, 50 each hour | Monthly plan. No pay-as-you-go found. |
| Outscraper | Google Maps places, reviews and photos | 3 USD for 1,000 places or reviews. 2 USD for 1,000 photos. | First 500 places, 500 reviews and 500 photos each 30 days | Pay for use. |
| Apify (actor `compass/crawler-google-places`) | Google Maps places, reviews, images | From 1.50 USD for 1,000 places. Extra details about 2 USD for 1,000 places. Reviews about 0.50 USD for 1,000. | 5 USD of platform usage each month on the Free plan | Pay for use inside the plan credit. |
| Google Places API (official) | Ratings, hours, photos, reviews | Place Details Enterprise 20 USD for 1,000. With Atmosphere 25 USD. Photos 7 USD. | 1,000 each month for Enterprise. UI Kit Query 10,000 at 1 USD for 1,000 after. | Billing account. |
| Foursquare Places API (official) | Places, photos, tips | Pro 15 USD for 1,000. Premium (photos, tips) 18.75 USD for 1,000. | 500 Pro calls each month. The page also says "up to 10,000 free calls". The two statements conflict. | Account. |
| Tripadvisor Terra (official) | Attractions, ratings, photos | 0.015 USD for each entity returned (`poi.md` 4.2) | 1,000 entities one time only | Account. |
| Ticketmaster Discovery (official) | Ticketed events | No fee named | 5,000 calls each day (`events.md` 4) | API key. |
| NewsAPI.org (official) | News search | Business 449 USD each month. **More than the budget.** | 100 requests each day. Development only. 24-hour delay. | The free plan "cannot be used in a staging or production environment". |
| GNews (official) | News search | Essential 49.99 EUR each month (commercial) | 100 requests each day, 10 articles each request. The free plan permits personal and non-commercial projects. | None for this use. |

### 4.2 Gap to API map

| Gap | Official API | Scraper API |
|---|---|---|
| Ratings, hours, photos, review text | Google Places UI Kit (live, free cap). Google Place Details Enterprise (20 USD for 1,000, no storage). Foursquare Premium (18.75 USD for 1,000, storage rule not found). | Outscraper (3 USD for 1,000), Apify (from 1.50 USD for 1,000), HasData (needs the 49 USD plan). |
| Local events: markets, festivals, small venues | Ticketmaster (free). No official API found for small venues. | Google Events through SerpApi or HasData. Google Events collects many local calendars. I did not test its Salt Lake coverage. |
| News | GNews free plan (100 requests each day). Google News RSS (current code, free). | HasData Google News, SerpApi Google News. These read the same Google News source as the RSS feed. |
| Attractions (Tripadvisor) | Tripadvisor Terra (0.015 USD for each entity, location ID storage only). | SerpApi Tripadvisor engine (needs a plan). Not priced by Outscraper on its price page. |
| Flood insurance and flood score | None free for each home. | RealtyAPI `floodInfo`, 1 credit (0.005 USD) for each request. This is not a scraper of the owner's home IP. |

## 5. Question 4: request counts each month

Assumptions:

1. Place counts come from `poi.md` 5.3 and 9.
   - Salt Lake Valley box (about all of Salt Lake County): about 13,100 filtered places in the four target groups (measured). Food and drink: 4,484 (measured).
   - Ada County (Boise box): 2,159 filtered food and drink places (measured). All four groups: about 6,300 (estimate, with the Salt Lake ratio of food to all, 34%).
   - Lehi: not measured. About 900 places in all groups and about 300 food and drink places (estimate, from population).
   - Total for the three areas: about 20,300 places, of which about 6,950 are food and drink (estimate).
2. Two users open about 1,500 place cards each month (estimate from `poi.md` 9).
3. A Google Maps search page from a scraper returns about 20 places (inference from the HasData `start` parameter). Grid and category overlap triples the request count (estimate).
4. Events: 3 areas (Salt Lake County, Lehi, Boise), 6 query terms each (events, concerts, markets, festivals, comedy, family), 3 pages each, one run each week (4.3 runs each month). All estimates.
5. News: 3 areas, 2 queries each, one run each day.

| Gap | Method | Requests each month | Cost each month (estimate) |
|---|---|---|---|
| Ratings, hours, photos (live) | Google Places UI Kit when a user opens a place | about 1,500 | 0 USD (free cap 10,000) |
| Ratings and hours for all places, official | Google Place Details Enterprise, one time each month | about 20,300 | about 386 USD (19,300 paid at 20 USD for 1,000). **More than the budget.** Storage is not permitted. |
| Ratings and hours for food and drink, official | The same, food and drink only | about 6,950 | about 119 USD. **More than the budget.** |
| Ratings and hours for food and drink, scraper | Outscraper, one snapshot each quarter | about 6,950 places for each snapshot | about 19.35 USD for each snapshot (6,450 paid at 3 USD for 1,000), about 6.45 USD each month |
| Same, scraper | Apify, one snapshot each quarter, with details | about 6,950 places | about 24.30 USD for each snapshot (1.50 + 2 USD for 1,000), about 3.10 USD each month after the 5 USD free credit |
| Same, scraper | HasData Google Maps search | about 1,050 requests for each snapshot (6,950 / 20 x 3) | Needs the Startup plan, 49 USD. **With RealtyAPI this is more than the budget.** |
| Local events | Google Events through SerpApi, weekly | about 232 (3 x 6 x 3 x 4.3) | 0 USD on the free plan (250 searches). The margin is small. Starter: 25 USD. |
| Local events | Ticketmaster, daily | 900 to 3,600 (30 to 120 each day, `events.md` 9) | 0 USD |
| News | GNews, daily | about 180 (6 each day) | 0 USD (limit 100 each day) |
| Attractions | Tripadvisor Terra, all attractions in the three areas | not measured | 15 USD for each 1,000 entities after the first free 1,000 |
| Drive times | Google Routes Compute Route Matrix Essentials | about 3,000 (100 listings each day to 1 saved place, estimate) | 0 USD (free cap 10,000) |
| Flood score for each listing | RealtyAPI `floodInfo` for new listings only | 2,000 to 4,000 (same estimate as detail requests in `realtyapi-test.md` 9) | 10 to 20 USD. Optional. Ask for it only when a user opens a listing to keep it near 0. |

## 6. Question 5: official APIs against scraper APIs

| Data | Official API | Scraper API | Result for this app |
|---|---|---|---|
| Google ratings, hours, photos | Google Places. Free caps each month: 10,000 UI Kit Query, 1,000 Enterprise. Store the place ID with no time limit. Store latitude and longitude for 30 days maximum. Google says: do not "copy and save business names, addresses, or user reviews". | Outscraper, Apify, HasData. Cost 1.50 to 3 USD for 1,000 places. The vendor gives the data. Google gives no license. Google policy says: do not "export, extract, or scrape Google Maps Content". | Official live display is free and legal at this volume. A scraper snapshot is cheap, but storage has no license. The risk is low for a private app (my opinion, not legal advice). |
| Ticketed events | Ticketmaster: free, 5,000 calls each day, store only "for reasonable periods" (`events.md` 4). | Google Events through SerpApi or HasData. It also has small venues. No license for storage. | Use Ticketmaster first. Test Google Events on the SerpApi free plan for small venues. |
| Places with photos and tips | Foursquare Places API: 500 free Pro calls (page conflicts), 18.75 USD for 1,000 Premium calls. I did not find a storage rule. The open data (OS Places) is free and storable but has no ratings (`poi.md` 4.1). | Not needed. | Foursquare paid calls cost more than the Google UI Kit (free). Do not use. |
| News | GNews free plan permits non-commercial use. NewsAPI free plan does not permit production use. | HasData and SerpApi read Google News. | GNews free or the current RSS is enough. |
| Attractions | Tripadvisor Terra: 0.015 USD for each entity, location ID storage only. | SerpApi Tripadvisor engine, plan needed. | Low value. Overture `arts_and_entertainment` (616 filtered in Salt Lake Valley) plus the Google UI Kit covers attractions. |

Home IP effect: all options in this table run on vendor servers. The home IP contacts only the vendor API.

## 7. Question 6: what the app can store

| Data | Store in the database | Show live only |
|---|---|---|
| Overture, OSM, DABS, TTB places | Yes, with attribution (`poi.md` 4.1) | - |
| Google place ID | Yes, with no time limit | - |
| Google latitude and longitude | 30 days maximum | - |
| Google rating, hours, photos, reviews, names | No | Yes, with the Places UI Kit |
| Google Routes drive time | No storage period found for route results. Store a drive time from a self-hosted router instead. | Yes |
| Ticketmaster events | "Reasonable periods" only. Delete each event after it ends. | - |
| GNews and Google News RSS items | Store the title, link and date (the current design). I did not read the GNews storage terms. | - |
| RealtyAPI listing data and `floodInfo` | The first run accepted storage. I did not read the RealtyAPI terms in this run. | - |
| Walk Score | Caching only on Premium (from 115 USD each month). The free plan is for "free consumer-facing applications only". | Yes, if used. Better: calculate own scores from stored places. |
| Scraper snapshot of Google data | Technically possible. Google gives no license. | - |
| Open-Meteo weather | The free plan uses CC BY 4.0. The terms page does not say more about storage. | - |

## 8. Question 7: other data types for a couple

Free official source first. A request-priced API second.

| Data | Free source | Request-priced API | Note |
|---|---|---|---|
| Drive times | Self-hosted OSRM or Valhalla with the OSM extract (not verified in this run). Storable. | Google Routes: 10,000 free each month, then 5 USD for 1,000. | Google results cannot be stored. A local router needs no traffic data. |
| Walk score | Calculate from stored places in a radius. `slc.md` 13.3 already plans a count within 1,500 m. | Walk Score API: free 5,000 calls each day, free apps only, no caching. Premium from 115 USD. **More than the budget.** | Calculate own score. |
| School ratings | Utah and Idaho state files (`slc.md` 11.2). RealtyAPI detail has a schools block (`realtyapi-test.md` 1). | GreatSchools 52.50 or 97.50 USD. **More than the budget.** | I did not verify the fields of the RealtyAPI schools block. |
| Crime | SLC crime points, FBI API (`slc.md` 11.1). | Not found in this run. | - |
| Internet providers | FCC National Broadband Map bulk files and a public data API. A free account and token are probably necessary (secondary source). | Not researched. | The FCC page refused the automated read. |
| Utility cost | EIA electricity price data, OpenEI Utility Rate Database (not verified in this run). | Not needed. | - |
| Noise | US DOT BTS National Transportation Noise Map (not verified in this run). | Not needed. | - |
| Air quality | Utah DAQ, AirNow, EPA AQS (`slc.md` 9, `boise-compare.md` 7). | Google Air Quality API: 10,000 free each month, then 5 USD for 1,000. | Free official sources are enough. |
| Flights | BTS route data (not verified in this run). Links to Google Flights. | Amadeus Self-Service stopped on 2026-07-17 (secondary sources). SerpApi Google Flights needs a plan. | Low value for a home search. Use links. |
| Trails | SGID trails, OSM (`slc.md` 13.2). | Not needed. | - |
| Ski conditions | NRCS SNOTEL snow data, Utah Avalanche Center (not verified in this run). | Not found. | - |
| Weather history | NOAA NCEI normals (`boise-compare.md` 7.2). Open-Meteo free plan: non-commercial, 10,000 calls each day, CC BY 4.0. | Google Weather API: 10,000 free each month, then 0.15 USD for 1,000. | Free sources are enough. |
| Flood insurance price | FEMA zones only. | RealtyAPI `floodInfo`, 0.005 USD each. | Useful for a home that the couple likes. Request on demand. |

## 9. Note on market statistics

- `boise-compare.md` recommends the Redfin Data Center files.
- The network rule for this project forbids requests to redfin.com from the home IP.
- I did not check the host of the new Redfin files. If the host is redfin.com, use the Zillow and Realtor.com files (the fallback in `boise-compare.md`), or download the files through a vendor.

## 10. Options

| Option | What | Monthly cost (estimate) | Fit |
|---|---|---|---|
| A. No new paid API | RealtyAPI credits. Free official quotas: Google Places UI Kit, Google Routes, Ticketmaster, GNews free, SerpApi free for Google Events. | about 17 USD (RealtyAPI only) | Strong |
| B. A plus a pay-per-use scraper snapshot | Apify or Outscraper snapshot of food and drink ratings and hours each quarter | about 20 to 25 USD | Possible |
| C. HasData Startup as one platform for places, events and news | 49 USD plan plus RealtyAPI | about 66 USD. **More than the budget.** | Weak |
| D. HasData Startup for listings too, in place of RealtyAPI | 49 USD for 20,000 requests at 10 credits. Includes Zillow and Redfin scrapers. | 49 USD | Possible. Not tested. The owner already tested and likes RealtyAPI. |
| E. Official paid Google Place Details for all places | 386 USD | **More than the budget.** Storage not permitted. | Not viable |
| F. SerpApi Starter for events and Tripadvisor | 25 USD plus RealtyAPI | about 42 USD | Weak. The free plan probably covers the event need. |

## 11. Question 8: recommendation

**Use option A. The new paid API set is "none".**

Reasons:

1. The Google Places UI Kit already shows live ratings, hours, photos and reviews. The cap of 10,000 events each month is about 6 times the estimated use.
2. Storage of Google ratings is not permitted with the official API. A scraper gives the data, but with no license.
3. The free quotas of Ticketmaster (5,000 each day), GNews (100 each day), SerpApi (250 each month) and Google Routes (10,000 each month) cover the estimated use.
4. The low price for each request at HasData needs a 49 USD plan. That plan with RealtyAPI is more than the budget.
5. RealtyAPI already gives schools, tax data, insurance estimates and flood data for each listing (`realtyapi-test.md` 12).

First steps:

1. Test Google Events on the SerpApi free plan for Salt Lake City, Lehi and Boise. Count events at Kilby Court, Red Butte Garden and Boise venues.
2. Get a GNews free key. Compare 7 days of results with the Google News RSS feed.
3. Use the Google Routes free cap for drive time on demand. Do not store the results.
4. Set a budget alert of 1 USD in Google Cloud.

**Fallback: option B.** Use it if the couple wants to sort or filter the map by rating.

- Use Apify (5 USD free credit each month) or Outscraper (500 free places each 30 days).
- Snapshot food and drink places only, one time each quarter.
- Store the rating with the date and the source. Show "Google rating, snapshot of (date)".
- Accept that Google gives no license for this data.

## 12. Sources

Vendor prices and terms (read 2026-11-14):

- HasData prices: https://hasdata.com/prices
- HasData Google Maps search documentation (10 credits each request): https://docs.hasdata.com/apis/google-maps/search
- SerpApi prices: https://serpapi.com/pricing
- SerpApi Google Events API: https://serpapi.com/google-events-api
- Outscraper prices: https://outscraper.com/pricing/
- Apify prices: https://apify.com/pricing
- Apify Google Maps Scraper actor: https://apify.com/compass/crawler-google-places
- Google Maps Platform prices: https://developers.google.com/maps/billing-and-pricing/pricing
- Google Places API policies: https://developers.google.com/maps/documentation/places/web-service/policies
- Google Routes API policies: https://developers.google.com/maps/documentation/routes/policies
- Foursquare prices: https://foursquare.com/pricing/
- NewsAPI prices: https://newsapi.org/pricing
- GNews prices: https://gnews.io/pricing
- Walk Score API sign-up and plans: https://www.walkscore.com/professional/api-sign-up.php
- Open-Meteo terms: https://open-meteo.com/en/terms
- FCC broadband data download guidance (secondary search result): https://www.fcc.gov/sites/default/files/Availability-Challenge-Starter-Kit.pdf
- Amadeus Self-Service shutdown (secondary sources): https://www.phocuswire.com/amadeus-shut-down-self-service-apis-portal-developers and https://ignav.com/docs/amadeus-self-service-shutdown

Facts from the first research run (each file has its own source list):

- `docs/rebuild/research/poi.md`
- `docs/rebuild/research/events.md`
- `docs/rebuild/research/slc.md`
- `docs/rebuild/research/boise-compare.md`
- `docs/rebuild/research/realtyapi-test.md`

Repository files:

- `scout/backend/app/services/news.py` (Google News RSS)
- `scout/backend/app/routers/campgrounds.py` (recreation.gov)

## 13. Items that I did not find or did not verify

- The fields of the HasData Google Maps response.
- Which Google Maps fields the Apify base price includes, and which need the details add-on.
- The DataForSEO business data prices. The page returned HTTP 404.
- Google Events coverage of Salt Lake and Boise small venues.
- The storage terms of GNews, SerpApi, Outscraper, Apify and HasData.
- The Foursquare storage rule and the true free call count.
- The RealtyAPI schools block fields and the RealtyAPI storage terms.
- The host of the new Redfin Data Center files.
- The FCC point lookup service, EIA, OpenEI, BTS noise, NRCS SNOTEL and self-hosted router facts. These need a check before the build.

## Verification

Verification date: 2026-11-14. I read each primary page again. I did not trust the report text.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | HasData Startup: 49 USD each month, 200,000 credits, about 2.46 USD for 1,000 requests. Free plan: 100 requests for each tool. | Confirmed, with a note. 2.46 USD is the Google SERP API price. The Web Scraping API costs 0.25 USD for 1,000. The free plan gives 1,000 credits. Most tools get 100 requests. Some tools get 200 or 67. | https://hasdata.com/prices |
| 2 | A HasData Google Maps search request costs 10 credits. | Confirmed. The page says "10 API Credits". It also implies 20 results for each page. | https://docs.hasdata.com/apis/google-maps/search |
| 3 | SerpApi: free 250 searches each month, Starter 25 USD for 1,000, cached searches not counted, no pay-as-you-go. | Confirmed. The free plan also has a limit of 50 searches each hour. | https://serpapi.com/pricing |
| 4 | Outscraper: 3 USD for 1,000 places or reviews. First 500 free each 30 days. | Confirmed. The 3 USD price applies from 501 to 100,000 items. | https://outscraper.com/pricing/ |
| 5 | Apify Google Maps Scraper from 1.50 USD for 1,000 places. Apify Free plan has 5 USD of usage each month. | Corrected. Both numbers are correct. But the Free plan stops at 5 USD. It has no overage. Unused credit does not roll over. A 6,950-place snapshot with details (about 24 USD) needs a paid plan. The Starter plan costs 19 USD each month. | https://apify.com/compass/crawler-google-places and https://apify.com/pricing |
| 6 | Google free caps: Place Details Enterprise 1,000 (then 20 USD for 1,000), Places UI Kit Query 10,000, Routes Essentials 10,000 (then 5 USD for 1,000). | Confirmed. UI Kit Query costs 1 USD for 1,000 after the cap. Places UI Kit Pro has a different cap: 5,000, then 5 USD for 1,000. | https://developers.google.com/maps/billing-and-pricing/pricing |
| 7 | Google permits indefinite storage of place IDs only. Coordinates 30 days maximum. Names, addresses and reviews may not be saved. Scraping is forbidden. | Confirmed. | https://developers.google.com/maps/documentation/places/web-service/policies |
| 8 | NewsAPI free plan: no production use, 24-hour delay. Business 449 USD each month. | Confirmed. | https://newsapi.org/pricing |
| 9 | GNews free plan: 100 requests each day, personal and non-commercial projects. | Corrected. The page says "For trying the API and for non-commercial projects". It does not say "personal". The free plan also has a 12-hour delay. The report does not state this delay. | https://gnews.io/pricing |
| 10 | Walk Score free API: free consumer-facing apps only, no caching. Premium from 115 USD with caching. | Confirmed, with a note. The page does not say "no caching" for the free plan. It lists "Ability to cache data" only as a Premium feature. | https://www.walkscore.com/professional/api-sign-up.php |

### Calculation check

- HasData: 49 USD / (200,000 / 10 credits) = 2.45 USD for 1,000 Maps requests. Correct.
- Place totals: 13,100 + 6,300 + 900 = 20,300. Food and drink: 4,484 + 2,159 + 300 = 6,943, about 6,950. Correct.
- Google Place Details, all places: 19,300 x 20 / 1,000 = 386 USD. Correct. Food and drink: 5,950 x 20 / 1,000 = 119 USD. Correct.
- Outscraper snapshot: 6,450 x 3 / 1,000 = 19.35 USD. Quarterly average 6.45 USD. Correct.
- Apify snapshot: 6,950 x 3.50 / 1,000 = 24.33 USD. Correct.
- **Error:** Apify "about 3.10 USD each month after the 5 USD free credit". This average is wrong. The free credit does not roll over, and the Free plan cannot go above 5 USD. The snapshot month costs about 19.33 USD on top of a paid plan (about 24 USD in that month, estimate). The other two months cost 0 USD.
- SerpApi events: 3 x 6 x 3 x 4.3 = 232 searches. Correct. The margin to 250 is 18 searches.
- GNews: 6 x 30 = 180 requests each month, about 6 each day. Correct.
- Option C: 49 + 17 = 66 USD. Option F: 25 + 17 = 42 USD. Correct.
- RealtyAPI 17 USD: `realtyapi-test.md` gives 16.83 USD with 3,000 detail requests (estimate). Correct. That file also gives a first load of about 54.50 USD. The report does not show this one-time cost.
- Inconsistency: section 1 gives the fallback cost as 10 to 25 USD for each snapshot. Section 10 gives 20 to 25 USD. The calculation supports about 19 to 24 USD.

### Weakest part of the recommendation

- The Google Places UI Kit cost depends on the SKU that a place card uses. The report uses the Query SKU (10,000 free). A card with Pro data bills Places UI Kit Pro (5,000 free, then 5 USD for 1,000). At 1,500 cards each month (estimate), both caps are sufficient. A wrong SKU or a loop in the client code can still cause cost. The 1 USD budget alert is necessary. A budget alert does not stop cost. A hard quota limit in Google Cloud stops it.
- The SerpApi free plan has a margin of 18 searches. One extra query term or one more page each run goes above 250. Then the 25 USD Starter plan is necessary, or the runs must be less frequent.
- GNews free results have a 12-hour delay. Google News RSS has no stated delay. The GNews gain over the current RSS is not proven.
- Fallback option B with Apify needs a paid plan. Outscraper is the only fallback that is pay for use with no plan.

### Decision

The recommendation stays correct with the corrected facts. Option A has no new paid item. Change the fallback text: use Outscraper first (about 19.35 USD for each snapshot, no plan). Use Apify only with a paid plan (Starter 19 USD each month).
