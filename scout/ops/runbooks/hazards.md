# Runbook: Idaho hazard layers and hazard flags (work package PC-5)

Design: `docs/rebuild/design/subsystem-property-context.md` sections 2, 6.2 and 10 (row PC-5).

The worker imports five Idaho hazard layers into `core.ref_layer` and `core.ref_feature`.
The layer list is `scout/data/ref_layers_idaho.yaml`. The import code is the code of REF-01 (`ref-layers.md`).
The hazard job then writes the hazard flags of each listing to `core.listing_context`. The job sends no request.

| Connector and provider | Schedule kind | Host | Layer | Requests in one run (estimate) |
|---|---|---|---|---|
| `ref-fema-ada` | `ref_layers_idaho.fema_ada` | `hazards.fema.gov` | FEMA NFHL flood zones, Ada County box | Not known. The count query timed out on 2026-11-15. Budget 600 each day. |
| `ref-ada` | `ref_layers_idaho.ada` | `services2.arcgis.com` | Ada County `Wildland_Urban_Fire_Interface` (1 polygon) | 2 |
| `ref-boise` | `ref_layers_idaho.boise` | `services1.arcgis.com` | City of Boise `WildlandUrbanInterface` (2 polygons) | 2 |
| `ref-fema-nri` | `ref_layers_idaho.fema_nri` | `services.arcgis.com` | FEMA National Risk Index census tracts, v1.20 (145 tracts in the box) | about 7 |
| `ref-usgs` | `ref_layers_idaho.usgs` | `earthquake.usgs.gov` | USGS Quaternary faults, layer "Idaho" (72 lines in the box) | 2 |

The providers and the schedules are off after install. Each schedule repeats one time each year.
No host is a listing portal. Each request goes through `scout.egress` with a gap of 2 s for each host.

## Before you start

1. Deploy the release that has the migrations `0430_pc_5_hazards.sql` and `0431_pc_5_hazard_job.sql`
   (see `deploy.md`).
2. Do the REF-01 runbook `ref-layers.md` first. The Utah flags need the Utah layers.
3. Make sure that the image has the file `/opt/scout/data/ref_layers_idaho.yaml`:

   ```sh
   docker compose -p scoutv2 exec worker ls -l /opt/scout/data/ref_layers_idaho.yaml
   ```

## Enable the import

Do these steps for one connector at a time. Start with `ref-boise`, because it is the smallest.
Do `ref-fema-ada` last. The FEMA service often answers slowly.

1. Open the Jobs page of the app as the admin.
2. Enable the provider (for example `ref-boise`). Do not change the gap or the daily budget.
3. Enable the schedule with the same name (for example `ref_layers_idaho.boise`).
   The scheduler starts the first run within one minute.
4. Wait until the run ends. Then do the checks below.

If the Jobs page cannot change a provider, use the explorer SQL console as the admin:

```sql
UPDATE jobs.provider SET enabled = true, updated_at = now() WHERE key = 'ref-boise';
UPDATE jobs.schedule SET enabled = true, updated_at = now() WHERE kind = 'ref_layers_idaho.boise';
```

## Check each import

1. The outcome of the last run of the source on the Jobs page must be `ok`.
2. Run this query in the explorer:

   ```sql
   SELECT key, feature_count, imported_at, attribution, service_url
     FROM core.ref_layer WHERE key IN ('fema_flood_zones_ada', 'ada_wildfire_wui', 'boise_wildfire_wui',
                                       'nri_tracts_ada', 'usgs_faults_idaho') ORDER BY key;
   ```

   Expected counts on 2026-11-15: `ada_wildfire_wui` 1. `boise_wildfire_wui` 2. `nri_tracts_ada` 145.
   `usgs_faults_idaho` 72. `fema_flood_zones_ada`: not measured.

## Calculate the hazard flags

The worker job `hazards.compute` (connector `hazard-flags`) calculates the flags. No manual step is necessary.
The schedule is on after install. The job runs each 15 minutes. It has no provider and sends no request.
It runs also when the global pause is on.

Each run calculates only the listings with a changed input:

- a new listing, or a listing that moved
- a listing that got a parcel match
- a listing inside the box of a hazard layer that has a newer complete import

Thus the flags change in the 15 minutes after an import ends. A run with no change writes nothing.

Check the job with this query in the explorer. `missing` must be 0 after the first run.

```sql
SELECT (SELECT count(*) FROM core.listing l
         WHERE NOT EXISTS (SELECT 1 FROM core.listing_context c
                            WHERE c.listing_id = l.id AND c.hazards_at IS NOT NULL)) AS missing,
       (SELECT max(finished_at) FROM jobs.run r JOIN core.source s ON s.id = r.source_id
         WHERE s.slug = 'scout-hazards' AND r.outcome = 'ok') AS last_ok_run;
```

To calculate at once, run this command in the worker container. It reads the database settings of the worker.
It prints no password. It sends no request. The option `--force` calculates each listing again.

```sh
docker compose -p scoutv2 exec worker python -m scout.jobs.hazard_flags
```

## Check the known points

Add no listing for this check. Run this query in the explorer. It shows the flags of the listings nearest to the
test points. Compare only listings that are less than 100 m from a point.

```sql
WITH p(name, lon, lat) AS (VALUES ('SLC center', -111.8910, 40.7608), ('Emigration Canyon', -111.7411, 40.7894),
                                  ('Boise foothills', -116.1800, 43.6550))
SELECT p.name, round(ST_Distance(l.geom, ST_MakePoint(p.lon, p.lat)::geography)) AS m,
       c.flood_zone, c.liquefaction_class, c.wui_flag, c.nri_tract, c.nri_wildfire_rating
  FROM p CROSS JOIN LATERAL (SELECT * FROM core.listing ORDER BY geom <-> ST_MakePoint(p.lon, p.lat)::geography LIMIT 1) l
  LEFT JOIN core.listing_context c ON c.listing_id = l.id;
```

Expected values for a point within 100 m:

| Point | Flood zone | Liquefaction | WUI flag | NRI tract and wildfire rating |
|---|---|---|---|---|
| SLC center | X | H | false | none |
| Emigration Canyon | X or unknown | none | true | none |
| Boise foothills (-116.1800, 43.6550) | the NFHL value | none | true (Boise IR1) | 16001000202, Relatively High |

Record the counts and the results in `docs/rebuild/phase-3-report.md`.

## Rules of the flags

- A layer answers only inside its import box and after a complete import. Outside, the value is null.
- Ada County has two WUI layers: `ada_wildfire_wui` and `boise_wildfire_wui`. The WUI flag is false only when
  the two layers have a complete import and no polygon contains the point. With one layer only, a point
  outside its polygons gets null. A point inside a polygon gets true at once.
- No NFHL polygon at a point gives the flood zone "unknown", never "X".
- Idaho has no liquefaction layer and no fault rupture zone layer. These values stay null in Idaho.
- The Salt Lake City parcel field `WUI` can set the WUI flag to true. The real values of the field are not
  verified. The code reads Y, YES, TRUE, T and 1 as yes, and N, NO, FALSE, F and 0 as no.
- The insurance model (PC-7) uses the Idaho wildfire rule: inside the Ada or Boise WUI polygon, or a tract
  wildfire rating of "Relatively High" or higher (`HazardFlags.idaho_wildfire`).

## When a run fails

Do the steps of the section "When a run fails" in `ref-layers.md`. The FEMA NFHL service answered HTTP 504 two
times on 2026-11-15. The worker tries a 5xx answer again 2 times, 5 minutes apart. If `ref-fema-ada` fails each
year, Idaho flood zones stay "unknown".

## Licence and display

- FEMA National Risk Index: planning use only. The map and the panel must show the attribution
  "FEMA National Risk Index, version 1.20 (December 2025), accessed on the import date. Not endorsed by FEMA."
  The import date is `core.ref_layer.imported_at`.
- The research found no licence text for the Ada County, City of Boise, USGS and FEMA NFHL layers.
- Each hazard layer has a note "For reference only. Not a site study." The map must show it.
