# Scraper service: code analysis

Date: 2026-11-14. Commit: `06f8ae4`. Part: `scout/scraper` (12 files, 1,309 lines).

Facts come from the code and from the repository history. Each estimate has the label "estimate". Each unproven idea has the label "hypothesis".

## 1. Summary

- The scraper is one container. It runs one headful Chromium (Patchright) on a virtual display. A FastAPI control API on port 9100 starts each job.
- All site traffic leaves from the home IP address. The code has no proxy option.
- Redfin is the primary source. The scraper calls Redfin internal endpoints from inside a loaded Redfin page.
- The largest request volume does not come from the listing pull. It comes from three per-listing enrichment passes: photo, facts and gallery.
- Estimate: during a backlog, the service sends about 22,000 direct requests each day to `www.redfin.com`. It also loads about 384 full listing pages each day.
- The repository history records 29,000 failed scrapes in 3 weeks against a Redfin block (commit `06f8ae4` message).
- The CAPTCHA relay shows the live browser to a phone through noVNC. The VNC server has no password. A path token in the repository is the only protection on the public route.
- The control API has no authentication. One endpoint loads any URL and returns the page content.
- The target scope needs restaurants, coffee shops, wineries, breweries, shopping and entertainment. The scraper has no code for these data types.
- Recommendation: drop the Redfin adapter, the Zillow adapter, the Idaho stub and the CAPTCHA relay. Keep the JSON-LD event parser. Replace the listing source with a paid API.

## 2. How the service works

1. `entrypoint.sh` starts Xvfb, x11vnc, websockify (noVNC) and uvicorn.
2. The backend scheduler sends a POST request to the scraper control API (`http://scraper:9100`).
3. `browser.job()` takes one lock. Only one job uses the browser at a time.
4. A site module drives the shared page.
5. For listings, the scraper sends the rows to the backend (`POST /realestate/ingest`). For events, photos and facts, the scraper returns the data in the HTTP response.
6. If Zillow or the Idaho site shows a challenge, the relay notifies the phone. A person solves the challenge through noVNC.

The scraper does not write to the database. The scheduler, the queue and the block cooldown are in the backend, not in the scraper.

## 3. Components

| Component | Files | Purpose | Quality | Verdict |
|---|---|---|---|---|
| Control API | `app/main.py` | HTTP endpoints that start jobs | fair | rewrite |
| Browser session | `app/browser.py` | One shared Chromium, job lock, memory recycle | fair | refactor |
| Configuration | `app/config.py` | Environment settings | fair | rewrite |
| CAPTCHA relay | `app/relay.py`, VNC parts of `entrypoint.sh` | Human solve of a challenge through noVNC | fair | drop |
| Redfin adapter | `app/sites/redfin.py` | Listings, photos, facts from Redfin internal endpoints | fair | drop |
| Zillow adapter | `app/sites/zillow.py` | First page of Zillow search results | poor | drop |
| Events adapter | `app/sites/events.py` | schema.org JSON-LD `Event` extraction | good | refactor |
| Idaho adapter | `app/sites/idaho.py` | Stub for Idaho state park campgrounds | poor | drop |
| Generic fetch | `/fetch_extract` in `app/main.py` | Load a URL, extract fields with CSS rules | fair | rewrite |
| Container image | `Dockerfile`, `entrypoint.sh` | Playwright base image, Xvfb, VNC, uvicorn | fair | rewrite |
| Dependencies | `requirements.txt` | Four pinned packages | fair | refactor |
| Package marker | `app/sites/__init__.py` | Empty file | good | keep |

## 4. Site scrapers

### 4.1 Redfin (`app/sites/redfin.py`, 448 lines)

Method:

1. The browser loads `https://www.redfin.com/` to get cookies (line 406).
2. The page runs `fetch()` against Redfin internal endpoints (lines 36-41). The requests carry the browser TLS data, the cookies and the session.
3. `location-autocomplete` resolves the location text to a region id (lines 64-86).
4. `gis-csv` returns listing rows. This is the endpoint behind the Redfin "Download All" link. It has a limit of 350 rows (line 29).
5. `_pull_region` divides the price range into bands to pass the 350-row limit. It permits a maximum of 24 CSV requests for each region (lines 374-402).
6. `og_photos` gets the full HTML of each listing page and reads one `og:image` tag (lines 89-135).
7. `listing_details` gets the listing HTML and two detail endpoints (`belowTheFold`, `aboveTheFold`) for each listing (lines 256-295).

Output fields for each listing: `id`, `source_site`, `address`, `lat`, `lng`, `price`, `beds`, `baths`, `sqft`, `status`, `url`, `thumbnail_url`, `agent`. The `agent` field is always `None` (line 438).

Important points:

