# Runbook: Utah reference layers (work package REF-01)

The worker imports nine Utah reference layers into `core.ref_layer` and `core.ref_feature`:
FEMA flood zones, UGS fault lines and fault rupture zones, SGID liquefaction, the FFSL wildfire boundary,
and the TRAX and FrontRunner lines and stations. The layer list is `scout/data/ref_layers.yaml`.

Five connectors do the import, one for each publisher. Each connector has a provider, a source and a schedule
with the same name. The providers and the schedules are off after install.

| Connector and provider | Schedule kind | Host | Requests in one run (estimate) |
|---|---|---|---|
| `ref-fema` | `ref_layers.fema` | `hazards.fema.gov` | about 750 (3,721 polygons, 5 in each request) |
| `ref-ugs` | `ref_layers.ugs` | `services.arcgis.com` | about 5 |
| `ref-ugrc` | `ref_layers.ugrc` | `services1.arcgis.com` | about 10 |
| `ref-ffsl` | `ref_layers.ffsl` | `services.arcgis.com` | about 3 |
| `ref-uta` | `ref_layers.uta` | `maps.rideuta.com` | about 8 |

The counts come from the feature counts in the import box on 2026-11-14. Each run repeats one time each year.
No host is a listing portal. Each request goes through `scout.egress` with a gap of 2 s for each host.

## Before you start

1. Deploy the release that has the migrations `0370_ref_01_ref_layers.sql` and `0371_ref_01_fema_budget.sql`
   (see `deploy.md`). The second migration sets the daily budget of `ref-fema` to 2,400 requests.
2. Make sure that the image has the file `/opt/scout/data/ref_layers.yaml`. Run this command:

   ```sh
   docker compose -p scoutv2 exec worker ls -l /opt/scout/data/ref_layers.yaml
   ```

3. Make sure that the global pause is off (`ops.setting` key `egress.global_pause`).

## Enable the import

Do these steps for one connector at a time. Start with `ref-uta`, because it is the smallest.

1. Open the Jobs page of the app as the admin.
2. Enable the provider (for example `ref-uta`). Do not change the gap or the daily budget.
3. Enable the schedule with the same name (for example `ref_layers.uta`).
   The schedule has no due time, so the scheduler starts the first run within one minute.
4. Wait until the run ends. The FEMA run can take 45 minutes or more.
5. Do the checks below. Then do the steps for the next connector.

If the Jobs page cannot change a provider, use the explorer SQL console as the admin:

```sql
UPDATE jobs.provider SET enabled = true, updated_at = now() WHERE key = 'ref-uta';
UPDATE jobs.schedule SET enabled = true, updated_at = now() WHERE kind = 'ref_layers.uta';
```

## Watch the worker memory during the first FEMA run

The run keeps each fetched feature in memory until it writes the data. The FEMA layer has 3,721 polygons.
The worker can use much memory during this run.

1. Start the `ref-fema` run last, when no other large run is active.
2. Run this command each 5 minutes during the run:

   ```sh
   docker stats --no-stream "$(docker compose -p scoutv2 ps -q worker)"
   ```

3. If the memory use goes above 80 % of the container limit, disable the schedule `ref_layers.fema`.
   Then tell the build lead. Do not raise the container limit by yourself.
4. If the container stops for lack of memory, the run has outcome `error` after the worker starts again.
   The old features stay. Disable the schedule `ref_layers.fema` and tell the build lead.
5. Record the largest memory value in `docs/rebuild/phase-3-report.md`.

## Check each run

1. Find the last run of the source on the Jobs page. The outcome must be `ok`.
2. Run this query in the explorer:

   ```sql
   SELECT key, feature_count, imported_at, attribution FROM core.ref_layer ORDER BY key;
   ```

   Each layer of the connector must have a feature count above 0, an import time and an attribution.
   Expected counts on 2026-11-14: `fema_flood_zones` 3,721. `ugs_faults` 1,376. `ugs_fault_rupture_zones` 24.
   `sgid_liquefaction` 43. `ffsl_wildfire_wui` 113. `uta_trax_stations` 58. `uta_frontrunner_stations` 8.
   `uta_trax_lines` 4. `uta_frontrunner_lines` 4.
3. After all five connectors ran, check the test points of `docs/rebuild/research/slc.md` section 10.2.
   Run this command in the worker container:

   ```sh
   docker compose -p scoutv2 exec worker python - <<'EOF'
   import asyncio, psycopg
   from scout.connectors.ref_layers_utah import point_facts
   from scout.jobs.config import load_worker_settings
   POINTS = {"SLC center": (-111.8910, 40.7608), "Rose Park": (-111.9238, 40.7902),
             "East bench": (-111.8540, 40.7500), "Holladay": (-111.8247, 40.6688),
             "Emigration Canyon": (-111.7411, 40.7894), "Lehi": (-111.8508, 40.3916)}
   async def main():
       conninfo = load_worker_settings().conninfo("ref-01-check")
       async with await psycopg.AsyncConnection.connect(conninfo) as conn:
           for name, (lon, lat) in POINTS.items():
               f = await point_facts(conn, lon, lat)
               print(name, f.flood_zone, f.liquefaction_class, f.fault_rupture_zone, f.wildfire_wui)
   asyncio.run(main())
   EOF
   ```

   The command reads the database settings of the worker. It prints no password.
   Expected values (slc.md 10.2 and the REF-01 point queries of 2026-11-14):

   | Point | Flood zone | Liquefaction | Rupture zone | Wildfire boundary |
   |---|---|---|---|---|
   | SLC center | X | H | False | False |
   | Rose Park | X | H | | |
   | East bench | X | VL | True | |
   | Holladay | X | VL | True | |
   | Emigration Canyon | X | None (no polygon) | | True |
   | Lehi | X | M | | |

4. Record the counts and the point results in `docs/rebuild/phase-3-report.md`.

## When a run fails

- Outcome `blocked`: the server answered HTTP 403 or 429. The worker paused the provider.
  After 3 blocks in sequence, the worker disables the provider. Wait one day. Then enable the provider again.
- Outcome `error` with "allow_shrink": a layer has less than half of its earlier features, or no feature.
  The run kept the old features. Look at the source page of the layer. If the change is correct,
  start one run with the params `{"allow_shrink": true}`.
- Outcome `ok`, but the run is not complete: the source returned fewer usable features than ids.
  A feature with no geometry or with a wrong geometry type is not usable. The run counts it as a reject.
  The run kept the old features and the old import time of that layer. The next run tries again.
- Outcome `error` with "is not an object id list": the id answer of the server had an unknown shape.
  The run kept the old features. Open the layer URL in a browser and look at the service state.
- Outcome `error` with "larger than the response limit": one feature alone is too large.
  Set a larger `max_offset_deg` for the layer in `scout/data/ref_layers.yaml` and deploy again.
- Outcome `error` with "HTTP 5xx" or "no complete response": the worker tries again 2 times, 5 minutes apart.

## Licence and display

- Each layer row has an attribution text. The map must show it with the layer.
- Each hazard layer has the note "For reference only. Not a site study." The map must show it.
- UGRC SGID data is under CC BY 4.0. The research found no terms for the FEMA, UGS hazard, FFSL and UTA layers.
