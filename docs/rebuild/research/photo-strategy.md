# Research: listing photos (source, block risk, how to show and keep them)

- Date: 2026-11-14.
- Scope: research only. This report changes no code.
- Inputs: `research/realtyapi-test.md`, `research/realtyapi-source.md` section 10, `design/subsystem-listings.md` section 7, `research/egress.md`, `research/photo-screening.md`, `research/mls-official.md`.
- Network rule: this computer uses the home IP address. I sent no request to a Redfin, Zillow, Realtor.com or Homes.com host. This includes the image host `ssl.cdn-redfin.com`.
- Method for the image host: DNS queries through Cloudflare and Google DNS-over-HTTPS, the AWS IP range file, and public scan records on urlscan.io. A urlscan.io scanner loaded the photos, not this computer.
- Each number with the word "estimate" is not measured.

## 1. Short answers to the owner

**Does RealtyAPI hold the photos?** No. RealtyAPI returns only the photo URLs. Each URL points to the Redfin image host `ssl.cdn-redfin.com`. That host runs on Amazon CloudFront. RealtyAPI stores and sends no picture (`realtyapi-source.md` section 10.1, measured in `realtyapi-test.md` section 7).

**Would a download of all photos for 8,174 listings cause blocks?** From the home IP address: probably yes, and it is the traffic pattern that the rebuild must avoid. That is about 229,000 image requests (8,174 x median 28). Normal visitors send far fewer requests to one host. I found no public report of a block on the Redfin image host. I also found no published rate limit. The risk is thus an estimate, not a measured fact.

**Is a bulk download necessary?** No. The design already shows each photo through a Cloudflare Worker on `img.scoutguide.net`. The Worker fetches a photo only when a person or an agent opens it. The home IP address never contacts Redfin. Two users and the agents need about 1,000 photo fetches each day at Redfin (estimate), not 229,000.

**Recommendation:** keep the on-demand Worker proxy. Add a copy to Cloudflare R2 only for favorites and AI candidates. Cost: 0 USD on the Workers Free plan and the R2 free quantity (estimate). Do not copy all photos. Do not use Cloudflare Image Transformations at the start.

## 2. Question 1: which CDN serves `ssl.cdn-redfin.com`, and which bot protection

### 2.1 DNS (measured on 2026-11-14 through DNS-over-HTTPS)

| Item | Value |
|---|---|
| CNAME | `ssl.cdn-redfin.com` points to `prod.cdn-redfin.com` |
| A records | `52.85.129.62`, `.72`, `.86`, `.106` (TTL 60 s) |
| Name servers | `awsdns-*` (Amazon Route 53) for `cdn-redfin.com` and `prod.cdn-redfin.com` |
| Reverse DNS | `server-52-85-129-62.sea90.r.cloudfront.net` (Seattle edge) |
| AWS range file | `52.84.0.0/15` has service `CLOUDFRONT` (file date 2026-11-14) |

Result: Amazon CloudFront serves the image host. This agrees with `egress.md` for `www.redfin.com`.

### 2.2 Response headers (from a cloud scanner, not from the home network)

I did not run a request from a cloud host. No cloud host is available to this run. I read a public urlscan.io record instead. On 2026-11-12, a urlscan.io scanner in the US loaded the page of a third-party real-estate site. That page embeds four Redfin `bigphoto` images.

| Header or value | Result for all 4 images |
|---|---|
| Status | 200, `image/jpeg` |
| `server` | `istio-envoy` (the Redfin origin) |
| `via` | `1.1 <id>.cloudfront.net (CloudFront)` |
| `x-cache` | `Hit from cloudfront` |
| `x-amz-cf-pop` | `IAD55-P8` |
| `cache-control` | `max-age=2592000` (30 days) |
| `access-control-*` | None |
| Size | 157 KB, 205 KB, 477 KB, 614 KB (large size, MLS source 284) |
| TLS certificate | `*.cdn-redfin.com`, Amazon RSA 2048 M01 |

