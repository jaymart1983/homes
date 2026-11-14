# Data API platforms with many data types and a low price for each request

Research date: 2026-11-14.
Owner question: "Are there any other api systems like hasdata or apify that have a cheap per request cost that also includes other data than just real estate?"
Scope: an addition to RealtyAPI. RealtyAPI stays the listing source.

## 1. Short answer

- Yes. Several platforms sell many data types with one account and one balance. The best value for this app is in four platforms: Outscraper, HasData, SerpApi and Apify.
- All four read the source site at request time. Their data is current. SerpApi can return a cached copy up to 1 hour old, at no charge.
- **Recommendation: Outscraper, pay as you go.** No subscription. Prepaid credits never expire. 500 places and 500 reviews free every 30 days. After that, 3 USD for 1,000 places with rating, hours and price level.
- **Fallback: Apify Free plan** with the `compass/crawler-google-places` actor. 5 USD of free usage each month, then a hard stop. 1.50 USD for 1,000 places.
- **For events and news: SerpApi Free plan** (250 searches each month) as a gap filler for the free event sources in events.md.
- HasData has the widest catalog for one price unit (2.46 USD for 1,000 requests on Startup). But it has no pay-as-you-go option. Its paid plan (49 USD each month) plus RealtyAPI is **more than the budget**.
- RealtyAPI itself covers Tripadvisor (hotels and reviews), Airbnb, Vrbo, Agoda and Trip.com (attractions). It does not cover Google Maps, Yelp, events or news.
- Each scraper platform reads Google, Yelp or Tripadvisor pages. The terms of those three sites forbid automated access and copying. The platform does not give the app a license to store the data. See section 9.

The base plan of poi.md and events.md does not change. Overture, OSM, Ticketmaster and NowPlayingUtah stay the free base. A platform from this report only adds ratings, hours, review text or extra events.

## 2. Method and limits

- I read vendor price pages, documentation pages and terms pages on 2026-11-14.
- I did not call any paid API. I did not contact Redfin, Zillow, Realtor.com or Homes.com.
- I read the four earlier research files first. I did not repeat their facts. See listing-apis.md (HasData, Apify, RapidAPI real estate), poi.md (Google, Yelp, Tripadvisor official APIs) and events.md (free event sources).
- I did not examine Zyte, Oxylabs or Decodo in depth. They sell proxies and general scraping. They do not sell a matched place or event API at a price for this app on their main price pages, as far as I found. This is a limit of this research.
- Some price pages did not load (OpenWeb Ninja, the RapidAPI price tab). I say so where it applies.

## 3. Coverage matrix (question 2)

Legend: Y = a ready-made endpoint exists. - = not found. ? = not checked.

| Platform | Maps places | Maps reviews | Yelp | Tripadvisor | Events | News | Web search | Real estate | Short-term rentals | Jobs | Social | Weather | Fuel prices |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| RealtyAPI | - | - | - | Y (hotels, reviews) | - | - | - | Y (33 families) | Y (Airbnb, Vrbo, Agoda) | - | - | - | - |
| HasData | Y | Y | Y | - | Y (Google Events) | Y | Y | Y (Zillow, Redfin) | Y (Airbnb) | Y (Indeed) | ? | - | - |
| Outscraper | Y | Y | - (not on price page) | price "unavailable" | - | Y | Y | - | - | - | - | - | - |
| SerpApi | Y | Y | Y | Y | Y (Google Events, Eventbrite search) | Y | Y | Y (Zillow search) | Y (Airbnb search) | Y | Y (Facebook, Instagram, TikTok) | - | - |
| SearchApi | Y | - (no separate API listed) | Y | Y | Y | Y | Y | Y (Zillow) | Y (Airbnb) | Y | Y | - | - |
| Serper | Y (maps, places) | - | - | - | - | Y | Y | - | - | - | - | - | - |
| Scrapingdog | Y | ? | Y | ? | ? | Y | Y | ? | ? | Y | Y (LinkedIn) | - | - |
| DataForSEO | Y (SERP) | Y (business data) | - | Y | ? | Y | Y | - | - | - | - | - | - |
| Apify | Y (actor) | Y (actor) | Y (actors) | Y (actors) | Y (actors) | Y (actors) | Y | Y (actors) | Y (actors) | Y | Y | ? | ? |
| OpenWeb Ninja | Y | Y | Y | - | Y | Y | Y | Y | - | Y | Y (social links) | - | - |
| Bright Data | SERP only (verticals not listed) | ? | ? | ? | ? | ? | Y | ? | ? | ? | ? | - | - |
| ScraperAPI | ? (structured Google endpoints, no list on price page) | ? | ? | ? | ? | ? | Y | ? (Redfin named in docs title only) | ? | ? | ? | - | - |
| ScrapingBee | ? | ? | ? | ? | ? | ? | Y | ? | ? | ? | ? | - | - |
| RapidAPI | Marketplace. Each API has its own publisher and plan. | | | | | | | | | | | | |

