# Fallback route: the Redfin collector with a VPN or a proxy as the exit path

- Date: 2026-11-14
- Scope: research only. This report changes no code and no container.
- Status of this route: fallback only. RealtyAPI is the selected listing source.
- Method: I read the repository code and the earlier reports. I read vendor pages, documentation and public scraper repositories.
- Network rule: I sent no request to redfin.com, zillow.com, realtor.com or homes.com. I did not read the `realtyapi` key file. I did not call RealtyAPI.
- First run: the file `docs/rebuild/research/realtyapi-test.md` did not exist. Second run (same day): the file exists. This report now uses its results. Section 18 lists each change of the second run.
- Each estimate has the label "Estimate". Each source is in section 17.

## 1. Summary

1. A VPN is not adequate as the only exit path. See section 12.
2. Redfin's support page says that Redfin is not compatible with VPNs. I read this through a search summary only.
3. VPN exit addresses are at hosting providers. AWS WAF has a managed list that blocks VPN and hosting provider addresses. Redfin uses CloudFront.
4. The best evidence for a working exit is the unblocker API. A benchmark of 2026-11-13 shows 93% to 99% for six of nine unblocker APIs at Redfin.
5. The same benchmark shows 10% to 79% for rotating residential proxies at Redfin. The median is 33%.
6. The collector probably needs no Chromium browser. Public projects from 2026 get the Redfin search endpoints with a plain HTTP client. This is not tested here.
7. The Redfin CSV has 27 columns. The current code keeps 12. The other columns replace most of the "facts" pass.
8. One listing page holds all photo URLs and the detail data. The current code uses 3 requests and one full page load for the same data.
9. Estimate: a new collector needs 3,000 to 6,000 requests each month for the new areas. The current design permitted 35,000 or more each day.
10. Recommendation: do not build the fallback now. Build only the shared safety parts in the rebuild. Start the build when a trigger in section 14 occurs.
11. Recommended exit for the fallback: an unblocker API with a collector that has no browser. Second choice: a static ISP proxy.
12. Estimate of the work: 5.5 to 7.5 work days for one developer. Estimate of the cost: 0 to 13 USD each month.
13. The RealtyAPI test of 2026-11-14 passed. RealtyAPI gives photos and coordinates for 99.8% or more of the properties. No trigger of section 14 is active.
14. The RealtyAPI Redfin endpoints return Redfin ids and the Redfin detail structure. A later Redfin adapter can use the same ids and the same parser.

## 2. Limits of this research

- I tested nothing against the four listing sites. All statements about blocks come from documents, code and reports.
- I did not find a 2025 or 2026 user report that names one of the six VPN services and one of the four sites.
- The benchmark source (ScrapeOps) sells proxy services. Treat its numbers as vendor data.
- The public scraper reports show one moment in time. Redfin can change its rules on any day.
- The Redfin terms of use prohibit automated access (see `egress.md`, section 3). A VPN or a proxy does not change the terms. The owner must accept this before a build.

## 3. Q1: Redfin endpoints in the current code

### 3.1 Endpoints that the code uses

All paths are on `https://www.redfin.com`. The code calls them with `fetch()` from inside a loaded Redfin page (`scout/scraper/app/sites/redfin.py`, lines 36 to 41).

| Purpose | Endpoint | Code location | Note |
|---|---|---|---|
| Session start | `/` (full page load) | `redfin.py` line 406 | Gets cookies before each pull. |
| Search: region lookup | `/stingray/do/location-autocomplete?location=...&v=2&al=1` | lines 64 to 86 | Gives the region id, the region type and the market. |
| Search: listing rows | `/stingray/api/gis-csv?al=1&region_id=...&region_type=...&num_homes=350&status=9&uipt=1,2,3,4,5,6&v=8&market=...` | lines 355 to 371 | Maximum 350 rows. The code adds `min_price` and `max_price` to divide the result. |
| Search: JSON | `/stingray/api/gis` | lines 333 to 352 | Debug function only. `scrape()` does not call it. |
| Detail: page HTML | `/<state>/<city>/<address>/home/<id>` | line 267 | Gives `propertyId`, `listingId` and one `og:image` tag. |
| Detail: facts | `/stingray/api/home/details/belowTheFold?propertyId=...&accessLevel=1&listingId=...` | line 283 | Public records, tax, amenities. |
| Detail: facts | `/stingray/api/home/details/aboveTheFold?...` | line 287 | Address section, days on market. |
| Photo: one photo | Listing page HTML, `og:image` tag | lines 89 to 135 | 30 listings for each job. |
| Photo: gallery | Full page load of the listing page through `/fetch_extract` | `scout/scraper/app/main.py` lines 226 to 246 | 8 page loads every 30 minutes. |
| Photo files | The Redfin photo CDN | Not in the scraper | The UI loads `thumbnail_url` directly (see `egress.md`, section 6). |

### 3.2 Endpoints in public scraper projects

| Project | Date | Endpoints | Client |
|---|---|---|---|
| `reteps/redfin` | Old. Issue 18 is from 2023-11-08. | `do/location-autocomplete`, `api/home/details/initialInfo`, `aboveTheFold`, `belowTheFold`, `mainHouseInfoPanelInfo`, `avm` and about 25 more | Python `requests`, one `user-agent` header |
| `prestomation/pyredfin` (fork) | Last commit 2026-03-21 | Same as `reteps/redfin` | Python `requests`, Chrome 120 user agent, sleep on HTTP 429 |
| `scrapfly/scrapfly-scrapers` | File changed 2026-11-04 | `api/gis`, listing page HTML, rental floor plans, two sitemap feeds | Scrapfly API with `unblocker: True` |
| `AgentComputerAI/torch` (Redfin playbook) | File changed 2026-04-10 | `api/gis-csv` | Plain `fetch()` with a desktop user agent |
| `mvanhorn/printing-press-library` (Redfin report) | 2026-05-04 | `api/gis`, `api/gis-csv`, `do/gis-search`, `initialInfo`, `aboveTheFold`, `belowTheFold`, `location-autocomplete`, `newest_listings.xml` | Go HTTP client with a Chrome TLS fingerprint |

Useful facts from these projects:

- The CSV has 27 columns. They include `YEAR BUILT`, `LOT SIZE`, `DAYS ON MARKET`, `$/SQUARE FEET`, `HOA/MONTH`, `NEXT OPEN HOUSE START TIME`, `NEXT OPEN HOUSE END TIME`, `MLS#`, `SOURCE` and `PROPERTY TYPE`. Two public projects confirm the column names.
- The current code keeps 12 columns (`redfin.py`, lines 414 to 439). It then gets year built, lot size, HOA and days on market again with 3 requests for each listing.
- The listing page HTML contains the data of `aboveTheFold`, `mainHouseInfoPanelInfo` and `belowTheFold`. The marker is `root.__reactServerState.InitialContext`. Source: the Scrapfly scraper.
- The photo list is `aboveTheFold.mediaBrowserInfo.photos[]`. Each item has `photoUrls.fullScreenPhotoUrl`. Sources: the Scrapfly scraper and `chrischall/redfin-mcp`.
- Result: one request for each listing can give all photos and all facts. I did not test this.
- I did not find a public source that builds photo URLs from the `gis` search result alone.

Facts from the RealtyAPI test (`realtyapi-test.md`, sections 7 and 8). The test called RealtyAPI only:

- Photo files are on `ssl.cdn-redfin.com`. The large size has the form `/photo/<dataSourceId>/bigphoto/<3 digits>/<mlsId>_<n>_<version>.jpg`.
- One medium picture loaded in a browser with no login and no Redfin referrer. The URL has no signature and no time value.
- The RealtyAPI detail response has the Redfin sections `aboveTheFold`, `belowTheFold` and `mainHouseInfoPanelInfo`. The paths `publicRecordsInfo.basicInfo` and `publicRecordsInfo.taxInfo` are the same paths that `_parse_facts` reads (`redfin.py`, lines 224 to 247).
- The RealtyAPI search result has `propertyId`, `listingId`, `mlsId` and the Redfin URL path for each row.
- The field names of the RealtyAPI search result (`homeData`, `photoUrls.highRes`, `sashes`) are different from the `gis` fields in the public projects. Inference: RealtyAPI uses a different Redfin search endpoint. I did not find its path.