A second scan (2026-11-14, a Weebly page) also loaded a Redfin image from a CloudFront edge in Frankfurt (`fra56`). The tool did not show its headers.

### 2.3 Bot protection

- No response header names a bot product. I saw no `x-amzn-waf-*` header, no HUMAN (PerimeterX) value and no Akamai value.
- AWS WAF can run on a CloudFront distribution. It adds no header to a request that it allows. I thus cannot exclude AWS WAF on the image host.
- An image load in an `<img>` element cannot run a JavaScript challenge. On an image host, the only practical controls are IP rate rules, IP reputation lists and header rules (estimate from how these products work).
- The four images loaded with a third-party page as the referrer. The host thus has no referrer-based hotlink block, at least for cache hits.
- The urlscan.io search found 32 public scans in which third-party pages (Blogger, Weebly and a real-estate site) load `ssl.cdn-redfin.com` images. Other sites use these URLs openly.

Answer: CloudFront. No visible bot product. A WAF with rate rules is possible but not visible.

## 3. Question 2: evidence of rate limits or blocks on the image CDNs

| Evidence | What it says | Strength |
|---|---|---|
| urlscan.io records (section 2) | Third-party pages load Redfin images with HTTP 200, a 30-day cache header and a CloudFront cache hit. | Strong for normal page traffic. Says nothing about bulk volume. |
| `go-redfin-archiver` README | The tool downloads all images of one listing. Redfin returns 403, not 404, for an image that does not exist. The rate-limit note in the README is about the listing page, not the image host. | Medium. Important: a 403 from the image host does not prove a block. |
| PyPI `redfin` 0.2.1 (2026-04-06) | The original library sent `user-agent: redfin`. "Redfin's CDN" now answers that with 403. The page does not name the host. | Medium. A plain bot user agent can cause a 403. |
| Apify actor `themineworks/zillow-photos` | The listing request needs "fresh proxy addresses". Zillow refused one listing in 2 of 4 runs (HTTP 403). The returned photo links "point straight at photos.zillowstatic.com". The user downloads them "with any HTTP client". | Medium. The page request is protected. The image host is not described as protected. |
| Scrapfly guide on image blocks | Some image hosts give 403 to plain HTTP clients. The example is not Redfin or Zillow. | Weak for this question. |
| Project code and `egress.md` | The Redfin search endpoints showed the CloudFront block page. The old scraper got about 29,000 failed scrapes in October 2026. A cloud fetch of Redfin, Zillow and Homes.com search pages got 403. | Strong for search pages. |

What I did not find:

- A GitHub issue or forum post that reports a block on `ssl.cdn-redfin.com` or `photos.zillowstatic.com` after bulk downloads.
- A published rate limit for either image host.

Comparison:

| Item | Search and listing pages | Image CDN |
|---|---|---|
| Protection seen | CloudFront block page (Redfin), PerimeterX challenge (Zillow) | None visible |
| Third-party use | Prohibited by the terms. Vendors need residential proxies. | Third-party sites embed the images openly. |
| Cache | Dynamic | 30-day public cache |
| Risk for 1,000 requests each day from Cloudflare addresses | Not applicable | Low (estimate) |
| Risk for 229,000 requests in a short time from one address | Not applicable | Medium to high (estimate). A per-IP rate rule is the normal WAF control. |

## 4. Question 3: compare four methods

Basis for the numbers:

- 8,174 listings in the price band, median 28 photos: about 229,000 photo URLs (fact from the task).
- New listings in the three areas: about 67 each day (measured, `photo-screening.md` 4.2). In the price band: about 50 each day (estimate, 8,174 / 10,946 x 67).
- Medium photo: 640 x 460 pixels. Its file size is not measured. Estimate: 40 to 90 KB, 65 KB for the calculation.
- Large photo: 4 samples of 157 to 614 KB, mean 363 KB (urlscan.io, a different MLS).
- User views: two users open about 100 to 250 new photos each day (estimate).
- Candidate agent: about 30 listings each day, all medium photos, about 870 photos each day (`photo-screening.md` 11.4 and 10.3).

