# Runbook: protect and record the old stack (P0-01)

- Package: P0-01. Plan sections 12.1 and 11.4 (steps 1 and 2), mail design M0, owner actions 0.1 to 0.6 and 0.8.
- Who runs it: the owner. Part A runs in the Unraid shell as `root`. Parts B to E run on the Mac and in web dashboards.
- Time: about 90 minutes. The restore test (step A9) takes most of the time.
- Record: write each result in `docs/rebuild/phase-0-record.md`. Each step names the record field.
- Agent rule: no agent runs these commands. An agent only reads the record.

## Rules for the full run

1. Do not run `./dc up`, `docker compose up` or `docker start` on an old container, except the database by name (step A7).
2. Do not paste a secret value into a chat, into git or into the record. A SHA-256 value is not a secret.
3. Do not write the home IP address into git or into the record.
4. Do each step in order. If a check fails, stop. Do not continue to step A12 (removal) until steps A5, A6, A8 and A9 pass.
5. Run each command block as one block. Each block is safe to run again, except where the step says otherwise.

## Facts about the old stack

| Item | Value |
|---|---|
| Stack folder | `/mnt/cache/appdata/scout` |
| Compose wrapper | `./dc -p scout` (project `scout`) |
| Containers (7) | `scout-postgres-1`, `scout-backend-1`, `scout-scraper-1`, `scout-caddy-1`, `scout-n8n-1`, `scout-ntfy-1`, `scout-cloudflared-1` |
| Running now | `scout-postgres-1` only (`postgis/postgis:16-3.4`) |
| Database data folder | `/mnt/cache/appdata/scout/pgdata` |
| n8n data folder | `/mnt/cache/appdata/scout/n8ndata` (holds the n8n encryption key) |
| Secret key | `/app/secret.key` in `scout-backend-1`, or `SCOUT_SECRET_KEY` in `.env` |
| Scraper base image | `mcr.microsoft.com/playwright/python:v1.49.0-noble` |
| Archive folder (plan 12.1 step 8) | `/mnt/user/backups/scout-v1/` |

If step A2 shows other container names, use the names that step A2 shows in each later command.

---

## Part A: Unraid shell

Open the Unraid web terminal (top bar, `>_` icon). You are `root`.

### A1. Set the variables and make the backup folders

Run this block at the start of each new terminal session. Set `STAMP` to the date of the first run and keep the same value for all later sessions.

```sh
export STAMP=20261114
export OLD=/mnt/cache/appdata/scout
export BK=/mnt/user/backups/scout-v1
export WK=$BK/work
export DB=scout-postgres-1
mkdir -p "$WK"
chmod 755 "$BK"
chmod 700 "$WK"
ls -ld "$BK" "$WK"
```

Check: the output shows two folders. `work` has `drwx------`.

Note: if the share `backups` does not exist, Unraid makes it from this folder. That is acceptable.

### A2. Make the inventory (read only)

```sh
docker ps -a --filter label=com.docker.compose.project=scout \
  --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}' | tee "$WK/containers-before.txt"
du -sh "$OLD"/* "$OLD"/.[!.]* 2>/dev/null | sort -h | tee "$WK/appdata-sizes.txt"
du -sh "$OLD/pgdata" | tee "$WK/pgdata-size.txt"
ls -la "$OLD" | tee "$WK/old-folder-list.txt"
```

Check:

- The first table has 7 rows. Only `scout-postgres-1` shows `Up`. The other 6 show `Exited`.
- If another container shows `Up`, stop it now: `docker stop <name>`. Then run the block again.

Record: container list, `pgdata` size.

### A3. Turn off autostart for the 7 containers (owner action 0.1)

```sh
for c in $(docker ps -aq --filter label=com.docker.compose.project=scout); do
  docker update --restart=no "$c" >/dev/null
done
docker inspect -f '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' \
  $(docker ps -aq --filter label=com.docker.compose.project=scout) | tee "$WK/restart-policy.txt"
```

Check: 7 lines. Each line ends with `no`.

Then find each other start path:

```sh
grep -n scout /var/lib/docker/unraid-autostart 2>/dev/null
grep -l true /boot/config/plugins/compose.manager/projects/*/autostart 2>/dev/null
grep -rl -e 'appdata/scout' -e './dc' /boot/config/plugins/user.scripts/scripts/ 2>/dev/null
grep -n -e 'appdata/scout' -e 'docker compose' /boot/config/go
```

Check: each command gives no output. If a command gives output, do this, then run the block again:

| Output from | Action |
|---|---|
| `unraid-autostart` | Docker tab: set AUTOSTART to off for each Scout container. |
| `compose.manager` | Docker tab, Compose section: set Auto Start to off for the Scout stack. |
| `user.scripts` | Settings > User Scripts: set the schedule of that script to "Schedule Disabled". |
| `/boot/config/go` | Edit the file. Put `#` in front of the line that starts the stack. |

Record: "Autostart off for 7 containers", the restart-policy result.

### A4. Rename the old compose file and the wrapper (owner action 0.1)

```sh
cd "$OLD"
grep -n -e 'compose' -e ' -f ' dc
for f in docker-compose.yml docker-compose.yaml compose.yml compose.yaml \
         docker-compose.override.yml docker-compose.override.yaml; do
  [ -f "$f" ] && mv -v "$f" "$f.v1-disabled-$STAMP"
done
[ -f dc ] && mv -v dc "dc.v1-disabled-$STAMP"
```

If the `grep` output names a compose file in a different folder, rename that file with the same suffix.

Check:

```sh
cd "$OLD" && docker compose -p scout config --services 2>&1 | head -2
ls "$OLD"/dc 2>&1
```

- The first command shows `no configuration file provided`.
- The second command shows `No such file or directory`.

Record: the old and new file names.

### A5. Copy the secret key (owner action 0.2)

Do this step before step A12. Step A12 removes `scout-backend-1`, and the key file is inside it.

```sh
docker cp scout-backend-1:/app/secret.key "$WK/secret.key" && chmod 600 "$WK/secret.key"
ls -l "$WK/secret.key"
(cd "$WK" && sha256sum secret.key | tee secret.key.sha256)
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' scout-backend-1 | grep -c '^SCOUT_SECRET_KEY=.'
ls -la "$OLD"/.env*
cp -p "$OLD/.env" "$WK/env.v1" && chmod 600 "$WK/env.v1"
```

Check:

- `secret.key` exists and its size is more than 0 bytes.
- The `grep -c` line shows `0` or `1`. `1` means that the container also had `SCOUT_SECRET_KEY` set. In that case the app used the environment value, not the file.
- `env.v1` exists. Do not open it on screen.

If `docker cp` gives "Could not find the file" and `grep -c` shows `1`, the key is only in `.env`. Record its SHA-256 with this command. The command does not show the value.

```sh
grep -m1 '^SCOUT_SECRET_KEY=' "$WK/env.v1" | cut -d= -f2- | tr -d '\r\n"' | sha256sum
```

If both are missing, record "no key found". The plan does not move the `secrets` table (plan 12.3), so the owner enters the needed keys again later.

Record: key source (`file` or `env`), SHA-256, size.

### A6. Save the files inside the old containers (risk R8)

The old deploy method copied files into containers. Step A12 deletes these files. This step keeps a copy.

```sh
for c in backend scraper caddy n8n ntfy cloudflared; do
  docker diff "scout-$c-1" > "$WK/docker-diff-$c.txt" 2>&1
  printf '%s %s changed paths\n' "$c" "$(wc -l < "$WK/docker-diff-$c.txt")"
done
rm -rf "$WK/backend-app" "$WK/scraper-app"
docker cp scout-backend-1:/app "$WK/backend-app"
docker cp scout-scraper-1:/app "$WK/scraper-app"
du -sh "$WK/backend-app" "$WK/scraper-app"
tar -C "$WK" --exclude='*/secret.key' -czf "$WK/container-app-$STAMP.tgz" backend-app scraper-app
tar -tzf "$WK/container-app-$STAMP.tgz" | wc -l
```

Check: both `docker cp` commands end with no error. The last line shows a number more than 0.

Record: the changed-path count for each container.

### A7. Check the old database

`scout-postgres-1` runs now. If step A2 showed it stopped, start it by name only:

```sh
docker start scout-postgres-1
```

Then run:

```sh
docker inspect -f '{{.State.Status}} {{.Config.Image}}' "$DB"
export PGU=$(docker exec "$DB" printenv POSTGRES_USER)
export PGD=$(docker exec "$DB" printenv POSTGRES_DB)
echo "user=$PGU db=$PGD"
docker exec "$DB" psql -U "$PGU" -d "$PGD" -Atc \
  "select version(); select postgis_lib_version(); select count(*) from listings;"
docker exec "$DB" psql -U "$PGU" -d postgres -Atc \
  "select datname from pg_database where not datistemplate order by 1" | tee "$WK/databases.txt"
```

Check:

