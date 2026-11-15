# Runbook: database cutover and legacy import (P0-05)

Work package P0-05 uses this runbook. It does PLAN.md section 12.2 (steps 1 to 12) and section 12.3.

- The owner runs each command on the Unraid host, as `root`, in the Unraid web terminal.
- An agent does not run these commands.
- Do not paste a password, a token or a key in a chat. Type secret values only on the server.
- The app stays offline during the cutover. Plan about 1 hour.
- Each step has a check. If a check fails, stop. Go to section "If something goes wrong".

The SQL files are in `scout/db/migrate_legacy/`. CI tests them on a fixture copy of the old tables with 13,132 listings (`scout/db/tests/p0_05_legacy_import_test.sh`).

## 0. What you need first

| Item | Source | Check |
|---|---|---|
| P0-01 is complete: the dump is verified, the restore test passed, the old containers except `scout-postgres-1` are removed | `docs/rebuild/runbooks/phase0-protect.md` steps A7 to A12 | `docs/rebuild/phase-0-record.md` has the values |
| The listing count of P0-01 step A7 | `docs/rebuild/phase-0-record.md` | Expected `13132` |
| Sections 1 and 2 of `scout/ops/runbooks/deploy.md` are done | Owner action 0.15 | `ls -l /mnt/user/appdata/scout/env/` shows `app.env`, `db.env`, `migrate.env`, `host.env` |
| `db.env`: `POSTGRES_USER=scout` and a new `POSTGRES_PASSWORD` | deploy.md section 2 step 4 | `grep -c '^POSTGRES_PASSWORD=.' /mnt/user/appdata/scout/env/db.env` gives `1` |
| `host.env`: `SCOUT_DB_SUPERUSER=scout` | deploy.md section 2 step 4 | `grep '^SCOUT_DB_SUPERUSER' /mnt/user/appdata/scout/env/host.env` |
| `migrate.env`: the `scout_owner` URL. `app.env`: the three role passwords | deploy.md section 2 step 4 | Each value is not empty |
| `<ref>` of a green CI run on `main` | deploy.md section 2 step 2 | The image holds `/opt/scout/db/migrate_legacy` |
| Free space on the cache drive: more than the size of `pgdata` | Unraid | `du -sh /mnt/cache/appdata/scout/pgdata; df -h /mnt/cache` |

## 1. Set the variables and copy the SQL files

Run this block at the start of each new terminal session. Use the `STAMP` of P0-01. Replace `<ref>` with the text of deploy.md section 2 step 2.

```sh
export STAMP=20261114
export REF='<ref>'
export OLD=/mnt/cache/appdata/scout
export WK=/mnt/user/backups/scout-v1/work
export APP=/mnt/user/appdata/scout
export OPS=$APP/ops
export ENVD=$APP/env
export CUT=$APP/cutover
export OLDDB=scout
export NLIST=13132
envval() { sed -n "s/^$2=//p" "$1" | tail -1 | tr -d '\r' | sed 's/^"//; s/"$//'; }
dbc() { docker ps --filter label=com.docker.compose.project=scoutv2 --filter label=com.docker.compose.service=db --format '{{.Names}}' | head -1; }
```

- `OLDDB` is the name of the old database (`PGD` in P0-01 step A7, default `scout`).
- `NLIST` is the listing count of P0-01 step A7.

Copy the SQL files of the release from the image (one time):

```sh
mkdir -p "$CUT" && chmod 700 "$CUT"
docker run --rm --entrypoint tar "$REF" -C /opt/scout -cf - db | tar -C "$CUT" -xf -
ls "$CUT/db/migrate_legacy"
```

Check: the list shows `checks.sql`, `import.sql`, `legacy_schema.sql`, `postgis_update.sql`, `report.sql` and other files.

## 2. Remove the old database container (plan 12.2 steps 1 and 2)

The new compose project is `scoutv2`. The old project is `scout`. Thus an orphan cleanup of one project cannot remove a container of the other project.

1. Confirm the verified dump of P0-01:

   ```sh
   ls -l "$WK/$OLDDB-$STAMP.dump" "$WK/$OLDDB-$STAMP.dump.list"
   grep -c ' TABLE DATA ' "$WK/$OLDDB-$STAMP.dump.list"
   ```

   Check: both files exist. The count is more than 0. If a file is missing, stop. Do P0-01 step A8 first.