| Item | (a) Browser loads the Redfin URL | (b) Worker proxy with cache (current design) | (c) Bulk copy of all photos to R2 | (d) R2 copy for favorites and candidates only, plus (b) |
|---|---|---|---|---|
| Requests to Redfin | One for each view on each device. About 100 to 300 each day (estimate). Agents cannot use this path. | One for each cache miss. About 1,000 to 1,200 each day with the agent (estimate). | 229,000 one time (medium only), or 458,000 with both sizes. Then about 1,400 to 2,800 each day for new listings (estimate). | Same as (b). Candidate copies reuse the agent fetch. Favorites add about 30 to 90 requests each (estimate). |
| Source IP at Redfin | Home IP on home Wi-Fi. Mobile carrier IP outside. | Cloudflare addresses. Each request carries `CF-Worker: scoutguide.net`. | Cloudflare addresses with the same header. If the Unraid worker downloads, the home IP. Never do that. | Cloudflare addresses with the same header. |
| Block risk | Low for each request (normal browser traffic, estimate). It breaks the rule "the home IP sends zero requests to a portal host". | Low (estimate). Not tested. Test T6 must check that the host accepts Worker requests. | Highest. A large burst names `scoutguide.net`. A block of the zone also stops (b). | Low, same as (b). |
| Storage size | 0 | 0 on disk. Cloudflare cache only. | About 15 GB (medium only) or about 98 GB (both sizes) (estimate). | About 0.4 to 0.8 GB each month of growth (estimate, section 4.1). |
| Storage cost | 0 USD | 0 USD | About 0.07 USD each month (medium) or 1.32 USD each month (both) above the 10 GB free quantity (estimate). Writes fit the 1 million free Class A operations. | 0 USD for 12 or more months (estimate). |
| Listing removed or photo changed | The URL can stay valid. Redfin says that MLS photos usually stay after a sale. A removed photo gives 403. The app shows a placeholder. | The cached copy can stay up to 30 days. Cloudflare does not keep unpopular objects for the full TTL. Then the same result as (a). | The copy stays. The app needs a delete rule. | Favorites and candidates keep their photos. Other listings act as (b). |
| Copyright exposure | No copy | Transient cache copies only | A full stored copy of about 229,000 protected photos | A small private set for one home search |
| Code | None | One Worker and URL signing | A copy job, paced fetches, a delete rule | (b) plus one signed "keep" flag and an R2 write |

### 4.1 Size estimate for (d)

- Favorites: about 22 each month (5 each week). 28 medium and 28 large photos each: about 12 MB each. About 0.26 GB each month (estimate).
- Candidates: about 90 to 300 each month (3 to 10 each day, `photo-screening.md` 4.4). 28 medium photos each: about 1.8 MB each. About 0.16 to 0.55 GB each month (estimate).
- Total: about 0.4 to 0.8 GB each month. The 10 GB free quantity lasts about 12 to 25 months without a delete rule (estimate).
- Delete rule: keep favorites until a user removes the favorite. Delete candidate copies 90 days after the listing goes `off_market` (design value).

### 4.2 Two facts that change the Worker design

1. **The Workers Cache API is local to one data center.** Cloudflare says that its contents "do not replicate outside of the originating data center". The couple and the cloud agents probably use different Cloudflare data centers (estimate). An agent fetch thus does not fill the cache for the couple's phones. The R2 copy in (d) is a shared store for all data centers.
2. **Redfin returns 403 for a missing image** (`go-redfin-archiver`). The Worker cannot tell "gone" from "blocked" by the status code alone. Rules:
   - Cache a 403 or 404 for 5 minutes at most (the design already has this).
   - Count 403 responses for URLs that returned 200 before. A sudden rise means a block.
   - On a rise, stop origin fetches for one hour. Serve R2 and cache only. Send an alert. Do not retry in a loop.

Optional change, not verified: use `fetch()` with `cf.cacheEverything` and `cf.cacheTtl` instead of only `cache.put`. Cloudflare says that `cache.put` is not compatible with Tiered Cache. I did not find if Tiered Cache applies to a Worker fetch to a third-party host.