Hypothesis (not tested): the `gis` JSON result is sufficient to build the photo URLs.

- The debug function of the old code reads the fields `photos` and `photoFormat` from each `gis` home (`redfin.py`, lines 346 to 348). The `gis` result thus has photo fields.
- From memory: each `gis` home also has `dataSourceId`, `mlsId` and a photo range. Verify with one sample response.
- If the hypothesis is correct, the search endpoint gives rows and pictures. A listing page request is then necessary only for the description, the history and the tax data.
- The search endpoints have the best evidence for a plain client. This would remove the uncertain listing page from the daily work.

### 3.3 Which endpoints need a browser?

Protocol answer: none. Each endpoint is a plain HTTP GET request. The response is CSV, JSON or HTML. No endpoint needs JavaScript to make the data.

Practical answer: the firewall of Redfin decides. The evidence is mixed.

| Endpoint | Evidence that a plain client works | Evidence against |
|---|---|---|
| `gis-csv` | The torch playbook (2026-04) reports HTTP 200 with a plain `fetch()` and a desktop user agent. It says that datacenter addresses work. | None found. Not tested here. |
| `gis` (JSON) | The printing-press report (2026-05-04) reports HTTP 200 with a Chrome user agent. The Scrapfly guide uses `httpx` examples. | The Scrapfly reference scraper sets `unblocker: True`. Its comment says that Redfin needs the bypass feature. |
| `location-autocomplete` | The printing-press report expects that a Chrome TLS fingerprint passes. It did not prove this. | The same report: CloudFront returns 403 to a standard HTTP client. |
| `aboveTheFold`, `mainHouseInfoPanelInfo` | `pyredfin` calls them with `requests`. | The `pyredfin` README says they "may be blocked by CDN". |
| `belowTheFold`, `avm` | `pyredfin` marks `avm_details` as working. | `reteps/redfin` issue 18 (2023): a limit after about 30 requests. |
| Listing page HTML | Users of the Home Assistant integration (2025) got the page with `curl` and a Firefox user agent. | The torch playbook: HTTP 403 "Request blocked" for plain `curl`. The current code says the same (`redfin.py`, lines 4 to 7). |

Conclusion:

- The search endpoints (`gis-csv`, `gis`) probably need no browser.
- The region lookup needs a Chrome TLS fingerprint or a stored region id. The region id is in the Redfin URL of the area. Four areas need four ids. Store them in the configuration.
- The listing page is the uncertain part. It holds the photos. Section 11 tests it.
- A user agent that is not a browser gets HTTP 403. The old default `user-agent: redfin` caused the 403 errors in the Home Assistant integration (source: `pyredfin` README).

## 4. Q2: Request patterns that probably caused the flag

The earlier reports give the full lists (`scraper.md` section 8, `scheduler.md` section 10). This section gives the rate and the most important patterns.

### 4.1 The request rate that the code permitted

| Item | Value | Source |
|---|---|---|
| Gap between two jobs in the Redfin lane | 45 seconds | `scheduler.py`, `TICK` |
| Job time | Estimate: about 30 seconds | `scheduler.md` section 13.2 |
| Jobs each day in the Redfin lane | Calculated: about 1,150 | 86,400 / 75 |
| Photo job | 30 page fetches, 2 at the same time, 0.7 to 1.4 seconds pause | `redfin.py` lines 89 to 131 |
| Photo job rate | Estimate: about 1.3 requests each second for about 23 seconds | Calculated with 0.5 seconds latency |
| Facts job | 15 listings, 3 requests each with no pause between them, then 0.8 seconds pause | `redfin.py` lines 256 to 295 |
| Facts job rate | Estimate: 1.2 to 1.8 requests each second for 25 to 40 seconds | Calculated |
| Facts job during a block | No pause. Estimate: 5 to 20 requests each second for the remaining listings | `redfin.py` lines 268 to 273 |
| CSV pull | Maximum 24 requests, 0.9 seconds fixed pause | `redfin.py` lines 29 to 31 |
| Gallery job | 8 full page loads every 30 minutes | `scheduler.py` |
| Requests on demand from the UI | No limit. They do not use the lane. | `scheduler.md` defect D3 |
| Daily request budget | None | No such setting exists |

Results:

- Ceiling that the code permitted (calculated): 1,150 jobs x 30 to 45 requests = about 35,000 to 52,000 requests each day.
- That is an average of 0.4 to 0.6 requests each second, for 24 hours each day.
- Estimate of the real volume during a backlog: about 22,000 requests each day (`scraper.md` section 7.3).
- Recorded fact: 29,000 failed scrapes in 3 weeks against a block. That is about 1,380 each day (commit `06f8ae4`).

### 4.2 The patterns, in order of probable effect (estimate)

1. Volume. A person does not send 22,000 requests each day from one home address to one site.
2. No day and night pattern. The bursts came at an almost constant interval, all night.
3. Requests continued during a block. Before 2026-10-28 a blocked city tried again after 5 minutes.
4. The facts loop removed its pause after a block. The request rate increased at the worst time.
5. The photo chains multiplied. Each listing pull started one more chain (`scheduler.md` defect D4).
6. Listing pages came through `fetch()` and not through page navigation. One call sent `accept: application/json` for an HTML page.
7. The "Download All" endpoint got up to 24 calls in about 30 seconds. A person uses it one time.
8. Fixed pauses of 0.8 and 0.9 seconds.
9. The user agent said Chrome 124. The browser was Chromium 131 (see `egress.md`, section 2).
10. One cookie profile carried all traffic. A flag on the profile stayed for each later request.
11. The gallery job reported success on a block page. This reset the block counter (`scheduler.md` defects D1 and D2).
12. The block state was in memory. A backend restart deleted it.

Lesson for the fallback: the exit path does not correct these patterns. A proxy with the same patterns gets the same block on the new address. Section 13 lists the necessary code changes.

## 5. Q3: Do the four sites block VPN exit addresses?

I did not test this. I found no dated user report from 2025 or 2026 that names one of the six VPN services and one of the four sites. The table gives the evidence that I found.

| Site | Evidence | Rating | Confidence |
|---|---|---|---|
| Redfin | The Redfin support page "Website Troubleshooting" says that Redfin is not currently compatible with VPNs (read through a search summary in the first run and again in the second run. The network rule prohibits a direct read). Redfin is on CloudFront. AWS WAF has a managed list that blocks VPN, proxy, Tor and hosting provider addresses. I did not find that Redfin enables this list. Counter-evidence: the torch playbook (2026-04) says that `gis-csv` works from datacenter addresses. | Probable for HTML pages. Not clear for the `stingray` search endpoints. | Medium to low |
| Zillow | Zillow uses PerimeterX (HUMAN). Vendor pages say that datacenter addresses get a block or a challenge. One vendor page (2026) says that Zillow's address data covers almost all commercial VPN services. That page is marketing text. The benchmark shows 72% to 99% for residential proxies. The address type has a large effect. | Probable | Medium |
| Realtor.com | HomeHarvest issue 149 (2025-12 to 2026-05): HTTP 403 from the Realtor.com API "with or without a proxy", also from home connections. The maintainer named AWS WAF rules as the cause. No report names a VPN. | Probable. The block uses more than the address type. | Low to medium |
| Homes.com | Homes.com is on Akamai. I found no report that names Homes.com and a VPN. General reports show Akamai "Access Denied" pages for flagged addresses. | Probable | Low |

General facts:

- A University of California study found that 1.59% of the top 10,000 domains blocked NordVPN exits and 0.42% blocked Surfshark exits (search summary). Most sites do not block VPNs. Sites with bot protection are the exception.
- Mullvad publishes the address of each relay in a public API. A site can block the full list with no effort.
- The Mullvad relays in the United States are at hosting providers: DataPacket, M247, Tzulo, xtom, HostRoyale and hostuniversal (relay API, 2026-11-14).
- The AWS WAF "Anonymous IP list" has two rules. One rule covers VPNs, proxies and Tor nodes. One rule covers hosting and cloud providers. The default action of each rule is "Block".
- A VPN exit address has many users. A different user of the same exit can cause a block.
- `egress.md` (section 3, Q7) recorded HTTP 403 for Redfin, Zillow and Homes.com search pages from a cloud server with a client that is not a browser. That test is weak evidence.
- The ScrapeOps Redfin page names Cloudflare as the protection of Redfin and gives the bypass difficulty 8 of 10. The DNS measurement in `egress.md` shows CloudFront, not Cloudflare. The old code detects the CloudFront error text. Treat the vendor name on that page as wrong or old. The success rates on the page are measurements and do not depend on the name.
- The torch playbook (read again in the second run) states that `gis-csv` returns HTTP 200 on plain `curl`, that HTML pages return HTTP 403 "Request blocked" on plain `curl`, and that "Datacenter IPs work". This is one report from 2026-04. It is the only source for a VPN-type address at Redfin.

