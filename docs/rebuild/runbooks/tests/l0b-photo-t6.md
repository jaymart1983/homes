# L0b: photo test T6 (owner)

Rules: `docs/rebuild/design/subsystem-listings.md` section 5.6 (T6) and section 7. Kit script: `scout/ops/tests/owner/photo_t6_eval.py`. Worker runbook: `scout/ops/runbooks/img-proxy.md`.

## 1. Summary

- The test loads 5 current photos and 20 old photos through the deployed photo Worker on `img.scoutguide.net`.
- Cost: 0 RealtyAPI credits. The Worker runs on Workers Paid.
- Only Cloudflare sends requests to the Redfin image host. The home IP address sends no request to it.
- Time: about 15 minutes.

## 2. Safety rules

1. Do not open a source photo URL (`ssl.cdn-redfin.com`) in a browser, in `curl` or in a script. The files `current.txt`, `old.txt` and `sources.txt` contain such URLs. Only sign them.
2. Use only the deployed Worker. Do not run a plain `wrangler dev`.
3. Do not paste the signing key anywhere.

## 3. Before you start

1. Owner action O5 is done. Sections 4 to 7 of `scout/ops/runbooks/img-proxy.md` are done, and checks 7.1 to 7.6 passed.
2. The legacy listings are in the database (P0-05). The old photos are rows of `core.listing_photo`.
3. Section 4 of `README.md` in this folder is done (the SQL folder is on the server).

## 4. Make the URL lists

1. On the Mac, write 5 current photo URLs from the stored search pages. This reads files only:

   ```
   mkdir -p ~/scout-tests/l0b
   cd <repository>/scout
   uv run --locked python ops/tests/owner/photo_t6_eval.py pick-current \
     <repository>/.realtyapi-samples/live-2026-11-14 > ~/scout-tests/l0b/current.txt
   ```

2. Make sure that `current.txt` has 5 lines. Each line starts with `current `.
3. Copy the file to the server:

   ```
   scp ~/scout-tests/l0b/current.txt root@<unraid address>:/mnt/user/appdata/scout/owner-tests/
   ```

4. On the server, write 20 old photo URLs:

   ```
   cd /mnt/user/appdata/scout/owner-tests
   /mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
     < sql/t6-old-photos.sql > old.txt
   ```

5. Make sure that `old.txt` has 20 lines. Each line starts with `old `.

## 5. Sign the URLs (no request)

On the server, run this loop. Each call only signs text. The `< /dev/null` stops `docker compose exec` from reading the list.

```
cd /mnt/user/appdata/scout/owner-tests
cat current.txt old.txt > sources.txt
while read -r group src; do
  url="$(/mnt/user/appdata/scout/ops/dc.sh exec -T app python -m scout.api.photos sign-url --size m --source-url "$src" < /dev/null)"
  printf '%s %s\n' "$group" "$url"
done < sources.txt > signed.txt
```

Make sure that `signed.txt` has 25 lines. Each URL starts with `https://img.scoutguide.net/r/m/photo/`.

## 6. Load the photos through the Worker

Run this loop on the server or on the Mac. It sends requests to Cloudflare only. It waits 1 second between requests.

```
while read -r group url; do
  printf '%s %s\n' "$group" "$(curl -s -o /dev/null -w '%{http_code} %{content_type}' "$url")"
  sleep 1
done < signed.txt > t6-results.txt
```

Then do steps 3 to 5 of section 8 of `scout/ops/runbooks/img-proxy.md` (cache hit and the 5-minute error cache) with one URL of `signed.txt`.

## 7. Evaluate

Copy `t6-results.txt` to `~/scout-tests/l0b/` on the Mac. Then run:

```
cd <repository>/scout
uv run --locked python ops/tests/owner/photo_t6_eval.py evaluate ~/scout-tests/l0b/t6-results.txt \
  --out ~/scout-tests/l0b/t6.md
```

Expected result:

| Row | Pass condition | Decision |
|---|---|---|
| Current URLs | 5 of 5 give HTTP 200 with an `image/*` type | Image proxy route |
| Current URLs fail | fewer than 5 of 5 | Stop. You select a picture path from design section 7.4. No direct link without your yes. |
| Old URLs | 15 of 20 or more | No extra step |
| Old URLs, fewer than 15 | INFO | Photos disappear after a sale. The R2 copy of the photo filter set (owner decision 2026-11-14) covers this. |

If the Worker alert "Photo proxy paused origin fetches for 1 hour" arrives, stop the test. Do section 9 of `scout/ops/runbooks/img-proxy.md`.

## 8. After the test

1. Remove `current.txt`, `old.txt`, `sources.txt` and `signed.txt` on the server and on the Mac. Signed URLs work for 7 days.
2. Keep `t6-results.txt`. It holds status codes only.

## 9. Record table

Copy this table into `docs/rebuild/research/realtyapi-test.md`, section 13, below the L0a table.

| Item | Date | Value | Decision |
|---|---|---|---|
| Current URLs through the Worker | | _ of 5 HTTP 200 image | Image proxy route: yes / no |
| Old Redfin URLs through the Worker | | _ of 20 HTTP 200 image | |
| Cache hit on the second request | | yes / no | |
| Error cache, 5 minutes | | yes / no | |
| Breaker alert during the test | | yes / no | |
| RealtyAPI credits used | | 0 | |
