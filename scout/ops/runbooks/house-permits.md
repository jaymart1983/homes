# Runbook: house permits in the area report (work package AI-6)

The owner runs these steps. An agent never runs them.
Design: `docs/rebuild/design/subsystem-area-intel.md` sections 3.2, 3.4 and row AI-6.

## 1. What the part does

- A new favorite or the button "Get area report" creates a report with the part `house_permit`.
- The worker sends the primary parcel query of the area and one query to the permit layer of the city.
- Only two cities have a permit layer:

| Layer | City | State | Limits |
|---|---|---|---|
| `slc_bldg_permits` | Salt Lake City | `stale` | Open permits from 2021-01-04 to 2025-04-03 only |
| `boise_hi_permits` | Boise | `active` | High-impact permits only, mostly commercial |

- A permit is "on the house" when its parcel number equals the parcel number of the listing parcel,
  or when its point is inside the parcel polygon.
- All other cities get the city permit link and the parcel number only.
- An empty result does not prove that no permit exists. Use the city permit search.
- Cost: 0 USD. The part sends no RealtyAPI request.

## 2. Turn the part on

The part needs no step of its own. It runs when these steps are done:

1. The parcel providers are on (`scout/ops/runbooks/parcels.md`).
2. The layer catalog passed its metadata check (`scout/ops/runbooks/gis-layers.md`).
   The layers `slc_bldg_permits` and `boise_hi_permits` then have the state `stale` and `active`.

3. The city links are loaded (`scout/ops/runbooks/city-links.md`). Without them the part shows no city
   permit link.

Check the last house permit results:

```sql
SELECT r.id, r.listing_id, r.state, r.summary -> 'house_permit' ->> 'status' AS status,
       r.summary -> 'house_permit' ->> 'count' AS permits
  FROM core.listing_report r
 WHERE 'house_permit' = ANY (r.parts)
 ORDER BY r.requested_at DESC
 LIMIT 10;
```

Status values: `found`, `empty`, `no_layer` (the city has no layer) and `not_checked` (each source failed,
or the listing has no parcel).

## 3. Shovels (optional, off after install)

The report can ask Shovels for permits. This query is off until test T2 passes
(`docs/rebuild/design/subsystem-property-context.md` section 4.4, work package PC-10).

Facts:

- The setting `permits.shovels_pass_areas` holds the areas with a passed test T2. The install value is `[]`.
- The limit is 400 credits each calendar month. The limit is in code and in the table `jobs.shovels_usage`.
  No setting can raise it.
- This release has no Shovels client. The API host and the credit rule are not known before test T2.
  With a pass area and no client, the report shows the Shovels state `no_connector` and sends nothing.
- Never change to a paid Shovels plan.

After test T2 passes for an area:

1. Record the result in `docs/rebuild/research/shovels-test.md`: the API host, the credit rule and the area.
2. Ask the developer to add the Shovels client and its egress provider row.
3. Add the area slug to the setting. Example for Lehi:

   ```sql
   UPDATE ops.setting
      SET value = '["ut-lehi"]'::jsonb, updated_at = now(), updated_by = 'owner'
    WHERE key = 'permits.shovels_pass_areas';
   ```

   Valid slugs: `ut-salt-lake-county`, `ut-lehi`, `id-ada-county`.

4. Read the credit counter:

   ```sql
   SELECT month, credits, requests, refused FROM jobs.shovels_usage ORDER BY month DESC LIMIT 3;
   ```

Turn Shovels off again:

```sql
UPDATE ops.setting SET value = '[]'::jsonb, updated_at = now(), updated_by = 'owner'
 WHERE key = 'permits.shovels_pass_areas';
```
