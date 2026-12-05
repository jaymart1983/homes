# Runbook: Zillow as a second listing source (work package Z-01)

Owner decision: OWNER-DECISIONS.md, Listings, "Zillow as a second source" and "First pull".
Redfin stays the main source. Zillow adds FSBO, auction, bank owned and builder spec homes.
Owner, 2026-11-20: the sweep pulls only the homes that Redfin lacks (the owner-and-other search). No full Zillow sweep.
Redfin and Zillow share the credits of one RealtyAPI account.

The owner runs each step on Unraid, in the folder of the deployed repository. An agent never runs these commands.
`scout/ops/dc.sh` runs docker compose with the current release (scout/ops/runbooks/deploy.md).

## What the code does

- The daily sweep reads `zillow.realtyapi.io/search/byaddress` (For Sale, `listingType=By_Owner_and_Other`,
  0 to 100,000,000 USD) for Salt Lake County and Lehi. Owner, 2026-11-20: no price band, no Ada County collection,
  and only the owner-and-other homes: FSBO, new construction, foreclosures and auctions. No agent listings.
  It splits the price range until each search has 1,000 rows or fewer.
  It keeps the slices in `jobs.search_part` (provider `realtyapi-zillow`). The query of each slice holds its
  `listingType`. Slices of another search (the full search of the first pull, or of the sweep before
  2026-11-20) do not count: the sweep then starts from the full band as one slice.
  Expected cost: about 1 to 5 credits for each area each day (one page for each 200 rows).
- Each Zillow row gets a listing by the address and ZIP code, then by a point less than 40 m away,
  then by the house number and ZIP code. The zpid goes to `core.listing_external_id` (scheme `zillow`).
- A Zillow row with no match becomes a Zillow-only listing only when it is active, a built home, inside a
  collection area. Each price counts. A row with marketing status `offMarket` never becomes an active listing.
- `core.listing_source_price` keeps the price of each source. `core.listing.list_price` shows the newer price.
- `core.listing_zillow` keeps the state of each zpid, with the reason when a row has no listing.
- A Redfin row of a listing with a Zillow price goes through the same price rule (the sink router in
  `scout/scout/connectors/zillow/sink.py`). The shown price thus does not change each day between the two sources.
- When Redfin lists a home that was Zillow-only, the zpid moves to the Redfin listing. The Zillow-only listing
  becomes `off_market` with the status text "Zillow: same home as listing <id>". It keeps its marks and notes.
- A Redfin listing that the owner-and-other search does not return keeps its Redfin status. The miss rule
  (`scout/scout/connectors/zillow/reconcile.py`) applies only to Zillow-only listings. Its Zillow price is no longer
  refreshed. A newer Redfin price change wins, and after 7 days with no sighting the Zillow price is not used.
- A Zillow-only listing that the search does not return in two complete sweeps becomes `off_market`. This also
  applies to the Zillow-only agent listings of the full sweep before 2026-11-20, and to a FSBO home that changes
  to an agent listing. When Redfin lists the home, the Redfin merge usually finds the listing by its address and
  Redfin then sets its status.
- "Open in Zillow": a listing with a zpid gets `https://www.zillow.com/homedetails/<zpid>_zpid/`. A listing with no
  zpid gets the address link `https://www.zillow.com/homes/<address slug>_rb/` (2026-11-20). The server never opens it.

## Step 1. Preconditions

1. The Redfin first load is in the database (work package L14). The Zillow import and the sweep refuse to run
   while no listing has a Redfin id.
2. The worker image has this package. The migration `1020_z01_zillow_source.sql` ran.
3. A database backup is less than 24 hours old (`ops.backup_log`).

## Step 2. Import the first pull (0 requests)

1. Copy the folder `.realtyapi-samples/zillow-2026-11-14/` from the laptop to
   `/mnt/user/appdata/scout/import/zillow-2026-11-14/` on Unraid. Keep the mode 700 on the folder.
2. Run the import in a one-time worker container:

   ```sh
   scout/ops/dc.sh --profile worker run --rm \
     -v /mnt/user/appdata/scout/import/zillow-2026-11-14:/import/zillow-2026-11-14:ro \
     worker python -m scout.connectors.zillow import --folder /import/zillow-2026-11-14
   ```

3. Check the output line. Expect `outcome ok` and `0 requests`. Expect slices for Salt Lake County and Lehi.
4. Check that the import sent no request:

   ```sql
   SELECT r.id, r.kind, r.requests_made, (SELECT count(*) FROM jobs.request_log l WHERE l.run_id = r.id)
     FROM jobs.run r WHERE r.kind = 'import' ORDER BY r.id DESC LIMIT 1;
   ```

   Both counts must be 0.
5. Print the counts:

   ```sh
   scout/ops/dc.sh --profile worker run --rm worker python -m scout.connectors.zillow status
   ```

   Expected counts for the three areas. An offline run of the match code on the files of 2026-11-14
   (Zillow pages and Redfin search pages, no database) gave these values:

   | Item | Count |
   |---|---:|
   | Zillow rows in the price band (each zpid one time) | 8,031 |
   | Matches: address, point, loose | 5,662, 376, 100 |
   | No match, `offMarket` (no listing) | 526 |
   | No match, builder plan (no listing) | 1,052 |
   | Zillow-only active listings: agent, new construction, auction, FSBO | 146, 104, 35, 30 |

   The database result can differ a little, because it depends on the Redfin first load.
   Write the counts in `docs/rebuild/phase-1-report.md`.