- Status is `running` and the image is `postgis/postgis:16-3.4`.
- PostGIS version starts with `3.4`.
- The listing count is `13132`. If the count is different, record the count and continue. P0-05 uses the recorded count.
- `databases.txt` lists `postgres` and `$PGD` (default `scout`). If it lists more databases, step A8 dumps each of them.

Note: `PGU` and `PGD` are names, not passwords. Run the `export PGU` and `export PGD` lines again in each new terminal session.

### A8. Dump the database (owner action 0.3, plan 12.1 step 3)

```sh
for d in $(docker exec "$DB" psql -U "$PGU" -d postgres -Atc \
    "select datname from pg_database where not datistemplate and datname <> 'postgres'"); do
  docker exec "$DB" pg_dump -U "$PGU" -d "$d" -Fc > "$WK/$d-$STAMP.dump"
  echo "$d pg_dump exit=$?"
done
docker exec "$DB" pg_dumpall -U "$PGU" --globals-only > "$WK/globals-$STAMP.sql"
echo "globals exit=$?"
chmod 600 "$WK"/*.dump "$WK/globals-$STAMP.sql"
ls -l "$WK"/*.dump "$WK/globals-$STAMP.sql"
```

Check: each `exit=0`. The main dump `$PGD-$STAMP.dump` is more than 10 MB.

Now verify each dump with `pg_restore --list`. The command uses a temporary container with no network and the local image (`--pull never`).

```sh
for f in "$WK"/*-"$STAMP".dump; do
  b=$(basename "$f")
  docker run --rm --pull never --network none -v "$WK":/b:ro postgis/postgis:16-3.4 \
    pg_restore --list "/b/$b" > "$WK/$b.list"
  rc=$?
  echo "$b list exit=$rc entries=$(grep -vc '^;' "$WK/$b.list") table_data=$(grep -c ' TABLE DATA ' "$WK/$b.list")"
done
grep -E ' TABLE DATA public (listings|listing_snapshots|users|secrets|workflow_entity) ' "$WK/$PGD-$STAMP.dump.list"
```

Check:

- Each `list exit=0`.
- The `grep` shows a line for `listings`, `listing_snapshots`, `users` and `secrets`. It shows `workflow_entity` only if the n8n tables exist.

Record: file names, sizes, `pg_restore --list` result.

### A9. Restore test (a full check of the main dump)

This step restores the dump into a temporary container with no network. It does not touch `pgdata`.

```sh
docker rm -f -v scout-v1-restoretest 2>/dev/null
docker run -d --name scout-v1-restoretest --pull never --network none \
  -e POSTGRES_HOST_AUTH_METHOD=trust -v "$WK":/b:ro postgis/postgis:16-3.4
i=0; until docker exec scout-v1-restoretest pg_isready -h 127.0.0.1 -U postgres -q; do
  i=$((i+1)); [ $i -gt 90 ] && echo "TIMEOUT: the test server did not start" && break; sleep 2; done
docker exec scout-v1-restoretest createdb -h 127.0.0.1 -U postgres v1
docker exec scout-v1-restoretest pg_restore -h 127.0.0.1 -U postgres -d v1 \
  --no-owner --no-privileges "/b/$PGD-$STAMP.dump" 2> "$WK/restoretest-errors.txt"
echo "pg_restore exit=$?"
docker exec scout-v1-restoretest psql -h 127.0.0.1 -U postgres -d v1 -Atc \
  "select 'listings', count(*) from listings union all
   select 'listing_snapshots', count(*) from listing_snapshots union all
   select 'users', count(*) from users" | tee "$WK/restoretest-counts.txt"
grep -c . "$WK/restoretest-errors.txt"
docker rm -f -v scout-v1-restoretest
```

Check:

- `listings` is the same count as step A7 (expected `13132`). `listing_snapshots` is about `626060`. `users` is `2`.
- `pg_restore` can end with `exit=1` because of warnings. Read `restoretest-errors.txt`. Lines with `already exists` are normal. Any other error line is a failure. Record it.
- The last command removes the test container. `docker ps -a | grep restoretest` gives no output.

Record: restore test counts and result.

### A10. Export the schema of `users` and `secrets`, the n8n count and the table counts (plan 12.1 step 4)

```sh
docker exec "$DB" pg_dump -U "$PGU" -d "$PGD" --schema-only -t users -t secrets > "$WK/users-secrets-schema.sql"
grep -c 'CREATE TABLE' "$WK/users-secrets-schema.sql"
docker exec "$DB" psql -U "$PGU" -d "$PGD" -Atc "select to_regclass('public.workflow_entity') is not null"
docker exec "$DB" psql -U "$PGU" -d "$PGD" -Atc "select count(*) from workflow_entity" 2>&1
docker exec "$DB" psql -U "$PGU" -d "$PGD" -Atc "select count(*) from credentials_entity" 2>&1
```

