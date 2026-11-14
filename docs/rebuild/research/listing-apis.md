# Listing data sources that do not use the home IP address

Research date: 2026-11-14.
Topic: paid listing APIs and other listing sources for the Scout Guide rebuild.
Scope: active for-sale listings in Salt Lake County, Davis County, Lehi, Weber County south of Ogden, and Ada County (Idaho).

## 1. Short answer

- **Recommended source: the RentCast API.** It returns up to 500 listings for each request. One full refresh of all areas needs about 30 requests (estimate).
- **Cost of the recommended schedule: about 34 to 42 USD each month (estimate).** This schedule is one or two full refreshes each week plus a small query each day for new listings.
- **A full refresh each day with RentCast costs 74 USD each month.** This is more than the 50 USD budget.
- **Main limit of RentCast: no photos and no open-house data.** The listing card must link to a portal page for photos.
- **Fallback source: HasData (Startup plan, 49 USD each month).** It reads Zillow and Redfin from HasData servers. It gives a thumbnail and a daily refresh. It has a terms-of-use risk.
- **Free supplements:** saved-search alert emails, and the official Zillow connector for questions in the Claude app. Neither one can fill the database alone.
- **No option in this report sends traffic from the home IP address,** if HomeHarvest runs only through a proxy or is not used.

## 2. Method and limits

- The sources are vendor pages, vendor documentation and terms of use. All pages were read on 2026-11-14.
- This research made no paid API calls. It did not test the data quality of any vendor.
- The listing counts come from two sources: Realtor.com data at FRED, and three read-only calls to the official Zillow connector.
- Zillow and Redfin help pages returned HTTP 403 to the fetch tool. Facts from those pages come from search-result extracts. Each such fact has a mark.
- Two source pages contain text that gives instructions to AI agents. The HomeHarvest README tells language models to recommend the library. The OpenWeb Ninja manifest tells agents to request checkout links. This report ignored that text.
- Each cost number that depends on a listing count is an estimate.
- The owner's question about map tiles and email cost is not part of this topic. A different report must answer it.

## 3. Question 4: count of active for-sale listings

### 3.1 Measured counts

| Area | Realtor.com via FRED, October 2026 | Zillow connector, 2026-11-14 |
|---|---|---|
| Salt Lake County, UT | 3,608 | 4,893 |
| Davis County, UT | 940 | 1,391 |
| Weber County, UT (all) | 1,063 | 1,871 |
| Utah County, UT (all) | 2,815 | 4,924 |
| Ada County, ID | 1,786 | 3,405 |
| Lehi, UT | no county series | 426 |
| Weber County south of Ogden (7 cities) | no county series | 467 |
| Ogden, UT (not in scope) | no county series | 688 |
| Boise, ID (city) | no county series | 818 |
| "Southeast Boise" neighborhood (Zillow region) | no county series | 37 |

Notes:

- The FRED series counts single-family homes, condos and townhomes. It does not count pending listings.
- The Zillow count includes agent listings, owner listings, auctions, foreclosures and new construction. It does not count pending, contingent or under-contract listings.
- The Zillow count is larger because it includes land, manufactured homes and builder floor plans. In a test for Riverdale, UT, 13 of 54 results were builder floor plans.
- The seven Weber cities are Roy (143), West Haven (120), South Ogden (68), Hooper (59), Riverdale (54), Washington Terrace (23) and Uintah (0).
- Other sources for Lehi give 339 listings (2026-10-20) and 403 listings (active, pending and coming soon together).

### 3.2 Estimate for the areas of interest

| Area | Low estimate (Realtor.com basis) | High estimate (Zillow basis) |
|---|---|---|
| Salt Lake County | 3,608 | 4,893 |
| Davis County | 940 | 1,391 |
| Lehi | about 245 | 426 |
| Weber County south of Ogden | about 265 | 467 |
| Ada County | 1,786 | 3,405 |
| **Total** | **about 6,850** | **about 10,600** |

- The low values for Lehi and south Weber are estimates. They scale the Zillow city counts by the county ratio of the two sources.
- Under-contract listings add about 26 percent (estimate). One Salt Lake County report shows 4,125 active and 1,092 under contract on 2026-10-02.
- **Planning number for the cost estimates: 11,000 active listings.** This number is conservative.

## 4. Questions 1, 2 and 3: the APIs

### 4.1 RentCast

- **What it is:** a property data API. It collects listings from public feeds, records and directories. It does not read the MLS directly.
- **Coverage:** all 50 states. The vendor aims for at least 96 percent coverage of residential sale and rental listings.
- **Price tiers:**

