# Runbook: residential parcel points (work package AI-9)

The worker loads one point for each parcel with its housing units into `core.parcel_point`.
The cluster rule of AI-11a reads this table. The load runs one time each year.
The three providers and the three schedules are off after install.

| Source | Connector | Provider and source | Requests for one import | Limit each day |
|---|---|---|---|---|
| Salt Lake County parcel layer (B3) | `parcel-points-slco` | `slco-res-units` | About 165 pages and 1 row count. 200 or fewer. | 80 |
| Lehi City parcel layer 51 (B4) | `parcel-points-lehi` | `lehi-res-units` | About 14 pages and 1 row count. 20 or fewer. | 30 |
| Ada County Assessor files (B5) | `parcel-points-ada` | `ada-res-units` | 2 files and 8 or fewer fill requests | 12 |

The sum of the three limits for one import is 230 requests.
One Salt Lake County run reads 30 pages or fewer. Its schedule starts a run each 12 hours.
Thus the Salt Lake County import needs 6 runs in 3 days.
Only one run of a source can import at one time. A second run ends `blocked` and sends no request.

## Before you start

1. Deploy the release that has the migration `0470_ai_9_parcel_points.sql` (see `deploy.md`).
2. Make sure that the global pause is off when you want the load to run.

## Enable the load

1. Open the Jobs page of the app as the admin.
2. Enable the providers `slco-res-units`, `lehi-res-units` and `ada-res-units`.
   Do not change the gaps (3000 ms, 3000 ms, 10000 ms) or the daily budgets (80, 30, 12).
3. Enable the schedules `parcel_points.slco`, `parcel_points.lehi` and `parcel_points.ada`.
   The interval is 12 hours for Salt Lake County and 1 day for the two others.
   A complete import moves the next due time 365 days forward.
4. Wait for the scheduler. Or start one run of each connector by hand from the Jobs page.
   Start the Salt Lake County run two times each day until its state is `idle`.
   Do not start a third run on the same day unless a run failed.

## Check the import

1. In the explorer, open `jobs.parcel_point_import`. Each row shows the state of one source.
   - `running`: an import is in progress. `pages_done` and `cursor_value` show the position.
   - `idle` with a value in `completed_at`: the import is complete.
   - `held`: read `hold_reason`. See "When the state is held".
2. After the three imports are complete, run this query in the explorer:

   ```sql
   SELECT source_slug, point_count, res_count, unit_sum, as_of, completed_at
     FROM jobs.parcel_point_import ORDER BY source_slug;
   ```

   Values on 2026-11-15 (the sources change each year):
   - `slco-res-units`: about 329,600 points and about 577,000 units.
   - `lehi-res-units`: about 27,000 points. About 26,900 are residential, with about 30,000 units.
   - `ada-res-units`: about 228,000 points. About 184,000 are residential.
3. Check the Sugar House box of the design (2,669 units on 2026-11-14). Run this query:

   ```sql
   SELECT sum(units) FROM core.parcel_point
    WHERE county_fips = '49035' AND is_res
      AND geom_m && ST_Transform(ST_MakeEnvelope(-111.8605, 40.7213, -111.8519, 40.7279, 4326), 5070);
   ```

   The design value counts each parcel that touches the box. This query counts each parcel with its point in the box.
   Thus the result is lower: about 2,200 units on 2026-11-15. A result from 2,000 to 2,400 is correct.
4. Check the Ada rule. The count of residential points must be within 2 % of the residential parcels of the file:

   ```sql
   SELECT res_count FROM jobs.parcel_point_import WHERE source_slug = 'ada-res-units';
   ```

   On 2026-11-15 `resichar.dbf` had 184,210 distinct parcels. A result from 180,526 to 187,894 is correct.

## Params of a run

| Param | Use |
|---|---|
| `restart: true` | Start a new import now, in each state. |
| `allow_shrink: true` | Accept a held import with `hold_kind` `result`. The run sends no request. |
| `refresh_days` | Age of the last complete import, in days, that permits a new import. Default 365. Minimum 30. |
| `max_pages` | Maximum count of page requests of this run. Default 30 for Salt Lake County, 1000 for the two others. |

A run sends no request when the last complete import is younger than `refresh_days`.

## When the state is held

The admins get a notice. A held import sends no request. Read `hold_kind` and `hold_reason` in `jobs.parcel_point_import`.

### `hold_kind` is `result`

The import read all pages, but the result is not safe. The import removed no old point.
`hold_reason` gives one of these causes:

- The import read more or fewer rows than the row count of the layer (a difference of more than 1 % and more than 5 rows).
  Possible cause: the server ended a page list early.
- More than 5 % of the rows are parcels that the import read before.
  Possible cause: the county loaded the layer again in the days of the import, so the object ids changed.
- The result has 0 points, or fewer than half of the earlier points.

The count checks also apply to the first import. The Ada County import has no count check.

1. Open the source layer in a browser and check that the layer has data.
2. If `hold_reason` names a row count, start a run with `restart: true`. The import then reads all pages again.
3. If the result has fewer points and it is correct, start a run with `allow_shrink: true`.
   The run then removes each old point that the import did not read.