Check: the `CREATE TABLE` count is `2`.

If the `workflow_entity` count is more than 0, export the rows as JSON:

```sh
docker exec "$DB" psql -U "$PGU" -d "$PGD" -Atc \
  "select coalesce(json_agg(w), '[]') from workflow_entity w" > "$WK/n8n-workflow_entity-$STAMP.json"
chmod 600 "$WK/n8n-workflow_entity-$STAMP.json"
ls -l "$WK/n8n-workflow_entity-$STAMP.json"
head -c 1 "$WK/n8n-workflow_entity-$STAMP.json"; echo
```

Check: the file size is more than 2 bytes. The first character is `[`.

Now count the rows of each table. This query reads exact counts, not estimates.

```sh
docker exec -i "$DB" psql -U "$PGU" -d "$PGD" -At -F '|' > "$WK/table-counts-$STAMP.txt" <<'SQL'
SELECT table_schema, table_name,
       (xpath('/row/c/text()',
              query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name),
                           false, true, '')))[1]::text::bigint AS row_count
FROM information_schema.tables
WHERE table_type = 'BASE TABLE'
  AND table_schema NOT IN ('pg_catalog', 'information_schema')
ORDER BY 1, 2;
SQL
wc -l < "$WK/table-counts-$STAMP.txt"
grep -E '^public\|(listings|listing_snapshots|campgrounds|events|news_items|locations|users|api_tokens|secrets|app_settings|workflow_entity)\|' \
  "$WK/table-counts-$STAMP.txt"
```

Check: the file has one line for each table. The `grep` shows the main tables.

Record: the `workflow_entity` count, the `credentials_entity` count, the main table counts. Copy the full file `table-counts-$STAMP.txt` into appendix A of the record. It holds table names and numbers only.

### A11. Stop the database and archive the n8n folder (plan 12.1 steps 7 and 8)

```sh
docker stop "$DB"
docker inspect -f '{{.State.Status}} {{.HostConfig.RestartPolicy.Name}}' "$DB"
tar -C "$OLD" -czf "$WK/n8ndata-$STAMP.tgz" n8ndata
tar -tzf "$WK/n8ndata-$STAMP.tgz" | wc -l
tar -C "$OLD" --exclude=./pgdata --exclude=./n8ndata --exclude=./ntfydata --exclude='./.env*' \
  -czf "$WK/live-tree-$STAMP.tgz" .
tar -tzf "$WK/live-tree-$STAMP.tgz" | wc -l
ls -l "$WK"/*.tgz
```

Check:

- The status line is `exited no`.
- Each `wc -l` shows a number more than 0.
- If step A2 showed another large folder in `$OLD` (more than 500 MB), add `--exclude=./<folder>` to the `live-tree` command and record the reason.

Note: the database stays stopped until P0-05 (plan 12.2). Do not remove `scout-postgres-1`. Do not touch `pgdata`.

### A12. Remove the old containers and the scraper image (plan 12.1 step 7)

Do not start this step until steps A5, A6, A8 and A9 passed. You cannot undo this step.

```sh
SCRAPER_IMG=$(docker inspect -f '{{.Image}}' scout-scraper-1)
echo "$SCRAPER_IMG" | tee "$WK/scraper-image-id.txt"
docker image inspect -f '{{.RepoTags}}' "$SCRAPER_IMG"
for c in backend scraper caddy n8n ntfy cloudflared; do docker rm "scout-$c-1"; done
docker rmi "$SCRAPER_IMG" || docker rmi -f "$SCRAPER_IMG"
docker rmi mcr.microsoft.com/playwright/python:v1.49.0-noble
```

`docker rm` without `-f` refuses to remove a running container. That is a guard. If it refuses, stop and find the cause.

Check:

```sh
docker ps -a --filter label=com.docker.compose.project=scout --format '{{.Names}}'
docker ps -a --format '{{.Names}}' | grep -c scraper
docker images --format '{{.Repository}}:{{.Tag}} {{.ID}}' | grep -Ei 'scraper|playwright'
docker image inspect "$(cat "$WK/scraper-image-id.txt")" >/dev/null 2>&1 && echo "IMAGE STILL EXISTS" || echo "image gone"
```

- The first command shows `scout-postgres-1` only.
- The second command shows `0`.
- The third command shows nothing.
- The last command shows `image gone`.

Keep the other images (backend, caddy, n8n, ntfy, cloudflared). A later clean-up removes them.

Record: containers removed, scraper image gone.