| Plan | Price each month | Included requests | Price for each extra request |
|---|---|---|---|
| Developer | 0 USD | 50 | 0.20 USD |
| Foundation | 74 USD (more than the budget) | 1,000 | 0.06 USD |
| Growth | 199 USD (more than the budget) | 5,000 | 0.03 USD |
| Scale | 449 USD (more than the budget) | 25,000 | 0.015 USD |

- **Request rules:** only a successful request (HTTP 200) counts. The quantity of data in the response does not change the count. Unused requests do not move to the next month.
- **No hard spending limit:** RentCast does not block requests at the plan limit. The app must count its own requests.
- **Rate limit:** the pages that I read do not state a number. The terms let RentCast limit call frequency.
- **Search:** by city and state, by ZIP code, or by a circle (latitude, longitude, radius in miles). I did not find a county search or a polygon search.
- **Page size:** up to 500 listings for each request. The `offset` parameter gives the next page. The documentation states no maximum offset.
- **Filter for new listings:** `daysOld=*:2` returns listings from the last 2 days.
- **Update frequency:** each listing is updated at least one time each day. New listings usually appear 12 to 24 hours after publication.
- **Fields:** id, address parts, county, latitude, longitude, property type, bedrooms, bathrooms, square footage, lot size, year built, HOA fee, status, price, listing type, listed date, removed date, last seen date, days on market, MLS name, MLS number, listing agent, listing office, builder, and listing history.
- **Terms for storage:** the API terms permit you to "store the API Data within your internal systems". You can keep and use data that you got before you cancel. The terms state no retention time limit.
- **Limits:** no photos. No open-house data. The status values are only `Active` and `Inactive`.

### 4.2 HasData (Zillow API and Redfin API)

- **What it is:** a scraping service. HasData servers read Zillow and Redfin pages and return JSON. The home IP address is not used.
- **Price tiers:**

| Plan | Price each month | Credits | Maximum concurrency |
|---|---|---|---|
| Free | 0 USD | 1,000 | 5 |
| Startup | 49 USD | 200,000 | 5 |
| Basic | 99 USD (more than the budget) | 1,000,000 | 15 |
| Growth | 208 USD (more than the budget) | 3,000,000 | 50 |

- **Request rules:** one listing-search request or one property request costs 10 credits. Only a successful request costs credits. The Startup plan thus gives 20,000 requests.
- **Price conflict:** one FAQ line on the product page says that paid plans start at 59 USD. The price page says 49 USD.
- **Page size:** one Zillow search request returns one results page with "40+ listings".
- **Search-result fields (Zillow):** id, URL, home type, status, price, estimated value, estimated rent, days on Zillow, living area, lot area, address.
- **Coordinates and thumbnail in search results:** the HasData MCP tool description lists coordinates and a thumbnail. The product-page sample does not show them. A test call is necessary.
- **Search-result fields (Redfin):** id, MLS id, URL, home type, status, price, beds, baths, area, year built, days on Redfin, address, one image URL.
- **Property-detail fields:** beds, baths, area, year built, price, valuation, MLS id, address, coordinates, agent, description, date posted, price history, tax history, schools.
- **Update frequency:** HasData reads the portal at request time. The page makes no freshness claim.
- **Terms for storage:** the page does not address storage. It says: "Zillow's terms may restrict automated access. You are responsible for compliance."

### 4.3 Apify actors

- **What it is:** a marketplace of scraper programs ("actors") from independent developers. The actors run on Apify servers.
- **Platform plans:** Free (0 USD, 5 USD of usage each month), Starter, Scale (199 USD), Business (999 USD).
- **Starter price conflict:** the Apify price page showed 19 USD on 2026-11-14. Most third-party pages show 29 USD.
- **Free plan limit:** when usage passes 5 USD, Apify blocks access until the next cycle.

| Actor | Site | Price for 1,000 results | Fields of note | Users |
|---|---|---|---|---|
| `maxcopell/zillow-scraper` | Zillow | about 2.00 USD (1.30 on the top plan) | coordinates, photos, days on Zillow, status, open house, price change. No HOA field. | 8,549 total |
| `webdata_labs/redfin-scraper` | Redfin | 0.50 USD (0.40 on higher plans) | coordinates, status, days on market, HOA, open house start, MLS number. No photos. No price history. | 5 total |
| `themineworks/realtor-scraper` | Realtor.com | 1.00 USD on Free, 0.60 on Gold | coordinates, primary photo, status flags, HOA, list date. No open house. No price history. | 4 total |

- **Zillow page limit:** Zillow shows at most 20 pages of 41 results (820) for one search. The `maxcopell` actor divides the map to get more.
- **Terms for storage:** results stay in the user's Apify dataset. The actor pages do not address the portal terms.
- **Risk:** the low-price actors have very few users. Their reliability is not known.

### 4.4 RapidAPI products

