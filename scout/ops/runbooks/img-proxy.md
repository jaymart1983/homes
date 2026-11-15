# Runbook: photo Worker `scout-img-proxy` (owner action O5)

Work package L10. The owner does each step in this runbook. An agent does not deploy the Worker and does not hold the key.

## 1. What the Worker does

- The Worker answers on `img.scoutguide.net`. It serves listing photos from `ssl.cdn-redfin.com` through Cloudflare.
- The app signs each photo URL: `https://img.scoutguide.net/r/<size>/photo/...?e=<expiry>&s=<signature>`.
- The Worker refuses a wrong signature, a past expiry and a path outside `/photo/` with HTTP 403. It then sends no request to the image host.
- The Worker caches a photo for 30 days. It caches a 403, 404 or 410 from the image host for 5 minutes.
- A sudden rise of 403 or 429 responses stops all requests to the image host for 1 hour. The Worker then serves cached photos only. It sends one alert to the app. The app shows the alert in the notification inbox of each admin.
- The app signs photo URLs only for a listing that passes the setting `listings.detail_filter`.
- A URL for a cloud agent has the flag `&a=1`. The Worker refuses each agent request after 2,500 in one UTC day (work package AG-5, `scout/ops/runbooks/agent-manifest.md`).

Code:

| File | Content |
|---|---|
| `scout/ops/cloudflare/img-proxy/worker.js` | Worker entry and the breaker Durable Object |
| `scout/ops/cloudflare/img-proxy/lib/*.js` | Signature, path rules, handler, breaker rules, alert |
| `scout/ops/cloudflare/img-proxy/wrangler.toml` | Name, custom domain, Durable Object, alert URL |
| `scout/scout/api/photos.py` | URL signing, photo filter, alert route, command line |
| `scout/contracts/img-proxy-signing.json` | Signature contract and test vectors for both sides |

## 2. Safety rules

1. Do not run a plain `wrangler dev` with this Worker. The local runtime fetches photos from the image host with the home IP address (test E-14). CI fails if a script or a config file contains it.
2. Use only `wrangler deploy`. If a live test is necessary, use `wrangler dev --remote`.
3. Do not open a source photo URL (`ssl.cdn-redfin.com`) in a browser, in `curl` or in a script on the home network. Open only `img.scoutguide.net` URLs.
4. Do not paste the key in a chat, a ticket, a commit or a note.
5. Do not make a `.dev.vars` file in the Worker folder. CI fails if the file exists.

## 3. What you need

- The Cloudflare account with the zone `scoutguide.net`. Workers Paid is active (purchased 2026-11-14). The Durable Object uses SQLite storage. The Workers Free plan also permits this storage.
- A computer with Node 26.13 or later and the repository.
- Access to `/mnt/user/appdata/scout/env/app.env` on the Unraid host.
- Wrangler version `4.156.0` (published 2026-10-29). Each command below uses `npx --yes wrangler@4.156.0`. Do not use a newer version without a 14-day date check.

## 4. Make the key

1. On the Mac, run this command:

   ```
   openssl rand -base64 32
   ```

2. Keep the output in your password manager with the name `scout img proxy key`.
3. Use the same value in step 5.3 and in step 6.2.

## 5. Deploy the Worker

1. Open a terminal in the Worker folder:

   ```
   cd scout/ops/cloudflare/img-proxy
   ```

2. Sign in to Cloudflare. A browser window opens. Select "Allow".

   ```
   npx --yes wrangler@4.156.0 login
   ```

3. Deploy the Worker. This step also makes a proxied DNS record for the custom domain `img.scoutguide.net`.
   The Worker binds the private R2 bucket `scout-photos` (row L10b). Make the bucket first with `photo-keep.md` section 3. The deploy fails when the bucket does not exist.

   ```
   npx --yes wrangler@4.156.0 deploy
   ```

   The output shows the binding `env.BREAKER (ProxyBreaker)` and the route `img.scoutguide.net (custom domain)`.

4. Set the key as the Worker secret. Paste the key from step 4 when wrangler asks for the value.

   ```
   npx --yes wrangler@4.156.0 secret put SIGNING_KEY
   ```

   Before this step, the Worker answers each photo URL with HTTP 500. It sends no request to the image host without a key.

5. In the Cloudflare dashboard, go to DNS, then Records. Make sure that `img` has the orange cloud (proxied).
6. Make sure that no `A` or `AAAA` record for `img` points to the home address.

## 6. Give the key to the app

1. On the Unraid host, open `/mnt/user/appdata/scout/env/app.env` with `nano`.
2. Write the key from step 4 after `SCOUT_IMG_PROXY_KEY=`. Save the file.
3. Restart the app container:

   ```
   /mnt/user/appdata/scout/ops/dc.sh up -d --force-recreate app
   ```

## 7. Checks with no request to the image host

These checks send requests to Cloudflare only. Run them on the Unraid host or on the Mac.

Use this command to make a signed admin URL. Each admin URL is valid for 10 minutes.

```
/mnt/user/appdata/scout/ops/dc.sh exec app python -m scout.api.photos admin-url status
```

