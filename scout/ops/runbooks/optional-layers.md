# Runbook: optional layers and place data (work package OPT-LAYERS)

This runbook is for the owner. An agent does not run these steps.
Run each command on the Unraid server in the Scout folder, like `scout/ops/runbooks/worker.md`.

Each part is optional (PLAN.md section 13.9, question Q9). Each part is off after install.
Turn on a part only if you want it. Each part has its own switch. No part needs another part.

## What the package installs

| Part | Provider (switch) | Host | Key | Schedule (off) | Requests |
|---|---|---|---|---|---|
| Crime layer, Boise | `opt-crime-boise` | `services1.arcgis.com` (one layer path) | None | `optional.crime_boise`, each day | About 7 for each run |
| Air quality layer | `airnow` | `www.airnowapi.org`, path `/aq/data/` | Free AirNow key | `optional.air_quality`, each hour | 2 for each run, 100 each day at most |
| Weather layer | `nws-weather` | `api.weather.gov`, path `/gridpoints/` | None | `optional.weather`, each 3 hours | 6 for each run, 120 each day at most |
| Google place IDs | `google-place-ids` | `places.googleapis.com`, path `/v1/places:searchText` | Google key | `optional.google_place_ids`, each day | 100 for each run and 300 each day at most |
| Utah DABS licences | `utah-dabs` | None. File import | None | None. You start it | 0 |

- Migration: `scout/db/migrations/1080_opt_layers_providers.sql`. It creates one table, `jobs.google_place_lookup`.
- The three map layers use `core.ref_layer` and `core.ref_feature`.
- The Jobs page shows each provider with its switch. You can also use the SQL commands below.
- The global pause must be off for each part with requests (`egress.global_pause`, see `worker.md`).

Helper for the checks:

```sh
q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
```

To turn on a provider and its schedule (example: weather):

```sh
q "UPDATE jobs.provider SET enabled = true, updated_at = now() WHERE key = 'nws-weather';
   UPDATE jobs.schedule SET enabled = true, next_due_at = now(), updated_at = now() WHERE kind = 'optional.weather';"
```

To check the last runs of a part (example: weather):

```sh
q "SELECT r.id, r.outcome, r.requests_made, r.records_seen, r.rejects, r.error FROM jobs.run r
     JOIN core.source s ON s.id = r.source_id WHERE s.slug = 'nws-weather' ORDER BY r.id DESC LIMIT 3;"
q "SELECT host, outcome, count(*) FROM jobs.request_log WHERE provider_key = 'nws-weather' GROUP BY 1, 2;"
```

## Part 1: weather layer (no key)

1. Turn on the provider `nws-weather` and the schedule `optional.weather` (commands above).
2. After about one minute, check the run. Expected result: outcome `ok`, 6 requests, host `api.weather.gov` only.
3. Reload the map. The chip "Weather" shows. Tap it. Six points show with a temperature label:
   Salt Lake City, West Valley City, Sandy, Lehi, Boise and Southeast Boise.
4. Tap a point. The card shows the forecast of the next periods and the source "National Weather Service (NOAA)".

Notes:

- The service often returns HTTP 500 or 503 for one grid cell for a short time. That point then keeps its old
  forecast. The run log has a warning. The next run corrects it.
- A point that got no new forecast for 12 hours does not show on the map. Thus an old forecast never shows as "Now".
- The points and their grid cells are in `scout/data/optional_layers.yaml`. If a point returns HTTP 404 in each run,
  open `https://api.weather.gov/points/<lat>,<lon>` in a browser, read `gridId`, `gridX` and `gridY`, and ask an
  agent to change the file.

## Part 2: air quality layer (free key)

1. Create a free AirNow API account at <https://docs.airnowapi.org/account/request/>. AirNow sends the key by e-mail.
   Save the key in Bitwarden.
2. Put the key in the worker env file `/mnt/user/appdata/scout/env/worker.env` (mode 600):

   ```sh
   SCOUT_AIRNOW_API_KEY=<the key>
   ```

3. Restart the worker: `./dc.sh up -d --no-deps worker`.
4. Turn on the provider `airnow` and the schedule `optional.air_quality`.
5. Check the run. Expected result: outcome `ok`, 2 requests, host `www.airnowapi.org` only.
6. Compare one monitor with the AirNow page <https://www.airnow.gov> for the same hour (for example Hawthorne in
   Salt Lake City). The AQI values must agree. If they do not agree, turn off the schedule and report the values.