- The CSV request uses `status=9` and `uipt=1,2,3,4,5,6` (line 358). The pull contains active listings only. It contains no sold listings.
- The code keeps 12 CSV columns and ignores the others (lines 414-439).
- From memory of the export format, the CSV has more columns: year built, lot size, HOA, days on market, MLS number and open-house times. Verify with one sample file.
- If this is correct, the facts pass gets data that the CSV already gave.
- The scraper never sets the open-house fields. The database has `is_open_house` and `open_house_at` columns.
- About 125 lines are debug functions (lines 138-167 and 298-352).
- The module docstring is stale. Step 3 (the `gis` JSON call for photos) does not occur in `scrape()`.

### 4.2 Zillow (`app/sites/zillow.py`, 132 lines)

Method:

1. The browser loads `https://www.zillow.com/homes/for_sale/<slug>_rb/` (lines 109-111).
2. If the PerimeterX "Press & Hold" challenge shows, the code calls the relay and waits for a person (lines 112-115).
3. After the solve, the browser loads the page again (line 119).
4. The code searches all embedded JSON for objects that have the shape of a listing (lines 51-68).

Important points:

- The adapter reads the first result page only. `max_pages` has no effect (line 107).
- The database has 101 Zillow rows against 13,031 Redfin rows. The adapter gave almost no data.
- The scheduler never starts a Zillow job. Only a manual request starts one.
- `baths` becomes an integer. A value of 2.5 becomes 2 (line 96).
- `status` uses the Zillow vocabulary (`FOR_SALE`). Redfin uses `Active`. The two sources do not agree.

### 4.3 Events (`app/sites/events.py`, 136 lines)

Method:

1. The browser loads two aggregator pages for each city: `allevents.in/<city>/all` and `bandsintown.com/c/<city>-<state>` (lines 31-34).
2. A regular expression finds each `application/ld+json` script block (line 15).
3. `_walk` collects each object whose `@type` contains `Event` (lines 37-48).
4. `extract_events` maps each object to a flat record. The record id is a SHA-1 hash of title, start date and venue (lines 87-88).

Important points:

- `extract_events` is a pure function. It needs HTML text only. It is the most reusable code in this part.
- The caller can supply a list of URLs (line 120). This path lets an AI client send event pages for extraction.
- The slug rules give `salt-lake-city` and `salt-lake-city-ut` for "Salt Lake City, UT". The adapter needs no code change for the new area.
- The database has 2,586 events and all have the source `jsonld`. This adapter is the only event source that gave data.
- The adapter uses the full stealth browser to read static markup. A plain HTTP request may be sufficient. The code comment says Eventbrite and 10times returned no JSON-LD.

### 4.4 Idaho campgrounds (`app/sites/idaho.py`, 40 lines)

- The module is a stub. It loads the ReserveAmerica site, waits for a CAPTCHA solve and returns an empty list (lines 35-38).
- A `TODO` at line 35 says that the list parser is not written.
- The module refuses each location that is not in Idaho (lines 24-28). It has no use for Salt Lake City.

### 4.5 Generic fetch (`/fetch_extract` in `app/main.py`, lines 193-246)

- The endpoint loads any URL in the shared browser. It extracts fields with CSS, attribute, `og` or raw HTML rules.
- Two callers use it: the gallery backfill job and the on-tap gallery request in the backend. Both load full Redfin listing pages.
- A third caller is the scraper registry in the backend. The `scrapers` table is empty, so this caller has no jobs.

## 5. Anti-bot methods in the code

| Method | Location | Effect |
|---|---|---|
| Patchright (patched Playwright) Chromium | `requirements.txt` line 4, `browser.py` line 22 | Removes common automation signals |
| Headful browser on Xvfb | `browser.py` line 79, `entrypoint.sh` line 14 | Prevents headless-mode signals. Also lets noVNC show the browser |
| `--disable-blink-features=AutomationControlled` | `browser.py` line 85 | Hides `navigator.webdriver`. Patchright already does this |
| Persistent browser profile | `browser.py` lines 77-78 | Keeps cookies and a solved challenge between jobs |
| In-page `fetch()` to internal endpoints | `redfin.py` lines 36-41 | Requests carry the real browser TLS data and cookies |
| Fixed user agent, locale and time zone | `browser.py` lines 26-27, 82-84 | Gives a stable identity |
| Delays | `config.py` lines 19-20, `redfin.py` lines 31, 90, 256, `events.py` line 135 | Slows the request rate |
| One job at a time | `browser.py` line 65, lines 105-116 | Prevents parallel requests from the scraper |
| Request limit for each region | `redfin.py` line 30 (`MAX_FETCHES = 24`) | Limits the CSV requests |
| Block detection by text | `redfin.py` lines 116-117, 250-253, 369 | Finds "request blocked", "access denied", `/cdn-cgi/` |
| Human CAPTCHA solve | `relay.py`, `zillow.py` lines 112-121 | A person passes the challenge in the same browser session |
| Three-result enrichment (`photos`, `no_og`, `blocked`) | `redfin.py` lines 97-99 | A block is not stored as "no data" |

