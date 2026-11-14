# Egress research: protect the reputation of the home IP address

- Date: 2026-11-14
- Scope: research only. This report changes no code and no container.
- Method: I read the repository code. I read vendor documentation and price pages. I measured DNS records from this computer.
- Each estimate has the label "Estimate". Each fact has a source in section 9.

## 1. Summary

1. The current scraper sends all scrape traffic from the home IP address. The code has no proxy setting.
2. The scheduler notes record about 29,000 failed scrapes in October 2026 and a continuous Redfin block of the home IP address.
3. Redfin, Zillow and Realtor.com all use Amazon CloudFront. Homes.com uses Akamai. Amazon.com resolved to an Akamai edge from this network.
4. I did not find a primary source that proves how the Redfin and Zillow blocks caused the Amazon restrictions. The owner's timeline is the best evidence.
5. Recommendation: send all scrape requests through a pay-as-you-go unblocker API. Add a firewall in the scraper container that drops all other outbound traffic.
6. Fallback: a rotating residential proxy with the current Patchright browser, behind the same firewall.
7. Estimate of the monthly cost for the recommendation: 0 to 30 USD. This is less than the 50 USD budget.
8. A three-part test proves that the home IP address sends no scrape traffic. See section 6.

## 2. Facts from the code

| Fact | Source file |
|---|---|
| The browser starts with no `proxy` argument. No file contains a proxy setting. | `scout/scraper/app/browser.py`, `scout/docker-compose.yml` |
| The scraper container uses the default Docker network. No VPN container exists. | `scout/docker-compose.yml` |
| The browser is Patchright 1.49.0 Chromium. It runs with a display on Xvfb. | `scout/scraper/requirements.txt`, `browser.py` |
| The code sets a constant user agent string: Chrome 124 on Linux. Playwright 1.49 ships Chromium 131. | `browser.py`, Playwright release notes |
| The Redfin adapter calls Redfin internal endpoints from the page: `location-autocomplete`, `gis-csv`, `gis`, and two `home/details` endpoints. | `scout/scraper/app/sites/redfin.py` |
| One `gis-csv` request returns a maximum of 350 rows. The code permits a maximum of 24 such requests for each region. | `redfin.py` (`CSV_CAP`, `MAX_FETCHES`) |
| The adapter detects block pages by the text of the CloudFront error page. Its error message says that Redfin rate-limits the IP address. | `redfin.py` (`is_blocked`, `_is_block_html`, `_region`) |
| The Zillow adapter expects a PerimeterX "Press & Hold" challenge. A person solves it through noVNC. | `scout/scraper/app/sites/zillow.py`, `relay.py` |
| The scheduler runs one job each 45 seconds, all day and all night. | `scout/backend/app/scheduler.py` (`TICK`) |
| A scheduler comment records the October 2026 incident: about 10 Redfin cities continued to request the block page, and 29,000 scrapes failed. | `scheduler.py`, lines 36 to 38 |
| No code contacts an Amazon host. | Search of `scout/backend/app` and `scout/scraper/app` |

Two more observations:

- I assume that Patchright 1.49.0 uses the same Chromium build as Playwright 1.49. If so, the user agent (Chrome 124) does not agree with the real engine (Chromium 131). A detection system can use this difference as a bot signal.
- The CAPTCHA relay is open to the public tunnel through a secret path. The compose file holds a default value for that secret in a tracked file. The recommended design removes this relay.

## 3. Answers to the questions

### Q1. Why can a home IP address get restrictions at Amazon and other sites?

Documented facts:

1. A home normally has one public IPv4 address. All devices and all containers share it. A site that blocks the address blocks each person in the home.
2. Bot-detection systems give a score to each request. The score uses the IP address, the browser fingerprint, the request rate and the behavior.
3. The Scout scraper sent automated traffic for 24 hours each day from one address. It continued to send requests during blocks. The scheduler comment says that this kept the address blocked.
4. Detection vendors keep reputation data across their customers. See Q2.
5. Redfin, Zillow and Realtor.com are on Amazon CloudFront. AWS WAF offers customers an IP reputation list that AWS bases on "Amazon internal threat intelligence" (AWS WAF documentation).

What I did not find:

- I did not find a source that says Amazon retail uses the AWS WAF reputation list.
- I did not find a source that says a block at Redfin or Zillow adds an address to an Amazon list.
- I did not find the type of the Amazon restriction (CAPTCHA, error page, or account lock). The owner can supply this.

Conclusion: the mechanism is not proven. The timeline supports the cause. The restrictions stopped after the Scout containers stopped on 2026-11-03. Three paths are possible, and I could not confirm one of them:

- Path A: Amazon threat intelligence connected the address to bot traffic on CloudFront sites.
- Path B: Akamai Client Reputation gave the address a "web scraper" score. Amazon.com and Homes.com resolved to Akamai.
- Path C: a commercial IP reputation feed listed the address, and Amazon and other sites use that feed.

