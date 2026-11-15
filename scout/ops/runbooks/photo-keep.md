# Runbook: R2 copy of kept photos (work package L10b)

The owner does each step in this runbook. An agent does not make the bucket, does not deploy the Worker and does not turn on the keep job.

## 1. What the R2 copy does

- The private R2 bucket `scout-photos` holds copies of the photos that Scout keeps.
- Scout keeps the photos of these listings. Each listing must also pass `listings.detail_filter` (row L10):
  1. A favorite of a person.
  2. A row in `core.candidate` that a person did not mark "not for us". The table comes with work package AG-1 in phase 5.
  3. A listing in the photo filter set of the setting `photos.keep` (OWNER-DECISIONS.md, Architecture). The install value is your filter of 2026-11-14: 600,000 to 1,000,000 USD, 3 to 6 beds, 2,500 to 4,000 square feet. The filter set keeps the large photos only.
- Favorites and candidates keep the medium and the large photos.
- The app signs a "keep" URL only for these listings. Each other listing gets a normal "view" URL.
- The Worker reads R2 first for each request. A keep request then reads the Cloudflare cache, then the image host, and writes the image to R2. A view request never writes R2.
- The keep job in the worker sends one HEAD request for each photo to `img.scoutguide.net`. The Worker does the copy on the Cloudflare network. The home IP address never contacts the image host. HEAD gives no image body, so the home line downloads no photo.
- Pace: 1 request each second (install value). The code ceiling is 5 each second. Each 403 or 429 halves the rate. When the block breaker of the Worker is open, the job stops for 1 hour and then resumes at the next photo.
- The job writes one row in `ops.photo_keep` for each photo size. A new start resumes at the first photo with no row.

Code:

| File | Content |
|---|---|
| `scout/ops/cloudflare/img-proxy/lib/handler.js` | R2 read and write rules of the Worker |
| `scout/ops/cloudflare/img-proxy/wrangler.toml` | R2 binding `PHOTOS` to the bucket `scout-photos` |
| `scout/scout/api/photos.py` | Keep rules and keep URL signing (`KeepSettings`, `keep_reason`) |
| `scout/scout/jobs/photo_keep.py` | Keep job (maintenance step of the worker) |
| `scout/db/migrations/0110_l10b_photo_keep.sql` | Table `ops.photo_keep` and the setting `photos.keep` |

## 2. Safety rules

1. Do not turn on public access for the bucket. Do not turn on the `r2.dev` URL. Do not connect a custom domain to the bucket.
2. Do not make an R2 API token for the bucket. Only the Worker binding reads and writes it.
3. The rules of `img-proxy.md` section 2 also apply. Do not run a plain `wrangler dev`.
4. Do not copy all listing photos. The code refuses a filter set with no limit. The code also refuses a filter set of more than 4,000 listings (design value). Then it keeps favorites and candidates only.

## 3. Make the bucket

Do this section before the first Worker deploy (`img-proxy.md` step 5.3). The deploy fails when the bucket does not exist.

1. In the Cloudflare dashboard, open R2 Object Storage. If the dashboard asks you to turn on R2, read the price page first. The R2 free quantity is 10 GB each month. A payment method is probably necessary. The decision is yours.
2. In the Worker folder, make the bucket:

   ```
   cd scout/ops/cloudflare/img-proxy
   npx --yes wrangler@4.156.0 r2 bucket create scout-photos --location wnam
   ```

3. Make sure that the bucket has no public URL:

   ```
   npx --yes wrangler@4.156.0 r2 bucket dev-url get scout-photos
   npx --yes wrangler@4.156.0 r2 bucket domain list scout-photos
   ```

   | Command | Pass condition |
   |---|---|
   | `dev-url get` | The output says that the `r2.dev` URL is disabled. |
   | `domain list` | The output lists no domain. |

4. In the dashboard, open R2, then `scout-photos`, then Settings. Make sure that "Public access" shows "R2.dev subdomain: Not allowed" and no custom domain. If the dashboard shows other values, set them back to "not allowed" and remove each domain.

## 4. Deploy the Worker with the binding

1. Deploy the Worker. If this is the first deploy, follow `img-proxy.md` section 5 instead.

   ```
   npx --yes wrangler@4.156.0 deploy
   ```

2. The output must show the binding `env.PHOTOS (scout-photos)` and the binding `env.BREAKER (ProxyBreaker)`.

## 5. Give the key to the worker

The keep job signs its URLs with the same key as the app.

1. On the Unraid host, open `/mnt/user/appdata/scout/env/worker.env` with `nano`.
2. Write the key of `img-proxy.md` section 4 after `SCOUT_IMG_PROXY_KEY=`. Use the same value as in `app.env`. Save the file.
3. Restart the worker:

   ```
   /mnt/user/appdata/scout/ops/dc.sh up -d --force-recreate worker
   ```

## 6. Checks with no request to the image host

```sh
cd /mnt/user/appdata/scout/ops
q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
q "select enabled, egress_class, hosts, path_prefixes, min_gap_ms from jobs.provider where key = 'img-proxy-keep'"
q "select value from ops.setting where key = 'photos.keep'"
q "select count(*) from ops.photo_keep"
```