### A13. Make the encrypted bundle (owner action 0.3)

This step puts all files of `work` into one encrypted file. Use a new passphrase. Save the passphrase in your password manager first. If you lose the passphrase, you lose the bundle.

```sh
openssl version
cd "$WK"
sha256sum *.dump globals-*.sql secret.key env.v1 users-secrets-schema.sql \
  n8ndata-*.tgz live-tree-*.tgz container-app-*.tgz n8n-workflow_entity-*.json 2>/dev/null | tee SHA256SUMS
tar -C "$WK" -cf - . | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -salt \
  -out "$BK/scout-v1-protect-$STAMP.tar.enc"
cd "$BK" && sha256sum "scout-v1-protect-$STAMP.tar.enc" | tee "scout-v1-protect-$STAMP.tar.enc.sha256"
ls -l "$BK"
```

`openssl` asks for the passphrase two times. It reads the passphrase from the keyboard, not from the command.

Check:

- `openssl version` shows `1.1.1` or later. If not, stop and record the version.
- Decrypt test. Enter the passphrase again. Each command must show the same SHA-256 as the line for the same file in `SHA256SUMS`.

```sh
cd "$BK"
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -in "scout-v1-protect-$STAMP.tar.enc" \
  | tar -xOf - "./$PGD-$STAMP.dump" | sha256sum
grep " $PGD-$STAMP.dump" "$WK/SHA256SUMS"
```

Record: bundle size, bundle SHA-256, SHA-256 of the main dump, `secret.key` and `n8ndata` tar.

Keep `work` as it is. P0-05 and P0-08b use these files. Remove `work` only after P0-08b records the archive copies (plan 12.1 step 8).

---

## Part B: second device (Mac)

### B1. Copy the bundle to the Mac (owner action 0.3)

Run in the Mac Terminal. Set `UNRAID` to the name of your server. Set `STAMP` to the same value as in step A1.

```sh
export UNRAID=root@tower.local
export STAMP=20261114
mkdir -p ~/ScoutBackup/v1 && cd ~/ScoutBackup/v1
scp "$UNRAID:/mnt/user/backups/scout-v1/scout-v1-protect-$STAMP.tar.enc" \
    "$UNRAID:/mnt/user/backups/scout-v1/scout-v1-protect-$STAMP.tar.enc.sha256" .
shasum -a 256 -c "scout-v1-protect-$STAMP.tar.enc.sha256"
```

Check: the last line ends with `OK`.

Optional: copy the same two files to a USB drive too.

Note: macOS `openssl` (LibreSSL) can fail to decrypt this file. To decrypt, use the Unraid shell, or OpenSSL 3 on the Mac.

Record: device name, folder, `OK` result.

### B2. Copy the files for the live-web compare

```sh
cd ~/ScoutBackup/v1
scp "$UNRAID:/mnt/user/backups/scout-v1/work/live-tree-$STAMP.tgz" \
    "$UNRAID:/mnt/user/backups/scout-v1/work/container-app-$STAMP.tgz" .
ls -l live-tree-$STAMP.tgz container-app-$STAMP.tgz
```

Check: both files exist and their sizes are more than 0.

---

## Part C: DNS clean-up (owner action 0.4, plan 11.4 steps 1 and 2, mail M0)

Do this part on the Mac, in the Cloudflare dashboard. The Mac must be on the home network with no VPN for step C2.

### C1. Export both zones (before the change)

For each zone `scoutguide.net` and `iamjason.net`:

1. Open the Cloudflare dashboard. Select the zone.
2. Open DNS > Records.
3. Click "Import and Export". Click "Export".
4. Save the file as `~/ScoutBackup/v1/dns/<zone>-before-<STAMP>.txt`.

These two files contain the home IP address. Keep them outside git.

Also write these items into `docs/rebuild/runbooks/dns-2026-11.txt` (sections 4 to 6). Use the rules at the top of that file.

- Email > Email Routing > Routing rules: each address and its action.
- Workers & Pages > `scout-mail` > Settings > Domains & Routes: each route and custom domain.
- Zero Trust > Networks > Tunnels: each tunnel and each public hostname.

```sh
mkdir -p ~/ScoutBackup/v1/dns && ls -l ~/ScoutBackup/v1/dns
```

Check: two `before` files exist and each file has more than 0 lines.

### C2. Find the records to remove

