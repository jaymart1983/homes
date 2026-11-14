# Event data for the Salt Lake City area

Research date: 2026-11-14.
Topic: event sources for the Scout Guide rebuild.
Scope: Lehi, Salt Lake County, Davis County, and Weber County south of Ogden. Boise is a second area.

## 1. Short answer

- Use two automated sources and one venue feed. All three are free.
  1. The NowPlayingUtah iCal feed. It gives community, arts, festival and market events.
  2. The Ticketmaster Discovery API. It gives ticketed concerts, sports and theatre with coordinates.
  3. The Delta Center events RSS feed. The Delta Center sells tickets through SeatGeek, not Ticketmaster.
- Add seasonal items by hand or through the MCP server. Examples are farmers markets and the Red Butte concert series.
- No source in this set needs a browser. No source in this set costs money.
- Remove the current browser scrape of allevents.in and bandsintown.com.
- Bandsintown, Songkick and Meetup do not give API access for a personal project. Eventbrite has no location search. PredictHQ does not publish prices.

## 2. Method and limits

- I read the two repository files that the task named.
- I read vendor documentation, terms pages and local calendar pages.
- I made about 26 plain HTTP requests from this Mac to public calendar pages. No host received more than 8 requests. I used no browser automation.
- I had no API keys. I did not call the Ticketmaster API or the SeatGeek API. Coverage for those two APIs is not tested.
- Three terms pages refused automated reads with HTTP 403: `seatgeek.com/api-terms`, the Eventbrite API terms, and the Meetup help article. For those pages I used search summaries. Each such fact has a note.
- Each number that I did not measure or read has the label "estimate".

## 3. Current code (facts from the repository)

- `scout/scraper/app/sites/events.py` opens two aggregator pages for each city in the Patchright browser: `allevents.in/{city}/all` and `bandsintown.com/c/{city}-{state}`.
- The file reads schema.org JSON-LD `Event` blocks from the page HTML.
- The file comment says that Eventbrite and 10times returned 0 events.
- The event id is `sha1(title|start|venue)`, cut to 16 characters. This id removes exact duplicates only.
- All 2,586 live rows have the source `jsonld`. The schema comment in `scout/db/schema.sql` names `ticketmaster | seatgeek`, but no code calls those APIs.
- `scout/backend/app/routers/events.py` finds the event type from keywords in the title. It has no venue table and no cross-source match.
- This design sends browser traffic from the home IP address to two commercial sites. The rebuild must remove it.

## 4. Question 1: API comparison

| API | Access rule | Rate limit | Price | Storage terms | Location search | Use for this app |
|---|---|---|---|---|---|---|
| Ticketmaster Discovery | Register for an API key on the developer portal. | 5,000 calls each day and 5 requests each second by default. | No fee is named in the terms. | Do not cache or store Event Content "other than for reasonable periods". Remove content in 24 hours if the owner asks. | Yes. `geoPoint` plus `radius`, or `dmaId`, `city`, `stateCode`. | Yes. Primary API. |
| SeatGeek Platform | Create an account and request a `client_id`. | Not published. Third-party reports conflict. | The documentation says the API "will remain completely free and open". A third-party report from October 2026 says the terms permit fees. | Attribution with the SeatGeek logo is necessary. Resale is prohibited. I did not confirm the cache rule. | Yes. `lat`, `lon`, `range`, or `geoip`. | Optional. Add it only if a key is available. |
| Eventbrite | Private token or OAuth. | The terms say 1,000 calls each hour for each token. The documentation says 2,000 each hour and 48,000 each day. | No fee found. | Delete stored content when access ends. | No. The event search endpoint stopped on 2019-12-12. | No. |
| Bandsintown | A key comes from an artist account. Each key links to one artist. | Not found. | Not found. | Not found. | No. The endpoints are artist-based. | Not viable. Bandsintown does not accept personal projects. |
| PredictHQ | Account plus API token. A free trial exists. | Not found. | Not published. Third-party pages give 75 USD each month (2024) or 500 USD each year. These figures conflict. | Not found. | Yes (not examined in detail). | Weak. The price is unknown and probably more than the budget. |
| Meetup | GraphQL with OAuth. Only a member with a Meetup Pro subscription can create an OAuth client. | 500 points each 60 seconds. | Meetup Pro. A third-party page gives 55 USD each month for each group. Not confirmed. | The API License Terms apply. I did not read them. | The guide shows event search inside a Pro network only. | Not viable. The cost is more than the budget. |
| Songkick | New API key applications are not processed. A partnership agreement and a license fee are necessary. | Not found. | The fee amount is not on the page. A Wikipedia mirror gives 500 USD each month. Not confirmed. | Not found. | Yes in the old API (not examined). | Not viable. Songkick does not approve hobby projects. |

