# Runbook: listing details and the first-load import (work package L9)

This runbook is for the owner. The lead agent does not contact the server.

The detail job `listings.details` (connector `realtyapi-redfin-detail`) requests one detail response for each
new listing. Code: `scout/scout/connectors/realtyapi_redfin_detail.py`. The import of the stored responses:
`scout/scout/connectors/realtyapi_redfin_detail_import.py`.

## 1. Guards of the detail job

The detail job sends no request in each of these cases. It logs the reason. The listings stay queued.

| Case | Log text (part) | What to do |
|---|---|---|
| The first-load import has not run | `the stored detail responses of the first load are not imported` | Do section 2. |
| Another run of `realtyapi-redfin` is active | `has not finished` or `holds the provider lock` | Nothing. The next hourly run continues. |
| The setting `listings.detail_filter` is not valid | `is not valid` | Correct the setting. |
| The daily limit or the monthly room is used | `0 queued listings planned` | Nothing. The queue continues the next day. |

Other rules:

- The monthly room keeps the credits of the daily search runs of the rest of the billing period.
  Thus a long detail queue never stops the daily refresh.
- One run requests 200 details by default and 1,000 at most (parameter `max_details`).
  The run stops the queue after 75 percent of its 2-hour time limit and keeps the details that it received.
- A detail that the database cannot write sets `detail_state = 'error'` for that listing only.
  The other details of the run stay. A listing with `error` gets no new request.
- When a search run holds a listing row, the detail run does not wait. The listing stays queued with its
  raw record stored. A later run writes the stored detail with 0 requests.

## 2a. Search page import (do this once, before section 2)

Owner decision "First pull" (2026-11-14): the lead stored each search page of the first pull in
`.realtyapi-samples/live-2026-11-14/` (`slco_p<N>.json`, `lehi_p<N>.json`, `ada_p<N>.json`).
The search page import writes these pages as listings and sends 0 requests.
Code: `scout/scout/connectors/realtyapi_redfin_search_import.py`.

Rules of the import:

- It uses the rules of a search run: page check, duplicate rule, area filter, raw store, merge.
- It reads only files `<name>_p<N>.json` or `<name>_p<N>.json.gz`. It does not read `ids_*.json` or `detail/`.
- It does not reconcile. No listing gets a miss and no listing becomes `off_market`.
- It works with the global pause on and with `realtyapi-redfin` disabled. It sends no request.
- It does not replace a row that a later search run (outcome `ok`) saw.
- It queues the new listings for a detail. It does not make the detail job due.
- You can run it again. A second run adds no row.

Do these steps in this order:

1. Make sure that no run of `realtyapi-redfin` is active. Else the import stops with an error.
2. Copy the search page files (not `detail/`) from your Mac to the server share
   `/mnt/user/appdata/scout/import/search-2026-11-14/`. Do not copy them into git.
3. Run the import in a one-time worker container. The folder is mounted read-only.

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh run --rm -T -v /mnt/user/appdata/scout/import/search-2026-11-14:/import:ro \
  worker python -m scout.connectors.realtyapi_redfin_search_import /import
```

4. Read the last log line. It must say `The search page import ended ok` and `Requests: 0`.
5. Check the import run:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select r.id, r.kind, r.outcome, r.requests_made, r.complete_pull, r.records_seen, r.rows_created, r.error
     from jobs.run r join core.source s on s.id = r.source_id
    where s.slug = 'realtyapi-redfin' order by r.id desc limit 5"
```

   The import row has kind `import`, outcome `ok`, `requests_made = 0` and `complete_pull = false`.
6. Do section 2 (the detail import).

If the import ends with an error, it keeps no listing. Read the error, correct it, and run the import again.

## 2. First-load import (do this once, before you turn on `listings.details`)

Owner decision "First pull" (2026-11-14): the first pull stored a detail response for about 9,441 listings in
`.realtyapi-samples/live-2026-11-14/detail/` (one file `<propertyId>.json.gz` for each listing). A copy is in
`backups/realtyapi-pull-2026-11-14.tgz`. The import writes these responses and sends 0 requests.
Until an import run ends `ok` with one record or more, the detail job sends no request.

Do these steps in this order:

1. Make sure that the newest `ops.backup_log` row is less than 24 hours old.
2. Import the stored search pages first (section 2a). Do not run a refresh for the first load.
   Then the listings exist, and the detail import writes each detail at once.
   If you import the details before the search pages, the detail import stores the responses only.
   Run the detail import again after the search page import. It then writes each stored response
   that has a listing now, with 0 requests.