6. Delete the folder from Unraid after the check: `rm -r /mnt/user/appdata/scout/import/zillow-2026-11-14`.
   The raw rows stay in `raw.record` (no photo URL, no portal link).

## Step 3. Turn on the daily sweep

1. Write the schedule rows. They are off:

   ```sh
   scout/ops/dc.sh --profile worker run --rm worker python -m scout.connectors.zillow schedule
   ```

   The rows run each day at 05:15 America/Denver.
2. Set the billing mode of the provider. The provider is off until then, and after the phase 1 merge the
   budget refuses billing mode `free` for each `realtyapi-` provider. Redfin and Zillow use one RealtyAPI
   account (20,000 credits each month). The budget counts each provider apart, so give each provider a part of
   the plan. Example with the Zillow part at 2,500 credits:

   ```sh
   scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "update jobs.provider set billing_mode = 'pro', plan_fee_usd = 0, plan_included = 3500,
             overage_price_usd = <price above the plan>, daily_credit_limit = 120,
             monthly_request_limit = 2500, alert_target_credits = 1500, updated_at = now()
       where key = 'realtyapi-zillow'"
   ```

   Then lower `plan_included` of `realtyapi-redfin` by the same 3,500 credits (16,500 for a 20,000 plan).
   In pro mode the code keeps the cap 1,000 credits below `plan_included`, so the Zillow cap is 2,500 credits.
   The plan fee stays on the Redfin row only. Use billing mode `credits` instead if the account has
   prepaid credits (scout/ops/runbooks/jobs-page.md gives both forms).
3. Check the budget values of the provider on the Jobs page. Defaults: 1 credit for each request,
   120 credits each day, 2,500 requests each month, usage alerts at 50, 80 and 95 percent of 1,500 credits.
4. Turn on the provider `realtyapi-zillow` on the Jobs page. Then turn on the three `listings.zillow_sweep` rows.
   The same values in SQL:

   ```sql
   UPDATE jobs.provider SET enabled = true, updated_at = now() WHERE key = 'realtyapi-zillow';
   UPDATE jobs.schedule SET enabled = true, updated_at = now() WHERE kind = 'listings.zillow_sweep';
   ```

## Step 4. Check the first sweep

1. On the next day, read the runs:

   ```sql
   SELECT r.id, a.slug, r.outcome, r.complete_pull, r.requests_made, r.records_seen, r.rows_created
     FROM jobs.run r JOIN core.area a ON a.id = r.area_id
    WHERE r.source_id = (SELECT id FROM core.source WHERE slug = 'realtyapi-zillow') AND r.kind = 'pull'
    ORDER BY r.id DESC LIMIT 3;
   ```

   Expect outcome `ok`, `complete_pull` true and 1 to 5 requests for each area (owner-and-other search,
   2026-11-20). The first owner-and-other sweep ignores the old slices and reads the full band. Its run credit
   limit is `FIRST_SWEEP_CREDITS` (90, a cap and not the cost).
   If a run uses about 40 requests or more, the search possibly ignored `listingType` and read each listing.
   Turn off the provider (see "Stop and roll back") and check the request parameters.
   The slices of the owner-and-other search:

   ```sql
   SELECT a.slug, p.query ->> 'listingType' AS listing_type, count(*) AS slices, sum(p.last_rows) AS rows
     FROM jobs.search_part p JOIN core.area a ON a.id = p.area_id
    WHERE p.provider_key = 'realtyapi-zillow' AND p.enabled
    GROUP BY 1, 2 ORDER BY 1, 2;
   ```

   Expect `By_Owner_and_Other` for each area after its first sweep.
2. Compare the RealtyAPI dashboard with the sum of `jobs.provider_usage.credits` for `realtyapi-redfin` and
   `realtyapi-zillow`. See "Known limits" for the shared balance.

## Stop and roll back

- Stop: `UPDATE jobs.provider SET enabled = false WHERE key = 'realtyapi-zillow';`. No request leaves after this.
- A 403 or 429 answer pauses the provider for 1 hour. Three blocks in sequence turn it off and send an alert.
- The listings stay. To hide the Zillow-only listings, set `hidden_at` on them in the explorer.

## Known limits

- Redfin and Zillow use one RealtyAPI account. The budget counts each provider apart. The Zillow client removes
  the balance header, so the Zillow counter counts 1 credit for each request. After each Zillow answer with
  HTTP 200, it also lowers the last stored balance of `realtyapi-redfin` and `realtyapi-realtor` by 1 credit.
  The next Redfin balance drop thus does not include the Zillow credits, and the balance rule of L8
  (more than 2 credits) does not stop Redfin. If RealtyAPI also charges for an error answer, the Redfin
  counter can show a small extra correction. Compare the RealtyAPI dashboard after the first week.
- The `offMarket` change of a Zillow-only listing that disappears from the search comes one day late:
  the sweep applies the miss rule to the two last complete sweeps at its start.
- Zillow photos are not stored. The photo Worker has no Zillow route yet.