## 6. Q4: VPN services that work in a container with WireGuard

Prices are from vendor pages on 2026-11-14, unless the table says a different source.

| Service | Price | WireGuard configuration file | Native WireGuard in gluetun | US exit cities | Dedicated IP address |
|---|---|---|---|---|---|
| Mullvad | 5 EUR each month (5.51 USD on the page). Same price for each term. | Yes. The account page generates the files. | Yes | 16 cities. Salt Lake City is in the list (8 relays). Boise is not. About 190 US relays. | Not offered. The price page lists none. |
| Proton VPN | VPN Plus: 9.99 USD each month. First year 35.88 USD, then 83.88 USD each year. | Yes. "Downloads", then "WireGuard configuration". | Yes | "Over 400 servers" in the US. I did not find the city list. | Business plans only (VPN Professional). The page gives no price. |
| AirVPN | 7 EUR each month. 49 EUR each year. 2 EUR for 3 days. | Yes. The gluetun page says that the "Config Generator in the AirVPN Client Area" gives the private key, the preshared key and the address. | Yes | 11 cities, 50 servers: Atlanta, Chicago, Dallas, Denver, Fremont, Los Angeles, Miami, New York, Phoenix, Raleigh, San Jose. No Salt Lake City. | Not found on the plans page. |
| IVPN | Standard 6 USD each month or 60 USD each year. Plus 8 USD. Pro Suite 10 USD. (IVPN blog, 2026-05-08) | Yes. The Unraid guide lists IVPN as a provider with standard files. | Yes | Not found. The server pages did not load. | Not found. |
| Windscribe | 9 USD each month. 69 USD each year. "Build a plan" from 3 USD each month. | Yes. The configuration generator supports WireGuard. | Yes | Not found. The page says "over 135 cities" in total. | No dedicated address. A shared static address costs 24 USD each year (datacenter) or 96 USD each year (residential, Chicago and Dallas). It needs the Pro plan. |
| Private Internet Access | 11.95 USD each month. 47.88 USD for the first year. | No file from the account page. The official scripts (`pia-foss/manual-connections`) make a WireGuard connection or a file. | No. OpenVPN only. WireGuard needs the "custom" provider and a file from a third-party tool. | The site says "all 50 states". I did not find the city list. | 5 USD each month more. US locations include Denver, Las Vegas, Chicago, Texas and California. The official scripts accept a `DIP_TOKEN`. |

Notes:

- gluetun supports Mullvad with WireGuard only. The gluetun page says that Mullvad removes OpenVPN in 2026.
- gluetun needs two values for Mullvad: `WIREGUARD_PRIVATE_KEY` and `WIREGUARD_ADDRESSES`. Both come from a WireGuard file that the Mullvad account page generates. `SERVER_CITIES` selects the exit city. The gluetun page says to avoid `SERVER_HOSTNAMES`, because a removed host name stops the container.
- The second run tried the IVPN server API and the Proton VPN server page again. Neither gave a US city list.
- The Unraid guide says to avoid Private Internet Access for the built-in tunnel. It needs a modified client.
- A dedicated VPN address is still a datacenter address. It removes the effect of other users. It does not remove a block of hosting provider ranges.
- A static address that scrapes each day can get the same flag as the home address. The difference: the owner can discard it.
- The Windscribe residential static address is an ISP-type address behind a VPN tunnel. Estimate of the total cost: about 14 to 17 USD each month. It is a possible variant between step 1 and step 2 of the test ladder. I found no test of it at Redfin.
- First choice for a test: Mullvad. Reasons: the lowest price, a one-month term, native gluetun support and a Salt Lake City exit.

## 7. Q5: VPN, static ISP proxy, rotating residential proxy and unblocker API

Basis: about 10,000 requests each month to Redfin. The collector has no browser. Prices are from `egress.md` (section 3, Q6) and from the vendor pages in section 17.

| Exit type | Cost each month for 10,000 requests | Probable success rate at Redfin | Basis of the rate |
|---|---|---|---|
| VPN (shared datacenter exit) | 5 EUR (Mullvad). 6 to 12 USD at other services. | Estimate: 10% to 40% for the full job. Search requests alone can be higher. | No benchmark found. Redfin says it is not compatible with VPNs. One public report says `gis-csv` works from datacenter addresses. Confidence: low. |
| Static ISP proxy | 2 to 6 USD (IPRoyal from 1.80 USD for each proxy. Webshare 6 USD for 20 proxies). | Estimate: 40% to 80%. | No benchmark found. An ISP address is not on a hosting list. A static address can get a rate block. Confidence: low. |
| Rotating residential proxy | Estimate: 6 to 12 USD at 4 USD for each GB and 0.15 to 0.3 MB for each request. Repeat requests can make this 18 to 36 USD. | Benchmark: 10% to 79%. Median 33%. | ScrapeOps Redfin benchmark of 2026-11-13, 17 providers. The tested page type is not stated. Confidence: medium. |
| Unblocker API | Bright Data: 7.50 USD (5,000 free, then 1.50 USD for each 1,000). Zyte: 1.30 to 12.70 USD. | Benchmark: 93% to 99% for six of nine APIs. Zyte 93%. Bright Data 94%. The other three: 35%, 59%, 81%. | Same benchmark, 9 providers. Confidence: medium. |

Notes:

- With a Chromium browser, a rotating residential proxy costs much more. Estimate: 3 MB for each page load gives 30 GB and about 120 USD each month. FLAG: this is more than the budget.
- The unblocker bills only successful requests at Bright Data and Zyte (see `egress.md`, verification notes). A VPN and a static proxy have a flat price.
- The benchmark shows a surprise: rotating residential proxies do badly at Redfin and well at Zillow (72% to 99%). The Redfin protection uses more than the address type.
- A VPN gives one or a small number of addresses. A block of that address stops all work. A rotating pool and an unblocker change the address for each request.
- Photo files are not in the 10,000 requests. The UI can load them from the Redfin photo CDN, as it does now. Estimate: a download of all photos through a paid proxy uses 2 to 3 MB for each listing.

## 8. Q6: How to run a VPN on the Unraid server with a kill switch

A kill switch is a rule that stops all traffic when the VPN tunnel is not active. The traffic must never use the home connection as a replacement.

### 8.1 Method A: a gluetun container, and the collector shares its network

How it works:

1. The gluetun container makes the WireGuard tunnel. It needs the `NET_ADMIN` capability and `/dev/net/tun`.
2. The collector uses `network_mode: "service:gluetun"`. It has no network of its own. All its traffic uses the network of gluetun.
3. The gluetun firewall permits traffic only through the tunnel, to the VPN server and to permitted local networks. This is the default.

Facts:

- The README states: "Built in firewall kill switch that only allows traffic through the VPN, to the VPN server, and to allowed LAN devices".
- The image size is 43.1 MB. The license is MIT.
- gluetun does health checks. It starts the VPN again when a check fails. It can select a different server of the same city.
- The control server on port 8000 gives the exit address at `GET /v1/publicip/ip`. Since version 3.39.1 each route needs authentication.
- Since version 3.41 a connected container can reach a different container by its name. The collector can reach `postgres`.
- A connected container can start only when gluetun runs.
- Known problem (issue 641, open since 2021, last comment 2026-04-22): when the gluetun container restarts, a connected container loses its network. A restart of the connected container corrects this. The failure is safe. No traffic leaves.
- gluetun also has an HTTP proxy (`HTTPPROXY=on`, port 8888). The collector can then use the VPN as a usual proxy URL. See section 13.4.

Sketch (not tested):