4. If the result is not correct, wait some days. Then start a run with `restart: true`.

### `hold_kind` is `limit`

The import reached the request limit of one import (200, 20 or 10) before the last page.
The usual cause is two or more lost runs (see "When a run fails").
`allow_shrink: true` does not change this import, because the import did not read all pages.

1. Open the Jobs page and read the errors of the last runs of the connector. Find the cause.
2. Start a run with `restart: true`. The import reads all pages again (about 166 requests for Salt Lake County).

## When a run fails

- Outcome `budget`: the provider sent its limit of requests today. The run of the next day continues.
- Outcome `blocked` with "Another run ... is in progress": a run of the same source was active. No step is necessary.
- Outcome `blocked`: the provider is off or paused, or the server answered HTTP 403 or 429.
  The worker pauses the provider after HTTP 403 or 429. After 3 blocks in sequence, the worker disables it.
  Wait one day. Then enable the provider again. The import continues at its position.
- Outcome `error` with "limit of one import": the import sent more requests than the limit of the table above.
  This error shows one time. The state is then `held` with `hold_kind` `limit`. See "When the state is held".
- Outcome `error` with "An Ada County file is not readable": the Assessor changed a file. Tell the build agent.
- A server error after the first page of a run does not show as an error. The run stores its pages and ends `ok`.
  The next run tries the same page again. If the same page fails first in the next run, that run shows the error.
- The row count request fails after the last page: the run stores its pages and ends `ok`. The state stays `running`.
  The next run reads the empty last page again and asks for the row count again (2 requests).
- A lost run: outcome `timeout`, or outcome `error` with "The run stopped before the end" (worker stop, deploy) or with a database error.
  A lost run stores no page and no position. The next run reads the same pages again.
  The requests of the lost run stay in the ledger, and they count for the limit of one import.
  The Salt Lake County import needs about 166 requests and a run sends 30 or fewer. Thus the limit of 200 has room for one lost run.
  After a second lost run, the import gets the state `held` with `hold_kind` `limit`.
  Do not deploy and do not stop the worker while a Salt Lake County run is active.
  A run of 30 pages needs 90 seconds or more, because the gap between two requests is 3 seconds.

## Record of the build research (2026-11-15)

The design asked for three decisions at build. The agent sent about 25 read requests to the public hosts to make them.

1. **File download for Salt Lake County.** No county or UGRC file download has `num_housing_units`.
   The search covered the ArcGIS Online items of the county organization and of UGRC.
   The only official sources are feature layers. The UGRC LIR layer has `HOUSE_CNT`, which does not count apartment units.
   Thus the import pages `Land/MapServer/1` with `num_housing_units > 0`: 329,628 parcels, 577,346 units, 165 pages.
   The layer answers `returnCountOnly=true` with `{"count":329628}` (checked again on 2026-11-15 for the row count check).
   Lehi layer 51 answers 26,998 rows for 26,191 different `PARCELID` values (3.0 % of the rows repeat a parcel).
   Thus the check for parcels that the import read two times permits 5 %.
   The layer does not support `returnCentroid`. Thus the import reads a generalized polygon (`maxAllowableOffset` about 2 m),
   computes a point inside it and drops the polygon.
2. **Lehi layer 51 or UGRC LIR.** Layer 51 counts the units. LIR counts the buildings.

   | Parcel | Layer 51 `TOTAL_UNIT_COUNT` | LIR `HOUSE_CNT` |
   |---|---|---|
   | 664110005 | 440 | 17 |
   | 653370021 | 344 | 20 |
   | 456780001 | 330 | 5 |
   | 536720002 | 317 | 8 |
   | 457030006 | 232 | 5 |

   Thus the import uses layer 51. The LIR path is not built. The LIR residential count for Lehi was 27,370
   (27,149 Residential and 221 Apartment and Condo), equal to the design value.
3. **Layer 51 also counts rooms and storage units.** `TOTAL_UNIT_COUNT` is more than 0 for hotels (1,580 units),
   storage sites (2,502 units), offices and shops. The design rule `TOTAL_UNIT_COUNT > 0` would count them as homes.
   Thus `is_res` also needs a housing value in `PROP_TYPE` (the list `LEHI_RES_TYPES` in `parcel_points.py`).
4. **Ada County.** `parcelpointspublic.zip` holds a PointZ shapefile with 224,645 points in the projection
   "NAD 1983 Idaho-Ada County" (US feet). `resichar.dbf` has 185,840 rows for 184,210 parcels.
   4,104 of these parcels (2.2 %) have no point in the points file. The Ada County parcel layer has most of them.
   Thus the import asks that layer for their centroids (6 requests of 800 parcels).
   `resichar.dbf` has the field `NOOFDWELLI` (1 to 5). The units of a parcel are the sum of this field.

## Licence

- Salt Lake County: Assessor disclaimer. Information only, no resale, no sublicense, no commercial reproduction.
- Lehi City: no licence text found. Personal use only.
- Ada County Assessor: "Do not re-distribute this record."

The app stores only parcel number, unit count, type code and one point. It stores no owner name and no address.