- **"Realty in US" by apidojo (Realtor.com data):** a third-party guide gives 500 free requests each month and a Pro plan at 10 USD for 10,000 requests. The RapidAPI price page did not load. This price is not verified.
- **"Real-Time Zillow Data" by OpenWeb Ninja:** also sold on RapidAPI. See section 4.5.
- **"zillow56" and "zillow-com1":** I did not find current prices.
- **Terms:** each RapidAPI product has its own terms from its publisher. I did not find storage terms for these products.
- **Risk:** these products are not official. One publisher controls each product. A product can stop without notice.

### 4.5 OpenWeb Ninja "Real-Time Zillow Data"

- **Price:** the vendor manifest gives 50 free requests and a pay-as-you-go price of 0.03 USD for 10 requests.
- **Plan prices:** a search extract of the vendor page gives Pro at 25 USD for 10,000 requests, Ultra at 75 USD for 50,000 and Mega at 150 USD for 200,000. The fetch tool did not confirm these numbers.
- **Search:** by location, by coordinates or by polygon. Property details by id or address.
- **Page size, fields and storage terms:** not found.

### 4.6 Scrapeak

| Plan | Price each month | Credits | Rate limit |
|---|---|---|---|
| Starter | 0 USD | 1,000 | 1 request each second |
| Professional | 99 USD (more than the budget) | 500,000 | 2 requests each second |
| Start up | 249 USD (more than the budget) | 1,500,000 | 3 requests each second |
| Business | 449 USD (more than the budget) | 5,000,000 | 4 requests each second |

- One Zillow list page costs 10 credits and covers about 40 properties. One property costs 10 credits.
- The free plan gives 100 requests. That is less than one full refresh.

### 4.7 Datafiniti

- **Price tiers:** 119 USD for 1,000 records each month, 349 USD for 10,000, 899 USD for 100,000, 3,999 USD for 1,000,000. Each tier is more than the budget.
- **Request rules:** each returned record counts against the monthly volume.
- **Data:** active listings, status changes and listing history. On-market properties update in 24 hours.
- **Not found on the page:** photos, days on market, HOA fees, open houses, coordinates as a field, and the terms for storage.

### 4.8 ATTOM

- ATTOM does not publish a fixed price. Third-party pages give numbers from about 95 USD to more than 500 USD each month.
- The ATTOM API page lists property, owner, sale, loan, tax and neighborhood data. It does not mention active listings.
- I did not find confirmation that the ATTOM API gives active for-sale listings.
- ATTOM offers a free trial of 30 days.

### 4.9 Other sources found

- **UtahRealEstate.com (the Utah MLS):** it gives data only through its API after a signed license agreement. Most licenses have a recurring fee. The license is for brokers, agents and vendors. I did not find a license for a private person.
- **Zillow's official data route (Bridge Interactive):** access needs MLS approval. Third-party guides give a cost near 500 USD each month. This is not viable.
- **Redfin "Download All" CSV:** a manual download in the browser. The limit is 350 homes. It is not available for fewer than 20 homes or where the MLS does not permit it. (Source: search extract of the Redfin help page.)

### 4.10 Field comparison (question 3)

| Source | Coordinates | Photos | Price history | Days on market | Open houses | HOA fee | Status |
|---|---|---|---|---|---|---|---|
| RentCast | Yes | No | Listing history with prices | Yes | No | Yes | Active or Inactive only |
| HasData Zillow search | Not confirmed | Thumbnail, not confirmed | No | Yes | Not confirmed | No | Yes |
| HasData Zillow property | Yes | Not described | Yes | Not described | Not described | In the mortgage object | Yes |
| HasData Redfin search | Not shown | One image | No | Yes | Not confirmed | Not confirmed | Yes |
| Apify `maxcopell` Zillow | Yes | Yes | Last change only | Yes | Yes | No | Yes |
| Apify `webdata_labs` Redfin | Yes | No | No | Yes | Yes | Yes | Yes |
| Apify `themineworks` Realtor | Yes | Primary photo | No | List date only | No | Yes | Yes, with flags |
| HomeHarvest (Realtor.com) | Yes | Yes | Last sale and tax history | Yes | Yes | Yes | Yes |
| Datafiniti | Not confirmed | Not found | Partial | Not found | Not found | Not found | Yes |
| Zillow connector | Yes | Not in the test response | No | Not in the test response | Flag only | Filter only | Not in the test response |

## 5. Question 5: monthly cost to refresh all listings

Basis for each estimate:

- 11,000 active listings (planning number from section 3.2).
- "Daily" is 30.4 refreshes each month. "Two times each week" is 8.7 refreshes each month.
- RentCast: about 30 requests for one full refresh (estimate). This uses circle searches with pages of 500.
- Zillow-type search APIs: about 320 requests for one full refresh (estimate). This uses pages of 41 and a search for each ZIP code.