2. Confirm that the old container is stopped. Then remove it. Two servers must never use one data folder.

   ```sh
   docker inspect -f '{{.State.Status}}' scout-postgres-1
   docker rm scout-postgres-1
   docker ps -a --format '{{.Names}} {{.Image}}' | grep -i postgres
   ```

   Check: the first command shows `exited`. The last command shows no line. If the first command shows `running`, stop it first with `docker stop scout-postgres-1`.

Record: "old `postgres` container removed", with the time.

## 3. Copy the data folder (plan 12.2 step 3)

No server runs now. This copy is the independent rollback copy.

```sh
ls "$OLD/pgdata/postmaster.pid" 2>&1
cp -a "$OLD/pgdata" "$OLD/pgdata-v1-copy"
du -sb "$OLD/pgdata" "$OLD/pgdata-v1-copy"
find "$OLD/pgdata" | wc -l; find "$OLD/pgdata-v1-copy" | wc -l
```

Check:

- The first command shows "No such file or directory". If the file exists, a server still uses the folder, or the server stopped badly. Stop and ask for help.
- The two sizes are equal. The two file counts are equal.

Record: the size in bytes of `pgdata` and of `pgdata-v1-copy`.

## 4. Start `db` with the old image on the old data folder (plan 12.2 step 4)

`POSTGRES_PASSWORD` in `db.env` has no effect on an existing data folder.

```sh
export DB34=$(docker image inspect postgis/postgis:16-3.4 -f '{{index .RepoDigests 0}}')
echo "$DB34"
SCOUT_DB_IMAGE="$DB34" "$OPS/dc.sh" up -d db
sleep 20; docker inspect -f '{{.State.Health.Status}} {{.Config.Image}}' "$(dbc)"
docker exec "$(dbc)" psql -X -U scout -d "$OLDDB" -Atc "select postgis_lib_version(); select count(*) from listings;"
```

Check:

- `DB34` has the form `postgis/postgis@sha256:<64 hex digits>`. If the command fails, the local image is gone. Run `docker pull postgis/postgis:16-3.4` and run the block again.
- The status is `healthy`. If it is `starting`, wait 20 seconds and run the `inspect` command again.
- The version starts with `3.4`. The count is `$NLIST`.

## 5. Make `scoutguide`, the roles and the passwords (plan 12.2 step 5)

1. Make the database and run the up part of the first migration as the superuser. It makes the five roles and the extensions `postgis` and `pg_trgm`:

   ```sh
   docker exec "$(dbc)" psql -X -U scout -d postgres -v ON_ERROR_STOP=1 \
     -c "CREATE DATABASE scoutguide TEMPLATE template0 ENCODING 'UTF8'"
   sed '/^-- migrate:down/,$d' "$CUT/db/migrations/0001_p0_03_roles.sql" \
     | docker exec -i "$(dbc)" psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1
   ```

   Check: no `ERROR` line.

2. Set the passwords. The commands read each password from the env files and send it to psql on stdin. No password shows on the screen or in the process list.

   ```sh
   setpw() {
     [ -n "$2" ] || { echo "MISSING: no password for $1. Fix the env file."; return 1; }
     printf "ALTER ROLE %s LOGIN PASSWORD '%s';\n" "$1" "$(printf %s "$2" | sed "s/'/''/g")" \
       | docker exec -i "$(dbc)" psql -X -q -U scout -d postgres -v ON_ERROR_STOP=1 && echo "OK: password of $1 set"
   }
   setpw scout_owner "$(envval "$ENVD/migrate.env" DATABASE_URL | sed -n 's|^postgres://scout_owner:\([^@]*\)@.*|\1|p')"
   setpw scout_app "$(envval "$ENVD/app.env" SCOUT_DB_APP_PASSWORD)"
   setpw scout_explorer "$(envval "$ENVD/app.env" SCOUT_DB_EXPLORER_PASSWORD)"
   setpw scout_readonly "$(envval "$ENVD/app.env" SCOUT_DB_READONLY_PASSWORD)"
   [ "$(envval "$ENVD/db.env" POSTGRES_USER)" = scout ] && setpw scout "$(envval "$ENVD/db.env" POSTGRES_PASSWORD)"
   ```

   Check: five lines `OK: password of ... set`. The last line is for the superuser `scout`. If it is missing, `db.env` does not have `POSTGRES_USER=scout`. Fix `db.env` and run the last line again.

   `scout_worker` keeps `NOLOGIN` in phase 0. The worker starts in phase 1.