The lane cooldown and the block backoff are in the backend scheduler. They are not in the scraper.

## 6. CAPTCHA relay

Parts:

- Xvfb gives a virtual screen of 900 x 1200 pixels (`entrypoint.sh` line 14).
- x11vnc serves the screen on port 5900 with `-nopw` (line 16). The VNC server has no password.
- websockify serves noVNC on port 6080 on all container interfaces (line 17).
- `relay.py` holds one global state: `pending`, `site`, `message`, `since`.

Sequence:

1. A site module finds a challenge and calls `relay.wait_until_solved()` (`relay.py` line 58).
2. The relay sends a notification to the backend (`POST /notify`) and to ntfy. The notification contains the noVNC URL (lines 38-56).
3. The person opens the URL on a phone and solves the challenge in the live browser.
4. The relay examines the page every 3 seconds. This step reads the local page and sends no network request (lines 64-72).
5. The wait stops after `SCRAPER_CAPTCHA_WAIT` seconds. The default is 300. The compose file sets 900.

Access routes to noVNC (from the compose file and the Caddyfile, outside this part):

- `app.scoutguide.net/captcha-<token>/...` through the public Cloudflare Tunnel. The backend proxies this path and exempts it from login.
- `captcha.scoutguide.net:8443` and `captcha.iamjason.net:8443` through Caddy. These two hosts have no token. The compose file publishes port 8443 on all host interfaces.

Problems:

- A person who has the noVNC URL gets full keyboard and mouse control of a Chromium that runs with `--no-sandbox`. That browser can open internal Docker addresses and local files.
- The default token value is in the repository in three places (`scout/docker-compose.yml` lines 52 and 93, `scout/caddy/Caddyfile` line 16). `scout/PROGRESS.md` says that the GitHub repository is private.
- The noVNC URL, which is the credential, goes into each notification. The ntfy service has no access configuration in the compose file. The compose file publishes its port 8080.
- While the relay waits, it holds the only browser lock. Each other job waits for up to 900 seconds.
- The backend callers stop after 360 or 420 seconds. The scraper continues to wait. A second attempt from the backend can then start a second challenge.
- Only Zillow and Idaho use the relay. Redfin, the primary source, never uses it.

## 7. Outbound requests

All site requests in this table leave from the home IP address. The code has no proxy setting.

### 7.1 External requests

| # | Target | Type | Code | Trigger | Home IP | Volume (estimate) |
|---|---|---|---|---|---|---|
| 1 | `https://www.redfin.com/` | Full page load | `redfin.py` lines 140, 335, 406. `main.py` lines 132, 151 | Each listing pull. Each enrichment job when the page is not on Redfin | Yes | 10 to 60 loads each day |
| 2 | `www.redfin.com/stingray/do/location-autocomplete` | In-page fetch | `redfin.py` lines 65-67 | One for each listing pull | Yes | 10 each day |
| 3 | `www.redfin.com/stingray/api/gis-csv` | In-page fetch | `redfin.py` lines 355-371 | 1 to 24 for each listing pull | Yes | 70 to 150 each day. Maximum 240 |
| 4 | `www.redfin.com/<listing path>` (HTML, photo pass) | In-page fetch | `redfin.py` lines 104-131 | 30 for each `photo_enrich` job, every 5 minutes during a backlog | Yes | Up to 8,640 each day |
| 5 | `www.redfin.com/<listing path>` (HTML, facts pass) | In-page fetch | `redfin.py` line 267 | 15 for each `detail_enrich` job, every 5 minutes during a backlog | Yes | Up to 4,320 each day |
| 6 | `www.redfin.com/stingray/api/home/details/belowTheFold` and `/aboveTheFold` | In-page fetch | `redfin.py` lines 283, 287 | 2 for each listing in the facts pass | Yes | Up to 8,640 each day |
| 7 | `www.redfin.com/<listing path>` (gallery) | Full page load through `/fetch_extract` | `main.py` line 234 | 8 loads every 30 minutes. Also one load when a user opens a gallery | Yes | 384 loads each day, plus user actions |
| 8 | `www.redfin.com/stingray/api/gis` | In-page fetch | `redfin.py` lines 339-342 | Debug endpoint only | Yes | 0 in normal operation |
| 9 | `https://www.zillow.com/homes/for_sale/<slug>_rb/` | Full page load | `zillow.py` lines 110-111, 119 | Manual request only | Yes | Fewer than 10 each day |
| 10 | `https://allevents.in/<city>/all` | Full page load | `events.py` lines 32, 125 | Daily for each location | Yes | 10 each day |
| 11 | `https://www.bandsintown.com/c/<city>-<state>` | Full page load | `events.py` lines 33, 125 | Daily for each location | Yes | 10 each day |
| 12 | `https://www.idahostateparks.reserveamerica.com/` | Full page load | `idaho.py` line 30 | Only after a human approval | Yes | About 0 |
| 13 | Any URL from the caller | Full page load | `main.py` line 234 (`/fetch_extract`), `events.py` line 120 (`urls`), `main.py` line 76 (`/debug/redfin_fetch`) | Registry scrapers, AI-supplied URLs, debug | Yes | About 0 now. The `scrapers` table is empty |
| 14 | Third-party hosts that each loaded page calls (advertising, analytics, photo CDN) | Sub-requests of a page load | Result of rows 1, 7, 9, 10, 11 | Each full page load | Yes | 100 to 300 sub-requests for each page load |
| 15 | `mcr.microsoft.com`, Ubuntu apt mirrors, PyPI, the Patchright browser download host | Image build | `Dockerfile` lines 4, 7, 15, 16 | Each image build | Yes | Low. Only at build time |