7. Reload the map. The chip "Air" shows. Each monitor has the AQI as its label and the AQI color.

Notes:

- AirNow data are preliminary and are not fully verified. The card shows this note in the tooltip of the source line.
- A complete run is the truth. A monitor with no value in a complete run leaves the map. The shrink guard of the
  other reference layers does not apply to this layer.
- A monitor that no run saw for 3 hours does not show on the map. Thus an old AQI never shows as a current value.
- The request form was written from the AirNow documentation. No agent sent a request, because no key existed.
  Step 5 is thus the first live test. A run error with the text `error object` means a wrong key or a wrong query.

## Part 3: crime layer, Boise (no key)

1. Turn on the provider `opt-crime-boise` and the schedule `optional.crime_boise`.
2. Check the run. Expected result: outcome `ok`, about 7 requests, host `services1.arcgis.com` only.
3. Reload the map and go to Boise. The chip "Crime" shows. The points have three colors: person, property, society.
4. Tap a point. The card shows the crime group, the charge, the severity and the date. It shows no address.

Notes:

- The source is the layer "BPD Crimes" of the City of Boise. It has one point for each charge. The police moved each
  point to the nearest street and removed the locations of crimes of a sexual nature. It is not a full crime record.
- The layer holds the last 90 days. An older point leaves the layer at the next run.
- Utah has no crime layer. The research of 2026-11-15 found no public point layer with current data for
  Salt Lake County or Lehi. When a police department publishes one, ask an agent to add an entry to
  `scout/data/ref_layers_optional.yaml` and a provider row.

## Part 4: Google place IDs (Google key, read the terms first)

The connector asks Google for the place ID of each restaurant, coffee shop, bar, wine bar, brewery, winery and
distillery. The place card then opens the exact place with "Open in Google Maps". Scout stores the ID only.

Before you turn it on:

1. Read the Google policy page <https://developers.google.com/maps/documentation/places/web-service/policies>.
   The research (`docs/rebuild/research/poi.md`, attack 3) found a terms risk: the pages do not say if a stored
   place ID can be used together with a map that is not a Google map. Scout uses the ID only in a link to Google Maps.
   Decide if you accept this.
2. In the Google Cloud console, enable "Places API (New)" in a project with billing.
3. Create an API key. Restrict it to "Places API (New)". Save it in Bitwarden.
4. Set a quota for "Text Search" requests of 300 each day in the console. This is a second limit outside Scout.
5. Put the key in `/mnt/user/appdata/scout/env/worker.env`:

   ```sh
   SCOUT_GOOGLE_PLACES_API_KEY=<the key>
   ```

6. Restart the worker: `./dc.sh up -d --no-deps worker`.

First run (small test):

1. Turn on the provider only: `q "UPDATE jobs.provider SET enabled = true WHERE key = 'google-place-ids';"`
2. Set the schedule to 10 places and turn it on:

   ```sh
   q "UPDATE jobs.schedule SET params = '{\"limit\": 10}', enabled = true, next_due_at = now()
       WHERE kind = 'optional.google_place_ids';"
   ```

3. Check the run. Expected result: outcome `ok`, 10 requests or fewer.
4. Check the results: `q "SELECT outcome, count(*) FROM jobs.google_place_lookup GROUP BY 1;"`
5. After one day, open the Google Cloud billing report. The SKU must be "Places API Text Search Essentials (IDs Only)"
   with a cost of 0 USD. If another SKU or a cost shows, turn off the provider and report it.
6. If the cost is 0 USD, remove the limit: `q "UPDATE jobs.schedule SET params = '{}' WHERE kind = 'optional.google_place_ids';"`

Limits in the code (a setting can lower them only):

- The field mask is always `places.id`. A response with another field stops the requests of the run. The worker
  then turns off the provider and writes a notification. Open the Google Cloud billing report. Turn on the provider
  again only when the cost is 0 USD.
- 100 requests for each run. 300 requests for each day.
- One lookup for each place in 365 days. A place with no Google match does not cost a request each day.
- A place that gives HTTP 400 gets the outcome `error`. It gets a new lookup after 30 days.
- A failure after the first good answer (HTTP 5xx, 403, 429 and others) stops the requests of the run. The run ends
  `ok` and keeps the lookups that were done. The run log has a warning with the cause. HTTP 403 or 429 also pauses
  the provider.