3. Check the roles and the superuser password:

   ```sh
   docker exec "$(dbc)" psql -X -U scout -d postgres -Atc \
     "select rolname, rolcanlogin, rolpassword is not null from pg_authid where rolname like 'scout%' order by 1"
   sulogin() {
     docker exec -i "$(dbc)" sh -c \
       'read -r PGPASSWORD; export PGPASSWORD; psql -X -h "$(hostname -i | cut -d" " -f1)" -U scout -d postgres -Atc "select 1"'
   }
   echo scout | sulogin 2>&1 | tail -1
   envval "$ENVD/db.env" POSTGRES_PASSWORD | sulogin
   ```

   The two login checks connect to the address of the container, not to `127.0.0.1`. The image trusts each connection from `127.0.0.1` with no password.

   Check:

   - `scout`, `scout_app`, `scout_explorer`, `scout_owner` and `scout_readonly` show `t|t`. `scout_worker` shows `f|f`.
   - The old default password `scout` gives `password authentication failed`.
   - The new password gives `1`.

Record: "superuser password changed", with the time.

## 6. Copy the old tables into the schema `legacy` (plan 12.2 step 6)

The command copies only the named tables. `users`, `secrets` and `api_tokens` never enter a schema that the explorer can read. `secrets` and `api_tokens` do not enter `scoutguide` at all. The other old tables stay in the old database and in the dump.

```sh
docker exec "$(dbc)" bash -o pipefail -c "pg_dump -U scout -d $OLDDB -Fc --no-owner --no-privileges \
    -t public.listings -t public.listing_snapshots -t public.campgrounds -t public.events \
    -t public.news_items -t public.locations -t public.users -t public.roles -t public.app_settings \
  | pg_restore -U scout -d scoutguide --no-owner --no-privileges --exit-on-error"; echo "copy exit=$?"
docker cp "$CUT/db/migrate_legacy" "$(dbc):/tmp/migrate_legacy"
docker exec "$(dbc)" psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 -f /tmp/migrate_legacy/legacy_schema.sql
```

Check:

- `copy exit=0`.
- The output shows `CHECK OK: the schema legacy holds the old tables. Only scout_owner can read it.`
- The table list shows 9 tables. The estimate for `legacy.listings` is close to `$NLIST`. (The import counts the rows exactly.)

## 7. Change to `postgis/postgis:16-3.6` and update PostGIS (plan 12.2 step 7)

This step comes before dbmate. Thus the migrations run on the same PostGIS version as in CI.

```sh
"$OPS/dc.sh" up -d db
sleep 20; docker inspect -f '{{.State.Health.Status}} {{.Config.Image}}' "$(dbc)"
docker cp "$CUT/db/migrate_legacy/postgis_update.sql" "$(dbc):/tmp/postgis_update.sql"
for d in $(docker exec "$(dbc)" psql -X -U scout -d postgres -Atc "select datname from pg_database where datallowconn order by 1"); do
  echo "== $d"
  docker exec "$(dbc)" psql -X -U scout -d "$d" -v ON_ERROR_STOP=1 -f /tmp/postgis_update.sql || echo "FAILED in $d"
done
```

Check:

- The status is `healthy`. The image is `postgis/postgis:16-3.6@sha256:d07ce3f0...` (the pin of `compose.yml`).
- `scoutguide` and `$OLDDB` each show `CHECK OK: PostGIS in <database> is up to date: POSTGIS="3.6...`.
- No line shows `FAILED`.

Record: the `POSTGIS=` version of each database.

## 8. Run dbmate and load the area seed (plan 12.2 step 8)

dbmate runs one time with the `scout_owner` credential of `migrate.env`.

```sh
SCOUT_APP_IMAGE="$REF" "$OPS/dc.sh" --profile tools run --rm --no-deps migrate; echo "migrate exit=$?"
docker exec "$(dbc)" psql -X -U scout -d scoutguide -Atc "select count(*) from public.schema_migrations"
ls "$CUT"/db/migrations/*.sql | wc -l
docker exec -i "$(dbc)" psql -X -q -U scout -d scoutguide -v ON_ERROR_STOP=1 < "$CUT/db/seeds/areas.sql"
# The city links seed needs the area rows. A release before work package AI-13 does not have the file.
if [ -f "$CUT/db/seeds/city_links.sql" ]; then
  docker exec -i "$(dbc)" psql -X -q -U scout -d scoutguide -v ON_ERROR_STOP=1 < "$CUT/db/seeds/city_links.sql"
fi
docker exec "$(dbc)" psql -X -U scout -d scoutguide -Atc "select string_agg(slug, ',' order by slug) from core.area where collect"
```

