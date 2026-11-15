# Runbook: run manifest and agent photo limit (work package AG-5)

The owner or the lead does each step in this runbook. A build agent does not deploy the Worker and does not contact the server.

## 1. What this package does

- The app serves one manifest file for each agent run: `https://app.scoutguide.net/agent/m/<token>`.
- `start_agent_job` (favorite job) and `claim_screen_batch` (candidate job) return the manifest URL.
- The token is the only credential of the route. Scout stores only its hash (`jobs.agent_run.manifest_token_hash`).
- The token works while the run is open and the lease is live: 2 hours for a favorite job, 3 hours for a candidate job.
- The token works for 10 downloads. Download 11 gets HTTP 403 with the code `limit_reached`.
- An old token, a wrong token and a token of a closed run get HTTP 403 with the code `lease_expired`.
- While the setting `agents.paused` is on, each request gets HTTP 403 with the code `paused`.
- The manifest holds only the claimed listings. It is smaller than 1 MB.
- For a larger manifest, the route cuts the photo lists to one common length. Each listing has `photo_count`: the count before the cut.
- The listing manifest `https://app.scoutguide.net/agent/m/<token>/<listing_id>` gives one claimed listing with its full photo list.
  `tools/fetch_manifest.py` downloads it for each listing with `photo_count` larger than its photo list.
  It works for 80 downloads in each run (`jobs.agent_run.photo_page_downloads`, migration `0930_ag_5_photo_pages.sql`). Download 81 gets HTTP 403 with the code `limit_reached`.
  A listing outside the claim gets HTTP 403 with the code `not_in_claim`.
- Each photo URL in the manifest is an agent URL on `img.scoutguide.net`. It ends at the lease end.
- An agent URL never writes the R2 bucket. A screened listing with no candidate row adds 0 R2 objects.
- A listing that fails the setting `listings.detail_filter` gets no photo URL.
- The photo Worker counts agent requests. It refuses each agent request after 2,500 in one UTC day with HTTP 429.
- UI photo requests and keep requests are not in this count.

Code:

| File | Content |
|---|---|
| `scout/scout/api/agent_manifest.py` | Manifest route, token rules, size rule |
| `scout/scout/api/photos.py` | `agent_proxy_url()`: the agent URL signer |
| `scout/ops/cloudflare/img-proxy/lib/handler.js` | Agent flag check, agent refusal |
| `scout/ops/cloudflare/img-proxy/lib/breaker.js` | Agent count of the day |
| `scout/contracts/img-proxy-signing.json` | Section `agent` and the agent test vector |
| `scout/contracts/agent/manifest.schema.json` | Manifest schema (AG-0) |

## 2. Deploy order

The app and the Worker must agree on the agent URL form. An old Worker refuses each agent URL with HTTP 403.

1. Deploy the photo Worker first. Use section 5 of `scout/ops/runbooks/img-proxy.md` (`npx --yes wrangler@4.156.0 deploy`).
   The deploy adds no Durable Object migration. The agent count uses the storage of the breaker object.
2. Deploy the `app` image next (`scout/ops/runbooks/deploy.md`).
3. Keep `agents.paused` on until section 3 passes.

## 3. Checks after the deploy

Do not open a source photo URL (`ssl.cdn-redfin.com`) on the home network. Open only `img.scoutguide.net` URLs.

| Step | Command | Expected result |
|---|---|---|
| 3.1 | `curl -s -o /dev/null -w '%{http_code}\n' https://app.scoutguide.net/agent/m/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA` | `403` |
| 3.1b | `curl -s -o /dev/null -w '%{http_code}\n' https://app.scoutguide.net/agent/m/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/1` | `403` |
| 3.2 | `/mnt/user/appdata/scout/ops/dc.sh exec app python -m scout.api.photos admin-url status`, then `curl -s "<status URL>"` | JSON with `"agent":{"count":0,"limit":2500,...}` |
| 3.3 | `/mnt/user/appdata/scout/ops/dc.sh exec app python -m scout.api.photos sign-url --purpose agent --size m --source-url <source URL of a photo that the UI already showed>`, then `curl -s -o /dev/null -w '%{http_code} %header{x-scout-cache}\n' "<agent URL>"` | `200 hit` or `200 r2` |
| 3.4 | Open the status URL of step 3.2 again (make a new one after 10 minutes). | `"count":1` |
| 3.5 | Remove `&a=1` from the agent URL of step 3.3 and request it. | `403` |

Step 3.3 sends a request to the image host only if the photo is not in the cache and not in R2. Use a photo that the listing page showed in the last days.

## 4. Gate tests of AG-8

- Test G2 (photos) reads agent URLs from a cloud session. A pass shows `200` for each photo.
- Test G3 (manifest) downloads the manifest from a cloud session. A pass is HTTP 200 with JSON that agrees with the manifest schema.
- If G3 fails with a Cloudflare challenge, disable Bot Fight Mode for `app.scoutguide.net` and repeat the test.

## 5. Change the agent photo limit

1. Open `scout/ops/cloudflare/img-proxy/wrangler.toml`.
2. Set `AGENT_DAILY_LIMIT` to a whole number from 0 to 2500. The value `"0"` stops agent photos.
3. Deploy the Worker.

A number above 2500 has no effect. The code limit in `lib/breaker.js` is 2,500. A higher limit needs a code change and a review, because agent volume can make the image host block the zone.

## 6. Problems

| Sign | Cause | Action |
|---|---|---|
| `fetch_photos.py` reports many failures with HTTP 429 and the header `X-Scout-Agent: limit` | The agent limit of the day is reached. | Wait for the next UTC day. Check for a session that repeats downloads. |
| Each agent photo gives 403 | The Worker is older than the app, or the URL is older than the lease. | Deploy the Worker. Start a new run. |
| Each agent photo gives 503 with `Retry-After: 60` | The counter object did not answer. | Read the Worker logs. Try again after 1 minute. |
| The manifest has empty photo lists | `agents.photo_path` is `P-C`, the app has no `SCOUT_IMG_PROXY_KEY`, or `listings.detail_filter` is not valid. | Correct the setting. |
| The app log says "The manifest of run N was larger than 1 MB" | Many listings with long photo lists. | No action. The agent gets the other photos with `get_listing_photos`. |
| The manifest route gives 409 `not_claimable` | The candidate run has no claimed item. | The session must call `claim_screen_batch` first. |

## 7. R2 growth

- The agents write nothing to R2.
- R2 grows only from `keep` URLs: favorites, `core.candidate` rows that are not "not for us", and the photo filter set of the setting `photos.keep` (`scout/ops/runbooks/photo-keep.md`).
- The plan estimate for favorites and candidates is about 0.4 to 0.8 GB each month. The photo filter set of the owner decision of 2026-11-14 adds more. Read the bucket size in the Cloudflare dashboard each month.