### 7.2 Internal requests (these do not leave the host)

| Target | Code | Purpose |
|---|---|---|
| `http://backend:8000/realestate/ingest` | `main.py` lines 91-97 | Send scraped listings to the backend |
| `http://backend:8000/notify` | `relay.py` lines 41-45 | CAPTCHA notification |
| `http://ntfy:80/<topic>` | `relay.py` lines 50-54 | CAPTCHA notification |

### 7.3 Method for the volume estimate

Inputs from the code:

- The scheduler has 10 locations. Each location gets one Redfin pull and one event pull each day.
- `photo_enrich` takes 30 listings, then queues the next batch 300 seconds later.
- `detail_enrich` takes 15 listings, then queues the next batch 300 seconds later. Each listing needs 3 requests.
- `gallery_enrich` takes 8 listings every 1,800 seconds. Each listing is one full page load.

Results (all estimates):

- Photo pass: 30 x 12 x 24 = 8,640 requests each day.
- Facts pass: 45 x 12 x 24 = 12,960 requests each day.
- Listing pulls: 10 x (1 + 7 to 15) = 80 to 160 requests each day.
- Total during a backlog: about 22,000 direct requests each day to `www.redfin.com`.
- Burst shape: about 1 to 1.5 requests each second for about 30 seconds, two times every 5 minutes, all day and all night.
- Backlog time for 13,031 Redfin listings: photos about 1.5 days, facts about 3 days, galleries about 34 days.
- After the backlog, the volume depends on the number of new listings. Estimate: 1,000 to 2,500 requests each day, plus 384 page loads.

## 8. Behavior that can cause a site to flag the IP address

The list starts with the items that have the largest effect (estimate).

1. **Volume.** About 22,000 requests each day from one home IP address to one site is far more than a person makes.
2. **No day and night pattern.** The scheduler comment says that scraping runs all night. The bursts come at an almost constant interval.
3. **Requests continue during a block.** The commit `06f8ae4` message records 29,000 failed scrapes in 3 weeks. The fix has the date 2026-10-28. The owner stopped the containers 6 days later.
4. **No delay after a block in the facts pass.** In `listing_details`, a blocked listing skips the delay (`redfin.py` lines 268-273, 294). The loop then requests each remaining listing with no pause.
5. **A full batch continues after the first block.** `og_photos` and `listing_details` do not stop when the first block shows.
6. **Listing pages fetched as data.** The code gets HTML documents with in-page `fetch()`. These requests are not page navigations. `_fetch_in_page` also sends an `accept: application/json` header for an HTML page (`redfin.py` lines 39-40, 267).
7. **The "Download All" endpoint used as an API.** A person uses `gis-csv` one time. The code calls it up to 24 times in about 30 seconds with price bands (`redfin.py` lines 381-399).
8. **Fixed delays.** The band delay is 0.9 seconds and the facts delay is 0.8 seconds. Neither has a random part (`redfin.py` lines 31, 256).
9. **User agent does not agree with the browser.** The user agent says Chrome 124 (`browser.py` lines 26-27). Playwright 1.49 supplies Chromium 131 (from memory of the release notes. Verify in the image). Client hints and JavaScript features may show the difference.
10. **Old browser.** The image uses a browser from late 2024. Estimate: it is 20 or more major versions behind the current Chrome.
11. **Configuration against the Patchright guidance.** From memory of the Patchright README, it recommends the Chrome channel, no custom user agent and no fixed viewport. The code sets `channel="chromium"`, a custom user agent and a fixed viewport (`browser.py` lines 80-82). Verify against the current README.
12. **Server signals.** The browser reports Linux. Xvfb has no GPU, so graphics use software rendering. The screen is 900 x 1200 in portrait. These values are rare for a home user.
13. **One identity for all traffic.** One cookie profile carries each request. After a site flags the profile, each later request has the flag.
14. **A page stays open on the site.** Jobs come every 5 minutes. The idle close needs 10 minutes (`browser.py` line 35). The page and its scripts stay active between jobs for hours.
15. **Automatic second attempt.** The backend repeats a failed scraper call after 8 seconds when the error text does not contain a block word. A page timeout is one such error. The Redfin pull then runs two times.
16. **Default photo pass on manual pulls.** `with_photos` defaults to `True` (`main.py` line 30). A manual pull adds 25 listing page requests immediately after the CSV burst.
17. **Cooldown kept in memory only.** The lane cooldown is a Python dictionary in the backend. A backend restart clears it. The next job then goes to the site during the block.
18. **Zillow challenges.** Each Zillow run from this browser probably shows a PerimeterX challenge. Repeated challenges from one IP address can lower its reputation with that vendor.
19. **Debug endpoints.** Five `/debug/redfin*` endpoints send live requests to Redfin (`main.py` lines 43-88). They have no authentication and no rate limit.