Check:

- `migrate exit=0`. The two counts are equal.
- The last line is `id-ada-county,ut-lehi,ut-salt-lake-county`.

## 9. Run the legacy import and write the reject report (plan 12.2 step 9)

The import runs in one transaction. If one check fails, nothing changes. The import refuses to run a second time.

```sh
docker cp "$CUT/db/migrate_legacy" "$(dbc):/tmp/migrate_legacy"
docker exec "$(dbc)" psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
  -v expected_listings="$NLIST" -v expected_users=2 -f /tmp/migrate_legacy/import.sql 2>&1 \
  | tee "$WK/legacy-import-$STAMP.log" | tail -30
docker exec "$(dbc)" psql -X -At -U scout -d scoutguide -f /tmp/migrate_legacy/report.sql > "$WK/legacy-import-report-$STAMP.md"
head -20 "$WK/legacy-import-report-$STAMP.md"
docker exec "$(dbc)" rm -rf /tmp/migrate_legacy /tmp/postgis_update.sql
```

Check:

- The output has 21 lines that start with `OK`, and no line that starts with `FAILED`.
- The output ends with `CHECK OK: all 21 import checks passed.` and `The legacy import is complete.`
- The report shows `Listing rule check: moved plus archived listings = 13132. Old listings = 13132.` (with `$NLIST`).

The checks cover the acceptance checks of P0-05:

| Check name | Acceptance check |
|---|---|
| `listings_read`, `listings_moved_plus_archived` | 13,132 listings read. Moved plus archived equals 13,132. |
| `listings_inside_ada_county`, `listings_status_unknown` | Moved rows only inside Ada County, status `unknown`. |
| `listings_no_known_price_outside_band` | The count of moved rows with a known out-of-band price is 0. |
| `listings_in_band_and_price_known_set` | Each moved row has `in_band` and `price_known` set. |
| `listings_redfin_external_id` | Each moved Redfin row has a `core.listing_external_id`. |
| `no_zillowstatic_url_in_served_tables` | No served table contains a `zillowstatic.com` URL. |
| `campgrounds_scope`, `events_future_in_ada_county`, `news_last_90_days_boise`, `no_idaho_row_outside_ada_county` | Campgrounds, events and news follow section 12.3. |
| `users_roles` | The admin user has role `admin`, the other user `member`. |
| `legacy_readable_by_scout_owner_only` | `legacy` readable by `scout_owner` only. |
| `raw_record_for_each_moved_row` | Each moved row gets a `raw.record` with the old ID (users excepted: auth data never enters `raw`). |

Then:

1. Copy `$WK/legacy-import-report-$STAMP.md` to the Mac (for example with the Unraid web file manager). The report holds counts, reasons, old IDs and the new user names only. It holds no secret.
2. Paste the report into `docs/rebuild/legacy-import-report.md`, section "Live run".
3. Section 6 of the report shows `password hash moved` for each user. If a user shows `false`, set a new password after the first deploy (P0-08b):

   ```sh
   docker exec -it scoutv2-app-1 python -m scout.auth.cli set-password <user name>
   ```

4. Both persons enroll TOTP again at the first login.

Record: "reject report written", with the file name.

## 10. Rollback test on the copy (plan 12.2 step 10)

The test starts a temporary server with the old image on `pgdata-v1-copy`, with no network.

```sh
docker run -d --name scout-v1-rollbacktest --pull never --network none \
  -v "$OLD/pgdata-v1-copy":/var/lib/postgresql/data "$DB34"
i=0; until docker exec scout-v1-rollbacktest pg_isready -q -U scout -d "$OLDDB"; do
  i=$((i+1)); [ $i -gt 60 ] && echo "TIMEOUT: the test server did not start" && break; sleep 2; done
docker exec scout-v1-rollbacktest psql -X -U scout -d "$OLDDB" -Atc "select count(*) from listings"
docker stop scout-v1-rollbacktest && docker rm scout-v1-rollbacktest
docker ps -a --format '{{.Names}}' | grep -c rollbacktest
```

Check: the count is `$NLIST` (13132). The last command shows `0`.

If `DB34` is not set (a new terminal session), run the first two lines of step 4 again.

Record: "rollback test: 13132 rows in `listings`".

## 11. After 30 days: remove the rollback copies (plan 12.2 step 11)

Keep the old database `$OLDDB` and `pgdata-v1-copy` for 30 days after the cutover. Write the date in the record.

