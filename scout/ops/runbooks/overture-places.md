# Runbook: turn on the Overture places load (work package PLC-01)

The owner runs these steps on the Unraid host. An agent never runs them.
The load costs 0 USD. It sends no request to RealtyAPI or to a listing portal.

Background (`docs/rebuild/design/subsystem-area-intel.md` sections 5.3, 6.6 and 7.1):

- Overture Maps publishes a places release each month. A release stays in the public bucket for 60 days.
- The connector `overture-places` reads only the host `overturemaps-us-west-2.s3.us-west-2.amazonaws.com`
  through the egress module. It reads the footer of each file and then only the byte ranges of the row
  groups that touch the Utah box (Salt Lake County and Lehi) or the Boise box (Ada County).
- DuckDB reads the downloaded parts on the worker. DuckDB has no network access (external access off,
  no extension load, configuration locked).
- Filters: confidence 0.7 or more, the target categories of `scout/data/place_categories.yaml`, points
  inside the collection polygons. A record with BrightQuery as its only source is hidden. Duplicates
  (same group, similar name, 30 m or less) are merged. A place that is absent in 2 releases in sequence
  gets the Overture vote `gone`. `permanently_closed` rows stay and show as closed.
- Migration `0380_plc_01_overture_places.sql` adds these rows. Each one is off after install:

| Row | Value |
|---|---|
| Provider `overture-s3` | Host `overturemaps-us-west-2.s3.us-west-2.amazonaws.com`, class `open_data`, gap 1 s, 200 requests each day |
| Source `overture` | Licences CDLA-Permissive-2.0, Apache-2.0, CC0-1.0. Trust rank 70 (OSM is 60 and wins). |
| Schedule `places.overture` | Every 7 days. The connector loads the newest release that is 7 days old or more. |

## 1. Size of one load

Measured on 2026-11-14 with release `2026-10-21.0` (Salt Lake Valley box, through the egress client):
37 requests and about 52 MB. The full load of both regions is about 40 requests and about 60 MB (estimate).
A weekly run of a release that is loaded already sends 1 request (the release list).
The worker writes the parts to a temporary folder in `/tmp` and deletes the folder after the run.
The files are sparse, so they use only the downloaded bytes. Set `SCOUT_OVERTURE_WORK_DIR` in
`worker.env` to use another folder.

## 2. Before you start

1. You deployed a release that has the migration `0380_plc_01_overture_places.sql`. Check:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select count(*) from public.schema_migrations where version = '0380'"
   ```

   The result must be `1`. If it is `0`, deploy the new release first (`deploy.md`).
2. The area seed must be loaded (the place city areas use it). Check:

   ```sh
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select count(*) from core.area where slug in ('ut-salt-lake-county','ut-lehi','id-ada-county')"
   ```

   The result must be `3`.

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 3. Turn on the provider and the schedule

1. Turn on the provider:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "update jobs.provider set enabled = true, updated_at = now() where key = 'overture-s3'"
   ```

2. Turn on the schedule and make it due now:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "update jobs.schedule set enabled = true, next_due_at = now(), updated_at = now()
       where kind = 'places.overture'"
   ```

3. The global pause must be off for any request. Do not change it in this runbook.

## 4. Check the first load

Run the checks about 15 minutes after step 3.

1. The run:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select id, outcome, complete_pull, requests_made, records_seen, rows_created, rejects, error
        from jobs.run where source_id = (select id from core.source where slug = 'overture')
       order by id desc limit 3"
   ```

   Expected: outcome `ok`, `complete_pull = t`, about 40 requests, about 20,000 to 30,000 records (estimate).
2. The ledger. Each request must have one row of this host:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select host, outcome, count(*), sum(bytes) from jobs.request_log
       where provider_key = 'overture-s3' and at > now() - interval '1 day' group by 1, 2"
   ```

3. The loaded release of each region:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select region, release, records, loaded_at from jobs.overture_load order by loaded_at desc"
   ```

4. The places and the hidden rows:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select category, status, coalesce(hidden_by, 'visible') as state, count(*) from core.place
       where source_id = (select id from core.source where slug = 'overture')
       group by 1, 2, 3 order by 1, 2, 3"
   ```

   Expected: rows with `rule:brightquery-only` and `rule:duplicate`. About 15 percent of the food places
   are BrightQuery-only (695 of 4,484 in the Salt Lake Valley box, release 2026-10-21.0).

## 5. Record E-13 for the phase 3 gate

PLAN.md row P3-GATE asks for an E-13 capture after the first places load. Run `capture.sh` as in the
gate runbook. The capture must show only the Overture host for this load.

## 6. When something fails

- `The bucket has no release that is 7 days old or more`: the bucket had a new release only. Wait for the
  next weekly run.
- HTTP 412 on a Range request: Overture replaced a file during the run. The next run starts again.
- HTTP 403 or 429: the provider pauses. Three blocks in sequence disable it, and you get a notice.
  Wait 7 days. Then turn the provider on again (step 3).
- To load a release again (for example after a filter change in `place_categories.yaml`), set the
  schedule params to `{"force": true}`, run it once, then set the params back to `{}`.
  A reprocess job (no request) also applies a new category file to the stored raw records.

## 7. Record of the manual measurement (2026-11-14)

The build agent ran `tests/connectors/test_overture_places_live.py` on the Mac. The test used the real egress
client and a test database for the ledger. Release `2026-10-21.0`, Salt Lake Valley box
(-112.15, 40.45, -111.75, 40.82), no polygon clip:

| Value | Result | Expected (research/poi.md 5.3) |
|---|---|---|
| Food and drink places, not `permanently_closed`, confidence 0.7 or more | 4,484 | 4,484 ± 5 % |
| BrightQuery-only among them (hidden) | 695 | 695 ± 5 % |
| Target records in the box (all categories) | 11,629 | |
| `permanently_closed` target rows kept | 383 | |
| Requests (all to the Overture host, each with a ledger row) | 37 | |
| Bytes | 51,655,493 | |
