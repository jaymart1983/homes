# Runbook: listing reconcile alerts (work package L7)

The owner runs these steps on the Unraid host. An agent never runs them.
These steps send no request to RealtyAPI.

Background (`docs/rebuild/design/subsystem-listings.md` section 6.5, code `scout/scout/ingest/reconcile.py`):

- After each refresh, the worker checks each collection area (Salt Lake County, Lehi, Ada County).
  The table `jobs.run_area` has one row for each area of each run.
- Only a complete area counts a miss. Two misses in sequence set a listing to `off_market`.
  The setting `listing_miss_limit` can change this to 3.
- An area is not complete when one of these checks fails (the codes are in `jobs.run_area.reasons`):

| Code | Meaning |
|---|---|
| `part_missing` | The run did not read each enabled search part of the area. |
| `part_full` | A part returned `nextPage` true or 900 rows or more. Split the part (`search-parts.md`). |
| `repeated_rows` | One part returned the same listing two or more times, for example on page 1 and page 2. |
| `count_mismatch` | The source returned a row with no property id. The unique count differs from the part sum. |
| `part_count_change` | A part count changed by more than 30 percent from the last complete run. |
| `area_count_change` | The area count changed by more than 30 percent from the last complete run. |
| `no_rows` | The area returned no row. |

- A row with a property id that fails the schema check does not make the area incomplete.
  The run counts no miss for that listing, and its miss count goes to 0.
  The warning "Listing rows of ... failed the schema check" (`listings.row_rejects`) gives the count.
- Each sighting sets the miss count of a listing to 0. A sighting also counts when the run skipped the row
  (for example outside the area or out of the price band) or rejected it. Thus the misses are always in sequence.

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 1. Read the last results

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select ra.run_id, a.slug, ra.complete, ra.reasons, ra.source_rows, ra.unique_rows, ra.previous_rows,
          ra.misses, ra.off_market, ra.held
     from jobs.run_area ra join core.area a on a.id = ra.area_id
    order by ra.run_id desc, a.slug limit 12"
```

## 2. A count changed by more than 30 percent

An alert "Listing count changed by more than 30 percent" names the area and the parts.
The area stays incomplete until the counts agree with the last complete run again.
Thus no listing of the area becomes `off_market` while the alert repeats.

1. Compare the counts in step 1 with the RealtyAPI dashboard and with the Redfin app on a phone.
   Do not open a portal page on a computer of the home network for this check.
2. If the source lost rows (for example a vendor fault), do nothing. Wait for the next refresh.
3. If the new count is correct (the market changed), accept the new count. Replace `<area slug>`:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "update jobs.search_part set last_rows = null
       where provider_key = 'realtyapi-redfin'
         and area_id = (select id from core.area where slug = '<area slug>')"
   ```

   The next refresh then has no baseline for the area. It counts misses and writes new counts.

## 3. Counts do not agree (count_mismatch or repeated_rows)

While this alert repeats, no listing of the area becomes `off_market`. Other listing data still updates.

1. Read the worker log for the run. Search for "rejects" and for "is full".
2. If the same rows fail the schema check each day, the response structure may have changed.
   Contact the lead agent with the run id. Do not change a setting.
   A model fix in the code ends the alert.
3. If `repeated_rows` repeats, a part may return the same listing on two pages. Split the part (`search-parts.md`).

## 3a. Rows failed the schema check (listings.row_rejects)

The area stays complete. The listings of these rows count no miss.

1. If the warning comes on one day only, do nothing.
2. If the same count comes each day, contact the lead agent with the run id. Do not change a setting.

## 4. Change the miss limit

The limit is 2 or 3. Another value gives 2.

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update ops.setting set value = '3', updated_at = now(), updated_by = 'user:owner'
    where key = 'listing_miss_limit'"
```

## 5. A listing kept its status at the miss limit

`jobs.run_area.held` counts these listings. A listing keeps its status when it is hidden, when a person
locked its status, or when a source with a better trust rank wrote the status.
The status changes at the next complete miss after the hide or the lock goes away.