- No platform in this list offers fuel prices. No platform offers a weather endpoint that I found. Use a free weather source (for example the US National Weather Service API) if the app needs weather. I did not research weather sources.

Sources: RealtyAPI llms.txt, HasData price page, Outscraper price page, SerpApi home page, SearchApi price page, Serper home page, Scrapingdog price page, OpenWeb Ninja price page. URLs are in section 13.

## 4. Price facts for each platform (question 3)

| Platform | Price unit | Lowest paid plan | Pay as you go (no subscription) | Free tier | Credit expiry | Hard spend limit |
|---|---|---|---|---|---|---|
| RealtyAPI | 1 credit for each request. Some detail endpoints 1 to 3 credits. | PRO 49 USD, 20,000 requests | 0.005 USD for each request | 250 requests each month | Bought credits never expire. Plan credits reset each month. | No. Overage "applies automatically". Access "is never interrupted". |
| HasData | Credits. Named APIs cost 5 or 10 credits. Failed requests are refunded. | Startup 49 USD, 200,000 credits | Not offered | 1,000 credits each month, no card | Not stated for self-serve plans | Not stated |
| Outscraper | Each result (place, review, news item) | No plans | Yes. Prepaid balance or postpaid card. | 500 places, 500 reviews, 50 news, 10 searches. Resets every 30 days. | "Credits ... never expire" | Not stated. A prepaid balance limits spend by its size (estimate). |
| SerpApi | Each successful search. Cached searches are free. | Starter 25 USD, 1,000 searches | Not offered | 250 searches each month, 50 each hour | Not stated | Not stated. No overage price is shown (estimate: the plan quota is a hard stop). |
| SearchApi | Each successful search | Developer 40 USD, 10,000 searches | Not offered | 100 requests at sign-up | Not stated | Not stated. 20% of plan credits each hour. |
| Serper | Each credit | Pack: 50 USD for 50,000 credits | Yes (credit packs) | 2,500 queries, no card | 6 months | Prepaid pack (estimate: natural limit) |
| Scrapingdog | Credits. Google Maps 5, Google News 5, Yelp 1. | Lite 40 USD, 200,000 credits | Not offered | 100 credits | Roll over from Standard plan up | Yes, in effect. Requests return an over-limit response until the next billing date. |
| DataForSEO | Each task. Standard queue is cheaper than Live. | No plans. Minimum deposit 50 USD. | Yes | 1 USD trial credit | "Funds ... do not expire" | Yes. Daily limits for the account or for each API. |
| Apify | USD of platform usage. Each actor sets a price for each result. | Starter 19 USD (includes 19 USD of usage) | Overage on paid plans | 5 USD of usage each month | Plan usage expires at the end of the cycle | Yes. Free plan blocks at 5 USD. Paid plans have a usage limit (Starter maximum 100 USD). |
| OpenWeb Ninja | Plans for each API (on RapidAPI and its own store) | Not found | Store has a pay-as-you-go mode | Not found | Not found | Prepaid credit fails with `usage_exhausted` when empty |
| Bright Data SERP | 1.5 USD for 1,000 requests | Pay as you go | Yes | 5,000 requests each month | Not stated | Yes. Monthly spend limits. |
| ScraperAPI | Credits. Google pages cost 25 credits. | Hobby 49 USD, 100,000 credits | Only on Scaling (475 USD) and up | 1,000 or 5,000 credits (the page conflicts) | Balance resets at renewal | Spend cap on pay-as-you-go plans only |
| ScrapingBee | Credits. 1 to 25 for each request. | Hobby 19 USD, 75,000 credits | Not offered | 1,000 credits | Valid one month | Not stated |

## 5. Cost for each 1,000 requests (question 4)

Calculation basis: the lowest paid plan, or pay as you go where it exists. All values are in USD.