Hypotheses about the effect on other sites (not proven by the code):

- The Redfin adapter says that Redfin uses the CloudFront WAF (`redfin.py` lines 6-7, 71). Amazon operates CloudFront and supplies IP reputation lists for its WAF. A link to the Amazon restrictions is possible. This analysis cannot prove it.
- Bot-detection vendors and advertising networks see the automated browser on many sites through third-party scripts (row 14). They can share an IP reputation between their customers.
- The home server also runs other automated clients (NZBGet, Sonarr, Radarr). These can be a different cause.

## 9. Defects, dead code and security problems

Severity: critical, high, medium, low.

### 9.1 Security

| Severity | File and line | Problem |
|---|---|---|
| high | `scout/scraper/entrypoint.sh` 16-17 | The VNC server has no password. noVNC listens on all container interfaces. Each route to port 6080 gives full control of the browser |
| high | `scout/docker-compose.yml` 52, 93. `scout/caddy/Caddyfile` 16 | The default CAPTCHA path token is in the repository. The backend exempts this path from login. Rotate the token before the tunnel starts again |
| high | `scout/scraper/app/main.py` 226-246 | `/fetch_extract` loads any URL with no check of scheme or host. With `kind: "html"` it returns the page content (lines 214-219). A caller can read internal services. A caller may also read local files, for example the process environment that holds `SCRAPER_BACKEND_TOKEN` |
| high | `scout/scraper/app/main.py` 33-246 | No endpoint has authentication. Each container on the Docker network can start scrapes. n8n is on that network |
| medium | `scout/scraper/app/browser.py` 85. `scout/scraper/Dockerfile` (no `USER` line) | Chromium runs as root with `--no-sandbox`. It loads pages from the open web and URLs from callers |
| medium | `scout/scraper/Dockerfile` 4, 16. `scout/scraper/requirements.txt` 4 | The browser and the base image are from late 2024. They have no security updates for about 2 years |
| medium | `scout/scraper/app/relay.py` 42-45, 51-54 | Each notification contains the noVNC URL, which is the credential. The ntfy service has no access configuration in the compose file |
| medium | `scout/scraper/app/main.py` 69-88 | `/debug/redfin_fetch` sends a request with cookies to any URL from the page context |
| low | `scout/scraper/app/config.py` 16-17 | The default noVNC URL contains a private Tailscale host name and uses plain HTTP |
| low | `scout/scraper/app/sites/events.py` 120-125 | The `urls` parameter lets a caller send the browser to any URL |
| low | `scout/scraper/app/main.py` 115, 173, 186, 236 | Error replies contain the raw exception text |

### 9.2 Defects