## 5. Question 4: Cloudflare Images and Image Resizing

| Item | Fact | Source |
|---|---|---|
| Free plan | 5,000 unique transformations each month at no cost. | Images pricing page |
| Above 5,000 on the free plan | No charge. Cached transformations still work. Each new transformation returns error `9422`. | Images pricing page |
| Paid plan | 5,000 included, then 0.50 USD for each 1,000 unique transformations each month. Stored images: 5 USD for each 100,000. Delivered: 1 USD for each 100,000. | Images pricing page |
| Remote images | Yes. A transformation of an image that is not stored in Images counts as "Images Transformed". No storage or delivery charge applies. | Images pricing page |
| Unique transformation | One source image with one set of options, counted one time each calendar month. `format` and `quality` do not count. | Images pricing page |
| On-demand resize of a remote image | Yes. A Worker can call `fetch(url, { cf: { image: {...} } })`. Cloudflare fetches the original by the host name in the URL. Resized images are always cached. | Transform via Workers page |

Is it useful here?

- Redfin already gives two sizes (640 x 460 and a large size). The app needs no resize for the cards or the gallery.
- A smaller map popup photo and WebP or AVIF output would save phone data. That is a small gain.
- The candidate agent opens about 26,000 new photos each month (estimate). If it used transformations, the free quantity would end in about 6 days. Each new photo would then fail with `9422`. On the paid plan the cost is about 10 USD each month (estimate).
- A transformation does not change the source IP or the request count at Redfin.
- Recommendation: do not use it at the start. The `subsystem-listings.md` rule stays. If needed later, use it only for the cover photo in the map popup.

## 6. Question 5: AI agents and the proxy

- **Cloud agents (Claude Code scheduled tasks):** yes. The session downloads signed URLs on `img.scoutguide.net` over HTTPS. The traffic goes from Anthropic's cloud to Cloudflare, then from Cloudflare to Redfin. `photo-screening.md` and `subsystem-ai-agents.md` already use this path. The cloud environment must allow `img.scoutguide.net`.
- **Candidate agent volume (estimate):**
  - About 30 listings each day x about 29 medium photos = about 870 photos each day. Cap: 60 photos for each listing.
  - About 6 listings each day get up to 3 large photos for Opus: about 18 more.
  - Total: about 900 Worker requests each day, about 27,000 each month. Nearly all are cache misses, because the photos are new. So Redfin also gets about 900 requests each day from Cloudflare.
  - First run: do not send the backlog of 2,859 listings at once. A cap of 40 listings each day gives about 1,200 photos each day (estimate).
- **Favorite agent:** about 5 each week x (28 medium + 6 large) = about 170 requests each week. Most are cache hits or R2 hits if a user opened the listing first.
- **Workers Free limit:** 100,000 requests each day. The total of users and agents is about 1,500 each day or less (estimate). Subrequests are not billed.
- **Volume control:** the Worker serves only signed URLs. The app signs the URLs. The app thus controls the agent volume through the size of each run manifest. The Worker needs no counter.
- **Claude or Gemini in the phone apps (MCP):** the MCP tools return signed proxy URLs, never portal URLs (`subsystem-listings.md` P7). I did not check if the Claude or Gemini phone apps load an image from a URL in a tool result. If the MCP server returns image data, the Scout backend fetches it from `img.scoutguide.net`. That traffic goes from the home IP to Cloudflare, not to Redfin.

## 7. Question 6: terms and rules for photo copies

Facts:

1. **Redfin Terms of Use** (updated 2025-09-29, read by an earlier agent, `mls-official.md`):
   - Section 2.3.5 prohibits automated crawl or query without written permission.
   - Section 2.9.1 says that site information is for personal, non-commercial use.
   - Section 2.9.4 names scraping and data mining of MLS information as prohibited.
   - I did not read the terms again. The network rule forbids a request to `redfin.com`.