- Three places in sequence with HTTP 400 stop the requests. A wrong key gives HTTP 400 for each place: the run
  then ends `error` and writes no lookup.
- About 7,000 places need about 24 days for the first pass (estimate).

## Part 5: Utah DABS licence import (manual export)

The Utah Department of Alcoholic Beverage Services publishes its licence list as a Looker Studio report. It has no
file URL. Thus the import reads a file that you export.

1. Open the report <https://lookerstudio.google.com/reporting/ccc2b0df-c8e9-4d37-9e23-8c13c4061560>.
2. Open the menu of the licence table (three dots at the top right of the table). Select "Export", then "CSV".
   If the table has no export function, ask DABS for a CSV file of the current licences.
3. Check the header row of the file. The import needs a business name column (for example "DBA" or "Business Name")
   and a licence type column ("License Type"). It also uses address, city, county, ZIP code, status and licence number.
4. Copy the file to the server, for example to `/mnt/user/appdata/scout/import/dabs/dabs.csv`.
5. Turn on the switch: `q "UPDATE jobs.provider SET enabled = true WHERE key = 'utah-dabs';"`
6. Run the import in a one-time worker container. The folder is mounted read-only:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh run --rm -T -v /mnt/user/appdata/scout/import/dabs:/import:ro \
     worker python -m scout.connectors.optional.utah_dabs_import /import/dabs.csv
   ```

7. Read the last log line. It must say `The DABS import ended ok` and `Requests: 0`.
8. Check the result:

   ```sh
   q "SELECT parse_status, parse_error, count(*) FROM raw.record r JOIN core.source s ON s.id = r.source_id
       WHERE s.slug = 'utah-dabs' AND r.is_current GROUP BY 1, 2 ORDER BY 3 DESC;"
   q "SELECT name, city, alcohol_licence FROM core.place WHERE alcohol_licence IS NOT NULL ORDER BY name LIMIT 20;"
   ```

   - `ok`: the row has a place.
   - `skipped`, `no_place_match`: Scout has no place with this name and address. The import creates no place.
   - `skipped`, `outside_area`: the row is not in Salt Lake County or Lehi.
   - `skipped`, `not_active`: the licence is expired, closed or revoked.
9. Read 20 matched rows. Each licence must belong to the right place. Report each wrong match.
10. Reload the map and open the card of a matched place. The card shows the line "Licence: ..." with the licence types.

Errors:

| Text | Cause | Action |
|---|---|---|
| `The provider utah-dabs is disabled` | The switch is off | Do step 5 |
| `The export file has no column for: ...` | The header names are not known | Send the header row to an agent. The agent adds the names to `HEADER_NAMES` |
| `The export file is not UTF-8 text` | The file is an Excel file | Export as CSV |
| `DabsShrinkError` | The file matches fewer than half of the places of the last import | Check the file. If it is correct, add `--allow-shrink` |

Notes:

- The import keeps only the mapped columns. A contact name, a phone number or a mail address of the file is not stored.
- A new import replaces the old values. A place that left the file loses its licence value.
- A closed business can stay on the DABS list for up to 12 months (`research/amenity-clusters.md`). The licence is
  thus not an open-status vote. It is a text value on the place only.

## Undo

- Each part: turn off the provider and the schedule. The map chip goes away after a reload. The stored data stays.
- To remove the features of a layer: `q "DELETE FROM core.ref_layer WHERE key = 'air_quality';"`
  (keys: `crime_boise`, `air_quality`, `weather_forecast`). The features go with the layer row.
- To remove the Google place IDs that this connector wrote:

  ```sh
  q "UPDATE core.place p SET google_place_id = NULL
      WHERE p.field_source ->> 'google_place_id' = (SELECT id::text FROM core.source WHERE slug = 'google-place-ids');
     DELETE FROM jobs.google_place_lookup;"
  ```

- To remove the DABS licences: import a CSV file with the header row and one row outside the area, with
  `--allow-shrink`. Or use SQL in the same form as above with the column `alcohol_licence` and the slug `utah-dabs`.
- The down part of the migration removes the rows of this package. It keeps a provider and a source when a ledger
  row, a run or a raw record refers to them.
