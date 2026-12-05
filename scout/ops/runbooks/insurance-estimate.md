# Runbook: insurance estimate and flood line (work package PC-7)

Scout calculates a home insurance estimate for each listing (`subsystem-property-context.md` section 6).
Each value is an estimate, not a quote. The estimate job sends no request.
The floodInfo batch sends RealtyAPI requests (1 credit each). It is off after install.

| Item | Value |
|---|---|
| Migration | `0540_pc_7_insurance.sql` |
| Seed | `scout/db/seeds/property_context.sql` (PC-1). The model needs it. |
| Estimate job | Connector `insurance-estimate`, schedule `insurance.estimate`, each day, on after install, no provider |
| floodInfo batch | Connector `realtyapi-floodinfo`, schedule `insurance.floodinfo`, each day, off after install |
| floodInfo provider | `realtyapi-redfin` (the listing budget applies) |
| floodInfo cap | 200 calls each calendar month (America/Denver), in code (`scout/scout/jobs/usage.py`) |
| Output table | `core.insurance_estimate` (one row for each listing and model version) |

## What the estimate job does

1. Each day the job finds each listing whose estimate is missing or older than an input.
   Inputs: the listing, the detail, the hazard flags, the parcel, the floodInfo record,
   the calibration setting `insurance.k_area` and the model constants.
2. It calculates the HO-3 range, the flood line and the earthquake line. It writes `core.insurance_estimate`.
3. A listing with no known county (not Salt Lake County, Utah County or Ada County) gets no row.
4. A listing with no square feet and no price gets a row with no HO-3 values (`inputs.status = no_coverage_input`).

## What the floodInfo batch does

1. It selects listings with no floodInfo result:
   - each listing that a person saved (favorite), first, and
   - each active listing in a FEMA A or V zone (`core.listing_context.flood_zone`, from PC-5).
2. It needs an APN (from the detail, else from the matched parcel) and a known county. Other listings get no call.
   The batch sends the APN as the source gives it. An APN can have letters, digits, spaces, dots, dashes,
   colons and slashes, and 40 characters at most. A listing with another APN gets no call.
3. It stops at 200 calls in the month. The zone backfill takes at most the rest of the cap divided by the days
   that remain in the month. Saved listings do not wait for this pace.
4. An HTTP 400 or 404 gives a stored record with no data. That listing gets no second call.
5. Each result goes to `raw.record` (source `realtyapi-floodinfo`, `external_id` `listing:<id>:floodinfo`).
   The batch then writes `core.listing_context.flood_factor` and the estimate of the listing.
6. A tap in the app or an MCP tool never starts a call.
7. When another run of `realtyapi-redfin` is open (search, details), the run sends no call and ends "ok".
   The schedule is then due again after 15 minutes. The daily time of the schedule moves to that time.

## Before the first use

1. Deploy the release that has the migration `0540_pc_7_insurance.sql` (see `deploy.md`).
2. Load the seed `property_context.sql`, if the deploy did not load it (the same steps as `gis-layers.md` step 2):
   1. On the Mac, copy the seed file of the deployed release to the server:
      `scp scout/db/seeds/property_context.sql root@<unraid address>:/mnt/user/appdata/scout/seeds/property_context.sql`.
   2. On the server, load the seed. The seed is idempotent.

      ```sh
      ./dc.sh exec -T db psql -X -q -U scout -d scoutguide -v ON_ERROR_STOP=1 \
        < /mnt/user/appdata/scout/seeds/property_context.sql
      ```

3. Run the hazard job first (`hazards.md`). Without a flood zone, no listing is in an A or V zone.
4. Count the listings in an A or V zone (explorer):

   ```sql
   SELECT count(*) FROM core.listing_context
    WHERE upper(btrim(flood_zone)) ~ '^(A|AE|AH|AO|AR|A99|A[0-9]{1,2}|V|VE|V[0-9]{1,2})$' OR flood_sfha;
   ```

   If the count is more than 200, the backfill takes more than one month (design section 6.3, floodInfo rule 4).

