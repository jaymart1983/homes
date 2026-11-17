# Runbook: deploy, rollback, backup and restore test (Scout v2)

Work package P0-08b uses this runbook. The owner runs each command on the Unraid host, as `root`, in the Unraid web terminal. An agent does not run these commands.

Do not paste a password, a token or a key in a chat. Type secret values only on the server.

## 0. What you need first

| Item | Source | Check |
|---|---|---|
| Docker Compose 2.24 or later on Unraid | Unraid plugin "Docker Compose Manager" | `docker compose version` |
| rclone and the User Scripts plugin | Owner action 0.9 | `rclone version` |
| R2 bucket `scout-backups` and one scoped token | Owner action 0.9 | Cloudflare dashboard, R2 |
| Scout image registry on Unraid (`scout-registry`, `127.0.0.1:55500`) | `scout/ops/registry/registry.sh` (replaces owner action 0.10, no GitHub token) | `curl -fsS http://127.0.0.1:55500/v2/` |
| New Tunnel token | Owner action 0.14, `scout/ops/cloudflare/tunnel.md` | Zero Trust, Tunnels |
| One env file for each container | Owner action 0.15, section 2 of this runbook | `ls -l /mnt/user/appdata/scout/env/` |
| A green local CI run on `main` with a published image | Local CI on the build machine (CLAUDE.md section 11) | `~/ci/logs/<commit>/publish.log` in WSL shows a deploy command |
| The PMTiles file | Owner action 0.16 | `ls /mnt/user/appdata/scout/tiles/` |

The database cutover (`scout/ops/runbooks/db-cutover.md`, work package P0-05) uses the files of this runbook. Do sections 1 and 2 before the cutover.

## 1. Folders

| Path | Content | Mode |
|---|---|---|
| `/mnt/user/appdata/scout/ops/` | Scripts and the compose file of one release (from the image) | `755` |
| `/mnt/user/appdata/scout/env/` | `app.env`, `db.env`, `migrate.env`, `worker.env`, `mail.env`, `host.env` | `700`, files `600` |
| `/mnt/user/appdata/scout/secrets/` | `backup_passphrase`, later the worker keys | `700`, files `400` |
| `/mnt/user/appdata/scout/state/` | `release.env`, `release.previous.env`, `deploy.log` | `700` |
| `/mnt/user/appdata/scout/tiles/` | PMTiles file and the map fallback files (read-only in `app`) | `755` |
| `/mnt/cache/appdata/scout/pgdata/` | PostgreSQL data folder | set by PostgreSQL |
| `/mnt/user/backups/scout/` | `daily/`, `predeploy/`, `captures/`, `backup.log` | `700` |

1. Make the folders:

   ```
   mkdir -p /mnt/user/appdata/scout/{ops,env,secrets,state,tiles} /mnt/user/backups/scout
   chmod 700 /mnt/user/appdata/scout/{env,secrets,state} /mnt/user/backups/scout
   ```

## 2. One-time setup

1. Find the newest published image. On the build machine, the file `publish.log` of the newest `main` run in `~/ci/logs/` (WSL) shows a line like this:

   ```
   Deploy with: /mnt/user/appdata/scout/ops/deploy.sh 127.0.0.1:55500/scout-app@sha256:<64 hex digits>
   ```

   In this runbook, `<ref>` means the text `127.0.0.1:55500/scout-app@sha256:<64 hex digits>` from that line. Unraid pulls it from its own registry. No login is needed.

2. Copy the ops files of that release from the image to the server:

   ```
   docker pull <ref>
   docker run --rm --entrypoint tar <ref> -C /opt/scout -cf - ops | tar -C /mnt/user/appdata/scout -xf -
   ls /mnt/user/appdata/scout/ops
   ```

   The list shows `compose.yml`, `deploy.sh`, `rollback.sh`, `dc.sh`, `capture.sh`, `app-entry.sh`, `backup/`, `env/`, `lib/` and `runbooks/`.

