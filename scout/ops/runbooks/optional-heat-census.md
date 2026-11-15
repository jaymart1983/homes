# Runbook: price heat layer and Census demographics (work package OPT-HEAT)

This runbook is for the owner. An agent does not run these steps.
Run each command on the Unraid server in the Scout folder, like `scout/ops/runbooks/worker.md`.

Both parts are optional (PLAN.md section 13.9). Each part is off after install. Turn on a part only if you want it.

## What the package installs

| Part | State after install | Outbound requests |
|---|---|---|
| Setting `optional.price_heat` (map layer "Price heat") | `false` | 0. The layer reads the listing table only |
| Provider `census-acs` (host `api.census.gov`, path `/data/`, class `open_data`, 2 s gap, 40 requests each day) | Disabled | 0 until you enable it |
| Source `census-acs` (public domain, Census attribution text) | Installed | 0 |
| 12 measures `acs_*` in `core.metric_def` | Installed | 0 |
| Schedule `census.acs` (each 30 days, all areas) | Disabled | About 4 requests for each run |

Migration: `scout/db/migrations/1050_opt_heat_census.sql`. It creates no table.

## Part 1: price heat layer

1. Apply the migrations as usual (`scout/ops/runbooks/deploy.md`).
2. Turn on the layer. Use one of these two methods:
   - As admin, send `PUT /api/heat/config` with the body `{"enabled": true}` (the web app has no button yet).
   - Or use SQL:

     ```sh
     ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
       "UPDATE ops.setting SET value = 'true', updated_at = now(), updated_by = 'owner' WHERE key = 'optional.price_heat';"
     ```

3. Reload the map. The chip "Price heat" shows next to "Campgrounds". Tap it.
4. Check on the phone (manual test):
   - The cells show under the listing pins.
   - The legend shows a low value and a high value. "Price" and "$/sq ft" change the measure.
   - A move of the map loads new cells after a short wait.
   - The page has no horizontal scroll at 390 pixels.
5. To turn the layer off, set the value to `false`. The chip goes away after a reload.

Rules of the layer: only active and coming-soon listings in the price band, not hidden, no builder plans.
A cell needs 3 or more listings. The colors show the cell median between the 5th and the 95th percentile of the
cells in the view. Thus the colors are relative to the view, not fixed prices.

## Part 2: Census demographics for areas

1. Get a free Census Data API key at <https://api.census.gov/data/key_signup.html>.
   - Use your own e-mail address. The Census Bureau sends the key by e-mail.
   - Open the activation link in the e-mail. The key works only after this step.
2. Put the key in the worker env file `/mnt/user/appdata/scout/env/worker.env`:

   ```sh
   SCOUT_CENSUS_API_KEY=<the key from the e-mail>
   ```

   - Do not put the key in the repository.
   - Keep the file mode 600.
3. Restart the worker:

   ```sh
   ./dc.sh up -d --no-deps worker
   ```

4. Enable the provider and the schedule:

   ```sh
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "UPDATE jobs.provider SET enabled = true, updated_at = now() WHERE key = 'census-acs';
      UPDATE jobs.schedule SET enabled = true, next_due_at = now(), updated_at = now() WHERE kind = 'census.acs';"
   ```

   The global pause must be off too (`egress.global_pause`, see `worker.md`).
5. After about one minute, check the run and the values:

   ```sh
   q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
   q "SELECT id, outcome, requests_made, records_seen, rejects, error FROM jobs.run r
        JOIN core.source s ON s.id = r.source_id WHERE s.slug = 'census-acs' ORDER BY id DESC LIMIT 3;"
   q "SELECT a.slug, m.metric_key, m.value, m.period_start FROM core.area_metric m
        JOIN core.area a ON a.id = m.area_id WHERE m.metric_key = 'acs_population' ORDER BY a.slug;"
   q "SELECT host, outcome, count(*) FROM jobs.request_log WHERE provider_key = 'census-acs' GROUP BY 1, 2;"
   ```

   Expected result:
   - The run has outcome `ok` and 4 requests or fewer.
   - `ut-salt-lake-county`, `ut-lehi` and `id-ada-county` have a population value. The period start is `2020-01-01`
     (ACS 5-year 2020 to 2024).
   - The ledger shows only the host `api.census.gov`.
6. Compare the Salt Lake County population with the Census page <https://data.census.gov> (table B01003,
   2024 ACS 5-year). The two values must be equal. If they are not equal, stop the schedule and report the values.
7. Open More, then Compare. The group "people" shows the `acs_*` values (CMP-01 reads `core.area_metric`).
   The API route `GET /api/areas/{id}/demographics` also returns the values with period and source.
   Read the period from this API route. Compare can show the first year only (`2020`) until the lead agent
   assigns the period fix in `scout/scout/core/compare.py` (`_metric_period`, work package CMP-01).

### Errors

| Run error text | Cause | Action |
|---|---|---|
| `No Census API key` | The worker has no key | Do steps 2 and 3 |
| `The Census API sent a redirect` | The key is wrong or not activated | Open the activation link. Check the key. Do step 3 again |
| `The Census API returned HTTP 5xx` | The Census API is down | The queue tries again two times. Else wait one day |
| Outcome `blocked` with a pause reason | HTTP 403 or 429 | The provider pauses for one hour. Three blocks disable it. Check the key |

### Each year

The ACS 5-year data of a new year comes out in December. In January, change `year:` in
`scout/scout/connectors/census_acs_geographies.yaml` (for example 2024 to 2025) and deploy. The next run loads
the new period. The old period stays in `core.area_metric`. The API shows the newest period.

### Southeast Boise

`id-boise-southeast` has no Census geography yet. Census places do not cover a neighborhood. The connector can use a
list of census tracts (sums and shares only, no medians). To add it:

1. Open the Census TIGERweb map (<https://tigerweb.geo.census.gov/tigerwebmain/TIGERweb_main.html>) and find the
   2020 census tracts in Ada County (state 16, county 001) inside the Southeast Boise polygon.
2. Add one entry to `scout/scout/connectors/census_acs_geographies.yaml`:

   ```yaml
   id-boise-southeast: {state: "16", tracts: {county: "001", ids: ["001000", "001100"]}}
   ```

   The codes above are examples only. Use the 6-digit codes from step 1.
3. Ask an agent to run the connector tests. Then deploy.

## Undo

- Heat layer: set `optional.price_heat` to `false`.
- Census: disable the provider and the schedule. To remove the values:
  `DELETE FROM core.area_metric WHERE metric_key LIKE 'acs\_%';`
- The down part of the migration removes the rows of this package. It keeps the provider and the source when a ledger
  row or a raw record refers to them.