2. **MLS notice in the RealtyAPI detail response:** the data is for the personal, non-commercial use of consumers who look for a property to buy (`realtyapi-test.md` section 8).
3. **IMLS (Boise) IDX rules, section 18:** personal, non-commercial use. Do not give the data to another person. Refresh each day. These rules bind MLS participants and their sites, not a consumer (`mls-official.md` 4.3).
4. **UtahRealEstate.com (WFRMLS):** I did not find its photo copyright or license text. Its API rules require display flags.
5. **Who owns listing photos:** NAR says that ownership is "fractured". A photographer, an agent or a broker can own them. Use beyond the licenses can be infringement.
6. **VHT v. Zillow, 918 F.3d 723 (9th Cir. 2019):** Zillow directly infringed 3,921 VHT photos that it selected, made searchable and showed on its Digs site. The court rejected fair use for that set. For photos on the listing platform, VHT did not prove direct infringement.
7. **RealtyAPI terms:** they do not address storage. They prohibit resale of API access (`realtyapi-source.md` 11.1).
8. **After a sale:** Redfin help says that MLS photos usually stay on Redfin after a sale. An owner can hide them on Redfin. Some MLSs remove closed-listing images from feeds, for example CRMLS in California. Information from search summaries, not from pages that I read.

Risk for this private app (estimate, not a legal opinion):

| Method | Copies held | Risk |
|---|---|---|
| (a), (b) | None, or a transient cache | Lowest. It is the same as a browser view. |
| (d) | A small set, two users, one home search, private | Low. It fits "personal, non-commercial use by a consumer". Keep the bucket private. Use signed URLs. |
| (c) | A full searchable copy of about 229,000 photos | Higher. It is the pattern that lost in VHT v. Zillow, but private and not commercial. Not necessary for the app. |

The owner already accepts the terms risk of the R2 copy through action O9 (`subsystem-listings.md`).

## 8. Question 7: recommendation and fallback

### 8.1 Recommendation: method (d), the Worker proxy plus an R2 copy for favorites and candidates

1. Keep the Worker of `subsystem-listings.md` section 7.1. Keep test T6 before the build.
2. Add one private R2 bucket (`scout-photos`). No public access. No `r2.dev` URL.
3. Add a signed `keep` value to the proxy URL. The app sets it only for favorites and candidates.
4. On a request with `keep`, the Worker reads R2 first. On an R2 miss, it fetches from Redfin, returns the image, and writes the image to R2.
5. On a request without `keep`, the Worker reads R2 first, then the cache, then Redfin. It writes nothing to R2.
6. When a user marks a favorite, the app signs all medium and large URLs with `keep`. The app asks the Worker to fetch them at a pace of one each second (design value).
7. The candidate agent manifest uses `keep` URLs for listings that pass the screen. The Opus pass then fills R2 with no extra Redfin requests for the photos that it opens.
8. Add the 403 rule of section 4.2.
9. Do not copy all photos. Do not use Image Transformations.

Cost: 0 USD (estimate). The Workers Free plan and the R2 free quantity cover it. Workers Paid (5 USD each month) is not necessary for photos.

### 8.2 Fallback: method (a) for the couple's phones, with owner approval

Use it only if test T6 shows that Redfin refuses Cloudflare Worker requests.

- The phone loads `ssl.cdn-redfin.com` directly with `referrerpolicy="no-referrer"`.
- Lists show only the cover photo. The gallery loads only after a tap.
- The home IP then sends normal image requests to Redfin. This breaks the zero-portal rule. The owner must accept it in writing.
- Agents get no photos on this path. They use text and code signals only (`subsystem-ai-agents.md` section 6.9). A second option needs an owner yes: the cloud agent fetches the Redfin image host directly from Anthropic's cloud. That also does not use the home IP.

## 9. Key claims

