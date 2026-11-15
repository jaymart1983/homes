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

   The seed is idempotent. You can load it again. It does not change `enabled` or `last_rows` of an existing part.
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
- If T4 shows that `bypolygon` fails, use the location parts. Run:

  ```sh
  ./dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 -c \
    "update jobs.search_part set enabled = (kind = 'location') where provider_key = 'realtyapi-redfin'"
  ```

  Each location part is "full" (more than 900 rows). Thus the run reads each page and counts no miss
  (section 5.1, rule 2). Tell the lead agent. The lead agent then plans the city parts of section 5.1, rule 4.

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

The seed does not delete a part. If the new plan has fewer tiles, turn off each old tile by its label.

## 5. A "full" part

A part is "full" when it returns 900 rows or more, or `nextPage` true (section 5.1, rule 2).
The refresh job then reads the next page and counts no miss for the area. An alert goes to the owner.
The job splits the tile before the next run with `split_box()` of `scout/scout/connectors/search_parts.py`
and the SQL function `jobs.search_part_ring`. Work packages L7 and L9b connect this step.