```sh
cd ~/ScoutBackup/v1/dns
HOMEIP=$(curl -s https://1.1.1.1/cdn-cgi/trace | sed -n 's/^ip=//p')
HOMEIP6=$(curl -s -6 --max-time 5 'https://[2606:4700:4700::1111]/cdn-cgi/trace' | sed -n 's/^ip=//p')
HOMEP6=$(echo "$HOMEIP6" | cut -d: -f1-4)
echo "v4 ${HOMEIP:+found} v6 ${HOMEIP6:+found}"
grep -n -F "$HOMEIP" *-before-*.txt
[ -n "$HOMEP6" ] && grep -n -F "$HOMEP6" *-before-*.txt
grep -n -e 'ip4:' -e 'v=spf1' -e '_domainkey' *-before-*.txt
```

`HOMEP6` is the IPv6 network prefix of the home. Do not paste the address into a chat or into git.

Check: `v4 found` shows. If it does not show, stop: an empty value makes each later `grep` match all lines. The `grep` lines are the candidates for step C3.

Note: `HOMEIP` and `HOMEP6` exist only in this Terminal window. Run steps C2 and C4 in the same window, or run the first four lines of C2 again.

### C3. Remove the records (plan 11.4 step 2)

In DNS > Records of each zone, remove these items:

1. Each A or AAAA record whose value is the home IPv4 address or starts with the home IPv6 prefix.
2. Each SPF `ip4:` term with the home IP address. Edit the TXT record and remove only that term.
3. A second apex SPF record (`v=spf1` at `@`). Keep the record that Email Routing locked (it contains `include:_spf.mx.cloudflare.net`). Delete the other one.
4. The TXT record `scout._domainkey` (look in both zones).
5. The public route of the old web inbox `mail.iamjason.net`:
   1. Open Workers & Pages > `scout-mail` > Settings > Domains & Routes.
   2. Remove the custom domain or the route `mail.iamjason.net`.
   3. Set `workers.dev` to "Disabled". Set "Preview URLs" to "Disabled".
   4. If a DNS record `mail.iamjason.net` stays in the zone, delete it.
   5. Do not delete the Worker. Do not change Email Routing. Inbound mail still uses the Worker until mail step 9 of plan 11.4.

Alternative for item 5: put a Cloudflare Access application in front of `mail.iamjason.net` and the `workers.dev` address. Record which option you used.

Keep the tunnel CNAME records (`<id>.cfargotunnel.com`). Owner action 0.14 changes the tunnel later.

Write each removed record into section 3 of `dns-2026-11.txt`. Write `HOME-IP` in place of the address.

### C4. Export both zones again (after the change) and check

Export each zone again as in step C1. Save the files as `~/ScoutBackup/v1/dns/<zone>-after-<STAMP>.txt`.

```sh
cd ~/ScoutBackup/v1/dns
grep -c -F "$HOMEIP" *-after-*.txt
[ -n "$HOMEP6" ] && grep -c -F "$HOMEP6" *-after-*.txt
grep -c '_domainkey' *-after-*.txt
grep -c 'scout\._domainkey' *-after-*.txt
awk '$3=="IN" && $4=="TXT" && $1 ~ /^(scoutguide|iamjason)\.net\.$/ && /v=spf1/' *-after-*.txt
```

Check:

- Each count of the home address is `0`.
- Each `scout._domainkey` count is `0`.
- The `awk` command shows at most one SPF line for each zone. No line contains the home address.

Now check the public DNS. Wait for the old TTL first (5 minutes for most records).

```sh
cd ~/ScoutBackup/v1/dns
awk '$3=="IN" {print $1}' *-after-*.txt *-before-*.txt | sort -u > names.txt
wc -l < names.txt
while read n; do dig +short A "$n" @1.1.1.1; dig +short AAAA "$n" @1.1.1.1; done < names.txt > answers.txt
grep -c -F "$HOMEIP" answers.txt
[ -n "$HOMEP6" ] && grep -c -F "$HOMEP6" answers.txt
dig +short TXT scout._domainkey.scoutguide.net @1.1.1.1
dig +short TXT scout._domainkey.iamjason.net @1.1.1.1
```

Check:

- Each `grep -c` shows `0`.
- Both `dig TXT` commands show nothing.

Then copy each `after` export into sections 1 and 2 of `dns-2026-11.txt`. The `after` files have no home address. Remove each value that the rules of that file name.

Record: zone exports saved, home-IP checks, `scout._domainkey` check.

### C5. Check the old web inbox from the internet

1. On a phone, turn off Wi-Fi. Use mobile data.
2. Open `https://mail.iamjason.net/`.
3. Open the old `workers.dev` address of `scout-mail` (the dashboard showed it in step C1).

Check: no page asks for a password. A DNS error, an error page, a 404 or a Cloudflare Access page is a pass.