```yaml
services:
  gluetun:
    image: qmcgaw/gluetun:<fixed version>
    cap_add: [NET_ADMIN]
    devices: ["/dev/net/tun:/dev/net/tun"]
    environment:
      - VPN_SERVICE_PROVIDER=mullvad
      - VPN_TYPE=wireguard
      - WIREGUARD_PRIVATE_KEY=${MULLVAD_WG_KEY}
      - WIREGUARD_ADDRESSES=${MULLVAD_WG_ADDRESS}
      - SERVER_CITIES=Salt Lake City
  collector:
    build: ./worker
    network_mode: "service:gluetun"
    restart: unless-stopped
```

### 8.2 Method B: WireGuard inside the collector container

How it works:

1. The collector image contains `wireguard-tools` and `iptables`.
2. The container gets the `NET_ADMIN` capability.
3. The entrypoint sets the firewall, starts the tunnel with `wg-quick`, and then starts the application.

Facts:

- The `wg-quick` manual gives a kill switch rule for `PostUp`. The rule rejects each packet that does not use the tunnel. The Mullvad guide gives the same rule.
- The Mullvad guide says that the rule can need an exception for the local network. The collector needs this exception for the database.
- WireGuard has no reconnect logic and no server selection. If the selected server stops, the tunnel stays dead. This project must write that logic.
- The collector parses data from the web. With this method the same container also has network administration rights.
- From memory: `wg-quick` with a default route in a container needs the setting `net.ipv4.conf.all.src_valid_mark=1`. Verify this before use.

A safer entrypoint sets the "drop" policy before the tunnel starts. Sketch (not tested):

```sh
iptables  -P OUTPUT DROP
ip6tables -P OUTPUT DROP
iptables  -A OUTPUT -o lo -j ACCEPT
iptables  -A OUTPUT -d "$DOCKER_SUBNET" -j ACCEPT
iptables  -A OUTPUT -p udp -d "$WG_ENDPOINT_IP" --dport "$WG_ENDPOINT_PORT" -j ACCEPT
iptables  -A OUTPUT -o wg0 -j ACCEPT
wg-quick up wg0 || exit 1
exec python -m worker
```

### 8.3 Method C: the built-in WireGuard function of Unraid

How it works (Unraid forum guide by the Unraid developer `ljm42`):

1. Download a WireGuard file from the VPN service.
2. In Unraid, open "Settings", then "VPN Manager". Select "Import Config".
3. Keep the peer type "VPN tunneled access for docker". Set the tunnel to active. Record its name, for example `wg2`.
4. Set the network type of the container to "Custom: wg2".
5. Add `--dns=<address>` to the extra parameters of the container.

Facts:

- The guide states that this tunnel type includes a kill switch. If the tunnel stops, the containers lose internet access.
- Before Unraid 6.11.2 the kill switch had a defect. A container that started before the tunnel used the default connection of the server. A forum thread from September 2022 records this leak.
- The guide says that tunnels made or changed after 6.11.2 do not have this defect.
- The guide names Mullvad, IVPN, Windscribe, Azire VPN and OVPN as providers with standard files. It says to avoid Nord and Private Internet Access.
- The import does not keep the DNS line of the file.
- The tunnel configuration is in the Unraid settings. It is not in the repository.
- One tunnel uses one server. Unraid does not select a different server after a failure.
- I did not find the Unraid version of the owner's server.
- I did not find a document for this method with a compose file. Inference: the compose file can name the `wg2` network as an external network. Not tested.
- The collector must also reach the database. A container on two Docker networks has two possible default routes. A wrong route is a leak. Not tested.

## 9. Q7: Container count, kill switch and DNS

### 9.1 Comparison

| Topic | A: gluetun | B: WireGuard in the collector | C: Unraid tunnel |
|---|---|---|---|
| Added containers | 1 | 0 | 0 |
| Kill switch | Built-in firewall, on by default | Rules that this project writes | Built into Unraid |
| Known leak in the past | None found | Depends on the entrypoint | Yes, before 6.11.2 |
| Behavior when the tunnel stops | No traffic. gluetun starts the VPN again. | No traffic, if the rules are correct. No automatic repair. | No traffic. No automatic repair. |
| Behavior when the VPN part restarts | The collector loses its network until it restarts (issue 641). Safe. | Not applicable | The guide gives no data |
| Server selection after a failure | Yes | No. Custom code. | No |
| Configuration in the repository | Yes | Yes | No |
| Rights of the collector | Normal | `NET_ADMIN` | Normal |
| Exit address available to the collector | Control server and echo service | Echo service | Echo service |

Answers:

- Lowest container count: methods B and C. They add no container.
- Most reliable kill switch: method A. The firewall is the default of a maintained project. The collector has no network of its own. Each known failure stops traffic.
- Method B can be equally safe if the entrypoint sets the "drop" policy first. This project must then write and test that code.
- Method C is acceptable on Unraid 6.11.2 or later. It has a recorded leak in older versions, and its configuration is outside the repository.

Selection: use method A if a VPN is in use. The rule "the home address must stay clean" is a hard rule. The three-container target is a preference. The gluetun container exists only while the VPN exit is in use.

### 9.2 How each method prevents a DNS leak

A DNS leak means that a name lookup leaves through the home connection.

| Method | Mechanism | Remaining risk |
|---|---|---|
| A: gluetun | gluetun runs a DNS server inside the container. It uses DNS over TLS. The default upstream is Cloudflare. The firewall sends the lookups through the tunnel. The collector shares this network and this resolver. | The gluetun page warns: a plain DNS address on the LAN or on a Docker bridge network leaks. Do not set such an address. |
| B: WireGuard in the collector | Set `dns:` in the compose file to the DNS address of the VPN service. The firewall drops port 53 on each path that is not the tunnel. | The `DNS =` line of `wg-quick` needs `resolvconf`, which a small image does not have. The Docker DNS server can send lookups from the host if the host resolver is a loopback address (see `egress.md`, amendment 1). Test with a capture on the host. |
| C: Unraid tunnel | Add `--dns=<address>` to the container. The lookups then use the tunnel route of the container. | The guide warns that a container can leak the DNS server of the ISP without this parameter. A person must remember the parameter. |

Assessment (my analysis): a DNS leak sends a lookup to a resolver. It does not send a request from the home address to Redfin. The reputation risk is low. Prevent the leak, because the test is easy.

Test for each method: capture port 53 on the host interface during a batch. The capture must show no lookup of a target site name from the home address.

## 10. Q8: Health check that compares the exit address with the home address

### 10.1 Rules

1. The app container records the home address each 15 minutes. It uses two neutral echo services, for example `api.ipify.org` and `icanhazip.com`.
2. The app container stores each sample in the database: address, first time seen, last time seen. It also stores the IPv6 address, if one exists.
3. The collector reads the home addresses of the last 30 days. It does not contact an echo service on a direct path.
4. Before each batch, the collector gets its exit address through the exit path from the same two services.
5. With gluetun, the collector also reads `GET /v1/publicip/ip` from the control server.
6. With Mullvad, the collector also calls `https://am.i.mullvad.net/connected`. The Mullvad guide gives this check.
7. The batch stops if one of these conditions is true:
   - An exit address is equal to a stored home address.
   - An echo service gives no valid address.
   - The newest home sample is older than 30 minutes.
   - The exit type is VPN or static proxy, and the two echo services give different addresses.
   - The network of the exit address is the network of the home ISP. For a residential proxy, this condition gives a warning only.
8. The collector does the check again after each 50 requests, after each 10 minutes and after each connection error.
9. Each run row stores the exit address, the exit type and the check time.
10. A failed check gives the typed error `EGRESS_CHECK_FAILED`. The collector does not try the batch again automatically.
11. After 3 failed checks in sequence, the collector disables the provider and notifies the owner. A person must enable the provider again.
12. A daily query counts runs whose exit address was a home address. The result must be 0 (see `egress.md`, section 6).

### 10.2 Sketch (not tested)

```python
def egress_check(gate, db, exit_type: str) -> str:
    """Return the exit address. Raise EgressCheckFailed to stop the batch."""
    if db.newest_home_sample_age_seconds() > 1800:
        raise EgressCheckFailed("The home address sample is too old.")
    home = db.home_addresses(days=30)
    first = read_ip(gate.get("https://api.ipify.org", timeout=20))
    second = read_ip(gate.get("https://icanhazip.com", timeout=20))
    if first is None or second is None:
        raise EgressCheckFailed("An echo service gave no address.")
    if first in home or second in home:
        raise EgressCheckFailed("The exit address is the home address.")
    if exit_type in ("vpn", "isp") and first != second:
        raise EgressCheckFailed("The exit address is not stable.")
    return first
```