| # | Claim | Source |
|---|---|---|
| 1 | `ssl.cdn-redfin.com` resolves to `52.85.129.x`, which the AWS range file lists as CloudFront. | https://ip-ranges.amazonaws.com/ip-ranges.json |
| 2 | Redfin images load from a third-party page with HTTP 200, a CloudFront cache hit, `cache-control: max-age=2592000` and no bot-product header. | https://urlscan.io/result/01a1ce49-5641-7590-9d93-c983962e1438/ |
| 3 | Zillow listing requests need fresh proxies (403 in 2 of 4 runs), but photo links can be downloaded with any HTTP client. | https://apify.com/themineworks/zillow-photos.md |
| 4 | Redfin returns 403, not 404, for an image that does not exist. | https://www.github.com/timendez/go-redfin-archiver |
| 5 | Workers Free gives 100,000 requests each day. Subrequests are not billed. Workers Paid costs 5 USD each month. | https://developers.cloudflare.com/workers/platform/pricing/ |
| 6 | The Workers Cache API does not replicate outside the data center that stored the object. | https://developers.cloudflare.com/workers/runtime-apis/cache/ |
| 7 | R2 Standard: 10 GB-month free, then 0.015 USD for each GB-month. 1 million Class A operations free. No egress fee. | https://developers.cloudflare.com/r2/pricing/ |
| 8 | Image Transformations: 5,000 unique each month free, then error 9422 on the free plan, or 0.50 USD for each 1,000 on the paid plan. Remote images count. | https://developers.cloudflare.com/images/pricing/ |
| 9 | Cloudflare adds `CF-Worker: <zone>` to each Worker subrequest. | https://developers.cloudflare.com/fundamentals/reference/http-headers/ |
| 10 | In VHT v. Zillow, Zillow directly infringed 3,921 photos that it made searchable on Digs, and the court rejected fair use. | https://bpb-us-e2.wpmucdn.com/sites.uci.edu/dist/d/2220/files/2021/04/VHT-Inc.-v.-Zillow-Grp.-Inc.-918_F.3d_723.pdf |

## 10. Items that I did not find

- Response headers from my own request on a cloud host. I used a public scan record instead.
- Whether AWS WAF runs on the image host, and its rate rules.
- A public report of a block on `ssl.cdn-redfin.com` or `photos.zillowstatic.com` after bulk downloads.
- The file size of the medium photo.
- Whether Redfin accepts requests from Cloudflare Worker addresses. Test T6 answers this.
- Whether Tiered Cache applies to Worker fetches to a third-party host.
- The UtahRealEstate.com rule text on photo copyright.
- Whether the Claude and Gemini phone apps show an image from a URL in an MCP tool result.

## 11. Sources

DNS and image host:

- DNS-over-HTTPS (measured): https://cloudflare-dns.com/dns-query and https://dns.google/resolve
- AWS IP ranges: https://ip-ranges.amazonaws.com/ip-ranges.json
- urlscan.io scan with Redfin image headers: https://urlscan.io/result/01a1ce49-5641-7590-9d93-c983962e1438/
- urlscan.io scan, Frankfurt edge: https://urlscan.io/result/01a1db82-25ed-7195-9dd5-c43d79a2af12/
- urlscan.io search: https://urlscan.io/api/v1/search/?q=domain:ssl.cdn-redfin.com

Block evidence:

- https://pypi.org/project/redfin/0.2.1/
- https://www.github.com/timendez/go-redfin-archiver
- https://apify.com/themineworks/zillow-photos.md
- https://scrapfly.io/blog/posts/how-to-avoid-blocking-scraping-images
- `research/egress.md` (search page blocks, CloudFront block page)

Cloudflare:

- https://developers.cloudflare.com/workers/platform/pricing/
- https://developers.cloudflare.com/workers/runtime-apis/cache/
- https://developers.cloudflare.com/cache/concepts/retention-vs-freshness/
- https://developers.cloudflare.com/cache/how-to/tiered-cache/
- https://developers.cloudflare.com/r2/pricing/
- https://developers.cloudflare.com/images/pricing/
- https://developers.cloudflare.com/images/transform-images/transform-via-workers/
- https://developers.cloudflare.com/fundamentals/reference/http-headers/

Terms, copyright and photo removal:

- Redfin Terms of Use (not read in this run): https://www.redfin.com/about/terms-of-use
- NAR, photo ownership: https://www.nar.realtor/legal/copyright/who-owns-your-property-photos
- VHT v. Zillow (2019): https://bpb-us-e2.wpmucdn.com/sites.uci.edu/dist/d/2220/files/2021/04/VHT-Inc.-v.-Zillow-Grp.-Inc.-918_F.3d_723.pdf
- VHT v. Zillow summary: https://copyrightalliance.org/copyright-cases/vht-v-zillow
- Redfin help on sold-home photos (search summary only): https://support.redfin.com/hc/en-us/articles/360013247432-Removing-Photos-on-a-Sold-Home
- CRMLS closed-listing images: https://blog.crmls.org/updates/safety-first-why-crmls-is-removing-most-images-of-closed-listings-from-idx-syndication/
- UtahRealEstate.com rules guide: https://help.utahrealestate.com/wp-content/uploads/2026/02/URE-Rules-and-Regulations-Reference-Guide-Effective-02-11-26.pdf
- IMLS IDX rules: see `research/mls-official.md` section 4.3

## Verification

- Date: 2026-11-14.
- Method: an independent check of each key claim against the primary source. No request went to a Redfin, Zillow, Realtor.com or Homes.com host.
- DNS and the AWS range file were measured again on 2026-11-14 (AWS file `createDate` 2026-11-14-17-37-05).

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | `ssl.cdn-redfin.com` resolves through `prod.cdn-redfin.com` to `52.85.129.x`. The range is CLOUDFRONT. Reverse DNS is `*.sea90.r.cloudfront.net`. | Confirmed | DoH (Cloudflare and Google) gave CNAME `prod.cdn-redfin.com` and A `52.85.129.62/.72/.86/.106`. `52.84.0.0/15` has service `CLOUDFRONT` (and `AMAZON`). PTR of `.62` is `server-52-85-129-62.sea90.r.cloudfront.net`. https://ip-ranges.amazonaws.com/ip-ranges.json |
| 2 | Four `bigphoto` images from a third-party page, US scanner: 200, `Hit from cloudfront`, `max-age=2592000`, `istio-envoy`, no bot header, 157 to 614 KB. | Confirmed | Scan of 2026-11-12, US. Paths `/photo/284/bigphoto/...`. Referer `keywestrealestate.us`. Sizes 160,510 to 628,843 bytes. POP `IAD55-P8`. No WAF or bot header. https://urlscan.io/result/01a1ce49-5641-7590-9d93-c983962e1438/ |
| 3 | Zillow listing requests need fresh proxies (403 in 2 of 4 runs). Photo links download with any HTTP client. | Corrected | The actor tries each listing two times on fresh proxy addresses. One test listing (Beverly Hills) was refused in 2 of 4 runs. The author's own tests, not verified. The photo-link statement is correct. https://apify.com/themineworks/zillow-photos.md |
| 4 | Redfin returns 403, not 404, for an image that does not exist. | Confirmed (as a README statement) | README: "Instead of a 404 for images not existing, Redfin will return a 403." The age of this statement is not known. https://github.com/timendez/go-redfin-archiver |
| 5 | Workers Free: 100,000 requests each day. Subrequests not billed. Workers Paid: 5 USD each month minimum. | Confirmed | https://developers.cloudflare.com/workers/platform/pricing/ |
| 6 | Cache API contents do not replicate outside the originating data center. | Confirmed | The page also says `cache.put` "is not compatible with tiered caching". https://developers.cloudflare.com/workers/runtime-apis/cache/ |
| 7 | R2 Standard: 10 GB-month, 1 million Class A, 10 million Class B free each month. Then 0.015 USD each GB-month. No egress fee. | Confirmed | Class A 4.50 USD and Class B 0.36 USD for each million above the free quantity. https://developers.cloudflare.com/r2/pricing/ |
| 8 | Image Transformations: 5,000 unique free each month, then error 9422 on free. Paid 0.50 USD for each 1,000. Remote images count. | Confirmed | https://developers.cloudflare.com/images/pricing/ |
| 9 | Cloudflare adds `CF-Worker` with the zone name to each Worker `fetch()` subrequest. | Confirmed | "`CF-Worker` is added to all Worker subrequests sent via `fetch()`." The value is the zone that owns the Worker. The page gives no method to remove it. https://developers.cloudflare.com/fundamentals/reference/http-headers/ |
| 10 | VHT v. Zillow (9th Cir. 2019): direct infringement of 3,921 searchable Digs photos. Fair use rejected for that set. | Confirmed | 918 F.3d 723, filed 2019-03-15. Holding (4): searchable functionality "did not constitute fair use". Holding (1): no direct infringement on the Listing Platform. Holding (7): not willful. https://bpb-us-e2.wpmucdn.com/sites.uci.edu/dist/d/2220/files/2021/04/VHT-Inc.-v.-Zillow-Grp.-Inc.-918_F.3d_723.pdf |