### Q2. Which vendors do the sites use? Do the vendors share IP reputation?

| Site | CDN (DNS measured 2026-11-14) | Bot detection | Confidence |
|---|---|---|---|
| Redfin | Amazon CloudFront | AWS WAF on CloudFront. The code detects the CloudFront block page. Some vendor blogs say Cloudflare or PerimeterX. DNS does not support the Cloudflare claim. | Medium |
| Zillow | Amazon CloudFront | PerimeterX, now HUMAN Security. The code detects `px-captcha`. Vendor tests agree. | High |
| Realtor.com | Amazon CloudFront | Kasada, by vendor reports. One vendor says PerimeterX. No primary source found. | Low to medium |
| Homes.com | Akamai (`edgekey.net`) | Akamai Bot Manager, by vendor reports. No primary source found. | Medium |
| Amazon.com | Akamai edge from this network | Amazon's own systems. Vendor blogs say AWS WAF. No Amazon documentation found. | Low |

Do the vendors share reputation between customers?

| Vendor | Answer | Source type |
|---|---|---|
| AWS WAF | Yes, in one direction. AWS supplies one managed IP reputation list to all customers that enable it. AWS says the list uses Amazon threat intelligence and MadPot. I did not find whether customer blocks feed the list. | AWS documentation |
| HUMAN (PerimeterX) | Yes. HUMAN says that a detection at one customer protects all customers. | HUMAN blog, read through a search summary |
| Akamai | Yes. Client Reputation scores an address from behavior across the Akamai network. One category is "web scrapers". | Akamai lookup page |
| Kasada | Not confirmed. Kasada says it sends new detections to all customers. I did not find a statement about shared IP reputation. | Kasada pages, third-party listings |

AWS WAF also has an "Anonymous IP list". It blocks VPNs, proxies, Tor nodes and hosting providers. The hosting provider list does not include AWS addresses. A site must enable each list. I did not find which lists Redfin enables.

### Q3. Can NZBGet, Sonarr, Radarr, Bazarr or Plex cause the restrictions?

Short answer: this is improbable. I could not prove it from this computer.

- NZBGet downloads from a Usenet provider over NNTP. This is client-to-server traffic. It is not peer-to-peer. Web sites cannot see it.
- Sonarr and Radarr call indexer APIs and metadata APIs. The request volume is low.
- Bazarr calls subtitle providers. A subtitle provider can limit an address, but that limit applies to that provider.
- Plex contacts plex.tv and its clients. It does not scrape.
- None of these applications contacts Redfin, Zillow or Amazon as a scraper.

The timeline is the best evidence. I assume that the media applications continued to run after 2026-11-03. The restrictions stopped when only the Scout containers stopped. The owner can confirm this assumption.

Two conditions change the answer:

- A torrent client on the same address shows the address to public peers. Some reputation feeds record this. The host list does not include a torrent client.
- An infected device on the home network can send bad traffic. The reputation tools in Q4 help to find this.

### Q4. How can the owner check the reputation? How can the owner get a new address?

Check the reputation. Do each check from a device on the home network:

| Tool | What it shows |
|---|---|
| Akamai Client Reputation lookup | Shows if Akamai holds a bad risk score for the address. It has a form to ask for a review. Akamai says it replies in 2 business days. |
| Spamhaus checker (`check.spamhaus.org`) | A PBL listing is normal for a home address. An XBL or CSS listing shows a problem. |
| AbuseIPDB | Community abuse reports and a confidence score from 0 to 100. |
| IPQualityScore IP lookup | A fraud score, with bot and proxy flags. |
| Scamalytics | A fraud score. |
| Cisco Talos reputation center | Good, neutral or poor web and mail reputation. |

Do this practical test also:

1. Open amazon.com, google.com, redfin.com and zillow.com in a private browser window on home Wi-Fi.
2. Open the same sites on a phone that uses mobile data.
3. Compare the results. A CAPTCHA only on home Wi-Fi shows that the address still has a bad score.

I did not find a public lookup tool for the AWS reputation list or for HUMAN.

Get a new address:

1. Find the address type first. Look at the WAN address in the router.
2. If the WAN address is in `100.64.0.0/10`, the ISP uses carrier-grade NAT. Other customers share the public address. The owner cannot change it alone.
3. Disconnect the power from the modem and the router. A short stop usually keeps the same address. A stop that is longer than the DHCP lease can give a new address.
4. Change the WAN MAC address in the router, then restart the modem. Cable ISPs that use DHCP usually give a new address to a new MAC address.
5. Ask the ISP for a new address if steps 3 and 4 fail.

Notes:

- I did not find the name of the owner's ISP in the repository. The behavior is different for each ISP.
- A new address needs no DNS change. Cloudflare Tunnel makes an outbound connection, so it works from each address.
- The Amazon restrictions stopped already. Check the reputation first. Change the address only if the checks still show a bad score.
- A new address does not help if the scraper starts again from home. Complete the design in section 6 first.

