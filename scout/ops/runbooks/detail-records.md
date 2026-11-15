# Runbook: tax history from the stored listing details (work package PC-3)

This runbook is for the owner. The lead agent does not contact the server.

The detail job (`scout/ops/runbooks/listing-details.md`) stores one detail response for each new listing.
The module `scout/scout/connectors/realtyapi_normalize_records.py` reads that stored response and writes
the tax paid each year to `core.tax_history`. It sends 0 requests and uses 0 credits.

## 1. What runs with no action

- Each detail that the detail job or the first-load import writes also gets its `core.tax_history` rows.
- A failure of the tax rows keeps the detail. The run log then counts it in `errors` under `records`.
- The insurance model (PC-7) reads the Redfin insurance estimate, the pool flag and the house facts from the
  same stored response.

## 2. Reprocess (one time after the first deploy of phase 3, and after an error)

Do this step one time after the deploy that adds PC-3, if listing details were written before that deploy.
Do it again when a run log shows `records` in its error counts.

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh run --rm -T worker python -m scout.connectors.realtyapi_normalize_records
```

1. Read the last log line. It gives the counts and ends with `Requests: 0`.
2. Exit code 0 means that each listing was written.
3. Exit code 1 means that some listings were busy or had an error. Run the command again after the active
   listing run ends.
4. To write one listing only, add `--listing-id <id>`. Repeat the option for more listings.

The command is safe to repeat. A row with no change gets no new `updated_at` value.

## 3. Checks

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "SELECT count(DISTINCT listing_id) AS listings, count(*) AS tax_rows, min(roll_year), max(roll_year)
     FROM core.tax_history"
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "SELECT count(*) AS details_with_tax_and_no_row FROM core.listing_detail d
    WHERE jsonb_array_length(coalesce(d.tax_history, '[]'::jsonb)) > 0
      AND NOT EXISTS (SELECT 1 FROM core.tax_history t WHERE t.listing_id = d.listing_id)"
```

The second count is 0 after a reprocess with exit code 0, except for listings whose tax years are all
outside 1990 to 2100.

## 4. Rules that the owner must know

- A column that a person locked keeps its value. A hidden row stays hidden.
- A year that a newer response no longer has keeps its row. The worker role cannot delete a tax row.
- A value that a newer response no longer has keeps its stored value. This applies to the APN, the tax paid,
  the land value and the improvement value. A value outside the range of its column counts as no value.
  To remove a wrong stored value, correct the row by hand.
- The request ledger `jobs.request_log` gets no row from this module.
