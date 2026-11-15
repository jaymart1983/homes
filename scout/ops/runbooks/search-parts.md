# Runbook: load and select the listing search parts (work package L1c)

The owner runs these steps on the Unraid host. An agent never runs them.
These steps send no request to RealtyAPI. The provider `realtyapi-redfin` stays off (owner action O6 turns it on).

Background (`docs/rebuild/design/subsystem-listings.md` section 5.1):

- A search part is one search request that returns fewer than 1,000 rows. Then no part needs a second page.
- Polygon parts: 17 rectangle tiles, cut to the area polygon plus 200 m. Salt Lake County has 9, Lehi 1, Ada County 7.
  Each tile held fewer than 700 rows in the API test of 2026-11-14. They are on after the seed.
- Location parts: one `bylocation` search for each collection area (`Salt Lake County, UT`, `Lehi, UT`, `Ada County, ID`).
  The API test used these searches. They need paging. They are off after the seed.
- Test T4 (work package L0a) selects the method. Until T4 passes, keep the polygon parts on.

## 1. Before you start

1. You deployed a release that has the migration `0050_l1c_search_part.sql`. Check:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select count(*) from public.schema_migrations where version = '0050'"
   ```

   The result must be `1`. If it is `0`, deploy the new release first (`deploy.md`).
2. The area seed is loaded (`db-cutover.md` step 8). Check:

   ```sh
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select string_agg(slug, ',' order by slug) from core.area where collect"
   ```

   The result must be `id-ada-county,ut-lehi,ut-salt-lake-county`.

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 2. Load the seed

1. On the Mac, copy the seed file of the deployed release to the server:
   `scp scout/db/seeds/search_parts.sql root@<unraid address>:/mnt/user/appdata/scout/seeds/search_parts.sql`.
2. On the server, load the seed:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T db psql -X -q -U scout -d scoutguide -v ON_ERROR_STOP=1 \
     < /mnt/user/appdata/scout/seeds/search_parts.sql
   ```

   The seed is idempotent. You can load it again. It does not delete a part. It does not change `last_rows`.
   The seed uses these rules for the switch `enabled`:

   - Same plan (each plan part has a row with the same area, kind and query): the seed keeps each switch.
     A switch that you set, or a split by the job (step 5), stays as it is.
   - New plan (a new label, or a new query for a label): the seed sets the switch of each plan part to the
     plan value. It turns off each polygon part of the provider whose label is not in the plan, for example
     an old tile or a tile of an old split. psql shows a `NOTICE` with the count of parts that it turned off.
     A new area polygon in `areas.sql` also gives new queries, thus a new plan.

   At the end, the seed checks the enabled polygon parts of each collection area that has one or more:

   - They must cover the area polygon (no gap).
   - Two parts must not overlap by more than 1 m2.

   If a check fails, psql shows an `ERROR` that names the area. The seed then changes nothing.
   Do not turn on the provider. Tell the lead agent.
3. Check the parts:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select a.slug, s.kind, s.enabled, count(*) from jobs.search_part s join core.area a on a.id = s.area_id
       where s.provider_key = 'realtyapi-redfin' group by 1, 2, 3 order by 1, 2"
   ```

   Expected result:

   | slug | kind | enabled | count |
   |---|---|---|---|
   | id-ada-county | location | f | 1 |
   | id-ada-county | polygon | t | 7 |
   | ut-lehi | location | f | 1 |
   | ut-lehi | polygon | t | 1 |
   | ut-salt-lake-county | location | f | 1 |
   | ut-salt-lake-county | polygon | t | 9 |

## 3. Select the method after test T4

Do this step only after test T4 is recorded in `docs/rebuild/research/realtyapi-test.md`.

- If T4 shows that `bypolygon` returns only rows inside the polygon, and the tile has fewer than 1,000 rows: do nothing.
- If T4 shows that `bypolygon` fails:
  1. Keep the provider `realtyapi-redfin` off. Do not turn on the three county location parts.
  2. Tell the lead agent. The lead agent plans the city and ZIP location parts of section 5.1, rule 4
     (about 25 to 30 parts for Salt Lake County and about 8 to 10 for Ada County, estimates).
     Each new part must return fewer than 900 rows.
  3. Turn on the provider only after a release has the new parts and you loaded its seed (step 2).

### Why the three county location parts are not a fallback

- The refresh job reads at most 2 pages of each part (`MAX_PAGES` in `scout/scout/connectors/realtyapi_redfin.py`).
- The API test needed 6 pages for Salt Lake County, 5 for Ada County and 1 for Lehi: 12 requests.
- With 2 pages, a run reads about 2,000 of about 5,700 Salt Lake County rows and about 2,000 of about
  4,600 Ada County rows. No run is complete.
- Both county parts are "full". Thus the run counts no miss for these two areas (section 5.1, rule 2).
- Paging can skip rows when the sort changes between pages (design section 2.2).
- The run credit limit for 3 parts is ceil(3 x 1.5) + 2 = 7 credits. The credit guards stop overspend.
  They do not make the data complete.

Emergency option only. Use it only if you accept incomplete data for Salt Lake County and Ada County
until the new parts are ready. Run:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 -c \
  "update jobs.search_part set enabled = (kind = 'location') where provider_key = 'realtyapi-redfin'"
```

Then each run sends at most 5 requests (2 pages for each county, 1 page for Lehi). The run stays incomplete.
A seed load of a new plan (step 4) sets the plan switches again and turns off the location parts.

## 4. Make new tiles

Do this step only while the folder `.realtyapi-samples/` exists on the Mac. The owner deletes the folder after
L4a and L1c pass.

1. On the Mac, in the folder `scout/`, run:

   ```sh
   uv run python -m scout.connectors.search_parts plan --samples ../.realtyapi-samples
   uv run python -m scout.connectors.search_parts verify --samples ../.realtyapi-samples
   uv run python -m scout.connectors.search_parts seed
   ```

2. The `verify` command must exit with 0. It prints the test row count of each tile.
3. Commit the plan file and the seed file. Deploy. Then do step 2 again.

The labels are positions (`tNN`, north to south). In a new plan, a label can mean a different rectangle.
The seed handles this case (step 2, "New plan"). It sets each plan switch from the plan file and turns off
each old polygon part. You do not turn off old tiles by hand. If you used the emergency option of step 3,
the new plan turns off the location parts. Do step 3 again if you still need it.

## 5. A "full" part

A part is "full" when it returns 900 rows or more, or `nextPage` true (section 5.1, rule 2).
The refresh job then reads the next page and counts no miss for the area. An alert goes to the owner.
The job splits the tile before the next run with `split_box()` of `scout/scout/connectors/search_parts.py`
and the SQL function `jobs.search_part_ring`. Work packages L7 and L9b connect this step.