Notes on each API:

### Ticketmaster Discovery API

- Default quota: "5000 API calls per day and rate limitation of 5 requests per second". Source: https://developer.ticketmaster.com/products-and-docs/apis/getting-started/
- Deep paging limit: `size * page` must be less than 1,000. Source: https://developer.ticketmaster.com/products-and-docs/apis/discovery-api/v2/
- The `latlong` parameter is deprecated. Use `geoPoint` (a geohash) with `radius` and `unit`.
- Venue objects include `location.latitude` and `location.longitude`. The app does not need to geocode these events.
- Sources in the API: Ticketmaster, Universe, FrontGate Tickets and Ticketmaster Resale (TMR).
- Terms: the app must not "cache or store any Event Content other than for reasonable periods". No period is given. Source: https://developer.ticketmaster.com/support/terms-of-use/
- Terms: Ticketmaster can limit or block an app that makes "a large number of calls" that are "not primarily in response to direct user actions". No threshold is given.
- Terms: the app must not earn revenue from the API. Scout Guide has no commercial use.
- My interpretation, not legal advice: one daily sync of about 30 to 120 calls is a small number. Keep future events only. Delete each event a short time after it ends.
- Salt Lake City coverage: ticketmaster.com lists events at Maverik Center, Utah First Credit Union Amphitheatre, The Depot, Eccles Theater and The Union. Source: https://www.ticketmaster.com/discover/salt-lake-city
- I did not test the API for these venues. Test this after you get a key.
- The same API and code work for Boise.

### SeatGeek Platform API

- Documentation mirror: https://seatgeek.github.io/
- The developer portal at https://developer.seatgeek.com/ needs JavaScript. I did not read it.
- The terms page https://seatgeek.com/api-terms returned HTTP 403 to automated reads. A search summary of that page says: logo attribution is necessary, resale is prohibited, and free and commercial apps are permitted.
- Third-party rate limit reports conflict: 1,000 requests each hour (Jentic) and smaller per-endpoint numbers (DataImpulse). Sources: https://jentic.com/apis/seatgeek.com/seatgeek and https://dataimpulse.com/blog/seatgeek-api/
- SeatGeek is the ticket provider for the Delta Center, the Utah Jazz and the Utah Mammoth. Source: https://www.deltacenter.com/news/seatgeek-is-now-the-ticketing-provider-at-delta-center/
- The Delta Center website feed gives the same arena schedule with less risk. See section 5.

### Eventbrite API

- The documentation says: "Access to this API was shut down at 11:59 pm PT on Thursday, December 12, 2019" for event search. Source: https://www.eventbrite.com/platform/api
- The remaining list endpoints need a known venue id or organization id.
- Many local Eventbrite events appear in NowPlayingUtah. One event in my sample linked to an Eventbrite ticket page.

### Bandsintown API

- "Each API Key is linked to a single artist unless authorized otherwise by Bandsintown."
- "We do not accept requests for personal or educational projects, and we do not offer public keys for any artist."
- Source: https://help.artists.bandsintown.com/en/articles/7053475-what-is-the-bandsintown-api

### PredictHQ

- The price page shows no prices. It shows "Free Trial - No Credit Card Needed". Source: https://www.predicthq.com/pricing
- G2 lists a Lite plan at 75 USD each month. G2 last changed that page on 2024-10-10. G2 says that the trial has a duration of 14 days. Source: https://www.g2.com/products/predicthq/pricing
- Software Advice gives 500 USD each year. Source: https://www.softwareadvice.com/scm/predicthq-profile/
- PredictHQ is a demand-forecast product for companies. It is not a good match for a personal map layer.

### Meetup API

- Meetup help says that only members with an active Meetup Pro subscription can create new OAuth consumers. Source: https://help.meetup.com/hc/en-us/articles/41453576628749-How-can-I-get-access-to-Meetup-s-API (read through a search summary).
- Rate limit: "500 points in your queries every 60 seconds". Source: https://www.meetup.com/graphql/guide/

### Songkick API

- "Whilst this work is ongoing, we are unable to process new applications for API keys." Source: https://www.songkick.com/api_key_requests/new
- "We are currently not approving API requests for student projects, educational purposes or hobbyist purposes." Source: https://www.songkick.com/developer

### One more API: JamBase Data

- JamBase is a concert data API. I examined it as a replacement for Bandsintown and Songkick.
- Developer plan: 0 USD, non-commercial, 1,000 requests each month. Startup plan: 500 USD each month. This paid plan is more than the budget.
- The price page does not say if a location search exists. Source: https://data.jambase.com/pricing
- Not necessary for the recommended set.