| # | Command | Pass condition |
|---|---|---|
| 7.1 | `curl -s "<status URL>"` | JSON with `"open":false` |
| 7.2 | `curl -s -o /dev/null -w '%{http_code}\n' "https://img.scoutguide.net/r/m/photo/1/a.jpg"` | `403` (no signature) |
| 7.3 | `curl -s -o /dev/null -w '%{http_code}\n' "https://img.scoutguide.net/r/m/photo/1/a.jpg?e=4102444800&s=AAAAAAAAAAAAAAAAAAAAAA"` | `403` (wrong signature and an expiry too far ahead) |
| 7.4 | `curl -s -o /dev/null -w '%{http_code}\n' "https://img.scoutguide.net/r/m/photo/1/a.jpg?e=1000&s=AAAAAAAAAAAAAAAAAAAAAA"` | `403` (past expiry) |
| 7.5 | `curl -s -o /dev/null -w '%{http_code}\n' "https://img.scoutguide.net/r/m/other/1/a.jpg?e=4102444800&s=AAAAAAAAAAAAAAAAAAAAAA"` | `403` (path outside `/photo/`) |
| 7.6 | `curl -s -X POST "<test-alert URL>"` (make it with `admin-url test-alert`) | `{"queued":true}`. Within 1 minute, the Scout inbox of each admin shows "Photo proxy test alert". |

If check 7.6 fails:

1. Open the Worker in the Cloudflare dashboard. Go to Observability, then Logs.
2. Find the event `alert_refused` or `alert_failed`.
3. `alert_refused` with status 401 means that the two keys are different. Do step 5.4 and step 6 again with the same key.
4. `alert_refused` with status 403 or 503 means that a Cloudflare rule blocks the Worker. Check Bot Fight Mode and the WAF rules of the zone for `app.scoutguide.net/api/photo-proxy/alert`.

## 8. Checks that send requests to the image host (test T6, package L0b)

These checks make the Worker send requests from Cloudflare to `ssl.cdn-redfin.com`. The home IP address sends no request to the image host. Do them only as part of test T6, with the rules of `docs/rebuild/design/subsystem-listings.md` section 5.6.

1. Copy one current photo URL from the test files or from `core.listing_photo`. Do not open it.
2. Make a signed proxy URL. The command only signs the text. It sends no request.

   ```
   /mnt/user/appdata/scout/ops/dc.sh exec app python -m scout.api.photos sign-url --size m --source-url "<source URL>"
   ```

3. Run this command two times:

   ```
   curl -s -o /dev/null -D - "<signed URL>" | grep -iE '^(HTTP|content-type|cache-control|x-scout-cache)'
   ```

   | Run | Pass condition |
   |---|---|
   | First | `HTTP/2 200`, `content-type: image/jpeg`, `cache-control: public, max-age=2592000, immutable`, `x-scout-cache: miss` |
   | Second | `HTTP/2 200` and `x-scout-cache: hit` |

4. Make a signed URL for a photo path that does not exist, for example `https://ssl.cdn-redfin.com/photo/1/bigphoto/000/scouttest_0_0.jpg`.
5. Run the command of step 3 two times with that URL.

   | Run | Pass condition |
   |---|---|
   | First | `HTTP/2 403` or `HTTP/2 404`, `cache-control: public, max-age=300`, `x-scout-cache: miss` |
   | Second, within 5 minutes | The same status and `x-scout-cache: hit` |
   | Third, after 6 minutes | `x-scout-cache: miss` |

6. Record each result in `docs/rebuild/research/realtyapi-test.md` (T6).

Note: the Cache API of a Worker is local to one Cloudflare data center. A second request from another network can be a miss.

## 9. When the alert "Photo proxy paused origin fetches for 1 hour" arrives

1. Do nothing for 1 hour. The Worker tries the image host again after the pause.
2. Read the alert body. It gives the rule, the counts and "Pauses in sequence".
3. If "Pauses in sequence" is 1 or 2, no action is necessary. Cached photos still show.
4. If "Pauses in sequence" is 3 or more, the image host probably blocks the Worker. Stop the agent photo jobs. Read `docs/rebuild/research/photo-strategy.md` section 8.2. Select a fallback. A fallback needs your written yes.
5. Do not reset the breaker in a loop. A reset sends new requests to a host that can block the zone.
6. To end a pause early after a check, make a reset URL and send it:

   ```
   /mnt/user/appdata/scout/ops/dc.sh exec app python -m scout.api.photos admin-url reset
   curl -s -X POST "<reset URL>"
   ```

The breaker rules (design values, estimates):

| Rule | Condition in 10 minutes |
|---|---|
| `known_403` | 5 or more 403 or 429 responses for known URLs, in 3 or more listings. These responses are half or more of all origin responses. A known URL gave 200 before. |
| `bulk_403` | 20 or more 403 or 429 responses for any URLs, in 5 or more listings, and 90 percent or more of all origin responses |

## 10. Change the key

1. Do section 4 again to make a new key.
2. Do step 5.4 with the new key.
3. Do section 6 with the new key.
4. Write the new key in `worker.env` too (`photo-keep.md` section 5). Else the keep job stops with the log line "The photo Worker refused a keep URL".
5. Photo URLs that the app signed with the old key stop working at once. The app signs new URLs on the next page load.

## 11. Remove the Worker

1. Run this command in the Worker folder:

   ```
   npx --yes wrangler@4.156.0 delete
   ```

2. Remove the value of `SCOUT_IMG_PROXY_KEY` in `app.env`. Restart the app with the command of step 6.3.
3. The app then signs no photo URL. The listing view shows no photos.