3. Make each env file from its template. Do these steps for `app`, `db`, `migrate`, `worker`, `mail` and `host`:

   ```
   cp /mnt/user/appdata/scout/ops/env/app.env.example /mnt/user/appdata/scout/env/app.env
   chmod 600 /mnt/user/appdata/scout/env/app.env
   nano /mnt/user/appdata/scout/env/app.env
   ```

   - Each template tells what each key needs.
   - Make each key or password with `openssl rand -base64 32` (keys) or `openssl rand -hex 24` (passwords).
   - `app.env`: two keys, three role passwords, the Tunnel token.
   - `migrate.env`: the `scout_owner` URL. Use a password of letters and digits only (`openssl rand -hex 24`).
   - `db.env`: the superuser name and password. The cutover sets them.
   - `host.env`: set `SCOUT_DB_SUPERUSER=scout` after the cutover of the old data folder. Set `SCOUT_BACKUP_REMOTE=r2:scout-backups/scout`.
   - `worker.env` and `mail.env`: leave the values empty in phase 0.

4. Make the backup passphrase:

   ```
   openssl rand -base64 48 > /mnt/user/appdata/scout/secrets/backup_passphrase
   chmod 400 /mnt/user/appdata/scout/secrets/backup_passphrase
   ```

   Copy the passphrase into the password manager. Without it, nobody can read a backup. A server loss then also loses the backups in R2.

5. Make the rclone remote `r2` (owner action 0.9). Run `rclone config` and use these values:

   | Setting | Value |
   |---|---|
   | name | `r2` |
   | type | `s3` |
   | provider | `Cloudflare` |
   | access_key_id, secret_access_key | From the scoped R2 token (bucket `scout-backups` only) |
   | endpoint | `https://<account id>.r2.cloudflarestorage.com` |
   | no_check_bucket | `true` |

   Check it: `rclone lsd r2:scout-backups` gives no error.

## 3. Deploy a release

1. Run the deploy with the `<ref>` of the newest published image (section 2 step 1):

   ```
   /mnt/user/appdata/scout/ops/deploy.sh <ref>
   ```

2. The script does these steps and prints each one:
   1. It pulls the image by digest. A tag is not accepted.
   2. It starts `db` if it does not run. It makes an encrypted dump in `/mnt/user/backups/scout/predeploy/`.
   3. It runs the migrations one time with the `scout_owner` credential (service `migrate`).
   4. It records the old release in `state/release.previous.env` and the new release in `state/release.env`.
   5. It starts the new `app` and waits for a healthy status (180 seconds).
   6. It checks E-4 (each portal name resolves to `0.0.0.0` or `::` in `app`) and that no container publishes a host port.
3. The last line is `Deploy done. The release is <ref>.`

### Checks for P0-08b

1. Run `docker compose -p scoutv2 ps`. The output shows `db` and `app` only.
2. Run this command. Each line must end after the name, with no port:

   ```
   docker ps --filter label=com.docker.compose.project=scoutv2 --format '{{.Names}} {{.Ports}}'
   ```

3. Run E-4 by hand in the live `app`:

   ```
   docker exec scoutv2-app-1 getent ahosts www.redfin.com
   docker exec scoutv2-app-1 getent ahosts photos.zillowstatic.com
   ```

   Each output line starts with `0.0.0.0` or `::`.
4. Do the checks of `scout/ops/cloudflare/tunnel.md` section 4.
5. Record the results in `docs/rebuild/phase-0-record.md`.

## 4. If a migration fails

What you see: `deploy.sh` stops with `Deploy stopped at the migrate step.`

What the script did:

- The `app` container was not changed. The old release continues to run.
- The migrate container ran one time with restart `no` and was removed. The app does not run migrations at start. Thus no restart loop occurs.
- Each migration runs in its own transaction. The failed migration left no change. Migrations before it in the same run stay applied. The migration rule (additive changes first) keeps the old app working with them.
- The pre-deploy dump is in `/mnt/user/backups/scout/predeploy/`.