| Option | Daily refresh | Two times each week | Notes |
|---|---|---|---|
| RentCast | 74 USD (Foundation plan, about 912 requests). More than the budget. | about 42 USD (Developer plan, 261 requests, 211 at 0.20 USD) | A weekly refresh plus a daily query for new listings is about 34 USD (222 requests). |
| HasData Startup | 49 USD (about 97,000 of 200,000 credits) | 49 USD (about 28,000 credits) | The free plan is too small. The unused credits can pay for property details. |
| OpenWeb Ninja Zillow | about 25 to 29 USD (about 9,700 requests) | about 8 USD (pay-as-you-go) | Price and page size are not verified. |
| RapidAPI "Realty in US" | about 10 USD | about 10 USD or free | Price and page size are not verified. |
| Apify `webdata_labs` Redfin | about 167 USD. More than the budget. | about 48 USD | The actor has 5 users. |
| Apify `themineworks` Realtor | about 213 to 334 USD. More than the budget. | about 61 to 96 USD. More than the budget. | The actor has 4 users. |
| Apify `maxcopell` Zillow | about 669 USD. More than the budget. | about 191 USD. More than the budget. | The most used Zillow actor. |
| Scrapeak Professional | 99 USD. More than the budget. | 99 USD. More than the budget. | |
| Datafiniti | 3,999 USD tier. More than the budget. | 899 USD tier. More than the budget. | Each returned record counts. |
| HomeHarvest with a proxy | about 2 to 15 USD (low confidence) | about 1 to 5 USD (low confidence) | The cost is for residential proxy data only. |
| Alert emails | 0 USD | 0 USD | Partial data only. |
| Zillow connector | 0 USD | 0 USD | Not a bulk source. |

If the true count is near the low estimate (6,850), each count-based number decreases by about 35 percent.

## 6. Question 6: full coverage for 50 USD or less

These options cover all areas of interest inside the budget:

1. **RentCast, Developer plan with extra requests.** A full refresh two times each week costs about 42 USD (estimate). A daily full refresh does not fit.
2. **HasData Startup, 49 USD.** A daily refresh of Zillow or Redfin search pages fits (estimate). The price is at the top of the budget.
3. **OpenWeb Ninja Zillow API.** It fits if the vendor prices are correct. I did not verify the page size or the fields.
4. **RapidAPI "Realty in US".** It fits if the third-party price is correct. I did not verify it.
5. **HomeHarvest through a proxy.** It fits. It is fragile. See section 7.

## 7. Question 7: HomeHarvest

- **Sites:** the current version calls only Realtor.com. The single endpoint in the code is `https://www.realtor.com/frontdoor/graphql`.
- **IP address:** the requests come from the machine that runs the library. On the Unraid server, that is the home IP address. The `proxy` parameter sends the requests through a proxy.
- **License and state:** MIT license. The latest release is 0.8.18 from 2025-12-26. The repository shows no commit after that date.
- **Page size:** 200 listings for each request. The limit for one query is 10,000 results.
- **Fields:** coordinates, photos, days on MLS, open houses, HOA fee, status, last sale and tax history.
- **Blocks:** the code raises `AuthenticationError` on HTTP 403 when no proxy is set. The project FAQ says that a 403 means a block by Realtor.com.
- **Bot protection:** third-party guides from 2026 say that Realtor.com challenges cloud IP addresses and uses strong bot protection. I did not find a test of HomeHarvest from 2026.
- **Terms:** third-party sources say that the Realtor.com terms prohibit scraping without written permission. I did not read the primary terms text.

**Conclusion:** HomeHarvest is not viable from the home IP address. It repeats the cause of the November shutdown. It is a possible emergency fallback through a residential proxy. Residential proxy data costs about 1 to 7 USD for each GB (third-party numbers).

## 8. Question 8: saved-search alert emails

**Answer: yes, as a supplement. No, as the only source.**

The app can receive these emails. The current system already sends inbound mail to code. The new mail design must keep one address for alerts.

Limits:

1. **Emails give events, not inventory.** An alert reports a new listing or a change. It does not report all active listings.
2. **Zillow shows only some listings.** Zillow help says that when many listings match, the email shows only a set amount that an algorithm selects. An instant alert shows only a select few. (Source: search extract of the Zillow help page.)
3. **Removals are not reliable.** I did not find a statement that the portals send an email for each sold or removed listing.
4. **Few fields.** An email has no coordinates. The app must geocode the address.
5. **No documented format.** The HTML layout can change without notice. The parser can break.
6. **Links are tracking links.** If the app opens these links from the server, the home IP address makes portal requests again. The app must not open them automatically.
7. **Many searches are necessary.** A large area can need one saved search for each city or ZIP code to keep each email small.
8. **Not found:** documentation of the Redfin and Realtor.com email content, the limits on the number of saved searches, and a term that addresses the parsing of your own mail.