### Q5. Compare the egress options

| Option | Exit address type | Chance to pass Redfin and Zillow | Complexity | Fit |
|---|---|---|---|---|
| A. VPN container (gluetun plus a VPN service) | Shared VPN address in a datacenter | Low. AWS WAF and HUMAN can list VPN addresses. Not tested. | 4 containers. gluetun has a kill switch. | Weak |
| B. VPS as a WireGuard exit | One datacenter address | Low to medium. Hosting ranges are on block lists. An AWS address is not on the AWS hosting list. Not tested. | A second host to maintain. | Weak |
| C. Datacenter proxies | Many datacenter addresses | Low for Zillow, by vendor reports. | Low. | Weak |
| D. ISP (static residential) proxies | Static addresses that an ISP registers | Medium. Not tested. A static address can get the same block as the home address. | Low. Needs the browser. | Possible |
| E. Rotating residential proxies | Home addresses of other persons | Medium to high. One benchmark shows 10% to 79% for Redfin and 72% to 99% for Zillow. | Medium. Needs the browser and the CAPTCHA relay. | Possible (fallback) |
| F. Unblocker API | The vendor selects the address and solves the challenge | High, by vendor claims. The owner pays only for successful requests. | Lowest. No browser, no Xvfb, no noVNC. | Strong |
| G. Off-site scraper service (Apify actors) | The service's addresses | High, by the actor's stated 99% run success. | Low. | Possible, but the cost is too high for daily full refresh |
| H. Own scraper on a VPS | Datacenter address | Low without a proxy. It needs option D, E or F also. | Highest. Two hosts. | Weak |
| I. Cloudflare Browser Rendering | Cloudflare addresses | Not viable. Cloudflare says these requests always identify as bot traffic. | Low. | Not viable |

Notes on the comparison:

- Options A, B and C are cheap, but their addresses are the type that the target sites block first.
- Options D and E keep the heavy browser container. They also keep the manual CAPTCHA work for Zillow.
- Option F removes the browser. The scraper container becomes plain Python code. This agrees with the owner's aim for a less complicated system.
- Option F fits the Redfin `gis-csv` endpoint well. One request can return 350 listings. A price for each request is then very low for each listing.
- Option G charges for each listing. Change tracking needs frequent full refresh, so the cost grows quickly. See Q6.
- A residential proxy network sends traffic through the devices of other persons. Vendors say that those persons agreed. I did not examine this.
- A licensed listing data API sends no scrape traffic at all. A different research topic covers that option.

Terms of use: the Redfin terms prohibit automated crawl and automated query of the service. The Zillow terms page did not load in my tool, so I did not read it. An egress design protects the home address. It does not change these terms.

### Q6. Current prices

Prices are from vendor pages on 2026-11-14, unless the table says a different source.

| Option | Vendor and plan | Price | Price for each 1,000 requests |
|---|---|---|---|
| A. VPN | Mullvad | 5 EUR each month | No request charge |
| A. VPN | gluetun software | Free (MIT license) | Not applicable |
| B. VPS | AWS Lightsail, 0.5 GB RAM, public IPv4, 1 TB transfer | 5 USD each month | No request charge |
| B. VPS | Hetzner CX23 | 3.99 to 5.49 EUR each month, plus 0.50 EUR for IPv4. Third-party trackers disagree. Not confirmed on hetzner.com. | No request charge |
| C. Datacenter proxies | Webshare free plan: 10 proxies, 1 GB each month | 0 USD | No request charge |
| C. Datacenter proxies | Webshare: 100 proxies, 250 GB | 2.99 USD each month | No request charge |
| C. Datacenter proxies | IPRoyal | From 1.39 USD for each proxy | No request charge |
| D. ISP proxies | Webshare static residential: 20 proxies | 6 USD each month (0.30 USD for each proxy) | No request charge |
| D. ISP proxies | IPRoyal | From 1.80 USD for each proxy | No request charge |
| E. Residential | Decodo pay-as-you-go | 4.00 USD for each GB | Estimate: 0.60 USD at 0.15 MB for each request |
| E. Residential | Decodo 3 GB plan | 11.25 USD each month (3.75 USD for each GB) | Estimate: 0.56 USD at 0.15 MB for each request |
| E. Residential | IPRoyal, 1 GB, traffic does not expire | 7.35 USD for each GB | Estimate: 1.10 USD at 0.15 MB for each request |
| E. Residential | Webshare, 1 GB plan | 3.50 USD for each GB | Estimate: 0.53 USD at 0.15 MB for each request |
| F. Unblocker | Bright Data Web Unlocker, free tier | 0 USD for 5,000 requests each month | 0 USD |
| F. Unblocker | Bright Data Web Unlocker, pay-as-you-go | Pay only for successful requests | 1.50 USD |
| F. Unblocker | Zyte API, pay-as-you-go, HTTP request | 5 USD free credit at the start | 0.13 to 1.27 USD. The site tier sets the price. |
| F. Unblocker | Zyte API, pay-as-you-go, browser request | Same account | 1.01 to 16.08 USD |
| F. Unblocker | Decodo Web Scraping API, 19 USD plan | 19 USD each month for 38,000 pages | About 0.50 USD (calculated from the plan) |
| F. Unblocker | ScraperAPI Hobby plan. FLAG: uses the full budget. | 49 USD each month for 100,000 credits | 0.49 USD for a 1-credit page. Estimate: 5.39 USD for a PerimeterX site at 11 credits. |
| G. Off-site service | Apify Free plan | 5 USD of platform credit each month | See the next rows |
| G. Off-site service | Apify actor `tri_angle/real-estate-aggregator` (Zillow, Realtor.com, Redfin), Free plan rate | 0.0012 USD for each run | 2.00 USD for each 1,000 listings |
| G. Off-site service | Apify actor `maxcopell/zillow-scraper` | Not applicable | About 2 USD for each 1,000 results. The page shows more than one number. |
| H. Own scraper on a VPS | Option B price plus option D, E or F | 5 USD each month plus the proxy cost | Same as D, E or F |