### Calculation check

All of these are correct within rounding:

- 8,174 x 28 = 228,872 (about 229,000).
- 8,174 / 10,946 x 67 = 50.0 new listings each day in the price band.
- Bulk copy (c): 229,000 x 65 KB = 14.9 GB. 229,000 x 363 KB = 83 GB. Total about 98 GB. Cost (98 - 10) x 0.015 = 1.32 USD. Medium only (15 - 10) x 0.015 = 0.075 USD.
- Favorites: 28 x (65 + 363) KB = 12.0 MB. 22 x 12 MB = 0.26 GB.
- Candidates: 28 x 65 KB = 1.82 MB. 90 to 300 x 1.82 MB = 0.16 to 0.55 GB.
- R2 free quantity: 10 / 0.81 to 10 / 0.42 = 12 to 24 months.
- Agent: 30 x 29 = 870. Plus 18 = 888. Times 30 = about 26,600 to 27,000 each month.
- Transformations: 5,000 / 870 = 5.7 days. (26,000 - 5,000) / 1,000 x 0.50 = 10.50 USD.

Errors and gaps found:

1. Design error. Section 8.1 step 4 says a `keep` request reads R2, then fetches from Redfin. It does not read the cache. The screen pass fetches the medium photos without `keep`. A later `keep` request for the same photos thus goes to Redfin again. The claims "Candidate copies reuse the agent fetch" (section 4 table) and "no extra Redfin requests" (step 7) are then wrong. Fix: on a `keep` request, read R2, then the cache, then Redfin. Or sign the screen-pass URLs with `keep` for all screened listings and accept the larger R2 size. Extra load without the fix: about 28 x 3 to 10 = 84 to 280 Redfin requests each day (estimate).
2. Missing fact. R2 needs an R2 subscription through a checkout flow, even for the free quantity. A payment method is probably necessary. The cost stays 0 USD inside the free quantity. https://developers.cloudflare.com/r2/get-started/
3. Section 6 says the favorite agent uses 6 large photos. Section 4.1 and step 6 use 28 large photos. This difference changes only the size estimate a small amount.

### Weakest part of the recommendation

Test T6 is not done. The full method depends on it. These items can make it fail:

- All header evidence is from CloudFront cache hits of popular images, loaded by a full browser. The agent mostly asks for new photos. Those are probably cache misses that go to the `istio-envoy` origin. The origin rules are not known.
- Cloudflare Worker requests come from Cloudflare addresses. Many WAF products have a hosting-provider IP list. If Redfin uses one, all Worker fetches can get 403.
- Each request carries `CF-Worker: scoutguide.net`. Redfin can block that one value. Then all photos stop at the same time.
- A 403 is ambiguous. A block can look like many missing photos. A one-hour pause does not repair a block that stays.

### Decision

The recommendation stays correct with the corrected facts. Method (d) keeps the home IP address out of all Redfin traffic and costs 0 USD (estimate). Apply fix 1 (read the cache before Redfin on a `keep` request). Do T6 before the build. Add the R2 subscription step to the owner actions.
