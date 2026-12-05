# Runbook: load the city links (work package AI-13)

The owner runs these steps on the Unraid host. An agent never runs them.

Background (`docs/rebuild/design/subsystem-area-intel.md` sections 6.1 and 11, row AI-13):

- `core.city_link` holds the links that the area report and the house permit part show:
  the permit portal, the permit report, the recorder search, the agendas and the general plan of each area.
- The seed `scout/db/seeds/city_links.sql` loads 32 `permit_portal` rows and 3 `recorder_search` rows,
  and the other kinds.
- A deploy does not load the seed. Without this step the table is empty, and the report shows no permit link
  and no recorder link.
- The seed needs no network. The server never fetches a link.
- Each seed row has `verified = false`. Only you set the flag (section 3).

## 1. Before you start

1. You deployed a release that has the migration `0320_ai_1_area_intel.sql`. Check:

   ```sh
   cd /mnt/user/appdata/scout/ops
   q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
   q "select count(*) from public.schema_migrations where version = '0320'"
   ```

   The result must be `1`.
2. The area seed is loaded (`db-cutover.md` section 8). Load `areas.sql` of the deployed release again
   if the release changed it. Check: `q "select count(*) from core.area where is_rule_area"`.
   The result must be `4`.

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 2. Load the seed

1. On the Mac, copy the seed file of the deployed release to the server:
   `scp scout/db/seeds/city_links.sql root@<unraid address>:/mnt/user/appdata/scout/seeds/city_links.sql`.
2. On the server, load the seed:

   ```sh
   ./dc.sh exec -T db psql -X -q -U scout -d scoutguide -v ON_ERROR_STOP=1 \
     < /mnt/user/appdata/scout/seeds/city_links.sql
   ```

   The seed is idempotent. You can load it again. It does not delete a row.
   It keeps a `verified` flag that you set, while the URL of the row stays the same.
3. Check:

   ```sh
   q "select kind, count(*) from core.city_link group by 1 order by 1"
   ```

   The result must include `permit_portal|32` and `recorder_search|3`.

Load the seed again after each release that changes `scout/db/seeds/city_links.sql`.

## 3. Mark a link as verified (optional)

Set the flag only after you opened the page and confirmed that it is the correct page.
Example for the permit portal of Lehi:

```sql
UPDATE core.city_link
   SET verified = true, verified_on = current_date
 WHERE kind = 'permit_portal'
   AND area_id = (SELECT id FROM core.area WHERE slug = 'ut-lehi');
```

A later seed with a new URL for the row sets `verified` to false again.

## 4. Problems

| Symptom | Cause | Action |
|---|---|---|
| The load fails with "relation core.city_link does not exist". | The migration `0320` is not applied. | Deploy the release (`deploy.md`). |
| The count of `permit_portal` is less than 32. | An area row is missing. | Load `areas.sql` of the release. Then load this seed again. |
| The report shows no permit link. | The seed is not loaded. | Do section 2. |