Notes:

- A residential proxy charges for data, not for requests. The estimate uses 0.15 MB for each HTTP request. A full browser page load can use 3 MB. Estimate: 12 USD for each 1,000 full page loads at 4 USD for each GB.
- I did not find the Zyte tier for Redfin or Zillow. The Zyte dashboard shows it for each site.
- I did not get the Vultr price page. The server refused my tool.
- Apify residential proxy data costs 8 USD for each GB on the Free and Starter plans. Actor prices can include or exclude this. Check each actor.

### Q7. Which target sites block datacenter IP addresses?

| Site | Finding | Evidence |
|---|---|---|
| Zillow | Blocks or challenges datacenter addresses. | Vendor tests report a PerimeterX challenge for datacenter requests. My fetch from a cloud server got HTTP 403. |
| Redfin | Probably blocks plain clients from datacenter addresses. | My fetch of a Redfin search page from a cloud server got HTTP 403. The Redfin terms page loaded. AWS WAF has a hosting provider block list, but I did not find if Redfin enables it. |
| Realtor.com | Reported to block without residential addresses. | One Apify actor page says that runs fail without a residential proxy. A second vendor report says that residential addresses also got blocks. I did not confirm that source page. My tool could not test this site. |
| Homes.com | Reported to block datacenter ranges. | Vendor claim about Akamai sites in general. My fetch from a cloud server got HTTP 403. |
| Amazon.com | Not a Scout target. Vendor blogs report CAPTCHA pages for datacenter addresses. | Vendor blogs only. |

Limit of my test: the fetch tool is not a browser. A 403 result can come from the client fingerprint and not only from the address type. Treat my test as weak evidence.

## 4. Fit for this app

The app has two users. It needs listings for one Utah region and the Boise area. The budget is about 50 USD each month.

Estimate of the request volume (not measured):

1. About 12 Redfin regions cover the areas. These are Salt Lake County, Davis County, Lehi, about 6 cities in south Weber County, Boise and southeast Boise.
2. One refresh of one region needs a maximum of 25 requests. The code limit is 24 `gis-csv` requests plus 1 region lookup.
3. One refresh each day gives a maximum of 300 requests each day. That is about 9,000 requests each month.
4. Detail data needs 1 to 3 requests for each new listing. Estimate: 3,000 to 5,000 new listings each month.
5. Estimate of the total: 12,000 to 24,000 requests each month.

Estimate of the monthly cost:

| Option | Calculation | Estimate each month |
|---|---|---|
| F. Bright Data Web Unlocker | 12,000 to 24,000 requests, less 5,000 free requests, at 1.50 USD for each 1,000 | 10 to 29 USD |
| F. Zyte API, HTTP | 12,000 to 24,000 requests at 0.13 to 1.27 USD for each 1,000 | 2 to 30 USD |
| E. Decodo residential | 2 to 5 GB at 4 USD for each GB | 8 to 20 USD |
| D. Webshare ISP proxies | 20 static proxies | 6 USD |
| A. Mullvad VPN | Flat price | 5 EUR |
| G. Apify actor, full refresh each day | 10,000 listings each day at 2 USD for each 1,000. FLAG: more than the budget. | About 600 USD |
| G. Apify actor, full refresh each week | About 43,000 listings each month. FLAG: more than the budget. | About 87 USD |

The first load of about 10,000 active listings costs more. Estimate: 15 to 45 USD one time with option F.

## 5. Recommendation

**Primary: option F, an unblocker API on a pay-as-you-go plan.**

Reasons:

1. The home IP address contacts only the vendor. It sends no request to a target site.
2. The scraper container needs no Chromium, no Xvfb, no noVNC and no CAPTCHA relay.
3. The owner pays only for successful requests at Bright Data. A block costs nothing.
4. The estimate of the cost is 0 to 30 USD each month.
5. The Redfin `gis-csv` endpoint returns 350 listings for each request. This keeps the cost for each listing low.

