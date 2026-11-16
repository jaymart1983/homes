# Runbook: database backup by the worker (work package DB-BACKUP)

The owner (or the lead with an owner yes) runs these steps on the Unraid host. A build agent never runs them.

The worker job `ops.db_backup` backs up the database `scoutguide` one time each day.
It replaces the Unraid User Scripts entry `scout-backup` (`backup/backup.sh` on a cron schedule).
The app code is in GitHub. Thus the job backs up the database only. It does not copy the env files or the secrets.
`backup/backup.sh` stays the manual tool and the predeploy step of `deploy.sh`.

Code: `scout/scout/jobs/db_backup.py`, `scout/scout/api/backup.py`, `scout/web/src/lib/admin/Backups.svelte`,
`scout/db/migrations/1120_db_backup_role.sql`, `scout/db/migrations/1121_db_backup.sql`.

The examples use the superuser `scout` (after the cutover). Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## What the job does

1. It opens a session as the role `scout_backup` and exports a snapshot. The role is a member of `pg_read_all_data`.
   It can read each schema (auth included). It cannot write. Its sessions are read-only. It has 3 sessions at most.
   The worker keeps its own role `scout_worker` for all other work. `scout_worker` still cannot read `auth`.
2. It runs `pg_dump -Fc` in that snapshot and encrypts the output at once. The format is the format of
   `backup/backup-lib.sh` (`openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256`, passphrase file).
   A plain dump never touches the disk.
3. It counts the rows of each table in the same snapshot.
4. It decrypts the file into `pg_restore --list`. The list must have entries.
5. It writes a manifest with the SHA-256 and the size of the dump, and the row counts.
6. It keeps the newest set of N days, N ISO weeks and N months (default 7, 4 and 6). It removes the other sets.
7. It writes one `ops.backup_log` row (target `worker`) for the dump and one for the prune step.

Files: `<backup folder>/daily/scout-<stamp>.dump.enc` and `scout-<stamp>.manifest` (mode 600, owner 10001).
The stamp is UTC, for example `20261117T103000Z`.

## 0. Before you start

1. The release has the migrations `1120` and `1121`. Check:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select count(*) from public.schema_migrations where version in ('1120', '1121')"
   ```

   The result must be `2`. If it is less, deploy the new release first (`deploy.md`).
2. `COMPOSE_PROFILES` in `host.env` has `worker` (`worker.md`).

## 1. Make the backup folder

The worker runs as uid 10001 and gid 10001. It must own the folder.

```sh
mkdir -p /mnt/main/scout-backups
chown 10001:10001 /mnt/main/scout-backups
chmod 700 /mnt/main/scout-backups
ls -ldn /mnt/main/scout-backups
```

The `ls` output must show `drwx------` and `10001 10001`.

To use another folder, set it in `/mnt/user/appdata/scout/env/host.env`:

```sh
SCOUT_DB_BACKUP_DIR=/mnt/main/scout-backups
```

An empty value means `/mnt/main/scout-backups`. Do not use a folder on the RAM disk (`/tmp`, `/run`).
Note: if the folder does not exist when the worker starts, Docker makes it as root. The job then fails with an
error row. Do step 1 again and restart the worker.

## 2. Give the passphrase file to the worker

`backup.sh` uses the same file: `/mnt/user/appdata/scout/secrets/backup_passphrase`
(or the path in `SCOUT_BACKUP_PASSPHRASE_FILE`). compose.yml mounts it in the worker at `/run/secrets/backup_passphrase`.
A compose file secret keeps the owner and the mode of the host file. root can still read the file after this step.

```sh
F=/mnt/user/appdata/scout/secrets/backup_passphrase
test -s "$F" && echo present
chown 10001:10001 "$F"
chmod 400 "$F"
ls -ln "$F"
```

The `ls` output must show `-r--------` and `10001 10001`.
Keep a copy of the passphrase in the Bitwarden folder `AiAutomation` (owner decision 2026-11-16).
Without the passphrase, nobody can read a backup set.

## 3. Make the role scout_backup and give it a password

1. Make the role as the superuser. dbmate runs the migration as `scout_owner`, and `scout_owner` cannot make a role.
   The file is idempotent. Its last line `SELECT 1` prints `1`.

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T worker cat /opt/scout/db/migrations/1120_db_backup_role.sql \
     | ./dc.sh exec -T db psql -X -q -U scout -d scoutguide -v ON_ERROR_STOP=1
   ```

2. Make a password and write it to `worker.env`:

   ```sh
   ENVD=/mnt/user/appdata/scout/env
   grep -q '^SCOUT_DB_BACKUP_PASSWORD=' "$ENVD/worker.env" || echo 'SCOUT_DB_BACKUP_PASSWORD=' >>"$ENVD/worker.env"
   PW="$(openssl rand -hex 24)"
   sed -i "s|^SCOUT_DB_BACKUP_PASSWORD=.*|SCOUT_DB_BACKUP_PASSWORD=$PW|" "$ENVD/worker.env"
   ```

3. Set the same password on the role and allow the login:

   ```sh
   printf "ALTER ROLE scout_backup LOGIN PASSWORD '%s';\n" "$PW" \
     | ./dc.sh exec -T db psql -X -q -U scout -d postgres -v ON_ERROR_STOP=1
   unset PW
   ```

4. Check: the next command shows `scout_backup|t|t|3`.

   ```sh
   ./dc.sh exec -T db psql -X -At -U scout -d postgres -c \
     "select rolname, rolcanlogin, pg_has_role(rolname, 'pg_read_all_data', 'member'), rolconnlimit from pg_roles where rolname = 'scout_backup'"
   ```

