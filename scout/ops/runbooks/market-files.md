# Runbook: compare view and market numbers (work package CMP-01)

This runbook is for the owner. An agent does not run these steps. Each command runs on the Unraid server
in the Scout folder, or in the Scout app.

## What the package installs

| Part | State after install | Requests |
|---|---|---|
| Provider `realtor-research-files` (host `econdata.s3-us-west-2.amazonaws.com`, path `/Reports/Core/`) | Disabled | 0 until you enable it |
| Provider `redfin-data-center` (host `redfin-public-data.s3.us-west-2.amazonaws.com`) | Disabled, with a pause reason | 0. Keep it off until Redfin answers in writing |
| Zillow research files | Not installed. `files.zillowstatic.com` is on the deny list in code | 0 |
| Schedule `market.realtor_files` (each 7 days, county file) | Disabled | 1 request for each run |
| Schedule `market.redfin_files` | Disabled | 0 |
| Schedule `market.app_stats` (each day) | Enabled | 0. It reads the listing tables only |
| Seed `scout/db/seeds/compare_reference.sql` (climate normals and AQI days for Ada County and Salt Lake County) | Not loaded | 0 |

## Steps

1. Apply the migrations as usual (`scout/ops/runbooks/deploy.md`). Migration `1030_cmp_01_market.sql` adds the rows above.
2. Load the reference seed after the area seed:

   ```sh
   docker exec -i "$(dbc)" psql -X -q -U scout -d scoutguide -v ON_ERROR_STOP=1 < scout/db/seeds/compare_reference.sql
   ```

3. Read the attribution text of the Realtor.com data library in a browser: <https://www.realtor.com/research/data/>.
   - If the text differs from the text in `core.source.attribution` (slug `realtor-research`), change the row in the
     Data view of the Scout app. The compare view shows this text.
   - If the terms do not permit personal use of the files, do not do step 4.
4. Enable the Realtor.com provider and the schedule in the Data view, or with SQL:

   ```sql
   UPDATE jobs.provider SET enabled = true, updated_at = now() WHERE key = 'realtor-research-files';
   UPDATE jobs.schedule SET enabled = true, next_due_at = now(), updated_at = now() WHERE kind = 'market.realtor_files';
   ```

5. Optional, one time: load the county history (about 104 MB, one request). Queue one run with the params
   `{"files": ["county_history"]}` from the Jobs view. The ZIP history file (about 838 MB) is not permitted.
6. Open More, then Compare. The default cards show Southeast Boise and Salt Lake County.
   - Southeast Boise has no row in the Realtor.com county file. Its Realtor.com cells show the Ada County value
     with the text "Value of Ada County".
   - The Scout listing cells use the last 30 days of the Scout listings in the price band 225,000 to 1,200,000 USD.

## Redfin Data Center

- Send one question to the Redfin data contact (`economics@rocket.com`, research/boise-compare.md section 4.1):
  "Can a private person load the Data Center CSV files each month for personal use?"
- Keep the provider disabled until the written answer permits it. Then:

  ```sql
  UPDATE jobs.provider SET enabled = true, pause_reason = NULL, updated_at = now() WHERE key = 'redfin-data-center';
  UPDATE jobs.schedule SET enabled = true, next_due_at = now(), updated_at = now() WHERE kind = 'market.redfin_files';
  ```

- A run reads the first 40 MB of the neighborhood file and the city file (HTTP Range). The area map
  `scout/data/market/area_map.csv` names the Redfin regions: Southeast Boise (503904), Barber Valley (767849)
  and seven city rows by name. Check the column names of the first run in the raw records. The loader accepts
  the names of research/boise-compare.md section 4.1 and some alternatives.
- If Redfin refuses, leave the provider off. The view and the tables do not change.

## Checks

- `SELECT outcome, requests_made, records_seen, rows_created FROM jobs.run r JOIN core.source s ON s.id = r.source_id WHERE s.slug = 'realtor-research' ORDER BY r.id DESC LIMIT 3;`
- `SELECT host, count(*) FROM jobs.request_log WHERE provider_key IN ('realtor-research-files', 'redfin-data-center') GROUP BY host;`
  The result shows only `econdata.s3-us-west-2.amazonaws.com`, and the Redfin host only after step "Redfin".
- `SELECT count(*) FROM core.market_stat m JOIN core.source s ON s.id = m.source_id WHERE s.slug = 'scout-listings';`
  The count grows each day after the first `market.app_stats` run.

## Area map

- `scout/data/market/area_map.csv` maps a source region to a Scout area slug. Add a row to compare more areas.
- Realtor.com has county and ZIP rows only. A ZIP row fills a Scout area only when you add a mapping row.
  A ZIP area is not the same as a city or a neighborhood. Add a note in the row when you use a ZIP as a proxy.