First candidate: Bright Data Web Unlocker. It has 5,000 free requests each month and a clear price. Second candidate: Zyte API.

Necessary check before the build: use the free tier to send about 50 requests to the Redfin `gis-csv` endpoint and to one Zillow search page. I did not test these endpoints through an unblocker.

**Fallback: option E, a rotating residential proxy with the current Patchright browser.**

Use the fallback if the unblocker cannot get the Redfin endpoints. The fallback uses the current adapters again. It keeps the browser and the CAPTCHA relay. Use Decodo pay-as-you-go at 4 USD for each GB, or IPRoyal traffic that does not expire. Block images, ads and trackers in the browser to decrease data use.

Do not use options A, B or C as the only egress. Their addresses are the type that these sites block first.

## 6. Recommended design: the home IP address sends no scrape traffic

Three containers stay: app (UI and API), database, scraper.

Design rules:

1. The scraper container has one module that contacts target sites. Name it the egress gate.
2. The egress gate sends each request to the unblocker's proxy endpoint. The endpoint uses a port that is not 80 and not 443.
3. No other module in the scraper container opens a connection to a public host.
4. The scraper container starts a firewall before the application starts. The default rule for outbound traffic is "drop".
5. The firewall permits only loopback, the Docker network, and TCP to the proxy port. It drops all IPv6 outbound traffic.
6. Target sites use ports 80 and 443 only. The firewall drops those ports, so a direct request to a target site cannot leave the container.
7. Before each batch, the scraper gets its exit address through the egress gate. It compares the exit address with the home address.
8. If the two addresses are equal, or if the check fails, the scraper stops the batch. It writes an error.
9. The app container records the home address each hour from a neutral echo service. The scraper reads this value from the database.
10. Each scrape run row stores the exit address and the vendor name.
11. The scheduler keeps the rate limits and the block cooldown. This controls the cost.

Source classes:

| Class | Examples | Path |
|---|---|---|
| Sites with bot protection | Redfin, Zillow, Realtor.com, Homes.com, event aggregator pages | Egress gate only |
| Public APIs with a key or a usage policy | Overpass, Nominatim, recreation.gov, Census, Open-Meteo, Google News RSS | Direct from the app container, at a low rate |

Listing photos: the `listings` table stores `thumbnail_url`. If the UI loads this URL directly, each phone on home Wi-Fi requests images from the listing site's CDN. Estimate: this is low risk, because it is normal image traffic. For a strict rule, download each thumbnail one time through the egress gate and serve it from the app.

Firewall sketch for the scraper entrypoint. This sketch is not tested. The container needs the `NET_ADMIN` capability.

```sh
# Egress guard: drop all outbound traffic except the Docker network and the proxy port.
iptables  -P OUTPUT DROP
ip6tables -P OUTPUT DROP
iptables  -A OUTPUT -o lo -j ACCEPT
iptables  -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables  -A OUTPUT -d "$DOCKER_SUBNET" -j ACCEPT
iptables  -A OUTPUT -p tcp --dport "$EGRESS_PORT" -j ACCEPT
iptables  -A OUTPUT -j DROP
```

The proxy interface of an unblocker replaces the site's TLS certificate with the vendor's certificate. The scraper must trust the vendor's CA certificate for the egress gate only. The vendor's setup page gives the host, the port and the certificate.

### Test that proves the design

Use neutral hosts for the tests. Do not use a target site for a negative test.

Part A: a direct request must fail.

1. Run `docker exec scraper curl -m 10 -sS https://api.ipify.org`.
2. Run `docker exec scraper curl -m 10 -sS http://example.com`.
3. Pass condition: each command fails with a timeout.

Part B: the exit address must not be the home address.

1. Run `docker exec scraper curl -m 30 -sS -x "$EGRESS_PROXY" https://api.ipify.org`. This prints the exit address.
2. Run `docker exec app curl -m 10 -sS https://api.ipify.org`. This prints the home address.
3. Pass condition: the two addresses are different.

Part C: no packet leaves the scraper container outside the permitted path.

1. Start a full scrape run.
2. On the Unraid host, run `tcpdump -n -i <docker bridge> "src host <scraper address> and not dst net <docker subnet> and not tcp port <proxy port>"`.
3. Stop the capture when the run is complete.
4. Run `docker exec scraper iptables -L OUTPUT -v -n -x`.
5. Pass condition: `tcpdump` captured 0 packets.
6. Pass condition: the final DROP rule shows 0 packets. A count above 0 shows a leak attempt that the firewall stopped. Find and correct that code.

Part D: the system fails closed.

1. Set a wrong proxy password.
2. Start a scrape run.
3. Pass condition: each job fails with an error, and Part C still passes.

Continuous check: run this query each day. The result must be 0.

```sql
SELECT count(*) FROM scrape_runs r
JOIN home_ip_log h ON r.started_at >= h.seen_from AND r.started_at < h.seen_to
WHERE r.egress_ip = h.ip;
```