### 10.3 Limits of the check

- The check is the second protection. The kill switch or the firewall is the first protection.
- The home address can change between two samples. For a maximum of 15 minutes the stored list can be wrong. The firewall covers this time.
- A rotating proxy and an unblocker use a different exit address for each request. The check proves that the path operates. It does not prove the address of each request.
- The check itself must use the exit path. A check on a direct path would hide a leak.

## 11. Q9: Test ladder

### 11.1 Rules for all steps

1. Step 0 comes first: prove the kill switch or the firewall with neutral hosts only. Use parts A to D of the test in `egress.md`, section 6. Step 0 sends no request to a listing site.
2. Each request to Redfin uses the exit path of the step. The health check of section 10 runs before each test.
3. Test Redfin only. Do not test Zillow, Realtor.com or Homes.com.
4. The client is the new collector with no browser. It uses an HTTP client with a Chrome TLS fingerprint (`curl_cffi`).
5. The pace is one request each 10 seconds, plus or minus 3 seconds.
6. A request is successful if the status is 200 and the content is correct:
   - `gis-csv`: the first line starts with `SALE TYPE`.
   - JSON endpoints: the text starts with `{}&&` and has a `payload`.
   - Listing page: the HTML contains `root.__reactServerState`.
7. Stop an exit address at the first block response: HTTP 403, HTTP 429, a CloudFront error page or a challenge page. Do not try that address again for 24 hours.
8. Record each request: time, exit address, endpoint, status, size, result.
9. Stop the ladder at the first step that passes.

Test script T (11 requests for one exit address):

1. `location-autocomplete`: 1 request.
2. `gis-csv`: 3 requests (three price bands of one region).
3. `gis`: 1 request.
4. Listing page HTML: 2 requests.
5. `aboveTheFold` and `belowTheFold`: 2 requests each.

### 11.2 Steps

| Step | Exit | Cost of the test | Test | Maximum requests | Pass | Fail |
|---|---|---|---|---|---|---|
| 1 | VPN: Mullvad through gluetun | 5 EUR for one month | Script T on 3 exit cities, on 3 different days. Then 100 requests at the production pace on day 3. | 200 | Each endpoint type is successful on 2 of 3 cities on each day. The 100-request test has 95% or more and no block. | A block on 2 of 3 cities on day 1. Or less than 80% in the 100-request test. |
| 2 | Static ISP proxy | 2 to 6 USD for one month | Script T on 3 addresses. Then 100 requests each day for 3 days on one address. | 350 | 95% or more in the 3-day test. No block that continues for more than 1 hour. | A block on 2 of 3 addresses. Or less than 80%. |
| 3 | Rotating residential proxy | 4 USD for 1 GB | Script T in 10 sessions. One session keeps one address for 10 minutes. One repeat for each failed request. | 150 | 90% or more at the first attempt. Calculated cost of 15 USD or less each month for 10,000 requests. | Less than 70% at the first attempt. |
| 4 | Unblocker API | 0 USD (free credit) | 50 requests with all endpoint types. | 100 | 95% or more. Each endpoint type is successful. `gis-csv` returns CSV. Calculated cost of 15 USD or less each month. | Less than 90%. Or one endpoint type has 0%. |

Maximum for the full ladder: 800 requests.

More rules:

- A partial pass is possible. Example: the search endpoints pass on the VPN, but the listing page fails. Record this. Then continue to the next step for the listing page.
- If a step fails with the HTTP client, do one more test with the Patchright browser on the same exit. The maximum is 20 requests. A pass with the browser is a conditional pass. It keeps Chromium in the collector.
- Shorter path: if the build is urgent, do step 4 first. Its test is free and it has the best evidence.
- Expected result (estimate): step 1 fails or passes for search only. Step 2 is not predictable. Step 3 fails. Step 4 passes.

## 12. Q10: Is a VPN adequate as the only exit path?

Direct answer: no.

Evidence:

1. The Redfin support page says that Redfin is not currently compatible with VPNs (search summary).
2. VPN exits are at hosting providers. AWS WAF has a managed rule that blocks VPN and hosting provider addresses. Redfin is on CloudFront. I did not find that Redfin enables the rule.
3. Mullvad publishes each relay address. A site can block the list.
4. The owner wants full listing data with pictures. The pictures need the listing page or the detail endpoints. Public reports say that these get HTTP 403 for clients that are not browsers.
5. A VPN gives one address for all requests. One block stops all work. Other VPN users can cause that block.
6. The alternatives cost almost the same. A VPN costs 5 EUR each month. An unblocker costs 0 to 13 USD each month for 10,000 requests.
7. I found no report from 2025 or 2026 that a commercial VPN is a reliable exit for one of the four sites.

Counter-evidence: one public playbook (2026-04) says that `gis-csv` works from datacenter addresses with no proxy. A VPN can be sufficient for listing rows with no pictures. The owner rejected a source with no pictures.

Alternative: an unblocker API as the exit path, with the firewall design of `egress.md`. Second alternative: a static ISP proxy.

A VPN has one good use here: it is the cheap first step of the test ladder.

## 13. Q11: Code changes for each exit type

### 13.1 Changes that each exit type needs

These changes correct the cause of the flag. They are necessary with each exit type.

1. Write a new Redfin adapter in the worker. Do not start the old scraper container.
2. Keep all 27 CSV columns. Remove the facts pass for year built, lot size, HOA, days on market and open house times.
3. Get one listing page for each new listing. Read the photos and the tax data from the embedded data.
4. Remove the `og:image` pass, the gallery pass and the requests on demand from the UI.
5. Store the four region ids in the configuration. Remove the region lookup from the daily pull.
6. Stop a batch at the first block. Do not continue the loop.
7. Store the block state and the request count in the database (`scheduler.md`, section 14).
8. Set a daily request budget. Estimate: 400 requests each day is sufficient for the new areas.
9. Use random pauses. Run the daily pull only between 07:00 and 22:00 local time.
10. Correct the price band defect: the pull loses rows when it reaches the request limit (`redfin.py`, lines 381 to 393).
    - The RealtyAPI test measured 5,702 properties in Salt Lake County. At 350 rows for each request, the minimum is 17 requests if the CSV has all of them. Fewer are necessary if the CSV has active rows only.
    - The old code divides the range from 0 to 50,000,000 USD in halves. Most prices are below 1,500,000 USD. The first 5 divisions give almost no progress.
    - Estimate: the old code needs more than 24 requests for Salt Lake County. It would stop at `MAX_FETCHES` and lose rows with no signal.
    - New rule: store the band limits of the last successful pull. Start the next pull with those bands. Divide a band only when it returns 350 rows.
11. Send all requests through one module, the exit gate. No other module opens a connection to a public host.
12. Add the health check of section 10.

### 13.2 Changes for each exit type

| Exit type | Change in the old code (Patchright browser) | Change in the new collector (no browser) | Container change |
|---|---|---|---|
| VPN, shared network (method A) | None. The network changes below the code. | None. | Add gluetun. Set `network_mode`. |
| VPN through the gluetun HTTP proxy | Add `proxy={"server": "http://gluetun:8888"}` to `launch_persistent_context` (`browser.py`, lines 77 to 87). | Set `proxies` in the HTTP client. | Add gluetun with `HTTPPROXY=on`. Put the collector on an internal network. |
| Static ISP proxy | Add the `proxy` option with server, user name and password. Set the browser time zone to the proxy location. | Set `proxies`. Keep one cookie session for each address. | Add the firewall of `egress.md`. |
| Rotating residential proxy | Same as the static proxy. Block images, fonts and trackers to decrease data. | Set `proxies`. Put a session id in the proxy user name (the format is different for each vendor). Change the session after a block. Count the data volume. | Same firewall. |
| Unblocker API | Not applicable. The vendor operates the browser. | Set `proxies` to the vendor endpoint. Trust the vendor CA certificate for this client only. Send no custom headers and no cookies. Treat a "no credit" error as a failed job. | Same firewall. No Chromium, no Xvfb, no noVNC. |

Configuration for the new collector (proposal):