Mac check (same result expected):

```sh
curl -sS -m 10 -o ~/ScoutBackup/v1/dns/inbox-check.html -w '%{http_code}\n' https://mail.iamjason.net/
grep -ci 'password' ~/ScoutBackup/v1/dns/inbox-check.html
```

Check: `curl` shows an error or a code other than `200`, or the `grep` shows `0`.

Record: the phone result and the Mac result.

---

## Part D: old mail in D1 (mail M0, plan 12.1 step 5)

Do step D1 in all cases. It is a full backup of the old mail store. Do step D2 only if you want the old mail in the new mail app.

Inbound mail still goes into D1. The counts are a snapshot at the time of the export.

### D1. Export the D1 database (Mac)

```sh
export STAMP=20261114
export WRANGLER_SEND_METRICS=false
mkdir -p ~/ScoutBackup/v1/mail-d1 && cd ~/ScoutBackup/v1/mail-d1
npx --yes wrangler@4.156.0 login
npx --yes wrangler@4.156.0 d1 list
npx --yes wrangler@4.156.0 d1 execute scout_mail --remote --json \
  --command "SELECT type, name, sql FROM sqlite_master" > schema.json
npx --yes wrangler@4.156.0 d1 execute scout_mail --remote --json \
  --command "SELECT COUNT(*) AS n FROM messages" > count.json
npx --yes wrangler@4.156.0 d1 export scout_mail --remote --output="scout_mail-$STAMP.sql"
sqlite3 scout_mail.db < "scout_mail-$STAMP.sql"
sqlite3 scout_mail.db 'SELECT COUNT(*) FROM messages'
grep -o '"n": *[0-9]*' count.json
```

`wrangler login` opens a browser. You grant the access there.

Check:

- `d1 list` shows `scout_mail`.
- The `sqlite3` count is equal to `n` in `count.json`.

Record: the D1 row count, the schema (table names only).

### D2. Write each message as one `.eml` file (only if you want the old mail)

Save this script as `~/ScoutBackup/v1/mail-d1/to_eml.py`:

```python
"""Write each row of the D1 table "messages" as one .eml file.

Usage: python3 -I to_eml.py scout_mail.db eml
"""
import pathlib
import sqlite3
import sys
from email.message import EmailMessage
from email.policy import SMTP

# The old Worker cut the "raw" field at this number of characters.
LIMIT = 1_000_000

db_path, out_dir = sys.argv[1], pathlib.Path(sys.argv[2])
out_dir.mkdir(exist_ok=True)
con = sqlite3.connect(db_path)
con.row_factory = sqlite3.Row
rows = con.execute("SELECT * FROM messages ORDER BY id").fetchall()
truncated = []
rebuilt = 0
for row in rows:
    cols = row.keys()
    raw = row["raw"] if "raw" in cols else None
    name = f"{row['id']:07d}"
    if raw:
        data = raw if isinstance(raw, bytes) else raw.encode("utf-8", "surrogateescape")
        if len(raw) >= LIMIT:
            name += ".truncated"
            truncated.append(name)
    else:
        # The row has no raw message. Build a message from the stored fields.
        msg = EmailMessage(policy=SMTP)
        msg["From"] = row["sender"] or ""
        msg["To"] = row["recipient"] or ""
        msg["Subject"] = row["subject"] or ""
        msg["X-Scout-Received-At"] = str(row["received_at"] or "")
        msg["X-Scout-Export"] = "rebuilt-from-d1-fields"
        for extra in ("direction", "folder"):
            if extra in cols and row[extra] is not None:
                msg[f"X-Scout-{extra.title()}"] = str(row[extra])
        msg.set_content(row["body"] or "")
        data = msg.as_bytes()
        rebuilt += 1
    (out_dir / f"{name}.eml").write_bytes(data)
(out_dir / "truncated.txt").write_text("\n".join(truncated) + "\n")
print(f"rows={len(rows)} files={len(list(out_dir.glob('*.eml')))} "
      f"truncated={len(truncated)} rebuilt={rebuilt}")
```

Run it:

```sh
cd ~/ScoutBackup/v1/mail-d1
python3 -I to_eml.py scout_mail.db eml
ls eml/*.eml | wc -l
```

Check:

- `rows` and `files` are equal. The `ls` count is the same number.
- `truncated.txt` names each message with 1,000,000 characters. Each such file name ends with `.truncated.eml`.

The `.eml` files hold personal mail. Keep them outside git. Optional copy to Unraid:

```sh
scp -r ~/ScoutBackup/v1/mail-d1 "$UNRAID:/mnt/user/backups/scout-v1/work/"
```