The table names in the query are examples. The rebuild defines the real names.

## 7. Notes for the fallback design

1. Give the proxy to the browser with the `proxy` argument of `launch_persistent_context`.
2. Keep the same firewall. Set `EGRESS_PORT` to the proxy port.
3. The firewall drops UDP, so WebRTC and QUIC cannot leak the home address.
4. Remove the fixed Chrome 124 user agent. Let the browser send its real version.
5. Block images, fonts, ads and trackers with request interception. This decreases the data cost.
6. Run the same test (Part A to Part D).

## 8. Open questions

1. What type of restriction did Amazon show (CAPTCHA, error page, or account lock)? On which devices?
2. Did the media applications continue to run after 2026-11-03?
3. Which ISP does the owner use? Is the address dynamic, static or behind carrier-grade NAT?
4. Does an unblocker API return the Redfin `gis-csv` and `home/details` endpoints correctly? Test with the free tier.
5. Which Zyte tier applies to Redfin and Zillow?
6. Does Redfin enable the AWS hosting provider list or the AWS reputation list? I did not find this.
7. Does a licensed listing data API cover the areas at a lower risk? A different research topic covers this.
8. This Claude session lists a Zillow connector for the owner's account. I did not use it. A different topic can examine it as a no-scrape source.

## 9. Sources

Repository files:

- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/browser.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/sites/redfin.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/sites/zillow.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/app/relay.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/scraper/requirements.txt`
- `/Users/jason/Downloads/Code/scout-guide/scout/backend/app/scheduler.py`
- `/Users/jason/Downloads/Code/scout-guide/scout/docker-compose.yml`

Measurements on 2026-11-14:

- DNS: `www.redfin.com` resolved to `prod.frontdoor.rdfn.net`, then to `52.85.129.x`. `www.zillow.com` resolved to `3.163.158.x`. `www.realtor.com` resolved to `rdc-router-prod-v2.rdc.moveaws.com`, then to `52.85.129.x`.
- The AWS range file lists `52.84.0.0/15` and `3.160.0.0/14` as CLOUDFRONT: https://ip-ranges.amazonaws.com/ip-ranges.json
- DNS: `www.homes.com` and `www.amazon.com` resolved to `edgekey.net` and `akamaiedge.net` names.
- Fetch test from a cloud server (not the home address): Redfin, Zillow and Homes.com search pages returned HTTP 403.

Bot detection and reputation:

- AWS WAF IP reputation rule groups: https://docs.aws.amazon.com/waf/latest/developerguide/aws-managed-rule-groups-ip-rep.html
- AWS WAF pricing (Bot Control): https://aws.amazon.com/waf/pricing/
- Akamai Client Reputation lookup: https://www.akamai.com/clientrep-lookup
- HUMAN network effect: https://www.humansecurity.com/learn/blog/humans-guide-to-the-digital-galaxy-2nd-edition-network-effect
- HUMAN platform: https://humansecurity.com/platform/
- Kasada product page: https://www.kasada.io/product/
- Zillow and Realtor.com vendor test: https://use-apify.com/blog/real-estate-scraping-zillow-realtor
- Zillow benchmark: https://scrapeops.io/websites/zillow/
- Redfin benchmark: https://scrapeops.io/websites/redfin/
- Realtor.com actor that states Kasada: https://apify.com/xtracto/realtor-all-in-one-scraper.md
- Homes.com and Akamai (vendor): https://automatio.ai/how-to-scrape/homes-com
- Playwright release notes (Chromium 131 in version 1.49): https://playwright.dev/python/docs/release-notes
- Cloudflare Browser Rendering FAQ: https://developers.cloudflare.com/browser-rendering/faq/

Terms of use:

- Redfin terms of use, section 2.3.5: https://www.redfin.com/about/terms-of-use
- Zillow terms of use (not read, HTTP 403): https://www.zillow.com/z/corp/terms/

Reputation tools and address change:

- Spamhaus checker: https://check.spamhaus.org/
- AbuseIPDB: https://www.abuseipdb.com/
- IPQualityScore lookup: https://www.ipqualityscore.com/free-ip-lookup-proxy-vpn-test
- Scamalytics: https://scamalytics.com/ip
- Cisco Talos: https://talosintelligence.com/reputation_center
- New address by MAC change (Spectrum example): https://www.jeffgeerling.com/blog/2022/getting-new-ip-address-dhcp-spectrum-internet/
- New address, general: https://www.computerhope.com/issues/ch000784.htm

Prices:

- Mullvad: https://mullvad.net/en/pricing
- gluetun: https://github.com/qdm12/gluetun
- gluetun, connect a container: https://github.com/qdm12/gluetun-wiki/blob/main/setup/connect-a-container-to-gluetun.md
- AWS Lightsail: https://aws.amazon.com/lightsail/pricing/
- Hetzner (third-party trackers): https://trackvps.com/hetzner-cloud-pricing and https://vpsfor.dev/posts/hetzner-cx22-vs-cx23-2026/
- Webshare: https://www.webshare.io/pricing
- Webshare static residential: https://www.webshare.io/static-residential-proxy
- IPRoyal: https://iproyal.com/pricing/residential-proxies/
- Decodo residential: https://decodo.com/proxies/residential-proxies/pricing
- Decodo Web Scraping API: https://decodo.com/scraping/web/pricing
- Bright Data Web Unlocker price: https://brightdata.com/pricing/web-unlocker
- Bright Data Web Unlocker documentation: https://docs.brightdata.com/scraping-automation/web-unlocker/introduction
- Bright Data first request (proxy host, port, certificate): https://docs.brightdata.com/scraping-automation/web-unlocker/send-your-first-request
- Zyte API: https://www.zyte.com/pricing/
- ScraperAPI: https://www.scraperapi.com/pricing/
- Apify platform: https://apify.com/pricing
- Apify real estate aggregator actor: https://apify.com/tri_angle/real-estate-aggregator
- Apify Zillow actor: https://apify.com/maxcopell/zillow-scraper
- Docker Compose networks (`internal`): https://docs.docker.com/reference/compose-file/networks/

## Verification

- Date: 2026-11-14
- Method: a second agent tried to prove each claim wrong. It read the repository files. It opened each primary source. It measured DNS again from this computer.
- Limit: the web search tool was not available for this check. The search budget of the workflow was used. All evidence comes from direct reads of primary pages and from local measurement.
- Result: 9 claims confirmed, 1 claim corrected, 0 claims refuted. The recommendation stays valid with the amendments below.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | The browser starts with no proxy argument. No repository file has a proxy or VPN setting. All scrape traffic exits from the home IP address. | Confirmed | `scout/scraper/app/browser.py`, lines 77 to 87. `scout/docker-compose.yml`. A search of all tracked files found the word "proxy" only for the Caddy reverse proxy and the CAPTCHA relay. |
| 2 | A scheduler comment records about 10 Redfin cities, 29,000 failed scrapes and a continuous block in October 2026. | Confirmed | `scout/backend/app/scheduler.py`, lines 36 to 38. Commit `06f8ae4` (2026-10-28) added the lane cooldown. |
| 3 | Redfin, Zillow and Realtor.com resolved to CloudFront. Homes.com and Amazon.com resolved to Akamai edge names. | Corrected | https://d7uri8nf7uskq.cloudfront.net/tools/list-cloudfront-ips and DNS measurement. See the correction below. |
| 4 | AWS WAF has a reputation list from Amazon internal threat intelligence and an anonymous IP list. The hosting list excludes AWS addresses. No source connects the lists to Amazon retail or to Redfin. | Confirmed | https://docs.aws.amazon.com/waf/latest/developerguide/aws-managed-rule-groups-ip-rep.html and https://www.aboutamazon.com/news/aws/amazon-madpot-stops-cybersecurity-crime |
| 5 | Akamai Client Reputation scores an address from behavior across the Akamai network. One category is web scrapers. A public lookup and a review form exist. | Confirmed | https://www.akamai.com/clientrep-lookup |
| 6 | Bright Data Web Unlocker has 5,000 free requests each month and costs 1.50 USD for each 1,000 requests. The owner pays only for successful requests. | Confirmed, with conditions | https://brightdata.com/pricing/web-unlocker and https://docs.brightdata.com/general/account/billing-and-pricing/free-tier.md and https://docs.brightdata.com/scraping-automation/web-unlocker/features |
| 7 | Zyte API costs 0.13 to 1.27 USD (HTTP) and 1.01 to 16.08 USD (browser) for each 1,000 responses. It has no minimum spend. | Confirmed | https://www.zyte.com/pricing/ and https://docs.zyte.com/zyte-api/pricing.html |
| 8 | Decodo residential proxies cost 4.00 USD for each GB on pay-as-you-go and 11.25 USD each month for 3 GB. | Confirmed | https://decodo.com/proxies/residential-proxies/pricing |
| 9 | The Apify aggregator actor costs 2.00 USD for each 1,000 listings at the Free plan rate. A full refresh each day costs about 600 USD each month. | Confirmed | https://apify.com/tri_angle/real-estate-aggregator |
| 10 | The Redfin terms prohibit automated crawl and automated query (section 2.3.5). | Confirmed | https://www.redfin.com/about/terms-of-use |

### Correction for claim 3

- Redfin: `www.redfin.com` resolved to `52.85.129.x`. The CloudFront list contains `52.84.0.0/15`. The reverse DNS name ends in `r.cloudfront.net`. Confirmed.
- Zillow: `www.zillow.com` resolved to `3.163.189.x`. The CloudFront list contains `3.160.0.0/14`. Confirmed. The last octets are different from the report, but the range is the same.
- Realtor.com: resolved to `52.85.129.x` through `rdc-router-prod-v2.rdc.moveaws.com`. Confirmed.
- Homes.com: resolved to `edgekey.net` and `akamaiedge.net` names. Confirmed.
- Amazon.com: the report is not complete. Amazon.com uses more than one CDN.
  - The local resolver and Cloudflare DNS-over-HTTPS returned `cf.47cf2c8c9-frontier.amazon.com` at `99.86.99.215`. The CloudFront list contains `99.86.0.0/16`. The reverse DNS name ends in `r.cloudfront.net`.
  - Google DNS-over-HTTPS returned `www.amazon.com.edgekey.net` and `e15316.dsca.akamaiedge.net` at the same time.
- Effect: section 3 uses the Akamai result as support for "Path B". That support is weaker. Amazon.com also reaches users through CloudFront. The mechanism stays not proven. The egress design does not change.

### Notes for the confirmed claims

Claim 1:

- The last sentence is an inference. The repository cannot show a VPN on the Unraid host or on the router. The owner's report of restrictions on the home address agrees with the inference.

Claim 4:

- The AWS page says that the reputation list comes "from various sources, including MadPot". The MadPot article describes honeypot sensors. It does not say that customer WAF blocks supply the list. It does not name the Amazon retail store. This makes "Path A" less probable, but it does not disprove it.

Claim 6:

- The price page shows "Free Tier: 5K requests per month" and "Pay as you go: $1.5 per 1K requests" with "Pay only for success".
- The free tier page says "5,000 free credits per month". One pool supplies Web Unlocker API, SERP API, Web Scraper API, Scraper Studio and Browser API. One Web Unlocker request uses one credit. No credit card is necessary.
- The free tier excludes the proxy products (datacenter, ISP, residential). I did not confirm that Web Unlocker requests through native proxy access use the free credits. Check this in the first test.
- With no funds on the account, requests return an error after the credits end. The page calls this "a hard stop". The scraper must treat this error as a failed job.
- Condition: if the zone enables "Custom Headers & Cookies", Bright Data bills 100% of the requests, successful and failed. Do not enable this feature unless the Redfin endpoints need it.
- The documentation says that premium domains are deprecated for customers who registered after 2026-05-20. A new account then has no premium domain surcharge. I could not read the old premium domain list.
- Bright Data has a page "Target API endpoints". It says that a direct request to a site API works "in most cases" and that some endpoints can be blocked. This agrees with the necessary check in section 5.
- The example on the "send your first request" page showed `brd.superproxy.io` with port 44445 in my read. Take the host and the port from the zone setup page. The design needs only a port that is not 80 and not 443.
- I did not confirm that Bright Data accepts a personal account for Web Unlocker. Its index page says that residential proxies need a KYC-verified business account.

Claim 7:

- Zyte bills only successful responses. The pay-as-you-go plan has no commitment and a default spend limit of 100 USD each month. The free credit is 5 USD for the first billing month.
- Zyte proxy mode uses `api.zyte.com:8011`. This port agrees with the firewall design.

Claim 8:

- The Decodo prices exclude VAT. Pay-as-you-go needs a wallet payment of one GB at a time.

Claim 9:

- The page shows 0.002 USD for each listing and 0.0012 USD for each actor start on the Free plan. The lowest rate on the page is 1.50 USD for each 1,000 listings. Estimate: 300,000 listings each month cost 450 to 600 USD. Both values are more than the budget.

Claim 10:

- The terms page says that Redfin updated the terms on 2025-09-29. Section 2.9.4 also prohibits scraping of MLS data. The owner must decide if he accepts this.

### Effect on the recommendation

The recommendation (option F with a default-drop firewall and an exit address check) stays valid. No corrected fact changes the cost estimate or the design. Apply these amendments:

1. Firewall and DNS. The firewall sketch can stop DNS for the proxy host name. The Docker DNS server in the container sends its upstream queries from the network namespace of the container, unless the host resolver is a loopback address. Source: https://raw.githubusercontent.com/moby/moby/v27.3.1/libnetwork/resolver.go (`dialExtDNS`). The sketch drops these queries. Add one rule that permits UDP and TCP port 53 to the upstream resolver address only. Add the same exception to the `tcpdump` filter in Part C. This finding is from the source code. It is not tested on the Unraid host.
2. The failure in item 1 is safe. The scraper cannot resolve the proxy host, so each job fails. No request reaches a target site.
3. Billing. Keep "Custom Headers & Cookies" off at Bright Data. If the Redfin endpoints need it, the rule "a block costs nothing" is not true.
4. Free tier. Confirm in the 50-request test that native proxy access uses the free credits. If it does not, use the direct API (`https://api.brightdata.com/request`) for the test only.
5. Exit address check. Each unblocker request can use a different exit address. The check before each batch proves that the proxy path operates. The stored exit address is one sample for the run. It is not the address of each request.
6. Google News RSS has no key and no published usage policy. Section 6 puts it on the direct path. Keep it at one scan each day, or send it through the egress gate.