| Platform | Places with rating and hours | Review text | Events | News | Notes |
|---|---|---|---|---|---|
| HasData (Startup) | 2.46 | 2.46 | 2.46 | 2.46 | Price from the HasData table. One request returns one page of results. |
| Outscraper (pay as you go) | 3.00 for each 1,000 **places** | 3.00 for each 1,000 **reviews** | not offered | 9.00 for each 1,000 news items | Price for each result, not each request. 1.00 above 100,000. |
| SerpApi (Starter) | 25.00 | 25.00 | 25.00 | 25.00 | 25 USD / 1,000 searches. Free plan: 250 searches each month. |
| SearchApi (Developer) | 4.00 | not listed | 4.00 | 4.00 | 40 USD minimum each month. |
| Serper (Starter pack) | 1.00 | not found | not offered | 1.00 | Places endpoint fields not checked. |
| Scrapingdog (Lite) | 1.00 (5 credits) | not found | not found | 1.00 (5 credits) | 40 USD minimum each month. Yelp 0.20. |
| Apify (Google Maps actor) | 1.50 base + about 2.00 for full details = about 3.50 for each 1,000 places | about 0.50 for each 1,000 reviews (actor table, Free plan) | depends on the actor | depends on the actor | Free 5 USD usage gives about 1,400 places with details each month (estimate). |
| DataForSEO | 0.60 for each SERP (standard queue, starting rate) | price "varies by source" | not found | not found | Exact Maps and review prices not found on the main page. |
| Bright Data SERP | 1.50 | not found | not found | not found | Google verticals not listed. |
| ScraperAPI (Hobby) | 12.25 (25 credits for a Google page) | not found | not found | not found | General scraper, not a data API. |
| RealtyAPI (credits) | not offered | Tripadvisor reviews: 5.00 to 15.00 (1 to 3 credits, estimate) | not offered | not offered | Tripadvisor endpoint is for hotels. |

Size of the need (estimates, from poi.md and events.md):

- About 25,000 places in the areas of interest (poi.md estimate, made before the Utah area became smaller). The new area (Salt Lake County, Lehi, Boise area) has fewer. Assume 20,000 (estimate).
- One full rating snapshot with Outscraper: about (20,000 - 500 free) x 3 / 1,000 = **about 58.50 USD one time** (estimate). This is **more than the monthly budget** if done in one month. Spread it over 3 to 4 months, or enrich only the four target groups near the couple first.
- Monthly refresh of only new or opened places: probably under 500 places, so inside the free tier (estimate).
- Google Events gap fill: 2 areas x about 5 queries x 4 pages x 4 runs each month = about 160 searches (estimate). This fits the SerpApi Free plan (250).

## 6. Live data or stored data (question 5)

| Platform | Live for each request? | Evidence |
|---|---|---|
| RealtyAPI | Yes | Price page footer: "live market data". realtyapi-test.md confirmed current listings. |
| HasData | Yes | listing-apis.md: HasData reads the portal at request time. |
| Outscraper | Yes for scraper services | Each task runs a scrape. The B2B Lead Generation product is a stored database. |
| SerpApi | Yes, with a 1-hour cache | Cached results expire after 1 hour and are free. `no_cache=true` forces a new fetch. |
| SearchApi, Serper, Scrapingdog | Yes (search at request time) | Serper: results "in 1-2 seconds". No cache rule found for SearchApi or Scrapingdog. |
| Apify Google Maps actor | Yes | The actor "opens the Google Maps website" on each run. Each result has a `scrapedAt` time. |
| DataForSEO | Yes, with delay in the Standard queue | Standard tasks wait in a queue. Live tasks return at once at a higher price. |
| OpenWeb Ninja | Mixed | Local Business Data, Events and News: "in real-time". Local Business Database: "refreshed every 30 days". |

## 7. One account and one balance for all data types (question 6)

- **Yes:** HasData, Outscraper, SerpApi, SearchApi, Serper, Scrapingdog, DataForSEO, Apify, ScraperAPI, ScrapingBee. One credit pool pays for all endpoints of the platform.
- **Probably yes, not stated:** RealtyAPI. The price page says every plan includes "All 7 API integrations" and lists about 30 platforms. It does not state one shared balance. The credits page says "1 Request = 1 Credit" with no family exception. Test one Tripadvisor call and read the counter to confirm.
- **No:** RapidAPI. Each API is a separate subscription from a separate publisher. One RapidAPI account pays all of them, but the quota is per API.
- **Not clear:** OpenWeb Ninja. Its store says it "sells access on plans". A `plan_required` error names the plans that cover a call. This suggests one plan does not cover all APIs.

## 8. RealtyAPI coverage (question 8)

From https://www.realtyapi.io/llms.txt: 33 API families and 426 endpoints.