3. Copy the folder `detail/` from your Mac to the server share
   `/mnt/user/appdata/scout/import/detail-2026-11-14/`. Do not copy it into git.
4. Run the import in a one-time worker container. The folder is mounted read-only.

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh run --rm -T -v /mnt/user/appdata/scout/import/detail-2026-11-14:/import:ro \
  worker python -m scout.connectors.realtyapi_redfin_detail_import /import
```

5. Read the last log line. It must say `The detail import ended ok` and `Requests: 0`.
   The line before it gives the counts: stored, written to a listing, with no listing yet, bad files.
6. Check the import run and the counts:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select r.id, r.kind, r.outcome, r.requests_made, r.records_seen, r.rows_created, r.rejects, r.error
     from jobs.run r join core.source s on s.id = r.source_id
    where s.slug = 'realtyapi-redfin-detail' order by r.id desc limit 5"
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select detail_state, count(*) from core.listing group by 1 order by 1"
```

   The import row has kind `import`, outcome `ok` and `requests_made = 0`.
7. Turn on `listings.details` (`scout/ops/runbooks/listing-jobs.md`, section 3).

You can run the import again. It skips each response that is already stored.
Exception: a stored response with `listing_missing` whose listing exists now is written.
If the import ends with an error, nothing is written. Read the error, correct it, and run the import again.

## 3. Turn off the import guard (only with no stored responses)

Do this only on a new install that has no stored detail responses. Then the detail job pays for each detail.

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "insert into ops.setting (key, value, updated_by) values ('listings.detail_import_required', 'false', 'owner')
   on conflict (key) do update set value = 'false', updated_at = now(), updated_by = 'owner'"
```

To turn the guard on again, delete the row. An import run that ended `ok` also turns off the guard.

## 4. Find the listings with a detail error

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select r.parse_error, count(*) from raw.record r join core.source s on s.id = r.source_id
    where s.slug = 'realtyapi-redfin-detail' and r.is_current and r.parse_status <> 'ok' group by 1"
```

`listing_missing` means that the listing does not exist yet. It is not an error.
To request a detail again for a listing with `error`, set its `detail_state` to `none`.
The next refresh queues it, and the next detail run pays 1 credit for it.

## Detail refresh (migration 1380, 2026-11-18)

- The migration creates `jobs.listing_refresh`, queues the one-off backfill, adds the setting `listings.refresh`,
  turns on the hourly schedule row `listings.detail_refresh` and raises the `realtyapi-redfin` daily credit limit
  from 300 to 600. Its NOTICE line gives the backfill counts.
- On-demand: `POST /api/listings/{id}/refresh` (the listing panel calls it). Interactive connector
  `realtyapi-redfin-refresh-now`. Bulk: connector `realtyapi-redfin-refresh`.
- Money guards: at 15,000 RealtyAPI credits in the period one alert (`listings.refresh_budget`, level alert).
  At 20,000 the bulk run sends on-demand rows only (level stop). A setting can lower both values, not raise them.
- Check the progress:
  `SELECT mode, state, count(*) FROM jobs.listing_refresh GROUP BY 1, 2 ORDER BY 1, 2;`
  `SELECT avg(photos_after - photos_before) FROM jobs.listing_refresh WHERE state = 'done';`
- After the backfill ends, set the daily limit back with the Jobs page if the owner wants it lower.

## Change of 2026-11-20: Salt Lake County and Lehi only, no price band

Owner decision (OWNER-DECISIONS.md, 2026-11-20): collect listings only in Salt Lake County and Lehi.
Stop the Ada County (Boise) collection and archive the Boise listings. Collect each for-sale listing at each
price, with detail data. The lead runs these steps. Use `./dc.sh exec -T db psql -X -U scout -d scoutguide`.

What the release changes:

- The area seed sets `collect = false` for `id-ada-county`. The Redfin plan file and its seed have no Ada tiles.
  The Zillow sweep has no Ada location. A Zillow sweep of Ada now stops with an error, so turn off its row.