## Turn on the floodInfo batch (owner decision)

Do this only when you accept the cost: up to 200 credits each month (about 0.50 USD at the PRO plan price of 49 USD for 20,000 requests, estimate).

1. In the explorer, run:

   ```sql
   UPDATE jobs.schedule SET enabled = true, updated_at = now() WHERE kind = 'insurance.floodinfo';
   ```

2. The next scheduler tick queues the batch. The provider `realtyapi-redfin` must be on, and the global pause off.
3. Check the Jobs page the next day:
   - The usage panel of `realtyapi-redfin` shows the floodInfo calls of the month and the cap of 200.
   - The run of `realtyapi-floodinfo` shows its request count.
4. To turn it off, run the same statement with `enabled = false`.

## Commands in the worker container

No command sends a request.

1. Calculate each stale estimate now:

   ```sh
   docker exec scoutv2-worker-1 python -m scout.records.insurance
   ```

2. Calculate each estimate again, also with no input change (for example after a seed change):

   ```sh
   docker exec scoutv2-worker-1 python -m scout.records.insurance --force
   ```

3. Calculate one listing:

   ```sh
   docker exec scoutv2-worker-1 python -m scout.records.insurance --listing 12345
   ```

## Check the result

Run this query in the explorer:

```sql
SELECT listing_id, ho3_low, ho3_mid, ho3_high, flood_low, flood_mid, flood_high, flood_source,
       flood_required, calibrated, inputs ->> 'construction' AS construction, inputs -> 'factors' AS factors
  FROM core.insurance_estimate ORDER BY computed_at DESC LIMIT 20;
```

## Calibration (PC-8)

PC-8 writes the setting `insurance.k_area` as JSON, for example `{"49035": 1.08}`.
A value from 0.1 to 10 for a county FIPS code applies to each listing of that county.
The next estimate run writes each estimate again, because the setting is newer than the rows.

## Limits that you must know

- The estimate is not a quote. Its accuracy is not known before the calibration (design section 6.5).
- Construction: brick only when the Lehi parcel or the MLS text names brick, masonry, stone, block or concrete
  and no frame or wood. Else the model uses frame.
- Roof age: "known" only when the MLS roof text names a new or replaced roof, or a year. Else the high value is
  multiplied by 1.15.
- The floodInfo prices are probably USD each year. The unit is not confirmed.
- The APN form that RealtyAPI accepts for Utah County (Lehi) is not verified. No Lehi detail response was tested.
  Utah County shows a serial as `13:023:0112`. The parcel layer has `130230112`. The batch sends the APN
  with no change. After the first batch with a Lehi listing, do this check:

  ```sql
  SELECT r.payload -> 'query' ->> 'apn' AS apn, r.payload ->> 'error' AS error, r.parse_status
    FROM raw.record r JOIN core.source s ON s.id = r.source_id
   WHERE s.slug = 'realtyapi-floodinfo' AND r.payload -> 'query' ->> 'fipsCode' = '49049';
  ```

  If each Lehi row has the error `http_404` or `no_data`, tell the build agent. The batch must then send the
  digits-only APN.
- These listings have an APN that the batch refuses. The count is 0 in the usual case:

  ```sql
  SELECT count(*)
    FROM core.listing l
    LEFT JOIN core.listing_detail d ON d.listing_id = l.id
    LEFT JOIN core.listing_context c ON c.listing_id = l.id
    LEFT JOIN core.parcel p ON p.id = c.parcel_id
   WHERE coalesce(nullif(btrim(d.parcel_apn), ''), nullif(btrim(p.apn_raw), '')) !~ '^[A-Za-z0-9 .:/-]{1,40}$';
  ```
- The OpenFEMA values are costs of existing policies. They are not a price for a new buyer.
- A zone that is unknown or D gives no OpenFEMA flood line.
- Condos get the HO-3 model too. An HO-6 model does not exist.