- **Tripadvisor:** `search_hotels`, `details_byid`, `reviews_byid`. Hotels only. I found no restaurant or attraction search.
- **Airbnb:** home search by destination, home details, availability, reviews, experience details, host details.
- **Vrbo:** details, reviews, availability, host details, search by location.
- **Agoda:** details, search, rooms, price grid, flights.
- **Trip.com:** details, search, trains, `attractions/search`.
- **Apartments.com, Hotpads, Trulia, Auction.com, LoopNet:** more US real estate and rental sources.
- **Not covered:** Google Maps, Yelp, events, news, jobs, weather.
- **Credits:** see section 7. Detail endpoints can cost 1 to 3 credits. The cost of each endpoint is in the API Playground.

Use for this app: Airbnb and Vrbo search could show short-term rentals near a listing. That is a possible extra layer. It does not fill the restaurant, event or news need.

## 9. Storage terms (question 9)

Platform terms:

- **SerpApi:** the "U.S. Legal Shield" covers the lawful collection of public search data. It does not cover how the customer uses the data. It applies to the Production plan (150 USD) and up only.
- **HasData:** "You are responsible for compliance" with the target site terms (listing-apis.md).
- **Apify:** results stay in the user's dataset. Actor pages do not address the target site terms (listing-apis.md).
- **Outscraper, Scrapingdog, Serper, SearchApi:** I did not find a storage clause on their price pages.

Source site terms:

- **Google Terms of Service:** forbid the use of "automated means to access content" against the robots instructions. https://policies.google.com/terms
- **Google Maps Platform (official API):** only the place ID may be stored with no time limit. See poi.md.
- **Yelp Terms of Service:** section 7.2(10) forbids "any robot, spider ... or other automated device". Section 7.2(14) forbids the use of the service to populate "a searchable database". Section 5.3 forbids copying Yelp content.
- **Yelp official API:** 24-hour cache maximum. See poi.md.
- **Tripadvisor Terms of Use:** forbid "any robot, spider, scraper or other automated means". Copying needs "prior written permission".
- **Tripadvisor official API:** location ID only. See poi.md.

What this means for the app:

- A scraper platform gives data but not a license. The app stores data that the source site forbids to copy.
- The risk is on the account holder, not on the home IP address. The platform servers make the requests. The home IP address contacts only the platform API.
- This research does not give legal advice. The owner decides the risk level.
- A lower-risk design (estimate): store only the place ID, rating and hours as a dated snapshot for private use by two persons. Do not republish. Do not store review text. Show review text live when a user opens a place.

## 10. Reliability evidence (question 7)

| Platform | Evidence found | Not found |
|---|---|---|
| Apify `compass/crawler-google-places` | 697,575 users total, 48,232 each month, rating 4.71 of 5, 98.0% run success. Author: Apify team (Compass). | Company age on a source |
| SerpApi | Office in Austin, Texas. Logo wall with Nvidia, Shopify, Perplexity and the United Nations. Public status pages for each engine (for example serpapi.com/status/tripadvisor). Legal Shield up to 2 million USD. | Founding year, user count |
| HasData | Free tier and public price list. Failed requests refunded. | Company age, user count, status page |
| Outscraper | Public price list. Credits never expire. | Company age, user count, status page |
| DataForSEO | Spend limits, sandbox, non-expiring funds. | User count, status page |
| Bright Data | Large proxy vendor. Spend limits on SERP API. | Facts checked in this run |
| OpenWeb Ninja | Many APIs on RapidAPI. | Prices, user count, status page |
| RapidAPI products | One publisher for each API. A product can stop without notice (listing-apis.md). | Per-API reliability |

- I did not find independent reliability reports for these platforms in this run. I did not use the web search budget for review sites.
- Company founding years are not given here, because I did not confirm them on a source.

## 11. Fit for this app

Needs: two users, one home server, small monthly cost, current data, home IP address must stay clean.