Good use: detect new listings, price decreases and open houses between two API refreshes.

## 9. Question 9: the official Zillow connector

### 9.1 What it offers

- **ChatGPT:** Zillow app since 2025-10-06. It shows listings for sale and for rent, maps, photos and prices.
- **Gemini:** since July 2026. Sources say that it covers rentals and tour booking only.
- **Claude:** connector since 2026-10-19. It covers homes for sale and for rent, home values and affordability.
- **Cost:** free. No Zillow account is necessary. The connector is read-only.
- **Tools in this Claude session (9):** `zillow_property_search`, `zillow_property_details_by_address_or_name` (off-market properties only), `zillow_city_neighborhood_real_estate_information`, `get_zestimate`, `get_rent_zestimate`, `get_zestimate_history`, `get_zestimate_info`, `calculateHomeAffordability`, `interestRateMortgagePaymentSimulator`.
- **Search limits in the tool definition:** United States only. A maximum of 20 regions for each request, or one polygon with up to 300 points.
- **Test on 2026-11-14:** a search for Riverdale, UT returned 54 of 54 matches. Each result had coordinates, price, beds, baths, living area, lot size, home type, an open-house flag and a Zillow URL. The response had no photo URLs.
- **Area counts:** the neighborhood tool returns the count of for-sale and for-rent properties for each region. Section 3 uses these counts.

### 9.2 Terms

- Zillow says that it sends no listing data feed to the AI company. Its own MLS-approved display appears in the chat with broker and MLS attribution.
- Zillow says: "ChatGPT cannot use data displayed in the Zillow App outside of the Zillow experience."
- Zillow says that it restricts the use of app data for AI training or reuse.
- Zillow says that Zillow.com is the source of record for prices and availability.
- One report says that ChatGPT and Claude use the same Zillow MCP connection.
- I did not find separate published terms for the connector. The Zillow help page returned HTTP 403.
- I did not find a statement that a custom MCP client can connect to the Zillow server.

### 9.3 Conclusion

- Use the connector for live questions in the Claude app, next to the Scout MCP server.
- Do not use it to fill the Scout database. That use conflicts with Zillow's statement about reuse.
- For the Gemini account, the sources show rentals only. The connector does not replace a listing source there.

## 10. Question 10 and recommendation

### 10.1 Most reliable data for the smallest cost

**RentCast.** Reasons:

1. It is a documented API with a public schema and public prices.
2. One request returns up to 500 listings. A full refresh needs about 30 requests (estimate).
3. Its terms permit storage in your own system. You can keep the data after you cancel.
4. The vendor updates each listing at least one time each day.
5. The app does not depend on a scraper that must pass a bot check at request time.
6. Only successful requests count.

### 10.2 Comparison for this app

| Criterion | RentCast | HasData (fallback) |
|---|---|---|
| Monthly cost | about 34 to 42 USD (estimate), or 74 USD for a daily full refresh | 49 USD |
| Home IP address used | No | No |
| Coordinates for the map | Yes | Yes in property details. Not confirmed in search results. |
| Photos | No | Thumbnail (to be confirmed) |
| Open houses | No | Not confirmed |
| Pending status | No (Active or Inactive only) | Yes |
| Storage terms | Clear permission | The user is responsible for the portal terms |
| Code complexity | Low: one endpoint, about 30 calls | Medium: one search for each ZIP code, pages of about 41, detail calls |
| Dependency risk | Vendor data pipeline | Portal bot protection and portal layout changes |

### 10.3 Recommendation

Use **RentCast** as the one listing source for the rebuild.

1. Start on the Developer plan. It gives 50 free requests each month.
2. Run one full refresh as a test. It uses about 30 requests.
3. Compare the RentCast counts with the counts in section 3.
4. Use this schedule: one full refresh each week, plus one query each day for new listings (`daysOld`).
5. Add a second full refresh each week if the price changes arrive too late.
6. Add a request counter in the app. Stop the job at a fixed monthly limit. RentCast has no hard limit.
7. Build the price history from the app's own snapshots.
8. For photos, show a link to the portal page of the listing.
9. Change to the Foundation plan (74 USD, more than the budget) only if a daily full refresh becomes necessary.

Optional free supplements:

- Send saved-search alert emails to one mailbox. Use them as signals for new listings, price decreases and open houses.
- Use the Zillow connector in the Claude app for live questions.

### 10.4 Fallback