- `EGRESS_MODE`: `vpn`, `isp`, `residential` or `unblocker`.
- `EGRESS_PROXY_URL`: the proxy URL. Empty for the shared VPN network.
- `EGRESS_CA_FILE`: the vendor certificate for the unblocker.
- `EGRESS_DAILY_BUDGET`: the maximum request count each day.

### 13.3 Can the collector get Redfin data with no Chromium browser?

Answer: probably yes. It is certain only with an unblocker API.

- With an unblocker API: yes. The benchmark shows 93% to 99% for six APIs. The collector is plain Python code. The vendor can operate a browser on its side.
- With a VPN or a proxy and an HTTP client: probable for `gis-csv` and `gis`. Public projects from 2026 report HTTP 200 with a Chrome user agent.
- With a VPN or a proxy and an HTTP client: not confirmed for the listing page and for `location-autocomplete`. Public projects report HTTP 403 from CloudFront for standard clients. A Chrome TLS fingerprint can pass. No source proves this.
- I found no public test of `gis-csv` through `curl_cffi`.
- The test ladder gives the answer with a maximum of 800 requests.

### 13.4 One design for all exit types

Each exit type can be one proxy URL. The gluetun HTTP proxy makes the VPN a proxy URL also. Then the collector code has one path:

1. The collector reads `EGRESS_PROXY_URL`.
2. The exit gate sends each request to that URL.
3. The firewall or the internal Docker network stops each other path.

A change of the exit type is then a change of configuration, not of code.

## 14. Q12: Conditions that start the build, and the work estimate

### 14.1 Conditions

Start the build of the fallback only if one of these conditions is true:

1. RealtyAPI stops. It gives no data for 7 days in sequence, or the vendor announces the end of the service.
2. RealtyAPI is not reliable. It fails for more than 24 hours, 3 times in 30 days.
3. The price increases. The necessary volume costs more than 60 USD each month, including extra requests at 0.004 USD each.
4. Necessary fields are missing. A necessary field is missing for more than 10% of the listings in the areas for 7 days. The necessary fields are photos, coordinates, price, status, beds, baths, area, listing id and listing URL.
5. Coverage is not sufficient. The listing count for Salt Lake County, Lehi and the Boise area is less than 90% of a reference count for 14 days. Get the reference count by a manual check on a phone.
6. Data is late. New listings appear more than 48 hours late in a manual sample of 20 listings.
7. The terms change. RealtyAPI prohibits storage of the data, or it needs a business account.
8. The lead agent's API test shows that RealtyAPI gives no photos or no coordinates.

Status on 2026-11-14 (from `realtyapi-test.md`): no condition is true.

- Condition 8 did not occur. Photos are present for 10,921 of 10,946 properties (99.8%). Coordinates are present for all 10,946.
- Condition 3: a daily full search refresh needs about 365 requests each month. The PRO plan has 20,000. The price trigger is far away.
- Condition 4: price is present for 99.7% of the properties. Beds, baths and living area are present for about 95%. Builder floor plans explain most of the missing values (estimate). Measure condition 4 on rows that are not builder plans.
- Condition 5 now has a reference: 5,702 properties for Salt Lake County, 653 for the Lehi search and 4,591 for Ada County. These counts include coming-soon rows, pending rows and builder plans.
- The test did not measure the rate limit, the paid-plan credit cost or the lateness of new listings. Conditions 2 and 6 need data from operation.

Do not start the build for these conditions:

- One bad day.
- A failure of one source inside RealtyAPI, when a different source of RealtyAPI still gives the data.

Order of actions after a trigger:

1. Examine the other listing APIs first (`listing-apis.md`). An API with a key has no terms conflict with Redfin.
2. If no API is acceptable, do the test ladder of section 11.
3. Build the fallback with the first exit type that passes.

### 14.2 Work estimate

All values are estimates for one developer.

| Work item | When | Days |
|---|---|---|
| Exit gate module, provider budget, block state in the database, health check | In the rebuild. RealtyAPI needs most of this also. | 1 |
| Step 0 and the test ladder (the 3-day tests run without attention) | After a trigger | 1 to 2 |
| Redfin adapter with no browser: CSV pull with all columns, price bands, listing page parser, sample files, tests | After a trigger | 3 to 4 |
| Firewall or gluetun in the compose file, with tests A to D | After a trigger | 1 |
| Map Redfin rows to the RealtyAPI schema | After a trigger | 0.5 |
| Total after a trigger | | 5.5 to 7.5 |
| Extra work if Chromium must stay: new Patchright version, image, proxy option, resource blocks | Only after a conditional pass | 2 to 3 |

Reason for the lower mapping estimate (second run): the RealtyAPI Redfin endpoints return the Redfin `propertyId`, `listingId`, `mlsId` and URL path. Their detail response has the Redfin structure. If the rebuild stores RealtyAPI Redfin rows with the id `redfin:<propertyId>`, a later Redfin adapter writes the same ids. No match by address is necessary. One parser can read the detail data of the two sources. This is true only while the rebuild uses the Redfin source of RealtyAPI.

More estimates:

- Maintenance: 2 to 4 hours each month. The endpoints have no contract, and they can change.
- Monthly cost with an unblocker: 0 to 13 USD for 3,000 to 10,000 requests.
- First load: not necessary if the database already has the RealtyAPI rows and pictures. The fallback then gets only new and changed listings.
- First load with an empty database: 9,000 to 10,900 listing page requests one time (the measured count is 10,946 properties, less the builder plans that the app excludes). At 400 requests each day this takes 23 to 27 days. At 1.50 USD for each 1,000 requests this costs 14 to 16 USD.
- Memory: a collector with no browser needs much less than the 3 GB limit of the old scraper.

Basis of the request estimate (not measured):

- First run estimate of active listings: 3,500 to 5,000 in Salt Lake County, 300 to 500 in Lehi, 1,500 to 2,500 in the Boise area.
- Measured by the RealtyAPI test on 2026-11-14, with coming-soon rows, pending rows and builder plans: 5,702 in Salt Lake County, 653 in the Lehi search (558 in the city of Lehi), 4,591 in Ada County.
- Estimate of active rows with no pending rows: about 5,200 in Salt Lake County and about 3,400 in Ada County. I did not find if `gis-csv` includes builder plans.
- Daily search: 27 to 40 `gis-csv` requests with stored price bands. That is about 800 to 1,200 each month. Without stored bands the count is about two times larger (estimate).
- New listings: 60 to 150 each day. One listing page each. That is about 1,800 to 4,500 each month.
- Total: about 3,000 to 6,000 requests each month. The value of 10,000 in this report is a safe upper value.

## 15. Recommendation

**Primary: keep the fallback as a design. Do not build it now. When a trigger occurs, build a Redfin collector with no browser, and use an unblocker API as the exit path.**

Reasons:

1. The unblocker has the best evidence: 93% to 99% at Redfin for six APIs.
2. The cost is 0 to 13 USD each month. Bright Data and Zyte bill only successful requests.
3. The home address contacts only the vendor. The firewall of `egress.md` stops each direct path.
4. The collector needs no Chromium, no Xvfb and no CAPTCHA relay. The container count stays at three.
5. The first candidates are Zyte API and Bright Data Web Unlocker. Both have a free test amount.

**Fallback option: a static ISP proxy with the same collector.** Use it if the unblocker test fails or if the vendor does not accept a personal account. The cost is 2 to 6 USD each month. The success rate is not known. The 3-day test in step 2 gives the answer.

**The VPN: use it only as step 1 of the test ladder.** If the owner wants this test, use Mullvad with a gluetun container. Do not use a VPN as the only exit path.

Work to do in the rebuild now, with no Redfin code:

1. Give the worker one exit gate module and one provider table with a budget and an on/off switch.
2. Record the home address in the database.
3. Keep all listing ids in the form `<source>:<native id>`. A later Redfin adapter then needs no schema change.
4. Store the Redfin `propertyId`, `listingId`, `mlsId` and URL path that RealtyAPI returns. A later Redfin adapter needs these values for the detail endpoints and for the join.
5. Copy the pictures to local storage, or store all photo URLs. The fallback then needs no first load of pictures.

## 16. Open questions