| Severity | File and line | Problem |
|---|---|---|
| high | `scout/scraper/app/sites/redfin.py` 268-273, 294 | A blocked listing skips the delay. The loop continues at full speed through the batch during a block |
| high | `scout/scraper/app/sites/redfin.py` 104-131, 264-295 | Neither enrichment loop stops after the first block |
| medium | `scout/scraper/app/sites/redfin.py` 381-393 | When the pull reaches the 24-request limit, `band()` returns with no rows for the skipped bands. The parent band already discarded its rows. The pull loses listings and gives no signal |
| medium | `scout/scraper/app/sites/redfin.py` 282-291 | A failed detail request becomes an empty dictionary. If the photo exists, the backend stores the listing as done. The facts are never fetched again |
| medium | `scout/scraper/app/browser.py` 26-27, 80-82 | The user agent says Chrome 124 and does not agree with the supplied browser |
| medium | `scout/scraper/app/browser.py` 90, 96-97, 75 | After a browser crash, `_forget()` does not stop the Playwright driver. `start()` then starts a second driver. Each crash leaks one process |
| medium | `scout/scraper/app/browser.py` 78 | The profile is in `/tmp/scout-profile`. The compose file has no volume for it. A container rebuild removes the cookies. The docstring says that the profile is persistent |
| medium | `scout/scraper/app/config.py` 21. `scout/scraper/app/sites/zillow.py` 113 | The CAPTCHA wait (900 seconds in compose) is longer than the backend timeouts (360 and 420 seconds). The wait also holds the browser lock |
| medium | `scout/scraper/app/main.py` 185-186 | Each failure becomes HTTP 502 with free text. The backend finds a block only by words in that text. A page timeout during a block does not match |
| medium | `scout/scraper/app/main.py` 188 | A failed ingest loses the scraped rows after the site requests are complete. The backend then repeats the full pull |
| medium | `scout/scraper/app/main.py` 30 | `with_photos` defaults to `True`. A manual pull starts a 25-page photo burst |
| low | `scout/scraper/app/sites/redfin.py` 65-66, 141-142 | The location text goes into the URL with no encoding |
| low | `scout/scraper/app/sites/redfin.py` 72-74 | Each reply that is not JSON gets the message "rate-limiting", also when the cause is different |
| low | `scout/scraper/app/sites/redfin.py` 76-81 | When no exact match exists, the code takes the first autocomplete row. It can select the wrong region with no warning |
| low | `scout/scraper/app/sites/redfin.py` 36-41 | `_fetch_in_page` ignores the HTTP status |
| low | `scout/scraper/app/sites/redfin.py` 243 | `assessment` uses `taxableLandValue`. This value may be the land value only and not the full assessment |
| low | `scout/scraper/app/sites/redfin.py` 417, 434 | A row with no URL gets the id `redfin:`. Such rows collide |
| low | `scout/scraper/app/sites/redfin.py` 291-293 | A listing with no data is in `details` and in `no_data` at the same time |
| low | `scout/scraper/app/sites/zillow.py` 96 | `baths` loses its fraction |
| low | `scout/scraper/app/sites/zillow.py` 25 | The condition mixes `or` and `and` with no brackets. It works, but it is easy to read incorrectly |
| low | `scout/scraper/app/sites/events.py` 37-48 | `_walk` does not look inside `itemListElement`, `item` or `subEvent`. It can miss events in list markup |
| low | `scout/scraper/app/sites/events.py` 45 | The type check is a substring match. It also accepts `EventVenue`, which is a place |
| low | `scout/scraper/app/sites/events.py` 106, 112 | A `name` or `description` that is not text raises an error. The page then loses all its events |
| low | `scout/scraper/app/sites/idaho.py` 19 | The word "captcha" in the page HTML counts as a challenge. A page with a hidden reCAPTCHA script starts a human wait for no reason |
| low | `scout/scraper/app/main.py` 126, 146 | A listing with no `id` key raises `KeyError` and gives HTTP 500 |
| low | `scout/scraper/app/main.py` (no lifespan handler) | Shutdown does not stop the browser or the janitor task |
| low | `scout/scraper/app/browser.py` 40-57 | `chromium_mb()` reads `/proc` in the event loop after each job. It counts each process whose command line contains "chrom" |
| low | `scout/scraper/app/browser.py` 84 | The code sets the time zone to `America/Boise` with no setting to change it |
| low | `scout/scraper/entrypoint.sh` 14-17 | Xvfb, x11vnc and websockify run with no supervisor. If one stops, the container continues with a broken display. The 1-second sleep is a race |
| low | `scout/scraper/entrypoint.sh` 19 | uvicorn is process 1. The compose file sets no init process. Orphan Chromium processes may stay as zombies |
| low | `scout/scraper/Dockerfile` 4, 16 | The base image already contains three browsers. The build adds a fourth. The image is larger than necessary |
| low | `scout/scraper/Dockerfile` | The image has no `HEALTHCHECK` |

### 9.3 Dead code and stale text

| File and line | Item |
|---|---|
| `scout/scraper/app/sites/redfin.py` 49-54 | `is_blocked()` has no caller |
| `scout/scraper/app/sites/redfin.py` 138-167, 177-202, 298-352 | Debug functions: `debug_autocomplete`, `debug_photo`, `_fetch_detail_apis`, `debug_detail`, `_hoa_probe`, `debug_gis` |
| `scout/scraper/app/main.py` 43-88 | Five `/debug/redfin*` endpoints |
| `scout/scraper/app/main.py` 29. `redfin.py` 405. `zillow.py` 107 | `max_pages` has no effect in the two site modules |
| `scout/scraper/app/sites/zillow.py` 107 | `with_photos` has no effect |
| `scout/scraper/app/sites/redfin.py` 381 | The `depth` parameter has no use |
| `scout/scraper/app/sites/redfin.py` 438 | `agent` is always `None` |
| `scout/scraper/app/sites/redfin.py` 1-14 | The docstring describes a `gis` JSON photo step that `scrape()` does not do |
| `scout/scraper/app/sites/events.py` 70, 117-119 | `area`, `lat`, `lng` and `radius_mi` have no use |
| `scout/scraper/app/sites/idaho.py` 1-40 | The module always returns an empty list |
| `scout/scraper/app/browser.py` 85 | The `AutomationControlled` flag repeats a Patchright function |
| `scout/scraper/app/relay.py` 48-56 | The code comment calls the ntfy path optional: "if you ever subscribe" |
| `scout/scraper/entrypoint.sh` 4 | The comment gives a direct port 6080 URL. The compose file does not publish that port |