Record: D1 count, file count, truncated count, rebuilt count. If you skip D2, record "old mail not wanted".

---

## Part E: account checks (owner actions 0.5, 0.6 and 0.8)

### E1. Claude Console organization (owner action 0.5)

1. Open the Console organization that you plan to link.
2. Remove the stored card, or confirm that none exists.
3. Confirm that the purchased balance is 0 and auto-reload is off. If not, make a new organization with no billing.
4. Revoke the old API key named "anthropic" of the v1 app.
5. Link the organization at claude.ai Settings > Billing. Each plan links to one organization only. A change needs support.

Record: each item as done or not done, with the date.

### E2. Claude accounts (owner action 0.6)

In both Claude accounts:

1. Set usage credits (metered overage) to off.
2. Set model training to off.

Record: each account, each setting.

### E3. Reputation of the home IP address (owner action 0.8)

Use a device on the home network with no VPN. Do not write the address into the record.

1. Akamai Client Reputation lookup: `https://www.akamai.com/us/en/clientrep-lookup/`. If the address changed, search for "Akamai Client Reputation lookup". The page checks the address of the device that opens it.
2. Spamhaus: `https://check.spamhaus.org/`. Enter the home IPv4 address.
3. AbuseIPDB: `https://www.abuseipdb.com/check/<home IPv4 address>`.

Record for each site: date, result (listed or not listed), risk category or score, number of reports, date of the last report.

If a site lists the address, record the reason that the site gives. Do not ask for removal yet. The plan uses the result as the baseline for the 24-hour capture of P0-09.

---

## Part F: live web files compared with git (plan 12.1 step 6)

Run on the Mac after Part B. The repository is at `~/Downloads/Code/scout-guide`. The old tree is commit `06f8ae4`.

```sh
export REPO=~/Downloads/Code/scout-guide
cd ~/ScoutBackup/v1
rm -rf live git06f8ae4 container-app && mkdir -p live git06f8ae4 container-app
tar -xzf "live-tree-$STAMP.tgz" -C live
tar -xzf "container-app-$STAMP.tgz" -C container-app
git -C "$REPO" archive 06f8ae4 scout | tar -x -C git06f8ae4
OUT="$REPO/archive/v1/live-web-diff"; mkdir -p "$OUT"
diff -rq -x .git -x __pycache__ -x '*.apk' -x '*.pyc' git06f8ae4/scout live > "$OUT/files-live-vs-git.txt"
diff -ruN -x __pycache__ git06f8ae4/scout/backend/app/web live/backend/app/web > "$OUT/web-live-vs-git.diff"
diff -rq -x __pycache__ -x '*.pyc' git06f8ae4/scout/backend/app container-app/backend-app/app > "$OUT/files-backend-container-vs-git.txt"
diff -rq -x __pycache__ -x '*.pyc' git06f8ae4/scout/scraper/app container-app/scraper-app/app > "$OUT/files-scraper-container-vs-git.txt"
wc -l "$OUT"/*
grep -nEi 'password|secret|token|api[_-]?key|BEGIN [A-Z ]*PRIVATE' "$OUT"/* | head -50
```

Each `diff` ends with code 1 when it finds a difference. That is normal.

Check:

- Four files exist in `archive/v1/live-web-diff/`.
- Read each `grep` hit. If a line holds a real secret value, delete that line from the file. A variable name with no value is acceptable.

Do not commit. Tell the lead agent that the files are ready. The lead agent commits them.

Record: the line count of each file. One sentence on the main difference.

---

## Part G: finish

1. Fill each field of `docs/rebuild/phase-0-record.md`, part "P0-01".
2. Fill the summary table at the end of that part. Each acceptance check must show `pass`, or the reason it does not.
3. Tell the lead agent that the record is ready. Do not paste secret values or the home IP address.

## What to do if something goes wrong

| Problem | Action |
|---|---|
| A container of the old stack starts by itself | `docker stop <name>`, then `docker update --restart=no <name>`. Find the start path with step A3. |
| `pg_dump` fails | Stop. Do not run step A12. Record the error text (no secret values). |
| Restore test count is wrong | Stop. Do not run step A12. Keep the test container for the lead agent: skip its `docker rm`. |
| `docker cp` of `secret.key` fails | Follow step A5 for the `.env` case. Do not run step A12 until the key source is recorded. |
| You must undo step A4 | Rename the files back. Remove the suffix `.v1-disabled-<STAMP>`. |
| A DNS change breaks a needed service | Use the `before` export to add the record again. Do not add a record with the home IP address. |