1. Does Redfin enable the AWS "Anonymous IP list" or the hosting provider rule? I did not find this.
2. Does `curl_cffi` with a Chrome fingerprint get the listing page and `location-autocomplete`? The test ladder answers this.
3. Does a listing page still embed the photo list in `root.__reactServerState`? The Scrapfly scraper changed on 2026-11-04. I did not test it.
4. Which Unraid version does the server run? Method C needs 6.11.2 or later.
5. Does Bright Data accept a personal account for Web Unlocker? `egress.md` did not confirm this.
6. Which Zyte price tier applies to Redfin? `egress.md` did not find this.
7. Answered in the second run: the RealtyAPI test shows photos for 99.8% of the properties and coordinates for all of them.
8. Does the owner accept the Redfin terms conflict for a fallback?
9. I did not find the US city lists of Proton VPN, IVPN, Windscribe and Private Internet Access.
10. Does the `gis` JSON result have all values that the photo URL needs? One sample response answers this.
11. Does `gis-csv` include builder floor plans and pending rows? This changes the request count.
12. Which Redfin search endpoint does RealtyAPI use? Its result has photo URLs and up to 1,000 rows for each request.

## 17. Sources

Repository files:

- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/sites/redfin.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/browser.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/config.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/main.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/backend/app/scheduler.py`
- `/Users/jason/Downloads/Code/scout-guide/docs/rebuild/research/egress.md`
- `/Users/jason/Downloads/Code/scout-guide/docs/rebuild/code/scraper.md`
- `/Users/jason/Downloads/Code/scout-guide/docs/rebuild/code/scheduler.md`
- `/Users/jason/Downloads/Code/scout-guide/docs/rebuild/code/infra-docs.md`
- `/Users/jason/Downloads/Code/scout-guide/docs/rebuild/research/realtyapi-test.md`

Redfin endpoints and public scraper projects:

- `reteps/redfin` source: https://raw.githubusercontent.com/reteps/redfin/master/redfin/redfin.py
- `reteps/redfin` issue 18, "RedFin Rate Limit": https://github.com/reteps/redfin/issues/18
- `prestomation/pyredfin` (fork, last commit 2026-03-21): https://github.com/prestomation/pyredfin (source: https://github.com/prestomation/pyredfin/blob/master/redfin/redfin.py)
- Home Assistant integration, issue 16, "Error 403 failed to set up": https://github.com/dreed47/redfin/issues/16
- Scrapfly reference scraper (changed 2026-11-04): https://github.com/scrapfly/scrapfly-scrapers/blob/main/redfin-scraper/redfin.py
- Scrapfly guide: https://scrapfly.io/blog/posts/how-to-scrape-redfin
- torch Redfin playbook (changed 2026-04-10): https://github.com/AgentComputerAI/torch/blob/main/skills/sites/redfin/SKILL.md
- printing-press Redfin discovery report (2026-05-04): https://github.com/mvanhorn/printing-press-library/blob/main/library/other/redfin/.manuscripts/20260504-175601/discovery/browser-sniff-report.md
- CSV column names in a public project: https://github.com/garciadiazjaime/website-realstate-v3/blob/main/scripts/etl.js
- Photo field in a public project: https://github.com/chrischall/redfin-mcp/blob/main/src/tools/properties.ts
- `ryansherby/RedfinScraper`: https://github.com/ryansherby/RedfinScraper

Blocks and benchmarks:

- Redfin support page, "Website Troubleshooting" (read through a search summary only): https://support.redfin.com/hc/en-us/articles/360001432852-Website-Troubleshooting
- AWS WAF IP reputation rule groups: https://docs.aws.amazon.com/waf/latest/developerguide/aws-managed-rule-groups-ip-rep.html
- ScrapeOps Redfin benchmark (2026-11-13): https://scrapeops.io/websites/redfin/
- ScrapeOps Zillow benchmark (2026-11-13): https://scrapeops.io/websites/zillow/
- ScrapeOps Realtor.com benchmark (2026-11-13): https://scrapeops.io/websites/realtor/
- HomeHarvest issue 149, "Too many 403 error responses": https://github.com/ZacharyHampton/HomeHarvest/issues/149
- Study "Is Your VPN Getting You Blocked?" (search summary): https://escholarship.org/uc/item/94r9h469
- Vendor page about Zillow and VPN addresses (marketing text): https://gologin.com/blog/zillow-account-suspended/

VPN services:

- Mullvad price: https://mullvad.net/en/pricing
- Mullvad relay API: https://api.mullvad.net/www/relays/wireguard/
- Mullvad WireGuard guide for Linux (kill switch, connection check): https://mullvad.net/en/help/wireguard-and-mullvad-vpn
- Proton VPN price: https://protonvpn.com/pricing
- Proton VPN WireGuard files: https://protonvpn.com/support/wireguard-configurations
- Proton VPN dedicated addresses: https://proton.me/support/dedicated-ips
- Proton VPN US servers: https://protonvpn.com/vpn-servers/usa
- AirVPN plans: https://airvpn.org/plans/
- AirVPN server status: https://airvpn.org/status/
- IVPN plan change (2026-05-08): https://www.ivpn.net/blog/ivpn-plan-changes-new-plus-tier-increased-device-limits-additional-privacy-services/
- Windscribe plans: https://windscribe.com/upgrade
- Windscribe static addresses: https://windscribe.com/knowledge-base/articles/does-windscribe-offer-dedicated-ips
- Private Internet Access dedicated address: https://www.privateinternetaccess.com/vpn-features/dedicated-ip-vpn
- Private Internet Access official scripts: https://github.com/pia-foss/manual-connections

VPN on Unraid:

- gluetun README: https://github.com/qdm12/gluetun
- gluetun, Mullvad: https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/mullvad.md
- gluetun, Private Internet Access: https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/private-internet-access.md
- gluetun, AirVPN: https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/airvpn.md
- gluetun, firewall options: https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/firewall.md
- gluetun, DNS options: https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/dns.md
- gluetun, HTTP proxy: https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/http-proxy.md
- gluetun, control server: https://github.com/qdm12/gluetun-wiki/blob/main/setup/advanced/control-server.md
- gluetun, health check: https://github.com/qdm12/gluetun-wiki/blob/main/faq/healthcheck.md
- gluetun, connect a container: https://github.com/qdm12/gluetun-wiki/blob/main/setup/connect-a-container-to-gluetun.md
- gluetun, networking between containers: https://github.com/qdm12/gluetun-wiki/blob/main/setup/inter-containers-networking.md
- gluetun issue 641, network loss after a restart: https://github.com/qdm12/gluetun/issues/641
- `wg-quick` manual (kill switch rule): https://man7.org/linux/man-pages/man8/wg-quick.8.html
- Unraid guide, "VPN tunneled access for docker": https://forums.unraid.net/topic/84316-wireguard-vpn-tunneled-access-to-a-commercial-vpn-provider/
- Unraid thread about the leak before 6.11.2: https://forums.unraid.net/topic/128350-wireguard-tunnel-offline-dockers-are-connecting-anyways/
- Unraid WireGuard documentation: https://docs.unraid.net/unraid-os/system-administration/secure-your-server/wireguard

Proxy and unblocker prices (see `egress.md` for the full list):

- Webshare static residential: https://www.webshare.io/static-residential-proxy
- IPRoyal: https://iproyal.com/pricing/residential-proxies/
- Decodo residential: https://decodo.com/proxies/residential-proxies/pricing
- Bright Data Web Unlocker: https://brightdata.com/pricing/web-unlocker
- Zyte API: https://www.zyte.com/pricing/

Sources that did not load:

- IVPN price and server pages. I used the IVPN blog for the price.
- The US city lists of Proton VPN, Windscribe and Private Internet Access.
- A web archive copy of the Redfin support page.
- The IVPN server API (`https://api.ivpn.net/v5/servers.json` and `/v5/servers/stats`) in the second run.

## 18. Second run on 2026-11-14: checks and changes

Reason for the second run: the workflow started this topic again after the RealtyAPI test file was written. The second run did not repeat the research of the first run. It examined the first report against the 12 questions, read the primary pages for the most important claims again, and added the RealtyAPI test results.

Network rule: the second run sent no request to redfin.com, zillow.com, realtor.com or homes.com. It did not read the `realtyapi` key file. It did not call RealtyAPI.

### 18.1 Claims that the second run read again