| Option | Monthly cost (estimate) | Data types for the app | Fit |
|---|---|---|---|
| Outscraper pay as you go | 0 USD in a normal month. About 58.50 USD one time for a full rating snapshot. | Places with rating, hours, price level, reviews, news | Strong |
| Apify Free plan | 0 USD (hard stop at 5 USD) | Places, reviews, events and many more through actors | Strong as fallback |
| SerpApi Free plan | 0 USD (250 searches) | Google Events, Google News, Maps, Yelp, Tripadvisor | Strong for events gap fill |
| HasData Startup | 49 USD. **More than the budget** with RealtyAPI. | All needed types at 2.46 USD for each 1,000 | Possible only if RealtyAPI stays on pay-as-you-go credits and the owner accepts about 66 USD |
| HasData Free | 0 USD (100 named-API requests each month) | Same types | Possible for small tests |
| SearchApi Developer | 40 USD. **More than the budget** with RealtyAPI. | Wide catalog | Weak |
| Scrapingdog Lite | 40 USD. **More than the budget** with RealtyAPI. | Maps, news, Yelp | Weak |
| Serper | 50 USD pack for 6 months (about 8.33 USD each month, estimate) | Search, news, maps | Possible. No events. No reviews found. |
| DataForSEO | 50 USD minimum deposit, then usage | SERP, business data | Possible. Prices for Maps and reviews not found. |
| SerpApi Starter | 25 USD | All types | Weak (25 USD for each 1,000) |
| RapidAPI and OpenWeb Ninja | Unknown | Many | Weak (prices not found, separate plans) |
| ScraperAPI, ScrapingBee, Bright Data, Zyte, Oxylabs, Decodo | 19 USD and more | General scraping | Not viable for this need. The app would need its own parsers. |

Budget view (estimate): RealtyAPI on pay-as-you-go credits costs about 2 to 17 USD each month (realtyapi-test.md). Outscraper and SerpApi Free add 0 USD in a normal month. The total stays near 20 USD. The 50 USD budget has room for the one-time rating snapshot.

## 12. Ranking as an addition to RealtyAPI (question 10)

1. **Outscraper (pay as you go).** 3 USD for 1,000 places, 3 USD for 1,000 reviews, 500 of each free every 30 days. No subscription. Credits never expire. It gives the one thing the free base cannot give: ratings and hours. Limit: no events endpoint on the price page.
2. **SerpApi (Free plan, 250 searches each month).** 0 USD. Paid: 25 USD for 1,000 searches. Widest catalog: Google Events, Google News, Maps, Yelp, Tripadvisor, Eventbrite search. Public status pages. Use it to fill event gaps in Boise and Lehi, where the free feeds are weaker. Too expensive for bulk place data.
3. **Apify (Free plan, 5 USD usage each month).** 0 USD with a hard stop. Google Maps actor: 1.50 USD for 1,000 places plus about 2.00 USD for details. Largest public user count (697,575 users for the Maps actor). Many actors for events and other sites. Fallback for Outscraper.

HasData is fourth. It has the best single price unit (2.46 USD for 1,000 on Startup) and one balance for every needed type. It drops to fourth because it has no pay-as-you-go option and the 49 USD plan breaks the budget.

## 13. Open questions

- Does one RealtyAPI credit balance pay for Tripadvisor and Airbnb calls? Test one call and read the counter.
- Does the Outscraper Google Maps result include `opening_hours`, `rating`, `reviews` count and `price_level` in the base price? The price page groups "places" but I did not read the field list.
- Does Outscraper or HasData set a hard spend limit? Not found.
- Serper: does the places endpoint return rating and hours? Not checked.
- OpenWeb Ninja and RapidAPI prices: the pages did not load.
- Company age and independent reviews: not found in this run.

## 14. Sources

- RealtyAPI llms.txt: https://www.realtyapi.io/llms.txt
- RealtyAPI pricing: https://www.realtyapi.io/pricing
- RealtyAPI credits: https://www.realtyapi.io/docs/api-credits
- HasData pricing: https://hasdata.com/prices
- Outscraper pricing: https://outscraper.com/pricing/
- SerpApi pricing: https://serpapi.com/pricing
- SerpApi engine list and Legal Shield: https://serpapi.com/
- SerpApi cache rule: https://serpapi.com/search-api
- SerpApi Google Events fields: https://serpapi.com/google-events-api
- SerpApi status page example: https://serpapi.com/status/tripadvisor
- SearchApi pricing and engines: https://www.searchapi.io/pricing
- Serper home and pricing: https://serper.dev/
- Scrapingdog pricing: https://www.scrapingdog.com/pricing/
- DataForSEO pricing: https://dataforseo.com/pricing
- Apify pricing: https://apify.com/pricing
- Apify Google Maps actor: https://apify.com/compass/crawler-google-places
- OpenWeb Ninja pricing: https://www.openwebninja.com/pricing
- OpenWeb Ninja store rules: https://agents.openwebninja.com/llms-full.txt
- Bright Data SERP pricing: https://brightdata.com/pricing/serp
- ScraperAPI pricing: https://www.scraperapi.com/pricing/
- ScrapingBee pricing: https://www.scrapingbee.com/pricing/
- Google Terms of Service: https://policies.google.com/terms
- Yelp Terms of Service: https://terms.yelp.com/tos/en_us/20200101_en_us/
- Tripadvisor Terms of Use: https://tripadvisor.mediaroom.com/us-terms-of-use
- Earlier research in this folder: listing-apis.md, poi.md, events.md, egress.md, realtyapi-test.md