The scraper has no automated tests.

## 10. What a paid API or a proxy can replace

| Current part | A paid API can replace it | A proxy can replace it | Note |
|---|---|---|---|
| Redfin region pull (`gis-csv`, price bands) | Yes | Only the exit IP address | A listing API gives search by area with a key. No browser is necessary |
| Redfin photo pass (`og_photos`) | Yes, if the API returns photo URLs | Only the exit IP address | This pass is 39 percent of the estimated volume |
| Redfin facts pass (`listing_details`) | Yes, if the API returns year built, lot, HOA, tax and days on market | Only the exit IP address | This pass is 59 percent of the estimated volume |
| Redfin gallery pass (`/fetch_extract` on listing pages) | Yes, if the API returns all photos | Only the exit IP address | Full page loads use the most data on a proxy |
| Zillow adapter | Yes | Only the exit IP address | A proxy does not remove the PerimeterX challenge |
| CAPTCHA relay, Xvfb, x11vnc, noVNC | Yes. It is not necessary with an API | No | A proxy does not remove challenges. The browser identity stays the same |
| Events (`allevents.in`, `bandsintown.com`) | Partly. An event API can be the primary source | Yes | Keep the JSON-LD parser for pages that an AI client supplies |
| Idaho campgrounds | Not applicable | Not applicable | Drop |
| Stealth browser (Patchright, persistent profile) | Yes, for all listing data | No | Keep a plain headless browser only if a permitted source needs JavaScript |
| Restaurants, coffee, wineries, breweries, shopping, entertainment | New work | New work | No code exists. Candidate sources: OpenStreetMap Overpass (the backend already has a client) or a paid places API |

Notes on a proxy:

- The code has one place for a proxy. `launch_persistent_context()` accepts a `proxy` option (`browser.py` lines 77-87). All browser traffic then goes through the proxy.
- A proxy changes only the exit IP address. The defects in section 8 (volume, pattern, browser identity) stay.
- Cost flag (estimate): the current request design sends about 3 to 4 GB each day through the browser during a backlog. Home-type proxies bill by the gigabyte. This design costs more than the 50 USD monthly budget. The research part must verify the price.
- The time zone and the locale of the browser must agree with the proxy exit location.
- The terms of use of Redfin and Zillow prohibit automated access (verify the current text). A proxy does not change that. Personal use does not change that.

Notes on a paid API:

- An API call with a key is normal traffic. It can leave from the home IP address with no reputation risk.
- The research part must select the provider and verify the coverage of Salt Lake City and the price.
- The provider must give stable listing ids, status, price, coordinates, photos and the facts in section 12.

## 11. Verdicts against the target scope

| Component | Verdict | Reason |
|---|---|---|
| Redfin adapter | drop | It is the primary cause of the IP risk. It breaks the site terms. A paid API replaces all its data |
| Zillow adapter | drop | It gave 101 rows. It needs a human for each run. It reads one page only |
| Idaho adapter | drop | It is a stub. It has no use for Salt Lake City |
| CAPTCHA relay and VNC stack | drop | It has the largest security exposure. No target data source needs it |
| Events adapter | refactor | The parser is good. Run it on plain HTTP text. Correct the `_walk` and type-check defects. Add an event API as the primary source |
| Generic fetch | rewrite | The AI "add data" scope can use a "read this URL" tool. It needs authentication, a scheme check and a block on private addresses |
| Browser session | refactor | Keep the recycle logic only if a headless browser stays. Remove the custom user agent. Add the proxy option. Correct the driver leak |
| Control API | rewrite | The target is a worker that owns the queue and writes to the database. It needs no public HTTP endpoints |
| Configuration | rewrite | Use typed settings. Add settings for each source key, each request budget and the exit policy |
| Container image | rewrite | Use a small Python image. Remove Xvfb, x11vnc and noVNC. Run as a user that is not root. Add an init process and a health check |
| Dependencies | refactor | Remove Patchright if no stealth browser stays. Update the other packages |

Recommended shape of the new scraping container:

1. One worker process. It owns the schedule and the job queue.
2. It writes to PostgreSQL directly. This agrees with scope item 2.
3. Each source is one adapter with one interface: fetch records for an area.
4. Each adapter declares its exit path: direct API with a key, or proxy only. Browser automation from the home IP address is off by default.
5. Each source has a request budget and a circuit breaker. The state is in the database, so a restart does not clear it.
6. The container has no inbound port except a health check.