| Claim | Result | Source |
|---|---|---|
| Unblocker APIs at Redfin: 99%, 99%, 99%, 98%, 94% (Bright Data), 93% (Zyte), 81%, 59%, 35% | Confirmed. Benchmark date 2026-11-13. | https://scrapeops.io/websites/redfin/ |
| Rotating residential proxies at Redfin: 10% to 79% for 17 providers, median 33% | Confirmed. The median is calculated from the 17 values. | https://scrapeops.io/websites/redfin/ |
| `gis-csv` returns HTTP 200 on plain `curl`. HTML pages return HTTP 403. "Datacenter IPs work". The limit is 350 rows. | Confirmed as the text of the playbook. Not tested. | https://github.com/AgentComputerAI/torch/blob/main/skills/sites/redfin/SKILL.md |
| Redfin says that it is not compatible with VPNs | Confirmed through a search summary only | https://support.redfin.com/hc/en-us/articles/360001432852-Website-Troubleshooting |
| gluetun supports Mullvad with WireGuard. Mullvad removes OpenVPN in 2026. | Confirmed | https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/mullvad.md |
| gluetun supports AirVPN with WireGuard | Confirmed. The first run had this from memory. | https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/airvpn.md |
| The code facts in sections 3.1 and 4.1 (`CSV_CAP`, `MAX_FETCHES`, `BAND_DELAY_S`, the delays, the missing pause after a block) | Confirmed against `redfin.py` and `browser.py` | Repository files |

### 18.2 Changes of the second run

1. Section 1: new summary items 13 and 14. New work estimate in item 12.
2. Section 3.2: the photo URL form, the common detail structure, and the hypothesis about photo URLs from the `gis` result.
3. Section 5: the vendor name conflict (Cloudflare against CloudFront) and the exact text of the torch playbook.
4. Section 6: AirVPN is confirmed. The gluetun values for Mullvad are added.
5. Section 13.1: the request limit of 24 is probably too low for Salt Lake County.
6. Section 14.1: the status of each trigger after the RealtyAPI test.
7. Section 14.2: the mapping work decreases from 1 to 2 days to 0.5 day. The first load numbers use the measured listing counts.
8. Section 15: two more items for the rebuild (store the Redfin ids, keep the pictures).
9. Section 16: one question answered, three questions added.

### 18.3 Effect on the recommendation

The recommendation does not change.

- Primary: do not build the fallback now. After a trigger, build a Redfin collector with no browser and use an unblocker API as the exit path.
- Fallback option: a static ISP proxy with the same collector.
- A VPN is not adequate as the only exit path. It is step 1 of the test ladder only.
- The RealtyAPI test makes a trigger less probable in the near term. It also makes the fallback smaller, because the ids and the detail structure are the same.


## Verification

Verification run on 2026-11-14. This run read each primary source again. It sent no request to redfin.com, zillow.com, realtor.com or homes.com. It used DNS lookups through the local resolver only.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | Unblocker APIs at Redfin: six of nine at 93% to 99%. Zyte 93%, Bright Data 94%. Benchmark of 2026-11-13. | Confirmed. The values are 99, 99, 99, 98, 94, 93, 81, 59, 35. The page uses the last 30 days of data. | https://scrapeops.io/websites/redfin/ |
| 2 | Rotating residential proxies: 10% to 79% for 17 providers, median 33%. | Corrected (small). The values and the median are correct. The page says "residential". It does not say "rotating". | https://scrapeops.io/websites/redfin/ |
| 3 | Redfin support page: Redfin is not currently compatible with VPNs. | Confirmed through a search summary only. A direct read is not permitted. The web archive was not reachable from this tool. | https://support.redfin.com/hc/en-us/articles/360001432852-Website-Troubleshooting |
| 4 | torch playbook: `gis-csv` gives HTTP 200 on plain curl, datacenter addresses work, HTML pages give HTTP 403, limit 350 rows. Date 2026-04. | Confirmed. The text matches. The last commit of the file is 2026-04-10 (GitHub API). Not tested by this project. | https://github.com/AgentComputerAI/torch/blob/main/skills/sites/redfin/SKILL.md |
| 5 | AWS WAF Anonymous IP list blocks VPN, proxy, Tor and hosting addresses. Redfin is on CloudFront. No source shows that Redfin enables the list. | Confirmed. Rules `AnonymousIPList` and `HostingProviderIPList` have the action Block. DNS: `www.redfin.com` is a CNAME to `prod.frontdoor.rdfn.net`, which resolves to 52.85.129.x (an AWS CloudFront range). The name servers are AWS Route 53. | https://docs.aws.amazon.com/waf/latest/developerguide/aws-managed-rule-groups-ip-rep.html |
| 6 | gluetun supports Mullvad with WireGuard, has a kill switch. Mullvad removes OpenVPN in 2026. | Confirmed. The wiki page has the warning "Openvpn will be removed by Mullvad in 2026". | https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/mullvad.md |
| 7 | Unraid "VPN tunneled access for docker" had a leak before 6.11.2 when a container started before the tunnel. | Corrected. The cited thread (September 2022) records the leak. It does not name 6.11.2 or a fix. A staff reply in a different thread says that 6.11.2 improved the kill switch, and that each tunnel needs a dummy change and Apply. A later thread title says "unraid leaked my ip again" (not read). Do not treat Method C as free of leaks. | https://forums.unraid.net/topic/128350-wireguard-tunnel-offline-dockers-are-connecting-anyways/ and https://forums.unraid.net/topic/141590-unraid-leaked-my-ip-again |
| 8 | Old code: about 1,150 Redfin jobs each day, 35,000 to 52,000 requests each day ceiling, 29,000 failed scrapes in 3 weeks (commit 06f8ae4). | Confirmed. `TICK = 45` is in `scout/backend/app/scheduler.py` line 29. 86,400 / 75 = 1,152. 1,150 x 30 = 34,500. 1,150 x 45 = 51,750. The commit message says "29k failed scrapes in 3 weeks". The source URL in the claim (gluetun) is wrong. The source is the repository. | Repository: `scheduler.py`, commit `06f8ae4` |
| 9 | Bright Data Web Unlocker: 1.50 USD for each 1,000 successful requests, 5,000 free each month. Fallback cost 0 to 13 USD each month. | Confirmed. The page says "Pay only for success". With Bright Data alone, 3,000 to 10,000 requests cost 0 to 7.50 USD. The 13 USD upper value comes from the Zyte estimate. | https://brightdata.com/pricing/web-unlocker |
| 10 | Mullvad: 5 EUR each month, Salt Lake City exit, public relay API, no dedicated address. | Confirmed. The price page says 5 EUR (5.51 USD). The relay API lists 8 WireGuard relays `us-slc-wg-301` to `us-slc-wg-308`. The price page lists no dedicated address. | https://mullvad.net/en/pricing and https://api.mullvad.net/www/relays/wireguard/ |

### Calculation checks

- 86,400 / 75 = 1,152 jobs each day. Correct.
- 29,000 / 21 days = 1,381 each day. Correct.
- 10,000 requests at Bright Data: (10,000 - 5,000) x 1.50 / 1,000 = 7.50 USD. Correct.
- Daily search 27 to 40 x 30 = 810 to 1,200 each month. Correct.
- New listings 60 to 150 x 30 = 1,800 to 4,500 each month. Correct.
- Total 2,610 to 5,700 each month. The report rounds this to "3,000 to 6,000". Acceptable.
- First load: 9,000 / 400 = 22.5 days and 10,900 / 400 = 27.25 days. "23 to 27 days" is correct.
- Error: the first-load cost "14 to 16 USD" does not subtract the 5,000 free requests. The load takes about one month. With the free requests the cost is (4,000 to 5,900) x 1.50 / 1,000 = 6 to 9 USD. Without the free requests the correct range is 13.50 to 16.35 USD.

### Weakest part of the recommendation

- All success rates come from one benchmark. ScrapeOps sells a residential proxy, and its own product is first in the residential list. The page does not state the tested Redfin page type. The `gis-csv` endpoint and the listing page can give different rates.
- The rates are a 30-day average. Redfin can change its protection at any time. A 94% rate today does not guarantee the rate on the trigger date.
- The cost estimate counts successful requests only. Bright Data bills only success, so retries are free there. Zyte bills by the page type and the rendering, so a browser render can raise the cost.
- The fallback depends on undocumented Redfin endpoints. The terms risk stays. The report states this risk.

### Effect on the recommendation

The corrected facts do not change the recommendation. The recommendation stays correct.