Do this section only when all conditions are true:

1. 30 days have passed.
2. P0-08b recorded the two archive copies of plan 12.1 step 8 (the encrypted dump and the `n8ndata` tar), with sizes and SHA-256 values.
3. The two copies still exist. Check them now:

   ```sh
   ls -l /mnt/user/backups/scout-v1/
   rclone lsl r2:scout-backups/v1/
   ```

   Compare the sizes with the record. If a file is missing or a size is different, stop.

Then:

```sh
docker exec "$(dbc)" psql -X -U scout -d scoutguide -Atc \
  "select count(*) from legacy.import_log where old_table = 'listings'; select count(*) from legacy.listings"
docker exec "$(dbc)" psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 -c "DROP SCHEMA legacy CASCADE"
docker exec "$(dbc)" psql -X -U scout -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE $OLDDB"
rm -rf "$OLD/pgdata-v1-copy"
```

Check: the two counts in the first command are equal (the row-count check) before you drop `legacy`. If they are not equal, stop.

## 12. Remove the n8n data folder (plan 12.2 step 12)

P0-01 step A11 made the tar `$WK/n8ndata-$STAMP.tgz`. It holds the n8n encryption key. Do this step only after P0-08b recorded both archive copies of the tar (array folder and R2) with their SHA-256 values.

```sh
sha256sum "$WK/n8ndata-$STAMP.tgz"
tar -tzf "$WK/n8ndata-$STAMP.tgz" | wc -l
rm -rf "$OLD/n8ndata"
```

Check: the SHA-256 value is the value in the record. The file count is more than 0.

## If something goes wrong

| Problem | Action |
|---|---|
| Step 2: `scout-postgres-1` is `running` | Run `docker stop scout-postgres-1`. Then do step 2 again. |
| Step 3: `postmaster.pid` exists | Do not copy. A server still uses the folder or stopped badly. Ask for help. |
| Step 4: `db` is not `healthy` | Run `"$OPS/dc.sh" logs --tail 50 db`. Record the error. Stop `db` with `"$OPS/dc.sh" stop db`. Ask for help. |
| Step 5: a role password is missing | Fix the env file. Run the `setpw` line again. The commands are safe to repeat. |
| Step 6: `copy exit` is not 0, or a check fails | Nothing moved. Run `DROP DATABASE scoutguide` as `scout` in the database `postgres`. Then do steps 5 and 6 again. |
| Step 7: a PostGIS update fails | Record the error. Go back to the old image: `SCOUT_DB_IMAGE="$DB34" "$OPS/dc.sh" up -d db`. The data folder works with both images (PostgreSQL 16). Ask for help. |
| Step 8: dbmate fails | dbmate runs each file in a transaction. Record the error and the file name. Ask for help. Do not change a migration file on the server. |
| Step 9: `The old table listings has ... rows` | The count differs from `NLIST`. Compare with P0-01 step A7. If the P0-01 count is different, set `NLIST` to that count and run step 9 again. |
| Step 9: a line starts with `FAILED` | The transaction rolled back. Nothing changed. Save the log `$WK/legacy-import-$STAMP.log`. Ask for help. Then run step 9 again. |
| Step 9: `The legacy import ran before` | The import is complete. Do not run it again. If the import must run again, run `DROP DATABASE scoutguide` and do steps 5 to 9 again. |
| Step 10: the count is not 13132 | Do not do step 11. Keep all copies. Record the count. Ask for help. |
| A full rollback to the old data | Run `"$OPS/dc.sh" stop db`. Run `mv "$OLD/pgdata" "$OLD/pgdata-failed-$STAMP"` and `cp -a "$OLD/pgdata-v1-copy" "$OLD/pgdata"`. The old app containers do not exist (P0-01 step A12). The dump of P0-01 is a second rollback copy. |

## Record

Write these values in `docs/rebuild/phase-0-record.md` (cutover part) and the report in `docs/rebuild/legacy-import-report.md`:

| Item | Value |
|---|---|
| Old `postgres` container removed (time) | |
| Size of `pgdata` and `pgdata-v1-copy` (bytes) | |
| Superuser password changed (time) | |
| `POSTGIS=` version in `scoutguide` and in `$OLDDB` after step 7 | |
| Migration count | |
| Import checks: 21 OK, 0 FAILED | |
| Listings: read, moved, archived | |
| Rollback test count | |
| Date for step 11 (cutover + 30 days) | |