What you do:

1. Do not run `deploy.sh` again with the same `<ref>`. It fails again.
2. Do not run `dbmate rollback` or `dbmate down`.
3. Copy the dbmate output (the lines with `Applying:` and `Error:`). It holds no secret.
4. Give the output to the agent that builds the next release.
5. Check that the app works: `/mnt/user/appdata/scout/ops/dc.sh ps` shows `app` with the status `healthy`.

## 5. If the new app is not healthy

`deploy.sh` starts the old release again by itself. The last line is `Deploy FAILED. The old release runs again and is healthy.`

1. Read the app log: `/mnt/user/appdata/scout/ops/dc.sh logs --tail 100 app`.
2. Give the log to the agent. Remove each secret value from the log first.

If the last line is `Deploy FAILED and the old release is not healthy`, go to section 6.

## 6. Rollback

1. Go back to the previous release:

   ```
   /mnt/user/appdata/scout/ops/rollback.sh
   ```

2. Or go back to a given release. `state/deploy.log` lists each release with its time:

   ```
   cat /mnt/user/appdata/scout/state/deploy.log
   /mnt/user/appdata/scout/ops/rollback.sh <older ref>
   ```

3. `rollback.sh` does not change the database.

### Restore the database from the pre-deploy dump

Do this only if the database itself must go back, for example after a migration that damaged data. The app is offline during these steps.

1. Find the set. Each set has a `.manifest` file:

   ```
   ls -1 /mnt/user/backups/scout/predeploy/
   set=/mnt/user/backups/scout/predeploy/scout-<stamp>
   ```

2. Stop each service that connects to the database. From phase 1 the worker also holds connections to `scoutguide`.
   The command stops `worker` and `mail` only if the profile is on in `COMPOSE_PROFILES`:

   ```
   cd /mnt/user/appdata/scout/ops
   ./dc.sh stop app
   for s in worker mail; do ./dc.sh config --services | grep -qx "$s" && ./dc.sh stop "$s"; done
   ```

   Then check that no session uses the database. In each command, `<su>` is the superuser name of `host.env` (`scout` after the cutover):

   ```
   docker exec scoutv2-db-1 psql -X -At -U <su> -d postgres -c "SELECT pid, usename, application_name FROM pg_stat_activity WHERE datname = 'scoutguide'"
   ```

   The output must be empty. If a line shows, find the client and stop it (for example a `psql` shell or a backup that runs).
   Do not continue while a session shows. The rename of step 3 fails with `database "scoutguide" is being accessed by other users`.

3. Keep the current database under a new name. Make an empty database:

   ```
   docker exec scoutv2-db-1 psql -U <su> -d postgres -c "ALTER DATABASE scoutguide RENAME TO scoutguide_before_restore"
   docker exec scoutv2-db-1 createdb -U <su> scoutguide
   ```

4. Restore the dump. The plain dump goes through a pipe only:

   ```
   openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
     -pass file:/mnt/user/appdata/scout/secrets/backup_passphrase -in "$set.dump.enc" |
     docker exec -i scoutv2-db-1 pg_restore -U <su> -d scoutguide --exit-on-error
   ```

5. Apply the database grants and role settings again. A dump does not hold them. Use the image of the release that you go back to:

   ```
   docker run --rm --entrypoint cat <older ref> /opt/scout/db/migrations/0001_p0_03_roles.sql |
     docker exec -i scoutv2-db-1 psql -X -U <su> -d scoutguide -v ON_ERROR_STOP=1
   ```

6. Start the release that belongs to the dump: `/mnt/user/appdata/scout/ops/rollback.sh <older ref>`.
   `rollback.sh` starts the app again. It also starts the worker again if `COMPOSE_PROFILES` has `worker`.
   If the profile `mail` is on, start mail again: `/mnt/user/appdata/scout/ops/dc.sh up -d mail`.