## 5. Question 2: local calendars for Salt Lake City

| Calendar | Platform | Content | Result |
|---|---|---|---|
| NowPlayingUtah | WordPress with the Artsopolis "Apollo" theme. The Utah Cultural Alliance manages it. | Statewide arts, festivals, community events, markets, sports. | Best local source. It has a full-calendar iCal feed. |
| Visit Salt Lake | Simpleview | The same events as NowPlayingUtah. | The page says that Visit Salt Lake "partners with NowPlayingUtah.com". Use NowPlayingUtah directly. |
| Salt Lake City Weekly | CitySpark widget in a JavaScript page | Community and nightlife events. | No feed found. The calendar needs a browser. Do not use. |
| University of Utah | Trumba (web name `university-of-utah`) | Campus events. Many are student group meetings. | JSON, iCal and RSS feeds work. Optional layer. |
| Red Butte Garden | Custom site (probably Django, an inference) | About 22 garden events. Concert series from May to September. | No feed. No JSON-LD events. Add events by hand or with the AI. |
| Delta Center | WordPress with Modern Events Calendar | Jazz games, Mammoth games, concerts. | RSS feed with event date and hour fields. Use it. |
| Salt Lake City (slc.gov) | WordPress | City events and permitted special events. | The events RSS feed returned 0 items. The `/calendar/` page loads data with JavaScript. Low value. |
| Salt Lake County | EventActions | County events. | The page has a "Subscribe to this Calendar" link. I did not confirm the feed format. |
| Salt Lake County Arts and Culture | WordPress. Tickets through ArtTix. | Eccles Theater, Abravanel Hall, Capitol Theatre, Rose Wagner. | RSS feed with 10 items and no event date field. NowPlayingUtah has these venues. |
| Discover Davis | Not examined (HTTP 403) | Davis County events. | A search result says that NowPlayingUtah events "feed through" to this calendar. |
| Farmers markets | Static page on slc.gov | 15 markets with day, season, hours and address. | No feed. The page says "Updated May 2026". Add markets as repeating events one time each season. |

Measured coverage of the NowPlayingUtah feed (one download on 2026-11-14):

- 7,745 event occurrences and 1,504 unique event pages for all of Utah.
- 861 unique events have an address in the area of interest. I matched city names in the address, so this number is an estimate.
- 84 percent of the occurrences start before 2027-02-01. The last start date is 2027-12-31.
- 51 occurrences have "farmers market" in the title.
- Venues with unique events in the feed: Eccles Theater (22), Abravanel Hall (19), Rose Wagner (19), The Depot (16).
- More venues with unique events in the feed: Urban Lounge (15), The State Room (13), Hale Centre Theatre (6).
- Venues with 0 events in the feed: Delta Center, Maverik Center, Utah First Credit Union Amphitheatre, America First Field, Kilby Court, Kingsbury Hall, Sandy Amphitheater.
- Conclusion: NowPlayingUtah does not include the large arena and amphitheatre events. A ticket API or venue feeds are necessary for those.

Farmers market list source: https://www.slc.gov/sustainability/local-food/farmers-markets/
The USDA farmers market directory page returned HTTP 403. I did not examine it.

## 6. Question 3: feed formats of the local calendars

| Calendar | iCal | RSS | JSON | JSON-LD | Address of the feed |
|---|---|---|---|---|---|
| NowPlayingUtah, full calendar | Yes | Not found | Not found | Yes, on each event page | `https://nowplayingutah.com/wp-json/apollo/v1/calendar/subscribe/all?format=ics` |
| NowPlayingUtah, one organization | Yes | - | - | - | `https://nowplayingutah.com/wp-json/apollo/v1/calendar/subscribe/organization/{org_id}?format=ics` |
| Visit Salt Lake | Not found | Yes, 30 items | Not found | Not examined | `https://www.visitsaltlake.com/event/rss/` |
| University of Utah | Yes, 324 events | Yes, 500 items | Yes, 200 events | - | `https://www.trumba.com/calendars/university-of-utah.json` (also `.ics` and `.rss`) |
| Delta Center | Not found | Yes, 10 items in one response | Not found | Yes, 12 `Event` blocks on `/events/` | `https://www.deltacenter.com/events/feed/` |
| Salt Lake County Arts and Culture | Not found | Yes, 10 items | Not found | No | `https://www.saltlakecountyarts.org/events/feed/` |
| Salt Lake City (slc.gov) | Not found | Yes, but 0 items | Not found | No | `https://www.slc.gov/events/feed/` |
| Salt Lake County | Not confirmed | Not found | Not found | Not examined | `https://eventactions.com/eventactions/slco#/subscribe` |
| City Weekly | Not found | Not found | Not found | No events | - |
| Red Butte Garden | Not found | Not found | Not found | No events | - |