## 4. Restart the worker

The worker reads `worker.env`, the folder mount and the secret only at start.

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh up -d --no-deps worker
./dc.sh ps worker
```

The worker must show `healthy` after about 1 minute.

## 5. Make the first backup and test it

1. Run one backup now. The command prints `Run <id> ended ok.`:

   ```sh
   ./dc.sh exec -T worker python -m scout.jobs.db_backup run
   ls -ln /mnt/main/scout-backups/daily/
   ```

   The same is the button "Back up now" in Admin > Settings > Backups.
2. Run a restore test of the new set. The script restores the set into a scratch database with no network,
   and compares the row counts with the manifest. The last line is `Restore test passed for the set <stamp>`:

   ```sh
   SCOUT_BACKUP_DIR=/mnt/main/scout-backups /mnt/user/appdata/scout/ops/backup/restore-test.sh
   ```

   Run the restore test one time each quarter too.

## 6. Turn on the schedule. Remove the old User Scripts entry

1. Open Admin > Settings > Backups. Turn on "Daily backup". Check the time (default 03:30, America/Denver)
   and the numbers under "Keep" (default 7 daily, 4 weekly, 6 monthly). Select "Save".
   The card shows "Next:" with the next run.
2. Open Unraid Settings, then User Scripts. Delete the entry `scout-backup` if it exists.
   Do not delete `scout-mail-egress`.
3. The next day, check the table of the Backups card. The new row shows the time, the size and "OK".

## 7. Restore the database from a set

Do this only if the database itself must go back. The app is offline during these steps.
In each command, `<su>` is the superuser name (`scout` after the cutover).

1. Find the set:

   ```sh
   ls -1 /mnt/main/scout-backups/daily/
   set=/mnt/main/scout-backups/daily/scout-<stamp>
   ```

2. Check the SHA-256 against the manifest. The two values must be equal:

   ```sh
   sha256sum "$set.dump.enc"
   grep '^file=' "$set.manifest"
   ```

3. Make a predeploy backup of the current state. Then stop each service that connects to the database
   (`deploy.md`, section 6, "Restore the database from the pre-deploy dump", step 2):

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./backup/backup.sh --predeploy
   ./dc.sh stop app
   for s in worker mail; do ./dc.sh config --services | grep -qx "$s" && ./dc.sh stop "$s"; done
   docker exec scoutv2-db-1 psql -X -At -U <su> -d postgres -c "SELECT pid, usename FROM pg_stat_activity WHERE datname = 'scoutguide'"
   ```

   The last output must be empty.
4. Keep the current database under a new name. Make an empty database:

   ```sh
   docker exec scoutv2-db-1 psql -U <su> -d postgres -c "ALTER DATABASE scoutguide RENAME TO scoutguide_before_restore"
   docker exec scoutv2-db-1 createdb -U <su> scoutguide
   ```

5. Restore the dump. The plain dump goes through a pipe only:

   ```sh
   openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
     -pass file:/mnt/user/appdata/scout/secrets/backup_passphrase -in "$set.dump.enc" |
     docker exec -i scoutv2-db-1 pg_restore -U <su> -d scoutguide --exit-on-error
   ```

6. Apply the role settings and the database grants again. A dump of one database does not hold them.
   Use the image of the release that belongs to the dump:

   ```sh
   for f in 0001_p0_03_roles.sql 1120_db_backup_role.sql; do
     docker run --rm --entrypoint cat <release ref> "/opt/scout/db/migrations/$f" |
       docker exec -i scoutv2-db-1 psql -X -U <su> -d scoutguide -v ON_ERROR_STOP=1
   done
   ```

7. Start the release that belongs to the dump: `/mnt/user/appdata/scout/ops/rollback.sh <release ref>`.
   If the dump is from the current release, use `./dc.sh up -d app` and `./dc.sh up -d --no-deps worker`.
8. Check the app. After 7 days with no problem, remove the old database:

   ```sh
   docker exec scoutv2-db-1 psql -U <su> -d postgres -c "DROP DATABASE scoutguide_before_restore"
   ```

## 8. Problems

The Backups card shows "Failed". Hold the pointer on "Failed" (or tap it) to see the error text.
The same text is in `ops.backup_log.error` and in `jobs.run.error`.

| Error text | Action |
|---|---|
| `The worker has no SCOUT_DB_BACKUP_PASSWORD` | Do step 3 and step 4. |
| `The worker cannot connect as scout_backup` | The role is missing, has no login or has another password. Do step 3 and step 4. |
| `The backup folder /backups does not exist` or `cannot write in /backups` | Do step 1. Then step 4. |
| `cannot read the passphrase file` or `The passphrase file ... is empty` | Do step 2. Then step 4. |
| `pg_dump ended with exit code ...` | Read the text after the code. `permission denied` means that the role has no `pg_read_all_data`: do step 3.1. |
| `pg_restore --list found no entries` | The dump is not complete. Run "Back up now" again. If it fails again, read the worker log: `./dc.sh logs --tail 100 worker`. |
| `The backup stopped before the end` | The worker stopped during the run, or the run took more than 4 hours. Run "Back up now" again. |

Notes:

- The job runs on the queue `default`. A long listing job can delay it by some minutes.
- A table with row level security needs a role with `BYPASSRLS`. No Scout table uses row level security now.
  If a work package adds it, that package must update `1120_db_backup_role.sql`.
- The worker reads its passphrase from `/run/secrets/backup_passphrase` and the role password from `worker.env`.
  The app container holds neither.