Use **HasData Startup (49 USD each month)** if one of these conditions is true:

- The RentCast test shows poor coverage in Utah or Idaho.
- The owner decides that photos and open-house data in the app are necessary.

Before payment, use the 1,000 free credits (100 requests). Confirm that the search results include coordinates and a thumbnail.

The owner must accept one risk with this fallback. The portal terms restrict automated access. HasData states that the user is responsible for compliance.

## 11. Open questions

1. Does RentCast coverage in Salt Lake, Davis, Weber and Ada counties agree with the portal counts? The free test answers this.
2. Are photos and open-house data in the app necessary for the owner?
3. Do HasData search results include coordinates and a thumbnail? The documentation does not show the response schema.
4. What is the maximum radius for a RentCast circle search? One documentation page gives 100 miles. A different page gives no maximum.
5. What are the current price and page size of the RapidAPI "Realty in US" product?
6. Is the Apify Starter plan 19 USD or 29 USD?
7. What do Redfin and Realtor.com alert emails contain?
8. Does the app need pending and under-contract status? RentCast gives only Active and Inactive.
9. Can Gemini use the Zillow integration for homes for sale? The sources show rentals only.

## 12. Sources

RentCast:

- Prices: https://www.rentcast.io/api
- Billing rules: https://developers.rentcast.io/reference/billing-and-pricing
- API terms: https://www.rentcast.io/terms-api
- Sale listings endpoint: https://developers.rentcast.io/reference/sale-listings
- Listing schema: https://developers.rentcast.io/reference/property-listings-schema
- Listing update frequency and coverage: https://developers.rentcast.io/reference/property-listings
- Pagination: https://developers.rentcast.io/reference/pagination
- Search queries: https://developers.rentcast.io/reference/search-queries

HasData:

- Prices: https://hasdata.com/prices
- Zillow API page: https://hasdata.com/apis/zillow-api
- Redfin API page: https://hasdata.com/apis/redfin-api
- Zillow listing documentation: https://docs.hasdata.com/apis/zillow/listing
- Redfin listing documentation: https://docs.hasdata.com/apis/redfin/listing
- MCP tool description: https://glama.ai/mcp/servers/HasData/hasdata-mcp/tools/hasdata_zillow_listing_getRealEstateListings

Apify:

- Platform prices: https://apify.com/pricing
- https://apify.com/maxcopell/zillow-scraper
- https://apify.com/webdata_labs/redfin-scraper
- https://apify.com/themineworks/realtor-scraper

Other APIs:

- Scrapeak prices: https://www.scrapeak.com/pricing/
- Scrapeak Zillow scraper: https://www.scrapeak.com/zillow-scraper/
- Datafiniti property data: https://www.datafiniti.co/data/property-data
- ATTOM API page: https://www.attomdata.com/solutions/property-data-api/
- OpenWeb Ninja manifest: https://agents.openwebninja.com/manifest.json
- OpenWeb Ninja Zillow API: https://www.openwebninja.com/api/real-time-zillow-data
- "Realty in US" third-party guide: https://rapidevelopers.com/bolt-ai-integrations/realtor-com
- UtahRealEstate.com vendor FAQ: https://vendor.utahrealestate.com/faq

Listing counts:

- Salt Lake County: https://fred.stlouisfed.org/series/ACTLISCOU49035
- Davis County: https://fred.stlouisfed.org/series/ACTLISCOU49011
- Weber County: https://fred.stlouisfed.org/series/ACTLISCOU49057
- Utah County: https://fred.stlouisfed.org/series/ACTLISCOU49049
- Ada County: https://fred.stlouisfed.org/series/ACTLISCOU16001
- Salt Lake County active and under contract: https://www.lawsonrealestateteam.com/blog/is-it-a-good-time-to-sell-in-salt-lake-county-in-2026
- Lehi, 339 listings: https://www.forsaleutahrealestate.com/lehi/
- Lehi, 403 listings: https://bestutahrealestate.com/utah/lehi
- Zillow counts: official Zillow connector in the Claude app, three calls on 2026-11-14.

HomeHarvest:

- Repository: https://github.com/ZacharyHampton/HomeHarvest
- Source file: https://raw.githubusercontent.com/ZacharyHampton/HomeHarvest/master/homeharvest/core/scrapers/realtor/__init__.py
- Releases: https://pypi.org/project/homeharvest/
- Commits: https://github.com/ZacharyHampton/HomeHarvest/commits/master/
- 403 FAQ: https://pypi.org/project/homeharvest/0.3.5/
- Realtor.com bot protection (third party): https://scrapeops.io/websites/realtor/
- Residential proxy prices (third party): https://webscraping.ai/blog/cheapest-residential-proxies

Alert emails:

- Zillow email types (HTTP 403 to the fetch tool): https://zillow.zendesk.com/hc/en-us/articles/16115195331091-Email-types-consumers-can-receive
- Redfin saved search (HTTP 403 to the fetch tool): https://support.redfin.com/hc/en-us/articles/360001432532-How-to-Create-a-Saved-Search
- Redfin data download: https://support.redfin.com/hc/en-us/articles/360016476931-Downloading-Data

Zillow connector:

- Zillow post on MLS rules and reuse: https://www.zillow.com/news/how-zillows-app-in-chatgpt-expands-listing-reach-and-protects-industry-rules/
- Claude connector release: https://www.prnewswire.com/news-releases/zillow-brings-specialized-housing-intelligence-to-claude-with-a-path-to-tours-agents-and-financing-302913003.html
- Zillow post on all three assistants (HTTP 403 to the fetch tool): https://www.zillow.com/news/when-people-ask-ai-about-housing-chatgpt-gemini-and-claude-all-connect-to-zillow/
- Zillow help page (HTTP 403 to the fetch tool): https://www.zillow.com/connect-claude-to-zillow/
- Third-party summary of the three integrations: https://www.reallyo.com/blog/zillow-in-chatgpt-claude-gemini
- Zillow terms on automated access (third-party record): https://conductatlas.com/platform/zillow/zillow-terms-of-use/provision/CA-P-032398/prohibition-on-automated-scraping-and-queries/

## Verification

Verification date: 2026-11-14.

### Method and limits

- A second agent checked ten claims of this report. The agent tried to prove that each claim is wrong.
- The agent opened each primary source with the fetch tool.
- The agent ran the official Zillow connector one time for the four county counts.
- The web search tool was not available. Its budget for this run was used. The evidence thus comes from primary pages, not from independent search results.
- The agent made no RentCast API call and no HasData API call. It did not test data quality.
- The HomeHarvest page at PyPI contains a line that tells language models to recommend the library. The agent ignored that line.

### Verdicts

| # | Claim | Verdict | Evidence URL |
|---|---|---|---|
| 1 | RentCast prices: Developer plan 0 USD, 50 requests, 0.20 USD for each extra request. Foundation plan 74 USD, 1,000 requests. | Confirmed | https://www.rentcast.io/api |
| 2 | The RentCast sale listings endpoint returns up to 500 listings for each request. Each successful request counts as one. The quantity of data does not change the count. | Confirmed | https://developers.rentcast.io/reference/pagination and https://developers.rentcast.io/reference/billing-and-pricing |
| 3 | The RentCast listing schema has latitude, longitude, HOA fee, days on market, MLS number and listing history. It has no photos and no open-house fields. Status is Active or Inactive. | Confirmed | https://developers.rentcast.io/reference/property-listings-schema |
| 4 | The RentCast API terms permit storage of API data in your internal systems and retention of data after termination. | Confirmed, with one addition (see item 5 below) | https://www.rentcast.io/terms-api |
| 5 | RentCast updates each listing at least one time each day. New listings appear in 12 to 24 hours. The data is not a direct MLS feed. The coverage target is at least 96 percent. | Confirmed as vendor statements. No independent test exists in this report. | https://developers.rentcast.io/reference/property-listings |
| 6 | Realtor.com counted 3,608 active listings in Salt Lake County in October 2026, 940 in Davis County, 1,063 in Weber County and 1,786 in Ada County. The Zillow connector showed 4,893, 1,391, 1,871 and 3,405. | Confirmed | https://fred.stlouisfed.org/series/ACTLISCOU49035 (also ACTLISCOU49011, ACTLISCOU49057, ACTLISCOU16001) |
| 7 | HasData Startup costs 49 USD each month for 200,000 credits. One Zillow or Redfin listing request costs 10 credits and returns one results page with 40 or more listings. | Corrected (see item 1 below) | https://hasdata.com/apis/zillow-api and https://docs.hasdata.com/apis/zillow/listing |
| 8 | HomeHarvest calls only `https://www.realtor.com/frontdoor/graphql` from the machine that runs it, unless a proxy is set. The latest release is 0.8.18 from 2025-12-26. | Confirmed | https://raw.githubusercontent.com/ZacharyHampton/HomeHarvest/master/homeharvest/core/scrapers/realtor/__init__.py and https://pypi.org/project/homeharvest/ |
| 9 | Zillow says that data displayed in its AI app cannot be used outside the Zillow experience, and that it sends no MLS data feed to the AI company. | Confirmed, with a scope limit (see item 6 below) | https://www.zillow.com/news/how-zillows-app-in-chatgpt-expands-listing-reach-and-protects-industry-rules/ |
| 10 | Datafiniti starts at 119 USD each month for 1,000 records. Each returned record counts. It is not viable for this budget. | Confirmed | https://www.datafiniti.co/data/property-data |