Field notes:

- NowPlayingUtah iCal: each `VEVENT` has `UID`, `DTSTART`, `DTEND`, `SUMMARY`, `DESCRIPTION`, `LOCATION` and `URL`. `LOCATION` is a street address. The feed has no `GEO` field and no venue name.
- NowPlayingUtah iCal: the `UID` format is `{event id}-{date}-{time}@nowplayingutah.com`. The first part identifies the event series.
- NowPlayingUtah iCal: times are local times. The calendar header says `X-WR-TIMEZONE:America/Boise`, which is Mountain Time. 149 occurrences start at midnight, so those events probably have no start time.
- NowPlayingUtah iCal: the file size was 10.5 MB. The response header was `cache-control: public, max-age=3600`.
- NowPlayingUtah iCal: the site text says that the subscription "only includes 3 months of current and upcoming events". The measured file included later dates.
- NowPlayingUtah JSON-LD: each event page has one `Event` block with name, dates, venue name, postal address and organizer. It has no coordinates.
- Delta Center RSS: items have `mec:startDate`, `mec:startHour`, `mec:endDate`, `mec:endHour`, `mec:location` and `mec:category`.
- Delta Center RSS: one response has 10 items. WordPress feeds usually accept `?paged=2` for the next items. I did not test this.
- Delta Center JSON-LD: `startDate` is a date with no time.
- Visit Salt Lake RSS: the event dates are text inside the description. The feed has no location field.
- University of Utah JSON: fields include `eventID`, `title`, `location`, `startDateTime`, `endDateTime`, `canceled` and `permaLinkUrl`. The feed has no coordinates.

## 7. Question 4: sources that work from a server with no browser

| Source | Works with a plain HTTP client | Evidence |
|---|---|---|
| Ticketmaster Discovery API | Yes, by design | REST and JSON with an API key. Not tested, because I had no key. |
| SeatGeek Platform API | Yes, by design | REST and JSON with a `client_id`. Not tested. |
| NowPlayingUtah iCal feed | Yes | `curl` with a Safari User-Agent returned HTTP 200 in 8.5 seconds. |
| NowPlayingUtah event pages (JSON-LD) | Yes | `curl` returned HTTP 200. The JSON-LD is in the static HTML. |
| University of Utah Trumba feeds | Yes | `curl` returned HTTP 200 for `.json`, `.ics` and `.rss`. |
| Delta Center RSS and events page | Yes | `curl` returned HTTP 200 for the two addresses. |
| Visit Salt Lake RSS | Yes | A server-side request returned the feed with 30 items. |
| Salt Lake County Arts RSS | Yes | `curl` returned HTTP 200. |
| slc.gov farmers market page | Yes | A server-side request returned the full list. |
| Red Butte Garden pages | Yes, but HTML only | `curl` returned HTTP 200. A parser for this one site is necessary. |
| Salt Lake City Weekly calendar | No | The page loads a CitySpark script. The static HTML has no events. |
| slc.gov `/calendar/` | No | The static page shows "loading...". |
| Salt Lake County calendar | Not confirmed | The static page shows "Loading...". |
| Eventbrite, Bandsintown, Songkick, Meetup, PredictHQ | Not applicable | The API has no search, or access is closed, or access costs money. |

Caution for the NowPlayingUtah feed:

- One request with the User-Agent `ScoutGuide-research/0.1` returned HTTP 403.
- One request with a Safari User-Agent returned HTTP 200.
- One HEAD request with a `Mozilla/5.0 (compatible; ...)` User-Agent returned HTTP 520. This result does not prove a cause.
- The site is behind Cloudflare. The feed possibly refuses unknown client names.
- I did not find a terms-of-use page for the feed. The site offers the feed to the public as a calendar subscription.
- Recommended: send an email to the Utah Cultural Alliance. Tell them about the personal use. Ask which client name they prefer.

## 8. Question 5: how to remove duplicate events

The same show can come from Ticketmaster, NowPlayingUtah and the venue feed. For example, The Depot has 16 events in NowPlayingUtah and it is also on ticketmaster.com.

Recommended design:

1. Keep each source record. Store it in `event_source_records` with a unique key of `(source, source_id)`.
   - Ticketmaster: the event `id`.
   - NowPlayingUtah: the `UID`.
   - Trumba: the `eventID`.
   - Delta Center: the item `guid`.
   - AI or hand entry: a generated id with the source `manual`.
2. Add a `venues` table with name, address, coordinates and a list of other names.
3. Resolve each record to a venue.
   - If the record has coordinates, find a venue in a radius of 150 m (estimate).
   - If the record has an address only, normalize the address and find the same address.
   - If no venue matches, geocode the address one time and create a venue.