7. Check the app. After 7 days with no problem, remove the old database:

   ```
   docker exec scoutv2-db-1 psql -U <su> -d postgres -c "DROP DATABASE scoutguide_before_restore"
   ```

## 7. Nightly backup (replaced, DB-BACKUP)

The scheduled backup is now the worker job `ops.db_backup`. Follow `db-backup.md`.
If the User Scripts entry `scout-backup` exists, delete it (`db-backup.md`, step 6).
`backup/backup.sh` stays the manual tool and the predeploy step of `deploy.sh`.

Old text, for reference only. `backup/backup.sh` does these steps:

1. It runs `pg_dump` and `pg_dumpall --globals-only` inside `db`, as the superuser. The worker holds no credential for this.
2. It counts the rows of each table in the same snapshot as the dump.
3. It encrypts each file with the passphrase file. It also encrypts a tar of `env/` and `secrets/` (without the passphrase file).
4. It checks the dump with `pg_restore --list` and writes a manifest with the SHA-256 of each file.
5. It copies the set to R2 and checks the copy.
6. It keeps 7 daily, 4 weekly and 6 monthly sets, in `/mnt/user/backups/scout/daily/` and in R2.
7. It writes one row in `ops.backup_log` for each step.

Old schedule steps. Do not do them now:

1. Open Settings, then User Scripts. Select "Add new script". Type the name `scout-backup`.
2. Edit the script. Write these two lines:

   ```
   #!/bin/bash
   /mnt/user/appdata/scout/ops/backup/backup.sh >> /mnt/user/backups/scout/backup.log 2>&1
   ```

3. Set the schedule to "Custom" with `30 3 * * *` (each day at 03:30).
4. Run the script one time now ("Run script"). Then check the result:

   ```
   tail -20 /mnt/user/backups/scout/backup.log
   ls -l /mnt/user/backups/scout/daily/
   rclone lsf r2:scout-backups/scout/daily/
   ```

   Each set has four files: `.dump.enc`, `.globals.sql.enc`, `.config.tar.enc` and `.manifest`.

## 8. Restore test

Run a restore test after the first backup and one time each quarter.

```
/mnt/user/appdata/scout/ops/backup/restore-test.sh
/mnt/user/appdata/scout/ops/backup/restore-test.sh --from-remote
```

Each command starts a scratch database with no network, restores the newest set and compares the row count of each table with the manifest. The last line is `Restore test passed for the set <stamp>`. The command writes one row in `ops.backup_log` (kind `restore_test`).

## 9. Packet capture (E-13, for P0-09)

1. Start a 24-hour capture on the Scout bridges:

   ```
   /mnt/user/appdata/scout/ops/capture.sh start 86400
   ```

2. After 24 hours, make the summary:

   ```
   /mnt/user/appdata/scout/ops/capture.sh summary
   ```

3. Phase 0 expects Tunnel traffic (port 7844) and DNS (port 53) only. The summary marks each other outside port with `CHECK`.
4. Record the summary in `docs/rebuild/phase-0-report.md`.

## 10. Problems

| Message | Cause | Action |
|---|---|---|
| `Another ops script runs now` | A deploy, rollback or backup runs, or one stopped hard. | Wait. If no script runs, remove the folder named in the message. |
| `pull access denied`, `manifest unknown` or `connection refused` | The registry `scout-registry` is not running, or the image was not published. | Run `scout/ops/registry/registry.sh` on Unraid. Check `publish.log` on the build machine. |
| `The passphrase file ... is missing` | Section 2 step 4 is not done. | Do section 2 step 4. |
| `Set SCOUT_APP_IMAGE` | You ran `docker compose` with the file directly. | Use `dc.sh`, `deploy.sh` or `rollback.sh`. |
| `E-4 FAILED` | The compose file lost a portal name entry. | Stop. Do not use the release. Tell the agent. |
| `TUNNEL_TOKEN is empty` | `app.env` has no Tunnel token. | Do `scout/ops/cloudflare/tunnel.md` section 3. |