- The Redfin search keeps each row at each price. Each new listing gets `in_band = true`.
- The Zillow band is 0 to 100,000,000 USD. Since the owner-and-other change of 2026-11-20
  (`scout/ops/runbooks/zillow.md`), the next sweep does not use the stored slices of the full search. It reads
  the full band as one slice and stores new slices. A sweep with no stored slice gets a credit limit of at
  least 90 (`FIRST_SWEEP_CREDITS`, a cap and not the cost).

### Step 1. Stop the Ada collection (before or after the deploy)

```sql
BEGIN;
-- Redfin and Zillow search parts of Ada.
UPDATE jobs.search_part SET enabled = false
 WHERE enabled AND area_id = (SELECT id FROM core.area WHERE slug = 'id-ada-county');
-- The Zillow sweep row of Ada and the Ada parcel point import.
UPDATE jobs.schedule SET enabled = false, updated_at = now()
 WHERE enabled AND (kind = 'parcel_points.ada'
       OR (kind = 'listings.zillow_sweep' AND area_id = (SELECT id FROM core.area WHERE slug = 'id-ada-county')));
UPDATE jobs.provider SET enabled = false, updated_at = now() WHERE key = 'ada-res-units';
-- Ada is no collection area. The lock keeps the value when an old seed runs again.
UPDATE core.area SET collect = false,
       locked_fields = CASE WHEN 'collect' = ANY (locked_fields) THEN locked_fields
                            ELSE array_append(locked_fields, 'collect') END,
       updated_at = now(), updated_by = 'owner'
 WHERE slug = 'id-ada-county';
COMMIT;
```

Check that no Saved Area added a collection area in Ada County. Each row of this query is a Boise pull.
Turn off its tiles and its `collect` flag if the owner agrees:

```sql
SELECT c.id, c.slug, c.name FROM core.area c, core.area ada
 WHERE ada.slug = 'id-ada-county' AND c.kind = 'custom' AND c.collect
   AND ST_Intersects(c.geom, ada.geom);
```

Note: with `collect = false`, the event sinks also keep no new event in Ada County (scout.ingest.event_match).

### Step 2. Archive the Boise listings

```sql
UPDATE core.listing l
   SET hidden_at = now(), hidden_by = 'archive:boise-2026-11-20', updated_at = now(), updated_by = 'owner'
  FROM core.area ada
 WHERE ada.slug = 'id-ada-county' AND l.hidden_at IS NULL
   AND (l.state = 'ID' OR ST_Intersects(l.geom, ada.geom));
```

Undo:

```sql
UPDATE core.listing SET hidden_at = NULL, hidden_by = NULL, updated_at = now(), updated_by = 'owner'
 WHERE hidden_by = 'archive:boise-2026-11-20';
```

### Step 3. After the deploy: no price band

```sql
UPDATE core.listing SET in_band = true WHERE NOT in_band;
```

The next refresh then queues the details of the listings that were out of the band. The next search run also
keeps the rows that the old code skipped (`out_of_band`), because each run normalizes each row again.
Check the setting `listings.detail_filter`. A minimum of square feet, beds or baths keeps land and small homes
out of the detail queue:

```sql
SELECT value FROM ops.setting WHERE key = 'listings.detail_filter';
```

### Step 4. Checks after the next runs

1. The Zillow slices of each area start at 0 and end at 100,000,000:

   ```sql
   SELECT a.slug, min((p.query ->> 'priceMin')::bigint) AS low, max((p.query ->> 'priceMax')::bigint) AS high,
          count(*) AS slices, sum(p.last_rows) AS rows
     FROM jobs.search_part p JOIN core.area a ON a.id = p.area_id
    WHERE p.provider_key = 'realtyapi-zillow' AND p.enabled
    GROUP BY a.slug ORDER BY a.slug;
   ```

   Expect `ut-lehi` and `ut-salt-lake-county`, each with low 0 and high 100000000.
   Also read the runs (`scout/ops/runbooks/zillow.md`, step 4): outcome `ok` and `complete_pull` true.
2. The detail queue. Each queued listing costs 1 credit:

   ```sql
   SELECT detail_state, count(*) FROM core.listing WHERE hidden_at IS NULL GROUP BY 1 ORDER BY 1;
   ```

3. No new skip with the reason `out_of_band`:

   ```sql
   SELECT count(*) FROM raw.record WHERE parse_error = 'out_of_band' AND last_seen_at > now() - interval '1 day';
   SELECT count(*) FROM core.listing_zillow WHERE skip_reason = 'out_of_band' AND last_seen_at > now() - interval '1 day';
   ```