4. Normalize each title before the comparison.
   - Change to lower case and remove punctuation.
   - Remove a year at the start, such as "2026".
   - Remove filler words: "presents", "live", "tickets", "with special guest".
   - Change "vs." and "at" between team names to one token.
5. Two records are the same event if all of these conditions are true:
   - The local start date is the same.
   - The venue is the same, or the two points are in a radius of 200 m (estimate).
   - The start times are in a range of 90 minutes (estimate), or one record has no time.
   - The title similarity is 0.45 or more with `pg_trgm` (estimate), or one token set contains the other.
6. Write one row in `events` for each real occurrence. Write one row in `event_links` for each source record.
7. Merge fields by source priority.
   - Start time and coordinates: venue feed first, then Ticketmaster, then NowPlayingUtah.
   - Description and category: NowPlayingUtah first.
   - Ticket link: keep all links.
8. Group repeated occurrences into one series. Use the first part of the NowPlayingUtah `UID` as the series id.
   - The map shows one pin for each series at a venue, with the next date.
   - This prevents 394 pins for 6 shows at Hale Centre Theatre.
9. Give the AI two MCP tools: `merge_events` and `split_event`. A person or the AI can then correct a wrong match.
10. Record each near match in a review table. Use this data to adjust the thresholds.

Technical notes:

- `fuzzystrmatch` is installed now. It has `levenshtein`, but trigram similarity is better for titles.
- `pg_trgm` is a standard PostgreSQL contrib extension. Confirm that `CREATE EXTENSION pg_trgm` works in the PostGIS image.
- Do the match in SQL with a date filter first. The table is small, so no special index is necessary at the start.
- The thresholds above are estimates. Tune them with real data.

Geocoding note:

- NowPlayingUtah gives addresses with no coordinates. The app must geocode each new address one time.
- The area has about 861 unique events (estimate), and many events share a venue. The number of addresses is small.
- The US Census Geocoder accepts 10,000 records in each batch file. The page does not name a key or a price. Source: https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.html
- Store the result in the `venues` table. Do not geocode the same address again.

## 9. Question 6: recommended set with no browser scrape from the home IP address

Automated sources:

| Source | Use | Schedule | Requests each day (estimate) |
|---|---|---|---|
| NowPlayingUtah iCal feed | Community, arts, festivals, markets. Filter by city or by polygon after geocoding. | One time each day | 1 |
| Ticketmaster Discovery API | Concerts, sports, theatre at Ticketmaster venues. Two queries: Salt Lake area and Boise area. | One time each day | 30 to 120 |
| Delta Center RSS feed | Jazz, Mammoth and arena concerts. | One time each day | 2 to 5 |

Optional sources:

| Source | Use | Condition |
|---|---|---|
| University of Utah Trumba JSON | Campus events. Use a filter for public categories. | Add only if the couple wants campus events. |
| SeatGeek Platform API | Second ticket source with coordinates. | Add only if SeatGeek issues a `client_id` and the terms permit this use. |
| Visit Salt Lake RSS | Short list of 30 featured events. | Use only to compare with the other sources. It has the same events as NowPlayingUtah. |

Entries by hand or by the AI through the MCP server:

- Farmers markets: about 15 repeating events each season, from the slc.gov list.
- Red Butte Garden concert series: about 31 shows in 2026, announced one time each year.
- Events that the couple finds in City Weekly or other sites.

Ticketmaster query notes:

- Use `geoPoint` with the geohash of downtown Salt Lake City and a radius of 40 miles (estimate).
- This radius includes Ogden and Park City. Remove those events with the area polygon in PostGIS.
- The API returns a maximum of 1,000 items for one query. Split the query into one date window for each month.
- Worst case for 12 months and two areas: 120 calls each day (estimate). This is 2.4 percent of the default quota.

Home IP address safety:

- The total is fewer than 130 requests each day (estimate), and most go to one official API with a key.
- The feeds are made for calendar clients. The app reads each feed one time each day.
- The current system uses a full browser on commercial sites. The new set removes that traffic.
- Use conditional requests (`If-Modified-Since` or `ETag`) where the server supports them.
- Stop a source for 24 hours after an HTTP 403 or HTTP 429 response. Do not retry in a loop.
- If the owner wants zero event traffic from the home IP address, a Cloudflare Worker can fetch the feeds. I did not examine the Worker limits for a 10.5 MB file.

## 10. Comparison of the options for this app

Conditions: personal use, two users, Salt Lake City, small monthly cost.