## Verification

Checked on 2026-11-14. Each claim was checked against the primary page.

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | Outscraper: pay as you go, credits never expire, 3 USD for 1,000 places and reviews, first 500 free every 30 days | Confirmed. The page also gives 1 USD for 1,000 above 100,000. | https://outscraper.com/pricing/ |
| 2 | HasData: 2.46 USD for 1,000 on Startup (49 USD) for Maps, reviews, Yelp, Events, News, Airbnb, Zillow. Free plan 1,000 credits each month. No pay as you go. | Confirmed. The page lists only monthly plans. | https://hasdata.com/prices |
| 3 | SerpApi: Free 250 searches each month, Starter 25 USD for 1,000, only successful searches count | Confirmed. The FAQ says cached, errored and failed searches do not count. | https://serpapi.com/pricing |
| 4 | SerpApi: 1-hour cache, cached results free, `no_cache=true` forces a live fetch | Confirmed | https://serpapi.com/search-api |
| 5 | Apify Free: 5 USD usage each month, blocked when used up, no rollover | Confirmed. Starter is 19 USD, overage limit at most 100 USD. | https://apify.com/pricing |
| 6 | Apify Google Maps actor: from 1.50 USD for 1,000 places, 697,575 users, 98% run success, live scrape | Confirmed. The page does not say "live" in words. It says the actor opens Google Maps on each run. | https://apify.com/compass/crawler-google-places |
| 7 | RealtyAPI: 33 families, Tripadvisor (hotels, reviews), Airbnb, Vrbo. No Google Maps, Yelp, events or news. | Confirmed. 426 endpoints. Tripadvisor has 6 endpoints, hotel search only. | https://www.realtyapi.io/llms.txt |
| 8 | RealtyAPI bills overage automatically and never interrupts access. One shared balance not stated. | Confirmed. Text: "additional requests are billed at your plan's overage rate" and "Your API access is never interrupted." | https://www.realtyapi.io/docs/api-credits |
| 9 | Yelp Terms forbid robots and automated access, and forbid populating a searchable database | Confirmed. Sections 7.2(10) and 7.2(14). This version is dated 2019-12-13. I did not confirm that no newer version exists. | https://terms.yelp.com/tos/en_us/20200101_en_us/ |

Calculation check:

- Outscraper snapshot: (20,000 - 500) x 3 / 1,000 = 58.50 USD. Correct.
- Apify: 1.50 + 2.00 = 3.50 USD for 1,000 places with details. 5 / 3.50 x 1,000 = about 1,430 places. "About 1,400" is correct.
- HasData Startup plus RealtyAPI: 49 + 17 = 66 USD. Correct.
- Serper: 50 / 6 = 8.33 USD each month. Correct.
- Events searches: 2 x 5 x 4 x 4 = 160. Correct.
- SearchApi 4.00, Scrapingdog 1.00 (Yelp 0.20), ScraperAPI 12.25 for each 1,000. Correct.
- RealtyAPI Tripadvisor reviews: 1 to 3 credits x 0.005 USD = 5 to 15 USD for each 1,000. Correct.
- No calculation errors found.

Small correction of wording:

- Section 1 says SerpApi cached copies are "at no charge". The pricing page says cached searches do not count. The search-api page says "Cached searches are free". Both pages agree. No change needed.
- Owner context gives the RealtyAPI PRO overage as 0.004 USD for each request. This report uses 0.005 USD, the no-subscription credit price. Both are valid for their own plan.

Weakest part of the recommendation:

- The 20,000-place count is an estimate with no direct source. A larger count raises the one-time snapshot cost at 3 USD for each 1,000.
- The report did not confirm which fields the Outscraper base place price includes (rating, hours, price level). If hours need an extra paid field, the cost rises.
- The storage risk under the Google, Yelp and Tripadvisor terms stays with the account holder. A platform gives data, not a license.
- Mitigation: enrich only the target categories in the areas of interest first. Then the snapshot can fit in the free 500 places every 30 days, or cost a few USD.

Result: the recommendation stays correct with the checked facts.