## 12. Code and ideas that the rebuild can use again

Code:

- `extract_events`, `_walk` and `_addr` in `scout/scraper/app/sites/events.py` (lines 37-114). A pure JSON-LD event parser.
- `aggregator_urls` and `_slug` in `events.py` (lines 18-34). They already work for "Salt Lake City, UT".
- `_parse_facts`, `_extract_hoa` and `_fmt_lot` in `scout/scraper/app/sites/redfin.py` (lines 205-247). Use the fact names as the target field list: `year_built`, `lot_sqft`, `lot_size`, `property_type`, `stories`, `price_per_sqft`, `hoa`, `tax_amount`, `tax_year`, `assessment`, days on market.
- The normalized listing record in `redfin.py` (lines 433-439) and `zillow.py` (lines 89-103). The id format is `<source>:<native id>`.
- `_walk_listings` in `scout/scraper/app/sites/zillow.py` (lines 51-68). It finds records by shape and not by a fixed path.
- The browser recycle logic and `chromium_mb()` in `scout/scraper/app/browser.py` (lines 40-57, 105-135). Use them only if a browser stays.
- The field rule format of `/fetch_extract` in `scout/scraper/app/main.py` (lines 194-223): `key`, `selector`, `kind`, `attr`.
- `Cfg.auth_headers()` in `scout/scraper/app/config.py` (lines 10-11). A service token for internal calls.

Ideas:

- Three results for each enrichment: data, no data, blocked. A temporary failure never becomes "no data".
- Split a query into bands to pass a result limit. Many paid APIs also have a result limit for each query.
- Separate the core listing pull from the enrichment. A failed enrichment does not break the pull.
- One job at a time for each site, with a hard request limit for each job.
- A block stops all jobs for that site, not only one job. The backend added this on 2026-10-28.
- Health data that shows browser memory, job count and recycle count.
- A caller can supply URLs for event extraction. This fits the AI "add data" scope.

## 13. Risks for the rebuild

1. **IP reputation.** If the old scraper container starts again with no change, the same request pattern starts again. The saved profile may already have a flag.
2. **Listing identity.** The 13,132 listings and 626,060 snapshots use Redfin ids. A new provider uses different ids. The history does not join with new data unless the rebuild matches by address or coordinates.
3. **Area change.** All current rows are in Idaho. Salt Lake City needs a full first load. With the old design, that load repeats the backlog volume in section 7.3.
4. **Provider limits.** The current design pulls each full region daily and stores a snapshot for each listing. A paid API with a monthly request limit may not permit this. The rebuild needs an incremental sync.
5. **Budget.** A proxy with the current request design costs more than 50 USD each month (estimate). A paid listing API may use most of the budget alone.
6. **Terms of use.** A rebuild that keeps the Redfin or Zillow scraping keeps the terms problem. A proxy hides the address but does not make the access permitted.
7. **Photos.** The scraper stores photo URLs that point to the Redfin CDN. The UI loads them from that CDN. These links can stop working. A new provider can have different photo rules.
8. **Fields that depend on Redfin.** `scout/PROGRESS.md` says that the invest score uses `days_on_redfin` and `assessment`. A new provider must supply equivalents.
9. **Missing data types.** Places data (restaurants, coffee, wineries, breweries, shopping, entertainment) is new work. It is not a port of old code.
10. **Coupling.** The scheduler, the queue, the block logic and the event insert are in the backend. The three-container target must move them to the worker or keep an internal API.
11. **Text-based block signals.** The backend finds a block by words in an error string. A rebuild that changes a message breaks the block logic. Use typed error codes.
12. **No tests and no fixtures.** The parsers have no sample files. A safe refactor needs samples. A new sample needs a request to the live site.
13. **Security carry-forward.** The path token stays in the git history. The rebuild must not reuse it. The open control API and the open VNC must not move to the new design.
14. **Old runtime.** The browser, the base image and Patchright are about 2 years old. Reused browser code needs an upgrade and a new test.
15. **Host resources.** The scraper has a 3 GB memory limit and 1 GB of shared memory. The host has 15 GB for all services. A worker with no browser removes this load.

## 14. Open questions

1. Which paid listing provider covers Salt Lake City for the budget? The research part must answer this.
2. Does the owner want to keep the Idaho listing history, or archive it?
3. After a paid API is in use, does any site still need a browser? If yes, do its terms permit automated access?
4. Is the home IP address dynamic? Can the internet provider assign a new address?
5. What caused the restrictions on Amazon and other sites? The code cannot prove the cause.
6. Are photos necessary in the database, or are provider photo links sufficient?
7. Does the owner want the AI clients to submit any URL for extraction? This decides the scope of the generic fetch tool.