| Option | Monthly cost | Browser needed | Covers arenas | Covers community events | Fit |
|---|---|---|---|---|---|
| A. NowPlayingUtah feed + Ticketmaster API + Delta Center feed + hand entries | 0 USD | No | Yes (Ticketmaster venues not tested) | Yes | Strong |
| B. Ticketmaster API + venue feeds + hand entries, with no NowPlayingUtah feed | 0 USD | No | Yes (not tested) | Weak | Possible |
| C. SeatGeek API as an added source | 0 USD (not confirmed) | No | Yes, including the Delta Center | No | Possible |
| D. PredictHQ | Not published. 75 USD each month in one 2024 listing. More than the budget. | No | Probably | Not known | Weak |
| E. Eventbrite API | 0 USD | No | No | No location search | Weak |
| F. Bandsintown, Songkick or Meetup API | Access closed, or a license fee, or Meetup Pro. More than the budget. | No | - | - | Not viable |
| G. Browser scrape of aggregator sites (current design, or City Weekly) | 0 USD | Yes | Partial | Partial | Not viable. It puts the home IP address at risk. |

## 11. Recommendation

Recommended: option A.

- It is free.
- It uses three fetch jobs in plain Python. No browser and no n8n are necessary.
- Ticketmaster events arrive with coordinates. NowPlayingUtah events need one geocode for each new address.
- The two sources overlap only at some venues. The duplicate rules in section 8 handle the overlap.
- The AI can add or correct events through the MCP server.

Fallback: option B.

- Use it if NowPlayingUtah refuses the feed or changes the feed.
- Keep Ticketmaster and the Delta Center feed.
- Add the Visit Salt Lake RSS feed and the Salt Lake County Arts RSS feed as small lists of featured events.
- Add community events by hand or with the AI.
- Option B misses most small community events.

First steps for the code:

1. Register for a Ticketmaster API key. Count the returned events for each Salt Lake venue.
2. Write to the Utah Cultural Alliance about the feed and the client name.
3. Build the `venues`, `events`, `event_source_records` and `event_links` tables.
4. Build the three fetch jobs. Start with one run each day.
5. Remove `scout/scraper/app/sites/events.py` from the scraper container.

## 12. Open questions

- Ticketmaster coverage is not tested. Which Salt Lake venues return events from the API, and how many are resale duplicates?
- Does NowPlayingUtah permit a daily read of the full feed by a personal app? Which client name must the app send?
- Can the owner get a SeatGeek `client_id` now? What rate limit and cache rule apply?
- Which source gives Real Salt Lake games (America First Field), Kilby Court shows, Sandy Amphitheater shows and Kingsbury Hall shows?
- Does the Red Butte Garden concert list appear in NowPlayingUtah during the season? The November feed cannot show this.
- Which local calendar is the Boise equivalent of NowPlayingUtah? I did not examine Boise calendars.
- What feed format does the Salt Lake County EventActions calendar give?
- What retention period is a "reasonable period" for Ticketmaster data? The terms give no number.

## 13. Sources

Vendor documentation and terms:

- https://developer.ticketmaster.com/products-and-docs/apis/getting-started/
- https://developer.ticketmaster.com/products-and-docs/apis/discovery-api/v2/
- https://developer.ticketmaster.com/support/terms-of-use/
- https://www.ticketmaster.com/discover/salt-lake-city
- https://seatgeek.github.io/
- https://seatgeek.com/api-terms (HTTP 403 to automated reads)
- https://jentic.com/apis/seatgeek.com/seatgeek
- https://dataimpulse.com/blog/seatgeek-api/
- https://www.eventbrite.com/platform/api
- https://www.eventbrite.com/platform/docs/rate-limits
- https://www.eventbrite.com/help/en-us/articles/833731/eventbrite-api-terms-of-use/ (read through a search summary)
- https://help.artists.bandsintown.com/en/articles/7053475-what-is-the-bandsintown-api
- https://www.predicthq.com/pricing
- https://www.g2.com/products/predicthq/pricing
- https://www.softwareadvice.com/scm/predicthq-profile/
- https://www.meetup.com/graphql/guide/
- https://help.meetup.com/hc/en-us/articles/41453576628749-How-can-I-get-access-to-Meetup-s-API (read through a search summary)
- https://www.songkick.com/api_key_requests/new
- https://www.songkick.com/developer
- https://data.jambase.com/pricing
- https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.html

Local calendars:

- https://nowplayingutah.com/event/
- https://nowplayingutah.com/organization/eagle-mountain-city/ (the page with the subscribe text)
- https://nowplayingutah.com/wp-json/apollo/v1/calendar/subscribe/all?format=ics
- https://www.visitsaltlake.com/events/
- https://www.visitsaltlake.com/event/rss/
- https://www.visitsaltlake.com/events/submit-events/
- https://events.utah.edu/
- https://www.trumba.com/calendars/university-of-utah.json
- https://www.deltacenter.com/events/
- https://www.deltacenter.com/events/feed/
- https://www.deltacenter.com/news/seatgeek-is-now-the-ticketing-provider-at-delta-center/
- https://redbuttegarden.org/events/
- https://www.redbuttegarden.org/concerts
- https://www.ksl.com/article/51478310/red-butte-announces-30-new-concerts-for-2026--and-1-rescheduled-show
- https://www.cityweekly.net/events/events-f7093939
- https://www.slc.gov/events/
- https://www.slc.gov/events/feed/
- https://www.slc.gov/calendar/
- https://www.slc.gov/sustainability/local-food/farmers-markets/
- https://saltlakecounty.gov/events-calendar
- https://www.saltlakecountyarts.org/events/
- https://www.saltlakecountyarts.org/events/feed/
- https://discoverdavis.com/calendar/ (HTTP 403 to automated reads)

Repository files:

- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/sites/events.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/backend/app/routers/events.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/db/schema.sql`

## Verification

Verification date: 2026-11-14. A second agent did this check. The agent tried to prove that each claim is wrong.

### Method and limits

- I opened each primary source page directly.
- I downloaded the NowPlayingUtah feed one time (HTTP 200, 10,477,974 bytes). I counted the records with a Python script.
- I made 2 requests to the Delta Center feed and 1 request to the Visit Salt Lake RSS feed.
- The web search tool had no remaining budget in this run. I used direct reads of source pages only.
- G2 and Software Advice returned HTTP 403. I did not read the third-party PredictHQ prices.
- I had no Ticketmaster API key. Ticketmaster coverage stays untested.

### Verdicts

| # | Claim (short) | Verdict | Evidence | Evidence URL |
|---|---|---|---|---|
| 1 | Ticketmaster default quota is 5,000 calls each day and 5 requests each second. The daily sync needs 30 to 120 calls (estimate). | Confirmed | The page says: "All API keys are issued with a default quota of 5000 API calls per day and rate limitation of 5 requests per second." The call estimate agrees with the deep paging rule `size * page < 1000`. I did not find the maximum page size in the documentation. | https://developer.ticketmaster.com/products-and-docs/apis/getting-started/ |
| 2 | Ticketmaster terms prohibit storage "other than for reasonable periods" and permit a block of apps with many calls not caused by user actions. No number is given. | Confirmed | The two quoted rules are on the terms page. The page gives no period and no call threshold. The page also says that Ticketmaster can end the license "at any time for any reason". | https://developer.ticketmaster.com/support/terms-of-use/ |
| 3 | The NowPlayingUtah feed returned HTTP 200 with 7,745 occurrences and 1,504 unique events. About 861 are in the area of interest (estimate). The feed has addresses but no coordinates. | Confirmed | My download gave 7,745 `VEVENT` records, 1,504 unique event pages, 7,745 `LOCATION` fields and 0 `GEO` fields. My city-name match gave 864 unique events in the area (estimate). | https://nowplayingutah.com/wp-json/apollo/v1/calendar/subscribe/all?format=ics |
| 4 | Visit Salt Lake uses NowPlayingUtah as the source of its events calendar. | Corrected (small) | The submit page says: "Visit Salt Lake and its websites use Now Playing Utah to drive our event-specific content." In the 30 RSS items, 29 were in the NowPlayingUtah feed. 1 item was a convention entry that is only on Visit Salt Lake. | https://www.visitsaltlake.com/events/submit-events/ |
| 5 | The Delta Center sells through SeatGeek. The NowPlayingUtah feed had 0 Delta Center events. The Delta Center RSS feed has start date and start hour fields. | Corrected | Part 1 is correct. Part 2 is wrong. Part 3 is correct but the feed is short. See "Correction for claim 5" below. | https://www.deltacenter.com/events/feed/ |
| 6 | Eventbrite stopped its event search API on 2019-12-12. The remaining endpoints need a venue id or an organization id. | Confirmed | The documentation says: "Access to this API was shut down at 11:59 pm PT on Thursday, December 12, 2019." The remaining list endpoints are `/organizations/{id}/events/` and `/venues/{id}/events/`. | https://www.eventbrite.com/platform/api |
| 7 | Bandsintown does not accept personal or educational projects. Each key links to one artist. | Confirmed | The two quoted sentences are on the help page. | https://help.artists.bandsintown.com/en/articles/7053475-what-is-the-bandsintown-api |
| 8 | Songkick does not process new API key applications. A partnership agreement and a license fee are necessary. Hobby projects are not approved. | Confirmed | The developer page has the partnership, fee and hobby sentences. The application page says: "we are unable to process new applications for API keys." | https://www.songkick.com/developer and https://www.songkick.com/api_key_requests/new |
| 9 | Only a member with an active Meetup Pro subscription can create a Meetup OAuth client. | Confirmed | The help article says: "Only members with an active Meetup Pro subscription will be able to create new OAuth consumers." It also says that a Pro subscription "does not guarantee approval". The HTML page returned HTTP 403. I read the article through the help center API on the same host. | https://help.meetup.com/api/v2/help_center/en-us/articles/41453576628749.json |
| 10 | PredictHQ does not publish prices. Third-party pages give 75 USD each month or 500 USD each year. | Unverifiable (in part) | Confirmed part: the PredictHQ price page shows no prices. It shows "Free Trial - No Credit Card Needed". Not verified: the two third-party figures. G2 and Software Advice returned HTTP 403. | https://www.predicthq.com/pricing |

### Correction for claim 5

- SeatGeek: correct. Each of the 10 items in the Delta Center feed links to `seatgeek.com/venues/delta-center-1/tickets`. The feed does not contain the word "Ticketmaster".
- The source article has the date 2023-10-10. It names the Delta Center and the Utah Jazz. It does not name the Utah Mammoth.
- NowPlayingUtah count: wrong. The feed has 48 unique Delta Center events (53 occurrences).
  - The `LOCATION` value is `301 South Temple, Salt Lake City, UT 84101`.
  - Each description names the Delta Center.
  - 41 events are Utah Jazz or Utah Mammoth games.
  - 7 events are other shows. Examples: Trans-Siberian Orchestra, Jonas Brothers, Monster Jam, PBR.
  - The last Delta Center start date in the feed is 2027-02-12.
- The feed counts in my download (7,745 and 1,504) are the same as the counts in the report. A different feed version is thus not the probable cause. The probable cause is an address pattern that did not match (my inference).
- Delta Center RSS: the fields `mec:startDate` and `mec:startHour` are present. One response has 10 items.
- `?paged=2` returned the same 10 items. The feed thus gives only the next 10 events (2026-11-14 to 2026-11-27 in my download).
- Time check for those 10 events: 9 start times agree with NowPlayingUtah. 1 differs: Utah Mammoth vs. Colorado Avalanche on 2026-11-18 is 8:00 pm in the venue feed and 19:00 in NowPlayingUtah.

### More corrections to section 5 (venue counts in the NowPlayingUtah feed)

I matched each venue by street address in `LOCATION`.

| Venue | Report | Measured | Address in the feed |
|---|---|---|---|
| Delta Center | 0 | 48 | `301 South Temple` |
| Kilby Court | 0 | 37 | `741 W Kilby Ct` |
| Maverik Center | 0 | 13 | `3200 South Decker Lake Drive` |
| Kingsbury Hall | 0 | 13 | `1395 East President's Circle` |
| America First Field | 0 | 0 | - |
| Sandy Amphitheater | 0 | 0 | - |
| Utah First Credit Union Amphitheatre | 0 | 0 | - |

