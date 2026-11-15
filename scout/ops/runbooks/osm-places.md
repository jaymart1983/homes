# Runbook: OSM places load (work package PLC-02)

The worker loads OpenStreetMap places, lifecycle tags and campgrounds once each week.
It sends 3 Overpass queries to `overpass-api.de` in each run. A retry after HTTP 502, 503 or 504 can add 6 more.
The provider `osm-overpass` keeps a gap of 30 s between two requests. The code stops at 10 requests each day.
The provider and the schedule are off after install.

## Before you start

1. Deploy the release that has the migration `0390_plc_02_osm_places.sql` (see `deploy.md`).
2. Make sure that the area seed is loaded. The run stops with an error when the areas
   `ut-salt-lake-county`, `ut-lehi` or `id-ada-county` are not in `core.area`.
3. Load the Overture places first (work package PLC-01), if possible. The OSM load then merges into the Overture rows.
   The order is not necessary. The next weekly OSM run merges into Overture rows that arrive later.

## Enable the load

1. Open the Jobs page of the app as the admin.
2. Enable the provider `osm-overpass`. Do not change the gap (30000 ms) or the daily budget (10).
3. Enable the schedule `places.osm`. The interval is 7 days.
4. Start one run by hand from the Jobs page. Or wait for the scheduler.

## Check the first run

1. On the Jobs page, find the last run of the source `osm`. The outcome must be `ok`.
2. The run must show 3 requests. It can show up to 9 requests when the server was busy.
3. In the explorer, run this query:

   ```sql
   SELECT category, status_osm, count(*) FROM core.place
    WHERE field_source ? 'status_osm' GROUP BY 1, 2 ORDER BY 1, 2;
   ```

   Expect some rows with `status_osm = 'closed'` in Salt Lake County (research: 76 lifecycle closures in the Utah box).
4. Open the map. Open a place from OSM. The place card must show "© OpenStreetMap contributors".

## When a run fails

- Outcome `budget`: the provider sent 10 requests today. The next run is in 7 days. Do not raise the limit.
- Outcome `blocked`: Overpass answered HTTP 403 or 429. The worker paused the provider for 1 hour.
  After 3 blocks in sequence, the worker disables the provider. Wait one day. Then enable the provider again.
- Outcome `error` with "failed 3 times": the Overpass server was busy. The next weekly run tries again.
- Outcome `error` with "areas ... are not all in core.area": load `scout/db/seeds/areas.sql`.

## Licence

OpenStreetMap data is under the ODbL 1.0 licence. The UI must show "© OpenStreetMap contributors"
next to each place from OSM. The places API sends this text in the property `attribution`.
