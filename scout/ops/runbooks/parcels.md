# Runbook: turn on the parcel connectors (work package PC-4)

The owner runs these steps on the Unraid host. An agent never runs them.
These steps send no request to RealtyAPI. The parcel connectors read the APN from the stored listing detail.

Background (`docs/rebuild/design/subsystem-property-context.md` sections 5 and 7):

- Four free county and city ArcGIS layers give the parcel values of a listing:
  - `slco_parcels`: Salt Lake County `Land/MapServer/1`. Market value, taxable value, tax rate.
  - `slc_parcels`: Salt Lake City parcel layer. Zoning and flags. Values only when the county layer fails.
  - `ugrc_lir_utah`: UGRC SGID `Parcels_Utah_LIR` (Lehi). Market value, no taxable value, no tax rate.
  - `ada_parcels`: Ada County `Parcels/FeatureServer/5`. Value and the seller's homeowner exemption.
- The connector sends the APN query first. It sends the point query only when there is no APN or no hit.
  Then it sends a 5 m buffer query.
- Migration `0360_pc_4_parcel_providers.sql` adds four providers. Each provider is off after install:

| Provider | Host | Path prefixes | Gap | Daily budget |
|---|---|---|---|---|
| `slco-gis` | `apps.saltlakecounty.gov` | `/slcogis/rest/services/` | 2 s | 3,000 |
| `slc-gis` | `maps.slc.gov` | `/server/rest/services/` | 2 s | 2,000 |
| `arcgis-services1` | `services1.arcgis.com` | `/99lidPhWCzftIe9K/`, `/WHM6qC35aMtyAAlN/`, `/taguadKoI1XFwivx/` | 2 s | 2,000 |
| `arcgis-services2` | `services2.arcgis.com` | `/dgGjZc6xAH5m5JyP/`, `/nAPVXppTJAHM40Se/` | 2 s | 3,000 |

The egress client refuses each other path on these hosts before the DNS query.

## 1. Cost

| Item | Cost |
|---|---|
| County and city GIS layers | 0 USD |
| RealtyAPI | 0 credits. PC-4 sends no RealtyAPI request. The APN comes from the stored detail response. |

The RealtyAPI cost line uses credits, not the PRO plan (PLAN.md row PC-4). Only `floodInfo` (work package PC-7)
uses RealtyAPI credits in the property context. It has its own monthly cap of 200 calls.

## 2. Before you start

1. You deployed a release that has the migration `0360_pc_4_parcel_providers.sql`. Check:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select count(*) from public.schema_migrations where version = '0360'"
   ```

   The result must be `1`. If it is `0`, deploy the new release first (`deploy.md`).
2. Check the provider rows:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select key, enabled, hosts, path_prefixes, min_gap_ms, daily_request_budget from jobs.provider
       where key in ('slco-gis','slc-gis','arcgis-services1','arcgis-services2') order by key"
   ```

   Each row must show `enabled = f` and the values of the table above.

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 3. Turn on the providers

1. Turn on the four providers:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "update jobs.provider set enabled = true, updated_at = now()
       where key in ('slco-gis','slc-gis','arcgis-services1','arcgis-services2')"
   ```

2. The global pause must be off for any request. Do not change it in this runbook.

## 4. Check the first results

Run the check after the first area report or parcel job.

1. Check the request ledger:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select host, outcome, count(*) from jobs.request_log
       where provider_key in ('slco-gis','slc-gis','arcgis-services1','arcgis-services2')
         and at > now() - interval '1 day' group by 1, 2 order by 1, 2"
   ```

   Expected: outcome `ok` for each host. A `denied` row means a path outside the prefixes. Report it.
2. Check the stored layer errors (an ArcGIS error object can come with HTTP 200):

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select external_id, payload->>'kind', payload->>'detail', last_seen_at from raw.record
       where entity_type = 'parcel' and parse_status = 'reject' order by last_seen_at desc limit 20"
   ```

3. Check the matches:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select parcel_match, count(*) from core.listing_context group by 1 order by 1"
   ```

## 5. When a host blocks the requests

- An HTTP 403 or 429 pauses the provider. Three blocks in sequence disable it. The owner gets a notice.
- Wait 7 days. Then turn the provider on again (step 3) and run one report.
- If it fails again, keep the provider off. The panel then shows the county and city links only.

## 6. Record of the manual test (2026-11-14)

The build agent ran the connector code on the Mac against the four layers. It sent 23 requests with a gap of
2.5 s for each host. The points and APNs come from the stored RealtyAPI detail responses (no new RealtyAPI request).

| Area | Point query | APN query | Note |
|---|---|---|---|
| Salt Lake City, parcel `15134280190000` | 1 parcel | 1 parcel | County: market 351,800, taxable 193,490, rate 0.009611, tax year 2026, zoning R-2. |
| Salt Lake City, a condo (`16061110250000`) | 1 parcel, a different parcel (common area) | 1 parcel, unit 505 | The point falls on the common-area parcel. The APN query gives the unit. |
| Kearns (`21181300010000`) | 1 parcel | 1 parcel | Rate 0.01396, tax district ABQ. |
| Lehi (`656210123`) | 1 parcel | 1 parcel | LIR `PARCEL_ID` is the 9-digit Redfin APN. |
| Lehi (`406210101`) | 1 parcel, a different parcel (tax exempt) | 1 parcel | The point falls on a neighbor parcel. The APN query gives the house. |
| Lehi (`529490103`) | 1 parcel | 1 parcel | |
| Boise (`R9437750042`) | 1 parcel | 1 parcel | Ada `PARCEL` keeps the R prefix. Exemption 125,000. |
| Meridian (`R5417101220`) | 1 parcel | 1 parcel | |
| Kuna (`R1610600460`) | 1 parcel | 1 parcel | |

Result: each point and each APN returned exactly 1 parcel. The APN formats of Redfin match the layer keys in
the three counties for these 9 listings. Work package PC-10 (test T1) can use this record.
The Salt Lake City layer has `TOTAL_FULL_MKT` = 355,000 and `FULL_MKT_TOTAL_LAND` = 82,700 for the test parcel.
The fallback stores 82,700 as the land value only, never as the market value.