- The counts for Eccles Theater (22), Abravanel Hall (19), Rose Wagner (19), The Depot (16), Urban Lounge (15), The State Room (13) and Hale Centre Theatre (6) agree with the report.
- The three venues with 0 events are outdoor venues. A November download cannot show their summer events (my inference).
- The conclusion in section 5 is wrong for arenas. NowPlayingUtah includes Delta Center and Maverik Center events.

### One more observation

- One request to the NowPlayingUtah feed with the default `curl` client name returned HTTP 200. The feed does not refuse all non-browser client names.
- I did not repeat the request that returned HTTP 403 in the report.

### Effect on the recommendation

- Option A stays the best option. The cost stays 0 USD each month. No browser is necessary.
- One part changes. The Delta Center RSS job is not necessary for coverage.
  - NowPlayingUtah gives 48 Delta Center events for about 3 months.
  - The Delta Center RSS feed gives 10 events for about 2 weeks.
- Revised recommendation: build two daily fetch jobs first.
  1. The NowPlayingUtah iCal feed.
  2. The Ticketmaster Discovery API for the Salt Lake area and for Boise.
- Make the Delta Center RSS feed an optional third job. Its only function is a start-time check for the next 10 arena events.
- Ticketmaster stays necessary for Boise, because NowPlayingUtah has Utah events only.
- Ticketmaster is probably also necessary for the summer amphitheatre events. This is not tested.
- The overlap between NowPlayingUtah and Ticketmaster is larger than the report said. The Maverik Center and The Depot are in the two sources. The duplicate rules in section 8 stay necessary.
- The two steps before the build stay correct: get a Ticketmaster API key and count events for each venue, and write to the Utah Cultural Alliance.