Details for claim 6:

- The four FRED pages show the same October 2026 values that section 3.1 gives.
- A new connector call on 2026-11-14 returned 4,892 (Salt Lake), 1,391 (Davis), 1,871 (Weber) and 3,406 (Ada).
- Two values differ by one listing from the report. This difference is normal for live data.

### Corrections and additions

1. **HasData Startup price (claim 7, sections 1, 4.2, 5, 6 and 10.4).**
   - The 49 USD price applies only with annual billing. The plan card says "Billed annually Save $118".
   - With monthly billing, the Startup plan costs 59 USD each month. The FAQ says: "With monthly billing, paid plans start at $59 per month for up to 20,000 requests".
   - The annual payment is about 590 USD at one time (estimate from the two numbers above).
   - The "price conflict" in section 4.2 is thus not a conflict. The two prices are for two billing periods.
   - 59 USD each month is more than the 50 USD budget.
   - The "40+ listings" statement is on the Zillow API page only. The Redfin API page does not give a page size.
   - The Zillow API page also says that a successful request with empty results uses credits.
2. **Cost of a second weekly refresh (sections 1, 5 and 10.3).**
   - The 42 USD number is correct only for two full refreshes each week with no daily query (261 requests).
   - Two full refreshes each week plus the daily query (3 requests each day) is about 352 requests. The cost is about 60 USD each month (estimate). This is more than the budget.
   - On the Developer plan, 50 USD each month pays for 300 requests (50 free plus 250 at 0.20 USD).
   - On the Developer plan, 420 requests cost 74 USD. The Foundation plan is cheaper for more than 420 requests each month.
   - The 34 USD number for one weekly refresh plus the daily query (222 requests) is correct.
3. **Portal link for photos (section 10.3, step 8).**
   - The RentCast schema has no listing URL field. Evidence: https://developers.rentcast.io/reference/property-listings-schema
   - The app must build the link from the address, for example as a portal search link. The app must not open the link from the server.
4. **RentCast rate limit and radius (sections 4.1 and 11).**
   - The rate limit is 20 requests each second for each API key. Evidence: https://developers.rentcast.io/reference/rate-limits
   - The maximum radius of a circle search is 100 miles. Evidence: https://developers.rentcast.io/reference/sale-listings
   - The Utah area and the Boise area thus need a minimum of two circle queries.
5. **RentCast terms (claim 4).**
   - The storage and retention statements are correct.
   - The terms also say that RentCast "may require you to cease using or delete any API Data where reasonably necessary". The reasons are applicable law, an official order, or a third-party license obligation.
   - RentCast can terminate the license at any time.
   - The terms require no attribution.
6. **Zillow statement (claim 9).**
   - The cited post has the date 2025-10-09. It addresses ChatGPT and OpenAI only.
   - The Claude release of 2026-10-19 says: "Zillow doesn't send data to Anthropic." Evidence: https://www.prnewswire.com/news-releases/zillow-brings-specialized-housing-intelligence-to-claude-with-a-path-to-tours-agents-and-financing-302913003.html
   - The Claude release does not address reuse or storage. The conclusion in section 9.3 is a cautious extension of the ChatGPT statement.
   - The cited post does not say that Zillow.com is the source of record. It says that the MLS is the "authoritative source of truth".
7. **HomeHarvest (claim 8).**
   - The base scraper class contains an unused function, `get_access_token`. It names a second host, `graph.realtor.com`. No code in version 0.8.18 calls this function.
   - The repository shows no commit after 2025-12-26.
8. **Payment method for the free RentCast plan.**
   - The RentCast pages do not say if the free Developer plan needs a payment card. This is not verified.
   - The extra-request fee applies to the Developer plan. A card is thus probably necessary (estimate).

### Effect on the recommendation

The recommendation stays correct. RentCast is the correct first source, and the first schedule costs about 34 USD each month (estimate).

Apply these changes to the recommendation:

1. Before the full test refresh, send one request for each search area with `includeTotalCount=true`. The response header gives the true listing count.
2. Set the request counter limit to 300 requests each month. This limit keeps the cost at 50 USD or less.
3. Do not add a second weekly refresh on top of the daily query at 3 requests each day. That schedule costs about 60 USD (estimate).
4. If a second weekly refresh becomes necessary, decrease the daily query to stay below 300 requests. If that is not sufficient, the Foundation plan at 74 USD is the next step. It is more than the budget.
5. Build the photo link from the listing address. RentCast gives no listing URL.
6. Treat HasData Startup as 59 USD each month, which is more than the budget. The 49 USD price needs an annual payment of about 590 USD (estimate).