| Query | Pass condition |
|---|---|
| Provider row | `f`, `photo`, `{img.scoutguide.net}`, `{/r/m/photo/,/r/l/photo/}`, `1000` |
| Setting | The JSON of your photo filter, with `"filter_set": true` |
| Row count | `0` |

## 7. Checks that send requests to the image host

Do these checks only after test T6 passed (package L0b, `img-proxy.md` section 8). The Worker then sends requests from Cloudflare to `ssl.cdn-redfin.com`. The home IP address sends no request to the image host.

1. Copy one current photo URL from `core.listing_photo`. Do not open it.
2. Make a signed keep URL. The command only signs the text. It sends no request.

   ```
   ./dc.sh exec app python -m scout.api.photos sign-url --purpose keep --size l --source-url "<source URL>"
   ```

3. Run this command two times:

   ```
   curl -s -o /dev/null -I "<keep URL>" -D - | grep -iE '^(HTTP|x-scout-cache|x-scout-kept)'
   ```

   | Run | Pass condition |
   |---|---|
   | First | `HTTP/2 200`, `x-scout-kept: stored` |
   | Second | `HTTP/2 200`, `x-scout-cache: r2`, `x-scout-kept: exists` |

4. Make a view URL for another photo with `sign-url --size m` (no `--purpose`). Run the command of step 3 with it. The pass condition is `HTTP/2 200` and no `x-scout-kept` header.
5. In the dashboard, open R2, then `scout-photos`. The bucket must hold the object `l<path of step 1>`. The view request of step 4 must not add an object for its path.
6. Record each result in `docs/rebuild/phase-1-record.md`.

## 8. Turn on the keep job

1. Turn on the provider:

   ```sh
   q "update jobs.provider set enabled = true, updated_at = now() where key = 'img-proxy-keep'"
   ```

2. The global pause must be off (`worker.md` section 6). The keep job sends nothing while the pause is on.
3. After 5 minutes, check the progress:

   ```sh
   q "select reason, size, state, count(*) from ops.photo_keep group by 1, 2, 3 order by 1, 2, 3"
   q "select count(*), max(at) from jobs.request_log where provider_key = 'img-proxy-keep'"
   ```

4. At 1 request each second, the filter set of 2026-11-14 (about 60,326 large photos) takes about 17 hours (estimate). New favorites go first.

To make the job faster, you can raise the pace up to 5 each second. Change both values:

```sh
q "update ops.setting set value = jsonb_set(value, '{rate_per_second}', '5'), updated_by = 'owner', updated_at = now() where key = 'photos.keep'"
q "update jobs.provider set min_gap_ms = 200, updated_at = now() where key = 'img-proxy-keep'"
```

To stop the job, turn the provider off: `q "update jobs.provider set enabled = false, updated_at = now() where key = 'img-proxy-keep'"`.

## 9. Change the photo filter set

1. Show the value: `q "select value from ops.setting where key = 'photos.keep'"`.
2. Change one limit, for example the lowest price:

   ```sh
   q "update ops.setting set value = jsonb_set(value, '{min_price_usd}', '650000'), updated_by = 'owner', updated_at = now() where key = 'photos.keep'"
   ```

3. Keys: `filter_set` (true or false), `min_price_usd`, `max_price_usd`, `min_beds`, `max_beds`, `min_baths`, `max_baths`, `min_sqft`, `max_sqft`, `filter_sizes` (`["l"]`, `["m"]` or `["m", "l"]`), `rate_per_second` (more than 0, 5 at most).
4. A bad value turns the filter set off. The worker log then shows "The setting photos.keep is not valid". Favorites and candidates still get copies.
5. Copies that exist stay in R2 when a listing leaves the filter set.

## 10. When something goes wrong

| Sign | Cause and action |
|---|---|
| Worker log: "The photo Worker refused a keep URL" | The keys in `worker.env` and the Worker secret are different. Do section 5 again with the key of the Worker. The job tries again after 1 hour. |
| Worker log: "The photo Worker has no R2 binding PHOTOS" | The Worker was deployed with no bucket binding. Do sections 3 and 4. |
| Worker log: "The block breaker of the photo Worker is open" | Follow `img-proxy.md` section 9. The job resumes after the pause. Do not reset the breaker for the keep job. |
| Many rows with state `missing` | The image host has no photo at the path (403, 404 or 410). The job tries each one again after 7 days. A sudden rise can be a block. Check `img-proxy.md` section 9. |
| Worker log: "The photo filter set has ... listings" | The filter set is larger than 4,000 listings. Narrow the filter (section 9). |

Note: a 403 for the keep job does not pause the provider row. The image host gives 403 for a missing photo. The block breaker of the Worker detects a block.

## 11. Remove the copies

Not automatic yet. The delete rule of `research/photo-strategy.md` 4.1 (remove a favorite copy when the favorite ends, candidate copies 90 days after `off_market`) is a later step. To remove all copies, delete the bucket in the dashboard after you remove the `[[r2_buckets]]` block from `wrangler.toml` and deploy again. Then run `q "delete from ops.photo_keep"`.
